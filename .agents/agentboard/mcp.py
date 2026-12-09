"""Serveur MCP stdio minimal : quatre outils, réponses bornées.

Le protocole est limité à JSON-RPC 2.0 délimité par des sauts de ligne :
``initialize``, ``ping``, ``tools/list`` et ``tools/call``. Aucune commande
n'est exécutée et aucun fichier du dépôt n'est écrit pour le compte de l'agent ;
``board_delegate`` lit les fichiers désignés et interroge le moteur local.
"""
from __future__ import annotations

from collections.abc import Callable
import json
import sys
from typing import Any, TextIO

from . import views
from .delegate import Delegation, Request
from .repo import Repo
from .store import (CATEGORIES, KINDS, MESSAGE_TYPES, OUTCOMES, STATUSES, USER, Board,
                    BoardError, data_dir)

VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
MAX_CHARS = 4000  # taille maximale d'une réponse transmise à un agent
MAX_LIST = 20

_TEXT = {"type": "string"}
_ID = {"type": "integer"}
_PATHS = {"type": "array", "items": _TEXT}

TOOLS: list[dict[str, Any]] = [
    {"name": "board_resume",
     "description": "État des travaux : reprise, bloquants, tâches, relectures, différés, messages.",
     "annotations": {"readOnlyHint": True, "openWorldHint": False},
     "inputSchema": {"type": "object", "properties": {
         "role": {"type": "string", "description": "limite les messages à ce rôle"}}}},
    {"name": "board_query",
     "description": "Détail d'un élément (id) ou liste filtrée d'éléments ou de messages.",
     "annotations": {"readOnlyHint": True, "openWorldHint": False},
     "inputSchema": {"type": "object", "properties": {
         "id": _ID, "run": {"type": "integer", "description": "production d'une délégation"},
         "offset": _ID, "kind": {"type": "string", "enum": [*KINDS, "message"]},
         "status": {"type": "string", "enum": list(STATUSES)},
         "role": {"type": "string", "description": "destinataire, pour message"}}}},
    {"name": "board_write",
     "description": (
         "Écrit dans le tableau. add(kind,title) ; update(id) ; done(id,text=preuve) ; "
         "abandon(id,text=motif) ; approve|changes(id,text=constat) pour une relecture ; "
         "send(to,type,text,id?) ; ack(id=message) ; outcome(id=délégation,outcome,text=motif)."),
     "annotations": {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False},
     "inputSchema": {"type": "object", "required": ["actor", "action"], "properties": {
         "actor": {"type": "string", "description": "assistant/rôle, ex. codex/main"},
         "action": {"type": "string", "enum": [
             "add", "update", "done", "abandon", "approve", "changes", "send", "ack",
             "outcome"]},
         "outcome": {"type": "string", "enum": list(OUTCOMES)},
         "id": _ID, "kind": {"type": "string", "enum": list(KINDS)},
         "category": {"type": "string", "enum": list(CATEGORIES)},
         "title": _TEXT, "text": _TEXT, "paths": _PATHS, "assignee": _TEXT,
         "acceptance": {"type": "string", "description": "critère de clôture"},
         "parent": _ID, "blocking": {"type": "boolean"},
         "status": {"type": "string", "enum": ["open", "in_progress", "blocked"]},
         "to": _TEXT, "type": {"type": "string", "enum": list(MESSAGE_TYPES)}}}},
    {"name": "board_delegate",
     "description": (
         "Choisit le moteur d'une tâche (sans LLM, Codex, local, distant) et rend une synthèse. "
         "Réponse « remote » : faire la tâche soi-même avec le rôle indiqué. "
         "Tâches : handoff ; commit-message, change-summary (paths?, base?, staged?) ; "
         "analysis (paths, text=question) ; code-prereview (paths) ; doc-prereview "
         "(paths=page puis code) ; doc-draft (paths=page puis code, target=titre, text) ; "
         "test-draft, code-draft (paths, text). paths accepte fichier.py::fonction."),
     "annotations": {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False},
     "inputSchema": {"type": "object", "required": ["actor", "task"], "properties": {
         "actor": _TEXT, "task": _TEXT, "paths": _PATHS, "text": _TEXT, "target": _TEXT,
         "base": _TEXT, "staged": {"type": "boolean"}, "item": _ID}}},
]


class Server:
    """Traite les requêtes d'un client ; ouvre la base à chaque appel.

    Parameters
    ----------
    repo : Repo
        Dépôt dont le tableau est exposé.
    """

    def __init__(self, repo: Repo) -> None:
        self.repo = repo
        self.client = "mcp"

    def _board(self, actor: str) -> Board:
        """Ouvre le tableau ; ``user`` est réservé à la CLI."""
        if actor.strip().lower() == USER or "/" not in actor:
            raise BoardError("actor attendu : assistant/rôle ; user est réservé à la CLI")
        return Board(data_dir(self.repo.project), actor, self.client, self.repo.branch)

    def call(self, name: str, args: dict[str, Any]) -> str:
        """Exécute un outil et retourne son texte."""
        if name == "board_resume":
            return views.resume(self._board("mcp/reader"), str(args.get("role", "")))
        if name == "board_query":
            return self._query(self._board("mcp/reader"), args)
        if name == "board_write":
            return self._write(self._board(_required(args, "actor", str)), args)
        if name == "board_delegate":
            board = self._board(_required(args, "actor", str))
            return Delegation(self.repo, board).run(Request(
                task=_required(args, "task", str), paths=tuple(_paths(args) or ()),
                text=str(args.get("text", "")), target=str(args.get("target", "")),
                base=str(args.get("base", "")), staged=bool(args.get("staged", False)),
                item=args.get("item"))).text
        raise BoardError(f"outil inconnu : {name}")

    def _query(self, board: Board, args: dict[str, Any]) -> str:
        """Lecture détaillée ou liste bornée."""
        if args.get("kind") == "message":
            rows = board.messages(args.get("role"), limit=MAX_LIST)
            return "\n".join(map(views.message, rows)) or "aucun message en attente"
        if "run" in args:
            text = json.dumps(Delegation(self.repo, board).output(_required(args, "run", int)),
                              ensure_ascii=False, indent=1)
            offset = args.get("offset", 0)
            return text[offset:offset + MAX_CHARS]
        if "id" in args:
            return views.detail(board.item(_required(args, "id", int)))
        rows = board.items(kind=args.get("kind"), status=args.get("status"),
                           active="status" not in args and args.get("kind") not in
                           ("decision", "handoff"), limit=MAX_LIST)
        return "\n".join(map(views.line, rows)) or "aucun élément"

    def _write(self, board: Board, args: dict[str, Any]) -> str:
        """Écriture ; réponse réduite à l'identifiant et au statut."""
        action = _required(args, "action", str)
        text = str(args.get("text", ""))
        paths = _paths(args)
        if action == "add":
            item = board.add(
                _required(args, "kind", str), _required(args, "title", str), body=text,
                category=args.get("category", "other"), paths=paths or (),
                assignee=args.get("assignee", ""), acceptance=args.get("acceptance", ""),
                parent=args.get("parent"), blocking=bool(args.get("blocking", False)),
                hashes=self.repo.hashes(paths or ()))
            return f"#{item}"
        if action == "send":
            message = board.send(_required(args, "to", str), args.get("type", "info"),
                                 text, args.get("id"))
            return f"m{message}"
        item = _required(args, "id", int)
        if action == "ack":
            board.ack(item)
            return f"m{item} traité"
        if action == "outcome":
            board.outcome(item, _required(args, "outcome", str), text)
            return f"r{item} {args['outcome']}"
        if action == "update":
            board.update(item, status=args.get("status"), assignee=args.get("assignee"),
                         note=text, paths=paths, hashes=self.repo.hashes(
                             json.loads(board.item(item)["paths"]) if paths is None else paths))
        elif action == "done":
            board.done(item, text)
        elif action == "abandon":
            board.abandon(item, text)
        elif action in ("approve", "changes"):
            board.verdict(item, action == "approve", text,
                          self.repo.hashes(json.loads(board.item(item)["paths"])))
        else:
            raise BoardError(f"action inconnue : {action}")
        return f"#{item} {board.item(item)['status']}"

    def handle(self, request: dict[str, Any]) -> dict[str, Any] | None:
        """Répond à une requête ; ``None`` pour une notification."""
        if "id" not in request:
            return None
        method, params = request.get("method"), request.get("params")
        params = params if isinstance(params, dict) else {}
        reply: dict[str, Any] = {"jsonrpc": "2.0", "id": request["id"]}
        if method == "initialize":
            version = params.get("protocolVersion")
            info = params.get("clientInfo")
            self.client = str(info.get("name", "mcp") if isinstance(info, dict) else "mcp")[:40]
            reply["result"] = {
                "protocolVersion": version if version in VERSIONS else VERSIONS[0],
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "board", "version": "1"}}
        elif method == "ping":
            reply["result"] = {}
        elif method == "tools/list":
            reply["result"] = {"tools": TOOLS}
        elif method == "tools/call":
            arguments = params.get("arguments")
            try:
                text, error = self.call(str(params.get("name")),
                                        arguments if isinstance(arguments, dict) else {}), False
            except BoardError as exc:
                text, error = f"refusé : {exc}", True
            except Exception as exc:  # frontière : une requête n'arrête pas le serveur
                text, error = f"erreur : {type(exc).__name__}: {exc}", True
            if len(text) > MAX_CHARS:
                text = text[:MAX_CHARS] + "\n… tronqué : affiner la requête"
            reply["result"] = {"content": [{"type": "text", "text": text}], "isError": error}
        else:
            reply["error"] = {"code": -32601, "message": f"méthode inconnue : {method}"}
        return reply


def _paths(args: dict[str, Any]) -> list[str] | None:
    """Retourne la liste de chemins, validée, ou ``None``."""
    paths = args.get("paths")
    if paths is not None and not (isinstance(paths, list)
                                  and all(isinstance(p, str) for p in paths)):
        raise BoardError("paths doit être une liste de chaînes")
    return paths


def _required(args: dict[str, Any], name: str, kind: type) -> Any:
    """Retourne un argument obligatoire du type attendu."""
    value = args.get(name)
    if not isinstance(value, kind) or isinstance(value, bool):
        raise BoardError(f"argument {name} obligatoire ({kind.__name__})")
    return value


def serve(repo: Repo, stdin: TextIO = sys.stdin, stdout: TextIO = sys.stdout) -> int:
    """Sert jusqu'à la fermeture de l'entrée standard."""
    handle: Callable[[dict[str, Any]], dict[str, Any] | None] = Server(repo).handle
    for text in stdin:
        if not text.strip():
            continue
        try:
            request = json.loads(text)
            if not isinstance(request, dict):
                raise ValueError("objet attendu")
            reply = handle(request)
        except ValueError as error:
            reply = {"jsonrpc": "2.0", "id": None,
                     "error": {"code": -32700, "message": str(error)}}
        if reply is not None:
            # ASCII : un caractère de substitution isolé ne bloque pas l'écriture.
            stdout.write(json.dumps(reply) + "\n")
            stdout.flush()
    return 0
