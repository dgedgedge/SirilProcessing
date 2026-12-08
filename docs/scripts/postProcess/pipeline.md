# Processeur complet et enchaînement depuis lightProcess

[postProcess](README.md) › Pipeline commun

Place dans le traitement : [processus en sept étapes](../../process/README.md).

## Responsabilité et interface

[`PostProcessingProcessor`](../../../lib/postprocess.py) hérite de
[`processor`](../../../lib/processor.py). Il porte l’exécution complète qui
était dans `bin/postProcess.py` : séquence scientifique, journal par image,
diagnostics de qualité et du gradient, puis exports FITS et
JPEG, puis annotation finale PNG. Les deux scripts appellent cette même classe en mémoire.

La [couleur finale adaptative](final-color.md) est activée par défaut entre
AutoGHS et les exports. Son rapport autonome porte le numéro `06_final_color` ; elle
réutilise le fond GHS et les étoiles rendues, puis recompose la sortie colorée.
Les exports `_ghs.fits/.jpg` conservent le rendu avant saturation ; les sorties
finales portent `_saturated.fits/.jpg` et `_saturated_annotated.png`.
`--color-only` saute aussi StarNet et GHS, conserve leurs couches et les audits
amont, puis réexporte les FITS/JPEG et l'annotation. Il ne réinitialise que le
travail de la passe couleur et ne crée pas de nouvel instantané linéaire.

La [protection énergétique](power-guard.md) appartient aux scripts de lancement.
`postProcess.py` détient un contexte pour le traitement complet de son image ;
`lightProcess.py` en détient un seul pour la calibration, le stacking, la
mosaïque éventuelle et les post-traitements avec leurs exports. L’appel direct
au processeur ne demande aucun profil système ni inhibition de veille.

`_PostProcessorSequence` reste l’enfant qui orchestre les traitements et leurs
moteurs. Les algorithmes ne sont pas copiés dans les points d’entrée.
Voir [la séquence et la liaison des paramètres](../lightProcess/treatments/postprocess/SEQUENCE_PROCESSOR.md).

Le contrat est `post_process(input_path, output_path, args=None)` :

- `input_path` est le FITS linéaire du stack ou de la mosaïque ; les
  [prérequis AutoGHS](auto-ghs.md#prérequis-et-entrée) s’appliquent si cette étape
  reste active, notamment l’exigence RGB et Siril 1.4/StarNet V2.
- `output_path` est un rapport JSON, jamais un répertoire. Son nom sans
  extension détermine le dossier des étapes et les exports `.fits`/`.jpg`.
- `args` surcharge les paramètres uniquement pour cet appel. Sans surcharge,
  les valeurs liées ou mémorisées par `set_from_args` sont utilisées.
- Le résultat retourné contient `status: SUCCESS`, `output_image`,
  `report_path`, `steps_dir`, `quality_preview_path` et `treatments` ;
  `output_jpeg` est ajouté si AutoGHS ou la passe couleur a fourni un JPEG.

Le JSON sur disque conserve son schéma historique : une clé par traitement,
comme `gradient`, `photometry`, `aberration`, `restoration`, `autoghs`, `final_color` et `annotation`. Il correspond au
contenu de `treatments` dans l’enveloppe retournée. Le consommateur suivant
reçoit le FITS exporté grâce à `output_image`.

`report_path_for(image, output_arg=None)` fournit le nom standard
`<image>_postprocess.json` à côté de l’image, ou dans le répertoire demandé.
Comme pour le CLI historique, un ancien chemin de rapport passé en second
argument sélectionne uniquement son parent.

<a id="sequence-postprocessing-couleur"></a>
<a id="sequence-du-post-traitement-et-des-couches-couleur"></a>

## Principe et séquence des images

Le [principe du post-traitement et son diagramme de séquence](principle.md#sequence-postprocessing-couleur)
sont présentés dans **Présentation → Principe du post-traitement**. Ils
détaillent les deux couches AutoGHS, la couleur du fond sans étoiles et la
recomposition de l'image complète avant publication.

## Bandeaux du journal

Le début du post-traitement et chaque étape active sont annoncés en INFO avec
un titre entre deux lignes de `=`. Le même format est écrit dans la console et
dans le journal propre à l’image, depuis postProcess comme depuis lightProcess :

```text
============================================================
Début du post-traitement : M31_mosaic.fits
============================================================
…
============================================================
Post-traitement — étape 01 : Correction du gradient
============================================================
```

L’exemple correspond à un lancement autonome. Les numéros suivent les rapports,
même si une étape est désactivée ; dans l’arborescence numérotée, ils reprennent
ceux des [répertoires du processus](../../process/README.md#etapes) :

| Titre de l’étape | Lancement autonome | Arborescence numérotée |
|---|---|---|
| Correction du gradient | `01` | `03` |
| Étalonnage photométrique des couleurs | `02` | `03` |
| Aberration Remover | `03` | `04` |
| Comparaison des chaînes de restauration | `04` | `05` |
| Déconvolution, sans comparaison des chaînes | `04` | `05` |
| Débruitage, sans comparaison des chaînes | `05` | `05` |
| Rendu final AutoGHS et étoiles | `06` | `06` |
| Couleur finale adaptative | `06` | `07` |

En lancement autonome, la couleur partage le numéro `06` avec AutoGHS, comme son
rapport `06_final_color.json`.
Une étape désactivée n’affiche pas de bandeau. Les réglages, chemins d’entrée
et diagnostics restent sous le titre de l’étape concernée.

Les [sous-étapes de restauration](restoration.md#sous-étapes-dans-les-journaux)
utilisent des lignes de `-` : préparation, calculs des moteurs, contrôles finaux,
puis classement et publication. Cette présentation les distingue des grandes
étapes encadrées par `=`.

## Paramètres et calcul identiques

Les deux scripts enregistrent `PostProcessingProcessor` avec `Config.register`
avant le parsing, puis lient les paramètres avant l’instanciation. La classe
déclare `_PostProcessorSequence` par `parameter_children` ; la récursion conserve
les instantanés des étapes et des moteurs créés tardivement.
L’option `--postprocess` de `lightProcess`, qui active ce pipeline final, est
déclarée par son orchestrateur `LightProcessor` plutôt que par le traitement
réutilisé `PostProcessingProcessor`.

Les options de correction du gradient, photométrie, restauration, étoiles,
AutoGHS et calcul CPU/GPU ont les mêmes noms, défauts et règles de priorité :
**CLI > JSON sauvegardé > défaut local**. AutoGHS reste actif par défaut et
`--compute-backend` reste en `auto`. Le gradient de mosaïque et celui du
post-traitement partagent leurs réglages `--gradient-*`, déclarés une seule fois.
`--no-mosaic-gradient` et `--disable-gradient` contrôlent séparément leurs
activations.

Les scripts restent responsables de `--config`, de la console et de `-S`.
`prepare_config_save(args)` résout le chemin StarNet découvert avant une
sauvegarde demandée avec AutoGHS actif ; `Config.save_requested` l’enregistre
avec les autres options. Dans lightProcess, cette préparation n’est appelée
que si le post-traitement est activé. Une erreur de résolution ou de sauvegarde
arrête le lancement avant les calculs. Le processeur ne parse pas `sys.argv`,
ne sauvegarde pas la configuration et ne change pas celle de son appelant.

## Activation dans lightProcess

```bash
# Calibration, stack, puis même post-traitement que postProcess.sh
bin/lightProcess.sh /chemin/M33 --postprocess

# Même enchaînement avec réglages de rendu mémorisés explicitement
bin/lightProcess.sh /chemin/M33 --postprocess \
  --compute-backend auto --ghs-chroma enhanced --ghs-dynamic-target 0.8 -S

# Assemblage linéaire des panneaux, puis rendu de la mosaïque finale
bin/lightProcess.sh /chemin/nord /chemin/sud \
  --mosaic --mosaic-name M33 --postprocess

# Désactiver un enchaînement enregistré dans la configuration
bin/lightProcess.sh /chemin/M33 --no-postprocess
```

`--postprocess` / `--no-postprocess` est propre à lightProcess. Le défaut est
**activé** : une commande habituelle enchaîne sans ajouter d’option.
`--no-postprocess` désactive cet enchaînement et `--postprocess` l’impose,
notamment face à une désactivation enregistrée dans le JSON.
`-S` mémorise le booléen `enable_postprocess`. Les paramètres des
traitements suivent le même fichier partagé que le lancement autonome.
`postProcess.py` invoque toujours le processeur demandé, indépendamment de ce
booléen d’enchaînement.

Sans mosaïque, l’unique stack final disponible est traité une fois, y compris
un stack réutilisé depuis le cache. Avec `--mosaic`, seule l’image finale
validée par l’assemblage est traitée : les panneaux d’entrée restent linéaires.
Si la mosaïque échoue, aucun rendu des panneaux n’est lancé à sa place.

`--dry-run` annonce le post-traitement sans appeler le processeur ni les moteurs.
Comme pour les autres options, une sauvegarde explicitement demandée avec `-S`
reste possible en simulation.

## Produits, erreurs et limites

Avec lightProcess, le relais est `<sortie>/M33/02_mosaic/image.fits` et les
traitements suivent [le plan numéroté](../lightProcess/output-layout.md) :
photométrie sous `03_photometrie`, correction optique sous
`04_aberration_remover`, restauration sous `05_restoration`, GHS sous
`06_autoghs` et couleur sous `07_color`. Le rapport global est
`07_color/postprocess.json`, avec son journal et son manifeste de reprise.
Le résultat publié est `<sortie>/M33/M33.fits`, accompagné du JPEG et du PNG
annoté lorsqu'ils sont produits. La mosaïque suit exactement le même relais.

Le CLI autonome reconnaît ce relais et la racine numérotée ; les autres appels
conservent leur convention historique décrite dans les [sorties](README.md#rapports-images-et-journaux).

Les FITS de calibration, les stacks et la mosaïque linéaire sont conservés.
L’activation du post-traitement ne change pas leurs critères de cache ; elle
relance le post-traitement demandé avec ses réglages actuels. Les dossiers
déterministes des étapes sont réinitialisés suivant leurs règles habituelles.

Une erreur du processeur est journalisée puis propagée après fermeture de son
journal. Le script libère sa protection énergétique à la sortie de son contexte,
y compris après une erreur ou une interruption. Le CLI autonome traduit l’erreur en code 1
(130 pour une interruption clavier). Dans lightProcess, un échec ou une sortie
finale absente entraîne le code 1. Les sources et produits partiels restent disponibles.

Les tests `test_postprocessing.py` vérifient les paramètres, la conservation du
contrat JSON, les exports communs, la fermeture du journal et la protection
détenue par le CLI autonome. Les tests
`test_session_pipeline.py` vérifient la sélection des produits, le cache,
la simulation, les échecs et le contexte unique de protection du script complet.
Les tests avec moteurs simulés ne remplacent pas
une validation astrophotographique complète sur plusieurs acquisitions.

## Annotation après publication

La dernière étape appelle `FinalImageAnnotator` sur le FITS final exporté.
Elle produit par défaut le [PNG avec encart de prise de vue](annotations.md),
son audit et la clé `annotation` du rapport global. L’enveloppe retournée
contient `output_annotated_image` en cas de réussite. La séquence enregistre d'abord les traitements scientifiques ; l'orchestrateur
complète ensuite le rapport global avec l'annotation. Une erreur d'annotation
peut donc laisser le rapport scientifique sans cette dernière clé, ainsi que les
exports déjà produits. Vérifier le code de sortie et le journal pour confirmer
la réussite de l'ensemble.

## Relance du rendu seul

`--autoghs-only` sélectionne seulement `AutoGHSFinalRenderer` dans la séquence
standard et l'active pour cet appel. Les aperçus de qualité linéaire sont sautés ;
la saturation, les exports et l'annotation suivent. La saturation est activée
pour cet appel même si le JSON la désactive ; `--disable-final-color` l'écarte
explicitement. Les options `only` définissent le point de reprise et exécutent
la suite du processus. Le paramètre n'est pas sauvegardé.
Voir [l'exemple et les contraintes d'entrée](README.md#relance-autoghs-seul).

`--restoration-only` retire de la séquence standard le gradient, la
photométrie et Aberration Remover ; `PostProcessResume.load_restoration`
retrouve l'entrée enregistrée de la restauration et les rapports amont, qui
sont repris dans le point de reprise avant AutoGHS et dans le rapport final.
Voir [ses conditions](README.md#relance-restauration).

La reprise conserve l'entrée et la sortie de la commande complète.
`lib.postprocess_resume.PostProcessResume` retrouve et vérifie le FITS préparé
avant la remise à zéro du travail AutoGHS. L'orchestrateur conserve les clés des
étapes amont du rapport et remplace `autoghs`, `annotation` et la passe couleur
(sauf désactivation explicite). Un ancien résultat couleur n'est pas conservé implicitement.
Un point de reprise est enregistré **avant AutoGHS**, puis la provenance est
actualisée après réussite ; elle comprend les chemins absolus, tailles et dates
des fichiers source et préparé. Ainsi, un échec du rendu n'exige pas de disposer
déjà des exports finaux pour relancer `--autoghs-only`.
Pour un ancien traitement sans rapport global ni manifeste, les rapports
d'étapes peuvent permettre la reprise : leurs chemins explicites doivent former
une chaîne depuis la source jusqu'à l'entrée enregistrée d'AutoGHS. Les fichiers
doivent exister et ne pas avoir été modifiés après leurs rapports. Cette
compatibilité fondée sur les chemins et dates n'est pas une preuve d'intégrité
cryptographique. Une chaîne incohérente ou absente reste bloquante. Depuis
lightProcess, `lightprocess_final_images.json` retrouve les mêmes produits finaux
avant tout travail de calibration/stacking/mosaïque, même pour un stack à une pose.

## Audit des durées

Les appels des étapes actives sont chronométrés ; leur
`processing_duration_seconds` est présent dans le rapport enfant et dans le
rapport global. La restauration détaille ses préparations, calculs distincts,
contrôles finaux et réutilisations de cache. Les moteurs distinguent aussi le
calcul et la qualité. Voir les [champs, unités et limites](timings.md).
