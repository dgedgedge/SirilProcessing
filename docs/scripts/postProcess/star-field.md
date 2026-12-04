# Champ stellaire (expérimental)

[postProcess](README.md) › [AutoGHS](auto-ghs.md) › Champ stellaire

**Mode expérimental.** Ses seuils proviennent d’un seul lot de neuf cibles et
son rendu n’a été contrôlé que sur un amas globulaire (voir
[validité et limites](#validite-et-limites)). Il ne doit pas être considéré
comme validé au-delà de ce cas.

## 1. Rôle

Un amas stellaire sans nébuleuse ni grande galaxie dans le champ n’a pas de
fond diffus à traiter à part. Avec le rendu en couches habituel, StarNet laisse
le cœur non résolu d’un globulaire dans la couche sans étoiles ; la recherche
GHS du fond le traite alors comme une nébulosité. Le mode champ stellaire rend
au contraire l’**image linéaire entière, sans séparation**, par une seule courbe
RGB globale : un point noir commun aux trois canaux, puis une courbe asinh liée
à la luminance. Deux pixels de même couleur donnent le même résultat, où qu’ils
soient.

StarNet est tout de même exécuté : la couche sans étoiles et la couche étoiles
servent à la détection. Le rendu, lui, part de l’image linéaire préparée par
AutoGHS.

| Élément | Module |
|---|---|
| Détection, rendu, diagnostic | [`star_field.py`](../../../lib/star_field.py) : `detect_star_field`, `StarFieldRenderer`, `write_star_field_diagnostic` |
| Choix du mode et publication | [`final_render.py`](../../../lib/final_render.py) : `AutoGHSFinalRenderer.select_star_field`, `render_star_field` |
| Catalogue des objets | [`annotation_catalog.py`](../../../lib/annotation_catalog.py) : OpenNGC livré, avec son type d’objet (`object_type`) |
| Export et couleur finale | [`postprocess.py`](../../../lib/postprocess.py) |

<a id="options"></a>

## 2. Options

Les options appartiennent au rendu AutoGHS. Elles suivent la priorité
**ligne de commande → JSON → défaut**, sont mémorisables avec `-S` et sont
acceptées à l’identique par lightProcess, qui relaie les options de postProcess.

| Option | Défaut | Domaine | Rôle |
|---|---|---|---|
| `--star-field {auto,off,force}` | `auto` | | Choix du mode ([section 3](#choix-du-mode)) |
| `--star-field-max-tail` | `8` | ]0, ∞[ | Queue haute maximale du fond sans étoiles ([§ 4.3](#queue-du-fond)) |
| `--star-field-min-concentration` | `2` | ]0, ∞[ | Concentration minimale des étoiles d’un globulaire ([§ 4.4](#concentration)) |
| `--star-field-sky-level` | `0.10` | ]0, 1] | Médiane maximale de la luminance rendue (ciel) |
| `--star-field-core-contrast` | `0.5` | ]0, 1] | Contraste relatif minimal du cœur rendu, rapporté à celui de l’entrée |
| `--star-field-core-saturation` | `0.05` | ]0, 1] | Fraction maximale du cœur à la saturation |

Les trois dernières options sont des gardes du rendu ([§ 5.3](#gardes)).
Une valeur hors domaine ou non finie arrête AutoGHS par une `ValueError`,
y compris avec `--star-field off`, car les options sont résolues avant le choix.

Le rendu reprend aussi des réglages de la couche étoiles :
`--star-ceiling` (0,85), `--star-channel-ceiling` (1),
`--star-asinh-max-widening` (1,3), `--star-asinh-bright-max-widening` (2), ainsi
que `--ghs-color-mode` (`human`). Ils sont décrits avec
[la courbe asinh simple](star-rendering.md#courbe-asinh-simple) et
[le seuil par canal](star-rendering.md#seuil-par-canal).

<a id="choix-du-mode"></a>

## 3. Choix du mode

| Mode | Comportement |
|---|---|
| `auto` | Rendu champ stellaire si la détection retient le champ, sinon rendu en couches. Une détection en échec (`ValueError`, `RuntimeError`, `OSError`) garde le rendu en couches et consigne le motif. |
| `off` | Toujours le rendu en couches ; la détection n’est pas calculée. |
| `force` | Toujours le rendu champ stellaire. La détection est calculée pour information ; son échec par exception arrête AutoGHS. |

Le journal indique le mode, le rendu choisi et les motifs de refus. Le rapport
`autoghs.json` publie la détection sous `star_field`, avec `mode`, `selected`,
`eligible` et `reasons`, et indique `render_mode` : `star_field` ou `layers`.

## 4. Détection

### 4.1. Objets du champ

Les objets OpenNGC sont projetés par le WCS céleste de l’en-tête. Un objet
**touche le champ** si sa distance au centre de l’image ne dépasse pas la
demi-diagonale plus son demi-grand axe. Son **empreinte** est un disque de
rayon 1,5 × demi-grand axe catalogue, converti en pixels par l’échelle du WCS.

L’**objet principal** est choisi parmi les objets dont le centre tombe dans
l’image : d’abord un objet Messier, puis le plus grand, puis le plus proche du
centre.

### 4.2. Critères

Tous les critères sont requis. Une mesure indisponible fait échouer son
critère.

1. L’objet principal est un amas globulaire (`GCl`) ou ouvert (`OCl`). Sans WCS
   céleste, le motif est « WCS indisponible » ; sans objet catalogué au centre
   dans l’image, le champ est refusé.
2. Aucune nébuleuse (`RfN`, `EmN`, `HII`, `PN`, `SNR`, `Cl+N`, `Neb`, `DrkN`)
   ne touche le champ, ni aucune galaxie (`G`, `GPair`, `GTrpl`, `GGroup`) d’au
   moins 3′ de grand axe.
3. La queue du fond sans étoiles reste **≤ `--star-field-max-tail`** (8).
   Elle n’est mesurée que si les deux premiers critères sont remplis.
4. Pour un globulaire seulement, la concentration des étoiles est
   **≥ `--star-field-min-concentration`** (2). Ce critère n’est pas appliqué
   aux amas ouverts.

<a id="queue-du-fond"></a>

### 4.3. Queue du fond sans étoiles

La mesure porte sur la moyenne RGB de la couche sans étoiles, privée de 5 % de
chaque bord, puis moyennée par blocs de 16 × 16 pixels. Les blocs nuls
(≤ 10⁻⁶, hors couverture) sont écartés. Si l’objet principal est un amas, les
blocs dont le centre est dans son empreinte sont aussi écartés, pour que son
cœur non résolu ne compte pas comme une structure, sauf s’il reste alors moins
de 50 blocs.

```text
queue = (P99 − médiane) / (1,4826 × MAD)
```

sur les blocs retenus. Il faut au moins 50 blocs et une dispersion non nulle.
Un ciel de bruit gaussien donne environ 2,3 ; une galaxie ou une nébuleuse
forme une queue de plusieurs dizaines. La mesure ne dépend ni du niveau moyen
ni du piédestal du ciel.

<a id="concentration"></a>

### 4.4. Concentration des étoiles

Les pics stellaires de la couche étoiles sont comptés sur une grille dont le
pas vaut `ceil(plus grand côté / 192)` pixels, puis lissés par un filtre
gaussien de 2 cellules. La concentration est le rapport entre la densité
moyenne sur l’empreinte de l’objet principal et la densité moyenne hors des
empreintes de tous les objets d’au moins 1′ dont le centre est dans l’image.
La moyenne, plutôt que la médiane, reste significative dans un champ
clairsemé où la plupart des cellules sont vides. La mesure est indisponible
sans empreinte, sans champ extérieur ou si la densité extérieure est nulle.

## 5. Rendu

### 5.1. Point noir commun

Sur la luminance de l’image linéaire (proxy Rec.709 en mode `human`, moyenne
RGB en mode `even`), le point noir vaut

```text
b = max(0, médiane − 2,8 σ)    avec σ = 1,4826 × MAD
```

et chaque canal devient `clip((x − b) / (1 − b), 0, 1)`. La même valeur `b`
s’applique aux trois canaux.

### 5.2. Courbe asinh globale

La courbe est l’asinh liée à la luminance de la couche étoiles, sans
renforcement des faibles niveaux : la luminance rendue reste sous
`--star-ceiling`, et RGBBlend ne ramène un canal qu’à `--star-channel-ceiling`.
Le rendu ne comporte ni masque ni réglage local (`spatially_varying: false`).

La force est cherchée comme pour la couche étoiles : forces de 10 à 50 000
essayées jusqu’au premier refus, deux moyennes géométriques pour affiner la
limite, division par deux jusqu’à 1 si la force 10 est déjà refusée. Voir
[la courbe asinh simple](star-rendering.md#courbe-asinh-simple) ; le
motif d’arrêt `stop_reason` reprend les mêmes valeurs.

<a id="gardes"></a>

### 5.3. Gardes

Un essai est admis si toutes les gardes mesurables sont respectées ; une garde
non mesurable ne le refuse pas.

| Garde | Condition |
|---|---|
| Élargissement des étoiles faibles et moyennes | ≤ `--star-asinh-max-widening`, mesure `VisibleStarWidening` de la couche étoiles, sur l’image après point noir |
| Élargissement des étoiles brillantes | ≤ `--star-asinh-bright-max-widening` |
| Ciel | médiane de la luminance rendue ≤ `--star-field-sky-level` |
| Contraste du cœur | contraste rendu ≥ `--star-field-core-contrast` × contraste d’entrée |
| Saturation du cœur | fraction du cœur de luminance ≥ 0,98 × `--star-ceiling` ≤ `--star-field-core-saturation` |

Le **cœur** est un disque centré sur la position catalogue de l’objet
principal, de rayon max(8 px, 0,3 × demi-grand axe). Son contraste relatif vaut
(P95 − P20) / P95 de la luminance ; le contraste d’entrée est mesuré après le
point noir, avant la courbe. Sans objet principal de dimension cataloguée,
par exemple en mode `force` sans WCS, les deux gardes du cœur ne sont pas
appliquées.

Contrairement à la couche étoiles, il n’y a ni repli sur la FWHM axiale
quand les groupes faible et moyen manquent d’étoiles visibles, ni garde du fond
de couche à 0,003 : la garde de ciel la remplace.

Si aucun essai n’est admis, la force 1 est retenue avec `limit_met: false`.
Le statut d’AutoGHS devient alors `TARGETS_NOT_REACHED`, avec
`unmet_targets: ["star_field_guards"]` ; sinon il vaut `SUCCESS`.

## 6. Sorties

```text
06_autoghs/
  autoghs.json
  render.fits, render.jpg     # copie du rendu, rafraîchie à chaque export
  01_separation/              # separation.json et separation_work/
  03_star_field/
    <image>_render_star_field.fits
    <image>_render_star_field.jpg
    <image>_star_field_diagnostic.png
    star_field.json
```

`03_ghs_stars/`, `03_ghs_starless/` et `04_recomposition/`, créés vides au
début de l’étape, sont supprimés dès que le champ stellaire est retenu. À la relance, la
réinitialisation de l’étape nettoie aussi `03_star_field/`.

| Fichier | Contenu |
|---|---|
| `<image>_render_star_field.fits` | Rendu RGB non linéaire, `SPNLIN=True`, `SPROLE=WITHSTARS` ; relu et contrôlé après écriture |
| `<image>_render_star_field.jpg` | Export JPEG du rendu, comme les [autres rendus](render-exports.md) |
| `<image>_star_field_diagnostic.png` | Trois panneaux : cœur d’entrée (même point noir, aperçu asinh de force 10), cœur rendu, champ entier réduit ; sous les images, point noir, gardes et ligne de chaque essai. Orientation de l’affichage natif Siril |
| `star_field.json` | Rapport du rendu : méthode, point noir, force, plafonds, gardes, cœur, essais, `limit_met`, `stop_reason`, visibilité des pics, écrêtage avant/après, dérive de couleur, chemins des sorties |

Dans `autoghs.json`, `star_field` réunit la détection et le rapport de rendu
(`star_field.render`) ; `output_image` et `output_jpeg` désignent le rendu
champ stellaire, `histogram_path` et `histogram_paths.star_field` le
diagnostic, et `stars` est vide. Le résultat final publié (`<objet>.fits` et
son JPEG) est la copie de ce rendu, puis l’[annotation](annotations.md)
s’applique comme d’habitude. Le rapport HTML présente le dossier sous le titre
« Rendu champ stellaire ».

## 7. Absence de couleur finale

La [couleur finale](final-color.md) exige les couches sans étoiles et étoiles :
elle n’est pas appliquée à un rendu champ stellaire. Lorsqu’elle est active
(par défaut, avec `--enable-final-color` ou `--autoghs-only`), le journal
l’indique (« Couleur finale non appliquée : rendu champ stellaire sans
couches ») et le rendu est publié tel quel. Une reprise `--color-only` après un
rendu champ stellaire échoue : sans couches référencées dans le rapport
précédent, elle s’arrête sur « Reprise couleur : couches GHS et étoiles non
référencées » si le statut est `SUCCESS`, ou « aucun rendu AutoGHS réussi
disponible » si les cibles ne sont pas atteintes. Dans l’arborescence numérotée, `render.fits` et `render.jpg` sont
recopiés à chaque export, pour ne pas laisser la copie d’un traitement
précédent en couches.

<a id="validite-et-limites"></a>

## 8. Validité et limites

- Les seuils par défaut proviennent des mesures d’un **seul lot de neuf
  cibles**. Seul M30, un amas globulaire, y a été retenu, avec une queue de
  2,55 et une concentration de 3,8 ; les autres cibles avaient une queue d’au
  moins 23 ou étaient refusées par le catalogue. Le critère des amas ouverts n’a
  pas été éprouvé sur des données réelles.
- Le rendu n’a été vérifié que sur M30, par une relance `--autoghs-only` :
  force retenue 707, ciel 0,066, force limitée par la garde de contraste du
  cœur. Aucune autre cible ne confirme les gardes.
- La détection dépend d’un WCS valide et du catalogue OpenNGC livré. Une
  nébulosité ou une galaxie absente du catalogue n’est repérée que par la queue
  du fond.
- StarNet reste exécuté pour la détection, y compris quand son résultat n’est
  pas utilisé pour le rendu.
- Le FITS rendu est une image de présentation non linéaire, impropre aux
  mesures de flux.
- `tests/test_star_field.py` contrôle sur des données synthétiques le
  catalogue, la projection, les refus, la queue, la concentration, l’unicité
  de la courbe, les gardes de ciel et de cœur, le domaine des options, le choix
  du mode, la publication et la copie du rendu. Ces tests ne valident pas la
  qualité visuelle sur des images réelles.
