"""GHS Siril en NumPy/PyTorch et recherche déterministe sur histogrammes.

Les courbes sont les intégrales normalisées du noyau GHS de Siril (GHSastro,
Payne), avec D interne = expm1(D CLI). Les quatre branches de B et les tangentes
LP/HP sont évaluées sans puissances hors domaine. Le rendu RGB utilise les
poids human/even et RGBBlend. Voir docs/scripts/postProcess/auto-ghs.md.
"""

from __future__ import annotations

import argparse
import json
import logging
import platform
import traceback
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType

import numpy as np

from lib.compute_config import ComputeConfig
from lib.torch_backend import TorchArrayAPI, TorchComputeBackend, numpy_dtype
from lib.ghs_render_quality import (
    EQUALIZATION_PEAK_LIMIT, HistogramRenderQuality, PEAK_WIDTH_REJECTION,
)
from lib.ghs_final_stretch import ProtectedGHSFinalizer
from lib.ghs_quartiles import MAX_TRANSFORM_BLOCK_PIXELS, QuartileGHSProcessor
from lib.ghs_log_render import LogHistogramRenderer
from lib.ghs_log_histogram import DEFAULT_LOG_RMS_WEIGHT
from lib.ghs_histogram_shape import piecewise_histogram_profile, compare_histogram_shapes
from lib.ghs_diagnostics import HistogramDiagnostics
from lib.ghs_blackpoint import HistogramBlackpointNormalizer
from lib.processor import processor
from lib.restoration_quality import normalized_planes
from lib.star_rendering import color_drift
from lib.star_separation import validate_rgb, write_rgb
from lib.type_defs import JSONReport

from lib.ghs_histogram_shape import shape_comparison_options

LOGGER = logging.getLogger(__name__)

# Maillage et gardes heuristiques décrits dans auto-ghs-algorithm.md.
CANDIDATE_D_STEP = 0.25
CANDIDATE_D_MAXIMUM = 6.0
CONCENTRATION_SCHEDULE = (15.0, 5.0, 2.0, 0.0)
MAX_BACKGROUND_MEDIAN = 0.45
HIGHLIGHT_BOUNDARY = 0.995
MIN_HIGHLIGHT_WIDTH_RATIO = 0.8
# Force CDF initiale puis huit réductions par deux, depuis la même entrée.
CDF_SHAPE_BACKTRACKS = 8
CDF_MAX_PEAK_SHIFT = .05
# Budget conservateur des tableaux plein champ et des temporaires par bloc.
GHS_RESIDENT_FLOAT32_BUFFERS = 16
GHS_TRANSFORM_FLOAT64_BUFFERS = 12
LOG_PEAK_HEIGHT_FRACTION = 0.5
# Même limite que la couleur finale : huit epsilon float32 couvrent l'arrondi
# de l'entrée et de data + (g-1)·delta ; au-delà, l'entrée ou le gain sont faux.
CHROMA_ROUNDOFF_TOLERANCE = 8 * float(np.finfo(np.float32).eps)
# Fraction de la distance à 0 ou à 1 qu'un canal peut parcourir sous l'effet de
# la chroma : à 0,5, un canal faible c reste au moins à c/2, jamais fixé à 0.
CHROMA_HEADROOM_FRACTION = 0.5
LOG_PEAK_PROMINENCE_FRACTION = 0.12


class ComputeBackend:
    """Sélectionne le moteur PyTorch d'AutoGHS et conserve la politique demandée.

    Le choix, le précontrôle et la mesure de mémoire sont ceux de
    TorchComputeBackend (CUDA, MPS ou CPU NumPy). Ce moteur garde l'interface
    historique : name, reason, requested, device (rapport JSON), xp, numpy()
    et release_unused_memory(). Voir docs/scripts/postProcess/compute-backend.md.
    """

    def __init__(self, requested: str = "auto", required_bytes: int = 0,
                 *, engine: str = 'AutoGHS') -> None:
        """Choisit CUDA, puis MPS, avant calcul ; sinon CPU seulement en auto.

        required_bytes estime les tableaux temporaires ; 20 % de la mémoire
        libre reste disponible, mesurée après vidage des réserves PyTorch et
        CuPy inutilisées (lib/gpu_memory.py). Le moteur GHS peut reprendre une
        saturation de mémoire GPU sur CPU en auto ; les autres erreurs se
        propagent. engine nomme le traitement dans le journal. Un choix CPU
        automatique émet un warning. Sur MPS, la courbe GHS est calculée en
        float32, faute de float64 sur les GPU Apple.
        """
        if requested not in ("auto", "cpu", "cuda", "mps"):
            raise ValueError("compute-backend doit être auto, cpu, cuda ou mps")
        self.requested = requested
        self.required_bytes = required_bytes
        # Les moteurs CPU explicites sont internes (contrôles, rapports) : silencieux.
        self.accelerator = TorchComputeBackend(requested, required_bytes, engine=engine,
                                               announce=requested != "cpu")
        self.name = self.accelerator.name
        self.reason = self.accelerator.reason
        self.device: JSONReport = dict(self.accelerator.device_info)

    @property
    def xp(self) -> ModuleType | TorchArrayAPI:
        """Opérations NumPy sur CPU, ou leur équivalent PyTorch sur le GPU choisi."""
        return np if self.name == "cpu" else self.accelerator.xp

    def numpy(self, array: np.ndarray) -> np.ndarray:
        """Transfère vers NumPy et propage les erreurs au moteur appelant."""
        if self.name == "cpu" or isinstance(array, np.ndarray):
            return np.asarray(array)
        return self.accelerator.numpy(array)

    def is_out_of_memory(self, error: BaseException) -> bool:
        """Reconnaît la seule saturation de mémoire GPU, jamais une autre panne."""
        torch = self.accelerator.torch
        if torch is None or self.name == "cpu":
            return False
        if isinstance(error, torch.OutOfMemoryError):
            return True
        return self.name == "mps" and "MPS backend out of memory" in str(error)

    def release_unused_memory(self) -> None:
        """Rend au pilote les blocs GPU inutilisés à une frontière de phase.

        Seul le cache libre de PyTorch est vidé ; les tableaux encore
        référencés restent alloués et les autres utilisateurs du GPU ne sont
        pas modifiés. Sur CPU, cette méthode est sans effet. Les erreurs du
        pilote remontent à l'appelant ; aucun autre backend n'est choisi.
        """
        if self.name == "cuda":
            self.accelerator.torch.cuda.empty_cache()
        elif self.name == "mps":
            self.accelerator.torch.mps.empty_cache()


def ghs_transfer(
    values: np.ndarray,
    D: float,
    B: float = 0,
    SP: float = 0,
    LP: float = 0,
    HP: float = 1,
    *,
    xp: ModuleType = np,
) -> np.ndarray:
    """Évalue le GHS réel normalisé sur [0,1], y compris ses tangentes LP/HP.

    D est le paramètre CLI Siril dans [0,10], B dans [-5,15]. LP <= SP <= HP.
    Les entrées doivent être finies dans [0,1] (contrôlées à la frontière image).
    Les branches B=-1, B<0, B=0 et B>0 ont des primitives distinctes.
    D=0 est l'identité. float32 est conservé sur CUDA.
    """
    if not np.isfinite([D, B, SP, LP, HP]).all():
        raise ValueError("Paramètres GHS non finis")
    if not (0 <= D <= 10 and -5 <= B <= 15 and 0 <= LP <= SP <= HP <= 1):
        raise ValueError("Paramètres GHS hors limites Siril")
    if D == 0:
        return xp.copy(values)
    amount = float(np.expm1(D))

    def primitive(distance: np.ndarray | float, module: ModuleType = xp) -> np.ndarray:
        """Intègre le noyau positif depuis le point de symétrie."""
        if B == -1:
            return module.log1p(amount * distance)
        if B < 0:
            beta = -B
            return module.expm1(
                ((beta - 1) / beta) * module.log1p(amount * beta * distance)
            ) / (beta - 1)
        if B == 0:
            return -module.expm1(-amount * distance)
        return -module.expm1((-1 / B) * module.log1p(amount * B * distance))

    def derivative(distance: float) -> float:
        """Calcule la pente commune aux raccords linéaires LP/HP."""
        if B < 0:
            return float(amount * (1 + amount * (-B) * distance) ** (1 / B))
        if B == 0:
            return float(amount * np.exp(-amount * distance))
        return float(amount * (1 + amount * B * distance) ** (-1 - 1 / B))

    lower = float(primitive(SP - LP, np))
    upper = float(primitive(HP - SP, np))
    lower_slope, upper_slope = derivative(SP - LP), derivative(HP - SP)
    zero = -lower - LP * lower_slope
    one = upper + (1 - HP) * upper_slope
    denominator = one - zero

    def offset(point: float) -> np.ndarray:
        """Calcule values - point sans arrondir point au type des valeurs.

        En float32 (MPS), point est scindé en sa valeur float32 et son reste
        exact : sinon l'arrondi de SP, multiplié par la pente d'une courbe
        raide, atteint 6e-5. En float64, la soustraction directe suffit et
        n'ajoute aucun temporaire au budget mémoire des blocs.
        """
        if numpy_dtype(values.dtype).itemsize >= 8:
            return values - point
        head = float(np.float32(point))
        return (values - head) - (point - head)

    signed = offset(SP)
    distance = xp.abs(signed)
    # Une seule primitive positive évite de calculer une branche de puissance invalide.
    middle = xp.where(signed < 0, -primitive(distance), primitive(distance))
    below, above = offset(LP), offset(HP)
    raw = xp.where(
        below < 0,
        -lower + below * lower_slope,
        xp.where(above > 0, upper + above * upper_slope, middle),
    )
    result = (raw - zero) / denominator
    # Les bornes exactes ne dépendent pas des arrondis des primitives.
    return xp.where(values == 0, 0, xp.where(values == 1, 1, result))


def luminance(
    data: np.ndarray, mode: str = "human", *, xp: ModuleType = np
) -> np.ndarray:
    """Calcule human (proxy Rec.709) ou moyenne ; aucune calibration supposée."""
    if mode == "even":
        return data.mean(axis=0)
    if mode != "human":
        raise ValueError("Modèle de luminosité inconnu")
    return 0.2126 * data[0] + 0.7152 * data[1] + 0.0722 * data[2]


def ghs_rgb(
    data: np.ndarray,
    D: float,
    B: float = 0,
    SP: float = 0,
    LP: float = 0,
    HP: float = 1,
    *,
    color_mode: str = "human",
    xp: ModuleType = np,
) -> np.ndarray:
    """Applique le GHS lié puis le mélange RGBBlend compatible Siril.

    RGBBlend utilise le plus grand gain de la version liée permettant à chaque
    canal de rester <=1, en mélangeant avec les canaux étirés indépendamment.
    La projection finale sur [0,1] retire les erreurs d'arrondi du mélange
    aux bornes, notamment les très faibles valeurs négatives en float32.
    """
    light = luminance(data, color_mode, xp=xp)
    stretched = ghs_transfer(light, D, B, SP, LP, HP, xp=xp)
    gain = xp.where(light > 0, stretched / xp.maximum(light, 1e-30), 0)
    linked = data * gain[None]
    independent = ghs_transfer(data, D, B, SP, LP, HP, xp=xp)
    difference = linked - independent
    ratios = xp.where(linked > 1, (1 - independent) / xp.maximum(difference, 1e-30), 1)
    weight = xp.minimum(1, xp.min(ratios, axis=0))
    result = weight[None] * linked + (1 - weight[None]) * independent
    return xp.clip(result, 0, 1)


def linear_blackpoint(
    data: np.ndarray, BP: float, *, xp: ModuleType = np
) -> np.ndarray:
    """Reproduit linstretch RGB indépendant : max(0,(x-BP)/(1-BP)).

    Le dénominateur 1-BP est arrondi dans la précision des pixels, comme le
    numérateur, qui ne le dépasse donc pas pour x <= 1 : le quotient arrondi
    reste <= 1 (1 exactement en NumPy ; 1 ou 1 - 1 ulp sur CUDA, où la
    division par un scalaire passe par son inverse). Calculé en float64 puis
    divisé en float32, il rendait 1 + 1 ulp près du blanc pour une partie des
    BP, refusé ensuite par validate_rgb. Une entrée au-dessus de 1 n'est pas
    bornée. Aucun tableau supplémentaire.
    """
    if not np.isfinite(BP) or not 0 <= BP < 1:
        raise ValueError("Point noir hors de [0,1[")
    single = str(getattr(data, "dtype", "")).endswith("float32")
    precision = np.float32 if single else np.float64
    point = precision(BP)
    if point >= 1:
        raise ValueError("Point noir trop proche de 1 pour la précision des pixels")
    return xp.maximum(0, (data - float(point)) / float(precision(1) - point))


def render_chroma(
    data: np.ndarray, policy: str = "off", *, xp: ModuleType = np
) -> np.ndarray:
    """Ajuste la chroma RGB autour du gris, avec gain commun limité au gamut.

    off est l'identité de référence. balanced/enhanced appliquent des gains
    maximaux 1.10/1.25, atténués dans les faibles intensités et les hautes
    lumières. La direction RGB par rapport au gris est conservée. Il ne s'agit
    pas d'une conversion perceptuelle : les primaires FITS restent inconnues.
    Le gain est borné pour qu'aucun canal ne parcoure plus de
    CHROMA_HEADROOM_FRACTION de sa distance à 0 ou à 1 : un canal faible garde
    au moins la moitié de sa valeur (à l'arrondi près), sans être fixé à la
    borne ; un canal déjà à 0 ou à 1 impose un gain unité et reste inchangé.
    La projection finale ne retire donc que l'arrondi éventuel de l'entrée, que
    validate_rgb refuserait avant le GHS de présentation. Un dépassement de
    [0,1] supérieur à CHROMA_ROUNDOFF_TOLERANCE, en entrée ou avant la
    projection, lève ValueError au lieu d'être écrêté en silence.
    """
    if policy == "off":
        return xp.copy(data)
    if policy not in ("balanced", "enhanced"):
        raise ValueError("Politique de chroma inconnue")
    _check_chroma_excursion(data, "entrée")
    light = data.mean(axis=0)
    delta = data - light[None]
    amplitude = 0.10 if policy == "balanced" else 0.25
    # Pas de renforcement sous 2 %, puis rampe jusqu'à 10 % d'intensité.
    weight = xp.clip((light - 0.02) / 0.08, 0, 1) * (1 - light)
    gain = 1 + amplitude * weight
    upper = xp.where(delta > 0, (1 - light)[None] / xp.maximum(delta, 1e-30), xp.inf)
    lower = xp.where(delta < 0, light[None] / xp.maximum(-delta, 1e-30), xp.inf)
    limit = xp.minimum(xp.min(upper, axis=0), xp.min(lower, axis=0))
    gain = xp.minimum(gain, 1 + CHROMA_HEADROOM_FRACTION * (limit - 1))
    # La forme data + (g-1)·delta laisse exactement inchangés les pixels sans gain.
    output = data + (gain - 1)[None] * delta
    _check_chroma_excursion(output, "sortie")
    return xp.clip(output, 0, 1)


def _check_chroma_excursion(data: np.ndarray, stage: str) -> None:
    """Refuse un dépassement de [0,1] plus ample qu'un arrondi float32, ou un NaN."""
    # min et max propagent NaN ; placé en tête, il reste le résultat de max().
    excursion = max(-float(data.min()), float(data.max()) - 1, 0.0)
    if not excursion <= CHROMA_ROUNDOFF_TOLERANCE:
        raise ValueError(
            f"Chroma : {stage} hors de [0,1], écart maximal={excursion:.9g} ; "
            f"limite numérique={CHROMA_ROUNDOFF_TOLERANCE:.9g}"
        )


@dataclass
class HistogramState:
    """Histogramme compact CPU ; seules les statistiques quittent le GPU."""

    counts: np.ndarray
    metrics: JSONReport
    rgb_counts: list[list[int]]
    max_counts: list[int] | None = None

    def report(self) -> JSONReport:
        """Sérialise les effectifs réels pour reproduire les diagnostics lin/log."""
        result = {
            "counts": self.counts.astype(int).tolist(),
            "rgb_counts": self.rgb_counts,
            **self.metrics,
        }
        if self.max_counts is not None:
            result["max_counts"] = self.max_counts
        return result


class HistogramAnalyzer:
    """Mesure le pic principal sur log1p(effectifs), à demi-hauteur logarithmique."""

    def __init__(
        self,
        bins: int = 4096,
        q_low: float = 0.1,
        q_high: float = 99.9,
        color_mode: str = "human",
    ) -> None:
        """Valide résolution et percentiles en pourcentage, sans changer les pixels."""
        if not isinstance(bins, int) or not 64 <= bins <= 65536:
            raise ValueError("ghs-bins doit être un entier entre 64 et 65536")
        if not np.isfinite([q_low, q_high]).all() or not 0 <= q_low < q_high <= 100:
            raise ValueError("Percentiles GHS invalides")
        if color_mode not in ("human", "even"):
            raise ValueError("ghs-color-mode doit être human ou even")
        self.bins, self.q_low, self.q_high, self.color_mode = (
            bins,
            q_low,
            q_high,
            color_mode,
        )

    def from_counts(self, counts: np.ndarray) -> JSONReport:
        """Mesure largeur de la composante du maximum log lissé et bosses significatives.

        Le filtre [1,2,3,2,1]/9 réduit le bruit de comptage. Les quantiles sont
        interpolés dans la CDF des classes ; les finalistes utilisent les vrais
        quantiles RGB. Un pic tronqué ou plat est marqué ambigu.
        """
        # Garder l'aide et le pipeline désactivé indépendants de scipy.signal
        # et de ses détections optionnelles de bibliothèques de tenseurs.
        from scipy.signal import find_peaks

        smooth = np.convolve(
            np.log1p(counts), np.array([1, 2, 3, 2, 1]) / 9, mode="same"
        )
        peak = int(np.argmax(smooth))
        height = float(smooth[peak])
        left = right = peak
        while left > 0 and smooth[left - 1] >= height * LOG_PEAK_HEIGHT_FRACTION:
            left -= 1
        while (
            right < len(counts) - 1
            and smooth[right + 1] >= height * LOG_PEAK_HEIGHT_FRACTION
        ):
            right += 1
        cdf = np.cumsum(counts, dtype=np.float64)
        cdf /= max(float(cdf[-1]), 1)
        positions = (np.arange(len(counts)) + 0.5) / len(counts)
        low, q25, median, q75, high = np.interp(
            [self.q_low / 100, 0.25, 0.5, 0.75, self.q_high / 100], cdf, positions
        )
        peaks, _ = find_peaks(
            smooth,
            prominence=max(height * LOG_PEAK_PROMINENCE_FRACTION, 0.1),
            distance=max(2, len(counts) // 128),
        )
        right_tail = np.diff(smooth[peak : right + 1])
        return {
            "peak": (peak + 0.5) / len(counts),
            "peak_height_log": height,
            "peak_left": left / len(counts),
            "peak_right": (right + 1) / len(counts),
            "peak_width": (right - left + 1) / len(counts),
            "peak_ambiguous": bool(
                height == 0
                or left == 0
                or right == len(counts) - 1
                or np.count_nonzero(counts) < 3
            ),
            "significant_peaks": len(peaks),
            "right_tail_roughness": float(np.mean(abs(right_tail)))
            if right_tail.size
            else 0.0,
            "q_low": float(low),
            "q_high": float(high),
            "range_width": float(high - low),
            "median": float(median),
            "iqr": float(q75 - q25),
        }

    def analyze(self, data: np.ndarray, backend: ComputeBackend) -> HistogramState:
        """Mesure les histogrammes RGB/Y et les quantiles effectifs sur le moteur choisi."""
        xp = backend.xp
        light = luminance(data, self.color_mode, xp=xp)
        counts = backend.numpy(xp.histogram(light, bins=self.bins, range=(0, 1))[0])
        rgb = [
            backend.numpy(xp.histogram(c, bins=self.bins, range=(0, 1))[0]).tolist()
            for c in data
        ]
        metrics = self.from_counts(counts)
        quantiles = backend.numpy(
            xp.percentile(light, [self.q_low, 25, 50, 75, self.q_high])
        )
        dark_pairs = (light[:, 1:] <= float(quantiles[1])) & (
            light[:, :-1] <= float(quantiles[1])
        )
        differences = (light[:, 1:] - light[:, :-1])[dark_pairs]
        noise_samples = int(xp.size(differences))
        noise = None
        if noise_samples >= 32:
            center = xp.median(differences)
            noise = float(
                (1.4826 * xp.median(xp.abs(differences - center)) / np.sqrt(2)).item()
            )
        metrics.update(
            {
                "q_low": float(quantiles[0]),
                "q_high": float(quantiles[-1]),
                "range_width": float(quantiles[-1] - quantiles[0]),
                "median": float(quantiles[2]),
                "iqr": float(quantiles[3] - quantiles[1]),
                "black_fraction_rgb": [float(xp.mean(c <= 0).item()) for c in data],
                "white_fraction_rgb": [float(xp.mean(c >= 1).item()) for c in data],
                "black_fraction_y": float(xp.mean(light <= 0).item()),
                "white_fraction_y": float(xp.mean(light >= 1).item()),
                "nonfinite_count": int(xp.count_nonzero(~xp.isfinite(data)).item()),
                "background_noise_proxy": noise,
                "noise_sample_count": noise_samples,
            }
        )
        brightest = backend.numpy(
            xp.histogram(xp.max(data, axis=0), bins=self.bins, range=(0, 1))[0]
        ).tolist()
        return HistogramState(counts, metrics, rgb, brightest)

    def blackpoint(
        self, data: np.ndarray, backend: ComputeBackend,
    ) -> tuple[float, str]:
        """Place BP sur le minimum RGB strictement positif, sans marge de classe.

        Les zéros existants sont ignorés. Le même BP s'applique aux trois canaux.
        Un support positif constant est laissé intact pour ne pas l'annuler.
        Cette règle est indépendante de la résolution et de l'ambiguïté du pic.
        """
        xp = backend.xp
        point = float(xp.min(xp.where(data > 0, data, xp.inf)).item())
        maximum = float(xp.max(data).item())
        if not np.isfinite(point) or point >= maximum or point >= 1:
            return 0.0, "empty or constant positive support"
        return point, "first strictly positive RGB intensity"


class GHSOptimizer(processor):
    """Recherche RANGE indépendante de StarNet et du rendu stellaire."""

    @classmethod
    def get_prefix(cls) -> str:
        """Identifie le moteur AutoGHS sans étoiles."""
        return "ghs"

    @classmethod
    def parameter_children(cls) -> tuple[type[processor], ...]:
        """Déclare les moteurs de présentation protégée et de passes par quartiles."""
        return (ProtectedGHSFinalizer, LogHistogramRenderer, HistogramBlackpointNormalizer)

    @staticmethod
    def estimate_working_bytes(shape: tuple[int, int, int], block_pixels: int) -> int:
        """Estime la VRAM du GHS à partir du FITS RGB final et du bloc choisi.

        Parameters
        ----------
        shape : tuple of int
            Géométrie réelle (3, hauteur, largeur), strictement positive.
        block_pixels : int
            Budget de transformation validé de QuartileGHSProcessor.

        Returns
        -------
        int
            Octets pour 16 tableaux RGB float32 plein champ et 12 tableaux
            RGB float64 de bloc. ComputeBackend garde en plus 20 % de marge
            sur la VRAM libre. Ce budget prudent n'est pas une borne absolue
            des allocations d'un pilote, d'un tri ou d'un autre processus.

        Raises
        ------
        ValueError
            Géométrie ou budget de bloc invalide.

        Notes
        -----
        La taille réelle intègre panneaux, recouvrements et recadrages de la
        mosaïque. Aucun produit nombre de panneaux × taille de session n'est
        nécessaire. Voir docs/scripts/postProcess/compute-backend.md.
        """
        if (len(shape) != 3 or shape[0] != 3
                or any(type(value) is not int or value <= 0 for value in shape)):
            raise ValueError('Géométrie RGB invalide pour le budget mémoire')
        if (type(block_pixels) is not int
                or not 1 <= block_pixels <= MAX_TRANSFORM_BLOCK_PIXELS):
            raise ValueError('Budget de bloc invalide pour la mémoire')
        pixels = shape[1] * shape[2]
        full_bytes = 3 * pixels * np.dtype(np.float32).itemsize
        tile_bytes = 3 * min(pixels, block_pixels) * np.dtype(np.float64).itemsize
        return (GHS_RESIDENT_FLOAT32_BUFFERS * full_bytes
                + GHS_TRANSFORM_FLOAT64_BUFFERS * tile_bytes)

    @staticmethod
    def range_strategy(value: str) -> str:
        """Accepte les anciens choix CLI/JSON et les normalise vers RANGE seul.

        Le paramètre caché garde les anciennes commandes utilisables. Il ne
        réactive ni PEAK ni le double calcul. Les autres valeurs sont refusées.
        """
        if value not in ('range', 'both', 'peak'):
            raise ValueError('Stratégie GHS inconnue ; seul RANGE est exécuté')
        return 'range'

    @classmethod
    def add_arguments(cls, parser: argparse.ArgumentParser) -> None:
        """Déclare les réglages locaux de recherche, de couleur et de calcul."""
        parser.add_argument(
            "--ghs-strategy", type=cls.range_strategy, default="range",
            help=argparse.SUPPRESS,
        )
        ComputeConfig.add_arguments(parser)
        parser.add_argument("--ghs-max-iterations", type=int, default=8)
        for child in cls.parameter_children():
            child.add_arguments(parser)
        parser.add_argument(
            "--ghs-dynamic-target", type=float, default=1.0,
            help="Étendue RGB minimale visée sur [0,1] après GHS (ex. 0.8)",
        )
        parser.add_argument(
            "--ghs-dynamic-max-iterations", type=int, default=32,
            help="Nombre maximal de passages d’expansion de la dynamique",
        )
        parser.add_argument(
            "--ghs-histogram-strength", type=float, default=0.7,
            help="Égalisation partielle de l’histogramme : 0 désactive, 1 maximale",
        )
        parser.add_argument(
            "--ghs-histogram-clip", type=float, default=4.0,
            help="Plafond des effectifs pour limiter le contraste de l’égalisation",
        )
        parser.add_argument("--ghs-bins", type=int, default=4096)
        parser.add_argument("--ghs-q-low", type=float, default=0.1)
        parser.add_argument("--ghs-q-high", type=float, default=99.9)
        parser.add_argument("--ghs-min-gain", type=float, default=0.01)
        parser.add_argument(
            "--ghs-plateau-fraction",
            type=float,
            default=0.2,
            help="Fraction du meilleur gain marginal définissant le plateau",
        )
        parser.add_argument("--ghs-max-clip", type=float, default=0.001)
        parser.add_argument("--ghs-max-noise-gain", type=float, default=30.0)
        parser.add_argument(
            "--ghs-color-mode", choices=("human", "even"), default="human"
        )
        parser.add_argument(
            "--ghs-chroma",
            choices=("off", "balanced", "enhanced"),
            default="off",
            help="Chroma RGB expérimentale ; off pour la référence Siril",
        )

    @staticmethod
    def options(args: argparse.Namespace) -> argparse.Namespace:
        """Résout les défauts et valide toutes les options même sur arrêt immédiat."""
        parser = argparse.ArgumentParser(add_help=False)
        GHSOptimizer.add_arguments(parser)
        defaults = vars(parser.parse_args([]))
        options = argparse.Namespace(
            **{name: getattr(args, name, value) for name, value in defaults.items()}
        )
        options.ghs_strategy = GHSOptimizer.range_strategy(options.ghs_strategy)
        if (
            not isinstance(options.ghs_max_iterations, int)
            or not 1 <= options.ghs_max_iterations <= 32
        ):
            raise ValueError("ghs-max-iterations doit être compris entre 1 et 32")
        if (
            not np.isfinite(
                [
                    options.ghs_min_gain,
                    options.ghs_max_clip,
                    options.ghs_max_noise_gain,
                    options.ghs_plateau_fraction,
                ]
            ).all()
            or not 0 < options.ghs_min_gain < 1
            or not 0 <= options.ghs_max_clip <= 0.01
            or options.ghs_max_noise_gain < 1
            or not 0 < options.ghs_plateau_fraction < 1
        ):
            raise ValueError("Seuils GHS invalides")
        if not np.isfinite(options.ghs_dynamic_target) or not (
            0 < options.ghs_dynamic_target <= 1
        ):
            raise ValueError("ghs-dynamic-target doit être dans ]0,1]")
        if (
            not isinstance(options.ghs_dynamic_max_iterations, int)
            or not 1 <= options.ghs_dynamic_max_iterations <= 64
        ):
            raise ValueError("ghs-dynamic-max-iterations doit être compris entre 1 et 64")
        if (
            not np.isfinite([options.ghs_histogram_strength, options.ghs_histogram_clip]).all()
            or not 0 <= options.ghs_histogram_strength <= 1
            or not 1 <= options.ghs_histogram_clip <= 16
        ):
            raise ValueError("Paramètres d’égalisation GHS invalides")
        if options.ghs_chroma not in ("off", "balanced", "enhanced"):
            raise ValueError("Politique de chroma inconnue")
        if not np.isfinite(options.ghs_final_strength) or not (
            0 <= options.ghs_final_strength <= 10
        ):
            raise ValueError("ghs-final-strength doit être compris entre 0 et 10")
        if options.ghs_final_mode not in ("auto", "fixed"):
            raise ValueError("ghs-final-mode doit être auto ou fixed")
        if (not np.isfinite(options.ghs_highlight_retention)
                or not 0 < options.ghs_highlight_retention <= 1):
            raise ValueError("ghs-highlight-retention doit être dans ]0,1]")
        if (not np.isfinite(options.ghs_log_rms_weight)
                or not 0 <= options.ghs_log_rms_weight <= 10):
            raise ValueError("ghs-log-rms-weight doit être dans [0,10]")
        QuartileGHSProcessor.validate_options(options)
        return options

    def final_stretch(
        self, data: np.ndarray, analyzer: HistogramAnalyzer,
        backend: ComputeBackend, strength: float, mode: str = "auto",
        retention: float = 0.9, stars: np.ndarray | None = None,
        headroom: float = 0.95,
        rms_weight: float = DEFAULT_LOG_RMS_WEIGHT,
        shape_options: argparse.Namespace | None = None,
        reference_shape: JSONReport | None = None,
        trial_images: HistogramDiagnostics | None = None,
        blackpoint_reference: np.ndarray | None = None,
        weak_sigma: float = 1.1,
    ) -> tuple[np.ndarray, JSONReport]:
        """Délègue la dernière passe à la recherche D/B/SP/HP protégée.

        strength borne D en mode auto, ou fixe D en mode fixed ; zéro désactive.
        retention est la fraction de contraste brillant à conserver dans ]0,1].
        stars permet de vérifier aussi la recomposition screen à étoiles fixes.
        rms_weight pondère le gain relatif de régularité logarithmique ; dans
        [0,10], deux par défaut, zéro désactive sa contribution au classement.
        shape_options contient les paramètres résolus du mode piecewise ;
        dans ce cas le contrôle de forme remplace ce bonus global. None
        conserve le comportement de comparaison historique.
        reference_shape transmet la forme du fond avant égalisation pour
        empêcher l'accumulation des tolérances entre phases.
        trial_images capture les finalistes sur disque si l'export est activé.
        blackpoint_reference transmet les canaux positifs initiaux, pour un
        budget de perte commun aux phases du rendu.
        weak_sigma règle la détection faible connectée dans [1,3], défaut 1,1.
        Le moteur conserve l'identité si aucun candidat n'améliore le signal
        diffus sous contraintes. Les erreurs de données/backend sont propagées.
        Voir docs/scripts/postProcess/ghs-highlight-protection.md.
        """
        if not np.isfinite(strength) or not 0 <= strength <= 10:
            raise ValueError("ghs-final-strength doit être compris entre 0 et 10")
        output, report = ProtectedGHSFinalizer().search(
            data, analyzer, backend, strength, mode, retention, stars, headroom, rms_weight,
            shape_options, reference_shape, trial_images=trial_images,
            blackpoint_reference=blackpoint_reference, weak_sigma=weak_sigma,
        )
        parameters = report["parameters"]
        LOGGER.info(
            "GHS final %s : %s ; D=%.3f B=%.2f SP=%.5f HP=%.5f",
            mode, report["status"], parameters["D"], parameters["B"],
            parameters["SP"], parameters["HP"],
        )
        return output, report

    def balance_histogram(
        self, data: np.ndarray, analyzer: HistogramAnalyzer,
        backend: ComputeBackend, strength: float, clip_limit: float,
        shape_options: argparse.Namespace | None = None,
        trial_images: HistogramDiagnostics | None = None,
        blackpoint_reference: np.ndarray | None = None,
    ) -> tuple[np.ndarray, JSONReport]:
        """Étale les intensités par une CDF plafonnée mélangée à l'identité.

        Le plafond vaut clip_limit fois l'effectif moyen des classes ; l'excès
        est redistribué uniformément. La CDF bornée 0→0, 1→1 limite ainsi la pente
        de la courbe. strength=0 désactive cette phase globale, sans filtre spatial.
        Le gain commun aux RGB préserve les rapports de couleur ; il est réduit
        si nécessaire pour garder le canal maximal <=1. Une image de luminance
        constante est préservée. Le rapport mesure aussi l'amplification du bruit.
        En mode piecewise, shape_options impose une référence pleine résolution
        fixe. Un refus de forme réduit la force de moitié, au plus huit fois,
        depuis data. Aucun résultat intermédiaire ne devient la référence.
        Sans référence mesurable ou sans essai admissible, data est conservé.
        trial_images capture chaque essai complet, y compris les refus.
        blackpoint_reference désigne le masque positif de l'entrée linéaire ;
        None limite le budget à l'entrée de cette étape. La préparation CDF
        conserve au moins 65 % des pentes locales et borne leur déformation
        à 0,35, avant la recherche finale plus souple. Elle n'élargit pas le
        pic initial de plus de EQUALIZATION_PEAK_LIMIT : aucune phase suivante
        ne sait le resserrer.
        """
        state = analyzer.analyze(data, backend)
        before = state.metrics
        if strength == 0 or float(before["range_width"]) <= 1e-7:
            return data, {
                "status": "disabled" if strength == 0 else "constant distribution",
                "strength": strength, "clip_limit": clip_limit,
                "before": before, "after": before,
            }
        counts = state.counts.astype(np.float64)
        cap = clip_limit * float(counts.mean())
        limited = np.minimum(counts, cap)
        limited += (counts.sum() - limited.sum()) / len(counts)
        cdf = np.r_[0.0, np.cumsum(limited)]
        cdf /= cdf[-1]
        xp = backend.xp
        light = luminance(data, analyzer.color_mode, xp=xp)
        mapped = xp.asarray(xp.interp(
            light, xp.asarray(np.linspace(0, 1, len(cdf))), xp.asarray(cdf),
        ), dtype=data.dtype)
        maximum = xp.max(data, axis=0)
        shape_enabled = shape_options is not None and shape_options.ghs_histogram_model == 'piecewise'
        align_blackpoint = shape_enabled and shape_options.ghs_post_blackpoint == 'rise'
        reference = None
        report: JSONReport = dict(status='no admissible improvement', strength=0.,
                                  requested_strength=strength, clip_limit=clip_limit,
                                  transfer_cdf=cdf.tolist(),
                                  before=before, after=before, full_validation=[])
        if shape_enabled:
            report['before_histogram'] = state.report()
            reference = piecewise_histogram_profile(
                backend.numpy(xp.histogram(light, bins=128, range=(0, 1))[0]),
                shape_options.ghs_linearity_tolerance, shape_options.ghs_shape_smoothing,
            )
            report['shape_reference'] = reference
            if not reference['measurable']:
                report['reason'] = 'unmeasurable histogram shape'
                return data, report
        for step in range(CDF_SHAPE_BACKTRACKS+1 if shape_enabled else 1):
            effective = strength/2**step
            target = (1-effective)*light+effective*mapped
            gain = target/xp.maximum(light, 1e-30)
            gain = xp.minimum(gain, 1/xp.maximum(maximum, 1e-30))
            output = data*gain[None]
            post: JSONReport = {'BP': 0., 'status': 'disabled'}
            if align_blackpoint:
                output, post = HistogramBlackpointNormalizer.apply(
                    output, shape_options.ghs_blackpoint_loss, xp,
                    reference=data if blackpoint_reference is None else blackpoint_reference,
                )
            measured = analyzer.analyze(output, backend)
            if shape_enabled:
                output_light = luminance(output, analyzer.color_mode, xp=xp)
                profile = piecewise_histogram_profile(
                    backend.numpy(xp.histogram(output_light, bins=128, range=(0, 1))[0]),
                    shape_options.ghs_linearity_tolerance, shape_options.ghs_shape_smoothing,
                )
                del output_light
                audit = compare_histogram_shapes(
                    reference, profile,
                    max_peak_shift=min(shape_options.ghs_shape_peak_shift, CDF_MAX_PEAK_SHIFT),
                    **shape_comparison_options(shape_options),
                )
                profile['shape_preservation'] = audit
                rejections = list(audit['rejections'])
                widening = HistogramRenderQuality.initial_peak_ratio(reference, profile)
                if widening is not None and widening > EQUALIZATION_PEAK_LIMIT:
                    rejections.append(PEAK_WIDTH_REJECTION)
                if (align_blackpoint and
                        post['loss_fraction'] > shape_options.ghs_blackpoint_loss+1e-12):
                    rejections.append('cumulative blackpoint loss')
                report['full_validation'].append(dict(
                    parameters={'strength': effective}, profile=profile,
                    post_BP=post['BP'], post_blackpoint=post,
                    rejections=rejections, histogram=measured.report(),
                ))
                if trial_images is not None:
                    trial_images.capture(report['full_validation'][-1], output)
                if audit['achieved'] is not True or rejections:
                    del output
                    continue
                report['shape_preservation'] = audit
            report.update(
                status='applied', method='clipped global CDF mixed with identity',
                strength=effective, after=measured.metrics,
                post_BP=post['BP'], post_blackpoint=post,
                maximum_curve_slope=(1-effective)+effective*(clip_limit+1),
                gamut_limited_fraction=float(xp.mean(
                    target/xp.maximum(light, 1e-30) > 1/xp.maximum(maximum, 1e-30),
                ).item()),
            )
            return output, report
        report['reason'] = 'no shape-preserving CDF strength'
        return data, report

    def expand_dynamic_range(
        self, data: np.ndarray, analyzer: HistogramAnalyzer,
        backend: ComputeBackend, target: float, max_iterations: int,
        protect_blackpoint: bool = False,
    ) -> tuple[np.ndarray, JSONReport, list[JSONReport]]:
        """Complète GHS par une expansion linéaire commune aux canaux RGB.

        La couverture est max(RGB)-min(RGB), en unités normalisées, sans quantile.
        Chaque passage recale BP sur le premier RGB positif puis multiplie tous
        les canaux par un gain <=2, borné pour atteindre la cible sans dépasser 1.
        La borne d'itérations et une tolérance float32 empêchent les rebouclages.
        Les gardes de bruit de la recherche GHS ne bloquent pas cette expansion
        demandée ; les métriques finales permettent d'en mesurer les effets.
        protect_blackpoint place le seuil sous le premier flottant positif,
        afin de préserver le budget global même lorsque les minima sont liés.
        Retourne l'image, le rapport de boucle et les histogrammes intermédiaires.
        Les données constantes restent intactes, sans dynamique inventée.
        """
        xp = backend.xp
        initial_width = float((xp.max(data) - xp.min(data)).item())
        current = data
        records: list[JSONReport] = []
        histograms: list[JSONReport] = []
        reason = "max_iterations"
        tolerance = float(8 * np.finfo(np.float32).eps)
        for iteration in range(max_iterations):
            width = float((xp.max(current) - xp.min(current)).item())
            if width >= target - tolerance:
                reason = "target reached"
                break
            if width <= 0:
                reason = "constant distribution"
                break
            bp, bp_reason = analyzer.blackpoint(current, backend)
            if protect_blackpoint and bp > 0:
                bp = HistogramBlackpointNormalizer.safe_threshold(bp, current.dtype)
                if bp == 0:
                    bp_reason = 'below useful intensity resolution'
            shifted = linear_blackpoint(current, bp, xp=xp) if bp > 0 else current
            maximum = float(xp.max(shifted).item())
            shifted_width = float((xp.max(shifted) - xp.min(shifted)).item())
            if maximum <= 0 or shifted_width <= 0:
                reason = "constant distribution"
                break
            gain = min(2.0, target / shifted_width, 1.0 / maximum)
            candidate = shifted * gain
            next_width = float((xp.max(candidate) - xp.min(candidate)).item())
            if next_width <= width:
                reason = "no dynamic improvement"
                break
            current = candidate
            state = analyzer.analyze(current, backend)
            histograms.append(state.report())
            records.append({
                "iteration": iteration + 1, "BP": bp, "BP_reason": bp_reason,
                "gain": gain, "width_before": width, "width_after": next_width,
            })
            LOGGER.info(
                "AutoGHS dynamique : passage %d BP=%.6f gain=%.3f étendue=%.6f cible=%.3f",
                iteration + 1, bp, gain, next_width, target,
            )
        final_width = float((xp.max(current) - xp.min(current)).item())
        reached = bool(final_width >= target - tolerance)
        if reached:
            reason = "target reached"
        return current, {
            "metric": "max(RGB)-min(RGB)", "target": target,
            "initial_width": initial_width, "final_width": final_width,
            "target_reached": reached, "stop_reason": reason,
            "max_iterations": max_iterations, "iterations": records,
        }, histograms

    def optimize(
        self,
        data: np.ndarray,
        strategy: str,
        args: argparse.Namespace,
        backend: ComputeBackend,
        rendered_stars: np.ndarray | None = None, headroom: float = 0.95,
        trial_images: HistogramDiagnostics | None = None,
    ) -> tuple[np.ndarray, JSONReport]:
        """Exécute le GHS, avec une reprise CPU unique après manque de VRAM en auto.

        Les entrées CPU linéaires et les étoiles déjà rendues servent de point
        de reprise ; aucun résultat GPU partiel n'est accepté. Seule la
        saturation de mémoire GPU de PyTorch (CUDA ou MPS) autorise la reprise,
        uniquement si le backend a été demandé en auto. GPU explicite, mémoire
        hôte épuisée et autres erreurs restent fatals. Le backend partagé indique le périphérique
        réellement utilisé et le rapport conserve le motif de reprise.
        Les paramètres et critères du rendu sont identiques dans les deux cas.

        Parameters
        ----------
        data : numpy.ndarray
            Entrée RGB linéaire normalisée, conservée intacte pour une reprise.
        strategy : str
            Seule la valeur range est disponible.
        args : argparse.Namespace
            Paramètres GHS résolus par les mécanismes habituels de configuration.
        backend : ComputeBackend
            Moteur sélectionné. Son état effectif devient CPU après une reprise.
        rendered_stars : numpy.ndarray or None, optional
            Argument conservé pour compatibilité, sans influence sur le fond.
        headroom : float, optional
            Argument conservé pour compatibilité, sans influence sur le fond.
        trial_images : HistogramDiagnostics or None, optional
            Cache JPEG facultatif partagé avec l'export de galerie. Le calcul
            ne change pas de critères et ne conserve aucune image candidate.

        Returns
        -------
        tuple of numpy.ndarray and JSONReport
            Rendu CPU complet et audit ; backend_fallback décrit la reprise
            éventuelle. Aucun résultat interrompu n'est accepté.

        Raises
        ------
        ValueError
            Entrée ou paramètres invalides.
        MemoryError
            RAM hôte insuffisante.
        torch.OutOfMemoryError
            Saturation de la mémoire GPU sans reprise autorisée.
        RuntimeError
            Autre panne de calcul, transmise sans reprise automatique.
        """
        try:
            return self._optimize_once(data, strategy, args, backend, rendered_stars, headroom,
                                      **({'trial_images': trial_images} if trial_images is not None else {}))
        except (MemoryError, RuntimeError) as error:
            if backend.requested != 'auto' or not backend.is_out_of_memory(error):
                raise
            message = str(error)
            source = backend.name
            cpu_data = data if isinstance(data, np.ndarray) else backend.numpy(data)
            cpu_stars = rendered_stars
            if cpu_stars is not None and not isinstance(cpu_stars, np.ndarray):
                cpu_stars = backend.numpy(cpu_stars)
            data, rendered_stars = cpu_data, cpu_stars
            # Les cadres interrompus retenaient les grands tableaux GPU.
            # Vider leurs références avant la réserve et la nouvelle exécution.
            traceback.clear_frames(error.__traceback__)
            backend.release_unused_memory()
            backend.name = 'cpu'
            backend.reason = f'CPU retry after {source.upper()} out of memory: ' + message
            backend.device['fallback_from'] = source
            LOGGER.warning(
                'AutoGHS : mémoire %s épuisée sous %s ; reprise unique '
                'du rendu GHS sur CPU : %s', source.upper(), platform.system(), message,
            )
        output, report = self._optimize_once(
            cpu_data, strategy, args, backend, cpu_stars, headroom,
            **({'trial_images': trial_images} if trial_images is not None else {}),
        )
        report['backend_fallback'] = {'from': source, 'to': 'cpu', 'reason': message}
        return output, report

    def _optimize_once(
        self,
        data: np.ndarray,
        strategy: str,
        args: argparse.Namespace,
        backend: ComputeBackend,
        rendered_stars: np.ndarray | None = None, headroom: float = 0.95,
        trial_images: HistogramDiagnostics | None = None,
    ) -> tuple[np.ndarray, JSONReport]:
        """Optimise l'étendue robuste RANGE par prédiction puis contrôle RGB.

        Entrées et retour identiques à optimize ; cette exécution unique ne
        traite aucune erreur de mémoire et ne change jamais de backend.

        strategy doit valoir range ; cet argument conserve la signature des
        appels internes existants, sans autre recherche disponible.
        Le plateau est le premier ralentissement relatif du gain de largeur à
        moins de 20 % du gain marginal maximal observé. Trois finalistes voisins
        et les meilleurs scores prédits sont vérifiés sur les vrais pixels RGB.
        BP est recalé avant chaque recherche. L’égalisation, l’expansion de
        dynamique et la chroma précèdent la recherche finale D/B/SP/HP protégée,
        appliquée au fond seul avant fusion stellaire. rendered_stars et
        headroom sont conservés pour compatibilité et ignorés par les recherches.
        Après une transformation, une recherche finale active qui n'atteint
        pas ses critères retourne TARGETS_NOT_REACHED avec le meilleur rendu
        admissible. Sans transformation, NO_IMPROVEMENT reste conservé.
        Une exception backend n'est jamais
        assimilée à une convergence. Voir auto-ghs-algorithm.md.
        """
        validate_rgb(data)
        if strategy != "range":
            raise ValueError("Seule la stratégie range est disponible")
        options = self.options(args)
        analyzer = HistogramAnalyzer(
            options.ghs_bins,
            options.ghs_q_low,
            options.ghs_q_high,
            options.ghs_color_mode,
        )
        xp = backend.xp
        current = xp.asarray(data, dtype=xp.float32)
        align_blackpoint = options.ghs_histogram_model == 'piecewise' and options.ghs_post_blackpoint == 'rise'
        blackpoint_reference = current > 0 if align_blackpoint else None
        initial = analyzer.analyze(current, backend)
        state = initial
        records: list[JSONReport] = []
        blackpoint_records: list[JSONReport] = []
        histograms = [initial.report()]
        histogram_stages = [dict(stage='Entrée linéaire', status='reference', histogram=initial.report())]
        if trial_images is not None:
            trial_images.capture(histogram_stages[-1], current)
        stop = "max_iterations"
        metric = "range_width"
        baseline_iqr = max(float(initial.metrics["iqr"]), 1e-12)
        baseline_noise = initial.metrics["background_noise_proxy"]
        for iteration in range(options.ghs_max_iterations):
            if float(state.metrics["range_width"]) <= 1e-7:
                stop = "constant distribution"
                break
            bp_used, bp_reason = analyzer.blackpoint(current, backend)
            if align_blackpoint and bp_used > 0:
                bp_used = HistogramBlackpointNormalizer.safe_threshold(bp_used, current.dtype)
                if bp_used == 0:
                    bp_reason = 'below useful intensity resolution'
            blackpoint_records.append({
                "iteration": iteration + 1, "BP": bp_used, "reason": bp_reason,
            })
            if bp_used > 0:
                current = linear_blackpoint(current, bp_used, xp=xp)
                state = analyzer.analyze(current, backend)
                histograms.append(state.report())
            sp = max(0.0, float(state.metrics["peak"]) - 1.5 / options.ghs_bins)
            concentration = CONCENTRATION_SCHEDULE[
                min(iteration, len(CONCENTRATION_SCHEDULE) - 1)
            ]
            parameters = {"B": concentration, "SP": sp, "LP": 0.0, "HP": 1.0}
            centers = (np.arange(options.ghs_bins) + 0.5) / options.ghs_bins
            candidates: list[JSONReport] = []
            previous_width = float(state.metrics[metric])
            best_marginal = 0.0
            plateau_index = None
            for strength in np.arange(
                CANDIDATE_D_STEP,
                CANDIDATE_D_MAXIMUM + CANDIDATE_D_STEP / 2,
                CANDIDATE_D_STEP,
            ):
                mapped = ghs_transfer(centers, float(strength), **parameters)
                counts = np.histogram(
                    mapped, bins=options.ghs_bins, range=(0, 1), weights=state.counts
                )[0]
                prediction = analyzer.from_counts(counts)
                width = float(prediction[metric])
                marginal = (width - previous_width) / CANDIDATE_D_STEP
                if (
                    plateau_index is None
                    and best_marginal > 0
                    and marginal < options.ghs_plateau_fraction * best_marginal
                ):
                    plateau_index = max(0, len(candidates) - 1)
                best_marginal = max(best_marginal, marginal)
                previous_width = width
                candidates.append(
                    {
                        "D": float(strength),
                        **parameters,
                        "predicted_width": width,
                        "predicted_peaks": prediction["significant_peaks"],
                        "predicted_median": prediction["median"],
                        "predicted_iqr": prediction["iqr"],
                        "predicted_marginal": marginal,
                    }
                )
            if plateau_index is None:
                plateau_index = int(
                    np.argmax([c["predicted_width"] for c in candidates])
                )
            # Reclasser sur les vrais histogrammes RGB ; la prédiction n'est pas un oracle.
            indices = {
                max(0, plateau_index - 1),
                plateau_index,
                min(len(candidates) - 1, plateau_index + 1),
                0,
            }
            admissible = [
                index
                for index, candidate in enumerate(candidates)
                if candidate["predicted_median"] <= MAX_BACKGROUND_MEDIAN
                and candidate["predicted_iqr"] / baseline_iqr
                <= options.ghs_max_noise_gain
            ]
            ranked = sorted(
                admissible, key=lambda index: candidates[index]["predicted_width"]
            )
            indices.update(ranked[-2:])
            best = None
            best_width = float(state.metrics[metric])
            for index in sorted(indices):
                candidate = candidates[index]
                transformed = ghs_rgb(
                    current,
                    candidate["D"],
                    **parameters,
                    color_mode=options.ghs_color_mode,
                    xp=xp,
                )
                post: JSONReport = {'BP': 0., 'status': 'disabled'}
                if align_blackpoint:
                    transformed, post = HistogramBlackpointNormalizer.apply(
                        transformed, options.ghs_blackpoint_loss, xp,
                        reference=blackpoint_reference,
                    )
                measured = analyzer.analyze(transformed, backend)
                metrics = measured.metrics
                rejection = None
                if metrics["nonfinite_count"]:
                    raise RuntimeError("GHS a produit des pixels non finis")
                if (align_blackpoint and post.get('loss_fraction', 0.)
                        > options.ghs_blackpoint_loss+1e-12):
                    rejection = 'cumulative blackpoint loss'
                elif (
                    max(metrics["white_fraction_rgb"])
                    > max(state.metrics["white_fraction_rgb"]) + options.ghs_max_clip
                ):
                    rejection = "highlight clipping"
                elif metrics["median"] > MAX_BACKGROUND_MEDIAN:
                    rejection = "background too bright"
                elif metrics["iqr"] / baseline_iqr > options.ghs_max_noise_gain or (
                    baseline_noise is not None
                    and baseline_noise > 0
                    and metrics["background_noise_proxy"] is not None
                    and metrics["background_noise_proxy"] / baseline_noise
                    > options.ghs_max_noise_gain
                ):
                    rejection = "background noise/IQR amplification limit"
                elif metrics["significant_peaks"] > max(
                    2, int(state.metrics["significant_peaks"]) + 1
                ):
                    rejection = "histogram bifurcation"
                # L'écart inter-quantiles supérieur ne doit pas s'effondrer en hautes lumières.
                elif (
                    metrics["q_high"] > HIGHLIGHT_BOUNDARY
                    and metrics["range_width"]
                    < state.metrics["range_width"] * MIN_HIGHLIGHT_WIDTH_RATIO
                ):
                    rejection = "highlight compression"
                candidate.update(
                    {
                        "measured": metrics,
                        "post_BP": post['BP'], "post_blackpoint": post,
                        "rejection": rejection,
                        "prediction_error": float(metrics[metric])
                        - candidate["predicted_width"],
                    }
                )
                width = float(metrics[metric])
                if rejection is None and width > best_width * (
                    1 + options.ghs_min_gain
                ):
                    best, best_width = (index, transformed, measured), width
                del transformed
            if best is None:
                records.append(
                    {
                        "iteration": iteration + 1,
                        "candidates": candidates,
                        "accepted": None,
                        "BP": bp_used,
                        "BP_reason": bp_reason,
                    }
                )
                stop = "no admissible improvement"
                break
            index, transformed, measured = best
            records.append(
                {
                    "iteration": iteration + 1,
                    "candidates": candidates,
                    "accepted": candidates[index],
                    "BP": bp_used,
                    "BP_reason": bp_reason,
                    "metrics": measured.metrics,
                }
            )
            current, state = transformed, measured
            del transformed
            histograms.append(state.report())
            histogram_stages.append(dict(stage=f'RANGE — passe {iteration+1}', status='accepted',
                                          parameters={**{key: candidates[index][key] for key in ('D', 'B', 'SP', 'LP', 'HP')},
                                                      'BP': bp_used},
                                          histogram=state.report()))
            histogram_stages[-1]['post_BP'] = candidates[index].get('post_BP', 0.)
            if trial_images is not None:
                trial_images.capture(histogram_stages[-1], current)
            LOGGER.info(
                "AutoGHS %s : itération %d D=%.2f B=%.1f SP=%.6f BP=%.6f",
                strategy,
                iteration + 1,
                candidates[index]["D"],
                concentration,
                sp,
                bp_used,
            )
        # Le tuple de sélection RANGE ne doit pas retenir une ancienne image
        # GPU pendant l'égalisation et les recherches finales.
        best = None
        post_ghs_metrics = state.metrics
        current, histogram_balance = self.balance_histogram(
            current, analyzer, backend, options.ghs_histogram_strength,
            options.ghs_histogram_clip,
            options if options.ghs_histogram_model == 'piecewise' else None,
            trial_images=trial_images,
            blackpoint_reference=blackpoint_reference,
        )
        if histogram_balance["status"] == "applied":
            histograms.append(analyzer.analyze(current, backend).report())
            histogram_stages.append(dict(stage='Égalisation partielle', status='applied',
                                          parameters={'strength': histogram_balance['strength']},
                                          post_BP=histogram_balance.get('post_BP', 0.),
                                          histogram=histograms[-1]))
            if trial_images is not None:
                trial_images.capture(histogram_stages[-1], current)
        reference_shape = histogram_balance.get('shape_reference')
        if reference_shape is None and options.ghs_histogram_model == 'piecewise':
            # Même si la CDF est désactivée, les phases suivantes gardent la
            # forme avant expansion plutôt que de redéfinir leur référence.
            light = luminance(current, analyzer.color_mode, xp=xp)
            reference_shape = piecewise_histogram_profile(
                backend.numpy(xp.histogram(light, bins=128, range=(0, 1))[0]),
                options.ghs_linearity_tolerance, options.ghs_shape_smoothing,
            )
            del light
        current, dynamic_report, dynamic_histograms = self.expand_dynamic_range(
            current, analyzer, backend, options.ghs_dynamic_target,
            options.ghs_dynamic_max_iterations,
            protect_blackpoint=align_blackpoint,
        )
        histograms.extend(dynamic_histograms)
        state = analyzer.analyze(current, backend)
        histogram_stages.append(dict(stage='Expansion de dynamique',
                                      status='applied' if dynamic_report['iterations'] else 'unchanged',
                                      histogram=state.report()))
        if trial_images is not None:
            trial_images.capture(histogram_stages[-1], current)
        before_chroma = backend.numpy(current).astype(np.float32)
        if options.ghs_chroma != "off":
            current = render_chroma(current, options.ghs_chroma, xp=xp)
            state = analyzer.analyze(current, backend)
            histograms.append(state.report())
            histogram_stages.append(dict(stage='Chroma '+options.ghs_chroma, status='applied',
                                          histogram=state.report()))
            if trial_images is not None:
                trial_images.capture(histogram_stages[-1], current)
        chroma_diagnostics = color_drift(before_chroma, backend.numpy(current))
        presentation_entry_histogram = state.report()
        # Les critères du fond restent indépendants des étoiles et de la fusion.
        current, presentation_stretch = self.final_stretch(
            current, analyzer, backend, options.ghs_final_strength,
            options.ghs_final_mode, options.ghs_highlight_retention,
            rms_weight=options.ghs_log_rms_weight,
            weak_sigma=options.ghs_weak_sigma,
            shape_options=(options if options.ghs_histogram_model == 'piecewise' else None),
            reference_shape=reference_shape,
            trial_images=trial_images,
            blackpoint_reference=blackpoint_reference,
        )
        if presentation_stretch["status"] == "applied":
            state = analyzer.analyze(current, backend)
            histograms.append(state.report())
        histogram_stages.append(dict(stage='Présentation protégée', status=presentation_stretch['status'],
                                      parameters=presentation_stretch['parameters'],
                                      post_BP=presentation_stretch.get('post_BP', 0.),
                                      histogram=state.report()))
        if trial_images is not None:
            trial_images.capture(histogram_stages[-1], current)
        shape_entry_histogram = state.report()
        quartile_report: JSONReport = {'status': 'disabled', 'iterations': []}
        # Le mode fixe reste un témoin exact ; force finale nulle désactive les deux recherches.
        if options.ghs_final_mode == 'auto' and options.ghs_final_strength > 0:
            current, quartile_report = LogHistogramRenderer().search(
                current, analyzer, backend, options,
                reference_shape=reference_shape,
                **({'trial_images': trial_images} if trial_images is not None else {}),
                **({'blackpoint_reference': blackpoint_reference}
                   if blackpoint_reference is not None else {}),
            )
            if quartile_report['status'] == 'applied':
                state = analyzer.analyze(current, backend)
                histograms.append(state.report())
        output = backend.numpy(current).astype(np.float32)
        validate_rgb(output)
        report = {
            "status": ("NO_IMPROVEMENT" if len(histograms) <= 1 else
                       "TARGETS_NOT_REACHED" if quartile_report.get('targets_achieved') is False
                       and quartile_report['status'] != 'disabled'
                       else "SUCCESS"),
            "strategy": strategy,
            "stop_reason": stop,
            "iterations": records,
            "histogram_balance": histogram_balance,
            "dynamic_range": dynamic_report,
            "presentation_stretch": presentation_stretch,
            "quartile_stretch": quartile_report,
            "blackpoint_iterations": blackpoint_records,
            "post_ghs": post_ghs_metrics,
            "histograms": histograms,
            "histogram_stages": histogram_stages,
            "shape_entry_histogram": shape_entry_histogram,
            "presentation_entry_histogram": presentation_entry_histogram,
            "initial": initial.metrics,
            "final": state.metrics,
            "color_mode": options.ghs_color_mode,
            "clip_mode": "rgbblend",
            "chroma": options.ghs_chroma,
            "parameters": vars(options),
            "chroma_diagnostics": chroma_diagnostics,
            "colorimetry": "human weights are an intensity proxy, primaries unknown",
            "noise_metric": (
                "MAD of horizontal differences in lower-quartile pairs / sqrt(2); "
                "IQR guard; both are proxies, not physical noise estimates"
            ),
        }
        if trial_images is not None:
            trial_images.capture(report, output)
        return output, report

    def post_process(
        self,
        input_path: Path,
        output_path: Path,
        args: argparse.Namespace | None = None,
    ) -> JSONReport:
        """Traite un fond seul avec RANGE et écrit un FITS distinct de la source."""
        args = self.options(self._get_args(args))
        data = normalized_planes(input_path)
        backend = ComputeBackend(
            args.compute_backend,
            self.estimate_working_bytes(data.shape, args.ghs_quartile_block_pixels),
        )
        result, report = self.optimize(data, "range", args, backend)
        output = Path(output_path).with_suffix(".fits")
        if Path(input_path).resolve() in (
            output.resolve(),
            Path(output_path).resolve(),
        ):
            raise ValueError("La sortie GHS ne peut pas remplacer la source")
        output.parent.mkdir(parents=True, exist_ok=True)
        write_rgb(Path(input_path), output, result, nonlinear=True, role="STARLESS")
        report["output_image"] = str(output.resolve())
        Path(output_path).write_text(json.dumps(report, indent=2), encoding="utf-8")
        return report
