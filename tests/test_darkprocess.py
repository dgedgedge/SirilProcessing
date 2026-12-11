"""Priorité des paramètres de validation des darks, sans appel à Siril."""

import argparse
import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from lib.config import Config
from lib.darkprocess import DarkLib
from lib.lightprocessor import LightProcessor
from lib.light_stacking import SessionStackingProcessor


@pytest.mark.parametrize("treatment", [DarkLib, LightProcessor])
@pytest.mark.parametrize(
    ("saved", "arguments", "expected"),
    [
        ({}, [], 0.5),
        ({"temperature_precision": 0.2}, [], 0.2),
        ({"temperature_precision": 0.2}, ["--temperature-precision", "1"], 1.0),
    ],
)
def test_temperature_precision_precedence(
    tmp_path: Path,
    treatment: type[DarkLib] | type[LightProcessor],
    saved: dict[str, float],
    arguments: list[str],
    expected: float,
) -> None:
    """Aligner darks et lights à 0,5 °C sans remplacer les choix explicites."""
    path = tmp_path / "config.json"
    path.write_text(json.dumps(saved))
    config = Config(path)
    parser = argparse.ArgumentParser()
    config.register(treatment, parser)
    positional = [str(tmp_path)] if treatment is LightProcessor else []

    parsed = config.parse_args(parser, positional + arguments)
    assert parsed.temperature_precision == expected


@pytest.mark.parametrize(
    ("saved", "arguments", "expected"),
    [
        ({}, [], True),
        ({}, ["--no-validate-darks"], False),
        ({"validate_darks": False}, [], False),
        ({"validate_darks": False}, ["--validate-darks"], True),
        ({"validate_darks": True}, ["--no-validate-darks"], False),
    ],
)
def test_validation_precedence(
    tmp_path: Path, saved: dict[str, bool], arguments: list[str], expected: bool
) -> None:
    """Respecter CLI > JSON > validation active sans modifier le JSON."""
    path = tmp_path / "config.json"
    original = json.dumps(saved)
    path.write_text(original)
    config = Config(path)
    parser = argparse.ArgumentParser()
    config.register(DarkLib, parser)

    assert config.parse_args(parser, arguments).validate_darks is expected
    assert path.read_text() == original


def test_direct_group_processing_validates_by_default(tmp_path: Path) -> None:
    """Transmettre la validation par défaut même sans passer par le CLI."""
    darklib = DarkLib.__new__(DarkLib)
    darklib.work_dir = str(tmp_path)
    darklib.stack_and_save_master_dark = Mock()
    files = [Mock(), Mock()]

    darklib.process_all_groups({"group": files})

    assert darklib.stack_and_save_master_dark.call_args.args[-1] is True


@pytest.mark.parametrize('treatment', [DarkLib, SessionStackingProcessor])
def test_common_stacking_defaults_and_long_cli_name(
    tmp_path: Path, treatment: type[DarkLib] | type[SessionStackingProcessor],
) -> None:
    """Les deux scripts exposent winsorizedsigma/average et acceptent leur CLI."""
    config = Config(tmp_path / 'config.json')
    parser = argparse.ArgumentParser()
    config.register(treatment, parser)
    positional = [str(tmp_path)] if treatment is LightProcessor else []
    for flags in ([], ['--rejection-method', 'winsorizedsigma', '--stack-method', 'average']):
        args = config.parse_args(parser, positional + flags)
        assert args.rejection_method == 'winsorizedsigma'
        assert args.stack_method == 'average'


def _master(path: Path, offset: int | None) -> Path:
    """Écrit un master dark minimal, avec ``OFFSET`` facultatif."""
    from astropy.io import fits
    import numpy as np
    header = fits.Header({
        "DATE-OBS": "2026-01-04T08:09:49", "EXPTIME": 60.0, "CCD-TEMP": -8.0,
        "GAIN": 0, "IMAGETYP": "Dark Frame", "INSTRUME": "TestCamera",
        "XBINNING": 1, "YBINNING": 1,
    })
    if offset is not None:
        header["OFFSET"] = offset
    fits.writeto(path, np.full((4, 4), 0.5, np.float32), header)
    return path


def _library(tmp_path: Path) -> DarkLib:
    darklib = DarkLib.__new__(DarkLib)
    darklib.dark_library_path = str(tmp_path)
    darklib.temperature_precision = 0.5
    return darklib


def test_master_dark_names_follow_header_offset(tmp_path: Path) -> None:
    """Renommer d'après l'en-tête, sans toucher au contenu ni aux noms justes."""
    from astropy.io import fits
    old = _master(tmp_path / "TestCamera_T-8.0_E60_G0_B1x1.fit", 35)
    unknown = _master(tmp_path / "other.fit", None)
    darklib = _library(tmp_path)

    planned = darklib.normalize_master_dark_names(dry_run=True)
    assert old.exists() and len(planned) == 2

    darklib.normalize_master_dark_names()

    renamed = tmp_path / "TestCamera_T-8.0_E60_G0_O35_B1x1.fit"
    assert not unknown.exists()
    assert fits.getheader(renamed)["OFFSET"] == 35
    # Le nom libéré revient au master sans OFFSET, dont la clé n'a pas d'offset.
    assert "OFFSET" not in fits.getheader(old)
    assert darklib.normalize_master_dark_names() == []


def test_master_dark_rename_never_overwrites(tmp_path: Path) -> None:
    """Un nom cible déjà occupé laisse les deux fichiers intacts."""
    taken = _master(tmp_path / "TestCamera_T-8.0_E60_G0_O35_B1x1.fit", 35)
    duplicate = _master(tmp_path / "copy.fit", 35)

    assert _library(tmp_path).normalize_master_dark_names() == []
    assert taken.exists() and duplicate.exists()


def _level_library(tmp_path: Path) -> DarkLib:
    """Bibliothèque de niveau isolée, configuration propre au test."""
    return DarkLib(Config(tmp_path / "config.json"), force_recalc=False,
                   library_path=tmp_path / "out/master_dark",
                   work_dir=tmp_path / "work/master_dark", temperature_precision=0.5)


def test_level_masters_copy_single_darks_and_drop_stale_ones(tmp_path: Path) -> None:
    """Un dark seul devient master ; les masters de groupes disparus sont supprimés."""
    raw = tmp_path / "M51/Dark/e60"
    raw.mkdir(parents=True)
    source = _master(raw / "single.fits", 0)
    original = source.read_bytes()
    library = _level_library(tmp_path)
    stale = _master(tmp_path / "out/master_dark/old_group.fit", 0)

    masters = library.build_level_masters(raw.parent)

    expected = tmp_path / "out/master_dark/TestCamera_T-8.0_E60_G0_O0_B1x1.fit"
    assert masters == [expected]
    assert expected.read_bytes() == original and source.read_bytes() == original
    assert not stale.exists()
    before = expected.stat().st_mtime_ns
    assert library.build_level_masters(raw.parent) == [expected]
    assert expected.stat().st_mtime_ns == before


def test_level_masters_stack_groups_with_library_rules(tmp_path: Path) -> None:
    """Plusieurs darks d'un groupe passent par l'empilement commun et ses contrôles."""
    raw = tmp_path / "dark"
    raw.mkdir()
    for index in range(3):
        _master(raw / f"dark_{index}.fits", 0)
    library = _level_library(tmp_path)
    library.process_all_groups = Mock()

    library.build_level_masters(raw)

    groups = library.process_all_groups.call_args.args[0]
    assert list(groups) == ["TestCamera_T-8.0_E60_G0_O0_B1x1"]
    assert len(groups["TestCamera_T-8.0_E60_G0_O0_B1x1"]) == 3
    assert library.process_all_groups.call_args.kwargs == {"validate_darks": True}


def test_level_masters_dry_run_writes_nothing(tmp_path: Path) -> None:
    """La simulation annonce les groupes sans créer ni supprimer de master."""
    raw = tmp_path / "dark"
    raw.mkdir()
    _master(raw / "single.fits", 0)
    library = _level_library(tmp_path)
    stale = _master(tmp_path / "out/master_dark/old_group.fit", 0)

    assert library.build_level_masters(raw, dry_run=True) == [stale]
    assert stale.exists()


def test_siril_failure_raises_instead_of_exiting(tmp_path: Path) -> None:
    """Un échec Siril remonte en exception : lightProcess ne doit pas s'arrêter net."""
    raw = tmp_path / "dark"
    raw.mkdir()
    infos = []
    from lib.fits_info import FitsInfo
    for index in range(2):
        infos.append(FitsInfo(str(_master(raw / f"dark_{index}.fits", 0))))
    library = _level_library(tmp_path)
    library.siril = Mock()
    library.siril.run_commands.return_value = False
    process_dir = tmp_path / "work/process"
    (process_dir / "link").mkdir(parents=True)

    with pytest.raises(RuntimeError, match="Siril"):
        library.stack_and_save_master_dark(
            "group", infos, str(process_dir), str(process_dir / "link"), validate_darks=False)


def test_level_build_appends_its_log_in_dark_process(
    tmp_path: Path, caplog: pytest.LogCaptureFixture,
) -> None:
    """Chaque compilation ajoute son journal au précédent dans le dossier de travail."""
    caplog.set_level("INFO")
    raw = tmp_path / "dark"
    raw.mkdir()
    _master(raw / "single.fits", 0)
    library = _level_library(tmp_path)

    library.build_level_masters(raw)
    library.build_level_masters(raw)

    log = (tmp_path / "work/master_dark/master_dark.log").read_text(encoding="utf-8")
    assert log.count(f"=== Master darks : {raw}") == 2
    assert "Dark unique retenu comme master TestCamera_T-8.0_E60_G0_O0_B1x1" in log


@pytest.mark.parametrize("failure", [False, True])
def test_siril_logs_of_each_group_are_kept(tmp_path: Path, failure: bool) -> None:
    """Journal et plan Siril survivent au nettoyage du dossier process, même en échec."""
    darklib = DarkLib.__new__(DarkLib)
    darklib.work_dir = str(tmp_path / "dark_process")

    def stack(group_key, files, process_dir, link_dir, validate):
        """Simule les fichiers laissés par Siril.run_commands."""
        name = DarkLib.siril_run_name(group_key)
        (Path(process_dir) / f"{name}.log").write_text("sortie Siril")
        (Path(process_dir) / f"{name}.commands.json").write_text("[]")
        if failure:
            raise RuntimeError("Siril failed")

    darklib.stack_and_save_master_dark = stack
    if failure:
        with pytest.raises(RuntimeError):
            darklib.process_all_groups({"Cam_T-10.0_E60": [Mock(), Mock()]})
    else:
        darklib.process_all_groups({"Cam_T-10.0_E60": [Mock(), Mock()]})

    kept = tmp_path / "dark_process"
    assert (kept / "dark_Cam_T-10_0_E60.log").read_text() == "sortie Siril"
    assert (kept / "dark_Cam_T-10_0_E60.commands.json").is_file()
    assert (kept / "processs").exists() is failure
