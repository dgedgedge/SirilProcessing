# Sorties, reprise et journaux

[Documentation](../../../README.md) › [lightProcess](../README.md) › [Traitements](README.md)

Place dans le traitement : [processus en sept étapes](../../../process/README.md).


## Fichiers produits

Les nouvelles exécutions suivent [l'arborescence numérotée](../output-layout.md) :
`01_calibration`, `02_mosaic`, `03_photometrie`, `04_aberration_remover`,
`05_restoration`, `06_autoghs`,
`07_color`. Les panneaux sont sous `01_calibration/<panneau>`, les sessions
sous leur dossier `01_session/`. Le stack est `stack_combined.fits` avec son
rapport `stack_combined.drizzle.json`.

Le relais linéaire est toujours `02_mosaic/image.fits`, une copie du stack
sans mosaïque. Les rapports et synthèses texte sont rangés dans leurs étapes.
Les fichiers finaux `<objet>.fits`, `.jpg` et éventuellement `_annotated.png`
sont publiés à la racine de l'objet. La synthèse globale du post-traitement,
son manifeste et son journal sont sous `07_color`.

Les séquences exportées permettent de rouvrir les calibrations dans Siril.
Les `.seq` contiennent les références, mesures et transformations, pas les
pixels. Les plans d’appels `.commands.json` et leurs journaux restent avec leurs étapes de
travail. Le stacking seul ne génère pas de prévisualisation JPG.
Voir [le pipeline commun et ses erreurs](../../postProcess/pipeline.md).

## Réutilisation et relance

| Option ou condition | Comportement |
|---|---|
| Calibrations existantes, sans `--force` | Réutilisation du groupe exporté, toutes ses poses calibrées rejoignant le stack, sauf reconstruction nécessaire pour retrouver le CFA natif ; un dossier dont le nombre de FITS calibrés diffère du nombre de lights est recalibré |
| `--force` | Retraitement des groupes de calibration ; chaque master flat est reconstruit une fois par exécution |
| `--force-stacking` | Récupération sur disque des `pp_*.fit(s)` dans les dossiers calibrés des sous-sessions et reconstruction du stack combiné |
| Stack existant compatible | Réutilisation si le rapport est terminé, les paramètres correspondent, les entrées ne sont pas plus récentes et la liste des poses, enregistrée dans `<nom>_combined.inputs.json` après un stack réussi, est identique ; sans cette liste, le stack est reconstruit |
| `--keep-intermediate` | Conservation des répertoires temporaires de séquences de calibration |
| `--purge-target` | Suppression préalable des arborescences de sortie et de travail de l’objet (masters de niveau et anciens dossiers `part_XX` compris) |

Des calibrations complètes, une par light, issues des mêmes darks et flats,
suffisent à permettre leur réutilisation : le cache de groupe n’est pas une
vérification complète de tous les paramètres de calibration. Le cache du stack dispose, lui, de son rapport et de ses réglages.
`--force-stacking` ne signifie pas à lui seul que les calibrations sont refaites.
Les stacks des versions antérieures du pipeline (avant la version 12) sont
reconstruits automatiquement pour appliquer le cadrage commun natif de Siril
à toutes les méthodes d’empilement.
La version 13 diffère les répétitions de pondération jusqu’au stack pour réduire
le travail et les ressources du dématriçage et des rééchantillonnages.

`--dry-run` simule la calibration et annonce les étapes de stacking, de
mosaïque et de post-traitement sans les exécuter.
La purge n’est pas exécutée en simulation ; des journaux peuvent être créés.

## Lecture des journaux et rapports

La calibration utilise des titres INFO encadrés par `===` pour la création du
master flat, la calibration des lights ou la reprise de lights déjà calibrées.
Les [exemples de journal](CALIBRATION.md#étapes-dans-le-journal) précisent les
masters utilisés. Les métadonnées et préparations techniques sont en DEBUG.

Les statistiques de sous-session distinguent les métadonnées invalides, les types
non light, l’absence de dark et les erreurs de traitement. Le stack compte
ensuite les incompatibilités FITS et les rejets d’alignement ou de qualité.
Les entrées répétées pour la pondération sont distinguées des poses indépendantes.

Le rapport `stack_combined.drizzle.json` contient les réglages, le diagnostic
Drizzle, les poses retenues et les contrôles géométriques. `quality_selection`
décrit la sélection initiale ; `final_selection` tient compte des contrôles
supplémentaires et des poses effectivement disponibles après le dernier
rééchantillonnage. Les entrées pondérées de `quality_selection` sont prévues,
celles de `final_selection` sont effectivement créées pour l’empilement.

`stellar_profiles` référence le rapport détaillé
`03_quality/stellar_profiles.json` : mesures par étoile, références, seuils,
fractions concordantes et motifs de rejet. Les résultats non concluants y sont
explicites. Voir [les critères de sélection](../filter/stacking/IMAGE_SELECTION.md)
pour les limites de traçabilité de chaque mesure.

Le résultat combiné nouvellement produit utilise explicitement `.fits`, y compris
avec Drizzle. Les anciennes sorties `.fit` restent reconnues pour la reprise
des traitements ; si les deux extensions existent, `.fits` est prioritaire.
