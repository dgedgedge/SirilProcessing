"""Tableau lisible au format HTML : page autonome, sans ressource externe.

Chaque élément est détaillé (corps complet, critère, preuve, fichiers, messages,
historique) et rangé par rubrique. Les éléments dont les fichiers touchent les
modifications depuis le dernier commit consolidé sont signalés : ce sont les
différés que ``gate standard`` retient. Voir ``docs/agents/BOARD.md``.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable
import html
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import time
from urllib.parse import quote

from .repo import Repo, RepoError, matches
from .store import ACTIVE, Board

DEFAULT_OUTPUT = "tmp/board/board.html"  # relatif à la racine du dépôt
_REFERENCE = re.compile(r"(?<![\w&/])#(\d+)\b")  # « #123 », pas une ancre d'URL
STATUS_LABELS = {"open": "ouvert", "in_progress": "en cours", "blocked": "bloqué",
                 "changes_requested": "corrections demandées", "done": "terminé",
                 "abandoned": "abandonné", "recorded": "consigné"}
# Décisions et passations sont consignées (``recorded``) sans jamais être actives :
# elles restent visibles par défaut, à côté des éléments actifs.
VISIBLE = (*ACTIVE, "recorded")
KIND_LABELS = {"task": "tâche", "deferred": "différé", "review": "relecture",
               "decision": "décision", "handoff": "passation"}

Row = sqlite3.Row
Rule = Callable[[Row, bool], bool]
# Rubriques dans l'ordre d'affichage ; un élément va dans la première qui l'accepte.
# Le booléen indique si l'élément touche les modifications en cours.
SECTIONS: tuple[tuple[str, str, Rule], ...] = (
    ("bloquants", "Bloquants", lambda r, t: bool(r["blocking"]) and r["status"] in ACTIVE),
    ("relectures", "Relectures ouvertes",
     lambda r, t: r["kind"] == "review" and r["status"] in ACTIVE),
    ("en-cours", "Tâches en cours",
     lambda r, t: r["kind"] == "task" and r["status"] in ACTIVE and r["status"] != "open"),
    ("taches", "Tâches ouvertes", lambda r, t: r["kind"] == "task" and r["status"] == "open"),
    ("differes-retenus", "Différés liés aux modifications en cours",
     lambda r, t: r["kind"] == "deferred" and r["status"] in ACTIVE and t),
    ("differes", "Autres différés", lambda r, t: r["kind"] == "deferred" and r["status"] in ACTIVE),
    ("decisions", "Décisions", lambda r, t: r["kind"] == "decision" and r["status"] in VISIBLE),
    ("passations", "Passations", lambda r, t: r["kind"] == "handoff" and r["status"] in VISIBLE),
    ("clos", "Clos", lambda r, t: r["status"] not in VISIBLE),
)


def _text(value: str, known: set[int]) -> str:
    """Échappe un texte et relie les références ``#N`` aux éléments présents."""
    escaped = html.escape(value)
    return _REFERENCE.sub(
        lambda m: f'<a href="#item-{m[1]}">#{m[1]}</a>' if int(m[1]) in known else m[0],
        escaped)


def _time(value: str) -> str:
    """``2026-12-10T08:31:14Z`` → ``2026-12-10 08:31 UTC``."""
    return value.replace("T", " ")[:16] + " UTC" if value else ""


def _paths(paths: Iterable[str], link_root: str | None) -> str:
    """Liste de fichiers, cliquables quand la racine du dépôt est connue."""
    items = []
    for path in paths:
        label = html.escape(path)
        if link_root is not None and "*" not in path:
            href = html.escape(quote(f"{link_root}/{path}".lstrip("/")), quote=True)
            items.append(f'<li><a href="{href}"><code>{label}</code></a></li>')
        else:
            items.append(f"<li><code>{label}</code></li>")
    return f'<ul class="paths">{"".join(items)}</ul>' if items else ""


def _event(row: Row, known: set[int]) -> str:
    """Une ligne d'historique ; le détail JSON est développé en clé : valeur."""
    try:
        detail = json.loads(row["detail"] or "{}")
    except ValueError:
        detail = {"détail": row["detail"]}
    fields = "".join(
        f"<dt>{html.escape(str(key))}</dt><dd>{_text(str(value), known)}</dd>"
        for key, value in (detail.items() if isinstance(detail, dict) else [("détail", detail)]))
    return (f'<li><span class="when">{_time(row["ts"])}</span> '
            f'<b>{html.escape(row["action"])}</b> par {html.escape(row["actor"])}'
            f'{f"<dl>{fields}</dl>" if fields else ""}</li>')


def _card(row: Row, touched: bool, history: list[Row], messages: list[Row],
          known: set[int], link_root: str | None) -> str:
    """Fiche complète d'un élément."""
    badges = [f'<span class="badge kind">{KIND_LABELS.get(row["kind"], row["kind"])}</span>',
              f'<span class="badge">{html.escape(row["category"])}</span>',
              f'<span class="badge status-{row["status"]}">'
              f'{STATUS_LABELS.get(row["status"], row["status"])}</span>']
    if row["blocking"]:
        badges.append('<span class="badge blocking">bloquant</span>')
    if touched:
        badges.append('<span class="badge touched">touche les modifications en cours</span>')
    meta = [f"auteur {html.escape(row['author'])}"]
    if row["assignee"]:
        meta.append(f"pris par {html.escape(row['assignee'])}")
    if row["parent"]:
        meta.append(f"parent {_text('#' + str(row['parent']), known)}")
    meta += [f"branche {html.escape(row['branch'] or '—')}", f"créé {_time(row['created'])}",
             f"modifié {_time(row['updated'])}"]
    if row["rounds"]:
        meta.append(f"{row['rounds']} cycle(s) de relecture")
    blocks = []
    for field, label in (("body", "Détail"), ("acceptance", "Critère de clôture"),
                         ("evidence", "Preuve ou motif")):
        if row[field]:
            blocks.append(f'<h4>{label}</h4><div class="text">{_text(row[field], known)}</div>')
    paths = _paths(json.loads(row["paths"] or "[]"), link_root)
    if paths:
        blocks.append(f"<h4>Fichiers</h4>{paths}")
    if messages:
        blocks.append("<h4>Messages</h4><ul class=\"messages\">" + "".join(
            f'<li><span class="when">{_time(m["ts"])}</span> {html.escape(m["type"])} '
            f'{html.escape(m["sender"])} → {html.escape(m["recipient"])}'
            f'{"" if m["acked"] else " <b>(non traité)</b>"} : '
            f'<div class="text">{_text(m["body"], known)}</div></li>' for m in messages) + "</ul>")
    if history:
        blocks.append(f"<details><summary>Historique ({len(history)} événements)</summary>"
                      f'<ul class="history">{"".join(_event(e, known) for e in history)}</ul>'
                      "</details>")
    return (f'<article class="card" id="item-{row["id"]}">'
            f'<h3><a class="anchor" href="#item-{row["id"]}">#{row["id"]}</a> '
            f'{html.escape(row["title"])}</h3>'
            f'<p class="badges">{" ".join(badges)}</p>'
            f'<p class="meta">{" · ".join(meta)}</p>{"".join(blocks)}</article>')


def render(board: Board, *, include_closed: bool = False,
           changed: Iterable[str] = (), base: str = "",
           link_root: str | None = None) -> str:
    """Construit la page HTML du tableau.

    Parameters
    ----------
    board : Board
        Tableau lu, sans écriture.
    include_closed : bool
        Ajoute les éléments terminés et abandonnés.
    changed : iterable of str
        Fichiers modifiés depuis ``base`` : un élément dont les chemins en
        couvrent un est signalé.
    base : str
        Révision de référence affichée.
    link_root : str, optional
        Préfixe des liens vers les fichiers (chemin relatif de la page vers la
        racine du dépôt) ; ``None`` : fichiers non cliquables.

    Returns
    -------
    str
        Document HTML complet.
    """
    rows = board.items(limit=100_000)
    if not include_closed:
        rows = [r for r in rows if r["status"] in VISIBLE]
    known = {r["id"] for r in rows}
    changed = list(changed)
    history: dict[int, list[Row]] = {}
    for event in board.log(limit=1_000_000):
        if event["item"] in known:
            history.setdefault(event["item"], []).append(event)
    messages: dict[int, list[Row]] = {}
    for message in reversed(board.messages(pending=False, limit=1_000_000)):
        if message["item"] in known:
            messages.setdefault(message["item"], []).append(message)
    grouped: dict[str, list[tuple[Row, bool]]] = {key: [] for key, _, _ in SECTIONS}
    for row in rows:
        touched = bool(changed) and any(matches(f, json.loads(row["paths"] or "[]"))
                                        for f in changed)
        key = next(key for key, _, rule in SECTIONS if rule(row, touched))
        grouped[key].append((row, touched))

    summary, sections = [], []
    for key, label, _ in SECTIONS:
        entries = grouped[key]
        if not entries:
            continue
        summary.append(f'<li><a href="#{key}">{label}</a> ({len(entries)})</li>')
        index = "".join(
            f'<tr><td><a href="#item-{r["id"]}">#{r["id"]}</a></td>'
            f'<td>{KIND_LABELS.get(r["kind"], r["kind"])}</td>'
            f'<td>{STATUS_LABELS.get(r["status"], r["status"])}</td>'
            f"<td>{html.escape(r['title'])}</td></tr>" for r, _ in entries)
        cards = "".join(_card(r, t, history.get(r["id"], []), messages.get(r["id"], []),
                              known, link_root) for r, t in entries)
        sections.append(f'<section id="{key}"><h2>{label} ({len(entries)})</h2>'
                        f'<table class="index"><thead><tr><th>N°</th><th>Type</th>'
                        f"<th>Statut</th><th>Titre</th></tr></thead><tbody>{index}</tbody>"
                        f"</table>{cards}</section>")
    scope = "tous les éléments" if include_closed else "éléments actifs"
    reference = (f" · modifications comparées à <code>{html.escape(base[:12])}</code>"
                 f" ({len(changed)} fichiers)" if base else "")
    generated = time.strftime("%Y-%m-%d %H:%M", time.localtime())
    body = "".join(sections) or "<p>Aucun élément.</p>"
    return f"""<!DOCTYPE html>
<html lang="fr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Tableau — {html.escape(board.path.parent.name)}</title>
<style>{_STYLE}</style></head><body>
<header><h1>Tableau des agents — {html.escape(board.path.parent.name)}</h1>
<p class="meta">Généré le {generated} · {len(rows)} {scope}{reference}</p>
<input id="filter" type="search" placeholder="Filtrer (texte, n°, fichier…)" autofocus>
<nav><ul>{"".join(summary)}</ul></nav></header>
<main>{body}</main>
<script>{_SCRIPT}</script></body></html>
"""


def write(repo: Repo, board: Board, output: Path | None = None, *,
          include_closed: bool = False) -> Path:
    """Écrit la page et retourne son chemin.

    Parameters
    ----------
    repo : Repo
        Dépôt : base consolidée, fichiers modifiés, liens relatifs.
    board : Board
        Tableau lu.
    output : pathlib.Path, optional
        Fichier produit ; défaut ``tmp/board/board.html`` sous la racine.
    include_closed : bool
        Ajoute les éléments clos.

    Raises
    ------
    OSError
        Écriture impossible.
    """
    path = Path(output) if output else repo.root / DEFAULT_OUTPUT
    path = path if path.is_absolute() else Path.cwd() / path
    try:
        base = repo.base()
        changed = list(repo.changes(base))
    except RepoError:
        base, changed = "", []
    link_root = Path(os.path.relpath(repo.root, path.parent)).as_posix()
    page = render(board, include_closed=include_closed, changed=changed, base=base,
                  link_root=link_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent,
                                     prefix=f".{path.name}.", delete=False) as stream:
        temporary = Path(stream.name)
    try:
        temporary.write_text(page, encoding="utf-8")
        umask = os.umask(0)
        os.umask(umask)
        temporary.chmod(0o666 & ~umask)  # droits d'un fichier ordinaire, pas 0600
        temporary.replace(path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    return path


_STYLE = """
:root{color-scheme:light dark;--bg:#fbfbfa;--fg:#1d1d1f;--muted:#6b6b70;--card:#fff;
--line:#e3e3e6;--accent:#2f5fb3;--warn:#b3261e;--ok:#2e7d32;--hl:#8a5a00}
@media (prefers-color-scheme:dark){:root{--bg:#161618;--fg:#e8e8ea;--muted:#9a9aa1;
--card:#202023;--line:#333338;--accent:#8fb3ff;--warn:#ff8a80;--ok:#81c784;--hl:#ffcc66}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);
font:15px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif}
header,main{max-width:980px;margin:0 auto;padding:0 20px}
header{padding-top:24px}h1{font-size:1.5rem;margin:0 0 4px}
h2{font-size:1.2rem;margin:36px 0 10px;padding-bottom:6px;border-bottom:2px solid var(--line)}
h3{font-size:1.05rem;margin:0 0 6px}h4{font-size:.85rem;margin:14px 0 4px;
color:var(--muted);text-transform:uppercase;letter-spacing:.04em}
a{color:var(--accent)}.meta,.when{color:var(--muted);font-size:.85rem}
#filter{width:100%;padding:8px 10px;margin:12px 0;border:1px solid var(--line);
border-radius:6px;background:var(--card);color:var(--fg);font:inherit}
nav ul{list-style:none;padding:0;display:flex;flex-wrap:wrap;gap:6px 16px}
table.index{width:100%;border-collapse:collapse;margin-bottom:14px;font-size:.9rem}
.index th,.index td{text-align:left;padding:4px 8px;border-bottom:1px solid var(--line);
vertical-align:top}.index td:first-child{white-space:nowrap}
.card{background:var(--card);border:1px solid var(--line);border-radius:8px;
padding:14px 18px;margin:12px 0}.card:target{outline:2px solid var(--accent)}
.anchor{text-decoration:none}.badges{margin:0 0 4px}
.badge{display:inline-block;font-size:.75rem;padding:1px 8px;border-radius:10px;
border:1px solid var(--line);margin-right:4px}.badge.kind{font-weight:600}
.badge.blocking,.badge.status-blocked,.badge.status-changes_requested{color:var(--warn);
border-color:var(--warn)}.badge.status-done{color:var(--ok);border-color:var(--ok)}
.badge.touched{color:var(--hl);border-color:var(--hl)}
.text{white-space:pre-wrap;overflow-wrap:anywhere}
ul.paths{margin:0;padding-left:18px;columns:2;font-size:.85rem}
ul.history,ul.messages{padding-left:18px;font-size:.85rem}
dl{display:grid;grid-template-columns:max-content 1fr;gap:2px 10px;margin:4px 0 8px}
dt{color:var(--muted)}dd{margin:0;white-space:pre-wrap;overflow-wrap:anywhere}
code{font-size:.85em}.hidden{display:none}
"""

_SCRIPT = """
const filter=document.getElementById('filter');
filter.addEventListener('input',()=>{const q=filter.value.trim().toLowerCase();
document.querySelectorAll('section').forEach(s=>{let shown=0;
s.querySelectorAll('.card').forEach(c=>{const hit=!q||c.textContent.toLowerCase().includes(q);
c.classList.toggle('hidden',!hit);
const row=s.querySelector('a[href="#'+c.id+'"]');if(row)row.closest('tr').classList.toggle('hidden',!hit);
if(hit)shown++;});s.classList.toggle('hidden',shown===0);});});
"""
