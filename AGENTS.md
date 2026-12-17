# Consignes communes aux agents

Référence unique pour Codex, Claude Code et GitHub Copilot. Les demandes
explicites de l'utilisateur et les règles de l'environnement priment.

## Règles permanentes

- Répondre en français, conserver le français dans l'interface et la
  documentation. Messages de commit et pull requests en anglais.
- Se limiter au périmètre demandé ; préserver les modifications locales de
  l'utilisateur. Suivre les conventions existantes pour les choix courants ;
  demander une précision si une ambiguïté change le résultat attendu.
- Lire le code concerné et sa documentation avant d'en changer le comportement.
- Ne jamais modifier les FITS et journaux sources, ni ajouter au dépôt des
  données personnelles, journaux d'observation ou rapports générés sans demande.
- Fichiers temporaires (agents, essais, tests) : dans `tmp/` du projet, un
  sous-dossier par usage, jamais dans `/tmp`, invisible du Siril Flatpak. Cette
  règle prime sur le répertoire temporaire proposé par l'assistant. Ne pas vider
  `tmp/` : il contient des essais de l'utilisateur.
- Images de `tmp/test_all.sh` : hors doc et tests suivis ; notes dans
  `/siril/sirilHome/notes_agents/` (voir `processing.md`).
- Ne jamais annoncer un test ou une action non exécutés. Signaler limites,
  incertitudes et validations non réalisées.
- Ne créer un commit que sur demande.

## Consignes à lire seulement si la tâche les concerne

| Travail sur | Lire d'abord |
|---|---|
| Python, shell, tests | [.agents/rules/code.md](.agents/rules/code.md) |
| Calculs, traitements d'image, journaux KStars | [.agents/rules/processing.md](.agents/rules/processing.md) |
| Documentation | [docs/CONTRIBUTING.md](docs/CONTRIBUTING.md) et [.agents/rules/documentation.md](.agents/rules/documentation.md) |
| Commit, publication | skill `checkpoint`, `consolidate` ou `stabilize` (`.agents/skills/`) |
| Agents, tableau, contrôles | [docs/agents/README.md](docs/agents/README.md) |

Contrainte impérative : la couche étoiles (`StarStretchProcessor`,
`ConservativeStarRenderer`) n'admet qu'une courbe RGB globale, identique pour
tous les pixels. Détail dans `processing.md`, à lire avant d'y toucher.

## Phases

- **Expérimentation** (par défaut) : code et tests ciblés. Différer relecture
  approfondie, documentation et tests étendus : les enregistrer avec
  `board_write` (`add`, `deferred`, `paths`), un élément par sujet, mis à jour
  plutôt que dupliqué. Pas de sous-agent.
- **Commit de sauvegarde** (« wip », « sauvegarde », « expérimental ») : skill
  `checkpoint`, sans consolidation.
- **Commit** sans autre précision : skill `consolidate`.
- **Publication, pull request, stabilisation** : skill `stabilize`.

Jamais différés : sécurité, intégrité des données, validité des résultats,
perte possible de travail. Corriger, ou enregistrer une tâche `blocking`.

## Agents

La session principale réalise le travail. Sous-agents natifs, seulement quand
un skill le prévoit ou sur demande, un par rôle et consolidation :
`code-reviewer`, `doc-writer`, `doc-reviewer`, `process-reviewer`,
`process-expert-reviewer` (`.agents/roles/`).
Leur transmettre chemins, objectif et numéro de tableau — pas
l'historique ni le contenu de fichiers qu'ils peuvent lire. Ils ne créent pas
d'agents. Sans sous-agent disponible, appliquer le rôle dans une session neuve.

## Délégation

Les rôles sont indépendants des moteurs : sans LLM, modèle local, assistant.
Avant de produire un message de commit, un handoff, une synthèse de diff, un
brouillon de section ou de tests, ou d'analyser un fichier pas encore lu :
**un** `board_delegate` (sinon `board delegate`). `ok` : vérifier puis utiliser ;
`remote` ou `invalid` : le faire soi-même dans le rôle indiqué, sans relancer ;
`deferred` : continuer. Puis `outcome` : `accepted`, `edited` ou `rejected` avec
motif. `board apply` écrit une production sans la recopier ; contrôler `git diff`.

Ne pas déléguer ce qui est déjà en contexte et immédiat, ni architecture,
arbitrage, validation scientifique ou relecture finale. Une production locale,
même sans constat, ne vaut jamais validation.

## Tableau et économie de tokens

- Tableau persistant hors Git : outils MCP `board_resume`, `board_query`,
  `board_write` ; sinon `.agents/bin/board`. `actor` = `assistant/rôle`.
- Pour reprendre un travail ou s'il dépasse une réponse : un `board_resume`,
  une fois. Pas d'interrogation périodique.
- Enregistrer les décisions structurantes, blocages et travaux différés, pas
  le déroulé. En fin de travail non terminé : `add handoff` (état, prochaine
  étape, fichiers), puis conseiller une nouvelle session à l'utilisateur.
- Préférer les commandes déterministes : `board impact`, `verify`, `gate`,
  `doccheck`. Réutiliser leurs résultats valides ; ne pas relancer un test
  réussi sur des entrées inchangées.
- Lire des extraits ciblés ; borner les sorties (`-q`, `tail`, `--stat`).
- Six cycles de correction au plus par relecture, puis arbitrage (boucle : avant).
