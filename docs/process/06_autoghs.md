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

Quand la couleur finale est active, `render.fits` et `render.jpg` conservent à la
racine de l’étape le rendu obtenu avant le renforcement des couleurs. Ils
reprennent aussi le rendu champ stellaire, qui ne reçoit pas de couleur finale.

## 2. Déroulement

```mermaid
flowchart TD
    A["Image linéaire avec étoiles"] --> B["01_separation<br/>StarNet"]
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

### 2.1. 01_separation — fond et étoiles

Si des valeurs sortent de l’intervalle [0, 1], une copie de rendu est ramenée
dans cet intervalle, avec la même transformation pour les trois couleurs. StarNet
produit ensuite le fond sans étoiles ; la différence donne les étoiles. Là où
StarNet a rendu le fond plus lumineux que l’original, le fond est ramené à
l’original. La somme des deux couches redonne ainsi l’image séparée.

Référence : [séparation](../scripts/postProcess/star-rendering.md).

### 2.2. 03_ghs_stars — étirement des étoiles

Une **seule courbe** s’applique à toute la couche : deux pixels de même couleur
donnent le même résultat, où qu’ils soient. Aucun traitement local, débruitage ou
renforcement par étoile n’a lieu. Les paramètres de la courbe sont choisis pour
rendre assez d’étoiles visibles sans trop les élargir. L’objectif de visibilité
est un guide ; s’il n’est pas atteint, il est signalé sans faire échouer le rendu.

Références : [courbe stellaire](../scripts/postProcess/stellar-selection.md),
[visibilité](../scripts/postProcess/stellar-appearance.md).

<a id="fond"></a>

### 2.3. 03_ghs_starless — étirement du fond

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

`histogram_trials/` contient les histogrammes des essais et leur galerie ;
`starless_zones.png` montre les zones de mesure.
Références : [moteur GHS](../scripts/postProcess/auto-ghs-algorithm.md),
[présentation protégée](../scripts/postProcess/ghs-highlight-protection.md),
[forme de l’histogramme](../scripts/postProcess/ghs-histogram-shape.md),
[point noir](../scripts/postProcess/ghs-blackpoint.md),
[structures faibles](../scripts/postProcess/ghs-weak-structures.md).

### 2.4. 04_recomposition — réunion des couches

Les étoiles sont ajoutées au fond par une fusion « screen », qui garde le résultat
dans [0, 1]. Une petite marge est réservée sur le fond. La couleur et la largeur
des étoiles sont contrôlées après la fusion.

Référence : [recomposition](../scripts/postProcess/star-rendering.md#deux-recompositions-screen-contrôlées).

### 2.5. 03_star_field — champ stellaire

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
