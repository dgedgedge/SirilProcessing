# Délégation `board delegate` : modèle local et Codex

[Documentation](../README.md) › [Agents](README.md) › Délégation

## 1. Objectif et prérequis

La délégation confie des tâches bornées (message de commit, synthèse de diff,
prélecture, brouillon) à un moteur moins coûteux que l'assistant : un modèle de
langage local, ou [Codex](#21-moteur-codex) (OpenAI) pour les prélectures. Son but
est d'économiser les tokens des assistants. Le résultat est contrôlé sans LLM et
reste une proposition : il ne vaut ni relecture ni validation. Ce qui se délègue
est fixé par `AGENTS.md` (§ Délégation).

Elle est facultative : sans moteur local ni Codex activé, chaque demande rend la
main à l'assistant. Prérequis du moteur local : Linux, un serveur HTTP compatible
OpenAI (`chat/completions` en flux, réponse JSON contrainte par schéma) et la
[réservation du GPU](../scripts/postProcess/gpu-lease.md). `nvidia-smi` est utilisé
s'il existe. L'évaluation des tâches `test-draft` et `code-draft` exige `bwrap`.
Prérequis de Codex : le programme `codex`, connecté à un compte, dont les appels
consomment le quota.

| Fichier | Contenu |
|---|---|
| `.agents/delegation.toml` | Politique : tâches, rôles, moteurs, limites, schémas |
| `.agents/eval/cases.toml` | Cas d'évaluation |
| `.agents/agentboard/delegate.py` | Choix du moteur, contexte, contrôles, écriture |
| `.agents/agentboard/engine.py` | Configuration de la machine et client HTTP |
| `.agents/agentboard/codex.py` | Moteur Codex : configuration, appel isolé |
| `.agents/agentboard/bench.py` | Évaluation |

## 2. Moteurs et déroulement

La politique est commune à tous les assistants et à tous les modèles. Chaque tâche
donne l'ordre d'essai des moteurs :

- `deterministic` : texte établi sans LLM ;
- `codex` : Codex d'OpenAI, s'il est activé ([2.1](#21-moteur-codex)) ;
  seulement `code-prereview` et `doc-prereview`, avant le moteur local ;
- `local` : moteur configuré sur la machine ;
- `remote` : la main est rendue à l'assistant, avec le rôle à appliquer.

Le moteur local est utilisé si toutes ces conditions sont réunies, dans cet ordre :

1. il est configuré, sans `enabled = false` ;
2. `board bench` a validé la tâche, pour ce modèle et cette version de la tâche ;
3. la tâche reste utile : dès 4 productions notées ou refusées parmi les 10
   dernières, au moins la moitié sont `accepted` ou `edited` ;
4. les verrous GPU sont accessibles, la place d'inférence est obtenue avant
   `queue_seconds` et aucun traitement ne tient la priorité ;
5. aucun autre processus CUDA n'est signalé par `nvidia-smi`.

Pendant la requête, la priorité des traitements est relue toutes les 0,5 s et les
processus CUDA toutes les 2 s. Si le GPU est réclamé, la connexion est fermée et la
production abandonnée. La réponse est ensuite contrôlée ; une réponse refusée est
renvoyée une fois au modèle avec ses anomalies (`attempts = 2`).

GPU occupé : `on_busy` vaut `remote` pour toutes les tâches ; avec `defer`, la
demande serait différée. Une demande différée est rejouée par `board pending` pendant 7 jours, dans l'ordre
d'arrivée, jusqu'à la première encore différée ; celle-ci donne une nouvelle demande,
qui repart pour 7 jours. Une erreur du moteur (HTTP, délai, flux interrompu) ou des
verrous inaccessibles rendent `remote`.

Une connexion perdue avant le premier token est reprise une seule fois : llama.cpp peut
s'arrêter en rechargeant un modèle endormi, puis son service le relance. L'attente dure
30 s au plus, dans le délai total de la requête, et cède à un traitement. Une
reprise aboutie est notée dans `board runs N`.

### 2.1. Moteur Codex

Codex n'est utilisé que si la table `[codex]` de `engine.toml`
([6.1](#61-moteur-de-la-machine)) contient `enabled = true`, indépendamment du
moteur local, et seulement pour les tâches dont `engines` le cite : `code-prereview`
et `doc-prereview`, dans l'ordre `codex`, `local`, `remote`.

Il n'est pas soumis à `board bench`, chaque évaluation consommant le quota du
compte, mais il l'est au suivi d'efficacité (condition 3 ci-dessus), avec une
empreinte distincte de celle du moteur local. La consigne (mission du rôle, contexte,
consignes de la tâche, puis « N'utilise aucun outil. Réponds uniquement par l'objet
JSON demandé. ») est passée sur l'entrée standard de `codex exec`, avec le schéma
JSON de la tâche. La réponse subit les contrôles du moteur local et une correction
au plus (`attempts = 2`).

| Cas | Suite |
|---|---|
| Codex non activé | Moteur suivant |
| Configuration invalide, exécutable introuvable, tâche jugée inefficace | Moteur suivant ; motif reporté |
| Premier appel en échec : délai, erreur signalée, réponse vide, quota épuisé | Moteur suivant ; motif reporté |
| Réponse refusée après correction, ou correction en échec | `invalid` : l'assistant fait la tâche |
| Réponse acceptée | `ok`, avec durée et tokens Codex |

Un motif reporté s'ajoute, préfixé de `codex :`, au motif d'un `remote` ultérieur.
Le quota épuisé est reconnu aux messages de limite d'usage ou de débit, de quota,
d'erreur 429 (« too many requests »), de crédits ou de solde insuffisant
(« insufficient »).

Codex est un agent ; il est lancé isolé :

- session non conservée (`--ephemeral`), bac à sable en lecture seule, sans
  approbation demandée ;
- configuration de l'utilisateur et règles ignorées (`--ignore-user-config`,
  `--ignore-rules`), `AGENTS.md` du projet non lu (`project_doc_max_bytes=0`),
  recherche web désactivée ;
- fonctions désactivées (`codex.DISABLED`) : shell, exécution unifiée et
  exécution de code, lecture et génération d'images, sous-agents, applications,
  greffons, navigateurs, contrôle de l'ordinateur, automatisation locale,
  installation de dépendances, suggestions d'outils, crochets et mémoires. Essai
  réel du 10/12/2026 (Codex 0.176) : exécuter une commande et lire un fichier
  sont impossibles ; restent des outils de coordination entre agents, soumis à
  la même configuration. Une nouvelle version de Codex peut ajouter des outils :
  la liste est à revoir à chaque mise à jour ;
- répertoire de travail vide, dans un dossier jetable de `tmp/codex-delegate/`
  supprimé après l'appel.

Cette isolation repose sur ces options de Codex ; les tests vérifient la ligne de
commande construite, pas leur effet dans chaque version de Codex. Coût observé :
environ 10 000 à 13 000 tokens d'entrée par appel, décomptés du compte.

### 2.2. Relecture confiée à Codex : `board review-codex`

Le rôle `process-reviewer` est appliqué par Codex (ChatGPT), et non par
l'assistant, avec la commande :

```bash
.agents/bin/board review-codex <id> [--base <révision>]
```

`<id>` est une relecture (`review`) ouverte. La commande peut durer jusqu'à
`review_seconds` (20 minutes par défaut) : l'assistant la lance en arrière-plan,
car ses commandes au premier plan sont interrompues plus tôt.

Contrairement à une prélecture, la
réponse de Codex est un verdict de relecture, consigné au nom de
`codex/process-reviewer` : les rôles sont indépendants des moteurs
(`AGENTS.md`). Seuls les rôles de `review_codex.ROLES` sont admis, aujourd'hui
`process-reviewer`.

1. La commande assemble le contexte : toutes les pages de `docs/process/`, les
   pages Markdown de la relecture, en entier et numérotées par ligne ; pour les
   autres fichiers de la relecture, leur différence depuis `--base` (défaut : le
   dernier commit sans préfixe `wip:`), ou leur contenu s'ils ne sont pas suivis ;
   un fichier supprimé est transmis par sa différence ; le résultat de `doccheck`
   sur ces pages. Les images FITS et XISF, les journaux et tout fichier binaire
   (octet nul dans ses 8 premiers Kio) sont seulement nommés. Un secret apparent
   ou plus de 400 000 caractères (environ 110 000 tokens) rendent la main sans
   appeler Codex. Des fichiers modifiés depuis la demande sont refusés (code 2).
2. Codex reçoit les consignes de la commande, le fichier du rôle en entier, la
   relecture et ce contexte, dans l'isolement de la [section 2.1](#21-moteur-codex) :
   sans shell, dans un dossier vide. Le délai est `review_seconds`
   ([6.1](#61-moteur-de-la-machine)).
3. La réponse, contrainte par un schéma JSON, donne `verdict` (`approve` ou
   `changes`), au plus 12 constats (`page`, `line`, `reader` : `non-spécialiste`,
   `expert` ou `tous`, `defect`, `proposal`) et `checks`. Un constat est écarté
   si sa page n'a pas été transmise, si sa ligne est hors de la page (la ligne qui suit la dernière est admise,
   pour un ajout en fin de page) ou si un champ
   est mal formé ; le constat consigné compte les écartés par motif. Un accord
   accompagné de constats retenus devient `changes`. Une réponse dont aucun
   constat n'est retenu alors qu'elle en donne, ou qui demande des corrections
   sans constat, est invalide : un accord n'est jamais consigné quand Codex a
   signalé un défaut. Aucune correction n'est redemandée à Codex.
4. Le verdict est consigné comme celui d'un relecteur : un accord exige des
   fichiers inchangés depuis la demande ; six refus bloquent la relecture. Le
   constat donne les remarques `page:ligne [lecteur] défaut → proposition`, borné
   à 4 000 caractères sans perdre la ligne qui désigne la réponse complète. Celle-ci,
   avec les tokens consommés, est écrite dans
   `tmp/codex-review/<id>-<date>.json`, hors Git.

| Code de sortie | Suite |
|---|---|
| 0 | Verdict consigné. Remarques : à traiter par `doc-writer` |
| 3 (`remote`) | Codex désactivé ou mal configuré, quota épuisé, connexion perdue ou autre erreur, délai dépassé, réponse invalide, contexte refusé : l'assistant applique le rôle (sous-agent `process-reviewer`) |
| 2 | Erreur d'usage : rôle non admis, base inconnue, élément qui n'est pas une relecture à relire, fichiers modifiés depuis la demande (avant l'appel, ou pendant : la réponse reste alors dans `tmp/codex-review/`) |

Cette relecture n'est pas enregistrée dans les délégations (`board runs`,
`board delegation`) : son coût n'apparaît que dans le fichier de réponse.

## 3. Tâches

| Tâche | Rôle | Contexte | Contrôle de la réponse |
|---|---|---|---|
| `handoff` | `main` | État Git et tableau | Aucun : `deterministic` seulement |
| `commit-message` | `main` | Diff | Sujet de 10 à 72 caractères, puces, anglais, fichiers cités présents, tests cités seulement si un chemin ou une ligne modifiée en parle, exécution affirmée refusée selon sa tournure |
| `change-summary` | `main` | Diff | Fichiers tous présents dans le diff |
| `analysis` | `main` | Fichiers, question | Au moins une citation exacte, ou `INCONNU` |
| `code-prereview` | `code-reviewer` | Fichiers | Constats sans citation exacte écartés |
| `doc-prereview` | `doc-reviewer` | Page puis code | Constats sans citation exacte écartés |
| `doc-draft` | `doc-writer` | Section puis code | Titre conservé, une section, références connues, allongement borné, vérifications inventées refusées selon leur tournure |
| `test-draft` | `main` | Fichiers, demande | Python analysable, au moins deux tests distincts, une vérification |
| `code-draft` | `main` | Un fichier, demande | Remplacements uniques, Python compilable |

L'allongement admis pour `doc-draft` est de 1,6 fois la section plus 400 caractères.
Une citation est comparée aux espaces près au fichier annoncé ; elle compte au moins
4 caractères. Les contrôles portent sur la forme : le fond reste à vérifier. Le refus
d'une exécution ou d'une vérification inventée ne reconnaît que des tournures usuelles
(« All tests pass », « Verified manually », « vérifié par … », « a été vérifié ») : ce
n'est pas une garantie. « est vérifié par … » décrit un comportement et reste admis.

Toute tâche non `handoff` se termine par `remote` et déclare le schéma JSON imposé au
moteur. `board_delegate` et `board delegate` prennent les mêmes arguments :

| Argument | Emploi |
|---|---|
| `task` | Tâche |
| `paths` | Fichiers, ou `fichier.py::nom` pour une fonction ou une classe ; facultatif pour un diff |
| `text` | Question ou demande |
| `target` | Titre de la section, pour `doc-draft` |
| `base`, `staged` | Révision du diff (défaut `HEAD`) ; index plutôt que disque |
| `item` | Élément du tableau rattaché |

`base` doit être une révision Git existante : une autre valeur, option de Git
comprise, est refusée avant tout diff.

## 4. Contexte transmis et garde-fous

Le moteur reçoit la mission du rôle (le début de son fichier, avant la première
étape), les règles déclarées par la tâche (`.agents/rules/documentation.md` pour
`doc-draft`), les consignes de la tâche et les sources demandées. Il ne reçoit ni
`AGENTS.md` ni l'historique. Le moteur local n'a ni outil ni accès au dépôt ;
Codex est lancé dans un dossier vide, en lecture seule, ses fonctions listées en
[2.1](#21-moteur-codex) désactivées.

<a id="destinataires"></a>

**Destinataires.** La délégation ne garantit pas que le contexte reste sur la
machine. L'adresse locale imposée au moteur local (ci-dessous) est une propriété
de ce moteur, dont le but est l'économie de tokens. Les assistants (Claude, Codex)
envoient à leur fournisseur ce qu'ils lisent. Le moteur Codex ajoute OpenAI comme
destinataire des fichiers transmis aux prélectures, et `board review-codex`
lui envoie le chapitre `docs/process`, les pages relues et les différences de code. La conservation de ces données
et leur usage pour l'entraînement dépendent des réglages de chaque compte ; cette
page n'en affirme rien. Les garde-fous suivants sont communs à tous les moteurs,
sauf l'adresse :

- **Fichier** : suivi ou non ignoré, présent dans le dépôt. Refusé au-delà de
  400 000 octets ou s'il contient un octet nul dans ses 8 192 premiers (cas usuel
  d'un FITS).
- **Diff** : `*.fit`, `*.fits`, `*.fts`, `*.xisf`, `*.log`, `*.env` et `*.pem` sont
  nommés sans leur contenu. Un diff trop long est tronqué par fichier et le résultat
  le signale. Un fichier non suivi, binaire ou trop gros, est nommé sans
  son contenu ; un texte trop gros est aussi signalé comme tronqué.
- **Secret probable** (clé privée, jeton reconnu) : refus. La détection est la même
  que celle de `gate` et a les mêmes [limites](BOARD.md#7-limites).
- **Taille** : `max_input_chars` (48 000 caractères), avec 400 caractères de marge par
  fichier ; au-delà, refus.
- **Adresse** (moteur local) : HTTP sur `127.0.0.1`, `localhost` ou `::1`, avec
  port, sans proxy ; sinon le moteur local n'est pas utilisé.
- **Écriture** : `run` n'écrit aucun fichier du dépôt et n'exécute rien de ce que le
  modèle produit. Le MCP n'écrit pas davantage ; `board apply` le fait à la demande.
- **Relecture** : un acteur `local/…` ne peut pas rendre de verdict.

`board apply` n'accepte qu'une production locale `ok`. Une section ou des
remplacements sont refusés si le fichier a changé depuis la délégation ; des tests
vont dans un fichier `tests/test_<module>.py` inexistant (`--target`). Ni l'index ni
les commits ne sont touchés : contrôler `git diff`.

## 5. Statuts, issues et suivi

| Statut | Sens | Suite |
|---|---|---|
| `ok` | Production disponible (moteur local ou Codex) | Vérifier, utiliser, puis `outcome` |
| `remote` | Aucun moteur retenu ; motif donné | Faire la tâche soi-même, dans le rôle indiqué |
| `invalid` | Réponse refusée après correction | Idem, sans relancer |
| `deferred` | GPU occupé, `on_busy = "defer"` | Continuer ; `board pending` plus tard |
| `resumed` | Demande différée rejouée | Voir la nouvelle délégation |
| `error` | Demande différée devenue irréalisable | Motif dans `board runs N` |

Une demande impossible (tâche inconnue, ou, quand le moteur local ou Codex est
retenu, fichier refusé ou contexte trop grand) échoue sans être enregistrée : code 2 en ligne de
commande, erreur pour le MCP. Les autres résultats de `delegate` rendent 0, quel que
soit le statut.

Le texte rendu est limité à `return_chars` (1 500 caractères) ; le reste se lit par
`board_query` avec `run`, et `offset` pour la suite. Une issue n'est admise qu'une
fois, pour une production `ok` du moteur local ou de Codex :

| Issue | Sens | Motif |
|---|---|---|
| `accepted` | Utilisée telle quelle | Facultatif |
| `edited` | Utilisée après correction | Obligatoire |
| `rejected` | À refaire | Obligatoire |

Chaque délégation conserve durée, tokens, moteur, empreintes des fichiers et issue ;
le prompt, la réponse et la production sont dans `runs/<n>/` à côté de la base.
`board runs` liste, `board runs N` détaille et `board delegation --days N` établit
le bilan par tâche. Le gain affiché est une estimation : tokens locaux des
productions utiles moins tokens rendus, ceux-ci comptés à quatre caractères par
token. Les productions Codex comptent avec les productions locales (colonne
`loc.`) et dans ce gain ; leurs tokens sont pourtant ceux du compte OpenAI.

Une tâche jugée inefficace n'est plus déléguée, même réévaluée : seul un changement
de son [empreinte](#62-évaluation-préalable) (tâche, rôle, règles, cas, contrôles ou
modèle) la remet à zéro. Le suivi est distinct pour Codex et pour le moteur local.

## 6. Administration

### 6.1. Moteur de la machine

La configuration est propre à la machine, hors du dépôt :
`$XDG_CONFIG_HOME/agent-board/engine.toml`, sinon
`~/.config/agent-board/engine.toml`. `AGENT_BOARD_ENGINE` impose un autre fichier.
Sans fichier, le moteur local est désactivé. Modèle à compléter :

```toml
base_url = "http://127.0.0.1:<port>/v1"
model = "<identifiant du modèle annoncé par le serveur>"
# enabled = false
```

| Champ | Défaut | Sens |
|---|---|---|
| `base_url`, `model` | Obligatoires | API locale et modèle |
| `enabled` | `true` | Toute autre valeur désactive le moteur |
| `extra` | Vide | Champs ajoutés à chaque requête, propres au modèle |
| `max_seconds` | 150 | Durée maximale d'une requête, chargement compris (s) |
| `queue_seconds` | 20 | Attente maximale de la place d'inférence (s) |
| `ignore_processes` | `["llama-server"]` | Processus CUDA non concurrents |

Un fichier invalide ou une adresse non locale rendent `remote` avec le motif.

Le même fichier active Codex par une table `[codex]` :

```toml
[codex]
enabled = true
# binary = "/chemin/vers/codex"
# model = "<modèle Codex>"
# max_seconds = 300
# review_seconds = 1200
# [codex.extra]
# model_reasoning_effort = "low"
```

| Champ | Défaut | Sens |
|---|---|---|
| `enabled` | Absent | `true` exigé ; toute autre valeur laisse Codex désactivé |
| `binary` | Recherche | `codex` du `PATH`, sinon l'extension VS Code d'OpenAI la plus récemment installée |
| `model` | Vide | Modèle par défaut de Codex |
| `max_seconds` | 300 | Durée maximale d'un appel (s), positive et finie |
| `review_seconds` | 1200 | Durée maximale d'une [relecture confiée à Codex](#22-relecture-confiée-à-codex-board-review-codex) (s), positive et finie |
| `extra` | Vide | Réglages passés par `-c`, seulement `model_reasoning_effort`, `model_reasoning_summary`, `model_verbosity`, `service_tier` |

Une autre clé dans `extra` ou un exécutable introuvable rendent la configuration
invalide : Codex est sauté avec le motif. `model` et `extra` entrent dans
l'empreinte de la tâche.

`board gpu` affiche la configuration lue, l'état de Codex (« Codex (contexte envoyé
à OpenAI) » : modèle et exécutable, `désactivé` ou configuration invalide), l'état
du GPU et la priorité, sans réveiller le modèle.

### 6.2. Évaluation préalable

Une tâche n'est déléguée au moteur local qu'après `board bench`, à lancer pendant
que le GPU est libre :

```bash
.agents/bin/board bench                             # toutes les tâches et les performances
.agents/bin/board bench commit-message --details    # une tâche, productions affichées
.agents/bin/board bench performance                 # mesures seules, aucune validation
```

Seul le moteur local est évalué : `codex` est retiré des tâches du banc. Les cas
sont joués dans un dépôt Git jetable de `tmp/board-bench/`. Les notes ne font
pas appel à un LLM : expressions attendues, citation d'un défaut semé, mutants
détectés par les tests produits, test caché. Le code produit par le modèle n'est
exécuté que sous `bwrap`, sans réseau ni accès au dépôt. Plusieurs cas lisent des
commits et une révision de référence : un clone partiel qui ne les contient pas est
refusé.

Pour `doc-prereview` et `doc-draft`, certains cas reprennent des pages réelles où une
erreur est semée. Une section déjà exacte doit revenir mot pour mot ; une section
corrigée doit être proche à 0,97 au moins, en mots, du texte juste.

La tâche est validée à partir de `min_score` (0,8). La validation est liée à
l'empreinte de la tâche, de sa mission, de ses règles, de ses cas d'évaluation, du
code qui contrôle les réponses, du modèle et d'`extra` : un changement de l'un d'eux
exige une nouvelle évaluation. Ce code est commun : le modifier concerne toutes les
tâches. Une indisponibilité du GPU ou
du moteur interrompt l'évaluation, sans note pour la tâche en cours. Un score
insuffisant est enregistré et retire la validation précédente ; le code de sortie
reste 0.
`--trial` contourne l'évaluation ; il est refusé quand un assistant est détecté.

### 6.3. Coordination avec les traitements

Les traitements d'images ont la priorité : voir la
[réservation du GPU](../scripts/postProcess/gpu-lease.md). Un traitement interrompt
l'inférence, puis attend que le serveur se déclare endormi (`is_sleeping`, lu à
l'adresse `/props` de `base_url`, sans `/v1`).

Le déchargement dépend du serveur. Le programme llama-server installé sur la machine de
rédaction annonce dans son aide l'option `sleep-idle-seconds` : durée d'inactivité,
en secondes, avant l'endormissement ; −1, le défaut, la désactive. Désactivée, elle
laisse le modèle chargé et le traitement attend jusqu'à 90 s avant de continuer. Le
comportement des autres serveurs n'est pas vérifié ici. Pour le constater : lancer une
requête, attendre le délai, puis `board gpu` (« GPU libéré par le serveur : oui »).
Les constats faits avec llama-server sont en
[6.4](#64-mesures-de-la-machine-de-rédaction). La valeur se règle dans le service qui
lance le serveur, selon sa documentation ; ce dépôt ne le modifie pas.

### 6.4. Mesures de la machine de rédaction

Mesures du 30 novembre 2026, `qwen-3-5-4b-q4-k-xl` (llama.cpp b9611, réflexion
désactivée), Quadro RTX 4000 Max-Q 8 Gio. Elles ne valent que pour cette configuration.

| Mesure | Résultat |
|---|---|
| Ingestion (1 900 à 13 900 tokens) | 1 650 à 1 680 tokens/s |
| Génération | 67 tokens/s |
| Mémoire GPU | 109 à 127 Mio endormi, 4 660 à 5 960 Mio chargé |
| Chargement, premier token | 5 s environ |
| Appels d'outils exacts | 4 sur 4 |
| Interruption par un traitement | 0,5 s, tâche annulée par le serveur |
| Libération du GPU après la requête | 60 s environ (`sleep-idle-seconds` à 60) |

| Tâche | Note (seuil 0,8) | Cas | Verdict |
|---|---|---|---|
| `analysis` | 1,00 | 13 | Validée |
| `commit-message` | 0,83 | 6 | Validée |
| `change-summary` | 0,83 | 6 | Validée |
| `doc-draft` | 0,60 | 10 | Refusée |
| `code-prereview` | 0,58 | 12 | Refusée |
| `doc-prereview` | 0,50 | 14 | Refusée |
| `code-draft` | 0,40 | 5 | Refusée |
| `test-draft` | 0,33 | 5 | Refusée |

Le 10 décembre 2026, les prélectures ont été remesurées : `code-prereview` 0,50
(12 cas, 111 s), `doc-prereview` 0,36 (14 cas, 60 s), toujours refusées. Faute de
modèle local validé, ces tâches passent de Codex, s'il est activé, à l'assistant.

Les notes 0,83 sont à un cas du seuil, identiques sur trois exécutions ; les huit notes
ont été remesurées avec les contrôles actuels. Le modèle signale des défauts sur du code
sain et manque la plupart des erreurs semées dans les pages réelles : les petits cas
seuls le validaient à tort. `commit-message` a produit des puces sur des tests absents
du diff ; elles sont maintenant refusées quand aucune ligne modifiée n'en parle.

Réveils : 5 sur 8, le 30 novembre de 0 h à 8 h 20, ont fait planter le serveur
(`CUDA error: invalid argument`, abandon puis redémarrage par systemd en 7 s environ), au
chargement et jamais ensuite, et le contexte annoncé diminue à chaque réveil (86 016,
66 048, puis 46 080 tokens par emplacement ; 6 144 observés avant un arrêt). Un redémarrage
le rétablit. La cause est dans le serveur ou son pilote et n'a pas été établie. La
requête est reprise une fois ; une requête trop longue pour le contexte rend `remote`.

### 6.5. Désactivation

- Moteur local : `enabled = false`, ou retirer `engine.toml`. Les demandes rendent
  `remote` ; `handoff` fonctionne toujours.
- Codex : retirer `enabled = true` de `[codex]`, ou retirer `codex` des `engines`
  d'une tâche.
- Une tâche : retirer `local` de ses `engines` dans `.agents/delegation.toml`.
- Réservation du GPU par les traitements : voir
  [sa page](../scripts/postProcess/gpu-lease.md#2-cas-dégradés).

## 7. Limites

- La qualité n'est établie que sur les cas d'évaluation ; une production locale,
  même sans constat, ne vaut pas relecture.
- L'adresse locale n'empêche pas le serveur de relayer les requêtes ailleurs : le
  choisir en conséquence. Avec Codex, le contexte des prélectures quitte la
  machine ([destinataires](#destinataires)).
- Codex n'a pas de note de banc : sa qualité n'est suivie que par les issues
  données à ses productions. Les verdicts de `board review-codex` n'ont pas
  d'issue : leur qualité n'est suivie que par les remarques retenues ou écartées
  par `doc-writer`.
- `board review-codex` ne vérifie que la forme des constats (page transmise,
  ligne existante) : le fond reste celui de Codex.
- Les extensions de journaux et d'images ne sont filtrées que dans les diffs : un
  journal texte nommé explicitement dans `paths` est transmis.
- Les processus CUDA d'autres programmes sont vus, pas leurs allocations futures ;
  sans `nvidia-smi`, aucun ne l'est.
- Le prompt conservé dans `runs/` recopie les fichiers transmis. Il n'est ni chiffré
  ni effacé automatiquement.
- Avec une base en lecture seule, la délégation n'est pas enregistrée et n'a pas
  d'issue.

## 8. Vérification

Ces tests n'utilisent ni GPU ni LLM :

```bash
.venv/bin/python -m pytest -q tests/test_agent_delegation.py tests/test_gpu_lease.py
```
