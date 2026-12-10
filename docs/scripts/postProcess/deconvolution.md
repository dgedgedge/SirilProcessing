# Déconvolution : Siril et Richardson-Lucy amorti

[Documentation](../../README.md) › [postProcess](README.md) › Déconvolution

Étape du processus : [05 — restauration](../../process/05_restoration.md).
Orchestration et chaînes : [Restauration](restoration.md) · Mesures :
[Qualité astrophotographique](quality.md) · Options : [tableau](#deconvolution-options).

## 1. Rôle et moteurs

La déconvolution réduit l'étalement des étoiles et des détails. La PSF est le
noyau qui représente cet étalement. `DeconvolutionProcessor` compare les
moteurs de netteté sur la même entrée et ne garde qu'un candidat accepté :

| Moteur | Module | Calcul |
|---|---|---|
| Siril | `lib/deconvolution.py`, `SirilDeconvolutionProcessor` | Commande `rl` de Siril : Richardson-Lucy par descente de gradient, régularisation TV |
| Richardson-Lucy amorti | `lib/richardson_lucy.py`, `RichardsonLucyDeconvolutionProcessor` | Richardson-Lucy multiplicatif du projet, amortissement de Lucy (1994), PyTorch CUDA/MPS ou NumPy/SciPy CPU |
| Cosmic Clarity | `lib/cosmic_clarity/processors.py` | Modèle neuronal de netteté ; voir [Cosmic Clarity](cosmic-clarity.md) |

Richardson-Lucy est actif par défaut, sauf en mode `--quality-mode legacy` ;
`--no-deconvolution-rl` le retire. Les deux moteurs Richardson-Lucy partagent
la détection Siril, la construction de la PSF des étoiles, les zones de
recherche, la [correction du halo sombre](#deconvolution-dering) et les
[contrôles d'acceptation](#contrôles-dacceptation). Aucun essai ne modifie
l'image source : chaque calcul part d'une copie (`original.fits`) dans le
dossier de l'opération.

<a id="deconvolution-psf"></a>

## 2. PSF

### 2.1. Taille

`--deconvolution-psf-size auto` (défaut) fixe le côté impair de la PSF à
`2 × ceil(2 × FWHM) + 1` pixels, FWHM médiane des étoiles mesurées, borné à
[7 ; 255]. La taille suit donc l'échantillonnage de chaque instrument. Une
valeur entière impaire entre 3 et 255 l'impose au moteur Siril. Le `rl` de
Siril dépend de la taille du fichier PSF à contenu égal : une PSF de 35 px
élargissait les étoiles de M33, d'où la limite à 2 FWHM. Le moteur
Richardson-Lucy amorti ignore cette option et couvre 5 FWHM (ailes comprises).

### 2.2. PSF aveugle et PSF des étoiles

L'[essai simple](#deconvolution-simple-trial) utilise par défaut la PSF aveugle
de Siril (`makepsf blind -l0`, taille ci-dessus, `--deconvolution-psf-method
blind`). Avec `stars`, il utilise la PSF des étoiles de l'image entière.

La PSF des étoiles (`empirical_psf`) est construite à partir d'étoiles
choisies, en multiples de leur FWHM médiane :

- vignettes privées du fond (médiane de l'anneau 6–8 FWHM), recentrées au
  sous-pixel, normalisées par leur flux dans 2 FWHM, puis médiane de la pile ;
- cœur empirique jusqu'à 1 FWHM, qui garde forme, ellipticité et orientation ;
- ailes de Moffat elliptiques ajustées jusqu'à 4 FWHM (β borné à [1,01 ; 20]),
  raccord cosinus entre 1 et 2 FWHM ;
- apodisation cosinus sur les 40 % extérieurs du demi-côté, valeurs ≥ 0,
  somme 1.

Il faut au moins trois vignettes exploitables. Une PSF dont la FWHM
équivalente dépasse 1,5 fois la FWHM médiane des étoiles choisies est
refusée. Chaque PSF a un aperçu PNG et une planche des étoiles retenues.

### 2.3. Choix des étoiles

La détection Moffat de Siril ne filtre que la rondeur
(`--deconvolution-psf-roundness`, 0,8). La fenêtre d'amplitude est ensuite
relative au catalogue (`psf_amplitude_window`) :

- amplitude minimale : quantile `--deconvolution-psf-amplitude-quantile`
  (0,75) des amplitudes du canal mesuré comprises dans ]0 ; 0,7] ;
- amplitude maximale : 0,7 de la pleine échelle, pour écarter les cœurs
  proches de la saturation.

Une fenêtre fixe excluait toutes les étoiles d'un champ peu lumineux (M51 :
amplitude médiane 0,0004). Parmi les étoiles de la fenêtre assez rondes et de
FWHM ≥ 1,5 px, seules les plus fines sont gardées (quantile
`--deconvolution-fine-quantile`, 0,35). Une étoile est isolée si aucun voisin
du catalogue n'est à moins de R·√2, avec R = max(8, ⌈4 × FWHM limite + 3⌉) px,
demi-largeur de la vignette : au-delà, le voisin est hors de la vignette. Un
voisin plus proche dont les ailes l'atteignent reste écarté par l'inspection
des pixels. L'audit `psf_selections[]` conserve `amplitude_window`,
`isolation_radius_px` et `psf_construction`.

<a id="deconvolution-zones"></a>

### 2.4. Zones de recherche

La recherche part du tiers central de chaque dimension. Si cette zone ne
fournit pas trois étoiles admissibles, elle est élargie à la moitié, aux deux
tiers, puis au champ entier (`adaptive_crop_attempts`). La première zone qui
fournit la PSF sert à toute la recherche.

Une **zone brillante** de même taille la complète : parmi les 20 étoiles non
saturées les plus brillantes de l'image entière, la fenêtre centrée sur l'une
d'elles qui maximise la somme de leurs amplitudes est retenue si cette somme
dépasse celle de la zone centrale. Une seule étoile très brillante compte donc
plus que plusieurs faibles. Elle est ignorée sous cinq étoiles cataloguées,
quand la zone centrale couvre déjà l'image ou en cas de détection impossible
(`bright_crop` dans l'audit). La zone centrale d'une galaxie peut ne contenir
aucune étoile brillante (M101 : accepté sur la zone, rebonds de 12,7 σ sur
l'image entière).

Chaque réglage essayé sur la zone centrale sans artefact est aussi essayé sur
la zone brillante ; un artefact sur l'une des deux arrête la montée.

<a id="deconvolution-simple-trial"></a>

## 3. Essai simple (Siril)

Le moteur Siril commence toujours par un essai sur l'image entière : PSF
aveugle (ou des étoiles), `--deconvolution-iterations` (10) itérations, pas
`--deconvolution-step` (0,0003) et première valeur de `--deconvolution-alpha`.
Il est conservé s'il est accepté. Avec `--deconvolution-adaptive` (défaut), la
recherche adaptative est lancée **même si l'essai simple est accepté** ; le
candidat retenu est alors celui des deux qui a le meilleur
[score de sélection](#deconvolution-selection-score), l'essai simple à égalité.

<a id="deconvolution-step-search"></a>

## 4. Recherche adaptative du pas Siril

### 4.1. Pas normalisé

Les pas sont normalisés : Siril reçoit `-gdstep = pas / maximum de l'image
traitée`. L'effet de `rl` ne dépend que de ce produit (M51 : un seul pixel au
maximum multipliait par 12 l'effet d'un pas fixe). Un pas trouvé sur une zone
se transpose ainsi à l'image entière et d'une cible à l'autre. L'audit de
chaque essai donne `step` (normalisé), `siril_gdstep` et `image_maximum`.

### 4.2. Montée par sauts calculés

Pour chaque valeur de `--deconvolution-alpha` (défaut `300 1000`), la montée
part du pas 0,0001 sur la zone centrale. Après un essai sans artefact, le pas
suivant vaut :

```text
pas suivant = min(pas × clip(2 × gain minimal / gain, 2, 16), pas maximal)
gain = min(1 − FWHM moyenne après/avant, 1 − médiane des rapports appariés)
```

Le gain FWHM croît à peu près comme le pas (M82 : 0,6 % à 8e-4, 2,6 % à
32e-4, 5,2 % à 64e-4) : le saut vise le double du gain minimal
`--deconvolution-min-gain` (2 %). Un gain nul ou négatif donne le facteur 16 ;
un gain inconnu (essai Siril en échec) le facteur prudent 2. Par exemple,
0,0001 avec un gain de 0,1 % mène à 0,0016 ; 0,0016 avec 1,3 % mène à
0,004923. Le pas ne dépasse pas `--deconvolution-max-step` (0,05).

Un refus pour gain insuffisant poursuit la montée. Le premier défaut
d'artefact, sur la zone centrale ou sur la zone brillante, l'arrête. Sont des
artefacts : rondeur dégradée, bruit amplifié, anneaux, halos sombres, anneaux
brillants, rebonds, anneaux aplatis, perte de flux stellaire, appariement
insuffisant ou absence d'étoile détectée sur le candidat.

### 4.3. Dichotomie géométrique

Entre le dernier pas sans artefact, accepté ou trop faible, et le premier pas
arrêté, la moyenne géométrique est essayée, jusqu'à un rapport de √2 entre les
bornes et au plus trois coupes. Sans cet affinage, M101 n'avait aucun pas
retenu (1e-4 : gain 1,7 % < 2 % ; 2e-4 : rebonds de 0,87 σ). Si le premier
pas présente déjà un artefact, ou si la montée atteint le pas maximal sans
artefact, il n'y a pas de dichotomie.

### 4.4. Candidats et essais sur l'image entière

Pour chaque alpha, le candidat est le plus fort pas accepté sur la zone.
Les candidats des différents alphas sont classés par
[score de sélection](#deconvolution-selection-score) décroissant, puis
réessayés sur l'image entière (`full_trial`, `full_trial_2`…) jusqu'au premier
accepté. M82 (06/12/2026) : classé par la seule FWHM, alpha 1000 (+0,2 point
de FWHM, bruit ×1,09) battait alpha 300 et la chaîne perdait 0,034 point de
score.

Le journal annonce le gain mesuré et le pas suivant. L'audit conserve
`adaptive_searches[]` (`alpha`, `trials`, `stopped_at_step`, `selected_step`,
`selected_median_ratio`, `selected_score`), `search_stopped_at_step`,
`selected_step` et `selected_alpha`. Les essais sont nommés
`central_a<alpha>_step_<pas × 10⁴>` et `bright_a<alpha>_step_<pas × 10⁴>`,
le point remplacé par `p` (par exemple `central_a300_step_1p00`).

<a id="moteur-richardson-lucy-amorti"></a>

## 5. Moteur Richardson-Lucy amorti

### 5.1. Itération

Une image monochrome est déconvoluée telle quelle. Une image RGB est
déconvoluée sur sa **luminance** `L`, moyenne des trois canaux, puis chaque
canal est multiplié par `L'/L`, où `L'` est la luminance déconvoluée : la teinte
de chaque pixel est conservée. Là où `L` ne dépasse pas 1e-6 (fond nul ou
négatif après extraction du gradient, bien sous le ciel d'une image étalonnée,
≈ 1e-3 sur M51), l'écart `L' − L` est ajouté à chaque canal au lieu du rapport.
Déconvoluer chaque canal séparément raidissait indépendamment les bords R, G
et B et rendait visible leur léger décalage d'origine (≈ 0,6 px) : liseré bleu
d'un côté de l'étoile, orangé de l'autre, mesuré par le critère
[`chromatic_fringes`](#contrôles-dacceptation).

Le calcul se fait en float32, sur le plan étendu par réflexion du demi-côté de
la PSF :

```text
u ← u · ((d / (u ⊛ P)) ⊛ P†)
```

Le rapport `d / (u ⊛ P)` est ramené vers 1 par le facteur
`U^(N−1) · (N − (N−1) · U)`, avec `U = min(1, ((d − u ⊛ P) / (T · σ))²)` et
`N = 10`. Là où le modèle reproduit déjà les données à moins de `T·σ` (fond,
nébulosité), la correction s'éteint. `T` vaut `--deconvolution-rl-damping`
(1 ; 0 rend Richardson-Lucy classique). σ est la MAD normalisée du plan
déconvolué (luminance ou plan mono) sur la **zone de recherche** ; ce seuil absolu est réutilisé tel quel sur
la zone brillante et sur l'image entière. Un σ recalculé sur l'image entière
dépendrait du cadrage (M33 : 5,6e-4 sur la zone centrale, 4e-5 sur le champ,
soit un amortissement 13 fois plus faible). σ mesure la dispersion du plan,
pas le bruit des pixels : sur une image déjà débruitée il en vaut un multiple
(28 fois sur M33 après GraXpert) et l'amortissement laisse surtout les étoiles
corrigées ; sur une image non débruitée, c'est le contrôle du bruit qui arrête
la recherche.

La PSF des étoiles couvre 5 FWHM, sans la dépendance à la taille du fichier
du `rl` de Siril. Les fichiers FITS entiers sont ramenés à [0 ; 1] ; l'en-tête
et `ROWORDER` sont conservés.

### 5.2. Recherche des itérations

Avec la même PSF et les mêmes zones que Siril, les instantanés
`--deconvolution-rl-iterations` (défaut `2 3 5 10 15 20 30 40`, entiers de 1 à
1000) sont calculés en une passe puis évalués dans l'ordre. Le premier défaut
d'artefact, sur la zone centrale ou brillante, arrête la recherche. Les
nombres d'itérations acceptés sont ensuite essayés sur l'image entière, du plus
grand au plus petit, trois au plus. Un artefact sur l'image entière fait
replier vers moins d'itérations ; un candidat sur lequel findstar ne retrouve
plus aucune étoile compte comme un artefact, comme pour Siril. Un refus sans
artefact (gain insuffisant) arrête le repli, moins d'itérations ne gagnant pas
davantage. Les valeurs 2 et
3 servent à ce repli : M51 et M82 étaient refusés dès 5 itérations (bruit
×1,22) et M101 accepté à 5 sur la zone puis refusé sur l'image entière.

Ce moteur n'a pas d'essai simple et n'utilise ni l'alpha, ni le pas, ni
`--deconvolution-adaptive`. L'audit conserve `damping_sigma`, `channel_sigma`
(liste d'une seule valeur, celle du plan déconvolué), `deconvolved_plane`
(`luminance` ou `mono`), `compute_backend`, `adaptive_searches[0]` (`accepted_iterations`,
`stopped_at_iterations`, `selected_iterations`), `selected_iterations` et
`timings.rl_seconds`. Les instantanés sont nommés `central_rl_it005`,
`bright_rl_it005`, `full_rl_it005`…

### 5.3. Calcul

`--deconvolution-rl-backend` (`auto`, `cpu`, `cuda`, `mps`) surcharge
`--compute-backend` pour ce moteur. Le moteur et la mémoire (96 octets par
pixel de la plus grande FFT prévue) sont contrôlés avant tout calcul ; il n'y
a pas de reprise sur CPU après une panne GPU. Voir la
[politique CPU/GPU](compute-backend.md).

<a id="deconvolution-dering"></a>

## 6. Correction du halo sombre

Richardson-Lucy, avec une PSF de la largeur réelle des étoiles, creuse vers
2 FWHM un anneau plus sombre que le ciel, qui assombrit aussi la nébulosité
voisine. Avec `--deconvolution-dering` (défaut), chaque candidat Siril ou
Richardson-Lucy est corrigé **avant ses mesures**, pour chaque étoile du
catalogue de l'entrée, saturées comprises :

- dans le disque de 4 FWHM, un pixel est relevé à
  `min(entrée, fond local + texture)` s'il lui est inférieur ;
- fond local : médiane de l'anneau 6–8 FWHM de l'entrée, par canal ;
- texture : écart du pixel d'entrée à son filtre médian d'environ une FWHM
  (3 px au moins), bornée sans palier à 3 fois son bruit dans l'anneau de ciel
  (tangente hyperbolique), puis de médiane nulle par anneau de 0,5 px.

Le relèvement garde ainsi le grain d'origine. Relever à une constante laissait
un anneau lisse très visible (M45, 06/12/2026 : 66 % des pixels entre 1,3 et
3 FWHM à une seule valeur). Un pixel modifié reste au plus égal à l'original :
le resserrement des ailes et le gain du cœur sont conservés.

Autour des étoiles saturées (marquées par Siril, ou pic dans une FWHM d'au
moins 95 % du maximum d'un canal), l'original est rétabli dans le même disque,
avec un raccord cosinus depuis 3 FWHM : leur sommet plat n'est pas une PSF.
L'audit `dering` donne `star_count`, `saturated_count`, `lifted_pixels` et
`lifted_fraction`. `--no-deconvolution-dering` désactive la correction pour
comparer. Cosmic Clarity n'y est pas soumis.

<a id="contrôles-dacceptation"></a>
<a id="deconvolution-acceptance"></a>

## 7. Contrôles d'acceptation

Les mêmes étoiles sont appariées avant et après : au moins
`--deconvolution-min-stars` (10) paires, et soit
`--deconvolution-min-match-fraction` (70 %) des étoiles, soit au moins 1 000
paires, rayon `--deconvolution-match-radius` (1 px), sur le canal
`--deconvolution-layer`. Puis `assess_quality` applique les critères suivants.
Les seuils des diagnostics d'étoiles brillantes sont fixes dans le code.

| Motif de rejet | Condition | Artefact |
|---|---|---|
| `insufficient_sharpening` | Gain FWHM moyen ou médian apparié < `--deconvolution-min-gain` (2 %) | non |
| `roundness_degraded` | Rondeur moyenne en baisse de plus de 0,01 | oui |
| `noise_amplification` | Bruit après/avant > `--deconvolution-max-noise` (1,15) | oui |
| `stellar_rings`, `rings_unknown` | Nouveaux anneaux sur plus de `--deconvolution-max-rings` (10 %) des étoiles ; non mesurables | oui ; non |
| `dark_halos` | Plus de 10 % des étoiles jugées avec un halo sombre ajouté de plus de 1 σ du ciel | oui |
| `bright_rings` | Anneau brillant ajouté (> 1 σ) sur plus de 10 % du quart le plus brillant, ou médiane des cinq plus brillantes > 0,5 σ | oui |
| `ring_rebounds` | Remontée du profil après un creux, mêmes seuils que l'anneau brillant | oui |
| `flat_rings` | Plus de 10 % du quart brillant gardent moins de la moitié du grain de l'anneau 1,3–3 FWHM | oui |
| `chromatic_fringes` | Écart de teinte ajouté au bord des étoiles (médiane du quart brillant) > 0,03, RGB seulement | oui |
| `stellar_flux_loss` | Perte de flux stellaire significative, voir ci-dessous | oui |

Les diagnostics d'étoiles brillantes (`StellarHaloProcessor`) sont mesurés en
σ du ciel local (MAD de l'anneau 6–8 FWHM), sur les étoiles dont le pic
dépasse 10 σ ; leurs définitions figurent dans
[Processeurs des contrôles](quality-processors.md#stellar-halo-processor). Les
franges colorées (`ChromaticFringeProcessor`) sont décrites dans
[la même page](quality-processors.md#chromatic-fringe-processor) ; le critère
`chromatic_fringes` (raison `CHROMATIC_FRINGE_LIMIT` quand il est jugé) reste
UNKNOWN sur une image monochrome, avec la raison `NO_JUDGEABLE_STAR`. Un diagnostic sans étoile jugeable reste UNKNOWN
(`NO_JUDGEABLE_STAR`), sans rejet. Sur M33
(05/12/2026), la remontée médiane des cinq plus brillantes valait
0,05–0,34 σ sur les versions propres et 0,6–2,4 σ là où l'anneau se voyait.
Le seuil de frange de 0,03 sépare la déconvolution Siril (≤ 0,006 sur M30,
M51, M82 et M101, zone centrale, 08/12/2026) de Richardson-Lucy canal par canal
(0,047–0,071 dès 2 itérations, franges visibles sur M51 et M82). Avec la
déconvolution sur la luminance, 2 itérations donnent 0,008 sur M51 et 0,011 sur
M82 (relèvement du halo sombre compris).

<a id="stellar-flux-loss"></a>

**Perte de flux stellaire.** `StellarFluxProcessor` mesure par canal la
variation relative médiane du flux d'ouverture (rayon au moins 3 FWHM, fond
local soustrait) et son intervalle bootstrap sur des blocs de 128 px. Un canal
perd du flux quand la borne haute de son intervalle est sous
l'opposé de `--quality-max-flux-loss` (−5 % par défaut) : la perte est alors
significative, pas seulement probable. Le critère `stellar_flux_loss` vaut
FAIL si un canal perd du flux, PASS si chaque canal a un intervalle sans
perte, UNKNOWN sinon ; `value` est la variation médiane la plus basse.

En mode fiable, ce critère **bloque toujours une netteté** (en mode `legacy`,
le flux n'est pas mesuré et le critère reste UNKNOWN, sans rejet) : moteurs Siril, Richardson-Lucy et
Cosmic Clarity en contrôle local, et contrôle final de toute chaîne
comprenant une netteté. Un affinement obtenu en retirant la lumière des
étoiles n'est pas une restauration. Un **gain** de flux reste diagnostique ;
`--quality-enforce-diffuse` rend en plus bloquant le critère bilatéral
`stellar_flux` (motif `stellar_flux_change`). Le journal annonce « variation
du flux stellaire (canal le plus bas) », la perte maximale et le verdict.

Les contrôles de bruit, de signal diffus et d'anneaux sont décrits dans
[Qualité astrophotographique](quality.md).

<a id="deconvolution-selection-score"></a>

## 8. Score de sélection des essais

Les candidats de netteté sont classés par la fonction
`selection_score_details` (`lib/deconvolution_quality.py`), commune avec le
[classement des chaînes](quality.md#comparatif-des-chaînes-acceptées) :

```text
score = 2 × (1 − ratio FWHM moyen) + 2 × (1 − ratio FWHM médian)
        + max(0, gain utile du bruit) − 0,2 × fraction d'anneaux
        − 0,2 × max(0, ratio du bruit − 1)
```

Le score dépend de l'image de comparaison. Pour un essai de netteté, c'est son
entrée (zone ou image entière), dont le bruit n'est en général pas réduit : le
gain utile est nul et seule la pénalité de bruit au-delà de 1 joue. Il départage
les alphas d'une recherche et l'essai simple de la recherche adaptative. Ce
score local n'est pas celui de la chaîne, mesuré contre la référence commune.

<a id="deconvolution-options"></a>

## 9. Options

Défauts locaux ; la configuration mémorisée peut les remplacer (CLI > JSON >
défauts).

| Option | Défaut | Rôle |
|---|---|---|
| `--deconvolution-psf-method` | `blind` | PSF de l'essai simple : `blind` (aveugle l0) ou `stars` |
| `--deconvolution-psf-size` | `auto` | `auto` : 2 FWHM médianes de demi-côté ; sinon entier impair de 3 à 255 (Siril seulement) |
| `--deconvolution-iterations` | `10` | Itérations de Siril, de 1 à 1000 |
| `--deconvolution-alpha` | `300 1000` | Régularisations TV essayées (plus faible = plus régularisé), valeurs > 0 ; la première sert à l'essai simple ; une valeur unique mémorisée reste acceptée |
| `--deconvolution-step` | `0.0003` | Pas normalisé de l'essai simple, dans ]0 ; 0,01] |
| `--deconvolution-adaptive` / `--no-deconvolution-adaptive` | activé | Recherche adaptative du pas Siril après l'essai simple |
| `--deconvolution-max-step` | `0.05` | Pas normalisé maximal de la recherche, dans [0,0001 ; 0,1] |
| `--deconvolution-fine-quantile` | `0.35` | Fraction des étoiles les plus fines admissibles à la PSF, dans ]0 ; 1] |
| `--deconvolution-psf-roundness` | `0.8` | Rondeur minimale des étoiles de PSF, dans ]0 ; 0,95] |
| `--deconvolution-psf-amplitude-quantile` | `0.75` | Quantile des amplitudes fixant l'amplitude minimale des étoiles PSF, dans [0 ; 1[ |
| `--deconvolution-dering` / `--no-deconvolution-dering` | activé | [Correction du halo sombre](#deconvolution-dering) des candidats Siril et Richardson-Lucy |
| `--deconvolution-layer` | vert `1` en RGB, `0` en mono | Canal des mesures stellaires |
| `--deconvolution-match-radius` | `1.0` | Rayon d'appariement, en pixels |
| `--deconvolution-min-stars` | `10` | Nombre minimal de paires (au moins 3) |
| `--deconvolution-min-match-fraction` | `0.7` | Fraction minimale retrouvée |
| `--deconvolution-min-gain` | `0.02` | Gain relatif minimal de finesse |
| `--deconvolution-max-noise` | `1.15` | Rapport maximal de bruit après/avant |
| `--deconvolution-max-rings` | `0.1` | Fraction maximale d'étoiles à nouvel anneau |
| `--deconvolution-rl` / `--no-deconvolution-rl` | activé | Évaluer aussi le moteur Richardson-Lucy amorti |
| `--deconvolution-rl-iterations` | `2 3 5 10 15 20 30 40` | Instantanés évalués, entiers de 1 à 1000 |
| `--deconvolution-rl-damping` | `1.0` | Seuil d'amortissement T en σ du plan déconvolué (luminance ou mono), ≥ 0 |
| `--deconvolution-rl-backend` | non définie | Surcharge `auto`, `cpu`, `cuda` ou `mps` de `--compute-backend` |
| `--deconvolution-output` | dossier du rapport | FITS accepté ; non mémorisé |

## 10. Limites

- Les valeurs de calibration (pas 0,0001, facteurs 2–16, quantile 0,75,
  seuils de 1 σ et 0,5 σ, amortissement 1 σ, rapport de bruit 1,15) viennent
  de lots de neuf cibles au plus (04 au 06/12/2026). Elles ne sont pas
  validées au-delà.
- Sur l'image entière, Siril n'essaie que les candidats des alphas ; aucun pas
  plus faible n'y est retenté. Quand la zone couvre déjà l'image entière,
  `full_trial` refait l'essai déjà mesuré.
- Le rapport Siril indique `psf_method` de l'essai simple, même quand la
  recherche adaptative a utilisé la PSF des étoiles ; voir `psf_selections[]`.
- L'amortissement de Richardson-Lucy freine aussi la correction des étoiles
  faibles, proches du seuil `T·σ` : le gain FWHM médian en est limité.
- Les contrôles mesurent des étoiles, du bruit et des anneaux ; ils ne
  remplacent pas l'inspection visuelle des étoiles brillantes et des
  nébulosités.

## 11. Vérification

```bash
PIP_NO_INDEX=1 .venv/bin/python -m pytest -q \
  tests/test_deconvolution.py tests/test_deconvolution_quality.py \
  tests/test_richardson_lucy.py
```

Ces tests utilisent des images synthétiques et un Siril simulé pour
l'orchestration ; ils ne constituent pas une validation sur des images réelles.
