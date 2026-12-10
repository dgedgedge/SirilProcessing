# 01_calibration — des poses brutes au stack

[Processus](README.md) · Suite : [02_mosaic](02_mosaic.md)

## 1. Rôle

Cette étape transforme les poses brutes d’un champ en **une image linéaire
empilée**, `stack_combined.fits`. Elle enlève les défauts propres à
l’instrument, aligne les poses, écarte les moins bonnes et combine les autres.

| Entrées | Sorties |
|---|---|
| Poses brutes (`light/`) et, si elles existent, poses de flat (`flat/`) | `stack_combined.fits` : image linéaire du champ |
| Master dark local ou [bibliothèque de darks](../scripts/darkLibUpdate/README.md) | `stack_combined.drizzle.json` : poses retenues, rejets et réglages |

## 2. Organisation du répertoire

```text
01_calibration/
  01_session/       calibration de chaque série de poses
  02_registration/  alignement initial
  03_quality/       sélection des poses
  04_drizzle/       décision de sur-échantillonnage
  05_stacking/      alignement final et empilement
  stack_combined.fits
```

Dans une mosaïque, chaque panneau possède ces mêmes répertoires sous
`part_01/`, `part_02/`, etc. Un champ simple les possède directement.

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

Une **session** est un répertoire fourni à la commande. Elle contient une ou
plusieurs **sous-sessions** d’acquisition, par exemple une par nuit. Chaque
sous-session est calibrée séparément :

1. Les poses sont regroupées par caméra, température, durée, gain, offset
   (s'il est connu) et binning.
2. Un master dark compatible est cherché à côté des poses, puis dans la
   bibliothèque. Il retire le signal thermique et sert à corriger les pixels
   défectueux. Sans dark compatible, le groupe échoue, sauf si les darks sont
   désactivés.
3. Si des flats compatibles existent, ils sont empilés en un master flat, qui
   corrige les différences d’éclairement et les poussières. Sans flat, la
   calibration continue sans cette correction.
4. Chaque pose est corrigée et copiée. Pour une caméra couleur, la matrice de
   Bayer est conservée tant que la décision Drizzle n’est pas prise.

Un groupe en échec n’empêche pas la calibration des autres. Les poses calibrées
de toutes les sous-sessions sont ensuite réunies.
Référence : [découverte et calibration](../scripts/lightProcess/treatments/CALIBRATION.md).

### 3.2. 02_registration — alignement initial

Les poses de même structure forment une séquence. Siril détecte leurs étoiles et
calcule la transformation géométrique de chaque pose vers une référence. Ces
mesures servent à la sélection ; aucun pixel n’est encore déplacé.

### 3.3. 03_quality — sélection et pondération

Les poses sont contrôlées sur leurs données d’origine, avant tout
rééchantillonnage :

1. transformation géométrique valide ;
2. taille des étoiles (FWHM), rondeur et nombre d’étoiles, comparés aux autres
   poses de la séquence ;
3. profils stellaires mesurés dans les pixels : étalement et allongement communs
   à beaucoup d’étoiles.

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

1. **Sans Drizzle**, les poses couleur sont dématricées puis réalignées ; un
   second réalignement robuste suit. Chaque nouvel alignement est contrôlé et
   peut encore écarter des poses.
2. **Astrométrie des poses retenues** : toutes les poses sont localisées dans le
   ciel, avec leurs distorsions optiques. Si une seule échoue, l’essai est
   abandonné pour toutes et l’alignement par étoiles est recalculé. Une pose
   n’est pas rejetée pour ce seul motif.
3. **Application de l’alignement**, avec un cadrage limité au champ commun.
4. **Empilement**, par défaut une moyenne avec rejet des valeurs aberrantes.
5. **Recadrage** des bords que certaines poses ne couvrent pas.
6. **Astrométrie du stack**. Un échec est signalé mais conserve l’image.

Références : [alignement et empilement](../scripts/lightProcess/treatments/STACKING.md),
[astrométrie](../scripts/lightProcess/filter/stacking/ASTROMETRY.md) et
[recadrage](../scripts/lightProcess/filter/stacking/COVERAGE_CROP.md).

## 4. Cas particuliers

- **Une seule pose retenue** : elle est transmise sans empilement, dématricée si
  nécessaire ; voir la [pose unique](../scripts/lightProcess/filter/stacking/SINGLE_EXPOSURE.md).
- **Une seule pose disponible au départ** : elle est transmise directement, sans
  sélection.
- **Aucune pose admissible ou alignement impossible** : l’étape échoue, sans
  produire de stack.
- **Relance** : les calibrations et un stack compatible sont réutilisés ; voir les
  [règles de reprise](../scripts/lightProcess/treatments/OUTPUTS.md#réutilisation-et-relance).

Les [schémas détaillés](../scripts/lightProcess/treatments/README.md) montrent
toutes les boucles, les replis et les échecs.
