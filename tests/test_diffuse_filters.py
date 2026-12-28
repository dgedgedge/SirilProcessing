"""Filtres diffus CPU/CUDA, parité des mesures et propagation des erreurs."""

import argparse
import json
from pathlib import Path
from types import ModuleType

import numpy as np
import pytest
from scipy.ndimage import gaussian_filter

import torch
from lib.config import Config
from lib.diffuse_filters import DiffuseFilterBackend
from lib.quality_processors import RestorationEvaluationProcessor, DiffuseSignalProcessor


def inputs(shape: tuple[int, int]) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Produit du signal diffus et des résidus connus sur une ouverture intérieure."""
    rng = np.random.default_rng(8)
    yy, xx = np.indices(shape)
    radius = ((yy-shape[0]/2)/(shape[0]/3))**2 + ((xx-shape[1]/2)/(shape[1]/3))**2
    signal = .008 * np.exp(-radius)
    before = (signal + rng.normal(0, .0001, shape)).astype('f4')
    difference = (.2 * signal + rng.normal(0, .00002, shape)).astype('f4')
    return before, difference, radius < 2, np.full(shape, .0001, dtype='f4')


def test_cpu_retains_original_multiscale_formulas() -> None:
    """Le moteur CPU restitue exactement les résultats SciPy des anciennes formules."""
    before, difference, mask, sigma_map = inputs((101, 93))
    scales = [2, 4, 8, 16, 32]
    backend = DiffuseFilterBackend('cpu', before.size)
    actual, corroborated = backend.multiscale(before, difference, mask, sigma_map, scales, 4., .0001)
    expected = []
    for scale in scales:
        structure = gaussian_filter(before, scale)
        removed = gaussian_filter(difference, scale)
        valid = mask & (structure > 4 * sigma_map / 8)
        if valid.sum() >= 32:
            amplitude = float(np.median(removed[valid]))
            detectable = abs(amplitude) > 3 * .0001 / max(1, min(2*np.sqrt(np.pi)*scale, 8))
            expected.append(dict(scale_px=scale, residual_median=amplitude, significant=bool(detectable)))
    assert actual == expected
    assert corroborated == any(item['significant'] for item in expected)
    assert backend.report()['name'] == 'cpu'
    assert backend.report()['filtered_scales'] == 5


@pytest.mark.parametrize('shape', [(63, 91), (129, 128), (256, 320)])
def test_cuda_multiscale_matches_cpu_when_available(shape: tuple[int, int]) -> None:
    """Les mêmes résidus et décisions sont obtenus sur des fenêtres de formes variées."""
    if not torch.cuda.is_available():
        pytest.skip('PyTorch CUDA indisponible')
    for mixed in (False, True):
        arrays = inputs(shape)
        if mixed:
            arrays = (arrays[0], arrays[1].astype('float64'), arrays[2], arrays[3])
        before_copy = arrays[0].copy()
        cpu = DiffuseFilterBackend('cpu', arrays[0].size)
        gpu = DiffuseFilterBackend('cuda', arrays[0].size)
        scales = [1.125, 2.125, 4, 8, 16, 32]
        expected, expected_flag = cpu.multiscale(*arrays, scales, 4., .0001)
        actual, flag = gpu.multiscale(*arrays, scales, 4., .0001)
        assert gpu.report()['name'] == 'cuda'
        assert flag == expected_flag
        assert len(actual) == len(expected)
        for first, last in zip(expected, actual):
            assert first['scale_px'] == last['scale_px']
            assert first['significant'] == last['significant']
            assert last['residual_median'] == pytest.approx(first['residual_median'], rel=3e-5, abs=3e-9)
        np.testing.assert_array_equal(arrays[0], before_copy)


@pytest.mark.parametrize('shape', [(1, 9), (7, 1), (17, 23)])
@pytest.mark.parametrize('dtype', [np.float32, np.float64])
def test_torch_reflection_matches_scipy(shape: tuple[int, int], dtype: type) -> None:
    """Le filtre reproduit les bords SciPy, même avec une marge dépassant l'image."""
    backend = DiffuseFilterBackend('cpu', 1000)
    backend.torch = torch
    backend.device = torch.device('cpu')
    array = np.random.default_rng(3).normal(size=shape).astype(dtype)
    for scale in (1.125, 2.125, 8.):
        result = backend._torch_gaussian(torch.as_tensor(array)[None, None], scale)[0, 0].numpy()
        np.testing.assert_allclose(result, gaussian_filter(array, scale), rtol=3e-5, atol=2e-7)


@pytest.mark.parametrize('values', [[1., 4., 2., 3.], [1., 4., 2.], [1., float('nan')]])
def test_torch_median_matches_numpy(values: list[float]) -> None:
    """Les effectifs pairs et les NaN conservent la convention NumPy."""
    backend = DiffuseFilterBackend('cpu', 100)
    backend.torch = torch
    assert backend._torch_median(torch.tensor(values)) == pytest.approx(np.median(values), nan_ok=True)


def test_missing_torch_falls_back_only_during_preflight(monkeypatch: pytest.MonkeyPatch) -> None:
    """auto autorise CPU avant calcul ; un moteur GPU imposé exige PyTorch."""
    import importlib
    original = importlib.import_module

    def missing(name: str, *args: object, **kwargs: object) -> ModuleType:
        """Simule une installation sans PyTorch."""
        if name == 'torch':
            raise ImportError('torch missing')
        return original(name, *args, **kwargs)

    monkeypatch.setattr('lib.torch_backend.importlib.import_module', missing)
    assert DiffuseFilterBackend('auto', 100).report()['name'] == 'cpu'
    for policy in ('cuda', 'mps'):
        with pytest.raises(RuntimeError, match='Filtres PyTorch'):
            DiffuseFilterBackend(policy, 100)


def test_mps_selection_and_float64_policy(monkeypatch: pytest.MonkeyPatch) -> None:
    """MPS est choisi sur Mac ; float64 conserve sa précision sur CPU en auto."""
    monkeypatch.setattr(torch.cuda, 'is_available', lambda: False)
    monkeypatch.setattr(torch.backends.mps, 'is_available', lambda: True)
    backend = DiffuseFilterBackend('cpu', 100)
    backend.torch = torch
    assert backend._select_device('auto') == 'mps'
    assert backend._select_device('mps') == 'mps'
    fallback = DiffuseFilterBackend('auto', 100, requires_float64=True)
    assert fallback.name == 'cpu' and 'float64' in fallback.reason
    with pytest.raises(RuntimeError, match='float64'):
        DiffuseFilterBackend('mps', 100, requires_float64=True)


def test_real_mps_when_available() -> None:
    """Compare les décisions MPS et CPU sur un vrai Mac lorsque disponible."""
    if not torch.backends.mps.is_available():
        pytest.skip('Matériel Apple MPS indisponible')
    arrays = inputs((63, 91))
    cpu = DiffuseFilterBackend('cpu', arrays[0].size)
    mps = DiffuseFilterBackend('mps', arrays[0].size)
    expected, expected_flag = cpu.multiscale(*arrays, [2, 4, 8, 16], 4., .0001)
    actual, flag = mps.multiscale(*arrays, [2, 4, 8, 16], 4., .0001)
    assert flag == expected_flag
    for first, last in zip(expected, actual, strict=True):
        assert first['significant'] == last['significant']
        assert last['residual_median'] == pytest.approx(first['residual_median'], rel=3e-5, abs=3e-9)


def test_runtime_gpu_failure_is_not_retried_on_cpu(monkeypatch: pytest.MonkeyPatch) -> None:
    """Une panne après initialisation conserve l'exception, sans reprise CPU."""
    backend = DiffuseFilterBackend('cpu', 10000)
    backend.name, backend.torch, backend.device = 'cuda', torch, torch.device('cpu')
    error = RuntimeError('GPU execution failed')

    def fail(*args: object, **kwargs: object) -> None:
        """Échoue après un contrôle initial réussi."""
        raise error

    monkeypatch.setattr(backend, '_torch_gaussian', fail)
    monkeypatch.setattr('lib.diffuse_filters.gaussian_filter',
                        lambda *args, **kwargs: pytest.fail('CPU restart'))
    with pytest.raises(RuntimeError, match='GPU execution failed') as raised:
        backend.multiscale(*inputs((64, 64)), [2], 4., .0001)
    assert raised.value is error


def test_backend_override_is_local_and_recursive(tmp_path: Path) -> None:
    """Le réglage GPU est déclaré par le processeur diffus et conservé par Config."""
    config = Config(tmp_path / 'settings.json')
    parser = argparse.ArgumentParser()
    config.register(RestorationEvaluationProcessor, parser)
    result = config.parse_args(parser, ['--quality-diffuse-backend', 'mps'])
    assert result.quality_diffuse_backend == 'mps'
    assert config._parameter_owner(RestorationEvaluationProcessor, 'quality_diffuse_backend') is DiffuseSignalProcessor


def test_no_structure_and_invalid_shapes() -> None:
    """L'absence de pixels structurés reste sans mesure ; des formes incompatibles échouent."""
    backend = DiffuseFilterBackend('cpu', 10000)
    before, difference, mask, sigma = inputs((64, 64))
    result, flag = backend.multiscale(np.zeros_like(before), difference, mask, sigma, [2], 4., .0001)
    assert result == [] and not flag
    with pytest.raises(ValueError, match='budget mémoire'):
        backend.multiscale(*inputs((101, 101)), [2], 4., .0001)
    with pytest.raises(ValueError, match='dimensions'):
        backend.multiscale(before[:2], difference, mask, sigma, [2], 4., .0001)


@pytest.mark.parametrize('policy', ['cuda', 'mps'])
def test_forced_unavailable_device_fails(policy: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Un GPU imposé indisponible échoue sans substituer CPU ou un autre GPU."""
    monkeypatch.setattr(torch.cuda, 'is_available', lambda: False)
    monkeypatch.setattr(torch.backends.mps, 'is_available', lambda: False)
    assert DiffuseFilterBackend('auto', 100).name == 'cpu'
    with pytest.raises(RuntimeError, match='indisponible'):
        DiffuseFilterBackend(policy, 100)


@pytest.mark.parametrize('policy', ['cuda', 'mps'])
def test_memory_budget_before_processing(policy: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Le contrôle initial réserve une marge de 20 % sur CUDA et MPS."""
    backend = DiffuseFilterBackend('cpu', 100)
    backend.torch, backend.name, backend.device = torch, policy, torch.device(policy)
    monkeypatch.setattr(torch.cuda, 'mem_get_info', lambda device: (10000, 20000))
    monkeypatch.setattr(torch.mps, 'recommended_max_memory', lambda: 20000)
    monkeypatch.setattr(torch.mps, 'driver_allocated_memory', lambda: 10000)
    with pytest.raises(RuntimeError, match='Mémoire'):
        backend._check_memory()
    backend.required_bytes = 8000
    backend._check_memory()
    assert backend.device_info['torch_version'] == torch.__version__


def _field(shape: tuple[int, int] = (240, 300)) -> tuple[np.ndarray, np.ndarray, np.ndarray, list]:
    """Ciel à 0,1 avec trois taches diffuses, candidat atténué, fenêtres à marge suffisante."""
    rng = np.random.default_rng(21)
    yy, xx = np.indices(shape)
    signal = np.zeros(shape)
    windows = []
    for cy, cx in ((60, 70), (80, 220), (170, 150)):
        signal += .006 * np.exp(-((yy-cy)**2 + (xx-cx)**2) / (2*12.**2))
        ys, xs = slice(max(0, cy-55), min(shape[0], cy+56)), slice(max(0, cx-55), min(shape[1], cx+56))
        aperture = np.zeros(shape, dtype=bool)
        aperture[cy-14:cy+15, cx-14:cx+15] = True
        windows.append((ys, xs, aperture[ys, xs]))
    before = (.1 + signal + rng.normal(0, .0001, shape)).astype('f4')
    after = (before - .3*signal + rng.normal(0, .00002, shape)).astype('f4')
    return before, after, np.full(shape, .0001, dtype='f4'), windows


@pytest.mark.parametrize('kind', ['cuda', 'mps'])
def test_image_multiscale_matches_window_cpu(kind: str) -> None:
    """Filtrage en image entière : mêmes décisions et résidus, à la tolérance, que SciPy par fenêtre."""
    available = torch.cuda.is_available() if kind == 'cuda' else torch.backends.mps.is_available()
    if not available:
        pytest.skip(f'PyTorch {kind} indisponible')
    before, after, sigma, windows = _field()
    scales = [2, 4, 8, 12.5]
    gpu = DiffuseFilterBackend(kind, 120*120, image_pixels=before.size)
    assert gpu.image_mode and gpu.report()['mode'] == 'image'
    cpu = DiffuseFilterBackend('cpu', 120*120)
    assert not cpu.image_mode and cpu.report()['mode'] == 'window'
    requests, expected = [], []
    for ys, xs, aperture in windows:
        b, a = before[ys, xs], after[ys, xs]
        bg_before, bg_after = np.median(b[~aperture]), np.median(a[~aperture])
        expected.append(cpu.multiscale(b - bg_before, (a - b) - (bg_after - bg_before), aperture,
                                       sigma[ys, xs], scales, 4., .0001))
        requests.append((ys, xs, aperture, bg_before, bg_after, .0001))
    before_copy = before.copy()
    actual = gpu.image_multiscale(before, after, sigma, requests, scales, 4.)
    np.testing.assert_array_equal(before, before_copy)
    assert any(flag for _, flag in expected)
    for (first, first_flag), (last, last_flag) in zip(expected, actual, strict=True):
        assert first_flag == last_flag and len(first) == len(last)
        for one, two in zip(first, last):
            assert one['scale_px'] == two['scale_px'] and one['significant'] == two['significant']
            assert two['residual_median'] == pytest.approx(one['residual_median'], rel=3e-5, abs=3e-9)
    assert gpu.report()['filtered_windows'] == 3 and gpu.report()['filtered_scales'] == 12


def test_image_mode_requires_gpu_memory_and_float32(monkeypatch: pytest.MonkeyPatch) -> None:
    """Le mode image entière n'est retenu que sur GPU, si la mémoire suffit, et en float32."""
    assert not DiffuseFilterBackend('cpu', 100, image_pixels=10**6).image_mode
    if not torch.cuda.is_available():
        pytest.skip('PyTorch CUDA indisponible')
    free = torch.cuda.mem_get_info()[0]
    assert not DiffuseFilterBackend('cuda', 100, image_pixels=int(free)).image_mode
    gpu = DiffuseFilterBackend('cuda', 100, image_pixels=100)
    plane = np.zeros((10, 10))
    with pytest.raises(ValueError, match='float32'):
        gpu.image_multiscale(plane, plane, plane, [], [2], 4.)


def test_processor_image_mode_matches_cpu(tmp_path: Path) -> None:
    """Le processeur en mode image entière garde les verdicts CPU ; une marge trop courte
    garde le mode fenêtre."""
    if not torch.cuda.is_available():
        pytest.skip('PyTorch CUDA indisponible')
    from types import SimpleNamespace
    from lib.quality_processors import QualityContext

    before, after, sigma, windows = _field()
    mask = np.zeros(before.shape, dtype=bool)
    for ys, xs, aperture in windows:
        mask[ys, xs] |= aperture
    reports = {}
    for scales, growth in (((2, 4, 8), 2), ((2.125,), 0)):
        reference = SimpleNamespace(
            data=before[None], object_mask=mask, star_mask=np.zeros_like(mask),
            invalid_mask=np.zeros_like(mask), sky_mask=~mask, growth=growth, scales=scales,
            sigmas=sigma[None], tile_size=8, source_sigma=4., flux_loss=.05,
            enforce_diffuse=False, max_diffuse_regions=0,
        )
        context = QualityContext(tmp_path / 's.fits', None, before[None], after[None], reference)
        for backend in ('cpu', 'cuda'):
            reports[scales, backend] = DiffuseSignalProcessor(context)._process(
                argparse.Namespace(quality_diffuse_backend=backend, compute_backend='auto'))
    assert reports[(2, 4, 8), 'cuda']['backend']['mode'] == 'image'
    assert reports[(2.125,), 'cuda']['backend']['mode'] == 'window'
    for scales in ((2, 4, 8), (2.125,)):
        cpu, gpu = reports[scales, 'cpu'], reports[scales, 'cuda']
        assert cpu['status'] == gpu['status'] and cpu['per_region']
        for first, last in zip(cpu['per_region'], gpu['per_region'], strict=True):
            assert {k: v for k, v in first.items() if k != 'multiscale'} == \
                {k: v for k, v in last.items() if k != 'multiscale'}
            for one, two in zip(first['multiscale'], last['multiscale'], strict=True):
                assert one['significant'] == two['significant']
                assert two['residual_median'] == pytest.approx(one['residual_median'], rel=3e-5, abs=3e-9)
    assert any(entry['status'] == 'FAIL' for entry in reports[(2, 4, 8), 'cpu']['per_region'])


@pytest.mark.parametrize('kind', ['cuda', 'mps'])
def test_grouped_windows_match_one_window_at_a_time(kind: str) -> None:
    """Fenêtres traitées ensemble : mêmes médianes au bit près que chaque fenêtre seule,
    ouvertures recouvrantes, NaN, ouverture vide et effectifs pairs ou impairs compris."""
    available = torch.cuda.is_available() if kind == 'cuda' else torch.backends.mps.is_available()
    if not available:
        pytest.skip(f'PyTorch {kind} indisponible')
    before, after, sigma, windows = _field()
    ys, xs, aperture = windows[0]
    shifted = np.zeros_like(aperture)
    shifted[10:70, 20:80] = True                       # recouvre l'ouverture de la première
    windows = windows + [(ys, xs, shifted), (ys, xs, np.zeros_like(aperture))]
    after = after.copy()
    after[175, 155] = np.nan                           # dans l'ouverture de la troisième
    scales = [2, 4, 8, 12.5]
    gpu = DiffuseFilterBackend(kind, 120*120, image_pixels=before.size)
    requests = []
    for ys, xs, aperture in windows:
        outside = ~aperture if aperture.any() else np.ones_like(aperture)
        requests.append((ys, xs, aperture, np.median(before[ys, xs][outside]),
                         np.nanmedian(after[ys, xs][outside]), .0001))
    grouped = gpu.image_multiscale(before, after, sigma, requests, scales, 4.)
    alone = [gpu.image_multiscale(before, after, sigma, [request], scales, 4.)[0]
             for request in requests]
    # Fenêtre seule : niveau commun = son propre fond ; on compare donc à l'ancien
    # calcul, fenêtre par fenêtre, au même niveau commun.
    level = np.float32(np.median([request[3] for request in requests]))
    torch_ = gpu.torch
    planes = torch_.as_tensor(np.stack((before - level, after - before)), device=gpu.device)[:, None]
    threshold = torch_.as_tensor(4. * sigma / 8, device=gpu.device)
    expected = [([], False) for _ in requests]
    for scale in scales:
        filtered = gpu._torch_gaussian(planes, scale)
        for index, (ys, xs, aperture, bg_before, bg_after, _) in enumerate(requests):
            mask = torch_.as_tensor(aperture, device=gpu.device)
            structure = filtered[0, 0][ys, xs] - float(np.float32(bg_before) - level)
            valid = mask & (structure > threshold[ys, xs])
            if int(valid.sum().item()) < 32:
                continue
            removed = filtered[1, 0][ys, xs] - float(bg_after - bg_before)
            result = gpu._scale_result(gpu._torch_median(removed[valid]), scale, .0001)
            results, flag = expected[index]
            expected[index] = (results + [result], flag or result['significant'])
    assert json.dumps(grouped, sort_keys=True) == json.dumps(expected, sort_keys=True)
    assert any(np.isnan(r['residual_median']) for r in grouped[2][0])
    assert grouped[4] == ([], False) and len(alone) == 5
