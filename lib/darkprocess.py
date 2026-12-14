#!/bin/env python3
"""
DarkLib class for managing dark frame library.
This module provides functionality to group, stack, and maintain master dark frames.
"""

from __future__ import annotations


import argparse
import datetime
import logging
import os
import shutil
from collections.abc import Sequence
from pathlib import Path

import numpy as np
from astropy.io import fits

from lib import dark_thermal
from lib.config import Config
from lib.fits_info import FitsInfo
from lib.logging_utils import add_session_file_logging, remove_session_file_logging
from lib.siril import Siril
from lib.siril_api import SirilCommand, command


def bias_matches(bias: FitsInfo, info: FitsInfo) -> bool:
    """Vrai si un master bias convient à une pose de même capteur et réglages.

    Même caméra et binning, gain arrondi à une unité près, même offset si
    présent des deux côtés ; température et temps de pose ne comptent pas.
    """
    if not bias.validData() or not info.validData():
        return False
    offsets = (info.offset(), bias.offset())
    return (bias.camera() == info.camera()
            and bias.binning() == info.binning()
            and abs(round(bias.gain()) - round(info.gain())) <= 1
            and (None in offsets or offsets[0] == offsets[1]))


def find_master_bias(info: FitsInfo, directories: Sequence[Path]) -> Path | None:
    """Premier master bias compatible, niveau par niveau, dans l'ordre des chemins."""
    for directory in directories:
        for path in DarkLib.level_master_files(Path(directory)):
            try:
                candidate = FitsInfo(str(path))
            except Exception as error:
                logging.debug("Erreur lors de l'analyse du bias %s : %s", path, error)
                continue
            if bias_matches(candidate, info):
                return path
    return None


def thermal_acquisition(info: FitsInfo) -> dict[str, object]:
    """Caractéristiques non thermiques d'un master, pour son manifeste (EXG-020)."""
    return {"camera": info.camera(), "exposure_s": info.exptime(), "gain": info.gain(),
            "offset": info.offset(), "binning": info.binning()}


def thermal_source(info: FitsInfo) -> dict[str, object]:
    """Dark contributeur dans un manifeste : chemin, température d'origine, taille et date."""
    stat = os.stat(info.filepath)
    return {"path": os.path.abspath(info.filepath),
            "temperature_c": str(dark_thermal.to_decimal(info.temperature())),
            "date_obs": info.rawdate_obs(), "size": stat.st_size,
            "mtime_ns": stat.st_mtime_ns}


def master_thermal_range(path: str | os.PathLike[str]) -> tuple[
        dark_thermal.ThermalRange | None, str]:
    """Bornes thermiques lues dans l'en-tête d'un master, ou None et le motif."""
    try:
        header = fits.getheader(path)
    except (OSError, ValueError) as error:
        return None, f"en-tête illisible : {error}"
    return dark_thermal.read_master_range(header)


def median_adu(path: Path) -> float:
    """Médiane d'un FITS en ADU 16 bits.

    Siril enregistre les empilements en flottants normalisés dans [0, 1] :
    ils sont ramenés à l'échelle 0-65535 des poses brutes.

    >>> import tempfile
    >>> with tempfile.TemporaryDirectory() as folder:
    ...     path = Path(folder) / "bias.fit"
    ...     fits.writeto(path, np.full((2, 2), 0.04, dtype=np.float32))
    ...     round(median_adu(path))
    2621
    """
    data = fits.getdata(path)
    median = float(np.median(data))
    if np.issubdtype(data.dtype, np.floating) and float(np.max(data)) <= 1.0:
        median *= 65535.0
    return median


class DarkLib:
    """
    Classe pour gérer une bibliothèque de master darks.
    Fournit des méthodes pour grouper, empiler et maintenir des master darks.
    """

    LEVEL_LOG_NAME = "master_dark.log"
    """Journal cumulé des compilations de masters d'un niveau, dans work_dir."""

    FRAME_LABEL = "dark"
    """Type de pose compilé : préfixe des journaux Siril et libellé des messages."""

    THERMAL = True
    """Les masters portent leurs bornes thermiques réelles et un manifeste (SPEC-001)."""

    def accepts(self, info: FitsInfo) -> bool:
        """Indique si une pose brute valide appartient à cette bibliothèque."""
        return info.is_dark()

    def source_group_key(self, info: FitsInfo) -> str:
        """Clé de groupe d'une pose brute : caméra, température, pose, gain, offset, binning."""
        return info.group_key(self.temperature_precision)

    def same_group(self, reference: FitsInfo, info: FitsInfo) -> bool:
        """Contrôle de cohérence d'un groupe avant empilement."""
        return reference.is_equivalent(info, self.temperature_precision)

    def reference_bias_median(self, info: FitsInfo) -> float | None:
        """Médiane (ADU) du master bias compatible le plus proche, ou None.

        Sans bias, le contrôle de médiane des darks reste absolu.
        """
        path = find_master_bias(info, self.bias_levels)
        if path is None:
            return None
        median = median_adu(path)
        logging.info("Médiane des darks contrôlée au-dessus du master bias %s (%.1f ADU)",
                     path, median)
        return median

    CONFIG_DEFAULTS = {
        "dark_library_path": os.path.abspath(os.path.expanduser("~/darkLib")),
        "bias_library_path": os.path.abspath(os.path.expanduser("~/biasLib")),
        "work_dir": os.path.abspath(os.path.expanduser("~/tmp/sirilWorkDir")),
        "cfa": False,
        "output_norm": "noscale",
        "rejection_method": "winsorizedsigma",
        "rejection_param1": 3.0,
        "rejection_param2": 3.0,
        "max_age_days": 182,
        "stack_method": "average",
        "temperature_precision": dark_thermal.DEFAULT_GROUP_WIDTH_C,
        "min_darks_threshold": 0,
        "validate_darks": True,
        "report": False,
        "max_hot_pixels_percent": 1.0,
        "input_dirs": None,
        "max_median_adu": 200.0,
        "max_background_variation": 0.5,
    }

    @classmethod
    def add_arguments(cls, parser: argparse.ArgumentParser) -> None:
        """Déclare les paramètres du traitement avec leurs défauts locaux."""
        defaults = cls.CONFIG_DEFAULTS
        # Configuration des arguments
        parser.add_argument(
            "-i",
            "--input-dirs",
            dest="input_dirs",
            nargs="+",
            default=defaults["input_dirs"],
            help="Liste des répertoires contenant les fichiers dark à traiter",
        )
        parser.add_argument(
            "-d",
            "--dark-library-path",
            dest="dark_library_path",
            type=str,
            default=defaults["dark_library_path"],
            help=f"Répertoire où sont stockés les master darks. (Défaut: '{defaults['dark_library_path']}')",
        )
        parser.add_argument(
            "-w",
            "--work-dir",
            dest="work_dir",
            type=str,
            default=defaults["work_dir"],
            help=f"Répertoire de travail temporaire. (Défaut: '{defaults['work_dir']}')",
        )
        parser.add_argument(
            "-D",
            "--dummy",
            dest="dummy",
            action="store_true",
            help="Mode test: analyse les fichiers mais n'exécute pas Siril",
        )

        parser.add_argument(
            "-l",
            "--log-level",
            dest="log_level",
            choices=["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"],
            default="WARNING",
            help="Niveau de journalisation. (Défaut: 'WARNING')",
        )

        parser.add_argument(
            "-L",
            "--list-darks",
            dest="list_darks",
            action="store_true",
            help="Liste tous les master darks disponibles dans la bibliothèque avec leurs caractéristiques",
        )
        parser.add_argument(
            "--log-skipped",
            dest="log_skipped",
            action="store_true",
            help="Log les fichiers ignorés (non-DARK ou FITS invalides)",
        )
        parser.add_argument(
            "-a",
            "--max-age",
            dest="max_age",
            type=int,
            default=defaults["max_age_days"],
            help=f"Nombre maximum de jours d'écart entre le dark le plus récent et le plus ancien d'un groupe. (Défaut: {defaults['max_age_days']} jours)",
        )
        parser.add_argument(
            "-c",
            "--cfa",
            dest="cfa",
            action="store_true",
            default=defaults["cfa"],
            help="Indique que les images sont en couleur (CFA). Par défaut, les images sont considérées monochromes.",
        )
        parser.add_argument(
            "-o",
            "--output-norm",
            dest="output_norm",
            choices=["addscale", "noscale", "rejection"],
            default=defaults["output_norm"],
            help=f"Méthode de normalisation pour Siril. (Défaut: '{defaults['output_norm']}')",
        )
        parser.add_argument(
            "-r",
            "--rejection-method",
            dest="rejection_method",
            choices=["winsorizedsigma", "sigma", "minmax", "percentile", "none"],
            default=defaults["rejection_method"],
            help=f"Méthode de rejet pour Siril. (Défaut: '{defaults['rejection_method']}')",
        )
        parser.add_argument(
            "--rejection-param1",
            dest="rejection_param1",
            type=float,
            default=defaults["rejection_param1"],
            help=f"Premier paramètre de rejet pour Siril. (Défaut: {defaults['rejection_param1']})",
        )
        parser.add_argument(
            "--rejection-param2",
            dest="rejection_param2",
            type=float,
            default=defaults["rejection_param2"],
            help=f"Second paramètre de rejet pour Siril. (Défaut: {defaults['rejection_param2']})",
        )
        parser.add_argument(
            "--stack-method",
            dest="stack_method",
            choices=["average", "median"],
            default=defaults["stack_method"],
            help=f"Méthode d'empilement: 'average' (Empilement par moyenne avec rejet) ou 'median' (Empilement médian). (Défaut: '{defaults['stack_method']}')",
        )
        parser.add_argument(
            "-t",
            "--temperature-precision",
            dest="temperature_precision",
            type=float,
            default=defaults["temperature_precision"],
            help=("Largeur des groupes de température des darks, en °C ; le groupe de "
                  "centre c réunit [c - largeur/2 ; c + largeur/2[. "
                  f"(Défaut: {defaults['temperature_precision']}°C)"),
        )
        parser.add_argument(
            "-n",
            "--min-darks-threshold",
            dest="min_darks_threshold",
            type=int,
            default=defaults["min_darks_threshold"],
            help=f"Seuil minimum de darks pour mettre à jour un master dark existant. Un master dark sera remplacé si le nombre de darks disponibles dépasse ce seuil OU s'il dépasse le nombre de darks utilisés dans le master dark précédent. (Défaut: {defaults['min_darks_threshold']})",
        )
        parser.add_argument(
            "-f",
            "--force-recalc",
            dest="force_recalc",
            action="store_true",
            help="Force le recalcul de tous les master darks existants, même s'ils sont plus récents que les fichiers sources. Utile pour tester de nouveaux paramètres de regroupement.",
        )
        parser.add_argument(
            "-v",
            "--validate-darks",
            dest="validate_darks",
            action="store_true",
            default=defaults["validate_darks"],
            help="Valide les fichiers darks par analyse statistique avant empilement (activé par défaut).",
        )
        parser.add_argument(
            "--no-validate-darks",
            dest="validate_darks",
            action="store_false",
            help="Désactive la validation des fichiers darks.",
        )
        parser.add_argument(
            "-R",
            "--report",
            dest="report",
            action="store_true",
            default=defaults["report"],
            help="Génère un rapport détaillé du traitement et de la validation effectués.",
        )
        parser.add_argument(
            "--no-report",
            dest="report",
            action="store_false",
            help="Désactive la génération du rapport détaillé.",
        )
        parser.add_argument(
            "--max-median-adu",
            dest="max_median_adu",
            type=float,
            default=defaults["max_median_adu"],
            help="TEST 1: Médiane maximale acceptable (en ADU) pour un dark valide. Au-delà de ce seuil, le dark est rejeté car il contient probablement de la lumière parasite (capot mal fermé, pollution lumineuse). (Défaut: 200.0 ADU)",
        )
        parser.add_argument(
            "--max-hot-pixels-percent",
            dest="max_hot_pixels_percent",
            type=float,
            default=defaults["max_hot_pixels_percent"],
            help="TEST 2: Pourcentage maximal acceptable de pixels chauds (définis comme mean + 3×std). Au-delà de ce seuil, le dark est rejeté car il contient probablement des étoiles ou de la lumière. (Défaut: 1.0%%)",
        )
        parser.add_argument(
            "--max-background-variation",
            dest="max_background_variation",
            type=float,
            default=defaults["max_background_variation"],
            help="TEST 3: Écart maximal du fond entre les blocs d'une grille 16×16 (p95-p5 des médianes de blocs), en fraction du bruit des pixels (1,4826×MAD). Insensible au gain et à l'offset ; un écart élevé indique une fuite de lumière ou un gradient. (Défaut: 0.5)",
        )

    parameter_persistence = dict.fromkeys(
        ("dummy", "log_level", "list_darks", "log_skipped", "force_recalc"), False
    )
    config_keys = {"max_age": "max_age_days"}
    config_path_parameters = {
        "dark_library_path",
        "bias_library_path",
        "work_dir",
        "input_dirs",
    }
    legacy_parameters = {
        "max_median_adu",
        "max_hot_pixels_percent",
        "max_background_variation",
    }

    def __init__(
        self,
        config: Config | None = None,
        force_recalc: bool | None = None,
        library_path: str | os.PathLike[str] | None = None,
        work_dir: str | os.PathLike[str] | None = None,
        temperature_precision: float | None = None,
        bias_levels: Sequence[Path] = (),
    ) -> None:
        """
        Initialise la bibliothèque de master darks avec les paramètres de configuration.

        Parameters
        ----------
        config : Config, optional
            Configuration du processus ; l'instance unique par défaut.
        force_recalc : bool, optional
            Recalculer tous les masters sans tenir compte de leur âge.
        library_path : path-like, optional
            Répertoire des masters à la place de ``dark_library_path`` :
            dossier ``master_dark`` d'un niveau de l'arborescence de sortie.
        work_dir : path-like, optional
            Répertoire de travail Siril à la place de ``work_dir``.
        temperature_precision : float, optional
            Largeur des groupes de température en °C à la place de
            ``temperature_precision``, pour aligner les masters de niveau sur
            la calibration des lights. Finie et strictement positive.
        bias_levels : sequence of Path, optional
            Dossiers de master bias, du niveau des darks vers la racine. Le
            premier bias compatible retire l'offset de la médiane contrôlée
            (``FitsInfo.is_valid_dark``).

        Notes
        -----
        Les répertoires de masters et de travail sont créés s'ils manquent.
        """

        logging.info("Initializing DarkLib instance.")
        if config is None:
            from lib.config import Config

            config = Config()
        if force_recalc is None:
            force_recalc = config.get("force_recalc", False)

        # Configuration
        defaults = self.CONFIG_DEFAULTS
        self.dark_library_path = str(library_path) if library_path is not None else config.get(
            "dark_library_path", defaults["dark_library_path"]
        )
        self.work_dir = (str(work_dir) if work_dir is not None
                         else config.get("work_dir", defaults["work_dir"]))
        self.siril_cfa = config.get("cfa", defaults["cfa"])
        self.siril_output_norm = config.get("output_norm", defaults["output_norm"])
        self.siril_rejection_method = config.get(
            "rejection_method", defaults["rejection_method"]
        )
        self.siril_rejection_param1 = config.get(
            "rejection_param1", defaults["rejection_param1"]
        )
        self.siril_rejection_param2 = config.get(
            "rejection_param2", defaults["rejection_param2"]
        )
        self.siril_stack_method = config.get("stack_method", defaults["stack_method"])
        self.max_age_days = config.get("max_age_days", defaults["max_age_days"])

        # Initialisation de l'instance Siril avec la configuration par défaut
        self.siril = Siril.create_with_defaults()
        self.temperature_precision = float(dark_thermal.validate_group_width(
            temperature_precision if temperature_precision is not None
            else config.get("temperature_precision", defaults["temperature_precision"])
        ))
        self.validate_darks = config.get("validate_darks", defaults["validate_darks"])
        self.min_darks_threshold = config.get(
            "min_darks_threshold", defaults["min_darks_threshold"]
        )

        # Paramètres de validation des darks
        self.max_median_adu = config.get(
            "max_median_adu", defaults["max_median_adu"]
        )
        self.max_hot_pixels_percent = config.get(
            "max_hot_pixels_percent", defaults["max_hot_pixels_percent"]
        )
        self.max_background_variation = config.get(
            "max_background_variation", defaults["max_background_variation"]
        )

        self.force_recalc = force_recalc
        self.bias_levels = tuple(Path(level) for level in bias_levels)

        # Structure pour collecter les données de validation et de traitement
        self.validation_data = {
            "updated_masters": [],  # Liste des master darks mis à jour
            "rejected_files": {},  # Dict[group_key, list[rejected_files_info]]
            "validation_stats": {},  # Dict[group_key, validation_summary]
        }

        # Créer les répertoires nécessaires
        os.makedirs(self.dark_library_path, exist_ok=True)
        os.makedirs(self.work_dir, exist_ok=True)

    def group_dark_files(
        self, input_dirs: list[str], log_groups: bool = True, log_skipped: bool = False
    ) -> dict[str, list[FitsInfo]]:
        """
        Groupe les fichiers dark par caméra, température, temps d'exposition,
        gain, offset et binning.
        Ne conserve que les fichiers FITS les plus récents dans l'intervalle de temps spécifié.
        """
        dark_groups = {}
        skipped_files = []
        filtered_by_date = []  # Liste des fichiers filtrés par la date

        for input_dir in input_dirs:
            if not os.path.isdir(input_dir):
                logging.warning(f"Input directory not found: {input_dir}. Ignored.")
                continue

            logging.info(f"Scanning directory: {input_dir}")
            for root, _, files in os.walk(input_dir):
                for filename in files:
                    if filename.lower().endswith((".fit", ".fits")):
                        filepath = os.path.join(root, filename)
                        info = FitsInfo(filepath)
                        group_key = None
                        if info.validData():
                            group_key = self.source_group_key(info)
                        if group_key and self.accepts(info):
                            dark_groups.setdefault(group_key, []).append(info)
                        else:
                            skipped_files.append(filepath)

        # Tri des groupes par date décroissante et filtrage par intervalle de temps
        for key in list(dark_groups.keys()):
            infos = dark_groups[key]
            infos.sort(key=lambda x: x.date_obs(), reverse=True)
            if infos:
                latest_date = infos[0].date_obs()
                max_age = datetime.timedelta(days=self.max_age_days)
                filtered = [
                    info for info in infos if (latest_date - info.date_obs()) <= max_age
                ]
                removed = [
                    info for info in infos if (latest_date - info.date_obs()) > max_age
                ]
                dark_groups[key] = filtered
                if removed:
                    filtered_by_date.extend(removed)
                    logging.info(
                        f"Fichiers filtrés par la date (>{self.max_age_days} jours du plus récent) pour le groupe {key}:"
                    )
                    for info in removed:
                        logging.info(
                            f"  FILTERED: {info.filepath} | DATE-OBS={info.date_obs()}"
                        )

        # Affichage des groupes et fichiers
        if log_groups:
            for group_key, infos in dark_groups.items():
                logging.info(f"GROUP: {group_key}")
                for info in infos:
                    logging.info(
                        f"  FILE: {info.filepath} | DATE-OBS={info.date_obs()} | BINNING={info.binning()}"
                    )
        if log_skipped and skipped_files:
            logging.info("Fichiers ignorés (non conformes ou non DARK) :")
            for f in skipped_files:
                logging.info(f"  SKIPPED: {f}")

        return dark_groups

    def stack_and_save_master_dark(
        self,
        group_key: str,
        fitsinfo_list: list[FitsInfo],
        process_dir: str,
        link_dir: str,
        validate_darks: bool = True,
    ) -> None:
        """Empile un groupe avec Siril après contrôle du besoin de mise à jour.

        Parameters
        ----------
        group_key : str
            Identifiant du groupe et nom du master à produire.
        fitsinfo_list : list[FitsInfo]
            Darks sources partageant les mêmes caractéristiques de capture.
        process_dir : str
            Répertoire des scripts et résultats temporaires.
        link_dir : str
            Répertoire des liens vers les darks retenus.
        validate_darks : bool, optional
            Contrôler les statistiques des sources avant un empilement nécessaire,
            par défaut True. Les fichiers rejetés restent sur disque. Si moins
            de deux sources sont valides, aucun master n'est produit.

        Raises
        ------
        RuntimeError
            Si le script Siril échoue ; ``process_dir`` est conservé.
        """
        # Récupérer l'objet FitsInfo avec la date la plus récente
        latest_infoFile: FitsInfo | None = None
        for info in fitsinfo_list:
            if info.validData():
                if latest_infoFile is None:
                    latest_infoFile = info
                else:
                    if self.same_group(latest_infoFile, info):
                        if info.date_obs() > latest_infoFile.date_obs():
                            latest_infoFile = info
                    else:
                        logging.error(
                            f"Inconsistent in group {group_key}. File {info.filepath} has GAIN={info.gain()}, OFFSET={info.offset()}, CAMERA={info.camera()}. Skipping group."
                        )
                        return
            else:
                logging.warning(
                    f"Invalid FITS data in {info.filepath}, skipping for date comparison."
                )
        if latest_infoFile is None:
            logging.warning("No valid DATE-OBS found in group, skipping stacking.")
            return

        # Utilise directement group_key pour le nom du fichier
        os.makedirs(self.dark_library_path, exist_ok=True)
        master_dark_filename = f"{group_key}.fit"
        master_dark_path = os.path.join(self.dark_library_path, master_dark_filename)

        # Déplacer la génération de stack_line avant la vérification du master existant
        cfa_param = "-cfa" if self.siril_cfa else ""
        siril_output_name = "master_dark_temp.fit"

        # Mapping Python -> Siril
        SIRIL_REJECTION_METHOD_MAP = {
            "winsorizedsigma": "w",  # Siril attend "w" ou "winsorized"
            "sigma": "s",
            "minmax": "minmax",
            "percentile": "p",
            "none": "n",
        }
        siril_rejection_method = SIRIL_REJECTION_METHOD_MAP.get(
            self.siril_rejection_method, self.siril_rejection_method
        )

        output_argument = SirilCommand.quote(f"-out={siril_output_name}")
        if self.siril_stack_method == "average":
            if self.siril_rejection_method != "none":
                # Empilement par moyenne avec rejet
                stack_line = (
                    f"stack dark rej {siril_rejection_method} {self.siril_rejection_param1} {self.siril_rejection_param2} "
                    f"-norm={self.siril_output_norm} {cfa_param} {output_argument}"
                )
            else:
                # Empilement par moyenne sans rejet
                stack_line = f"stack dark rej n -norm={self.siril_output_norm} {cfa_param} {output_argument}"
        else:
            # Empilement médian (ne prend pas de paramètres de rejet)
            stack_line = f"stack dark median -norm={self.siril_output_norm} {cfa_param} {output_argument}"

        # Mémoriser la ligne de commande pour la stocker dans l'en-tête
        stack_command = stack_line

        # --- Check for existing master dark for overwrite logic ---
        existing_master = None
        if os.path.exists(master_dark_path):
            info = FitsInfo(master_dark_path)
            if info.validData():
                existing_master = info
            else:
                logging.warning(
                    f"Cannot read metadata from existing master dark {master_dark_path}. Will be treated as non-existent for comparison."
                )

        if existing_master and not self.force_recalc:
            # Vérification de la commande de stacking si elle est disponible
            different_stack_cmd = (
                existing_master.stack_command() is None
                or stack_command != existing_master.stack_command()
            )
            thermal, thermal_reason = (
                dark_thermal.read_master_range(getattr(existing_master, "header", None))
                if self.THERMAL else (None, ""))

            # Sans bornes thermiques fiables, le master n'est jamais retenu
            # pour une calibration (SPEC-001, EXG-021) : il est reconstruit.
            if self.THERMAL and thermal is None:
                logging.info("Master dark %s : %s. Reconstruction.", group_key, thermal_reason)
            # Si la commande de stacking est différente, toujours remplacer
            elif different_stack_cmd:
                logging.info(
                    f"Existing master dark for {group_key} has different stacking command. Replacing."
                )
                # Pas de 'return' ici pour permettre le remplacement
            else:
                # Évaluation des critères de mise à jour
                current_dark_count = len(fitsinfo_list)
                existing_dark_count = (
                    existing_master.ndarks()
                    if existing_master.ndarks() is not None
                    else 0
                )

                # Critère 1: Nombre de darks supérieur ou égal au seuil configuré
                meets_threshold = current_dark_count >= self.min_darks_threshold

                # Critère 2: Nombre de darks supérieur à celui du master dark existant
                more_darks_than_existing = current_dark_count > existing_dark_count

                # Critère 3: Date plus récente (critère obligatoire)
                newer_date = latest_infoFile.date_obs() > existing_master.date_obs()

                # Décision de mise à jour: date plus récente ET au moins un critère de nombre satisfait
                should_update = (
                    meets_threshold or more_darks_than_existing
                ) and newer_date

                if not should_update:
                    if not newer_date:
                        logging.info(
                            f"Master dark for {group_key} kept unchanged: "
                            f"current darks={current_dark_count}, existing darks={existing_dark_count}, "
                            f"threshold={self.min_darks_threshold}, "
                            f"existing date={existing_master.date_obs().date()}, "
                            f"latest date={latest_infoFile.date_obs().date()}. "
                            f"Date not newer."
                        )
                    else:
                        logging.info(
                            f"Master dark for {group_key} kept unchanged: "
                            f"current darks={current_dark_count}, existing darks={existing_dark_count}, "
                            f"threshold={self.min_darks_threshold}, "
                            f"existing date={existing_master.date_obs().date()}, "
                            f"latest date={latest_infoFile.date_obs().date()}. "
                            f"Date is newer but no dark count criteria met."
                        )
                    return
                else:
                    reasons = []
                    if meets_threshold:
                        reasons.append(
                            f"meets threshold ({current_dark_count} >= {self.min_darks_threshold})"
                        )
                    if more_darks_than_existing:
                        reasons.append(
                            f"more darks than existing ({current_dark_count} > {existing_dark_count})"
                        )

                    logging.info(
                        f"Updating master dark for {group_key}: newer date ({latest_infoFile.date_obs().date()} > {existing_master.date_obs().date()}) and {', '.join(reasons)}."
                    )
        elif existing_master and self.force_recalc:
            logging.info(
                f"Force recalculation enabled: recreating master dark for {group_key}."
            )
        else:
            logging.info(
                f"No master dark found for {group_key} or unreadable date. Creating new one."
            )

        # Validation des darks seulement si le master dark doit être mis à jour
        rejected_files = []
        if validate_darks:
            logging.info(
                f"Validating dark files for group {group_key} before stacking..."
            )
            valid_files = []
            bias_median = self.reference_bias_median(latest_infoFile)
            for info in fitsinfo_list:
                is_valid, reason = info.is_valid_dark(
                    max_median_adu=self.max_median_adu,
                    max_hot_pixels_percent=self.max_hot_pixels_percent,
                    max_background_variation=self.max_background_variation,
                    bias_median_adu=bias_median,
                )
                if not is_valid:
                    logging.warning(
                        f"Invalid dark rejected: {info.filepath} - {reason}"
                    )
                    rejected_files.append(
                        {
                            "filepath": info.filepath,
                            "reason": reason,
                            "statistics": info.get_validation_report()["statistics"]
                            if hasattr(info, "get_validation_report")
                            else None,
                        }
                    )
                else:
                    valid_files.append(info)

            if len(valid_files) < len(fitsinfo_list):
                logging.info(
                    f"Group {group_key}: {len(fitsinfo_list) - len(valid_files)} invalid dark(s) rejected, {len(valid_files)} valid dark(s) remaining."
                )

            if len(valid_files) < 2:
                logging.warning(
                    f"Group {group_key} contains only {len(valid_files)} valid file(s) after validation. Stacking ignored (Siril requires at least 2)."
                )
                logging.warning(f"Files in group {group_key}:")
                for info in fitsinfo_list:
                    # Vérifier si ce fichier a été rejeté
                    is_rejected = any(
                        rf["filepath"] == info.filepath for rf in rejected_files
                    )
                    status = "❌ REJECTED" if is_rejected else "✅ VALID"
                    logging.warning(f"  {status}: {info.filepath}")
                    if is_rejected:
                        # Afficher la raison du rejet
                        reason = next(
                            (
                                rf["reason"]
                                for rf in rejected_files
                                if rf["filepath"] == info.filepath
                            ),
                            "Unknown",
                        )
                        logging.warning(f"           Reason: {reason}")

                # Enregistrer les données même si le stacking est annulé
                if rejected_files:
                    self.validation_data["rejected_files"][group_key] = rejected_files
                return

            # Remplacer la liste originale par les fichiers validés
            fitsinfo_list = valid_files

        # Créer les liens symboliques après la validation (ou directement si pas de validation)
        linked_infos = []
        contributors = []  # darks sources effectivement passés à Siril
        for i, info in enumerate(fitsinfo_list):
            newInfo = info.create_symlink(link_dir, index=i)
            if newInfo:
                linked_infos.append(newInfo)
                contributors.append(info)

        if not linked_infos:
            logging.warning(f"No dark files to stack for group {group_key}. Ignored.")
            return

        # Les fichiers dark_files sont maintenant des liens dans link_dir, nommés dark_XXXX.fit
        siril_file_list = [
            os.path.basename(info.filepath)
            for info in linked_infos
            if os.path.exists(info.filepath)
        ]

        if not siril_file_list:
            logging.warning(f"No dark files to stack for group {group_key}. Ignored.")
            return

        operations = [command('cd', link_dir), command('convert', 'dark', f'-out={process_dir}'),
                      command('cd', process_dir), SirilCommand.from_text(stack_line)]
        if not self.siril.run_commands(operations, process_dir,
                                       name=self.siril_run_name(group_key)):
            raise RuntimeError(
                f"Erreur critique : l'exécution du script Siril a échoué pour le groupe {group_key}. Le répertoire de travail est conservé pour inspection : {process_dir}"
            )

        temp_master_dark_path = os.path.join(process_dir, siril_output_name)
        if os.path.exists(temp_master_dark_path):
            # En-tête complet avant installation : un master sans bornes
            # thermiques ne remplace pas le précédent.
            masterDark = FitsInfo(temp_master_dark_path)
            try:
                # Met à jour le header du master dark avec le nombre de fichiers réellement utilisés
                masterDark.set_ndarks(len(linked_infos))
                masterDark.set_stack_command(stack_command)
                masterDark.update_header(latest_infoFile, self.temperature_precision)
                thermal_metadata = (self._write_thermal_header(
                    Path(temp_master_dark_path), latest_infoFile, contributors)
                    if self.THERMAL else None)
            except Exception as e:
                logging.error(
                    f"Failed to update FITS header for {master_dark_path}: {e}. "
                    "Master not installed."
                )
                return
            dark_thermal.manifest_path(master_dark_path).unlink(missing_ok=True)
            shutil.move(temp_master_dark_path, master_dark_path)
            logging.info(
                f"Master dark successfully created/updated: {master_dark_path}"
            )
            logging.info(
                f"Header of {master_dark_path} updated with group metadata, stack command, "
                f"and number of frames ({len(linked_infos)})."
            )
            if thermal_metadata is not None:
                self._write_thermal_manifest(Path(master_dark_path), latest_infoFile,
                                             contributors, *thermal_metadata)

            # Enregistrer les données de traitement pour le rapport
            master_info = {
                "group_key": group_key,
                "master_path": master_dark_path,
                "total_files": len(fitsinfo_list) + len(rejected_files),
                "used_files": len(fitsinfo_list),
                "rejected_files": len(rejected_files),
            }
            self.validation_data["updated_masters"].append(master_info)

            if rejected_files:
                self.validation_data["rejected_files"][group_key] = rejected_files
        else:
            logging.error(
                f"Siril script executed, but master dark '{siril_output_name}' not found in {process_dir}."
            )

    def _write_thermal_header(
        self, master: Path, reference: FitsInfo, contributors: Sequence[FitsInfo],
    ) -> tuple[object, dark_thermal.ThermalRange]:
        """Écrit les bornes thermiques réelles des darks contributeurs (EXG-012, EXG-020).

        Returns
        -------
        tuple
            Température nominale du groupe et plage des contributeurs.

        Raises
        ------
        ValueError
            Température de contributeur absente ou non finie : le master ne
            peut pas être qualifié.
        """
        thermal = dark_thermal.ThermalRange.from_temperatures(
            info.temperature() for info in contributors)
        nominal = dark_thermal.nominal_temperature(reference.temperature(),
                                                   self.temperature_precision)
        with fits.open(master, mode="update") as hdus:
            hdus[0].header.update(dark_thermal.header_values(nominal, thermal))
        return nominal, thermal

    @staticmethod
    def _write_thermal_manifest(
        master: Path, reference: FitsInfo, contributors: Sequence[FitsInfo],
        nominal: object, thermal: dark_thermal.ThermalRange,
    ) -> None:
        """Manifeste des contributeurs ; un échec n'invalide pas l'en-tête déjà écrit."""
        logging.info("Master dark %s : %d dark(s) contributeur(s), plage %s °C, nominal %s °C",
                     master.name, thermal.count, thermal,
                     dark_thermal.format_temperature(nominal))
        try:
            dark_thermal.write_manifest(
                master, nominal, thermal, [thermal_source(info) for info in contributors],
                thermal_acquisition(reference))
        except OSError as error:
            logging.error("Manifeste thermique non écrit pour %s : %s", master, error)

    def _single_master_is_current(self, source: Path, target: Path) -> bool:
        """Copie qualifiée d'un dark seul, à jour de sa source (taille et date)."""
        if not target.is_file():
            return False
        if not self.THERMAL:
            before, after = source.stat(), target.stat()
            return (before.st_size, before.st_mtime_ns) == (after.st_size, after.st_mtime_ns)
        if master_thermal_range(target)[0] is None:
            return False
        manifest = dark_thermal.read_manifest(target) or {}
        sources = manifest.get("source_darks")
        if not isinstance(sources, list) or len(sources) != 1:
            return False
        stat = source.stat()
        return sources[0] == {**sources[0], "path": os.path.abspath(source),
                              "size": stat.st_size, "mtime_ns": stat.st_mtime_ns}

    def _install_single_master(self, info: FitsInfo, target: Path) -> None:
        """Copie un dark seul comme master, avec ses métadonnées thermiques.

        La source n'est jamais modifiée ; la copie est préparée sous un nom
        temporaire et installée en une fois.
        """
        source = Path(info.filepath)
        if not self.THERMAL:
            shutil.copy2(source, target)
            return
        temporary = target.with_name(target.name + ".tmp")
        try:
            shutil.copy2(source, temporary)
            with fits.open(temporary, mode="update") as hdus:
                hdus[0].header["HISTORY"] = "Master dark: single dark frame copied as master"
            nominal, thermal = self._write_thermal_header(temporary, info, [info])
            dark_thermal.manifest_path(target).unlink(missing_ok=True)
            os.replace(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)
        self._write_thermal_manifest(target, info, [info], nominal, thermal)

    def normalize_master_dark_names(self, dry_run: bool = False) -> list[tuple[str, str]]:
        """Renomme les masters de la bibliothèque d'après la clé de leur en-tête.

        Le nom attendu est ``<clé>.fit``, la clé incluant l'offset quand
        l'en-tête le fournit. Seul le nom change : le contenu et l'en-tête ne
        sont pas modifiés. Un nom cible déjà pris n'est jamais écrasé. Un
        master sans métadonnées thermiques valides garde son nom : il n'est
        plus retenu pour une calibration et doit être reconstruit. Le
        manifeste thermique suit son master.

        Parameters
        ----------
        dry_run : bool, optional
            Journaliser les renommages prévus sans les appliquer.

        Returns
        -------
        list[tuple[str, str]]
            Couples (ancien chemin, nouveau chemin) renommés ou prévus.
        """
        renamed = []
        vacated: set[str] = set()
        claimed: set[str] = set()
        for info in sorted(self.read_existing_master_darks(), key=lambda item: item.filepath):
            if self.THERMAL:
                thermal, reason = dark_thermal.read_master_range(getattr(info, "header", None))
                if thermal is None:
                    logging.warning("Master dark non qualifié, non renommé : %s (%s)",
                                    info.filepath, reason)
                    continue
            key = info.group_key(self.temperature_precision)
            source = os.path.abspath(info.filepath)
            target = os.path.abspath(
                os.path.join(self.dark_library_path, f"{key}.fit")
            )
            if source == target:
                continue
            # En simulation, un nom libéré par un renommage prévu compte comme libre.
            if target in claimed or (os.path.lexists(target) and target not in vacated):
                logging.warning(
                    "Master dark non renommé : %s existe déjà (source %s)", target, source
                )
                continue
            if dry_run:
                logging.info("Renommage prévu du master dark : %s -> %s", source, target)
            else:
                os.rename(source, target)
                manifest = dark_thermal.manifest_path(source)
                if manifest.exists():
                    os.replace(manifest, dark_thermal.manifest_path(target))
                logging.info("Master dark renommé : %s -> %s", source, target)
            vacated.add(source)
            vacated.discard(target)
            claimed.add(target)
            renamed.append((source, target))
        return renamed

    def read_existing_master_darks(self) -> list[FitsInfo]:
        """
        Parcourt le répertoire de la dark library et lit les entêtes FITS de chaque master dark.
        Retourne une liste d'objets FitsInfo représentant les master darks existants.
        """
        existing_darks = []
        if not os.path.isdir(self.dark_library_path):
            return existing_darks

        for fname in os.listdir(self.dark_library_path):
            if fname.lower().endswith((".fit", ".fits")):
                fpath = os.path.join(self.dark_library_path, fname)
                try:
                    info = FitsInfo(fpath)
                    if info.validData() and info.is_dark():
                        existing_darks.append(info)
                except Exception as e:
                    logging.warning(f"Impossible de lire l'entête FITS de {fpath}: {e}")
        return existing_darks

    def list_master_darks(self) -> None:
        """
        Liste tous les master darks de la bibliothèque avec leurs caractéristiques
        lues directement depuis les en-têtes FITS.
        """
        print(f"Lecture des master darks dans : {self.dark_library_path}")
        existing_darks = self.read_existing_master_darks()

        if not existing_darks:
            logging.info("Aucun master dark trouvé dans la bibliothèque.")
            return

        # Calculate base length (sum of fixed width columns and spaces)
        base_length = 25 + 1 + 10 + 1 + 10 + 1 + 8 + 1 + 8 + 1 + 10 + 1 + 20 + 1 + 8 + 1

        # Calculate the maximum length needed for the variable part (command and filename)
        max_variable_length = len("Commande/Fichier")  # Start with header length
        for dark in existing_darks:
            filename = os.path.basename(dark.filepath)
            stack_cmd = (
                dark.stack_command()
                if hasattr(dark, "stack_command_value") and dark.stack_command()
                else "N/A"
            )

            # Update max_variable_length if either stack_cmd or filename is longer
            max_variable_length = max(
                max_variable_length, len(stack_cmd), len(filename) + 2
            )  # +2 for "→ "

        # Calculate total max line length
        max_line_length = base_length + max_variable_length

        # Create the separator based on the maximum line length
        separator = "-" * max_line_length

        # Affiche un en-tête pour le tableau avec colonne combinée
        header = "{:<25} {:<10} {:<10} {:<8} {:<8} {:<10} {:<20} {:<8} {:<}".format(
            "Caméra",
            "Temp (°C)",
            "Exp (s)",
            "Gain",
            "Offset",
            "Binning",
            "Date d'observation",
            "N darks",
            "Commande/Fichier",
        )

        print(f"\nListe des {len(existing_darks)} master darks disponibles :")
        print(separator)
        print(header)
        print(separator)

        for dark in sorted(
            existing_darks, key=lambda x: (x.exptime(), -x.temperature())
        ):
            # Format des valeurs pour l'affichage
            filename = os.path.basename(dark.filepath)
            date_str = (
                dark.date_obs().strftime("%Y-%m-%d %H:%M:%S")
                if dark.date_obs()
                else "N/A"
            )
            n_darks = (
                dark.ndarks()
                if hasattr(dark, "ndarks_value") and dark.ndarks() is not None
                else "N/A"
            )

            # Récupérer la commande de stacking (ou N/A)
            stack_cmd = (
                dark.stack_command()
                if hasattr(dark, "stack_command_value") and dark.stack_command()
                else "N/A"
            )

            # Ligne principale avec les infos et la commande de stacking
            main_row = (
                "{:<25} {:<10.1f} {:<10.1f} {:<8.1f} {:<8} {:<10} {:<20} {:<8} {:<}".format(
                    dark.camera()[:24],
                    dark.temperature()
                    if dark.temperature() is not None
                    else float("nan"),
                    dark.exptime() if dark.exptime() is not None else float("nan"),
                    dark.gain() if dark.gain() is not None else float("nan"),
                    dark.offset() if dark.offset() is not None else "N/A",
                    dark.binning(),
                    date_str,
                    n_darks,
                    stack_cmd,
                )
            )
            print(main_row)

            # Ligne secondaire : nom du fichier et darks contributeurs (SPEC-001)
            thermal, reason = dark_thermal.read_master_range(getattr(dark, "header", None))
            thermal_text = (f"darks {thermal} °C" if thermal is not None
                            else f"non qualifié : {reason}")
            file_row = "{:<25} {:<10} {:<10} {:<8} {:<8} {:<10} {:<20} {:<8} → {}  ({})".format(
                "", "", "", "", "", "", "", "", filename, thermal_text
            )
            print(file_row)

        print(separator)
        print()  # Ligne vide à la fin pour améliorer la lisibilité

    def process_all_groups(
        self, dark_groups: dict[str, list[FitsInfo]], validate_darks: bool = True
    ) -> None:
        """Traite les groupes pour créer ou actualiser les masters nécessaires.

        Parameters
        ----------
        dark_groups : dict[str, list[FitsInfo]]
            Darks sources regroupés par caractéristiques de capture.
        validate_darks : bool, optional
            Transmettre le contrôle statistique à chaque empilement, par défaut
            True. Les groupes déjà à jour ne sont pas analysés à nouveau.
        """
        total_groups = len(dark_groups)
        processed_groups = 0

        try:
            for group_key, files in dark_groups.items():
                processed_groups += 1
                logging.info(
                    f"Processing group {processed_groups}/{total_groups}: {group_key}"
                )

                if len(files) < 2:
                    logging.warning(
                        f"Group {group_key} contains only {len(files)} file(s). Stacking ignored (Siril requires at least 2)."
                    )
                    logging.warning(f"File(s) in group {group_key}:")
                    for info in files:
                        logging.warning(f"  - {info.filepath}")
                        if info.date_obs():
                            logging.warning(
                                f"    Date: {info.date_obs().strftime('%Y-%m-%d %H:%M:%S')}"
                            )
                    continue

                # Utiliser un sous-répertoire 'process' dans WORK_DIR pour le traitement Siril
                process_dir = os.path.join(self.work_dir, "processs")
                link_dir = os.path.join(process_dir, "link")
                if os.path.exists(process_dir):
                    shutil.rmtree(process_dir)
                os.makedirs(link_dir, exist_ok=True)

                # Passer les fichiers originaux au stacking (les liens seront créés après validation)
                try:
                    self.stack_and_save_master_dark(
                        group_key, files, process_dir, link_dir, validate_darks
                    )
                finally:
                    # Journal et plan Siril copiés dans work_dir, même en cas
                    # d'échec ; process_dir n'est alors pas supprimé.
                    self.keep_siril_logs(Path(process_dir), Path(self.work_dir))

                # Nettoyer le répertoire process après traitement
                shutil.rmtree(process_dir, ignore_errors=True)

        except KeyboardInterrupt:
            logging.warning(
                f"Traitement interrompu après {processed_groups}/{total_groups} groupes."
            )
            # Nettoyer le répertoire process en cours si il existe
            process_dir = os.path.join(self.work_dir, "processs")
            if os.path.exists(process_dir):
                shutil.rmtree(process_dir, ignore_errors=True)
            raise  # Re-lancer l'exception pour la gestion au niveau supérieur

    @classmethod
    def siril_run_name(cls, group_key: str) -> str:
        """Nom des journaux Siril d'un groupe, sans point pris pour une extension.

        >>> DarkLib.siril_run_name("Cam_T-10.0_E60_G0_B1x1")
        'dark_Cam_T-10_0_E60_G0_B1x1'
        >>> BiasLib.siril_run_name("Cam_E0.001_G100_O70_B1x1")
        'bias_Cam_E0_001_G100_O70_B1x1'
        """
        return f"{cls.FRAME_LABEL}_" + group_key.replace(".", "_")

    @staticmethod
    def keep_siril_logs(process_dir: Path, destination: Path) -> list[Path]:
        """Copie journaux et plans d'appels Siril de ``process_dir`` dans ``destination``.

        Returns
        -------
        list[Path]
            Copies écrites ; une copie précédente du même groupe est remplacée.
        """
        if not process_dir.is_dir():
            return []
        destination.mkdir(parents=True, exist_ok=True)
        copies = []
        for pattern in ("*.log", "*.commands.json"):
            for source in sorted(process_dir.glob(pattern)):
                copies.append(Path(shutil.copy2(source, destination / source.name)))
        return copies

    def build_level_masters(self, raw_dir: Path, dry_run: bool = False) -> list[Path]:
        """Compile les darks bruts d'un niveau en masters dans ``dark_library_path``.

        Les darks sont groupés comme en bibliothèque (``group_dark_files``).
        Le journal de la compilation est ajouté à ``<work_dir>/master_dark.log``
        et chaque empilement y laisse son journal et son plan d'appels Siril
        (``dark_<groupe>.log``, ``dark_<groupe>.commands.json``).
        Un groupe de plusieurs fichiers est empilé par
        ``stack_and_save_master_dark`` avec les mêmes paramètres, contrôles et
        critères de réutilisation ; un groupe d'un seul fichier est considéré
        comme un master et copié tel quel (``copy2``, recopié seulement si sa
        taille ou sa date change). Les masters de groupes disparus des darks
        bruts sont supprimés : ce répertoire ne contient que des sorties.
        Pour les darks, la copie reçoit les métadonnées thermiques de son
        unique contributeur et un manifeste ; elle est refaite si sa source
        change ou si ses métadonnées manquent.

        Parameters
        ----------
        raw_dir : Path
            Dossier dark/ ou Dark/ du niveau, parcouru récursivement ; jamais
            modifié.
        dry_run : bool, optional
            N'annoncer que les groupes, sans rien écrire ni supprimer.

        Returns
        -------
        list[Path]
            Masters présents après compilation, triés ; en simulation, ceux
            déjà présents.

        Raises
        ------
        RuntimeError
            Si un empilement Siril échoue.
        """
        master_dir = Path(self.dark_library_path)
        if dry_run:
            groups = self.group_dark_files([str(raw_dir)], log_groups=False)
            for key, infos in groups.items():
                logging.info("[DRY-RUN] Master %s de niveau %s (%d pose(s))",
                             self.FRAME_LABEL, key, len(infos))
            return self.level_master_files(master_dir)
        level = logging.getLevelName(logging.getLogger().getEffectiveLevel())
        handler = add_session_file_logging(
            Path(self.work_dir) / self.LEVEL_LOG_NAME, str(level), mode="a")
        try:
            logging.info("=== Master %s : %s -> %s ===", self.FRAME_LABEL, raw_dir, master_dir)
            return self._build_level_masters(raw_dir, master_dir)
        finally:
            remove_session_file_logging(handler)

    def _build_level_masters(self, raw_dir: Path, master_dir: Path) -> list[Path]:
        """Corps de ``build_level_masters`` hors simulation, journal ouvert."""
        groups = self.group_dark_files([str(raw_dir)], log_groups=True)
        logging.info("Poses %s brutes %s : %d groupe(s)", self.FRAME_LABEL, raw_dir, len(groups))
        master_dir.mkdir(parents=True, exist_ok=True)
        to_stack = {}
        for key, infos in groups.items():
            if len(infos) > 1:
                to_stack[key] = infos
                continue
            source = Path(infos[0].filepath)
            target = master_dir / f"{key}.fit"
            if self._single_master_is_current(source, target):
                continue
            self._install_single_master(infos[0], target)
            logging.info("Pose %s unique retenue comme master %s : %s",
                         self.FRAME_LABEL, key, source)
        if to_stack:
            self.process_all_groups(to_stack, validate_darks=self.validate_darks)
        for master in self.level_master_files(master_dir):
            if master.stem not in groups:
                master.unlink()
                logging.info("Master %s de niveau obsolète supprimé : %s",
                             self.FRAME_LABEL, master)
        for manifest in master_dir.glob("*" + dark_thermal.MANIFEST_SUFFIX):
            stem = manifest.name.removesuffix(dark_thermal.MANIFEST_SUFFIX)
            if not any((master_dir / f"{stem}{suffix}").exists() for suffix in (".fit", ".fits")):
                manifest.unlink()
        return self.level_master_files(master_dir)

    @staticmethod
    def level_master_files(master_dir: Path) -> list[Path]:
        """Liste les FITS d'un dossier de masters, sans sous-dossiers, triés."""
        if not master_dir.is_dir():
            return []
        return sorted(path for path in master_dir.iterdir()
                      if path.is_file() and path.suffix.lower() in (".fit", ".fits"))

    def generate_processing_report(self) -> None:
        """
        Génère un rapport détaillé basé sur les données collectées pendant le traitement.
        """
        print("\n=== RAPPORT DE TRAITEMENT ET VALIDATION ===")

        updated_masters = self.validation_data["updated_masters"]
        rejected_files = self.validation_data["rejected_files"]

        if not updated_masters and not rejected_files:
            print("Aucun master dark mis à jour et aucun fichier rejeté.")
            print("=== FIN DU RAPPORT ===\n")
            return

        # Section master darks mis à jour
        if updated_masters:
            print(f"\n--- MASTER DARKS MIS À JOUR ({len(updated_masters)}) ---")
            for master in updated_masters:
                print(f"✅ {master['group_key']}")
                print(f"   Fichier: {os.path.basename(master['master_path'])}")
                print(
                    f"   Fichiers utilisés: {master['used_files']}/{master['total_files']}"
                )
                if master["rejected_files"] > 0:
                    print(f"   Fichiers rejetés: {master['rejected_files']}")
                print()

        # Section fichiers rejetés
        if rejected_files:
            total_rejected = sum(len(files) for files in rejected_files.values())
            print(f"\n--- FICHIERS REJETÉS PAR VALIDATION ({total_rejected}) ---")

            for group_key, files in rejected_files.items():
                print(f"\nGroupe: {group_key}")
                for file_info in files:
                    print(f"  ❌ {os.path.basename(file_info['filepath'])}")
                    print(f"     Raison: {file_info['reason']}")
                    if file_info["statistics"]:
                        stats = file_info["statistics"]
                        print(
                            f"     Médiane: {stats['median']:.1f} ADU, MAD: {stats['mad']:.1f}"
                        )
                        print(
                            f"     Écart du fond / bruit : {stats['background_variation']:.3f}, Pixels chauds: {stats['hot_pixels_percent_std']:.2f}%"
                        )

        # Statistiques globales
        total_masters = len(updated_masters)
        total_rejected = sum(len(files) for files in rejected_files.values())
        total_used = sum(master["used_files"] for master in updated_masters)
        total_processed = sum(master["total_files"] for master in updated_masters)

        print("\n--- STATISTIQUES GLOBALES ---")
        print(f"Master darks créés/mis à jour: {total_masters}")
        print(f"Fichiers darks traités: {total_processed}")
        print(f"Fichiers darks utilisés: {total_used}")
        print(f"Fichiers darks rejetés: {total_rejected}")
        if total_processed > 0:
            success_rate = (total_used / total_processed) * 100
            print(f"Taux de réussite: {success_rate:.1f}%")

        # Section bibliothèque de master darks
        self.list_master_darks()

        print("=== FIN DU RAPPORT ===\n")


class BiasLib(DarkLib):
    """Masters bias d'un niveau, compilés comme les darks.

    Les bias servent à calibrer les flats sans darkflat compatible. Leur
    température et leur temps de pose ne sont pas des critères : un groupe
    réunit caméra, pose nominale, gain, offset et binning. Les contrôles
    statistiques des darks (médiane, pixels chauds) ne s'y appliquent pas.
    """

    LEVEL_LOG_NAME = "master_bias.log"
    FRAME_LABEL = "bias"
    THERMAL = False

    def __init__(self, *args, **kwargs) -> None:
        """Configure comme ``DarkLib``, sans les contrôles propres aux darks."""
        super().__init__(*args, **kwargs)
        self.validate_darks = False

    def accepts(self, info: FitsInfo) -> bool:
        """Retient les poses dont le type d'image est bias."""
        return info.is_bias()

    def source_group_key(self, info: FitsInfo) -> str:
        """Clé de groupe sans température : caméra, pose, gain, offset, binning."""
        return info.group_key(self.temperature_precision, with_temperature=False)

    def same_group(self, reference: FitsInfo, info: FitsInfo) -> bool:
        """Même clé de groupe : la température des bias n'est pas comparée."""
        return self.source_group_key(reference) == self.source_group_key(info)
