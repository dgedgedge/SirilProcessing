# Qualité astrophotographique et comparaison des chaînes

[postProcess](README.md) · [Classes de restauration](restoration.md)

Étape du processus : [05 — restauration](../../process/05_restoration.md).

Les contrôles distinguent acceptation, classement et absence de mesure. Le mode
`--quality-mode reliable`, par défaut, remplace le score de bruit sur les 40 %
de pixels sombres par une mesure sur des masques fixes. `--quality-mode legacy`
retrouve les métriques historiques, les règles d’appariement Clarity et le
contrat historique des erreurs. Hors compétition des chaînes, l’ordre est gradient → photométrie →
Aberration Remover → netteté → débruitage.

## Responsabilités

La [structure des processeurs de qualité](quality-processors.md) détaille les
sous-étapes indépendantes, leur contexte partagé et leur chronométrage récursif.
Les méthodes et fonctions historiques délèguent maintenant à ces processeurs.

- `lib/restoration_quality.py` : `RestorationQuality` délègue les paramètres aux processeurs via
  `ParameterizedComponent` ; `QualityReference` construit les cartes et mesure
  bruit, signal diffus et flux d’ouverture. Aucun appel à `GradientExtractor`.
- `lib/deconvolution_quality.py` : conserve les anneaux et les critères
  FWHM/rondeur, expose les diagnostics historiques et les nouveaux états.
- `lib/restoration.py` : moteurs séquentiels sur la même entrée et les mêmes
  masques ; écarte un moteur absent ou en erreur et audite la raison.
- `lib/graxpert.py` : `GraXpertDenoiseProcessor`, uniquement débruitage.
- `lib/restoration_chains.py` : `RestorationChainProcessor`, compétition finale
  des chaînes, active par défaut, avec conservation de l’identité et cache par appel.
- `lib/restoration_early_stop.py` : `RestorationEarlyStop`, ordre du plan et
  [recherche réduite](restoration.md#restoration-early-stop).

Le gradient interne reste RBF par défaut, avec ses options historiques ; le
polynomial conserve son critère R² / nombre de coefficients. Il n’y a pas de
nouvelle extraction de gradient ni de compétition avec GraXpert Background
Extraction. Cette évolution reste une phase distincte.

## Masques indépendants des moteurs

La référence est l’entrée commune de l’étape, après les étapes amont déjà
choisies. En compétition des chaînes, les contrôles finaux utilisent une seule
référence post-gradient/photométrie ; chaque opération intermédiaire est aussi
contrôlée contre son entrée effective. Un score local obtenu sur une entrée
différente n’est pas utilisé pour départager les chaînes finales.

Les cartes locales sont des diagnostics, jamais une correction appliquée au
FITS. Les tuiles fournissent une médiane après trois itérations de sigma-clipping.
Pour la segmentation, la dispersion des différences entre pixels adjacents
réduit le biais des pentes lentes ; sa normalisation suppose un bruit peu corrélé
et ne sert pas directement au score de bruit.

Les maxima stellaires de tous les canaux sont exclus avec une marge **avant**
le lissage des résidus au fond local. À chaque échelle, une convolution
normalisée utilise uniquement les pixels hors étoiles et hors pixels invalides :
`G_s(résidu × masque) / G_s(masque)`. Cela empêche la lumière des étoiles de
devenir un faux signal diffus dans les zones de ciel voisines. Les pixels dont
le support du filtre est inférieur à 50 % restent incertains.

Le seuil de détection est `source_sigma × max(σ_local / D(s), σ_observé(s)) / √support`,
avec `D(s) = max(1, min(2√π × s, 8))`. `σ_observé(s)` est la dispersion MAD du
résidu lissé hors étoiles, mesurée sur un échantillon spatial régulier limité
à environ 262 144 pixels. Ce plancher empirique tient compte des corrélations
et des résidus locaux que la formule de bruit blanc peut sous-estimer.
Il peut inclure du signal et reste une heuristique conservative pour la
segmentation ; il ne sert pas à calculer le score de débruitage.

Les composantes positives d’au moins `max(12, s²)` pixels sont dilatées.
Une détection à grande échelle indépendante du fond local exclut également
les zones ambiguës. Les exclusions spatiales sont l’union de tous les canaux,
pour protéger notamment les objets rouges. La couverture totale des exclusions
ne déclenche plus de veto global : les zones périphériques de ciel restent
éligibles même si l’objet occupe plus de 65 % du champ. Leur exploitation exige
toujours la couverture minimale des tuiles et leur répartition spatiale.
Une seule réestimation du fond/bruit hors exclusions est effectuée, sans réduire
les masques. Ces choix sont conservateurs et à calibrer.

Le rapport `metrics_version=3` conserve la dispersion de segmentation observée
à chaque échelle et par canal. Le journal INFO indique le pourcentage de ciel,
le nombre de tuiles retenues et de quadrants couverts avant l’exécution des moteurs.

Les masques `sky`, `star`, `object`, `uncertain`, `invalid` sont figés avant les
moteurs. Le fichier `<rapport>_masks.fits` encode les bits 1, 2, 4, 8 et 16 ; en
compétition, `common_masks.fits` est sous `00_mask_origine/` dans le dossier
des chaînes. Les rapports
référencent aussi `quality_preview_path` : l’aperçu PNG est produit à côté du
masque FITS (`common_masks.png` ou `<rapport>_masks.png`). Il affiche les zones
stellaires en rouge, le signal diffus en orange, les zones incertaines en bleu
et les tuiles de ciel retenues encadrées en vert. Les voiles et contours suivent
les masques exacts, sans rectangles englobants autour des exclusions. Une grille
grise montre les tuiles possibles de `quality_tile_size` pixels de côté
(64 par défaut), dans les coordonnées natives avant réduction de l’aperçu.
La grille n’indique pas une sélection. Dans une tuile verte,
seuls les pixels classés ciel servent à la mesure. Même sans ciel admissible,
le PNG est produit avec zéro tuile verte. L’étirement est uniquement visuel,
et l’orientation suit `ROWORDER` ; les FITS sources et les critères restent identiques.
Chaque exécution achevée de `postProcess` produit cet intermédiaire. Si aucun
aperçu de restauration n’existe (mode historique ou restauration désactivée),
le script écrit `quality_masks.png`, `quality_masks.fits` et `quality_masks.json`
dans le dossier des étapes, sur l’image après gradient/photométrie. Ce diagnostic
visuel ne remplace pas les métriques historiques. Le chemin est indiqué dans
la section RÉSULTATS du journal.
Si les échantillons RBF sont enregistrés, cet aperçu montre aussi leurs positions
en cyan et une grande croix blanche sur chaque tuile sans échantillon du premier
canal. Les contours bleus restent visibles. Ces annotations comparent les deux
sélections sans changer les masques ni les critères. Les retournements ou
permutations des axes sont déduits des orientations WCS et appliqués aux points
avant l’orientation d’affichage. Le raffinement astrométrique de CRPIX/CRVAL ne
déplace pas les points. Sans orientation déterminable, le journal signale
l’absence de superposition ; aucune croix trompeuse n’est dessinée.
Un second aperçu, `quality_gradient_points.png`, montre sur le FITS original
les points enregistrés par le gradient (échantillons du premier canal pour RBF ;
points d’illustration aléatoires pour le polynomial), avec croix
rouges et cadres verts de repérage. Ces cadres ne sont pas des tuiles de bruit.
Il est produit même si l’aperçu habituel du gradient est désactivé, dès lors
que les points sont enregistrés. Aucun point n’est inventé si le gradient est
désactivé. Son chemin figure dans `gradient.quality_gradient_points_path`
du rapport global et dans le journal. La photométrie pouvant réorienter l’image,
les deux PNG ne doivent pas être superposés directement sans vérifier la géométrie.
Les rapports
conservent couverture, nombre de tuiles/quadrants, paramètres et empreintes SHA256
séparées de la référence et des masques. Un masque n’est jamais réutilisé sur
une image réorientée ou de dimensions différentes.

## Bruit et incertitude

Une tuile doit fournir au moins 128 pixels de ciel et 50 % de couverture.
Au moins quatre tuiles réparties sur trois quadrants sont nécessaires par défaut.
L'évaluation utilise au plus **256 tuiles**, réparties sur le champ de façon
déterministe ; `--quality-max-noise-tiles 0` évalue toutes les tuiles disponibles.
Les mêmes positions sont utilisées avant/après et sur les canaux RGB. Le
[calcul par lots NumPy/PyTorch](noise-tiles.md) détaille le choix spatial, les
limites de mémoire et les conséquences sur l'incertitude.
Dans chaque tuile, une tendance plane est retirée pour le diagnostic ; le bruit
est la MAD multipliée par 1,4826 du résidu. Le ratio après/avant est résumé par
sa médiane. Un bootstrap déterministe de 256 répétitions, par tuiles et non par
pixels, fournit un intervalle percentile à 95 %. La corrélation à un pixel est
également enregistrée. Cette incertitude n’inclut pas tous les effets de drizzle,
les corrélations entre tuiles, les erreurs systématiques ni le bruit des photons.

Le pire canal fournit le ratio global. Si le ciel manque ou si la dispersion
initiale n’est pas mesurable, le résultat vaut `UNKNOWN`, le ratio vaut `null`
et le score ne reçoit aucun bonus de bruit. Le débruitage automatique conserve
alors l’entrée. Pour une déconvolution, un gain stellaire peut rester mesurable
avec un bruit `UNKNOWN` : le rapport ne prétend pas que ce bruit est validé.

Le classement du débruitage utilise la borne conservative du gain de bruit,
avec pénalités de flou et d’anneaux. La MAD du résidu au filtre médian 3×3 et le
masque des 40 % sombres restent des diagnostics historiques explicites
(`high_frequency_residual`, `legacy_noise_ratio`), sans être le fondement du
score fiable. Le gain utile initial de 5 % est un point de calibration : son
contrôle strict est activé avec `--quality-enforce-significance`. Sans cette
option, les résultats sous ce seuil sont observés ; un gain numérique seul dont
la borne conservative n’est pas positive ne bat pas l’identité en débruitage.

## Préservation du signal

Les régions diffuses détectées ont des ouvertures fixes, avec marges permettant
la redistribution de lumière. Le fond de chaque ouverture est estimé sur une
couronne commune admissible, séparément avant/après. Les flux intégrés sont en
somme de pixels normalisés ; un faible SNR ou l’absence de couronne donne
`UNKNOWN`, sans division instable. Les contributions de blocs spatiaux et les
résidus lissés à plusieurs échelles corroborent une perte de flux. La perte
relative est représentée par la variation `(flux_après - flux_avant) / flux_avant` :
seule une valeur strictement inférieure à −5 % par défaut, significative et
corroborée, déclenche `diffuse = FAIL`. Une augmentation donne une valeur positive,
enregistrée dans le rapport sans déclencher ce rejet. La simple baisse des
hautes fréquences ne constitue pas un rejet.
Le seuil `threshold` du rapport est signé (−0,05 par défaut) ; l'option
`--quality-max-flux-loss` reste une tolérance positive (0,05 par défaut).
Les résidus multi-échelles et intervalles par blocs utilisent aussi après moins
avant, après soustraction des fonds locaux. Les anciens rapports ne sont pas
réécrits : leur convention doit être interprétée avec la version qui les a produits.

La photométrie stellaire utilise des ouvertures de rayon au moins trois FWHM
avec fond local, aux positions initiales ; les médianes de changements de flux
par blocs spatiaux sont rééchantillonnées. Les pertes ou créations de flux
significatives peuvent être signalées séparément des changements de FWHM.
Le diagnostic conserve aussi les nouveaux pixels à saturation normalisée ;
leur seule présence ne prouve pas un écrêtage artificiel.

Ces nouveaux contrôles photométriques sont **en observation par défaut**,
sauf une exception : pour toute netteté (contrôles locaux et finaux), une
**perte** significative de flux stellaire est toujours bloquante en mode
fiable
([critère `stellar_flux_loss`](deconvolution.md#stellar-flux-loss)) ; un gain
reste diagnostique. `--quality-enforce-diffuse` rend bloquante une perte de
flux diffus corroborée ou un changement stellaire significatif, dans les deux
sens, au-delà du seuil configuré.
Ils demandent une calibration sur plusieurs références. Un `PASS` signifie
« aucune perte confirmée par ce contrôle », jamais « fidélité prouvée ».
Aucun contrôle ne peut garantir l’existence d’un ciel vide ou retrouver une
nébulosité indistinguable du fond sur une seule image.

Les étoiles ont par défaut les mêmes seuils entre Siril et Clarity : 10 mesures
comparables, puis **au moins 1 000 étoiles appariées ou 70 % des références**
(par défaut), avec un rayon de 1 pixel, avec mesure aux positions initiales
et SNR initial ≥ 10. Les groupes spatiaux et de flux d’au moins dix étoiles doivent
conserver au moins la moitié du maximum entre taux global et fraction demandée
sous 1 000 paires ; à partir de 1 000 paires, la référence est le taux global
réel pour ne pas réintroduire un seuil relatif bloquant.
Les règles Clarity auto historiques restent disponibles en mode `legacy`.
Le gain FWHM de 2 %, la rondeur à 0,01, le bruit amplifié de 15 %, les anneaux
sur au plus 10 % des étoiles, la frange colorée ajoutée de 0,03
([`chromatic_fringes`](deconvolution.md#contrôles-dacceptation), étalonnée sur
quatre images), l'excès d'autocorrélation de 0,02 et le rapport des pics
stellaires de 1 ([copie décalée](deconvolution.md#stellar-ghosts), étalonnés
sur deux jeux : quatre images, puis quatre pour Siril et six pour le moteur du
projet) restent des critères heuristiques. L’incertitude
FWHM par blocs d’étoiles de 128 pixels est diagnostique, sans nouveau rejet strict.

## Paramètres

Les options suivent CLI > JSON sauvegardé > défaut, avec sauvegarde explicite `-S`.

| Option | Défaut | Sens |
|---|---|---|
| `--quality-mode` | `reliable` | `legacy` conserve les métriques historiques |
| `--quality-tile-size` | 64 | Taille des tuiles, pixels ; minimum 16 |
| `--quality-min-tiles` | 4 | Minimum de tuiles ; minimum configurable 2 |
| `--quality-diffuse-backend` | politique globale | Filtres diffus : `auto`, `cpu`, `cuda` ou `mps` |
| `--quality-mask-backend` | politique globale | Masques et cartes de la référence, filtres médians des contrôles : `auto`, `cpu`, `cuda` ou `mps` ([préparation](quality-processors.md#preparation-reference)) |
| `--quality-max-diffuse-regions` | 256 | Plafond des régions diffuses par tailles et positions ; 0 pour toutes |
| `--quality-max-noise-tiles` | 256 | Plafond spatial des tuiles évaluées ; 0 pour toutes |
| `--quality-noise-batch-size` | 32 | Taille maximale des lots CPU/GPU, de 1 à 256 |
| `--quality-source-sigma` | 4 | Seuil de segmentation, minimum 2 |
| `--quality-scales` | 2 4 8 16 32 | Échelles de lissage, pixels, entre 1 et 128 |
| `--quality-mask-growth` | 5 | Marge des objets ; les étoiles ont une marge plus grande |
| `--quality-min-noise-gain` | 0,05 | Gain utile relatif, à calibrer |
| `--quality-enforce-significance` | faux | Exiger le gain utile avec significativité |
| `--quality-max-flux-loss` | 0,05 | Tolérance relative de variation de flux, à calibrer |
| `--quality-enforce-diffuse` | faux | Rendre les contrôles photométriques bloquants |
| `--restoration-compare-chains` | vrai | Comparer les chaînes complètes ; `--no-restoration-compare-chains` revient aux étapes séparées |
| `--restoration-reverse-order` | faux | Inclure aussi netteté puis débruitage |
| `--restoration-siril` | vrai | Ajouter le moteur Siril aux opérations concurrentes (essayé avec `--restoration-all-engines` ou sans moteur par défaut disponible) |
| `--restoration-all-engines` | faux | Essayer tous les moteurs activés ; par défaut, GraXpert pour le débruitage et Richardson-Lucy amorti pour la netteté ([moteurs essayés](restoration.md#restoration-default-engines)) |

Les options booléennes ci-dessus acceptent leur variante `--no-…`.

## Chaînes complètes

La comparaison est active par défaut, sauf choix contraire mémorisé dans la
configuration. La ligne de commande reste prioritaire :
`--restoration-compare-chains` force ce mode et
`--no-restoration-compare-chains` retrouve déconvolution puis débruitage avec
comparaisons indépendantes. L’ordre inverse reste expérimental et optionnel.

La comparaison des chaînes exige le mode `reliable`. Pour utiliser les
métriques historiques, passer ensemble `--quality-mode legacy` et
`--no-restoration-compare-chains` ; sinon une erreur explicite explique ce choix.

```bash
bin/postProcess.sh imagesExample/M_33_combined.fits /tmp/m33-quality \
  --restoration-compare-chains --quality-enforce-significance
```

Ce lancement conserve une seule correction de gradient et une seule photométrie
amont. Il nécessite les moteurs configurés ; l’exemple est une commande de
lancement, pas une annonce de validation scientifique de M33.

Les produits de comparaison des chaînes sont rangés directement dans
`04_restoration_work/` : masques communs, opérations numérotées de débruitage et
netteté, avec les contrôles finaux dans le dossier du traitement évalué. Il n’y a
pas de sous-niveau `001` autour de cet ensemble : la comparaison n’est pas une
boucle de restauration successive. La réinitialisation à chaque lancement
remplace les produits précédents ; les éventuels essais internes d’un moteur
restent dans le dossier propre à ce moteur, sans enveloppe `001`.

Dans le plan numéroté de lightProcess, ce regroupement est
`05_restoration/`. Les opérations ont chacune leur dossier, par
exemple `01_denoise_siril/`. Ce dossier contient le rapport `.json`, les
scripts, candidats, résultats FITS et catalogues de cette opération, sans
suffixe `_work` ni sous-dossier moteur supplémentaire.

Les masques sont rattachés à leur image de référence : les premiers traitements
partagent `00_mask_origine/common_masks.fits` et son aperçu PNG. Lorsqu’un
résultat intermédiaire devient l’entrée d’un traitement, ses masques FITS/PNG
sont enregistrés à côté de cette image, dans le dossier de l’opération qui
l’a produite. Ils ne sont pas copiés dans chaque dossier consommateur. Une
image terminale non réutilisée ne génère pas de masque supplémentaire.
Chaque opération terminée conserve aussi un FITS du même nom que son rapport
dans son dossier, référencé par `result_image_path`. Pour une sortie acceptée,
`result_image_role=accepted_output` ; pour un rejet local ou aucune amélioration
sûre, `result_image_role=retained_input` et le FITS est une copie de l’entrée
conservée. Les candidats rejetés restent distincts. Un échec technique ou un
moteur indisponible ne produit pas de résultat artificiel (`result_image_path`
vaut `null`). La sélection scientifique et les chemins transmis aux traitements
suivants ne changent pas ; le cache réutilise le même fichier sauvegardé.

Chaque audit d’opération indique `input_image`, `input_mask_path` et
`input_mask_preview_path` ; le rapport global expose `quality_mask_path` et
`quality_preview_path` pour les masques d’origine. Les contrôles finaux
continuent d’employer la référence commune initiale pour comparer les chaînes.
Le moteur conserve le dossier préparé pour ne pas effacer les produits.

Le numéro du dossier reste celui du calcul distinct. Son nom indique
l’enchaînement complet dans l’ordre, par exemple
`02_denoise_graxpert_then_sharpen_richardson_lucy/` pour une netteté
Richardson-Lucy appliquée au débruitage GraXpert (le numéro dépend des moteurs
actifs et des essais atteints). En ordre inverse,
le nom commence par `sharpen_…_then_denoise_…`.
Le cache réutilise ces mêmes fichiers lorsqu’une opération est commune à
plusieurs chaînes, en conservant le nom de leur première exécution ; les erreurs restent auditées dans le rapport de l’opération.
Les évaluations finales sont sous `verification_finale/` dans le dossier
du traitement qui produit l’image évaluée. Ce sous-dossier contient les
catalogues, scripts, journaux, `verification.json` et `verifications.txt`.
Le texte décrit les contrôles réellement audités, leurs verdicts
PASS/FAIL/UNKNOWN, valeurs, seuils et motifs ; une erreur est indiquée
explicitement. Les contrôles locaux ont leur `verifications_locales.txt`
dans le dossier du traitement. Les anciens dossiers `final_XX` ne sont plus
créés. Le catalogue stellaire de référence reste partagé sous
`00_mask_origine/common_reference.tsv`.

Au niveau supérieur, `05_restoration/restoration_summary.txt` récapitule
les contrôles locaux et finaux de toutes les chaînes, leurs rejets et le
classement, avec les chemins des comptes rendus détaillés. Il reste voisin
du rapport global JSON ; les appels autonomes utilisent `<rapport>_summary.txt`.
Sans comparaison des chaînes, les étapes restent `01_deconvolution/` et
`02_denoise/`, avec un dossier direct par moteur. Les relances réinitialisent
uniquement le dossier concerné et refusent une source qui s’y trouve.
Ces chemins sont vérifiés par tests avec moteurs simulés ; aucune nouvelle
validation scientifique avec Siril ou les moteurs neuronaux n’est annoncée.

[Aberration Remover](aberration-stage.md) ne participe pas à cette comparaison :
il possède sa propre étape, avant la restauration. Chaque chaîne comporte au plus
deux traitements et ne répète aucun type : une netteté au plus, un débruitage au
plus. Les chaînes à trois traitements sont interdites, y compris avec l’ordre
inverse.

Pour D débruiteurs et N moteurs de netteté essayés, la liste contient
1 + D + N + D × N chaînes : identité, débruitages seuls, nettetés seules et
associations débruitage → netteté ; `--restoration-reverse-order` ajoute les
D × N associations inversées. Par défaut, seuls GraXpert et Richardson-Lucy
amorti sont essayés ([moteurs essayés](restoration.md#restoration-default-engines)) :
4 chaînes, 5 avec l'ordre inverse. Avec `--restoration-all-engines`, trois
débruiteurs (Cosmic Clarity, Siril, GraXpert) et trois nettetés (Cosmic
Clarity, Siril, Richardson-Lucy amorti) donnent 16 chaînes, 25 avec l'ordre
inverse ; sans Richardson-Lucy (`--no-deconvolution-rl`), 12 et 18.
Les activations `--disable-denoise` / `--disable-deconvolution` sont respectées.
Il n’existe pas de plafond de candidats ni de classement préalable top-N.
Par défaut, la [recherche réduite](restoration.md#restoration-early-stop) limite
toutefois l'évaluation : suites de GraXpert seul s'il atteint le seuil, sinon
autres débruitages seuls puis suites du meilleur d'entre eux (nettetés seules si
aucun n'est accepté avec un score strictement positif).

Chaque opération passe ses contrôles locaux. Chaque chaîne admissible est
ensuite réévaluée contre l’image commune : les gains stellaires et de bruit ne
sont comptés qu’une fois. Une chaîne débruitage + netteté n’y est pas jugée
sur la copie décalée des étoiles, jugée au contrôle local de la netteté
(UNKNOWN `JUDGED_AT_SHARPEN_STEP` ; voir
[copie décalée et pics](deconvolution.md#stellar-ghosts)). Un résultat nul ne bat pas l’identité. Les opérations
identiques sont partagées selon l’empreinte de l’entrée effective, l’opération,
la classe, les paramètres et les empreintes des dépendances présentes au début de cet appel. Sans échec ni recherche
interne, D + N + D × N exécutions de moteurs suffisent, D + N + 2 × D × N
avec l'ordre inverse : 3/4 pour les 4/5 variantes par défaut, 15/24 pour les 16/25
variantes avec tous les moteurs. Le cache n’est
pas persistant entre lancements ; modèles et exécutables doivent rester fixes
pendant un appel. Versions et empreintes disponibles sont conservées dans les
rapports enfants. Les opérations GPU ne sont jamais lancées en parallèle.

### Synthèse des essais et des éliminations

Le début du journal indique le mode réellement utilisé. En comparaison des
chaînes, le journal INFO et `04_restoration_summary.txt` présentent chaque
variante, ses contrôles locaux, son contrôle final sur la référence commune,
son score et le motif de son élimination ou de sa sélection. Le JSON contient
la même synthèse dans `summary.rows` et son chemin dans `summary_path`.

- **REJET LOCAL** : une opération n’a pas passé ses propres contrôles ; la suite
  de cette chaîne n’est pas exécutée.
- **REJET GLOBAL** : les opérations ont passé leurs contrôles locaux, mais la
  chaîne complète échoue face à la référence commune.
- **INDISPONIBLE**, **ERREUR TECHNIQUE**, **CONTRÔLE IMPOSSIBLE** : le candidat
  ne peut pas être évalué correctement ; la cause enregistrée est affichée.
- **NE BAT PAS L’IMAGE INCHANGÉE**, **SCORE INFÉRIEUR AU MEILLEUR**, **ÉGALITÉ** :
  le candidat a passé les contrôles, mais ne gagne pas le classement. Une
  égalité est départagée par l’ordre d’évaluation.
- **RETENUE** : chaîne sélectionnée, ou image inchangée si aucune chaîne sûre
  ne présente un score positif.

Pour chaque indicateur publié, la synthèse affiche PASS, FAIL ou UNKNOWN,
la valeur et le seuil effectifs, ainsi que les incertitudes, effectifs et
intervalles disponibles. Les détails par canal ou région sont conservés ; les
grands tableaux par tuile restent dans les audits scientifiques détaillés.
Dans le journal, les lignes `diffuse.région[...]` sont au niveau DEBUG
(`--log-level DEBUG`). Le verdict global `diffuse` reste au niveau INFO.
Le fichier de synthèse texte et le JSON conservent les détails par région
quel que soit le niveau de journalisation.
Les paramètres configurés apparaissent en tête. Les critères indiqués comme
« observation » ne sont pas bloquants : les motifs de rejet enregistrés
expliquent la décision effective. UNKNOWN reste une mesure indisponible,
jamais une valeur nulle. Les variations relatives sont en fractions : 0,02
signifie 2 %.

Les références `operation_id`, le chemin de l’audit et l’indication
« calculé/réutilisé » permettent de suivre les calculs partagés. Les essais
adaptatifs internes de Siril sont présentés séparément et ne comptent pas
comme des chaînes supplémentaires. Un audit écrit avant une erreur technique
reste disponible dans le rapport de l’opération.

Avec `--no-restoration-compare-chains`, les synthèses sont
`04_deconvolution_summary.txt` et `05_denoise_summary.txt`. Elles portent la
mention **ÉTAPE ISOLÉE** et précisent l’absence de classement global des chaînes.
Les chemins des synthèses produites figurent aussi dans les résultats du journal.

Une **CONCLUSION EXPLICATIVE** termine chaque synthèse au niveau INFO et figure
aussi dans `summary.explanation`. Elle traduit le traitement retenu, compte les
rejets et les candidats admissibles non retenus, et rappelle que le score n’est
pas un pourcentage de qualité. Conserver l’entrée de la restauration conserve
les traitements de gradient et de photométrie déjà appliqués.

Pour le signal diffus, elle regroupe les états des régions du contrôle final
retenu ou, si l’entrée est conservée, les mesures des audits locaux disponibles.
Ces dernières ne représentent pas nécessairement des zones distinctes.
`NO_LOCAL_SKY` signifie qu’aucun ciel local fiable ne permet d’estimer le fond
autour de la structure ; `LOW_DIFFUSE_SNR` indique un signal trop faible pour
conclure. UNKNOWN ne prouve ni une dégradation ni la conservation du signal.
La conclusion précise si ce contrôle reste diagnostique.

## GraXpert Denoising

Le moteur utilise l’inférence Python native ONNX. Il est activé par défaut si
des poids locaux valides sont présents, sauf choix explicite contraire ;
`--enable-graxpert` permet aussi d’acquérir les poids manquants.
Les poids 3.0.2 sont importés ou acquis automatiquement dans
`tmp/cache/models/graxpert/`, avec taille/SHA256 épinglés. Le CLI GraXpert sert seulement
à acquérir des poids absents, selon le mécanisme officiel ; il ne traite plus
les images utilisateur. Le repli CPU est contrôlé explicitement.

Voir [GraXpert natif : installation, options et algorithme](graxpert.md) pour
l’installeur commun, les modèles, la normalisation, le tuilage, les fournisseurs
et les résultats des validations réelles et simulées.

## Vérification et limites

```bash
PIP_NO_INDEX=1 .venv/bin/python -m pytest -q \
  tests/test_restoration_quality.py tests/test_restoration_chains.py \
  tests/test_graxpert.py tests/test_restoration.py
```

Les synthèses testent un bruit connu, une galaxie/filament effacé, une structure
rouge, un champ sans ciel fiable, les corrélations, les métadonnées et l’isolation
du gradient. Les faux moteurs vérifient 12/18 variantes et 11/17 opérations,
un gagnant final différent des meilleurs scores locaux, les erreurs et l’identité.
Les tests GraXpert vérifient le cache, l’acquisition officielle simulée,
le tuilage natif, les FITS et le repli CPU configuré. Une inférence CPU réelle
conditionnelle utilise les poids déjà disponibles et un extrait de M33. Ces tests ne calibrent pas les seuils sur
une population d’objets ni sur des références à fort SNR.

Une validation réelle avec Siril 1.4.4 sur un champ synthétique de 16 étoiles a
conservé toutes les références et mesuré environ 49,5 % de baisse de dispersion.
La comparaison de quatre variantes Siril a sélectionné le débruitage seul, avec
trois calculs distincts ; la netteté était sous le seuil de 2 %. Le diagnostic
diffus restait UNKNOWN sur cet essai. Cela valide l’intégration, pas les seuils
sur l’ensemble des objets ni une calibration astrophysique générale du débruitage GraXpert natif.

La sélection du ciel de la segmentation version 3 est couverte par les cas
synthétiques de protection du signal diffus. La préservation de tous les halos
faibles exige une calibration astrophysique plus large.

Le contrôle diffus utilise une [sélection fixe par tailles et positions](diffuse-regions.md)
de 256 régions au plus par défaut. Les mesures par région restent identiques ;
`--quality-max-diffuse-regions 0` rétablit l’évaluation exhaustive.

Dans le plan numéroté, le dossier `diagnostics` n’est plus généré. Les exports
référencent les aperçus de masques déjà présents auprès de leurs images ;
aucun jeu de masques d’illustration supplémentaire n’est calculé à cette fin.
Les essais et `00_mask_origine` sont directement sous `05_restoration`. Lors
d’une nouvelle restauration, seuls les dossiers de produits reconnus (dont
les anciennes enveloppes `01_chains` et `diagnostics`) sont nettoyés ; les
rapports globaux et fichiers voisins sont préservés. Les appels autonomes
historiques conservent leur dossier `<rapport>_work`.

## Comparatif des chaînes acceptées

L’acceptation qualité ne signifie pas qu’une chaîne sera retenue. Le classement
compare uniquement les chaînes ayant passé les contrôles finaux et conserve
le meilleur score **strictement positif**. À égalité exacte, la première chaîne
évaluée reste retenue ; si aucune ne bat zéro, l’image initiale est conservée.
Un score inférieur n’est donc pas présenté comme un rejet scientifique.

Le diagnostic final enregistre `score_details` : ratios FWHM après/avant
(moyenne et médiane des ratios appariés), gain utile du bruit, fraction maximale
d’anneaux, ratio maximal du bruit et contributions au score. Le calcul existant
est conservé :

```text
score = 2 × (1 − ratio FWHM moyen) + 2 × (1 − ratio FWHM médian)
        + max(0, gain utile du bruit)
        − 0,2 × fraction d’anneaux
        − 0,2 × max(0, ratio du bruit − 1)
```

Les deux termes FWHM s’appliquent seulement aux chaînes comprenant une netteté.
La même fonction, `selection_score_details`, classe aussi les essais internes
de netteté, mesurés contre leur propre entrée : voir
[score de sélection des essais](deconvolution.md#deconvolution-selection-score).
Les ratios, fractions et scores sont sans unité. Un gain de bruit absent reste
`null` dans les mesures ; sa contribution au score est zéro, sans prétendre
qu’un gain nul a été mesuré. Un rejet final n’a pas de décomposition de score
admissible, puisque son classement n’est pas effectué.

`restoration_summary.txt` et `summary.accepted_ranking` du rapport JSON donnent
le rang, le score, l’écart au score effectivement retenu et les mesures pour
chaque chaîne acceptée. Les rangs ex æquo sont partagés ; les audits dont le
score est absent restent signalés comme inexploitables. Les rapports de
vérification individuels exposent également la formule et ses contributions.
L’index HTML de la restauration affiche ce comparatif sous forme de tableau.
