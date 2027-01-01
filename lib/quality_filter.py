"""Sélection et pondération des poses à partir des mesures de qualité Siril.

Les critères sont indépendants de la décision d’utiliser le Drizzle.
Voir docs/scripts/lightProcess/filter/stacking/IMAGE_SELECTION.md pour les seuils et leurs valeurs par défaut.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from pathlib import Path

import numpy as np
from astropy.io import fits

from lib.siril import SequenceImage, SirilSequence
from lib.type_defs import ConfigMap, JSONReport, JSONValue


def filter_registration_geometry(
    sequence: SirilSequence,
    allowed_numbers: set[int] | None = None,
    min_scale: float = 0.5,
    max_scale: float = 2.0,
) -> JSONReport:
    """Reject gross registration failures before resampling a same-scale sequence.

    Local singular values allow genuine rotations (including 180 degrees), but
    reject mirrored, collapsed or excessively stretched transforms. Check both
    center and corners for projective transforms.
    """
    reference = sequence.images[int(sequence.header[6])]
    reference_header = fits.getheader(reference.filename)
    reference_width, reference_height = (
        reference_header["NAXIS1"],
        reference_header["NAXIS2"],
    )
    before = sum(image.included for image in sequence.images)
    rejected = []
    for index, image in enumerate(sequence.images):
        if not image.included:
            continue
        reason = None
        if allowed_numbers is not None and image.number not in allowed_numbers:
            reason = "image exclue par la sélection précédente"
        registration = image.registration()
        if reason is None and not registration.valid:
            reason = "mesures ou transformation invalides"
        if reason is None:
            header = fits.getheader(image.filename)
            w, h = header["NAXIS1"], header["NAXIS2"]
            points = np.array(
                [
                    [0, 0],
                    [w - 1, 0],
                    [w - 1, h - 1],
                    [0, h - 1],
                    [(w - 1) / 2, (h - 1) / 2],
                ]
            )
            matrix = registration.homography / registration.homography[2, 2]
            projected = (matrix @ np.column_stack((points, np.ones(5))).T).T
            denominator = projected[:, 2]
            if np.min(denominator) <= 1e-8:
                reason = "projection singulière dans le champ"
            else:
                mapped = projected[:, :2] / denominator[:, None]
                for position, d in zip(mapped, denominator):
                    jacobian = (matrix[:2, :2] - np.outer(position, matrix[2, :2])) / d
                    scales = np.linalg.svd(jacobian, compute_uv=False)
                    if np.linalg.det(jacobian) <= 0:
                        reason = "inversion d’orientation"
                        break
                    if scales[-1] < min_scale or scales[0] > max_scale:
                        reason = f"échelles locales hors [{min_scale}, {max_scale}] : {scales.tolist()}"
                        break
                if reason is None and (
                    mapped[:4, 0].max() < 0
                    or mapped[:4, 0].min() > reference_width - 1
                    or mapped[:4, 1].max() < 0
                    or mapped[:4, 1].min() > reference_height - 1
                ):
                    reason = "champ transformé entièrement hors du cadre de référence"
        if reason is not None:
            image.included = False
            rejected.append(
                dict(
                    index=index,
                    number=image.number,
                    filename=str(image.filename),
                    reason=reason,
                )
            )
            logging.info(
                "Rejet alignement : %s ; indice %d, fichier %d ; %s",
                image.filename,
                index,
                image.number,
                reason,
            )
    remaining = sum(image.included for image in sequence.images)
    logging.info(
        "Contrôle géométrique — %s : %d entrée(s) retirée(s), %d/%d restante(s)",
        sequence.path.name,
        len(rejected),
        remaining,
        before,
    )
    sequence.write()
    return dict(
        sequence=str(sequence.path),
        rejected=rejected,
        remaining=remaining,
        min_scale=min_scale,
        max_scale=max_scale,
    )


def star_count_bounds(sample: np.ndarray, raw: str) -> tuple[float, float]:
    """Return median and symmetric tolerance for finite star counts."""
    median = float(np.median(sample))
    coefficient = float(raw[:-1] if raw.endswith(("k", "%")) else raw)
    if not np.isfinite(coefficient) or coefficient < 0:
        raise ValueError(
            "Tolérance du nombre d’étoiles invalide : valeur finie positive ou nulle requise"
        )
    if raw.endswith("k"):
        tolerance = coefficient * 1.4826 * float(np.median(abs(sample - median)))
    elif raw.endswith("%"):
        tolerance = coefficient * median / 100
    else:
        tolerance = coefficient
    return median, tolerance


def quality_mask(
    rows: Sequence[SequenceImage | tuple[np.ndarray, np.ndarray]],
    cfg: ConfigMap,
    included: Sequence[bool] | np.ndarray | None = None,
    audit: list[JSONReport] | None = None,
) -> np.ndarray:
    """Sélectionne les poses et trace chaque décision effective si demandé.

    ``audit`` reçoit un enregistrement par pose, dans l'ordre des entrées, avec
    ses mesures et les contrôles successifs. Un filtre désactivé est DISABLED ;
    une pose déjà exclue est SKIPPED, jamais présentée comme réévaluée. Les
    seuils sont ceux calculés sur les survivantes au moment du contrôle.
    Le masque et l'ordre historique des filtres restent inchangés.
    """
    if not rows:
        raise ValueError("Aucune transformation disponible")
    values = np.array(
        [r.registration().values if hasattr(r, "registration") else r[0] for r in rows]
    )
    if audit is not None:
        audit.clear()
        for index, row in enumerate(rows):
            measurements = {
                name: float(values[index, column]) if np.isfinite(values[index, column]) else None
                for name, column in [('fwhm', 0), ('weighted_fwhm', 1),
                                     ('roundness', 2), ('nbstars', 5)]
            }
            audit.append(dict(
                sequence_index=index,
                source=str(row.processing_path.resolve()) if hasattr(row, 'processing_path') else None,
                number=int(row.number) if hasattr(row, 'number') else index + 1,
                measurements=measurements, checks=[], reasons=[],
            ))

    def trace(
        criterion: str, active: np.ndarray, column: int | None,
        rule: str, threshold: JSONValue = None, *, enabled: bool = True,
        ranks: dict[int, int] | None = None,
    ) -> None:
        """Enregistre le verdict après mise à jour du masque, sans le modifier."""
        if audit is None:
            return
        for index, frame in enumerate(audit):
            status = ('DISABLED' if not enabled else 'SKIPPED' if not active[index]
                      else 'PASS' if mask[index] else 'FAIL')
            value = (float(values[index, column]) if column is not None
                     and np.isfinite(values[index, column]) else None)
            check = dict(criterion=criterion, status=status, rule=rule,
                         value=value, threshold=threshold)
            if ranks is not None:
                check['rank'] = ranks.get(index)
            frame['checks'].append(check)
            if status == 'FAIL':
                frame['reasons'].append(criterion)
            frame['status'] = 'accepted' if mask[index] else 'rejected'

    mask = np.isfinite(values).all(axis=1) & (values[:, 0] > 0)
    if included is not None:
        mask &= np.asarray(included, dtype=bool)
    trace('registration_validity', np.ones(len(rows), dtype=bool), None,
          'Mesures finies, FWHM positive et pose incluse après contrôle géométrique')
    if audit is not None:
        for index, frame in enumerate(audit):
            frame['checks'][0]['inputs'] = dict(
                finite_measurements=bool(np.isfinite(values[index]).all()),
                positive_fwhm=bool(values[index, 0] > 0),
                included=bool(included[index]) if included is not None else True,
                registration_valid=bool(rows[index].registration().valid)
                if hasattr(rows[index], 'registration') else None,
            )
    logging.info(
        "Sélection qualité — mesures valides : %d image(s) retirée(s), %d/%d restante(s)",
        len(rows) - int(mask.sum()),
        int(mask.sum()),
        len(rows),
    )
    max_fwhm = float(cfg.get("max_fwhm", 0) or 0)
    if not np.isfinite(max_fwhm) or max_fwhm < 0:
        raise ValueError(
            "Plafond FWHM invalide : valeur finie positive ou nulle requise"
        )
    before = int(mask.sum())
    active = mask.copy()
    if max_fwhm > 0:
        mask &= values[:, 0] <= max_fwhm
        logging.info(
            "Sélection qualité — FWHM non pondérée : %d image(s) retirée(s), %d/%d restante(s) ; seuil <= %.3f pixels",
            before - int(mask.sum()),
            int(mask.sum()),
            before,
            max_fwhm,
        )
    else:
        logging.info(
            "Sélection qualité — FWHM non pondérée : filtre désactivé, 0 image(s) retirée(s), %d/%d restante(s)",
            before,
            before,
        )
    trace('max_fwhm', active, 0, 'value <= threshold', max_fwhm,
          enabled=max_fwhm > 0)
    labels = {
        "fwhm_filter": "FWHM pondérée",
        "fwhm_reject_percent": "FWHM proportionnelle",
        "roundness_filter": "rondeur",
        "nbstars_filter": "nombre d’étoiles",
    }
    for key, column, lower in [
        ("fwhm_filter", 1, False),
        ("fwhm_reject_percent", 1, False),
        ("roundness_filter", 2, True),
        ("nbstars_filter", 5, True),
    ]:
        raw = str(cfg.get(key, "none")).strip().lower()
        before = int(mask.sum())
        active = mask.copy()
        if key == "fwhm_reject_percent":
            percent = float(cfg.get(key, 0) or 0)
            if not np.isfinite(percent) or not 0 <= percent <= 95:
                raise ValueError("Pourcentage de rejet FWHM invalide")
            if percent == 0:
                logging.info(
                    "Sélection qualité — FWHM proportionnelle : filtre désactivé, 0 image(s) retirée(s), %d/%d restante(s)",
                    before,
                    before,
                )
            else:
                indices = np.flatnonzero(mask)
                keep = min(before, max(2, int(np.ceil(before * (1 - percent / 100)))))
                ordered = indices[np.argsort(values[indices, column], kind="stable")]
                rejected = ordered[keep:]
                mask[rejected] = False
                logging.info(
                    "Sélection qualité — FWHM proportionnelle : %d image(s) retirée(s), %d/%d restante(s) ; rejet %.3f%%",
                    before - keep,
                    keep,
                    before,
                    percent,
                )
            trace(key, active, column, 'stable_rank <= retained_count',
                  dict(percent=percent, retained_count=keep if percent else before),
                  enabled=percent > 0,
                  ranks={int(index): rank for rank, index in enumerate(ordered, 1)} if percent else None)
            continue
        if raw in ("none", "off", "false", "0", ""):
            logging.info(
                "Sélection qualité — %s : filtre désactivé, 0 image(s) retirée(s), %d/%d restante(s)",
                labels[key],
                before,
                before,
            )
            trace(key, active, column, 'Filtre désactivé', enabled=False)
            continue
        sample = values[mask, column]
        if not len(sample):
            logging.info(
                "Sélection qualité — %s : aucune image à évaluer, 0 image(s) retirée(s), 0/0 restante(s)",
                labels[key],
            )
            trace(key, active, column, 'Aucune pose survivante')
            continue
        if key == "nbstars_filter":
            median, tolerance = star_count_bounds(sample, raw)
            mask &= abs(values[:, column] - median) <= tolerance
            logging.info(
                "Sélection qualité — %s : %d image(s) retirée(s), %d/%d restante(s) ; médiane=%.3f, tolérance=%.3f, plage=[%.3f, %.3f]",
                labels[key],
                before - int(mask.sum()),
                int(mask.sum()),
                before,
                median,
                tolerance,
                median - tolerance,
                median + tolerance,
            )
            trace(key, active, column, 'lower <= value <= upper',
                  dict(median=median, tolerance=tolerance,
                       lower=median - tolerance, upper=median + tolerance))
            continue
        if raw.endswith("k"):
            median = np.median(sample)
            sigma = 1.4826 * np.median(abs(sample - median))
            limit = median + (-1 if lower else 1) * float(raw[:-1]) * sigma
        elif raw.endswith("%"):
            percent = float(raw[:-1])
            if not 0 < percent <= 100:
                raise ValueError("Pourcentage de sélection invalide")
            limit = np.percentile(sample, 100 - percent if lower else percent)
        else:
            limit = float(raw)
        mask &= values[:, column] >= limit if lower else values[:, column] <= limit
        logging.info(
            "Sélection qualité — %s : %d image(s) retirée(s), %d/%d restante(s) ; seuil %s %.3f",
            labels[key],
            before - int(mask.sum()),
            int(mask.sum()),
            before,
            ">=" if lower else "<=",
            limit,
        )
        trace(key, active, column, 'value >= threshold' if lower else 'value <= threshold',
              float(limit) if np.isfinite(limit) else None)
    return mask


# Allongement cohérent maximal d'une pose : 1,32 correspond à une rondeur de
# 0,65 mesurée indépendamment (moments d'ordre deux des pixels du cœur, > 20 %
# du pic), sous laquelle les étoiles sont visiblement allongées. Sans
# dimension, il ne dépend ni de la focale ni de l'échantillonnage.
MAX_COHERENT_ELONGATION = 1.32
# Quand même la meilleure pose retenue dépasse le plafond, l'allongement est
# commun à la série, de cause non déterminée (défaut fixe de l'instrument,
# dispersion atmosphérique ou traînée de suivi présente sur toutes les poses) :
# rejeter viderait la sélection. Le plafond est relevé à cette pose plus cette
# marge, qui garde les poses voisines et écarte celles qui s'en écartent.
ELONGATION_CAP_MARGIN = 0.05
# Plafond relevé : l'allongement étant commun, le rapport des axes baisse quand
# la turbulence empire, et la « meilleure » pose est souvent la plus floue. Une
# pose n'est alors pas rejetée par le plafond si une pose retenue du même
# groupe a ses deux axes au moins aussi grands et une part anisotrope
# (λ1 − λ2) au moins égale, à cette tolérance relative près sur cette part.
ELONGATION_DOMINANCE_TOLERANCE = 0.10


def _dewindowed_axes(frame: JSONReport) -> tuple[float, float] | None:
    """Valeurs propres λ1 ≥ λ2 de la pose, corrigées de la fenêtre gaussienne.

    Les moments sont pondérés par une gaussienne de dispersion σw : pour une
    étoile gaussienne de covariance C, on mesure (C⁻¹ + σw⁻² I)⁻¹. On inverse
    cette relation sur les valeurs propres déduites de la taille médiane
    (√tr) et de l'ellipticité médiane. Rend None sans ces mesures, ou si une
    valeur propre atteint σw² (correction instable).
    """
    try:
        size, window = float(frame["size"]), float(frame["window_sigma_native"])
        e = min(float(np.hypot(frame["e1"], frame["e2"])), 1 - 1e-12)
    except (KeyError, TypeError, ValueError):
        return None
    if not (np.isfinite(size) and np.isfinite(window) and size > 0 and window > 0):
        return None
    corrected = []
    for measured in (size**2 * (1 + e) / 2, size**2 * (1 - e) / 2):
        inverse = 1 / measured - 1 / window**2
        if inverse <= 0:
            return None
        corrected.append(1 / inverse)
    return corrected[0], corrected[1]


def _dominating_frame(
    frame: JSONReport, candidates: Sequence[JSONReport]
) -> JSONReport | None:
    """Pose retenue au moins aussi étalée sur les deux axes et aussi anisotrope."""
    axes = _dewindowed_axes(frame)
    if axes is None:
        return None
    for other in candidates:
        reference = _dewindowed_axes(other)
        if reference is None:
            continue
        if (
            reference[0] >= axes[0]
            and reference[1] >= axes[1]
            and (reference[0] - reference[1]) * (1 + ELONGATION_DOMINANCE_TOLERANCE)
            >= axes[0] - axes[1]
        ):
            return other
    return None


def coherent_elongation(e1: float, e2: float) -> float:
    """Rapport des axes porté par l'ellipticité médiane de la pose.

    Avec e = (λ1 − λ2)/(λ1 + λ2), le rapport des axes vaut
    √((1 + |e|)/(1 − |e|)). Calculé sur les médianes de e1 et e2, il reste
    proche de 1 si les étoiles sont allongées dans des directions dispersées
    (aberrations de champ) et suit l'allongement si elles le sont toutes dans
    le même sens (traînée, bougé).
    """
    norm = min(float(np.hypot(e1, e2)), 1 - 1e-12)
    return float(np.sqrt((1 + norm) / (1 - norm)))


def classify_stellar_profiles(
    measurements: list[JSONReport], cfg: ConfigMap, report: JSONReport | None = None
) -> JSONReport:
    """Set profile decisions using comparable frames and spatial consensus.

    Thresholds are computed once, before either profile criterion rejects.
    The median/MAD assumption is that defective exposures are a minority.
    Thresholds are stored once in each returned reference; frames carry only
    its reference_id. No per-frame copy of the limits is published. When
    given, report receives the coherent elongation ceiling and, if the series
    forced it up, the raised value, the best retained frame and the number of
    frames kept by the dominance guard (elongation_cap_readmitted, None
    without a raise). Only when the ceiling is raised, a frame rejected by the
    ceiling alone is kept if a frame retained after the ceiling, in the same
    comparison group, covers it (_dominating_frame); the kept frame gets
    elongation_cap_dominated_by, the number of that frame. Kept frames never
    serve as references for the others.
    """
    coefficient = float(cfg.get("stellar_profile_sigma", 3))
    if not np.isfinite(coefficient) or coefficient <= 0:
        raise ValueError("stellar_profile_sigma doit être fini et strictement positif")
    ceiling = float(cfg.get("stellar_profile_max_elongation", MAX_COHERENT_ELONGATION))
    if not np.isfinite(ceiling) or (ceiling != 0 and ceiling <= 1):
        raise ValueError("stellar_profile_max_elongation doit valoir 0 ou dépasser 1")
    groups = {}
    for frame in measurements:
        frame["reasons"] = []
        frame.pop("limits", None)
        frame.pop("reference_id", None)
        if frame["status"] == "measured":
            key = tuple(frame["group"])
            # Plate solving refines FOCALLEN per image: exact equality would
            # create a separate reference group for every exposure.
            for group in groups:
                focal, other = key[7], group[7]
                same_focal = focal == other or (
                    focal is not None
                    and other is not None
                    and np.isclose(float(focal), float(other), rtol=0.02, atol=0)
                )
                if key[:7] == group[:7] and key[8:] == group[8:] and same_focal:
                    key = group
                    break
            groups.setdefault(key, []).append(frame)
    group_of = {id(frame): key for key, frames in groups.items() for frame in frames}
    references = []
    for group, frames in groups.items():
        if len(frames) < 8:
            for frame in frames:
                frame["status"] = "insufficient_reference"
            continue
        reference = dict(reference_id=len(references) + 1, group=list(group), frames=len(frames))
        for key in ("r80", "elongation"):
            values = np.array([frame[key] for frame in frames])
            median = float(np.median(values))
            dispersion = float(1.4826 * np.median(abs(values - median)))
            floor = 1.25 * median if key == "r80" else 1.5
            reference[key] = dict(
                median=median,
                dispersion=dispersion,
                limit=max(median + coefficient * dispersion, floor),
            )
        references.append(reference)
        for frame in frames:
            limits = {key: reference[key]["limit"] for key in ("r80", "elongation")}
            frame["reference_id"] = reference["reference_id"]
            stars = frame["stars"]
            broad = [star for star in stars if star["r80"] > limits["r80"]]
            direction = np.array([frame["e1"], frame["e2"]])
            direction /= max(float(np.linalg.norm(direction)), 1e-12)
            elongated = []
            for star in stars:
                e = np.array([star["e1"], star["e2"]])
                # Ellipticity angle is twice the physical position angle.
                aligned = float(e @ direction) >= 0.5 * float(np.linalg.norm(e))
                if star["elongation"] > limits["elongation"] and aligned:
                    elongated.append(star)
            for reason, agreeing in [("r80", broad), ("elongation", elongated)]:
                frame[reason + "_fraction"] = len(agreeing) / len(stars)
                if (
                    len(agreeing) >= 0.6 * len(stars)
                    and len({s["sector"] for s in agreeing}) >= 3
                ):
                    frame["reasons"].append(reason)
            frame["status"] = "rejected" if frame["reasons"] else "accepted"
    # Plafond absolu : des poses traînées peuvent passer la limite relative,
    # qui exige 60 % d'étoiles hors seuil. Il s'applique aussi sans groupe de
    # référence. Si même la meilleure pose encore retenue le dépasse, il est
    # relevé pour ne pas vider la série ; le motif s'ajoute aussi à une pose
    # déjà rejetée par un autre critère.
    measured = []
    for frame in measurements:
        if "e1" in frame and "e2" in frame:
            frame["coherent_elongation"] = coherent_elongation(frame["e1"], frame["e2"])
            measured.append(frame)
    limit, best = ceiling, None
    retained = [frame["coherent_elongation"] for frame in measured
                if frame["status"] != "rejected" and np.isfinite(frame["coherent_elongation"])]
    if ceiling and retained and min(retained) > ceiling:
        best = min(retained)
        limit = best + ELONGATION_CAP_MARGIN
    previous_status = {}
    for frame in measured:
        frame.pop("elongation_cap_dominated_by", None)
        if limit and frame["coherent_elongation"] > limit:
            previous_status[id(frame)] = frame["status"]
            frame["reasons"].append("elongation_cap")
            frame["status"] = "rejected"
    readmitted = 0
    if best is not None:
        # Garde de dominance, seulement en régime relevé : comparaison aux
        # poses retenues après le plafond, dans le même groupe de référence.
        kept = [frame for frame in measured if frame["status"] != "rejected"]
        for frame in measured:
            if frame["reasons"] != ["elongation_cap"]:
                continue
            group = group_of.get(id(frame))
            dominating = _dominating_frame(
                frame, [other for other in kept if group_of.get(id(other)) == group]
            )
            if dominating is not None:
                frame["reasons"] = []
                frame["status"] = previous_status[id(frame)]
                frame["elongation_cap_dominated_by"] = dominating.get("number")
                readmitted += 1
    if report is not None:
        report["max_coherent_elongation"] = ceiling or None
        report["elongation_cap_raised_to"] = limit if best is not None else None
        report["best_coherent_elongation"] = best
        report["elongation_cap_readmitted"] = readmitted if best is not None else None
    return references


def _describe_elongation(frame: JSONReport, path: Path) -> None:
    """Ajoute orientation, motif dans le champ et axes du ciel d'une pose mesurée.

    Ces indices servent au seul diagnostic de cause ; un en-tête illisible ou
    sans WCS laisse simplement les axes du ciel absents.
    """
    from lib.elongation_diagnosis import field_terms, orientation, sky_axes

    if "e1" not in frame or "e2" not in frame:
        return
    frame["orientation"] = orientation(frame["e1"], frame["e2"])
    try:
        header = fits.getheader(path)
    except (OSError, ValueError, fits.VerifyError):
        return
    try:
        width, height = float(header["NAXIS1"]), float(header["NAXIS2"])
    except (KeyError, TypeError, ValueError, fits.VerifyError):
        return
    field = field_terms(frame.get("stars", []), width, height)
    if field is not None:
        frame["field"] = field
    sky = sky_axes(header)
    if sky is not None:
        frame["sky"] = sky


def filter_stellar_profiles(
    images: Sequence[SequenceImage], mask: np.ndarray, cfg: ConfigMap
) -> JSONReport:
    """Inspect independent survivors without targeting a particular star count.

    Log aggregate rejection counts at INFO and individual rejected files with
    their measurements at DEBUG. Preserve all details in the returned report.

    Parameters
    ----------
    images : Sequence[SequenceImage]
        Independent input frames with their native pixel paths.
    mask : np.ndarray
        Boolean selection updated in place when a profile is rejected.
    cfg : ConfigMap
        Filter activation and robust threshold settings.

    Returns
    -------
    JSONReport
        Measurements, thresholds, decisions and aggregate rejection counts.
    """
    from lib.elongation_diagnosis import diagnose_series
    from lib.stellar_quality import measure_stellar_profiles

    before = int(mask.sum())
    report = dict(
        schema_version=2, input_count=before,
        enabled=bool(cfg.get("stellar_profile_filter", True)), frames=[], references=[]
    )
    if not report["enabled"]:
        logging.info(
            "Sélection qualité — profils stellaires : filtre désactivé, 0 image(s) retirée(s), %d/%d restante(s)",
            before,
            before,
        )
        return report
    # Validate even when no exposure is available.
    classify_stellar_profiles([], cfg)
    indices = np.flatnonzero(mask)
    # A common broad window keeps moments comparable across the selection.
    widths = [images[i].registration().fwhm for i in indices]
    window = max(3.0, float(np.median(widths))) if widths else 3.0
    for position, index in enumerate(indices):
        image = images[index]
        logging.debug(
            "Profils stellaires %d/%d : %s", position + 1, before, image.processing_path
        )
        try:
            frame = measure_stellar_profiles(image, window)
        except (OSError, ValueError, np.linalg.LinAlgError) as exc:
            frame = dict(
                number=image.number,
                source=str(image.processing_path.resolve()),
                status="error",
                error=str(exc),
                stars=[],
            )
            logging.warning(
                "Profils stellaires non mesurés : %s ; %s", image.processing_path, exc
            )
        frame["sequence_index"] = int(index)
        _describe_elongation(frame, image.processing_path)
        report["frames"].append(frame)
    report["references"] = classify_stellar_profiles(report["frames"], cfg, report)
    report["elongation_diagnosis"] = diagnose_series(
        report["frames"], report["max_coherent_elongation"] or 0.0)
    if report["elongation_diagnosis"] is not None:
        evidence = report["elongation_diagnosis"]["evidence"]
        logging.info(
            "Sélection qualité — cause probable de l’allongement de %d pose(s) : %s",
            evidence["frames"], report["elongation_diagnosis"]["label"],
        )
    references = {reference["reference_id"]: reference for reference in report["references"]}
    ceiling = report["elongation_cap_raised_to"] or report["max_coherent_elongation"]
    if report["elongation_cap_raised_to"] is not None:
        logging.warning(
            "Sélection qualité — plafond d’allongement relevé de %.3f à %.3f : la "
            "meilleure pose retenue atteint %.3f ; allongement commun à la série "
            "(instrument, atmosphère ou suivi identique sur toutes les poses), cause "
            "probable : %s ; le stack peut rester allongé ; %d pose(s) au-delà "
            "conservée(s), ni plus étalée(s) ni plus anisotrope(s) qu'une pose retenue",
            report["max_coherent_elongation"],
            report["elongation_cap_raised_to"],
            report["best_coherent_elongation"],
            (report["elongation_diagnosis"] or {}).get("label", "indéterminée"),
            report["elongation_cap_readmitted"] or 0,
        )
    for reason, label in [
        ("r80", "étalement R80"),
        ("elongation", "allongement cohérent"),
        ("elongation_cap", "allongement au-delà du plafond"),
    ]:
        previous = int(mask.sum())
        for frame in report["frames"]:
            if reason in frame["reasons"] and mask[frame["sequence_index"]]:
                mask[frame["sequence_index"]] = False
                if reason == "elongation_cap":
                    logging.debug(
                        "Rejet profils stellaires — %s : %s ; allongement cohérent=%.3f, plafond=%.3f",
                        label, frame["source"], frame["coherent_elongation"], ceiling,
                    )
                    continue
                logging.debug(
                    "Rejet profils stellaires — %s : %s ; mesure=%.3f, seuil=%.3f, fraction=%.3f",
                    label,
                    frame["source"],
                    frame[reason],
                    references[frame["reference_id"]][reason]["limit"],
                    frame[reason + "_fraction"],
                )
        logging.info(
            "Sélection qualité — %s : %d image(s) retirée(s), %d/%d restante(s)",
            label,
            previous - int(mask.sum()),
            int(mask.sum()),
            previous,
        )
    report.update(
        rejected=before - int(mask.sum()),
        remaining=int(mask.sum()),
        inconclusive=sum(
            f["status"] not in ("accepted", "rejected") for f in report["frames"]
        ),
    )
    logging.info(
        "Sélection qualité — profils stellaires : %d image(s) retirée(s), %d/%d restante(s), %d non concluante(s)",
        report["rejected"],
        report["remaining"],
        before,
        report["inconclusive"],
    )
    return report


def apply_quality_weights(
    sequence: SirilSequence,
    records: list[JSONReport],
    cfg: ConfigMap,
    expand: bool = True,
) -> int:
    """Expand selected sequence entries, preserving original registration matrices.

    Integer multiplicities match the existing FWHM weighting convention. No
    interpolated image is measured and no duplicate contributes to diagnostics.
    With expand=False, only select entries and calculate planned multiplicities;
    materialize them after resampling to avoid processing the same pixels again.
    """
    extra_max = int(cfg.get("roundness_weight_max_extra", 1))
    if not 0 <= extra_max <= 8:
        raise ValueError("roundness_weight_max_extra doit être entre 0 et 8")
    enabled = cfg.get("roundness_weighted", False)
    roundness = [r["roundness"] for r in records]
    low, high = (min(roundness), max(roundness)) if roundness else (0, 0)
    fwhm_extra = int(cfg.get("fwhm_weight_max_extra", 1))
    if not 0 <= fwhm_extra <= 8:
        raise ValueError("fwhm_weight_max_extra doit être entre 0 et 8")
    fwhms = [r["fwhm"] for r in records]
    best, worst = (min(fwhms), max(fwhms)) if fwhms else (0, 0)
    accepted = {r["source"]: r for r in records}
    for record in records:
        quality = (record["roundness"] - low) / (high - low) if high > low else 0
        record["roundness_multiplicity"] = (
            1 + int(round(quality * extra_max)) if enabled else 1
        )
        fwhm_quality = (worst - record["fwhm"]) / (worst - best) if worst > best else 0
        record["fwhm_multiplicity"] = (
            1 + int(round(fwhm_quality * fwhm_extra))
            if cfg.get("fwhm_weighted", False) and len(records) > 2
            else 1
        )
        record["quality_multiplicity"] = (
            record["roundness_multiplicity"] * record["fwhm_multiplicity"]
        )
        record["effective_stack_entries"] = 0
    for image in list(sequence.images):
        record = accepted.get(str(image.processing_path.resolve()))
        image.included = bool(
            record is not None and image.included and image.registration().valid
        )
        if image.included:
            if expand:
                for _ in range(record["quality_multiplicity"] - 1):
                    sequence.duplicate(image)
            record["effective_stack_entries"] += record["quality_multiplicity"]
    sequence.write()
    effective = sum(r["effective_stack_entries"] for r in records)
    logging.info(
        "Pondération qualité après sélection : %d poses retenues -> %d entrées effectives",
        len(records),
        effective,
    )
    return effective


def materialize_quality_weights(
    sequence: SirilSequence,
    records: list[JSONReport],
    sources_by_number: dict[int, str],
    allowed: set[int],
) -> tuple[set[str], int]:
    """Repeat already registered FITS using the original, frozen quality weights."""
    accepted = {record["source"]: record for record in records}
    retained = set()
    for image in list(sequence.images):
        if not image.included:
            continue
        if image.number not in allowed:
            raise ValueError(
                f"Pose exclue réintroduite après rééchantillonnage : {image.number}"
            )
        source = sources_by_number[image.number]
        record = accepted[source]
        retained.add(source)
        for _ in range(record["quality_multiplicity"] - 1):
            sequence.duplicate(image)
    if not retained:
        raise ValueError("Aucune pose après rééchantillonnage")
    sequence.write()
    return retained, sum(image.included for image in sequence.images)
