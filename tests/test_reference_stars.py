"""Régression des mesures locales : signal fiable, positions et détection indépendante."""
import csv
import os
from pathlib import Path

import numpy as np
import pytest
from astropy.io import fits

from lib.deconvolution import compare_star_catalogs
from lib.reference_stars import FWHM_TO_SIGMA, measure_reference_catalog
from lib.type_defs import StarMeasurement


def write_image(path: Path, sigma: float, amplitude: float, dx: float = 0.0) -> Path:
    """Produit trois étoiles éloignées avec bruit reproductible et orientation explicite."""
    yy, xx = np.mgrid[:128, :128]
    image = np.random.default_rng(123).normal(.1, .001, (128, 128))
    for x, y in [(25., 25.), (85., 25.), (60., 85.)]:
        image += amplitude*np.exp(-((xx-x-dx)**2+(yy-y)**2)/(2*sigma*sigma))
    fits.writeto(path, image.astype('float32'), fits.Header({'ROWORDER': 'TOP-DOWN'}))
    return path


def reference_stars() -> list[StarMeasurement]:
    """Déclare les positions Siril de trois gaussiennes synthétiques."""
    return [dict(id=i, layer=0, x=x+.5, y=128-y-.5,
                 fwhm_x=2*FWHM_TO_SIGMA, fwhm_y=2*FWHM_TO_SIGMA,
                 fwhm=2*FWHM_TO_SIGMA, amplitude=.05, beta=2.5)
            for i, (x, y) in enumerate([(25., 25.), (85., 25.), (60., 85.)], 1)]


def write_catalog(path: Path, stars: list[StarMeasurement]) -> None:
    """Écrit un export Gaussian Siril avec amplitude et coordonnées en pixels."""
    with path.open('w') as stream:
        writer = csv.writer(stream, delimiter='\t')
        writer.writerow(['# star#', 'layer', 'X', 'Y', 'FWHMx [px]', 'FWHMy [px]', 'Sat', 'Profile', 'A'])
        for star in stars:
            writer.writerow([star['id'], 0, star['x'], star['y'], star['fwhm_x'],
                             star['fwhm_y'], 0, 'Gaussian', star['amplitude']])


def test_measures_star_missing_from_independent_catalog(tmp_path: Path) -> None:
    """Un catalogue candidat vide ne bloque pas la mesure aux positions initiales."""
    source = write_image(tmp_path/'source.fits', 2., .05)
    candidate = write_image(tmp_path/'candidate.fits', 1.6, .06, .3)
    before, after = tmp_path/'before.tsv', tmp_path/'after.tsv'
    write_catalog(before, reference_stars())
    write_catalog(after, [])
    result = compare_star_catalogs(before, after, 1., 3, .7, 0,
                                  reference_images=(source, candidate))
    assert result['status'] == 'validated'
    assert result['matched_count'] == 3
    assert result['independent_after_count'] == 0
    processing = result['processing']
    assert processing['processor'] == 'StarComparisonProcessor'
    assert processing['duration_seconds'] >= 0
    assert len(processing['children']) == 1
    assert processing['children'][0]['processor'] == 'ReferenceStarMeasurementProcessor'
    assert processing['children'][0]['duration_seconds'] >= 0
    assert result['paired_ratio']['median'] == pytest.approx(.8, abs=.04)
    assert all(pair['distance_px'] == pytest.approx(.3, abs=.1) for pair in result['pairs'])


def test_faded_star_remains_in_reference_denominator(tmp_path: Path) -> None:
    """Une mesure candidate devenue trop faible reste un échec, pas une référence exclue."""
    source = write_image(tmp_path/'source.fits', 2., .05)
    candidate = write_image(tmp_path/'candidate.fits', 2., 0.)
    before, after, audit = measure_reference_catalog(source, candidate, reference_stars(), 0, 1.)
    assert len(before) == 3
    assert len(after) == 0
    assert audit['reliable_reference_count'] == 3
    assert any(item['stage'] == 'after' and item['reason'] != 'measured'
               for item in audit['measurements'])


def test_low_snr_and_edge_references_are_audited(tmp_path: Path) -> None:
    """Les références peu fiables sont exclues avant la comparaison et leur motif reste visible."""
    source = write_image(tmp_path/'source.fits', 2., .0001)
    stars = reference_stars()
    stars.append(dict(stars[0], id=4, x=1., y=1.))
    before, _, audit = measure_reference_catalog(source, source, stars, 0, 1.)
    assert not before
    reasons = {item['reason'] for item in audit['measurements']}
    assert 'edge_window' in reasons
    assert reasons & {'low_reference_snr', 'excessive_displacement', 'fit_failed'}


def test_mismatched_shapes_are_rejected(tmp_path: Path) -> None:
    """Une géométrie incompatible ne peut pas produire une comparaison valide."""
    source = write_image(tmp_path/'source.fits', 2., .05)
    candidate = tmp_path/'other.fits'
    fits.writeto(candidate, np.zeros((20, 20)))
    with pytest.raises(ValueError, match='Dimensions différentes'):
        measure_reference_catalog(source, candidate, reference_stars(), 0, 1.)


def test_bottom_up_orientation_matches_top_down(tmp_path: Path) -> None:
    """Les deux conventions FITS donnent les mêmes mesures aux positions Siril."""
    top = write_image(tmp_path/'top.fits', 2., .05)
    bottom = tmp_path/'bottom.fits'
    fits.writeto(bottom, fits.getdata(top)[::-1], fits.Header({'ROWORDER': 'BOTTOM-UP'}))
    before, after, _ = measure_reference_catalog(top, bottom, reference_stars(), 0, 1.)
    assert len(before) == len(after) == 3
    _, expected_after, _ = measure_reference_catalog(top, top, reference_stars(), 0, 1.)
    for first, second in zip(expected_after, after):
        assert second['fwhm'] == pytest.approx(first['fwhm'], abs=1e-5)
        assert second['x'] == pytest.approx(first['x'], abs=1e-5)
        assert second['y'] == pytest.approx(first['y'], abs=1e-5)


def test_before_fits_are_cached_per_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Deux candidats contre la même image avant : un seul ajustement avant par étoile,
    mêmes résultats ; une image avant réécrite est mesurée de nouveau."""
    import lib.reference_stars as module
    from lib.quality_star_processors import ReferenceStarMeasurementProcessor

    ReferenceStarMeasurementProcessor._BEFORE_CACHE.clear()
    source = write_image(tmp_path/'source.fits', 2., .05)
    calls = []
    fit = module.fit_star_patch
    monkeypatch.setattr(module, 'fit_star_patch', lambda patch, star, *rest: (
        calls.append(star['id']) or fit(patch, star, *rest)))
    results = []
    for dx in (.3, .3):
        candidate = write_image(tmp_path/f'candidate{len(results)}.fits', 1.6, .06, dx)
        results.append(measure_reference_catalog(source, candidate, reference_stars(), 0, 1.))
    assert results[0][:2] == results[1][:2]
    assert results[0][2]['measurements'] == results[1][2]['measurements']
    # Premier candidat : 3 avant + 3 après ; second : 3 après seulement.
    assert len(calls) == 9
    stat = source.stat()
    source.unlink()
    write_image(source, 2., .05)
    os.utime(source, ns=(stat.st_atime_ns, stat.st_mtime_ns + 10**9))
    measure_reference_catalog(source, candidate, reference_stars(), 0, 1.)
    assert len(calls) == 15


def test_analytic_jacobian_matches_finite_differences(monkeypatch: pytest.MonkeyPatch) -> None:
    """Le jacobien analytique égale les différences finies et retrouve une étoile elliptique tournée."""
    from scipy.optimize import least_squares
    from scipy.optimize._numdiff import approx_derivative

    import lib.reference_stars as reference

    yy, xx = np.mgrid[:64, :64]
    angle, sx, sy = .6, 2.6, 1.7
    u = (xx-32.3)*np.cos(angle) + (yy-31.6)*np.sin(angle)
    v = -(xx-32.3)*np.sin(angle) + (yy-31.6)*np.cos(angle)
    plane = (np.random.default_rng(5).normal(.1, .0001, (64, 64))
             + .002*xx/64 + .05*np.exp(-.5*((u/sx)**2 + (v/sy)**2)))
    checked = []

    def checking(fun, x0, *, jac, **kwargs):
        """Compare les deux jacobiens au départ et en un point décalé, puis ajuste."""
        for point in (np.asarray(x0, float), np.asarray(x0, float) + [.01, .2, -.1, .3, -.2, .4, 0, 0, 0]):
            np.testing.assert_allclose(jac(point), approx_derivative(fun, point, method='3-point'),
                                       rtol=1e-5, atol=1e-6 * np.abs(jac(point)).max())
        checked.append(True)
        return least_squares(fun, x0, jac=jac, **kwargs)

    monkeypatch.setattr(reference, 'least_squares', checking)
    star = dict(id=1, layer=0, x=32.8, y=32.1, fwhm_x=5., fwhm_y=5., fwhm=5., amplitude=.05, beta=2.5)
    measured, audit = reference.measure_star(plane, star, 2.)
    assert checked and audit['reason'] == 'measured'
    assert sorted((measured['fwhm_x'], measured['fwhm_y'])) == pytest.approx(
        sorted((sx*FWHM_TO_SIGMA, sy*FWHM_TO_SIGMA)), rel=2e-2)
    assert (measured['x'] - .5, measured['y'] - .5) == pytest.approx((32.3, 31.6), abs=.01)


def test_measure_stars_in_processes_matches_serial_fits(monkeypatch: pytest.MonkeyPatch) -> None:
    """measure_stars réparti sur des processus : mêmes mesures et audits qu'en série,
    dans l'ordre, fenêtres au bord comprises."""
    import json
    import lib.reference_stars as module
    from lib import parallel_tasks

    monkeypatch.delenv('SIRIL_PARALLEL_MODE', raising=False)
    monkeypatch.setattr(module, 'STAR_FIT_MIN_TASKS', 4)
    rng = np.random.default_rng(7)
    yy, xx = np.mgrid[:160, :160]
    plane = rng.normal(.1, .001, (160, 160))
    stars = []
    for index, (x, y) in enumerate([(20 + 30 * i, 20 + 30 * j) for i in range(5) for j in range(5)]):
        sigma = 1.6 + .02 * index
        plane += .05 * np.exp(-((xx - x - .2)**2 + (yy - y + .1)**2) / (2 * sigma * sigma))
        stars.append(dict(id=index, layer=0, x=x + .5, y=y + .5, fwhm_x=sigma * FWHM_TO_SIGMA,
                          fwhm_y=sigma * FWHM_TO_SIGMA, fwhm=sigma * FWHM_TO_SIGMA,
                          amplitude=.05, beta=2.5))
    stars.append(dict(stars[0], id=99, x=2.5, y=2.5))   # fenêtre hors du plan
    serial = [module.measure_star(plane, star, 1.) for star in stars]
    parallel = module.measure_stars(plane, stars, 1.)
    assert json.dumps(parallel, sort_keys=True) == json.dumps(serial, sort_keys=True)
    assert parallel[-1] == (None, dict(reference_id=99, reason='edge_window'))
    if parallel_tasks.available_cpu_count() > 1:
        assert parallel_tasks._spawn_pool is not None
    with pytest.raises(ValueError, match='Rayon'):
        module.measure_stars(plane, stars, 0.)
