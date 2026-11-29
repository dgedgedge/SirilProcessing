# darkLibUpdate — bibliothèque de darks

[Documentation](../../README.md)


`darkLibUpdate.py` et `darkLibUpdate.sh` regroupent les acquisitions de darks,
contrôlent les groupes à traiter et produisent les masters de la bibliothèque.
Ce travail précède le [processus de traitement](../../process/README.md) : les
masters sont utilisés dans son étape [01 — calibration](../../process/01_calibration.md).

<a id="utilisation-et-configuration"></a>

<a id="manuel-d-utilisation"></a>
<a id="manuel-dutilisation"></a>

## 1. Manuel d’utilisation

- [Guide du script](GUIDE.md).

<a id="options-et-configuration"></a>

## 2. Options et configuration

- [Options courtes](OPTIONS_COURTES_GUIDE.md).
- [Configuration persistante](VALIDATION_CONFIG_GUIDE.md).
- [Gestion des chemins](ABSOLUTE_PATHS_FEATURE.md).

<a id="traitements"></a>

## 3. Traitements

- [Critères de mise à jour](MIN_DARKS_THRESHOLD_FEATURE.md).
- [Déclenchement de la validation](VALIDATION_OPTIMIZATION.md).
- [Statistiques robustes](ROBUST_STATISTICS_UPDATE.md).
- [Préparation des liens](LINK_CREATION_OPTIMIZATION.md).
- [Rapport de traitement](RAPPORT_OPTIMISE.md).
- [Interruptions](INTERRUPTION_HANDLING.md).

La consommation des masters par les lights est décrite dans
[la calibration de lightProcess](../lightProcess/treatments/CALIBRATION.md).
Le [catalogue d’architecture](../../architecture/LIBRARIES.md) situe le rôle des modules.

Le lanceur utilise le Python du venv existant sans installer ni mettre à jour
les dépendances, y compris avec `--help`. La sélection suit `VENV_DIR`, `.venv`,
puis `venv`. Si l’environnement manque, il indique la commande d’installation.
Voir [Installation](../../INSTALLATION.md) pour préparer les prérequis.

Les traitements Siril utilisent la [factory de sessions sirilpy](../lightProcess/reference/SIRIL_API.md),
avec démarrage automatique sans IHM, plans d’appels JSON et journaux de session.
