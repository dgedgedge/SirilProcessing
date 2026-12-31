"""Diagnostic de la cause d'un allongement cohérent, sur séries synthétiques."""

import math

import numpy as np
import pytest
from astropy.io import fits
from astropy.wcs import WCS

from lib.elongation_diagnosis import (
    _degrees,
    axial_difference,
    diagnose_series,
    field_terms,
    orientation,
    sky_axes,
)


def grid_stars(ellipticity, width=3000, height=2000, per_sector=8, seed=0):
    """Étoiles réparties sur la grille 3 × 3, d'ellipticité donnée par position."""
    rng = np.random.default_rng(seed)
    stars = []
    for sector in range(9):
        row, column = divmod(sector, 3)
        for _ in range(per_sector):
            x = (column + rng.uniform(0.1, 0.9)) * width / 3
            y = (row + rng.uniform(0.1, 0.9)) * height / 3
            e = ellipticity(x - width / 2, y - height / 2) + complex(*rng.normal(0, 0.01, 2))
            stars.append(dict(x=x, y=y, e1=e.real, e2=e.imag, sector=sector))
    return stars


def test_field_terms_separate_uniform_and_radial_patterns():
    """Un allongement commun reste uniforme ; une aberration de champ varie."""
    uniform = field_terms(grid_stars(lambda x, y: 0.2), 3000, 2000)
    assert uniform['uniform'] == pytest.approx(0.2, abs=0.01)
    assert uniform['pattern_share'] < 0.15
    half = 0.5 * math.hypot(3000, 2000)
    radial = field_terms(grid_stars(
        lambda x, y: 0.3 * (abs(complex(x, y)) / half)**2 * np.exp(2j * np.angle(complex(x, y)))),
        3000, 2000)
    assert radial['radial'] == pytest.approx(0.3, abs=0.03)
    assert radial['pattern_share'] > 0.6
    assert field_terms(grid_stars(lambda x, y: 0.2)[:10], 3000, 2000) is None
    assert field_terms([dict(e1=0.1, e2=0)] * 20, 3000, 2000) is None


def test_orientation_is_axial():
    """L'orientation est définie à 180° près, depuis +x vers +y."""
    assert orientation(0.2, 0) == pytest.approx(0)
    assert orientation(0, 0.2) == pytest.approx(45)
    assert orientation(-0.2, 0) == pytest.approx(90)
    assert axial_difference(89, -89) == pytest.approx(2)
    assert axial_difference(10, 100) == pytest.approx(90)


def header(rotation=0.0, ra=56.0, dec=24.0, **extra):
    """En-tête TAN : nord vers +y et est vers −x, tourné de rotation degrés."""
    h = fits.Header()
    h.update(NAXIS=2, NAXIS1=3000, NAXIS2=2000, CTYPE1='RA---TAN', CTYPE2='DEC--TAN',
             CRPIX1=1500.5, CRPIX2=1000.5, CRVAL1=ra, CRVAL2=dec)
    scale, angle = 3e-4, math.radians(rotation)
    h['CD1_1'], h['CD1_2'] = -scale * math.cos(angle), scale * math.sin(angle)
    h['CD2_1'], h['CD2_2'] = scale * math.sin(angle), scale * math.cos(angle)
    h.update(extra)
    return h


def test_sky_axes_follow_the_wcs_and_the_meridian():
    """Est et nord suivent le WCS ; au méridien, le zénith est au nord."""
    axes = sky_axes(header())
    assert axial_difference(axes['north'], 90) < 0.5
    assert axial_difference(axes['east'], 0) < 0.5
    assert 'zenith' not in axes
    rotated = sky_axes(header(rotation=30))
    assert axial_difference(rotated['north'], axes['north']) == pytest.approx(30, abs=0.5)
    date, longitude, latitude = '2026-09-12T02:00:00', 3.4, 47.6
    days = (np.datetime64(date) - np.datetime64('2000-01-01T12:00:00')) / np.timedelta64(1, 'D')
    sidereal = (280.46061837 + 360.98564736629 * days + longitude) % 360
    meridian = sky_axes(header(ra=sidereal, dec=24.0, SITELAT=latitude,
                               SITELONG=longitude, **{'DATE-OBS': date}))
    assert axial_difference(meridian['zenith'], meridian['north']) < 1
    assert meridian['altitude'] == pytest.approx(90 - latitude + 24, abs=0.1)
    assert sky_axes(fits.Header({'NAXIS': 2, 'NAXIS1': 10, 'NAXIS2': 10})) is None


def test_sky_axes_accept_colour_sip_headers_poles_and_sexagesimal_sites():
    """Pose couleur SIP, cible près du pôle et lieu sexagésimal restent lisibles."""
    colour = header(NAXIS=3, NAXIS3=3, CTYPE1='RA---TAN-SIP', CTYPE2='DEC--TAN-SIP',
                    A_ORDER=2, B_ORDER=2, A_2_0=1e-7, B_0_2=1e-7)
    axes = sky_axes(colour)
    assert axes is not None and axial_difference(axes['north'], 90) < 0.5
    near_pole = header(dec=89.995)
    polar = sky_axes(near_pole)
    pole = WCS(near_pole).wcs_world2pix([[0.0, 90.0]], 0)[0]
    toward_pole = math.degrees(math.atan2(pole[1] - 1000, pole[0] - 1500))
    assert axial_difference(polar['north'], toward_pole) < 0.5
    assert axial_difference(polar['east'], polar['north']) == pytest.approx(90, abs=0.5)
    date, latitude, longitude = '2026-09-12T02:00:00', 47.6, 3.4
    decimal = sky_axes(header(SITELAT=latitude, SITELONG=longitude, **{'DATE-OBS': date}))
    sexagesimal = sky_axes(header(SITELAT='47 36 00', SITELONG='+3:24:00',
                                  **{'DATE-OBS': date}))
    assert sexagesimal['zenith'] == pytest.approx(decimal['zenith'], abs=1e-6)
    assert sexagesimal['altitude'] == pytest.approx(decimal['altitude'], abs=1e-6)
    for latitude_text in ('nord', 'nan', 'inf'):
        unreadable = sky_axes(header(SITELAT=latitude_text, SITELONG=longitude,
                                     **{'DATE-OBS': date}))
        assert 'zenith' not in unreadable and 'east' in unreadable
    unreadable = sky_axes(header(SITELAT=latitude, SITELONG='nan', **{'DATE-OBS': date}))
    assert 'zenith' not in unreadable and 'east' in unreadable
    for value in (float('nan'), float('inf')):
        # astropy refuse un flottant non fini dans un en-tête ; un appelant
        # Python peut pourtant en passer un.
        with pytest.raises(ValueError):
            _degrees(value)
    malformed = header(SITELAT=latitude, **{'DATE-OBS': date})
    malformed.append(fits.Card.fromstring('SITELONG= NAN'.ljust(80)))
    with pytest.raises(fits.VerifyError):
        malformed['SITELONG']
    axes = sky_axes(malformed)
    assert 'zenith' not in axes and 'east' in axes


def frame(elongation, angle, share=0.1, sky=None):
    """Pose réduite aux indices utilisés par le diagnostic."""
    result = dict(coherent_elongation=elongation, orientation=angle,
                  field=dict(pattern_share=share))
    if sky is not None:
        result['sky'] = sky
    return result


SKY = dict(east=0.0, north=90.0, zenith=45.0, altitude=30.0)


@pytest.mark.parametrize('case, cause', [
    ('tracking_ra', 'tracking_ra'), ('tracking_dec', 'tracking_dec'),
    ('dispersion', 'dispersion'), ('tracking', 'tracking'), ('fixed', 'fixed'),
    ('optics', 'optics'), ('isolated', 'isolated'), ('scattered', 'undetermined'),
])
def test_series_diagnosis_names_the_synthetic_cause(case, cause):
    """Chaque série synthétique reçoit la cause qui l'a produite."""
    rng = np.random.default_rng(1)
    variable = np.linspace(1.05, 1.8, 20)
    if case == 'tracking_ra':
        frames = [frame(e, rng.normal(0, 3), sky=SKY) for e in variable]
    elif case == 'tracking_dec':
        frames = [frame(e, rng.normal(90, 3), sky=SKY) for e in variable]
    elif case == 'dispersion':
        frames = [frame(e, rng.normal(45, 3), sky=SKY) for e in np.linspace(1.3, 1.5, 20)]
    elif case == 'tracking':
        frames = [frame(e, rng.normal(30, 3)) for e in variable]
    elif case == 'fixed':
        frames = [frame(e, rng.normal(30, 3)) for e in np.linspace(1.35, 1.37, 20)]
    elif case == 'optics':
        frames = [frame(e, rng.normal(30, 3), share=0.7) for e in np.linspace(1.33, 1.36, 20)]
    elif case == 'isolated':
        frames = [frame(1.05, rng.normal(30, 20)) for _ in range(19)] + [frame(1.6, 120)]
    else:
        frames = [frame(e, angle) for e, angle in zip(variable, np.linspace(-90, 90, 20))]
    diagnosis = diagnose_series(frames, 1.32)
    assert diagnosis['cause'] == cause
    assert diagnosis['evidence']['frames'] == sum(f['coherent_elongation'] > 1.32 for f in frames)


def test_series_without_elongated_frame_has_no_diagnosis():
    """Sans pose au-delà du plafond, ou plafond désactivé, rien à expliquer."""
    frames = [frame(1.1, 0) for _ in range(10)]
    assert diagnose_series(frames, 1.32) is None
    assert diagnose_series([frame(1.6, 0)] * 10, 0) is None
    assert diagnose_series([dict(coherent_elongation=1.6)], 1.32) is None
