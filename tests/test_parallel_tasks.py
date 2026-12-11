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
