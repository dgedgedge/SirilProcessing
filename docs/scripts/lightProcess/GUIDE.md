# Guide d’utilisation de lightProcess

[Documentation](../../README.md) › [lightProcess](README.md)

Place dans le traitement : [processus en sept étapes](../../process/README.md).


Le wrapper `bin/lightProcess.sh` active le venv puis appelle `bin/lightProcess.py`.
Le script calibre les groupes de lights de chaque session et construit un stack
par objet, ou par panneau avec `--mosaic`, quel que soit le nombre de sessions.

<a id="commandes-de-d-marrage"></a>
<a id="commandes-de-démarrage"></a>

## 1. Commandes de démarrage

```bash
# Calibration et stacking d’un objet à une ou plusieurs sessions
./bin/lightProcess.sh /chemin/M33 --dark-lib /chemin/master_darks

# Mosaïque : un stack par panneau, puis assemblage
./bin/lightProcess.sh /chemin/M31 --mosaic

# Reconstruction du stack à partir des calibrations disponibles
./bin/lightProcess.sh /chemin/M33 --force-stacking

# Calibration, stacking et post-traitement complet
./bin/lightProcess.sh /chemin/M33 --postprocess
```

La commande reçoit un seul répertoire : `<objet>/light/` (session unique),
`<objet>/<session>/light/`, ou avec `--mosaic`
`<objet>/<panneau>/<session>/light/`. Des dossiers `dark/`, `flat/` et `bias/`
sont admis à chaque niveau ; leurs darks bruts sont compilés en master darks,
consultés avant la bibliothèque. `--output-name` change le nom du répertoire de
sortie. Voir [la structure d’entrée](SESSIONS.md) et
[l’arborescence de sortie numérotée](output-layout.md).

Le journal se termine par un bilan des durées de calcul, avec une ligne par
étape, y compris après un échec. Voir
[le bilan des durées](../postProcess/timings.md#bilan-des-durées-en-fin-de-traitement).


Pour ignorer les flats présents tout en conservant la calibration par dark :

```bash
./bin/lightProcess.sh /chemin/M33 --no-flat
```

Ajouter `--no-dark` désactive aussi les darks. Le réglage et les reprises sont
détaillés dans les [options](OPTIONS.md) et la
[calibration](treatments/CALIBRATION.md).

<a id="options-par-tape"></a>
<a id="options-par-étape"></a>

## 2. Options par étape

Consulter la [référence des options de lightProcess](OPTIONS.md). Les tableaux et réglages y sont regroupés.


<a id="sch-ma-du-processus"></a>
<a id="schéma-du-processus"></a>

## 3. Schéma du processus

Le [parcours détaillé](treatments/README.md) décrit l’ordre des opérations et
les références pour chaque traitement. Il détaille la calibration par session, le stacking par objet ou par
panneau et la mosaïque optionnelle des résultats de stacking.

<a id="r-f-rences-de-traitement"></a>
<a id="références-de-traitement"></a>

## 4. Références de traitement

- [Calibration](treatments/CALIBRATION.md) : correspondance des masters, sélection des flats et conservation du CFA.
- [Filtrage et stacking](filter/stacking/README.md) : critères, profils stellaires et Drizzle.
- [Empilement final](treatments/STACKING.md) : scripts exécutés, alignements et comportement des modes.
- [Astrométrie du stacking](filter/stacking/ASTROMETRY.md) : correction des distorsions après sélection, repli global par étoiles et résolution finale.
- [Pose unique retenue](filter/stacking/SINGLE_EXPOSURE.md) : passage direct aux traitements suivants, sans empilement.
- [Recadrage à la zone couverte](filter/stacking/COVERAGE_CROP.md) : retrait des bords vides laissés par la correction des distorsions.
- [Sorties et reprise](treatments/OUTPUTS.md) : rapports, cache, nettoyage et limites de la simulation.
- [Mosaïque](MOSAIC.md) : assemblage optionnel des champs.
- [Pipeline de post-traitement](../postProcess/pipeline.md) : configuration,
  enchaînement et exports FITS/JPEG communs.
