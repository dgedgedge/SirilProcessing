"""Découverte, groupement et orchestration de la calibration des images light."""

from __future__ import annotations

import argparse
import glob
import json
import logging
import math
import os
import shutil
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from astropy.io import fits

from lib.acquisition_tree import (
    BIAS_PROCESS_DIR_NAME,
    DARK_PROCESS_DIR_NAME,
    FLAT_PROCESS_DIR_NAME,
    LIGHT_DIR_NAMES,
    MASTER_BIAS_DIR_NAME,
    MASTER_DARK_DIR_NAME,
    MASTER_FLAT_DIR_NAME,
    AcquisitionTree,
)
from lib import dark_thermal
from lib.darkprocess import BiasLib, DarkLib, find_master_bias
from lib.fits_info import FitsInfo
from lib.light_calibration import SequenceCalibrationProcessor
from lib.logging_utils import add_session_file_logging, log_section, remove_session_file_logging
from lib.multiband_filters import keeps_cfa
from lib.parameterized_component import ParameterizedComponent
from lib.siril import Siril
from lib.type_defs import ConfigValue


@dataclass(frozen=True)
class FlatLevel:
    """Flats bruts d'un niveau et emplacements de leurs master flats.

    Attributes
    ----------
    raw_dir : Path or None
        Dossier flat/ du niveau, lu sans modification ; None désigne le
        dossier flat ou Flat de la session.
    master_dir : Path
        Dossier ``master_flat`` du niveau dans l'arborescence de sortie.
    work_dir : Path
        Dossier ``flat_process`` du niveau dans l'arborescence de travail :
        séquences Siril, journaux et plans d'appels de création.
    dark_levels : tuple[Path, ...] or None
        Dossiers de master darks consultés pour ces flats, du niveau des flats
        vers la racine, avant la bibliothèque. None pour les flats de la
        session, qui suivent la recherche de la session : un master flat
        partagé par plusieurs sessions ne dépend ainsi d'aucune d'elles.
    bias_levels : tuple[Path, ...] or None
        Dossiers de master bias consultés pour ces flats sans darkflat
        compatible, du niveau des flats vers la racine ; None pour les flats
        de la session, comme ``dark_levels``.
    """

    raw_dir: Path | None
    master_dir: Path
    work_dir: Path
    dark_levels: tuple[Path, ...] | None = None
    bias_levels: tuple[Path, ...] | None = None


@dataclass
class SessionProcessingResult:
    """Résultat du traitement complet d’une session et de ses sous-sessions."""

    session_dir: Path
    output_image: Path | None
    total_subsessions: int
    successful_subsessions: int
    failed_subsessions: list[Path] = field(default_factory=list)
    wcs_stats: dict[str, int] = field(default_factory=dict)


class LightProcessor(ParameterizedComponent):
    """
    Calibre les sous-sessions d’une session puis produit son image empilée.

    ``process_session`` conserve la responsabilité du traitement d’une
    sous-session. ``process_target`` orchestre leur boucle et transmet l’ensemble
    des FITS calibrés à ``SessionStackingProcessor`` pour produire une image
    unique par session fournie en CLI.
    """

    parameter_persistence = dict.fromkeys(
        (
            "input_dir",
            "output_name",
            "filter_name",
            "force_reprocess",
            "purge_target",
        ),
        False,
    )
    config_path_parameters = {"work_dir", "output_dir"}

    @classmethod
    def parameter_children(cls) -> tuple[type[ParameterizedComponent], ...]:
        """Déclare la calibration par groupe et l’empilement de la session."""
        from lib.light_stacking import SessionStackingProcessor

        return (SequenceCalibrationProcessor, SessionStackingProcessor)

    @staticmethod
    def discover_subsessions(session_dir: Path | str) -> list[Path]:
        """Retourne les sessions d’un panneau, ou de la racine hors mosaïque.

        Délègue à ``AcquisitionTree.sessions_of`` : chaque sous-dossier non
        caché, hors dossiers de calibration, doit contenir light/ (ou Light/,
        lights/, Lights/) ; un light/ placé directement dans ``session_dir``
        en fait une session unique.

        Raises
        ------
        lib.acquisition_tree.AcquisitionTreeError
            Si la structure n’est pas conforme.
        """
        return AcquisitionTree.sessions_of(Path(session_dir))

    @staticmethod
    def _directory_last_modified(path: Path) -> float:
        """Retourne la date la plus récente, hors index HTML de présentation.

        Les dates de dossiers restent significatives pour les ajouts/suppressions
        de poses ; le générateur HTML les préserve lors de sa publication.
        """
        if not path.exists():
            return 0.0
        latest = path.stat().st_mtime
        if path.is_dir():
            for child in path.rglob("*"):
                if child.name == "index.html":
                    continue
                try:
                    latest = max(latest, child.stat().st_mtime)
                except OSError:
                    continue
        return latest

    @classmethod
    def _should_rebuild_stack(
        cls, combined_output: Path, calibrated_dirs: list[Path],
        set_aside_dirs: Sequence[Path] = (),
    ) -> bool:
        """Indique si les poses ont changé depuis le stack existant.

        Une calibration plus récente, ou un dossier ``*_calibrated`` écarté
        (``.obsolete``) depuis le stack, impose sa reconstruction : le stack
        contiendrait sinon des poses retirées du plan. Le renommage met à jour
        la date de changement (ctime) du dossier écarté.
        """
        if not combined_output.exists():
            return True
        stack_time = combined_output.stat().st_mtime
        latest_input = max(
            (cls._directory_last_modified(directory) for directory in calibrated_dirs),
            default=0.0,
        )
        set_aside = max((directory.stat().st_ctime for directory in set_aside_dirs),
                        default=0.0)
        return latest_input > stack_time or set_aside > stack_time

    @staticmethod
    def _stack_inputs_path(combined_output: Path) -> Path:
        """Liste des poses empilées, écrite à côté du stack après sa réussite."""
        return combined_output.with_suffix(".inputs.json")

    @classmethod
    def _stack_inputs_match(cls, combined_output: Path, inputs: Sequence[Path]) -> bool:
        """Le stack existant a-t-il été produit à partir exactement de ces poses ?

        Les dates seules ne suffisent pas : une relance qui ne retrouve qu'une
        partie des poses ne rend aucun dossier plus récent. Sans liste, cas des
        stacks antérieurs, le stack est reconstruit.
        """
        try:
            recorded = json.loads(cls._stack_inputs_path(combined_output).read_text())
        except (OSError, ValueError):
            return False
        return recorded == sorted(str(Path(path).absolute()) for path in inputs)

    @classmethod
    def _write_stack_inputs(cls, combined_output: Path, inputs: Sequence[Path]) -> None:
        """Enregistre les poses d'un stack réussi, de façon atomique."""
        path = cls._stack_inputs_path(combined_output)
        temporary = path.with_suffix(".json.tmp")
        temporary.write_text(json.dumps(
            sorted(str(Path(item).absolute()) for item in inputs), indent=1) + "\n")
        temporary.replace(path)

    @classmethod
    def process_target(
        cls,
        session_dir: Path | str,
        output_base_dir: Path,
        work_base_dir: Path,
        args: argparse.Namespace,
        stack_params: dict[str, ConfigValue],
        dark_levels: Sequence[Path] = (),
        flat_levels: Sequence[FlatLevel] = (),
        bias_levels: Sequence[Path] = (),
        sessions: Sequence[Path] | None = None,
    ) -> SessionProcessingResult:
        """Calibre toutes les sous-sessions d’une session et empile leurs FITS.

        ``sessions`` limite le traitement et le stack à ces sous-sessions,
        validées par la découverte (un groupe de même filtre, SPEC-002) ; par
        défaut, toutes celles de ``session_dir``.

        ``dark_levels`` liste les dossiers de masters des niveaux supérieurs
        (panneau puis racine), du plus proche au plus lointain ; chaque
        sous-session les consulte après ses propres masters et avant la
        bibliothèque. ``flat_levels`` liste de même les flats des niveaux
        supérieurs et leurs dossiers de master flats, consultés quand une
        sous-session n'a pas de flat compatible. ``bias_levels`` liste les
        dossiers de master bias des niveaux supérieurs, consultés pour les
        flats de la session sans darkflat compatible. Une structure non
        conforme est journalisée et donne un résultat sans sous-session.

        Les sorties de calibration sont conservées sous
        ``<sortie>/<session>/sessions/<sous-session>``. Les FITS de toutes les
        sous-sessions réussies sont empilés ensemble en un unique
        ``<session>_combined.fits``. Le CLI numéroté fournit explicitement
        calibration_output_dir/calibration_work_dir : le stack s'appelle alors
        stack_combined.fits, sous 01_calibration ou son panneau. Les acquisitions
        sont sous 01_session et les étapes 02_registration à 05_stacking sont directes. En simulation, les étapes sont annoncées
        sans exécuter le stacking.
        """
        from lib.drizzle import cache_matches
        from lib.light_stacking import SessionStackingProcessor

        root = Path(session_dir)
        try:
            subsessions = cls.discover_subsessions(root)
        except ValueError as error:
            logging.error("%s", error)
            subsessions = []
        if sessions is not None:
            wanted = {Path(session).resolve() for session in sessions}
            subsessions = [s for s in subsessions if Path(s).resolve() in wanted]
        result = SessionProcessingResult(
            session_dir=root,
            output_image=None,
            total_subsessions=len(subsessions),
            successful_subsessions=0,
            wcs_stats={
                "lights_total": 0,
                "wcs_present": 0,
                "wcs_missing": 0,
                "wcs_unreadable": 0,
            },
        )
        if not subsessions:
            logging.error("Aucune sous-session valide à traiter dans %s", root)
            return result

        logging.info("Session %s : %d sous-session(s)", root, len(subsessions))
        calibration_output = getattr(args, 'calibration_output_dir', None)
        target_output = Path(calibration_output) if calibration_output else output_base_dir / root.name
        calibration_work = getattr(args, 'calibration_work_dir', None)
        target_work = Path(calibration_work) if calibration_work else work_base_dir / root.name
        stack_name = 'stack' if calibration_output else root.name
        sessions_name = '01_session' if calibration_output else 'sessions'
        successful_processors: list[LightProcessor] = []
        for index, subsession in enumerate(subsessions, 1):
            log_section(
                f"Traitement de la sous-session {index}/{len(subsessions)} : {subsession}"
            )
            child_output_dir = target_output / sessions_name / subsession.name
            child_work_dir = target_work / sessions_name / subsession.name
            if args.force_reprocess:
                for directory in (child_output_dir, child_work_dir):
                    if directory.exists():
                        try:
                            shutil.rmtree(directory)
                            logging.info("Répertoire supprimé (relance --force): %s", directory)
                        except OSError as error:
                            logging.warning("Impossible de supprimer %s: %s", directory, error)
            # Avant la calibration et la collecte --force-stacking : un dossier
            # nommé sans offset doublerait sinon les poses du dossier actuel.
            SequenceCalibrationProcessor.normalize_calibrated_dir_names(
                child_output_dir, dry_run=args.dry_run)

            log_file = child_work_dir / f"{subsession.name}_lightProcess.log"
            handler = add_session_file_logging(log_file, args.log_level)
            try:
                logging.info("Début du traitement de la sous-session : %s", subsession)
                logging.info("Log de sous-session : %s", log_file)
                child = cls(
                    session_dir=subsession,
                    output_dir=child_output_dir,
                    work_dir=child_work_dir,
                    force_reprocess=args.force_reprocess,
                    dry_run=args.dry_run,
                    keep_intermediate=args.keep_intermediate,
                    dark_levels=dark_levels,
                    flat_levels=flat_levels,
                    bias_levels=bias_levels,
                    rebuilt_master_flats=getattr(args, "rebuilt_master_flats", None),
                )
                succeeded = child.process_session(stack_params)
                stats = child.get_session_stats()
                for key in result.wcs_stats:
                    result.wcs_stats[key] += int(stats.get(key, 0) or 0)
                logging.info(
                    "Sous-session stats - total lights: %d | WCS: present=%d, missing=%d, unreadable=%d | rejets: invalides=%d, non-light=%d, no-dark=%d, erreurs=%d | conservées=%d",
                    stats.get("lights_total", 0),
                    stats.get("wcs_present", 0),
                    stats.get("wcs_missing", 0),
                    stats.get("wcs_unreadable", 0),
                    stats.get("rejected_invalid_metadata", 0),
                    stats.get("rejected_not_light_type", 0),
                    stats.get("rejected_no_matching_dark", 0),
                    stats.get("rejected_processing_failure", 0),
                    stats.get("kept_for_stacking", 0),
                )
                if succeeded:
                    result.successful_subsessions += 1
                    successful_processors.append(child)
                    logging.info("Sous-session %s traitée avec succès", subsession)
                else:
                    result.failed_subsessions.append(subsession)
                    logging.error("Échec du traitement de la sous-session %s", subsession)
            except KeyboardInterrupt:
                result.failed_subsessions.append(subsession)
                logging.warning("Traitement interrompu par l'utilisateur")
                break
            except Exception:
                result.failed_subsessions.append(subsession)
                logging.exception("Erreur durant le traitement de %s", subsession)
            finally:
                remove_session_file_logging(handler)

        if args.dry_run:
            log_section(f"[DRY-RUN] Stacking prévu : {root.name}")
            logging.info(
                "[DRY-RUN] Stacking de la session %s à partir de %d sous-session(s)",
                root,
                len(subsessions),
            )
            return result

        session_outputs = [
            output
            for child in successful_processors
            for output in child.get_output_files()
        ]
        if args.force_stacking:
            logging.info(
                "Mode --force-stacking : reconstruction des FITS calibrés depuis le disque pour %s",
                root,
            )
            session_outputs = []
            session_output_root = target_output / sessions_name
            for subsession in subsessions:
                calibrated_root = session_output_root / subsession.name
                if calibrated_root.exists():
                    for directory in sorted(calibrated_root.rglob("*_calibrated")):
                        if directory.is_dir():
                            session_outputs.extend(sorted(directory.glob("pp_*.fit")))
                            session_outputs.extend(sorted(directory.glob("pp_*.fits")))

        unique_outputs: list[Path] = []
        seen: set[Path] = set()
        for output in session_outputs:
            absolute = Path(output).absolute()
            if absolute not in seen:
                seen.add(absolute)
                unique_outputs.append(absolute)
        session_outputs = unique_outputs
        logging.info(
            "Stack final de la session %s : %d FITS calibrés",
            root.name,
            len(session_outputs),
        )
        if not session_outputs:
            logging.warning("Aucun FITS calibré disponible pour %s", root)
            return result

        stack_output_dir = target_output
        stack_output_dir.mkdir(parents=True, exist_ok=True)
        stack_work_base = target_work if calibration_output else work_base_dir
        stack_work_dir = (target_work if calibration_output
                          else stack_work_base / stack_name / "stacking")
        stack_log = stack_work_dir / "stacking.log" if calibration_output else stack_work_dir / f"{root.name}_stacking.log"
        stack_handler = add_session_file_logging(stack_log, args.log_level)
        try:
            log_section(f"Début du stacking : {root.name}")
            logging.info("Log du stacking : %s", stack_log)
            candidates = [
                stack_output_dir / f"{stack_name}_combined.fits",
                stack_output_dir / f"{stack_name}_combined.fit",
            ]
            existing = next((candidate for candidate in candidates if candidate.exists()), None)
            calibrated_dirs = [
                directory
                for subsession in subsessions
                for directory in (
                    target_output / sessions_name / subsession.name
                ).rglob("*_calibrated")
                if directory.is_dir()
            ]
            set_aside_dirs = [
                directory
                for subsession in subsessions
                for directory in (
                    target_output / sessions_name / subsession.name
                ).rglob(f"*_calibrated{SequenceCalibrationProcessor.OBSOLETE_SUFFIX}*")
                if directory.is_dir()
            ]
            reusable = (
                not args.force_stacking
                and existing
                and cache_matches(existing, stack_params)
                and not cls._should_rebuild_stack(existing, calibrated_dirs, set_aside_dirs)
            )
            if reusable and not cls._stack_inputs_match(existing, session_outputs):
                logging.info(
                    "Reconstruction du stack : poses différentes de celles du stack existant")
                reusable = False
            if reusable:
                log_section(f"Réutilisation du stack existant : {root.name}")
                logging.info("Stack final déjà à jour pour %s : %s", root.name, existing)
                result.output_image = existing
                return result

            stack_report: dict[str, object] = {}
            for candidate in candidates:
                cls._stack_inputs_path(candidate).unlink(missing_ok=True)
            report = SessionStackingProcessor().post_process(
                input_path=session_outputs[0],
                output_path=stack_output_dir / f"{stack_name}_combined.fits",
                args=argparse.Namespace(
                    output_files=session_outputs,
                    work_dir=stack_work_base,
                    target_name=stack_name,
                    stack_params=stack_params,
                    force_stacking=args.force_stacking,
                    stack_report=stack_report,
                    stack_work_dir=stack_work_dir if calibration_output else None,
                ),
            )
            output_image = report.get("output_image")
            if isinstance(output_image, str) and Path(output_image).is_file():
                result.output_image = Path(output_image)
                if Path(output_image) in candidates:
                    cls._write_stack_inputs(Path(output_image), session_outputs)
                logging.info("Sortie combinée créée pour la session %s : %s", root, output_image)
            else:
                logging.error("Échec de la sortie combinée pour la session %s", root)
            logging.info(
                "Stack stats [%s] - total=%d | rejets: layout_incompatible=%d, layout_illisible=%d, alignement_qualité=%d | conservées uniques=%d | entrées effectives=%d",
                root.name,
                stack_report.get("total_input", 0),
                stack_report.get("rejected_incompatible_layout", 0),
                stack_report.get("rejected_unreadable_layout", 0),
                stack_report.get("rejected_registration_quality", 0),
                stack_report.get("kept_unique_for_stack", 0),
                stack_report.get("kept_effective_for_stack", 0),
            )
        except Exception:
            logging.exception("Échec du stacking de la session %s", root)
        finally:
            remove_session_file_logging(stack_handler)
        return result

    @classmethod
    def from_config(
        cls, session_dir: Path | str, **overrides: ConfigValue
    ) -> LightProcessor:
        """Construit un traitement depuis Config ; les valeurs explicites priment.

        ``use_flat`` configure la calibration enfant, y compris lorsqu'elle
        est fournie dans les surcharges. La valeur par défaut est True.
        """
        from lib.config import Config

        config = Config()
        explicit_overrides = set(overrides)
        options = {
            "output_dir": config.get(
                "output_dir", cls.CONFIG_DEFAULTS["output_dir"]
            ),
            "work_dir": config.get("work_dir", cls.CONFIG_DEFAULTS["work_dir"]),
            "force_reprocess": config.get("force_reprocess", False),
            "dry_run": config.get("dry_run", False),
            "keep_intermediate": config.get(
                "keep_intermediate", cls.CONFIG_DEFAULTS["keep_intermediate"]
            ),
        }
        options.update(overrides)
        calibration_processor = options.pop("calibration_processor", None)
        if calibration_processor is None:
            dark_library_path = options.pop(
                "dark_library_path",
                config.get(
                    "dark_library_path",
                    SequenceCalibrationProcessor.CONFIG_DEFAULTS[
                        "dark_library_path"
                    ],
                ),
            )
            no_dark = options.pop("no_dark", config.get("no_dark", False))
            use_flat = options.pop("use_flat", config.get("use_flat", True))
            temperature_precision = options.pop(
                "temperature_precision",
                config.get(
                    "temperature_precision",
                    SequenceCalibrationProcessor.CONFIG_DEFAULTS[
                        "temperature_precision"
                    ],
                ),
            )
            temperature_tolerance = options.pop(
                "temperature_tolerance",
                config.get(
                    "temperature_tolerance",
                    SequenceCalibrationProcessor.CONFIG_DEFAULTS[
                        "temperature_tolerance"
                    ],
                ),
            )
            siril = options.get("siril") or Siril.create_with_defaults()
            options["siril"] = siril
            calibration_processor = SequenceCalibrationProcessor(
                siril,
                Path(options["work_dir"]),
                keep_intermediate=bool(options["keep_intermediate"]),
                args=argparse.Namespace(
                    no_dark=no_dark,
                    use_flat=use_flat,
                    temperature_precision=temperature_precision,
                    temperature_tolerance=temperature_tolerance,
                    dark_library_path=dark_library_path,
                ),
            )
        else:
            if "dark_library_path" in explicit_overrides:
                calibration_processor.dark_library_path = str(
                    options.pop("dark_library_path")
                )
            if "temperature_precision" in explicit_overrides:
                calibration_processor.temp_precision = float(
                    dark_thermal.validate_group_width(options.pop("temperature_precision"))
                )
            if "temperature_tolerance" in explicit_overrides:
                calibration_processor.temp_tolerance = float(
                    dark_thermal.validate_tolerance(options.pop("temperature_tolerance"))
                )
            if "no_dark" in explicit_overrides:
                calibration_processor.use_dark = not bool(options.pop("no_dark"))
                calibration_processor.calibration.use_dark = (
                    calibration_processor.use_dark
                )
            if "use_flat" in explicit_overrides:
                calibration_processor.use_flat = bool(options.pop("use_flat"))
                calibration_processor.calibration.use_flat = calibration_processor.use_flat
        options["calibration_processor"] = calibration_processor
        return cls(session_dir, **options)

    CONFIG_DEFAULTS = {
        "work_dir": os.path.abspath(os.path.expanduser("~/tmp/sirilWorkDir")),
        "output_dir": os.path.abspath(os.path.expanduser("~/SirilProcessed")),
        "keep_intermediate": False,
        "enable_postprocess": True,
    }

    @classmethod
    def add_arguments(cls, parser: argparse.ArgumentParser) -> None:
        """Déclare les paramètres du traitement avec leurs défauts locaux."""
        config = cls.CONFIG_DEFAULTS
        parser.add_argument(
            "--postprocess",
            action=argparse.BooleanOptionalAction,
            dest="enable_postprocess",
            default=config["enable_postprocess"],
            help=(
                "Enchaîner le post-traitement du stack ou de la mosaïque finale "
                "(activé par défaut)"
            ),
        )
        # Arguments positionnels
        parser.add_argument(
            "input_dir",
            metavar="répertoire",
            help=(
                "Répertoire de l'objet : <répertoire>/light (session unique), "
                "<répertoire>/<session>/light, ou avec --mosaic "
                "<répertoire>/<panneau>/<session>/light ; dark/, flat/ et bias/ "
                "admis à chaque niveau"
            ),
        )

        parser.add_argument(
            "--filter",
            dest="filter_name",
            metavar="FILTRE",
            default=None,
            help=(
                "Filtre multibande utilisé pour toutes les sessions (identifiant "
                "ou alias, voir --list-filters). Un filter.txt de session, de "
                "panneau ou de l'objet le déclare aussi ; une contradiction arrête "
                "le traitement. Sans déclaration : traitement RGB historique."
            ),
        )
        parser.add_argument(
            "--list-filters",
            dest="list_filters",
            action="store_true",
            help="Afficher les filtres multibandes pris en charge et quitter",
        )

        SequenceCalibrationProcessor.add_arguments(parser)

        parser.add_argument(
            "--output",
            dest="output_dir",
            default=config["output_dir"],
            help=f"Répertoire de sortie pour les résultats. (défaut: '{config['output_dir']}')",
        )
        parser.add_argument(
            "--output-name",
            dest="output_name",
            metavar="NOM",
            help=(
                "Nom du répertoire principal de sortie et de la mosaïque "
                "(défaut : nom du répertoire d'entrée)"
            ),
        )

        parser.add_argument(
            "-w",
            "--work-dir",
            dest="work_dir",
            type=str,
            default=config["work_dir"],
            help=f"Répertoire de travail temporaire. (Défaut: '{config['work_dir']}')",
        )

        parser.add_argument(
            "-f",
            "--force",
            dest="force_reprocess",
            action="store_true",
            help="Force le retraitement même si le fichier de sortie existent",
        )

        from lib.light_stacking import SessionStackingProcessor

        SessionStackingProcessor.add_arguments(parser)

        parser.add_argument(
            "--purge-target",
            dest="purge_target",
            action="store_true",
            default=False,
            help="Supprime l'arborescence de sortie et de travail des cibles passées en argument avant traitement (sans toucher les autres cibles).",
        )

        parser.add_argument(
            "--keep-intermediate",
            dest="keep_intermediate",
            action="store_true",
            default=config["keep_intermediate"],
            help="Conserve les répertoires/fichiers temporaires de prétraitement pour inspection manuelle.",
        )

    def __init__(
        self,
        session_dir: Path,
        output_dir: Path,
        work_dir: Path,
        force_reprocess: bool = False,
        dry_run: bool = False,
        keep_intermediate: bool = False,
        siril: Siril | None = None,
        calibration_processor: SequenceCalibrationProcessor | None = None,
        dark_levels: Sequence[Path] = (),
        flat_levels: Sequence[FlatLevel] = (),
        bias_levels: Sequence[Path] = (),
        rebuilt_master_flats: set[str] | None = None,
    ) -> None:
        """
        Initialise le processeur de light.

        Args:
            session_dir: Répertoire de la session contenant light/ et flat/
            output_dir: Répertoire de sortie pour les résultats
            work_dir: Répertoire de travail temporaire
            force_reprocess: Force le retraitement même si les fichiers existent
            dry_run: Simule le traitement sans l'exécuter
            keep_intermediate: Conserve les répertoires/fichiers temporaires de prétraitement
            siril: Service Siril partagé avec les traitements de calibration.
            calibration_processor: Traitement de calibration déjà configuré.
            dark_levels: Dossiers de masters des niveaux supérieurs (panneau,
                racine), du plus proche au plus lointain, consultés après les
                masters de la session et avant la bibliothèque.
            flat_levels: Flats des niveaux supérieurs (panneau, racine), du
                plus proche au plus lointain, consultés si la session n'a aucun
                flat compatible ; leurs master flats sont rangés au niveau.
            bias_levels: Dossiers de master bias des niveaux supérieurs,
                consultés après ceux de la session pour calibrer les flats de
                la session qui n'ont pas de darkflat compatible.
            rebuilt_master_flats: Master flats déjà reconstruits par --force
                dans le traitement courant, partagés par ses sessions ; un
                ensemble propre à cette session à défaut.
        """
        self.session_dir = Path(session_dir)
        self.rebuilt_master_flats = (set() if rebuilt_master_flats is None
                                     else rebuilt_master_flats)
        self.dark_levels = tuple(Path(level) for level in dark_levels)
        self.bias_levels = tuple(Path(level) for level in bias_levels)
        self.flat_levels = tuple(flat_levels)
        self.output_dir = Path(output_dir)
        self.work_dir = Path(work_dir)
        self.force_reprocess = force_reprocess
        self.dry_run = dry_run
        self.keep_intermediate = keep_intermediate

        # Initialisation de l'instance Siril avec la configuration par défaut
        self.siril = siril or Siril.create_with_defaults()
        self.calibration_processor = calibration_processor or SequenceCalibrationProcessor(
            self.siril,
            self.work_dir,
            keep_intermediate=self.keep_intermediate,
        )

        # Liste des fichiers de sortie créés durant le traitement
        self.output_files = []
        # Dossiers calibrés du plan courant ; les autres sont écartés en fin de session.
        self.planned_calibrated_dirs: set[Path] = set()
        self._reported_unqualified_darks: set[str] = set()

        # Cache des flats de session (évite de rescanner le disque pour chaque groupe)
        self._flats_cache: dict[Path | None, list[FitsInfo]] = {}
        # Les flats propres à la session ont leurs masters dans ses dossiers.
        self.session_flat_level = FlatLevel(
            None, self.output_dir / MASTER_FLAT_DIR_NAME,
            self.work_dir / FLAT_PROCESS_DIR_NAME)

        # Statistiques de session (lights)
        self._init_session_stats()

        # Validation des répertoires
        self._validate_directories()

        # Création des répertoires de sortie si nécessaire
        if not self.dry_run:
            self.output_dir.mkdir(parents=True, exist_ok=True)
            self.work_dir.mkdir(parents=True, exist_ok=True)

    def _init_session_stats(self) -> None:
        """Initialise les compteurs de statistiques de session."""
        self.session_stats = {
            "session": str(self.session_dir),
            "lights_total": 0,
            "wcs_present": 0,
            "wcs_missing": 0,
            "wcs_unreadable": 0,
            "rejected_invalid_metadata": 0,
            "rejected_not_light_type": 0,
            "rejected_no_matching_dark": 0,
            "rejected_processing_failure": 0,
            "kept_for_stacking": 0,
            "groups_total": 0,
            "groups_success": 0,
        }

    def _has_wcs_header(self, file_path: Path) -> bool | None:
        """Retourne True si le FITS contient des infos WCS minimales, False sinon, None si illisible."""
        try:
            with fits.open(file_path, memmap=False) as hdul:
                header = hdul[0].header

            # Présence minimale de solution WCS 2D dans le header.
            has_crval = ("CRVAL1" in header) and ("CRVAL2" in header)
            has_crpix = ("CRPIX1" in header) and ("CRPIX2" in header)
            has_projection = ("CTYPE1" in header) and ("CTYPE2" in header)
            has_transform = (
                "CD1_1" in header
                and "CD1_2" in header
                and "CD2_1" in header
                and "CD2_2" in header
            ) or ("CDELT1" in header and "CDELT2" in header)
            return has_crval and has_crpix and has_projection and has_transform
        except Exception as exc:
            logging.debug(f"Lecture WCS impossible pour {file_path}: {exc}")
            return None

    def _collect_wcs_stats(self, light_files: list[Path]) -> None:
        """Collecte les stats de présence WCS sur les fichiers lights originaux."""
        wcs_present = 0
        wcs_missing = 0
        wcs_unreadable = 0

        for light_file in light_files:
            has_wcs = self._has_wcs_header(light_file)
            if has_wcs is True:
                wcs_present += 1
            elif has_wcs is False:
                wcs_missing += 1
            else:
                wcs_unreadable += 1

        self.session_stats["wcs_present"] = wcs_present
        self.session_stats["wcs_missing"] = wcs_missing
        self.session_stats["wcs_unreadable"] = wcs_unreadable

    def _validate_directories(self) -> None:
        """Valide l'existence des répertoires requis."""
        if not self.session_dir.exists():
            raise ValueError(
                f"Le répertoire de session n'existe pas: {self.session_dir}"
            )

        # Vérifier l'existence du répertoire light (insensible à la casse)
        light_found = False
        for light_name in LIGHT_DIR_NAMES:
            light_dir = self.session_dir / light_name
            if light_dir.is_dir():
                light_found = True
                break

        if not light_found:
            raise ValueError(
                f"Aucun répertoire de lights ({', '.join(LIGHT_DIR_NAMES)}) trouvé dans: "
                f"{self.session_dir}"
            )

        if (
            self.calibration_processor.use_dark
            and self.calibration_processor.dark_library_path
            and not Path(self.calibration_processor.dark_library_path).exists()
            and AcquisitionTree.session_dark_dir(self.session_dir) is None
            and not any(level.is_dir() for level in self.dark_levels)
        ):
            raise ValueError(
                "La librairie de darks n'existe pas: "
                f"{self.calibration_processor.dark_library_path}"
            )

    def find_light_files(self) -> list[Path]:
        """
        Trouve tous les fichiers FITS du répertoire de lights (light, Light, lights ou Lights).

        Returns:
            Liste des chemins vers les fichiers light trouvés
        """
        # Chercher le répertoire light (insensible à la casse)
        light_dir = None
        for light_name in LIGHT_DIR_NAMES:
            potential_light_dir = self.session_dir / light_name
            if potential_light_dir.is_dir():
                light_dir = potential_light_dir
                break

        if light_dir is None:
            logging.error(
                f"Aucun répertoire de lights ({', '.join(LIGHT_DIR_NAMES)}) trouvé dans "
                f"{self.session_dir}"
            )
            return []

        # Extensions FITS supportées
        extensions = ["*.fit", "*.fits", "*.FIT", "*.FITS"]

        light_files = []
        for ext in extensions:
            pattern = str(light_dir / ext)
            light_files.extend(glob.glob(pattern))

        # Conversion en objets Path et tri
        light_files = [Path(f) for f in light_files]
        light_files.sort()

        logging.debug(f"Répertoire light trouvé: {light_dir}")
        logging.debug(f"{len(light_files)} fichiers light détectés dans {light_dir}")
        return light_files

    def find_flat_files(self, flat_dir: Path | None = None) -> list[Path]:
        """
        Trouve tous les fichiers FITS d'un dossier de flats.

        Args:
            flat_dir: Dossier flat/ d'un niveau supérieur ; par défaut, le
                dossier de flats de la session (flat, Flat, flats ou Flats).

        Returns:
            Liste des chemins vers les fichiers flat trouvés
        """
        if flat_dir is None:
            flat_dir = AcquisitionTree.session_flat_dir(self.session_dir)

        if flat_dir is None:
            return []

        extensions = ["*.fit", "*.fits", "*.FIT", "*.FITS"]
        flat_files = []
        for ext in extensions:
            pattern = str(flat_dir / ext)
            flat_files.extend(glob.glob(pattern))

        flat_files = [Path(f) for f in flat_files]
        flat_files.sort()

        logging.debug(f"Répertoire flat trouvé: {flat_dir}")
        logging.debug(f"{len(flat_files)} fichiers flat détectés dans {flat_dir}")
        return flat_files

    def _is_flat_frame(self, fits_info: FitsInfo) -> bool:
        """Retourne True si le FITS correspond à un flat d'après IMAGETYP.

        Un darkflat (« Dark Flat », « DARKFLAT »…) ou un bias n'est pas un
        flat : c'est un dark comme les autres, à ranger dans un dossier dark/.
        """
        image_type = (fits_info.imagetyp_value or "").lower()
        return ("flat" in image_type and "dark" not in image_type
                and "bias" not in image_type)

    def _load_flats(self, flat_dir: Path | None = None) -> list[FitsInfo]:
        """
        Charge les flats valides d'un niveau (avec mise en cache).

        Args:
            flat_dir: Dossier flat/ d'un niveau supérieur ; None pour la session.

        Returns:
            Liste des métadonnées flats exploitables
        """
        if flat_dir in self._flats_cache:
            return self._flats_cache[flat_dir]

        flat_files = self.find_flat_files(flat_dir)
        flat_infos: list[FitsInfo] = []

        for flat_file in flat_files:
            try:
                flat_info = FitsInfo(str(flat_file))

                if not flat_info.validData():
                    logging.warning(
                        f"Fichier flat invalide (métadonnées manquantes): {flat_file}"
                    )
                    continue

                if not self._is_flat_frame(flat_info):
                    hint = (" ; un darkflat est un dark : le placer dans un dossier dark/"
                            if flat_info.is_dark() else "")
                    logging.warning(
                        f"Fichier ignoré (pas un flat): {flat_file} (type: {flat_info.imagetyp_value}){hint}"
                    )
                    continue

                flat_infos.append(flat_info)
            except Exception as e:
                logging.warning(f"Erreur lors de l'analyse du flat {flat_file}: {e}")

        self._flats_cache[flat_dir] = flat_infos
        return flat_infos

    def _select_flats_for_light_group(
        self, light_info: FitsInfo,
    ) -> tuple[list[FitsInfo], FlatLevel | None]:
        """
        Sélectionne les flats compatibles avec un groupe de lights.

        Le critère principal suit les contraintes instrumentales communes: caméra,
        gain et binning. La température et le temps d'exposition sont propres aux
        flats et ne sont donc pas imposés ici.

        Les niveaux sont parcourus du plus proche au plus lointain : flats de
        la session, puis ``flat_levels`` (panneau, racine). Le premier niveau
        qui fournit au moins un flat compatible est seul retenu ; sans flat
        compatible nulle part, la liste est vide, le niveau None et le groupe
        n'est pas corrigé du flat.

        Returns
        -------
        tuple[list[FitsInfo], FlatLevel or None]
            Flats compatibles et niveau qui les fournit, où ranger leur master.
        """
        for level in (self.session_flat_level, *self.flat_levels):
            flat_dir = level.raw_dir
            selected = []
            for flat_info in self._load_flats(flat_dir):
                same_camera = flat_info.camera() == light_info.camera()
                same_gain = round(flat_info.gain()) == round(light_info.gain())
                same_binning = flat_info.binning_value() == light_info.binning_value()

                if same_camera and same_gain and same_binning:
                    selected.append(flat_info)

            if selected:
                label = "session" if flat_dir is None else str(flat_dir)
                logging.info(
                    f"{len(selected)} flats compatibles retenus ({label}) pour le groupe light "
                    f"(cam={light_info.camera()}, gain={round(light_info.gain())}, binning={light_info.binning()})"
                )
                return selected, level

        logging.debug("Aucun flat compatible trouvé pour ce groupe de lights")
        return [], None

    def analyze_light_characteristics(
        self, light_files: list[Path]
    ) -> dict[str, list[FitsInfo]]:
        """
        Analyse les caractéristiques des images light et les groupe.

        Args:
            light_files: Liste des fichiers light à analyser

        Returns:
            Dictionnaire groupant les FitsInfo par caractéristiques communes
        """
        groups = {}
        invalid_files = []

        for light_file in light_files:
            try:
                fits_info = FitsInfo(str(light_file))

                if not fits_info.validData():
                    invalid_files.append(light_file)
                    self.session_stats["rejected_invalid_metadata"] += 1
                    logging.warning(
                        f"Fichier light invalide (métadonnées manquantes): {light_file}"
                    )
                    continue

                # Vérifier que c'est bien un light (pas un dark ou bias)
                if fits_info.is_dark() or fits_info.is_bias():
                    self.session_stats["rejected_not_light_type"] += 1
                    logging.warning(
                        f"Fichier ignoré (pas un light): {light_file} (type: {fits_info.imagetyp_value})"
                    )
                    continue

                # Grouper par caractéristiques
                group_key = fits_info.group_key(
                    self.calibration_processor.temp_precision
                )
                if group_key not in groups:
                    groups[group_key] = []
                groups[group_key].append(fits_info)

            except Exception as e:
                invalid_files.append(light_file)
                logging.error(f"Erreur lors de l'analyse de {light_file}: {e}")

        if invalid_files:
            logging.warning(f"{len(invalid_files)} fichiers light invalides ignorés")

        # Log des groupes trouvés
        for group_key, fits_list in groups.items():
            logging.debug(
                f"Groupe de calibration détecté: '{group_key}' ({len(fits_list)} images)"
            )
            if fits_list:
                example = fits_list[0]
                logging.debug(
                    f"  Exemple: T={example.temperature()}°C, "
                    f"Exp={example.exptime()}s, "
                    f"Gain={example.gain()}, "
                    f"Caméra={example.camera()}, "
                    f"Binning={example.binning()}"
                )

        return groups

    @property
    def session_master_dark_dir(self) -> Path:
        """Dossier de sortie des masters compilés depuis les darks de la session."""
        return self.output_dir / MASTER_DARK_DIR_NAME

    def build_session_master_darks(self) -> list[Path]:
        """Compile le dossier dark/ ou Dark/ de la session en master darks.

        Les masters sont écrits dans ``session_master_dark_dir``, jamais dans
        la session source ; leurs journaux de création dans
        ``<work_dir>/dark_process``. Sans dark actif ou sans dossier de darks, rien
        n'est fait. ``--force-reprocess`` recalcule les masters.

        Returns
        -------
        list[Path]
            Masters disponibles pour la session.

        Raises
        ------
        RuntimeError
            Si l'empilement Siril d'un master échoue : la session échoue
            plutôt que d'utiliser un dark d'un autre niveau.
        """
        if not self.calibration_processor.use_dark:
            return []
        raw_dir = AcquisitionTree.session_dark_dir(self.session_dir)
        if raw_dir is None:
            return []
        if self.dry_run:
            logging.info("[DRY-RUN] Masters de session prévus depuis %s", raw_dir)
            return DarkLib.level_master_files(self.session_master_dark_dir)
        return DarkLib(
            force_recalc=self.force_reprocess,
            library_path=self.session_master_dark_dir,
            work_dir=self.work_dir / DARK_PROCESS_DIR_NAME,
            temperature_precision=self.calibration_processor.temp_precision,
            bias_levels=(self.session_master_bias_dir, *self.bias_levels),
        ).build_level_masters(raw_dir)

    @property
    def session_master_bias_dir(self) -> Path:
        """Dossier de sortie des masters compilés depuis les bias de la session."""
        return self.output_dir / MASTER_BIAS_DIR_NAME

    def build_session_master_bias(self) -> list[Path]:
        """Compile le dossier bias/ ou Bias/ de la session en master bias.

        Mêmes règles que ``build_session_master_darks`` : sortie dans
        ``session_master_bias_dir``, journaux dans ``<work_dir>/bias_process``,
        rien sans dark actif ni dossier de bias.

        Raises
        ------
        RuntimeError
            Si l'empilement Siril d'un master échoue.
        """
        if not self.calibration_processor.use_dark:
            return []
        raw_dir = AcquisitionTree.session_bias_dir(self.session_dir)
        if raw_dir is None:
            return []
        if self.dry_run:
            logging.info("[DRY-RUN] Master bias de session prévus depuis %s", raw_dir)
            return BiasLib.level_master_files(self.session_master_bias_dir)
        return BiasLib(
            force_recalc=self.force_reprocess,
            library_path=self.session_master_bias_dir,
            work_dir=self.work_dir / BIAS_PROCESS_DIR_NAME,
            temperature_precision=self.calibration_processor.temp_precision,
        ).build_level_masters(raw_dir)

    def find_matching_master_bias(
        self, flat_info: FitsInfo, levels: Sequence[Path] | None = None,
    ) -> Path | None:
        """Sélectionne le master bias compatible du niveau le plus proche.

        Ordre de recherche : ``levels`` s'il est fourni (flats d'un niveau
        supérieur), sinon masters de la session puis ceux des niveaux
        ``bias_levels``. Il n'y a pas de bibliothèque de bias. Le premier
        niveau qui possède un master compatible l'emporte ; à l'intérieur d'un
        niveau, le premier dans l'ordre des chemins.

        Parameters
        ----------
        flat_info : FitsInfo
            Métadonnées d'un flat à calibrer.
        levels : sequence of Path, optional
            Dossiers de master bias à consulter.

        Returns
        -------
        Path or None
            Master bias de même caméra et binning, de gain arrondi à une unité
            près et de même offset si présent des deux côtés. Température et
            temps de pose ne sont pas comparés.
        """
        if not self.calibration_processor.use_dark:
            return None
        path = find_master_bias(
            flat_info, (self.session_master_bias_dir, *self.bias_levels)
            if levels is None else levels)
        if path is not None:
            logging.debug("Master bias trouvé : %s", path)
        return path

    def _dark_search_levels(
        self, levels: Sequence[Path] | None = None,
    ) -> list[tuple[str, list[str]]]:
        """Niveaux de recherche des master darks, du plus proche à la bibliothèque.

        ``levels`` remplace la session et les niveaux ``dark_levels`` (flats
        d'un niveau supérieur) ; la bibliothèque est toujours consultée en
        dernier.
        """
        if levels is None:
            directories = [("session", self.session_master_dark_dir)]
            directories += [(str(directory), directory) for directory in self.dark_levels]
        else:
            directories = [(str(directory), Path(directory)) for directory in levels]
        search: list[tuple[str, list[str]]] = [
            (name, [str(path) for path in DarkLib.level_master_files(directory)])
            for name, directory in directories
        ]
        library_files: list[str] = []
        dark_library_path = self.calibration_processor.dark_library_path
        if dark_library_path:
            dark_lib_path = Path(dark_library_path)
            if dark_lib_path.is_dir():
                for extension in ("*.fit", "*.fits", "*.FIT", "*.FITS"):
                    pattern = str(dark_lib_path / "**" / extension)
                    library_files.extend(glob.glob(pattern, recursive=True))
            else:
                logging.warning("Librairie de darks introuvable: %s", dark_lib_path)
        elif not any(files for _, files in search):
            logging.warning("Aucune librairie de darks spécifiée")
        search.append(("bibliothèque", sorted(set(library_files))))
        return search

    def master_dark_candidates(
        self, reference: FitsInfo, levels: Sequence[Path] | None = None,
    ) -> list[dark_thermal.DarkCandidate]:
        """Masters darks compatibles avec ``reference`` hors température.

        Même caméra, exposition et binning, gain arrondi à une unité près,
        offset et STACKCMD identiques lorsqu'ils sont présents des deux côtés.
        Chaque candidat porte ses bornes thermiques réelles ; un master sans
        métadonnées valides est conservé avec le motif de son refus, mais
        n'est jamais retenu (SPEC-001, EXG-021).
        """
        precision = self.calibration_processor.temp_precision
        candidates: list[dark_thermal.DarkCandidate] = []
        for level, (name, files) in enumerate(self._dark_search_levels(levels)):
            for path in sorted(files):
                try:
                    info = FitsInfo(path)
                    if not (info.validData() and info.is_dark() and reference.is_equivalent(
                            info, precision, gain_tolerance=1,
                            temperature_tolerance=math.inf)):
                        continue
                except Exception as error:
                    logging.debug("Erreur lors de l'analyse du dark %s : %s", path, error)
                    continue
                header = getattr(info, "header", None)
                thermal, reason = dark_thermal.read_master_range(header)
                if thermal is None and path not in self._reported_unqualified_darks:
                    self._reported_unqualified_darks.add(path)
                    logging.warning("Master dark non qualifié, ignoré : %s (%s)", path, reason)
                nominal = header.get(dark_thermal.KEY_NOMINAL) if header is not None else None
                candidates.append(dark_thermal.DarkCandidate(
                    path, level, name, thermal,
                    float(nominal) if isinstance(nominal, (int, float)) else info.temperature(),
                    reason))
        return candidates

    def _warn_missing_dark(
        self, reference: FitsInfo, candidates: Sequence[dark_thermal.DarkCandidate],
        lights: dark_thermal.ThermalRange | None,
    ) -> None:
        """Signale l'absence de master dark avec le motif du refus (EXG-042)."""
        qualified = [candidate for candidate in candidates if candidate.thermal is not None]
        if qualified:
            reason = "incompatibilité thermique ; darks disponibles : " + ", ".join(
                f"{Path(candidate.path).name} {candidate.thermal}" for candidate in qualified[:5])
        elif candidates:
            reason = "masters sans métadonnées thermiques, à reconstruire"
        else:
            reason = "aucun master de mêmes caractéristiques d'acquisition"
        logging.warning(
            f"Aucun master dark correspondant trouvé pour: "
            f"T={lights if lights is not None else reference.temperature()}°C, "
            f"Exp={reference.exptime()}s, "
            f"Gain={reference.gain()}, "
            f"Offset={reference.offset() if reference.offset() is not None else 'absent'}, "
            f"Caméra={reference.camera()}, "
            f"Binning={reference.binning()} — {reason} "
            f"(tolérance {self.calibration_processor.temp_tolerance} °C)"
        )

    def find_matching_master_dark(
        self, light_info: FitsInfo, levels: Sequence[Path] | None = None,
        temperatures: Sequence[float] | None = None,
    ) -> Path | None:
        """
        Sélectionne un master dark compatible avec toutes les poses données.

        Ordre de recherche : ``levels`` s'il est fourni (flats d'un niveau
        supérieur), sinon masters de la session puis ceux des niveaux
        ``dark_levels`` (panneau, racine) ; enfin la bibliothèque. Le premier
        niveau qui possède un master compatible l'emporte ; à l'intérieur d'un
        niveau, le classement de SPEC-001 (EXG-033) départage : pire écart,
        écart des moyennes, nombre de darks, amplitude, chemin.

        Parameters
        ----------
        light_info : FitsInfo
            Métadonnées d'une pose à calibrer : caractéristiques d'acquisition.
        levels : sequence of Path, optional
            Dossiers de masters à consulter avant la bibliothèque.
        temperatures : sequence of float, optional
            Températures réelles de toutes les poses servies par le master ;
            par défaut celle de ``light_info``.

        Returns
        -------
        Path or None
            Master compatible hors température (``master_dark_candidates``)
            dont chacun des darks contributeurs s'écarte d'au plus
            ``--temperature-tolerance`` de chacune des poses, borne incluse.
            Un master sans métadonnées thermiques n'est jamais retenu.
        """
        if not self.calibration_processor.use_dark:
            logging.debug("Mode sans dark: recherche de master dark ignorée")
            return None
        tolerance = self.calibration_processor.temp_tolerance
        candidates = self.master_dark_candidates(light_info, levels)
        try:
            lights = dark_thermal.ThermalRange.from_temperatures(
                [light_info.temperature()] if temperatures is None else temperatures)
        except ValueError as error:
            logging.error("Température de pose invalide (%s) : aucun master dark qualifiable",
                          error)
            return None
        decision = dark_thermal.choose_master(candidates, lights, tolerance)
        if decision is None:
            self._warn_missing_dark(light_info, candidates, lights)
            return None
        logging.info(dark_thermal.describe(decision, tolerance))
        return Path(decision.candidate.path)

    def plan_light_darks(
        self, group_key: str, light_infos: list[FitsInfo],
    ) -> list[tuple[str, list[FitsInfo], Path]]:
        """Répartit un groupe de lights entre masters darks compatibles (EXG-032).

        Un master compatible avec tout le groupe est préféré ; le groupe garde
        alors sa clé. Sinon, chaque light reçoit le meilleur master compatible
        avec sa température, et les lights d'un même master forment un
        sous-groupe ``<clé>_D<n>``, numéroté dans l'ordre des chemins des
        masters. Les lights sans master compatible restent non calibrés,
        journalisés et comptés dans ``rejected_no_matching_dark``.

        Returns
        -------
        list[tuple[str, list[FitsInfo], Path]]
            Clé, lights et master de chaque sous-groupe ; vide si aucun light
            n'a de master compatible.
        """
        tolerance = self.calibration_processor.temp_tolerance
        candidates = self.master_dark_candidates(light_infos[0])
        temperatures = [info.temperature() for info in light_infos]
        try:
            plan = dark_thermal.plan_masters(candidates, temperatures, tolerance)
        except ValueError as error:
            self.session_stats["rejected_no_matching_dark"] += len(light_infos)
            logging.error("Groupe '%s' non calibré : température de light invalide (%s)",
                          group_key, error)
            return []
        if not plan.parts:
            self.session_stats["rejected_no_matching_dark"] += len(light_infos)
            self._warn_missing_dark(light_infos[0], candidates,
                                    dark_thermal.ThermalRange.from_temperatures(temperatures))
            return []
        parts = []
        for number, (decision, indices) in enumerate(plan.parts, 1):
            key = group_key if plan.whole_group else f"{group_key}_D{number}"
            logging.info("Groupe %s (%d light(s)) : %s", key, len(indices),
                         dark_thermal.describe(decision, tolerance))
            parts.append((key, [light_infos[index] for index in indices],
                          Path(decision.candidate.path)))
        if not plan.whole_group:
            logging.warning(
                "Groupe '%s' scindé : aucun master dark ne couvre ses %d lights ; "
                "%d sous-groupe(s), %d light(s) sans master", group_key, len(light_infos),
                len(parts), len(plan.unmatched))
        for index in plan.unmatched:
            info = light_infos[index]
            logging.warning("Light sans master dark compatible, non calibré : %s (T=%s °C, "
                            "tolérance %s °C)", info.filepath, info.temperature(), tolerance)
        self.session_stats["rejected_no_matching_dark"] += len(plan.unmatched)
        return parts

    def set_aside_unplanned_calibrated_dirs(
        self, dry_run: bool | None = None,
    ) -> list[tuple[Path, Path]]:
        """Écarte les dossiers ``*_calibrated`` absents du plan de calibration courant.

        Un changement de groupes (largeur, scission entre masters, lights sans
        master) laisse d'anciens dossiers que ``--force-stacking`` empilerait
        avec les nouveaux. Ils reçoivent le suffixe ``.obsolete`` (puis
        ``.obsolete-2``…) : ils sortent de la collecte sans être supprimés.

        Parameters
        ----------
        dry_run : bool, optional
            Journaliser sans renommer ; par défaut, le mode du traitement.

        Returns
        -------
        list[tuple[pathlib.Path, pathlib.Path]]
            Couples (ancien chemin, nouveau chemin) renommés ou prévus.
        """
        dry_run = self.dry_run if dry_run is None else dry_run
        moves: list[tuple[Path, Path]] = []
        if not self.output_dir.is_dir():
            return moves
        suffix = SequenceCalibrationProcessor.OBSOLETE_SUFFIX
        for directory in sorted(self.output_dir.glob("*_calibrated")):
            if not directory.is_dir() or directory in self.planned_calibrated_dirs:
                continue
            target = directory.with_name(directory.name + suffix)
            number = 2
            while os.path.lexists(target):
                target = directory.with_name(f"{directory.name}{suffix}-{number}")
                number += 1
            if dry_run:
                logging.info("[DRY-RUN] Dossier calibré hors du plan, écarté : %s -> %s",
                             directory, target)
            else:
                try:
                    directory.rename(target)
                except OSError as error:
                    logging.error("Renommage impossible de %s : %s ; le supprimer pour ne pas "
                                  "empiler des poses d'un ancien groupe", directory, error)
                    continue
                logging.warning("Dossier calibré hors du plan de calibration, écarté : %s -> %s",
                                directory, target)
            moves.append((directory, target))
        return moves

    def process_light_group(
        self, group_key: str, light_infos: list[FitsInfo],
        stack_params: dict[str, ConfigValue],
    ) -> bool:
        """Calibre un groupe de lights ou reprend ses sorties existantes.

        Les étapes master flat et calibration sont annoncées en INFO avec
        des titres ===. La reprise annonce les lights déjà calibrées ; elle
        ne prétend pas réutiliser séparément un master flat. Les détails de
        préparation et les caractéristiques sont en DEBUG. Le mode de flats
        doit correspondre aux sorties en cache avant leur réutilisation.

        Parameters
        ----------
        group_key : str
            Identifiant du groupe de calibration dans la sous-session.
        light_infos : list[FitsInfo]
            Métadonnées des lights compatibles, sans modification des sources.
        stack_params : dict[str, ConfigValue]
            Réglages du stacking ; Drizzle détermine ici la conservation du CFA.

        Returns
        -------
        bool
            Succès du calcul ou de la reprise, sans exécuter de stack de groupe.
            En simulation, les opérations sont seulement annoncées.
        """
        if not light_infos:
            logging.warning(f"Groupe vide: {group_key}")
            return False

        logging.debug(f"Traitement du groupe '{group_key}' ({len(light_infos)} images)")
        if not self.calibration_processor.use_dark:
            return self._calibrate_light_part(group_key, light_infos, None, stack_params)
        parts = self.plan_light_darks(group_key, light_infos)
        if not parts:
            logging.error(
                f"Impossible de traiter le groupe '{group_key}': aucun master dark correspondant"
            )
            return False
        # Tous les sous-groupes sont calibrés, même après un échec.
        results = [self._calibrate_light_part(key, infos, master, stack_params)
                   for key, infos, master in parts]
        return all(results)

    def _calibrate_light_part(
        self, group_key: str, light_infos: list[FitsInfo], master_dark_path: Path | None,
        stack_params: dict[str, ConfigValue],
    ) -> bool:
        """Calibre des lights avec un master dark déjà validé, ou reprend leurs sorties.

        ``group_key`` nomme la séquence et le dossier calibré, enregistré dans
        ``planned_calibrated_dirs``.
        """
        reference_light = light_infos[0]

        # Préparation optionnelle des flats pour ce groupe
        selected_flats, flat_level = (
            self._select_flats_for_light_group(reference_light)
            if self.calibration_processor.use_flat else ([], None)
        )
        if not self.calibration_processor.use_flat:
            logging.info("Flats désactivés : aucune recherche ni application pour ce groupe")
        if selected_flats:
            # Pour appliquer un seul dark de calibration flats, on garde un sous-ensemble
            # homogène en temps de pose (groupe majoritaire).
            flats_by_exptime: dict[float, list[FitsInfo]] = {}
            for flat_info in selected_flats:
                exp_key = round(flat_info.exptime(), 6)
                flats_by_exptime.setdefault(exp_key, []).append(flat_info)

            if len(flats_by_exptime) > 1:
                best_exp_key, best_group = max(
                    flats_by_exptime.items(), key=lambda item: len(item[1])
                )
                ignored_count = len(selected_flats) - len(best_group)
                logging.warning(
                    f"Plusieurs temps de pose de flats détectés pour le groupe '{group_key}'. "
                    f"Utilisation de EXPTIME={best_exp_key}s ({len(best_group)} flats), "
                    f"{ignored_count} flat(s) ignoré(s)."
                )
                selected_flats = best_group

        # Le master flat est rangé au niveau de ses flats, sous une clé sans
        # température : les sessions qui partagent ces flats le réutilisent.
        flat_level = flat_level or self.session_flat_level
        flat_key = (selected_flats[0].group_key(with_temperature=False)
                    if selected_flats else group_key)
        flat_name = flat_key.replace(".", "_")  # sans point pris pour une extension
        flat_sequence_name = f"flat_{flat_name}"
        master_flat_output_base = str(flat_level.master_dir / f"master_flat_{flat_name}")

        # Préparer les chemins de fichiers
        light_files = [Path(info.filepath) for info in light_infos]

        # Nom de la séquence basé sur le group_key
        sequence_name = f"light_{group_key}"

        # Nom de base du fichier de sortie basé sur le nom de session
        session_basename = self.session_dir.name
        calibrated_output_dir = (
            self.output_dir / f"{session_basename}_{group_key}_calibrated"
        )
        self.planned_calibrated_dirs.add(calibrated_output_dir)

        # Les groupes calibrés sont exportés sans stack intermédiaire ;
        # le stacking final se fera sur l'ensemble des FITS calibrés dans ce dossier.
        existing_outputs = SequenceCalibrationProcessor.list_calibrated_outputs(
            calibrated_output_dir
        )
        existing_output = existing_outputs[0] if existing_outputs else None

        needs_native_cfa = False
        if existing_output and keeps_cfa(stack_params):
            try:
                source_header = fits.getheader(light_files[0])
                cached_header = fits.getheader(existing_output)
                needs_native_cfa = (
                    source_header.get("NAXIS") == 2
                    and source_header.get("BAYERPAT", "").strip()
                    in {"RGGB", "BGGR", "GRBG", "GBRG"}
                    and cached_header.get("NAXIS") == 3
                )
            except (OSError, ValueError):
                logging.warning(
                    "Impossible de vérifier le CFA des calibrations existantes"
                )
        if needs_native_cfa:
            logging.info(
                "Recalibration nécessaire pour préserver le CFA natif (Drizzle ou extraction R/GB)"
            )

        # Dark des flats déterminé avant la décision de réutilisation : il fait
        # partie de l'empreinte des sources. Son absence est traitée plus bas.
        flat_dark_path = None
        if selected_flats and self.calibration_processor.use_dark:
            # Un seul darkflat pour tous les flats, à partir du niveau qui les
            # fournit : il doit convenir à chacun d'eux, sans scission.
            flat_dark_path = self.find_matching_master_dark(
                selected_flats[0], levels=flat_level.dark_levels,
                temperatures=[info.temperature() for info in selected_flats])
        # Sans darkflat compatible, un master bias calibre les flats.
        flat_bias_path = None
        if selected_flats and self.calibration_processor.use_dark and not flat_dark_path:
            flat_bias_path = self.find_matching_master_bias(
                selected_flats[0], levels=flat_level.bias_levels)
            if flat_bias_path:
                logging.info("Aucun darkflat compatible : flats calibrés par le master bias %s",
                             flat_bias_path)
        sources = SequenceCalibrationProcessor.calibration_sources(
            master_dark_path, [Path(info.filepath) for info in selected_flats],
            flat_dark_path, flat_bias_path,
        )
        flat_cache_matches = self.calibration_processor.flat_cache_matches(
            calibrated_output_dir
        )
        sources_match = SequenceCalibrationProcessor.sources_match(
            calibrated_output_dir, sources)
        # Une calibration interrompue laisse moins de FITS que de lights : elle
        # n'est pas réutilisée partiellement.
        complete_output = len(existing_outputs) == len(light_infos)
        if existing_output and not flat_cache_matches:
            logging.info("Recalibration nécessaire : changement du mode d'utilisation des flats")
        elif existing_output and not sources_match:
            logging.info(
                "Recalibration nécessaire : darks ou flats différents de la calibration "
                "précédente, ou non enregistrés")
        elif existing_output and not complete_output:
            logging.info(
                "Recalibration nécessaire : %d FITS calibrés pour %d lights",
                len(existing_outputs), len(light_infos))
        if (
            existing_output and not self.force_reprocess and not needs_native_cfa
            and flat_cache_matches and sources_match and complete_output
        ):
            logging.info(
                "%s=== Réutilisation des lights déjà calibrées : groupe %s ===",
                "[DRY-RUN] " if self.dry_run else "", group_key,
            )
            if not self.dry_run and not any(
                (calibrated_output_dir / name).exists()
                for name in (f"pp_{sequence_name}_.seq", f"pp_{sequence_name}.seq")
            ):
                SequenceCalibrationProcessor.save_calibrated_sequence(
                    sequence_name, calibrated_output_dir
                )
            logging.info("Résultats calibrés disponibles : %s", calibrated_output_dir)
            # Toutes les poses calibrées rejoignent le stack, comme après calibration.
            self.output_files.extend(existing_outputs)
            self.session_stats["kept_for_stacking"] += len(light_infos)
            return True

        # Créer le répertoire de sortie si nécessaire
        if not self.dry_run:
            self.output_dir.mkdir(parents=True, exist_ok=True)

        if self.force_reprocess and calibrated_output_dir.exists() and not self.dry_run:
            try:
                shutil.rmtree(calibrated_output_dir)
                logging.debug(
                    f"Répertoire calibré existant supprimé (mode --force): {calibrated_output_dir}"
                )
            except Exception as exc:
                logging.warning(
                    f"Impossible de nettoyer le répertoire calibré {calibrated_output_dir}: {exc}"
                )

        masters: list[str] = []
        if master_dark_path:
            masters.append("master dark")
        if selected_flats:
            masters.append("master flat")
        calibration_description = (
            "avec " + " + ".join(masters)
            if masters else "sans master dark ni master flat"
        )
        calibration_stage = (
            f"=== Calibration des lights {calibration_description} : "
            f"{len(light_files)} images — groupe {group_key} ==="
        )

        if selected_flats and self.calibration_processor.use_dark:
            if not flat_dark_path and not flat_bias_path and not self.dry_run:
                self.session_stats["rejected_processing_failure"] += len(light_infos)
                logging.info(
                    "=== Création du master flat : %d flats — groupe %s ===",
                    len(selected_flats), group_key,
                )
                logging.error(
                    f"Impossible de traiter le groupe '{group_key}': "
                    "aucun master dark ni master bias adapté pour calibrer les flats"
                )
                # Ses anciennes sorties, calibrées avec un darkflat devenu
                # absent, ne sont plus empilables : elles sont écartées.
                self.planned_calibrated_dirs.discard(calibrated_output_dir)
                return False

        calibration_processor = self.calibration_processor
        try:
            report = calibration_processor.post_process(
                light_files[0],
                calibrated_output_dir,
                args=argparse.Namespace(
                    sequence_name=sequence_name,
                    group_key=group_key,
                    light_files=light_files,
                    master_dark_path=(
                        str(master_dark_path) if master_dark_path else None
                    ),
                    flat_sequence_name=flat_sequence_name,
                    flat_files=[Path(info.filepath) for info in selected_flats],
                    flat_dark_path=(
                        str(flat_dark_path) if flat_dark_path else None
                    ),
                    flat_bias_path=(
                        str(flat_bias_path) if flat_bias_path else None
                    ),
                    master_flat_output_base=master_flat_output_base,
                    master_flat_work_dir=flat_level.work_dir,
                    force_master_flat=self.force_reprocess,
                    rebuilt_master_flats=self.rebuilt_master_flats,
                    calibration_stage=calibration_stage,
                    stack_params=stack_params,
                    dry_run=self.dry_run,
                ),
            )
        except Exception as error:
            if self.dry_run:
                logging.warning(
                    "[DRY-RUN] Impossible de générer le script Siril: %s", error
                )
                return True
            self.session_stats["rejected_processing_failure"] += len(light_infos)
            logging.error("Erreur lors du traitement du groupe '%s': %s", group_key, error)
            return False

        if self.dry_run:
            return True

        output_paths = report.get("outputs")
        if not isinstance(output_paths, list) or not all(
            isinstance(path, str) for path in output_paths
        ):
            self.session_stats["rejected_processing_failure"] += len(light_infos)
            logging.error("Rapport de calibration invalide pour le groupe '%s'", group_key)
            return False
        self.output_files.extend(Path(path) for path in output_paths)
        self.session_stats["kept_for_stacking"] += len(light_infos)
        return True

    def process_session(self, stack_params: dict) -> bool:
        """
        Traite toute la session: détecte les lights, les groupe et les traite.

        Args:
            stack_params: Paramètres de stacking

        Returns:
            True si tout s'est bien passé, False sinon
        """
        logging.debug(f"Début du traitement de la session: {self.session_dir}")

        # 1. Trouver tous les fichiers light
        self._init_session_stats()
        light_files = self.find_light_files()
        self.session_stats["lights_total"] = len(light_files)
        self._collect_wcs_stats(light_files)
        if not light_files:
            logging.error("Aucun fichier light trouvé")
            return False

        # 2. Compiler les bias puis les darks bruts de la session en masters :
        # le contrôle des darks retire la médiane du bias.
        self.build_session_master_bias()
        self.build_session_master_darks()

        # 3. Analyser et grouper les caractéristiques
        light_groups = self.analyze_light_characteristics(light_files)
        if not light_groups:
            logging.error("Aucun groupe de lights valide trouvé")
            return False

        # 4. Traiter chaque groupe
        success_count = 0
        total_groups = len(light_groups)
        self.session_stats["groups_total"] = total_groups

        unexpected_error = False
        for group_key, light_infos in light_groups.items():
            try:
                if self.process_light_group(group_key, light_infos, stack_params):
                    success_count += 1
                    self.session_stats["groups_success"] += 1
                    logging.debug(f"Groupe '{group_key}' traité avec succès")
                else:
                    logging.error(f"Échec du traitement du groupe '{group_key}'")
            except Exception as e:
                unexpected_error = True
                self.session_stats["rejected_processing_failure"] += len(light_infos)
                logging.error(f"Erreur lors du traitement du groupe '{group_key}': {e}")
        # Après une erreur imprévue, le plan est incomplet : rien n'est écarté.
        if not unexpected_error:
            self.set_aside_unplanned_calibrated_dirs()

        # 5. Résumé final
        logging.info(
            f"Traitement terminé: {success_count}/{total_groups} groupes traités avec succès"
        )

        if success_count == total_groups:
            return True
        elif success_count > 0:
            logging.warning(
                f"Traitement partiel: {success_count}/{total_groups} groupes réussis"
            )
            return True
        else:
            logging.error("Aucun groupe n'a pu être traité")
            return False

    def get_output_files(self) -> list[Path]:
        """
        Récupère la liste des fichiers de sortie créés pendant le traitement.

        Returns:
            Liste des chemins vers les fichiers de sortie créés ou utilisés
        """
        return self.output_files.copy()  # Copie pour éviter les modifications externes

    def _materialize_calibrated_outputs(self, calibrated_output_dir: Path) -> None:
        """Remplace les liens symboliques exportés par de vrais fichiers FITS persistants."""
        if not calibrated_output_dir.exists():
            return

        candidates = SequenceCalibrationProcessor.list_calibrated_outputs(
            calibrated_output_dir
        )
        converted_count = 0

        for output_file in candidates:
            if not output_file.is_symlink():
                continue

            try:
                target = output_file.resolve(strict=True)
                temp_copy = output_file.with_name(
                    f"{output_file.name}.tmp_materialized"
                )
                if temp_copy.exists():
                    temp_copy.unlink()

                shutil.copy2(target, temp_copy)
                output_file.unlink()
                temp_copy.rename(output_file)
                converted_count += 1
            except Exception as exc:
                logging.warning(
                    "Impossible de figer la sortie calibrée %s (lien symbolique): %s",
                    output_file,
                    exc,
                )

        if converted_count > 0:
            logging.info(
                "Sorties calibrées figées en fichiers réels: %d dans %s",
                converted_count,
                calibrated_output_dir,
            )

    def get_session_stats(self) -> dict[str, object]:
        """Retourne une copie des statistiques de session."""
        return dict(self.session_stats)
