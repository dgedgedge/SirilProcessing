"""Exécution ordonnée de calculs CPU indépendants sur plusieurs processeurs.

Les contrôles de qualité évaluent souvent des dizaines de candidats
indépendants sur un même échantillon numpy. ``ordered_map`` les répartit
entre plusieurs processeurs et rend les résultats dans l'ordre des
arguments : l'appelant fusionne ensuite comme en série, sans changer
départages, classements ni rapports.

Deux modes sont proposés :

- ``fork`` : processus enfants créés par ``fork`` après la préparation de
  l'appelant. La fonction, souvent une fermeture, n'est jamais sérialisée ;
  seuls les arguments et les résultats le sont. Les enfants ne doivent
  utiliser que numpy (aucun appel CUDA) et ne modifient pas l'état du parent.
- ``thread`` : fils d'exécution du même processus ; efficace seulement si
  numpy libère le GIL pendant l'essentiel du calcul.

Le nombre de processus suit ``CpuConfig.get_limit()`` (N - 1 par défaut) et
ne dépasse jamais le nombre de processeurs utilisables.
"""

from __future__ import annotations

import multiprocessing
import os
import warnings
from collections.abc import Callable, Iterable
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from typing import Any, Literal, TypeVar

from lib.cpu_config import CpuConfig

Result = TypeVar('Result')
ParallelMode = Literal['fork', 'thread', 'serial']

# Fonction installée dans chaque enfant par fork ; jamais renseignée dans le parent.
_worker_function: Callable[..., Any] | None = None


def _install_worker(function: Callable[..., Any]) -> None:
    """Mémorise dans l'enfant la fonction héritée du parent par fork."""
    global _worker_function
    _worker_function = function


def _call_worker(arguments: tuple[Any, ...]) -> Any:
    """Applique dans l'enfant la fonction installée par ``_install_worker``."""
    if _worker_function is None:
        raise RuntimeError('Aucune fonction installée dans le processus enfant')
    return _worker_function(*arguments)


def available_cpu_count() -> int:
    """Processeurs logiques utilisables par ce processus, au moins un.

    ``os.process_cpu_count`` (Python 3.13+) respecte l'affinité imposée au
    processus ; ``os.cpu_count`` compte ceux de la machine.
    """
    counter = getattr(os, 'process_cpu_count', os.cpu_count)
    return max(1, counter() or 1)


def default_parallel_mode() -> ParallelMode:
    """Choisit ``fork`` sur les systèmes qui le permettent, sinon des threads.

    ``SIRIL_PARALLEL_MODE`` (fork, thread, serial) force le mode, par exemple
    pour comparer les durées ou isoler un défaut.
    """
    requested = os.environ.get('SIRIL_PARALLEL_MODE')
    if requested in ('fork', 'thread', 'serial'):
        return requested  # type: ignore[return-value]
    if requested:
        raise ValueError(f'SIRIL_PARALLEL_MODE inconnu : {requested}')
    return 'fork' if 'fork' in multiprocessing.get_all_start_methods() else 'thread'


def thread_mode() -> ParallelMode:
    """Mode des calculs qui partagent GPU, Siril ou objets en mémoire.

    Ces calculs restent dans le processus : threads, sauf si
    ``SIRIL_PARALLEL_MODE=serial`` demande l'exécution en série.
    """
    return 'serial' if os.environ.get('SIRIL_PARALLEL_MODE') == 'serial' else 'thread'


def ordered_map(
    function: Callable[..., Result], arguments: Iterable[tuple[Any, ...]], *,
    workers: int | None = None, mode: ParallelMode | None = None,
) -> list[Result]:
    """Applique ``function`` à chaque tuple d'arguments, résultats dans l'ordre.

    Parameters
    ----------
    function : callable
        Calcul sans effet de bord sur l'état de l'appelant. En mode ``fork``,
        il peut s'agir d'une fermeture : elle est héritée, pas sérialisée.
    arguments : iterable of tuple
        Arguments positionnels de chaque appel ; sérialisés en mode ``fork``.
    workers : int, optional
        Nombre maximal de processeurs ; ``CpuConfig.get_limit()`` par défaut.
        Il est toujours borné par ``available_cpu_count()`` et par le nombre
        de tâches.
    mode : {'fork', 'thread', 'serial'}, optional
        Mode d'exécution ; ``default_parallel_mode()`` par défaut.

    Returns
    -------
    list
        Un résultat par tuple, dans l'ordre d'entrée. Une seule tâche, un seul
        processeur ou le mode ``serial`` exécutent en série dans l'appelant.

    Raises
    ------
    Exception
        La première exception levée par une tâche, dans l'ordre d'entrée.
    """
    tasks = list(arguments)
    limit = CpuConfig.get_limit() if workers is None else workers
    if limit < 1:
        raise ValueError('Le nombre de processeurs doit être positif')
    # Jamais plus de tâches simultanées que de processeurs utilisables.
    count = min(limit, available_cpu_count(), len(tasks))
    mode = default_parallel_mode() if mode is None else mode
    if count <= 1 or mode == 'serial':
        return [function(*task) for task in tasks]
    if mode == 'thread':
        with ThreadPoolExecutor(max_workers=count) as pool:
            return list(pool.map(lambda task: function(*task), tasks))
    if mode != 'fork':
        raise ValueError(f'Mode parallèle inconnu : {mode}')
    # Des lots de quelques tâches amortissent la sérialisation sans
    # déséquilibrer les processeurs quand les durées varient.
    chunk = max(1, len(tasks) // (count * 4))
    with warnings.catch_warnings():
        # Python signale fork dans un processus à threads : les enfants ne
        # touchent qu'à numpy et à leurs arguments, pas aux verrous des threads.
        warnings.filterwarnings('ignore', category=DeprecationWarning,
                                message='.*use of fork\\(\\) may lead to deadlocks.*')
        with ProcessPoolExecutor(
            max_workers=count, mp_context=multiprocessing.get_context('fork'),
            initializer=_install_worker, initargs=(function,),
        ) as pool:
            return list(pool.map(_call_worker, tasks, chunksize=chunk))
