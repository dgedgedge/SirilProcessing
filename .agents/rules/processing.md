# Règles des données, calculs et traitements

- Écrire les résultats dans des sorties distinctes des sources.
- Documenter unités, conversions et définitions statistiques. Ne pas remplacer
  une donnée absente ou une mesure rejetée par zéro.
- Distinguer faits et interprétations : `StarMass` n'est pas un nombre
  d'étoiles ; un rejet n'établit pas seul sa cause physique.
- Respecter les frontières entre fichiers et séquences ; n'inventer ni mesure,
  ni horaire, ni continuité pendant les interruptions.
- Guide logs : conserver la calibration précédente du même fichier avec les
  guidages suivants, sans doublonner ses trajectoires.
- Visualiseurs KStars utilisables sans Siril ; dépendances dans
  `requirements-analyze.txt`.

## Images de travail et notes des agents

- Les acquisitions traitées par `tmp/test_all.sh` (sources sous
  `../sirilHome_FichiersOri/`, résultats sous `/siril/sirilHome/`) servent à
  l'analyse et à l'amélioration des traitements. Elles ne sont jamais citées
  dans la documentation ou le code suivis par Git (ni nom de cible, ni chemin,
  ni constat chiffré daté), ni lues par les tests suivis : ceux-ci utilisent des
  données synthétiques ou les copies d'exemple de `imagesExample/`.
- Notes, analyses, constats chiffrés et contrôles qui dépendent de ces images :
  dans `/siril/sirilHome/notes_agents/`, exception à la règle des fichiers
  temporaires dans `tmp/`. Son `README.md` en décrit le contenu ; le compléter.

## Contrainte du rendu de la couche étoiles

- Dans la branche d'étirement de la couche étoiles (`StarStretchProcessor` /
  `ConservativeStarRenderer`), l'utilisateur exige uniquement un travail sur
  la transformation globale de l'histogramme : la même courbe RGB doit être
  appliquée à tous les pixels, indépendamment de leur position et de leur
  voisinage. Deux triplets RGB identiques doivent donner la même sortie.
- Ne pas introduire à cet endroit de renforcement par étoile, masque spatial,
  gain local, traitement du piédestal, filtrage, déconvolution, débruitage ou
  autre modification locale des pixels. Les mesures de profils et les
  diagnostics peuvent guider le choix d'une courbe commune à toute l'image ;
  ils ne doivent jamais piloter un traitement spatial sélectif.
- Les anciennes options sauvegardées ne doivent pas réactiver ces traitements.
  Cette contrainte concerne l'étirement de la couche étoiles, pas les étapes
  distinctes de restauration, séparation StarNet ou recomposition. Toute
  dérogation exige une nouvelle demande explicite de l'utilisateur.
