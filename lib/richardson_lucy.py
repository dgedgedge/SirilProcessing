"""Déconvolution Richardson-Lucy amortie, sur PyTorch CUDA/MPS ou NumPy/SciPy CPU.

Moteur de netteté distinct du rl de Siril, comparé aux autres moteurs par
DeconvolutionProcessor. La recherche est faite pour chaque demi-côté de PSF
de RL_PSF_HALF_WIDTHS_FWHM (2 FWHM comme le rl de Siril, 5 FWHM avec les
ailes de Moffat) ; le meilleur score de sélection accepté l'emporte. À gain
égal, 2 FWHM fait moins remonter le profil des étoiles brillantes (rebond,
StellarHaloProcessor) sur les galaxies, 5 FWHM convient mieux aux étoiles
brillantes à larges halos.

Itération (image étendue par réflexion du demi-côté de la PSF ; marges du
rapport et de l'estimation réfléchies de nouveau à chaque itération) :

    u ← u · ((d / (u ⊛ P)) ⊛ P†)^γ

γ = 1 est l'itération de Lucy (1974) ; la forme à exposant est celle de
Meinel (1986). Avec γ < 1 (--deconvolution-rl-exponent), chaque
sous-itération n'applique qu'une fraction de la correction : γ = 0,25 en
quatre sous-itérations vaut à peu près une itération complète. Les
instantanés sont donnés en itérations équivalentes, n·γ pour n
sous-itérations, et dosent la netteté plus finement qu'une itération
entière : à 1 itération, le gain de FWHM atteint déjà 4 à 8 %, à 2
itérations 8 à 13 %, et les étoiles brillantes y rebondissent. Le rl de
Siril, en descente de gradient, dose de même par son pas.

Amortissement de White (1994), en bruit gaussien : le rapport d / (u ⊛ P) est
ramené vers 1 par le facteur U^(N−1) · (N − (N−1) · U), avec
U = min(1, ((d − u ⊛ P) / (T · σ))²) et N = RL_DAMPING_ORDER. Là où le modèle
reproduit déjà les données à moins de T σ (fond, nébulosité), la correction
s'éteint. σ est la MAD normalisée du plan déconvolué de la zone de recherche,
T vaut --deconvolution-rl-damping ; le seuil absolu T·σ trouvé sur la zone
est repris tel quel sur l'image entière. Un σ recalculé sur l'image entière
dépendrait du cadrage : bien plus faible sur un champ surtout fait de ciel
que sur une zone centrale occupée par une galaxie, il affaiblirait
l'amortissement et laisserait des anneaux. Ce σ mesure la dispersion du
canal, pas le bruit des pixels : sur une image débruitée, il dépasse
largement le bruit des pixels (différences de voisins), et T = 1 laisse les
étoiles seules corrigées. Sur une image non débruitée, σ redevient proche du bruit : T = 1
amortit peu (bruit pur, 20 itérations : ×1,42 contre ×1,46 sans
amortissement ; T = 3 : ×1,03), et c'est le contrôle du bruit qui arrête la
recherche des itérations.

Régularisation par variation totale (RL-TV, Dey et al. 2006), optionnelle
(--deconvolution-rl-tv λ, 0 par défaut : sans régularisation) :

    u ← u · ((d / (u ⊛ P)) ⊛ P†)^γ / (1 − γ · λ · div(∇u / |∇u|))

(λ pondéré par γ : même régularisation par itération équivalente.)

∇ en différences avant, div en différences arrière (son adjoint), sur
l'estimation étendue. |∇u| est régularisé en √(|∇u|² + σ²), σ étant
l'échelle de bruit de l'amortissement : sous le bruit, la direction du
gradient n'a pas de sens. Avec ε → 0, le schéma explicite oscille sur un
fond lisse (damier d'amplitude ≈ 2,5 λu, visible après étirement d'une
image débruitée). Chaque composante de ∇u/|∇u| est bornée par 1, donc
|div| ≤ 4 : λ < RL_TV_MAX garde le dénominateur strictement positif. Le
lissage d'un écart sous le bruit est stable si λ < σ / (4u) : un λ trop
fort fait osciller les zones brillantes et lisses.

Une image RGB est déconvoluée sur sa luminance L (moyenne des trois canaux),
puis chaque canal est multiplié par L'/L : la teinte de chaque pixel est
conservée. Déconvoluer chaque canal séparément raidit les bords R, G, B
indépendamment et rend visible leur léger décalage d'origine (≈ 0,6 px) :
liseré bleu d'un côté, orangé de l'autre (voir ChromaticFringeProcessor).

Le calcul suit --compute-backend (ou --deconvolution-rl-backend) :
TorchComputeBackend choisit CUDA, MPS ou CPU avant tout calcul, mémoire
comprise ; aucune reprise CPU après une panne. Calcul en float32 partout, y
compris sur CPU (MPS n'a pas de float64).

Le nombre d'itérations est choisi comme le pas de Siril : instantanés
croissants sur la zone centrale, contrôlés aussi sur la zone des étoiles
brillantes (_bright_crop), arrêt au premier défaut d'artefact, puis contrôle
sur l'image entière, en repliant vers moins d'itérations si des artefacts y
apparaissent.
"""
from __future__ import annotations

import argparse
import logging
from collections.abc import Mapping, Sequence
from contextlib import nullcontext
from pathlib import Path
from typing import Any

import numpy as np
import scipy.fft
from astropy.io import fits

from lib.compute_config import ComputeConfig
from lib.deconvolution import (
    PSF_MAX_SIZE, SirilDeconvolutionProcessor, _DeconvolutionExecution,
)
from lib.logging_utils import log_duration
from lib.torch_backend import TorchComputeBackend
from lib.type_defs import JSONReport

# Demi-côtés de la PSF essayés, en FWHM des étoiles choisies ; le meilleur
# score de sélection accepté l'emporte. À gain égal, 1 itération sans
# amortissement : rebond des plus brillantes 0,01 σ (2 FWHM, comme le rl de
# Siril) contre 0,31 σ (5 FWHM) sur une galaxie ; sur un amas d'étoiles
# brillantes à larges halos, 2 FWHM est refusé dès 1 itération (rebonds) et
# 5 FWHM accepté à 2 itérations.
RL_PSF_HALF_WIDTHS_FWHM = (2.0, 5.0)
# Exposant γ de la correction (Meinel 1986) : fraction d'itération par
# sous-itération, ce qui fixe le pas des instantanés.
RL_EXPONENT = 0.25
# Instantanés évalués, en itérations équivalentes (multiples de γ), sur la
# zone puis sur l'image entière ; le premier défaut d'artefact arrête la
# recherche. Dosage fin jusqu'à 2 itérations, où les rebonds apparaissent.
RL_CHECKPOINTS = (0.25, 0.5, 0.75, 1, 1.25, 1.5, 2, 3, 5, 10, 20, 40)
# Plafond des sous-itérations.
RL_MAX_ITERATIONS = 1000
# Seuil d'amortissement T en σ du plan déconvolué (luminance en RGB, voir le
# docstring du module). Sans amortissement, le bruit augmente et un anneau
# apparaît sur les étoiles les plus brillantes en quelques itérations.
RL_DAMPING_SIGMA = 1.0
RL_DAMPING_ORDER = 10
# Échelle du seuil d'amortissement (#73, essai) : intensity, la dispersion des
# intensités du plan (défaut historique) ; pixel, le bruit de pixel (différences
# de voisins) ; relative, ce bruit de pixel comme plancher et une tolérance
# relative à l'éclat au-dessus du fond local.
# poisson : seuil T·√(σ_pixel² + s·max(0, modèle − fond)), s pente variance/signal
# estimée sur l'image (variance_slope).
RL_DAMPING_SCALES = ('intensity', 'pixel', 'relative', 'poisson')
RL_DAMPING_RELATIVE = 0.1
# Réglage d'amortissement candidat (#73, essai B3 : échelle, T, k), cherché pour
# chaque largeur de PSF en plus du réglage demandé avec
# --deconvolution-rl-relative-candidate ; le score de sélection départage.
RL_RELATIVE_CANDIDATE = ('relative', 3.0, 0.3)
# Essais sur l'image entière : nombres d'itérations acceptés sur la zone, du
# plus grand au plus petit ; un refus sans artefact (gain insuffisant) arrête
# le repli, moins d'itérations ne gagnant pas davantage.
RL_MAX_FULL_TRIALS = 3
# Plancher du modèle et des données : évite la division par zéro.
RL_FLOOR = 1e-12
# Luminance sous laquelle L'/L n'est pas reporté sur les canaux (fond nul ou
# négatif après extraction du gradient) : l'écart L' − L y est ajouté. Bien
# sous le fond de ciel d'une image étalonnée (de l'ordre de 1e-3 en [0, 1]).
RL_LUMINANCE_FLOOR = 1e-6
# Régularisation TV (Dey et al. 2006) : λ < 1/4 garde 1 − λ·div > 0
# (|div| ≤ 4) ; |∇u| régularisé par le bruit σ (voir le docstring).
RL_TV_LAMBDA = 0.0
RL_TV_MAX = 0.25


def fft_shape(height: int, width: int, psf_size: int) -> tuple[int, int]:
    """Taille FFT rapide d'une convolution linéaire de l'image étendue par la PSF."""
    half = psf_size // 2
    return tuple(scipy.fft.next_fast_len(n + 2 * half + psf_size - 1, real=True)
                 for n in (height, width))


def channel_sigma(plane: np.ndarray) -> float:
    """MAD normalisée du canal entier, échelle de l'amortissement."""
    median = float(np.median(plane))
    return 1.4826 * float(np.median(np.abs(plane - median)))


def pixel_sigma(plane: np.ndarray) -> float:
    """Bruit de pixel : MAD normalisée des différences de voisins, divisée par √2.

    Différences horizontales et verticales ; une structure lisse s'y annule.
    Sur une image débruitée, le bruit résiduel est corrélé et ce σ le sous-estime.
    """
    differences = np.concatenate([np.diff(plane, axis=1).ravel(), np.diff(plane, axis=0).ravel()])
    median = float(np.median(differences))
    return 1.4826 * float(np.median(np.abs(differences - median))) / float(np.sqrt(2))


def variance_slope(plane: np.ndarray, background: np.ndarray, window: int) -> float:
    """Pente s de la variance du bruit de pixel en fonction du signal au-dessus du fond.

    Bruit de Poisson et de lecture : σ² = σ_fond² + s·(signal − fond), s = 1/gain
    en unités du plan. Tuiles de côté ``window`` : variance par pixel_sigma,
    signal par la médiane de (plan − fond) ; régression des moindres carrés
    sur les tuiles au signal positif. Rend 0 si la pente n'est pas positive
    ou les tuiles trop peu nombreuses.
    """
    h, w = plane.shape
    signal, variance = [], []
    for y in range(0, h - window + 1, window):
        for x in range(0, w - window + 1, window):
            tile = plane[y:y + window, x:x + window]
            signal.append(float(np.median(tile - background[y:y + window, x:x + window])))
            variance.append(pixel_sigma(tile) ** 2)
    signal, variance = np.asarray(signal), np.asarray(variance)
    keep = signal > 0
    if keep.sum() < 8 or np.ptp(signal[keep]) <= 0:
        return 0.
    slope = float(np.polyfit(signal[keep], variance[keep], 1)[0])
    return slope if np.isfinite(slope) and slope > 0 else 0.


def local_background(plane: np.ndarray, window: int) -> np.ndarray:
    """Fond local : médiane glissante de côté ``window`` px, calculée sur l'image réduite."""
    from scipy.ndimage import median_filter, zoom

    factor = max(1, window // 16)
    small = plane[::factor, ::factor]
    size = max(3, (window // factor) | 1)
    background = median_filter(small, size=size, mode='reflect')
    if factor > 1:
        background = zoom(background, (plane.shape[0] / small.shape[0],
                                       plane.shape[1] / small.shape[1]), order=1)
        background = background[:plane.shape[0], :plane.shape[1]]
    return np.asarray(background, dtype=np.float32)


class RichardsonLucyBackend(TorchComputeBackend):
    """Richardson-Lucy amorti, PyTorch sur CUDA/MPS ou NumPy/SciPy sur CPU."""

    # Image étendue, estimation, modèle, rapport, tampons FFT et spectres
    # complexes, en float32, avec marge.
    BYTES_PER_PIXEL = 96
    # Gradient, champ unitaire et divergence de la régularisation TV.
    TV_BYTES_PER_PIXEL = 24

    def __init__(self, requested: str, maximum_pixels: int, tv: bool = False) -> None:
        """Contrôle le moteur et la mémoire pour la plus grande FFT prévue."""
        if not isinstance(maximum_pixels, int) or maximum_pixels < 0:
            raise ValueError('Nombre maximal de pixels invalide')
        self.maximum_pixels = maximum_pixels
        per_pixel = self.BYTES_PER_PIXEL + (self.TV_BYTES_PER_PIXEL if tv else 0)
        super().__init__(requested, maximum_pixels * per_pixel,
                         engine='Déconvolution Richardson-Lucy')

    def deconvolve(
        self, plane: np.ndarray, psf: np.ndarray, checkpoints: Sequence[int],
        sigma: float, damping: float, tv: float = RL_TV_LAMBDA,
        exponent: float = 1.0, relative: float = 0.,
        background: np.ndarray | None = None, slope: float = 0.,
        start: tuple[int, np.ndarray] | None = None,
    ) -> dict[int, np.ndarray]:
        """Déconvolue un plan 2D ; rend l'estimation (float32) à chaque instantané.

        ``psf`` est carrée, de côté impair, dans l'orientation du plan.
        ``damping`` est le seuil T en σ (0 : Richardson-Lucy classique).
        ``tv`` est le poids λ de la variation totale, dans [0, RL_TV_MAX[
        (0 : sans régularisation) ; ``sigma`` régularise alors |∇u|.
        ``exponent`` est γ, dans ]0, 1] ; ``checkpoints`` compte les
        sous-itérations. ``relative`` > 0 remplace le seuil T·σ par
        max(T·σ, relative · (modèle − background)), ``background`` étant le
        fond local, de la forme du plan. ``slope`` > 0 (sans ``relative``)
        le remplace par T·√(σ² + slope·max(0, modèle − background)).
        ``start`` = (k, estimation rendue à la sous-itération k par un appel
        aux mêmes entrées) reprend le calcul après k : l'état d'une itération
        est entièrement défini par l'intérieur de l'estimation (marges
        réfléchies), le résultat est celui d'un calcul d'un seul tenant.
        Lève ValueError sur des entrées invalides ou une FFT hors budget.
        """
        plane = np.asarray(plane, dtype=np.float32)
        psf = np.asarray(psf, dtype=np.float32)
        if plane.ndim != 2 or not np.isfinite(plane).all():
            raise ValueError('Plan 2D fini requis pour Richardson-Lucy')
        if (psf.ndim != 2 or psf.shape[0] != psf.shape[1] or psf.shape[0] % 2 != 1
                or not np.isfinite(psf).all() or psf.min() < 0 or psf.sum() <= 0):
            raise ValueError('PSF carrée, impaire, positive et de somme non nulle requise')
        steps = sorted(set(int(n) for n in checkpoints))
        first = 0 if start is None else start[0]
        if not steps or steps[0] < 1 or steps[-1] > RL_MAX_ITERATIONS:
            raise ValueError(f'Itérations entre 1 et {RL_MAX_ITERATIONS} requises')
        if start is not None:
            initial = np.asarray(start[1], dtype=np.float32)
            if (isinstance(first, bool) or not isinstance(first, (int, np.integer)) or first < 1
                    or steps[0] <= first or initial.shape != plane.shape
                    or not np.isfinite(initial).all()):
                raise ValueError('Reprise : estimation finie de la forme du plan, '
                                 'instantanés après la sous-itération de reprise requis')
        if damping < 0 or not np.isfinite(damping) or (damping and not (np.isfinite(sigma) and sigma > 0)):
            raise ValueError('Amortissement positif et bruit σ fini non nul requis')
        if not np.isfinite(tv) or not 0 <= tv < RL_TV_MAX:
            raise ValueError(f'Poids TV entre 0 et {RL_TV_MAX} (exclu) requis')
        if not np.isfinite(exponent) or not 0 < exponent <= 1:
            raise ValueError('Exposant γ dans ]0 ; 1] requis')
        if slope and (relative or not damping or background is None
                      or np.shape(background) != plane.shape or not np.isfinite(slope)):
            raise ValueError('Seuil poissonnien : amortissement et fond requis, sans tolérance relative')
        if relative and (not damping or background is None
                         or np.shape(background) != plane.shape or not np.isfinite(relative)
                         or relative < 0):
            raise ValueError('Tolérance relative : amortissement et fond de la forme du plan requis')
        if tv and not (np.isfinite(sigma) and sigma > 0):
            raise ValueError('Bruit σ fini non nul requis pour la régularisation TV')
        epsilon2 = float(sigma) ** 2 if tv else 0.
        half = psf.shape[0] // 2
        if min(plane.shape) <= half:
            raise ValueError('Image plus petite que la demi-PSF')
        shape = fft_shape(*plane.shape, psf.shape[0])
        if shape[0] * shape[1] > self.maximum_pixels:
            raise ValueError('FFT supérieure au budget mémoire vérifié')
        kernel = np.zeros(shape, dtype=np.float32)
        kernel[:psf.shape[0], :psf.shape[1]] = psf / psf.sum()
        kernel = np.roll(kernel, (-half, -half), axis=(0, 1))
        threshold = float(damping * sigma) if damping else 0.
        order = RL_DAMPING_ORDER
        gpu = self.name != 'cpu'
        if gpu:
            torch = self.torch

            def asarray(values: np.ndarray) -> torch.Tensor:
                return torch.as_tensor(np.ascontiguousarray(values), device=self.device)

            def pad(values: torch.Tensor) -> torch.Tensor:
                # mode reflect de PyTorch = reflect de NumPy (bord non répété).
                return torch.nn.functional.pad(values[None, None], (half,) * 4, mode='reflect')[0, 0]

            def rfft(values: torch.Tensor) -> torch.Tensor:
                return torch.fft.rfft2(values, s=shape)

            def irfft(values: torch.Tensor) -> torch.Tensor:
                return torch.fft.irfft2(values, s=shape)

            def floor(values: torch.Tensor) -> torch.Tensor:
                return torch.clamp(values, min=RL_FLOOR)

            def ceiling(values: torch.Tensor) -> torch.Tensor:
                return torch.clamp(values, max=1.)

            conjugate, to_numpy, context = torch.conj, self.numpy, torch.inference_mode()
            zeros, root = torch.zeros_like, torch.sqrt
        else:
            def asarray(values: np.ndarray) -> np.ndarray:
                return values

            def pad(values: np.ndarray) -> np.ndarray:
                return np.pad(values, half, mode='reflect')

            def rfft(values: np.ndarray) -> np.ndarray:
                return scipy.fft.rfft2(values, s=shape, workers=-1)

            def irfft(values: np.ndarray) -> np.ndarray:
                return scipy.fft.irfft2(values, s=shape, workers=-1).astype(np.float32, copy=False)

            def floor(values: np.ndarray) -> np.ndarray:
                return np.maximum(values, np.float32(RL_FLOOR))

            def ceiling(values: np.ndarray) -> np.ndarray:
                return np.minimum(values, np.float32(1.))

            conjugate, to_numpy, context = np.conj, np.asarray, nullcontext()
            zeros, root = np.zeros_like, np.sqrt
        results: dict[int, np.ndarray] = {}
        with context:
            spectrum = rfft(asarray(kernel))
            mirrored = conjugate(spectrum)
            height, width = plane.shape[0] + 2 * half, plane.shape[1] + 2 * half

            def convolve(values, transfer):
                return irfft(rfft(values) * transfer)[:height, :width]

            def tv_denominator(values):
                # 1 − λ·div(∇u/|∇u|) : différences avant (dernière nulle),
                # divergence par différences arrière, opposée de l’adjoint du gradient.
                gx, gy = zeros(values), zeros(values)
                gx[:, :-1] = values[:, 1:] - values[:, :-1]
                gy[:-1] = values[1:] - values[:-1]
                norm = root(gx * gx + gy * gy + epsilon2)
                gx, gy = gx / norm, gy / norm
                div = zeros(values)
                div[:, 0] = gx[:, 0]
                div[:, 1:] = gx[:, 1:] - gx[:, :-1]
                div[0] += gy[0]
                div[1:] += gy[1:] - gy[:-1]
                return 1 - exponent * tv * div

            data = pad(floor(asarray(plane)))
            if relative or slope:
                fond = pad(asarray(np.asarray(background, dtype=np.float32)))
                gain = float(slope) / float(sigma) ** 2
            if start is None:
                estimate = data.clone() if gpu else data.copy()
            else:
                estimate = pad(asarray(initial))
            for iteration in range(first + 1, steps[-1] + 1):
                model = floor(convolve(estimate, spectrum))
                ratio = data / model
                if threshold:
                    limit = threshold
                    if relative:
                        excess = relative * (model - fond)
                        limit = excess.clamp(min=threshold) if gpu else np.maximum(excess, threshold)
                    elif slope:
                        excess = (model - fond).clamp(min=0) if gpu else np.maximum(model - fond, 0)
                        limit = threshold * root(1 + gain * excess)
                    u = ceiling(((data - model) / limit) ** 2)
                    ratio = 1 + (ratio - 1) * u ** (order - 1) * (order - (order - 1) * u)
                # Marges du rapport puis de l'estimation reprises par réflexion de
                # l'intérieur : le modèle y est faussé par les zéros hors image, et
                # l'erreur gagnerait un demi-côté de PSF vers l'intérieur à chaque
                # itération (fond plat bombé au bord).
                ratio = pad(ratio[half:-half, half:-half])
                correction = convolve(ratio, mirrored)
                if exponent != 1:
                    correction = floor(correction) ** exponent
                update = estimate * correction
                if tv:
                    update = update / tv_denominator(estimate)
                estimate = pad(update[half:-half, half:-half])
                if iteration in steps:
                    results[iteration] = np.array(
                        to_numpy(estimate[half:-half, half:-half]), dtype=np.float32)
        return results


def luminance_planes(planes: np.ndarray) -> np.ndarray:
    """Plan à déconvoluer : la luminance (moyenne des canaux) d'un RGB, sinon le plan mono.

    Rend un tableau (1, hauteur, largeur) en float32.
    """
    return planes.mean(axis=0, keepdims=True, dtype=np.float32) if len(planes) == 3 else planes


def apply_luminance(planes: np.ndarray, luminance: np.ndarray, restored: np.ndarray) -> np.ndarray:
    """Reporte la luminance déconvoluée sur chaque canal en conservant la teinte.

    Chaque canal est multiplié par L'/L, où L est ``luminance`` et L'
    ``restored``. Sous RL_LUMINANCE_FLOOR, l'écart L' − L est ajouté à chaque
    canal, pour éviter une division instable. Sans canal de couleur (mono),
    rend ``restored``.

    Parameters
    ----------
    planes : numpy.ndarray
        Canaux d'origine, (canaux, hauteur, largeur).
    luminance, restored : numpy.ndarray
        Luminance avant et après déconvolution, (hauteur, largeur).
    """
    if len(planes) != 3:
        return restored[None].astype(np.float32, copy=False)
    safe = luminance > RL_LUMINANCE_FLOOR
    gain = np.where(safe, restored / np.where(safe, luminance, 1), 1).astype(np.float32)
    offset = np.where(safe, 0, restored - luminance).astype(np.float32)
    return planes * gain[None] + offset[None]


class RichardsonLucyRun:
    """Instantanés d'un FITS calculés et écrits à la demande.

    Le FITS est lu, la luminance d'un RGB extraite et l'échelle
    d'amortissement fixée à la construction (mêmes conventions que
    deconvolve_fits) ; ``report`` est alors complet. ``write`` calcule un
    instantané en reprenant depuis le dernier calculé (reprise exacte, voir
    RichardsonLucyBackend.deconvolve), avec ceux de ``outputs`` qui le
    précèdent, puis écrit son FITS. Une recherche arrêtée tôt ne calcule
    ni n'écrit les instantanés suivants ; la mémoire du moteur est rendue
    entre deux appels.
    """

    def __init__(
        self, source: Path | str, outputs: Mapping[int, Path], psf: np.ndarray, damping: float,
        backend: RichardsonLucyBackend, sigmas: Sequence[float] | None = None,
        tv: float = RL_TV_LAMBDA, exponent: float = 1.0,
        scale: str = 'intensity', relative: float = RL_DAMPING_RELATIVE,
    ) -> None:
        """Prépare le plan déconvolué ; aucun instantané n'est encore calculé."""
        with fits.open(source, memmap=False) as hdul:
            raw, header = hdul[0].data, hdul[0].header.copy()
        if raw is None or raw.ndim not in (2, 3):
            raise ValueError(f'FITS mono ou RGB requis : {source}')
        maximum = float(np.iinfo(raw.dtype).max) if np.issubdtype(raw.dtype, np.integer) else 1.
        planes = np.asarray(raw, dtype=np.float32) / np.float32(maximum)
        planes = planes[None] if planes.ndim == 2 else planes
        self.top_down = header.get('ROWORDER', 'BOTTOM-UP') == 'TOP-DOWN'
        if self.top_down:
            planes = planes[:, ::-1]
        work = luminance_planes(planes)
        if sigmas is None:
            sigmas = [channel_sigma(work[0]) if scale == 'intensity' else pixel_sigma(work[0])]
        elif len(sigmas) != 1:
            raise ValueError('Une seule échelle d\'amortissement requise (plan déconvolué)')
        sigmas = [float(sigma) for sigma in sigmas]
        background, slope = None, 0.
        if scale in ('relative', 'poisson') and damping:
            # Fenêtre du fond : quatre côtés de PSF, assez large devant les étoiles.
            window = 4 * psf.shape[0]
            background = local_background(work[0], window)
            if scale == 'poisson':
                slope = variance_slope(work[0], background, window)
        for key in ('BZERO', 'BSCALE'):
            header.remove(key, ignore_missing=True)
        self.source, self.outputs = Path(source), dict(outputs)
        self.planes, self.plane, self.header, self.mono = planes, work[0], header, raw.ndim == 2
        self.backend, self.psf = backend, psf
        self.settings = (sigmas[0], damping, tv, exponent,
                         relative if scale == 'relative' and background is not None else 0.,
                         background, slope)
        self.state: tuple[int, np.ndarray] | None = None
        self.pending: dict[int, np.ndarray] = {}
        self.written: set[int] = set()
        self.report: JSONReport = dict(
            channel_sigma=sigmas, damping_sigma=damping, tv_lambda=tv,
            damping_scale=scale, damping_relative=relative if scale == 'relative' else None,
            variance_slope=slope if scale == 'poisson' else None,
            exponent=exponent, iterations=sorted(self.outputs),
            deconvolved_plane='luminance' if len(planes) == 3 else 'mono',
            compute_backend=backend.name)

    def write(self, iteration: int) -> Path:
        """Écrit l'instantané de ``iteration`` sous-itérations (clé de outputs) ; rend son chemin.

        Un instantané déjà écrit n'est pas recalculé. Les instantanés de
        outputs compris entre le dernier calculé et celui-ci sont calculés du
        même passage et gardés en mémoire jusqu'à leur écriture.
        """
        path = self.outputs[iteration]
        if iteration in self.written:
            return path
        if iteration not in self.pending:
            done = 0 if self.state is None else self.state[0]
            if iteration < done:
                raise ValueError('Instantané antérieur à la reprise sans résultat gardé')
            steps = [n for n in sorted(self.outputs) if done < n <= iteration]
            result = self.backend.deconvolve(self.plane, self.psf, steps, *self.settings,
                                             start=self.state)
            self.pending.update(result)
            self.state = (iteration, result[iteration])
        stack = apply_luminance(self.planes, self.plane, self.pending.pop(iteration))
        if self.top_down:
            # Copie contiguë : astropy écrit une vue retournée par petits
            # morceaux, environ 15 fois plus lentement.
            stack = np.ascontiguousarray(stack[:, ::-1])
        fits.writeto(path, stack[0] if self.mono else stack, self.header, overwrite=True)
        self.written.add(iteration)
        return path


def deconvolve_fits(
    source: Path | str, outputs: Mapping[int, Path], psf: np.ndarray, damping: float,
    backend: RichardsonLucyBackend, sigmas: Sequence[float] | None = None,
    tv: float = RL_TV_LAMBDA, exponent: float = 1.0,
    scale: str = 'intensity', relative: float = RL_DAMPING_RELATIVE,
) -> JSONReport:
    """Déconvolue un FITS (luminance d'un RGB) et écrit un FITS float32 par instantané.

    ``psf`` est dans l'orientation de Siril (origine en bas) : les plans d'un
    FITS TOP-DOWN sont retournés pour le calcul, puis remis dans leur ordre.
    Les FITS entiers sont ramenés à [0, 1] comme Siril en 32 bits ; l'en-tête
    est conservé, sans BZERO/BSCALE. Un RGB est déconvolué sur sa luminance,
    reportée sur les canaux par apply_luminance. ``sigmas`` impose l'échelle
    d'amortissement du plan déconvolué (une valeur) ; à défaut,
    channel_sigma de ce plan. ``tv`` est le poids λ de la variation totale,
    ``exponent`` l'exposant γ ; les clés de ``outputs`` comptent les
    sous-itérations. Tous les instantanés sont calculés d'un passage
    (RichardsonLucyRun pour un calcul à la demande).
    Rend σ (liste d'une valeur, clé ``channel_sigma``), λ, le plan
    déconvolué et le moteur utilisé.
    """
    if not outputs:
        raise ValueError(f'Itérations entre 1 et {RL_MAX_ITERATIONS} requises')
    run = RichardsonLucyRun(source, outputs, psf, damping, backend, sigmas, tv, exponent,
                            scale, relative)
    run.write(max(run.outputs))
    for iteration in sorted(run.outputs):
        run.write(iteration)
    return run.report


def rl_label(dose: float) -> str:
    """Suffixe d'instantané : it005 pour 5 itérations, it000p25 pour 0,25.

    Partie fractionnaire de deux à six décimales, zéros finaux retirés au-delà
    de la deuxième.
    """
    if float(dose).is_integer():
        return f'it{int(dose):03d}'
    whole, fraction = f'{dose:.6f}'.split('.')
    return f'it{int(whole):03d}p{fraction[:2] + fraction[2:].rstrip("0")}'


class _RichardsonLucyExecution(_DeconvolutionExecution):
    """Recherche du nombre d'itérations, sur la même PSF, la même zone et les mêmes contrôles."""

    psf_half_width_fwhm = RL_PSF_HALF_WIDTHS_FWHM[0]

    def __init__(
        self, input_path: Path | str, output_path: Path | str,
        args: argparse.Namespace | None,
    ) -> None:
        """Valide les options propres puis contrôle le moteur de calcul avant tout essai."""
        super().__init__(input_path, output_path, args)
        # La taille fixe de --deconvolution-psf-size vise le rl de Siril.
        self.size = 'auto'
        checkpoints = self._option('rl_iterations', None)
        exponent = self._option('rl_exponent', RL_EXPONENT)
        widths = self._option('rl_psf_widths', list(RL_PSF_HALF_WIDTHS_FWHM))
        if (not isinstance(widths, (list, tuple)) or not widths or any(
                isinstance(w, bool) or not isinstance(w, (int, float)) or not np.isfinite(w)
                or w <= 0 for w in widths)):
            raise ValueError('deconvolution-rl-psf-widths : demi-côtés positifs en FWHM')
        self.psf_widths = list(dict.fromkeys(float(w) for w in widths))
        damping = self._option('rl_damping', RL_DAMPING_SIGMA)
        tv = self._option('rl_tv', RL_TV_LAMBDA)
        scale = self._option('rl_damping_scale', 'intensity')
        relative = self._option('rl_damping_relative', RL_DAMPING_RELATIVE)
        if scale not in RL_DAMPING_SCALES:
            raise ValueError('deconvolution-rl-damping-scale : ' + ', '.join(RL_DAMPING_SCALES))
        if (isinstance(relative, bool) or not isinstance(relative, (int, float))
                or not np.isfinite(relative) or relative < 0):
            raise ValueError('deconvolution-rl-damping-relative doit être un nombre positif ou nul')
        if (isinstance(exponent, bool) or not isinstance(exponent, (int, float))
                or not np.isfinite(exponent) or not 0 < exponent <= 1):
            raise ValueError('deconvolution-rl-exponent doit être dans ]0 ; 1]')
        if checkpoints is None:
            # Instantanés par défaut arrondis au multiple de γ le plus proche
            # (γ au moins), dédoublonnés, dans la limite des sous-itérations.
            steps = sorted({max(1, int(np.floor(round(n / exponent, 9) + .5)))
                            for n in RL_CHECKPOINTS})
            checkpoints = [round(k * exponent, 12) for k in steps if k <= RL_MAX_ITERATIONS]
        if (not isinstance(checkpoints, (list, tuple)) or not checkpoints or any(
                isinstance(n, bool) or not isinstance(n, (int, float)) or not np.isfinite(n)
                or n <= 0 or abs(n / exponent - round(n / exponent)) > 1e-6
                or round(n / exponent) > RL_MAX_ITERATIONS for n in checkpoints)):
            raise ValueError(
                f'deconvolution-rl-iterations : multiples positifs de l\'exposant '
                f'{exponent:g}, au plus {RL_MAX_ITERATIONS} sous-itérations')
        if len({rl_label(float(n)) for n in checkpoints}) < len(set(map(float, checkpoints))):
            raise ValueError('deconvolution-rl-iterations : doses distinctes à 10⁻⁶ près requises')
        if (isinstance(damping, bool) or not isinstance(damping, (int, float))
                or not np.isfinite(damping) or damping < 0):
            raise ValueError('deconvolution-rl-damping doit être un nombre positif ou nul')
        if (isinstance(tv, bool) or not isinstance(tv, (int, float))
                or not np.isfinite(tv) or not 0 <= tv < RL_TV_MAX):
            raise ValueError(f'deconvolution-rl-tv doit être dans [0 ; {RL_TV_MAX}[')
        self.exponent = float(exponent)
        self.checkpoints = sorted({float(n) for n in checkpoints})
        self.damping = float(damping)
        self.tv = float(tv)
        self.damping_scale, self.damping_relative = scale, float(relative)
        # Réglages d'amortissement cherchés : le demandé d'abord (prioritaire à
        # score égal), puis le candidat relatif s'il est demandé et distinct.
        self.damping_settings = [(scale, self.damping, self.damping_relative)]
        if self._option('rl_relative_candidate', False):
            candidate = (RL_RELATIVE_CANDIDATE[0], float(RL_RELATIVE_CANDIDATE[1]),
                         float(RL_RELATIVE_CANDIDATE[2]))
            if candidate != self.damping_settings[0]:
                self.damping_settings.append(candidate)
        self.damping_suffix = ''
        self.backend = RichardsonLucyBackend(
            ComputeConfig.requested(self.args, 'deconvolution_rl_backend'),
            int(np.prod(fft_shape(*self.shape[-2:], PSF_MAX_SIZE))), tv=bool(self.tv),
        )
        self.result.update(
            method='Richardson-Lucy amorti (White 1994)'
                   + (', régularisé TV (Dey et al. 2006)' if self.tv else ''),
            iterations=self.checkpoints, exponent=self.exponent,
            damping_sigma=self.damping, tv_lambda=self.tv,
            damping_scale=self.damping_scale,
            damping_relative=self.damping_relative if self.damping_scale == 'relative' else None,
            damping_candidates=[self._damping_report(d) for d in self.damping_settings[1:]],
            psf_size='auto', psf_method='stars',
            regularization='tv' if self.tv else None, alphas=None,
            compute_backend=self.backend.report(),
        )

    def _run_rl(
        self, source: Path, psf: Path, outputs: Mapping[int, Path],
        sigmas: Sequence[float] | None = None,
    ) -> RichardsonLucyRun:
        """Prépare les instantanés prévus (itérations équivalentes), calculés par _rl_output."""
        kernel = fits.getdata(psf).astype(np.float32)
        doses = sorted(outputs)
        outputs = {self._steps(dose): path for dose, path in outputs.items()}
        with log_duration(
            f'Préparation Richardson-Lucy — {Path(source).name}',
            self.result.setdefault('timings', {}), 'rl_seconds',
        ):
            run = RichardsonLucyRun(source, outputs, kernel, self.damping, self.backend, sigmas,
                                    self.tv, self.exponent, self.damping_scale,
                                    self.damping_relative)
        logging.info('Richardson-Lucy %s : instantanés prévus à %s itérations équivalentes '
                     '(γ %g), calculés à la demande, amortissement %g σ, TV λ %g, moteur %s',
                     Path(source).name, ', '.join(f'{d:g}' for d in doses), self.exponent,
                     self.damping, self.tv, self.backend.name)
        return run

    def _rl_output(self, run: RichardsonLucyRun, dose: float) -> Path:
        """Calcule si besoin et écrit l'instantané ``dose`` ; cumule la durée."""
        with log_duration(
            f'Déconvolution Richardson-Lucy — {run.source.name}, {dose:g} itérations équivalentes',
            self.result.setdefault('timings', {}), 'rl_seconds',
        ):
            return run.write(self._steps(dose))

    @staticmethod
    def _damping_report(setting: tuple[str, float, float]) -> dict[str, Any]:
        """Réglage d'amortissement tel que consigné dans les rapports."""
        scale, damping, relative = setting
        return dict(damping_scale=scale, damping_sigma=damping,
                    damping_relative=relative if scale == 'relative' else None)

    def _use_damping(self, index: int) -> None:
        """Applique le réglage d'amortissement n° ``index`` aux essais suivants.

        Le réglage demandé (0) garde les noms de fichiers et étiquettes
        historiques ; un candidat ajoute un suffixe (échelle, T, k).
        """
        self.damping_scale, self.damping, self.damping_relative = self.damping_settings[index]
        self.damping_suffix = '' if index == 0 else (
            f'_{self.damping_scale}{self.damping:g}k{self.damping_relative:g}')

    def _steps(self, dose: float) -> int:
        """Sous-itérations d'un instantané donné en itérations équivalentes."""
        return int(round(dose / self.exponent))

    def _rl_trial(
        self, source: Path, before_catalog: Path, psf: Path, rl: RichardsonLucyRun,
        iterations: float, label: str, width: float,
    ) -> JSONReport:
        """Calcule puis évalue un instantané.

        Une erreur de calcul est propagée (erreur de la recherche, comme une
        préparation impossible) ; une erreur d'évaluation reste un diagnostic
        local.
        """
        logging.info('Déconvolution essai %d (%s), %g itérations équivalentes',
                     len(self.result['attempts']) + 1, label, iterations)
        run = rl.report
        candidate = self._rl_output(rl, iterations)
        try:
            return self._assess_candidate(
                source, before_catalog, candidate, label, f'{iterations:g} itérations',
                dict(psf_path=str(psf), psf_half_width_fwhm=width,
                     iterations=iterations, exponent=self.exponent,
                     sub_iterations=self._steps(iterations), damping_sigma=self.damping,
                     damping_scale=self.damping_scale,
                     damping_relative=(self.damping_relative
                                       if self.damping_scale == 'relative' else None),
                     tv_lambda=self.tv,
                     channel_sigma=run['channel_sigma'], compute_backend=run['compute_backend'],
                     deconvolved_plane=run.get('deconvolved_plane')),
            )
        except (ValueError, RuntimeError) as error:
            return self._record_failure(label, error, candidate=True)

    def _select_candidate(self, before: Path) -> JSONReport | None:
        """Recherche sur la zone pour chaque largeur de PSF, puis image entière.

        La zone centrale, son catalogue et les étoiles de la PSF sont communs ;
        seule la largeur de la PSF (RL_PSF_HALF_WIDTHS_FWHM) change. Chaque
        largeur est d'abord cherchée sur les zones (_search_zone). Les
        largeurs sont ensuite contrôlées sur l'image entière dans l'ordre
        décroissant de leur score de zone (premier à égalité). La recherche
        s'arrête dès qu'une largeur est acceptée à la dose classée sur la
        zone ; après un repli ou un refus, la largeur suivante est aussi
        essayée et le meilleur score de sélection l'emporte (premier à
        égalité).
        """
        try:
            self.psf_half_width_fwhm = self.psf_widths[0]
            crop, crop_before, first = self._adaptive_psf()
            bright = self._bright_crop(before)
        except (ValueError, RuntimeError) as error:
            self.result['adaptive_psf_error'] = str(error)
            self._record_failure('central_moffat', error)
            return None
        catalog = first.with_name(first.name.removesuffix('_psf.fits') + '_stars.tsv')
        label = first.name.removeprefix(self.tag).removesuffix('_psf.fits')
        psfs = {self.psf_widths[0]: first}
        for width in self.psf_widths[1:]:
            self.psf_half_width_fwhm = width
            try:
                psfs[width] = self._build_psf(crop, catalog, f'{label}_w{width:g}', 'Moffat')
            except (ValueError, RuntimeError) as error:
                self._record_failure(f'{label}_w{width:g}', error)
        self.result['adaptive_searches'] = []
        zones = []
        for index in range(len(self.damping_settings)):
            self._use_damping(index)
            for width, psf in psfs.items():
                if zone := self._search_zone(crop, crop_before, psf, width, bright):
                    zones.append(dict(zone, damping=index))
        # sorted est stable : à score égal, l'ordre des largeurs demandées ;
        # un score non fini passe en dernier.
        def rank(zone: dict[str, Any]) -> float:
            score = zone['search']['zone_score']
            return -score if np.isfinite(score) else np.inf

        best = None
        for zone in sorted(zones, key=rank):
            self._use_damping(zone['damping'])
            accepted = self._search_full(zone, psfs[zone['search']['psf_half_width_fwhm']], before)
            best = self._better(best, accepted)
            # Le score de zone ne vaut que pour la dose classée : un repli sur
            # l'image entière fait aussi essayer la largeur suivante.
            if accepted is not None and accepted['iterations'] == zone['candidates'][0]:
                break
        self._use_damping(0)
        if best is not None:
            self.result['selected_psf_half_width_fwhm'] = best['psf_half_width_fwhm']
            self.result['selected_damping'] = dict(
                damping_scale=best.get('damping_scale', self.damping_scale),
                damping_sigma=best.get('damping_sigma', self.damping),
                damping_relative=best.get('damping_relative'))
        return best

    def _search_zone(
        self, crop: Path, crop_before: Path, psf: Path, width: float,
        bright: tuple[Path, Path] | None,
    ) -> dict[str, Any] | None:
        """Doses croissantes sur la zone centrale, pour une largeur de PSF.

        Chaque instantané sans artefact sur la zone centrale est contrôlé sur
        la zone brillante, avec le même seuil d'amortissement absolu. Les
        instantanés sont calculés à la demande : ceux qui suivent l'arrêt ne
        sont ni calculés ni écrits. Rend la
        recherche (consignée dans adaptive_searches), les doses à essayer sur
        l'image entière, de la plus grande à la plus petite
        (RL_MAX_FULL_TRIALS), et l'écart type du plan ; None sans dose
        acceptée ou en cas d'erreur. zone_score est le score de l'essai
        central à la plus grande dose acceptée, la première essayée ensuite.
        """
        tag = f'w{width:g}{self.damping_suffix}'
        try:
            outputs = {n: self.work / f'{self.tag}central_{tag}_rl_{rl_label(n)}.fits'
                       for n in self.checkpoints}
            run = self._run_rl(crop, psf, outputs)
            bright_outputs = {}
            if bright is not None:
                bright_outputs = {n: self.work / f'{self.tag}bright_{tag}_rl_{rl_label(n)}.fits'
                                  for n in self.checkpoints}
                bright_run = self._run_rl(bright[0], psf, bright_outputs,
                                          run.report['channel_sigma'])
            accepted, stopped, labels, scores = [], None, [], {}
            for n in self.checkpoints:
                attempt = self._rl_trial(crop, crop_before, psf, run, n,
                                         f'central_{tag}_rl_{rl_label(n)}', width)
                labels.append(attempt['label'])
                artifact = attempt['quality']['artifact_failure']
                if bright is not None and not artifact:
                    check = self._rl_trial(bright[0], bright[1], psf, bright_run, n,
                                           f'bright_{tag}_rl_{rl_label(n)}', width)
                    labels.append(check['label'])
                    artifact = check['quality']['artifact_failure']
                if artifact:
                    stopped = n
                    logging.info('Richardson-Lucy (PSF %g FWHM) : recherche arrêtée à %g '
                                 'itérations, artefacts détectés', width, n)
                    break
                if attempt['quality']['accepted']:
                    accepted.append(n)
                    scores[n] = self._score(attempt)
            candidates = sorted(accepted, reverse=True)[:RL_MAX_FULL_TRIALS]
            search = dict(
                psf_half_width_fwhm=width, psf_path=str(psf),
                damping_sigma=self.damping, damping_scale=self.damping_scale,
                damping_relative=(self.damping_relative
                                  if self.damping_scale == 'relative' else None),
                tv_lambda=self.tv, trials=labels,
                accepted_iterations=accepted, stopped_at_iterations=stopped,
                zone_score=scores[candidates[0]] if candidates else None,
                full_trial=False, selected_iterations=None,
            )
            self.result['adaptive_searches'].append(search)
            self._save_report()
        except (ValueError, RuntimeError) as error:
            self._search_error(width, error)
            return None
        if not candidates:
            return None
        return dict(search=search, candidates=candidates,
                    channel_sigma=run.report['channel_sigma'])

    def _search_full(self, zone: dict[str, Any], psf: Path, before: Path) -> JSONReport | None:
        """Doses acceptées sur la zone, essayées sur l'image entière.

        De la plus grande à la plus petite ; un refus sans artefact arrête le
        repli. Rend l'essai accepté sur l'image entière, ou None.
        """
        search, candidates = zone['search'], zone['candidates']
        width = search['psf_half_width_fwhm']
        tag = f'w{width:g}{self.damping_suffix}'
        search['full_trial'] = True
        try:
            outputs = {n: self.work / f'{self.tag}full_{tag}_rl_{rl_label(n)}.fits'
                       for n in candidates}
            # Même seuil absolu que sur la zone (voir le docstring du module).
            run = self._run_rl(self.snapshot, psf, outputs, zone['channel_sigma'])
            for rank, n in enumerate(candidates, start=1):
                full = self._rl_trial(self.snapshot, before, psf, run, n,
                                      f'full_trial_{tag}' + ('' if rank == 1 else f'_{rank}'),
                                      width)
                if full['quality']['accepted']:
                    search['selected_iterations'] = n
                    search['full_score'] = self._score(full)
                    self._save_report()
                    return full
                if not full['quality']['artifact_failure']:
                    logging.info('Richardson-Lucy (PSF %g FWHM) : %g itérations refusées sur '
                                 'l\'image entière sans artefact ; repli arrêté', width, n)
                    break
                logging.info('Richardson-Lucy (PSF %g FWHM) : artefacts à %g itérations sur '
                             'l\'image entière ; repli vers moins d\'itérations', width, n)
            self._save_report()
        except (ValueError, RuntimeError) as error:
            self._search_error(width, error)
        return None

    def _search_error(self, width: float, error: Exception) -> None:
        """Consigne l'erreur d'une recherche ; les autres largeurs continuent."""
        entry = dict(psf_half_width_fwhm=width, error=str(error))
        if self.damping_suffix:
            entry.update(damping_scale=self.damping_scale, damping_sigma=self.damping)
        self.result.setdefault('psf_search_errors', []).append(entry)
        self._record_failure(f'central_w{width:g}{self.damping_suffix}', error)

    def _publish_accepted(self, accepted: JSONReport) -> JSONReport:
        """Publie comme Siril, avec le nombre d'itérations retenu."""
        self.result['selected_iterations'] = accepted['iterations']
        return super()._publish_accepted(accepted)


class RichardsonLucyDeconvolutionProcessor(SirilDeconvolutionProcessor):
    """Moteur Richardson-Lucy amorti ; détection d'étoiles toujours par Siril."""

    @classmethod
    def add_arguments(cls, parser: argparse.ArgumentParser) -> None:
        """Options communes de la déconvolution, puis celles de ce moteur."""
        super().add_arguments(parser)
        ComputeConfig.add_arguments(parser)
        if any(action.dest == 'deconvolution_rl' for action in parser._actions):
            return
        parser.add_argument(
            '--deconvolution-rl', action=argparse.BooleanOptionalAction, default=True,
            help='Évaluer aussi le moteur Richardson-Lucy amorti (défaut) ; '
                 '--no-deconvolution-rl pour ne garder que Siril et Cosmic Clarity',
        )
        parser.add_argument(
            '--deconvolution-rl-iterations', type=float, nargs='+', default=None,
            help='Instantanés évalués dans l\'ordre, en itérations équivalentes '
                 '(multiples de --deconvolution-rl-exponent) ; le premier défaut '
                 'd\'artefact arrête la recherche. Défaut : '
                 + ', '.join(f'{n:g}' for n in RL_CHECKPOINTS)
                 + ', arrondis au multiple de l\'exposant le plus proche',
        )
        parser.add_argument(
            '--deconvolution-rl-psf-widths', type=float, nargs='+',
            default=list(RL_PSF_HALF_WIDTHS_FWHM),
            help='Demi-côtés de la PSF essayés, en FWHM des étoiles ; image '
                 'entière par score de zone décroissant, arrêt à la première acceptée '
                 'sans repli de dose, sinon meilleur score',
        )
        parser.add_argument(
            '--deconvolution-rl-exponent', type=float, default=RL_EXPONENT,
            help='Exposant γ de la correction, dans ]0 ; 1] : fraction d\'itération '
                 'par sous-itération (1 : Richardson-Lucy classique)',
        )
        parser.add_argument(
            '--deconvolution-rl-damping-scale', choices=RL_DAMPING_SCALES, default='intensity',
            help='Échelle σ du seuil d\'amortissement (essai #73) : intensity, dispersion des '
                 'intensités du plan ; pixel, bruit de pixel (différences de voisins) ; '
                 'relative, bruit de pixel et tolérance relative à l\'éclat au-dessus du fond ; '
                 'poisson, bruit de pixel croissant avec le signal (pente estimée sur l\'image)',
        )
        parser.add_argument(
            '--deconvolution-rl-damping-relative', type=float, default=RL_DAMPING_RELATIVE,
            help='Tolérance relative de l\'échelle relative : seuil max(T·σ, k·(modèle − fond))',
        )
        parser.add_argument(
            '--deconvolution-rl-relative-candidate', action=argparse.BooleanOptionalAction,
            default=False,
            help='Chercher aussi chaque largeur de PSF avec l\'amortissement relatif '
                 f'(essai #73 : T {RL_RELATIVE_CANDIDATE[1]:g}, k {RL_RELATIVE_CANDIDATE[2]:g}) ; '
                 'le score de sélection départage',
        )
        parser.add_argument(
            '--deconvolution-rl-damping', type=float, default=RL_DAMPING_SIGMA,
            help='Seuil d\'amortissement en σ du plan déconvolué (luminance en RGB) : '
                 'pas de correction là où le '
                 'modèle reproduit les données à moins de ce seuil (0 : sans amortissement)',
        )
        parser.add_argument(
            '--deconvolution-rl-tv', type=float, default=RL_TV_LAMBDA,
            help=f'Poids λ de la régularisation par variation totale (RL-TV), '
                 f'dans [0 ; {RL_TV_MAX}[ ; 0 (défaut) : sans régularisation',
        )
        parser.add_argument(
            '--deconvolution-rl-backend', choices=('auto', 'cpu', 'cuda', 'mps'), default=None,
            help='Surcharge de --compute-backend pour ce moteur',
        )

    @staticmethod
    def _execute(
        input_path: Path | str, output_path: Path | str,
        args: argparse.Namespace | None,
    ) -> JSONReport:
        """Crée l'état de cet appel."""
        return _RichardsonLucyExecution(input_path, output_path, args).execute()
