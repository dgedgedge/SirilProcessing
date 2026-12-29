# Arborescence numérotée des sorties

[lightProcess](README.md) › [Sorties et reprise](treatments/OUTPUTS.md)

Place dans le traitement : [processus en sept étapes](../../process/README.md).

## 1. Racine d'un objet

Une exécution traite un objet : un seul répertoire d'entrée, qui contient une
ou plusieurs sessions, ou au moins deux panneaux avec `--mosaic` (voir
[la structure d'entrée](SESSIONS.md)). Le nom de l'objet est celui du
répertoire fourni, ou la valeur de [`--output-name`](OPTIONS.md#nom-de-sortie).

Si les sessions déclarent des [filtres multibandes](MULTIBAND_FILTERS.md)
différents, chaque groupe de même filtre est un objet distinct, avec sa propre
racine : `<output>/<objet>_<filtre>/` ou `<output>/<objet>_sans-filtre/`, et
de même sous `--work-dir`. Chaque racine reçoit ses masters de niveau, son
stack et son rendu. Avec un seul filtre, ou aucun, le nom est inchangé.

La racine est `<output>/<objet>/`. Si `--output` désigne déjà un dossier portant
le nom de l'objet, le nom n'est pas ajouté une seconde fois. Les sept dossiers
de premier niveau sont fixes, sans préfixe d'objet répété :

L'ordre du post-traitement est photométrie `03`, correction optique
Aberration Remover `04`, restauration `05`, AutoGHS `06`, puis couleur et
publication `07`. Les anciens dossiers ne sont pas renommés automatiquement :
un calcul en cours doit conserver ses chemins. La lecture explicite d'un
ancien `06_color/postprocess.json` reconnaît son plan historique ; les nouvelles
exécutions écrivent `07_color/postprocess.json`.

```text
M31/
  index.html                      # accueil des résultats, images finales et exports
  01_calibration/
    calibration.json
    calibration.txt
    master_dark/                  # masters compilés depuis dark/ de l'objet
    master_bias/                  # idem depuis bias/
    master_flat/                  # master flats des flats de l'objet, avec empreinte .json
    nord/                         # panneau, du nom de son répertoire
      source.json                 # répertoire d'entrée de ce panneau
      calibration.json
      master_dark/                # masters du panneau, s'il a des dossiers de calibration
      01_session/<session>/
        master_dark/              # masters de la session, de même
        <session>_<groupe>_calibrated/pp_*.fits
      stack_combined.fits
      stack_combined.drizzle.json
    sud/
      ...
  02_mosaic/
    image.fits                    # relais linéaire commun
    image_uncropped.fits          # mosaïque avant recadrage
    mosaic.json
    mosaic.txt
    lightprocess_final_images.json
  03_photometrie/
    01_gradient/gradient.json
    photometry.json
    02_photometrie/                # scripts et journaux, sans niveau 001
  04_aberration_remover/           # après photométrie, avant restauration
    aberration.json
    aberration_work/              # catalogues, journaux et candidat optique
  05_restoration/
    restoration.json
    restoration_summary.txt       # toutes les vérifications et le classement
    00_mask_origine/
      common_masks.fits         # entrée des premiers traitements
      common_masks.png
    01_denoise_graxpert/         # exemple ; ordre selon les moteurs essayés
      01_denoise_graxpert.json
      01_denoise_graxpert.fits
      01_denoise_graxpert_masks.fits # si ce résultat sert d’entrée ensuite
      01_denoise_graxpert_masks.png
      verifications_locales.txt
      verification_finale/
        verifications.txt
        verification.json
        ...                     # catalogues, scripts et journaux finaux
      ...                       # scripts, candidats et résultat de cet essai
    02_denoise_graxpert_then_sharpen_richardson_lucy/  # exemple d’essai enchaîné
  06_autoghs/
    autoghs.json
    00_normalisation/
    01_separation/
    03_ghs_stars/
      stars.json
      histogram_trials/
    03_ghs_starless/
      starless.json
      histogram_trials/
    04_recomposition/
    03_star_field/                # champ stellaire, à la place de 03_ghs_* et 04
    render.fits                   # rendu GHS conservé avec la passe couleur
  07_color/
    color.json
    annotation.json
    postprocess.json              # synthèse globale des post-traitements
    postprocess_resume.json
    postprocess.log
  M31.fits                        # résultat final publié
  M31.jpg                         # si un rendu JPEG a été produit
  M31_annotated.png               # si l'annotation a pu être effectuée
```

Les rapports d’étapes et la synthèse globale ont une synthèse `.txt` voisine ;
les audits techniques internes peuvent rester uniquement en JSON. Les moteurs créent
leurs sous-répertoires de travail dans l'étape correspondante. Les quatre
sous-étapes AutoGHS sont directement dans `06_autoghs/`, sans enveloppe
`autoghs_work/`. Les dossiers des étapes désactivées
peuvent rester vides. Le JPEG et le PNG dépendent des étapes actives et de
leurs prérequis ; ils ne sont pas inventés lorsqu'aucun rendu n'est disponible.

Les dossiers `master_dark/`, `master_bias/` et `master_flat/` n'existent qu'aux
niveaux qui ont les dossiers de calibration correspondants ; leur contenu et
l'ordre de recherche sont décrits dans
[la calibration par niveau](SESSIONS.md#calibration-par-niveau).

## 2. Panneaux et sessions

Chaque panneau est rangé sous `01_calibration/<panneau>/`, du nom de son
répertoire d'entrée. Son identité est conservée dans `source.json`, créé avant
la calibration : si ce fichier désigne un autre répertoire d'entrée (panneau
de même nom venu d'ailleurs, ou champ simple dont la source a changé), la
commande est refusée et demande `--purge-target`. Les noms réservés aux
dossiers de niveau (`master_dark`, `dark_process`, `master_flat`,
`flat_process`, `master_bias`, `bias_process`) sont refusés comme noms de
panneaux. Un ancien panneau absent du répertoire d'entrée reste sur disque
mais ne contribue pas à la nouvelle mosaïque ; c'est aussi le cas des anciens
dossiers numérotés `part_01`, `part_02`…, que `--purge-target` supprime avec le
reste de l'objet. Le rapport global `01_calibration/calibration.json` référence
uniquement les panneaux de cette exécution, leurs sessions, sorties et
statistiques WCS.

Chaque panneau produit au plus un stack. Avec un filtre multibande étroit,
ce stack est un composite HOO, accompagné de deux couches monochromes
`stack_combined_<composante>.fits` ; seul le composite est transmis à la
mosaïque et au post-traitement (voir [l’extraction R/GB](filter/stacking/RGB_EXTRACTION.md#6-produits)). Les sessions calibrées restent sous
son dossier `01_session/<session>/` ; une session unique porte le nom du
répertoire qui contient `light/`. Une entrée avec une seule pose peut être
transmise sans empilement supplémentaire ; elle est néanmoins copiée dans
le relais commun lorsqu'il s'agit du résultat final hors mosaïque.

## 3. Un champ sans mosaïque

Pour M33, les calibrations et le stack sont directement sous
`M33/01_calibration/`, sans dossier de panneau. Le dossier `02_mosaic` existe aussi :
`image.fits` est une **copie indépendante** du produit calibré/empilé, avec
ses pixels, en-tête et date conservés. `mosaic.json` indique `assembled=false`
et référence explicitement la source. Aucun assemblage n'est exécuté.

Le passage vers la photométrie est ainsi toujours `02_mosaic/image.fits`.
L'annotation retrouve les comptes de poses dans le rapport du stack d'origine ;
la copie ne transforme pas des répétitions de pondération en nouvelles poses.
Une pose unique sans rapport de stack garde des comptes inconnus.

```bash
./bin/lightProcess.sh /donnees/M33 --output /resultats --work-dir /travail
```

Pour une mosaïque :

```bash
./bin/lightProcess.sh /donnees/M31 --mosaic --output /resultats --work-dir /travail
```

Ces commandes requièrent les [acquisitions](SESSIONS.md) et dépendances réelles.
Les parcours et les chemins sont vérifiés par les tests avec moteurs simulés.

## 4. Travail, reprises et compatibilité

Les temporaires de calibration et de stacking suivent le même regroupement
sous `<work-dir>/<objet>/01_calibration/`, avec les mêmes panneaux. Les sessions sont sous `01_session/`,
et les journaux de création des masters dans les dossiers `dark_process/`,
`bias_process/` et `flat_process/` de chaque niveau. Les étapes du stack sont directement
au même niveau : `02_registration/`, `03_quality/`,
`04_drizzle/` et `05_stacking/`, avec `stacking.log` à leur racine. Les calculs de mosaïque,
leurs gradients et leurs fichiers Siril sont sous le dossier de sortie
`02_mosaic`, conformément au relais visible. `--output` est donc respecté aussi
en mosaïque. `--keep-intermediate` conserve ses règles de nettoyage.

La photométrie inclut la correction initiale de gradient dans son sous-dossier
`01_gradient/`. Si la comparaison de chaînes de restauration est désactivée,
les moteurs sont rangés sous `05_restoration/01_deconvolution/` et
`05_restoration/02_denoise/`. La comparaison complète utilise
`05_restoration/`, avec un dossier direct par opération, sans
suffixe `_work` ni niveau `001` ; voir les [chaînes de restauration](../postProcess/quality.md).

`--autoghs-only` et `--color-only` retrouvent le relais avec le manifeste situé
sous `02_mosaic`, puis les rapports et snapshots sous `07_color`. La reprise
couleur conserve les couches GHS sous `06_autoghs`. La mesure, l'ordre et les
paramètres scientifiques des traitements ne changent pas avec cette organisation.
Un appel à `postProcess` sur ce relais reconnaît l'arborescence ; il en est de
même si son répertoire de sortie explicite désigne cette racine numérotée.
Les appels autonomes avec d'autres entrées/sorties gardent leur convention
historique, ainsi que les appels directs à l'API sans contexte numéroté.

Les anciennes sorties ne sont ni déplacées ni réécrites automatiquement.
Les manifestes et rapports historiques explicites restent reconnus en reprise.
Un nouveau traitement complet écrit la nouvelle arborescence et ne réutilise
pas implicitement une calibration trouvée dans une ancienne organisation.
Les reprises vérifient toujours les mêmes sources et le même mode d'assemblage.
Changer la source d'un champ simple sous la même racine est refusé tant que
l'identité précédente subsiste ; une purge explicite permet un nouveau départ.

`--purge-target` porte sur les racines de cet objet, sortie et travail, et refuse
une racine qui recouvre les données d'entrée. En `--dry-run`, aucune purge ni
étape de calcul n'est exécutée ; des journaux de simulation peuvent être créés.

## 5. Bibliothèques et vérifications

`OutputLayout` (`lib.output_layout`) calcule les chemins, conserve les identités
de panneaux et réalise la copie du relais ; il ne lance aucun moteur d'image.
`LightProcessor` reçoit explicitement les répertoires de calibration et
`PostProcessingProcessor` dirige ses moteurs vers leurs rapports d'étapes.
`PostProcessResume` lit les manifestes et `StackingAnnotation` suit la provenance
du relais pour conserver les comptes de poses et de panneaux.

Les tests vérifient copies physiques et en-têtes, absence de mutation des
sources, reprises GHS/couleur, étapes alternatives, synthèses localisées, noms
génériques, panneaux nommés d'après leur répertoire, noms réservés et structure
d'entrée imposée. Ces tests ne remplacent pas une nouvelle exécution avec Siril
sur une mosaïque réelle.

Chaque niveau dispose d’un `index.html` avec audits et aperçus JPEG/PNG.
Voir les [index HTML et leur régénération](html-reports.md).
