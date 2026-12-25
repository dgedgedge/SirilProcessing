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
| `MaskPreparationProcessor` | seuil des sources, échelles, croissance des masques |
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
mesurer son propre coût. Cela implique des appels Siril distincts, dont les
temps de démarrage et de lecture sont inclus. La séparation ne garantit donc
pas une accélération. Aucun cache entre lancements n'est introduit.

Dans un même processus, une recherche de netteté évalue des dizaines de
candidats contre la même image avant. Deux mesures de cette image, qui ne
dépendent pas du candidat, sont calculées une fois puis réutilisées
(`BoundedCache`, huit entrées par mesure, la plus anciennement lue sortant
d'abord). Chaque cache est porté par la classe de son processeur : c'est un
état partagé par tous les threads du processus (pas avec les processus fils),
borné et sans effet sur les résultats. Deux threads qui demandent en même temps une mesure absente peuvent
la calculer chacun, avec le même résultat :

| Mesure de l'image avant | Clé |
|---|---|
| Ajustements aux positions initiales (`ReferenceStarMeasurementProcessor`) | fichier (chemin résolu, inode, taille, dates de modification et de changement d'état), canal, rayon, catalogue |
| Autocorrélation du champ d'étoiles (`StellarGhostProcessor`) | contenu du plan (forme, type, empreinte BLAKE2 des octets), FWHM |

Un fichier remplacé ou réécrit change d'inode ou de date, un plan modifié
change d'empreinte : la mesure est alors recalculée. Les résultats sont identiques
avec ou sans cache ; sur deux recherches Richardson-Lucy complètes, le temps
a baissé d'environ 9 %.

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
en mémoire, ne sont jamais placés dans des processus séparés. Voir les
[essais AutoGHS en parallèle](ghs-quartiles.md#essais-en-parallele).

Limite : deux contrôles qui utilisent le GPU (bruit sur tuiles et filtrages du
signal diffus avec PyTorch) peuvent tourner en même temps. Ce partage n'a pas
été testé sur MPS (Mac) ; `SIRIL_PARALLEL_MODE=serial` permet de l'écarter.

## 4. Vérifications

`tests/test_quality_processors.py` vérifie les feuilles autonomes, le gain connu
de bruit, l'ordre récursif, le partage des plans, les diagnostics inconnus,
les rapports et les échecs. Il vérifie aussi que l'exécution simultanée donne
les mêmes résultats qu'en série, garde l'audit série et l'exception d'origine
en cas d'échec, et ne relance pas les contrôles calculés pendant l'étape
stellaire ; `tests/test_parallel_tasks.py` vérifie l'ordre des résultats, les
modes, la limite de processeurs et l'isolement des processus `fork`. Une horloge déterministe vérifie une durée distincte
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
