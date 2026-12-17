"""Interface en ligne de commande ; aucune commande n'appelle de LLM."""
from __future__ import annotations

import argparse
from collections.abc import Sequence
from datetime import datetime
import json
import os
from pathlib import Path
import sqlite3
import sys

from . import bench, codex, engine, html_view, mcp, review_codex, views
from .checks import MODES, Checks
from .delegate import Delegation, Request, report as delegation_report
from .doccheck import check_pages
from .repo import Repo, RepoError
from .store import (CATEGORIES, KINDS, MESSAGE_TYPES, OUTCOMES, STATUSES, USER, Board,
                    BoardError, data_dir)
from .usage import report

IMPACT_LIMIT = 12  # noms affichés par rubrique, pour un agent
# Variables posées par un éditeur dans tous ses terminaux, session d'agent ou
# non : l'extension GitHub Copilot de VS Code ajoute COPILOT_DEBUG_NONCE.
EDITOR_VARIABLES = frozenset({"COPILOT_DEBUG_NONCE"})


def agent_name() -> str:
    """Assistant détecté par l'environnement, ou chaîne vide.

    Les variables de ``EDITOR_VARIABLES`` sont ignorées : elles ne distinguent
    pas un agent de l'utilisateur dans un terminal de l'éditeur.
    """
    names = [k for k in os.environ if k not in EDITOR_VARIABLES]
    if os.environ.get("CLAUDECODE"):
        return "claude"
    if any(k.startswith("CODEX_") for k in names):
        return "codex"
    if any(k.startswith("COPILOT_") for k in names):
        return "copilot"
    return ""


def parser() -> argparse.ArgumentParser:
    """Construit l'analyseur des sous-commandes."""
    main_parser = argparse.ArgumentParser(
        prog="board", description="Tableau inter-agents : états, messages, contrôles.")
    main_parser.add_argument(
        "--actor", help="identité (défaut : BOARD_ACTOR, assistant détecté, ou user)")
    sub = main_parser.add_subparsers(dest="command", required=True)

    def command(name: str, text: str) -> argparse.ArgumentParser:
        return sub.add_parser(name, help=text, description=text)

    p = command("resume", "état de reprise")
    p.add_argument("--role", default="")
    p = command("list", "lister les éléments")
    p.add_argument("--kind", choices=KINDS)
    p.add_argument("--status", choices=STATUSES)
    p.add_argument("--all", action="store_true", help="inclure les éléments clos")
    p.add_argument("--json", action="store_true")
    p = command("show", "détail et historique d'un élément")
    p.add_argument("id", type=int)
    p = command("html", "page HTML détaillée et lisible du tableau")
    p.add_argument("--output", type=Path,
                   help=f"fichier produit (défaut : {html_view.DEFAULT_OUTPUT})")
    p.add_argument("--all", action="store_true", help="inclure les éléments clos")
    p = command("log", "journal d'audit")
    p.add_argument("--since", default="", help="date ISO, ex. 2026-11-29")
    p.add_argument("--item", type=int)
    p.add_argument("--limit", type=int, default=50)
    p = command("messages", "messages")
    p.add_argument("--role")
    p.add_argument("--all", action="store_true", help="inclure les messages traités")
    p = command("add", "créer un élément")
    p.add_argument("kind", choices=KINDS)
    p.add_argument("title")
    p.add_argument("--body", default="")
    p.add_argument("--category", choices=CATEGORIES, default="other")
    p.add_argument("--paths", nargs="+", default=[])
    p.add_argument("--assignee", default="")
    p.add_argument("--acceptance", default="")
    p.add_argument("--parent", type=int)
    p.add_argument("--blocking", action="store_true")
    p = command("update", "modifier un élément actif")
    p.add_argument("id", type=int)
    p.add_argument("--status", choices=("open", "in_progress", "blocked"))
    p.add_argument("--assignee")
    p.add_argument("--note", default="")
    p.add_argument("--paths", nargs="+")
    for name, text, option in (("done", "clore avec une preuve", "--evidence"),
                               ("abandon", "abandonner avec un motif", "--reason")):
        p = command(name, text)
        p.add_argument("id", type=int)
        p.add_argument(option, dest="text", required=True)
    p = command("verdict", "rendre un verdict de relecture")
    p.add_argument("id", type=int)
    p.add_argument("choice", choices=("approve", "changes"))
    p.add_argument("--evidence", required=True)
    p = command("review-codex", "confier une relecture à Codex (ChatGPT) ; code 3 : "
                                "l'assistant applique le rôle")
    p.add_argument("id", type=int)
    p.add_argument("--role", default=review_codex.ROLES[0], choices=review_codex.ROLES)
    p.add_argument("--base", default="", help="référence des différences (défaut : dernier "
                                              "commit sans préfixe wip:)")
    p = command("send", "envoyer un message")
    p.add_argument("to")
    p.add_argument("type", choices=MESSAGE_TYPES)
    p.add_argument("body")
    p.add_argument("--item", type=int)
    p = command("ack", "marquer un message comme traité")
    p.add_argument("id", type=int)
    p = command("impact", "fichiers, tests, pages et différés concernés")
    p.add_argument("--base", help="référence (défaut : dernier commit sans préfixe wip:)")
    p.add_argument("--staged", action="store_true", help="contrôler l'index")
    p.add_argument("--full", action="store_true", help="listes complètes")
    p = command("verify", "exécuter un contrôle déclaré, ou réutiliser son succès")
    p.add_argument("name")
    p.add_argument("--force", action="store_true", help="ne pas réutiliser")
    p.add_argument("--base")
    p.add_argument("--staged", action="store_true", help="changements de l'index")
    p = command("gate", "vérifier les conditions d'un commit")
    p.add_argument("mode", choices=MODES)
    p.add_argument("--staged", action="store_true", help="contrôler l'index")
    p.add_argument("--base")
    p.add_argument("--waive", action="append", default=[], metavar="CONDITION=MOTIF")
    p = command("doccheck", "contrôler les pages modifiées, ou celles indiquées")
    p.add_argument("pages", nargs="*")
    p.add_argument("--all", action="store_true", help="toutes les pages")
    p = command("delegate", "confier une tâche au moteur prévu par la politique")
    p.add_argument("task")
    p.add_argument("--paths", nargs="+", default=[], help="fichiers, ou fichier.py::fonction")
    p.add_argument("--text", default="", help="demande")
    p.add_argument("--target", default="", help="titre de section")
    p.add_argument("--base", default="", help="référence du diff (défaut : HEAD)")
    p.add_argument("--staged", action="store_true", help="diff de l'index")
    p.add_argument("--item", type=int)
    p.add_argument("--trial", action="store_true", help="ignorer l'évaluation préalable")
    p = command("apply", "écrire une production locale dans l'arbre de travail")
    p.add_argument("run", type=int)
    p.add_argument("--target", default="", help="fichier de tests à créer")
    p = command("outcome", "enregistrer l'usage d'une production locale")
    p.add_argument("run", type=int)
    p.add_argument("choice", choices=OUTCOMES)
    p.add_argument("--note", default="")
    command("pending", "reprendre les délégations différées")
    p = command("runs", "délégations, ou détail de l'une")
    p.add_argument("id", nargs="?", type=int)
    p.add_argument("--limit", type=int, default=20)
    p = command("delegation", "bilan des délégations")
    p.add_argument("--days", type=int, default=30)
    p = command("bench", "évaluer le moteur local et valider des tâches")
    p.add_argument("tasks", nargs="*", help="tâches, ou performance ; défaut : tout")
    p.add_argument("--details", action="store_true", help="montrer chaque production")
    command("gpu", "état du moteur local et de la réservation GPU")
    p = command("usage", "tokens consommés, d'après les journaux locaux")
    p.add_argument("--days", type=int, default=7)
    p = command("backup", "copier la base")
    p.add_argument("target", nargs="?", type=Path)
    command("where", "chemin de la base")
    command("mcp", "serveur MCP stdio")
    return main_parser


def run(args: argparse.Namespace, repo: Repo) -> int:
    """Exécute une sous-commande et retourne son code de sortie."""
    if args.command == "mcp":
        return mcp.serve(repo)
    if args.command == "usage":
        print(report(repo.root, Path.home(), args.days))
        return 0
    if args.command == "gpu":
        return _gpu(repo)
    if args.command == "doccheck":
        pages = args.pages or [
            f for f in (repo.files() if args.all else repo.changes(repo.base()))
            if f.endswith(".md") and (repo.root / f).is_file()]
        faults = check_pages(repo, pages)
        print("\n".join(faults) or f"OK : {len(pages)} pages")
        return 1 if faults else 0
    detected = agent_name()
    actor = args.actor or os.environ.get("BOARD_ACTOR") or (
        f"{detected}/main" if detected else USER)
    if getattr(args, "trial", False) and detected:
        raise BoardError("--trial est réservé à l'utilisateur")
    if actor == USER and detected:
        raise BoardError(f"user est réservé à l'utilisateur (session {detected} détectée)")
    if args.command == "review-codex":
        outcome = review_codex.run(repo, data_dir(repo.project), args.id, args.role,
                                   args.base)
        print(outcome.text)
        return 0 if outcome.status == "ok" else 3
    board = Board(data_dir(repo.project), actor, "cli", repo.branch)
    return _board_command(args, repo, board)


def _board_command(args: argparse.Namespace, repo: Repo, board: Board) -> int:
    """Sous-commandes qui lisent ou écrivent le tableau."""
    name = args.command
    if name == "where":
        print(board.path, "(lecture seule)" if board.read_only else "")
    elif name == "resume":
        print(views.resume(board, args.role))
    elif name == "list":
        rows = board.items(kind=args.kind, status=args.status,
                           active=not (args.all or args.status or
                                       args.kind in ("decision", "handoff")))
        print(json.dumps([dict(r) for r in rows], ensure_ascii=False, indent=1)
              if args.json else "\n".join(map(views.line, rows)))
    elif name == "show":
        print(views.detail(board.item(args.id)))
        print("\n".join(map(views.event, board.log(item=args.id))))
    elif name == "html":
        print(html_view.write(repo, board, args.output, include_closed=args.all))
    elif name == "log":
        print("\n".join(map(views.event, board.log(args.since, args.item, args.limit))))
    elif name == "messages":
        print("\n".join(map(views.message, board.messages(args.role, not args.all))))
    elif name == "add":
        item = board.add(
            args.kind, args.title, body=args.body, category=args.category,
            paths=args.paths, assignee=args.assignee, acceptance=args.acceptance,
            parent=args.parent, blocking=args.blocking, hashes=repo.hashes(args.paths))
        print(f"#{item}")
    elif name == "update":
        board.update(args.id, status=args.status, assignee=args.assignee,
                     note=args.note, paths=args.paths, hashes=repo.hashes(
                         args.paths or json.loads(board.item(args.id)["paths"])))
    elif name == "done":
        board.done(args.id, args.text)
    elif name == "abandon":
        board.abandon(args.id, args.text)
    elif name == "verdict":
        print(board.verdict(args.id, args.choice == "approve", args.evidence,
                            repo.hashes(json.loads(board.item(args.id)["paths"]))))
    elif name == "send":
        print(f"m{board.send(args.to, args.type, args.body, args.item)}")
    elif name == "ack":
        board.ack(args.id)
    elif name == "backup":
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        target = args.target or board.path.with_name(f"board-{stamp}.db")
        board.backup(target)
        print(target)
    elif name in ("impact", "verify", "gate"):
        return _check_command(args, repo, Checks(repo, board))
    else:
        return _delegation_command(args, repo, board)
    return 0


def _delegation_command(args: argparse.Namespace, repo: Repo, board: Board) -> int:
    """Sous-commandes de délégation."""
    name = args.command
    if name == "outcome":
        board.outcome(args.run, args.choice, args.note)
        return 0
    if name == "delegation":
        print(delegation_report(board, args.days))
        return 0
    if name == "runs":
        if args.id is None:
            print("\n".join(map(views.run, board.runs(limit=args.limit))))
        else:
            row = board.run(args.id)
            print("\n".join(f"{key} : {row[key]}" for key in row.keys() if row[key] not in (None, "")))
            print(f"pièces : {board.path.parent / 'runs' / str(args.id)}")
        return 0
    delegation = Delegation(repo, board)
    if name == "bench":
        return bench.main(delegation, args.tasks, args.details)
    if name == "apply":
        print(delegation.apply(args.run, args.target))
    elif name == "pending":
        print("\n".join(delegation.pending()) or "aucune délégation différée")
    else:
        result = delegation.run(Request(
            task=args.task, paths=tuple(args.paths), text=args.text, target=args.target,
            base=args.base, staged=args.staged, item=args.item), trial=args.trial)
        print(result.text)
    return 0


def _gpu(repo: Repo) -> int:
    """Affiche l'état sans réveiller le modèle."""
    config = engine.load()
    lease = engine.lease_module(repo.root)
    directory = lease.runtime_dir(create=False) if lease else None
    print(f"moteur local : {f'{config.model} ({config.base_url})' if config else 'non configuré'}")
    try:
        remote = codex.load()
        state = f"{remote.model or 'modèle par défaut'} ({remote.binary})" if remote else "désactivé"
    except engine.EngineError as error:
        state = f"configuration invalide : {error}"
    print(f"Codex (contexte envoyé à OpenAI) : {state}")
    if config and lease:
        state = lease.server_sleeping(config.props_url)
        print(f"GPU libéré par le serveur : {'inconnu' if state is None else 'oui' if state else 'non'}")
        print(f"autres processus CUDA : {', '.join(engine.foreign_compute(config.ignore_processes)) or 'aucun'}")
    active = directory is not None and lease is not None and lease.priority_active(directory)
    print(f"traitement prioritaire : {'oui' if active else 'non'}")
    print(f"mémoire GPU utilisée : {engine.gpu_memory_mib() or 'inconnue'} Mio")
    return 0


def _check_command(args: argparse.Namespace, repo: Repo, checks: Checks) -> int:
    """Sous-commandes d'impact, de vérification et de commit."""
    if args.command == "gate":
        waivers = {}
        for text in args.waive:
            key, _, reason = text.partition("=")
            if not reason.strip():
                raise BoardError("dérogation attendue : CONDITION=MOTIF")
            waivers[key] = reason.strip()
        ok, lines = checks.gate(args.mode, staged=args.staged, base=args.base, waivers=waivers)
        print("\n".join(map(str, lines)))
        print("AUTORISÉ" if ok else "REFUSÉ")
        return 0 if ok else 1
    base = args.base or repo.base()
    changed = repo.changes(base, args.staged)
    if args.command == "verify":
        code, text = checks.run(args.name, list(changed), args.force)
        print(text)
        return code
    tests, pages = repo.impact(changed)
    groups = [
        ("modifiés", [f"{code} {path}" for path, code in changed.items()]),
        ("tests concernés", tests),
        ("pages citant un module modifié, inchangées", [p for p in pages if p not in changed]),
        ("relecture code", checks.unreviewed("code", changed)),
        ("relecture doc", checks.unreviewed("doc", changed))]
    limit = None if args.full else IMPACT_LIMIT
    print(f"base {base[:12]}")
    for label, names in groups:
        more = f" … +{len(names) - limit}" if limit and len(names) > limit else ""
        print(f"{label} ({len(names)}) : {' · '.join(names[:limit])}{more}")
    kept, orphan = checks.deferred(list(changed))
    for label, rows in (("différés retenus", kept), ("différés sans modification", orphan)):
        print(f"{label} ({len(rows)})")
        print("".join(f"  {views.line(r)}\n" for r in rows), end="")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    """Point d'entrée ; code 2 pour une erreur d'usage ou d'environnement."""
    args = parser().parse_args(argv)
    try:
        start = Path(__file__).resolve().parents[2] if args.command == "mcp" else Path.cwd()
        return run(args, Repo(start))
    except (BoardError, RepoError, engine.EngineError, OSError, sqlite3.Error) as error:
        print(f"board : {error}", file=sys.stderr)
        return 2
