"""Consommation de tokens lue dans les journaux locaux des assistants.

Formats internes non garantis par les éditeurs : une évolution peut rendre une
source illisible. Les compteurs sont additionnés, jamais estimés.
"""
from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path


@dataclass
class Usage:
    """Compteurs d'une session ; l'entrée totale inclut les lectures de cache."""

    provider: str
    session: str
    day: str
    requests: int = 0
    total_input: int = 0
    cached: int = 0
    output: int = 0


def _records(path: Path) -> Iterator[dict]:
    """Lit un JSONL en ignorant les lignes incomplètes ou non objet."""
    with path.open(encoding="utf-8", errors="replace") as stream:
        for text in stream:
            try:
                value = json.loads(text)
            except ValueError:
                continue
            if isinstance(value, dict):
                yield value


def claude(root: Path, home: Path) -> list[Usage]:
    """Sessions Claude Code, sous-agents compris, dédoublonnées par message."""
    slug = "".join(c if c.isalnum() else "-" for c in str(root))
    out = []
    for path in sorted((home / ".claude/projects" / slug).rglob("*.jsonl")):
        last: dict[str, tuple[str, dict]] = {}
        for record in _records(path):
            message = record.get("message")
            if isinstance(message, dict) and isinstance(message.get("usage"), dict):
                last[str(message.get("id"))] = (record.get("timestamp", ""), message["usage"])
        if last:
            use = Usage("claude", path.stem, max(d for d, _ in last.values())[:10], len(last))
            for _, data in last.values():
                cached = data.get("cache_read_input_tokens") or 0
                use.cached += cached
                use.total_input += cached + (data.get("input_tokens") or 0) + (
                    data.get("cache_creation_input_tokens") or 0)
                use.output += data.get("output_tokens") or 0
            out.append(use)
    return out


def codex(root: Path, home: Path) -> list[Usage]:
    """Sessions Codex du projet ; additionne la consommation de chaque requête."""
    out = []
    for path in sorted((home / ".codex/sessions").rglob("*.jsonl")):
        use, previous = None, None
        for record in _records(path):
            payload = record.get("payload")
            if not isinstance(payload, dict):
                continue
            if record.get("type") == "session_meta" and use is None:
                if payload.get("cwd") != str(root):
                    break
                use = Usage("codex", str(payload.get("id")), str(record.get("timestamp"))[:10])
            info = payload.get("info")
            if use and payload.get("type") == "token_count" and isinstance(info, dict):
                total, data = info.get("total_token_usage"), info.get("last_token_usage")
                # Le même compteur peut être réémis sans nouvelle requête.
                if not isinstance(data, dict) or total == previous:
                    continue
                previous = total
                use.requests += 1
                use.total_input += data.get("input_tokens") or 0
                use.cached += data.get("cached_input_tokens") or 0
                use.output += data.get("output_tokens") or 0
                use.day = str(record.get("timestamp"))[:10]
        if use and use.requests:
            out.append(use)
    return out


def copilot(root: Path, home: Path) -> list[Usage]:
    """Sessions Copilot (hôte d'agent de VS Code) ayant publié leurs compteurs."""
    out = []
    for path in sorted((home / ".copilot/session-state").glob("*/events.jsonl")):
        use = None
        for record in _records(path):
            data = record.get("data") or {}
            if record.get("type") == "session.start":
                if (data.get("context") or {}).get("cwd") != str(root):
                    break
                use = Usage("copilot", path.parent.name, str(record.get("timestamp"))[:10])
            if use and record.get("type") == "session.usage_record":
                usage = data.get("usage") or {}
                use.requests += 1
                use.total_input += usage.get("inputTokens") or 0
                use.cached += usage.get("cacheReadTokens") or 0
                use.output += usage.get("outputTokens") or 0
                use.day = str(record.get("timestamp"))[:10]
        if use and use.requests:
            out.append(use)
    return out


def report(root: Path, home: Path, days: int) -> str:
    """Tableau par jour et fournisseur sur les ``days`` derniers jours."""
    limit = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d")
    totals: dict[tuple[str, str], list[int]] = {}
    for reader in (claude, codex, copilot):
        for use in reader(root, home):
            if use.day >= limit:
                row = totals.setdefault((use.day, use.provider), [0] * 5)
                for i, value in enumerate((1, use.requests, use.total_input, use.cached, use.output)):
                    row[i] += value
    lines = [f"{'dernier jour':12} {'source':8} {'sessions':>8} {'requêtes':>8} "
             f"{'entrée':>12} {'dont cache':>12} {'sortie':>10}"]
    for (day, provider), row in sorted(totals.items()):
        lines.append(f"{day:12} {provider:8} {row[0]:8} {row[1]:8} {row[2]:12} {row[3]:12} {row[4]:10}")
    lines.append("Une session est comptée à son dernier jour d'activité. Absence de ligne : "
                 "aucun compteur lisible, pas consommation nulle.")
    return "\n".join(lines)
