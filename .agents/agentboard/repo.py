"""Accès Git en lecture, empreintes et analyse d'impact déterministe."""
from __future__ import annotations

import ast
from collections.abc import Iterable, Sequence
from fnmatch import fnmatchcase
import hashlib
from pathlib import Path
import re
import subprocess

WIP_PREFIX = "wip:"  # préfixe des commits de sauvegarde, non consolidés
ABSENT = "absent"
_SOURCES = ("bin/", "lib/", "tests/", ".agents/")
_PY_MENTION = re.compile(r"\b(\w+)\.py\b")


class RepoError(Exception):
    """Commande Git en échec ou répertoire hors dépôt."""


class Repo:
    """Dépôt Git courant ; aucune méthode ne le modifie.

    Parameters
    ----------
    start : pathlib.Path
        Répertoire de départ.

    Raises
    ------
    RepoError
        Si ``start`` n'appartient pas à un dépôt Git.
    """

    def __init__(self, start: Path) -> None:
        self.root = Path(start)
        self.root = Path(self.git("rev-parse", "--show-toplevel").strip())
        common = self.git("rev-parse", "--path-format=absolute", "--git-common-dir")
        # Les worktrees partagent le tableau du dépôt principal.
        self.project = Path(common.strip()).parent.name

    def git(self, *args: str, check: bool = True) -> str:
        """Exécute git et retourne sa sortie standard."""
        result = subprocess.run(["git", "-C", str(self.root), *args], text=True,
                                capture_output=True, errors="surrogateescape")
        if check and result.returncode:
            raise RepoError(f"git {' '.join(args)} : {result.stderr.strip()}")
        return result.stdout

    @property
    def branch(self) -> str:
        """Branche courante, ou chaîne vide si HEAD est détaché."""
        return self.git("branch", "--show-current").strip()

    def base(self) -> str:
        """Retourne le dernier commit consolidé (premier sujet sans ``wip:``)."""
        log = self.git("log", "--first-parent", "--format=%H%x1f%s")
        for entry in log.splitlines():
            sha, _, subject = entry.partition("\x1f")
            if not subject.lower().startswith(WIP_PREFIX):
                return sha
        raise RepoError("aucun commit consolidé")

    def changes(self, base: str, staged: bool = False) -> dict[str, str]:
        """Retourne ``{chemin: A|M|D|T}`` entre ``base`` et l'état retenu.

        Parameters
        ----------
        base : str
            Révision de référence.
        staged : bool
            Compare l'index ; sinon l'arbre de travail et les non suivis.
        """
        # Une révision est une donnée : « --output=x » serait lu comme une option.
        self.git("rev-parse", "--verify", "--end-of-options", f"{base}^{{commit}}")
        args = ["diff", "--name-status", "--no-renames", "-z"]
        if staged:
            args.append("--cached")
        fields = self.git(*args, base, "--").split("\0")
        found = {path: code[0] for code, path in zip(fields[::2], fields[1::2])}
        if not staged:
            for path in self.git("ls-files", "-o", "--exclude-standard", "-z").split("\0"):
                if path:
                    found[path] = "A"
        return dict(sorted(found.items()))

    def files(self) -> list[str]:
        """Liste les fichiers suivis ou non ignorés présents sur disque."""
        names = self.git("ls-files", "-co", "--exclude-standard", "-z").split("\0")
        return sorted({n for n in names if n and (self.root / n).is_file()})

    def digest(self, path: str) -> str:
        """Retourne le SHA-256 du fichier de travail, ou ``absent``."""
        target = self.root / path
        if not target.is_file():
            return ABSENT
        return hashlib.sha256(target.read_bytes()).hexdigest()

    def expand(self, patterns: Iterable[str]) -> list[str]:
        """Développe des motifs ; un chemin exact absent est conservé."""
        known, out = self.files(), []
        for pattern in patterns:
            hits = [f for f in known if matches(f, [pattern])]
            out += hits or ([] if any(c in pattern for c in "*?[") else [pattern])
        return sorted(set(out))

    def hashes(self, patterns: Iterable[str]) -> dict[str, str]:
        """Empreintes des fichiers désignés par des motifs."""
        return {path: self.digest(path) for path in self.expand(patterns)}

    def fingerprint(self, patterns: Sequence[str], exclude: Sequence[str],
                    extra: Sequence[str]) -> str:
        """Combine les contenus retenus et les paramètres d'exécution."""
        digest = hashlib.sha256("\0".join(extra).encode())
        for path in self.files():
            if matches(path, patterns) and not matches(path, exclude):
                digest.update(f"\0{path}\0{self.digest(path)}".encode("utf-8", "surrogateescape"))
        return digest.hexdigest()

    def impact(self, changed: Iterable[str]) -> tuple[list[str], list[str]]:
        """Retourne les tests et pages potentiellement concernés.

        Le graphe suit les imports (``ast``) et les mentions ``nom.py`` dans les
        sources Python de ``bin/``, ``lib/``, ``tests/`` et ``.agents/``,
        transitivement, y compris vers un module supprimé. Un autre fichier
        modifié concerne les sources qui citent son nom. Les noms calculés
        dynamiquement ne sont pas vus : la suite complète reste la référence
        avant publication.

        Returns
        -------
        tuple of (list of str, list of str)
            Fichiers ``tests/test_*.py`` et pages Markdown mentionnant un module
            Python modifié.
        """
        changed = set(changed)
        sources = [f for f in self.files()
                   if f.endswith(".py") and f.startswith(_SOURCES)]
        by_stem: dict[str, set[str]] = {}
        removed = [f for f in changed if f.endswith(".py") and f not in sources]
        for path in [*sources, *removed]:
            stem = Path(path).stem
            if stem == "__init__":
                stem = Path(path).parent.name
            by_stem.setdefault(stem, set()).add(path)
        uses: dict[str, set[str]] = {}
        for path in sources:
            for stem in self._names(path):
                for target in by_stem.get(stem, ()):
                    uses.setdefault(target, set()).add(path)
        texts = {f: (self.root / f).read_text(encoding="utf-8", errors="replace")
                 for f in sources}
        reached = {f for f in changed if f.endswith(".py")}
        for path in changed:
            if not path.endswith((".py", ".md")):
                name = Path(path).name
                label = name if "." in name.strip(".") else "/".join(Path(path).parts[-2:])
                reached.update(f for f, text in texts.items() if label in text)
        stack = list(reached)
        while stack:
            for user in uses.get(stack.pop(), ()):
                if user not in reached:
                    reached.add(user)
                    stack.append(user)
        # Les fixtures communes s'appliquent à tous les tests.
        everything = "tests/conftest.py" in reached
        tests = [f for f in sources if re.fullmatch(r"tests/test_\w+\.py", f)
                 and (everything or f in reached)]
        stems = {Path(f).name for f in changed
                 if f.endswith(".py") and f.startswith(("bin/", "lib/"))}
        pages = []
        for page in self.files():
            if page.endswith(".md") and stems:
                text = (self.root / page).read_text(encoding="utf-8", errors="replace")
                if stems & set(m + ".py" for m in _PY_MENTION.findall(text)):
                    pages.append(page)
        return tests, pages

    def _names(self, path: str) -> set[str]:
        """Noms de modules importés ou cités comme fichiers par une source."""
        text = (self.root / path).read_text(encoding="utf-8", errors="replace")
        names = set(_PY_MENTION.findall(text))
        try:
            tree = ast.parse(text)
        except SyntaxError:
            return names
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names.update(part for a in node.names for part in a.name.split("."))
            elif isinstance(node, ast.ImportFrom):
                names.update((node.module or "").split("."))
                names.update(a.name for a in node.names)
        return names


def matches(path: str, patterns: Iterable[str]) -> bool:
    """Indique si un chemin correspond à un motif ; ``*`` traverse ``/``."""
    return any(path == p or fnmatchcase(path, p)
               or (p.endswith("/") and path.startswith(p)) for p in patterns)
