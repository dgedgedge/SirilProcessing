"""Session Siril persistante (PersistentSirilRunner) : réutilisation, reprise et journaux."""
from __future__ import annotations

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
        self.api = SimpleNamespace(cmd=self.cmd)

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
        self.closed, self.exit_code = abort, self.code if self.code is not None else 0


class FakeSiril(Siril):
    """Configuration Siril simulée : sessions FakeSession, sessions propres comptées."""

    def __init__(self) -> None:  # pas de validation de Siril réel
        self.calls, self.sessions, self.direct = [], [], []
        self.crash = self.fail = 0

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
    assert 'findstar' in (tmp_path / 'first.log').read_text()


def test_register_and_initfile_use_a_fresh_session(tmp_path: Path) -> None:
    """register (audit d'alignement) et un fichier de préférences gardent une session propre."""
    siril = FakeSiril()
    runner = PersistentSirilRunner(siril, 'session')
    assert runner.run_commands([command('register', 'seq')], tmp_path, 'align')
    assert runner.run_commands(batch('a'), tmp_path, 'prefs', initfile=tmp_path / 'p.ini')
    assert siril.direct == ['align', 'prefs'] and runner.launches == 0
