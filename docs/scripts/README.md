# Manuels des scripts

<a id="documentation-des-scripts"></a>

[Documentation](../README.md)

Chaque rubrique réunit le manuel d’utilisation, les options et la description
des traitements. Le [processus de traitement](../process/README.md) décrit au
préalable l’enchaînement complet des étapes, des poses brutes à l’image publiée ;
les manuels s’y réfèrent. Les liens « Options » mènent directement aux tableaux ou
pages de référence correspondantes, sans seconde copie de leurs tableaux.

<a id="darklibupdate-biblioth-que-de-darks"></a>
<a id="darklibupdate-bibliothèque-de-darks"></a>

<a id="21-darklibupdate-bibliothèque-de-darks"></a>

## 3.1. darkLibUpdate — bibliothèque de darks

<a id="manuel-d-utilisation"></a>
<a id="manuel-dutilisation"></a>

<a id="211-manuel-dutilisation"></a>

### 3.1.1. Manuel d’utilisation

[Présentation](darkLibUpdate/README.md) et [guide complet](darkLibUpdate/GUIDE.md)
de `darkLibUpdate.py` et `darkLibUpdate.sh`.

<a id="options-et-configuration"></a>

<a id="212-options-et-configuration"></a>

### 3.1.2. Options et configuration

[Options courtes](darkLibUpdate/OPTIONS_COURTES_GUIDE.md),
[paramètres du manuel](darkLibUpdate/GUIDE.md#options-principales) et
[configuration persistante](darkLibUpdate/VALIDATION_CONFIG_GUIDE.md).

<a id="traitements-et-sorties"></a>

<a id="213-traitements-et-sorties"></a>

### 3.1.3. Traitements et sorties

[Validation, statistiques, rapports et interruptions](darkLibUpdate/README.md#traitements).

<a id="lightprocess-calibration-stacking-et-mosa-ques"></a>
<a id="lightprocess-calibration-stacking-et-mosaïques"></a>

<a id="22-lightprocess-calibration-stacking-et-mosaïques"></a>

## 3.2. lightProcess — calibration, stacking et mosaïques

<a id="manuel-d-utilisation_1"></a>
<a id="manuel-dutilisation_1"></a>

<a id="221-manuel-dutilisation"></a>

### 3.2.1. Manuel d’utilisation

[Présentation](lightProcess/README.md), [commandes de démarrage](lightProcess/GUIDE.md)
et [organisation des sessions](lightProcess/SESSIONS.md).

<a id="options-et-configuration_1"></a>

<a id="222-options-et-configuration"></a>

### 3.2.2. Options et configuration

[Options par étape](lightProcess/OPTIONS.md) et
[paramètres partagés avec postProcess](lightProcess/README.md#paramètres-siril-partagés).

<a id="traitements-et-sorties_1"></a>

<a id="223-traitements-et-sorties"></a>

### 3.2.3. Traitements et sorties

[Parcours complet](lightProcess/treatments/README.md),
[mosaïques](lightProcess/MOSAIC.md) et
[résultats, reprises et journaux](lightProcess/treatments/OUTPUTS.md).

<a id="postprocess-post-traitement-et-rendu-final"></a>

<a id="23-postprocess-post-traitement-et-rendu-final"></a>

## 3.3. postProcess — post-traitement et rendu final

Présentation : [Principe du post-traitement](postProcess/principle.md), avec
le diagramme de séquence des traitements, des couches et de la recomposition.

<a id="manuel-d-utilisation_2"></a>
<a id="manuel-dutilisation_2"></a>

<a id="231-manuel-dutilisation"></a>

### 3.3.1. Manuel d’utilisation

[Lancer un traitement](postProcess/README.md#lancer-un-traitement),
[ordre des étapes](postProcess/README.md#ordre-et-circulation-des-images) et
[enchaînement depuis lightProcess](postProcess/pipeline.md).

<a id="options-et-configuration_2"></a>

<a id="232-options-et-configuration"></a>

### 3.3.2. Options et configuration

[Configuration et mémorisation](postProcess/OPTIONS.md),
[choix CPU/GPU](postProcess/compute-backend.md) et
[activation des traitements](postProcess/README.md#utiliser-seulement-certaines-étapes).

<a id="traitements-et-sorties_2"></a>

<a id="233-traitements-et-sorties"></a>

### 3.3.3. Traitements et sorties

[Manuel complet](postProcess/README.md), [restauration](postProcess/restoration.md),
[AutoGHS](postProcess/auto-ghs.md) et [exports FITS et JPEG](postProcess/render-exports.md).

<a id="solareclipsegif-animation-solaire"></a>

<a id="24-solareclipsegif-animation-solaire"></a>

## 3.4. solarEclipseGif — animation solaire

<a id="manuel-d-utilisation_3"></a>
<a id="manuel-dutilisation_3"></a>

<a id="241-manuel-dutilisation"></a>

### 3.4.1. Manuel d’utilisation

[Présentation](solarEclipseGif/README.md) et [guide du script](solarEclipseGif/GUIDE.md).

<a id="options-et-r-sultats"></a>
<a id="options-et-résultats"></a>

<a id="242-options-et-résultats"></a>

### 3.4.2. Options et résultats

[Paramètres](solarEclipseGif/OPTIONS.md),
[commandes](solarEclipseGif/GUIDE.md#commandes) et
[fichiers générés](solarEclipseGif/GUIDE.md#fichiers-generes).

<a id="kstarsanalyze-journaux-d-acquisition-ekos"></a>
<a id="kstarsanalyze-journaux-dacquisition-ekos"></a>

<a id="25-kstarsanalyze-journaux-dacquisition-ekos"></a>

## 3.5. kstarsAnalyze — journaux d’acquisition Ekos

<a id="manuel-d-utilisation_4"></a>
<a id="manuel-dutilisation_4"></a>

<a id="251-manuel-dutilisation"></a>

### 3.5.1. Manuel d’utilisation

[Fenêtre native et rapports HTML](kstarsAnalyze/README.md).

<a id="options"></a>

<a id="252-options"></a>

### 3.5.2. Options

[Options de ligne de commande](kstarsAnalyze/OPTIONS.md).

<a id="guideloganalyze-journaux-de-guidage"></a>

<a id="26-guideloganalyze-journaux-de-guidage"></a>

## 3.6. guideLogAnalyze — journaux de guidage

<a id="manuel-d-utilisation_5"></a>
<a id="manuel-dutilisation_5"></a>

<a id="261-manuel-dutilisation"></a>

### 3.6.1. Manuel d’utilisation

[Explorer une nuit](guideLogAnalyze/README.md#explorer-une-nuit),
[mesures et statistiques](guideLogAnalyze/README.md#mesures-et-statistiques) et
[export HTML](guideLogAnalyze/README.md#export-html-autonome).

<a id="options_1"></a>

<a id="262-options"></a>

### 3.6.2. Options

[Options de ligne de commande](guideLogAnalyze/OPTIONS.md).

<a id="g-n-rer-la-documentation"></a>
<a id="générer-la-documentation"></a>

<a id="27-générer-la-documentation"></a>

## 3.7. Générer la documentation

<a id="manuel-d-utilisation_6"></a>
<a id="manuel-dutilisation_6"></a>

<a id="271-manuel-dutilisation"></a>

### 3.7.1. Manuel d’utilisation

[Construction locale et publication GitHub Pages](generate_docs_html/README.md).

<a id="options_2"></a>

<a id="272-options"></a>

### 3.7.2. Options

[Options du constructeur](generate_docs_html/OPTIONS.md)
pour `build_documentation.py` et `build_docs.sh` ; le même manuel décrit
l’ancien point d’entrée `generate_docs_html.py`.

<a id="utilitaires"></a>

<a id="28-utilitaires"></a>

## 3.8. Utilitaires

| Script | Manuel d’utilisation et arguments |
|---|---|
| `pyecho.py` | [Messages et intégration Siril](pyecho/README.md) |
| `pydir.py` | [Affichage d’un répertoire](pydir/README.md) |
| `trouve_doublons.py` | [Comparaison de contenu et script de nettoyage](trouve_doublons/README.md) |

Pour comprendre les responsabilités des modules communs, consulter
l’[architecture](../architecture/README.md).

## Installation des dépendances du venv

La [commande commune `install_dependances`](install_dependances/README.md)
détecte automatiquement Linux CUDA ou Mac Apple Silicon. `--test` vérifie le
venv sans installation ; `--reset` le supprime puis le recrée complètement.

Les détails des moteurs sont décrits dans [CUDA](install_cuda/README.md)
et [Apple Silicon MPS/CoreML](install_macos/README.md).

<a id="29-comparerestoration-comparaison-des-résultats"></a>

## 3.9. compareRestoration — comparaison des résultats

[Manuel](compareRestoration/README.md), [options](compareRestoration/OPTIONS.md)
et [lecture des critères](compareRestoration/FORMAT.md) : tableaux HTML et CSV
comparant les traitements et chaînes de plusieurs répertoires existants.
