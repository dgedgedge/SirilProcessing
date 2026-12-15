"""Traitements configurables des séquences light et des masters flats.

``SequenceCalibrationProcessor`` calibre un groupe et délègue la création
facultative de son master flat à ``MasterFlatProcessor``. Les deux étapes
utilisent l'interface commune ``lib.processor.processor`` et reçoivent leurs
paramètres d'exécution explicitement. Les règles des commandes Siril et des
formats de sortie sont décrites dans
``docs/scripts/lightProcess/treatments/CALIBRATION.md``.
"""

from __future__ import annotations


import argparse
from copy import copy
import json
import logging
import os
import re
import shutil
from pathlib import Path

from astropy.io import fits

from lib import dark_thermal
from lib.fits_info import FitsInfo
from lib.logging_utils import add_session_file_logging, remove_session_file_logging
from lib.multiband_filters import keeps_cfa
from lib.processor import processor
from lib.siril import SirilSequence
from lib.siril import Siril
from lib.type_defs import ConfigValue, JSONReport
from lib.siril_api import SirilCommand, command


class CalibrationProfile:
    """Construit les commandes de calibration CFA selon les masters disponibles."""

    def __init__(
        self,
        use_dark: bool = True,
        use_flat: bool = True,
        equalize_cfa: bool = True,
        debayer: bool = True,
    ) -> None:
        """Mémorise les choix de calibration utilisés pour bâtir les commandes."""
        self.use_dark = use_dark
        self.use_flat = use_flat
        self.equalize_cfa = equalize_cfa
        self.debayer = debayer

    def build_command(
        self,
        target: str,
        sequence_name: str,
        dark_path: str | None = None,
        flat_path: str | None = None,
        bias_path: str | None = None,
    ) -> str:
        """Construit la commande ``calibrate`` correspondante.

        ``target`` doit valoir ``flat`` ou ``light``. La commande flat
        soustrait un darkflat (``dark_path``, avec correction cosmétique) ou, à
        défaut, un master bias (``bias_path``) ; les commandes light appliquent
        les masters disponibles puis choisissent le dématriçage selon le profil.
        """
        target_name = target.lower()
        if target_name not in {"flat", "light"}:
            raise ValueError(f"Cible de calibration inconnue: {target}")
        arguments = [sequence_name]
        if target_name == 'flat':
            if not self.use_dark:
                return ''
            if dark_path is not None:
                arguments += [f'-dark={dark_path}', '-cc=dark', '-cfa']
            elif bias_path is not None:
                arguments.append(f'-bias={bias_path}')
            else:
                raise ValueError('dark_path ou bias_path est requis pour la calibration des flats')
        else:
            has_dark = self.use_dark and dark_path is not None
            has_flat = self.use_flat and bool(flat_path)
            if has_dark:
                arguments.append(f'-dark={dark_path}')
            if has_flat:
                arguments.append(f'-flat={flat_path}')
            if has_dark:
                arguments.append('-cc=dark')
            arguments.append('-cfa')
            if has_flat:
                arguments.append('-equalize_cfa')
            arguments.append('-debayer')
        return command('calibrate', *arguments).render()


    def build_flat_calibration(
        self, sequence_name: str, dark_path: str | None = None,
        bias_path: str | None = None,
    ) -> tuple[str, str]:
        """Retourne le titre de journal et la commande de calibration des flats."""
        if not self.use_dark:
            return "Mode sans dark: flats non calibrés par dark", ""
        if dark_path is None and bias_path is None:
            raise ValueError("dark_path ou bias_path est requis quand use_dark est activé")
        command = self.build_command("flat", sequence_name, dark_path=dark_path,
                                     bias_path=bias_path)
        return f"cmd:========> {command}", command

    def build_light_preprocess(
        self,
        sequence_name: str,
        dark_path: str | None = None,
        flat_path: str | None = None,
    ) -> tuple[str, str, str]:
        """Retourne le titre, le détail et la commande pour calibrer les lights."""
        if self.use_dark and dark_path is None:
            raise ValueError("dark_path est requis quand use_dark est activé")
        if self.use_dark and dark_path and self.use_flat and flat_path:
            title = "Pre-process Light Frames (dark + flat calibration)"
        elif self.use_dark and dark_path:
            title = "Pre-process Light Frames (calibration with dark subtraction)"
            flat_path = None
        elif self.use_flat and flat_path:
            title = "Pre-process Light Frames (flat calibration only)"
            dark_path = None
        else:
            title = "Pre-process Light Frames (calibration without dark subtraction)"
            dark_path = None
            flat_path = None
        command = self.build_command(
            "light", sequence_name, dark_path=dark_path, flat_path=flat_path
        )
        return title, f"cmd:========> {command}", command


class MasterFlatProcessor(processor):
    """Construit un master flat Siril appelé par le traitement d'une séquence."""

    def __init__(
        self,
        siril: Siril,
        work_dir: Path,
        calibration: CalibrationProfile,
        keep_intermediate: bool = False,
    ) -> None:
        """Configure les dépendances d'exécution sans partager l'état entre groupes."""
        self.siril = siril
        self.work_dir = Path(work_dir)
        self.calibration = calibration
        self.keep_intermediate = keep_intermediate

    @classmethod
    def add_arguments(cls, parser: argparse.ArgumentParser) -> None:
        """Ne déclare pas d'option propre ; reçoit le profil du processeur parent.

        L'utilisation des darks est un choix commun aux calibrations des flats et
        des lights, porté par ``SequenceCalibrationProcessor``. Les chemins et
        noms de séquence sont fournis au moment de l'exécution.
        """
        del parser

    @classmethod
    def parameter_children(cls) -> tuple[type[processor], ...]:
        """Déclare qu'un master flat n'a pas de traitement enfant."""
        return ()

    def _generate_commands(
        self,
        sequence_name: str,
        output_base: Path,
        dark_path: str | None,
        bias_path: str | None = None,
    ) -> list[SirilCommand]:
        """Construit les appels API qui calibrent les flats puis les empilent."""
        flat_process_dir = self.work_dir / "flat_process"
        sequence_dir = self.work_dir / sequence_name
        calibration_message, calibration_command = self.calibration.build_flat_calibration(
            sequence_name, dark_path, bias_path)
        logging.info('%s', calibration_message)
        stack_input = f'pp_{sequence_name}' if self.calibration.use_dark else sequence_name
        operations = [command('cd', sequence_dir),
                      command('convert', sequence_name, f'-out={flat_process_dir}'),
                      command('cd', flat_process_dir)]
        if calibration_command.strip():
            operations.append(SirilCommand.from_text(calibration_command))
        operations += [command('stack', stack_input, 'median', '-norm=mul', f'-out={output_base}'),
                       command('cd', self.work_dir), command('close')]
        return operations


    def post_process(
        self,
        input_path: Path,
        output_path: Path,
        args: argparse.Namespace | None = None,
    ) -> JSONReport:
        """Crée et valide un master flat à partir des flats sélectionnés.

        Parameters
        ----------
        input_path : Path
            Premier flat sélectionné, utilisé comme entrée descriptive du rapport.
        output_path : Path
            Chemin de base du master flat, sans extension.
        args : argparse.Namespace | None
            Doit contenir ``sequence_name``, ``flat_files``, ``flat_dark_path``,
            ``group_key`` et ``dry_run`` ; ``flat_bias_path`` (optionnel) sert
            à défaut de ``flat_dark_path``.

        Returns
        -------
        JSONReport
            État de l'étape et chemin du master flat créé ou attendu.

        Raises
        ------
        RuntimeError
            Si Siril échoue ou ne produit pas le master flat demandé.
        """
        options = self._get_args(args)
        SequenceCalibrationProcessor._require_runtime_arguments(
            options,
            (
                "sequence_name",
                "flat_files",
                "flat_dark_path",
                "group_key",
                "dry_run",
            ),
        )
        sequence_name = options.sequence_name
        flat_files = [Path(path) for path in options.flat_files]
        dark_path = options.flat_dark_path
        bias_path = getattr(options, "flat_bias_path", None)
        group_key = options.group_key
        dry_run = options.dry_run
        if not flat_files:
            raise ValueError("La séquence flat ne contient aucune image")
        expected = Path(f"{output_path}.fits")
        if dry_run:
            return {
                "status": "dry_run",
                "input_image": str(input_path),
                "output_image": str(expected),
            }
        if self.calibration.use_dark and not dark_path and not bias_path:
            raise ValueError(
                "flat_dark_path ou flat_bias_path est requis quand use_dark est activé")

        try:
            SequenceCalibrationProcessor._prepare_sequence(
                self.work_dir, sequence_name, flat_files
            )
            flat_process_dir = self.work_dir / "flat_process"
            if flat_process_dir.exists():
                try:
                    shutil.rmtree(flat_process_dir)
                except OSError as error:
                    logging.warning(
                        "Impossible de nettoyer %s: %s", flat_process_dir, error
                    )
            flat_process_dir.mkdir(parents=True, exist_ok=True)
            operations = self._generate_commands(
                sequence_name, output_path, dark_path, None if dark_path else bias_path)
            if not self.siril.run_commands(
                operations,
                str(self.work_dir),
                # Sans point : Siril prendrait la suite pour une extension.
                name=f"master_flat_{group_key}".replace(".", "_"),
            ):
                raise RuntimeError("Échec de la création du master flat")
            candidates = [expected, Path(f"{output_path}.fit")]
            master_flat = next((path for path in candidates if path.exists()), None)
            if master_flat is None:
                raise RuntimeError(
                    f"Master flat non trouvé: {candidates[0]} ou {candidates[1]}"
                )
            logging.info("Master flat créé : %s", master_flat)
            return {
                "status": "ok",
                "input_image": str(input_path),
                "output_image": str(master_flat),
            }
        finally:
            if self.keep_intermediate:
                logging.debug(
                    "Mode conservation activé: séquence flat conservée pour inspection (%s)",
                    self.work_dir / sequence_name,
                )
            else:
                SequenceCalibrationProcessor._cleanup_sequence(
                    self.work_dir, sequence_name
                )


class SequenceCalibrationProcessor(processor):
    """Calibre un groupe de lights et construit au besoin son master flat."""

    config_path_parameters = {"dark_library_path"}
    CONFIG_DEFAULTS = {
        "dark_library_path": os.path.abspath(os.path.expanduser("~/darkLib")),
        "temperature_precision": dark_thermal.DEFAULT_GROUP_WIDTH_C,
        "temperature_tolerance": dark_thermal.DEFAULT_TOLERANCE_C,
    }

    def __init__(
        self,
        siril: Siril,
        work_dir: Path,
        keep_intermediate: bool = False,
        args: argparse.Namespace | None = None,
        dark_library_path: str | Path | None = None,
    ) -> None:
        """Configure la calibration depuis les options propres à cette classe.

        ``args`` permet une surcharge isolée, notamment pour les fabriques qui
        construisent le traitement hors du parseur CLI. L'option ``--dark-lib``
        fournit la bibliothèque recherchée ; ``--no-dark`` détermine l'usage des
        masters darks pour les lights et les flats. ``--no-flat`` ignore les
        flats et leur master ; ``--flat`` les réactive (défaut).
        ``dark_library_path`` permet de surcharger directement le chemin résolu.
        ``--temperature-precision`` fixe la largeur des groupes de température
        des lights et des masters de niveau (1 °C par défaut) ;
        ``--temperature-tolerance`` l'écart maximal entre un light et chacun
        des darks d'un master (1 °C par défaut, borne incluse, SPEC-001).

        Raises
        ------
        ValueError
            Largeur non strictement positive, ou tolérance négative ou non finie.
        """
        if args is not None:
            self.set_from_args(args)
        options = self._get_args()
        self.use_dark = not getattr(options, "no_dark", False)
        self.use_flat = getattr(options, "use_flat", True)
        self.temp_precision = float(dark_thermal.validate_group_width(getattr(
            options,
            "temperature_precision",
            self.CONFIG_DEFAULTS["temperature_precision"],
        )))
        self.temp_tolerance = float(dark_thermal.validate_tolerance(getattr(
            options,
            "temperature_tolerance",
            self.CONFIG_DEFAULTS["temperature_tolerance"],
        )))
        if self.temp_tolerance != dark_thermal.DEFAULT_TOLERANCE_C:
            logging.warning("Tolérance thermique dark/light : %s °C au lieu de %s °C",
                            self.temp_tolerance, dark_thermal.DEFAULT_TOLERANCE_C)
        configured_dark_library = getattr(
            options, "dark_library_path", self.CONFIG_DEFAULTS["dark_library_path"]
        )
        selected_dark_library = (
            configured_dark_library if dark_library_path is None else dark_library_path
        )
        self.dark_library_path = str(selected_dark_library) if selected_dark_library else ""
        self.siril = siril
        self.work_dir = Path(work_dir)
        self.calibration = CalibrationProfile(
            use_dark=self.use_dark, use_flat=self.use_flat
        )
        self.keep_intermediate = keep_intermediate
        self.master_flat_processor = MasterFlatProcessor(
            siril, self.work_dir, self.calibration, keep_intermediate
        )

    @staticmethod
    def _require_runtime_arguments(
        args: argparse.Namespace, required: tuple[str, ...]
    ) -> None:
        """Vérifie les champs du contexte requis par une étape de calibration."""
        missing = [name for name in required if not hasattr(args, name)]
        if missing:
            raise ValueError(
                "Paramètres d'exécution de calibration manquants: "
                + ", ".join(missing)
            )

    @staticmethod
    def _prepare_sequence(
        work_dir: Path, sequence_name: str, source_files: list[Path]
    ) -> None:
        """Prépare les liens .fits d’une séquence, sans modifier les sources .fit/.fits."""
        sequence_dir = work_dir / sequence_name
        sequence_dir.mkdir(parents=True, exist_ok=True)
        for index, file_path in enumerate(source_files):
            source_path = file_path.resolve()
            if not source_path.is_file():
                raise FileNotFoundError(f"Fichier source inexistant: {source_path}")
            link_path = sequence_dir / f"{sequence_name}_{index:04d}.fits"
            link_path.unlink(missing_ok=True)
            link_path.symlink_to(source_path)
            logging.debug("Lien créé: %s -> %s", link_path, source_path)
        logging.debug(
            "Séquence préparée: '%s' (%d fichiers)", sequence_name, len(source_files)
        )

    @staticmethod
    def _cleanup_sequence(work_dir: Path, sequence_name: str) -> None:
        """Nettoie un répertoire temporaire de séquence lorsqu'il existe."""
        sequence_dir = work_dir / sequence_name
        if sequence_dir.exists():
            try:
                shutil.rmtree(sequence_dir)
                logging.debug("Répertoire de séquence nettoyé: %s", sequence_dir)
            except OSError as error:
                logging.warning(
                    "Erreur lors du nettoyage de %s: %s", sequence_dir, error
                )

    def export_calibrated_outputs(
        self, sequence_name: str, calibrated_output_dir: Path
    ) -> list[Path]:
        """Exporte les FITS calibrés et préserve la séquence Siril associée.

        Les sorties sont copiées vers des fichiers temporaires avant remplacement
        pour éviter de laisser des FITS incomplets en cas d'interruption.
        """
        process_dir = self.work_dir / "process"
        if not process_dir.exists():
            logging.warning(
                "Export calibré impossible: répertoire process introuvable: %s",
                process_dir,
            )
            return []

        sources = sorted(
            list(process_dir.glob(f"pp_{sequence_name}_*.fits"))
            + list(process_dir.glob(f"pp_{sequence_name}_*.fit"))
        )
        if not sources:
            logging.warning(
                "Aucun fichier calibré pp_%s trouvé dans %s", sequence_name, process_dir
            )
            return []

        calibrated_output_dir.mkdir(parents=True, exist_ok=True)
        for stale_file in self.list_calibrated_outputs(calibrated_output_dir):
            stale_file.unlink()
        for name in (f"pp_{sequence_name}_.seq", f"pp_{sequence_name}.seq"):
            (calibrated_output_dir / name).unlink(missing_ok=True)

        for source_file in sources:
            destination = calibrated_output_dir / source_file.name
            temp_copy = destination.with_name(f"{destination.name}.tmp_export")
            if temp_copy.exists():
                temp_copy.unlink()
            shutil.copy2(source_file, temp_copy)
            temp_copy.rename(destination)

        self.save_calibrated_sequence(
            sequence_name, calibrated_output_dir, process_dir
        )
        logging.debug(
            "Sorties calibrées exportées depuis process/: %d fichier(s) vers %s",
            len(sources),
            calibrated_output_dir,
        )
        return self.list_calibrated_outputs(calibrated_output_dir)

    # Dossier calibré nommé avant l'ajout de l'offset à la clé de groupe :
    # ``…_G<gain>_B<binning>_calibrated``, sans segment ``_O<offset>``.
    _LEGACY_CALIBRATED_DIR = re.compile(r"^(?P<head>.+_G-?\d+)(?P<tail>_B\d+x\d+)_calibrated$")
    OBSOLETE_SUFFIX = ".obsolete"

    @classmethod
    def normalize_calibrated_dir_names(
        cls, output_dir: Path, dry_run: bool = False,
    ) -> list[tuple[Path, Path]]:
        """Renomme les dossiers calibrés d'avant l'offset dans la clé de groupe.

        Un dossier ``<sous-session>_<clé sans offset>_calibrated`` dont les
        poses ``pp_*`` portent toutes le même ``OFFSET`` (Siril le recopie de
        la light) reçoit le nom de la clé actuelle, avec ``_O<offset>`` : ses
        poses sont reprises au lieu d'être recalibrées dans un second dossier,
        que ``--force-stacking`` empilerait avec le premier. Les poses et la
        séquence ``.seq`` prennent d'abord le préfixe de la nouvelle clé, que
        la réutilisation recherche (voir ``_rename_calibrated_files``). Si ce nom est déjà
        pris, ou si le dossier mélange plusieurs offsets, il reçoit le suffixe
        ``.obsolete`` : il sort de la collecte ``*_calibrated`` sans être
        supprimé, et les poses manquantes sont recalibrées par groupe. Un
        dossier sans ``OFFSET`` garde son nom, qui reste celui de sa clé.

        Parameters
        ----------
        output_dir : pathlib.Path
            Dossier de sortie d'une sous-session (premier niveau seulement).
        dry_run : bool, optional
            Journaliser les renommages prévus sans les appliquer.

        Returns
        -------
        list[tuple[pathlib.Path, pathlib.Path]]
            Couples (ancien chemin, nouveau chemin) renommés ou prévus.
        """
        renamed: list[tuple[Path, Path]] = []
        if not output_dir.is_dir():
            return renamed
        for directory in sorted(output_dir.glob("*_calibrated")):
            match = cls._LEGACY_CALIBRATED_DIR.match(directory.name)
            if not directory.is_dir() or match is None:
                continue
            outputs = cls.list_calibrated_outputs(directory)
            offsets = {FitsInfo(str(path)).offset_value for path in outputs}
            if not outputs or offsets == {None}:
                continue
            segments: tuple[str, str] | None = None
            if len(offsets) == 1:
                offset = offsets.pop()
                target = directory.with_name(
                    f"{match['head']}_O{offset}{match['tail']}_calibrated")
                gain = re.search(r"_G-?\d+$", match["head"])
                assert gain is not None  # garanti par _LEGACY_CALIBRATED_DIR
                segments = (gain[0] + match["tail"], f"{gain[0]}_O{offset}{match['tail']}")
                reason = "offset ajouté à la clé de groupe"
            else:
                target = directory.with_name(directory.name + cls.OBSOLETE_SUFFIX)
                reason = "plusieurs offsets dans le même dossier, poses recalibrées par offset"
            if os.path.lexists(target):
                fallback = directory.with_name(directory.name + cls.OBSOLETE_SUFFIX)
                if target == fallback or os.path.lexists(fallback):
                    logging.warning(
                        "Dossier calibré non renommé : %s et %s existent déjà ; supprimer %s "
                        "pour ne pas empiler deux fois les mêmes poses", target, fallback, directory)
                    continue
                target = fallback
                segments = None
                reason = "dossier avec offset déjà présent, ancien dossier écarté"
            if dry_run:
                logging.info("[DRY-RUN] Renommage prévu du dossier calibré (%s) : %s -> %s",
                             reason, directory, target)
            else:
                try:
                    if segments is not None:
                        cls._rename_calibrated_files(directory, *segments)
                    directory.rename(target)
                except OSError as error:
                    logging.error("Renommage impossible de %s : %s ; le supprimer pour ne pas "
                                  "empiler deux fois les mêmes poses", directory, error)
                    continue
                logging.warning("Dossier calibré renommé (%s) : %s -> %s",
                                reason, directory, target)
            renamed.append((directory, target))
        return renamed

    @staticmethod
    def _rename_calibrated_files(directory: Path, old: str, new: str) -> None:
        """Donne aux poses ``pp_*`` et à leur séquence le préfixe de la nouvelle clé.

        ``old`` et ``new`` sont les segments ``_G<gain>_B<binning>`` et
        ``_G<gain>_O<offset>_B<binning>``. La séquence est réécrite sous son
        nouveau nom avec son nom interne mis à jour, ce qui garde la sélection
        Siril ; illisible ou non réécrite, elle est laissée en place et la
        réutilisation la reconstruit à partir des poses. Un fichier déjà renommé est ignoré :
        une reprise après interruption termine le renommage.

        Raises
        ------
        OSError
            Renommage ou écriture impossible.
        """
        for path in sorted(directory.glob("pp_*")):
            if old not in path.name or not path.is_file():
                continue
            renamed = path.with_name(path.name.replace(old, new, 1))
            if path.suffix == ".seq":
                try:
                    sequence = SirilSequence.read(path)
                    sequence.header[1] = sequence.header[1].replace(old, new, 1)
                    sequence.write(renamed)
                except (OSError, ValueError) as error:
                    logging.warning("Séquence non renommée, laissée en place : %s (%s)",
                                    path, error)
                    continue
                path.unlink()
            else:
                path.rename(renamed)

    @staticmethod
    def list_calibrated_outputs(calibrated_output_dir: Path) -> list[Path]:
        """Liste les FITS calibrés avec le préfixe de sortie Siril attendu."""
        return sorted(
            list(calibrated_output_dir.glob("pp_*.fits"))
            + list(calibrated_output_dir.glob("pp_*.fit"))
        )

    @staticmethod
    def save_calibrated_sequence(
        sequence_name: str,
        output_dir: Path | str,
        source_dir: Path | str | None = None,
    ) -> Path:
        """Conserve une séquence Siril ou la reconstruit à partir des FITS exportés.

        Parameters
        ----------
        sequence_name : str
            Nom de la séquence Siril sans préfixe ``pp_``.
        output_dir : Path | str
            Répertoire des images calibrées exportées.
        source_dir : Path | str | None
            Répertoire Siril d'origine, si une séquence native y est disponible.

        Returns
        -------
        Path
            Chemin de la séquence conservée.

        Raises
        ------
        ValueError
            Si aucune image de la séquence n'est disponible ou si sa numérotation
            est ambiguë.
        """
        destination_dir = Path(output_dir)
        names = [f"pp_{sequence_name}_.seq", f"pp_{sequence_name}.seq"]
        if source_dir is not None:
            for name in names:
                source = Path(source_dir) / name
                if source.is_file():
                    destination = destination_dir / name
                    SirilSequence.read(source).write(destination)
                    logging.debug("Séquence calibrée conservée : %s", destination)
                    return destination

        prefix = f"pp_{sequence_name}_"
        pattern = re.compile(re.escape(prefix) + r"(\d+)\.(?:fit|fits)$")
        frames = []
        for path in destination_dir.iterdir():
            match = pattern.fullmatch(path.name)
            if match:
                frames.append((int(match[1]), len(match[1]), path))
        frames.sort()
        if not frames:
            raise ValueError(f"Aucun FITS calibré pour la séquence {sequence_name}")

        indices = [frame[0] for frame in frames]
        widths = {frame[1] for frame in frames}
        if len(set(indices)) != len(indices) or len(widths) != 1:
            raise ValueError("Numérotation ambiguë des FITS calibrés")

        layers = int(fits.getheader(frames[0][2]).get("NAXIS3", 1))
        destination = destination_dir / names[0]
        SirilSequence.from_files(
            destination, prefix, [frame[2] for frame in frames], layers=layers
        ).write()
        logging.debug("Séquence calibrée conservée : %s", destination)
        return destination

    @classmethod
    def add_arguments(cls, parser: argparse.ArgumentParser) -> None:
        """Déclare la recherche des darks et l'activation des darks et flats."""
        parser.add_argument(
            "-d",
            "--dark-lib",
            dest="dark_library_path",
            default=cls.CONFIG_DEFAULTS["dark_library_path"],
            help=(
                "Répertoire où sont stockés les master darks. "
                f"(Défaut: '{cls.CONFIG_DEFAULTS['dark_library_path']}')"
            ),
        )
        parser.add_argument(
            "--no-dark",
            dest="no_dark",
            action="store_true",
            default=False,
            help=(
                "Désactive l'utilisation des master darks "
                "(calibration sans soustraction de dark)"
            ),
        )
        parser.add_argument(
            "--flat",
            dest="use_flat",
            action=argparse.BooleanOptionalAction,
            default=True,
            help="Utiliser les flats compatibles ; --no-flat désactive leur calibration et application",
        )
        parser.add_argument(
            "-t",
            "--temperature-precision",
            dest="temperature_precision",
            type=float,
            default=cls.CONFIG_DEFAULTS["temperature_precision"],
            help=(
                "Largeur des groupes de température des lights et des masters "
                "de niveau, en °C ; ne décide pas de la compatibilité des darks. "
                f"(Défaut : {cls.CONFIG_DEFAULTS['temperature_precision']} °C)"
            ),
        )
        parser.add_argument(
            "--temperature-tolerance",
            dest="temperature_tolerance",
            type=float,
            default=cls.CONFIG_DEFAULTS["temperature_tolerance"],
            help=(
                "Écart maximal entre un light et chacun des darks d'un master, "
                "en °C, borne incluse. "
                f"(Défaut : {cls.CONFIG_DEFAULTS['temperature_tolerance']} °C)"
            ),
        )

    @classmethod
    def parameter_children(cls) -> tuple[type[processor], ...]:
        """Déclare la création récursive du master flat optionnel."""
        return (MasterFlatProcessor,)

    def flat_cache_matches(self, calibrated_dir: Path) -> bool:
        """Vérifie que les sorties ont été calculées avec le même mode de flats.

        Les sorties historiques sans marqueur restent utilisables en mode
        normal. Désactiver les flats impose leur recalcul. Un marqueur illisible
        ou un changement de mode impose également une nouvelle calibration.
        """
        marker = calibrated_dir / "calibration_settings.json"
        try:
            settings = json.loads(marker.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return self.use_flat
        except (OSError, ValueError):
            logging.warning("Réglages de calibration illisibles : %s", marker)
            return False
        return isinstance(settings, dict) and settings.get("use_flat") is self.use_flat

    @staticmethod
    def calibration_sources(
        dark_path: str | Path | None,
        flat_files: list[Path] | list[str],
        flat_dark_path: str | Path | None,
        flat_bias_path: str | Path | None = None,
    ) -> dict[str, object]:
        """Empreinte des darks, bias et flats d'une calibration, comparable en JSON.

        Les masters et chaque flat sont identifiés par chemin résolu, taille
        et date de modification (ns) : un fichier remplacé ou reconstruit au
        même chemin change d'empreinte. Les flats sont triés par chemin.

        Parameters
        ----------
        dark_path : str, Path or None
            Master dark des lights.
        flat_files : list
            Flats bruts retenus pour le master flat ; vide sans flat.
        flat_dark_path : str, Path or None
            Master dark des flats.
        flat_bias_path : str, Path or None
            Master bias des flats, utilisé sans master dark des flats.
        """
        def master(path: str | Path | None) -> dict[str, object] | None:
            """Identité d'un master, ou None s'il n'est pas utilisé."""
            if not path:
                return None
            resolved = Path(path).resolve()
            try:
                stat = resolved.stat()
            except OSError:
                return {"path": str(resolved)}
            return {"path": str(resolved), "size": stat.st_size,
                    "mtime_ns": stat.st_mtime_ns}

        return {
            "master_dark": master(dark_path),
            "flat_dark": master(flat_dark_path),
            "flat_bias": master(flat_bias_path),
            "flat_files": [master(path) for path in
                           sorted(flat_files, key=lambda path: str(Path(path).resolve()))],
        }

    @staticmethod
    def sources_match(calibrated_dir: Path, sources: dict[str, object]) -> bool:
        """Vérifie que les sorties ont été calibrées avec les mêmes darks et flats.

        Un marqueur absent, illisible ou antérieur à l'enregistrement des
        sources ne permet pas de le vérifier : la recalibration est requise.
        """
        marker = calibrated_dir / "calibration_settings.json"
        try:
            settings = json.loads(marker.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        return isinstance(settings, dict) and settings.get("sources") == sources

    def level_master_flat(
        self,
        flat_files: list[Path],
        flat_dark_path: str | Path | None,
        sequence_name: str,
        output_base: Path,
        work_dir: Path,
        group_key: str,
        flat_bias_path: str | Path | None = None,
        force: bool = False,
        rebuilt: set[str] | None = None,
    ) -> Path:
        """Réutilise ou construit le master flat rangé au niveau de ses flats.

        Le master ``<output_base>.fits`` est accompagné de ``<output_base>.json``,
        empreinte de ses flats et de leur master dark
        (``calibration_sources``). Il est réutilisé tel quel si l'empreinte est
        identique, par exemple par une autre session qui partage les flats du
        panneau ou de la racine ; sinon il est reconstruit. Avec ``force``
        (``--force``), il est reconstruit une seule fois par exécution, puis
        réutilisé par les autres groupes. L'empreinte est retirée avant toute
        reconstruction : un échec ne laisse pas un master partiel réutilisable.
        La création est
        journalisée à la suite de ``<work_dir>/master_flat.log`` ; le journal
        et le plan d'appels Siril restent dans ``work_dir``.

        Parameters
        ----------
        flat_files : list[Path]
            Flats bruts compatibles, de même temps de pose.
        flat_dark_path : str, Path or None
            Master dark des flats ; requis si les darks sont actifs.
        sequence_name : str
            Nom de la séquence Siril des flats.
        output_base : Path
            Chemin du master sans extension, dans le dossier ``master_flat``.
        work_dir : Path
            Dossier ``flat_process`` du niveau.
        group_key : str
            Groupe de lights demandeur, pour les messages.
        flat_bias_path : str, Path or None, optional
            Master bias des flats, utilisé sans ``flat_dark_path``.
        force : bool, optional
            Reconstruire le master une fois dans l'exécution courante.
        rebuilt : set of str, optional
            Masters déjà reconstruits par ``force`` dans ce traitement, créé
            par son orchestrateur et partagé par ses sessions ; complété ici.

        Returns
        -------
        Path
            Master flat utilisable.

        Raises
        ------
        RuntimeError
            Si Siril échoue ou ne produit pas le master flat.
        """
        if flat_dark_path:
            flat_bias_path = None
        sources = self.calibration_sources(None, flat_files, flat_dark_path, flat_bias_path)
        fingerprint = Path(f"{output_base}.json")
        existing = next((path for path in (Path(f"{output_base}.fits"),
                                           Path(f"{output_base}.fit")) if path.is_file()), None)
        try:
            stored = json.loads(fingerprint.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            stored = None
        rebuilt = set() if rebuilt is None else rebuilt
        if existing is not None and stored == sources and (
                not force or str(output_base) in rebuilt):
            logging.info("Réutilisation du master flat %s pour le groupe %s",
                         existing, group_key)
            return existing
        fingerprint.unlink(missing_ok=True)

        level = logging.getLevelName(logging.getLogger().getEffectiveLevel())
        handler = add_session_file_logging(
            work_dir / "master_flat.log", str(level), mode="a")
        try:
            logging.info(
                "=== Création du master flat : %d flats — groupe %s ===",
                len(flat_files), group_key,
            )
            logging.info("Master flat de niveau : %s", output_base)
            for flat_file in flat_files:
                logging.info("  Flat : %s", flat_file)
            if flat_dark_path:
                logging.info("Master dark des flats : %s", flat_dark_path)
            elif flat_bias_path:
                logging.info("Master bias des flats : %s", flat_bias_path)
            output_base.parent.mkdir(parents=True, exist_ok=True)
            flat_processor = copy(self.master_flat_processor)
            flat_processor.work_dir = work_dir
            flat_report = flat_processor.post_process(
                flat_files[0],
                output_base,
                args=argparse.Namespace(
                    sequence_name=sequence_name,
                    flat_files=flat_files,
                    flat_dark_path=str(flat_dark_path) if flat_dark_path else None,
                    flat_bias_path=str(flat_bias_path) if flat_bias_path else None,
                    group_key=output_base.name,
                    dry_run=False,
                ),
            )
            master = Path(str(flat_report["output_image"]))
            fingerprint.write_text(json.dumps(sources, indent=2), encoding="utf-8")
            if force:
                rebuilt.add(str(output_base))
            return master
        finally:
            remove_session_file_logging(handler)

    def _generate_commands(
        self,
        sequence_name: str,
        dark_path: str | None,
        flat_path: str | None,
        stack_params: dict[str, ConfigValue],
        single_frame: bool = False,
    ) -> list[SirilCommand]:
        """Construit les appels API de conversion et calibration de la séquence.

        Siril refuse ``calibrate`` sur une séquence d'une seule image : le
        groupe d'une seule pose est calibré par ``calibrate_single`` sur l'image
        convertie, avec les mêmes options. La sortie ``pp_<séquence>_00001``
        garde le nom attendu par l'export. L'image est nommée avec son
        extension : sans elle, Siril prend le point de la température
        (``T0.0``) pour une extension et ne trouve pas le fichier.
        """
        process_dir = self.work_dir / "process"
        sequence_dir = self.work_dir / sequence_name
        title, message, calibration_command = self.calibration.build_light_preprocess(
            sequence_name, dark_path=dark_path, flat_path=flat_path)
        logging.info('%s — %s', title, message)
        calibration_call = SirilCommand.from_text(calibration_command)
        arguments = list(calibration_call.arguments)
        if keeps_cfa(stack_params):
            arguments = [argument for argument in arguments if argument != '-debayer']
        if single_frame:
            calibration_call = command('calibrate_single', f'{sequence_name}_00001.fits',
                                       *arguments[1:])
        else:
            calibration_call = command(calibration_call.name, *arguments)
        return [command('cd', sequence_dir),
                command('convert', sequence_name, f'-out={process_dir}'),
                command('cd', process_dir), calibration_call,
                command('cd', self.work_dir), command('close')]


    def post_process(
        self,
        input_path: Path,
        output_path: Path,
        args: argparse.Namespace | None = None,
    ) -> JSONReport:
        """Calibre une séquence, en construisant d'abord son master flat si requis.

        Parameters
        ----------
        input_path : Path
            Première image light du groupe.
        output_path : Path
            Répertoire de destination des FITS calibrés et de leur séquence.
        args : argparse.Namespace | None
            Paramètres d'exécution du groupe : noms de séquences, liste des lights,
            masters dark, flats, durée de Drizzle, options Siril et mode simulation.

        Returns
        -------
        JSONReport
            État de l'étape, chemin du master flat éventuel et FITS exportés.

        Raises
        ------
        RuntimeError
            Si une séquence ne peut être calibrée ou si ses sorties sont absentes.
        """
        options = self._get_args(args)
        self._require_runtime_arguments(
            options,
            (
                "sequence_name",
                "group_key",
                "light_files",
                "master_dark_path",
                "flat_files",
                "flat_dark_path",
                "flat_sequence_name",
                "master_flat_output_base",
                "calibration_stage",
                "stack_params",
                "dry_run",
            ),
        )
        sequence_name = options.sequence_name
        group_key = options.group_key
        light_files = [Path(path) for path in options.light_files]
        dark_path = options.master_dark_path
        flat_files = (
            [Path(path) for path in options.flat_files] if self.use_flat else []
        )
        flat_dark_path = options.flat_dark_path
        flat_bias_path = None if flat_dark_path else getattr(options, "flat_bias_path", None)
        flat_sequence_name = options.flat_sequence_name
        master_flat_base = Path(options.master_flat_output_base)
        master_flat_work_dir = Path(
            getattr(options, "master_flat_work_dir", None) or self.work_dir)
        dry_run = options.dry_run
        calibration_stage = options.calibration_stage
        stack_params = options.stack_params
        if not light_files:
            raise ValueError("La séquence de calibration ne contient aucun light")

        flat_path: Path | None = None
        if dry_run:
            if flat_files:
                logging.info(
                    "[DRY-RUN] === Création du master flat : %d flats — groupe %s ===",
                    len(flat_files), group_key,
                )
                if self.calibration.use_dark:
                    if flat_bias_path:
                        logging.info("[DRY-RUN] Bias pour calibrer les flats: %s", flat_bias_path)
                    else:
                        logging.info("[DRY-RUN] Dark pour calibrer les flats: %s", flat_dark_path)
                logging.info(
                    "[DRY-RUN] Master flat attendu: %s.fits (ou .fit)",
                    master_flat_base,
                )
                flat_path = Path(f"{master_flat_base}.fits")
            else:
                logging.info("[DRY-RUN] Aucun flat utilisé pour ce groupe")
            logging.info("[DRY-RUN] %s", calibration_stage)
            if dark_path:
                logging.info("[DRY-RUN] Master dark des lights : %s", dark_path)
            logging.info(
                "[DRY-RUN] Dossier de sortie calibrée attendu: %s "
                "(contiendra des fichiers .fit/.fits)",
                output_path,
            )
            operations = self._generate_commands(
                sequence_name, str(dark_path) if dark_path else None,
                str(flat_path) if flat_path else None, stack_params,
                single_frame=len(light_files) == 1,
            )
            logging.debug("[DRY-RUN] Appels sirilpy prévus:")
            for index, operation in enumerate(operations, 1):
                logging.debug("[DRY-RUN]   %2d: %s", index, operation.render())
            return {
                "status": "dry_run",
                "input_image": str(input_path),
                "group_key": group_key,
                "outputs": [],
            }

        if self.calibration.use_dark and not dark_path:
            raise ValueError("dark_path est requis quand use_dark est activé")

        try:
            self._prepare_sequence(self.work_dir, sequence_name, light_files)
            if flat_files:
                flat_path = self.level_master_flat(
                    flat_files, flat_dark_path, flat_sequence_name,
                    master_flat_base, master_flat_work_dir, group_key,
                    flat_bias_path=flat_bias_path,
                    force=bool(getattr(args, "force_master_flat", False)),
                    rebuilt=getattr(args, "rebuilt_master_flats", None),
                )
            else:
                logging.info("Master flat non utilisé : aucun flat compatible")

            process_dir = self.work_dir / "process"
            if process_dir.exists():
                try:
                    shutil.rmtree(process_dir)
                except OSError as error:
                    logging.warning(
                        "Impossible de nettoyer le répertoire de traitement %s: %s",
                        process_dir,
                        error,
                    )
            process_dir.mkdir(parents=True, exist_ok=True)
            operations = self._generate_commands(
                sequence_name,
                str(dark_path) if dark_path else None,
                str(flat_path) if flat_path else None,
                stack_params,
                single_frame=len(light_files) == 1,
            )
            logging.info("%s", calibration_stage)
            if dark_path:
                logging.info("Master dark des lights : %s", dark_path)
            if flat_path:
                logging.info("Master flat des lights : %s", flat_path)
            if not self.siril.run_commands(
                operations,
                str(self.work_dir),
                name=f"calibrate_light_{group_key}",
            ):
                raise RuntimeError(
                    f"Échec du traitement complet de la séquence {sequence_name}"
                )
            outputs = self.export_calibrated_outputs(sequence_name, output_path)
            if not outputs:
                raise RuntimeError(
                    f"Aucune sortie calibrée trouvée dans le dossier: {output_path}"
                )
            (output_path / "calibration_settings.json").write_text(
                json.dumps({
                    "use_flat": self.use_flat,
                    "sources": self.calibration_sources(
                        dark_path, flat_files, flat_dark_path if flat_files else None,
                        flat_bias_path if flat_files else None),
                }),
                encoding="utf-8",
            )
            logging.info(
                "Calibration terminée : %d FITS calibrés dans %s",
                len(outputs), output_path,
            )
            return {
                "status": "ok",
                "input_image": str(input_path),
                "group_key": group_key,
                "master_flat": str(flat_path) if flat_path else None,
                "outputs": [str(path) for path in outputs],
            }
        finally:
            if self.keep_intermediate:
                logging.debug(
                    "Mode conservation activé: répertoires temporaires conservés "
                    "pour inspection (%s, %s)",
                    self.work_dir / sequence_name,
                    self.work_dir / flat_sequence_name,
                )
            else:
                self._cleanup_sequence(self.work_dir, sequence_name)
