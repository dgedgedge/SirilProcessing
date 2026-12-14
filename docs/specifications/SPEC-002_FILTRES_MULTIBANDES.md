# SirilProcessing — Adaptation du dématriçage aux filtres multibandes

## 1. Objectif

Adapter le traitement des acquisitions réalisées avec une caméra couleur à matrice de Bayer (OSC) lorsqu'un filtre multibande est utilisé, afin d'exploiter au mieux le signal enregistré par les différents photosites.

L'évolution doit s'intégrer à la chaîne de traitement existante de SirilProcessing, notamment à la gestion des sessions et sous-sessions, à la calibration, au dématriçage, au CFA Drizzle et à l'empilement.

Le périmètre est limité aux filtres multibandes. En l'absence de filtre déclaré, le comportement actuel doit rester inchangé.

## 2. Exigences fonctionnelles

### FIL-01 — Déclaration du filtre en ligne de commande

Ajouter une option permettant de spécifier le filtre utilisé lors des acquisitions :

```bash
--filter <identifiant_du_filtre>
```

Cette option doit être disponible pour le traitement d'une session simple comme pour celui de plusieurs sous-sessions. La déclaration doit utiliser un identifiant ou un alias reconnu dans le catalogue des filtres.

**Rationale :** permettre à l'utilisateur de sélectionner explicitement le profil de traitement sans modifier ses fichiers d'acquisition.

### FIL-02 — Déclaration du filtre dans les répertoires d'acquisition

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

### FIL-03 — Résolution et validation du filtre

Pour chaque sous-session (ou session simple), résoudre le filtre selon l'ordre suivant :

1. Option explicite `--filter`.
2. Fichier `filter.txt` local à la sous-session.
3. Fichier `filter.txt` de la session parente.
4. Aucun filtre déclaré : traitement historique.

Une déclaration locale peut remplacer le filtre hérité de la session parente. Si l'option globale `--filter` contredit une déclaration applicable à une sous-session, arrêter le traitement en indiquant le conflit et sa localisation, afin d'éviter l'application accidentelle d'un mauvais profil.

Un identifiant inconnu, un fichier vide ou contenant plusieurs valeurs doit provoquer une erreur explicite avant les traitements coûteux. L'absence de fichier ne constitue pas une erreur.

Si le logiciel exploite déjà le mot-clé FITS `FILTER`, celui-ci peut servir à vérifier la cohérence des déclarations ; ne pas introduire de sélection automatique implicite par les métadonnées FITS dans cette première évolution.

**Rationale :** garantir un traitement déterministe et éviter les erreurs silencieuses, notamment lors des acquisitions réalisées avec plusieurs filtres.

### FIL-04 — Catalogue des filtres multibandes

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

### FIL-05 — Liste des filtres pris en charge

Ajouter une option autonome :

```bash
--list-filters
```

Elle doit afficher, pour chaque filtre pris en charge, son identifiant utilisable, son nom commercial, ses principales bandes spectrales, son profil de traitement et ses éventuelles limitations. Elle doit terminer normalement sans lancer de traitement ni nécessiter un répertoire d'acquisition.

**Rationale :** rendre les possibilités du logiciel explicites et faciliter la déclaration des filtres.

## 3. Exigences relatives au traitement

### FIL-06 — Adaptation de la reconstruction CFA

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

### FIL-07 — Compatibilité avec la chaîne de traitement existante

- Conserver les données CFA natives jusqu'au stade où la stratégie sélectionnée nécessite leur reconstruction.
- Préserver les mécanismes existants de calibration, d'alignement, de sélection des images et de CFA Drizzle ; adapter leur enchaînement lorsque nécessaire.
- Vérifier la compatibilité des flats avec le filtre utilisé et l'incidence éventuelle de l'égalisation CFA sur les rapports spectraux. Ne pas modifier les critères de sélection des darks du seul fait du filtre.
- Vérifier que la reconstruction et le CFA Drizzle exploitent correctement l'échantillonnage et la couverture spatiale des composantes retenues, sans interpolation ou dématriçage redondant.
- Vérifier l'applicabilité des traitements photométriques et colorimétriques existants aux produits spectraux obtenus ; éviter d'appliquer une calibration RGB inadaptée.
- Conserver les formats de sortie et les conventions existantes lorsque cela est possible. Identifier explicitement les composantes mélangées si des couches spectrales séparées sont produites.

**Rationale :** ne pas dégrader les bénéfices de la chaîne actuelle et éviter toute perte irréversible d'information avant la reconstruction.

### FIL-08 — Sessions utilisant plusieurs filtres

Identifier le filtre et le profil de chaque sous-session avant de constituer les groupes de traitement.

Ne jamais empiler directement des acquisitions de profils spectraux incompatibles. Les traiter séparément si nécessaire. Une fusion ultérieure de composantes communes ne doit être réalisée que si leur compatibilité spectrale et leur mise en cohérence photométrique et géométrique sont justifiées.

La composition automatique de palettes HOO/SHO à partir de plusieurs filtres n'est pas une exigence de cette évolution.

**Rationale :** préserver la signification physique des données tout en permettant les acquisitions multisessions.

### FIL-09 — Traçabilité, cache et reproductibilité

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
