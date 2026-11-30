# Astrométrie des poses sélectionnées et du stack final

[Stacking](README.md) › Astrométrie

Étape du processus : [01 — calibration](../../../../process/01_calibration.md).

## 1. Rôle et ordre des opérations

`StackAstrometryProcessor` (`lib/stack_astrometry.py`) sépare la sélection par
qualité de la résolution du ciel. Une pose de qualité suffisante n'est pas
rejetée uniquement parce que son astrométrie échoue.

L'ordre du stack de session est le suivant :

1. Détection et alignement initial par étoiles sur les FITS compatibles.
2. Sélection géométrique, FWHM, rondeur, nombre d'étoiles et profils stellaires.
3. Analyse Drizzle ; éventuels dématriçage et réalignement robuste de la branche
   standard, avec leurs contrôles géométriques existants.
4. Tentative d'alignement astrométrique sur **toutes les poses encore retenues**,
   avant l'application finale des transformations.
5. Application de l'alignement retenu, pondérations puis empilement.
6. Nouvelle résolution du FITS empilé, pour les étapes suivantes.

Une entrée unique est toujours retournée directement par le processeur de
session : elle ne passe pas par ce parcours d'empilement.
Lorsqu'une seule pose survit aux contrôles d'un ensemble de plusieurs images,
le [passage direct](SINGLE_EXPOSURE.md) publie cette pose sans nouvelle étape
de séquence ni empilement, puis tente uniquement sa résolution finale.

`enable_stack_platesolve` vaut `True` par défaut. `--stack-platesolve` et
`--no-stack-platesolve` commandent uniquement l'essai **avant** empilement,
avec la priorité CLI > JSON > défaut. La résolution finale est tentée dans
les deux cas. `--align-transform` conserve son défaut `affine` pour les
alignements par étoiles ; il ne limite pas le modèle SIP astrométrique.

## 2. Essai complet et correction des distorsions

Le moteur compacte la séquence en conservant les numéros des poses retenues,
leurs mesures et les fichiers FITS individuels. Il copie physiquement ces
seuls FITS dans `05_stacking/initial_astrometry/`. Les sources calibrées ne
sont jamais modifiées, même si Siril réécrit des images pendant un échec.

La référence est classée par FWHM croissante (pixels), puis rondeur
décroissante, nombre d'étoiles décroissant et numéro de fichier. Ces mesures
viennent de la séquence contrôlée avant l'essai. `setref` reçoit la position
dans cette séquence compacte, à partir de 1, et non le numéro du fichier.

Le lot comprend `setref`, puis :

```text
seqplatesolve <séquence> -force -nocache -order=3 -disto=<chemin-de-travail>/ps_distortion
```

L'essai est retenu uniquement si Siril réussit, si la séquence contient
exactement les poses attendues toutes incluses, si chaque FITS a un WCS céleste
inversible au centre et des coefficients SIP, et si la séquence déclare la
correction des distorsions. Un contrôle géométrique des transformations
relatives complète cette vérification. Une inversion commune vers le repère
céleste n'est pas assimilée à une image retournée relativement aux autres.

La séquence astrométrique et ses FITS sont alors publiés dans `05_stacking/`.
Ses matrices et métadonnées de distorsion sont conservées jusqu'à `seqapplyreg`,
y compris avec Drizzle : aucun `register` affine ne les remplace après succès.
La correction SIP et la projection sont composées par Siril lors de cette
application, sans ajouter un rééchantillonnage séparé de correction optique.
Voir [les distorsions dans Siril](https://siril.readthedocs.io/en/stable/preprocessing/registration.html#distortions).
Le cadrage `-framing=min` ne tient pas compte de cette correction : les bords
vides qu'elle laisse sont retirés après l'empilement par le
[recadrage à la zone couverte](COVERAGE_CROP.md).

## 3. Repli global en cas d'échec

Une erreur de commande, une résolution partielle ou une solution invalide
annule **tout** l'essai astrométrique. Le moteur restaure les copies des FITS
et la séquence précédant cet essai, puis recalcule :

```text
register <séquence> -2pass -selected -transf=<transformation>
```

Aucune pose rejetée auparavant n'est réintroduite. Toutes les poses retenues
sont proposées au nouvel alignement ; Siril peut encore exclure une pose qu'il
ne parvient pas à aligner. Les seuils de qualité ne sont pas recalculés.

Après ce recalcul, les homographies stellaires sont exprimées dans le repère
de la référence choisie par qualité : `H'i = inverse(Href) × Hi`. Cette
composition ne modifie aucun pixel. Les métadonnées SIP de l'essai échoué
sont supprimées de la séquence, puis le contrôle géométrique habituel est
appliqué. Un échec du repli reste fatal : un empilement sans alignement valide
n'est pas annoncé comme réussi. C'est le cas lorsque le repli exclut la pose de
référence : une `ValueError` (« La référence de qualité ne peut pas être
alignée ») arrête l'empilement, et l'audit `initial_astrometry.json` contient
`status="failed"` et `error`, sans champ de repli. Le rapport de stack reprend
cet audit et ajoute `alignment_error`.

## 4. Résolution finale, rapports et encart

Après empilement, le moteur exécute `load`, `platesolve -force -noflip` et
`save` vers un candidat distinct. Le WCS est vérifié avant de remplacer le
FITS empilé. `-noflip` conserve son orientation. En cas d'échec, le stack
existant est conservé et l'erreur est journalisée ; les traitements suivants
peuvent avoir leurs propres exigences de WCS et tentatives de résolution.

Le rapport voisin `<stack>.drizzle.json` contient deux états indépendants :

- `initial_astrometry` : `completed`, `disabled`, `skipped`, ou `failed` avec
  `fallback="star_registration"` et `fallback_status="completed"` après repli ;
  `skipped` (`reason="single_exposure"`) signale une pose unique publiée avant
  tout essai ; un statut déjà établi est conservé ;
- `final_astrometry` : `completed` ou `failed`, indépendamment du premier état.

Les audits `initial_astrometry.json` et `final_astrometry.json` sont dans
`05_stacking/`. Chaque sous-répertoire d'essai conserve ses commandes JSON et
journaux Siril. Le statut initial d'échec n'est jamais effacé par une réussite
finale. L'[encart annoté](../../../postProcess/annotations.md) affiche alors
« Résolution astrométrique initiale : échec — alignement par étoiles » et
identifie le panneau concerné pour une mosaïque.

## 5. Vérifications et limites

Les tests `test_stack_astrometry.py` couvrent réussite, échec total, retour
False, échec partiel, géométrie invalide, restauration des fichiers et des
inclusions, numéros non contigus, choix de référence, repli fatal et conservation
du stack lors d'un échec final. Les tests de sélection/annotation vérifient
l'ordre des étapes et la persistance de l'avertissement.

```bash
.venv/bin/python -m pytest -q tests/test_stack_astrometry.py tests/test_drizzle.py tests/test_lightprocessor_calibration.py tests/test_stacking_annotation.py tests/test_final_annotation.py
SIRIL_API_INTEGRATION=1 .venv/bin/python -m pytest -q tests/test_siril_api_integration.py
```

Le second scénario utilise des étoiles synthétiques sans coordonnées célestes,
pour vérifier avec Siril le repli et l'échec final non bloquant. Le test de
succès astrométrique réel nécessite deux poses fournies dans la variable
`SIRIL_ASTROMETRY_IMAGES`, sous forme d'une liste JSON de deux chemins FITS.
Elles sont copiées dans un répertoire temporaire et leurs empreintes contrôlées
après traitement. Les catalogues et métadonnées nécessaires doivent être
disponibles dans Siril.

Un essai sur deux copies CFA de M101 avec Siril 1.4.5 a vérifié la résolution
complète, les métadonnées de distorsion et `seqapplyreg`. Un autre essai sur
leurs copies dématricées a vérifié le repli global, la conservation des deux
poses, puis une résolution réussie du stack final. Ces essais ne quantifient
pas un gain de qualité, et ne valident pas tous les champs ou toutes les
optiques. Le cas de succès avec CFA Drizzle reste couvert par simulation du
parcours, sans mesure réelle de qualité finale.

Les copies de sécurité nécessitent temporairement l'espace disque des seules
poses retenues. Un WCS inversible et une géométrie cohérente ne prouvent pas
à eux seuls que la correction améliore les profils stellaires : aucun gain
de netteté n'est promis.
