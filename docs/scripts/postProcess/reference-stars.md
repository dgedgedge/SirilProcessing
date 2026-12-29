# Mesures aux positions stellaires initiales

[postProcess](README.md) · [Cosmic Clarity](cosmic-clarity.md)

## Objectif et activation

Par défaut, la comparaison des candidats de déconvolution et de débruitage
Siril, Cosmic Clarity et GraXpert mesure les mêmes étoiles dans les images avant et après.
L’option `--no-deconvolution-reference-measurements` rétablit l’appariement des
catalogues de détection indépendants pour Siril et Cosmic Clarity. GraXpert et
les contrôles finaux des chaînes conservent les positions initiales.
Ce réglage est rémanent avec `-S`, comme
les autres options du traitement. Il concerne aussi le débruitage dans la
séquence postProcess, malgré son préfixe historique `deconvolution`.

La détection Siril avant traitement fournit les positions initiales ; les étoiles
saturées ou aux mesures invalides sont déjà exclues du catalogue. La détection
indépendante après reste dans son TSV et son effectif est conservé comme
diagnostic, mais n’est pas nécessaire pour retrouver une étoile dans la mesure
locale. Les commandes de détection continuent d’être exécutées et doivent réussir.

## Suffisance de la comparaison

Le minimum d'étoiles configuré reste requis. La cohorte est ensuite suffisante
avec **au moins 1 000 paires ou la fraction minimale de références retrouvées**,
70 % par défaut. Les bornes sont inclusives : 1 000 suffit, 999 ne suffit pas
si le taux reste sous 70 %. Les contrôles de représentativité et de qualité
restent indépendants ; une cohorte suffisante ne garantit pas l'acceptation du
traitement. À partir de 1 000 paires, la représentativité des groupes est
comparée au taux global réel, sans réimposer indirectement un plancher de 70 %.
Cette règle commune s'applique aux comparaisons avant/après AR,
Siril, Cosmic Clarity, GraXpert et aux contrôles finaux de restauration.
Les rapports conservent le taux réel et le seuil absolu alternatif ; un PASS
avec un taux sous 70 % est ainsi explicable. Les anciennes mesures ne sont
pas réécrites ni reclassées automatiquement.

## Module et étapes

`lib/reference_stars.py` fournit `image_plane`, `measure_star`,
`measure_stars`, `fit_star_patch` et `measure_reference_catalog`.
`compare_star_catalogs` reçoit les chemins des deux
FITS via `reference_images`, puis produit ses statistiques et contrôles habituels
à partir des mesures locales. Les dimensions des deux FITS doivent être identiques.
La gestion de `ROWORDER` convertit les tableaux FITS dans les coordonnées Siril
(depuis le bas, centres à .5 pixel). Les valeurs entières sont normalisées.

Pour chaque référence, la fenêtre couvre au moins six pixels de rayon, sinon
un rayon de trois FWHM initiales. Les références proches du bord, non finies ou
proches d’une autre détection à moins de trois FWHM sont exclues. Un plateau de
saturation de trois pixels ou plus au niveau maximal ≥ 1 est également rejeté.

Le même modèle est ajusté avant et après : gaussienne elliptique tournée,
amplitude positive et fond plan. Le centre reste libre dans le rayon
d’appariement ; un déplacement atteignant 99 % du rayon est refusé. Les sigmas
sont compris entre 0.5 pixel et la moitié du rayon de fenêtre. L’ajustement utilise
SciPy `least_squares` avec bornes, donc sa méthode par défaut Trust Region
Reflective (Branch, Coleman et Li 1999, voir [références](#references)),
borné à 150 évaluations du modèle. Une non-convergence, une largeur
sur une borne ou un Jacobien singulier des cinq paramètres principaux est refusé.

Le Jacobien des résidus est **analytique** : dérivées de la gaussienne par
rapport à l’amplitude, au centre, aux deux sigmas et à l’angle ; le fond plan
et ses deux pentes sont linéaires. Les différences finies demandaient neuf
évaluations du modèle par itération, soit environ 85 % du temps de la
comparaison stellaire. Sur des images réelles (zones et image entière d’une
galaxie, avant et après Richardson-Lucy), la durée des ajustements est divisée
par environ deux, sans qu’aucun motif de rejet ne change ; l’écart médian de
FWHM avec les différences finies vaut 1e-9. Sur environ 1 100 étoiles, trois
s’écartent davantage (jusqu’à 5,6 %), toujours avec un résidu égal ou plus
faible : l’ajustement atteint alors un meilleur minimum. Le test
`test_analytic_jacobian_matches_finite_differences` compare ce Jacobien aux
différences finies à trois points (tolérance relative 1e-5).

Les positions de la référence remesurée guident l’ajustement candidat. La FWHM
est calculée par `2 sqrt(2 ln 2) × sigma`. Les deux FWHM sont donc issues de la
même méthode de mesure, au lieu de mélanger ajustement Siril et ajustement Python.

Avec ce réglage (actif par défaut), les FWHM des paires, donc les gains de
finesse et le [score de sélection](deconvolution.md#deconvolution-selection-score)
des essais, viennent de ce réajustement, et non du catalogue de Siril. Le
catalogue `findstar` fournit les positions initiales, l’isolement, la taille
de la fenêtre et le point de départ des sigmas.

## Signal/bruit et incertitudes

Le fond initial est la médiane des pixels périphériques ; le bruit est
`1.4826 × MAD` dans cette zone. Une ouverture circulaire de rayon
`2.5 sqrt(sigma_x sigma_y)` fournit le flux net après soustraction du fond plan.
Si N est son nombre de pixels et M le nombre de pixels périphériques :

```text
incertitude ≈ bruit × sqrt(N + N²/M)
SNR ≈ flux_net / incertitude
```

Le SNR minimal est 10, appliqué séparément à l’entrée et au candidat. Une
référence trop faible n’entre pas dans l’échantillon évalué ; une référence
fiable dont le candidat échoue reste dans le dénominateur, donc ne disparaît
pas silencieusement de l’évaluation.

Ce SNR est une estimation empirique provisoire : bruit corrélé, bruit de photons,
incertitude du fond plan et covariance complète ne sont pas modélisés. Il ne
s’agit pas d’une photométrie calibrée. Les résidus RMS normalisés et une
incertitude conditionnelle de largeur sont enregistrés, sans seuil de rejet
supplémentaire non calibré. La covariance conditionnelle fixe angle et fond ;
elle ne remplace pas une incertitude marginale complète.

## Rapports, performances et limites

`comparison.reference_measurements` expose les effectifs initial, fiable et
candidat, les identités éligibles, `failure_summary` et les mesures individuelles
avec leur étape et motif. Chaque mesure réussie expose flux net, SNR, bruit,
fond, déplacement, résidus et incertitude de largeur. Le journal résume les
références et les motifs sans imprimer une ligne par étoile.

Les contrôles de représentativité en flux et position utilisent uniquement les
références fiables. Les seuils minimaux d’appariement et les contrôles de gain,
rondeur, bruit et anneaux restent actifs. En mode fiable, les moteurs partagent
le minimum configuré, dix références par défaut. Le nombre minimal automatique
de netteté Clarity concerne le mode `legacy` et reste calculé depuis le catalogue
initial. Un nombre trop faible de références fiables peut empêcher la validation.

Deux plans flottants sont chargés en mémoire, et deux ajustements locaux sont
nécessaires par référence fiable, pour chaque essai. Le temps augmente avec le
nombre d’étoiles et d’essais adaptatifs. Les ajustements de l’image avant sont
calculés une fois par recherche et réutilisés
([caches de l’image avant](quality-processors.md#caches-image-avant)).

<a id="ajustements-paralleles"></a>

**Ajustements répartis sur des processus.** `measure_stars` ajuste une liste
d’étoiles dans l’ordre et rend les mêmes résultats que `measure_star` appelé en
série. Seule la fenêtre de chaque étoile, copiée en tableau contigu, est
transmise à `fit_star_patch` ; une fenêtre qui sort du plan est refusée
(`edge_window`) sans être transmise. Les ajustements passent par
`lib.parallel_tasks.process_map`
([pool de processus](quality-processors.md#pool-de-processus)) :

- au plus `STAR_FIT_WORKERS` = 8 processus, et pas plus que
  `CpuConfig.get_limit()` (N − 1 par défaut). Au-delà de huit, aucun gain n’a
  été mesuré sur environ 130 ajustements par candidat ;
- au plus autant de processus que la RAM disponible en loge, chacun estimé à
  `STAR_FIT_WORKER_BYTES` = 128 Mio (94 Mio de mémoire résidente mesurés, dont
  60 Mio propres, marge comprise) ;
- en série sous `STAR_FIT_MIN_TASKS` = 32 ajustements : le transfert coûterait
  plus que le calcul.

`ReferenceStarMeasurementProcessor` appelle `measure_stars` pour les étoiles
isolées de l’image avant, puis pour les références fiables du candidat.

Les profils non gaussiens, nébulosités,
voisins non détectés et structures introduites par le réseau peuvent encore
biaiser les ajustements. L’isolation est déterminée depuis les détections initiales.
L’inspection des candidats demeure nécessaire.

## Vérification reproductible

```bash
.venv/bin/python -m pytest -q tests/test_reference_stars.py
```

Les tests synthétiques vérifient une étoile absente du catalogue candidat,
un léger déplacement et une réduction connue de largeur, un signal candidat
perdu, les références faibles ou proches du bord et les dimensions incompatibles.
`tests/test_parallel_tasks.py` vérifie le pool de processus (ordre, série
demandée, première erreur, borne par la RAM, un fil de calcul par processus).

<a id="references"></a>

## Références

**Détection Siril.** Les positions initiales viennent de la commande
`findstar` de Siril. Selon la
[documentation de Siril (Dynamic PSF)](https://siril.readthedocs.io/en/stable/Dynamic-PSF.html),
sa détection s’inspire du manuel de DAOPHOT, avec des simplifications, et
ajuste une gaussienne ou une fonction de Moffat elliptiques par l’algorithme
non linéaire de Levenberg-Marquardt de la GNU Scientific Library :

- P. B. Stetson, « DAOPHOT: A computer program for crowded-field stellar
  photometry », *Publications of the Astronomical Society of the Pacific* 99,
  191, 1987, [doi:10.1086/131977](https://doi.org/10.1086/131977) ;
- K. Levenberg, « A method for the solution of certain non-linear problems in
  least squares », *Quarterly of Applied Mathematics* 2(2), 164–168, 1944,
  [doi:10.1090/qam/10666](https://doi.org/10.1090/qam/10666) ;
- D. W. Marquardt, « An Algorithm for Least-Squares Estimation of Nonlinear
  Parameters », *Journal of the Society for Industrial and Applied
  Mathematics* 11(2), 431–441, 1963,
  [doi:10.1137/0111030](https://doi.org/10.1137/0111030).

Le logiciel Siril est présenté dans C. Richard, V. Hourdin, C. Melis,
A. Knagg-Baugh, « Siril: An Advanced Tool for Astronomical Image Processing »,
*Journal of Open Source Software* 9(102), 7242, 2024,
[doi:10.21105/joss.07242](https://doi.org/10.21105/joss.07242). Cet article
décrit le logiciel dans son ensemble ; il ne détaille pas la détection des
étoiles.

**Réajustement du projet.** L’ajustement d’un profil stellaire par moindres
carrés est la méthode de la photométrie par profil de DAOPHOT (Stetson 1987).
La minimisation bornée est celle de SciPy, Trust Region Reflective :

- M. A. Branch, T. F. Coleman, Y. Li, « A Subspace, Interior, and Conjugate
  Gradient Method for Large-Scale Bound-Constrained Minimization Problems »,
  *SIAM Journal on Scientific Computing* 21(1), 1–23, 1999,
  [doi:10.1137/S1064827595289108](https://doi.org/10.1137/S1064827595289108).

Sont propres au projet, sans article de référence : le modèle (gaussienne
elliptique tournée et fond plan, sans profil de Moffat), le Jacobien
analytique, les refus aux bornes, le SNR d’ouverture et son incertitude.
