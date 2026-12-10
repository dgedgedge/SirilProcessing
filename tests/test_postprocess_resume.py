"""Reprise de la même commande à partir de l'entrée réelle d'AutoGHS."""

import argparse
import json
import os
from pathlib import Path

from astropy.io import fits
import numpy as np
import pytest

from lib.final_render import AutoGHSFinalRenderer
from lib.postprocess import PostProcessingProcessor
from lib.postprocess_resume import PostProcessResume


def history(tmp_path: Path) -> tuple[Path, Path, Path, dict]:
    """Prépare un rapport complet où l'entrée initiale diffère du fond préparé."""
    source, prepared, report = (tmp_path / name for name in
                                ('source.fits', 'restored.fits', 'source_postprocess.json'))
    fits.writeto(source, np.full((3, 100, 120), .01, dtype='f4'))
    fits.writeto(prepared, np.full((3, 100, 120), .02, dtype='f4'))
    results = {'gradient': {'output_image': str(prepared)},
               'restoration': {'output_image': str(prepared), 'audit': 'preserved',
                               'status': 'accepted', 'selected_chain': ['denoise:graxpert']},
               'autoghs': {'image_path': str(prepared)}, 'annotation': {}}
    report.write_text(json.dumps(results))
    PostProcessResume.save(source, report, results)
    return source, prepared, report, results


def test_resume_same_input_and_arguments(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """L'entrée CLI reste la source et seul le dernier traitement reçoit le FITS préparé."""
    source, prepared, report, previous = history(tmp_path)
    rendered = tmp_path / 'render.fits'
    fits.writeto(rendered, np.full((3, 100, 120), .15, dtype='f4'), fits.Header({'SPNLIN': True}))
    calls = []

    def render(
        self: AutoGHSFinalRenderer, input_path: Path, output_path: Path,
        args: argparse.Namespace | None = None,
    ) -> dict:
        """Vérifie l'entrée reprise et les réglages inchangés de la commande."""
        assert input_path == prepared
        assert args.ghs_final_strength == .8
        assert args.gradient_smoothing == .75
        calls.append(input_path)
        return {'image_path': str(input_path), 'output_image': str(rendered)}

    monkeypatch.setattr(AutoGHSFinalRenderer, 'post_process', render)
    settings = argparse.Namespace(autoghs_only=True, ghs_final_strength=.8, gradient_smoothing=.75,
                                  enable_final_color=False, final_color_explicit=True)
    for _ in range(2):
        result = PostProcessingProcessor().post_process(source, report, settings)
        assert result['image_path'] == str(source)
        assert result['treatments']['restoration'] == previous['restoration']
        assert result['treatments']['autoghs']['image_path'] == str(prepared)
        assert ('Restauration : Débruitage (GraXpert)'
                in result['treatments']['annotation']['lines'])
    assert calls == [prepared, prepared]
    assert PostProcessResume.load(source, report)[0] == prepared


@pytest.mark.parametrize('changed', ['source', 'prepared', 'missing', 'nonlinear'])
def test_invalid_resume_fails_before_render(
    tmp_path: Path, changed: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Un historique absent ou périmé n'entraîne aucun nouveau calcul."""
    source, prepared, report, _ = history(tmp_path)
    original_report = report.read_bytes()
    if changed == 'missing':
        report.unlink()
    elif changed == 'nonlinear':
        with fits.open(prepared, mode='update') as hdul:
            hdul[0].header['SPNLIN'] = True
        PostProcessResume.save(source, report, json.loads(report.read_text()))
    else:
        target = source if changed == 'source' else prepared
        target.touch()
    with pytest.raises((ValueError, FileNotFoundError)):
        PostProcessResume.load(source, report)
    if report.exists():
        assert report.read_bytes() == original_report


def test_legacy_report_uses_explicit_autoghs_input(tmp_path: Path) -> None:
    """Les rapports antérieurs contenant image_path restent reprenables."""
    source, prepared, report, _ = history(tmp_path)
    PostProcessResume.manifest_path(report).unlink()
    assert PostProcessResume.load(source, report)[0] == prepared


def test_single_exposure_final_image_provenance(tmp_path: Path) -> None:
    """Un stack à une seule pose est retrouvé même sans nom *_combined.fits."""
    source, _, _, _ = history(tmp_path)
    roots = [tmp_path / 'session']
    PostProcessResume.save_final_images(tmp_path, roots, False, [source])
    assert PostProcessResume.final_images(tmp_path, tmp_path, roots, None) == [source]
    with pytest.raises(ValueError):
        PostProcessResume.final_images(tmp_path, tmp_path, [tmp_path / 'other'], None)


def interrupted_history(tmp_path: Path) -> tuple[Path, Path, Path]:
    """Simule un ancien échec AutoGHS avec étapes écrites mais sans rapport global."""
    source, prepared, report, _ = history(tmp_path)
    report.unlink()
    PostProcessResume.manifest_path(report).unlink()
    steps = report.parent / report.stem
    steps.mkdir()
    (steps / '03_restoration.json').write_text(json.dumps({
        'status': 'accepted', 'image_path': str(source), 'output_image': str(prepared),
    }))
    (steps / '05_autoghs.json').write_text(json.dumps({
        'status': 'ERROR', 'image_path': str(prepared), 'error': 'width limit',
    }))
    return source, prepared, report


def test_interrupted_history_without_global_report_is_resumable(tmp_path: Path) -> None:
    """Retrouver le linéaire par chaîne explicite sans exiger de rendu final."""
    source, prepared, report = interrupted_history(tmp_path)
    actual, previous = PostProcessResume.load(source, report)
    assert actual == prepared
    assert previous['restoration']['output_image'] == str(prepared)
    assert previous['autoghs']['status'] == 'ERROR'
    assert not report.exists()
    assert not PostProcessResume.manifest_path(report).exists()


@pytest.mark.parametrize('changed', ['source', 'prepared', 'chain', 'missing', 'nonlinear'])
def test_interrupted_history_rejects_inconsistent_inputs(tmp_path: Path, changed: str) -> None:
    """Ne pas reprendre des données modifiées ou une chaîne étrangère/incomplète."""
    source, prepared, report = interrupted_history(tmp_path)
    if changed in ('source', 'prepared'):
        (source if changed == 'source' else prepared).touch()
    elif changed == 'missing':
        prepared.unlink()
    elif changed == 'nonlinear':
        with fits.open(prepared, mode='update') as hdus:
            hdus[0].header['SPNLIN'] = True
    else:
        stage = report.parent / report.stem / '03_restoration.json'
        contents = json.loads(stage.read_text())
        contents['image_path'] = str(tmp_path / 'other.fits')
        stage.write_text(json.dumps(contents))
    with pytest.raises((ValueError, FileNotFoundError)):
        PostProcessResume.load(source, report)
    assert not report.exists()


def test_autoghs_failure_keeps_pre_render_checkpoint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Une erreur de rendu conserve source et linéaire pour une reprise vérifiée."""
    from lib.postprocess import _PostProcessorSequence

    source = tmp_path / 'source.fits'
    fits.writeto(source, np.full((3, 24, 24), .01, dtype='f4'))
    report = tmp_path / 'source_postprocess.json'

    def fail(*args: object, **kwargs: object) -> dict:
        """Provoque l'échec après l'écriture du point de reprise."""
        assert report.exists()
        assert PostProcessResume.manifest_path(report).exists()
        raise ValueError('width limit')

    monkeypatch.setattr(AutoGHSFinalRenderer, 'post_process', fail)
    with pytest.raises(RuntimeError, match='width limit'):
        _PostProcessorSequence([AutoGHSFinalRenderer()]).post_process(
            source, report, argparse.Namespace(),
        )
    prepared, previous = PostProcessResume.load(source, report)
    assert prepared == source
    assert previous['autoghs']['status'] == 'PENDING'


def restoration_history(tmp_path: Path) -> tuple[Path, Path, Path, dict]:
    """Rapport complet : gradient → aberration → restauration → AutoGHS."""
    source, upstream, restored, report = (tmp_path / name for name in (
        'source.fits', 'aberration.fits', 'restored.fits', 'source_postprocess.json'))
    for path, value in ((source, .01), (upstream, .02), (restored, .03)):
        fits.writeto(path, np.full((3, 100, 120), value, dtype='f4'))
    results = {'gradient': {'image_path': str(source), 'output_image': str(upstream)},
               'aberration': {'image_path': str(upstream), 'output_image': str(upstream),
                              'audit': 'kept'},
               'restoration': {'image_path': str(upstream), 'output_image': str(restored),
                               'status': 'accepted', 'selected_chain': ['denoise:graxpert']},
               'autoghs': {'image_path': str(restored)}, 'annotation': {}}
    report.write_text(json.dumps(results))
    PostProcessResume.save(source, report, results)
    return source, upstream, report, results


def test_restoration_resume_reuses_upstream_stages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """--restoration-only : gradient et aberration réutilisés, restauration puis
    AutoGHS relancés sur l'entrée enregistrée de la restauration."""
    from lib.restoration_chains import RestorationChainProcessor

    source, upstream, report, previous = restoration_history(tmp_path)
    restored = tmp_path / 'restored_again.fits'
    fits.writeto(restored, np.full((3, 100, 120), .04, dtype='f4'))
    rendered = tmp_path / 'render.fits'
    fits.writeto(rendered, np.full((3, 100, 120), .15, dtype='f4'), fits.Header({'SPNLIN': True}))
    calls = []

    def restore(self, input_path, output_path, args=None):
        calls.append(('restoration', Path(input_path)))
        return {'image_path': str(input_path), 'output_image': str(restored),
                'status': 'accepted', 'selected_chain': ['sharpen:richardson_lucy']}

    def render(self, input_path, output_path, args=None):
        calls.append(('autoghs', Path(input_path)))
        return {'image_path': str(input_path), 'output_image': str(rendered)}

    monkeypatch.setattr(RestorationChainProcessor, 'post_process', restore)
    monkeypatch.setattr(AutoGHSFinalRenderer, 'post_process', render)
    settings = argparse.Namespace(restoration_only=True, enable_final_color=False,
                                  final_color_explicit=True)
    result = PostProcessingProcessor().post_process(source, report, settings)
    assert calls == [('restoration', upstream), ('autoghs', restored)]
    treatments = result['treatments']
    assert treatments['gradient'] == previous['gradient']
    assert treatments['aberration'] == previous['aberration']
    assert treatments['restoration']['selected_chain'] == ['sharpen:richardson_lucy']
    assert PostProcessResume.load(source, report)[0] == restored


def test_interrupted_restoration_resume_can_resume_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AutoGHS interrompu après --restoration-only : le point de reprise garde la
    source initiale et les étapes amont, une nouvelle reprise reste possible."""
    from lib.restoration_chains import RestorationChainProcessor

    source, upstream, report, previous = restoration_history(tmp_path)
    restored = tmp_path / 'restored_again.fits'
    fits.writeto(restored, np.full((3, 100, 120), .04, dtype='f4'))

    def restore(self, input_path, output_path, args=None):
        return {'image_path': str(input_path), 'output_image': str(restored),
                'status': 'accepted', 'selected_chain': ['sharpen:richardson_lucy']}

    def render(self, input_path, output_path, args=None):
        raise KeyboardInterrupt

    monkeypatch.setattr(RestorationChainProcessor, 'post_process', restore)
    monkeypatch.setattr(AutoGHSFinalRenderer, 'post_process', render)
    settings = argparse.Namespace(restoration_only=True, enable_final_color=False,
                                  final_color_explicit=True)
    with pytest.raises(KeyboardInterrupt):
        PostProcessingProcessor().post_process(source, report, settings)
    prepared, kept = PostProcessResume.load_restoration(source, report)
    assert prepared == upstream
    assert kept == {'gradient': previous['gradient'], 'aberration': previous['aberration']}
    assert PostProcessResume.load(source, report)[0] == restored


@pytest.mark.parametrize('changed', ['missing_report', 'source', 'missing_input', 'no_stage',
                                     'rewritten_input'])
def test_invalid_restoration_resume_fails_before_processing(tmp_path: Path, changed: str) -> None:
    """Historique absent, entrée initiale modifiée, entrée de restauration absente
    ou réécrite après le rapport global (relance interrompue) : refus."""
    source, upstream, report, results = restoration_history(tmp_path)
    if changed == 'missing_report':
        report.unlink()
    elif changed == 'source':
        source.touch()
    elif changed == 'missing_input':
        upstream.unlink()
    elif changed == 'rewritten_input':
        later = report.stat().st_mtime_ns + 10**9
        os.utime(upstream, ns=(later, later))
    else:
        report.write_text(json.dumps({k: v for k, v in results.items() if k != 'restoration'}))
    with pytest.raises((ValueError, FileNotFoundError)):
        PostProcessResume.load_restoration(source, report)


def test_restoration_only_selects_restoration_and_rendering():
    """La séquence standard saute gradient, photométrie et aberration."""
    from lib.postprocess import _PostProcessorSequence

    sequence = _PostProcessorSequence()
    prefixes = [p.get_prefix() for p in sequence._selected_processors(
        argparse.Namespace(restoration_only=True))]
    assert prefixes == ['restoration', 'autoghs']
