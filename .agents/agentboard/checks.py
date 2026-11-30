"""Contrôles réutilisables et conditions de commit, sans LLM."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import subprocess
import time
import tomllib

from .doccheck import check_pages, undocumented_options
from .repo import Repo, matches
from .store import Board, BoardError

MODES = ("checkpoint", "standard", "release")
TAIL_LINES = 15  # fin de journal affichée ; le journal complet reste sur disque
_CONFLICT = re.compile(r"^(<{7}|>{7}) ", re.M)
SECRET = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----|\bAKIA[0-9A-Z]{16}\b|\bgh[pousr]_\w{36}"
    r"|\bsk-[\w-]{32,}|\bgithub_pat_\w{50,}")


@dataclass(frozen=True)
class Line:
    """Résultat d'une condition : ``OK``, ``ECHEC``, ``DEROGATION`` ou ``INFO``."""

    state: str
    name: str
    text: str

    def __str__(self) -> str:
        return f"{self.state:10} {self.name} : {self.text}"


class Checks:
    """Exécute les contrôles de ``.agents/checks.toml``.

    Parameters
    ----------
    repo : Repo
        Dépôt contrôlé.
    board : Board
        Tableau recevant les résultats.

    Raises
    ------
    BoardError
        Configuration absente ou invalide.
    """

    def __init__(self, repo: Repo, board: Board) -> None:
        self.repo, self.board = repo, board
        try:
            text = (repo.root / ".agents/checks.toml").read_text(encoding="utf-8")
            self.config = tomllib.loads(text)
        except (OSError, tomllib.TOMLDecodeError) as error:
            raise BoardError(f".agents/checks.toml : {error}") from error

    def _environment(self, names: Sequence[str]) -> list[str]:
        """Décrit l'environnement Python et les variables influentes."""
        out = [f"{n}={os.environ.get(n, '')}" for n in names]
        venv = self.repo.root / ".venv"
        cfg = venv / "pyvenv.cfg"
        out.append(cfg.read_text(encoding="utf-8") if cfg.is_file() else "sans venv")
        out += sorted(p.name for p in venv.glob("lib/python*/site-packages/*.dist-info"))
        return out

    def resolve(self, name: str, changed: Sequence[str]) -> tuple[list[str], str]:
        """Retourne la commande développée et l'empreinte de ses entrées."""
        spec = self.config["checks"].get(name)
        if spec is None:
            raise BoardError(f"contrôle inconnu : {name} ; "
                             f"disponibles {', '.join(self.config['checks'])}")
        command = list(spec["command"])
        if "{impacted}" in command:
            tests, _ = self.repo.impact(changed)
            if not tests:
                return [], "vide"
            at = command.index("{impacted}")
            command[at:at + 1] = tests
        key = self.repo.fingerprint(spec["inputs"], spec.get("exclude", []),
                                    [*command, *self._environment(spec.get("env", []))])
        return command, key

    def status(self, name: str, changed: Sequence[str]) -> str:
        """Retourne la preuve réutilisable d'un contrôle, ou une chaîne vide."""
        command, key = self.resolve(name, changed)
        if not command:
            return "aucune entrée concernée"
        row = self.board.valid(name, key)
        if row is not None:
            return f"valide depuis {row['ts']} ({row['summary'].splitlines()[-1][:120]})"
        other = self.config["checks"][name].get("satisfied_by")
        if other:
            proof = self.status(other, changed)
            return f"{proof} via {other}" if proof else ""
        return ""

    def run(self, name: str, changed: Sequence[str], force: bool = False) -> tuple[int, str]:
        """Exécute un contrôle, sauf résultat réutilisable.

        Returns
        -------
        tuple of (int, str)
            Code de sortie et résumé borné à ``TAIL_LINES`` lignes.
        """
        proof = "" if force else self.status(name, changed)
        if proof:
            return 0, f"RÉUTILISÉ {name} : {proof}"
        command, key = self.resolve(name, changed)
        if not command:
            return 0, f"SANS OBJET {name}"
        start = time.monotonic()
        result = subprocess.run(command, cwd=self.repo.root, text=True, errors="replace",
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        seconds = time.monotonic() - start
        tail = "\n".join(result.stdout.strip().splitlines()[-TAIL_LINES:]) or "(aucune sortie)"
        # Une entrée modifiée pendant l'exécution invalide le résultat.
        _, after = self.resolve(name, changed)
        notes = []
        if after != key:
            notes.append("entrées modifiées pendant l'exécution : résultat non réutilisable")
        elif self.board.read_only:
            notes.append("base en lecture seule : résultat non enregistré")
        else:
            self.board.record(name, key, result.returncode, seconds, tail)
        if not self.board.read_only:
            log = self.board.path.parent / "logs" / f"{name}.log"
            log.parent.mkdir(exist_ok=True)
            log.write_text(result.stdout, encoding="utf-8", errors="replace")
            notes.append(f"journal {log}")
        return result.returncode, "\n".join(
            [f"{'OK' if result.returncode == 0 else 'ECHEC'} {name} en {seconds:.0f} s", tail, *notes])

    def deferred(self, changed: Sequence[str]) -> tuple[list, list]:
        """Sépare les différés retenus de ceux dont les fichiers sont inchangés.

        Un différé sans fichier est toujours retenu.
        """
        kept, orphan = [], []
        for row in self.board.items(kind="deferred", active=True):
            paths = json.loads(row["paths"])
            hit = not paths or any(matches(f, paths) for f in changed)
            (kept if hit else orphan).append(row)
        return kept, orphan

    def unreviewed(self, category: str, changed: Mapping[str, str]) -> list[str]:
        """Fichiers changés sans verdict favorable sur leur contenu actuel."""
        spec = self.config["review"]
        todo = [f for f, code in changed.items() if code != "D"
                and matches(f, spec[category]) and not matches(f, spec["exclude"])]
        approved: dict[str, set[str]] = {}
        for row in self.board.items(kind="review", status="done"):
            if row["category"] == category:
                for path, digest in json.loads(row["hashes"]).items():
                    approved.setdefault(path, set()).add(digest)
        return [f for f in todo if self.repo.digest(f) not in approved.get(f, ())]

    def _safety(self, mode: str, changed: Mapping[str, str], base: str, staged: bool) -> list[Line]:
        """Contrôles immédiats : syntaxe, conflits, secrets, données ajoutées."""
        spec, bad = self.config["safety"], []
        for path, code in changed.items():
            target = self.repo.root / path
            if code == "D" or not target.is_file():
                continue
            if code == "A" and not matches(path, spec["allowed"]):
                if matches(path.lower(), spec["forbidden"]):
                    bad.append(f"{path} : type de fichier non admis")
                if target.stat().st_size > spec["max_added_bytes"]:
                    bad.append(f"{path} : fichier ajouté trop volumineux")
            raw = target.read_bytes()
            if b"\0" in raw[:8192]:
                continue
            text = raw.decode("utf-8", "replace")
            if _CONFLICT.search(text):
                bad.append(f"{path} : marqueur de conflit")
            if SECRET.search(text):
                bad.append(f"{path} : secret probable")
            if path.endswith(".py"):
                try:
                    compile(text, path, "exec", dont_inherit=True)
                except (SyntaxError, ValueError) as error:
                    bad.append(f"{path} : {error}")
            elif path.endswith(".sh"):
                shell = subprocess.run(["bash", "-n", str(target)], text=True, capture_output=True)
                if shell.returncode:
                    bad.append(f"{path} : {shell.stderr.strip()[:120]}")
        args = ["diff", "--check", *(["--cached"] if staged else []), base]
        lines = [Line("ECHEC", "sécurité", text) for text in bad]
        blanks = self.repo.git(*args, check=False).strip().splitlines()
        if blanks:  # présentation : signalée, sans empêcher une sauvegarde
            lines.append(Line("INFO" if mode == "checkpoint" else "ECHEC", "espaces",
                              f"git diff --check : {len(blanks)} lignes, dont {blanks[0]}"))
        if not bad:
            lines.append(Line("OK", "sécurité", f"{len(changed)} fichiers"))
        for row in self.board.items(active=True):
            if row["blocking"]:
                lines.append(Line("ECHEC", "bloquant", f"#{row['id']} {row['title']}"))
        return lines

    def gate(self, mode: str, *, staged: bool = False, base: str | None = None,
             waivers: Mapping[str, str] | None = None) -> tuple[bool, list[Line]]:
        """Évalue les conditions d'un commit, sans le créer ni lancer de tests.

        Parameters
        ----------
        mode : {'checkpoint', 'standard', 'release'}
            Niveau d'exigence.
        staged : bool
            Considère l'index au lieu de l'arbre de travail.
        base : str, optional
            Référence ; par défaut le dernier commit non ``wip:``, ou la base
            commune avec ``main`` pour ``release``.
        waivers : mapping of str to str
            Dérogations explicites ``{condition: motif}``, journalisées. La
            sécurité et les éléments bloquants n'admettent pas de dérogation.

        Returns
        -------
        tuple of (bool, list of Line)
            Conditions satisfaites, et détail.
        """
        waivers = dict(waivers or {})
        if mode not in MODES:
            raise BoardError(f"mode inconnu : {mode}")
        if base is None:
            if mode == "release":
                base = self.repo.git("merge-base", "main", "HEAD").strip()
            else:
                base = "HEAD" if mode == "checkpoint" else self.repo.base()
        changed = self.repo.changes(base, staged)
        lines = self._safety(mode, changed, base, staged)
        if staged:
            dirty = set(self.repo.git("diff", "--name-only", "-z").split("\0")) & set(changed)
            if dirty:
                lines.append(Line("ECHEC", "index",
                                  f"contenu indexé différent du disque : {', '.join(sorted(dirty)[:5])}"))
        if mode != "checkpoint":
            lines += self._consolidation(mode, changed, base)
        result = []
        for item in lines:
            if item.state == "ECHEC" and item.name in waivers and item.name not in (
                    "sécurité", "bloquant", "index"):
                item = Line("DEROGATION", item.name, f"{waivers[item.name]} — {item.text}")
            result.append(item)
        ok = all(item.state != "ECHEC" for item in result)
        if not self.board.read_only:
            self.board.event("gate", {
                "mode": mode, "ok": ok, "base": base[:12],
                "lines": [str(x) for x in result if x.state in ("ECHEC", "DEROGATION")][:20]})
        return ok, result

    def _consolidation(self, mode: str, changed: Mapping[str, str], base: str) -> list[Line]:
        """Conditions propres aux commits standard et à la publication."""
        lines: list[Line] = []
        for name, spec in self.config["checks"].items():
            if mode in spec["modes"]:
                proof = self.status(name, list(changed))
                lines.append(Line("OK" if proof else "ECHEC", name,
                                  proof or f"à exécuter : board verify {name}"))
        pages = [f for f, code in changed.items() if f.endswith(".md") and code != "D"]
        faults = check_pages(self.repo, pages)
        lines += [Line("ECHEC", "doccheck", f) for f in faults[:20]] or [
            Line("OK", "doccheck", f"{len(pages)} pages")]
        sources = [f for f, code in changed.items()
                   if code != "D" and f.endswith(".py") and f.startswith(("bin/", "lib/"))]
        missing = undocumented_options(self.repo, sources, base)
        lines += [Line("ECHEC", "options", f"non documentée : {m}") for m in missing[:20]]
        for category in ("code", "doc"):
            todo = self.unreviewed(category, changed)
            text = f"{len(todo)} fichiers à relire : {', '.join(todo[:8])}" if todo else "à jour"
            lines.append(Line("ECHEC" if todo else "OK", f"relecture-{category}", text))
        kept, orphan = self.deferred(list(changed))
        if mode == "release":
            kept, orphan = kept + orphan, []
        lines += [Line("ECHEC", "différés", f"#{r['id']} {r['title']}") for r in kept]
        if not kept:
            lines.append(Line("OK", "différés", "aucun retenu"))
        lines += [Line("INFO", "différés", f"#{r['id']} sans modification retenue : "
                       "abandonner si l'essai est abandonné") for r in orphan]
        for row in self.board.items(kind="review", active=True):
            if any(matches(f, json.loads(row["paths"])) for f in changed):
                lines.append(Line("ECHEC", "relectures", f"#{row['id']} {row['status']}"))
        return lines
