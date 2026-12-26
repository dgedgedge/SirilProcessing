# postProcess — post-traitement d’une image FITS

[Documentation](../../README.md) › [Scripts](../README.md) › postProcess

Présentation : [Principe du post-traitement et diagramme de séquence](principle.md).
Le [processus de traitement](../../process/README.md) décrit l’ensemble du
parcours. postProcess exécute les étapes
[03 — photométrie](../../process/03_photometrie.md),
[04 — correction optique](../../process/04_aberration_remover.md),
[05 — restauration](../../process/05_restoration.md),
[06 — rendu AutoGHS](../../process/06_autoghs.md) et
[07 — couleur et publication](../../process/07_color.md).
Les numéros des rapports d’un lancement autonome diffèrent de ces répertoires.
Un [signal sonore de fin](completion-sound.md), désactivable, annonce le succès de la commande.

`bin/postProcess.py` traite une image FITS dans cet ordre :
**correction du gradient → étalonnage spectrophotométrique → [Aberration Remover conditionnel](aberration-stage.md) → comparaison des chaînes complètes de restauration**.
Chaque étape reçoit l’image retenue par la précédente et produit un rapport JSON.
Les [contrôles de qualité sont des processeurs récursifs](quality-processors.md),
avec des analyses indépendantes sur étoiles, tuiles et régions diffuses.
Le [bruit sur tuiles](noise-tiles.md) utilise un échantillon spatial plafonné
et des lots NumPy/PyTorch, selon la politique CPU/GPU commune. Les filtres et
statistiques partagent un [moteur PyTorch CUDA/MPS](torch-compute.md).
Les [temps de traitement](timings.md) sont journalisés en INFO et enregistrés
dans les rapports pour auditer les préparations, moteurs et contrôles de restauration.
La [carte des zones GHS](ghs-weak-structures.md#zones-map)
montre en couleurs les populations de luminosité et les structures détectées
sur l'entrée starless, dans `starless_zones.png`.
La [qualité astrophotographique](quality.md) utilise par défaut des masques fixes,
des mesures de bruit avec incertitude et des diagnostics du signal diffus.
`--quality-mode legacy --no-restoration-compare-chains` retrouve les métriques
historiques et les comparaisons par étape.
La comparaison des chaînes débruitage → netteté est active par défaut ;
l’ordre inverse reste optionnel. `--no-restoration-compare-chains` rétablit
les comparaisons par étape, déconvolution puis débruitage. Voir la
[synthèse des essais et des éliminations](quality.md#synthèse-des-essais-et-des-éliminations).
Les six traitements sont activés par défaut ; leur activation peut être
modifiée par la ligne de commande ou par la configuration mémorisée.

Cette commande s’utilise séparément sur un résultat de stacking ou une mosaïque,
ou s’enchaîne dans [lightProcess](../lightProcess/README.md) avec `--postprocess`.
Les deux entrées utilisent le même
[processeur complet et ses paramètres](pipeline.md). Elle ne réalise ni
la calibration des poses brutes, ni leur empilement. Le
[rendu final AutoGHS](auto-ghs.md) est exécuté après la restauration :
il sépare les étoiles avec StarNet et produit une image finale étoilée RANGE,
en FITS et [JPEG](render-exports.md), avec ses histogrammes de diagnostic.
Il est activé par défaut ; `--disable-autoghs` conserve la sortie linéaire.
Les [deux classes de traitement indépendantes](stretch-branches.md) possèdent
chacune leurs exports, diagnostics et galerie d’essais.
La [courbe stellaire globale](stellar-selection.md) est calibrée sur les pics.
L’[objectif de visibilité de 30 %](stellar-appearance.md) guide son choix sous
les gardes de finesse et d’ailes, sans correction spatiale.
La [courbe de transformation cumulée](stretch-transfer.md) accompagne chaque
histogramme d’essai, avec ses échantillons float64 et sa recette RGB.

La [passe couleur finale adaptative](final-color.md) renforce ensuite le fond
sans étoiles étiré par GHS, puis le recompose avec les étoiles déjà rendues.
`--disable-final-color` la désactive et `--color-only` permet de la relancer
sur les couches existantes. Le [diagramme de séquence](principle.md#sequence-postprocessing-couleur)
montre les deux couches, leurs recompositions et les exports de l'image complète.

Par défaut, la restauration n'essaie que GraXpert pour le débruitage et le
Richardson-Lucy amorti du projet pour la netteté ; `--restoration-all-engines`
ajoute Cosmic Clarity et Siril ([moteurs essayés](restoration.md#restoration-default-engines)).
GraXpert est activé automatiquement lorsque des poids locaux
valides sont présents, sauf désactivation explicite (`--no-enable-graxpert` ou
configuration sauvegardée). ONNX Runtime s’installe avec
`bin/install_dependances.sh`. `--enable-graxpert` force l’activation et
l’acquisition des poids manquants ; voir [GraXpert et ses modèles](graxpert.md).

<a id="manuel-d-utilisation"></a>
<a id="manuel-dutilisation"></a>

## 1. Manuel d’utilisation

<a id="lancer-un-traitement"></a>

### 1.1. Lancer un traitement

Le script demande automatiquement le profil performance et inhibe la veille
pendant le calcul. Cette [protection énergétique](power-guard.md) est facultative :
si D-Bus ou ses services sont indisponibles, le traitement continue normalement.
Il a aussi la [priorité du GPU](gpu-lease.md) sur le modèle de langage local.

Depuis la racine du projet :

```bash
bin/postProcess.sh image_RGB.fit rapports/ \
  --photometry-object M20
```

Le premier argument est le FITS d’entrée. Le second, facultatif, choisit le
**répertoire de sortie** (un ancien chemin de rapport JSON reste accepté et son
dossier parent est utilisé). Sans cet argument, les sorties sont écrites à côté
du fichier source.

Chaque exécution crée un nom de base `<image>_postprocess` :

- dossier d’étapes et d’artefacts intermédiaires :
  `<image>_postprocess/`
- rapport global : `<image>_postprocess.json`
- FITS final : `<image>_postprocess.fits`
- JPEG final si AutoGHS est actif : `<image>_postprocess.jpg`

Le rapport global et le FITS final sont donc au même niveau que le dossier
d’étapes et partagent son nom de base.

Avec la [couleur finale](final-color.md) activée, le rendu GHS est conservé
dans `<image>_postprocess_ghs.fits/.jpg` et le résultat saturé porte le nom
`<image>_postprocess_saturated.fits/.jpg`. Son annotation est
`<image>_postprocess_saturated_annotated.png`.

Le wrapper conserve le dossier de lancement pour résoudre les chemins relatifs.
L’appel Python équivalent, avec le venv déjà activé, est :

```bash
python bin/postProcess.py image_RGB.fit rapports/
bin/postProcess.sh --help
```

Les étapes utilisant Siril génèrent des scripts exigeant **Siril 1.4 au minimum**.
L’entrée de la séquence complète doit être une image **RGB linéaire déjà
dématricée**, nécessaire à la photométrie. Le débruitage et la déconvolution
acceptent aussi les images monochromes, mais refusent une image CFA encore
identifiée par `BAYERPAT`. Pour une image monochrome, désactiver la photométrie et AutoGHS.
La recherche d’objet au CDS et les catalogues distants nécessitent un accès réseau.
Voir [l’installation](../../INSTALLATION.md) pour l’environnement du projet.

<a id="ordre-et-circulation-des-images"></a>

### 1.2. Ordre et circulation des images

```mermaid
flowchart TD
    A["FITS source"] --> G["01 · Correction du gradient"]
    G --> P["02 · Astrométrie Gaia et couleurs SPCC"]
    P --> AR["03 · Aberration Remover<br/>si un défaut est mesuré"]
    AR --> C{"Comparer les chaînes ?"}
    C -->|Non| D["04 · Évaluation séquentielle<br/>des moteurs de netteté actifs"]
    D --> V{"Candidat accepté<br/>avec score positif ?"}
    V -->|Oui| S["Retenir le meilleur candidat"]
    V -->|Non| E["Conserver l’entrée de la déconvolution"]
    S --> N["05 · Évaluation séquentielle<br/>des débruiteurs actifs"]
    E --> N
    N --> Q{"Candidat accepté<br/>avec score positif ?"}
    Q -->|Oui| B["Retenir le meilleur candidat"]
    Q -->|Non| O["Conserver l’entrée du débruitage"]
    C -->|Oui, par défaut| H["04 · Chaînes : identité,<br/>moteurs seuls et associations"]
    H --> I["Contrôles locaux, puis comparaison<br/>finale à la référence commune"]
    I --> T["Retenir la meilleure chaîne sûre<br/>de score positif, sinon l’identité"]
    B --> U{"AutoGHS activé ?"}
    O --> U
    T --> U
    U -->|Oui, par défaut| F["06 · Rendu AutoGHS et étoiles<br/>puis couleur finale si activée"]
    U -->|Non| R["Exports FITS, JPEG si produit<br/>Diagnostics et rapport global"]
    F --> R
```

Le schéma décrit le mode `reliable`, avec les traitements linéaires actifs
et le rendu AutoGHS facultatif, activé par défaut.
Par défaut, le Richardson-Lucy amorti produit les candidats de netteté et
GraXpert ceux du débruitage ; avec `--restoration-all-engines`, ou si l'un
d'eux n'est pas disponible (mode `legacy` pour Richardson-Lucy, poids absents
pour GraXpert), Siril et Cosmic Clarity sont aussi essayés pour cette
opération. Les activations des moteurs sont respectées.
Une étape désactivée transmet l’image courante à la suivante. En mode fiable,
une erreur technique d’un moteur est auditée, puis les autres sont essayés.
Les erreurs de gradient, de photométrie, d’Aberration Remover ou de publication restent bloquantes.
Un échec du rendu AutoGHS est également bloquant. En comparaison de chaînes,
les associations suivent par défaut l’ordre débruitage puis netteté ; l’ordre
inverse s’ajoute avec `--restoration-reverse-order`. Dans la branche par étapes
isolées, la netteté précède toujours le débruitage.
Un refus de qualité conserve l’entrée et permet de poursuivre. Le mode
`legacy` conserve les exceptions bloquantes historiques des moteurs et peut
retenir un candidat accepté même si son score n’est pas positif.

Les numéros suivants sont ceux des rapports d’un **lancement autonome**. Dans
l’arborescence de lightProcess, ils suivent les [répertoires du processus](../../process/README.md#etapes).

| Position | Traitement | Classe | Effet sur l’image |
|---|---|---|---|
| 01 | `gradient` | `GradientExtractor` | Soustrait les variations du fond |
| 02 | `photometry` | `PhotometricColorCalibrator` | Résout l’astrométrie et étalonne les couleurs |
| 03 | `aberration` | `AberrationCorrectionStage` | Corrige un défaut optique mesuré si le gain est utile |
| 04 | `deconvolution` | `DeconvolutionProcessor` (orchestrateur) | Améliore la finesse avec contrôle des étoiles et des artefacts |
| 05 | `denoise` | `NoiseReductionProcessor` (orchestrateur) | Réduit le bruit si les contrôles de qualité sont satisfaits |
| 06 | `autoghs` | `AutoGHSFinalRenderer` | Sépare, étire et recompose le fond et les étoiles |

Les indices restent fixes lorsqu’une étape est désactivée. Les options
`--enable-gradient`, `--enable-photometry`, `--enable-aberration`, `--enable-denoise` et
`--enable-deconvolution` activent explicitement les étapes correspondantes ; les
options `--disable-…` les désactivent. Les variantes `--enable_<préfixe>` et
`--disable_<préfixe>` sont également acceptées. Hors comparaison des chaînes,
leur ordre reste fixe. La comparaison des chaînes, active par défaut, remplace les étapes 04/05
par `04_restoration`, en respectant leurs activations ; voir les
[chaînes complètes](quality.md#chaînes-complètes).

<a id="utiliser-seulement-certaines-tapes"></a>
<a id="utiliser-seulement-certaines-étapes"></a>

### 1.3. Utiliser seulement certaines étapes

```bash
# Image monochrome : pas d’étalonnage photométrique RGB.
bin/postProcess.sh image_mono.fit rapports/mono.json --disable-photometry --disable-autoghs

# Photométrie seule, avec une focale et une taille de pixel données en exemple.
bin/postProcess.sh image_RGB.fit rapports/couleurs.json \
  --disable-gradient --enable-photometry --disable-denoise --disable-deconvolution --disable-autoghs \
  --photometry-object M20 --photometry-focal 750 --photometry-pixelsize 3.76

# Débruitage seul, sans modifier les réglages mémorisés.
bin/postProcess.sh image.fit rapports/bruit.json \
  --disable-gradient --disable-photometry --enable-denoise --disable-deconvolution --disable-autoghs

# Déconvolution seule avec PSF stellaire et repli adaptatif autorisé.
bin/postProcess.sh image.fit rapports/details.json \
  --disable-gradient --disable-photometry --disable-denoise --enable-deconvolution --disable-autoghs \
  --deconvolution-psf-method stars --deconvolution-adaptive
```

Pour l’utilisation Python et l’ajout d’un traitement, consulter
[le contrat de la séquence](../lightProcess/treatments/postprocess/SEQUENCE_PROCESSOR.md).

Le lanceur utilise le Python du venv existant sans installer ni mettre à jour
les dépendances, y compris avec `--help`. La sélection suit `VENV_DIR`, `.venv`,
puis `venv`. Si l’environnement manque, il indique la commande d’installation.
Voir [Installation](../../INSTALLATION.md) pour préparer les prérequis.

Les classes des traitements sont enregistrées avant le parsing. Les valeurs
résolues sont ensuite liées aux classes avant la création des instances, y
compris les enfants. Voir la [liaison des paramètres](../lightProcess/treatments/postprocess/SEQUENCE_PROCESSOR.md#résolution-et-liaison-hiérarchique-des-paramètres).

Les poids Cosmic Clarity manquants ou corrompus sont téléchargés avant leur
chargement dans `tmp/cache/models/cosmicclarity/` par défaut, ou dans le dossier
`--cosmic-model-dir` résolu. Voir [installation et téléchargement](cosmic-clarity.md#installation-et-lancement).

En mode `--quality-mode legacy`, pour la netteté Cosmic Clarity, les grands catalogues sont contrôlés selon la
[représentativité spatiale et en flux](cosmic-clarity.md#matching-representation),
avec une alerte de fraction au lieu du rejet automatique à 70 %.

Les journaux détaillent les mesures, seuils et verdicts de chaque contrôle ; voir
[la lecture des motifs](cosmic-clarity.md#lecture-des-motifs-dans-le-journal).

La [mesure aux positions initiales](reference-stars.md) est activée par défaut
pour comparer les candidats Siril, Cosmic Clarity et GraXpert. Les moteurs Siril
et Clarity acceptent `--no-deconvolution-reference-measurements` pour rétablir
les catalogues indépendants ; GraXpert et les contrôles finaux des chaînes
conservent les mesures aux positions initiales. Le diagnostic conserve le SNR
et les motifs d’échec individuels.

La [structure des traitements de restauration](restoration.md) distingue les
orchestrateurs des moteurs Siril, Cosmic Clarity et GraXpert, tous de type `processor`.

Les moteurs Siril organisent leur calcul en [phases d’exécution indépendantes](restoration.md#siril-execution-phases), avec un état propre à chaque appel. L’élargissement de la PSF ne modifie pas le seuil d’appariement configuré.

Le [rendu final AutoGHS](auto-ghs.md) termine cette séquence par défaut.
Voir aussi son [moteur et ses histogrammes](auto-ghs-algorithm.md) et le
[traitement séparé des étoiles](star-rendering.md). Le mode
[champ stellaire](star-field.md) rend un amas sans nébulosité sans séparation.
En mode `auto`, une
saturation mémoire GPU (CUDA ou MPS) dans le moteur GHS autorise une reprise CPU unique,
sans relancer StarNet. Les autres pannes restent fatales, sans substitution
de rendu ; voir la [politique CPU/GPU](compute-backend.md).

<a id="options-et-configuration"></a>
<a id="configuration-et-m-morisation"></a>
<a id="configuration-et-mémorisation"></a>
<a id="choix-du-calcul-cpu-gpu"></a>
<a id="choix-du-calcul-cpugpu"></a>
<a id="options-des-traitements"></a>

## 2. Options et configuration

Consulter la [référence des options de postProcess](OPTIONS.md). Les tableaux et réglages y sont regroupés.


<a id="traitements-d-taill-s"></a>
<a id="traitements-détaillés"></a>

## 3. Traitements détaillés

<a id="moteur-cosmic-clarity-optionnel"></a>

### 3.1. Moteur Cosmic Clarity optionnel

Cosmic Clarity et Siril sont activés par défaut, mais ne sont essayés
qu'avec `--restoration-all-engines`, en mode `legacy`, ou pour une opération
dont le moteur par défaut (GraXpert en débruitage, Richardson-Lucy amorti en
netteté) n'est pas disponible ([moteurs essayés](restoration.md#restoration-default-engines)).
Chaque étape de restauration évalue alors séquentiellement ses moteurs
essayés sur la même entrée : jusqu'à trois moteurs de netteté (Siril, Cosmic
Clarity et, hors mode `legacy`, le Richardson-Lucy amorti) et jusqu’à trois
débruiteurs avec GraXpert. `--disable-clarity` désactive Cosmic Clarity ;
`--no-restoration-siril` écarte Siril en mode fiable ; `--no-deconvolution-rl`
écarte le Richardson-Lucy amorti. Pour utiliser uniquement le moteur Siril,
passer `--disable-clarity`, `--no-enable-graxpert` et `--no-deconvolution-rl` :
les deux moteurs par défaut manquent et Siril reste le seul moteur activé de
chaque opération.
Si aucune déconvolution n’est acceptée, le statut reste
`no_safe_improvement` et l’image reçue est conservée. Si aucun débruitage n’est
accepté, l’image reçue est également conservée.

Algorithme appliqué en mode comparatif :

1. exécution séquentielle des moteurs actifs ;
2. contrôles de qualité sur chaque candidat, avec mêmes références stellaires
   et mêmes masques de ciel en mode fiable ;
3. conservation des seuls candidats `accepted` ;
4. calcul d’un score interne par candidat (netteté ou débruitage) ;
5. en mode fiable, sélection du score maximal strictement positif, sinon
   conservation de l’image d’entrée.

```bash
bin/install_dependances.sh
bin/postProcess.sh image_RGB.fit --restoration-all-engines
bin/postProcess.sh image_RGB.fit --disable-clarity --no-enable-graxpert --no-deconvolution-rl
```

L'installeur prépare séparément le venv et les poids vérifiés. Le lanceur
`postProcess.sh` utilise ensuite ce venv sans installation ni mise à jour.
`--restoration-all-engines`, `--enable-clarity` et `--disable-clarity`
appartiennent au programme Python et peuvent être mémorisées avec `-S`.
Les noms des rapports, l'ordre et les contrôles d'acceptation restent les mêmes.
Les algorithmes détaillés ci-dessous décrivent le moteur Siril.
Quand Clarity est actif et essayé, un candidat Cosmic Clarity est ajouté à
chaque étape de restauration. GraXpert ajoute son propre candidat de
débruitage lorsque ses poids sont présents ou que son activation est forcée.
Voir [Cosmic Clarity](cosmic-clarity.md) pour les classes, modèles, paramètres,
ressources, différences avec l'amont et limites de validation.

<a id="01-correction-du-gradient"></a>

### 3.2. Correction du gradient (étape 01)

Le gradient est une variation lente du fond de ciel. Le traitement estime ce
fond puis soustrait ses variations **en conservant son niveau au centre de
l’image**. Il travaille séparément sur chaque canal, produit un FITS flottant
et conserve les métadonnées WCS et les extensions FITS.

Deux méthodes sont disponibles :

- **RBF**, par défaut : mesure des médianes locales sur une grille, rejet des
  cellules trop brillantes, puis interpolation avec SciPy. Le lissage règle
  la régularisation du modèle de fond.
- **Polynomiale** : analyse plusieurs degrés et recommande celui du meilleur
  rapport R² / nombre de coefficients, puis ajuste
  ce degré séparément sur chaque canal avec rejet des valeurs aberrantes.

Le PNG facultatif des points de mesure permet d’inspecter l’échantillonnage du
fond. Les grandes nébulosités peuvent influencer l’estimation : comparer le
résultat au FITS d’entrée avant de retenir le réglage.

| Option | Défaut local | Rôle |
|---|---|---|
| `--gradient-method` | `rbf` | `rbf` ou `polynomial` |
| `--gradient-smoothing` | `0.5` | Lissage RBF, de 0 à 1 |
| `--gradient-samples-per-line` | `20` | Densité de la grille RBF |
| `--gradient-grid-tolerance` | `2.0` | Seuil de rejet des cellules brillantes, en sigma robuste |
| `--gradient-keep-all-samples` | désactivé | Conserver aussi les cellules brillantes ; inverse : `--no-gradient-keep-all-samples` |
| `--gradient-min-order` / `--gradient-max-order` | `1` / `3` | Degrés testés en mode polynomial, entre 1 et 5 |
| `--gradient-sample-fraction` | `0.3` | Fraction des pixels ajustés en mode polynomial |
| `--gradient-max-samples` | `10000` | Nombre maximal de pixels ajustés en mode polynomial |
| `--gradient-points` | `100` | Nombre de points affichés pour l’analyse polynomiale |
| `--gradient-measurement-image` | activé | PNG de contrôle ; désactiver avec `--no-gradient-measurement-image` |
| `--gradient-output` | dossier du rapport individuel | Répertoire du FITS corrigé et des aperçus |

Pour ne lancer que cette étape :

```bash
bin/postProcess.sh image.fit rapports/gradient.json \
  --enable-gradient --disable-photometry --disable-denoise --disable-deconvolution --disable-autoghs \
  --gradient-method polynomial --gradient-max-order 2
```

Ce traitement utilise Python et ne lance pas Siril.

<a id="02-astrom-trie-et-talonnage-spectrophotom-trique"></a>
<a id="02-astrométrie-et-étalonnage-spectrophotométrique"></a>

### 3.3. Astrométrie et étalonnage spectrophotométrique (étape 02)

Sur une image RGB linéaire, le traitement appelle successivement `platesolve`
puis `spcc` dans Siril, avec **Gaia par défaut pour les deux commandes**.
Pour le plate solving, le catalogue Gaia vérifié dans `tmp/cache/catalogues/gaia/`
est utilisé automatiquement via `localgaia` et des préférences Siril temporaires.
Sans cache conforme, le catalogue distant est utilisé. Le catalogue spectral
SPCC reste distinct. Voir [le cache commun](../install_dependances/resources.md).
L’astrométrie associe les pixels à des coordonnées célestes ; SPCC utilise les
spectres stellaires Gaia DR3 et les réponses spectrales du capteur et des filtres
pour étalonner les couleurs. `--photometry-method pcc` permet de choisir PCC.
Les profils SPCC non précisés sont repris des préférences Siril, sauf le filtre
OSC : option du programme, puis champ `FILTER` du FITS, sinon `No filter`.
Vérifier que les profils correspondent à l’acquisition. Voir [SPCC, profils et orientation](photometry.md).

Le centre du champ peut être donné par un nom d’objet recherché au CDS ou par
ses coordonnées ICRS/J2000 en degrés. Ces deux options sont exclusives. Sans
centre explicite, Siril utilise les informations disponibles dans l’image et
ses réglages. L’astrométrie est toujours recalculée même si un WCS existe,
avec retournement autorisé par Siril. L’étalonnage des couleurs est ensuite
exécuté à chaque lancement de l’étape, même si l’image a déjà été étalonnée.

| Option | Rôle ; défaut local si non précisé |
|---|---|
| `--photometry-object NOM` | Recherche au CDS ; aucun objet par défaut |
| `--photometry-coordinates RA DEC` | Centre en degrés ; RA dans `[0, 360[`, DEC dans `[-90, 90]` |
| `--photometry-focal MM` | Focale ; sinon métadonnées/réglages Siril |
| `--photometry-pixelsize UM` | Taille effective du pixel ; tenir compte du binning et du rééchantillonnage |
| `--photometry-force` | Option de compatibilité ; la résolution est systématiquement refaite |
| `--photometry-noflip` | Conserver l’orientation pendant la résolution, désactivé par défaut |
| `--photometry-downscale` | Sous-échantillonner pour la résolution, désactivé par défaut |
| `--photometry-method` | `spcc` (défaut) ou `pcc` |
| `--photometry-osc-sensor` / `--photometry-mono-sensor` | Nom exact du capteur SPCC ; options exclusives, sinon préférences Siril |
| `--photometry-osc-filter` / `--photometry-osc-lpf` | Filtre OSC : option, puis FITS `FILTER`, sinon `No filter` ; passe-bas : sinon préférences Siril |
| `--photometry-red-filter` / `--photometry-green-filter` / `--photometry-blue-filter` | Filtres du RGB composé avec un capteur mono ; sinon préférences Siril |
| `--photometry-white-reference` | Référence de blanc SPCC ; sinon préférences Siril |
| `--photometry-solve-catalog` | `tycho2`, `nomad`, `localgaia`, `gaia`, `ppmxl`, `brightstars` ou `apass` ; défaut `gaia` |
| `--photometry-catalog` | Défaut `gaia` ; SPCC accepte `gaia` ou `localgaia`, PCC accepte aussi `nomad` et `apass` |
| `--photometry-limitmag` | Magnitude limite positive pour SPCC/PCC ; non imposée par défaut |
| `--photometry-output` | FITS étalonné ; par défaut `02_photometry.fits` dans le dossier des étapes |

Le résultat n’est publié qu’après réussite de Siril et vérification des dimensions
et de la présence d’un WCS céleste. Le rapport conserve les coordonnées utilisées,
la méthode, les catalogues, les profils transmis et la provenance du filtre, les commandes,
les chemins du script et du journal, ainsi que `output_image`. Il indique aussi
si un WCS existait, si une résolution était demandée et si un retournement était
autorisé. `--photometry-noflip` empêche le retournement lors de la résolution ;
il ne tourne pas l’image vers le nord. SPCC ne réoriente pas l’image.

<a id="03-d-convolution-contr-l-e"></a>
<a id="03-déconvolution-contrôlée"></a>

<a id="34-déconvolution-contrôlée-étape-03-en-mode-séparé"></a>

### 3.4. Déconvolution contrôlée (étape 04 en mode séparé)

La déconvolution cherche à réduire l’étalement des étoiles et des détails, sur
une copie de l’image reçue. Par défaut, seul le Richardson–Lucy amorti est
essayé ; avec `--restoration-all-engines`, en mode `legacy` ou avec
`--no-deconvolution-rl`, jusqu'à trois moteurs de netteté sont comparés sur
la même entrée : la commande `rl` de **Siril** (Richardson–Lucy par descente de
gradient, régularisation TV), le **Richardson–Lucy amorti** du projet (PyTorch
sur CUDA/MPS, NumPy/SciPy sur CPU, hors mode `legacy`) et **Cosmic Clarity**. La
[référence de la déconvolution](deconvolution.md) décrit la PSF, les zones de
recherche, les critères et les options.

Le moteur Siril fait d’abord un essai simple sur l’image entière (PSF aveugle,
10 itérations, pas normalisé `0.0003`), puis, par défaut, une
[recherche adaptative du pas](deconvolution.md#deconvolution-step-search) sur
une zone centrale et une zone d’étoiles brillantes : montée par sauts calculés
depuis `0.0001`, dichotomie géométrique, essai sur l’image entière des
meilleurs candidats. Richardson–Lucy amorti cherche de même le nombre
d’itérations. Un halo plus sombre que le ciel autour des étoiles est relevé
avant les mesures.

L’acceptation repose sur les mêmes étoiles avant et après : au moins 10 paires,
et 70 % des étoiles valides retrouvées ou au moins 1 000 paires, par défaut. Il faut un gain d’au moins 2 %
sur la FWHM moyenne et le ratio médian apparié, sans perte de rondeur moyenne
supérieure à `0.01`. Le bruit ne doit pas dépasser 1,15 fois son niveau initial,
et la fraction de nouveaux anneaux ne doit pas dépasser 10 %. Les halos sombres,
anneaux brillants, rebonds et anneaux aplatis autour des étoiles brillantes,
une copie décalée des étoiles (`stellar_ghosts`), une baisse du pic des
étoiles brillantes (`stellar_peak_loss`), ainsi qu’une perte significative de
flux stellaire, rejettent aussi le candidat ; voir les [contrôles d’acceptation](deconvolution.md#contrôles-dacceptation).
Les contrôles d’artefacts portent sur tous les canaux.
Le bruit est mesuré sur les masques fixes décrits dans
[Qualité astrophotographique](quality.md). Un bruit `UNKNOWN` n’est pas validé,
mais n’interdit pas à lui seul une amélioration stellaire en déconvolution.
Des anneaux impossibles à mesurer rejettent le candidat. Les contrôles de flux
diffus et un gain de flux stellaire restent diagnostiques, sauf activation de
`--quality-enforce-diffuse`.

#### Détail du candidat Cosmic Clarity (mode comparatif)

Les modes suivent ceux de l’auteur : luminance par défaut pour la netteté et
le débruitage, avec options R/V/B séparés et débruitage de chrominance.
Voir [modes couleur Cosmic Clarity](cosmic-color.md) pour les options et les
limites de conservation des couleurs.


En mode comparatif, l’étape produit aussi un candidat neuronal :

- application du modèle stellaire puis des modèles non stellaires
  (interpolation sur le rayon `--cosmic-nonstellar-radius`) ;
- mélange entrée/prédiction selon `--cosmic-stellar-amount` et
  `--cosmic-nonstellar-amount` ;
- écriture d’un candidat FITS dédié, puis mesures Siril avant/après sur le même
  canal (`--deconvolution-layer`) et appariement stellaire identique.

Les candidats acceptés sont ensuite comparés :

- seuls les candidats au statut `accepted` sont éligibles ;
- un [score de netteté](cosmic-clarity.md#score-de-sélection-utilisé) est calculé
  pour chaque candidat accepté ;
- le candidat au score maximal devient `04_deconvolution.fits` ;
- si aucun candidat accepté ne bat l’identité en mode fiable, l’étape renvoie `no_safe_improvement` et
  conserve l’image d’entrée.

Les essais sont numérotés dans le journal et dans `attempts[].number` du
rapport JSON. Une erreur locale de PSF (par exemple moins de trois étoiles
admissibles même sur le champ entier) est conservée dans l’audit et
invalide la recherche de ce moteur seulement. Les zones testées figurent dans
`adaptive_crop_attempts` et `bright_crop`. Utiliser
`--no-deconvolution-adaptive` pour limiter Siril à l’essai simple, et
`--no-deconvolution-rl` pour retirer Richardson–Lucy amorti.
Avec `--restoration-all-engines`, le candidat Cosmic Clarity reste évalué et
sélectionnable.
Pour les étapes de déconvolution et de débruitage, le journal `INFO` présente
les évaluations actives, leurs mesures et verdicts, les scores des candidats
acceptés puis le choix final. Voir le [détail du journal comparatif](cosmic-clarity.md#déroulé-comparatif-des-étapes-04-et-05).

Chaque moteur recrée son dossier de travail, par exemple
`04_deconvolution_siril_work/` ou
`04_deconvolution_cosmic_clarity_work/`. Le nom sans suffixe de moteur
(`04_deconvolution_work/`) concerne l’appel direct Siril historique en
mode `legacy`, sans Clarity. Cela évite les reliquats d’un lancement précédent.

Les options (`--deconvolution-…`) et leurs défauts sont regroupés dans
[la référence de la déconvolution](deconvolution.md#deconvolution-options).

Si aucun essai n’est accepté, l’audit de déconvolution prend le statut
`no_safe_improvement` et la séquence continue avec l’image reçue par cette étape.
Le journal principal indique explicitement que la déconvolution n’a pas été
appliquée. Les essais et diagnostics sont conservés ; les contrôles quantitatifs
restent à compléter par l’inspection des images, notamment des étoiles brillantes
et des nébulosités.

<a id="04-r-duction-du-bruit"></a>
<a id="04-réduction-du-bruit"></a>

<a id="35-réduction-du-bruit-étape-04-en-mode-séparé"></a>

### 3.5. Réduction du bruit (étape 05 en mode séparé)

Le traitement utilise la commande Siril `denoise -vst`, avec transformation
stabilisatrice de variance Anscombe, en flottant 32 bits. Il compare les
catalogues stellaires avant et après sur les mêmes étoiles : canal vert pour
une image RGB, canal unique pour une image monochrome.

Ce paragraphe décrit le traitement **Siril**. Les candidats **Cosmic Clarity**
et **GraXpert**, lorsqu’ils sont actifs, sont évalués séparément et
séquentiellement, puis départagés automatiquement.

Le candidat est accepté seulement si les contrôles suivants sont satisfaits :

- au moins 10 étoiles appariées et 70 % des étoiles valides initiales retrouvées,
  dans un rayon d’un pixel ;
- augmentation de la FWHM moyenne et du ratio médian apparié limitée à 3 % par défaut ;
- perte de rondeur moyenne au plus égale à `0.01` ;
- diminution mesurée du bruit sur tous les canaux et fraction de nouveaux anneaux
  stellaires ne dépassant pas 10 %.

En mode fiable, le bruit utilise les masques fixes et l’incertitude bootstrap
de [Qualité astrophotographique](quality.md), avec `noise_unknown` si le ciel
fiable manque. Une baisse numérique ne suffit pas à la sélection : le score
doit rester positif après pénalités. `--quality-enforce-significance` exige
en plus le gain utile configuré, 5 % par défaut, avec sa significativité.
Les contrôles de flux restent en observation sauf `--quality-enforce-diffuse`.
Les anneaux non mesurables rejettent également le candidat.

#### Comparaison des candidats de débruitage

En mode comparatif, l’étape calcule aussi un candidat neuronal de débruitage
(`--cosmic-denoise-amount`, modèle AI3.6), puis applique les mêmes mesures
stellaires Siril et contrôles d’artefacts que pour Siril.
[GraXpert natif](graxpert.md) produit un troisième candidat lorsque ses poids
locaux sont valides ou que son activation est forcée, sauf désactivation explicite.
Chaque moteur recrée son
propre dossier `05_denoise_<moteur>_work/`. Le dossier sans suffixe
`05_denoise_work/` concerne le mode direct Siril historique, sans Clarity
ni GraXpert, avec `--quality-mode legacy`.

La sélection suit la même logique que pour la déconvolution :

- seuls les candidats `accepted` participent ;
- le [score de débruitage](cosmic-clarity.md#score-de-sélection-utilisé) utilise
  la borne conservative du gain de bruit en mode fiable ;
- le score maximal strictement positif est retenu et copié en `05_denoise.fits` ;
- sans candidat accepté de score positif, le rapport final de l’étape garde `status: "rejected"`
  et transmet l’image reçue à l’étape.

En mode `legacy`, le score utilise le ratio de bruit historique et l’identité
n’impose pas un score positif aux candidats acceptés.

| Option | Défaut local | Rôle |
|---|---|---|
| `--denoise-modulation` | `0.5` | Intensité du débruitage, entre 0 et 1 |
| `--denoise-max-blur` | `0.03` | Augmentation relative maximale de FWHM, entre 0 et 1 |

Si le candidat est accepté, `05_denoise.fits` devient le FITS final.
Sinon, le rapport indique `status: "rejected"`, détaille `rejection_reasons` et
renvoie l’image précédente dans `output_image`. Les candidats et diagnostics
restent disponibles dans les dossiers des moteurs. En mode fiable, un échec
technique Siril est audité et écarte ce candidat ; les autres moteurs continuent.

<a id="restauration-et-autoghs"></a>

### 3.6. Restauration et AutoGHS

Le mode par défaut compare les [chaînes complètes de restauration](restoration.md) avant le [rendu final AutoGHS](auto-ghs.md). Les [contrôles de qualité](quality.md) et les [exports](render-exports.md) possèdent leurs pages de référence.

<a id="r-sultats-et-journaux"></a>
<a id="résultats-et-journaux"></a>

<a id="relance-autoghs-seul"></a>

### 3.7. Relancer uniquement StarNet et AutoGHS

Reprendre **la même commande**, avec la même entrée, le même répertoire de
sortie et les mêmes options, en ajoutant seulement `--autoghs-only` :

```bash
# Traitement complet.
bin/postProcess.sh image_RGB.fits resultats/ --config reglages.json
# Reprise du rendu final, sans changer l'entrée ni les paramètres.
bin/postProcess.sh image_RGB.fits resultats/ --config reglages.json --autoghs-only
```

Le programme retrouve dans la provenance précédente le FITS linéaire réellement
reçu par AutoGHS (par exemple la sortie de restauration). Il ne repart ni de
l'entrée brute ni du rendu déjà étiré. Les paramètres sont résolus comme pour
un traitement complet : CLI > JSON > défauts ; les options non mémorisées doivent
donc être répétées dans la commande. Les options amont restent acceptées mais
ne provoquent aucun recalcul amont dans ce mode.

La reprise reste possible après un échec du rendu final : le point de reprise
est écrit avant AutoGHS. Les anciens traitements sans rapport global peuvent
être repris si leurs rapports d'étapes établissent un enchaînement cohérent
jusqu'au FITS linéaire existant ; voir les
[contrôles de provenance](pipeline.md). Les exports finaux ne sont pas requis.

Cette option saute le gradient, la photométrie, la déconvolution, le débruitage,
les comparaisons de restauration et leurs aperçus de qualité. Elle active AutoGHS
et la saturation pour cet appel, même si la couleur est désactivée dans le JSON.
Ajouter `--disable-final-color` pour l'écarter explicitement. Les options `only`
indiquent le point de reprise : toutes les étapes suivantes sont ensuite exécutées.
StarNet est relancé, puis les rendus et annotations sont remplacés
aux emplacements habituels. Les étapes amont et leurs rapports sont conservés.
Les prérequis Siril/StarNet et les contrôles de linéarité restent identiques.
Le paramètre de reprise n'est jamais mémorisé avec `-S`.

Depuis `lightProcess`, ajouter de même `--autoghs-only` à la commande complète :
les sessions et le mode mosaïque restent identiques, mais la calibration, le
stacking et la mosaïque sont aussi sautés. Les produits finaux précédents sont
retrouvés avant de reprendre leur dernière partie. `--dry-run` vérifie les
références et annonce la reprise sans exécuter les traitements.

Un historique ou un intermédiaire manquant, une entrée modifiée ou une référence
non linéaire entraîne une erreur avant la remise à zéro d'AutoGHS. Les nouveaux
traitements conservent `<image>_postprocess_resume.json` (chemins, tailles et dates
des fichiers ; ce n'est pas un hash du contenu). Les rapports antérieurs sont
compatibles s'ils contiennent explicitement `autoghs.image_path`, sans pouvoir
vérifier rétroactivement l'intégrité des fichiers. Si le traitement précédent
n'a pas laissé de référence exploitable, refaire un traitement complet.

<a id="relance-restauration"></a>

#### Reprendre à la restauration

`--restoration-only`, ajouté à la même commande, réutilise le gradient, la
photométrie et Aberration Remover du traitement précédent, puis relance la
restauration, AutoGHS, la couleur finale, les exports et l'annotation selon
les activations habituelles :

```bash
bin/postProcess.sh image_RGB.fits resultats/ --config reglages.json --restoration-only
```

La reprise exige le rapport global du traitement précédent et, s'il existe,
son manifeste avec une entrée initiale inchangée. L'entrée enregistrée de la
restauration (`image_path` de l'étape `restoration`, ou `deconvolution` /
`denoise` sans comparaison des chaînes) doit exister, rester linéaire et ne pas
être plus récente que le rapport global. Une étape amont en échec est refusée.
Les rapports des étapes amont sont recopiés dans le nouveau rapport et dans le
point de reprise écrit avant AutoGHS ; une reprise `--autoghs-only` ultérieure
reste donc possible. Les trois options de reprise sont exclusives et ne sont
pas mémorisées par `-S`. Depuis `lightProcess`, l'option saute aussi la
calibration, l'empilement et la mosaïque.

Limite : le rapport global n'est écrit qu'au point de reprise avant AutoGHS.
Un premier traitement interrompu pendant la restauration n'en a pas : la
reprise est impossible et il faut relancer le traitement complet. Un
traitement relancé puis interrompu après avoir réécrit l'entrée de la
restauration est aussi refusé, l'entrée étant plus récente que le rapport.

Le [classement final par morceaux](ghs-histogram-shape.md#13-conservation-de-la-forme)
plafonne le bonus contraste/bruit à 100 % et pénalise progressivement les bosses,
les déformations et la compression brillante. Les objectifs lumineux restent
secondaires ; le déplacement du pic départage les scores égaux. Les réglages
`--ghs-quality-cnr-floor` (0,9), `--ghs-quality-tail-bonus` (0,1) et
`--ghs-quality-object-target` (0,1, séparation objet-ciel visée) respectent la
priorité CLI > configuration > défauts. `--ghs-quality-object-minimum` (0,75)
exige une [visibilité minimale de l'objet](ghs-histogram-shape.md#visibilite-minimale),
mesurée par rapport à la séparation visée : sous ce seuil, la recherche
par morceaux continue sur ce seul objectif. Les encarts détaillent le score, y compris les bosses du pic mesurées
indépendamment de la spline globale. Le recalage BP précède les évaluations ;
son budget compte la perte d'un canal RGB par pixel, tandis que le graphique
montre Y. Voir [les limites et la précision du BP](ghs-blackpoint.md).

La [dernière passe protégée](ghs-highlight-protection.md) est active par défaut.
`--ghs-highlight-retention 0.95` renforce la conservation des nuances brillantes ;
`--ghs-final-mode fixed` permet de comparer l'ancienne courbe finale.

### 3.8. Annotation finale

Une dernière [étape d’annotation](annotations.md) produit par défaut un PNG avec
les noms des objets du champ et un encart de prise de vue en bas à gauche,
après le rendu AutoGHS.
Utiliser `--no-final-annotation` pour la désactiver.

L’encart final indique le type de restauration appliqué et les moteurs retenus,
dans leur ordre d'application. Il affiche aussi les poses indépendantes retenues/total et, pour
une mosaïque, le nombre de panneaux et le détail par panneau. Voir la
[provenance des compteurs](annotations.md#2-informations-affichées-et-limites).

## 4. Résultats et journaux

<a id="rapports-images-et-journaux"></a>

### 4.1. Rapports, images et journaux

En INFO, le début du post-traitement et chacune de ses étapes actives portent
un titre entre deux lignes de `=`. Ces [bandeaux de progression](pipeline.md#bandeaux-du-journal)
apparaissent aussi lors de l’enchaînement depuis lightProcess, dans la console
et le journal par image.

Pour `bin/postProcess.sh image_RGB.fit rapports/`, avec toutes les
étapes actives et acceptées, en mode fiable et avec les poids GraXpert présents :

```text
rapports/
├── image_RGB_postprocess_ghs.fits
├── image_RGB_postprocess_ghs.jpg
├── image_RGB_postprocess_saturated.fits
├── image_RGB_postprocess_saturated.jpg
├── image_RGB_postprocess_saturated_annotated.png
├── image_RGB_postprocess_annotation.json
├── image_RGB_postprocess.json
└── image_RGB_postprocess/
    ├── 00_image_RGB_postProcess.log
    ├── 01_gradient.json
    ├── 01_gradient_image_RGB_gradient_corrected.fits
    ├── 01_gradient_image_RGB_measurement_points.png
    ├── 02_photometry.json
    ├── 02_photometry.fits
    ├── 02_photometry_work/
    ├── 03_aberration.json
    ├── 03_aberration_work/
    ├── 04_restoration.json
    ├── 04_restoration.fits
    ├── 04_restoration_summary.txt
    ├── 04_restoration_work/
    ├── 06_autoghs.json
    ├── 06_final_color.json
    ├── 06_final_color_work/
    ├── 00_normalisation/
    ├── 01_separation/separation_work/
    ├── 03_ghs_stars/
    ├── 03_ghs_starless/
    │   └── 04_restoration_starless_ghs_range.fits
    └── 04_recomposition/
        ├── 04_restoration_render_range.fits
        └── 04_restoration_render_range.jpg
```

Cet arbre omet les copies FITS et audits propres à chaque moteur de restauration.
Un moteur absent ou désactivé ne produit pas tous les fichiers. Les rendus
AutoGHS portent le nom de leur image amont ; ici `04_restoration` puisque la
restauration a retenu un candidat. Le mode `--no-restoration-compare-chains`
produit à la place les étapes séparées `04_deconvolution` et `05_denoise`.

Les dossiers des moteurs conservent plans d’appels `.commands.json`, journaux `.log`, catalogues
stellaires et images candidates. Ils sont déterministes et recréés à chaque
exécution ; pour la déconvolution Siril, ils contiennent aussi l’original de l’étape,
les PSF et leurs aperçus, ainsi que `matched_stars.csv` préfixé par le nom de
l’étape en cas de succès.

Par défaut, `04_restoration.json`, `04_restoration_summary.txt` et le dossier
`04_restoration_work/` remplacent les rapports des étapes 04/05. Ce dossier
contient directement `common_masks.fits`, les rapports numérotés des opérations et les
aperçus PNG des zones de qualité (`common_masks.png`, étoiles rouges, signal
diffus orange, zones incertaines bleues et tuiles de ciel retenues vertes), puis les
contrôles finaux. `04_restoration.fits` est publié si une chaîne bat l’identité ;
sinon, l’image amont est conservée. Les détails sont dans
[Chaînes complètes](quality.md#chaînes-complètes).

Le dossier des étapes contient aussi `quality_gradient_points.png` lorsque les
points du gradient sont enregistrés : cet aperçu montre les points sur le FITS
original, pour comparaison avec le diagnostic des exclusions de qualité.

Le rapport global est un objet JSON dont les clés sont les préfixes des étapes
exécutées : `gradient`, `photometry`, `aberration`, `deconvolution`, `denoise`, ou
`restoration` à la place des deux dernières en comparaison des chaînes. Chaque résultat
indique son `output_image` lorsqu’une image doit être transmise. Le FITS final est
celui référencé par la dernière étape active, recopié au niveau du rapport global
sous le nom `<image>_postprocess.fits`, ou avec le suffixe `_saturated` lorsque
la passe couleur est exécutée (le rendu GHS est alors exporté séparément).

Le log principal est recréé à chaque lancement. Avec `--log-level DEBUG`, les
exceptions levées y incluent leur traceback. Une erreur non prise en charge au
niveau d’une étape interrompt les suivantes et empêche l’écriture du rapport
global de cette exécution. En mode fiable, l’échec isolé d’un moteur est conservé
dans `evaluations` et n’arrête pas les autres moteurs. Le statut
`no_safe_improvement` de la déconvolution est un refus contrôlé : la séquence
continue avec l’image précédente et écrit le rapport global.
Les sorties déjà produites et les audits disponibles restent sur disque.
Un rapport global d’un lancement précédent peut donc encore exister :
vérifier le code de sortie et les journaux. Le programme retourne `0` en cas de
succès, `1` pour une erreur de traitement et `130` pour une interruption clavier ;
argparse retourne `2` pour une ligne de commande invalide.

<a id="ordre-des-produits-autoghs"></a>

### 4.2. Ordre des produits AutoGHS

AutoGHS conserve le numéro `06`, y compris lorsque `04_restoration` regroupe les
étapes 04/05. Les sous-dossiers de séparation, étoiles, GHS, recomposition et
diagnostics sont placés directement à côté du rapport, sans `autoghs_work/`.
Dans le plan lightProcess, ils se trouvent directement dans `06_autoghs/`.
La photométrie utilise `02_photometry_work/`. Seuls les produits propres à chaque
traitement sont nettoyés à la relance ; voir [AutoGHS](auto-ghs.md).

La [recherche GHS par quartiles](ghs-quartiles.md) complète le rendu automatique
par des passes successives, avec budget cumulé du point noir.
Le [mode par défaut par morceaux](ghs-histogram-shape.md) utilise une spline
de mesure et conserve l'ordre des variations de pente. La même page décrit
les séries de graphiques des essais majeurs, uniquement logarithmiques.
Les encarts indiquent le déplacement du pic depuis la référence de forme,
son plafond connu et si la mesure est estimée sur échantillon.
La recherche conserve plusieurs branches de familles et positions du pic
différentes, avec affinage des intervalles ; elle utilise uniquement l'image
courante. Les alternatives admissibles apparaissent aussi dans la galerie.
Les encarts identifient le groupe et le numéro de chaque essai ; les dernières
figures indiquent le numéro de l'essai effectivement retenu dans la série.
Les graphiques AutoGHS et stellaires ainsi que la galerie d'essais utilisent
un fond noir et des textes clairs pour leur consultation dans l'obscurité.
Le [recalage du BP après chaque courbe](ghs-blackpoint.md) place les mesures
et les tests de conformité après la correction du pied sombre.

La [sélection des régions diffuses](diffuse-regions.md) limite leur nombre
en conservant une représentation spatiale et par tailles sur la référence.

Dans l’arborescence numérotée de lightProcess, les scripts et journaux
photométriques sont directement sous `03_photometrie/02_photometrie/`,
sans sous-dossier `001`. Le rapport reste `03_photometrie/photometry.json`.

Les résultats sont également consultables dans les
[index HTML hiérarchiques](../lightProcess/html-reports.md), avec aperçus
JPEG/PNG, rapports et liens FITS. Le parent du rapport global porte l’accueil
en mode autonome ; le plan numéroté conserve l’accueil à la racine de l’objet.

Les traitements Siril utilisent la [factory de sessions sirilpy](../lightProcess/reference/SIRIL_API.md),
avec démarrage automatique sans IHM, plans d’appels JSON et journaux de session.


Le moteur ONNX [Aberration Remover](aberration.md) utilise par défaut le modèle
livré dans `data/`, dans sa [propre étape](aberration-stage.md) avant la
restauration. `--aberration-model` permet de changer le chemin (une chaîne vide
désactive l'étape). Ces pages décrivent ses options, son algorithme, ses
décisions et ses limites de validation.

Les [aperçus JPEG AutoStretch de restauration](restoration-previews.md) sont
activés par défaut pour l'entrée, les résultats des moteurs et la sortie finale.
Ils partagent la courbe de l'entrée pour faciliter les comparaisons, sans
modifier les FITS. `--no-restoration-previews` désactive ces exports.

[Rapports synthétiques et audits détaillés de restauration](restoration-reports.md) :
organisation du JSON global, accès aux mesures complètes et compatibilité.

Par défaut, la [recherche réduite](restoration.md#restoration-early-stop) de la
restauration évalue d'abord GraXpert seul : s'il atteint le score
`--restoration-early-stop-score` (0,32), seules ses suites de netteté Siril et
Richardson-Lucy sont essayées. Sinon, les autres débruitages seuls sont évalués
et seules les suites du meilleur sont essayées, ou les nettetés seules si aucun
n'est accepté avec un score strictement positif.
`--no-restoration-early-stop` évalue toujours toutes les chaînes.

[Déconvolution Siril et Richardson-Lucy amorti](deconvolution.md) : PSF des
étoiles, recherche du pas et des itérations, correction du halo sombre,
contrôles d'acceptation et options `--deconvolution-…`.

[Apparence des étoiles](stellar-appearance.md) : objectif non bloquant de 30 %
de candidats visibles, taille apparente, gradient et jupe mesurés sans traitement local.

[Champ stellaire](star-field.md) : amas sans nébulosité rendu
sans séparation, par un point noir commun et une seule courbe asinh globale ;
critères de détection, gardes, sorties de `03_star_field/` et limites.

[Structures faibles et sobriété du ciel starless](ghs-weak-structures.md) :
mesures d'objets détectés, contraste au ciel régional et préférence de courbe
globale lorsque le fond peut rester plus sombre sans effacer les détails.
