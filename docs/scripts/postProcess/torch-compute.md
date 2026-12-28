# Calculs PyTorch pour les diagnostics, la couleur et AutoGHS

[postProcess](README.md) › [Politique CPU/GPU](compute-backend.md)

## 1. Responsabilités

`TorchComputeBackend` (`lib.torch_backend`) partage la sélection CUDA/MPS,
le précontrôle mémoire, les convolutions et les statistiques entre la
[couleur finale](final-color.md), le [bruit sur tuiles](noise-tiles.md), les
[filtres diffus](diffuse-regions.md), la
[préparation de la référence de qualité](quality-processors.md#preparation-reference),
Richardson-Lucy et [AutoGHS](auto-ghs-algorithm.md#cpu-cuda-et-ressources).
Il ne charge aucun modèle et ne modifie pas les images sources. PyTorch est déjà
une dépendance de la restauration. AutoGHS y ajoute sa propre estimation
mémoire, sa reprise CPU sur manque de mémoire GPU et sa précision float32 sur
MPS, décrites avec son algorithme.

## 2. Choix et erreurs

La politique globale est `--compute-backend auto|cpu`. Chaque traitement possède
une surcharge locale facultative `auto|cpu|cuda|mps`, déclarée par sa classe :
`--final-color-backend`, `--quality-noise-backend`, `--quality-diffuse-backend`,
`--quality-mask-backend`, `--deconvolution-rl-backend`.
Leur priorité est CLI > JSON > défaut non défini (héritage de la politique).
Une surcharge locale reste prioritaire même si la politique générale est CPU.
La sauvegarde reste explicite avec `-S`.

En auto, CUDA est préféré à MPS. L'absence de GPU utilisable, l'échec du
précontrôle ou un budget supérieur à 80 % de la mémoire disponible sélectionne
CPU avant calcul, avec avertissement. CUDA/MPS imposé échoue dans ce cas.
La mémoire CUDA libre ou le budget MPS recommandé moins la mémoire pilote
allouée est consulté, après avoir rendu au pilote les
[réserves GPU inutilisées](compute-backend.md#réserves-gpu-rendues-au-pilote),
sans ramasse-miettes ; celui-ci n'est lancé, avant une seconde mesure, que si
la mémoire manque.
Ce contrôle est une estimation, pas une réservation.
Les pannes après initialisation se propagent sans recommencer sur CPU. Seul
AutoGHS en `auto` reprend une fois sur CPU après un manque de mémoire GPU.

## 3. Contrats numériques

- Les convolutions sont séparables, tronquées à quatre sigma, avec indices
  repliés comme `scipy.ndimage` en mode `reflect` (pixels de bord inclus).
  Les plans ne sont pas mélangés. TF32 est désactivé pendant les convolutions
  CUDA dans un contexte restauré ensuite.
- Les médianes paires moyennent les deux centres. Les médianes masquées
  excluent les NaN ; une série sans valeur retourne NaN. La médiane ordinaire
  propage un NaN. Les tris et les réductions restent sur le périphérique actif.
- Les percentiles interpolent les statistiques d'ordre, sans utiliser
  `torch.quantile` et sa limite de taille. Seuls les rangs sont préparés sur CPU.
- La couleur finale travaille en float32. Les gardes du gamut, du ciel,
  des hautes lumières et de la luminosité restent actives.
- CUDA conserve le float64 du bruit. MPS n'accepte pas float64 : le bruit
  utilise des plans retirés en double sur CPU, puis des résidus normalisés
  convertis en float32 pour les statistiques GPU. Les flux diffus conservent
  leur règle distincte : une image float64 choisit CPU en auto, sans conversion.

<a id="flous-et-filtres-medians-exacts"></a>

**Flous et filtres médians exacts.** Deux opérations travaillent sur des plans
NumPy et rendent le même résultat que SciPy :

- `plane_gaussian(plan, σ)` reprend le noyau de `scipy.ndimage.gaussian_filter`
  (troncature à 4 σ, rayon `int(4σ + 0,5)`) et son bord `reflect`. Sur CUDA, la
  voie exacte accumule chaque passe en float64 puis arrondit au type d'entrée,
  comme les tampons double de SciPy et sa sortie intermédiaire ; les
  algorithmes cuDNN sont déterministes et TF32 désactivé. Le test synthétique
  admet 1 ulp ; sur quatre images réelles, le résultat était identique au bit
  près. MPS n'a pas de float64 : accumulation en float32, écart relatif de
  l'ordre de 1e-6 ; un plan float64 y est refusé. Un plan 2D d'un autre type,
  ou le CPU, passe par SciPy ;
- `median_filter(plans, taille)` filtre un plan ou une pile de plans par tri
  des fenêtres dépliées, par tranches de lignes (`MEDIAN_CHUNK_BYTES` =
  256 Mio). La médiane d'un nombre impair de valeurs est une valeur du plan :
  aucun arrondi, donc résultat identique au bit près à
  `scipy.ndimage.median_filter`, aussi en float32 sur MPS. Bords `reflect` ou
  `nearest` ; taille paire, autre bord, type non flottant, valeur non finie
  ou float64 sur MPS passent par SciPy.

Les tests automatiques de ces deux opérations (`tests/test_torch_backend.py`)
s'exécutent sur tenseurs CPU qui suivent les voies CUDA et MPS, jamais sur le
matériel. Sur CUDA réel, seuls des essais manuels sur images réelles ont été
faits (masques de qualité et rapports d'artefacts identiques à SciPy). La
voie MPS n'a jamais été exécutée sur un vrai Mac.

Le réglage `torch.backends.cudnn.flags` est global au processus : en sortant
de son contexte, un fil rétablirait TF32 pendant la convolution d'un autre.
Les convolutions CUDA déterministes (`plane_gaussian` exact et les flous de
`_torch_gaussian` sur CUDA) sont donc sérialisées entre fils par un verrou de
module (`_CUDNN_FLAGS_LOCK`, via `_deterministic_cudnn`). Seul l'envoi des
calculs à la file du GPU se fait sous le verrou ; le rapatriement vers l'hôte
est hors verrou. Sur une référence RGB de 3000 × 3000 pixels, la préparation a
pris 6,8 s avec ou sans verrou, avec des masques identiques.

Les sorties d'image et petites matrices de statistiques sont rapatriées
explicitement vers NumPy. `TorchArrayAPI` expose uniquement les opérations
requises par les formules partagées du bruit, de la couleur et d'AutoGHS, sans
redirection implicite vers NumPy pour une opération manquante. PyTorch
n'intercepte pas les appels `np.*` sur ses tenseurs : le code partagé appelle
`xp.size`, `xp.copy` ou `xp.min(..., axis=)` plutôt que les méthodes NumPy des
tableaux. Les opérations reprennent les conventions NumPy :

- `histogram` utilise les bornes de `numpy.histogram` au type des valeurs. Une
  valeur sur une borne intérieure va dans la classe de droite, la borne finale
  appartient à la dernière classe, les valeurs hors domaine et NaN sont
  ignorées. Sans poids, les effectifs sont des entiers int64.
- Sur CUDA, sans poids, sur `[0,1]` avec 2^k classes, `torch.histc` remplace
  ce calcul : `x·2^k` y est exact et chaque valeur tombe dans la classe NumPy.
  Ses effectifs flottants ne sont exacts que jusqu'à 2^24 ; l'image est donc
  comptée par tranches de 2^24 valeurs.
- `searchsorted` compare un seuil scalaire sans le convertir au type du
  tableau ; `interp` reste constant hors de la grille, comme `numpy.interp`.
- `sort` et `argsort` sont stables ; `nonzero` rend un tuple d'indices ;
  `linspace` calcule ses points avec NumPy avant transfert.
- `cumsum` en float32 peut différer de NumPy par l'ordre d'accumulation
  (tolérance relative `2e-6` dans les tests) ; les effectifs entiers restent
  exacts.
- La moyenne d'un masque booléen compte les pixels en int32 avant division.
- `maximum` et `minimum` avec un scalaire passent par `clamp_min` et
  `clamp_max` : le scalaire n'est pas copié vers le GPU. Une telle copie
  synchrone attendrait la fin de tous les calculs en file sur CUDA.
- Sur MPS, `asarray` convertit en float32 un tableau float64 transmis sans
  type explicite. Les flux qui exigent float64 choisissent le CPU avant tout
  calcul, comme indiqué ci-dessus.

## 4. Vérifications et limites

Les tests comparent les calculs tensoriels sur CPU à NumPy/SciPy, y compris
les tuiles minces, le bruit faible sur gradient fort, les masques, les médianes
et la conservation des couleurs et de la luminosité. Les opérations d'AutoGHS
sont comparées une à une à NumPy. Le chemin rapide `torch.histc` est comparé à
NumPy sur CUDA avec 17 millions de valeurs, des NaN et une classe de plus de
2^24 valeurs, en float32 et float64. Ces tests ne mesurent
pas l'accélération. Les tests matériels CUDA/MPS sont conditionnels et indiquent
explicitement leur absence. L'exécution MPS reste à vérifier sur Mac lorsque
les validations sont faites sur Linux.

Aucun benchmark lourd n'a été ajouté. Sur de petits lots, les transferts et
tris peuvent coûter plus que NumPy ; le bruit garde son choix CPU automatique
sous 32 tuiles. Sur MPS, le retrait des plans CPU limite le gain maximal.

Références : [backend MPS](https://docs.pytorch.org/docs/main/notes/mps.html),
[médiane PyTorch](https://docs.pytorch.org/docs/stable/generated/torch.median.html)
et [gaussienne SciPy](https://docs.scipy.org/doc/scipy/reference/generated/scipy.ndimage.gaussian_filter.html).
