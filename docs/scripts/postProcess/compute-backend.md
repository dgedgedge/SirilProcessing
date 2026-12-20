# Politique commune de calcul

[postProcess](README.md) › Calcul CPU/GPU

[`ComputeConfig`](../../../lib/compute_config.py) déclare la politique commune
`--compute-backend auto|cpu`, avec **auto par défaut**. Cette classe dérive
de `ParameterizedComponent`, n'importe aucune bibliothèque GPU et ne charge
aucun modèle. Sa méthode `add_arguments` évite les déclarations multiples dans
les parseurs de la séquence et de ses moteurs.

## Choix du périphérique

| Moteur | auto | cpu |
|---|---|---|
| Cosmic Clarity | CUDA disponible, puis MPS Apple disponible, CPU sinon | PyTorch CPU |
| GraXpert | Fournisseur ONNX GPU/CoreML fonctionnel, CPU sinon | ONNX CPU |
| AutoGHS | CuPy/CUDA après contrôle et budget VRAM ; NumPy sur Mac ou si CUDA inutilisable | NumPy/SciPy |
| Couleur finale, bruit et filtres diffus | PyTorch CUDA puis MPS, CPU sinon ; petits lots de bruit sur CPU | NumPy/SciPy |

En `auto`, chaque moteur qui choisit le CPU faute d'accélérateur utilisable
émet un **WARNING** avec son nom, l'OS et la cause. Cela couvre un paquet/pilote
absent, une VRAM insuffisante, un fournisseur ONNX absent ou non initialisable.
Sur Mac, AutoGHS précise que son moteur n'implémente
pas Metal : ce n'est pas une invitation à installer CUDA sur Apple Silicon.
Un choix CPU explicite ne produit pas cet avertissement.

Chaque moteur vérifie ses propres dépendances : un CUDA disponible dans PyTorch
n'installe ni CuPy ni un fournisseur ONNX GPU. Le choix du calcul ne désactive
pas les moteurs et ne remplace pas leurs dépendances manquantes. Les commandes
Siril et le moteur interne StarNet conservent leurs propres réglages.

### Réserves GPU rendues au pilote

Les étapes du post-traitement s'exécutent dans un même processus. PyTorch
et CuPy gardent en réserve la mémoire libérée par une étape pour la réutiliser.
Le pilote la compte alors comme occupée, et l'étape suivante pourrait choisir
le CPU faute de mémoire libre. Pour l'éviter,
[`release_accelerator_memory`](../../../lib/gpu_memory.py) rend ces réserves au
pilote :

- avant chaque étape de la séquence de post-traitement ;
- juste avant la mesure de mémoire libre des moteurs PyTorch (couleur finale,
  bruit, filtres diffus, Richardson-Lucy) et d'AutoGHS.

La fonction lance d'abord le ramasse-miettes Python. Elle vide ensuite la
réserve PyTorch CUDA, ou, sans CUDA, la réserve MPS lorsqu'elle est utilisée,
ainsi que les réserves CuPy de mémoire GPU et de mémoire hôte épinglée. Seules les
bibliothèques déjà chargées sont concernées : la fonction n'en importe aucune.
Elle ne crée pas de contexte CUDA pour mesurer : sans PyTorch CUDA initialisé
ni réserve CuPy utilisée, rien n'est mesuré. Sinon, une ligne INFO donne la
mémoire libre avant et après, par exemple « Couleur finale : réserves GPU
vidées (torch-cuda, cupy) ; mémoire libre 4.88 → 7.90 Go ». La fonction
laisse remonter les erreurs CUDA. Entre deux étapes, une telle erreur arrête la
séquence. Pendant un précontrôle en mode auto, elle conduit au choix du CPU
avec avertissement, comme tout échec de précontrôle.

Mesure sur une carte de 8 Go et une image RGB d'environ 31 mégapixels.

- Sans libération, la réserve PyTorch laissée par la restauration ramenait la
  mémoire libre à 7,02 Go. AutoGHS (besoin estimé à 6,02 Go, au-delà de 80 %
  de 7,02 Go) et la couleur finale passaient donc sur CPU. Une mesure isolée
  après une déconvolution Richardson-Lucy de même taille attribue environ
  1,2 Go à cette réserve.
- Une fois AutoGHS sur CUDA, sa réserve CuPy d'environ 3 Go laissait 4,9 Go à
  la couleur finale.
- Avec la libération, AutoGHS et la couleur finale mesurent 7,9 Go libres et
  s'exécutent sur CUDA.

Avec la même entrée, la recherche AutoGHS prend les mêmes décisions sur CPU et
sur CUDA ; les rendus diffèrent d'au plus 1,1e-6. Ces mesures portent sur un
seul matériel.

La résolution automatique intervient **avant le calcul**. Pour ONNX, un
fournisseur annoncé mais non initialisable peut conduire au choix CPU pendant
le chargement de la session, avant le premier appel d'inférence. Les erreurs de
contrat de modèle ne sont pas traitées comme une absence d'accélérateur.

Après démarrage, **AutoGHS en mode auto** peut reprendre une seule fois sur
CPU si CuPy signale précisément un manque de mémoire CUDA. Il repart de
l'entrée linéaire du moteur GHS avec les étoiles déjà rendues, sans relancer
StarNet ni publier les essais partiels. Les autres erreurs CUDA, les erreurs
de données et le manque de mémoire hôte restent des échecs. Le choix interne
CUDA forcé interdit cette reprise.

Pour les autres moteurs, une panne ne déclenche pas de reprise automatique.
GraXpert conserve son option historique **explicite** `--graxpert-cpu-fallback` :
seule son activation autorise à recommencer l'image sur CPU après une panne GPU.

## Configuration, surcharges et transmission

La valeur générale suit CLI > JSON > défaut auto et se sauvegarde avec `-S` :

```bash
.venv/bin/python bin/postProcess.py image_RGB_lineaire.fits rapports/ \
  --compute-backend auto -S
```

L'ancienne valeur globale `cuda`, sur la ligne de commande ou dans le JSON,
est convertie en `auto` avec un avertissement de migration. Elle n'impose plus
NVIDIA : le CPU reste possible si l'accélération échoue au précontrôle. Le JSON
n'est réécrit que si `-S` est demandé. Les choix publics sont `auto` et `cpu` ;
il n'est pas nécessaire d'indiquer le fabricant ou le moteur Apple.

Les surcharges propres aux moteurs restent prioritaires :

- `--cosmic-device auto|cpu|cuda|mps` ; défaut `null`, donc héritage du choix général ;
- `--quality-noise-backend`, `--quality-diffuse-backend`, `--final-color-backend` : `auto|cpu|cuda|mps`, défaut `null` ;
- `--graxpert-gpu` / `--no-graxpert-gpu` ; défaut `null`, donc héritage également ;
- `--deconvolution-rl-backend auto|cpu|cuda|mps` pour le Richardson-Lucy amorti ;
  défaut `null`, donc héritage du choix général.

Les anciennes valeurs JSON `cosmic_device: "cuda"` ou `graxpert_gpu: false`
restent des choix explicites. Elles ne sont pas écrasées par le réglage général.
Retirer ces clés ou les mettre à `null` permet de retrouver l'héritage. Le choix
`cosmic_device: "auto"` constitue une surcharge automatique de ce seul moteur,
même si la politique générale est CPU.

`ComputeConfig.requested(args, override)` résout une surcharge non nulle puis
`compute_backend`, sinon auto. GraXpert adapte son ancienne surcharge booléenne
au choix GPU/CPU. `Config.bind_parameters` transmet `compute_backend` comme un
paramètre commun à toutes les classes enregistrées ; les instances et moteurs
créés tardivement conservent leurs instantanés indépendants. Les moteurs
résolvent leurs périphériques au moment prévu par leur propre cycle de vie.

La CLI journalise la politique commune. Les rapports Cosmic Clarity conservent
le périphérique PyTorch effectif, ceux de GraXpert les fournisseurs ONNX et la
politique demandée, ceux d'AutoGHS le backend choisi et le motif du précontrôle.

## Vérifications

`tests/test_compute_config.py` vérifie la déclaration unique, le défaut auto,
la sauvegarde et les priorités, la transmission aux moteurs tardifs et les
surcharges historiques et la migration de l'ancien choix global CUDA.
Les avertissements de choix CPU automatique, leur cause et leur absence en CPU
forcé sont testés pour PyTorch, ONNX et NumPy/CuPy, notamment sur Mac simulé.
Les disponibilités CUDA/MPS simulées vérifient la sélection
CPU/CUDA/MPS ; un fournisseur ONNX non initialisable est testé séparément d'une
inférence déjà commencée. Ces doubles ne valident pas une exécution matérielle
GPU. Les tests des moteurs conservent leurs contrôles de panne et de reprise
explicitement autorisée.

Voir les détails de [Cosmic Clarity](cosmic-clarity.md),
[GraXpert](graxpert.md), et du [backend AutoGHS](auto-ghs-algorithm.md#cpu-cuda-et-ressources).

## Installation commune

`bin/install_dependances.sh` détecte Linux CUDA ou Apple Silicon et sélectionne
les dépendances adaptées. `--test` vérifie le venv sans le modifier ; `--reset`
le recrée complètement. Voir [le guide commun](../install_dependances/README.md).

`bin/install_dependances.sh` prépare et vérifie les trois dépendances CUDA dans le
même venv. Voir [Installation CUDA](../install_cuda/README.md). L’option
`--compute-backend` choisit le moteur et ne réalise pas cette installation.

Sur Apple Silicon, utiliser [l'installation Mac](../install_macos/README.md)
avec `bin/install_dependances.sh`. CoreML peut répartir GraXpert entre CPU, GPU et
Neural Engine ; AutoGHS reste sur CPU. Le choix `mps` est une surcharge
des moteurs compatibles, pas une valeur de la politique globale. Voir
[les opérations PyTorch et leurs limites](torch-compute.md).
