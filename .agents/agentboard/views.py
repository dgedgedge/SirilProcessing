"""Présentations textuelles compactes, communes à la CLI et à MCP."""
from __future__ import annotations

import json
import sqlite3

from .store import Board

RESUME_LIMIT = 5  # éléments par rubrique ; le reste est compté, pas listé
HANDOFF_CHARS = 900


def line(row: sqlite3.Row) -> str:
    """Résume un élément sur une ligne."""
    flag = " !BLOQUANT" if row["blocking"] else ""
    who = f" @{row['assignee']}" if row["assignee"] else ""
    paths = json.loads(row["paths"])
    files = f" [{', '.join(paths[:3])}{'…' if len(paths) > 3 else ''}]" if paths else ""
    return (f"#{row['id']} {row['kind']}/{row['category']} {row['status']}{flag}"
            f"{who} {row['title']}{files}")


def detail(row: sqlite3.Row) -> str:
    """Développe un élément ; omet les champs vides."""
    parts = [line(row), f"auteur {row['author']} · branche {row['branch']} · "
             f"créé {row['created']} · modifié {row['updated']} · cycles {row['rounds']}"]
    for field, label in (("body", "détail"), ("acceptance", "critère"), ("evidence", "preuve")):
        if row[field]:
            parts.append(f"{label} : {row[field]}")
    paths = json.loads(row["paths"])
    if paths:
        parts.append(f"fichiers : {', '.join(paths)}")
    return "\n".join(parts)


def message(row: sqlite3.Row) -> str:
    """Résume un message."""
    link = f" (#{row['item']})" if row["item"] else ""
    return f"m{row['id']} {row['type']} {row['sender']}→{row['recipient']}{link} : {row['body']}"


def run(row: sqlite3.Row) -> str:
    """Résume une délégation."""
    note = f" — {row['reason']}" if row["reason"] else ""
    return (f"r{row['id']} {row['ts']} {row['task']} [{row['role']}] {row['engine']} "
            f"{row['model']} {row['status']} {row['seconds']:.1f} s "
            f"{row['prompt_tokens'] or '-'}+{row['output_tokens'] or '-'} tok "
            f"{row['outcome'] or 'sans issue'} {row['actor']}{note[:100]}")


def event(row: sqlite3.Row) -> str:
    """Résume un événement d'audit."""
    item = f" #{row['item']}" if row["item"] else ""
    return f"{row['ts']} {row['actor']} ({row['client']}) {row['action']}{item} {row['detail']}"


def resume(board: Board, role: str = "") -> str:
    """Retourne l'état de reprise : bornée, sans historique clos.

    Parameters
    ----------
    board : Board
        Tableau lu.
    role : str
        Destinataire dont les messages en attente sont inclus.
    """
    active = board.items(active=True)
    out = [f"branche {board.branch or '?'} · actifs {len(active)}"]
    last = board.items(kind="handoff", limit=1)
    if last:
        row = last[0]
        text = row["body"][:HANDOFF_CHARS]
        out.append(f"REPRISE #{row['id']} {row['created']} {row['author']} "
                   f"({row['branch']}) {row['title']}" + (f"\n{text}" if text else ""))
    groups = (
        ("BLOQUANTS", lambda r: r["blocking"] or r["status"] == "blocked"),
        ("EN COURS", lambda r: r["status"] == "in_progress"),
        ("RELECTURES", lambda r: r["kind"] == "review"),
        ("TÂCHES", lambda r: r["kind"] == "task"),
        ("DIFFÉRÉS", lambda r: r["kind"] == "deferred"),
    )
    seen: set[int] = set()
    for title, test in groups:
        rows = [r for r in active if r["id"] not in seen and test(r)]
        seen.update(r["id"] for r in rows)
        if rows:
            out.append(f"{title} ({len(rows)})")
            out += [f"  {line(r)}" for r in rows[:RESUME_LIMIT]]
    try:
        pending = len(board.runs(status="deferred"))
    except sqlite3.OperationalError:
        pending = 0  # base antérieure ouverte en lecture seule
    if pending:
        out.append(f"DÉLÉGATIONS DIFFÉRÉES ({pending}) : board pending")
    inbox = board.messages(role or None)
    if inbox:
        out.append(f"MESSAGES ({len(inbox)})")
        out += [f"  {message(r)[:200]}" for r in inbox[:RESUME_LIMIT]]
    return "\n".join(out)
