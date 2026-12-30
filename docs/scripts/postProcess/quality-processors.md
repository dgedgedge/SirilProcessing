# Processeurs des contrôles de restauration

[Documentation](../../README.md) › [postProcess](README.md) › Processeurs de qualité

## 1. Responsabilités et séquence

Les analyses indépendantes sont des classes dérivées de `processor`, avec
`post_process`, `add_arguments` et `parameter_children`. Les algorithmes des
mesures sont décrits dans la [référence scientifique](quality.md) ; cette page
explique leur exécution et leurs interfaces.

`RestorationEvaluationProcessor` est l'orchestrateur du contrôle final. Il
appelle récursivement les sous-processeurs ; chaque feuille effectue uniquement
son analyse. L'arbre d'exécution est le suivant :

```text
RestorationEvaluationProcessor
├── ReferencePreparationProcessor       si la référence n'est pas déjà préparée
│   ├── MaskPreparationProcessor        cartes et masques fixes
│   └── SkyTileProcessor                tuiles admissibles selon ces masques
├── StellarAssessmentProcessor
│   ├── SirilStarDetectionProcessor      catalogues avant/après
│   └── StarComparisonProcessor          appariement et représentativité
│       └── ReferenceStarMeasurementProcessor
│                                       ajustements locaux aux positions initiales
└── ArtifactQualityProcessor
    ├── LegacyNoiseProcessor             diagnostic historique des hautes fréquences
    ├── StellarRingProcessor             profils radiaux et nouveaux anneaux
    ├── StellarHaloProcessor             halos sombres, anneaux brillants, rebonds, aplats
    ├── ChromaticFringeProcessor         franges colorées au bord des étoiles (RGB)
    ├── StellarGhostProcessor            copie décalée des étoiles, rapport des pics
    └── ReferenceEvaluationProcessor
        ├── GeometryQualityProcessor    dimensions, finitude et métadonnées
        ├── SkyNoiseProcessor           dispersion et incertitude sur tuiles fixes
        ├── DiffuseSignalProcessor      flux et résidus des régions diffuses
        ├── StellarFluxProcessor        photométrie d'ouverture des étoiles
        └── SaturationQualityProcessor  nouveaux pixels à saturation normalisée
```

Les masques précèdent les tuiles, qui dépendent de leurs exclusions. Les mesures
stellaires utilisent le catalogue initial ; les anneaux et flux stellaires
utilisent les positions appariées. Les diagnostics de bruit et de signal diffus
ne dépendent pas de ces mesures stellaires. Ils restent exécutés par
l'orchestrateur complet même si la cohorte stellaire est insuffisante : les
mesures stellaires manquantes sont alors inconnues. Une erreur technique ou
une géométrie invalide reste bloquante.

<a id="metadata-check"></a>

`GeometryQualityProcessor` exige aussi que le moteur conserve `ROWORDER`
(orientation), `BUNIT`, `BAYERPAT` et les clés WCS suivantes, sous leurs
formes exactes du standard, repère alternatif compris : `CTYPEi`, `CRPIXi`,
`CRVALi`, `CDELTi`, `CUNITi`, `CROTAi`, `CDi_j`, `PCi_j`, `PVi_m`, `PSi_m`,
`WCSAXES`, `LONPOLE`, `LATPOLE`, `RADESYS` (et l'ancien `RADECSYS`), `EQUINOX`
et les coefficients SIP (`A_`, `B_`, `AP_`, `BP_` suivis de `ORDER`, `DMAX` ou
`p_q`). Ces clés sont prises dans les deux en-têtes : une de ces clés retirée ou
ajoutée par le moteur est un rejet, une clé ajoutée hors de cette liste
(`PSF…`, `CDATE`) ne l'est pas. Les extensions FITS sont comparées à
l'identique, en nombre, en-têtes et données. Dans l'en-tête principal, les
textes sont comparés à l'identique. Si les deux
en-têtes sont en ICRS, `EQUINOX`, qui ne s'y applique pas, est retiré de la
comparaison : il peut changer ou disparaître. Chaque valeur numérique admet un
écart relatif de 1e-10 de sa propre valeur, sans écart absolu, y compris pour
les coefficients SIP et `PV` ; un zéro réécrit doit rester zéro. Siril réécrit
parfois un terme `PC` avec un chiffre d'arrondi de plus (écart relatif 1e-15),
ce qui faisait rejeter à tort une sortie valide. Un écart absolu fixe aurait
accepté la modification d'un coefficient SIP d'ordre élevé, minuscule en valeur
mais capable de déplacer les bords de l'image de dizaines de pixels. Pour un
terme `PC` ou `CDELT`, l'écart toléré correspond à environ 1e-6 px à 10 000 px
du centre de référence. Ce n'est pas une borne générale : les clés sont
comparées une à une, sans calcul du déplacement résultant. Tout écart supérieur
est un rejet.

Les contrôles indépendants d'un même niveau s'exécutent simultanément ; l'ordre
de l'arbre reste celui des audits et des rapports
([exécution simultanée](#execution-simultanee)).

Le mode `legacy` n'exécute pas les diagnostics fiables de référence : il conserve
ses anciennes règles de bruit et d'anneaux. La comparaison de chaînes utilise
le mode `reliable`. Les critères d'acceptation et le classement restent dans les
moteurs et l'orchestrateur de restauration ; aucun processeur de mesure ne
choisit une image gagnante.

<a id="stellar-halo-processor"></a>

### 1.1. Halos et anneaux autour des étoiles brillantes

`StellarHaloProcessor` voit les artefacts d'une déconvolution trop poussée ou
d'une PSF sans ailes, que `StellarRingProcessor` ne voit pas : son fond est pris
à 2,5–3 FWHM, dans l'artefact lui-même. Pour chaque étoile appariée, les
distances sont en multiples de sa FWHM avant traitement :

- fond et bruit σ du ciel : médiane et MAD normalisée de l'anneau 6–8 FWHM ;
- profils : médianes d'anneaux de 1 px entre 1 et 5 FWHM, moins le fond ;
- halo sombre ajouté : `min(0, profil avant) − min(0, profil après)`, en σ ;
- anneau brillant ajouté : maximum de `profil après − profil avant` au-delà
  de 1,5 FWHM, rapporté à `√(σ² + (0,1 × profil avant)²)` ; la tolérance
  locale ignore les variations noyées dans la lumière de l'étoile ;
- remontée ajoutée : plus forte remontée du profil vers l'extérieur après un
  minimum, `max_j (p_j − min_{i<j} p_i)`, après moins avant, en σ. Elle voit
  l'anneau fin qui borde un disque sombre sans passer sous le ciel ;
- aplat : grain de l'anneau 1,3–3 FWHM (MAD de l'écart au filtre médian d'une
  FWHM) rapporté à celui de l'anneau lointain, après sur avant.

Seules les étoiles dont le pic dépasse 10 σ sont jugées. Les fractions
comptent les étoiles au-delà de 1 σ : sur toutes les étoiles jugées pour le
halo sombre, sur le quart le plus brillant (au moins cinq étoiles) pour
l'anneau brillant, la remontée et l'aplat (grain conservé sous 50 %). Les
médianes des cinq plus brillantes complètent l'anneau et la remontée. Les
champs par canal (`dark_halo_fraction`, `bright_ring_fraction`,
`brightest_ring_sigma`, `ring_rebound_fraction`, `brightest_rebound_sigma`,
`flat_ring_fraction`, `texture_kept_median`) sont agrégés par
`ArtifactQualityProcessor` en maxima `max_…` sur les canaux mesurés : un
canal sans étoile jugeable ne masque pas l'échec d'un autre ; le maximum vaut
`null` seulement si aucun canal n'est mesuré. Les seuils et motifs de rejet appartiennent à la netteté :
voir [contrôles d'acceptation](deconvolution.md#contrôles-dacceptation).

<a id="chromatic-fringe-processor"></a>

### 1.2. Franges colorées au bord des étoiles

`ChromaticFringeProcessor` voit le liseré bleu d'un côté de l'étoile et orangé
de l'autre que laisse une netteté appliquée canal par canal : chaque canal
raidit son bord séparément, et un léger décalage d'origine entre canaux
(de l'ordre de 0,1 à 0,2 FWHM), invisible sur un bord doux,
devient visible. Les contrôles canal par canal ne le voient pas. Pour chaque
étoile appariée, les distances sont en multiples de sa FWHM avant traitement :

- fond de chaque canal : médiane de l'anneau 6–8 FWHM ;
- profil normalisé `n_c` : canal moins son fond, divisé par son flux dans le
  disque de 3 FWHM ; une couleur d'étoile uniforme s'annule ;
- écart de teinte : dans la couronne 0,5–1,5 FWHM, `max_c |n_c / n̄ − 1|`,
  moyenne pondérée par `n̄` (moyenne des canaux) sur les pixels où `n̄ > 0` ;
  sans unité, 0 pour des canaux de même forme ;
- frange ajoutée : écart après moins écart avant.

Une étoile n'est jugée que si, avant et après, elle est entièrement dans
l'image, ses pixels sont finis, le flux de chaque canal et le σ du ciel (MAD
normalisée de la moyenne des canaux dans l'anneau 6–8 FWHM) sont positifs, et
la couronne compte au moins cinq pixels à `n̄ > 0`. Son pic (maximum de la
moyenne des canaux dans un rayon de `max(1 px, 0,5 FWHM)`) doit atteindre 10 σ
avant traitement. La valeur retenue, `chromatic_fringe_added`, est la médiane
de la frange ajoutée sur le quart le plus brillant de ces étoiles, complété
aux cinq plus brillantes s'il en compte moins ; sous cinq étoiles jugées, sur
toutes. Elle vaut `null` en monochrome ou sans étoile jugeable. Le
sous-rapport `chromatic_fringes` contient aussi `fringe_stars` (par étoile :
`reference_id`, `peak_sigma`, `before`, `after`, `added`) et
`fringe_star_count` (nombre d'étoiles retenues pour la médiane, pas d'étoiles
jugées) ; `ArtifactQualityProcessor` expose la valeur en
`max_chromatic_fringe`. Le bruit pèse peu : l'écart avant ne dépend pas de
l'éclat des étoiles. Seuil, étalonnage et motif de rejet : voir
[contrôles d'acceptation](deconvolution.md#contrôles-dacceptation).

<a id="stellar-ghost-processor"></a>

### 1.3. Copie décalée des étoiles et rapport des pics

`StellarGhostProcessor` voit une copie de chaque étoile, faible et au même
décalage de quelques FWHM dans toute l'image, que le `rl` de Siril 1.4.6 peut
ajouter. Les contrôles par étoile ne la voient pas : elle tombe hors de leurs
couronnes, et la FWHM mesurée baisse quand même. Méthode propre au projet,
sans article de référence. Sans étoile appariée, toutes les valeurs sont
`null`.

**Copie décalée.** FWHM : médiane des FWHM avant traitement des étoiles
appariées, unique pour tout le champ. Sur la luminance (moyenne des canaux),
avant puis après :

1. champ d'étoiles : luminance moins son flou gaussien d'écart type
   2 FWHM (passe-haut), borné à [0 ; centile 99,9] pour que les étoiles les
   plus brillantes ne dominent pas, puis centré (moyenne nulle) ;
2. autocorrélation de ce champ par FFT (circulaire), normalisée à 1 au
   décalage nul, sur une fenêtre de demi-côté `⌈6 × FWHM⌉` ;
3. excès : autocorrélation après moins avant ; valeur retenue,
   `max_stellar_ghost` : son maximum dans la couronne de 1,5 à 6 FWHM du
   décalage nul.

Pixels non finis : le masque commun retient les pixels finis à la fois avant
et après. Hors de ce masque, chaque image est complétée par la médiane de ses
propres pixels sur ce masque (avant par la médiane d'avant, après par celle
d'après). Sans pixel fini commun, l'excès vaut `null`.
Une copie commune à toutes les étoiles crée un pic à son décalage ; une
netteté légitime ne fait que resserrer le pic central, à moins de 1,5 FWHM.
Le sous-rapport `stellar_ghosts.ghost` donne `excess`, le décalage `dy_px`,
`dx_px`, `distance_fwhm` et `fwhm_px`.

**Rapport des pics.** Pour chaque étoile appariée, à sa position avant
traitement et avec sa propre FWHM avant traitement : pic = maximum dans le disque de rayon `max(1 px, 0,5 FWHM)`,
moins le fond (médiane de l'anneau 6–8 FWHM) ; σ du ciel : MAD normalisée du
même anneau. L'étoile est jugée si elle est entièrement dans l'image avec des
pixels finis, si σ > 0, si son pic avant est positif, d'au moins 10 σ, et si
son maximum avant reste sous 95 % du maximum de la luminance (étoile non
saturée). Rapport : pic après / pic avant. Valeur retenue,
`min_stellar_peak_ratio` : médiane sur le quart le plus brillant (en σ),
complété aux cinq plus brillantes s'il en compte moins ; sous cinq étoiles
jugées, sur toutes. Le sous-rapport contient `peak_stars` (`reference_id`,
`peak_sigma`, `ratio`) et `peak_star_count` (étoiles de la médiane).

`ArtifactQualityProcessor` expose `stellar_ghosts`, `max_stellar_ghost` et
`min_stellar_peak_ratio`. Seuils, étalonnage, motifs de rejet et cas du
contrôle final d'une chaîne avec débruitage : voir
[copie décalée et pics](deconvolution.md#stellar-ghosts).

## 2. Interfaces et données partagées

Les classes d'analyse d'image sont regroupées dans `lib.quality_processors` ;
les classes stellaires sont dans `lib.quality_star_processors`.
`QualityContext` porte les chemins source/candidat, leurs plans normalisés,
la référence préparée et les paires stellaires. Les sous-processeurs partagent
ce contexte : ils ne relisent pas les grands plans pour chaque diagnostic.
Les ajustements stellaires lisent le canal nécessaire aux fenêtres de mesure.

Les tableaux de la référence sont scellés en lecture seule après préparation.
Les contrôles n'écrivent pas dans les images candidates. La détection écrit
les catalogues TSV explicitement demandés ; les masques et aperçus continuent
d'être publiés par les appels existants. Un catalogue de référence commun peut
être réutilisé entre contrôles finaux du même lancement.

Chaque sous-processeur accepte :

- `input_path` : candidat du contexte, ou source pour la préparation ;
- `output_path` : rapport JSON, ou `None` pour un sous-appel en mémoire ;
- `args` : options scientifiques résolues pour l'appel.

Les constructeurs reçoivent le contexte et, selon l'étape, les catalogues,
le canal, le rayon de mesure ou le dossier de travail. Les options communes
restent déclarées une seule fois, et le graphe `parameter_children` permet à
`Config` de recenser les enfants sans les instancier.

Les fonctions historiques `artifact_metrics`, `compare_star_catalogs` et
`measure_reference_catalog`, ainsi que les méthodes `QualityReference.noise`,
`signal`, `stellar_flux` et `evaluate`, délèguent à ces processeurs. Les champs
scientifiques et les unités restent identiques : FWHM et distances en pixels,
rapports sans unité, flux en somme de pixels normalisés.

Les options et leurs défauts sont déclarés par leurs propriétaires :

| Classe | Paramètres |
| --- | --- |
| `MaskPreparationProcessor` | seuil des sources, échelles, croissance des masques ; moteur des flous et des cartes locales ([préparation de la référence](#preparation-reference)) |
| `SkyTileProcessor` | taille des tuiles |
| `DiffuseSignalProcessor` | plafond des régions, stratifié par tailles et positions ; backend des filtres multiscales |
| `SkyNoiseProcessor` | effectif minimal, gain, significativité, plafond et lots |
| `FluxQualityProcessor`, base des flux diffus et stellaires | perte de flux, contrôle du signal diffus |
| `ArtifactQualityProcessor` | mode de qualité |
| `SirilStarDetectionProcessor` | canal de détection |
| `StarComparisonProcessor` | rayon, effectif, fraction et appariement manuel |
| `ReferenceStarMeasurementProcessor` | activation des mesures aux positions initiales |

Les orchestrateurs appellent récursivement `add_arguments` sur leurs
`parameter_children`. Les branches partagées évitent les doublons.
`RestorationQuality` reste une façade qui collecte les déclarations et défauts
des processeurs d'image. Les noms CLI et JSON historiques sont conservés,
ainsi que la priorité CLI > JSON > défauts locaux, la sauvegarde explicite
et les instantanés indépendants.

## 3. Rapports et chronométrage récursif

Chaque processeur ajoute un champ `processing` à son résultat :

| Champ | Signification |
|---|---|
| `processor` | Classe réellement exécutée |
| `stage` | Identifiant du contrôle |
| `duration_seconds` | Temps mural du calcul et de ses sous-appels, hors écriture finale du JSON propre à ce processeur |
| `execution_status` | `completed` ou `failed`, indépendamment du verdict scientifique |
| `children` | Audits de durée des enfants réellement exécutés |

Une feuille a une liste `children` vide. Un parent inclut le coût de ses enfants :
**ne pas additionner les durées de plusieurs niveaux**. Les durées de contrôles
exécutés simultanément se recouvrent aussi : leur somme dépasse le temps écoulé.
Les journaux INFO annoncent chaque durée à la fin de l'appel, y compris en cas
d'échec. Un rapport demandé conserve l'erreur et les durées déjà disponibles,
puis l'exception d'origine est propagée. Après une erreur technique, les audits
`children` s'arrêtent au contrôle en échec, dans l'ordre de l'arbre ; les
contrôles déjà lancés en même temps vont toutefois à leur terme, sans figurer
dans l'audit. Un simple verdict scientifique `UNKNOWN` n'a pas cet effet sur
les diagnostics indépendants.

La préparation partagée reste accessible dans
`quality_reference.preparation_processing`, ou dans
`artifacts.reference.preparation_processing`. Le contrôle final d'une variante
contient son arbre `processing` ; les mesures locales le conservent dans
`comparison.processing` et `artifacts.processing`. Les rapports moteurs
contiennent aussi la durée de leur détection Siril, y compris pour les essais
de déconvolution. Ces détails complètent les [temps par moteur et par chaîne](timings.md).

La détection est séparée du calcul de débruitage ou de déconvolution Siril pour
mesurer son propre coût. Dans une déconvolution, toutes les détections d'une
exécution passent par une seule session Siril
([session persistante](../lightProcess/reference/SIRIL_API.md#session-persistante)) :
le lancement de Siril (environ une seconde) n'est payé qu'une fois. Les autres
appels Siril (déconvolution `rl`, PSF aveugle, débruitage) gardent une
session propre par lot. Aucun cache entre lancements n'est introduit.

<a id="caches-image-avant"></a>

Dans un même processus, une recherche de netteté évalue des dizaines de
candidats contre la même image avant. Les mesures de cette image qui ne
dépendent pas du candidat sont calculées une fois puis réutilisées
(`BoundedCache`, la plus anciennement lue sortant d'abord). Sauf les deux
dernières lignes du tableau, portées par la référence préparée et par
l'exécution de déconvolution, chaque cache est porté par la classe de son
processeur : c'est un état partagé par tous les threads du processus (pas avec
les processus fils), borné et sans effet sur les résultats. Deux threads qui demandent en même temps une mesure absente
peuvent la calculer chacun, avec le même résultat :

| Mesure réutilisée | Clé | Entrées |
|---|---|---|
| Ajustements aux positions initiales (`ReferenceStarMeasurementProcessor`) | fichier (chemin résolu, inode, taille, dates de modification et de changement d'état), canal, rayon, catalogue | 8 |
| Autocorrélation du champ d'étoiles (`StellarGhostProcessor`) | contenu du plan (forme, type, empreinte BLAKE2 des octets), FWHM | 8 |
| Masque de ciel (40e centile) et bruit avant du diagnostic historique (`LegacyNoiseProcessor`) | contenu du plan | 8 |
| Mesures avant de chaque étoile pour les halos (`StellarHaloProcessor`) : fenêtre, fond et σ du ciel, pic, profil, profondeur, remontée, puis grain de l'anneau | contenu du plan, puis position et FWHM de l'étoile | 8 plans, 8 192 entrées par plan |
| Géométries des anneaux (`StellarRingProcessor`, `StellarHaloProcessor`) : masques et index des anneaux de 1 px | rayon et FWHM ; décalage sous-pixel en plus pour les halos | 2 048 par classe |
| Plan du signal diffus (`DiffuseSignalProcessor`), voir [régions diffuses](diffuse-regions.md#plan-image-avant) | référence préparée, plafond des régions | 4 par référence |
| Seuils de relèvement du halo sombre ([déconvolution](deconvolution.md#deconvolution-dering)) | fichiers de la source et de son catalogue, orientation | 3 par exécution |

Un fichier remplacé ou réécrit change d'inode ou de date, un plan modifié
change d'empreinte : la mesure est alors recalculée. Le hachage d'une image
entière de trois canaux coûte environ 0,1 s. Seul le plan après est filtré à
chaque essai par le bruit historique et par le grain des halos. Les médianes
des anneaux de 1 px d'une vignette sont tirées d'un seul tri, avec les
conventions de `np.median` (effectif pair, NaN, anneau vide). Les résultats
sont identiques avec ou sans cache : rapports d'artefacts identiques octet
pour octet sur plusieurs candidats successifs d'une galaxie, en zone et sur
l'image entière. Sur deux recherches Richardson-Lucy complètes, les deux
premiers caches avaient réduit le temps d'environ 9 % ; celui des halos
divise par deux le contrôle des halos dès le deuxième candidat (SciPy), et
réduit l'étape Richardson-Lucy d'environ 4 % sur une galaxie.

<a id="execution-simultanee"></a>

### 3.1. Exécution simultanée

Les contrôles qui ne dépendent pas les uns des autres s'exécutent dans des
threads du même processus (`QualityProcessor.children`, `lib.parallel_tasks`) :
contexte, référence scellée, GPU et journaux restent partagés en lecture.

| Orchestrateur | Contrôles simultanés |
|---|---|
| `ArtifactQualityProcessor` | `LegacyNoiseProcessor`, `StellarRingProcessor`, `StellarHaloProcessor`, `ChromaticFringeProcessor`, `StellarGhostProcessor` et, en mode `reliable`, `ReferenceEvaluationProcessor` |
| `ReferenceEvaluationProcessor` | après `GeometryQualityProcessor`, exécuté seul en premier : `SkyNoiseProcessor`, `DiffuseSignalProcessor`, `StellarFluxProcessor`, `SaturationQualityProcessor` |
| `RestorationEvaluationProcessor` | `StellarAssessmentProcessor` (détection Siril, appariement, ajustements) en même temps que les contrôles sans paires d'étoiles : bruit historique, bruit sur tuiles, signal diffus et saturation |

Le chevauchement avec l'étape stellaire n'a lieu que si la référence du
contrôle final est celle déjà préparée ; sinon l'étape stellaire précède les
autres contrôles. Les contrôles déjà calculés pendant ce chevauchement ne sont
pas relancés : leur rapport et leur audit sont repris à leur place dans l'arbre.
Les résultats, les audits `children`, les départages et les rapports suivent
donc l'ordre de l'arbre ci-dessus, comme en série.

Chaque lot de contrôles simultanés utilise au plus `N − 1` threads, `N` étant
le nombre de processeurs logiques (`CpuConfig`, au moins un), sans jamais
dépasser les processeurs utilisables par le processus ni le nombre de
contrôles du lot. Des lots imbriqués (diagnostics de référence dans le lot des
artefacts, chevauchement stellaire) ajoutent leurs threads.

La variable d'environnement `SIRIL_PARALLEL_MODE` règle l'exécution :

| Valeur | Contrôles de qualité | Essais AutoGHS sur échantillon |
|---|---|---|
| absente | threads | processus `fork` si le système le permet, sinon threads |
| `fork` | threads | processus `fork` |
| `thread` | threads | threads |
| `serial` | un par un, arrêt au premier échec, sans chevauchement stellaire | un par un |

Une autre valeur est refusée par une erreur au premier calcul parallèle
d'AutoGHS. Les contrôles de qualité, qui partagent le GPU, Siril et des objets
en mémoire, ne sont jamais placés dans des processus séparés ; seuls les
ajustements stellaires, calculs purs sur de petites fenêtres, le sont
([pool de processus](#pool-de-processus)). Voir les
[essais AutoGHS en parallèle](ghs-quartiles.md#essais-en-parallele).

**Canaux de la référence.** `MaskPreparationProcessor` traite les canaux en
trois passes : étoiles et cartes locales, structures diffuses une fois toutes
les étoiles connues, puis cartes du ciel. Dans chaque passe, les canaux sont
indépendants et traités simultanément dans des threads ; les masques sont
combinés dans l'ordre des canaux, comme en série. Leur nombre,
`QualityReference.channel_workers()`, consigné dans le rapport de préparation
(`channel_workers`), est le plus grand que la mémoire permet, sans dépasser
le nombre de canaux :

- RAM : un canal en plus demande `CHANNEL_HOST_BYTES_PER_PIXEL` = 64 octets
  par pixel du plan (environ 50 mesurés sur une image de 9 Mpx, marge
  comprise), dans `CHANNEL_HOST_MEMORY_FRACTION` = 50 % de la RAM disponible ;
- GPU (CUDA ou MPS) : chaque canal demande l'estimation du moteur des masques
  (64 octets par pixel, voir [préparation](#preparation-reference)), dans 80 %
  de la mémoire libre relevée au contrôle du moteur ;
- un seul canal avec `SIRIL_PARALLEL_MODE=serial`, ou pour une image mono.

Les canaux étant indépendants, le résultat ne dépend pas de ce nombre.

<a id="pool-de-processus"></a>

**Pool de processus.** Les ajustements stellaires
([mesures aux positions initiales](reference-stars.md#ajustements-paralleles))
sont nombreux, courts et tenus par le GIL : des threads ne les accélèrent pas.
`lib.parallel_tasks.process_map` les répartit sur un pool **persistant** de
processus `spawn` :

- le pool est créé au premier appel et gardé jusqu'à la fin du programme ; il
  est recréé si le nombre de processus demandé change. Un processus disparu
  (`BrokenProcessPool`) fait échouer l'appel en cours et recréer le pool à
  l'appel suivant ;
- les processus `spawn` sont neufs, sans état hérité (GPU, verrous de
  threads), comme sur macOS. La fonction appelée doit être définie au niveau
  d'un module importable ; fonction et arguments sont sérialisés ;
- le script principal est masqué aux enfants pendant leur lancement : un
  enfant ne l'importe pas, et ne relance donc pas le traitement d'un script
  sans garde `if __name__ == '__main__'` ;
- chaque processus fixe à 1 `OMP_NUM_THREADS`, `OPENBLAS_NUM_THREADS`,
  `MKL_NUM_THREADS`, `VECLIB_MAXIMUM_THREADS` et `NUMEXPR_NUM_THREADS` avant
  de charger NumPy et SciPy. Sinon chaque processus lançait ses propres fils
  OpenBLAS et ils se disputaient les cœurs : sur 12 cœurs, la comparaison
  stellaire d'un candidat passait de 0,22 à 0,12 s avec huit processus. Le
  processus appelant garde ses propres fils ;
- le nombre de processus est borné par `CpuConfig.get_limit()`, les
  processeurs utilisables et, si l'appelant donne la mémoire d'un processus,
  par la RAM : `memory_workers` accorde `PROCESS_MEMORY_FRACTION` = 50 % de la
  RAM disponible (`lib.host_memory`), plus la mémoire des processus déjà
  lancés du pool, sinon le pool se réduirait à chaque appel. Une RAM inconnue
  ne permet aucun processus : exécution en série ;
- deux lots de tâches par processus ; résultats dans l'ordre d'entrée,
  identiques à l'exécution en série ; la première exception, dans l'ordre
  d'entrée, est propagée ;
- exécution en série, dans le processus appelant, sous le nombre minimal de
  tâches de l'appelant, avec un seul processus permis, ou avec
  `SIRIL_PARALLEL_MODE` à `serial` ou `thread`.

Le démarrage du pool coûte environ une seconde, une fois par programme.

Limite : deux contrôles qui utilisent le GPU (bruit sur tuiles, filtrages du
signal diffus, masques de la référence et filtres médians avec PyTorch)
peuvent tourner en même temps, ainsi que les canaux de la référence. Les
convolutions CUDA déterministes (flous gaussiens) sont toutefois envoyées au
GPU une à une entre fils
([verrou cuDNN](torch-compute.md#flous-et-filtres-medians-exacts)) ; les
autres opérations ne sont pas sérialisées. Ce
partage n'a pas été testé sur MPS : aucune voie MPS n'a été exécutée sur un
vrai Mac ; `SIRIL_PARALLEL_MODE=serial` permet de l'écarter. La variable
`VECLIB_MAXIMUM_THREADS` (Accelerate, macOS) n'a pas non plus été vérifiée sur
Mac.

<a id="preparation-reference"></a>

### 3.2. Préparation de la référence sur GPU

Les masques et cartes de la référence ([définitions](quality.md#masques-indépendants-des-moteurs))
sont calculés une fois par source. Leur moteur est choisi à la construction de
`QualityReference` : `--quality-mask-backend auto|cpu|cuda|mps` (défaut non
défini) surcharge `--compute-backend`. Le contrôle est celui du
[moteur PyTorch commun](torch-compute.md), avec une estimation de
`MASK_BYTES_PER_PIXEL` = 64 octets par pixel du plan ; en `auto`, le CPU
(SciPy, NumPy) est choisi avec avertissement si CUDA et MPS sont absents ou si
la mémoire manque. Le moteur effectif est consigné dans
`segmentation.compute_backend` de l'audit de la référence.

| Calcul | CUDA | MPS | CPU |
|---|---|---|---|
| Flous gaussiens (σ 1 et 3 des étoiles, échelles diffuses, flou large) | `plane_gaussian` exact : identique au bit près à SciPy | `plane_gaussian` en float32, écart accepté | SciPy |
| Niveau et dispersion des tuiles (cartes locales) | toutes les tuiles en un appel, identique au bit près à la boucle NumPy | même calcul en float32, identique au bit près à la boucle NumPy (contrairement aux flous) | boucle NumPy |
| Maximum local, dilatations, interpolation des cartes | SciPy | SciPy | SciPy |

Le contrat numérique de `plane_gaussian` est dans
[Calculs PyTorch](torch-compute.md#flous-et-filtres-medians-exacts). Sur
quatre images réelles, la voie CUDA a donné des masques et des cartes
identiques au bit près à SciPy. La voie float32, mesurée sur CUDA en la
forçant, fait basculer 1 à 110 pixels de masque sur 9 millions et laisse les
cartes de fond et de bruit à 4,5e-6 près en absolu. Cet écart est accepté
pour MPS ; son effet sur les scores n'est pas mesuré, et cette voie n'a
jamais été exécutée sur un vrai Mac.

Les statistiques des tuiles (`QualityReference._tile_statistics_torch`) rangent
les tuiles du découpage de `np.array_split` dans un tableau tuiles × pixels,
complété de cases invalides, puis prennent les médianes par tri. Elles
reproduisent les conventions de NumPy 2, version minimale exigée par
`requirements.txt` (NumPy 1 laisserait un petit écart) : moyenne des deux valeurs centrales
d'un effectif pair dans le type du plan, `MAD_SCALE` appliqué en float32,
seuil de 3 σ arrondi au type du plan ; la fin du calcul en double se fait
avec NumPy, MPS n'ayant pas de float64. Le résultat est identique au bit près
à la boucle NumPy, en test et sur deux images réelles (voie MPS simulée sur
tenseurs CPU). Un plan non fini, ou float64 sur MPS, passe par la boucle
NumPy. La valeur globale de repli n'est calculée que si une tuile a moins de
32 échantillons.

**Supports partagés.** La convolution normalisée de la segmentation diffuse
divise par le flou des pixels admissibles (hors étoiles et pixels invalides).
Ce support ne dépend que des masques communs aux canaux :
`QualityReference.diffuse_supports` le calcule une fois par échelle, réparti
sur les threads des canaux, puis le passe à chaque canal. Avec trois canaux et
cinq échelles, cela fait dix flous de moins ; un plan float32 par échelle est
gardé pendant la passe diffuse. Les références obtenues sont identiques au
calcul par canal, en zone et sur l'image entière, en série comme en threads.

Le même moteur sert aux filtres médians du bruit historique
(`LegacyNoiseProcessor`, 3 × 3) et du grain des halos
(`StellarHaloProcessor`, fenêtres de même taille filtrées ensemble) :
`median_filter` y est identique au bit près à SciPy.

Mesures sur une carte CUDA : la préparation complète d'une référence est
passée de 41 à 14 s sur l'image entière d'une galaxie, et de 36 à 10 s sur une
autre cible réelle, masques identiques au bit près. Il reste surtout les
convolutions en float64, lentes sur cette carte (environ 4,5 s), et
l'interpolation SciPy des cartes (environ 1,8 s).

## 4. Vérifications

`tests/test_quality_processors.py` vérifie les feuilles autonomes, le gain connu
de bruit, l'ordre récursif, le partage des plans, les diagnostics inconnus,
les rapports et les échecs. Il vérifie aussi que l'exécution simultanée donne
les mêmes résultats qu'en série, garde l'audit série et l'exception d'origine
en cas d'échec, et ne relance pas les contrôles calculés pendant l'étape
stellaire ; `tests/test_parallel_tasks.py` vérifie l'ordre des résultats, les
modes, la limite de processeurs, l'isolement des processus `fork`, le pool
`spawn` persistant, sa borne par la RAM, un fil de calcul par processus et la
protection d'un script principal sans garde. `tests/test_restoration_quality.py`
vérifie l'exactitude des statistiques de tuiles sur tenseurs, les canaux
simultanés identiques à la série, les supports partagés et le nombre de
canaux selon la mémoire ; `tests/test_torch_backend.py` compare
`plane_gaussian` et `median_filter` à SciPy, voies CUDA et MPS simulées sur
tenseurs CPU (ce n'est pas une exécution sur le matériel). Il vérifie aussi
qu'un seul fil à la fois tient le contexte cuDNN déterministe, rendu même après
une exception (`test_deterministic_cudnn_context_is_exclusive_between_threads`). `test_halo_before_measures_cache_keeps_results` et
`test_ring_medians_match_numpy_masks` vérifient que caches et médianes
groupées ne changent pas les résultats. Une horloge déterministe vérifie une durée distincte
par feuille et une durée englobante par parent, sans attente artificielle.
Les tests stellaires vérifient les mesures réelles sur étoiles synthétiques ;
Siril est simulé dans les tests d'orchestration. Les contrôles existants de
qualité, choix de chaînes et conservation des sources restent applicables.

Le [processeur de bruit sur tuiles](noise-tiles.md) limite par défaut son
échantillon à 256 tuiles réparties sur le champ. Ses opérations par lots
s'exécutent sur NumPy ou PyTorch, sans lancer simultanément d'autres moteurs de
restauration. Les masques et la liste complète des tuiles préparées restent
partagés et inchangés.

La sélection des régions de `DiffuseSignalProcessor` est décrite dans
[Échantillonnage des régions diffuses](diffuse-regions.md). Les filtrages
multiscales utilisent PyTorch sur CUDA ou MPS en mode auto, avec référence
SciPy CPU ; les mesures de flux et le bootstrap restent sur CPU.
