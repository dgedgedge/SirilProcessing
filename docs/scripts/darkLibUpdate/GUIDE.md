# Guide Complet - darkLibUpdate.py

[Documentation](../../README.md) › [darkLibUpdate](README.md)

<a id="sommaire-rapide"></a>

## 1. Sommaire rapide

- [Vue d'ensemble](#vue-densemble)
- [Options principales](#options-principales)
- [Exemples d'utilisation](#exemples-dutilisation)
- [Workflow recommandé](#workflow-recommande)
- [Options courtes (raccourcis)](#options-courtes-raccourcis)
- [Configuration par défaut](#configuration-par-defaut)
- [Codes de sortie](#codes-de-sortie)

<a id="vue-densemble"></a>

<a id="vue-d-ensemble"></a>

## 2. Vue d'ensemble

`darkLibUpdate.py` est un outil complet pour créer et maintenir une bibliothèque de master darks pour Siril. Il automatise le regroupement, la validation, l'empilement et la gestion des fichiers dark frames avec des fonctionnalités avancées de validation et de rapport.

<a id="utilisation-de-base"></a>

## 3. Utilisation de base

```bash
python bin/darkLibUpdate.py [OPTIONS]
```

<a id="options-principales"></a>

## 4. Options principales

<a id="r-pertoires-et-fichiers"></a>
<a id="répertoires-et-fichiers"></a>

### 4.1. Répertoires et fichiers

#### `-i, --input-dirs` (Répertoires d'entrée) ⭐⭐⭐
```bash
-i /path/darks1 /path/darks2 /path/darks3
```
- **Description** : Liste des répertoires contenant les fichiers dark à traiter
- **Défaut** : configuration sauvegardée, sinon aucun répertoire
- **Usage** : Spécifie où chercher les fichiers FITS dark à traiter

#### `-d, --dark-library-path` (Bibliothèque de sortie)
```bash
-d /path/to/library
```
- **Description** : Répertoire où sont stockés les master darks
- **Défaut** : configuration sauvegardée, sinon `~/darkLib`
- **Usage** : Destination des master darks créés

#### `-w, --work-dir` (Répertoire de travail)
```bash
-w /tmp/siril_work
```
- **Description** : Répertoire de travail temporaire
- **Défaut** : configuration sauvegardée, sinon `~/tmp/sirilWorkDir`
- **Usage** : Espace temporaire pour les opérations Siril. Chaque groupe est
  empilé dans un sous-dossier `processs/`, supprimé ensuite ; le journal et le
  plan d'appels Siril du groupe (`dark_<groupe>.log`,
  `dark_<groupe>.commands.json`, points de la clé remplacés par `_`) sont
  copiés à la racine du répertoire de travail, même en cas d'échec, et y
  restent.

<a id="configuration-siril"></a>

### 4.2. Configuration Siril

#### `-s, --siril-path` (Exécutable Siril)
```bash
-s /path/to/siril
```
- **Description** : Chemin vers l'exécutable Siril
- **Défaut** : `siril`
- **Usage** : Localisation de Siril si non dans PATH

#### `-m, --siril-mode` (Mode d'exécution)
```bash
-m flatpak    # Par défaut
-m native     # Installation native
-m appimage   # Version AppImage
```
- **Description** : Mode d'exécution de Siril
- **Défaut** : `flatpak`
- **Usage** : Adapte la commande selon l'installation

<a id="validation-et-qualit"></a>
<a id="validation-et-qualité"></a>

### 4.3. Validation et qualité ⭐⭐⭐

#### `-v, --validate-darks` (Validation intelligente)
```bash
-v                    # Active la validation
--no-validate-darks   # Désactive la validation
```
- **Description** : Valide les fichiers darks pour détecter les capots ouverts
- **Défaut** : `True` (activé même sans configuration sauvegardée). Une valeur
  `false` sauvegardée reste respectée ; `--no-validate-darks` désactive le contrôle
  pour l’exécution courante.
- **Fonctionnement** : 
  - Test 1 : médiane au plus `--max-median-adu` (200 ADU) ; ce seuil est
    absolu dans la bibliothèque. Pour les masters de niveau compilés par
    `lightProcess`, il porte sur l'écart à la médiane du master bias compatible
    quand il en existe un ([détail](ROBUST_STATISTICS_UPDATE.md#mediane-au-dessus-du-bias))
  - Test 2 : pixels chauds (au-dessus de moyenne + 3 σ) au plus
    `--max-hot-pixels-percent` (1 %)
  - Test 3 : uniformité du fond, écart entre blocs d'une grille 16 × 16
    rapporté au bruit des pixels, au plus `--max-background-variation` (0,5)
  - Rejet automatique des darks suspects
  - **Optimisé** : Validation seulement si master dark à mettre à jour
- **Référence** : [validation des darks](ROBUST_STATISTICS_UPDATE.md)

#### `-R, --report` (Rapport de traitement)
```bash
-R              # Génère un rapport détaillé
--no-report     # Pas de rapport
```
- **Description** : Génère un rapport détaillé du traitement effectué
- **Défaut** : `True` (activé par configuration)
- **Contenu** :
  - Master darks mis à jour
  - Fichiers rejetés avec raisons détaillées
  - Statistiques globales
  - État de la bibliothèque complète

<a id="param-tres-d-empilement"></a>
<a id="paramètres-dempilement"></a>

### 4.4. Paramètres d'empilement

#### `-r, --rejection-method` (Méthode de rejet)
```bash
-r winsorizedsigma    # Par défaut - Robuste
-r sigma              # Sigma classique
-r minmax             # Min/Max
-r percentile         # Percentiles
-r none               # Aucun rejet
```
- **Description** : Méthode de rejet pour Siril
- **Défaut** : `winsorizedsigma`
- **Usage** : Contrôle la robustesse de l'empilement

#### `--rejection-param1, --rejection-param2` (Paramètres de rejet)
```bash
--rejection-param1 3.0    # Premier seuil
--rejection-param2 3.0    # Second seuil
```
- **Description** : Paramètres numériques pour la méthode de rejet
- **Défaut** : `3.0` pour les deux
- **Usage** : Ajuste la sensibilité du rejet

#### `--stack-method` (Méthode d'empilement)
```bash
--stack-method average    # Par défaut - Moyenne avec rejet
--stack-method median     # Médiane (plus robuste)
```
- **Description** : Algorithme d'empilement
- **Défaut** : `average`
- **Usage** : `median` pour données très bruitées

#### `-o, --output-norm` (Normalisation)
```bash
-o noscale      # Par défaut - Aucune normalisation
-o addscale     # Normalisation additive
-o rejection    # Normalisation par rejet
```
- **Description** : Méthode de normalisation pour Siril
- **Défaut** : `noscale`
- **Usage** : Généralement `noscale` pour les darks

<a id="param-tres-de-regroupement"></a>
<a id="paramètres-de-regroupement"></a>

### 4.5. Paramètres de regroupement

<a id="cle-de-groupe"></a>

Les darks sont regroupés par caméra, groupe de température, pose, gain arrondi
à l'entier, offset et binning. Le groupe de température de centre `c` réunit les
températures de `[c − l/2 ; c + l/2[`, `l` étant la largeur `-t` (1 °C par
défaut) : −9,5 °C appartient au groupe `T-9.0`. La clé de groupe donne le nom du master,
`<clé>.fit` :

```text
<CAMÉRA>_T<température>_E<pose>_G<gain>_O<offset>_B<binning>
TestCamera_T-8.0_E60_G0_O35_B1x1.fit
```

L'offset vient du mot-clé `OFFSET`, arrondi à l'entier ; sans ce mot-clé (ou
avec une valeur illisible), le segment `_O<offset>` est omis
(`TestCamera_T-8.0_E60_G0_B1x1.fit`). Un master créé ou mis à jour reçoit
l'`OFFSET` de ses darks dans son en-tête, avec les autres métadonnées du groupe.

Au démarrage, après la sauvegarde `-S`, le contrôle de Siril et la création des
dossiers, mais avant tout traitement (y compris `-L`), les masters du
répertoire de la bibliothèque (premier niveau seulement) sont renommés d'après
la clé de leur en-tête, avec la précision de température courante. Seul le nom
change ; un nom cible déjà pris n'est jamais écrasé (avertissement, fichier
laissé en place). Avec `-D`, les renommages sont seulement annoncés au niveau
INFO (« Renommage prévu du master dark »). Un master dont l'en-tête n'a pas
d'`OFFSET` garde un nom sans offset : un groupe de darks portant `OFFSET` ne le
reconnaît pas et produit un nouveau master. Un master sans métadonnées
thermiques valides n'est pas renommé (avertissement « non qualifié ») ; son
manifeste suit le master renommé.

<a id="metadonnees-thermiques"></a>

**Métadonnées thermiques.** Selon
[SPEC-001](../../specifications/SPEC-001_COMPATIBILITE_THERMIQUE_DARKS_LIGHTS.md),
chaque master enregistre les températures réelles des darks admis à
l'empilement, après validation :

| Mot-clé FITS | Contenu |
|---|---|
| `TEMPNOM` | Centre du groupe de température (`CCD-TEMP` porte la même valeur) |
| `TEMPMIN`, `TEMPMAX` | Températures extrêmes des darks contributeurs |
| `TEMPMEAN`, `TEMPSTD` | Moyenne et écart-type (population) de ces températures |
| `NDARKS` | Nombre de darks contributeurs |
| `TEMPSCHV` | Version du schéma (1) |

Le manifeste `<master>.thermal.json`, à côté du master, liste chaque dark
contributeur (chemin, température d'origine, date, taille et date de
modification) et les caractéristiques d'acquisition. `lightProcess` ne retient
jamais un master sans ces mots-clés ou aux bornes incohérentes : un master
existant dans ce cas est reconstruit au passage suivant, quelle que soit sa
date, si ses darks sources sont encore fournis. Sinon, il reste en place, non
qualifié, et `-L` l'indique.

#### `-t, --temperature-precision` (Largeur des groupes de température) ⭐⭐
```bash
-t 0.5    # Groupes de 0,5 °C
-t 1.0    # Par défaut
```
- **Description** : Largeur des groupes de température des darks, strictement
  positive
- **Défaut** : `1.0°C`
- **Cohérence** : même défaut dans `lightProcess`. La largeur organise la
  bibliothèque ; elle ne décide pas de la compatibilité avec les lights, qui
  compare les températures réelles des darks (`--temperature-tolerance` de
  `lightProcess`).
- **Changement de largeur** : les clés de groupe changent ; les masters
  existants aux anciennes clés restent en place.

#### `-a, --max-age` (Âge maximum)
```bash
-a 182    # Par défaut - 6 mois
-a 30     # 1 mois seulement
-a 365    # 1 an
```
- **Description** : Écart maximum en jours entre darks d'un groupe
- **Défaut** : `182` jours (6 mois)
- **Usage** : Filtre les darks trop anciens

#### `-c, --cfa` (Images couleur)
```bash
-c    # Images couleur (CFA)
```
- **Description** : Indique des images couleur (Color Filter Array)
- **Défaut** : `False` (monochrome)
- **Usage** : Nécessaire pour appareils couleur non défiltés

<a id="modes-d-op-ration"></a>
<a id="modes-dopération"></a>

### 4.6. Modes d'opération

#### `-L, --list-darks` (Lister la bibliothèque)
```bash
-L
```
- **Description** : Liste tous les master darks disponibles
- **Usage** : Inspection de la bibliothèque existante
- **Sortie** : Tableau détaillé avec caractéristiques, dont l'offset (`N/A`
  s'il manque) ; sous chaque master, son fichier et la plage de températures de
  ses darks, ou « non qualifié » avec le motif

#### `-D, --dummy` (Mode test)
```bash
-D
```
- **Description** : Analyse sans exécuter Siril
- **Usage** : Test de configuration et du regroupement ; s'arrête avant la
  validation et Siril
- **Sécurité** : Aucune modification des fichiers ; les renommages de masters
  sont seulement annoncés

#### `-f, --force-recalc` (Force recalcul)
```bash
-f
```
- **Description** : Force la recréation de tous les master darks
- **Usage** : Test de nouveaux paramètres, mise à jour forcée
- **Attention** : Ignore les dates de modification

<a id="configuration-et-logs"></a>

### 4.7. Configuration et logs

#### `-S, --save-config` (Sauvegarde configuration) ⭐⭐
```bash
-S
```
- **Description** : Sauvegarde la configuration pour usage futur
- **Fichier** : `~/.siril_darklib_config.json`
- **Contenu** : Tous les paramètres courants
- **Usage** : Personnalisation permanente

#### `-l, --log-level` (Niveau de journalisation)
```bash
-l DEBUG      # Maximum de détails
-l INFO       # Informations importantes
-l WARNING    # Par défaut - Avertissements
-l ERROR      # Erreurs seulement
-l CRITICAL   # Critique seulement
```
- **Description** : Contrôle la verbosité des logs
- **Défaut** : `WARNING`
- **Usage** : `DEBUG` pour diagnostique, `INFO` pour suivi détaillé

#### `--log-skipped` (Log fichiers ignorés)
```bash
--log-skipped
```
- **Description** : Log les fichiers ignorés (non-DARK, invalides)
- **Usage** : Diagnostique des problèmes de fichiers

<a id="exemples-dutilisation"></a>

<a id="exemples-d-utilisation"></a>

## 5. Exemples d'utilisation

<a id="configuration-initiale"></a>

### 5.1. Configuration initiale
```bash
# Setup complet avec validation et rapport
python bin/darkLibUpdate.py \
    -i /observatory/darks \
    -d ~/darkLibrary \
    -v -R \
    -t 0.1 \
    -S
```

<a id="utilisation-quotidienne"></a>

### 5.2. Utilisation quotidienne
```bash
# Avec configuration sauvegardée
python bin/darkLibUpdate.py -i /new/session/darks

# Ou utilisation des répertoires par défaut
python bin/darkLibUpdate.py
```

<a id="mode-diagnostic"></a>

### 5.3. Mode diagnostic
```bash
# Test avec logs détaillés
python bin/darkLibUpdate.py \
    -i /problem/darks \
    -D -v -R \
    -l DEBUG \
    --log-skipped
```

<a id="traitement-en-lot"></a>

### 5.4. Traitement en lot
```bash
# Plusieurs sessions
python bin/darkLibUpdate.py \
    -i /session1/darks /session2/darks /session3/darks \
    -v -R
```

<a id="mise-jour-forc-e"></a>
<a id="mise-à-jour-forcée"></a>

### 5.5. Mise à jour forcée
```bash
# Nouveaux paramètres d'empilement
python bin/darkLibUpdate.py \
    -f \
    -r sigma \
    --rejection-param1 2.5 \
    -v -R
```

<a id="workflow-recommande"></a>

<a id="workflow-recommand"></a>
<a id="workflow-recommandé"></a>

## 6. Workflow recommandé

<a id="1-configuration-initiale-une-fois"></a>

### 6.1. 1. Configuration initiale (une fois)
```bash
python bin/darkLibUpdate.py \
    -d ~/MasterDarks \
    -v -R \
    -t 0.2 \
    -S
```

<a id="2-usage-r-gulier"></a>
<a id="2-usage-régulier"></a>

### 6.2. 2. Usage régulier
```bash
# Traitement automatique
python bin/darkLibUpdate.py -i /new/darks

# Avec rapport détaillé
python bin/darkLibUpdate.py -i /new/darks -R
```

<a id="3-maintenance"></a>

### 6.3. 3. Maintenance
```bash
# Inspection bibliothèque
python bin/darkLibUpdate.py -L

# Nettoyage/mise à jour
python bin/darkLibUpdate.py -f -R
```

<a id="fonctionnalit-s-avanc-es"></a>
<a id="fonctionnalités-avancées"></a>

## 7. Fonctionnalités avancées

<a id="validation-intelligente"></a>

### 7.1. Validation intelligente ⭐⭐⭐
- **Détection automatique** des darks pris capot ouvert
- **Analyse statistique** : médiane, pixels chauds, uniformité du fond
  ([détail](ROBUST_STATISTICS_UPDATE.md))
- **Optimisation** : Validation seulement si nécessaire
- **Traçabilité** : Raisons détaillées des rejets

<a id="rapport-consolid"></a>
<a id="rapport-consolidé"></a>

### 7.2. Rapport consolidé ⭐⭐⭐
- **Masters mis à jour** avec statistiques
- **Fichiers rejetés** avec détails techniques
- **État bibliothèque** complète
- **Statistiques globales** de réussite

<a id="configuration-persistante"></a>

### 7.3. Configuration persistante ⭐⭐
- **Sauvegarde automatique** des préférences
- **Restauration** au démarrage
- **Options courtes** pour usage fréquent
- **Flexibilité** : Override ponctuel possible

<a id="gestion-d-interruption"></a>
<a id="gestion-dinterruption"></a>

### 7.4. Gestion d'interruption ⭐
- **Interruption propre** (Ctrl+C)
- **Nettoyage automatique** des fichiers temporaires
- **Message informatif** sans stack trace
- **Reprise possible** après interruption

<a id="options-courtes-raccourcis"></a>

## 8. Options courtes (raccourcis)

| Courte | Longue | Description |
|--------|--------|-------------|
| `-i` | `--input-dirs` | Répertoires d'entrée |
| `-d` | `--dark-library-path` | Bibliothèque de sortie |
| `-w` | `--work-dir` | Répertoire de travail |
| `-s` | `--siril-path` | Exécutable Siril |
| `-m` | `--siril-mode` | Mode Siril |
| `-S` | `--save-config` | Sauvegarde config |
| `-D` | `--dummy` | Mode test |
| `-l` | `--log-level` | Niveau de log |
| `-L` | `--list-darks` | Liste bibliothèque |
| `-a` | `--max-age` | Âge maximum |
| `-c` | `--cfa` | Images couleur |
| `-o` | `--output-norm` | Normalisation |
| `-r` | `--rejection-method` | Méthode de rejet |
| `-t` | `--temperature-precision` | Précision température |
| `-f` | `--force-recalc` | Force recalcul |
| `-v` | `--validate-darks` | Validation |
| `-R` | `--report` | Rapport |

<a id="configuration-par-defaut"></a>

<a id="configuration-par-d-faut"></a>
<a id="configuration-par-défaut"></a>

## 9. Configuration par défaut

Le fichier `~/.siril_darklib_config.json` contient :
```json
{
  "dark_library_path": "/home/user/MasterDarks",
  "work_dir": "/tmp/sirilWorkDir",
  "validate_darks": true,
  "report": true,
  "temperature_precision": 1.0,
  "rejection_method": "winsorizedsigma",
  "stack_method": "average",
  "input_dirs": ["/path/to/darks"]
}
```

<a id="codes-de-sortie"></a>

## 10. Codes de sortie

- **0** : Succès
- **1** : Interruption utilisateur (Ctrl+C)
- **1** : Erreur d'exécution

Un échec de Siril pendant l'empilement d'un groupe lève une erreur qui arrête
le traitement : les groupes suivants ne sont pas traités, le message
`Erreur inattendue: Erreur critique : l'exécution du script Siril a échoué pour
le groupe <groupe>…` est journalisé et le code de sortie vaut 1. Le dossier
`processs/` du groupe est alors conservé pour inspection, avec le journal Siril
copié dans le répertoire de travail.

Cette documentation couvre toutes les fonctionnalités avancées ajoutées au système de gestion des master darks ! 🎯

---
