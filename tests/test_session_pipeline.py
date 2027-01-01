"""Orchestration CLI : calibration par sous-session, stack par session, mosaïque."""
import importlib.util
import argparse
import logging
from contextlib import contextmanager, nullcontext
from collections.abc import Callable
import sys
from pathlib import Path
from types import ModuleType
from unittest.mock import Mock
from typing import Iterator

import pytest

from lib.postprocess import PostProcessingProcessor
from lib.type_defs import ConfigValue, JSONReport

PipelineFixture = tuple[
    ModuleType, Callable[..., int], Mock, Mock, dict[Path, list[Path]],
]
PostprocessCalls = list[tuple[Path, Path, argparse.Namespace]]


@pytest.fixture
def pipeline(tmp_path, monkeypatch):
    import lib.lightprocessor as processing
    import lib.light_stacking as stacking
    import lib.mosaic as mosaic
    from lib.config import Config
    from lib.siril import Siril

    spec = importlib.util.spec_from_file_location('light_process_cli', Path(__file__).parents[1] / 'bin/lightProcess.py')
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)
    monkeypatch.setattr(cli.CompletionSound, "play", Mock())
    monkeypatch.setattr(cli, 'PowerGuard', nullcontext)
    class TestConfig(Config):
        def __init__(self):
            super().__init__(str(tmp_path / 'config.json'))

    monkeypatch.setattr(cli, 'Config', TestConfig)
    monkeypatch.setattr(cli, 'setup_logging', lambda level: None)
    monkeypatch.setattr(Siril, 'configure_defaults', Mock())
    calibrated = {}

    class Processor(processing.LightProcessor):
        def __init__(self, session_dir, output_dir, **kwargs):
            self.session_dir = session_dir
            directory = output_dir / 'group_calibrated'
            directory.mkdir(parents=True, exist_ok=True)
            self.outputs = [directory / f'pp_light_{i}.fits' for i in range(2)]
            for path in self.outputs:
                path.touch()
            calibrated[session_dir] = self.outputs

        def process_session(self, params):
            return True

        def get_session_stats(self):
            return {}

        def get_output_files(self):
            return self.outputs

    def stack(**kwargs):
        result = kwargs['output_path']
        result.parent.mkdir(parents=True, exist_ok=True)
        result.touch()
        return {'status': 'ok', 'output_image': str(result)}

    stack_mock = Mock(side_effect=stack)
    mosaic_mock = Mock()
    mosaic_mock.return_value.add_arguments.side_effect = mosaic.Mosaic().add_arguments
    mosaic_mock.return_value.parameter_persistence = mosaic.Mosaic.parameter_persistence
    mosaic_mock.return_value.config_keys = {}
    mosaic_mock.return_value.config_path_parameters = set()
    mosaic_output = tmp_path / 'mosaic.fits'
    mosaic_output.touch()
    mosaic_mock.return_value.post_process.return_value = {'output_image': str(mosaic_output)}
    monkeypatch.setattr(processing, 'LightProcessor', Processor)
    monkeypatch.setattr(stacking.SessionStackingProcessor, 'post_process', stack_mock)
    class TestMosaic(mosaic.Mosaic):
        """Déclare les options réelles et simule seulement l’exécution."""

        def __new__(cls, *args, **kwargs):
            """Retourne le double de traitement sans créer de fichiers réels."""
            return mosaic_mock(*args, **kwargs)

    monkeypatch.setattr(mosaic, 'Mosaic', TestMosaic)

    def run(
        roots: list[Path], *options: str, use_postprocess_default: bool = False,
    ) -> int:
        """Isole le stacking, sauf si le test demande le vrai défaut d’enchaînement.

        Les options explicites restent prioritaires sur --no-postprocess utilisé
        pour les tests de calibration et mosaïque avec fichiers factices.
        """
        isolation = [] if use_postprocess_default else ["--no-postprocess"]
        monkeypatch.setattr(sys, 'argv', ['lightProcess.py', *map(str, roots), '--no-dark', '--output', str(tmp_path / 'out'), '--work-dir', str(tmp_path / 'work'), *isolation, *options])
        cli.CompletionSound.play.reset_mock()
        status = cli.main()
        simulated = "--dry-run" in options or "-D" in options
        assert cli.CompletionSound.play.call_count == (1 if status == 0 and not simulated else 0)
        return status

    return cli, run, stack_mock, mosaic_mock, calibrated


def make_session(tmp_path, name, count):
    root = tmp_path / name
    children = [root] if count == 0 else [root / f'night_{i}' for i in range(count)]
    for child in children:
        (child / 'light').mkdir(parents=True)
    return root, children


def make_mosaic(tmp_path, panels, name='field'):
    """Crée <name>/<panneau>/... ; retourne la racine et les panneaux triés par nom."""
    root = tmp_path / name
    paths = [make_session(root, panel, count)[0] for panel, count in panels]
    return root, sorted(paths, key=lambda path: path.name.lower())


@pytest.mark.parametrize('count', [0, 1, 3])
@pytest.mark.parametrize('force', [False, True])
def test_every_session_is_stacked_with_all_its_calibrations(
    tmp_path, pipeline, count, force, caplog: pytest.LogCaptureFixture,
):
    """Empile ensemble les sous-sessions et consigne le stack au niveau session."""
    caplog.set_level('INFO')
    cli, run, stack, mosaic, calibrated = pipeline
    root, children = make_session(tmp_path, 'field', count)
    from lib.acquisition_tree import AcquisitionTree
    assert AcquisitionTree.discover(root, False).sessions == tuple(children)
    assert run([root], *(['--force-stacking'] if force else [])) == 0
    stack.assert_called_once()
    assert (tmp_path / "out/field/index.html").is_file()
    assert (tmp_path / "work/field/index.html").is_file()
    call = stack.call_args.kwargs
    stack_args = call['args']
    assert call['output_path'] == tmp_path / 'out/field/01_calibration/stack_combined.fits'
    assert set(stack_args.output_files) == {path for child in children for path in calibrated[child]}
    stack_log = tmp_path / 'work/field/01_calibration/stacking.log'
    assert 'Début du stacking : field' in stack_log.read_text(encoding='utf-8')
    for child in children:
        child_work_dir = tmp_path / 'work/field/01_calibration/01_session' / child.name
        child_stack_log = child_work_dir / f'{child.name}_stacking.log'
        child_calibration_log = child_work_dir / f'{child.name}_lightProcess.log'
        assert not child_stack_log.exists()
        if child_calibration_log.exists():
            assert 'Début du stacking : field' not in child_calibration_log.read_text(
                encoding='utf-8',
            )
    mosaic.return_value.post_process.assert_not_called()


def test_mosaic_uses_only_one_stack_per_input_session(tmp_path, pipeline):
    _, run, stack, mosaic, calibrated = pipeline
    root, roots = make_mosaic(tmp_path, [('north', 0), ('south', 1), ('east', 3)])
    assert run([root], '--mosaic', '--output-name', 'field') == 0
    assert stack.call_count == 3
    call = mosaic.return_value.post_process.call_args.kwargs
    args = mosaic.return_value.set_from_args.call_args.args[0]
    assert 'args' not in call
    inputs = [call['input_path'], *args.mosaic_inputs]
    assert call['output_path'] == tmp_path / 'out/field/02_mosaic/mosaic.json'
    assert args.mosaic_name == 'field'
    assert args.output_dir == tmp_path / 'out/field/02_mosaic'
    assert args.work_dir == tmp_path / 'out/field/02_mosaic'
    assert args.mosaic_directory == tmp_path / 'out/field/02_mosaic'
    for files in calibrated.values():
        assert all(path.is_relative_to(tmp_path / 'out/field/01_calibration') for path in files)
    for panel, stack_call in zip(roots, stack.call_args_list, strict=True):
        assert stack_call.kwargs['args'].work_dir == tmp_path / f'work/field/01_calibration/{panel.name}'
    assert args.siril_mode == 'flatpak'
    mosaic.return_value.add_arguments.assert_not_called()
    assert inputs == [tmp_path / f'out/field/01_calibration/{panel.name}/stack_combined.fits' for panel in roots]
    assert not set(inputs).intersection(path for files in calibrated.values() for path in files)
    mosaic.return_value.post_process.assert_called_once()
    mosaic.return_value.create_mosaic.assert_not_called()


@pytest.mark.parametrize('panels', [None, [('north', 1)]])
def test_mosaic_without_two_panels_is_rejected(tmp_path, pipeline, panels):
    """Une racine de session unique ou un seul panneau ne forment pas une mosaïque."""
    _, run, stack, mosaic, calibrated = pipeline
    root = (make_session(tmp_path, 'field', 0)[0] if panels is None
            else make_mosaic(tmp_path, panels)[0])
    assert run([root], '--mosaic', '--output-name', 'field') == 1
    assert not calibrated
    stack.assert_not_called()
    mosaic.return_value.post_process.assert_not_called()


@pytest.mark.parametrize('failure', [None, RuntimeError('Siril failed')])
def test_failed_stack_is_not_replaced_by_calibrations_in_mosaic(tmp_path, pipeline, failure):
    _, run, stack, mosaic, _ = pipeline
    root, roots = make_mosaic(tmp_path, [(name, 1) for name in ['north', 'south']])
    stack.side_effect = [
        {'status': 'failed', 'output_image': None}
        if failure is None
        else failure,
        {'status': 'ok', 'output_image': str(tmp_path / 'south_combined.fits')},
    ]
    assert run([root], '--mosaic', '--output-name', 'field') == 1
    assert stack.call_count == 2
    mosaic.return_value.post_process.assert_not_called()


def test_dry_run_never_executes_stack_or_mosaic(tmp_path, pipeline):
    _, run, stack, mosaic, _ = pipeline
    root, roots = make_mosaic(tmp_path, [(name, 1) for name in ['north', 'south']])
    assert run([root], '--mosaic', '--output-name', 'field', '--dry-run') == 0
    stack.assert_not_called()
    mosaic.return_value.post_process.assert_not_called()


def test_mosaic_accepts_cached_session_stacks(
    tmp_path: Path, pipeline: PipelineFixture, monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Les stacks repris annoncent la réutilisation sans annoncer les sous-étapes."""
    import lib.drizzle as drizzle
    caplog.set_level("INFO")
    cli, run, stack, mosaic, _ = pipeline
    import lib.lightprocessor as processing
    root, roots = make_mosaic(tmp_path, [(name, 1) for name in ['north', 'south']])
    expected = []
    for panel in roots:
        result = tmp_path / f'out/field/01_calibration/{panel.name}/stack_combined.fits'
        result.parent.mkdir(parents=True)
        result.touch()
        from lib.output_layout import OutputLayout
        OutputLayout.write_summary(result.parent / 'source.json', {'source': str(panel.resolve())})
        expected.append(result)
    monkeypatch.setattr(drizzle, 'cache_matches', lambda *args: True)
    monkeypatch.setattr(
        processing.LightProcessor,
        "_should_rebuild_stack",
        classmethod(lambda cls, *args: False),
    )
    monkeypatch.setattr(
        processing.LightProcessor,
        "_stack_inputs_match",
        classmethod(lambda cls, *args: True),
    )
    assert run([root], '--mosaic', '--output-name', 'field') == 0
    stack.assert_not_called()
    call = mosaic.return_value.post_process.call_args.kwargs
    args = mosaic.return_value.set_from_args.call_args.args[0]
    assert 'args' not in call
    assert [call['input_path'], *args.mosaic_inputs] == expected
    for panel in roots:
        log_path = tmp_path / f"work/field/01_calibration/{panel.name}/stacking.log"
        log = log_path.read_text(encoding="utf-8")
        assert f"Début du stacking : {panel.name}" in log
        assert f"Réutilisation du stack existant : {panel.name}" in log
        assert "Stacking — " not in log


def test_mosaic_failure_is_reported_as_failure(tmp_path, pipeline):
    _, run, stack, mosaic, _ = pipeline
    root, roots = make_mosaic(tmp_path, [(name, 1) for name in ['north', 'south']])
    mosaic.return_value.post_process.side_effect = RuntimeError('Siril failed')
    assert run([root], '--mosaic', '--output-name', 'field') == 1
    assert stack.call_count == 2
    mosaic.return_value.post_process.assert_called_once()


def test_mosaic_passes_automatic_name_and_siril_options(tmp_path, pipeline):
    _, run, _, mosaic, _ = pipeline
    root, _ = make_mosaic(tmp_path, [('north', 0), ('south', 0)], name='M31')
    assert run([root], '--mosaic', '--siril-mode', 'native', '--siril-path', '/custom/siril') == 0
    args = mosaic.return_value.set_from_args.call_args.args[0]
    assert args.mosaic_name == 'M31'
    assert args.siril_mode == 'native' and args.siril_path == '/custom/siril'


@pytest.mark.parametrize('method', ['rbf', 'polynomial'])
def test_mosaic_gradient_method_forwarded(tmp_path, pipeline, method):
    _, run, _, mosaic, _ = pipeline
    root, roots = make_mosaic(tmp_path, [(name, 0) for name in ['north', 'south']])
    assert run([root], '--mosaic', '--output-name', 'field', '--gradient-method', method) == 0
    assert mosaic.return_value.set_from_args.call_args.args[0].gradient_method == method


def test_mosaic_gradient_can_be_disabled_from_cli(tmp_path, pipeline):
    _, run, _, mosaic, _ = pipeline
    root, roots = make_mosaic(tmp_path, [(name, 0) for name in ['north', 'south']])
    assert run([root], '--mosaic', '--output-name', 'field', '--no-mosaic-gradient') == 0
    assert mosaic.return_value.set_from_args.call_args.args[0].mosaic_gradient is False


@pytest.mark.parametrize('mosaic_mode', [True, False])
@pytest.mark.parametrize('name', ['../escape', '..', 'bad/name', ''])
def test_invalid_output_name_fails_before_calibration(tmp_path, pipeline, name, mosaic_mode):
    """Un nom court invalide est refusé avec ou sans mosaïque, avant tout calcul."""
    _, run, stack, mosaic, calibrated = pipeline
    root, _ = make_mosaic(tmp_path, [(label, 0) for label in ['north', 'south']])
    options = ['--mosaic'] if mosaic_mode else []
    assert run([root], *options, '--output-name', name) == 1
    assert not calibrated and not (tmp_path / 'out').exists()
    stack.assert_not_called()


def test_output_name_renames_single_field_output(tmp_path, pipeline):
    """Hors mosaïque, le nom court remplace le nom du répertoire d'entrée en sortie."""
    _, run, stack, mosaic, _ = pipeline
    root, _ = make_session(tmp_path, 'Acquisitions_M33_2026', 2)
    assert run([root], '--output-name', 'M33') == 0
    assert stack.call_args.kwargs['output_path'] == (
        tmp_path / 'out/M33/01_calibration/stack_combined.fits')
    assert (tmp_path / 'out/M33/02_mosaic/image.fits').is_file()
    assert not (tmp_path / 'out/Acquisitions_M33_2026').exists()
    mosaic.return_value.post_process.assert_not_called()


@pytest.fixture
def postprocess_calls(monkeypatch: pytest.MonkeyPatch) -> PostprocessCalls:
    """Trace le processeur complet sans exécuter de moteurs sur les faux stacks."""
    from copy import deepcopy
    import shutil

    calls: PostprocessCalls = []

    def postprocess(
        self: PostProcessingProcessor, input_path: Path, output_path: Path,
        args: argparse.Namespace | None = None,
    ) -> JSONReport:
        """Publie une copie et capture l’instantané résolu lors de l’instanciation."""
        calls.append((input_path, output_path, deepcopy(self._get_args(args))))
        destination = output_path.with_suffix(".fits")
        shutil.copyfile(input_path, destination)
        return {"status": "SUCCESS", "output_image": str(destination)}

    monkeypatch.setattr(PostProcessingProcessor, "post_process", postprocess)
    return calls


def test_postprocess_each_final_stack_with_shared_parameters(
    tmp_path: Path, pipeline: PipelineFixture, postprocess_calls: PostprocessCalls,
) -> None:
    """Les stacks finaux reçoivent les options communes, sans traiter les calibrations."""
    _, run, stack, _, _ = pipeline
    roots = [make_session(tmp_path, name, 1)[0] for name in ("north",)]
    assert run(roots, "--postprocess", "--compute-backend", "cpu",
               "--ghs-chroma", "enhanced", "--ghs-dynamic-target", "0.8",
               "--photometry-object", "M33") == 0
    assert stack.call_count == len(postprocess_calls) == 1
    for root, (image, report, args) in zip(roots, postprocess_calls):
        assert image == tmp_path / "out" / root.name / "02_mosaic/image.fits"
        assert report == tmp_path / "out" / root.name / "07_color/postprocess.json"
        assert args.compute_backend == "cpu"
        assert args.ghs_chroma == "enhanced" and args.ghs_dynamic_target == 0.8
        assert args.photometry_object == "M33"
        assert args.enable_autoghs is True
        assert args.restoration_compare_chains is True
        assert image.is_file() and report.with_suffix(".fits").is_file()


def test_postprocess_only_final_mosaic(
    tmp_path: Path, pipeline: PipelineFixture, postprocess_calls: PostprocessCalls,
) -> None:
    """La mosaïque reçoit les stacks linéaires et son résultat est traité une fois."""
    _, run, stack, mosaic, _ = pipeline
    root, _ = make_mosaic(tmp_path, [(name, 0) for name in ("north", "south")])
    assert run([root], "--postprocess", "--mosaic", "--output-name", "field") == 0
    assert stack.call_count == 2 and len(postprocess_calls) == 1
    image, report, _ = postprocess_calls[0]
    assert image == tmp_path / "out/field/02_mosaic/image.fits"
    assert report == tmp_path / "out/field/07_color/postprocess.json"
    call = mosaic.return_value.post_process.call_args.kwargs
    assert call["input_path"].name == "stack_combined.fits"


@pytest.mark.parametrize("disabled", ["saved", "explicit", "dry-run"])
def test_postprocess_not_executed_when_disabled_or_simulated(
    tmp_path: Path, pipeline: PipelineFixture,
    postprocess_calls: PostprocessCalls, disabled: str,
) -> None:
    """La configuration, le CLI ou la simulation peuvent empêcher le calcul final."""
    import json

    _, run, _, _, _ = pipeline
    root, _ = make_session(tmp_path, "field", 0)
    options = []
    if disabled == "saved":
        (tmp_path / "config.json").write_text(json.dumps({"enable_postprocess": False}))
    elif disabled == "explicit":
        (tmp_path / "config.json").write_text(json.dumps({"enable_postprocess": True}))
        options = ["--no-postprocess"]
    elif disabled == "dry-run":
        options = ["--dry-run"]
    assert run([root], *options, use_postprocess_default=True) == 0
    assert not postprocess_calls


def test_postprocess_reused_stack(
    tmp_path: Path, pipeline: PipelineFixture,
    postprocess_calls: PostprocessCalls, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """La reprise d’un stack à jour enchaîne quand même le post-traitement demandé."""
    cli, run, stack, _, _ = pipeline
    import lib.lightprocessor as processing
    root, _ = make_session(tmp_path, "field", 0)
    image = tmp_path / "out/field/01_calibration/stack_combined.fits"
    image.parent.mkdir(parents=True)
    image.touch()
    monkeypatch.setattr("lib.drizzle.cache_matches", lambda *args: True)
    monkeypatch.setattr(
        processing.LightProcessor,
        "_should_rebuild_stack",
        classmethod(lambda cls, *args: False),
    )
    monkeypatch.setattr(
        processing.LightProcessor,
        "_stack_inputs_match",
        classmethod(lambda cls, *args: True),
    )
    assert run([root], "--postprocess") == 0
    stack.assert_not_called()
    assert len(postprocess_calls) == 1 and postprocess_calls[0][0] == tmp_path / "out/field/02_mosaic/image.fits"


def test_stack_with_other_inputs_is_rebuilt(
    tmp_path: Path, pipeline: PipelineFixture, monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Un stack à jour par ses dates mais fait d’autres poses est reconstruit."""
    caplog.set_level("INFO")
    _, run, stack, _, _ = pipeline
    import lib.lightprocessor as processing
    root, _ = make_session(tmp_path, "field", 0)
    image = tmp_path / "out/field/01_calibration/stack_combined.fits"
    image.parent.mkdir(parents=True)
    image.touch()
    processing.LightProcessor._write_stack_inputs(image, [tmp_path / "pp_other.fit"])
    monkeypatch.setattr("lib.drizzle.cache_matches", lambda *args: True)
    monkeypatch.setattr(
        processing.LightProcessor,
        "_should_rebuild_stack",
        classmethod(lambda cls, *args: False),
    )
    run([root])
    stack.assert_called()
    assert "poses différentes de celles du stack existant" in caplog.text


def test_failed_mosaic_never_postprocesses_panels(
    tmp_path: Path, pipeline: PipelineFixture, postprocess_calls: PostprocessCalls,
) -> None:
    """Un assemblage en erreur ne provoque aucun rendu des panneaux à sa place."""
    _, run, _, mosaic, _ = pipeline
    root, _ = make_mosaic(tmp_path, [(name, 0) for name in ("north", "south")])
    mosaic.return_value.post_process.side_effect = RuntimeError("mosaic failed")
    assert run([root], "--mosaic", "--output-name", "field", "--postprocess") == 1
    assert not postprocess_calls


@pytest.mark.parametrize("failure", ["exception", "missing_output"])
def test_postprocess_failure_fails_pipeline_without_removing_stack(
    tmp_path: Path, pipeline: PipelineFixture,
    monkeypatch: pytest.MonkeyPatch, failure: str,
) -> None:
    """Les erreurs de rendu affectent le code retour, sans perdre les stacks suivants."""
    _, run, _, _, _ = pipeline
    roots = [make_session(tmp_path, name, 0)[0] for name in ("north",)]
    calls = []

    def fail(
        self: PostProcessingProcessor, input_path: Path, output_path: Path,
        args: argparse.Namespace | None = None,
    ) -> JSONReport:
        """Simule soit une erreur du moteur, soit une sortie annoncée absente."""
        calls.append(input_path)
        if failure == "exception":
            raise RuntimeError("render failed")
        return {"output_image": str(output_path.with_suffix(".fits"))}

    monkeypatch.setattr(PostProcessingProcessor, "post_process", fail)
    assert run(roots, "--postprocess") == 1
    assert len(calls) == 1
    assert all(image.is_file() for image in calls)


def test_lightprocess_saves_discovered_starnet_and_reuses_activation(
    tmp_path: Path, pipeline: PipelineFixture, postprocess_calls: PostprocessCalls,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """-S mémorise le choix d’enchaînement, le chemin découvert et les réglages."""
    import json

    from lib.star_separation import StarNetSeparator

    executable = str(tmp_path / "starnet++")
    monkeypatch.setattr(StarNetSeparator, "resolve_executable", lambda args: executable)
    _, run, _, _, _ = pipeline
    root, _ = make_session(tmp_path, "field", 0)
    assert run([root], "--postprocess", "--ghs-chroma", "enhanced", "-S") == 0
    saved = json.loads((tmp_path / "config.json").read_text())
    assert saved["enable_postprocess"] is True
    assert saved["starnet_path"] == executable
    assert saved["ghs_chroma"] == "enhanced"
    assert postprocess_calls[0][2].starnet_path == executable
    postprocess_calls.clear()
    assert run([root], use_postprocess_default=True) == 0
    assert len(postprocess_calls) == 1
    assert postprocess_calls[0][2].ghs_chroma == "enhanced"


@pytest.mark.parametrize("mosaic", [False, True])
def test_postprocess_runs_by_default_without_activation_flag(
    tmp_path: Path, pipeline: PipelineFixture, postprocess_calls: PostprocessCalls,
    caplog: pytest.LogCaptureFixture, mosaic: bool,
) -> None:
    """Les commandes usuelles de stack et mosaïque enchaînent sans --postprocess."""
    import logging

    caplog.set_level(logging.INFO)
    _, run, _, _, _ = pipeline
    roots = ([make_mosaic(tmp_path, [("north", 0), ("south", 0)])[0]] if mosaic
             else [make_session(tmp_path, "M33", 0)[0]])
    options = (
        ["--mosaic", "--force", "--keep-intermediate", "--output-name", "M31"]
        if mosaic else []
    )
    assert run(roots, *options, use_postprocess_default=True) == 0
    assert len(postprocess_calls) == 1
    image, _, args = postprocess_calls[0]
    assert image == (
        tmp_path / "out/M31/02_mosaic/image.fits" if mosaic
        else tmp_path / "out/M33/02_mosaic/image.fits"
    )
    assert "Post-traitement final : activé" in caplog.text


def test_lightprocess_executes_common_exports_after_stack(
    tmp_path: Path, pipeline: PipelineFixture, monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Un vrai FITS empilé rejoint la classe commune et ses exports/diagnostics."""
    import json

    import numpy as np
    from astropy.io import fits

    _, run, stack, _, _ = pipeline
    root, _ = make_session(tmp_path, "field", 0)

    def stack_rgb(*, output_path: Path, **kwargs: object) -> dict[str, str]:
        """Simule seulement le stacking, en écrivant un FITS valide et non constant."""
        destination = output_path
        destination.parent.mkdir(parents=True, exist_ok=True)
        pixels = np.linspace(0.01, 0.1, 3 * 64 * 64, dtype=np.float32)
        fits.writeto(destination, pixels.reshape(3, 64, 64))
        return {"status": "ok", "output_image": str(destination)}

    stack.side_effect = stack_rgb
    caplog.set_level("INFO")
    assert run([root], "--postprocess", "--disable-photometry", "--disable-autoghs",
               "--disable-denoise", "--disable-deconvolution", "--disable-aberration",
               "--gradient-method", "polynomial", "--gradient-min-order", "1",
               "--gradient-max-order", "1", "--no-gradient-measurement-image") == 0
    directory = tmp_path / "out/field"
    source = directory / "02_mosaic/image.fits"
    final = directory / "field.fits"
    report = directory / "07_color/postprocess.json"
    result = json.loads(report.read_text())
    assert set(result) == {"gradient", "annotation"}
    assert result["annotation"]["status"] == "SKIPPED"
    assert result["annotation"]["reason"] == "Aucun rendu non linéaire"
    assert final.read_bytes() == Path(result["gradient"]["output_image"]).read_bytes()
    assert source.is_file() and not final.with_suffix(".jpg").exists()
    work = directory
    assert not (work / "05_restoration/diagnostics").exists()
    assert not (work / "05_restoration/01_chains").exists()
    assert (work / "07_color/postprocess.log").is_file()
    log = (work / "07_color/postprocess.log").read_text(encoding="utf-8")
    assert "Début du post-traitement : image.fits" in log
    assert "Post-traitement — étape 03 : Correction du gradient" in log


@pytest.mark.parametrize("mode", ["stack", "postprocess", "mosaic"])
def test_lightprocess_owns_one_guard_for_all_processing(
    tmp_path: Path, pipeline: PipelineFixture, monkeypatch: pytest.MonkeyPatch,
    mode: str,
) -> None:
    """Un seul contexte couvre calibration, stacks et traitements finaux."""
    import lib.lightprocessor as processing

    cli, run, stack, mosaic, _ = pipeline
    roots = ([make_mosaic(tmp_path, [("north", 1), ("south", 1)])[0]] if mode == "mosaic"
             else [make_session(tmp_path, "north", 1)[0]])
    panel_count = 2 if mode == "mosaic" else 1
    events: list[str] = []

    @contextmanager
    def guard() -> Iterator[None]:
        """Trace l’acquisition et la libération autour de toute la commande."""
        events.append("enter")
        try:
            yield
        finally:
            events.append("exit")

    def record(stage: str) -> None:
        """Refuse une opération exécutée hors de la protection du script."""
        assert events[0] == "enter" and "exit" not in events
        events.append(stage)

    def calibrate(
        self: processing.LightProcessor, params: dict[str, ConfigValue],
    ) -> bool:
        """Simule la calibration à l’intérieur du contexte."""
        record("calibration")
        return True

    original_stack = stack.side_effect

    def protected_stack(**kwargs: object) -> Path:
        """Conserve le résultat du double de stacking en vérifiant sa protection."""
        record("stack")
        return original_stack(**kwargs)

    def postprocess(
        self: PostProcessingProcessor, input_path: Path, output_path: Path,
    ) -> JSONReport:
        """Fournit un résultat existant sans acquérir un second contexte."""
        record("postprocess")
        return {"output_image": str(input_path)}

    def assemble(**kwargs: object) -> JSONReport:
        """Vérifie la protection pendant l’assemblage final."""
        record("mosaic")
        return mosaic.return_value.post_process.return_value

    monkeypatch.setattr(cli, "PowerGuard", guard)
    monkeypatch.setattr(processing.LightProcessor, "process_session", calibrate)
    monkeypatch.setattr(PostProcessingProcessor, "post_process", postprocess)
    stack.side_effect = protected_stack
    mosaic.return_value.post_process.side_effect = assemble
    options = [] if mode == "stack" else ["--postprocess"]
    if mode == "mosaic":
        options.extend(["--mosaic", "--output-name", "field"])
    assert run(roots, *options) == 0
    assert events[0] == "enter" and events[-1] == "exit"
    assert events.count("enter") == events.count("exit") == 1
    assert events.count("calibration") == events.count("stack") == panel_count
    assert events.count("postprocess") == {"stack": 0, "postprocess": 1, "mosaic": 1}[mode]
    assert events.count("mosaic") == int(mode == "mosaic")


@pytest.mark.parametrize("failure", [RuntimeError("pipeline failed"), KeyboardInterrupt()])
def test_lightprocess_releases_guard_when_pipeline_raises(
    tmp_path: Path, pipeline: PipelineFixture, monkeypatch: pytest.MonkeyPatch,
    failure: RuntimeError | KeyboardInterrupt,
) -> None:
    """Les exceptions et interruptions libèrent le contexte détenu par main."""
    cli, run, _, _, _ = pipeline
    root, _ = make_session(tmp_path, "field", 0)
    events: list[str] = []

    @contextmanager
    def guard() -> Iterator[None]:
        """Trace la libération même lorsque le parcours est interrompu."""
        events.append("enter")
        try:
            yield
        finally:
            events.append("exit")

    def fail(*args: object) -> int:
        """Interrompt le parcours à l’intérieur de la portée protégée."""
        assert events == ["enter"]
        raise failure

    monkeypatch.setattr(cli, "PowerGuard", guard)
    monkeypatch.setattr(cli, "_process_sessions", fail)
    with pytest.raises(type(failure)):
        run([root])
    assert events == ["enter", "exit"]


def test_lightprocess_dry_run_does_not_activate_guard(
    tmp_path: Path, pipeline: PipelineFixture, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """La simulation ne demande pas de ressources énergétiques au système."""
    cli, run, _, _, _ = pipeline
    root, _ = make_session(tmp_path, "field", 0)
    guard = Mock(side_effect=AssertionError("Dry run must not activate PowerGuard"))
    monkeypatch.setattr(cli, "PowerGuard", guard)
    assert run([root], "--dry-run") == 0
    guard.assert_not_called()


@pytest.mark.parametrize('mosaic_mode', [False, True])
@pytest.mark.parametrize('resume_mode', ['--autoghs-only', '--color-only'])
def test_autoghs_only_reuses_final_images_without_upstream(
    tmp_path: Path, pipeline: PipelineFixture, monkeypatch: pytest.MonkeyPatch,
    mosaic_mode: bool, resume_mode: str,
) -> None:
    """La même commande avec le drapeau reprend les produits, sans travail amont."""
    from lib.postprocess_resume import PostProcessResume

    _, run, stack, mosaic, calibrated = pipeline
    if mosaic_mode:
        root, roots = make_mosaic(tmp_path, [('north', 0), ('south', 0)])
    else:
        root, _ = make_session(tmp_path, 'north', 0)
        roots = [root]
    images = [tmp_path / 'prior_final.fits'] if mosaic_mode else [
        tmp_path / 'out' / root.name / f'{root.name}_combined.fits' for root in roots]
    directory = tmp_path / 'work/field' if mosaic_mode else tmp_path / 'out'
    for image in images:
        image.parent.mkdir(parents=True, exist_ok=True)
        image.touch()
    PostProcessResume.save_final_images(directory, roots, mosaic_mode, images)
    calls = []
    monkeypatch.setattr(PostProcessResume, 'load', classmethod(lambda cls, *args: (images[0], {})))
    monkeypatch.setattr(PostProcessResume, 'load_color', classmethod(lambda cls, *args: {}))

    def process(
        self: PostProcessingProcessor, image: Path, report: Path,
        args: argparse.Namespace | None = None,
    ) -> JSONReport:
        """Trace la reprise et les réglages de la commande sans lancer les moteurs."""
        assert self._get_args().ghs_final_strength == .8
        calls.append(image)
        return {'output_image': str(image)}

    monkeypatch.setattr(PostProcessingProcessor, 'post_process', process)
    options = ['--mosaic', '--output-name', 'field'] if mosaic_mode else []
    assert run([root], *options, resume_mode, '--ghs-final-strength', '.8') == 0
    assert calls == images
    assert calibrated == {}
    stack.assert_not_called()
    mosaic.return_value.post_process.assert_not_called()


def test_autoghs_only_missing_history_does_not_start_upstream(
    tmp_path: Path, pipeline: PipelineFixture,
) -> None:
    """Une reprise impossible échoue sans relancer la calibration ou le stack."""
    _, run, stack, mosaic, calibrated = pipeline
    root, _ = make_session(tmp_path, 'field', 0)
    assert run([root], '--autoghs-only') == 1
    assert calibrated == {}
    stack.assert_not_called()
    mosaic.return_value.post_process.assert_not_called()


@pytest.mark.parametrize('count', [0, 1, 3])
def test_lightprocessor_produces_one_image_without_cli(
    tmp_path: Path, pipeline: PipelineFixture, count: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """La classe calibre les sous-sessions, totalise leurs WCS et empile une fois."""
    from lib.lightprocessor import LightProcessor

    _, _, stack, mosaic, calibrated = pipeline
    root, children = make_session(tmp_path, 'field', count)
    monkeypatch.setattr(LightProcessor, 'get_session_stats', Mock(return_value={
        'lights_total': 2, 'wcs_present': 1, 'wcs_missing': 1,
        'wcs_unreadable': 0,
    }))
    args = argparse.Namespace(
        force_reprocess=False, force_stacking=False, dry_run=False,
        keep_intermediate=False, log_level='INFO',
    )
    result = LightProcessor.process_target(
        root, tmp_path / 'out', tmp_path / 'work', args, {},
    )
    assert result.session_dir == root
    assert result.total_subsessions == len(children)
    assert result.successful_subsessions == len(children)
    assert result.failed_subsessions == []
    assert result.wcs_stats == {
        'lights_total': 2 * len(children), 'wcs_present': len(children),
        'wcs_missing': len(children), 'wcs_unreadable': 0,
    }
    assert result.output_image == tmp_path / 'out/field/field_combined.fits'
    assert result.output_image.is_file()
    stack.assert_called_once()
    assert stack.call_args.kwargs['args'].output_files == [
        output for child in children for output in calibrated[child]
    ]
    mosaic.assert_not_called()


@pytest.mark.parametrize('raises', [False, True])
def test_lightprocessor_continues_after_failed_subsession(
    tmp_path: Path, pipeline: PipelineFixture,
    monkeypatch: pytest.MonkeyPatch, raises: bool,
) -> None:
    """Un échec reste signalé et seules les calibrations réussies sont empilées."""
    from lib.lightprocessor import LightProcessor

    _, _, stack, _, calibrated = pipeline
    root, children = make_session(tmp_path, 'field', 3)

    def calibrate(self: LightProcessor, params: dict[str, ConfigValue]) -> bool:
        """Simule un échec au milieu de la boucle et laisse finir la session."""
        if self.session_dir == children[1]:
            if raises:
                raise RuntimeError('Calibration indisponible')
            return False
        return True

    monkeypatch.setattr(LightProcessor, 'process_session', calibrate)
    args = argparse.Namespace(
        force_reprocess=False, force_stacking=False, dry_run=False,
        keep_intermediate=False, log_level='INFO',
    )
    result = LightProcessor.process_target(
        root, tmp_path / 'out', tmp_path / 'work', args, {},
    )
    assert result.total_subsessions == 3
    assert result.successful_subsessions == 2
    assert result.failed_subsessions == [children[1]]
    assert result.output_image is not None
    stack.assert_called_once()
    assert stack.call_args.kwargs['args'].output_files == [
        output for child in (children[0], children[2])
        for output in calibrated[child]
    ]


def test_lightprocessor_empty_session_does_not_stack(
    tmp_path: Path, pipeline: PipelineFixture,
) -> None:
    """Une session sans sous-session valide ne produit pas d'image factice."""
    from lib.lightprocessor import LightProcessor

    _, _, stack, _, _ = pipeline
    root = tmp_path / 'empty'
    root.mkdir()
    result = LightProcessor.process_target(
        root, tmp_path / 'out', tmp_path / 'work', argparse.Namespace(), {},
    )
    assert result.total_subsessions == 0
    assert result.successful_subsessions == 0
    assert result.output_image is None
    stack.assert_not_called()


def test_multiple_roots_without_mosaic_are_rejected_before_processing(
    tmp_path: Path, pipeline: PipelineFixture,
) -> None:
    """Une entrée unique est obligatoire, même en simulation."""
    _, run, stack, mosaic, calibrated = pipeline
    roots = [make_session(tmp_path, name, 0)[0] for name in ('M31', 'M33')]
    with pytest.raises(SystemExit):
        run(roots, '--dry-run')
    assert not calibrated and not (tmp_path / 'out').exists()
    stack.assert_not_called()
    mosaic.return_value.post_process.assert_not_called()


def test_output_already_named_for_object_is_not_nested_again(
    tmp_path: Path, pipeline: PipelineFixture,
) -> None:
    """Une base explicite M33 ne produit pas M33/M33."""
    _, run, stack, _, _ = pipeline
    root, _ = make_session(tmp_path, 'M33', 0)
    assert run([root], '--output', str(tmp_path / 'out/M33'),
               '--work-dir', str(tmp_path / 'work/M33')) == 0
    assert stack.call_args.kwargs['output_path'] == tmp_path / 'out/M33/01_calibration/stack_combined.fits'
    assert (tmp_path / 'out/M33/02_mosaic/image.fits').is_file()
    assert not (tmp_path / 'out/M33/M33').exists()


def test_purge_is_not_applied_in_dry_run(tmp_path: Path, pipeline: PipelineFixture) -> None:
    """La simulation ne supprime aucun résultat existant même avec --purge-target."""
    _, run, stack, _, _ = pipeline
    root, _ = make_session(tmp_path, 'M33', 0)
    result = tmp_path / 'out/M33/03_photometrie/keep.fits'
    result.parent.mkdir(parents=True)
    result.write_bytes(b'previous result')
    assert run([root], '--purge-target', '--dry-run') == 0
    assert result.read_bytes() == b'previous result'
    stack.assert_not_called()


def test_logical_input_name_is_preserved_for_symlinked_datasets(
    tmp_path: Path, pipeline: PipelineFixture,
) -> None:
    """Un alias d'entrée M33 conserve le nom de sortie M33 et une identité physique stable."""
    _, run, _, _, _ = pipeline
    real, _ = make_session(tmp_path, 'original_acquisition', 0)
    alias = tmp_path / 'M33'
    alias.symlink_to(real, target_is_directory=True)
    assert run([alias]) == 0
    assert (tmp_path / 'out/M33/02_mosaic/image.fits').is_file()
    import json
    marker = tmp_path / 'out/M33/01_calibration/source.json'
    assert json.loads(marker.read_text())['source'] == str(real.resolve())


def test_mosaic_builds_root_and_panel_dark_levels(
    tmp_path: Path, pipeline: PipelineFixture, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Darks et flats racine et panneau sont transmis du plus proche au plus lointain."""
    from lib.lightprocessor import FlatLevel

    import lib.lightprocessor as processing
    from lib.darkprocess import DarkLib

    cli, _, stack, _, _ = pipeline
    root, (north, south) = make_mosaic(tmp_path, [('north', 1), ('south', 0)])
    for directory in (root / 'dark', north / 'Dark', south / 'dark',
                      root / 'flat', north / 'Flat', root / 'bias', north / 'Bias'):
        directory.mkdir()
    built: list[tuple[Path, Path]] = []
    monkeypatch.setattr(DarkLib, 'build_level_masters', lambda self, raw, dry_run=False: (
        built.append((raw, Path(self.dark_library_path), Path(self.work_dir),
                      self.bias_levels)) or []))
    levels: dict[str, list[Path]] = {}
    flats: dict[str, list[FlatLevel]] = {}
    biases: dict[str, list[Path]] = {}
    original = processing.LightProcessor.process_target.__func__

    def record(cls, session_dir, *args, dark_levels=(), flat_levels=(), bias_levels=(),
               **kwargs):
        """Mémorise les niveaux reçus par chaque panneau."""
        levels[Path(session_dir).name] = list(dark_levels)
        flats[Path(session_dir).name] = list(flat_levels)
        biases[Path(session_dir).name] = list(bias_levels)
        return original(cls, session_dir, *args, dark_levels=dark_levels,
                        flat_levels=flat_levels, bias_levels=bias_levels, **kwargs)

    monkeypatch.setattr(processing.LightProcessor, 'process_target', classmethod(record))
    library = tmp_path / 'library'
    library.mkdir()
    monkeypatch.setattr(sys, 'argv', [
        'lightProcess.py', str(root), '--mosaic', '--no-postprocess', '--dark-lib', str(library),
        '--output', str(tmp_path / 'out'), '--work-dir', str(tmp_path / 'work')])
    assert cli.main() == 0
    calibration = tmp_path / 'out/field/01_calibration'
    work = tmp_path / 'work/field/01_calibration'
    # Bias avant darks, à chaque niveau : le contrôle des darks retire leur médiane.
    assert built == [(root / 'bias', calibration / 'master_bias', work / 'bias_process', ()),
                     (root / 'dark', calibration / 'master_dark', work / 'dark_process',
                      (calibration / 'master_bias',)),
                     (north / 'Bias', calibration / 'north/master_bias',
                      work / 'north/bias_process', ()),
                     (north / 'Dark', calibration / 'north/master_dark',
                      work / 'north/dark_process',
                      (calibration / 'north/master_bias', calibration / 'master_bias'))]
    assert biases == {
        'north': [calibration / 'north/master_bias', calibration / 'master_bias'],
        'south': [calibration / 'master_bias'],
    }
    assert levels == {
        'north': [calibration / 'north/master_dark', calibration / 'master_dark'],
        'south': [calibration / 'master_dark'],
    }
    # Les darks et bias des flats se cherchent depuis le niveau des flats vers la racine.
    root_darks = (calibration / 'master_dark',)
    root_biases = (calibration / 'master_bias',)
    root_flats = FlatLevel(root / 'flat', calibration / 'master_flat', work / 'flat_process',
                           root_darks, root_biases)
    assert flats == {
        'north': [FlatLevel(north / 'Flat', calibration / 'north/master_flat',
                            work / 'north/flat_process',
                            (calibration / 'north/master_dark', *root_darks),
                            (calibration / 'north/master_bias', *root_biases)), root_flats],
        'south': [root_flats],
    }
    assert stack.call_count == 2


@pytest.mark.parametrize('options', [(), ('--mosaic',)])
def test_invalid_level_master_options_end_with_code_one(tmp_path, pipeline, monkeypatch, options):
    """Une option invalide pour les masters de niveau donne le code 1, sans trace."""
    cli, run, *_ = pipeline
    if options:
        root, _ = make_mosaic(tmp_path, [('A', 0), ('B', 0)])
    else:
        root, _ = make_session(tmp_path, 'target', 0)
    calls = []

    def fail(raw_dir, *args, **kwargs):
        calls.append(raw_dir)
        if len(calls) > (2 if options else 0):
            raise ValueError("largeur de groupe de température non strictement positive")
        return None

    monkeypatch.setattr(cli, '_build_level_masters', fail)
    assert run([root], *options) == 1


@pytest.mark.parametrize('declaration, options, message', [
    ('inconnu', (), 'filtre inconnu'),
    ('', ('--filter', 'xyz'), '--filter : filtre inconnu'),
    ('l-ultimate', ('--filter', 'l-extreme'), 'contredit'),
])
def test_filter_declarations_are_checked_before_any_processing(
    tmp_path, pipeline, monkeypatch, caplog, declaration, options, message,
):
    """SPEC-002 : déclaration invalide ou contradictoire, code 1 avant tout calcul."""
    cli, run, *_ = pipeline
    root, _ = make_session(tmp_path, 'target', 0)
    if declaration:
        (root / 'filter.txt').write_text(declaration, encoding='utf-8')
    monkeypatch.setattr(cli, '_build_level_masters', Mock(side_effect=AssertionError))
    with caplog.at_level(logging.ERROR):
        assert run([root], *options) == 1
    assert message in caplog.text
    assert not (tmp_path / 'out').exists()


def test_broadband_filter_keeps_the_historical_processing(tmp_path, pipeline, caplog):
    """Profil RGB déclaré : traitement historique, filtre journalisé."""
    _, run, *_ = pipeline
    root, _ = make_session(tmp_path, 'target', 0)
    with caplog.at_level(logging.INFO):
        run([root], '--filter', 'l-pro', '--dry-run')
    assert 'optolong-l-pro (--filter) ; profil broadband-rgb ; stratégie rgb' in caplog.text


def test_list_filters_needs_no_input_directory(monkeypatch, capsys):
    """--list-filters : liste et code 0, sans répertoire d'entrée."""
    spec = importlib.util.spec_from_file_location(
        'light_process_list', Path(__file__).parents[1] / 'bin/lightProcess.py')
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)
    monkeypatch.setattr(sys, 'argv', ['lightProcess.py', '--list-filters'])
    assert cli.main() == 0
    assert 'optolong-l-extreme' in capsys.readouterr().out


def test_sessions_of_different_filters_are_stacked_separately(tmp_path, pipeline):
    """SPEC-FIL-008 : un stack et une sortie par filtre, sessions jamais mélangées."""
    _, run, stack, _, calibrated = pipeline
    root, children = make_session(tmp_path, 'field', 3)
    (children[0] / 'filter.txt').write_text('l-pro', encoding='utf-8')
    (children[2] / 'filter.txt').write_text('optolong-l-pro', encoding='utf-8')
    assert run([root]) == 0
    calls = {call.kwargs['output_path']: set(call.kwargs['args'].output_files)
             for call in stack.call_args_list}
    out = tmp_path / 'out'
    assert calls == {
        out / 'field_optolong-l-pro/01_calibration/stack_combined.fits':
            set(calibrated[children[0]]) | set(calibrated[children[2]]),
        out / 'field_sans-filtre/01_calibration/stack_combined.fits': set(calibrated[children[1]]),
    }


def test_single_filter_group_keeps_the_object_name(tmp_path, pipeline):
    """Un seul filtre déclaré : sortie sous le nom de l'objet, sans suffixe."""
    _, run, stack, *_ = pipeline
    root, _ = make_session(tmp_path, 'field', 2)
    (root / 'filter.txt').write_text('l-pro', encoding='utf-8')
    assert run([root]) == 0
    assert stack.call_args.kwargs['output_path'] == (
        tmp_path / 'out/field/01_calibration/stack_combined.fits')


def test_mosaic_filter_group_needs_two_panels(tmp_path, pipeline, caplog):
    """Mosaïque : un groupe de filtre limité à un panneau est refusé."""
    _, run, *_ = pipeline
    root, panels = make_mosaic(tmp_path, [('A', 0), ('B', 0)])
    (panels[0] / 'filter.txt').write_text('l-pro', encoding='utf-8')
    with caplog.at_level(logging.ERROR):
        assert run([root], '--mosaic') == 1
    assert 'Mosaïque impossible pour le groupe de filtre' in caplog.text
