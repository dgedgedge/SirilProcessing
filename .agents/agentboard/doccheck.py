"""Contrôles documentaires différentiels : liens, ancres, chemins et options.

Limites : seules les références littérales sont vues. L'exactitude des
affirmations et des valeurs par défaut relève de la relecture.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from functools import lru_cache
import html
from pathlib import Path
import re
import unicodedata
from urllib.parse import unquote, urlsplit

from .repo import Repo

_FENCE = re.compile(r"^(\s*)(`{3,}|~{3,}).*?^\1\2\s*$", re.M | re.S)
_CODE = re.compile(r"`[^`\n]*`")
_LINK = re.compile(r"\]\(\s*<?([^)\s>]+)")
_HREF = re.compile(r"""<(?:a|img)\b[^>]*?\b(?:href|src)=["']([^"']+)""", re.I)
_ID = re.compile(r"""\b(?:id|name)=["']([^"']+)""")
_HEADING = re.compile(r"^#{1,6}\s+(.+?)\s*#*\s*$", re.M)
_PATH = re.compile(r"(?<![\w./-])((?:bin|lib|tests|\.agents)/[\w./-]+\.(?:py|sh|toml))\b")
_OPTION = re.compile(r"(?<![\w-])(--[a-z][a-z0-9]*(?:-[a-z0-9]+)*)(?![\w-])")
_DECLARED = re.compile(r"""add_argument\(\s*(?:["']-\w["']\s*,\s*)?["'](--[a-z][\w-]*)["']""")


def slug(text: str) -> str:
    """Calcule l'ancre d'un titre comme ``slugify_unicode`` de Python-Markdown."""
    text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = html.unescape(re.sub(r"<[^>]+>", "", text)).replace("`", "")
    text = re.sub(r"[^\w\s-]", "", unicodedata.normalize("NFKC", text)).strip().lower()
    return re.sub(r"[-\s]+", "-", text)


@lru_cache(maxsize=None)
def anchors(path: Path) -> frozenset[str]:
    """Ancres explicites et titres d'une page, doublons numérotés compris."""
    text = path.read_text(encoding="utf-8", errors="replace")
    found = set(_ID.findall(text))
    seen: dict[str, int] = {}
    for title in _HEADING.findall(_FENCE.sub("", text)):
        name = slug(title)
        count = seen.get(name, 0)
        seen[name] = count + 1
        found.add(name if not count else f"{name}_{count}")
    return frozenset(found)


def check_pages(repo: Repo, pages: Iterable[str]) -> list[str]:
    """Contrôle les liens locaux, ancres, chemins de code et options cités.

    Returns
    -------
    list of str
        Anomalies ``page: description``.
    """
    anchors.cache_clear()
    known = _known_options(repo)
    faults: list[str] = []
    for page in pages:
        source = repo.root / page
        text = source.read_text(encoding="utf-8", errors="replace")
        prose = _CODE.sub("", _FENCE.sub("", text))
        for raw in _LINK.findall(prose) + _HREF.findall(prose):
            link = urlsplit(html.unescape(raw))
            if link.scheme or link.netloc:
                continue
            target = (source.parent / unquote(link.path)).resolve() if link.path else source
            if not target.exists():
                faults.append(f"{page}: lien cassé {raw}")
            elif link.fragment and target.suffix == ".md":
                if unquote(link.fragment) not in anchors(target):
                    faults.append(f"{page}: ancre absente {raw}")
        faults += [f"{page}: {fault}" for fault in _references(repo, page, text, known)]
    return faults


def _references(repo: Repo, page: str, text: str, known: Callable[[str], bool]) -> list[str]:
    """Chemins de code inexistants et options inconnues cités par un texte."""
    faults = [f"chemin inexistant {path}" for path in sorted(set(_PATH.findall(text)))
              if not (repo.root / path).exists()]
    if page.startswith(("docs/scripts/", "docs/agents/")):
        # Commandes externes, exemples déclarant leurs options, options retirées.
        own = "\n".join(line for line in text.splitlines()
                        if "python -m " not in line and "add_argument(" not in line
                        and "ancienne option" not in line)
        faults += [f"option inconnue {option}"
                   for option in sorted(set(_OPTION.findall(own))) if not known(option)]
    return faults


def unknown_references(repo: Repo, page: str, text: str) -> list[str]:
    """Références inconnues d'un texte proposé pour une page."""
    return [fault.rpartition(" ")[2] for fault in _references(repo, page, text, _known_options(repo))]


def section_span(text: str, heading: str) -> tuple[int, int]:
    """Bornes d'une section Markdown, sous-sections comprises.

    Parameters
    ----------
    text : str
        Page complète ; les titres des blocs de code sont ignorés.
    heading : str
        Texte du titre, sans les ``#``.

    Returns
    -------
    tuple of (int, int)
        Début et fin, ou ``(-1, -1)`` si le titre est absent ou ambigu.
    """
    masked = _FENCE.sub(lambda m: re.sub(r"[^\n]", " ", m.group()), text)
    heads = [(m.start(), len(m.group(1)), m.group(2).strip())
             for m in re.finditer(r"^(#{1,6})\s+(.+?)\s*#*\s*$", masked, re.M)]
    hits = [i for i, head in enumerate(heads) if head[2] == heading.strip()]
    if len(hits) != 1:
        return -1, -1
    start, level, _ = heads[hits[0]]
    for offset, other, _ in heads[hits[0] + 1:]:
        if other <= level:
            return start, offset
    return start, len(text)


def _known_options(repo: Repo) -> Callable[[str], bool]:
    """Retourne un test d'existence d'option.

    Une option est connue si elle figure dans une source, ou si son nom de
    paramètre y figure : les options des composants sont construites à partir
    de ces noms, avec les préfixes ``enable-``, ``disable-`` et ``no-``.
    """
    literal: set[str] = set()
    words: set[str] = set()
    for path in repo.files():
        if path.endswith((".py", ".sh", ".yml", ".toml")) or path == ".agents/bin/board":
            text = (repo.root / path).read_text(encoding="utf-8", errors="replace")
            literal.update(_OPTION.findall(text))
            words.update(re.findall(r"\b[a-z]\w*_\w+\b", text))

    def known(option: str) -> bool:
        stem = re.sub(r"^--(?:no-|enable-|disable-)?", "", option)
        return (option in literal or "--" + stem in literal
                or option[2:].replace("-", "_") in words or stem.replace("-", "_") in words)

    return known


def undocumented_options(repo: Repo, sources: Sequence[str], base: str) -> list[str]:
    """Options ajoutées depuis ``base`` et citées dans aucune page de ``docs/``."""
    if not sources:
        return []
    documented: set[str] = set()
    for page in repo.files():
        if page.startswith("docs/") and page.endswith(".md"):
            text = (repo.root / page).read_text(encoding="utf-8", errors="replace")
            documented.update(_OPTION.findall(text))
    missing = []
    for path in sources:
        new = set(_DECLARED.findall((repo.root / path).read_text(encoding="utf-8", errors="replace")))
        old = set(_DECLARED.findall(repo.git("show", f"{base}:{path}", check=False)))
        missing += [f"{option} ({path})" for option in sorted(new - old - documented)]
    return missing
