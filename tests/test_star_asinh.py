"""Courbe asinh simple de la couche étoiles : gardes d'élargissement et de fond."""

import numpy as np
import pytest

from lib import star_rendering
from lib.star_rendering import ConservativeStarRenderer
from lib.stretch_transfer import CumulativeStretchTransform, asinh_rgb


def star_field(noise: float = 0.) -> np.ndarray:
    """Construit des étoiles gaussiennes d'amplitudes étalées sur un fond nul ou bruité."""
    rng = np.random.default_rng(7)
    y, x = np.indices((288, 288))
    light = np.zeros(y.shape)
    for index, amplitude in enumerate(np.geomspace(.6, 2e-4, 144)):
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
    np.testing.assert_allclose(rendered, asinh_rgb(data, chosen, .85, 1., 'human'), atol=1e-6)
    replay = CumulativeStretchTransform((0., 1.), [{
        'kind': 'stars', 'strength': chosen, 'ceiling': .85, 'faint_boost': 1.,
        'histogram_strength': 0., 'color_mode': 'human'}]).apply_rgb(data)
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
