"""Courbe asinh simple de la couche étoiles : gardes d'élargissement et de fond."""

import numpy as np
import pytest

from lib import star_rendering
from lib.star_rendering import ConservativeStarRenderer
from lib.stretch_transfer import CumulativeStretchTransform, asinh_rgb, stellar_operation


def star_field(noise: float = 0., count: int = 144) -> np.ndarray:
    """Construit des étoiles gaussiennes d'amplitudes étalées sur un fond nul ou bruité."""
    rng = np.random.default_rng(7)
    y, x = np.indices((288, 288))
    light = np.zeros(y.shape)
    for index, amplitude in enumerate(np.geomspace(.6, 2e-4, count)):
        cy, cx = 12+24*(index // 12)+rng.uniform(-.4, .4), 12+24*(index % 12)+rng.uniform(-.4, .4)
        light += amplitude*np.exp(-((x-cx)**2+(y-cy)**2)/(2*1.3**2))
    if noise:
        light += np.abs(rng.normal(0, noise, light.shape))
    return np.clip(np.array([light, .8*light, .6*light]), 0, 1).astype(np.float32)


def test_asinh_choice_is_the_strongest_curve_under_the_widening_guard() -> None:
    """La force retenue est admise, la suivante essayée refusée ; la courbe est globale."""
    data = star_field()
    rendered, report = ConservativeStarRenderer.render(data, curve='asinh', asinh_max_widening=1.3)
    search = report['asinh_search']
    chosen = search['selected_strength']
    assert report['strength'] == chosen and report['faint_boost'] == 1.
    accepted = [item['strength'] for item in search['trials'] if item['accepted']]
    refused = [item['strength'] for item in search['trials'] if not item['accepted']]
    assert chosen == max(accepted) and refused and min(refused) > chosen
    assert all(item['widening'] <= 1.3 for item in search['trials'] if item['accepted'])
    assert report['visible_widening']['maximum_group_median_ratio'] is not None
    np.testing.assert_allclose(rendered, asinh_rgb(data, chosen, .85, 1., 'human', 1.),
                               atol=1e-6)
    replay = CumulativeStretchTransform((0., 1.), [{
        'kind': 'stars', 'strength': chosen, 'ceiling': .85, 'faint_boost': 1.,
        'histogram_strength': 0., 'color_mode': 'human', 'channel_ceiling': 1.}]).apply_rgb(data)
    np.testing.assert_allclose(replay, rendered, atol=1e-5)
    assert report['visibility']['above_threshold'] >= report['histogram_balance']['before']['above_threshold']


def test_a_looser_widening_limit_allows_a_stronger_curve() -> None:
    """Relâcher la garde d'élargissement ne peut que monter la force retenue."""
    data = star_field()
    strict = ConservativeStarRenderer.render(data, curve='asinh', asinh_max_widening=1.1)[1]
    loose = ConservativeStarRenderer.render(data, curve='asinh', asinh_max_widening=2.)[1]
    assert loose['strength'] > strict['strength']
    assert loose['visibility']['above_threshold'] >= strict['visibility']['above_threshold']


def test_background_veil_limits_the_strength(monkeypatch: pytest.MonkeyPatch) -> None:
    """Un résidu de fond relevé au-delà du niveau toléré refuse la force."""
    data = star_field(noise=2e-6)
    monkeypatch.setattr(star_rendering, 'ASINH_BACKGROUND_LEVEL', 1e-4)
    report = ConservativeStarRenderer.render(data, curve='asinh', asinh_max_widening=50.)[1]
    search = report['asinh_search']
    refused = [item for item in search['trials'] if not item['accepted']]
    assert refused and all(item['background_level'] > 1e-4 for item in refused)
    assert report['strength'] < star_rendering.ASINH_STRENGTHS[-1]


def test_asinh_rejects_invalid_settings() -> None:
    """Une courbe inconnue ou une limite sous 1 lève une erreur explicite."""
    data = star_field()
    with pytest.raises(ValueError, match='Courbe'):
        ConservativeStarRenderer.render(data, curve='spline')
    with pytest.raises(ValueError, match='Élargissement'):
        ConservativeStarRenderer.render(data, curve='asinh', asinh_max_widening=.9)


def test_widening_guard_ignores_the_brightest_and_invisible_stars() -> None:
    """Les pics les plus brillants et les étoiles sous le seuil visible ne pilotent pas la garde."""
    data = star_field()
    positions = star_rendering.stellar_peak_positions(data)
    guard = star_rendering.VisibleStarWidening(data, positions)
    assert guard.rows.size == positions[0].size - star_rendering.WIDENING_EXCLUDED_BRIGHTEST
    assert data.max(axis=0)[guard.rows, guard.columns].max() < np.sort(
        data.max(axis=0)[positions])[-star_rendering.WIDENING_EXCLUDED_BRIGHTEST]
    unchanged = guard.measure(data*1.)
    assert all(item['median_ratio'] in (None, 1.) for item in unchanged['groups'])
    dim = guard.measure(data*1e-3)
    assert dim['maximum_group_median_ratio'] is None


def test_recorded_recipe_replays_the_selected_render() -> None:
    """La recette déduite du rapport, comme dans la chaîne, rejoue exactement le rendu."""
    data = star_field()
    rendered, report = ConservativeStarRenderer.render(data, curve='asinh')
    operation = stellar_operation(report, report['histogram_balance'])
    replay = CumulativeStretchTransform((0., 1.), [operation]).apply_rgb(data)
    np.testing.assert_allclose(replay, rendered, atol=1e-5)


def test_few_stars_fall_back_to_the_axial_width_guard() -> None:
    """Trop peu d'étoiles pour les groupes : la FWHM axiale borne encore la force."""
    data = star_field(count=12)
    report = ConservativeStarRenderer.render(data, curve='asinh', asinh_max_widening=1.3)[1]
    search = report['asinh_search']
    assert report['visible_widening']['maximum_group_median_ratio'] is None
    assert all(item['widening_source'] == 'axial_fwhm' for item in search['trials'])
    assert any(not item['accepted'] for item in search['trials'])
    assert search['limit_met'] and report['strength'] < star_rendering.ASINH_STRENGTHS[-1]
    assert report['fwhm']['median_ratio'] <= 1.3


def test_refused_first_strength_is_halved_and_reported_unmet() -> None:
    """Sans étoile mesurable et avec un fond trop clair, la force retombe à 1, limite non tenue."""
    data = np.full((3, 32, 32), .1, dtype=np.float32)
    report = ConservativeStarRenderer.render(data, curve='asinh')[1]
    search = report['asinh_search']
    assert [item['strength'] for item in search['trials']] == [10., 5., 2.5, 1.25, 1.]
    assert not any(item['accepted'] or item['width_measurable'] for item in search['trials'])
    assert report['strength'] == 1. and search['stop_reason'] == 'weakest strength'
    assert search['limit_met'] is False


def wide_star_field(sigma: float, start: int = 24) -> np.ndarray:
    """Construit 81 étoiles larges espacées de 34 pixels, sur fond nul."""
    y, x = np.indices((320, 320))
    light = np.zeros(y.shape)
    for index, amplitude in enumerate(np.geomspace(.6, 2e-3, 81)):
        cy, cx = start+34*(index // 9), start+34*(index % 9)
        light += amplitude*np.exp(-((x-cx)**2+(y-cy)**2)/(2*sigma**2))
    return np.clip(np.array([light, .8*light, .6*light]), 0, 1).astype(np.float32)


@pytest.mark.parametrize('sigma', [2.55, 3.4])
def test_guard_matches_a_large_window_on_wide_stars(sigma: float) -> None:
    """Rayons de mi-hauteur de 3 et 4 pixels : chaque médiane de groupe suit la mesure sur 22 pixels."""
    data = wide_star_field(sigma)
    guard = star_rendering.VisibleStarWidening(data, star_rendering.stellar_peak_positions(data))
    rendered = asinh_rgb(data, 1000., .85, 1., 'human')
    report = guard.measure(rendered)
    assert report['expanded_count'] > 0 and report['truncated_dropped'] == 0
    light = rendered.max(axis=0)
    visible = light[guard.rows, guard.columns] >= star_rendering.VISIBILITY_LEVEL
    truth = (star_rendering.radial_half_widths(light, guard.rows, guard.columns, 22)
             / star_rendering.radial_half_widths(data.max(axis=0), guard.rows, guard.columns, 22))
    measured = 0
    for group, item in enumerate(report['groups']):
        if item['median_ratio'] is None:
            continue
        expected = float(np.median(truth[(guard.groups == group) & visible]))
        assert item['median_ratio'] == pytest.approx(expected, abs=.02)
        measured += 1
    assert measured >= 2


def test_truncated_stars_without_margin_are_dropped() -> None:
    """Une étoile large à moins de 15 pixels du bord n'est ni remesurée ni comptée."""
    data = wide_star_field(3.4, start=10)
    guard = star_rendering.VisibleStarWidening(data, star_rendering.stellar_peak_positions(data))
    rendered = asinh_rgb(data, 1000., .85, 1., 'human')
    report = guard.measure(rendered)
    assert report['truncated_dropped'] > 0 and report['expanded_count'] > 0
    light = rendered.max(axis=0)
    visible = light[guard.rows, guard.columns] >= star_rendering.VISIBILITY_LEVEL
    assert sum(item['count'] for item in report['groups']) <= int(
        np.count_nonzero(visible & guard.expandable))


def test_admitted_trial_without_any_width_reports_the_limit_unmet() -> None:
    """Une étoile seule près du bord n'est mesurable par aucune garde : limit_met est faux."""
    data = np.zeros((3, 40, 40), dtype=np.float32)
    y, x = np.indices((40, 40))
    data[:] = .3*np.exp(-((x-3)**2+(y-3)**2)/(2*1.3**2))
    report = ConservativeStarRenderer.render(data, curve='asinh')[1]
    search = report['asinh_search']
    assert all(item['accepted'] and item['widening_source'] is None for item in search['trials'])
    assert search['limit_met'] is False


def test_bright_group_has_its_own_widening_limit() -> None:
    """Les brillantes ont leur limite ; faibles et moyennes gardent la limite stricte."""
    data = star_field()
    tight = ConservativeStarRenderer.render(
        data, curve='asinh', asinh_max_widening=1.3, asinh_bright_max_widening=1.05)[1]
    loose = ConservativeStarRenderer.render(
        data, curve='asinh', asinh_max_widening=1.3, asinh_bright_max_widening=2.)[1]
    assert loose['strength'] > tight['strength']
    for report, bright_limit in ((tight, 1.05), (loose, 2.)):
        search = report['asinh_search']
        assert search['bright_max_widening'] == bright_limit
        chosen = next(item for item in search['trials']
                      if item['strength'] == report['strength'] and item['accepted'])
        assert chosen['widening'] is None or chosen['widening'] <= 1.3
        assert chosen['bright_widening'] is None or chosen['bright_widening'] <= bright_limit
        refused = [item for item in search['trials'] if not item['accepted']]
        assert refused and all(
            (item['widening'] or 0) > 1.3 or (item['bright_widening'] or 0) > bright_limit
            or item['background_level'] > star_rendering.ASINH_BACKGROUND_LEVEL
            for item in refused)
    assert tight['asinh_search']['trials'][-1]['bright_widening'] is not None


def test_invalid_bright_widening_limit_fails() -> None:
    """Une limite des brillantes sous 1 lève une erreur explicite."""
    with pytest.raises(ValueError, match='brillantes'):
        ConservativeStarRenderer.render(star_field(), curve='asinh', asinh_bright_max_widening=.9)


def test_channel_ceiling_keeps_white_cores_under_the_luminance_ceiling() -> None:
    """Le blanc reste sous 0,85 ; un canal coloré peut monter jusqu'au seuil par canal."""
    data = np.zeros((3, 1, 4), dtype=np.float32)
    data[:, 0, 0] = [.96, .96, .96]
    data[:, 0, 1] = [.05, .06, .40]
    data[:, 0, 2] = [.30, .20, .10]
    data[:, 0, 3] = [.002, .002, .004]
    single = asinh_rgb(data, 600., .85, 1., 'human')
    double = asinh_rgb(data, 600., .85, 1., 'human', 1.)
    assert single.max() <= .85 and double.max() == pytest.approx(1.)
    np.testing.assert_allclose(double[:, 0, 0], single[:, 0, 0])
    assert double[:, 0, 0].max() <= .85
    assert double[2, 0, 1] == pytest.approx(1.) and double[2, 0, 1] > single[2, 0, 1]
    blue = double[:, 0, 1] / double[:, 0, 1].sum()
    assert blue[2] > (single[:, 0, 1] / single[:, 0, 1].sum())[2]
    np.testing.assert_allclose(double[:, 0, 3], single[:, 0, 3])
    np.testing.assert_array_equal(asinh_rgb(data, 600., .85, 1., 'human', .85), single)
    with pytest.raises(ValueError, match='canal'):
        asinh_rgb(data, 600., .85, 1., 'human', .8)


def test_rendered_channel_ceiling_is_recorded_and_replayed() -> None:
    """La recette du rapport transporte le seuil par canal et rejoue le rendu."""
    data = star_field()
    rendered, report = ConservativeStarRenderer.render(data, curve='asinh')
    assert report['channel_ceiling'] == 1. and rendered.max() <= 1.
    operation = stellar_operation(report, report['histogram_balance'])
    assert operation['channel_ceiling'] == 1.
    replay = CumulativeStretchTransform((0., 1.), [operation]).apply_rgb(data)
    np.testing.assert_allclose(replay, rendered, atol=1e-5)
    with pytest.raises(ValueError, match='canal'):
        ConservativeStarRenderer.render(data, curve='asinh', asinh_channel_ceiling=.5)


def test_only_bright_group_measured_keeps_the_axial_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    """Faibles et moyennes non mesurables : la FWHM axiale les garde, brillantes en plus."""
    original = star_rendering.VisibleStarWidening.measure

    def bright_only(self, candidate):
        report = original(self, candidate)
        for group in report['groups'][:-1]:
            group['median_ratio'] = None
        report['groups'][-1]['median_ratio'] = 1.01
        return report

    monkeypatch.setattr(star_rendering.VisibleStarWidening, 'measure', bright_only)
    report = ConservativeStarRenderer.render(star_field(), curve='asinh')[1]
    trials = report['asinh_search']['trials']
    assert all(item['widening_source'] == 'axial_fwhm' and item['bright_widening'] == 1.01
               for item in trials)
    assert any(not item['accepted'] and item['widening'] > 1.3 for item in trials)


@pytest.mark.parametrize(('limit', 'reason', 'expected'), [
    (np.inf, 'strongest strength admissible', star_rendering.ASINH_STRENGTHS[-1]),
    (300., 'guard limit', None),
    (3., 'reduced below grid', 2.5),
    (.5, 'weakest strength', 1.),
])
def test_asinh_strength_search_paths(limit: float, reason: str, expected: float | None) -> None:
    """La recherche commune parcourt la grille, affine la limite ou divise par deux."""
    tried: list[float] = []

    def attempt(strength: float) -> tuple[str, dict]:
        tried.append(strength)
        return f'rendu {strength}', dict(strength=strength, accepted=strength <= limit)

    product, chosen, stop = star_rendering.search_asinh_strength(attempt)
    assert stop == reason and product == f"rendu {chosen['strength']}"
    if expected is not None:
        assert chosen['strength'] == expected
    else:
        grid = star_rendering.ASINH_STRENGTHS
        assert grid[:6] == tuple(tried[:6]) and 200. < chosen['strength'] <= limit
        assert len(tried) == 6 + star_rendering.ASINH_REFINEMENTS
    if reason == 'weakest strength':
        assert not chosen['accepted'] and tried[-1] == 1.
