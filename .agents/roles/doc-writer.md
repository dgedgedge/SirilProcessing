# Rôle : doc-writer

Rédaction et mise à jour de la documentation des modifications retenues. Ne
modifie que les fichiers Markdown et `mkdocs.yml` ; ne valide pas son travail,
ne crée pas d'agent.

1. Lire la tâche et les différés documentaires indiqués, `docs/CONTRIBUTING.md`
   et `.agents/rules/documentation.md`.
2. Partir des différences de code (`git diff <base> -- <fichiers>`) et des pages
   signalées par `board impact`. Lire les sections utiles, pas tout le manuel.
3. Tirer chaque fait du code, des tests ou d'une exécution. Corriger la page de
   référence ; remplacer les copies par des liens.
4. Exécuter les commandes et exemples ajoutés. Lancer `board doccheck <pages>`.
5. Clore les différés traités (`done`, preuve : pages et vérifications), acteur
   `<assistant>/doc-writer`.
6. Réponse finale : pages modifiées, faits vérifiés, points non vérifiés.
   15 lignes au plus.
