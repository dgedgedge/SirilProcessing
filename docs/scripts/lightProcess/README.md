# lightProcess — traitement des lights

[Documentation](../../README.md)


`lightProcess.py` et son wrapper `lightProcess.sh` traitent un objet : un
répertoire composé d’une ou plusieurs sessions, ou de panneaux avec `--mosaic`.
Cet ensemble décrit leur utilisation et le détail des traitements effectués.

Le [processus de traitement](../../process/README.md) présente l’ensemble du
parcours. lightProcess exécute les étapes
[01 — calibration](../../process/01_calibration.md) et
[02 — mosaïque](../../process/02_mosaic.md), puis enchaîne par défaut les étapes
03 à 07 avec [postProcess](../postProcess/README.md).

<a id="utilisation"></a>

<a id="manuel-d-utilisation"></a>
<a id="manuel-dutilisation"></a>

## 1. Manuel d’utilisation

- [Guide d’utilisation](GUIDE.md) : commandes, options et vue d’ensemble du parcours.
- [Arborescence numérotée des sorties](output-layout.md).
- [Index HTML des résultats et régénération](html-reports.md).
- [Critères et audit de la registration Sirilpy](filter/stacking/IMAGE_SELECTION.md#audit-de-la-registration-avec-sirilpy).
- [Structure d’entrée](SESSIONS.md) : objet, panneaux, sessions et calibration par niveau.
- [Filtres multibandes](MULTIBAND_FILTERS.md) : déclaration, catalogue et sessions de filtres différents.

<a id="options-et-configuration"></a>

## 2. Options et configuration

- [Options par étape](OPTIONS.md).
- [Paramètres Siril partagés](#paramètres-siril-partagés).
- [Activation du post-traitement commun](../postProcess/pipeline.md#activation-dans-lightprocess).

<a id="param-tres-siril-partag-s"></a>
<a id="paramètres-siril-partagés"></a>

### 2.1. Paramètres Siril partagés

`lightProcess` et `postProcess` utilisent les mêmes options `-s/--siril-path`,
`-m/--siril-mode` et le même fichier Config. `--config chemin.json` sélectionne un
fichier différent de `~/.siril_darklib_config.json` ; `-S/--save-config` mémorise les
paramètres. Les options explicites priment sur le JSON, qui prime sur les défauts.
Voir [la configuration partagée](../postProcess/README.md#configuration-et-mémorisation).
`--postprocess` enchaîne sur le stack final ou, avec `--mosaic`, sur la
mosaïque finale. Il utilise les mêmes options de qualité, de restauration et
de rendu que `bin/postProcess.sh`. L’enchaînement est activé par défaut, même
sans option ; `--no-postprocess` le désactive. Une désactivation mémorisée dans
le JSON reste prioritaire sur le défaut ; `--postprocess` permet de l’annuler.
Voir le [pipeline commun](../postProcess/pipeline.md)
et les [contrôles de qualité](../postProcess/quality.md).

Le lanceur utilise le Python du venv existant sans installer ni mettre à jour
les dépendances, y compris avec `--help`. La sélection suit `VENV_DIR`, `.venv`,
puis `venv`. Si l’environnement manque, il indique la commande d’installation.
Voir [Installation](../../INSTALLATION.md) pour préparer les prérequis.

Les classes des traitements sont enregistrées avant le parsing. Les valeurs
résolues sont ensuite liées aux classes avant la création des instances, y
compris les enfants. Voir la [liaison des paramètres](treatments/postprocess/SEQUENCE_PROCESSOR.md#résolution-et-liaison-hiérarchique-des-paramètres).

Le résultat empilé est écrit sous `01_calibration/[<panneau>/]stack_combined.fits`,
puis transmis par `02_mosaic/image.fits`. Voir
[l’arborescence et les reprises](output-layout.md). Les anciens résultats
`.fit` restent utilisables en reprise ; `--force-stacking` demande de reconstruire
le résultat avec la nouvelle extension. Voir [les sorties](treatments/OUTPUTS.md).

<a id="traitements-d-taill-s"></a>
<a id="traitements-détaillés"></a>

## 3. Traitements détaillés

Le [processus](../../process/README.md#etapes) décrit les étapes à haut niveau.
Le [parcours de traitement](treatments/README.md) détaille leur exécution,
dans cet ordre :

1. [Découverte, regroupement et calibration](treatments/CALIBRATION.md), avec les master darks compilés à chaque niveau (session, panneau, objet) avant la bibliothèque.
2. [Filtrage et stacking](filter/stacking/README.md), dont la
   [sélection des images](filter/stacking/IMAGE_SELECTION.md), les
   [profils stellaires](filter/stacking/STELLAR_PROFILE_FILTER.md), le
   [Drizzle](filter/stacking/DRIZZLE_SPECIFICATION.md) et
   l’[extraction R/GB](filter/stacking/RGB_EXTRACTION.md) des filtres étroits.
3. [Alignement et empilement final](treatments/STACKING.md).
4. [Sorties, reprise et journaux](treatments/OUTPUTS.md).
5. [Mosaïque optionnelle](MOSAIC.md).
6. [Post-traitement optionnel](../postProcess/pipeline.md) : mêmes traitements
   et exports que `postProcess`, avec `--postprocess`.

<a id="r-f-rences"></a>
<a id="références"></a>

## 4. Références

- [Séquences Siril et images associées](reference/SIRIL_SEQUENCE.md).
- [Répertoires de travail et nettoyage](WORKSPACE.md).
- [Rôle général des bibliothèques](../../architecture/LIBRARIES.md).

Les traitements Siril utilisent la [factory de sessions sirilpy](../lightProcess/reference/SIRIL_API.md),
avec démarrage automatique sans IHM, plans d’appels JSON et journaux de session.

Le [signal sonore de fin](../postProcess/completion-sound.md) annonce un succès
par défaut ; `--no-completion-sound` permet de le désactiver.
