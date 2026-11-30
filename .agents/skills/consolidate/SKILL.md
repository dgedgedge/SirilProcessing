---
name: consolidate
description: Commit standard avec consolidation des travaux différés (tests, documentation, relectures). À utiliser quand l'utilisateur demande un commit sans préciser sauvegarde ou expérimental.
---

Portée : modifications retenues depuis le dernier commit sans préfixe `wip:`.

1. Identifier avec l'utilisateur, seulement si c'est ambigu, ce qui est retenu.
   Indexer ces fichiers, puis `.agents/bin/board impact --staged`.
   `.agents/bin/board pending` si des délégations sont différées.
2. Différés « sans modification » : essai abandonné → `abandon` avec motif, après
   accord de l'utilisateur ; sinon laisser ouvert. Ne rien analyser d'autre.
3. `.agents/bin/board verify tests-impacted --staged`. Corriger ce qui relève des
   modifications ; signaler un échec préexistant sans le masquer.
4. Documentation : section isolée → `board_delegate doc-draft`, `board apply` ;
   sinon mise à jour directe si elle est courte, sous-agent `doc-writer` si
   plusieurs pages sont concernées. Clore les différés traités.
5. Relectures : pour les fichiers listés sous « relecture code » et
   « relecture doc », une `review` par catégorie (`add`, `paths` = ces seuls
   fichiers, `text` = objectif et base). Lancer `code-reviewer` et `doc-reviewer`
   en parallèle. Une prélecture locale ne les remplace pas. Les fichiers déjà approuvés et inchangés ne sont pas relus.
6. Corrections : `update` `open`, réindexer, seconde relecture limitée aux fichiers
   corrigés. Après le second refus : présenter le désaccord à l'utilisateur.
7. Réindexer, `verify tests-docs --staged`, et `verify tests-impacted --staged` si du
   code a changé depuis ; puis `.agents/bin/board gate standard --staged`. Dérogation
   (`--waive CONDITION="motif"`) seulement sur décision de l'utilisateur ; elle
   est journalisée et rappelée dans le compte rendu.
8. Message : `board_delegate commit-message` (`staged`), à vérifier et compléter ;
   en anglais : problème, comportement final, vérifications. `git commit`.
   Enregistrer les décisions structurantes. Compte rendu avec validations non
   réalisées et différés restants.
