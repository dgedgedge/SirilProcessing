"""Composition HOO des extractions R/GB et couches du stack (SPEC-002)."""
from pathlib import Path

import numpy as np
import pytest
from astropy.io import fits

from lib.narrowband_extraction import (
    align_red_plane, compose_frames, interpolate_from_green, measure_plane_offset, red_photosite,
    split_layers,
)

COMPONENTS = {"red": "Ha+SII", "blue_green": "OIII"}


def _write(path: Path, data: np.ndarray, **keys: object) -> None:
    """Écrit une image FITS avec quelques mots-clés."""
    header = fits.Header()
    for key, value in keys.items():
        header[key] = value
    fits.PrimaryHDU(data.astype(np.float32), header).writeto(path)


def _source(path: Path, shape: tuple[int, int] = (4, 6), **keys: object) -> None:
    """Écrit une pose CFA source RGGB TOP-DOWN (photosite R en (0, 0))."""
    keys = {"BAYERPAT": "RGGB", "ROWORDER": "TOP-DOWN", **keys}
    _write(path, np.zeros(shape), **keys)


def test_frames_are_composed_with_red_then_blue_green_twice(tmp_path: Path) -> None:
    """R = rouge, G = B = bleu-vert ; en-tête du bleu-vert, composantes notées."""
    for number in ("001", "002"):
        _source(tmp_path / f"stack_{number}.fit")
        _write(tmp_path / f"Ha_stack_{number}.fits", np.full((2, 3), 1.0), FILTER="Ha")
        _write(tmp_path / f"OIII_stack_{number}.fits", np.full((4, 6), 2.0),
               FILTER="OIII", EXPTIME=300.0)
    outputs = compose_frames(tmp_path, "stack_", COMPONENTS)
    assert [path.name for path in outputs] == ["hoo_stack_001.fits", "hoo_stack_002.fits"]
    with fits.open(outputs[0]) as hdul:
        data, header = hdul[0].data, hdul[0].header
    assert data.shape == (3, 4, 6)
    assert np.allclose(data[0], 1.0) and np.all(data[1:] == 2.0)
    assert header["FILTER"] == "HOO" and header["EXPTIME"] == 300.0
    assert header["RGBGRID"] == "full" and (header["RPHOTO_Y"], header["RPHOTO_X"]) == (0, 0)
    assert (header["COMP_R"], header["COMP_G"], header["COMP_B"]) == ("Ha+SII", "OIII", "OIII")


@pytest.mark.parametrize("files, message", [
    ((), "incomplètes"),
    (("Ha_stack_001.fits",), "non appariées"),
    (("Ha_stack_001.fits", "OIII_stack_002.fits"), "non appariées"),
    (("Ha_stack_001.fits", "OIII_stack_001.fits"), "0 source"),
])
def test_missing_or_unpaired_extractions_are_refused(
    tmp_path: Path, files: tuple[str, ...], message: str,
) -> None:
    """Une extraction absente, non appariée ou sans pose source n'est jamais composée."""
    for name in files:
        _write(tmp_path / name, np.zeros((2, 2)))
    with pytest.raises(ValueError, match=message):
        compose_frames(tmp_path, "stack_", COMPONENTS)


def test_components_of_incompatible_sizes_are_refused(tmp_path: Path) -> None:
    """Sans rééchantillonnage Siril, la composante rouge est deux fois plus petite."""
    _source(tmp_path / "stack_001.fits")
    _write(tmp_path / "Ha_stack_001.fits", np.zeros((4, 6)))
    _write(tmp_path / "OIII_stack_001.fits", np.zeros((4, 6)))
    with pytest.raises(ValueError, match="incompatibles"):
        compose_frames(tmp_path, "stack_", COMPONENTS)


def test_source_without_bayer_pattern_is_refused(tmp_path: Path) -> None:
    """Sans motif de Bayer, la position des photosites R est inconnue."""
    _write(tmp_path / "stack_001.fits", np.zeros((4, 6)))
    _write(tmp_path / "Ha_stack_001.fits", np.zeros((2, 3)))
    _write(tmp_path / "OIII_stack_001.fits", np.zeros((4, 6)))
    with pytest.raises(ValueError, match="Motif de Bayer"):
        compose_frames(tmp_path, "stack_", COMPONENTS)


# Positions mesurées sur les sorties de seqextract_HaOIII de Siril 1.4.5 à
# partir de poses synthétiques (même étoile dans R, G et B).
@pytest.mark.parametrize("pattern, roworder, height, offsets, expected", [
    ("RGGB", "BOTTOM-UP", 256, (0, 0), (1, 0)),
    ("RGGB", "TOP-DOWN", 256, (0, 0), (0, 0)),
    ("GBRG", "BOTTOM-UP", 256, (0, 0), (0, 0)),
    ("GBRG", "TOP-DOWN", 256, (0, 0), (1, 0)),
    ("BGGR", "BOTTOM-UP", 256, (0, 0), (0, 1)),
    ("BGGR", "TOP-DOWN", 256, (0, 0), (1, 1)),
    ("RGGB", "BOTTOM-UP", 255, (0, 0), (0, 0)),
    ("RGGB", "TOP-DOWN", 255, (0, 0), (0, 0)),
    ("GBRG", "BOTTOM-UP", 255, (0, 0), (1, 0)),
    ("GBRG", "TOP-DOWN", 255, (0, 0), (1, 0)),
    ("BGGR", "BOTTOM-UP", 255, (0, 0), (1, 1)),
    ("BGGR", "TOP-DOWN", 255, (0, 0), (1, 1)),
    ("RGGB", "TOP-DOWN", 256, (1, 0), (0, 1)),
    ("RGGB", "TOP-DOWN", 256, (0, 1), (1, 0)),
    ("RGGB", "BOTTOM-UP", 256, (0, 1), (0, 0)),
    # Pose calibrée réelle sans ROWORDER : Siril prend le sous-réseau (0, 0).
    ("RGGB", None, 3008, (0, 0), (0, 0)),
])
def test_red_photosite_matches_siril_extraction(
    pattern: str, roworder: str | None, height: int, offsets: tuple[int, int],
    expected: tuple[int, int],
) -> None:
    """Position du photosite R dans la grille des composantes extraites par Siril."""
    header = {"BAYERPAT": pattern, "NAXIS2": height,
              "XBAYROFF": offsets[0], "YBAYROFF": offsets[1]}
    if roworder is not None:
        header["ROWORDER"] = roworder
    assert red_photosite(header) == expected


def _scene(shape: tuple[int, int], stars: list[tuple[float, float]]) -> np.ndarray:
    """Étoiles gaussiennes (sigma 2 px) aux positions données, fond 0,01."""
    y, x = np.mgrid[0:shape[0], 0:shape[1]].astype(float)
    image = np.full(shape, 0.01)
    for star_y, star_x in stars:
        image += np.exp(-((y - star_y) ** 2 + (x - star_x) ** 2) / 8.0)
    return image


def _centroid(image: np.ndarray, y: float, x: float, radius: int) -> np.ndarray:
    """Centroïde du fond soustrait autour de (y, x)."""
    y0, x0 = int(round(y)), int(round(x))
    window = image[y0 - radius:y0 + radius + 1, x0 - radius:x0 + radius + 1] - 0.01
    rows, cols = np.mgrid[0:window.shape[0], 0:window.shape[1]]
    total = window.sum()
    return np.array([y0 - radius + (rows * window).sum() / total,
                     x0 - radius + (cols * window).sum() / total])


@pytest.mark.parametrize("roworder, photosite", [("BOTTOM-UP", (1, 0)), ("TOP-DOWN", (0, 0))])
@pytest.mark.parametrize("half_resolution", [False, True])
def test_composed_components_stay_co_aligned(
    tmp_path: Path, roworder: str, photosite: tuple[int, int], half_resolution: bool,
) -> None:
    """Une étoile commune aux deux composantes garde la même position (< 0,05 px).

    Régression : le suréchantillonnage ``-resample=ha`` de Siril décalait la
    composante rouge d'un demi-pixel selon ``ROWORDER``.
    """
    shape, stars = (64, 64), [(20.3, 23.6), (41.7, 38.2)]
    full = _scene(shape, stars)
    ry, rx = photosite
    _source(tmp_path / "stack_001.fits", shape, ROWORDER=roworder)
    _write(tmp_path / "Ha_stack_001.fits", full[ry::2, rx::2])
    _write(tmp_path / "OIII_stack_001.fits", full)
    (output,) = compose_frames(tmp_path, "stack_", COMPONENTS, half_resolution=half_resolution)
    data = fits.getdata(output)
    scale = 2 if half_resolution else 1
    assert data.shape[1:] == ((32, 32) if half_resolution else shape)
    for star_y, star_x in stars:
        if half_resolution:
            y, x, radius = (star_y - ry) / 2, (star_x - rx) / 2, 4
        else:
            y, x, radius = star_y, star_x, 8
        red, blue_green = (_centroid(data[plane], y, x, radius) for plane in (0, 1))
        assert np.abs((red - blue_green) * scale).max() < 0.05
        assert np.abs(red - np.array([y, x])).max() * scale < 0.1


def test_stack_layers_are_named_after_their_components(tmp_path: Path) -> None:
    """Plans R et G publiés en couches nommées, mélange signalé, WCS conservé."""
    stack = tmp_path / "stack_combined.fits"
    data = np.stack([np.full((3, 3), 1.0), np.full((3, 3), 2.0), np.full((3, 3), 2.0)])
    _write(stack, data, CTYPE1="RA---TAN", FILTER="HOO", COMP_R="Ha+SII")
    layers = split_layers(stack, COMPONENTS, mixed=("red",))
    assert {role: path.name for role, path in layers.items()} == {
        "red": "stack_combined_Ha-SII.fits", "blue_green": "stack_combined_OIII.fits"}
    with fits.open(layers["red"]) as hdul:
        header, plane = hdul[0].header, hdul[0].data
    assert plane.shape == (3, 3) and np.all(plane == 1.0)
    assert header["FILTER"] == "Ha+SII" and header["COMPMIX"] is True
    assert header["CTYPE1"] == "RA---TAN" and "COMP_R" not in header
    with fits.open(layers["blue_green"]) as hdul:
        assert hdul[0].header["COMPMIX"] is False and np.all(hdul[0].data == 2.0)


def test_split_requires_a_three_plane_stack(tmp_path: Path) -> None:
    """Un stack monochrome n'est pas un composite."""
    stack = tmp_path / "mono.fits"
    _write(stack, np.zeros((3, 3)))
    with pytest.raises(ValueError, match="trois plans"):
        split_layers(stack, COMPONENTS)


def test_background_neutralization_shifts_planes_to_the_lowest_sky() -> None:
    """Décalage seul : fonds égaux, contrastes inchangés, pas de gain."""
    from lib.narrowband_extraction import neutralize_background
    rng = np.random.default_rng(0)
    sky = rng.normal(0.0, 0.01, (3, 64, 64)).astype(np.float32)
    data = sky + np.array([0.30, 0.10, 0.12], dtype=np.float32)[:, None, None]
    data[:, 30:34, 30:34] += 5.0  # une étoile, rejetée de l'estimation du fond
    shifted, backgrounds, offsets = neutralize_background(data)
    assert backgrounds == pytest.approx([0.30, 0.10, 0.12], abs=0.005)
    assert offsets == pytest.approx([0.20, 0.0, 0.02], abs=0.005)
    assert np.allclose(shifted - data, -np.array(offsets)[:, None, None], atol=1e-6)


def test_background_neutralization_requires_three_planes() -> None:
    """Une image monochrome n'est pas neutralisée."""
    from lib.narrowband_extraction import neutralize_background
    with pytest.raises(ValueError, match="trois plans"):
        neutralize_background(np.zeros((4, 4)))


def _star_field(shape: tuple[int, int], shift: tuple[float, float] = (0.0, 0.0),
                count: int = 64, seed: int = 3, sigma: float = 1.7,
                varied: bool = False, amplitudes: tuple[float, float] = (0.02, 0.3)) -> np.ndarray:
    """Champ d'étoiles gaussiennes (FWHM 2,3548·sigma, ~4 px par défaut) décalé de ``shift``.

    ``varied`` tire les amplitudes dans ``amplitudes`` (0,02 à 0,3 par défaut)
    au lieu de 0,2 ; le bruit du fond vaut 1e-4.
    """
    rng = np.random.default_rng(seed)
    side = int(np.sqrt(count))
    step = (shape[0] - 40) / side
    stars = [(20 + (i + 0.5) * step + rng.uniform(-3, 3) + shift[0],
              20 + (j + 0.5) * step + rng.uniform(-3, 3) + shift[1])
             for i in range(side) for j in range(side)]
    y, x = np.mgrid[0:shape[0], 0:shape[1]].astype(float)
    image = np.full(shape, 0.01) + np.random.default_rng(seed + 1).normal(0, 1e-4, shape)
    peaks = rng.uniform(*amplitudes, len(stars)) if varied else np.full(len(stars), 0.2)
    for (star_y, star_x), amplitude in zip(stars, peaks):
        image += amplitude * np.exp(-((y - star_y) ** 2 + (x - star_x) ** 2) / (2 * sigma ** 2))
    return image


def _write_composite(path: Path, red_shift: tuple[float, float], count: int = 64) -> None:
    """Composite à trois plans dont le plan rouge est décalé de ``red_shift``."""
    blue_green = _star_field((360, 360), count=count)
    red = _star_field((360, 360), red_shift, count=count)
    _write(path, np.stack([red, blue_green, blue_green]), CTYPE1="RA---TAN", FILTER="HOO")


def test_red_plane_is_realigned_on_blue_green_stars(tmp_path: Path) -> None:
    """Un décalage sous-pixel du plan rouge est mesuré puis compensé (< 0,03 px)."""
    stack = tmp_path / "stack_combined.fits"
    _write_composite(stack, (0.55, -0.3))
    report = align_red_plane(stack)
    assert report["applied"] is True and report["stars"] >= 25
    assert np.allclose(report["offset_px"], (0.55, -0.3), atol=0.03)
    with fits.open(stack) as hdul:
        data, header = hdul[0].data, hdul[0].header
    assert header["CTYPE1"] == "RA---TAN" and header["RALIGN_Y"] == pytest.approx(-0.55, abs=0.03)
    residual = measure_plane_offset(data[0], data[1])
    assert np.abs(residual["offset_px"]).max() < 0.03
    assert np.array_equal(data[1], data[2])


def test_red_plane_is_kept_without_enough_stars(tmp_path: Path) -> None:
    """Trop peu d'étoiles : aucune translation, stack inchangé."""
    stack = tmp_path / "stack_combined.fits"
    _write_composite(stack, (0.5, 0.0), count=9)
    before = fits.getdata(stack).copy()
    report = align_red_plane(stack)
    assert report["applied"] is False and report["reason"] == "insufficient_stars"
    assert np.array_equal(fits.getdata(stack), before)


def test_red_plane_is_kept_when_offset_exceeds_fwhm(tmp_path: Path) -> None:
    """Un décalage supérieur à la FWHM est jugé aberrant et n'est pas compensé."""
    stack = tmp_path / "stack_combined.fits"
    _write_composite(stack, (4.5, 3.0))
    report = align_red_plane(stack)
    assert report["applied"] is False and report["reason"] == "offset_exceeds_fwhm"
    assert "RALIGN_Y" not in fits.getheader(stack)


@pytest.mark.parametrize("sigma", [1.7, 4.25, 5.95])
def test_plane_offset_window_follows_star_width(sigma: float) -> None:
    """FWHM 4, 10 et 14 px : FWHM et décalage mesurés sans fenêtre figée."""
    shape = (1000, 1000)
    blue_green = _star_field(shape, count=49, sigma=sigma, varied=True)
    red = _star_field(shape, (0.4, -0.25), count=49, sigma=sigma, varied=True)
    report = measure_plane_offset(red, blue_green)
    assert report["status"] == "measured" and report["stars"] >= 25
    assert report["fwhm_px"] == pytest.approx(2.3548 * sigma, rel=0.1)
    assert np.allclose(report["offset_px"], (0.4, -0.25), atol=0.03)


def test_plane_offset_keeps_faint_wide_stars() -> None:
    """Étoiles de 20 à 40 σ et FWHM 10 px : le lissage adapté ne les perd pas.

    Le seuil compense l'atténuation du pic par le lissage, et l'aire à
    mi-hauteur ne s'emballe pas avec le bruit de la fenêtre.
    """
    shape = (1000, 1000)
    faint = dict(count=49, sigma=4.25, varied=True, amplitudes=(0.002, 0.004))
    report = measure_plane_offset(_star_field(shape, (0.4, -0.25), **faint),
                                  _star_field(shape, **faint))
    assert report["status"] == "measured" and report["stars"] >= 25
    assert report["fwhm_px"] == pytest.approx(10.0, rel=0.1)
    assert np.allclose(report["offset_px"], (0.4, -0.25), atol=0.05)


def _siril_blue_green(size: int, response: float, seed: int, photosite: tuple[int, int] = (0, 0)) -> tuple[np.ndarray, np.ndarray]:
    """Sortie OIII simulée comme Siril 1.4.5 (mesurée sur poses synthétiques).

    G : valeur brute ; B : ``(B − méd B) × s_G / s_B + méd G``, dispersions
    dominées par le bruit, alors que B répond ``response`` fois G au signal ;
    R : 4 G voisins et 4 B diagonaux pondérés par l'inverse de la distance.
    Renvoie la sortie et le signal (nébuleuse) vu par les G.
    """
    rng = np.random.default_rng(seed)
    y, x = np.mgrid[0:size, 0:size].astype(float)
    signal = 0.01 * np.exp(-((y - size / 2) ** 2 + (x - size / 2) ** 2) / (2 * (size / 8) ** 2))
    ry, rx = photosite
    blue_site = np.zeros((size, size), bool)
    blue_site[1 - ry::2, 1 - rx::2] = True
    raw = 0.1 + signal + rng.normal(0, 1e-3, (size, size))
    raw[blue_site] = (0.08 + response * signal + rng.normal(0, 1.3e-3, (size, size)))[blue_site]
    green_values = np.concatenate([raw[ry::2, 1 - rx::2].ravel(), raw[1 - ry::2, rx::2].ravel()])
    blue = raw[blue_site]

    def mad(values: np.ndarray) -> float:
        return float(np.median(np.abs(values - np.median(values))))

    out = raw.copy()
    out[blue_site] = (blue - np.median(blue)) * mad(green_values) / mad(blue) + np.median(green_values)
    padded = np.pad(out, 1, mode="reflect")
    cross = padded[:-2, 1:-1] + padded[2:, 1:-1] + padded[1:-1, :-2] + padded[1:-1, 2:]
    diagonal = padded[:-2, :-2] + padded[:-2, 2:] + padded[2:, :-2] + padded[2:, 2:]
    weight = 1 / (4 * (1 + 1 / np.sqrt(2)))
    out[ry::2, rx::2] = (weight * cross + weight / np.sqrt(2) * diagonal)[ry::2, rx::2]
    return out.astype(np.float32), signal


def _pattern_slope(image: np.ndarray, signal: np.ndarray) -> np.ndarray:
    """Pente des composantes de période 2 px (colonnes, lignes, damier) par rapport au signal."""
    h, w = image.shape
    r = image.reshape(h // 2, 2, w // 2, 2)
    a, b, c, d = r[:, 0, :, 0], r[:, 0, :, 1], r[:, 1, :, 0], r[:, 1, :, 1]
    s = signal.reshape(h // 2, 2, w // 2, 2).mean(axis=(1, 3)).ravel()
    return np.array([np.polyfit(s, comp.ravel(), 1)[0]
                     for comp in ((a - b + c - d) / 4, (a + b - c - d) / 4, (a - b - c + d) / 4)])


@pytest.mark.parametrize("roworder", ["TOP-DOWN", "BOTTOM-UP"])
def test_composition_keeps_only_green_sites(tmp_path: Path, roworder: str) -> None:
    """Par défaut, B et R sont la moyenne de leurs 4 G : aucun motif lié à la
    réponse des B, même variable d'une pose à l'autre ; G inchangés."""
    photosite = red_photosite({"BAYERPAT": "RGGB", "ROWORDER": roworder, "NAXIS2": 512})
    ry, rx = photosite
    frames, signals = [], []
    for index, (number, response) in enumerate((("001", 0.55), ("002", 0.7), ("003", 0.62))):
        _source(tmp_path / f"stack_{number}.fits", (512, 512), ROWORDER=roworder)
        frame, signal = _siril_blue_green(512, response, index, photosite)
        frames.append(frame)
        signals.append(signal)
        _write(tmp_path / f"OIII_stack_{number}.fits", frame)
        _write(tmp_path / f"Ha_stack_{number}.fits", np.full((256, 256), 0.05))
    raw = np.mean(frames, axis=0)
    assert np.abs(_pattern_slope(raw, signals[0])).max() > 0.05   # motif de la sortie de Siril
    outputs = compose_frames(tmp_path, "stack_", COMPONENTS)
    first = fits.getdata(outputs[0])[1]
    np.testing.assert_array_equal(first[ry::2, 1 - rx::2], frames[0][ry::2, 1 - rx::2])
    g = frames[0]
    expected = (g[ry + 1, rx + 2] + g[ry + 1, rx] + g[ry, rx + 1] + g[ry + 2, rx + 1]) / 4
    assert first[ry + 1, rx + 1] == pytest.approx(expected, rel=1e-6)
    composed = np.mean([fits.getdata(path)[1] for path in outputs], axis=0)
    assert np.abs(_pattern_slope(composed, signals[0])).max() < 0.01
    assert fits.getheader(outputs[0])["BGSITES"] == "G"


def test_interpolated_sites_keep_the_background_level() -> None:
    """Sur un fond uniforme, les sites interpolés gardent le niveau des G et
    ont un bruit deux fois plus faible ; les bords sont traités."""
    rng = np.random.default_rng(5)
    frame = (0.1 + rng.normal(0, 1e-3, (400, 400))).astype(np.float32)
    out = interpolate_from_green(frame, (0, 0))
    np.testing.assert_array_equal(out[0::2, 1::2], frame[0::2, 1::2])
    np.testing.assert_array_equal(out[1::2, 0::2], frame[1::2, 0::2])
    for sites in (out[0::2, 0::2], out[1::2, 1::2]):
        assert np.median(sites) == pytest.approx(0.1, abs=1e-4)
        assert np.std(sites) == pytest.approx(np.std(frame[0::2, 1::2]) / 2, rel=0.05)
    assert out[0, 0] == pytest.approx((frame[0, 1] + frame[1, 0]) / 2, rel=1e-6)
