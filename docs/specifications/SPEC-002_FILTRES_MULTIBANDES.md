# SPEC-002 — Adaptation du dématriçage aux filtres multibandes

[Spécifications](README.md)

| Rubrique | Valeur |
|---|---|
| Identifiant | SPEC-002 |
| Statut | En cours de mise en œuvre : code et tests ciblés faits ; profil `ha-oiii` validé sur données réelles avec l’Optolong L-eXtreme (composition version 8, décision du 17/12/2026) ; autres profils activés sans essai réel |
| Destinataires | Développeurs et agents de développement |
| Périmètre | Déclaration du filtre, catalogue, regroupement des sessions, reconstruction CFA, empilement et photométrie des caméras couleur avec filtre multibande |
| Exigences | `SPEC-FIL-001` à `SPEC-FIL-009` (préfixe propre à cette spécification, cité par le code) |
| Comportement actuel | [Filtres multibandes](../scripts/lightProcess/MULTIBAND_FILTERS.md), [extraction R/GB](../scripts/lightProcess/filter/stacking/RGB_EXTRACTION.md), [photométrie du composite](../scripts/postProcess/photometry.md#composite-rgb-des-filtres-etroits) |

<a id="etat-de-mise-en-oeuvre"></a>

## État de mise en œuvre

Les exigences sont implémentées dans
[`lib/multiband_filters.py`](../../lib/multiband_filters.py) et son catalogue
[`lib/multiband_filters.json`](../../lib/multiband_filters.json) (catalogue,
résolution, groupes, réglages du stack),
[`bin/lightProcess.py`](../../bin/lightProcess.py) (options, résolution avant
calcul, un traitement par groupe), [`lib/drizzle.py`](../../lib/drizzle.py)
(branche d’extraction de `run_stack`),
[`lib/narrowband_extraction.py`](../../lib/narrowband_extraction.py)
(composition, réalignement, couches, neutralisation du fond),
[`lib/light_calibration.py`](../../lib/light_calibration.py) et
[`lib/lightprocessor.py`](../../lib/lightprocessor.py) (CFA conservé),
[`lib/postprocess.py`](../../lib/postprocess.py) (photométrie du composite).

### Exigences et adaptations retenues

- **SPEC-FIL-001 à SPEC-FIL-003 :** `--filter` et `filter.txt` sont pris en charge. Les
  niveaux de déclaration sont ceux de la structure d’entrée : session, panneau
  (mosaïque), objet ; la « session parente » de SPEC-FIL-002 et SPEC-FIL-003 est le
  panneau ou l’objet. `--filter` s’applique à toutes les sessions et ne doit
  contredire, pour aucune session, la déclaration la plus proche. Le mot-clé FITS `FILTER` des poses n’est pas
  lu, ni pour sélectionner ni pour vérifier.
- **SPEC-FIL-004 :** catalogue JSON de douze références Optolong, Askar et Antlia,
  six profils partagés. Les bandes non publiées ou discordantes valent `null`
  et ne sont pas affichées.
- **SPEC-FIL-005 :** `--list-filters` est autonome et termine avec le code 0.
- **SPEC-FIL-006 :** les profils `ha-oiii`, `sii-oiii`, `ha-oiii-hbeta` et
  `ha-sii-oiii` passent par l’extraction R/GB : `seqextract_HaOIII` de Siril
  (vérifiée dans Siril 1.4.5), sans ses options `-resample`, puis composition
  en Python. La composante bleu-verte est tirée des seuls photosites G
  (voir [Validation](#validation)). `sii-hbeta` reste désactivé (traitement RGB historique, limitation
  journalisée) ; `broadband-rgb` garde le traitement RGB. Aucun coefficient
  propre au capteur ou au filtre n’est appliqué.
- **SPEC-FIL-007 :** le CFA est conservé jusqu’à l’empilement (calibration sans
  `-debayer`). Les deux composantes d’une pose sont composées en une image à
  trois plans (R = rouge, G = B = bleu-vert) : alignement, sélection et
  empilement existants s’appliquent sans changement et les gardent
  co-alignées. Si la décision Drizzle l’admet, la composante rouge est
  empilée par Drizzle ×2 depuis la grille de ses photosites ; sinon elle est
  suréchantillonnée par spline cubique. Le produit est un composite HOO, qui
  suit la chaîne, et deux couches monochromes nommées d’après le profil ; les
  mélanges sont signalés. SPCC/PCC est remplacé par une neutralisation du fond
  par décalage, sans gain. Les critères de choix des darks et des flats sont
  inchangés.
- **SPEC-FIL-008 :** les sessions de filtres différents, ou sans filtre, ne sont
  jamais empilées ensemble : chaque groupe est traité comme un objet distinct,
  sous `<objet>_<filtre>` ou `<objet>_sans-filtre` (nom inchangé pour un seul
  groupe). En mosaïque, chaque groupe doit couvrir au moins deux panneaux.
- **SPEC-FIL-009 :** le journal indique filtre, source, profil, stratégie et
  limitations. Le filtre, le profil, la stratégie, les composantes et la
  version de la composition entrent dans les réglages mémorisés du stack : les
  changer reconstruit le stack. Le rapport du stack décrit l’extraction
  (`rgb_extraction`), le rapport photométrique la neutralisation.

### Décalage entre composantes et compensation

Un premier essai réel, avec `-resample=ha`, décalait la composante rouge
jusqu’à environ 1,1 px par rapport à la bleu-verte (0,5 px sur un des
panneaux). Deux causes ont été établies :

1. **Extraction :** les options `-resample` de Siril décalent les composantes
   (un demi-pixel pour le rouge selon `ROWORDER`, environ 0,44 px pour le
   bleu-vert selon le mélange G/B). L’extraction est faite sans
   rééchantillonnage et les photosites R sont recalés d’après `BAYERPAT`,
   `XBAYROFF`, `YBAYROFF`, `ROWORDER` et la parité de la hauteur. Un `ROWORDER`
   absent, cas des poses calibrées, est traité comme `TOP-DOWN`, comme le fait
   Siril. Écart résiduel sur des sorties Siril synthétiques : au plus 0,012 px.
2. **Ciel :** sur les poses brutes, les étoiles du plan rouge sont décalées
   d’environ (0,56 ; −0,08) px (ligne, colonne) par rapport au vert, de façon
   constante sur deux nuits : décalage physique, attribué à la dispersion
   atmosphérique sans que cette cause soit démontrée. Par décision de
   l’utilisateur, le plan rouge est réaligné sur le bleu-vert après
   l’empilement, par la médiane des décalages des étoiles et une translation
   sous-pixel ; la mesure et la translation figurent dans le rapport et les
   en-têtes (`RALIGN_Y`, `RALIGN_X`).

### Validation

Critères fixés avant l’essai, par panneau, sur les stacks linéaires, en
comparaison du traitement RGB historique : (1) décalage des étoiles entre
couches inférieur à 0,3 px ; (2) FWHM médiane de la couche rouge au plus 15 %
au-dessus du plan R du RGB ; (3) rondeur médiane dégradée d’au plus 0,05 ;
(4) bruit du fond et rapport signal/bruit ; (5) structures faibles ;
(6) absence de motif CFA 2×2 ; (7) chaîne complète produite, sans SPCC, avec
fond neutralisé et rapport. Le profil n’est déclaré validé que si 1, 2, 3, 6
et 7 passent.

Le critère 6 est précisé ainsi, avant sa mesure, car son premier énoncé n’avait
pas de seuil. Chaque couche est mesurée sur son fond : étoiles et structures
masquées, fond lissé soustrait. On mesure l’amplitude des trois composantes de
période 2 px (alternance en colonnes, en lignes, en damier), ainsi que son
incertitude, tirée de la dispersion entre tuiles de l’image. Le critère passe si,
pour chaque composante :

- (a) l’amplitude reste inférieure à 2 % de l’écart-type du bruit par pixel du
  fond ;
- (b) elle ne dépasse pas celle du plan correspondant du RGB historique (R pour
  la couche rouge, G pour la couche bleu-verte) de plus de deux fois
  l’incertitude combinée des deux mesures.

L’écart de variance du bruit entre les quatre positions de la cellule 2×2 est
rapporté, sans seuil.

Essai : profil `ha-oiii`, Optolong L-eXtreme, mosaïque de quatre panneaux,
17 poses par panneau, Drizzle refusé par la décision automatique. Critères 1
à 3 et 6 mesurés sur les stacks de la composition version 8, critère 7 sur une
chaîne complète en version 8 ; les mesures antérieures sont rappelées entre
parenthèses :

| Critère | Résultat |
|---|---|
| 1. Décalage Ha − OIII | version 8 : après réalignement, longueur du décalage au plus 0,062 px, plus grande composante au plus 0,053 px (195 à 231 étoiles par panneau) ; avant réalignement, de 0,12 à 0,60 px selon le panneau (version 4, même mesure : longueur au plus 0,075 px) |
| 2. FWHM Ha / R du RGB | version 8 : de −0,3 % à +0,8 % (version 4 : −0,3 % à +0,9 %) |
| 3. Rondeur | version 8 : dégradation au plus 0,011 (version 4 : écart au plus 0,013) |
| 6. Motif 2×2 | version 8 : Ha et OIII passent (a) et (b) sur les quatre panneaux. Ha : au plus 0,09 % du bruit. OIII : composantes en colonnes et en lignes au plus 0,23 % du bruit, comme le plan G ; composante en damier au plus 0,45 ± 0,20 %, juste sous la limite (b) sur un panneau (excès 0,42 pour une limite de 0,43). Versions 4 à 7 : (b) échouait pour OIII sur un ou deux panneaux, jusqu'à 1,8 % du bruit |
| 7. Chaîne complète | obtenue en version 8, deux fois : mosaïque des quatre panneaux et rendu final, plan rouge réaligné sur chaque panneau, SPCC/PCC non appliqué, fond neutralisé, rapport `rgb_extraction` |

Le critère 1 est mesuré sur les mêmes stacks que ceux qui servent au
réalignement, avec une détection d’étoiles indépendante : il vérifie la
correction mais n’est pas une validation indépendante du co-alignement. Les
critères 4 et 5 ne sont pas encore évalués.

Le critère 6 a été mesuré après avoir été précisé. Jusqu'à la version 7,
OIII échouait sur le panneau dont les poses ont le moins de positions
sous-pixel distinctes (3 décalages, 56 % des cases occupées, contre 88 à
100 % ailleurs). Sa composante en colonnes suivait le signal : environ 0,7 %
du signal OIII local, dans la nébuleuse. Cause établie sur des poses
synthétiques passées dans Siril 1.4.5 : `seqextract_HaOIII` ramène les
photosites B sur les G par leur niveau et leur dispersion, et cette
dispersion est surtout du bruit. La réponse des B au signal reste donc
différente : rapport B/G d'environ 0,66 sur les quatre panneaux, variable de
0,657 à 0,682 selon la région. Deux corrections par un rapport unique ont été
essayées. La version 6 ramenait la réponse des B à celle des G, et la
version 7 égalisait en plus leur bruit. Elles supprimaient la dépendance au
signal, mais laissaient sur le fond un motif régional de 1,6 à 1,8 % du bruit
sur le panneau le moins décalé.

La version 8 ne garde que les photosites G : les sites B et R prennent la
moyenne de leurs quatre voisins directs, tous des G. Elle ne dépend plus
d'aucun rapport. Comparée à la version 7, sur les mêmes poses :

- l'écart de variance du bruit entre les quatre positions de la cellule passe
  de 10,9 % à 1,2 % sur le panneau le moins décalé ;
- la FWHM médiane des étoiles OIII est inchangée (2,76 à 2,99 px selon
  l'estimation qui fixe les blocs du critère 6 ; la mesure par étoile du
  critère 2 donne 3,9 à 4,5 px en version 8) ;
- le rapport entre le centile 99 du signal et le bruit est inchangé au
  dixième près.

La composante en damier, juste sous la limite sur un panneau, est attribuée
au lissage des structures fines par l'interpolation bilinéaire, sans que
cette cause soit démontrée.

Les critères 1, 2, 3, 6 et 7 sont satisfaits en version 8. Les deux chaînes
complètes se sont terminées sans erreur, avec des restaurations identiques à
l'arrondi près. La médiane du rendu AutoGHS vaut pourtant 0,017 dans l'une et
0,078 dans l'autre : cet écart vient de l'instabilité de l'étirement, pas de la
composition. Après examen visuel du rendu, l'utilisateur a déclaré le profil
`ha-oiii` validé avec l'Optolong L-eXtreme le 17/12/2026 ; la fiche du filtre
dans le catalogue le mentionne (`--list-filters`). Les autres filtres du même
profil n'ont pas été essayés.

### Écarts avec le comportement attendu

- **Profils non essayés :** `sii-oiii`, `ha-oiii-hbeta` et `ha-sii-oiii` sont
  activés sans essai sur données réelles ni comparaison au RGB historique ;
  `ha-oiii` n’a été essayé qu’avec l’Optolong L-eXtreme. `--list-filters`
  n’affiche pas cet état.
- **Drizzle :** la branche Drizzle ×2 de l’extraction n’a pas été exercée sur
  données réelles (Drizzle refusé dans l’essai). Son échelle est imposée à 2 ;
  une autre valeur de `--drizzle-scale` est ignorée avec un avertissement.
- **Flats (SPEC-FIL-007) :** leur filtre n’est pas comparé à celui des lights ;
  `-equalize_cfa` reste appliqué et son effet sur le rapport entre composantes
  n’a pas été mesuré.
- **Traçabilité (SPEC-FIL-009) :** la source de la déclaration est seulement dans le
  journal ; les rapports de calibration ne mentionnent pas le filtre.
- **Groupes (SPEC-FIL-008) :** les masters de l’objet et des panneaux sont recompilés
  dans l’arborescence de chaque groupe.
- **Tests (section 4) :** catalogue, alias, rejets, héritage, conflits,
  comportement sans filtre, groupes, recalage des photosites, composition
  (dont la composante bleu-verte tirée des seuls G sur une sortie Siril simulée),
  réalignement, couches et neutralisation ont des tests ciblés, ainsi que la
  branche d’extraction de `run_stack` (avec et sans Drizzle, échelle Drizzle
  imposée, refus des poses non CFA, d’une pose unique et échecs de Siril) et
  la mesure du décalage pour des FWHM de 4, 10 et 14 px. L’invalidation du stack au changement de profil et
  `_neutralize_composite` dans la photométrie n’ont pas de test automatique.

## 1. Objectif

Adapter le traitement des acquisitions réalisées avec une caméra couleur à matrice de Bayer (OSC) lorsqu'un filtre multibande est utilisé, afin d'exploiter au mieux le signal enregistré par les différents photosites.

L'évolution doit s'intégrer à la chaîne de traitement existante de SirilProcessing, notamment à la gestion des sessions et sous-sessions, à la calibration, au dématriçage, au CFA Drizzle et à l'empilement.

Le périmètre est limité aux filtres multibandes. En l'absence de filtre déclaré, le comportement actuel doit rester inchangé.

## 2. Exigences fonctionnelles

### SPEC-FIL-001 — Déclaration du filtre en ligne de commande

Ajouter une option permettant de spécifier le filtre utilisé lors des acquisitions :

```bash
--filter <identifiant_du_filtre>
```

Cette option doit être disponible pour le traitement d'une session simple comme pour celui de plusieurs sous-sessions. La déclaration doit utiliser un identifiant ou un alias reconnu dans le catalogue des filtres.

**Rationale :** permettre à l'utilisateur de sélectionner explicitement le profil de traitement sans modifier ses fichiers d'acquisition.

### SPEC-FIL-002 — Déclaration du filtre dans les répertoires d'acquisition

Permettre de déclarer le filtre utilisé au moyen d'un fichier texte `filter.txt`, contenant un seul nom ou identifiant de filtre, par exemple :

```text
optolong-l-extreme
```

Le fichier doit pouvoir être placé :

- à la racine d'une session simple ;
- à la racine d'une session regroupant plusieurs sous-sessions, auquel cas il définit le filtre commun par défaut ;
- à la racine de chaque sous-session, pour préciser le filtre effectivement utilisé lors de celle-ci.

Exemple de session multiple :

```text
Session/
├── filter.txt
├── SousSession_1/
│   └── ...
└── SousSession_2/
    ├── filter.txt
    └── ...
```

Les conventions existantes de découverte des sessions et sous-sessions doivent être conservées.

**Rationale :** le filtre est une caractéristique des acquisitions et doit pouvoir être conservé avec elles pour permettre un retraitement reproductible.

### SPEC-FIL-003 — Résolution et validation du filtre

Pour chaque sous-session (ou session simple), résoudre le filtre selon l'ordre suivant :

1. Option explicite `--filter`.
2. Fichier `filter.txt` local à la sous-session.
3. Fichier `filter.txt` de la session parente.
4. Aucun filtre déclaré : traitement historique.

Une déclaration locale peut remplacer le filtre hérité de la session parente. Si l'option globale `--filter` contredit une déclaration applicable à une sous-session, arrêter le traitement en indiquant le conflit et sa localisation, afin d'éviter l'application accidentelle d'un mauvais profil.

Un identifiant inconnu, un fichier vide ou contenant plusieurs valeurs doit provoquer une erreur explicite avant les traitements coûteux. L'absence de fichier ne constitue pas une erreur.

Si le logiciel exploite déjà le mot-clé FITS `FILTER`, celui-ci peut servir à vérifier la cohérence des déclarations ; ne pas introduire de sélection automatique implicite par les métadonnées FITS dans cette première évolution.

**Rationale :** garantir un traitement déterministe et éviter les erreurs silencieuses, notamment lors des acquisitions réalisées avec plusieurs filtres.

### SPEC-FIL-004 — Catalogue des filtres multibandes

Mettre en place un catalogue extensible, de préférence sous forme d'un fichier de données indépendant du code de traitement, suivant les conventions du projet.

Chaque entrée doit permettre de définir :

- un identifiant unique et stable, le fabricant, le nom commercial et les alias acceptés ;
- les bandes spectrales transmises, les raies principales et les largeurs de bande lorsqu'elles sont documentées ;
- le profil de reconstruction associé ;
- la référence aux caractéristiques publiées par le fabricant ;
- les capacités et limitations du traitement effectivement implémenté.

Prévoir au minimum les familles Hα/OIII, SII/OIII, SII/Hβ, Hα/OIII/Hβ et les autres filtres multibandes dont les caractéristiques justifient un profil distinct. Les filtres multibandes à bandes larges peuvent relever d'un profil RGB classique.

Le catalogue initial doit être constitué de références commerciales vérifiées (par exemple Optolong, Askar, Antlia). Ne pas inventer les caractéristiques manquantes ni présenter un profil non implémenté comme pris en charge.

Plusieurs références commerciales doivent pouvoir partager un même profil algorithmique. Les variantes d'un filtre doivent être distinguées lorsque leurs caractéristiques le nécessitent.

**Rationale :** dissocier les caractéristiques physiques du matériel des algorithmes et faciliter l'ajout de nouveaux filtres.

### SPEC-FIL-005 — Liste des filtres pris en charge

Ajouter une option autonome :

```bash
--list-filters
```

Elle doit afficher, pour chaque filtre pris en charge, son identifiant utilisable, son nom commercial, ses principales bandes spectrales, son profil de traitement et ses éventuelles limitations. Elle doit terminer normalement sans lancer de traitement ni nécessiter un répertoire d'acquisition.

**Rationale :** rendre les possibilités du logiciel explicites et faciliter la déclaration des filtres.

## 3. Exigences relatives au traitement

### SPEC-FIL-006 — Adaptation de la reconstruction CFA

Sélectionner la stratégie de reconstruction en fonction du profil spectral du filtre, du motif CFA et des informations disponibles sur le capteur.

Lorsque le filtre isole des bandes étroites, évaluer la possibilité d'exploiter conjointement les photosites qui mesurent principalement la même composante spectrale, plutôt que de reconstruire systématiquement trois couleurs indépendantes.

La stratégie doit notamment considérer les cas suivants :

| Profil | Composantes recherchées | Limitation |
|---|---|---|
| Hα/OIII | Hα et OIII | Tenir compte de la réponse respective des photosites R, G et B. |
| SII/OIII | SII et OIII | Valider le profil pour les bandes réellement transmises. |
| SII/Hβ | SII et Hβ | Valider la stratégie avant de l'activer. |
| Hα/OIII/Hβ | Hα et composante OIII/Hβ potentiellement mélangée | Ne pas prétendre séparer OIII et Hβ sans information suffisante. |
| Hα/SII/OIII | Composante Hα/SII potentiellement mélangée et OIII | Ne pas prétendre isoler Hα et SII sans information suffisante. |
| Multibande large | RGB | Conserver une reconstruction RGB lorsque celle-ci est physiquement appropriée. |

Ces profils représentent des possibilités de traitement, non des garanties de séparation spectrale. Les photosites ne constituent pas des filtres spectraux idéaux ; leur réponse peut se chevaucher.

Privilégier les fonctionnalités natives de Siril lorsqu'elles conviennent. Vérifier leur disponibilité et leur comportement dans les versions de Siril supportées par le projet avant de les intégrer (notamment les commandes d'extraction Hα/OIII).

Ne pas inventer de coefficients de pondération ou de correction propres au capteur ou au filtre en l'absence de données spectrales fiables. Si une reconstruction spécialisée n'est pas réalisable de manière justifiée, utiliser un mode RGB explicitement documenté ou signaler que le profil n'est pas supporté.

**Rationale :** optimiser l'exploitation du signal réellement mesuré sans introduire de séparation spectrale artificielle ni de biais injustifié.

### SPEC-FIL-007 — Compatibilité avec la chaîne de traitement existante

- Conserver les données CFA natives jusqu'au stade où la stratégie sélectionnée nécessite leur reconstruction.
- Préserver les mécanismes existants de calibration, d'alignement, de sélection des images et de CFA Drizzle ; adapter leur enchaînement lorsque nécessaire.
- Vérifier la compatibilité des flats avec le filtre utilisé et l'incidence éventuelle de l'égalisation CFA sur les rapports spectraux. Ne pas modifier les critères de sélection des darks du seul fait du filtre.
- Vérifier que la reconstruction et le CFA Drizzle exploitent correctement l'échantillonnage et la couverture spatiale des composantes retenues, sans interpolation ou dématriçage redondant.
- Vérifier l'applicabilité des traitements photométriques et colorimétriques existants aux produits spectraux obtenus ; éviter d'appliquer une calibration RGB inadaptée.
- Conserver les formats de sortie et les conventions existantes lorsque cela est possible. Identifier explicitement les composantes mélangées si des couches spectrales séparées sont produites.

**Rationale :** ne pas dégrader les bénéfices de la chaîne actuelle et éviter toute perte irréversible d'information avant la reconstruction.

### SPEC-FIL-008 — Sessions utilisant plusieurs filtres

Identifier le filtre et le profil de chaque sous-session avant de constituer les groupes de traitement.

Ne jamais empiler directement des acquisitions de profils spectraux incompatibles. Les traiter séparément si nécessaire. Une fusion ultérieure de composantes communes ne doit être réalisée que si leur compatibilité spectrale et leur mise en cohérence photométrique et géométrique sont justifiées.

La composition automatique de palettes HOO/SHO à partir de plusieurs filtres n'est pas une exigence de cette évolution.

**Rationale :** préserver la signification physique des données tout en permettant les acquisitions multisessions.

### SPEC-FIL-009 — Traçabilité, cache et reproductibilité

Enregistrer dans les journaux et les métadonnées de traitement, selon les mécanismes existants : le filtre résolu, sa source de déclaration, le profil retenu, la stratégie effectivement utilisée, les limitations et les éventuels modes de repli.

Inclure l'identifiant du filtre, le profil et les paramètres de reconstruction pertinents dans les critères de réutilisation des résultats intermédiaires concernés. Un changement de filtre ou de profil doit invalider les résultats qui en dépendent, sans imposer le recalcul des étapes indépendantes.

**Rationale :** garantir la reproductibilité et empêcher la réutilisation de résultats produits avec un profil incompatible.

## 4. Validation et critères d'acceptation

L'implémentation doit être accompagnée de tests automatisés couvrant au minimum :

- la liste des filtres, la résolution des identifiants et des alias, ainsi que le rejet des valeurs invalides ;
- les sessions simples et multiples, l'héritage, le remplacement local et les conflits avec l'option globale ;
- le comportement historique en l'absence de filtre ;
- l'activation du profil approprié, avec et sans CFA Drizzle lorsque le profil le permet ;
- la séparation des groupes incompatibles et l'invalidation du cache en cas de changement de profil.

Pour chaque nouveau profil spécialisé, comparer la reconstruction au traitement RGB historique, sur des données synthétiques dont le signal est connu et, lorsque disponibles, sur des acquisitions réelles. Exploiter les métriques existantes du projet lorsqu'elles sont pertinentes : FWHM, rondeur des étoiles, bruit, rapport signal/bruit et conservation des structures faibles. Examiner également les artefacts CFA, la couverture spatiale et les erreurs de reconstruction spectrale.

Ne pas conclure à une amélioration sur la seule réduction du bruit : vérifier qu'elle ne résulte pas d'une perte de signal ou de résolution. Définir les critères de validation avant d'évaluer les résultats. Documenter les profils validés, les résultats obtenus et les limites expérimentales ; ne pas déclarer validé un profil non testé.

## 5. Consignes à l'IA chargée du développement

- Examiner le code, la documentation et les conventions de SirilProcessing avant de choisir les points d'intégration. Adapter les noms de modules et de fichiers à l'architecture réelle, sans créer de chaîne parallèle inutile.
- Réutiliser les mécanismes existants de gestion des sessions, des paramètres, des traitements, des métriques et du cache.
- Développer une solution extensible, en séparant le catalogue, la résolution du filtre et la stratégie de reconstruction, sans introduire une configuration utilisateur inutilement complexe.
- Mettre à jour l'aide en ligne de commande et la documentation utilisateur et technique, y compris les exemples de sessions simples et multiples et les limites scientifiques.
- Faire relire l'implémentation, les tests et la documentation, puis vérifier leur cohérence avec les présentes exigences.
- Signaler explicitement les difficultés scientifiques ou techniques et les exigences non satisfaites. Ne pas remplacer une fonctionnalité manquante par un comportement silencieux ou par une hypothèse non vérifiée.
