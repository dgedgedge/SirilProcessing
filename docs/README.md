# Documentation SirilProcessing

[Projet](../README.md)

Ce plan est commun au site MkDocs, au PDF et au HTML autonome. Les manuels
regroupent, pour chaque script, son utilisation, ses options et ses traitements.
Les wrappers shell sont documentés avec leur script Python.

<a id="installation-et-d-marrage"></a>
<a id="installation-et-démarrage"></a>

## 1. Installation et démarrage

[Installer les dépendances](INSTALLATION.md) : Python, Siril, StarNet,
GraXpert, Cosmic Clarity et dépendances facultatives.

<a id="processus-de-traitement"></a>

## 2. Processus de traitement

Le [processus de traitement](process/README.md) décrit le parcours des images,
étape par étape, selon les répertoires de premier niveau des résultats :
[calibration](process/01_calibration.md), [mosaïque](process/02_mosaic.md),
[photométrie](process/03_photometrie.md),
[correction optique](process/04_aberration_remover.md),
[restauration](process/05_restoration.md), [rendu AutoGHS](process/06_autoghs.md),
[couleur et publication](process/07_color.md). Les manuels des scripts s’y réfèrent.

<a id="manuels-des-scripts"></a>
<a id="2-manuels-des-scripts"></a>

## 3. Manuels des scripts

Le [sommaire des scripts](scripts/README.md) donne accès aux rubriques suivantes :

| Rubrique | Manuel |
|---|---|
| 3.1 | [darkLibUpdate — bibliothèque de darks](scripts/darkLibUpdate/README.md) |
| 3.2 | [lightProcess — calibration, stacking et mosaïques](scripts/lightProcess/README.md) |
| 3.3 | [postProcess — gradient, couleurs, restauration et AutoGHS](scripts/postProcess/README.md) |
| 3.4 | [solarEclipseGif — animation solaire](scripts/solarEclipseGif/README.md) |
| 3.5 | [kstarsAnalyze — journaux d’acquisition Ekos](scripts/kstarsAnalyze/README.md) |
| 3.6 | [guideLogAnalyze — journaux de guidage](scripts/guideLogAnalyze/README.md) |
| 3.7 | [Construction de la documentation HTML/PDF](scripts/generate_docs_html/README.md) |
| 3.8 | [Utilitaires](scripts/README.md#utilitaires) |

<a id="architecture"></a>

<a id="3-architecture"></a>

## 4. Architecture

[Organisation et catalogue des bibliothèques](architecture/README.md) :
responsabilités et relations entre modules. Les algorithmes et paramètres
restent dans les rubriques des scripts concernés.

<a id="maintenance-et-v-rification"></a>
<a id="maintenance-et-vérification"></a>

<a id="4-maintenance-et-vérification"></a>

## 5. Maintenance et vérification

- [Contribuer à la documentation](CONTRIBUTING.md).
- [Organisation des agents IA](agents/README.md) et [tableau inter-agents](agents/BOARD.md).
- [Exécuter les tests et connaître leur portée](../tests/README.md).
- [Construire et publier les trois formats](scripts/generate_docs_html/README.md).
- [Licence GNU GPL version 3 du projet](../README.md#licence).
- [Outils, données tierces et licences](THIRD_PARTY.md).

<a id="specifications"></a>

## 6. Spécifications

Les [spécifications](specifications/README.md) énoncent les exigences
attendues du traitement, avec leurs justifications et leurs tests
d’acceptation. Elles complètent les manuels, qui décrivent le comportement
actuel, et signalent les écarts tant qu’elles ne sont pas appliquées.
