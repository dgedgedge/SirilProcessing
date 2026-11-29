# Réservation du GPU

[postProcess](README.md) › Réservation du GPU

`lib.gpu_lease.GpuLease` donne aux traitements d'images la priorité sur le
modèle de langage local utilisé par les [agents](../../agents/DELEGATION.md).
`bin/lightProcess.py`, `bin/postProcess.py` et `bin/solarEclipseGif.py` l'activent
pendant tout leur traitement, une fois les arguments lus, erreurs et enfants
compris (Siril, StarNet) ; `lightProcess.py --dry-run` ne l'active pas. Aucune
option n'est nécessaire.

## 1. Fonctionnement

| Fichier de `$XDG_RUNTIME_DIR/siril-gpu/` | Verrou `flock` | Détenteur |
|---|---|---|
| `priority.lock` | Partagé | Chaque traitement, toute son exécution |
| `infer.lock` | Exclusif | Une inférence, une seule à la fois |
| `release.json` | — | Adresse d'état du serveur d'inférence |

Au démarrage, un traitement :

1. prend `priority.lock` : aucune nouvelle inférence ne peut commencer ;
2. attend `infer.lock` : le client de l'inférence en cours, qui surveille la
   priorité toutes les 0,5 s, ferme sa connexion ;
3. attend que le serveur annonce `is_sleeping` : il a déchargé le modèle.

L'inférence prend ses verrous dans l'ordre inverse. Une requête ne peut donc pas
partir entre le contrôle et le début du calcul, ce qu'une lecture de la mémoire
GPU ne garantirait pas. L'attente totale est limitée à 90 s ; ensuite le
traitement continue avec un avertissement. Sans inférence récente, il n'attend pas.

Le noyau libère les verrous à la fin du processus, même tué. Un enfant survivant
n'en hérite pas.

## 2. Cas dégradés

Le traitement n'échoue jamais à cause de la réservation : répertoire de session
absent, verrou inaccessible, serveur arrêté ou plateforme sans `flock` sont
tolérés. `SIRIL_GPU_LEASE=0` désactive la réservation (utilisé par les tests).

## 3. Limites

- Le modèle n'est déchargé qu'après le délai d'inactivité du serveur. Le
  raccourcir exige un réglage système par l'utilisateur ; voir
  [l'administration](../../agents/DELEGATION.md#6-administration).
- Un client qui ignore le protocole (interface web du serveur, autre programme)
  peut réveiller le modèle pendant un traitement.
- La réservation couvre tout le traitement, y compris ses étapes sans GPU et les
  calculs sur processeur.
- Les verrous valent pour un utilisateur et une machine.

## 4. Vérification

```bash
.venv/bin/python -m pytest -q tests/test_gpu_lease.py
```

Les tests contrôlent aussi l'activation par les trois scripts, avec une réservation
simulée.
