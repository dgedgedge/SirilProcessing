# Alignement et empilement final

[Documentation](../../../README.md) › [lightProcess](../README.md) › [Traitements](README.md)

Étape du processus : [01 — calibration](../../../process/01_calibration.md).


## Entrées compatibles

Le stack final rassemble les FITS calibrés des sous-sessions d’une même session.
`LightProcessor` déduplique les chemins recueillis. Les fichiers disparus sont
écartés avant la préparation du stack.

L’orchestration est portée par
[`SessionStackingProcessor`](../../../../lib/light_stacking.py), un traitement
fondé sur l’interface commune `processor`. `LightProcessor` orchestre la
session, rassemble les sorties calibrées et appelle ce processeur, qui vérifie
les layouts FITS, prépare les entrées et délègue les étapes d’alignement, de
sélection et d’empilement à
[`run_stack`](../../../../lib/drizzle.py). Une entrée unique est renvoyée sans
lancer le moteur de stack.

Le groupe majoritaire de même structure FITS est conservé : nombre de canaux,
largeur, hauteur et `BITPIX`. Les structures différentes et les fichiers
illisibles sont comptés séparément. Si aucun fichier n’est lisible, ce contrôle
ne réduit pas les entrées ; la lecture ultérieure peut alors échouer.

Une seule entrée compatible est retournée directement, sans exécuter les
étapes de mesure, de filtrage ou d’empilement qui suivent. Avec un profil à
[extraction R/GB](../filter/stacking/RGB_EXTRACTION.md), l’empilement échoue
plutôt, sans rapport de stack : seul le journal le signale.

Si une seule pose reste **après** sélection ou contrôle géométrique ultérieur,
le traitement saute les étapes de séquence et l'empilement. Il publie cette
pose au chemin attendu, avec dématriçage individuel si elle est CFA, puis
tente la résolution finale sur cette copie. En extraction R/GB, l’empilement
échoue à la place. Voir le
[parcours d'une pose unique](../filter/stacking/SINGLE_EXPOSURE.md).

## Répertoires et étapes

Les étapes sont directement sous `01_calibration/` ou son panneau, au même
niveau que `01_session/`. L’API sans racine explicite conserve son dossier
`<work_dir>/<cible>/stacking/`.

| Dossier de travail | Traitement |
|---|---|
| `02_registration/` | Liens FITS et séquence `.seq`, détection des étoiles et alignement initial par étoiles |
| `03_quality/` | Copie indépendante des séquences, sélection, contrôle des profils et pondérations |
| `04_drizzle/` | Contrôle préalable de démarrage/version Siril si Drizzle est choisi, sinon `SKIPPED.txt` |
| `05_stacking/` | Astrométrie des poses sélectionnées, repli éventuel, application des transformations, empilement et résolution finale |

Le dossier `04_drizzle/` contient `04_drizzle.commands.json` et son journal lorsque
Drizzle est retenu. Ce contrôle préalable ne teste pas les commandes de
rééchantillonnage ; leur exécution a lieu dans `05_stacking/`.
Si Drizzle n’est pas sélectionné, `04_drizzle/SKIPPED.txt` indique le mode
demandé, le résultat de chaque critère, puis les motifs détaillés avec les
mesures et seuils ayant conduit au refus. Il distingue `off` (désactivation
explicite) et le refus automatique. Les valeurs absentes sont signalées comme
indisponibles ; une erreur d’analyse est également inscrite. Ce texte reprend
le diagnostic du rapport `.drizzle.json`, sans recalculer les critères.

La séquence `.seq` est écrite avec `SirilSequence.from_files`, directement
à côté des liens vers les poses calibrées (copies si les liens échouent).
Aucune commande `convert` n’est exécutée. La préparation ne modifie ni les
pixels ni les en-têtes sources. Le générateur commun `Siril.prepare_commands`,
appelé par `run_commands`, ajoute `setext fits` à chaque en-tête ;
les corps de commandes n’ont plus à répéter ce réglage. Les images
astrométriques sont préparées plus tard sur les seules poses retenues, sans
créer de doublons `.fit` : leur coexistence rendrait la séquence ambiguë.
Les sources calibrées restent intactes. La préparation est testée sur FITS
synthétiques ; les essais astrométriques réels sont décrits dans
[la référence astrométrie](../filter/stacking/ASTROMETRY.md#5-vérifications-et-limites).
Voir la [documentation Siril sur les FITS et séquences](https://siril.readthedocs.io/en/stable/preprocessing/conversion.html).

L’alignement initial est calculé sur toutes les entrées compatibles, avant
rejet de qualité et avant répétitions de pondération :

```text
setext fits
cd <02_registration>
seqfindstar <session>_
register <session>_ -2pass -transf=<transformation>
```

La transformation stellaire est `affine` par défaut. Les mesures et matrices du `.seq` sont lues par le
modèle objet de séquence ; elles ne sont pas recalculées par Python.

Après sélection qualité et les éventuelles étapes CFA/robustes, le réglage
`enable_stack_platesolve` commande une tentative astrométrique complète sur les
seules poses restantes. En cas d'échec, toutes sont proposées à un nouvel
alignement par étoiles, sans réintroduire les poses rejetées. La référence est
choisie par qualité mesurée. La résolution du FITS empilé est ensuite tentée
indépendamment. Voir [algorithme, repli, rapports et limites](../filter/stacking/ASTROMETRY.md).

## Bandeaux de progression

Le début du stacking d’une session et chacune de ses étapes sont annoncés en
INFO par un titre entre deux lignes de `=`. Le format est commun au
[post-traitement](../../postProcess/pipeline.md#bandeaux-du-journal). Les messages
sont enregistrés dans la console et dans l’unique journal de stacking de la
session fournie, `stacking.log` à côté des étapes (API sans racine explicite :
`<travail>/<session>/stacking/<session>_stacking.log`). Les
journaux de ses sous-sessions restent réservés à leur calibration ; les
événements du stack global ne sont pas recopiés dans ces journaux.

```text
============================================================
Début du stacking : M33
============================================================
…
============================================================
Stacking — Alignement initial des images
============================================================
```

Les titres suivent l’ordre du calcul :

| Titre après `Stacking —` | Condition |
|---|---|
| Préparation des images calibrées | Préparation d’un nouvel empilement de plusieurs images |
| Alignement initial des images | Appels API de détection et d’alignement initial |
| Contrôle de qualité, sélection et pondération | Après réussite de l’alignement initial |
| Analyse et choix du Drizzle | Après la sélection des poses |
| Vérification de la compatibilité Drizzle | Si l’analyse sélectionne Drizzle |
| Dématriçage et réalignement CFA | Branche standard avec sources CFA |
| Extraction R/GB et composition HOO | Filtre déclaré dont le profil à extraction R/GB est activé, à la place du dématriçage |
| Réalignement robuste | Branche standard avec réalignement robuste actif |
| Astrométrie des poses sélectionnées | Si `enable_stack_platesolve` est actif, après les sélections |
| Image unique, empilement ignoré | Une seule pose retenue, avant toute nouvelle étape de séquence |
| Application de l’alignement, avec la mention `avec Drizzle` si actif | Avant le rééchantillonnage final |
| Préparation des pondérations finales | Après réussite de l’application de l’alignement |
| Empilement final | Après préparation réussie de la séquence finale |
| Recadrage à la zone couverte par toutes les poses | Après réussite de l'empilement |
| Résolution astrométrique du stack final | Après réussite de l'empilement, même si l'essai initial est désactivé |
| Couches des composantes R/GB | Extraction R/GB, après la résolution du stack final |
| Résolution astrométrique de l’image unique | Après publication d'une pose unique issue de la sélection |

Les étapes optionnelles ou non atteintes après un échec n’affichent pas de
bandeau. Si le résultat est déjà à jour, le script annonce
`Réutilisation du stack existant : <session>`, sans annoncer les étapes de calcul.
En simulation, le bandeau est `[DRY-RUN] Stacking prévu : <session>`.
Une entrée unique retourne directement son image, sans bandeaux de sous-étapes.

## Sélection et pondération

Dans `03_quality`, les contrôles géométriques, la validité des mesures, les
filtres FWHM, la rondeur et le nombre d’étoiles précèdent la mesure des profils
stellaires. Les seuils utilisent les poses indépendantes. Les répétitions
FWHM/rondeur sont calculées après cette sélection, mais les répétitions sont
créées seulement après le dernier rééchantillonnage, juste avant le stack.
Elles utilisent des liens vers les FITS alignés et conservent l’association aux
images sources : une pose n’est dématricée ou rééchantillonnée qu’une fois par étape.

Les valeurs par défaut, formules et bilans par critère sont centralisés dans
[la référence de sélection](../filter/stacking/IMAGE_SELECTION.md). Le contrôle
[R80 et allongement](../filter/stacking/STELLAR_PROFILE_FILTER.md) est appliqué
aux pixels des seules poses restantes.

## Choix Drizzle et branche standard

L’analyse du dithering, de la couverture, de l’échantillonnage et des ressources
porte sur les poses sélectionnées. Les modes `off`, `auto` et `force` sont
décrits dans [la référence Drizzle](../filter/stacking/DRIZZLE_SPECIFICATION.md).

Lorsque Drizzle est actif, les transformations initiales contrôlées sont
remplacées par les transformations astrométriques si l'essai complet réussit,
ou recalculées par étoiles en cas de repli, puis appliquées avec ses paramètres.
Dans la branche standard, une source CFA est
dématricée puis réalignée dans `04_debayer_registration.commands.json`. Le `.seq` produit
est contrôlé avant d’appliquer cette transformation. La séquence de travail est
réduite aux poses indépendantes retenues avant le dématriçage ; les fichiers
rejetés ne sont donc pas traités, même si Siril ignore les exclusions lors de
`calibrate`. Le dématriçage utilise au plus quatre threads pour limiter les
allocations simultanées. Cette limite est locale au processus de cette étape.

Avec un [filtre multibande](../MULTIBAND_FILTERS.md) dont le profil à extraction R/GB est activé, la
branche d’[extraction R/GB](../filter/stacking/RGB_EXTRACTION.md) remplace le
dématriçage, avec ou sans Drizzle : `seqextract_HaOIII`, composition des poses
`hoo_` puis nouvel alignement contrôlé (`04_rgb_extraction` et
`04_hoo_registration`). Avec Drizzle, l’échelle vaut alors 2. Après la
résolution du stack, le plan rouge est réaligné sur le bleu-vert et deux
couches monochromes sont publiées. Le filtre du groupe entre dans les réglages
mémorisés du stack.

Le réalignement robuste, actif si le réglage Python `robust_realign` n’est pas
désactivé, applique un premier alignement puis recalcule les transformations
dans `04_realign.commands.json`. Un nouveau contrôle géométrique précède le dernier
rééchantillonnage. Les seuils de qualité ne sont pas réappliqués à ces étapes.
Une entrée déjà exclue ne peut pas être réintroduite par un nouvel alignement.

## Commande d’empilement

`04_applyreg.commands.json` applique l’alignement avec `seqapplyreg -filter-included` aux
poses indépendantes. Python ajoute ensuite les répétitions de pondération par
liens symboliques, selon les poids initiaux (sans recalcul après les rejets
supplémentaires). `04_stacking.commands.json` empile les entrées incluses de cette séquence.
Le cadrage est `min`
pour toutes les méthodes, avec ou sans Drizzle : Siril recadre les poses
sélectionnées sur leur champ commun à partir des données d’alignement,
avant l’empilement. Ce cadrage s’applique aussi au premier rééchantillonnage
du réalignement robuste, pour éviter de conserver les bordures du champ étendu.

Le recadrage principal est assuré par Siril via
`seqapplyreg <séquence> -filter-included -framing=min`. Ce cadrage ignore la
correction des distorsions appliquée après une astrométrie réussie ; le stack
est donc ensuite [recadré à la zone couverte par toutes les poses](../filter/stacking/COVERAGE_CROP.md),
ce qui retire les bords vides résiduels de quelques pixels. Les images rejetées avant chaque application
des transformations ne participent pas à son cadrage. Un rejet ultérieur ne
peut pas restituer une zone déjà retirée lors d’un cadrage précédent.
La mosaïque optionnelle conserve son cadrage `max`, adapté à l’assemblage
de champs différents.

| Choix | Commande finale construite |
|---|---|
| `--stack-method median` | `stack <alignée> median -output_norm -out=<sortie> -filter-included` |
| Méthode non médiane, rejet `none` | `stack <alignée> mean -output_norm -out=<sortie> -filter-included` |
| Méthode non médiane, autre rejet | `stack <alignée> rej <type> <bas> <haut> -output_norm -out=<sortie> -filter-included` |

La CLI accepte `sum`, mais le constructeur du stack final n’a pas de branche
somme distincte : il suit le chemin non médian du tableau.

`<type>` est la lettre de rejet de Siril : `s` pour `sigma`, `l` pour `linear`,
`w` pour `winsorizedsigma` et `winsor`, `p` pour `percentile`. Sans lettre,
Siril appliquerait son rejet winsorisé quelle que soit l’option choisie. Un
autre nom, ou des seuils `percentile` hors de l’intervalle de 0 à 1 que Siril
exige, sont refusés au lancement de `lightProcess`, avant la calibration.

Les seuils par défaut sont 3 (bas) et 5 (haut). Le rejet compare chaque
pixel aux mêmes pixels des autres poses. Autour d’une étoile brillante, les ailes
varient d’une pose à l’autre avec le seeing ; un seuil haut de 3 retire les
ailes des poses les plus étalées et creuse un anneau sombre autour des
brillantes ; le seuil haut de 5 limite cet effet. `--rejection-param2` règle
ce seuil.

Le succès demande que Siril termine correctement et que le FITS final existe.
Le rapport est alors marqué `completed` ; les échecs conservent leurs raisons.
Voir [les sorties et la reprise](OUTPUTS.md).

Les transferts entre étapes copient les métadonnées scientifiques et
référencent les FITS ; ils omettent les pages HTML, également dans les
sous-dossiers. Les index sont régénérés à partir des résultats propres à
chaque étape. Les nettoyages des anciens dossiers `input/output` restent
réservés à l’API historique : une racine explicite n’est pas traitée comme
l’ancienne enveloppe `stacking/`.
