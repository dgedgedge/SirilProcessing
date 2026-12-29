"""Filtres diffus PyTorch CUDA/MPS et référence SciPy CPU.

Les bords reproduisent reflect de SciPy, distinct du padding reflect natif
PyTorch. La médiane paire moyenne ses deux valeurs centrales. Voir
``docs/scripts/postProcess/diffuse-regions.md``.
"""
from __future__ import annotations

from collections.abc import Sequence
from contextlib import nullcontext

import numpy as np
from scipy.ndimage import gaussian_filter

from lib.torch_backend import TorchComputeBackend
from lib.type_defs import JSONReport

class DiffuseFilterBackend(TorchComputeBackend):
    """Sélectionne CPU/CUDA/MPS avant toute fenêtre, sans reprise après panne."""

    BYTES_PER_PIXEL = 128
    # Image entière, par canal : avant et différence, copies de bord, sortie,
    # plans filtrés gardés et seuils (float32).
    IMAGE_BYTES_PER_PIXEL = 48

    def __init__(self, requested: str, maximum_pixels: int, *, requires_float64: bool = False,
                 image_pixels: int = 0) -> None:
        """Estime 128 octets par pixel de fenêtre avant le précontrôle commun CUDA/MPS.

        ``image_pixels`` > 0 propose le mode image entière (``image_multiscale``),
        retenu sur GPU si ses plans tiennent aussi dans 80 % de la mémoire libre.
        """
        if not isinstance(maximum_pixels, int) or maximum_pixels < 0:
            raise ValueError('Nombre maximal de pixels invalide')
        self.windows = self.scales = 0
        self.maximum_pixels = maximum_pixels
        super().__init__(requested, maximum_pixels * self.BYTES_PER_PIXEL,
                         engine='Signal diffus', requires_float64=requires_float64)
        free = self.device_info.get('free_bytes', max(
            0, self.device_info.get('recommended_bytes', 0) - self.device_info.get('driver_allocated_bytes', 0)))
        self.image_mode = (self.name != 'cpu' and image_pixels > 0
                           and image_pixels * self.IMAGE_BYTES_PER_PIXEL <= .8 * free)

    @staticmethod
    def _scale_result(amplitude: float, scale: float, sigma: float) -> JSONReport:
        """Mesure d'une échelle : médiane retirée et son caractère détectable."""
        detectable = bool(abs(amplitude) > 3*sigma/max(1, min(2*np.sqrt(np.pi)*scale, 8)))
        return dict(scale_px=scale, residual_median=amplitude, significant=detectable)

    def image_multiscale(
        self, before: np.ndarray, after: np.ndarray, sigma_plane: np.ndarray,
        windows: Sequence[tuple[slice, slice, np.ndarray, float, float, float]],
        scales: Sequence[float], source_sigma: float,
    ) -> list[tuple[list[JSONReport], bool]]:
        """``multiscale`` des fenêtres d'un canal, filtré une fois sur l'image entière.

        ``windows`` : (lignes, colonnes, ouverture, fond avant, fond après, σ).
        Avant et après − avant sont filtrés une fois par échelle sur toute
        l'image ; chaque fenêtre en extrait sa partie, puis retranche ses fonds
        (noyau de somme 1). L'appelant garantit une marge de fenêtre au moins
        égale au rayon des noyaux autour de l'ouverture : les bords réfléchis
        de la fenêtre n'y entrent pas. Différences d'arrondi float32
        seulement, dans la tolérance du mode fenêtre. Toutes les fenêtres sont
        traitées ensemble à chaque échelle (pixels d'ouverture rassemblés,
        tri par fenêtre puis par valeur) : médianes identiques à celles de
        chaque fenêtre prise seule, une seule lecture du GPU par canal.
        """
        if not self.image_mode:
            raise RuntimeError('Mode image entière non retenu au précontrôle')
        if before.shape != after.shape or before.shape != sigma_plane.shape or before.ndim != 2:
            raise ValueError('Plans diffus 2D de mêmes dimensions requis')
        if any(array.dtype != np.float32 for array in (before, after, sigma_plane)):
            raise ValueError('Mode image entière réservé aux plans float32')
        torch = self.torch
        outputs: list[tuple[list[JSONReport], bool]] = [([], False) for _ in windows]
        if not windows:
            return outputs
        # Niveau commun proche du ciel : avant − niveau est exact pour le ciel
        # (Sterbenz) et la structure filtrée reste petite, avec l'arrondi de
        # la fenêtre centrée sur son fond.
        level = np.float32(np.median([bg_before for _, _, _, bg_before, _, _ in windows]))
        # Pixels d'ouverture de toutes les fenêtres, fenêtre par fenêtre (les
        # ouvertures dilatées peuvent se recouvrir : un pixel figure dans
        # chacune), et fonds retranchés à chaque pixel, arrondis en float32
        # comme le scalaire Python retranché d'un tenseur float32.
        width = before.shape[1]
        pixels, owners, structure_offsets, removed_offsets = [], [], [], []
        for index, (ys, xs, aperture, bg_before, bg_after, _) in enumerate(windows):
            rows, columns = np.nonzero(aperture)
            pixels.append((rows + ys.start) * width + columns + xs.start)
            owners.append(np.full(rows.size, index, np.int32))   # clé de tri int32 (MPS)
            structure_offsets.append(np.full(rows.size, np.float32(bg_before) - level, np.float32))
            removed_offsets.append(np.full(rows.size, bg_after - bg_before, np.float32))
        sizes = np.array([len(entry) for entry in pixels])
        self.windows += len(windows)
        self.scales += len(windows) * len(scales)
        if not sizes.sum():
            return outputs
        with torch.inference_mode():
            def device(values: np.ndarray) -> torch.Tensor:
                return torch.as_tensor(np.concatenate(values), device=self.device)

            planes = torch.as_tensor(np.stack((before - level, after - before)), device=self.device)[:, None]
            pixels, owners = device(pixels), device(owners)
            structure_offsets, removed_offsets = device(structure_offsets), device(removed_offsets)
            threshold = torch.as_tensor(source_sigma*sigma_plane/8, device=self.device).flatten()[pixels]
            starts = torch.as_tensor(np.concatenate(([0], np.cumsum(sizes)[:-1])), device=self.device)
            last = int(sizes.sum()) - 1
            infinity = torch.full((last + 1,), float('inf'), dtype=planes.dtype, device=self.device)
            counts, medians = [], []
            for scale in scales:
                filtered = self._torch_gaussian(planes, scale)
                structure = filtered[0, 0].flatten()[pixels] - structure_offsets
                removed = filtered[1, 0].flatten()[pixels] - removed_offsets
                del filtered
                valid = structure > threshold
                count = torch.zeros(len(windows), dtype=torch.int64, device=self.device)
                count.index_add_(0, owners, valid.to(torch.int64))
                nans = torch.zeros(len(windows), dtype=torch.int64, device=self.device)
                nans.index_add_(0, owners, (valid & torch.isnan(removed)).to(torch.int64))
                # Tri par valeur, puis tri stable par fenêtre : chaque fenêtre
                # garde ses valeurs retenues triées, les exclues (+∞) après.
                keyed = torch.where(valid, removed, infinity)
                order = keyed.argsort(stable=True)
                order = order[owners[order].argsort(stable=True)]
                ordered = keyed[order]
                high = (starts + count // 2).clamp(max=last)
                low = (starts + (count // 2 - 1).clamp(min=0)).clamp(max=last)
                upper, lower = ordered[high], ordered[low]
                middle = torch.where(count % 2 == 1, upper, (lower + upper) / 2)
                medians.append(torch.where(nans > 0, torch.full_like(middle, float('nan')), middle))
                counts.append(count)
            # Une seule lecture par canal : effectifs et médianes de toutes les échelles.
            counts = torch.stack(counts).cpu().numpy()
            medians = torch.stack(medians).cpu().numpy()
        for scale, scale_counts, scale_medians in zip(scales, counts, medians):
            for index, (count, median) in enumerate(zip(scale_counts, scale_medians)):
                if count < 32:
                    continue
                result = self._scale_result(float(median), scale, windows[index][5])
                results, corroborated = outputs[index]
                results.append(result)
                outputs[index] = (results, corroborated or result['significant'])
        return outputs

    def multiscale(
        self, centered: np.ndarray, difference: np.ndarray, aperture: np.ndarray,
        sigma_map: np.ndarray, scales: Sequence[float], source_sigma: float, sigma: float,
    ) -> tuple[list[JSONReport], bool]:
        """Calcule les mêmes mesures, en conservant les types et les seuils CPU.

        Les flux et le bootstrap restent sur CPU. Les fenêtres sont transférées
        successivement ; seuls les effectifs et médianes scalaires reviennent.
        Les plans de types différents sont filtrés séparément sans promotion.
        """
        if (centered.ndim != 2 or centered.shape != difference.shape
                or centered.shape != aperture.shape or centered.shape != sigma_map.shape):
            raise ValueError('Fenêtres diffuses et masques 2D de mêmes dimensions requis')
        if centered.size > self.maximum_pixels:
            raise ValueError('Fenêtre diffuse supérieure au budget mémoire vérifié')
        gpu = self.name != 'cpu'
        if gpu and self.name == 'mps' and any(a.dtype == np.float64 for a in (centered, difference, sigma_map)):
            raise RuntimeError('MPS ne prend pas en charge float64 ; sélectionner CPU avant calcul')
        self.windows += 1
        mixed = centered.dtype != difference.dtype
        if gpu:
            torch = self.torch
            if mixed:
                first = torch.as_tensor(np.ascontiguousarray(centered), device=self.device)[None, None]
                second = torch.as_tensor(np.ascontiguousarray(difference), device=self.device)[None, None]
            else:
                batch = torch.as_tensor(np.stack((centered, difference)), device=self.device)[:, None]
            mask = torch.as_tensor(np.array(aperture, copy=True), device=self.device)
            threshold = torch.as_tensor(source_sigma*sigma_map/8, device=self.device)
        results, corroborated = [], False
        with self.torch.inference_mode() if gpu else nullcontext():
            for scale in scales:
                if gpu:
                    if mixed:
                        structure = self._torch_gaussian(first, scale)[0, 0]
                        removed = self._torch_gaussian(second, scale)[0, 0]
                    else:
                        filtered = self._torch_gaussian(batch, scale)
                        structure, removed = filtered[0, 0], filtered[1, 0]
                    valid = mask & (structure > threshold)
                    count = int(valid.sum().item())
                    amplitude = self._torch_median(removed[valid]) if count >= 32 else None
                else:
                    structure = gaussian_filter(centered, scale)
                    removed = gaussian_filter(difference, scale)
                    valid = aperture & (structure > source_sigma*sigma_map/8)
                    count = int(valid.sum())
                    amplitude = float(np.median(removed[valid])) if count >= 32 else None
                self.scales += 1
                if amplitude is not None:
                    result = self._scale_result(amplitude, scale, sigma)
                    corroborated |= result['significant']
                    results.append(result)
        return results, corroborated

    def report(self) -> JSONReport:
        """Expose le moteur effectif, sa raison et le volume filtré."""
        return dict(name=self.name, implementation='pytorch' if self.name != 'cpu' else 'scipy',
                    mode='image' if self.image_mode else 'window',
                    requested=self.requested, reason=self.reason, required_bytes=self.required_bytes,
                    bytes_per_pixel=self.BYTES_PER_PIXEL, filtered_windows=self.windows,
                    filtered_scales=self.scales, device=self.device_info)
