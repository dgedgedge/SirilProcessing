# 02_mosaic — une image linéaire unique

[Processus](README.md) · Avant : [01_calibration](01_calibration.md) · Suite : [03_photometrie](03_photometrie.md)

## 1. Rôle

Cette étape fournit toujours `02_mosaic/image.fits` au reste du processus, que
l’objet comporte un champ ou plusieurs. `mosaic.json` indique le parcours
réellement suivi : `assembled=false` pour un champ simple.

| Entrées | Sorties |
|---|---|
| Un stack linéaire par champ | `image.fits` : image linéaire transmise |
| | `image_uncropped.fits` : mosaïque avant recadrage, si assemblage |
| | `mosaic.json`, `mosaic.txt` : parcours et contrôles |

## 2. Organisation du traitement

```mermaid
flowchart TD
    A["Stacks de 01_calibration"] --> B{"Mosaïque demandée ?"}
    B -->|Non| C["Copier le stack sans modifier ses pixels"]
    B -->|Oui| D["Ajuster ensemble le fond des panneaux"]
    D --> E["Localiser les panneaux dans le ciel"]
    E --> F["Aligner et assembler<br/>avec fondu des raccords"]
    F --> G["Recadrer au plus grand rectangle plein"]
    C --> H["02_mosaic/image.fits"]
    G --> H
```

### 2.1. Champ simple

Le stack est copié avec ses pixels, son en-tête et sa date. Cette copie donne
le même point de départ à tous les post-traitements.

### 2.2. Mosaïque

L’assemblage demande au moins deux panneaux empilés. Il utilise les stacks,
jamais les poses individuelles.

1. **Fond des panneaux** : le fond propre à chaque panneau et les différences
   dans les recouvrements sont ajustés dans un même calcul. Les zones
   d’objets sont exclues. Cette correction prépare les raccords ; l’étape 03
   corrige ensuite le fond de l’image entière.
2. **Position** : chaque panneau est localisé dans le ciel, avec ses distorsions.
3. **Assemblage** : les panneaux sont projetés dans un cadre commun, normalisés
   puis fondus dans leurs recouvrements.
4. **Recadrage** : le plus grand rectangle entièrement rempli est conservé. Il
   est refusé s’il retire plus de la moitié d’un panneau, ou si cette perte ne
   peut pas être mesurée ; l’image complète est alors transmise.

Référence : [mosaïque](../scripts/lightProcess/MOSAIC.md).

## 3. Échecs

Si moins de deux panneaux sont disponibles ou si l’assemblage échoue, le
processus s’arrête avant l’étape 03. Les stacks des panneaux restent disponibles,
mais ne sont pas post-traités à la place de la mosaïque.
