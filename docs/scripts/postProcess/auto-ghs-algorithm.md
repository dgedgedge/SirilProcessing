# Moteur GHS, histogrammes et optimisation

[postProcess](README.md) › [AutoGHS](auto-ghs.md) › Algorithme

Étape du processus : [06 — rendu AutoGHS](../../process/06_autoghs.md).

## Responsabilités et interfaces

[`lib/auto_ghs.py`](../../../lib/auto_ghs.py) sépare le moteur mathématique de
StarNet et de la publication. `ghs_transfer` traite une intensité scalaire,
`ghs_rgb` réalise le mode lié human/even avec RGBBlend, et
`linear_blackpoint` réalise le point noir indépendant de Siril.
`HistogramAnalyzer` produit des effectifs et métriques compacts.
`GHSOptimizer(processor)` recherche une variante sans étoiles.
`ComputeBackend` sélectionne NumPy (CPU) ou PyTorch (CUDA, MPS) avant le traitement.

Le mode par défaut est le [profil par morceaux](ghs-histogram-shape.md).
Dans ce mode, chaque courbe est suivie d'un [recalage affine du point noir](ghs-blackpoint.md)
avant la mesure des critères et le choix. Les descriptions de droite globale
ci-dessous restent celles du mode historique `--ghs-histogram-model line`.

`optimize(data, strategy, args, backend)` reçoit un tableau RGB CPU float32,
normalisé, sans étoiles ; retourne le tableau étiré et son rapport. `strategy`
vaut toujours `range`, seule recherche disponible. Le moteur
ne relance ni StarNet ni le rendu stellaire. Tous ses critères et gardes
portent sur le fond seul : les étoiles rendues et la réserve de fusion
n’influencent ni les candidats, ni leur classement, ni les arrêts. Les aperçus
recomposés de la galerie restent de simples diagnostics. Les paramètres sont déclarés par
`add_arguments`, puis résolus par `Config` ; le point d'entrée reste postProcess.

Le [traitement de branche](stretch-branches.md) `StarlessStretchProcessor`
possède les exports et diagnostics du fond. Le rendu final orchestre cette
classe et `StarStretchProcessor`, sans gérer leurs détails internes.

## Transformation conforme à Siril

Le paramètre CLI `D` est dans `[0,10]` ; le noyau utilise `d = exp(D)-1`.
Avec `t = abs(x-SP)`, la primitive positive `A(t)` vaut :

| B | A(t) |
|---|---|
| `B > 0` | `1 - (1+d*B*t)^(-1/B)` |
| `B = 0` | `1 - exp(-d*t)` |
| `B = -1` | `log(1+d*t)` |
| `B < 0`, `beta=-B`, `beta != 1` | `((1+d*beta*t)^((beta-1)/beta)-1)/(beta-1)` |

La primitive signée vaut `-A(SP-x)` à gauche de SP et `A(x-SP)` à droite.
À l'extérieur de `[LP,HP]`, ses tangentes aux limites assurent le raccord.
La transformation finale est `(F(x)-F(0))/(F(1)-F(0))`, avec `0→0`, `1→1` et
`D=0` identité. `log1p/expm1` réduisent les annulations près de zéro. Les
contraintes sont `-5≤B≤15` et `0≤LP≤SP≤HP≤1` ; toutes les branches ont des
tests de continuité et monotonie.

Les formules ont été confrontées au [source officiel Siril GHS](https://gitlab.com/free-astro/siril/-/blob/1.4.0/src/filters/ght.c)
et aux exécutions de Siril 1.4.4. L'interface CLI locale refuse les valeurs de
B négatives, malgré les branches présentes dans le moteur : les références
exécutées et l'optimiseur utilisent donc **B positif ou nul**. Les branches
négatives Python ont des tests mathématiques, sans comparaison CLI locale.

Pour RGB, `human` utilise `Y=.2126R+.7152G+.0722B`, comme Siril ; `even` la
moyenne des canaux. Ces coefficients constituent un **proxy de luminosité**
lorsque les primaires FITS sont inconnues, pas une calibration Rec.709.
Le gain lié `GHS(Y)/Y` s'applique aux trois canaux, avec gain nul pour Y=0.
RGBBlend combine ce résultat avec les trois étirements indépendants : le
poids commun maximal garde chaque canal sous 1. Il ne s'agit pas de trois
optimisations séparées ni d'un écrêtage RGB final.

Le point noir reproduit `max(0,(x-BP)/(1-BP))` **par canal**, conformément au
`linstretch -BP=... -clipmode=rgbblend` effectivement observé. Il n'est pas
appliqué comme un changement de luminance liée. Pour x ≤ 1, le résultat exact
ne dépasse pas 1. BP est d'abord arrondi dans la précision des pixels, puis
sert au numérateur et au dénominateur ; s'il s'arrondit à 1 (en float32, dès
BP ≥ 1 − 2⁻²⁵), le traitement s'arrête sur une erreur, cas sans portée
pratique. En float32, `1-BP` est ainsi arrondi comme le numérateur : le
quotient arrondi reste alors au plus égal à 1. Un dénominateur calculé en
float64 rendait 1 + 1 ulp près du blanc pour une partie des BP, et le contrôle
de [0, 1] refusait l'essai intermédiaire, par exemple à l'écriture de son JPEG
de diagnostic. Une entrée au-dessus de 1 n'est pas bornée et reste refusée par
ce contrôle.

Les vecteurs [`auto_ghs_siril_1_4_4.json`](../../../tests/data/auto_ghs_siril_1_4_4.json)
proviennent de cinq exécutions GHS avec SP, LP, HP, D et B variés, plus le point
noir. La première comparaison mesurait un écart GHS maximal de `9.55e-7`,
et un écart nul pour BP. La tolérance de régression est `2e-6` absolu ; elle
ne vaut pas qualification de toutes les combinaisons de paramètres possibles.
Le test d'intégration recalcule les oracles avec le Siril réellement installé ;
la version float32 finale a mesuré un écart maximal de `1.02e-6` environ.

## Analyse des histogrammes

L'axe horizontal est toujours l'intensité. L'histogramme compte les pixels dans
`ghs-bins` classes uniformes de `[0,1]`. La courbe d'analyse est
`log1p(effectifs)`, lissée avec `[1,2,3,2,1]/9`. Les effectifs bruts restent
utilisés pour la CDF, les prédictions et les diagnostics d'écrêtage.

Le pic principal est le maximum de cette courbe. Sa largeur est celle de la
composante contiguë au-dessus de la **demi-hauteur logarithmique** autour de ce
maximum. Un pic touchant une limite, vide ou supporté par moins de trois classes
est ambigu ; cette indication reste un diagnostic de la forme du pic.
Les bosses significatives sont les pics d'une proéminence d'au moins 12 % du
maximum log, espacés d'au moins `bins//128` classes, avec un minimum de deux.
La rugosité de la pente droite est conservée comme diagnostic.

`range` utilise `percentile(Y,q_high)-percentile(Y,q_low)` ; les vrais quantiles
sont calculés sur les finalistes. Les histogrammes R/G/B, fractions aux bornes
par canal et Y, médiane et IQR sont également conservés.

Le proxy de bruit utilise les différences horizontales dont les deux pixels
appartiennent au quartile inférieur de Y. Il vaut
`1.4826 * MAD(différences) / sqrt(2)` à partir de 32 paires ; sinon la mesure est
absente. La corrélation des pixels et la sélection dans la queue de distribution
biaisent ce proxy. Il est complété par un garde d'amplification de l'IQR ;
aucune de ces grandeurs ne mesure à elle seule la qualité des détails diffus.

## Recherche et convergence

Chaque passage place `SP` 1,5 classe à gauche du pic, avec LP=0, HP=1. La
concentration B suit 15, 5, 2 puis 0 aux passages suivants. La recherche explore
D de 0,25 à 6 par pas de 0,25 : ce maillage constitue une heuristique bornée,
pas une optimisation continue de tous les paramètres du GHS.

La prédiction applique chaque courbe aux centres des classes et redistribue
leurs effectifs. Le plateau est le premier gain marginal inférieur à
`ghs-plateau-fraction` fois le meilleur gain marginal antérieur. Les voisins
du plateau, un candidat faible et les meilleurs candidats prédits respectant
les gardes de luminosité et IQR sont ensuite confrontés aux **vrais pixels
RGB**. Les classements sont recalculés après ces transformations ; le rapport
mesure l'écart entre largeur prédite et largeur observée. La prédiction
scalaire n'est pas assimilée au résultat human/RGBBlend.

Sont rejetés les candidats qui dépassent les budgets d'écrêtage, une médiane
Y de 0,45, l'amplification maximale des proxys bruit/IQR, ou qui créent plus
d'une bosse significative supplémentaire (avec un seuil minimal de deux).
Une compression de plus de 20 % de la largeur robuste près de la borne haute
est également rejetée.
Le meilleur finaliste doit améliorer la largeur retenue de plus de
`ghs-min-gain` relativement au meilleur état examiné.

Avant chaque recherche GHS, BP est remonté jusqu’à la **plus petite valeur RGB
strictement positive**, tous canaux confondus. Les zéros existants sont ignorés.
La transformation commune est `max(0,(x-BP)/(1-BP))` : les valeurs égales à BP
rejoignent zéro, les valeurs supérieures restent positives. Il n’y a plus de
marge de classes ni de condition de gain supplémentaire pour appliquer BP.
Un support positif constant n’est pas annulé. La correction est recalculée
sur les pixels courants à chaque passage, indépendamment du pic détecté.

Les arrêts normaux sont : distribution constante, absence de
finaliste admissible ou gain marginal insuffisant, et limite d'itérations.
Une exception de calcul ne devient jamais un arrêt de convergence.

## Égalisation partielle de l’histogramme

Après les recherches GHS et avant l’expansion finale de dynamique, une courbe
CDF globale redistribue les intensités pour réduire leur concentration. L’option
`--ghs-histogram-strength` vaut 0,7 par défaut : 0 désactive l’opération, 1 applique
toute la courbe construite. Ce réglage intervient après la recherche RANGE.

Les effectifs bruts de luminance sont plafonnés à
`ghs-histogram-clip * effectif_moyen` (facteur 4 par défaut, de 1 à 16).
L’excès est réparti uniformément entre les classes. La CDF normalisée qui en
résulte est interpolée entre 0 et 1, puis mélangée à l’identité :

```text
T(Y) = (1-strength)*Y + strength*CDF_plafonnée(Y)
```

Le plafonnement borne la pente de la courbe, afin d’éviter l’amplification
arbitraire d’un pic de fond très étroit. Il ne s’agit ni d’une égalisation locale
par tuiles ni d’une garantie d’histogramme parfaitement plat. Le gain `T(Y)/Y`
est commun aux RGB et limité pour qu’aucun canal ne dépasse 1 ; les rapports
RGB restent conservés. Les zéros restent nuls et une luminance constante est
préservée. Cette étape peut aussi amplifier le bruit ; le rapport
`histogram_balance` conserve les métriques avant/après, le plafond, la force et
la fraction de pixels dont le gain a été limité par le gamut. L’histogramme
intermédiaire est enregistré et les encarts rappellent les deux réglages.
En mode `piecewise`, un essai qui élargit le pic initial de plus de 1,5 fois
est rejeté ; voir [la conservation de la forme](ghs-histogram-shape.md#13-conservation-de-la-forme).
La boucle de dynamique, la chroma optionnelle et le GHS final de présentation
interviennent ensuite, avant la recomposition stellaire.

## Boucle complémentaire d’expansion de la dynamique

Après la recherche RANGE, une seconde boucle vérifie l’étendue réelle
`max(RGB)-min(RGB)` sur tous les pixels et canaux, en unités `[0,1]`. La cible
`--ghs-dynamic-target` vaut `1.0` par défaut ; `0.8` est également possible.
Ce critère est distinct de la largeur robuste de RANGE.
Il mesure les bornes occupées, sans imposer une répartition uniforme ; un pixel
extrême peut donc suffire à étendre cette mesure.

Tant que l’étendue est inférieure à la cible, chaque passage :

1. Recalcule et applique BP sur le premier RGB strictement positif.
2. Mesure l’étendue et le maximum après cette correction.
3. Multiplie tous les canaux par le même gain, au plus 2, limité par le rapport
   cible/étendue et par `1/maximum` pour rester dans le gamut.
4. Recalcule l’histogramme et enregistre BP, gain et étendues avant/après.

La boucle s’arrête à la cible (tolérance absolue de huit epsilon float32), sur
absence de progression ou distribution constante, ou à la limite configurée
par `--ghs-dynamic-max-iterations` (32 par défaut, de 1 à 64). Une image constante
reste intacte ; le rapport indique explicitement si la cible n’a pas été atteinte.
Il s’agit d’une expansion **linéaire commune** après les GHS, sans nouvelle
recherche D/B/SP et sans écrêtage supérieur volontaire. Les gardes d’amplification
de bruit de la recherche GHS ne bloquent pas cette phase : elle amplifie aussi
le bruit présent. Les métriques finales et celles de `post_ghs` permettent de
comparer ces effets. La chroma éventuelle, le GHS final et la fusion viennent ensuite ; la
marge de fusion `ghs-headroom` peut réduire l’étendue du fond dans le rendu étoilé.

Le rapport conserve `iterations` pour les recherches GHS, `blackpoint_iterations`
pour leurs corrections BP et `dynamic_range` pour la seconde boucle. Les
histogrammes intermédiaires incluent ces transformations et les encarts des
figures distinguent les deux boucles.

## Chroma optionnelle

`off` conserve le rendu de référence Siril. `balanced/enhanced` renforcent la
distance au gris moyen RGB d'au plus 10 % / 25 %, avec rampe entre 2 % et 10 %
d'intensité et atténuation des hautes lumières. Un gain commun préserve la
direction des écarts RGB au gris et la moyenne RGB. Il est borné pour qu'aucun
canal ne parcoure plus de la moitié de sa distance à `0` ou à `1` : un canal
faible `c` reste au moins à `c/2`, à l'arrondi float32 près, et un pixel dont
un canal vaut déjà `0` ou `1` garde un gain unité et reste inchangé. Avec la
seule borne du gamut (gain réduit jusqu'à ce qu'un canal touche `0` ou `1`),
le canal faible des régions très colorées serait fixé exactement à `0` et
perdrait sa texture avant la présentation.

L'écart entre les deux bornes dépend de la dominante colorée de l'entrée.
Mesures sur l'entrée de cette étape, capturée pour une image réelle (M33,
FWHM `3,4` pixels : médiane sur les 50 étoiles les plus brillantes de la couche
étoiles linéaire, déduite de l'aire au-dessus de la mi-hauteur, qui vaut
`π (FWHM/2)²` pour une étoile gaussienne ; l'ajustement PSF de Siril donne
`4` à `4,5` pixels). Deux entrées ont été capturées : « après étalonnage »,
avec correction du gradient et étalonnage photométrique, et « sans
étalonnage », sans l'une ni l'autre ; correction des aberrations,
déconvolution et débruitage étaient désactivés dans les deux cas. Aucune n'a
donc reçu la restauration, active par défaut. Une troisième entrée, restaurée,
provient d'un composite HOO (puce « composite HOO » ci-dessous). Les
chromaticités normalisées d'un pixel sont `R/(R+G+B)`, `G/(R+G+B)` et
`B/(R+G+B)` ; l'écart entre la plus grande et la plus petite mesure sa
saturation. Un pixel noir (`R+G+B` nul) a un écart nul (dénominateur porté à
`1e-6`) et entre dans la médiane. Cette médiane, sur tous
les pixels de l'image, vaut `0,10` après étalonnage photométrique et `0,42`
sans étalonnage (forte dominante).

- **après étalonnage photométrique** (cas courant : l'étape est active par
  défaut dans `postProcess`) : la seule borne du gamut ne limite le gain que
  sur environ `0,03 %` des pixels. Les deux bornes donnent alors, aux arrondis
  de mesure près, le même écart chromatique ajouté. La texture du canal faible,
  rapportée à sa valeur d'entrée, vaut avec chacune des deux bornes `97,1 %` en
  `enhanced` et `98,8 %` en `balanced` : cette perte vient de la variation du
  gain avec l'intensité dans la rampe de 2 % à 10 %, où se trouvent la
  quasi-totalité des pixels mesurés (intensité médiane `0,035`), et non de la
  borne. La part des pixels dont un canal vaut `0` ou `1` est de `0,100 %` à
  l'entrée et avec la borne à mi-distance, et, avec la seule borne du gamut,
  de `0,103 %` en `enhanced` et `0,101 %` en `balanced` ;
- **composite HOO** (fond neutralisé par décalage, sans SPCC ni gain, voir
  [la photométrie](photometry.md#composite-rgb-des-filtres-etroits)) : les
  bornes y agissent aussi peu que dans le cas courant, mais surtout parce que
  la chroma y agit peu. Sur l'entrée restaurée d'une mosaïque réelle de
  nébuleuse en émission, l'intensité médiane de l'image vaut `0,008` (`0,045`
  pour l'entrée M33 étalonnée) : `95,5 %` de l'image est sous le seuil de 2 %,
  garde un gain unité et reste inchangée. Les `4,5 %` restants sont presque
  tous (`99,95 %`) dans la rampe de 2 % à 10 %, où le gain ajouté moyen vaut
  `0,017` (`balanced`) et `0,041` (`enhanced`), environ un sixième du gain
  nominal `0,10` / `0,25`. La médiane de l'écart max−min vaut `0,06` sur tous
  les pixels et `0,13` sur ceux d'intensité supérieure à 2 %. Sur ces
  derniers, la borne à mi-distance n'agit que sur
  `0,050 %` (`balanced`) et `0,066 %` (`enhanced`) des pixels, la seule borne
  du gamut sur `0,037 %` et `0,055 %` ; sur tous les pixels, ces parts tombent
  à `0,002 %` ou `0,003 %` ;
- **sans correction du gradient ni étalonnage photométrique** : en
  `enhanced`, la seule borne du gamut fixe un canal à `0` sur la moitié des
  pixels. La borne à mi-distance n'en fixe aucun. Elle garde `75 %` de l'écart
  chromatique ajouté par la seule borne du gamut en `enhanced` et `92 %` en
  `balanced`. La texture du canal
  faible vaut `50 %` en `enhanced` (`11 %` avec la seule borne du gamut) et
  `58 %` en `balanced` (`74 %` avec la seule borne du gamut : la borne à
  mi-distance est atteinte avant celle du gamut et limite donc davantage de
  pixels).

Grandeurs mesurées :

- **écart chromatique ajouté** : `chroma_mean_change` de `color_drift`,
  moyenne de l'augmentation de l'écart max−min des chromaticités normalisées,
  sur les pixels que la seule borne du gamut ne limitait pas ;
- **texture du canal faible** : écart-type du minimum RGB de chaque pixel,
  recalculé dans chaque image, diminué de son lissage gaussien (σ = 3 pixels),
  rapporté à la même grandeur sur l'entrée. Le masque est calculé une fois sur
  l'entrée et sert à toutes les variantes comme au dénominateur : intensité
  (moyenne RGB) supérieure à 2 % et écart max−min des chromaticités
  normalisées supérieur à son 90e centile sur l'image d'entrée. Sur ces
  entrées non débruitées, cette grandeur comprend aussi le bruit du canal
  faible : elle ne permet pas, à elle seule, de distinguer la conservation des
  détails de celle du bruit.

Un gain calculé sur l'image lissée a aussi été essayé sur la même entrée pour
garder davantage de texture du canal faible : lissage gaussien de σ = 1 FWHM,
borne à mi-distance prise au minimum local, et par pixel une borne de sécurité
proche du gamut. Après étalonnage, la texture passe à `101 %` en `enhanced` et
`100 %` en `balanced`, contre `97 %` et `99 %` avec la borne à mi-distance.
Sans étalonnage, elle passe à `78 %` et `79 %`, contre `50 %` et `58 %` :
l'objectif de `95 %` fixé avant l'essai n'est pas atteint. Ces deux mesures ne
garantissent rien pour d'autres images. La variante n'est pas retenue, vu son
coût : l'étape deviendrait spatiale, la FWHM devrait être acheminée jusqu'à
l'AutoGHS, et le minimum local de la borne serait indispensable. Sans lui, sur
un bord net synthétique rouge/gris (FWHM `3` pixels, et non sur M33), un halo
de sursaturation apparaît en `enhanced` jusqu'à 2 FWHM du côté coloré du bord.

Comme chaque canal garde au moins la moitié de sa marge, une entrée dans
`[0,1]` donne une sortie dans `[0,1]` : la projection finale sur `[0,1]` ne
retire que l'arrondi éventuellement présent à l'entrée, que la validation RGB
refuserait avant le GHS de présentation. Comme pour la couleur finale, un écart
à `[0,1]` de plus de huit epsilon float32 (`9.5e-7`), en entrée ou avant la
projection, arrête l'étape avec une erreur au lieu d'être écrêté. Le remplacement de cette
chroma par la couleur finale, et le cas d'une reprise `--color-only`, sont
décrits avec [la couleur finale](final-color.md#4-algorithme-et-limites).
C'est une saturation **dans les coordonnées RGB du FITS**, expérimentale,
non une conversion OKLab, sRGB ou une restitution perceptuelle calibrée.
Les tests vérifient gris, direction, gamut et diagnostic de chromaticité ;
le défaut reste `off` en attente de qualification visuelle plus étendue.

<a id="ghs-final-de-presentation"></a>

## GHS final de présentation

Après la recherche principale, l'égalisation, l'expansion et la chroma,
`GHSOptimizer.final_stretch` délègue au moteur `ProtectedGHSFinalizer`.
La [recherche finale D/B/SP/HP protégée](ghs-highlight-protection.md) utilise les
pixels RGB, des régions fixes et une validation complète du fond et de sa fusion.
Le classement combine contraste diffus, visibilité par rapport au fond et aux
hautes lumières, bruit et régression robuste de la queue logarithmique.
Le RMS relatif est pondéré par `--ghs-log-rms-weight 2`,
la pente par 0,15, et la fenêtre peut s'étendre à 0,875 si le support le permet.
Le meilleur score admissible est choisi après réévaluation des trois finalistes
sur tous les pixels. SP est exploré jusqu'à P90 ; LP reste à zéro.
La page spécialisée définit les régions,
le score borné d'histogramme et ses cas non mesurables.
Elle remplace l'application systématique de la courbe finale fixe.
`--ghs-final-strength` borne D dans `[0,10]` (défaut 1,25 ; zéro désactive).
Une largeur robuste inférieure ou égale à `1e-7` conserve la distribution.

Le mode comparatif `--ghs-final-mode fixed` utilise B=SP=LP=0 et HP=1.
Pour le transfert scalaire, avec `a = exp(D) − 1`, sa courbe vaut
`T(x) = (1 − exp(−a × x))/(1 − exp(−a))` pour D>0, et l'identité pour D=0.
RGBBlend adapte le résultat lié ; cette formule n'est pas trois transferts RGB
indépendants. Ce mode fixe n'est pas soumis aux gardes de présentation et peut
amplifier davantage le bruit et compresser les hautes lumières.

`presentation_stretch` consigne les paramètres et mesures, ainsi que le statut
`applied`, `disabled`, `constant distribution` ou `no admissible improvement`.
`chroma_diagnostics` reste mesuré avant cette dernière passe. Celle-ci n'ajoute
pas d'acceptation à `iterations` : les figures indiquent séparément D/B/SP/HP.
Les histogrammes et `final` portent sur le fond retenu après cette étape.

<a id="cpu-cuda-et-ressources"></a>

## CPU, GPU et ressources

`ComputeBackend` délègue le choix et le précontrôle à
[`TorchComputeBackend`](torch-compute.md), commun aux autres calculs PyTorch :
`auto` choisit CUDA, puis MPS (GPU Apple), sinon le CPU NumPy. Ce choix et
la vérification mémoire ont lieu avant StarNet. PyTorch est déjà installé pour
la restauration : AutoGHS n'a pas de dépendance GPU propre.

Le budget est estimé à 16 tableaux RGB float32 plein champ plus 12 temporaires
RGB float64 de bloc. Le budget du bloc vient de `--ghs-quartile-block-pixels`
(262144 pixels par défaut). La géométrie réelle du FITS inclut les effets de
mosaïque et de recadrage ; 20 % de la mémoire libre reste disponible. Elle est
mesurée après avoir rendu au pilote les
[réserves GPU inutilisées](compute-backend.md#réserves-gpu-rendues-au-pilote).
Sur CUDA, la transformation par blocs a mesuré un pic de 12,6 tampons de bloc
float64. L'excédent, environ 4 Mo avec le bloc par défaut, reste couvert par la
marge de 20 %. Sur MPS, les temporaires sont en float32 : l'estimation y est
majorante.

Le moteur conserve ses états image sur le GPU, transfère les histogrammes et
résumés compacts pour la recherche, puis récupère le résultat accepté. La
notation des candidats sur échantillon reste sur CPU. Les calculs de
séparation, de rendu stellaire, les E/S et les figures restent CPU ou dépendent
de StarNet. `--compute-backend` ne force pas le moteur StarNet. `auto` choisit
CPU si le précontrôle échoue ou si le budget dépasse 80 % de la mémoire libre.

### Reprise sur manque de mémoire GPU

Si une allocation échoue ensuite par manque de mémoire GPU,
`GHSOptimizer.optimize` reprend une seule fois tout le moteur GHS sur CPU. Le
manque est reconnu par `torch.OutOfMemoryError` sur CUDA, ou par le message
« MPS backend out of memory » sur MPS. La reprise part de l'entrée linéaire et
des mêmes étoiles rendues. Les images des essais interrompus sont libérées
avant de vider la réserve PyTorch. StarNet n'est pas relancé et aucun candidat
partiel n'est publié. Le backend effectif devient CPU ; `backend_fallback`
consigne le périphérique d'origine (`from`) et la cause. La reprise n'a lieu
qu'en `auto` : les autres erreurs, le manque de RAM hôte et un choix interne
`cuda` ou `mps` forcé se propagent sans reprise.

### Précision

Sur **tous** les moteurs, la recherche RANGE et le
[GHS final de présentation](#ghs-final-de-présentation) travaillent sur une
image float32 : leurs courbes sont calculées en float32. La recherche de la
droite logarithmique calcule ses courbes en float64 par la
[transformation par blocs](ghs-quartiles.md#33-mémoire-cpu-et-cuda) : la
notation sur échantillon, exécutée par NumPy sur CPU, l'est sur tous les
moteurs ; les validations sur tout le champ et le rendu retenu, exécutés sur le
moteur choisi, le sont sur CPU et CUDA. Les GPU Apple n'exécutent pas de
float64 : sur MPS, seule la partie exécutée sur le GPU, c'est-à-dire ces
validations, ce rendu et les autres tableaux float64 transmis au GPU, passe en
float32. C'est la seule différence de précision propre à MPS.

En float32, `ghs_transfer` calcule l'écart `x - SP` sans arrondir SP en
float32 : SP est scindé en sa valeur float32 et un reste exact, soustraits
l'un après l'autre ; de même pour LP et HP. Sans cette séparation, l'arrondi de
SP multiplié par la pente d'une courbe raide atteint `6e-5` (D=10, B=15,
SP=0,2). Avec elle, l'écart mesuré à la référence float64 est d'au plus
`1.01e-6`. Les tests de la courbe appliquent une tolérance de `2e-6`. Le
contrôle d'installation macOS l'applique aussi à un étirement RGB, pour le seul
cas D=2, B=15, SP=0,12. La séparation s'applique à tout calcul float32 : sur
CPU et CUDA, elle rapproche aussi du float64 les courbes de RANGE et de la
présentation. Le calcul float64 ne l'utilise pas et reste inchangé.

L'écart float32 de `ghs_rgb` à sa référence float64 a été mesuré **courbe par
courbe**, sur une image RGB synthétique, pour deux grilles :

- les quatre concentrations de la [recherche RANGE](#recherche-et-convergence)
  (B = 15, 5, 2 puis 0, D de 0,25 à 6, HP = 0,9 ou 1) ;
- celles de la présentation (B = 0, 2, 5, 10, 15, D jusqu'à 5, HP de 0,3 à 1).

Pour B ≥ 2, l'écart reste sous `2e-5` ; il vient de l'arrondi de la luminance
près de SP. Cette borne couvre les courbes de la droite logarithmique (B = 15
ou 5), seules à passer de float64 à float32 sur MPS. Pour B = 0, utilisé à
partir du quatrième passage RANGE et essayé par la présentation, l'écart
atteint `3.7e-3` (RANGE, D=6) sur environ 3 pixels sur 100 000, et `2.4e-4` sur
la grille de présentation. Ces pixels ont un canal dont l'étirement lié touche
la saturation. Le poids RGBBlend `(1 - I) / (L - I)`, où L est le canal lié et
I le canal indépendant, y est mal conditionné : L et I sont tous deux proches
de 1, et l'arrondi float32 de L, de l'ordre de `6e-8`, est amplifié par
`1 / (L - I)`. Le conditionnement est le même en float64, mais son arrondi,
environ `1e-16`, y rend l'erreur négligeable. Ces deux étapes calculant en
float32 sur tous les moteurs, cet écart n'est pas propre à MPS ; il est accepté.

L'effet de MPS sur toute l'étape a été mesuré sur deux images réelles. La
chaîne complète a été exécutée par PyTorch sur CPU avec les règles de MPS
(transformation sur tout le champ en float32), puis comparée au chemin CPU
habituel (NumPy : float32 pour RANGE et la présentation, float64 pour les
blocs). Couleur finale activée, les décisions
du journal sont identiques (104 et 108 lignes). Le rendu publié diffère au plus
de `2.6e-5` (centile 99,99 : `3.6e-7`) sur un champ de galaxie d'environ
7 mégapixels, et de `9e-6` (centile 99,99 : `2.9e-6`) sur un champ de
nébuleuse d'environ 31 mégapixels. Les critères, fixés avant la mesure et
appliqués à chaque image, portaient sur l'écart absolu par valeur RGB du rendu
AutoGHS et du rendu publié : décisions identiques, écart maximal au plus `4e-3`
et centile 99,99 au plus `1e-4`. Les deux images les respectent. Cette
émulation ne reproduit pas les fonctions mathématiques de Metal.

### Opérations tableau

PyTorch n'intercepte pas les appels `np.*` sur ses tenseurs. Le moteur appelle
donc l'espace de noms `xp` du backend : NumPy sur CPU, `TorchArrayAPI` sur GPU.
Une opération absente de `TorchArrayAPI` échoue au lieu d'être convertie
implicitement vers NumPy. Ses conventions (histogrammes, recherche triée,
interpolation, tris stables) sont décrites dans les
[contrats numériques PyTorch](torch-compute.md#3-contrats-numériques).

### Mémoire hôte et vérifications

La mémoire CPU peut dépasser plusieurs copies du FITS et de ses extensions.
Les mesures des finalistes impliquent des parcours complets de l'image ; le
nombre de candidats pleinement évalués reste limité.

Les tests exécutent le chemin PyTorch sur des tenseurs CPU, en interdisant
toute conversion implicite vers NumPy. Ils retrouvent les décisions du chemin
NumPy et ses rendus à `1e-6` près. Les tests de la courbe float32 appliquent une
tolérance absolue de `2e-6` par rapport à la référence float64 ; elle ne couvre
pas le rendu RGB général, dont les écarts mesurés sont détaillés dans la
section [Précision](#précision). Un essai complet sur CUDA (image RGB d'environ
31 mégapixels, carte de 8 Go) prend les mêmes décisions que l'ancien moteur
CuPy, à l'ordre près de deux validations. Les rendus finaux y diffèrent au plus
de `3.3e-5`, en moyenne de `1e-6`. L'étape a duré 1131 s, dont 626 s pour la
recherche de la droite logarithmique. Aucune exécution MPS n'a été faite sur
matériel Apple dans ces validations. Le contrôle d'installation macOS compare
une courbe GHS MPS à la référence CPU (voir [installation Mac](../install_macos/README.md)).

Références : [étirements Siril](https://siril.readthedocs.io/en/stable/processing/stretching.html),
[tutoriel GHS](https://siril.org/fr/tutorials/ghs/),
[guide de rendu final](auto-ghs.md), [étoiles et fusion](star-rendering.md).

Les figures de diagnostic affichent les effectifs uniquement sur un axe Y
logarithmique, avec graduations en puissances de 10. Les classes vides sont
masquées sans pseudo-effectif ; X reste l'intensité linéaire. Le panneau des
effectifs linéaires est supprimé. Cette présentation reste indépendante du
`log1p` interne utilisé pour analyser les pics.

La synthèse sans étoiles montre l'entrée, une étape intermédiaire et la sortie ;
la synthèse avec étoiles montre le rendu recomposé. Une
[série des essais majeurs](ghs-histogram-shape.md#15-série-de-graphiques-exclusivement-logarithmiques)
ajoute les passages acceptés et les meilleurs rejets consignés, avec paramètres,
verdicts, courbe lissée et morceaux lorsqu'ils sont disponibles. Les histogrammes
estimés sont signalés. La galerie et son manifeste utilisent exclusivement des
mesures CPU, sans conserver les images candidates sur GPU.

Un encart rappelle l’objectif RANGE et résume la boucle GHS : recherches
ayant évalué des candidats / limite configurée, GHS acceptés, recherches sans
application, nombre de candidats examinés et corrections du point noir appliquées.
Il indique la raison d’arrêt et la largeur initiale/finale du critère, avec son
gain relatif si la largeur initiale est positive. Ces mesures concernent le fond
avant fusion, y compris sur la figure avec étoiles. Un arrêt avant toute recherche
(distribution constante) compte zéro recherche ; la chroma ne compte
pas comme une itération GHS. Les données absentes ne sont pas remplacées par zéro.

<a id="etirements-successifs-des-quartiles-centraux"></a>

## Étirements successifs de la droite logarithmique

Après la présentation protégée, `LogHistogramRenderer` utilise par défaut
`ShapeGHSProcessor` pour explorer plusieurs chemins GHS avec une référence de
forme fixe. La spline mesure l'enveloppe dès la sortie du pic, et les morceaux
la couvrent sans sauter de bosse. Le score plafonne la récompense de
contraste/bruit à 100 %, récompense l'ouverture de l'objet détecté, de ses
parties étendues et de sa faible émission reliée, et pénalise progressivement
les déformations, les bosses, l'élargissement du pic initial, la compression
du ciel, les pixels devenus quasi noirs, la saturation et la compression
brillante. Les objectifs à 0,8 (mesuré sur max(R,V,B)) et 0,875 sont des
bonus bornés ; le déplacement du pic départage les qualités égales.
Les [mesures, formules et options](ghs-histogram-shape.md) sont décrites séparément.

Le mode explicite `--ghs-histogram-model line` compare les recherches de
longueur et de niveau de `LogSpanGHSProcessor` et `QuartileGHSProcessor`, puis
une reprise stratifiée si leurs objectifs restent incomplets. Il conserve
ses [critères et budgets historiques](ghs-quartiles.md).
Cette phase est désactivée en mode fixe et avec force finale nulle.
