"""Sélection explicite des étoiles PSF et contrôles appariés de déconvolution.

Les seuils d'anneaux et de bruit sont des heuristiques d'audit, pas une preuve
que tous les artefacts visuels sont absents.
"""

from __future__ import annotations

import argparse
import json
import logging
from collections.abc import Sequence
from pathlib import Path

import numpy as np
from astropy.io import fits
from scipy.ndimage import gaussian_filter, label, maximum_filter
from scipy.spatial import cKDTree

from lib.type_defs import JSONReport, StarMeasurement


class InsufficientPSFStars(ValueError):
    """La sélection PSF contient moins d’étoiles admissibles que le minimum requis."""


def _normalized_data(data: np.ndarray) -> np.ndarray:
    """Échelle Siril [0, 1] pour les FITS entiers, floats laissés inchangés."""
    scale = (
        float(np.iinfo(data.dtype).max)
        if np.issubdtype(data.dtype, np.integer)
        else 1.0
    )
    return np.asarray(data, dtype=np.float32) / scale


def inspect_psf_stamp(
    patch: np.ndarray, fwhm: float, *, min_roundness: float = 0.8
) -> JSONReport:
    """Mesure les pixels, indépendamment du profil annoncé par le catalogue.

    Composantes et maxima détectent les compagnons ; les moments à plusieurs
    isophotes vérifient le coeur et les ailes. Les seuils restent heuristiques.
    """
    patch = np.asarray(patch, dtype=float)
    if not np.isfinite(patch).all():
        return dict(accepted=False, reasons=["nonfinite_pixels"])
    yy, xx = np.indices(patch.shape)
    cy, cx = (np.array(patch.shape) - 1) / 2
    rr = np.hypot(xx - cx, yy - cy)
    border = rr >= 0.8 * min(cx, cy)
    sky = float(np.median(patch[border]))
    noise = float(1.4826 * np.median(abs(patch[border] - sky)))
    signal = gaussian_filter(patch - sky, 0.65)
    central = rr <= max(2, fwhm / 2)
    peak = float(signal[central].max())
    reasons, shapes = [], []
    if peak <= max(8 * noise, 1e-8):
        return dict(accepted=False, reasons=["low_signal"], sky=sky, noise=noise)
    peak_y, peak_x = np.unravel_index(
        np.where(central, signal, -np.inf).argmax(), patch.shape
    )
    if np.hypot(peak_x - cx, peak_y - cy) > 1.5:
        reasons.append("off_center")
    threshold = max(0.03 * peak, 5 * noise)
    maxima = (signal == maximum_filter(signal, size=3)) & (signal > threshold)
    separated = maxima & (np.hypot(xx - peak_x, yy - peak_y) > max(2, 0.7 * fwhm))
    if separated.any():
        reasons.append("secondary_peak")
    for fraction in (0.15, 0.35, 0.6):
        level = max(fraction * peak, 5 * noise)
        components, _ = label(signal > level)
        central_id = components[peak_y, peak_x]
        mask = (components == central_id) & (components > 0)
        other = (components > 0) & ~mask
        if np.count_nonzero(other) >= 3:
            reasons.append("disconnected_source")
        if mask.sum() < 4:
            reasons.append("undersampled_profile")
            continue
        weights = np.maximum(signal[mask] - level, 0)
        weights /= weights.sum()
        x, y = xx[mask], yy[mask]
        mx, my = np.sum(weights * x), np.sum(weights * y)
        dx, dy = x - mx, y - my
        covariance = [
            [np.sum(weights * dx * dx), np.sum(weights * dx * dy)],
            [np.sum(weights * dx * dy), np.sum(weights * dy * dy)],
        ]
        eigen = np.linalg.eigvalsh(covariance)
        ratio = float(np.sqrt(max(0, eigen[0]) / max(eigen[1], 1e-12)))
        shapes.append(
            dict(
                level_fraction=fraction,
                roundness=ratio,
                centroid_shift_px=float(np.hypot(mx - cx, my - cy)),
            )
        )
        if ratio < min_roundness:
            reasons.append("pixel_elongation")
        if np.hypot(mx - cx, my - cy) > 1.5:
            reasons.append("asymmetric_profile")
    # Une tache diffuse peut ne pas former de pic net : compare chaque pixel
    # au profil radial médian, sans imposer un modèle gaussien aux ailes Moffat.
    radial = np.hypot(xx - peak_x, yy - peak_y).astype(int)
    model = np.zeros_like(signal)
    for radius in np.unique(radial):
        mask = radial == radius
        model[mask] = np.median(signal[mask])
    excess = (signal - model > max(0.025 * peak, 5 * noise)) & (radial > 1.5 * fwhm)
    blobs, count = label(excess)
    largest = max(
        (int(np.count_nonzero(blobs == i)) for i in range(1, count + 1)), default=0
    )
    if largest >= 4:
        reasons.append("diffuse_contamination")
    return dict(
        accepted=not reasons,
        reasons=sorted(set(reasons)),
        sky=sky,
        noise=noise,
        peak=peak,
        shapes=shapes,
        secondary_peaks=int(separated.sum()),
        largest_excess_region_px=largest,
    )


def select_psf_stars(
    stars: Sequence[StarMeasurement],
    image_path: Path | str,
    sheet_path: Path | str,
    *,
    quantile: float = 0.35,
    roundness: float = 0.8,
    min_amplitude: float = 0.01,
    max_amplitude: float = 0.7,
    min_stars: int = 3,
    max_stars: int = 60,
    layer: int = 0,
) -> JSONReport:
    """Construit une planche ne contenant que les découpes des étoiles retenues.

    Lève InsufficientPSFStars si moins de min_stars passent les contrôles de
    finesse, rondeur, amplitude, isolation et propreté des pixels. L'isolation
    exclut tout voisin catalogue à moins de R·√2 (R : demi-largeur de découpe,
    4·FWHM+3 px) : au-delà, il est hors découpe. Cette erreur
    permet au repli adaptatif d’élargir la zone sans relâcher les critères.
    """
    with fits.open(image_path, memmap=False) as hdul:
        data = _normalized_data(hdul[0].data)
        header = hdul[0].header
    if data.ndim == 3:
        data = data[layer]
    # Siril exprime X/Y à partir du centre (.5), Y depuis le bas de l'image.
    height, width = data.shape
    candidates = [
        s
        for s in stars
        if s["layer"] == layer
        and s["fwhm"] >= 1.5
        and min(s["fwhm_x"], s["fwhm_y"]) / max(s["fwhm_x"], s["fwhm_y"]) >= roundness
        and min_amplitude <= s.get("amplitude", -1) <= max_amplitude
    ]
    if not candidates:
        raise ValueError("Aucune étoile PSF dans les critères amplitude/rondeur/taille")
    limit = float(np.quantile([s["fwhm"] for s in candidates], quantile))
    fine = sorted(
        (s for s in candidates if s["fwhm"] <= limit),
        key=lambda s: (s["fwhm"], s["id"]),
    )
    tree = cKDTree([[s["x"], s["y"]] for s in stars])
    radius = max(8, int(np.ceil(4 * limit + 3)))
    # Un voisin au-delà de la demi-diagonale de la découpe (R·√2) est hors de
    # celle-ci ; un voisin plus proche dont les ailes l'atteignent reste détecté
    # par l'inspection des pixels (pic secondaire, contamination diffuse).
    isolation = radius * np.sqrt(2)
    patches, selected, inspections = [], [], []
    for star in fine:
        entry = dict(id=star["id"], accepted=False, reasons=[])
        inspections.append(entry)
        if len(tree.query_ball_point([star["x"], star["y"]], isolation)) != 1:
            entry["reasons"] = ["catalog_neighbor"]
            continue
        x = int(round(star["x"] - 0.5))
        y = int(round(height - star["y"] - 0.5))
        if (
            x - radius < 0
            or y - radius < 0
            or x + radius >= width
            or y + radius >= height
        ):
            entry["reasons"] = ["image_boundary"]
            continue
        patch = data[y - radius : y + radius + 1, x - radius : x + radius + 1]
        entry.update(inspect_psf_stamp(patch, star["fwhm"], min_roundness=roundness))
        if not entry["accepted"]:
            continue
        # Vérifie qu'on prélève bien une étoile au centre des coordonnées exportées.
        sky = float(
            np.median(np.concatenate((patch[0], patch[-1], patch[:, 0], patch[:, -1])))
        )
        center_peak = float(
            patch[radius - 2 : radius + 3, radius - 2 : radius + 3].max() - sky
        )
        if (
            center_peak < 0.2 * star["amplitude"]
            or patch.max() - sky > 1.5 * center_peak
        ):
            entry.update(accepted=False, reasons=["catalog_peak_mismatch"])
            continue
        # Normalisation photométrique seulement : les profils gardent leur largeur.
        # makepsf stars impose sa propre plage d’amplitude : on place chaque étoile à 0.3.
        patches.append((patch - sky) * (0.3 / center_peak) + 0.001)
        selected.append(star)
        if len(selected) >= max_stars:
            break
    audit_path = Path(sheet_path).with_suffix(".json")
    audit = dict(
        selected_count=len(selected),
        inspected_count=len(inspections),
        inspections=inspections,
        min_pixel_roundness=roundness,
        isolation_radius_px=float(isolation),
    )
    audit_path.write_text(json.dumps(audit, indent=2), encoding="utf-8")
    if len(selected) < min_stars:
        raise InsufficientPSFStars(
            f"PSF : seulement {len(selected)} étoiles fines et isolées ; minimum {min_stars}"
        )
    tile = 2 * radius + 1 + 10
    columns = int(np.ceil(np.sqrt(len(selected))))
    sheet = np.full((columns * tile, columns * tile), 0.001, dtype=np.float32)
    for i, patch in enumerate(patches):
        y, x = (i // columns) * tile + 5, (i % columns) * tile + 5
        sheet[y : y + patch.shape[0], x : x + patch.shape[1]] = patch
    sheet_header = fits.Header()
    if "ROWORDER" in header:
        sheet_header["ROWORDER"] = header["ROWORDER"]
    fits.writeto(sheet_path, sheet, sheet_header, overwrite=True)
    return dict(
        selected_count=len(selected),
        candidate_count=len(candidates),
        fwhm_limit_px=limit,
        min_amplitude=min_amplitude,
        max_amplitude=max_amplitude,
        min_roundness=roundness,
        fine_quantile=quantile,
        isolation_radius_px=float(isolation),
        sheet_path=str(sheet_path),
        stars=selected,
        stamp_audit_path=str(audit_path),
        stamp_inspections=inspections,
    )


def artifact_metrics(
    before_path: Path | str, after_path: Path | str, pairs: Sequence[dict[str, float]],
    *, args: argparse.Namespace | None = None,
) -> JSONReport:
    """Délègue l'audit aux processeurs indépendants, avec temps récursifs séparés.

    Les champs scientifiques historiques sont conservés. Le champ processing
    décrit les processeurs réellement exécutés, leurs enfants et durées murales.
    """
    from lib.quality_processors import ArtifactQualityProcessor, QualityContext

    original = _normalized_data(fits.getdata(before_path))
    changed = _normalized_data(fits.getdata(after_path))
    if original.shape != changed.shape or not np.isfinite(changed).all():
        raise ValueError("Image candidate de dimensions différentes ou non finie")
    if original.ndim == 2:
        original, changed = original[None], changed[None]
    top_down = (getattr(args, 'quality_mode', 'reliable') == 'legacy'
                or fits.getheader(before_path).get('ROWORDER', 'BOTTOM-UP') == 'TOP-DOWN')

    context = QualityContext(
        Path(before_path), Path(after_path), original, changed,
        pairs=tuple(pairs), top_down=top_down,
    )
    return ArtifactQualityProcessor(context).post_process(Path(after_path), None, args)


def log_quality_diagnostics(
    label: str, comparison: JSONReport, quality: JSONReport,
    artifacts: JSONReport | None = None,
) -> None:
    """Journalise les valeurs, seuils et verdicts sans inventer de mesure absente.

    Les gains et fractions sont affichés en pourcentage avec quatre décimales
    pour distinguer un gain juste inférieur au seuil. Les codes JSON restent
    inchangés ; ce journal complète leur interprétation pour l’utilisateur.
    """
    if 'matched_count' in comparison:
        fraction_rule = (
            f"fraction minimale {100 * comparison['min_match_fraction']:.2f} % (bloquante)"
            if comparison['min_match_fraction'] > 0
            else 'fraction globale non bloquante ; contrôles de représentativité obligatoires'
        )
        alternative = comparison.get('absolute_match_threshold')
        if alternative is not None and comparison['min_match_fraction'] > 0:
            fraction_rule = (f"au moins {alternative} étoiles appariées OU fraction minimale "
                             f"{100 * comparison['min_match_fraction']:.2f} %")
        logging.info(
            '%s — appariement : %d/%d étoiles (%.4f %%) ; minimum %d ; '
            '%s ; rayon %.3f px ; verdict=%s',
            label, comparison['matched_count'], comparison['valid_before_count'],
            100 * comparison['matched_fraction_before'], comparison['min_stars'],
            fraction_rule, comparison['match_radius_px'],
            comparison['status'],
        )
    representation = comparison.get('representation', {})
    if representation:
        for group in representation['groups']:
            kind = 'zone spatiale' if group['kind'] == 'spatial' else 'classe de flux'
            minimum = (representation.get('reference_retention', representation['matched_fraction'])
                       * representation['min_relative_retention'])
            verdict = ('non évaluée : effectif trop faible' if not group['evaluated']
                       else 'conforme' if group['accepted'] else 'REJET : sous-représentée')
            logging.info(
                '%s — %s %d : %d/%d étoiles retrouvées (%.2f %%) ; '
                'minimum %.2f %% ; %s',
                label, kind, group['index'], group['matched_count'],
                group['reference_count'], 100 * group['retention'],
                100 * minimum, verdict,
            )
        if 'missing_valid_brightness' in representation['reasons']:
            logging.info('%s — UNKNOWN : amplitudes absentes ou invalides ; '
                         'représentativité en flux non vérifiable', label)
    thresholds = quality.get('thresholds', {})
    if comparison.get('status') == 'validated' and 'min_gain' in thresholds:
        mean_gain = (1 - comparison['after_fwhm_px']['mean']
                     / comparison['before_fwhm_px']['mean'])
        median_gain = 1 - comparison['paired_ratio']['median']
        for name, gain in [('moyen', mean_gain), ('médian apparié', median_gain)]:
            logging.info('%s — gain %s : %+.4f %% ; minimum %.4f %% ; %s',
                         label, name, 100 * gain, 100 * thresholds['min_gain'],
                         'conforme' if gain >= thresholds['min_gain'] else 'REJET : gain insuffisant')
        roundness_loss = (comparison['before_roundness']['mean']
                          - comparison['after_roundness']['mean'])
        logging.info('%s — perte de rondeur : %+.5f ; maximum %.5f ; %s',
                     label, roundness_loss, thresholds['roundness_tolerance'],
                     'conforme' if roundness_loss <= thresholds['roundness_tolerance'] else 'REJET')
    if artifacts and 'max_noise_ratio' in thresholds:
        for name, value, limit in [
            ('rapport de bruit après/avant', artifacts['max_noise_ratio'], thresholds['max_noise_ratio']),
            ('fraction de nouveaux anneaux', artifacts['max_ring_fraction'], thresholds['max_ring_fraction']),
            ('fraction de halos sombres ajoutés', artifacts.get('max_dark_halo_fraction'),
             thresholds.get('max_dark_halo_fraction', .1)),
            ('fraction d’étoiles brillantes à anneau ajouté', artifacts.get('max_bright_ring_fraction'),
             thresholds.get('max_bright_ring_fraction', .1)),
            ('anneau médian des plus brillantes (σ)', artifacts.get('max_brightest_ring_sigma'),
             thresholds.get('max_brightest_ring_sigma', .5)),
            ('fraction d’étoiles brillantes à profil remontant', artifacts.get('max_ring_rebound_fraction'),
             thresholds.get('max_ring_rebound_fraction', .1)),
            ('remontée médiane des plus brillantes (σ)', artifacts.get('max_brightest_rebound_sigma'),
             thresholds.get('max_brightest_rebound_sigma', .5)),
            ('fraction d’étoiles brillantes à anneau aplati', artifacts.get('max_flat_ring_fraction'),
             thresholds.get('max_flat_ring_fraction', .1)),
            ('frange colorée ajoutée (médiane du quart brillant)', artifacts.get('max_chromatic_fringe'),
             thresholds.get('max_chromatic_fringe', .03)),
            ('copie décalée des étoiles (excès d’autocorrélation)',
             artifacts.get('max_stellar_ghost'), thresholds.get('max_stellar_ghost', .02)),
        ]:
            if value is None:
                logging.info('%s — %s : UNKNOWN ; échantillon fiable insuffisant', label, name)
            else:
                logging.info('%s — %s : %.5f ; maximum %.5f ; %s', label, name,
                             value, limit, 'conforme' if value <= limit else 'REJET')
    peaks = artifacts.get('min_stellar_peak_ratio') if artifacts else None
    if artifacts and 'min_stellar_peak_ratio' in thresholds:
        if peaks is None:
            logging.info('%s — rapport des pics stellaires : UNKNOWN ; '
                         'échantillon fiable insuffisant', label)
        else:
            limit = thresholds['min_stellar_peak_ratio']
            logging.info('%s — rapport des pics stellaires (médiane du quart brillant) : '
                         '%.5f ; minimum %.5f ; %s', label, peaks, limit,
                         'conforme' if peaks >= limit else 'REJET : pics en baisse')
    flux = quality.get('criteria', {}).get('stellar_flux_loss')
    if flux:
        if flux.get('value') is None:
            logging.info('%s — variation du flux stellaire : UNKNOWN ; non mesurée', label)
        else:
            logging.info('%s — variation du flux stellaire (canal le plus bas) : %+.2f %% ; '
                         'perte maximale %.2f %% ; %s', label, 100 * flux['value'],
                         -100 * flux['threshold'],
                         'REJET : perte significative' if flux['status'] == 'FAIL'
                         else 'conforme' if flux['status'] == 'PASS' else 'UNKNOWN')


def assess_quality(
    comparison: JSONReport,
    artifacts: JSONReport,
    *,
    min_gain: float = 0.02,
    max_noise: float = 1.15,
    max_rings: float = 0.1,
    roundness_tolerance: float = 0.01,
    max_dark_halos: float = 0.1,
    max_bright_rings: float = 0.1,
    max_brightest_ring_sigma: float = 0.5,
    max_ring_rebounds: float = 0.1,
    max_brightest_rebound_sigma: float = 0.5,
    max_flat_rings: float = 0.1,
    max_chromatic_fringe: float = 0.03,
    max_stellar_ghost: float = 0.02,
    min_stellar_peak_ratio: float = 1.0,
) -> JSONReport:
    """Sépare efficacité et artefacts pour piloter l'arrêt de la recherche de pas.

    ``max_dark_halos`` borne la fraction d'étoiles entourées d'un halo plus
    sombre que le ciel ajouté par le moteur, ``max_bright_rings`` celle des
    étoiles brillantes entourées d'un anneau brillant ajouté, et
    ``max_brightest_ring_sigma`` l'anneau médian des étoiles les plus
    brillantes (StellarHaloProcessor, seuils en σ du ciel).
    ``max_ring_rebounds`` et ``max_brightest_rebound_sigma`` bornent de même
    la remontée du profil après un creux (anneau fin bordant un disque
    sombre). ``max_flat_rings`` borne la fraction d'étoiles brillantes dont
    l'anneau proche a perdu plus de la moitié de son grain (anneau lisse au
    niveau du ciel). ``max_chromatic_fringe`` borne l'écart de teinte ajouté
    au bord des étoiles brillantes (ChromaticFringeProcessor, sans unité) ;
    0,03 sépare la déconvolution Siril (≤ 0,006) de Richardson-Lucy canal par
    canal (≥ 0,047 dès 2 itérations, franges visibles). Les motifs
    ``dark_halos``, ``bright_rings``, ``ring_rebounds``, ``flat_rings`` et
    ``chromatic_fringes`` sont des artefacts : ils arrêtent la montée du pas.
    ``max_stellar_ghost`` borne l'excès d'autocorrélation du champ d'étoiles
    (copie décalée de chaque étoile, StellarGhostProcessor) : 0,02 borne
    les sorties saines mesurées (≤ 0,0199) ; une copie faible de rl de
    Siril 1.4.6 reste dessous (0,0143).
    ``min_stellar_peak_ratio`` exige que le pic médian du quart brillant ne
    baisse pas : une netteté qui conserve le flux le fait monter, une copie
    le fait le plus souvent baisser (≤ 0,9943 sur le second jeu ; jusqu'à
    1,008 sur le premier, rejetées par l'excès). Les motifs
    ``stellar_ghosts`` et ``stellar_peak_loss`` sont des artefacts.
    Une
    mesure absente (aucune étoile jugeable) reste UNKNOWN dans les critères,
    sans bloquer.

    Une perte significative de flux stellaire (``stellar_flux_loss``, voir
    :func:`stellar_flux_loss`) bloque toujours la netteté et compte comme
    artefact : un affinement obtenu en retirant la lumière des étoiles n'est
    pas une restauration. Un gain de flux reste diagnostique, sauf si
    ``stellar_flux.blocking`` (``--quality-enforce-diffuse``) rend le critère
    bilatéral bloquant (motif ``stellar_flux_change``).
    """
    if comparison["status"] != "validated":
        return dict(
            accepted=False, artifact_failure=False, reasons=[comparison.get("status", "insufficient_matches")]
        )
    reasons = []
    before, after = comparison["before_fwhm_px"], comparison["after_fwhm_px"]
    if (
        after["mean"] > before["mean"] * (1 - min_gain)
        or comparison["paired_ratio"]["median"] > 1 - min_gain
    ):
        reasons.append("insufficient_sharpening")
    rb = comparison["before_roundness"]["mean"]
    ra = comparison["after_roundness"]["mean"]
    if ra < rb - roundness_tolerance:
        reasons.append("roundness_degraded")
    if artifacts["max_noise_ratio"] is not None and artifacts["max_noise_ratio"] > max_noise:
        reasons.append("noise_amplification")
    if artifacts["max_ring_fraction"] is None:
        reasons.append("rings_unknown")
    elif artifacts["max_ring_fraction"] > max_rings:
        reasons.append("stellar_rings")
    halos = artifacts.get("max_dark_halo_fraction")
    if halos is not None and halos > max_dark_halos:
        reasons.append("dark_halos")
    rings = artifacts.get("max_bright_ring_fraction")
    brightest = artifacts.get("max_brightest_ring_sigma")
    if ((rings is not None and rings > max_bright_rings)
            or (brightest is not None and brightest > max_brightest_ring_sigma)):
        reasons.append("bright_rings")
    rebounds = artifacts.get("max_ring_rebound_fraction")
    brightest_rebound = artifacts.get("max_brightest_rebound_sigma")
    if ((rebounds is not None and rebounds > max_ring_rebounds)
            or (brightest_rebound is not None
                and brightest_rebound > max_brightest_rebound_sigma)):
        reasons.append("ring_rebounds")
    flat = artifacts.get("max_flat_ring_fraction")
    if flat is not None and flat > max_flat_rings:
        reasons.append("flat_rings")
    fringe = artifacts.get("max_chromatic_fringe")
    if fringe is not None and fringe > max_chromatic_fringe:
        reasons.append("chromatic_fringes")
    ghost = artifacts.get("max_stellar_ghost")
    if ghost is not None and ghost > max_stellar_ghost:
        reasons.append("stellar_ghosts")
    peaks = artifacts.get("min_stellar_peak_ratio")
    if peaks is not None and peaks < min_stellar_peak_ratio:
        reasons.append("stellar_peak_loss")
    if stellar_flux_loss(artifacts)["status"] == "FAIL":
        reasons.append("stellar_flux_loss")
    artifact_failure = any(
        r in reasons
        for r in ("roundness_degraded", "noise_amplification", "stellar_rings", "dark_halos",
                  "bright_rings", "ring_rebounds", "flat_rings", "chromatic_fringes",
                  "stellar_ghosts", "stellar_peak_loss", "stellar_flux_loss")
    )
    diffuse = artifacts.get('diffuse', {})
    if artifacts.get('stellar_flux', {}).get('blocking') and artifacts['stellar_flux'].get('status') == 'FAIL':
        reasons.append('stellar_flux_change')
        artifact_failure = True
    if diffuse.get('blocking') and diffuse.get('status') == 'FAIL':
        reasons.append('diffuse_signal_loss')
        artifact_failure = True
    return dict(
        criteria=quality_criteria(comparison, artifacts, min_gain, max_noise, max_rings,
                                  max_dark_halos, max_bright_rings, max_brightest_ring_sigma,
                                  max_ring_rebounds, max_brightest_rebound_sigma,
                                  max_flat_rings, max_chromatic_fringe,
                                  max_stellar_ghost, min_stellar_peak_ratio),
        accepted=not reasons,
        artifact_failure=artifact_failure,
        reasons=reasons,
        thresholds=dict(
            min_gain=min_gain,
            max_noise_ratio=max_noise,
            max_ring_fraction=max_rings,
            roundness_tolerance=roundness_tolerance,
            max_dark_halo_fraction=max_dark_halos,
            max_bright_ring_fraction=max_bright_rings,
            max_brightest_ring_sigma=max_brightest_ring_sigma,
            max_ring_rebound_fraction=max_ring_rebounds,
            max_brightest_rebound_sigma=max_brightest_rebound_sigma,
            max_flat_ring_fraction=max_flat_rings,
            max_chromatic_fringe=max_chromatic_fringe,
            max_stellar_ghost=max_stellar_ghost,
            min_stellar_peak_ratio=min_stellar_peak_ratio,
        ),
    )


def selection_score_details(
    comparison: JSONReport, artifacts: JSONReport, sharpen: bool = True,
) -> JSONReport:
    """Décompose le score de sélection des restaurations (chaînes et essais de netteté).

    ``2·(1 − ratio FWHM moyen) + 2·(1 − ratio FWHM médian) + max(0, gain de
    bruit utile) − 0,2·anneaux − 0,2·max(0, ratio de bruit − 1)``. Les ratios
    FWHM sont après/avant, positifs ; gains et fractions sans unité. Les
    termes FWHM ne comptent qu'avec ``sharpen``. Un gain de bruit utile
    absent contribue zéro sans être présenté comme une mesure nulle.

    Le score dépend de l'image de comparaison : pour une chaîne, l'image
    d'origine ; pour un essai de netteté, son entrée, dont le bruit n'est
    généralement pas réduit (gain utile nul, seule la pénalité de bruit
    au-delà de 1 joue).

    Parameters
    ----------
    comparison : dict
        Comparaison stellaire validée (``after_fwhm_px``, ``before_fwhm_px``,
        ``paired_ratio``).
    artifacts : dict
        Rapport d'artefacts (``max_ring_fraction`` mesuré,
        ``max_noise_ratio`` et ``noise.proven_gain`` éventuellement absents).

    Returns
    -------
    dict
        Formule, mesures, contributions et ``total``.
    """
    mean = comparison["after_fwhm_px"]["mean"] / comparison["before_fwhm_px"]["mean"]
    median = comparison["paired_ratio"]["median"]
    gain = (artifacts.get("noise") or {}).get("proven_gain")
    rings = artifacts["max_ring_fraction"]
    noise = artifacts.get("max_noise_ratio")
    score = 2 * (1 - mean) + 2 * (1 - median) if sharpen else 0
    score += max(0, gain) if gain is not None else 0
    score -= 0.2 * rings
    score -= 0.2 * max(0, noise - 1) if noise is not None else 0
    return dict(
        formula="2*(1-ratio_FWHM_moyenne) + 2*(1-ratio_FWHM_mediane) "
                "+ max(0,gain_bruit_utile) - 0.2*anneaux "
                "- 0.2*max(0,ratio_bruit-1) ; termes FWHM seulement avec netteté",
        fwhm_mean_ratio=mean, fwhm_median_ratio=median,
        useful_noise_gain=gain, max_ring_fraction=rings, max_noise_ratio=noise,
        contributions=dict(
            fwhm_mean=2 * (1 - mean) if sharpen else 0,
            fwhm_median=2 * (1 - median) if sharpen else 0,
            useful_noise_gain=max(0, gain) if gain is not None else 0,
            rings=-0.2 * rings,
            excess_noise=-0.2 * max(0, noise - 1) if noise is not None else 0,
        ),
        total=float(score),
    )


def stellar_flux_loss(artifacts: JSONReport) -> JSONReport:
    """Juge la seule perte de flux stellaire, à partir du critère ``stellar_flux``.

    ``StellarFluxProcessor`` fournit par canal la variation relative médiane
    du flux d'ouverture (rayon 3 × FWHM, fond local soustrait), son
    intervalle bootstrap sur des blocs de 128 px et la tolérance
    ``quality_max_flux_loss`` (fraction, 0,05 par défaut). Un canal perd du
    flux quand la borne haute de son intervalle est sous ``-tolérance`` : la
    perte est alors significative, pas seulement probable.

    Parameters
    ----------
    artifacts : dict
        Rapport d'artefacts ; la clé ``stellar_flux`` peut manquer.

    Returns
    -------
    dict
        Critère ``FAIL`` si un canal perd du flux, ``PASS`` si chaque canal a
        un intervalle sans perte, ``UNKNOWN`` sinon (mesure absente ou trop
        peu de blocs). ``value`` est la variation médiane la plus basse des
        canaux mesurés et ``threshold`` la perte admise (négative).
    """
    from lib.restoration_quality import criterion

    channels = (artifacts.get('stellar_flux') or {}).get('per_channel') or []
    measured = [c for c in channels if c.get('interval') is not None and c.get('value') is not None]
    if not measured:
        return criterion('UNKNOWN', 'NOT_MEASURED')
    tolerance = float(measured[0]['threshold'])
    lost = any(c['interval'][1] < -c['threshold'] for c in measured)
    status = 'FAIL' if lost else 'PASS' if len(measured) == len(channels) else 'UNKNOWN'
    return criterion(status, 'STELLAR_FLUX_LOSS', value=float(min(c['value'] for c in measured)),
                     threshold=-tolerance, sample_count=len(measured))


def assess_denoising(
    comparison: JSONReport, artifacts: JSONReport, *, max_blur: float = 0.03,
) -> list[str]:
    """Liste les motifs de rejet du débruitage, communs aux moteurs Siril et IA.

    Exige une baisse du bruit sur chaque canal, sans flou stellaire excessif,
    perte de rondeur supérieure à 0,01 ni nouveaux anneaux sur plus de 10 %
    des étoiles contrôlées. max_blur est une augmentation relative de FWHM.
    """
    if not np.isfinite(max_blur) or not 0 <= max_blur <= 1:
        raise ValueError('Tolérance de flou entre 0 et 1 requise')
    if comparison['status'] != 'validated':
        return ['insufficient_matches']
    reasons = []
    mean_ratio = comparison['after_fwhm_px']['mean'] / comparison['before_fwhm_px']['mean']
    if max(mean_ratio, comparison['paired_ratio']['median']) > 1 + max_blur:
        reasons.append('stellar_blurring')
    if comparison['after_roundness']['mean'] < comparison['before_roundness']['mean'] - 0.01:
        reasons.append('roundness_degraded')
    if artifacts['max_noise_ratio'] is None:
        reasons.append('noise_unknown')
    elif artifacts['max_noise_ratio'] >= 1:
        reasons.append('no_noise_reduction')
    if artifacts.get('enforce_significance') and artifacts.get('noise', {}).get('status') != 'PASS':
        reasons.append('noise_gain_not_significant')
    if artifacts.get('diffuse', {}).get('blocking') and artifacts['diffuse'].get('status') == 'FAIL':
        reasons.append('diffuse_signal_loss')
    if artifacts.get('stellar_flux', {}).get('blocking') and artifacts['stellar_flux'].get('status') == 'FAIL':
        reasons.append('stellar_flux_change')
    if artifacts['max_ring_fraction'] is None:
        reasons.append('rings_unknown')
    elif artifacts['max_ring_fraction'] > 0.1:
        reasons.append('stellar_rings')
    return reasons


def quality_criteria(
    comparison: JSONReport, artifacts: JSONReport, min_gain: float = .02,
    max_noise: float = 1.15, max_rings: float = .1, max_dark_halos: float = .1,
    max_bright_rings: float = .1, max_brightest_ring_sigma: float = .5,
    max_ring_rebounds: float = .1, max_brightest_rebound_sigma: float = .5,
    max_flat_rings: float = .1, max_chromatic_fringe: float = .03,
    max_stellar_ghost: float = .02, min_stellar_peak_ratio: float = 1.0,
) -> JSONReport:
    """Expose PASS/FAIL/UNKNOWN et l’incertitude du gain stellaire par groupes.

    Le bootstrap spatial est diagnostique tant que sa calibration n’est pas
    établie. Les seuils stellaires historiques restent bloquants.
    """
    from lib.restoration_quality import criterion, bootstrap_interval

    noise = artifacts.get('max_noise_ratio')
    result = dict(
        noise=criterion('UNKNOWN' if noise is None else 'PASS' if noise <= max_noise else 'FAIL',
                        'NO_RELIABLE_SKY' if noise is None else 'NOISE_LIMIT',
                        value=noise, threshold=max_noise),
        rings=criterion('UNKNOWN' if artifacts['max_ring_fraction'] is None else 'PASS' if artifacts['max_ring_fraction'] <= max_rings else 'FAIL',
                        'RING_LIMIT', value=artifacts['max_ring_fraction'], threshold=max_rings),
        dark_halos=criterion(
            'UNKNOWN' if artifacts.get('max_dark_halo_fraction') is None
            else 'PASS' if artifacts['max_dark_halo_fraction'] <= max_dark_halos else 'FAIL',
            'NO_JUDGEABLE_STAR' if artifacts.get('max_dark_halo_fraction') is None
            else 'DARK_HALO_LIMIT',
            value=artifacts.get('max_dark_halo_fraction'), threshold=max_dark_halos),
        bright_rings=criterion(
            'UNKNOWN' if artifacts.get('max_bright_ring_fraction') is None
            else 'PASS' if artifacts['max_bright_ring_fraction'] <= max_bright_rings else 'FAIL',
            'NO_JUDGEABLE_STAR' if artifacts.get('max_bright_ring_fraction') is None
            else 'BRIGHT_RING_LIMIT',
            value=artifacts.get('max_bright_ring_fraction'), threshold=max_bright_rings),
        brightest_rings=criterion(
            'UNKNOWN' if artifacts.get('max_brightest_ring_sigma') is None
            else 'PASS' if artifacts['max_brightest_ring_sigma'] <= max_brightest_ring_sigma
            else 'FAIL',
            'NO_JUDGEABLE_STAR' if artifacts.get('max_brightest_ring_sigma') is None
            else 'BRIGHTEST_RING_LIMIT',
            value=artifacts.get('max_brightest_ring_sigma'), threshold=max_brightest_ring_sigma),
        ring_rebounds=criterion(
            'UNKNOWN' if artifacts.get('max_ring_rebound_fraction') is None
            else 'PASS' if artifacts['max_ring_rebound_fraction'] <= max_ring_rebounds else 'FAIL',
            'NO_JUDGEABLE_STAR' if artifacts.get('max_ring_rebound_fraction') is None
            else 'RING_REBOUND_LIMIT',
            value=artifacts.get('max_ring_rebound_fraction'), threshold=max_ring_rebounds),
        brightest_rebounds=criterion(
            'UNKNOWN' if artifacts.get('max_brightest_rebound_sigma') is None
            else 'PASS' if artifacts['max_brightest_rebound_sigma'] <= max_brightest_rebound_sigma
            else 'FAIL',
            'NO_JUDGEABLE_STAR' if artifacts.get('max_brightest_rebound_sigma') is None
            else 'BRIGHTEST_REBOUND_LIMIT',
            value=artifacts.get('max_brightest_rebound_sigma'),
            threshold=max_brightest_rebound_sigma),
        flat_rings=criterion(
            'UNKNOWN' if artifacts.get('max_flat_ring_fraction') is None
            else 'PASS' if artifacts['max_flat_ring_fraction'] <= max_flat_rings else 'FAIL',
            'NO_JUDGEABLE_STAR' if artifacts.get('max_flat_ring_fraction') is None
            else 'FLAT_RING_LIMIT',
            value=artifacts.get('max_flat_ring_fraction'), threshold=max_flat_rings),
        chromatic_fringes=criterion(
            'UNKNOWN' if artifacts.get('max_chromatic_fringe') is None
            else 'PASS' if artifacts['max_chromatic_fringe'] <= max_chromatic_fringe else 'FAIL',
            'NO_JUDGEABLE_STAR' if artifacts.get('max_chromatic_fringe') is None
            else 'CHROMATIC_FRINGE_LIMIT',
            value=artifacts.get('max_chromatic_fringe'), threshold=max_chromatic_fringe),
        stellar_ghosts=criterion(
            'UNKNOWN' if artifacts.get('max_stellar_ghost') is None
            else 'PASS' if artifacts['max_stellar_ghost'] <= max_stellar_ghost else 'FAIL',
            'NO_MATCHED_STAR' if artifacts.get('max_stellar_ghost') is None
            else 'STELLAR_GHOST_LIMIT',
            value=artifacts.get('max_stellar_ghost'), threshold=max_stellar_ghost),
        stellar_peaks=criterion(
            'UNKNOWN' if artifacts.get('min_stellar_peak_ratio') is None
            else 'PASS' if artifacts['min_stellar_peak_ratio'] >= min_stellar_peak_ratio
            else 'FAIL',
            'NO_JUDGEABLE_STAR' if artifacts.get('min_stellar_peak_ratio') is None
            else 'STELLAR_PEAK_LIMIT',
            value=artifacts.get('min_stellar_peak_ratio'), threshold=min_stellar_peak_ratio),
        diffuse=artifacts.get('diffuse', criterion('UNKNOWN', 'LEGACY_MODE')),
        stellar_flux_loss=stellar_flux_loss(artifacts),
    )
    if comparison.get('status') == 'validated':
        mean = 1 - comparison['after_fwhm_px']['mean'] / comparison['before_fwhm_px']['mean']
        median = 1 - comparison['paired_ratio']['median']
        loss = comparison['before_roundness']['mean'] - comparison['after_roundness']['mean']
        result['fwhm_mean'] = criterion('PASS' if mean >= min_gain else 'FAIL', 'FWHM_GAIN', value=mean, threshold=min_gain)
        result['fwhm_median'] = criterion('PASS' if median >= min_gain else 'FAIL', 'FWHM_GAIN', value=median, threshold=min_gain)
        result['roundness'] = criterion('PASS' if loss <= .01 else 'FAIL', 'ROUNDNESS_LOSS', value=loss, threshold=.01)
    pairs = comparison.get('pairs', [])
    groups = {}
    for pair in pairs:
        if 'ratio_after_before' not in pair:
            continue
        # Blocs de 128 pixels : étoiles proches non considérées indépendantes.
        key = int(pair['x_before'] // 128), int(pair['y_before'] // 128)
        groups.setdefault(key, []).append(1 - pair['ratio_after_before'])
    gains = np.array([np.median(values) for values in groups.values()])
    if len(gains) >= 4:
        lo, hi = bootstrap_interval(gains)
        result['fwhm_significance'] = dict(criterion(
            'PASS' if lo >= min_gain else 'UNKNOWN', 'GROUP_BOOTSTRAP',
            value=float(np.median(gains)), threshold=min_gain,
            uncertainty=(hi - lo) / 2, sample_count=len(gains)), interval=[lo, hi])
    else:
        result['fwhm_significance'] = criterion('UNKNOWN', 'TOO_FEW_STAR_GROUPS', sample_count=len(gains))
    return result


def denoising_criteria(
    comparison: JSONReport, artifacts: JSONReport, max_blur: float = .03,
) -> JSONReport:
    """Décrit séparément les contrôles de débruitage et leurs mesures absentes."""
    from lib.restoration_quality import criterion

    if comparison.get('status') != 'validated':
        return dict(stars=comparison.get('criterion', criterion('UNKNOWN', 'INSUFFICIENT_MATCHES')))
    ratio = max(comparison['after_fwhm_px']['mean'] / comparison['before_fwhm_px']['mean'],
                comparison['paired_ratio']['median'])
    loss = comparison['before_roundness']['mean'] - comparison['after_roundness']['mean']
    noise, rings = artifacts['max_noise_ratio'], artifacts['max_ring_fraction']
    return dict(
        stars=comparison.get('criterion', criterion('PASS', 'VALIDATED_MATCHES')),
        blur=criterion('PASS' if ratio <= 1 + max_blur else 'FAIL', 'STELLAR_BLUR',
                       value=ratio - 1, threshold=max_blur),
        roundness=criterion('PASS' if loss <= .01 else 'FAIL', 'ROUNDNESS_LOSS',
                            value=loss, threshold=.01),
        noise=criterion('UNKNOWN' if noise is None else 'PASS' if noise < 1 else 'FAIL',
                        'NO_RELIABLE_SKY' if noise is None else 'NOISE_REDUCTION', value=noise, threshold=1),
        useful_noise_gain=artifacts.get('noise', criterion('UNKNOWN', 'LEGACY_MODE')),
        rings=criterion('UNKNOWN' if rings is None else 'PASS' if rings <= .1 else 'FAIL',
                        'RINGS', value=rings, threshold=.1),
        diffuse=artifacts.get('diffuse', criterion('UNKNOWN', 'LEGACY_MODE')),
        stellar_flux=artifacts.get('stellar_flux', criterion('UNKNOWN', 'LEGACY_MODE')),
    )
