"""Tests de la libération des réserves GPU (lib/gpu_memory.py), sans GPU réel."""
from __future__ import annotations

import sys
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from lib.gpu_memory import release_accelerator_memory


class FakePool:
    """Réserve CuPy : blocs retenus jusqu'à free_all_blocks."""

    def __init__(self, device: FakeDevice, held: int) -> None:
        self.device, self.held, self.calls = device, held, 0

    def total_bytes(self) -> int:
        return self.held

    def free_all_blocks(self) -> None:
        self.calls += 1
        self.device.free += self.held
        self.held = 0


class FakeDevice:
    """Mémoire libre vue par le pilote, partagée par les deux bibliothèques."""

    def __init__(self, free: int) -> None:
        self.free = free


def fake_torch(device: FakeDevice, *, initialized: bool, reserved: int) -> SimpleNamespace:
    """PyTorch minimal : is_initialized, mem_get_info, empty_cache."""
    state = {'reserved': reserved, 'emptied': 0}

    def empty_cache() -> None:
        state['emptied'] += 1
        device.free += state['reserved']
        state['reserved'] = 0

    cuda = SimpleNamespace(is_initialized=lambda: initialized,
                           mem_get_info=lambda: (device.free, 8 << 30),
                           empty_cache=empty_cache)
    mps = SimpleNamespace(driver_allocated_memory=lambda: 0, empty_cache=None)
    backends = SimpleNamespace(mps=SimpleNamespace(is_available=lambda: False))
    return SimpleNamespace(cuda=cuda, mps=mps, backends=backends, state=state)


def fake_cupy(device: FakeDevice, held: int) -> SimpleNamespace:
    """CuPy minimal : réserves par défaut et memGetInfo."""
    pool, pinned = FakePool(device, held), FakePool(FakeDevice(0), 0)
    runtime = SimpleNamespace(memGetInfo=lambda: (device.free, 8 << 30))
    return SimpleNamespace(get_default_memory_pool=lambda: pool,
                           get_default_pinned_memory_pool=lambda: pinned,
                           cuda=SimpleNamespace(runtime=runtime), pool=pool, pinned=pinned)


@pytest.fixture
def no_gpu_modules(monkeypatch: pytest.MonkeyPatch) -> None:
    """Retire torch et cupy du processus de test."""
    monkeypatch.delitem(sys.modules, 'torch', raising=False)
    monkeypatch.delitem(sys.modules, 'cupy', raising=False)


def test_without_gpu_libraries_nothing_is_imported_or_measured(no_gpu_modules: None) -> None:
    report = release_accelerator_memory('Étape')
    assert report == {'stage': 'Étape', 'released': []}
    assert 'torch' not in sys.modules and 'cupy' not in sys.modules


def test_torch_and_cupy_reserves_are_returned_and_measured(
        no_gpu_modules: None, monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture) -> None:
    device = FakeDevice(free=6_000)
    torch = fake_torch(device, initialized=True, reserved=1_000)
    cupy = fake_cupy(device, held=500)
    monkeypatch.setitem(sys.modules, 'torch', torch)
    monkeypatch.setitem(sys.modules, 'cupy', cupy)
    with caplog.at_level('INFO', logger='lib.gpu_memory'):
        report = release_accelerator_memory('AutoGHS')
    assert report == {'stage': 'AutoGHS', 'released': ['torch-cuda', 'cupy'],
                      'free_before_bytes': 6_000, 'free_after_bytes': 7_500}
    assert torch.state['emptied'] == 1 and cupy.pool.calls == 1 and cupy.pinned.calls == 1
    assert 'AutoGHS : réserves GPU vidées (torch-cuda, cupy)' in caplog.text


def test_cupy_alone_measures_only_when_its_pool_was_used(
        no_gpu_modules: None, monkeypatch: pytest.MonkeyPatch) -> None:
    device = FakeDevice(free=4_900)
    cupy = fake_cupy(device, held=3_000)
    monkeypatch.setitem(sys.modules, 'cupy', cupy)
    report = release_accelerator_memory('Couleur finale')
    assert report['free_before_bytes'] == 4_900
    assert report['free_after_bytes'] == 7_900


def test_unused_cupy_pool_is_emptied_without_creating_a_context(
        no_gpu_modules: None, monkeypatch: pytest.MonkeyPatch) -> None:
    cupy = fake_cupy(FakeDevice(0), held=0)

    def no_context() -> None:
        raise AssertionError('memGetInfo créerait un contexte CUDA')

    cupy.cuda.runtime.memGetInfo = no_context
    monkeypatch.setitem(sys.modules, 'cupy', cupy)
    report = release_accelerator_memory('Restauration')
    assert report == {'stage': 'Restauration', 'released': ['cupy']}


def test_uninitialized_torch_is_left_untouched(
        no_gpu_modules: None, monkeypatch: pytest.MonkeyPatch) -> None:
    torch = fake_torch(FakeDevice(7_000), initialized=False, reserved=0)
    monkeypatch.setitem(sys.modules, 'torch', torch)
    assert release_accelerator_memory('Gradient') == {'stage': 'Gradient', 'released': []}
    assert torch.state['emptied'] == 0


def test_cuda_errors_propagate(no_gpu_modules: None, monkeypatch: pytest.MonkeyPatch) -> None:
    torch = fake_torch(FakeDevice(7_000), initialized=True, reserved=0)

    def broken() -> None:
        raise RuntimeError('CUDA error: an illegal memory access')

    torch.cuda.empty_cache = broken
    monkeypatch.setitem(sys.modules, 'torch', torch)
    with pytest.raises(RuntimeError, match='illegal memory access'):
        release_accelerator_memory('Déconvolution')


def test_autoghs_backend_releases_before_measuring(monkeypatch: pytest.MonkeyPatch) -> None:
    """AutoGHS passe par le précontrôle PyTorch : réserves vidées, puis mesure."""
    import lib.auto_ghs as auto_ghs
    import lib.torch_backend as torch_backend
    events: list[str] = []
    torch = SimpleNamespace(cuda=SimpleNamespace(is_available=lambda: True),
                            backends=SimpleNamespace(mps=SimpleNamespace(is_available=lambda: False)),
                            device=lambda name: name, inference_mode=lambda: nullcontext())
    monkeypatch.setattr(torch_backend.importlib, 'import_module', lambda name: torch)
    monkeypatch.setattr(torch_backend, 'release_accelerator_memory',
                        lambda stage, collect=True: events.append(f'release {stage}'))
    monkeypatch.setattr(torch_backend.TorchComputeBackend, '_check_memory',
                        lambda self: events.append('measure'))
    monkeypatch.setattr(torch_backend.TorchComputeBackend, '_preflight', lambda self: None)
    backend = auto_ghs.ComputeBackend('auto', required_bytes=1)
    assert backend.name == 'cuda'
    assert events == ['release AutoGHS', 'measure']


def test_torch_backend_releases_before_measuring(monkeypatch: pytest.MonkeyPatch) -> None:
    """Le précontrôle PyTorch vide les réserves puis mesure, pour son moteur."""
    import lib.torch_backend as torch_backend
    events: list[str] = []
    torch = SimpleNamespace(cuda=SimpleNamespace(is_available=lambda: True),
                            backends=SimpleNamespace(mps=SimpleNamespace(is_available=lambda: False)),
                            device=lambda name: name, inference_mode=lambda: nullcontext())
    monkeypatch.setattr(torch_backend.importlib, 'import_module', lambda name: torch)
    monkeypatch.setattr(torch_backend, 'release_accelerator_memory',
                        lambda stage, collect=True: events.append(f'release {stage}'))
    monkeypatch.setattr(torch_backend.TorchComputeBackend, '_check_memory',
                        lambda self: events.append('measure'))
    monkeypatch.setattr(torch_backend.TorchComputeBackend, '_preflight', lambda self: None)
    backend = torch_backend.TorchComputeBackend('auto', 1, engine='Couleur finale')
    assert backend.name == 'cuda'
    assert events == ['release Couleur finale', 'measure']


def test_collect_false_skips_garbage_collection(no_gpu_modules: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """collect=False vide les réserves sans lancer le ramasse-miettes ; le défaut le lance."""
    calls = []
    monkeypatch.setattr('lib.gpu_memory.gc.collect', lambda: calls.append('gc'))
    release_accelerator_memory('Étape', collect=False)
    assert calls == []
    release_accelerator_memory('Étape')
    assert calls == ['gc']


@pytest.mark.parametrize('first_fits, expected', [(True, [False]), (False, [False, True])])
def test_preflight_collects_only_when_memory_is_short(
    monkeypatch: pytest.MonkeyPatch, first_fits: bool, expected: list[bool],
) -> None:
    """Précontrôle : réserves vidées sans ramasse-miettes ; s'il manque de la mémoire,
    ramasse-miettes puis nouvelle mesure, avant tout repli CPU."""
    torch = pytest.importorskip('torch')
    from lib.torch_backend import TorchComputeBackend

    releases, checks = [], []
    monkeypatch.setattr(TorchComputeBackend, '_select_device', lambda self, requested: 'cuda')
    monkeypatch.setattr(TorchComputeBackend, '_preflight', lambda self: None)
    monkeypatch.setattr('lib.torch_backend.release_accelerator_memory',
                        lambda stage, collect=True: releases.append(collect))

    def check(self: TorchComputeBackend) -> None:
        """Échoue au premier essai si la mémoire manque avant ramasse-miettes."""
        checks.append(len(releases))
        if not first_fits and len(checks) == 1:
            raise RuntimeError('Mémoire cuda insuffisante')

    monkeypatch.setattr(TorchComputeBackend, '_check_memory', check)
    backend = TorchComputeBackend('auto', 1000)
    assert backend.name == 'cuda' and releases == expected
    assert len(checks) == len(expected)
