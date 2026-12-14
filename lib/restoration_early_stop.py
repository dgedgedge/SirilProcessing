"""Arrêt anticipé quand un débruitage seul atteint un score commun à toutes les images.

Débruitages candidats, dans l'ordre : GraXpert, puis Cosmic Clarity si
GraXpert seul n'atteint pas le seuil (rejet, erreur ou score insuffisant).
Le plan évalue l'image de référence, le premier débruitage seul, puis chaque
netteté disponible après lui (Siril d'abord, puis Richardson-Lucy… dans
l'ordre du plan), sauf la netteté Cosmic Clarity : son gain de FWHM peut retirer
une part notable du flux stellaire, elle n'est essayée que
dans la recherche complète. Si le débruitage seul est accepté avec un score au
moins égal au seuil, la recherche s'arrête après ses chaînes débruitage →
netteté. Sinon, les variantes restantes sont réordonnées pour le débruitage
suivant ; si aucun n'atteint le seuil, toutes les chaînes sont évaluées. Le
choix final reste le meilleur score parmi les variantes évaluées. Voir
docs/scripts/postProcess/restoration.md.
"""
from __future__ import annotations

import argparse
import math
from collections.abc import Sequence
from typing import TypeVar

from lib.parameterized_component import ParameterizedComponent
from lib.type_defs import JSONReport, JSONValue

Chain = TypeVar('Chain', bound=tuple)


class RestorationEarlyStop(ParameterizedComponent):
    """Déclare les options et décide de l'arrêt après un débruitage seul.

    Le seuil par défaut, 0,32, vient de dix images évaluées en recherche
    complète : une chaîne commençant par GraXpert y gagne toujours, GraXpert
    seul obtient 0,337 à 0,442 et la meilleure chaîne sans GraXpert au plus
    0,309. Un seuil plus haut écartait des intégrations profondes, dont le
    faible bruit limite le gain mesurable sans qu'une autre chaîne gagne.
    Le score est sans unité (ratios de FWHM et gain de bruit relatif), donc
    comparable d'une image à l'autre. Avec ``--no-restoration-early-stop``,
    toutes les chaînes sont évaluées.
    """

    PREFERRED_DENOISERS = ('denoise:graxpert', 'denoise:cosmic_clarity')
    FIRST_SHARPENER = 'sharpen:siril'
    # Nettetés exclues des suites du raccourci (essayées en recherche complète).
    SKIPPED_SHARPENERS = ('sharpen:cosmic_clarity',)
    DEFAULT_SCORE = 0.32

    @classmethod
    def add_arguments(cls, parser: argparse.ArgumentParser) -> None:
        """Expose activation et seuil, résolus par Config comme les moteurs."""
        if any(action.dest == 'restoration_early_stop' for action in parser._actions):
            return
        parser.add_argument(
            '--restoration-early-stop', action=argparse.BooleanOptionalAction,
            default=True,
            help='Arrêter si GraXpert seul, à défaut Cosmic Clarity seul, atteint le '
                 'seuil de score, après les essais débruitage → netteté (sauf netteté '
                 'Cosmic Clarity) ; --no-restoration-early-stop teste toutes les chaînes',
        )
        parser.add_argument(
            '--restoration-early-stop-score', type=float, default=cls.DEFAULT_SCORE,
            help='Score du débruitage seul à atteindre pour l\'arrêt anticipé '
                 f'(sans unité, défaut {cls.DEFAULT_SCORE})',
        )

    @classmethod
    def threshold(cls, args: argparse.Namespace) -> float:
        """Valide et retourne le seuil, un nombre fini strictement positif."""
        value = getattr(args, 'restoration_early_stop_score', cls.DEFAULT_SCORE)
        if (isinstance(value, bool) or not isinstance(value, (int, float))
                or not math.isfinite(value) or value <= 0):
            raise ValueError('restoration_early_stop_score doit être un nombre fini > 0')
        return float(value)

    @staticmethod
    def names(chain: Sequence[tuple]) -> tuple[str, ...]:
        """Nomme une chaîne par ses étapes ``opération:moteur``."""
        return tuple(f'{operation}:{name}' for operation, name, *_ in chain)

    @classmethod
    def follow_ups(cls, variants: Sequence[Chain], denoiser: str) -> list[Chain]:
        """Chaînes ``denoiser`` → netteté du plan, Siril en tête, sans SKIPPED_SHARPENERS."""
        chains = [chain for chain in variants
                  if len(names := cls.names(chain)) == 2
                  and names[0] == denoiser and names[1].startswith('sharpen:')
                  and names[1] not in cls.SKIPPED_SHARPENERS]
        return sorted(chains, key=lambda chain: cls.names(chain)[1] != cls.FIRST_SHARPENER)

    @classmethod
    def plan(
        cls, variants: Sequence[Chain], after: str | None = None,
    ) -> tuple[list[Chain], int | None, int | None, str | None]:
        """Ordonne référence, débruitage seul, ses suites, puis le reste.

        Le débruitage est le premier de PREFERRED_DENOISERS présent seul dans
        ``variants`` et placé après ``after`` (None : depuis le premier). Rend
        (plan, index de décision, index de la dernière suite, débruitage).
        L'index de décision est celui du débruitage seul ; l'index de la
        dernière suite vaut None sans netteté disponible. Sans débruitage
        candidat, l'ordre est conservé et les trois derniers éléments valent
        None. Pour réordonner les variantes restantes après un échec,
        ``variants`` ne contient que celles-ci (sans référence).
        """
        order = list(cls.PREFERRED_DENOISERS)
        candidates = order[order.index(after) + 1:] if after in order else order
        for denoiser in candidates:
            preferred = next((chain for chain in variants
                              if cls.names(chain) == (denoiser,)), None)
            if preferred is None:
                continue
            follows = cls.follow_ups(variants, denoiser)
            first = [chain for chain in variants if not chain] + [preferred]
            ordered = first + follows
            ordered += [chain for chain in variants if chain not in ordered]
            return (ordered, len(first) - 1,
                    len(first) + len(follows) - 1 if follows else None, denoiser)
        return list(variants), None, None, None

    @classmethod
    def assess(cls, variant: JSONReport, denoiser: str, args: argparse.Namespace) -> JSONReport:
        """Compare le score final du débruitage seul ``denoiser`` au seuil.

        Un rejet local ou final, une erreur ou un score absent ou non fini
        n'atteignent jamais le seuil.
        """
        threshold = cls.threshold(args)
        value: JSONValue = variant.get('selection_score')
        score = (float(value) if variant.get('status') == 'accepted'
                 and not isinstance(value, bool) and isinstance(value, (int, float))
                 and math.isfinite(value) else None)
        return dict(
            eligible=score is not None and score >= threshold,
            preferred=denoiser, preferred_score=score,
            minimum_score=threshold,
        )
