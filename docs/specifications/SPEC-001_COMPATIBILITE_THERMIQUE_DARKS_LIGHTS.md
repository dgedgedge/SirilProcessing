# SPEC-001 — Compatibilité thermique des darks et des lights

[Spécifications](README.md)

| Rubrique | Valeur |
|---|---|
| Identifiant | SPEC-001 |
| Statut | En cours de mise en œuvre : code et tests faits, validation sur données réelles en attente |
| Destinataires | Développeurs et agents de développement |
| Périmètre | Constitution, référencement, sélection et exploitation des masters darks pour la calibration des lights |
| Comportement actuel | [Recherche du master dark](../scripts/lightProcess/treatments/CALIBRATION.md#recherche-du-master-dark) |

## État de mise en œuvre

Les exigences sont implémentées dans
[`lib/dark_thermal.py`](../../lib/dark_thermal.py) (compatibilité, classement,
scission, métadonnées), [`lib/darkprocess.py`](../../lib/darkprocess.py)
(métadonnées et manifeste des masters) et
[`lib/lightprocessor.py`](../../lib/lightprocessor.py) (sélection et
journalisation). Le comportement est décrit dans
[la recherche du master dark](../scripts/lightProcess/treatments/CALIBRATION.md#recherche-du-master-dark).
Adaptations retenues :

- **EXG-040, largeurs de groupe :** une seule largeur, `temperature_precision`
  (1,0 °C), sert aux darks et aux lights ; la tolérance
  `temperature_tolerance` (1,0 °C) est un paramètre distinct.
- **EXG-033, sélection :** l'ordre des niveaux (session, panneau, racine,
  bibliothèque) passe avant le classement proposé, appliqué à l'intérieur du
  premier niveau qui possède un master éligible. Les darks d'une acquisition
  restent ainsi prioritaires.
- **EXG-013, population :** la politique existante est conservée ; un dark seul
  dans son groupe, à un niveau de session, de panneau ou de racine, est copié
  comme master (`NDARKS` = 1).
- **EXG-021, anciens masters :** un master sans métadonnées n'est jamais retenu ;
  darkLibUpdate le reconstruit lorsque ses darks sources lui sont fournis.
- **EXG-032, darks des flats :** un seul darkflat calibre les flats d'un groupe ;
  il doit convenir à tous, sans scission.

La validation sur un lot réel et la reconstruction de la bibliothèque de masters
restent à faire.

## 1. Objectif et exigence principale

### EXG-001 — Garantie de compatibilité thermique (obligatoire)

Par défaut, aucun light ne doit être calibré avec un master dark si l'écart de température entre ce light et **au moins un des darks unitaires ayant participé à la fabrication du master** dépasse **1,0 °C**.

Pour tout light `l` et tout dark contributeur `d` du master `M` :

```text
abs(T(l) - T(d)) <= temperature_tolerance_c
```

La valeur par défaut de `temperature_tolerance_c` est `1.0`. La limite est inclusive. Toute modification explicite de cette valeur change la garantie et doit être tracée. Il ne doit exister aucun élargissement automatique de la tolérance.

**Rationale :** le courant d'obscurité et certains défauts fixes du capteur dépendent de la température. Comparer uniquement le light à la température nominale ou moyenne d'un master peut masquer des darks contributeurs incompatibles. Le seuil de 1 °C est une exigence de conception choisie pour le projet, et non une norme scientifique universelle.

La garantie porte sur les températures de capteur enregistrées dans les métadonnées, et non sur la température physique exacte pendant toute la pose (incertitude de mesure, stabilité thermique et fréquence d'échantillonnage non couvertes).

## 2. Constitution des masters darks

### EXG-010 — Partition des caractéristiques d'acquisition (obligatoire)

Avant tout regroupement thermique, partitionner les darks selon les caractéristiques de calibration compatibles : identifiant de caméra, durée d'exposition, gain, offset, binning, mode de lecture, géométrie du capteur/ROI et autres paramètres pertinents pris en charge par le projet. Conserver les règles existantes justifiées pour la comparaison de ces paramètres ; ne pas élargir implicitement leur tolérance.

**Rationale :** une compatibilité thermique ne suffit pas à garantir la validité d'un master dark. Les réglages et la géométrie peuvent modifier le signal à soustraire.

### EXG-011 — Regroupement thermique initial (politique par défaut)

Utiliser des groupes nominaux espacés de 1,0 °C, de largeur 1,0 °C, centrés sur les températures entières. Utiliser des intervalles semi-ouverts `[centre - 0.5, centre + 0.5[` pour éviter qu'un dark appartienne à deux groupes lors de la constitution initiale.

| Groupe nominal | Intervalle de constitution |
|---|---|
| -11 °C | [-11,5 ; -10,5[ |
| -10 °C | [-10,5 ; -9,5[ |
| -9 °C | [-9,5 ; -8,5[ |

Par exemple, une température de -9,5 °C appartient au groupe nominal -9 °C. Implémentation indicative : `centre = floor(T + 0.5)` pour un pas de 1 °C.

Prévoir une politique de largeur de groupe configurable si nécessaire, distincte de la tolérance dark/light. Par défaut, la largeur vaut 1 °C. Un changement de politique ne doit pas dispenser de vérifier les températures extrêmes réelles.

**Rationale :** les groupes nominaux stables facilitent la gestion de la bibliothèque, limitent la dispersion thermique des masters et évitent une multiplication excessive des masters. La largeur de 1 °C est un compromis d'exploitation, non une condition nécessaire ou suffisante à elle seule pour respecter EXG-001.

### EXG-012 — Exploitation des températures réelles (obligatoire)

Ne jamais remplacer les températures originales par les températures nominales de regroupement dans les tests de compatibilité. Calculer les statistiques du master à partir des darks effectivement retenus pour son empilement. Si un dark est rejeté entièrement avant intégration, il ne contribue pas aux statistiques. En cas de rejet pixel par pixel, conserver par prudence tous les darks admis à l'intégration, même si certains pixels sont rejetés.

**Rationale :** l'arrondi détruit l'information nécessaire pour garantir EXG-001 ; le nom du groupe n'est pas une preuve de compatibilité.

### EXG-013 — Population minimale du master (obligatoire)

Respecter le nombre minimal de darks requis par la politique existante du projet. Si un groupe est insuffisamment peuplé, ne pas élargir automatiquement sa plage thermique en violation des règles. Signaler le manque de darks, ou utiliser un autre master compatible. Un regroupement alternatif éventuel doit respecter les mêmes contrôles et être explicitement défini.

**Rationale :** un master construit avec trop peu de darks peut ajouter du bruit ; il ne faut pas échanger silencieusement la garantie thermique contre un nombre supérieur de contributeurs.

## 3. Métadonnées et traçabilité

### EXG-020 — Métadonnées des masters (obligatoire)

Enregistrer de façon persistante, dans l'index, un manifeste associé ou les métadonnées FITS selon l'architecture existante :

| Champ logique | Description |
|---|---|
| `temperature_nominal_c` | Température nominale du groupe |
| `temperature_min_c` | Minimum réel des contributeurs |
| `temperature_max_c` | Maximum réel des contributeurs |
| `temperature_mean_c` | Moyenne des températures des contributeurs |
| `temperature_std_c` | Écart-type descriptif (population) |
| `dark_count` | Nombre de darks admis à l'intégration |
| `source_darks` | Identifiants des contributeurs et températures originales |
| `acquisition_parameters` | Caractéristiques de compatibilité non thermiques |
| `metadata_schema_version` | Version du schéma de métadonnées |

Les noms proposés sont logiques et peuvent être adaptés aux conventions existantes. La liste des contributeurs peut être conservée dans un manifeste plutôt que dans l'en-tête FITS. Les bornes doivent correspondre à la version effective du master, et être recalculées lors de toute reconstruction.

**Rationale :** les deux extrêmes suffisent pour établir mathématiquement la compatibilité ; les autres informations facilitent la sélection, la traçabilité et le diagnostic. La moyenne seule est insuffisante.

### EXG-021 — Métadonnées absentes, invalides ou anciennes (obligatoire)

Refuser la qualification thermique automatique si une température est absente, non numérique, non finie, si les bornes sont incohérentes, ou si les contributeurs du master ne permettent pas d'établir des bornes fiables. Pour les anciens masters, reconstruire les métadonnées à partir de la liste fiable des contributeurs originaux ou reconstruire le master. Ne jamais supposer que min = max = température nominale.

**Rationale :** en l'absence de preuve, la garantie ne peut pas être établie. La température du nom de fichier ou du master n'est pas suffisante, sauf si une provenance fiable démontre les températures de tous les contributeurs.

## 4. Exploitation des masters darks

### EXG-030 — Plage de compatibilité d'un master (obligatoire)

Soient `Dmin` et `Dmax` les températures extrêmes réelles des darks contributeurs et `tau` la tolérance configurée.

```text
light_min_allowed = Dmax - tau
light_max_allowed = Dmin + tau
```

Un light est compatible si et seulement si :

```text
light_min_allowed <= T(light) <= light_max_allowed
```

Si la borne inférieure dépasse la borne supérieure, aucun light ne peut être calibré avec ce master. Un master d'amplitude supérieure à `2 * tau` n'a donc aucune plage d'exploitation valide.

**Rationale mathématique :** chaque dark de température `Td` impose l'intervalle `[Td - tau ; Td + tau]`. L'intersection de ces intervalles est exactement `[Dmax - tau ; Dmin + tau]`. Cette règle est nécessaire et suffisante. La largeur de la plage d'exploitation est `2 * tau - (Dmax - Dmin)` lorsqu'elle n'est pas vide.

Exemple avec `tau = 1 °C` :

| Dmin | Dmax | Plage d'exploitation des lights (inclusive) |
|---:|---:|---|
| -10,0 | -10,0 | [-11,0 ; -9,0] |
| -10,2 | -9,8 | [-10,8 ; -9,2] |
| -10,4 | -9,7 | [-10,7 ; -9,4] |
| -10,5 | -9,5 | [-10,5 ; -9,5] |

### EXG-031 — Compatibilité d'un groupe de lights (obligatoire)

Pour un groupe de lights de températures extrêmes réelles `Lmin` et `Lmax`, vérifier :

```text
Lmin >= Dmax - tau
Lmax <= Dmin + tau
```

Formulation équivalente du pire écart :

```text
Emax = max(abs(Lmin - Dmax), abs(Lmax - Dmin))
compatible = Emax <= tau
```

**Rationale :** ces conditions vérifient toutes les combinaisons dark/light sans comparer chaque dark à chaque light. Le contrôle a une complexité constante une fois les extrêmes établis.

### EXG-032 — Regroupement et scission des lights (obligatoire pour la garantie ; politique de regroupement recommandée)

Les groupes nominaux de lights peuvent utiliser le même pas de 1 °C que les darks pour la présélection ou la planification. Leur constitution ne suffit cependant pas à démontrer leur compatibilité.

- Chercher les masters compatibles avec tout le groupe, indépendamment de leur groupe nominal.
- Si aucun master ne couvre tout le groupe, rechercher les masters compatibles avec chaque light et répartir les lights en sous-groupes par master sélectionné.
- Un light sans master compatible doit rester explicitement non calibré par cette méthode et être signalé. Respecter la politique de gestion des erreurs du projet ; ne jamais utiliser silencieusement un master incompatible.
- Vérifier de nouveau les extrêmes de chaque sous-groupe avant l'appel à la calibration.
- Un master peut être réutilisé pour plusieurs groupes ou sessions compatibles.

**Rationale :** un regroupement fixe peut séparer des images pourtant compatibles ou réunir des images incompatibles avec un master donné. La scission limite les rejets inutiles tout en préservant la garantie individuelle.

### EXG-033 — Sélection parmi plusieurs masters éligibles (politique recommandée)

Filtrer d'abord sur les caractéristiques d'acquisition et EXG-030/031, puis sur les critères de validité et de qualité existants. Parmi les masters restants, appliquer une sélection déterministe. Proposition par défaut, dans l'ordre :

1. Plus petit pire écart thermique `Emax`.
2. Plus petit écart entre les températures moyennes du master et du groupe de lights.
3. Plus grand nombre de darks contributeurs.
4. Plus faible amplitude thermique du master.
5. Identifiant stable du master comme dernier critère de départage.

Les critères de classement peuvent être adaptés à la politique de qualité existante si l'adaptation est justifiée et documentée. Aucun classement ne peut rendre éligible un master incompatible.

**Rationale :** l'éligibilité est une contrainte stricte, le classement une optimisation. Le classement proposé privilégie la proximité thermique après contrôle de la qualité minimale ; il n'est pas démontré comme optimal pour tous les capteurs. Le départage stable rend les traitements reproductibles.

## 5. Paramétrage, précision et diagnostics

### EXG-040 — Configuration (obligatoire)

| Paramètre logique | Défaut | Rôle |
|---|---:|---|
| `temperature_tolerance_c` | 1,0 | Écart maximal dark/light |
| `dark_temperature_group_width_c` | 1,0 | Largeur du regroupement initial des darks |
| `light_temperature_group_width_c` | 1,0 | Largeur du regroupement initial des lights, si applicable |

La tolérance doit être finie et positive ou nulle ; les largeurs de groupe doivent être finies et strictement positives. Documenter les unités et les valeurs par défaut. Ne pas modifier sans justification les autres paramètres de calibration.

**Rationale :** la politique de constitution et la contrainte d'exploitation sont indépendantes ; elles ne doivent pas être confondues dans un seul paramètre ambigu.

### EXG-041 — Précision numérique (obligatoire)

Utiliser les valeurs de température originales sans arrondi applicatif. Préférer une représentation décimale exacte des valeurs FITS pour les comparaisons de frontière (p. ex. `Decimal` en Python à partir de la représentation décimale d'origine, lorsque disponible). Si l'architecture utilise des flottants, documenter et tester le traitement des erreurs d'arrondi machine sans introduire de marge physique supplémentaire. Une valeur exactement à 1,0 °C doit être acceptée, et une valeur réellement supérieure doit être rejetée.

**Rationale :** une comparaison à la frontière peut être affectée par la représentation binaire ; une tolérance numérique excessive affaiblirait l'exigence physique.

### EXG-042 — Journalisation et diagnostic (obligatoire)

Tracer, au niveau approprié, le master sélectionné, sa température nominale et ses extrêmes réels, la température ou les extrêmes des lights, la tolérance configurée, le pire écart, et la décision. Pour un rejet, indiquer le motif (incompatibilité thermique, caractéristiques d'acquisition, données manquantes, qualité insuffisante, etc.). Pour un groupe scindé, tracer le nombre de lights par sous-groupe et les lights restés sans master.

Exemple indicatif :

```text
master=M123 dark_range=[-10.3,-9.8] light_range=[-10.6,-9.4]
max_gap=0.9C tolerance=1.0C decision=accepted
```

**Rationale :** faciliter l'analyse des échecs de calibration, identifier les acquisitions manquantes et rendre la décision vérifiable.

### EXG-043 — Pas de compensation thermique implicite (obligatoire)

Ne pas utiliser une mise à l'échelle thermique, une interpolation de masters ou une optimisation du dark pour contourner EXG-001. Toute autre stratégie de calibration doit faire l'objet d'une spécification indépendante et explicite.

**Rationale :** le courant d'obscurité moyen ne représente pas nécessairement la réponse de tous les pixels, notamment des pixels chauds. Une compensation non validée ne constitue pas la preuve demandée.

## 6. Référence algorithmique indicative

Exemple de contrôle en Python, à intégrer selon l'architecture existante (valeurs déjà validées et converties en décimaux) :

```python
from decimal import Decimal


def worst_temperature_gap(dark_min, dark_max, light_min, light_max):
    return max(abs(light_min - dark_max), abs(light_max - dark_min))


def is_thermally_compatible(
    dark_min, dark_max, light_min, light_max,
    tolerance=Decimal('1.0'),
):
    values = (dark_min, dark_max, light_min, light_max, tolerance)
    if not all(isinstance(v, Decimal) and v.is_finite() for v in values):
        raise ValueError('Invalid temperature metadata')
    if dark_min > dark_max or light_min > light_max or tolerance < 0:
        raise ValueError('Invalid temperature bounds or tolerance')
    return worst_temperature_gap(
        dark_min, dark_max, light_min, light_max
    ) <= tolerance
```

La validation des caractéristiques non thermiques et de la provenance est effectuée séparément. Ce code n'impose pas de refonte de l'architecture ni de dépendance supplémentaire.

## 7. Tests d'acceptation

Tous les cas numériques ci-dessous utilisent `tau = 1,0 °C`, sauf indication contraire, et des paramètres d'acquisition identiques, sauf mention explicite.

| ID | Bornes darks (°C) | Bornes lights (°C) | Résultat attendu |
|---|---|---|---|
| T01 | [-10,0 ; -10,0] | [-10,0 ; -10,0] | Accepté ; Emax = 0,0 |
| T02 | [-10,0 ; -10,0] | [-11,0 ; -9,0] | Accepté ; Emax = 1,0 |
| T03 | [-10,0 ; -10,0] | [-11,01 ; -11,01] | Rejeté ; Emax = 1,01 |
| T04 | [-10,0 ; -10,0] | [-8,99 ; -8,99] | Rejeté ; Emax = 1,01 |
| T05 | [-10,3 ; -9,8] | [-10,6 ; -9,4] | Accepté ; Emax = 0,9 |
| T06 | [-10,4 ; -9,7] | [-9,3 ; -9,3] | Rejeté ; Emax = 1,1, malgré un centre proche |
| T07 | [-10,2 ; -9,8] | [-10,8 ; -9,2] | Accepté ; Emax = 1,0 |
| T08 | [-10,2 ; -9,8] | [-10,81 ; -9,2] | Rejeté ; Emax = 1,01 |
| T09 | [-11,0 ; -9,0] | [-10,0 ; -10,0] | Accepté thermiquement ; plage réduite à un point (master atypique ou politique alternative) |
| T10 | [-11,1 ; -9,0] | [-10,0 ; -10,0] | Rejeté ; aucun light compatible possible |
| T11 | [-10,0 ; -10,0] | [-9,6 ; -9,6] | Accepté ; Emax = 0,4 |
| T12 | [-10,0 ; -10,0] | [-10,0 ; -10,0] | Rejeté si gain/exposition/offset incompatibles |
| T13 | Inconnues | [-10,0 ; -10,0] | Rejeté ; métadonnées insuffisantes |
| T14 | [-10,0 ; -10,0] | Inconnues | Rejeté ; température du light absente |
| T15 | [-10,1 ; -9,9] | [-10,1 ; -9,9] | Rejeté si tau = 0,1 ; Emax = 0,2 |

Tests complémentaires :

- Frontières de constitution : -10,5 °C appartient au groupe -10 ; -9,5 °C appartient au groupe -9 ; aucun doublon ni perte.
- Exploitation intergroupes : master nominal -10 avec bornes [-10,1 ; -9,9] et light à -9,3 du groupe nominal -9 : accepté (Emax = 0,8).
- Scission : lights à -10,6 et -9,4 ; masters A à -11,0 et B à -9,0. Aucun master ne couvre les deux lights ; affecter le premier à A et le second à B.
- Rejet partiel : même cas sans master B ; le second light reste non calibré et le motif est tracé.
- Provenance : un dark exclu avant intégration ne modifie pas les extrêmes ; une reconstruction du master met à jour les métadonnées.
- Master ancien sans bornes fiables, valeur NaN/infinie, bornes inversées, et groupe vide : aucune calibration automatique non vérifiée.
- Sélection : plusieurs masters éligibles, vérification de l'ordre des critères et du déterminisme.
- Régression : un master compatible ne doit pas être rejeté du seul fait d'un nom de groupe nominal différent.
- Contrôle par propriété : sur des jeux de températures générés, vérifier que le test par extrêmes donne exactement le même résultat qu'une comparaison exhaustive de toutes les paires dark/light.
- Contrôle d'intégration : vérifier que le master effectivement transmis à Siril est celui validé, y compris après réutilisation d'un cache ou changement de tolérance.

## 8. Consignes de mise en œuvre pour Claude Code / VS Code

1. Analyser l'implémentation actuelle du regroupement des darks/lights, de la création des masters, de leur cache, des métadonnées FITS et de la sélection avant calibration.
2. Identifier les endroits où les températures sont arrondies, où un master est sélectionné par nom de groupe ou par moyenne, et où la provenance est perdue.
3. Proposer une évolution minimale compatible avec l'architecture existante. Centraliser le prédicat de compatibilité afin que les différentes branches du traitement ne divergent pas.
4. Implémenter les exigences obligatoires et les politiques par défaut. Signaler et justifier toute adaptation des politiques proposées ; ne pas affaiblir EXG-001.
5. Prévoir la migration ou la reconstruction des anciens masters, sans les qualifier à partir d'une température nominale seule. Ne pas supprimer automatiquement les fichiers originaux.
6. Écrire et exécuter les tests unitaires, de propriété et d'intégration applicables ; vérifier les non-régressions de calibration.
7. Mettre à jour la documentation utilisateur et technique, les paramètres, les exemples et les messages de diagnostic. Faire relire les changements, en particulier la preuve de garantie et les cas limites.
8. Rendre compte des fichiers modifiés, des décisions d'architecture, des résultats des tests et des limites restantes. Ne pas déclarer un test réussi sans l'avoir exécuté. Ne pas effectuer de commit sans demande explicite.

## 9. Critère final de conformité

Pour chaque light effectivement calibré par un master dark dans le périmètre de cette spécification, le système doit pouvoir démontrer à partir de données fiables que :

```text
max(abs(T(light) - T(dark)) for dark in master.source_darks)
    <= temperature_tolerance_c
```

L'utilisation des extrêmes est une méthode équivalente et suffisante pour fournir cette preuve. La constitution des groupes, les optimisations de sélection, le cache et la réutilisation des masters ne doivent jamais rendre cette propriété fausse.

**Limites de la spécification :** la spécification a été rédigée avant l'inspection du dépôt ; ses noms de paramètres, son stockage des métadonnées, son classement des masters et ses modalités de scission étaient des propositions. Le comportement mis en œuvre est décrit dans [Recherche du master dark](../scripts/lightProcess/treatments/CALIBRATION.md#recherche-du-master-dark). La tolérance de 1 °C ne constitue pas une garantie de qualité scientifique absolue pour chaque capteur ; sa validation expérimentale relève d'une démarche distincte.
