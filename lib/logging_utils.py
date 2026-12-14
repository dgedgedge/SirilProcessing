"""Configuration commune des logs console et fichiers de traitement."""

import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from time import perf_counter
from pathlib import Path
from typing import Literal, TypedDict


class StepDuration(TypedDict):
    """Ligne du bilan : titre, niveau (0 principal, 1 sous-étape), secondes."""

    title: str
    level: int
    seconds: float


SECTION_WIDTH = 60
"""Largeur, en caractères, des bandeaux d'étape du journal."""


class StepTimeline:
    """Chronologie murale des étapes annoncées par :func:`log_section`.

    Une étape principale (séparateur ``=``) dure jusqu'au début de l'étape
    principale suivante, ou jusqu'à la fin du suivi ; elle inclut donc ses
    sous-étapes. Une sous-étape (``-``) dure jusqu'au début de l'étape
    suivante, quel que soit son niveau. Le temps écoulé avant la première
    étape est rapporté comme préparation. Les étapes étant séquentielles,
    la somme des étapes principales et de la préparation égale le total.

    Parameters
    ----------
    clock : Callable[[], float], optional
        Horloge monotone en secondes ; ``time.perf_counter`` si None.

    Examples
    --------
    >>> ticks = iter([0., 2., 5.])
    >>> timeline = StepTimeline(lambda: next(ticks))
    >>> timeline.start('Calibration', '=')
    >>> [round(row['seconds']) for row in timeline.rows(5.)]
    [2, 3]
    """

    def __init__(self, clock: Callable[[], float] | None = None) -> None:
        """Démarre la chronologie à l'instant courant de l'horloge."""
        # Résolution tardive : l'horloge du module reste remplaçable en test.
        self.clock = clock if clock is not None else (lambda: perf_counter())
        self.started = self.clock()
        self.steps: list[tuple[str, str, float]] = []

    def start(self, title: str, separator: str) -> None:
        """Enregistre le début d'une étape ; le séparateur fixe son niveau."""
        self.steps.append((title, separator, self.clock()))

    def rows(self, now: float) -> list[StepDuration]:
        """Retourne la préparation puis chaque étape avec sa durée en secondes.

        Parameters
        ----------
        now : float
            Instant de fin du suivi, dans l'unité de l'horloge.

        Returns
        -------
        list of StepDuration
            ``title``, ``level`` (0 principal, 1 sous-étape) et ``seconds``,
            dans l'ordre chronologique. La préparation est omise si nulle.
        """
        rows: list[StepDuration] = []
        first = self.steps[0][2] if self.steps else now
        if first > self.started or not self.steps:
            rows.append(StepDuration(title='Préparation (avant la première étape)',
                                     level=0, seconds=first - self.started))
        for index, (title, separator, begin) in enumerate(self.steps):
            subsection = separator != '='
            end = next((later for _, level, later in self.steps[index+1:]
                        if subsection or level == '='), now)
            rows.append(StepDuration(title=title, level=int(subsection), seconds=end - begin))
        return rows

    def log_summary(self, interrupted: bool = False) -> None:
        """Journalise en INFO le bilan des durées et le total du traitement.

        Parameters
        ----------
        interrupted : bool, optional
            Signale que la dernière étape s'est terminée par une exception.
        """
        now = self.clock()
        rows = self.rows(now)
        total = now - self.started
        line = '=' * SECTION_WIDTH
        logging.info('%s', line)
        logging.info('BILAN DES DURÉES DE CALCUL')
        logging.info('%s', line)
        for row in rows:
            share = 100. * row['seconds'] / total if total > 0 else 0.
            logging.info('%s%s %5.1f %%  %s', '  ' * row['level'],
                         format_duration(row['seconds']), share, row['title'])
        logging.info('Durée totale : %s%s', format_duration(total),
                     ' (traitement interrompu ou en échec)' if interrupted else '')
        logging.info('%s', line)


# Pile des chronologies actives : log_section est une fonction libre appelée
# par tous les traitements, elle ne peut pas recevoir la chronologie en
# paramètre. Seul track_steps la modifie, avec restauration garantie.
_ACTIVE_TIMELINES: list[StepTimeline] = []


def format_duration(seconds: float) -> str:
    """Formate une durée murale en ``H:MM:SS`` lisible, arrondie à la seconde.

    Examples
    --------
    >>> format_duration(3725.4)
    '1:02:05'
    """
    whole = max(0, round(seconds))
    return f'{whole // 3600}:{whole // 60 % 60:02d}:{whole % 60:02d}'


@contextmanager
def track_steps() -> Iterator[StepTimeline]:
    """Chronomètre les étapes du bloc et journalise leur bilan à la sortie.

    Toutes les étapes annoncées par :func:`log_section` pendant le bloc sont
    chronométrées, y compris dans les modules appelés. Le bilan est écrit
    même si le bloc échoue ou est interrompu ; l'exception est propagée
    intacte. Des suivis imbriqués écrivent chacun leur propre bilan.

    Yields
    ------
    StepTimeline
        Chronologie active, utile pour les tests ou un audit complémentaire.
    """
    timeline = StepTimeline()
    _ACTIVE_TIMELINES.append(timeline)
    failed = True
    try:
        yield timeline
        failed = False
    finally:
        _ACTIVE_TIMELINES.remove(timeline)
        timeline.log_summary(interrupted=failed)


def log_section(title: str, *, separator: Literal["=", "-"] = "=") -> None:
    """Journalise un titre INFO encadré par deux lignes de 60 signes.

    Utilise les handlers existants pour conserver le même bandeau dans la
    console et les fichiers de traitement, sans changer leur configuration.
    Le séparateur = marque les étapes principales ; - marque les sous-étapes.
    Chaque chronologie active de :func:`track_steps` enregistre l'étape.
    """
    for timeline in _ACTIVE_TIMELINES:
        timeline.start(title, separator)
    line = separator * SECTION_WIDTH
    logging.info("%s", line)
    logging.info("%s", title)
    logging.info("%s", line)


@contextmanager
def log_duration(label: str, durations: dict[str, float], key: str) -> Iterator[None]:
    """Mesure le temps écoulé d'une phase, le cumule et le journalise en INFO.

    Parameters
    ----------
    label : str
        Nom lisible du traitement et de la phase dans le journal.
    durations : dict[str, float]
        Audit modifié à la sortie du contexte, y compris en cas d'exception.
    key : str
        Clé du cumul en secondes pour cette phase. Les appels répétés s'ajoutent.

    Notes
    -----
    L'horloge monotone haute résolution mesure une durée murale, incluant les
    attentes des sous-processus et les entrées/sorties. Aucune synchronisation
    GPU supplémentaire n'est imposée. Les exceptions sont propagées intactes.
    Des mesures imbriquées se recouvrent et ne doivent pas être additionnées.
    """
    started = perf_counter()
    failed = True
    try:
        yield
        failed = False
    finally:
        elapsed = perf_counter() - started
        durations[key] = durations.get(key, 0.0) + elapsed
        logging.info(
            "Durée — %s : %.3f s%s", label, elapsed,
            " (interrompu ou en échec)" if failed else "",
        )


def setup_logging(log_level: str) -> None:
    """Configure le système de logging."""
    level = getattr(logging, log_level.upper(), logging.INFO)
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        force=True,
    )


def add_session_file_logging(
    log_file: Path, log_level: str, mode: Literal["w", "a"] = "w",
) -> logging.Handler:
    """Ajoute un fichier de log pour la sous-session courante.

    ``mode="a"`` conserve les exécutions précédentes à la suite du fichier,
    ``"w"`` (défaut) le remplace.
    """
    log_file.parent.mkdir(parents=True, exist_ok=True)
    level = getattr(logging, log_level.upper(), logging.INFO)
    handler = logging.FileHandler(log_file, mode=mode, encoding="utf-8")
    handler.setLevel(level)
    handler.setFormatter(
        logging.Formatter(
            "%(asctime)s [%(levelname)s] %(name)s: %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
    )
    logging.getLogger().addHandler(handler)
    return handler


def remove_session_file_logging(handler: logging.Handler) -> None:
    """Retire et ferme un handler de log de sous-session."""
    logging.getLogger().removeHandler(handler)
    handler.close()
