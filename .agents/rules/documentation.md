# Règles documentaires

L'organisation des pages est dans `docs/CONTRIBUTING.md`. Pendant les essais,
la mise à jour documentaire peut être différée ; elle est due au commit
standard, pour les modifications retenues.

- Une page par script : objectif, prérequis, installation, entrées, sorties,
  options, défauts, exemples, erreurs, limites. Lanceur shell sur la même page ;
  `--help` cohérent.
- Pages spécialisées par module ou algorithme : responsabilités, interfaces,
  étapes, hypothèses, formules, unités, paramètres, cas limites, validité,
  références, performances si utiles. Dans l'ensemble du traitement concerné ;
  `docs/architecture/` reste général.
- Une page de référence par sujet ; les autres y renvoient. Relier depuis le
  sommaire et `nav` de `mkdocs.yml`.
- Décrire le comportement présent. Vérifier options, défauts, unités, sorties et
  erreurs dans le code, et les nouveaux exemples par une exécution confrontée à
  une attente explicite. Sinon, indiquer ce qui n'est pas vérifié et comment le
  vérifier ; ne pas présenter la fonctionnalité comme validée.
- Mise à jour différentielle : partir de `board impact`, lire les seules
  sections concernées. `board doccheck` contrôle liens, ancres, chemins, options.
- Compte rendu et pull request : fonctionnalité vérifiée, commande ou scénario,
  résultat.
