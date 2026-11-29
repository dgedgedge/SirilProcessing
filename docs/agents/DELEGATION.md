# Délégation et modèle local `board delegate`

[Documentation](../README.md) › [Agents](README.md) › Délégation

## 1. Objectif et prérequis

La délégation confie à un modèle de langage local des tâches bornées (message de
commit, synthèse de diff, prélecture, brouillon) pour économiser les tokens des
assistants. Le résultat est contrôlé sans LLM et reste une proposition : il ne vaut
ni relecture ni validation. Ce qui se délègue est fixé par `AGENTS.md`
(§ Délégation).

Elle est facultative : sans moteur local, chaque demande rend la main à l'assistant.
Prérequis du moteur local : Linux, un serveur HTTP compatible OpenAI
(`chat/completions` en flux, réponse JSON contrainte par schéma) et la
[réservation du GPU](../scripts/postProcess/gpu-lease.md). `nvidia-smi` est utilisé
s'il existe. L'évaluation des tâches `test-draft` et `code-draft` exige `bwrap`.

| Fichier | Contenu |
|---|---|
| `.agents/delegation.toml` | Politique : tâches, rôles, moteurs, limites, schémas |
| `.agents/eval/cases.toml` | Cas d'évaluation |
| `.agents/agentboard/delegate.py` | Choix du moteur, contexte, contrôles, écriture |
| `.agents/agentboard/engine.py` | Configuration de la machine et client HTTP |
| `.agents/agentboard/bench.py` | Évaluation |

## 2. Moteurs et déroulement

La politique est commune à tous les assistants et à tous les modèles. Chaque tâche
donne l'ordre d'essai des moteurs :

- `deterministic` : texte établi sans LLM ;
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

GPU occupé : `on_busy` vaut `remote` par défaut, et `defer` pour les prélectures.
Une demande différée est rejouée par `board pending` pendant 7 jours, dans l'ordre
d'arrivée, jusqu'à la première encore différée. Une erreur du moteur (HTTP, délai,
flux interrompu) ou des verrous inaccessibles rendent `remote`.

## 3. Tâches

| Tâche | Rôle | Contexte | Contrôle de la réponse |
|---|---|---|---|
| `handoff` | `main` | État Git et tableau | Aucun : `deterministic` seulement |
| `commit-message` | `main` | Diff | Sujet de 10 à 72 caractères, puces, anglais, fichiers cités présents |
| `change-summary` | `main` | Diff | Fichiers tous présents dans le diff |
| `analysis` | `main` | Fichiers, question | Au moins une citation exacte, ou `INCONNU` |
| `code-prereview` | `code-reviewer` | Fichiers | Constats sans citation exacte écartés |
| `doc-prereview` | `doc-reviewer` | Page puis code | Constats sans citation exacte écartés |
| `doc-draft` | `doc-writer` | Section puis code | Titre conservé, une section, références connues |
| `test-draft` | `main` | Fichiers, demande | Python analysable, au moins deux tests distincts, une vérification |
| `code-draft` | `main` | Un fichier, demande | Remplacements uniques, Python compilable |

Une citation est comparée aux espaces près au fichier annoncé ; elle compte au moins
4 caractères. Les contrôles portent sur la forme : le fond reste à vérifier.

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

Le modèle reçoit la mission du rôle (le début de son fichier, avant la première
étape), les règles déclarées par la tâche (`.agents/rules/documentation.md` pour
`doc-draft`), les consignes de la tâche et les sources demandées. Il ne reçoit ni
`AGENTS.md` ni l'historique, et n'a ni outil ni accès au dépôt.

- **Fichier** : suivi ou non ignoré, présent dans le dépôt. Refusé au-delà de
  400 000 octets ou s'il contient un octet nul dans ses 8 192 premiers (cas usuel
  d'un FITS).
- **Diff** : `*.fit`, `*.fits`, `*.fts`, `*.xisf`, `*.log`, `*.env` et `*.pem` sont
  nommés sans leur contenu. Un diff trop long est tronqué par fichier et le résultat
  le signale.
- **Secret probable** (clé privée, jeton reconnu) : refus. La détection est la même
  que celle de `gate` et a les mêmes [limites](BOARD.md#7-limites).
- **Taille** : `max_input_chars` (48 000 caractères), avec 400 caractères de marge par
  fichier ; au-delà, refus.
- **Adresse** : HTTP sur `127.0.0.1`, `localhost` ou `::1`, avec port, sans proxy ;
  sinon le moteur n'est pas utilisé.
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
| `ok` | Production disponible | Vérifier, utiliser, puis `outcome` |
| `remote` | Moteur local non retenu ; motif donné | Faire la tâche soi-même, dans le rôle indiqué |
| `invalid` | Réponse refusée après correction | Idem, sans relancer |
| `deferred` | GPU occupé, `on_busy = "defer"` | Continuer ; `board pending` plus tard |
| `resumed` | Demande différée rejouée | Voir la nouvelle délégation |
| `error` | Demande différée devenue irréalisable | Motif dans `board runs N` |

Une demande impossible (tâche ou fichier refusé, contexte trop grand) échoue sans
être enregistrée : code 2 en ligne de commande, erreur pour le MCP. Les autres
résultats de `delegate` rendent 0, quel que soit le statut.

Le texte rendu est limité à `return_chars` (1 500 caractères) ; le reste se lit par
`board_query` avec `run`, et `offset` pour la suite. Une issue n'est admise qu'une
fois, pour une production locale `ok` :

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
token.

Une tâche jugée inefficace n'est plus déléguée, même réévaluée : seul un changement
de tâche, de rôle, de règle ou de modèle, qui modifie son empreinte, la remet à zéro.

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
`board gpu` affiche la configuration lue, l'état du GPU et la priorité, sans
réveiller le modèle.

### 6.2. Évaluation préalable

Une tâche n'est déléguée qu'après `board bench`, à lancer pendant que le GPU est
libre :

```bash
.agents/bin/board bench                             # toutes les tâches et les performances
.agents/bin/board bench commit-message --details    # une tâche, productions affichées
.agents/bin/board bench performance                 # mesures seules, aucune validation
```

Les cas sont joués dans un dépôt Git jetable de `tmp/board-bench/`. Les notes ne font
pas appel à un LLM : expressions attendues, citation d'un défaut semé, mutants
détectés par les tests produits, test caché. Le code produit par le modèle n'est
exécuté que sous `bwrap`, sans réseau ni accès au dépôt. Plusieurs cas lisent des
commits et une révision de référence : un clone partiel qui ne les contient pas est
refusé.

La tâche est validée à partir de `min_score` (0,8). La validation est liée à
l'empreinte de la tâche, de sa mission, de ses règles, du modèle et d'`extra` : un
changement de l'un d'eux exige une nouvelle évaluation. Une indisponibilité du GPU ou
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
laisse le modèle chargé et le traitement attend jusqu'à 90 s avant de continuer.
L'effet de ce réglage et le comportement des autres serveurs ne sont pas vérifiés
ici. Pour les constater : lancer une requête, attendre le délai, puis `board gpu`
(« GPU libéré par le serveur : oui »). La valeur se règle dans le service qui lance
le serveur, selon sa documentation ; ce dépôt ne le modifie pas.

### 6.4. Désactivation

- Moteur local : `enabled = false`, ou retirer `engine.toml`. Les demandes rendent
  `remote` ; `handoff` fonctionne toujours.
- Une tâche : retirer `local` de ses `engines` dans `.agents/delegation.toml`.
- Réservation du GPU par les traitements : voir
  [sa page](../scripts/postProcess/gpu-lease.md#2-cas-dégradés).

## 7. Limites

- La qualité n'est établie que sur les cas d'évaluation ; une production locale,
  même sans constat, ne vaut pas relecture.
- L'adresse locale n'empêche pas le serveur de relayer les requêtes ailleurs : le
  choisir en conséquence.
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
