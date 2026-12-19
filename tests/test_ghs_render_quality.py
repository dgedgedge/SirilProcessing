"""Classement de rendu : suffisance, pénalités continues et mesures spatiales."""

import argparse
import json
import math
from copy import deepcopy
from pathlib import Path

import numpy as np
import pytest

from lib.auto_ghs import GHSOptimizer
from lib.config import Config
from lib.ghs_final_stretch import ProtectedGHSFinalizer
from lib.ghs_histogram_shape import histogram_selection_key
from lib.ghs_render_quality import (
    LEVEL_REACH_SHARE, PEAK_WIDTH_WEIGHT, HistogramRenderQuality as Quality,
)
from lib.type_defs import JSONReport


@pytest.fixture
def profile() -> JSONReport:
    """Fournit une enveloppe descendante mesurable avec objectifs lumineux désactivés."""
    return dict(measurable=True, peak=.04, score=0.,
                shape=dict(log_density=np.linspace(4, 1, 61).tolist()),
                shape_preservation=dict(measurable=True, achieved=True, peak_shift=.03,
                                        rejections=[], penalty=0.),
                regression_floor=dict(minimum_count=0.), tail=dict(target=0.))


@pytest.fixture
def measure() -> JSONReport:
    """Mesures de régions fixes dans l'échelle normalisée de l'image."""
    return dict(sky_median=.05, diffuse_median=.15, noise=.01,
                highlight_contrast=.2, local_contrast=.1)


def test_cnr_and_visibility_rewards_saturate(profile: JSONReport, measure: JSONReport) -> None:
    """Un contraste/bruit trois fois supérieur, sans ciel compressé, ne gagne rien après la suffisance."""
    opened = dict(measure, diffuse_median=.25, noise=.02)
    sufficient = Quality.attach(profile, measure, opened, profile, bright_retention=.45)
    excessive = Quality.attach(profile, measure, dict(opened, noise=.02/3), profile,
                               bright_retention=.45)
    assert sufficient['render_quality']['cnr_retention'] == pytest.approx(1.)
    assert excessive['render_quality']['cnr_retention'] == pytest.approx(3.)
    assert excessive['render_quality']['score'] == pytest.approx(sufficient['render_quality']['score'])
    assert sufficient['render_quality']['visibility_reward'] == pytest.approx(.2)


@pytest.mark.parametrize('missing', [None, 0.])
def test_missing_noise_never_certifies_quality(
    profile: JSONReport, measure: JSONReport, missing: float | None,
) -> None:
    """Une mesure absente ou non exploitable ne devient pas un score de qualité nul."""
    output = Quality.attach(profile, measure, dict(measure, noise=missing), profile,
                            bright_retention=.45)
    assert not output['render_quality']['available']
    assert output['render_quality']['score'] is None
    assert not histogram_selection_key(output)[0]
    json.dumps(output, allow_nan=False)


def test_light_targets_do_not_override_useful_contrast(
    profile: JSONReport, measure: JSONReport,
) -> None:
    """Atteindre les deux niveaux ne compense pas une conservation utile de 20 %."""
    faint = Quality.attach(profile, measure, dict(measure, noise=.01/.96), profile,
                           bright_retention=.45)
    pushed = deepcopy(profile)
    pushed.update(regression_floor=dict(minimum_count=10., predicted_log10_count=3.,
                                        reference_covered=True, achieved=True),
                  tail=dict(target=.25, height=.9, achieved=True))
    pushed = Quality.attach(pushed, measure, dict(measure, noise=.01/.2), profile,
                            bright_retention=.45)
    assert pushed['render_quality']['light_reward'] == pytest.approx(1.1)
    assert histogram_selection_key(faint) > histogram_selection_key(pushed)
    assert pushed['render_quality']['cnr_penalty'] > 0


def test_peak_only_breaks_quality_ties(profile: JSONReport, measure: JSONReport) -> None:
    """La qualité prime ; une cible de pic absolue n'est pas imposée."""
    near = Quality.attach(profile, measure, measure, profile, bright_retention=.45)
    far = deepcopy(near)
    far['peak'] = .15
    far['shape_preservation']['peak_shift'] = .14
    assert histogram_selection_key(near) > histogram_selection_key(far)
    far['render_quality']['score'] += .02
    assert histogram_selection_key(far) > histogram_selection_key(near)
    far['shape_preservation']['rejections'] = ['histogram peak displacement']
    assert not histogram_selection_key(far)[0]


def test_bright_compression_is_progressive_including_fusion(
    profile: JSONReport, measure: JSONReport,
) -> None:
    """Un écart infime au seuil reste bénin ; une compression à 8 % coûte davantage."""
    mild = Quality.attach(profile, measure, dict(measure, highlight_contrast=.2*.451), profile,
                          bright_retention=.4523)
    strong = Quality.attach(profile, measure, measure, profile, bright_retention=.4523,
                            composite_before=measure,
                            composite_after=dict(measure, highlight_contrast=.2*.08))
    assert 0 < mild['render_quality']['bright_penalty'] < .001
    assert strong['render_quality']['bright_penalty'] > .3
    assert histogram_selection_key(mild) > histogram_selection_key(strong)
    absent = Quality.attach(profile, measure, dict(measure, highlight_contrast=None), profile,
                            bright_retention=.45)
    assert absent['render_quality']['bright_retention']['starless_highlight_contrast'] is None


def test_shape_excess_is_soft_and_increases_penalty(
    profile: JSONReport, measure: JSONReport,
) -> None:
    """La chute sous 65 % pénalise progressivement sans devenir un rejet de sécurité."""
    mild = deepcopy(profile)
    mild['shape_preservation'].update(achieved=False, rejections=['global histogram flattening'],
                                     drop_retention=.64, minimum_drop_retention=.65)
    strong = deepcopy(mild)
    strong['shape_preservation']['drop_retention'] = .2
    first = Quality.attach(mild, measure, measure, profile, bright_retention=.45)
    last = Quality.attach(strong, measure, measure, profile, bright_retention=.45)
    assert histogram_selection_key(first)[0]
    assert 0 < first['render_quality']['shape_penalty'] < last['render_quality']['shape_penalty']
    assert Quality.hard_shape_rejections(first) == []


def test_middle_rise_uses_smoothed_support_and_fixed_reference(
    profile: JSONReport, measure: JSONReport,
) -> None:
    """Une bosse intermédiaire nouvelle coûte ; la queue et les bosses natives sont exclues."""
    candidate = deepcopy(profile)
    candidate['shape']['log_density'][30:40] = np.linspace(2.5, 2.8, 10).tolist()
    p = Quality.attach(candidate, measure, measure, profile, bright_retention=.45)
    assert p['render_quality']['excess_middle_rise_dex'] == pytest.approx(.3)
    assert p['render_quality']['rise_penalty'] == pytest.approx(4.5)
    native = Quality.attach(candidate, measure, measure, candidate, bright_retention=.45)
    assert native['render_quality']['rise_penalty'] == 0
    tail = deepcopy(profile)
    tail['shape']['log_density'][-5:] = [10., -10., 10., -10., 10.]
    assert Quality.middle_rise(tail) == 0


def test_spatial_measure_matches_full_region_definitions() -> None:
    """Le sondage conserve les voisins spatiaux et les masques de la mesure complète."""
    light = np.random.default_rng(38).uniform(.01, .99, (100, 100)).astype('f4')
    image = np.repeat(light[None], 3, axis=0)
    transformed = np.sqrt(image)
    thresholds = ProtectedGHSFinalizer.thresholds(image, 'human')
    thresholds.update(bright=.75, core=.95)
    from lib.auto_ghs import luminance

    spatial = Quality.sample_measure(luminance(image, 'human'), transformed, thresholds, 'human')
    full = ProtectedGHSFinalizer.measure(image, transformed, thresholds, 'human')
    for key, value in spatial.items():
        if key == 'weak_structure':
            assert value == full[key]
        else:
            assert value == pytest.approx(full[key], rel=1e-5)
    with pytest.raises(ValueError, match='Grille'):
        Quality.sample_measure(light[:2], image, thresholds, 'human')


@pytest.mark.parametrize('name,value', [
    ('ghs_quality_cnr_floor', 0.), ('ghs_quality_cnr_floor', 1.1),
    ('ghs_quality_cnr_floor', True), ('ghs_quality_cnr_floor', float('nan')),
    ('ghs_quality_tail_bonus', -.1), ('ghs_quality_tail_bonus', float('inf')),
    ('ghs_quality_object_target', -.1), ('ghs_quality_object_target', 1.1),
    ('ghs_quality_object_target', True), ('ghs_quality_object_target', float('nan')),
    ('ghs_quality_object_minimum', -.1), ('ghs_quality_object_minimum', 1.1),
    ('ghs_quality_object_minimum', True), ('ghs_quality_object_minimum', float('nan')),
    ('ghs_quality_reference_weight', -.1), ('ghs_quality_reference_weight', 10.1),
    ('ghs_quality_reference_weight', True), ('ghs_quality_reference_weight', float('nan')),
    ('ghs_weak_sigma', .99), ('ghs_weak_sigma', 3.01),
    ('ghs_weak_sigma', True), ('ghs_weak_sigma', float('nan')),
    ('ghs_weak_sigma', float('inf')),
])
def test_invalid_quality_options_are_rejected(name: str, value: float | bool) -> None:
    """Les domaines et les valeurs non finies sont vérifiés pour CLI et configuration."""
    with pytest.raises(ValueError, match=name.replace('_', '-')):
        Quality.validate_options(argparse.Namespace(**{name: value}))


def test_quality_options_follow_saved_and_cli_priority(tmp_path: Path) -> None:
    """Les options appartiennent au moteur qualité et respectent CLI > JSON > défauts."""
    config = Config(tmp_path/'settings.json')
    parser = argparse.ArgumentParser()
    config.register(GHSOptimizer, parser)
    args = config.parse_args(parser, [])
    assert args.ghs_quality_cnr_floor == .9
    assert args.ghs_quality_tail_bonus == .1
    assert args.ghs_quality_reference_weight == 1.
    assert args.ghs_quality_object_target == .1
    assert args.ghs_quality_object_minimum == .75
    assert args.ghs_weak_sigma == 1.1
    config.set('ghs_weak_sigma', 1.5)
    config.set('ghs_quality_cnr_floor', .85)
    parser = argparse.ArgumentParser()
    config.register(GHSOptimizer, parser)
    assert config.parse_args(parser, []).ghs_quality_cnr_floor == .85
    assert config.parse_args(parser, []).ghs_weak_sigma == 1.5
    assert config.parse_args(parser, ['--ghs-weak-sigma', '3']).ghs_weak_sigma == 3.
    assert config.parse_args(parser, ['--ghs-quality-cnr-floor', '.95']).ghs_quality_cnr_floor == .95


def test_quality_and_full_measure_share_custom_weak_threshold(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Les mesures rapides et complètes transmettent le seuil aux mêmes masques fixes."""
    from lib.auto_ghs import luminance
    from lib.ghs_weak_structure import WeakStructureEvaluator, WeakStructureQuality
    y, x = np.indices((160, 160))
    light = (.02+.035*np.exp(-((x-80)**2+(y-80)**2)/600)
             + np.random.default_rng(73).normal(0, .001, x.shape))
    image = np.repeat(light[None], 3, axis=0)
    thresholds = ProtectedGHSFinalizer.thresholds(image, 'human')
    model = WeakStructureEvaluator(luminance(image, 'human'), weak_sigma=1.8)

    def unexpected(*args: object, **kwargs: object) -> None:
        """Refuse toute redétection pendant l'exploitation d'une instance préparée."""
        pytest.fail('La mesure a reconstruit les masques')

    monkeypatch.setattr(WeakStructureQuality, 'classify_grid', unexpected)
    sampled = Quality.sample_measure(luminance(image, 'human'), image, thresholds,
                                     'human', weak_sigma=1.8, weak_evaluator=model)
    full = ProtectedGHSFinalizer.measure(image, image, thresholds, 'human',
                                        weak_sigma=1.8, weak_evaluator=model)
    assert sampled['weak_structure']['sigma_thresholds']['weak'] == 1.8
    assert sampled['weak_structure']['faint_count'] == full['weak_structure']['faint_count']


@pytest.mark.parametrize('key', ['sky_median', 'diffuse_median', 'noise', 'highlight_contrast'])
def test_nonfinite_measurement_is_rejected(
    profile: JSONReport, measure: JSONReport, key: str,
) -> None:
    """Une mesure non finie ne devient ni un bonus valide ni un zéro implicite."""
    with pytest.raises(ValueError, match='non finie'):
        Quality.attach(profile, measure, dict(measure, **{key: float('nan')}), profile,
                       bright_retention=.45)


def test_sky_compression_cannot_masquerade_as_useful_cnr(
    profile: JSONReport, measure: JSONReport,
) -> None:
    """Un GHS qui écrase vingt fois le bruit écrase aussi les détails du ciel."""
    retained = Quality.attach(profile, measure, dict(measure, diffuse_median=.25, noise=.02),
                              profile, bright_retention=.45)
    crushed = Quality.attach(profile, measure, dict(measure, diffuse_median=.25, noise=.0005),
                             profile, bright_retention=.45)
    assert crushed['render_quality']['cnr_reward'] == retained['render_quality']['cnr_reward']
    assert crushed['render_quality']['sky_compression_penalty'] > .3
    assert histogram_selection_key(retained) > histogram_selection_key(crushed)


def test_a_new_secondary_mode_cannot_hide_the_left_valley(
    profile: JSONReport, measure: JSONReport,
) -> None:
    """Déplacer le pic dominant après un creux ne permet pas d'ignorer ce creux."""
    reference = dict(profile, prepeak_valley_dex=.05)
    distorted = dict(profile, prepeak_valley_dex=.5)
    first = Quality.attach(reference, measure, measure, reference, bright_retention=.45)
    last = Quality.attach(distorted, measure, measure, reference, bright_retention=.45)
    assert first['render_quality']['prepeak_valley_penalty'] == 0
    assert last['render_quality']['prepeak_valley_penalty'] > 5
    assert histogram_selection_key(first) > histogram_selection_key(last)
    unknown = Quality.attach(distorted, measure, measure, profile, bright_retention=.45)
    assert unknown['render_quality']['reference_prepeak_valley_dex'] is None
    assert unknown['render_quality']['excess_prepeak_valley_dex'] is None


def test_the_first_post_peak_region_is_also_checked(profile: JSONReport) -> None:
    """Une bosse dans les premiers 15 % ne peut pas être sautée une seconde fois."""
    profile['shape']['log_density'][:8] = [4., 3.5, 3., 3.1, 3.2, 3.3, 3.4, 3.5]
    profile['shape']['log_density'][8:] = np.linspace(3.45, 1., 53).tolist()
    assert Quality.middle_rise(profile) == pytest.approx(.5)


def test_a_double_initial_peak_is_penalized_even_when_the_body_spline_is_monotone(
    profile: JSONReport, measure: JSONReport,
) -> None:
    """Deux bosses initiales ne peuvent gagner grâce aux seuls bonus de queue."""
    reference = dict(profile, initial_peak=dict(secondary_rise_fraction=0.))
    double = dict(profile, initial_peak=dict(secondary_rise_fraction=.16),
                  regression_floor=dict(minimum_count=10., predicted_log10_count=2.,
                                        reference_covered=True),
                  tail=dict(target=.25, height=.3))
    before = Quality.attach(reference, measure, measure, reference, bright_retention=.45)
    after = Quality.attach(double, measure, measure, reference, bright_retention=.45)
    assert after['render_quality']['rise_penalty'] == 0
    assert after['render_quality']['initial_peak_penalty'] == pytest.approx(1.28)
    assert histogram_selection_key(before) > histogram_selection_key(after)
    native = Quality.attach(double, measure, measure, double, bright_retention=.45)
    assert native['render_quality']['initial_peak_penalty'] == 0
    unknown = Quality.attach(double, measure, measure, profile, bright_retention=.45)
    assert unknown['render_quality']['reference_initial_peak_rise_fraction'] is None
    assert unknown['render_quality']['excess_initial_peak_rise_fraction'] is None


def test_new_ratio_policy_does_not_charge_obsolete_global_shape_metrics(
    profile: JSONReport, measure: JSONReport,
) -> None:
    """Une variation globale conforme aux ratios ne reçoit aucun coût caché."""
    candidate = deepcopy(profile)
    candidate['shape_preservation'].update(
        policy='shoulder_and_slope_ratios', penalty=0.,
        drop_retention=.2, minimum_drop_retention=.65,
        distance=.8, maximum_shape_distance=.15,
    )
    measured = Quality.attach(candidate, measure, measure, profile, bright_retention=.45)
    assert measured['render_quality']['shape_penalty'] == 0


@pytest.mark.parametrize('prediction', [-1.5, 0., 1., 1.5, 2., 3.])
def test_reference_level_progress_is_logarithmic_and_has_high_weight(
    prediction: float, profile: JSONReport, measure: JSONReport,
) -> None:
    """Le point dédié mêle progression lointaine et log10(1+N), plafonné à la cible."""
    near = np.log10(1+10**prediction)/np.log10(101)
    progress = 1. if prediction >= 2 else .15+.85*(near+(prediction+3)/5)/2
    candidate = deepcopy(profile)
    candidate['regression_floor'] = dict(minimum_count=100., predicted_log10_count=prediction,
                                         reference_covered=True)
    result = Quality.attach(candidate, measure, measure, profile, bright_retention=.45)
    quality = result['render_quality']
    assert quality['reference_progress'] == pytest.approx(progress)
    assert quality['reference_reward'] == pytest.approx(progress)
    assert quality['reference_weight'] == 1.
    assert quality['tail_reward'] == 0


def test_reference_height_can_drive_selection_inside_ratio_tolerances(
    profile: JSONReport, measure: JSONReport,
) -> None:
    """Deux rendus conformes aux ratios sont départagés fortement par le niveau à 0,8."""
    low, high = deepcopy(profile), deepcopy(profile)
    for candidate, prediction in ((low, 1.), (high, 1.5)):
        candidate['shape_preservation'].update(policy='shoulder_and_slope_ratios', penalty=0.)
        candidate['regression_floor'] = dict(minimum_count=100., predicted_log10_count=prediction,
                                             reference_covered=True)
    first = Quality.attach(low, measure, measure, profile, bright_retention=.45)
    last = Quality.attach(high, measure, measure, profile, bright_retention=.45)
    assert last['render_quality']['score']-first['render_quality']['score'] == pytest.approx(
        .85*(np.log10((1+10**1.5)/11)/np.log10(101)+.5/5)/2)
    assert histogram_selection_key(last) > histogram_selection_key(first)


@pytest.mark.parametrize('target', [1., 10., 100.])
def test_reference_level_rewards_progress_below_one_pixel_per_bin(
    target: float, profile: JSONReport, measure: JSONReport,
) -> None:
    """Approcher 0,8 sous un pixel par classe rapporte déjà, sans saut à 0 dex."""
    def reward(prediction: float | None) -> float:
        """Lit le bonus à 0,8 pour une prédiction en log10 d'effectif."""
        candidate = deepcopy(profile)
        candidate['regression_floor'] = dict(
            minimum_count=target, predicted_log10_count=prediction,
            reference_covered=prediction is not None)
        result = Quality.attach(candidate, measure, measure, profile, bright_retention=.45)
        return result['render_quality']['reference_reward']

    rewards = [reward(value) for value in (None, -4., -1.4, -.5, -1e-9, 1e-9)]
    assert rewards[0] == 0
    assert all(a < b or a == b == 1 for a, b in zip(rewards, rewards[1:]))
    # Un dex gagné loin de la cible rapporte assez pour guider la recherche.
    assert rewards[2]-rewards[1] > .05 and rewards[2] < .5
    assert rewards[-1]-rewards[-2] < 1e-6


def weak_measure(measure: JSONReport, sky: float, body: float, **changes: object) -> JSONReport:
    """Ajoute un objet détecté mesuré sur une référence fixe commune."""
    candidate = dict(sky_median=sky, object_median=body, faint_median=body,
                     contrast=None, cnr=None, sky_upper_median=sky)
    return dict(measure, weak_structure=dict(
        available=True, reference_sha256='same', candidate=candidate, **changes))


def test_object_visibility_grows_past_the_diffuse_doubling(
    profile: JSONReport, measure: JSONReport,
) -> None:
    """Niveaux : b3 ouvre le disque ; un diffus déjà doublé ne l'efface plus."""
    before = weak_measure(measure, .016, .038)
    opened = dict(measure, diffuse_median=.25, noise=.02)
    def score(sky: float, body: float) -> JSONReport:
        """Évalue un rendu dont seule l'ouverture de l'objet diffère."""
        return Quality.attach(profile, before, weak_measure(opened, sky, body), profile,
                              bright_retention=.45)['render_quality']

    dark, wide = score(.034, .083), score(.067, .169)
    assert dark['object_visibility']['separation'] == pytest.approx(.049)
    assert wide['visibility_reward'] == pytest.approx(.5)
    assert wide['score'] > dark['score']
    # Saturation à la cible, et aucun gain à relever le ciel avec l'objet.
    assert score(.088, .227)['visibility_reward'] == pytest.approx(.5)
    assert score(.174, .283)['visibility_reward'] < wide['visibility_reward']


def test_object_visibility_falls_back_without_a_shared_measured_object(
    profile: JSONReport, measure: JSONReport,
) -> None:
    """Objet absent, autre référence ou cible nulle : le diffus global reste mesuré."""
    opened = dict(measure, diffuse_median=.25, noise=.02)
    before, after = weak_measure(measure, .016, .038), weak_measure(opened, .067, .169)
    other = deepcopy(after)
    other['weak_structure']['reference_sha256'] = 'other'
    missing = deepcopy(after)
    missing['weak_structure']['candidate']['object_median'] = None
    for first, last, target in ((measure, opened, .1), (before, other, .1),
                                (before, missing, .1), (before, after, 0.)):
        quality = Quality.attach(profile, first, last, profile, bright_retention=.45,
                                 object_target=target)['render_quality']
        assert quality['object_visibility'] == dict(available=False)
        assert quality['visibility_reward'] == pytest.approx(.2)
    after['weak_structure']['candidate']['object_median'] = float('nan')
    with pytest.raises(ValueError, match='objets'):
        Quality.attach(profile, before, after, profile, bright_retention=.45)


@pytest.mark.parametrize('penalty,reason', [
    (8., 'histogram slope ratio inversion'),
    (10., 'histogram slope ratio distortion'),
])
def test_full_reference_bonus_cannot_hide_a_strong_ratio_penalty(
    penalty: float, reason: str, profile: JSONReport, measure: JSONReport,
) -> None:
    """Le poids fort à 0,8 guide les rendus conformes sans sauver les ratios interdits."""
    low, high = deepcopy(profile), deepcopy(profile)
    low['shape_preservation'].update(policy='shoulder_and_slope_ratios', penalty=0.)
    high['shape_preservation'].update(policy='shoulder_and_slope_ratios', penalty=penalty,
                                      achieved=False, rejections=[reason])
    low['regression_floor'] = dict(minimum_count=100., predicted_log10_count=1., reference_covered=True)
    high['regression_floor'] = dict(minimum_count=100., predicted_log10_count=2., reference_covered=True)
    first = Quality.attach(low, measure, measure, profile, bright_retention=.45)
    last = Quality.attach(high, measure, measure, profile, bright_retention=.45)
    assert last['render_quality']['reference_reward'] == 1.
    assert histogram_selection_key(first) > histogram_selection_key(last)


def test_dark_mode_cannot_be_compensated_by_any_quality_bonus(
    profile: JSONReport, measure: JSONReport,
) -> None:
    """Une excellente note ne rend pas admissible une nouvelle seconde bosse."""
    reference = dict(profile, low_light_modes=dict(measurable=True, prominence_fraction=0.))
    candidate = dict(profile, low_light_modes=dict(measurable=True, prominence_fraction=.8))
    candidate = Quality.attach(candidate, measure, measure, reference, bright_retention=.45)
    candidate['render_quality']['score'] = 100.
    assert Quality.hard_shape_rejections(candidate) == ['new low-light histogram mode']
    assert not histogram_selection_key(candidate)[0]
    assert 'low_light_mode_guard' not in profile


@pytest.mark.parametrize('initial,final,rejected', [
    (0., .01, False), (0., .02, False), (0., .0201, True),
    (.6, .6, False), (.6, .615, False), (.6, .63, True), (.8, .2, False),
])
def test_dark_mode_guard_compares_to_the_fixed_reference(
    initial: float, final: float, rejected: bool,
) -> None:
    """Les bosses natives sont tolérées, mais pas leur aggravation cumulative."""
    reference = dict(low_light_modes=dict(measurable=True, prominence_fraction=initial))
    candidate = dict(low_light_modes=dict(measurable=True, prominence_fraction=final))
    guard = Quality.low_light_mode_guard(reference, candidate)
    assert bool(guard['rejections']) is rejected
    assert guard['excess_prominence_fraction'] == pytest.approx(max(0., final-initial))


def test_dark_mode_guard_missing_reference_remains_unknown() -> None:
    """La lecture d'un ancien rapport ne certifie pas une référence absente."""
    candidate = dict(low_light_modes=dict(measurable=True, prominence_fraction=.8))
    guard = Quality.low_light_mode_guard({}, candidate)
    assert guard['achieved'] is None
    assert guard['reference_prominence_fraction'] is None
    assert guard['rejections'] == []


@pytest.mark.parametrize('value', [np.nan, np.inf, -.1, 1.1])
def test_dark_mode_guard_rejects_invalid_prominence(value: float) -> None:
    """Une mesure invalide ne peut pas neutraliser silencieusement la garde."""
    candidate = dict(low_light_modes=dict(measurable=True, prominence_fraction=value))
    with pytest.raises(ValueError, match='Proéminence'):
        Quality.low_light_mode_guard({}, candidate)


def test_dark_mode_annotation_distinguishes_a_hard_rejection(
    profile: JSONReport, measure: JSONReport,
) -> None:
    """L'encart annonce la garde et son rejet, au lieu d'une simple pénalité."""
    from lib.ghs_diagnostics import _render_quality_annotation

    reference = dict(profile, low_light_modes=dict(measurable=True, prominence_fraction=0.))
    candidate = dict(profile, low_light_modes=dict(measurable=True, prominence_fraction=.8))
    graded = Quality.attach(candidate, measure, measure, reference, bright_retention=.45)
    annotation = '\n'.join(_render_quality_annotation(graded))
    assert '80.0 % (maximum 2.0 %)' in annotation
    assert 'REJET : nouvelle bosse' in annotation


def test_noise_beyond_the_object_target_breaks_near_ties_continuously(
    profile: JSONReport, measure: JSONReport,
) -> None:
    """Le dépassement bruité coûte peu ; la cible et un ciel moins bruité ne coûtent rien."""
    before = weak_measure(measure, .016, .038)

    def grade(body: float, noise: float, first: JSONReport = before) -> JSONReport:
        """Évalue un fond dont l'ouverture et le bruit du ciel diffèrent seuls."""
        opened = dict(measure, diffuse_median=1.2, noise=noise)
        return Quality.attach(profile, first, weak_measure(opened, .06, body), profile,
                              bright_retention=.45)['render_quality']

    reached, modest, excessive = grade(.16, .05), grade(.18, .05), grade(.22, .05)
    assert reached['overshoot_noise_penalty'] == pytest.approx(0., abs=1e-12)
    assert grade(.1601, .05)['overshoot_noise_penalty'] < 1e-4
    assert 0 < modest['overshoot_noise_penalty'] < excessive['overshoot_noise_penalty'] < .03
    assert modest['score'] > excessive['score']
    assert excessive['overshoot_noise_penalty'] < grade(.22, .08)['overshoot_noise_penalty']
    assert grade(.22, .005)['overshoot_noise_penalty'] == 0.
    # Une entrée déjà plus ouverte que la cible n'est pas pénalisée à l'identité.
    assert grade(.22, .05, weak_measure(measure, .06, .22))['overshoot_noise_penalty'] == 0.
    # Sans objet mesuré, aucun dépassement n'est inventé.
    plain = Quality.attach(profile, measure, dict(measure, noise=.05, diffuse_median=1.2), profile,
                           bright_retention=.45)['render_quality']
    assert plain['object_overshoot'] == plain['overshoot_noise_penalty'] == 0.


def test_fallback_level_bonus_shrinks_with_the_separation_already_obtained(
    profile: JSONReport, measure: JSONReport,
) -> None:
    """Le bonus à 0,8 est entier à la cible, puis décroît en cible/séparation."""
    before = weak_measure(measure, .016, .038)
    level = dict(profile, regression_floor=dict(minimum_count=10., predicted_log10_count=1.2,
                                                reference_covered=True))

    def grade(body: float, reference: JSONReport, **extra: float) -> JSONReport:
        """Évalue un niveau à 0,8 atteint pour une ouverture donnée."""
        opened = dict(measure, diffuse_median=1.2)
        return Quality.attach(level, before, weak_measure(opened, .06, body), reference,
                              bright_retention=.45, **extra)['render_quality']

    fallback = dict(profile, search_entry_fallback=True)
    reached, opened, excessive = (grade(body, fallback) for body in (.16, .22, .51))
    assert reached['reference_reward'] == pytest.approx(1.)
    assert opened['reference_damping'] == pytest.approx(.1/.16)
    assert excessive['reference_reward'] == pytest.approx(.1/.45)
    assert grade(.51, profile)['reference_damping'] == 1.
    assert grade(.51, profile)['reference_reward'] == pytest.approx(1.)
    # Objet non mesurable : rien ne borne l'ouverture, donc aucun bonus.
    blind = Quality.attach(level, measure, measure, fallback, bright_retention=.45)
    assert blind['render_quality']['reference_reward'] == 0.


def test_a_wider_initial_peak_costs_continuously_and_a_narrower_one_nothing(
    profile: JSONReport, measure: JSONReport,
) -> None:
    """Un doublement de largeur coûte le poids ; une largeur absente n'est pas zéro."""
    reference = dict(profile, initial_peak=dict(secondary_rise_fraction=0., fall_width=.02))

    def grade(width: float | None) -> JSONReport:
        """Évalue un profil ne différant que par la largeur de son pic."""
        peak = dict(secondary_rise_fraction=0., fall_width=width)
        return Quality.attach(dict(profile, initial_peak=peak), measure, measure, reference,
                              bright_retention=.45)['render_quality']

    assert grade(.02)['peak_width_penalty'] == grade(.01)['peak_width_penalty'] == 0.
    assert grade(.04)['peak_width_penalty'] == pytest.approx(PEAK_WIDTH_WEIGHT)
    assert grade(.08)['peak_width_penalty'] == pytest.approx(2*PEAK_WIDTH_WEIGHT)
    assert grade(.02)['score'] > grade(.0201)['score'] > grade(.04)['score']
    unknown = grade(None)
    assert unknown['initial_peak_widening_log2'] is None and unknown['peak_width_penalty'] == 0.
    for invalid in (0., -1., float('nan')):
        with pytest.raises(ValueError, match='Largeur'):
            grade(invalid)


@pytest.mark.parametrize('end,expected', [(0., 0.), (.4, .075), (.8, .15), (.9, .15), (None, 0.)])
def test_level_progress_without_coverage_follows_the_support_only(
    end: float | None, expected: float,
) -> None:
    """Sans support à 0,8, la portée guide la recherche sans niveau extrapolé."""
    floor = dict(minimum_count=10., predicted_log10_count=None, reference_covered=False,
                 support_end=end)
    assert Quality.level_progress(floor) == pytest.approx(expected)
    assert Quality.level_progress(dict(floor, minimum_count=0.)) == 0.


@pytest.mark.parametrize('fraction,penalty', [
    (0., 0.), (.0005, 0.), (.0015, .25), (.0025, .5), (.5, .5)])
def test_saturation_of_the_brightest_channel_is_penalized(
    fraction: float, penalty: float, profile: JSONReport, measure: JSONReport,
) -> None:
    """La saturation est libre sous 0,05 % puis coûte jusqu'à un demi-point."""
    def grade(value: float) -> JSONReport:
        """Évalue le même fond pour une part saturée donnée."""
        candidate = dict(deepcopy(profile), regression_floor=dict(
            minimum_count=10., predicted_log10_count=None, reference_covered=False,
            saturated_fraction=value))
        return Quality.attach(candidate, measure, measure, profile,
                              bright_retention=.45)['render_quality']

    assert grade(fraction)['saturation_penalty'] == pytest.approx(penalty)
    assert grade(0.)['score']-grade(fraction)['score'] == pytest.approx(penalty)
    with pytest.raises(ValueError, match='saturée'):
        grade(np.nan)


@pytest.mark.parametrize('reference,entry,candidate,rejected', [
    (.02, .02, .044, False), (.02, .02, .046, True), (.02, .045, .05, False), (.02, .045, .06, True)])
def test_presentation_cannot_widen_the_initial_peak(
    reference: float, entry: float, candidate: float, rejected: bool,
) -> None:
    """Le cumul est borné, sans refuser une entrée déjà plus large."""
    profiles = [dict(initial_peak=dict(fall_width=value)) for value in (reference, entry, candidate)]
    assert bool(Quality.presentation_peak_rejections(*profiles)) is rejected
    assert Quality.presentation_peak_rejections({}, *profiles[1:]) == []


def extended_measure(sky: float, extended: float | None, noise: float = .01) -> JSONReport:
    """Construit une mesure dont seule la partie étendue varie."""
    return dict(weak_structure=dict(available=True, reference_sha256='same', candidate=dict(
        sky_median=sky, extended_median=extended, noise=noise)))


def test_extended_visibility_is_weighted_by_the_reference_cnr() -> None:
    """Une galaxie ouvre ses bras ; un disque noyé dans le bruit n'impose rien."""
    from lib.ghs_weak_structure import WeakStructureQuality as Weak

    clear = Weak.extended_visibility(extended_measure(.02, .06), extended_measure(.02, .045), .05, 2.)
    assert clear['reliability'] == 1. and clear['progress'] == pytest.approx(.5*min(1., (.025/.065)/.4))
    noisy = Weak.extended_visibility(
        extended_measure(.02, .06, .08), extended_measure(.02, .07), .05, 2.)
    assert noisy['reliability'] == pytest.approx(.25) and noisy['progress'] == pytest.approx(1.)
    assert not Weak.extended_visibility(
        extended_measure(.02, None), extended_measure(.02, .07), .05, 2.)['available']
    with pytest.raises(ValueError, match='étendues'):
        Weak.extended_visibility(extended_measure(.02, .06), extended_measure(.02, .07), 0., 2.)


def linked_measure(sky: float, linked: float | None, noise: float = .001,
                   count: int = 1000, reference: str = 'same') -> JSONReport:
    """Construit une mesure dont seule la faible émission reliée varie."""
    return dict(weak_structure=dict(available=True, reference_sha256=reference, candidate=dict(
        sky_median=sky, linked_faint_median=linked, linked_faint_count=count, noise=noise)))


def test_linked_faint_reward_ignores_an_opening_driven_by_sky_noise() -> None:
    """Ouvrir la zone en gonflant le bruit du ciel rapporte moins ; la médiane fait foi."""
    from lib.ghs_weak_structure import WeakStructureQuality as Weak

    before = linked_measure(.02, .03)
    clean = Weak.linked_faint_visibility(before, linked_measure(.02, .0325), .025, 3.)
    assert clean['reliability'] == 1. and clean['progress'] == pytest.approx(.5)
    assert clean['cnr_retention'] == pytest.approx(1.25)
    pumped = Weak.linked_faint_visibility(before, linked_measure(.02, .0325, .003), .025, 3.)
    assert pumped['progress'] == pytest.approx(.5*1.25/3)
    beam = 4*math.pi*Weak.EXTENDED_SCALES[0]**2
    small, large = (Weak.linked_faint_visibility(
        linked_measure(.02, .03, .01, count), linked_measure(.02, .0325), .025, 3.)
        for count in (int(beam), int(100*beam)))
    assert small['reliability'] == pytest.approx(1/3) and large['reliability'] == 1.
    assert not Weak.linked_faint_visibility(
        before, linked_measure(.02, .0325, reference='other'), .025, 3.)['available']
    assert not Weak.linked_faint_visibility(
        linked_measure(.02, None), linked_measure(.02, .0325), .025, 3.)['available']
    with pytest.raises(ValueError, match='reliée'):
        Weak.linked_faint_visibility(before, linked_measure(.02, .0325), 0., 3.)


def test_new_black_pixels_beyond_the_entry_are_penalized(
    profile: JSONReport, measure: JSONReport,
) -> None:
    """Un ciel passé au noir pendant la recherche coûte, pas celui de l'entrée."""
    first = dict(measure, dark_fraction=.004)
    quality = [Quality.attach(profile, first, dict(measure, dark_fraction=dark), profile,
                              bright_retention=.45)['render_quality']
               for dark in (.02, .074, .19)]
    assert [item['dark_penalty'] for item in quality] == pytest.approx([0., .5, 1.])
    assert quality[0]['score']-quality[2]['score'] == pytest.approx(1.)
    linear = Quality.attach(profile, dict(measure, dark_fraction=1.), dict(measure, dark_fraction=.9),
                            profile, bright_retention=.45)['render_quality']
    assert linear['dark_penalty'] == 0.
    unmeasured = Quality.attach(profile, measure, dict(measure, dark_fraction=.5), profile,
                                bright_retention=.45)['render_quality']
    assert unmeasured['dark_penalty'] == 0. and unmeasured['dark_excess'] is None


def test_dark_background_bonus_decreases_when_the_sky_is_crushed(
    profile: JSONReport, measure: JSONReport,
) -> None:
    """Un ciel au noir par compression ne garde pas le bonus de sobriété."""
    def weak(sky: float) -> JSONReport:
        """Construit une structure faible suffisante, seul le ciel variant."""
        return dict(available=True, reference_sha256='same', candidate=dict(
            sky_median=sky, sky_upper_median=sky, object_median=.3, faint_median=.2,
            contrast=.6, cnr=10., noise=.01))

    first = dict(measure, weak_structure=weak(.06))
    ordinary, crushed = (Quality.attach(
        profile, first, dict(measure, noise=factor*measure['noise'], weak_structure=weak(.03)),
        profile, bright_retention=.45)['render_quality'] for factor in (.7, .35))
    assert ordinary['background_discount'] == pytest.approx(0.)
    assert crushed['weak_structure']['background_reward'] == pytest.approx(.5)
    assert crushed['background_discount'] == pytest.approx(.25)
    assert crushed['sky_compression_penalty'] == pytest.approx(2*(1-.35/.5)**2)


@pytest.mark.parametrize('target', [1e-3, 1e-4])
def test_level_progress_with_a_target_at_or_below_the_floor_stays_bounded(target: float) -> None:
    """Une cible sous le plancher logarithmique ne divise pas par zéro ni ne sature la part lointaine."""
    floor = dict(minimum_count=target, predicted_log10_count=-5., reference_covered=True)
    progress = Quality.level_progress(floor)
    near = math.log10(1+1e-5)/math.log10(1+target)
    assert progress == pytest.approx(LEVEL_REACH_SHARE+(1-LEVEL_REACH_SHARE)*near/2)


def test_linked_faint_reward_enters_the_render_score(
    profile: JSONReport, measure: JSONReport,
) -> None:
    """Ouvrir la faible émission reliée augmente le score du seul bonus publié."""
    from lib.ghs_render_quality import (
        LINKED_FAINT_FULL_SIGNIFICANCE, LINKED_FAINT_TARGET, LINKED_FAINT_WEIGHT,
    )
    from lib.ghs_weak_structure import WeakStructureQuality as Weak

    def weak(linked: float) -> JSONReport:
        """Construit une structure faible suffisante, seule la zone reliée variant."""
        return dict(available=True, reference_sha256='same', candidate=dict(
            sky_median=.03, sky_upper_median=.03, object_median=.3, faint_median=.2,
            contrast=.6, cnr=10., noise=.003, linked_faint_median=linked,
            linked_faint_count=60))

    first = dict(measure, weak_structure=weak(.035))
    flat, opened = (Quality.attach(profile, first, dict(measure, weak_structure=weak(value)),
                                   profile, bright_retention=.45)['render_quality']
                    for value in (.035, .045))
    rewards = []
    for value in (.035, .045):
        linked = Weak.linked_faint_visibility(first, dict(measure, weak_structure=weak(value)),
                                              LINKED_FAINT_TARGET, LINKED_FAINT_FULL_SIGNIFICANCE)
        rewards.append(LINKED_FAINT_WEIGHT*linked['reliability']*linked['progress'])
    assert [flat['linked_faint_reward'], opened['linked_faint_reward']] == pytest.approx(rewards)
    assert rewards[1] > rewards[0] > 0
    assert 0 < opened['linked_faint_visibility']['reliability'] < 1
    assert opened['score']-flat['score'] == pytest.approx(rewards[1]-rewards[0])
