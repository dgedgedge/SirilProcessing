"""Calculs PyTorch partagés CUDA/MPS : précontrôle, filtres et statistiques.

La référence CPU reste NumPy/SciPy. Les conventions de bord et de médiane
reproduisent SciPy/NumPy ; aucune reprise CPU n'a lieu après le précontrôle.
Voir docs/scripts/postProcess/torch-compute.md.
"""
from __future__ import annotations

import builtins
import importlib
import logging
import threading
from contextlib import contextmanager, nullcontext
from typing import TYPE_CHECKING
from types import ModuleType
from collections.abc import Iterator, Sequence

import numpy as np

from lib.compute_config import ComputeConfig
from lib.gpu_memory import release_accelerator_memory
from lib.type_defs import JSONReport

if TYPE_CHECKING:
    import torch


# torch.histc compte en float32 : exact jusqu'à 2**24 valeurs par appel.
HISTC_EXACT_COUNT = 1 << 24

# torch.backends.cudnn.flags modifie un réglage global au processus : en sortant
# du contexte, un fil rétablirait TF32 pendant la convolution d'un autre. Les
# convolutions déterministes sont donc sérialisées.
_CUDNN_FLAGS_LOCK = threading.RLock()


@contextmanager
def _deterministic_cudnn(torch: ModuleType) -> Iterator[None]:
    """Contexte cuDNN déterministe sans TF32, exclusif entre fils."""
    with _CUDNN_FLAGS_LOCK, torch.backends.cudnn.flags(
            enabled=True, benchmark=False, deterministic=True, allow_tf32=False):
        yield


def numpy_dtype(dtype: object) -> np.dtype:
    """Type NumPy équivalent d'un type NumPy ou PyTorch, sans importer torch."""
    name = str(dtype)
    return np.dtype(name.removeprefix('torch.') if name.startswith('torch.') else dtype)


class TorchComputeBackend:
    """Choisit CUDA, MPS ou CPU avant traitement et conserve les opérations GPU."""

    def __init__(self, requested: str, required_bytes: int = 0, *, engine: str = "PyTorch",
                 requires_float64: bool = False, announce: bool = True) -> None:
        """Contrôle disponibilité, précision, mémoire et opérations avant calcul.

        auto privilégie CUDA puis MPS, sinon SciPy CPU. Une demande explicite
        cuda/mps indisponible échoue. MPS float64 choisit CPU en auto, sans
        conversion silencieuse ; mps forcé exige des données float32.
        announce=False tait le choix dans le journal (moteurs CPU internes) ;
        un avertissement de repli CPU reste toujours émis. Les
        blocs que les réserves PyTorch et CuPy gardent inutilisés sont rendus
        au pilote avant la mesure de mémoire libre (lib/gpu_memory.py).
        """
        if requested not in ('auto', 'cpu', 'cuda', 'mps'):
            raise ValueError('Backend PyTorch attendu : auto, cpu, cuda ou mps')
        if not isinstance(required_bytes, int) or required_bytes < 0:
            raise ValueError('Estimation mémoire invalide')
        self.requested, self.required_bytes = requested, required_bytes
        self.name, self.reason = 'cpu', 'CPU explicitly requested'
        self.torch = None
        self.device = None
        self.device_info: JSONReport = {}
        self._kernels: dict[tuple[float, torch.dtype], torch.Tensor] = {}
        if requested != 'cpu':
            try:
                self.torch = importlib.import_module('torch')
                self.name = self._select_device(requested)
                if self.name == 'cpu':
                    raise RuntimeError('CUDA et MPS indisponibles dans PyTorch')
                if self.name == 'mps' and requires_float64:
                    raise RuntimeError('MPS ne prend pas en charge float64 ; précision conservée sur CPU')
                self.device = self.torch.device(self.name)
                # Réserves des étapes précédentes : rendues avant la mesure. Le
                # ramasse-miettes (cycles retenant des tableaux GPU), coûteux à
                # chaque candidat, n'est lancé que si la mémoire manque.
                release_accelerator_memory(engine, collect=False)
                try:
                    self._check_memory()
                except RuntimeError:
                    release_accelerator_memory(engine)
                    self._check_memory()
                with self.torch.inference_mode():
                    self._preflight()
                self.reason = f'PyTorch {self.name} preflight succeeded'
            except (ImportError, OSError, RuntimeError) as error:
                if requested != 'auto':
                    raise RuntimeError(f'Filtres PyTorch {requested} indisponibles : {error}') from error
                self.name, self.device = 'cpu', None
                self.reason = f'CPU choisi avant calcul : {error}'
                self.device_info = {}
                self._kernels.clear()
                ComputeConfig.warn_cpu_fallback(engine, str(error))
        if announce:
            logging.getLogger(__name__).info('%s : backend %s (%s)', engine, self.name, self.reason)

    def _preflight(self) -> None:
        """Vérifie filtres, médianes paires et percentiles avant les grandes images."""
        probe = self.torch.ones((2, 1, 5, 7), dtype=self.torch.float32, device=self.device)
        result = self._torch_gaussian(probe, 2.)
        median = self._torch_median(result[result > 0])
        values = self.xp.asarray(np.array([1., 4., 2., 3.], dtype='f4'))
        quantiles = self.xp.percentile(values, [25., 50., 75.])
        valid = (bool(self.torch.isfinite(result).all().item()) and abs(median-1) <= 1e-5
                 and abs(self.xp.median(values).item()-2.5) < 1e-6
                 and bool((abs(quantiles-self.xp.asarray(np.array([1.75, 2.5, 3.25], dtype='f4'))) < 1e-6).all().item()))
        if not valid:
            raise RuntimeError('Contrôle initial des opérations PyTorch incorrect')

    def _select_device(self, requested: str) -> str:
        """Résout CUDA puis MPS sans charger les poids des moteurs de restauration."""
        cuda = self.torch.cuda.is_available()
        mps = self.torch.backends.mps.is_available()
        if requested == 'auto':
            return 'cuda' if cuda else 'mps' if mps else 'cpu'
        if not (cuda if requested == 'cuda' else mps):
            raise RuntimeError(f'{requested.upper()} indisponible dans PyTorch')
        return requested

    def _check_memory(self) -> None:
        """Compare l'estimation d'une fenêtre à 80 % de la mémoire disponible."""
        self.device_info = {'torch_version': str(self.torch.__version__)}
        if self.name == 'cuda':
            free, total = self.torch.cuda.mem_get_info(self.device)
            self.device_info.update(free_bytes=int(free), total_bytes=int(total))
        else:
            maximum = self.torch.mps.recommended_max_memory()
            allocated = self.torch.mps.driver_allocated_memory()
            free = max(0, maximum - allocated)
            self.device_info.update(recommended_bytes=int(maximum), driver_allocated_bytes=int(allocated))
        if self.required_bytes > .8 * free:
            raise RuntimeError(f'Mémoire {self.name} insuffisante : {free} octets disponibles')

    def _torch_gaussian(self, tensor: torch.Tensor, scale: float) -> torch.Tensor:
        """Convolution séparable, reflect demi-échantillon et troncature 4 sigma.

        Le repliement modulo 2*n inclut les pixels de bord et fonctionne même
        pour une marge plus grande que la fenêtre ou un axe de longueur un.
        Chaque passe conserve le type de sortie comme SciPy. TF32 est désactivé
        dans un contexte cuDNN temporaire, restauré même en cas d'exception.
        """
        torch = self.torch
        key = (float(scale), tensor.dtype)
        if key not in self._kernels:
            radius = int(4 * float(scale) + .5)
            x = np.arange(-radius, radius + 1)
            kernel = np.exp(-.5 / float(scale)**2 * x**2)
            kernel /= kernel.sum()
            self._kernels[key] = torch.as_tensor(kernel, dtype=tensor.dtype, device=tensor.device)
        kernel = self._kernels[key]
        radius = kernel.numel() // 2
        context = _deterministic_cudnn(torch) if tensor.device.type == 'cuda' else nullcontext()
        with context:
            for axis in (2, 3):
                length = tensor.shape[axis]
                indices = torch.arange(-radius, length+radius, device=tensor.device)
                indices = indices.remainder(2*length)
                indices = torch.where(indices < length, indices, 2*length-1-indices)
                padded = tensor.index_select(axis, indices)
                weight = kernel.reshape(1, 1, -1, 1) if axis == 2 else kernel.reshape(1, 1, 1, -1)
                tensor = torch.nn.functional.conv2d(padded, weight)
        return tensor

    def plane_gaussian(self, plane: np.ndarray, scale: float, exact: bool | None = None) -> np.ndarray:
        """Flou gaussien d'un plan NumPy, au plus près de scipy.ndimage.gaussian_filter.

        Même noyau (troncature 4 σ), même bord reflect. Voie exacte (CUDA, par
        défaut) : chaque passe accumule en float64 puis arrondit au type
        d'entrée, comme les tampons double de SciPy et sa sortie intermédiaire
        du type de l'entrée ; le résultat est identique au bit près. MPS n'a
        pas de float64 : accumulation float32 (_torch_gaussian), écart relatif
        de l'ordre de 1e-6 ; ``exact=False`` force cette voie, pour la mesurer
        sur CUDA. Plan 2D float32 ou float64 (float64 exige la voie exacte) ;
        tout autre type, ou le CPU, passe par SciPy. Rend le type d'entrée.
        """
        if self.name == 'cpu' or plane.ndim != 2 or plane.dtype not in (np.float32, np.float64):
            from scipy.ndimage import gaussian_filter
            return gaussian_filter(plane, scale)
        torch = self.torch
        if exact is None:
            exact = self.name == 'cuda'
        if exact and self.name == 'mps':
            raise RuntimeError('MPS ne prend pas en charge float64 : flou exact impossible')
        if not exact and plane.dtype != np.float32:
            raise ValueError('Flou float32 : plan float32 requis')
        output = torch.float32 if plane.dtype == np.float32 else torch.float64
        with torch.inference_mode():
            tensor = torch.as_tensor(np.ascontiguousarray(plane), device=self.device)[None, None]
            if not exact:
                return self._torch_gaussian(tensor, scale)[0, 0].cpu().numpy()
            key = (float(scale), torch.float64)
            if key not in self._kernels:
                radius = int(4 * float(scale) + .5)
                x = np.arange(-radius, radius + 1)
                kernel = np.exp(-.5 / float(scale)**2 * x**2)
                kernel /= kernel.sum()
                self._kernels[key] = torch.as_tensor(kernel, dtype=torch.float64, device=self.device)
            kernel = self._kernels[key]
            radius = kernel.numel() // 2
            # Algorithmes cuDNN déterministes : même ordre d'accumulation à chaque appel.
            with _deterministic_cudnn(torch):
                for axis in (2, 3):
                    length = tensor.shape[axis]
                    indices = torch.arange(-radius, length + radius, device=self.device)
                    indices = indices.remainder(2 * length)
                    indices = torch.where(indices < length, indices, 2 * length - 1 - indices)
                    padded = tensor.index_select(axis, indices).to(torch.float64)
                    weight = kernel.reshape(1, 1, -1, 1) if axis == 2 else kernel.reshape(1, 1, 1, -1)
                    tensor = torch.nn.functional.conv2d(padded, weight).to(output)
                    del padded
            return tensor[0, 0].cpu().numpy()

    # Mémoire visée par tranche du filtre médian (fenêtres dépliées et tri).
    MEDIAN_CHUNK_BYTES = 256 << 20

    def median_filter(self, planes: np.ndarray, size: int, mode: str = 'reflect') -> np.ndarray:
        """Filtre médian carré identique, au bit près, à scipy.ndimage.median_filter.

        ``planes`` : un plan 2D ou une pile (plans, hauteur, largeur) filtrée
        plan par plan. Taille impaire, bords reflect (demi-échantillon) ou
        nearest. La médiane d'un nombre impair de valeurs est une valeur du
        plan, prise par tri : aucun arrondi, donc exact aussi en float32 sur
        MPS. Les fenêtres sont dépliées par tranches de lignes
        (MEDIAN_CHUNK_BYTES). CPU, taille paire, autre bord, type non flottant,
        valeur non finie ou float64 sur MPS : SciPy.
        """
        from scipy.ndimage import median_filter

        single = planes.ndim == 2
        stack = planes[None] if single else planes
        if (self.name == 'cpu' or size % 2 == 0 or mode not in ('reflect', 'nearest')
                or stack.dtype not in (np.float32, np.float64)
                or (self.name == 'mps' and stack.dtype == np.float64)
                or not np.isfinite(stack).all()):
            result = np.stack([median_filter(plane, size=size, mode=mode) for plane in stack])
            return result[0] if single else result
        torch = self.torch
        radius = size // 2
        count, height, width = stack.shape

        def indices(length: int) -> torch.Tensor:
            """Indices étendus de la marge, selon le bord de SciPy."""
            positions = torch.arange(-radius, length + radius, device=self.device)
            if mode == 'nearest':
                return positions.clamp(0, length - 1)
            positions = positions.remainder(2 * length)
            return torch.where(positions < length, positions, 2 * length - 1 - positions)

        with torch.inference_mode():
            # Plan en lecture seule (référence scellée) : copié, PyTorch exige un tableau modifiable.
            host = np.ascontiguousarray(stack) if stack.flags.writeable else np.array(stack, order='C')
            tensor = torch.as_tensor(host, device=self.device)
            padded = tensor.index_select(1, indices(height)).index_select(2, indices(width))
            # Tri : valeurs et indices int64 de chaque fenêtre dépliée.
            per_row = max(1, count * width * size * size * (2 * stack.itemsize + 8))
            rows = max(1, self.MEDIAN_CHUNK_BYTES // per_row)
            output = torch.empty_like(tensor)
            middle = size * size // 2
            for start in range(0, height, rows):
                stop = min(height, start + rows)
                windows = padded[:, start:stop + 2 * radius].unfold(1, size, 1).unfold(2, size, 1)
                windows = windows.reshape(count, stop - start, width, size * size)
                output[:, start:stop] = windows.sort(dim=-1).values[..., middle]
            result = output.cpu().numpy()
        return result[0] if single else result

    def _torch_median(self, values: torch.Tensor) -> float:
        """Reproduit NumPy pour un effectif pair, impair ou contenant NaN."""
        ordered = values.sort().values
        count = ordered.numel()
        middle = (ordered[count//2] if count % 2 else
                  (ordered[count//2-1] + ordered[count//2]) / 2)
        result = self.torch.where(self.torch.isnan(values).any(),
                                  self.torch.full_like(middle, float('nan')), middle)
        return float(result.item())


    def numpy(self, array: np.ndarray | torch.Tensor) -> np.ndarray:
        """Transfère explicitement un résultat GPU vers NumPy, sans conversion de précision."""
        return array.detach().cpu().numpy() if self.name != 'cpu' else np.asarray(array)

    @property
    def xp(self) -> TorchArrayAPI | ModuleType:
        """Expose les seules opérations communes requises par le bruit et la couleur."""
        if self.name == 'cpu':
            return np
        if not hasattr(self, '_array_api'):
            self._array_api = TorchArrayAPI(self)
        return self._array_api

    def gaussian(self, image: torch.Tensor, scale: float) -> torch.Tensor:
        """Filtre indépendamment les plans d'une image (plans, hauteur, largeur)."""
        return self._torch_gaussian(image[:, None], scale)[:, 0]

    def report(self) -> JSONReport:
        """Décrit la sélection de moteur et l'estimation mémoire avant calcul."""
        return dict(name=self.name, requested=self.requested, reason=self.reason,
                    implementation='pytorch' if self.name != 'cpu' else 'numpy/scipy',
                    required_bytes=self.required_bytes, device=self.device_info)


class TorchArrayAPI:
    """Sous-ensemble explicite NumPy utilisé par les deux formules partagées.

    Les réductions retournent des tenseurs, les médianes paires sont moyennées
    et les percentiles sont interpolés sans la limite de taille torch.quantile.
    Aucun appel inconnu n'est redirigé implicitement vers NumPy.
    """

    def __init__(self, backend: TorchComputeBackend) -> None:
        """Lie les opérations au périphérique déjà contrôlé, sans état global."""
        self.backend, self.torch = backend, backend.torch
        self.float32, self.float64 = self.torch.float32, self.torch.float64
        self.nan, self.inf = float('nan'), float('inf')
        self.abs, self.sqrt = self.torch.abs, self.torch.sqrt
        self.isfinite, self.any = self.torch.isfinite, self.torch.any
        self.count_nonzero, self.clip = self.torch.count_nonzero, self.torch.clamp
        self.stack, self.where = self.torch.stack, self.torch.where
        self.int64 = self.torch.int64
        self.exp, self.log1p, self.expm1 = self.torch.exp, self.torch.log1p, self.torch.expm1
        # Les GPU Apple n'ont pas de float64 : les calculs qui le demandent
        # (courbe GHS) choisissent alors float32, explicitement.
        self.single_precision = backend.name == 'mps'

    @staticmethod
    def size(values: torch.Tensor) -> int:
        """Nombre d'éléments, comme numpy.size (Tensor.size est une méthode)."""
        return values.numel()

    @staticmethod
    def copy(values: torch.Tensor) -> torch.Tensor:
        """Copie indépendante, comme numpy.copy."""
        return values.clone()

    def asnumpy(self, values: torch.Tensor) -> np.ndarray:
        """Rapatrie un tenseur vers NumPy, comme cupy.asnumpy."""
        return self.backend.numpy(values)

    def empty(self, shape: tuple[int, ...], dtype: torch.dtype) -> torch.Tensor:
        """Alloue un tableau non initialisé sur le périphérique actif."""
        return self.torch.empty(shape, dtype=dtype, device=self.backend.device)

    def arange(self, stop: int) -> torch.Tensor:
        """Entiers 0..stop-1 sur le périphérique actif."""
        return self.torch.arange(stop, device=self.backend.device)

    def linspace(self, start: float, stop: float, num: int,
                 dtype: torch.dtype | None = None) -> torch.Tensor:
        """Suit numpy.linspace, y compris la troncature vers un type entier."""
        target = None if dtype is None else numpy_dtype(dtype)
        return self.asarray(np.linspace(start, stop, num, dtype=target))

    def nonzero(self, values: torch.Tensor) -> tuple[torch.Tensor, ...]:
        """Indices des éléments non nuls, un tableau par axe comme NumPy."""
        return tuple(self.torch.nonzero(values, as_tuple=True))

    def sort(self, values: torch.Tensor, axis: int = -1) -> torch.Tensor:
        """Valeurs triées seules, sans les indices de Tensor.sort."""
        return self.torch.sort(values, dim=axis).values

    def argsort(self, values: torch.Tensor, axis: int = -1) -> torch.Tensor:
        """Tri stable : l'ordre des égalités ne dépend pas du périphérique."""
        return self.torch.argsort(values, dim=axis, stable=True)

    def cumsum(self, values: torch.Tensor, axis: int | None = None) -> torch.Tensor:
        """Somme cumulée ; sans axe, sur le tableau aplati comme NumPy."""
        return self.torch.cumsum(values.reshape(-1) if axis is None else values,
                                 dim=0 if axis is None else axis)

    def searchsorted(self, ordered: torch.Tensor, value: torch.Tensor | float,
                     side: str = 'left') -> torch.Tensor:
        """Position d'insertion dans un tableau trié, comme numpy.searchsorted.

        Un seuil scalaire est comparé sans conversion au type du tableau : une
        conversion vers un entier tronquerait un seuil décimal.
        """
        if side not in ('left', 'right'):
            raise ValueError('side doit être left ou right')
        if isinstance(value, (int, float)):
            below = ordered <= value if side == 'right' else ordered < value
            return self.torch.count_nonzero(below)
        return self.torch.searchsorted(ordered, value, right=side == 'right')

    def histogram(self, values: torch.Tensor, bins: int, range: tuple[float, float],
                  weights: torch.Tensor | None = None) -> tuple[torch.Tensor, torch.Tensor]:
        """Reproduit numpy.histogram à classes régulières, bornes comprises.

        Les bornes sont celles de NumPy, au type des valeurs ; une valeur égale
        à une borne intérieure va dans la classe de droite, la borne finale
        appartient à la dernière classe et les valeurs hors domaine sont
        ignorées. Sans poids, les effectifs sont des entiers int64.
        """
        low, high = float(range[0]), float(range[1])
        edges = self.asarray(np.linspace(low, high, bins+1,
                                         dtype=np.result_type(numpy_dtype(values.dtype), np.float32)))
        flat = values.reshape(-1)
        if (weights is None and (low, high) == (0., 1.) and bins & (bins-1) == 0
                and flat.device.type == 'cuda' and flat.is_floating_point()):
            # Sur [0,1] avec 2**k classes, x*2**k est exact : torch.histc place
            # chaque valeur dans la classe de NumPy, vingt fois plus vite. Ses
            # effectifs flottants restent exacts jusqu'à 2**24 : tranches bornées.
            counts = self.torch.zeros(bins, dtype=self.torch.int64, device=flat.device)
            for start in builtins.range(0, flat.numel(), HISTC_EXACT_COUNT):
                part = flat[start:start+HISTC_EXACT_COUNT]
                counts += self.torch.histc(part, bins, 0, 1).to(self.torch.int64)
            return counts, edges
        inside = (flat >= edges[0]) & (flat <= edges[-1])
        selected = flat[inside]
        indices = self.torch.bucketize(selected.to(edges.dtype), edges[1:-1], right=True)
        if weights is None:
            counts = self.torch.bincount(indices, minlength=bins)
        else:
            mass = weights.reshape(-1)[inside]
            counts = self.torch.bincount(indices, weights=mass, minlength=bins)
        return counts, edges

    def interp(self, positions: torch.Tensor, grid: torch.Tensor,
               table: torch.Tensor) -> torch.Tensor:
        """Interpolation linéaire de numpy.interp, constantes hors de la grille."""
        count = grid.numel()
        right = self.torch.searchsorted(grid, positions.contiguous(), right=True).clamp(1, count-1)
        x0, x1 = grid[right-1], grid[right]
        y0, y1 = table[right-1], table[right]
        result = y0 + (positions - x0) * ((y1 - y0) / (x1 - x0))
        result = self.torch.where(positions < grid[0], table[0], result)
        return self.torch.where(positions > grid[-1], table[-1], result)

    def asarray(self, values: np.ndarray | torch.Tensor | Sequence[float] | float,
                dtype: torch.dtype | type | None = None) -> torch.Tensor:
        """Copie les entrées NumPy vers le GPU ; les conversions restent explicites.

        Seule exception : sur MPS, un tableau float64 sans type demandé devient
        float32, seule précision flottante des GPU Apple (single_precision).
        """
        if dtype is bool:
            dtype = self.torch.bool
        if (dtype is None and self.single_precision
                and getattr(values, 'dtype', None) in (np.float64, self.torch.float64)):
            dtype = self.torch.float32
        if isinstance(values, self.torch.Tensor):
            return values.to(device=self.backend.device, dtype=dtype)
        return self.torch.as_tensor(np.array(values, copy=True), dtype=dtype, device=self.backend.device)

    def indices(self, shape: tuple[int, int], dtype: torch.dtype) -> torch.Tensor:
        """Construit les deux grilles de coordonnées sur le périphérique actif."""
        axes = [self.torch.arange(length, dtype=dtype, device=self.backend.device) for length in shape]
        return self.torch.stack(self.torch.meshgrid(*axes, indexing='ij'))

    def maximum(self, first: torch.Tensor | float, second: torch.Tensor | float) -> torch.Tensor:
        """Compare un tableau et un scalaire, dans un ordre quelconque, sur le GPU.

        Un scalaire passe par clamp_min, sans copie vers le GPU : une copie
        synchrone attendrait toute la file de calcul à chaque appel. Un NaN
        du tableau reste NaN, comme avec NumPy.
        """
        if not isinstance(first, self.torch.Tensor):
            first, second = second, first
        if isinstance(second, self.torch.Tensor):
            return self.torch.maximum(first, second)
        return self.torch.clamp_min(first, second)

    def minimum(self, first: torch.Tensor | float, second: torch.Tensor | float) -> torch.Tensor:
        """Compare un tableau et un scalaire avec le type du tableau, sans copie."""
        if not isinstance(first, self.torch.Tensor):
            first, second = second, first
        if isinstance(second, self.torch.Tensor):
            return self.torch.minimum(first, second)
        return self.torch.clamp_max(first, second)

    def max(self, values: torch.Tensor, axis: int | None = None) -> torch.Tensor:
        """Renvoie uniquement les maxima, sans les indices retournés par Tensor.max."""
        return self.torch.amax(values, dim=axis)

    def min(self, values: torch.Tensor, axis: int | None = None) -> torch.Tensor:
        """Renvoie les minima selon les conventions de réduction NumPy."""
        return self.torch.amin(values, dim=axis)

    def mean(self, values: torch.Tensor, axis: int | None = None) -> torch.Tensor:
        """Moyenne sur un axe ou tous les pixels sans modifier le type flottant.

        Un masque booléen donne une fraction, comme NumPy : en float64, ou en
        float32 sur MPS.
        """
        precision = self.float32 if self.single_precision else self.float64
        if values.dtype == self.torch.bool and axis is None and values.numel() < 2**31:
            # Somme entière 32 bits : deux fois plus rapide qu'une conversion.
            return values.sum(dtype=self.torch.int32).to(precision) / values.numel()
        if not values.is_floating_point():
            values = values.to(precision)
        return self.torch.mean(values, dim=axis)

    def ptp(self, values: torch.Tensor, axis: int | None = None) -> torch.Tensor:
        """Mesure l'étendue sur le même axe que NumPy."""
        return self.max(values, axis) - self.min(values, axis)

    def nanmedian(self, values: torch.Tensor, axis: int | None = None) -> torch.Tensor:
        """Moyenne les deux centres valides ; une ligne sans valeur reste NaN."""
        if axis is None:
            values, axis = values.reshape(-1), 0
        if values.shape[axis] == 0:
            shape = list(values.shape)
            shape.pop(axis)
            return self.torch.full(shape, self.nan, dtype=values.dtype, device=values.device)
        valid = ~self.torch.isnan(values)
        counts = valid.sum(dim=axis, keepdim=True)
        ordered = self.torch.where(valid, values, self.inf).sort(dim=axis).values
        lower = ((counts-1).clamp(min=0)//2).long()
        upper = (counts//2).long()
        result = (ordered.gather(axis, lower) + ordered.gather(axis, upper)) / 2
        return self.torch.where(counts > 0, result, self.nan).squeeze(axis)

    def median(self, values: torch.Tensor, axis: int | None = None) -> torch.Tensor:
        """Suit NumPy : un NaN contamine la médiane, y compris pour un effectif pair."""
        result = self.nanmedian(values, axis)
        invalid = self.torch.isnan(values).any() if axis is None else self.torch.isnan(values).any(dim=axis)
        return self.torch.where(invalid, self.nan, result)

    def percentile(self, values: torch.Tensor, levels: list[float]) -> torch.Tensor:
        """Interpole les statistiques d'ordre linéairement sur tout tableau fini."""
        ordered = values.reshape(-1).sort().values
        ranks = np.asarray(levels, dtype=np.float64) / 100 * (ordered.numel()-1)
        lower, upper = np.floor(ranks).astype('int64'), np.ceil(ranks).astype('int64')
        lo = ordered[self.asarray(lower)]
        hi = ordered[self.asarray(upper)]
        weight = self.asarray(ranks-lower, dtype=values.dtype)
        return lo + (hi-lo) * weight
