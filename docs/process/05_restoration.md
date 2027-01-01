# 05_restoration — bruit et netteté

[Processus](README.md) · Avant : [04_aberration_remover](04_aberration_remover.md) · Suite : [06_autoghs](06_autoghs.md)

## 1. Rôle

Cette étape cherche la meilleure façon de réduire le bruit, d’affiner les
détails, ou les deux, **sans dégrader l’image**. Elle compare plusieurs essais et
n’est pas obligée d’en retenir un.

| Entrées | Sorties |
|---|---|
| Image linéaire transmise par 04 | `restoration.fits` si une chaîne est retenue, sinon l’image reçue |
| Modèles des moteurs activés | `restoration.json`, `restoration_summary.txt` : essais, mesures et classement |

## 2. Organisation du répertoire

```text
05_restoration/
  00_mask_origine/                                    référence commune
  01_denoise_graxpert/                                un débruitage seul
  02_denoise_graxpert_then_sharpen_richardson_lucy/   un débruitage puis une netteté
  ...
  restoration.fits
```

Chaque calcul possède son répertoire. Le nom donne les traitements appliqués,
dans l’ordre. Les numéros dépendent des moteurs actifs et des essais
effectivement atteints.

## 3. Déroulement

```mermaid
flowchart TD
    A["Image linéaire reçue"] --> B["00_mask_origine<br/>Ciel, étoiles, objets"]
    B --> C["Calculer chaque traitement"]
    C --> D{"Contrôles locaux<br/>satisfaits ?"}
    D -->|Non| X["Rejeter cet essai<br/>et les chaînes qui en dépendent"]
    D -->|Oui| E["Enchaîner ou terminer la chaîne"]
    E --> F["verification_finale<br/>Comparer à l’image reçue"]
    F --> G{"Meilleur score sûr<br/>strictement positif ?"}
    G -->|Oui| H["Publier restoration.fits"]
    G -->|Non| I["Transmettre l’image reçue"]
```

### 3.1. 00_mask_origine — référence commune

L’image reçue est découpée en ciel, étoiles, objets, zones incertaines et pixels
invalides. Ces masques servent uniquement aux **mesures**. Ils sont fixés avant
les essais, pour que tous soient jugés de la même manière.

### 3.2. Essais

| Famille | Moteur essayé par défaut | Autres moteurs, sur option |
|---|---|---|
| Débruitage | GraXpert | Cosmic Clarity, Siril |
| Netteté (déconvolution) | Richardson-Lucy amorti | Cosmic Clarity, Siril |

La déconvolution cherche à réduire l'étalement des étoiles et des détails, à
partir d'un noyau qui représente cet étalement, appelé PSF (fonction
d'étalement du point). La PSF est construite à partir d'étoiles fines, rondes
et isolées d'une **zone de recherche** : le tiers central de l'image, élargi
s'il fournit moins de trois étoiles utilisables. Sa largeur se compte en FWHM,
la largeur à mi-hauteur du profil d'une étoile. Richardson-Lucy procède par
corrections successives ; l'amortissement freine ces corrections là où l'écart
entre le modèle et les données est inférieur à un seuil fondé sur l'écart type
robuste des intensités dans la zone de recherche. Cette dispersion inclut les
structures de l'image et ne mesure pas seulement le bruit des pixels
([méthode](../scripts/postProcess/deconvolution.md#moteur-richardson-lucy-amorti)).

Les réglages de Richardson-Lucy sont cherchés automatiquement. Pour chaque
largeur de PSF essayée (2 et 5 FWHM), la dose de correction augmente pas à
pas, par quarts d'itération jusqu'à 1,5 itération, puis jusqu'à 40 itérations.
Chaque dose est essayée sur la zone de recherche et sur une **zone brillante**
de même taille, centrée sur des étoiles plus brillantes, si l'image en offre
une. Le premier artefact sur l'une des deux zones arrête la montée. Les plus
fortes doses acceptées sont ensuite confirmées sur l'image entière, avec repli
vers une dose plus faible si un artefact y apparaît
([recherche des itérations et de la largeur](../scripts/postProcess/deconvolution.md#rl-recherche)).

Ces deux moteurs ont été choisis d'après une série d'essai sur dix images
(six galaxies, deux amas d'étoiles, une nébuleuse en émission et un rémanent
de supernova) : la chaîne retenue y comprenait toujours GraXpert, seul ou
suivi de Richardson-Lucy, jamais un autre moteur. Cette série suivait la
recherche réduite décrite plus bas : sur neuf images, seuls GraXpert seul et
ses suites de netteté Siril et Richardson-Lucy ont été évalués. Ce choix ne
garantit donc pas qu'un autre moteur ne ferait pas mieux sur une autre image.
`--restoration-all-engines` essaie aussi les autres moteurs activés. Le mode
`legacy`, possible seulement dans la [variante sans comparaison des
chaînes](#4-variante-sans-comparaison-des-chaînes), essaie lui aussi tous les
moteurs activés, mais Richardson-Lucy n'y est pas activé. Si le moteur par
défaut d'une famille n'est pas disponible, par exemple GraXpert sans ses
poids, les autres moteurs activés de cette famille sont essayés, et le journal
le signale
([détail](../scripts/postProcess/restoration.md#restoration-default-engines)).

Les chaînes comparées sont : l’image inchangée, chaque moteur seul, et chaque
débruitage suivi d’une netteté. L’ordre inverse est une option. Un résultat
commun à plusieurs chaînes n’est calculé qu’une fois. Un moteur absent est
signalé et les autres continuent.

Par défaut, la recherche commence par les débruitages seuls, GraXpert en tête.
Si GraXpert seul est accepté avec un score d'au moins 0,32 (seuil réglable,
`--restoration-early-stop-score`), seules ses suites de netteté
sont encore essayées (Richardson-Lucy par défaut, Siril aussi avec tous les
moteurs). Sinon, seules les suites du
meilleur débruitage seul sont essayées, ou les nettetés seules si aucun
débruitage seul n'est accepté avec un score strictement positif. Voir
[la recherche réduite](../scripts/postProcess/restoration.md#restoration-early-stop).

Une déconvolution creuse souvent, autour des étoiles, un anneau plus sombre
que le ciel. Chaque candidat de Siril et de Richardson-Lucy est donc corrigé
**avant ses mesures** (`--deconvolution-dering`, actif par défaut). La
référence est l'image d'entrée de la netteté : l'image reçue, ou l'image
débruitée dans une chaîne débruitage puis netteté. Autour de chaque étoile du
catalogue de cette entrée, saturées comprises, un pixel devenu plus sombre que
le niveau attendu (fond local plus grain de l'entrée, sans dépasser l'entrée)
y est relevé. Autour des étoiles saturées, dont le sommet plat n'est pas une
PSF, l'entrée est rétablie, avec une transition progressive vers le candidat. Cosmic Clarity n'est pas
corrigé. Les contrôles jugent donc l'image corrigée, et c'est elle qui est
publiée si le candidat est retenu
([méthode et rayons](../scripts/postProcess/deconvolution.md#deconvolution-dering)).

### 3.3. Contrôles

- **Contrôle local** : chaque traitement est comparé à l’image qu’il a reçue.
- **Contrôle final** (`verification_finale/`) : la chaîne complète est comparée à
  l’image d’origine de l’étape.

En mode fiable, le mode par défaut, le contrôle vérifie aussi que le moteur
conserve l'orientation de l'image, ses unités, son WCS (World Coordinate
System : les métadonnées qui relient chaque pixel à sa position dans le ciel)
et les extensions du fichier FITS. Il porte sur une liste précise de clés : un
écart d'arrondi sur une de leurs valeurs numériques est toléré, toute autre
modification, suppression ou ajout d'une de ces clés bloque le candidat ; une
clé ajoutée hors de cette liste ne le bloque pas
([contrôle des métadonnées](../scripts/postProcess/quality-processors.md#metadata-check)).

Les mesures portent sur la finesse et la rondeur des étoiles, les étoiles
retrouvées, le bruit, les anneaux et halos autour des étoiles brillantes, les
copies décalées des étoiles, la hauteur de leurs pics et le signal diffus.
Les étoiles sont repérées par la détection de Siril ; leur finesse est
remesurée avant et après par le même ajustement, propre au projet
([mesures aux positions initiales](../scripts/postProcess/reference-stars.md)).
Une netteté qui dédouble les étoiles, ou qui abaisse le pic des étoiles
brillantes (médiane sur le quart le plus brillant), est rejetée : une netteté
qui conserve la lumière resserre le cœur des étoiles et fait monter leur pic.
Dans une chaîne qui associe débruitage et netteté, le dédoublement est jugé
au contrôle local de la netteté, pas au contrôle final : comparé à l'image
d'origine, non débruitée, le débruitage seul fausse cette mesure. La baisse
des pics est jugée aux deux contrôles
([détail](../scripts/postProcess/deconvolution.md#stellar-ghosts)). Sur une
image couleur, une netteté qui ajoute un liseré coloré au bord des étoiles
brillantes est aussi rejetée : l'écart de teinte ajouté ne doit pas dépasser
0,03 ([mesure, étalonnage et limite](../scripts/postProcess/deconvolution.md#chromatic-fringes)).
En mode fiable, une netteté qui retire de la lumière aux étoiles est rejetée.
Par défaut, les autres mesures de conservation du flux et du signal diffus
sont des diagnostics, sans rejet.

### 3.4. Choix

La chaîne acceptée au meilleur score est retenue si ce score est strictement
positif. Le score récompense la réduction du bruit et l’affinement des étoiles,
et pénalise les anneaux et le bruit ajouté. Il sert à classer les essais ; ce
n’est pas un pourcentage de qualité.

## 4. Variante sans comparaison des chaînes

Avec `--no-restoration-compare-chains`, une netteté est d’abord choisie dans
`01_deconvolution/`, puis un débruitage dans `02_denoise/`.

Références : [qualité et chaînes](../scripts/postProcess/quality.md),
[déconvolution](../scripts/postProcess/deconvolution.md),
[moteurs et orchestration](../scripts/postProcess/restoration.md),
[rapports](../scripts/postProcess/restoration-reports.md).
