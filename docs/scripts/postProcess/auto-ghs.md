# Rendu final AutoGHS

[postProcess](README.md) › AutoGHS

Étape du processus : [06 — rendu AutoGHS](../../process/06_autoghs.md).

Une sortie StarNet brute légèrement supérieure à 1 est conservée avec son
résidu signé jusqu'à la [compensation des couches](star-rendering.md).
L'entrée et les couches corrigées doivent rester dans `[0,1]` ; aucun écrêtage
indépendant ni normalisation globale de secours n'est appliqué.

La phase AutoGHS, activée par défaut, termine le pipeline existant, après la
restauration, sur son résultat **RGB linéaire avec étoiles**. Elle effectue une
séparation StarNet, un étirement dédié aux étoiles, puis une optimisation RANGE du
fond sans étoiles et une recomposition. Les étapes amont gardent leur ordre.
Chaque fond passe aussi par une recherche finale D/B/SP/HP avec protection des
hautes lumières, après l’optimisation et la chroma éventuelle, avant la fusion.
Le mode par défaut `--ghs-histogram-model piecewise` poursuit cette recherche
sur une [enveloppe lissée et des morceaux conservant la forme](ghs-histogram-shape.md),
depuis la sortie du pic. Le niveau à 0,8 vise la graduation 10¹ de l'histogramme.
Chaque candidat est [recalé au BP après sa courbe](ghs-blackpoint.md), puis
mesuré et contrôlé avant sélection.
Le mode historique `line` recherche une
[portion continue rectiligne](ghs-quartiles.md) jusqu'à 0,875, sans privilégier
une pente nulle. Dans ce mode, deux recherches sont comparées : longueur de droite et niveau
à 0,8. La recherche de niveau diversifie ses courbes et poursuit les validations
après les premiers rejets, dans un budget de 12 candidats par passe par défaut.
Une reprise par classes de luminosité pondérées est essayée si les objectifs
restent incomplets, pour représenter aussi les populations rares.
La sélection finale revérifie les objectifs sur tous les pixels et conserve
la luminosité diffuse déjà obtenue. Une extrapolation hors du segment mesuré
ne suffit pas à valider le point à 0,8. Les bornes du segment de contrôle et
celles de la portion globale sont distinguées dans le rapport.
Les deux mesures commencent à la sortie du pic principal ; une droite isolée
plus loin dans la queue ne valide pas la rectitude.
Un sondage ciblé des régions brillantes complète la grille régulière pour
éviter qu’un petit cœur soit absent des contrôles préalables.
Dans cette phase, une queue très peu peuplée au-dessus de 0,8 autorise une
conservation du contraste brillant allant de 50 % à la protection normale
de 90 % ; le cœur, les couleurs, le bruit et l’écrêtage restent protégés.
Les transformations de rectitude sont calculées par blocs pour borner les
temporaires float64. Seuls les paramètres du meilleur essai sont conservés
entre les validations ; son image est recalculée après sélection.
En mode `auto`, la géométrie du FITS final permet de choisir le CPU avant
calcul si le budget de mémoire GPU est insuffisant. Un manque de mémoire GPU
(CUDA ou MPS) en cours de GHS déclenche aussi une reprise CPU unique depuis l'entrée linéaire, avec
les étoiles déjà rendues, sans relancer StarNet. Voir la
[politique CPU/GPU](compute-backend.md).
Le niveau relatif de la queue est également
recherché, par défaut à 0,25 de la hauteur logarithmique rouge vers 0,875.

La [couleur finale adaptative](final-color.md), activée par défaut, renforce ensuite
le fond sans étoiles. Sauf `--disable-final-color`, elle remplace la
chroma préalable et publie un rendu recomposé distinct. `--color-only` reprend
directement les couches rendues sans recalculer StarNet ou GHS.
La phase est activée par défaut ; `--disable-autoghs` la désactive même si
elle a été mémorisée dans la configuration.

La [garde des modes sombres](ghs-histogram-shape.md#121-garde-obligatoire-des-modes-sombres)
refuse une seconde bosse créée ou excessivement aggravée dans le premier
quart de l’histogramme, même après un creux profond. Ce rejet précède le
classement par score et ne peut pas être compensé par les objectifs lumineux.

## Prérequis et entrée

- Dépendances habituelles de postProcess : NumPy, Astropy, SciPy et Matplotlib.
- **Siril 1.4.x et StarNet++ V2** pour l'adaptateur historique `starnet -stretch`.
  Validation locale : Siril Flatpak 1.4.4, StarNet++ 2.0.2. Le script installé
  `StarNet.py` cible StarNet 2.5 et n'est pas utilisé avec le binaire V2.
- FITS RGB à trois plans `(3, hauteur, largeur)`, linéaire, dématricé, étoilé.
  Les entiers sont normalisés selon le mécanisme existant `normalized_planes` ;
  les flottants finis, dans `[0,1]` ou non, passent par la normalisation
  affine commune aux canaux décrite ci-dessous.
  NaN, Inf, monochrome, CFA et entrée déclarée starless sont refusés.
- Les images marquées `SPNLIN=True`, ou `SPROLE=STARLESS/STARS`, sont refusées. L'absence de cette carte
  **ne prouve pas la linéarité** : celle-ci relève du contrat du pipeline ou de
  l'utilisateur pour un fichier externe. Aucun diagnostic d'histogramme ne
  permet de certifier qu'une image a conservé sa réponse linéaire.

Avant StarNet, l'étape `00_normalisation` normalise toujours l'image complète,
étoiles comprises :

```text
offset = minimum RGB
scale = maximum RGB - minimum RGB
render_input = (input - offset) / scale
```

Le décalage et le gain `1 / scale` sont les mêmes pour les trois canaux, sans
écrêtage ni normalisation indépendante des couleurs. Après l'étape, un canal
d'un pixel vaut exactement 0, un canal d'un pixel vaut exactement 1, et aucune
valeur ne sort de `[0,1]`. Cette normalisation fixe l'échelle de départ des
étapes suivantes, quelle que soit la plage laissée par la restauration.

Le gain conserve les rapports de couleur ; le décalage commun modifie le zéro du
fond et, un peu, les rapports de couleur des faibles signaux. Un gain propre à
chaque canal n'est pas appliqué : il changerait la balance des couleurs issue
de la calibration photométrique. La transformation reste inversible aux arrondis
float32 près. La copie normalisée `00_normalisation/render_input_linear.fits`
est destinée au rendu, pas aux mesures scientifiques ; le FITS de restauration
est préservé. Une image constante, ou dont le minimum vaut déjà 0 et le maximum
1, est séparée directement, sans copie.

`00_normalisation/input_preparation.json`, repris dans `input_preparation` du
rapport AutoGHS, consigne l'offset, l'échelle, le gain, les extrema d'entrée et
de sortie, le canal et le pixel (ligne, colonne) du point noir et du point
blanc, les nombres de valeurs négatives ou supérieures à 1 et le chemin
réellement séparé, y compris en cas d'échec après préparation. Une ligne INFO
annonce toute normalisation. Le séparateur StarNet conserve son contrat strict
`[0,1]` et refuse toujours NaN/Inf.

Cette préparation ne corrige pas la cause d'éventuels artefacts du moteur de
restauration : examiner également ses diagnostics.

L'installation de StarNet et de son modèle reste externe au dépôt. Les
bibliothèques et le modèle doivent être accessibles depuis le mode Siril
choisi. L'adaptateur échoue explicitement si StarNet ne peut pas fonctionner.
Sur l'installation V2 testée, un essai 256 × 256 a échoué ; utiliser au moins
512 × 512 pour la validation réelle.

## Lancement et chemin StarNet sauvegardé

Avec le venv existant, pour ajouter le rendu à toute la chaîne :

```bash
.venv/bin/python bin/postProcess.py image_RGB_lineaire.fits rapports/ \
  --enable-autoghs --compute-backend cpu \
  --starnet-path /chemin/StarNetv2CLI_linux/starnet++ --save-config
```

Le lanceur `bin/postProcess.sh` accepte les mêmes arguments et utilise le venv installé
comme décrit dans [Installation](../../INSTALLATION.md). Il ne possède pas de
mécanisme AutoGHS distinct. Aucun nouveau lanceur n'est nécessaire.

`--starnet-path` suit la priorité **CLI > configuration JSON > découverte dans
les préférences Siril**. Sans chemin explicite, la découverte lit
`core.starnet_exe` dans `config.1.4.ini`, puis `config.ini`, du mode choisi :

- Flatpak : `~/.var/app/org.siril.Siril/config/siril/` ;
- natif/AppImage : `$XDG_CONFIG_HOME/siril/`, ou `~/.config/siril/`.

Avec AutoGHS actif et `-S/--save-config`, le point d'entrée résout aussi le chemin
découvert et le sauvegarde sous la clé **`starnet_path`**, en chemin absolu. Le
fichier par défaut reste `~/.siril_darklib_config.json` ; `--config fichier.json`
en sélectionne un autre. Sans `-S`, aucune configuration n'est sauvegardée.
Les préférences Siril sont copiées dans le travail de l'étape et passées avec
`-i` : la séparation ne remplace pas les préférences personnelles de Siril.

Pour ne faire que le rendu d'un résultat linéaire déjà restauré :

```bash
.venv/bin/python bin/postProcess.py image_RGB_lineaire.fits rapports/ \
  --disable-gradient --disable-photometry \
  --disable-deconvolution --disable-denoise \
  --enable-autoghs --compute-backend cpu
```

Cette forme a été exécutée sur un extrait réel de M33 dans les tests
[d'intégration](../../../tests/README.md). La validation de la phase n'impose pas
de réexécuter la calibration, la photométrie ou la restauration.

## Sorties et publication

Dans le plan numéroté de lightProcess, les produits sont directement dans
`06_autoghs/`, à côté du rapport `autoghs.json`. En appel autonome postProcess,
les quatre sous-étapes sont directement à côté de `06_autoghs.json`. Le niveau
`autoghs_work/` n'est pas créé. Les transformations sont ordonnées ainsi :

```text
06_autoghs/
  autoghs.json
  00_normalisation/    # copie normalisée [0,1] et input_preparation.json
  01_separation/separation_work/  # entrée, fond et étoiles linéaires, script et journal Siril
  03_ghs_stars/        # étoiles étirées, diagnostics, stars.json et histogram_trials/
  03_ghs_starless/     # fond étiré RANGE, diagnostics, starless.json et histogram_trials/
  04_recomposition/   # résultat final avec étoiles, FITS, JPEG et histogramme recomposé
```

La normalisation et la séparation sont des étapes nommées `00_normalisation`
et `01_separation`, au même niveau que les autres traitements ; aucun
répertoire nommé `001` n’est créé.
À chaque relance, seuls les dossiers de produits, les anciens dossiers
`02_stars/`, `03_ghs/`, `05_diagnostics/` et l'ancienne enveloppe
`<rapport>_work/` sont nettoyés. Les fichiers voisins, notamment les exports
conservés et les rapports, restent en place. Une image d'entrée située dans
un dossier à nettoyer est refusée avant toute suppression.

Chaque couche et ses diagnostics sont publiés avant la recomposition.
Un échec de fusion conserve donc les résultats indépendants déjà calculés.

Les fichiers sont répartis dans ces sous-dossiers :

| Fichier | Contenu |
|---|---|
| `<image>_render_range.fits` | **Résultat principal étoilé**, stratégie range |
| `<image>_render_range.jpg` | Export JPEG RGB pleine résolution du résultat final |
| `<image>_starless_ghs_range.fits` | Fond étiré RANGE utilisé pour la recomposition |
| `<image>_stars_render.fits` | Couche d'étoiles étirée |
| `<image>_stars_render.jpg` | Couche d'étoiles entière en JPEG, dans `03_ghs_stars/` |
| `<image>_stars_diagnostic.png` | Étoiles seules : extraits avant/après, histogrammes log et bilan d'adaptation dans `03_ghs_stars/` |
| `autoghs.json` | Rapport global (ou nom du rapport autonome demandé) |
| `03_ghs_stars/stars.json` | Paramètres, contrôles et galerie des étoiles seules |
| `03_ghs_starless/starless.json` | Paramètres, contrôles et galerie du fond seul |
| `<image>_ghs_histograms.png` | Sans étoiles : entrée, étape intermédiaire et rendu final ; effectifs uniquement logarithmiques |
| `<image>_ghs_histograms_with_stars.png` | Avec étoiles : rendu final recomposé seul ; effectifs uniquement logarithmiques |
| `03_ghs_starless/histogram_trials/` | Essais du fond seul : PNG, galerie `histograms.html` et manifeste `histograms.json` |
| `03_ghs_stars/histogram_trials/` | Essais stellaires indépendants : entrée, courbes fixes, adaptations éventuelles et rendu retenu |
| `separation_work/` | FITS linéaires, script, préférences isolées et journal StarNet |

**RANGE est le seul traitement exécuté.** Son rendu fournit `output_image`,
`output_jpeg`, le FITS final de postProcess et l'image annotée. Le JPEG est
également copié sous `<image>_postprocess.jpg` à côté du FITS final.
Les cartes `strategies`, `output_images` et `output_jpegs` restent compatibles
avec les lecteurs existants, avec une seule entrée `range`.

L'ancienne option `--ghs-strategy` est acceptée pour compatibilité, sans être
proposée dans l'aide : `range`, `both` et `peak` sont tous normalisés vers
`range`, y compris depuis une ancienne configuration JSON. Cela ne réactive
aucun traitement PEAK. Les autres paramètres suivent leur priorité habituelle.
Les comparatifs AutoGHS et les fichiers PEAK ne sont plus générés ; les anciens
produits du dossier de travail sont supprimés par sa réinitialisation à la relance.

Les métadonnées et extensions du FITS source sont conservées, ainsi que WCS et
`ROWORDER`. Les anciennes cartes entières `BZERO/BSCALE/BLANK` sont retirées,
les bornes recalculées et `BUNIT` devient dimensionless (`1`). `SPROLE` identifie chaque branche (`STARLESS`, `STARS`, `WITHSTARS`). Les rendus sont float32 et marqués **`SPNLIN=True`** avec HISTORY :
ce sont des images de présentation non linéaires, impropres à des mesures de
flux linéaires. La source reste intacte. Les JPEG sont quantifiés sur 8 bits, qualité 95, sans
étirement ni gamma supplémentaire. Les histogrammes
sont des figures de présentation et de diagnostic. Le rapport fournit
leurs chemins dans `histogram_paths` (`starless` et `with_stars`) ;
`histogram_path` conserve le chemin de la figure sans étoiles.
La série complète est exposée dans `histogram_series`, avec ses paramètres,
verdicts et indicateurs d'estimation. `histogram_gallery` ouvre la galerie et
`histogram_series_manifest` son manifeste. Tous les panneaux d'effectifs sont
logarithmiques ; l'intensité en abscisse reste linéaire. Voir
[les étapes et essais enregistrés](ghs-histogram-shape.md#15-série-de-graphiques-exclusivement-logarithmiques).

Les produits sont écrits directement dans cette arborescence visible. Au
lancement suivant, le dossier de travail de l’étape est réinitialisé, comme
celui des autres traitements ; copier ailleurs les produits à conserver avant
une relance. Une entrée située dans ce dossier est refusée pour la préserver.
Le rapport de réussite n’est écrit qu’après validation du rendu et de ses exports. En cas
d’erreur, le rapport indique `ERROR` et les produits partiels et journaux restent
disponibles pour diagnostic ; leur présence ne signifie pas que l’étape a réussi.
Les rapports JSON utilisent un fichier visible `.pending` en suffixe avant
remplacement, sans création de répertoire temporaire.

## Paramètres

Tous les réglages ci-dessous sont persistants avec `-S`. Les défauts sont
expérimentaux et configurables ; ils ne constituent pas des normes de qualité
astronomique.

| Option | Défaut | Rôle |
|---|---|---|
| `--compute-backend` | `auto` | Politique commune de postProcess ; NumPy ou PyTorch CUDA/MPS pour le GHS |
| `--ghs-quality-reference-weight` | `1` | Poids du niveau à 0,8 dans le score, de 0 à 10 |
| `--ghs-quality-object-target` | `0.1` | Séparation visée entre l'objet détecté et le ciel, en intensité, de 0 à 1 ; 0 mesure le diffus global ; [score](ghs-histogram-shape.md#score-de-rendu) |
| `--ghs-quality-object-minimum` | `0.75` | Visibilité minimale de l'objet détecté exigée du rendu `piecewise`, de 0 à 1, relative à `--ghs-quality-object-target` ; 0 désactive ; [visibilité minimale](ghs-histogram-shape.md#visibilite-minimale) |
| `--ghs-shape-shoulder-advance` | `0.15` | Avance maximale de l’épaulement sur [0,1] |
| `--ghs-shape-ratio-tolerance` | `0.5` | Facteur toléré 1+t entre les ratios de pentes voisins |
| `--ghs-shape-terminal-weight` | `0.2` | Poids réduit du raidissement du dernier segment |
| `--ghs-histogram-model` | `piecewise` | Profil par morceaux ou droite unique historique `line` ; [réglages de forme](ghs-histogram-shape.md) |
| `--ghs-post-blackpoint` | `rise` | Recalage du BP après chaque courbe en mode `piecewise`, avant conformité ; `off` désactive |
| `--ghs-save-trial-jpegs` | désactivé | Images JPEG des essais de la galerie, numérotées comme les histogrammes ; [détails](ghs-histogram-shape.md#151-images-jpeg-de-chaque-essai) |
| `--ghs-regression-log-level` | `1` | Cible log10 à 0,8 ; 1=10, 2=100, 1.5≈31,62 pixels/classe ; off désactive |
| `--ghs-tail-height` | `0.25` | Hauteur log cible du canal à 0,875 ; `[0,1]`, zéro désactive le complément |
| `--ghs-tail-channel` | `red` | Canal de référence `red`, `green` ou `blue`, normalisé par son propre pic |
| `--ghs-linearity-tolerance` | `0.05` | RMS maximal par morceau, ou de la droite unique en mode `line`, en dex ; `[0.005,0.5]` |
| `--ghs-quartile-block-pixels` | `262144` | Maximum de pixels par bloc GHS float64, de 1 à 4194304 ; limite les temporaires GPU |
| `--ghs-quartile-validations` | `12` | Budget de candidats diversifiés vérifiés sur tout le champ par passe, de 1 à 64 |
| `--ghs-quartile-iterations` | `32` | Passes supplémentaires pour allonger la droite log, de 0 à 64 |
| `--ghs-quartile-max-strength` | `10` | D maximal par passe supplémentaire, dans ]0,10] |
| `--ghs-blackpoint-loss` | `0.001` | Fraction cumulée annulable pour un pic sombre isolé, de 0 à 0,01 |
| `--ghs-max-iterations` | `8` | Limite de 1 à 32 recherches GHS |
| `--ghs-final-strength` | `1.25` | D maximal en mode auto, force imposée en mode fixed ; 0 désactive |
| `--ghs-final-mode` | `auto` | Recherche protégée ou courbe comparative `fixed` |
| `--ghs-sparse-tail-fraction` | `0.001` | Fraction Y >= 0,8 du fond actif rétablissant la protection normale en rectitude ; 0 désactive |
| `--ghs-sparse-highlight-retention` | `0.5` | Conservation minimale du contraste brillant pour une queue rare ; le cœur garde sa protection normale |
| `--ghs-highlight-retention` | `0.9` | Conservation des indicateurs de contraste brillant, dans `]0,1]` |
| `--ghs-log-rms-weight` | `2.0` | Poids de la réduction relative du RMS logarithmique ; `[0,10]`, zéro désactive ce terme |
| `--ghs-dynamic-target` | `1.0` | Étendue RGB minimale du fond après GHS, dans `]0,1]` ; par exemple `0.8` |
| `--ghs-dynamic-max-iterations` | `32` | Limite de 1 à 64 passages d’expansion linéaire |
| `--ghs-histogram-strength` | `0.7` | Égalisation globale partielle, de 0 (désactivée) à 1 |
| `--ghs-histogram-clip` | `4.0` | Plafond d’effectifs relatif à la moyenne, de 1 à 16 |
| `--ghs-bins` | `4096` | Histogramme, de 64 à 65536 classes |
| `--ghs-q-low`, `--ghs-q-high` | `0.1`, `99.9` | Percentiles en pourcentage |
| `--ghs-min-gain` | `0.01` | Amélioration relative minimale |
| `--ghs-plateau-fraction` | `0.2` | Fraction du meilleur gain marginal définissant un plateau |
| `--ghs-max-clip` | `0.001` | Fraction maximale de nouveaux pixels écrêtés par contrôle |
| `--ghs-max-noise-gain` | `30` | Limite cumulée des proxys bruit et IQR |
| `--ghs-color-mode` | `human` | Luminosité pondérée `human` ou moyenne `even`, partagée par le GHS du fond et l'asinh des étoiles |
| `--ghs-chroma` | `off` | `off`, `balanced`, `enhanced` ; RGB expérimental |
| `--starnet-adaptive-stretch` | activé | Adapter la MTF à l’étendue des sources brillantes ; `--no-starnet-adaptive-stretch` conserve le chemin Siril si aucune cible n’est imposée |
| `--starnet-max-star-diameter` | `96` | Diamètre équivalent maximal à mi-contraste, pixels de l’entrée du modèle, dans ]0 ; 192[ |
| `--starnet-target-background` | `auto` | Cible médiane MTF imposée dans ]0 ; 0,5[, prioritaire sur l’adaptation ; `auto` rétablit le choix par image |
| `--star-render` | `conservative` | Rendu asinh commun des étoiles |
| `--star-curve` | `asinh` | `asinh` : asinh simple à la force la plus haute sous les gardes ; `quantile` : courbe précédente ; [méthode](star-rendering.md#courbe-asinh-simple) |
| `--star-asinh-max-widening` | `1.3` | Élargissement maximal, au moins 1, de la médiane des rayons de mi-hauteur des groupes de luminosité faible et moyen (courbe `asinh`) |
| `--star-asinh-bright-max-widening` | `2.0` | Élargissement maximal, au moins 1, du groupe des étoiles visibles les plus brillantes (10 % supérieurs des pics, courbe `asinh`) |
| `--star-channel-ceiling` | `1.0` | Courbe `asinh` : seuil par canal de RGBBlend, entre `--star-ceiling` et 1 ; la luminosité reste sous `--star-ceiling` ; [seuil par canal](star-rendering.md#seuil-par-canal) |
| `--star-contrast-mode` | `pointwise` | Courbe globale uniquement ; `profiles` est un alias de compatibilité sans effet local |
| `--star-strength` | `2.0` | Force asinh de la courbe `quantile`, dans `]0,20]` |
| `--star-faint-boost` | `5.0` | Courbe `quantile` : renforcement demandé des étoiles faibles, de 1 à 10 ; réduit par pas de 1 jusqu'au premier rendu respectant la garde de largeur |
| `--star-boost-fraction` | `0.25` | Courbe `quantile` : quantile de calibration de la courbe globale, `[0,1]` ; 0 : base seule, 1 : adaptation globale historique ; [méthode](stellar-selection.md) |
| `--star-histogram-strength` | `1` | Courbe `quantile` : force de la calibration globale, de 0 (base seule) à 1 ; réduite sous garde de profils |
| `--star-noise-sigma` | `0` | Ancien paramètre accepté dans `[0,20]`, sans effet : aucun débruitage dans cette branche |
| `--star-ceiling` | `0.85` | Plafond des étoiles seules : maximum RGB avec la courbe `quantile`, luminosité avec `asinh` (canaux bornés par `--star-channel-ceiling`) |
| `--star-stretch-max-width-ratio` | `None` | Courbe `quantile` : hérite de `--star-max-width-ratio` ; une valeur explicite ≥ 1 limite les étoiles seules |
| `--star-max-width-ratio` | `2.0` | Rapport FWHM médian maximal après recomposition, si mesurable |
| `--star-max-color-drift` | `0.08` | Dérive moyenne maximale de chromaticité RGB après fusion |
| `--star-max-chroma-excess` | `0.10` | Hausse moyenne maximale de chroma RGB après fusion |
| `--ghs-negative-tolerance` | `0.005` | Seuil d’alerte des résidus négatifs, dans `[0,0.05]` ; compensation conservant la somme linéaire |
| `--ghs-headroom` | `0.95` | Facteur commun du fond avant fusion screen |
| `--star-field` | `auto` | Amas sans nébulosité rendu sans séparation ; options `--star-field-*` et défauts dans [champ stellaire](star-field.md#options) |

Les plages `[0,1]` s'expriment en unités Siril normalisées, les fractions ne
sont pas des pourcentages. Les mesures de couleur ne prétendent pas décrire
une colorimétrie perceptuelle calibrée.

## Renforcement final du fond sans étoiles

La [protection automatique des hautes lumières](ghs-highlight-protection.md)
recherche D, B, SP et HP à partir du contenu de chaque image, après les traitements
du fond et avant recomposition. Le mode par défaut `--ghs-final-mode auto`
conserve le contraste relatif des régions brillantes et contrôle aussi la fusion
avec les étoiles. Aucun réglage n'est spécifique à un objet.
Le classement combine la visibilité des tons moyens et une régression robuste
de la queue d'histogramme logarithmique entre le pic et Y=0,875 lorsque cette
extension est suffisamment peuplée, sinon Y=0,75. La réduction relative du RMS
est pondérée par `--ghs-log-rms-weight 2`, contre 0,15 pour le terme de pente.
Les trois finalistes sont comparés sur tous les pixels avant sélection.
Ce critère respecte les gardes et ne vise aucune pente universelle. SP peut se déplacer
du pic vers le signal diffus ; P98 sombre n'est plus assimilé à une haute lumière.

`--ghs-final-strength 1.25` borne D au lieu d'imposer cette valeur ; zéro
désactive cette dernière passe. `--ghs-highlight-retention 0.9` exige de conserver
au moins 90 % des indicateurs de contraste brillant mesurables. Le moteur garde
le fond précédent si aucune amélioration admissible n'est trouvée.
Les paramètres retenus et les rejets figurent dans `presentation_stretch`.
Les options sont rémanentes avec `-S`, avec priorité CLI > JSON > défaut.

Pour renforcer encore le rôle de la régularité lors d'une reprise du rendu :

```bash
bin/postProcess.sh image_RGB.fit --autoghs-only --ghs-log-rms-weight 3
```

Ajouter `-S` mémorise ce poids ; zéro désactive seulement le terme RMS du score.
Une référence déjà rectiligne peut être conservée si aucun essai n'améliore le compromis.

`--ghs-final-mode fixed` permet une comparaison avec l'ancienne courbe
B=SP=LP=0, HP=1, D imposé par `--ghs-final-strength`, sans les gardes automatiques.
Les deux modes laissent la couche d'étoiles inchangée.

## Erreurs, résultats et limites de validation

Les dépassements négatifs StarNet corrigeables sont compensés avant étirement,
avec avertissement et mesures dans `residual_compensation`. Ils n’interrompent
pas le rendu. Les couches corrigées doivent rester finies et bornées ; voir
la [politique de compensation](star-rendering.md#politique-des-résidus-négatifs).

En mode `auto`, une saturation mémoire GPU (CUDA ou MPS) dans le moteur GHS
déclenche une reprise CPU unique ; le budget initial peut aussi choisir le CPU
avant calcul. StarNet n'est pas relancé. Une panne StarNet, une autre erreur GPU,
une erreur FITS, disque ou publication reste **fatale**, sans substitution de
rendu. Une reprise CPU qui échoue reste fatale. La CLI retourne alors `1`.
Le rapport d'étape porte `ERROR` si son écriture est possible et conserve le
chemin du dossier de travail pour diagnostic. Un arrêt de recherche sans gain est
normal : `NO_IMPROVEMENT`, avec recomposition malgré tout des branches valides.
Lorsque la recherche finale de rectitude est active, ses objectifs sont
recomptés sur tout le champ. S'ils restent incomplets, le statut global est
`TARGETS_NOT_REACHED`, avec `targets_achieved=false`, la liste `unmet_targets`
et un WARNING. Le meilleur rendu admissible est conservé et le pipeline
continue. Le profil commence dès la sortie du pic principal, sans sauter une bosse.
En mode `piecewise`, le score de qualité peut préférer une image dont les
niveaux lumineux restent incomplets ; les écarts sont consignés séparément.
La [visibilité minimale de l'objet](ghs-histogram-shape.md#visibilite-minimale)
fait exception : sous ce minimum, la recherche continue sur ce seul objectif,
et un minimum manqué figure dans `unmet_targets` (`object_visibility`).
Voir [les critères par morceaux](ghs-histogram-shape.md) et le
[mode droite historique](ghs-quartiles.md).
Une entrée sans aucune transformation conserve `NO_IMPROVEMENT`, avec ses
objectifs mesurables ou incomplets consignés dans le rapport.
`SUCCESS` indique une transformation appliquée avec les objectifs actifs
atteints ; il ne remplace pas une expertise visuelle de la qualité astronomique.

Le choix hérite de la [politique générale de calcul](README.md#choix-du-calcul-cpugpu).
Le backend `auto` teste CUDA, puis MPS, avant la séparation, avec une
estimation des temporaires et une marge de mémoire GPU de 20 %. Un choix
interne `cuda` ou `mps` exige un moteur fonctionnel. Le backend StarNet reste
indépendant. Sur MPS, faute de float64, la partie de la transformation par
blocs exécutée sur le GPU (validations sur tout le champ et rendu retenu) est
calculée en float32 avec une [précision bornée](auto-ghs-algorithm.md#précision). La parité
numérique CPU/CUDA est vérifiée sur le matériel local ; le test correspondant
est ignoré lorsqu'un moteur CUDA fonctionnel manque. Aucune exécution MPS sur
matériel Apple n'a été réalisée.

Les validations numériques Siril et une exécution réelle complète sur un
extrait de l'image exemple `imagesExample/M_33_combined.fits` sont
disponibles. La qualification visuelle sur nébuleuse,
IFN, bande étroite, fond fortement bruité et étoiles très brillantes reste à
réaliser. Les heuristiques ne peuvent pas distinguer universellement un détail
diffus d'une amplification de bruit. Un noyau déjà saturé n'est pas restauré.

## Références spécialisées

- [Moteur GHS, histogrammes, optimisation et backends](auto-ghs-algorithm.md).
- [StarNet, rendu stellaire et recomposition](star-rendering.md).
- [Champ stellaire : amas rendu sans séparation](star-field.md).
- [Tests et procédure de validation réelle](../../../tests/README.md).

Un encart rappelle l'objectif RANGE et résume la boucle GHS : recherches
ayant évalué des candidats / limite configurée, GHS acceptés, recherches sans
application, nombre de candidats examinés et corrections du point noir appliquées.
Il indique la raison d’arrêt et la largeur initiale/finale du critère, avec son
gain relatif si la largeur initiale est positive. Ces mesures concernent le fond
avant fusion, y compris sur la figure avec étoiles. Un arrêt avant toute recherche
(distribution constante) compte zéro recherche ; la chroma ne compte
pas comme une itération GHS. Les données absentes ne sont pas remplacées par zéro.

La seconde boucle complète les GHS si `max(RGB)-min(RGB)` n’atteint pas la cible.
Chaque passage recale le point noir sur la première intensité RGB strictement
positive et applique un gain commun borné. Le point noir est également recalé
avant chaque recherche GHS. L’ancienne option `--ghs-black-margin` n’est plus
utilisée. Les encarts et le rapport `dynamic_range` indiquent les passages,
les étendues et l’atteinte de la cible ; une image constante reste inchangée.
La cible porte sur le fond sans étoiles avant la marge de recomposition.
Voir les [règles de la seconde boucle](auto-ghs-algorithm.md#boucle-complémentaire-dexpansion-de-la-dynamique).

Pour viser une étendue de 0,8 et enregistrer ce choix dans la configuration :

```bash
bin/postProcess.sh image_RGB.fit --ghs-dynamic-target 0.8 --save-config
```

La valeur est résolue selon CLI > configuration > défaut (1,0). Une ancienne
valeur sauvegardée reste prioritaire ; `--ghs-dynamic-target 1 --save-config`
permet de la remplacer explicitement.

Pour relever davantage les structures diffuses et les étoiles faibles, les réglages
`--ghs-histogram-strength` (défaut 0,7) et `--star-faint-boost` (défaut 5)
sont indépendants et persistants avec `--save-config`. Le premier égalise
partiellement les intensités du fond, sous plafond de contraste ; le second
renforce uniquement la couche stellaire extraite, avec `--star-curve quantile`.
Les valeurs 0 et 1, respectivement, désactivent ces deux ajouts. L'adaptation
stellaire de cette courbe est pilotée séparément par `--star-histogram-strength`
(défaut 1 : active). La courbe par défaut `--star-curve asinh` n'a pas de
renforcement des faibles : elle cherche la force asinh la plus haute sous
`--star-asinh-max-widening` (1,3) pour les étoiles faibles et moyennes,
`--star-asinh-bright-max-widening` (2) pour les plus brillantes, et la garde
du fond.
Les réglages stellaires n’interviennent pas dans le choix de l’étirement du
fond sans étoiles ; la fusion est effectuée après ce choix.
Le diagnostic dédié et les exports des étoiles se trouvent dans `03_ghs_stars/`.
Voir les pages
[algorithme](auto-ghs-algorithm.md) et [étoiles](star-rendering.md).

Le rapport fournit `output_jpegs` et `output_jpeg` (JPEG principal), ainsi que
`output_jpeg` dans la branche `range`. Aucun ancien rendu n'est chargé pour
produire un comparatif et aucune clé `comparison_paths` ou `comparison_previous`
n'est écrite.
Voir [exports JPEG](render-exports.md) pour l’orientation, la conversion
RGB et les limites de ces formats.

La [préparation StarNet adaptée à l'image](star-rendering.md#pre-etirement-adapte-a-limage)
mesure l'étendue des sources brillantes avant l'inférence. Elle réduit le
pré-étirement seulement si ce critère le demande, sans changer la restauration.
La reprise `--autoghs-only` relance cette séparation, le rendu, la couleur
finale et les exports en réutilisant le FITS linéaire restauré.

Le classement `piecewise` complète ses populations d'intensité par les
[structures faibles détectées et le ciel régional](ghs-weak-structures.md).
Il peut préférer un fond plus sombre à visibilité conservée, avec repli sur
les critères antérieurs si la mesure est insuffisante. Les constantes et
limites de cette heuristique sont détaillées dans la page spécialisée ;
il n'y a pas de correction locale ni de paramètre propre à un objet.
