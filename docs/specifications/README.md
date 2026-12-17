# Spécifications

[Documentation](../README.md)

Les spécifications énoncent ce que le traitement doit garantir. Les manuels et
les pages du processus décrivent ce que le code fait aujourd’hui. Une
spécification peut donc précéder sa mise en œuvre. Son statut et sa section
« État de mise en œuvre » indiquent alors les écarts avec le comportement
actuel.

## 1. Liste des spécifications

| Identifiant | Spécification | Statut |
|---|---|---|
| SPEC-001 | [Compatibilité thermique des darks et des lights](SPEC-001_COMPATIBILITE_THERMIQUE_DARKS_LIGHTS.md) | En cours de mise en œuvre : code et tests faits, validation sur données réelles en attente |
| SPEC-002 | [Adaptation du dématriçage aux filtres multibandes](SPEC-002_FILTRES_MULTIBANDES.md) | En cours de mise en œuvre : code et tests ciblés faits ; profil `ha-oiii` validé sur données réelles avec l’Optolong L-eXtreme (composition version 8, décision du 17/12/2026) ; autres profils activés sans essai réel |

## 2. Conventions

Chaque spécification :

- porte un identifiant `SPEC-nnn` stable, repris dans le nom de son fichier ;
- indique son statut : proposée, en cours de mise en œuvre, appliquée ou
  abandonnée ;
- numérote ses exigences, `EXG-nnn` ou `SPEC-<THÈME>-nnn`, où `<THÈME>` est
  une abréviation en majuscules du sujet de la spécification (par exemple
  `SPEC-FIL-001` pour les filtres de SPEC-002) ; la seconde forme évite les
  homonymes entre spécifications quand le code cite les exigences. Chacune est
  dite obligatoire ou recommandée, avec sa justification ;
- donne ses tests d’acceptation ;
- renvoie à la page de référence qui décrit le comportement actuel, et liste
  les écarts tant qu’elle n’est pas appliquée.

Une fois la spécification appliquée, les manuels décrivent le comportement
obtenu et renvoient aux exigences concernées, sans les recopier.
