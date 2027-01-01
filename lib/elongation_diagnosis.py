"""Diagnostic de la cause probable d'un allongement cohérent des poses.

Le plafond d'allongement écarte une pose dont les étoiles sont allongées
dans le même sens, sans savoir pourquoi. Ce module propose une cause
probable à partir de signatures mesurables, sans changer aucune décision :

- motif dans le champ : un mouvement (suivi, bougé) ou l'atmosphère
  allongent les étoiles de la même façon partout, alors qu'une aberration
  optique (collimation, inclinaison, courbure de champ) varie d'une région
  à l'autre ;
- orientation par rapport au ciel, quand l'en-tête porte un WCS, le lieu et
  la date : axe de l'ascension droite (erreur périodique, guidage), de la
  déclinaison (dérive, mise en station) ou verticale (dispersion
  atmosphérique) ;
- variabilité entre poses : un suivi défaillant change d'amplitude d'une
  pose à l'autre, un défaut fixe non ; un bougé ne touche que quelques poses.

Les seuils sont provisoires, choisis au vu de huit séries réelles dont trois
seulement ont des poses au-delà du plafond ; le diagnostic est un indice, pas
une preuve.
"""

from __future__ import annotations

import math
import warnings
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone

import numpy as np
from astropy.io.fits import VerifyError
from astropy.wcs import WCS

from lib.type_defs import JSONReport

# Part de la variation dans le champ au-delà de laquelle l'allongement est
# attribué à l'optique plutôt qu'à un mouvement ou à l'atmosphère.
FIELD_PATTERN_SHARE = 0.5
# Part des poses au plus pour parler de poses isolées (bougé, rafale).
ISOLATED_SHARE = 0.1
# Écart angulaire maximal à un axe du ciel pour lui attribuer l'allongement.
AXIS_TOLERANCE_DEG = 20.0
# Cohérence minimale des orientations pour une direction commune.
COMMON_ORIENTATION = 0.8
# Coefficients de variation de (allongement − 1) : stable en deçà, variable au-delà.
STABLE_VARIATION = 0.3
VARIABLE_VARIATION = 0.5

CAUSE_LABELS = {
    "optics": "optique : allongement variable dans le champ (collimation, "
              "inclinaison du capteur, courbure de champ)",
    "isolated": "poses isolées : bougé, rafale de vent ou incident de suivi ponctuel",
    "tracking_ra": "suivi en ascension droite : erreur périodique ou guidage",
    "tracking_dec": "suivi en déclinaison : dérive, mise en station ou jeu",
    "dispersion": "dispersion atmosphérique : allongement vers le zénith, cible basse",
    "tracking": "suivi : amplitude variable d'une pose à l'autre, direction constante",
    "fixed": "défaut fixe uniforme : astigmatisme, inclinaison ou collimation",
    "undetermined": "indéterminée",
}


def orientation(e1: float, e2: float) -> float:
    """Angle du grand axe, en degrés dans ]-90, 90], depuis +x vers +y."""
    return math.degrees(0.5 * math.atan2(e2, e1))


def axial_difference(first: float, second: float) -> float:
    """Écart entre deux orientations définies à 180° près, dans [0, 90]."""
    return abs((first - second + 90.0) % 180.0 - 90.0)


def field_terms(stars: Sequence[Mapping[str, float]], width: float, height: float) -> JSONReport | None:
    """Sépare l'ellipticité commune au champ de sa variation entre régions.

    Ajuste e = a + b r² e^{2iφ} autour du centre (b > 0 : allongement radial,
    b < 0 : tangentiel) et mesure la dispersion des médianes par secteur,
    corrigée du bruit de mesure. pattern_share = dispersion /
    (|a| + dispersion) ; proche de 0, l'allongement est le même partout.
    """
    sectors: dict[int, list[complex]] = {}
    ellipticities, positions = [], []
    for star in stars:
        if not all(key in star for key in ("e1", "e2", "x", "y", "sector")):
            return None
        value = complex(star["e1"], star["e2"])
        ellipticities.append(value)
        positions.append(complex(star["x"] - width / 2, star["y"] - height / 2))
        sectors.setdefault(int(star["sector"]), []).append(value)
    if len(ellipticities) < 12 or width <= 0 or height <= 0:
        return None
    e = np.array(ellipticities)
    z = np.array(positions)
    radius = np.abs(z) / (0.5 * math.hypot(width, height))
    design = np.column_stack([np.ones(len(e)), radius**2 * np.exp(2j * np.angle(z))])
    (uniform, radial), *_ = np.linalg.lstsq(design, e, rcond=None)
    medians = np.array([
        complex(np.median(np.real(values)), np.median(np.imag(values)))
        for values in sectors.values() if len(values) >= 3
    ])
    if len(medians) < 3:
        return None
    center = complex(np.median(e.real), np.median(e.imag))
    per_sector = len(e) / len(medians)
    noise2 = (1.4826 * float(np.median(np.abs(e - center))))**2 / per_sector
    spread = math.sqrt(max(float(np.mean(np.abs(medians - medians.mean())**2)) - noise2, 0.0))
    amplitude = abs(complex(uniform))
    return dict(
        uniform=amplitude,
        radial=float(np.real(radial)),
        spread=spread,
        pattern_share=spread / (amplitude + spread) if amplitude + spread > 0 else 0.0,
    )


def _julian_date(value: object) -> float | None:
    """Date julienne UTC d'un DATE-OBS ISO, sans table externe."""
    try:
        moment = datetime.fromisoformat(str(value).strip().replace("Z", ""))
    except ValueError:
        return None
    if moment.tzinfo is not None:
        moment = moment.astimezone(timezone.utc).replace(tzinfo=None)
    return 2451545.0 + (moment - datetime(2000, 1, 1, 12)).total_seconds() / 86400.0


def _degrees(value: object) -> float:
    """Angle en degrés, décimal ou sexagésimal (« 47 35 48.5 », « -3:25:33 »)."""
    if isinstance(value, (int, float)):
        if not math.isfinite(value):
            raise ValueError(f"angle non fini : {value!r}")
        return float(value)
    text = str(value).strip().replace(":", " ")
    for mark in "°'\"dms":
        text = text.replace(mark, " ")
    parts = [float(part) for part in text.split()]
    if not parts or len(parts) > 3:
        raise ValueError(f"angle illisible : {value!r}")
    sign = -1.0 if str(value).strip().startswith("-") else 1.0
    magnitude = abs(parts[0]) + sum(abs(part) / 60**n for n, part in enumerate(parts[1:], start=1))
    result = sign * magnitude
    if not math.isfinite(result):
        raise ValueError(f"angle non fini : {value!r}")
    return result


def sky_axes(header: Mapping[str, object]) -> JSONReport | None:
    """Directions de l'est, du nord et du zénith au centre de la pose, en pixels.

    Exige un WCS céleste ; le zénith et la hauteur exigent en plus SITELAT,
    SITELONG et DATE-OBS. Le WCS est lu sur deux axes, ce qui accepte une
    pose couleur à trois dimensions et ses distorsions SIP. Les directions
    viennent de la jacobienne locale du WCS, valable aussi près du pôle. Le
    temps sidéral suit l'expression IAU de GMST, précise à la seconde,
    largement assez pour une direction.

    Parameters
    ----------
    header : Mapping[str, object]
        En-tête FITS de la pose, avec NAXIS1 et NAXIS2.

    Returns
    -------
    JSONReport | None
        Angles east, north et, si possible, zenith (degrés, depuis +x vers
        +y) et altitude (degrés) ; None sans WCS céleste lisible.
    """
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            wcs = WCS(header, naxis=2).celestial
        width, height = float(header["NAXIS1"]), float(header["NAXIS2"])
    except Exception:  # noqa: BLE001 - en-tête WCS invalide : pas d'axes
        return None
    if not wcs.has_celestial:
        return None
    x0, y0, h = width / 2, height / 2, 0.05
    world = wcs.wcs_pix2world(
        [[x0, y0], [x0 + h, y0], [x0 - h, y0], [x0, y0 + h], [x0, y0 - h]], 0)
    ra, dec = (float(v) for v in world[0])
    cosine = math.cos(math.radians(dec))

    def derivative(plus: int, minus: int) -> tuple[float, float]:
        east = ((world[plus][0] - world[minus][0] + 180.0) % 360.0 - 180.0) * cosine
        return east / (2 * h), (world[plus][1] - world[minus][1]) / (2 * h)

    # Jacobienne centrée : déplacement sur le ciel (est, nord) par pixel x et y.
    jacobian = np.array([derivative(1, 2), derivative(3, 4)]).T
    if not np.all(np.isfinite(jacobian)) or abs(np.linalg.det(jacobian)) < 1e-30:
        return None
    inverse = np.linalg.inv(jacobian)

    def direction(north: float, east: float) -> float:
        x, y = inverse @ np.array([east, north])
        return math.degrees(math.atan2(y, x))

    axes: JSONReport = dict(east=direction(0, 1), north=direction(1, 0))
    try:
        latitude = math.radians(_degrees(header["SITELAT"]))
        longitude = _degrees(header["SITELONG"])
        julian = _julian_date(header["DATE-OBS"])
    except (KeyError, TypeError, ValueError, VerifyError):
        # VerifyError : carte illisible, par exemple « SITELAT = NAN » non quoté.
        return axes
    if julian is None:
        return axes
    sidereal = (280.46061837 + 360.98564736629 * (julian - 2451545.0) + longitude) % 360.0
    hour = math.radians(sidereal - ra)
    declination = math.radians(dec)
    # Angle parallactique : direction du zénith, comptée du nord vers l'est.
    parallactic = math.atan2(
        math.sin(hour),
        math.tan(latitude) * math.cos(declination) - math.sin(declination) * math.cos(hour),
    )
    axes["zenith"] = direction(math.cos(parallactic), math.sin(parallactic))
    sine = (math.sin(latitude) * math.sin(declination)
            + math.cos(latitude) * math.cos(declination) * math.cos(hour))
    axes["altitude"] = math.degrees(math.asin(min(1.0, max(-1.0, sine))))
    return axes


def _coherence(angles: Sequence[float], weights: Sequence[float] | None = None) -> float:
    """Cohérence des orientations (0 dispersées, 1 identiques), angle doublé."""
    if not len(angles):
        return 0.0
    w = np.ones(len(angles)) if weights is None else np.asarray(weights, float)
    if w.sum() <= 0:
        return 0.0
    vectors = np.exp(2j * np.radians(np.asarray(angles, float)))
    return float(abs(np.sum(w * vectors)) / w.sum())


def _mean_orientation(angles: Sequence[float], weights: Sequence[float]) -> float:
    """Orientation moyenne pondérée, en degrés, calculée sur l'angle doublé."""
    vector = np.sum(np.asarray(weights, float) * np.exp(2j * np.radians(np.asarray(angles, float))))
    return math.degrees(0.5 * np.angle(vector))


def diagnose_series(frames: Sequence[JSONReport], ceiling: float) -> JSONReport | None:
    """Cause probable de l'allongement des poses au-delà du plafond.

    Les poses portent coherent_elongation, orientation, éventuellement
    field (field_terms) et sky (sky_axes). Rend None sans pose au-delà du
    plafond. Ne modifie ni les statuts ni les motifs.
    """
    measured = [f for f in frames if np.isfinite(f.get("coherent_elongation", np.nan))
                and "orientation" in f]
    elongated = [f for f in measured if ceiling and f["coherent_elongation"] > ceiling]
    if not elongated:
        return None
    excess = np.array([f["coherent_elongation"] - 1 for f in measured])
    variation = float(np.std(excess) / np.mean(excess)) if np.mean(excess) > 0 else 0.0
    angles = [f["orientation"] for f in elongated]
    weights = [f["coherent_elongation"] - 1 for f in elongated]
    coherence = _coherence(angles)
    shares = [f["field"]["pattern_share"] for f in elongated if f.get("field")]
    evidence: JSONReport = dict(
        frames=len(elongated),
        measured=len(measured),
        amplitude_variation=variation,
        orientation_coherence=coherence,
        orientation=_mean_orientation(angles, weights),
        pattern_share=float(np.median(shares)) if shares else None,
    )
    offsets: dict[str, list[float]] = {"east": [], "north": [], "zenith": []}
    altitudes = []
    for frame in elongated:
        sky = frame.get("sky") or {}
        for axis in offsets:
            if axis in sky:
                offsets[axis].append(axial_difference(frame["orientation"], sky[axis]))
        if "altitude" in sky:
            altitudes.append(sky["altitude"])
    for axis, values in offsets.items():
        evidence[f"offset_{axis}"] = float(np.median(values)) if values else None
    evidence["altitude"] = float(np.median(altitudes)) if altitudes else None

    def aligned(axis: str) -> bool:
        value = evidence[f"offset_{axis}"]
        return value is not None and value <= AXIS_TOLERANCE_DEG

    if evidence["pattern_share"] is not None and evidence["pattern_share"] > FIELD_PATTERN_SHARE:
        cause = "optics"
    elif len(elongated) <= max(1, ISOLATED_SHARE * len(measured)):
        cause = "isolated"
    elif coherence < COMMON_ORIENTATION:
        cause = "undetermined"
    elif aligned("zenith") and not aligned("east") and not aligned("north"):
        cause = "dispersion"
    elif aligned("east") and variation >= STABLE_VARIATION:
        cause = "tracking_ra"
    elif aligned("north") and variation >= STABLE_VARIATION:
        cause = "tracking_dec"
    elif variation >= VARIABLE_VARIATION:
        cause = "tracking"
    elif variation < STABLE_VARIATION:
        cause = "fixed"
    else:
        cause = "undetermined"
    return dict(cause=cause, label=CAUSE_LABELS[cause], evidence=evidence)
