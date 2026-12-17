# 03_photometrie — fond du ciel et couleurs

[Processus](README.md) · Avant : [02_mosaic](02_mosaic.md) · Suite : [04_aberration_remover](04_aberration_remover.md)

## 1. Rôle

Cette étape retire les variations lentes du fond, puis étalonne les couleurs à
partir des étoiles. Elle travaille sur l’image **linéaire** et ne l’étire pas.

| Entrées | Sorties |
|---|---|
| `02_mosaic/image.fits` | `image_gradient_corrected_spcc.fits` : image étalonnée et localisée |
| Catalogue Gaia, local ou distant | `photometry.json`, `photometry.txt` |

## 2. Sous-étapes

```mermaid
flowchart LR
    A["02_mosaic/image.fits"] --> B["01_gradient<br/>Soustraire les variations du fond"]
    B --> C["02_photometrie<br/>Localiser, puis étalonner"]
    C --> D["image_gradient_corrected_spcc.fits"]
```

### 2.1. 01_gradient — correction du fond

Le fond est mesuré sur une grille de cellules ; celles qui contiennent trop de
signal sont écartées. Un modèle lisse est ajusté séparément sur chaque canal,
puis soustrait en conservant le niveau du centre de l’image. La méthode par
défaut interpole les mesures (RBF) ; une méthode polynomiale est disponible.

`image_measurement_points.png` montre les points utilisés. Une grande nébuleuse
peut être prise pour du fond : comparer l’image corrigée à l’image reçue.
Référence : [correction du gradient](../scripts/postProcess/README.md#01-correction-du-gradient).

### 2.2. 02_photometrie — astrométrie et étalonnage

1. **Astrométrie** : l’image est localisée dans le ciel avec le catalogue Gaia,
   même si elle l’était déjà. Siril peut retourner l’image à ce moment, selon la
   solution trouvée.
2. **Étalonnage** : la méthode SPCC compare les flux mesurés des étoiles à ceux
   attendus d’après leurs spectres et la réponse du capteur et des filtres. Elle
   en déduit la balance des couleurs et neutralise le fond.

Le répertoire conserve les commandes et le journal de Siril.
Référence : [astrométrie, SPCC et orientation](../scripts/postProcess/photometry.md).

## 3. Cas particuliers

- **Image monochrome** : l’étalonnage des couleurs doit être désactivé.
- **Composite d’un filtre multibande étroit** (`FILTER = HOO`) : SPCC n’est
  pas appliqué ; le fond des trois plans est seulement égalisé, sans nouvelle
  astrométrie. Voir [le composite R/GB](../scripts/postProcess/photometry.md#composite-rgb-des-filtres-etroits).
- **Sous-étape désactivée** : l’image est transmise telle quelle à la suivante.
- **Échec du gradient, de l’astrométrie ou de l’étalonnage** : le
  post-traitement s’arrête.
