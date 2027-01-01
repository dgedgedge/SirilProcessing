from lib.siril_api import format_commands as _format_commands, SirilCommand as _SirilCommand
from copy import deepcopy
from collections.abc import Callable
import json
from pathlib import Path

import numpy as np
import pytest
from astropy.io import fits

from lib.quality_filter import classify_stellar_profiles, filter_stellar_profiles
from lib.siril import RegistrationData, SequenceImage, SirilSequence
from lib.stellar_quality import measure_stellar_profiles, measure_stamp


def write_field(path, kind='good', cfa=False):
    rng = np.random.default_rng(42)
    data = rng.normal(100, 2, (640, 640))
    yy, xx = np.mgrid[-35:36, -35:36]
    for n, (y, x) in enumerate((y, x) for y in range(65, 630, 100) for x in range(65, 630, 100)):
        dx, dy = rng.uniform(-.4, .4, 2)
        sx, sy = (4, 4) if kind == 'blur' else (2, 2)
        if kind == 'trail':
            sx = 4
        star = np.exp(-((xx-dx)**2/sx**2 + (yy-dy)**2/sy**2)/2)
        if kind == 'double' or (kind == 'binary' and n == 10):
            star = .65*star + .35*np.exp(-((xx-dx-7)**2 + (yy-dy-2)**2)/8)
        data[y-35:y+36, x-35:x+36] += 1000*star
    if cfa:
        data[::2, ::2] *= 1.4
        data[1::2, 1::2] *= .6
    fits.writeto(path, data.astype('float32'), fits.Header({'BAYERPAT': 'RGGB'} if cfa else {}))
    image = SequenceImage(1, True, path)
    image.registrations['R0'] = RegistrationData(5, 5, .9, 0, .01, 200, np.eye(3))
    return image


@pytest.mark.parametrize('cfa', [False, True])
@pytest.mark.parametrize('kind,expected', [('good', False), ('binary', False), ('blur', True),
                                           ('trail', True), ('double', True)])
def test_profiles_detect_global_defects_without_star_count_gate(tmp_path, cfa, kind, expected):
    good = measure_stellar_profiles(write_field(tmp_path/'good.fits', cfa=cfa), 5)
    candidate = measure_stellar_profiles(write_field(tmp_path/'candidate.fits', kind, cfa), 5)
    assert good['stars_measured'] >= 30
    assert candidate['status'] == 'measured'
    frames = [deepcopy(good) for _ in range(10)] + [candidate]
    classify_stellar_profiles(frames, {})
    assert all(frame['status'] == 'accepted' for frame in frames[:-1])
    assert (candidate['status'] == 'rejected') == expected
    if kind in ('double', 'trail'):
        assert 'elongation' in candidate['reasons']
    if kind == 'blur':
        assert candidate['reasons'] == ['r80']


def test_r80_matches_gaussian_and_ignores_sky_gradient():
    yy, xx = np.mgrid[-21:22, -21:22]
    star = 1000*np.exp(-(xx**2+yy**2)/8)
    base = measure_stamp(star+100, 5)
    slope = measure_stamp(star+100+xx*.5-yy*.8, 5)
    assert base['r80'] == pytest.approx(2*np.sqrt(-2*np.log(.2)), abs=.08)
    assert slope['r80'] == pytest.approx(base['r80'], abs=.01)
    assert slope['elongation'] == pytest.approx(1, abs=.005)


def test_low_signal_and_saturation_are_inconclusive(tmp_path):
    for name, data in [('noise', np.random.default_rng(1).normal(100, 2, (200, 200))),
                       ('saturated', np.ones((200, 200))), ('invalid', np.full((200, 200), np.nan))]:
        path = tmp_path/f'{name}.fits'
        fits.writeto(path, data.astype('float32'))
        report = measure_stellar_profiles(SequenceImage(1, True, path), 5)
        assert report['status'] == 'insufficient_stars'
        assert report['stars_measured'] == 0


def measured_frame(r80=4, elongation=1.1, sectors=3):
    """Pose mesurée dont l'ellipticité e1 correspond à son rapport d'axes."""
    e1 = (elongation**2 - 1) / (elongation**2 + 1)
    return dict(status='measured', group=[1000, 1000, None, None, 1, 1, 3.76, 555., None],
                r80=r80, elongation=elongation, e1=e1, e2=0,
                stars=[dict(r80=r80, elongation=elongation, e1=e1, e2=0, sector=n%sectors)
                       for n in range(30)])


def test_spatial_consensus_and_direction_prevent_isolated_rejections():
    baseline = [measured_frame() for _ in range(10)]
    localized = measured_frame(r80=10, sectors=1)
    directions = measured_frame(elongation=2)
    for n, star in enumerate(directions['stars']):
        star['e1'], star['e2'] = .6*np.cos(n*2*np.pi/30), .6*np.sin(n*2*np.pi/30)
    # Comme measure_stellar_profiles : ellipticité de la pose = médiane des étoiles.
    directions['e1'] = float(np.median([star['e1'] for star in directions['stars']]))
    directions['e2'] = float(np.median([star['e2'] for star in directions['stars']]))
    classify_stellar_profiles(baseline+[localized, directions], {})
    assert localized['status'] == directions['status'] == 'accepted'


def trailed_frame(elongation=1.5):
    """Pose dont toutes les étoiles sont allongées dans le même sens."""
    frame = measured_frame(elongation=elongation)
    e = (elongation**2 - 1) / (elongation**2 + 1)
    frame['e1'] = e
    for star in frame['stars']:
        star['e1'] = e
    return frame


def test_coherent_elongation_cap_rejects_trailed_minority():
    """Des poses traînées minoritaires passent la limite relative, pas le plafond.

    Les étoiles alignées d'allongement 1,5 donnent e1 = (1,5² − 1)/(1,5² + 1) ;
    dispersées, leur ellipticité médiane s'annule et la pose reste acceptée.
    Le plafond s'applique aussi aux poses sans groupe de référence.
    """
    healthy = [measured_frame() for _ in range(12)]
    trailed = [trailed_frame() for _ in range(3)]
    small = [trailed_frame() for _ in range(2)]
    for frame in small:
        frame['group'][7] = 1100  # groupe trop petit : pas de référence relative
    scattered = measured_frame(elongation=1.5)
    scattered['e1'], scattered['e2'] = 0., 0.
    frames = deepcopy(healthy + trailed + small + [scattered])
    classify_stellar_profiles(frames, {})
    assert [frame['status'] for frame in frames] == (
        ['accepted'] * 12 + ['rejected'] * 3 + ['rejected'] * 2 + ['accepted'])
    assert all(frame['reasons'] == ['elongation_cap'] for frame in frames[12:17])
    assert frames[12]['coherent_elongation'] == pytest.approx(1.5)
    assert frames[-1]['coherent_elongation'] == pytest.approx(1)
    report = {}
    classify_stellar_profiles(deepcopy(healthy + trailed), {}, report)
    assert report == dict(max_coherent_elongation=1.32, elongation_cap_raised_to=None,
                          best_coherent_elongation=None, elongation_cap_readmitted=None)
    for ceiling in (0, 1.6):
        frames = deepcopy(healthy + trailed)
        classify_stellar_profiles(frames, {'stellar_profile_max_elongation': ceiling})
        assert all(frame['status'] == 'accepted' for frame in frames)


def test_coherent_elongation_cap_follows_a_uniformly_elongated_series():
    """Un allongement commun à toute la série ne la vide pas : plafond relevé.

    Le plafond devient la meilleure pose retenue plus 0,05 : un défaut fixe
    garde ses poses, une traînée qui s'y ajoute reste écartée. Une pose déjà
    rejetée par un autre critère ne fixe pas ce plancher.
    """
    defect = [trailed_frame(1.35 + 0.005*n) for n in range(10)]
    frames, report = deepcopy(defect), {}
    classify_stellar_profiles(frames, {}, report)
    assert all(frame['status'] == 'accepted' and frame['reasons'] == [] for frame in frames)
    assert report['best_coherent_elongation'] == pytest.approx(1.35)
    assert report['elongation_cap_raised_to'] == pytest.approx(1.40)
    frames = deepcopy(defect + [trailed_frame(1.45)])  # sous la limite relative 1,5
    classify_stellar_profiles(frames, {})
    assert [frame['reasons'] for frame in frames[-2:]] == [[], ['elongation_cap']]
    best = measured_frame(r80=10)
    best['e1'] = defect[0]['e1'] - 0.05  # plus ronde, mais rejetée sur r80
    frames, report = deepcopy(defect + [best]), {}
    classify_stellar_profiles(frames, {}, report)
    assert frames[-1]['reasons'] == ['r80']
    assert report['best_coherent_elongation'] == pytest.approx(1.35)
    one_below = deepcopy(defect[1:] + [measured_frame()])
    classify_stellar_profiles(one_below, {})
    assert [frame['status'] for frame in one_below] == ['rejected'] * 9 + ['accepted']


def seeing_frame(seeing2, anisotropy, window=4.0):
    """Pose à traînée commune : covariance vraie diag(s² + D, s²), moments fenêtrés.

    Comme measure_stamp, la pondération gaussienne de dispersion σw donne les
    valeurs propres mesurées 1/(1/λ + 1/σw²) ; size = √tr et e1 en découlent.
    """
    major, minor = [1 / (1 / value + 1 / window**2) for value in (seeing2 + anisotropy, seeing2)]
    e1 = (major - minor) / (major + minor)
    elongation = float(np.sqrt(major / minor))
    frame = measured_frame(elongation=elongation)
    frame.update(e1=e1, size=float(np.sqrt(major + minor)), window_sigma_native=window)
    for star in frame['stars']:
        star['e1'] = e1
    return frame


def test_raised_cap_keeps_frames_sharper_on_both_axes():
    """En régime relevé, le plafond ne rejette pas les poses les plus nettes.

    Une traînée commune (D = λ1 − λ2 constant) et une turbulence variable :
    le rapport des axes baisse quand la turbulence empire, la meilleure pose
    est la plus floue. Les poses plus nettes, pas plus anisotropes, restent ;
    une pose plus traînée reste rejetée. Hors relèvement, la garde ne joue pas.
    """
    common = [seeing_frame(2.0 + 0.25*n, 6.0) for n in range(10)]
    extra = seeing_frame(2.5, 12.0)
    frames, report = deepcopy(common + [extra]), {}
    classify_stellar_profiles(frames, {}, report)
    assert min(frame['coherent_elongation'] for frame in frames) > 1.32
    assert report['elongation_cap_raised_to'] is not None
    assert [frame['status'] for frame in frames] == ['accepted'] * 10 + ['rejected']
    assert frames[-1]['reasons'] == ['elongation_cap']
    assert report['elongation_cap_readmitted'] >= 5
    readmitted = [frame for frame in frames if 'elongation_cap_dominated_by' in frame]
    assert len(readmitted) == report['elongation_cap_readmitted']
    sharpest = frames[0]
    assert sharpest['coherent_elongation'] > report['elongation_cap_raised_to']
    assert sharpest['status'] == 'accepted' and sharpest['reasons'] == []
    # Sans taille ni fenêtre, la garde ne peut pas juger : plafond relevé seul.
    bare = deepcopy(common)
    for frame in bare:
        del frame['size']
    classify_stellar_profiles(bare, {}, report)
    assert report['elongation_cap_readmitted'] == 0
    assert bare[0]['reasons'] == ['elongation_cap']
    # Hors relèvement, la garde ne joue pas, même pour une pose qu'elle couvrirait :
    # même traînée (D = 2,4), turbulence meilleure, deux axes plus petits.
    straddling = [seeing_frame(3.0 + 0.2*n, 2.4) for n in range(10)] + [seeing_frame(1.6, 2.4)]
    classify_stellar_profiles(straddling, {}, report)
    assert max(frame['coherent_elongation'] for frame in straddling[:10]) < 1.32
    assert report['elongation_cap_raised_to'] is None
    assert report['elongation_cap_readmitted'] is None
    from lib.quality_filter import _dominating_frame
    assert _dominating_frame(straddling[-1], straddling[:10]) is not None
    assert straddling[-1]['reasons'] == ['elongation_cap']


def test_filter_reports_and_logs_a_raised_elongation_cap(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    """Le relèvement passe du classement au masque, au rapport et au journal."""
    from types import SimpleNamespace

    import lib.stellar_quality as stellar_quality

    lengths = [1.35 + 0.005*n for n in range(10)] + [1.45]
    images = [SimpleNamespace(number=n + 1, processing_path=Path(f'pose-{n + 1}.fits'),
                              registration=lambda: SimpleNamespace(fwhm=4.0))
              for n in range(len(lengths))]

    def measure(image, window):
        frame = trailed_frame(lengths[image.number - 1])
        frame.update(number=image.number, source=str(image.processing_path))
        return frame

    monkeypatch.setattr(stellar_quality, 'measure_stellar_profiles', measure)
    mask = np.ones(len(images), bool)
    with caplog.at_level('DEBUG'):
        report = filter_stellar_profiles(images, mask, {})
    assert mask.tolist() == [True] * 10 + [False]
    assert report['max_coherent_elongation'] == 1.32
    assert report['elongation_cap_raised_to'] == pytest.approx(1.40)
    assert report['best_coherent_elongation'] == pytest.approx(1.35)
    warning = [r for r in caplog.records if r.levelname == 'WARNING']
    assert len(warning) == 1 and 'relevé de 1.320 à 1.400' in warning[0].getMessage()
    assert 'cause probable : ' in warning[0].getMessage()
    assert '0 pose(s) au-delà conservée(s)' in warning[0].getMessage()
    assert report['elongation_diagnosis']['cause'] == 'fixed'
    assert 'pose-11.fits ; allongement cohérent=1.450, plafond=1.400' in caplog.text


@pytest.mark.parametrize('ceiling', [1, 0.5, -1, float('nan'), float('inf')])
def test_invalid_elongation_cap_is_rejected(ceiling):
    with pytest.raises(ValueError, match='stellar_profile_max_elongation'):
        classify_stellar_profiles([], {'stellar_profile_max_elongation': ceiling})


def test_reference_accepts_plate_solved_focal_variations_but_separates_sampling():
    frames = [measured_frame() for _ in range(10)]
    for n, frame in enumerate(frames):
        frame['group'][7] += n*.02
    other = measured_frame(10)
    other['group'][7] = 1100
    references = classify_stellar_profiles(frames+[other], {})
    assert len(references) == 1 and references[0]['frames'] == 10
    assert other['status'] == 'insufficient_reference'


@pytest.mark.parametrize('sigma', [0, -1, float('nan'), float('inf')])
def test_invalid_profile_sigma_is_rejected(sigma):
    with pytest.raises(ValueError, match='stellar_profile_sigma'):
        classify_stellar_profiles([], {'stellar_profile_sigma': sigma})


def test_disabled_profiles_do_not_read_pixels(tmp_path, monkeypatch):
    def fail(*args):
        raise AssertionError('No pixel reading when disabled')
    monkeypatch.setattr('lib.stellar_quality.measure_stellar_profiles', fail)
    mask = np.array([True])
    report = filter_stellar_profiles([SequenceImage(1, True, tmp_path/'missing.fits')], mask,
                                    {'stellar_profile_filter': False})
    assert mask[0] and not report['enabled']


def test_profiles_read_bound_native_file_and_skip_previous_rejections(tmp_path):
    native = write_field(tmp_path/'native.fits')
    converted = tmp_path/'converted.fits'
    fits.writeto(converted, np.ones((10, 10), dtype='float32'))
    image = SequenceImage(1, True, converted, source_path=native.filename,
                          registrations=native.registrations)
    missing = SequenceImage(2, False, tmp_path/'missing.fits')
    mask = np.array([True, False])
    report = filter_stellar_profiles([image, missing], mask, {})
    assert len(report['frames']) == 1
    frame = report['frames'][0]
    assert frame['stars_measured'] >= 30
    assert frame['source'] == str(native.filename)
    assert frame['status'] == 'insufficient_reference'
    assert mask.tolist() == [True, False]


def test_stellar_filter_defaults_are_enabled():
    from lib.light_stacking import SessionStackingProcessor

    defaults = SessionStackingProcessor.CONFIG_DEFAULTS
    assert defaults['stellar_profile_filter'] is True
    assert defaults['stellar_profile_sigma'] == 3


def test_profile_read_errors_preserve_selection_and_are_reported(tmp_path, caplog):
    image = SequenceImage(1, True, tmp_path/'missing.fits')
    image.registrations['R0'] = RegistrationData(5, 5, .9, 0, .01, 200, np.eye(3))
    mask = np.array([True])
    report = filter_stellar_profiles([image], mask, {})
    assert mask[0] and report['inconclusive'] == 1
    assert report['frames'][0]['status'] == 'error'
    assert 'non mesurés' in caplog.text


@pytest.mark.parametrize('mode', ['off', 'auto', 'force'])
def test_pixel_filter_excludes_defects_before_stacking(
    tmp_path: Path, mode: str, caplog: pytest.LogCaptureFixture,
    simulated_registered_sequence: Callable[[Path, str, str], None],
) -> None:
    """Vérifie les exclusions avant stack et les niveaux des détails et bilans."""
    from lib.drizzle import run_stack

    files = []
    for n in range(12):
        path = tmp_path/f'light_{n+1:03d}.fits'
        write_field(path, ['blur', 'double'][n] if n < 2 else 'good')
        files.append(path)
    seq = SirilSequence.from_files(tmp_path/'light_.seq', 'light_', files)
    for image in seq.images:
        image.registrations['R0'] = RegistrationData(5, 5, .9, 0, .01, 200, np.eye(3))
    seq.write()
    original = seq.path.read_bytes()

    class FakeSiril:
        def run_commands(self, script, directory, **kwargs):
            script = _format_commands(script)
            if kwargs.get('name') == '04_applyreg':
                simulated_registered_sequence(directory, 'light_', 'r_light_')
            if '\nstack ' in script:
                selected = SirilSequence.read(tmp_path/'05_stacking/light_.seq')
                assert [i.number for i in selected.images] == list(range(3, 13))
                assert all(i.included for i in selected.images)
                (tmp_path/'final.fit').touch()
            return True

    with caplog.at_level('DEBUG'):
        assert run_stack(FakeSiril(), files, {'drizzle': mode, 'robust_realign': False},
                         tmp_path, tmp_path, 'light_', tmp_path/'final', [_SirilCommand.from_text('requires 1.4.4')],
                         'stack r_light_ rej 3 3 -out=final', 'min')
    assert seq.path.read_bytes() == original
    report = json.loads((tmp_path/'03_quality/stellar_profiles.json').read_text())
    assert report['rejected'] == 2 and report['remaining'] == 10
    assert report['frames'][1]['reasons'] == ['r80', 'elongation', 'elongation_cap']
    assert 'étalement R80 : 2 image(s) retirée(s)' in caplog.text
    assert 'allongement cohérent : 0 image(s) retirée(s)' in caplog.text
    assert 'allongement au-delà du plafond : 0 image(s) retirée(s)' in caplog.text
    rejections = [record for record in caplog.records
                  if record.getMessage().startswith('Rejet profils stellaires')]
    assert len(rejections) == 2
    assert all(record.levelname == 'DEBUG' for record in rejections)
    summaries = [record for record in caplog.records
                 if record.getMessage().startswith('Sélection qualité —')]
    assert summaries and all(record.levelname == 'INFO' for record in summaries)
    final = json.loads((tmp_path/'final.drizzle.json').read_text())
    assert final['stellar_profiles']['rejected'] == 2
    assert final['quality_selection']['independent_retained'] == 10


def test_profile_thresholds_are_stored_once_per_comparable_group() -> None:
    """Les poses référencent des seuils communs, différents selon le groupe."""
    first = [measured_frame(r80=4) for _ in range(8)]
    second = [measured_frame(r80=8) for _ in range(8)]
    for frame in second:
        frame['group'][7] = 1100
    unmatched = measured_frame()
    unmatched['group'][7] = 1600
    references = classify_stellar_profiles(first + second + [unmatched], {})
    assert [reference['reference_id'] for reference in references] == [1, 2]
    assert references[0]['r80']['limit'] == 5
    assert references[1]['r80']['limit'] == 10
    assert all(frame['reference_id'] == 1 for frame in first)
    assert all(frame['reference_id'] == 2 for frame in second)
    assert all('limits' not in frame for frame in first + second + [unmatched])
    assert unmatched['status'] == 'insufficient_reference'
    assert 'reference_id' not in unmatched
