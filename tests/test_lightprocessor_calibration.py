from lib.siril_api import format_commands as _format_commands, SirilCommand as _SirilCommand
import argparse
from argparse import Namespace
from pathlib import Path
import subprocess
import sys
from unittest.mock import Mock

import pytest
import numpy as np
from astropy.io import fits

sys.path.insert(0, str(Path(__file__).parent.parent))

from lib.light_calibration import (
    CalibrationProfile,
    MasterFlatProcessor,
    SequenceCalibrationProcessor,
)
from lib.lightprocessor import LightProcessor
from lib.light_stacking import SessionStackingProcessor
from lib.processor import processor



def _write_fits_frame(path, image_type, exptime=180.0, temperature=-10.0, gain=125.0):
    data = np.full((12, 12), 100, dtype=np.uint16)
    header = fits.Header()
    header["IMAGETYP"] = image_type
    header["EXPTIME"] = exptime
    header["CCD-TEMP"] = temperature
    header["GAIN"] = gain
    header["INSTRUME"] = "TestCamera"
    header["XBINNING"] = 1
    header["YBINNING"] = 1
    header["DATE-OBS"] = "2026-09-13T20:00:00"
    fits.PrimaryHDU(data=data, header=header).writeto(path, overwrite=True)


def _qualify(path: Path, minimum: float | None = None, maximum: float | None = None,
             count: int = 2) -> Path:
    """Ajoute à un master les métadonnées thermiques de SPEC-001 (EXG-020).

    Sans bornes, les darks contributeurs sont tous à ``CCD-TEMP``.
    """
    with fits.open(path, mode="update") as hdus:
        header = hdus[0].header
        temperature = header["CCD-TEMP"]
        header["TEMPSCHV"] = 1
        header["TEMPMIN"] = temperature if minimum is None else minimum
        header["TEMPMAX"] = temperature if maximum is None else maximum
        header["NDARKS"] = count
    return path


def test_flat_calibration_uses_dark_only():
    profile = CalibrationProfile()

    command = profile.build_command(
        target="flat",
        dark_path="/tmp/master_dark.fit",
        flat_path=None,
        sequence_name="flat_seq",
    )

    assert command == "calibrate flat_seq -dark=/tmp/master_dark.fit -cc=dark -cfa"


def test_light_calibration_uses_dark_and_flat():
    profile = CalibrationProfile()

    command = profile.build_command(
        target="light",
        dark_path="/tmp/master_dark.fit",
        flat_path="/tmp/master_flat.fit",
        sequence_name="light_seq",
    )

    assert "-dark=/tmp/master_dark.fit -flat=/tmp/master_flat.fit -cc=dark -cfa -equalize_cfa -debayer" in command
    assert command.startswith("calibrate light_seq")


def test_sequence_calibration_uses_shared_processor_hierarchy():
    assert issubclass(SequenceCalibrationProcessor, processor)
    assert issubclass(MasterFlatProcessor, processor)
    assert issubclass(SessionStackingProcessor, processor)
    assert LightProcessor.parameter_children() == (
        SequenceCalibrationProcessor,
        SessionStackingProcessor,
    )
    assert SequenceCalibrationProcessor.parameter_children() == (MasterFlatProcessor,)


def test_child_options_are_declared_and_bound_by_their_processor(tmp_path):
    import argparse

    from lib.config import Config

    session_dir = tmp_path / "session"
    (session_dir / "light").mkdir(parents=True)
    config = Config(tmp_path / "config.json")
    parser = argparse.ArgumentParser()
    config.register(LightProcessor, parser)
    config.add_arguments(parser)
    args = config.parse_args(
        parser,
        [
            str(session_dir),
            "--drizzle",
            "force",
            "--fwhm-filter",
            "none",
            "--force-stacking",
            "--no-dark",
            "--dark-lib",
            str(tmp_path / "configured-dark-library"),
            "--temperature-precision",
            "0.2",
            "--save-config",
        ],
    )
    config.bind_parameters(args)
    stacking = SessionStackingProcessor(siril=Mock())
    stacking_args = stacking._get_args()

    assert args.stack_method == SessionStackingProcessor.CONFIG_DEFAULTS["stack_method"]
    assert stacking_args.drizzle == "force"
    assert stacking_args.fwhm_filter == "none"
    assert stacking_args.force_stacking is True
    calibration = SequenceCalibrationProcessor(
        Mock(),
        tmp_path / "calibration-work",
    )
    assert calibration.use_dark is False
    assert calibration.temp_precision == 0.2
    assert calibration.dark_library_path == str(
        tmp_path / "configured-dark-library"
    )
    light_processor = LightProcessor(
        session_dir,
        tmp_path / "out",
        tmp_path / "work",
        siril=Mock(),
        calibration_processor=SequenceCalibrationProcessor(
            Mock(),
            tmp_path / "work",
            dark_library_path=str(tmp_path / "missing-dark-library"),
            args=Namespace(no_dark=True, temperature_precision=0.2),
        ),
    )
    assert light_processor.calibration_processor.use_dark is False
    assert light_processor.calibration_processor.dark_library_path == str(
        tmp_path / "missing-dark-library"
    )
    assert "force_stacking" not in LightProcessor.parameter_persistence
    assert SessionStackingProcessor.parameter_persistence["force_stacking"] is False
    assert config.save_requested(args)
    assert "force_stacking" not in config.to_dict()
    assert config.to_dict()["no_dark"] is True
    assert config.to_dict()["dark_library_path"] == str(
        tmp_path / "configured-dark-library"
    )
    assert config.to_dict()["temperature_precision"] == 0.2


def test_light_processor_does_not_accept_calibration_dark_toggle(tmp_path):
    import inspect

    assert "use_dark" not in inspect.signature(LightProcessor).parameters
    assert "temp_precision" not in inspect.signature(LightProcessor).parameters
    assert "dark_library_path" not in inspect.signature(LightProcessor).parameters


def test_light_processor_from_config_applies_dark_setting_to_calibration(
    tmp_path, monkeypatch
):
    from lib.config import Config
    from lib.siril import Siril

    session_dir = tmp_path / "session"
    (session_dir / "light").mkdir(parents=True)
    config = Config(tmp_path / "config.json")
    config.set("no_dark", True)
    config.set("temperature_precision", 0.25)
    siril = Mock()
    monkeypatch.setattr(Siril, "create_with_defaults", lambda: siril)

    light_processor = LightProcessor.from_config(
        session_dir,
        dark_library_path=str(tmp_path / "missing-dark-library"),
        output_dir=tmp_path / "out",
        work_dir=tmp_path / "work",
    )

    assert light_processor.calibration_processor.use_dark is False
    assert light_processor.calibration_processor.temp_precision == 0.25
    assert light_processor.calibration_processor.dark_library_path == str(
        tmp_path / "missing-dark-library"
    )
    assert light_processor.siril is siril
    assert light_processor.calibration_processor.siril is siril


def test_master_flat_processor_rejects_empty_sequence(tmp_path):
    siril = Mock()
    processor = MasterFlatProcessor(
        siril, tmp_path, CalibrationProfile(), keep_intermediate=False
    )

    with pytest.raises(ValueError, match="aucune image"):
        processor.post_process(
            tmp_path / "flat.fit",
            tmp_path / "master_flat",
            args=Namespace(
                sequence_name="flat_group",
                flat_files=[],
                flat_dark_path=None,
                group_key="group",
                dry_run=False,
            ),
        )

    siril.run_commands.assert_not_called()


def test_generate_siril_script_rebuilds_calibrated_sequence(tmp_path):
    calibration = SequenceCalibrationProcessor(
        Mock(),
        tmp_path / "work",
    )

    script = _format_commands(calibration._generate_commands(
        sequence_name="light_seq",
        dark_path="/tmp/master_dark.fit",
        flat_path="/tmp/master_flat.fit",
        stack_params={"method": "average", "rejection": "sigma", "rejection_low": 2.5, "rejection_high": 3.0},
    ))

    assert "convert pp_light_seq" not in script
    assert "register pp_light_seq" not in script
    assert "stack r_pp_light_seq" not in script


def test_single_frame_group_uses_calibrate_single_on_converted_image(tmp_path):
    """Image nommée avec son extension : le point de « T0.0 » n'en tient pas lieu pour Siril."""
    calibration = SequenceCalibrationProcessor(Mock(), tmp_path / "work")

    operations = calibration._generate_commands(
        sequence_name="light_T0.0_E60",
        dark_path="/darks/master_dark.fit",
        flat_path="/flats/master_flat.fit",
        stack_params={"drizzle": "on"},
        single_frame=True,
    )

    calibrate = operations[3]
    assert calibrate.name == "calibrate_single"
    assert calibrate.arguments == (
        "light_T0.0_E60_00001.fits", "-dark=/darks/master_dark.fit",
        "-flat=/flats/master_flat.fit", "-cc=dark", "-cfa", "-equalize_cfa",
    )
    assert operations[1].name == "convert"


def test_generate_flat_master_script_stacks_calibrated_sequence_without_reconvert(tmp_path):
    processor = MasterFlatProcessor(
        Mock(),
        tmp_path / "work",
        CalibrationProfile(),
    )

    script = _format_commands(processor._generate_commands(
        sequence_name="flat_seq",
        output_base=tmp_path / "work" / "master_flat",
        dark_path="/tmp/master_dark.fit",
    ))

    assert "calibrate flat_seq -dark=/tmp/master_dark.fit -cc=dark -cfa" in script
    assert "convert pp_flat_seq" not in script
    assert "stack pp_flat_seq median -norm=mul -out=" in script


def test_export_calibrated_outputs_from_process_copies_only_pp_sequence(tmp_path):
    processor = SequenceCalibrationProcessor(
        Mock(),
        tmp_path / "work",
    )

    process_dir = tmp_path / "work" / "process"
    process_dir.mkdir(parents=True)
    for index in range(1, 4):
        (process_dir / f"light_seq_{index:05d}.fits").write_bytes(b"raw")
        fits.writeto(process_dir / f"pp_light_seq_{index:05d}.fits", np.full((4,4), index, dtype=np.float32))
    (process_dir / "pp_other_seq_00001.fits").write_bytes(b"other")

    calibrated_output_dir = tmp_path / "calibrated"
    processor.export_calibrated_outputs("light_seq", calibrated_output_dir)

    exported = sorted(path.name for path in calibrated_output_dir.glob("*.fits"))

    assert exported == [
        "pp_light_seq_00001.fits",
        "pp_light_seq_00002.fits",
        "pp_light_seq_00003.fits",
    ]
    assert all(not (calibrated_output_dir / name).is_symlink() for name in exported)
    seq = calibrated_output_dir / "pp_light_seq_.seq"
    assert seq.exists()
    assert "I 3 1" in seq.read_text()
    import shutil
    shutil.rmtree(process_dir)
    assert all(fits.getdata(calibrated_output_dir / name).shape == (4,4) for name in exported)


@pytest.mark.parametrize('disable_flats', [False, True])
def test_light_process_wrapper_runs_dry_run_pipeline(
    tmp_path: Path,
    light_process_sh: Path,
    light_process_env: dict[str, str],
    disable_flats: bool,
) -> None:
    """Le lanceur simule la calibration avec ou sans les flats présents."""
    session_dir = tmp_path / "M33" / "20260101_e180"
    light_dir = session_dir / "light"
    light_dir.mkdir(parents=True)
    _write_fits_frame(light_dir / "light_001.fit", "Light")
    flat_dir = session_dir / "Flat"
    flat_dir.mkdir()
    _write_fits_frame(flat_dir / "flat_001.fit", "Flat", exptime=0.1)

    dark_lib = tmp_path / "dark_lib"
    dark_lib.mkdir()
    _write_fits_frame(dark_lib / "master_dark.fit", "dark")
    _qualify(dark_lib / "master_dark.fit")

    command = [
        str(light_process_sh),
        str(session_dir),
        "--dark-lib",
        str(dark_lib),
        "--output",
        str(tmp_path / "out"),
        "--work-dir",
        str(tmp_path / "work"),
        "--dry-run",
        "--log-level",
        "INFO",
    ]

    if disable_flats:
        command.append('--no-flat')
    result = subprocess.run(
        command,
        cwd=light_process_sh.parent.parent,
        env=light_process_env,
        text=True,
        capture_output=True,
        check=False,
    )

    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert Path(result.args[0]).name == "lightProcess.sh"
    assert "[DRY-RUN]" in output
    assert "Sous-session stats" in output
    assert "Sous-sessions calibrées avec succès: 1/1" in output
    if disable_flats:
        assert 'Flats désactivés' in output
        assert 'Création du master flat' not in output
    assert not list((tmp_path / 'out').rglob('calibration_settings.json'))

    session_log = tmp_path / "work" / "20260101_e180" / "01_calibration" / "01_session" / "20260101_e180" / "20260101_e180_lightProcess.log"
    assert session_log.exists()
    assert "Début du traitement de la sous-session" in session_log.read_text(encoding="utf-8")


@pytest.mark.parametrize('reject_percent,retained,effective', [(0, 3, 6), (50, 2, 2)])
@pytest.mark.parametrize('method,roundness,platesolve', [
    ('average', '1.8k', None), ('average', 'none', True), ('median', '1.8k', False),
])
@pytest.mark.parametrize("flat_layout", [False, True])
def test_stack_selection_only_after_registration(tmp_path, monkeypatch, method, roundness, platesolve, reject_percent, retained, effective, simulated_registered_sequence, flat_layout):
    import json
    import lib.drizzle as drizzle
    from lib.siril import SirilSequence
    from lib.quality_filter import quality_mask

    sources = [tmp_path / f'source_{i}.fits' for i in range(4)]
    for source in sources:
        _write_fits_frame(source, 'Light')
    calls = []
    selections = []
    def observed_selection(rows, cfg, included=None, audit=None):
        selections.append(len(rows))
        return quality_mask(rows, cfg, included, audit=audit)
    monkeypatch.setattr(drizzle, 'quality_mask', observed_selection)

    class DummySiril:
        @staticmethod
        def create_with_defaults():
            return DummySiril()

        def run_commands(self, script_content, working_dir, name=None):
            directory = Path(working_dir)
            from lib.siril import Siril
            script_content = _format_commands(Siril.prepare_commands(script_content))
            calls.append(name)
            assert 'setext fits' in script_content
            assert '-filter-wfwhm' not in script_content
            assert '-filter-round' not in script_content
            if name == '01_registration':
                assert not selections
                inputs = sorted(directory.glob('target_name_*.fits'))
                initial = SirilSequence.read(directory / 'target_name_.seq')
                assert len(initial.images) == 4
                assert len(inputs) == 4  # No rejection or duplication before registration.
                assert 'convert ' not in script_content
                assert script_content.index('setext fits') < script_content.index('seqfindstar target_name_')
                # Simulate Siril saving astrometry under its configured extension.
                for source in inputs:
                    pixels = source.read_bytes()
                    destination = source.with_suffix('.fits' if 'setext fits' in script_content else '.fit')
                    destination.unlink(missing_ok=True)
                    destination.write_bytes(pixels)
                assert 'seqfindstar target_name_' in script_content
                assert 'register target_name_ -2pass -transf=affine' in script_content
                assert 'seqplatesolve' not in script_content
                assert 'seqapplyreg' not in script_content and '\nstack ' not in script_content
                (directory/'target_name_.seq').write_text(
                    "S 'target_name_' 1 4 4 3 0 6 0 0 0\n"
                    + ''.join(f'I {i+1} 1\n' for i in range(4))
                    + ''.join(f'R0 {f} {f} .9 1 0 200 H 1 0 {i*.2} 0 1 0 0 0 1\n'
                              for i, f in enumerate([2,3,4,20])))
            elif name == '04_realign':
                framing = 'min'
                assert f'seqapplyreg target_name_ -filter-included -framing={framing}' in script_content
                assert 'register r_target_name_ -2pass -transf=affine' in script_content
                assert '\nstack ' not in script_content
                simulated_registered_sequence(directory, 'target_name_', 'r_target_name_')
            elif name == '04_applyreg':
                assert 'seqapplyreg r_target_name_ -filter-included -framing=min' in script_content
                simulated_registered_sequence(directory, 'r_target_name_', 'r_r_target_name_')
            elif name == '04_astrometry':
                assert selections == [4]
                selected = SirilSequence.read(directory / 'r_target_name_.seq')
                assert len(selected.images) == retained
                assert all(image.included for image in selected.images)
                return False  # Exercer le repli global sur les seules survivantes.
            elif name == '04_astrometry_fallback':
                selected = SirilSequence.read(directory / 'r_target_name_.seq')
                assert len(selected.images) == retained
                assert all(image.included for image in selected.images)
                assert '-selected' in script_content and '-disto=' not in script_content
            elif name == '06_final_astrometry':
                assert calls.index('04_stacking') < calls.index(name)
                return False  # Un échec final conserve le stack.
            elif name == '04_stacking':
                assert selections == [4]
                assert 'seqapplyreg' not in script_content
                assert '\nregister ' not in script_content
                assert '-maximize' not in script_content
                stack_method = 'median' if method == 'median' else 'rej w 3.0 5.0'
                assert f'stack r_r_target_name_ {stack_method} -output_norm -out=' in script_content
                report = json.loads((tmp_path/'out/target_name_combined.drizzle.json').read_text())
                assert report['quality_selection']['independent_retained'] == retained
                assert report['quality_selection']['effective_stack_entries'] == effective
                assert [r['fwhm_multiplicity'] for r in report['frames']] == ([3,2,1] if retained == 3 else [1,1])
                assert '-out=' + str(tmp_path/'out/target_name_combined.fits') in script_content
                (tmp_path/'out/target_name_combined.fits').touch()
            else:
                raise AssertionError(name)
            return True

    stacker = SessionStackingProcessor(siril=DummySiril())
    cfg = dict(method=method, roundness_filter=roundness, fwhm_filter='1.8k',
               fwhm_reject_percent=reject_percent, fwhm_weighted=True, fwhm_weight_max_extra=2,
               drizzle='off')
    if platesolve is not None:
        cfg['enable_stack_platesolve'] = platesolve
    before = {source: source.read_bytes() for source in sources}
    report = {}
    calibration = tmp_path / "work/01_calibration"
    marker = calibration / "01_session/calibrated.fits"
    marker.parent.mkdir(parents=True)
    marker.write_bytes(b"preserved")
    for name in ("input", "output"):
        directory = calibration / name
        directory.mkdir()
        (directory / "preserved.txt").write_text("preserved")
    result = stacker.stack_outputs(
        sources,
        tmp_path / "out",
        tmp_path / "work",
        "target_name",
        cfg,
        stack_report=report,
        force_stacking=flat_layout,
        stack_work_dir=calibration if flat_layout else None,
    )
    assert {source: source.read_bytes() for source in sources} == before
    assert not list((tmp_path / "work").rglob("02_inputs"))
    assert marker.read_bytes() == b"preserved"
    if flat_layout:
        for name in ("input", "output"):
            assert (calibration / name / "preserved.txt").read_text() == "preserved"
        assert (calibration / "05_stacking").is_dir()
        assert not (calibration / "stack").exists()
    assert result == tmp_path/'out/target_name_combined.fits'
    expected = ['01_registration', '04_realign']
    if platesolve is not False:
        expected.extend(['04_astrometry', '04_astrometry_fallback'])
    expected.extend(['04_applyreg', '04_stacking', '06_final_astrometry'])
    assert calls == expected
    assert selections == [4]
    assert report['total_input'] == 4
    assert report['kept_unique_for_stack'] == retained
    assert report['kept_effective_for_stack'] == effective


def test_stacking_processor_force_cleans_previous_artifacts(tmp_path):
    source_a = tmp_path / "source_a.fits"
    source_b = tmp_path / "source_b.fits"
    _write_fits_frame(source_a, "Light")
    _write_fits_frame(source_b, "Light")

    output_dir = tmp_path / "out"
    output_dir.mkdir(parents=True, exist_ok=True)
    work_dir = tmp_path / "work"

    target_name = "target_name"
    session_stack_dir = work_dir / target_name / "stacking"
    stale_file = session_stack_dir / "stale.marker"
    stale_file.parent.mkdir(parents=True, exist_ok=True)
    stale_file.write_text("old")

    stale_output_fit = output_dir / f"{target_name}_combined.fit"
    stale_output_fit.write_bytes(b"old-fit")

    class DummySiril:
        @staticmethod
        def create_with_defaults():
            return DummySiril()

        def run_commands(self, script_content, working_dir, name=None):
            script_content = _format_commands(script_content)
            assert not stale_file.exists()
            assert not stale_output_fit.exists()
            return False

    result = SessionStackingProcessor(siril=DummySiril()).stack_outputs(
        [source_a, source_b],
        output_dir,
        work_dir,
        target_name,
        {
            "method": "average",
            "rejection": "sigma",
            "rejection_low": 3.0,
            "rejection_high": 3.0,
        },
        force_stacking=True,
    )
    assert result is None


@pytest.mark.parametrize("params, expected", [
    ({"rejection": "sigma", "rejection_low": 3.0, "rejection_high": 4.0}, ("s", "3.0", "4.0")),
    ({"rejection": "linear", "rejection_low": 2.0, "rejection_high": 2.5}, ("l", "2.0", "2.5")),
    ({"rejection": "winsor", "rejection_low": 3.0, "rejection_high": 5.0}, ("w", "3.0", "5.0")),
    ({"rejection": "percentile", "rejection_low": 0.2, "rejection_high": 0.1}, ("p", "0.2", "0.1")),
    ({}, ("w", "3.0", "5.0")),
])
def test_stack_command_passes_rejection_type_and_thresholds(tmp_path, monkeypatch, params, expected):
    """La méthode choisie atteint Siril ; défaut winsorisé 3/5 contre l'anneau sombre (#68)."""
    import lib.drizzle

    sources = [tmp_path / "a.fits", tmp_path / "b.fits"]
    for source in sources:
        _write_fits_frame(source, "Light")
    captured = []
    monkeypatch.setattr(lib.drizzle, "run_stack",
                        lambda *args, **kwargs: captured.append(args[8]) or False)

    SessionStackingProcessor(siril=Mock()).stack_outputs(
        sources, tmp_path / "out", tmp_path / "work", "M33", {"method": "average", **params})

    assert captured[0].name == "stack"
    assert tuple(str(value) for value in captured[0].arguments[1:5]) == ("rej", *expected)


def test_stack_command_refuses_unknown_rejection_type(tmp_path, monkeypatch):
    """Un nom de rejet inconnu n'est pas remplacé en silence par le défaut de Siril."""
    import lib.drizzle

    sources = [tmp_path / "a.fits", tmp_path / "b.fits"]
    for source in sources:
        _write_fits_frame(source, "Light")
    monkeypatch.setattr(lib.drizzle, "run_stack", Mock(return_value=False))

    with pytest.raises(ValueError, match="Méthode de rejet inconnue"):
        SessionStackingProcessor(siril=Mock()).stack_outputs(
            sources, tmp_path / "out", tmp_path / "work", "M33",
            {"method": "average", "rejection": "gesd"})
    lib.drizzle.run_stack.assert_not_called()


@pytest.mark.parametrize("flags, valid", [
    (["--rejection-method", "percentile"], False),
    (["--rejection-method", "percentile", "--rejection-param1", "0.2",
      "--rejection-param2", "0.1"], True),
    (["--rejection-method", "percentile", "--stack-method", "median"], True),
    ([], True),
])
def test_stack_parameters_refuse_percentile_thresholds_siril_rejects(tmp_path, flags, valid):
    """Seuils percentile hors de ]0, 1] : refus avant la calibration, pas dans Siril."""
    from lib.config import Config

    config = Config(tmp_path / "settings.json")
    parser = argparse.ArgumentParser()
    config.register(SessionStackingProcessor, parser)
    args = config.parse_args(parser, flags)
    if valid:
        assert SessionStackingProcessor.stack_parameters(args)["rejection_high"] == args.rejection_param2
    else:
        with pytest.raises(ValueError, match="compris entre 0 et 1"):
            SessionStackingProcessor.stack_parameters(args)


def test_stacking_processor_rebuilds_transient_stack_dirs(tmp_path):
    source_a = tmp_path / "source_a.fits"
    source_b = tmp_path / "source_b.fits"
    _write_fits_frame(source_a, "Light")
    _write_fits_frame(source_b, "Light")

    output_dir = tmp_path / "out"
    work_dir = tmp_path / "work"
    target_name = "M33"
    session_stack_dir = work_dir / target_name / "stacking"
    input_dir = session_stack_dir / "input"
    output_stack_dir = session_stack_dir / "output"

    input_dir.mkdir(parents=True)
    output_stack_dir.mkdir(parents=True)
    (input_dir / "M33_999.fits").write_bytes(b"old-input")
    (output_stack_dir / "M33_999.fits").write_bytes(b"old-convert")
    (output_stack_dir / "r_M33_999.fits").write_bytes(b"old-register")
    (session_stack_dir / "M33_stacking.log").write_text("keep log")
    (session_stack_dir / "stack_M33").write_text("old script")

    class DummySiril:
        @staticmethod
        def create_with_defaults():
            return DummySiril()

        def run_commands(self, script_content, working_dir, name=None):
            script_content = _format_commands(script_content)
            assert name == "01_registration"
            assert not (input_dir / "M33_999.fits").exists()
            assert not (output_stack_dir / "M33_999.fits").exists()
            assert not (output_stack_dir / "r_M33_999.fits").exists()
            assert (session_stack_dir / "M33_stacking.log").exists()
            prepared_inputs = sorted(path.name for path in (session_stack_dir / "02_registration").glob("M33_*.fits"))
            assert prepared_inputs == ["M33_001.fits", "M33_002.fits"]
            return False

    result = SessionStackingProcessor(siril=DummySiril()).stack_outputs(
        [source_a, source_b],
        output_dir,
        work_dir,
        target_name,
        {
            "method": "average",
            "rejection": "sigma",
            "rejection_low": 3.0,
            "rejection_high": 3.0,
        },
    )
    assert result is None


def test_stacking_processor_post_process_reuses_single_calibrated_image(tmp_path):
    source = tmp_path / "calibrated.fits"
    source.touch()
    report = {}
    stacker = SessionStackingProcessor(siril=Mock())

    result = stacker.post_process(
        input_path=source,
        output_path=tmp_path / "out" / "target_combined.fits",
        args=Namespace(
            output_files=[source],
            work_dir=tmp_path / "work",
            target_name="target",
            stack_params={},
            force_stacking=False,
            stack_report=report,
        ),
    )

    assert result == {
        "status": "ok",
        "input_image": str(source),
        "output_image": str(source),
    }


def test_stacking_processor_requires_execution_context(tmp_path):
    stacker = SessionStackingProcessor(siril=Mock())

    with pytest.raises(ValueError, match="Paramètres d'exécution"):
        stacker.post_process(
            input_path=tmp_path / "input.fits",
            output_path=tmp_path / "output.fits",
            args=Namespace(),
        )


def test_stacking_processor_filters_incompatible_and_unreadable_fits(tmp_path):
    stacker = SessionStackingProcessor(siril=Mock())
    matching = [tmp_path / f"matching_{index}.fits" for index in range(2)]
    incompatible = tmp_path / "incompatible.fits"
    unreadable = tmp_path / "unreadable.fits"
    for path in matching:
        fits.writeto(path, np.ones((4, 4), dtype=np.float32))
    fits.writeto(incompatible, np.ones((5, 5), dtype=np.float32))
    unreadable.write_text("not a FITS file")

    kept, stats = stacker._filter_compatible_stack_inputs(
        [*matching, incompatible, unreadable]
    )

    assert kept == matching
    assert stats == {
        "rejected_incompatible_layout": 1,
        "rejected_unreadable_layout": 1,
    }


def test_stacking_processor_keeps_unreadable_files_if_no_layout_can_be_read(
    tmp_path,
):
    stacker = SessionStackingProcessor(siril=Mock())
    files = [tmp_path / "one.fits", tmp_path / "two.fits"]
    for path in files:
        path.write_text("not a FITS file")

    kept, stats = stacker._filter_compatible_stack_inputs(files)

    assert kept == files
    assert stats == {
        "rejected_incompatible_layout": 0,
        "rejected_unreadable_layout": 0,
    }


def test_calibrated_sequence_preserves_siril_selection(tmp_path):
    from lib.light_calibration import SequenceCalibrationProcessor

    source=tmp_path/'process';source.mkdir()
    output=tmp_path/'export';output.mkdir()
    original="S 'pp_light_' 1 2 1 5 0 4 0\nL 1\nI 1 1\nI 2 0\n"
    (source/'pp_light_.seq').write_text(original)
    result = SequenceCalibrationProcessor.save_calibrated_sequence(
        'light', output, source
    )
    assert result.read_text()==original
    assert not result.is_symlink()
    (source/'pp_light_.seq').unlink()
    assert result.read_text()==original


def test_calibrated_sequence_uses_actual_indices_and_rgb_layers(tmp_path):
    from lib.light_calibration import SequenceCalibrationProcessor

    for index in (2,5):
        fits.writeto(tmp_path/f'pp_light_{index:05d}.fit', np.ones((3,4,4), dtype=np.float32))
    result = SequenceCalibrationProcessor.save_calibrated_sequence(
        'light', tmp_path
    )
    assert "S 'pp_light_' 2 2 2 5 0 4 0" in result.read_text()
    assert 'L 3\nI 2 1\nI 5 1\n' in result.read_text()


def test_list_calibrated_outputs_is_owned_by_sequence_processor(tmp_path):
    from lib.light_calibration import SequenceCalibrationProcessor

    expected = tmp_path / "pp_light_00001.fit"
    ignored = tmp_path / "light_00001.fit"
    expected.touch()
    ignored.touch()

    assert SequenceCalibrationProcessor.list_calibrated_outputs(tmp_path) == [
        expected
    ]


def test_flat_option_priorities_persistence_and_snapshots(tmp_path: Path) -> None:
    """CLI > JSON > défaut et sauvegarde explicite s'appliquent au mode flats."""
    import argparse
    import json
    from lib.config import Config

    path = tmp_path / 'config.json'
    config = Config(path)
    parser = argparse.ArgumentParser()
    config.add_arguments(parser)
    config.register(LightProcessor, parser)
    assert config.parse_args(parser, ['session']).use_flat is True
    config.set('use_flat', False)
    parser = argparse.ArgumentParser()
    config.add_arguments(parser)
    config.register(LightProcessor, parser)
    assert config.parse_args(parser, ['session']).use_flat is False
    args = config.parse_args(parser, ['session', '--flat'])
    config.bind_parameters(args)
    first = SequenceCalibrationProcessor(Mock(), tmp_path)
    assert first.use_flat is True
    args = config.parse_args(parser, ['session', '--no-flat'])
    config.bind_parameters(args)
    second = SequenceCalibrationProcessor(Mock(), tmp_path)
    assert second.use_flat is False
    assert second.calibration.use_flat is False
    assert first.use_flat is True
    assert config.save_requested(args)
    assert not path.exists()
    args.save_config = True
    assert config.save_requested(args)
    assert json.loads(path.read_text())['use_flat'] is False


@pytest.mark.parametrize('supplied', [False, True])
def test_from_config_applies_flat_override(
    tmp_path: Path, supplied: bool,
) -> None:
    """La fabrique transmet les flats configurés et accepte une surcharge locale."""
    from lib.config import Config

    session = tmp_path / 'session'
    (session / 'Light').mkdir(parents=True)
    config = Config(tmp_path / 'settings.json')
    config.set('use_flat', False)
    siril = Mock()
    options = dict(siril=siril, output_dir=tmp_path / 'out', work_dir=tmp_path / 'work')
    first = LightProcessor.from_config(session, **options)
    assert first.calibration_processor.use_flat is False
    child = SequenceCalibrationProcessor(siril, tmp_path)
    if supplied:
        options['calibration_processor'] = child
    second = LightProcessor.from_config(session, use_flat=True, **options)
    assert second.calibration_processor.use_flat is True
    assert second.calibration_processor.calibration.use_flat is True
    assert first.calibration_processor.use_flat is False


@pytest.mark.parametrize('use_flat, marker, expected', [
    (True, None, True), (False, None, False),
    (True, '{"use_flat": true}', True), (False, '{"use_flat": false}', True),
    (True, '{"use_flat": false}', False), (False, '{"use_flat": true}', False),
    (False, 'invalid', False), (True, '[]', False), (True, '{}', False),
])
def test_flat_calibration_cache_requires_compatible_settings(
    tmp_path: Path, use_flat: bool, marker: str | None, expected: bool,
) -> None:
    """Un cache historique, incompatible ou invalide suit les règles de reprise."""
    processor = SequenceCalibrationProcessor(
        Mock(), tmp_path, args=Namespace(use_flat=use_flat),
    )
    if marker is not None:
        (tmp_path / 'calibration_settings.json').write_text(marker)
    assert processor.flat_cache_matches(tmp_path) is expected


@pytest.mark.parametrize('layers', [1, 3])
@pytest.mark.parametrize('copy_fallback', [False, True])
def test_direct_stack_sequence_preserves_sources(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    layers: int, copy_fallback: bool,
) -> None:
    """Prépare mono/RGB sans conversion, par liens ou copies, sans toucher aux FITS."""
    from lib.siril import SirilSequence

    sources = [tmp_path / f'frame_{index}.fits' for index in range(2)]
    shape = (8, 8) if layers == 1 else (layers, 8, 8)
    for index, source in enumerate(sources):
        fits.writeto(source, np.full(shape, index, dtype=np.float32))
    before = {source: source.read_bytes() for source in sources}
    if copy_fallback:
        def fail_symlink(self: Path, target: Path) -> None:
            """Simule un système de fichiers sans liens symboliques."""
            raise OSError('symlinks unavailable')
        monkeypatch.setattr(Path, 'symlink_to', fail_symlink)

    def inspect_preparation(
        script: str, working_dir: str, name: str | None = None,
    ) -> bool:
        """Contrôle la séquence effectivement préparée avant tout appel Siril."""
        script = _format_commands(script)
        directory = Path(working_dir)
        assert directory.name == '02_registration'
        assert 'convert ' not in script
        sequence = SirilSequence.read(directory / 'target_.seq')
        assert len(sequence.images) == 2
        assert f'L {layers}' in (directory / 'target_.seq').read_text()
        for image, source in zip(sequence.images, sources):
            assert image.filename.read_bytes() == before[source]
            assert image.filename.is_symlink() is not copy_fallback
        return False

    siril = Mock()
    siril.run_commands.side_effect = inspect_preparation
    result = SessionStackingProcessor(siril=siril).stack_outputs(
        sources, tmp_path / 'out', tmp_path / 'work', 'target',
    )
    assert result is None
    siril.run_commands.assert_called_once()
    assert {source: source.read_bytes() for source in sources} == before


def _session_master(treatment: LightProcessor, dark: Path) -> Path:
    """Copie de master attendue pour un dark seul dans son groupe."""
    from lib.fits_info import FitsInfo

    key = FitsInfo(str(dark)).group_key(treatment.calibration_processor.temp_precision)
    return treatment.session_master_dark_dir / f"{key}.fit"


@pytest.mark.parametrize("directory_name", ["dark", "Dark"])
def test_single_local_dark_without_library(
    tmp_path: Path, directory_name: str, caplog: pytest.LogCaptureFixture,
) -> None:
    """Un dark seul dans son groupe devient master de session ; la source reste intacte.

    La copie reçoit les métadonnées thermiques de son unique contributeur.
    """
    caplog.set_level("INFO")
    from lib.fits_info import FitsInfo

    (tmp_path / "light").mkdir()
    light = tmp_path / "light" / "light.fit"
    _write_fits_frame(light, "Light")
    directory = tmp_path / directory_name
    directory.mkdir()
    dark = directory / "dark.FITS"
    _write_fits_frame(dark, "Dark")
    original = dark.read_bytes()
    calibration = SequenceCalibrationProcessor(
        Mock(), tmp_path / "work",
        dark_library_path=str(tmp_path / "missing-library"),
        args=Namespace(no_dark=False, temperature_precision=0.5),
    )
    treatment = LightProcessor(
        tmp_path, tmp_path / "out", tmp_path / "work", siril=Mock(),
        calibration_processor=calibration,
    )
    expected = _session_master(treatment, dark)
    assert treatment.build_session_master_darks() == [expected]
    log = tmp_path / "work" / "dark_process" / "master_dark.log"
    assert "Pose dark unique retenue comme master" in log.read_text(encoding="utf-8")
    assert treatment.find_matching_master_dark(FitsInfo(str(light))) == expected
    with fits.open(expected) as copied, fits.open(dark) as source:
        assert np.array_equal(copied[0].data, source[0].data)
        header = copied[0].header
    assert (header["TEMPMIN"], header["TEMPMAX"], header["NDARKS"]) == (-10.0, -10.0, 1)
    assert dark.read_bytes() == original


@pytest.mark.parametrize(
    "local_case", ["matching", "exposure", "temperature", "light", "invalid",
                   "multiple", "empty", "non_fits", "disabled", "gain",
                   "camera", "binning", "stackcmd", "gain_lower", "gain_higher",
                   "offset"],
)
def test_local_dark_selection_and_library_fallback(
    tmp_path: Path, local_case: str,
) -> None:
    """Le master de session est prioritaire seulement s'il est compatible.

    Les fichiers non FITS ou d'un autre type sont ignorés à la compilation ;
    un master incompatible laisse la place à la bibliothèque.
    """
    from lib.fits_info import FitsInfo

    (tmp_path / "light").mkdir()
    light = tmp_path / "light" / "light.fit"
    _write_fits_frame(light, "Light")
    directory = tmp_path / "dark"
    directory.mkdir()
    dark = directory / "dark.fit"
    if local_case != "empty":
        _write_fits_frame(
            dark, "Light" if local_case == "light" else "Dark",
            exptime=60.0 if local_case == "exposure" else 180.0,
            temperature=0.0 if local_case == "temperature" else -10.0,
        )
    if local_case in ("gain", "camera", "binning", "stackcmd",
                      "gain_lower", "gain_higher", "offset"):
        key, value = {
            "gain": ("GAIN", 200),
            "gain_lower": ("GAIN", 124),
            "gain_higher": ("GAIN", 126),
            "camera": ("INSTRUME", "OtherCamera"),
            "binning": ("XBINNING", 2),
            "stackcmd": ("STACKCMD", "different"),
            "offset": ("OFFSET", 35),
        }[local_case]
        with fits.open(dark, mode="update") as hdus:
            hdus[0].header[key] = value
        if local_case == "offset":
            with fits.open(light, mode="update") as hdus:
                hdus[0].header["OFFSET"] = 0
        if local_case == "stackcmd":
            with fits.open(light, mode="update") as hdus:
                hdus[0].header["STACKCMD"] = "reference"
    if local_case == "invalid":
        dark.write_text("invalid FITS")
    elif local_case == "multiple":
        (directory / "notes.txt").write_text("second file")
    elif local_case == "non_fits":
        dark.rename(directory / "dark.txt")
    library = tmp_path / "library"
    library.mkdir()
    master = library / "master.fit"
    _write_fits_frame(master, "Dark")
    _qualify(master)
    calibration = SequenceCalibrationProcessor(
        Mock(), tmp_path / "work", dark_library_path=str(library),
        args=Namespace(no_dark=local_case == "disabled", temperature_precision=0.5),
    )
    treatment = LightProcessor(
        tmp_path, tmp_path / "out", tmp_path / "work", siril=Mock(),
        calibration_processor=calibration,
    )
    treatment.build_session_master_darks()
    expected = (
        _session_master(treatment, dark)
        if local_case in ("matching", "gain_lower", "gain_higher", "multiple")
        else master
    )
    if local_case == "disabled":
        expected = None
    assert treatment.find_matching_master_dark(FitsInfo(str(light))) == expected


def test_missing_dark_warning_reports_offset(tmp_path: Path, caplog) -> None:
    """Un dark d'offset différent est refusé et l'avertissement cite l'offset."""
    from lib.fits_info import FitsInfo

    (tmp_path / "light").mkdir()
    light = tmp_path / "light" / "light.fit"
    _write_fits_frame(light, "Light")
    with fits.open(light, mode="update") as hdus:
        hdus[0].header["OFFSET"] = 0
    library = tmp_path / "library"
    library.mkdir()
    _write_fits_frame(library / "master.fit", "Dark")
    _qualify(library / "master.fit")
    with fits.open(library / "master.fit", mode="update") as hdus:
        hdus[0].header["OFFSET"] = 35
    calibration = SequenceCalibrationProcessor(
        Mock(), tmp_path / "work", dark_library_path=str(library),
        args=Namespace(no_dark=False, temperature_precision=0.5),
    )
    treatment = LightProcessor(
        tmp_path, tmp_path / "out", tmp_path / "work", siril=Mock(),
        calibration_processor=calibration,
    )

    assert treatment.find_matching_master_dark(FitsInfo(str(light))) is None
    assert "Offset=0" in caplog.text


def _legacy_calibrated_dir(root: Path, offsets: list[object]) -> tuple[Path, Path]:
    """Dossier calibré nommé sans offset, et son nom attendu avec la clé actuelle."""
    from lib.fits_info import FitsInfo
    root.mkdir(parents=True, exist_ok=True)
    reference = root / "reference.fit"
    _write_fits_frame(reference, "Light")
    legacy_key = FitsInfo(str(reference)).group_key()
    with fits.open(reference, mode="update") as hdul:
        hdul[0].header["OFFSET"] = 35
    current_key = FitsInfo(str(reference)).group_key()
    reference.unlink()
    legacy = root / f"20260101_e180_{legacy_key}_calibrated"
    legacy.mkdir()
    for index, offset in enumerate(offsets, 1):
        path = legacy / f"pp_light_{legacy_key}_{index:05d}.fit"
        _write_fits_frame(path, "Light")
        if offset is not None:
            with fits.open(path, mode="update") as hdul:
                hdul[0].header["OFFSET"] = offset
    return legacy, root / f"20260101_e180_{current_key}_calibrated"


def test_legacy_calibrated_dir_takes_the_offset_key(tmp_path: Path) -> None:
    """Poses d'un même offset : le dossier prend le nom de la clé actuelle."""
    legacy, expected = _legacy_calibrated_dir(tmp_path / "out", [35, 35])

    planned = SequenceCalibrationProcessor.normalize_calibrated_dir_names(
        tmp_path / "out", dry_run=True)
    assert planned == [(legacy, expected)] and legacy.is_dir()

    assert SequenceCalibrationProcessor.normalize_calibrated_dir_names(tmp_path / "out") == [
        (legacy, expected)]
    assert expected.is_dir() and not legacy.exists()
    assert len(SequenceCalibrationProcessor.list_calibrated_outputs(expected)) == 2
    assert SequenceCalibrationProcessor.normalize_calibrated_dir_names(tmp_path / "out") == []


@pytest.mark.parametrize("case", ["target_exists", "mixed_offsets"])
def test_legacy_calibrated_dir_is_set_aside_without_deletion(tmp_path: Path, case: str) -> None:
    """Nom déjà pris ou offsets mélangés : écarté de la collecte, jamais supprimé."""
    legacy, expected = _legacy_calibrated_dir(
        tmp_path / "out", [35, 35] if case == "target_exists" else [35, 40])
    if case == "target_exists":
        expected.mkdir()
    obsolete = legacy.with_name(legacy.name + SequenceCalibrationProcessor.OBSOLETE_SUFFIX)

    assert SequenceCalibrationProcessor.normalize_calibrated_dir_names(tmp_path / "out") == [
        (legacy, obsolete)]
    assert len(SequenceCalibrationProcessor.list_calibrated_outputs(obsolete)) == 2
    assert [d.name for d in (tmp_path / "out").rglob("*_calibrated")] == (
        [expected.name] if case == "target_exists" else [])


def test_calibrated_dir_without_offset_keeps_its_name(tmp_path: Path) -> None:
    """Sans OFFSET dans les poses, la clé actuelle est déjà celle du dossier."""
    legacy, _ = _legacy_calibrated_dir(tmp_path / "out", [None])
    empty = tmp_path / "out" / "20260101_e180_X_T-10.0_E180_G125_B1x1_calibrated"
    empty.mkdir()

    assert SequenceCalibrationProcessor.normalize_calibrated_dir_names(tmp_path / "out") == []
    assert legacy.is_dir() and empty.is_dir()
    assert SequenceCalibrationProcessor.normalize_calibrated_dir_names(tmp_path / "absent") == []


def test_light_process_plans_legacy_calibrated_dir_rename(
    tmp_path: Path,
    light_process_sh: Path,
    light_process_env: dict[str, str],
) -> None:
    """Le traitement d'une session renomme l'ancien dossier avant la calibration."""
    session_dir = tmp_path / "M33" / "20260101_e180"
    (session_dir / "light").mkdir(parents=True)
    _write_fits_frame(session_dir / "light" / "light_001.fit", "Light")
    dark_lib = tmp_path / "dark_lib"
    dark_lib.mkdir()
    _write_fits_frame(dark_lib / "master_dark.fit", "dark")
    _qualify(dark_lib / "master_dark.fit")
    output = tmp_path / "out" / "20260101_e180" / "01_calibration" / "01_session" / "20260101_e180"
    legacy, expected = _legacy_calibrated_dir(output, [35])

    result = subprocess.run(
        [str(light_process_sh), str(session_dir), "--dark-lib", str(dark_lib),
         "--output", str(tmp_path / "out"), "--work-dir", str(tmp_path / "work"),
         "--dry-run", "--no-flat", "--log-level", "INFO"],
        cwd=light_process_sh.parent.parent, env=light_process_env,
        text=True, capture_output=True, check=False,
    )

    log = result.stdout + result.stderr
    assert result.returncode == 0, log
    assert f"Renommage prévu du dossier calibré (offset ajouté à la clé de groupe) : {legacy} -> {expected}" in log
    assert legacy.is_dir() and not expected.exists()


@pytest.mark.parametrize("with_sequence", [True, False])
def test_renamed_calibrated_dir_is_reusable(tmp_path: Path, with_sequence: bool) -> None:
    """Poses et séquence prennent le préfixe de la nouvelle clé : la réutilisation les trouve."""
    from lib.siril import SirilSequence
    legacy, expected = _legacy_calibrated_dir(tmp_path / "out", [35, 35])
    legacy_key = legacy.name.removeprefix("20260101_e180_").removesuffix("_calibrated")
    current_key = expected.name.removeprefix("20260101_e180_").removesuffix("_calibrated")
    if with_sequence:
        sequence = SequenceCalibrationProcessor.save_calibrated_sequence(f"light_{legacy_key}", legacy)
        stored = SirilSequence.read(sequence)
        stored.images[1].included = False
        stored.write()

    SequenceCalibrationProcessor.normalize_calibrated_dir_names(tmp_path / "out")

    assert all(current_key in p.name for p in expected.iterdir())
    names = [f"pp_light_{current_key}_.seq", f"pp_light_{current_key}.seq"]
    if with_sequence:
        kept = next(expected / n for n in names if (expected / n).exists())
        renamed = SirilSequence.read(kept)
        assert renamed.name == f"pp_light_{current_key}_"
        assert [i.included for i in renamed.images] == [True, False]
        assert all(i.filename.exists() for i in renamed.images)
    else:
        rebuilt = SequenceCalibrationProcessor.save_calibrated_sequence(f"light_{current_key}", expected)
        assert len(SirilSequence.read(rebuilt).images) == 2


def test_light_process_refuses_invalid_rejection_before_purging_target(
    tmp_path: Path,
    light_process_sh: Path,
    light_process_env: dict[str, str],
) -> None:
    """Seuils percentile refusés par Siril : arrêt au lancement, cible non purgée."""
    session_dir = tmp_path / "M33" / "20260101_e180"
    (session_dir / "light").mkdir(parents=True)
    _write_fits_frame(session_dir / "light" / "light_001.fit", "Light")
    marker = tmp_path / "out" / "20260101_e180" / "garder.txt"
    marker.parent.mkdir(parents=True)
    marker.write_text("travail précédent")

    result = subprocess.run(
        [str(light_process_sh), str(session_dir), "--output", str(tmp_path / "out"),
         "--work-dir", str(tmp_path / "work"), "--no-dark", "--no-flat", "--purge-target",
         "--rejection-method", "percentile"],
        cwd=light_process_sh.parent.parent, env=light_process_env,
        text=True, capture_output=True, check=False,
    )

    assert result.returncode == 2, result.stdout + result.stderr
    assert "compris entre 0 et 1" in result.stderr
    assert marker.read_text() == "travail précédent"


def _master_at(directory: Path, name: str, temperature: float | tuple[float, float],
               qualified: bool = True) -> Path:
    """Master dark d'offset 0 ; une paire donne les extrêmes de ses darks.

    La température nominale (``CCD-TEMP``) est alors le milieu des extrêmes.
    """
    low, high = temperature if isinstance(temperature, tuple) else (temperature, temperature)
    path = directory / name
    _write_fits_frame(path, "Dark", temperature=round((low + high) / 2, 1))
    with fits.open(path, mode="update") as hdus:
        hdus[0].header["OFFSET"] = 0
    return _qualify(path, low, high) if qualified else path


@pytest.mark.parametrize(("light_temp", "masters", "expected"), [
    (-9.6, {"a_m10.fit": -10.0}, "a_m10.fit"),
    (-9.6, {"a_m10.fit": -10.0, "b_m9.fit": -9.0}, "a_m10.fit"),
    (-9.6, {"a_m10.fit": -10.0, "z_m95.fit": -9.5}, "z_m95.fit"),
    (-9.6, {"b_m10.fit": -10.0, "a_m92.fit": -9.2}, "a_m92.fit"),
    # Tolérance de 1,0 °C, borne incluse, comparée en décimal exact.
    (-9.6, {"a_m86.fit": -8.6}, "a_m86.fit"),
    (-9.6, {"a_m85.fit": -8.5}, None),
    # Nominal à 0,4 °C, mais un dark contributeur à 1,1 °C : refusé (EXG-001).
    (-9.6, {"a_large.fit": (-10.7, -9.9)}, None),
    (-9.6, {"a_large.fit": (-10.7, -9.9), "b_serre.fit": (-10.5, -10.3)}, "b_serre.fit"),
])
def test_master_compatible_with_every_contributing_dark(
    tmp_path: Path, light_temp: float, masters: dict[str, object], expected: str | None,
) -> None:
    """Chaque dark contributeur est à 1 °C au plus du light ; le plus proche l'emporte."""
    from lib.fits_info import FitsInfo

    (tmp_path / "light").mkdir()
    light = tmp_path / "light" / "light.fit"
    _write_fits_frame(light, "Light", temperature=light_temp)
    with fits.open(light, mode="update") as hdus:
        hdus[0].header["OFFSET"] = 0
    library = tmp_path / "library"
    library.mkdir()
    for name, temperature in masters.items():
        _master_at(library, name, temperature)
    calibration = SequenceCalibrationProcessor(
        Mock(), tmp_path / "work", dark_library_path=str(library),
        args=Namespace(no_dark=False, temperature_precision=0.5),
    )
    treatment = LightProcessor(
        tmp_path, tmp_path / "out", tmp_path / "work", siril=Mock(),
        calibration_processor=calibration,
    )

    found = treatment.find_matching_master_dark(FitsInfo(str(light)))
    assert found == (library / expected if expected else None)


def test_master_without_thermal_metadata_is_refused(
    tmp_path: Path, caplog: pytest.LogCaptureFixture,
) -> None:
    """Un master sans bornes thermiques n'est jamais qualifié, même à la bonne température."""
    from lib.fits_info import FitsInfo

    caplog.set_level("INFO")
    (tmp_path / "light").mkdir()
    light = tmp_path / "light" / "light.fit"
    _write_fits_frame(light, "Light", temperature=-10.0)
    with fits.open(light, mode="update") as hdus:
        hdus[0].header["OFFSET"] = 0
    library = tmp_path / "library"
    library.mkdir()
    _master_at(library, "ancien.fit", -10.0, qualified=False)
    calibration = SequenceCalibrationProcessor(
        Mock(), tmp_path / "work", dark_library_path=str(library),
        args=Namespace(no_dark=False))
    treatment = LightProcessor(tmp_path, tmp_path / "out", tmp_path / "work", siril=Mock(),
                               calibration_processor=calibration)

    assert treatment.find_matching_master_dark(FitsInfo(str(light))) is None
    assert "ancien.fit" in caplog.text and "métadonnées thermiques absentes" in caplog.text


@pytest.mark.parametrize(("flat_temps", "found"), [
    ((-9.0, -11.0), True),
    ((-8.9, -10.0), False),
])
def test_flat_dark_covers_every_flat(
    tmp_path: Path, flat_temps: tuple[float, ...], found: bool,
) -> None:
    """Le dark des flats doit convenir à tous les flats ; il n'y a pas de scission."""
    from lib.fits_info import FitsInfo

    (tmp_path / "light").mkdir()
    reference = tmp_path / "flat.fit"
    _write_fits_frame(reference, "Flat", temperature=flat_temps[0])
    level = tmp_path / "masters"
    level.mkdir()
    master = _master_at(level, "flat_dark.fit", -10.0)
    with fits.open(reference, mode="update") as hdus:
        hdus[0].header["OFFSET"] = 0
    calibration = SequenceCalibrationProcessor(
        Mock(), tmp_path / "work", dark_library_path="", args=Namespace(no_dark=False))
    treatment = LightProcessor(tmp_path, tmp_path / "out", tmp_path / "work", siril=Mock(),
                               calibration_processor=calibration, dark_levels=[level])

    result = treatment.find_matching_master_dark(
        FitsInfo(str(reference)), levels=[level], temperatures=flat_temps)
    assert result == (master if found else None)


def _calibration_run(tmp_path: Path, light_temps: tuple[float, ...],
                     masters: dict[str, tuple[float, float]]) -> tuple[LightProcessor, list, list]:
    """Traitement à 1 °C dont la calibration Siril est simulée.

    Returns
    -------
    tuple
        Traitement, ``FitsInfo`` des lights et appels de calibration
        ``(clé, master, températures)``.
    """
    from lib.fits_info import FitsInfo

    (tmp_path / "light").mkdir()
    infos = []
    for index, temperature in enumerate(light_temps):
        path = tmp_path / "light" / f"light_{index}.fit"
        _write_fits_frame(path, "Light", temperature=temperature)
        with fits.open(path, mode="update") as hdus:
            hdus[0].header["OFFSET"] = 0
        infos.append(FitsInfo(str(path)))
    library = tmp_path / "library"
    library.mkdir()
    for name, extremes in masters.items():
        _master_at(library, name, extremes)
    calibration = SequenceCalibrationProcessor(
        Mock(), tmp_path / "work", dark_library_path=str(library),
        args=Namespace(no_dark=False, use_flat=False, temperature_precision=1.0))
    calls = []

    def calibrate(light, output_dir, args):
        """Enregistre la calibration demandée et simule ses sorties."""
        temperatures = [FitsInfo(str(path)).temperature() for path in args.light_files]
        calls.append((args.group_key, Path(args.master_dark_path).name, temperatures))
        return {"outputs": [str(output_dir / f"pp_{args.sequence_name}_00001.fit")]}

    calibration.post_process = calibrate
    treatment = LightProcessor(tmp_path, tmp_path / "out", tmp_path / "work", siril=Mock(),
                               calibration_processor=calibration)
    treatment._init_session_stats()
    return treatment, infos, calls


@pytest.mark.parametrize(("masters", "calls", "rejected", "success"), [
    # Un master couvre tout le groupe : il est préféré à la scission.
    ({"a.fit": (-11.4, -11.4), "b.fit": (-8.6, -8.6), "c.fit": (-10.0, -10.0)},
     [("G", "c.fit", [-10.4, -9.6])], 0, True),
    # Aucun master commun : un sous-groupe par master, extrêmes revérifiés.
    ({"a.fit": (-11.4, -11.4), "b.fit": (-8.6, -8.6)},
     [("G_D1", "a.fit", [-10.4]), ("G_D2", "b.fit", [-9.6])], 0, True),
    # Le light sans master reste non calibré et compté.
    ({"a.fit": (-11.4, -11.4)}, [("G_D1", "a.fit", [-10.4])], 1, True),
    ({}, [], 2, False),
])
def test_light_group_is_split_between_compatible_masters(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, masters: dict, calls: list,
    rejected: int, success: bool,
) -> None:
    """EXG-032 : groupe entier, sinon scission par master ; jamais de master incompatible."""
    caplog.set_level("INFO")
    treatment, infos, seen = _calibration_run(tmp_path, (-10.4, -9.6), masters)

    assert treatment.process_light_group("G", infos, {}) is success
    assert seen == calls
    assert treatment.session_stats["rejected_no_matching_dark"] == rejected
    assert treatment.session_stats["kept_for_stacking"] == 2 - rejected
    for key, master, _ in calls:
        assert f"master={tmp_path / 'library' / master}" in caplog.text
        assert (tmp_path / "out" / f"{tmp_path.name}_{key}_calibrated") in \
            treatment.planned_calibrated_dirs
    if calls:
        assert "tolérance=1.0 °C décision=acceptée" in caplog.text
    if rejected and calls:
        assert "Light sans master dark compatible" in caplog.text
    elif rejected:
        assert "Aucun master dark correspondant" in caplog.text


def test_light_with_unreadable_temperature_is_not_calibrated(tmp_path: Path) -> None:
    """Une température de light invalide interdit toute calibration automatique du groupe."""
    treatment, infos, seen = _calibration_run(tmp_path, (-10.0, -10.0),
                                              {"a.fit": (-10.0, -10.0)})
    infos[1].temperature_value = float("nan")

    assert treatment.process_light_group("G", infos, {}) is False
    assert seen == []
    assert treatment.session_stats["rejected_no_matching_dark"] == 2


def test_unplanned_calibrated_dirs_are_set_aside(tmp_path: Path) -> None:
    """Les dossiers calibrés hors du plan courant sortent de la collecte, sans suppression."""
    treatment, infos, _ = _calibration_run(tmp_path, (-10.0,), {"a.fit": (-10.0, -10.0)})
    out = tmp_path / "out"
    stale = out / f"{tmp_path.name}_ancienne_clé_calibrated"
    stale.mkdir(parents=True)
    (stale / "pp_light_00001.fit").write_text("pose")
    (out / f"{stale.name}.obsolete").mkdir()

    assert treatment.process_light_group("G", infos, {}) is True
    current = out / f"{tmp_path.name}_G_calibrated"
    current.mkdir()
    assert treatment.set_aside_unplanned_calibrated_dirs(dry_run=True) == [
        (stale, out / f"{stale.name}.obsolete-2")]
    assert stale.is_dir()
    treatment.set_aside_unplanned_calibrated_dirs()

    assert not stale.exists() and current.is_dir()
    assert (out / f"{stale.name}.obsolete-2" / "pp_light_00001.fit").read_text() == "pose"
    assert sorted(path.name for path in out.glob("*_calibrated")) == [current.name]


def test_compatible_local_dark_wins_over_closer_library_master(tmp_path: Path) -> None:
    """Le master de session compatible reste prioritaire, même plus éloigné en température."""
    from lib.fits_info import FitsInfo

    (tmp_path / "light").mkdir()
    light = tmp_path / "light" / "light.fit"
    _write_fits_frame(light, "Light", temperature=-9.6)
    with fits.open(light, mode="update") as hdus:
        hdus[0].header["OFFSET"] = 0
    (tmp_path / "dark").mkdir()
    local = _master_at(tmp_path / "dark", "local.fit", -10.0)
    library = tmp_path / "library"
    library.mkdir()
    _master_at(library, "proche.fit", -9.6)
    calibration = SequenceCalibrationProcessor(
        Mock(), tmp_path / "work", dark_library_path=str(library),
        args=Namespace(no_dark=False, temperature_precision=0.5),
    )
    treatment = LightProcessor(tmp_path, tmp_path / "out", tmp_path / "work", siril=Mock(),
                               calibration_processor=calibration)

    treatment.build_session_master_darks()
    assert treatment.find_matching_master_dark(FitsInfo(str(light))) == _session_master(
        treatment, local)


@pytest.mark.parametrize(("available", "expected"), [
    ({"session": -10.0, "panel": -9.6, "root": -9.6}, "session"),
    ({"panel": -10.0, "root": -9.6}, "panel"),
    ({"panel_exposure": -9.6, "root": -10.0}, "root"),
    ({"panel": -11.0, "root": -12.0}, "library"),
    ({}, "library"),
])
def test_dark_levels_are_searched_from_session_to_library(
    tmp_path: Path, available: dict[str, float], expected: str,
) -> None:
    """Le premier niveau doté d'un master compatible l'emporte, même moins proche en température."""
    from lib.config import Config
    from lib.fits_info import FitsInfo

    Config(tmp_path / "config.json")
    session = tmp_path / "M31/north/n1"
    (session / "light").mkdir(parents=True)
    light = session / "light" / "light.fit"
    _write_fits_frame(light, "Light", temperature=-9.6)
    with fits.open(light, mode="update") as hdus:
        hdus[0].header["OFFSET"] = 0
    levels = {name: tmp_path / "out" / name for name in ("panel", "root")}
    paths = {}
    for name, temperature in available.items():
        if name == "session":
            (session / "dark").mkdir()
            paths[name] = _master_at(session / "dark", "raw.fit", temperature)
            continue
        level = name.removesuffix("_exposure")
        levels[level].mkdir(parents=True, exist_ok=True)
        paths[level] = _master_at(levels[level], f"{name}.fit", temperature)
        if name.endswith("_exposure"):
            with fits.open(paths[level], mode="update") as hdus:
                hdus[0].header["EXPTIME"] = 60.0
    library = tmp_path / "library"
    library.mkdir()
    paths["library"] = _master_at(library, "library.fit", -9.6)
    calibration = SequenceCalibrationProcessor(
        Mock(), tmp_path / "work", dark_library_path=str(library),
        args=Namespace(no_dark=False, temperature_precision=0.5),
    )
    treatment = LightProcessor(
        session, tmp_path / "out/session", tmp_path / "work/session", siril=Mock(),
        calibration_processor=calibration, dark_levels=[levels["panel"], levels["root"]],
    )
    treatment.build_session_master_darks()
    if expected == "session":
        paths["session"] = _session_master(treatment, paths["session"])
    assert treatment.find_matching_master_dark(FitsInfo(str(light))) == paths[expected]


def test_upper_dark_levels_replace_missing_library(tmp_path: Path) -> None:
    """Sans bibliothèque, un niveau supérieur suffit à valider la session."""
    session = tmp_path / "s1"
    (session / "light").mkdir(parents=True)
    level = tmp_path / "out/master_dark"
    level.mkdir(parents=True)
    calibration = SequenceCalibrationProcessor(
        Mock(), tmp_path / "work", dark_library_path=str(tmp_path / "missing"),
        args=Namespace(no_dark=False, temperature_precision=0.5),
    )
    LightProcessor(session, tmp_path / "out/s1", tmp_path / "work/s1", siril=Mock(),
                   calibration_processor=calibration, dark_levels=[level])
    with pytest.raises(ValueError, match="librairie de darks"):
        LightProcessor(session, tmp_path / "out/s1", tmp_path / "work/s1", siril=Mock(),
                       calibration_processor=calibration)


def test_calibration_sources_detect_a_flat_replaced_in_place(tmp_path):
    """Un flat remplacé sous le même nom change l'empreinte et impose la recalibration."""
    flat = tmp_path / "flat_001.fits"
    flat.write_bytes(b"a" * 16)
    first = SequenceCalibrationProcessor.calibration_sources(None, [flat], None)
    calibrated = tmp_path / "group_calibrated"
    calibrated.mkdir()
    (calibrated / "calibration_settings.json").write_text(
        __import__("json").dumps({"sources": first}), encoding="utf-8")
    assert SequenceCalibrationProcessor.sources_match(calibrated, first)
    flat.write_bytes(b"b" * 32)
    second = SequenceCalibrationProcessor.calibration_sources(None, [flat], None)
    assert second["flat_files"][0]["path"] == str(flat.resolve())
    assert second != first
    assert not SequenceCalibrationProcessor.sources_match(calibrated, second)


class _CountingFlatProcessor:
    """Remplace MasterFlatProcessor : compte les constructions du master."""

    calls = 0
    fail = False
    work_dir = None

    def post_process(self, input_path, output_base, args):
        if _CountingFlatProcessor.fail:
            raise RuntimeError("Siril a échoué")
        _CountingFlatProcessor.calls += 1
        output = Path(f"{output_base}.fits")
        output.write_bytes(b"m" * _CountingFlatProcessor.calls)
        return {"output_image": str(output)}


def test_level_master_flat_reuse_rebuild_force_and_failure(tmp_path, monkeypatch):
    """Réutilisé à empreinte égale ; reconstruit si un flat change, une fois par traitement avec --force."""
    monkeypatch.setattr(_CountingFlatProcessor, "calls", 0)
    monkeypatch.setattr(_CountingFlatProcessor, "fail", False)
    processor = SequenceCalibrationProcessor(Mock(), tmp_path / "work")
    processor.master_flat_processor = _CountingFlatProcessor()
    flat = tmp_path / "flat" / "flat_001.fits"
    flat.parent.mkdir()
    flat.write_bytes(b"a" * 16)
    base = tmp_path / "master_flat" / "master_flat_G"
    work = tmp_path / "flat_process"
    work.mkdir()

    def build(**options):
        return processor.level_master_flat([flat], None, "flat_G", base, work, "G", **options)

    master = build()
    assert _CountingFlatProcessor.calls == 1 and master.is_file()
    assert build() == master and _CountingFlatProcessor.calls == 1
    flat.write_bytes(b"b" * 32)
    build()
    assert _CountingFlatProcessor.calls == 2
    rebuilt: set[str] = set()
    build(force=True, rebuilt=rebuilt)
    build(force=True, rebuilt=rebuilt)
    assert _CountingFlatProcessor.calls == 3
    build(force=True, rebuilt=set())  # traitement suivant : nouvelle reconstruction
    assert _CountingFlatProcessor.calls == 4
    flat.write_bytes(b"c" * 64)
    _CountingFlatProcessor.fail = True
    with pytest.raises(RuntimeError):
        build()
    assert not Path(f"{base}.json").exists()


def test_stack_is_rebuilt_after_a_calibrated_dir_is_set_aside(tmp_path):
    """Un dossier écarté après le stack impose sa reconstruction (poses retirées)."""
    import os
    import time

    stack = tmp_path / "stack_combined.fits"
    stack.write_bytes(b"s")
    kept = tmp_path / "A_calibrated"
    kept.mkdir()
    old = time.time() - 1000
    os.utime(kept, (old, old))
    set_aside = tmp_path / "B_calibrated"
    set_aside.mkdir()
    future = time.time() + 1000
    os.utime(stack, (future, future))
    set_aside = set_aside.rename(tmp_path / "B_calibrated.obsolete")
    assert not LightProcessor._should_rebuild_stack(stack, [kept], [set_aside])
    past = time.time() - 100
    os.utime(stack, (past, past))
    assert LightProcessor._should_rebuild_stack(stack, [kept], [set_aside])
    assert not LightProcessor._should_rebuild_stack(stack, [kept])


def test_stack_inputs_must_match_exactly(tmp_path: Path) -> None:
    """La réutilisation d’un stack exige la liste exacte de ses poses."""
    stack = tmp_path / "stack_combined.fits"
    inputs = [tmp_path / "pp_b.fit", tmp_path / "pp_a.fit"]
    assert not LightProcessor._stack_inputs_match(stack, inputs)
    LightProcessor._write_stack_inputs(stack, inputs)
    assert LightProcessor._stack_inputs_match(stack, list(reversed(inputs)))
    assert not LightProcessor._stack_inputs_match(stack, inputs[:1])
    assert not LightProcessor._stack_inputs_match(stack, [*inputs, tmp_path / "pp_c.fit"])
    LightProcessor._stack_inputs_path(stack).write_text("{")
    assert not LightProcessor._stack_inputs_match(stack, inputs)


@pytest.mark.parametrize("unreadable", [False, True])
def test_single_calibrated_frame_fails_when_r_gb_extraction_is_expected(tmp_path, unreadable):
    """Avec un profil à extraction R/GB, une pose unique n'est pas un composite.

    Couvre la pose unique d'emblée et celle qui reste après le tri des
    dispositions FITS : aucun empilement, aucun fichier publié, erreur qualifiée.
    """
    import lib.drizzle

    source = tmp_path / "a.fits"
    _write_fits_frame(source, "Light")
    files = [source]
    if unreadable:
        broken = tmp_path / "b.fits"
        broken.write_text("not a FITS file")
        files.append(broken)
    report: dict[str, object] = {}
    setting = {"strategy": "r-gb-extraction", "components": {"red": "Ha", "blue_green": "OIII"}}
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(lib.drizzle, "run_stack", Mock(return_value=True))
        result = SessionStackingProcessor(siril=Mock()).stack_outputs(
            files, tmp_path / "out", tmp_path / "work", "M33",
            {"method": "average", "multiband_filter": setting}, stack_report=report)
        lib.drizzle.run_stack.assert_not_called()
    assert result is None
    assert report["extraction_error"] == "single_exposure"
    if unreadable:
        assert report["rejected_unreadable_layout"] == 1
