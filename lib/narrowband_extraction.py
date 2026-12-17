"""Composition HOO des composantes extraites et séparation des couches empilées.

Reconstruction des profils étroits de SPEC-002 (SPEC-FIL-006) : Siril
``seqextract_HaOIII`` extrait de chaque pose CFA la composante des photosites R
(préfixe ``Ha_``) et celle des photosites G et B (préfixe ``OIII_``). Ces noms
sont ceux de Siril ; la composante réelle dépend du filtre (SII, Hα+SII…) et
reste décrite par le profil du catalogue.

Siril place la composante rouge, en demi-résolution, sur la grille des cellules
2×2 et la composante bleu-verte, en pleine résolution, sur celle des pixels.
Ses rééchantillonnages ``-resample=ha|oiii`` décalent l'une par rapport à
l'autre (demi-pixel selon ROWORDER, ou position dépendant du mélange G/B) :
l'extraction est donc faite sans rééchantillonnage et les deux composantes
sont ramenées ici sur une grille commune, à la position réelle des photosites R
déduite de ``BAYERPAT``, ``XBAYROFF``, ``YBAYROFF``, ``ROWORDER`` et de la
parité de la hauteur de la pose source.

Chaque pose devient une image à trois plans R = rouge, G = B = bleu-vert : la
chaîne d'alignement, de sélection et d'empilement existante la traite comme une
image couleur, ce qui garde les deux composantes exactement co-alignées. Le
stack obtenu est le composite HOO ; ses plans R et G sont aussi publiés comme
couches monochromes nommées d'après le profil.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from pathlib import Path

import numpy as np
from astropy.io import fits
from scipy import ndimage

RED_PREFIX = "Ha_"
"""Préfixe Siril de la composante des photosites R."""

BLUE_GREEN_PREFIX = "OIII_"
"""Préfixe Siril de la composante des photosites G et B."""

COMPOSITE_PREFIX = "hoo_"
"""Préfixe des poses composées à trois plans."""

COMPOSITE_FILTER = "HOO"
"""Valeur du mot-clé FITS ``FILTER`` d'un composite R/GB : la photométrie RGB
(SPCC/PCC) ne s'y applique pas."""

FITS_SUFFIXES = (".fits", ".fit")
"""Extensions produites par Siril, la première étant la préférée."""


def _frames(directory: Path, prefix: str) -> dict[str, Path]:
    """Associe le numéro (``00001``…) à chaque pose de ``prefix``."""
    frames = {}
    for path in sorted(Path(directory).glob(f"{prefix}*")):
        number = path.stem[len(prefix):]
        if path.suffix.lower() in FITS_SUFFIXES and re.fullmatch(r"\d+", number):
            frames[number] = path
    return frames


def red_photosite(header: Mapping[str, object]) -> tuple[int, int]:
    """Position (ligne, colonne) du photosite R dans la cellule 2×2 de Siril.

    La position est exprimée dans l'ordre des lignes du tableau FITS de la
    composante bleu-verte extraite par Siril, dont le pixel ``(2i + ry, 2j + rx)``
    correspond au pixel ``(i, j)`` de la composante rouge.

    Parameters
    ----------
    header : Mapping
        En-tête de la pose CFA source (``BAYERPAT``, ``XBAYROFF``,
        ``YBAYROFF``, ``ROWORDER``, ``NAXIS2``).

    Returns
    -------
    tuple of int
        ``(ry, rx)``, chacun 0 ou 1.

    Raises
    ------
    ValueError
        Motif de Bayer absent ou sans photosite R unique.

    Notes
    -----
    Règle mesurée sur Siril 1.4.5 (poses synthétiques, trois motifs, deux
    ``ROWORDER``, hauteurs paires et impaires, décalages de Bayer) et vérifiée
    sur une pose calibrée réelle sans ``ROWORDER`` : le motif, décalé par
    ``XBAYROFF``/``YBAYROFF``, s'applique dans l'ordre des lignes du tableau ;
    seul un ``ROWORDER = BOTTOM-UP`` explicite, avec une hauteur paire,
    inverse la ligne du photosite.
    Une hauteur impaire est ramenée par Siril à la hauteur paire inférieure
    sans inversion de la ligne.
    """
    pattern = str(header.get("BAYERPAT", "") or "").strip().upper()
    if len(pattern) != 4 or pattern.count("R") != 1 or set(pattern) - set("RGB"):
        raise ValueError(f"Motif de Bayer inexploitable pour l'extraction R/GB : {pattern!r}")
    ry, rx = divmod(pattern.index("R"), 2)
    ry = (ry + int(header.get("YBAYROFF", 0) or 0)) % 2
    rx = (rx + int(header.get("XBAYROFF", 0) or 0)) % 2
    # Siril n'inverse la ligne du motif que si ROWORDER = BOTTOM-UP est écrit :
    # une pose sans ce mot-clé (poses calibrées) est traitée comme TOP-DOWN.
    bottom_up = str(header.get("ROWORDER", "") or "").strip().upper() == "BOTTOM-UP"
    if bottom_up and int(header.get("NAXIS2", 0) or 0) % 2 == 0:
        ry = 1 - ry
    return ry, rx


def upsample_red(half: np.ndarray, shape: tuple[int, int], photosite: tuple[int, int]) -> np.ndarray:
    """Suréchantillonne ×2 la composante rouge à la position de ses photosites.

    Interpolation par spline cubique : le pixel rouge ``(i, j)`` est placé en
    ``(2i + ry, 2j + rx)`` de la grille pleine résolution ``shape``.
    """
    ry, rx = photosite
    rows = (np.arange(shape[0], dtype=np.float64) - ry) / 2.0
    cols = (np.arange(shape[1], dtype=np.float64) - rx) / 2.0
    coordinates = np.meshgrid(rows, cols, indexing="ij")
    return ndimage.map_coordinates(
        np.asarray(half, dtype=np.float64), coordinates, order=3, mode="nearest",
    ).astype(np.float32)


def sample_blue_green(full: np.ndarray, shape: tuple[int, int], photosite: tuple[int, int]) -> np.ndarray:
    """Échantillonne la composante bleu-verte sur les photosites R.

    Un lissage binomial [1, 2, 1]/4 par axe, centré sur chaque photosite R,
    limite le repliement avant la décimation par 2 ; le centroïde d'une étoile
    reste à la position du photosite.
    """
    ry, rx = photosite
    kernel = np.array([0.25, 0.5, 0.25])
    smooth = ndimage.correlate1d(np.asarray(full, dtype=np.float64), kernel, axis=0, mode="nearest")
    smooth = ndimage.correlate1d(smooth, kernel, axis=1, mode="nearest")
    sampled = smooth[ry::2, rx::2][:shape[0], :shape[1]]
    if sampled.shape != tuple(shape):
        raise ValueError(f"Grille bleu-verte {full.shape} incompatible avec la grille rouge {shape}")
    return sampled.astype(np.float32)


def interpolate_from_green(data: np.ndarray, photosite: tuple[int, int]) -> np.ndarray:
    """Ne garde que les photosites G de la composante bleu-verte.

    Siril égalise les photosites B sur les G par leur niveau et leur
    dispersion ; sur le ciel, la dispersion est surtout du bruit, si bien que
    la réponse au signal des B reste différente de celle des G (rapport B/G
    voisin de 0,66 et variable selon la région, mesuré sur NGC 6960 avec un
    filtre L-eXtreme), d'où un motif de période 2 px dans le signal. Les sites
    B et R deviennent donc la moyenne de leurs 4 voisins directs, qui sont tous
    des G : interpolation bilinéaire du réseau G, sans mesure ni repli. Pour un
    bruit indépendant d'un site à l'autre, les sites interpolés ont un
    écart-type deux fois plus faible que les G.
    """
    out = np.array(data, dtype=np.float32, copy=True)
    # Réflexion sans répétition du bord : conserve la parité des sites.
    padded = np.pad(out, 1, mode="reflect")
    cross = (padded[:-2, 1:-1] + padded[2:, 1:-1] + padded[1:-1, :-2] + padded[1:-1, 2:]) / 4
    ry, rx = photosite
    for y, x in ((ry, rx), (1 - ry, 1 - rx)):
        out[y::2, x::2] = cross[y::2, x::2]
    return out


def compose_frames(
    directory: Path, sequence: str, components: Mapping[str, str], *, half_resolution: bool = False,
) -> list[Path]:
    """Compose les poses ``hoo_<séquence>NNN`` à partir des deux extractions.

    Parameters
    ----------
    directory : Path
        Dossier contenant les poses CFA ``<séquence>NNN`` et leurs extractions
        Siril sans rééchantillonnage, ``Ha_<séquence>NNN`` (demi-résolution) et
        ``OIII_<séquence>NNN`` (pleine résolution).
    sequence : str
        Nom de la séquence source (``stack_``…), sans préfixe.
    components : Mapping[str, str]
        Noms des composantes par rôle (``red``, ``blue_green``), écrits dans
        les en-têtes (``COMP_R``, ``COMP_G``, ``COMP_B``).
    half_resolution : bool
        Vrai pour composer sur la grille des photosites R (avant Drizzle ×2) ;
        faux pour suréchantillonner la composante rouge en pleine résolution.

    Returns
    -------
    list of Path
        Poses composées, dans l'ordre des numéros.

    Raises
    ------
    ValueError
        Extraction ou pose source absente, numéros non appariés, tailles
        incompatibles, motif de Bayer inexploitable ou pose non bidimensionnelle.
    """
    sources = _frames(directory, sequence)
    red = _frames(directory, RED_PREFIX + sequence)
    blue_green = _frames(directory, BLUE_GREEN_PREFIX + sequence)
    if not red or set(red) != set(blue_green) or not set(red) <= set(sources):
        raise ValueError(
            f"Extractions R/GB incomplètes ou non appariées dans {directory} "
            f"({len(red)} rouge(s), {len(blue_green)} bleu-vert, {len(sources)} source(s))")
    photosites = {number: red_photosite(fits.getheader(sources[number])) for number in red}
    outputs = []
    for number in sorted(red):
        photosite = photosites[number]
        with fits.open(red[number], memmap=False) as red_hdul, \
                fits.open(blue_green[number], memmap=False) as bg_hdul:
            red_data = np.asarray(red_hdul[0].data, dtype=np.float32)
            bg_data = np.asarray(bg_hdul[0].data, dtype=np.float32)
            header = (red_hdul if half_resolution else bg_hdul)[0].header.copy()
        if (red_data.ndim != 2 or bg_data.ndim != 2
                or tuple(2 * n for n in red_data.shape) != bg_data.shape):
            raise ValueError(
                f"Composantes de {number} incompatibles : {red_data.shape} et {bg_data.shape}")
        bg_data = interpolate_from_green(bg_data, photosite)
        if half_resolution:
            bg_data = sample_blue_green(bg_data, red_data.shape, photosite)
        else:
            red_data = upsample_red(red_data, bg_data.shape, photosite)
        for key in ("NAXIS3", "FILTER", "BZERO", "BSCALE"):
            header.remove(key, ignore_missing=True)
        header["FILTER"] = (COMPOSITE_FILTER, "Composite R/GB (SPEC-002)")
        header["RGBGRID"] = ("half" if half_resolution else "full", "Grille commune des composantes R/GB")
        header["RPHOTO_Y"] = (photosite[0], "Ligne du photosite R dans la cellule 2x2")
        header["RPHOTO_X"] = (photosite[1], "Colonne du photosite R dans la cellule 2x2")
        header["BGSITES"] = ("G", "Photosites mesures de la composante bleu-verte")
        for channel, role in (("R", "red"), ("G", "blue_green"), ("B", "blue_green")):
            header[f"COMP_{channel}"] = (components[role], f"Composante du plan {channel}")
        output = Path(directory) / f"{COMPOSITE_PREFIX}{sequence}{number}{red[number].suffix}"
        fits.PrimaryHDU(np.stack([red_data, bg_data, bg_data]), header).writeto(
            output, overwrite=True)
        outputs.append(output)
    return outputs


def split_layers(
    stack: Path, components: Mapping[str, str], mixed: Sequence[str] = (),
) -> dict[str, Path]:
    """Publie les plans R et G du stack composite comme couches monochromes.

    Parameters
    ----------
    stack : Path
        Stack composite à trois plans (R = rouge, G = B = bleu-vert).
    components : Mapping[str, str]
        Noms des composantes par rôle, utilisés dans les noms de fichiers
        (``<stack>_<composante>.fits``) et le mot-clé ``FILTER``.
    mixed : sequence of str
        Rôles dont la composante est un mélange, signalé par ``COMPMIX``.

    Returns
    -------
    dict
        Chemin de chaque couche par rôle.

    Raises
    ------
    ValueError
        Si le stack n'a pas trois plans.
    """
    with fits.open(stack, memmap=False) as hdul:
        data = np.asarray(hdul[0].data)
        header = hdul[0].header.copy()
    if data.ndim != 3 or data.shape[0] != 3:
        raise ValueError(f"Stack composite attendu à trois plans : {stack} {data.shape}")
    for key in ("NAXIS3", "COMP_R", "COMP_G", "COMP_B"):
        header.remove(key, ignore_missing=True)
    layers = {}
    base = Path(stack)
    for role, plane in (("red", 0), ("blue_green", 1)):
        name = components[role]
        layer_header = header.copy()
        layer_header["FILTER"] = (name, "Composante R/GB (SPEC-002)")
        layer_header["COMPMIX"] = (role in mixed, "Composante melangeant plusieurs raies")
        safe = re.sub(r"[^A-Za-z0-9]+", "-", name).strip("-")
        output = base.with_name(f"{base.stem}_{safe}.fits")
        fits.PrimaryHDU(np.asarray(data[plane], dtype=np.float32), layer_header).writeto(
            output, overwrite=True)
        layers[role] = output
    return layers


def neutralize_background(
    data: np.ndarray, sigma: float = 3.0,
) -> tuple[np.ndarray, list[float], list[float]]:
    """Égalise le fond des trois plans d'un composite par simple décalage.

    Remplace l'étalonnage photométrique RGB, inadapté aux composantes étroites
    (SPEC-FIL-007) : le fond de chaque plan est estimé par la médiane après rejet
    itératif à ``sigma`` écarts-types, puis chaque plan est décalé vers le fond
    le plus bas. Aucun gain n'est appliqué : le rapport des intensités des
    composantes reste celui mesuré par les photosites (non étalonné).

    Parameters
    ----------
    data : ndarray, shape (3, ny, nx)
        Composite linéaire.
    sigma : float
        Seuil de rejet des étoiles et de la nébulosité brillante.

    Returns
    -------
    tuple
        Image décalée (float32), fonds estimés et décalages soustraits, par plan.

    Raises
    ------
    ValueError
        Si l'image n'a pas trois plans ou un plan sans pixel fini.

    Notes
    -----
    Sur un champ entièrement nébuleux, la médiane rejetée surestime le fond
    du plan le plus nébuleux : le décalage peut alors retirer du signal faible.
    """
    from astropy.stats import sigma_clipped_stats

    array = np.asarray(data, dtype=np.float32)
    if array.ndim != 3 or array.shape[0] != 3:
        raise ValueError(f"Composite attendu à trois plans : {array.shape}")
    backgrounds = []
    for plane in array:
        finite = plane[np.isfinite(plane)]
        if finite.size == 0:
            raise ValueError("Plan sans pixel fini")
        backgrounds.append(float(sigma_clipped_stats(finite, sigma=sigma, maxiters=5)[1]))
    floor = min(backgrounds)
    offsets = [background - floor for background in backgrounds]
    shifted = array - np.asarray(offsets, dtype=np.float32)[:, None, None]
    return shifted, backgrounds, offsets


MIN_ALIGNMENT_STARS = 25
"""Nombre minimal d'étoiles appariées pour réaligner la composante rouge."""

ALIGNMENT_DETECTION_SIGMA = 15.0
"""Seuil de détection des étoiles du plan bleu-vert, en écarts-types du fond."""

MAX_ALIGNMENT_STARS = 400
"""Nombre maximal d'étoiles mesurées, les plus brillantes non saturées."""

ALIGNMENT_INITIAL_FWHM = 3.0
"""Point de départ (px) de l'estimation itérative de la FWHM."""

ALIGNMENT_FWHM_ITERATIONS = 5
"""Nombre maximal de passes de l'estimation de la FWHM."""


def _centroid(plane: np.ndarray, y: float, x: float, radius: int) -> tuple[float, float] | None:
    """Centroïde itératif (trois passes) du signal positif au-dessus du fond local."""
    height, width = plane.shape
    for _ in range(3):
        y0, x0 = int(round(y)), int(round(x))
        if y0 - 2 * radius < 0 or x0 - 2 * radius < 0 \
                or y0 + 2 * radius >= height or x0 + 2 * radius >= width:
            return None
        ring = plane[y0 - 2 * radius:y0 + 2 * radius + 1, x0 - 2 * radius:x0 + 2 * radius + 1]
        window = plane[y0 - radius:y0 + radius + 1, x0 - radius:x0 + radius + 1]
        weights = np.clip(window - np.median(ring), 0.0, None)
        total = weights.sum()
        if not np.isfinite(total) or total <= 0:
            return None
        rows, cols = np.mgrid[-radius:radius + 1, -radius:radius + 1]
        y = y0 + float((weights * rows).sum() / total)
        x = x0 + float((weights * cols).sum() / total)
    return y, x


def _detect_stars(image: np.ndarray, std: float, fwhm: float) -> tuple[np.ndarray, np.ndarray]:
    """Maxima locaux non saturés au-dessus du seuil, du plus brillant au plus faible.

    Le lissage gaussien et le voisinage du maximum local suivent la FWHM. Le
    lissage d'écart-type égal à celui de l'étoile divise son pic par deux : le
    seuil sur l'image lissée l'est aussi, pour garder un pic d'au moins
    ``ALIGNMENT_DETECTION_SIGMA`` écarts-types sur l'image non lissée.
    """
    sigma = max(0.5, fwhm / 2.3548)
    smooth = ndimage.gaussian_filter(image, sigma)
    star = fwhm / 2.3548
    attenuation = star ** 2 / (star ** 2 + sigma ** 2)
    size = 2 * max(1, int(np.ceil(fwhm))) + 1
    peaks = ((smooth == ndimage.maximum_filter(smooth, size=size))
             & (smooth > ALIGNMENT_DETECTION_SIGMA * attenuation * std))
    ceiling = np.nanpercentile(image, 99.99)
    ys, xs = np.nonzero(peaks & (image < ceiling))
    order = np.argsort(-smooth[ys, xs])[: 3 * MAX_ALIGNMENT_STARS]
    return ys[order], xs[order]


def _star_fwhm(image: np.ndarray, ys: np.ndarray, xs: np.ndarray, fwhm: float) -> float | None:
    """FWHM médiane des 50 étoiles les plus brillantes, par l'aire à mi-hauteur.

    Pour une étoile gaussienne, l'aire au-dessus de la demi-hauteur vaut
    π (FWHM / 2)². Contrairement aux moments d'ordre 2, cette mesure ne dépend
    pas du bruit loin de l'étoile, donc pas de la taille de la fenêtre
    (demi-largeur 2 FWHM, comme la marge au bord).
    """
    half = max(4, int(np.ceil(2 * fwhm)))
    widths = []
    for y, x in zip(ys[:50], xs[:50]):
        if half <= y < image.shape[0] - half and half <= x < image.shape[1] - half:
            cut = image[y - half:y + half + 1, x - half:x + half + 1]
            peak = cut[half, half]
            if peak > 0:
                widths.append(2 * np.sqrt(np.count_nonzero(cut >= peak / 2) / np.pi))
    return float(np.median(widths)) if widths else None


def measure_plane_offset(red: np.ndarray, blue_green: np.ndarray) -> dict[str, object]:
    """Mesure le décalage médian des étoiles du plan rouge par rapport au bleu-vert.

    Les étoiles sont détectées dans le plan bleu-vert (maxima locaux à plus
    de ``ALIGNMENT_DETECTION_SIGMA`` écarts-types, isolés, non saturés). Le
    lissage de détection, le voisinage des maxima, la fenêtre de mesure de la
    FWHM et l'isolement sont des multiples de la FWHM, estimée par itérations
    sur les étoiles elles-mêmes (``ALIGNMENT_FWHM_ITERATIONS`` au plus, à
    partir de ``ALIGNMENT_INITIAL_FWHM``). Le centroïde est mesuré dans chaque
    plan séparément.

    Parameters
    ----------
    red : numpy.ndarray
        Plan rouge (2D) du composite empilé ; les NaN sont admis.
    blue_green : numpy.ndarray
        Plan bleu-vert de référence, de même forme ; les NaN sont remplacés
        par le fond médian pour la détection.

    Returns
    -------
    dict
        ``status`` (``measured`` ou ``insufficient_stars``), ``stars``,
        ``fwhm_px`` et, si mesuré, ``offset_px`` (y, x : rouge − bleu-vert),
        ``uncertainty_px`` et ``spread_px`` (dispersion robuste par étoile).
    """
    from astropy.stats import sigma_clipped_stats

    red = np.asarray(red, dtype=np.float64)
    blue_green = np.asarray(blue_green, dtype=np.float64)
    finite = np.isfinite(blue_green)
    _, median, std = sigma_clipped_stats(blue_green[finite], sigma=3, maxiters=5)
    if not np.isfinite(std) or std <= 0:
        return dict(status="insufficient_stars", stars=0, fwhm_px=None)
    image = np.where(finite, blue_green, median)
    background = image - median
    fwhm = ALIGNMENT_INITIAL_FWHM
    for attempt in range(ALIGNMENT_FWHM_ITERATIONS):
        ys, xs = _detect_stars(background, std, fwhm)
        estimate = _star_fwhm(background, ys, xs, fwhm)
        if estimate is None:
            if attempt == 0:
                return dict(status="insufficient_stars", stars=0, fwhm_px=None)
            break  # dernière estimation valide conservée
        converged = abs(estimate - fwhm) <= 0.05 * fwhm
        fwhm = estimate
        if converged:
            break
    ys, xs = _detect_stars(background, std, fwhm)
    radius = max(3, int(np.ceil(1.5 * fwhm)))
    isolation = 3 * radius
    positions = np.column_stack([ys, xs]).astype(float)
    deltas = []
    for index, (y, x) in enumerate(positions):
        if len(deltas) >= MAX_ALIGNMENT_STARS:
            break
        distances = np.hypot(*(positions - (y, x)).T)
        distances[index] = np.inf
        if distances.min() < isolation:
            continue
        reference = _centroid(image, y, x, radius)
        measured = _centroid(red, y, x, radius) if reference else None
        if reference and measured:
            deltas.append(np.subtract(measured, reference))
    if len(deltas) < MIN_ALIGNMENT_STARS:
        return dict(status="insufficient_stars", stars=len(deltas), fwhm_px=fwhm)
    deltas = np.asarray(deltas)
    offset = np.median(deltas, axis=0)
    spread = 1.4826 * np.median(np.abs(deltas - offset), axis=0)
    return dict(status="measured", stars=len(deltas), fwhm_px=fwhm,
                offset_px=[float(v) for v in offset],
                uncertainty_px=[float(v) for v in 1.2533 * spread / np.sqrt(len(deltas))],
                spread_px=[float(v) for v in spread])


def align_red_plane(stack: Path) -> dict[str, object]:
    """Réaligne le plan rouge d'un composite empilé sur son plan bleu-vert.

    Les deux composantes d'une pose sont prises au même instant mais peuvent
    être décalées dans le ciel enregistré (dispersion atmosphérique,
    chromatisme). Le décalage médian des étoiles est mesuré sur le stack puis
    compensé par une translation sous-pixel du plan rouge (spline cubique) ;
    les plans bleu-vert et le WCS sont inchangés. Le stack est réécrit en place.

    Returns
    -------
    dict
        Mesure de :func:`measure_plane_offset`, plus ``applied`` et, si le
        décalage n'est pas compensé, ``reason`` (étoiles insuffisantes, ou
        décalage supérieur à la FWHM, signe d'une mesure aberrante).

    Raises
    ------
    ValueError
        Si le stack n'a pas trois plans.
    """
    with fits.open(stack, memmap=False) as hdul:
        data = np.asarray(hdul[0].data, dtype=np.float32)
        header = hdul[0].header.copy()
    if data.ndim != 3 or data.shape[0] != 3:
        raise ValueError(f"Stack composite attendu à trois plans : {stack} {data.shape}")
    report = measure_plane_offset(data[0], data[1])
    report["applied"] = False
    if report["status"] != "measured":
        report["reason"] = report["status"]
        return report
    offset = np.asarray(report["offset_px"])
    if np.hypot(*offset) > report["fwhm_px"]:
        report["reason"] = "offset_exceeds_fwhm"
        return report
    red = data[0]
    invalid = ~np.isfinite(red)
    filled = np.where(invalid, np.nanmedian(red), red).astype(np.float64)
    shifted = ndimage.shift(filled, -offset, order=3, mode="nearest").astype(np.float32)
    shifted[invalid] = np.nan
    data[0] = shifted
    header["RALIGN_Y"] = (round(float(-offset[0]), 4), "Translation du plan R sur G/B, lignes (px)")
    header["RALIGN_X"] = (round(float(-offset[1]), 4), "Translation du plan R sur G/B, colonnes (px)")
    for key in ("BZERO", "BSCALE"):
        header.remove(key, ignore_missing=True)
    fits.PrimaryHDU(data, header).writeto(stack, overwrite=True)
    report["applied"] = True
    return report
