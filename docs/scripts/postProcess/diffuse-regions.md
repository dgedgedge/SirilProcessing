# Échantillonnage des régions diffuses

[postProcess](README.md) › [Contrôles de qualité](quality.md)

## 1. Objectif et périmètre

`DiffuseSignalProcessor` compare le signal diffus à l'image qui entre dans le
traitement évalué. Les régions viennent des composantes connexes du masque
d'objets de cette référence ; les régions de moins de 64 pixels sont exclues.
Ce ne sont ni les tuiles de bruit ni nécessairement des objets astronomiques
indépendants. Une galaxie peut être fragmentée par la segmentation.

Le contrôle évalue par défaut au plus **256 régions**, sélectionnées avant les
mesures photométriques et les filtrages multiscales. Les candidats utilisent les
mêmes régions pour une même référence et un même plafond. Aucune sélection ne
dépend du résultat après restauration, de sa perte de flux ou de son verdict.

## 2. Option et compatibilité

| Option | Défaut | Signification |
| --- | ---: | --- |
| `--quality-max-diffuse-regions` | 256 | Nombre maximal de régions évaluées ; **0 = toutes** |

L'option appartient à `DiffuseSignalProcessor`. Sa déclaration remonte par
`parameter_children` et `add_arguments` ; la priorité reste CLI > JSON > défaut.
La référence conserve son réglage pour les méthodes historiques `signal` et
`evaluate`, sans dépendre d'une modification ultérieure de la configuration.
Un appel explicite au processeur peut fournir une surcharge ponctuelle.
Un plafond négatif, booléen ou non entier est refusé. Un plafond non nul trop
petit pour représenter toutes les classes de taille présentes est refusé avec
le nombre minimal de classes, plutôt que d'en supprimer silencieusement.

Exemples d'options à ajouter à une commande postProcess habituelle :

```text
--quality-max-diffuse-regions 128
--quality-max-diffuse-regions 0
```

Cette option ne change pas `quality-max-noise-tiles`, ni le nombre d'étoiles
mesurées. Le choix CPU/GPU des filtrages est décrit dans la section 6.

## 3. Classes de taille et répartition spatiale

`lib.diffuse_regions.select_diffuse_regions(bounds, sizes, shape, maximum)`
retourne des descripteurs immuables `DiffuseRegion` et un audit JSON.
L'aire est le nombre de pixels du masque de l'objet, avant dilatation et
exclusion stellaire. Les classes sont logarithmiques, par octaves d'aire :
64–127, 128–255, 256–511 pixels, etc. Il ne s'agit pas de la taille de la
fenêtre incluant les marges.

Chaque classe occupée reçoit au moins un représentant. Si le budget le permet,
chaque quadrant occupé de chaque classe reçoit un représentant. Le reste est
réparti selon des quotas proportionnels à la racine de l'effectif disponible,
sans dépasser cet effectif. L'allocation successive privilégie le rapport
`racine(effectif) / quota courant`. Les tailles rares pèsent ainsi davantage
que dans un tirage uniforme de toutes les régions.

Dans chaque classe :

1. La région de plus grande aire est conservée.
2. Les quadrants manquants sont couverts lorsque le quota le permet, en
   privilégiant leur plus grande région.
3. Les places restantes maximisent la distance minimale aux centres déjà
   sélectionnés. Les coordonnées sont relatives à la hauteur et à la largeur
   du champ pour tenir compte des mosaïques allongées.

La position utilisée est le centre de la boîte englobante, pas le centre de
flux. Les ex aequo favorisent l'aire puis l'identifiant de région ; il n'y a
pas de tirage aléatoire. Le résultat final retrouve l'ordre des identifiants.
Avec un plafond suffisant ou zéro, toutes les régions admissibles sont gardées.

## 4. Mesures et audit

Les ouvertures, marges, exclusions, estimations de fond, bootstrap et filtres
multiscales restent ceux du [contrôle du signal diffus](quality.md).
Les calculs de flux avant/après et les seuils sont inchangés pour chaque région
retenue. Une région non retenue n'est pas évaluée ni comptée comme PASS.
Le verdict agrégé porte uniquement sur les régions évaluées : un échantillon
sans perte détectée ne prouve pas l'absence de perte dans les régions omises.

Le champ `diffuse.sampling` du rapport contient :

- le plafond, les effectifs disponibles, évalués et omis, et le mode exhaustif ;
- les limites d'aire, effectifs et quadrants disponibles/évalués de chaque classe ;
- les identifiants, aires et fenêtres des régions retenues ;
- la méthode déterministe utilisée.

Les objets et canaux évalués restent détaillés dans `diffuse.per_region`.
Le chronométrage `Qualité — signal diffus` comprend la sélection et les mesures.
La dépendance `diffuse_regions.py` est incluse dans l'empreinte des chaînes de
restauration afin de ne pas réutiliser un résultat calculé avec une autre sélection.

## 5. Vérifications et limites

`test_diffuse_regions.py` couvre des populations de tailles très déséquilibrées,
les quadrants, les grandes régions rares, les coordonnées identiques, les champs
vides, le mode exhaustif, les options récursives et la priorité CLI/JSON.
Un essai contrôlé compare les mesures retenues au calcul exhaustif et vérifie
que changer les intensités du candidat ne change pas la sélection.

Un plafond très réduit peut ne pas représenter tous les quadrants de chaque
classe ; l'audit le montre. Le choix par aire et position ne garantit pas la
représentativité de la luminosité, du contraste ou du type physique d'objet.
Les ouvertures de régions distinctes peuvent se chevaucher. Une grande région
coûte davantage qu'une petite : le gain de temps n'est pas nécessairement
proportionnel au nombre de régions supprimées. Utiliser le mode exhaustif
pour confronter ponctuellement l'échantillon à une référence complète.

## 6. Filtrages multiscales sur GPU

`DiffuseFilterBackend` dans `lib.diffuse_filters`, construit sur le
[moteur PyTorch commun](torch-compute.md), exécute les convolutions des
fenêtres retenues. Le choix suit la politique commune `--compute-backend auto`
(par défaut) ou `cpu`. La surcharge locale appartient à `DiffuseSignalProcessor` :

| Option | Défaut | Effet |
| --- | --- | --- |
| `--quality-diffuse-backend` | non définie | Suit `compute-backend` ; surcharge possible `auto`, `cpu`, `cuda` ou `mps` |

`--quality-diffuse-backend cuda` exige CUDA et `mps` exige Metal sur Mac.
Avec `auto`, PyTorch privilégie CUDA puis MPS ; le contrôle initial choisit
SciPy CPU si les opérations ou la mémoire nécessaires sont indisponibles.
Une erreur de calcul après initialisation se propage sans reprise CPU.
PyTorch est déjà installé pour les moteurs de restauration ; aucune dépendance
supplémentaire n'est nécessaire pour ces filtres.

<a id="plan-image-avant"></a>

### 6.1. Plan de l'image avant

Les régions retenues, leurs fenêtres, ouvertures et couronnes de ciel, les
tuiles d'au moins 16 pixels d'ouverture, et, par canal, le fond, le flux et le
σ de l'image avant ne dépendent pas du candidat. Ils forment le **plan** de la
référence, calculé une fois par référence préparée et par plafond de régions,
puis réutilisé par tous les candidats d'une recherche (cache de quatre plans
dans la référence). Le verdict `UNKNOWN` d'une région sans couronne de ciel
(`NO_LOCAL_SKY`) ou au SNR avant trop faible (`LOW_DIFFUSE_SNR`) en fait partie.
Les formules et les types sont ceux du calcul complet : les résultats sont
identiques au bit près. Seules les grandeurs du candidat (fond et flux après,
blocs, filtres multiscales) sont mesurées à chaque essai.

### 6.2. Mode fenêtre

La segmentation, l'échantillonnage, les ouvertures et couronnes, les flux,
les estimations de fond et le bootstrap restent sur CPU. En mode fenêtre,
chaque fenêtre admissible est transférée sur le GPU, l'une après l'autre. Les
deux plans de structure et de résidu sont filtrés par convolutions PyTorch
séparables, sans mélange entre plans.
Si leurs types diffèrent, ils sont filtrés séparément pour conserver leur
précision. Le repliement des indices reproduit le mode `reflect` de SciPy,
qui inclut les pixels de bord, contrairement au padding `reflect` natif PyTorch.
La troncature vaut quatre écarts types. La médiane paire moyenne les deux
valeurs centrales, comme NumPy. TF32 est désactivé pendant les convolutions
CUDA pour préserver la précision. Seuls les effectifs et amplitudes scalaires
reviennent au CPU.

MPS ne prend pas en charge float64 : en présence de tels plans, `auto` choisit
CPU avant les fenêtres ; `mps` imposé produit une erreur explicite. Il n'y a
pas de conversion silencieuse vers float32.

Le contrôle mémoire utilise une estimation de 128 octets par pixel de la plus
grande fenêtre et une limite de 80 % de la mémoire disponible.

### 6.3. Mode image entière (GPU)

Sur CUDA ou MPS, le mode **image entière** remplace les fenêtres quand trois
conditions sont réunies au contrôle du moteur :

- la marge des fenêtres autour de l'ouverture couvre le rayon de chaque noyau
  (`int(4 × échelle maximale) + min(2 × croissance, 8)` au moins égal à
  `int(4 × échelle + 0,5)` pour chaque échelle) : les bords réfléchis d'une
  fenêtre n'atteignent alors jamais son ouverture, et filtrer l'image entière
  donne les mêmes valeurs dans l'ouverture. C'est le cas avec les échelles et
  la croissance par défaut ;
- l'image avant, le candidat et les cartes de σ sont en float32 ;
- l'image entière tient dans 80 % de la mémoire libre, estimée à
  `IMAGE_BYTES_PER_PIXEL` = 48 octets par pixel d'un canal (avant et
  différence, copies de bord, sortie, plans filtrés gardés et seuils, en
  float32).

Sinon, le mode fenêtre est gardé. Par canal, l'image avant et la différence
après − avant sont filtrées une fois par échelle sur toute l'image. L'image
avant est d'abord décalée d'un niveau commun, la médiane des fonds avant des
régions : proche du ciel, cette soustraction est exacte pour les pixels de
ciel (lemme de Sterbenz), et la structure filtrée reste petite. Chaque
fenêtre retranche ensuite, pixel par pixel, l'écart entre son fond et ce
niveau, arrondi en float32 ; le noyau étant de somme 1, retrancher avant ou
après le filtrage revient au même, aux arrondis float32 près.

Toutes les fenêtres d'un canal sont traitées **ensemble** à chaque échelle :

1. les pixels d'ouverture de toutes les fenêtres sont rassemblés, fenêtre par
   fenêtre ; un pixel commun à deux ouvertures dilatées figure dans chacune ;
2. les valeurs non retenues (structure filtrée au plus égale au seuil) sont
   remplacées par +∞,
   triées par valeur, puis d'un tri stable par fenêtre (clé int32, accepté par
   MPS) : chaque fenêtre garde ses valeurs retenues triées, les exclues après ;
3. la médiane de chaque fenêtre est lue à ses rangs centraux (moyenne des deux
   valeurs centrales d'un effectif pair) ; effectifs et NaN sont comptés par
   `index_add_` ; un NaN parmi les valeurs retenues donne NaN, comme NumPy ;
   comme en mode fenêtre, une échelle de moins de 32 valeurs retenues n'est
   pas rapportée ;
4. effectifs et médianes de toutes les échelles reviennent au CPU en une seule
   lecture par canal.

Les médianes sont identiques à celles de chaque fenêtre prise seule. Le
regroupement évite une dizaine de lancements de noyaux GPU et deux
synchronisations par fenêtre et par échelle, coûteux quand les contrôles
tournent en threads. Les rapports d'artefacts sont restés identiques octet
pour octet à ceux du traitement fenêtre par fenêtre du même mode, sur des
zones et une image entière réelles ;
sur une zone, le contrôle diffus en série passe de 0,44 à 0,32 s.

Les écarts au mode fenêtre se limitent aux arrondis float32. Les tests
comparent les amplitudes du mode image entière à celles du CPU avec la
tolérance du mode fenêtre et vérifient les mêmes décisions.

### 6.4. Audit et vérifications

L'audit `diffuse.backend` indique le moteur effectif, l'implémentation, le
mode (`image` ou `window`), la politique demandée, la raison du choix, la
mémoire estimée, la version PyTorch et le nombre de fenêtres et d'échelles
filtrées. La [préparation des masques](quality-processors.md#preparation-reference)
a son propre moteur, `--quality-mask-backend` ; ses supports de convolution
normalisée sont calculés une fois pour tous les canaux.

Les définitions de flux, seuils et verdicts sont identiques aux calculs CPU.
Les tests comparent les amplitudes avec une tolérance de
`3e-9 + 3e-5 × abs(amplitude CPU)` et vérifient les décisions : cette tolérance
est une vérification numérique, pas un nouveau seuil scientifique.
Les bords, petits axes et médianes sont aussi vérifiés avec PyTorch sur CPU.
Les tests CUDA et MPS sont ignorés sans matériel compatible. Aucune voie MPS
n'a été exécutée sur un vrai Mac, en particulier le tri stable (`argsort`) et
`index_add_` du regroupement des fenêtres ; cette validation reste à faire.

Références : [convolution PyTorch](https://docs.pytorch.org/docs/stable/generated/torch.nn.functional.conv2d.html),
[backend MPS](https://docs.pytorch.org/docs/stable/notes/mps.html)
et [filtres SciPy](https://docs.scipy.org/doc/scipy/reference/generated/scipy.ndimage.gaussian_filter.html).
