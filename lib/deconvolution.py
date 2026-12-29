"""Déconvolution Siril et comparaison FWHM sur des étoiles appariées univoques.

Les fichiers de travail sont directs, sans niveau 001. Dans le plan numéroté,
le dossier porte le nom du rapport sans suffixe _work ; les sources sont
protégées avant sa réinitialisation. Le dossier préparé par un orchestrateur
de chaînes est conservé, avec ses masques et son rapport.
"""

from __future__ import annotations


import argparse
import csv
import json
import logging
from collections.abc import Sequence
from copy import copy, deepcopy
from dataclasses import dataclass
from pathlib import Path
from shutil import copyfile

import numpy as np
from astropy.io import fits
from PIL import Image, ImageDraw
from scipy.ndimage import median_filter, shift as subpixel_shift

from lib.deconvolution_quality import (
    InsufficientPSFStars, artifact_metrics, assess_quality, select_psf_stars,
    log_quality_diagnostics, selection_score_details,
)
from lib.postprocess_paths import reset_restoration_work_dir, treatment_file_prefix
from lib.reference_stars import image_plane
from lib.siril import Siril
from lib.logging_utils import log_duration
from lib.processor import processor
from lib.restoration import RestorationComparisonProcessor
from lib.restoration_quality import QualityReference
from lib.quality_processors import BoundedCache, file_key
from lib.type_defs import ConfigValue, JSONReport, StarMeasurement
from lib.siril_api import SirilCommand, command


# Fractions de chaque dimension : du tiers central au champ entier.
ADAPTIVE_CROP_FRACTIONS = (1 / 3, 1 / 2, 2 / 3, 1.0)
# Les pas sont normalisés : pas Siril (-gdstep) × maximum de l'image traitée.
# L'effet de rl ne dépend que de ce produit (un seul pixel porté au maximum de
# l'image entière peut multiplier l'effet d'un pas fixe), d'où un pas
# transposable de la zone à l'image entière et d'une cible à l'autre.
# Recherche adaptative en deux temps, depuis ADAPTIVE_MIN_STEP :
# 1. montée par sauts calculés : le gain FWHM croît à peu près comme le pas ;
#    le pas suivant vise ADAPTIVE_TARGET_GAIN × gain minimal, facteur borné par
#    ADAPTIVE_JUMP_RANGE. ×2 garantit la progression de l'ancienne grille ;
#    ×16 borne l'extrapolation d'un gain de l'ordre du bruit de mesure.
# 2. dichotomie géométrique entre le dernier pas sans artefact (accepté ou
#    trop faible) et le premier refusé pour artefacts, jusqu'à un rapport
#    ADAPTIVE_BRACKET_RATIO (précision de l'ancien affinage), au plus
#    ADAPTIVE_MAX_BISECTIONS coupes. Sans affinage, aucun pas n'est retenu
#    quand le premier pas est trop faible et le suivant déjà refusé.
ADAPTIVE_MIN_STEP = 0.0001
ADAPTIVE_TARGET_GAIN = 2.
ADAPTIVE_JUMP_RANGE = (2., 16.)
ADAPTIVE_BRACKET_RATIO = float(np.sqrt(2.))
ADAPTIVE_MAX_BISECTIONS = 3
# Zone de contrôle des étoiles brillantes : même taille que la zone centrale,
# placée sur le plus grand nombre des BRIGHT_CROP_STARS étoiles non saturées
# les plus brillantes du champ. La zone centrale d'une galaxie peut n'en
# contenir aucune : un pas accepté sur la zone peut alors être refusé sur
# l'image entière. Ignorée sous BRIGHT_CROP_MIN_STARS étoiles cataloguées.
BRIGHT_CROP_STARS = 20
BRIGHT_CROP_MIN_STARS = 5
# Références de qualité gardées : zone centrale, zone brillante, image entière.
QUALITY_REFERENCE_CACHE_SIZE = 3
# Régularisations TV essayées (alpha de Siril : plus faible = plus régularisé).
DEFAULT_ALPHAS = (300., 1000.)
# Amplitude maximale des étoiles PSF (fraction de la pleine échelle) : écarte
# les cœurs proches de la saturation, non linéaires.
PSF_MAX_AMPLITUDE = 0.7
# Étoiles minimales pour une PSF empirique (médiane des vignettes).
MIN_EMPIRICAL_PSF_STARS = 3
# Taille automatique de la PSF : demi-côté en FWHM des étoiles mesurées, donc
# adapté à l'échantillonnage (focale, ouverture, pixel) de chaque instrument.
# 2 FWHM : le rl de Siril dépend
# de la taille du fichier PSF à contenu égal (gaussienne de 3,2 px au pas
# 0,0016 : +9,5 % en 15 px, +45,6 % calculée sur 35 px, NaN complétée de
# zéros) ; une PSF à ailes trop larges élargit les étoiles. Les ailes
# au-delà restent hors PSF : la recherche du pas est bornée par les contrôles
# de halo et d'anneau (StellarHaloProcessor). Bornes en pixels.
PSF_HALF_WIDTH_FWHM = 2.0
PSF_MIN_SIZE = 7
PSF_MAX_SIZE = 255
# Côté minimal du fichier PSF transmis à rl, complété de zéros (contenu
# inchangé). Siril 1.4.6 : avec une PSF de 13 px, rl ajoute à chaque étoile
# une copie décalée de 5 à 9 px ; de 15 px, la même PSF complétée ne la
# produit plus (deux champs vérifiés). Contournement partiel : une PSF
# aveugle de 19 px a aussi produit une copie ; StellarGhostProcessor la rejette.
SIRIL_RL_MIN_PSF_SIZE = 15
# PSF des étoiles choisies (empirical_psf), en FWHM : cœur empirique jusqu'à
# PSF_CORE_FWHM[0], raccord cosinus jusqu'à PSF_CORE_FWHM[1], ailes de Moffat
# ajustées sur le profil jusqu'à PSF_WING_FIT_FWHM, fond des vignettes dans
# l'anneau PSF_SKY_FWHM. β de Moffat borné (au-dessous de 1 le flux diverge).
PSF_CORE_FWHM = (1.0, 2.0)
PSF_WING_FIT_FWHM = 4.0
PSF_SKY_FWHM = (6.0, 8.0)
PSF_MOFFAT_BETA = (1.01, 20.0)
# Erreur relative attribuée à chaque pixel de la pile pour l'ajustement des ailes.
PSF_FIT_RELATIVE_ERROR = 0.05
# Apodisation cosinus finale, de PSF_EDGE_TAPER × demi-côté jusqu'au bord :
# sans elle, le flux coupé au bord creuse un halo sombre à ce rayon.
PSF_EDGE_TAPER = 0.6
# Correction du halo sombre (dering_dark_halos), en FWHM de chaque étoile :
# disque corrigé, puis anneau du fond de ciel local avant déconvolution.
DERING_RADIUS_FWHM = 4.0
DERING_SKY_FWHM = (6.0, 8.0)
# Plancher des FWHM du catalogue pour ces rayons, en pixels.
DERING_MIN_FWHM_PX = 1.0
# Pixels minimaux de l'anneau de fond pour corriger autour d'une étoile.
DERING_MIN_SKY_PIXELS = 20
# Texture relevée : écart au filtre médian de DERING_TEXTURE_FILTER_FWHM FWHM
# (3 px au moins), recentré par anneaux de DERING_TEXTURE_BIN_PX px.
DERING_TEXTURE_FILTER_FWHM = 1.0
# Borne de la texture, en bruit (MAD normalisée) de l'anneau de ciel local.
DERING_TEXTURE_CLIP_SIGMA = 3.0
DERING_TEXTURE_BIN_PX = 0.5
# Étoiles saturées : original rétabli dans DERING_RADIUS_FWHM, raccord cosinus
# depuis SATURATED_BLEND_START_FWHM. Leur sommet plat n'est pas une PSF : la
# déconvolution y creuse un croissant sombre, invisible
# aux contrôles qui excluent les étoiles saturées.
SATURATED_BLEND_START_FWHM = 3.0
# Saturation reconnue aussi sur l'image : pic (dans 1 FWHM) d'au moins cette
# fraction du maximum du canal. findstar ne marque pas un plateau sous la
# pleine échelle (étoile plafonnée au maximum de l'image empilée).
SATURATION_PEAK_FRACTION = 0.95
# Plans de relèvement gardés par recherche : zone centrale, zone brillante,
# image entière.
DERING_PLAN_CACHE_SIZE = 3


def psf_kernel_size(fwhm_px: float, half_width_fwhm: float = PSF_HALF_WIDTH_FWHM) -> int:
    """Côté impair de la PSF pour une FWHM médiane en pixels.

    Vaut 2 × ceil(half_width_fwhm × FWHM) + 1, borné à
    [PSF_MIN_SIZE ; PSF_MAX_SIZE]. Lève ValueError si la FWHM n'est pas un
    nombre fini strictement positif.
    """
    if not np.isfinite(fwhm_px) or fwhm_px <= 0:
        raise ValueError(f"FWHM invalide pour la taille de PSF : {fwhm_px}")
    size = 2 * int(np.ceil(half_width_fwhm * fwhm_px)) + 1
    return int(min(PSF_MAX_SIZE, max(PSF_MIN_SIZE, size)))


def pad_psf(kernel: np.ndarray, size: int = SIRIL_RL_MIN_PSF_SIZE) -> np.ndarray:
    """Complète de zéros, symétriquement, une PSF carrée impaire de côté < size.

    Le contenu et la normalisation sont inchangés ; une PSF de côté au moins
    égal est rendue telle quelle. Lève ValueError pour une PSF non carrée ou
    de côté pair, ou une taille cible paire.
    """
    height, width = kernel.shape
    if height != width or height % 2 != 1 or size % 2 != 1:
        raise ValueError(f"PSF non carrée ou de côté pair : {kernel.shape} -> {size}")
    margin = (size - height) // 2
    return np.pad(kernel, margin) if margin > 0 else kernel


def psf_size_option(value: str) -> str | int:
    """Convertit --deconvolution-psf-size : « auto » ou un entier impair."""
    return 'auto' if value == 'auto' else int(value)


def dering_dark_halos(
    source: Path | str, candidate: Path | str, stars: Sequence[StarMeasurement],
) -> JSONReport:
    """Supprime le halo plus sombre que le ciel creusé autour des étoiles.

    Richardson-Lucy, avec une PSF de la largeur réelle des étoiles, creuse vers
    2 FWHM un anneau sous le fond de ciel, qui assombrit aussi la nébulosité
    voisine. Pour chaque étoile du catalogue de ``source`` (saturées
    comprises), dans le disque de rayon DERING_RADIUS_FWHM × sa FWHM, chaque
    pixel du candidat est relevé à min(source, fond local + texture) s'il lui
    est inférieur. Le fond local est la médiane, dans ``source`` et par canal,
    de l'anneau DERING_SKY_FWHM ; la texture est l'écart du pixel source à
    sa médiane locale (DERING_TEXTURE_FILTER_FWHM FWHM), bornée sans palier
    à DERING_TEXTURE_CLIP_SIGMA fois son bruit dans l'anneau de ciel, puis de
    médiane nulle par anneau : le bruit d'origine, sans la pente du cœur. Relever à une constante laissait un anneau
    plat, sans bruit, très visible. Un pixel modifié reste au plus égal à
    l'original : le resserrement des ailes au-dessus du fond et le gain du
    cœur sont conservés.

    Autour des étoiles saturées (champ ``saturated``, ou pic d'au moins
    SATURATION_PEAK_FRACTION du maximum d'un canal de ``source``), l'original est rétabli
    dans le même disque, avec un raccord cosinus depuis
    SATURATED_BLEND_START_FWHM × FWHM : leur sommet plat n'est pas déconvoluable.

    Le candidat est réécrit sur place, en-tête et type de données conservés
    (entiers arrondis et bornés). Les coordonnées sont celles de Siril
    (origine en bas, centres des pixels à .5) ; ROWORDER est respecté.

    Le seuil de relèvement de chaque étoile ne dépend que de ``source`` et de
    son catalogue : dering_plan le calcule une fois, apply_dering l'applique
    à un candidat. Une recherche réutilise le même plan pour tous ses essais.

    Returns
    -------
    dict
        star_count (étoiles traitées), saturated_count (étoiles saturées
        protégées), lifted_pixels, lifted_fraction (fraction des valeurs,
        tous canaux).

    Raises
    ------
    ValueError
        Formes différentes, ou image sans données.
    """
    with fits.open(candidate, memmap=False) as hdul:
        top_down = hdul[0].header.get('ROWORDER', 'BOTTOM-UP') == 'TOP-DOWN'
    return apply_dering(dering_plan(source, stars, top_down), candidate)


@dataclass(frozen=True)
class DeringStar:
    """Relèvement d'une étoile : fenêtre, disque, seuils par canal sur le disque.

    ``blend`` (étoiles saturées) : poids du raccord cosinus et fenêtres de la
    source, par canal, pour rétablir l'original avant le relèvement.
    """

    window: tuple[slice, slice]
    disk: np.ndarray
    floors: tuple[np.ndarray, ...]
    blend: tuple[np.ndarray, tuple[np.ndarray, ...]] | None


@dataclass(frozen=True)
class DeringPlan:
    """Seuils de relèvement des étoiles d'une source (dering_plan), dans l'ordre."""

    shape: tuple[int, ...]
    top_down: bool
    stars: tuple[DeringStar, ...]
    saturated_count: int


def dering_plan(
    source: Path | str, stars: Sequence[StarMeasurement], top_down: bool = False,
) -> DeringPlan:
    """Seuils de relèvement de dering_dark_halos, calculés sur ``source`` seule.

    ``top_down`` : orientation ROWORDER du candidat, qui retourne aussi les
    plans de la source. Mêmes étoiles retenues, mêmes seuils et même ordre
    que dering_dark_halos ; les seuils ne sont gardés que sur le disque.
    """
    with fits.open(source, memmap=False) as hdul:
        original = hdul[0].data
        if original is None:
            raise ValueError(f"FITS sans données : {source}")
        scale_b = (np.iinfo(original.dtype).max
                   if np.issubdtype(original.dtype, np.integer) else 1)
        before = np.asarray(original, dtype=float) / scale_b
    planes_b = before[None] if before.ndim == 2 else before
    if top_down:
        planes_b = planes_b[:, ::-1]
    height, width = planes_b.shape[1:]
    maxima = [float(np.nanmax(plane)) for plane in planes_b]
    plan, protected = [], 0
    for star in stars:
        fwhm = max(float(star["fwhm"]), DERING_MIN_FWHM_PX)
        x, y = star["x"] - .5, star["y"] - .5
        radius = int(np.ceil(DERING_SKY_FWHM[1] * fwhm))
        cx, cy = int(round(x)), int(round(y))
        x0, x1 = max(0, cx - radius), min(width, cx + radius + 1)
        y0, y1 = max(0, cy - radius), min(height, cy + radius + 1)
        if x0 >= x1 or y0 >= y1:
            continue
        yy, xx = np.mgrid[y0:y1, x0:x1]
        rr = np.hypot(xx - x, yy - y)
        disk = rr <= DERING_RADIUS_FWHM * fwhm
        sky = (rr >= DERING_SKY_FWHM[0] * fwhm) & (rr < DERING_SKY_FWHM[1] * fwhm)
        if sky.sum() < DERING_MIN_SKY_PIXELS or not disk.any():
            continue
        core = rr <= fwhm
        saturated = bool(star.get("saturated", False)) or any(
            np.nanmax(plane[y0:y1, x0:x1][core]) >= SATURATION_PEAK_FRACTION * top
            for plane, top in zip(planes_b, maxima) if top > 0 and core.any())
        protected += saturated
        keep = None
        if saturated:
            start, end = SATURATED_BLEND_START_FWHM * fwhm, DERING_RADIUS_FWHM * fwhm
            keep = np.where(rr <= start, 1., np.where(
                rr >= end, 0., .5 * (1 + np.cos(np.pi * (rr - start) / (end - start)))))
        bins = np.floor(rr / DERING_TEXTURE_BIN_PX).astype(int)
        rings = [bins == r for r in np.unique(bins[disk])]
        size = 2 * int(round(DERING_TEXTURE_FILTER_FWHM * fwhm / 2)) + 1
        floors, sources = [], []
        for plane_b in planes_b:
            b = plane_b[y0:y1, x0:x1]
            # Texture de la source : écart à sa médiane locale (filtre d'environ
            # une FWHM), qui suit la pente lisse et monotone du cœur sans la
            # prendre pour du bruit. Celle de la sortie porte le grain de rl,
            # et un profil radial laissait des croissants noirs au bord des
            # cœurs dissymétriques.
            texture = b - median_filter(b, size=max(3, size), mode="nearest")
            # Bornée sans palier (tangente hyperbolique) au bruit du ciel
            # local : un écart plus fort est une structure, pas du bruit.
            noise = 1.4826 * float(np.median(np.abs(texture[sky] - np.median(texture[sky]))))
            limit = DERING_TEXTURE_CLIP_SIGMA * noise
            texture = limit * np.tanh(texture / limit) if limit > 0 else np.zeros_like(b)
            for ring in rings:   # médiane nulle par anneau : aucun biais sous le ciel
                texture[ring] -= np.median(texture[ring])
            floors.append(np.minimum(b, np.median(b[sky]) + texture)[disk])
            if saturated:   # l'original n'est rétabli qu'autour des saturées
                sources.append(b.copy())
        plan.append(DeringStar(
            window=np.s_[y0:y1, x0:x1], disk=disk, floors=tuple(floors),
            blend=(keep, tuple(sources)) if saturated else None))
    return DeringPlan(shape=before.shape, top_down=top_down, stars=tuple(plan),
                      saturated_count=protected)


def apply_dering(plan: DeringPlan, candidate: Path | str) -> JSONReport:
    """Applique un plan de dering_plan au candidat, réécrit sur place.

    Étoiles dans l'ordre du plan : l'original est d'abord rétabli autour des
    saturées, puis chaque pixel du disque inférieur à son seuil y est relevé.
    Mêmes résultats que dering_dark_halos (voir son docstring).
    """
    with fits.open(candidate, memmap=False) as hdul:
        raw, header = hdul[0].data, hdul[0].header.copy()
    if raw is None or raw.shape != plan.shape:
        raise ValueError("Candidat de déconvolution sans données ou de forme différente")
    if (header.get('ROWORDER', 'BOTTOM-UP') == 'TOP-DOWN') != plan.top_down:
        raise ValueError("Plan de relèvement d'une autre orientation que le candidat")
    integer = np.issubdtype(raw.dtype, np.integer)
    scale_a = np.iinfo(raw.dtype).max if integer else 1
    after = np.asarray(raw, dtype=float) / scale_a
    planes_a = after[None] if after.ndim == 2 else after
    if plan.top_down:
        planes_a = planes_a[:, ::-1]
    lifted = 0
    for star in plan.stars:
        for index, (plane_a, floor) in enumerate(zip(planes_a, star.floors)):
            a = plane_a[star.window]
            if star.blend is not None:
                keep, sources = star.blend
                a[...] = keep * sources[index] + (1 - keep) * a
            values = a[star.disk]
            low = (values < floor) & np.isfinite(floor)
            lifted += int(low.sum())
            values[low] = floor[low]
            a[star.disk] = values
    data = after * scale_a
    if integer:
        info = np.iinfo(raw.dtype)
        data = np.clip(np.rint(data), info.min, info.max)
    fits.writeto(candidate, data.astype(raw.dtype), header, overwrite=True)
    return dict(star_count=len(plan.stars), saturated_count=plan.saturated_count,
                lifted_pixels=lifted,
                lifted_fraction=lifted / after.size if after.size else 0.0)


def image_maximum(path: Path | str) -> float:
    """Maximum fini de tous les canaux, base de la normalisation des pas de rl."""
    with fits.open(path, memmap=False) as hdul:
        data = np.asarray(hdul[0].data, dtype=float)
    finite = data[np.isfinite(data)]
    if not finite.size or finite.max() <= 0:
        raise ValueError(f"Image sans maximum positif fini : {path}")
    return float(finite.max())


def sharpening_gain(comparison: JSONReport) -> float | None:
    """Gain FWHM le plus faible des deux mesures d'acceptation (moyenne, médiane appariée).

    Returns
    -------
    float or None
        ``min(1 − FWHM moyenne après/avant, 1 − médiane des rapports)``, en
        fraction ; None si l'appariement n'est pas validé.
    """
    if comparison.get("status") != "validated":
        return None
    mean = 1 - comparison["after_fwhm_px"]["mean"] / comparison["before_fwhm_px"]["mean"]
    return float(min(mean, 1 - comparison["paired_ratio"]["median"]))


def next_adaptive_step(step: float, gain: float | None, min_gain: float, max_step: float) -> float:
    """Pas suivant de la montée : saut proportionnel au gain manquant.

    Suppose le gain FWHM proportionnel au pas normalisé : le facteur
    ``ADAPTIVE_TARGET_GAIN × min_gain / gain`` vise le double du gain minimal,
    borné par ADAPTIVE_JUMP_RANGE. Gain nul ou négatif : saut maximal ; gain
    inconnu (appariement non validé) : saut minimal, prudent.

    Parameters
    ----------
    step : float
        Pas normalisé sans artefact qui vient d'être essayé.
    gain : float or None
        Gain mesuré à ce pas (:func:`sharpening_gain`).
    min_gain : float
        Gain FWHM minimal d'acceptation (fraction).
    max_step : float
        Pas normalisé maximal ; le résultat ne le dépasse pas.

    Examples
    --------
    >>> round(next_adaptive_step(.0001, .001, .02, .05), 6)  # gain de l'ordre du bruit
    0.0016
    >>> round(next_adaptive_step(.0016, .013, .02, .05), 6)  # ×3,08 pour viser 4 %
    0.004923
    """
    low, high = ADAPTIVE_JUMP_RANGE
    if gain is None:
        factor = low
    elif gain <= 0:
        factor = high
    else:
        factor = float(np.clip(ADAPTIVE_TARGET_GAIN * min_gain / gain, low, high))
    return min(step * factor, max_step)


def trial_label(prefix: str, alpha: float, step: float) -> str:
    """Nom de fichier sans point : Siril lirait un point comme une extension."""
    return f"{prefix}_a{alpha:g}_step_{step * 1e4:.2f}".replace('.', 'p')


def moffat_profile(radius: np.ndarray, amplitude: float, alpha: float, beta: float) -> np.ndarray:
    """Profil de Moffat A·(1 + (r/α)²)^-β ; r et α en pixels."""
    return amplitude * (1 + (np.asarray(radius, dtype=float) / alpha) ** 2) ** -beta


def empirical_psf(
    image: Path | str, stars: Sequence[StarMeasurement], layer: int, size: int,
) -> tuple[np.ndarray, JSONReport]:
    """PSF des étoiles choisies : cœur empirique et ailes de Moffat ajustées.

    Toutes les distances sont en multiples de la FWHM médiane des étoiles
    (adaptées à la focale et à l'ouverture). Chaque vignette est lue dans
    l'orientation de Siril (image_plane, origine en bas, centres de pixels à
    .5), privée du fond (médiane de l'anneau PSF_SKY_FWHM autour du centre
    mesuré), recentrée au sous-pixel (spline cubique) et normalisée par son
    flux dans 2 FWHM. La pile est la médiane des vignettes, robuste aux
    voisines.

    - Cœur (jusqu'à PSF_CORE_FWHM[0]) : pile empirique, qui garde forme,
      ellipticité et orientation réelles (#57).
    - Ailes (au-delà de PSF_CORE_FWHM[1]) : Moffat elliptique (ellipse des
      moments du cœur), ajustée pixel par pixel en erreur relative sur la pile
      jusqu'à PSF_WING_FIT_FWHM. Une PSF coupée avant la fin des
      ailes ramène dans le cœur le flux des ailes intérieures seulement : les
      ailes extérieures restent et forment un anneau.
      Une vignette empirique aussi grande capterait le fond et les voisines.
    - Raccord cosinus entre les deux, puis apodisation des PSF_EDGE_TAPER
      derniers du demi-côté ; bornée à 0, somme 1.

    La PSF, de côté ``size`` impair (psf_kernel_size), est écrite sans
    ROWORDER, donc lue par Siril dans la même orientation.

    Raises
    ------
    InsufficientPSFStars
        Moins de MIN_EMPIRICAL_PSF_STARS vignettes exploitables.
    ValueError
        FWHM médiane invalide ou ajustement des ailes impossible.
    """
    from scipy.optimize import curve_fit

    widths = [float(star["fwhm"]) for star in stars]
    fwhm = float(np.median(widths)) if widths else float("nan")
    if not np.isfinite(fwhm) or fwhm <= 0:
        raise ValueError(f"FWHM médiane invalide pour la PSF : {fwhm}")
    plane = image_plane(image, layer)
    half = size // 2
    outer = max(half, int(np.ceil(PSF_SKY_FWHM[1] * fwhm)))
    pad = outer + 3
    height, width = plane.shape
    grid_y, grid_x = np.indices((2 * pad + 1, 2 * pad + 1)) - pad
    stack_y, stack_x = np.indices((2 * outer + 1, 2 * outer + 1)) - outer
    stack_r = np.hypot(stack_x, stack_y)
    stamps = []
    for star in stars:
        x, y = star["x"] - .5, star["y"] - .5
        cx, cy = int(round(x)), int(round(y))
        if not (pad <= cx < width - pad and pad <= cy < height - pad):
            continue
        window = plane[cy - pad:cy + pad + 1, cx - pad:cx + pad + 1]
        distance = np.hypot(grid_x - (x - cx), grid_y - (y - cy))
        sky = (distance >= PSF_SKY_FWHM[0] * fwhm) & (distance < PSF_SKY_FWHM[1] * fwhm)
        centred = subpixel_shift(window - np.median(window[sky]), (cy - y, cx - x),
                                 order=3, mode="nearest")
        stamp = centred[pad - outer:pad + outer + 1, pad - outer:pad + outer + 1]
        flux = float(stamp[stack_r <= 2 * fwhm].sum())
        if np.isfinite(flux) and flux > 0 and np.isfinite(stamp).all():
            stamps.append(stamp / flux)
    if len(stamps) < MIN_EMPIRICAL_PSF_STARS:
        raise InsufficientPSFStars(
            f"PSF empirique : seulement {len(stamps)} vignettes exploitables ; "
            f"minimum {MIN_EMPIRICAL_PSF_STARS}"
        )
    stack = np.median(stamps, axis=0)
    # Ellipse du cœur (moments d'ordre 2 dans PSF_CORE_FWHM[1]) : les ailes
    # suivent le même allongement, sinon des ailes rondes diluent l'ellipticité.
    core_zone = np.clip(np.where(stack_r <= PSF_CORE_FWHM[1] * fwhm, stack, 0), 0, None)
    covariance = np.array([
        [(core_zone * stack_x ** 2).sum(), (core_zone * stack_x * stack_y).sum()],
        [(core_zone * stack_x * stack_y).sum(), (core_zone * stack_y ** 2).sum()],
    ]) / max(core_zone.sum(), 1e-12)
    eigenvalues, eigenvectors = np.linalg.eigh(covariance)
    if not np.all(np.isfinite(eigenvalues)) or eigenvalues.min() <= 0:
        raise ValueError("Cœur de PSF sans ellipse mesurable")
    axes = np.sqrt(eigenvalues / np.sqrt(eigenvalues.prod()))   # aire conservée

    def elliptical_radius(x: np.ndarray, y: np.ndarray) -> np.ndarray:
        """Rayon dans le repère de l'ellipse du cœur, en pixels d'aire égale."""
        u = x * eigenvectors[0, 0] + y * eigenvectors[1, 0]
        v = x * eigenvectors[0, 1] + y * eigenvectors[1, 1]
        return np.hypot(u / axes[0], v / axes[1])

    # Ajustement pixel par pixel. Erreur de chaque pixel : PSF_FIT_RELATIVE_ERROR
    # de sa valeur, combinée au bruit de la pile (MAD de son anneau de fond).
    # En erreur absolue seule, le cœur impose sa forme et les ailes sont mal
    # estimées ; en erreur relative seule, les pixels de ciel proches de zéro
    # dominent et rabattent les ailes (β à la borne, PSF trop large).
    radius = elliptical_radius(stack_x, stack_y)
    fit = radius < PSF_WING_FIT_FWHM * fwhm
    values = stack[fit]
    sky = (stack_r >= PSF_SKY_FWHM[0] * fwhm) & (stack_r < PSF_SKY_FWHM[1] * fwhm)
    noise = 1.4826 * float(np.median(np.abs(stack[sky] - np.median(stack[sky]))))
    noise = max(noise, 1e-6 * float(values.max()), 1e-12)
    alpha0 = fwhm / (2 * np.sqrt(2 ** (1 / 2.5) - 1))
    try:
        (amplitude, alpha, beta), _ = curve_fit(
            moffat_profile, radius[fit], values, p0=(float(values.max()), alpha0, 2.5),
            sigma=np.hypot(PSF_FIT_RELATIVE_ERROR * values, noise),
            bounds=((0, .1, PSF_MOFFAT_BETA[0]), (np.inf, 10 * fwhm + 1, PSF_MOFFAT_BETA[1])),
            maxfev=10000,
        )
    except (RuntimeError, ValueError) as error:
        raise ValueError(f"Ajustement Moffat des ailes de la PSF impossible : {error}") from error
    yy, xx = np.indices((size, size)) - half
    rr = np.hypot(xx, yy)
    core = stack[outer - half:outer + half + 1, outer - half:outer + half + 1]
    inner, junction = (f * fwhm for f in PSF_CORE_FWHM)
    weight = np.where(rr <= inner, 1., np.where(
        rr >= junction, 0., .5 * (1 + np.cos(np.pi * (rr - inner) / (junction - inner)))))
    wings = moffat_profile(elliptical_radius(xx, yy), amplitude, alpha, beta)
    kernel = weight * core + (1 - weight) * wings
    edge = PSF_EDGE_TAPER * half
    kernel *= np.where(rr <= edge, 1., np.where(
        rr >= half, 0., .5 * (1 + np.cos(np.pi * (rr - edge) / max(half - edge, 1e-9)))))
    kernel = np.clip(kernel, 0, None)
    if not np.isfinite(kernel).all() or kernel.sum() <= 0:
        raise ValueError("PSF empirique vide ou non finie")
    kernel /= kernel.sum()
    moments = np.array([[(kernel * xx * xx).sum(), (kernel * xx * yy).sum()],
                        [(kernel * xx * yy).sum(), (kernel * yy * yy).sum()]])
    low, high = np.linalg.eigvalsh(moments)
    return kernel.astype(np.float32), dict(
        method="empirical_core_moffat_wings", star_count=len(stamps), size=size,
        median_fwhm_px=fwhm, moffat_alpha_px=float(alpha), moffat_beta=float(beta),
        moment_roundness=float(np.sqrt(low / high)) if high > 0 else None,
    )


def psf_amplitude_window(
    stars: Sequence[StarMeasurement], quantile: float, layer: int,
) -> JSONReport:
    """Fenêtre d'amplitude relative à la distribution des étoiles mesurées.

    Le minimum est le quantile ``quantile`` des amplitudes finies et positives
    du canal ``layer`` qui ne dépassent pas PSF_MAX_AMPLITUDE ; le maximum vaut
    PSF_MAX_AMPLITUDE. Les amplitudes sont en fraction de la pleine échelle de
    l'image linéaire : une fenêtre fixe exclurait toutes les étoiles d'un champ
    peu lumineux. Lève InsufficientPSFStars
    sans étoile exploitable.
    """
    amplitudes = np.array([
        star['amplitude'] for star in stars
        if star['layer'] == layer and np.isfinite(star['amplitude'])
        and 0 < star['amplitude'] <= PSF_MAX_AMPLITUDE
    ])
    if not amplitudes.size:
        raise InsufficientPSFStars(
            f"PSF : aucune étoile d'amplitude dans ]0, {PSF_MAX_AMPLITUDE}] sur le canal {layer}"
        )
    return dict(
        method='quantile', quantile=quantile, star_count=int(amplitudes.size),
        min_amplitude=float(np.quantile(amplitudes, quantile)),
        max_amplitude=PSF_MAX_AMPLITUDE,
    )


def read_star_catalog(
    path: Path | str, profile: str = "Gaussian", keep_saturated: bool = False,
) -> tuple[list[StarMeasurement], list[JSONReport]]:
    """Lit le TSV findstar Siril 1.4, avec unités explicites en pixels.

    Les étoiles saturées sont rejetées, sauf avec ``keep_saturated`` : leur
    position et leur FWHM servent alors à la correction du halo sombre, pas
    aux mesures de gain.
    """
    lines = Path(path).read_text(encoding="utf-8").splitlines()
    header_index = next(
        (i for i, line in enumerate(lines) if line.startswith("# star#\t")), None
    )
    if header_index is None:
        raise ValueError(f"En-tête findstar Siril absent : {path}")
    reader = csv.DictReader(
        [lines[header_index].lstrip("# "), *lines[header_index + 1 :]], delimiter="\t"
    )
    required = {
        "star#",
        "layer",
        "X",
        "Y",
        "FWHMx [px]",
        "FWHMy [px]",
        "Sat",
        "Profile",
    }
    if not required.issubset(reader.fieldnames or []):
        raise ValueError(f"Colonnes FWHM en pixels ou identité manquantes : {path}")
    stars, rejected = [], []
    ids = set()
    for row in reader:
        identifier = int(row["star#"])
        if identifier in ids:
            raise ValueError(
                f"Identifiant stellaire dupliqué : {identifier} dans {path}"
            )
        ids.add(identifier)
        x, y, fx, fy = (float(row[k]) for k in ("X", "Y", "FWHMx [px]", "FWHMy [px]"))
        reason = None
        if not all(np.isfinite([x, y, fx, fy])) or min(fx, fy) <= 0:
            reason = "invalid_measurement"
        elif int(row["Sat"]) != 0 and not keep_saturated:
            reason = "saturated"
        elif row["Profile"].strip() != profile:
            reason = "unexpected_profile"
        elif profile == "Moffat" and (
            not np.isfinite(float(row.get("beta", "nan"))) or float(row["beta"]) <= 1
        ):
            reason = "invalid_moffat_beta"
        if reason:
            rejected.append({"id": identifier, "reason": reason})
            continue
        stars.append(
            dict(
                id=identifier,
                saturated=int(row["Sat"]) != 0,
                layer=int(row["layer"]),
                x=x,
                y=y,
                fwhm_x=fx,
                fwhm_y=fy,
                fwhm=float(np.sqrt(fx * fy)),
                amplitude=float(row.get("A", "nan")),
                beta=float(row.get("beta", "nan")),
            )
        )
    return stars, rejected


def compare_star_catalogs(
    before_path: Path | str,
    after_path: Path | str,
    radius: float,
    min_stars: int,
    min_fraction: float,
    layer: int,
    *,
    reference_images: tuple[Path | str, Path | str] | None = None,
    quality_mode: str = 'reliable',
) -> JSONReport:
    """Délègue la comparaison et les mesures locales aux processeurs récursifs.

    Les critères et le format scientifique sont conservés ; processing décrit
    la durée de comparaison et celle de la mesure aux positions initiales.
    """
    from lib.quality_processors import QualityContext
    from lib.quality_star_processors import StarComparisonProcessor

    source, candidate = reference_images or (Path(before_path), Path(after_path))
    context = QualityContext.for_catalogs(source, candidate)
    return StarComparisonProcessor(
        context, Path(before_path), Path(after_path), radius, min_stars, min_fraction,
        layer, reference_images=reference_images is not None, quality_mode=quality_mode,
    ).post_process(Path(candidate), None)


def save_psf_preview(psf_path: Path | str, png_path: Path | str) -> None:
    """Écrit un aperçu PNG linéaire et racine carrée d’une PSF FITS positive.

    Raises:
        ValueError: Si le noyau n’est pas carré, fini et non négatif."""
    data = np.asarray(fits.getdata(psf_path), dtype=float)
    if (
        data.ndim != 2
        or data.shape[0] != data.shape[1]
        or not np.isfinite(data).all()
        or data.max() <= 0
        or data.min() < 0
    ):
        raise ValueError("PSF FITS invalide : noyau carré, fini et positif attendu")
    normalized = data / data.max()
    preview = Image.new("RGB", (512, 282), "black")
    draw = ImageDraw.Draw(preview)
    for index, (values, label) in enumerate(
        ((normalized, "PSF linear"), (np.sqrt(normalized), "PSF sqrt (wings)"))
    ):
        tile = Image.fromarray((values * 255).astype("uint8")).resize(
            (256, 256), Image.Resampling.NEAREST
        )
        preview.paste(tile, (index * 256, 26))
        draw.text((index * 256 + 8, 8), label, fill="white")
    preview.save(png_path)


def _quote(path: Path | str) -> str:
    """Protège un chemin Siril et refuse guillemets, retours ligne et octets NUL."""
    value = str(path)
    if any(c in value for c in ('"', "\n", "\r", "\x00")):
        raise ValueError("Chemin incompatible avec un script Siril")
    return f'"{value}"'


class _DeconvolutionExecution:
    """État indépendant d’une exécution Siril, sans configuration globale mutable."""

    # Demi-côté automatique de la PSF des étoiles, en FWHM (psf_kernel_size).
    psf_half_width_fwhm = PSF_HALF_WIDTH_FWHM

    def __init__(
        self, input_path: Path | str, output_path: Path | str,
        args: argparse.Namespace | None,
    ) -> None:
        """Valide les options et initialise les chemins et l’audit de cet appel.

        Parameters
        ----------
        input_path : Path or str
            Image FITS source, conservée intacte.
        output_path : Path or str
            Rapport JSON de cet appel.
        args : argparse.Namespace or None
            Valeurs déjà résolues par le processeur appelant.
        """
        self.args = deepcopy(args)
        self.input_path = input_path
        self.output_path = output_path
        # Référence de qualité de la dernière source évaluée (_quality_args).
        self._reference_cache: dict[Path, tuple[tuple[int, int], QualityReference]] = {}
        # Plans de relèvement du halo sombre, par source, catalogue et orientation.
        self._dering_plans = BoundedCache(DERING_PLAN_CACHE_SIZE)

        self.iterations = self._option("iterations", 10)
        self.size = self._option("psf_size", "auto")
        self.dering = self._option("dering", True)
        self.psf_method = self._option("psf_method", "blind")
        self.adaptive = self._option("adaptive", True)
        alphas = self._option("alpha", list(DEFAULT_ALPHAS))
        # Une ancienne configuration mémorise une seule valeur.
        alphas = list(alphas) if isinstance(alphas, (list, tuple)) else [alphas]
        if (self.psf_method not in ("blind", "stars") or not alphas or any(
                isinstance(a, bool) or not isinstance(a, (int, float))
                or not np.isfinite(a) or a <= 0 for a in alphas)):
            raise ValueError("Méthode PSF ou alpha invalide")
        self.alphas = [float(a) for a in alphas]
        self.radius = self._option("match_radius", 1.0)
        self.minimum = self._option("min_stars", 10)
        self.fraction = self._option("min_match_fraction", 0.7)
        self.step = self._option("step", 0.0003)
        self.max_step = self._option("max_step", 0.05)
        self.fine_quantile = self._option("fine_quantile", 0.35)
        self.roundness = self._option("psf_roundness", 0.8)
        self.amplitude_quantile = self._option("psf_amplitude_quantile", 0.75)
        self.quality_settings = dict(
            min_gain=self._option("min_gain", 0.02),
            max_noise=self._option("max_noise", 1.15),
            max_rings=self._option("max_rings", 0.1),
            max_stellar_ghost=self._option("max_stellar_ghost", 0.02),
            min_stellar_peak_ratio=self._option("min_stellar_peak_ratio", 1.0),
        )
        if not isinstance(self.iterations, int) or not 1 <= self.iterations <= 1000:
            raise ValueError("deconvolution-iterations doit être entre 1 et 1000")
        if self.size != "auto" and (
                isinstance(self.size, bool) or not isinstance(self.size, int)
                or not 3 <= self.size <= 255 or self.size % 2 != 1):
            raise ValueError("deconvolution-psf-size doit valoir auto ou être impair, entre 3 et 255")
        if not isinstance(self.dering, bool):
            raise ValueError("deconvolution-dering doit être un booléen")
        values = [
            self.radius,
            self.fraction,
            self.step,
            self.max_step,
            self.fine_quantile,
            self.roundness,
            self.amplitude_quantile,
            *self.quality_settings.values(),
        ]
        if (
            not all(np.isfinite(values))
            or self.radius <= 0
            or self.minimum < 3
            or not 0 < self.fraction <= 1
            or not 0 < self.step <= 0.01
            or not ADAPTIVE_MIN_STEP <= self.max_step <= 0.1
            or not 0 < self.fine_quantile <= 1
            or not 0 < self.roundness <= 0.95
            or not 0 <= self.amplitude_quantile < 1
            or not 0 < self.quality_settings["min_gain"] < 1
            or self.quality_settings["max_noise"] < 1
            or not 0 <= self.quality_settings["max_rings"] <= 1
            or not 0 < self.quality_settings["max_stellar_ghost"] <= 1
            or not 0 < self.quality_settings["min_stellar_peak_ratio"] <= 2
        ):
            raise ValueError(
                "Paramètres de sélection, de comparaison ou de recherche du pas invalides"
            )
        self.input_path = Path(self.input_path).resolve()
        self.output_path = Path(self.output_path).resolve()
        with fits.open(self.input_path, memmap=False) as hdul:
            self.shape = hdul[0].shape
            if len(self.shape) not in (2, 3) or (len(self.shape) == 3 and self.shape[0] != 3):
                raise ValueError("Image FITS mono ou RGB requise")
            if len(self.shape) == 2 and hdul[0].header.get("BAYERPAT", "").strip():
                raise ValueError("Déconvolution : dématricer le FITS CFA au préalable")
        self.layer = self._option("layer", None)
        self.layer = (1 if len(self.shape) == 3 else 0) if self.layer is None else self.layer
        if self.layer not in ([0, 1, 2] if len(self.shape) == 3 else [0]):
            raise ValueError("Canal de mesure incompatible avec cette image")
        self.tag = treatment_file_prefix(self.output_path)
        default_image = (
            f"{self.output_path.stem}.fits" if self.tag else f"{self.input_path.stem}_deconvolved.fits"
        )
        self.destination = Path(
            self._option("output", None) or self.output_path.parent / default_image
        ).resolve()
        if self.destination in (self.input_path, self.output_path) or (
            self.destination.suffix.lower() not in (".fit", ".fits", ".fts")
        ):
            raise ValueError("Choisir une sortie FITS différente de l’entrée et du rapport")
        _quote(self.input_path)
        self.output_path.parent.mkdir(parents=True, exist_ok=True)
        self.work = reset_restoration_work_dir(
            self.output_path, self.input_path,
            prepared_directory=getattr(self.args, "_restoration_work_dir", None),
        )
        self.runner = Siril(
            siril_path=getattr(self.args, "siril_path", None),
            siril_mode=getattr(self.args, "siril_mode", None),
        )
        # Détections répétées d'une recherche : une seule session Siril pour
        # l'exécution, fermée à la fin de execute (lancement ≈ 1 s par session).
        import lib.siril as siril_module

        self.detection_runner = (siril_module.PersistentSirilRunner(self.runner, f"{self.tag}siril_session")
                                 if isinstance(self.runner, siril_module.Siril) else self.runner)
        self.snapshot = self.work / f"{self.tag}original.fits"
        copyfile(self.input_path, self.snapshot)
        self.result: JSONReport = dict(
            image_path=str(self.input_path),
            original_image_path=str(self.snapshot),
            report_saved_to=str(self.output_path),
            method="Richardson-Lucy gradient descent",
            iterations=self.iterations,
            psf_size=self.size,
            psf_method=self.psf_method,
            regularization="TV",
            alphas=self.alphas,
            adaptive=self.adaptive,
            status="evaluating",
            attempts=[],
            psf_selections=[],
            scripts=[],
            layer=self.layer,
        )

    def _option(self, name: str, default: ConfigValue) -> ConfigValue:
        """Lit une option de déconvolution, avec repli sur son défaut local."""
        return getattr(self.args, f"deconvolution_{name}", default)

    def _save_report(self, final: bool = False) -> None:
        """Écrit l’audit JSON, seulement en fin d’exécution (``final``).

        Les appels intermédiaires ne font rien : réécrire après chaque essai
        un audit qui grossit jusqu’à des dizaines de Mo coûtait environ 10 %
        d’une recherche Richardson-Lucy. Un arrêt brutal perd donc l’audit en
        cours (choix assumé) ; un refus ou une erreur levée l’écrit encore.
        """
        if not final:
            return
        self.output_path.write_text(
            json.dumps(self.result, indent=2, ensure_ascii=False), encoding="utf-8"
        )

    def _kernel_size(self, catalog: Path | str) -> int:
        """Taille de la PSF aveugle : option fixe, sinon 2 FWHM médianes du catalogue."""
        if self.size != "auto":
            return self.size
        stars, _ = read_star_catalog(catalog)
        widths = [star["fwhm"] for star in stars if star["layer"] == self.layer]
        if not widths:
            raise InsufficientPSFStars(f"Aucune FWHM mesurée pour dimensionner la PSF : {catalog}")
        return psf_kernel_size(float(np.median(widths)), PSF_HALF_WIDTH_FWHM)

    def _run_siril(self, name: str, lines: Sequence[str]) -> None:
        """Exécute un script Siril et cumule sa durée murale dans l'audit.

        RuntimeError signale un échec ; le temps passé reste compté et journalisé.
        """
        name = f"{self.tag}{name}"
        operations = [command('cd', self.work), command('set32bits'),
                      *(SirilCommand.from_text(line) for line in lines), command('close')]
        self.result["scripts"].append(
            dict(
                command_path=str(self.work / f"{name}.commands.json"),
                log_path=str(self.work / f"{name}.log"),
            )
        )
        self._save_report()
        with log_duration(
            f"Déconvolution Siril — {name}",
            self.result.setdefault("timings", {}), "siril_seconds",
        ):
            if not self.runner.run_commands(operations, str(self.work), name=f"{name}"):
                raise RuntimeError(f"Échec Siril ; consulter {self.work / f'{name}.log'}")

    def _detect(
        self,
        source: Path | str,
        label: str,
        profile: str = "Gaussian",
        psf_roundness: bool = False,
        *, catalog_path: Path | None = None,
    ) -> Path:
        """Délègue la détection au processeur Siril, avec audit et durée propres.

        Le profil Gaussian/Moffat et les paramètres PSF restent ceux demandés
        par ce moteur ; le catalogue n'est pas recalculé par un autre contrôle.
        Siril n'écrit aucun TSV quand findstar ne retient aucune étoile : ce cas
        lève InsufficientPSFStars, que la recherche adaptative traite en
        élargissant la zone, au lieu d'une erreur de fichier absent.
        """
        catalog = catalog_path or self.work / f"{self.tag}{label}_stars.tsv"
        settings = f"setfindstar -{profile.lower()}"
        if psf_roundness:
            # Sans fenêtre d'amplitude : elle est relative et calculée ensuite
            # sur ce catalogue (psf_amplitude_window).
            settings += f" -roundness={self.roundness}"
        from lib.quality_processors import QualityContext
        from lib.quality_star_processors import SirilStarDetectionProcessor

        # Siril n'écrit pas le TSV quand findstar ne retient aucune étoile :
        # un fichier antérieur de même nom ne doit pas passer pour ce résultat.
        catalog.unlink(missing_ok=True)
        context = QualityContext.for_catalogs(source)
        detection = SirilStarDetectionProcessor(
            context, [(Path(source), catalog)], self.work, self.layer,
            runner=self.detection_runner, name=f"{self.tag}{label}",
            findstar_settings=settings.removeprefix('setfindstar '),
        )
        self.result['scripts'].append(dict(
            command_path=str(self.work / (Path(detection.command_name).stem + ".commands.json")),
            log_path=str(self.work / Path(detection.command_name).with_suffix('.log')),
        ))
        self._save_report()
        try:
            detection.post_process(Path(source), None, self.args)
        finally:
            if detection.last_processing is not None:
                self.result.setdefault('star_detection_processing', []).append(detection.last_processing)
                timings = self.result.setdefault('timings', {})
                timings['siril_seconds'] = timings.get('siril_seconds', 0) + detection.last_processing['duration_seconds']
                self._save_report()
        if not catalog.is_file():
            raise InsufficientPSFStars(
                f"findstar n'a retenu aucune étoile ({settings.removeprefix('setfindstar ')}) ; "
                f"catalogue non écrit : {catalog}"
            )
        return catalog

    def _build_psf(
        self,
        source: Path | str,
        catalog: Path | str,
        label: str,
        profile: str,
    ) -> Path:
        """Sélectionne des étoiles isolées et écrit une PSF FITS avec son aperçu PNG.

        La PSF est empirique (empirical_psf) : médiane des étoiles choisies dans
        l'image traitée ; la planche reste l'audit visuel de la sélection.
        La fenêtre d'amplitude est relative au catalogue (psf_amplitude_window,
        quantile --deconvolution-psf-amplitude-quantile) ; elle est publiée
        dans l'audit de sélection.
        """
        stars, rejected = read_star_catalog(catalog, profile=profile)
        sheet = self.work / f"{self.tag}{label}_selected_stars.fits"
        window = psf_amplitude_window(stars, self.amplitude_quantile, self.layer)
        logging.info(
            "PSF %s : fenêtre d'amplitude [%.5f ; %.2f] (quantile %.2f de %d étoiles)",
            label, window['min_amplitude'], window['max_amplitude'],
            self.amplitude_quantile, window['star_count'],
        )
        try:
            selection = select_psf_stars(
                stars,
                source,
                sheet,
                quantile=self.fine_quantile,
                roundness=self.roundness,
                min_amplitude=window['min_amplitude'],
                max_amplitude=window['max_amplitude'],
                layer=self.layer,
            )
        except ValueError:
            stamp_audit = sheet.with_suffix(".json")
            if stamp_audit.exists():
                self.result["psf_selections"].append(
                    dict(
                        profile=profile,
                        catalog_path=str(catalog),
                        stamp_audit_path=str(stamp_audit),
                        amplitude_window=window,
                        status="insufficient_clean_stars",
                    )
                )
                self._save_report()
            raise
        selection.update(profile=profile, catalog_path=str(catalog), rejected=rejected,
                         amplitude_window=window)
        self.result["psf_selections"].append(selection)
        selection_path = self.work / f"{self.tag}{label}_selection.json"
        selection_path.write_text(json.dumps(selection, indent=2), encoding="utf-8")
        psf = self.work / f"{self.tag}{label}_psf.fits"
        size = (self.size if self.size != "auto" else psf_kernel_size(
            float(np.median([star["fwhm"] for star in selection["stars"]])),
            self.psf_half_width_fwhm))
        kernel, construction = empirical_psf(source, selection["stars"], self.layer, size)
        kernel = pad_psf(kernel)
        construction["file_size_px"] = int(kernel.shape[0])
        if kernel.shape[0] != size:
            logging.info("PSF %s : %d px complétée de zéros à %d px (rl de Siril 1.4.6 "
                         "duplique les étoiles avec une PSF plus petite)",
                         label, size, kernel.shape[0])
        fits.writeto(psf, kernel, overwrite=True)
        selection["psf_construction"] = construction
        logging.info(
            "PSF %s empirique : %d étoiles, %d px, ailes Moffat α %.2f px β %.2f, "
            "rondeur par moments %.3f",
            label, construction["star_count"], size,
            construction.get("moffat_alpha_px", float("nan")),
            construction.get("moffat_beta", float("nan")),
            construction["moment_roundness"] or float("nan"),
        )
        preview = psf.with_suffix(".png")
        save_psf_preview(psf, preview)
        kernel = fits.getdata(psf)
        # Contrôle géométrique du coeur, indépendant de la dimension du fichier PSF.
        measured_width = float(
            2 * np.sqrt(np.count_nonzero(kernel >= kernel.max() / 2) / np.pi)
        )
        selected_width = float(np.median([star["fwhm"] for star in selection["stars"]]))
        selection.update(
            psf_path=str(psf),
            psf_preview_path=str(preview),
            kernel_fwhm_equivalent_px=measured_width,
            selected_median_fwhm_px=selected_width,
        )
        selection_path.write_text(json.dumps(selection, indent=2), encoding="utf-8")
        self._save_report()
        if measured_width > 1.5 * selected_width:
            raise ValueError(
                "PSF générée trop large par rapport aux étoiles sélectionnées"
            )
        return psf

    def _record_failure(
        self, label: str, error: ValueError | RuntimeError, candidate: bool = False,
    ) -> JSONReport:
        """Audite un échec local sans empêcher les autres essais de restauration.

        ``candidate`` signale l'échec de l'évaluation d'un essai. Un candidat
        sur lequel findstar ne retient plus aucune étoile
        (InsufficientPSFStars levée par sa détection) compte comme artefact,
        comme insufficient_matches : la montée du pas s'arrête et une zone de
        contrôle n'est pas jugée conforme. Les autres erreurs restent techniques.
        """
        attempt = dict(
            number=len(self.result["attempts"]) + 1,
            label=label,
            status="failed",
            error=str(error),
            quality=dict(accepted=False,
                         artifact_failure=candidate and isinstance(error, InsufficientPSFStars),
                         reasons=[str(error)]),
        )
        self.result["attempts"].append(attempt)
        self._save_report()
        logging.warning(
            "Déconvolution essai %d (%s) échoué : %s",
            attempt["number"], label, error,
        )
        return attempt

    def _trial(
        self,
        source: Path | str,
        before_catalog: Path | str,
        psf: Path | str,
        step_value: float,
        alpha: float,
        label: str,
    ) -> JSONReport:
        """Numérote l’essai et conserve ses erreurs comme diagnostics locaux."""
        logging.info(
            "Déconvolution essai %d (%s), pas %.7f, alpha %g",
            len(self.result["attempts"]) + 1, label, step_value, alpha,
        )
        try:
            return self._evaluate_trial(source, before_catalog, psf, step_value, alpha, label)
        except (ValueError, RuntimeError) as error:
            return self._record_failure(label, error, candidate=True)

    def _evaluate_trial(
        self,
        source: Path | str,
        before_catalog: Path | str,
        psf: Path | str,
        step_value: float,
        alpha: float,
        label: str,
    ) -> JSONReport:
        """Exécute un essai Siril puis le mesure (_assess_candidate).

        step_value est un pas normalisé : Siril reçoit step_value / maximum de
        ``source`` (image_maximum). Les cumuls en secondes sont conservés dans
        le rapport de recherche.
        """
        maximum = image_maximum(source)
        gdstep = step_value / maximum
        candidate = self.work / f"{self.tag}{label}.fits"
        self._run_siril(
            label,
            [
                f"load {_quote(source)}",
                f'rl "-loadpsf={psf}" -iters={self.iterations} '
                f'-gdstep={gdstep:.10f} -tv -alpha={alpha:g}',
                f"save {candidate.name}",
                "close",
            ],
        )
        return self._assess_candidate(
            source, before_catalog, candidate, label, f"pas {step_value:.7f}",
            dict(psf_path=str(psf), step=step_value, siril_gdstep=gdstep,
                 image_maximum=maximum, alpha=alpha),
        )

    def _dering(self, source: Path | str, before_catalog: Path | str,
                candidate: Path) -> JSONReport:
        """Relève le halo sombre du candidat avec le plan de sa source.

        Le plan (dering_plan) ne dépend que de la source, de son catalogue
        et de l'orientation : tous les essais d'une recherche le partagent ;
        une source ou un catalogue réécrit change de clé (file_key).
        """
        top_down = fits.getheader(candidate).get('ROWORDER', 'BOTTOM-UP') == 'TOP-DOWN'

        def build() -> DeringPlan:
            stars, _ = read_star_catalog(before_catalog, keep_saturated=True)
            return dering_plan(source, stars, top_down)

        plan = self._dering_plans.get(
            (file_key(source), file_key(before_catalog), top_down), build)
        return apply_dering(plan, candidate)

    def _quality_args(self, source: Path | str) -> argparse.Namespace | None:
        """Options de qualité portant la référence préparée de cette source.

        Les masques, cartes de fond et tuiles ne dépendent que de l'image
        avant : tous les essais d'une même source (pas, itérations, alpha)
        partagent une seule préparation. Une référence est gardée par chemin,
        au plus QUALITY_REFERENCE_CACHE_SIZE (zone centrale et zone brillante
        alternent à chaque pas) ; date et taille du fichier invalident la
        référence d'une source réécrite. Le mode legacy, sans
        référence, et une référence d'étape déjà fournie sont laissés tels quels.

        La copie de travail ``snapshot``, octet pour octet celle de l'entrée,
        reprend la référence d'étape sous son propre chemin (tableaux
        partagés) : sans cela, l'essai simple et les essais plein champ
        reconstruisaient 40 s à 3 min de masques par image (test_all du
        2026-12-07 : une à trois reconstructions par image).
        """
        if self.args is None or getattr(self.args, 'quality_mode', 'reliable') == 'legacy':
            return self.args
        path = Path(source).resolve()
        staged = getattr(self.args, '_quality_reference', None)
        if staged is not None and staged.path == path:
            return self.args
        snapshot = getattr(self, 'snapshot', None)
        if (staged is not None and snapshot is not None
                and path == Path(snapshot).resolve() and staged.path == self.input_path):
            if getattr(self, '_snapshot_reference', None) is None:
                self._snapshot_reference = staged.aliased(path)
            args = copy(self.args)
            args._quality_reference = self._snapshot_reference
            return args
        stat = path.stat()
        key = (stat.st_mtime_ns, stat.st_size)
        cached = self._reference_cache.pop(path, None)
        if cached is None or cached[0] != key:
            cached = None  # libère l'ancienne avant d'en charger une autre
            while len(self._reference_cache) >= QUALITY_REFERENCE_CACHE_SIZE:
                self._reference_cache.pop(next(iter(self._reference_cache)))
            cached = (key, QualityReference(path, self.args))
        self._reference_cache[path] = cached  # la plus récente en dernier
        args = copy(self.args)
        args._quality_reference = cached[1]
        return args

    def _assess_candidate(
        self,
        source: Path | str,
        before_catalog: Path | str,
        candidate: Path,
        label: str,
        setting: str,
        fields: JSONReport,
    ) -> JSONReport:
        """Corrige le halo sombre d'un candidat, puis mesure étoiles et artefacts.

        Commun aux moteurs Siril et Richardson-Lucy. ``setting`` décrit le
        réglage dans le journal (pas, itérations) ; ``fields`` complète
        l'essai audité.
        """
        after_catalog = self.work / f"{self.tag}{label}_stars.tsv"
        dering = None
        if self.dering:
            dering = self._dering(source, before_catalog, candidate)
            logging.info(
                "Déconvolution %s : halo sombre relevé autour de %d étoiles "
                "(%.4f %% des valeurs)", label, dering["star_count"],
                100 * dering["lifted_fraction"],
            )
        self._detect(candidate, label + '_measure', catalog_path=after_catalog)
        with log_duration(
            f"Déconvolution — qualité de {label}",
            self.result.setdefault("timings", {}), "quality_seconds",
        ):
            comparison = compare_star_catalogs(
                before_catalog, after_catalog, self.radius, self.minimum, self.fraction, self.layer,
                reference_images=(source, candidate)
                if self._option("reference_measurements", True) else None,
                quality_mode=getattr(self.args, "quality_mode", "reliable"),
            )
            attempt = dict(
                number=len(self.result["attempts"]) + 1,
                label=label,
                source_path=str(source),
                candidate_image_path=str(candidate),
                **fields,
                dering=dering,
                before_catalog_path=str(before_catalog),
                after_catalog_path=str(after_catalog),
                comparison=comparison,
            )
            if comparison["status"] == "validated":
                try:
                    attempt["artifacts"] = artifact_metrics(
                        source, candidate, comparison["pairs"], args=self._quality_args(source)
                    )
                    attempt["quality"] = assess_quality(
                        comparison, attempt["artifacts"], **self.quality_settings
                    )
                except ValueError as error:
                    attempt["quality"] = dict(
                        accepted=False, artifact_failure=True, reasons=[str(error)]
                    )
            else:
                attempt["quality"] = dict(
                    accepted=False, artifact_failure=True, reasons=["insufficient_matches"]
                )
        self.result["attempts"].append(attempt)
        self._save_report()
        if comparison["status"] == "validated":
            fb, fa = (
                comparison["before_fwhm_px"]["mean"],
                comparison["after_fwhm_px"]["mean"],
            )
            rb, ra = (
                comparison["before_roundness"]["mean"],
                comparison["after_roundness"]["mean"],
            )
            logging.info(
                "Déconvolution %s : %d étoiles appariées ; gain de finesse médian %+.2f %% ; "
                "FWHM moyenne %.4f → %.4f px (gain %+.2f %%) ; "
                "rondeur moyenne %.4f → %.4f (variation %+.4f)",
                label,
                comparison["matched_count"],
                100 * (1 - comparison["paired_ratio"]["median"]),
                fb,
                fa,
                100 * (1 - fa / fb),
                rb,
                ra,
                ra - rb,
            )
            artifacts = attempt.get("artifacts")
            if artifacts and artifacts.get("max_noise_ratio") is not None:
                logging.info(
                    "Déconvolution %s : variation maximale du bruit %+.2f %% ; "
                    "fraction maximale d’étoiles avec nouveaux anneaux %.2f %% (tous canaux)",
                    label,
                    100 * (artifacts["max_noise_ratio"] - 1),
                    100 * artifacts["max_ring_fraction"],
                )
        else:
            logging.info(
                "Déconvolution %s : gain non évalué, seulement %d étoiles appariées (%.1f %%)",
                label,
                comparison["matched_count"],
                100 * comparison["matched_fraction_before"],
            )
        log_quality_diagnostics(
            f"Déconvolution {label}", comparison, attempt["quality"], attempt.get("artifacts"),
        )
        logging.info("Déconvolution %s, %s : %s ; motifs=%s", label, setting,
                     "acceptée" if attempt["quality"]["accepted"] else "rejetée",
                     ", ".join(attempt["quality"]["reasons"]) or "aucun")
        logging.debug("Audit de qualité : %s", attempt["quality"])
        return attempt

    def _attempt_simple(self, before: Path) -> JSONReport | None:
        """Construit la PSF initiale et retourne le premier candidat sûr, sinon None."""
        try:
            if self.psf_method == "blind":
                psf = self.work / f"{self.tag}blind_psf.fits"
                self._run_siril(
                    "blind_psf",
                    [
                        f"load {_quote(self.snapshot)}",
                        "makepsf clear",
                        f"makepsf blind -l0 -ks={self._kernel_size(before)}",
                        f"makepsf save {psf.name}",
                    ],
                )
                save_psf_preview(psf, psf.with_suffix(".png"))
                self.result["psf_selections"].append(
                    dict(
                        method="blind_l0",
                        psf_path=str(psf),
                        psf_preview_path=str(psf.with_suffix(".png")),
                    )
                )
                self._save_report()
            else:
                psf = self._build_psf(self.snapshot, before, "simple", "Gaussian")
            first = self._trial(self.snapshot, before, psf, self.step, self.alphas[0],
                                "simple_trial")
            if first["quality"]["accepted"]:
                return first
        except (ValueError, RuntimeError) as error:
            self.result["simple_psf_error"] = str(error)
            self._record_failure("simple_psf", error)
        return None

    def _write_crop(self, label: str, x0: int, y0: int, width: int, height: int) -> Path:
        """Écrit la zone [y0:y0+height, x0:x0+width] de l'instantané, ROWORDER conservé."""
        crop = self.work / f"{self.tag}{label}_original.fits"
        with fits.open(self.snapshot, memmap=False) as hdul:
            data = hdul[0].data[..., y0:y0 + height, x0:x0 + width]
            crop_header = fits.Header()
            if "ROWORDER" in hdul[0].header:
                crop_header["ROWORDER"] = hdul[0].header["ROWORDER"]
            fits.writeto(crop, data, crop_header, overwrite=True)
        return crop

    def _bright_crop(self, before: Path) -> tuple[Path, Path] | None:
        """Zone de contrôle sur les étoiles brillantes, de la taille de la zone centrale.

        Parmi les BRIGHT_CROP_STARS étoiles non saturées les plus brillantes du
        catalogue avant traitement de l'image entière (canal self.layer), la
        fenêtre centrée sur l'une d'elles, ramenée dans l'image, de plus forte
        somme d'amplitudes est retenue si cette somme dépasse celle de la zone
        centrale : une seule étoile très brillante compte plus que plusieurs
        faibles.
        Les lignes suivent ROWORDER, comme les contrôles de qualité. Rend la
        zone et son catalogue avant traitement, ou None : zone centrale déjà
        représentative, zone égale à l'image, étoiles trop peu nombreuses ou
        détection impossible (la zone centrale et l'image entière décident
        alors seules).
        """
        crop = self.result.get("crop")
        if not crop or crop["dimension_fraction"] >= 1:
            return None
        try:
            stars, _ = read_star_catalog(before)
        except (OSError, ValueError) as error:
            logging.info("Zone brillante : catalogue illisible (%s) ; ignorée", error)
            return None
        stars = sorted(
            (s for s in stars if s["layer"] == self.layer and np.isfinite(s["amplitude"])),
            key=lambda s: (-s["amplitude"], s["id"]),
        )[:BRIGHT_CROP_STARS]
        if len(stars) < BRIGHT_CROP_MIN_STARS:
            return None
        height, width = self.shape[-2:]
        crop_w, crop_h = crop["width"], crop["height"]
        top_down = fits.getheader(self.snapshot).get("ROWORDER", "BOTTOM-UP") == "TOP-DOWN"
        cols = np.array([s["x"] - .5 for s in stars])
        rows = np.array([height - s["y"] - .5 if top_down else s["y"] - .5 for s in stars])

        amplitudes = np.array([s["amplitude"] for s in stars])

        def inside(origin: tuple[int, int]) -> np.ndarray:
            x0, y0 = origin
            return ((cols >= x0) & (cols < x0 + crop_w) & (rows >= y0) & (rows < y0 + crop_h))

        def weight(origin: tuple[int, int]) -> float:
            return float(amplitudes[inside(origin)].sum())

        origins = sorted({
            (int(np.clip(round(c - crop_w / 2), 0, width - crop_w)),
             int(np.clip(round(r - crop_h / 2), 0, height - crop_h)))
            for c, r in zip(cols, rows)
        })
        origin = max(origins, key=weight)
        central_origin = (crop["x"], crop["y"])
        central = int(inside(central_origin).sum())
        if weight(origin) <= weight(central_origin):
            logging.info("Zone brillante : la zone centrale contient déjà les plus brillantes "
                         "(%d des %d) ; pas de zone supplémentaire", central, len(stars))
            return None
        path = self._write_crop("bright", origin[0], origin[1], crop_w, crop_h)
        try:
            catalog = self._detect(path, "bright_before")
        except (ValueError, RuntimeError) as error:
            logging.info("Zone brillante : détection impossible (%s) ; ignorée", error)
            return None
        self.result["bright_crop"] = dict(
            path=str(path), x=origin[0], y=origin[1], width=crop_w, height=crop_h,
            bright_stars=int(inside(origin).sum()), bright_amplitude=weight(origin),
            central_bright_stars=central, central_amplitude=weight(central_origin),
            star_count=len(stars),
        )
        logging.info("Zone brillante : %dx%d pixels en (%d, %d), %d des %d étoiles les plus "
                     "brillantes, amplitude cumulée %.3f (zone centrale : %d, %.3f) ; "
                     "contrôle des artefacts à chaque essai",
                     crop_w, crop_h, origin[0], origin[1], int(inside(origin).sum()), len(stars),
                     weight(origin), central, weight(central_origin))
        return path, catalog

    def _adaptive_psf(self) -> tuple[Path, Path, Path]:
        """PSF des étoiles de la zone centrale, élargie tant qu'elles manquent.

        Rend la zone, son catalogue avant traitement et la PSF. Lève
        InsufficientPSFStars si le champ entier n'en fournit pas assez.
        """
        self.result["adaptive_crop_attempts"] = []
        for crop_index, crop_fraction in enumerate(ADAPTIVE_CROP_FRACTIONS):
            label = "central" if crop_index == 0 else f"central_expand_{crop_index}"
            height, width = self.shape[-2:]
            crop_h = max(1, int(height * crop_fraction))
            crop_w = max(1, int(width * crop_fraction))
            y0, x0 = (height - crop_h) // 2, (width - crop_w) // 2
            crop = self._write_crop(label, x0, y0, crop_w, crop_h)
            crop_info = dict(
                path=str(crop), x=x0, y=y0, width=crop_w, height=crop_h,
                dimension_fraction=crop_fraction,
            )
            self.result["crop"] = crop_info
            logging.info(
                "PSF adaptative : zone %d/%d, %dx%d pixels (%.1f %% des dimensions)",
                crop_index + 1, len(ADAPTIVE_CROP_FRACTIONS),
                crop_w, crop_h, 100 * crop_fraction,
            )
            try:
                psf_catalog = self._detect(crop, label + "_moffat", "Moffat", psf_roundness=True)
                psf = self._build_psf(crop, psf_catalog, label + "_moffat", "Moffat")
            except InsufficientPSFStars as error:
                self.result["adaptive_crop_attempts"].append(
                    dict(**crop_info, status="insufficient_stars", error=str(error))
                )
                logging.info("PSF adaptative : %s ; élargissement si possible", error)
                if crop_index == len(ADAPTIVE_CROP_FRACTIONS) - 1:
                    raise
                continue
            self.result["adaptive_crop_attempts"].append(dict(**crop_info, status="accepted"))
            logging.info(
                "PSF adaptative construite sur %dx%d pixels ; "
                "début de la recherche", crop_w, crop_h,
            )
            crop_before = self._detect(crop, label + "_before")
            return crop, crop_before, psf
        raise InsufficientPSFStars("Aucune zone ne fournit d'étoiles pour la PSF")

    def _attempt_adaptive(self, before: Path) -> JSONReport | None:
        """Élargit la PSF puis cherche le pas sûr sur l’original, sans modifier les seuils."""
        accepted = None
        try:
            crop, crop_before, psf = self._adaptive_psf()
            bright = self._bright_crop(before)
            searches = [self._search_steps(crop, crop_before, psf, alpha, bright)
                        for alpha in self.alphas]
            self.result["adaptive_searches"] = [
                {key: value for key, value in search.items() if key != "best"}
                for search in searches
            ]
            # Meilleur score de sélection d'abord (FWHM et bruit, comme le
            # classement final des chaînes) ; chaque candidat est revérifié sur
            # l'image entière. Classé par la seule FWHM, un alpha au faible gain
            # de FWHM mais au bruit accru pouvait l'emporter.
            candidates = sorted(
                (search for search in searches if search["best"] is not None),
                key=lambda search: -search["selected_score"],
            )
            for rank, search in enumerate(candidates, start=1):
                best = search["best"]
                full = self._trial(self.snapshot, before, psf, best["step"], best["alpha"],
                                   "full_trial" if rank == 1 else f"full_trial_{rank}")
                if full["quality"]["accepted"]:
                    self.result["search_stopped_at_step"] = search["stopped_at_step"]
                    accepted = full
                    break
        except (ValueError, RuntimeError) as error:
            self.result["adaptive_psf_error"] = str(error)
            self._record_failure("central_moffat", error)
        return accepted

    def _search_steps(
        self, crop: Path, crop_before: Path, psf: Path, alpha: float,
        bright: tuple[Path, Path] | None = None,
    ) -> JSONReport:
        """Cherche sur la zone le plus fort pas accepté pour une régularisation.

        Montée depuis ADAPTIVE_MIN_STEP par sauts :func:`next_adaptive_step`
        jusqu'au pas maximal ; le premier défaut d'artefact (bruit, anneaux,
        rondeur, flux…), sur la zone ou sur la zone brillante ``bright``
        (_bright_crop), arrête la montée. Un refus pour gain insuffisant
        poursuit. Une dichotomie géométrique entre le dernier pas sans
        artefact, accepté ou trop faible, et le pas arrêté resserre ensuite
        la limite jusqu'à ADAPTIVE_BRACKET_RATIO (au plus
        ADAPTIVE_MAX_BISECTIONS coupes). Rend le meilleur essai (ou None), le
        pas d'arrêt et les essais.
        """
        best, stopped, low, labels = None, None, None, []

        def trial(step: float) -> tuple[JSONReport, bool]:
            attempt = self._trial(crop, crop_before, psf, step, alpha,
                                  trial_label("central", alpha, step))
            labels.append(attempt["label"])
            artifact = attempt["quality"]["artifact_failure"]
            if bright is not None and not artifact:
                check = self._trial(bright[0], bright[1], psf, step, alpha,
                                    trial_label("bright", alpha, step))
                labels.append(check["label"])
                artifact = check["quality"]["artifact_failure"]
            return attempt, artifact

        min_gain = self.quality_settings["min_gain"]
        step = ADAPTIVE_MIN_STEP
        while True:
            attempt, artifact = trial(step)
            if artifact:
                stopped = step
                logging.info("Recherche adaptative (alpha %g) arrêtée au pas %.7f : "
                             "artefacts détectés", alpha, step)
                break
            low = step
            if attempt["quality"]["accepted"]:
                best = attempt
            if step >= self.max_step * (1 - 1e-9):
                break
            gain = sharpening_gain(attempt.get("comparison", {}))  # essai Siril échoué : inconnu
            step = next_adaptive_step(step, gain, min_gain, self.max_step)
            logging.info("Recherche adaptative (alpha %g) : gain %s, pas suivant %.7f",
                         alpha, "inconnu" if gain is None else f"{100 * gain:+.2f} %", step)
        for _ in range(ADAPTIVE_MAX_BISECTIONS):
            if low is None or stopped is None or stopped <= low * ADAPTIVE_BRACKET_RATIO * (1 + 1e-9):
                break
            middle = float(np.sqrt(low * stopped))
            attempt, artifact = trial(middle)
            if artifact:
                stopped = middle
                continue
            low = middle
            if attempt["quality"]["accepted"]:
                best = attempt
        return dict(alpha=alpha, best=best, stopped_at_step=stopped, trials=labels,
                    selected_step=None if best is None else best["step"],
                    selected_median_ratio=None if best is None
                    else best["comparison"]["paired_ratio"]["median"],
                    selected_score=None if best is None else self._score(best))

    @staticmethod
    def _score(attempt: JSONReport) -> float:
        """Score de sélection d'un essai accepté, mesuré contre son entrée."""
        return selection_score_details(attempt["comparison"], attempt["artifacts"])["total"]

    @classmethod
    def _better(cls, first: JSONReport | None, second: JSONReport | None) -> JSONReport | None:
        """Garde l'essai accepté au meilleur score de sélection (premier à égalité)."""
        candidates = [a for a in (first, second) if a is not None]
        return max(candidates, key=cls._score, default=None)

    def _select_candidate(self, before: Path) -> JSONReport | None:
        """Essai simple, puis recherche adaptative si activée ; meilleur accepté."""
        accepted = self._attempt_simple(before)
        if self.adaptive:
            # L'essai simple, même accepté, ne masque pas une recherche plus efficace.
            accepted = self._better(accepted, self._attempt_adaptive(before))
        return accepted

    def _publish_accepted(self, accepted: JSONReport) -> JSONReport:
        """Copie le candidat validé, exporte les étoiles appariées et écrit l’audit."""
        self.destination.parent.mkdir(parents=True, exist_ok=True)
        copyfile(accepted["candidate_image_path"], self.destination)
        pairs_path = self.work / f"{self.tag}matched_stars.csv"
        with pairs_path.open("w", newline="", encoding="utf-8") as stream:
            writer = csv.DictWriter(
                stream, fieldnames=list(accepted["comparison"]["pairs"][0])
            )
            writer.writeheader()
            writer.writerows(accepted["comparison"]["pairs"])
        self.result.update(
            status="accepted",
            output_image=str(self.destination),
            selected_step=accepted.get("step"),
            selected_alpha=accepted.get("alpha"),
            psf_path=accepted["psf_path"],
            psf_preview_path=str(Path(accepted["psf_path"]).with_suffix(".png")),
            comparison=accepted["comparison"],
            quality=accepted["quality"],
            artifacts=accepted["artifacts"],
            matched_stars_path=str(pairs_path),
        )
        self._save_report(final=True)
        return self.result

    def execute(self) -> JSONReport:
        """Orchestre les essais simples/adaptatifs et conserve chaque échec dans l’audit.

        Returns
        -------
        dict
            Mesures, essais et image retenue, sans modifier la source.

        Raises
        ------
        RuntimeError
            Si aucune amélioration sûre n’est disponible ou si Siril échoue.
        """
        try:
            before = self._detect(self.snapshot, "before")
            accepted = self._select_candidate(before)
            if accepted is None:
                self.result["status"] = "no_safe_improvement"
                self._save_report(final=True)
                raise RuntimeError(
                    "Aucune déconvolution efficace sans dégradation mesurée ; "
                    f"original conservé, audit : {self.output_path}"
                )
            return self._publish_accepted(accepted)
        except Exception as error:
            if self.result["status"] == "evaluating":
                self.result["status"] = "failed"
            self.result["error"] = str(error)
            self._save_report(final=True)
            raise
        finally:
            close = getattr(self.detection_runner, 'close', None)
            if close is not None and self.detection_runner is not self.runner:
                try:
                    close()
                except Exception as error:   # ne pas masquer l'erreur du calcul
                    logging.warning("Fermeture de la session Siril de détection impossible : %s", error)


class SirilDeconvolutionProcessor(processor):
    """Exécute uniquement le moteur Siril et ses contrôles de qualité."""

    parameter_persistence = {"deconvolution_output": False}

    parameter_prefixes = ('quality_', 'deconvolution_', 'denoise_', 'cosmic_')

    @classmethod
    def get_prefix(cls) -> str:
        """Retourne l’identifiant commun de l’étape."""
        return 'deconvolution'

    @classmethod
    def parameter_children(cls) -> tuple[type[processor], ...]:
        """Collecte récursivement les paramètres des contrôles de ce moteur."""
        from lib.quality_processors import (
            ArtifactQualityProcessor, ReferencePreparationProcessor,
        )
        from lib.quality_star_processors import StellarAssessmentProcessor

        return (
            ReferencePreparationProcessor, StellarAssessmentProcessor, ArtifactQualityProcessor,
        )

    @classmethod
    def add_arguments(cls, parser: argparse.ArgumentParser) -> None:
        """Expose les paramètres locaux de l’algorithme Siril."""
        for child in cls.parameter_children():
            child.add_arguments(parser)
        if any(action.dest == 'deconvolution_iterations' for action in parser._actions):
            return
        parser.add_argument("--deconvolution-iterations", type=int, default=10)
        parser.add_argument(
            "--deconvolution-psf-size",
            type=psf_size_option,
            default="auto",
            help="Taille impaire de la PSF en pixels, ou auto (défaut) : "
                 f"{2 * PSF_HALF_WIDTH_FWHM:g} FWHM médianes des étoiles mesurées, "
                 "adaptée à l'instrument ; le fichier transmis à Siril est complété "
                 f"de zéros jusqu'à {SIRIL_RL_MIN_PSF_SIZE} px",
        )
        parser.add_argument(
            "--deconvolution-dering",
            action=argparse.BooleanOptionalAction,
            default=True,
            help="Relever le halo plus sombre que le ciel creusé autour des étoiles "
                 "(sans dépasser l'original) ; --no-deconvolution-dering pour comparer",
        )
        parser.add_argument(
            "--deconvolution-psf-method",
            choices=["blind", "stars"],
            default="blind",
            help="PSF native aveugle l0 (défaut) ou sélection des étoiles",
        )
        parser.add_argument(
            "--deconvolution-adaptive",
            action=argparse.BooleanOptionalAction,
            default=True,
            help=(
                "Activer (défaut) ou désactiver (--no-deconvolution-adaptive) "
                "le repli Moffat et les essais de pas croissants"
            ),
        )
        parser.add_argument(
            "--deconvolution-alpha",
            type=float,
            nargs="+",
            default=list(DEFAULT_ALPHAS),
            help="Régularisations TV essayées (plus faible = plus régularisé) ; "
                 "la première sert à l'essai simple",
        )
        parser.add_argument(
            "--deconvolution-step",
            type=float,
            default=0.0003,
            help="Pas normalisé du premier essai (pas Siril × maximum de l'image)",
        )
        parser.add_argument(
            "--deconvolution-max-step",
            type=float,
            default=0.05,
            help="Pas normalisé maximal de la recherche adaptative "
                 "(saut calculé puis dichotomie depuis 0.0001 ; pas Siril × maximum de l'image)",
        )
        parser.add_argument(
            "--deconvolution-fine-quantile",
            type=float,
            default=0.35,
            help="Fraction des étoiles les plus fines admissibles à la PSF",
        )
        parser.add_argument("--deconvolution-psf-roundness", type=float, default=0.8)
        parser.add_argument(
            "--deconvolution-psf-amplitude-quantile",
            type=float,
            default=0.75,
            help="Quantile des amplitudes stellaires fixant l'amplitude minimale des "
                 "étoiles PSF (relative à l'image, maximum 0,7 ; défaut 0.75)",
        )
        parser.add_argument(
            "--deconvolution-min-gain",
            type=float,
            default=0.02,
            help="Gain relatif minimal de finesse",
        )
        parser.add_argument(
            "--deconvolution-max-noise",
            type=float,
            default=1.15,
            help="Amplification maximale du bruit de fond",
        )
        parser.add_argument(
            "--deconvolution-max-rings",
            type=float,
            default=0.1,
            help="Fraction maximale d’étoiles avec un halo nouveau",
        )
        parser.add_argument(
            "--deconvolution-max-stellar-ghost",
            type=float,
            default=0.02,
            help="Excès maximal d’autocorrélation du champ d’étoiles (copie décalée "
                 "des étoiles), dans ]0 ; 1]",
        )
        parser.add_argument(
            "--deconvolution-min-stellar-peak-ratio",
            type=float,
            default=1.0,
            help="Rapport minimal des pics des étoiles brillantes, après sur avant, "
                 "dans ]0 ; 2]",
        )
        parser.add_argument(
            "--deconvolution-output",
            type=Path,
            help="FITS déconvolué ; défaut dans le dossier du rapport",
        )

    def post_process(
        self, input_path: Path | str, output_path: Path | str,
        args: argparse.Namespace | None = None,
    ) -> JSONReport:
        """Exécute le traitement Siril avec les paramètres de cette instance."""
        return type(self)._execute(input_path, output_path, self._get_args(args))


    @staticmethod
    def _execute(
        input_path: Path | str, output_path: Path | str,
        args: argparse.Namespace | None,
    ) -> JSONReport:
        """Crée l’état de cet appel sans réutiliser les essais d’une exécution précédente."""
        return _DeconvolutionExecution(input_path, output_path, args).execute()


class DeconvolutionProcessor(RestorationComparisonProcessor):
    """Orchestre les candidats Siril, Richardson-Lucy et Cosmic Clarity ; garde le meilleur accepté."""

    parameter_persistence = {'deconvolution_output': False}
    operation = 'sharpen'
    siril_processor = SirilDeconvolutionProcessor

    @classmethod
    def get_prefix(cls) -> str:
        """Retourne l’identifiant stable des options et rapports."""
        return 'deconvolution'

    @classmethod
    def rl_processor(cls) -> type[processor]:
        """Moteur Richardson-Lucy amorti, importé à la demande (module dépendant de celui-ci)."""
        from lib.richardson_lucy import RichardsonLucyDeconvolutionProcessor

        return RichardsonLucyDeconvolutionProcessor

    @classmethod
    def parameter_children(cls) -> tuple[type[processor], ...]:
        """Ajoute le moteur Richardson-Lucy aux enfants de la comparaison."""
        return super().parameter_children() + (cls.rl_processor(),)

    @classmethod
    def add_arguments(cls, parser: argparse.ArgumentParser) -> None:
        """Déclare les paramètres communs de l’étape."""
        cls.add_shared_arguments(parser)
        cls.siril_processor.add_arguments(parser)
        cls.rl_processor().add_arguments(parser)
