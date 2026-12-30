"""Journal des étapes de calibration sur petits FITS, avec exécution Siril simulée."""

from __future__ import annotations
from lib.siril_api import format_commands as _format_commands, SirilCommand as _SirilCommand

import logging
from pathlib import Path
import re
from unittest.mock import Mock

import numpy as np
import pytest
from astropy.io import fits

from lib.lightprocessor import LightProcessor
from lib.light_calibration import SequenceCalibrationProcessor
from lib.siril import Siril


def write_frame(path: Path, image_type: str, exposure: float, master: bool = False) -> None:
    """Écrit une acquisition synthétique avec les métadonnées de calibration.

    ``master`` ajoute les bornes thermiques d'un master dark (SPEC-001).
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    header = fits.Header({
        "IMAGETYP": image_type, "EXPTIME": exposure, "CCD-TEMP": -10.0,
        "GAIN": 125.0, "INSTRUME": "TestCamera", "XBINNING": 1,
        "YBINNING": 1, "DATE-OBS": "2026-10-18T20:00:00",
    })
    if master:
        header.update({"TEMPSCHV": 1, "TEMPMIN": -10.0, "TEMPMAX": -10.0, "NDARKS": 2})
    fits.writeto(path, np.full((12, 12), 100, dtype=np.uint16), header)


@pytest.fixture
def calibration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> tuple[LightProcessor, Mock]:
    """Prépare lights, flats et darks ; simule uniquement les produits Siril."""
    session = tmp_path / "session"
    for index in range(2):
        write_frame(session / "Light" / f"light_{index}.fit", "Light", 180)
        write_frame(session / "Flat" / f"flat_{index}.fit", "Flat", 0.1)
    dark_library = tmp_path / "darks"
    write_frame(dark_library / "dark_light.fit", "Dark", 180, master=True)
    write_frame(dark_library / "dark_flat.fit", "Dark", 0.1, master=True)

    def run_script(
        content: str, working_dir: str, name: str,
    ) -> bool:
        """Produit les FITS attendus et vérifie les vrais arguments de calibration."""
        content = _format_commands(content)
        directory = Path(working_dir)
        if name.startswith("master_flat_"):
            if "calibrate flat_" in content:
                assert "stack pp_flat_" in content
                if siril.expected_flat_bias is not None:
                    assert f"-bias={siril.expected_flat_bias}" in content
                    assert "-dark=" not in content
                else:
                    assert f"-dark={siril.expected_flat_dark}" in content
            else:
                assert "stack flat_" in content
            # Comme Siril, écrire le master au chemin -out= de la commande stack.
            output = re.search(r"-out=(\S+)", content.split("stack ", 1)[1])
            assert output is not None
            fits.writeto(
                Path(output[1] + ".fit"),
                np.ones((12, 12), dtype=np.float32), overwrite=True,
            )
        else:
            sequence = name.removeprefix("calibrate_")
            for index in range(2):
                fits.writeto(
                    directory / "process" / f"pp_{sequence}_{index:05d}.fit",
                    np.full((12, 12), 0.1, dtype=np.float32), overwrite=True,
                )
        return True

    siril = Mock()
    # Dark attendu pour calibrer les flats ; un test peut le remplacer.
    siril.expected_flat_dark = dark_library / "dark_flat.fit"
    # Master bias attendu à la place du dark des flats, s'il est défini.
    siril.expected_flat_bias = None
    siril.run_commands.side_effect = run_script
    monkeypatch.setattr(Siril, "create_with_defaults", lambda: siril)
    processor = LightProcessor(
        session,
        output_dir=tmp_path / "out",
        work_dir=tmp_path / "work",
        keep_intermediate=True,
        siril=siril,
        calibration_processor=SequenceCalibrationProcessor(
            siril,
            tmp_path / "work",
            keep_intermediate=True,
            dark_library_path=dark_library,
        ),
    )
    return processor, siril.run_commands


@pytest.mark.parametrize("use_dark, use_flat, expected", [
    (True, True, "avec master dark + master flat"),
    (True, False, "avec master dark"),
    (False, True, "avec master flat"),
    (False, False, "sans master dark ni master flat"),
])
def test_calibration_stages_match_actual_masters(
    calibration: tuple[LightProcessor, Mock], caplog: pytest.LogCaptureFixture,
    use_dark: bool, use_flat: bool, expected: str,
) -> None:
    """Les titres suivent l’ordre des opérations et nomment les masters utilisés."""
    processor, run_script = calibration
    processor.calibration_processor.use_dark = use_dark
    processor.calibration_processor.calibration.use_dark = use_dark
    if not use_flat:
        for path in (processor.session_dir / "Flat").iterdir():
            path.unlink()
    caplog.set_level(logging.DEBUG)
    assert processor.process_session({"drizzle": "off"})
    info = [r.getMessage() for r in caplog.records if r.levelno == logging.INFO]
    stages = [message for message in info if message.startswith("===")]
    assert len(stages) == (2 if use_flat else 1)
    assert stages[-1].startswith(f"=== Calibration des lights {expected} : 2 images")
    if use_flat:
        assert stages[0].startswith("=== Création du master flat : 2 flats")
        assert info.index(stages[0]) < info.index(stages[-1])
        assert "-flat=" in _format_commands(run_script.call_args.args[0])
    else:
        assert "-flat=" not in _format_commands(run_script.call_args.args[0])
    assert ("-dark=" in _format_commands(run_script.call_args.args[0])) == use_dark
    assert any(message.startswith("Calibration terminée : 2 FITS") for message in info)
    details = ["Séquence préparée", "Séquence calibrée conservée"]
    # Décision de master dark tracée en INFO (SPEC-001, EXG-042).
    assert any("décision=acceptée" in message for message in info) == use_dark
    for detail in details:
        assert any(detail in r.getMessage() for r in caplog.records)
        assert not any(detail in message for message in info)


@pytest.mark.parametrize("dry_run", [False, True])
def test_calibration_reuse_does_not_announce_new_processing(
    calibration: tuple[LightProcessor, Mock], caplog: pytest.LogCaptureFixture,
    dry_run: bool,
) -> None:
    """Une relance indique les sorties réutilisées sans annoncer un nouveau flat."""
    processor, run_script = calibration
    assert processor.process_session({"drizzle": "off"})
    calibrated = sorted(processor.output_files)
    assert len(calibrated) == 2
    run_script.reset_mock()
    processor.dry_run = dry_run
    caplog.clear()
    caplog.set_level(logging.INFO)
    assert processor.process_session({"drizzle": "off"})
    run_script.assert_not_called()
    assert "=== Réutilisation des lights déjà calibrées" in caplog.text
    assert "=== Création du master flat" not in caplog.text
    assert "=== Calibration des lights" not in caplog.text
    assert ("[DRY-RUN] === Réutilisation" in caplog.text) == dry_run
    # Toutes les poses calibrées rejoignent le stack, pas seulement la première.
    assert sorted(processor.output_files[2:]) == calibrated


def test_partial_calibration_is_not_reused(
    calibration: tuple[LightProcessor, Mock], caplog: pytest.LogCaptureFixture,
) -> None:
    """Un dossier calibré incomplet est recalibré au lieu d'être réutilisé en partie."""
    processor, run_script = calibration
    assert processor.process_session({"drizzle": "off"})
    calibrated = sorted(processor.output_files)
    calibrated[-1].unlink()
    run_script.reset_mock()
    caplog.clear()
    caplog.set_level(logging.INFO)
    processor.process_session({"drizzle": "off"})
    assert "Recalibration nécessaire : 1 FITS calibrés pour 2 lights" in caplog.text
    assert "=== Réutilisation des lights déjà calibrées" not in caplog.text
    run_script.assert_called()


def test_dry_run_keeps_api_call_details_in_debug(
    calibration: tuple[LightProcessor, Mock], caplog: pytest.LogCaptureFixture,
) -> None:
    """La simulation annonce les deux étapes sans noyer INFO dans le script."""
    processor, run_script = calibration
    processor.dry_run = True
    caplog.set_level(logging.DEBUG)
    assert processor.process_session({"drizzle": "off"})
    run_script.assert_not_called()
    info = [r.getMessage() for r in caplog.records if r.levelno == logging.INFO]
    assert any("[DRY-RUN] === Création du master flat" in message for message in info)
    assert any("[DRY-RUN] === Calibration des lights" in message for message in info)
    assert not any("Appels sirilpy prévus" in message for message in info)
    assert "Appels sirilpy prévus" in caplog.text


def test_failed_flat_does_not_announce_light_calibration(
    calibration: tuple[LightProcessor, Mock], caplog: pytest.LogCaptureFixture,
) -> None:
    """Un échec du master flat reste visible sans annoncer l’étape non exécutée."""
    processor, run_script = calibration
    run_script.side_effect = None
    run_script.return_value = False
    caplog.set_level(logging.INFO)
    assert not processor.process_session({"drizzle": "off"})
    assert "=== Création du master flat" in caplog.text
    assert "Échec de la création du master flat" in caplog.text
    assert "=== Calibration des lights" not in caplog.text


def test_missing_flat_dark_fails_before_light_calibration(
    calibration: tuple[LightProcessor, Mock],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Un dark flat absent garde l'annonce de l'étape qui ne peut aboutir."""
    processor, run_script = calibration
    flat_dark = (
        Path(processor.calibration_processor.dark_library_path) / "dark_flat.fit"
    )
    flat_dark.unlink()
    caplog.set_level(logging.INFO)

    assert not processor.process_session({"drizzle": "off"})

    assert "=== Création du master flat" in caplog.text
    assert "aucun master dark ni master bias adapté pour calibrer les flats" in caplog.text
    assert "=== Calibration des lights" not in caplog.text
    run_script.assert_not_called()
    # Les anciennes sorties du groupe ne restent pas au plan : elles seront écartées.
    assert not processor.planned_calibrated_dirs


@pytest.mark.parametrize('no_dark', [False, True])
def test_no_flat_ignores_existing_flats_and_their_dark(
    calibration: tuple[LightProcessor, Mock], monkeypatch: pytest.MonkeyPatch,
    no_dark: bool,
) -> None:
    """Le réglage lié par Config saute les flats présents et garde le mode dark."""
    import argparse
    from lib.config import Config

    processor, run_script = calibration
    parser = argparse.ArgumentParser()
    config = Config()
    config.register(SequenceCalibrationProcessor, parser)
    args = config.parse_args(parser, ['--no-flat', *(['--no-dark'] if no_dark else [])])
    config.bind_parameters(args)
    processor.calibration_processor = SequenceCalibrationProcessor(
        processor.siril, processor.work_dir, keep_intermediate=True,
        dark_library_path=processor.calibration_processor.dark_library_path,
    )
    selection = Mock(side_effect=AssertionError('Les flats ne doivent pas être lus'))
    monkeypatch.setattr(processor, '_select_flats_for_light_group', selection)
    assert list((processor.session_dir / 'Flat').glob('*.fit'))
    assert processor.process_session({'drizzle': 'off'})
    selection.assert_not_called()
    run_script.assert_called_once()
    script = _format_commands(run_script.call_args.args[0])
    assert '-flat=' not in script
    assert ('-dark=' in script) is not no_dark
    assert 'dark_flat.fit' not in script
    assert processor.get_output_files()


def test_flat_toggle_invalidates_calibration_cache(
    calibration: tuple[LightProcessor, Mock],
) -> None:
    """Chaque changement de mode recalcule ; le même mode reprend ses sorties."""
    import argparse

    processor, run_script = calibration
    dark_library = processor.calibration_processor.dark_library_path
    # Au retour des flats, le master flat de même empreinte est réutilisé :
    # seule la calibration des lights est relancée.
    for use_flat, expected_calls in [(True, 2), (False, 1), (False, 0), (True, 1)]:
        processor.calibration_processor = SequenceCalibrationProcessor(
            processor.siril, processor.work_dir, keep_intermediate=True,
            dark_library_path=dark_library,
            args=argparse.Namespace(use_flat=use_flat),
        )
        run_script.reset_mock()
        assert processor.process_session({'drizzle': 'off'})
        assert run_script.call_count == expected_calls
        if expected_calls:
            script = _format_commands(run_script.call_args.args[0])
            assert ('-flat=' in script) is use_flat


def _move_session_flats(processor: LightProcessor, destination: Path) -> Path:
    """Déplace les flats de la session vers un dossier de niveau supérieur."""
    destination.mkdir(parents=True)
    for path in (processor.session_dir / "Flat").iterdir():
        path.rename(destination / path.name)
    return destination


def _level(tmp_path: Path, name: str, raw: Path) -> "FlatLevel":
    """Niveau de flats avec ses dossiers de sortie et de travail."""
    from lib.lightprocessor import FlatLevel

    return FlatLevel(raw, tmp_path / "out" / name / "master_flat",
                     tmp_path / "work" / name / "flat_process")


@pytest.mark.parametrize("panel_gain", [125.0, 200.0])
def test_session_without_flats_uses_first_compatible_upper_level(
    calibration: tuple[LightProcessor, Mock], tmp_path: Path, panel_gain: float,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Session sans flat : flats du panneau s'ils conviennent, sinon ceux de la racine."""
    caplog.set_level(logging.INFO)
    processor, run_script = calibration
    root_flats = _move_session_flats(processor, tmp_path / "root/flat")
    panel_flats = tmp_path / "panel/flat"
    for index in range(3):
        write_frame(panel_flats / f"panel_{index}.fit", "Flat", 0.1)
        with fits.open(panel_flats / f"panel_{index}.fit", mode="update") as hdus:
            hdus[0].header["GAIN"] = panel_gain
    processor.flat_levels = (_level(tmp_path, "panel", panel_flats),
                             _level(tmp_path, "root", root_flats))

    assert processor.process_session({"drizzle": "off"})

    count, level = (3, panel_flats) if panel_gain == 125.0 else (2, root_flats)
    assert f"{count} flats compatibles retenus ({level})" in caplog.text
    assert f"=== Création du master flat : {count} flats" in caplog.text
    assert "-flat=" in _format_commands(run_script.call_args.args[0])


def test_no_flat_at_any_level_means_no_flat_correction(
    calibration: tuple[LightProcessor, Mock], tmp_path: Path,
) -> None:
    """Sans flat compatible à aucun niveau, les lights ne sont pas corrigées du flat."""
    processor, run_script = calibration
    for path in (processor.session_dir / "Flat").iterdir():
        path.unlink()
    (tmp_path / "panel/flat").mkdir(parents=True)
    processor.flat_levels = (_level(tmp_path, "panel", tmp_path / "panel/flat"),)
    assert processor.process_session({"drizzle": "off"})
    run_script.assert_called_once()
    assert "-flat=" not in _format_commands(run_script.call_args.args[0])


def test_new_upper_flats_or_rebuilt_dark_invalidate_calibration_cache(
    calibration: tuple[LightProcessor, Mock], tmp_path: Path,
) -> None:
    """Des flats apparus au-dessus ou un master dark reconstruit imposent la recalibration."""
    import os

    processor, run_script = calibration
    upper = _move_session_flats(processor, tmp_path / "panel/flat")
    assert processor.process_session({"drizzle": "off"})
    assert "-flat=" not in _format_commands(run_script.call_args.args[0])

    run_script.reset_mock()
    processor.flat_levels = (_level(tmp_path, "panel", upper),)
    assert processor.process_session({"drizzle": "off"})
    assert run_script.call_count == 2
    assert "-flat=" in _format_commands(run_script.call_args.args[0])

    run_script.reset_mock()
    assert processor.process_session({"drizzle": "off"})
    run_script.assert_not_called()

    library = Path(processor.calibration_processor.dark_library_path)
    for name, expected_calls in (("dark_light.fit", 1), ("dark_flat.fit", 2)):
        # Dark des lights reconstruit : seules les lights sont recalibrées ;
        # dark des flats reconstruit : le master flat est refait aussi.
        stat = (library / name).stat()
        os.utime(library / name, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))
        run_script.reset_mock()
        assert processor.process_session({"drizzle": "off"})
        assert run_script.call_count == expected_calls


def test_upper_master_flat_is_built_once_at_its_level_and_shared(
    calibration: tuple[LightProcessor, Mock], tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Deux sessions sans flat partagent le master flat rangé au niveau du panneau."""
    caplog.set_level(logging.INFO)
    processor, run_script = calibration
    level = _level(tmp_path, "panel", _move_session_flats(processor, tmp_path / "panel/flat"))
    processor.flat_levels = (level,)
    assert processor.process_session({"drizzle": "off"})
    assert run_script.call_count == 2

    masters = sorted(level.master_dir.glob("master_flat_*"))
    assert [path.suffix for path in masters] == [".fit", ".json"]
    assert masters[0].name == "master_flat_TestCamera_E0_1_G125_B1x1.fit"
    log = (level.work_dir / "master_flat.log").read_text(encoding="utf-8")
    assert "=== Création du master flat : 2 flats" in log

    second_session = tmp_path / "session_2"
    for index in range(2):
        write_frame(second_session / "Light" / f"light_{index}.fit", "Light", 180)
    second = LightProcessor(
        second_session, output_dir=tmp_path / "out_2", work_dir=tmp_path / "work_2",
        siril=processor.siril, calibration_processor=processor.calibration_processor,
        flat_levels=(level,),
    )
    run_script.reset_mock()
    assert second.process_session({"drizzle": "off"})
    run_script.assert_called_once()
    assert f"Réutilisation du master flat {masters[0]}" in caplog.text
    assert f"-flat={masters[0]}" in _format_commands(run_script.call_args.args[0])


def test_darkflat_in_flat_directory_is_not_used_as_flat(
    calibration: tuple[LightProcessor, Mock], caplog: pytest.LogCaptureFixture,
) -> None:
    """Un darkflat rangé parmi les flats est écarté et signalé, jamais empilé comme flat."""
    caplog.set_level(logging.INFO)
    processor, _ = calibration
    write_frame(processor.session_dir / "Flat" / "darkflat.fit", "Dark Flat", 0.1)
    assert processor.process_session({"drizzle": "off"})
    assert "=== Création du master flat : 2 flats" in caplog.text
    assert "un darkflat est un dark : le placer dans un dossier dark/" in caplog.text


def test_darkflats_follow_the_dark_search_from_the_flats_level(
    calibration: tuple[LightProcessor, Mock], tmp_path: Path,
) -> None:
    """Darkflats de session compilés comme des darks ; flats du panneau calibrés par les darks du panneau."""
    import json

    processor, run_script = calibration
    (processor.session_dir / "dark").mkdir()
    write_frame(processor.session_dir / "dark" / "darkflat.fit", "Dark Flat", 0.1)
    processor.build_session_master_darks()
    session_master = next(processor.session_master_dark_dir.glob("*_E0.1_*.fit"))
    processor.siril.expected_flat_dark = session_master
    assert processor.process_session({"drizzle": "off"})

    panel_darks = tmp_path / "out/panel/master_dark"
    panel_darks.mkdir(parents=True)
    write_frame(panel_darks / "darkflat_panel.fit", "Dark Flat", 0.1, master=True)
    raw = _move_session_flats(processor, tmp_path / "panel/flat")
    from lib.lightprocessor import FlatLevel
    level = FlatLevel(raw, tmp_path / "out/panel/master_flat",
                      tmp_path / "work/panel/flat_process", (panel_darks,))
    processor.flat_levels = (level,)
    processor._flats_cache.clear()
    processor.siril.expected_flat_dark = panel_darks / "darkflat_panel.fit"
    run_script.reset_mock()
    assert processor.process_session({"drizzle": "off"})
    assert run_script.call_count == 2
    fingerprint = json.loads(next(level.master_dir.glob("*.json")).read_text())
    assert fingerprint["flat_dark"]["path"] == str(panel_darks / "darkflat_panel.fit")


def _flat_fingerprint(directory: Path) -> dict:
    """Empreinte JSON de l'unique master flat d'un dossier."""
    import json

    return json.loads(next(directory.glob("*.json")).read_text(encoding="utf-8"))


def test_flats_without_darkflat_are_calibrated_by_the_session_bias(
    calibration: tuple[LightProcessor, Mock], tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Sans darkflat compatible, le master bias de la session calibre les flats."""
    caplog.set_level(logging.INFO)
    processor, _ = calibration
    (tmp_path / "darks" / "dark_flat.fit").unlink()
    write_frame(processor.session_dir / "bias" / "bias.fit", "Bias", 0.001)
    master_bias = processor.session_master_bias_dir / "TestCamera_E0.001_G125_B1x1.fit"
    processor.siril.expected_flat_bias = master_bias
    assert processor.process_session({"drizzle": "off"})
    assert master_bias.is_file()
    assert "flats calibrés par le master bias" in caplog.text
    fingerprint = _flat_fingerprint(processor.session_flat_level.master_dir)
    assert fingerprint["flat_dark"] is None
    assert fingerprint["flat_bias"]["path"] == str(master_bias)
    assert (processor.work_dir / "bias_process" / "master_bias.log").is_file()


def test_darkflat_is_preferred_to_bias(calibration: tuple[LightProcessor, Mock]) -> None:
    """Un darkflat compatible reste prioritaire sur le master bias."""
    processor, _ = calibration
    write_frame(processor.session_dir / "bias" / "bias.fit", "Bias", 0.001)
    assert processor.process_session({"drizzle": "off"})
    fingerprint = _flat_fingerprint(processor.session_flat_level.master_dir)
    assert fingerprint["flat_bias"] is None
    assert fingerprint["flat_dark"]["path"].endswith("dark_flat.fit")


def test_upper_level_flats_use_their_level_bias(
    calibration: tuple[LightProcessor, Mock], tmp_path: Path,
) -> None:
    """Flats d'un panneau : bias cherché depuis le panneau, pas dans la session."""
    from lib.lightprocessor import FlatLevel

    processor, _ = calibration
    (tmp_path / "darks" / "dark_flat.fit").unlink()
    write_frame(processor.session_dir / "bias" / "bias.fit", "Bias", 0.001)
    panel_bias = tmp_path / "out/panel/master_bias"
    write_frame(panel_bias / "bias_panel.fit", "Bias", 0.001)
    raw = _move_session_flats(processor, tmp_path / "panel/flat")
    level = FlatLevel(raw, tmp_path / "out/panel/master_flat",
                      tmp_path / "work/panel/flat_process", (), (panel_bias,))
    processor.flat_levels = (level,)
    processor.siril.expected_flat_bias = panel_bias / "bias_panel.fit"
    assert processor.process_session({"drizzle": "off"})
    assert _flat_fingerprint(level.master_dir)["flat_bias"]["path"] == str(
        panel_bias / "bias_panel.fit")


def test_incompatible_bias_still_fails_the_flats(
    calibration: tuple[LightProcessor, Mock], tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Un bias d'un autre gain ne calibre pas les flats : le groupe échoue."""
    processor, _ = calibration
    (tmp_path / "darks" / "dark_flat.fit").unlink()
    path = processor.session_dir / "bias" / "bias.fit"
    write_frame(path, "Bias", 0.001)
    with fits.open(path, mode="update") as hdul:
        hdul[0].header["GAIN"] = 300.0
    assert not processor.process_session({"drizzle": "off"})
    assert "aucun master dark ni master bias adapté" in caplog.text


def test_flat_calibration_command_with_bias() -> None:
    """La calibration des flats par bias n'applique pas la correction cosmétique par dark."""
    from lib.light_calibration import CalibrationProfile

    profile = CalibrationProfile(use_dark=True, use_flat=True)
    assert profile.build_command("flat", "flat_seq", bias_path="/m/bias.fit") == (
        "calibrate flat_seq -bias=/m/bias.fit")
    assert "-dark=/m/dark.fit -cc=dark" in profile.build_command(
        "flat", "flat_seq", dark_path="/m/dark.fit", bias_path="/m/bias.fit")
    with pytest.raises(ValueError, match="bias_path"):
        profile.build_command("flat", "flat_seq")


def test_session_builds_bias_before_darks_with_bias_levels(
    calibration: tuple[LightProcessor, Mock], monkeypatch: pytest.MonkeyPatch,
) -> None:
    """La session compile ses bias avant ses darks, qui reçoivent les master bias."""
    from lib.darkprocess import BiasLib, DarkLib

    processor, _ = calibration
    (processor.session_dir / "dark").mkdir()
    (processor.session_dir / "bias").mkdir()
    processor.bias_levels = (Path("/panel/master_bias"),)
    order: list[tuple[str, tuple[Path, ...]]] = []
    monkeypatch.setattr(DarkLib, "build_level_masters", lambda self, raw, dry_run=False: (
        order.append((type(self).__name__, self.bias_levels)) or []))
    processor.build_session_master_bias()
    processor.build_session_master_darks()
    assert order == [("BiasLib", ()),
                     ("DarkLib", (processor.session_master_bias_dir, Path("/panel/master_bias")))]
    assert issubclass(BiasLib, DarkLib)
    calls: list[str] = []
    monkeypatch.setattr(LightProcessor, "build_session_master_bias",
                        lambda self: calls.append("bias") or [])
    monkeypatch.setattr(LightProcessor, "build_session_master_darks",
                        lambda self: calls.append("dark") or [])
    processor.process_session({"drizzle": "off"})
    assert calls == ["bias", "dark"]
