# 06_autoghs — de l’image linéaire au rendu visible

[Processus](README.md) · Avant : [05_restoration](05_restoration.md) · Suite : [07_color](07_color.md)

## 1. Rôle

Dans l’image linéaire, les objets faibles sont presque noirs. Cette étape
**étire** les intensités pour les rendre visibles. Le fond et les étoiles sont
séparés, car ils ne supportent pas le même étirement, puis réunis.

| Entrées | Sorties |
|---|---|
| Image RGB linéaire avec étoiles, retenue par 05 | `04_recomposition/…_render_range.fits` et `.jpg` : rendu complet |
| Siril et StarNet | `03_ghs_starless/…_starless_ghs_range.fits` : fond étiré |
| | `03_ghs_stars/…_stars_render.fits` : étoiles étirées |
| | `autoghs.json`, `autoghs.txt` : paramètres, essais et contrôles |
| | `03_star_field/` : rendu sans séparation d’un amas, à la place de 03 et 04 |
| | `00_normalisation/` : copie de rendu normalisée, si elle est nécessaire, et son compte rendu |

Quand la couleur finale est active, `render.fits` et `render.jpg` conservent à la
racine de l’étape le rendu obtenu avant le renforcement des couleurs. Ils
reprennent aussi le rendu champ stellaire, qui ne reçoit pas de couleur finale.

## 2. Déroulement

```mermaid
flowchart TD
    A["Image linéaire avec étoiles"] --> N["00_normalisation<br/>Échelle commune"]
    N --> B["01_separation<br/>StarNet"]
    B --> C["Étoiles linéaires"]
    B --> D["Fond linéaire sans étoiles"]
    C --> E["03_ghs_stars<br/>Une courbe globale"]
    D --> F["03_ghs_starless<br/>Recherche GHS"]
    E --> G["04_recomposition"]
    F --> G
    G --> H["Rendu complet"]
```

Les deux couches portent le même numéro `03` : chacune est étirée à partir de
sa propre image, sans influencer l’autre. Il n’existe pas de répertoire `02` dans
l’organisation actuelle.

### 2.1. 00_normalisation — échelle commune du rendu

Avant la séparation, l’image complète, étoiles comprises, est ramenée à une
échelle fixe : sa plus petite valeur, toutes couleurs confondues, est soustraite,
puis le résultat est divisé par l’écart entre la plus grande et la plus petite.
La valeur la plus basse devient 0, la plus haute 1, sans écrêtage. Le décalage et
le gain sont les mêmes pour les trois couleurs : le gain conserve les rapports
entre couleurs, le décalage déplace le zéro du fond et modifie un peu ceux des
signaux faibles.

Cette étape s’applique toujours, y compris à une image déjà comprise dans
[0, 1] : les étapes suivantes partent ainsi de la même plage, quelle que soit
celle laissée par la restauration. Seule une image constante, ou dont les
extrêmes valent déjà 0 et 1, est transmise telle quelle, sans copie. La copie
normalisée sert au rendu, champ stellaire compris ; le FITS retenu par 05 n’est
pas modifié. Le décalage, le gain et la position des points noir et blanc sont
consignés dans le répertoire.

Référence : [normalisation de l’entrée](../scripts/postProcess/auto-ghs.md#prérequis-et-entrée).

<a id="21-01_separation-fond-et-étoiles"></a>

### 2.2. 01_separation — fond et étoiles

StarNet reçoit l’image normalisée et produit le fond sans étoiles ; la
différence donne les étoiles. Là où
StarNet a rendu le fond plus lumineux que l’original, le fond est ramené à
l’original. La somme des deux couches redonne ainsi l’image séparée.

Référence : [séparation](../scripts/postProcess/star-rendering.md).

<a id="22-03_ghs_stars-étirement-des-étoiles"></a>

### 2.3. 03_ghs_stars — étirement des étoiles

Une **seule courbe** s’applique à toute la couche : deux pixels de même couleur
donnent le même résultat, où qu’ils soient. Aucun traitement local, débruitage ou
renforcement par étoile n’a lieu. Les paramètres de la courbe sont choisis pour
rendre assez d’étoiles visibles sans trop les élargir. L’objectif de visibilité
est un guide ; s’il n’est pas atteint, il est signalé sans faire échouer le rendu.

Références : [courbe stellaire](../scripts/postProcess/stellar-selection.md),
[visibilité](../scripts/postProcess/stellar-appearance.md).

<a id="fond"></a>
<a id="23-03_ghs_starless-étirement-du-fond"></a>

### 2.4. 03_ghs_starless — étirement du fond

Le fond est étiré par une succession de transformations appliquées à toute
l’image, dans cet ordre :

| Phase | But |
|---|---|
| 1. Recherche RANGE | Élargir l’histogramme par plusieurs étirements GHS, avec contrôle du bruit, de l’écrêtage et des bosses |
| 2. Égalisation partielle | Mieux répartir les intensités, sans viser un histogramme plat |
| 3. Expansion linéaire | Utiliser toute la plage disponible, avec le même gain pour les trois couleurs |
| 4. Renforcement chromatique | Facultatif, désactivé par défaut et remplacé par 07 lorsque la couleur est active |
| 5. Présentation protégée | Améliorer la lisibilité du fond en protégeant les nuances brillantes |
| 6. Recherche de forme | Essayer plusieurs suites de courbes et conserver l’allure de l’histogramme |

Un recalage du point noir accompagne les courbes. Les essais sont classés selon
le contraste du signal faible, le bruit, la forme de l’histogramme et la
protection des zones brillantes. La référence de forme est fixée après la
phase 1. Dans ce classement, la visibilité de l’objet n’est qu’un bonus, et
deux rendus, l’un clair, l’autre sombre, peuvent obtenir des scores presque
égaux. Dans le mode par morceaux, utilisé par défaut, la phase 6 vise donc
une visibilité minimale de l’objet détecté (0,75 sur une échelle de 0 à 1).
Si le meilleur essai reste en dessous, la recherche continue depuis cet essai,
sous les mêmes protections, en ne retenant que les courbes qui rendent l’objet
plus visible
([visibilité minimale](../scripts/postProcess/ghs-histogram-shape.md#visibilite-minimale)).
Le mode droite historique ne poursuit pas la recherche sur cet objectif.
Si les objectifs ne sont pas tous atteints, le meilleur essai admissible est
conservé avec le statut `TARGETS_NOT_REACHED`.

Pendant la phase 6, les histogrammes des essais sont d’abord estimés sur un
échantillon de pixels plutôt que sur l’image entière ; les mesures de qualité,
dont la visibilité de l’objet, et les gardes portent sur une grille spatiale
régulière. L’échantillon des histogrammes est stratifié par luminosité : la
plage [0, 1] est découpée en 4096 classes de largeur 1/4096, et chaque classe
fournit au plus 16 pixels ; les pixels quasi nuls (luminosité ≤ 1e-6) forment
une classe à part. Chacun reçoit un poids égal à l’effectif de
sa classe divisé par le nombre de représentants, si bien que les histogrammes
estimés comptent la population entière ; les luminosités rares, comme les
parties brillantes de l’objet, y restent présentes. Dans chaque classe, les
représentants sont ceux de plus petit rang fixe, un nombre calculé à partir de
la seule position du pixel. Si une petite perturbation de l’entrée, par
exemple un écart minime entre deux exécutions de StarNet, fait passer quelques
pixels d’une classe à sa voisine, l’échantillon ne change que si ces pixels
figurent parmi les représentants de leur ancienne ou de leur nouvelle classe.
Cela limite le renouvellement des représentants, sans garantir le même
classement ni le même rendu sous perturbation, car les valeurs des pixels et
les poids des classes peuvent encore changer. À entrée identique, le tirage
est déterministe. Les finalistes sont ensuite vérifiés sur tous les pixels. L’estimation reste approximative pour
chaque canal (rouge, vert, bleu), car la stratification porte sur la seule
luminosité. Cet échantillon sert à la recherche par morceaux, par défaut ; en
mode droite historique, il n’intervient que dans une troisième recherche,
lancée si les deux premières n’atteignent pas les objectifs
([échantillon stratifié](../scripts/postProcess/ghs-quartiles.md#1-objectif-et-place-dans-le-rendu)).

`histogram_trials/` contient les histogrammes des essais et leur galerie ;
`starless_zones.png` montre les zones de mesure.
Références : [moteur GHS](../scripts/postProcess/auto-ghs-algorithm.md),
[présentation protégée](../scripts/postProcess/ghs-highlight-protection.md),
[forme de l’histogramme](../scripts/postProcess/ghs-histogram-shape.md),
[point noir](../scripts/postProcess/ghs-blackpoint.md),
[structures faibles](../scripts/postProcess/ghs-weak-structures.md).

<a id="24-04_recomposition-réunion-des-couches"></a>

### 2.5. 04_recomposition — réunion des couches

Les étoiles sont ajoutées au fond par une fusion « screen », qui garde le résultat
dans [0, 1]. Une petite marge est réservée sur le fond. La couleur et la largeur
des étoiles sont contrôlées après la fusion.

Référence : [recomposition](../scripts/postProcess/star-rendering.md#deux-recompositions-screen-contrôlées).

<a id="25-03_star_field-champ-stellaire"></a>

### 2.6. 03_star_field — champ stellaire

Un amas sans nébuleuse ni grande galaxie n’a pas de fond diffus à étirer à
part. Si le catalogue et les mesures du fond le reconnaissent, ou si l’option
l’impose, l’image entière est rendue **sans séparation** : un point noir commun
aux trois couleurs, puis une seule courbe appliquée à tous les pixels. StarNet
sert alors seulement à la détection ; `03_ghs_stars`, `03_ghs_starless` et
`04_recomposition` ne sont pas produits et l’étape 07 n’applique pas de
couleur. Ses seuils ont été réglés sur un seul lot de cibles, dont un seul amas
globulaire, sur lequel le rendu est resté stable ; les amas ouverts n’ont pas
été éprouvés sur des données réelles.

Référence : [champ stellaire](../scripts/postProcess/star-field.md).

## 3. Échecs et reprises

Un échec de StarNet, d’une courbe ou de la fusion arrête le post-traitement. Les
couches déjà publiées restent disponibles. L’entrée est enregistrée avant le
calcul : `--autoghs-only` peut reprendre ici.

Référence générale : [AutoGHS](../scripts/postProcess/auto-ghs.md).
