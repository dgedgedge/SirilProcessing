"""Mesure gaussienne locale guidée par un catalogue de positions initiales.

Les positions Siril sont exprimées depuis le bas avec centres à .5 pixel. Les
FITS sont lus selon ROWORDER. Les deux images sont ajustées avec le même modèle,
sans détection globale supplémentaire. Voir le guide postProcess/reference-stars.md.
"""
from __future__ import annotations

from pathlib import Path

import numpy as np
from astropy.io import fits
from scipy.optimize import least_squares

from lib.type_defs import JSONReport, StarMeasurement

FWHM_TO_SIGMA = 2 * np.sqrt(2 * np.log(2))
MIN_REFERENCE_SNR = 10.0
MAX_FIT_EVALUATIONS = 150
# measure_stars : au-delà de 8 processus, aucun gain mesuré sur ~130
# ajustements par candidat ; sous 32 ajustements, le transfert coûte plus.
STAR_FIT_WORKERS = 8
STAR_FIT_MIN_TASKS = 32
# Mémoire résidente d'un processus d'ajustement : mesurée à 94 Mio (dont
# 60 Mio propres, PSS), marge comprise ; borne aussi le nombre de processus.
STAR_FIT_WORKER_BYTES = 128 << 20


def image_plane(path: Path | str, layer: int) -> np.ndarray:
    """Lit un canal FITS flottant, orienté du bas vers le haut comme Siril.

    Normalise les FITS entiers pour rendre les amplitudes comparables à Siril.
    Une forme ou un canal incompatible lève ValueError.
    """
    with fits.open(path, memmap=False) as hdul:
        original = hdul[0].data
        if original is None or original.ndim not in (2, 3):
            raise ValueError('FITS sans plan image mono/RGB valide')
        if original.ndim == 3 and not 0 <= layer < original.shape[0]:
            raise ValueError('Canal incompatible avec le FITS RGB')
        data = original[layer] if original.ndim == 3 else original
        if original.ndim == 2 and layer != 0:
            raise ValueError('Canal incompatible avec un FITS monochrome')
        scale = np.iinfo(original.dtype).max if np.issubdtype(original.dtype, np.integer) else 1
        plane = np.asarray(data, dtype=float) / scale
        if hdul[0].header.get('ROWORDER', 'BOTTOM-UP') == 'TOP-DOWN':
            plane = plane[::-1]
        return plane


def measure_star(
    plane: np.ndarray, star: StarMeasurement, radius: float,
) -> tuple[StarMeasurement | None, JSONReport]:
    """Ajuste une gaussienne elliptique tournée avec fond plan près de la position.

    Le centre peut se déplacer dans le rayon d’appariement ; les largeurs sont
    bornées entre 0.5 pixel et la moitié de la fenêtre. Le bruit est un MAD
    robuste des pixels périphériques. Le SNR est celui d’une ouverture de rayon
    2.5 sigma, avec incertitude du fond ; bruit corrélé et photons ne sont pas
    modélisés. Une convergence sur une borne ou une covariance singulière est
    refusée. Les résidus sont audités sans imposer un seuil non calibré.
    Le jacobien est analytique : neuf fois moins d'évaluations du modèle que
    les différences finies, et un minimum égal ou meilleur.
    """
    _check_radius(radius)
    window = _star_window(plane.shape, star)
    if window is None:
        return None, dict(reference_id=star['id'], reason='edge_window')
    ix, iy, half = window
    return fit_star_patch(plane[iy-half:iy+half+1, ix-half:ix+half+1], star, radius, ix, iy, half)


def _check_radius(radius: float) -> None:
    """Refuse un rayon d'appariement non fini ou non positif."""
    if not np.isfinite(radius) or radius <= 0:
        raise ValueError('Rayon de mesure invalide')


def _star_window(shape: tuple[int, ...], star: StarMeasurement) -> tuple[int, int, int] | None:
    """Centre entier et demi-côté de la fenêtre d'ajustement ; None si elle sort du plan."""
    half = max(6, int(np.ceil(3 * star['fwhm'])))
    ix, iy = int(round(star['x'] - 0.5)), int(round(star['y'] - 0.5))
    height, width = shape
    if ix - half < 0 or iy - half < 0 or ix + half >= width or iy + half >= height:
        return None
    return ix, iy, half


def measure_stars(
    plane: np.ndarray, stars: list[StarMeasurement], radius: float,
) -> list[tuple[StarMeasurement | None, JSONReport]]:
    """measure_star de chaque étoile, dans l'ordre, ajustements répartis sur des processus.

    Seule la fenêtre de chaque étoile est transmise à fit_star_patch
    (lib.parallel_tasks.process_map, au plus STAR_FIT_WORKERS processus et
    autant que la RAM disponible en loge à STAR_FIT_WORKER_BYTES chacun, en
    série sous STAR_FIT_MIN_TASKS ajustements) : résultats identiques à
    measure_star appelé en série.
    """
    from lib.cpu_config import CpuConfig
    from lib.parallel_tasks import process_map

    _check_radius(radius)
    results: list[tuple[StarMeasurement | None, JSONReport] | None] = [None] * len(stars)
    tasks, slots = [], []
    for index, star in enumerate(stars):
        window = _star_window(plane.shape, star)
        if window is None:
            results[index] = None, dict(reference_id=star['id'], reason='edge_window')
            continue
        ix, iy, half = window
        tasks.append((np.ascontiguousarray(plane[iy-half:iy+half+1, ix-half:ix+half+1]),
                      star, radius, ix, iy, half))
        slots.append(index)
    fitted = process_map(fit_star_patch, tasks,
                         workers=min(CpuConfig.get_limit(), STAR_FIT_WORKERS),
                         minimum_tasks=STAR_FIT_MIN_TASKS, worker_bytes=STAR_FIT_WORKER_BYTES)
    for index, result in zip(slots, fitted):
        results[index] = result
    return results  # type: ignore[return-value]


def fit_star_patch(
    patch: np.ndarray, star: StarMeasurement, radius: float, ix: int, iy: int, half: int,
) -> tuple[StarMeasurement | None, JSONReport]:
    """Ajustement de measure_star sur la fenêtre centrée en (ix, iy), de demi-côté half."""
    cx, cy = star['x'] - 0.5, star['y'] - 0.5
    audit: JSONReport = dict(reference_id=star['id'])
    if not np.isfinite(patch).all():
        return None, dict(**audit, reason='nonfinite_pixels')
    yy, xx = np.mgrid[-half:half+1, -half:half+1]
    border = np.hypot(xx, yy) >= 0.8 * half
    background = float(np.median(patch[border]))
    noise = float(1.4826 * np.median(abs(patch[border] - background)))
    if noise <= 0:
        return None, dict(**audit, reason='undefined_background_noise')
    peak = float(patch.max())
    if peak >= 1 and np.count_nonzero(patch >= peak - 1e-7) >= 3:
        return None, dict(**audit, reason='saturated_pixels')
    amplitude = max(float(patch.max() - background), noise)
    initial = [amplitude, cx-ix, cy-iy,
               np.clip(star['fwhm_x']/FWHM_TO_SIGMA, .6, half/2),
               np.clip(star['fwhm_y']/FWHM_TO_SIGMA, .6, half/2), 0, background, 0, 0]
    lower = [0, cx-ix-radius, cy-iy-radius, .5, .5, -np.pi, -np.inf, -np.inf, -np.inf]
    upper = [np.inf, cx-ix+radius, cy-iy+radius, half/2, half/2, np.pi, np.inf, np.inf, np.inf]

    def residual(parameters: np.ndarray) -> np.ndarray:
        """Retourne les résidus du profil et du fond plan, normalisés par le bruit."""
        a, x, y, sx, sy, angle, bg, gx, gy = parameters
        u = (xx-x)*np.cos(angle) + (yy-y)*np.sin(angle)
        v = -(xx-x)*np.sin(angle) + (yy-y)*np.cos(angle)
        model = bg + gx*xx + gy*yy + a*np.exp(-.5*((u/sx)**2+(v/sy)**2))
        return ((model-patch)/noise).ravel()

    linear = np.stack((np.full(patch.shape, 1/noise), xx/noise, yy/noise))

    def jacobian(parameters: np.ndarray) -> np.ndarray:
        """Dérivées analytiques des résidus, au lieu de neuf évaluations par différences finies."""
        a, x, y, sx, sy, angle, _, _, _ = parameters
        cos, sin = np.cos(angle), np.sin(angle)
        u = (xx-x)*cos + (yy-y)*sin
        v = -(xx-x)*sin + (yy-y)*cos
        profile = np.exp(-.5*((u/sx)**2+(v/sy)**2)) / noise
        weighted = a*profile
        ux, vy = u/sx**2, v/sy**2
        columns = np.empty((9, *patch.shape))
        columns[6:] = linear
        columns[0] = profile
        columns[1] = weighted*(ux*cos - vy*sin)
        columns[2] = weighted*(ux*sin + vy*cos)
        columns[3] = weighted*u*ux/sx
        columns[4] = weighted*v*vy/sy
        columns[5] = weighted*u*v*(1/sy**2 - 1/sx**2)
        return columns.reshape(9, -1).T

    fit = least_squares(residual, initial, jac=jacobian, bounds=(lower, upper),
                        max_nfev=MAX_FIT_EVALUATIONS)
    if not fit.success or not np.isfinite(fit.x).all():
        return None, dict(**audit, reason='fit_failed')
    a, x, y, sx, sy, angle, bg, gx, gy = fit.x
    displacement = float(np.hypot(ix+x-cx, iy+y-cy))
    if displacement >= radius * .99:
        return None, dict(**audit, reason='excessive_displacement', displacement_px=displacement)
    if np.any(fit.active_mask[3:5]):
        return None, dict(**audit, reason='width_at_bound')
    # La rotation d’une étoile ronde est indéterminée : diagnostic conditionnel
    # des cinq paramètres principaux, angle et gradients fixés. L’incertitude
    # obtenue n’est donc pas une covariance marginale complète.
    jacobian = fit.jac[:, :5]
    if np.linalg.matrix_rank(jacobian) < 5:
        return None, dict(**audit, reason='singular_fit')
    covariance = np.linalg.pinv(jacobian.T @ jacobian)
    aperture = (xx-x)**2 + (yy-y)**2 <= (2.5*np.sqrt(sx*sy))**2
    count = int(aperture.sum())
    flux = float(np.sum((patch-bg-gx*xx-gy*yy)[aperture]))
    uncertainty = noise*np.sqrt(count + count*count/int(border.sum()))
    snr = flux/uncertainty
    measured = dict(star, x=float(ix+x+.5), y=float(iy+y+.5),
                    fwhm_x=float(sx*FWHM_TO_SIGMA), fwhm_y=float(sy*FWHM_TO_SIGMA),
                    fwhm=float(np.sqrt(sx*sy)*FWHM_TO_SIGMA), amplitude=float(a))
    audit.update(reason='measured', snr=float(snr), flux=flux,
                 background=float(bg), noise=noise, displacement_px=displacement,
                 residual_rms_sigma=float(np.sqrt(np.mean(fit.fun**2))),
                 width_uncertainty_px=float(FWHM_TO_SIGMA*np.sqrt(max(covariance[3,3],covariance[4,4]))))
    return measured, audit


def measure_reference_catalog(
    source: Path | str, candidate: Path | str, stars: list[StarMeasurement],
    layer: int, radius: float,
) -> tuple[list[StarMeasurement], list[StarMeasurement], JSONReport]:
    """Délègue les mesures locales au processeur dédié et conserve l'API tuple."""
    from lib.quality_processors import QualityContext
    from lib.quality_star_processors import ReferenceStarMeasurementProcessor

    context = QualityContext.for_catalogs(source, candidate)
    result = ReferenceStarMeasurementProcessor(context, stars, layer, radius).post_process(
        Path(candidate), None,
    )
    result['audit']['processing'] = result['processing']
    return result['before'], result['after'], result['audit']
