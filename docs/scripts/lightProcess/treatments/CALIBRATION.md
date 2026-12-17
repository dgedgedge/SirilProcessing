# Découverte, regroupement et calibration

[Documentation](../../../README.md) › [lightProcess](../README.md) › [Traitements](README.md)

Étape du processus : [01 — calibration](../../../process/01_calibration.md).


## Découverte des acquisitions

Le répertoire fourni est validé en entier avant tout calcul : session unique,
sessions, ou panneaux et sessions avec `--mosaic`. Les règles et les messages
d’erreur sont décrits dans [la structure d’entrée](../SESSIONS.md).

Dans chaque session (« sous-session » dans le journal), les acquisitions sont
les fichiers `.fit`, `.fits`, `.FIT` et `.FITS` directement présents dans
`light/` (ou `Light/`, `lights/`, `Lights/`). Les flats d’un niveau sont lus de
même, directement dans `flat/`, `Flat/`, `flats/` ou `Flats/`. Les listes sont
triées.

## Métadonnées et groupes

Un light doit posséder des métadonnées exploitables : date d’observation,
exposition, température, gain, type d’image, caméra et binning sur les deux
axes. Les fichiers identifiés comme darks ou bias sont ignorés dans les lights.
Les rejets sont comptés dans les statistiques de sous-session.

La clé de groupe rassemble caméra, groupe de température, exposition, gain,
offset et binning, au même format que les masters darks
([clé de groupe](../../darkLibUpdate/GUIDE.md#cle-de-groupe)). Le groupe de
température de centre `c` réunit les températures de `[c − l/2 ; c + l/2[`, où
`l` est la largeur fixée par `--temperature-precision` (**1 °C** par défaut) :
−9,5 °C appartient au groupe `T-9.0`, −10,4 °C au groupe `T-10.0`. L'offset
vient du mot-clé `OFFSET` arrondi à l'entier ; sans ce mot-clé, le segment
`_O<offset>` est omis de la clé. Cette option est déclarée par
`SequenceCalibrationProcessor`. Le groupe nomme les lights ; il ne décide pas de
leur compatibilité avec un master dark, qui compare les températures réelles
(section suivante). Le premier light du groupe sert de référence pour les
autres caractéristiques.

## Recherche du master dark

La sélection applique la spécification
[SPEC-001](../../../specifications/SPEC-001_COMPATIBILITE_THERMIQUE_DARKS_LIGHTS.md) :
un light n'est calibré avec un master que si sa température s'écarte d'au plus
`--temperature-tolerance` (**1,0 °C** par défaut, borne incluse) de celle de
**chacun** des darks qui ont contribué au master.

### Masters candidats

Les masters sont cherchés par niveau, du plus proche au plus lointain :

1. masters de la session, compilés depuis son dossier `dark/` (ou `Dark/`,
   `darks/`, `Darks/`) ;
2. masters du panneau (en mosaïque), puis de l'objet, compilés de la même façon ;
3. bibliothèque `--dark-lib`, parcourue récursivement.

Un dossier de darks bruts est compilé dans le dossier `master_dark` de sortie de
son niveau, jamais dans la source
([emplacements et journaux](../SESSIONS.md#calibration-par-niveau)). Les darks
y sont groupés comme en bibliothèque ; un groupe de plusieurs darks est empilé
avec les contrôles de [darkLibUpdate](../../darkLibUpdate/GUIDE.md), dont la
[médiane au-dessus du master bias](../../darkLibUpdate/ROBUST_STATISTICS_UPDATE.md#2-tests-appliqués)
quand un master bias compatible existe à ce niveau ou au-dessus ; un groupe
d'un seul dark est copié comme master. Un candidat doit être un FITS valide identifié comme dark, de même
caméra, exposition et binning, avec une différence maximale de **1 entre les
gains arrondis à l'entier**. Si les deux en-têtes portent un `OFFSET`, les
offsets doivent être égaux ; s'il manque d'un côté, l'offset n'est pas comparé.
De même, si les deux en-têtes portent une commande `STACKCMD`, elles doivent
être identiques.

### Compatibilité thermique

Chaque master porte dans son en-tête les températures extrêmes réelles de ses
darks contributeurs (`TEMPMIN`, `TEMPMAX`), leur nombre (`NDARKS`) et la version
du schéma (`TEMPSCHV`) ; un manifeste voisin `<master>.thermal.json` liste ces
darks ([métadonnées](../../darkLibUpdate/GUIDE.md#metadonnees-thermiques)). Un
master de bornes `[Dmin ; Dmax]` accepte les lights de `[Dmax − τ ; Dmin + τ]`,
où `τ` est la tolérance. Pour des lights de `[Lmin ; Lmax]`, le pire écart vaut
`max(|Lmin − Dmax|, |Lmax − Dmin|)`. Les températures sont comparées en
décimal exact, telles qu'écrites dans les en-têtes : 1,0 °C est accepté,
1,01 °C refusé.

Un master sans ces métadonnées, ou avec des bornes incohérentes, n'est jamais
retenu, même à la bonne température nominale : le journal le signale comme
« non qualifié ». Les masters produits avant SPEC-001 sont dans ce cas et
doivent être reconstruits par darkLibUpdate.

### Choix et scission

Le premier niveau qui possède un master compatible avec **tout** le groupe de
lights l'emporte. Dans ce niveau, le classement retient le plus petit pire
écart, puis le plus petit écart entre les moyennes des températures, le plus
grand nombre de darks, la plus faible amplitude du master et enfin le premier
chemin. La priorité des niveaux passe avant le classement thermique : un master
de session compatible l'emporte sur un master de bibliothèque plus proche en
température.

Si aucun master ne couvre tout le groupe, chaque light reçoit le meilleur master
compatible avec sa propre température, et les lights d'un même master forment
un sous-groupe nommé `<groupe>_D<n>` (numéroté dans l'ordre des chemins des
masters). Les extrêmes de chaque sous-groupe sont vérifiés de nouveau avant la
calibration. Un light sans master compatible n'est pas calibré : il est
signalé et compté dans les rejets de la sous-session. Une température de light
absente ou non finie exclut tout le groupe.

Chaque décision est journalisée :

```text
Groupe <groupe>_D1 (12 light(s)) : master=<chemin> niveau=bibliothèque nominal=-10 °C
darks=[-10.3 ; -9.8] lights=[-10.6 ; -10.1] écart_max=0.8 °C tolérance=1.0 °C décision=acceptée
```

Les flats d'un groupe sont calibrés par un seul darkflat, cherché à partir du
niveau qui fournit les flats (voir [les flats](#sélection-et-préparation-des-flats)) :
il doit convenir à **tous** les flats retenus, sans scission. À défaut, un
master bias les calibre.

Sans master compatible pour aucun de ses lights, le groupe ne peut pas être
calibré avec dark et est signalé en échec. `--no-dark` désactive cette recherche et cette soustraction,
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

Le mode de flats et l'empreinte des sources (master dark des lights, flats
retenus, master dark ou bias des flats, identifiés par chemin, taille et date)
sont enregistrés dans `calibration_settings.json` auprès des FITS calibrés. Un
changement de mode ou de sources déclenche leur recalibration avant le
stacking. Des sorties sans empreinte, produites par une version antérieure,
sont recalibrées une fois, puis l'empreinte est enregistrée. Un marqueur
invalide impose également un recalcul. Le mode simulation annonce les
opérations sans écrire ce fichier.

Les flats doivent avoir des métadonnées valides et un type contenant `flat`
sans `dark` ni `bias`. Un darkflat ou un bias placé dans un dossier de flats
est écarté avec un avertissement : un darkflat est un dark et se range dans
`dark/`. La compatibilité avec les lights porte sur la caméra, le gain arrondi
et le binning. Leur température et leur durée d’exposition n’ont pas à être
celles des lights.

Les flats sont cherchés du niveau le plus proche au plus lointain : session,
panneau (en mosaïque), puis objet. Le premier niveau qui fournit au moins un
flat compatible est seul retenu ; sans flat compatible nulle part, le groupe
est calibré sans correction par flat. Si plusieurs durées de flats existent, le
sous-groupe majoritaire est conservé, avec regroupement de l’exposition
arrondie à six décimales.

Lorsque les darks sont actifs, ces flats sont d'abord corrigés par **un seul**
master dark (darkflat), compatible avec chacun d'eux comme pour les lights
([compatibilité thermique](#compatibilité-thermique)). Il est cherché à partir
du niveau qui fournit les flats, vers l'objet, puis dans la bibliothèque :
session > panneau > objet > bibliothèque pour les flats de la session,
panneau > objet > bibliothèque pour ceux du panneau, objet > bibliothèque pour
ceux de l'objet. Sans darkflat compatible, un **master bias** est cherché dans
les mêmes niveaux, sans bibliothèque : même caméra et binning, gain arrondi à
une unité près, même offset s'il est présent des deux côtés ; température et
durée ne sont pas comparées. Dans un niveau, le premier master bias compatible
dans l'ordre des chemins est retenu. Sans darkflat ni master bias, le groupe
échoue ; l'absence de flats compatibles permet au contraire de poursuivre sans
correction par flat.

Les master bias sont compilés depuis les dossiers `bias/` (ou `Bias/`) de
chaque niveau, avant les darks, dans le dossier `master_bias` de sortie du
niveau. Ils sont groupés par caméra, durée, gain, offset et binning, sans
température ni contrôle statistique ; un groupe d'un seul fichier est copié
comme master.

Les opérations Siril sont :

```text
convert <flats> -out=<travail>/flat_process
calibrate <flats> -dark=<dark_flat> -cc=dark -cfa     # avec darkflat
calibrate <flats> -bias=<master_bias>                 # sinon, avec master bias
stack pp_<flats> median -norm=mul -out=<master_flat>
```

Avec `--no-dark`, la commande `calibrate` des flats est omise et `stack` utilise
la séquence convertie directement. Si les lights calibrées du groupe sont
réutilisables, cette étape n’est pas exécutée.

Le master flat est rangé dans le dossier `master_flat` du niveau qui fournit
les flats, sous le nom `master_flat_<clé>` : la clé des flats, sans
température, points remplacés par `_`. Il est accompagné d'une empreinte
`master_flat_<clé>.json` (flats et master dark ou bias des flats). Il est
réutilisé tel quel tant que cette empreinte est identique, par exemple par une
autre session qui partage les flats du panneau ou de l'objet ; sinon il est
reconstruit. Avec `--force`, il est reconstruit une fois par exécution (voir
[Sessions](../SESSIONS.md#3-calibration-par-niveau)). Sa création est ajoutée au journal `master_flat.log` du dossier
`flat_process` du niveau, dans l'arborescence de travail.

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
décision de stacking. Il l’est aussi, quel que soit le mode Drizzle, pour un
[filtre multibande](../MULTIBAND_FILTERS.md) dont le profil à extraction R/GB est activé, dont
l’[extraction R/GB](../filter/stacking/RGB_EXTRACTION.md) exige le CFA natif.
Une calibration RGB en cache peut donc nécessiter une reconstruction si les
sources sont CFA et que le mode ou le filtre demande le CFA natif. Le choix
des darks et des flats ne dépend pas du filtre ; les flats doivent avoir été
pris avec le même filtre, ce qui n’est pas contrôlé.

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

En fin de sous-session, les dossiers `*_calibrated` absents du plan de
calibration courant reçoivent eux aussi le suffixe `.obsolete` (puis
`.obsolete-2`…), sans suppression : changement de largeur des groupes, scission
entre masters, lights restés sans master, ou groupe en échec faute de dark ou
de bias pour ses flats. Une erreur imprévue pendant un groupe laisse le plan
incomplet ; rien n'est alors écarté. En simulation, ces renommages sont
seulement annoncés. Un stack final plus ancien qu'un dossier écarté est
reconstruit au lancement suivant, même si ses réglages sont inchangés : il
contiendrait sinon des poses retirées du plan.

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
