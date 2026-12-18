"""Recherche réduite des chaînes de restauration, guidée par les débruitages seuls.

Deux décisions, dans cet ordre :

1. Raccourci : si GraXpert seul est accepté avec un score au moins égal au
   seuil, seules ses suites débruitage → netteté sont évaluées (Siril d'abord,
   puis Richardson-Lucy… dans l'ordre du plan), sauf la netteté Cosmic Clarity :
   son gain de FWHM peut retirer une part notable du flux stellaire.
2. Sélection : sinon, les autres débruitages seuls sont évalués. Le meilleur
   débruitage seul accepté (GraXpert compris, gardé en cas d'égalité) est
   retenu et seules ses suites sont évaluées : débruitage → chaque netteté
   (Cosmic Clarity comprise, jugée par stellar_flux_loss), netteté → ce
   débruitage, Aberration Remover seul et Aberration Remover → ce débruitage.
   Si aucun débruitage seul n'est accepté, seules les nettetés seules sont
   évaluées.

Les autres variantes ne sont pas exécutées. Le choix final reste le meilleur
score parmi les variantes évaluées. Voir docs/scripts/postProcess/restoration.md.
"""
from __future__ import annotations

import argparse
import math
from collections.abc import Mapping, Sequence
from typing import TypeVar

from lib.parameterized_component import ParameterizedComponent
from lib.type_defs import JSONReport, JSONValue

Chain = TypeVar('Chain', bound=tuple)


class RestorationEarlyStop(ParameterizedComponent):
    """Déclare les options et choisit les variantes à évaluer après les débruitages seuls.

    Le seuil par défaut, 0,32, vient de dix images évaluées en recherche
    complète : une chaîne commençant par GraXpert y gagne toujours, GraXpert
    seul obtient 0,337 à 0,442 et la meilleure chaîne sans GraXpert au plus
    0,309. Un seuil plus haut écartait des intégrations profondes, dont le
    faible bruit limite le gain mesurable sans qu'une autre chaîne gagne.
    Le score est sans unité (ratios de FWHM et gain de bruit relatif), donc
    comparable d'une image à l'autre. Il ne sert qu'au raccourci GraXpert ; la
    sélection compare les débruitages seuls entre eux. Avec
    ``--no-restoration-early-stop``, toutes les chaînes sont évaluées.
    """

    SHORTCUT_DENOISER = 'denoise:graxpert'
    FIRST_SHARPENER = 'sharpen:siril'
    ABERRATION = 'sharpen:aberration_remover'
    # Nettetés exclues des suites du raccourci (essayées après sélection).
    SHORTCUT_SKIPPED_SHARPENERS = ('sharpen:cosmic_clarity',)
    DEFAULT_SCORE = 0.32
    # Noms lisibles des moteurs, aussi utilisés par le journal des chaînes.
    LABELS = {'graxpert': 'GraXpert', 'cosmic_clarity': 'Cosmic Clarity', 'siril': 'Siril',
              'richardson_lucy': 'Richardson-Lucy', 'aberration_remover': 'Aberration Remover'}

    @classmethod
    def add_arguments(cls, parser: argparse.ArgumentParser) -> None:
        """Expose activation et seuil, résolus par Config comme les moteurs."""
        if any(action.dest == 'restoration_early_stop' for action in parser._actions):
            return
        parser.add_argument(
            '--restoration-early-stop', action=argparse.BooleanOptionalAction,
            default=True,
            help='Recherche réduite : si GraXpert seul atteint le seuil, seulement ses '
                 'essais débruitage → netteté (sauf netteté Cosmic Clarity) ; sinon les '
                 'suites du meilleur débruitage seul, ou les nettetés seules si aucun '
                 'n\'est accepté ; --no-restoration-early-stop teste toutes les chaînes',
        )
        parser.add_argument(
            '--restoration-early-stop-score', type=float, default=cls.DEFAULT_SCORE,
            help='Score de GraXpert seul à atteindre pour le raccourci '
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
    def label(cls, step: str | None) -> str:
        """Nom lisible d'une étape ``opération:moteur``."""
        if not step:
            return 'aucun'
        engine = step.split(':', 1)[-1]
        return cls.LABELS.get(engine, engine)

    @classmethod
    def denoiser_alone(cls, chain: Sequence[tuple]) -> str | None:
        """Nom du débruitage si ``chain`` est un débruitage seul, sinon None."""
        names = cls.names(chain)
        return names[0] if len(names) == 1 and names[0].startswith('denoise:') else None

    @classmethod
    def _sharpen_after(cls, variants: Sequence[Chain], denoiser: str,
                       skipped: Sequence[str] = ()) -> list[Chain]:
        """Chaînes ``denoiser`` → netteté du plan, Siril en tête."""
        chains = [chain for chain in variants
                  if len(names := cls.names(chain)) == 2
                  and names[0] == denoiser and names[1].startswith('sharpen:')
                  and names[1] not in skipped]
        return sorted(chains, key=lambda chain: cls.names(chain)[1] != cls.FIRST_SHARPENER)

    @classmethod
    def follow_ups(cls, variants: Sequence[Chain], denoiser: str) -> list[Chain]:
        """Suites du raccourci : ``denoiser`` → netteté, sans netteté Cosmic Clarity."""
        return cls._sharpen_after(variants, denoiser, cls.SHORTCUT_SKIPPED_SHARPENERS)

    @classmethod
    def selection(cls, variants: Sequence[Chain], denoiser: str | None) -> list[Chain]:
        """Variantes à évaluer après la sélection du meilleur débruitage seul.

        Avec ``denoiser`` : ses associations à chaque netteté (Siril en tête),
        puis, dans l'ordre du plan, netteté → ``denoiser``, Aberration Remover
        seul et Aberration Remover → ``denoiser``. Sans débruitage accepté
        (None) : les nettetés seules, Aberration Remover compris.
        """
        if denoiser is None:
            return [chain for chain in variants
                    if len(names := cls.names(chain)) == 1 and names[0].startswith('sharpen:')]
        chosen = cls._sharpen_after(variants, denoiser)
        chosen += [chain for chain in variants if chain not in chosen and (
            (names := cls.names(chain)) == (cls.ABERRATION,)
            or (len(names) == 2 and names[1] == denoiser and names[0].startswith('sharpen:')))]
        return chosen

    @classmethod
    def plan(cls, variants: Sequence[Chain]) -> tuple[list[Chain], int | None, int | None]:
        """Ordonne référence, débruitages seuls (GraXpert en tête), puis le reste.

        Rend (plan, index de GraXpert seul, index du dernier débruitage seul).
        Le premier vaut None sans GraXpert seul dans le plan, les deux sans
        aucun débruitage seul : l'ordre est alors conservé.
        """
        alone = [chain for chain in variants if cls.denoiser_alone(chain)]
        if not alone:
            return list(variants), None, None
        alone.sort(key=lambda chain: cls.denoiser_alone(chain) != cls.SHORTCUT_DENOISER)
        first = [chain for chain in variants if not chain]
        ordered = first + alone + [chain for chain in variants
                                   if chain and chain not in alone]
        shortcut = (len(first) if cls.denoiser_alone(alone[0]) == cls.SHORTCUT_DENOISER
                    else None)
        return ordered, shortcut, len(first) + len(alone) - 1

    @staticmethod
    def reorder(remaining: Sequence[Chain], chosen: Sequence[Chain]) -> list[Chain]:
        """Place ``chosen`` en tête des variantes restantes, le reste ensuite."""
        return list(chosen) + [chain for chain in remaining if chain not in chosen]

    @classmethod
    def assess(cls, variant: JSONReport, denoiser: str, args: argparse.Namespace,
               shortcut: bool = True) -> JSONReport:
        """Verdict d'un débruitage seul : score final et, pour le raccourci, seuil.

        Un rejet local ou final, une erreur ou un score absent ou non fini
        donnent un score None et n'atteignent jamais le seuil. Hors raccourci,
        ``minimum_score`` et ``eligible`` valent None.
        """
        threshold = cls.threshold(args)
        value: JSONValue = variant.get('selection_score')
        score = (float(value) if variant.get('status') == 'accepted'
                 and not isinstance(value, bool) and isinstance(value, (int, float))
                 and math.isfinite(value) else None)
        return dict(
            eligible=(score is not None and score >= threshold) if shortcut else None,
            preferred=denoiser, preferred_score=score,
            minimum_score=threshold if shortcut else None,
        )

    @staticmethod
    def best(assessments: Sequence[Mapping[str, JSONValue]]) -> str | None:
        """Débruitage seul accepté de meilleur score strictement positif.

        En cas d'égalité, le premier évalué (GraXpert) est gardé.
        """
        chosen, top = None, 0.0
        for verdict in assessments:
            score = verdict.get('preferred_score')
            if isinstance(score, (int, float)) and not isinstance(score, bool) and score > top:
                chosen, top = verdict.get('preferred'), float(score)
        return chosen if isinstance(chosen, str) else None

    @classmethod
    def describe(cls, early: Mapping[str, JSONValue]) -> str | None:
        """Phrase française décrivant une recherche interrompue, None sinon.

        La sélection est précédée de « raccourci GraXpert non atteint » si
        GraXpert seul a été évalué (``assessments``), de « sans GraXpert seul »
        sinon. Les anciens motifs de raccourci (cosmic_clarity_score_reached)
        sont décrits comme un seuil atteint.
        """
        if not early.get('triggered'):
            return None
        reason = str(early.get('reason') or '')
        denoiser = early.get('preferred_denoiser')
        label = cls.label(denoiser if isinstance(denoiser, str) else cls.SHORTCUT_DENOISER)
        assessments = early.get('assessments')
        shortcut_tried = isinstance(assessments, list) and any(
            isinstance(item, Mapping) and item.get('preferred') == cls.SHORTCUT_DENOISER
            for item in assessments)
        prefix = 'raccourci GraXpert non atteint' if shortcut_tried else 'sans GraXpert seul'
        if reason == 'best_denoiser_selected':
            text = (f'{prefix} ; meilleur débruitage seul : {label}, '
                    'seules ses suites sont évaluées')
        elif reason == 'no_denoiser_accepted':
            text = (f'{prefix}, aucun débruitage seul accepté avec un score positif ; '
                    'seules les nettetés seules sont évaluées')
        else:
            text = f'{label} seul atteint le seuil de score'
        return (f"{text} ; {early.get('evaluated_variant_count')} variantes évaluées sur "
                f"{early.get('planned_variant_count')} ; "
                f"{early.get('skipped_variant_count')} variantes non exécutées. "
                'Le meilleur résultat des variantes non exécutées est inconnu.')
