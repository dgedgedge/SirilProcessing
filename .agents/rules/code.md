# Règles Python, shell et tests

## Organisation

- `bin/` : points d'entrée, interfaces, lanceurs ; `lib/` : traitements ;
  `tests/` : pytest. Réutiliser les mécanismes existants de paramètres,
  configuration, journalisation, chemins et appels Siril.
- Priorité : ligne de commande > JSON sauvegardé > défauts locaux ; sauvegarde
  explicite. Cohérence entre interface native, CLI et export HTML.
- Traitements d'image et orchestrateurs : classes héritant de
  `lib.processor.processor`. Le moteur produit et contrôle son candidat ;
  l'orchestrateur appelle, compare, sélectionne. Une séquence de haut niveau
  connaît ses étapes, pas leurs moteurs internes.
- Options et défauts déclarés localement par méthodes de classe
  `add_arguments`, enfants par `parameter_children`, valeurs résolues par
  `Config` avant instanciation. Instantanés indépendants par instance ; ni
  singleton, ni état d'exécution partagé.
- Fonctions sans état admises pour les calculs élémentaires ; points d'entrée
  fonctionnels existants conservés pour compatibilité.
- Privilégier bibliothèque standard, Astropy et interfaces Siril existantes.
  Justifier toute dépendance ; documenter dans les docstrings celles liées au
  matériel (I2C, GPIO, GPS, capteurs).

## Qualité Python

- PEP 8, PEP 257, noms anglais explicites, docstrings au format NumPy. Pas de
  reformatage hors sujet.
- Docstring utile pour tout module, classe, fonction ajoutés ; corriger celle
  des éléments modifiés : rôle, paramètres, unités, retours, exceptions, effets
  de bord, exemple pertinent. Algorithmes : hypothèses, limites numériques,
  lien vers la page spécialisée.
- Types précis sur paramètres et retours ajoutés ou modifiés ; pas de
  suppression de contrôle sans justification.
- Responsabilités claires ; séparer calcul, fichiers et présentation.
  Constantes nommées, unité et justification. Commenter les choix.
- Valider les entrées aux frontières (vides, invalides, non finies).
  Exceptions précises, contexte conservé ; ne jamais masquer un échec par un
  résultat apparemment valide. Gestionnaires de contexte pour les ressources.
- Pas d'état global mutable, de duplication, d'import inutilisé ou de code mort.
  Compatibilité Python réelle : ne pas annoncer 3.9 si 3.10 est nécessaire.

## Shell

`set -euo pipefail`, Bash portable, étapes commentées ; vérifier par `bash -n`.

## Tests

- Dans `tests/test_<module>.py`, avec fixtures : cas nominal, erreurs, limites,
  valeurs de référence ou propriétés ; intégration pour les workflows complets.
  Viser plus de 80 % de couverture. Stratégies décrites dans `tests/README.md`.
- Toute nouvelle fonctionnalité a ses tests unitaires, au plus tard au commit
  standard.
- Expérimentation : test ciblé du changement ; les tests étendus peuvent être
  différés jusqu'au commit standard. Un correctif de calcul, de lecture ou de
  validité garde son test de régression immédiat.
- `.venv/bin/python -m pytest -q tests/test_<module>.py`. Visualiseurs KStars :
  `tests/test_guide_log_analyze.py tests/test_kstars_analyze.py`.
- Temporaires : `tmp_path` ou `tempfile`, dirigés vers `tmp/pytest/` par
  `tests/conftest.py`. Ne pas écrire dans `/tmp` ni passer `--basetemp=tmp`
  (pytest viderait `tmp/`).
- Contrôles configurés (style, typage) quand ils concernent la modification.
  Interactions graphiques : tester si un affichage existe, sinon l'indiquer.
- Distinguer tests unitaires, exemples réels et validation Siril ; des tests
  ciblés ne valident pas la suite entière.
