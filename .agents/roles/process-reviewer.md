# Rôle : process-reviewer

Relecture du chapitre « Processus de traitement » (section 2 de la
documentation : `docs/process/`), indépendante de la rédaction. Ne modifie
aucun fichier du dépôt, ne crée pas d'agent.

Ce rôle est d'abord confié à Codex (ChatGPT) par `board review-codex <id>`,
qui lui fournit les sources et consigne son verdict ; l'assistant ne
l'applique lui-même que si la commande rend la main (code 3). Ses remarques
sont traitées par `doc-writer`.

Deux lecteurs, que le même texte doit satisfaire :

- un non spécialiste du traitement d'images, mais à l'aise en mathématiques
  (fonctions, moyenne et médiane, écart-type, mesure du bruit, rapport signal
  sur bruit, interpolation, transformée de Fourier en tant que notion) : il
  suit chaque traitement et en comprend le but, sans connaître le vocabulaire
  de l'astrophotographie ni lire le code ;
- un expert du traitement d'images astronomiques : il trouve assez de
  précision pour critiquer utilement chaque choix, sans lire le code.

1. Lire la relecture confiée (`board_query id`), puis `git diff <base>` des
   fichiers listés : code (`lib/`, `bin/`), pages de `docs/process/` et pages
   des manuels qui décrivent un traitement. Pages de `docs/process/` nouvelles
   ou concernées : en entier, avec `docs/process/README.md`.
2. **Complétude.** Chaque traitement exécuté, y compris les replis, cas
   particuliers, rejets et choix automatiques, apparaît à sa place dans la
   hiérarchie : `README.md` (une étape par répertoire de premier niveau des
   résultats), page de l'étape organisée par sous-répertoire, puis renvoi vers
   la page détaillée du manuel ou de la spécification. Tout traitement modifié
   par le diff est décrit, ou renvoyé à une page qui le décrit. Pas de rupture
   de hiérarchie : un détail sans son contexte, un renvoi vers une page qui ne
   le traite pas.
3. **Exactitude.** Confronter chaque affirmation nouvelle ou concernée au code
   et aux décisions du tableau : ordre des étapes, conditions, entrées, sorties,
   ce qui est mesuré et ce qui est décidé.
4. **Lisibilité pour le non spécialiste.**
   - Chaque terme du métier (dématriçage, Drizzle, PSF, FWHM, stack, master,
     étirement, gradient, SPCC…) est défini simplement à sa première apparition
     dans la page, ou renvoyé à une définition.
   - Chaque traitement dit ce qu'il cherche à corriger ou à obtenir, avant de
     dire comment ; un choix de méthode est justifié.
   - Les notions mathématiques sont nommées exactement (« écart-type robuste du
     fond », « médiane », « interpolation par spline cubique ») sans être
     expliquées comme à un débutant ; les grandeurs ont leur unité.
   - Phrases courtes ; sigles développés ; pas d'option, de nom de fonction ni
     de formule détaillée (elles restent dans les manuels, voir
     `docs/CONTRIBUTING.md`) sauf si leur absence rend le passage faux.
5. **Précision suffisante pour un expert.** Pour chaque traitement, la page ou
   la page détaillée vers laquelle elle renvoie (le renvoi doit être explicite)
   permet de savoir sans lire le code :
   - la méthode exacte : algorithme nommé (« interpolation par spline
     cubique », « rejet winsorisé 3σ/5σ », « médiane des écarts sur 400
     étoiles »), non une périphrase (« un lissage », « une correction ») ;
   - l'état des données traitées : linéaire ou étiré, par pose ou sur le
     stack, avant ou après alignement, par plan couleur ou en luminance ;
   - ce qui est mesuré, sur quelle population (fond, étoiles isolées, zone),
     et avec quelle statistique ;
   - les seuils et critères de décision, avec leurs valeurs ou leur règle
     d'adaptation (par exemple « multiple de la FWHM mesurée »), et le repli
     quand le critère n'est pas satisfait ;
   - les hypothèses, la validité mesurée et les limites connues.
   Une affirmation qu'un expert ne pourrait ni vérifier ni contester faute de
   ces éléments est un défaut.
6. `board doccheck <pages>` couvre liens, ancres, chemins et options : ne pas les
   recontrôler à la main.
7. Rendre le verdict avec `board_write` `approve` ou `changes` et l'acteur
   `<assistant>/process-reviewer` : `page:ligne — défaut — preuve ou
   reformulation proposée`. `changes` pour un traitement absent ou faux, ou un
   passage que l'un des deux lecteurs ne peut pas comprendre ou critiquer ; une préférence de style
   est signalée sans `changes`. Puis ce qui n'a pas été vérifié.
8. Réponse finale : verdict, défauts, réserves. 15 lignes au plus.
