"""Audit PSF et comparaison appariée : aucune moyenne de populations différentes."""
from lib.siril_api import format_commands as _format_commands, SirilCommand as _SirilCommand
import argparse
import csv
import json
from pathlib import Path
from unittest.mock import Mock

import numpy as np
import pytest
from astropy.io import fits

from lib.deconvolution import (
    SirilDeconvolutionProcessor, compare_star_catalogs, read_star_catalog,
)
from lib.processor import processor
from lib.deconvolution_quality import InsufficientPSFStars
from lib.postprocess import DeconvolutionProcessor, PhotometricColorCalibrator, _PostProcessorSequence
from lib.siril import Siril


def catalog(path, stars, layer=0, profile="Gaussian"):
    with path.open('w', newline='') as stream:
        stream.write('# exported by Siril\n')
        writer = csv.writer(stream, delimiter='\t')
        writer.writerow(['# star#', 'layer', 'X', 'Y', 'FWHMx [px]', 'FWHMy [px]', 'Sat', 'Profile', 'A', 'beta'])
        for identifier, x, width, *saturated in stars:
            writer.writerow([identifier, layer, x, 20, width, width, saturated[0] if saturated else 0, profile, .2, 2.5])
    return path


def test_comparison_uses_exact_same_cohort_despite_reordering_and_new_stars(tmp_path):
    before = catalog(tmp_path/'before.tsv', [(1, 10, 4), (2, 30, 6), (3, 50, 8), (4, 70, 20)])
    after = catalog(tmp_path/'after.tsv', [(91, 50.2, 4), (92, 10.1, 2), (93, 30.1, 3), (94, 100, 0.5)])
    result = compare_star_catalogs(before, after, 1, 3, 0.7, 0)
    assert result['status'] == 'validated'
    assert result['matched_count'] == 3
    assert result['before_fwhm_px']['median'] == 6  # Exclut l'étoile 4 absente après.
    assert result['after_fwhm_px']['median'] == 3  # Exclut la nouvelle étoile 94.
    assert result['before_fwhm_px']['count'] == result['after_fwhm_px']['count'] == 3
    assert result['median_paired_reduction_percent'] == 50
    assert [(p['reference_id'], p['after_id']) for p in result['pairs']] == [(1, 92), (2, 93), (3, 91)]
    assert result['unmatched_before_ids'] == [4]
    assert result['unmatched_after_ids'] == [94]


@pytest.mark.parametrize('before_rows,after_rows', [
    ([(1, 10, 4)], [(2, 10.1, 2), (3, 10.2, 2)]),
    ([(1, 10, 4), (2, 10.2, 4)], [(3, 10.1, 2)]),
])
def test_ambiguous_matches_are_excluded(tmp_path, before_rows, after_rows):
    result = compare_star_catalogs(catalog(tmp_path/'b', before_rows), catalog(tmp_path/'a', after_rows), 1, 3, .7, 0)
    assert result['matched_count'] == 0
    assert result['status'] == 'insufficient_matches'
    assert 'before_fwhm_px' not in result


def test_saturation_shift_and_wrong_layer(tmp_path):
    before = catalog(tmp_path/'b', [(1, 10, 4), (2, 30, 4, 1), (3, 50, float('nan'))])
    after = catalog(tmp_path/'a', [(1, 12, 2), (2, 30, 2)])
    result = compare_star_catalogs(before, after, 1, 3, .7, 0)
    assert result['matched_count'] == 0
    assert len(result['rejected_before']) == 2
    catalog(after, [(1, 10, 2)], layer=1)
    with pytest.raises(ValueError, match='canal'):
        compare_star_catalogs(before, after, 1, 3, .7, 0)


def test_minimum_fraction_and_empty_catalog(tmp_path):
    before = catalog(tmp_path/'b', [(i, 10*i, 4) for i in range(1, 11)])
    after = catalog(tmp_path/'a', [(i, 10*i, 3) for i in range(1, 4)])
    result = compare_star_catalogs(before, after, 1, 3, .7, 0)
    assert result['matched_count'] == 3
    assert result['status'] == 'insufficient_matches'
    assert 'paired_ratio' not in result
    catalog(after, [])
    assert compare_star_catalogs(before, after, 1, 3, .7, 0)['matched_count'] == 0


@pytest.mark.parametrize('matched,total,expected', [
    (999, 2000, 'insufficient_matches'), (1000, 2000, 'validated'),
    (1000, 4000, 'validated'),
    (699, 1000, 'insufficient_matches'), (700, 1000, 'validated'),
])
def test_absolute_or_relative_matching_threshold(
    tmp_path: Path, matched: int, total: int, expected: str,
) -> None:
    """1 000 paires ou 70 % suffisent exactement sur de vrais catalogues appariés."""
    indices = np.linspace(0, total-1, matched, dtype=int)
    before = catalog(tmp_path / 'before.tsv', [(i, 10*i, 4) for i in range(total)])
    after = catalog(tmp_path / 'after.tsv', [(int(i), 10*int(i), 3) for i in indices])
    result = compare_star_catalogs(before, after, 1, 10, .7, 0)
    assert result['status'] == expected
    assert result['matched_count'] == matched
    assert result['absolute_match_threshold'] == 1000
    assert result['criterion']['alternative_matched_count_threshold'] == 1000


def test_thousand_matches_still_require_spatial_representation(tmp_path: Path) -> None:
    """1 000 paires concentrées dans un seul côté ne valident pas la représentativité."""
    before = catalog(tmp_path / 'before.tsv', [(i, 10*i, 4) for i in range(4000)])
    after = catalog(tmp_path / 'after.tsv', [(i, 10*i, 3) for i in range(1000)])
    result = compare_star_catalogs(before, after, 1, 10, .7, 0)
    assert result['matched_count'] == 1000
    assert result['status'] == 'unrepresentative_matches'


def test_malformed_catalog_fails(tmp_path):
    path = tmp_path/'bad.tsv'
    path.write_text('X Y FWHM\n1 2 3\n')
    with pytest.raises(ValueError, match='En-tête'):
        read_star_catalog(path)


def arguments(*options):
    parser = argparse.ArgumentParser()
    Siril.add_arguments(parser)
    _PostProcessorSequence().add_arguments(parser)
    return parser.parse_args(['--no-deconvolution-reference-measurements', '--disable-clarity', *options])


@pytest.fixture
def simulated_siril(tmp_path, monkeypatch):
    import shlex
    image = tmp_path/'image.fit'
    fits.writeto(image, np.ones((3, 100, 100), dtype='float32'))
    runner = Mock()
    def run(script, working_dir, name):
        script = _format_commands(script)
        work = Path(working_dir)
        loaded = image
        profile = 'Gaussian'
        for line in script.splitlines():
            words = shlex.split(line)
            if not words:
                continue
            if words[0] == 'load':
                loaded = Path(words[1])
                if not loaded.is_absolute():
                    loaded = work/loaded
            if words[0] == 'setfindstar' and '-moffat' in words:
                profile = 'Moffat'
            if words[0] == 'makepsf' and words[1] == 'save':
                yy, xx = np.indices((25, 25))
                fits.writeto(work/words[2], np.exp(-((xx-12)**2+(yy-12)**2)/(2*1.6**2)), overwrite=True)
            if words[0] == 'save':
                fits.writeto(work/words[1], fits.getdata(loaded)*.9, overwrite=True)
            if words[0] == 'findstar':
                output = next(w.split('=', 1)[1] for w in words if w.startswith('-out='))
                layer = int(next(w.split('=')[1] for w in words if w.startswith('-layer=')))
                width = 3.5 if ('trial' in output or 'step_' in output) else 4
                catalog(work/output, [(i, 10*i, width) for i in range(1, 11)], layer=layer, profile=profile)
        return True
    runner.run_commands.side_effect = run
    factory = Mock(return_value=runner)
    monkeypatch.setattr('lib.deconvolution.Siril', factory)
    monkeypatch.setattr('lib.cosmic_clarity.processors.Siril', factory)
    def select(stars, source, sheet, **kwargs):
        fits.writeto(sheet, np.ones((100, 100), dtype='float32'))
        return dict(stars=stars, selected_count=len(stars), sheet_path=str(sheet))
    monkeypatch.setattr('lib.deconvolution.select_psf_stars', select)
    monkeypatch.setattr('lib.deconvolution.artifact_metrics', lambda *a, **k: dict(max_noise_ratio=1, max_ring_fraction=0))
    return image, runner, factory


OK = dict(accepted=True, artifact_failure=False, reasons=[])
WEAK = dict(accepted=False, artifact_failure=False, reasons=['insufficient_sharpening'])
RINGS = dict(accepted=False, artifact_failure=True, reasons=['stellar_rings'])
NOISE = dict(accepted=False, artifact_failure=True, reasons=['noise_amplification'])


def judge(monkeypatch: pytest.MonkeyPatch, rule) -> list[tuple[str, float, float]]:
    """Simule assess_quality selon l'essai en cours : rule(label, step, alpha) → verdict.

    Rend la liste ordonnée des essais évalués (libellé, pas, alpha).
    """
    import lib.deconvolution as module

    current: dict = {}
    seen: list[tuple[str, float, float]] = []
    evaluate = module._DeconvolutionExecution._evaluate_trial

    def tracked(self, source, before, psf, step, alpha, label):
        current.update(label=label, step=step, alpha=alpha)
        seen.append((label, step, alpha))
        return evaluate(self, source, before, psf, step, alpha, label)

    monkeypatch.setattr(module._DeconvolutionExecution, '_evaluate_trial', tracked)
    monkeypatch.setattr(module, 'assess_quality', lambda *a, **k: dict(rule(**current)))
    return seen


def test_process_saves_psf_preview_audit_and_next_input(tmp_path, simulated_siril):
    image, runner, factory = simulated_siril
    source_bytes = image.read_bytes()
    class Next(processor):
        def add_arguments(self, parser):
            pass
        def post_process(self, input_path, output_path, args=None):
            return {'seen': str(input_path)}
    sequence = _PostProcessorSequence([DeconvolutionProcessor(), Next()])
    result = sequence.post_process(image, tmp_path/'report.json', arguments(
        '--enable-deconvolution', '--deconvolution-iterations', '15', '-m', 'native', '-s', '/test/siril'))
    deconv = result['deconvolution']
    assert deconv['timings']['siril_seconds'] >= 0
    assert deconv['timings']['quality_seconds'] >= 0
    assert deconv['processing_duration_seconds'] >= 0
    factory.assert_called_once_with(siril_path='/test/siril', siril_mode='native')
    scripts = '\n'.join(_format_commands(call.args[0]) for call in runner.run_commands.call_args_list)
    assert 'findstar -layer=1 -out=01_deconvolution_siril_before_stars.tsv' in scripts
    assert 'makepsf save 01_deconvolution_siril_blind_psf.fits' in scripts
    assert 'makepsf blind -l0 -ks=15' in scripts
    assert '-iters=15 -gdstep=0.0003000 -tv -alpha=300' in scripts
    assert 'save 01_deconvolution_siril_simple_trial.fits\nclose' in scripts
    detection_script = next(
        _format_commands(call.args[0]) for call in runner.run_commands.call_args_list
        if 'simple_trial_measure' in call.kwargs.get('name', call.args[-1])
    )
    assert 'findstar' in detection_script and 'rl "-loadpsf=' not in detection_script
    for key in ('psf_path', 'psf_preview_path', 'matched_stars_path', 'output_image'):
        assert Path(deconv[key]).is_file()
    first_script = Path(deconv['scripts'][0]['command_path'])
    assert first_script.parent.name == '01_deconvolution_siril_work'
    assert not (first_script.parent / '001').exists()
    assert deconv['comparison']['matched_count'] == 10
    assert result['next']['seen'] == deconv['output_image']
    assert image.read_bytes() == source_bytes


def test_insufficient_matches_keeps_audit_without_publishing_image(tmp_path, simulated_siril):
    image, runner, _ = simulated_siril
    real_run = runner.run_commands.side_effect
    def fewer(*args, **kwargs):
        real_run(*args, **kwargs)
        import re
        for name in re.findall(r'-out=(\S+)', _format_commands(args[0])):
            if 'trial' in name or 'step_' in name:
                catalog(Path(args[1])/name, [(1, 10, 3)], layer=1)
        return True
    runner.run_commands.side_effect = fewer
    destination = tmp_path/'existing.fit'
    destination.write_bytes(b'old result')
    report = tmp_path/'deconvolution.json'
    with pytest.raises(RuntimeError, match='Aucune déconvolution efficace'):
        SirilDeconvolutionProcessor().post_process(image, report, arguments('--deconvolution-output', str(destination)))
    audit = json.loads(report.read_text())
    assert audit['status'] == 'no_safe_improvement'
    assert audit['attempts'][0]['comparison']['status'] == 'insufficient_matches'
    assert Path(audit['psf_selections'][0]['psf_preview_path']).is_file()
    assert 'output_image' not in audit
    assert destination.read_bytes() == b'old result'


@pytest.mark.parametrize('options', [
    ['--deconvolution-iterations', '0'], ['--deconvolution-psf-size', '24'],
    ['--deconvolution-min-stars', '2'], ['--deconvolution-match-radius', 'nan'],
    ['--deconvolution-min-match-fraction', '1.5'],
])
def test_invalid_parameters(tmp_path, simulated_siril, options):
    image, _, factory = simulated_siril
    with pytest.raises(ValueError):
        SirilDeconvolutionProcessor().post_process(image, tmp_path/'report.json', arguments(*options))
    factory.assert_not_called()


def test_order_and_default_activation() -> None:
    """La restauration et le rendu final sont actifs par défaut."""
    sequence = _PostProcessorSequence()
    assert isinstance(sequence.processors[-5], PhotometricColorCalibrator)
    assert isinstance(sequence.processors[-3], DeconvolutionProcessor)
    assert sequence.processors[-2].get_prefix() == 'denoise'
    assert sequence.processors[-1].get_prefix() == 'autoghs'
    assert arguments().enable_denoise is True
    assert arguments().enable_deconvolution is True
    assert arguments().enable_photometry is True
    assert all(processor.enabled_by_default for processor in sequence.processors[:-1])
    assert arguments().enable_autoghs is True
    assert arguments('--disable-deconvolution').enable_deconvolution is False
    assert arguments('--disable-photometry').enable_photometry is False


def test_fallback_stops_at_artifacts_and_refines_previous_step(tmp_path, simulated_siril, monkeypatch):
    """Grille géométrique arrêtée au premier artefact, puis moyenne géométrique."""
    image, runner, _ = simulated_siril
    judge(monkeypatch, lambda label, step, alpha:
          WEAK if label == 'simple_trial' else
          (OK if step <= .0006 else RINGS) if label.startswith('central') else OK)
    result = SirilDeconvolutionProcessor().post_process(image, tmp_path/'report.json', arguments(
        '--deconvolution-adaptive', '--deconvolution-psf-method', 'stars',
        '--deconvolution-alpha', '3000', '--deconvolution-max-step', '.0016'))
    assert result['selected_step'] == pytest.approx(np.sqrt(.0004 * .0008))
    assert result['selected_alpha'] == 3000
    assert result['search_stopped_at_step'] == .0008
    attempts = result['attempts']
    assert [a['label'] for a in attempts] == [
        'simple_trial', 'central_a3000_step_4p00', 'central_a3000_step_8p00',
        'central_a3000_step_5p66', 'full_trial']
    assert all(a['alpha'] == 3000 for a in attempts)
    assert attempts[1]['source_path'] == attempts[2]['source_path'] == result['crop']['path']
    assert attempts[0]['source_path'] == attempts[-1]['source_path'] == result['original_image_path']
    assert fits.getdata(result['crop']['path']).shape == (3, 33, 33)
    assert attempts[1]['psf_path'] == attempts[-1]['psf_path']
    assert result['psf_selections'][1]['profile'] == 'Moffat'
    assert result['attempts'][1]['comparison']['min_match_fraction'] == 0.7
    scripts = '\n'.join(_format_commands(call.args[0]) for call in runner.run_commands.call_args_list)
    # Détection Moffat sans fenêtre absolue ; la planche normalisée garde la sienne.
    assert 'setfindstar -moffat -roundness=0.8\n' in scripts
    assert '-minA=0.1 -maxA=0.7' in scripts
    window = result['psf_selections'][1]['amplitude_window']
    assert window['method'] == 'quantile' and window['max_amplitude'] == .7


def test_full_frame_must_pass_after_crop_success(tmp_path, simulated_siril, monkeypatch):
    """Chaque meilleur candidat de zone est revérifié en plein champ, sinon rejet."""
    image, _, _ = simulated_siril
    seen = judge(monkeypatch, lambda label, step, alpha:
                 WEAK if label == 'simple_trial' else OK if label.startswith('central') else NOISE)
    destination = tmp_path/'existing.fit'
    destination.write_bytes(b'previous')
    with pytest.raises(RuntimeError, match='Aucune déconvolution efficace'):
        SirilDeconvolutionProcessor().post_process(image, tmp_path/'report.json', arguments('--deconvolution-adaptive', '--deconvolution-max-step', '.0004', '--deconvolution-output', str(destination)))
    assert destination.read_bytes() == b'previous'
    assert [label for label, *_ in seen if label.startswith('full')] == ['full_trial', 'full_trial_2']


def test_default_does_not_escalate_an_ineffective_trial(tmp_path, simulated_siril, monkeypatch):
    image, runner, _ = simulated_siril
    monkeypatch.setattr('lib.deconvolution.assess_quality', lambda *a, **k:
                        dict(accepted=False, artifact_failure=False, reasons=['insufficient_sharpening']))
    with pytest.raises(RuntimeError, match='Aucune déconvolution efficace'):
        SirilDeconvolutionProcessor().post_process(image, tmp_path/'report.json', arguments('--no-deconvolution-adaptive'))
    report = json.loads((tmp_path/'report.json').read_text())
    assert len(report['attempts']) == 1
    assert 'crop' not in report
    assert report['regularization'] == 'TV'
    assert report['psf_method'] == 'blind'


def test_default_enables_adaptive_search(tmp_path, simulated_siril, monkeypatch):
    """Par défaut, deux régularisations ont chacune leur recherche de pas."""
    image, _, _ = simulated_siril
    judge(monkeypatch, lambda label, step, alpha:
          WEAK if label == 'simple_trial' else
          (OK if alpha == 300 or step < .0008 else RINGS) if label.startswith('central') else OK)
    result = SirilDeconvolutionProcessor().post_process(image, tmp_path/'report.json', arguments(
        '--deconvolution-psf-method', 'stars', '--deconvolution-max-step', '.0008'))
    searches = {search['alpha']: search for search in result['adaptive_searches']}
    assert searches[300]['selected_step'] == .0008 and searches[300]['stopped_at_step'] is None
    assert searches[1000]['stopped_at_step'] == .0008
    assert searches[1000]['selected_step'] == pytest.approx(np.sqrt(.0004 * .0008))
    assert result['selected_alpha'] == 300 and result['selected_step'] == .0008
    work_dir = Path(result['attempts'][0]['candidate_image_path']).parent
    assert work_dir.name == 'report_work'
    assert not (work_dir / '001').exists()


def test_moffat_failure_keeps_numbered_audit(
    tmp_path: Path,
    simulated_siril: tuple[Path, Mock, Mock],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Une PSF centrale inutilisable rejette le repli, sans erreur fatale de PSF."""
    image, _, _ = simulated_siril
    monkeypatch.setattr('lib.deconvolution.assess_quality', lambda *a, **k:
                        dict(accepted=False, artifact_failure=False, reasons=['insufficient_sharpening']))
    monkeypatch.setattr('lib.deconvolution.select_psf_stars', Mock(
        side_effect=InsufficientPSFStars('PSF : seulement 1 étoiles fines et isolées ; minimum 3')))
    report = tmp_path / 'report.json'
    original = image.read_bytes()
    with pytest.raises(RuntimeError, match='Aucune déconvolution efficace'):
        SirilDeconvolutionProcessor().post_process(image, report, arguments())
    audit = json.loads(report.read_text())
    assert audit['status'] == 'no_safe_improvement'
    assert [a['number'] for a in audit['attempts']] == [1, 2]
    assert audit['attempts'][1]['label'] == 'central_moffat'
    assert audit['attempts'][1]['status'] == 'failed'
    assert 'minimum 3' in audit['adaptive_psf_error']
    assert len(audit['adaptive_crop_attempts']) == 4
    assert audit['crop']['dimension_fraction'] == 1.0
    assert image.read_bytes() == original


def test_failed_central_trial_continues_to_next_step(
    tmp_path: Path,
    simulated_siril: tuple[Path, Mock, Mock],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Une erreur Siril locale laisse essayer le pas suivant et le champ entier."""
    image, runner, _ = simulated_siril
    real_run = runner.run_commands.side_effect

    def run(script: str, working_dir: str, name: str) -> bool:
        """Simule l’échec d’un seul essai central."""
        script = _format_commands(script)
        if 'central_a3000_step_4p00' in name:
            return False
        return real_run(script, working_dir, name)

    runner.run_commands.side_effect = run
    judge(monkeypatch, lambda label, step, alpha: WEAK if label == 'simple_trial' else OK)
    result = SirilDeconvolutionProcessor().post_process(image, tmp_path / 'report.json', arguments(
        '--deconvolution-max-step', '.0008', '--deconvolution-alpha', '3000'))
    assert result['status'] == 'accepted'
    assert result['selected_step'] == .0008
    assert [a['number'] for a in result['attempts']] == [1, 2, 3, 4]
    assert result['attempts'][1]['status'] == 'failed'


def test_clarity_selected_after_real_moffat_failure(
    tmp_path: Path,
    simulated_siril: tuple[Path, Mock, Mock],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Le candidat Clarity reste sélectionnable après l’échec réel du repli Siril."""
    import sys
    from shutil import copyfile
    from types import SimpleNamespace
    from lib.cosmic_clarity import processors

    image, _, _ = simulated_siril

    class FakeEngine:
        """Produit un candidat sans GPU pour vérifier la sélection comparative."""

        def __init__(self, *args: object) -> None:
            """Accepte les paramètres du moteur de production."""

        def process(
            self, source: Path, destination: Path,
            *args: object, **kwargs: object,
        ) -> dict[str, str]:
            """Copie l’entrée ; les métriques contrôlées déterminent l’acceptation."""
            copyfile(source, destination)
            return {'device': 'test'}

    monkeypatch.setitem(sys.modules, 'lib.cosmic_clarity.inference', SimpleNamespace(CosmicClarityEngine=FakeEngine))
    monkeypatch.setattr(processors, 'compare_star_catalogs', lambda *a, **k: {
        'status': 'validated', 'pairs': [], 'before_fwhm_px': {'mean': 4},
        'after_fwhm_px': {'mean': 3}, 'paired_ratio': {'median': .75},
        'before_roundness': {'mean': 1}, 'after_roundness': {'mean': 1},
    })
    monkeypatch.setattr(processors, 'artifact_metrics', lambda *a, **k:
                        dict(max_noise_ratio=1, max_ring_fraction=0))
    monkeypatch.setattr('lib.deconvolution.assess_quality', lambda *a, **k:
                        dict(accepted=False, artifact_failure=False, reasons=['insufficient_sharpening']))
    monkeypatch.setattr('lib.deconvolution.select_psf_stars', Mock(side_effect=ValueError('PSF : minimum 3')))
    result = DeconvolutionProcessor().post_process(image, tmp_path / 'report.json', arguments('--enable-clarity'))
    assert result['status'] == 'accepted'
    assert result['selected_engine'] == 'cosmic_clarity'
    assert Path(result['output_image']).is_file()
    siril = result['evaluations']['siril']
    assert siril['status'] == 'no_safe_improvement'
    assert siril['attempts'][1]['status'] == 'failed'
    assert siril['attempts'][1]['number'] == 2


@pytest.mark.parametrize('minimum_width,expected_fraction', [(50, 0.5), (100, 1.0)])
def test_adaptive_psf_expands_until_enough_stars(
    tmp_path: Path,
    simulated_siril: tuple[Path, Mock, Mock],
    monkeypatch: pytest.MonkeyPatch,
    minimum_width: int,
    expected_fraction: float,
) -> None:
    """Une zone centrale pauvre en étoiles est élargie avant la recherche du pas."""
    import lib.deconvolution as module

    image, _, _ = simulated_siril
    select = module.select_psf_stars
    tested_widths = []

    def select_expanded(stars, source, sheet, **kwargs):
        """Simule le manque d’étoiles jusqu’à la largeur attendue."""
        width = fits.getdata(source).shape[-1]
        tested_widths.append(width)
        if width < minimum_width:
            raise InsufficientPSFStars('PSF : seulement 2 étoiles fines et isolées ; minimum 3')
        return select(stars, source, sheet, **kwargs)

    monkeypatch.setattr(module, 'select_psf_stars', select_expanded)
    judge(monkeypatch, lambda label, step, alpha: WEAK if label == 'simple_trial' else OK)
    original = image.read_bytes()
    result = SirilDeconvolutionProcessor().post_process(image, tmp_path / 'report.json',
                          arguments('--deconvolution-max-step', '.0004'))
    assert result['status'] == 'accepted'
    assert result['crop']['dimension_fraction'] == expected_fraction
    assert tested_widths == ([33, 50] if minimum_width == 50 else [33, 50, 66, 100])
    assert result['adaptive_crop_attempts'][-1]['status'] == 'accepted'
    assert all(attempt['status'] == 'insufficient_stars'
               for attempt in result['adaptive_crop_attempts'][:-1])
    assert result['selected_step'] == .0004
    assert image.read_bytes() == original


@pytest.mark.parametrize('empty_labels,expected_fraction', [
    (('central',), 0.5),
    (('central', 'central_expand_1', 'central_expand_2', 'central_expand_3'), None),
])
def test_adaptive_psf_expands_when_findstar_writes_no_catalog(
    tmp_path: Path,
    simulated_siril: tuple[Path, Mock, Mock],
    monkeypatch: pytest.MonkeyPatch,
    empty_labels: tuple[str, ...],
    expected_fraction: float | None,
) -> None:
    """Sans étoile retenue, Siril n'écrit pas le TSV : la zone est élargie.

    Cas M51 : findstar Moffat (amplitude 0,1–0,7) ne retient aucune étoile au
    centre. L'absence de fichier ne doit pas devenir une erreur technique.
    """
    _, runner, _ = simulated_siril
    simulate = runner.run_commands.side_effect

    def run_without_catalog(script, working_dir, name):
        """Exécute la simulation puis retire les catalogues Moffat sans étoile."""
        result = simulate(script, working_dir, name)
        for label in empty_labels:
            (Path(working_dir) / f'{label}_moffat_stars.tsv').unlink(missing_ok=True)
        return result

    runner.run_commands.side_effect = run_without_catalog
    judge(monkeypatch, lambda label, step, alpha: WEAK if label == 'simple_trial' else OK)
    image, _, _ = simulated_siril
    args = arguments('--deconvolution-max-step', '.0004')
    if expected_fraction is None:
        with pytest.raises(RuntimeError, match='Aucune déconvolution efficace'):
            SirilDeconvolutionProcessor().post_process(image, tmp_path / 'report.json', args)
        audit = json.loads((tmp_path / 'report.json').read_text())
        assert audit['status'] == 'no_safe_improvement'
        assert 'findstar n\'a retenu aucune étoile' in audit['adaptive_psf_error']
        assert len(audit['adaptive_crop_attempts']) == 4
        return
    result = SirilDeconvolutionProcessor().post_process(image, tmp_path / 'report.json', args)
    assert result['status'] == 'accepted'
    assert result['crop']['dimension_fraction'] == expected_fraction
    first = result['adaptive_crop_attempts'][0]
    assert first['status'] == 'insufficient_stars'
    assert 'catalogue non écrit' in first['error']


def star(identifier: int, amplitude: float, layer: int = 1) -> dict:
    """Mesure stellaire minimale pour la fenêtre d'amplitude."""
    return dict(id=identifier, layer=layer, x=0., y=0., fwhm_x=3., fwhm_y=3., fwhm=3.,
                amplitude=amplitude, beta=2.5)


def test_psf_amplitude_window_is_relative_to_the_image() -> None:
    """Le minimum suit le quantile des amplitudes ; 0,7 reste le maximum.

    Cas M51 : amplitudes linéaires de 0,0002 à 0,07, aucune dans l'ancienne
    fenêtre fixe 0,1–0,7.
    """
    from lib.deconvolution import psf_amplitude_window

    faint = [star(i, a) for i, a in enumerate(np.geomspace(2e-4, .07, 101))]
    others = [star(200, .9), star(201, float('nan')), star(202, 0.), star(203, .05, layer=0)]
    window = psf_amplitude_window(faint + others, .75, 1)
    assert window['star_count'] == 101 and window['max_amplitude'] == .7
    assert window['min_amplitude'] == pytest.approx(np.quantile(np.geomspace(2e-4, .07, 101), .75))
    assert 1e-3 < window['min_amplitude'] < .1
    bright = [star(i, a) for i, a in enumerate(np.linspace(.1, .6, 11))]
    assert psf_amplitude_window(bright, 0., 1)['min_amplitude'] == pytest.approx(.1)
    with pytest.raises(InsufficientPSFStars, match='aucune étoile'):
        psf_amplitude_window(others, .75, 1)


@pytest.mark.parametrize('value', [-.1, 1., float('nan')])
def test_invalid_psf_amplitude_quantile(tmp_path: Path, simulated_siril, value: float) -> None:
    """Le quantile d'amplitude est validé avant tout appel Siril."""
    image, runner, _ = simulated_siril
    with pytest.raises(ValueError, match='Paramètres de sélection'):
        SirilDeconvolutionProcessor().post_process(
            image, tmp_path / 'report.json',
            arguments('--deconvolution-psf-amplitude-quantile', str(value)))
    runner.run_commands.assert_not_called()


def test_adaptive_step_grid_and_file_labels() -> None:
    """Grille ×2 depuis 0,0004 jusqu'au pas maximal ; libellés sans point."""
    from lib.deconvolution import adaptive_steps, trial_label

    assert adaptive_steps(.0004) == [.0004]
    assert adaptive_steps(.05) == pytest.approx([.0004 * 2 ** k for k in range(7)])
    assert adaptive_steps(.0256) == pytest.approx([.0004 * 2 ** k for k in range(7)])
    assert trial_label('central', 300., .0004) == 'central_a300_step_4p00'
    assert trial_label('central', 1000., np.sqrt(.0004 * .0008)) == 'central_a1000_step_5p66'
    assert '.' not in trial_label('central', 2.5, .0256)


def test_better_keeps_strongest_accepted_sharpening() -> None:
    """L'essai simple accepté ne masque pas un essai adaptatif plus efficace."""
    from lib.deconvolution import _DeconvolutionExecution as Execution

    simple = dict(label='simple', comparison=dict(paired_ratio=dict(median=.97)))
    adaptive = dict(label='full', comparison=dict(paired_ratio=dict(median=.85)))
    assert Execution._better(simple, adaptive) is adaptive
    assert Execution._better(adaptive, simple) is adaptive
    assert Execution._better(simple, None) is simple
    assert Execution._better(None, None) is None


def test_saved_single_alpha_is_still_accepted(tmp_path: Path, simulated_siril, monkeypatch) -> None:
    """Une configuration mémorisée avant la liste d'alphas reste utilisable."""
    from lib.config import Config

    image, _, _ = simulated_siril
    judge(monkeypatch, lambda label, step, alpha: WEAK)
    config = Config(tmp_path / 'settings.json')
    config.set('deconvolution_alpha', 3000)
    parser = argparse.ArgumentParser()
    Siril.add_arguments(parser)
    config.register(SirilDeconvolutionProcessor, parser)
    args = config.parse_args(parser, ['--no-deconvolution-adaptive'])
    assert args.deconvolution_alpha == 3000
    with pytest.raises(RuntimeError, match='Aucune déconvolution efficace'):
        SirilDeconvolutionProcessor().post_process(image, tmp_path / 'report.json', args)
    audit = json.loads((tmp_path / 'report.json').read_text())
    assert audit['alphas'] == [3000.] and audit['attempts'][0]['alpha'] == 3000.


@pytest.mark.parametrize('options', [
    ('--deconvolution-alpha', '0'), ('--deconvolution-alpha', '300', 'nan'),
    ('--deconvolution-max-step', '.0003'), ('--deconvolution-max-step', '.2'),
])
def test_invalid_alpha_or_max_step(tmp_path: Path, simulated_siril, options) -> None:
    """Alphas non finis ou nuls et pas maximal hors [0,0004 ; 0,1] sont refusés."""
    image, runner, _ = simulated_siril
    with pytest.raises(ValueError):
        SirilDeconvolutionProcessor().post_process(image, tmp_path / 'report.json', arguments(*options))
    runner.run_commands.assert_not_called()


def test_quality_logs_explain_borderline_gain(caplog: pytest.LogCaptureFixture) -> None:
    """Le journal distingue un gain moyen sous 2 % du gain médian conforme."""
    from lib.deconvolution_quality import assess_quality, log_quality_diagnostics

    comparison = dict(status='validated', before_fwhm_px={'mean': 3.707626550385837},
                      after_fwhm_px={'mean': 3.6336885966762686},
                      paired_ratio={'median': 0.9799901569832803},
                      before_roundness={'mean': 0.8995785846915744},
                      after_roundness={'mean': 0.8973398027981765})
    artifacts = dict(max_noise_ratio=1.0367, max_ring_fraction=0.0)
    quality = assess_quality(comparison, artifacts)
    with caplog.at_level('INFO'):
        log_quality_diagnostics('Siril', comparison, quality, artifacts)
    assert 'gain moyen : +1.9942 % ; minimum 2.0000 % ; REJET' in caplog.text
    assert 'gain médian apparié : +2.0010 % ; minimum 2.0000 % ; conforme' in caplog.text
    assert 'rapport de bruit après/avant : 1.03670 ; maximum 1.15000 ; conforme' in caplog.text


def test_quality_logs_explain_unrepresented_flux(caplog: pytest.LogCaptureFixture) -> None:
    """Une strate sans correspondance expose ses effectifs et son seuil de rejet."""
    from lib.deconvolution_quality import log_quality_diagnostics

    comparison = dict(status='unrepresentative_matches', matched_count=1128,
                      valid_before_count=1852, matched_fraction_before=1128/1852,
                      min_stars=30, min_match_fraction=0.0, match_radius_px=1.24,
                      representation=dict(matched_fraction=1128/1852,
                                          min_relative_retention=0.5, reasons=[], groups=[
                          dict(kind='brightness', index=0, matched_count=0,
                               reference_count=463, retention=0.0,
                               evaluated=True, accepted=False)]))
    with caplog.at_level('INFO'):
        log_quality_diagnostics('Clarity', comparison, {})
    assert '1128/1852 étoiles' in caplog.text
    assert 'fraction globale non bloquante' in caplog.text
    assert 'classe de flux 0 : 0/463 étoiles retrouvées (0.00 %) ; minimum 30.45 % ; REJET' in caplog.text


def test_execution_options_are_independent(
    tmp_path: Path, simulated_siril: tuple[Path, Mock, Mock],
) -> None:
    """Chaque exécution capture ses options sans partager les essais ou les mutations du CLI."""
    from lib.deconvolution import _DeconvolutionExecution

    image, _, _ = simulated_siril
    args = arguments('--deconvolution-iterations', '12')
    first = _DeconvolutionExecution(image, tmp_path / 'first.json', args)
    args.deconvolution_iterations = 24
    second = _DeconvolutionExecution(image, tmp_path / 'second.json', args)
    assert first._option('iterations', 10) == 12
    assert second._option('iterations', 10) == 24
    first.result['attempts'].append({'number': 1})
    assert second.result['attempts'] == []
    assert first.work != second.work
