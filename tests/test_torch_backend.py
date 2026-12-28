"""Parité des calculs PyTorch avec NumPy, sans solliciter de GPU."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import pytest
import torch

from lib.config import Config
from lib.final_color import FinalColorProcessor
from lib.noise_tiles import NoiseTileBackend, batch_noise_statistics
from lib.quality_processors import RestorationEvaluationProcessor, SkyNoiseProcessor
from lib.torch_backend import TorchComputeBackend


def tensor_backend(kind: str = 'cuda', noise: bool = False) -> TorchComputeBackend:
    """Exécute les opérations du chemin GPU sur un tenseur CPU pour la parité."""
    backend = NoiseTileBackend('cpu') if noise else TorchComputeBackend('cpu')
    backend.name, backend.torch, backend.device = kind, torch, torch.device('cpu')
    return backend


@pytest.mark.parametrize('axis', [None, 0, 1])
def test_numpy_median_conventions(axis: int | None) -> None:
    """Les effectifs pairs, impairs, NaN et vides gardent les conventions NumPy."""
    backend = tensor_backend()
    for array in (np.array([[1., 9., np.nan, 2.], [np.nan, 6., 4., np.nan]]),
                  np.array([[1., 4., 2.], [3., 6., 5.]])):
        tensor = backend.xp.asarray(array)
        np.testing.assert_allclose(backend.numpy(backend.xp.nanmedian(tensor, axis)),
                                   np.nanmedian(array, axis=axis), equal_nan=True)
        np.testing.assert_allclose(backend.numpy(backend.xp.median(tensor, axis)),
                                   np.median(array, axis=axis), equal_nan=True)
    assert np.isnan(backend.xp.nanmedian(torch.empty(0)).item())
    assert np.isnan(backend.xp.nanmedian(torch.tensor([float('nan')])).item())


def test_percentiles_match_numpy() -> None:
    """L'interpolation conserve les percentiles pairs, impairs et non entiers."""
    backend = tensor_backend()
    for size in (1, 14, 19):
        data = np.random.default_rng(43).normal(size=size).astype('f4')
        levels = [0., 25., 50., 75., 98., 99.9, 100.]
        actual = backend.numpy(backend.xp.percentile(backend.xp.asarray(data), levels))
        np.testing.assert_allclose(actual, np.percentile(data, levels), rtol=1e-6, atol=2e-7)


@pytest.mark.parametrize('mode', ['human', 'even'])
@pytest.mark.parametrize('strength', [0., 1., 3.])
def test_tensor_color_matches_reference(mode: str, strength: float) -> None:
    """Le rendu tensoriel garde la couleur, le ciel, le cœur et la luminosité."""
    yy, xx = np.mgrid[-1:1:64j, -1:1:80j]
    signal = .3 * np.exp(-5*(xx**2+yy**2))
    sky = .04 + np.random.default_rng(43).normal(0, .0005, xx.shape)
    data = np.array([sky+1.025*signal, sky+signal, sky+.975*signal], dtype='f4')
    data[:, 30, 40] = [1., .5, 0.]
    original = data.copy()
    expected, reference = FinalColorProcessor.render(data, strength, mode)
    actual, report = FinalColorProcessor.render(data, strength, mode, tensor_backend())
    np.testing.assert_allclose(actual, expected, rtol=3e-5, atol=3e-6)
    np.testing.assert_array_equal(data, original)
    assert report['status'] == reference['status']
    assert report.get('sky_median_gain', 1) == 1
    assert report.get('luminance_max_abs', 0) < 5e-7
    assert np.isfinite(actual).all() and actual.min() >= 0 and actual.max() <= 1


@pytest.mark.parametrize('kind,tolerance', [('cuda', 1e-9), ('mps', 3e-6)])
@pytest.mark.parametrize('shape', [(4, 32, 48), (2, 1, 160), (2, 160, 1)])
def test_tensor_noise_matches_reference(kind: str, tolerance: float, shape: tuple[int, int, int]) -> None:
    """CUDA double et MPS hybride restituent le bruit faible malgré un fort gradient."""
    rng = np.random.default_rng(77)
    _, height, width = shape
    yy, xx = np.indices((height, width))
    before = 1000 + xx*.2 + yy*.3 + rng.normal(0, 1e-5, shape)
    after = 1000 + xx*.1 + yy*.4 + rng.normal(0, .5e-5, shape)
    masks = rng.random(shape) > .2
    before[~masks], after[~masks] = np.nan, np.inf
    expected = batch_noise_statistics(before, after, masks)
    actual = tensor_backend(kind, noise=True).statistics(before, after, masks)
    np.testing.assert_allclose(actual[0], expected[0], rtol=max(tolerance, 1e-7), atol=1e-12)
    np.testing.assert_allclose(actual[1], expected[1], rtol=tolerance, atol=1e-7, equal_nan=True)


def test_local_backend_options_are_recursive_and_persistent(tmp_path: Path) -> None:
    """CLI prime sur JSON ; chaque classe conserve la propriété de son option."""
    settings = tmp_path / 'config.json'
    settings.write_text('{"quality_noise_backend":"cpu","final_color_backend":"cpu"}')
    config = Config(settings)
    parser = argparse.ArgumentParser()
    config.add_arguments(parser)
    config.register(RestorationEvaluationProcessor, parser)
    config.register(FinalColorProcessor, parser)
    result = config.parse_args(parser, ['--quality-noise-backend', 'mps', '--final-color-backend', 'mps'])
    assert result.quality_noise_backend == result.final_color_backend == 'mps'
    assert config._parameter_owner(RestorationEvaluationProcessor, 'quality_noise_backend') is SkyNoiseProcessor
    assert json.loads(settings.read_text())['quality_noise_backend'] == 'cpu'
    config.bind_parameters(result)
    first = FinalColorProcessor()
    result.final_color_backend = 'cpu'
    assert first._get_args().final_color_backend == 'mps'
    result.save_config = True
    config.save_requested(result)
    assert json.loads(settings.read_text())['quality_noise_backend'] == 'mps'


@pytest.mark.parametrize('kind', ['cuda', 'mps'])
def test_real_devices_when_available(kind: str) -> None:
    """Exécute les deux moteurs sur matériel réel lorsque celui-ci est disponible."""
    available = torch.cuda.is_available() if kind == 'cuda' else torch.backends.mps.is_available()
    if not available:
        pytest.skip(f'Matériel PyTorch {kind} indisponible')
    rng = np.random.default_rng(3)
    before = rng.normal(.1, .001, (3, 16, 32))
    after = .1 + .6*(before-.1)
    masks = rng.random(before.shape) > .2
    noise = NoiseTileBackend(kind)
    actual = noise.statistics(before, after, masks)
    expected = batch_noise_statistics(before, after, masks)
    np.testing.assert_allclose(actual[0], expected[0], rtol=3e-6, atol=1e-10)
    np.testing.assert_allclose(actual[1], expected[1], rtol=3e-6, atol=2e-7)
    data = rng.uniform(.01, .8, (3, 32, 40)).astype('f4')
    colored, report = FinalColorProcessor.render(data, 3, backend=TorchComputeBackend(kind))
    reference, audit = FinalColorProcessor.render(data, 3)
    np.testing.assert_allclose(colored, reference, rtol=3e-5, atol=3e-6)
    assert report['status'] == audit['status']


def test_noise_runtime_failure_keeps_original_exception(monkeypatch: pytest.MonkeyPatch) -> None:
    """Le chemin hybride MPS ne redémarre pas sur CPU après une panne GPU."""
    backend = tensor_backend('mps', noise=True)
    failure = RuntimeError('GPU statistics failed')

    def fail(*args: object, **kwargs: object) -> None:
        """Simule une panne du GPU après le retrait CPU du plan."""
        raise failure

    monkeypatch.setattr('lib.noise_tiles._residual_statistics', fail)
    with pytest.raises(RuntimeError, match='GPU statistics failed') as raised:
        backend.statistics(np.ones((1, 8, 8)), np.ones((1, 8, 8)), np.ones((1, 8, 8), dtype=bool))
    assert raised.value is failure


def test_tensor_color_gray_black_and_constant_support() -> None:
    """Une distribution sans couleur fiable reste inchangée sur le chemin tensoriel."""
    for values in (np.zeros((3, 12, 16), dtype='f4'), np.full((3, 12, 16), .1, dtype='f4')):
        result, report = FinalColorProcessor.render(values, 3, backend=tensor_backend())
        np.testing.assert_array_equal(result, values)
        assert report['status'] == 'unchanged'


def test_tensor_gamut_guard_restores_whole_pixel() -> None:
    """La correction numérique tensorielle conserve les trois canaux d'origine."""
    backend = tensor_backend()
    image = backend.xp.asarray(np.full((3, 128, 160), .1, dtype='f4'))
    output, gain = image.clone(), backend.xp.asarray(np.ones((128, 160), dtype='f4'))
    output[0, 2, 3] = -1e-9
    report = FinalColorProcessor._guard_rendered_gamut(image, output, gain, backend)
    np.testing.assert_array_equal(backend.numpy(output), backend.numpy(image))
    assert report['restored_pixels'] == report['corrected_rgb_values'] == 1


def test_hybrid_noise_empty_mask_and_excluded_invalid_pixels() -> None:
    """La préparation MPS refuse un masque vide et exclut les valeurs non finies hors masque."""
    backend = tensor_backend('mps', noise=True)
    before = np.ones((1, 16, 16))
    masks = np.zeros(before.shape, dtype=bool)
    with pytest.raises(ValueError, match='sans pixel admissible'):
        backend.statistics(before, before, masks)
    masks[:, :, :8] = True
    before[~masks] = np.nan
    sigma, _ = backend.statistics(before, before, masks)
    assert np.isfinite(sigma).all() and sigma.max() < 1e-10


def test_autoghs_array_operations_match_numpy() -> None:
    """Les opérations NumPy ajoutées pour AutoGHS gardent les conventions NumPy."""
    xp = tensor_backend().xp
    rng = np.random.default_rng(71)
    values = rng.uniform(-.05, 1.05, (40, 50)).astype('f4')
    values[0, :4] = [0., .25, .5, 1.]  # bornes exactes des classes
    weights = rng.uniform(.5, 2., values.shape).astype('f4')
    tensor = xp.asarray(values)
    for bins in (4, 128):
        expected, edges = np.histogram(values, bins=bins, range=(0, 1))
        counts, actual_edges = xp.histogram(tensor, bins=bins, range=(0, 1))
        np.testing.assert_array_equal(counts.numpy(), expected)
        np.testing.assert_array_equal(actual_edges.numpy(), edges)
    expected = np.histogram(values, bins=64, range=(0, .5), weights=weights)[0]
    actual = xp.histogram(tensor, bins=64, range=(0, .5), weights=xp.asarray(weights))[0]
    np.testing.assert_allclose(actual.numpy(), expected, rtol=1e-6)
    ordered = np.cumsum(np.array([3, 0, 2, 5]))
    for side in ('left', 'right'):
        for value in (0, 3, 3.5, 5, 10, 11):
            assert int(xp.searchsorted(xp.asarray(ordered), value, side=side).item()) == \
                np.searchsorted(ordered, value, side=side)
    grid = np.linspace(0, 1, 9)
    table = np.sqrt(grid)
    positions = np.r_[-.1, 0., .125, .3, 1., 1.2].astype('f8')
    np.testing.assert_allclose(xp.interp(xp.asarray(positions), xp.asarray(grid), xp.asarray(table)).numpy(),
                               np.interp(positions, grid, table), rtol=0, atol=1e-15)
    counts = rng.integers(0, 1000, 300)
    np.testing.assert_array_equal(xp.cumsum(xp.asarray(counts)).numpy(), np.cumsum(counts))
    # En float32, l'ordre d'accumulation peut différer d'un arrondi.
    np.testing.assert_allclose(xp.cumsum(tensor).numpy(), np.cumsum(values, dtype='f4'), rtol=2e-6)
    np.testing.assert_array_equal(xp.sort(tensor[0]).numpy(), np.sort(values[0]))
    ties = np.array([.2, .1, .2, .1], dtype='f4')
    np.testing.assert_array_equal(xp.argsort(xp.asarray(ties)).numpy(), np.argsort(ties, kind='stable'))
    np.testing.assert_array_equal(xp.linspace(0, 9, 4, dtype=xp.int64).numpy(),
                                  np.linspace(0, 9, 4, dtype=np.int64))
    for actual, expected in zip(xp.nonzero(tensor > .9), np.nonzero(values > .9)):
        np.testing.assert_array_equal(actual.numpy(), expected)
    assert xp.size(tensor) == values.size and xp.size(tensor[:0]) == 0
    copied = xp.copy(tensor)
    copied[0, 0] = 7
    assert float(tensor[0, 0]) == 0
    assert xp.mean(tensor > .5).dtype == torch.float64
    assert float(xp.mean(tensor > .5)) == pytest.approx(float(np.mean(values > .5)), abs=1e-15)
    np.testing.assert_array_equal(xp.maximum(0, tensor).numpy(), np.maximum(0, values))
    np.testing.assert_array_equal(xp.minimum(1, tensor).numpy(), np.minimum(1, values))


def test_mps_array_api_keeps_float32_only() -> None:
    """Sur MPS, un float64 NumPy sans type demandé devient float32, et nul autre."""
    xp = tensor_backend('mps').xp
    assert xp.single_precision
    assert xp.asarray(np.ones(3)).dtype == torch.float32
    assert xp.asarray(np.ones(3, dtype='f4')).dtype == torch.float32
    assert xp.asarray(np.ones(3, dtype=np.int64)).dtype == torch.int64
    assert xp.mean(xp.asarray(np.ones(3, dtype='f4')) > 0).dtype == torch.float32
    assert not tensor_backend('cuda').xp.single_precision


def test_cuda_histogram_fast_path_matches_numpy() -> None:
    """Le chemin torch.histc de CUDA donne les effectifs exacts de NumPy.

    Bornes exactes des classes, NaN, valeurs hors domaine et une classe de
    plus de 2**24 pixels, au-delà de laquelle un compteur float32 dériverait.
    """
    if not torch.cuda.is_available():
        pytest.skip('CUDA indisponible')
    backend = TorchComputeBackend('cpu')
    backend.name, backend.torch, backend.device = 'cuda', torch, torch.device('cuda')
    xp = backend.xp
    values = np.random.default_rng(3).uniform(-.01, 1.01, 17_000_000 + 4096).astype('f4')
    values[:2052] = np.arange(2052) % 513 / 512
    values[2052:2060] = np.nan
    values[4096:] = .0
    values[-4096:] = np.random.default_rng(4).uniform(0, 1, 4096)
    for dtype in ('f4', 'f8'):
        tensor = torch.as_tensor(values.astype(dtype), device='cuda')
        for bins in (128, 512):
            counts, edges = xp.histogram(tensor, bins=bins, range=(0, 1))
            expected, expected_edges = np.histogram(values.astype(dtype), bins=bins, range=(0, 1))
            assert counts.dtype == torch.int64
            np.testing.assert_array_equal(counts.cpu().numpy(), expected)
            np.testing.assert_array_equal(edges.cpu().numpy(), expected_edges)


@pytest.mark.parametrize('scale', [1., 3., 8., 32.])
def test_plane_gaussian_exact_path_matches_scipy(scale: float) -> None:
    """Voie exacte (CUDA) : float64 par passe arrondi au type d'entrée, comme
    SciPy ; voie float32 (MPS) à 1e-5 près ; CPU et types autres que float : SciPy."""
    from scipy.ndimage import gaussian_filter

    rng = np.random.default_rng(3)
    plane = (rng.random((61, 47)) ** 3).astype(np.float32)
    expected = gaussian_filter(plane, scale)
    exact = tensor_backend('cuda').plane_gaussian(plane, scale)
    assert exact.dtype == np.float32
    np.testing.assert_array_max_ulp(exact, expected, maxulp=1)
    double = plane.astype(np.float64)
    np.testing.assert_allclose(tensor_backend('cuda').plane_gaussian(double, scale),
                               gaussian_filter(double, scale), rtol=1e-12, atol=0)
    approximate = tensor_backend('mps').plane_gaussian(plane, scale)
    np.testing.assert_allclose(approximate, expected, rtol=1e-5, atol=1e-7)
    np.testing.assert_array_equal(TorchComputeBackend('cpu').plane_gaussian(plane, scale), expected)
    integers = (plane * 1000).astype(np.uint16)
    np.testing.assert_array_equal(tensor_backend('cuda').plane_gaussian(integers, scale),
                                  gaussian_filter(integers, scale))


def test_plane_gaussian_mps_refuses_float64() -> None:
    """MPS n'a pas de float64 : la voie exacte et un plan float64 sont refusés."""
    backend = tensor_backend('mps')
    plane = np.ones((8, 8), dtype=np.float32)
    with pytest.raises(RuntimeError, match='float64'):
        backend.plane_gaussian(plane, 1., exact=True)
    with pytest.raises(ValueError, match='float32'):
        backend.plane_gaussian(plane.astype(np.float64), 1.)


@pytest.mark.parametrize('kind', ['cuda', 'mps'])
@pytest.mark.parametrize('mode', ['reflect', 'nearest'])
@pytest.mark.parametrize('size', [3, 5])
def test_median_filter_matches_scipy_bitwise(
    kind: str, mode: str, size: int, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Filtre médian par tri : identique à SciPy, plan seul ou pile, découpé
    en tranches de lignes ; taille paire, NaN, float64 sur MPS : SciPy."""
    from scipy.ndimage import median_filter

    rng = np.random.default_rng(7)
    stack = rng.random((3, 23, 17)).astype(np.float32)
    backend = tensor_backend(kind)
    monkeypatch.setattr(TorchComputeBackend, 'MEDIAN_CHUNK_BYTES', 1)   # une ligne par tranche
    expected = np.stack([median_filter(p, size=size, mode=mode) for p in stack])
    np.testing.assert_array_equal(backend.median_filter(stack, size, mode), expected)
    np.testing.assert_array_equal(backend.median_filter(stack[0], size, mode), expected[0])
    double = stack.astype(np.float64)
    np.testing.assert_array_equal(backend.median_filter(double, size, mode),
                                  np.stack([median_filter(p, size=size, mode=mode) for p in double]))
    holed = stack.copy()
    holed[0, 3, 4] = np.nan
    np.testing.assert_array_equal(
        backend.median_filter(holed, size, mode),
        np.stack([median_filter(p, size=size, mode=mode) for p in holed]))
    np.testing.assert_array_equal(backend.median_filter(stack, 4, mode),
                                  np.stack([median_filter(p, size=4, mode=mode) for p in stack]))


def test_deterministic_cudnn_context_is_exclusive_between_threads(monkeypatch):
    """Les réglages cuDNN sont globaux : le contexte tient un verrou de module."""
    import contextlib
    import threading

    import lib.torch_backend as tb

    entered = []

    @contextlib.contextmanager
    def flags(**kwargs):
        entered.append(kwargs)
        yield

    monkeypatch.setattr(torch.backends.cudnn, 'flags', flags)
    with tb._deterministic_cudnn(torch):
        assert entered == [dict(enabled=True, benchmark=False, deterministic=True, allow_tf32=False)]
        other = []
        worker = threading.Thread(target=lambda: other.append(tb._CUDNN_FLAGS_LOCK.acquire(timeout=.05)))
        worker.start()
        worker.join()
        assert other == [False]
    with pytest.raises(RuntimeError):
        with tb._deterministic_cudnn(torch):
            raise RuntimeError('échec dans le contexte')
    assert tb._CUDNN_FLAGS_LOCK.acquire(blocking=False)
    tb._CUDNN_FLAGS_LOCK.release()
