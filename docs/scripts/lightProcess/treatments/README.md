# lightProcess — parcours de traitement

[Documentation](../../../README.md) › [lightProcess](../README.md)

Étapes du processus : [01 — calibration](../../../process/01_calibration.md), [02 — mosaïque](../../../process/02_mosaic.md).

Le CLI valide la [structure d’entrée](../SESSIONS.md), compile les masters de
l’objet et des panneaux, puis délègue l’objet, ou chaque panneau avec
`--mosaic`, à `LightProcessor`. Cette classe calibre ses sessions (appelées
sous-sessions dans le code et le journal), rassemble leurs sorties et produit
un stack unique. Le CLI gère ensuite la mosaïque optionnelle.
`--postprocess` ajoute le [post-traitement commun](../../postProcess/pipeline.md)
des stacks finaux ou de la mosaïque assemblée.
La découverte des sous-sessions appartient également à `LightProcessor` : la
validation CLI délègue à `discover_subsessions`. L'orchestration complète peut
être appelée directement par `process_target`, sans passer par le script CLI.
Son résultat indique l'image unique, les nombres de sous-sessions traitées,
les échecs et les statistiques WCS. Une sous-session en échec est signalée ;
les sous-sessions suivantes sont traitées et les calibrations réussies sont
empilées ensemble.

Chaque calibration comporte elle-même une boucle sur les groupes de lights
et un sous-traitement des flats. Les schémas ci-dessous détaillent ces niveaux.

## Vocabulaire et périmètre du stacking

Les schémas suivent le vocabulaire du code : une **session** y désigne
l’ensemble empilé (l’objet, ou un panneau avec `--mosaic`) et une
**sous-session** un répertoire d’acquisition contenant `light/` (ou `Light/`,
`lights/`, `Lights/`), appelé session dans [la structure d’entrée](../SESSIONS.md).
Un **groupe de calibration** réunit des lights compatibles par leurs métadonnées au sein
d’une sous-session.

Les FITS calibrés de toutes les sous-sessions d’une session sont réunis pour
produire un seul résultat de stacking. Ce traitement est identique avec une
ou plusieurs sous-sessions. Avec `--mosaic`, les résultats de stacking des
panneaux sont ensuite assemblés ; les poses calibrées ne sont pas ajoutées
aux entrées de la mosaïque.

<a id="diagramme-boucles-lightprocess"></a>

## 1. Boucles principales et mosaïque finale

Pour l’objet, ou chaque panneau, `LightProcessor` calibre les sous-sessions puis
empile leurs sorties en une image unique. Le CLI conserve la coordination des
sessions indépendantes, de la mosaïque et du post-traitement. Le mode simulation
journalise les traitements prévus sans lancer Siril ; le schéma montre le
parcours d’exécution effectif.

```mermaid
flowchart TD
    START["Sessions fournies à la commande"] --> ROOTS{"Session suivante ?"}
    ROOTS -->|Oui| DISCOVER
    subgraph LIGHT_PROCESSOR["Traitement d’une session par LightProcessor"]
        DISCOVER["LightProcessor.process_target<br/>Découvrir les sous-sessions<br/>ou la session directement fournie"]
        DISCOVER --> SESSIONS{"Sous-session suivante ?"}
        SESSIONS -->|Oui| CALIBRATE[["Calibrer les groupes<br/>Détail : schéma 2"]]
        CALIBRATE --> SESSION_RESULT["Enregistrer sorties calibrées,<br/>succès, échecs et statistiques"]
        SESSION_RESULT --> SESSIONS
        SESSIONS -->|Non| GATHER["Réunir les FITS calibrés<br/>Relire le disque avec --force-stacking<br/>Dédupliquer les chemins"]
        GATHER --> INPUTS{"Des FITS calibrés sont disponibles ?"}
        INPUTS -->|Non| EMPTY["Journaliser l'absence de sortie combinée"]
        INPUTS -->|Oui| CACHE{"Stack à jour, paramètres compatibles<br/>et reconstruction non forcée ?"}
        CACHE -->|Oui| REUSE["Réutiliser le stack de la session"]
        CACHE -->|Non| STACK[["Sélectionner, aligner et empiler<br/>Détail : schémas 3 à 5"]]
        STACK --> STACK_OK{"Résultat de stacking disponible ?"}
        STACK_OK -->|Oui| TARGET_RESULT["Retourner l'image unique de la session"]
        STACK_OK -->|Non| STACK_FAIL["Journaliser l’échec du stacking"]
        REUSE --> TARGET_RESULT
    end
    EMPTY --> ROOTS
    STACK_FAIL --> ROOTS
    TARGET_RESULT --> ROOTS
    ROOTS -->|Non| MOSAIC_REQUEST{"--mosaic demandé ?"}
    MOSAIC_REQUEST -->|Non| FINAL_STACKS["Retenir les stacks finaux disponibles"]
    MOSAIC_REQUEST -->|Oui| MOSAIC_COUNT{"Au moins deux résultats<br/>de stacking disponibles ?"}
    MOSAIC_COUNT -->|Non| MOSAIC_FAILURE["Mosaïque indisponible<br/>Aucun panneau post-traité"]
    MOSAIC_FAILURE --> END
    subgraph MOSAIC["Sous-traitement final : mosaïque optionnelle"]
        MOSAIC_COUNT -->|Oui| MOSAIC_INPUTS["Collecter un résultat<br/>de stacking par session"]
        MOSAIC_INPUTS --> MOSAIC_GRADIENT{"Gradient mosaïque activé ?"}
        MOSAIC_GRADIENT -->|Oui, par défaut| MOSAIC_CORRECT["Corriger conjointement<br/>le gradient des panneaux"]
        MOSAIC_CORRECT --> MOSAIC_PREPARE["Préparer les panneaux"]
        MOSAIC_GRADIENT -->|Non| MOSAIC_PREPARE
        MOSAIC_PREPARE --> MOSAIC_CONVERT["convert mosaic_"]
        MOSAIC_CONVERT --> MOSAIC_SOLVE["seqplatesolve mosaic_"]
        MOSAIC_SOLVE --> MOSAIC_REG["seqapplyreg mosaic_ -framing=max"]
        MOSAIC_REG --> MOSAIC_STACK["stack r_mosaic_<br/>Normalisation, recouvrement et raccords"]
        MOSAIC_STACK --> MOSAIC_CROP["Conserver la mosaïque complète<br/>Recadrer si activé"]
        MOSAIC_CROP --> MOSAIC_RESULT["Vérifier la sortie et écrire le rapport<br/>Nettoyer sauf --keep-intermediate"]
        MOSAIC_RESULT --> MOSAIC_OK{"Mosaïque produite avec succès ?"}
    end
    MOSAIC_OK -->|Oui| POST_REQUEST
    MOSAIC_OK -->|Non| MOSAIC_FAILURE
    FINAL_STACKS --> POST_REQUEST{"--postprocess activé ?"}
    POST_REQUEST -->|Non| END["Bilan final"]
    POST_REQUEST -->|Oui| POST["PostProcessingProcessor<br/>Chaque stack final ou la mosaïque réussie<br/>Rapports, diagnostics, FITS et JPEG"]
    POST --> END
```

La mosaïque nécessite au moins deux panneaux et deux résultats de
stacking disponibles. Son nom est validé avant la calibration ; le schéma
regroupe les erreurs de ses traitements dans la branche d’échec finale.
Si la mosaïque est demandée mais indisponible ou en échec, les stacks des
panneaux ne sont pas post-traités en remplacement. Le bilan global signale
aussi les calibrations, stacks ou post-traitements échoués.
Voir [la mosaïque](../MOSAIC.md) pour ses traitements et les replis du recadrage.

<a id="diagramme-calibration-lightprocess"></a>

## 2. Sous-traitement d’une sous-session : groupes, flats et lights

Les groupes sont indépendants : l’échec d’un groupe est journalisé puis la
boucle poursuit avec le suivant. Pour chaque groupe de lights, les flats
compatibles sont cherchés d’abord dans la sous-session, puis au niveau du
panneau et de la racine ; le premier niveau qui en fournit est seul retenu.
Le code conserve la durée majoritaire des flats compatibles ; il ne produit pas
un master pour chaque durée de flat présente.

```mermaid
flowchart TD
    SESSION["Entrée : une sous-session"] --> LIGHTS["Lister les lights et<br/>lire leurs métadonnées"]
    LIGHTS --> GROUPS["Écarter les fichiers invalides<br/>Grouper caméra, température,<br/>exposition, gain et binning"]
    GROUPS --> NEXT{"Groupe de lights suivant ?"}
    NEXT -->|Non| SUMMARY["Résumé de la sous-session<br/>Retour des FITS calibrés<br/>produits ou réutilisés"]
    subgraph GROUP_LOOP["Boucle sur les groupes de calibration"]
        NEXT -->|Oui| DARK_MODE{"Darks activés ?"}
        DARK_MODE -->|Oui| DARK_PLAN["Répartir les lights entre<br/>masters darks compatibles"]
        DARK_PLAN --> DARK_FOUND{"Au moins un master dark ?"}
        DARK_FOUND -->|Non| EARLY_FAILURE["Échec du groupe<br/>sans séquence préparée"]
        EARLY_FAILURE --> NEXT
        DARK_FOUND -->|"Oui : groupe entier<br/>ou sous-groupes _D1, _D2…"| FLAT_SELECTION
        DARK_MODE -->|Non| FLAT_SELECTION["Sélectionner les flats compatibles<br/>sous-session, panneau puis racine<br/>Garder la durée de pose majoritaire"]
        FLAT_SELECTION --> FLAT_MASTER["Darks activés : chercher le dark des flats<br/>depuis leur niveau, sinon un master bias"]
        FLAT_MASTER --> CALIBRATED_CACHE{"Calibrations exportées réutilisables ?<br/>même empreinte des sources,<br/>une par light, sans --force, CFA adapté"}
        CALIBRATED_CACHE -->|Non| PREPARE_LIGHTS["Préparer la séquence de lights"]
        CALIBRATED_CACHE -->|Oui| REUSE_GROUP["Réutiliser les calibrations<br/>et leur séquence"]
        REUSE_GROUP --> NEXT
        PREPARE_LIGHTS --> HAS_FLATS{"Flats compatibles disponibles ?"}
        subgraph FLAT_PROCESS["Sous-traitement : master flat du niveau des flats"]
            HAS_FLATS -->|Oui| FLAT_CAL_FOUND{"Darks désactivés, ou dark<br/>ou bias des flats trouvé ?"}
            FLAT_CAL_FOUND -->|Non| FAILURE["Échec du groupe : journaliser la cause"]
            FLAT_CAL_FOUND -->|Oui| FLAT_REUSE{"Master flat existant<br/>de même empreinte ?"}
            FLAT_REUSE -->|Non| STACK_FLATS["Calibrer les flats par leur dark ou bias<br/>Empiler en médiane avec<br/>normalisation multiplicative"]
            STACK_FLATS --> FLAT_OK{"Siril réussi et master flat présent ?"}
            FLAT_OK -->|Non| FAILURE
            FLAT_OK -->|Oui| USE_FLAT["Utiliser le master flat"]
            FLAT_REUSE -->|Oui| USE_FLAT
        end

        HAS_FLATS -->|Non| CONVERT_LIGHTS["Nettoyer process et convertir les lights"]
        USE_FLAT --> CONVERT_LIGHTS
        CONVERT_LIGHTS --> CALIBRATE_LIGHTS["Calibrer les lights avec<br/>les masters disponibles<br/>Conserver le CFA en Drizzle auto ou force<br/>Dématricer en mode off"]
        CALIBRATE_LIGHTS --> LIGHT_OK{"Siril réussi et sorties<br/>calibrées présentes ?"}
        LIGHT_OK -->|Non| FAILURE
        LIGHT_OK -->|Oui| EXPORT["Copier les pp_light_*.fit(s)<br/>Exporter la séquence Siril associée"]
        EXPORT --> CLEANUP["Nettoyer les séquences temporaires<br/>sauf --keep-intermediate"]
        FAILURE --> CLEANUP
        CLEANUP --> NEXT
    end
```

Les échecs de préparation ou de lecture rejoignent aussi la sortie d’échec du
groupe. Sans lights ou sans groupe valide, la sous-session s’arrête avant la
boucle. Quand aucun master dark ne convient à tout le groupe, chaque light
reçoit le meilleur master compatible avec sa température et les lights d’un
même master forment un sous-groupe `<groupe>_D<n>`, calibré séparément ; les
lights sans master compatible restent non calibrés. Sans darkflat compatible,
un master bias calibre les flats ; sans l’un ni l’autre, le groupe échoue.
Le master flat, rangé au niveau de ses flats, est réutilisé tant que son
empreinte est identique, par exemple par une autre session qui partage ces
flats ; sinon il est reconstruit. Avec `--force`, il est reconstruit une fois
par exécution. Le nettoyage protégé par `finally` concerne
les séquences temporaires, sauf `--keep-intermediate`.
Les règles de choix des masters figurent dans [Calibration](CALIBRATION.md).

<a id="diagramme-stacking-lightprocess"></a>

## 3. Sous-traitement de stacking d’une session : sélection des poses

Ce sous-traitement est appelé pour chaque session dans la boucle de
stacking. Il est présenté en trois schémas successifs : sélection, préparation
de l’alignement, puis empilement. Les contrôles de qualité précèdent les
pondérations. Les contrôles supplémentaires après dématriçage ou réalignement
vérifient les transformations, sans recalculer les seuils FWHM, rondeur,
comptage ou profils stellaires.

```mermaid
flowchart TD
    INPUT["FITS calibrés d'une seule session"] --> PRESENT["Écarter les fichiers disparus<br/>Conserver la structure FITS majoritaire"]
    PRESENT --> COUNT{"Nombre d'images compatibles ?"}
    COUNT -->|Aucune| EMPTY["Échec du stack"]
    COUNT -->|Une| ONE["Retourner cette image directement<br/>Sans sélection ni empilement"]
    COUNT -->|Plusieurs| REGISTER["02_registration : liens ou copies et séquence .seq,<br/>détecter les étoiles et aligner par étoiles"]
    REGISTER --> GEOMETRY["03_quality : contrôler les transformations<br/>et lire les mesures des<br/>poses indépendantes"]
    GEOMETRY --> QUALITY["Appliquer les critères de sélection<br/>FWHM, rondeur, nombre d'étoiles"]
    QUALITY --> PROFILES["Mesurer et filtrer les profils stellaires<br/>R80 et allongement cohérent"]
    PROFILES --> WEIGHTS["Calculer les poids des poses retenues<br/>FWHM et rondeur, sans créer de répétitions"]
    WEIGHTS --> DRIZZLE["Analyser le dithering, l'échantillonnage<br/>la couverture et les ressources"]
    DRIZZLE --> DRIZZLE_CHOICE{"Drizzle sélectionné ?"}
    DRIZZLE_CHOICE -->|Non| SKIP["04_drizzle : écrire SKIPPED.txt"]
    DRIZZLE_CHOICE -->|Oui| CAPABILITY["04_drizzle : vérifier la compatibilité Siril<br/>Désactiver Drizzle si elle échoue"]
    SKIP --> DIAGNOSTICS["Écrire le diagnostic Drizzle"]
    CAPABILITY --> DIAGNOSTICS
    DIAGNOSTICS --> RETAINED{"Analyse valide et poses retenues ?"}
    RETAINED -->|Non| FAIL["Échec du stack<br/>et rapport associé"]
    RETAINED -->|Oui| NEXT["Préparer l’alignement<br/>Suite : schéma 4"]
```

<a id="diagramme-preparation-stacking-lightprocess"></a>

## 4. Sous-traitement de stacking : préparation de l’alignement

```mermaid
flowchart TD
    SELECTED["Poses retenues et décision Drizzle"] --> SINGLE{"Une seule pose retenue ?"}
    SINGLE -->|Oui| SINGLE_OUTPUT["Parcours de pose unique<br/>Suite : schéma 5"]
    SINGLE -->|Non| FORCE{"Compatibilité échouée<br/>en mode force ?"}
    FORCE -->|Oui| FAIL["Échec du stack<br/>et rapport associé"]
    FORCE -->|Non| ENABLED{"Drizzle toujours activé ?"}
    ENABLED -->|Oui| OPTIONS["Préparer les paramètres Drizzle<br/>Conserver les transformations<br/>initiales contrôlées"]
    ENABLED -->|Non| DEBAYER["04_debayer_registration, si images CFA :<br/>dématricer, réaligner et contrôler<br/>la nouvelle séquence"]
    DEBAYER --> REALIGN["04_realign, si réalignement robuste activé :<br/>appliquer l'alignement, réaligner<br/>et contrôler les transformations"]
    OPTIONS --> READY["Séquence prête pour l’alignement final<br/>Suite : schéma 5"]
    REALIGN --> READY
```

Le contrôle qui suit le dématriçage ou le réalignement peut ne laisser qu’une
pose. Le traitement quitte alors immédiatement cette branche pour le parcours
de pose unique.

<a id="diagramme-empilement-lightprocess"></a>

## 5. Sous-traitement de stacking : alignement final et empilement

```mermaid
flowchart TD
    READY["Séquence prête pour l’alignement final"] --> ASTRO_ENABLED{"Astrométrie initiale activée ?"}
    ASTRO_ENABLED -->|Oui| ASTRO["Résoudre toutes les poses retenues<br/>avec correction des distorsions SIP<br/>Si échec : repli global par étoiles"]
    ASTRO_ENABLED -->|Non| APPLY["04_applyreg : appliquer l'alignement<br/>aux poses indépendantes<br/>Cadrage commun natif Siril : framing=min"]
    ASTRO --> APPLY
    APPLY --> REPEAT["Créer les répétitions par<br/>liens vers les FITS alignés"]
    REPEAT --> STACK["05_stacking : empiler avec la<br/>méthode et les seuils demandés"]
    STACK --> CROP["Recadrer à la zone couverte<br/>par toutes les poses"]
    CROP --> FINAL_ASTRO["Résoudre l'image finale sans retournement<br/>Conserver l'image en cas d'échec"]
    SINGLE_OUTPUT["Pose unique : publier la pose seule<br/>Dématricer individuellement si CFA<br/>Sans empilement ni pondération"] --> FINAL_ASTRO
    FINAL_ASTRO --> RESULT["FITS final et rapport de stacking<br/>Statuts astrométriques initial et final distincts"]
    RESULT --> RETURN["Retour à la boucle des sessions"]
```

Le repli global restaure toutes les poses sélectionnées et recalcule leur
alignement par étoiles, avec une référence choisie par qualité mesurée. Si cet
alignement ou sa géométrie n’est pas valide, le stack échoue. Si le contrôle du
repli ne laisse qu’une pose, elle suit le parcours de pose unique.

Les échecs d'alignement, les séquences illisibles et l’absence de transformation
admissible interrompent le sous-traitement. Les échecs astrométriques sont
traités par le repli initial ou la conservation du stack final. Le cas d’une seule image renvoie
son chemin sans produire les rapports des étapes non exécutées. Le détail des
commandes et du cadrage est donné dans [Alignement et empilement](STACKING.md).

## Pages de référence

| Étape | Détail |
|---|---|
| Entrées et calibration | [Découverte, groupement, darks, flats et CFA](CALIBRATION.md) |
| Choix des poses | [Sélection des images](../filter/stacking/IMAGE_SELECTION.md) |
| Contrôle des pixels | [Profils stellaires R80 et allongement](../filter/stacking/STELLAR_PROFILE_FILTER.md) |
| Alignement et stacking | [Scripts exécutés et branche standard/Drizzle](STACKING.md) |
| Astrométrie et repli | [Distorsions, référence de qualité et résolution finale](../filter/stacking/ASTROMETRY.md) |
| Décision Drizzle | [Conditions, ressources et paramètres](../filter/stacking/DRIZZLE_SPECIFICATION.md) |
| Sorties et relance | [Fichiers, cache, journaux et options de reprise](OUTPUTS.md) |
| Assemblage de champs | [Mosaïque optionnelle](../MOSAIC.md) |
| Séquences | [Images, mesures, transformations et écritures](../reference/SIRIL_SEQUENCE.md) |

## Après le stacking ou la mosaïque

Le script autonome [postProcess](../../postProcess/README.md) peut ensuite
traiter le FITS produit : correction du gradient, étalonnage photométrique,
comparaison des chaînes de restauration, puis rendu AutoGHS facultatif.
Sans comparaison de chaînes, la déconvolution précède le débruitage.
