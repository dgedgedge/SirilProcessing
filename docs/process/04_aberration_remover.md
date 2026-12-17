# 04_aberration_remover — correction optique conditionnelle

[Processus](README.md) · Avant : [03_photometrie](03_photometrie.md) · Suite : [05_restoration](05_restoration.md)

## 1. Rôle

Cette étape corrige des étoiles allongées ou étalées par l’optique, surtout aux
bords du champ. Elle n’agit que si un défaut est **mesuré**, et ne garde la
correction que si elle est **utile**.

| Entrées | Sorties |
|---|---|
| Image étalonnée de 03 | Candidat corrigé accepté, sinon l’image reçue, inchangée |
| Modèle Aberration Remover livré | `aberration.json`, `aberration.txt` : mesures et décision |

Le répertoire `aberration_work/` contient les catalogues d’étoiles, les journaux
et le candidat éventuel.

## 2. Déroulement

```mermaid
flowchart TD
    A["Image étalonnée"] --> B["Mesurer les étoiles :<br/>champ, centre et bords"]
    B --> C{"Défaut mesuré<br/>ou essai forcé ?"}
    C -->|Non| K["Conserver l’image reçue<br/>skipped"]
    C -->|Oui| D["Calculer le candidat corrigé"]
    D --> E["Mesurer les mêmes étoiles"]
    E --> F{"Gain utile,<br/>sans dégradation ?"}
    F -->|Oui| G["Transmettre le candidat<br/>accepted"]
    F -->|Non| H["Conserver l’image reçue<br/>retained_input"]
```

1. **Mesure** : rondeur et FWHM médianes (largeur à mi-hauteur du profil
   lumineux des étoiles, en pixels), séparément pour le champ, le centre et
   les bords, sur des étoiles non saturées et bien ajustées.
2. **Déclenchement** : étoiles trop allongées, ou nettement plus larges aux bords
   qu’au centre. Trop peu d’étoiles mesurables ne déclenche pas d’essai.
3. **Contrôle** : les mêmes étoiles sont mesurées après correction. Il faut un
   gain de rondeur ou de finesse, sans perdre d’étoiles ni dégrader le centre
   ou les bords.
4. **Signal diffus** : sa variation est mesurée à titre de diagnostic, sans
   participer à la décision.

Les pannes techniques restent des erreurs ; elles ne sont pas présentées comme
une absence de défaut.

Références : [étape et seuils](../scripts/postProcess/aberration-stage.md),
[moteur](../scripts/postProcess/aberration.md).
