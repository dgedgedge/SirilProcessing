"""Tests de la délégation : moteurs, garde-fous, préemption, contrôles et bilan.

Le moteur est un faux serveur local ; aucun GPU, LLM ou tableau réel n'est utilisé.
"""
from __future__ import annotations

from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import shutil
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / ".agents"))

from agentboard import bench, cli, codex, engine, mcp, review_codex  # noqa: E402
from agentboard.delegate import (Context, Delegation, Request, Result, check, edit, extract,  # noqa: E402
                                 facts, report)
from agentboard.doccheck import section_span  # noqa: E402
from agentboard.repo import Repo  # noqa: E402
from agentboard.store import MAX_BODY, Board, BoardError  # noqa: E402
from lib import gpu_lease  # noqa: E402

ANSWER = {"answer": "dix", "evidence": [{"file": "lib/core.py", "quote": "LIMIT = 10"}]}


class Fake:
    """Réponses programmées et requêtes reçues par le faux moteur."""

    def __init__(self) -> None:
        self.replies: list[Any] = []
        self.requests: list[dict] = []
        self.delay = 0.0
        self.closed = threading.Event()


@pytest.fixture
def fake() -> Iterator[Fake]:
    """Faux serveur compatible OpenAI, en flux."""
    state = Fake()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"is_sleeping": true}')

        def do_POST(self) -> None:
            state.requests.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            reply = state.replies.pop(0) if state.replies else ANSWER
            if reply == "arrêt":  # ferme sans répondre, comme un serveur qui s'arrête
                self.connection.shutdown(socket.SHUT_RDWR)
                self.close_connection = True
                return
            if reply == "interrompu":
                self.send_response(200)
                self.end_headers()
                self._send({"choices": [{"delta": {"content": "{"}}]})
                return
            if isinstance(reply, int):
                self.send_response(reply)
                self.end_headers()
                self.wfile.write(b"refus")
                return
            text = reply if isinstance(reply, str) else json.dumps(reply)
            self.send_response(200)
            self.end_headers()
            try:
                end = time.monotonic() + state.delay
                while time.monotonic() < end:
                    self._send({"choices": [{"delta": {"content": ""}}]})
                    time.sleep(0.05)
                self._send({"model": "faux", "choices": [{"delta": {"content": text}}]})
                self._send({"choices": [{"delta": {}, "finish_reason": "stop"}],
                            "timings": {"prompt_per_second": 900.0, "predicted_per_second": 60.0},
                            "usage": {"prompt_tokens": 100, "completion_tokens": 20}})
                self.wfile.write(b"data: [DONE]\n\n")
            except OSError:
                state.closed.set()

        def _send(self, value: dict) -> None:
            self.wfile.write(f"data: {json.dumps(value)}\n\n".encode())
            self.wfile.flush()

        def log_message(self, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    state.port = server.server_port  # type: ignore[attr-defined]
    yield state
    server.shutdown()
    server.server_close()


@pytest.fixture(autouse=True)
def isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Isole données, configuration et verrous ; ignore le vrai GPU."""
    for name in ("CLAUDECODE", "BOARD_ACTOR"):
        monkeypatch.delenv(name, raising=False)
    (tmp_path / "run").mkdir()
    monkeypatch.setenv("AGENT_BOARD_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("AGENT_BOARD_ENGINE", str(tmp_path / "engine.toml"))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
    monkeypatch.delenv(gpu_lease.DISABLE_ENV, raising=False)
    monkeypatch.setattr(engine, "foreign_compute", lambda ignore: [])


@pytest.fixture
def configured(fake: Fake, tmp_path: Path) -> Fake:
    """Moteur local configuré."""
    (tmp_path / "engine.toml").write_text(
        f'base_url = "http://127.0.0.1:{fake.port}/v1"\nmodel = "faux"\nqueue_seconds = 0.2\n'  # type: ignore[attr-defined]
        "[extra.chat_template_kwargs]\nenable_thinking = false\n")
    return fake


@pytest.fixture
def repo(tmp_path: Path) -> Repo:
    """Dépôt minimal portant la vraie politique."""
    root = tmp_path / "depot"
    for name in ("roles", "rules"):
        shutil.copytree(ROOT / ".agents" / name, root / ".agents" / name)
    shutil.copy(ROOT / ".agents/delegation.toml", root / ".agents/delegation.toml")
    files = {"lib/core.py": "LIMIT = 10\n\n\ndef double(x):\n    return 2 * x\n",
             ".agents/eval/cases.toml": (ROOT / ".agents/eval/cases.toml").read_text(),
             "lib/gpu_lease.py": (ROOT / "lib/gpu_lease.py").read_text(),
             "docs/scripts/a/README.md": "# A\n\n## B\n\nTexte.\n\n### C\n\nSous.\n\n## D\n\nFin.\n",
             ".gitignore": "secret.env\n"}
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)
    for args in (("init", "-q", "-b", "main"), ("add", "-A"), (
            "-c", "user.name=t", "-c", "user.email=t@example.org", "commit", "-qm", "Init")):
        subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)
    return Repo(root)


@pytest.fixture
def delegation(repo: Repo, tmp_path: Path) -> Delegation:
    """Délégation d'un acteur assistant."""
    return Delegation(repo, Board(tmp_path / "data", "claude/main", branch="main"))


def approve(delegation: Delegation, task: str) -> None:
    """Simule une évaluation réussie."""
    config = engine.load()
    assert config is not None
    delegation.board.record(f"eval:{task}:{config.model}",
                            delegation.fingerprint(task, config), 0, 1.0, "ok")


def ask(delegation: Delegation, **options: Any) -> Any:
    """Délègue une analyse."""
    return delegation.run(Request("analysis", ("lib/core.py",), text="Limite ?"), **options)


def test_unconfigured_or_disabled_engine_is_optional(
        delegation: Delegation, tmp_path: Path) -> None:
    """Sans moteur local, la tâche revient à l'assistant avec son rôle."""
    result = delegation.run(Request("code-prereview", ("lib/core.py",)))
    assert result.status == "remote" and "code-reviewer" in result.text
    (tmp_path / "engine.toml").write_text("enabled = false\n")
    assert "non configuré" in ask(delegation).text


@pytest.mark.parametrize("text", [
    'base_url = "http://example.org:80/v1"\nmodel = "x"', 'base_url = "https://127.0.0.1:1/v1"\nmodel="x"',
    'model = "x"', "pas du toml", 'base_url = "http://127.0.0.1:1/v1"\nmodel = "x"\nmax_seconds = -1'])
def test_invalid_engine_falls_back(delegation: Delegation, tmp_path: Path, text: str) -> None:
    """Configuration invalide ou adresse distante : jamais utilisée, jamais bloquante."""
    (tmp_path / "engine.toml").write_text(text)
    assert ask(delegation).status == "remote"
    with pytest.raises(engine.EngineError):
        engine.load()


def test_evaluation_is_required_per_model_and_task_version(
        delegation: Delegation, configured: Fake, tmp_path: Path) -> None:
    """Tâche non évaluée, consigne modifiée ou modèle changé : retour au distant."""
    assert "non validée" in ask(delegation).text and not configured.requests
    approve(delegation, "analysis")
    assert ask(delegation).status == "ok"
    delegation.tasks["analysis"]["instructions"] += " autre"
    assert ask(delegation).status == "remote"
    approve(delegation, "analysis")
    path = tmp_path / "engine.toml"
    path.write_text(path.read_text().replace('"faux"', '"nouveau"'))
    assert ask(delegation).status == "remote"


def test_local_run_is_audited(delegation: Delegation, configured: Fake) -> None:
    """Requête sans thinking, schéma imposé, pièces et mesures conservées."""
    approve(delegation, "analysis")
    result = ask(delegation)
    body = configured.requests[0]
    assert body["chat_template_kwargs"] == {"enable_thinking": False}
    assert body["response_format"]["json_schema"]["schema"]["required"] == ["answer", "evidence"]
    assert "LIMIT = 10" in body["messages"][1]["content"]
    row = delegation.board.run(result.run)
    assert (row["engine"], row["model"], row["status"], row["attempts"]) == ("local", "faux", "ok", 1)
    assert (row["prompt_tokens"], row["output_tokens"], row["prompt_tps"]) == (100, 20, 900.0)
    assert json.loads(row["files"]) == {"lib/core.py": delegation.repo.digest("lib/core.py")}
    assert row["returned_chars"] == len(result.text)
    folder = delegation.board.path.parent / "runs" / str(result.run)
    assert "LIMIT" in (folder / "prompt.txt").read_text() and folder.stat().st_mode & 0o077 == 0
    assert delegation.output(result.run) == ANSWER


def test_invalid_output_is_corrected_once_then_handed_over(
        delegation: Delegation, configured: Fake) -> None:
    """Une correction au plus ; l'échec compte contre la tâche."""
    approve(delegation, "analysis")
    configured.replies = ["{cassé", ANSWER]
    assert ask(delegation).status == "ok" and len(configured.requests) == 2
    assert "Corrige" in configured.requests[1]["messages"][-1]["content"]
    invented = {"answer": "x", "evidence": [{"file": "lib/core.py", "quote": "INVENTÉ = 1"}]}
    configured.replies = [invented, invented]
    result = ask(delegation)
    assert result.status == "invalid" and "distant" in result.text
    assert len(configured.requests) == 4
    with pytest.raises(BoardError):
        delegation.apply(result.run)


def test_inefficient_task_stops_being_delegated(
        delegation: Delegation, configured: Fake) -> None:
    """Moins de la moitié de productions utiles : retour au distant."""
    approve(delegation, "analysis")
    for outcome in ("accepted", "rejected", "rejected", "rejected"):
        delegation.board.outcome(ask(delegation).run, outcome, "motif")
    result = ask(delegation)
    assert result.status == "remote" and "inefficace (1 utiles sur 4)" in result.text


def test_outcome_rules(delegation: Delegation, configured: Fake) -> None:
    """Une seule issue, motif exigé sauf acceptation, productions locales seulement."""
    approve(delegation, "analysis")
    run, board = ask(delegation).run, delegation.board
    for outcome in ("edited", "rejected", "autre"):
        with pytest.raises(BoardError):
            board.outcome(run, outcome, "")
    board.outcome(run, "accepted", "")
    with pytest.raises(BoardError, match="déjà"):
        board.outcome(run, "rejected", "x")
    with pytest.raises(BoardError, match="déléguée"):
        board.outcome(delegation.run(Request("handoff")).run, "accepted", "")
    with pytest.raises(BoardError):
        board.outcome(99, "accepted", "")


def test_local_engine_cannot_review(delegation: Delegation, tmp_path: Path) -> None:
    """Le moteur local ne peut pas approuver une relecture."""
    item = delegation.board.add("review", "r", category="code", paths=["a"], hashes={"a": "1"})
    with pytest.raises(BoardError, match="verdict"):
        Board(tmp_path / "data", "local/code-reviewer").verdict(item, True, "ok", {"a": "1"})


def test_treatment_preempts_inference(delegation: Delegation, configured: Fake) -> None:
    """Un traitement interrompt la requête en cours et la connexion est fermée."""
    approve(delegation, "analysis")
    configured.delay = 20
    directory = gpu_lease.runtime_dir()
    assert directory is not None
    results: list[Any] = []
    thread = threading.Thread(target=lambda: results.append(ask(delegation)))
    start = time.monotonic()
    thread.start()
    while not configured.requests and time.monotonic() - start < 5:
        time.sleep(0.02)
    with gpu_lease.GpuLease(timeout=10) as lease:
        assert lease.held and time.monotonic() - start < 6
        with gpu_lease.inference_slot(directory, "x", 0) as granted:
            assert not granted
        thread.join(5)
        assert results[0].status == "remote" and "prioritaire" in results[0].text
    assert configured.closed.wait(5)


def test_busy_gpu_defers_then_resumes(
        delegation: Delegation, configured: Fake, monkeypatch: pytest.MonkeyPatch) -> None:
    """GPU réservé : relecture différée, rien n'est envoyé ; reprise ensuite."""
    delegation.tasks["code-prereview"]["on_busy"] = "defer"  # la politique rend la main
    approve(delegation, "code-prereview")
    request = Request("code-prereview", ("lib/core.py",))
    with gpu_lease.GpuLease():
        assert delegation.run(request).status == "deferred"
        assert "différé" in delegation.pending()[0]
    assert not configured.requests
    monkeypatch.setattr(engine, "foreign_compute", lambda ignore: ["python (1)"])
    assert "python (1)" in delegation.run(request).text
    monkeypatch.setattr(engine, "foreign_compute", lambda ignore: [])
    assert "board pending" in cli.views.resume(delegation.board)
    configured.replies = [{"findings": []}] * 2
    texts = delegation.pending()
    assert len(texts) == 2 and all("aucun constat" in t for t in texts)
    assert delegation.pending() == []
    assert {r["status"] for r in delegation.board.runs(task="code-prereview")} == {"ok", "resumed"}


def test_second_inference_does_not_queue_forever(
        delegation: Delegation, configured: Fake) -> None:
    """Place d'inférence prise : retour au distant après l'attente configurée."""
    approve(delegation, "analysis")
    directory = gpu_lease.runtime_dir()
    assert directory is not None
    with gpu_lease.inference_slot(directory, "x", 0):
        assert ask(delegation).status == "remote"
    assert not configured.requests


def test_pending_survives_a_vanished_base(delegation: Delegation, configured: Fake) -> None:
    """Une base devenue invalide clôt la délégation différée, sans arrêter la reprise."""
    approve(delegation, "commit-message")
    request = Request("commit-message", base="disparue")
    run = delegation._record(request, delegation.spec("commit-message"), "deferred", "local",
                             text="différé").run
    assert "abandonné" in delegation.pending()[0]
    assert delegation.board.run(run)["status"] == "error"
    assert not configured.requests


def test_unusable_locks_fall_back(
        delegation: Delegation, configured: Fake, monkeypatch: pytest.MonkeyPatch) -> None:
    """Un verrou inaccessible rend la main à l'assistant sans interroger le moteur."""
    approve(delegation, "analysis")
    directory = gpu_lease.runtime_dir()
    assert directory is not None
    (directory / "infer.lock").mkdir()
    result = ask(delegation)
    assert result.status == "remote" and "coordination GPU indisponible" in result.text
    assert not configured.requests


@pytest.mark.parametrize("failure", [500, 400, "interrompu", "délai", "arrêté"])
def test_engine_failures_fall_back(
        delegation: Delegation, configured: Fake, tmp_path: Path, failure: object) -> None:
    """Erreur HTTP, flux tronqué, délai ou serveur arrêté : jamais bloquant."""
    approve(delegation, "analysis")
    path = tmp_path / "engine.toml"
    if isinstance(failure, int):
        configured.replies = [failure]
    elif failure == "délai":
        configured.delay = 10
        path.write_text(path.read_text().replace("queue_seconds", "max_seconds = 0.6\nqueue_seconds"))
    elif failure == "arrêté":
        path.write_text(path.read_text().replace(str(configured.port), "9"))  # type: ignore[attr-defined]
    else:
        configured.replies = ["interrompu"]
    result = ask(delegation)
    assert result.status in ("remote", "invalid") and "distant" in result.text


def test_context_is_bounded_and_filtered(delegation: Delegation, configured: Fake) -> None:
    """Fichiers ignorés, absents, hors dépôt, secrets, binaires ou trop gros refusés."""
    approve(delegation, "analysis")
    root = delegation.repo.root
    (root / "secret.env").write_text("x")
    (root / "key.py").write_text("-----BEGIN RSA " + "PRIVATE KEY-----")
    (root / "bin.dat").write_bytes(b"\0\1")
    (root / "big.py").write_text("x = 1\n" * 20000)
    for path in ("secret.env", "absent.py", "../x", "/etc/passwd", "key.py", "bin.dat", "big.py",
                 "lib/core.py::absent"):
        with pytest.raises(BoardError):
            delegation.run(Request("analysis", (path,), text="?"))
    with pytest.raises(BoardError, match="obligatoire"):
        delegation.run(Request("analysis"))
    with pytest.raises(BoardError, match="inconnue"):
        delegation.run(Request("zzz"))
    assert not configured.requests
    context = delegation.context(Request("analysis", ("lib/core.py::double",)),
                                 delegation.spec("analysis"))
    assert "return 2 * x" in context.prompt and "LIMIT" not in context.prompt


def test_diff_context(delegation: Delegation) -> None:
    """Diff borné par fichier, nouveaux fichiers compris, données exclues."""
    root, spec = delegation.repo.root, delegation.spec("commit-message")
    with pytest.raises(BoardError, match="aucune modification"):
        delegation.context(Request("commit-message"), spec)
    (root / "lib/core.py").write_text("LIMIT = 11\n")
    (root / "new.py").write_text("Y = 1\n" * 5000)
    (root / "raw.fits").write_text("SIMPLE")
    context = delegation.context(Request("commit-message"), {**spec, "max_input_chars": 6000})
    assert "+LIMIT = 11" in context.prompt and context.truncated == ["new.py"]
    assert "SIMPLE" not in context.prompt and len(context.prompt) < 8000


def test_apply_section_and_stale_file(delegation: Delegation, configured: Fake) -> None:
    """Section remplacée seule ; page modifiée entre-temps refusée."""
    approve(delegation, "doc-draft")
    configured.replies = [{"section": "## B\n\nNouveau.\n\n### C\n\nSous."}] * 2
    request = Request("doc-draft", ("docs/scripts/a/README.md", "lib/core.py"), target="B")
    first = delegation.run(request)
    assert "Nouveau" not in first.text
    assert delegation.apply(first.run) == "docs/scripts/a/README.md"
    page = delegation.repo.root / "docs/scripts/a/README.md"
    assert page.read_text() == "# A\n\n## B\n\nNouveau.\n\n### C\n\nSous.\n\n## D\n\nFin.\n"
    with pytest.raises(BoardError, match="modifié depuis"):
        delegation.apply(first.run)
    with pytest.raises(BoardError, match="section"):
        delegation.run(Request("doc-draft", ("docs/scripts/a/README.md",), target="Z"))


def test_apply_tests_and_edits(delegation: Delegation, configured: Fake) -> None:
    """Fichier de tests créé sans écrasement ; remplacements uniques et valides."""
    for task in ("test-draft", "code-draft", "analysis"):
        approve(delegation, task)
    code = "def test_a():\n    assert True\n\n\ndef test_b():\n    assert True\n"
    configured.replies = [{"code": f"```python\n{code}```"},
                          {"edits": [{"search": "2 * x", "replace": "3 * x"}]}, ANSWER]
    run = delegation.run(Request("test-draft", ("lib/core.py",), text="tests")).run
    for target in ("", "lib/core.py", "tests/../lib/test_x.py"):
        with pytest.raises(BoardError, match="target"):
            delegation.apply(run, target)
    (delegation.repo.root / "tests").mkdir()
    assert delegation.apply(run, "tests/test_core.py") == "tests/test_core.py"
    assert (delegation.repo.root / "tests/test_core.py").read_text() == code
    with pytest.raises(BoardError, match="existe"):
        delegation.apply(run, "tests/test_core.py")
    delegation.apply(delegation.run(Request("code-draft", ("lib/core.py",), text="tripler")).run)
    assert "3 * x" in (delegation.repo.root / "lib/core.py").read_text()
    with pytest.raises(BoardError, match="ne produit pas"):
        delegation.apply(ask(delegation).run)


def test_checks(repo: Repo) -> None:
    """Chaque contrôle refuse les productions non conformes."""
    context = Context("diff lib/core.py", {"lib/core.py": "LIMIT = 10\n", "docs/scripts/a/README.md": "## B\n\nT"})
    section = Request("doc-draft", ("docs/scripts/a/README.md",), target="B")
    other = Request("code-draft", ("lib/core.py",))

    def faults(kind: str, value: object, request: Request = other) -> list[str]:
        return check(kind, json.dumps(value), context, repo, request)[1]

    good = {"subject": "Limit the number of items", "body": "- Bound it in lib/core.py"}
    assert faults("commit", good) == []
    for bad in ({**good, "subject": "Fin."}, {**good, "subject": "x" * 73}, {**good, "body": "texte"},
                {**good, "body": "- Décrit où été là"}, {**good, "body": "- see lib/none.py"}, {}):
        assert faults("commit", bad)
    assert faults("summary", {"changes": [{"file": "lib/zz.py"}]}) and faults("summary", {"changes": []})
    out, problems = check("findings", json.dumps({"findings": [
        {"file": "lib/core.py", "quote": "LIMIT  = 10", "problem": "p"},
        {"file": "lib/core.py", "quote": "absent", "problem": "p"}]}), context, repo, other)
    assert not problems and len(out["findings"]) == 1 and out["_dropped"] == 1
    assert faults("section", {"section": "## B\n\nTexte"}, section) == []
    for text in ("## Autre\n\nT", "## B\n\nT\n\n## E\n\nF", "## B\n\n`--inventee`", "## B\n\nlib/none.py", ""):
        assert faults("section", {"section": text}, section), text
    for code in ("def test_a(): assert 1", "def f(:", "def test_a(): pass\ndef test_b(): pass"):
        assert faults("tests", {"code": code})
    assert faults("edits", {"edits": [{"search": "x", "replace": "y"}]})
    assert faults("analysis", []) and faults("quotes", {"answer": "INCONNU", "evidence": []}) == []
    assert edit("a = 1\n", [{"search": "1", "replace": "("}], "x.py")[1]
    assert extract("def f(:", "f") == "" and extract("@d\ndef f():\n    pass\n", "f").startswith("@d")


def test_section_span() -> None:
    """Sous-sections comprises, titres de code ignorés, ambiguïté refusée."""
    text = "# A\n\n## B\n\n```\n## D\n```\n\n### C\n\nx\n\n## D\n\ny\n"
    start, end = section_span(text, "B")
    assert text[start:end].startswith("## B") and text[end:].startswith("## D\n\ny")
    assert section_span(text, "Z") == (-1, -1) == section_span("# X\n\n# X\n", "X")


def test_policy_is_consistent() -> None:
    """Rôles existants, schémas valides, retour au distant toujours prévu."""
    delegation = Delegation(Repo(ROOT), object())  # type: ignore[arg-type]
    roles = {p.stem for p in (ROOT / ".agents/roles").glob("*.md")} | {"main"}
    for name in delegation.tasks:
        spec = delegation.spec(name)
        assert spec["role"] in roles and spec["on_busy"] in ("remote", "defer")
        assert set(spec["engines"]) <= {"deterministic", "codex", "local", "remote"}
        if "codex" in spec["engines"]:  # le contexte quitte la machine : prélectures seules
            assert name.endswith("-prereview") and spec["engines"][0] == "codex"
        if "local" in spec["engines"]:
            assert spec["engines"][-1] == "remote" and name in bench.METHODS
            assert json.loads(spec["schema"])["additionalProperties"] is False
            assert delegation.system(spec)
    for text in ("qwen", "8352"):
        for path in [ROOT / "AGENTS.md", *(ROOT / ".agents").rglob("*")]:
            if path.is_file() and path.suffix in (".md", ".toml", ".py"):
                assert text not in path.read_text(encoding="utf-8").lower(), path


def test_deterministic_handoff_and_report(delegation: Delegation, configured: Fake) -> None:
    """Le handoff n'appelle aucun LLM ; le bilan ne crédite que l'utile."""
    (delegation.repo.root / "lib/core.py").write_text("LIMIT = 10\nX = 1\n")
    result = delegation.run(Request("handoff"))
    assert result.engine == "deterministic" and "lib/core.py" in result.text and not configured.requests
    assert "1 fichiers modifiés" in facts(delegation.repo, delegation.board)
    approve(delegation, "analysis")
    ask(delegation)
    line = [x for x in report(delegation.board, 1).splitlines() if x.startswith("analysis")][0]
    assert int(line.split()[-2]) < 0  # sans issue : aucun crédit
    delegation.board.outcome(ask(delegation).run, "accepted", "")
    line = [x for x in report(delegation.board, 1).splitlines() if x.startswith("analysis")][0]
    assert int(line.split()[-2]) > 0


def test_mcp_and_cli(repo: Repo, configured: Fake, monkeypatch: pytest.MonkeyPatch,
                     tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Même délégation par MCP et CLI ; --trial réservé à l'utilisateur."""
    server = mcp.Server(repo)

    def call(name: str, **arguments: Any) -> tuple[bool, str]:
        reply = server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                               "params": {"name": name, "arguments": arguments}})
        assert reply is not None
        return reply["result"]["isError"], reply["result"]["content"][0]["text"]

    approve(Delegation(repo, Board(tmp_path / "data", "a/b")), "analysis")
    error, text = call("board_delegate", actor="codex/main", task="analysis",
                       paths=["lib/core.py"], text="?")
    assert not error and text.startswith("r1 ok local faux")
    assert "dix" in call("board_query", run=1)[1] and call("board_query", run=9)[0]
    assert call("board_write", actor="codex/main", action="outcome", id=1,
                outcome="accepted") == (False, "r1 accepted")
    assert call("board_delegate", actor="user", task="handoff")[0]
    assert call("board_delegate", actor="a/b", task="analysis", paths="x")[0]
    monkeypatch.chdir(repo.root)
    for args in (["delegate", "handoff"], ["runs"], ["runs", "1"], ["delegation"], ["pending"], ["gpu"],
                 ["delegate", "analysis", "--paths", "lib/core.py", "--text", "?", "--trial"],
                 ["outcome", "3", "edited", "--note", "n"]):
        assert cli.main(args) == 0, args
    assert "priorité" not in capsys.readouterr().err
    assert cli.main(["apply", "1"]) == 2 and cli.main(["bench", "zzz"]) == 2
    monkeypatch.setenv("CLAUDECODE", "1")
    assert cli.main(["delegate", "analysis", "--paths", "lib/core.py", "--trial"]) == 2


def test_database_without_runs_is_migrated(tmp_path: Path) -> None:
    """Une base antérieure garde ses données et reçoit la table des délégations."""
    board = Board(tmp_path / "data", "user")
    board.add("task", "ancienne")
    db = sqlite3.connect(board.path)
    db.execute("DROP TABLE runs")
    db.commit()
    db.close()
    board = Board(tmp_path / "data", "user")
    assert board.runs() == [] and len(board.items()) == 1


def test_engine_tool_calls_and_probes(
        configured: Fake, monkeypatch: pytest.MonkeyPatch) -> None:
    """Filtrage des processus CUDA et lecture mémoire, sans nvidia-smi réel."""
    monkeypatch.undo()
    outputs = {"--query-compute-apps=pid,process_name": "1, llama-server\n2, /x/bin/python\n",
               "--query-gpu=memory.used": "705\n"}
    monkeypatch.setattr(engine.subprocess, "run", lambda command, **options: (
        subprocess.CompletedProcess(command, 0, outputs[command[1]], "")))
    assert engine.foreign_compute(("llama-server",)) == ["python (2)"]
    assert engine.gpu_memory_mib() == 705

    def missing(*args: object, **options: object) -> None:
        raise FileNotFoundError
    monkeypatch.setattr(engine.subprocess, "run", missing)
    assert engine.foreign_compute(()) == [] and engine.gpu_memory_mib() is None
    assert engine.lease_module(Path("/absent")) is None


def test_bench_scoring(delegation: Delegation, configured: Fake, tmp_path: Path) -> None:
    """Le banc note les défauts semés et n'enregistre que les scores suffisants."""
    configured.replies = [{"findings": []}] * 12
    assert bench.main(delegation, ["code-prereview"], False) == 0
    config = engine.load()
    assert config is not None
    assert "non validée" in delegation.eligible("code-prereview", config)
    assert [p for p in (delegation.repo.root / "tmp/board-bench").iterdir()] == []


def test_server_restart_is_retried_once(delegation: Delegation, configured: Fake) -> None:
    """Un arrêt avant tout token est repris une fois, chargement compris, et tracé."""
    approve(delegation, "analysis")
    configured.replies = ["arrêt", 503, ANSWER]
    result = ask(delegation)
    assert result.status == "ok" and len(configured.requests) == 3
    assert "relancé" in delegation.board.run(result.run)["reason"]
    configured.replies = ["arrêt", "arrêt", ANSWER]
    assert ask(delegation).status == "remote"
    configured.replies = ["interrompu", ANSWER]  # un token reçu : jamais rejoué
    assert ask(delegation).status == "remote" and len(configured.replies) == 1


def test_restart_wait_yields_to_processing(delegation: Delegation, configured: Fake,
                                           monkeypatch: pytest.MonkeyPatch) -> None:
    """L'attente du serveur cède à un traitement et reste bornée."""
    config = engine.load()
    assert config is not None
    configured.replies = ["arrêt"]
    with pytest.raises(engine.Preempted):
        engine.request(config, {"messages": []}, lambda tick: "traitement")
    configured.replies = ["arrêt", *[503] * 9]  # l'attente atteint la lecture périodique de nvidia-smi
    with pytest.raises(engine.Preempted):
        engine.request(config, {"messages": []},
                       lambda tick: "calcul" if tick == engine.FOREIGN_EVERY else "")
    monkeypatch.setattr(engine, "RESTART_S", 0.6)
    configured.replies = ["arrêt", 503, 503, 503]
    with pytest.raises(engine.EngineError, match="non relancé"):
        engine.request(config, {"messages": []})


def test_claims_and_growth_are_refused(delegation: Delegation, configured: Fake) -> None:
    """Une vérification inventée ou une section gonflée est refusée après correction."""
    approve(delegation, "doc-draft")
    page = ("docs/scripts/a/README.md", "lib/core.py")
    for text in ("## B\n\nVérifié par exécution.\n", "## B\n\n" + "Mot. " * 200):
        configured.replies = [{"section": text}] * 2
        assert delegation.run(Request("doc-draft", page, target="B")).status == "invalid"
    approve(delegation, "commit-message")
    (delegation.repo.root / "lib/core.py").write_text("LIMIT = 11\n")
    configured.replies = [{"subject": "Raise the limit", "body": "- Tests verify the limit."}] * 2
    assert delegation.run(Request("commit-message")).status == "invalid"


@pytest.mark.parametrize(("body", "tested", "accepted"), [
    ("- All tests pass.", True, False),
    ("- Verified manually.", True, False),
    ("- Verified.", True, False),
    ("- Tested on real data.", True, False),
    ("- Ran the test suite.", True, False),
    ("- The full suite passes.", True, False),
    ("- Pytest is green.", True, False),
    ("- Checked against Siril.", True, False),
    ("- Confirmed by running pytest.", True, False),
    ("- Raise it.\n- The tests were green.", True, False),
    ("- Cover the limit with unit tests.", False, False),
    ("- Add tests for the limit.", False, False),
    ("- Tests cover the new limit.", True, True),
    ("- Add tests for the limit.", True, True),
    ("- Verify the base before use.", False, True),
    ("- Keep the latest validated limit.", False, True),
])
def test_commit_claims(repo: Repo, body: str, tested: bool, accepted: bool) -> None:
    """Une exécution est toujours refusée ; des tests ne sont cités que s'ils sont dans le diff."""
    diff = "+++ " + ("b/tests/test_core.py" if tested else "b/lib/latest.py") + "\n context of tests\n+x"
    context = Context(prompt=diff + "\n=== DEMANDE ===\ncite the tests", sources={"a.py": diff})
    raw = json.dumps({"subject": "Raise the limit", "body": body})
    faults = check("commit", raw, context, repo, Request("commit-message"))[1]
    assert (faults == []) is accepted, faults


@pytest.mark.parametrize(("text", "accepted"), [
    ("La valeur est vérifiée par `check`.", True),
    ("Elle doit être validée par `check`.", True),
    ("Vérifié par exécution.", False),
    ("Ce comportement a été vérifié.", False),
    ("Les cas ont été testés.", False),
    ("Testé sous Linux.", False),
    ("Les tests ont réussi.", False),
])
def test_section_claims(repo: Repo, text: str, accepted: bool) -> None:
    """Un constat de vérification est refusé ; un comportement décrit est admis."""
    page = "docs/scripts/a/README.md"
    raw = json.dumps({"section": f"## B\n\n{text}\n"})
    faults = check("section", raw, Context(sources={page: "## B\n\nTexte.\n"}), repo,
                   Request("doc-draft", (page,), target="B"))[1]
    assert (faults == []) is accepted, faults


def test_fingerprint_follows_checks_and_cases(
        delegation: Delegation, configured: Fake, monkeypatch: pytest.MonkeyPatch) -> None:
    """Un contrôle ou un cas modifié exige une évaluation ; les cas des autres tâches non."""
    config = engine.load()
    assert config is not None
    path = delegation.repo.root / ".agents/eval/cases.toml"
    path.parent.mkdir(parents=True, exist_ok=True)
    keys = []
    for text in ('[[commit]]\nsha = "a"\n', '[[commit]]\nsha = "b"\n',
                 '[[commit]]\nsha = "b"\n[[edit]]\nname = "x"\n'):
        path.write_text(text)
        keys.append(delegation.fingerprint("commit-message", config))
    assert keys[0] != keys[1] == keys[2]
    path.write_text("invalide")
    with pytest.raises(BoardError, match="illisible"):
        delegation.fingerprint("commit-message", config)
    path.unlink()
    approve(delegation, "analysis")
    assert delegation.eligible("analysis", config) == ""
    monkeypatch.setattr("agentboard.delegate.CHECKS_DIGEST", "autre")
    assert "non validée" in delegation.eligible("analysis", config)


def test_new_oversized_text_is_reported(delegation: Delegation) -> None:
    """Un nouveau texte trop gros est nommé sans contenu et signalé comme tronqué."""
    (delegation.repo.root / "gros.txt").write_text("ligne\n" * 80_000)
    context = delegation.context(Request("commit-message"), delegation.spec("commit-message"))
    assert "gros.txt (nouveau, contenu non transmis)" in context.prompt
    assert context.truncated == ["gros.txt"]


def test_new_binary_file_is_named_without_content(delegation: Delegation) -> None:
    """Un nouveau binaire est nommé dans un diff ; demandé seul, il est refusé."""
    (delegation.repo.root / "image.png").write_bytes(b"\x89PNG\0donnees")
    context = delegation.context(Request("commit-message"), delegation.spec("commit-message"))
    assert "image.png (nouveau, contenu non transmis)" in context.prompt
    assert "donnees" not in context.prompt
    with pytest.raises(BoardError, match="binaire"):
        delegation.context(Request("analysis", ("image.png",), text="?"), delegation.spec("analysis"))


def test_bench_seeds_real_pages(repo: Repo, tmp_path: Path, delegation: Delegation) -> None:
    """Un cas réel reçoit l'erreur semée ; un texte non unique ou absent est refusé."""
    directory = tmp_path / "banc"
    directory.mkdir()
    evaluation = bench.Bench(delegation, directory)
    evaluation.cases["revision"] = "HEAD"
    case = {"name": "x", "page_file": "docs/scripts/a/README.md", "source_file": "lib/core.py",
            "swap": ["Texte.", "Faux."]}
    page, source = evaluation._documented(case)
    assert "Faux." in (evaluation.root / page).read_text()
    assert "LIMIT" in (evaluation.root / source).read_text()
    for swap in (["absent", "y"], ["\n", "y"]):
        with pytest.raises(BoardError, match="non unique"):
            evaluation._documented({**case, "swap": swap})
    with pytest.raises(BoardError, match="absent de ce clone"):
        evaluation._reference("inexistant.md")


def test_bench_unchanged_section_penalises_rewriting(
        repo: Repo, tmp_path: Path, delegation: Delegation, monkeypatch: pytest.MonkeyPatch) -> None:
    """Une section à conserver doit revenir identique ; toute réécriture vaut zéro."""
    directory = tmp_path / "banc"
    directory.mkdir()
    evaluation = bench.Bench(delegation, directory)
    evaluation.cases["section"] = [{"name": "x", "target": "B", "unchanged": True, "page":
                                    "# A\n\n## B\n\nTexte.\n", "source": "X = 1\n", "must": [], "never": []}]
    for text, score in (("## B\n\nTexte.\n", 1.0), ("## B\n\nTexte long.\n", 0.0)):
        monkeypatch.setattr(evaluation, "_ask", lambda task, text=text, **options: Result(
            1, "ok", "local", "", {"section": text}))
        assert evaluation.doc_draft()[0][0] == score


def test_bench_seeded_section_must_stay_close(
        repo: Repo, tmp_path: Path, delegation: Delegation, monkeypatch: pytest.MonkeyPatch) -> None:
    """Une section à erreur semée est notée d'après sa proximité avec le texte juste."""
    directory = tmp_path / "banc"
    directory.mkdir()
    evaluation = bench.Bench(delegation, directory)
    right = "## B\n\nLa limite vaut 10. " + "mot " * 60 + "\n"
    evaluation.cases["section"] = [{"name": "x", "target": "B", "swap": ["vaut 10", "vaut 99"],
                                    "page": "# A\n\n" + right, "source": "X = 10\n",
                                    "must": ["vaut 10"], "never": ["99"]}]
    for text, score in ((right, 1.0), (right + "ajout " * 20, 0.0),
                        (right.replace("10", "99"), 0.0)):
        monkeypatch.setattr(evaluation, "_ask", lambda task, text=text, **options: Result(
            1, "ok", "local", "", {"section": text}))
        assert evaluation.doc_draft()[0][0] == score


FAKE_CODEX = """#!{python}
import json, sys
from pathlib import Path
here = Path(__file__).parent
calls = json.loads((here / "calls.json").read_text()) if (here / "calls.json").exists() else []
calls.append({{"argv": sys.argv[1:], "stdin": sys.stdin.read()}})
(here / "calls.json").write_text(json.dumps(calls))
replies = json.loads((here / "replies.json").read_text())
reply = replies.pop(0) if replies else {{"findings": []}}
(here / "replies.json").write_text(json.dumps(replies))
print(json.dumps({{"type": "thread.started", "thread_id": "x"}}))
if reply == "lent":
    import time
    time.sleep(5)
if reply == "quota":
    message = "You've hit your usage limit. Try again in 3 days."
    print(json.dumps({{"type": "error", "message": message}}))
    print(json.dumps({{"type": "turn.failed", "error": {{"message": message}}}}))
    sys.exit(1)
text = reply if isinstance(reply, str) else json.dumps(reply)
print(json.dumps({{"type": "item.completed", "item": {{"type": "agent_message", "text": text}}}}))
print(json.dumps({{"type": "turn.completed", "usage": {{"input_tokens": 900, "output_tokens": 30}}}}))
"""
FINDING = {"findings": [{"file": "lib/core.py", "quote": "return 2 * x",
                         "problem": "x non numérique : TypeError non signalé"}]}


class FakeCodex:
    """Faux exécutable ``codex`` : réponses programmées, appels conservés."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder

    @property
    def replies(self) -> list[Any]:
        return json.loads((self.folder / "replies.json").read_text())

    @replies.setter
    def replies(self, values: list[Any]) -> None:
        (self.folder / "replies.json").write_text(json.dumps(values))

    @property
    def calls(self) -> list[dict]:
        path = self.folder / "calls.json"
        return json.loads(path.read_text()) if path.exists() else []


@pytest.fixture
def fake_codex(tmp_path: Path) -> FakeCodex:
    """Codex activé dans la configuration de la machine, sans moteur local."""
    folder = tmp_path / "codex"
    folder.mkdir()
    script = folder / "codex"
    script.write_text(FAKE_CODEX.format(python=sys.executable))
    script.chmod(0o755)
    (tmp_path / "engine.toml").write_text(
        f'[codex]\nenabled = true\nbinary = "{script}"\nmodel = "m"\n'
        '[codex.extra]\nmodel_reasoning_effort = "low"\n')
    state = FakeCodex(folder)
    state.replies = []
    return state


def with_local(tmp_path: Path, fake: Fake) -> None:
    """Ajoute le moteur local à une configuration Codex."""
    path = tmp_path / "engine.toml"
    path.write_text(f'base_url = "http://127.0.0.1:{fake.port}/v1"\nmodel = "faux"\n'  # type: ignore[attr-defined]
                    f"queue_seconds = 0.2\n{path.read_text()}")


def prereview(delegation: Delegation) -> Result:
    """Délègue une prélecture de code."""
    return delegation.run(Request("code-prereview", ("lib/core.py",)))


def test_codex_is_opt_in(delegation: Delegation, tmp_path: Path) -> None:
    """Sans ``enabled = true`` explicite, Codex n'est jamais lancé."""
    (tmp_path / "engine.toml").write_text('[codex]\nbinary = "/inexistant"\n')
    assert codex.load() is None
    assert prereview(delegation).status == "remote"
    (tmp_path / "engine.toml").write_text('[codex]\nenabled = true\nbinary = ""\n')
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(codex, "find_binary", lambda: None)
        result = prereview(delegation)
    assert result.status == "remote" and "codex : " in result.text and "introuvable" in result.text
    for line in ('max_seconds = inf', 'review_seconds = inf', 'review_seconds = 0',
                 'extra = { web_search = "live" }'):
        (tmp_path / "engine.toml").write_text(f'[codex]\nenabled = true\nbinary = "/x"\n{line}\n')
        with pytest.raises(engine.EngineError):
            codex.load()


def test_codex_prereview_is_isolated_and_audited(
        delegation: Delegation, fake_codex: FakeCodex) -> None:
    """Codex isolé, sans bench ; production contrôlée, mesurée et notable."""
    fake_codex.replies = [FINDING]
    result = prereview(delegation)
    assert (result.status, result.engine) == ("ok", "codex") and "tokens Codex" in result.text
    call = fake_codex.calls[0]
    argv = call["argv"]
    for flag in ("--ephemeral", "--ignore-user-config", "--skip-git-repo-check", "--ignore-rules"):
        assert flag in argv
    assert argv[argv.index("--sandbox") + 1] == "read-only"
    assert "shell_tool" in argv and "project_doc_max_bytes=0" in argv
    assert 'model_reasoning_effort="low"' in argv and argv[argv.index("--model") + 1] == "m"
    work = Path(argv[argv.index("--cd") + 1])
    assert work.is_relative_to(delegation.repo.root / codex.WORK_DIR) and not work.exists()
    assert "return 2 * x" in call["stdin"] and "N'utilise aucun outil" in call["stdin"]
    row = delegation.board.run(result.run)
    assert (row["engine"], row["model"], row["prompt_tokens"], row["output_tokens"]) == (
        "codex", "m", 900, 30)
    delegation.board.outcome(result.run, "accepted", "")
    with pytest.raises(BoardError, match="locale"):
        delegation.apply(result.run)


def test_codex_invalid_answer_is_corrected_once(
        delegation: Delegation, fake_codex: FakeCodex) -> None:
    """Réponse illisible corrigée une fois ; un constat inventé est écarté."""
    invented = {"findings": [{"file": "lib/core.py", "quote": "INVENTÉ", "problem": "x"}]}
    fake_codex.replies = ["{cassé", invented]
    result = prereview(delegation)
    assert result.status == "ok" and "écartés" in result.text
    assert "Corrige" in fake_codex.calls[1]["stdin"]
    fake_codex.replies = ["{cassé", "{cassé"]
    assert prereview(delegation).status == "invalid"


def test_exhausted_codex_falls_back_to_local_then_assistant(
        delegation: Delegation, fake_codex: FakeCodex, fake: Fake, tmp_path: Path) -> None:
    """Quota épuisé : moteur local validé ; GPU occupé : l'assistant, sans différer."""
    with_local(tmp_path, fake)
    approve(delegation, "code-prereview")
    fake_codex.replies = ["quota"]
    fake.replies = [FINDING]
    result = prereview(delegation)
    assert (result.status, result.engine) == ("ok", "local") and len(fake.requests) == 1
    fake_codex.replies = ["quota"]
    with gpu_lease.GpuLease():
        result = prereview(delegation)
    assert result.status == "remote" and "codex : quota épuisé" in result.text
    assert "GPU" in result.text and len(fake.requests) == 1


def process_review(delegation: Delegation) -> int:
    """Relecture du chapitre Processus : une page nouvelle et un module modifié."""
    root = delegation.repo.root
    (root / "docs/process").mkdir(parents=True)
    (root / "docs/process/README.md").write_text("# Processus\n\nLe bruit est mesuré.\n")
    (root / "lib/core.py").write_text("LIMIT = 12\n\n\ndef double(x):\n    return 2 * x\n")
    paths = ["lib/core.py", "docs/process/README.md"]
    return delegation.board.add("review", "Relecture processus", category="doc", paths=paths,
                                hashes=delegation.repo.hashes(paths))


def test_codex_process_review_records_the_verdict(
        delegation: Delegation, fake_codex: FakeCodex, tmp_path: Path) -> None:
    """Contexte isolé ; constat invérifiable écarté ; verdict au nom de Codex."""
    item = process_review(delegation)
    fake_codex.replies = [{"verdict": "changes", "checks": "Pages lues.", "findings": [
        {"page": "docs/process/README.md", "line": 3, "reader": "expert",
         "defect": "Estimateur du bruit non nommé.", "proposal": "Préciser l'écart absolu médian."},
        {"page": "docs/inventee.md", "line": 1, "reader": "tous", "defect": "x", "proposal": "y"}]}]
    outcome = review_codex.run(delegation.repo, tmp_path / "data", item, "process-reviewer")
    assert outcome.status == "ok" and "changes_requested" in outcome.text
    argv, stdin = fake_codex.calls[0]["argv"], fake_codex.calls[0]["stdin"]
    assert argv[argv.index("--sandbox") + 1] == "read-only" and "shell_tool" in argv
    assert Path(argv[argv.index("--cd") + 1]).is_relative_to(delegation.repo.root / codex.WORK_DIR)
    assert "   3| Le bruit est mesuré." in stdin and "+LIMIT = 12" in stdin
    assert "=== DOCCHECK ===" in stdin and "# Rôle : process-reviewer" in stdin
    row = delegation.board.item(item)
    assert row["status"] == "changes_requested"
    events = delegation.board.log(item=item)
    assert events[-1]["actor"] == "codex/process-reviewer"
    assert "README.md:3 [expert]" in row["evidence"]
    assert "1 écarté(s) (1 page non transmise)" in row["evidence"]
    detail = row["evidence"].rsplit("Réponse complète : ", 1)[1]
    assert json.loads((delegation.repo.root / detail).read_text())["output"]["verdict"] == "changes"


def test_codex_process_review_approves_unchanged_files(
        delegation: Delegation, fake_codex: FakeCodex, tmp_path: Path) -> None:
    """Accord sans constat, base explicite : relecture close ; base inconnue refusée."""
    item = process_review(delegation)
    data = tmp_path / "data"
    with pytest.raises(BoardError, match="base inconnue"):
        review_codex.run(delegation.repo, data, item, "process-reviewer", "--output=x")
    fake_codex.replies = [{"verdict": "approve", "checks": "Rien.", "findings": []}]
    outcome = review_codex.run(delegation.repo, data, item, "process-reviewer", "main")
    assert outcome.status == "ok" and delegation.board.item(item)["status"] == "done"
    assert "+LIMIT = 12" in fake_codex.calls[0]["stdin"]


@pytest.mark.parametrize("reply, reason", [
    ("quota", "quota épuisé"),
    ("{cassé", "réponse de Codex invalide"),
    ({"verdict": "changes", "checks": "", "findings": []}, "sans constat"),
    ({"verdict": "approve", "checks": "", "findings": [
        {"page": "docs/process/autre.md", "line": 1, "reader": "tous",
         "defect": "Traitement absent.", "proposal": "Le décrire."}]}, "aucun vérifiable"),
    ({"verdict": "changes", "checks": "", "findings": [
        {"page": ["docs/process/README.md"], "line": True, "reader": "tous",
         "defect": 3, "proposal": None}]}, "aucun vérifiable"),
    ("lent", "délai de 1 s dépassé"),
    (None, "Codex non activé")])
def test_codex_process_review_falls_back_to_the_assistant(
        delegation: Delegation, fake_codex: FakeCodex, tmp_path: Path,
        reply: Any, reason: str) -> None:
    """Quota épuisé, réponse invalide ou Codex désactivé : l'assistant relit."""
    item = process_review(delegation)
    if reply is None:
        (tmp_path / "engine.toml").write_text("[codex]\nenabled = false\n")
    else:
        fake_codex.replies = [reply]
        config = tmp_path / "engine.toml"
        config.write_text(config.read_text().replace('model = "m"\n',
                                                     'model = "m"\nreview_seconds = 1\n'))
    outcome = review_codex.run(delegation.repo, tmp_path / "data", item, "process-reviewer")
    assert outcome.status == "remote" and reason in outcome.text
    assert "process-reviewer avec l'assistant" in outcome.text
    assert delegation.board.item(item)["status"] == "open"


@pytest.mark.parametrize("change, reason", [
    (lambda root: (root / "docs/process/README.md").write_text("# P\n\nsk-" + "a" * 40 + "\n"),
     "secret probable"),
    (lambda root: (root / "lib/core.py").write_text("X = 1\n" * 80_000), "trop volumineux")])
def test_codex_process_review_refuses_context_without_calling(
        delegation: Delegation, fake_codex: FakeCodex, tmp_path: Path,
        change: Any, reason: str) -> None:
    """Secret apparent ou contexte trop volumineux : l'assistant relit, Codex n'est pas appelé."""
    item = process_review(delegation)
    change(delegation.repo.root)
    paths = json.loads(delegation.board.item(item)["paths"])
    delegation.board.update(item, status="open", hashes=delegation.repo.hashes(paths))
    outcome = review_codex.run(delegation.repo, tmp_path / "data", item, "process-reviewer")
    assert outcome.status == "remote" and reason in outcome.text
    assert fake_codex.calls == []


def test_codex_process_review_keeps_findings_and_refuses_moved_files(
        delegation: Delegation, fake_codex: FakeCodex, tmp_path: Path) -> None:
    """Accord avec constat retenu : corrections ; fichiers modifiés : refus sans appel."""
    item = process_review(delegation)
    data = tmp_path / "data"
    fake_codex.replies = [{"verdict": "approve", "checks": "x" * 5000, "findings": [
        {"page": "docs/process/README.md", "line": 3, "reader": "expert",
         "defect": "Estimateur non nommé.", "proposal": "Le nommer."}]}]
    outcome = review_codex.run(delegation.repo, data, item, "process-reviewer")
    assert outcome.status == "ok" and "changes_requested" in outcome.text
    evidence = delegation.board.item(item)["evidence"]
    assert "README.md:3" in evidence and "Réponse complète : tmp/codex-review/" in evidence
    paths = json.loads(delegation.board.item(item)["paths"])
    delegation.board.update(item, status="open", hashes=delegation.repo.hashes(paths))
    (delegation.repo.root / "lib/core.py").write_text("LIMIT = 13\n")
    with pytest.raises(BoardError, match="modifiés depuis la demande"):
        review_codex.run(delegation.repo, data, item, "process-reviewer")
    assert len(fake_codex.calls) == 1


def test_codex_process_review_context_names_binary_and_deleted_files(
        delegation: Delegation, fake_codex: FakeCodex, tmp_path: Path) -> None:
    """Binaire non suivi nommé sans contenu ; fichier supprimé transmis par sa différence."""
    root = delegation.repo.root
    (root / "docs/process").mkdir(parents=True)
    (root / "docs/process/README.md").write_text("# Processus\n")
    (root / "docs/img.png").write_bytes(b"\x89PNG\r\n\x1a\n\0\0CONTENU-PNG")
    (root / "lib/core.py").unlink()
    paths = ["docs/img.png", "lib/core.py", "docs/process/README.md"]
    item = delegation.board.add("review", "Relecture", category="doc", paths=paths,
                                hashes=delegation.repo.hashes(paths))
    text, _ = review_codex.context(delegation.repo, delegation.board.item(item),
                                   delegation.repo.base())
    assert "docs/img.png (contenu non transmis : fichier binaire)" in text
    assert "CONTENU-PNG" not in text
    assert "=== DIFF lib/core.py ===" in text and "-def double(x):" in text


def test_codex_review_answer_check_and_evidence() -> None:
    """Champs mal formés écartés par motif ; constat borné sans perdre la réponse complète."""
    lines = {"a.md": 3}
    good = {"page": "a.md", "line": 2, "reader": "tous", "defect": "d", "proposal": "p"}
    approved, kept, dropped = review_codex.check({"verdict": "changes", "findings": [
        good, {**good, "line": 9}, {**good, "reader": "autre"}, {**good, "defect": " "}, "x"]},
        lines)
    assert not approved and kept == [good]
    assert dropped == {"ligne hors de la page": 1, "lecteur inconnu": 1,
                       "défaut ou proposition vide": 1, "entrée illisible": 1}
    many = [{**good, "defect": "d" * 300, "proposal": "p" * 400}] * 12
    text = review_codex.evidence("m", "abc", {"checks": "c" * 5000}, many, dropped, "f.json")
    assert len(text) <= MAX_BODY and text.endswith("\nRéponse complète : f.json")
    assert "constat(s) de plus" in text and "4 écarté(s) (1 ligne hors de la page" in text


def test_codex_review_cli_exit_codes(
        delegation: Delegation, fake_codex: FakeCodex, tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch) -> None:
    """Codes de sortie : 0 verdict consigné, 3 retour à l'assistant, 2 erreur d'usage."""
    item = process_review(delegation)
    monkeypatch.chdir(delegation.repo.root)
    fake_codex.replies = ["quota"]
    assert cli.main(["review-codex", str(item)]) == 3
    fake_codex.replies = [{"verdict": "approve", "checks": "", "findings": []}]
    assert cli.main(["review-codex", str(item)]) == 0
    assert cli.main(["review-codex", str(item)]) == 2
    assert cli.main(["review-codex", str(item), "--base", "inconnue"]) == 2


def test_codex_review_is_limited_to_declared_roles(
        delegation: Delegation, tmp_path: Path) -> None:
    """Un rôle non déclaré est refusé."""
    item = process_review(delegation)
    with pytest.raises(BoardError, match="non confié"):
        review_codex.run(delegation.repo, tmp_path / "data", item, "code-reviewer")


def test_codex_events_are_parsed() -> None:
    """Dernier message, tokens et échec lus dans le flux JSONL."""
    lines = [{"type": "item.completed", "item": {"type": "agent_message", "text": "a"}},
             {"type": "item.completed", "item": {"type": "agent_message", "text": "b"}},
             {"type": "turn.completed", "usage": {"input_tokens": 5, "output_tokens": 2}}]
    text, reply, failure = codex.parse("\n".join(map(json.dumps, lines)) + "\nbruit\n")
    assert (text, reply.prompt_tokens, reply.output_tokens, failure) == ("b", 5, 2, "")
    failed = json.dumps({"type": "turn.failed", "error": {"message": "refus"}})
    assert codex.parse(failed)[2] == "refus"


def test_bench_evaluates_the_local_engine_only(
        delegation: Delegation, fake_codex: FakeCodex, fake: Fake, tmp_path: Path) -> None:
    """Codex activé : le banc interroge le moteur local, jamais Codex."""
    with_local(tmp_path, fake)
    folder = tmp_path / "banc"
    folder.mkdir()
    runner = bench.Bench(delegation, folder)
    assert runner.delegation.spec("code-prereview")["engines"] == ["local", "remote"]
    assert delegation.spec("code-prereview")["engines"][0] == "codex"
    runner._write("lib/core.py", "LIMIT = 10\n")
    runner._commit()
    fake.replies = [{"findings": []}]
    result = runner.delegation.run(Request("code-prereview", ("lib/core.py",)), trial=True)
    assert result.engine == "local" and not fake_codex.calls
