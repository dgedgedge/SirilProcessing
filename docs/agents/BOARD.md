# Tableau inter-agents `board`

[Documentation](../README.md) › [Agents](README.md) › Tableau

## 1. Objectif et prérequis

`.agents/bin/board` conserve tâches, travaux différés, relectures, décisions,
messages, validations et journal d'audit. C'est une commande et un serveur MCP
stdio ; aucun service ne reste actif. Prérequis : Linux, Git, Python 3.11 ou
plus récent avec `sqlite3` (bibliothèque standard), sans autre dépendance.
Essayé avec Python 3.14. Aucune installation n'est nécessaire.

## 2. Données

| Élément | Emplacement |
|---|---|
| Base SQLite (mode 0600) | `$XDG_DATA_HOME/agent-board/<projet>/board.db` |
| Journaux complets des contrôles | `logs/` à côté de la base |
| Pièces des [délégations](DELEGATION.md) | `runs/<n>/` à côté de la base |

`XDG_DATA_HOME` vaut `~/.local/share` par défaut ; une valeur relative est
ignorée. `AGENT_BOARD_DIR` impose un autre répertoire. `<projet>` est le nom du
répertoire du dépôt principal : les worktrees partagent le même tableau, deux
clones de même nom aussi. `XDG_DATA_HOME` est préféré à `XDG_STATE_HOME`, car ces
données doivent être sauvegardées.

Si `XDG_DATA_HOME` est déplacé, adapter `writable_roots` dans `.codex/config.toml`.

| Type | Usage | Clôture |
|---|---|---|
| `task` | Travail, avec critère `acceptance` facultatif ; `blocking` pour un risque | `done` avec preuve, enfants clos |
| `deferred` | Travail reporté, lié à des fichiers | `done` avec preuve, ou `abandon` avec motif |
| `review` | Relecture `code` ou `doc` de fichiers | `verdict` d'un autre acteur que le demandeur, sur les fichiers inchangés depuis la demande |
| `decision` | Décision structurante | Enregistrée |
| `handoff` | État pour la reprise | Enregistré ; le dernier est affiché |

Les titres sont limités à 160 caractères, les textes à 4000. Les messages
(`request`, `result`, `blocker`, `info`) visent un rôle, un acteur ou `user` et
restent en attente jusqu'à `ack`.

Les écritures sont des transactions exclusives ; une écriture concurrente attend
jusqu'à 10 s. Le journal SQLite est en mode `DELETE` et non `WAL` : une base `WAL`
ne s'ouvre pas depuis une sandbox en lecture seule. Des déclencheurs refusent la
modification et la suppression des événements.

## 3. Commandes

Option générale, avant la sous-commande : `--actor`. Défaut : `BOARD_ACTOR`,
sinon `<assistant>/main` si un assistant est détecté, sinon `user`. Un
assistant est détecté par `CLAUDECODE`, ou par une variable dont le nom commence
par `CODEX_` (Codex) ou `COPILOT_` (Copilot). `COPILOT_DEBUG_NONCE` est ignorée :
l'extension Copilot la pose dans tous les terminaux de VS Code, ceux de
l'utilisateur compris. Un agent Copilot qui n'aurait que cette variable n'est
donc pas reconnu ; il doit passer `--actor copilot/<rôle>`, comme le demande
`AGENTS.md`.

| Commande | Effet |
|---|---|
| `resume [--role R]` | État de reprise, 5 éléments par rubrique |
| `list [--kind K] [--status S] [--all] [--json]` | Éléments actifs, ou tous |
| `show ID` | Détail et historique |
| `html [--output FICHIER] [--all]` | Page HTML autonome : rubriques, détail complet, messages, historique ; `tmp/board/board.html` par défaut |
| `log [--since DATE] [--item ID] [--limit N]` | Audit ; 50 événements par défaut |
| `messages [--role R] [--all]` | Messages en attente, ou tous |
| `add TYPE TITRE [--body] [--category] [--paths …] [--assignee] [--acceptance] [--parent] [--blocking]` | Crée ; catégorie `other` par défaut |
| `update ID [--status] [--assignee] [--note] [--paths …]` | Modifie un élément actif |
| `done ID --evidence TEXTE` / `abandon ID --reason TEXTE` | Clôt |
| `verdict ID approve\|changes --evidence TEXTE` | Rend un verdict de relecture |
| `send DEST TYPE TEXTE [--item ID]` / `ack ID` | Envoie / marque traité |
| `impact [--base REF] [--staged] [--full]` | Fichiers, tests, pages, relectures, différés |
| `verify NOM [--force] [--base REF] [--staged]` | Exécute ou réutilise un contrôle |
| `gate MODE [--staged] [--base REF] [--waive COND=MOTIF]` | Conditions d'un commit |
| `doccheck [PAGES] [--all]` | Contrôle les pages modifiées, indiquées, ou toutes |
| `delegate TÂCHE [--paths …] [--text] [--target] [--base REF] [--staged] [--item ID] [--trial]` | Confie une tâche au [moteur prévu](DELEGATION.md) |
| `review-codex ID [--role R] [--base REF]` | Confie une relecture à Codex ([détail](DELEGATION.md#22-relecture-confiée-à-codex-board-review-codex)) ; code 3 : appliquer le rôle soi-même |
| `apply N [--target FICHIER]` | Écrit une production locale dans l'arbre de travail |
| `outcome N accepted\|edited\|rejected [--note TEXTE]` | Enregistre l'usage d'une production ; motif obligatoire sauf `accepted` |
| `pending` | Reprend les délégations différées |
| `runs [N] [--limit N]` | Délégations (20 par défaut), ou détail de l'une |
| `delegation [--days N]` | Bilan des délégations ; 30 jours par défaut |
| `bench [TÂCHES] [--details]` | [Évalue](DELEGATION.md#62-évaluation-préalable) le moteur local seul, jamais Codex ; tout par défaut |
| `gpu` | État du moteur local, de Codex et de la réservation GPU |
| `usage [--days N]` | Tokens ; 7 jours par défaut |
| `backup [CIBLE]` / `where` | Copie la base / affiche son chemin |
| `mcp` | Serveur MCP stdio |

Codes de sortie : 0 succès ; 1 contrôle ou condition en échec ; 2 erreur d'usage
ou d'environnement ; 3 relecture Codex impossible (`review-codex`). `verify` rend
le code de la commande exécutée.

`--base` attend une révision Git existante ; toute autre valeur, y compris une option
de Git, est une erreur (code 2) et non une différence vide. Pour `delegate`, elle
n'est lue que si un diff est transmis au moteur local.

La page `html` regroupe les éléments par rubrique : bloquants, relectures, en
cours, tâches, différés retenus, autres différés, décisions, passations, puis clos
avec `--all`. Décisions et passations, consignées une fois pour toutes, sont
toujours affichées. Chaque carte donne le corps, le critère de clôture, les fichiers,
les messages et l'historique. Une pastille signale les éléments dont un fichier
diffère de la base consolidée. Les références `#N` mènent à la carte citée, et
un champ filtre les cartes. La page ne charge aucune ressource externe et ses liens
vers les fichiers sont relatifs. Elle ne modifie pas le tableau, et l'écriture
remplace le fichier en une fois.

## 4. Contrôles réutilisables

`verify` n'exécute que les commandes de `.agents/checks.toml`. Le succès est
réutilisé tant que sont identiques : les fichiers d'entrée, la commande, les
paquets de `.venv` et les variables déclarées. Une entrée modifiée pendant
l'exécution rend le résultat non réutilisable. Un échec n'est jamais réutilisé.

`tests-impacted` suit transitivement les imports et les mentions `nom.py` dans
`bin/`, `lib/`, `tests/` et `.agents/`, modules supprimés compris ; un autre fichier
concerne les sources qui citent son nom. Un nom calculé à l'exécution lui échappe ;
`tests-full` reste la référence de publication. `tests-docs` couvre les fichiers
documentaires que `tests-impacted` exclut de son empreinte. Les données externes, les
modèles, Siril et le matériel ne font pas partie de l'empreinte : utiliser
`--force` s'ils changent.

`docs-build` exige le Chromium de la version de Playwright installée. S'il manque,
exécuter une fois `bin/build_docs.sh`, qui le télécharge et actualise le venv.

`gate` ne lance pas de test : il lit les résultats valides et ajoute ses propres
vérifications de fichiers.

| Condition | `checkpoint` | `standard` | `release` |
|---|---|---|---|
| Référence par défaut | `HEAD` | dernier commit sans `wip:` | base commune avec `main` |
| `sécurité`, `bloquant`, `index` (sans dérogation) | oui | oui | oui |
| Contrôles du mode | — | `tests-impacted`, `tests-docs` | `tests-full`, `docs-build` |
| `espaces` (`git diff --check`) | information | oui | oui |
| `doccheck`, `options` non documentées | — | oui | oui |
| `relecture-code`, `relecture-doc`, `relectures` ouvertes | — | oui | oui |
| `différés` | — | retenus | tous |

`--staged` contrôle l'index et exige qu'il soit identique au disque pour les
fichiers concernés, car les tests lisent le disque. Les fichiers hors index
peuvent toutefois influencer les tests. Une dérogation `--waive` est affichée et
journalisée.

`doccheck` contrôle liens locaux, ancres, chemins `bin|lib|tests|.agents` et, dans
`docs/scripts/` et `docs/agents/`, l'existence des options citées. Une option est
reconnue par son texte ou par son nom de paramètre ; ses valeurs et sa sémantique
relèvent de la relecture.

## 5. Serveur MCP

| Outil | Rôle |
|---|---|
| `board_resume` | Même texte que `resume` |
| `board_query` | Détail d'un élément, liste de 20 éléments ou messages au plus, ou production d'une délégation (`run`, suite par `offset`) |
| `board_write` | `add`, `update`, `done`, `abandon`, `approve`, `changes`, `send`, `ack`, `outcome` (`id` de la délégation, `text` pour le motif) |
| `board_delegate` | [Délègue une tâche](DELEGATION.md) et rend une synthèse |

Une réponse est coupée à 4000 caractères. Le serveur n'exécute aucune commande
pour l'agent et n'écrit aucun fichier du dépôt ; `board_delegate` lit les fichiers
désignés et interroge le moteur retenu (local ou Codex). `board_write` et `board_delegate` exigent un
acteur `assistant/rôle` et refusent `user` ; le nom annoncé par le client (par exemple
`claude-code`) est journalisé. Aucune interrogation périodique n'est prévue : un agent
lit le tableau à la reprise.

## 6. Consommation de tokens

`usage` additionne les compteurs des journaux locaux de Claude Code
(`~/.claude/projects`), Codex (`~/.codex/sessions`) et de l'hôte d'agent Copilot
(`~/.copilot/session-state`), pour les sessions ouvertes à la racine du projet.
L'entrée inclut le cache. Une session est comptée à son dernier jour d'activité.
Ces formats internes peuvent changer ; une absence de ligne ne signifie pas une
consommation nulle. Les sessions Copilot sans hôte d'agent ne sont pas lues.

## 7. Limites

- L'identité est déclarative. Le refus de `user` (MCP, et CLI si un assistant est
  détecté) évite les confusions, pas une usurpation volontaire. Un processus du
  même compte Unix peut modifier la base directement.
- La détection de secrets reconnaît quelques formats courants seulement.
- Le tableau est local : il n'est pas partagé entre machines. Utiliser `backup`.

## 8. Vérification

```bash
.venv/bin/python -m pytest -q tests/test_agent_board.py
```
