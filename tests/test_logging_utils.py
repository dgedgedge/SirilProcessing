"""Chronométrage monotone sans attente, cumuls et propagation des exceptions."""

import logging

import pytest

from lib.logging_utils import (
    StepTimeline, format_duration, log_duration, log_section, track_steps,
)


def test_duration_accumulates_and_logs_each_call(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    """Deux appels ajoutent leurs durées réelles, sans remettre le compteur à zéro."""
    ticks = iter([10.0, 10.25, 20.0, 21.5])
    monkeypatch.setattr('lib.logging_utils.perf_counter', lambda: next(ticks))
    caplog.set_level(logging.INFO)
    durations: dict[str, float] = {}
    with log_duration('Siril', durations, 'siril_seconds'):
        pass
    with log_duration('Siril', durations, 'siril_seconds'):
        pass
    assert durations == {'siril_seconds': 1.75}
    assert 'Durée — Siril : 0.250 s' in caplog.text
    assert 'Durée — Siril : 1.500 s' in caplog.text


@pytest.mark.parametrize('error', [RuntimeError('failure'), KeyboardInterrupt()])
def test_duration_survives_failure_or_interruption(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
    error: BaseException,
) -> None:
    """Le temps déjà passé est conservé et l'exception originale est propagée."""
    ticks = iter([5.0, 7.5])
    monkeypatch.setattr('lib.logging_utils.perf_counter', lambda: next(ticks))
    caplog.set_level(logging.INFO)
    durations: dict[str, float] = {}
    with pytest.raises(type(error)) as raised:
        with log_duration('Moteur', durations, 'processing_seconds'):
            raise error
    assert raised.value is error
    assert durations == {'processing_seconds': 2.5}
    assert '2.500 s (interrompu ou en échec)' in caplog.text


def fake_clock(monkeypatch: pytest.MonkeyPatch, *ticks: float) -> None:
    """Remplace l'horloge du module par une suite d'instants déterministes."""
    values = iter(ticks)
    monkeypatch.setattr('lib.logging_utils.perf_counter', lambda: next(values))


def test_main_steps_include_subsections_and_sum_to_total() -> None:
    """Une étape principale couvre ses sous-étapes ; la somme égale le total."""
    ticks = iter([0., 3., 10., 14., 30.])
    timeline = StepTimeline(lambda: next(ticks))
    timeline.start('Stacking', '=')
    timeline.start('Restauration', '=')
    timeline.start('Chaîne 1', '-')
    timeline.start('Rendu', '=')
    rows = timeline.rows(40.)
    assert [(row['title'], row['level'], row['seconds']) for row in rows] == [
        ('Préparation (avant la première étape)', 0, 3.),
        ('Stacking', 0, 7.), ('Restauration', 0, 20.), ('Chaîne 1', 1, 16.),
        ('Rendu', 0, 10.),
    ]
    assert sum(row['seconds'] for row in rows if row['level'] == 0) == 40.


def test_subsection_ends_at_next_subsection() -> None:
    """Deux sous-étapes consécutives ne se recouvrent pas."""
    ticks = iter([0., 0., 2., 5.])
    timeline = StepTimeline(lambda: next(ticks))
    timeline.start('Restauration', '=')
    timeline.start('A', '-')
    timeline.start('B', '-')
    assert [row['seconds'] for row in timeline.rows(9.)] == [9., 3., 4.]


def test_empty_timeline_reports_only_preparation() -> None:
    """Sans étape annoncée, toute la durée reste visible comme préparation."""
    timeline = StepTimeline(lambda: 1.)
    assert timeline.rows(4.) == [dict(title='Préparation (avant la première étape)',
                                      level=0, seconds=3.)]


@pytest.mark.parametrize(('seconds', 'text'), [
    (0., '0:00:00'), (59.6, '0:01:00'), (3725.4, '1:02:05'), (-1., '0:00:00'),
])
def test_format_duration(seconds: float, text: str) -> None:
    """Les durées sont arrondies à la seconde et jamais négatives."""
    assert format_duration(seconds) == text


def test_track_steps_logs_summary_of_sections(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    """Les bandeaux log_section du bloc apparaissent dans le bilan final."""
    fake_clock(monkeypatch, 0., 1., 61., 3661.)
    caplog.set_level(logging.INFO)
    with track_steps():
        log_section('Calibration')
        log_section('Rendu final')
    assert 'BILAN DES DURÉES DE CALCUL' in caplog.text
    assert '0:01:00   1.6 %  Calibration' in caplog.text
    assert '1:00:00  98.3 %  Rendu final' in caplog.text
    assert 'Durée totale : 1:01:01' in caplog.text
    assert 'interrompu' not in caplog.text


def test_track_steps_reports_failure_and_propagates(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    """Un échec écrit quand même le bilan et conserve l'exception d'origine."""
    fake_clock(monkeypatch, 0., 2., 5.)
    caplog.set_level(logging.INFO)
    error = RuntimeError('panne')
    with pytest.raises(RuntimeError) as raised:
        with track_steps():
            log_section('AutoGHS')
            raise error
    assert raised.value is error
    assert '0:00:03  60.0 %  AutoGHS' in caplog.text
    assert 'Durée totale : 0:00:05 (traitement interrompu ou en échec)' in caplog.text


def test_sections_outside_tracking_are_not_recorded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Hors suivi, log_section n'enregistre rien ; les suivis imbriqués sont distincts."""
    fake_clock(monkeypatch, 0., 1., 2., 3., 4., 5., 6.)
    log_section('Avant')
    with track_steps() as outer:
        log_section('Externe')
        with track_steps() as inner:
            log_section('Interne')
    assert [step[0] for step in outer.steps] == ['Externe', 'Interne']
    assert [step[0] for step in inner.steps] == ['Interne']
