# Classes de restauration et orchestration

[postProcess](README.md) · [Cosmic Clarity](cosmic-clarity.md)

Étape du processus : [05 — restauration](../../process/05_restoration.md).

La séquence connaît les étapes gradient, photométrie, Aberration Remover,
déconvolution et débruitage.
Elle conserve leurs instances et ne sélectionne pas leurs moteurs internes.
Par défaut, elle remplace les deux dernières étapes par
`RestorationChainProcessor`. Chaque orchestrateur organise ses propres enfants.
`--no-restoration-compare-chains` retrouve les comparaisons par étape.
Le service `RestorationSummary` produit une
[synthèse des essais et des éliminations](quality.md#synthèse-des-essais-et-des-éliminations)
à partir des audits, sans recalculer les verdicts.

| Module | Classe | Responsabilité |
|---|---|---|
| `lib/denoising.py` | `NoiseReductionProcessor` | Organiser le débruitage et sélectionner un candidat |
| `lib/denoising.py` | `SirilNoiseReductionProcessor` | Produire et contrôler uniquement le candidat Siril |
| `lib/deconvolution.py` | `DeconvolutionProcessor` | Organiser la déconvolution et sélectionner un candidat |
| `lib/deconvolution.py` | `SirilDeconvolutionProcessor` | Produire et contrôler uniquement les essais Siril |
| `lib/richardson_lucy.py` | `RichardsonLucyDeconvolutionProcessor` | Produire et contrôler uniquement les essais Richardson-Lucy amortis ([déconvolution](deconvolution.md#moteur-richardson-lucy-amorti)) |
| `lib/cosmic_clarity/processors.py` | `CosmicClarityDenoiseProcessor` | Produire et contrôler uniquement le candidat neuronal de débruitage |
| `lib/cosmic_clarity/processors.py` | `CosmicClaritySharpenProcessor` | Produire et contrôler uniquement le candidat neuronal de netteté |
| `lib/graxpert.py` | `GraXpertDenoiseProcessor` | Débruitage ONNX natif, automatique si des poids locaux valides sont présents |
| `lib/restoration_chains.py` | `RestorationChainProcessor` | Comparer les chaînes finales sur une référence commune |
| `lib/restoration.py` | `RestorationComparisonProcessor` | Mutualiser l’orchestration, les scores, les journaux et la publication |

Toutes ces classes héritent de `processor`. Les orchestrateurs concrets déclarent
leurs moteurs avec `parameter_children`, sans instanciation au moment de déclarer
les arguments. Les options neuronales communes sont déclarées une seule fois,
même quand les deux étapes sont enregistrées. Après parsing, la liaison des
paramètres prépare les classes des moteurs qui seront créés lors du traitement.

## Contrat et déroulement

`post_process(input_path, output_path, args=None)` reçoit l’image source et le
chemin de rapport JSON ; les surcharges suivent le contrat de `processor`.
Les moteurs essayés ([ci-dessous](#restoration-default-engines)) reçoivent
la même image et sont exécutés séquentiellement, dans l'ordre Cosmic Clarity,
Siril, puis Richardson-Lucy pour la netteté ou GraXpert pour le débruitage.
Chaque moteur
retourne son statut, son candidat, les mesures et les motifs de qualité.
L’orchestrateur retient seulement les candidats acceptés, calcule leurs scores,
copie le gagnant vers la sortie de l’étape et écrit les évaluations dans
le rapport de l’étape. En mode fiable, le gagnant doit avoir un score strictement
positif pour battre l’identité. Les scores sont décrits dans
[Cosmic Clarity](cosmic-clarity.md#score-de-sélection-utilisé), et les masques,
incertitudes et états UNKNOWN dans [Qualité astrophotographique](quality.md).

<a id="restoration-default-engines"></a>

### Moteurs essayés

`RestorationComparisonProcessor.engines` recense d'abord les moteurs activés
de l'opération :

| Opération | Moteurs activés | Option qui retire le moteur |
|---|---|---|
| Débruitage | Cosmic Clarity, Siril, GraXpert (poids locaux valides ou `--enable-graxpert`) | `--disable-clarity`, `--no-restoration-siril`, `--no-enable-graxpert` |
| Netteté | Cosmic Clarity, Siril, Richardson-Lucy amorti (hors mode `legacy`) | `--disable-clarity`, `--no-restoration-siril`, `--no-deconvolution-rl` |

Par défaut, seul le moteur par défaut de chaque opération est ensuite essayé
(`DEFAULT_ENGINES`) : GraXpert pour le débruitage, Richardson-Lucy amorti pour
la netteté. Ce choix vient d'une exécution de la chaîne complète sur dix
images (six galaxies, deux amas d'étoiles, une nébuleuse en émission et un
rémanent de supernova), tous moteurs activés et
[recherche réduite](#restoration-early-stop) active. La chaîne retenue
comprenait toujours GraXpert : GraXpert → Richardson-Lucy sur six images,
GraXpert seul sur quatre. La comparaison n'était pas exhaustive : sur neuf
images, le raccourci GraXpert n'a évalué que GraXpert seul, GraXpert → Siril
et GraXpert → Richardson-Lucy ; sur la dixième, les trois débruitages seuls
et les trois suites de GraXpert. Ce choix ne garantit donc pas qu'un autre
moteur ne ferait pas mieux sur une autre image.
`--restoration-all-engines` (désactivée par défaut) essaie tous les moteurs
activés. L'option sert aux chaînes complètes comme aux
étapes isolées (`--no-restoration-compare-chains`). Le mode `legacy` essaie
toujours tous les moteurs activés, pour garder ses comparaisons historiques
par étape.

Si le moteur par défaut d'une opération n'est pas activé (GraXpert sans poids
locaux ou désactivé, `--no-deconvolution-rl` pour Richardson-Lucy), tous les
moteurs activés de cette opération sont essayés. Le journal le signale par un
avertissement quand GraXpert automatique ne trouve pas ses poids, et par une
simple information quand le moteur a été écarté par une option
(`--no-enable-graxpert`, `--no-deconvolution-rl`) :

```text
Débruitage : moteur par défaut (graxpert) indisponible ; moteurs activés essayés : cosmic_clarity, siril
```

L'autre opération garde son moteur par défaut. Sans aucun moteur activé, la
liste reste vide, sans avertissement. Le journal de configuration indique
`moteurs par défaut (GraXpert, Richardson-Lucy)`, `moteurs tous activés` ou,
en mode `legacy`, `moteurs tous activés (mode legacy)`, et
la valeur de `restoration_all_engines` figure parmi les paramètres de la
[synthèse des essais](quality.md#synthèse-des-essais-et-des-éliminations).

Le rapport historique direct reste disponible en mode `legacy`. Aucun moteur neuronal n’est créé. Un refus de déconvolution
Siril permet d’évaluer l’autre candidat. En mode fiable, un échec technique d’un
moteur est audité puis les autres moteurs sont essayés ; le mode `legacy`
conserve le contrat historique des erreurs.
Sans candidat accepté, l’image d’entrée est conservée, avec `rejected` pour le
débruitage ou `no_safe_improvement` pour la déconvolution comparative.

Les moteurs Cosmic Clarity ne lancent plus le traitement Siril concurrent.
Siril reste cependant requis par leur propre contrôle des catalogues stellaires.
Les paramètres sont déclarés par les méthodes de classe des moteurs Siril.
Les moteurs créent directement un objet d’exécution par appel. Les modules
`denoising` et `deconvolution` n’exposent pas de fonctions globales
`add_arguments` ou `post_process` : utiliser les méthodes des classes. Les imports des orchestrateurs depuis `lib.postprocess` restent disponibles,
mais leurs définitions appartiennent désormais aux modules des traitements.

```python
from lib.denoising import NoiseReductionProcessor
from lib.deconvolution import DeconvolutionProcessor, SirilDeconvolutionProcessor
from lib.denoising import SirilNoiseReductionProcessor

# Déclarer les paramètres du moteur Siril sans créer d’instance :
SirilNoiseReductionProcessor.add_arguments(parser)

# Exécuter uniquement le moteur Siril avec les arguments déjà résolus :
result = SirilNoiseReductionProcessor().post_process(image, report, args)
```

## Sous-étapes dans les journaux

À l’intérieur de l’étape principale de restauration, les sous-étapes de restauration sont
annoncées en INFO par un titre entre deux lignes de `-`. Les lignes de `=`
restent réservées aux grandes étapes du pipeline.

```text
------------------------------------------------------------
Restauration — Préparation de la référence et des masques
------------------------------------------------------------
…
------------------------------------------------------------
Restauration — Calcul 01 : Débruitage avec GraXpert
------------------------------------------------------------
```

Dans la comparaison des chaînes, les titres signalent :

1. La préparation de la référence commune et des masques.
2. Chaque calcul distinct de débruitage ou de netteté, avec son numéro et son
   moteur : GraXpert et Richardson-Lucy par défaut, Siril ou Cosmic Clarity
   selon les moteurs essayés.
3. Le contrôle final de chaque variante admissible, identifié par le numéro
   de variante et sa chaîne. Le titre suivant, `Contrôle final : bruit, flux
   et artefacts`, annonce ces mesures après validation de la comparaison stellaire.
4. Le classement et la publication du résultat retenu, ou de l’image d’entrée
   lorsqu’aucune amélioration sûre n’a été retenue.

Une ligne INFO indique la variante courante et le nombre total de variantes.
Le bandeau de chaque nouveau calcul et ses lignes de durée indiquent la
séquence jusqu’au moteur courant, dans l’ordre d’application. Par exemple :

```text
Restauration — Calcul 01 : Débruitage avec GraXpert
Restauration — Calcul 02 : Débruitage avec GraXpert → Netteté avec Richardson-Lucy
```

Le titre donne la séquence jusqu'au calcul courant. Chaque opération reçoit
la sortie retenue de la précédente. Aberration Remover est une étape séparée,
avant cette restauration ; une étape future de la variante n'est pas incluse
dans le titre courant.
Une opération déjà en cache n’affiche pas de nouveau bandeau de calcul : sa
réutilisation est en DEBUG. Un contrôle final déjà en cache n’est pas annoncé
comme un nouveau contrôle. Les étapes non atteintes après rejet ne sont pas
annoncées.

Avec `--no-restoration-compare-chains`, chaque étape de déconvolution ou de
débruitage utilise aussi des sous-titres en `-` pour la préparation de référence,
les évaluations des moteurs et le classement. Le chemin historique Siril seul
en mode `legacy` annonce son évaluation puis la publication de son résultat.
Les mêmes messages apparaissent dans la console et le journal de post-traitement,
depuis postProcess comme depuis lightProcess.

## Vérification

```bash
PIP_NO_INDEX=1 .venv/bin/python -m pytest -q \
  tests/test_restoration.py tests/test_cosmic_clarity.py \
  tests/test_deconvolution.py tests/test_denoising.py
```

Les tests contrôlent les deux candidats sur la même entrée, leur sélection,
la conservation de l’original, les rejets et le mode Siril seul sans moteur
neuronal. Les scénarios comparatifs utilisent des moteurs simulés ; ils ne
constituent pas une validation supplémentaire avec Siril ou CUDA.

<a id="siril-execution-phases"></a>

## État et phases d’une exécution Siril

`_DenoisingExecution` et `_DeconvolutionExecution` sont des objets internes à
usage unique, créés par les moteurs `processor`. Ils portent les options copiées,
les chemins, les rapports et les étapes de l’appel ; ils ne sont pas des moteurs
publics supplémentaires et ne sont pas des singletons.

Le débruitage sépare construction du script, exécution Siril, évaluation de
qualité, publication et sauvegarde de l’audit. La déconvolution sépare détection,
construction de PSF, exécution et évaluation d’un essai, essai initial, recherche
adaptative, publication et audit. Ces méthodes remplacent les fonctions imbriquées
qui partageaient implicitement les variables de leur fonction englobante.

L’élargissement du recadrage utilise une fraction de dimension distincte de la
fraction minimale d’appariement. Élargir une zone ne change donc pas le seuil
configuré de correspondances. Le test de régression vérifie ce contrat.

Deux appels sur la même instance de moteur créent des états différents. Les
chemins de rapports doivent toutefois être distincts pour des exécutions
concurrentes : leur dossier de travail est déterminé par le rapport et recréé
au début de chaque appel. Les erreurs d’exécution restent propagées et auditées.

Les nouveaux masques, états UNKNOWN, diagnostics photométriques, options GraXpert
et règles des chaînes sont décrits dans [Qualité astrophotographique](quality.md).

Le moteur [GraXpert natif](graxpert.md) déclare ses services d’inférence et de
modèles dans la même hiérarchie de paramètres.


[Aberration Remover](aberration-stage.md) est une étape optique indépendante,
après la photométrie et avant la restauration. Il n'est plus comparé aux
moteurs de déconvolution. Son modèle et ses réglages restent configurables.

## Traçabilité des entrées et références d’évaluation

Dans `RestorationChainProcessor.post_process`, chaque variante commence sur
la référence commune. Après une étape acceptée, `current` devient le chemin
`output_image` renvoyé par ce moteur. L'appel suivant reçoit exactement ce
chemin, ainsi qu'une référence de qualité préparée sur cette entrée effective.
Un rejet ou un échec interrompt la variante ; aucune étape suivante n'est
exécutée sur la référence initiale pour contourner ce rejet.

Le cache d'opération inclut le SHA-256 du fichier d'entrée effectif, l'opération,
la classe du moteur, les paramètres et les dépendances. Une sortie déjà calculée
n'est réutilisée que pour cette clé. Chaque étape du rapport référence un
`operation_id` et son `input_sha256` ; l'opération détaille `input_image`,
`image_path`, `output_image` et ses masques. Ces champs permettent de contrôler
la continuité d'une chaîne même quand ses calculs sont partagés avec une autre.

Les contrôles locaux comparent l'entrée effective et le candidat du moteur.
`reference_for` refuse de réutiliser une référence attachée à un autre chemin.
Les contrôles finaux comparent volontairement le dernier candidat à la
**référence initiale commune**, pour mesurer le gain total de la chaîne sans
additionner les scores locaux. L'usage de cette référence par le contrôle final
ne signifie pas que les moteurs repartent de l'image d'origine. La copie
décalée des étoiles (`max_stellar_ghost`) compare deux images au même bruit :
pour une chaîne associant débruitage et netteté, `_final_evaluation` ne la
juge pas, elle l'est au contrôle local de la netteté ; voir
[copie décalée et pics](deconvolution.md#stellar-ghosts).

La publication copie le candidat final gagnant vers `restoration.fits`.
La séquence de post-traitement affecte ensuite cette sortie à `current_path`
et la transmet à AutoGHS. Une éventuelle adaptation de plage pour le rendu
est auditée séparément et conserve le FITS scientifique.

Les tests de chaînes utilisent des signatures de pixels cumulatives pour
vérifier toutes les variantes : image effectivement consommée, référence
locale, empreinte d'entrée, sortie intermédiaire, réutilisation du cache et
référence finale. Ils vérifient la limite de deux traitements et l'absence de
répétition de type, avec et sans ordre inverse, indépendamment d'un champ
astronomique ou d'un modèle réel.

Les [aperçus JPEG AutoStretch de restauration](restoration-previews.md) sont
activés par défaut pour l'entrée, les résultats des moteurs et la sortie finale.
Ils partagent la courbe de l'entrée pour faciliter les comparaisons, sans
modifier les FITS. `--no-restoration-previews` désactive ces exports.

La limite de deux traitements s'applique à toutes les variantes de restauration :
identité, moteur seul, ou une netteté associée à un débruitage. Deux nettetés,
deux débruitages et les chaînes à trois étapes sont interdits. Aberration Remover
n'appartient pas à ces variantes : son étape précède la restauration.

## Comparer plusieurs répertoires de résultats

Le script [compareRestoration](../compareRestoration/README.md) extrait les
variantes et opérations de plusieurs `restoration.json` dans un tableau HTML
filtrable et un CSV. Il distingue les contrôles finaux des contrôles locaux,
conserve les alertes non bloquantes et ne relance aucun traitement.

Le rapport global des nouvelles comparaisons de chaînes est une synthèse v2.
Les populations scientifiques restent dans les audits locaux et finaux
référencés par `audit_path` : voir
[organisation et compatibilité des rapports](restoration-reports.md).

<a id="restoration-early-stop"></a>

## Recherche réduite guidée par les débruitages seuls

`RestorationEarlyStop` (`lib/restoration_early_stop.py`) réordonne le plan
des chaînes et le réduit après deux décisions. Il est actif par défaut ;
`--no-restoration-early-stop` évalue toutes les chaînes prévues.

Le plan commence par la référence inchangée, puis les débruitages seuls,
GraXpert en tête, les autres dans l'ordre du plan (Cosmic Clarity, Siril).
Le déroulement est le suivant :

1. **Raccourci GraXpert.** Si GraXpert seul est accepté par ses contrôles
   locaux et finaux avec un `selection_score` au moins égal à
   `--restoration-early-stop-score` (0,32 par défaut), seules ses suites
   débruitage → netteté sont évaluées : netteté Siril d'abord, puis les autres
   nettetés dans l'ordre du plan (Richardson-Lucy). La recherche s'arrête
   ensuite, même si ces suites sont rejetées. Sans netteté disponible, elle
   s'arrête aussitôt. Les autres débruitages seuls ne sont pas évalués.
2. **Sélection du meilleur débruitage seul.** Sinon (rejet, erreur, score
   absent ou sous le seuil), les autres débruitages seuls sont évalués. Le
   meilleur d'entre eux, GraXpert compris, est celui qui est accepté avec le
   `selection_score` le plus élevé, strictement positif ; à égalité, GraXpert
   est gardé. Seules ses suites sont ensuite évaluées :
   - ce débruitage suivi de chaque netteté, Siril d'abord, netteté Cosmic
     Clarity comprise ;
   - avec `--restoration-reverse-order`, chaque netteté suivie de ce débruitage.

   Les associations des autres débruitages et les nettetés seules ne sont pas
   exécutées.
3. **Aucun débruitage seul accepté avec un score strictement positif.**
   Seules les nettetés seules sont évaluées, puis la recherche s'arrête.

La netteté Cosmic Clarity n'est pas une suite du raccourci : son gain de FWHM
peut retirer une part notable du flux stellaire. Elle est essayée après la
sélection, où le critère
[`stellar_flux_loss`](deconvolution.md#contrôles-dacceptation) la juge.
Un débruiteur absent du plan (GraXpert sans poids locaux, moteur désactivé)
est sauté ; sans GraXpert, la recherche commence directement par la
sélection. Sans aucun débruitage seul dans le plan, celui-ci n'est pas modifié.

Avec les [moteurs par défaut](#restoration-default-engines), le plan compte
4 variantes : référence, GraXpert seul, Richardson-Lucy seul et GraXpert →
Richardson-Lucy. GraXpert seul est évalué en premier. Accepté avec un score
au moins égal au seuil, il n'est suivi que de GraXpert → Richardson-Lucy ;
accepté avec un score strictement positif sous le seuil, il est retenu par la
sélection, qui évalue la même chaîne et, avec `--restoration-reverse-order`,
Richardson-Lucy → GraXpert. Rejeté, en erreur ou sans score strictement
positif, il laisse évaluer Richardson-Lucy seul, qui n'est évalué que dans
ce cas.

Exemple avec `--restoration-all-engines`, trois débruitages et trois nettetés
(16 variantes) : GraXpert
seul obtient 0,25, sous le seuil ; Cosmic Clarity seul est rejeté par ses
contrôles locaux et Siril seul obtient 0,20. GraXpert reste le meilleur
débruitage seul : seules les chaînes GraXpert → Siril, GraXpert → Cosmic
Clarity et GraXpert → Richardson-Lucy sont encore évaluées, soit 7 variantes
sur 16 avec la référence et les trois débruitages seuls.

Le choix final reste le meilleur score strictement positif parmi les
variantes **évaluées** ; les variantes non exécutées ne sont pas des rejets et
leur score est inconnu. Le score est celui du
[comparatif des chaînes](quality.md#comparatif-des-chaînes-acceptées), sans
unité. Le seuil de 0,32 a été réglé empiriquement sur dix images évaluées
en recherche complète : une chaîne commençant par GraXpert y gagnait toujours,
GraXpert seul obtenait au moins 0,337 et les chaînes sans GraXpert au plus
0,309. Pour un débruitage seul, le score ne mesure que le gain de bruit : une
intégration longue, peu bruitée, l'abaisse sans qu'une autre chaîne fasse
mieux, d'où un seuil proche de cette borne. Il n'est pas validé au-delà ; une image où une autre chaîne
dépasserait nettement GraXpert seul peut être tranchée sans l'avoir essayée.

La sélection suppose qu'une netteté gagne surtout après le débruitage seul le
mieux noté. Cette hypothèse n'est pas validée : une association d'un
débruitage moins bien noté, ou une netteté seule, pourrait dépasser les
chaînes évaluées sans avoir été essayée. La recherche complète
(`--no-restoration-early-stop`) reste la référence pour le vérifier.

| Option | Défaut | Rôle |
|---|---|---|
| `--restoration-early-stop` / `--no-restoration-early-stop` | activé | Recherche réduite ci-dessus, ou recherche complète |
| `--restoration-early-stop-score` | `0.32` | Score minimal de GraXpert seul pour le raccourci, nombre fini strictement positif |

Les anciens seuils de gain FWHM et de gain de bruit de l'arrêt anticipé
n'existent plus ; leurs clés mémorisées (`restoration_early_stop_fwhm_gain`,
`restoration_early_stop_noise_gain`) sont ignorées.

Le rapport global contient le champ `early_stop` :

| Champ | Contenu |
|---|---|
| `enabled`, `triggered` | Recherche réduite active ; variantes effectivement non exécutées |
| `preferred_denoiser` | `denoise:graxpert` pendant le raccourci, puis débruitage seul retenu (`denoise:<moteur>`) ; `null` sans GraXpert avant la sélection ou si aucun débruitage seul n'est accepté avec un score strictement positif |
| `minimum_score` | Seuil appliqué au raccourci |
| `follow_up_chains` | Suites prévues du raccourci, puis variantes retenues après la décision, par exemple `["denoise:graxpert", "sharpen:siril"]` |
| `assessments` | Un verdict par débruitage seul évalué : `preferred`, `preferred_score` (`null` si rejet, erreur ou score non fini) ; `minimum_score` et `eligible` pour GraXpert dans le raccourci, `null` pour les autres ; `assessment` reprend le dernier |
| `planned_variant_count`, `evaluated_variant_count`, `skipped_variant_count` | Variantes prévues, évaluées et non exécutées |
| `reason` | `graxpert_score_reached`, `best_denoiser_selected`, `no_denoiser_accepted`, `preferred_chain_unavailable` (aucun débruitage seul dans le plan) ou `disabled` ; `pending` dans le rapport écrit pendant l'exécution, avant la décision |

Les rapports antérieurs peuvent contenir les motifs `cosmic_clarity_score_reached`
(raccourci Cosmic Clarity) et `full_search_required` (recherche complète après
échec des raccourcis), qui ne sont plus produits.

Le journal annonce le score de chaque débruitage seul, face au seuil pour
GraXpert, le débruitage retenu et le nombre de variantes non exécutées. La
synthèse texte, l'index HTML et le
[comparateur](../compareRestoration/README.md) en donnent le motif et
signalent un classement partiel.

Aberration Remover ne fait plus partie de ce raccourci : il possède sa
[propre étape conditionnelle](aberration-stage.md), avant la restauration.

Vérification : `tests/test_restoration_early_stop.py` couvre le plan, les
suites du raccourci, la sélection du meilleur débruitage seul (égalité, rejet,
score nul), le cas sans débruitage accepté, la validation du seuil et la
priorité CLI/JSON, avec des moteurs simulés. Ni le seuil ni l'hypothèse de
sélection ne sont validés par ces tests.
