# Organisation des agents

[Documentation](../README.md) › Agents

Cette rubrique décrit l'organisation du travail avec les assistants IA de VS Code
(Codex, Claude Code, GitHub Copilot). Elle complète les consignes exécutables
placées dans le dépôt ; elle ne les recopie pas.

- [Tableau inter-agents](BOARD.md) : communication, états, commandes, MCP.
- [Délégation, modèle local et Codex](DELEGATION.md) : moteurs, tâches, évaluation, configuration, destinataires du contexte.
- [Compatibilité, choix et mesures](COMPATIBILITY.md).

## 1. Sources

| Fichier | Contenu | Chargement |
|---|---|---|
| `AGENTS.md` | Règles permanentes, phases, économie de tokens | Automatique, partout |
| `CLAUDE.md`, `.github/copilot-instructions.md` | Renvois vers `AGENTS.md` | Automatique, quelques mots |
| `.agents/rules/` | Code, traitements, documentation | À la demande, selon la tâche |
| `.agents/skills/` | Workflows de commit | Nom et description ; contenu à l'usage |
| `.agents/roles/` | Rôles des sous-agents | À la création du sous-agent |
| `.claude/agents/`, `.codex/agents/` | Adaptateurs d'une phrase vers les rôles | Nom et description |
| `.agents/checks.toml` | Contrôles, périmètres de relecture, garde-fous | Lu par `board`, jamais par un LLM |
| `.agents/delegation.toml` | Politique de [délégation](DELEGATION.md) | Lu par `board` ; seules les consignes et le schéma d'une tâche sont transmis au modèle |

Une règle se modifie dans `AGENTS.md`, `.agents/rules/`, `.agents/roles/` ou
`.agents/skills/`, jamais dans un adaptateur. `tests/test_agent_board.py`
contrôle la concordance des adaptateurs et la taille d'`AGENTS.md`.

Codex protège `.agents/` et `.codex/` en écriture dans sa sandbox : y modifier
les consignes demande une approbation. C'est voulu.

## 2. Responsabilités

| Acteur | Responsabilité | Ne fait pas |
|---|---|---|
| Utilisateur | Périmètre, dérogations, arbitrage après six refus ou une boucle | — |
| Session principale | Analyse, code, tests ciblés, commit demandé | Valider ses propres relectures |
| `code-reviewer` | Relecture du code retenu | Modifier des fichiers |
| `doc-writer` | Mise à jour de la documentation retenue ; traitement des remarques du `process-reviewer` | Valider sa rédaction |
| `doc-reviewer` | Documentation confrontée au code, aux tests, aux décisions | Modifier des fichiers |
| `process-reviewer` | [Processus de traitement](../process/README.md) complet et hiérarchisé, compréhensible par un non spécialiste à l'aise en mathématiques, assez précis pour qu'un expert du traitement d'images astronomiques le critique utilement. Appliqué par Codex ([`board review-codex`](DELEGATION.md#22-relecture-confiée-à-codex-board-review-codex)), l'assistant en relais | Modifier des fichiers |
| `process-expert-reviewer` | Expertise des traitements, à chaque stabilisation (modifications de la branche) ou en audit (toute la chaîne) : pertinence et cohérence des algorithmes décrits dans le [Processus de traitement](../process/README.md) ; approuve, ou propose des changements qui améliorent la qualité finale ou simplifient sans la dégrader, et demande les précisions qui lui manquent. N'invente rien : vérifie dans les documentations externes et les cite. Une tâche par remarque, à planifier | Modifier des fichiers ; bloquer la publication, sauf résultat faux |
| `board` | Tests, empreintes, impact, conditions de commit, journal | Juger le fond |

Il n'y a ni agent orchestrateur, ni agent testeur, ni agent explorateur : la
session principale orchestre avec les sous-agents natifs, les tests sont
déterministes, et les assistants fournissent déjà l'exploration.

## 3. Workflows

| Phase | Déclenchement | Contenu | Agents |
|---|---|---|---|
| Expérimentation | Par défaut | Code, tests ciblés, différés enregistrés | Aucun |
| Sauvegarde | « commit wip », « sauvegarde », « expérimental » | Garde-fous immédiats, sujet `wip:` | Aucun |
| Commit standard | « commit » sans précision | Tests concernés, documentation, relectures, différés retenus | 0 à 4 |
| Stabilisation | Pull request, publication | Suite complète, construction de la documentation, toute la branche, expertise des traitements | 1 à 5 |

Le skill correspondant (`checkpoint`, `consolidate`, `stabilize`) décrit les
étapes. Sa conclusion est une commande déterministe : `board gate`.

**Essais abandonnés.** La consolidation part de la différence entre le dernier
commit sans préfixe `wip:` et l'état retenu. Un fichier revenu à son état initial
disparaît de cette différence : il n'est ni testé, ni relu, ni documenté. Les
différés dont aucun fichier n'a changé sont proposés à l'abandon.

**Relectures différentielles.** Un verdict favorable est lié à l'empreinte
SHA-256 de chaque fichier. Un fichier inchangé n'est pas relu ; un fichier
modifié ensuite, même d'un caractère, redevient à relire. Un fichier modifié
entre la demande et le verdict ne peut pas être approuvé.

**Boucles.** Après six refus, une relecture passe à `blocked` ; seul
l'utilisateur la rouvre ou l'abandonne. La session principale lui présente le
désaccord plus tôt si une remarque déjà traitée revient ou si une correction en
défait une autre : le tableau ne reconnaît pas ces boucles.

**Non différable.** Syntaxe, conflits, secrets probables, données interdites et
tâches `blocking` font échouer `gate`, sauvegarde comprise, sans dérogation. Les
skills imposent `gate` aux agents ; aucun hook Git ne l'impose à une commande
`git commit` lancée à la main.

## 4. Utilisation quotidienne

Reprendre, dans n'importe quel assistant : « reprends le travail en cours ».
L'agent lit l'état par `board_resume`. Avant de changer d'assistant ou quand une
session devient longue : « fais un handoff », puis ouvrir une session neuve.

Sans LLM, depuis un terminal à la racine du dépôt :

```bash
.agents/bin/board resume               # où en est-on
.agents/bin/board list                 # éléments actifs
.agents/bin/board log --limit 20       # journal d'audit
.agents/bin/board impact               # ce qu'un commit devrait couvrir
.agents/bin/board gate standard        # ce qui manque avant le commit
.agents/bin/board usage --days 7       # tokens lus dans les journaux locaux
```

## 5. Mise en service

1. Claude Code : approuver une fois le serveur `board` du projet.
2. Codex : le projet doit être approuvé (`trust_level = "trusted"`) ; rouvrir la
   session.
3. Copilot : accepter le démarrage du serveur `board` trouvé dans `.mcp.json`.

Chaque assistant peut demander l'autorisation d'écrire dans le tableau ; elle
peut être mémorisée par l'utilisateur. Le dépôt n'accorde pas d'autorisation.

## 6. Migration et retour arrière

La migration est progressive : le tableau est facultatif et peut être ignoré.

1. Consignes allégées et rôles : effet immédiat.
2. Tableau : `handoff` et différés d'abord.
3. `gate checkpoint`, puis `gate standard` avec dérogations motivées le temps de
   résorber les échecs existants.
4. `gate release` avant la prochaine pull request.

Pour revenir en arrière, restaurer les anciens fichiers de consignes depuis Git.
Les données du tableau, hors dépôt, ne sont pas affectées.
