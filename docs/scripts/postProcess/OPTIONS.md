# Options de postProcess

[Documentation des scripts](../README.md) › [postProcess](README.md)

<a id="configuration-et-m-morisation"></a>
<a id="configuration-et-mémorisation"></a>

## 1. Configuration et mémorisation

Au démarrage, `Config` interroge les classes de traitement, charge leurs options
et résout les valeurs selon la priorité **ligne de commande → fichier JSON →
défauts locaux des classes**. Les défauts décrits dans les références des
traitements peuvent donc être remplacés par une configuration sauvegardée.

| Option commune | Rôle |
|---|---|
| `--config FICHIER` | Fichier partagé ; défaut `~/.siril_darklib_config.json` |
| `-S`, `--save-config` | Mémoriser les paramètres rémanents |
| `-m`, `--siril-mode` | `flatpak` par défaut, ou `native`, `appimage` |
| `-s`, `--siril-path` | `siril` par défaut ; chemin de l’exécutable en mode native/appimage |
| `--completion-sound`, `--no-completion-sound` | Carillon après succès, actif par défaut ; [compatibilité](completion-sound.md) |
| `-l`, `--log-level` | `INFO` par défaut ; aussi `DEBUG`, `WARNING`, `ERROR`, `CRITICAL` |

`-S` mémorise les paramètres Siril, les activations/désactivations et les réglages
rémanents des traitements, y compris ceux désactivés. Les clés déjà
présentes concernant d’autres traitements sont conservées. Sans `-S`, aucune
écriture du fichier de configuration n’est effectuée.

Restent propres à l’exécution : les chemins d’entrée et de rapport, le niveau
de journalisation, `--gradient-output`, `--photometry-object`,
`--photometry-coordinates`, `--photometry-force`, `--photometry-output` et
`--deconvolution-output`, `--autoghs-only`, `--color-only` et `--restoration-only`. Ces paramètres ne sont pas mémorisés par `-S`.
Les anciens noms `--photometry-siril-path` et `--photometry-siril-mode` sont des
alias des réglages Siril communs.

```bash
# Mémoriser les réglages, puis traiter l’image.
bin/postProcess.sh image_RGB.fit rapports/resultat.json \
  --config config/postprocess.json -m native -s siril-cli \
  --photometry-object M20 --denoise-modulation 0.4 -S

# Réutiliser ces réglages sur une autre image ; le nom d’objet est fourni à nouveau.
bin/postProcess.sh autre_image_RGB.fit rapports/autre.json \
  --config config/postprocess.json --photometry-object M31
```

La sauvegarde intervient avant les traitements, après vérification de la présence
de l’image d’entrée. Les réglages peuvent donc être mémorisés même si une étape
échoue ensuite. Un échec de sauvegarde arrête le programme.
Les réglages de qualité et des chaînes sont également rémanents. Pour GraXpert,
`enable_graxpert: null` conserve l’activation automatique ; `false` reste une
désactivation explicite, même avec des poids présents.

<a id="choix-du-calcul-cpu-gpu"></a>
<a id="choix-du-calcul-cpugpu"></a>

## 2. Choix du calcul CPU/GPU

`--compute-backend auto|cpu` s'applique aux moteurs de postProcess et se
sauvegarde avec `-S`. Le défaut `auto` choisit l'accélérateur disponible pour
chaque moteur, CPU sinon avec un WARNING indiquant la cause, avant calcul.
L'ancien choix global `cuda` est converti en `auto` avec avertissement.
Les options propres aux moteurs restent
des surcharges explicites, y compris dans les anciens JSON. Voir la
[politique commune, ses priorités et ses limites](compute-backend.md).
Sur Apple Silicon, `auto` sélectionne MPS pour Cosmic Clarity et CoreML pour
GraXpert lorsqu'ils sont utilisables. `--cosmic-device mps` force ce seul moteur ;
La couleur finale, les diagnostics bruit/diffus et AutoGHS utilisent aussi
PyTorch MPS. Voir [le guide Mac](../install_macos/README.md).

<a id="options-des-traitements"></a>

## 3. Options des traitements

Les tableaux des sections suivantes décrivent les options de chaque étape. Les références spécialisées complètent celles de [GraXpert](graxpert.md#paramètres), [AutoGHS](auto-ghs.md#paramètres) et de la [politique CPU/GPU](compute-backend.md).

AutoGHS recherche par défaut un renforcement final protégé
(`--ghs-final-mode auto`), avec D borné par `--ghs-final-strength 1.25`,
avant recomposition. La recherche de droite logarithmique vise également
10 pixels par classe du graphique à l'intensité 0,8
(`--ghs-regression-log-level 1` ; off désactive ce seuil), sous les gardes
cumulatives. `--ghs-quartile-validations` fixe le budget de candidats
diversifiés validés sur toute l’image par passe (12 par défaut, de 1 à 64).
En mode `piecewise`, `--ghs-shape-branches` conserve jusqu'à trois chemins
de familles et positions du pic différentes (de 1 à 8). Le budget de
validations reste partagé par profondeur, et les forces sont affinées entre
positions de pic trop espacées. Aucun ancien candidat n'est réutilisé.
`--ghs-quartile-block-pixels` limite les temporaires GHS float64 à des blocs
de 262144 pixels par défaut (de 1 à 4194304), sur CPU comme sur CUDA.
En rectitude, la protection du contraste brillant s'adapte entre 45 % et
la conservation normale selon la fraction du fond actif au-dessus de 0,8.
`--ghs-sparse-tail-fraction 0` désactive cette adaptation ; son défaut est
0,001 (0,1 % du signal actif). Le plancher est réglable avec
`--ghs-sparse-highlight-retention` (0,45 par défaut). Le cœur garde sa
protection normale.
Voir [le critère de régression](ghs-quartiles.md#seuil-de-la-droite-à-08).
`--ghs-histogram-model piecewise` sélectionne le profil par morceaux par défaut ;
`line` conserve le mode historique sur demande explicite. Les réglages
`--ghs-shape-smoothing` (0,0001), `--ghs-shape-shoulder-advance` (0,15),
`--ghs-shape-ratio-tolerance` (0,5), `--ghs-shape-terminal-weight` (0,2) et
`--ghs-shape-peak-shift` (défaut 0,25, plage de 0 à 1) sont décrits dans
[la conservation de forme](ghs-histogram-shape.md). `--ghs-linearity-tolerance`
s'applique alors à chaque morceau. Le poids global `--ghs-log-rms-weight`
concerne seulement le mode `line`.
Le classement `piecewise` plafonne le bonus contraste/bruit à 100 %, pénalise
progressivement les déformations, les bosses intermédiaires et la compression
brillante, puis départage par le déplacement du pic. `--ghs-quality-cnr-floor`
(0,9 ; ]0,1]) règle le début de pénalité de perte contraste/bruit ;
`--ghs-quality-tail-bonus` (0,1 ; [0,1]) borne le bonus de la queue à 0,875. Le niveau à 0,8 dispose d’un poids dédié `--ghs-quality-reference-weight`
(défaut 1, de 0 à 10) ; sa progression est mesurée sur la hauteur log10 du
canal le plus lumineux, max(R,V,B). Il guide fortement le classement sans
contourner les gardes. `--ghs-quality-object-target` (0,1 ; [0,1]) fixe la
séparation visée entre le corps de l'objet détecté et le ciel ; 0 revient à la
visibilité diffuse P75–P95. `--ghs-quality-object-minimum` (0,75 ; [0,1])
exige, en mode `piecewise` seulement, une
[visibilité minimale de l'objet](ghs-histogram-shape.md#visibilite-minimale) :
sous ce seuil, la recherche continue sur ce seul objectif ; 0 désactive.
Cette progression se mesure par rapport à `--ghs-quality-object-target` : au
défaut, 0,75 demande une séparation d'au moins 0,075 ; une cible de 0 rend
l'exigence inactive. Voir [le score de rendu](ghs-histogram-shape.md#score-de-rendu). Les seuils de forme
et de contraste brillant sont mesurés séparément. Épaulement, signe des
pentes, écrêtage, cœur, couleurs et bruit restent des gardes obligatoires.
Les inversions d’ordre et déséquilibres excessifs des ratios coûtent fortement
dans le classement final.
`--ghs-weak-sigma` (défaut `1.1`, de `1` à `3` inclus) règle le seuil
d'extension des [structures faibles connectées](ghs-weak-structures.md), en
unités de bruit. La clé de configuration est `ghs_weak_sigma`. Les cartes et
les évaluations utilisent le même seuil ; l'étirement reste global.
`--ghs-post-blackpoint rise` recale le BP après chaque courbe, avant conformité,
en mode `piecewise` ; `off` désactive ce recalage. Voir
[le pied de montée et son budget cumulatif](ghs-blackpoint.md).
Les graphiques sont uniquement logarithmiques et la série est exposée par
`histogram_gallery`, `histogram_series_manifest` et `histogram_series`.
`--ghs-save-trial-jpegs` ajoute les JPEG des essais de cette galerie, avec
les mêmes numéros que les histogrammes, séparément pour les étoiles et le fond.
Le défaut est désactivé ; `--no-ghs-save-trial-jpegs` permet de désactiver
une valeur mémorisée. Voir [les images de chaque essai](ghs-histogram-shape.md#151-images-jpeg-de-chaque-essai).
`--ghs-final-strength 0` désactive le renforcement et cette recherche.
Cette option est rémanente avec `-S` et commune à postProcess et à lightProcess.

## Annotation finale

| Option | Défaut | Rôle |
|---|---|---|
| `--final-annotation` / `--no-final-annotation` | activé | [Copie PNG avec encart de prise de vue](annotations.md), après le rendu final |

Les options `--annotation-objects` / `--no-annotation-objects` (actif),
`--annotation-magnitude` (14, entre 0 et 25) et `--annotation-max-objects`
(40, entre 0 et 200) règlent les noms astronomiques. Elles sont mémorisables
avec `-S` ; les détails figurent dans [Annotation finale](annotations.md).

## Relance AutoGHS et protection des hautes lumières

| Option | Défaut | Rôle |
|---|---|---|
| `--autoghs-only` | désactivé | Reprendre à StarNet/AutoGHS, puis saturation, exports et annotation ; saturation activée pour cet appel sauf `--disable-final-color` explicite ; non mémorisable |
| `--color-only` | désactivé | Reprendre seulement la couleur, la fusion et les exports sur les couches GHS existantes ; non mémorisable |
| `--restoration-only` | désactivé | Reprendre à la restauration : gradient, photométrie et Aberration Remover précédents réutilisés, puis restauration, AutoGHS, couleur, exports et annotation ; exclusif des deux options précédentes ; non mémorisable ; [conditions et limite](README.md#relance-restauration) |
| `--enable-final-color` / `--disable-final-color` | activé | Activer/désactiver la [couleur finale adaptative](final-color.md) après GHS ; mémorisable avec `-S` |
| `--final-color-backend` | non définie | Surcharge PyTorch `auto`, `cpu`, `cuda` ou `mps` ; sinon politique commune |
| `--final-color-strength` | `3.0` | Excès de gain chromatique maximal, dans `[0,3]` ; 0 redonne le rendu GHS sans renforcement ; mémorisable |
| `--ghs-final-mode` | `auto` | Recherche D/B/SP/HP protégée ; `fixed` pour comparer l'ancienne courbe |
| `--ghs-highlight-retention` | `0.9` | Conservation minimale des indicateurs de contraste brillant, dans `]0,1]` |
| `--ghs-log-rms-weight` | `2.0` | Poids du gain relatif de régularité de la queue log ; `[0,10]`, zéro désactive ce terme ; mémorisable avec `-S` |

Voir [le mode de relance](README.md#relance-autoghs-seul) et
[la méthode de protection](ghs-highlight-protection.md).

### Étirements GHS successifs

`--ghs-quartile-iterations` (32, entre 0 et 64),
`--ghs-quartile-max-strength` (10, dans ]0,10]),
`--ghs-linearity-tolerance` (0,05 dex, entre 0,005 et 0,5) et
`--ghs-blackpoint-loss` (0,001, entre 0 et 0,01) contrôlent la
[recherche de la droite logarithmique la plus longue](ghs-quartiles.md), après la passe finale protégée.
`--ghs-tail-height` (0,25, de 0 à 1) ajoute une cible de hauteur logarithmique
vers 0,875, par rapport au pic de `--ghs-tail-channel` (`red` par défaut,
`green` ou `blue` possibles). Zéro conserve le seul objectif de longueur.
Le mode fixe et `--ghs-final-strength 0` désactivent cette recherche.

### Régions de qualité diffuse

`--quality-max-diffuse-regions` limite à 256 régions par défaut, avec
répartition spatiale et classes de tailles ; 0 conserve toutes les régions.
Voir [la sélection et son audit](diffuse-regions.md).

`--quality-noise-backend auto|cpu|cuda|mps` surcharge la politique commune
pour le [bruit sur tuiles](noise-tiles.md), sans changer les autres diagnostics.

`--quality-diffuse-backend cuda` impose PyTorch CUDA aux filtrages multiscales diffus ;
`mps` impose PyTorch Metal sur Mac et `auto` choisit CUDA, MPS ou CPU ;
sans surcharge, ils suivent `--compute-backend auto` ou `cpu`. Les fenêtres
retenues, mesures de flux et seuils gardent les mêmes définitions.

`--quality-mask-backend auto|cpu|cuda|mps` (défaut non défini : héritage de
`--compute-backend`) surcharge le moteur de la
[préparation de la référence de qualité](quality-processors.md#preparation-reference) :
flous gaussiens des masques, cartes locales par tuiles et filtres médians des
contrôles d'artefacts. CUDA reproduit SciPy au bit près ; MPS calcule les
flous en float32, avec un écart de quelques pixels de masque accepté. La voie
MPS n'a jamais été exécutée sur un vrai Mac.


[Aberration Remover](aberration-stage.md) est une étape optique indépendante,
après la photométrie et avant la restauration. Il n'est plus comparé aux
moteurs de déconvolution. Son modèle et ses réglages restent configurables.

Les [aperçus JPEG AutoStretch de restauration](restoration-previews.md) sont
activés par défaut pour l'entrée, les résultats des moteurs et la sortie finale.
Ils partagent la courbe de l'entrée pour faciliter les comparaisons, sans
modifier les FITS. `--no-restoration-previews` désactive ces exports.

Le rendu des étoiles applique uniquement une transformation globale de
l'histogramme (`--star-contrast-mode pointwise`). L'ancienne valeur `profiles`
est un alias sans effet local. Aucun débruitage n'est appliqué dans cette
branche ; `--star-noise-sigma` vaut zéro et ses anciennes valeurs restent sans
effet. `--star-curve asinh` (défaut) retient la force asinh la plus haute qui
garde l'élargissement des étoiles visibles faibles et moyennes sous
`--star-asinh-max-widening` (1,3), celui du groupe le plus brillant sous
`--star-asinh-bright-max-widening` (2) et le fond de la couche sous 0,003 ; voir
[la courbe asinh simple](star-rendering.md#courbe-asinh-simple). Cette courbe
garde la luminosité sous `--star-ceiling` (0,85) ; RGBBlend ne ramène un canal
qu'à `--star-channel-ceiling` (1 par défaut, entre `--star-ceiling` et 1), ce
qui préserve la saturation des étoiles colorées ; voir [le seuil par
canal](star-rendering.md#seuil-par-canal). `--star-asinh-max-widening`,
`--star-asinh-bright-max-widening` et `--star-channel-ceiling` ne s'appliquent
qu'à cette courbe et sont ignorés avec `--star-curve quantile`.
`--star-curve quantile`
conserve la courbe précédente, où `--star-boost-fraction 0.25` calibre une
courbe d'intensité commune à tous les pixels. Voir [la contrainte du
rendu](star-rendering.md#étirement-propre-aux-étoiles) et [la courbe
globale](stellar-selection.md).

StarNet adapte par défaut sa MTF à l'étendue des sources brillantes :
`--starnet-max-star-diameter 96` règle la limite en pixels de l'entrée du
modèle. `--starnet-target-background auto` laisse choisir la cible par image ;
une valeur numérique dans ]0 ; 0,5[ l'impose. Pour conserver le comportement
historique, utiliser `--no-starnet-adaptive-stretch --starnet-target-background auto`.
Voir la [méthode et ses limites](star-rendering.md#pre-etirement-adapte-a-limage).

<a id="champ-stellaire"></a>

## Champ stellaire

`--star-field auto` (défaut) rend un amas sans nébulosité sans séparation, par
un point noir commun et une seule courbe asinh globale, si la détection le
retient ; `off` garde toujours le rendu en couches et `force` impose le champ
stellaire. La détection exige une queue du fond sans étoiles
≤ `--star-field-max-tail` (8) et, pour un globulaire, une concentration des
étoiles ≥ `--star-field-min-concentration` (2). Le rendu retient la force la
plus haute qui garde la médiane du ciel rendu ≤ `--star-field-sky-level`
(0,10), le contraste du cœur ≥ `--star-field-core-contrast` (0,5) fois celui de
l’entrée et sa fraction saturée ≤ `--star-field-core-saturation` (0,05), en plus
des gardes d’élargissement de la couche étoiles. Aucune couleur finale n’est
appliquée à ce rendu. Ces seuils ont été réglés sur un seul lot de cibles ; voir
[le champ stellaire](star-field.md), ses critères, ses sorties et ses limites.

## Objectif de visibilité des étoiles

Avec `--star-curve quantile`, `--star-visible-fraction 0.30` guide la
recherche d'une courbe globale révélant au moins 30 % des candidats de
l'entrée ; avec la courbe `asinh` par défaut, il ne sert qu'aux indicateurs. Les gardes de finesse et d'ailes,
y compris sur les étoiles brillantes, priment sur cet objectif. Une cible
inaccessible n'arrête pas le rendu. `--star-visible-fraction 0` désactive la
recherche supplémentaire, comme une intensité ou fraction de calage nulle.
Voir [sélection et limites de mesure](stellar-appearance.md).

<a id="recherche-prioritaire-de-restauration"></a>

## Restauration et déconvolution

| Option | Défaut | Rôle |
|---|---|---|
| `--restoration-early-stop` / `--no-restoration-early-stop` | activé | Recherche réduite : suites de GraXpert seul s'il atteint le seuil, sinon du meilleur débruitage seul, ou nettetés seules si aucun n'est accepté avec un score > 0 ; [politique](restoration.md#restoration-early-stop) |
| `--restoration-early-stop-score` | `0.32` | Score de sélection de GraXpert seul à atteindre pour le raccourci, nombre fini > 0 |

Les anciens seuils de gain FWHM et de gain de bruit de l'arrêt anticipé
n'existent plus ; leurs clés mémorisées (`restoration_early_stop_fwhm_gain`,
`restoration_early_stop_noise_gain`) sont ignorées. Aberration Remover a sa propre
[étape optique](aberration-stage.md), activée par `--enable-aberration` et
désactivable par `--disable-aberration` ; il ne participe pas à ce raccourci.

Les options `--deconvolution-…` (PSF, recherche du pas Siril, moteur
Richardson-Lucy amorti `--deconvolution-rl…`, correction du halo sombre) sont
regroupées dans [la référence de la déconvolution](deconvolution.md#deconvolution-options).
Trois options d'essai de Richardson-Lucy y figurent, sans changer les
défauts : `--deconvolution-rl-damping-scale` (`intensity` par défaut ;
`pixel`, `relative` ou `poisson`), `--deconvolution-rl-damping-relative`
(`0.1`, tolérance `k` de l'échelle `relative`) et
`--deconvolution-rl-relative-candidate` / `--no-deconvolution-rl-relative-candidate`
(désactivé ; cherche aussi chaque largeur de PSF avec l'échelle `relative`,
`T` 3 et `k` 0,3). Voir les [échelles d'amortissement](deconvolution.md#rl-damping-scales)
et le [candidat relatif](deconvolution.md#rl-relative-candidate).
Les options de qualité et des chaînes sont dans
[Qualité astrophotographique](quality.md#paramètres).
