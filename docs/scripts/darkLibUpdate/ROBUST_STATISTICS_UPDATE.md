# Validation des darks : statistiques robustes

[Documentation](../../README.md) › [darkLibUpdate](README.md)

La validation écarte les darks pris capot ouvert ou éclairés par une fuite de
lumière. Elle n'est effectuée que pour les groupes dont le master doit être mis
à jour ([déclenchement](VALIDATION_OPTIMIZATION.md)) et se désactive avec
`--no-validate-darks`. Chaque dark est analysé par
`FitsInfo.analyze_image_statistics()` (`lib/fits_info.py`), puis soumis aux
tests de `FitsInfo.is_valid_dark()`, dans l'ordre ; le premier échec rejette le
fichier, avec sa raison, dans le journal et le [rapport](RAPPORT_OPTIMISE.md).

## 1. Statistiques calculées

Sur toutes les données du HDU principal, converties en float64 : médiane, moyenne, écart-type, minimum,
maximum, percentiles 10, 25, 75, 90, 95 et 99, MAD (écart absolu médian, en
ADU) et IQR. S'y ajoutent :

- `hot_pixels_percent_std` : pourcentage de pixels au-dessus de
  `moyenne + 3 × écart-type` ;
- les mesures d'uniformité du fond décrites au § 3 (`pixel_noise`,
  `background_spread`, `background_variation`, `background_sampling`).

## 2. Tests appliqués

| Test | Rejet si | Option | Défaut | Détecte |
|---|---|---|---|---|
| 1. Médiane | médiane > seuil (ADU) ; médiane − médiane du master bias > seuil si un master bias compatible est connu | `--max-median-adu` | 200 | lumière résiduelle |
| 2. Pixels chauds | `hot_pixels_percent_std` > seuil (%) | `--max-hot-pixels-percent` | 1,0 | étoiles, lumière |
| 3. Fond non uniforme | `background_variation` > seuil + `background_sampling` | `--max-background-variation` | 0,5 | fuite de lumière, gradient |

<a id="mediane-au-dessus-du-bias"></a>

**Médiane au-dessus du bias.** Le test 1 est absolu dans la bibliothèque de
`darkLibUpdate`, qui ne gère pas de bias. Pour les master darks compilés par
`lightProcess` depuis les dossiers `dark/` d'une session, d'un panneau ou de
l'objet ([calibration par niveau](../lightProcess/SESSIONS.md#calibration-par-niveau)),
les master bias sont construits d'abord. Si un master bias compatible existe au
niveau des darks ou au-dessus (même caméra et binning, gain arrondi à une unité
près, même offset s'il est présent des deux côtés), le seuil porte sur
`médiane(dark) − médiane(master bias)`, c'est-à-dire sur le seul courant
d'obscurité. Le piédestal d'offset dépasse à lui seul 200 ADU sur certaines
caméras. Le master bias retenu est le premier compatible, du niveau des darks
vers l'objet ; sa médiane est ramenée à l'échelle 0–65535 s'il est enregistré
en flottants normalisés, et le journal l'indique :
`Médiane des darks contrôlée au-dessus du master bias <chemin> (<médiane> ADU)`.
Sans master bias compatible, le test reste absolu.

Ces trois options n'ont pas d'équivalent court ; elles sont sauvegardées avec
`-S` comme les autres réglages ([configuration persistante](VALIDATION_CONFIG_GUIDE.md)).

Messages de rejet :

```text
Median too high: <médiane> > <seuil> ADU (probable light leak)
Median too high above bias: <médiane> - <médiane bias> = <écart> > <seuil> ADU (probable light leak)
Too many hot pixels: <pourcentage>% > <seuil>% (probable stars/light)
Non-uniform background: block median spread <écart> ADU = <variation> × pixel noise (<bruit> ADU) > <limite> (light leak or gradient)
```

## 3. Uniformité du fond

Le premier plan de l'image est découpé en une grille fixe de **16 × 16 blocs**,
quelle que soit sa taille ; les lignes et colonnes au-delà d'un multiple de 16
blocs sont ignorées. Pour `n` pixels par bloc :

```text
background_spread    = p95 − p5 des 256 médianes de blocs           (ADU)
pixel_noise          = 1,4826 × MAD                                  (ADU)
background_variation = max(background_spread − pas, 0) / max(pixel_noise, pas)
background_sampling  = 3,29 × 1,2533 / √n  ≈ 4,12 / √n
```

Le pas de quantification est le plus petit écart entre niveaux distincts d'un
pixel sur quatre dans chaque direction (1 si un seul niveau) ; il évite une
division par zéro sur un dark de MAD nulle. Une médiane de bloc est arrondie à
ce pas : un pas d'écart peut venir du seul arrondi et est retiré. Sans ce
retrait, un dark uniforme dont le bruit ne vaut que quelques pas (faible gain,
pose courte) atteindrait 0,674 et serait rejeté. `background_sampling` est l'écart
p95 − p5 attendu du seul bruit pour des blocs de cette taille : il est ajouté
au seuil et devient négligeable sur une image complète (≈ 0,027 pour un capteur
de 2 000 × 3 000 pixels). Une image de moins de 16 pixels de côté donne une
variation nulle.

Le rapport compare un écart à grande échelle au bruit des pixels : il ne dépend
ni du gain, ni de l'offset, ni du niveau du fond. Les anciens tests MAD/médiane
(> 0,15) et `(p90 − p10)/médiane` (> 0,4) rejetaient au contraire tout dark de
gain élevé, dont le bruit est grand devant le niveau de fond (gain 400 : MAD
48 ADU pour une médiane de 184 ADU, fond pourtant uniforme). Leurs options
n'existent plus ; leurs valeurs restées dans une configuration sauvegardée
(`min_median_for_tests`, `max_mad_factor`, `max_central_dispersion`) sont
ignorées sans erreur.

## 4. Valeurs observées

- Essai synthétique, 2 000 × 3 000 pixels, bruit gaussien d'écart-type 71 ADU
  autour de 184 ADU : variation ≈ 0 (≤ 0,014 selon le tirage ; accepté, limite 0,527) ; même image avec
  une rampe horizontale de 150 ADU : variation 1,63 (rejeté).
- Dark uniforme de bruit 0,6 à 2 ADU autour de 101 ADU : variation 0 (0,674
  avant le retrait d'un pas).

## 5. Limites

- Un dark écrêté à zéro (offset trop bas : médiane 0, MAD 0) n'est détecté ni
  par le test 1 ni par le test 3 ; sa variation vaut 0. Ce défaut est à
  repérer à l'acquisition.
- Le test 2 suppose une distribution proche de la normale ; un capteur très
  riche en pixels chauds peut demander un seuil plus haut.
- Seul le premier plan d'un FITS à plusieurs plans est examiné par le test 3.
- Le retrait d'un pas de quantification réduit la sensibilité quand le bruit ne
  vaut que quelques pas : le seuil effectif monte d'un pas rapporté au bruit.
  Sur un dark de bruit ≈ 1 pas, une fuite de 1,5 ADU donne 0,34 et est acceptée
  (1,01 et rejetée sans ce retrait).

## 6. Utilisation

```bash
# Validation (active par défaut) et rapport détaillé
python3 bin/darkLibUpdate.py -i /path/to/darks -R

# Seuil d'uniformité plus strict
python3 bin/darkLibUpdate.py -i /path/to/darks --max-background-variation 0.3
```

Les tests unitaires correspondants sont dans `tests/test_fits_info.py` et
`tests/test_darkprocess.py`.
