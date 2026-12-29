"""Diagnostics indépendants, orchestration récursive et durées sans changer les mesures."""
from lib.siril_api import format_commands as _format_commands, SirilCommand as _SirilCommand

import argparse
from itertools import count
import json
from pathlib import Path
from unittest.mock import Mock

import numpy as np
import pytest
from astropy.io import fits

from lib.config import Config
from lib.processor import processor
from lib.quality_processors import (
    ArtifactQualityProcessor, DiffuseSignalProcessor, GeometryQualityProcessor,
    QualityContext, ReferenceEvaluationProcessor, ReferencePreparationProcessor,
    RestorationEvaluationProcessor, SaturationQualityProcessor, SkyNoiseProcessor,
    StellarFluxProcessor, SkyTileProcessor,
)
from lib.quality_star_processors import StarComparisonProcessor
from lib.restoration_quality import QualityReference, normalized_planes


@pytest.fixture
def context(tmp_path: Path) -> QualityContext:
    """Construit un ciel connu dont le candidat divise exactement le bruit par deux."""
    noise = np.random.default_rng(42).normal(0, .001, (192, 192))
    source, candidate = tmp_path / 'source.fits', tmp_path / 'candidate.fits'
    fits.writeto(source, (.1 + noise).astype('float32'))
    fits.writeto(candidate, (.1 + .5 * noise).astype('float32'))
    reference = QualityReference(source)
    return QualityContext(source, candidate, reference.data, normalized_planes(candidate), reference)


def test_independent_noise_processor_preserves_science_and_sources(
    context: QualityContext, tmp_path: Path,
) -> None:
    """La feuille seule mesure le gain attendu, avec rapport et pixels inchangés."""
    source_bytes = context.source.read_bytes()
    candidate_bytes = context.candidate_path.read_bytes()
    report = tmp_path / 'noise.json'
    step = SkyNoiseProcessor(context)
    result = step.post_process(context.candidate_path, report)
    assert isinstance(step, processor)
    assert result['max_noise_ratio'] == pytest.approx(.5, abs=1e-5)
    assert result['status'] == 'PASS'
    assert result['processing']['processor'] == 'SkyNoiseProcessor'
    assert result['processing']['children'] == []
    assert json.loads(report.read_text()) == result
    assert context.source.read_bytes() == source_bytes
    assert context.candidate_path.read_bytes() == candidate_bytes


def test_reference_preparation_has_separate_mask_and_tile_processors(context: QualityContext) -> None:
    """La préparation unique expose ses deux phases sans rejouer les cartes ensuite."""
    audit = context.reference.preparation_processing
    assert audit['processor'] == 'ReferencePreparationProcessor'
    assert [entry['stage'] for entry in audit['children']] == ['masks', 'tiles']
    assert all(entry['duration_seconds'] >= 0 for entry in audit['children'])
    assert context.reference.data.flags.writeable is False
    assert context.reference.sky_mask.flags.writeable is False


def test_reference_orchestrator_has_distinct_timings_and_reuses_arrays(
    context: QualityContext, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Chaque feuille est appelée une fois avec les mêmes données, sans relire les plans."""
    # Horloge simulée partagée : les durées exactes supposent l'exécution en série.
    monkeypatch.setenv('SIRIL_PARALLEL_MODE', 'serial')
    ticks = count()
    monkeypatch.setattr('lib.logging_utils.perf_counter', lambda: float(next(ticks)))
    loader = Mock(side_effect=AssertionError('Les plans partagés ne doivent pas être relus'))
    monkeypatch.setattr('lib.restoration_quality.normalized_planes', loader)
    step = ReferenceEvaluationProcessor(context)
    for _ in range(2):
        result = step.post_process(context.candidate_path, None)
        tree = result['processing']
        assert [child['stage'] for child in tree['children']] == [
            'geometry', 'noise', 'diffuse', 'stellar_flux', 'clipping',
        ]
        assert [child['duration_seconds'] for child in tree['children']] == [1] * 5
        assert tree['duration_seconds'] == 11
        assert result['noise']['max_noise_ratio'] == pytest.approx(.5, abs=1e-5)
        assert len(tree['children']) == 5
    loader.assert_not_called()


def test_unknown_noise_does_not_skip_other_independent_diagnostics(
    context: QualityContext, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Une mesure inconnue n'empêche pas les feuilles indépendantes de s'exécuter."""
    monkeypatch.setattr(SkyNoiseProcessor, '_process', lambda *args: {
        'status': 'UNKNOWN', 'max_noise_ratio': None,
    })
    result = ReferenceEvaluationProcessor(context).post_process(context.candidate_path, None)
    assert result['noise']['max_noise_ratio'] is None
    assert result['diffuse']['status'] == 'UNKNOWN'
    assert result['stellar_flux']['status'] == 'UNKNOWN'
    assert result['clipping']['per_channel'][0]['status'] == 'PASS'
    assert len(result['processing']['children']) == 5


def test_recursive_failure_keeps_child_time_and_original_exception(
    context: QualityContext, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """En série, l'échec est audité à chaque niveau sans exécuter d'étape après l'erreur."""
    monkeypatch.setenv('SIRIL_PARALLEL_MODE', 'serial')
    error = RuntimeError('noise failed')
    monkeypatch.setattr(SkyNoiseProcessor, '_process', Mock(side_effect=error))
    diffuse = Mock(side_effect=AssertionError('Une erreur fatale doit interrompre la séquence'))
    monkeypatch.setattr(DiffuseSignalProcessor, '_process', diffuse)
    report = tmp_path / 'failed.json'
    with pytest.raises(RuntimeError, match='noise failed') as raised:
        ReferenceEvaluationProcessor(context).post_process(context.candidate_path, report)
    assert raised.value is error
    audit = json.loads(report.read_text())
    assert audit['status'] == 'failed'
    assert audit['processing']['execution_status'] == 'failed'
    assert len(audit['processing']['children']) == 2
    failed = audit['processing']['children'][-1]
    assert failed['stage'] == 'noise' and failed['execution_status'] == 'failed'
    assert failed['duration_seconds'] >= 0
    diffuse.assert_not_called()


def test_concurrent_failure_keeps_serial_audit_and_original_exception(
    context: QualityContext, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Contrôles simultanés : audit arrêté au premier échec dans l'ordre série."""
    monkeypatch.setenv('SIRIL_PARALLEL_MODE', 'thread')
    error = RuntimeError('noise failed')
    monkeypatch.setattr(SkyNoiseProcessor, '_process', Mock(side_effect=error))
    monkeypatch.setattr(DiffuseSignalProcessor, '_process',
                        Mock(side_effect=ValueError('échec ultérieur')))
    report = tmp_path / 'failed.json'
    with pytest.raises(RuntimeError, match='noise failed') as raised:
        ReferenceEvaluationProcessor(context).post_process(context.candidate_path, report)
    assert raised.value is error
    audit = json.loads(report.read_text())
    assert [child['stage'] for child in audit['processing']['children']] == ['geometry', 'noise']
    assert audit['processing']['children'][-1]['execution_status'] == 'failed'


def test_concurrent_diagnostics_match_serial_results(
    context: QualityContext, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Les diagnostics simultanés rendent les mêmes mesures, dans le même ordre d'audit."""
    def measures(mode: str) -> tuple[dict, list[str]]:
        monkeypatch.setenv('SIRIL_PARALLEL_MODE', mode)
        result = ReferenceEvaluationProcessor(context).post_process(context.candidate_path, None)
        stages = [child['stage'] for child in result.pop('processing')['children']]
        for report in result.values():
            if isinstance(report, dict):
                report.pop('processing', None)
        return result, stages

    serial, serial_stages = measures('serial')
    concurrent, stages = measures('thread')
    assert stages == serial_stages == ['geometry', 'noise', 'diffuse', 'stellar_flux', 'clipping']
    assert json.dumps(concurrent, sort_keys=True) == json.dumps(serial, sort_keys=True)


@pytest.mark.parametrize('star_status', ['validated', 'insufficient_matches'])
def test_complete_orchestrator_recurses_and_caches_reference_catalog(
    context: QualityContext, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    star_status: str,
) -> None:
    """Le même orchestrateur prépare puis appelle les branches stellaire et pixels."""
    scripts = []

    def detect(script: str, directory: str, name: str) -> bool:
        """Simule seulement les catalogues, en gardant les vrais calculs sur tuiles."""
        script = _format_commands(script)
        scripts.append(script)
        for line in script.splitlines():
            if line.startswith('findstar '):
                (Path(directory) / line.split('-out=')[1]).write_text('catalog')
        return True

    monkeypatch.setattr('lib.siril.Siril', lambda **kwargs: Mock(run_commands=detect))
    monkeypatch.setattr(StarComparisonProcessor, '_process', lambda *args: {
        'status': star_status, 'pairs': [],
    })
    unprepared = QualityContext(
        context.source, context.candidate_path, context.before, context.candidate,
    )
    step = RestorationEvaluationProcessor(unprepared, tmp_path / 'final')
    first = step.post_process(context.candidate_path, None)
    assert first['reference_preparation_reused'] is False
    assert [child['stage'] for child in first['processing']['children']] == [
        'reference_preparation', 'stellar_assessment', 'artifacts',
    ]
    stellar = first['processing']['children'][1]
    assert [child['stage'] for child in stellar['children']] == ['star_detection', 'star_comparison']
    pixels = first['processing']['children'][2]
    assert [child['stage'] for child in pixels['children']] == [
        'legacy_noise', 'rings', 'stellar_halos', 'chromatic_fringes', 'stellar_ghosts',
        'reference_evaluation']
    assert len(pixels['children'][5]['children']) == 5
    assert first['artifacts']['max_noise_ratio'] == pytest.approx(.5, abs=1e-5)
    second = step.post_process(context.candidate_path, None)
    assert second['reference_preparation_reused'] is True
    assert len(second['processing']['children']) == 2
    assert len(scripts) == 2
    assert sum('reference.tsv' in script for script in scripts) == 1


def test_pair_free_checks_overlap_stellar_assessment_without_rerun(
    context: QualityContext, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Les contrôles sans paires tournent pendant l'étape stellaire, une seule fois.

    Rapports et arbre d'audit sont ceux de l'exécution en série ; seul le
    flux stellaire et les contrôles d'étoiles attendent les paires.
    """
    import os
    import threading

    from lib.quality_processors import (
        DiffuseSignalProcessor, LegacyNoiseProcessor, SaturationQualityProcessor,
        StellarFluxProcessor,
    )

    def detect(script: str, directory: str, name: str) -> bool:
        """Simule seulement les catalogues Siril."""
        for line in _format_commands(script).splitlines():
            if line.startswith('findstar '):
                (Path(directory) / line.split('-out=')[1]).write_text('catalog')
        return True

    monkeypatch.setattr('lib.siril.Siril', lambda **kwargs: Mock(run_commands=detect))
    noise_started, overlap = threading.Event(), []
    calls: dict[str, int] = {}

    def comparison(self, args):
        """En threads, attend que le bruit historique ait démarré pendant l'étape stellaire."""
        if os.environ['SIRIL_PARALLEL_MODE'] == 'thread':
            overlap.append(noise_started.wait(timeout=30))
        return {'status': 'validated', 'pairs': []}

    monkeypatch.setattr(StarComparisonProcessor, '_process', comparison)
    for cls in (LegacyNoiseProcessor, SkyNoiseProcessor, DiffuseSignalProcessor,
                SaturationQualityProcessor, StellarFluxProcessor):
        original = cls._process

        def counted(self, args, original=original, name=cls.__name__):
            calls[name] = calls.get(name, 0) + 1
            if name == 'LegacyNoiseProcessor':
                noise_started.set()
            return original(self, args)

        monkeypatch.setattr(cls, '_process', counted)

    def evaluate(mode: str) -> tuple[str, list]:
        monkeypatch.setenv('SIRIL_PARALLEL_MODE', mode)
        calls.clear()
        result = RestorationEvaluationProcessor(context, tmp_path / mode).post_process(
            context.candidate_path, None)
        assert all(count == 1 for count in calls.values()) and len(calls) == 5

        def stages(node):
            return [(child['stage'], stages(child)) for child in node['children']]

        tree = stages(result['processing'])

        def strip(value):
            if isinstance(value, dict):
                return {key: strip(item) for key, item in value.items()
                        if key not in ('processing', 'duration_seconds')}
            if isinstance(value, list):
                return [strip(item) for item in value]
            return value

        return json.dumps(strip(result), sort_keys=True, default=str), tree

    serial, serial_tree = evaluate('serial')
    concurrent, tree = evaluate('thread')
    assert overlap == [True]
    assert concurrent == serial
    assert tree == serial_tree


def test_processor_tree_declares_and_binds_common_options(tmp_path: Path) -> None:
    """Config recense les enfants récursifs sans instancier les traitements."""
    config = Config(tmp_path / 'config.json')
    parser = argparse.ArgumentParser()
    config.register(RestorationEvaluationProcessor, parser)
    args = config.parse_args(parser, ['--quality-min-noise-gain', '.08'])
    config.bind_parameters(args)
    assert args.quality_min_noise_gain == .08
    assert GeometryQualityProcessor in config._parameter_classes
    assert SkyNoiseProcessor in config._parameter_classes
    assert ReferencePreparationProcessor in config._parameter_classes
    assert StellarFluxProcessor in config._parameter_classes
    assert SaturationQualityProcessor in config._parameter_classes


def test_tile_processor_can_run_on_prepared_read_only_masks(context: QualityContext) -> None:
    """La sélection des tuiles seule ne modifie pas une référence déjà scellée."""
    original = context.reference.tiles
    result = SkyTileProcessor(context).post_process(context.candidate_path, None)
    tiles = tuple(
        (slice(tile['y_start'], tile['y_stop']), slice(tile['x_start'], tile['x_stop']))
        for tile in result['tiles']
    )
    assert tiles == original
    assert result['tile_count'] == len(original)
    assert context.reference.tiles is original


def test_noise_sampling_reports_effective_tiles_and_keeps_quadrants(context: QualityContext) -> None:
    """Le plafond réduit les calculs, pas les masques ; les tuiles sont les mêmes en RGB."""
    before_tiles = context.reference.tiles
    options = argparse.Namespace(quality_max_noise_tiles=4, quality_noise_batch_size=2, compute_backend='cpu')
    first = SkyNoiseProcessor(context).post_process(context.candidate_path, None, options)
    second = SkyNoiseProcessor(context).post_process(context.candidate_path, None, options)
    assert first['sampling'] == second['sampling']
    assert first['sampling']['available_tiles'] == len(before_tiles)
    assert first['sampling']['evaluated_tiles'] == 4
    assert first['sampling']['quadrant_count'] == 4
    assert first['backend']['name'] == 'cpu'
    assert first['backend']['batch_size'] == 2
    assert first['backend']['batches_per_channel'] == 2
    assert first['per_channel'][0]['sample_count'] == 4
    assert first['max_noise_ratio'] == pytest.approx(.5, abs=1e-5)
    assert context.reference.tiles is before_tiles


def test_zero_noise_tile_limit_keeps_exhaustive_evaluation(context: QualityContext) -> None:
    """Le mode sans plafond conserve toutes les tuiles de ciel disponibles."""
    result = SkyNoiseProcessor(context).post_process(context.candidate_path, None, argparse.Namespace(
        quality_max_noise_tiles=0, compute_backend='cpu',
    ))
    assert result['sampling']['evaluated_tiles'] == len(context.reference.tiles)
    assert result['sampling']['method'] == 'all'


@pytest.mark.parametrize('maximum,batch', [(-1, 32), (2, 32), (256, 0), (256, 257)])
def test_noise_settings_are_validated_before_preparing_reference(
    tmp_path: Path, maximum: int, batch: int,
) -> None:
    """Les réglages incohérents ne permettent pas un sous-échantillon trop petit."""
    source = tmp_path / 'image.fits'
    fits.writeto(source, np.ones((32, 32), dtype='float32'))
    with pytest.raises(ValueError, match='quality-'):
        QualityReference(source, argparse.Namespace(
            quality_max_noise_tiles=maximum, quality_noise_batch_size=batch,
        ))


def test_noise_options_cli_json_precedence_and_explicit_save(tmp_path: Path) -> None:
    """Le processeur propriétaire déclare ses défauts et respecte la rémanence Config."""
    path = tmp_path / 'settings.json'
    path.write_text(json.dumps({'quality_max_noise_tiles': 64, 'quality_noise_batch_size': 8}))
    config = Config(path)
    parser = argparse.ArgumentParser()
    config.add_arguments(parser)
    config.register(RestorationEvaluationProcessor, parser)
    assert config.parse_args(parser, []).quality_max_noise_tiles == 64
    args = config.parse_args(parser, ['--quality-max-noise-tiles', '128', '--quality-noise-batch-size', '16'])
    config.bind_parameters(args)
    assert args.quality_max_noise_tiles == 128
    assert config.save_requested(args)
    assert json.loads(path.read_text())['quality_max_noise_tiles'] == 64
    args.save_config = True
    assert config.save_requested(args)
    saved = json.loads(path.read_text())
    assert saved['quality_max_noise_tiles'] == 128 and saved['quality_noise_batch_size'] == 16


def test_noise_gpu_execution_error_does_not_restart_on_cpu(
    context: QualityContext, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Après choix du backend, une panne est propagée et chronométrée sans reprise."""
    from types import SimpleNamespace

    backend_calls = []

    def backend(requested: str, required_bytes: int, **kwargs: str) -> SimpleNamespace:
        """Simule un précontrôle GPU réussi avant une panne du calcul."""
        backend_calls.append((requested, required_bytes))
        return SimpleNamespace(name='cuda', reason='test', report=lambda: {'name': 'cuda'},
                               statistics=calculation)

    monkeypatch.setattr(SkyNoiseProcessor, 'MIN_GPU_TILES', 1)
    monkeypatch.setattr('lib.noise_tiles.NoiseTileBackend', backend)
    failure = RuntimeError('GPU execution failed')
    calculation = Mock(side_effect=failure)
    step = SkyNoiseProcessor(context)
    with pytest.raises(RuntimeError, match='GPU execution failed') as raised:
        step.post_process(context.candidate_path, None, argparse.Namespace(compute_backend='auto'))
    assert raised.value is failure
    assert len(backend_calls) == calculation.call_count == 1
    assert backend_calls[0][0] == 'auto' and backend_calls[0][1] > 0
    assert step.last_processing['execution_status'] == 'failed'


def test_noise_sampling_is_shared_across_rgb_channels(tmp_path: Path) -> None:
    """Le même échantillon mesure les gains connus des trois canaux, sans modifier les FITS."""
    noise = np.random.default_rng(719).normal(0, .001, (192, 192))
    source, candidate = tmp_path / 'rgb.fits', tmp_path / 'candidate.fits'
    fits.writeto(source, np.repeat((.1 + noise)[None], 3, axis=0).astype('float32'))
    fits.writeto(candidate, np.array([.1 + gain * noise for gain in [.4, .6, .8]], dtype='float32'))
    reference = QualityReference(source, argparse.Namespace(quality_max_noise_tiles=4, compute_backend='cpu'))
    result = reference.evaluate(candidate)['noise']
    assert result['sampling']['evaluated_tiles'] == 4
    assert len(result['per_channel']) == 3
    for channel, expected in zip(result['per_channel'], [.4, .6, .8]):
        assert channel['sample_count'] == 4
        assert channel['noise_ratio'] == pytest.approx(expected, abs=1e-5)
    assert result['max_noise_ratio'] == pytest.approx(.8, abs=1e-5)


def test_noise_does_not_turn_flat_sky_into_a_measured_gain(tmp_path: Path) -> None:
    """Le plan constant reste UNKNOWN malgré l'échantillonnage et les calculs par lots."""
    source = tmp_path / 'flat.fits'
    fits.writeto(source, np.full((192, 192), .1, dtype='float32'))
    reference = QualityReference(source, argparse.Namespace(compute_backend='cpu'))
    result = reference.noise(reference.data)
    assert result['status'] == 'UNKNOWN'
    assert result['max_noise_ratio'] is None


@pytest.mark.parametrize('owner', [
    SkyTileProcessor, SkyNoiseProcessor, DiffuseSignalProcessor,
    StellarFluxProcessor, StarComparisonProcessor,
])
def test_options_are_owned_locally_and_collected_recursively(owner: type[processor]) -> None:
    """Une feuille et la racine exposent les mêmes défauts sans doublon."""
    leaf = argparse.ArgumentParser()
    owner.add_arguments(leaf)
    root = argparse.ArgumentParser()
    RestorationEvaluationProcessor.add_arguments(root)
    RestorationEvaluationProcessor.add_arguments(root)
    owner.add_arguments(root)
    defaults = owner.argument_defaults()
    assert defaults
    for destination, value in defaults.items():
        assert getattr(leaf.parse_args([]), destination) == value
        assert getattr(root.parse_args([]), destination) == value
        assert sum(action.dest == destination for action in root._actions) == 1


def test_mask_defaults_are_independent_between_parsers() -> None:
    """Les listes de défauts appartiennent à chaque déclaration de paramètres."""
    from lib.quality_processors import MaskPreparationProcessor

    first, second = argparse.ArgumentParser(), argparse.ArgumentParser()
    MaskPreparationProcessor.add_arguments(first)
    first.parse_args([]).quality_scales.append(99)
    MaskPreparationProcessor.add_arguments(second)
    assert second.parse_args([]).quality_scales == [2, 4, 8, 16, 32]
    assert MaskPreparationProcessor.CONFIG_DEFAULTS['quality_scales'] == [2, 4, 8, 16, 32]


def test_root_collects_new_leaf_option_recursively(monkeypatch: pytest.MonkeyPatch) -> None:
    """Une déclaration ajoutée à une feuille remonte sans modifier l'orchestrateur."""
    original = SkyTileProcessor.add_arguments

    def declare(cls: type[SkyTileProcessor], parser: argparse.ArgumentParser) -> None:
        """Ajoute un témoin au propriétaire des tuiles."""
        original(parser)
        if not cls.has_argument(parser, 'tile_probe'):
            parser.add_argument('--tile-probe', default=17, type=int)

    monkeypatch.setattr(SkyTileProcessor, 'add_arguments', classmethod(declare))
    parser = argparse.ArgumentParser()
    RestorationEvaluationProcessor.add_arguments(parser)
    assert parser.parse_args(['--tile-probe', '23']).tile_probe == 23


def test_recursive_config_resolves_local_owner_and_priorities(tmp_path: Path) -> None:
    """Config identifie la feuille et conserve CLI > JSON > défaut local."""
    config = Config(tmp_path / 'quality.json')
    config.set('quality_tile_size', 32)
    config.set('deconvolution_match_radius', 2.5)
    parser = argparse.ArgumentParser()
    config.register(RestorationEvaluationProcessor, parser)
    saved = config.parse_args(parser, [])
    assert saved.quality_tile_size == 32
    assert saved.deconvolution_match_radius == 2.5
    explicit = config.parse_args(parser, [
        '--quality-tile-size', '48', '--deconvolution-match-radius', '3',
    ])
    assert explicit.quality_tile_size == 48
    assert explicit.deconvolution_match_radius == 3
    assert config._parameter_owner(
        RestorationEvaluationProcessor, 'quality_tile_size',
    ) is SkyTileProcessor
    assert config._parameter_owner(
        RestorationEvaluationProcessor, 'deconvolution_match_radius',
    ) is StarComparisonProcessor


def test_artifact_maximum_ignores_unmeasured_channels() -> None:
    """Un canal sans étoile jugeable ne masque pas l'échec d'un autre canal."""
    from lib.quality_processors import _measured_max

    channels = [dict(dark_halo_fraction=0.5), dict(dark_halo_fraction=None),
                dict(dark_halo_fraction=0.01)]
    assert _measured_max(channels, 'dark_halo_fraction') == 0.5
    assert _measured_max([dict(flat_ring_fraction=None)] * 3, 'flat_ring_fraction') is None


def test_artifact_processor_keeps_failure_of_measured_channel() -> None:
    """Agrégat réel : R en échec, G sans étoile jugeable, B conforme → échec retenu."""
    from types import SimpleNamespace
    from lib.quality_processors import (
        ArtifactQualityProcessor, ChromaticFringeProcessor, LegacyNoiseProcessor,
        StellarGhostProcessor, StellarHaloProcessor, StellarRingProcessor,
    )

    keys = ('dark_halo_fraction', 'bright_ring_fraction', 'brightest_ring_sigma',
            'ring_rebound_fraction', 'brightest_rebound_sigma', 'flat_ring_fraction')
    halos = [dict.fromkeys(keys, value) for value in (.5, None, .01)]
    children = {
        LegacyNoiseProcessor: dict(channels=[dict(noise_ratio=1.)] * 3),
        StellarRingProcessor: dict(channels=[dict(ring_fraction=0.)] * 3),
        StellarHaloProcessor: dict(channels=halos),
        ChromaticFringeProcessor: dict(chromatic_fringe_added=.04),
        StellarGhostProcessor: dict(max_stellar_ghost=.05, min_stellar_peak_ratio=.9),
    }
    fake = SimpleNamespace(children=lambda args, calls: [children[cls] for cls, _ in calls])
    result = ArtifactQualityProcessor._process(fake, argparse.Namespace(quality_mode='legacy'))
    assert all(result[f'max_{key}'] == .5 for key in keys)
    assert result['max_ring_fraction'] == 0.
    assert result['max_chromatic_fringe'] == .04
    assert result['max_stellar_ghost'] == .05
    assert result['min_stellar_peak_ratio'] == .9


def _gaussian_star(size: int, x: float, y: float, fwhm: float, peak: float) -> np.ndarray:
    """Étoile gaussienne sur un ciel nul (pixels du tableau)."""
    yy, xx = np.indices((size, size))
    s = fwhm / 2.3548
    return peak * np.exp(-((xx - x) ** 2 + (yy - y) ** 2) / (2 * s * s))


def _rgb(fwhm: float, shift: float = 0., size: int = 81, noise: float = 1e-4) -> list[np.ndarray]:
    """Plans R, G, B d'une étoile ; R et B décalés de ±shift px en x, bruit gaussien."""
    rng = np.random.default_rng(3)
    c = size // 2
    return [_gaussian_star(size, c + dx, c, fwhm, peak) + rng.normal(0, noise, (size, size))
            for dx, peak in ((shift, 1.), (0., .8), (-shift, .6))]


@pytest.mark.parametrize('shift, sharpened, expected', [
    (0., 3.0, 'nul'),      # canaux de même forme : couleur uniforme, pas de frange
    (.6, 3.0, 'ajout'),    # décalage d'origine raidi par la netteté : frange
])
def test_chromatic_fringe_measures_added_hue_at_star_edge(shift, sharpened, expected) -> None:
    """Une couleur d'étoile uniforme s'annule ; un décalage raidi crée une frange."""
    from lib.quality_processors import ChromaticFringeProcessor as P

    before = P.hue_deviation(_rgb(4.0, shift), 40, 40, 4.0)
    after = P.hue_deviation(_rgb(sharpened, shift), 40, 40, 4.0)
    assert before is not None and after is not None
    assert before[1] > P.MIN_PEAK_SIGMA
    added = after[0] - before[0]
    if expected == 'nul':
        assert before[0] < .01 and abs(added) < .01
    else:
        assert added > .03


def test_chromatic_fringe_limits() -> None:
    """Bord d'image, flux non positif et valeurs non finies : étoile non jugeable."""
    from lib.quality_processors import ChromaticFringeProcessor as P

    planes = _rgb(4.0)
    assert P.hue_deviation(planes, 5, 40, 4.0) is None
    assert P.hue_deviation(planes, 40, 40, float('nan')) is None
    assert P.hue_deviation([-p for p in planes], 40, 40, 4.0) is None
    planes[1][40, 40] = np.nan
    assert P.hue_deviation(planes, 40, 40, 4.0) is None


def test_chromatic_fringe_processor_median_and_mono() -> None:
    """Médiane du quart brillant en RGB ; None en monochrome."""
    from types import SimpleNamespace
    from lib.quality_processors import ChromaticFringeProcessor as P

    pair = dict(x_before=40.5, y_before=40.5, fwhm_before_px=4.0, reference_id=1)
    rgb = SimpleNamespace(context=SimpleNamespace(
        before=_rgb(4.0, .6), candidate=_rgb(3.0, .6), pairs=[pair], top_down=False),
        MIN_PEAK_SIGMA=P.MIN_PEAK_SIGMA, MIN_BRIGHT_STARS=P.MIN_BRIGHT_STARS,
        BRIGHT_STAR_QUANTILE=P.BRIGHT_STAR_QUANTILE, hue_deviation=P.hue_deviation)
    result = P._process(rgb, argparse.Namespace())
    assert result['fringe_star_count'] == 1
    assert result['chromatic_fringe_added'] == pytest.approx(result['fringe_stars'][0]['added'])
    assert result['chromatic_fringe_added'] > .03
    rgb.context.before, rgb.context.candidate = _rgb(4.0)[:1], _rgb(3.0)[:1]
    assert P._process(rgb, argparse.Namespace())['chromatic_fringe_added'] is None


def _star_field(fwhm: float, seed: int = 3) -> tuple[np.ndarray, list[dict[str, float]]]:
    """Champ 384² d'étoiles gaussiennes de flux conservé, ciel bruité, et ses paires."""
    rng = np.random.default_rng(seed)
    shape, sigma = (384, 384), fwhm / 2.3548
    rows, cols = rng.uniform(40, 344, (2, 60))
    fluxes = 20 * rng.lognormal(0, .8, 60)
    yy, xx = np.indices(shape)
    image = np.full(shape, .01)
    for r, c, f in zip(rows, cols, fluxes):
        image += f / (2 * np.pi * sigma ** 2) * np.exp(-((yy - r) ** 2 + (xx - c) ** 2)
                                                        / (2 * sigma ** 2))
    image += np.random.default_rng(seed + 1).normal(0, .002, shape)
    pairs = [dict(x_before=c + .5, y_before=r + .5, fwhm_before_px=3.2, reference_id=i)
             for i, (r, c) in enumerate(zip(rows, cols))]
    return image.astype(np.float32), pairs


@pytest.mark.parametrize('case', ['sharpened', 'ghost', 'unchanged'])
def test_stellar_ghost_detects_shifted_copy_and_peak_loss(case) -> None:
    """Copie décalée de (−7, +6) px à 15 % : excès > 0,02 et pics en baisse ;
    étoiles resserrées à flux conservé : excès faible et pics en hausse."""
    from lib.quality_processors import QualityContext, StellarGhostProcessor

    before, pairs = _star_field(3.2)
    after = {
        'sharpened': _star_field(2.6)[0],
        'ghost': .85 * before + .15 * np.roll(before, (-7, 6), axis=(0, 1)),
        'unchanged': before,
    }[case]
    context = QualityContext(Path('before.fits'), None, before[None], after[None], pairs=pairs)
    result = StellarGhostProcessor(context)._process(argparse.Namespace())
    assert result['peak_star_count'] >= StellarGhostProcessor.MIN_BRIGHT_STARS
    if case == 'ghost':
        assert result['max_stellar_ghost'] > .02
        assert (result['ghost']['dy_px'], result['ghost']['dx_px']) in [(-7, 6), (7, -6)]
        assert result['min_stellar_peak_ratio'] < .9
    elif case == 'sharpened':
        assert result['max_stellar_ghost'] < .02
        assert result['min_stellar_peak_ratio'] > 1.2
    else:
        assert result['max_stellar_ghost'] == pytest.approx(0, abs=1e-6)
        assert result['min_stellar_peak_ratio'] == pytest.approx(1)


def test_stellar_ghost_without_pairs_or_with_saturation_is_unknown() -> None:
    """Sans paire : mesures None ; étoile au maximum de l'image : exclue des pics."""
    from lib.quality_processors import QualityContext, StellarGhostProcessor

    before, pairs = _star_field(3.2)
    empty = StellarGhostProcessor(QualityContext(Path('b'), None, before[None], before[None]))
    result = empty._process(argparse.Namespace())
    assert result['max_stellar_ghost'] is None and result['min_stellar_peak_ratio'] is None
    flat = np.minimum(before, .9 * before.max())
    peaks = StellarGhostProcessor(QualityContext(
        Path('b'), None, flat[None], flat[None], pairs=pairs))._process(argparse.Namespace())
    assert len(peaks['peak_stars']) < len(pairs)
    assert all(s['ratio'] == pytest.approx(1) for s in peaks['peak_stars'])


def test_stellar_ghost_ignores_non_finite_pixels() -> None:
    """Un pixel non fini, avant ou après, ne fausse pas l'excès d'autocorrélation."""
    from lib.quality_processors import StellarGhostProcessor

    before, _ = _star_field(3.2)
    reference = StellarGhostProcessor.ghost_excess(before, before.copy(), 3.2)['excess']
    for side in (0, 1):
        planes = [before.copy(), before.copy()]
        planes[side][5, 7] = np.nan
        excess = StellarGhostProcessor.ghost_excess(*planes, 3.2)['excess']
        assert np.isfinite(excess) and abs(excess - reference) < .005
    nan = np.full_like(before, np.nan)
    assert StellarGhostProcessor.ghost_excess(nan, nan, 3.2) is None


def test_bounded_cache_reuses_and_evicts() -> None:
    """Cache des mesures avant : un calcul par clé, éviction de la plus ancienne."""
    from lib.quality_processors import BoundedCache, array_key

    cache, calls = BoundedCache(2), []
    for key in ('a', 'b', 'a', 'c', 'b'):
        cache.get(key, lambda key=key: calls.append(key) or key.upper())
    # « a » réutilisé ; « c » évince « b » (le moins récent), recalculé ensuite.
    assert calls == ['a', 'b', 'c', 'b']
    data = np.arange(6, dtype='float32').reshape(2, 3)
    assert array_key(data) == array_key(data.copy()) != array_key(data + 1)


def test_stellar_ghost_cache_keeps_result() -> None:
    """L'autocorrélation avant mise en cache rend le même excès qu'un calcul neuf."""
    from lib.quality_processors import StellarGhostProcessor

    before, _ = _star_field(3.2)
    after = before + .5 * np.roll(before, (6, -7), axis=(0, 1))
    StellarGhostProcessor._BEFORE_CACHE.clear()
    first = StellarGhostProcessor.ghost_excess(before, after, 3.2)
    second = StellarGhostProcessor.ghost_excess(before, after, 3.2)
    assert first == second and first['excess'] > .02


@pytest.mark.parametrize('kind', [None, 'cuda'])
def test_halo_before_measures_cache_keeps_results(kind: str | None, monkeypatch) -> None:
    """Profils et grain avec les mesures de l'image avant en cache : mêmes
    résultats qu'un calcul neuf sur deux candidats successifs, y compris un
    grain avant non mesurable (ciel constant) ; au second candidat, seules les
    fenêtres après passent au filtre médian."""
    import lib.quality_processors as qp
    from lib.quality_processors import BoundedCache, StellarHaloProcessor as H

    backend = None
    if kind is not None:
        import torch
        from lib.torch_backend import TorchComputeBackend
        backend = TorchComputeBackend('cpu')
        backend.name, backend.torch, backend.device = kind, torch, torch.device('cpu')
    before, pairs = _star_field(3.2)
    before[300:384, 300:384] = .01
    stars = [(p['x_before'] - .5, p['y_before'] - .5, p['fwhm_before_px']) for p in pairs]
    stars += [(340.0, 340.0, 3.2), (5.0, 5.0, 3.2), (100.0, 100.0, float('nan'))]
    rng = np.random.default_rng(5)
    candidates = [before + rng.normal(0, .001, before.shape).astype(np.float32),
                  before * np.float32(.9) + np.float32(.001)]
    expected = [([H.star_profiles(before, after, *star) for star in stars],
                 H.texture_kept_many(before, after, stars, backend)) for after in candidates]
    assert expected[0][1][-3:] == [None, None, None]
    assert any(v is not None for v in expected[0][1])
    planes = []
    if backend is None:
        def counted(plane, **options):
            planes.append(1)
            return median_filter(plane, **options)
        from scipy.ndimage import median_filter
        monkeypatch.setattr(qp, 'median_filter', counted)
    else:
        filtered = backend.median_filter

        def counted(stack, size, mode):
            planes.append(len(stack))
            return filtered(stack, size, mode)
        monkeypatch.setattr(backend, 'median_filter', counted)
    measured = BoundedCache(H.BEFORE_STARS)
    filtered_planes = []
    for after, (profiles, textures) in zip(candidates, expected):
        planes.clear()
        assert [H.star_profiles(before, after, *star, measured) for star in stars] == profiles
        assert H.texture_kept_many(before, after, stars, backend, measured) == textures
        filtered_planes.append(sum(planes))
    assert filtered_planes[0] == 2 * filtered_planes[1] > 0


@pytest.mark.parametrize('kind', ['cuda', 'mps'])
def test_texture_kept_many_matches_single_star(kind: str) -> None:
    """Grain groupé (fenêtres de même forme filtrées ensemble sur le moteur)
    identique à l'appel étoile par étoile par SciPy, bords et FWHM invalides
    compris."""
    import torch
    from lib.quality_processors import StellarHaloProcessor
    from lib.torch_backend import TorchComputeBackend

    rng = np.random.default_rng(13)
    before = (0.1 + rng.normal(0, 0.01, (200, 220))).astype(np.float32)
    after = (0.1 + rng.normal(0, 0.006, before.shape)).astype(np.float32)
    stars = [(60.3, 70.8, 3.1), (140.2, 90.4, 3.3), (100.0, 150.6, 4.6),
             (5.0, 5.0, 3.0), (110.0, 100.0, float('nan')), (150.5, 60.2, 2.6)]
    backend = TorchComputeBackend('cpu')
    backend.name, backend.torch, backend.device = kind, torch, torch.device('cpu')
    expected = [StellarHaloProcessor.texture_kept(before, after, *star) for star in stars]
    assert expected[3] is None and expected[4] is None and expected[0] is not None
    assert StellarHaloProcessor.texture_kept_many(before, after, stars, backend) == expected
    assert StellarHaloProcessor.texture_kept_many(before, after, stars) == expected


@pytest.mark.parametrize('dtype', [np.float32, np.float64])
@pytest.mark.parametrize('radius, fwhm', [(8, 1.3), (12, 3.7), (21, 6.95)])
def test_ring_medians_match_numpy_masks(dtype: type, radius: int, fwhm: float) -> None:
    """Médianes groupées des anneaux identiques, bit à bit, à np.median des masques d'origine
    (effectifs pairs et impairs, valeurs répétées, NaN)."""
    from lib.quality_processors import StellarRingProcessor, ring_medians

    yy, xx = np.indices((2*radius + 1, 2*radius + 1))
    rr = np.hypot(xx - radius, yy - radius)
    bins = np.arange(max(1, 0.8 * fwhm), radius - 1, 1)
    outer, gather, counts = StellarRingProcessor.ring_geometry(radius, fwhm)
    np.testing.assert_array_equal(outer, rr >= 2.5 * fwhm)
    rng = np.random.default_rng(radius)
    stamp = rng.normal(.1, .01, rr.shape).astype(dtype)
    stamp[::3, ::4] = stamp[0, 0]
    for nan in (False, True):
        if nan:
            stamp[radius, radius + 3] = np.nan
        expected = np.array([np.median(stamp[(rr >= r) & (rr < r + 1)]) for r in bins])
        actual = ring_medians(stamp, gather, counts)
        assert actual.dtype == stamp.dtype and expected.dtype == stamp.dtype
        np.testing.assert_array_equal(actual, expected)
    # Anneaux centrés : effectifs pairs par symétrie ; groupes impairs et vide construits à la main.
    groups = [np.arange(5), np.arange(7, 10), np.array([], dtype=int), np.arange(2, 13)]
    counts = np.array([len(g) for g in groups])
    gather = np.full((len(groups), counts.max()), stamp.size, dtype=np.int32)
    for row, group in enumerate(groups):
        gather[row, :len(group)] = group
    with np.errstate(invalid='ignore'), pytest.warns(RuntimeWarning):
        expected = np.array([np.median(stamp.ravel()[g]) for g in groups])
    np.testing.assert_array_equal(ring_medians(stamp, gather, counts), expected)
