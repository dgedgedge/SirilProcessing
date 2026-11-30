---
name: checkpoint
description: Commit expérimental ou de sauvegarde (wip), sans consolidation. À utiliser quand l'utilisateur demande un commit de sauvegarde, wip ou expérimental.
---

1. Indexer les seuls fichiers demandés ; à défaut de précision, ceux du travail
   en cours. Ne pas embarquer d'autres modifications de l'utilisateur.
2. `.agents/bin/board gate checkpoint --staged`. Un refus concerne un risque
   immédiat : corriger ou demander ; aucune dérogation.
3. Vérifier que les travaux reportés sont des `deferred` avec leurs fichiers.
4. `board_delegate commit-message` (`staged`), sinon l'écrire. `git commit` avec un
   sujet préfixé `wip: ` (en anglais). Ce préfixe exclut le
   commit de la base de consolidation : son contenu sera traité au commit
   standard suivant.

Ni relecture, ni documentation, ni suite de tests, ni sous-agent.
