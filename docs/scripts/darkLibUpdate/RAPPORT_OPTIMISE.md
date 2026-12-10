# Amélioration du Système de Rapport de Validation

[Documentation](../../README.md) › [darkLibUpdate](README.md)

## Fonctionnement

L'option `--report` (`-R`) affiche un rapport à la fin du traitement. Elle est
désactivée par défaut ; `--no-report` annule une activation sauvegardée.

```
1. Les données sont collectées pendant le traitement
2. Les rejets sont enregistrés au fur et à mesure de la validation
3. Le rapport est généré à partir des données collectées
4. Seuls les groupes traités y figurent
```

Le rapport ne relance aucune analyse des fichiers. Les groupes dont le master
dark est déjà à jour n'y figurent pas.

```bash
# Validation (active par défaut) et rapport
python bin/darkLibUpdate.py -i /darks -v -R

# Validation sans rapport
python bin/darkLibUpdate.py -i /darks -v --no-report

# Rapport sans validation
python bin/darkLibUpdate.py -i /darks --no-validate-darks -R
```

## Structure du nouveau rapport

Les noms de groupes suivent la [clé de groupe](GUIDE.md#cle-de-groupe) ; les
tests et messages de rejet sont décrits dans
[la validation des darks](ROBUST_STATISTICS_UPDATE.md). Exemple :

### 1. Masters darks mis à jour
```
--- MASTER DARKS MIS À JOUR (2) ---
✅ TestCamera_T-10.0_E300_G100_O50_B1x1
   Fichier: TestCamera_T-10.0_E300_G100_O50_B1x1.fit
   Fichiers utilisés: 8/10
   Fichiers rejetés: 2

✅ TestCamera_T-10.0_E120_G200_O50_B1x1
   Fichier: TestCamera_T-10.0_E120_G200_O50_B1x1.fit
   Fichiers utilisés: 5/5
```

### 2. Détail des fichiers rejetés
```
--- FICHIERS REJETÉS PAR VALIDATION (3) ---

Groupe: TestCamera_T-10.0_E300_G100_O50_B1x1
  ❌ dark_001.fit
     Raison: Too many hot pixels: 2.45% > 1.0% (probable stars/light)
     Médiane: 125.3 ADU, MAD: 45.2
     Écart du fond / bruit : 0.031, Pixels chauds: 2.45%
     
  ❌ dark_007.fit
     Raison: Median too high: 2100.8 > 200.0 ADU (probable light leak)
     Médiane: 2100.8 ADU, MAD: 52.1
     Écart du fond / bruit : 0.840, Pixels chauds: 0.12%
```

### 3. Statistiques globales
```
--- STATISTIQUES GLOBALES ---
Master darks créés/mis à jour: 2
Fichiers darks traités: 15
Fichiers darks utilisés: 13
Fichiers darks rejetés: 2
Taux de réussite: 86.7%
```

## Collecte de données pendant traitement

### Structure interne
```python
self.validation_data = {
    'updated_masters': [
        {
            'group_key': 'TestCamera_T-10.0_E300_G100_O50_B1x1',
            'master_path': '/path/master.fit',
            'total_files': 10,
            'used_files': 8,
            'rejected_files': 2
        }
    ],
    'rejected_files': {
        'TestCamera_T-10.0_E300_G100_O50_B1x1': [
            {
                'filepath': '/path/dark_001.fit',
                'reason': 'Too many hot pixels: 2.45% > 1.0% (probable stars/light)',
                'statistics': {...}
            }
        ]
    }
}
```

### Points de collecte
1. **Début validation** : Reset des données de collecte
2. **Pendant validation** : Enregistrement de chaque rejet avec raison et stats
3. **Après stacking réussi** : Enregistrement du master créé
4. **Fin traitement** : Génération du rapport consolidé

## Scenarios d'utilisation

### 1. Traitement avec validation et rapport
```bash
python bin/darkLibUpdate.py -i /new_session -v -R
# Sortie: Validation + création masters + rapport détaillé
```

### 2. Traitement sans validation mais avec rapport  
```bash
python bin/darkLibUpdate.py -i /trusted_darks --no-validate-darks -R
# Sortie: Traitement sans validation + rapport des masters créés
```

### 3. Validation sans rapport
```bash
python bin/darkLibUpdate.py -i /darks -v
# Sortie: Validation + logs mais pas de rapport final
```

### 4. Aucun traitement nécessaire
```bash
python bin/darkLibUpdate.py -i /existing_darks -R
# Sortie: "Aucun master dark mis à jour et aucun fichier rejeté."
```

## Optimisations techniques

### Performance
- **Élimination doublons** : Plus de double parcours des fichiers
- **Calculs uniques** : Statistiques calculées une seule fois
- **Mémoire optimisée** : Collecte incrémentale des données

### Précision
- **Données réelles** : Rapport basé sur le traitement effectif
- **Traçabilité** : Lien direct entre validation et résultat
- **Cohérence** : Correspondance entre logs et rapport

### Configuration
```bash
# Sauvegarder préférences rapport
python bin/darkLibUpdate.py -v -R -S

# Utilisation avec config sauvegardée  
python bin/darkLibUpdate.py -i /new_darks
```
