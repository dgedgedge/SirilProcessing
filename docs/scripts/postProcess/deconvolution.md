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
| Richardson-Lucy amorti | `lib/richardson_lucy.py`, `RichardsonLucyDeconvolutionProcessor` | Richardson-Lucy multiplicatif du projet, à exposant γ et amortissement de White (1994), PyTorch CUDA/MPS ou NumPy/SciPy CPU |
| Cosmic Clarity | `lib/cosmic_clarity/processors.py` | Modèle neuronal de netteté ; voir [Cosmic Clarity](cosmic-clarity.md) |

Richardson-Lucy amorti est actif par défaut, sauf en mode
`--quality-mode legacy` ; `--no-deconvolution-rl` le retire. C'est le seul
moteur de netteté essayé par défaut : Siril et Cosmic Clarity ne le sont
qu'avec `--restoration-all-engines`, en mode `legacy` (tous les moteurs
activés), ou avec `--no-deconvolution-rl`, ce que le journal signale
([moteurs essayés](restoration.md#restoration-default-engines)). Les deux moteurs Richardson-Lucy partagent
la détection Siril, la construction de la PSF des étoiles, les zones de
recherche, la [correction du halo sombre](#deconvolution-dering) et les
[contrôles d'acceptation](#contrôles-dacceptation). Aucun essai ne modifie
l'image source : chaque calcul part d'une copie (`original.fits`) dans le
dossier de l'opération.

Les détections `findstar` d'une exécution, avant et après chaque essai,
passent par une seule session Siril, ouverte à la première et fermée en fin
d'exécution ([session persistante](../lightProcess/reference/SIRIL_API.md#session-persistante)) ;
chacune garde son plan `<nom>.commands.json` et son journal `<nom>.log`. La
déconvolution `rl` de Siril et la PSF aveugle gardent une session propre par
lot. Le catalogue Siril fournit les positions des étoiles ; leurs
FWHM, qui font le gain de finesse et le score, sont remesurées par
l'[ajustement du projet](reference-stars.md) (`--deconvolution-reference-measurements`,
actif par défaut).

<a id="deconvolution-psf"></a>

## 2. PSF

### 2.1. Taille

`--deconvolution-psf-size auto` (défaut) fixe le côté impair de la PSF à
`2 × ceil(2 × FWHM) + 1` pixels, FWHM médiane des étoiles mesurées, borné à
[7 ; 255]. La FWHM (largeur à mi-hauteur) est la largeur du profil lumineux
d'une étoile là où il vaut la moitié de son pic, en pixels ; elle sert d'unité
aux tailles de PSF, de fenêtres et d'anneaux de cette page. La taille de la
PSF suit donc l'échantillonnage de chaque instrument. Une
valeur entière impaire entre 3 et 255 l'impose au moteur Siril. Le `rl` de
Siril dépend de la taille du fichier PSF à contenu égal : une PSF trop large
élargit les étoiles, d'où la limite à 2 FWHM. Le moteur
Richardson-Lucy amorti ignore cette option : il essaie les demi-côtés de
`--deconvolution-rl-psf-widths` (2 et 5 FWHM, voir
[sa recherche](#rl-recherche)).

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

<a id="siril-psf-padding"></a>

**Fichier PSF d'au moins 15 px.** Une PSF des étoiles de côté inférieur à
15 px (`SIRIL_RL_MIN_PSF_SIZE`) est complétée de zéros, symétriquement, avant
d'être écrite (`pad_psf`) : contenu et normalisation sont inchangés. Avec
Siril 1.4.6, `rl -loadpsf` et une PSF de 13 px ajoutaient, d'un lancement à
l'autre et sans changement d'entrée, une copie de chaque étoile décalée de 5 à
9 px, au même décalage dans toute l'image ; la même PSF complétée à 15 px ne
l'a plus produite sur les images essayées. La cause dans Siril n'est pas
établie, et le contournement est partiel : la PSF aveugle de Siril
(`makepsf blind`), qui n'est pas complétée, a aussi produit une copie avec
19 px. Le [contrôle des copies décalées](#stellar-ghosts) rejette ces
résultats. L'audit `psf_construction.file_size_px` donne le côté écrit, et le
journal signale chaque complément. Le moteur Richardson-Lucy du projet lit le
même fichier ; les zéros ajoutés ne changent pas ses convolutions.

### 2.3. Choix des étoiles

La détection Moffat de Siril ne filtre que la rondeur
(`--deconvolution-psf-roundness`, 0,8). La fenêtre d'amplitude est ensuite
relative au catalogue (`psf_amplitude_window`) :

- amplitude minimale : quantile `--deconvolution-psf-amplitude-quantile`
  (0,75) des amplitudes du canal mesuré comprises dans ]0 ; 0,7] ;
- amplitude maximale : 0,7 de la pleine échelle, pour écarter les cœurs
  proches de la saturation.

Une fenêtre fixe peut exclure toutes les étoiles d'un champ peu lumineux.
Parmi les étoiles de la fenêtre assez rondes et de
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
aucune étoile brillante : un réglage accepté sur la zone peut alors être
refusé sur l'image entière.

Chaque réglage essayé sur la zone centrale sans artefact est aussi essayé sur
la zone brillante ; un artefact sur l'une des deux arrête la montée.

<a id="deconvolution-simple-trial"></a>

## 3. Essai simple (Siril)

Les sections 3 et 4 ne s'appliquent que lorsque Siril est essayé, avec
`--restoration-all-engines` ou sans Richardson-Lucy amorti
([§ 1](#1-rôle-et-moteurs)). Le moteur Siril commence toujours par un essai sur l'image entière : PSF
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
traitée`. L'effet de `rl` ne dépend que de ce produit : un seul pixel au maximum
suffit à multiplier l'effet d'un pas fixe. Un pas trouvé sur une zone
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

Le gain FWHM croît à peu près comme le pas : le saut vise le double du gain minimal
`--deconvolution-min-gain` (2 %). Un gain nul ou négatif donne le facteur 16 ;
un gain inconnu (essai Siril en échec) le facteur prudent 2. Par exemple,
0,0001 avec un gain de 0,1 % mène à 0,0016 ; 0,0016 avec 1,3 % mène à
0,004923. Le pas ne dépasse pas `--deconvolution-max-step` (0,05).

Un refus pour gain insuffisant poursuit la montée. Le premier défaut
d'artefact, sur la zone centrale ou sur la zone brillante, l'arrête. Sont des
artefacts : rondeur dégradée, bruit amplifié, anneaux, halos sombres, anneaux
brillants, rebonds, anneaux aplatis, franges colorées, copie décalée des
étoiles, baisse des pics stellaires, perte de flux stellaire, appariement
insuffisant ou absence d'étoile détectée sur le candidat.

### 4.3. Dichotomie géométrique

Entre le dernier pas sans artefact, accepté ou trop faible, et le premier pas
arrêté, la moyenne géométrique est essayée, jusqu'à un rapport de √2 entre les
bornes et au plus trois coupes. Sans cet affinage, aucun pas n'est retenu
quand le premier est trop faible et le suivant déjà refusé. Si le premier
pas présente déjà un artefact, ou si la montée atteint le pas maximal sans
artefact, il n'y a pas de dichotomie.

### 4.4. Candidats et essais sur l'image entière

Pour chaque alpha, le candidat est le plus fort pas accepté sur la zone.
Les candidats des différents alphas sont classés par
[score de sélection](#deconvolution-selection-score) décroissant, puis
réessayés sur l'image entière (`full_trial`, `full_trial_2`…) jusqu'au premier
accepté. Classé par la seule FWHM, un alpha au faible gain de FWHM mais au
bruit accru pouvait l'emporter et faire perdre des points de score à la chaîne.

Le journal annonce le gain mesuré et le pas suivant. L'audit conserve
`adaptive_searches[]` (`alpha`, `trials`, `stopped_at_step`, `selected_step`,
`selected_median_ratio`, `selected_score`), `search_stopped_at_step`,
`selected_step` et `selected_alpha`. Les essais sont nommés
`central_a<alpha>_step_<pas × 10⁴>` et `bright_a<alpha>_step_<pas × 10⁴>`,
le point remplacé par `p` (par exemple `central_a300_step_1p00`).

<a id="moteur-richardson-lucy-amorti"></a>

## 5. Moteur Richardson-Lucy amorti

<a id="rl-iteration"></a>

### 5.1. Itération

Une image monochrome est déconvoluée telle quelle. Une image RGB est
déconvoluée sur sa **luminance** `L`, moyenne des trois canaux, puis chaque
canal est multiplié par `L'/L`, où `L'` est la luminance déconvoluée : la teinte
de chaque pixel est conservée. Là où `L` ne dépasse pas 1e-6 (fond nul ou
négatif après extraction du gradient, bien sous le ciel d'une image étalonnée,
de l'ordre de 1e-3), l'écart `L' − L` est ajouté à chaque canal au lieu du rapport.
Déconvoluer chaque canal séparément raidissait indépendamment les bords R, G
et B et rendait visible leur léger décalage d'origine (≈ 0,6 px) : liseré bleu
d'un côté de l'étoile, orangé de l'autre, mesuré par le critère
[`chromatic_fringes`](#contrôles-dacceptation).

Le calcul se fait en float32, sur le plan étendu par réflexion du demi-côté de
la PSF ; les marges du rapport et de l'estimation sont réfléchies de nouveau à
chaque sous-itération. `d` est le plan observé, `u` l'estimation, `P` la PSF et
`P†` la PSF retournée :

```text
u ← u · ((d / (u ⊛ P)) ⊛ P†)^γ
```

Avec `γ = 1`, c'est l'itération de Richardson (1972) et Lucy (1974) ; la forme
à exposant reprend celle de Meinel (1986). Ici `γ` ≤ 1
(`--deconvolution-rl-exponent`, défaut 0,25) : l'exposant fractionne la
correction au lieu de l'amplifier. Une sous-itération applique à peu près la
fraction `γ` d'une itération complète ; quatre sous-itérations à `γ = 0,25`
valent environ une itération. Les instantanés sont exprimés en **itérations
équivalentes** `n · γ` pour `n` sous-itérations. Ce dosage est plus fin qu'une
itération entière : à 1 itération, le gain de FWHM mesuré atteint déjà 4 à 8 %,
à 2 itérations 8 à 13 %, et les étoiles brillantes y rebondissent
([`ring_rebounds`](#contrôles-dacceptation)). Le `rl` de Siril, en descente de
gradient, dose de même par son pas. Le défaut 0,25 est un arbitrage : sur
quatre images, `γ = 0,5` gagnait sur l'une, perdait sur une autre et égalait
sur les deux dernières.

Le rapport `d / (u ⊛ P)` est ramené vers 1 par le facteur
`U^(N−1) · (N − (N−1) · U)`, avec `U = min(1, ((d − u ⊛ P) / (T · σ))²)` et
`N = 10` : c'est l'amortissement de White (1994), transposé à un bruit
gaussien. Là où le modèle reproduit déjà les données à moins de `T·σ` (fond,
nébulosité), la correction s'éteint. `T` vaut `--deconvolution-rl-damping`
(1 ; 0 rend Richardson-Lucy classique). σ est la MAD normalisée du plan
déconvolué (luminance ou plan mono) sur la **zone de recherche** ; ce seuil absolu est réutilisé tel quel sur
la zone brillante et sur l'image entière. Un σ recalculé sur l'image entière
dépendrait du cadrage : bien plus faible sur un champ surtout fait de ciel,
il affaiblirait l'amortissement. σ mesure la dispersion du plan,
pas le bruit des pixels : sur une image déjà débruitée il en vaut un multiple
important, et l'amortissement laisse surtout les étoiles
corrigées ; sur une image non débruitée, c'est le contrôle du bruit qui arrête
la recherche.

<a id="rl-damping-scales"></a>

**Échelles d'amortissement (essai).** `--deconvolution-rl-damping-scale`
change la grandeur σ et la forme du seuil. Le défaut `intensity` est le
comportement décrit ci-dessus ; les autres valeurs servent aux essais et ne
sont pas validées :

| Échelle | σ | Seuil de `U` |
|---|---|---|
| `intensity` (défaut) | MAD normalisée du plan | `T · σ` |
| `pixel` | bruit de pixel : MAD normalisée des différences de voisins horizontales et verticales, divisée par √2 | `T · σ` |
| `relative` | bruit de pixel | `max(T · σ, k · (u ⊛ P − fond))`, `k` = `--deconvolution-rl-damping-relative` (0,1) |
| `poisson` | bruit de pixel | `T · √(σ² + s · max(0, u ⊛ P − fond))` |

Le fond local est calculé sur une fenêtre de `W` = 4 côtés de PSF : l'image
est sous-échantillonnée d'un pixel sur `f = max(1, ⌊W/16⌋)` dans chaque
direction, filtrée par une médiane carrée à bords réfléchis de côté
`max(3, ⌊W/f⌋)`, rendu impair (+1 s'il est pair), puis ramenée à la taille
d'origine par interpolation bilinéaire (`scipy.ndimage.zoom`, ordre 1) si
`f > 1`.

`s` est la pente de la variance du bruit en fonction du signal au-dessus du
fond (modèle de bruit de Poisson et de lecture, `σ² = σ²_fond + s · signal`).
Elle est estimée ainsi :

1. le plan est découpé en tuiles carrées sans recouvrement de côté `W`
   (quatre côtés de PSF), depuis le premier pixel du tableau ; les bandes
   incomplètes en fin de lignes et de colonnes sont ignorées ;
2. pour chaque tuile, le signal est la médiane de (plan − fond local) et la
   variance le carré de son bruit de pixel (MAD normalisée des différences de
   voisins, divisée par √2) ;
3. seules les tuiles au signal strictement positif sont gardées ;
4. la variance est régressée sur le signal par une droite des moindres
   carrés (`np.polyfit`, degré 1) ; `s` est sa pente.

`s` vaut 0, ce qui ramène au seuil de l'échelle `pixel`, s'il reste moins de
huit tuiles, si leur signal est constant (étendue nulle) ou si la pente n'est
pas finie ou pas strictement positive. Le bruit de pixel s'annule sur une structure lisse ; sur
une image débruitée, le bruit résiduel est corrélé et ce σ le sous-estime.
Comme σ, le seuil absolu est mesuré sur la zone de recherche et réutilisé sur
les autres images ; le fond et la pente `s` sont recalculés sur chaque image
déconvoluée. Avec `T` = 0, l'échelle ne change rien (Richardson-Lucy
classique).
L'échelle `relative` laisse corriger les étoiles brillantes, où l'écart au
modèle dépasse vite `T · σ`.

Les fichiers FITS entiers sont ramenés à [0 ; 1] ; l'en-tête et `ROWORDER`
sont conservés.

**Écarts aux références.** L'amortissement de White est dérivé d'une
vraisemblance de Poisson ; il est écrit ici avec l'écart gaussien
`((d − u ⊛ P) / (T · σ))²` et σ mesuré sur la zone de recherche. L'exposant,
fixe et au plus égal à 1, sert à doser la netteté. Le calcul porte sur la
luminance, pas sur chaque canal.

<a id="rl-tv"></a>

### 5.2. Régularisation par variation totale (facultative)

`--deconvolution-rl-tv λ` (défaut 0 : sans régularisation) ajoute au
dénominateur le terme de variation totale de Rudin, Osher et Fatemi (1992),
sous la forme multiplicative RL-TV de Dey et al. (2006) :

```text
u ← u · ((d / (u ⊛ P)) ⊛ P†)^γ / (1 − γ · λ · div(∇u / √(|∇u|² + σ²)))
```

- `∇` en différences avant, avec dernière différence nulle, et `div` en
  différences arrière, opposée de l'adjoint de `∇`, sur l'estimation étendue ;
- `λ` est multiplié par `γ` : la régularisation par itération équivalente ne
  dépend pas de l'exposant ;
- `|∇u|` est régularisé par le même σ que l'amortissement, mesuré sur la
  zone de recherche et réutilisé sur les autres images : la MAD normalisée
  des intensités du plan avec l'échelle `intensity` (défaut), qui n'est pas
  une estimation du bruit des pixels, ou le bruit de pixel avec les échelles
  `pixel`, `relative` et `poisson` ([échelles](#rl-damping-scales)). Ce choix atténue les
  variations du champ de directions là où le gradient est faible devant σ.
  Sans ce terme, le schéma explicite oscille sur un fond lisse (damier d'amplitude ≈ 2,5 λu, visible
  après étirement d'une image débruitée) ;
- chaque composante de `∇u / √(|∇u|² + σ²)` est bornée par 1, donc
  `|div| ≤ 4` : `λ < 0,25` (`RL_TV_MAX`) garde le dénominateur strictement
  positif. Une valeur hors de [0 ; 0,25[ est refusée ;
- le lissage d'un écart sous le bruit est stable si `λ < σ / (4u)` : un `λ`
  trop fort fait osciller les zones brillantes et lisses.

Écarts à Dey et al. : `|∇u|` régularisé par σ (choix du projet), `λ` pondéré
par `γ`, calcul en 2D sur la luminance, avec l'amortissement de White.

La valeur par défaut reste 0, choisie sur mesure : à 2 itérations entières,
la TV n'a pas levé le refus pour rebonds des étoiles brillantes ; à
`λ = 0,01`, le bruit baissait légèrement (rapport 1,00 → 0,97) mais le gain
de FWHM tombait de 4,2 % à 1,9 %, sous le gain minimal. Le coût mesuré sur GPU
était de +25 à 35 % (mesure bruitée, GPU partagé). L'option sert donc à
comparer, pas à la recherche par défaut.

<a id="rl-recherche"></a>

### 5.3. Recherche des itérations et de la largeur de PSF

La zone centrale, son catalogue et les étoiles de la PSF sont ceux de Siril.
Une recherche sur les zones est faite pour chaque demi-côté de PSF de
`--deconvolution-rl-psf-widths` (défaut `2 5`, en FWHM des étoiles choisies) :
seule la largeur de la PSF change. La PSF de la première largeur est celle
de la zone (par exemple `central_moffat_psf.fits`) ; les suivantes sont
construites sur les mêmes étoiles, avec le suffixe de leur largeur
(`central_moffat_w5_psf.fits`). Les deux largeurs par défaut ont des forces
complémentaires, mesurées à gain égal :

- sur une galaxie, à 1 itération sans amortissement, la remontée du profil des
  étoiles les plus brillantes vaut 0,01 σ avec 2 FWHM, comme le `rl` de Siril,
  contre 0,31 σ avec 5 FWHM ;
- sur un amas d'étoiles brillantes à larges halos, 2 FWHM est refusé dès
  1 itération pour rebonds ; 5 FWHM, qui couvre les ailes de Moffat, y est
  accepté.

Pour chaque largeur, les instantanés `--deconvolution-rl-iterations` sont
évalués dans l'ordre et **calculés à la demande** : chacun reprend le calcul
depuis le précédent (`RichardsonLucyRun`). L'état d'une itération est
entièrement défini par l'intérieur de l'estimation, ses marges étant
réfléchies : la reprise donne un résultat identique au bit près à un calcul
d'un seul tenant. Les instantanés qui suivent l'arrêt d'une recherche ne sont
ni calculés ni écrits ; leurs fichiers sont absents du dossier de travail. Le
FITS d'entrée, la luminance et le seuil sont préparés une fois par image,
largeur et réglage d'amortissement. Par défaut, chaque valeur de
`0.25 0.5 0.75 1 1.25 1.5 2 3 5 10 20 40` est arrondie au multiple de `γ` le
plus proche (moitié vers le haut, `γ` au moins) ; les doublons sont retirés,
ainsi que les instantanés de plus de 1000 sous-itérations. Avec `γ = 0,25`
(défaut), la liste est inchangée ; avec `γ = 0,5`, elle devient
`0.5 1 1.5 2 3 5 10 20 40` ; avec `γ = 1`, `1 2 3 5 10 20 40`. Une liste
explicite ne doit contenir que des multiples positifs de `γ`, distincts à
10⁻⁶ près, d'au plus 1000 sous-itérations. Le premier défaut d'artefact, sur
la zone centrale ou
brillante, arrête la recherche de cette largeur. Le score de zone d'une
largeur est le [score de sélection](#deconvolution-selection-score) de son
essai sur la zone centrale à la plus grande dose acceptée.

Les largeurs ayant au moins une dose acceptée passent ensuite sur l'image
entière une à une, par score de zone décroissant (la première demandée à
égalité). Pour une largeur, les doses acceptées sont essayées de la plus
grande à la plus petite, trois au plus. Un artefact sur l'image entière fait replier vers une dose
plus faible ; un candidat sur lequel findstar ne retrouve plus aucune étoile
compte comme un artefact, comme pour Siril. Un refus sans artefact (gain
insuffisant) arrête le repli, une dose plus faible ne gagnant pas davantage.
Le dosage fin jusqu'à 2 itérations couvre la zone où les rebonds apparaissent.

Le score de zone ne vaut que pour la dose classée, la plus grande acceptée
sur la zone. Si l'image entière accepte cette dose, la recherche s'arrête : les
largeurs suivantes ne sont pas calculées sur l'image entière. Si elle se
replie sur une dose plus faible, ou si aucune dose n'y est acceptée, la
largeur suivante est aussi essayée ; parmi les essais acceptés sur l'image
entière, un par largeur au plus, le meilleur
[score de sélection](#deconvolution-selection-score) l'emporte, le premier à
égalité. Ce choix sur la zone évite le plus souvent un calcul et une
évaluation de l'image entière par largeur. Sur une galaxie, la largeur
2 FWHM, meilleure sur la zone à 3 itérations, n'était acceptée sur l'image
entière qu'à 2 itérations, alors que 5 FWHM l'était à 3 itérations avec un
meilleur score : c'est ce cas que couvre l'essai de la largeur suivante. Si la
construction de la zone
centrale et de la PSF de la première largeur, ou la préparation de la zone
brillante, lève une erreur, toute la recherche est abandonnée (une zone
brillante simplement absente n'arrête rien) : l'erreur est consignée dans
`adaptive_psf_error` et aucune largeur n'est essayée. L'échec de construction
de la PSF d'une largeur suivante est enregistré comme essai en échec, avec le
libellé de cette largeur ; une erreur pendant la recherche d'une largeur est
consignée dans `psf_search_errors[]`, de même qu'une erreur de calcul d'un
instantané. Ces échecs n'empêchent pas les autres largeurs d'être essayées.

<a id="rl-relative-candidate"></a>

**Candidat d'amortissement relatif (essai).** Avec
`--deconvolution-rl-relative-candidate` (désactivé par défaut), chaque largeur
est aussi cherchée sur les zones avec un second réglage, l'échelle `relative`
à `T` = 3 et `k` = 0,3 (`RL_RELATIVE_CANDIDATE`), s'il diffère du réglage
demandé. Les couples (réglage, largeur) sont classés ensemble par score de
zone, le réglage demandé d'abord à égalité, puis passent sur l'image entière
selon la règle ci-dessus ; le réglage retenu est consigné dans
`selected_damping`. Ses fichiers et libellés prennent le suffixe
`_<échelle><T>k<k>` (`central_w2_relative3k0.3_rl_it001`,
`full_trial_w2_relative3k0.3`) ; ceux du réglage demandé restent inchangés.
L'option double à peu près les essais sur les zones : sur trois cibles
réelles, l'étape Richardson-Lucy a pris environ deux fois plus de temps. Le
candidat a été retenu sur une galaxie (score 1,49 contre 1,00), et le réglage
par défaut conservé, au même score, sur les deux autres. Ces trois essais ne
suffisent pas à en faire le défaut.

Ce moteur n'a pas d'essai simple et n'utilise ni l'alpha, ni le pas, ni
`--deconvolution-adaptive`. L'audit conserve `exponent`, `damping_sigma`,
`damping_scale`, `damping_relative` (`null` hors échelle `relative`),
`damping_candidates[]` (réglages cherchés en plus), `selected_damping`,
`tv_lambda`, `regularization` (`tv` ou `null`), `channel_sigma` (liste d'une
seule valeur, celle du plan déconvolué), `deconvolved_plane` (`luminance` ou
`mono`), `compute_backend`, `adaptive_searches[]` (par largeur :
`psf_half_width_fwhm`, `psf_path`, `trials`, `accepted_iterations`,
`stopped_at_iterations`, `zone_score` (`null` sans dose acceptée),
`full_trial` (largeur essayée sur l'image entière), `selected_iterations`,
`full_score`, présent seulement si la largeur est acceptée sur l'image
entière, et le réglage d'amortissement de la recherche),
`selected_psf_half_width_fwhm`, `selected_iterations`, `psf_search_errors[]`
(`psf_half_width_fwhm`, `error`, plus `damping_scale` et `damping_sigma` pour
une recherche du candidat relatif), `adaptive_psf_error` en cas d'abandon
et `timings.rl_seconds` (préparation et calcul des instantanés). Chaque essai
donne aussi `iterations` (équivalentes), `sub_iterations`,
`psf_half_width_fwhm`, `damping_scale` et `damping_relative`. La pente `s` de
l'échelle `poisson` figure dans le rapport de `deconvolve_fits` et de
`RichardsonLucyRun` (`variance_slope`), mais n'est pas recopiée dans l'audit
de la déconvolution. Les instantanés sont nommés
`central_w2_rl_it000p25`, `bright_w5_rl_it001`, `full_w2_rl_it001p25`… (la
virgule devient `p`, deux à six décimales) ; les essais sur l'image entière `full_trial_w2`,
`full_trial_w2_2`…

### 5.4. Calcul

`--deconvolution-rl-backend` (`auto`, `cpu`, `cuda`, `mps`) surcharge
`--compute-backend` pour ce moteur. Le moteur et la mémoire (96 octets par
pixel de la plus grande FFT prévue, 120 avec la régularisation TV) sont
contrôlés avant tout calcul ; il n'y a pas de reprise sur CPU après une panne
GPU. Voir la [politique CPU/GPU](compute-backend.md).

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
un anneau lisse très visible. Un pixel modifié reste au plus égal à l'original :
le resserrement des ailes et le gain du cœur sont conservés.

Autour des étoiles saturées (marquées par Siril, ou pic dans une FWHM d'au
moins 95 % du maximum d'un canal), l'original est rétabli dans le même disque,
avec un raccord cosinus depuis 3 FWHM : leur sommet plat n'est pas une PSF.
Les seuils de relèvement ne dépendent que de l'entrée, de son catalogue et
de l'orientation : ils sont calculés une fois (`dering_plan`) puis appliqués
à chaque candidat (`apply_dering`), avec les mêmes résultats. Une exécution
en garde trois (zone centrale, zone brillante, image entière).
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
Les seuils des diagnostics d'étoiles brillantes (halos, anneaux, franges)
sont fixes dans le code.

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
| `stellar_ghosts` | Excès d'autocorrélation du champ d'étoiles (copie décalée) > `--deconvolution-max-stellar-ghost` (0,02), voir ci-dessous | oui |
| `stellar_peak_loss` | Rapport des pics stellaires (médiane du quart brillant) < `--deconvolution-min-stellar-peak-ratio` (1) | oui |
| `stellar_flux_loss` | Perte de flux stellaire significative, voir ci-dessous | oui |

Les diagnostics d'étoiles brillantes (`StellarHaloProcessor`) sont mesurés en
σ du ciel local (MAD de l'anneau 6–8 FWHM), sur les étoiles dont le pic
dépasse 10 σ ; leurs définitions figurent dans
[Processeurs des contrôles](quality-processors.md#stellar-halo-processor). Un
diagnostic sans étoile jugeable reste UNKNOWN (`NO_JUDGEABLE_STAR`), sans
rejet.

<a id="chromatic-fringes"></a>

**Franges colorées.** `ChromaticFringeProcessor` est décrit dans
[Processeurs des contrôles](quality-processors.md#chromatic-fringe-processor) ;
le critère `chromatic_fringes` (raison `CHROMATIC_FRINGE_LIMIT` quand il est
jugé) reste UNKNOWN sur une image monochrome, avec la raison
`NO_JUDGEABLE_STAR`. Le seuil de 0,03 sépare une netteté qui conserve la
forme commune des canaux d'une déconvolution canal par canal aux franges
visibles. Sur quatre images, les débruitages GraXpert et Cosmic Clarity
n'ajoutent pas de frange (valeurs toutes négatives, de −0,019 à −0,0002 ; le
critère ne s'y applique pas) et la netteté Cosmic Clarity va de 0,017 à
0,094, avec un halo teinté visible à 0,059. Richardson-Lucy amorti ne
dépasse pas 0,029 en 218 essais de sa recherche, répartis entre neuf images.
Réserve : la couronne de mesure est fixée par la FWHM avant traitement ;
quand les étoiles rétrécissent de 40 % ou plus, elle tombe dans leurs ailes
et la mesure peut surestimer la frange (0,068 pour des franges peu visibles
sur un amas globulaire).

<a id="stellar-ghosts"></a>

**Copie décalée et pics des étoiles.** `StellarGhostProcessor` mesure deux
valeurs, définies dans
[Processeurs des contrôles](quality-processors.md#stellar-ghost-processor) :

- `max_stellar_ghost`, excès d'autocorrélation du champ d'étoiles après
  traitement sur celui d'avant, entre 1,5 et 6 FWHM du décalage nul ; critère
  `stellar_ghosts` (raison `STELLAR_GHOST_LIMIT`), rejet au-delà de
  `--deconvolution-max-stellar-ghost` (0,02) ;
- `min_stellar_peak_ratio`, médiane du rapport des pics après/avant sur le
  quart le plus brillant des étoiles non saturées ; critère `stellar_peaks`
  (raison `STELLAR_PEAK_LIMIT`), rejet sous
  `--deconvolution-min-stellar-peak-ratio` (1) : une netteté qui conserve le
  flux resserre le cœur et fait monter le pic. Les étoiles sont classées par
  pic avant traitement, en σ du ciel local. Le quart supérieur (pic au moins
  égal au quantile 0,75) est complété jusqu'aux cinq plus brillantes
  (`MIN_BRIGHT_STARS = 5`) s'il en compte moins ; sous cinq étoiles jugées,
  la médiane porte sur toutes.

Ce contrôle vise la copie de chaque étoile, au même décalage de quelques FWHM
dans toute l'image, qu'ajoute parfois le `rl` de Siril 1.4.6
([PSF complétée](#siril-psf-padding)). Les contrôles par étoile ne la voient
pas : la copie est faible, tombe hors de leurs couronnes, et le catalogue
mesure toujours une FWHM plus petite. L'étalonnage repose sur deux jeux de
sorties de `rl` de Siril et du moteur du projet. Le premier porte sur quatre
images. Le second porte sur quatre images pour les sorties de Siril et sur six
pour le moteur du projet (détail sous le tableau) :

| Sorties | Excès | Rapport des pics |
|---|---|---|
| Premier jeu, sans copie | ≤ 0,011 | ≥ 1,006 |
| Premier jeu, avec copie | ≥ 0,032 | 0,78 à 1,008 |
| Second jeu, `rl` de Siril, PSF de 13 px non complétée, avec copie | 0,0143 à 0,2479 | 0,9856 à 0,9943 |
| Second jeu, `rl` de Siril, PSF complétée à 15 px, sans copie | ≤ 0,0008 | 1,0016 à 1,0046 |
| Second jeu, moteur du projet, 0,5 à 40 itérations équivalentes | ≤ 0,0199 | 1,13 à 5,0 |

Le second jeu porte sur le tiers central des images débruitées par GraXpert.
Le moteur du projet y a été mesuré de 0,5 à 10 itérations équivalentes sur
six images, à 20 et 40 sur les deux où l'excès montait le plus. Dans tout le
second jeu, Siril compris, les étoiles jugées sont des maxima locaux à au
moins 10 σ du fond, pas les étoiles détectées par Siril ; en production, le
contrôle apparie les étoiles détectées par Siril, et l'étalonnage du rapport
des pics n'est pas vérifié sur cette population. Aucun critère
ne sépare seul tous les cas : une copie forte peut garder un rapport des pics
au-dessus de 1 (premier jeu), une copie faible un excès sous
0,02 (0,0143, second jeu). Ensemble, ils rejettent toutes les copies mesurées
et acceptent toutes les sorties saines. Les marges sont étroites : l'excès du
moteur du projet atteint 0,0199 à 20 itérations équivalentes, ce qui interdit
d'abaisser le seuil de 0,02 ; dans le second jeu, le rapport des pics vaut au
plus 0,9943 avec copie et au moins 1,0016 pour le `rl` sain de Siril, alors
que des copies du premier jeu dépassent 1 (jusqu'à 1,008) et ne sont
rejetées que par l'excès. Les deux seuils sont réglables
(`--deconvolution-max-stellar-ghost` dans ]0 ; 1],
`--deconvolution-min-stellar-peak-ratio` dans ]0 ; 2]) ; ils valent pour les
contrôles locaux de Siril, de Richardson-Lucy et de Cosmic Clarity, et pour le
contrôle final des chaînes. Sans étoile appariée ou jugeable, la valeur reste `null` et le critère
UNKNOWN (`NO_MATCHED_STAR`, `NO_JUDGEABLE_STAR`), sans rejet.

Les deux critères s'appliquent à toute netteté (Siril, Richardson-Lucy,
Cosmic Clarity) en contrôle local, et au contrôle final d'une chaîne
comprenant une netteté. Exception : quand la chaîne comprend aussi un
débruitage, le contrôle final ne juge pas `stellar_ghosts`. Contre la
référence commune, non débruitée, le débruitage seul fait monter l'excès
(0,017 à 0,066 mesurés avec GraXpert, sans netteté) : le bruit ne contribue
à l'autocorrélation qu'au décalage nul, où elle est normalisée à 1 ; le
retirer fait monter en proportion toutes les autres valeurs. Le critère y vaut UNKNOWN, raison `JUDGED_AT_SHARPEN_STEP`,
avec la valeur mesurée ; la copie est jugée au contrôle local de la netteté,
contre l'entrée de cette étape, au même bruit. Le rapport des pics reste jugé
au contrôle final. Le journal annonce « copie décalée des étoiles (excès
d'autocorrélation) » et « rapport des pics stellaires (médiane du quart
brillant) », avec valeur, seuil et verdict.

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
| `--deconvolution-max-stellar-ghost` | `0.02` | Excès maximal d'autocorrélation du champ d'étoiles ([copie décalée](#stellar-ghosts)), dans ]0 ; 1] |
| `--deconvolution-min-stellar-peak-ratio` | `1` | Rapport minimal des pics des étoiles brillantes, après sur avant, dans ]0 ; 2] |
| `--deconvolution-rl` / `--no-deconvolution-rl` | activé | Évaluer le moteur Richardson-Lucy amorti, moteur de netteté par défaut ; sans lui, les autres moteurs activés sont essayés |
| `--deconvolution-rl-iterations` | `0.25 0.5 0.75 1 1.25 1.5 2 3 5 10 20 40`, arrondis au multiple de l'exposant le plus proche, dédoublonnés, au plus 1000 sous-itérations ([détail](#rl-recherche)) | Instantanés évalués, en itérations équivalentes : multiples positifs et distincts de l'exposant, au plus 1000 sous-itérations |
| `--deconvolution-rl-psf-widths` | `2 5` | Demi-côtés de PSF essayés, en FWHM des étoiles, valeurs > 0 ; image entière par score de zone décroissant, arrêt à la première acceptée à la dose classée, sinon meilleur score |
| `--deconvolution-rl-exponent` | `0.25` | Exposant γ de la correction, dans ]0 ; 1] (1 : Richardson-Lucy classique) |
| `--deconvolution-rl-damping` | `1.0` | Seuil d'amortissement T en σ du plan déconvolué (luminance ou mono), ≥ 0 |
| `--deconvolution-rl-damping-scale` | `intensity` | [Échelle du seuil](#rl-damping-scales) : `intensity`, `pixel`, `relative` ou `poisson` ; essai |
| `--deconvolution-rl-damping-relative` | `0.1` | Tolérance relative `k` de l'échelle `relative`, ≥ 0 ; essai |
| `--deconvolution-rl-relative-candidate` / `--no-deconvolution-rl-relative-candidate` | désactivé | Chercher aussi chaque largeur avec l'échelle `relative`, `T` 3, `k` 0,3 ([candidat](#rl-relative-candidate)) ; essai |
| `--deconvolution-rl-tv` | `0` | Poids λ de la [régularisation TV](#rl-tv), dans [0 ; 0,25[ ; 0 : sans régularisation |
| `--deconvolution-rl-backend` | non définie | Surcharge `auto`, `cpu`, `cuda` ou `mps` de `--compute-backend` |
| `--deconvolution-output` | dossier du rapport | FITS accepté ; non mémorisé |

## 10. Limites

- Les valeurs de calibration (pas 0,0001, facteurs 2–16, quantile 0,75,
  seuils de 1 σ et 0,5 σ, amortissement 1 σ, rapport de bruit 1,15) ont été
  réglées empiriquement sur un petit nombre d'images. Elles ne sont pas
  validées au-delà.
- Sur l'image entière, Siril n'essaie que les candidats des alphas ; aucun pas
  plus faible n'y est retenté. Quand la zone couvre déjà l'image entière,
  `full_trial` refait l'essai déjà mesuré.
- Le rapport Siril indique `psf_method` de l'essai simple, même quand la
  recherche adaptative a utilisé la PSF des étoiles ; voir `psf_selections[]`.
- L'amortissement de Richardson-Lucy freine aussi la correction des étoiles
  faibles, proches du seuil `T·σ` : le gain FWHM médian en est limité.
- Le dosage fin multiplie les essais, deux largeurs de PSF les doublent sur
  les zones. Le choix de la largeur sur la zone centrale peut écarter une
  largeur qui aurait eu un meilleur score sur l'image entière, quand les
  scores de zone sont proches et que la première largeur est acceptée sans
  repli. Le
  résultat dépend aussi de `γ` : à dose égale, le découpage en
  sous-itérations change le profil des étoiles, et `γ = 0,5` a accepté sur une
  image 1,5 itération alors que `γ = 0,25` s'arrêtait à 1,25.
- La complétion de la PSF à 15 px contourne un défaut de Siril 1.4.6 dont la
  cause n'est pas établie ; une copie reste possible avec d'autres PSF.
  Le contrôle des copies décalées, propre au projet, a été étalonné sur les
  deux jeux décrits [plus haut](#stellar-ghosts) (quatre images pour le
  premier ; quatre pour les sorties de Siril et six pour le moteur du projet
  dans le second) et n'est pas validé au-delà. Son calcul est une
  autocorrélation par FFT de l'image entière par candidat, celle de l'image
  avant étant [réutilisée](quality-processors.md). Il prend environ une
  seconde par essai sur une image de galaxie. En parallèle des autres
  contrôles sur une grande image, plusieurs dizaines de secondes ont été
  mesurées, avant la mise en cache.
- L'audit JSON de la déconvolution n'est écrit qu'en fin d'exécution,
  acceptée, refusée ou en erreur : le réécrire après chaque essai coûtait
  environ 10 % d'une recherche Richardson-Lucy. Un arrêt brutal du processus
  perd donc l'audit en cours.
- Les échelles d'amortissement autres que `intensity` et le candidat relatif
  sont des essais, comparés sur trois cibles seulement.
- Les contrôles mesurent des étoiles, du bruit et des anneaux ; ils ne
  remplacent pas l'inspection visuelle des étoiles brillantes et des
  nébulosités.

## 11. Vérification

```bash
PIP_NO_INDEX=1 .venv/bin/python -m pytest -q \
  tests/test_deconvolution.py tests/test_deconvolution_quality.py \
  tests/test_richardson_lucy.py tests/test_quality_processors.py \
  tests/test_restoration_chains.py tests/test_siril_persistent.py
```

Ces tests utilisent des images synthétiques et un Siril simulé pour
l'orchestration ; ils ne constituent pas une validation sur des images réelles.

## 12. Références

- W. H. Richardson, « Bayesian-Based Iterative Method of Image
  Restoration », *Journal of the Optical Society of America* 62(1), 55–59,
  1972, [doi:10.1364/JOSA.62.000055](https://doi.org/10.1364/JOSA.62.000055).
- L. B. Lucy, « An iterative technique for the rectification of observed
  distributions », *The Astronomical Journal* 79, 745, 1974,
  [doi:10.1086/111605](https://doi.org/10.1086/111605).
- E. S. Meinel, « Origins of linear and nonlinear recursive restoration
  algorithms », *Journal of the Optical Society of America A* 3(6), 787–799,
  1986, [doi:10.1364/JOSAA.3.000787](https://doi.org/10.1364/JOSAA.3.000787) :
  forme à exposant de l'itération ([§ 5.1](#rl-iteration)).
- R. L. White, « Image Restoration Using the Damped Richardson-Lucy Method »,
  dans R. J. Hanisch et R. L. White (éd.), *The Restoration of HST Images and
  Spectra II*, Space Telescope Science Institute, 104–110, 1994,
  [texte de l'éditeur](https://www.stsci.edu/stsci/meetings/irw/proceedings/whiter_damped.html) :
  amortissement, écrit ici pour un bruit gaussien.
- L. I. Rudin, S. Osher, E. Fatemi, « Nonlinear total variation based noise
  removal algorithms », *Physica D* 60(1–4), 259–268, 1992,
  [doi:10.1016/0167-2789(92)90242-F](https://doi.org/10.1016/0167-2789%2892%2990242-F) :
  variation totale.
- N. Dey, L. Blanc-Féraud, C. Zimmer, P. Roux, Z. Kam, J.-C. Olivo-Marin,
  J. Zerubia, « Richardson-Lucy algorithm with total variation regularization
  for 3D confocal microscope deconvolution », *Microscopy Research and
  Technique* 69(4), 260–266, 2006,
  [doi:10.1002/jemt.20294](https://doi.org/10.1002/jemt.20294) : forme
  multiplicative RL-TV ([§ 5.2](#rl-tv)).

Les écarts de l'implémentation à ces articles sont indiqués dans les
sections citées. Le [contrôle des copies décalées](#stellar-ghosts) et la
complétion de la PSF à 15 px sont des méthodes propres au projet, sans
article de référence.
