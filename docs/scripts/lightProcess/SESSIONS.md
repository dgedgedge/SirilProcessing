# Structure d’entrée : objet, panneaux et sessions

[Documentation](../../README.md) › [lightProcess](README.md)

Étape du processus : [01 — calibration](../../process/01_calibration.md).

## 1. Vocabulaire

- **Objet** : l’unique répertoire fourni à la commande. Son nom désigne par
  défaut le répertoire de sortie.
- **Panneau** : avec `--mosaic`, chaque sous-répertoire de l’objet. Les
  sessions d’un panneau sont empilées ensemble ; les stacks des panneaux sont
  ensuite assemblés.
- **Session** : un répertoire d’acquisition contenant `light/` (ou `Light/`,
  `lights/`, `Lights/`), par exemple une nuit. Chaque session est calibrée
  séparément ; toutes les sessions de l’objet (ou d’un panneau) sont empilées
  ensemble.
- **Groupe de calibration** : lights d’une session de mêmes caractéristiques
  ([groupes](treatments/CALIBRATION.md#métadonnées-et-groupes)).

Le journal et certaines pages de traitement nomment encore « sous-session »
une session, et « session » l’objet ou le panneau dont les sessions sont
empilées ensemble.

## 2. Structures admises

`lightProcess` reçoit **un seul répertoire**. Trois structures sont admises :

| Structure | Commande | Forme |
|---|---|---|
| Session unique | sans `--mosaic` | `<objet>/light/` |
| Plusieurs sessions | sans `--mosaic` | `<objet>/<session>/light/` |
| Mosaïque | `--mosaic` | `<objet>/<panneau>/<session>/light/`, ou `<objet>/<panneau>/light/` pour un panneau à session unique |

```text
M33/                     ← objet (sans --mosaic)
  dark/                  ← darks communs à toutes les sessions
  flat/                  ← flats communs, si une session n'en a pas de compatibles
  nuit_1/                ← session
    light/
    flat/
  nuit_2/                ← session
    light/
    dark/                ← darks propres à cette session

M31/                     ← objet (avec --mosaic)
  dark/
  nord/                  ← panneau à plusieurs sessions
    bias/
    nuit_1/light/
    nuit_2/light/
  sud/                   ← panneau à session unique
    light/
    flat/
```

Règles de validation :

- Dossiers reconnus : `light`, `Light`, `lights` ou `Lights` ; `dark`, `Dark`,
  `darks` ou `Darks` ; `flat`, `Flat`, `flats` ou `Flats` ; `bias` ou `Bias`.
  Les dossiers de calibration sont admis à **chaque niveau** (objet, panneau,
  session). Un seul dossier de chaque type par niveau, lights compris :
  `dark/` et `Darks/`, ou `light/` et `Lights/`, côte à côte sont refusés. Sur
  un système de fichiers insensible à la casse, deux variantes d’un même
  dossier ne sont pas ambiguës.
- Aux niveaux objet et panneau, les fichiers et les entrées cachées (nom
  commençant par un point) sont ignorés. Tout autre sous-répertoire doit être
  une session (contenir `light/` ou l’un de ses alias), ou un panneau en
  mosaïque.
- Un répertoire qui contient lui-même `light/` est une **session unique** : il
  ne peut contenir, en plus, que ses dossiers `dark`, `flat` et `bias`, qui
  sont alors ceux de la session. L’intérieur d’une session n’est pas contrôlé
  davantage.
- En mosaïque, l’objet ne peut pas contenir `light/` et doit avoir au moins
  **deux panneaux**. Les noms `master_dark`, `dark_process`, `master_flat`,
  `flat_process`, `master_bias` et `bias_process` sont réservés aux sorties et
  refusés comme noms de panneaux.
- Sessions et panneaux sont traités dans l’ordre de leur nom, sans tenir compte
  de la casse.

La validation ne lit que les noms de répertoires et ne modifie rien. Tous les
écarts sont signalés ensemble, avant tout calcul, et la commande se termine
avec le code 1 :

```text
Structure d'entrée non conforme dans /donnees/M33 :
  - /donnees/M33 : dark/ et Darks/ coexistent ; n'en garder qu'un
  - /donnees/M33/notes : n'est pas une session (light/ absent)
Structure attendue : <racine>/<session>/light (ou Light, lights, Lights) ; dark/ (Dark, darks, Darks) et flat/ (Flat, flats, Flats) et bias/ (Bias) admis à chaque niveau.
```

Les lights sont les fichiers `.fit`, `.fits`, `.FIT` et `.FITS` placés
directement dans `light/`. Les flats sont lus de même, directement dans leur
dossier. Un dossier de darks ou de bias est parcouru récursivement.

<a id="calibration-par-niveau"></a>

## 3. Calibration par niveau

| Dossier | Contenu | Usage |
|---|---|---|
| `dark/` | darks bruts, **darkflats compris** | compilés en master darks du niveau, pour les lights et les flats |
| `flat/` | flats bruts | master flat rangé au niveau, créé au premier besoin |
| `bias/` | bias (offsets) bruts | compilés en master bias du niveau, pour les seuls flats sans darkflat compatible |

Un darkflat est un dark : il se range dans `dark/`. Un fichier de type dark ou
bias placé dans `flat/` est écarté avec un avertissement ; pour un darkflat,
le message conseille de le déplacer dans un dossier `dark/`.

Ordre de recherche, du niveau le plus proche au plus lointain :

| Besoin | Ordre |
|---|---|
| Master dark des lights | session > panneau > objet > bibliothèque `--dark-lib` |
| Flats | session > panneau > objet ; sinon, pas de correction par flat |
| Master dark des flats (darkflat) | à partir du niveau qui fournit les flats, vers l’objet, puis la bibliothèque |
| Master bias des flats | à partir du niveau qui fournit les flats, vers l’objet ; il n’existe pas de bibliothèque de bias |

Le premier niveau qui possède un candidat compatible l’emporte. Les critères
de compatibilité et le choix à l’intérieur d’un niveau sont décrits dans
[la calibration](treatments/CALIBRATION.md#recherche-du-master-dark). Le niveau
panneau n’existe qu’en mosaïque ; pour une session unique, les dossiers de
calibration de son répertoire sont ceux de la session.

Les masters sont écrits dans l’arborescence de sortie, jamais dans les données
d’entrée. Leurs journaux de création sont dans l’arborescence de travail, au
même chemin relatif :

| Niveau | Masters (sous `<sortie>/<nom>/`) | Journaux (sous `<travail>/<nom>/`) |
|---|---|---|
| Objet | `01_calibration/master_dark/`, `master_bias/`, `master_flat/` | `01_calibration/dark_process/`, `bias_process/`, `flat_process/` |
| Panneau | `01_calibration/<panneau>/master_dark/`… | `01_calibration/<panneau>/dark_process/`… |
| Session | `01_calibration/[<panneau>/]01_session/<session>/master_dark/`… | `01_calibration/[<panneau>/]01_session/<session>/dark_process/`… |

Chaque dossier `dark_process/` (`bias_process/`, `flat_process/`) reçoit le
journal cumulé `master_dark.log` (`master_bias.log`, `master_flat.log`), au
niveau `--log-level`, ainsi que le journal et le plan d’appels Siril de chaque
empilement (`dark_<groupe>.log`, `dark_<groupe>.commands.json`…), conservés
même en cas d’échec.

Construction :

- Les master bias puis les master darks de l’objet, puis de chaque panneau,
  sont compilés avant la calibration des sessions ; ceux d’une session au début
  de son traitement. Les bias passent avant les darks : le
  [contrôle de médiane des darks](../darkLibUpdate/ROBUST_STATISTICS_UPDATE.md#2-tests-appliqués)
  est mesuré au-dessus du master bias compatible.
- Les darks sont groupés comme dans la [bibliothèque](../darkLibUpdate/GUIDE.md#cle-de-groupe).
  Un groupe de plusieurs darks est empilé avec les contrôles et les critères de
  réutilisation de darkLibUpdate ; un groupe d’un seul fichier est copié comme
  master, recopié seulement si sa taille ou sa date change. Les bias sont
  groupés sans température, sans contrôle statistique.
- Les masters d’un groupe disparu des données brutes sont supprimés : ces
  dossiers ne contiennent que des sorties. `--force` recalcule les masters.
- Les master flats sont créés au premier besoin et réutilisés, par exemple par
  une autre session qui partage les flats du panneau, tant que leur empreinte
  (chemin, taille et date de chaque flat et du master dark ou bias des flats,
  fichier `.json` voisin) est inchangée. Avec `--force`, chaque master flat est
  reconstruit une fois par exécution, puis réutilisé par les autres sessions.
- Avec `--no-dark`, aucun master dark ni master bias n’est compilé. En
  simulation, les masters prévus sont seulement annoncés.

Un échec Siril pendant la compilation des masters de l’objet ou d’un panneau
arrête la commande (code 1). Pour les masters d’une session, seule cette
session échoue : elle n’utilise pas à la place un dark d’un autre niveau.

<a id="filtre-multibande"></a>

## 4. Filtre multibande

Un fichier `filter.txt`, à une seule valeur, peut déclarer le filtre
multibande utilisé, au niveau d’une session, d’un panneau ou de l’objet ; la
déclaration la plus proche de la session l’emporte. `--filter` le déclare pour
toute la commande, sans pouvoir contredire un `filter.txt`. Ce fichier est
ignoré par la validation de la structure. Les sessions de filtres différents
(ou sans filtre) ne sont jamais empilées ensemble : chaque groupe de même
filtre produit sa propre sortie, `<nom>_<filtre>` ou `<nom>_sans-filtre`, et,
en mosaïque, doit couvrir au moins deux panneaux. Voir
[les filtres multibandes](MULTIBAND_FILTERS.md).

<a id="4-nommage-des-sorties"></a>

## 5. Nommage des sorties

La racine des résultats est `<output>/<nom>/`, où `<nom>` est la valeur de
[`--output-name`](OPTIONS.md#nom-de-sortie), par défaut le nom du répertoire
fourni. Avec `--mosaic`, ce nom est aussi celui de la mosaïque.

Chaque panneau est calibré et empilé sous `01_calibration/<panneau>/`, du nom de
son répertoire ; hors mosaïque, directement sous `01_calibration/`. Chaque
session est calibrée sous `01_session/<session>/` ; une session unique porte le
nom de son répertoire. Les anciens dossiers de panneaux `part_01`, `part_02`…
ne sont plus utilisés ; `--purge-target` les supprime avec le reste des
arborescences de sortie et de travail de l’objet. Voir
[le plan des sorties](output-layout.md).

Avec des sessions de [filtres différents](MULTIBAND_FILTERS.md#filtres-differents),
`<nom>` reçoit le suffixe du filtre de chaque groupe ; avec un seul filtre, ou
aucun, il est inchangé.

<a id="5-exemples"></a>

## 6. Exemples

```bash
# Objet à une ou plusieurs sessions
./bin/lightProcess.sh /donnees/M33

# Mosaïque : un stack par panneau, puis assemblage
./bin/lightProcess.sh /donnees/M31 --mosaic

# Même mosaïque, résultats sous /resultats/M31_complet/
./bin/lightProcess.sh /donnees/M31 --mosaic --output /resultats --output-name M31_complet

# Toutes les sessions prises avec un Optolong L-eXtreme
./bin/lightProcess.sh /donnees/NGC6960 --filter l-extreme

# Filtres pris en charge
./bin/lightProcess.sh --list-filters
```

`--dry-run` valide la structure et annonce les masters prévus sans rien
calculer. Voir aussi [le parcours](treatments/README.md),
[les sorties et la reprise](treatments/OUTPUTS.md) et [les mosaïques](MOSAIC.md).
