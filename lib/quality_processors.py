"""Processeurs récursifs des préparations et contrôles de qualité d'image.

Les calculs indépendants utilisent l'interface processor. Les enfants partagent
un contexte d'image et une référence, et produisent des diagnostics JSON. Les
frontières scientifiques et les unités sont décrites dans
``docs/scripts/postProcess/quality-processors.md``.
"""

from __future__ import annotations

import argparse
from abc import abstractmethod
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from copy import deepcopy
import json
import logging
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING

import numpy as np
from scipy.ndimage import (
    binary_dilation, find_objects, gaussian_filter, label, maximum_filter, median_filter,
)

from lib.logging_utils import log_duration
from lib.parallel_tasks import ordered_map, thread_mode
from lib.processor import processor
from lib.restoration_quality import (
    QualityReference, bootstrap_interval, bootstrap_mean_interval,
    criterion, robust_sigma,
)
from lib.type_defs import ConfigValue, JSONReport

if TYPE_CHECKING:
    from lib.torch_backend import TorchComputeBackend


def quality_backend(context: QualityContext) -> TorchComputeBackend | None:
    """Moteur des masques de la référence du contexte (filtres GPU), sinon None (SciPy)."""
    return getattr(context.reference, 'mask_backend', None)


@dataclass(frozen=True)
class ChildOutcome:
    """Issue d'un contrôle déjà exécuté : rapport ou exception, et son audit.

    Permet de lancer un contrôle avant que son orchestrateur ne l'appelle
    (chevauchement avec les contrôles stellaires), puis de l'insérer à sa
    place dans l'audit, comme s'il venait d'être exécuté.
    """

    report: JSONReport | None
    processing: JSONReport | None
    error: Exception | None = None


class BoundedCache:
    """Petit cache LRU partagé entre fils, pour les mesures de l'image avant.

    Une recherche de netteté évalue des dizaines de candidats contre la même
    image avant : ses mesures, déterministes, ne sont calculées qu'une fois.
    Les valeurs sont rendues telles quelles : l'appelant ne les modifie pas.
    Le calcul se fait hors verrou : deux fils qui demandent la même clé
    absente peuvent la calculer chacun, avec le même résultat ; le dernier
    rangé reste. Instance portée par une classe : état partagé par tout le
    processus, borné et sans effet sur les résultats.
    """

    # Marque d'une clé absente pour peek.
    MISSING = object()

    def __init__(self, size: int) -> None:
        """Fixe le nombre d'entrées conservées."""
        from collections import OrderedDict
        from threading import Lock

        self.size, self._entries, self._lock = size, OrderedDict(), Lock()

    def get(self, key: object, compute: Callable[[], object]) -> object:
        """Rend la valeur de key, calculée par compute() au premier appel."""
        with self._lock:
            if key in self._entries:
                self._entries.move_to_end(key)
                return self._entries[key]
        value = compute()
        self.put(key, value)
        return value

    def peek(self, key: object) -> object:
        """Valeur de key si elle est rangée, sinon MISSING (None peut être une valeur)."""
        with self._lock:
            if key not in self._entries:
                return self.MISSING
            self._entries.move_to_end(key)
            return self._entries[key]

    def put(self, key: object, value: object) -> None:
        """Range value sous key, en évinçant les entrées les plus anciennes."""
        with self._lock:
            self._entries[key] = value
            self._entries.move_to_end(key)
            while len(self._entries) > self.size:
                self._entries.popitem(last=False)

    def clear(self) -> None:
        """Vide le cache."""
        with self._lock:
            self._entries.clear()


def array_key(array: np.ndarray) -> tuple:
    """Clé de contenu d'un tableau : forme, type et empreinte BLAKE2 des octets.

    Un tableau déjà contigu est haché sans copie.
    """
    import hashlib

    data = np.ascontiguousarray(array)
    digest = hashlib.blake2b(memoryview(data).cast('B'), digest_size=16).digest()
    return data.shape, str(data.dtype), digest


def file_key(path: Path | str) -> tuple:
    """Clé d'un fichier : chemin résolu, inode, taille, dates de modification
    et de changement d'état (ns) ; un fichier remplacé ou réécrit change de clé."""
    resolved = Path(path).resolve()
    stat = resolved.stat()
    return str(resolved), stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


@dataclass(frozen=True)
class QualityContext:
    """Données partagées d'un audit, sans état d'exécution global.

    before et candidate sont des plans normalisés mono/RGB, non modifiés par
    les processeurs. reference porte les masques fixes si le mode l'exige.
    Seule la préparation peut initialiser les cartes d'une référence non scellée.
    pairs désigne les mesures stellaires appariées, dans les coordonnées Siril.
    precomputed associe à une classe de contrôle son issue déjà calculée sur
    ce même candidat ; ``children`` la réutilise au lieu de relancer le contrôle.
    """

    source: Path
    candidate_path: Path | None
    before: np.ndarray
    candidate: np.ndarray
    reference: QualityReference | None = None
    pairs: Sequence[dict[str, float]] = ()
    top_down: bool = False
    precomputed: Mapping[type[QualityProcessor], ChildOutcome] = MappingProxyType({})

    @classmethod
    def for_catalogs(
        cls, source: Path | str, candidate: Path | str | None = None,
    ) -> QualityContext:
        """Référence les chemins stellaires sans charger les grandes images.

        Les processeurs de catalogue lisent uniquement les plans dont ils ont
        besoin. Ce contexte n'est pas destiné aux diagnostics sur tuiles.
        """
        empty = np.empty((0, 0, 0), dtype=np.float32)
        return cls(Path(source), Path(candidate) if candidate is not None else None, empty, empty)


class QualityProcessor(processor):
    """Étape d'analyse avec contexte partagé, audit récursif et durée propre."""

    stage_key = "quality"
    stage_label = "Qualité"
    CONFIG_DEFAULTS: dict[str, ConfigValue] = {}

    def __init__(self, context: QualityContext) -> None:
        """Attache les données de cet appel sans recopier les grandes images."""
        self.context = context
        self._child_processing: list[JSONReport] = []
        self.last_processing: JSONReport | None = None

    @classmethod
    def add_arguments(cls, parser: argparse.ArgumentParser) -> None:
        """Délègue récursivement les options aux enfants déclarés par la classe."""
        for child in cls.parameter_children():
            child.add_arguments(parser)

    @classmethod
    def parameter_children(cls) -> tuple[type[QualityProcessor], ...]:
        """Déclare l'absence d'enfant par défaut pour un processeur feuille."""
        return ()

    @classmethod
    def argument_defaults(cls) -> dict[str, ConfigValue]:
        """Copie les défauts locaux et ceux des bases portant des options partagées."""
        defaults = {}
        for base in reversed(cls.__mro__):
            defaults.update(deepcopy(base.__dict__.get('CONFIG_DEFAULTS', {})))
        return defaults

    @classmethod
    def parameter_defaults(cls) -> dict[str, ConfigValue]:
        """Collecte récursivement les défauts, sans redéclarer de paramètres."""
        defaults = cls.argument_defaults()
        for child in cls.parameter_children():
            defaults.update(child.parameter_defaults())
        return defaults

    @staticmethod
    def has_argument(parser: argparse.ArgumentParser, destination: str) -> bool:
        """Évite de redéclarer une option lorsque deux branches partagent un enfant."""
        return any(action.dest == destination for action in parser._actions)

    @classmethod
    def get_prefix(cls) -> str:
        """Retourne l'identifiant stable du diagnostic dans l'audit."""
        return cls.stage_key

    def child(
        self, cls: type[QualityProcessor], args: argparse.Namespace,
        context: QualityContext | None = None,
    ) -> JSONReport:
        """Exécute récursivement un enfant et conserve son audit de temps seul."""
        context = self.context if context is None else context
        return self.run_child(cls(context), args)

    def children(
        self, args: argparse.Namespace,
        calls: Sequence[tuple[type[QualityProcessor], QualityContext | None]],
    ) -> list[JSONReport]:
        """Exécute simultanément des contrôles indépendants, comme en série.

        Chaque contrôle tourne dans un thread du même processus : contexte,
        référence scellée, GPU et journaux restent partagés en lecture. Le
        nombre de threads est borné par ``CpuConfig`` et par les CPU
        utilisables. Un contrôle présent dans ``context.precomputed`` n'est
        pas relancé : son issue est reprise à sa place. Résultats et audits
        d'enfants suivent l'ordre de ``calls`` ; si un contrôle échoue, les
        audits s'arrêtent au premier échec dans cet ordre et son exception est
        propagée, comme en série, mais les contrôles déjà lancés en même temps
        vont à leur terme. Les durées journalisées de chaque contrôle se
        recouvrent. ``SIRIL_PARALLEL_MODE=serial`` rétablit l'exécution une à
        une, arrêtée au premier échec.

        Parameters
        ----------
        args : argparse.Namespace
            Options communes à tous les contrôles.
        calls : sequence of (type, QualityContext or None)
            Classe de chaque contrôle et contexte propre ; None reprend celui
            de ce processeur.

        Returns
        -------
        list of dict
            Rapport de chaque contrôle, dans l'ordre de ``calls``.
        """
        contexts = [self.context if context is None else context for _, context in calls]
        outcomes: list[ChildOutcome | None] = [
            context.precomputed.get(cls) for (cls, _), context in zip(calls, contexts)
        ]
        pending = [index for index, outcome in enumerate(outcomes) if outcome is None]
        mode = thread_mode()
        if mode != 'serial':
            computed = self.outcomes(args, [(calls[index][0], contexts[index]) for index in pending])
            for index, outcome in zip(pending, computed):
                outcomes[index] = outcome
        results = []
        for index, outcome in enumerate(outcomes):
            if outcome is None:
                # Série stricte : aucun contrôle n'est lancé après un échec.
                outcome = self.run_outcome(calls[index][0](contexts[index]), args)
            if outcome.processing is not None:
                self._child_processing.append(outcome.processing)
            if outcome.error is not None:
                raise outcome.error
            results.append(outcome.report)
        return results

    @staticmethod
    def outcomes(
        args: argparse.Namespace,
        calls: Sequence[tuple[type[QualityProcessor], QualityContext]],
    ) -> list[ChildOutcome]:
        """Exécute des contrôles indépendants en threads, sans propager leurs échecs.

        Returns
        -------
        list of ChildOutcome
            Une issue par contrôle, dans l'ordre de ``calls`` ; l'appelant
            décide où insérer audits et exceptions.
        """
        return ordered_map(
            QualityProcessor.run_outcome,
            [(cls(context), args) for cls, context in calls], mode=thread_mode(),
        )

    @staticmethod
    def run_outcome(child: QualityProcessor, args: argparse.Namespace) -> ChildOutcome:
        """Exécute un contrôle et conserve son rapport ou son exception avec son audit."""
        try:
            report = child.post_process(
                child.context.candidate_path or child.context.source, None, args,
            )
        except Exception as error:  # noqa: BLE001 - relancée par l'orchestrateur
            return ChildOutcome(None, child.last_processing, error)
        return ChildOutcome(report, child.last_processing)

    def run_child(self, child: QualityProcessor, args: argparse.Namespace) -> JSONReport:
        """Exécute un enfant configuré explicitement et conserve aussi son audit d'échec."""
        context = child.context
        try:
            return child.post_process(context.candidate_path or context.source, None, args)
        finally:
            if child.last_processing is not None:
                self._child_processing.append(child.last_processing)

    def post_process(
        self, input_path: Path, output_path: Path | None,
        args: argparse.Namespace | None = None,
    ) -> JSONReport:
        """Analyse les données du contexte et écrit le JSON si un chemin est fourni.

        input_path doit identifier le candidat (ou la référence pour la
        préparation). output_path=None sert aux sous-étapes en mémoire : les
        rapports moteurs englobants conservent leurs résultats et durées.
        Chaque appel réinitialise son audit d'enfants. Une erreur est chronométrée,
        éventuellement écrite dans son rapport, puis propagée sans changement.
        """
        expected = self.context.candidate_path or self.context.source
        if Path(input_path).resolve() != expected.resolve():
            raise ValueError("Le chemin d'entrée ne correspond pas au contexte qualité")
        if output_path is not None and Path(output_path).resolve() in {
            expected.resolve(), self.context.source.resolve(),
        }:
            raise ValueError("Le rapport qualité doit être distinct des images")
        options = self._get_args(args)
        self._child_processing = []
        durations: dict[str, float] = {}
        result: JSONReport = {}
        failed = True
        self.last_processing = None
        try:
            with log_duration(self.stage_label, durations, 'duration_seconds'):
                result = self._process(options)
                failed = False
            return result
        except Exception as error:
            result.update(status='failed', error=str(error))
            raise
        finally:
            result['processing'] = dict(
                processor=type(self).__name__, stage=self.stage_key,
                duration_seconds=durations['duration_seconds'],
                execution_status='failed' if failed else 'completed',
                children=self._child_processing,
            )
            self.last_processing = result['processing']
            if output_path is not None:
                destination = Path(output_path)
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_text(
                    json.dumps(result, indent=2, allow_nan=False), encoding='utf-8',
                )

    @abstractmethod
    def _process(self, args: argparse.Namespace) -> JSONReport:
        """Réalise le calcul spécialisé ou l'assemblage des résultats enfants."""
        raise NotImplementedError

    def reference(self) -> QualityReference:
        """Exige la référence préparée par l'orchestrateur propriétaire."""
        if self.context.reference is None:
            raise ValueError("Une référence de qualité préparée est requise")
        return self.context.reference


class SkyNoiseProcessor(QualityProcessor):
    """Qualité — bruit sur tuiles ; conserve les définitions et seuils scientifiques existants."""

    stage_key = "noise"
    stage_label = "Qualité — bruit sur tuiles"

    CONFIG_DEFAULTS = {
        'quality_max_noise_tiles': 256, 'quality_noise_batch_size': 32,
        'quality_noise_backend': None,
        'quality_min_tiles': 4, 'quality_min_noise_gain': .05,
        'quality_enforce_significance': False,
    }
    # Cible mémoire des temporaires ; une très grande tuile exige au moins un lot unitaire.
    BATCH_MEMORY_BYTES = 64 * 1024 * 1024
    TEMPORARY_ARRAYS = 24
    MIN_GPU_TILES = 32

    @classmethod
    def add_arguments(cls, parser: argparse.ArgumentParser) -> None:
        """Déclare effectif, gain significatif, plafond et lots du bruit sur tuiles."""
        super().add_arguments(parser)
        defaults = cls.argument_defaults()
        if not cls.has_argument(parser, 'quality_min_tiles'):
            parser.add_argument('--quality-min-tiles', type=int, default=defaults['quality_min_tiles'])
        if not cls.has_argument(parser, 'quality_min_noise_gain'):
            parser.add_argument('--quality-min-noise-gain', type=float, default=defaults['quality_min_noise_gain'])
        if not cls.has_argument(parser, 'quality_enforce_significance'):
            parser.add_argument(
                '--quality-enforce-significance', action=argparse.BooleanOptionalAction,
                default=defaults['quality_enforce_significance'],
                help='Exiger un gain utile significatif ; sinon observation',
            )
        if not any(action.dest == 'quality_max_noise_tiles' for action in parser._actions):
            parser.add_argument(
                '--quality-max-noise-tiles', type=int, default=cls.CONFIG_DEFAULTS['quality_max_noise_tiles'],
                help='Plafond des tuiles de bruit réparties sur le champ (défaut 256 ; 0 = toutes)',
            )
        if not any(action.dest == 'quality_noise_batch_size' for action in parser._actions):
            parser.add_argument(
                '--quality-noise-batch-size', type=int, default=cls.CONFIG_DEFAULTS['quality_noise_batch_size'],
                help='Taille maximale des lots de tuiles NumPy/PyTorch, entre 1 et 256 (défaut 32)',
            )

        if not cls.has_argument(parser, 'quality_noise_backend'):
            parser.add_argument('--quality-noise-backend', choices=('auto', 'cpu', 'cuda', 'mps'),
                                default=defaults['quality_noise_backend'],
                                help='Moteur du bruit sur tuiles ; sinon compute-backend')

    @classmethod
    def validate_settings(cls, maximum: int, batch_size: int, minimum: int) -> None:
        """Refuse un plafond incompatible avec l'effectif minimal ou un lot non borné."""
        if (not isinstance(maximum, int) or isinstance(maximum, bool)
                or maximum < 0 or (maximum != 0 and maximum < max(3, minimum))):
            raise ValueError('quality-max-noise-tiles doit être 0 ou au moins max(3, quality-min-tiles)')
        if (not isinstance(batch_size, int) or isinstance(batch_size, bool)
                or not 1 <= batch_size <= 256):
            raise ValueError('quality-noise-batch-size doit être un entier entre 1 et 256')

    def _process(self, args: argparse.Namespace) -> JSONReport:
        """Calcule ce diagnostic sur les données partagées sans modifier les pixels."""
        import logging
        from lib.compute_config import ComputeConfig
        from lib.noise_tiles import NoiseTileBackend, spatial_noise_tiles

        reference = self.reference()
        candidate = self.context.candidate
        maximum = getattr(args, 'quality_max_noise_tiles', reference.max_noise_tiles)
        requested_batch_size = getattr(args, 'quality_noise_batch_size', reference.noise_batch_size)
        self.validate_settings(maximum, requested_batch_size, reference.min_tiles)
        coverage = reference.audit()
        tiles = spatial_noise_tiles(reference.tiles, reference.sky_mask.shape, maximum)
        height, width = reference.sky_mask.shape
        quadrants = {
            2 * int(ys.start >= height / 2) + int(xs.start >= width / 2) for ys, xs in tiles
        }
        sampling = dict(
            available_tiles=len(reference.tiles), evaluated_tiles=len(tiles),
            maximum_tiles=maximum, quadrant_count=len(quadrants),
            method='all' if len(tiles) == len(reference.tiles) else 'spatial_farthest_points',
            selected_tiles=[dict(y_start=ys.start, y_stop=ys.stop, x_start=xs.start, x_stop=xs.stop)
                            for ys, xs in tiles],
        )
        if len(tiles) < reference.min_tiles or len(quadrants) < 3:
            return dict(
                criterion('UNKNOWN', 'NO_RELIABLE_SKY', sample_count=len(tiles)),
                per_channel=[], reference=coverage, sampling=sampling, max_noise_ratio=None,
            )
        tile_height = max(ys.stop - ys.start for ys, _ in tiles)
        tile_width = max(xs.stop - xs.start for _, xs in tiles)
        bytes_per_tile = tile_height * tile_width * 8 * self.TEMPORARY_ARRAYS
        batch_size = min(requested_batch_size, len(tiles), max(1, self.BATCH_MEMORY_BYTES // bytes_per_tile))
        policy = getattr(args, 'compute_backend', reference.noise_compute_backend)
        requested = ComputeConfig.requested(argparse.Namespace(
            compute_backend=policy, quality_noise_backend=getattr(
                args, 'quality_noise_backend', getattr(reference, 'noise_backend_override', None)),
        ), 'quality_noise_backend')
        # Les petits lots ne justifient pas l'initialisation et le transfert GPU.
        small_cpu = requested == 'auto' and len(tiles) < self.MIN_GPU_TILES
        backend = NoiseTileBackend(
            'cpu' if small_cpu else requested, batch_size * bytes_per_tile,
            engine='Bruit sur tuiles',
        )
        backend_audit = backend.report()
        backend_audit.update(
            requested=requested,
            reason='Small tile set processed on CPU' if small_cpu else backend.reason,
            precision='cpu_float64_residuals_gpu_float32_statistics' if backend.name == 'mps' else 'float64',
            batch_size=batch_size, requested_batch_size=requested_batch_size,
            batches_per_channel=(len(tiles) + batch_size - 1) // batch_size,
            memory_budget_bytes=self.BATCH_MEMORY_BYTES,
            estimated_batch_bytes=batch_size * bytes_per_tile,
        )
        logging.info('Bruit : %d/%d tuiles, %d quadrants, lots de %d, backend %s',
                     len(tiles), len(reference.tiles), len(quadrants), batch_size, backend.name)
        channels = []
        for before, after in zip(reference.data, candidate):
            ratios, correlations, dispersions = [], [], []
            for start in range(0, len(tiles), batch_size):
                selected = tiles[start:start + batch_size]
                shape = (len(selected), tile_height, tile_width)
                before_batch, after_batch = np.zeros(shape, dtype=np.float64), np.zeros(shape, dtype=np.float64)
                masks = np.zeros(shape, dtype=bool)
                for index, (ys, xs) in enumerate(selected):
                    h, w = ys.stop - ys.start, xs.stop - xs.start
                    before_batch[index, :h, :w] = before[ys, xs]
                    after_batch[index, :h, :w] = after[ys, xs]
                    masks[index, :h, :w] = reference.sky_mask[ys, xs]
                sigma, correlation = backend.statistics(before_batch, after_batch, masks)
                valid = sigma[:, 0] > 1e-10
                ratios.extend((sigma[valid, 1] / sigma[valid, 0]).tolist())
                dispersions.extend(sigma[valid].tolist())
                correlations.extend([
                    [float(value) if np.isfinite(value) else None for value in pair]
                    for pair in correlation[valid]
                ])
            if len(ratios) < reference.min_tiles:
                channels.append(
                    dict(
                        criterion("UNKNOWN", "TOO_FEW_TILES", sample_count=len(ratios))
                    )
                )
                continue
            ratio = float(np.median(ratios))
            lo, hi = bootstrap_interval(np.array(ratios))
            gain = 1 - ratio
            proven = 1 - hi >= reference.min_gain
            channels.append(
                dict(
                    criterion(
                        "PASS" if proven else "UNKNOWN",
                        "USEFUL_NOISE_REDUCTION" if proven else "GAIN_NOT_DEMONSTRATED",
                        value=gain,
                        threshold=reference.min_gain,
                        uncertainty=(hi - lo) / 2,
                        sample_count=len(ratios),
                    ),
                    noise_ratio=ratio,
                    ratio_interval=[lo, hi],
                    tile_sigma_before_after=dispersions,
                    lag1_correlation_before_after=correlations,
                )
            )
        known = all("noise_ratio" in item for item in channels)
        return dict(
            status=(
                "PASS"
                if known and all(c["status"] == "PASS" for c in channels)
                else "UNKNOWN"
            ),
            reason="MEASURED" if known else "TOO_FEW_TILES",
            sampling=sampling, backend=backend_audit,
            per_channel=channels,
            reference=coverage,
            max_noise_ratio=max(c["noise_ratio"] for c in channels) if known else None,
            proven_gain=(
                min(1 - c["ratio_interval"][1] for c in channels) if known else None
            ),
        )



class FluxQualityProcessor(QualityProcessor):
    """Porte les gardes de flux réellement communes au diffus et aux étoiles."""

    CONFIG_DEFAULTS = {'quality_max_flux_loss': .05, 'quality_enforce_diffuse': False}

    @classmethod
    def add_arguments(cls, parser: argparse.ArgumentParser) -> None:
        """Déclare une seule fois la tolérance et l'activation des gardes photométriques."""
        super().add_arguments(parser)
        defaults = cls.argument_defaults()
        if not cls.has_argument(parser, 'quality_max_flux_loss'):
            parser.add_argument('--quality-max-flux-loss', type=float, default=defaults['quality_max_flux_loss'])
        if not cls.has_argument(parser, 'quality_enforce_diffuse'):
            parser.add_argument(
                '--quality-enforce-diffuse', action=argparse.BooleanOptionalAction,
                default=defaults['quality_enforce_diffuse'],
                help='Rendre les contrôles de flux bloquants ; défaut observation',
            )


class DiffuseSignalProcessor(FluxQualityProcessor):
    """Détecte les pertes significatives de flux diffus, pas les augmentations.

    La variation relative (après - avant) / avant doit être strictement sous
    l'opposé du seuil de perte configuré et corroborée statistiquement.
    Une perte est négative ; une augmentation ne déclenche pas ce rejet.
    """

    stage_key = "diffuse"
    stage_label = "Qualité — signal diffus"

    CONFIG_DEFAULTS = {'quality_max_diffuse_regions': 256, 'quality_diffuse_backend': None}

    @classmethod
    def add_arguments(cls, parser: argparse.ArgumentParser) -> None:
        """Déclare le budget des régions, après les gardes de flux partagées."""
        super().add_arguments(parser)
        if not cls.has_argument(parser, 'quality_max_diffuse_regions'):
            parser.add_argument(
                '--quality-max-diffuse-regions', type=int,
                default=cls.CONFIG_DEFAULTS['quality_max_diffuse_regions'],
                help='Plafond des régions diffuses par tailles et positions (défaut 256 ; 0 = toutes)',
            )

        if not cls.has_argument(parser, 'quality_diffuse_backend'):
            parser.add_argument(
                '--quality-diffuse-backend', choices=('auto', 'cpu', 'cuda', 'mps'), default=None,
                help='Surcharge du moteur des filtres diffus ; sinon compute-backend',
            )

    @staticmethod
    def _plan(reference: QualityReference, maximum: int) -> JSONReport:
        """Grandeurs du signal diffus propres à l'image avant, communes à tous les candidats.

        Régions retenues, fenêtres, ouvertures et anneaux de ciel, tuiles
        retenues, et par canal fond, flux et σ avant, ou le verdict UNKNOWN
        qui ne dépend que d'eux. Mêmes formules et mêmes types que le calcul
        complet : les résultats sont identiques au bit près.
        """
        from lib.diffuse_regions import select_diffuse_regions

        regions, _ = label(reference.object_mask)
        sizes = np.bincount(regions.ravel())
        selected, sampling = select_diffuse_regions(
            find_objects(regions), sizes, regions.shape, maximum,
        )
        margin = int(4 * max(reference.scales)) + 2 * reference.growth + 8
        windows = []
        for region in selected:
            index, bounds = region.identifier, region.bounds
            ys, xs = (
                slice(max(0, axis.start - margin), min(length, axis.stop + margin))
                for axis, length in zip(bounds, regions.shape)
            )
            mask = regions[ys, xs] == index
            # Inclure une marge de redistribution ; les étoiles restent exclues.
            aperture = (
                binary_dilation(mask, iterations=max(8, 2 * reference.growth))
                & ~reference.star_mask[ys, xs]
                & ~reference.invalid_mask[ys, xs]
            )
            annulus = (
                binary_dilation(aperture, iterations=reference.growth + 4)
                & reference.sky_mask[ys, xs]
            )
            samples = int(aperture.sum())
            sky = annulus.sum() >= 64
            tiles = [
                (y, x)
                for y in range(0, mask.shape[0], reference.tile_size)
                for x in range(0, mask.shape[1], reference.tile_size)
                if aperture[y : y + reference.tile_size, x : x + reference.tile_size].sum() >= 16
            ] if sky else []
            channels = []
            for before_full, sigma_full in zip(reference.data, reference.sigmas):
                if not sky:
                    channels.append(dict(reason="NO_LOCAL_SKY"))
                    continue
                before = before_full[ys, xs]
                bg_before = np.median(before[annulus])
                fb = float(np.sum(before[aperture] - bg_before))
                sigma = float(np.median(sigma_full[ys, xs][annulus]))
                uncertainty = sigma * np.sqrt(aperture.sum())
                channels.append(
                    dict(reason="LOW_DIFFUSE_SNR") if fb <= 10 * uncertainty else
                    dict(reason=None, bg_before=bg_before, fb=fb, sigma=sigma,
                         uncertainty=uncertainty)
                )
            windows.append(dict(index=index, ys=ys, xs=xs, aperture=aperture,
                                annulus=annulus, samples=samples, tiles=tiles,
                                channels=channels))
        return dict(windows=windows, sampling=sampling,
                    available=sampling['available_regions'],
                    maximum_pixels=max((window['aperture'].size for window in windows), default=0))

    def _process(self, args: argparse.Namespace) -> JSONReport:
        """Calcule ce diagnostic sur les données partagées sans modifier les pixels.

        Le plan de l'image avant (``_plan``) est calculé une fois par
        référence ; seules les grandeurs du candidat sont mesurées ici.
        """
        reference = self.reference()
        candidate = self.context.candidate
        maximum = getattr(args, 'quality_max_diffuse_regions', reference.max_diffuse_regions)
        derived = getattr(reference, 'derived', None)
        plan = (derived.get(('diffuse_plan', maximum), lambda: self._plan(reference, maximum))
                if derived is not None else self._plan(reference, maximum))
        windows = plan['windows']
        logging.getLogger(__name__).info(
            'Signal diffus : %d/%d régions, %d classes de taille, plafond %d (0 = exhaustif)',
            len(windows), plan['available'], len(plan['sampling']['area_strata']), maximum,
        )
        from lib.compute_config import ComputeConfig
        from lib.diffuse_filters import DiffuseFilterBackend

        policy = ComputeConfig.requested(argparse.Namespace(
            compute_backend=getattr(args, 'compute_backend', getattr(reference, 'noise_compute_backend', 'auto')),
            quality_diffuse_backend=getattr(args, 'quality_diffuse_backend',
                                            getattr(reference, 'diffuse_compute_backend', None)),
        ), 'quality_diffuse_backend')
        # Mode image entière (GPU) : la marge des fenêtres autour de l'ouverture
        # doit couvrir le rayon de chaque noyau, comme int(4σ + 0,5) du filtre.
        covered = (int(4 * max(reference.scales)) + min(2 * reference.growth, 8)
                   >= max(int(4 * float(scale) + .5) for scale in reference.scales))
        float32 = all(array.dtype == np.float32
                      for array in (reference.data, candidate, *reference.sigmas))
        filters = DiffuseFilterBackend(
            policy, plan['maximum_pixels'],
            requires_float64=any(array.dtype == np.float64 for array in (reference.data, candidate)),
            image_pixels=int(reference.data[0].size) if covered and float32 else 0,
        ) if windows else None
        size = reference.tile_size
        entries: list[JSONReport] = []
        deferred: dict[int, list[tuple[int, tuple[slice, slice, np.ndarray, float, float, float]]]] = {}

        def finish(entry: JSONReport, scale_results: list[JSONReport], corroborated: bool) -> JSONReport:
            """Complète une mesure de flux par ses filtres multiéchelles."""
            measured = entry.pop('_pending')
            lost = measured['relative_change'] < -reference.flux_loss and measured['significant'] and corroborated
            return dict(
                criterion(
                    "FAIL" if lost else "PASS" if entry['block_interval'] is not None else "UNKNOWN",
                    "CORROBORATED_DIFFUSE_LOSS" if lost else "NO_CONFIRMED_DIFFUSE_LOSS",
                    value=measured['relative_change'],
                    threshold=-reference.flux_loss,
                    uncertainty=float(measured['uncertainty'] / entry['flux_before']),
                    sample_count=measured['samples'],
                ),
                channel=entry['channel'],
                region=entry['region'],
                flux_before=entry['flux_before'],
                flux_after=entry['flux_after'],
                unit="normalized_pixel_sum",
                block_interval=entry['block_interval'],
                multiscale=scale_results,
            )
        for window in windows:
            index, ys, xs = window['index'], window['ys'], window['xs']
            aperture, annulus, samples = window['aperture'], window['annulus'], window['samples']
            for channel, (before_full, after_full, measured) in enumerate(
                zip(reference.data, candidate, window['channels'])
            ):
                if measured['reason'] is not None:
                    entries.append(dict(
                        criterion("UNKNOWN", measured['reason'], sample_count=samples),
                        channel=channel, region=index,
                    ))
                    continue
                before, after = before_full[ys, xs], after_full[ys, xs]
                bg_before, fb = measured['bg_before'], measured['fb']
                sigma, uncertainty = measured['sigma'], measured['uncertainty']
                bg_after = np.median(after[annulus])
                fa = float(np.sum(after[aperture] - bg_after))
                difference = (after - before) - (bg_after - bg_before)
                blocks = [
                    float(np.sum(difference[y : y + size, x : x + size][aperture[y : y + size, x : x + size]]))
                    for y, x in window['tiles']
                ]
                ci = (
                    bootstrap_mean_interval(np.array(blocks))
                    if len(blocks) >= 4
                    else None
                )
                relative_change = (fa - fb) / fb
                significant = (
                    ci is not None
                    and (ci[0] > 0 or ci[1] < 0)
                    and abs(fb - fa) > 3 * uncertainty
                )
                entry = dict(channel=channel, region=index, flux_before=fb, flux_after=fa,
                             block_interval=ci, _pending=dict(
                                 relative_change=relative_change, significant=significant,
                                 uncertainty=uncertainty, samples=samples))
                if filters.image_mode:
                    deferred.setdefault(channel, []).append(
                        (len(entries), (ys, xs, aperture, bg_before, bg_after, sigma)))
                    entries.append(entry)
                    continue
                entries.append(finish(entry, *filters.multiscale(
                    before - bg_before, difference, aperture, reference.sigmas[channel][ys, xs],
                    reference.scales, reference.source_sigma, sigma,
                )))
        for channel, items in deferred.items():
            measured = filters.image_multiscale(
                reference.data[channel], candidate[channel], reference.sigmas[channel],
                [request for _, request in items], reference.scales, reference.source_sigma,
            )
            for (slot, _), (scale_results, corroborated) in zip(items, measured, strict=True):
                entries[slot] = finish(entries[slot], scale_results, corroborated)
        status = (
            "FAIL"
            if any(item["status"] == "FAIL" for item in entries)
            else (
                "PASS"
                if entries and all(item["status"] == "PASS" for item in entries)
                else "UNKNOWN"
            )
        )
        return dict(
            status=status,
            reason="NO_DETECTED_DIFFUSE_OBJECT" if not entries else "DIFFUSE_AUDIT",
            blocking=reference.enforce_diffuse,
            per_region=entries,
            sampling=deepcopy(plan['sampling']),
            backend=filters.report() if filters is not None else {'name': 'not_used', 'reason': 'No diffuse region'},
        )



class StellarFluxProcessor(FluxQualityProcessor):
    """Qualité — flux stellaire ; conserve les définitions et seuils scientifiques existants."""

    stage_key = "stellar_flux"
    stage_label = "Qualité — flux stellaire"

    def _process(self, args: argparse.Namespace) -> JSONReport:
        """Calcule ce diagnostic sur les données partagées sans modifier les pixels."""
        reference = self.reference()
        candidate = self.context.candidate
        pairs = self.context.pairs
        entries, channels = [], []
        height, width = reference.sky_mask.shape
        for channel, (before, after) in enumerate(zip(reference.data, candidate)):
            groups = {}
            for pair in pairs:
                radius = max(6, int(np.ceil(3 * pair["fwhm_before_px"])))
                x = int(round(pair["x_before"] - 0.5))
                y = int(
                    round(
                        height - pair["y_before"] - 0.5
                        if reference.top_down
                        else pair["y_before"] - 0.5
                    )
                )
                outer = 2 * radius
                if min(x, y) < outer or x + outer >= width or y + outer >= height:
                    continue
                yy, xx = np.indices((2 * outer + 1, 2 * outer + 1))
                rr = np.hypot(xx - outer, yy - outer)
                aperture, annulus = rr <= radius, (rr > 1.5 * radius) & (rr <= outer)
                b = before[y - outer : y + outer + 1, x - outer : x + outer + 1]
                a = after[y - outer : y + outer + 1, x - outer : x + outer + 1]
                if not np.isfinite(b).all():
                    continue
                fb = float(np.sum(b[aperture] - np.median(b[annulus])))
                fa = float(np.sum(a[aperture] - np.median(a[annulus])))
                uncertainty = robust_sigma(b[annulus]) * np.sqrt(aperture.sum())
                if fb <= 10 * uncertainty or fb <= 1e-10:
                    continue
                change = (fa - fb) / fb
                entries.append(
                    dict(
                        reference_id=pair["reference_id"],
                        channel=channel,
                        flux_before=fb,
                        flux_after=fa,
                        relative_change=change,
                        uncertainty=uncertainty / fb,
                        unit="normalized_pixel_sum",
                    )
                )
                groups.setdefault((x // 128, y // 128), []).append(change)
            values = np.array([np.median(group) for group in groups.values()])
            if len(values) < 4:
                channels.append(
                    criterion(
                        "UNKNOWN", "TOO_FEW_APERTURE_GROUPS", sample_count=len(values)
                    )
                )
            else:
                lo, hi = bootstrap_interval(values)
                changed = hi < -reference.flux_loss or lo > reference.flux_loss
                channels.append(
                    dict(
                        criterion(
                            "FAIL" if changed else "PASS",
                            "STELLAR_FLUX_CHANGE",
                            value=float(np.median(values)),
                            threshold=reference.flux_loss,
                            uncertainty=(hi - lo) / 2,
                            sample_count=len(values),
                        ),
                        interval=[lo, hi],
                    )
                )
        return dict(
            status=(
                "FAIL"
                if any(c["status"] == "FAIL" for c in channels)
                else (
                    "PASS"
                    if channels and all(c["status"] == "PASS" for c in channels)
                    else "UNKNOWN"
                )
            ),
            blocking=reference.enforce_diffuse,
            per_channel=channels,
            apertures=entries,
        )



class MaskPreparationProcessor(QualityProcessor):
    """Qualité — constitution des masques ; conserve les définitions et seuils scientifiques existants."""

    stage_key = "masks"
    stage_label = "Qualité — constitution des masques"

    CONFIG_DEFAULTS = {
        'quality_source_sigma': 4.0, 'quality_scales': [2, 4, 8, 16, 32],
        'quality_mask_growth': 5, 'quality_mask_backend': None,
    }

    @classmethod
    def add_arguments(cls, parser: argparse.ArgumentParser) -> None:
        """Déclare les seuils, échelles et marges de constitution des masques."""
        super().add_arguments(parser)
        defaults = cls.argument_defaults()
        if not cls.has_argument(parser, 'quality_source_sigma'):
            parser.add_argument('--quality-source-sigma', type=float, default=defaults['quality_source_sigma'])
        if not cls.has_argument(parser, 'quality_scales'):
            parser.add_argument('--quality-scales', type=float, nargs='+', default=defaults['quality_scales'])
        if not cls.has_argument(parser, 'quality_mask_growth'):
            parser.add_argument('--quality-mask-growth', type=int, default=defaults['quality_mask_growth'])
        if not cls.has_argument(parser, 'quality_mask_backend'):
            parser.add_argument(
                '--quality-mask-backend', choices=('auto', 'cpu', 'cuda', 'mps'), default=None,
                help='Surcharge du moteur des flous des masques de qualité ; sinon compute-backend',
            )

    def _process(self, args: argparse.Namespace) -> JSONReport:
        """Calcule ce diagnostic sur les données partagées sans modifier les pixels.

        Trois passes sur les canaux : étoiles et cartes locales, structures
        diffuses une fois toutes les étoiles connues, puis cartes du ciel.
        Dans chaque passe, les canaux sont indépendants et traités
        simultanément dans des threads, autant que
        QualityReference.channel_workers le permet ; les masques sont
        combinés dans l'ordre des canaux, comme en série.
        """
        reference = self.reference()
        shape = reference.data.shape[1:]
        reference.invalid_mask = ~np.isfinite(reference.data).all(axis=0)
        reference.invalid_mask[:2] = reference.invalid_mask[-2:] = True
        reference.invalid_mask[:, :2] = reference.invalid_mask[:, -2:] = True
        reference.star_mask = np.zeros(shape, dtype=bool)
        reference.object_mask = np.zeros(shape, dtype=bool)
        reference.uncertain_mask = np.zeros(shape, dtype=bool)
        workers = reference.channel_workers()

        def per_channel(function: Callable[..., object], tasks: list[tuple]) -> list:
            # Canaux indépendants, dans l'ordre : mêmes résultats qu'en série.
            return ordered_map(function, tasks, workers=workers, mode=thread_mode())

        def stars(plane: np.ndarray) -> tuple:
            clean = np.where(np.isfinite(plane), plane, np.nanmedian(plane))
            background, sigma = reference._local_maps(clean, reference.invalid_mask)
            residual = clean - background
            smooth = reference.gaussian(residual, 1)
            narrow = smooth - reference.gaussian(residual, 3)
            compact = (smooth == maximum_filter(smooth, size=7)) & (
                narrow > 2 * reference.source_sigma * sigma
            )
            return clean, background, sigma, binary_dilation(
                compact, iterations=max(8, 2 * reference.growth)
            )

        channels = per_channel(stars, [(plane,) for plane in reference.data])
        reference.backgrounds = [background for _, background, _, _ in channels]
        reference.sigmas = [sigma for _, _, sigma, _ in channels]
        for *_, stars_found in channels:
            reference.star_mask |= stars_found

        # Toutes les étoiles RGB sont exclues avant toute détection diffuse :
        # sinon leur lumière lissée devient un faux fond diffus jusque dans le ciel.
        # Supports de la convolution normalisée : communs aux canaux, un flou
        # par échelle (au lieu d'un par canal et par échelle).
        supports = reference.diffuse_supports(per_channel)

        def diffuse(clean: np.ndarray, background: np.ndarray, sigma: np.ndarray) -> tuple:
            objects, unsupported, scales_audit = reference._diffuse_objects(
                clean - background, sigma, supports
            )
            # Diagnostic conservateur à grande échelle, indépendant du fond local.
            floor = (
                float(np.quantile(clean[~reference.invalid_mask], 0.1))
                if (~reference.invalid_mask).any()
                else 0
            )
            broad = (
                reference.gaussian(
                    np.where(reference.star_mask, background, clean), max(reference.scales)
                )
                - floor
            )
            return objects, unsupported | (broad > 3 * sigma), scales_audit

        reference.segmentation_audit = []
        for objects, uncertain, scales_audit in per_channel(
            diffuse, [(clean, background, sigma) for clean, background, sigma, _ in channels],
        ):
            reference.object_mask |= objects
            reference.uncertain_mask |= uncertain
            reference.segmentation_audit.append(scales_audit)
        del channels, supports
        reference.object_mask = binary_dilation(
            reference.object_mask, iterations=max(1, reference.growth)
        )
        reference.object_mask &= ~reference.star_mask & ~reference.invalid_mask
        reference.uncertain_mask &= ~reference.object_mask & ~reference.star_mask
        reference.sky_mask = ~(
            reference.invalid_mask | reference.star_mask
            | reference.object_mask | reference.uncertain_mask
        )
        # Réestimation diagnostique limitée, sans réviser les exclusions à la baisse.
        reference.backgrounds, reference.sigmas = zip(*per_channel(
            lambda plane: reference._local_maps(np.nan_to_num(plane), ~reference.sky_mask),
            [(plane,) for plane in reference.data],
        ))
        return {'status': 'prepared', 'channel_workers': workers}



class SkyTileProcessor(QualityProcessor):
    """Qualité — sélection des tuiles ; conserve les définitions et seuils scientifiques existants."""

    stage_key = "tiles"
    stage_label = "Qualité — sélection des tuiles"

    CONFIG_DEFAULTS = {'quality_tile_size': 64}

    @classmethod
    def add_arguments(cls, parser: argparse.ArgumentParser) -> None:
        """Déclare la taille des tuiles de ciel, en pixels."""
        super().add_arguments(parser)
        if not cls.has_argument(parser, 'quality_tile_size'):
            parser.add_argument('--quality-tile-size', type=int, default=cls.CONFIG_DEFAULTS['quality_tile_size'])

    def _process(self, args: argparse.Namespace) -> JSONReport:
        """Calcule ce diagnostic sur les données partagées sans modifier les pixels."""
        reference = self.reference()
        tiles = []
        height, width = reference.sky_mask.shape
        for y in range(0, height, reference.tile_size):
            for x in range(0, width, reference.tile_size):
                ys, xs = slice(y, min(y + reference.tile_size, height)), slice(
                    x, min(x + reference.tile_size, width)
                )
                mask = reference.sky_mask[ys, xs]
                if mask.sum() >= max(128, 0.5 * mask.size):
                    tiles.append((ys, xs))
        return {
            'tile_count': len(tiles),
            'tiles': [dict(y_start=ys.start, y_stop=ys.stop, x_start=xs.start, x_stop=xs.stop)
                      for ys, xs in tiles],
        }



class ReferencePreparationProcessor(QualityProcessor):
    """Prépare les masques, puis les tuiles qui dépendent de ces exclusions."""

    stage_key = 'reference_preparation'
    stage_label = 'Qualité — préparation de référence'

    @classmethod
    def parameter_children(cls) -> tuple[type[processor], ...]:
        """Déclare la dépendance de sélection des tuiles sur les masques."""
        return (MaskPreparationProcessor, SkyTileProcessor)

    def _process(self, args: argparse.Namespace) -> JSONReport:
        """Initialise les cartes, puis les tuiles, sur la référence non scellée."""
        self.child(MaskPreparationProcessor, args)
        result = self.child(SkyTileProcessor, args)
        self.reference().tiles = tuple(
            (slice(tile['y_start'], tile['y_stop']), slice(tile['x_start'], tile['x_stop']))
            for tile in result['tiles']
        )
        return {'tile_count': result['tile_count']}


class SaturationQualityProcessor(QualityProcessor):
    """Qualité — nouveaux pixels saturés ; conserve les définitions et seuils scientifiques existants."""

    stage_key = "clipping"
    stage_label = "Qualité — nouveaux pixels saturés"

    def _process(self, args: argparse.Namespace) -> JSONReport:
        """Calcule ce diagnostic sur les données partagées sans modifier les pixels."""
        reference = self.reference()
        candidate = self.context.candidate
        clipping = []
        for before, after in zip(reference.data, candidate):
            added = int(np.count_nonzero((after >= 1) & (before < 1)))
            clipping.append(
                dict(
                    criterion(
                        "UNKNOWN" if added else "PASS",
                        "NEW_SATURATION_PIXELS" if added else "NO_NEW_SATURATION",
                        value=float(added),
                        sample_count=after.size,
                    )
                )
            )
        return dict(per_channel=clipping, unit='normalized_pixel')



class GeometryQualityProcessor(QualityProcessor):
    """Qualité — géométrie et métadonnées ; conserve les définitions et seuils scientifiques existants."""

    stage_key = "geometry"
    stage_label = "Qualité — géométrie et métadonnées"

    def _process(self, args: argparse.Namespace) -> JSONReport:
        """Calcule ce diagnostic sur les données partagées sans modifier les pixels."""
        reference = self.reference()
        candidate = self.context.candidate
        if candidate.shape != reference.data.shape or not np.isfinite(candidate).all():
            raise ValueError("Géométrie différente ou pixels candidats non finis")
        if self.context.candidate_path is not None:
            reference.validate_metadata(reference.path, self.context.candidate_path)
        return {'status': 'PASS'}



class ReferenceEvaluationProcessor(QualityProcessor):
    """Valide le candidat puis exécute les diagnostics indépendants de référence."""

    stage_key = 'reference_evaluation'
    stage_label = 'Qualité — diagnostics sur référence fixe'

    @classmethod
    def parameter_children(cls) -> tuple[type[processor], ...]:
        """Expose tous les diagnostics, sans les faire dépendre les uns des autres."""
        return (GeometryQualityProcessor, SkyNoiseProcessor, DiffuseSignalProcessor,
                StellarFluxProcessor, SaturationQualityProcessor)

    def _process(self, args: argparse.Namespace) -> JSONReport:
        """Valide les données une fois et assemble les résultats nommés des feuilles."""
        self.child(GeometryQualityProcessor, args)
        # Bruit, diffus, flux et saturation ne dépendent que de la référence scellée.
        diagnostics = self.parameter_children()[1:]
        result = {
            cls.get_prefix(): report for cls, report in zip(
                diagnostics, self.children(args, [(cls, None) for cls in diagnostics]),
            )
        }
        result['reference'] = self.reference().audit()
        return result


# Diagnostics sur référence fixe qui n'utilisent pas les paires d'étoiles.
PAIR_FREE_REFERENCE_CHECKS: tuple[type[QualityProcessor], ...] = (
    SkyNoiseProcessor, DiffuseSignalProcessor, SaturationQualityProcessor,
)


class LegacyNoiseProcessor(QualityProcessor):
    """Qualité — bruit haute fréquence historique, sans dépendre des autres mesures de qualité."""

    stage_key = 'legacy_noise'
    stage_label = 'Qualité — bruit haute fréquence historique'
    # Masque de ciel et bruit du plan avant, par contenu : communs à tous les
    # candidats d'une recherche.
    _BEFORE_CACHE = BoundedCache(8)

    @staticmethod
    def _filter(plane: np.ndarray, backend: TorchComputeBackend | None) -> np.ndarray:
        """Filtre médian 3×3, sur le moteur des masques s'il existe (identique à SciPy)."""
        return backend.median_filter(plane, 3) if backend is not None else median_filter(plane, size=3)

    @staticmethod
    def _noise(plane: np.ndarray, smooth: np.ndarray, mask: np.ndarray) -> float:
        """Estime le bruit par MAD du résidu au filtre médian sur le masque de ciel fixe."""
        high = plane - smooth
        values = high[mask]
        return float(1.4826 * np.median(abs(values - np.median(values))))

    @classmethod
    def _before(cls, before: np.ndarray, backend: TorchComputeBackend | None) -> tuple[np.ndarray, float]:
        """Masque de ciel fixe (pixels faibles de l'original) et bruit du plan avant."""
        finite = np.isfinite(before)
        if not finite.any():
            raise ValueError("Image originale sans pixels finis")
        mask = finite & (before <= np.percentile(before[finite], 40))
        mask[:2] = mask[-2:] = False
        mask[:, :2] = mask[:, -2:] = False
        mask.setflags(write=False)
        return mask, cls._noise(before, cls._filter(before, backend), mask)

    def _process(self, args: argparse.Namespace) -> JSONReport:
        """Analyse les mêmes plans avant/après et conserve les unités existantes.

        Le masque et le bruit du plan avant sont mis en cache par contenu ; le
        filtre médian, sélection exacte, donne le même plan seul ou en lot.
        """
        channels = []
        original, changed = self.context.before, self.context.candidate
        backend = quality_backend(self.context)
        for before, after in zip(original, changed):
            mask, nb = self._BEFORE_CACHE.get(
                array_key(before), lambda plane=before: self._before(plane, backend))
            na = self._noise(after, self._filter(after, backend), mask)
            ratio = na / max(nb, np.finfo(np.float32).eps)
            if mask.sum() < 100 and getattr(args, 'quality_mode', 'reliable') == 'legacy':
                raise ValueError(
                    "Pas assez de ciel ou d’étoiles intérieures pour contrôler les artefacts"
                )
            channels.append(dict(noise_before=nb, noise_after=na, noise_ratio=ratio,
                                 background_pixels=int(mask.sum())))
        return {"channels": channels}



def ring_rows(masks: Sequence[np.ndarray]) -> tuple[np.ndarray, np.ndarray]:
    """Index aplatis des pixels de chaque masque, une ligne par masque, et effectifs.

    Les lignes sont complétées par l'index ``size`` d'une sentinelle (+inf,
    rangée après les pixels) ; ``ring_medians`` en tire les médianes.
    """
    members = [np.flatnonzero(mask) for mask in masks]
    counts = np.array([len(index) for index in members], dtype=np.intp)
    size = masks[0].size if len(masks) else 0
    gather = np.full((len(members), max(counts, default=0)), size, dtype=np.int32)
    for row, index in enumerate(members):
        gather[row, :len(index)] = index
    return gather, counts


def ring_medians(stamp: np.ndarray, gather: np.ndarray, counts: np.ndarray) -> np.ndarray:
    """``np.median`` de chaque ligne de ``ring_rows``, dans le type de la vignette, en un seul tri.

    Effectif impair : valeur centrale ; pair : moyenne des deux centrales ;
    un NaN dans l'anneau, ou un anneau vide, donne NaN comme NumPy.
    """
    flat = np.append(stamp.ravel(), stamp.dtype.type(np.inf))
    ordered = np.sort(flat[gather], axis=1)
    rows = np.arange(len(counts))
    low = ordered[rows, np.maximum(counts - 1, 0) // 2]
    high = ordered[rows, np.minimum(counts // 2, ordered.shape[1] - 1)]
    middle = np.where(counts % 2 == 1, high, (low + high) / 2)
    # NaN se range après la sentinelle +inf : on le cherche sur toute la ligne.
    missing = (counts == 0) | np.isnan(ordered).any(axis=1)
    return np.where(missing, stamp.dtype.type(np.nan), middle).astype(stamp.dtype, copy=False)


class StellarRingProcessor(QualityProcessor):
    """Qualité — profils radiaux et anneaux stellaires, sans dépendre des autres mesures de qualité."""

    stage_key = 'rings'
    stage_label = 'Qualité — profils radiaux et anneaux stellaires'
    # Géométries d'anneaux par (rayon, FWHM) : quelques centaines d'étoiles par recherche.
    _GEOMETRIES = BoundedCache(2048)

    @classmethod
    def ring_geometry(cls, radius: int, fwhm: float) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """Masque du fond, index des anneaux de 1 px complétés par une sentinelle, et effectifs.

        Les anneaux sont les masques ``r <= rr < r + 1`` d'origine, évalués une
        fois ; la ligne k regroupe les pixels de l'anneau k, puis l'index de la
        sentinelle (+inf, rangée après eux).
        """
        def build() -> tuple[np.ndarray, np.ndarray, np.ndarray]:
            yy, xx = np.indices((2*radius + 1, 2*radius + 1))
            rr = np.hypot(xx - radius, yy - radius)
            bins = np.arange(max(1, 0.8 * fwhm), radius - 1, 1)
            gather, counts = ring_rows([(rr >= r) & (rr < r + 1) for r in bins])
            return rr >= 2.5 * fwhm, gather, counts
        return cls._GEOMETRIES.get((radius, float(fwhm)), build)

    def _process(self, args: argparse.Namespace) -> JSONReport:
        """Analyse les mêmes plans avant/après et conserve les unités existantes."""
        channels = []
        original, changed = self.context.before, self.context.candidate
        pairs, top_down = self.context.pairs, self.context.top_down
        for before, after in zip(original, changed):
            scores = []
            for pair in pairs:
                radius = max(8, int(np.ceil(3 * pair["fwhm_before_px"])))
                x = int(round(pair["x_before"] - 0.5))
                y = int(round(
                    before.shape[0] - pair["y_before"] - .5
                    if top_down else pair["y_before"] - .5
                ))
                if (
                    min(x, y) < radius
                    or x + radius >= before.shape[1]
                    or y + radius >= before.shape[0]
                ):
                    continue
                b = before[y - radius : y + radius + 1, x - radius : x + radius + 1]
                a = after[y - radius : y + radius + 1, x - radius : x + radius + 1]
                outer, gather, counts = self.ring_geometry(radius, pair["fwhm_before_px"])

                def rings(stamp: np.ndarray) -> float:
                    """Mesure le creux ou rebond maximal du profil radial normalisé autour de l’étoile."""
                    bg = float(np.median(stamp[outer]))
                    peak = max(
                        float(
                            stamp[radius - 1 : radius + 2, radius - 1 : radius + 2].max()
                            - bg
                        ),
                        1e-8,
                    )
                    profile = (ring_medians(stamp, gather, counts) - bg) / peak
                    dark = max(0.0, -float(profile.min()))
                    bump = max(0.0, float(np.max(profile - np.minimum.accumulate(profile))))
                    return max(dark, bump)

                if np.isfinite(b).all() and outer.sum() >= 12 and len(counts) >= 3:
                    rb, ra = rings(b), rings(a)
                    scores.append(
                        dict(
                            reference_id=pair["reference_id"],
                            before=rb,
                            after=ra,
                            added=max(0, ra - rb),
                        )
                    )
            if not scores and getattr(args, 'quality_mode', 'reliable') == 'legacy':
                raise ValueError(
                    "Pas assez de ciel ou d’étoiles intérieures pour contrôler les artefacts"
                )
            channels.append(dict(
                rings=scores,
                ring_fraction=float(np.mean([s['added'] > 0.02 for s in scores]))
                if scores else None,
            ))
        return {"channels": channels}



class StellarHaloProcessor(QualityProcessor):
    """Qualité — halo sombre et anneau brillant ajoutés autour des étoiles.

    Une déconvolution dont la PSF ne contient pas les ailes, ou trop poussée,
    laisse autour des étoiles un anneau plus sombre que le ciel, ou un anneau
    brillant séparé du cœur. Le contrôle des anneaux ne les voit pas : son
    fond est pris à 2,5–3 FWHM, dans l'artefact lui-même, et son seuil vaut
    2 % du pic.

    Pour chaque étoile appariée, distances en multiples de sa FWHM avant
    traitement (indépendantes de la focale et de l'ouverture) :

    - fond lointain : médiane de l'anneau HALO_FAR_FWHM, avant et après ;
    - bruit du ciel σ : MAD normalisée du même anneau, sur l'image avant ;
    - profils : médianes d'anneaux de 1 px de HALO_INNER_FWHM à
      HALO_OUTER_FWHM, moins le fond lointain ;
    - halo sombre ajouté : min(0, profil avant) − min(0, profil après), en σ ;
    - anneau brillant ajouté : max de (profil après − profil avant) au-delà de
      BRIGHT_RING_INNER_FWHM, rapporté à √(σ² + (BRIGHT_RING_LOCAL_TOLERANCE ×
      profil avant)²). Une déconvolution ramène le flux des ailes vers le
      cœur ; elle n'en ajoute jamais hors du cœur. La tolérance locale ignore
      les variations noyées dans la lumière de l'étoile : sur une étoile de
      7 700 σ, un pas minimal fait ±10 σ vers 2 FWHM, soit 1 % du niveau local.

    Seules les étoiles dont le pic dépasse HALO_MIN_PEAK_SIGMA σ sont jugées.
    Fractions : étoiles dont l'écart dépasse HALO_SIGMA σ, sur toutes les
    étoiles jugées pour le halo sombre, sur le quart le plus brillant pour
    l'anneau (proportionnel au flux, il n'est visible que sur elles ; la
    moyenne sur toutes le diluerait). None sans étoile jugeable. S'y ajoute
    la médiane de l'anneau des BRIGHTEST_STARS étoiles les plus brillantes,
    en σ : l'anneau léger des deux ou trois plus brillantes, visible à l'œil,
    ne touche qu'une petite part du quart brillant.

    Remontée ajoutée : plus forte remontée du profil vers l'extérieur après
    un minimum, max_j (p_j − min_{i<j} p_i), après moins avant, en σ. Elle
    voit l'anneau fin qui échappe aux deux autres mesures : les ailes
    proches sont effacées jusqu'au fond, celles d'origine restent plus loin,
    et le profil remonte sans passer sous le ciel ni au-dessus de l'original.
    Le ciel lissé autour de l'étoile apparaît alors comme un disque sombre
    bordé d'un cercle clair. Mêmes agrégats que l'anneau brillant.

    Aplat : grain de l'anneau FLAT_RING_FWHM (écart au filtre médian d'une
    FWHM, MAD) rapporté à celui de l'anneau lointain, après sur avant. Une
    étoile du quart brillant est aplatie si ce rapport tombe sous
    FLAT_TEXTURE_KEPT : un relèvement à une valeur constante laisse un anneau
    lisse, au niveau du ciel, que les profils ne voient pas.
    """

    stage_key = 'stellar_halos'
    stage_label = 'Qualité — halo sombre et anneau brillant autour des étoiles'

    # Artefacts attendus vers 2–3 FWHM.
    HALO_INNER_FWHM = 1.0
    HALO_OUTER_FWHM = 5.0
    BRIGHT_RING_INNER_FWHM = 1.5
    BRIGHT_RING_LOCAL_TOLERANCE = 0.1
    HALO_FAR_FWHM = (6.0, 8.0)
    # Seuil en σ du ciel, non en fraction du pic : sur un ciel débruité, un
    # creux de 0,3 % du pic peut valoir 20 σ et rester très visible.
    HALO_SIGMA = 1.0
    HALO_MIN_PEAK_SIGMA = 10.0
    # Quantile des pics définissant les étoiles brillantes, et effectif minimal.
    BRIGHT_STAR_QUANTILE = 0.75
    MIN_BRIGHT_STARS = 5
    BRIGHTEST_STARS = 5
    # Anneau lointain d'au moins ce nombre de pixels pour estimer fond et σ.
    HALO_MIN_FAR_PIXELS = 50
    # Aplat : anneau examiné (FWHM) et part minimale du grain d'origine.
    FLAT_RING_FWHM = (1.3, 3.0)
    FLAT_TEXTURE_KEPT = 0.5

    # Géométries des profils par (rayon, décalage sous-pixel, FWHM) : les mêmes
    # étoiles reviennent à chaque candidat d'une recherche.
    _GEOMETRIES = BoundedCache(2048)
    # Mesures de l'image avant (profil, grain) par plan, puis par étoile.
    _BEFORE_CACHE = BoundedCache(8)
    BEFORE_STARS = 8192

    @classmethod
    def profile_geometry(
        cls, radius: int, dx: float, dy: float, fwhm: float,
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        """Anneau lointain, cœur, bords des anneaux de 1 px et leurs index (``ring_rows``).

        Les masques sont ceux d'origine, évalués une fois par géométrie.
        """
        def build() -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
            far_lo, far_hi = (f * fwhm for f in cls.HALO_FAR_FWHM)
            yy, xx = np.indices((2*radius + 1, 2*radius + 1))
            rr = np.hypot(xx - dx - radius, yy - dy - radius)
            edges = np.arange(cls.HALO_INNER_FWHM * fwhm, cls.HALO_OUTER_FWHM * fwhm, 1.0)
            gather, counts = ring_rows([(rr >= r) & (rr < r + 1) for r in edges])
            return ((rr >= far_lo) & (rr < far_hi), rr < max(1.0, .5 * fwhm), edges, gather, counts)
        return cls._GEOMETRIES.get((radius, float(dx), float(dy), float(fwhm)), build)

    @classmethod
    def _before_profile(
        cls, before: np.ndarray, x: float, y: float, fwhm: float,
    ) -> tuple | None:
        """Mesures d'une étoile sur l'image avant seule, ou None si non jugeable.

        (fenêtre, fond lointain, σ du ciel, pic en σ, profil moins le fond,
        profondeur en σ, remontée) ; None pour une FWHM invalide, au bord,
        pour une valeur non finie, un anneau lointain trop pauvre, un σ nul
        ou un pic sous HALO_MIN_PEAK_SIGMA σ.
        """
        if not np.isfinite(fwhm) or fwhm <= 0:
            return None
        radius = int(np.ceil(cls.HALO_FAR_FWHM[1] * fwhm))
        cx, cy = int(round(x)), int(round(y))
        if (min(cx, cy) < radius or cx + radius >= before.shape[1]
                or cy + radius >= before.shape[0]):
            return None
        window = np.s_[cy - radius:cy + radius + 1, cx - radius:cx + radius + 1]
        b = before[window]
        if not np.isfinite(b).all():
            return None
        far, core, _, gather, counts = cls.profile_geometry(radius, x - cx, y - cy, fwhm)
        if far.sum() < cls.HALO_MIN_FAR_PIXELS:
            return None
        sky = float(np.median(b[far]))
        sigma = 1.4826 * float(np.median(np.abs(b[far] - sky)))
        if not np.isfinite(sigma) or sigma <= 0:
            return None
        peak = (float(b[core].max()) - sky) / sigma
        if peak < cls.HALO_MIN_PEAK_SIGMA:
            return None
        profile = ring_medians(b, gather, counts) - sky
        return (window, sky, sigma, peak, profile,
                min(0.0, float(profile.min())) / sigma, cls._rebound(profile))

    @classmethod
    def star_profiles(
        cls, before: np.ndarray, after: np.ndarray, x: float, y: float, fwhm: float,
        measured: BoundedCache | None = None,
    ) -> dict[str, float] | None:
        """Écarts de profil d'une étoile en σ du ciel, ou None si non jugeable.

        Parameters
        ----------
        before, after : numpy.ndarray
            Plans 2D de même forme, mêmes unités.
        x, y : float
            Centre en pixels du tableau (colonne, ligne).
        fwhm : float
            FWHM avant traitement, en pixels.
        measured : BoundedCache, optional
            Mesures de l'image avant déjà faites, propres à ``before`` : une
            recherche juge chaque étoile contre la même image avant.

        Returns
        -------
        dict or None
            before_sigma, after_sigma (profondeurs ≤ 0 sous le fond lointain),
            dark_added_sigma, bright_added_sigma, rebound_added_sigma,
            peak_sigma. None si l'étoile
            touche le bord, si σ est nul ou non fini, ou si son pic n'atteint
            pas HALO_MIN_PEAK_SIGMA σ.
        """
        if measured is None:
            reference = cls._before_profile(before, x, y, fwhm)
        else:
            reference = measured.get(
                ('profile', float(x), float(y), float(fwhm)),
                lambda: cls._before_profile(before, x, y, fwhm))
        if reference is None:
            return None
        window, sky_b, sigma, peak, profile_b, depth_b, rebound_b = reference
        a = after[window]
        if not np.isfinite(a).all():
            return None
        radius = (window[0].stop - window[0].start) // 2
        cx, cy = int(round(x)), int(round(y))
        far, _, edges, gather, counts = cls.profile_geometry(radius, x - cx, y - cy, fwhm)
        sky_a = float(np.median(a[far]))
        profile_a = ring_medians(a, gather, counts) - sky_a
        depth_a = min(0.0, float(profile_a.min())) / sigma
        outer = edges >= cls.BRIGHT_RING_INNER_FWHM * fwhm
        scale = np.hypot(sigma, cls.BRIGHT_RING_LOCAL_TOLERANCE * np.clip(profile_b, 0, None))
        bright = (float(((profile_a - profile_b) / scale)[outer].max())
                  if outer.any() else 0.0)
        rebound = (cls._rebound(profile_a) - rebound_b) / sigma
        return dict(before_sigma=depth_b, after_sigma=depth_a,
                    dark_added_sigma=depth_b - depth_a,
                    bright_added_sigma=bright, rebound_added_sigma=rebound,
                    peak_sigma=peak)

    @classmethod
    def texture_kept(
        cls, before: np.ndarray, after: np.ndarray, x: float, y: float, fwhm: float,
    ) -> float | None:
        """Part du grain conservée dans l'anneau FLAT_RING_FWHM, ou None.

        Grain : MAD de l'écart au filtre médian d'une FWHM (3 px au moins),
        dans l'anneau rapporté à l'anneau lointain HALO_FAR_FWHM de la même
        image ; puis après sur avant. None au bord, ou sans grain mesurable.
        """
        return cls.texture_kept_many(before, after, [(x, y, fwhm)])[0]

    @classmethod
    def texture_kept_many(
        cls, before: np.ndarray, after: np.ndarray,
        stars: Sequence[tuple[float, float, float]],
        backend: TorchComputeBackend | None = None,
        measured: BoundedCache | None = None,
    ) -> list[float | None]:
        """texture_kept de plusieurs étoiles (x, y, FWHM), mêmes résultats.

        Les fenêtres de même forme et de même taille de filtre sont filtrées
        ensemble par ``backend.median_filter`` (identique à SciPy) ; sans
        moteur, une à une par SciPy. ``measured`` (propre à ``before``) garde
        le grain de l'image avant de chaque étoile : seule la fenêtre après
        est alors filtrée.
        """
        results: list[float | None] = [None] * len(stars)
        groups: dict[tuple[int, int], list[tuple]] = {}
        for index, (x, y, fwhm) in enumerate(stars):
            if not np.isfinite(fwhm) or fwhm <= 0:
                continue
            far_lo, far_hi = (f * fwhm for f in cls.HALO_FAR_FWHM)
            radius = int(np.ceil(far_hi))
            cx, cy = int(round(x)), int(round(y))
            if (min(cx, cy) < radius or cx + radius >= before.shape[1]
                    or cy + radius >= before.shape[0]):
                continue
            window = np.s_[cy - radius:cy + radius + 1, cx - radius:cx + radius + 1]
            b, a = before[window], after[window]
            if not (np.isfinite(b).all() and np.isfinite(a).all()):
                continue
            yy, xx = np.indices((2 * radius + 1, 2 * radius + 1))
            rr = np.hypot(xx - (x - cx) - radius, yy - (y - cy) - radius)
            ring = (rr >= cls.FLAT_RING_FWHM[0] * fwhm) & (rr <= cls.FLAT_RING_FWHM[1] * fwhm)
            far = (rr >= far_lo) & (rr < far_hi)
            size = max(3, 2 * int(round(fwhm / 2)) + 1)
            key = ('grain', float(x), float(y), float(fwhm))
            known = measured.peek(key) if measured is not None else BoundedCache.MISSING
            groups.setdefault((radius, size), []).append((index, ring, far, b, a, key, known))

        def grain(plane: np.ndarray, smooth: np.ndarray, ring: np.ndarray,
                  far: np.ndarray) -> float | None:
            """Grain de l'anneau sur celui de l'anneau lointain, None s'il n'est pas mesurable."""
            hp = plane - smooth
            inner, outer = robust_sigma(hp[ring]), robust_sigma(hp[far])
            if not (np.isfinite(inner) and np.isfinite(outer)) or outer <= 0:
                return None
            return inner / outer

        for (_, size), members in groups.items():
            planes = [plane for _, _, _, b, a, _, known in members
                      for plane in ((a,) if known is not BoundedCache.MISSING else (b, a))]
            if backend is not None and len({p.dtype for p in planes}) == 1:
                filtered = backend.median_filter(np.stack(planes), size, 'nearest')
            else:
                filtered = [median_filter(p, size=size, mode='nearest') for p in planes]
            k = 0
            for index, ring, far, b, a, key, known in members:
                if known is BoundedCache.MISSING:
                    known = grain(b, filtered[k], ring, far)
                    k += 1
                    if measured is not None:
                        measured.put(key, known)
                after_grain = grain(a, filtered[k], ring, far)
                k += 1
                if known is not None and after_grain is not None:
                    results[index] = after_grain / known if known > 0 else None
        return results

    @staticmethod
    def _rebound(profile: np.ndarray) -> float:
        """Plus forte remontée vers l'extérieur après un minimum, ≥ 0."""
        return float(np.max(profile - np.minimum.accumulate(profile))) if profile.size else 0.0

    def _process(self, args: argparse.Namespace) -> JSONReport:
        """Mesure halo sombre et anneau brillant par canal, sur les étoiles appariées."""
        channels = []
        for before, after in zip(self.context.before, self.context.candidate):
            stars, positions = [], {}
            measured = self._BEFORE_CACHE.get(
                array_key(before), lambda: BoundedCache(self.BEFORE_STARS))
            for pair in self.context.pairs:
                x = pair["x_before"] - .5
                y = (before.shape[0] - pair["y_before"] - .5 if self.context.top_down
                     else pair["y_before"] - .5)
                profile = self.star_profiles(before, after, x, y, pair["fwhm_before_px"],
                                             measured)
                if profile is not None:
                    stars.append(dict(reference_id=pair["reference_id"], **profile))
                    positions[pair["reference_id"]] = (x, y, pair["fwhm_before_px"])
            dark = [s['dark_added_sigma'] for s in stars]
            bright_stars = stars
            if len(stars) >= self.MIN_BRIGHT_STARS:
                limit = float(np.quantile([s['peak_sigma'] for s in stars],
                                          self.BRIGHT_STAR_QUANTILE))
                bright_stars = [s for s in stars if s['peak_sigma'] >= limit]
                if len(bright_stars) < self.MIN_BRIGHT_STARS:
                    bright_stars = sorted(stars, key=lambda s: -s['peak_sigma'])[
                        :self.MIN_BRIGHT_STARS]
            bright = [s['bright_added_sigma'] for s in bright_stars]
            rebound = [s['rebound_added_sigma'] for s in bright_stars]
            # Grain mesuré sur le seul quart brillant : filtres médians groupés
            # sur le moteur des masques, celui de l'image avant une fois par étoile.
            textures = self.texture_kept_many(
                before, after, [positions[s['reference_id']] for s in bright_stars],
                quality_backend(self.context), measured)
            for star, texture in zip(bright_stars, textures):
                star['texture_kept'] = texture
            kept = [s['texture_kept'] for s in bright_stars if s['texture_kept'] is not None]
            top = sorted(stars, key=lambda s: -s['peak_sigma'])[:self.BRIGHTEST_STARS]
            brightest = [s['bright_added_sigma'] for s in top]
            brightest_rebound = [s['rebound_added_sigma'] for s in top]
            channels.append(dict(
                stellar_halos=stars, halo_star_count=len(stars),
                bright_ring_star_count=len(bright),
                dark_halo_fraction=float(np.mean([v > self.HALO_SIGMA for v in dark]))
                if dark else None,
                dark_halo_median_added_sigma=float(np.median(dark)) if dark else None,
                bright_ring_fraction=float(np.mean([v > self.HALO_SIGMA for v in bright]))
                if bright else None,
                bright_ring_median_added_sigma=float(np.median(bright)) if bright else None,
                brightest_ring_sigma=float(np.median(brightest)) if brightest else None,
                ring_rebound_fraction=float(np.mean([v > self.HALO_SIGMA for v in rebound]))
                if rebound else None,
                brightest_rebound_sigma=float(np.median(brightest_rebound))
                if brightest_rebound else None,
                flat_ring_fraction=float(np.mean([v < self.FLAT_TEXTURE_KEPT for v in kept]))
                if kept else None,
                texture_kept_median=float(np.median(kept)) if kept else None,
            ))
        return {"channels": channels}


class ChromaticFringeProcessor(QualityProcessor):
    """Qualité — franges colorées ajoutées au bord des étoiles brillantes.

    Une netteté appliquée canal par canal raidit séparément les bords R, G et
    B. Un décalage d'origine entre canaux (de l'ordre de 0,1 à 0,2 FWHM),
    invisible sur un bord doux, devient alors un liseré
    bleu d'un côté et orangé de l'autre. Les contrôles d'anneaux, canal par
    canal, ne le voient pas.

    Pour chaque étoile appariée, distances en multiples de sa FWHM avant
    traitement :

    - fond de chaque canal : médiane de l'anneau FAR_FWHM ;
    - profil normalisé n_c : canal moins son fond, divisé par son flux dans
      le disque FLUX_FWHM (une couleur d'étoile uniforme s'annule) ;
    - écart de teinte : dans la couronne RING_FWHM, max_c |n_c / n̄ − 1|
      pondéré par n̄ (moyenne des canaux), sans unité, 0 pour des canaux de
      même forme ;
    - frange ajoutée : écart après moins écart avant.

    Valeur retenue : médiane de la frange ajoutée sur le quart le plus brillant
    (pic de la moyenne des canaux ≥ MIN_PEAK_SIGMA σ du ciel ; au moins
    MIN_BRIGHT_STARS étoiles). None en monochrome ou sans étoile jugeable.

    Le seuil sépare une netteté qui conserve la forme commune des canaux
    d'une déconvolution canal par canal aux franges visibles. Le bruit pèse peu : l'écart avant ne dépend pas de l'éclat des étoiles.
    """

    stage_key = 'chromatic_fringes'
    stage_label = 'Qualité — franges colorées au bord des étoiles'

    RING_FWHM = (0.5, 1.5)
    FLUX_FWHM = 3.0
    FAR_FWHM = StellarHaloProcessor.HALO_FAR_FWHM
    MIN_PEAK_SIGMA = StellarHaloProcessor.HALO_MIN_PEAK_SIGMA
    BRIGHT_STAR_QUANTILE = StellarHaloProcessor.BRIGHT_STAR_QUANTILE
    MIN_BRIGHT_STARS = StellarHaloProcessor.MIN_BRIGHT_STARS
    # Pixels de couronne à flux positif nécessaires pour juger une étoile.
    MIN_RING_PIXELS = 5

    @classmethod
    def hue_deviation(
        cls, planes: Sequence[np.ndarray], x: float, y: float, fwhm: float,
    ) -> tuple[float, float] | None:
        """Écart de teinte au bord d'une étoile et son pic, ou None si non jugeable.

        Parameters
        ----------
        planes : sequence of numpy.ndarray
            Au moins trois plans 2D de même forme (R, G, B), mêmes unités.
        x, y : float
            Centre en pixels du tableau (colonne, ligne).
        fwhm : float
            FWHM avant traitement, en pixels.

        Returns
        -------
        tuple or None
            (écart de teinte sans unité, pic de la moyenne des canaux en σ du
            ciel). None au bord, pour des valeurs non finies, un flux ou un σ
            non positif, ou une couronne trop pauvre.
        """
        if not np.isfinite(fwhm) or fwhm <= 0:
            return None
        far_lo, far_hi = (f * fwhm for f in cls.FAR_FWHM)
        radius = int(np.ceil(far_hi))
        cx, cy = int(round(x)), int(round(y))
        shape = planes[0].shape
        if min(cx, cy) < radius or cx + radius >= shape[1] or cy + radius >= shape[0]:
            return None
        window = np.s_[cy - radius:cy + radius + 1, cx - radius:cx + radius + 1]
        stack = np.stack([np.asarray(p[window], dtype=np.float64) for p in planes])
        if not np.isfinite(stack).all():
            return None
        yy, xx = np.indices(stack.shape[1:])
        rr = np.hypot(xx - (x - cx) - radius, yy - (y - cy) - radius)
        far = (rr >= far_lo) & (rr < far_hi)
        ring = (rr >= cls.RING_FWHM[0] * fwhm) & (rr < cls.RING_FWHM[1] * fwhm)
        core = rr < cls.FLUX_FWHM * fwhm
        signal = stack - np.median(stack[:, far], axis=1)[:, None, None]
        mean = signal.mean(axis=0)
        sigma = 1.4826 * float(np.median(np.abs(mean[far] - np.median(mean[far]))))
        flux = signal[:, core].sum(axis=1)
        if sigma <= 0 or (flux <= 0).any():
            return None
        peak = float(mean[rr < max(1.0, .5 * fwhm)].max()) / sigma
        normalized = signal[:, ring] / flux[:, None]
        average = normalized.mean(axis=0)
        positive = average > 0
        if positive.sum() < cls.MIN_RING_PIXELS:
            return None
        deviation = np.abs(normalized[:, positive] / average[positive] - 1).max(axis=0)
        weights = average[positive]
        return float((weights * deviation).sum() / weights.sum()), peak

    def _process(self, args: argparse.Namespace) -> JSONReport:
        """Mesure la frange ajoutée sur les étoiles appariées du quart brillant."""
        before, after = self.context.before, self.context.candidate
        stars = []
        if len(before) >= 3 and len(after) == len(before):
            height = before[0].shape[0]
            for pair in self.context.pairs:
                x = pair["x_before"] - .5
                y = (height - pair["y_before"] - .5 if self.context.top_down
                     else pair["y_before"] - .5)
                fwhm = pair["fwhm_before_px"]
                b = self.hue_deviation(before, x, y, fwhm)
                a = self.hue_deviation(after, x, y, fwhm)
                if b is None or a is None or b[1] < self.MIN_PEAK_SIGMA:
                    continue
                stars.append(dict(reference_id=pair["reference_id"], peak_sigma=b[1],
                                  before=b[0], after=a[0], added=a[0] - b[0]))
        bright = stars
        if len(stars) >= self.MIN_BRIGHT_STARS:
            limit = float(np.quantile([s['peak_sigma'] for s in stars],
                                      self.BRIGHT_STAR_QUANTILE))
            bright = [s for s in stars if s['peak_sigma'] >= limit]
            if len(bright) < self.MIN_BRIGHT_STARS:
                bright = sorted(stars, key=lambda s: -s['peak_sigma'])[:self.MIN_BRIGHT_STARS]
        return dict(
            fringe_stars=stars, fringe_star_count=len(bright),
            chromatic_fringe_added=float(np.median([s['added'] for s in bright]))
            if bright else None,
        )


class StellarGhostProcessor(QualityProcessor):
    """Qualité — copie décalée des étoiles et baisse de leurs pics.

    Siril 1.4.6 (``rl -loadpsf``) peut ajouter à chaque étoile une copie
    décalée de quelques FWHM, à la même position relative partout dans
    l'image. Les contrôles par étoile ne la voient pas : la copie est faible
    et tombe hors de leurs couronnes, et le catalogue mesure toujours une FWHM
    plus petite.

    Copie décalée : autocorrélation du champ d'étoiles, normalisée à 1 au
    décalage nul, après moins avant. Champ d'étoiles : luminance (moyenne des
    canaux) moins son flou gaussien de σ = HIGHPASS_FWHM FWHM, borné à
    [0, centile CLIP_QUANTILE] (les étoiles les plus brillantes ne dominent
    pas). Une copie commune à toutes les étoiles crée un pic à son décalage ;
    une netteté légitime ne fait que resserrer le pic central. Valeur
    retenue : maximum de l'excès dans la couronne GHOST_RING_FWHM.
    FWHM : médiane des étoiles appariées avant traitement.

    Pics : pic de la luminance dans le disque PEAK_CORE_FWHM, moins la
    médiane de l'anneau FAR_FWHM, après sur avant, pour chaque étoile
    appariée non saturée de pic ≥ MIN_PEAK_SIGMA σ du ciel. Valeur
    retenue : médiane du quart le plus brillant. Une netteté conserve le
    flux et resserre le cœur : le pic monte.

    Calibrage (sorties rl de Siril et de notre moteur, deux jeux) : excès
    ≤ 0,0199 sans copie, ≥ 0,0143 avec ; rapport des pics ≥ 1,0016
    sans copie, 0,78 à 1,008 avec. Aucun critère ne sépare seul les deux
    groupes ; ensemble, ils rejettent toutes les copies mesurées (détail :
    deconvolution.md, copie décalée et pics ; second jeu mesuré sur des
    maxima locaux, non sur les étoiles appariées par Siril). None sans
    étoile appariée ou jugeable.
    """

    stage_key = 'stellar_ghosts'
    stage_label = 'Qualité — copie décalée des étoiles et pics stellaires'

    HIGHPASS_FWHM = 2.0
    CLIP_QUANTILE = 99.9
    GHOST_RING_FWHM = (1.5, 6.0)
    PEAK_CORE_FWHM = 0.5
    FAR_FWHM = StellarHaloProcessor.HALO_FAR_FWHM
    MIN_PEAK_SIGMA = StellarHaloProcessor.HALO_MIN_PEAK_SIGMA
    BRIGHT_STAR_QUANTILE = StellarHaloProcessor.BRIGHT_STAR_QUANTILE
    MIN_BRIGHT_STARS = StellarHaloProcessor.MIN_BRIGHT_STARS
    # Pic avant d'au moins cette fraction du maximum : étoile saturée, exclue.
    SATURATION_FRACTION = 0.95
    # Autocorrélations de l'image avant, par contenu et FWHM.
    _BEFORE_CACHE = BoundedCache(8)

    @classmethod
    def autocorrelation(cls, luminance: np.ndarray, fwhm: float) -> np.ndarray:
        """Autocorrélation centrée du champ d'étoiles, 1 au décalage nul.

        Parameters
        ----------
        luminance : numpy.ndarray
            Plan 2D fini.
        fwhm : float
            FWHM des étoiles, en pixels, strictement positive.

        Returns
        -------
        numpy.ndarray
            Fenêtre carrée de demi-côté ceil(GHOST_RING_FWHM[1] × fwhm),
            décalage nul au centre (ligne, colonne). Nulle si le champ est
            constant.
        """
        from scipy import fft

        plane = np.asarray(luminance, dtype=np.float32)
        field = plane - gaussian_filter(plane, cls.HIGHPASS_FWHM * fwhm)
        field = np.clip(field, 0, np.percentile(field, cls.CLIP_QUANTILE))
        field -= field.mean()
        power = np.abs(fft.rfft2(field, workers=-1)) ** 2
        correlation = fft.irfft2(power, s=field.shape, workers=-1)
        radius = int(np.ceil(cls.GHOST_RING_FWHM[1] * fwhm))
        rows = np.arange(-radius, radius + 1) % field.shape[0]
        cols = np.arange(-radius, radius + 1) % field.shape[1]
        window = correlation[np.ix_(rows, cols)]
        zero = float(correlation[0, 0])
        return window / zero if zero > 0 else np.zeros_like(window)

    @classmethod
    def ghost_excess(
        cls, before: np.ndarray, after: np.ndarray, fwhm: float,
    ) -> dict[str, float] | None:
        """Plus fort excès d'autocorrélation dans la couronne, et son décalage.

        Masque commun : pixels finis dans les deux images. Hors masque, chaque
        image est complétée par la médiane de ses propres pixels sur ce
        masque : un seul NaN rendrait sinon tout le champ non fini. None sans
        pixel fini commun.
        """
        finite = np.isfinite(before) & np.isfinite(after)
        if not finite.any():
            return None
        if not finite.all():
            before = np.where(finite, before, np.median(before[finite]))
            after = np.where(finite, after, np.median(after[finite]))
        # L'image avant est la même pour tous les candidats d'une recherche.
        reference = cls._BEFORE_CACHE.get(
            (array_key(before), float(fwhm)), lambda: cls.autocorrelation(before, fwhm))
        excess = cls.autocorrelation(after, fwhm) - reference
        radius = excess.shape[0] // 2
        dy, dx = np.mgrid[-radius:radius + 1, -radius:radius + 1]
        rr = np.hypot(dy, dx)
        ring = (rr >= cls.GHOST_RING_FWHM[0] * fwhm) & (rr <= cls.GHOST_RING_FWHM[1] * fwhm)
        masked = np.where(ring, excess, -np.inf)
        k = np.unravel_index(int(np.argmax(masked)), masked.shape)
        return dict(excess=float(masked[k]), dy_px=int(dy[k]), dx_px=int(dx[k]),
                    distance_fwhm=float(rr[k] / fwhm))

    @classmethod
    def star_peak(
        cls, plane: np.ndarray, x: float, y: float, fwhm: float,
    ) -> tuple[float, float, float] | None:
        """Pic au-dessus du fond, pic brut et σ du ciel ; None si non jugeable.

        x, y : centre en pixels du tableau (colonne, ligne) ; fwhm en pixels.
        None au bord, pour des valeurs non finies ou un σ non positif.
        """
        if not np.isfinite(fwhm) or fwhm <= 0:
            return None
        radius = int(np.ceil(cls.FAR_FWHM[1] * fwhm))
        cx, cy = int(round(x)), int(round(y))
        if (min(cx, cy) < radius or cx + radius >= plane.shape[1]
                or cy + radius >= plane.shape[0]):
            return None
        stamp = np.asarray(plane[cy - radius:cy + radius + 1, cx - radius:cx + radius + 1],
                           dtype=np.float64)
        if not np.isfinite(stamp).all():
            return None
        yy, xx = np.indices(stamp.shape)
        rr = np.hypot(xx - (x - cx) - radius, yy - (y - cy) - radius)
        far = stamp[(rr >= cls.FAR_FWHM[0] * fwhm) & (rr < cls.FAR_FWHM[1] * fwhm)]
        sky = float(np.median(far))
        sigma = 1.4826 * float(np.median(np.abs(far - sky)))
        if sigma <= 0:
            return None
        top = float(stamp[rr <= max(1.0, cls.PEAK_CORE_FWHM * fwhm)].max())
        return top - sky, top, sigma

    def _process(self, args: argparse.Namespace) -> JSONReport:
        """Mesure la copie décalée et le rapport des pics des étoiles appariées."""
        before = np.mean(self.context.before, axis=0)
        after = np.mean(self.context.candidate, axis=0)
        pairs = self.context.pairs
        if not pairs:
            return dict(ghost=None, max_stellar_ghost=None, peak_stars=[],
                        peak_star_count=0, min_stellar_peak_ratio=None)
        fwhm = float(np.median([p['fwhm_before_px'] for p in pairs]))
        ghost = self.ghost_excess(before, after, fwhm)
        ceiling = self.SATURATION_FRACTION * float(np.nanmax(before))
        height = before.shape[0]
        stars = []
        for pair in pairs:
            x = pair['x_before'] - .5
            y = (height - pair['y_before'] - .5 if self.context.top_down
                 else pair['y_before'] - .5)
            star_fwhm = pair['fwhm_before_px']
            b = self.star_peak(before, x, y, star_fwhm)
            a = self.star_peak(after, x, y, star_fwhm)
            if (b is None or a is None or b[0] <= 0 or b[1] >= ceiling
                    or b[0] / b[2] < self.MIN_PEAK_SIGMA):
                continue
            stars.append(dict(reference_id=pair['reference_id'], peak_sigma=b[0] / b[2],
                              ratio=a[0] / b[0]))
        bright = stars
        if len(stars) >= self.MIN_BRIGHT_STARS:
            limit = float(np.quantile([s['peak_sigma'] for s in stars],
                                      self.BRIGHT_STAR_QUANTILE))
            bright = [s for s in stars if s['peak_sigma'] >= limit]
            if len(bright) < self.MIN_BRIGHT_STARS:
                bright = sorted(stars, key=lambda s: -s['peak_sigma'])[:self.MIN_BRIGHT_STARS]
        return dict(
            ghost=None if ghost is None else dict(ghost, fwhm_px=fwhm),
            max_stellar_ghost=None if ghost is None else ghost['excess'],
            peak_stars=stars, peak_star_count=len(bright),
            min_stellar_peak_ratio=float(np.median([s['ratio'] for s in bright]))
            if bright else None,
        )


def _measured_max(channels: list[JSONReport], key: str) -> float | None:
    """Maximum des canaux mesurés ; None seulement si aucun ne l'est.

    Un canal sans étoile jugeable (ciel plat, aucun pic net) ne doit pas
    masquer l'échec franc d'un autre canal.
    """
    values = [c[key] for c in channels if c.get(key) is not None]
    return max(values) if values else None


class ArtifactQualityProcessor(QualityProcessor):
    """Orchestre récursivement bruit historique, anneaux et diagnostics fiables."""

    CONFIG_DEFAULTS = {'quality_mode': 'reliable'}

    stage_key = 'artifacts'
    stage_label = "Qualité — ensemble des contrôles d'artefacts"

    @classmethod
    def add_arguments(cls, parser: argparse.ArgumentParser) -> None:
        """Déclare son mode, puis les options de ses diagnostics enfants."""
        if not cls.has_argument(parser, 'quality_mode'):
            parser.add_argument(
                '--quality-mode', choices=('reliable', 'legacy'),
                default=cls.CONFIG_DEFAULTS['quality_mode'],
                help='Masques et diagnostics fiables (défaut), ou critères historiques',
            )
        super().add_arguments(parser)

    @classmethod
    def parameter_children(cls) -> tuple[type[processor], ...]:
        """Déclare le graphe complet des mesures selon le mode scientifique."""
        return (LegacyNoiseProcessor, StellarRingProcessor, StellarHaloProcessor,
                ChromaticFringeProcessor, StellarGhostProcessor, ReferenceEvaluationProcessor)

    def _process(self, args: argparse.Namespace) -> JSONReport:
        """Assemble les diagnostics indépendants en conservant les champs historiques."""
        from dataclasses import replace
        from lib.restoration_quality import reference_for

        # Contrôles de natures différentes, indépendants : exécutés simultanément.
        reliable = getattr(args, 'quality_mode', 'reliable') != 'legacy'
        reference = reference_for(self.context.source, args) if reliable else None
        # Les contrôles sur l'original n'empruntent à la référence que son
        # moteur de filtres (quality_backend) : leurs plans restent l'original.
        direct = replace(self.context, reference=reference) if reliable else None
        calls: list[tuple[type[QualityProcessor], QualityContext | None]] = [
            (LegacyNoiseProcessor, direct), (StellarRingProcessor, direct),
            (StellarHaloProcessor, direct), (ChromaticFringeProcessor, direct),
            (StellarGhostProcessor, direct),
        ]
        if reliable:
            calls.append((ReferenceEvaluationProcessor,
                          replace(self.context, before=reference.data, reference=reference)))
        noise, rings, halos, fringes, ghosts, *reference_reports = self.children(args, calls)
        channels = [
            dict(before, **ring, **halo) for before, ring, halo
            in zip(noise['channels'], rings['channels'], halos['channels'])
        ]
        result = dict(
            channels=channels,
            max_noise_ratio=max(c['noise_ratio'] for c in channels),
            max_ring_fraction=max(c['ring_fraction'] for c in channels)
                if all(c['ring_fraction'] is not None for c in channels) else None,
            max_dark_halo_fraction=_measured_max(channels, 'dark_halo_fraction'),
            max_bright_ring_fraction=_measured_max(channels, 'bright_ring_fraction'),
            max_brightest_ring_sigma=_measured_max(channels, 'brightest_ring_sigma'),
            max_ring_rebound_fraction=_measured_max(channels, 'ring_rebound_fraction'),
            max_brightest_rebound_sigma=_measured_max(channels, 'brightest_rebound_sigma'),
            max_flat_ring_fraction=_measured_max(channels, 'flat_ring_fraction'),
            chromatic_fringes=fringes,
            max_chromatic_fringe=fringes['chromatic_fringe_added'],
            stellar_ghosts=ghosts,
            max_stellar_ghost=ghosts['max_stellar_ghost'],
            min_stellar_peak_ratio=ghosts['min_stellar_peak_ratio'],
            legacy_noise_ratio=max(c['noise_ratio'] for c in channels),
            high_frequency_residual=channels,
            quality_mode=getattr(args, 'quality_mode', 'reliable'),
        )
        if reliable:
            diagnostics = reference_reports[0]
            result.update(diagnostics)
            result['max_noise_ratio'] = diagnostics['noise']['max_noise_ratio']
            result['enforce_significance'] = reference.enforce_significance
        return result


class RestorationEvaluationProcessor(QualityProcessor):
    """Orchestre récursivement l'évaluation stellaire puis les diagnostics d'image.

    Les contrôles sur tuiles et ouvertures sont indépendants entre eux. Une
    cohorte stellaire insuffisante n'empêche pas les diagnostics indépendants ;
    les mesures exigeant des étoiles restent UNKNOWN si elles manquent. Cette
    classe ne sélectionne aucun moteur : la restauration conserve cette décision.
    """

    stage_key = 'restoration_evaluation'
    stage_label = 'Qualité — évaluation complète de restauration'

    def __init__(self, context: QualityContext, work_dir: Path) -> None:
        """Attache le contexte partagé et le dossier des catalogues du candidat."""
        super().__init__(context)
        self.work_dir = Path(work_dir)

    @classmethod
    def add_arguments(cls, parser: argparse.ArgumentParser) -> None:
        """Déclare les options en parcourant récursivement les contrôles enfants."""
        super().add_arguments(parser)

    @classmethod
    def parameter_children(cls) -> tuple[type[processor], ...]:
        """Déclare les deux branches récursives stellaire et pixels."""
        from lib.quality_star_processors import StellarAssessmentProcessor

        return (ReferencePreparationProcessor, StellarAssessmentProcessor, ArtifactQualityProcessor)

    def _process(self, args: argparse.Namespace) -> JSONReport:
        """Séquence les préparations nécessaires et assemble leurs audits indépendants."""
        from copy import copy
        from dataclasses import replace
        from lib.logging_utils import log_section
        from lib.quality_star_processors import StellarAssessmentProcessor
        from lib.restoration_quality import reference_for

        reused_reference = self.context.reference is not None
        if not reused_reference:
            reference = QualityReference(self.context.source, args)
            self._child_processing.append(reference.preparation_processing)
            self.context = replace(self.context, before=reference.data, reference=reference)
        final_args = copy(args)
        final_args._quality_reference = self.reference()
        stellar = StellarAssessmentProcessor(self.context, self.work_dir)
        precomputed: dict[type[QualityProcessor], ChildOutcome] = {}
        if thread_mode() == 'serial' or reference_for(self.context.source, final_args) is not self.reference():
            comparison = self.run_child(stellar, args)
            log_section('Restauration — Contrôle final : bruit, flux et artefacts', separator='-')
        else:
            # Les contrôles sans paires d'étoiles tournent pendant la détection
            # Siril et les ajustements stellaires ; ils sont repris à leur place.
            log_section('Restauration — Contrôle final : étoiles, bruit, flux et artefacts',
                        separator='-')
            reference_context = replace(self.context, before=self.reference().data)
            early = ((LegacyNoiseProcessor, self.context),
                     *((cls, reference_context) for cls in PAIR_FREE_REFERENCE_CHECKS))
            stellar_outcome, early_outcomes = ordered_map(
                lambda task: task(), [
                    (lambda: self.run_outcome(stellar, args),),
                    (lambda: self.outcomes(final_args, early),),
                ], mode='thread',
            )
            precomputed = {cls: outcome for (cls, _), outcome in zip(early, early_outcomes)}
            if stellar_outcome.processing is not None:
                self._child_processing.append(stellar_outcome.processing)
            if stellar_outcome.error is not None:
                raise stellar_outcome.error
            comparison = stellar_outcome.report
        result = dict(comparison=comparison, reference_preparation_reused=reused_reference)
        context = replace(self.context, pairs=tuple(comparison.get('pairs', ())),
                          precomputed=MappingProxyType(precomputed))
        result['artifacts'] = self.child(ArtifactQualityProcessor, final_args, context)
        return result
