# Extraction R/GB des filtres étroits

[Documentation](../../../../README.md) › [lightProcess](../../README.md) › [Stacking](README.md)

Étape du processus : [01 — calibration](../../../../process/01_calibration.md).
Exigences : [SPEC-002, SPEC-FIL-006 et SPEC-FIL-007](../../../../specifications/SPEC-002_FILTRES_MULTIBANDES.md).

Cette branche de l’empilement remplace le dématriçage RGB lorsque le filtre
déclaré a un profil activé de stratégie `r-gb-extraction` (voir
[les filtres multibandes](../../MULTIBAND_FILTERS.md)). Elle sépare deux
composantes de chaque pose CFA :

- la composante **rouge**, mesurée par les photosites R (un sur quatre) ;
- la composante **bleu-verte**, tirée des seuls photosites G
  (paragraphe 4.2).

Leur nom dépend du profil : `Ha` et `OIII` pour `ha-oiii`, `SII` et `OIII`
pour `sii-oiii`, `Ha` et `OIII+Hb` pour `ha-oiii-hbeta`, `Ha+SII` et `OIII`
pour `ha-sii-oiii`. Le code est dans
[`run_stack`](../../../../../lib/drizzle.py) et
[`narrowband_extraction`](../../../../../lib/narrowband_extraction.py).

## 1. Conditions

- Les poses calibrées sont CFA natives : un plan, motif `RGGB`, `BGGR`,
  `GRBG` ou `GBRG`. La calibration omet `-debayer` pour ce profil. Sinon
  l’empilement échoue (`extraction_error: not_native_cfa`).
- Au moins deux poses restent à chaque étape : sélection, contrôle géométrique
  après l’alignement HOO, réalignement robuste et astrométrie des poses. Une
  pose unique serait dématricée par le
  [parcours de pose unique](SINGLE_EXPOSURE.md) : l’empilement échoue plutôt
  (`extraction_error: single_exposure`), sans stack ni mise en cache.
- Le choix du Drizzle (`off`, `auto`, `force`) est fait comme d’habitude sur
  les poses CFA retenues ([Drizzle](DRIZZLE_SPECIFICATION.md)). Il fixe la
  grille de composition et le rééchantillonnage final (paragraphe 3).

Une session réduite à une seule pose calibrée compatible, avant tout
empilement, échoue de même : la pose CFA n’est pas transmise comme stack,
contrairement au cas général ([entrées compatibles](../../treatments/STACKING.md#entrées-compatibles)).
`run_stack` n’est pas appelé : aucun rapport `stack_combined.drizzle.json`
n’est écrit, et seul le journal signale l’échec (« aucun composite produit »).

## 2. Étapes

Après la sélection et le choix du Drizzle, dans `05_stacking/` :

| Étape | Plan d’appels | Traitement |
|---|---|---|
| Extraction | `04_rgb_extraction` | `seqextract_HaOIII <séquence>`, sans option de rééchantillonnage : poses `Ha_` (demi-résolution) et `OIII_` (pleine résolution) |
| Composition | — | Python : composante bleu-verte tirée des photosites G (paragraphe 4.2), puis poses `hoo_` à trois plans, R = rouge, G = B = bleu-vert, sur une grille commune |
| Alignement | `04_hoo_registration` | `register hoo_<séquence> -2pass -transf=<transformation>`, puis contrôle géométrique |
| Suite habituelle | `04_realign`, `04_applyreg`, `04_stacking` | réalignement robuste (sans Drizzle), astrométrie des poses, application de l’alignement, empilement, recadrage, astrométrie du stack |
| Couches | — | Python : réalignement du plan rouge (paragraphe 5), puis deux couches monochromes |

Les deux composantes d’une pose forment une seule image : la chaîne existante
d’alignement, de sélection et d’empilement les traite ensemble, avec les mêmes
transformations. Les bandeaux du journal sont `Stacking — Extraction R/GB et
composition HOO` et `Stacking — Couches des composantes R/GB`.

Les options `-resample=ha` et `-resample=oiii` de Siril ne sont pas utilisées.
Mesurées sur des poses synthétiques avec Siril 1.4.5, elles décalent les
composantes l’une par rapport à l’autre : un demi-pixel pour le rouge, dont le
signe dépend de `ROWORDER`, et environ 0,44 px pour le bleu-vert selon le
mélange G/B.

## 3. Grille commune

| Drizzle retenu | Grille des poses `hoo_` | Rééchantillonnage final |
|---|---|---|
| non | pleine résolution : composante rouge suréchantillonnée ×2 par spline cubique, à la position de ses photosites | `seqapplyreg` sans Drizzle |
| oui | demi-résolution, celle des photosites R : composante bleu-verte lissée par un noyau binomial [1, 2, 1]/4 sur chaque axe, puis échantillonnée sur les photosites R | `-drizzle -scale=2`, avec le `pixfrac` et le noyau de la décision Drizzle |

Avec Drizzle, l’échelle vaut toujours 2 : le stack retrouve la taille du
capteur. Une autre valeur de `--drizzle-scale` est ignorée, avec un
avertissement ; l’analyse et le rapport indiquent l’échelle 2, et le budget
mémoire et disque est évalué sur une sortie à la taille du capteur. Les
réglages mémorisés pour la reprise gardent la valeur demandée. Le lissage binomial limite le
repliement avant la décimation par 2, sans déplacer le centroïde des étoiles.
Sans Drizzle, la composante rouge est interpolée ; le rapport le signale
(`red_interpolated: true`).

<a id="4-position-des-photosites-r"></a>

## 4. Photosites et composante bleu-verte

### 4.1. Position des photosites R

Siril place la composante rouge sur la grille des cellules 2×2. Pour la
ramener à la position réelle de ses photosites, `red_photosite` déduit la
ligne et la colonne `(ry, rx)` du photosite R dans la cellule, à partir de
l’en-tête de la pose CFA source :

1. position du `R` dans `BAYERPAT` (ligne, colonne) ;
2. décalage par `YBAYROFF` et `XBAYROFF`, modulo 2 ;
3. inversion de la ligne seulement si `ROWORDER = BOTTOM-UP` est **écrit** et
   que la hauteur `NAXIS2` est paire.

Un `ROWORDER` absent, cas des poses calibrées, est traité comme `TOP-DOWN`,
comme le fait Siril. Une hauteur impaire est ramenée par Siril à la hauteur
paire inférieure, sans inversion. Le pixel rouge `(i, j)` correspond au pixel
`(2i + ry, 2j + rx)` de la grille pleine.

Cette règle a été mesurée sur Siril 1.4.5 (poses synthétiques : trois motifs,
deux `ROWORDER`, hauteurs paires et impaires, décalages de Bayer), puis
vérifiée sur une pose calibrée réelle. Sur les sorties Siril synthétiques,
l’écart résiduel entre composantes est d’au plus 0,012 px.

<a id="composante-bleu-verte"></a>

### 4.2. Composante bleu-verte

Dans la sortie bleu-verte de Siril, chaque cellule 2×2 garde ses deux G
bruts. Le site B y est ramené aux G par
`(B − niveau B) × dispersion G / dispersion B + niveau G`, et le site R est
interpolé à partir des 4 G voisins et des 4 B en diagonale, pondérés par
l’inverse de la distance. Ce comportement a été mesuré sur Siril 1.4.5 avec
des poses synthétiques (quatre motifs, trois `ROWORDER`, hauteurs paires et
impaires). Le site R s’y trouve toujours à la position donnée par
`red_photosite`, et le site B lui est diagonal.

Sur le ciel, la dispersion est surtout du bruit : le facteur de Siril suit le
rapport des bruits, et non celui des réponses de G et de B à la raie. Le fond
est raccordé, mais le signal ne l’est pas, d’où un motif de période 2 px
proportionnel au signal.

`compose_frames` remplace donc cette sortie par `interpolate_from_green`, qui
garde les deux G de chaque cellule. Le site B et le site R prennent la
moyenne de leurs 4 voisins directs, qui sont tous des G : c’est une
interpolation bilinéaire du réseau G. Aux bords, l’image est prolongée par
réflexion, ce qui conserve la parité des sites. La composante ne dépend alors
d’aucun rapport de réponse B/G : ce rapport varie avec le spectre de la
source, donc d’une région du ciel à l’autre. Aucune mesure préalable n’est
faite, il n’y a pas de repli, et le journal l’indique pour chaque séquence.

Deux corrections par un rapport B/G unique, mesuré sur la séquence, ont été
essayées puis abandonnées (compositions 6 et 7) : elles supprimaient le motif
proportionnel au signal mais en laissaient un, régional, sur le fond. Voir
[la validation de SPEC-002](../../../../specifications/SPEC-002_FILTRES_MULTIBANDES.md#validation).

## 5. Réalignement du plan rouge

Les deux composantes d’une pose sont prises au même instant, mais leurs
étoiles peuvent être décalées dans le ciel enregistré (dispersion
atmosphérique, chromatisme). Sur un lot réel au filtre L-eXtreme, une pose
brute montrait rouge − vert ≈ (0,56 ; −0,08) px en (ligne, colonne), et les
poses d’un même panneau, prises sur deux nuits, un écart semblable. Sur les
stacks, ce décalage allait de 0,07 à 0,59 px selon le panneau, alors que
l’extraction n’en ajoutait plus.

Après l’empilement et l’astrométrie du stack, `align_red_plane` mesure ce
décalage sur le stack et le compense :

1. Étoiles détectées dans le plan bleu-vert : maxima locaux de l’image
   lissée au-dessus d’un seuil qui équivaut, pour une étoile gaussienne de
   la FWHM estimée, à un pic de 15 écarts-types du fond sur l’image non
   lissée ; pour un autre profil, ce pic n’est pas garanti. Le niveau et
   l’écart-type du fond sont estimés sur les pixels définis du plan
   bleu-vert, par rejet itératif à
   3 écarts-types (cinq passes au plus) ; les pixels non définis prennent ce
   niveau. Seuls les maxima sous le centile 99,99 de l’image sont gardés
   (étoiles non saturées), les plus brillants d’abord ; seuls les 1 200 plus
   brillants (trois fois le nombre maximal d’étoiles mesurées) sont conservés,
   et le critère d’isolement du point 3 ne porte que sur eux. La FWHM (largeur
   à mi-hauteur du profil lumineux d’une étoile, en pixels) règle les tailles
   qui suivent. Le lissage gaussien (écart-type σ = max(0,5 px, s), avec
   s = FWHM / 2,3548) et le voisinage du maximum (côté 2 × ⌈FWHM⌉ + 1)
   suivent la FWHM. Le seuil sur l’image lissée vaut 15 × a écarts-types du
   fond, avec a = s² / (s² + σ²), atténuation du pic d’une étoile gaussienne
   d’écart-type s par ce lissage (a = ½ quand σ = s).
2. FWHM des 50 plus brillantes, déduite de l’aire au-dessus de la
   demi-hauteur (`2 √(aire / π)`), dans une fenêtre de demi-largeur
   `max(4, ⌈2 × FWHM⌉)` ; médiane des étoiles. L’estimation part de 3 px et
   est répétée, détection comprise, jusqu’à varier de moins de 5 % (cinq
   passes au plus) ; si une passe ne trouve plus d’étoile, la dernière
   estimation est gardée. Cette mesure, quantifiée au pixel, ne dépend ni
   des ailes des étoiles ni du bruit loin d’elles. Pour une étoile gaussienne,
   elle donne la FWHM, à la quantification près ; pour un profil à ailes étendues, elle est plus petite
   que la FWHM déduite des moments d’ordre 2 (2,3548 × écart-type du profil),
   que les ailes augmentent.
3. Centroïde itératif (trois passes) dans chaque plan séparément, sur une
   fenêtre carrée de demi-côté r = `max(3, ⌈1,5 × FWHM⌉)` centrée sur
   l’estimation précédente. Chaque pixel y est pondéré par son excès sur le
   fond local, la médiane d’un carré de demi-côté 2 r de même centre ; un
   excès négatif compte pour zéro. Sont écartées : les étoiles plus proches
   que 3 r d’une autre étoile détectée, celles à moins de 2 r du bord, et
   celles dont la pondération est nulle, ou non définie dans le plan rouge
   (pixel non défini dans le carré, par exemple). Les pixels non définis du
   plan bleu-vert ont déjà pris le niveau du fond (point 1) et ne provoquent
   pas de rejet. Au plus 400 étoiles sont
   mesurées, les plus brillantes d’abord.
4. Décalage = médiane des écarts rouge − bleu-vert ; incertitude
   1,2533 × σ / √n, avec σ l’écart absolu médian normalisé.
5. Translation sous-pixel du plan rouge par spline cubique, pixels non
   définis conservés. Plans bleu-verts et WCS inchangés ; le stack est réécrit.

Pas de translation avec moins de 25 étoiles appariées
(`insufficient_stars`), ni si le décalage dépasse la FWHM
(`offset_exceeds_fwhm`, mesure jugée aberrante) : un avertissement est
journalisé et le stack reste tel quel.

## 6. Produits

À côté du stack habituel, `stack_combined.fits` (composite HOO), deux couches
monochromes portent le nom de leur composante, caractères non
alphanumériques remplacés par `-` :

```text
01_calibration/[<panneau>/]
  stack_combined.fits          # composite : R = rouge, G = B = bleu-vert
  stack_combined_Ha.fits       # plan rouge (ha-oiii)
  stack_combined_OIII.fits     # plan bleu-vert
  stack_combined.drizzle.json  # rapport, avec rgb_extraction
```

Pour `ha-oiii-hbeta`, la couche bleu-verte est `stack_combined_OIII-Hb.fits`.
Le composite suit la chaîne : mosaïque, puis
[photométrie sans SPCC](../../../postProcess/photometry.md#composite-rgb-des-filtres-etroits)
et rendu. En mosaïque, seuls les composites des panneaux sont assemblés ; les
couches restent par panneau.

| Mot-clé | Écrit dans | Contenu |
|---|---|---|
| `FILTER` | poses `hoo_` | `HOO` : désactive SPCC/PCC en photométrie |
| `COMP_R`, `COMP_G`, `COMP_B` | poses `hoo_` | composante de chaque plan |
| `RGBGRID` | poses `hoo_` | `full` ou `half` |
| `RPHOTO_Y`, `RPHOTO_X` | poses `hoo_` | position du photosite R |
| `BGSITES` | poses `hoo_` | photosites mesurés de la composante bleu-verte : `G` |
| `RALIGN_Y`, `RALIGN_X` | composite, puis couches | translation appliquée au plan rouge (px) |
| `FILTER` | couches | nom de la composante |
| `COMPMIX` | couches | vrai pour une composante mélangée |

L’en-tête du composite est celui que Siril produit à l’empilement des poses
`hoo_` ; la photométrie y lit `FILTER` et `COMP_*`. La présence de
`FILTER = HOO` dans le composite a été constatée sur l’essai réel ; celle des
autres mots-clés des poses n’a pas été vérifiée.

Le rapport `stack_combined.drizzle.json` contient `rgb_extraction` : filtre,
profil, composantes, composantes mélangées, grille, nombre de poses composées,
`red_interpolated`, `blue_green_sites` (`G`), `red_alignment` (statut, nombre
d’étoiles, FWHM, décalage, incertitude, dispersion, `applied`, `reason`) et
chemins des couches. Les réglages du stack
(`settings.multiband_filter`) contiennent la version de la composition
(`composition`, 8 actuellement) : un changement de recalage, de mesure du
décalage ou de source de la composante bleu-verte invalide les stacks R/GB en
cache.

## 7. Erreurs

L’empilement échoue : le rapport `stack_combined.drizzle.json` passe à
`failed`, avec la raison dans `extraction_error`. Une session d’une seule pose
avant l’empilement fait exception : aucun rapport n’est écrit (paragraphe 1).

| `extraction_error` | Cause |
|---|---|
| `not_native_cfa` | poses déjà dématricées ou sans motif de Bayer |
| `single_exposure` | une seule pose restante (paragraphe 1) |
| `siril_extraction_failed` | échec de Siril à l’étape `04_rgb_extraction` |
| `siril_registration_failed` | échec de Siril à l’étape `04_hoo_registration` |
| message de la composition | extractions incomplètes ou non appariées, tailles des composantes incompatibles, motif de Bayer inexploitable |

Un échec du contrôle géométrique, de l’application de l’alignement ou de
l’empilement suit le cas général, sans `extraction_error`.

Après l’empilement, une erreur de lecture, d’écriture ou de données pendant le
réalignement du plan rouge ou la séparation des couches (par exemple un stack
qui n’a pas trois plans) fait aussi échouer l’empilement : le rapport passe à
`failed`, `extraction_error` contient le message de l’erreur et le journal
indique « Couches R/GB impossibles ». Le composite déjà écrit, éventuellement
réaligné, n’est pas transmis à la suite du traitement. Un réalignement
simplement refusé (`insufficient_stars`, `offset_exceeds_fwhm`, paragraphe 5)
n’est pas une erreur.

## 8. Limites et validation

- Les composantes ne sont pas des séparations spectrales exactes, et leur
  rapport d’intensité n’est pas étalonné.
- Sans Drizzle, la composante rouge est interpolée ; sa résolution reste celle
  des photosites R.
- Le réalignement est une translation unique pour tout le stack : un
  décalage qui varie dans le champ (chromatisme latéral, dispersion
  différente selon la hauteur) n’est pas corrigé.
- Avec Drizzle, la composante bleu-verte est lissée puis décimée sur la
  grille des photosites R : elle perd une partie de sa résolution propre.
- La composante bleu-verte n’utilise pas les photosites B : un
  tiers des sites qui reçoivent cette bande est ignoré. Dans une pose, sur
  la grille pleine, les sites B et R interpolés sont des moyennes de 4 G.
  À l’intérieur de l’image, si ces 4 G ont des bruits indépendants de même
  variance, l’écart-type de bruit des sites interpolés vaut la moitié de
  celui des G ; au bord, le prolongement par réflexion compte deux fois un
  même voisin G et ce rapport passe à √6 / 4 ≈ 0,61 (√2 / 2 ≈ 0,71 dans un
  coin). Ce bruit est corrélé entre sites voisins : le bruit n’est pas uniforme dans la cellule 2×2. La composition
  ne l’égalise pas. Dans le stack, l’alignement déplace
  chaque pose de son propre décalage et l’interpolation mélange des sites
  voisins : un même pixel du stack reçoit des sites de positions différentes
  dans la cellule. L’écart est d’autant mieux réparti que les décalages des
  poses couvrent les positions de la cellule ; il n’est pas annulé si les
  poses ne sont pas décalées entre elles. Résultat mesuré :
  [validation de SPEC-002](../../../../specifications/SPEC-002_FILTRES_MULTIBANDES.md#validation).
- Les seuils du réalignement (15 écarts-types, 25 étoiles, point de départ de
  la FWHM à 3 px) sont des choix de mise en œuvre, non validés sur d’autres
  instruments. Les tailles des fenêtres suivent la FWHM mesurée.
- La branche Drizzle (grille des photosites R, lissage binomial, Drizzle ×2)
  n’a pas été exercée sur données réelles ; seule la branche sans Drizzle
  l’a été.
- Seul le profil `ha-oiii` a été essayé sur données réelles ; voir
  [les résultats et ce qui reste à vérifier](../../../../specifications/SPEC-002_FILTRES_MULTIBANDES.md#etat-de-mise-en-oeuvre).
