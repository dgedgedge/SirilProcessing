"""Épaulement, signe, ordre des pentes et cohérence des aplatissements."""

from copy import deepcopy
from pathlib import Path

import numpy as np
import pytest

from lib.ghs_histogram_shape import compare_shoulder_slope_ratios
from lib.type_defs import JSONReport


def geometry(slopes: list[float], shoulder: float = .1) -> JSONReport:
    """Construit une géométrie contrôlée au format de ``shoulder_slope_geometry``.

    Les régions sont régulières de l'épaulement à 1 : ``boundaries`` contient
    une borne de plus que ``slopes``. Les rapports sont ceux de pentes voisines.
    """
    return dict(measurable=True, shoulder_present=True, shoulder_position=shoulder,
                slopes=slopes, slope_floor=1e-6,
                boundaries=np.linspace(shoulder, 1., len(slopes)+1).tolist(),
                ratios=[last/first for first, last in zip(slopes, slopes[1:])])


@pytest.fixture
def measured_geometry(monkeypatch: pytest.MonkeyPatch) -> None:
    """Isole le comparateur : les profils fournis sont déjà des géométries mesurées."""
    import lib.ghs_histogram_shape as module

    monkeypatch.setattr(module, 'shoulder_slope_geometry', lambda profile: profile)


REFERENCE_SLOPES = [-1., -2., -4., -8., -16.]
RATIO_BOUND = float(np.log1p(.5))  # Tolérance par défaut t=0,5, en écart logarithmique.


def maximum_light_reward() -> float:
    """Somme maximale des bonus lumineux du score, aux poids par défaut."""
    from lib.ghs_render_quality import (
        DEFAULT_REFERENCE_WEIGHT, DEFAULT_TAIL_BONUS, VISIBILITY_WEIGHT,
    )

    return DEFAULT_REFERENCE_WEIGHT+DEFAULT_TAIL_BONUS+VISIBILITY_WEIGHT


@pytest.mark.usefixtures('measured_geometry')
@pytest.mark.parametrize('candidate,reason', [
    ([-1, 2, -4, -8, -16], 'histogram slope sign inversion'),
    ([-2, -1, -4, -8, -16], 'histogram slope order inversion'),
    ([-1, -4, -4, -8, -16], 'histogram slope ratio distortion'),
    ([-1, -2, -40, -80, -160], 'histogram slope ratio distortion'),
])
def test_forbidden_sign_order_and_incoherent_flattening(
    candidate: list[float], reason: str,
) -> None:
    """Pente croissante, ordre inversé et rapport isolé déformé sont refusés.

    Chaque cas ne modifie qu'un raccord du corps ; la référence reste intacte.
    """
    first, last = geometry(REFERENCE_SLOPES), geometry(candidate)
    saved = deepcopy(first)
    result = compare_shoulder_slope_ratios(first, last, .15, .5)
    assert result['measurable'] and not result['achieved']
    assert reason in result['rejections']
    assert result['penalty'] > 0
    assert first == saved


@pytest.mark.usefixtures('measured_geometry')
@pytest.mark.parametrize('factor', [.2, .5, 1., 3.])
def test_common_scaling_does_not_change_ratios_or_penalty(factor: float) -> None:
    """Une multiplication commune des pentes (raidir ou aplatir tout) est libre."""
    first = geometry(REFERENCE_SLOPES)
    saved = deepcopy(first)
    last = geometry([factor*value for value in first['slopes']])
    result = compare_shoulder_slope_ratios(first, last, .15, .5)
    assert result['achieved'] and result['rejections'] == []
    assert result['penalty'] == 0
    np.testing.assert_allclose(result['ratio_errors'], 0, atol=1e-14)
    assert result['ratio_break'] == pytest.approx(0, abs=1e-14)
    assert not result['slope_order']['inverted']
    assert result['boundary_fraction_shift'] == 0
    assert first == saved


@pytest.mark.usefixtures('measured_geometry')
def test_terminal_steepening_has_reduced_weight_but_sign_remains_protected() -> None:
    """La queue descendante peut se raidir à coût réduit ; jamais devenir croissante."""
    reference = geometry(REFERENCE_SLOPES)
    terminal = compare_shoulder_slope_ratios(
        reference, geometry([-1, -2, -4, -8, -160]), .15, .5,
    )
    assert terminal['achieved'] and terminal['rejections'] == []
    assert terminal['terminal_weight'] == .2
    weighted = .2*np.log(10)
    assert terminal['ratio_errors'][-1] == pytest.approx(weighted)
    # Seul l'excès pondéré au-delà de la tolérance coûte, sans rupture interne.
    assert terminal['penalty'] == pytest.approx(10*((weighted-RATIO_BOUND)/RATIO_BOUND)**2)
    assert terminal['ratio_break'] == 0
    row = terminal['slope_order']['comparisons'][-1]
    assert row['terminal_exemption'] and not terminal['slope_order']['inverted']
    rising = compare_shoulder_slope_ratios(
        reference, geometry([-1, -2, -4, -8, 16]), .15, .5,
    )
    assert not rising['achieved']
    assert 'histogram slope sign inversion' in rising['rejections']


@pytest.mark.usefixtures('measured_geometry')
def test_terminal_flattening_keeps_normal_ratio_rules() -> None:
    """L'exemption terminale ne vaut que pour un raidissement : l'aplatissement est contrôlé."""
    reference = geometry(REFERENCE_SLOPES)
    flattened = compare_shoulder_slope_ratios(
        reference, geometry([-1, -2, -4, -8, -9]), .15, .5,
    )
    assert not flattened['achieved']
    assert 'histogram slope ratio distortion' in flattened['rejections']
    assert 'histogram slope ratio break' in flattened['rejections']
    # Poids plein : l'écart n'est pas multiplié par le poids terminal de 0,2.
    assert flattened['ratio_errors'][-1] == pytest.approx(abs(np.log(9/8/2)))


@pytest.mark.usefixtures('measured_geometry')
def test_shoulder_must_remain_present_and_not_advance_too_far() -> None:
    """L'épaulement est obligatoire ; seule son avance au-delà de 0,15 est refusée."""
    reference = geometry(REFERENCE_SLOPES)
    lost = geometry(REFERENCE_SLOPES)
    lost.update(shoulder_present=False, shoulder_position=None)
    lost_result = compare_shoulder_slope_ratios(reference, lost, .15, .5)
    assert lost_result['rejections'] == ['histogram shoulder lost']
    moved = compare_shoulder_slope_ratios(reference, geometry(REFERENCE_SLOPES, shoulder=.3), .15, .5)
    assert moved['rejections'] == ['histogram shoulder advance']
    assert moved['shoulder_advance'] == pytest.approx(.2)
    limit = compare_shoulder_slope_ratios(reference, geometry(REFERENCE_SLOPES, shoulder=.25), .15, .5)
    assert limit['achieved'] and limit['shoulder_advance'] == pytest.approx(.15)
    earlier = compare_shoulder_slope_ratios(reference, geometry(REFERENCE_SLOPES, shoulder=.05), .15, .5)
    assert earlier['achieved'] and earlier['shoulder_advance'] == 0


@pytest.mark.usefixtures('measured_geometry')
def test_one_segment_can_flatten_without_its_predecessor() -> None:
    """Un rapport -1/-2 devenu -1/-1,5 reste dans la tolérance, sans inversion d'ordre."""
    reference = geometry([-1, -2, -2, -2, -2])
    candidate = geometry([-1, -1.5, -1.5, -1.5, -1.5])
    result = compare_shoulder_slope_ratios(reference, candidate, .15, .5)
    assert result['achieved'] and result['rejections'] == []
    assert result['penalty'] == 0
    assert result['ratio_errors'][0] == pytest.approx(abs(np.log(.75)))
    assert result['ratio_errors'][0] < RATIO_BOUND
    assert not result['slope_order']['inverted']


@pytest.mark.usefixtures('measured_geometry')
def test_inversion_and_excessive_ratio_change_are_very_costly() -> None:
    """Inversion et rapport exagéré coûtent plus que tous les bonus lumineux réunis.

    Le score retranche SHAPE_WEIGHT × pénalité de forme ; sans preuve de
    préservation des structures faibles, cette pénalité n'est pas plafonnée.
    """
    from lib.ghs_render_quality import SHAPE_WEIGHT

    reference = geometry([-1, -2, -2, -2, -2])
    inverted = compare_shoulder_slope_ratios(
        reference, geometry([-2, -1, -1, -1, -1]), .15, .5,
    )
    exaggerated = compare_shoulder_slope_ratios(
        reference, geometry([-1, -4, -4, -4, -4]), .15, .5,
    )
    assert 'histogram slope order inversion' in inverted['rejections']
    assert inverted['slope_order']['inverted']
    assert 'histogram slope ratio distortion' in exaggerated['rejections']
    assert not exaggerated['slope_order']['inverted']
    for result in (inverted, exaggerated):
        assert not result['achieved']
        assert SHAPE_WEIGHT*result['penalty'] > maximum_light_reward()
    assert inverted['penalty'] > exaggerated['penalty']


@pytest.mark.parametrize('name,value', [
    ('ghs_shape_ratio_tolerance', 0), ('ghs_shape_ratio_tolerance', 4.1),
    ('ghs_shape_ratio_tolerance', float('nan')),
    ('ghs_shape_shoulder_advance', -.01), ('ghs_shape_shoulder_advance', 1.01),
    ('ghs_shape_terminal_weight', -.01), ('ghs_shape_terminal_weight', 1.01),
    ('ghs_shape_terminal_weight', True),
])
def test_ratio_options_reject_invalid_values(name: str, value: float) -> None:
    """Les seuils nouveaux sont validés avant toute recherche GHS."""
    import argparse
    from lib.auto_ghs import GHSOptimizer

    with pytest.raises(ValueError):
        GHSOptimizer.options(argparse.Namespace(**{name: value}))


def test_ratio_options_are_resolved_from_cli() -> None:
    """Les trois réglages atteignent le comparateur, y compris zéro avance et poids."""
    import argparse
    from lib.auto_ghs import GHSOptimizer
    from lib.ghs_histogram_shape import shape_comparison_options

    parser = argparse.ArgumentParser()
    GHSOptimizer.add_arguments(parser)
    defaults = GHSOptimizer.options(parser.parse_args([]))
    assert shape_comparison_options(defaults) == dict(
        ratio_tolerance=.5, max_shoulder_advance=.15, terminal_weight=.2,
    )
    args = GHSOptimizer.options(parser.parse_args([
        '--ghs-shape-ratio-tolerance', '.25', '--ghs-shape-shoulder-advance', '0',
        '--ghs-shape-terminal-weight', '0',
    ]))
    assert shape_comparison_options(args) == dict(
        ratio_tolerance=.25, max_shoulder_advance=0., terminal_weight=0.,
    )


@pytest.mark.parametrize('level,count', [('1', 10.), ('2', 100.), ('1.5', 31.622776601683793),
                                         ('0', 1.), ('off', 0.)])
def test_logarithmic_reference_option_has_no_linear_alias(level: str, count: float) -> None:
    """La cible est déclarée uniquement en log10, avec les exemples utilisateur."""
    import argparse
    from lib.auto_ghs import GHSOptimizer

    parser = argparse.ArgumentParser()
    GHSOptimizer.add_arguments(parser)
    args = GHSOptimizer.options(parser.parse_args(['--ghs-regression-log-level', level]))
    assert args.ghs_regression_min_count == pytest.approx(count)
    assert '--ghs-regression-min-count' not in parser._option_string_actions
    assert '--ghs-shape-retention' not in parser._option_string_actions


def test_logarithmic_level_persists_without_a_linear_configuration_key(tmp_path: Path) -> None:
    """La cible sauvegardée est log10 ; off se mémorise sans ancienne clé linéaire."""
    import argparse
    import json
    from lib.auto_ghs import GHSOptimizer
    from lib.config import Config

    path = tmp_path / 'config.json'
    config = Config(path)
    parser = argparse.ArgumentParser()
    config.add_arguments(parser)
    config.register(GHSOptimizer, parser)
    args = config.parse_args(parser, ['--ghs-regression-log-level', '1.5', '--save-config'])
    assert config.save_requested(args)
    contents = json.loads(path.read_text())
    assert contents['ghs_regression_log_level'] == 1.5
    assert 'ghs_regression_min_count' not in contents
    assert not any(key in contents for key in ('ghs_shape_retention', 'ghs_shape_distance',
                                               'ghs_shape_local_retention', 'ghs_shape_stiffness'))
    args = config.parse_args(parser, ['--ghs-regression-log-level', 'off', '--save-config'])
    assert config.save_requested(args)
    assert json.loads(path.read_text())['ghs_regression_log_level'] is None


def test_geometry_memoization_does_not_share_mutable_results() -> None:
    """La mémorisation des mesures ne partage pas l'état des audits entre couches."""
    from lib.ghs_histogram_shape import shoulder_slope_geometry

    x = np.linspace(.02, .87, 61)
    y = -6*x+5*np.maximum(x-.3, 0)-6*np.maximum(x-.6, 0)
    profile = dict(shape=dict(x=x.tolist(), log_density=y.tolist(),
                              drop_dex=float(y[0]-y[-1])))
    first = shoulder_slope_geometry(profile)
    expected = deepcopy(first)
    first['slopes'][0] = 999
    first['boundaries'][0] = 999
    assert shoulder_slope_geometry(profile) == expected
