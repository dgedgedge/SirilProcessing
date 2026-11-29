# Recadrage du stack à la zone couverte

[Documentation](../../../../README.md) › [lightProcess](../../README.md) › [Filtrage](../README.md) › [Stacking](README.md)

Étape du processus : [01 — calibration](../../../../process/01_calibration.md).

## 1. Rôle

Après l’empilement final, `lib/stack_coverage.py` (`StackCoverageCropper`)
recadre le stack au rectangle couvert par **toutes** les poses empilées.
Le bandeau du journal est
`Stacking — Recadrage à la zone couverte par toutes les poses`. L’étape a lieu
avant la [résolution astrométrique du stack final](ASTROMETRY.md), qui porte
donc sur l’image recadrée. Elle n’a pas d’option et ne concerne pas le
[parcours d’une pose unique](SINGLE_EXPOSURE.md), qui ne rééchantillonne rien.

## 2. Pourquoi ce recadrage

`seqapplyreg -framing=min` recadre les poses sur leur champ commun d’après
leurs transformations projectives. Lorsque l’[astrométrie des poses
sélectionnées](ASTROMETRY.md) réussit, Siril applique aussi la correction des
distorsions (SIP), que ce cadrage ne prend pas en compte. Des bords de 1 à
3 pixels restent alors vides (valeur 0) dans une partie des poses.

Dans le stack, ces bords deviennent des lignes et colonnes vides ou couvertes
par une partie seulement des poses, souvent biaisées. Les traitements suivants
les prennent pour du signal : l’extraction du gradient comble les zéros,
StarNet les transforme, et une ligne de bord trop lumineuse peut servir de
graine aux [mesures de structures faibles](../../../postProcess/ghs-weak-structures.md).

## 3. Algorithme

1. Les poses incluses de la séquence alignée finale (`r_<séquence>.seq`) sont
   lues une fois par fichier réel. Les doublons de pondération sont des liens
   vers la même pose et ne sont pas relus ; les poses exclues sont ignorées.
2. Dans chaque pose, un pixel est **vide** s’il vaut 0 sur tous ses canaux,
   ou s’il n’est pas fini. Seules des bandes de bord sont lues (mémoire
   projetée) : au plus 128 pixels, et au plus le quart de la dimension.
3. Pour chaque position le long de chaque bord, la **profondeur** est le
   nombre de pixels vides contigus depuis ce bord. Les profondeurs sont
   combinées par maximum sur toutes les poses. Un trou isolé à l’intérieur
   d’une pose n’est pas contigu au bord et n’entraîne aucun recadrage.
4. Le rectangle rétrécit d’un pixel à la fois. Chaque pas avance le côté dont
   la plus grande part des positions, entre les deux côtés voisins, est encore
   vide. Une colonne vide près d’un coin est ainsi retirée par le côté
   latéral, sans approfondir tout le bord haut ou bas. Le rétrécissement
   s’arrête quand plus aucune position du rectangle n’est vide.
5. Chaque côté réellement vide reçoit une **marge de 4 pixels**. Elle
   correspond au rayon du noyau Lanczos-4, interpolation par défaut de Siril
   pour l’application des alignements (le journal de Siril ne l’indique pas) :
   à moins de 4 pixels d’une zone vide, les valeurs interpolées combinent
   des zéros. Un côté sans pixel vide n’est pas recadré.
6. Le stack est découpé et remplacé atomiquement. `CRPIX1` et `CRPIX2` sont
   diminués des colonnes et lignes retirées au début ; les coefficients SIP,
   relatifs à `CRPIX`, restent valides. Les extensions FITS (profil ICC, par
   exemple) sont conservées sans découpe. Si l’écriture ou le remplacement
   échoue, le fichier temporaire est supprimé et le stack reste intact. Sans
   pixel vide, le fichier n’est pas réécrit.

Les côtés sont nommés dans l’ordre des données FITS : `first_row` est la
ligne 0 du tableau, quel que soit `ROWORDER` ou l’orientation d’affichage.

## 4. Rapport et erreurs

Le rapport `<stack>.drizzle.json` contient `coverage_crop` :

| Champ | Contenu |
|---|---|
| `status` | `cropped`, `unchanged` ou `failed` |
| `frame_count` | Nombre de poses réelles lues |
| `input_shape`, `output_shape` | Dimensions (lignes, colonnes) avant et après |
| `empty_border_depth` | Profondeur vide retenue par côté, sans marge |
| `removed_pixels` | Pixels retirés par côté, marge comprise |
| `interpolation_margin`, `band_limit` | Marge (4 px) et largeur maximale de bande (128 px) |
| `error` | Message, seulement si `status` vaut `failed` |

Le recadrage échoue si les poses et le stack n’ont pas la même géométrie,
si aucune pose n’est incluse, si une pose est illisible, ou si une zone vide
atteint la bande explorée. Une zone vide aussi profonde ne vient pas d’un
résidu de distorsion : elle est signalée au lieu d’être recadrée à l’aveugle.
L’échec est écrit en avertissement dans le journal et dans `coverage_crop` ;
le stack de Siril est alors conservé sans recadrage et la suite continue.

## 5. Coût et limites

Les bandes de bord sont lues sans charger les poses entières. Sur M33
(164 poses RGB de 2622 × 2691 pixels), la mesure a pris 1,9 s.

Le critère « pixel nul sur tous les canaux » suit la convention de Siril pour
les zones hors champ. Un pixel légitimement nul sur tous ses canaux le long
d’un bord serait traité comme vide. Sur 30 poses synthétiques de 600 × 800
pixels avec 0,01 à 1 % de zéros isolés par canal, le recadrage retire ainsi
jusqu’à 6 pixels par côté en monochrome (marge comprise) et aucun en RGB. Les lignes couvertes par toutes les poses
mais biaisées pour une autre raison (vignetage, ampglow) ne sont pas
détectées : ce n’est pas un recadrage photométrique.

## 6. Vérifications

```bash
.venv/bin/python -m pytest -q tests/test_stack_coverage.py tests/test_drizzle.py
```

Les tests couvrent l’union des bords de plusieurs poses, une ligne vide sur
une partie seulement, un trou intérieur ignoré, un coin en biseau, une colonne
vide le long d’un coin, les images monochromes et les NaN, les poses exclues
et les doublons, les géométries incohérentes, la bande dépassée, le décalage
de `CRPIX`, la conservation des extensions, la suppression du fichier temporaire
en cas d’échec et l’intégration dans `run_stack`. Dans ce dernier cas, la
résolution finale reçoit l’image recadrée, et un échec conserve le stack.

Essai réel en lecture seule sur les 164 poses alignées de M33, sur une copie
du stack : retraits de 5, 7, 7 et 6 pixels (première ligne, dernière ligne,
première colonne, dernière colonne). Le stack passe de 2622 × 2691 à
2610 × 2678 pixels, sans aucun zéro restant. Les lignes et colonnes de bord
sont alors au niveau du fond voisin, et la ligne 0 trop lumineuse (×1,37) a
disparu. L’effet sur les étapes suivantes (gradient, StarNet, carte des zones)
n’a pas été mesuré sur un traitement complet.
