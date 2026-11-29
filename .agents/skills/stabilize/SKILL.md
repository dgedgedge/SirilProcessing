---
name: stabilize
description: Stabilisation avant publication, fusion ou pull request - suite complète, documentation construite, relecture de toute la branche. À utiliser quand l'utilisateur demande une pull request, une publication ou une stabilisation.
---

Portée : toute la branche depuis `main`, travaux différés compris.

1. Consolider d'abord les modifications non commitées (skill `consolidate`).
2. `.agents/bin/board impact --base "$(git merge-base main HEAD)"`.
3. `.agents/bin/board verify tests-full` puis `verify docs-build`. Ajouter les tests
   Siril réels si les traitements concernés changent et que Siril est
   disponible ; sinon l'indiquer.
4. Traiter, abandonner ou faire arbitrer chaque différé ouvert.
5. Relire les seuls fichiers encore listés (code puis doc) avec `code-reviewer`
   et `doc-reviewer`, comme dans `consolidate`.
6. `.agents/bin/board gate release`.
7. Pull request en anglais, d'après `git log main..HEAD` et
   `git diff main...HEAD` : problème, comportement final, défauts changés,
   vérifications et leurs résultats, validations manquantes. Distinguer les
   modifications locales non commitées.
