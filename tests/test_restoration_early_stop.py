"""Arrêt anticipé : GraXpert seul, à défaut Cosmic Clarity seul, puis ses nettetés (sauf Cosmic Clarity)."""
from __future__ import annotations

import argparse
from pathlib import Path

from astropy.io import fits
import numpy as np
import pytest

from lib.config import Config
from lib.processor import processor
from lib.restoration import RestorationComparisonProcessor
from lib.restoration_chains import RestorationChainProcessor
from lib.restoration_early_stop import RestorationEarlyStop as Policy
from lib.type_defs import JSONReport


def accepted(score: float) -> JSONReport:
    """Variante acceptée au score donné."""
    return dict(status='accepted', selection_score=score)


@pytest.mark.parametrize(('variant', 'eligible'), [
    (accepted(.35), True), (accepted(.4), True), (accepted(.3499), False),
    (dict(status='excluded'), False), (dict(status='rejected', selection_score=.9), False),
    (accepted(float('nan')), False), (accepted(True), False), (dict(status='accepted'), False),
])
def test_graxpert_score_must_reach_threshold(variant: JSONReport, eligible: bool) -> None:
    """Le seuil est inclusif ; un rejet, une erreur ou un score non fini poursuivent."""
    verdict = Policy.assess(variant, 'denoise:graxpert', argparse.Namespace())
    assert verdict['eligible'] is eligible and verdict['minimum_score'] == .35
    assert verdict['preferred'] == 'denoise:graxpert'


@pytest.mark.parametrize('value', [0, -.1, float('nan'), float('inf'), True, '0.35'])
def test_invalid_threshold(value: object) -> None:
    """Un seuil invalide est refusé avant tout traitement d'image."""
    with pytest.raises(ValueError, match='restoration_early_stop_score'):
        Policy.threshold(argparse.Namespace(restoration_early_stop_score=value))


def test_plan_puts_graxpert_then_its_sharpeners_first() -> None:
    """Référence, GraXpert seul, GraXpert → Siril puis les autres nettetés sauf
    Cosmic Clarity, puis le reste ; sans GraXpert, Cosmic Clarity seul le remplace."""
    gx, cc, si = ('denoise', 'graxpert'), ('denoise', 'cosmic_clarity'), ('denoise', 'siril')
    ss, sc, rl = ('sharpen', 'siril'), ('sharpen', 'cosmic_clarity'), ('sharpen', 'richardson_lucy')
    variants = [(), (cc,), (si,), (gx,), (ss,), (sc,), (rl,), (cc, ss), (gx, sc), (gx, rl),
                (gx, ss), (ss, gx), (cc, sc), (cc, rl)]
    plan, decision, follow, denoiser = Policy.plan(variants)
    assert plan[:5] == [(), (gx,), (gx, ss), (gx, rl), (cc,)]
    assert sorted(plan, key=repr) == sorted(variants, key=repr)
    assert (decision, follow, denoiser) == (1, 3, 'denoise:graxpert')
    plan, decision, follow, _ = Policy.plan([v for v in variants if v != (gx, ss)])
    assert plan[:3] == [(), (gx,), (gx, rl)] and (decision, follow) == (1, 2)
    plan, decision, follow, _ = Policy.plan([v for v in variants if len(v) < 2 or v[0] != gx])
    assert (decision, follow) == (1, None)
    # Seconde possibilité : variantes restantes après GraXpert seul, réordonnées.
    remaining = [v for v in plan if v not in ((), (gx,))]
    plan, decision, follow, denoiser = Policy.plan(remaining, after='denoise:graxpert')
    assert plan[:3] == [(cc,), (cc, ss), (cc, rl)] and (cc, sc) in plan[3:]
    assert (decision, follow, denoiser) == (0, 2, 'denoise:cosmic_clarity')
    assert Policy.plan(remaining, after='denoise:cosmic_clarity') == (remaining, None, None, None)
    without = [v for v in variants if gx not in v and cc not in v]
    assert Policy.plan(without) == (without, None, None, None)


def test_options_belong_to_the_service(tmp_path: Path) -> None:
    """CLI > JSON > défaut ; les anciens seuils FWHM et bruit ne sont plus des options."""
    config = Config(tmp_path / 'settings.json')
    config.set('restoration_early_stop', False)
    config.set('restoration_early_stop_score', .4)
    config.set('restoration_early_stop_fwhm_gain', .4)
    parser = argparse.ArgumentParser()
    config.register(RestorationChainProcessor, parser)
    args = config.parse_args(parser, [])
    assert not args.restoration_early_stop and args.restoration_early_stop_score == .4
    args = config.parse_args(parser, ['--restoration-early-stop',
                                     '--restoration-early-stop-score', '.3'])
    config.bind_parameters(args)
    assert Policy()._get_args().restoration_early_stop is True
    assert Policy.threshold(Policy()._get_args()) == .3
    assert not hasattr(args, 'restoration_early_stop_fwhm_gain')
    with pytest.raises(SystemExit):
        config.parse_args(parser, ['--restoration-early-stop-fwhm-gain', '.4'])


# Codes des faux moteurs : la valeur du pixel (0, 0) encode le parcours.
CODES = {('denoise', 'graxpert'): 2, ('denoise', 'cosmic_clarity'): 3,
         ('denoise', 'siril'): 4, ('sharpen', 'siril'): 5, ('sharpen', 'cosmic_clarity'): 6,
         ('sharpen', 'richardson_lucy'): 7}


@pytest.mark.parametrize('mode', ['stop', 'stop_without_siril', 'cosmic_second',
                                  'below_threshold', 'disabled'])
def test_search_stops_after_preferred_denoiser_then_sharpeners(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str,
) -> None:
    """De vrais FITS portent la signature de leur parcours, sans moteur réel."""
    source = tmp_path / 'source.fits'
    data = np.random.default_rng(42).normal(.1, .001, (96, 96)).astype('float32')
    data[0, 0] = 0
    fits.writeto(source, data)
    calls: list[int] = []

    def engine(code: int) -> type[processor]:
        """Fabrique un moteur qui accepte et signe sa sortie."""
        class Fake(processor):
            """Moteur déterministe."""

            @classmethod
            def add_arguments(cls, parser: argparse.ArgumentParser) -> None:
                """Aucun paramètre."""

            def post_process(self, input_path: Path, output_path: Path,
                             args: argparse.Namespace | None = None) -> JSONReport:
                """Encode l'entrée puis le code du traitement."""
                pixels = fits.getdata(input_path).copy()
                pixels[0, 0] = int(round(float(pixels[0, 0]))) * 10 + code
                calls.append(int(pixels[0, 0]))
                destination = output_path.with_suffix('.fits')
                fits.writeto(destination, pixels, fits.getheader(input_path))
                return dict(status='accepted', output_image=str(destination))
        # Le cache des calculs distingue les moteurs par module et nom de classe.
        Fake.__name__ = Fake.__qualname__ = f'Fake{code}'
        return Fake

    fakes = {key: engine(code) for key, code in CODES.items()}

    def engines(cls: type, args: argparse.Namespace) -> list:
        """Trois débruitages et trois nettetés, Siril absent pour un mode."""
        return [(name, fake) for (operation, name), fake in fakes.items()
                if operation == cls.operation
                and not (mode == 'stop_without_siril' and (operation, name) == ('sharpen', 'siril'))]

    # GraXpert → Richardson-Lucy (27) meilleur que GraXpert → Siril (25).
    scores = {2: .4, 3: .1, 4: .15, 25: .45, 26: .3, 27: .5}
    if mode in ('below_threshold', 'cosmic_second'):
        scores.update({2: .34, 25: .3, 27: .3, 4: .5})
    if mode == 'cosmic_second':
        scores.update({3: .36, 35: .45, 37: .42})

    def final(self: RestorationChainProcessor, original: Path, candidate: Path,
              reference: object, work: Path, args: argparse.Namespace,
              operations: tuple[str, ...]) -> JSONReport:
        """Score selon le parcours encodé."""
        value = int(round(float(fits.getdata(candidate)[0, 0])))
        return dict(accepted(scores.get(value, .2)), score_details={}, criteria={})

    monkeypatch.setattr(RestorationComparisonProcessor, 'engines', classmethod(engines))
    monkeypatch.setattr(RestorationChainProcessor, '_final_evaluation', final)
    report = tmp_path / 'restoration.json'
    args = argparse.Namespace(restoration_early_stop=mode != 'disabled',
                              restoration_previews=False)
    result = RestorationChainProcessor().post_process(source, report, args)
    early = result['early_stop']
    evaluated = [tuple(variant['chain']) for variant in result['variants']]
    output = int(round(float(fits.getdata(result['output_image'])[0, 0])))
    assert early['evaluated_variant_count'] == len(evaluated)
    assert fits.getdata(source)[0, 0] == 0
    if mode in ('stop', 'stop_without_siril'):
        assert early['triggered'] and early['reason'] == 'graxpert_score_reached'
        assert calls[0] == 2 and 3 not in calls and 4 not in calls and 26 not in calls
        follow_ups = [('denoise:graxpert', f'sharpen:{name}')
                      for name in ('siril', 'richardson_lucy')]
        if mode == 'stop_without_siril':
            follow_ups = follow_ups[1:]
        assert evaluated[1:] == [('denoise:graxpert',), *follow_ups]
        assert early['follow_up_chains'] == [list(chain) for chain in follow_ups]
        assert calls == [2, *([25] if mode == 'stop' else []), 27] and output == 27
        assert early['skipped_variant_count'] == early['planned_variant_count'] - len(evaluated)
        assert 'ARRÊT ANTICIPÉ : GraXpert seul' in Path(result['summary_path']).read_text()
    elif mode == 'cosmic_second':
        assert early['triggered'] and early['reason'] == 'cosmic_clarity_score_reached'
        assert [v['preferred'] for v in early['assessments']] == [
            'denoise:graxpert', 'denoise:cosmic_clarity']
        assert evaluated[1:] == [('denoise:graxpert',), ('denoise:cosmic_clarity',),
                                 ('denoise:cosmic_clarity', 'sharpen:siril'),
                                 ('denoise:cosmic_clarity', 'sharpen:richardson_lucy')]
        assert calls == [2, 3, 35, 37] and output == 35
        assert early['preferred_denoiser'] == 'denoise:cosmic_clarity'
        assert 'ARRÊT ANTICIPÉ : Cosmic Clarity seul' in Path(result['summary_path']).read_text()
    else:
        assert not early['triggered'] and early['skipped_variant_count'] == 0
        assert len(evaluated) == early['planned_variant_count']
        assert early['reason'] == ('disabled' if mode == 'disabled' else 'full_search_required')
        assert output == (4 if mode == 'below_threshold' else 27)
        if mode == 'below_threshold':
            assert evaluated[1:3] == [('denoise:graxpert',), ('denoise:cosmic_clarity',)]
