"""Tests de la vue HTML du tableau : rubriques, détail, échappement, liens et écriture.

Dépôt Git et données temporaires ; le tableau réel n'est pas lu.
"""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / ".agents"))

from agentboard import html_view  # noqa: E402
from agentboard.repo import Repo  # noqa: E402
from agentboard.store import Board  # noqa: E402


@pytest.fixture
def board(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Board:
    """Tableau isolé, acteur ``claude/main``."""
    for name in list(os.environ):
        if name.startswith(("CLAUDECODE", "CODEX_", "COPILOT_", "BOARD_")):
            monkeypatch.delenv(name)
    return Board(tmp_path / "data", "claude/main", branch="essai")


@pytest.fixture
def repo(tmp_path: Path) -> Repo:
    """Dépôt avec un commit consolidé puis une modification de ``lib/a.py``."""
    root = tmp_path / "depot"
    (root / "lib").mkdir(parents=True)
    (root / "lib/a.py").write_text("A = 1\n")
    (root / "lib/b.py").write_text("B = 1\n")
    for args in (("init", "-q", "-b", "main"), ("add", "-A"),
                 ("-c", "user.name=t", "-c", "user.email=t@example.org",
                  "commit", "-qm", "Initial")):
        subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)
    (root / "lib/a.py").write_text("A = 2\n")
    return Repo(root)


def test_sections_details_and_links(board: Board) -> None:
    """Rubriques, corps complet, références reliées, texte échappé, clos masqués."""
    blocking = board.add("task", "Double empilement", body="Voir #2 et #99.\nLigne 2",
                         category="code", blocking=True, paths=["lib/a.py"],
                         acceptance="Chaque pose une fois")
    deferred = board.add("deferred", "Seuil <script>alert(1)</script>", paths=["lib/b.py"])
    board.send("claude/doc-writer", "request", "À documenter", item=deferred)
    closed = board.add("task", "Ancienne tâche")
    board.done(closed, "fait")

    page = html_view.render(board)

    assert page.index('id="bloquants"') < page.index('id="differes"')
    assert f'id="item-{blocking}"' in page and f'id="item-{closed}"' not in page
    assert "Voir <a href=\"#item-2\">#2</a> et #99.\nLigne 2" in page
    assert "Chaque pose une fois" in page and "À documenter" in page
    assert "&lt;script&gt;" in page and "<script>alert" not in page
    assert "Historique (" in page and "<code>lib/a.py</code>" in page
    assert 'id="clos"' in html_view.render(board, include_closed=True)


def test_items_touching_current_changes_are_flagged(board: Board) -> None:
    """Différé couvrant un fichier modifié : rubrique dédiée et badge."""
    kept = board.add("deferred", "Lié", paths=["lib/"])
    other = board.add("deferred", "Indépendant", paths=["docs/x.md"])

    page = html_view.render(board, changed=["lib/a.py"], base="abcdef1234567890")

    section = page[page.index('id="differes-retenus"'):page.index('id="differes"')]
    assert f'id="item-{kept}"' in section and f'id="item-{other}"' not in section
    assert "touche les modifications en cours" in section and "abcdef123456" in page


def test_decisions_and_handoffs_are_visible_by_default(board: Board) -> None:
    """Consignées (``recorded``), elles ont leur rubrique sans ``--all`` et sont citables."""
    decision = board.add("decision", "Rejet 3/5")
    handoff = board.add("handoff", "Reprise")
    task = board.add("task", f"Voir #{decision}", paths=["docs/a#b.md"])

    page = html_view.render(board, link_root="..")

    decisions = page[page.index('id="decisions"'):page.index('id="passations"')]
    assert f'id="item-{decision}"' in decisions and "consigné" in decisions
    assert f'id="item-{handoff}"' in page[page.index('id="passations"'):]
    assert f'<a href="#item-{decision}">#{decision}</a>' in page and 'id="clos"' not in page
    assert 'href="../docs/a%23b.md"' in page and f'id="item-{task}"' in page


def test_write_defaults_to_project_tmp_with_relative_links(board: Board, repo: Repo,
                                                         monkeypatch: pytest.MonkeyPatch,
                                                         tmp_path: Path) -> None:
    """Page dans tmp/board/ du dépôt, fichiers reliés depuis la page, base détectée."""
    board.add("deferred", "Lié", paths=["lib/a.py"])
    monkeypatch.chdir(tmp_path)

    path = html_view.write(repo, board)

    assert path == repo.root / html_view.DEFAULT_OUTPUT
    page = path.read_text(encoding="utf-8")
    assert 'href="../../lib/a.py"' in page and "touche les modifications en cours" in page
    custom = html_view.write(repo, board, Path("sortie/tableau.html"), include_closed=True)
    assert custom == tmp_path / "sortie/tableau.html" and custom.is_file()
    assert not [p for p in custom.parent.iterdir() if p != custom]
    umask = os.umask(0)
    os.umask(umask)
    assert custom.stat().st_mode & 0o777 == 0o666 & ~umask


def test_failed_write_leaves_no_temporary_file(board: Board, repo: Repo,
                                               monkeypatch: pytest.MonkeyPatch) -> None:
    """Un échec de remplacement garde l'ancienne page et supprime le fichier temporaire."""
    target = repo.root / "vue.html"
    target.write_text("ancienne", encoding="utf-8")

    def refuse(self: Path, other: Path) -> Path:
        raise OSError("disque plein")

    monkeypatch.setattr(Path, "replace", refuse)
    with pytest.raises(OSError, match="disque plein"):
        html_view.write(repo, board, target)
    assert target.read_text(encoding="utf-8") == "ancienne"
    assert sorted(p.name for p in repo.root.glob("*vue.html*")) == ["vue.html"]
