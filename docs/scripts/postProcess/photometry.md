# Astrométrie, SPCC et orientation

[postProcess](README.md) › Astrométrie et couleurs

Étape du processus : [03 — photométrie](../../process/03_photometrie.md).

`PhotometricColorCalibrator` dans `lib/postprocess.py` reçoit un FITS RGB
linéaire et produit un FITS étalonné ainsi qu’un rapport JSON. Siril 1.4 ou
plus récent et ses données SPCC sont nécessaires. Le traitement ne vérifie
pas automatiquement que l’image est linéaire : fournir une image non étirée.

## Méthode et catalogues

Le traitement charge l’image, exécute `platesolve -force -catalog=gaia`, puis
`spcc -catalog=gaia`, et sauvegarde dans un dossier de travail neuf. Gaia est
explicitement demandé, indépendamment du catalogue choisi dans l’interface.
Si un extrait Gaia conforme est présent dans le cache commun, le programme
remplace la commande astrométrique par `platesolve -force -catalog=localgaia`
et fournit le chemin dans des préférences Siril isolées. Le SHA-256 du catalogue
est vérifié ; un cache absent ou invalide laisse le catalogue distant. Les
autres catalogues demandés explicitement ne sont pas remplacés. Le rapport
contient `local_gaia_catalogue` et les commandes réellement exécutées.
L’astrométrie et l’étalonnage des couleurs sont
systématiquement refaits lorsque l’étape est active, même avec un WCS ou une
calibration antérieure. `--photometry-force` reste accepté pour compatibilité ;
une ancienne valeur de configuration `photometry_force=false` ne change pas
ce comportement. `--no-photometry-force` n’est plus accepté.

SPCC confronte les flux stellaires mesurés dans l’image aux flux prédits à
partir des spectres Gaia DR3 et des réponses spectrales de l’instrument. Siril
ajuste les rapports rouge/vert et bleu/vert, calcule les coefficients de balance
des blancs et neutralise le fond. La référence de blanc est également un
paramètre du calcul. Le module délègue ce calcul à Siril ; il ne fait aucun
étirement de l’histogramme.

`--photometry-catalog localgaia` choisit le catalogue spectral Gaia local de
Siril ; un catalogue astrométrique local seul ne suffit pas pour SPCC. Le
catalogue distant et la première installation des données SPCC nécessitent le réseau.

L'[installateur de ressources](../install_dependances/resources.md#31-catalogue-spectral-spcc-complet)
prépare par défaut le catalogue spectral régional, sauf `--disable-gaia` ou
`--disable-gaia-spcc`. Le programme sélectionne automatiquement
`spcc -catalog=localgaia` et fournit son dossier dans des préférences
temporaires, sans modifier Siril, seulement si deux conditions sont réunies :

- les fichiers de la sélection installée (`north`, `south`, `remaining` ou
  `all`) sont vérifiés ;
- chaque région HEALpix (NSIDE=2, NESTED) que SPCC interrogera pour ce champ
  appartient à cette sélection, ou son fichier est présent dans le même
  dossier et vérifié (taille et SHA-256).

Le champ est un cône centré sur l'image, de rayon égal à deux fois la
demi-diagonale lue dans le WCS de l'image d'entrée, plus 0,5°. Sans WCS
exploitable dans l'en-tête d'entrée, le ciel entier (`all`) est exigé. Si une
région manque, le journal indique la sélection et les régions absentes, et la
commande garde le catalogue demandé, `spcc -catalog=gaia` par défaut : le
catalogue Gaia en ligne est utilisé, ce qui demande le réseau. Un cache d'index HTTP seul ne suffit pas. Le rapport
indique `local_spcc_catalogue`, les régions du champ `spcc_field_regions` et la
commande réellement utilisée. La vérification locale n'effectue aucune demande
de mise à jour réseau.

L'installation retient le nord céleste (`north`) par défaut, avec les huit
régions qui traversent l'équateur. Une cible plus australe ne trouve alors pas
sa région localement et passe par Gaia en ligne :
M30 (déclinaison −23°) demande ainsi la région 47, absente de `north`. Pour
traiter ces champs hors ligne, étendre la couverture avec
`--gaia-spcc-coverage remaining`, `south` ou `all`. Les régions du nord déjà
vérifiées restent utilisables après une extension, même si seule la dernière
sélection installée est enregistrée. Voir [la couverture
spectrale](../install_dependances/resources.md#31-catalogue-spectral-spcc-complet).
L'[installateur commun](../install_dependances/README.md) propose
`--assets-only --no-models --with-gaia` pour acquérir les deux catalogues,
avec réutilisation des fichiers Siril conformes et des téléchargements partiels.
Les catalogues sont utilisés automatiquement sans modification des préférences utilisateur.
`--photometry-method pcc --photometry-catalog nomad` choisit explicitement PCC
sur NOMAD ; les paramètres spectraux SPCC sont alors refusés.

## Profils instrumentaux

Les noms de profils doivent correspondre exactement aux entrées de la base
SPCC Siril. Un nom contenant des espaces est protégé comme un seul argument
dans le script généré. Les caractères pouvant casser le script sont refusés.

- Caméra couleur : `--photometry-osc-sensor` et `--photometry-osc-filter` ;
  `--photometry-osc-lpf` permet de préciser le passe-bas d’un boîtier photo.
- RGB composé avec une caméra mono : `--photometry-mono-sensor`,
  `--photometry-red-filter`, `--photometry-green-filter`, `--photometry-blue-filter`.
- Référence de blanc : `--photometry-white-reference`.

Les deux types de capteurs sont exclusifs. Les combinaisons explicitement
incompatibles entre type de capteur et filtres sont refusées. Les paramètres
non précisés restent ceux mémorisés par Siril, sauf le filtre OSC. Pour celui-ci,
la priorité est : option CLI > configuration du projet > champ FITS `FILTER` >
`No filter` si le champ est absent ou vide. Le nom inscrit dans `FILTER` doit
correspondre exactement au profil SPCC ; aucun alias n’est deviné. Un nom
inconnu entraîne un échec Siril, sans remplacement silencieux par un autre filtre.
Les caractères pouvant casser le script et les valeurs non textuelles sont
refusés avant Siril lorsque le champ est utilisé. Le capteur n’est pas déduit du
FITS. Pour un RGB composé avec des profils mono déclarés, `FILTER` ne permet
pas de déduire les trois filtres : préciser les options rouge, vert et bleu.
Le module ne vérifie pas les préférences Siril non remplacées.
Préciser les profils rend l’exécution reproductible d’une installation à l’autre.
Ces options peuvent être mémorisées dans la configuration du projet avec `-S`.

Pour une Ares-C Pro (Sony IMX533), sans filtre supplémentaire, sur une image
RGB linéaire de galaxie possédant déjà un WCS, les options sont :

```text
--photometry-osc-sensor "Sony IMX533"
--photometry-osc-filter "No filter"
--photometry-white-reference "Average Spiral Galaxy"
```

Ces profils ne garantissent pas la qualité de l'étalonnage d'un champ
particulier ni d'une image déjà étirée. La saturation, un mauvais profil ou un nombre
insuffisant d’étoiles exploitables peuvent dégrader ou empêcher l’étalonnage.

<a id="composite-rgb-des-filtres-etroits"></a>

## Composite R/GB des filtres étroits

Une image dont le mot-clé `FILTER` vaut `HOO` est un composite produit par
l’[extraction R/GB](../lightProcess/filter/stacking/RGB_EXTRACTION.md) d’un
filtre multibande étroit (R = composante rouge, G = B = composante
bleu-verte). SPCC et PCC supposent des bandes larges et imposeraient une
balance sans fondement : ils ne sont pas appliqués, et Siril n’est pas lancé.
Les options de méthode et de profils restent validées comme d’habitude.

À la place, le fond est neutralisé par décalage : le fond de chaque plan est
la médiane après rejet itératif à 3 écarts-types (cinq passes au plus), puis
chaque plan est abaissé au fond le plus bas. Aucun gain n’est appliqué : le
rapport d’intensité des composantes reste celui des photosites, non étalonné.
L’en-tête est conservé, WCS du stack compris ; il n’y a ni nouvelle
astrométrie ni retournement.

Le rapport contient `method: neutral_background`,
`skipped_calibration: spcc/pcc`, `reason`, `components` (valeurs de `COMP_R`,
`COMP_G`, `COMP_B`), `backgrounds`, `offsets` et `gain_balanced: false`. Le
journal indique les fonds et les décalages.

Sur un champ entièrement nébuleux, la médiane surestime le fond du plan le
plus nébuleux : le décalage peut alors retirer du signal faible.

## Orientation et audit

Le post-traitement refait l’astrométrie et autorise Siril à retourner l’image
à chaque exécution de l’étape, comme une nouvelle résolution dans l’interface. Le retournement
est décidé par Siril selon la solution, et n’est pas appliqué systématiquement.
Avec `--photometry-noflip`, Siril ne retourne pas l’image lors de la résolution.
Cette option conserve le sens des pixels ; elle n’effectue pas de rotation vers le nord. SPCC agit sur les couleurs.

Le journal principal indique la méthode, les catalogues, les commandes et les
profils explicitement choisis. Le journal Siril conservé dans le dossier de
travail décrit les profils effectivement utilisés, les étoiles retenues,
les coefficients et la réussite ou l’échec du calcul.

Le JSON contient notamment `method`, `solve_catalog`, `color_catalog`,
`platesolve_command`, `calibration_command`, `spcc_command` ou `pcc_command`,
`spectral_profiles` (paramètres transmis), `filter_source` (`options`,
`FITS FILTER`, `default` ou nul hors filtre OSC), `unspecified_profiles_source`,
`input_has_wcs`, `force_solve`, `flip_allowed`, `input_row_order` et
`output_row_order`. `ROWORDER` décrit l’ordre de stockage des lignes, pas à lui
seul l’orientation céleste ; il faut consulter le WCS pour cette dernière.
Le FITS n’est publié qu’après réussite de Siril, vérification des dimensions RGB
et présence d’un WCS céleste. Les fichiers sources sont conservés.

## Références

- [SPCC dans Siril](https://siril.readthedocs.io/en/stable/processing/color-calibration/spcc.html).
- [Commandes Siril](https://siril.readthedocs.io/en/stable/Commands.html).
- [Ares-C Pro et capteur IMX533](https://www.player-one-astronomy.com/product/ares-c-pro-usb3-0-color-camera-imx533/).

Les produits de photométrie sont conservés dans `<rapport>_work/`, par exemple
`02_photometry_work/`. Ce dossier visible est réinitialisé à chaque lancement,
sans suffixe aléatoire ni répertoire temporaire. Une entrée située dans le dossier
réinitialisé est refusée ; les fichiers sources extérieurs sont préservés.

La découverte et l'acquisition des catalogues sont centralisées dans le
[gestionnaire commun de ressources](../install_dependances/resources.md#resource-manager).
La photométrie emploie son mode de recherche locale sans téléchargement implicite.

Dans l’arborescence numérotée de lightProcess, les scripts et journaux
photométriques sont directement sous `03_photometrie/02_photometrie/`,
sans sous-dossier `001`. Le rapport reste `03_photometrie/photometry.json`.
