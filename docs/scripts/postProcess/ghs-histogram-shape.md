# 1. Profil AutoGHS par morceaux et séries d'histogrammes

[postProcess](README.md) · [AutoGHS](auto-ghs.md) · [Mode droite](ghs-quartiles.md)

Étape du processus : [06 — rendu AutoGHS](../../process/06_autoghs.md).

## 1.1. Mode par défaut

L'option `--ghs-histogram-model piecewise` remplace la recherche d'une droite
unique par une régularisation locale conservant la forme. `piecewise` est
sélectionné par défaut ; `line` conserve la recherche historique sur demande
explicite. Les options suivent CLI > configuration JSON > défauts locaux,
avec sauvegarde uniquement sur demande explicite.

Le [recalage du BP après chaque courbe](ghs-blackpoint.md) précède les mesures
et les tests de conformité. Une préférence `line` ou des seuils plus stricts
déjà sauvegardés gardent leur priorité sur les nouveaux défauts.

La cible de conservation du contraste brillant des populations rares vaut **45 %** de
sa valeur initiale (`--ghs-sparse-highlight-retention 0.45`), avec retour
progressif à la protection normale lorsque la fraction brillante augmente.
Dans la recherche finale, un déficit brillant est pénalisé progressivement ; le cœur
garde sa protection obligatoire, indépendamment de cette adaptation.

Le moteur `ShapeGHSProcessor`, dans `lib.ghs_log_render`, utilise les mêmes
courbes GHS D/B/SP/HP et les mêmes transformations par blocs. Il représente
les populations rares par le sondage stratifié pondéré existant, puis contrôle
ses finalistes sur tous les pixels. Le lissage décrit ci-dessous concerne
les **mesures d'histogramme**, sans filtrer l'image ni remplacer le GHS par
une spline de transformation.

## 1.2. Mesure de l'enveloppe et des morceaux

Le module sans état `lib.ghs_histogram_shape` reçoit 128 classes uniformes
de luminosité sur [0,1]. L'analyse commence à la première classe suivant
le maximum des effectifs lissés `[1,2,1]/4`, et s'arrête au plus à 0,875.
L'épaulement du pic fait partie de la forme étudiée. Le seuil de sortie à
2 % utilisé dans le mode droite ne détermine pas ce départ.

Les classes rares sont regroupées jusqu'à 32 pixels ou quatre classes au
maximum. Un groupe totalisant moins de trois pixels termine le support :
la spline ne relie pas une grande lacune à une queue isolée. Chaque groupe
fournit son centre, sa densité réellement comptée et sa population n.
Aucun pseudo-effectif n'est ajouté aux classes nulles.

Une spline cubique de lissage ajuste `log10(densité)`, avec les poids
`n/(n+16)` et un paramètre de régularisation **fixe pour tous les essais**.
Le poids borné empêche le pic de dicter seul l'ajustement ; les groupes peu
peuplés influencent moins la queue. Le paramètre n'est pas réoptimisé pour
rendre chaque candidat artificiellement plus droit. L'implémentation utilise
[`scipy.interpolate.make_smoothing_spline`](https://docs.scipy.org/doc/scipy/reference/generated/scipy.interpolate.make_smoothing_spline.html),
disponible avec la dépendance SciPy ≥ 1.10 du projet, sur CPU.

L'enveloppe est évaluée sur 61 points, du début du support jusqu'à
**0,8** au plus (`SHAPE_WINDOW_END`) : la forme comparée s'arrête là, alors
que le support, sa couverture et le niveau à 0,8 restent mesurés jusqu'à
0,875. Au-delà de 0,8, les hautes lumières sont gardées par la saturation,
la couleur et la conservation brillante, non par la forme : une contrainte de
forme jusqu'à 0,875 y bloquait des rendus plus lumineux sans déformer le
corps de l'histogramme. Si cette fenêtre laisse moins de 0,1 après le début
du support, l'enveloppe couvre tout le support. Le profil expose la borne
utilisée dans `shape.window_end`. Une programmation dynamique cherche
une couverture complète par **au plus six morceaux contigus**, avec au moins
cinq points par morceau. Les voisins partagent leur extrémité. Chaque
ajustement par moindres carrés doit respecter le RMS local demandé et un
résidu maximal de trois fois cette tolérance. Le nombre de morceaux est
minimisé sous ces conditions ; il n'apporte pas de bonus d'aplatissement.
Une analyse demande au moins huit groupes et vingt classes de support.

Le pic initial possède aussi un contrôle **local**, indépendant de cette
spline globale : les 128 effectifs sont lissés par `[1,2,1]/4`, puis suivis
depuis le sommet jusqu'à la première classe sous **10 %** de sa hauteur.
La remontée maximale depuis un minimum courant est divisée par la hauteur
du sommet. Elle mesure notamment un second mode près du pic, même si la
spline du corps le gomme. `initial_peak` expose la méthode, la fenêtre et
`secondary_rise_fraction`. Les bosses déjà présentes dans la référence
restent admises ; le contrôle porte sur leur aggravation. Son champ
`fall_width` est la **largeur du pic initial** : distance en intensité du
sommet au passage sous 10 % de sa hauteur, interpolée en logarithme entre les
deux classes qui encadrent ce seuil. Elle vaut `null` si les effectifs ne
passent jamais sous ce seuil.

### 1.2.1. Garde obligatoire des modes sombres

Un contrôle indépendant de la spline examine **tout [0 ; 0,25[**, soit les
32 premières classes des 128 classes de mesure. Il ne s’arrête pas lorsque
les effectifs passent sous 10 % du premier pic. Il détecte ainsi une seconde
bosse séparée par un creux profond, même si la spline du corps la gomme.

Après le seul lissage local `[1,2,1]/4`, pour chaque classe i on calcule :

```text
L(i) = maximum des effectifs depuis le début de la fenêtre jusqu’à i
R(i) = maximum des effectifs depuis i jusqu’à la fin de la fenêtre
P = max_i(min(L(i), R(i)) - effectif(i)) / maximum_des_effectifs_de_la_fenêtre
```

`P` mesure la profondeur du creux bordé par deux populations, en fraction
du sommet de la fenêtre. Une distribution monotone ou un simple épaulement
sans creux donne zéro. La normalisation ne dépend pas du nombre de pixels,
et le changement de pic dominant ne neutralise pas le contrôle. Un mode
partiellement visible à la limite droite peut contribuer au diagnostic.

Le candidat est **rejeté si `max(0, P_candidat − P_référence) > 0,02`**.
Cette tolérance additive de 2 points de pourcentage ignore les faibles
fluctuations et admet les bosses natives ; au-delà, une seconde bosse sombre
devient visible sur l'histogramme. La référence reste celle fixée avant égalisation, pas le parent
immédiat : de petites dégradations successives ne réinitialisent pas la garde.
Le seuil est commun à toutes les images et n’impose aucune position de pic.

La garde s’applique à l’égalisation CDF, à la présentation et à la recherche
par morceaux, avec contrôles des finalistes sur tous les pixels. Elle est
**éliminatoire avant classement** : aucun bonus de contraste, de niveau ou
de queue ne compense ce rejet. Les autres pénalités de bosses restent actives.
La plage [0 ; 0,25[ vise le fond sombre ; elle ne garantit pas l’absence de
tout défaut spatial, ni ne contrôle les modes brillants hors de cette plage.

Le profil expose `low_light_modes` ; l’audit comparatif
`low_light_mode_guard` conserve les deux mesures, leur excès, le seuil et
le motif `new low-light histogram mode`. Les encarts annoncent explicitement
le rejet. Une fenêtre de moins de 32 pixels est non mesurable. Les anciens
rapports sans cette mesure restent lisibles, mais ne certifient pas cette
garde et ne sont pas reclassés rétroactivement.

## 1.3. Conservation de la forme

La référence pleine résolution est figée après RANGE, **avant l'égalisation**,
puis transmise à la présentation et à la recherche par morceaux. Chaque
passage est comparé à cette même référence, sans autoriser une succession
de petites dégradations cumulatives entre les phases. Un appel indépendant
sans référence fournie utilise sa propre entrée.

<a id="repli-de-reference"></a>

Si la forme avant égalisation n'est **pas mesurable** alors que l'entrée de
la recherche finale l'est, la recherche finale prend cette entrée comme
référence de forme (rôle `search_entry_fallback`, avec un avertissement dans
le journal). Les mesures sombres de la référence avant égalisation (modes
sombres, pic initial, creux avant le pic) sont conservées lorsqu'elles
existent : le contrôle des bosses nouvelles reste cumulé depuis cette étape.
La forme, elle, ne contrôle alors que les déformations de la recherche finale.
Comme rien ne borne plus l'ouverture depuis l'égalisation, le bonus du niveau
à 0,8 est modéré selon la séparation objet-ciel obtenue (voir
`reference_damping` ci-dessous). Le rapport expose `shape_reference_role`
(`pre_equalization`, `search_entry` ou `search_entry_fallback`) et
`effective_reference_weight`, poids du niveau à 0,8 effectivement appliqué au
rendu retenu.

La comparaison conserve **l’épaulement et les rapports entre pentes**, sans
imposer une conservation de la chute logarithmique globale ni une distance
minimale à l’ancienne enveloppe. Un aplatissement homogène des pentes est libre.

### 1.3.1. Épaulement

Une segmentation de mesure est recalculée sur la décroissance normalisée, avec
une tolérance de 0,02. Elle ne dépend donc pas d’une multiplication commune des
pentes. Parmi les raccords descendants des premiers 60 % du support présentant
un aplatissement d’au moins 15 %, l’épaulement est celui qui débouche sur la
pente la moins forte. Cette définition est une heuristique de mesure.

Un épaulement présent dans la référence doit rester détectable. Son avance
vers la droite ne doit pas dépasser `--ghs-shape-shoulder-advance` : **0,15**
d’intensité par défaut. Un recul n’est pas pénalisé. Une référence sans
épaulement détectable ne permet pas de certifier sa conservation.

Quatre régions égales mesurent le corps après l’épaulement. Une cinquième
mesure le dernier morceau descendant plus raide ; faute d’un tel raccord,
elle occupe les derniers 20 % du support. Les pentes sont ajustées sur cinq
points interpolés par région. Le nombre des morceaux dessinés peut différer
de ces cinq régions de comparaison.

### 1.3.2. Signe, ordre et rapports

Une pente initialement descendante ne peut devenir positive ou quasi nulle.
Pour deux régions voisines, on calcule `r = pente_suivante / pente_précédente`.
Les deux pentes descendantes donnent un rapport positif. On compare
`e = log(r_candidat / r_référence)`.

- `−1 / −2 → −2 / −1` inverse l’ordre des pentes : forte pénalité.
- `−1 / −2 → −1 / −4` accentue trop leur déséquilibre : forte pénalité.
- `−1 / −2 → −1 / −1,5` reste admis sans coût.
- Une multiplication commune, comme `−1 / −2 → −0,2 / −0,4`, est libre.

`--ghs-shape-ratio-tolerance` vaut **0,5** : la zone sans coût satisfait
`|e| ≤ log(1,5)`. L’ordre n’est pas contrôlé par ces rapports : pour chaque raccord, on
compare directement `delta = pente_suivante - pente_précédente`. Le signe de
`delta` est retenu seulement si `abs(delta)` dépasse
`0,10 × max(abs(pente_précédente), abs(pente_suivante))`. Deux signes opposés
significatifs entre référence et candidat indiquent une inversion d’ordre
signé, même si les pentes sont positives. Zéro ou une quasi-égalité ne
définissent pas d’ordre. Les rapports servent uniquement au contrôle distinct
d’amplitude et de rupture, pas à ce test d’ordre. L’aplatissement
d’un segment n’impose pas que son prédécesseur s’aplatisse lui aussi : cette
condition ne fait pas partie de la politique.

Une rupture isolée est mesurée par le plus grand écart à la médiane des `e`
non terminaux, avec la même tolérance. La moyenne ne peut donc pas masquer
un seul raccord très déformé.

### 1.3.3. Dernier segment et pénalité

Si le dernier segment devient plus raide tout en restant descendant, son
écart est multiplié par `--ghs-shape-terminal-weight`, **0,2** par défaut.
Il est exclu de la mesure de rupture interne et de l’inversion d’ordre dans
ce cas seulement. Un aplatissement terminal reste soumis aux règles normales ;
une pente terminale devenue croissante reste interdite.

En posant `L = log(1+t)`, la pénalité vaut :

`P = 8 × inversion_ordre + 10 × Σ max(0, erreur/L − 1)²`

La somme inclut les erreurs des ratios (avec le poids terminal), ainsi que
la rupture isolée mesurée autour de leur médiane. Le coût de forme dans le
score final vaut `0,5 × P`. Une inversion coûte donc au moins **4 points**
de score, et ne peut être compensée par les petits bonus de niveau lumineux.
Un essai entièrement dans les tolérances n’a aucun coût de forme.

L’absence d’épaulement requis, son avance excessive et une inversion de signe
sont bloquantes. Les défauts de ratios sont fortement pénalisés dans la
recherche finale ; ils restent bloquants pour l’égalisation et la présentation
protégée. La référence avant égalisation reste commune à toutes ces phases.

Le pic conserve ses contrôles distincts : déplacement maximal par
`--ghs-shape-peak-shift` (défaut 0,25, plage [0,1]) et position absolue sous
0,25. Les protections de bruit, de couleurs, de ciel et de diffus demeurent.

La cible à 0,8 s’exprime exclusivement avec `--ghs-regression-log-level` :
**1 → 10**, **2 → 100**, **1.5 → 31,62 pixels/classe**. Le défaut est 1,
`off` désactive le critère, et 0 demande un pixel/classe. Les valeurs sont
finies dans [0,300] pour éviter un dépassement numérique lors de la conversion.
L’ancienne option en pixels/classe et les anciens paramètres de conservation
globale, locale, distance et rigidité ne sont plus exposés.

Le classement final est calculé par `lib.ghs_render_quality.HistogramRenderQuality`,
un composant de mesure sans état dont les options appartiennent à sa classe. Il compare
les rendus après BP avec les régions fixes de l'entrée de cette phase, et la
forme avec la référence commune avant égalisation. Il ne prescrit aucune
position idéale du pic, aucun nom d'objet et aucun ancien numéro d'essai.

Pour les régions ciel et diffus, on définit `C = médiane(diffus) − médiane(ciel)`
et `σ` par le MAD des différences entre pixels voisins du ciel, divisé par √2.
Le gain de visibilité vaut `G = C_final / C_initial` et la conservation de
contraste/bruit vaut `R = G × σ_initial / σ_final`. Ce rapport est un **indicateur
de rendu sur masques fixes**, pas un gain de rapport signal/bruit physique.
Une mesure absente ou non exploitable ne certifie pas la qualité : le score
reste `null`, sans remplacer une mesure par zéro.

<a id="score-de-rendu"></a>

Le score sans unité est la somme des bonus bornés suivants, diminuée des
pénalités. Les constantes sont des heuristiques de rendu, sans valeur
photométrique ; `render_quality` consigne chaque contribution.

**Bonus**

- contraste/bruit : `min(1, max(0, R))`, plafonné dès 100 % ;
- visibilité de l'objet : `0,5 × progression`, mesurée sur les
  [masques fixes des structures faibles](ghs-weak-structures.md#mesures).
  La séparation est `objet − ciel`, médianes du corps de l'objet détecté
  (support ≥ 3 σ relié aux graines) et du ciel sur la grille. Avec la cible
  `c = --ghs-quality-object-target` (**0,1** par défaut) et le contraste
  relatif `(objet − ciel)/(objet + ciel)`, la progression vaut
  `min(1, séparation/c) × min(1, contraste_relatif/plancher)`, avec
  `plancher = min(contraste relatif de l'entrée, 0,4)`. Le second facteur
  empêche de gagner en relevant ensemble ciel et objet. Sans objet mesurable, ou avec `c = 0`, la visibilité diffuse historique
  s'applique : `0,2 × min(1, log2(max(1, G)))`, plafonnée dès un doublement
  de C ;
- niveau à 0,8 : poids `--ghs-quality-reference-weight` (**1** par défaut)
  × `reference_damping` × progression. Le niveau est mesuré sur le **canal le
  plus lumineux de chaque pixel**, max(R,V,B) (voir [§ 1.4](#niveau-a-08)).
  Avec `N` l'effectif prédit à 0,8 et `N*` l'effectif visé : si le profil ne
  couvre pas 0,8, seule la portée du support compte,
  `0,15 × min(1, fin_du_support/0,8)`, sans niveau extrapolé ; si `N ≥ N*`, la
  progression vaut 1 et dépasser la cible n'ajoute rien ; sinon elle vaut
  `0,15 + 0,85 × (loin + près)/2`, avec
  `loin = clip((log10 N + 3)/(log10 N* + 3), 0, 1)`, qui guide un rendu encore
  lointain, et `près = log10(1+N)/log10(1+N*)`, qui prime près de la cible.
  Une cible désactivée donne 0. `reference_damping` vaut 1, sauf en [repli de référence](#repli-de-reference) :
  il vaut alors `1 − dépassement` (défini avec la pénalité de bruit
  ci-dessous), soit `max(c, séparation de l'entrée)/séparation` au-delà de la
  séparation visée, et 0 si l'objet n'est pas mesurable. Avec
  `--ghs-quality-object-target 0`, l'objet n'est jamais mesuré : en repli, le
  bonus du niveau 0,8 disparaît donc entièrement ;
- queue à 0,875 : au plus `--ghs-quality-tail-bonus`, **0,1** par défaut,
  selon la progression relative vers sa hauteur cible. Les deux bonus de
  niveau sont séparés : le niveau à 0,8 conserve un poids fort, indépendant
  de la queue ;
- partie étendue (disque ou bras hors corps lumineux) : `0,3 × fiabilité ×
  progression`, avec la formule de progression de l'objet, une cible de
  séparation de **0,05** et `fiabilité = min(1, CNR/2)`, où CNR est la
  séparation de la partie étendue dans l'entrée divisée par le bruit par
  cellule. Un disque noyé dans le bruit n'impose pas d'ouverture ;
- faible émission reliée au corps : `0,2 × fiabilité × progression`, cible
  **0,025**. La progression reprend la formule de l'objet, multipliée par la
  conservation contraste/bruit de la zone, plafonnée à 1 :
  `(séparation/séparation_entrée) × (bruit_entrée/bruit)`. Ouvrir la zone en
  amplifiant davantage le bruit du ciel ne rapporte donc rien. La fiabilité
  vaut `min(1, S/3)`, où `S` est la séparation de l'entrée divisée par
  l'erreur de sa médiane : bruit par cellule divisé par la racine du nombre de
  cellules indépendantes, une par aire `4π × 2²` cellules ;
- structures faibles : ajustement décrit dans
  [Préférence et limites de visibilité](ghs-weak-structures.md#preference-visibilite),
  dont le bonus d'un ciel plus sombre.

**Pénalités**

- perte de contraste/bruit : `2 × max(0, (r − R)/r)²`, où
  `r = --ghs-quality-cnr-floor` (**0,9** par défaut) ;
- bruit au-delà de la cible : `0,02 × dépassement × log2(max(1, gain_bruit))`,
  avec `dépassement = max(0, 1 − max(c, séparation de l'entrée)/séparation)`.
  Nul à la cible, ce coût faible départage des candidats de qualité voisine ;
  une entrée déjà plus ouverte que la cible n'est pas un dépassement ;
- forme : `0,5 × P`, selon les ratios et l’épaulement décrits ci-dessus ;
- bosse nouvelle : `0,5 × (excès / 0,1 dex)²`. On mesure la remontée maximale
  de l'enveloppe **déjà lissée**, depuis la sortie du pic à 80 % du support relatif, après
  soustraction de la remontée présente dans la référence. La classe du pic et la queue
  rare sont exclues ; aucun segment initial après le pic n’est sauté. Une bosse native n'est donc pas pénalisée à nouveau ;
- bosse du pic initial : `0,5 × (excès de remontée / 0,1)²`. La remontée est
  une fraction du sommet, mesurée sur les effectifs lissés localement décrits
  ci-dessus, et comparée à la référence fixe. Une seconde bosse de 16 % du
  sommet coûte ainsi environ 1,28 point si la référence est unimodale, même
  lorsque la spline du corps reste descendante. Une référence ancienne sans
  cette mesure reste `null`, sans être déclarée unimodale ;
- élargissement du pic initial : `0,1 × log2(max(1, fall_width / fall_width_référence))`,
  soit 0,1 point par doublement de la largeur. Un pic étalé traduit un ciel
  plus bruité et une première pente affaiblie. Une largeur absente reste
  `null` et ne coûte rien ;
- creux avant le pic : même pénalité quadratique de 0,5 par 0,1 dex d'excès
  par rapport à la référence. La baisse maximale avant le pic dominant est
  mesurée sur les effectifs positifs lissés `[1,2,1]/4`. Un nouveau pic dominant
  ne peut ainsi masquer un creux créé à sa gauche. Une référence absente garde
  une mesure `null`, sans être remplacée par un creux nul ;
- compression du ciel : `2 × max(0, 1 − gain_bruit/0,5)²`. Un GHS qui écrase
  les variations du ciel de plus d'un facteur deux efface aussi le signal
  faible et découpe les nébuleuses sur un fond moucheté. Ce gain artificiel
  de R ne suffit donc pas à favoriser le rendu. Le seuil est relatif à
  l'entrée de phase et ne prescrit aucune position du pic ;
- fond sombre par compression du ciel : le bonus d'un ciel plus sombre des
  structures faibles est retiré proportionnellement,
  `bonus_fond × (1 − min(1, gain_bruit/0,7))` : il reste entier tant que le
  bruit du ciel garde au moins 70 % de sa valeur d'entrée ;
- pixels quasi noirs : `1 × min(1, excès/0,1)`, avec
  `excès = max(0, part − part_entrée − 0,02)`. La part est celle des pixels
  actifs de luminosité Y < 0,01 (`dark_fraction`), comparée à celle de
  l'entrée de la recherche (`reference_dark_fraction`). Deux points d'excès
  sont libres ; dix de plus donnent toute la pénalité ;
- saturation du canal le plus lumineux : `0,5 × min(1, max(0, f/0,0005 − 1)/4)`,
  où `f` est la part des pixels actifs dont max(R,V,B) atteint 0,995. Elle est
  libre jusqu'à 0,05 % des pixels et maximale à 0,25 % ;
- compression brillante : `0,5 × max(déficit relatif)²`, avec le déficit sous
  la conservation adaptée à la population. Le maximum porte sur les contrastes
  brillant et local du fond et de sa fusion. Un écart minime sous 45 % n'entraîne
  plus un rejet brutal, tandis qu'une conservation de 8 % coûte davantage.

Le score de qualité prime ; le **déplacement absolu du pic ne départage que
les scores égaux**. Une grande amélioration de R au-delà de 100 % ne compense
ainsi pas une bosse ou une forte compression brillante. Atteindre les niveaux
à 0,8 et 0,875 ne permet pas non plus d'imposer un rendu trop poussé.
Les gardes d'écrêtage cumulatif, quasi-blanc, couleurs, chroma, cœur, ciel,
luminosité diffuse et bruit relatif restent obligatoires. Le mode `line`
garde son classement et ses seuils historiques.

Le classement est identique pour l'exploration, les finalistes complets et
la sortie. L'estimation de R
utilise une grille **spatiale régulière** ; les pixels du sondage stratifié
pondéré servent à l'histogramme, jamais à simuler des voisins pour le bruit.
Les finalistes sont recomptés sur le champ entier, avec les masques fixes
et les mesures brillantes de fusion. Le rapport expose `render_quality`, ses
contributions, `available`, `estimated` et `sufficient_cnr`, ainsi que
`quality_sufficient` pour la sortie. Ce dernier indique uniquement la
suffisance de R, sans certifier une conformité esthétique globale.
La politique est consignée dans `selection_policy`. Le seuil à 0,8 reste
mesuré et marqué atteint/non atteint dans `regression_floor` ; il n'est pas
un rejet éliminatoire dans ce classement. Les gardes de perte noire restent
prioritaires : si tous les finalistes échouent, l'entrée peut être conservée
avec `regression_floor` incomplet. Une perte créée en préparation ne doit donc
pas être masquée ; la CDF vérifie aussi ce budget après son BP.
L'ordre d'exploration réserve toutefois des places aux différentes familles et
positions du pic, pour que les meilleurs scores estimés n'occupent pas tout le
budget de validations complètes (`--ghs-quartile-validations`, 12 par défaut).
Les variantes de BP préalable
inférieures à un epsilon d'intensité du type source sont écartées, afin de ne
pas consommer ce budget sur des doublons presque identiques. Chaque finaliste
complet admissible est comparé aux précédents ; le premier admissible ne gagne
pas automatiquement. Un budget épuisé reste indiqué : le résultat est le
meilleur des candidats effectivement vérifiés, sans garantie d'exhaustivité
de toutes les images possibles.

La recherche `piecewise` conserve jusqu'à **trois chemins** de l'exécution
courante (`--ghs-shape-branches`, de 1 à 8). Le premier est le meilleur candidat
vérifié ; les suivants privilégient une autre famille GHS et une autre classe
de position du pic, de largeur **2/128 ≈ 0,0156** en intensité. Les familles
distinguent forces faibles, raccords précoces et courbes larges, ainsi que B.
La position à gauche ou à droite ne reçoit aucun bonus d'exploration. Une
seule branche est gardée par couple famille/classe de pic.

Chaque profondeur partage les douze validations entre ses parents : ce n'est
pas un budget de douze par branche. Un parent sans progrès ne bloque pas les
autres. Le nombre effectif de chemins ne dépasse ni la limite configurée ni le
budget de validations. Les protections restent comparées à l'entrée immuable
de la phase, jamais réinitialisées à chaque parent. La sortie est le meilleur
candidat complet admissible rencontré à n'importe quelle profondeur, y compris
si sa branche a terminé plus tôt.

<a id="visibilite-minimale"></a>
**Visibilité minimale de l'objet.** Dans le score, la visibilité de l'objet
n'est qu'un bonus (`0,5 × progression`, voir le [score de rendu](#score-de-rendu)),
que la pénalité d'élargissement du pic peut compenser. Deux rendus, l'un clair
et l'autre sombre, peuvent alors obtenir des scores presque égaux : une
différence d'arrondi dans l'entrée suffit à faire retenir l'un ou l'autre.
La recherche `piecewise` exige donc une progression minimale
`--ghs-quality-object-minimum`, **0,75** par défaut ; le mode `line` n'a pas
cette exigence. Cette valeur a été choisie d'après le jugement visuel de
rendus : 0,09 était inacceptable, 0,46 un peu sombre.

La progression est le produit de l'ouverture, `min(1, séparation/cible)`, où
la cible vaut `--ghs-quality-object-target`, et d'un facteur de contraste
relatif au plus égal à 1. Le minimum dépend donc de cette cible : au défaut
de 0,1, une progression de 0,75 demande une séparation objet-ciel d'au moins
0,075 en intensité. Avec une cible de 0, la visibilité de l'objet n'est pas
mesurée et l'exigence est inactive (statut `object not measurable`).

Si le meilleur candidat de la recherche de qualité reste sous ce minimum, son
arrêt est suspendu. Une phase de visibilité prolonge alors ce seul chemin, une
profondeur à la fois, avec le même budget de validations complètes par
profondeur :

- les candidats doivent passer les mêmes gardes que la recherche de qualité :
  perte cumulée au point noir (pixels ramenés à 0), contraste du cœur,
  nouveaux pixels quasi blancs, dérive des couleurs, perte de chroma, fond
  trop lumineux, luminosité diffuse et bruit relatif, refus de forme
  (déplacement du pic, épaulement, signe des pentes) et modes sombres, pic
  sous 0,25 et score de rendu mesurable ;
- le gain exigé n'est plus un gain de score, mais un gain de progression
  strictement supérieur à **0,01**, vérifié sur l'échantillon puis sur tous
  les pixels. La progression inclut le facteur de contraste relatif :
  relever ensemble le ciel et l'objet ne rapporte rien ;
- parmi les candidats admissibles, ceux qui atteignent le minimum passent
  devant et se départagent par la clé de qualité habituelle ; sinon, le plus
  visible est retenu.

Sous le minimum, les candidats sont donc classés sur la seule progression,
sans le score de rendu. La queue à 0,875, le niveau à 0,8 et la compression
brillante, qui ne comptent que comme bonus ou pénalités du score et non comme
des gardes, peuvent alors se dégrader au profit de la visibilité de l'objet.

La phase s'arrête lorsque le minimum est atteint, faute de candidat
admissible, ou lorsque le nombre total de profondeurs atteint
`--ghs-quartile-iterations`. Un minimum manqué par le rendu retenu, y compris
l'entrée de la recherche conservée inchangée, est signalé par
`object_visibility` dans `unmet_targets`, avec le statut
`TARGETS_NOT_REACHED`. Un rendu qui
atteint déjà le minimum, ou dont l'objet n'est pas mesurable, n'est pas
modifié ; `0` désactive l'exigence. Le rendu prolongé n'est retenu que s'il
est plus visible que l'entrée inchangée, ou d'une meilleure qualité à
visibilité suffisante. Le rapport de la recherche (`searches.shape.report`)
porte `object_visibility_floor`, repris au premier niveau quand ce rendu est
retenu : minimum,
progressions initiale et finale, gain exigé (`gain_minimum`), profondeurs
ajoutées, `achieved` et statut (`not needed`, `disabled`, `object not
measurable`, `target reached`, `no admissible object visibility gain`,
`full-resolution validation budget exhausted` ou `iteration limit`).
Ses générations portent `objective: object_visibility` dans `iterations` et
`branch_generations`, et ses branches un identifiant `v…`.

Lorsque des D ou SP voisins, à autres paramètres fixes, donnent des pics
espacés de plus de 2/128, le moteur essaie des valeurs **D et SP intermédiaires
par bissection**, en alternant les deux axes. Au plus huit
intervalles sont affinés par tour, pendant trois tours, soit vingt-quatre
évaluations estimées supplémentaires par parent. Le BP est recalé avant ces
mesures comme pour la grille initiale. L'affinage n'impose pas de déplacement
maximal par passe : un changement du mode dominant d'un histogramme peut
rester discontinu, même avec des paramètres continus, et certains intermédiaires peuvent
être rejetés par les protections.

Seuls les paramètres des chemins sont conservés ; leurs images sont
reconstruites successivement depuis l'entrée, sans accumulation de tableaux
GPU. Le calcul échantillonné et les reconstructions coûtent davantage qu'une
recherche à un chemin. Aucun candidat d'un ancien traitement n'est chargé et
aucun nom d'objet n'intervient dans l'exploration.
Le rapport expose `branch_generations`, `selected_branch_id`, `selected_path`,
les identifiants parent/enfant et le nombre de `peak_refinements` par parent.

L'égalisation CDF commence à la force demandée, puis la divise par deux
après chaque rejet de forme, avec huit réductions au maximum. Chaque essai
part du même fond RANGE ; il ne transforme pas l'essai précédent. Le premier
essai admissible est retenu. Sans référence mesurable ou si tous les essais
échouent, l'égalisation conserve son entrée. Les forces effectivement essayées,
les profils et les motifs sont consignés dans `histogram_balance.full_validation`.
Cette préparation exige la conformité des rapports de pente et de l’épaulement. Son déplacement maximal de pic reste borné à 0,05,
indépendamment de la marge plus souple de la recherche finale. Celle-ci ne reçoit ainsi pas une
référence déjà aplatie par l'égalisation. Un essai d'égalisation est aussi
rejeté (`initial peak widened`) s'il élargit le pic initial de plus de
**1,5 fois** la `fall_width` de la référence : aucune phase suivante ne sait
resserrer ce pic.

Dans la passe de présentation protégée qui précède la recherche finale, le mode
par morceaux remplace également les bonus de pente moins raide et de RMS
global par ce contrôle de forme. Le gain
diffus reste évalué. Cela évite d'aplatir systématiquement la référence avant
la recherche suivante. Dans AutoGHS, cette passe évalue uniquement le fond.
RANGE et l'expansion préparent le rendu ; la
forme du FITS linéaire brut n'est pas une cible à reproduire telle quelle.
La présentation (sur le fond seul, hors mesure de fusion) rejette avec le même
motif un candidat dont le pic initial dépasse à la fois **2,25 fois** la
largeur de la référence avant égalisation et **1,15 fois** celle de son entrée.
La seconde condition admet l'identité et laisse une marge à un pic déjà élargi
par l'expansion linéaire. Sans largeur de la référence avant égalisation ou
du candidat, aucun refus n'est prononcé ; sans largeur de l'entrée, seule la
première condition s'applique.
Dans la préparation de présentation, les candidats passant ses gardes de forme,
de bruit et de contraste sont eux aussi départagés par le plus petit déplacement
du pic, puis par le gain diffus ; les objectifs lumineux finaux sont évalués
par la recherche suivante.

La protection du bruit porte sur le **bruit relatif au contraste utile** :
`gain_bruit / max(1, gain_diffus_moins_ciel)` ne doit pas dépasser 3, sur des
régions fixes. Une amplification commune du signal et du bruit par le GHS ne
constitue pas à elle seule une dégradation de ce rapport. Sans contraste diffus
mesurable, la limite reste absolue. L'audit `noise_assessment` distingue ces
rapports ; une mesure absente n'est pas remplacée par zéro. Le mode `line`
garde sa limite historique de gain de bruit absolu.

<a id="niveau-a-08"></a>

## 1.4. Niveau à 0,8 et limites

La cible de dix pixels par classe du graphique demeure active par défaut.
Il est mesuré sur l'enveloppe lissée **dans son support observé**, et non par
projection d'une droite globale. La densité est ramenée aux unités de
`--ghs-bins`, comme dans le mode droite.

En mode `piecewise`, ce niveau est mesuré sur l'histogramme du **canal le plus
lumineux de chaque pixel**, max(R,V,B), des pixels actifs : une nébuleuse
presque monochrome ne peut pas atteindre 0,8 en Y, alors que ce canal mesure
l'étalement réellement disponible avant saturation. Le même regroupement et la
même spline que pour Y sont utilisés depuis la sortie du pic dominant, sans
découpage de forme ni niveau inventé. `regression_floor` porte alors
`channel: max_rgb`, la fin du support (`support_end`) et la part des pixels
dont max(R,V,B) atteint 0,995 (`saturated_fraction`) ;
`luminance_regression_floor` garde la mesure sur Y. La forme, les pentes, le
pic et les modes sombres restent mesurés sur Y. La hauteur rouge à 0,875 reste un
objectif distinct, mesuré sur le fond seul dans le pipeline AutoGHS.
Les interfaces de bas niveau conservent une évaluation facultative sur la
recomposition pour les essais isolés avec étoiles.

Les objectifs `targets_achieved` et les écarts stricts de forme restent exposés
indépendamment du classement de qualité. Une image choisie peut donc garder
un objectif incomplet, notamment à 0,8, sans être rejetée pour ce seul motif.

Une spline ne garantit ni le respect des protections ni la possibilité de
satisfaire simultanément les objectifs de niveau et de forme. Un résultat
incomplet conserve `TARGETS_NOT_REACHED` après transformation, avec ses motifs.
L'expansion affine garde son propre objectif de couverture : si son changement
de support fait échouer la comparaison à la référence commune et qu'aucun
candidat ne corrige cet écart, `histogram_shape` reste un objectif non atteint.
L'entrée peut être conservée si aucun candidat admissible ne la dépasse.
Ces heuristiques sont destinées au rendu ; elles ne sont pas une mesure
photométrique ni une qualification esthétique universelle.

| Option | Défaut | Domaine |
| --- | --- | --- |
| `--ghs-quality-cnr-floor` | `0.9` | strictement positif, au plus 1 ; début de pénalité de perte contraste/bruit |
| `--ghs-quality-tail-bonus` | `0.1` | de 0 à 1 ; bonus de la queue à 0,875 |
| `--ghs-quality-reference-weight` | `1` | de 0 à 10 ; poids du niveau logarithmique à 0,8 |
| `--ghs-quality-object-target` | `0.1` | de 0 à 1 ; séparation objet-ciel visée par le bonus de visibilité ; 0 mesure le diffus global |
| `--ghs-quality-object-minimum` | `0.75` | de 0 à 1 ; [visibilité minimale de l'objet](#visibilite-minimale) exigée du rendu ; 0 désactive |
| `--ghs-regression-log-level` | `1` | de 0 à 300, ou off ; cible log10 à 0,8 |
| `--ghs-histogram-model` | `piecewise` | `line` ou `piecewise` |
| `--ghs-post-blackpoint` | `rise` | `rise` ou `off`, actif en mode `piecewise` |
| `--ghs-shape-shoulder-advance` | `0.15` | de 0 à 1, avance positive maximale |
| `--ghs-shape-ratio-tolerance` | `0.5` | strictement positif, au plus 4, facteur toléré 1+t |
| `--ghs-shape-terminal-weight` | `0.2` | de 0 à 1, poids du raidissement terminal |
| `--ghs-shape-smoothing` | `0.0001` | de 1e-8 à 0,1 |
| `--ghs-shape-peak-shift` | `0.25` | de 0 à 1 ; zéro fige la classe du pic, 1 autorise toute l’étendue normalisée |
| `--ghs-shape-branches` | `3` | de 1 à 8 chemins ; borné aussi par le budget complet |
| `--ghs-linearity-tolerance` | `0.05` dex | de 0,005 à 0,5, appliquée par morceau |

## 1.5. Série de graphiques exclusivement logarithmiques

`lib.ghs_diagnostics.HistogramDiagnostics` exporte une série dans
`03_ghs_starless/histogram_trials/`, pour les deux modes d'évaluation :

- l'entrée, chaque passage RANGE accepté, l'égalisation et l'expansion ;
- les essais complets d'égalisation et les finalistes de la présentation protégée ;
- chaque passage accepté, son meilleur rejet complet et, s'il existe,
  son meilleur rejet de forme estimé sur l'échantillon ;
- en recherche par branches, tous les enfants vérifiés admissibles, y compris
  les alternatives non poursuivies, avec leur branche et leur parent ;
- le fond retenu.

La branche stellaire dispose de sa série indépendante dans
`03_ghs_stars/histogram_trials/` : entrée, courbes fixes, adaptations des pics
éventuelles (acceptées ou rejetées), renforcements essayés et sortie retenue.
Les histogrammes recomposés sont réservés à `04_recomposition/`.

Le panneau principal trace les effectifs logarithmiques de la luminance Y.
Les états récents qui enregistrent les effectifs RGB (`rgb_counts`) ajoutent
des panneaux séparés pour R, V, B et, si `max_counts` existe, pour max(R,V,B).
Leur titre indique lequel porte une décision : le canal de la queue à 0,875
(`--ghs-tail-channel`) et le canal le plus lumineux pour le niveau à 0,8 et
la saturation ; les autres sont informatifs. Ces panneaux regroupent les
effectifs en 512 classes au plus, exprimés en pixels par 1/4096 d'intensité,
et superposent l'entrée de la phase (gris) et l'essai. Le panneau max(R,V,B)
place le seuil à 0,8, le niveau mesuré et la zone saturée au-delà de 0,995
avec sa part. Sur le panneau Y, la référence réelle des pentes, du
déplacement et de la largeur (forme avant égalisation, ou entrée de recherche
en repli) est tracée en pointillés, avec les pics de référence et mesuré et
leur largeur à 10 %. La courbe grise de la phase est libellée « Entrée de la
phase » : ce n'est pas cette référence. Un ancien rapport sans `rgb_counts`
garde la figure de luminance seule. L'intensité en abscisse reste linéaire sur [0,1]. Les classes nulles sont masquées ; les
limites Y sont identiques dans toute la série. Une légende et un encart
utilisent un **fond noir ou très sombre et des textes clairs**, comme la galerie,
pour faciliter la consultation dans l'obscurité. Les courbes colorées, l'enveloppe
et le repère à 0,8 restent contrastés. Le thème commun de `lib.diagnostic_style`
s'applique à chaque figure sans modifier les réglages globaux Matplotlib.
La légende et l'encart
identifient la phase, les paramètres et le verdict. Les rejets ne sont pas
présentés comme des sorties retenues. Les estimations pondérées sont signalées
explicitement et distinguées des recomptages complets.
L'encart commence par le **nom de la série** (étapes, égalisation, présentation,
profil par morceaux ou résultat retenu), puis **IMAGE NNN / total**. Les essais
de recherche indiquent leur passe, leur branche et leur branche parente.
Seuls les enfants appartenant au chemin finalement choisi sont étiquetés
« accepté » ; les autres enfants sans rejet restent « admissibles ».

Les deux dernières figures, « Fond retenu » et « Rendu avec étoiles », indiquent
**Essai sélectionné : NNN** et le nom `histogram_NNN.png` correspondant. Le numéro
désigne le candidat complet retenu, même si d'autres branches ont été explorées
après lui. Si l'entrée de recherche est conservée, il désigne son étape dans
la série. Un ancien rapport sans provenance suffisante affiche « non renseigné ».
Le numéro et la phase source sont exposés dans `selected_trial_index` et
`selected_trial_stage`, ainsi que dans le manifeste ; la galerie propose un
lien direct vers l'essai. Les deux histogrammes principaux reprennent aussi
ce numéro lors du traitement complet.
Lorsque les JPEG des essais sont activés, l'encart et la galerie donnent aussi
le nom et le lien de l'image `image_NNN.jpg` sélectionnée.

L'encart indique aussi le **déplacement absolu du pic depuis la référence de
forme**, en intensité sur [0,1], ainsi que son plafond autorisé lorsqu'il est
enregistré. La mention « estimé » identifie une mesure sur échantillon. La
position du pic est également affichée lorsqu'elle est mesurée. Cette
information figure également sur les histogrammes de synthèse et sur les
finalistes de présentation contrôlés. Une mesure absente est indiquée comme
« non renseignée », sans être remplacée par zéro.

Les encarts `piecewise` donnent aussi le score, R, les bonus et les
pénalités du [score de rendu](#score-de-rendu) : perte contraste/bruit,
compression du ciel, bruit au-delà de la cible, déformation, bosses,
élargissement du pic initial, creux, compression brillante, saturation du canal
le plus lumineux et fond sombre par compression du ciel. Lorsqu'elles sont
mesurables, des lignes donnent la séparation objet − ciel et sa cible, la
séparation de la partie étendue avec son bonus, la part de pixels quasi noirs
de l'essai et de l'entrée avec sa pénalité, et la séparation de la faible
émission reliée avec sa conservation C/B et son bonus. Le rejet
`initial peak widened` est affiché « Pic initial trop élargi ».
La garde des modes sombres affiche séparément son excès, sa limite et son
éventuel rejet obligatoire. Ces pénalités sont distinctes des motifs de rejet
obligatoires. Une qualité
non mesurable est explicitement signalée.

L'enveloppe lissée, les morceaux et le repère à 0,8 sont superposés lorsqu'ils
sont disponibles. Les deux figures de synthèse existantes deviennent elles
aussi exclusivement logarithmiques ; le panneau des effectifs linéaires
est supprimé.

La galerie est `histograms.html` et le manifeste `histograms.json` ; le nom
`index.html` reste réservé au générateur HTML commun. Les chemins sont exposés
dans `histogram_gallery`, `histogram_series_manifest` et `histogram_series`.
Le générateur commun peut ainsi continuer à indexer l'arborescence.

Les graphiques sont produits depuis les effectifs et paramètres CPU consignés.
Aucune collection d'images candidates n'est conservée sur le GPU. Les courbes
de spline détaillées sont gardées pour les références et essais majeurs ; les nombreux rejets échantillonnés ont un audit compact.
Une nouvelle exportation retire les PNG et JPEG numérotés de sa propre série
qui ne correspondent plus à un export courant.

### 1.5.1. Images JPEG de chaque essai

L'option **`--ghs-save-trial-jpegs`**, désactivée par défaut, enregistre les
images de tous les essais représentés dans cette galerie, en mode `line`
comme en mode `piecewise`. Elle appartient à `HistogramDiagnostics`, enfant
du rendu final AutoGHS, et suit la priorité CLI > configuration JSON > défaut.
`--no-ghs-save-trial-jpegs` désactive un réglage mémorisé ; `-S` le sauvegarde
explicitement avec les autres paramètres.

```bash
bin/postProcess.sh image_RGB_lineaire.fits rapports/ \
  --autoghs-only --ghs-save-trial-jpegs
```

Dans `03_ghs_starless/histogram_trials/`, les numéros correspondent :

| Graphique | Image correspondante |
| --- | --- |
| `histogram_014.png` du fond | `image_014.jpg`, fond sans étoiles |
| `histogram_014.png` dans la branche stellaire | `image_014.jpg`, étoiles seules |

Chaque carte de `histograms.html` donne ces liens. Le manifeste ajoute
`image_jpeg` et `image_histogram_estimated`. Les deux galeries ont chacune
leur propre numérotation et ne contiennent pas de variante `_with_stars`. Le rapport expose `trial_jpegs_enabled`.
Le numéro identifie un essai **dans cette exécution** ; il peut changer entre
deux traitements. Un essai rejeté conserve son verdict et ses motifs.

Les JPEG gardent la pleine résolution, l’orientation native d’affichage Siril
(première ligne FITS en bas, même avec `ROWORDER=TOP-DOWN`), les
intensités directes sur [0,1], la qualité 95 et les canaux RGB sans
sous-échantillonnage couleur. Aucun gamma ni auto-étirement supplémentaire
n'est appliqué. La quantification JPEG sur huit bits est destinée à l'examen
visuel et ne permet pas de retrouver exactement les effectifs du FITS.
Les premières étapes encore linéaires peuvent donc paraître sombres.

Pour un rejet dont l'histogramme est estimé sur échantillon, les paramètres
de l'essai et son point noir sont appliqués au **fond entier à l'entrée de
la passe** pour produire le JPEG. L'histogramme reste identifié comme estimé ;
cette reconstruction visuelle ne valide pas le candidat et ne change pas le
classement. Les autres essais majeurs sont capturés depuis leurs pixels réels.
Les galeries du pipeline ne contiennent aucun aperçu recomposé : chaque JPEG
montre exclusivement la couche dont l'histogramme est présenté.

Les captures passent par un cache JPEG temporaire sur disque. Seuls leurs
identifiants et chemins restent en mémoire ; aucune collection d'images n'est
retenue sur le GPU. Le cache est supprimé après publication, et aussi après
échec. L'option augmente le temps de calcul, les transferts CPU et l'espace
disque, en particulier pour les mosaïques et les reconstructions des rejets
estimés. Une erreur d'écriture arrête le traitement et produit un rapport ERROR.

L'option doit être active **pendant le traitement**. Un ancien rapport
d'histogrammes ne contient pas les pixels nécessaires à cet export ;
`HistogramDiagnostics.post_process` refuse une demande JPEG sur ce seul rapport.

## 1.6. Vérification

```bash
.venv/bin/python -m pytest -q tests/test_ghs_histogram_shape.py \
  tests/test_ghs_diagnostics.py tests/test_render_exports.py \
  tests/test_final_render.py tests/test_processor_parameters.py
```

Les tests couvrent une courbe à trois pentes connues, le bruit de queue,
l'aplatissement conservant pourtant le même ordre de pentes, la référence
cumulative, le plateau intermédiaire malgré une chute globale préservée,
l'évolution homogène des pentes, l'épaulement et le déplacement du pic, les niveaux sans
extrapolation et les unités d'effectif. L'export est exécuté sur un rapport
de test, avec vérification des axes Matplotlib, des verdicts, de la galerie
et de sa coexistence avec le générateur HTML commun.
`tests/test_auto_ghs.py` vérifie également la réduction de force CDF sur une
population exponentielle, la monotonie, les couleurs et la conservation de
l'entrée lorsqu'aucune référence de forme n'est mesurable.

### Diagnostic du découpage et des pentes contrôlées

Le graphique trace les cinq régressions réellement utilisées pour le contrôle,
avec une couleur et un numéro par région, distinctes de l'approximation
adaptative par morceaux. L'encart donne les cinq pentes de référence et du
candidat et les raccords d'ordre signé inversé. Les anciens motifs de rejet
par rapports restent lisibles dans les audits historiques.

Le champ `slope_order` enregistre les différences signées, tolérances et ordres
avant/après. `boundary_fraction_shift` mesure le déplacement maximal des
coupures après normalisation de chaque support à [0,1]. Les segmentations
restent indépendantes ; ce décalage est un diagnostic, pas un nouveau rejet.
Une inversion peut venir d'une modification du profil ou du découpage :
l'ordre direct ne prétend pas éliminer cette seconde source d'incertitude.

La géométrie des pentes commence après le pic dominant. Un creux avant ce pic
n'est donc pas une pente de ce contrôle : les modes sombres et creux sont
évalués séparément. Le diagnostic sur les effectifs regroupés en 128 classes
ne garantit pas l'absence d'irrégularités fines dans un histogramme de 4096
classes. Il faut distinguer les effectifs bruts, la spline lissée et les
segments ajustés avant d'attribuer un creux à une structure réelle ou au modèle.

## Structures faibles et ciel régional

Le classement `piecewise` intègre désormais la [mesure fixe des parties faibles
d'objets détectés](ghs-weak-structures.md). Un ciel moins lumineux peut être
préféré si contraste, CNR et visibilité faible sont conservés. Dans ce cas,
les écarts d'ordre des pentes descendantes deviennent une pénalité bornée ;
les rejets structurels de signe, de modes sombres et d'écrêtage restent actifs.
Les règles historiques sont conservées si les nouvelles régions ne sont pas
mesurables. Cette évolution ne réalise aucune correction spatiale de l'image.
