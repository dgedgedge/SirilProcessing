"""Tests du tableau inter-agents : règles, concurrence, MCP et conditions de commit.

Chaque test utilise un dépôt Git et un répertoire de données temporaires ; aucun
n'accède au tableau réel, à Siril ou à un LLM.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import io
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tomllib

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / ".agents"))

from agentboard import cli, mcp, usage, views  # noqa: E402
from agentboard.checks import Checks  # noqa: E402
from agentboard.doccheck import check_pages, slug, undocumented_options  # noqa: E402
from agentboard.repo import Repo, RepoError  # noqa: E402
from agentboard.store import MAX_REVIEW_ROUNDS, Board, BoardError, data_dir  # noqa: E402

CHECKS = """
[checks.unit]
command = ["python3", "-c", "import pathlib;pathlib.Path('runs').open('a').write('x')"]
inputs = ["lib/*"]
env = ["DEMO"]
modes = ["standard"]
[checks.impacted]
command = ["python3", "{impacted}"]
inputs = ["*"]
modes = []
[review]
code = ["lib/*"]
doc = ["*.md"]
exclude = []
[safety]
max_added_bytes = 1000
forbidden = ["*.fits"]
allowed = ["tests/*"]
"""


@pytest.fixture(autouse=True)
def board_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Isole les données et masque l'assistant qui exécute les tests."""
    for name in list(os.environ):
        if name.startswith(("CLAUDECODE", "CODEX_", "COPILOT_", "BOARD_")):
            monkeypatch.delenv(name)
    monkeypatch.setenv("AGENT_BOARD_DIR", str(tmp_path / "data"))
    return tmp_path / "data"


@pytest.fixture
def board(board_dir: Path) -> Board:
    """Tableau vide, acteur ``claude/main``."""
    return Board(board_dir, "claude/main", branch="essai")


@pytest.fixture
def repo(tmp_path: Path) -> Repo:
    """Dépôt minimal avec un commit consolidé."""
    root = tmp_path / "depot"
    files = {
        "lib/core.py": "X = 1\n", "lib/user.py": "from lib.core import X\n",
        "tests/test_user.py": "import lib.user\n", "tests/test_other.py": "\n",
        "docs/scripts/a/README.md": "# Titre\n\nVoir `core.py`.\n",
        ".agents/checks.toml": CHECKS, ".gitignore": "runs\n"}
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")
    git(root, "init", "-q", "-b", "main")
    git(root, "config", "user.email", "t@example.org")
    git(root, "config", "user.name", "T")
    commit(root, "Initial")
    return Repo(root)


def git(root: Path, *args: str) -> None:
    """Exécute git dans le dépôt de test."""
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)


def commit(root: Path, subject: str) -> None:
    """Commit complet du dépôt de test."""
    git(root, "add", "-A")
    git(root, "commit", "-qm", subject)


def test_closing_rules_and_audit(board: Board) -> None:
    """Preuve obligatoire, enfants clos d'abord, éléments clos immuables."""
    task = board.add("task", "Tâche", acceptance="tests verts")
    child = board.add("deferred", "Doc", parent=task, paths=["lib/a.py"])
    with pytest.raises(BoardError, match="enfants"):
        board.done(task, "preuve")
    with pytest.raises(BoardError, match="preuve"):
        board.done(child, "  ")
    board.done(child, "page relue")
    board.done(task, "pytest : 3 réussis")
    for call in (lambda: board.update(task, status="open"), lambda: board.abandon(task, "x"),
                 lambda: board.done(task, "bis")):
        with pytest.raises(BoardError):
            call()
    assert [e["action"] for e in board.log()] == ["add", "add", "done", "done"]


def test_invalid_inputs_are_refused(board: Board) -> None:
    """Valeurs hors domaine, risque différé, chemins externes, textes trop longs."""
    for kind, title, options in (
            ("inconnu", "t", {}), ("task", " ", {}), ("task", "x" * 161, {}),
            ("task", "t", {"category": "zz"}), ("deferred", "t", {"blocking": True}),
            ("review", "t", {"category": "code", "paths": ["a"]}),
            ("review", "t", {"paths": ["a"], "hashes": {"a": "h"}}), ("task", "t", {"paths": [""]}),
            ("task", "t", {"paths": ["/etc/passwd"]}), ("task", "t", {"paths": ["../x"]}),
            ("task", "t", {"parent": 99}), ("task", "t", {"body": "x" * 4001})):
        with pytest.raises(BoardError):
            board.add(kind, title, **options)
    assert board.items() == []
    with pytest.raises(BoardError):
        board.item(1)
    with pytest.raises(BoardError):
        Board(board.path.parent, " ")


def test_journal_is_append_only(board: Board) -> None:
    """Modification et suppression directes du journal refusées par SQLite."""
    board.add("task", "t")
    db = sqlite3.connect(board.path)
    for order in ("DELETE FROM events", "UPDATE events SET actor='x'"):
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(order)
    db.close()


def test_review_independence_and_round_limit(board: Board, board_dir: Path) -> None:
    """Auteur exclu du verdict ; arbitrage utilisateur après MAX_REVIEW_ROUNDS refus."""
    reviewer = Board(board_dir, "claude/code-reviewer")
    item = board.add("review", "r", category="code", paths=["lib/a.py"],
                     hashes={"lib/a.py": "1"})
    with pytest.raises(BoardError, match="propre"):
        board.verdict(item, True, "ok", {})
    with pytest.raises(BoardError, match="done"):
        board.done(item, "ok")
    assert reviewer.verdict(item, False, "défaut", {}) == "changes_requested"
    with pytest.raises(BoardError, match="pas à relire"):
        reviewer.verdict(item, True, "ok", {})
    with pytest.raises(BoardError, match="exige"):
        board.update(item, paths=[], status="open")
    for round_ in range(2, MAX_REVIEW_ROUNDS):
        board.update(item, status="open", hashes={"lib/a.py": "2"})
        assert reviewer.verdict(item, False, f"défaut {round_}", {}) == "changes_requested"
    board.update(item, status="open", hashes={"lib/a.py": "2"})
    assert reviewer.verdict(item, False, "défaut", {}) == "blocked"
    for refused in (lambda: board.update(item, status="open", hashes={"lib/a.py": "3"}),
                    lambda: board.abandon(item, "contournement")):
        with pytest.raises(BoardError, match="arbitrage"):
            refused()
    Board(board_dir, "user").update(item, status="open", hashes={"lib/a.py": "3"})
    for moved in ({"lib/a.py": "4"}, {}, {"lib/a.py": "3", "lib/b.py": "1"}):
        with pytest.raises(BoardError, match="modifiés depuis"):
            reviewer.verdict(item, True, "corrigé", moved)
    assert reviewer.verdict(item, True, "corrigé", {"lib/a.py": "3"}) == "done"


def test_claim_is_exclusive(board: Board, board_dir: Path) -> None:
    """Une tâche prise par un acteur ne peut pas l'être par un autre."""
    item = board.add("task", "t")
    board.update(item, status="in_progress")
    with pytest.raises(BoardError, match="déjà pris"):
        Board(board_dir, "codex/main").update(item, status="in_progress")


def test_concurrent_processes_lose_nothing(board_dir: Path, repo: Repo) -> None:
    """Huit processus créent la base et écrivent ensemble sans perte."""
    def write(index: int) -> int:
        return subprocess.run(
            [sys.executable, str(ROOT / ".agents/bin/board"), "--actor", f"p/{index}", "add",
             "task", f"t{index}"], cwd=repo.root, capture_output=True).returncode
    with ThreadPoolExecutor(8) as pool:
        assert set(pool.map(write, range(24))) == {0}
    board = Board(board_dir, "user")
    assert len(board.items()) == len(board.log(limit=100)) == 24


def test_failed_write_rolls_back(board: Board) -> None:
    """Une erreur annule la modification et son événement."""
    with pytest.raises(BoardError):
        board.send("main", "info", "x", item=42)
    assert board.messages() == [] and board.log() == []


def test_messages_by_role_and_ack(board: Board) -> None:
    """Un rôle reçoit les messages destinés au rôle ou à l'acteur complet."""
    first = board.send("doc-reviewer", "request", "relire")
    board.send("codex/main", "info", "autre")
    assert [m["id"] for m in board.messages("claude/doc-reviewer")] == [first]
    board.ack(first)
    assert board.messages("doc-reviewer") == []
    with pytest.raises(BoardError):
        board.ack(first)


def test_read_only_directory_still_readable(board: Board, board_dir: Path) -> None:
    """Cas d'une sandbox : lecture possible, écriture refusée explicitement."""
    if os.geteuid() == 0:
        pytest.skip("root ignore les permissions")
    board.add("task", "t")
    board.path.chmod(0o400)
    board_dir.chmod(0o500)
    try:
        reader = Board(board_dir, "codex/main")
        assert reader.read_only and len(reader.items()) == 1
        with pytest.raises(BoardError, match="lecture seule"):
            reader.add("task", "u")
    finally:
        board_dir.chmod(0o700)
        board.path.chmod(0o600)


def test_unknown_schema_is_refused(board: Board) -> None:
    """Une base d'une autre version n'est pas interprétée."""
    db = sqlite3.connect(board.path)
    db.execute("UPDATE meta SET value='99' WHERE key='schema'")
    db.commit()
    db.close()
    with pytest.raises(BoardError, match="schéma"):
        Board(board.path.parent, "user")


def test_backup(board: Board, tmp_path: Path) -> None:
    """La copie contient les données et n'écrase rien."""
    board.add("task", "t")
    target = tmp_path / "copie.db"
    board.backup(target)
    db = sqlite3.connect(target)
    assert db.execute("SELECT COUNT(*) FROM items").fetchone() == (1,)
    db.close()
    with pytest.raises(BoardError, match="existe"):
        board.backup(target)


def test_data_dir_follows_xdg(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """XDG_DATA_HOME absolu suivi, valeur relative ignorée."""
    monkeypatch.delenv("AGENT_BOARD_DIR")
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    assert data_dir("P") == tmp_path / "agent-board/P"
    monkeypatch.setenv("XDG_DATA_HOME", "relatif")
    assert data_dir("P") == Path.home() / ".local/share/agent-board/P"


def test_resume_is_bounded(board: Board) -> None:
    """La reprise reste courte avec beaucoup d'éléments."""
    assert "actifs 0" in views.resume(board)
    for index in range(60):
        board.add("deferred", f"{index} " + "t" * 100, paths=["a", "b", "c", "d"])
    board.add("task", "grave", blocking=True)
    board.add("handoff", "arrêt", body="x" * 4000)
    text = views.resume(board)
    assert "DIFFÉRÉS (60)" in text and "!BLOQUANT" in text and len(text) < 3000


def test_base_skips_wip_and_impact_is_transitive(repo: Repo) -> None:
    """Les commits wip: restent à consolider ; l'impact suit les imports."""
    start = repo.base()
    (repo.root / "lib/core.py").write_text("X = 2\n")
    commit(repo.root, "wip: try X")
    assert repo.base() == start
    assert repo.changes(start) == {"lib/core.py": "M"}
    tests, pages = repo.impact(["lib/core.py"])
    assert tests == ["tests/test_user.py"] and pages == ["docs/scripts/a/README.md"]
    (repo.root / "lib/core.py").write_text("X = 1\n")
    assert repo.changes(start) == {}


@pytest.mark.parametrize("base", ["--output=fuite.txt", "-R", "inconnue"])
def test_base_must_be_a_revision(repo: Repo, base: str) -> None:
    """Une option Git ou une révision inconnue est refusée sans effet sur le disque."""
    for staged in (False, True):
        with pytest.raises(RepoError):
            repo.changes(base, staged)
    assert not (repo.root / "fuite.txt").exists()


def test_impact_sees_removed_modules_and_other_files(repo: Repo) -> None:
    """Module supprimé, donnée citée et outil d'agents déclenchent leurs tests."""
    (repo.root / "lib/core.py").unlink()
    assert repo.changes("main") == {"lib/core.py": "D"}
    assert repo.impact(["lib/core.py"])[0] == ["tests/test_user.py"]
    (repo.root / "lib/user.py").write_text("NAME = 'table.csv'\n")
    assert repo.impact(["data/table.csv"])[0] == ["tests/test_user.py"]
    tests, _ = Repo(ROOT).impact([".agents/agentboard/store.py"])
    assert "tests/test_agent_board.py" in tests
    assert "tests/test_agent_board.py" in Repo(ROOT).impact([".agents/bin/board"])[0]


def test_verify_reuses_only_identical_inputs(
        repo: Repo, board: Board, monkeypatch: pytest.MonkeyPatch) -> None:
    """Réutilisation, puis relance si une entrée ou une variable change."""
    checks, runs = Checks(repo, board), repo.root / "runs"
    for expected in (1, 1):
        code, text = checks.run("unit", [])
        assert code == 0 and len(runs.read_text()) == expected
    assert text.startswith("RÉUTILISÉ")
    (repo.root / "docs/scripts/a/README.md").write_text("# Autre\n")
    checks.run("unit", [])
    assert len(runs.read_text()) == 1
    (repo.root / "lib/core.py").write_text("X = 3\n")
    checks.run("unit", [])
    assert len(runs.read_text()) == 2
    monkeypatch.setenv("DEMO", "1")
    checks.run("unit", [])
    assert len(runs.read_text()) == 3
    assert "aucune entrée concernée" in checks.run("impacted", [])[1]
    with pytest.raises(BoardError, match="inconnu"):
        checks.run("absent", [])


def test_failed_check_is_not_reused(repo: Repo, board: Board) -> None:
    """Un échec est enregistré, jamais réutilisé comme succès."""
    config = repo.root / ".agents/checks.toml"
    config.write_text(CHECKS.replace("import pathlib", "import sys;sys.exit(3);import pathlib"))
    checks = Checks(repo, board)
    assert checks.run("unit", [])[0] == 3
    assert checks.status("unit", []) == ""
    assert checks.run("unit", [])[0] == 3


def test_gate_full_cycle(repo: Repo, board: Board, board_dir: Path) -> None:
    """Commit standard : contrôles, relecture, différés retenus et abandonnés."""
    (repo.root / "lib/core.py").write_text("X = 5\n")
    kept = board.add("deferred", "doc core", paths=["lib/core.py"])
    board.add("deferred", "essai abandonné", paths=["lib/gone.py"])
    checks = Checks(repo, board)
    assert checks.gate("checkpoint")[0]
    ok, lines = checks.gate("standard")
    failed = {line.name for line in lines if line.state == "ECHEC"}
    assert not ok and failed == {"unit", "relecture-code", "différés"}
    assert any(line.state == "INFO" for line in lines)
    checks.run("unit", [])
    board.done(kept, "page inchangée : constante interne")
    review = board.add("review", "core", category="code", paths=["lib/core.py"],
                       hashes=repo.hashes(["lib/core.py"]))
    Board(board_dir, "x/code-reviewer").verdict(
        review, True, "lu", {"lib/core.py": repo.digest("lib/core.py")})
    assert checks.gate("standard")[0]
    assert not checks.gate("release", base="main")[0]  # différé orphelin encore ouvert
    (repo.root / "lib/core.py").write_text("X = 6\n")
    assert checks.unreviewed("code", repo.changes("main")) == ["lib/core.py"]
    waivers = {"unit": "essai", "relecture-code": "essai"}
    ok, lines = checks.gate("standard", waivers=waivers)
    assert ok and sum(line.state == "DEROGATION" for line in lines) == 2
    assert "DEROGATION" in board.log()[-1]["detail"]


@pytest.mark.parametrize(("name", "content"), [
    ("lib/bad.py", "def (:\n"), ("lib/a.sh", "if true; then\n"),
    ("lib/img.fits", "x"), ("lib/IMG.FITS", "x"), ("lib/big.txt", "x" * 2000),
    ("lib/key.txt", "-----BEGIN RSA " + "PRIVATE KEY-----"),
    ("lib/merge.txt", "<" * 7 + " HEAD\n"),
])
def test_safety_cannot_be_waived(repo: Repo, board: Board, name: str, content: str) -> None:
    """Chaque risque immédiat bloque même un commit de sauvegarde."""
    (repo.root / name).write_text(content)
    ok, _ = Checks(repo, board).gate("checkpoint", waivers={"sécurité": "non"})
    assert not ok


def test_trailing_spaces_do_not_block_a_checkpoint(repo: Repo, board: Board) -> None:
    """Les espaces finaux sont signalés, et bloquants avec dérogation ensuite."""
    (repo.root / "lib/core.py").write_text("X = 1 \n")
    checks = Checks(repo, board)
    ok, lines = checks.gate("checkpoint")
    assert ok and any(line.name == "espaces" for line in lines)
    assert any(line.name == "espaces" and line.state == "ECHEC"
               for line in checks.gate("standard")[1])


def test_blocking_item_and_partial_index(repo: Repo, board: Board) -> None:
    """Un bloquant interdit le commit ; l'index doit égaler le disque contrôlé."""
    (repo.root / "lib/core.py").write_text("X = 7\n")
    git(repo.root, "add", "lib/core.py")
    (repo.root / "lib/user.py").write_text("\n")  # hors index : ignoré
    checks = Checks(repo, board)
    assert checks.gate("checkpoint", staged=True)[0]
    (repo.root / "lib/core.py").write_text("X = 8\n")
    assert not checks.gate("checkpoint", staged=True)[0]
    git(repo.root, "add", "lib/core.py")
    item = board.add("task", "corruption", blocking=True)
    assert not checks.gate("checkpoint", staged=True, waivers={"bloquant": "x"})[0]
    board.done(item, "test ajouté")
    assert checks.gate("checkpoint", staged=True)[0]
    with pytest.raises(BoardError):
        checks.gate("autre")


def test_doccheck(repo: Repo) -> None:
    """Liens, ancres, chemins et options ; code clôturé et options dérivées admis."""
    (repo.root / "bin").mkdir()
    (repo.root / "bin/a.py").write_text('p.add_argument("--known-option")\nsome_value = 1\n')
    page = repo.root / "docs/scripts/a/README.md"
    page.write_text(
        "# Été & `code`\n\n[a](#été-code) [b](#absent) [c](nul.md) [d](https://x.y)\n"
        "`bin/a.py` `lib/none.py` --known-option --some-value --no-some-value --ghost\n"
        "```md\n[exemple](faux.md)\n```\n")
    faults = check_pages(repo, ["docs/scripts/a/README.md"])
    assert [f.split(": ", 1)[1] for f in faults] == [
        "ancre absente #absent", "lien cassé nul.md",
        "chemin inexistant lib/none.py", "option inconnue --ghost"]
    page.write_text("# T\n\n[a](#t) --known-option\n")
    assert check_pages(repo, ["docs/scripts/a/README.md"]) == []
    (repo.root / "bin/a.py").write_text('p.add_argument("-n", "--new-one")\n')
    assert undocumented_options(repo, ["bin/a.py"], "main") == ["--new-one (bin/a.py)"]
    assert slug("1.2. L’option `x` [lien](y.md)") == "12-loption-x-lien"


def rpc(server: mcp.Server, method: str, **params: object) -> dict:
    """Appel JSON-RPC direct."""
    reply = server.handle({"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
    assert reply is not None
    return reply


def test_mcp_session_over_stdio(repo: Repo, board_dir: Path) -> None:
    """Session complète par un processus réel, réponses JSON sur une ligne."""
    requests = [
        {"id": 1, "method": "initialize", "params": {
            "protocolVersion": "2025-06-18", "clientInfo": {"name": "essai"}}},
        {"method": "notifications/initialized"},
        {"id": 2, "method": "tools/list"},
        {"id": 3, "method": "tools/call", "params": {"name": "board_resume", "arguments": {}}},
        {"id": 4, "method": "resources/list"}, {"id": 5, "method": "ping"}]
    text = "".join(json.dumps({"jsonrpc": "2.0", **r}) + "\n" for r in requests) + "{cassé\n"
    result = subprocess.run([sys.executable, str(ROOT / ".agents/bin/board"), "mcp"],
                            input=text, text=True, capture_output=True, check=True, timeout=30)
    replies = [json.loads(line) for line in result.stdout.splitlines()]
    assert [r["id"] for r in replies] == [1, 2, 3, 4, 5, None]
    assert replies[0]["result"]["protocolVersion"] == "2025-06-18"
    assert len(replies[1]["result"]["tools"]) == 4
    assert replies[3]["error"]["code"] == -32601 and replies[5]["error"]["code"] == -32700
    assert result.stderr == ""


def test_mcp_write_rules(repo: Repo) -> None:
    """Identité user réservée, client journalisé, erreurs rendues à l'agent."""
    server = mcp.Server(repo)
    assert rpc(server, "initialize", protocolVersion="1900-01-01", clientInfo={"name": "cx"})[
        "result"]["protocolVersion"] == mcp.VERSIONS[0]

    def write(**arguments: object) -> tuple[bool, str]:
        result = rpc(server, "tools/call", name="board_write", arguments=arguments)["result"]
        return result["isError"], result["content"][0]["text"]

    assert write(actor="user", action="add", kind="task", title="t")[0]
    assert write(actor="sansrole", action="add", kind="task", title="t")[0]
    assert write(actor="a/b", action="add", kind="task")[0]
    assert write(actor="a/b", action="update", id="1")[0]
    assert write(actor="a/b", action="add", kind="task", title="t", paths="x")[0]
    assert write(actor="a/b", action="add", kind="review", category="code", title="r",
                 paths=["lib/*"]) == (False, "#1")
    assert write(actor="a/code-reviewer", action="approve", id=1, text="lu") == (False, "#1 done")
    board = Board(data_dir("x"), "user")
    assert set(json.loads(board.item(1)["hashes"])) == {"lib/core.py", "lib/user.py"}
    assert {e["client"] for e in board.log()} == {"cx"}
    assert write(actor="a/b", action="send", to="main", text="m") == (False, "m1")
    assert write(actor="a/b", action="ack", id=1)[0] is False
    for index in range(40):
        write(actor="a/b", action="add", kind="task", title=f"{index} " + "é" * 150)
    text = rpc(server, "tools/call", name="board_query", arguments={})["result"]["content"][0]["text"]
    assert len(text) <= mcp.MAX_CHARS + 60
    assert write(actor="a/b", action="update", id=10**30, text="x")[0]  # dépassement SQLite
    for params in ({"name": "board_query", "arguments": [1]}, {"name": None}):
        assert rpc(server, "tools/call", **params)["jsonrpc"] == "2.0"
    assert rpc(server, "initialize", clientInfo="texte")["result"]
    assert rpc(server, "tools/call", name="zz", arguments={})["result"]["isError"]
    assert server.handle({"method": "notifications/initialized"}) is None
    raw = io.TextIOWrapper(io.BytesIO(), encoding="utf-8")
    mcp.serve(repo, io.StringIO(json.dumps({"id": "\ud800", "method": "ping"}) + "\n"), raw)
    out = io.StringIO()
    mcp.serve(repo, io.StringIO("\n[]\n"), out)
    assert json.loads(out.getvalue())["error"]["code"] == -32700


def test_cli(repo: Repo, monkeypatch: pytest.MonkeyPatch,
             capsys: pytest.CaptureFixture[str]) -> None:
    """Parcours des sous-commandes et codes de sortie."""
    monkeypatch.chdir(repo.root)
    assert cli.main(["add", "task", "t", "--paths", "lib/core.py"]) == 0
    for args in (["resume"], ["list", "--json"], ["list", "--all"], ["show", "1"], ["log"],
                 ["messages"], ["update", "1", "--note", "n"], ["send", "main", "info", "b"],
                 ["ack", "1"], ["impact"], ["impact", "--full"], ["verify", "unit"], ["where"],
                 ["doccheck", "--all"], ["usage"], ["done", "1", "--evidence", "e"], ["backup"],
                 ["gate", "checkpoint"], ["html"], ["html", "--all", "--output", "vue.html"]):
        assert cli.main(args) == 0, args
    assert (repo.root / "tmp/board/board.html").is_file()
    assert 'id="item-1"' in (repo.root / "vue.html").read_text(encoding="utf-8")
    assert cli.main(["done", "1", "--evidence", "e"]) == 2
    assert cli.main(["gate", "standard", "--waive", "sans-motif"]) == 2
    assert "clos" in capsys.readouterr().err
    monkeypatch.setenv("COPILOT_DEBUG_NONCE", "x")   # terminal VS Code de l'utilisateur
    assert cli.agent_name() == ""
    monkeypatch.setenv("COPILOT_AGENT_SESSION", "1")
    assert cli.agent_name() == "copilot"
    monkeypatch.delenv("COPILOT_AGENT_SESSION")
    monkeypatch.setenv("CLAUDECODE", "1")
    assert cli.main(["--actor", "user", "add", "task", "t"]) == 2
    assert cli.main(["add", "task", "t"]) == 0
    assert Board(data_dir("x"), "user").items(limit=1)[0]["author"] == "claude/main"


def test_usage_readers(tmp_path: Path) -> None:
    """Dédoublonnage et filtrage par projet pour les trois formats observés."""
    root, day = Path("/p/x"), "2026-11-29T10:00:00Z"

    def dump(path: str, *records: dict) -> None:
        target = tmp_path / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("\n".join(map(json.dumps, records)) + "\n{tronqué")

    message = {"timestamp": day, "message": {"id": "m", "usage": {
        "input_tokens": 2, "cache_creation_input_tokens": 3, "cache_read_input_tokens": 5,
        "output_tokens": 7}}}
    dump(".claude/projects/-p-x/s.jsonl", message, message)
    count = {"timestamp": day, "payload": {"type": "token_count", "info": {
        "total_token_usage": {"t": 1}, "last_token_usage": {
            "input_tokens": 10, "cached_input_tokens": 4, "output_tokens": 1}}}}
    meta = {"type": "session_meta", "timestamp": day, "payload": {"id": "c", "cwd": "/p/x"}}
    dump(".codex/sessions/a.jsonl", meta, count, count)
    dump(".codex/sessions/b.jsonl", {**meta, "payload": {"id": "d", "cwd": "/autre"}}, count)
    dump(".copilot/session-state/z/events.jsonl",
         {"type": "session.start", "timestamp": day, "data": {"context": {"cwd": "/p/x"}}},
         {"type": "session.usage_record", "timestamp": day, "data": {"usage": {
             "inputTokens": 8, "cacheReadTokens": 6, "outputTokens": 2}}})
    results = [reader(root, tmp_path)[0] for reader in (usage.claude, usage.codex, usage.copilot)]
    assert [(u.requests, u.total_input, u.cached, u.output) for u in results] == [
        (1, 10, 5, 7), (1, 10, 4, 1), (1, 8, 6, 2)]
    assert usage.codex(root, tmp_path / "vide") == []
    assert "copilot" in usage.report(root, tmp_path, 36500)


def frontmatter(path: Path) -> dict[str, str]:
    """Lit un en-tête YAML plat."""
    head = path.read_text(encoding="utf-8").split("---")[1]
    return dict(line.split(": ", 1) for line in head.strip().splitlines())


def test_adapters_match_common_roles() -> None:
    """Claude/Copilot et Codex exposent les mêmes rôles, sans copie des règles."""
    roles = {p.stem for p in (ROOT / ".agents/roles").glob("*.md")}
    assert roles == {"code-reviewer", "doc-writer", "doc-reviewer", "process-reviewer",
                     "process-expert-reviewer"}
    assert {p.stem for p in (ROOT / ".claude/agents").iterdir()} == roles
    assert {p.stem for p in (ROOT / ".codex/agents").iterdir()} == roles
    for role in roles:
        claude = frontmatter(ROOT / f".claude/agents/{role}.md")
        codex = tomllib.loads((ROOT / f".codex/agents/{role}.toml").read_text(encoding="utf-8"))
        assert claude["name"] == codex["name"] == role
        assert claude["description"] == codex["description"]
        assert f".agents/roles/{role}.md" in codex["developer_instructions"]
        assert f".agents/roles/{role}.md" in (ROOT / f".claude/agents/{role}.md").read_text()


def test_shared_configuration() -> None:
    """Skills communs, même serveur MCP partout, budget des consignes permanentes."""
    assert (ROOT / ".claude/skills").resolve() == ROOT / ".agents/skills"
    for skill in (ROOT / ".agents/skills").iterdir():
        assert frontmatter(skill / "SKILL.md")["name"] == skill.name
    shared = json.loads((ROOT / ".mcp.json").read_text())["mcpServers"]["board"]
    codex = tomllib.loads((ROOT / ".codex/config.toml").read_text())["mcp_servers"]["board"]
    assert (shared["command"], shared["args"]) == (codex["command"], codex["args"])
    assert (ROOT / "CLAUDE.md").read_text().strip() == "@AGENTS.md"
    assert (ROOT / "AGENTS.md").stat().st_size < 5100
    for name in ("AGENTS.md", ".agents/rules/processing.md"):
        assert "ConservativeStarRenderer" in (ROOT / name).read_text(encoding="utf-8")
