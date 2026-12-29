"""Session Siril persistante (PersistentSirilRunner) : réutilisation, reprise et journaux."""
from __future__ import annotations

import logging
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from lib.siril import PersistentSirilRunner, Siril
from lib.siril_api import command


class FakeSession:
    """Session simulée : journal partagé, processus qui peut s'arrêter, appels enregistrés."""

    def __init__(self, owner: FakeSiril, directory: Path, name: str) -> None:
        self.owner, self.log_path = owner, directory / f'{name}.log'
        self.process = SimpleNamespace(poll=lambda: self.code)
        self.code, self.exit_code, self.closed = None, None, None
        self.api = SimpleNamespace(cmd=self.cmd, log=self.log)

    def write(self, text: str) -> None:
        with self.log_path.open('ab') as stream:
            stream.write(text.encode())

    def log(self, message: str) -> None:
        """Comme sirilpy : « log: message » ; sortie retardée ou marqueur perdu au besoin."""
        late, lost = self.owner.late, self.owner.lost
        self.owner.marker = message
        if lost == 'crash':   # Siril s'arrête sans écrire le marqueur
            self.code = -9
        if lost:
            return
        if late:   # tampon de Siril : la fin du lot et le marqueur arrivent plus tard
            threading.Timer(.05, self.write, [f'{late}\nlog: {message}\n']).start()
        else:
            self.write(f'log: {message}\n')

    def __enter__(self) -> FakeSession:
        self.log_path.write_bytes(b'banner\n')
        return self

    def cmd(self, name: str, *arguments: object) -> None:
        """Écrit la commande au journal ; peut simuler un arrêt ou une erreur de Siril."""
        self.owner.calls.append((id(self), name, *map(str, arguments)))
        with self.log_path.open('ab') as stream:
            stream.write(f'{name} {" ".join(map(str, arguments))}\n'.encode())
        if name == 'findstar' and self.owner.crash:
            self.owner.crash -= 1
            self.code = -9
            raise RuntimeError('Session Siril non connectée')
        if name == 'findstar' and self.owner.fail:
            raise RuntimeError('Sirilpy cmd : erreur')

    def close(self, *, abort: bool = False) -> None:
        self.write('sortie vidée à la fermeture\n')
        if self.owner.lost == 'flush' and self.owner.marker:   # marqueur resté dans le tampon
            self.write(f'log: {self.owner.marker}\nfin de session\n')
        self.closed, self.exit_code = abort, self.code if self.code is not None else 0


class FakeSiril(Siril):
    """Configuration Siril simulée : sessions FakeSession, sessions propres comptées."""

    def __init__(self) -> None:  # pas de validation de Siril réel
        self.calls, self.sessions, self.direct = [], [], []
        self.crash = self.fail = 0
        self.late, self.lost, self.marker = '', False, ''

    def session(self, working_dir: Path | str, name: str = 'siril-api', *, initfile=None) -> FakeSession:
        self.sessions.append(FakeSession(self, Path(working_dir), name))
        return self.sessions[-1]

    def run_commands(self, commands, working_dir, name=None, *, initfile=None) -> bool:
        self.direct.append(name)
        return True


def batch(image: str) -> list:
    """Lot de détection comme SirilStarDetectionProcessor."""
    return [command('cd', '.'), command('set32bits'), command('load', image),
            command('setfindstar', 'reset'), command('findstar', '-layer=1', f'-out={image}.tsv'),
            command('close')]


def test_batches_share_one_session_and_keep_plans_and_logs(tmp_path: Path) -> None:
    """Deux lots : un seul lancement, réglages renvoyés à chaque lot, plan et journal propres."""
    siril = FakeSiril()
    runner = PersistentSirilRunner(siril, 'session')
    assert runner.run_commands(batch('a'), tmp_path, 'first')
    assert runner.run_commands(batch('b'), tmp_path, 'second')
    assert runner.launches == 1 and len(siril.sessions) == 1
    names = [call[1] for call in siril.calls]
    assert names.count('setcpu') == 2 and names.count('setext') == 2 and names.count('cd') == 4
    assert (tmp_path / 'first.commands.json').is_file() and (tmp_path / 'second.commands.json').is_file()
    first, second = (tmp_path / 'first.log').read_text(), (tmp_path / 'second.log').read_text()
    assert 'load a' in first and 'load b' not in first and 'load b' in second and 'banner' not in second
    assert 'siril-batch-end' not in first + second    # le marqueur borne le journal sans y figurer
    runner.close()
    assert siril.sessions[0].closed is False and runner.session is None
    runner.close()                      # sans session : rien à faire


def test_stopped_siril_is_replayed_once_in_a_new_session(tmp_path: Path) -> None:
    """Siril arrêté pendant un lot : session abandonnée, lot rejoué une fois ; second arrêt fatal."""
    siril = FakeSiril()
    siril.crash = 1
    runner = PersistentSirilRunner(siril, 'session')
    assert runner.run_commands(batch('a'), tmp_path, 'first')
    assert runner.launches == 2 and siril.sessions[0].closed is True
    assert [call[1] for call in siril.calls].count('findstar') == 2
    siril.crash = 2
    with pytest.raises(RuntimeError, match='Échec des appels sirilpy'):
        runner.run_commands(batch('b'), tmp_path, 'second')
    assert runner.session is None and runner.launches == 3   # session réutilisée, puis une neuve


def test_command_error_closes_session_without_replay(tmp_path: Path) -> None:
    """Erreur d'une commande, Siril vivant : session fermée, erreur remontée sans rejouer."""
    siril = FakeSiril()
    siril.fail = 1
    runner = PersistentSirilRunner(siril, 'session')
    with pytest.raises(RuntimeError, match='first.log'):
        runner.run_commands(batch('a'), tmp_path, 'first')
    assert runner.launches == 1 and runner.session is None and siril.sessions[0].closed is True
    log = (tmp_path / 'first.log').read_text()
    assert 'findstar' in log and 'sortie vidée à la fermeture' in log   # copie après la fermeture


def test_register_and_initfile_use_a_fresh_session(tmp_path: Path) -> None:
    """register (audit d'alignement) et un fichier de préférences gardent une session propre."""
    siril = FakeSiril()
    runner = PersistentSirilRunner(siril, 'session')
    assert runner.run_commands([command('register', 'seq')], tmp_path, 'align')
    assert runner.run_commands(batch('a'), tmp_path, 'prefs', initfile=tmp_path / 'p.ini')
    assert siril.direct == ['align', 'prefs'] and runner.launches == 0


def test_late_batch_output_stays_in_its_own_log(tmp_path: Path) -> None:
    """Sortie gardée en tampon par Siril : attendue jusqu'au marqueur, jamais versée au lot suivant."""
    siril = FakeSiril()
    siril.late = 'fin tardive du lot a'
    runner = PersistentSirilRunner(siril, 'session')
    assert runner.run_commands(batch('a'), tmp_path, 'first')
    siril.late = ''
    assert runner.run_commands(batch('b'), tmp_path, 'second')
    first, second = (tmp_path / 'first.log').read_text(), (tmp_path / 'second.log').read_text()
    assert 'fin tardive du lot a' in first and 'siril-batch-end' not in first
    assert 'fin tardive du lot a' not in second and 'load b' in second


def test_missing_marker_copies_the_log_and_warns(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                 caplog: pytest.LogCaptureFixture) -> None:
    """Marqueur jamais écrit : après le délai, session fermée, journal copié en entier, avertissement."""
    siril = FakeSiril()
    siril.lost = True
    monkeypatch.setattr(PersistentSirilRunner, 'LOG_MARKER_TIMEOUT_SECONDS', .05)
    runner = PersistentSirilRunner(siril, 'session')
    with caplog.at_level(logging.WARNING):
        assert runner.run_commands(batch('a'), tmp_path, 'first')
    first = (tmp_path / 'first.log').read_text()
    assert 'load a' in first and 'sortie vidée à la fermeture' in first
    assert 'Fin du lot absente' in caplog.text
    assert runner.session is None and siril.sessions[0].closed is False
    siril.lost = False
    assert runner.run_commands(batch('b'), tmp_path, 'second')   # session neuve, sans la fin du lot a
    assert runner.launches == 2 and 'load a' not in (tmp_path / 'second.log').read_text()


def test_siril_stopping_while_waiting_ends_the_wait(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                    caplog: pytest.LogCaptureFixture) -> None:
    """Siril arrêté avant d'écrire le marqueur : attente interrompue sans épuiser le délai."""
    import time
    siril = FakeSiril()
    siril.lost = 'crash'
    monkeypatch.setattr(PersistentSirilRunner, 'LOG_MARKER_TIMEOUT_SECONDS', 30.)
    runner = PersistentSirilRunner(siril, 'session')
    begin = time.monotonic()
    with caplog.at_level(logging.WARNING):
        assert runner.run_commands(batch('a'), tmp_path, 'first')
    assert time.monotonic() - begin < 5
    assert 'Fin du lot absente' in caplog.text and runner.session is None
    assert 'load a' in (tmp_path / 'first.log').read_text()


def test_marker_flushed_at_close_is_still_cut(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Marqueur vidé seulement à la fermeture : la sortie du lot est gardée, sa ligne retirée."""
    siril = FakeSiril()
    siril.lost = 'flush'
    monkeypatch.setattr(PersistentSirilRunner, 'LOG_MARKER_TIMEOUT_SECONDS', .05)
    runner = PersistentSirilRunner(siril, 'session')
    assert runner.run_commands(batch('a'), tmp_path, 'first')
    first = (tmp_path / 'first.log').read_text()
    assert 'load a' in first and 'sortie vidée à la fermeture' in first
    assert 'siril-batch-end' not in first and 'fin de session' not in first
