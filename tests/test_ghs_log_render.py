"""Sélection de rendus indépendants et validation réelle des objectifs GHS."""

import argparse
import json
from collections.abc import Callable
from pathlib import Path

import numpy as np
import pytest
from astropy.io import fits

from lib.auto_ghs import ComputeBackend, GHSOptimizer, HistogramAnalyzer
from lib.ghs_log_render import LogHistogramRenderer, LogSpanGHSProcessor, PopulationGHSProcessor
from lib.ghs_quartiles import QuartileGHSProcessor
from lib.type_defs import JSONReport


def assessment(met: bool, span: float) -> JSONReport:
    """Fournit un audit simulé pour isoler le classement du sélecteur."""
    profile = dict(measurable=True, score=span,
                   regression_floor=dict(achieved=met), tail=dict(achieved=met))
    return dict(profile=profile, longest_line=dict(line_span=span),
                targets_achieved=met, met_count=2 if met else 0)


def test_population_search_estimates_candidates_and_recounts_final_pixels() -> None:
    """L'estimation pondérée n'est jamais publiée comme mesure pleine résolution."""
    rng = np.random.default_rng(7331)
    image = np.repeat(rng.uniform(.03, .9, (64, 128))[None], 3, axis=0).astype('f4')
    args = GHSOptimizer.options(argparse.Namespace(ghs_histogram_model='line', ghs_quartile_iterations=1,
                                                  ghs_quartile_validations=1))
    output, report = PopulationGHSProcessor().search(
        image, HistogramAnalyzer(), ComputeBackend('cpu'), args,
    )
    assert report['histogram_sampling']['method'] == 'intensity_strata'
    assert report['histogram_sampling']['population'] == pytest.approx(64*128)
    assert not report['after']['regression_floor']['estimated']
    assert not report['after']['tail']['estimated']
    verified = LogHistogramRenderer.assess(output, args, None, .95)['profile']
    assert verified['regression_floor']['achieved'] == report['regression_floor_achieved']
    assert verified['tail']['height'] == report['after']['tail']['height']


@pytest.mark.parametrize('first_met', [True, False])
def test_population_fallback_runs_only_when_regular_searches_miss_targets(
    monkeypatch: pytest.MonkeyPatch, first_met: bool,
) -> None:
    """La reprise reste conditionnelle et peut gagner après validation commune."""
    original = np.full((3, 32, 32), .1, dtype='f4')
    reference, guided, population = (np.full_like(original, x) for x in (.12, .14, .16))
    calls = []

    def produce(
        image: np.ndarray, name: str,
    ) -> Callable[..., tuple[np.ndarray, JSONReport]]:
        """Construit un moteur simulé dont l'exécution est comptée."""
        def search(self: QuartileGHSProcessor, *args: object, **kwargs: object) -> tuple[np.ndarray, JSONReport]:
            """Retourne un candidat fixe ; le sélecteur effectue ses contrôles."""
            calls.append(name)
            return image, dict(status='applied', iterations=[])
        return search

    def evaluate(image: np.ndarray, *args: object) -> JSONReport:
        """Distingue le succès des objectifs des sorties partielles."""
        if image is population:
            return assessment(True, .6)
        if image is reference:
            return assessment(first_met, .4)
        return assessment(False, .2)

    monkeypatch.setattr(LogSpanGHSProcessor, 'search', produce(reference, 'length'))
    monkeypatch.setattr(QuartileGHSProcessor, 'search', produce(guided, 'reference_level'))
    monkeypatch.setattr(PopulationGHSProcessor, 'search', produce(population, 'population'))
    monkeypatch.setattr(LogHistogramRenderer, 'assess', staticmethod(evaluate))
    args = GHSOptimizer.options(argparse.Namespace(ghs_histogram_model='line', ghs_quartile_iterations=1))
    output, report = LogHistogramRenderer().search(
        original, HistogramAnalyzer(), ComputeBackend('cpu'), args,
    )
    assert ('population' in calls) is not first_met
    assert report['targets_achieved']
    assert report['selected_search'] == ('length' if first_met else 'population')
    np.testing.assert_array_equal(output, reference if first_met else population)


@pytest.mark.parametrize('dark_guided', [True, False])
def test_selector_keeps_valid_reference_over_darker_or_unqualified_candidate(
    monkeypatch: pytest.MonkeyPatch, dark_guided: bool,
) -> None:
    """La longueur seule ne remplace pas un rendu valide par une sortie dégradée."""
    original = np.full((3, 32, 32), .1, dtype='f4')
    reference = np.full_like(original, .2)
    guided = np.full_like(original, .05 if dark_guided else .3)
    args = GHSOptimizer.options(argparse.Namespace(ghs_histogram_model='line', ghs_quartile_iterations=1))

    def reference_search(
        self: LogSpanGHSProcessor, data: np.ndarray, analyzer: HistogramAnalyzer,
        backend: ComputeBackend, args: argparse.Namespace,
        stars: np.ndarray | None, headroom: float,
    ) -> tuple[np.ndarray, JSONReport]:
        """Simule le candidat propre du moteur de longueur."""
        return reference, dict(status='applied', iterations=[])

    def guided_search(
        self: QuartileGHSProcessor, data: np.ndarray, analyzer: HistogramAnalyzer,
        backend: ComputeBackend, args: argparse.Namespace,
        stars: np.ndarray | None, headroom: float,
    ) -> tuple[np.ndarray, JSONReport]:
        """Simule une sortie plus longue mais sombre ou incomplète."""
        return guided, dict(status='applied', iterations=[])

    def evaluate(
        image: np.ndarray, args: argparse.Namespace, stars: np.ndarray | None,
        headroom: float,
    ) -> JSONReport:
        """Isole les objectifs des mesures de luminosité réellement calculées."""
        if image is reference:
            return assessment(True, .7)
        if image is guided:
            return assessment(dark_guided, .9)
        return assessment(False, .2)

    monkeypatch.setattr(LogSpanGHSProcessor, 'search', reference_search)
    monkeypatch.setattr(QuartileGHSProcessor, 'search', guided_search)
    monkeypatch.setattr(LogHistogramRenderer, 'assess', staticmethod(evaluate))
    output, report = LogHistogramRenderer().search(
        original, HistogramAnalyzer(), ComputeBackend('cpu'), args,
    )
    np.testing.assert_array_equal(output, reference)
    np.testing.assert_array_equal(original, .1*np.ones_like(original))
    assert report['selected_search'] == 'length'
    assert report['targets_achieved']
    if dark_guided:
        assert 'diffuse brightness loss' in report['searches']['reference_level']['output_rejections']
    json.dumps(report, allow_nan=False)


def test_assessment_requires_actual_supported_reference_segment() -> None:
    """Une queue pleine permet de vérifier le point ; un plateau court ne le peut pas."""
    counts = np.full(128, 640, dtype=int)
    counts[4] = 100000
    pixels = np.repeat((np.arange(128, dtype='f4')+.5)/128, counts)
    image = np.repeat(pixels[None, None, :], 3, axis=0)
    args = GHSOptimizer.options(argparse.Namespace(ghs_histogram_model='line', ghs_tail_height=0))
    result = LogHistogramRenderer.assess(image, args, None, .95)
    assert result['targets_achieved']
    assert result['profile']['regression_floor']['reference_covered']
    assert not result['profile']['regression_floor']['extrapolated']
    image = image[:, :, :int(counts[:64].sum())]
    result = LogHistogramRenderer.assess(image, args, None, .95)
    assert not result['targets_achieved']
    assert not result['profile']['regression_floor']['achieved']


def test_disabled_selector_preserves_source_and_standalone_interface(tmp_path: Path) -> None:
    """Le sélecteur désactivé conserve les pixels et publie des sorties distinctes."""
    image = np.full((3, 32, 32), .1, dtype='f4')
    args = argparse.Namespace(ghs_quartile_iterations=0, compute_backend='cpu')
    source = tmp_path/'source.fits'
    destination = tmp_path/'report.json'
    fits.writeto(source, image)
    report = LogHistogramRenderer().post_process(source, destination, args)
    assert report['status'] == 'disabled'
    assert report['selected_search'] == 'unchanged'
    np.testing.assert_array_equal(fits.getdata(destination.with_suffix('.fits')), image)
    np.testing.assert_array_equal(fits.getdata(source), image)
    with pytest.raises(ValueError, match='distincte'):
        LogHistogramRenderer().post_process(source, source.with_suffix('.json'), args)


def test_length_engine_checks_its_own_final_diffuse_output(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Une exploration de longueur terminée trop sombre ne produit aucun candidat valide."""
    source = np.full((3, 32, 32), .1, dtype='f4')
    args = GHSOptimizer.options(argparse.Namespace(ghs_histogram_model='line', ))

    def explored(
        self: QuartileGHSProcessor, data: np.ndarray, analyzer: HistogramAnalyzer,
        backend: ComputeBackend, options: argparse.Namespace,
        stars: np.ndarray | None, headroom: float,
    ) -> tuple[np.ndarray, JSONReport]:
        """Simule une suite d'essais qui augmente la longueur mais perd le diffus."""
        return data*.5, dict(status='applied', before={'score': 0}, after={'score': 1},
                            protection_before=dict(sky_median=.04, diffuse_median=.08),
                            iterations=[dict(accepted=dict(protection=dict(
                                starless=dict(sky_median=.01, diffuse_median=.02),
                            )))])

    monkeypatch.setattr(QuartileGHSProcessor, 'search', explored)
    output, report = LogSpanGHSProcessor().search(
        source, HistogramAnalyzer(), ComputeBackend('cpu'), args,
    )
    np.testing.assert_array_equal(output, source)
    assert report['status'] == 'rejected final diffuse loss'
    assert 'diffuse brightness loss' in report['final_output_rejections']


def test_assessment_does_not_certify_a_peak_above_the_allowed_quarter() -> None:
    """Un pic trop clair reste une cible non atteinte malgré une queue peuplée."""
    counts = np.full(128, 640, dtype=int)
    counts[60] = 100000
    pixels = np.repeat((np.arange(128, dtype='f4')+.5)/128, counts)
    image = np.repeat(pixels[None, None, :], 3, axis=0)
    args = GHSOptimizer.options(argparse.Namespace(ghs_histogram_model='line', ghs_tail_height=0))
    result = LogHistogramRenderer.assess(image, args, None, .95)
    assert result['profile']['regression_floor']['achieved']
    assert result['profile']['peak'] >= .25
    assert not result['targets_achieved']


@pytest.mark.parametrize('preserve', [False, True])
def test_length_engine_diffuse_override_accepts_common_search_signature(preserve: bool) -> None:
    """La recherche commune transmet allow_weak_preservation à la surcharge.

    Régression : l'appel par mot-clé de QuartileGHSProcessor levait TypeError
    en mode ``line`` ; le moteur de longueur reporte toujours ce contrôle.
    """
    before = dict(diffuse_median=.5, sky_median=.1)
    after = dict(diffuse_median=.1, sky_median=.1)
    processor = LogSpanGHSProcessor()
    assert processor.diffuse_rejections(before, after, allow_weak_preservation=preserve) == []
    assert processor.diffuse_rejections(before, after) == []
    # La garde commune, elle, refuse toujours cette baisse du diffus.
    assert QuartileGHSProcessor.diffuse_rejections(before, after)


def entry_profile(measurable: bool, **changes: object) -> JSONReport:
    """Profil minimal de référence de forme."""
    return dict(dict(measurable=measurable, peak=.03, shape=dict(drop_dex=2.) if measurable else None,
                     low_light_modes=dict(measurable=True, prominence_fraction=.2),
                     initial_peak=dict(secondary_rise_fraction=.2), prepeak_valley_dex=.2), **changes)


def test_unmeasurable_shape_falls_back_to_the_search_entry_with_fixed_dark_guards() -> None:
    """La forme vient de l'entrée, les gardes sombres restent antérieures à l'égalisation."""
    dark = dict(low_light_modes=dict(measurable=True, prominence_fraction=0.),
                initial_peak=dict(secondary_rise_fraction=0.), prepeak_valley_dex=0.)
    before, entry = entry_profile(False, **dark), entry_profile(True)
    reference, role = LogHistogramRenderer.usable_shape_reference(before, entry)
    assert role == 'search_entry_fallback'
    assert reference['shape'] == entry['shape'] and reference['measurable']
    assert {key: reference[key] for key in dark} == dark
    assert entry == entry_profile(True) and before == entry_profile(False, **dark)
    # Mesure sombre absente : celle de l'entrée, jamais un zéro inventé.
    missing = entry_profile(False, initial_peak=None)
    assert (LogHistogramRenderer.usable_shape_reference(missing, entry)[0]['initial_peak']
            == entry['initial_peak'])


@pytest.mark.parametrize('before,entry,role', [
    (True, True, 'pre_equalization'), (True, False, 'pre_equalization'),
    (False, False, 'pre_equalization'), (None, True, 'search_entry'),
])
def test_shape_reference_is_unchanged_outside_the_fallback(
    before: bool | None, entry: bool, role: str,
) -> None:
    """Une référence mesurable, ou sans remplaçante mesurable, est conservée."""
    first = None if before is None else entry_profile(before, peak=.01)
    last = entry_profile(entry)
    reference, observed = LogHistogramRenderer.usable_shape_reference(first, last)
    assert observed == role
    assert reference is (last if first is None else first)


def test_fallback_reference_lets_the_final_search_examine_candidates() -> None:
    """Régression M_101 et NGC_7380 : une référence non mesurable bloquait tout examen."""
    rng = np.random.default_rng(101)
    light = np.clip(.05+rng.exponential(.06, (128, 128)), 0, .95)
    image = np.repeat(light[None], 3, axis=0).astype('f4')
    args = GHSOptimizer.options(argparse.Namespace(ghs_quartile_iterations=1,
                                                  ghs_quartile_validations=2))
    _, report = LogHistogramRenderer().search(
        image, HistogramAnalyzer(), ComputeBackend('cpu'), args,
        reference_shape=entry_profile(False),
    )
    assert report['shape_reference_role'] == 'search_entry_fallback'
    audit = report['searches']['shape']['report']['iterations'][0]
    assert audit['before']['shape_preservation']['measurable']
    assert report['before']['render_quality']['score'] is not None
    assert report['before']['shape_preservation']['measurable']
    # Le repli modère le niveau à 0,8 par une mesure, sans modifier les options.
    after = report['after']['render_quality']
    assert report['effective_reference_weight'] == after['reference_damping']
    expected = 1-after['object_overshoot'] if after['object_visibility']['available'] else 0.
    assert after['reference_damping'] == pytest.approx(expected)
    assert after['reference_weight'] == args.ghs_quality_reference_weight == 1.
    assert audit['before']['render_quality']['reference_damping'] <= 1.
    _, regular = LogHistogramRenderer().search(
        image, HistogramAnalyzer(), ComputeBackend('cpu'), args,
    )
    assert regular['shape_reference_role'] == 'search_entry'
    assert regular['effective_reference_weight'] == 1.
