"""Richardson-Lucy amorti : calcul, orientation FITS, moteur de calcul et recherche des itérations."""
from __future__ import annotations

import argparse
from pathlib import Path

import numpy as np
import pytest
from astropy.io import fits

from lib.richardson_lucy import (
    RL_FLOOR, RichardsonLucyBackend, channel_sigma, deconvolve_fits, fft_shape,
    local_background, pixel_sigma, variance_slope,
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
    """Ajouté après Siril en netteté (tous moteurs) ; désactivable ; absent en mode legacy et en débruitage."""
    from lib.deconvolution import DeconvolutionProcessor
    from lib.denoising import NoiseReductionProcessor

    def names(processor, **options):
        args = argparse.Namespace(enable_clarity=False, restoration_all_engines=True, **options)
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


def test_tv_zero_is_plain_rl_and_tv_smooths_noise():
    """λ = 0 : itération inchangée ; λ > 0 : bruit du fond réduit, pics toujours relevés,
    flux à 1 % près, fond plat intact (div nulle)."""
    image, psf = blurred_stars(noise=.002, seed=4)
    sigma = channel_sigma(image)
    plain = cpu().deconvolve(image, psf, [20], sigma, 0.)[20]
    np.testing.assert_array_equal(cpu().deconvolve(image, psf, [20], sigma, 0., 0.)[20], plain)
    tv = cpu().deconvolve(image, psf, [20], sigma, 0., .01)[20]
    sky = np.s_[2:20, 2:94]
    assert np.std(tv[sky]) < .8 * np.std(plain[sky])
    assert tv[30, 30] > 1.2 * image[30, 30]
    assert abs(tv.sum() / plain.sum() - 1) < 1e-2
    # Fond lisse : stable sous λ < σ / (4u) = 0,0125 (|∇u| régularisé par σ).
    flat = np.full((64, 80), .2, dtype='float32')
    np.testing.assert_allclose(cpu().deconvolve(flat, psf, [40], .01, 0., .01)[40], .2, rtol=1e-4)


@pytest.mark.parametrize('tv,sigma,message', [
    (-.01, 1., 'Poids TV'), (.25, 1., 'Poids TV'), (float('nan'), 1., 'Poids TV'),
    (.01, 0., 'régularisation TV'), (.01, float('nan'), 'régularisation TV')])
def test_tv_weight_out_of_range_is_rejected(tv, sigma, message):
    """λ hors de [0 ; 0,25[ (dénominateur possiblement nul ou négatif) ou σ
    invalide pour régulariser |∇u| : refusé."""
    image, psf = blurred_stars()
    with pytest.raises(ValueError, match=message):
        cpu().deconvolve(image, psf, [2], sigma, 0., tv)


def test_gpu_tv_matches_cpu():
    """Régularisation TV : même résultat sur CUDA ou MPS que sur CPU."""
    gpu = RichardsonLucyBackend('auto', 10**7, tv=True)
    if gpu.name == 'cpu':
        pytest.skip('Aucun GPU PyTorch disponible')
    image, psf = blurred_stars(noise=.002)
    sigma = channel_sigma(image)
    reference = cpu().deconvolve(image, psf, [10], sigma, 1., .01)[10]
    result = gpu.deconvolve(image, psf, [10], sigma, 1., .01)[10]
    np.testing.assert_allclose(result, reference, rtol=1e-4, atol=10 * RL_FLOOR)


def test_exponent_doses_a_fraction_of_an_iteration():
    """γ = 1 : Lucy inchangé ; 4 sous-itérations à γ = 0,25 ≈ 1 itération ;
    une sous-itération à γ = 0,25 relève moins le pic qu'une itération complète."""
    image, psf = blurred_stars()
    full = cpu().deconvolve(image, psf, [1], 1., 0.)[1]
    np.testing.assert_array_equal(cpu().deconvolve(image, psf, [1], 1., 0., 0., 1.)[1], full)
    quarter = cpu().deconvolve(image, psf, [1, 4], 1., 0., 0., .25)
    assert image[30, 30] < quarter[1][30, 30] < full[30, 30]
    assert abs(quarter[4][30, 30] / full[30, 30] - 1) < .02
    assert abs(quarter[1].sum() / image.sum() - 1) < 1e-2


@pytest.mark.parametrize('exponent', [0., -.5, 1.5, float('nan')])
def test_invalid_exponent_is_rejected(exponent):
    image, psf = blurred_stars()
    with pytest.raises(ValueError, match='Exposant'):
        cpu().deconvolve(image, psf, [2], 1., 0., 0., exponent)


def _backends() -> list[str]:
    """CPU, puis le GPU PyTorch disponible."""
    gpu = RichardsonLucyBackend('auto', 10**7, tv=True)
    return ['cpu'] + ([gpu.name] if gpu.name != 'cpu' else [])


@pytest.mark.parametrize('name', _backends())
@pytest.mark.parametrize('settings', [
    dict(damping=1., tv=0., exponent=.25), dict(damping=0., tv=.01, exponent=1.),
    dict(damping=1., tv=0., exponent=.5, relative=.1),
], ids=['damped', 'tv', 'relative'])
def test_resume_matches_single_pass_bit_for_bit(name, settings):
    """Reprise depuis un instantané : résultat identique au bit près à un calcul d'un tenant."""
    backend = RichardsonLucyBackend(name, 10**7, tv=True)
    image, psf = blurred_stars(noise=.002)
    sigma = channel_sigma(image)
    relative = settings.get('relative', 0.)
    background = local_background(image, 4 * psf.shape[0]) if relative else None
    options = dict(sigma=sigma, damping=settings['damping'], tv=settings['tv'],
                   exponent=settings['exponent'], relative=relative, background=background)
    single = backend.deconvolve(image, psf, [3, 5, 9], **options)
    first = backend.deconvolve(image, psf, [3], **options)
    resumed = backend.deconvolve(image, psf, [5, 9], **options, start=(3, first[3]))
    assert sorted(resumed) == [5, 9]
    for n in (5, 9):
        np.testing.assert_array_equal(resumed[n], single[n])
    np.testing.assert_array_equal(first[3], single[3])


def test_invalid_resume_is_rejected():
    image, psf = blurred_stars()
    with pytest.raises(ValueError, match='Reprise'):
        cpu().deconvolve(image, psf, [3], 1., 0., start=(3, image))
    with pytest.raises(ValueError, match='Reprise'):
        cpu().deconvolve(image, psf, [5], 1., 0., start=(3, image[:-1]))


def test_run_computes_and_writes_snapshots_on_demand(tmp_path, monkeypatch):
    """RichardsonLucyRun : rien n'est calculé avant write, ni au-delà de l'instantané
    demandé ; les fichiers égalent ceux de deconvolve_fits."""
    from lib.richardson_lucy import RichardsonLucyRun
    image, psf = blurred_stars(noise=.002)
    stack = np.stack([image, .9 * image, 1.1 * image])
    path = tmp_path / 'in.fits'
    fits.writeto(path, stack)
    eager = {n: tmp_path / f'eager_{n}.fits' for n in (2, 4, 8, 16)}
    report = deconvolve_fits(path, eager, psf, 1., cpu())
    backend = cpu()
    calls = []
    original = backend.deconvolve
    monkeypatch.setattr(backend, 'deconvolve',
                        lambda *a, **k: calls.append((a[2], k['start'] and k['start'][0]))
                        or original(*a, **k))
    lazy = {n: tmp_path / f'lazy_{n}.fits' for n in (2, 4, 8, 16)}
    run = RichardsonLucyRun(path, lazy, psf, 1., backend)
    assert run.report == report and calls == [] and not any(p.exists() for p in lazy.values())
    assert run.write(4) == lazy[4] and run.write(4) == lazy[4]
    assert calls == [([2, 4], None)] and not lazy[2].exists() and not lazy[8].exists()
    run.write(2)
    run.write(8)
    assert calls == [([2, 4], None), ([8], 4)] and not lazy[16].exists()
    for n in (2, 4, 8):
        np.testing.assert_array_equal(fits.getdata(lazy[n]), fits.getdata(eager[n]))
    with pytest.raises(ValueError, match='Itérations'):
        deconvolve_fits(path, {}, psf, 1., cpu())


def test_rl_label_names_fractional_doses():
    from lib.richardson_lucy import rl_label
    assert [rl_label(d) for d in (5., 40, .25, 1.5)] == ['it005', 'it040', 'it000p25', 'it001p50']
    # Doses fines distinctes : noms distincts (0,008 et 0,012 donnaient it000p01).
    assert [rl_label(d) for d in (.008, .012, .125)] == ['it000p008', 'it000p012', 'it000p125']


def test_pixel_sigma_measures_white_noise_not_structure():
    """Bruit blanc : σ de pixel ≈ σ du bruit ; un dégradé lisse n'y ajoute rien."""
    rng = np.random.default_rng(3)
    ramp = np.linspace(0, 1, 200, dtype='float32')[None].repeat(200, axis=0)
    noisy = ramp + rng.normal(0, .01, ramp.shape).astype('float32')
    assert pixel_sigma(noisy) == pytest.approx(.01, rel=.05)
    assert channel_sigma(noisy) > 10 * pixel_sigma(noisy)


def test_local_background_ignores_stars():
    """Le fond local reste au niveau du fond plat malgré les étoiles."""
    image, _ = blurred_stars()
    background = local_background(image, 31)
    assert background.shape == image.shape
    assert np.abs(background - .05).max() < .01


def test_relative_damping_tolerates_bright_residuals():
    """Tolérance relative : les étoiles brillantes sont moins corrigées qu'avec le
    seul plancher de bruit, le fond reste amorti pareil ; k = 0 revient au plancher."""
    image, psf = blurred_stars(noise=.002)
    sigma = pixel_sigma(image)
    background = local_background(image, 4 * psf.shape[0])
    floor = cpu().deconvolve(image, psf, [10], sigma, 3.)[10]
    same = cpu().deconvolve(image, psf, [10], sigma, 3., relative=0., background=background)[10]
    relative = cpu().deconvolve(image, psf, [10], sigma, 3., relative=.2, background=background)[10]
    np.testing.assert_array_equal(same, floor)
    assert relative[30, 30] < floor[30, 30]
    with pytest.raises(ValueError):
        cpu().deconvolve(image, psf, [10], sigma, 3., relative=.2)


def test_gpu_relative_damping_matches_cpu():
    """Tolérance relative : même résultat sur GPU que sur CPU."""
    gpu = RichardsonLucyBackend('auto', 10**7)
    if gpu.name == 'cpu':
        pytest.skip('Aucun GPU PyTorch disponible')
    image, psf = blurred_stars(noise=.002)
    sigma = pixel_sigma(image)
    background = local_background(image, 4 * psf.shape[0])
    reference = cpu().deconvolve(image, psf, [10], sigma, 3., relative=.2, background=background)[10]
    result = gpu.deconvolve(image, psf, [10], sigma, 3., relative=.2, background=background)[10]
    np.testing.assert_allclose(result, reference, rtol=1e-4, atol=10 * RL_FLOOR)


def test_variance_slope_recovers_poisson_gain():
    """Bruit de Poisson de gain g sur un dégradé : pente ≈ 1/g ; bruit constant : 0."""
    rng = np.random.default_rng(5)
    gain = 2000.
    signal = np.linspace(0, .5, 512, dtype='float64')[None].repeat(512, axis=0) + .05
    noisy = (rng.poisson(signal * gain) / gain).astype('float32')
    background = np.full(noisy.shape, .05, dtype='float32')
    assert variance_slope(noisy, background, 32) == pytest.approx(1 / gain, rel=.15)
    flat = (signal + rng.normal(0, .01, signal.shape)).astype('float32')
    assert variance_slope(flat, background, 32) < .1 / gain


def test_poisson_damping_matches_on_gpu_and_raises_threshold_on_stars():
    """Seuil poissonnien : étoiles moins corrigées qu'au seul plancher ; GPU = CPU."""
    image, psf = blurred_stars(noise=.002)
    sigma = pixel_sigma(image)
    background = local_background(image, 4 * psf.shape[0])
    floor = cpu().deconvolve(image, psf, [10], sigma, 3.)[10]
    poisson = cpu().deconvolve(image, psf, [10], sigma, 3., background=background, slope=1e-3)[10]
    assert poisson[30, 30] < floor[30, 30]
    with pytest.raises(ValueError):
        cpu().deconvolve(image, psf, [10], sigma, 3., relative=.1, background=background, slope=1e-3)
    gpu = RichardsonLucyBackend('auto', 10**7)
    if gpu.name == 'cpu':
        pytest.skip('Aucun GPU PyTorch disponible')
    result = gpu.deconvolve(image, psf, [10], sigma, 3., background=background, slope=1e-3)[10]
    np.testing.assert_allclose(result, poisson, rtol=1e-4, atol=10 * RL_FLOOR)


@pytest.mark.parametrize('scale', ['intensity', 'pixel', 'relative', 'poisson'])
def test_deconvolve_fits_uses_requested_damping_scale(tmp_path, scale):
    """Chaque échelle choisit son σ et ses paramètres (régression : variable masquée)."""
    image, psf = blurred_stars(noise=.002)
    source = tmp_path / 'source.fits'
    fits.writeto(source, image)
    run = deconvolve_fits(source, {2: tmp_path / 'out.fits'}, psf, 3., cpu(), scale=scale)
    expected = channel_sigma(image) if scale == 'intensity' else pixel_sigma(image)
    assert run['channel_sigma'] == [pytest.approx(expected)]
    assert run['damping_scale'] == scale
    assert (run['damping_relative'] is not None) is (scale == 'relative')
    assert (run['variance_slope'] is not None) is (scale == 'poisson')
