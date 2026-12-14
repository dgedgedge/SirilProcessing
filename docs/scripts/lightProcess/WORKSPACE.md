# Répertoires de travail et nettoyage

[Documentation](../../README.md) › [lightProcess](README.md)


Les [étapes numérotées](output-layout.md) séparent calibration, mosaïque et
post-traitements. Les temporaires de calibration utilisent
`<work-dir>/<objet>/01_calibration/[<panneau>/]`, avec un dossier par session
sous `01_session/<session>/`.

Chaque session dispose de son espace de travail. Les séquences d’entrée y
référencent les acquisitions, tandis que `flat_process/` et `process/`
contiennent les sorties intermédiaires de Siril.

Lors d’un calcul effectif, ces répertoires de conversion sont nettoyés avant
leur réutilisation. Un échec du nettoyage est journalisé. Les dossiers de
séquences temporaires des lights et des flats sont nettoyés après traitement,
sauf avec `--keep-intermediate`.

À chaque niveau (objet, panneau, session) qui possède des dossiers de
calibration, `dark_process/`, `bias_process/` et `flat_process/` reçoivent les
journaux de création des masters : journal cumulé `master_dark.log`,
`master_bias.log` ou `master_flat.log` au niveau `--log-level`, et journal et
plan d’appels Siril de chaque empilement. Ces journaux sont ajoutés à chaque
exécution et conservés même en cas d’échec ; voir
[la calibration par niveau](SESSIONS.md#calibration-par-niveau).

Les calibrations exportées sont des copies indépendantes dans l’arborescence
de sortie. Leur conservation ne dépend pas des liens temporaires. Les étapes
du stack final utilisent leurs [dossiers dédiés](treatments/STACKING.md).

Les différences entre nettoyage automatique, `--force`, `--force-stacking`
et `--purge-target` sont décrites dans [Sorties et reprise](treatments/OUTPUTS.md).
