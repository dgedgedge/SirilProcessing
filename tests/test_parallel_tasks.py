"""Tests de l'exécution ordonnée de calculs indépendants (lib/parallel_tasks.py)."""

import multiprocessing
import os

import numpy as np
import pytest

from lib import parallel_tasks
from lib.cpu_config import CpuConfig
from lib.parallel_tasks import default_parallel_mode, ordered_map

MODES = ['serial', 'thread'] + (
    ['fork'] if 'fork' in multiprocessing.get_all_start_methods() else []
)


@pytest.fixture(autouse=True)
def isolated_configuration(monkeypatch):
    """Rend chaque test indépendant de la limite CPU et du mode demandé."""
    monkeypatch.setattr(CpuConfig, '_limit', None)
    monkeypatch.delenv('SIRIL_PARALLEL_MODE', raising=False)


@pytest.mark.parametrize('mode', MODES)
def test_results_keep_input_order_with_a_closure(mode):
    """Une fermeture numpy rend les mêmes valeurs, dans l'ordre, dans tous les modes."""
    sample = np.linspace(0, 1, 1000)

    def score(offset: float, power: int) -> dict:
        return {'offset': offset, 'value': float(np.sum((sample + offset) ** power))}

    tasks = [(offset / 10, power) for offset in range(7) for power in (1, 2, 3)]
    expected = [score(*task) for task in tasks]
    assert ordered_map(score, tasks, workers=3, mode=mode) == expected


@pytest.mark.skipif('fork' not in MODES, reason='fork indisponible')
def test_fork_children_do_not_change_parent_state():
    """Les enfants travaillent sur une copie : l'état du parent reste intact."""
    seen = []

    def remember(value: int) -> int:
        seen.append(value)
        return os.getpid()

    pids = ordered_map(remember, [(index,) for index in range(8)], workers=2, mode='fork')
    assert seen == []
    assert os.getpid() not in pids


@pytest.mark.parametrize('mode', MODES)
def test_first_failure_is_propagated(mode):
    """Une tâche en échec ne produit jamais de liste de résultats partielle."""
    def fragile(value: int) -> int:
        if value == 3:
            raise ValueError('essai invalide')
        return value

    with pytest.raises(ValueError, match='essai invalide'):
        ordered_map(fragile, [(index,) for index in range(6)], workers=2, mode=mode)


def test_single_worker_runs_in_caller(monkeypatch):
    """Un seul CPU ou une seule tâche n'ouvrent aucun pool."""
    def forbidden(*args, **kwargs):
        raise AssertionError('pool inattendu')

    monkeypatch.setattr(parallel_tasks, 'ProcessPoolExecutor', forbidden)
    monkeypatch.setattr(parallel_tasks, 'ThreadPoolExecutor', forbidden)
    assert ordered_map(lambda value: value * 2, [(1,), (2,)], workers=1, mode='fork') == [2, 4]
    assert ordered_map(lambda value: value + 1, [(1,)], workers=4, mode='thread') == [2]
    assert ordered_map(lambda value: value, [], workers=4, mode='fork') == []


def test_worker_count_follows_cpu_configuration(monkeypatch):
    """Sans valeur explicite, le pool est borné par CpuConfig et le nombre de tâches."""
    sizes = []

    class RecordingPool:
        def __init__(self, max_workers):
            sizes.append(max_workers)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def map(self, function, tasks):
            return map(function, tasks)

    monkeypatch.setattr(parallel_tasks, 'ThreadPoolExecutor', RecordingPool)
    monkeypatch.setattr('lib.cpu_config.os.cpu_count', lambda: 16)
    monkeypatch.setattr(parallel_tasks, 'available_cpu_count', lambda: 4)
    CpuConfig.configure(2)
    ordered_map(lambda value: value, [(index,) for index in range(5)], mode='thread')
    CpuConfig.configure(8)
    ordered_map(lambda value: value, [(index,) for index in range(3)], mode='thread')
    # Ni la configuration ni une valeur explicite ne dépassent les CPU utilisables.
    ordered_map(lambda value: value, [(index,) for index in range(10)], mode='thread')
    ordered_map(lambda value: value, [(index,) for index in range(10)], workers=32,
                mode='thread')
    assert sizes == [2, 3, 4, 4]


def test_available_cpu_count_is_positive(monkeypatch):
    """Un nombre de CPU inconnu compte pour un processeur."""
    monkeypatch.setattr(parallel_tasks.os, 'process_cpu_count', lambda: None, raising=False)
    assert parallel_tasks.available_cpu_count() == 1


@pytest.mark.parametrize('workers', [0, -2])
def test_invalid_worker_count(workers):
    with pytest.raises(ValueError, match='positif'):
        ordered_map(lambda value: value, [(1,)], workers=workers, mode='serial')


def test_unknown_mode_is_refused():
    with pytest.raises(ValueError, match='inconnu'):
        ordered_map(lambda value: value, [(1,), (2,)], workers=2, mode='gpu')


def test_environment_selects_mode(monkeypatch):
    """SIRIL_PARALLEL_MODE force le mode ; une valeur inconnue est refusée."""
    monkeypatch.setenv('SIRIL_PARALLEL_MODE', 'serial')
    assert default_parallel_mode() == 'serial'
    monkeypatch.setenv('SIRIL_PARALLEL_MODE', 'process')
    with pytest.raises(ValueError, match='SIRIL_PARALLEL_MODE'):
        default_parallel_mode()
    monkeypatch.delenv('SIRIL_PARALLEL_MODE')
    expected = 'fork' if 'fork' in multiprocessing.get_all_start_methods() else 'thread'
    assert default_parallel_mode() == expected


def test_process_map_keeps_order_in_the_persistent_spawn_pool():
    """Pool spawn : résultats dans l'ordre, égaux à la série ; le pool est réutilisé."""
    import operator
    from lib.parallel_tasks import process_map
    tasks = [(base, exponent) for base in range(2, 12) for exponent in (1, 2, 3)]
    expected = [operator.pow(*task) for task in tasks]
    assert process_map(operator.pow, tasks, workers=2) == expected
    pool = parallel_tasks._spawn_pool
    if parallel_tasks.available_cpu_count() > 1:
        assert pool is not None and pool[0] == 2
    assert process_map(operator.pow, tasks, workers=2) == expected
    assert parallel_tasks._spawn_pool is pool


def test_spawned_workers_use_one_compute_library_thread():
    """Processus du pool : un fil OpenMP/BLAS chacun ; l'appelant garde les siens."""
    import os
    from lib.parallel_tasks import WORKER_THREAD_VARIABLES, process_map
    if parallel_tasks.available_cpu_count() < 2:
        pytest.skip('Un seul processeur : pas de pool')
    caller = {name: os.environ.get(name) for name in WORKER_THREAD_VARIABLES}
    tasks = [(name,) for name in WORKER_THREAD_VARIABLES] * 2
    assert process_map(os.getenv, tasks, workers=2) == ['1'] * len(tasks)
    assert {name: os.environ.get(name) for name in WORKER_THREAD_VARIABLES} == caller


def test_process_map_runs_in_series_when_requested(monkeypatch):
    """serial, thread, trop peu de tâches : série dans l'appelant, sans pool."""
    from lib.parallel_tasks import process_map
    calls = []

    def local(value):  # fermeture : impossible à envoyer à un enfant spawn
        calls.append(value)
        return value + 1

    monkeypatch.setattr(parallel_tasks, '_process_pool', lambda count: pytest.fail('pool créé'))
    for mode in ('serial', 'thread'):
        monkeypatch.setenv('SIRIL_PARALLEL_MODE', mode)
        assert process_map(local, [(1,), (2,), (3,)], workers=4) == [2, 3, 4]
    monkeypatch.delenv('SIRIL_PARALLEL_MODE')
    assert process_map(local, [(5,), (6,)], workers=4, minimum_tasks=3) == [6, 7]
    assert process_map(local, [(7,)], workers=4) == [8]
    assert calls == [1, 2, 3, 1, 2, 3, 5, 6, 7]
    with pytest.raises(ValueError, match='positif'):
        process_map(local, [(1,)], workers=0)
    monkeypatch.setenv('SIRIL_PARALLEL_MODE', 'bogus')
    with pytest.raises(ValueError, match='SIRIL_PARALLEL_MODE'):
        process_map(local, [(1,)], workers=4)


def test_process_map_raises_the_first_error_in_order():
    """Une tâche en échec : son exception est levée, comme en série."""
    import operator
    from lib.parallel_tasks import process_map
    with pytest.raises(ZeroDivisionError):
        process_map(operator.truediv, [(1, 1), (1, 0), (2, 1)] * 4, workers=2)


def test_spawned_workers_do_not_rerun_an_unguarded_main_script(tmp_path):
    """Un script sans garde __main__ qui utilise le pool n'est exécuté qu'une fois."""
    import subprocess
    import sys
    from pathlib import Path
    if parallel_tasks.available_cpu_count() < 2:
        pytest.skip('Un seul processeur : pas de pool')
    marker = tmp_path / 'runs.txt'
    script = tmp_path / 'unguarded.py'
    script.write_text(
        'import operator, sys\n'
        f'sys.path.insert(0, {str(Path(__file__).resolve().parents[1])!r})\n'
        f'open({str(marker)!r}, "a").write("run\\n")\n'
        'from lib.parallel_tasks import process_map\n'
        'print(process_map(operator.add, [(i, 1) for i in range(8)], workers=2))\n')
    environment = {k: v for k, v in os.environ.items() if k != 'SIRIL_PARALLEL_MODE'}
    result = subprocess.run([sys.executable, str(script)], capture_output=True, text=True,
                            timeout=120, env=environment)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == str([i + 1 for i in range(8)])
    assert marker.read_text() == 'run\n'


def test_memory_workers_count_available_ram_and_running_pool(monkeypatch):
    """Processus bornés par la RAM disponible, mémoire du pool lancé comprise."""
    import lib.host_memory
    from lib.parallel_tasks import PROCESS_MEMORY_FRACTION, memory_workers
    size = 100 << 20
    monkeypatch.setattr(lib.host_memory, 'memory_resources',
                        lambda: dict(available_memory_bytes=int(10 * size / PROCESS_MEMORY_FRACTION)))
    monkeypatch.setattr(parallel_tasks, '_spawn_pool', None)
    assert memory_workers(size) == 10
    monkeypatch.setattr(parallel_tasks, '_spawn_pool', (4, object()))
    assert memory_workers(size) == 12
    monkeypatch.setattr(lib.host_memory, 'memory_resources', lambda: dict(available_memory_bytes=0))
    monkeypatch.setattr(parallel_tasks, '_spawn_pool', None)
    assert memory_workers(size) == 0
    with pytest.raises(ValueError, match='positive'):
        memory_workers(0)


def test_process_map_limits_processes_to_available_ram(monkeypatch):
    """Peu de RAM : moins de processus, ou la série sans pool ; même résultat."""
    import operator
    import lib.host_memory
    from lib.parallel_tasks import PROCESS_MEMORY_FRACTION, process_map
    if parallel_tasks.available_cpu_count() < 3:
        pytest.skip('Moins de trois processeurs')
    size = 100 << 20
    created = []
    original = parallel_tasks._process_pool
    monkeypatch.setattr(parallel_tasks, '_process_pool',
                        lambda count: created.append(count) or original(count))
    tasks = [(i, 3) for i in range(20)]
    expected = [operator.pow(*task) for task in tasks]
    for processes, pools in ((2, [2]), (1, [2]), (0, [2])):
        monkeypatch.setattr(lib.host_memory, 'memory_resources', lambda: dict(
            available_memory_bytes=int(processes * size / PROCESS_MEMORY_FRACTION)))
        monkeypatch.setattr(parallel_tasks, '_spawn_pool', None)
        assert process_map(operator.pow, tasks, workers=8, worker_bytes=size) == expected
        assert created == pools
        if parallel_tasks._spawn_pool is not None:   # pool de ce test : fermé
            parallel_tasks._spawn_pool[1].shutdown(wait=True)
