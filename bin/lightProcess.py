#!/bin/env python3
"""
Script pour traiter automatiquement les images light avec option de mosaïque.

Ce script :
1. Valide un répertoire d'objet unique : <objet>/<session>/light, ou avec
   --mosaic <objet>/<panneau>/<session>/light ; flat/ par session, dark/
   admis à chaque niveau (darks bruts compilés en master darks)
2. Détecte automatiquement les caractéristiques des images light
3. Trouve le master dark du niveau le plus proche (session, panneau, objet),
   sinon dans la librairie
4. Calibre chaque session, puis empile toutes les sessions d'un panneau
5. Optionnellement, assemble les panneaux en mosaïque
6. Avec --postprocess, traite les stacks finaux ou la mosaïque avec la même
   classe, les mêmes paramètres et les mêmes exports que postProcess.py.

Usage:
    python lightProcess.py <répertoire_objet> [options]
    python lightProcess.py <répertoire_objet> --mosaic [options]

Exemples:
    # Champ simple : M31/<session>/light
    python lightProcess.py /path/to/M31 --dark-lib /path/to/dark_library

    # Traitement sans utiliser de master dark
    python lightProcess.py /path/to/M31 --no-dark

    # Mosaïque : M31/<panneau>/<session>/light
    python lightProcess.py /path/to/M31 --mosaic

    # Nom de sortie distinct du répertoire d'entrée
    python lightProcess.py /path/to/M31 --mosaic --output-name "M31_complete"
"""

from __future__ import annotations

import argparse
from contextlib import nullcontext
import logging
import os
import shutil
import sys
from pathlib import Path
from typing import TYPE_CHECKING

# Add the parent directory to the path to import the lib module
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from lib.acquisition_tree import (
    BIAS_PROCESS_DIR_NAME,
    DARK_PROCESS_DIR_NAME,
    FLAT_PROCESS_DIR_NAME,
    MASTER_BIAS_DIR_NAME,
    MASTER_DARK_DIR_NAME,
    MASTER_FLAT_DIR_NAME,
)
from lib.output_layout import OutputLayout
from lib.config import Config
from lib.completion_sound import CompletionSound
from lib.gpu_lease import GpuLease
from lib.power_guard import PowerGuard
from lib.logging_utils import (
    add_session_file_logging,
    log_section,
    remove_session_file_logging,
    setup_logging,
    track_steps,
)

if TYPE_CHECKING:
    from lib.acquisition_tree import AcquisitionTree
    from lib.mosaic import Mosaic


class HelpFormatter(
    argparse.ArgumentDefaultsHelpFormatter, argparse.RawDescriptionHelpFormatter
):
    """Formatter d'aide qui conserve les sauts de ligne et affiche les valeurs par défaut."""


def normalize_work_base(work_dir: Path) -> Path:
    """Homogénéise la racine de travail en supprimant un suffixe 'process'."""
    work_dir = Path(work_dir)
    if work_dir.name == "process":
        return work_dir.parent
    return work_dir


def _dir_last_modified(path: Path) -> float:
    """Retourne la date de dernière modification max d'un dossier (récursif)."""
    if not path.exists():
        return 0.0

    latest = path.stat().st_mtime
    if path.is_dir():
        for child in path.rglob("*"):
            try:
                child_mtime = child.stat().st_mtime
            except OSError:
                continue
            if child_mtime > latest:
                latest = child_mtime
    return latest


def should_rebuild_stack(combined_output: Path, calibrated_dirs: list[Path]) -> bool:
    """Décide si le stack final doit être reconstruit selon les dates de modif."""
    if not combined_output.exists():
        return True

    combined_mtime = combined_output.stat().st_mtime
    latest_input = 0.0
    for directory in calibrated_dirs:
        latest_input = max(latest_input, _dir_last_modified(directory))

    return latest_input > combined_mtime


def _build_level_masters(
    raw_dir: Path | None, master_dir: Path, work_dir: Path, args: argparse.Namespace,
    bias: bool = False, bias_levels: list[Path] | None = None,
) -> Path | None:
    """Compile les darks (ou bias) bruts d'un niveau (objet ou panneau) en masters.

    Parameters
    ----------
    raw_dir : Path or None
        Dossier de darks (ou de bias) du niveau ; None si le niveau n'en a pas.
    master_dir : Path
        Dossier ``master_dark`` (ou ``master_bias``) du niveau dans
        l'arborescence de sortie.
    work_dir : Path
        Dossier ``dark_process`` (ou ``bias_process``) du niveau dans
        l'arborescence de travail : journal ``master_dark.log`` (ou
        ``master_bias.log``) et journaux Siril de chaque empilement.
    args : argparse.Namespace
        Options résolues : ``no_dark``, ``dry_run``, ``force_reprocess``,
        ``temperature_precision``.
    bias : bool, optional
        Compiler des bias, utilisés pour calibrer les flats sans darkflat.
    bias_levels : list of Path, optional
        Master bias du niveau vers la racine, déjà construits : leur médiane
        est retirée du contrôle de médiane des darks.

    Returns
    -------
    Path or None
        ``master_dir`` à consulter pour les sessions de ce niveau, ou None
        sans darks bruts ou avec --no-dark. En simulation, il est retourné
        sans être construit.

    Raises
    ------
    RuntimeError
        Si un empilement Siril échoue.
    """
    if raw_dir is None or args.no_dark:
        return None
    from lib.darkprocess import BiasLib, DarkLib

    label = "bias" if bias else "darks"
    if args.dry_run:
        logging.info("[DRY-RUN] Master %s prévus depuis %s vers %s", label, raw_dir, master_dir)
        return master_dir
    if bias:
        library = BiasLib(force_recalc=args.force_reprocess, library_path=master_dir,
                          work_dir=work_dir, temperature_precision=args.temperature_precision)
    else:
        library = DarkLib(force_recalc=args.force_reprocess, library_path=master_dir,
                          work_dir=work_dir, temperature_precision=args.temperature_precision,
                          bias_levels=bias_levels or ())
    masters = library.build_level_masters(raw_dir)
    logging.info("Master %s de niveau %s : %d", label, master_dir, len(masters))
    return master_dir


def _resume_mode(args: argparse.Namespace) -> bool:
    """Vrai pour une reprise du post-traitement sans calibration ni empilement."""
    return any(getattr(args, name, False)
               for name in ("autoghs_only", "color_only", "restoration_only"))


def main() -> int:
    """Traite les sessions, les stacks et les étapes finales demandées.

    Retourne 0 si les étapes requises réussissent, 1 sinon. --postprocess
    exécute le processeur commun sur les produits finaux après l’assemblage
    éventuel ; --dry-run annonce ces calculs sans les lancer.
    Une protection énergétique unique couvre tous les calculs et exports,
    sans activation en simulation, et est libérée même en cas d’exception.
    """
    if "--list-filters" in sys.argv[1:]:
        # Option autonome : ni répertoire d'entrée, ni traitement (SPEC-FIL-005).
        from lib.multiband_filters import FilterCatalog, FilterCatalogError
        try:
            print(FilterCatalog.load().describe())
        except FilterCatalogError as error:
            print(f"Catalogue des filtres invalide : {error}", file=sys.stderr)
            return 1
        return 0
    config = Config.from_command_line()

    siril_pipeline_epilog = """
Flux de traitement attendu:
    0) On valide toute l'arborescence d'entree avant calcul, puis on compile les
       darks bruts de l'objet et de chaque panneau en master darks.
    1) Pour chaque sous-session, on trouve les lights et les flats disponibles,
       et on compile ses darks bruts eventuels en master darks.
    2) Si des flats existent et sont actifs (sans --no-flat), on les calibre avec un master dark pour creer
       un master flat de cette sous-session.
    3) On calibre ensuite les lights de cette sous-session avec le master dark et le master flat.
    4) On exporte la sequence calibree sous forme de FITS, sans stack intermediaire.
    5) Une fois toutes les sous-sessions traitees, on reconstruit la sequence finale sur l'ensemble
       des FITS calibres et on effectue un stack par panneau, meme avec une seule sous-session.
    6) Avec --mosaic, on assemble uniquement ces stacks de panneaux.
    7) Avec --postprocess, on traite chaque stack final, ou uniquement la mosaique
       si elle est demandee, avec les memes options que postProcess.py.

Exemple de pipeline Siril par sous-session:
    1) convert <sequence_name> -out=<work_dir>/process
    2) (si flats disponibles) creation d'un master flat:
        convert <flat_sequence_name> -out=<work_dir>/flat_process
        calibrate <flat_sequence_name> -dark=<master_dark_pour_flat> -cc=dark -cfa
        stack pp_<flat_sequence_name> median -norm=mul -out=<master_flat>
    3) calibrate <sequence_name> -dark=<master_dark> -flat=<master_flat> -cc=dark -cfa -equalize_cfa
       Ajouter -debayer en mode drizzle=off ; conserver le CFA en auto/force.
    4) copie Python de process/pp_<sequence_name>_*.fit(s) vers
       <output_dir>/<objet>/01_calibration/[<panneau>/]01_session/<sous-session>/..._calibrated

Stack final sur l'ensemble des sorties calibrees d'une session:
    1) 02_registration : sequence stack_ par liens vers les FITS calibres, sans convert
    2) seqfindstar stack_
       register stack_ -2pass -transf=<align_transform>
    3) 03_quality : selection des poses et ponderations
    4) 04_drizzle : analyse Drizzle (SKIPPED.txt s'il n'est pas retenu)
    5) 05_stacking : hors Drizzle, dematricage CFA et realignements
       seqplatesolve <sequence> -force -nocache -order=3 -disto=<fichier> si active,
       sinon ou en cas d'echec alignement par etoiles
       seqapplyreg <sequence> -filter-included -framing=min (-drizzle si pertinent)
       stack <alignee> <method/rejection> ... -output_norm -out=<sortie>
       Recadrage a la zone couverte, puis resolution astrometrique du stack.
       Ces etapes sont sous 01_calibration/[<panneau>/], a cote de 01_session.
       Toutes les methodes utilisent seqapplyreg -filter-included -framing=min
       pour recadrer les poses selectionnees sur leur champ commun avant le stack.

Sorties:
    - Des FITS calibres par sous-session
    - 01_calibration : sous-sessions et stacks ; un dossier par panneau en mosaique ;
      master_dark/ a chaque niveau dote de darks bruts
    - 02_mosaic/image.fits : assemblage ou copie du stack si champ simple
    - 03_photometrie, 04_aberration_remover, 05_restoration, 06_autoghs, 07_color :
      traitements et rapports
    - Syntheses JSON/TXT dans leurs etapes ; resultat final <objet>.fits a la racine
    - Toujours un seul repertoire d'entree, celui de l'objet

Traitement Siril de mosaique (si --mosaic):
    1) convert mosaic_ -out=<mosaic_output_dir>
    2) seqplatesolve mosaic_ -force -nocache -disto=ps_distortion
    3) seqapplyreg mosaic_ -framing=max
    4) stack r_mosaic_ rej 3 3 -norm=addscale -output_norm -rgb_equal -maximize -overlap_norm -feather=5 -out=<objet>_mosaic
"""

    parser = argparse.ArgumentParser(
        description="Traitement automatique des images light avec prétraitement et stacking",
        formatter_class=HelpFormatter,
        epilog=siril_pipeline_epilog,
    )

    from lib.lightprocessor import LightProcessor
    from lib.light_stacking import SessionStackingProcessor
    from lib.postprocess import PostProcessingProcessor
    from lib.siril import Siril

    config.register(LightProcessor, parser)
    config.register(Siril, parser)

    # Arguments pour la mosaïque
    parser.add_argument(
        "--mosaic",
        dest="create_mosaic",
        action="store_true",
        help="Créer une mosaïque après traitement de toutes les sessions",
    )

    from lib.mosaic import Mosaic

    config.register(Mosaic, parser)
    config.register(PostProcessingProcessor, parser)
    config.register(CompletionSound, parser)

    config.add_arguments(parser)

    parser.add_argument(
        "-l",
        "--log-level",
        dest="log_level",
        choices=["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"],
        default="INFO",
        help="Niveau de journalisation. (Défaut: 'INFO')",
    )

    parser.add_argument(
        "-D",
        "--dry-run",
        dest="dry_run",
        action="store_true",
        help="Simule le traitement sans l'exécuter réellement",
    )

    args = config.parse_args(parser)

    from lib.drizzle import validate_settings

    try:
        validate_settings(
            {
                key: getattr(args, key)
                for key in SessionStackingProcessor.CONFIG_DEFAULTS
                if key.startswith("drizzle")
            }
        )
    except ValueError as exc:
        parser.error(str(exc))

    if args.no_fwhm_reject:
        args.fwhm_reject_percent = 0.0
    try:
        # Avant toute purge ou création d'arborescence : un rejet que Siril
        # refuserait arrête le lancement sans rien modifier.
        SessionStackingProcessor.stack_parameters(args)
    except ValueError as exc:
        parser.error(str(exc))
    config.capture_args(args)
    config.bind_parameters(args)
    mosaic_processor = Mosaic()

    # Configuration du logging
    setup_logging(args.log_level)
    logging.info(f"Log level set to {args.log_level}")
    logging.info(
        "Post-traitement final : %s",
        "activé" if args.enable_postprocess else "désactivé",
    )

    # Sauvegarde de la configuration si demandé
    if args.save_config:
        if args.enable_postprocess or _resume_mode(args):
            try:
                PostProcessingProcessor.prepare_config_save(args)
            except (OSError, ValueError, RuntimeError) as error:
                logging.error("Préparation du post-traitement impossible: %s", error)
                return 1
        if not config.save_requested(args):
            return 1
        # La découverte de StarNet peut compléter les arguments sauvegardés.
        config.bind_parameters(args)

    # Le bilan des durées est écrit même si le traitement échoue.
    with (nullcontext() if args.dry_run else PowerGuard()), \
            (nullcontext() if args.dry_run else GpuLease()), \
            (nullcontext() if args.dry_run else track_steps()):
        status = _process_sessions(args, config, mosaic_processor)
    if status == 0 and not args.dry_run:
        CompletionSound().play(args)
    return status


def _process_sessions(
    args: argparse.Namespace, config: Config, mosaic_processor: Mosaic,
) -> int:
    """Exécute le parcours CLI sous la protection détenue par main.

    Reçoit les paramètres déjà résolus et liés. Couvre les sous-sessions,
    stacks, mosaïque et post-traitements jusqu’aux exports et au bilan final.
    Retourne 0 si toutes les opérations requises réussissent, 1 sinon.
    Les exceptions non traitées remontent vers main et libèrent son contexte.
    """

    # Définition des répertoires par défaut
    if not args.output_dir:
        args.output_dir = config.get("output_dir")

    if not args.work_dir:
        args.work_dir = config.get("work_dir")

    output_base_dir = Path(args.output_dir)
    work_base_dir = normalize_work_base(Path(args.work_dir))
    if work_base_dir != Path(args.work_dir):
        logging.info(
            f"Répertoire de travail normalisé: {args.work_dir} -> {work_base_dir}"
        )

    # Validation de toute l'arborescence d'entrée avant tout calcul.
    from lib.acquisition_tree import AcquisitionTree

    try:
        tree = AcquisitionTree.discover(args.input_dir, args.create_mosaic)
    except ValueError as error:
        logging.error("%s", error)
        return 1
    # Filtre de chaque session, résolu et validé avant tout calcul (SPEC-002).
    from lib.multiband_filters import FilterCatalog, group_sessions, resolve_filters
    try:
        session_filters = resolve_filters(
            [(panel.path, panel.sessions) for panel in tree.panels], tree.root,
            FilterCatalog.load(), getattr(args, "filter_name", None))
    except ValueError as error:
        logging.error("%s", error)
        return 1
    for session, resolved in session_filters.items():
        if resolved is None:
            continue
        profile = resolved.profile
        logging.info(
            "Filtre de %s : %s (%s) ; profil %s ; stratégie %s%s",
            session, resolved.filter.id, resolved.source, profile.id,
            profile.effective_strategy,
            "" if profile.enabled else " (profil non activé : RGB historique)")
        if profile.limitations:
            logging.info("Limitations du profil %s : %s", profile.id, profile.limitations)
    groups = group_sessions(tree.sessions, session_filters)
    if len(groups) == 1:
        args.session_filters = session_filters
        return _process_tree(args, config, mosaic_processor, tree, output_base_dir,
                             work_base_dir)
    # SPEC-FIL-008 : un filtre par stack ; chaque groupe est un objet de sortie distinct.
    logging.info(
        "Sessions de %d filtres différents : empilements et sorties séparés (%s)",
        len(groups), ", ".join(group.suffix for group in groups))
    statuses = []
    for group in groups:
        log_section(f"Groupe de filtre {group.suffix} : {len(group.sessions)} session(s)")
        group_args = argparse.Namespace(**vars(args))
        group_args.session_filters = {
            session: session_filters[session] for session in group.sessions}
        statuses.append(_process_tree(
            group_args, config, mosaic_processor, tree.restricted(group.sessions),
            output_base_dir, work_base_dir, suffix=group.suffix))
    return max(statuses)


def _process_tree(
    args: argparse.Namespace, config: Config, mosaic_processor: Mosaic,
    tree: AcquisitionTree, output_base_dir: Path, work_base_dir: Path,
    suffix: str | None = None,
) -> int:
    """Traite les sessions d'une arborescence validée jusqu'au rendu final.

    ``tree`` peut être restreint aux sessions d'un même filtre ; ``suffix``
    (identifiant du filtre ou ``sans-filtre``) est alors ajouté au nom de sortie
    de l'objet, pour que chaque filtre ait ses stacks et son rendu. Retourne
    0 si toutes les opérations requises réussissent, 1 sinon.
    """
    from lib.lightprocessor import FlatLevel, LightProcessor
    from lib.light_stacking import SessionStackingProcessor
    from lib.postprocess import PostProcessingProcessor
    from lib.siril import Siril

    if args.create_mosaic and len(tree.panels) < 2:
        logging.error(
            "Mosaïque impossible pour le groupe de filtre %s : %d panneau(x) seulement",
            suffix, len(tree.panels))
        return 1
    input_roots = [panel.path for panel in tree.panels]
    # Le répertoire d'entrée nomme la sortie, sauf nom court explicite.
    object_name = (tree.root.name if args.output_name is None
                   else args.output_name)
    if suffix is not None:
        object_name = f"{object_name}_{suffix}"
    if object_name in ("", ".", "..") or any(c in object_name for c in '/\\\n\r\x00"'):
        logging.error("Nom de sortie incompatible avec un nom de répertoire : %r", object_name)
        return 1
    args.mosaic_name = object_name if args.create_mosaic else None
    layout = OutputLayout((output_base_dir if output_base_dir.name == object_name else output_base_dir / object_name).resolve())
    work_layout = OutputLayout((work_base_dir if work_base_dir.name == object_name else work_base_dir / object_name).resolve())
    args.mosaic_directory = layout.mosaic
    logging.info('Répertoire de sortie de l’objet : %s', layout.root)

    if _resume_mode(args):
        from lib.postprocess_resume import PostProcessResume

        try:
            images = PostProcessResume.final_images(
                layout.root, work_layout.root, input_roots,
                args.mosaic_name if args.create_mosaic else None,
            )
            # Vérifier toutes les reprises avant de modifier un seul résultat.
            for image in images:
                if getattr(args, "color_only", False):
                    PostProcessResume.load_color(image, PostProcessingProcessor.report_path_for(image))
                elif getattr(args, "restoration_only", False):
                    PostProcessResume.load_restoration(
                        image, PostProcessingProcessor.report_path_for(image))
                else:
                    PostProcessResume.load(image, PostProcessingProcessor.report_path_for(image))
            for image in images:
                logging.info("%s : %s", "Reprise à partir de la restauration"
                             if getattr(args, "restoration_only", False)
                             else "Reprise du rendu final uniquement", image)
                if not args.dry_run:
                    treatment = PostProcessingProcessor()
                    treatment.post_process(image, treatment.report_path_for(image))
            return 0
        except (OSError, ValueError, KeyError, RuntimeError) as error:
            logging.error("Reprise du rendu impossible : %s", error)
            return 1

    session_dirs = list(tree.sessions)
    for panel in tree.panels:
        logging.info("Panneau %s : %d session(s)", panel.path, len(panel.sessions))
    logging.info(
        f"Validation réussie pour {len(session_dirs)} répertoires de sous-session"
    )

    if args.purge_target:
        source_roots = [root.resolve() for root in (tree.root, *input_roots)]
        for target in dict.fromkeys((layout.root, work_layout.root)):
            if any(root == target or root.is_relative_to(target) or target.is_relative_to(root)
                   for root in source_roots):
                logging.error('Refus de purger un répertoire contenant les données d’entrée : %s', target)
                return 1
            if target.exists() and not args.dry_run:
                shutil.rmtree(target)
                logging.info('Arborescence cible purgée : %s', target)
    if not args.dry_run:
        layout.create()

    if args.create_mosaic:
        logging.info(
            "Mosaïque demandée à partir des stacks des %d panneaux", len(input_roots)
        )

    # Configuration globale de Siril
    try:
        Siril.configure_defaults(siril_path=args.siril_path, siril_mode=args.siril_mode)
        logging.info(
            f"Configuration Siril validée: path={args.siril_path}, mode={args.siril_mode}"
        )
    except ValueError as e:
        logging.error(f"Erreur de configuration Siril: {e}")
        logging.error(
            "Vérifiez que Siril est installé et accessible avec les paramètres spécifiés"
        )
        return 1

    # Paramètres d'empilement, déjà validés par main avant toute purge.
    stack_params = SessionStackingProcessor.stack_parameters(args)
    # Filtre commun au groupe (SPEC-002) : il décide de l'extraction R/GB et
    # entre dans l'empreinte du stack ; sans filtre, réglages inchangés.
    from lib.multiband_filters import STACK_SETTING_KEY, stack_setting
    group_filters = {resolved.filter.id if resolved else None: resolved
                     for resolved in getattr(args, "session_filters", {}).values()}
    if len(group_filters) > 1:
        raise ValueError("Un groupe de traitement mélange plusieurs filtres")
    setting = stack_setting(next(iter(group_filters.values()), None))
    if setting is not None:
        stack_params[STACK_SETTING_KEY] = setting

    if args.no_dark:
        logging.warning("Mode sans dark activé: la soustraction de dark sera ignorée")

    # LightProcessor traite chaque session fournie, ses sous-sessions et leur stack.
    total_sessions = len(session_dirs)
    successful_sessions = 0
    failed_sessions = []
    session_stack_outputs = {}
    target_wcs_totals = {}

    try:
        calibration_dirs = layout.calibration_plan(input_roots, args.create_mosaic)
    except (OSError, ValueError) as error:
        logging.error('Plan des calibrations invalide : %s', error)
        return 1
    calibration_results = []
    rebuilt_master_flats: set[str] = set()
    try:
        # Bias d'abord : le contrôle des darks retire leur médiane.
        root_bias = _build_level_masters(
            tree.bias_dir, layout.calibration / MASTER_BIAS_DIR_NAME,
            work_layout.calibration / BIAS_PROCESS_DIR_NAME, args, bias=True)
        root_masters = _build_level_masters(
            tree.dark_dir, layout.master_darks,
            work_layout.calibration / DARK_PROCESS_DIR_NAME, args,
            bias_levels=[root_bias] if root_bias else [])
    except (OSError, RuntimeError, ValueError) as error:
        logging.error("Master darks ou bias de %s impossibles : %s", tree.root, error)
        return 1
    for panel, calibration_dir in zip(tree.panels, calibration_dirs):
        root_dir = panel.path
        dark_levels = [root_masters] if root_masters else []
        bias_levels = [root_bias] if root_bias else []
        if args.create_mosaic:
            panel_level_work = work_layout.root / calibration_dir.relative_to(layout.root)
            try:
                panel_bias = _build_level_masters(
                    panel.bias_dir, calibration_dir / MASTER_BIAS_DIR_NAME,
                    panel_level_work / BIAS_PROCESS_DIR_NAME, args, bias=True)
                if panel_bias:
                    bias_levels.insert(0, panel_bias)
                panel_masters = _build_level_masters(
                    panel.dark_dir, calibration_dir / MASTER_DARK_DIR_NAME,
                    panel_level_work / DARK_PROCESS_DIR_NAME, args,
                    bias_levels=bias_levels)
            except (OSError, RuntimeError, ValueError) as error:
                logging.error("Master darks ou bias du panneau %s impossibles : %s",
                              root_dir, error)
                return 1
            if panel_masters:
                dark_levels.insert(0, panel_masters)
        # Flats des niveaux supérieurs, du plus proche au plus lointain ; leurs
        # master flats sont rangés au niveau, créés au premier besoin.
        panel_work = work_layout.root / calibration_dir.relative_to(layout.root)
        # Les darks et bias de ces flats se cherchent depuis leur niveau vers la racine.
        flat_levels = [
            FlatLevel(raw, output / MASTER_FLAT_DIR_NAME, work / FLAT_PROCESS_DIR_NAME,
                      tuple(darks), tuple(biases))
            for raw, output, work, darks, biases in (
                (panel.flat_dir, calibration_dir, panel_work, dark_levels, bias_levels),
                (tree.flat_dir, layout.calibration, work_layout.calibration,
                 [root_masters] if root_masters else [], [root_bias] if root_bias else []),
            )
            if raw is not None
        ]
        panel_args = argparse.Namespace(**vars(args))
        # Un seul ensemble par traitement : --force reconstruit chaque master
        # flat une fois, même partagé par plusieurs panneaux ou sessions.
        panel_args.rebuilt_master_flats = rebuilt_master_flats
        panel_args.calibration_output_dir = calibration_dir
        panel_args.calibration_work_dir = work_layout.root / calibration_dir.relative_to(layout.root)
        if not args.dry_run:
            layout.write_summary(calibration_dir / 'source.json', {'source': str(root_dir.resolve())})
        result = LightProcessor.process_target(
            session_dir=root_dir,
            output_base_dir=output_base_dir,
            work_base_dir=work_base_dir,
            args=panel_args,
            stack_params=stack_params,
            dark_levels=dark_levels,
            flat_levels=flat_levels,
            bias_levels=bias_levels,
            sessions=panel.sessions,
        )
        calibration_results.append(dict(
            source=str(root_dir.resolve()), directory=str(panel_args.calibration_output_dir),
            output_image=str(result.output_image) if result.output_image else None,
            subsessions=result.total_subsessions, successful_subsessions=result.successful_subsessions,
            failed_subsessions=[str(path) for path in result.failed_subsessions], wcs=result.wcs_stats,
        ))
        if not args.dry_run and args.create_mosaic:
            layout.write_summary(panel_args.calibration_output_dir / 'calibration.json',
                                 dict(calibration_results[-1], status=(
                                     'SUCCESS' if result.output_image and not result.failed_subsessions
                                     else 'INCOMPLETE')))
        successful_sessions += result.successful_subsessions
        failed_sessions.extend(result.failed_subsessions)
        stats = result.wcs_stats
        target_wcs_totals[root_dir] = {
            **stats,
            "sessions_total": result.total_subsessions,
            "sessions_success": result.successful_subsessions,
        }
        if result.output_image is not None:
            session_stack_outputs[root_dir] = result.output_image

    if not args.dry_run:
        layout.write_summary(layout.calibration / 'calibration.json', dict(
            status=('SUCCESS' if successful_sessions == total_sessions
                    and len(session_stack_outputs) == len(input_roots) else 'INCOMPLETE'),
            panels=calibration_results, calibrated_subsessions=successful_sessions,
            total_subsessions=total_sessions,
        ))

    # Résumé final
    log_section("RÉSUMÉ DU TRAITEMENT")
    logging.info(
        f"Sous-sessions calibrées avec succès: {successful_sessions}/{total_sessions}"
    )

    if target_wcs_totals:
        logging.info("RÉSUMÉ WCS PAR SESSION")
        for target_root in sorted(
            target_wcs_totals.keys(), key=lambda p: p.name.lower()
        ):
            stats = target_wcs_totals[target_root]
            lights_total = int(stats.get("lights_total", 0) or 0)
            wcs_present = int(stats.get("wcs_present", 0) or 0)
            wcs_missing = int(stats.get("wcs_missing", 0) or 0)
            wcs_unreadable = int(stats.get("wcs_unreadable", 0) or 0)
            sessions_total = int(stats.get("sessions_total", 0) or 0)
            sessions_success = int(stats.get("sessions_success", 0) or 0)

            present_pct = (
                (100.0 * wcs_present / lights_total) if lights_total > 0 else 0.0
            )
            logging.info(
                "Session %s | sous-sessions=%d/%d | lights=%d | WCS present=%d (%.1f%%), missing=%d, unreadable=%d",
                target_root.name,
                sessions_success,
                sessions_total,
                lights_total,
                wcs_present,
                present_pct,
                wcs_missing,
                wcs_unreadable,
            )

    if failed_sessions:
        logging.error(f"Sous-sessions échouées ({len(failed_sessions)}):")
        for failed_session in failed_sessions:
            logging.error(f"  - {failed_session}")

    logging.info(
        "Sessions empilées avec succès: %d/%d",
        len(session_stack_outputs),
        len(input_roots),
    )
    mosaic_success = not args.create_mosaic
    mosaic_result = None
    # La mosaïque reçoit exclusivement un résultat de stacking par session.
    if args.create_mosaic and args.dry_run and len(input_roots) >= 2:
        logging.info(
            "[DRY-RUN] Mosaïque prévue à partir des stacks des %d sessions",
            len(input_roots),
        )
        mosaic_success = True
    elif args.create_mosaic and len(session_stack_outputs) >= 2:
        log_section("CRÉATION DE LA MOSAÏQUE")

        try:
            successful_session_dirs = list(session_stack_outputs)
            all_output_files = list(session_stack_outputs.values())

            logging.info(
                f"Total des fichiers pour la mosaïque: {len(all_output_files)}"
            )
            for file in all_output_files:
                logging.info(f"  - {file}")

            mosaic_name = args.mosaic_name
            # Same processor contract as the other treatments: parsed options,
            # current image, complementary panels, and a separate JSON report.
            mosaic_args = argparse.Namespace(**vars(args))
            mosaic_args.mosaic_name = mosaic_name
            mosaic_args.mosaic_inputs = all_output_files[1:]
            mosaic_args.output_dir = layout.mosaic
            mosaic_args.work_dir = layout.mosaic
            mosaic_report = layout.mosaic / 'mosaic.json'
            mosaic_processor.set_from_args(mosaic_args)
            result = mosaic_processor.post_process(
                input_path=all_output_files[0],
                output_path=mosaic_report,
            )
            if result.get("error"):
                raise RuntimeError(result["error"])
            mosaic_result = result.get("output_image")
            if not mosaic_result or not Path(mosaic_result).is_file():
                raise RuntimeError(
                    "La mosaïque ne fournit pas de fichier output_image valide"
                )
            mosaic_result = layout.handoff(Path(mosaic_result))
            layout.write_summary(mosaic_report, dict(result, status='SUCCESS', assembled=True,
                                                     output_image=str(mosaic_result)))
            mosaic_success = True
            logging.info("🌟 Mosaïque créée avec succès: %s", mosaic_result)
            logging.info("Rapport de mosaïque: %s", mosaic_report)

        except Exception as e:
            logging.error(f"Erreur lors de la création de la mosaïque: {e}")
            if args.log_level == "DEBUG":
                import traceback

                traceback.print_exc()

    elif args.create_mosaic:
        logging.warning(
            "Mosaïque demandée mais moins de 2 résultats de stacking disponibles"
        )

    if not args.create_mosaic and not args.dry_run and session_stack_outputs:
        mosaic_result = layout.handoff(next(iter(session_stack_outputs.values())))
        layout.write_summary(layout.mosaic / 'mosaic.json', dict(
            status='COPIED', assembled=False,
            image_path=str(next(iter(session_stack_outputs.values()))), output_image=str(mosaic_result),
        ))

    postprocess_success = True
    if args.enable_postprocess:
        if args.dry_run:
            logging.info(
                "[DRY-RUN] Post-traitement prévu sur %s",
                "la mosaïque finale" if args.create_mosaic else "chaque stack final",
            )
        else:
            # L’assemblage utilise les panneaux linéaires. Le rendu s’applique
            # seulement au produit final, après la mosaïque si elle est demandée.
            if args.create_mosaic:
                final_images = (
                    [Path(mosaic_result)] if mosaic_success and mosaic_result else []
                )
            else:
                final_images = [Path(mosaic_result)] if mosaic_result else []
            postprocess_success = bool(final_images)
            for image in final_images:
                try:
                    treatment = PostProcessingProcessor()
                    report_path = treatment.report_path_for(image)
                    result = treatment.post_process(image, report_path)
                    output_image = result.get("output_image")
                    if (
                        result.get("error") or not output_image
                        or not Path(str(output_image)).is_file()
                    ):
                        raise RuntimeError(
                            "Le post-traitement ne fournit pas de sortie valide"
                        )
                    logging.info("Post-traitement terminé: %s", output_image)
                except Exception as error:
                    postprocess_success = False
                    logging.error(
                        "Échec du post-traitement de %s: %s", image, error,
                        exc_info=args.log_level == "DEBUG",
                    )

    if (args.enable_postprocess and not args.dry_run and postprocess_success
            and successful_sessions == total_sessions and mosaic_success
            and len(session_stack_outputs) == len(input_roots)):
        from lib.postprocess_resume import PostProcessResume

        PostProcessResume.save_final_images(
            layout.root, input_roots, args.create_mosaic, final_images,
        )

    if not args.dry_run:
        from lib.processing_html import ProcessingHtmlReport
        for report_root in dict.fromkeys((layout.root, work_layout.root)):
            if report_root.is_dir():
                ProcessingHtmlReport.publish(report_root)

    # Retour final
    if (
        successful_sessions == total_sessions
        and (args.dry_run or len(session_stack_outputs) == len(input_roots))
        and mosaic_success
        and postprocess_success
    ):
        if args.dry_run:
            logging.info("Simulation terminée avec succès")
        elif args.create_mosaic:
            logging.info(
                "🎉 Toutes les sessions traitées et mosaïque créée avec succès"
            )
        else:
            logging.info("🎉 Toutes les sessions ont été traitées avec succès")
        return 0
    elif successful_sessions > 0:
        logging.warning(
            f"⚠️  Traitement incomplet: {successful_sessions}/{total_sessions} sous-sessions calibrées, {len(session_stack_outputs)}/{len(input_roots)} sessions empilées"
        )
        return 1
    else:
        logging.error("💥 Aucune session n'a pu être traitée")
        return 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\n⚠️  Traitement interrompu par l'utilisateur.")
        print(
            "   Les fichiers temporaires peuvent être conservés dans le répertoire de travail."
        )
        sys.exit(1)
    except Exception as e:
        logging.error(f"Erreur inattendue: {e}")
        sys.exit(1)
