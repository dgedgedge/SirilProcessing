"""Mode expérimental champ stellaire : détection d'un amas seul et courbe globale unique."""

import argparse
import json
from pathlib import Path

import numpy as np
import pytest
from astropy.io import fits

import lib.star_field as star_field
from lib.annotation_catalog import AnnotationCatalog
from lib.final_render import AutoGHSFinalRenderer
from lib.star_field import (
    StarFieldRenderer, detect_star_field, field_objects, principal_object,
)
from lib.star_separation import StarNetSeparator
from lib.stretch_transfer import asinh_rgb

M30 = (325.09217, -23.17986)
M51 = (202.46958, 47.19526)


def wcs_header(center: tuple[float, float], size: int, scale_arcsec: float) -> fits.Header:
    """WCS TAN centré, nord en haut, pixels carrés."""
    return fits.Header({
        'CTYPE1': 'RA---TAN', 'CTYPE2': 'DEC--TAN', 'CUNIT1': 'deg', 'CUNIT2': 'deg',
        'CRVAL1': center[0], 'CRVAL2': center[1],
        'CRPIX1': (size + 1) / 2, 'CRPIX2': (size + 1) / 2,
        'CDELT1': -scale_arcsec / 3600, 'CDELT2': scale_arcsec / 3600,
    })


def stars_image(size: int, positions: np.ndarray, amplitude: float = .2) -> np.ndarray:
    """Couche RGB d'étoiles gaussiennes (σ = 1,2 px) aux positions (ligne, colonne)."""
    plane = np.zeros((size, size), dtype=np.float32)
    rows, columns = np.ogrid[0:size, 0:size]
    for row, column in positions:
        top, left = max(0, int(row) - 6), max(0, int(column) - 6)
        window = (slice(top, int(row) + 7), slice(left, int(column) + 7))
        plane[window] += amplitude * np.exp(
            -((rows[window[0]] - row) ** 2 + (columns[:, window[1]] - column) ** 2) / 2.88)
    return np.repeat(np.clip(plane, 0, 1)[None], 3, axis=0)


def cluster_positions(size: int, count_core: int, count_field: int,
                      seed: int = 3) -> np.ndarray:
    """Pics concentrés au centre (rayon 80 px) et répartis uniformément ailleurs."""
    rng = np.random.default_rng(seed)
    angle, radius = rng.uniform(0, 2 * np.pi, count_core), 80 * np.sqrt(rng.uniform(0, 1, count_core))
    core = np.c_[size / 2 + radius * np.sin(angle), size / 2 + radius * np.cos(angle)]
    field = rng.uniform(10, size - 10, (count_field, 2))
    return np.r_[core, field]


def tail(value: float):
    """Remplace la mesure du fond par une queue connue."""
    def measure(starless: np.ndarray, principal: dict | None) -> dict:
        return dict(tail=value, block_count=100, cluster_excluded=True)
    return measure


def test_catalogue_keeps_openngc_type() -> None:
    """Le type OpenNGC est lu avec chaque objet."""
    types = {obj.name: obj.object_type for obj in AnnotationCatalog.read()}
    assert types['NGC7099'] == 'GCl' and types['NGC5194'] == 'G'


def test_field_objects_use_numpy_coordinates() -> None:
    """L'amas central est principal, au centre des tableaux data[y, x]."""
    objects, audit = field_objects(wcs_header(M30, 300, 2.), (300, 300))
    principal = principal_object(objects)
    assert audit['status'] == 'SUCCESS'
    assert principal['name'] == 'NGC7099' and principal['type'] == 'GCl'
    assert abs(principal['x'] - 149.5) < 2 and abs(principal['y'] - 149.5) < 2
    assert principal['radius_px'] == pytest.approx(1.5 * principal['major_arcmin'] * 30 / 2.)


def test_galaxy_field_is_rejected_before_measuring(monkeypatch) -> None:
    """Une galaxie principale suffit à garder les couches, sans mesure du fond."""
    def forbidden(*args):
        raise AssertionError('mesure inutile')
    monkeypatch.setattr(star_field, 'background_tail', forbidden)
    data = np.zeros((3, 600, 600), dtype=np.float32)
    report = detect_star_field(wcs_header(M51, 600, 4.), data, data,
                               max_tail=8., min_concentration=2.)
    assert not report['eligible']
    assert any('type G' in reason for reason in report['reasons'])
    assert any('grande galaxie' in reason for reason in report['reasons'])


def test_missing_wcs_keeps_layers() -> None:
    """Sans WCS céleste, aucun amas ne peut être confirmé."""
    data = np.zeros((3, 64, 64), dtype=np.float32)
    report = detect_star_field(fits.Header(), data, data, max_tail=8., min_concentration=2.)
    assert not report['eligible'] and report['reasons'] == ['WCS indisponible']


@pytest.mark.parametrize('value, core_count, eligible, reason', [
    (3., 400, True, None),
    (20., 400, False, 'fond structuré'),
    (None, 400, False, 'non mesurable'),
    (3., 0, False, 'concentration'),
])
def test_globular_needs_flat_background_and_concentrated_stars(
    monkeypatch, value: float | None, core_count: int, eligible: bool, reason: str | None,
) -> None:
    """Un globulaire est retenu seulement sur fond plat et avec ses étoiles concentrées."""
    monkeypatch.setattr(star_field, 'background_tail', tail(value))
    size = 1000
    stars = stars_image(size, cluster_positions(size, core_count, 300))
    starless = np.zeros_like(stars)
    report = detect_star_field(wcs_header(M30, size, 3.), starless, stars,
                               max_tail=8., min_concentration=2.)
    assert report['eligible'] is eligible
    assert report['principal']['name'] == 'NGC7099'
    if reason is None:
        assert report['reasons'] == [] and report['star_density_concentration'] > 2
    else:
        assert any(reason in item for item in report['reasons'])


def noisy_sky(size: int = 640, seed: int = 2) -> np.ndarray:
    """Fond sans étoiles : piédestal et bruit blanc, sans structure."""
    plane = .02 + np.random.default_rng(seed).normal(0, .002, (size, size))
    return np.repeat(plane[None].astype(np.float32), 3, axis=0)


def test_background_tail_separates_noise_from_structure() -> None:
    """Le bruit seul reste proche de 2,3 ; une galaxie diffuse forme une longue queue."""
    sky = noisy_sky()
    flat = star_field.background_tail(sky, None)
    assert 1.5 < flat['tail'] < 4 and not flat['cluster_excluded']
    rows, columns = np.ogrid[0:640, 0:640]
    galaxy = sky + (.01 * np.exp(-((rows - 200) ** 2 + (columns - 400) ** 2) / (2 * 25 ** 2))
                    ).astype(np.float32)
    assert star_field.background_tail(galaxy, None)['tail'] > 20
    shifted = star_field.background_tail(sky + .5, None)
    assert shifted['tail'] == pytest.approx(flat['tail'], rel=1e-3)


def test_background_tail_ignores_the_cluster_footprint() -> None:
    """Le cœur non résolu d'un amas principal est exclu de la mesure du fond."""
    rows, columns = np.ogrid[0:640, 0:640]
    core = noisy_sky() + (.01 * np.exp(-((rows - 320) ** 2 + (columns - 320) ** 2)
                                       / (2 * 25 ** 2))).astype(np.float32)
    cluster = dict(type='GCl', x=320., y=320., radius_px=120.)
    assert star_field.background_tail(core, None)['tail'] > 20
    measured = star_field.background_tail(core, cluster)
    assert measured['cluster_excluded'] and measured['tail'] < 4
    galaxy = dict(cluster, type='G')
    assert not star_field.background_tail(core, galaxy)['cluster_excluded']


def synthetic_field(size: int = 240, seed: int = 5) -> tuple[np.ndarray, dict]:
    """Ciel bruité, étoiles de champ et cœur d'amas dense, cœur au centre."""
    rng = np.random.default_rng(seed)
    positions = cluster_positions(size, 150, 60, seed)
    amplitudes = rng.uniform(.005, .3, len(positions))
    plane = np.full((size, size), .02, dtype=np.float32)
    plane += rng.normal(0, .0005, plane.shape).astype(np.float32)
    for (row, column), amplitude in zip(positions, amplitudes):
        plane += stars_image(size, np.array([[row, column]]), amplitude)[0]
    data = np.clip(np.stack([plane, .9 * plane, .8 * plane]), 0, 1).astype(np.float32)
    principal = dict(x=size / 2, y=size / 2, radius_px=1.5 * 60.)
    return data, principal


def render(data: np.ndarray, principal: dict, **overrides) -> tuple[np.ndarray, dict]:
    """Rendu avec les gardes par défaut de la couche étoiles et du champ."""
    options = dict(ceiling=.85, channel_ceiling=1., max_widening=1.3, bright_max_widening=2.,
                   sky_level=.1, core_contrast=.5, core_saturation=.05)
    options.update(overrides)
    return StarFieldRenderer.render(data, principal, **options)


def test_render_is_a_single_global_curve() -> None:
    """Le rendu est exactement point noir commun puis asinh_rgb à la force retenue."""
    data, principal = synthetic_field()
    rendered, report = render(data, principal)
    black = report['black_point']['value']
    expected = asinh_rgb(np.clip((data - black) / (1 - black), 0, 1).astype(np.float32),
                         report['strength'], .85, 1., 'human', 1.)
    np.testing.assert_allclose(rendered, expected, atol=1e-6)
    assert report['spatially_varying'] is False and report['render_mode'] == 'star_field'
    chosen = [item for item in report['trials'] if item['strength'] == report['strength']]
    assert chosen and all(item['accepted'] for item in chosen)
    assert chosen[0]['sky_level'] <= .1
    assert 0 < black < .02


def test_sky_level_guard_limits_strength() -> None:
    """Un ciel visé plus sombre impose une force plus faible."""
    data, principal = synthetic_field()
    _, loose = render(data, principal, sky_level=.2, core_contrast=.01, max_widening=5.,
                      bright_max_widening=5.)
    _, tight = render(data, principal, sky_level=.02, core_contrast=.01, max_widening=5.,
                      bright_max_widening=5.)
    assert tight['strength'] < loose['strength']
    refused = [item for item in tight['trials'] if not item['accepted']]
    assert refused and all(item['sky_level'] > .02 for item in refused)


def test_core_contrast_guard_is_measured_around_principal() -> None:
    """Le contraste du cœur est rapporté à l'entrée et peut limiter la force."""
    data, principal = synthetic_field()
    _, report = render(data, principal, sky_level=1., core_contrast=.95, max_widening=5.,
                       bright_max_widening=5., core_saturation=1.)
    assert report['core']['before']['contrast'] > 0
    refused = [item for item in report['trials'] if not item['accepted']]
    assert refused and all(item['core_contrast_ratio'] < .95 for item in refused)
    _, without = render(data, None, sky_level=1., core_contrast=.95, max_widening=5.,
                        bright_max_widening=5., core_saturation=1.)
    assert without['core'] is None
    assert all(item['core_contrast_ratio'] is None for item in without['trials'])


@pytest.mark.parametrize('name, value', [
    ('star_field_sky_level', 0.), ('star_field_core_contrast', 1.5),
    ('star_field_max_tail', float('nan')), ('star_field_min_concentration', -1.),
])
def test_invalid_options_are_rejected(name: str, value: float) -> None:
    """Les seuils hors domaine sont refusés avant tout rendu."""
    with pytest.raises(ValueError):
        StarFieldRenderer.options(argparse.Namespace(**{name: value}))


def test_mode_selection(monkeypatch) -> None:
    """off ne mesure rien, force passe outre, auto garde les couches si la mesure échoue."""
    calls = []

    def detect(*args, **kwargs):
        calls.append(1)
        raise ValueError('mesure impossible')
    monkeypatch.setattr('lib.final_render.detect_star_field', detect)
    data = np.zeros((3, 8, 8), dtype=np.float32)
    select = AutoGHSFinalRenderer.select_star_field
    off = select(fits.Header(), data, data, argparse.Namespace(star_field='off'))
    assert not off['selected'] and not calls
    auto = select(fits.Header(), data, data, argparse.Namespace(star_field='auto'))
    assert not auto['selected'] and 'mesure impossible' in auto['reasons'][0]
    with pytest.raises(ValueError):
        select(fits.Header(), data, data, argparse.Namespace(star_field='force'))
    monkeypatch.setattr('lib.final_render.detect_star_field',
                        lambda *args, **kwargs: dict(eligible=False, reasons=['type G']))
    forced = select(fits.Header(), data, data, argparse.Namespace(star_field='force'))
    assert forced['selected'] and forced['reasons'] == ['type G']


def test_forced_star_field_publishes_single_render(tmp_path: Path, monkeypatch) -> None:
    """Le rendu final publie l'image globale sans branches ni recomposition."""
    data, _ = synthetic_field(96, 11)
    source = tmp_path / 'linear.fits'
    fits.PrimaryHDU(data, fits.Header({'ROWORDER': 'TOP-DOWN', 'SPNLIN': False})).writeto(source)

    def separate(self, image, report, args):
        root = Path(report).parent
        fits.writeto(root / 'starless.fits', np.full_like(data, .02))
        fits.writeto(root / 'stars.fits', data - .02)
        return dict(starless_linear=str(root / 'starless.fits'),
                    stars_linear=str(root / 'stars.fits'), executable='/fake/starnet')
    monkeypatch.setattr(StarNetSeparator, 'post_process', separate)
    report_path = tmp_path / '06_autoghs' / 'autoghs.json'
    result = AutoGHSFinalRenderer().post_process(
        source, report_path, argparse.Namespace(compute_backend='cpu', star_field='force'))
    assert result['render_mode'] == 'star_field'
    assert result['star_field']['selected'] and result['star_field']['mode'] == 'force'
    root = report_path.parent
    assert (root / '03_star_field' / 'star_field.json').is_file()
    assert not any((root / name).exists()
                   for name in ('03_ghs_stars', '03_ghs_starless', '04_recomposition'))
    output = Path(result['output_image'])
    assert output.is_file() and Path(result['output_jpeg']).is_file()
    assert fits.getheader(output)['SPROLE'] == 'WITHSTARS'
    assert Path(result['histogram_path']).is_file()
    assert json.loads(report_path.read_text())['render_mode'] == 'star_field'
    assert result['strategies']['range']['output_image'] == result['output_image']


def test_star_field_export_refreshes_preserved_render(tmp_path: Path) -> None:
    """Sans passe couleur, 06_autoghs/render reprend le rendu champ stellaire courant."""
    from lib.postprocess import PostProcessingProcessor

    root = tmp_path / 'M30'
    (root / '01_calibration').mkdir(parents=True)
    field_dir = root / '06_autoghs' / '03_star_field'
    field_dir.mkdir(parents=True)
    rendered = field_dir / 'render_star_field.fits'
    fits.writeto(rendered, np.full((3, 8, 8), .3, dtype=np.float32))
    rendered.with_suffix('.jpg').write_bytes(b'jpeg courant')
    (root / '06_autoghs' / 'render.jpg').write_bytes(b'ancien rendu')
    report = root / '07_color' / 'postprocess.json'
    report.parent.mkdir()
    results = {'autoghs': {'status': 'SUCCESS', 'render_mode': 'star_field',
                           'output_image': str(rendered),
                           'output_jpeg': str(rendered.with_suffix('.jpg'))}}
    summary = PostProcessingProcessor()._export_results(results, rendered, report, None)
    assert (root / '06_autoghs' / 'render.jpg').read_bytes() == b'jpeg courant'
    assert summary['output_ghs_jpeg'] == str(root / '06_autoghs' / 'render.jpg')
    assert (root / 'M30.jpg').read_bytes() == b'jpeg courant'
