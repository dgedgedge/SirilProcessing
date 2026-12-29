"""Garde-fous mesurables sur profils synthétiques, halos et bruit."""
import argparse
import numpy as np
import pytest
from astropy.io import fits

from lib.deconvolution_quality import select_psf_stars, artifact_metrics, assess_quality


def test_psf_sheet_keeps_only_fine_round_stars(tmp_path):
    yy, xx = np.indices((400, 400))
    data = np.full((400, 400), .01)
    stars = []
    for i in range(15):
        x, y = 40+(i % 5)*70, 40+(i//5)*100
        width = 3.5 if i < 5 else 7.0
        amplitude = .2 if i != 13 else .9
        fy = width if i != 14 else width/2
        data += amplitude*np.exp(-((xx-x)**2+(yy-y)**2)/(2*(width/2.355)**2))
        stars.append(dict(id=i, layer=0, x=x+.5, y=400-y-.5, fwhm_x=width,
                          fwhm_y=fy, fwhm=np.sqrt(width*fy), amplitude=amplitude))
    source, sheet = tmp_path/'image.fit', tmp_path/'sheet.fit'
    fits.writeto(source, data.astype('float32'))
    result = select_psf_stars(stars, source, sheet)
    assert {s['id'] for s in result['stars']} == set(range(5))
    assert result['selected_count'] == 5
    assert 3.5 <= result['fwhm_limit_px'] < 7.0
    assert np.max(fits.getdata(sheet)) == pytest.approx(.301, rel=.01)
    assert fits.getdata(source).shape == (400, 400)


def comparison(round_before=.9, round_after=.92, ratio=.9):
    return dict(status='validated', before_fwhm_px={'mean': 4}, after_fwhm_px={'mean': 4*ratio},
                paired_ratio={'median': ratio}, before_roundness={'mean': round_before},
                after_roundness={'mean': round_after})


@pytest.mark.parametrize('round_after,ratio,noise,rings,expected', [
    (.92, .9, 1, 0, None), (.92, .995, 1, 0, 'insufficient_sharpening'),
    (.85, .9, 1, 0, 'roundness_degraded'), (.9, .9, 1, 0, None), (.8976, .9762, 1.0591, 0, None),
    (.92, .9, 1.3, 0, 'noise_amplification'), (.92, .9, 1, .2, 'stellar_rings'),
])
def test_quality_requires_both_effectiveness_and_artifact_limits(round_after, ratio, noise, rings, expected):
    result = assess_quality(comparison(round_after=round_after, ratio=ratio),
                            dict(max_noise_ratio=noise, max_ring_fraction=rings))
    assert result['accepted'] == (expected is None)
    if expected:
        assert expected in result['reasons']


def test_already_round_stars_need_not_become_impossibly_rounder():
    result = assess_quality(comparison(round_before=.99, round_after=.99),
                            dict(max_noise_ratio=1, max_ring_fraction=0))
    assert result['accepted']


@pytest.mark.parametrize('artifact', ['none', 'noise', 'ring'])
def test_pixel_metrics_detect_noise_and_dark_rings(tmp_path, artifact):
    rng = np.random.default_rng(87)
    yy, xx = np.indices((220, 220))
    noise = rng.normal(0, .0002, yy.shape)
    before = .01+noise
    after = .01+noise.copy()
    pairs = []
    for i, (x, y) in enumerate([(40, 40), (110, 40), (180, 40), (40, 110), (110, 110), (180, 180)]):
        rr = np.hypot(xx-x, yy-y)
        before += .2*np.exp(-rr**2/8)
        after += .2*np.exp(-rr**2/(2*1.8**2))
        if artifact == 'ring':
            after -= .03*np.exp(-(rr-6)**2/(2*.8**2))
        pairs.append(dict(reference_id=i, x_before=x+.5, y_before=220-y-.5, fwhm_before_px=4.71))
    if artifact == 'noise':
        after += rng.normal(0, .001, yy.shape)
    b, a = tmp_path/'before.fit', tmp_path/'after.fit'
    fits.writeto(b, before.astype('float32'))
    fits.writeto(a, after.astype('float32'))
    result = artifact_metrics(b, a, pairs, args=argparse.Namespace(quality_mode='legacy'))
    if artifact == 'noise':
        assert result['max_noise_ratio'] > 1.15
    elif artifact == 'ring':
        assert result['max_ring_fraction'] > .1
    else:
        assert result['max_noise_ratio'] < 1.15
        assert result['max_ring_fraction'] == 0


def test_noise_comparison_normalizes_uint16_and_float_fits(tmp_path):
    rng = np.random.default_rng(32)
    y, x = np.indices((80, 80))
    data = (.02+rng.normal(0, .0005, (80, 80))+.2*np.exp(-((x-40)**2+(y-40)**2)/8))
    integer = (data*65535).astype('uint16')
    original, candidate = tmp_path/'uint.fit', tmp_path/'float.fit'
    fits.writeto(original, integer)
    fits.writeto(candidate, integer.astype('float32')/65535)
    pairs = [dict(reference_id=1, x_before=40.5, y_before=39.5, fwhm_before_px=4.71)]
    result = artifact_metrics(original, candidate, pairs, args=argparse.Namespace(quality_mode='legacy'))
    assert result['max_noise_ratio'] == pytest.approx(1)
    assert result['max_ring_fraction'] == 0


@pytest.mark.parametrize('contamination,accepted', [
    ('none', True), ('elongated', False), ('companion', False), ('diffuse', False),
    ('moffat', True), ('offset', False),
])
def test_stamp_pixels_override_catalog_roundness(contamination, accepted):
    from lib.deconvolution_quality import inspect_psf_stamp
    y, x = np.indices((39, 39))
    dx, dy = x-19.3, y-18.8
    sigma_y = 2.8 if contamination == 'elongated' else 1.5
    if contamination == 'offset':
        dx -= 2
    patch = .01+.2*np.exp(-.5*((dx/1.5)**2+(dy/sigma_y)**2))
    if contamination == 'companion':
        patch += .025*np.exp(-((x-28)**2+(y-23)**2)/4)
    if contamination == 'diffuse':
        patch += .02*np.exp(-((x-29)**2+(y-25)**2)/25)
    if contamination == 'moffat':
        patch = .01+.2*(1+(dx*dx+dy*dy)/9)**-2.5
    result = inspect_psf_stamp(patch, 3.53)
    assert result['accepted'] == accepted, result
    if contamination == 'elongated':
        assert 'pixel_elongation' in result['reasons']


def test_rejected_stamp_audit_survives_insufficient_stars(tmp_path):
    import json
    from lib.deconvolution_quality import select_psf_stars
    y, x = np.indices((80, 80))
    data = .01+.2*np.exp(-((x-40)**2/4+(y-40)**2/16))
    source, sheet = tmp_path/'source.fit', tmp_path/'sheet.fit'
    fits.writeto(source, data)
    stars = [dict(id=1, layer=0, x=40.5, y=39.5, fwhm=3.5,
                  fwhm_x=3.5, fwhm_y=3.5, amplitude=.2)]
    with pytest.raises(ValueError, match='seulement 0'):
        select_psf_stars(stars, source, sheet)
    audit = json.loads(sheet.with_suffix('.json').read_text())
    assert 'pixel_elongation' in audit['inspections'][0]['reasons']
    assert not sheet.exists()


def test_m33_conservative_trial_preserves_roundness_within_tolerance():
    result = assess_quality(
        dict(status='validated', before_fwhm_px={'mean': 3.711951173991598},
             after_fwhm_px={'mean': 3.6272584788958904},
             paired_ratio={'median': .9762317313828072},
             before_roundness={'mean': .9004455214713775},
             after_roundness={'mean': .8975936929888441}),
        dict(max_noise_ratio=1.0590809684285967, max_ring_fraction=0))
    assert result['accepted']
    assert not result['artifact_failure']


def halo_images(tmp_path, moat_depth=0., ring_height=0., amplitude=.2, size=320):
    """Étoiles gaussiennes ; après : creux large vers 2 FWHM, anneau brillant vers 3 FWHM."""
    rng = np.random.default_rng(5)
    yy, xx = np.indices((size, size))
    noise = rng.normal(0, .0002, yy.shape)
    before, after, pairs = .01 + noise, .01 + noise.copy(), []
    fwhm = 4.71
    for i, (x, y) in enumerate([(80, 80), (240, 80), (80, 240), (240, 240)]):
        rr = np.hypot(xx - x, yy - y)
        before += amplitude * np.exp(-rr**2 / 8)
        after += (amplitude * np.exp(-rr**2 / (2 * 1.8**2))
                  - moat_depth * np.exp(-(rr - 2 * fwhm)**2 / 8)
                  + ring_height * np.exp(-(rr - 3 * fwhm)**2 / 8))
        pairs.append(dict(reference_id=i, x_before=x + .5, y_before=size - y - .5, fwhm_before_px=fwhm))
    b, a = tmp_path / 'before.fit', tmp_path / 'after.fit'
    fits.writeto(b, before.astype('float32'))
    fits.writeto(a, after.astype('float32'))
    return b, a, pairs


@pytest.mark.parametrize('moat_depth,ring_height,dark,bright', [
    (0, 0, 0., 0.), (.001, 0, 1., 0.), (0, .001, 0., 1.),
])
def test_stellar_halos_are_measured_in_sky_sigma(tmp_path, moat_depth, ring_height, dark, bright):
    """Creux ou anneau de 0,5 % du pic (5 σ) : invisibles aux anneaux, vus ici."""
    b, a, pairs = halo_images(tmp_path, moat_depth, ring_height)
    result = artifact_metrics(b, a, pairs, args=argparse.Namespace(quality_mode='legacy'))
    assert result['max_ring_fraction'] == 0
    assert result['max_dark_halo_fraction'] == dark
    assert result['max_bright_ring_fraction'] == bright
    channel = result['channels'][0]
    assert channel['halo_star_count'] == 4 and channel['bright_ring_star_count'] == 4
    if moat_depth:
        assert all(s['dark_added_sigma'] > 3 for s in channel['stellar_halos'])
    if ring_height:
        assert all(s['bright_added_sigma'] > 3 for s in channel['stellar_halos'])


def test_stellar_halos_skip_faint_and_border_stars():
    """Étoile trop faible pour juger un écart d'un σ, ou trop près du bord : None."""
    from lib.quality_processors import StellarHaloProcessor
    rng = np.random.default_rng(1)
    plane = .01 + rng.normal(0, .001, (120, 120))
    yy, xx = np.indices(plane.shape)
    star = plane + .005 * np.exp(-((xx - 60)**2 + (yy - 60)**2) / 8)
    assert StellarHaloProcessor.star_profiles(star, star, 60, 60, 4.71) is None
    bright = plane + .5 * np.exp(-((xx - 60)**2 + (yy - 60)**2) / 8)
    assert StellarHaloProcessor.star_profiles(bright, bright, 10, 60, 4.71) is None
    assert StellarHaloProcessor.star_profiles(bright, bright, 60, 60, float('nan')) is None
    same = StellarHaloProcessor.star_profiles(bright, bright, 60, 60, 4.71)
    assert same['dark_added_sigma'] == 0 and same['bright_added_sigma'] == 0
    assert same['rebound_added_sigma'] == 0


@pytest.mark.parametrize('clear_inner_wings,fraction', [(False, 0.), (True, 1.)])
def test_thin_ring_after_cleared_wings_is_a_rebound(tmp_path, clear_inner_wings, fraction):
    """Ailes proches ramenées au fond, ailes lointaines intactes : ni creux sous
    le ciel ni flux ajouté, mais un profil qui remonte (disque sombre et cercle clair)."""
    rng = np.random.default_rng(7)
    size, fwhm = 320, 4.71
    yy, xx = np.indices((size, size))
    noise = rng.normal(0, .0002, yy.shape)
    before, after, pairs = .01 + noise, .01 + noise.copy(), []
    for i, (x, y) in enumerate([(80, 80), (240, 80), (80, 240), (240, 240)]):
        rr = np.hypot(xx - x, yy - y)
        wing = .05 * np.exp(-(rr / (1.5 * fwhm))**2)
        before += .2 * np.exp(-rr**2 / 8) + wing
        kept = np.clip((rr - 2.5 * fwhm) / (.5 * fwhm), 0, 1) if clear_inner_wings else 1.
        after += .2 * np.exp(-rr**2 / (2 * 1.8**2)) + wing * kept
        pairs.append(dict(reference_id=i, x_before=x + .5, y_before=size - y - .5,
                          fwhm_before_px=fwhm))
    b, a = tmp_path / 'before.fit', tmp_path / 'after.fit'
    fits.writeto(b, before.astype('float32'))
    fits.writeto(a, after.astype('float32'))
    result = artifact_metrics(b, a, pairs, args=argparse.Namespace(quality_mode='legacy'))
    assert result['max_dark_halo_fraction'] == 0 and result['max_bright_ring_fraction'] == 0
    assert result['max_ring_rebound_fraction'] == fraction
    assert (result['max_brightest_rebound_sigma'] > 3) is clear_inner_wings


@pytest.mark.parametrize('fraction,brightest,accepted', [
    (None, None, True), (.05, .3, True), (.2, .3, False), (.05, .7, False),
])
def test_ring_rebounds_block_sharpening(fraction, brightest, accepted):
    """Remontée sur plus de 10 % du quart brillant, ou médiane des 5 plus brillantes
    au-delà de 0,5 σ : refus ; mesure absente : UNKNOWN sans blocage."""
    artifacts = dict(max_noise_ratio=1, max_ring_fraction=0, max_dark_halo_fraction=0,
                     max_bright_ring_fraction=0, max_brightest_ring_sigma=0,
                     max_ring_rebound_fraction=fraction, max_brightest_rebound_sigma=brightest)
    result = assess_quality(comparison(), artifacts)
    assert result['accepted'] is accepted
    assert result['reasons'] == ([] if accepted else ['ring_rebounds'])
    assert result['artifact_failure'] is not accepted
    assert result['criteria']['ring_rebounds']['status'] == (
        'UNKNOWN' if fraction is None else 'PASS' if fraction <= .1 else 'FAIL')
    assert result['criteria']['brightest_rebounds']['status'] == (
        'UNKNOWN' if brightest is None else 'PASS' if brightest <= .5 else 'FAIL')


@pytest.mark.parametrize('halos,rings,reasons', [
    (None, None, []), (.05, .05, []), (.2, .05, ['dark_halos']), (.05, .2, ['bright_rings']),
])
def test_stellar_halos_block_sharpening(halos, rings, reasons):
    """Au-delà de 10 % d'étoiles, halo sombre ou anneau brillant bloquent ; absents, UNKNOWN."""
    artifacts = dict(max_noise_ratio=1, max_ring_fraction=0, max_dark_halo_fraction=halos,
                     max_bright_ring_fraction=rings)
    result = assess_quality(comparison(), artifacts)
    assert result['reasons'] == reasons
    assert result['accepted'] is not reasons and result['artifact_failure'] is bool(reasons)
    for key, value in [('dark_halos', halos), ('bright_rings', rings)]:
        assert result['criteria'][key]['status'] == (
            'UNKNOWN' if value is None else 'PASS' if value <= .1 else 'FAIL')


@pytest.mark.parametrize('brightest,accepted', [(None, True), (.4, True), (.65, False)])
def test_ring_on_brightest_stars_blocks_even_when_rare(brightest, accepted):
    """Anneau des 5 plus brillantes au-delà de 0,5 σ : refus, même si 2 % du quart brillant."""
    artifacts = dict(max_noise_ratio=1, max_ring_fraction=0, max_dark_halo_fraction=0,
                     max_bright_ring_fraction=.02, max_brightest_ring_sigma=brightest)
    result = assess_quality(comparison(), artifacts)
    assert result['accepted'] is accepted
    assert result['reasons'] == ([] if accepted else ['bright_rings'])
    assert result['criteria']['brightest_rings']['status'] == (
        'UNKNOWN' if brightest is None else 'PASS' if accepted else 'FAIL')


def flux_channel(value, lo, hi, threshold=.05):
    """Canal du critère ``stellar_flux`` tel que l'écrit StellarFluxProcessor."""
    return dict(status='PASS', reason='STELLAR_FLUX_CHANGE', value=value, threshold=threshold,
                interval=[lo, hi])


@pytest.mark.parametrize('channels,status,reasons', [
    ([], 'UNKNOWN', []),
    ([flux_channel(-.30, -.33, -.27)] * 3, 'FAIL', ['stellar_flux_loss']),
    ([flux_channel(.01, -.01, .02), flux_channel(-.30, -.33, -.27)], 'FAIL', ['stellar_flux_loss']),
    ([flux_channel(-.06, -.09, -.03)] * 3, 'PASS', []),
    ([flux_channel(.15, .12, .18)] * 3, 'PASS', []),
    ([flux_channel(.01, -.01, .02), dict(status='UNKNOWN', reason='TOO_FEW_APERTURE_GROUPS')],
     'UNKNOWN', []),
])
def test_stellar_flux_loss_blocks_sharpening(channels, status, reasons):
    """Perte significative (borne haute < −5 %) sur un canal : refus et artefact.

    Perte non significative, gain de flux ou mesure absente : pas de blocage,
    même sans ``stellar_flux.blocking``."""
    artifacts = dict(max_noise_ratio=1, max_ring_fraction=0,
                     stellar_flux=dict(status='FAIL', blocking=False, per_channel=channels))
    result = assess_quality(comparison(), artifacts)
    assert result['criteria']['stellar_flux_loss']['status'] == status
    assert result['reasons'] == reasons
    assert result['artifact_failure'] is bool(reasons)
    if channels and status == 'FAIL':
        assert result['criteria']['stellar_flux_loss']['value'] == pytest.approx(-.30)
        assert result['criteria']['stellar_flux_loss']['threshold'] == pytest.approx(-.05)


def test_psf_isolation_ignores_neighbor_outside_stamp(tmp_path):
    """Un voisin hors découpe (entre R·√2 et 2R) n'exclut plus l'étoile."""
    yy, xx = np.indices((200, 200))
    data = np.full((200, 200), .01)
    # Toutes les étoiles ont la même FWHM : limite 3,5 px, R = 17 px, R·√2 ≈ 24 px.
    positions = {'A': (50, 50), 'N1': (80, 50), 'B': (150, 50), 'N2': (164, 64),
                 'C': (50, 150), 'D': (150, 150)}
    stars = []
    for i, (name, (x, y)) in enumerate(positions.items()):
        data += .2*np.exp(-((xx-x)**2+(yy-y)**2)/(2*(3.5/2.355)**2))
        stars.append(dict(id=i, name=name, layer=0, x=x+.5, y=200-y-.5,
                          fwhm_x=3.5, fwhm_y=3.5, fwhm=3.5, amplitude=.2))
    source, sheet = tmp_path/'image.fit', tmp_path/'sheet.fit'
    fits.writeto(source, data.astype('float32'))
    result = select_psf_stars(stars, source, sheet)
    assert result['isolation_radius_px'] == pytest.approx(17*np.sqrt(2))
    assert {s['name'] for s in result['stars']} == {'A', 'N1', 'C', 'D'}
    reasons = {stars[e['id']]['name']: e['reasons'] for e in result['stamp_inspections']}
    assert reasons['B'] == reasons['N2'] == ['catalog_neighbor']


@pytest.mark.parametrize('flatten,fraction', [(False, 0.), (True, 1.)])
def test_flat_ring_lifted_to_constant_is_detected(tmp_path, flatten, fraction):
    """Anneau 1,3–3 FWHM ramené au ciel : à une constante (ancien relèvement),
    le grain disparaît et l'étoile est aplatie ; avec le bruit
    d'origine, elle ne l'est pas."""
    rng = np.random.default_rng(11)
    size, fwhm = 320, 4.71
    yy, xx = np.indices((size, size))
    noise = rng.normal(0, .0002, yy.shape)
    before, after, pairs = .01 + noise, .01 + noise.copy(), []
    for i, (x, y) in enumerate([(80, 80), (240, 80), (80, 240), (240, 240)]):
        rr = np.hypot(xx - x, yy - y)
        before += .2 * np.exp(-rr**2 / 8)
        after += .2 * np.exp(-rr**2 / (2 * 1.8**2))
        ring = (rr >= 1.2 * fwhm) & (rr <= 3.2 * fwhm)
        if flatten:
            after[ring] = .01
        pairs.append(dict(reference_id=i, x_before=x + .5, y_before=size - y - .5,
                          fwhm_before_px=fwhm))
    b, a = tmp_path / 'before.fit', tmp_path / 'after.fit'
    fits.writeto(b, before.astype('float32'))
    fits.writeto(a, after.astype('float32'))
    result = artifact_metrics(b, a, pairs, args=argparse.Namespace(quality_mode='legacy'))
    assert result['max_flat_ring_fraction'] == fraction
    kept = result['channels'][0]['texture_kept_median']
    assert (kept < .1) if flatten else (kept > .7)


@pytest.mark.parametrize('flat,accepted', [(None, True), (.05, True), (.2, False)])
def test_flat_rings_block_sharpening(flat, accepted):
    """Plus de 10 % d'étoiles brillantes à anneau aplati : refus et artefact ;
    mesure absente : UNKNOWN sans blocage."""
    artifacts = dict(max_noise_ratio=1, max_ring_fraction=0, max_dark_halo_fraction=0,
                     max_bright_ring_fraction=0, max_flat_ring_fraction=flat)
    result = assess_quality(comparison(), artifacts)
    assert result['accepted'] is accepted
    assert result['reasons'] == ([] if accepted else ['flat_rings'])
    assert result['artifact_failure'] is not accepted
    assert result['criteria']['flat_rings']['status'] == (
        'UNKNOWN' if flat is None else 'PASS' if flat <= .1 else 'FAIL')


@pytest.mark.parametrize('fringe,accepted', [(None, True), (.006, True), (.047, False)])
def test_chromatic_fringes_block_sharpening(fringe, accepted):
    """Frange colorée ajoutée au-delà de 0,03 (Siril ≤ 0,006, RL 2 it ≥ 0,047) :
    refus et artefact ; mesure absente (monochrome) : UNKNOWN sans blocage."""
    artifacts = dict(max_noise_ratio=1, max_ring_fraction=0, max_dark_halo_fraction=0,
                     max_bright_ring_fraction=0, max_chromatic_fringe=fringe)
    result = assess_quality(comparison(), artifacts)
    assert result['accepted'] is accepted
    assert result['reasons'] == ([] if accepted else ['chromatic_fringes'])
    assert result['artifact_failure'] is not accepted
    assert result['thresholds']['max_chromatic_fringe'] == .03
    assert result['criteria']['chromatic_fringes']['status'] == (
        'UNKNOWN' if fringe is None else 'PASS' if fringe <= .03 else 'FAIL')


@pytest.mark.parametrize('ghost,peaks,reasons', [
    (None, None, []), (.011, 1.006, []), (.032, 1.01, ['stellar_ghosts']),
    (.005, .993, ['stellar_peak_loss']), (.32, .78, ['stellar_ghosts', 'stellar_peak_loss'])])
def test_stellar_ghosts_and_peak_loss_block_sharpening(ghost, peaks, reasons):
    """Copie décalée (excès > 0,02) ou pic médian en baisse : refus et artefact ;
    mesures absentes : UNKNOWN sans blocage."""
    artifacts = dict(max_noise_ratio=1, max_ring_fraction=0, max_dark_halo_fraction=0,
                     max_bright_ring_fraction=0, max_stellar_ghost=ghost,
                     min_stellar_peak_ratio=peaks)
    result = assess_quality(comparison(), artifacts)
    assert result['reasons'] == reasons
    assert result['accepted'] is not reasons
    assert result['artifact_failure'] is bool(reasons)
    assert result['thresholds']['max_stellar_ghost'] == .02
    assert result['thresholds']['min_stellar_peak_ratio'] == 1.0
    assert result['criteria']['stellar_ghosts']['status'] == (
        'UNKNOWN' if ghost is None else 'FAIL' if 'stellar_ghosts' in reasons else 'PASS')
    assert result['criteria']['stellar_peaks']['status'] == (
        'UNKNOWN' if peaks is None else 'FAIL' if 'stellar_peak_loss' in reasons else 'PASS')
