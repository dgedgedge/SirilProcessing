# Signal sonore de fin de traitement

[postProcess](README.md) › Signal sonore

## 1. Utilisation

`postProcess.py` et `lightProcess.py`, ainsi que leurs lanceurs, jouent un
**carillon ascendant après une fin réussie**, par défaut. Le signal intervient
après la sortie du contexte de protection énergétique. Il est émis une seule fois pour la
commande complète, y compris lorsque lightProcess enchaîne plusieurs sessions
et le post-traitement. Une erreur, une interruption ou `--dry-run` reste silencieux.

`--no-completion-sound` désactive le signal ; `--completion-sound` le réactive.
La priorité est **CLI > JSON > défaut**, avec mémorisation uniquement sur
`--save-config`. La clé JSON est `completion_sound` (booléen).

## 2. Classe et synthèse

[`CompletionSound`](../../../lib/completion_sound.py) hérite de
`ParameterizedComponent` : il s’agit d’un service configurable, pas d’un
traitement d’image. Les scripts principaux l’enregistrent dans `Config` et
appellent directement `CompletionSound().play(args)` après succès. Les moteurs
et orchestrateurs d’image ne déclenchent aucun son.

`CompletionSound.write_dong(path)` écrit un WAV mono PCM signé 16 bits,
22 050 Hz, de 2 secondes. Le signal est un arpège majeur ascendant de quatre
notes de cloche, do5, mi5, sol5 et do6 (523, 659, 784 et 1 047 Hz), espacées
de 140 ms. Chaque note additionne trois harmoniques (rangs 1, 2 et 3, poids
0,6, 0,25 et 0,15), d’autant plus amorties que leur rang est élevé, avec une
attaque de 5 ms ; la dernière note s’éteint plus lentement que les trois
premières. Le signal est normalisé à une crête de 90 % de la pleine échelle,
puis éteint sur les 50 dernières millisecondes ; le volume entendu dépend du
volume système. La bibliothèque standard Python suffit à la synthèse.

`play(args=None)` retourne `True` si un lecteur signale une lecture réussie,
`False` si le signal est désactivé, simulé ou indisponible. Chaque appel crée
son WAV dans un dossier temporaire, puis le supprime après la lecture.
La génération et la lecture n’utilisent aucun fichier d’observation.

## 3. Compatibilité et limites

| Système | Lecture prévue |
| --- | --- |
| Linux | `paplay`, puis `pw-play`, puis `aplay`, avec repli sur `ffplay` |
| macOS | `afplay`, avec repli sur `ffplay` |
| Windows | `winsound.PlaySound`, bibliothèque standard Python |

Les exécutables sont recherchés dans `PATH`, sans shell. Chaque tentative de
lecteur externe est limitée à cinq secondes. L’absence de sortie audio ou un
échec de lecture produit un avertissement et conserve le succès du traitement.
Aucun lecteur n’est installé automatiquement.

Les tests contrôlent le format, la crête, la décroissance du WAV et l’ordre
ascendant des notes, mesuré par spectre au départ de chacune, ainsi que les
appels Linux/macOS/Windows simulés, les erreurs, les délais dépassés et le
nettoyage. Les tests CLI contrôlent un seul appel après succès et aucun après
échec ou simulation. La lecture réellement audible, notamment sur macOS et
Windows, doit être vérifiée sur les machines concernées ; les tests simulés
ne constituent pas cette validation.
