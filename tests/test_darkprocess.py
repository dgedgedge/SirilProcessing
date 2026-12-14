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
        ({}, [], 1.0),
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
    """Groupes de 1 °C pour darks et lights (EXG-011), sans remplacer les choix explicites."""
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
        ({}, [], 1.0),
        ({"temperature_tolerance": 0.5}, [], 0.5),
        ({"temperature_tolerance": 0.5}, ["--temperature-tolerance", "0"], 0.0),
    ],
)
def test_temperature_tolerance_precedence(
    tmp_path: Path, saved: dict[str, float], arguments: list[str], expected: float,
) -> None:
    """Tolérance dark/light de 1 °C par défaut, distincte de la largeur des groupes (EXG-040)."""
    path = tmp_path / "config.json"
    path.write_text(json.dumps(saved))
    config = Config(path)
    parser = argparse.ArgumentParser()
    config.register(LightProcessor, parser)

    assert config.parse_args(parser, [str(tmp_path)] + arguments).temperature_tolerance == expected


@pytest.mark.parametrize(("option", "value"), [
    ("temperature_precision", 0.0), ("temperature_precision", -1.0),
    ("temperature_tolerance", -0.1), ("temperature_tolerance", float("nan")),
])
def test_invalid_thermal_settings_are_refused(tmp_path: Path, option: str, value: float) -> None:
    """Largeur strictement positive et tolérance positive ou nulle, finies (EXG-040)."""
    from lib.light_calibration import SequenceCalibrationProcessor

    with pytest.raises(ValueError):
        SequenceCalibrationProcessor(Mock(), tmp_path, args=argparse.Namespace(**{option: value}))
    if option == "temperature_precision":
        with pytest.raises(ValueError):
            DarkLib(Config(tmp_path / "config.json"), library_path=tmp_path / "lib",
                    work_dir=tmp_path / "work", temperature_precision=value)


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


def _master(path: Path, offset: int | None, temperature: float = -8.0,
            qualified: bool = False) -> Path:
    """Écrit un dark minimal, avec ``OFFSET`` facultatif.

    ``qualified`` ajoute les métadonnées thermiques d'un master (SPEC-001).
    """
    from astropy.io import fits
    import numpy as np
    header = fits.Header({
        "DATE-OBS": "2026-01-04T08:09:49", "EXPTIME": 60.0, "CCD-TEMP": temperature,
        "GAIN": 0, "IMAGETYP": "Dark Frame", "INSTRUME": "TestCamera",
        "XBINNING": 1, "YBINNING": 1,
    })
    if offset is not None:
        header["OFFSET"] = offset
    if qualified:
        header.update({"TEMPSCHV": 1, "TEMPMIN": temperature, "TEMPMAX": temperature,
                       "NDARKS": 2})
    fits.writeto(path, np.full((4, 4), 0.5, np.float32), header)
    return path


def _library(tmp_path: Path) -> DarkLib:
    darklib = DarkLib.__new__(DarkLib)
    darklib.dark_library_path = str(tmp_path)
    darklib.temperature_precision = 0.5
    darklib.THERMAL = True
    return darklib


def test_master_dark_names_follow_header_offset(tmp_path: Path) -> None:
    """Renommer d'après l'en-tête, sans toucher au contenu ni aux noms justes."""
    from astropy.io import fits
    old = _master(tmp_path / "TestCamera_T-8.0_E60_G0_B1x1.fit", 35, qualified=True)
    unknown = _master(tmp_path / "other.fit", None, qualified=True)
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
    taken = _master(tmp_path / "TestCamera_T-8.0_E60_G0_O35_B1x1.fit", 35, qualified=True)
    duplicate = _master(tmp_path / "copy.fit", 35, qualified=True)

    assert _library(tmp_path).normalize_master_dark_names() == []
    assert taken.exists() and duplicate.exists()


def test_unqualified_master_keeps_its_name(tmp_path: Path, caplog) -> None:
    """Un master sans métadonnées thermiques n'est pas renommé : il est à reconstruire."""
    caplog.set_level("INFO")
    old = _master(tmp_path / "TestCamera_T-8.0_E60_G0_B1x1.fit", 35)

    assert _library(tmp_path).normalize_master_dark_names() == []
    assert old.exists() and "non qualifié" in caplog.text


def _level_library(tmp_path: Path) -> DarkLib:
    """Bibliothèque de niveau isolée, configuration propre au test."""
    return DarkLib(Config(tmp_path / "config.json"), force_recalc=False,
                   library_path=tmp_path / "out/master_dark",
                   work_dir=tmp_path / "work/master_dark", temperature_precision=1.0)


def test_level_masters_copy_single_darks_and_drop_stale_ones(tmp_path: Path) -> None:
    """Un dark seul devient master qualifié ; les masters de groupes disparus sont supprimés."""
    from astropy.io import fits
    from lib import dark_thermal
    raw = tmp_path / "M51/Dark/e60"
    raw.mkdir(parents=True)
    source = _master(raw / "single.fits", 0, temperature=-8.3)
    original = source.read_bytes()
    library = _level_library(tmp_path)
    stale = _master(tmp_path / "out/master_dark/old_group.fit", 0)
    stale_manifest = dark_thermal.manifest_path(stale)
    stale_manifest.write_text("{}")

    masters = library.build_level_masters(raw.parent)

    expected = tmp_path / "out/master_dark/TestCamera_T-8.0_E60_G0_O0_B1x1.fit"
    assert masters == [expected]
    assert source.read_bytes() == original
    header = fits.getheader(expected)
    assert (header["TEMPNOM"], header["TEMPMIN"], header["TEMPMAX"], header["NDARKS"],
            header["TEMPSCHV"]) == (-8.0, -8.3, -8.3, 1, 1)
    assert (fits.getdata(expected) == fits.getdata(source)).all()
    manifest = dark_thermal.read_manifest(expected)
    assert manifest["source_darks"][0]["path"] == str(source)
    assert manifest["source_darks"][0]["temperature_c"] == "-8.3"
    assert not stale.exists() and not stale_manifest.exists()
    before = expected.stat().st_mtime_ns
    assert library.build_level_masters(raw.parent) == [expected]
    assert expected.stat().st_mtime_ns == before
    # Copie privée de ses métadonnées : refaite au passage suivant.
    with fits.open(expected, mode="update") as hdus:
        del hdus[0].header["TEMPSCHV"]
    library.build_level_masters(raw.parent)
    assert fits.getheader(expected)["TEMPSCHV"] == 1


def _simulated_stack(library: DarkLib, calls: list) -> None:
    """Remplace Siril : l'empilement produit un master à l'en-tête du premier dark."""
    def run(operations, process_dir, name):
        calls.append(name)
        _master(Path(process_dir) / "master_dark_temp.fit", 0)
        return True

    library.siril = Mock()
    library.siril.run_commands.side_effect = run


def test_stacked_master_records_contributing_darks(tmp_path: Path, monkeypatch) -> None:
    """Bornes et manifeste décrivent les seuls darks admis à l'intégration (EXG-012, EXG-020)."""
    from astropy.io import fits
    from lib import dark_thermal
    from lib.fits_info import FitsInfo
    raw = tmp_path / "dark"
    raw.mkdir()
    infos = [FitsInfo(str(_master(raw / f"dark_{index}.fits", 0, temperature=temperature)))
             for index, temperature in enumerate((-8.3, -8.0, -7.6))]
    monkeypatch.setattr(FitsInfo, "is_valid_dark",
                        lambda self, **_: (self.temperature() != -7.6, "rejet de test"))
    monkeypatch.setattr(FitsInfo, "get_validation_report",
                        lambda self: {"statistics": None})
    library = _level_library(tmp_path)
    calls: list = []
    _simulated_stack(library, calls)
    process_dir = tmp_path / "work/process"

    def stack() -> None:
        (process_dir / "link").mkdir(parents=True, exist_ok=True)
        library.stack_and_save_master_dark("G", infos, str(process_dir),
                                           str(process_dir / "link"), validate_darks=True)

    stack()
    master = tmp_path / "out/master_dark/G.fit"
    header = fits.getheader(master)
    assert (header["TEMPMIN"], header["TEMPMAX"], header["NDARKS"], header["TEMPNOM"]) == (
        -8.3, -8.0, 2, -8.0)
    assert header["TEMPMEAN"] == pytest.approx(-8.15)
    sources = dark_thermal.read_manifest(master)["source_darks"]
    assert [source["temperature_c"] for source in sources] == ["-8.3", "-8.0"]
    # Master à jour : conservé ; sans métadonnées : reconstruit malgré sa date.
    stack()
    assert len(calls) == 1
    with fits.open(master, mode="update") as hdus:
        del hdus[0].header["TEMPMIN"]
    stack()
    assert len(calls) == 2 and fits.getheader(master)["TEMPMIN"] == -8.3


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
    assert log.count(f"=== Master dark : {raw}") == 2
    assert "Pose dark unique retenue comme master TestCamera_T-8.0_E60_G0_O0_B1x1" in log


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


def test_bias_level_groups_ignore_temperature_and_darks(
    tmp_path: Path, caplog: pytest.LogCaptureFixture,
) -> None:
    """BiasLib ne retient que les bias, groupés sans température, et les copie seuls."""
    caplog.set_level("INFO")
    from astropy.io import fits as _fits
    import numpy as _np
    from lib.darkprocess import BiasLib

    raw = tmp_path / "bias"
    raw.mkdir()
    for name, image_type, temperature in (("b1.fit", "Bias", -9.5), ("d1.fit", "Dark", -9.5)):
        header = _fits.Header({
            "IMAGETYP": image_type, "EXPTIME": 0.001, "CCD-TEMP": temperature,
            "GAIN": 100.0, "OFFSET": 70, "INSTRUME": "Cam", "XBINNING": 1,
            "YBINNING": 1, "DATE-OBS": "2026-10-18T20:00:00",
        })
        _fits.writeto(raw / name, _np.zeros((4, 4), dtype=_np.uint16), header)
    library = BiasLib(library_path=tmp_path / "master_bias", work_dir=tmp_path / "work")
    assert library.validate_darks is False
    groups = library.group_dark_files([str(raw)], log_groups=False)
    assert list(groups) == ["Cam_E0.001_G100_O70_B1x1"]
    masters = library.build_level_masters(raw)
    assert [path.name for path in masters] == ["Cam_E0.001_G100_O70_B1x1.fit"]
    assert "Pose bias unique retenue" in (tmp_path / "work/master_bias.log").read_text()


def test_dark_median_is_checked_above_the_master_bias(
    tmp_path: Path, caplog: pytest.LogCaptureFixture,
) -> None:
    """Offset élevé : le dark n'est refusé que si son courant dépasse le seuil au-dessus du bias."""
    from astropy.io import fits as _fits
    import numpy as _np
    from lib.darkprocess import DarkLib, find_master_bias, median_adu
    from lib.fits_info import FitsInfo

    def frame(path: Path, image_type: str, data, gain: float = 100.0) -> FitsInfo:
        path.parent.mkdir(parents=True, exist_ok=True)
        header = _fits.Header({
            "IMAGETYP": image_type, "EXPTIME": 300.0, "CCD-TEMP": -10.0, "GAIN": gain,
            "OFFSET": 70, "INSTRUME": "Cam", "XBINNING": 1, "YBINNING": 1,
            "DATE-OBS": "2026-10-18T20:00:00",
        })
        _fits.writeto(path, data, header)
        return FitsInfo(str(path))

    rng = _np.random.default_rng(1)
    dark = frame(tmp_path / "dark.fit", "Dark",
                 (2800 + rng.normal(0, 10, (64, 64))).astype(_np.uint16))
    leak = frame(tmp_path / "leak.fit", "Dark",
                 (3200 + rng.normal(0, 10, (64, 64))).astype(_np.uint16))
    # Master Siril : flottants normalisés, médiane 2797 ADU.
    bias_dir = tmp_path / "master_bias"
    frame(bias_dir / "bias.fit", "Bias", _np.full((64, 64), 2797 / 65535, dtype=_np.float32))
    frame(tmp_path / "other" / "bias.fit", "Bias", _np.zeros((64, 64), dtype=_np.float32), 300.0)
    assert round(median_adu(bias_dir / "bias.fit")) == 2797
    assert find_master_bias(dark, [tmp_path / "other", bias_dir]) == bias_dir / "bias.fit"
    assert not dark.is_valid_dark()[0]
    assert dark.is_valid_dark(bias_median_adu=2797.0) == (True, "Valid dark frame")
    valid, reason = leak.is_valid_dark(bias_median_adu=2797.0)
    assert not valid and "above bias" in reason
    caplog.set_level("INFO")
    library = DarkLib(library_path=tmp_path / "masters", work_dir=tmp_path / "work",
                      bias_levels=(tmp_path / "missing", bias_dir))
    assert round(library.reference_bias_median(dark)) == 2797
    assert "au-dessus du master bias" in caplog.text
    assert DarkLib(library_path=tmp_path / "m2", work_dir=tmp_path / "w2").reference_bias_median(
        dark) is None
