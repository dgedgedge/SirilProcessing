"""Recherche réduite : raccourci GraXpert, sinon suites du meilleur débruitage seul."""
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
    (accepted(.32), True), (accepted(.4), True), (accepted(.3199), False),
    (dict(status='excluded'), False), (dict(status='rejected', selection_score=.9), False),
    (accepted(float('nan')), False), (accepted(True), False), (dict(status='accepted'), False),
])
def test_graxpert_score_must_reach_threshold(variant: JSONReport, eligible: bool) -> None:
    """Le seuil est inclusif ; un rejet, une erreur ou un score non fini poursuivent."""
    verdict = Policy.assess(variant, 'denoise:graxpert', argparse.Namespace())
    assert verdict['eligible'] is eligible and verdict['minimum_score'] == .32
    assert verdict['preferred'] == 'denoise:graxpert'


@pytest.mark.parametrize('value', [0, -.1, float('nan'), float('inf'), True, '0.35'])
def test_invalid_threshold(value: object) -> None:
    """Un seuil invalide est refusé avant tout traitement d'image."""
    with pytest.raises(ValueError, match='restoration_early_stop_score'):
        Policy.threshold(argparse.Namespace(restoration_early_stop_score=value))


GX, CC, SI = ('denoise', 'graxpert'), ('denoise', 'cosmic_clarity'), ('denoise', 'siril')
SS, SC, RL = ('sharpen', 'siril'), ('sharpen', 'cosmic_clarity'), ('sharpen', 'richardson_lucy')
AR = ('sharpen', 'aberration_remover')
VARIANTS = [(), (CC,), (SI,), (GX,), (SS,), (SC,), (RL,), (CC, SS), (GX, SC), (GX, RL),
            (GX, SS), (SS, GX), (SS, CC), (CC, SC), (CC, RL), (SI, SS), (AR,), (AR, GX),
            (AR, CC)]


def test_plan_puts_reference_then_denoisers_alone_graxpert_first() -> None:
    """Référence, GraXpert seul, autres débruitages seuls dans l'ordre du plan, reste."""
    plan, shortcut, selection = Policy.plan(VARIANTS)
    assert plan[:4] == [(), (GX,), (CC,), (SI,)]
    assert sorted(plan, key=repr) == sorted(VARIANTS, key=repr)
    assert (shortcut, selection) == (1, 3)
    plan, shortcut, selection = Policy.plan([v for v in VARIANTS if v != (GX,)])
    assert plan[:3] == [(), (CC,), (SI,)] and (shortcut, selection) == (None, 2)
    without = [v for v in VARIANTS if len(v) != 1 or v[0][0] != 'denoise']
    assert Policy.plan(without) == (without, None, None)


def test_shortcut_follow_ups_skip_cosmic_clarity_sharpening() -> None:
    """Raccourci : GraXpert → Siril d'abord, puis les autres nettetés sauf Cosmic Clarity."""
    assert Policy.follow_ups(VARIANTS, 'denoise:graxpert') == [(GX, SS), (GX, RL)]
    assert Policy.follow_ups([v for v in VARIANTS if v != (GX, SS)],
                             'denoise:graxpert') == [(GX, RL)]


def test_selection_keeps_only_chains_of_the_best_denoiser() -> None:
    """Suites du meilleur débruitage : toutes ses nettetés, ordre inverse et AR ;
    sans débruitage accepté, seulement les nettetés seules."""
    assert Policy.selection(VARIANTS, 'denoise:cosmic_clarity') == [
        (CC, SS), (CC, SC), (CC, RL), (SS, CC), (AR,), (AR, CC)]
    assert Policy.selection(VARIANTS, 'denoise:siril') == [(SI, SS), (AR,)]
    assert Policy.selection(VARIANTS, None) == [(SS,), (SC,), (RL,), (AR,)]
    remaining = VARIANTS[5:]
    chosen = Policy.selection(remaining, 'denoise:graxpert')
    assert chosen == [(GX, SS), (GX, SC), (GX, RL), (SS, GX), (AR,), (AR, GX)]
    reordered = Policy.reorder(remaining, chosen)
    assert reordered[:len(chosen)] == chosen
    assert sorted(reordered, key=repr) == sorted(remaining, key=repr)


def test_best_denoiser_keeps_graxpert_on_ties() -> None:
    """Le meilleur score strictement positif gagne ; GraXpert, évalué d'abord,
    reste retenu à égalité ; un rejet (score None) ou un score nul ne compte pas."""
    def verdict(name: str, score: float | None) -> JSONReport:
        """Verdict minimal d'un débruitage seul."""
        return dict(preferred=f'denoise:{name}', preferred_score=score)
    assert Policy.best([verdict('graxpert', .276), verdict('cosmic_clarity', None),
                        verdict('siril', .26)]) == 'denoise:graxpert'
    assert Policy.best([verdict('graxpert', .3), verdict('siril', .3)]) == 'denoise:graxpert'
    assert Policy.best([verdict('graxpert', None), verdict('siril', .1)]) == 'denoise:siril'
    assert Policy.best([verdict('graxpert', None), verdict('siril', 0.0)]) is None
    assert Policy.best([]) is None


def test_assessment_outside_shortcut_has_no_threshold() -> None:
    """Hors raccourci, le verdict garde le score sans seuil ni éligibilité."""
    verdict = Policy.assess(accepted(.5), 'denoise:siril', argparse.Namespace(), shortcut=False)
    assert verdict == dict(eligible=None, preferred='denoise:siril', preferred_score=.5,
                           minimum_score=None)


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


@pytest.mark.parametrize('mode', ['stop', 'stop_without_siril', 'cosmic_best',
                                  'graxpert_best', 'none_accepted', 'disabled'])
def test_search_reduced_by_denoisers_alone(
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
    scores: dict[int, float | None] = {2: .4, 3: .1, 4: .15, 25: .45, 26: .3, 27: .5}
    if mode == 'cosmic_best':
        # GraXpert sous le seuil, Cosmic Clarity meilleur débruitage seul.
        scores.update({2: .31, 3: .36, 4: .2, 35: .45, 36: .48, 37: .42, 5: .9})
    elif mode == 'graxpert_best':
        # Cas Helene : GraXpert 0,276, Cosmic Clarity rejeté, Siril 0,260.
        scores.update({2: .276, 3: None, 4: .26, 25: .2, 26: None, 27: .1, 45: .9})
    elif mode == 'none_accepted':
        scores.update({2: None, 3: None, 4: None, 5: .1, 6: .3, 7: .2})

    def final(self: RestorationChainProcessor, original: Path, candidate: Path,
              reference: object, work: Path, args: argparse.Namespace,
              operations: tuple[str, ...]) -> JSONReport:
        """Score selon le parcours encodé ; None signifie un rejet final."""
        value = int(round(float(fits.getdata(candidate)[0, 0])))
        score = scores.get(value, .2)
        if score is None:
            return dict(status='rejected', score_details={}, criteria={})
        return dict(accepted(score), score_details={}, criteria={})

    monkeypatch.setattr(RestorationComparisonProcessor, 'engines', classmethod(engines))
    monkeypatch.setattr(RestorationChainProcessor, '_final_evaluation', final)
    report = tmp_path / 'restoration.json'
    args = argparse.Namespace(restoration_early_stop=mode != 'disabled',
                              restoration_previews=False)
    result = RestorationChainProcessor().post_process(source, report, args)
    early = result['early_stop']
    evaluated = [tuple(variant['chain']) for variant in result['variants']]
    output = int(round(float(fits.getdata(result['output_image'])[0, 0])))
    summary = Path(result['summary_path']).read_text()
    assert early['evaluated_variant_count'] == len(evaluated)
    assert fits.getdata(source)[0, 0] == 0
    if mode != 'disabled':
        assert early['skipped_variant_count'] == early['planned_variant_count'] - len(evaluated)
        assert early['triggered'] and early['skipped_variant_count'] > 0
        assert evaluated[0] == () and calls[0] == 2
    alone = [('denoise:graxpert',), ('denoise:cosmic_clarity',), ('denoise:siril',)]
    if mode in ('stop', 'stop_without_siril'):
        assert early['reason'] == 'graxpert_score_reached'
        follow_ups = [('denoise:graxpert', f'sharpen:{name}')
                      for name in ('siril', 'richardson_lucy')]
        if mode == 'stop_without_siril':
            follow_ups = follow_ups[1:]
        assert evaluated[1:] == [('denoise:graxpert',), *follow_ups]
        assert early['follow_up_chains'] == [list(chain) for chain in follow_ups]
        assert calls == [2, *([25] if mode == 'stop' else []), 27] and output == 27
        assert [v['eligible'] for v in early['assessments']] == [True]
        assert 'ARRÊT ANTICIPÉ : GraXpert seul atteint le seuil' in summary
    elif mode == 'cosmic_best':
        assert early['reason'] == 'best_denoiser_selected'
        assert early['preferred_denoiser'] == 'denoise:cosmic_clarity'
        assert [v['preferred'] for v in early['assessments']] == [c[0] for c in alone]
        assert [v['eligible'] for v in early['assessments']] == [False, None, None]
        follow_ups = [('denoise:cosmic_clarity', f'sharpen:{name}')
                      for name in ('siril', 'cosmic_clarity', 'richardson_lucy')]
        assert evaluated[1:] == [*alone, *follow_ups]
        assert calls == [2, 3, 4, 35, 36, 37] and output == 36
        assert 'meilleur débruitage seul : Cosmic Clarity' in summary
    elif mode == 'graxpert_best':
        assert early['reason'] == 'best_denoiser_selected'
        assert early['preferred_denoiser'] == 'denoise:graxpert'
        assert [v['preferred_score'] for v in early['assessments']] == [.276, None, .26]
        follow_ups = [('denoise:graxpert', f'sharpen:{name}')
                      for name in ('siril', 'cosmic_clarity', 'richardson_lucy')]
        assert evaluated[1:] == [*alone, *follow_ups]
        # Ni Siril → netteté (45, pourtant meilleur), ni les nettetés seules.
        assert calls == [2, 3, 4, 25, 26, 27] and output == 2
    elif mode == 'none_accepted':
        assert early['reason'] == 'no_denoiser_accepted'
        assert early['preferred_denoiser'] is None
        assert evaluated[1:] == [*alone, ('sharpen:siril',), ('sharpen:cosmic_clarity',),
                                 ('sharpen:richardson_lucy',)]
        assert calls == [2, 3, 4, 5, 6, 7] and output == 6
        assert 'aucun débruitage seul accepté' in summary
    else:
        assert not early['triggered'] and early['skipped_variant_count'] == 0
        assert len(evaluated) == early['planned_variant_count']
        assert early['reason'] == 'disabled' and output == 27


@pytest.mark.parametrize(('early', 'expected'), [
    (dict(triggered=False, reason='disabled'), None),
    (dict(triggered=True, reason='graxpert_score_reached',
          preferred_denoiser='denoise:graxpert'), 'GraXpert seul atteint le seuil'),
    # Rapports antérieurs : ancien raccourci Cosmic Clarity, puis sans débruitage nommé.
    (dict(triggered=True, reason='cosmic_clarity_score_reached',
          preferred_denoiser='denoise:cosmic_clarity'), 'Cosmic Clarity seul atteint le seuil'),
    (dict(triggered=True), 'GraXpert seul atteint le seuil'),
    (dict(triggered=True, reason='best_denoiser_selected', preferred_denoiser='denoise:siril',
          assessments=[dict(preferred='denoise:graxpert'), dict(preferred='denoise:siril')]),
     'raccourci GraXpert non atteint ; meilleur débruitage seul : Siril'),
    (dict(triggered=True, reason='best_denoiser_selected', preferred_denoiser='denoise:siril',
          assessments=[dict(preferred='denoise:siril')]),
     'sans GraXpert seul ; meilleur débruitage seul : Siril'),
    (dict(triggered=True, reason='no_denoiser_accepted', preferred_denoiser=None,
          assessments=[dict(preferred='denoise:graxpert')]),
     'raccourci GraXpert non atteint, aucun débruitage seul accepté avec un score positif'),
])
def test_describe_names_the_reason(early: JSONReport, expected: str | None) -> None:
    """Le motif de l'arrêt est décrit, y compris sans GraXpert et pour les anciens rapports."""
    early = dict(early, evaluated_variant_count=4, planned_variant_count=16,
                 skipped_variant_count=12)
    text = Policy.describe(early)
    if expected is None:
        assert text is None
    else:
        assert text.startswith(expected) and '12 variantes non exécutées' in text
