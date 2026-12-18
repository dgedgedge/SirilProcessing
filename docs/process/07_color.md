# 07_color — couleur, publication et annotation

[Processus](README.md) · Avant : [06_autoghs](06_autoghs.md)

## 1. Rôle

Cette étape renforce les couleurs des objets étendus, produit l’image finale et
rassemble le bilan du post-traitement.

| Entrées | Sorties |
|---|---|
| Fond étiré et étoiles étirées de 06 | `color_work/` : fond coloré et image recomposée |
| Informations de prise de vue et de stacking | À la racine : `<objet>.fits`, `.jpg`, `_annotated.png` |
| Rapports des étapes 03 à 06 | `postprocess.json`, `postprocess.txt`, `postprocess.log` |

## 2. Déroulement

```mermaid
flowchart TD
    A["Fond étiré de 06"] --> B["Renforcer la couleur du fond"]
    S["Étoiles étirées de 06"] --> C["Recomposer et contrôler"]
    B --> C
    C --> D{"Contrôles satisfaits ?"}
    D -->|Non| E["Réduire la force<br/>jusqu’à l’absence de renforcement"]
    E --> C
    D -->|Oui| F["Publier FITS et JPEG"]
    F --> G["Annoter une copie PNG"]
```

### 2.1. Couleur du fond

Le renforcement dépend de chaque pixel : il augmente avec le signal et la
cohérence des couleurs, et diminue pour les hautes lumières et les couleurs déjà
fortes. Le ciel indicatif reste inchangé et la luminosité du fond est conservée.
Les étoiles ne reçoivent pas ce renforcement.

### 2.2. Recomposition

Le fond coloré est réuni aux **mêmes étoiles** que dans l’étape 06 ; l’image
complète de 06 n’est pas colorée une seconde fois. Si la luminosité ou les étoiles
changent trop, la force est réduite. Le
[diagramme des deux recompositions](../scripts/postProcess/principle.md#sequence-postprocessing-couleur)
détaille ces échanges.

Référence : [couleur finale](../scripts/postProcess/final-color.md).

### 2.3. Publication

Le FITS final et son JPEG sont copiés à la racine de l’objet. Le JPEG conserve les
intensités du rendu et suit l’orientation d’affichage de Siril. Sans couleur, le
rendu de 06 est publié. Sans AutoGHS, le FITS final reste linéaire.

Référence : [exports](../scripts/postProcess/render-exports.md).

### 2.4. Annotation

Une copie PNG reçoit les noms des objets du champ et un encart : prise de vue,
nombre de poses retenues, panneaux, traitements appliqués. Le FITS et le JPEG
finaux ne sont pas annotés.

Référence : [annotation finale](../scripts/postProcess/annotations.md).

## 3. Bilan et reprise

`postprocess.json` réunit les résultats de toutes les étapes exécutées et
`postprocess_resume.json` ce qui permet de vérifier une reprise. Avec
`--color-only`, le traitement recommence à la couleur à partir des couches
existantes de 06. Après un rendu champ stellaire, sans couches, cette reprise
s’arrête avant tout calcul : relancer sans `--color-only`
([détail](../scripts/postProcess/star-field.md#7-absence-de-couleur-finale)).

Références : [pipeline commun](../scripts/postProcess/pipeline.md),
[durées des traitements](../scripts/postProcess/timings.md).
