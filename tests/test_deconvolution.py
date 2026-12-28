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
    return parser.parse_args(['--no-deconvolution-reference-measurements', '--disable-clarity',
                              '--no-deconvolution-rl', *options])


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

    def kernel(image, stars, layer, size):
        """PSF empirique simulée : l'image de test n'a pas d'étoiles réelles."""
        yy, xx = np.indices((size, size)) - size // 2
        psf = np.exp(-(xx**2 + yy**2) / (2 * 1.6**2)).astype('float32')
        return psf / psf.sum(), dict(method='empirical_median', star_count=len(stars),
                                    size=size, moment_roundness=1.)
    monkeypatch.setattr('lib.deconvolution.empirical_psf', kernel)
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
    # Taille auto : FWHM médiane 4 px du catalogue simulé → 2 × ceil(2 × 4) + 1.
    assert 'makepsf blind -l0 -ks=17' in scripts
    # Image de test de maximum 1 : le pas Siril vaut le pas normalisé.
    assert '-iters=15 -gdstep=0.0003000000 -tv -alpha=300' in scripts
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


def no_bright_crop(monkeypatch: pytest.MonkeyPatch) -> None:
    """Isole la logique de recherche : pas de zone de contrôle des étoiles brillantes."""
    monkeypatch.setattr('lib.deconvolution._DeconvolutionExecution._bright_crop',
                        lambda self, before: None)


def test_fallback_stops_at_artifacts_and_refines_previous_step(tmp_path, simulated_siril, monkeypatch):
    """Grille géométrique arrêtée au premier artefact, puis moyenne géométrique."""
    no_bright_crop(monkeypatch)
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
        'simple_trial', 'central_a3000_step_1p00', 'central_a3000_step_2p00',
        'central_a3000_step_4p00', 'central_a3000_step_8p00',
        'central_a3000_step_5p66', 'full_trial']
    assert all(a['alpha'] == 3000 for a in attempts)
    assert attempts[1]['source_path'] == attempts[4]['source_path'] == result['crop']['path']
    assert attempts[0]['source_path'] == attempts[-1]['source_path'] == result['original_image_path']
    assert fits.getdata(result['crop']['path']).shape == (3, 33, 33)
    assert attempts[1]['psf_path'] == attempts[-1]['psf_path']
    assert result['psf_selections'][1]['profile'] == 'Moffat'
    assert result['attempts'][1]['comparison']['min_match_fraction'] == 0.7
    scripts = '\n'.join(_format_commands(call.args[0]) for call in runner.run_commands.call_args_list)
    # Détection Moffat sans fenêtre absolue ; PSF empirique, sans makepsf stars.
    assert 'setfindstar -moffat -roundness=0.8\n' in scripts
    assert 'makepsf stars' not in scripts and '-minA=' not in scripts
    assert result['psf_selections'][1]['psf_construction']['method'] == 'empirical_median'
    window = result['psf_selections'][1]['amplitude_window']
    assert window['method'] == 'quantile' and window['max_amplitude'] == .7


def test_full_frame_must_pass_after_crop_success(tmp_path, simulated_siril, monkeypatch):
    """Chaque meilleur candidat de zone est revérifié en plein champ, sinon rejet."""
    no_bright_crop(monkeypatch)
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


def test_full_image_tries_best_selection_score_first(tmp_path, simulated_siril, monkeypatch):
    """À FWHM égale, l'alpha le moins bruité sur la zone est essayé d'abord sur l'image entière."""
    image, _, _ = simulated_siril
    seen = judge(monkeypatch, lambda label, step, alpha: WEAK if label == 'simple_trial' else OK)
    monkeypatch.setattr('lib.deconvolution.artifact_metrics', lambda *a, **k: dict(
        max_noise_ratio=1.3 if seen[-1][2] == 300 else 1., max_ring_fraction=0))
    result = SirilDeconvolutionProcessor().post_process(image, tmp_path/'report.json', arguments(
        '--deconvolution-psf-method', 'stars', '--deconvolution-max-step', '.0004'))
    scores = {search['alpha']: search['selected_score'] for search in result['adaptive_searches']}
    assert scores[1000] - scores[300] == pytest.approx(.2 * .3)
    assert [s for s in seen if s[0].startswith('full')] == [('full_trial', .0004, 1000.)]
    assert result['selected_alpha'] == 1000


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
        if 'central_a3000_step_1p00' in name:
            return False
        return real_run(script, working_dir, name)

    runner.run_commands.side_effect = run
    no_bright_crop(monkeypatch)
    judge(monkeypatch, lambda label, step, alpha: WEAK if label == 'simple_trial' else OK)
    result = SirilDeconvolutionProcessor().post_process(image, tmp_path / 'report.json', arguments(
        '--deconvolution-max-step', '.0008', '--deconvolution-alpha', '3000'))
    assert result['status'] == 'accepted'
    assert result['selected_step'] == .0008
    assert [a['number'] for a in result['attempts']] == [1, 2, 3, 4, 5, 6]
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

    Cas d'un champ peu lumineux : findstar Moffat (amplitude 0,1–0,7) ne
    retient aucune étoile au centre. L'absence de fichier ne doit pas devenir une erreur technique.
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

    Cas d'un champ peu lumineux : amplitudes linéaires de 0,0002 à 0,07,
    aucune dans l'ancienne fenêtre fixe 0,1–0,7.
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


@pytest.mark.parametrize('step,gain,expected', [
    (.0001, .001, .0016),            # gain de l'ordre du bruit : saut maximal ×16
    (.0001, 0., .0016), (.0001, -.01, .0016),
    (.0016, .013, .0016 * .04 / .013),  # saut proportionnel : viser 2 × 2 %
    (.0001, .03, .0002),             # gain déjà proche de la cible : ×2 au moins
    (.0001, None, .0002),            # appariement non validé : saut prudent
    (.04, .001, .05),                # jamais au-delà du pas maximal
])
def test_next_adaptive_step_jumps_toward_target_gain(step, gain, expected) -> None:
    """Saut = 2 × gain minimal / gain mesuré, borné à [×2, ×16] et au pas maximal."""
    from lib.deconvolution import next_adaptive_step

    assert next_adaptive_step(step, gain, .02, .05) == pytest.approx(expected)


def test_sharpening_gain_keeps_weakest_measure() -> None:
    """Gain le plus faible de la moyenne et de la médiane ; None sans appariement validé."""
    from lib.deconvolution import sharpening_gain

    comparison = dict(status='validated', before_fwhm_px={'mean': 4.}, after_fwhm_px={'mean': 3.8},
                      paired_ratio={'median': .97})
    assert sharpening_gain(comparison) == pytest.approx(.03)
    assert sharpening_gain(dict(status='insufficient_matches')) is None


def test_step_search_jumps_then_bisects() -> None:
    """Gain ≈ 8 × pas, artefacts au-delà de 48e-4 : 5 pas au lieu de 8.

    1e-4 (0,08 %) → ×16 → 16e-4 (1,28 %) → ×3,125 → 50e-4 artefact, puis
    dichotomie 28,3e-4 et 37,6e-4 : rapport 50/37,6 ≤ √2, arrêt."""
    from types import SimpleNamespace
    from lib.deconvolution import _DeconvolutionExecution as Execution

    def trial(source, before, psf, step, alpha, label):
        gain = 8 * step
        accepted = gain >= .02 and step <= .0048
        return dict(label=label, step=step, alpha=alpha,
                    comparison=dict(status='validated', before_fwhm_px={'mean': 4.},
                                    after_fwhm_px={'mean': 4 * (1 - gain)},
                                    paired_ratio={'median': 1 - gain}),
                    quality=dict(accepted=accepted, artifact_failure=step > .0048),
                    artifacts=dict(max_ring_fraction=0., max_noise_ratio=1.))

    fake = SimpleNamespace(_trial=trial, _score=Execution._score,
                           quality_settings=dict(min_gain=.02), max_step=.05)
    search = Execution._search_steps(fake, 'crop', 'before', 'psf', 300.)
    assert search['trials'] == ['central_a300_step_1p00', 'central_a300_step_16p00',
                                'central_a300_step_50p00', 'central_a300_step_28p28',
                                'central_a300_step_37p61']
    assert search['stopped_at_step'] == pytest.approx(.005)
    assert search['selected_step'] == pytest.approx(np.sqrt(np.sqrt(.0016 * .005) * .005))


def test_candidate_without_stars_is_an_artifact() -> None:
    """findstar vide sur un candidat arrête la montée ; une PSF manquante reste technique."""
    from types import SimpleNamespace
    from lib.deconvolution import _DeconvolutionExecution as Execution

    fake = SimpleNamespace(result=dict(attempts=[]), _save_report=lambda: None)
    empty = InsufficientPSFStars("findstar n'a retenu aucune étoile")
    trial = Execution._record_failure(fake, 'central_a300_step_16p00', empty, candidate=True)
    assert trial['quality']['artifact_failure'] is True
    assert Execution._record_failure(fake, 'central_moffat', empty)['quality'][
        'artifact_failure'] is False
    assert Execution._record_failure(fake, 'full_trial', RuntimeError('Siril'), candidate=True)[
        'quality']['artifact_failure'] is False
    assert [a['number'] for a in fake.result['attempts']] == [1, 2, 3]

    def no_stars(*_):
        raise empty

    fake = SimpleNamespace(result=dict(attempts=[]), _save_report=lambda: None,
                           _evaluate_trial=no_stars,
                           _record_failure=lambda *a, **k: Execution._record_failure(fake, *a, **k))
    attempt = Execution._trial(fake, 'crop', 'before', 'psf', .0016, 300., 'central_a300_step_16p00')
    assert attempt['quality']['artifact_failure'] is True


def test_adaptive_file_labels() -> None:
    """Libellés de fichiers sans point : Siril lirait un point comme une extension."""
    from lib.deconvolution import trial_label

    assert trial_label('central', 300., .0004) == 'central_a300_step_4p00'
    assert trial_label('central', 1000., np.sqrt(.0004 * .0008)) == 'central_a1000_step_5p66'
    assert '.' not in trial_label('central', 2.5, .0256)


def scored(label, ratio, noise=1.):
    """Essai accepté minimal : FWHM moyenne et médiane au rapport ``ratio``, bruit ``noise``."""
    return dict(label=label, comparison=dict(before_fwhm_px={'mean': 4.}, after_fwhm_px={'mean': 4 * ratio},
                                             paired_ratio=dict(median=ratio)),
                artifacts=dict(max_ring_fraction=0., max_noise_ratio=noise))


def test_better_keeps_best_selection_score() -> None:
    """L'essai simple accepté ne masque pas un essai adaptatif de meilleur score."""
    from lib.deconvolution import _DeconvolutionExecution as Execution

    simple, adaptive = scored('simple', .97), scored('full', .85)
    assert Execution._better(simple, adaptive) is adaptive
    assert Execution._better(adaptive, simple) is adaptive
    assert Execution._better(simple, None) is simple
    assert Execution._better(None, None) is None
    # Un peu plus fin mais bruité : 4·0,04 − 0,2·0,5 = 0,06 < 4·0,03 = 0,12.
    assert Execution._better(scored('fin', .96, 1.5), scored('sobre', .97)) ['label'] == 'sobre'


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
    ('--deconvolution-max-step', '.00005'), ('--deconvolution-max-step', '.2'),
])
def test_invalid_alpha_or_max_step(tmp_path: Path, simulated_siril, options) -> None:
    """Alphas non finis ou nuls et pas maximal hors [0,0001 ; 0,1] sont refusés."""
    image, runner, _ = simulated_siril
    with pytest.raises(ValueError):
        SirilDeconvolutionProcessor().post_process(image, tmp_path / 'report.json', arguments(*options))
    runner.run_commands.assert_not_called()


def elliptical_stars(path: Path, positions, *, sx: float, sy: float, angle_deg: float,
                     roworder: str | None = None, size: int = 120) -> None:
    """Écrit un RGB de gaussiennes elliptiques aux positions Siril (x, y depuis le bas, .5)."""
    height = width = size
    yy, xx = np.indices((height, width), dtype=float)
    t = np.radians(angle_deg)
    plane = np.full((height, width), .01)
    for x, y in positions:
        dx, dy = xx - (x - .5), yy - (y - .5)
        u, v = dx * np.cos(t) + dy * np.sin(t), -dx * np.sin(t) + dy * np.cos(t)
        plane += .3 * np.exp(-.5 * ((u / sx) ** 2 + (v / sy) ** 2))
    header = fits.Header()
    if roworder:
        header['ROWORDER'] = roworder
        plane = plane[::-1] if roworder == 'TOP-DOWN' else plane
    fits.writeto(path, np.stack([plane] * 3).astype('float32'), header)


def kernel_shape(kernel: np.ndarray) -> tuple[float, float, float]:
    """Centroïde (x, y) relatif au centre et angle du grand axe, en degrés."""
    yy, xx = np.indices(kernel.shape) - kernel.shape[0] // 2
    mx, my = (kernel * xx).sum(), (kernel * yy).sum()
    cxx = (kernel * (xx - mx) ** 2).sum()
    cyy = (kernel * (yy - my) ** 2).sum()
    cxy = (kernel * (xx - mx) * (yy - my)).sum()
    return mx, my, float(np.degrees(.5 * np.arctan2(2 * cxy, cxx - cyy)))


@pytest.mark.parametrize('roworder', [None, 'TOP-DOWN'])
def test_empirical_psf_keeps_star_shape_and_orientation(tmp_path: Path, roworder) -> None:
    """La PSF garde l'ellipticité et l'orientation des étoiles, centrée et de somme 1.

    « makepsf stars » rendait une PSF ronde pour des étoiles
    allongées, et la déconvolution les allongeait encore.
    """
    from lib.deconvolution import empirical_psf

    # Fond des vignettes à 6–8 FWHM : 28 px de marge et d'écart pour 3,5 px.
    positions = [(40.3 + 70 * i, 40.7 + 70 * j) for i in range(3) for j in range(3)]
    image = tmp_path / 'stars.fits'
    elliptical_stars(image, positions, sx=2.0, sy=1.4, angle_deg=30, roworder=roworder,
                     size=220)
    stars = [dict(id=i, layer=1, x=x, y=y, fwhm_x=4., fwhm_y=3., fwhm=3.5, amplitude=.3, beta=2.5)
             for i, (x, y) in enumerate(positions)]
    kernel, audit = empirical_psf(image, stars, 1, 15)
    assert kernel.shape == (15, 15) and kernel.sum() == pytest.approx(1, rel=1e-5)
    assert (kernel >= 0).all() and audit['star_count'] == 9
    mx, my, angle = kernel_shape(kernel)
    assert abs(mx) < .05 and abs(my) < .05
    assert angle == pytest.approx(30, abs=2)
    assert audit['moment_roundness'] == pytest.approx(1.4 / 2.0, abs=.03)


def test_siril_step_is_normalized_by_image_maximum(tmp_path: Path, simulated_siril, monkeypatch) -> None:
    """Siril reçoit le pas normalisé divisé par le maximum de l'image traitée.

    Zone de maximum 0,082, image entière 0,965 : un même pas Siril aurait un
    effet 12 fois plus fort sur l'image entière.
    """
    image, runner, _ = simulated_siril
    data = fits.getdata(image)
    data[1, 50, 50] = 4.
    fits.writeto(image, data, overwrite=True)
    judge(monkeypatch, lambda label, step, alpha: WEAK)
    with pytest.raises(RuntimeError):
        SirilDeconvolutionProcessor().post_process(
            image, tmp_path / 'report.json', arguments('--no-deconvolution-adaptive'))
    audit = json.loads((tmp_path / 'report.json').read_text())
    trial = audit['attempts'][0]
    assert trial['image_maximum'] == 4. and trial['step'] == .0003
    assert trial['siril_gdstep'] == pytest.approx(.0003 / 4)
    scripts = '\n'.join(_format_commands(call.args[0]) for call in runner.run_commands.call_args_list)
    assert '-gdstep=0.0000750000 ' in scripts


def test_empirical_psf_needs_three_usable_stamps(tmp_path: Path) -> None:
    """Les étoiles trop près du bord sont ignorées ; moins de 3 vignettes est refusé."""
    from lib.deconvolution import empirical_psf

    image = tmp_path / 'stars.fits'
    elliptical_stars(image, [(60.5, 60.5), (140.5, 140.5)], sx=1.5, sy=1.5, angle_deg=0,
                     size=200)
    stars = [dict(id=i, layer=1, x=x, y=y, fwhm_x=3.5, fwhm_y=3.5, fwhm=3.5, amplitude=.3, beta=2.5)
             for i, (x, y) in enumerate([(60.5, 60.5), (140.5, 140.5), (20., 20.)])]
    with pytest.raises(InsufficientPSFStars, match='seulement 2 vignettes'):
        empirical_psf(image, stars, 1, 15)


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


@pytest.mark.parametrize('fwhm,half,size', [(3.7, 5, 39), (3.5, 5, 37), (1.0, 5, 11), (.5, 5, 7),
                                            (3.7, 2, 17), (200., 5, 255)])
def test_psf_size_follows_measured_fwhm(fwhm, half, size):
    """Demi-côté en FWHM, impair, borné : la taille suit l'échantillonnage de l'instrument."""
    from lib.deconvolution import psf_kernel_size
    assert psf_kernel_size(fwhm, half) == size


def test_psf_padded_to_siril_minimum_without_changing_content():
    """PSF < 15 px complétée de zéros, centrée et de somme inchangée ; ≥ 15 px intacte."""
    from lib.deconvolution import SIRIL_RL_MIN_PSF_SIZE, pad_psf
    kernel = np.random.default_rng(1).random((13, 13))
    padded = pad_psf(kernel)
    assert padded.shape == (SIRIL_RL_MIN_PSF_SIZE,) * 2 == (15, 15)
    assert np.array_equal(padded[1:-1, 1:-1], kernel)
    assert padded.sum() == pytest.approx(kernel.sum())
    large = np.ones((17, 17))
    assert pad_psf(large) is large
    for bad in (np.ones((13, 11)), np.ones((12, 12))):
        with pytest.raises(ValueError, match='PSF non carrée'):
            pad_psf(bad)


@pytest.mark.parametrize('fwhm', [0, -1, float('nan'), float('inf')])
def test_psf_size_rejects_invalid_fwhm(fwhm):
    from lib.deconvolution import psf_kernel_size
    with pytest.raises(ValueError, match='FWHM invalide'):
        psf_kernel_size(fwhm)


def test_psf_size_option_accepts_auto_or_fixed_odd_size():
    """auto par défaut ; une taille fixe impaire reste possible, le reste est refusé."""
    parser = argparse.ArgumentParser()
    SirilDeconvolutionProcessor.add_arguments(parser)
    assert parser.parse_args([]).deconvolution_psf_size == 'auto'
    assert parser.parse_args(['--deconvolution-psf-size', '21']).deconvolution_psf_size == 21
    assert parser.parse_args([]).deconvolution_dering is True
    assert parser.parse_args(['--no-deconvolution-dering']).deconvolution_dering is False


def test_empirical_psf_models_extended_wings(tmp_path):
    """Ailes de Moffat retrouvées au-delà du cœur ; bord nul ; somme 1."""
    from lib.deconvolution import empirical_psf, moffat_profile
    size, alpha, beta = 260, 2.5, 2.5
    fwhm = 2 * alpha * np.sqrt(2 ** (1 / beta) - 1)
    yy, xx = np.indices((size, size))
    data = np.full((size, size), .01)
    stars = []
    for i, (x, y) in enumerate([(60, 60), (200, 60), (60, 200), (200, 200), (130, 130)]):
        data += moffat_profile(np.hypot(xx - x, yy - y), .3, alpha, beta)
        stars.append(dict(id=i, layer=0, x=x + .5, y=y + .5, fwhm=fwhm, fwhm_x=fwhm, fwhm_y=fwhm))
    path = tmp_path / 'image.fit'
    fits.writeto(path, data.astype('float32'))
    kernel, audit = empirical_psf(path, stars, 0, 41)
    edge = np.concatenate((kernel[0], kernel[-1], kernel[1:-1, 0], kernel[1:-1, -1]))
    assert np.all(edge == 0) and kernel.sum() == pytest.approx(1, rel=1e-5)
    assert audit['method'] == 'empirical_core_moffat_wings' and audit['star_count'] == 5
    assert audit['moffat_beta'] == pytest.approx(beta, rel=.15)
    assert audit['moffat_alpha_px'] == pytest.approx(alpha, rel=.15)
    # Aile à 3 FWHM : rapport au pic conforme à la Moffat (à 15 % près).
    r = int(round(3 * fwhm))
    expected = moffat_profile(r, 1, alpha, beta)
    assert kernel[20, 20 + r] / kernel[20, 20] == pytest.approx(expected, rel=.15)


def dering_case(tmp_path, dtype='float32', roworder=None, plateau=False):
    """Étoile, fond .01 et halo creusé sous le fond à 2 FWHM dans le candidat.

    Sans ``plateau``, un pixel du coin porte le maximum de l'image : l'étoile
    n'est pas reconnue saturée.
    """
    yy, xx = np.indices((120, 120))
    rr = np.hypot(xx - 60, yy - 60)
    before = .01 + .3 * np.exp(-rr ** 2 / (2 * 1.7 ** 2))
    if not plateau:
        before[0, 0] = 1.
    after = .01 + .4 * np.exp(-rr ** 2 / (2 * 1.3 ** 2)) - .004 * np.exp(-(rr - 8) ** 2 / 4)
    header = fits.Header()
    if roworder:
        header['ROWORDER'] = roworder
    scale = 65535 if dtype == 'uint16' else 1
    source, candidate = tmp_path / 'before.fit', tmp_path / 'after.fit'
    fits.writeto(source, (before * scale).astype(dtype), header)
    fits.writeto(candidate, (after * scale).astype(dtype), header)
    y = 60.5 if roworder != 'TOP-DOWN' else 120 - 60.5
    stars = [dict(id=1, layer=0, x=60.5, y=y, fwhm=4.0, fwhm_x=4., fwhm_y=4.)]
    return source, candidate, stars, before, after, rr


@pytest.mark.parametrize('dtype,roworder', [('float32', None), ('float32', 'TOP-DOWN'),
                                            ('uint16', None)])
def test_dering_lifts_dark_halo_without_exceeding_original(tmp_path, dtype, roworder):
    """Halo relevé au fond, coeur resserré conservé, rien au-dessus de l'original."""
    from lib.deconvolution import dering_dark_halos
    source, candidate, stars, before, after, rr = dering_case(tmp_path, dtype, roworder)
    header = fits.getheader(candidate)
    report = dering_dark_halos(source, candidate, stars)
    scale = 65535 if dtype == 'uint16' else 1
    result = fits.getdata(candidate).astype(float) / scale
    tolerance = 1 / 65535 if dtype == 'uint16' else 1e-7
    assert report['star_count'] == 1 and report['lifted_pixels'] > 0
    written = fits.getdata(candidate).dtype
    assert (written.kind, written.itemsize) == (np.dtype(dtype).kind, np.dtype(dtype).itemsize)
    assert fits.getheader(candidate) == header
    ring = (rr > 6) & (rr < 10)
    # Plus de creux sous le fond : sans bruit, la texture se réduit à la
    # courbure du profil entre deux anneaux, < 3 % du creux d'origine (.004).
    assert result[ring].min() >= .01 - 1e-4 - tolerance
    assert result[rr < 1].min() == pytest.approx(after[rr < 1].min(), abs=tolerance)
    changed = np.abs(result - after) > tolerance
    assert np.all(result[changed] <= np.maximum(before, after)[changed] + tolerance)
    assert not changed[rr > 16].any()                      # hors du disque de 4 FWHM


def test_dering_keeps_noise_texture_in_lifted_ring(tmp_path):
    """L'anneau relevé garde le bruit de la sortie au niveau du ciel, au lieu
    d'une valeur constante (anneau plat, sans bruit, visible)."""
    from lib.deconvolution import dering_dark_halos
    rng = np.random.default_rng(5)
    yy, xx = np.indices((120, 120))
    rr = np.hypot(xx - 60, yy - 60)
    noise = 2e-4
    before = .01 + .3 * np.exp(-rr ** 2 / (2 * 1.7 ** 2)) + rng.normal(0, noise, rr.shape)
    after = (.01 + .4 * np.exp(-rr ** 2 / (2 * 1.3 ** 2)) - .004 * np.exp(-(rr - 8) ** 2 / 4)
             + rng.normal(0, noise, rr.shape))
    before[0, 0] = 1.
    source, candidate = tmp_path / 'before.fit', tmp_path / 'after.fit'
    fits.writeto(source, before.astype('float32'))
    fits.writeto(candidate, after.astype('float32'))
    stars = [dict(id=1, layer=0, x=60.5, y=60.5, fwhm=4.0, fwhm_x=4., fwhm_y=4.)]
    dering_dark_halos(source, candidate, stars)
    result = fits.getdata(candidate).astype(float)
    ring = (rr > 6) & (rr < 10)
    assert np.median(result[ring]) == pytest.approx(.01, abs=noise)   # creux relevé
    _, counts = np.unique(result[ring], return_counts=True)
    assert counts.max() <= .02 * ring.sum()                           # pas d'aplat
    assert np.std(result[ring]) == pytest.approx(noise, rel=.35)      # bruit conservé
    assert np.all(result <= np.maximum(before, after) + 1e-7)


def test_dering_rejects_shape_mismatch(tmp_path):
    from lib.deconvolution import dering_dark_halos
    fits.writeto(tmp_path / 'a.fit', np.zeros((10, 10), 'float32'))
    fits.writeto(tmp_path / 'b.fit', np.zeros((12, 10), 'float32'))
    with pytest.raises(ValueError, match='forme'):
        dering_dark_halos(tmp_path / 'a.fit', tmp_path / 'b.fit', [])


def test_dering_restores_original_around_saturated_stars(tmp_path):
    """Étoile saturée : original rétabli dans 3 FWHM, raccord jusqu'à 4, inchangé au-delà."""
    from lib.deconvolution import dering_dark_halos
    source, candidate, stars, before, after, rr = dering_case(tmp_path)
    stars[0]['saturated'] = True
    report = dering_dark_halos(source, candidate, stars)
    result = fits.getdata(candidate).astype(float)
    assert report['saturated_count'] == 1
    assert np.allclose(result[rr <= 12], before[rr <= 12], atol=1e-7)
    assert np.allclose(result[rr > 16.5], after[rr > 16.5], atol=1e-7)


def test_dering_detects_plateau_saturation_from_image(tmp_path):
    """Pic au maximum de l'image sans drapeau findstar : étoile protégée quand même."""
    from lib.deconvolution import dering_dark_halos
    source, candidate, stars, before, after, rr = dering_case(tmp_path, plateau=True)
    report = dering_dark_halos(source, candidate, stars)   # seule étoile = maximum
    assert report['saturated_count'] == 1
    assert np.allclose(fits.getdata(candidate)[rr <= 12], before[rr <= 12], atol=1e-7)


@pytest.mark.parametrize('roworder', [None, 'TOP-DOWN'])
def test_dering_plan_reused_matches_direct_dering(tmp_path, roworder):
    """Un plan calculé une fois sur la source, appliqué à deux candidats,
    donne les mêmes pixels et le même rapport que dering_dark_halos sur
    chacun ; étoile saturée et orientation comprises. Un plan d'une autre
    orientation que le candidat est refusé."""
    import shutil
    from lib.deconvolution import apply_dering, dering_dark_halos, dering_plan
    source, candidate, stars, before, after, rr = dering_case(tmp_path, roworder=roworder)
    stars.append(dict(id=2, layer=0, x=30.5, y=40.5, fwhm=3.0, fwhm_x=3., fwhm_y=3.,
                      saturated=True))
    plan = dering_plan(source, stars, roworder == 'TOP-DOWN')
    for index, factor in enumerate((1., .9)):
        direct, planned = tmp_path / f'direct{index}.fit', tmp_path / f'plan{index}.fit'
        data = (fits.getdata(candidate) * factor).astype('float32')
        for path in (direct, planned):
            fits.writeto(path, data, fits.getheader(candidate))
        expected = dering_dark_halos(source, direct, stars)
        assert apply_dering(plan, planned) == expected
        np.testing.assert_array_equal(fits.getdata(planned), fits.getdata(direct))
    assert expected['saturated_count'] == 1 and expected['star_count'] == 2
    other = tmp_path / 'other.fit'
    shutil.copyfile(candidate, other)
    with pytest.raises(ValueError, match='orientation'):
        apply_dering(dering_plan(source, stars, roworder != 'TOP-DOWN'), other)


def test_execution_builds_one_dering_plan_per_source(
    tmp_path: Path, simulated_siril: tuple[Path, Mock, Mock], monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Les essais d'une même source partagent un plan de relèvement ; une
    autre source, ou la même réécrite, en recalcule un."""
    import os
    import lib.deconvolution as module

    image, _, _ = simulated_siril
    source, candidate, stars, *_ = dering_case(tmp_path)
    catalog = tmp_path / 'stars.tsv'
    catalog.write_text('x')
    monkeypatch.setattr(module, 'read_star_catalog', lambda *a, **k: (stars, []))
    built = []
    plan = module.dering_plan

    def counted(*args, **kwargs):
        built.append(args[0])
        return plan(*args, **kwargs)

    monkeypatch.setattr(module, 'dering_plan', counted)
    execution = module._DeconvolutionExecution(image, tmp_path / 'r.json', arguments())
    for _ in range(3):
        execution._dering(source, catalog, candidate)
    assert built == [source]
    fits.writeto(source, fits.getdata(source), fits.getheader(source), overwrite=True)
    os.utime(source, ns=(1, 1))
    execution._dering(source, catalog, candidate)
    assert built == [source, source]


def test_deconvolution_report_is_written_only_at_the_end(
    tmp_path: Path, simulated_siril: tuple[Path, Mock, Mock],
) -> None:
    """Les sauvegardes intermédiaires de l'audit n'écrivent rien ; la
    sauvegarde finale écrit l'état complet."""
    import lib.deconvolution as module

    image, _, _ = simulated_siril
    report = tmp_path / 'r.json'
    execution = module._DeconvolutionExecution(image, report, arguments())
    report.unlink(missing_ok=True)
    execution._save_report()
    assert not report.exists()
    execution.result['marker'] = 1
    execution._save_report(final=True)
    assert json.loads(report.read_text())['marker'] == 1


NO_STARS = 'findstar vide'


@pytest.mark.parametrize('full_verdicts,selected', [((OK,), 10), ((RINGS, OK), 5),
                                                   ((NO_STARS, OK), 5), ((WEAK,), None)])
def test_richardson_lucy_searches_iterations_then_checks_full_image(
    tmp_path: Path, simulated_siril: tuple[Path, Mock, Mock], monkeypatch: pytest.MonkeyPatch,
    full_verdicts, selected,
) -> None:
    """Itérations croissantes sur la zone, arrêt au premier artefact ; sur l'image
    entière, le plus grand nombre accepté, puis le suivant s'il est refusé pour
    artefact, y compris quand findstar ne retrouve aucune étoile."""
    import lib.deconvolution as module
    from lib.richardson_lucy import _RichardsonLucyExecution

    image, _, _ = simulated_siril
    no_bright_crop(monkeypatch)
    rng = np.random.default_rng(2)
    fits.writeto(image, (.1 + rng.normal(0, .01, (3, 100, 100))).astype('float32'), overwrite=True)
    zone = {'central_w2_rl_it005': OK, 'central_w2_rl_it010': OK, 'central_w2_rl_it015': RINGS}
    full = iter(full_verdicts)
    seen: list[str] = []
    assess = module._DeconvolutionExecution._assess_candidate

    def tracked(self, source, before, candidate, label, setting, fields):
        seen.append(label)
        if label.startswith('full') and full_verdicts[len(seen) - 4] == NO_STARS:
            next(full)
            # Comme _detect sur un candidat dont findstar n'écrit aucun catalogue.
            raise InsufficientPSFStars("findstar n'a retenu aucune étoile")
        return assess(self, source, before, candidate, label, setting, fields)

    monkeypatch.setattr(module._DeconvolutionExecution, '_assess_candidate', tracked)
    monkeypatch.setattr(module, 'assess_quality',
                        lambda *a, **k: dict(zone.get(seen[-1]) or next(full)))
    args = arguments('--deconvolution-rl-backend', 'cpu', '--deconvolution-rl-psf-widths', '2',
                     '--deconvolution-rl-iterations', '15', '5', '10', '20')
    execution = _RichardsonLucyExecution(image, tmp_path / 'rl.json', args)
    if selected is None:
        # Refus sans artefact sur l'image entière : pas de repli vers 5 itérations.
        with pytest.raises(RuntimeError, match='Aucune déconvolution efficace'):
            execution.execute()
        assert seen[3:] == ['full_trial_w2']
        return
    result = execution.execute()
    assert seen[:3] == ['central_w2_rl_it005', 'central_w2_rl_it010', 'central_w2_rl_it015']
    assert seen[3:] == ['full_trial_w2', 'full_trial_w2_2'][:len(full_verdicts)]
    # Instantanés calculés à la demande : rien au-delà de l'arrêt de la recherche.
    assert list(execution.work.glob('*central_w2_rl_it015.fits'))
    assert not list(execution.work.glob('*central_w2_rl_it020.fits'))
    search = result['adaptive_searches'][0]
    assert search['accepted_iterations'] == [5, 10] and search['stopped_at_iterations'] == 15
    assert result['status'] == 'accepted' and result['selected_iterations'] == selected
    assert result['compute_backend']['name'] == 'cpu'
    assert result['selected_step'] is None
    output = fits.getdata(result['output_image'])
    assert output.shape == (3, 100, 100) and output.dtype.kind == 'f'
    assert fits.getdata(image).shape == (3, 100, 100)   # source intacte


def test_richardson_lucy_default_doses_follow_exponent(
    tmp_path: Path, simulated_siril: tuple[Path, Mock, Mock],
) -> None:
    """Exposant seul : instantanés par défaut arrondis à ses multiples (γ = 1 : RL classique)."""
    from lib.richardson_lucy import RL_CHECKPOINTS, _RichardsonLucyExecution

    image, _, _ = simulated_siril
    classic = _RichardsonLucyExecution(image, tmp_path / 'rl.json', arguments(
        '--deconvolution-rl-backend', 'cpu', '--deconvolution-rl-exponent', '1'))
    assert classic.checkpoints == [n for n in RL_CHECKPOINTS if float(n).is_integer()]
    half = _RichardsonLucyExecution(image, tmp_path / 'rl.json', arguments(
        '--deconvolution-rl-backend', 'cpu', '--deconvolution-rl-exponent', '0.5'))
    assert half.checkpoints == [.5, 1, 1.5, 2, 3, 5, 10, 20, 40]
    odd = _RichardsonLucyExecution(image, tmp_path / 'rl.json', arguments(
        '--deconvolution-rl-backend', 'cpu', '--deconvolution-rl-exponent', '0.7'))
    assert odd.checkpoints[:4] == [.7, 1.4, 2.1, 2.8] and odd._steps(odd.checkpoints[-1]) == 57
    for gamma in ('0.0333333', '0.1234567'):
        assert _RichardsonLucyExecution(image, tmp_path / 'rl.json', arguments(
            '--deconvolution-rl-backend', 'cpu', '--deconvolution-rl-exponent', gamma)).checkpoints
    fine = _RichardsonLucyExecution(image, tmp_path / 'rl.json', arguments(
        '--deconvolution-rl-backend', 'cpu', '--deconvolution-rl-exponent', '0.02'))
    assert max(fine.checkpoints) == 20 and fine._steps(20) == 1000


def test_richardson_lucy_options_are_validated(
    tmp_path: Path, simulated_siril: tuple[Path, Mock, Mock],
) -> None:
    """Itérations hors bornes ou amortissement négatif : refus avant tout calcul."""
    from lib.richardson_lucy import _RichardsonLucyExecution

    image, _, _ = simulated_siril
    for options in (('--deconvolution-rl-iterations', '0'),
                    ('--deconvolution-rl-iterations', '0.3'),
                    ('--deconvolution-rl-exponent', '0'),
                    ('--deconvolution-rl-exponent', '1.5'),
                    ('--deconvolution-rl-damping', '-1')):
        with pytest.raises(ValueError, match='deconvolution-rl'):
            _RichardsonLucyExecution(image, tmp_path / 'rl.json',
                                     arguments('--deconvolution-rl-backend', 'cpu', *options))
    for options in (('--deconvolution-max-stellar-ghost', '0'),
                    ('--deconvolution-min-stellar-peak-ratio', '3')):
        with pytest.raises(ValueError, match='Paramètres'):
            _RichardsonLucyExecution(image, tmp_path / 'rl.json',
                                     arguments('--deconvolution-rl-backend', 'cpu', *options))


class _FakeReference:
    """Référence de qualité simulée : compte les préparations, par chemin."""

    built: list[Path] = []

    def __init__(self, path: Path | str, args: object = None) -> None:
        self.path = Path(path).resolve()
        type(self).built.append(self.path)

    def aliased(self, path: Path | str) -> '_FakeReference':
        from lib.restoration_quality import QualityReference
        return QualityReference.aliased(self, path)  # type: ignore[arg-type]


def test_quality_reference_is_prepared_once_per_source(
    tmp_path: Path, simulated_siril: tuple[Path, Mock, Mock], monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Tous les essais d'une même source partagent une préparation ; une autre
    source, ou la même réécrite, est préparée de nouveau ; legacy et référence
    d'étape de même chemin sont laissés tels quels."""
    import os
    import lib.deconvolution as module

    image, _, _ = simulated_siril
    monkeypatch.setattr(module, 'QualityReference', _FakeReference)
    _FakeReference.built = []
    first, second = tmp_path / 'zone.fits', tmp_path / 'full.fits'
    for path in (first, second):
        fits.writeto(path, np.ones((8, 8), dtype='float32'))
    execution = module._DeconvolutionExecution(image, tmp_path / 'r.json', arguments())
    a1, a2 = execution._quality_args(first), execution._quality_args(first)
    assert a1._quality_reference is a2._quality_reference
    assert a1 is not execution.args and not hasattr(execution.args, '_quality_reference')
    assert execution._quality_args(second)._quality_reference.path == second.resolve()
    assert _FakeReference.built == [first.resolve(), second.resolve()]
    fits.writeto(second, np.zeros((8, 9), dtype='float32'), overwrite=True)
    os.utime(second, ns=(1, 1))
    execution._quality_args(second)
    assert len(_FakeReference.built) == 3
    staged = _FakeReference(second)
    execution.args._quality_reference = staged
    assert execution._quality_args(second) is execution.args
    legacy = module._DeconvolutionExecution(image, tmp_path / 'l.json',
                                            arguments('--quality-mode', 'legacy'))
    assert legacy._quality_args(first) is legacy.args
    assert len(_FakeReference.built) == 4   # seule la référence d'étape simulée


def test_snapshot_reuses_staged_reference(
    tmp_path: Path, simulated_siril: tuple[Path, Mock, Mock], monkeypatch: pytest.MonkeyPatch,
) -> None:
    """La copie de travail de l'entrée reprend la référence d'étape, sous son
    propre chemin, sans nouvelle préparation ni modification de l'originale."""
    import lib.deconvolution as module

    image, _, _ = simulated_siril
    monkeypatch.setattr(module, 'QualityReference', _FakeReference)
    _FakeReference.built = []
    staged = _FakeReference(image)
    args = arguments()
    args._quality_reference = staged
    execution = module._DeconvolutionExecution(image, tmp_path / 'r.json', args)
    snapshot = execution.snapshot.resolve()
    first, second = execution._quality_args(snapshot), execution._quality_args(snapshot)
    reference = first._quality_reference
    assert reference is second._quality_reference and reference is not staged
    assert reference.path == snapshot and staged.path == Path(image).resolve()
    assert _FakeReference.built == [Path(image).resolve()]
    from lib.restoration_quality import reference_for
    assert reference_for(snapshot, first) is reference


def test_richardson_lucy_doses_fractional_iterations(
    tmp_path: Path, simulated_siril: tuple[Path, Mock, Mock], monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Instantanés en itérations équivalentes : 0,5 et 1 acceptés, 1,5 refusé
    (artefact) ; 1 retenu, en 4 sous-itérations à γ = 0,25 ; PSF de 2 FWHM."""
    import lib.deconvolution as module
    from lib.richardson_lucy import _RichardsonLucyExecution

    image, _, _ = simulated_siril
    no_bright_crop(monkeypatch)
    rng = np.random.default_rng(2)
    fits.writeto(image, (.1 + rng.normal(0, .01, (3, 100, 100))).astype('float32'), overwrite=True)
    seen: list[str] = []
    assess = module._DeconvolutionExecution._assess_candidate

    def tracked(self, source, before, candidate, label, setting, fields):
        seen.append(label)
        return assess(self, source, before, candidate, label, setting, fields)

    monkeypatch.setattr(module._DeconvolutionExecution, '_assess_candidate', tracked)
    monkeypatch.setattr(module, 'assess_quality', lambda *a, **k: dict(
        RINGS if seen[-1] == 'central_w2_rl_it001p50' else OK))
    args = arguments('--deconvolution-rl-backend', 'cpu', '--deconvolution-rl-psf-widths', '2',
                     '--deconvolution-rl-iterations', '1', '0.5', '1.5')
    execution = _RichardsonLucyExecution(image, tmp_path / 'rl.json', args)
    assert execution.psf_half_width_fwhm == 2.0
    result = execution.execute()
    assert seen == ['central_w2_rl_it000p50', 'central_w2_rl_it001', 'central_w2_rl_it001p50',
                    'full_trial_w2', 'full_trial_w2_2'][:len(seen)]
    assert seen[3] == 'full_trial_w2'
    search = result['adaptive_searches'][0]
    assert search['accepted_iterations'] == [.5, 1] and search['stopped_at_iterations'] == 1.5
    assert result['selected_iterations'] == 1 and result['exponent'] == .25
    full = [a for a in result['attempts'] if a['label'] == 'full_trial_w2'][0]
    assert full['sub_iterations'] == 4


def test_richardson_lucy_keeps_best_score_among_psf_widths(
    tmp_path: Path, simulated_siril: tuple[Path, Mock, Mock], monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Deux largeurs de PSF (2 et 5 FWHM), mêmes étoiles : une recherche de zone
    chacune, puis l'image entière pour la seule largeur au meilleur score de zone."""
    import lib.deconvolution as module
    from lib.richardson_lucy import _RichardsonLucyExecution

    image, _, _ = simulated_siril
    no_bright_crop(monkeypatch)
    rng = np.random.default_rng(2)
    fits.writeto(image, (.1 + rng.normal(0, .01, (3, 100, 100))).astype('float32'), overwrite=True)
    seen: list[str] = []
    assess = module._DeconvolutionExecution._assess_candidate

    def tracked(self, source, before, candidate, label, setting, fields):
        seen.append(label)
        return assess(self, source, before, candidate, label, setting, fields)

    monkeypatch.setattr(module._DeconvolutionExecution, '_assess_candidate', tracked)
    monkeypatch.setattr(module, 'assess_quality', lambda *a, **k: dict(OK))
    monkeypatch.setattr(module._DeconvolutionExecution, '_score', staticmethod(
        lambda attempt: 1. if attempt['psf_half_width_fwhm'] == 5 else 0.))
    args = arguments('--deconvolution-rl-backend', 'cpu', '--deconvolution-rl-iterations', '1')
    result = _RichardsonLucyExecution(image, tmp_path / 'rl.json', args).execute()
    assert seen == ['central_w2_rl_it001', 'central_w5_rl_it001', 'full_trial_w5']
    searches = result['adaptive_searches']
    assert [s['psf_half_width_fwhm'] for s in searches] == [2, 5]
    assert [s['zone_score'] for s in searches] == [0., 1.]
    assert [s['full_trial'] for s in searches] == [False, True]
    assert result['selected_psf_half_width_fwhm'] == 5
    paths = [Path(s['psf_path']) for s in result['adaptive_searches']]
    assert paths[1].name.endswith('_w5_psf.fits') and paths[0] != paths[1]
    assert fits.getdata(paths[1]).shape[0] > fits.getdata(paths[0]).shape[0]


def test_richardson_lucy_relative_candidate_competes_by_score(
    tmp_path: Path, simulated_siril: tuple[Path, Mock, Mock], monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Avec --deconvolution-rl-relative-candidate, chaque largeur est aussi
    cherchée avec l'amortissement relatif ; le meilleur score de zone passe
    seul sur l'image entière et son réglage est consigné."""
    import lib.deconvolution as module
    from lib.richardson_lucy import RL_RELATIVE_CANDIDATE, _RichardsonLucyExecution

    image, _, _ = simulated_siril
    no_bright_crop(monkeypatch)
    rng = np.random.default_rng(2)
    fits.writeto(image, (.1 + rng.normal(0, .01, (3, 100, 100))).astype('float32'), overwrite=True)
    seen: list[str] = []
    assess = module._DeconvolutionExecution._assess_candidate

    def tracked(self, source, before, candidate, label, setting, fields):
        seen.append(label)
        return assess(self, source, before, candidate, label, setting, fields)

    monkeypatch.setattr(module._DeconvolutionExecution, '_assess_candidate', tracked)
    monkeypatch.setattr(module, 'assess_quality', lambda *a, **k: dict(OK))
    monkeypatch.setattr(module._DeconvolutionExecution, '_score', staticmethod(
        lambda attempt: (attempt['psf_half_width_fwhm'] == 2)
        + 2. * (attempt['damping_scale'] == 'relative')))
    args = arguments('--deconvolution-rl-backend', 'cpu', '--deconvolution-rl-iterations', '1',
                     '--deconvolution-rl-relative-candidate')
    result = _RichardsonLucyExecution(image, tmp_path / 'rl.json', args).execute()
    suffix = '_relative3k0.3'
    assert seen == ['central_w2_rl_it001', 'central_w5_rl_it001',
                    f'central_w2{suffix}_rl_it001', f'central_w5{suffix}_rl_it001',
                    f'full_trial_w2{suffix}']
    scale, threshold, relative = RL_RELATIVE_CANDIDATE
    assert result['selected_damping'] == dict(
        damping_scale=scale, damping_sigma=threshold, damping_relative=relative)
    assert result['selected_psf_half_width_fwhm'] == 2
    assert result['damping_scale'] == 'intensity' and result['damping_sigma'] == 1.
    assert [s['damping_scale'] for s in result['adaptive_searches']] == [
        'intensity', 'intensity', 'relative', 'relative']
    full = [a for a in result['attempts'] if a['label'] == f'full_trial_w2{suffix}'][0]
    assert full['damping_sigma'] == threshold and full['damping_relative'] == relative
    # Sans l'option : réglage demandé seul, étiquettes historiques.
    plain = _RichardsonLucyExecution(image, tmp_path / 'plain.json', arguments(
        '--deconvolution-rl-backend', 'cpu', '--deconvolution-rl-iterations', '1'))
    assert len(plain.damping_settings) == 1 and plain.result['damping_candidates'] == []


def test_richardson_lucy_falls_back_to_next_psf_width(
    tmp_path: Path, simulated_siril: tuple[Path, Mock, Mock], monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Largeur au meilleur score de zone refusée sur l'image entière : la suivante
    est essayée sur l'image entière et retenue."""
    import lib.deconvolution as module
    from lib.richardson_lucy import _RichardsonLucyExecution

    image, _, _ = simulated_siril
    no_bright_crop(monkeypatch)
    rng = np.random.default_rng(2)
    fits.writeto(image, (.1 + rng.normal(0, .01, (3, 100, 100))).astype('float32'), overwrite=True)
    seen: list[str] = []
    assess = module._DeconvolutionExecution._assess_candidate

    def tracked(self, source, before, candidate, label, setting, fields):
        seen.append(label)
        attempt = assess(self, source, before, candidate, label, setting, fields)
        if label == 'full_trial_w5':
            attempt['quality'] = dict(WEAK)
        return attempt

    monkeypatch.setattr(module._DeconvolutionExecution, '_assess_candidate', tracked)
    monkeypatch.setattr(module, 'assess_quality', lambda *a, **k: dict(OK))
    monkeypatch.setattr(module._DeconvolutionExecution, '_score', staticmethod(
        lambda attempt: 1. if attempt['psf_half_width_fwhm'] == 5 else 0.))
    args = arguments('--deconvolution-rl-backend', 'cpu', '--deconvolution-rl-iterations', '1')
    result = _RichardsonLucyExecution(image, tmp_path / 'rl.json', args).execute()
    assert seen == ['central_w2_rl_it001', 'central_w5_rl_it001', 'full_trial_w5', 'full_trial_w2']
    assert result['selected_psf_half_width_fwhm'] == 2
    searches = {s['psf_half_width_fwhm']: s for s in result['adaptive_searches']}
    assert searches[5]['full_trial'] and searches[5]['selected_iterations'] is None
    assert searches[2]['full_trial'] and searches[2]['selected_iterations'] == 1


@pytest.mark.parametrize('full_w2_score,selected', [(0., (5, 1)), (2., (2, 2))])
def test_richardson_lucy_dose_fallback_tries_next_psf_width(
    tmp_path: Path, simulated_siril: tuple[Path, Mock, Mock], monkeypatch: pytest.MonkeyPatch,
    full_w2_score: float, selected: tuple[float, float],
) -> None:
    """Meilleure largeur de zone acceptée sur l'image entière après un repli de
    dose : la largeur suivante est aussi essayée, le meilleur score l'emporte,
    qu'il soit celui de la première largeur ou de la suivante."""
    import lib.deconvolution as module
    from lib.richardson_lucy import _RichardsonLucyExecution

    image, _, _ = simulated_siril
    no_bright_crop(monkeypatch)
    rng = np.random.default_rng(2)
    fits.writeto(image, (.1 + rng.normal(0, .01, (3, 100, 100))).astype('float32'), overwrite=True)
    seen: list[str] = []
    assess = module._DeconvolutionExecution._assess_candidate

    def tracked(self, source, before, candidate, label, setting, fields):
        seen.append(label)
        attempt = assess(self, source, before, candidate, label, setting, fields)
        if label == 'full_trial_w5':
            attempt['quality'] = dict(RINGS)
        return attempt

    monkeypatch.setattr(module._DeconvolutionExecution, '_assess_candidate', tracked)
    monkeypatch.setattr(module, 'assess_quality', lambda *a, **k: dict(OK))
    monkeypatch.setattr(module._DeconvolutionExecution, '_score', staticmethod(
        lambda attempt: full_w2_score if attempt['label'] == 'full_trial_w2'
        else 1. if attempt['psf_half_width_fwhm'] == 5 else 0.))
    args = arguments('--deconvolution-rl-backend', 'cpu', '--deconvolution-rl-iterations', '1', '2')
    result = _RichardsonLucyExecution(image, tmp_path / 'rl.json', args).execute()
    assert seen[-3:] == ['full_trial_w5', 'full_trial_w5_2', 'full_trial_w2']
    assert (result['selected_psf_half_width_fwhm'], result['selected_iterations']) == selected
    searches = {s['psf_half_width_fwhm']: s for s in result['adaptive_searches']}
    assert searches[5]['selected_iterations'] == 1 and searches[2]['selected_iterations'] == 2


def test_richardson_lucy_full_image_error_falls_back(
    tmp_path: Path, simulated_siril: tuple[Path, Mock, Mock], monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Erreur du calcul sur l'image entière pour la meilleure largeur de zone :
    consignée, puis la largeur suivante est essayée et retenue."""
    import lib.deconvolution as module
    from lib.richardson_lucy import _RichardsonLucyExecution

    image, _, _ = simulated_siril
    no_bright_crop(monkeypatch)
    rng = np.random.default_rng(2)
    fits.writeto(image, (.1 + rng.normal(0, .01, (3, 100, 100))).astype('float32'), overwrite=True)
    run_rl = _RichardsonLucyExecution._run_rl

    def failing(self, source, psf, outputs, *rest, **kwargs):
        if any('full_w5' in Path(path).name for path in outputs.values()):
            raise RuntimeError('panne simulée')
        return run_rl(self, source, psf, outputs, *rest, **kwargs)

    monkeypatch.setattr(_RichardsonLucyExecution, '_run_rl', failing)
    monkeypatch.setattr(module, 'assess_quality', lambda *a, **k: dict(OK))
    monkeypatch.setattr(module._DeconvolutionExecution, '_score', staticmethod(
        lambda attempt: 1. if attempt['psf_half_width_fwhm'] == 5 else 0.))
    args = arguments('--deconvolution-rl-backend', 'cpu', '--deconvolution-rl-iterations', '1')
    result = _RichardsonLucyExecution(image, tmp_path / 'rl.json', args).execute()
    assert result['psf_search_errors'] == [dict(psf_half_width_fwhm=5, error='panne simulée')]
    assert result['selected_psf_half_width_fwhm'] == 2
    assert [a['label'] for a in result['attempts']][-1] == 'full_trial_w2'


def test_richardson_lucy_trials_share_quality_reference(
    tmp_path: Path, simulated_siril: tuple[Path, Mock, Mock], monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Recherche RL complète : une préparation par source évaluée, pas par essai."""
    import lib.deconvolution as module
    from lib.richardson_lucy import _RichardsonLucyExecution

    image, _, _ = simulated_siril
    rng = np.random.default_rng(2)
    fits.writeto(image, (.1 + rng.normal(0, .01, (3, 100, 100))).astype('float32'), overwrite=True)
    monkeypatch.setattr(module, 'QualityReference', _FakeReference)
    _FakeReference.built = []
    calls: list[tuple[Path, Path]] = []

    def metrics(source, candidate, pairs, *, args=None):
        calls.append((Path(source).resolve(), args._quality_reference.path))
        return dict(max_noise_ratio=1, max_ring_fraction=0)

    monkeypatch.setattr(module, 'artifact_metrics', metrics)
    monkeypatch.setattr(module, 'assess_quality', lambda *a, **k: dict(OK))
    args = arguments('--deconvolution-rl-backend', 'cpu', '--deconvolution-rl-psf-widths', '2',
                     '--deconvolution-rl-iterations', '5', '10', '15')
    _RichardsonLucyExecution(image, tmp_path / 'rl.json', args).execute()
    assert len(calls) >= 4 and all(source == used for source, used in calls)
    assert sorted(_FakeReference.built) == sorted({source for source, _ in calls})


def bright_catalog(path: Path, rows: list[tuple[int, float, float, float]]) -> Path:
    """Catalogue Siril (id, X, Y, amplitude) sur le canal 1, étoiles rondes de 4 px."""
    with path.open('w', newline='') as stream:
        stream.write('# exported by Siril\n')
        writer = csv.writer(stream, delimiter='\t')
        writer.writerow(['# star#', 'layer', 'X', 'Y', 'FWHMx [px]', 'FWHMy [px]', 'Sat',
                         'Profile', 'A', 'beta'])
        for identifier, x, y, amplitude in rows:
            writer.writerow([identifier, 1, x, y, 4, 4, 0, 'Gaussian', amplitude, 2.5])
    return path


@pytest.mark.parametrize('cluster,expected', [((10, 85), (0, 67)), ((50, 50), None)])
def test_bright_crop_covers_brightest_stars(
    tmp_path: Path, simulated_siril: tuple[Path, Mock, Mock], cluster, expected,
) -> None:
    """La zone brillante, de la taille de la zone centrale, couvre l'amas des
    étoiles les plus brillantes ; aucune zone si la zone centrale les contient."""
    import lib.deconvolution as module

    image, _, _ = simulated_siril
    execution = module._DeconvolutionExecution(image, tmp_path / 'r.json', arguments())
    execution.result['crop'] = dict(x=33, y=33, width=33, height=33, dimension_fraction=1 / 3)
    cx, cy = cluster
    rows = [(i, cx + 3 * (i % 3) + .5, cy + 3 * (i // 3) + .5, .5) for i in range(6)]
    rows += [(10 + i, 40 + 4 * i + .5, 45.5, .01) for i in range(6)]   # zone centrale, faibles
    before = bright_catalog(tmp_path / 'before.tsv', rows)
    detected = []
    execution._detect = lambda path, label: detected.append(label) or before
    bright = execution._bright_crop(before)
    if expected is None:
        assert bright is None and 'bright_crop' not in execution.result and not detected
        return
    path, catalog_path = bright
    info = execution.result['bright_crop']
    assert (info['x'], info['y']) == expected          # FITS BOTTOM-UP : ligne = Y − 0,5
    assert info['bright_stars'] == info['central_bright_stars'] == 6
    assert info['bright_amplitude'] == pytest.approx(3) and info['central_amplitude'] == pytest.approx(.06)
    assert fits.getdata(path).shape == (3, 33, 33) and catalog_path == before
    assert detected == ['bright_before']


def test_bright_crop_artifact_stops_siril_search(
    tmp_path: Path, simulated_siril: tuple[Path, Mock, Mock], monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Un artefact sur la zone brillante arrête la grille comme sur la zone
    centrale ; l'affinage part du dernier pas sans artefact, même trop faible."""
    import lib.deconvolution as module

    image, _, _ = simulated_siril
    monkeypatch.setattr(module._DeconvolutionExecution, '_bright_crop',
                        lambda self, before: (self.snapshot, before))
    seen = judge(monkeypatch, lambda label, step, alpha:
                 WEAK if label == 'simple_trial' or (label.startswith('central') and step < .00012)
                 else RINGS if label.startswith('bright') and step > .00015 else OK)
    result = SirilDeconvolutionProcessor().post_process(image, tmp_path / 'report.json', arguments(
        '--deconvolution-alpha', '3000', '--deconvolution-max-step', '.0008'))
    assert [label for label, *_ in seen] == [
        'simple_trial', 'central_a3000_step_1p00', 'bright_a3000_step_1p00',
        'central_a3000_step_2p00', 'bright_a3000_step_2p00',
        'central_a3000_step_1p41', 'bright_a3000_step_1p41', 'full_trial']
    assert result['status'] == 'accepted'
    assert result['selected_step'] == pytest.approx(np.sqrt(.0001 * .0002))
    assert result['search_stopped_at_step'] == .0002


def test_richardson_lucy_bright_crop_stops_search(
    tmp_path: Path, simulated_siril: tuple[Path, Mock, Mock], monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Richardson-Lucy : la zone brillante est contrôlée à chaque instantané
    sans artefact central, et son artefact arrête la recherche."""
    import lib.deconvolution as module
    from lib.richardson_lucy import _RichardsonLucyExecution

    image, _, _ = simulated_siril
    rng = np.random.default_rng(3)
    fits.writeto(image, (.1 + rng.normal(0, .01, (3, 100, 100))).astype('float32'), overwrite=True)
    monkeypatch.setattr(module._DeconvolutionExecution, '_bright_crop',
                        lambda self, before: (self.snapshot, before))
    seen: list[str] = []
    assess = module._DeconvolutionExecution._assess_candidate

    def tracked(self, source, before, candidate, label, setting, fields):
        seen.append(label)
        return assess(self, source, before, candidate, label, setting, fields)

    monkeypatch.setattr(module._DeconvolutionExecution, '_assess_candidate', tracked)
    monkeypatch.setattr(module, 'assess_quality', lambda *a, **k: dict(
        RINGS if seen[-1] == 'bright_w2_rl_it005' else OK))
    args = arguments('--deconvolution-rl-backend', 'cpu', '--deconvolution-rl-psf-widths', '2', '--deconvolution-rl-iterations', '3', '5', '10')
    result = _RichardsonLucyExecution(image, tmp_path / 'rl.json', args).execute()
    assert seen == ['central_w2_rl_it003', 'bright_w2_rl_it003', 'central_w2_rl_it005',
                    'bright_w2_rl_it005', 'full_trial_w2']
    search = result['adaptive_searches'][0]
    assert search['accepted_iterations'] == [3] and search['stopped_at_iterations'] == 5
    assert result['selected_iterations'] == 3


def test_quality_references_alternate_between_zones(
    tmp_path: Path, simulated_siril: tuple[Path, Mock, Mock], monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Zone centrale et zone brillante alternent sans nouvelle préparation ;
    au-delà de QUALITY_REFERENCE_CACHE_SIZE sources, la plus ancienne sort."""
    import lib.deconvolution as module

    image, _, _ = simulated_siril
    monkeypatch.setattr(module, 'QualityReference', _FakeReference)
    _FakeReference.built = []
    paths = [tmp_path / f'zone{i}.fits' for i in range(module.QUALITY_REFERENCE_CACHE_SIZE + 1)]
    for path in paths:
        fits.writeto(path, np.ones((8, 8), dtype='float32'))
    execution = module._DeconvolutionExecution(image, tmp_path / 'r.json', arguments())
    for _ in range(3):
        execution._quality_args(paths[0])
        execution._quality_args(paths[1])
    assert len(_FakeReference.built) == 2
    for path in paths[2:]:
        execution._quality_args(path)
    execution._quality_args(paths[1])           # gardée : utilisée plus récemment
    assert len(_FakeReference.built) == len(paths)
    execution._quality_args(paths[0])           # la plus ancienne est sortie
    assert len(_FakeReference.built) == len(paths) + 1
