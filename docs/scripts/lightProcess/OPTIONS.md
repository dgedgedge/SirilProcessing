# Options de lightProcess

[Documentation des scripts](../README.md) › [lightProcess](GUIDE.md)

<a id="options-par-tape"></a>
<a id="options-par-étape"></a>

## 1. Options par étape

| Étape | Principales options |
|---|---|
| Chemins | `--output`, `--output-name`, `--work-dir` ; [sorties numérotées](output-layout.md) |
| Filtre multibande | `--filter`, `--list-filters` ; [filtres multibandes](MULTIBAND_FILTERS.md) |
| Calibration | `--dark-lib`, `--no-dark`, `--flat` / `--no-flat`, `--temperature-precision`, `--temperature-tolerance`, `--force` |
| Exécution | `--siril-path`, `--siril-mode`, `--dry-run`, `--log-level` |
| Alignement | `--align-transform`, `--stack-platesolve` / `--no-stack-platesolve` |
| Sélection | `--fwhm-filter`, `--max-fwhm`, `--fwhm-reject-percent`, `--roundness-filter`, `--nbstars-filter` |
| Profils stellaires | `--stellar-profile-filter`, `--no-stellar-profile-filter`, `--stellar-profile-sigma`, `--stellar-profile-max-elongation` |
| Pondération | `--no-fwhm-weighted`, `--no-roundness-weighted` et maxima de répétitions associés |
| Empilement | `--stack-method`, `--rejection-method`, `--rejection-param1`, `--rejection-param2` |
| Drizzle | `--drizzle`, `--drizzle-scale`, `--drizzle-pixfrac`, `--drizzle-kernel` |
| Relance et conservation | `--force-stacking`, `--keep-intermediate`, `--purge-target` |
| Mosaïque | `--mosaic` ; nom donné par `--output-name` |
| Post-traitement | `--postprocess`, `--no-postprocess`, mêmes options que `postProcess` |

La commande reçoit un seul répertoire, avec ou sans `--mosaic` ; avec
`--mosaic`, il doit contenir au moins deux panneaux. Voir
[la structure d’entrée](SESSIONS.md).

<a id="nom-de-sortie"></a>

`--output-name NOM` nomme le répertoire principal des résultats,
`<output>/NOM/`, et celui du travail, `<work-dir>/NOM/` ; avec `--mosaic`, il
est aussi le nom de la mosaïque (`mosaic_name` de `02_mosaic/mosaic.json`). Par défaut, `NOM` est le nom
du répertoire d’entrée. Si `--output` (ou `--work-dir`) se termine déjà par
`NOM`, il n’est pas ajouté une seconde fois. Un nom vide, `.`, `..`, ou
contenant `/`, `\`, un guillemet `"`, un saut de ligne, un retour chariot ou
un caractère nul est refusé avant tout calcul (code 1). L’option n’est ni lue
ni enregistrée dans la configuration (`-S`) : elle ne vaut que pour la commande
courante. Elle remplace l’ancienne option `--mosaic-name`.

<a id="filtre-multibande"></a>

`--filter FILTRE` déclare le filtre multibande de toutes les sessions :
identifiant ou alias du catalogue, casse ignorée. Il ne doit contredire, pour
aucune session, la déclaration `filter.txt` la plus proche (session, sinon
panneau, sinon objet) ; une contradiction ou une
valeur inconnue arrête la commande avant tout calcul (code 1). Sans
déclaration, le traitement RGB historique s’applique. L’option n’est pas
mémorisée par `-S`. `--list-filters` affiche les filtres pris en charge, leurs
bandes, profils et limitations, puis quitte avec le code 0, sans répertoire
d’entrée. Voir [les filtres multibandes](MULTIBAND_FILTERS.md).

L'[astrométrie avant empilement](filter/stacking/ASTROMETRY.md) est active par
défaut (`enable_stack_platesolve=True`) et intervient après sélection qualité.
Un échec entraîne un repli global par étoiles sur les seules poses retenues.
`--no-stack-platesolve` désactive cet essai ; la résolution du stack final
reste tentée pour les étapes suivantes.

Les défauts d’empilement sont `--rejection-method winsorizedsigma` et
`--stack-method average`, comme dans `darkLibUpdate`. Les seuils de rejet
diffèrent : 3 (`--rejection-param1`) et 5 (`--rejection-param2`) pour les
lights, 3 et 3 pour les masters de dark. Le seuil haut de 5 évite l’anneau
sombre autour des étoiles brillantes (voir [l’empilement](treatments/STACKING.md)).
Avec `--rejection-method percentile`, les deux seuils doivent être compris
entre 0 et 1 (Siril propose 0,2 et 0,1) ; d’autres valeurs sont refusées avant
la calibration. Le nom court historique
`winsor` reste accepté par `lightProcess`. Les valeurs JSON explicites restent
prioritaires sur ces défauts.
Les options de calibration, dont `--dark-lib`, `--temperature-precision` et
`--temperature-tolerance`, sont
déclarées par [`SequenceCalibrationProcessor`](../../../lib/light_calibration.py).
Les options de sélection, de Drizzle et de stacking sont déclarées par
[`SessionStackingProcessor`](../../../lib/light_stacking.py) ; leur présence
dans la commande commune ne transfère pas leur responsabilité à `LightProcessor`.

`--help` expose toutes les options. Les réglages peuvent provenir du fichier
persistant de configuration ; `--save-config` enregistre les arguments.

`--temperature-precision` vaut **1 °C** par défaut, comme dans
`darkLibUpdate`. C'est la largeur des groupes de température des lights et des
masters de session, de panneau et de racine ; elle doit être strictement
positive. `--temperature-tolerance` (**1 °C** par défaut, positive ou nulle) est
l'écart maximal entre un light et chacun des darks d'un master, borne incluse ;
une autre valeur est signalée dans le journal (voir
[la calibration](treatments/CALIBRATION.md#recherche-du-master-dark)). Une
valeur explicite en configuration ou en ligne de commande reste prioritaire.

`--no-flat` désactive la recherche des flats, la création du master flat et son
application aux lights, même si `flat/` ou `Flat/` contient des acquisitions.
Les darks restent actifs sauf avec `--no-dark`. `--flat` réactive les flats
(défaut). Le réglage JSON `use_flat` suit la priorité CLI > JSON > défaut et
n'est écrit qu'avec `-S` / `--save-config`. Un changement de mode impose une
nouvelle calibration des sorties en cache.

Pendant la calibration, les titres `=== Création du master flat … ===` puis
`=== Calibration des lights … ===` mettent les opérations principales en
évidence au niveau INFO. Une reprise annonce les lights déjà calibrées.
`--log-level DEBUG` donne les caractéristiques et préparations détaillées.
Voir [les étapes dans le journal](treatments/CALIBRATION.md#étapes-dans-le-journal).

Le stacking affiche aussi un bandeau pour chaque opération : préparation,
alignement, sélection, choix Drizzle, éventuels dématriçage et réalignement,
application des transformations, pondérations finales et empilement.
Voir [les bandeaux du stacking](treatments/STACKING.md#bandeaux-de-progression).

Le script détient une [protection énergétique facultative](../postProcess/power-guard.md)
pendant tout le parcours de calcul, de la calibration aux exports finaux.
Ce contexte unique reste actif entre les sous-sessions et les traitements,
même avec `--no-postprocess`, et est libéré sur erreur ou interruption.
La simulation `--dry-run` ne l’active pas. La
[réservation du GPU](../postProcess/gpu-lease.md) suit la même durée.

Un [carillon de fin de traitement](../postProcess/completion-sound.md) est actif
par défaut après succès de la commande entière, sans doublon pour le
post-traitement. `--no-completion-sound` le désactive ; `--completion-sound`
le réactive. Ce réglage est mémorisable avec `--save-config`.

Le [post-traitement commun](../postProcess/pipeline.md) est activé par
défaut dans lightProcess : les commandes habituelles l’enchaînent sans option.
`--no-postprocess` le désactive. Il traite chaque stack final, ou uniquement
la mosaïque si `--mosaic` est demandé. Ses paramètres suivent les mêmes défauts
et la même configuration que le script autonome. `--dry-run` l’annonce sans
l’exécuter ; une erreur de rendu entraîne un code de retour 1.

## Reprendre seulement le rendu final

Ajouter `--autoghs-only` à la même commande, avec les mêmes sessions, chemins,
mode mosaïque et réglages. Le programme réutilise les produits finaux et le FITS
préparé du traitement précédent, sans calibration, stacking ni mosaïque.
Les rapports et les intermédiaires nécessaires doivent exister ; une reprise
impossible est signalée sans recalcul automatique. Les exports et annotations
sont remis à jour. La saturation suit GHS par défaut dans cette reprise, même
si le JSON la désactive ; `--disable-final-color` permet de l'écarter explicitement.
Les options `only` indiquent le point de reprise du processus.
Voir [la référence commune](../postProcess/README.md#relance-autoghs-seul).

`--restoration-only` reprend plus tôt, à la restauration : gradient,
photométrie et Aberration Remover du traitement précédent sont réutilisés, sans
calibration, stacking ni mosaïque. Voir
[ses conditions et sa limite](../postProcess/README.md#relance-restauration).

`--color-only` reprend encore plus tard, sur les couches GHS/étoiles rendues,
sans StarNet ni AutoGHS. La passe couleur suit AutoGHS par défaut dans le
traitement complet ; `--disable-final-color` la désactive, et
`--final-color-strength` règle sa force (3 par défaut, dans `[0,3]`). Ces réglages
sont communs avec postProcess et mémorisables avec `-S`, sauf le mode de reprise.
Voir [couleur finale et provenance](../postProcess/final-color.md).
