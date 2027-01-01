# Filtrage par les profils stellaires

[Documentation](../../../../README.md) › [lightProcess](../../README.md) › [Filtrage](../README.md) › [Stacking](README.md)

Étape du processus : [01 — calibration](../../../../process/01_calibration.md).


Le traitement mesure l’étalement et la forme des étoiles dans les pixels des
poses encore retenues. Il complète les mesures Siril sans exiger un nombre
d’étoiles élevé. Il s’applique dans `03_quality`, avant pondération et
rééchantillonnage, avec ou sans Drizzle.

## Choix de la méthode et littérature

La méthode associe un rayon de flux R80 à des moments d’ordre deux fenêtrés.
Ce choix vise les profils larges, allongés ou à plusieurs composantes.
Il ne prétend pas identifier la cause physique du défaut.

- Les moments fenêtrés permettent de mesurer la taille et l’orientation des
  sources tout en limitant l’influence du bruit extérieur. Les formules de
  covariance et d’axes sont décrites dans la documentation primaire de
  [SExtractor, *Windowed positional parameters*](https://sextractor.readthedocs.io/en/latest/PositionWin.html).
- Une courbe de croissance mesure le flux dans des ouvertures concentriques,
  après soustraction du fond. Elle permet de définir un rayon contenant une
  fraction donnée du flux. Voir
  [Photutils, *CurveOfGrowth*](https://photutils.readthedocs.io/en/stable/api/photutils.profiles.CurveOfGrowth.html).
- [Gillis et al. (2020), *Validation of PSF models for HST and other space-based observations*](https://academic.oup.com/mnras/article/496/4/5017/5861948)
  montrent notamment qu’une mesure concentrée sur le cœur peut manquer des
  défauts dans les ailes. Leur étude confronte aussi les mesures aux effets
  d’étoiles binaires, de fond et de guidage. Elle motive ici l’emploi de mesures
  complémentaires et de nombreuses étoiles ; son modèle optique HST n’est pas
  utilisé dans le code.

L’association R80/moments et les seuils ci-dessous sont un choix d’ingénierie
pour ce traitement. Les sources ne démontrent pas qu’elle est universellement
la plus performante et ne prescrivent pas ces seuils.

| Approche | Utilité et limite dans ce traitement |
|---|---|
| Nombre d’étoiles | Indice indirect ; un défaut peut garder un comptage ordinaire |
| Plafond FWHM fixe | Simple, mais dépend de l’échantillonnage et de la limite choisie |
| Ajustement d’un profil simple contre un profil double | Suppose une forme et une séparation adaptées ; peut manquer des traînées ou plusieurs composantes |
| R80 et moments sur plusieurs étoiles | Mesure directement l’étalement et l’allongement, sans imposer deux pics ni ajuster un modèle double |

## Mesures sur les pixels

`measure_stellar_profiles()` dans [lib/stellar_quality.py](../../../../../lib/stellar_quality.py)
reçoit un `SequenceImage` et lit son `processing_path`. Les FITS sont ouverts
en lecture seule. Les images RGB sont moyennées sur leurs canaux ; les CFA
sont moyennées par cellules 2 × 2 pour supprimer la modulation de la mosaïque.
Les rayons et coordonnées rapportés sont ramenés aux pixels natifs.

Le traitement sélectionne jusqu’à huit étoiles brillantes par secteur d’une
grille 3 × 3, soit 72 au maximum. Les pics proches partagent une même zone de
mesure : les composantes d’un dédoublement ne sont pas séparées artificiellement.
Les pixels non finis et les zones saturées sont écartés. Le seuil de saturation
provient de `SATURATE`, sinon du maximum du type entier ; pour les flottants
normalisés dont le maximum vaut exactement 1, cette valeur est utilisée.

Le fond local est un plan ajusté dans une couronne extérieure, avec trois
itérations de rejet à trois dispersions robustes. Il faut un pic à dix fois
le bruit du fond et un flux d’ouverture à cinquante fois le bruit intégré
approximatif. Les flux négatifs après soustraction du fond ne sont pas ramenés
à zéro, pour limiter le biais positif du bruit.

Une fenêtre gaussienne large sert au centrage et aux moments. Son sigma vaut
la médiane des FWHM Siril des poses restantes, avec un minimum de trois pixels
natifs. Contrairement à la fenêtre adaptative de SExtractor, cette largeur est
commune à la sélection pour conserver des mesures comparables et inclure les
composantes voisines. L’ouverture de flux s’étend à trois sigmas.

Pour chaque étoile sont conservés :

- `r80` : rayon contenant 80 % du flux mesuré dans cette ouverture finie,
  avec une intégration par sous-pixels 4 × 4 ;
- `size` : racine de la trace de la covariance fenêtrée, pour diagnostic ;
- `elongation` : rapport grand axe/petit axe, obtenu par les valeurs propres
  de cette covariance ;
- `e1`, `e2` : composantes d’ellipticité, utilisées pour vérifier l’orientation ;
- les coordonnées natives et le secteur du champ.

Une mesure qui se recentre trop loin, produit une covariance invalide ou dont
le R80 atteint 80 % du rayon d’ouverture n’est pas retenue. Il faut au moins
12 étoiles mesurables dans au moins trois secteurs pour caractériser une pose.

## Décision de rejet

`filter_stellar_profiles()` et `classify_stellar_profiles()` dans
[lib/quality_filter.py](../../../../../lib/quality_filter.py) appliquent les décisions.
Ils analysent uniquement les poses indépendantes encore retenues, sans les
répétitions de pondération. Les médianes par image servent à établir la référence.

Les groupes de comparaison ont les mêmes dimensions, organisation des canaux,
mosaïque, binning, taille de pixel et filtre. Une variation de focale de 2 %
autour de la première focale du groupe est admise pour les raffinements
astrométriques. Les métadonnées absentes doivent être absentes des deux côtés.
Il faut au moins huit poses mesurées dans le groupe.

Les deux seuils sont calculés une seule fois, avant les rejets de profils :

```text
dispersion = 1,4826 × médiane des écarts absolus à la médiane
seuil R80 = max(médiane R80 + k × dispersion R80, 1,25 × médiane R80)
seuil allongement = max(médiane allongement + k × dispersion allongement, 1,5)
```

Le coefficient `k` vaut 3 par défaut. Une pose est rejetée si au moins 60 %
de ses étoiles, réparties dans au moins trois secteurs, dépassent strictement
le seuil R80. Le critère d’allongement demande en plus que ces étoiles soient
orientées à moins de 30° de la direction collective, modulo 180°.
Cette direction provient des médianes de `e1` et `e2`.

Les marges de 25 % et le rapport minimal de 1,5 empêchent une dispersion quasi
nulle de rendre la sélection excessivement sensible. Une étoile double isolée
ne suffit pas à rejeter une pose.

Ces deux seuils sont relatifs à la série : une série entièrement traînée les
passe. Un **plafond absolu d’allongement cohérent** s’y ajoute. Il porte sur
l’ellipticité médiane de la pose, `e = (e1, e2)` médians, dont le rapport des
axes vaut :

```text
allongement cohérent = √((1 + |e|) / (1 − |e|))
pose rejetée si allongement cohérent > plafond (1,32 par défaut)
```

Des étoiles allongées dans des directions dispersées, comme avec des
aberrations de champ, donnent une ellipticité médiane faible : elles ne
dépassent pas le plafond. Une traînée ou un bougé, qui allongent toutes les
étoiles dans le même sens, le dépassent. Ce plafond s’applique aussi aux poses
d’un groupe trop petit pour avoir une référence. Sans dimension, il ne dépend
ni de la focale ni de l’échantillonnage. La valeur 1,32 correspond à une
rondeur de 0,65 mesurée indépendamment par les moments d’ordre deux du cœur
des étoiles (pixels au-dessus de 20 % du pic). Sous cette rondeur, les étoiles
sont visiblement allongées. C’est un choix d’étalonnage sur des poses réelles,
non une valeur prescrite par la littérature.

Si toutes les poses encore retenues dont l’allongement cohérent est mesurable
dépassent le plafond, celui-ci les supprimerait toutes. Leur allongement peut
venir de l’instrument (capteur incliné, collimation), de l’atmosphère
(dispersion près de l’horizon) ou d’une traînée de suivi identique sur toutes
les poses ; le relèvement ne dépend pas de ces causes, dont le
[diagnostic](#diagnostic-de-la-cause-de-lallongement) n’est qu’un indice.
Le plafond est alors relevé, pour cette sélection seulement, à la
meilleure valeur plus 0,05. La meilleure valeur est le minimum fini des
allongements cohérents parmi les poses non rejetées par les critères
relatifs, tous groupes de comparaison confondus. Le plafond relevé s’applique
à toutes les poses mesurées de la sélection : celles proches de la meilleure
sont gardées, les plus allongées restent écartées. Sans valeur finie retenue,
le plafond reste inchangé. Le journal émet un avertissement et le rapport HTML
l’affiche, avec le plafond relevé et la meilleure valeur : le stack peut
rester allongé. Tant qu’au moins une pose encore retenue passe sous le
plafond, celui-ci s’applique tel quel. La marge de 0,05 est un choix, non un
étalonnage, et ce relèvement n’a été vérifié que sur des séries synthétiques.

Quand le plafond est relevé, l’allongement est commun à la série, et le
rapport des axes mêle alors cet allongement et la turbulence. Une turbulence
ronde de variance s² ajoute s² aux deux valeurs propres λ1 ≥ λ2 de la
covariance : la part anisotrope λ1 − λ2 ne change pas, mais le rapport des
axes baisse quand la turbulence empire. La meilleure valeur est donc souvent
celle de la pose la plus floue, et le plafond relevé écarterait les poses
plus nettes. Une garde l’évite, en régime relevé seulement : une pose que seul
le plafond écarte est conservée si une pose retenue du même groupe de
comparaison a ses deux valeurs propres supérieures ou égales, sans
tolérance, et une part anisotrope λ1 − λ2 au moins égale à celle de la pose
divisée par 1,1 (tolérance de 10 % sur cette seule part). Les références
sont les poses non rejetées juste après l’application du plafond relevé ;
leur liste reste fixe pendant la garde, et une pose conservée ne sert pas de
référence aux suivantes. Les valeurs propres viennent de la taille médiane
(√(λ1 + λ2)) et de l’ellipticité médiane de la pose. Elles sont corrigées de
la fenêtre gaussienne de dispersion σw des moments, selon l’inversion
λ = 1 / (1/λmesurée − 1/σw²), exacte pour une étoile gaussienne sans
troncature ; la mesure coupe les poids à 3σw et travaille sur des pixels,
la correction est donc approchée. Sans taille ni fenêtre, ou si une valeur
mesurée atteint σw², la pose reste écartée. Le rapport JSON compte ces
poses (`elongation_cap_readmitted`) et nomme pour chacune la pose retenue qui
la couvre (`elongation_cap_dominated_by`) ; le journal et le rapport HTML en
donnent le nombre. Hors relèvement, le plafond reste un rapport des axes : une
traînée commune qui place la série de part et d’autre de 1,32 écarte encore
les poses les plus nettes. Sur les séries réelles, appliquée partout, cette
garde aurait réadmis la plupart des poses traînées d’une série dont le rejet
améliorait la rondeur du stack ; elle est donc limitée au régime relevé. Elle
n’a été vérifiée que sur des étoiles synthétiques.

Un même défaut peut satisfaire plusieurs critères ; les logs comptent le
retrait une seule fois, dans l’ordre R80, allongement cohérent, puis plafond.

### Diagnostic de la cause de l’allongement

Quand au moins une pose dépasse le plafond initial, le programme propose une
cause probable, sans changer aucune décision. Il s’appuie sur trois
signatures, calculées sur les étoiles déjà mesurées et sur l’en-tête FITS :

- **motif dans le champ** : l’ellipticité complexe des étoiles est ajustée
  par moindres carrés selon `e = a + b r² e^{2iφ}`, où `r` est la distance
  au centre divisée par la demi-diagonale de l’image et `φ` l’angle de la
  position depuis l’axe x. `a` et `b` sont complexes : `a` est commun à tout
  le champ ; seule la partie réelle de `b` est conservée (positive : motif
  radial, négative : tangentiel). La dispersion des médianes des neuf
  secteurs demande au moins 12 étoiles et trois secteurs d’au moins trois
  étoiles. Les médianes sectorielles sont prises composante par composante.
  La variance sectorielle est la moyenne des distances complexes au carré
  de ces médianes à leur moyenne. On lui soustrait un terme de bruit, on
  borne le résultat à 0, puis sa racine carrée donne la dispersion. Ce terme
  vaut le carré de 1,4826 fois la médiane des distances
  des ellipticités à leur médiane, divisé par N/S, où N compte toutes les
  étoiles mesurées et S les secteurs retenus. La part du motif vaut
  dispersion / (|a| + dispersion). Un mouvement (suivi, bougé) ou
  l’atmosphère allongent les étoiles de la même façon partout ; une
  aberration optique (collimation, inclinaison, courbure de champ) varie
  d’une région à l’autre ;
- **orientation par rapport au ciel**, si l’en-tête porte un WCS céleste
  (World Coordinate System, les métadonnées qui relient les pixels aux
  coordonnées du ciel) : écart du grand axe aux directions est-ouest (axe de
  l’ascension droite, AD) et nord-sud (axe de la déclinaison, Déc) au centre
  de la pose. Avec la latitude (`SITELAT`), la longitude (`SITELONG`) du lieu
  et la date de la pose (`DATE-OBS`), le programme mesure aussi l’écart à la
  direction du zénith, le point du ciel à la verticale de l’observateur, et
  la hauteur de la cible au-dessus de l’horizon, en degrés. L’angle
  parallactique situe cette verticale par rapport au nord céleste ; il se
  calcule à partir du temps sidéral, l’angle de rotation de la Terre par
  rapport aux étoiles, obtenu ici sans table externe ;
- **variabilité entre poses** : coefficient de variation de
  (allongement cohérent − 1) sur toutes les poses mesurées, et cohérence des
  orientations des poses au-delà du plafond (0 dispersées, 1 identiques).

Les critères portent sur les poses dont l’allongement cohérent est fini et
l’orientation mesurée. La variabilité est l’écart type de
(allongement cohérent − 1) divisé par sa moyenne, sur toutes ces poses. Les
autres indices ne portent que sur celles au-delà du plafond initial : la part
du motif est la médiane sur les poses dont le motif est disponible ; la
cohérence est le module de la moyenne de `e^{2iθ}`, où `θ` est l’orientation
du grand axe de chaque pose ; chaque écart à un axe du ciel est la médiane,
modulo 180°, des écarts des poses qui disposent de cet axe. Un axe
indisponible ne satisfait pas le critère d’alignement ; « à moins de 20° »
signifie un écart inférieur ou égal à 20°.

| Cause proposée | Condition, dans cet ordre |
|---|---|
| Optique | Part médiane du motif > 0,5 |
| Poses isolées (bougé, rafale, incident ponctuel) | Une seule pose au-delà du plafond initial, ou plusieurs représentant au plus 10 % des poses mesurées |
| Indéterminée | Cohérence des orientations < 0,8 |
| Dispersion atmosphérique | À moins de 20° du zénith, mais pas des axes AD ou Déc |
| Suivi en ascension droite | À moins de 20° de l’axe AD, variabilité ≥ 0,3 |
| Suivi en déclinaison | À moins de 20° de l’axe Déc, variabilité ≥ 0,3 |
| Suivi (direction constante) | Variabilité ≥ 0,5 |
| Défaut fixe uniforme (astigmatisme, inclinaison, collimation) | Variabilité < 0,3 |
| Indéterminée | Autres cas |

Le journal donne la cause en INFO, et dans l’avertissement d’un plafond
relevé ; le rapport HTML l’affiche avec ses indices, et le rapport JSON garde
pour chaque pose son orientation, son motif (`field`) et ses axes du ciel
(`sky`). Ces seuils sont provisoires, choisis au vu de huit séries réelles,
dont trois seulement ont des poses au-delà du plafond ; les causes optique,
dispersion, déclinaison et défaut fixe ne sont vérifiées que sur des séries
synthétiques. Sans WCS dans l’en-tête des poses
calibrées, l’orientation par rapport au ciel manque et seules la variabilité
et le motif jouent. Un astigmatisme centré, uniforme dans le champ et stable,
est classé « défaut fixe » ; une traînée de suivi régulière d’une pose à
l’autre peut l’être aussi. Le décalage chromatique propre à la dispersion
atmosphérique (rouge et bleu séparés verticalement) n’est pas mesuré. La
hauteur de la cible est seulement rapportée : aucun seuil de hauteur ne
conditionne la dispersion atmosphérique, qui peut donc être proposée même
pour une cible haute. Un alignement sur le zénith n’en est pas une preuve
physique.

| Option | Défaut | Effet |
|---|---|---|
| `--stellar-profile-filter` | Activé | Analyse et filtre les profils |
| `--no-stellar-profile-filter` | — | Désactive la mesure et le rejet |
| `--stellar-profile-sigma` | `3` | Coefficient robuste, fini et strictement positif |
| `--stellar-profile-max-elongation` | `1.32` | Plafond absolu de l’allongement cohérent, relevé si toutes les poses retenues le dépassent ; 0 le désactive, sinon il doit dépasser 1 |

Une erreur de lecture ou un manque d’étoiles rend la mesure **non
concluante** : ce contrôle ne rejette pas la pose sur cette seule base. Un
groupe de moins de huit poses mesurées ne permet pas les rejets relatifs,
mais le plafond absolu d’allongement cohérent s’applique à ses poses, avec
le relèvement décrit plus haut. Le bilan indique le nombre de résultats non
concluants, qui restent détaillés dans le rapport.

## Rapports et validation

`03_quality/stellar_profiles.json` conserve les réglages de fenêtre, les
références, les mesures par étoile, les seuils par pose, les fractions concordantes,
les statuts et les motifs. Le champ `stellar_profiles` du rapport général
`<sortie>.drizzle.json` pointe vers ce fichier et fournit les comptes.
Les logs INFO indiquent les retraits additionnels de chaque critère et le
bilan global. Les fichiers rejetés avec leur mesure, seuil et fraction
concordante, ainsi que la progression par image, sont disponibles en DEBUG
avec `--log-level DEBUG`. Le rapport JSON conserve tous ces détails.

Les tests [test_stellar_quality.py](../../../../../tests/test_stellar_quality.py) couvrent
des profils simples, flous, allongés, dédoublés et une binaire isolée, en
monochrome et CFA, ainsi que le fond incliné, le bruit, la saturation,
les erreurs de lecture et l’exclusion effective avant stacking. Le taux de
faux positifs n’est pas mesuré.

## Limites

La référence suppose une majorité de poses acceptables à échantillonnage
comparable. Une série uniformément floue peut passer ; le plafond
`--max-fwhm` reste disponible pour imposer une limite externe. Une série
uniformément traînée n’est écartée par le plafond d’allongement cohérent que
si au moins une pose encore retenue passe sous ce plafond ; sinon le plafond
est relevé et seules les poses dépassant la meilleure de plus de 0,05 sont
écartées, sauf si une pose retenue est au moins aussi étalée et aussi
anisotrope. Le plafond ne distingue pas la cause d’un allongement commun
(suivi, optique ou atmosphère) ; le diagnostic n’en propose qu’une cause
probable. La correspondance entre ce plafond et la rondeur par moments n’a été
établie que sur une seule série d’acquisitions. Les champs denses,
nébulosités, ailes très faibles, saturation non identifiée et profils dépassant
l’ouverture peuvent rendre les mesures non concluantes ou les biaiser.
Le R80 peut manquer une composante secondaire peu lumineuse ; les moments
peuvent être affectés par des aberrations optiques cohérentes. La réduction CFA
limite la sensibilité aux déplacements inférieurs à quelques pixels natifs.
La validation synthétique ne constitue pas un banc d’essai
représentatif de tous les instruments et types de bougé.

### Stockage des seuils communs

Le schéma 2 des rapports stocke les seuils une seule fois par groupe, dans
`references` ; chaque pose désigne son groupe par `reference_id`. Les copies
`limits` par pose sont supprimées, sans modifier le calcul ni les décisions.
Le rapport de stacking conserve ces références dans `stellar_profiles.references`
et l’audit de sélection dans `profile_references`. Un seuil est commun à un
groupe comparable, pas nécessairement à toutes les images de plusieurs groupes.
Les index affichent ces seuils avant les tableaux, puis le groupe de chaque pose.
La lecture des anciens rapports avec `limits` reste prise en charge.
