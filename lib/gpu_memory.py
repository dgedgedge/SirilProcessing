"""Rend au pilote la mémoire GPU que les réserves internes gardent inutilisée.

PyTorch et CuPy conservent les blocs libérés dans leur propre réserve pour
les réutiliser ; le pilote CUDA les compte alors comme occupés. Dans un même
processus, la réserve d'une étape (déconvolution PyTorch, rendu CuPy) réduit
ainsi la mémoire libre vue par le précontrôle de l'étape suivante, qui peut
choisir le CPU à tort. Voir docs/scripts/postProcess/compute-backend.md,
section « Réserves GPU rendues au pilote ».

Seuls les blocs inutilisés sont rendus : un tableau encore référencé reste
alloué. Les bibliothèques non chargées ne sont pas importées, et aucun
contexte CUDA n'est créé pour mesurer.
"""
from __future__ import annotations

import gc
import logging
import sys

from lib.type_defs import JSONReport

LOGGER = logging.getLogger(__name__)


def _cuda_meter(torch_cuda: bool) -> str | None:
    """Choisit la bibliothèque qui mesure, sans créer de contexte CUDA.

    Parameters
    ----------
    torch_cuda : bool
        Vrai si PyTorch a déjà initialisé CUDA dans ce processus.

    Returns
    -------
    str or None
        ``'torch'``, ``'cupy'`` (réserve CuPy déjà utilisée, donc contexte
        existant) ou None si aucune bibliothèque chargée n'a de contexte.
    """
    if torch_cuda:
        return 'torch'
    cupy = sys.modules.get('cupy')
    if cupy is not None and cupy.get_default_memory_pool().total_bytes() > 0:
        return 'cupy'
    return None


def _free_bytes(meter: str) -> int:
    """Lit la mémoire libre du périphérique CUDA courant selon le pilote."""
    if meter == 'torch':
        return int(sys.modules['torch'].cuda.mem_get_info()[0])
    return int(sys.modules['cupy'].cuda.runtime.memGetInfo()[0])


def release_accelerator_memory(stage: str, *, collect: bool = True) -> JSONReport:
    """Vide les réserves PyTorch et CuPy inutilisées et journalise l'effet.

    Le ramasse-miettes s'exécute d'abord, pour libérer les tableaux GPU que
    retiennent encore des cycles de références (cadres d'exception, rapports
    intermédiaires). Puis ``torch.cuda.empty_cache`` (et
    ``torch.mps.empty_cache`` sur MPS) et ``free_all_blocks`` des réserves
    CuPy rendent les blocs libres au pilote.

    Parameters
    ----------
    stage : str
        Étape ou moteur qui demande la libération, pour le journal.
    collect : bool
        Lance d'abord le ramasse-miettes (environ 50 ms sur un gros tas
        Python). ``False`` vide seulement les réserves : les précontrôles
        répétés d'une même étape ne le lancent que si la mémoire manque.

    Returns
    -------
    JSONReport
        ``stage``, ``released`` (bibliothèques vidées) et, si un contexte
        CUDA existait, ``free_before_bytes`` et ``free_after_bytes``.

    Raises
    ------
    RuntimeError
        Les erreurs CUDA remontent : un contexte défaillant ne doit pas être
        masqué par un précontrôle apparemment réussi.

    Examples
    --------
    >>> release_accelerator_memory('Déconvolution')['stage']
    'Déconvolution'
    """
    torch = sys.modules.get('torch')
    torch_cuda = torch is not None and torch.cuda.is_initialized()
    torch_mps = (torch is not None and not torch_cuda and torch.backends.mps.is_available()
                 and torch.mps.driver_allocated_memory() > 0)
    cupy = sys.modules.get('cupy')
    meter = _cuda_meter(torch_cuda)
    before = _free_bytes(meter) if meter else None
    if collect:
        gc.collect()
    released = []
    if torch_cuda:
        torch.cuda.empty_cache()
        released.append('torch-cuda')
    if torch_mps:
        torch.mps.empty_cache()
        released.append('torch-mps')
    if cupy is not None:
        cupy.get_default_memory_pool().free_all_blocks()
        cupy.get_default_pinned_memory_pool().free_all_blocks()
        released.append('cupy')
    report: JSONReport = {'stage': stage, 'released': released}
    if meter:
        after = _free_bytes(meter)
        report.update(free_before_bytes=before, free_after_bytes=after)
        LOGGER.info('%s : réserves GPU vidées (%s) ; mémoire libre %.2f → %.2f Go',
                    stage, ', '.join(released), before / 1e9, after / 1e9)
    return report
