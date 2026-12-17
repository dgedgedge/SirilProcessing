# Filtres multibandes

[Documentation](../../README.md) › [lightProcess](README.md)

Étape du processus : [01 — calibration](../../process/01_calibration.md).
Exigences : [SPEC-002](../../specifications/SPEC-002_FILTRES_MULTIBANDES.md).

Avec une caméra couleur, un filtre multibande ne laisse passer que quelques
raies. `lightProcess` peut alors adapter la reconstruction des couleurs au
filtre déclaré. Sans déclaration, le traitement historique (dématriçage RGB)
s’applique sans changement.

<a id="declarer-le-filtre"></a>

## 1. Déclarer le filtre

Deux moyens, cumulables :

- l’option `--filter FILTRE`, valable pour toutes les sessions de la commande ;
- un fichier `filter.txt` placé dans le répertoire d’une session, d’un panneau
  (avec `--mosaic`) ou de l’objet.

`FILTRE` est l’identifiant ou un alias du catalogue (voir
[`--list-filters`](#catalogue)). La comparaison ignore la casse ;
espaces, soulignés et points valent des tirets : `L_eXtreme`, `l-extreme` et
`--filter "Optolong L-eXtreme"` désignent `optolong-l-extreme`.

`filter.txt` contient **une seule valeur**, sans espace ; lignes vides et
espaces autour sont ignorés. `Optolong L-eXtreme` y compte pour deux valeurs
et est refusé : écrire `optolong-l-extreme` ou `l-extreme`.

```text
NGC6960/                 ← objet
  filter.txt             ← l-extreme : filtre par défaut des sessions
  nuit_1/
    light/
  nuit_2/
    filter.txt           ← l-ultimate : remplace celui de l’objet
    light/
  nuit_3/
    filter.txt           ← l-pro
    light/
```

Le mot-clé FITS `FILTER` des poses n’est pas lu : aucun filtre n’est choisi
implicitement d’après les métadonnées. `--filter` n’est pas mémorisé par
`-S/--save-config`.

## 2. Résolution et validation

Le filtre de chaque session est résolu après la
[validation de la structure](SESSIONS.md#2-structures-admises) et avant tout
calcul. La déclaration la plus proche l’emporte :

1. `filter.txt` de la session ;
2. celui du panneau, en mosaïque ;
3. celui de l’objet ;
4. aucun : traitement historique.

Les fichiers des niveaux supérieurs sont lus même quand une déclaration plus
proche l’emporte : un fichier invalide est signalé à tout niveau.
`--filter`, s’il est donné, s’applique à toutes les sessions, mais ne doit
contredire, pour aucune session, la déclaration retenue. Tous les écarts sont
listés ensemble et la commande se termine avec le code 1, sans calcul : valeur
inconnue, fichier vide, illisible ou à plusieurs valeurs, contradiction.

```text
Déclaration de filtre invalide :
  - /donnees/NGC6960/nuit_2/filter.txt : une seule valeur attendue, 2 trouvées
  - /donnees/NGC6960/nuit_1 : --filter optolong-l-ultimate contredit /donnees/NGC6960/filter.txt (optolong-l-extreme)
```

Le journal indique, pour chaque session déclarée, le filtre, la source de sa
déclaration (`--filter` ou chemin du `filter.txt`), le profil et la stratégie
appliquée, puis les limitations du profil :

```text
Filtre de /donnees/NGC6960/nuit_1 : optolong-l-extreme (/donnees/NGC6960/filter.txt) ; profil ha-oiii ; stratégie r-gb-extraction
```

<a id="catalogue"></a>

## 3. Catalogue et profils

`./bin/lightProcess.sh --list-filters` affiche le catalogue et se termine avec
le code 0, sans répertoire d’entrée ni traitement. Pour chaque filtre : nom
commercial, alias, bandes publiées, profil, traitement appliqué, limitations
et notes. Une bande sans centre ou largeur publiés de façon concordante est
affichée sans valeur.

Le catalogue est le fichier de données
[`lib/multiband_filters.json`](../../../lib/multiband_filters.json). Il contient
des références Optolong, Askar et Antlia et six profils, partagés par
plusieurs filtres :

| Profil | Stratégie | Composantes (rouge ; bleu-vert) | État dans le catalogue |
|---|---|---|---|
| `ha-oiii` | extraction R/GB | `Ha` ; `OIII` | activé ; validé sur données réelles avec l’Optolong L-eXtreme (note de sa fiche) |
| `sii-oiii` | extraction R/GB | `SII` ; `OIII` | activé, non essayé sur données réelles |
| `ha-oiii-hbeta` | extraction R/GB | `Ha` ; `OIII+Hb` (mélange) | activé, non essayé sur données réelles |
| `ha-sii-oiii` | extraction R/GB | `Ha+SII` (mélange) ; `OIII` | activé, non essayé sur données réelles |
| `sii-hbeta` | extraction R/GB | `SII` ; `Hb` | **désactivé** : traitement RGB historique |
| `broadband-rgb` | RGB | — | traitement RGB historique |

« Activé » signifie que le code applique la stratégie, pas qu’elle est
validée. `--list-filters` n’a pas de champ de validation : seule la note de
la fiche du filtre validé la mentionne. Un profil
désactivé garde sa stratégie dans le catalogue, mais le traitement RGB
historique s’applique, avec la limitation dans le journal. Une composante
« mélange » réunit des raies que les photosites ne séparent pas ; elle est
signalée par `(mélange)` dans `--list-filters`, par `COMPMIX` dans l’en-tête
des couches et par `mixed` dans les rapports.

Le catalogue est validé à la lecture : stratégie connue, deux composantes
`red` et `blue_green` pour une extraction R/GB, identifiants et alias uniques
une fois normalisés. Un catalogue incohérent arrête la commande. Ajouter un
filtre consiste à ajouter une entrée (`id`, `manufacturer`, `name`,
`aliases`, `profile`, `bands`, `references`, `notes`) qui désigne un profil
existant ; `null` signale une valeur non publiée.

<a id="filtres-differents"></a>

## 4. Sessions de filtres différents

Deux sessions ne sont empilées ensemble que si elles ont le même filtre, ou
toutes deux aucun. Les sessions sont regroupées par filtre résolu, dans l’ordre
de leur première session :

- **un seul groupe** : traitement et sorties habituels, sous le nom de l’objet ;
- **plusieurs groupes** : chaque groupe est traité comme un objet distinct,
  jusqu’au rendu final, sous `<objet>_<filtre>` ou `<objet>_sans-filtre`
  (`<filtre>` est l’identifiant du catalogue). Avec `--output-name NOM`, le
  suffixe s’ajoute à `NOM`.

Pour l’exemple du [paragraphe 1](#declarer-le-filtre), trois groupes donnent
`NGC6960_optolong-l-extreme/`, `NGC6960_optolong-l-ultimate/` et
`NGC6960_optolong-l-pro/`. Les composantes de filtres différents ne sont jamais
fusionnées automatiquement.

En mosaïque, chaque groupe doit couvrir au moins deux panneaux ; sinon ce
groupe est refusé (code 1), les autres sont traités. Les dossiers de
calibration de l’objet et des panneaux servent à tous les groupes : leurs
masters de niveau sont compilés dans l’arborescence de chaque groupe, donc
recalculés par groupe. Le code de retour vaut 1 si un groupe échoue.

## 5. Traitement selon le profil

| Stratégie appliquée | Calibration | Empilement | Photométrie (03) |
|---|---|---|---|
| RGB (profil RGB ou désactivé) | inchangée | inchangé | SPCC habituel |
| Extraction R/GB | CFA conservé, sans `-debayer` | [extraction R/GB](filter/stacking/RGB_EXTRACTION.md), composite HOO et deux couches | [fond neutralisé, sans SPCC](../postProcess/photometry.md#composite-rgb-des-filtres-etroits) |

Pour l’extraction R/GB, la calibration omet `-debayer` quel que soit le mode
Drizzle ; des poses calibrées en cache déjà dématricées sont recalibrées. Les
critères de choix des darks et des flats ne dépendent pas du filtre. Les flats
ne sont pas contrôlés : ils doivent avoir été pris avec le même filtre. Avec un
flat, `calibrate` garde `-equalize_cfa`, qui égalise selon Siril les niveaux
moyens des couleurs du master flat : en principe, le flat corrige le
vignetage et les poussières sans modifier le rapport global entre composantes
rouge et bleu-verte, qui reste celui des photosites. Cet effet n’a pas été
mesuré.

Le filtre, le profil, la stratégie, les composantes et, pour l’extraction, la
version de la composition entrent dans les réglages mémorisés du stack
(`settings.multiband_filter` de `stack_combined.drizzle.json`). Changer de
filtre ou de profil reconstruit donc le stack ; déplacer un `filter.txt` sans
changer de filtre ne le reconstruit pas. La source de la déclaration figure
seulement dans le journal.

## 6. Limites

- Les photosites R, G et B ne sont pas des filtres spectraux idéaux : une
  part de Hα atteint les photosites G et B, et OIII les photosites R. Les
  composantes ne sont pas des séparations spectrales exactes.
- Le rapport d’intensité entre composantes n’est pas étalonné.
- Seul le profil `ha-oiii` a été essayé sur données réelles, et validé avec
  l’Optolong L-eXtreme seulement (note de sa fiche). Voir
  [l’état de la validation](../../specifications/SPEC-002_FILTRES_MULTIBANDES.md#etat-de-mise-en-oeuvre).
- La composition automatique de palettes à partir de plusieurs filtres n’est
  pas proposée.
