# Processus de traitement

[Documentation](../README.md)

Ce chapitre décrit ce que deviennent les images, depuis les poses brutes
jusqu’à l’image publiée, indépendamment des commandes qui lancent les calculs.
Cette page présente le processus à haut niveau : **une étape par répertoire de
premier niveau des résultats**. Chaque étape possède ensuite sa page, organisée
selon ses sous-répertoires. Les [manuels des scripts](../scripts/README.md) y
renvoient et ajoutent les commandes, les options et les algorithmes détaillés.

## 1. Vue d’ensemble

Le traitement d’un objet écrit ses résultats dans un répertoire portant son nom.
Si ses sessions ont été prises avec des filtres multibandes différents, chaque
filtre est traité comme un objet distinct, dans son propre répertoire
([paragraphe 5](#variantes)). Les sept sous-répertoires numérotés suivent
l’ordre du calcul :

```text
M31/
  01_calibration/         poses brutes → un stack linéaire par champ
  02_mosaic/              stacks → une image linéaire unique
  03_photometrie/         fond du ciel et couleurs
  04_aberration_remover/  correction optique, si un défaut est mesuré
  05_restoration/         bruit et netteté
  06_autoghs/             passage de l’image linéaire au rendu visible
  07_color/               couleur finale, bilan et annotation
  M31.fits                résultat final
  M31.jpg                 présentation du résultat
  M31_annotated.png       présentation annotée
  index.html              navigation dans tous les résultats
```

```mermaid
flowchart TD
    DARKS["Bibliothèque de darks<br/>préparée séparément"] --> S1
    RAW["Poses brutes et flats"] --> S1
    S1["01_calibration<br/>Calibrer, sélectionner, empiler"]
    S1 -->|"un stack par champ"| S2["02_mosaic<br/>Assembler les champs<br/>ou copier le stack"]
    S2 -->|"image.fits"| S3["03_photometrie<br/>Corriger le gradient,<br/>étalonner les couleurs"]
    S3 --> S4["04_aberration_remover<br/>Corriger un défaut optique mesuré"]
    S4 --> S5["05_restoration<br/>Comparer débruitages et nettetés"]
    S5 -->|"dernière image linéaire"| S6["06_autoghs<br/>Séparer, étirer, recomposer"]
    S6 -->|"fond et étoiles étirés"| S7["07_color<br/>Renforcer la couleur du fond,<br/>recomposer"]
    S7 --> OUT["Racine de l’objet<br/>FITS, JPEG et PNG annoté"]
    classDef linear fill:#dbeafe,stroke:#2563eb,color:#111827
    classDef display fill:#fef3c7,stroke:#d97706,color:#111827
    class S1,S2,S3,S4,S5 linear
    class S6,S7,OUT display
```

En bleu, les données sont **linéaires** : leurs intensités restent
proportionnelles au signal, au fond près. En jaune, elles sont **étirées** pour
l’affichage.

<a id="etapes"></a>

## 2. Les sept étapes

| Étape | But | Reçoit | Transmet |
|---|---|---|---|
| [01 — Calibration](01_calibration.md) | Retirer les défauts de l’instrument, choisir les bonnes poses et les réunir | Poses brutes, flats, masters darks | `stack_combined.fits`, un par champ |
| [02 — Mosaïque](02_mosaic.md) | Fournir une image unique, quel que soit le nombre de champs | Un ou plusieurs stacks | `image.fits` |
| [03 — Photométrie](03_photometrie.md) | Rendre le fond uniforme et les couleurs cohérentes avec celles des étoiles | `02_mosaic/image.fits` | `image_gradient_corrected_spcc.fits` |
| [04 — Correction optique](04_aberration_remover.md) | Corriger des étoiles déformées, seulement si elles le sont | Image étalonnée | Candidat corrigé, ou image reçue |
| [05 — Restauration](05_restoration.md) | Réduire le bruit ou affiner les détails sans abîmer le signal | Image de l’étape 04 | `restoration.fits`, ou image reçue |
| [06 — Rendu AutoGHS](06_autoghs.md) | Rendre visibles le fond et les étoiles, traités séparément | Image linéaire retenue | Fond étiré, étoiles étirées, rendu recomposé |
| [07 — Couleur et publication](07_color.md) | Renforcer les couleurs du fond, recomposer, publier et annoter | Les deux couches de l’étape 06 | Fichiers finaux à la racine |

### 2.1. 01_calibration — des poses brutes au stack

Chaque nuit ou série de poses est calibrée séparément avec ses darks et ses
flats. Les poses calibrées d’un même champ sont ensuite alignées. Les moins
bonnes sont écartées selon des mesures d’étoiles, puis les autres sont
empilées. Une mosaïque répète ce travail pour chaque panneau.
Le résultat est une image linéaire par champ : [détail](01_calibration.md).

### 2.2. 02_mosaic — une image linéaire unique

Avec plusieurs panneaux, leurs fonds sont ajustés ensemble, puis les panneaux
sont assemblés d’après leur position dans le ciel et recadrés. Avec un seul
champ, aucun assemblage n’a lieu : le stack est copié. Dans les deux cas,
l’étape suivante reçoit `02_mosaic/image.fits` : [détail](02_mosaic.md).

### 2.3. 03_photometrie — fond et couleurs

Les variations lentes du fond du ciel sont estimées et soustraites. L’image est
ensuite localisée dans le ciel et ses couleurs sont étalonnées à partir des
étoiles d’un catalogue : [détail](03_photometrie.md).

### 2.4. 04_aberration_remover — correction optique conditionnelle

La rondeur et la taille des étoiles sont mesurées au centre et aux bords. Sans
défaut mesuré, rien n’est modifié. Sinon, un réseau de neurones propose une
correction, conservée seulement si elle apporte un gain utile :
[détail](04_aberration_remover.md).

### 2.5. 05_restoration — bruit et netteté

Plusieurs moteurs, seuls ou enchaînés par deux, proposent chacun une version.
Toutes sont comparées à la même image de départ. La meilleure version sûre est
retenue ; si aucune ne l’est, l’image reçue est conservée :
[détail](05_restoration.md).

### 2.6. 06_autoghs — de l’image linéaire au rendu visible

L’image est séparée en un fond sans étoiles et une couche d’étoiles. Chacune
reçoit son propre étirement. Les deux sont ensuite réunies :
[détail](06_autoghs.md). Exception : un
[champ stellaire](06_autoghs.md#25-03_star_field-champ-stellaire), amas sans
fond diffus, est rendu entier par une seule courbe, sans séparation.

### 2.7. 07_color — couleur, publication et annotation

La couleur du fond étiré est renforcée, puis le fond est réuni aux mêmes
étoiles. Le résultat est publié à la racine de l’objet, avec une copie annotée.
Le répertoire conserve aussi le bilan de tout le post-traitement :
[détail](07_color.md). Après un rendu champ stellaire, aucune couleur n’est
appliquée : ce rendu est publié et annoté tel quel.

<a id="principes"></a>

## 3. Principes communs

- **Une image transmise à la fois.** De l’étape 03 à l’étape 05, chaque
  traitement reçoit l’image retenue par le précédent. L’étape 06 transmet à
  la couleur deux couches, le fond et les étoiles, ou une seule image rendue
  pour un [champ stellaire](06_autoghs.md#25-03_star_field-champ-stellaire).
- **Conserver plutôt que dégrader.** Les étapes 04 et 05 produisent des
  candidats, puis les contrôlent. Un candidat rejeté n’est pas transmis : l’image
  reçue continue. Une mesure impossible n’est pas considérée comme réussie.
- **Linéaire, puis étiré.** Jusqu’à l’étape 05, l’image reste linéaire. Les
  étapes 06 et 07 la transforment pour l’affichage ; leur résultat ne sert
  plus à des mesures photométriques.
- **Sources préservées.** Les poses, les flats et les darks d’origine ne sont
  jamais modifiés. Chaque étape écrit ses propres fichiers.
- **Décisions tracées.** Chaque étape écrit un rapport `.json`, une synthèse
  `.txt` et une page `index.html`. Les essais rejetés et leurs motifs y figurent.
- **Mémoire de la carte graphique.** Les bibliothèques de calcul gardent en
  réserve la mémoire libérée par une étape. Avant chaque étape du
  post-traitement et avant chaque mesure de mémoire libre, ces réserves
  inutilisées sont rendues au pilote ; les tableaux encore utilisés restent
  alloués. Sinon, une étape pourrait choisir le processeur faute de mémoire
  disponible sur la carte graphique. Cette opération ne modifie aucun calcul,
  seulement le choix du moteur
  ([politique de calcul](../scripts/postProcess/compute-backend.md#réserves-gpu-rendues-au-pilote)).

<a id="scripts"></a>

## 4. Quel script exécute quoi

| Script | Étapes |
|---|---|
| [darkLibUpdate](../scripts/darkLibUpdate/README.md) | Prépare les masters darks, avant l’étape 01 |
| [lightProcess](../scripts/lightProcess/README.md) | Exécute 01 et 02, puis 03 à 07 (actif par défaut, `--no-postprocess` pour s’arrêter après 02) |
| [postProcess](../scripts/postProcess/README.md) | Exécute 03 à 07 sur une image linéaire existante |
| [compareRestoration](../scripts/compareRestoration/README.md) | Compare les résultats de 05 entre plusieurs répertoires, sans rien recalculer |

Les numéros de ce chapitre sont ceux des répertoires de lightProcess. Lancé
seul sur une autre image, postProcess exécute les mêmes traitements mais utilise
[ses propres noms de rapports](../scripts/postProcess/README.md#rapports-images-et-journaux).

<a id="variantes"></a>

## 5. Étapes désactivées et reprises

| Situation | Effet sur le processus |
|---|---|
| Un seul champ | 02 copie le stack, sans assemblage |
| Sessions de filtres multibandes différents | 01 à 07 exécutés une fois par groupe de sessions de même filtre, chacun dans `<objet>_<filtre>/` ou `<objet>_sans-filtre/` ; avec un seul groupe, le nom de l’objet est inchangé. En mosaïque, un groupe de moins de deux panneaux est refusé, les autres sont traités ([détail](../scripts/lightProcess/MULTIBAND_FILTERS.md#filtres-differents)) |
| Traitement de 03, 04 ou 05 désactivé | L’image courante est transmise sans changement ; le répertoire peut rester vide |
| AutoGHS désactivé | 06 et la couleur sont omis ; la sortie finale reste linéaire |
| Couleur désactivée | Le rendu recomposé de 06 est publié |
| `--force-stacking` | 01 reconstruit le stack à partir des poses déjà calibrées |
| `--autoghs-only` | Reprise à 06 sur l’image linéaire enregistrée, puis 07 |
| `--color-only` | Reprise à 07 sur les couches déjà étirées |
| Échec de l’assemblage demandé | Aucun panneau n’est post-traité à la place de la mosaïque |

Voir les [règles de relance](../scripts/lightProcess/treatments/OUTPUTS.md#réutilisation-et-relance)
et les [reprises du rendu](../scripts/postProcess/README.md#relance-autoghs-seul).
Le détail des fichiers est dans
l’[arborescence des sorties](../scripts/lightProcess/output-layout.md).
