# Pose unique après sélection

[Stacking](README.md) › Pose unique

Étape du processus : [01 — calibration](../../../../process/01_calibration.md).

## 1. Déclenchement et résultat

Lorsqu'une seule pose indépendante reste après sélection qualité ou après
un contrôle géométrique ultérieur, `run_stack` la transmet aux étapes suivantes
sans empilement. Ce parcours prend aussi le pas sur `drizzle=force` : aucune
répétition de pondération ne transforme une pose unique en plusieurs poses.

Le processeur `SingleExposureProcessor` (`lib/single_exposure.py`) publie une
copie distincte au chemin de sortie attendu, `<cible>_combined.fits` :

- image monochrome ou déjà RGB : copie sans modification des pixels ;
- image CFA : dématriçage individuel par `calibrate_single input.fits -debayer
  -prefix=rgb_`, sur une copie de travail, sans nouvelle soustraction de dark
  ni correction de flat.

La source calibrée reste intacte. Une sortie CFA qui n'est pas RGB est refusée
avant publication. Aucun `register`, `seqapplyreg`, `seqplatesolve` ou `stack`
n'est exécuté après détection de la pose unique. La résolution **individuelle**
finale reste tentée sur la copie publiée ; son échec conserve l'image.
Les règles générales sont dans [Astrométrie du stacking](ASTROMETRY.md).

Si une unique entrée est disponible dès l'entrée du processeur de session,
le comportement existant est conservé : son chemin est renvoyé directement,
sans lancer les étapes de sélection et d'empilement.

## 2. Rapports et encart

Pour une pose unique issue de la sélection, le rapport `.drizzle.json` conserve
les rejets et la provenance, avec `stacking_skipped=true`, une seule source
dans `final_selection`, une seule entrée effective et aucune répétition.
`initial_astrometry.status="skipped"` distingue une étape non nécessaire d'un
échec ; si un essai avait déjà eu lieu, son statut est conservé.

Le bandeau « Image unique, empilement ignoré » explique ce passage direct.
L'encart final affiche « Image unique, sans empilement (retenue/total) : 1/N »,
avec les caractéristiques d'acquisition de cette pose sur la même ligne.
Les commandes et journaux du dématriçage sont dans `05_stacking/single_exposure/`.

## 3. Vérifications

```bash
.venv/bin/python -m pytest -q tests/test_single_exposure.py
SIRIL_API_INTEGRATION=1 .venv/bin/python -m pytest -q tests/test_siril_api_integration.py -k single_survivor
```

Les tests contrôlent la conservation des sources, les comptes et rejets,
l'absence des commandes de séquence, Drizzle forcé, les exclusions tardives et
les erreurs de dématriçage. Les deux essais réels avec Siril 1.4.5 partent de
trois poses synthétiques, rejettent les deux poses floues et publient la pose
restante en monochrome ou RGB depuis CFA. Ils vérifient les pixels, les
dimensions et l'absence d'empilement ; ils ne mesurent pas la qualité d'une
image astronomique réelle.
