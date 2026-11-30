# Compatibilité, choix et mesures

[Documentation](../README.md) › [Agents](README.md) › Compatibilité

Constats du 29 novembre 2026 sous Ubuntu 26.04 : VS Code 1.148.0 (Copilot intégré
0.76.0), Claude Code 2.1.332, Codex 0.171.0-alpha.13.2. Ils sont à revoir après une
évolution majeure d'une extension.

## 1. Compatibilité

« Essayé » : exécution réelle. « Lu » : constaté dans le code installé de
l'extension ou sa documentation, sans exécution.

| Mécanisme | Claude Code | Codex | Copilot (VS Code) |
|---|---|---|---|
| `AGENTS.md` chargé | Essayé, par `CLAUDE.md` | Essayé | Lu : activé par défaut |
| Skills `.agents/skills` | Essayé, par le lien `.claude/skills` | Essayé | Lu : dossier par défaut, doublons de nom ignorés |
| Rôles | Essayé : `.claude/agents` | Essayé : `.codex/agents` | Lu : `.claude/agents` par défaut |
| Serveur `board` | Essayé | Essayé | Lu : `.mcp.json` racine, activé par défaut |
| Écriture MCP par un sous-agent | Essayé | Essayé | **Non vérifié** |
| CLI depuis la sandbox | — | Essayé : écriture, et lecture seule sans racine ouverte | **Non vérifié** |
| Journaux de tokens | Essayé | Essayé | Essayé (hôte d'agent) |

Les essais Claude et Codex ont utilisé les binaires fournis par les extensions, en
ligne de commande ; l'interface graphique des extensions n'a pas été pilotée.
Pour Claude, le serveur a été passé explicitement : l'approbation de `.mcp.json`
par l'utilisateur reste à faire dans l'extension.

Vérification restante pour Copilot, dans une discussion en mode agent : vérifier
que le serveur `board` démarre ; demander « appelle board_resume » ; demander au
sous-agent `doc-reviewer` d'envoyer un message au rôle `main` ; puis exécuter
`.agents/bin/board log --limit 3`.

Limites connues :

- Codex : un fichier d'agent ne peut pas imposer sa propre sandbox ; l'interdiction
  d'écriture des relecteurs y est une consigne. Le format est qualifié
  d'expérimental par des sources consultées.
- Claude Code : les outils d'édition sont retirés aux relecteurs, mais pas le shell.
- Copilot : la conversion de `disallowedTools` n'a pas été vérifiée.
- Un dossier non approuvé dans Claude Code ne charge pas `CLAUDE.md`.

## 2. Choix du système de communication

| Solution | Constat | Décision |
|---|---|---|
| Messageries internes des extensions | Propres à un fournisseur ou expérimentales | Non |
| Taskwarrior 2.6.2 (Ubuntu) | Tâches seulement ; ni messages, ni relectures, ni MCP | Non |
| `beads` (Ubuntu) | Sans rapport : analyse de gels d'électrophorèse | Non |
| Beads (`bd`) | Tâches et messages sur Dolt, un seul écrivain en mode embarqué | Non |
| MCP Agent Mail | Messages, HTTP principal, version Python déclarée en maintenance | Non |
| agent-inbox | SQLite et stdio, mais messages expirables et 15 outils ; pas de tâches | Non |
| Serveur MCP SQLite générique | SQL libre : pas de règles de clôture, réponses non bornées | Non |
| SQLite, Python standard, MCP stdio | Paquets Ubuntu déjà présents, 4 outils, aucun service | **Retenu** |

Aucun paquet Ubuntu 26.04 ne fournit de serveur MCP ni de SDK MCP Python. Les
caractéristiques des projets externes viennent de leurs pages publiques, sans
installation ni essai. Le compromis du développement spécifique est sa
maintenance : il est limité à la bibliothèque standard, testé, et le protocole
est réduit aux méthodes nécessaires aux outils. Aucune des solutions ne couvrait
les relectures liées à l'empreinte des fichiers ni les différés liés à Git.

## 3. État initial

- Aucun agent, skill, hook ou serveur MCP ; `.agents/` et `.codex/` vides.
- Règles réparties entre quatre fichiers avec une hiérarchie à résoudre
  (`AGENTS.md`, `.github/copilot-instructions.md`, `.copilot/config.json`,
  `docs/CONTRIBUTING.md`), chargées différemment selon l'assistant.
- Documentation exigée dans chaque modification, essais compris.
- Aucun état partagé entre assistants, aucun suivi des travaux différés.
- Mécanismes satisfaisants conservés : pytest, intégration continue
  documentaire, constructeur de documentation, contrainte de la couche étoiles.

## 4. Mesures

Contexte du premier appel, témoin vide déduit (Claude :
`claude-haiku-5-5`, deux répétitions identiques ; Codex : une mesure).

| Mesure (tokens) | Avant | Après |
|---|---|---|
| Claude : consignes chargées | 8 044 | 1 704 |
| Claude : noms des skills et agents | 0 | 440 à 480 |
| Claude : serveur MCP (chargement différé) | 0 | 31 |
| Codex : total ajouté au témoin vide | 317 | 1 620 |

L'« avant » a été mesuré dans une copie des anciennes consignes ; l'« après » de
Codex dans le dépôt réel, approuvé, ce qui inclut le serveur MCP et le contexte Git.
Pour Codex, l'ancien `AGENTS.md` imposait en outre la lecture de deux fichiers
(14,9 ko, de l'ordre de 4 000 à 5 000 tokens, **estimation non mesurée**) à chaque
intervention. Les règles ciblées s'ajoutent désormais à l'usage (3,4 ko pour
`code.md`). Pour Copilot, les consignes automatiques (`AGENTS.md`, `CLAUDE.md`,
`copilot-instructions.md`) passent de 14,2 à 4,0 ko ; les
tokens n'ont pas été mesurés.

Ces gains sont secondaires. Les journaux Codex du 26 novembre 2026 totalisent
1 336 requêtes et 292,6 millions de tokens d'entrée, dont 98 % lus en cache : environ
219 000 par requête. Le levier principal est donc la longueur des sessions. D'où
le `handoff`, la reprise bornée, les sorties limitées et la relecture par
empreinte. **Leur gain en usage réel n'est pas mesuré** : comparer
`board usage` avant et après quelques semaines, par requête et par commit.

Coût ajouté : un commit standard peut lancer jusqu'à trois sous-agents. Chacun
démarre avec son propre contexte ; c'est le prix de la relecture indépendante,
limité aux fichiers non encore approuvés.

Coût observé de la mise au point de cette organisation, avec `claude-sonnet-5-5` et
un budget plafonné, en deux cycles : relecture documentaire 0,51 $ puis 0,22 $ ;
relecture du code 0,49 $ puis 0,34 $ (0,26 à 0,63 million de tokens d'entrée cumulés
par relecture, cache compris). Le premier cycle a trouvé deux défauts
documentaires et huit défauts de code, corrigés ; le second a approuvé.
