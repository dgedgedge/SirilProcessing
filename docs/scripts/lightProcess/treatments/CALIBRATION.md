# Découverte, regroupement et calibration

[Documentation](../../../README.md) › [lightProcess](../README.md) › [Traitements](README.md)

Étape du processus : [01 — calibration](../../../process/01_calibration.md).


## Découverte des acquisitions

Chaque chemin fourni est une session. S’il contient directement `light/` ou
`Light/`, il constitue son unique sous-session. Sinon, le script cherche les
sous-sessions dans ses sous-répertoires immédiats contenant ce dossier. La
recherche n’est pas récursive au-delà de ce niveau.

Dans chaque sous-session, les acquisitions sont les fichiers `.fit`, `.fits`,
`.FIT` et `.FITS` directement présents dans `light/` ou `Light/`. Les flats
sont recherchés de même dans `flat/` ou `Flat/`. Les listes sont triées.

## Métadonnées et groupes

Un light doit posséder des métadonnées exploitables : date d’observation,
exposition, température, gain, type d’image, caméra et binning sur les deux
axes. Les fichiers identifiés comme darks ou bias sont ignorés dans les lights.
Les rejets sont comptés dans les statistiques de sous-session.

La clé de groupe rassemble caméra, température arrondie selon la précision
configurée (pas de **0,5 °C** par défaut), exposition, gain, offset et binning,
au même format que les masters darks
([clé de groupe](../../darkLibUpdate/GUIDE.md#cle-de-groupe)). L'offset vient du
mot-clé `OFFSET` arrondi à l'entier ; sans ce mot-clé, le segment `_O<offset>`
est omis de la clé.
`--temperature-precision` règle ce pas et la tolérance de recherche des masters
darks ; cette option est déclarée par `SequenceCalibrationProcessor`.
Chaque groupe est calibré séparément.
Le premier light du groupe sert de référence pour chercher les masters ; la
recherche du master dark prend toutefois la température médiane du groupe.

## Recherche du master dark

`--dark-lib` indique la bibliothèque parcourue pour trouver les masters ; son
chemin est un paramètre de `SequenceCalibrationProcessor`.
Avec les darks activés, le script examine d’abord le dossier `dark/` ou
`Dark/` situé à côté de `light/` dans la sous-session. S’il contient exactement
un fichier, et que celui-ci porte une extension `.fit`, `.fits`, `.FIT` ou
`.FITS`, il constitue un candidat prioritaire. Les sous-dossiers sont ignorés ;
un fichier supplémentaire, même non FITS, exclut ce candidat. Si les deux
répertoires existent, `dark/` est prioritaire.

Le candidat local doit satisfaire les mêmes contrôles de métadonnées que les
darks de la bibliothèque. Il est utilisé tel quel, sans empilement ni modification
du fichier source. Il permet de travailler sans bibliothèque existante. S’il
est absent, invalide ou incompatible, la recherche continue dans la bibliothèque.

Le script parcourt récursivement la bibliothèque à la recherche d’un FITS
valide identifié comme dark, de même caméra, exposition et binning, avec une
différence maximale de **1 entre les gains arrondis à l’entier**, pour les
lights comme pour les flats. La température de référence est la médiane du
groupe pour les lights, celle du premier flat retenu pour les flats. Son écart
avec la température nominale du master (`CCD-TEMP`, arrondie au pas lors de
sa création) ne doit pas dépasser la précision de température. L’égalité des
températures arrondies refuserait deux valeurs voisines situées de part et
d’autre d’une limite de pas : au pas de 0,5 °C, un light à −9,6 °C (groupe
`T-9.5`) accepte ainsi le master `T-10.0`, à 0,4 °C. Les darks d’un master
couvrent eux-mêmes un demi-pas autour de sa valeur nominale : l’écart avec
ces darks peut donc atteindre une fois et demie la précision (0,75 °C au pas
de 0,5 °C) lorsque aucun master plus proche n’existe. Cette tolérance ne change
pas les groupes de lights ni ceux de la bibliothèque. Si les deux en-têtes
portent un `OFFSET`, les offsets doivent être égaux ; s'il manque d'un côté,
l'offset n'est pas comparé. De même, si les deux en-têtes portent une commande
`STACKCMD`, leur compatibilité est aussi vérifiée. Parmi les masters
compatibles de la bibliothèque, le plus proche en température est retenu ; à égalité, le premier
dans l’ordre des chemins. Aucun classement par date ou nombre de darks n’est
appliqué à cette recherche. Le nom du groupe et de son dossier calibré garde
la température arrondie du light.

Sans correspondance, le groupe ne peut pas être calibré avec dark et est
signalé en échec. `--no-dark` désactive cette recherche et cette soustraction,
pour les lights comme pour les flats. Les masters sont produits par
[darkLibUpdate](../../darkLibUpdate/README.md).
Cette option est déclarée par `SequenceCalibrationProcessor` ; celui-ci résout
le mode `use_dark` et le transmet au moteur de commandes de calibration.
`LightProcessor` orchestre la recherche des masters sans recevoir ce réglage à
son instanciation.

## Sélection et préparation des flats

Les flats sont activés par défaut (`use_flat: true` en JSON). L'option
`--no-flat`, déclarée par `SequenceCalibrationProcessor`, désactive leur
recherche, leur calibration et leur application, même s'ils sont présents.
`--flat` les réactive et prime sur une configuration qui les désactive.
Ce réglage est indépendant de `--no-dark` et peut être sauvegardé avec `-S`.

Le mode de flats est enregistré dans `calibration_settings.json` auprès des
FITS calibrés. Un changement de mode déclenche leur recalcul avant le stacking.
Les anciennes sorties sans ce marqueur restent réutilisables en mode normal ;
`--no-flat` impose leur recalibration. Un marqueur invalide impose également
un recalcul. Le mode simulation annonce les opérations sans écrire ce fichier.

Les flats doivent avoir des métadonnées valides et un type contenant `flat`.
La compatibilité avec les lights porte sur la caméra, le gain arrondi et le
binning. Leur température et leur durée d’exposition n’ont pas à être celles
des lights.

Si plusieurs durées de flats existent, le sous-groupe majoritaire est conservé,
avec regroupement de l’exposition arrondie à six décimales. Un seul master dark
adapté à ces flats est recherché lorsque les darks sont actifs. Une absence de
ce dark empêche de terminer le groupe ; l’absence de flats compatibles permet
de poursuivre sans correction par flat.

Les opérations Siril sont :

```text
convert <flats> -out=<travail>/flat_process
calibrate <flats> -dark=<dark_flat> -cc=dark -cfa
stack pp_<flats> median -norm=mul -out=<master_flat>
```

Avec `--no-dark`, la commande `calibrate` des flats est omise et `stack` utilise
la séquence convertie directement. Si les lights calibrées du groupe sont
réutilisables, cette étape n’est pas exécutée. Lorsqu’une nouvelle calibration
est nécessaire, le master flat est recréé à partir des flats sélectionnés ; sa
seule présence sur disque ne déclenche pas une réutilisation indépendante.

## Calibration des lights

Les entrées du groupe sont préparées dans une séquence de travail, puis
converties dans `process/`. La commande dépend des masters disponibles :

| Calibrations | Arguments de `calibrate <lights>` avant choix du dématriçage |
|---|---|
| Dark et flat | `-dark=<dark> -flat=<flat> -cc=dark -cfa -equalize_cfa` |
| Dark seul | `-dark=<dark> -cc=dark -cfa` |
| Flat seul | `-flat=<flat> -cfa -equalize_cfa` |
| Sans dark ni flat | `-cfa` |

En mode `--drizzle off`, la commande contient aussi `-debayer`. En mode `auto`
ou `force`, cet argument est omis pour conserver le CFA natif jusqu’à la
décision de stacking. Une calibration RGB en cache peut donc nécessiter une
reconstruction si les sources sont CFA et que le mode demande le CFA natif.

Siril refuse `calibrate` sur une séquence d'une seule image. Un groupe d'une
seule pose est donc calibré par `calibrate_single <séquence>_00001.fits` sur
l'image convertie, avec les mêmes arguments ; la sortie `pp_<séquence>_00001`
garde le nom attendu par l'export. L'extension est indispensable : le nom du
groupe contient la température (`T0.0`, `T-10.0`), et sans extension Siril
prend ce point pour celui d'une extension, puis ne trouve pas l'image.

## Export

Python copie les sorties `pp_light_*.fit(s)` de `process/` dans le dossier
`<sous-session>_<groupe>_calibrated`. Le nom du groupe comprenant l'offset,
les dossiers calibrés créés avant son ajout à la clé portent un nom sans
`_O<offset>`. Avant de traiter chaque sous-session, et donc avant la calibration
et la collecte de `--force-stacking`, qui reprend les `pp_*.fit(s)` de tous les
dossiers `*_calibrated`, un tel dossier est renommé
([`normalize_calibrated_dir_names`](../../../../lib/light_calibration.py)) :

| Cas | Effet |
|---|---|
| Poses `pp_*` d'un même `OFFSET` (Siril le recopie de la light) | Dossier, poses et séquence `.seq` renommés d'après la clé actuelle : poses reprises, sans recalibration. La sélection Siril est conservée ; une `.seq` illisible ou non réécrite garde son ancien nom (avertissement) et la séquence est reconstruite à partir des poses, toutes incluses |
| Nom cible déjà pris | Suffixe `.obsolete` : écarté de la collecte, jamais supprimé ; le dossier cible est repris tel quel |
| Plusieurs offsets, ou poses avec et sans `OFFSET` | Suffixe `.obsolete` ; les groupes sont recalibrés, un dossier par offset |
| Poses sans `OFFSET` | Nom inchangé : c'est déjà celui de la clé |
| Aucune pose `pp_*` | Ignoré |

Sans ce renommage, le groupe serait recalibré dans un second dossier et
`--force-stacking` empilerait deux fois les mêmes poses. En simulation
(`--dry-run`), le renommage est seulement annoncé. Les poses et la séquence
sont renommées avant le dossier : si le renommage du dossier échoue après
elles, le lancement suivant le termine. Un renommage refusé par le système
(erreur) ou impossible faute de nom libre, la cible et `.obsolete` existant
déjà (avertissement), laisse le dossier en place : s'il persiste, le supprimer
à la main. Python exporte
également la séquence des sorties, via les
objets [SirilSequence et SequenceImage](../reference/SIRIL_SEQUENCE.md).
Cette conservation relève de
[`SequenceCalibrationProcessor.save_calibrated_sequence`](../../../../lib/light_calibration.py) :
elle copie la sélection Siril si elle existe, ou la reconstruit avec les indices
réels et le nombre de plans des FITS exportés. Les pixels sources ne sont pas
modifiés par cet export. Les copies finales restent utilisables après nettoyage
des liens de travail.

Le groupe produit des images calibrées, sans alignement ni empilement
intermédiaire. Leur sélection pour le stack est décrite dans
[la phase suivante](STACKING.md).

## Orchestration des étapes

La découverte des groupes et la sélection de leurs masters restent orchestrées
par [`LightProcessor`](../../../../lib/lightprocessor.py). L'exécution d'un
groupe est déléguée à
[`SequenceCalibrationProcessor`](../../../../lib/light_calibration.py), un
traitement fondé sur l'interface commune `processor`. Lorsqu'il reçoit des flats
compatibles, il appelle récursivement
[`MasterFlatProcessor`](../../../../lib/light_calibration.py) avant de calibrer
les lights. La préparation des séquences, l'appel Siril, l'export et le nettoyage
font partie de ces étapes.

Chaque lot d’appels API est soumis au service
[`Siril.run_commands`](../../../../lib/siril.py), qui ajoute
automatiquement `requires 1.4.4`, `setcpu` et `setext fits` à la session. Cette
version minimale s’applique aussi à la calibration et à la création des masters.
Un code de sortie Siril non nul déclenche une erreur fatale avec le chemin du
journal associé ; la calibration du groupe ne peut pas se poursuivre.

Les paramètres propres au parcours CLI restent déclarés par `lightProcess` ;
les classes de calibration reçoivent les réglages résolus et les données du
groupe au moment de leur exécution. Cette séparation permet d'ajouter des
comportements transverses aux traitements sans déplacer la sélection des
masters. La mesure générique de durée d'exécution n'est pas encore activée.

## Étapes dans le journal

Chaque groupe nécessitant un calcul annonce en INFO, dans cet ordre :

```text
=== Création du master flat : 100 flats — groupe <groupe> ===
Master dark des flats : <chemin>
Master flat créé : <chemin>
=== Calibration des lights avec master dark + master flat : 61 images — groupe <groupe> ===
Master dark des lights : <chemin>
Master flat des lights : <chemin>
Calibration terminée : 61 FITS calibrés dans <dossier>
```

Le titre de calibration nomme uniquement les masters effectivement utilisés.
Sans flat compatible, le journal l’indique et n’annonce pas de création de
master flat. Une reprise affiche `=== Réutilisation des lights déjà calibrées :
groupe <groupe> ===`, sans annoncer de nouveau traitement des flats ou lights.
En simulation, les titres sont précédés de `[DRY-RUN]`.

Les caractéristiques caméra, température, exposition et gain, les répertoires
d’entrée, la préparation des séquences et les détails de leur export sont
disponibles avec `--log-level DEBUG`. Les paramètres d’empilement ne sont pas
affichés comme paramètres de calibration : l’empilement intervient ensuite.
Voir [les journaux et rapports](OUTPUTS.md#lecture-des-journaux-et-rapports).
