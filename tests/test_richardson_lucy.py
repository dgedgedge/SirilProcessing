"""Richardson-Lucy amorti : calcul, orientation FITS, moteur de calcul et recherche des itérations."""
from __future__ import annotations

import argparse
from pathlib import Path

import numpy as np
import pytest
from astropy.io import fits

from lib.richardson_lucy import (
    RL_FLOOR, RichardsonLucyBackend, channel_sigma, deconvolve_fits, fft_shape,
)


def gaussian_psf(size: int = 15, sigma: float = 1.6, elongation: float = 1.) -> np.ndarray:
    """PSF normalisée, éventuellement allongée verticalement (asymétrie haut/bas)."""
    yy, xx = np.indices((size, size)) - size // 2
    psf = np.exp(-(xx**2 + (yy / elongation)**2) / (2 * sigma**2))
    return (psf / psf.sum()).astype('float32')


def blurred_stars(shape=(96, 96), noise=0., seed=0) -> tuple[np.ndarray, np.ndarray]:
    """Points sur un fond plat, convolués par la PSF ; bruit gaussien optionnel."""
    from scipy.signal import fftconvolve
    rng = np.random.default_rng(seed)
    truth = np.full(shape, .05, dtype='float32')
    for y, x in [(30, 30), (30, 66), (66, 48)]:
        truth[y, x] += 1.
    psf = gaussian_psf()
    image = fftconvolve(truth, psf, mode='same') + rng.normal(0, noise, shape) if noise else \
        fftconvolve(truth, psf, mode='same')
    return image.astype('float32'), psf


def cpu() -> RichardsonLucyBackend:
    return RichardsonLucyBackend('cpu', 10**7)


def test_deconvolution_sharpens_and_keeps_flux():
    """Les pics remontent, le flux et la positivité sont conservés, instantanés demandés seuls."""
    image, psf = blurred_stars()
    out = cpu().deconvolve(image, psf, [10, 3], sigma=1., damping=0.)
    assert sorted(out) == [3, 10]
    assert out[10].dtype == np.float32 and out[10].shape == image.shape
    assert out[10][30, 30] > out[3][30, 30] > 1.2 * image[30, 30]
    assert out[10].min() >= 0
    # Image de test convoluée avec des zéros hors champ : bords un peu sombres.
    assert abs(out[10].sum() / image.sum() - 1) < 1e-2


def test_damping_leaves_noise_where_model_fits():
    """Bruit seul (σ du canal = bruit) : amplifié sans amortissement, presque inchangé à 3 σ."""
    rng = np.random.default_rng(3)
    image = (.1 + rng.normal(0, .002, (96, 96))).astype('float32')
    psf = gaussian_psf()
    sigma = channel_sigma(image)
    free = cpu().deconvolve(image, psf, [20], sigma, 0.)[20]
    damped = cpu().deconvolve(image, psf, [20], sigma, 3.)[20]
    assert np.std(free - .1) > 1.3 * np.std(image - .1)
    assert np.std(damped - .1) < 1.1 * np.std(image - .1)


def test_borders_are_not_inflated():
    """Marges réfléchies à chaque itération : un fond plat reste plat jusqu'au bord."""
    image = np.full((64, 80), .2, dtype='float32')
    out = cpu().deconvolve(image, gaussian_psf(), [30], .01, 0.)[30]
    np.testing.assert_allclose(out, .2, rtol=1e-4)


@pytest.mark.parametrize('psf,checkpoints,sigma,damping,message', [
    (np.ones((4, 4)), [5], 1., 1., 'PSF'),
    (-gaussian_psf(), [5], 1., 1., 'PSF'),
    (gaussian_psf(), [0], 1., 1., 'Itérations'),
    (gaussian_psf(), [1001], 1., 1., 'Itérations'),
    (gaussian_psf(), [5], 0., 1., 'Amortissement'),
    (gaussian_psf(), [5], 1., -1., 'Amortissement'),
])
def test_invalid_inputs_are_rejected(psf, checkpoints, sigma, damping, message):
    with pytest.raises(ValueError, match=message):
        cpu().deconvolve(np.ones((40, 40), dtype='float32'), psf, checkpoints, sigma, damping)


def test_fft_budget_is_enforced():
    """Une image plus grande que le budget contrôlé avant calcul est refusée."""
    image, psf = blurred_stars()
    budget = int(np.prod(fft_shape(*image.shape, psf.shape[0]))) - 1
    with pytest.raises(ValueError, match='budget'):
        RichardsonLucyBackend('cpu', budget).deconvolve(image, psf, [1], 1., 0.)


def test_fits_orientation_integer_scale_and_header(tmp_path: Path):
    """PSF asymétrique dans l'orientation Siril : un FITS TOP-DOWN donne le même
    résultat retourné ; un FITS entier est ramené à [0, 1], sans BZERO."""
    image, _ = blurred_stars()
    psf = gaussian_psf(elongation=1.8)
    psf[:psf.shape[0] // 2] *= 2          # asymétrie haut/bas
    psf /= psf.sum()
    bottom, top, integer = tmp_path / 'bottom.fits', tmp_path / 'top.fits', tmp_path / 'int.fits'
    fits.writeto(bottom, image)
    fits.writeto(top, image[::-1].copy(), fits.Header([('ROWORDER', 'TOP-DOWN')]))
    fits.writeto(integer, np.round(image / image.max() * 65535).astype('uint16'))
    reports = {}
    for name, path in (('bottom', bottom), ('top', top), ('int', integer)):
        reports[name] = deconvolve_fits(path, {5: tmp_path / f'{name}_5.fits'}, psf, 0., cpu())
    out_bottom = fits.getdata(tmp_path / 'bottom_5.fits')
    out_top = fits.getdata(tmp_path / 'top_5.fits')
    np.testing.assert_allclose(out_top[::-1], out_bottom, rtol=1e-5, atol=1e-7)
    assert fits.getheader(tmp_path / 'top_5.fits')['ROWORDER'] == 'TOP-DOWN'
    header = fits.getheader(tmp_path / 'int_5.fits')
    assert header['BITPIX'] == -32 and 'BZERO' not in header
    assert fits.getdata(tmp_path / 'int_5.fits').max() <= 1.5
    assert reports['bottom']['compute_backend'] == 'cpu' and len(reports['bottom']['channel_sigma']) == 1


def test_gpu_matches_cpu():
    """Sur CUDA ou MPS disponible, même résultat que la référence CPU en float32."""
    gpu = RichardsonLucyBackend('auto', 10**7)
    if gpu.name == 'cpu':
        pytest.skip('Aucun GPU PyTorch disponible')
    image, psf = blurred_stars(noise=.002)
    sigma = channel_sigma(image)
    reference = cpu().deconvolve(image, psf, [10], sigma, 1.)[10]
    result = gpu.deconvolve(image, psf, [10], sigma, 1.)[10]
    np.testing.assert_allclose(result, reference, rtol=1e-4, atol=10 * RL_FLOOR)


def test_explicit_unavailable_backend_fails(monkeypatch):
    """Un moteur forcé indisponible échoue avant calcul, sans reprise CPU."""
    torch = pytest.importorskip('torch')
    monkeypatch.setattr(torch.cuda, 'is_available', lambda: False)
    with pytest.raises(RuntimeError, match='indisponible'):
        RichardsonLucyBackend('cuda', 10**6)


def test_engine_is_listed_for_sharpening_only():
    """Ajouté après Siril en netteté ; désactivable ; absent en mode legacy et en débruitage."""
    from lib.deconvolution import DeconvolutionProcessor
    from lib.denoising import NoiseReductionProcessor

    def names(processor, **options):
        args = argparse.Namespace(enable_clarity=False, **options)
        return [name for name, _ in processor.engines(args)]

    assert names(DeconvolutionProcessor) == ['siril', 'richardson_lucy']
    assert names(DeconvolutionProcessor, deconvolution_rl=False) == ['siril']
    assert names(DeconvolutionProcessor, quality_mode='legacy') == ['siril']
    assert 'richardson_lucy' not in names(NoiseReductionProcessor, enable_graxpert=False)


def test_imposed_damping_scale_is_used(tmp_path: Path):
    """Échelle imposée (celle de la zone) : reprise telle quelle ; une seule, celle du plan déconvolué."""
    image, psf = blurred_stars(noise=.002)
    path = tmp_path / 'image.fits'
    fits.writeto(path, image)
    report = deconvolve_fits(path, {3: tmp_path / 'out.fits'}, psf, 1., cpu(), [.5])
    assert report['channel_sigma'] == [.5]
    with pytest.raises(ValueError, match='Une seule'):
        deconvolve_fits(path, {3: tmp_path / 'out.fits'}, psf, 1., cpu(), [.5, .5])


def test_rgb_is_deconvolved_on_luminance_keeping_hue(tmp_path: Path):
    """RGB : luminance déconvoluée, L'/L reporté sur chaque canal, teinte conservée.

    Canaux R et B décalés d'un pixel (décalage d'origine) : une déconvolution
    par canal y raidirait des bords différents ; ici R/G reste celui d'origine.
    """
    from lib.quality_processors import ChromaticFringeProcessor

    image, psf = blurred_stars(noise=.001)
    rgb = np.stack([np.roll(image, 1, axis=1), .8 * image, .6 * np.roll(image, -1, axis=1)])
    path, out = tmp_path / 'rgb.fits', tmp_path / 'out.fits'
    fits.writeto(path, rgb)
    report = deconvolve_fits(path, {10: out}, psf, 0., cpu())
    assert report['deconvolved_plane'] == 'luminance' and len(report['channel_sigma']) == 1
    result = fits.getdata(out)
    luminance = rgb.mean(axis=0)
    reference = cpu().deconvolve(luminance, psf, [10], sigma=1., damping=0.)[10]
    np.testing.assert_allclose(result.mean(axis=0), reference, rtol=1e-4, atol=1e-6)
    np.testing.assert_allclose(result[0] * rgb[1], result[1] * rgb[0], rtol=1e-4, atol=1e-7)
    before = ChromaticFringeProcessor.hue_deviation(rgb, 48, 66, 3.)
    after = ChromaticFringeProcessor.hue_deviation(result, 48, 66, 3.)
    assert after[0] - before[0] < .01


def test_luminance_floor_adds_difference():
    """Sous le plancher de luminance, l'écart L' − L est ajouté, sans division."""
    from lib.richardson_lucy import RL_LUMINANCE_FLOOR, apply_luminance

    planes = np.array([[[0., .2]], [[0., .4]], [[0., .6]]], dtype=np.float32)
    luminance = planes.mean(axis=0)[0]
    restored = np.array([.003, .6], dtype=np.float32)
    out = apply_luminance(planes, luminance, restored)
    assert luminance[0] <= RL_LUMINANCE_FLOOR
    np.testing.assert_allclose(out[:, 0, 0], .003)
    np.testing.assert_allclose(out[:, 0, 1], [.3, .6, .9], rtol=1e-6)
