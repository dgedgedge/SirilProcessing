"""Tests de la réservation GPU : ordre des verrous, préemption et libération.

Aucun GPU ni serveur réel : le serveur d'état est un HTTP local simulé.
"""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import nullcontext
from http.server import BaseHTTPRequestHandler, HTTPServer
import importlib.util
import json
import logging
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from types import ModuleType, SimpleNamespace

import pytest

from lib import gpu_lease
from lib.gpu_lease import GpuLease, inference_slot, priority_active, server_sleeping

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def enabled(monkeypatch: pytest.MonkeyPatch) -> None:
    """Réactive la réservation, désactivée pour le reste de la suite."""
    monkeypatch.delenv(gpu_lease.DISABLE_ENV, raising=False)


class State:
    """État réglable du faux serveur."""

    body: object = {"is_sleeping": True}


@pytest.fixture
def server() -> Iterator[tuple[State, str]]:
    """Faux ``/props`` local."""
    state = State()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            data = json.dumps(state.body).encode()
            self.send_response(200)
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args: object) -> None:
            pass

    httpd = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield state, f"http://127.0.0.1:{httpd.server_port}/props"
    httpd.shutdown()
    httpd.server_close()


def test_priority_blocks_inference_and_is_shared(tmp_path: Path) -> None:
    """Deux traitements coexistent ; l'inférence renonce tant qu'il en reste un."""
    with GpuLease(directory=tmp_path) as first:
        with GpuLease(directory=tmp_path):
            assert priority_active(tmp_path)
        assert first.held and priority_active(tmp_path)
        with inference_slot(tmp_path, "http://127.0.0.1:1/props", wait=0) as granted:
            assert not granted
    assert not priority_active(tmp_path) and not first.held
    with inference_slot(tmp_path, "http://127.0.0.1:1/props", wait=0) as granted:
        assert granted


def test_single_inference(tmp_path: Path) -> None:
    """Une seule inférence à la fois ; la seconde abandonne après son attente."""
    with inference_slot(tmp_path, "http://127.0.0.1:1/p", wait=0) as first:
        start = time.monotonic()
        with inference_slot(tmp_path, "http://127.0.0.1:1/p", wait=0.3) as second:
            assert first and not second
        assert 0.25 < time.monotonic() - start < 2


def test_queued_inference_gives_up_when_treatment_arrives(tmp_path: Path) -> None:
    """Une inférence en attente ne démarre pas après l'arrivée d'un traitement."""
    with inference_slot(tmp_path, "http://127.0.0.1:1/p", wait=0):
        lease = GpuLease(directory=tmp_path, timeout=0)
        with lease, inference_slot(tmp_path, "x", wait=30) as granted:
            assert not granted


def test_treatment_waits_for_running_inference(tmp_path: Path) -> None:
    """Le traitement n'entre qu'après l'abandon de l'inférence, qui voit sa priorité."""
    events: list[str] = []
    started = threading.Event()

    def infer() -> None:
        with inference_slot(tmp_path, "http://127.0.0.1:1/p", wait=0) as granted:
            assert granted
            started.set()
            while not priority_active(tmp_path):
                time.sleep(0.01)
            events.append("préemptée")

    thread = threading.Thread(target=infer)
    thread.start()
    started.wait(5)
    with GpuLease(directory=tmp_path, timeout=5):
        events.append("traitement")
    thread.join(5)
    assert events == ["préemptée", "traitement"]


def test_release_is_awaited(tmp_path: Path, server: tuple[State, str]) -> None:
    """Le traitement attend l'endormissement effectif du serveur."""
    state, url = server
    state.body = {"is_sleeping": False}
    with inference_slot(tmp_path, url, wait=0):
        pass
    threading.Timer(0.8, lambda: setattr(state, "body", {"is_sleeping": True})).start()
    start = time.monotonic()
    with GpuLease(directory=tmp_path, timeout=10):
        assert 0.6 < time.monotonic() - start < 5


def test_timeout_lets_treatment_continue(
        tmp_path: Path, server: tuple[State, str], caplog: pytest.LogCaptureFixture) -> None:
    """Un serveur tenu éveillé par un tiers ne bloque pas le traitement."""
    state, url = server
    state.body = {"is_sleeping": False}
    with inference_slot(tmp_path, url, wait=0):
        pass
    with caplog.at_level(logging.WARNING), GpuLease(directory=tmp_path, timeout=0.2) as lease:
        assert lease.held
    assert "non libéré" in caplog.text


@pytest.mark.parametrize(("body", "expected"), [
    ({"is_sleeping": True}, True), ({"is_sleeping": False}, False),
    ({}, None), ([], None), ({"is_sleeping": "oui"}, None)])
def test_server_states(server: tuple[State, str], body: object, expected: bool | None) -> None:
    """Un état absent ou mal formé reste inconnu."""
    state, url = server
    state.body = body
    assert server_sleeping(url) is expected


def test_server_address_is_local_only() -> None:
    """Serveur arrêté : libéré. Adresse distante ou non HTTP : jamais interrogée."""
    assert server_sleeping("http://127.0.0.1:9/props") is True
    for url in ("http://example.org/props", "file:///etc/passwd", "https://127.0.0.1/p"):
        assert server_sleeping(url) is None


def test_killed_process_frees_priority(tmp_path: Path) -> None:
    """Un traitement tué ne laisse pas de verrou."""
    code = ("import sys,time;from pathlib import Path;from lib.gpu_lease import GpuLease\n"
            "with GpuLease(directory=Path(sys.argv[1])): print('ok',flush=True);time.sleep(60)")
    with subprocess.Popen([sys.executable, "-c", code, str(tmp_path)], cwd=ROOT,
                          stdout=subprocess.PIPE, text=True) as process:
        assert process.stdout is not None and process.stdout.readline().strip() == "ok"
        assert priority_active(tmp_path)
        process.kill()
    assert not priority_active(tmp_path)


def test_child_does_not_inherit_lock(tmp_path: Path) -> None:
    """Un enfant survivant ne prolonge pas la réservation du parent."""
    with GpuLease(directory=tmp_path):
        child = subprocess.Popen([sys.executable, "-c", "import time;time.sleep(30)"],
                                 close_fds=False)
    try:
        assert not priority_active(tmp_path)
    finally:
        child.kill()
        child.wait()


def test_disabled_and_unavailable(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """CPU, variable d'environnement, répertoire absent ou illisible : traitement normal."""
    with GpuLease(enabled=False, directory=tmp_path) as lease:
        assert not lease.held
    monkeypatch.setenv(gpu_lease.DISABLE_ENV, "0")
    with GpuLease(directory=tmp_path) as lease:
        assert not lease.held
    monkeypatch.delenv(gpu_lease.DISABLE_ENV)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "absent"))
    with GpuLease() as lease:
        assert not lease.held
    with caplog.at_level(logging.WARNING), GpuLease(directory=tmp_path / "absent") as lease:
        assert not lease.held
    assert "indisponible" in caplog.text
    with pytest.raises(ValueError):
        GpuLease(timeout=float("nan"))


def test_exception_and_nesting(tmp_path: Path) -> None:
    """L'exception du traitement est propagée et la priorité rendue."""
    lease = GpuLease(directory=tmp_path)
    with pytest.raises(KeyError), lease:
        with pytest.raises(RuntimeError, match="imbriquée"):
            lease.__enter__()
        raise KeyError("x")
    assert not lease.held and not priority_active(tmp_path)


def test_corrupt_release_file(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """Un fichier d'état altéré est signalé, sans bloquer."""
    for text in ("{", "[]", "{}"):
        (tmp_path / "release.json").write_text(text)
        with caplog.at_level(logging.WARNING), GpuLease(directory=tmp_path):
            pass
        assert "illisible" in caplog.text
        caplog.clear()


def test_runtime_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Répertoire privé créé ; lien symbolique refusé."""
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    path = gpu_lease.runtime_dir()
    assert path == tmp_path / "siril-gpu" and os.stat(path).st_mode & 0o077 == 0
    path.rmdir()
    path.symlink_to(tmp_path)
    assert gpu_lease.runtime_dir() is None


def load_script(name: str, monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    """Charge un script de ``bin/`` comme module."""
    path = ROOT / "bin" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"lease_{name}", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def events(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Trace la réservation par les scripts, sans verrou réel."""
    trace: list[str] = []
    monkeypatch.setattr(GpuLease, "__enter__", lambda self: trace.append("enter") or self)
    monkeypatch.setattr(GpuLease, "__exit__", lambda self, *error: trace.append("exit"))
    return trace


@pytest.mark.parametrize("failure", [None, RuntimeError("échec")])
def test_post_process_holds_lease(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, events: list[str],
        failure: RuntimeError | None) -> None:
    """postProcess réserve le GPU pendant le traitement, échec compris."""
    module = load_script("postProcess", monkeypatch)
    source = tmp_path / "source.fits"
    source.write_bytes(b"source")

    def process(self: object, input_path: Path, output_path: Path) -> dict[str, str]:
        """Trace le traitement simulé."""
        events.append("process")
        if failure is not None:
            raise failure
        return {}

    monkeypatch.setattr(module.PostProcessingProcessor, "post_process", process)
    monkeypatch.setattr(module, "PowerGuard", nullcontext)
    monkeypatch.setattr(module, "setup_logging", lambda level: None)
    monkeypatch.setattr(module.CompletionSound, "play", lambda self, args: None)
    monkeypatch.setattr(sys, "argv", ["postProcess.py", str(source), "--config",
                                      str(tmp_path / "settings.json")])
    assert module.main() == (0 if failure is None else 1)
    assert events == ["enter", "process", "exit"]


@pytest.mark.parametrize("dry_run", [False, True])
def test_light_process_holds_lease_except_dry_run(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, events: list[str],
        dry_run: bool) -> None:
    """lightProcess réserve le GPU pour tout le traitement, sauf en simulation."""
    module = load_script("lightProcess", monkeypatch)
    session = tmp_path / "M_33" / "20260913_e180"
    (session / "light").mkdir(parents=True)
    (tmp_path / "dark").mkdir()

    def process(*arguments: object) -> int:
        """Trace le traitement simulé."""
        events.append("process")
        return 0

    monkeypatch.setattr(module, "_process_sessions", process)
    monkeypatch.setattr(module, "PowerGuard", nullcontext)
    monkeypatch.setattr(module, "setup_logging", lambda *args, **kwargs: None)
    monkeypatch.setattr(module.CompletionSound, "play", lambda self, args: None)
    monkeypatch.setattr(sys, "argv", [
        "lightProcess.py", str(session), "--dark-lib", str(tmp_path / "dark"),
        "--output", str(tmp_path / "out"), "--work-dir", str(tmp_path / "work"),
        "--config", str(tmp_path / "settings.json"), *(["--dry-run"] if dry_run else [])])
    assert module.main() == 0
    assert events == (["process"] if dry_run else ["enter", "process", "exit"])


def test_solar_eclipse_holds_lease(
        monkeypatch: pytest.MonkeyPatch, events: list[str]) -> None:
    """solarEclipseGif réserve le GPU et transmet le code de sortie."""
    module = load_script("solarEclipseGif", monkeypatch)
    monkeypatch.setattr(module, "parse_args", lambda: SimpleNamespace(log_level="INFO"))
    monkeypatch.setattr(module, "setup_logging", lambda level: None)
    monkeypatch.setattr(module, "run", lambda args: events.append("process") or 3)
    assert module.main() == 3
    assert events == ["enter", "process", "exit"]
