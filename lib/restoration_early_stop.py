"""Arrêt anticipé quand GraXpert seul atteint un score commun à toutes les images.

Le plan prioritaire évalue l'image de référence, GraXpert seul, puis chaque
netteté disponible après GraXpert (Siril d'abord, puis Richardson-Lucy,
Cosmic Clarity… dans l'ordre du plan). Si GraXpert seul est accepté avec un
score au moins égal au seuil, la recherche s'arrête après ces chaînes
GraXpert → netteté, toujours essayées pour améliorer le score ; les autres
débruitages et combinaisons ne sont pas exécutés. Sinon, toutes les chaînes
sont évaluées. Le choix final reste le
meilleur score parmi les variantes évaluées. Voir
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
    """Déclare les options et décide de l'arrêt après GraXpert seul.

    Le seuil par défaut, 0,35, vient d'un lot de neuf images : GraXpert seul y
    obtient 0,374 à 0,442 et la meilleure chaîne sans GraXpert au plus 0,309.
    Le score est sans unité (ratios de FWHM et gain de bruit relatif), donc
    comparable d'une image à l'autre. Avec ``--no-restoration-early-stop``,
    toutes les chaînes sont évaluées.
    """

    PREFERRED_DENOISER = 'denoise:graxpert'
    FIRST_SHARPENER = 'sharpen:siril'
    DEFAULT_SCORE = 0.35

    @classmethod
    def add_arguments(cls, parser: argparse.ArgumentParser) -> None:
        """Expose activation et seuil, résolus par Config comme les moteurs."""
        if any(action.dest == 'restoration_early_stop' for action in parser._actions):
            return
        parser.add_argument(
            '--restoration-early-stop', action=argparse.BooleanOptionalAction,
            default=True,
            help='Arrêter si GraXpert seul atteint le seuil de score, après les essais '
                 'GraXpert → chaque netteté disponible ; --no-restoration-early-stop teste '
                 'toutes les chaînes',
        )
        parser.add_argument(
            '--restoration-early-stop-score', type=float, default=cls.DEFAULT_SCORE,
            help='Score de GraXpert seul à atteindre pour l\'arrêt anticipé '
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
    def follow_ups(cls, variants: Sequence[Chain]) -> list[Chain]:
        """Chaînes GraXpert → netteté du plan, Siril en tête, sinon ordre conservé."""
        chains = [chain for chain in variants
                  if len(names := cls.names(chain)) == 2
                  and names[0] == cls.PREFERRED_DENOISER and names[1].startswith('sharpen:')]
        return sorted(chains, key=lambda chain: cls.names(chain)[1] != cls.FIRST_SHARPENER)

    @classmethod
    def plan(cls, variants: Sequence[Chain]) -> tuple[list[Chain], int | None, int | None]:
        """Ordonne référence, GraXpert seul, GraXpert → chaque netteté, puis le reste.

        Rend (plan, index de décision, index de la dernière suite). L'index de
        décision est celui de GraXpert seul ; l'index de la dernière suite vaut
        None si aucune netteté n'est disponible après GraXpert. Sans GraXpert
        seul dans le plan, l'ordre est conservé et les deux index valent None.
        """
        preferred = next((chain for chain in variants
                          if cls.names(chain) == (cls.PREFERRED_DENOISER,)), None)
        if preferred is None:
            return list(variants), None, None
        follows = cls.follow_ups(variants)
        first = [chain for chain in variants if not chain] + [preferred]
        ordered = first + follows
        ordered += [chain for chain in variants if chain not in ordered]
        return ordered, len(first) - 1, (len(first) + len(follows) - 1 if follows else None)

    @classmethod
    def assess(cls, variant: JSONReport, args: argparse.Namespace) -> JSONReport:
        """Compare le score final de GraXpert seul au seuil.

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
            preferred=cls.PREFERRED_DENOISER, preferred_score=score,
            minimum_score=threshold,
        )
