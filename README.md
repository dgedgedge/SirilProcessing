# SirilProcessing

**Documentation générée par MkDocs et publiée sur GitHub Pages :**

- [Consulter la documentation HTML en ligne](https://dgedgedge.github.io/SirilProcessing/)
- [Télécharger la documentation complète en PDF](https://dgedgedge.github.io/SirilProcessing/downloads/documentation.pdf)
- [Télécharger la documentation complète en HTML autonome](https://dgedgedge.github.io/SirilProcessing/downloads/documentation.html)

Scripts de traitement d’images astronomiques avec Siril : bibliothèque de darks,
calibration des lights, sélection des images, stacking, mosaïques et animations
d’éclipse solaire.

<a id="documentation"></a>

## 1. Documentation

Le site MkDocs publié sur GitHub Pages donne accès aux guides suivants.
Les mêmes pages restent consultables en Markdown dans le dépôt.

### 1.1. Installation et plan de lecture

- [Installation sur le site](https://dgedgedge.github.io/SirilProcessing/docs/INSTALLATION.html)
  ou [source Markdown](docs/INSTALLATION.md).
- [Plan de la documentation](https://dgedgedge.github.io/SirilProcessing/docs/index.html)
  ou [source Markdown](docs/README.md).

### 1.2. Processus de traitement

Le [processus de traitement](https://dgedgedge.github.io/SirilProcessing/docs/process/index.html)
([Markdown](docs/process/README.md)) décrit les sept étapes, des poses brutes à
l’image publiée.

<a id="12-manuels-des-scripts"></a>

### 1.3. Manuels des scripts

Le [sommaire des scripts](https://dgedgedge.github.io/SirilProcessing/docs/scripts/index.html)
([Markdown](docs/scripts/README.md)) regroupe, pour chaque script, son manuel,
ses options et ses traitements détaillés.

| Guide sur le site publié | Source dans le dépôt |
|---|---|
| [Traitement des lights : calibration, stacking et mosaïques](https://dgedgedge.github.io/SirilProcessing/docs/scripts/lightProcess/index.html) | [Markdown](docs/scripts/lightProcess/README.md) |
| [Post-traitement et rendu AutoGHS](https://dgedgedge.github.io/SirilProcessing/docs/scripts/postProcess/index.html) | [Markdown](docs/scripts/postProcess/README.md) |
| [Bibliothèque de darks](https://dgedgedge.github.io/SirilProcessing/docs/scripts/darkLibUpdate/index.html) | [Markdown](docs/scripts/darkLibUpdate/README.md) |
| [Animations d’éclipse solaire](https://dgedgedge.github.io/SirilProcessing/docs/scripts/solarEclipseGif/index.html) | [Markdown](docs/scripts/solarEclipseGif/README.md) |
| [Visualiseur des analyses KStars / Ekos](https://dgedgedge.github.io/SirilProcessing/docs/scripts/kstarsAnalyze/index.html) | [Markdown](docs/scripts/kstarsAnalyze/README.md) |
| [Visualiseur des guide logs KStars / Ekos](https://dgedgedge.github.io/SirilProcessing/docs/scripts/guideLogAnalyze/index.html) | [Markdown](docs/scripts/guideLogAnalyze/README.md) |

<a id="13-architecture-et-maintenance"></a>

### 1.4. Architecture et maintenance

- [Architecture sur le site](https://dgedgedge.github.io/SirilProcessing/docs/architecture/index.html)
  ou [source Markdown](docs/architecture/README.md).
- [Règles documentaires](docs/CONTRIBUTING.md) et [tests du projet](tests/README.md).
- [Spécifications sur le site](https://dgedgedge.github.io/SirilProcessing/docs/specifications/index.html)
  ou [source Markdown](docs/specifications/README.md) : exigences attendues du
  traitement, distinctes des manuels.

La publication est actualisée par GitHub Actions après intégration des changements
sur la branche par défaut. Voir [la construction et la publication](docs/scripts/generate_docs_html/README.md).

<a id="ressources-de-calcul"></a>

## 2. Ressources de calcul

Tous les scripts Siril utilisent par défaut le nombre de processeurs logiques
du PC d’exécution moins un (minimum : un). La classe commune
`lib.cpu_config.CpuConfig` permet de changer cette limite pour tous les lancements
du processus : `CpuConfig.configure(limit=8)`. Utiliser
`CpuConfig.configure()` pour rétablir le calcul automatique. Une limite explicite
est plafonnée au nombre de processeurs du PC.

<a id="licence"></a>

## 3. Licence

SirilProcessing est un logiciel libre distribué sous la **licence GNU General
Public License, version 3 (GPLv3)**. Le texte intégral figure dans le fichier
[`LICENSE`](https://github.com/dgedgedge/SirilProcessing/blob/main/LICENSE)
à la racine du dépôt.

Les composants tiers et les poids des modèles conservent leurs licences
respectives, précisées notamment dans les guides
[Cosmic Clarity](docs/scripts/postProcess/cosmic-clarity.md) et
[GraXpert](docs/scripts/postProcess/graxpert.md). Le catalogue
[OpenNGC](data/openngc/README.md), utilisé pour les annotations, reste sous
licence CC BY-SA 4.0. Le modèle [Aberration Remover 2.5.0](data/AberrationRemover/README.md),
de **Riccardo Alberghi**, est conservé avec les sources sous **CC BY-NC-SA 4.0**
(usage non commercial). Merci à son auteur et à l'équipe Siril pour leur travail
sur ce traitement.

L'[inventaire des outils, données tierces et licences](docs/THIRD_PARTY.md)
précise les composants livrés dans le dépôt et ceux installés séparément.
