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

``process_map`` répartit au contraire de nombreuses petites tâches répétées
(ajustements stellaires de chaque candidat) sur un pool persistant de
processus ``spawn``, créé au premier appel et gardé jusqu'à la fin du
programme : processus neufs, sans état hérité (GPU, verrous de threads),
comme sur macOS. Leur nombre suit les processeurs et, si l'appelant donne
la mémoire d'un processus, la RAM disponible (``memory_workers``). Chaque
processus limite à un fil OpenMP/BLAS (``WORKER_THREAD_VARIABLES``). La fonction doit être définie au niveau d'un module
importable (pas dans le script principal) ; fonction et arguments sont
sérialisés. Le script principal est masqué pendant le lancement des
processus : un enfant ``spawn`` ne l'importe pas, et ne relance donc pas
le traitement d'un script sans garde ``if __name__ == '__main__'``.

Le nombre de processus suit ``CpuConfig.get_limit()`` (N - 1 par défaut) et
ne dépasse jamais le nombre de processeurs utilisables.
"""

from __future__ import annotations

import multiprocessing
import os
import sys
import threading
import warnings
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from concurrent.futures.process import BrokenProcessPool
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


# Part de la RAM disponible que les processus de process_map peuvent occuper.
PROCESS_MEMORY_FRACTION = 0.5

# Pool persistant de process_map : (nombre de processus, pool), créé au premier
# appel ; remplacé s'il est cassé ou si le nombre de processus change.
_spawn_pool: tuple[int, ProcessPoolExecutor] | None = None
_spawn_lock = threading.Lock()

# Fils des bibliothèques de calcul (OpenMP, OpenBLAS, MKL, Accelerate) dans
# chaque processus de process_map : un seul, les processus se partagent déjà
# les cœurs. Sinon chacun lance ses fils OpenBLAS et ils se disputent les
# processeurs (ajustements stellaires 1,8 fois plus lents sur 12 cœurs).
WORKER_THREAD_VARIABLES = (
    'OMP_NUM_THREADS', 'OPENBLAS_NUM_THREADS', 'MKL_NUM_THREADS',
    'VECLIB_MAXIMUM_THREADS', 'NUMEXPR_NUM_THREADS',
)


def _single_threaded_worker() -> None:
    """Initialise un processus du pool : un fil par bibliothèque de calcul.

    Exécuté avant la première tâche, donc avant le chargement de NumPy et
    SciPy dans ce processus (ce module ne les importe pas) : elles lisent
    ces variables à leur chargement.
    """
    for name in WORKER_THREAD_VARIABLES:
        os.environ[name] = '1'


def _apply(function: Callable[..., Any], arguments: tuple[Any, ...]) -> Any:
    """Applique dans l'enfant une fonction de module à ses arguments."""
    return function(*arguments)


@contextmanager
def _main_hidden() -> Iterator[None]:
    """Masque le script principal aux enfants spawn lancés dans ce contexte.

    multiprocessing.spawn transmet ``__main__.__spec__`` (module lancé par
    ``-m``) ou ``__main__.__file__`` (script) à chaque enfant, qui l'importe
    de nouveau sous le nom ``__mp_main__`` : un script sans garde y
    relancerait son traitement. Sans l'un ni l'autre, l'enfant ne l'importe
    pas. Appelé sous ``_spawn_lock``.
    """
    main = sys.modules.get('__main__')
    if main is None:
        yield
        return
    saved = {name: main.__dict__[name] for name in ('__file__', '__spec__')
             if name in main.__dict__}
    main.__dict__.pop('__file__', None)
    main.__spec__ = None
    try:
        yield
    finally:
        main.__dict__.pop('__spec__', None)
        main.__dict__.update(saved)


def _process_pool(count: int) -> ProcessPoolExecutor:
    """Pool spawn persistant de ``count`` processus ; appelé sous ``_spawn_lock``."""
    global _spawn_pool
    if _spawn_pool is not None and _spawn_pool[0] != count:
        _spawn_pool[1].shutdown(wait=False, cancel_futures=True)
        _spawn_pool = None
    if _spawn_pool is None:
        _spawn_pool = (count, ProcessPoolExecutor(
            max_workers=count, mp_context=multiprocessing.get_context('spawn'),
            initializer=_single_threaded_worker))
    return _spawn_pool[1]


def _discard_pool(pool: ProcessPoolExecutor) -> None:
    """Oublie un pool cassé, sous ``_spawn_lock`` ; le prochain appel en crée un neuf."""
    global _spawn_pool
    if _spawn_pool is not None and _spawn_pool[1] is pool:
        _spawn_pool = None
    pool.shutdown(wait=False, cancel_futures=True)


def memory_workers(worker_bytes: int) -> int:
    """Processus de ``worker_bytes`` octets que la RAM disponible permet.

    PROCESS_MEMORY_FRACTION de la RAM disponible (lib.host_memory), à
    laquelle s'ajoute celle des processus déjà lancés du pool : sans cela,
    le pool se réduirait à chaque appel et serait relancé sans cesse. Une
    RAM inconnue (0) ne permet aucun processus.
    """
    from lib.host_memory import memory_resources

    if worker_bytes <= 0:
        raise ValueError('Mémoire par processus positive requise')
    pool = _spawn_pool
    available = memory_resources()['available_memory_bytes']
    if pool is not None:
        available += pool[0] * worker_bytes
    return int(PROCESS_MEMORY_FRACTION * available // worker_bytes)


def process_map(
    function: Callable[..., Result], arguments: Iterable[tuple[Any, ...]], *,
    workers: int | None = None, minimum_tasks: int = 1, worker_bytes: int | None = None,
) -> list[Result]:
    """Applique une fonction de module à chaque tuple d'arguments dans le pool spawn.

    Parameters
    ----------
    function : callable
        Fonction pure définie au niveau d'un module (sérialisée par référence).
    arguments : iterable of tuple
        Arguments positionnels de chaque appel, sérialisés.
    workers : int, optional
        Nombre maximal de processus ; ``CpuConfig.get_limit()`` par défaut,
        borné par ``available_cpu_count()``.
    minimum_tasks : int
        En dessous de ce nombre de tâches, exécution en série dans l'appelant :
        le transfert coûterait plus que le calcul.
    worker_bytes : int, optional
        Mémoire résidente estimée d'un processus : le nombre de processus est
        aussi borné par memory_workers(worker_bytes).

    Returns
    -------
    list
        Un résultat par tuple, dans l'ordre d'entrée, identique à l'exécution
        en série. ``SIRIL_PARALLEL_MODE`` ``serial`` ou ``thread`` (des
        threads n'accélèrent pas ces calculs tenus par le GIL), un seul
        processus ou trop peu de tâches exécutent en série.

    Raises
    ------
    Exception
        La première exception levée par une tâche, dans l'ordre d'entrée.
        Un processus disparu (``BrokenProcessPool``, une RuntimeError) fait
        recréer le pool à l'appel suivant.
    """
    tasks = list(arguments)
    limit = CpuConfig.get_limit() if workers is None else workers
    if limit < 1:
        raise ValueError('Le nombre de processeurs doit être positif')
    count = min(limit, available_cpu_count())
    default_parallel_mode()  # valide SIRIL_PARALLEL_MODE
    # Seul un choix explicite désactive le pool : spawn existe partout.
    mode = os.environ.get('SIRIL_PARALLEL_MODE')
    serial = len(tasks) < max(2, minimum_tasks) or mode in ('serial', 'thread')
    if worker_bytes is not None and count > 1 and not serial:
        count = min(count, memory_workers(worker_bytes))
    if count <= 1 or serial:
        return [function(*task) for task in tasks]
    # Deux lots par processus : peu de sérialisations, équilibrage suffisant.
    chunk = max(1, len(tasks) // (2 * count))
    # Les processus sont lancés à la demande pendant map : script principal
    # masqué jusqu'à la fin ; un seul map à la fois sur le pool partagé.
    with _spawn_lock, _main_hidden():
        pool = _process_pool(count)
        try:
            return list(pool.map(_apply, [function] * len(tasks), tasks, chunksize=chunk))
        except BrokenProcessPool:
            _discard_pool(pool)
            raise
