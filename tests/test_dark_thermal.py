"""SPEC-001 : prédicat de compatibilité thermique, métadonnées et répartition."""
from __future__ import annotations

from decimal import Decimal
import doctest
import random

import pytest

from lib import dark_thermal
from lib.dark_thermal import (
    DarkCandidate,
    ThermalRange,
    allowed_light_range,
    choose_master,
    is_compatible,
    nominal_temperature,
    plan_masters,
    read_master_range,
    worst_gap,
)


def span(low: str, high: str) -> ThermalRange:
    """Bornes exactes écrites en texte décimal."""
    return ThermalRange(Decimal(low), Decimal(high))


ACCEPTANCE = [
    # (id, darks, lights, tolérance, compatible, écart attendu)
    ("T01", ("-10.0", "-10.0"), ("-10.0", "-10.0"), "1.0", True, "0.0"),
    ("T02", ("-10.0", "-10.0"), ("-11.0", "-9.0"), "1.0", True, "1.0"),
    ("T03", ("-10.0", "-10.0"), ("-11.01", "-11.01"), "1.0", False, "1.01"),
    ("T04", ("-10.0", "-10.0"), ("-8.99", "-8.99"), "1.0", False, "1.01"),
    ("T05", ("-10.3", "-9.8"), ("-10.6", "-9.4"), "1.0", True, "0.9"),
    ("T06", ("-10.4", "-9.7"), ("-9.3", "-9.3"), "1.0", False, "1.1"),
    ("T07", ("-10.2", "-9.8"), ("-10.8", "-9.2"), "1.0", True, "1.0"),
    ("T08", ("-10.2", "-9.8"), ("-10.81", "-9.2"), "1.0", False, "1.01"),
    ("T09", ("-11.0", "-9.0"), ("-10.0", "-10.0"), "1.0", True, "1.0"),
    ("T10", ("-11.1", "-9.0"), ("-10.0", "-10.0"), "1.0", False, "1.1"),
    ("T11", ("-10.0", "-10.0"), ("-9.6", "-9.6"), "1.0", True, "0.4"),
    ("T15", ("-10.1", "-9.9"), ("-10.1", "-9.9"), "0.1", False, "0.2"),
]


@pytest.mark.parametrize("case,darks,lights,tolerance,expected,gap", ACCEPTANCE,
                         ids=[row[0] for row in ACCEPTANCE])
def test_acceptance_table(case, darks, lights, tolerance, expected, gap) -> None:
    """Tableau §7 de SPEC-001 : décision et pire écart exacts, borne incluse."""
    dark_range, light_range = span(*darks), span(*lights)
    assert worst_gap(dark_range, light_range) == Decimal(gap)
    assert is_compatible(dark_range, light_range, tolerance) is expected


def test_operating_ranges_and_empty_master() -> None:
    """EXG-030 : plage [Dmax - tau ; Dmin + tau], vide au-delà de 2 tau d'amplitude."""
    assert allowed_light_range(span("-10.4", "-9.7")) == (Decimal("-10.7"), Decimal("-9.4"))
    assert allowed_light_range(span("-11.0", "-9.0")) == (Decimal("-10.0"), Decimal("-10.0"))
    assert allowed_light_range(span("-11.1", "-9.0")) is None


def test_float_header_values_compare_exactly_at_the_boundary() -> None:
    """EXG-041 : 1,0 °C accepté malgré la représentation binaire, 1,0000001 refusé."""
    darks = ThermalRange.from_temperatures([-9.30000019073486])
    assert is_compatible(darks, ThermalRange.from_temperatures([-8.30000019073486]))
    assert is_compatible(darks, ThermalRange.from_temperatures([-10.30000019073486]))
    assert not is_compatible(darks, ThermalRange.from_temperatures([-8.3000000907348]))
    # En flottants, -7.8 - (-8.8) dépasse 1.0 : l'écart décimal lu vaut 1,0.
    assert -7.8 - (-8.8) > 1.0
    assert is_compatible(ThermalRange.from_temperatures([-8.8]),
                         ThermalRange.from_temperatures([-7.8]))


@pytest.mark.parametrize("value", [None, float("nan"), float("inf"), "abc", True])
def test_invalid_temperatures_are_refused(value) -> None:
    """T13/T14 : une température absente ou non finie interdit toute qualification."""
    with pytest.raises(ValueError):
        ThermalRange.from_temperatures([-10.0, value])


def test_invalid_bounds_and_parameters_are_refused() -> None:
    """Bornes inversées, liste vide, tolérance négative et largeur nulle."""
    with pytest.raises(ValueError):
        span("-9.0", "-10.0")
    with pytest.raises(ValueError):
        ThermalRange.from_temperatures([])
    with pytest.raises(ValueError):
        is_compatible(span("-10", "-10"), span("-10", "-10"), -0.1)
    with pytest.raises(ValueError):
        nominal_temperature(-10.0, 0)


@pytest.mark.parametrize("temperature,width,nominal", [
    (-10.5, 1.0, "-10.0"), (-9.5, 1.0, "-9.0"), (-10.49, 1.0, "-10.0"),
    (-9.51, 1.0, "-10.0"), (-11.5, 1.0, "-11.0"), (0.5, 1.0, "1.0"),
    (-9.75, 0.5, "-9.5"), (-9.76, 0.5, "-10.0"),
])
def test_group_boundaries_are_half_open(temperature, width, nominal) -> None:
    """EXG-011 : [c - w/2 ; c + w/2[, sans doublon ni perte aux frontières."""
    assert nominal_temperature(temperature, width) == Decimal(nominal)


def test_extremes_match_every_pair_property() -> None:
    """Le test par extrêmes égale la comparaison de toutes les paires dark/light."""
    generator = random.Random(2718)
    for _ in range(2000):
        darks = [round(generator.uniform(-12, -8), generator.choice((1, 2)))
                 for _ in range(generator.randint(1, 6))]
        lights = [round(generator.uniform(-12, -8), generator.choice((1, 2)))
                  for _ in range(generator.randint(1, 6))]
        tolerance = generator.choice((0.0, 0.5, 1.0, 1.5))
        exhaustive = all(abs(Decimal(repr(light)) - Decimal(repr(dark))) <= Decimal(repr(tolerance))
                         for light in lights for dark in darks)
        assert is_compatible(ThermalRange.from_temperatures(darks),
                             ThermalRange.from_temperatures(lights), tolerance) is exhaustive


def candidate(path: str, low: str, high: str, *, level: int = 0, count: int = 10,
              mean: float | None = None) -> DarkCandidate:
    """Master qualifié de bornes exactes."""
    thermal = ThermalRange(Decimal(low), Decimal(high), mean, 0.1, count)
    return DarkCandidate(path, level, f"niveau{level}", thermal)


def test_cross_group_master_is_accepted() -> None:
    """Régression : un master nominal −10 [−10,1 ; −9,9] couvre un light à −9,3."""
    decision = choose_master([candidate("m10", "-10.1", "-9.9")],
                             ThermalRange.from_temperatures([-9.3]))
    assert decision is not None and decision.gap == Decimal("0.8")


def test_group_is_split_between_masters() -> None:
    """Scission : −10,6 vers A (−11), −9,4 vers B (−9), aucun master commun."""
    masters = [candidate("A", "-11.0", "-11.0"), candidate("B", "-9.0", "-9.0")]
    plan = plan_masters(masters, [-10.6, -9.4])
    assert not plan.whole_group and not plan.unmatched
    assert [(decision.candidate.path, indices) for decision, indices in plan.parts] == [
        ("A", [0]), ("B", [1])]
    assert all(decision.gap <= Decimal("1.0") for decision, _ in plan.parts)


def test_partial_rejection_keeps_uncovered_lights_unmatched() -> None:
    """Rejet partiel : sans B, le light à −9,4 reste non calibré."""
    plan = plan_masters([candidate("A", "-11.0", "-11.0")], [-10.6, -9.4, -10.1])
    assert [(decision.candidate.path, indices) for decision, indices in plan.parts] == [
        ("A", [0, 2])]
    assert plan.unmatched == [1]


def test_whole_group_master_is_preferred() -> None:
    """Un master qui couvre tout le groupe évite la scission."""
    masters = [candidate("A", "-11.0", "-11.0"), candidate("C", "-10.2", "-9.8")]
    plan = plan_masters(masters, [-10.6, -9.4])
    assert plan.whole_group
    assert [(decision.candidate.path, indices) for decision, indices in plan.parts] == [
        ("C", [0, 1])]


def test_level_order_then_deterministic_ranking() -> None:
    """Premier niveau compatible, puis écart, moyenne, nombre, amplitude, chemin."""
    lights = ThermalRange.from_temperatures([-10.0])
    session = candidate("z_session", "-10.8", "-10.6", level=0)
    library = candidate("a_library", "-10.0", "-10.0", level=3)
    assert choose_master([library, session], lights).candidate is session
    closer = candidate("b", "-10.3", "-9.9", mean=-10.1)
    farther = candidate("a", "-10.3", "-9.9", mean=-10.25)
    assert choose_master([farther, closer], lights).candidate is closer
    more = candidate("b", "-10.2", "-9.8", count=20)
    fewer = candidate("a", "-10.2", "-9.8", count=5)
    assert choose_master([fewer, more], lights).candidate is more
    first = candidate("a", "-10.2", "-9.8")
    second = candidate("b", "-10.2", "-9.8")
    assert choose_master([second, first], lights).candidate is first


def test_unqualified_master_is_never_eligible() -> None:
    """T13 : un master sans bornes n'est pas choisi, même seul et de bon nom."""
    legacy = DarkCandidate("legacy", 0, "session", None, -10.0, "métadonnées absentes")
    assert choose_master([legacy], ThermalRange.from_temperatures([-10.0])) is None
    plan = plan_masters([legacy], [-10.0])
    assert plan.parts == [] and plan.unmatched == [0]


def test_light_temperature_must_be_known() -> None:
    """T14 : une température de light absente interdit la calibration automatique."""
    with pytest.raises(ValueError):
        plan_masters([candidate("A", "-10", "-10")], [-10.0, None])


@pytest.mark.parametrize("header,reason", [
    ({}, "absentes"),
    ({"TEMPSCHV": 1, "TEMPMIN": -9.0, "TEMPMAX": -10.0, "NDARKS": 4}, "invalides"),
    ({"TEMPSCHV": 1, "TEMPMIN": float("nan"), "TEMPMAX": -10.0, "NDARKS": 4}, "invalides"),
    ({"TEMPSCHV": 1, "TEMPMIN": -10.0, "TEMPMAX": -9.0, "NDARKS": 0}, "aucun"),
    ({"TEMPSCHV": 1, "TEMPMAX": -9.0, "NDARKS": 3}, "invalides"),
    ({"TEMPSCHV": 2, "TEMPMIN": -10.0, "TEMPMAX": -9.0, "NDARKS": 3}, "absentes"),
])
def test_master_metadata_refusals(header, reason) -> None:
    """EXG-021 : bornes absentes, inversées, non finies ou schéma inconnu."""
    thermal, motive = read_master_range(header)
    assert thermal is None and reason in motive


def test_master_metadata_round_trip(tmp_path) -> None:
    """EXG-020 : en-tête et manifeste restituent les bornes exactes des contributeurs."""
    from astropy.io import fits
    import numpy as np

    thermal = ThermalRange.from_temperatures([-9.30000019073486, -8.6, -9.0])
    master = tmp_path / "Cam_T-9.0_E300_G100_O70_B1x1.fit"
    fits.writeto(master, np.zeros((2, 2), dtype=np.float32))
    with fits.open(master, mode="update") as hdul:
        hdul[0].header.update(dark_thermal.header_values(Decimal("-9.0"), thermal))
    read, motive = read_master_range(fits.getheader(master))
    assert motive == "" and read is not None
    assert (read.minimum, read.maximum, read.count) == (
        Decimal("-9.30000019073486"), Decimal("-8.6"), 3)
    sources = [{"path": "/d/a.fit", "temperature_c": "-9.30000019073486"}]
    path = dark_thermal.write_manifest(master, Decimal("-9.0"), thermal, sources, {"gain": 100})
    assert path.name == "Cam_T-9.0_E300_G100_O70_B1x1.thermal.json"
    document = dark_thermal.read_manifest(master)
    assert document["temperature_min_c"] == "-9.30000019073486"
    assert document["dark_count"] == 3 and document["source_darks"] == sources


def test_module_doctests() -> None:
    """Exemples de la documentation du module."""
    failures, _ = doctest.testmod(dark_thermal)
    assert failures == 0
