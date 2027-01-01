# 01_calibration — des poses brutes au stack

[Processus](README.md) · Suite : [02_mosaic](02_mosaic.md)

## 1. Rôle

Cette étape transforme les poses brutes d’un champ en **une image linéaire
empilée**, `stack_combined.fits`. Elle enlève les défauts propres à
l’instrument, aligne les poses, écarte les moins bonnes et combine les autres.

| Entrées | Sorties |
|---|---|
| Poses brutes (`light/`) et, si elles existent, flats (`flat/`) | `stack_combined.fits` : image linéaire du champ |
| Darks et bias bruts (`dark/`, `bias/`) de l’objet, du panneau ou de la session, puis [bibliothèque de darks](../scripts/darkLibUpdate/README.md) | `stack_combined.drizzle.json` : poses retenues, rejets et réglages |
| | `master_dark/`, `master_bias/`, `master_flat/` : masters compilés à chaque niveau |
| | Avec extraction R/GB seulement, `stack_combined_<composante>.fits` : une couche monochrome par composante, par exemple `stack_combined_Ha.fits` et `stack_combined_OIII.fits` |

## 2. Organisation du répertoire

```text
01_calibration/
  master_dark/      masters compilés depuis les dossiers de l’objet, s’ils existent
  master_bias/
  master_flat/
  01_session/       calibration de chaque session (série de poses)
  02_registration/  alignement initial
  03_quality/       sélection des poses
  04_drizzle/       décision de sur-échantillonnage
  05_stacking/      alignement final et empilement
  stack_combined.fits
```

Dans une mosaïque, chaque panneau possède ces mêmes répertoires sous
`01_calibration/<panneau>/`, du nom de son répertoire d’entrée ; les masters de
l’objet restent sous `01_calibration/`. Un champ simple les possède
directement. Chaque répertoire `master_*` n’existe qu’au niveau qui fournit les
poses correspondantes. Chaque session peut aussi avoir ses propres
`master_dark/`, `master_bias/` et `master_flat/` sous `01_session/<session>/`.
Voir [la structure d’entrée](../scripts/lightProcess/SESSIONS.md).

```mermaid
flowchart TD
    A["Poses brutes d’une ou plusieurs séries"] --> B["01_session<br/>Calibration par dark et flat"]
    B --> C["02_registration<br/>Détection des étoiles, alignement"]
    C --> D["03_quality<br/>Rejets et pondération"]
    D --> E["04_drizzle<br/>Sur-échantillonner ou non ?"]
    E --> F["05_stacking<br/>Alignement final, empilement,<br/>recadrage, astrométrie"]
    F --> G["stack_combined.fits"]
```

## 3. Sous-étapes

### 3.1. 01_session — calibration

Le répertoire fourni à la commande désigne l’**objet**. Il contient une ou
plusieurs **sessions** d’acquisition, par exemple une par nuit, ou, pour une
mosaïque, des **panneaux** qui contiennent chacun leurs sessions. Des dossiers
de darks, de flats et de bias peuvent être placés à chaque niveau : objet,
panneau ou session.

**Résolution du filtre.** Avant tout calcul, le filtre multibande de chaque
session est déterminé ; un tel filtre ne laisse passer que quelques raies
d’émission. Il n’est jamais deviné : il doit être déclaré, par l’option
`--filter` ou par un fichier `filter.txt` placé dans la session, le panneau ou
l’objet. La déclaration la plus proche de la session l’emporte : session, puis
panneau, puis objet. Les fichiers de tous les niveaux sont lus, même ceux
qu’une déclaration plus proche remplace. `--filter` vaut pour toutes les sessions et doit désigner
le même filtre que la déclaration retenue pour chacune d’elles. Une valeur
absente du catalogue, un fichier vide, illisible ou à plusieurs valeurs, ou
une contradiction avec `--filter` arrêtent la commande avant tout calcul ; tous
les écarts sont listés ensemble. Sans aucune déclaration, aucun filtre n’est
retenu, même si les poses portent le mot-clé FITS `FILTER` : les couleurs sont
reconstruites par le dématriçage RGB habituel.

Le filtre retenu décide de deux choses. Les sessions de filtres différents ne
sont jamais empilées ensemble ([cas particuliers](#4-cas-particuliers)). Si
son profil à extraction R/GB est activé, la matrice de Bayer est conservée
jusqu’à l’empilement (point 4 ci-dessous) et le stack fournit une couche par
composante ([05_stacking](#35-05_stacking-alignement-final-et-empilement),
point 7) ; un profil non activé laisse le dématriçage RGB.
Référence : [résolution et validation](../scripts/lightProcess/MULTIBAND_FILTERS.md#2-résolution-et-validation).

Avant les poses, les bias puis les darks bruts de chaque niveau sont empilés en
**masters de niveau**. Les bias passent en premier : la médiane des darks,
contrôlée pour écarter une fuite de lumière, est mesurée au-dessus de celle du
master bias quand il en existe un compatible.

Chaque session est ensuite calibrée séparément :

1. Les poses sont regroupées par caméra, température, durée, gain, offset
   (s'il est connu) et binning.
2. Un master dark compatible est cherché du niveau le plus proche au plus
   lointain : session, panneau, objet, puis bibliothèque. Il retire le signal
   thermique et sert à corriger les pixels défectueux. Sans dark compatible,
   les poses concernées ne sont pas calibrées, sauf si les darks sont
   désactivés.
3. Les flats compatibles sont pris dans la session ou, à défaut, au niveau
   supérieur le plus proche qui en a. Ils sont empilés en un master flat, qui
   corrige les différences d’éclairement et les poussières. Les flats sont
   d’abord corrigés par un darkflat (un dark de même durée, rangé avec les
   darks) cherché à partir de leur niveau, ou à défaut par un master bias. Sans
   flat, la calibration continue sans cette correction.
4. Chaque pose est corrigée et copiée. Le capteur d’une caméra couleur est
   formé de **photosites**, ses pixels physiques, chacun placé derrière un
   petit filtre rouge, vert ou bleu ; la disposition régulière de ces filtres,
   par cellules de 2 × 2 photosites, est la **matrice de Bayer**. Une pose
   brute couleur ne mesure donc qu’une couleur par pixel. Cette matrice est conservée
   tant que la décision Drizzle n’est pas prise, et jusqu’à l’empilement pour
   un filtre déclaré dont le profil à extraction R/GB est activé.

Un groupe en échec n’empêche pas la calibration des autres. Les poses calibrées
de toutes les sessions de l’objet, ou du panneau, sont ensuite réunies.
Référence : [structure d’entrée et calibration par niveau](../scripts/lightProcess/SESSIONS.md#calibration-par-niveau).
Référence : [découverte et calibration](../scripts/lightProcess/treatments/CALIBRATION.md).

### 3.2. 02_registration — alignement initial

Les poses de même structure forment une séquence. Siril détecte leurs étoiles et
calcule la transformation géométrique de chaque pose vers une référence. Ces
mesures servent à la sélection ; aucun pixel n’est encore déplacé.

### 3.3. 03_quality — sélection et pondération

Les poses sont contrôlées sur leurs données d’origine, avant tout
rééchantillonnage :

1. transformation géométrique valide ;
2. taille des étoiles (FWHM : largeur à mi-hauteur de leur profil lumineux,
   en pixels), rondeur et nombre d’étoiles, comparés aux autres
   poses de la séquence ;
3. profils stellaires mesurés dans les pixels : étalement et allongement communs
   à beaucoup d’étoiles, comparés aux autres poses ; s’y ajoute une limite
   absolue d’allongement dans une même direction, qui écarte les poses
   traînées même quand beaucoup le sont. Si toutes les poses encore retenues
   dont cet allongement est mesurable la dépassent, la limite est relevée au
   plus petit allongement mesuré parmi elles, plus 0,05, avec un
   avertissement, pour ne pas vider la sélection. Dans ce cas, une pose écartée
   par cette seule limite est conservée si ses deux axes ne dépassent pas ceux
   d’une pose retenue, et si sa part d’allongement directionnel ne dépasse pas
   celle de cette pose de plus de 10 %. Ces mesures sont corrigées de l’effet
   de la fenêtre de mesure. Une turbulence ronde élargit les deux axes et fait
   paraître une pose floue plus ronde : sans cette garde, la pose la plus floue
   passerait pour la meilleure. Ce repli ne dépend pas de la
   cause de l’allongement (instrument, atmosphère ou suivi) ; l’image empilée
   peut rester allongée. Un diagnostic propose une cause probable, d’après la
   variation de l’allongement dans le champ, son orientation par rapport au
   ciel et sa variabilité d’une pose à l’autre, sans changer la sélection.

Les poses rejetées restent sur le disque. Les meilleures poses retenues reçoivent
un poids plus élevé, réalisé par des répétitions au moment de l’empilement ; ces
répétitions ne comptent pas comme de nouvelles poses.
Références : [sélection des images](../scripts/lightProcess/filter/stacking/IMAGE_SELECTION.md)
et [profils stellaires](../scripts/lightProcess/filter/stacking/STELLAR_PROFILE_FILTER.md).

### 3.4. 04_drizzle — décision de sur-échantillonnage

Le Drizzle peut retrouver de la résolution lorsque les poses sont nombreuses,
décalées entre elles et sous-échantillonnées. L’étape évalue ces conditions,
ainsi que la mémoire et le disque disponibles. En mode automatique, elle
renonce si une condition manque et l’explique dans `SKIPPED.txt`. Le calcul a
lieu dans l’étape suivante.
Référence : [Drizzle](../scripts/lightProcess/filter/stacking/DRIZZLE_SPECIFICATION.md).

### 3.5. 05_stacking — alignement final et empilement

Avec un profil à extraction R/GB activé, avec ou sans Drizzle, le
dématriçage, qui reconstitue trois couleurs en chaque pixel, est remplacé par
l’extraction de deux composantes de chaque pose : la rouge, mesurée par les
photosites rouges, et la bleu-verte, tirée des seuls photosites verts. Elles
sont réunies en une image à trois plans, rouge dans R, bleu-verte dans G et
B, pour être alignées et empilées ensemble. Cette image est appelée composite
HOO même lorsque les raies du profil ne sont pas Hα et OIII. La suite est
celle de la liste ci-dessous, avec un point 7 propre à cette extraction.

1. **Réalignement** : sans Drizzle, les poses couleur sont dématricées puis
   réalignées, et un second réalignement robuste suit. Avec extraction R/GB,
   les composites HOO sont alignés avec ou sans Drizzle ; sans Drizzle, le
   même réalignement robuste suit. Chaque nouvel alignement est contrôlé et
   peut encore écarter des poses.
2. **Astrométrie des poses retenues** : toutes les poses sont localisées dans le
   ciel, avec leurs distorsions optiques. Si une seule échoue, l’essai est
   abandonné pour toutes et l’alignement par étoiles est recalculé. Une pose
   n’est pas rejetée pour ce seul motif.
3. **Application de l’alignement**, avec un cadrage limité au champ commun.
4. **Empilement**, par défaut une moyenne avec rejet des valeurs aberrantes.
5. **Recadrage** des bords que certaines poses ne couvrent pas.
6. **Astrométrie du stack**. Un échec est signalé mais conserve l’image.
7. **Couches des composantes**, avec extraction R/GB seulement. Les étoiles
   du plan rouge peuvent être légèrement décalées par rapport à celles du plan
   bleu-vert (dispersion atmosphérique, chromatisme). Ce décalage est mesuré
   sur le stack et le seul plan rouge est translaté pour le compenser ; si les
   étoiles sont trop peu nombreuses ou la mesure aberrante, le stack reste tel
   quel, avec un avertissement. Les deux composantes sont ensuite enregistrées
   en couches monochromes à côté du composite. Une erreur de lecture,
   d’écriture ou de données à ce stade fait échouer l’étape.
   Référence : [réalignement, seuils et produits](../scripts/lightProcess/filter/stacking/RGB_EXTRACTION.md#5-réalignement-du-plan-rouge).

Références : [alignement et empilement](../scripts/lightProcess/treatments/STACKING.md),
[astrométrie](../scripts/lightProcess/filter/stacking/ASTROMETRY.md) et
[recadrage](../scripts/lightProcess/filter/stacking/COVERAGE_CROP.md).

## 4. Cas particuliers

- **Une seule pose retenue** : elle est transmise sans empilement, dématricée si
  nécessaire ; voir la [pose unique](../scripts/lightProcess/filter/stacking/SINGLE_EXPOSURE.md).
  Avec un profil à extraction R/GB, l’empilement échoue à la place, que la
  pose soit seule au départ ou après la sélection.
- **Sessions de filtres différents** : chaque groupe de sessions de même
  filtre est traité comme un objet distinct, de la calibration au rendu final,
  sous `<objet>_<filtre>/` ou `<objet>_sans-filtre/` ; un seul groupe garde le
  nom de l’objet. Voir
  [les filtres multibandes](../scripts/lightProcess/MULTIBAND_FILTERS.md) et
  [l’extraction R/GB](../scripts/lightProcess/filter/stacking/RGB_EXTRACTION.md).
- **Une seule pose disponible au départ** : elle est transmise directement, sans
  sélection, sauf avec un profil à extraction R/GB (voir plus haut).
- **Aucune pose admissible ou alignement impossible** : l’étape échoue, sans
  produire de stack.
- **Relance** : un groupe déjà calibré n’est réutilisé que s’il compte un FITS
  calibré par light, sinon il est recalibré ; toutes ses poses calibrées
  rejoignent alors le stack. Un stack compatible n’est réutilisé que s’il a été
  produit à partir exactement des mêmes poses, dont la liste est enregistrée
  après chaque stack réussi ; sans cette liste, il est reconstruit. Voir les
  [règles de reprise](../scripts/lightProcess/treatments/OUTPUTS.md#réutilisation-et-relance).

Les [schémas détaillés](../scripts/lightProcess/treatments/README.md) montrent
toutes les boucles, les replis et les échecs.
