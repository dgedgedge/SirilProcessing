"""Évaluation reproductible du moteur local, notée sans LLM.

Les cas de ``.agents/eval/cases.toml`` sont joués dans un dépôt Git jetable de
``tmp/board-bench/`` ; le code produit par le modèle n'est exécuté que sous
``bwrap``, sans réseau ni accès au dépôt. Un score suffisant autorise la
délégation automatique de la tâche pour ce modèle et cette version de la tâche.
"""
from __future__ import annotations

from collections.abc import Callable, Sequence
import difflib
import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time
import tomllib
from typing import Any

from . import codex, engine
from .delegate import CASES, CASES_FILE, Delegation, Request, Result
from .doccheck import section_span
from .repo import Repo
from .store import Board, BoardError

Case = dict[str, Any]
Score = tuple[float, str, Result]
SANDBOX_S = 60
SAME_TEXT = 0.97  # proximité exigée avec le texte juste, en mots


class Bench:
    """Joue les cas d'une tâche dans un dépôt jetable.

    Parameters
    ----------
    source : Delegation
        Délégation du projet : politique, rôles et règles évalués.
    directory : pathlib.Path
        Répertoire jetable existant et vide.
    """

    def __init__(self, source: Delegation, directory: Path) -> None:
        self.source, self.root = source, directory / "repo"
        self.project = source.repo.root
        self.cases: dict[str, Any] = tomllib.loads(
            (self.project / CASES_FILE).read_text(encoding="utf-8"))
        for name in ("roles", "rules"):
            shutil.copytree(self.project / ".agents" / name, self.root / ".agents" / name)
        (self.root / "lib").mkdir()
        shutil.copy(self.project / "lib/gpu_lease.py", self.root / "lib/gpu_lease.py")
        self._git("init", "-q", "-b", "main")
        self.board = Board(directory / "data", "bench/main")
        # Seul le moteur local est évalué : Codex, s'il précède, est retiré.
        tasks = {name: {**spec, "engines": [e for e in spec["engines"] if e != codex.NAME]}
                 for name, spec in source.tasks.items()}
        self.delegation = Delegation(Repo(self.root), self.board, {
            "defaults": source.defaults, "tasks": tasks})
        self._commit()

    def _git(self, *args: str) -> None:
        subprocess.run(["git", "-C", str(self.root), "-c", "user.name=bench",
                        "-c", "user.email=bench@localhost", *args], check=True, capture_output=True)

    def _commit(self) -> None:
        """Fige l'état courant du dépôt jetable."""
        self._git("add", "-A")
        self._git("commit", "-q", "--allow-empty", "-m", "cas")

    def _write(self, path: str, text: str) -> None:
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text.lstrip("\n"), encoding="utf-8")

    def _show(self, revision: str, path: str) -> str | None:
        """Lit un fichier d'une révision du projet ; ``None`` s'il est absent."""
        result = subprocess.run(["git", "-C", str(self.project), "show", f"{revision}:{path}"],
                                capture_output=True, text=True, errors="replace")
        return result.stdout if result.returncode == 0 else None

    def _reference(self, path: str) -> str:
        """Lit un fichier à la révision de référence des cas."""
        text = self._show(self.cases["revision"], path)
        if text is None:
            raise BoardError(f"{path} à la révision {self.cases['revision']} absent de ce clone")
        return text

    def _ask(self, task: str, **request: Any) -> Result:
        """Délègue ; une indisponibilité interrompt l'évaluation sans la noter."""
        result = self.delegation.run(Request(task, **request), trial=True)
        if result.status in ("deferred", "remote"):
            raise BoardError(f"évaluation interrompue : {result.text}")
        return result

    def _sandbox(self, files: dict[str, str]) -> bool:
        """Exécute pytest sur des fichiers isolés ; vrai si tout réussit."""
        with tempfile.TemporaryDirectory(dir=self.root.parent) as name:
            for path, text in files.items():
                target = Path(name) / path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(text, encoding="utf-8")
            venv = str(self.project / ".venv")
            command = [
                "bwrap", "--ro-bind", "/usr", "/usr", "--symlink", "usr/lib", "/lib",
                "--symlink", "usr/lib64", "/lib64", "--symlink", "usr/bin", "/bin",
                "--ro-bind", "/etc/ld.so.cache", "/etc/ld.so.cache", "--proc", "/proc",
                "--dev", "/dev", "--tmpfs", "/tmp", "--ro-bind", venv, venv,
                "--bind", name, "/work", "--chdir", "/work", "--unshare-all",
                "--die-with-parent", "--clearenv", "--setenv", "PATH", "/usr/bin",
                f"{venv}/bin/python", "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider",
                "--rootdir=/work", "-o", "pythonpath=/work"]
            try:
                return subprocess.run(command, capture_output=True,
                                      timeout=SANDBOX_S).returncode == 0
            except subprocess.TimeoutExpired:
                return False

    def _commits(self, task: str, grade: Callable[[Case, Result, list[str]], tuple[float, str]],
                 ) -> list[Score]:
        """Rejoue de vrais commits sous forme de modifications non commitées."""
        scores = []
        for case in self.cases[CASES[task]]:
            names = subprocess.run(
                ["git", "-C", str(self.project), "diff", "--name-only", "--no-renames",
                 f"{case['sha']}^", case["sha"]], capture_output=True, text=True).stdout.split()
            names = [n for n in names if n.endswith((".py", ".md", ".sh"))]
            if not names:
                raise BoardError(f"commit {case['sha']} absent de ce clone")
            for side in (f"{case['sha']}^", case["sha"]):
                for path in names:
                    text = self._show(side, path)
                    if text is None:
                        (self.root / path).unlink(missing_ok=True)
                    else:
                        self._write(path, text)
                if side.endswith("^"):
                    self._commit()
            result = self._ask(task, paths=tuple(names))
            scores.append((*grade(case, result, names), result))
            self._commit()
        return scores

    def commit_message(self) -> list[Score]:
        """Contraintes de forme et notions du vrai message."""
        def grade(case: Case, result: Result, names: list[str]) -> tuple[float, str]:
            if result.status != "ok":
                return 0.0, result.text
            text = f"{result.output['subject']}\n{result.output['body']}"
            hits = sum(bool(re.search(p, text, re.I)) for p in case["must"])
            return hits / len(case["must"]), text
        return self._commits("commit-message", grade)

    def change_summary(self) -> list[Score]:
        """Part des fichiers de code décrits, sans fichier inventé."""
        def grade(case: Case, result: Result, names: list[str]) -> tuple[float, str]:
            if result.status != "ok":
                return 0.0, result.text
            code = [n for n in names if n.startswith(("lib/", "bin/"))][:8]
            cited = {c["file"] for c in result.output["changes"]}
            text = " ".join(c["change"] for c in result.output["changes"])
            hits = [n in cited for n in code] + [bool(re.search(p, text, re.I)) for p in case["must"]
                                                 if not p.startswith(("text", "cuda", "weak"))]
            return sum(hits) / len(hits), result.text
        return self._commits("change-summary", grade)

    def analysis(self) -> list[Score]:
        """Réponses exactes sur des fichiers réels, dont certains sans réponse."""
        scores = []
        for case in self.cases[CASES["analysis"]]:
            path = case["file"].partition("::")[0]
            self._write(path, self._reference(path))
            result = self._ask("analysis", paths=(case["file"],), text=case["question"])
            good = result.status == "ok" and bool(
                re.search(case["answer"], result.output["answer"].strip(), re.I | re.S))
            scores.append((float(good), f"{case['question']} → {result.text}", result))
        return scores

    def _findings(self, task: str, cases: Sequence[Case], paths: Callable[[Case], tuple[str, ...]],
                  ) -> list[Score]:
        """Un défaut semé doit être cité ; un cas sain doit rester sans constat."""
        scores = []
        for case in cases:
            result = self._ask(task, paths=paths(case))
            found = result.output.get("findings", [])
            if case["bug"]:
                want = " ".join(case["bug"].split())
                good = any(want in " ".join(f["quote"].split()) for f in found)
            else:
                good = result.status == "ok" and not found
            scores.append((float(good), f"{case['name']} → {result.text}", result))
        return scores

    def code_prereview(self) -> list[Score]:
        """Défauts semés et fonctions saines."""
        def paths(case: Case) -> tuple[str, ...]:
            self._write("lib/sample.py", case["source"])
            return ("lib/sample.py",)
        return self._findings("code-prereview", self.cases[CASES["code-prereview"]], paths)

    def _documented(self, case: Case) -> tuple[str, str]:
        """Écrit la page et le code d'un cas ; les pages réelles reçoivent l'erreur semée."""
        page_file = case.get("page_file", "docs/sample.md")
        source_file = case.get("source_file", "lib/sample.py")
        real = "page_file" in case
        page = self._reference(page_file) if real else case["page"]
        if "swap" in case:
            old, new = case["swap"]
            if page.count(old) != 1:
                raise BoardError(f"cas {case['name']} : texte à remplacer non unique")
            page = page.replace(old, new)
        self._write(page_file, page)
        self._write(source_file, self._reference(source_file) if real else case["source"])
        return page_file, source_file

    def doc_prereview(self) -> list[Score]:
        """Affirmations fausses semées et pages justes."""
        return self._findings("doc-prereview", self.cases[CASES["doc-prereview"]], self._documented)

    def doc_draft(self) -> list[Score]:
        """Faits attendus présents, faits périmés absents, reste de la section conservé."""
        scores = []
        for case in self.cases[CASES["doc-draft"]]:
            page_file, source_file = self._documented(case)
            result = self._ask("doc-draft", paths=(page_file, source_file), target=case["target"])
            text = result.output.get("section", "") if result.status == "ok" else ""
            good = bool(text) and all(re.search(p, text, re.I) for p in case["must"]) and not any(
                re.search(p, text, re.I) for p in case["never"])
            if case.get("unchanged") or "swap" in case:  # tout écart au texte juste est un défaut
                page = (self.root / page_file).read_text(encoding="utf-8")
                start, end = section_span(page, case["target"])
                old = page[start:end].replace(*reversed(case["swap"])) if "swap" in case else page[start:end]
                near = difflib.SequenceMatcher(None, old.split(), text.split(), autojunk=False).ratio()
                good = good and near >= (1.0 if case.get("unchanged") else SAME_TEXT)
            scores.append((float(good), f"{case['name']} → {text or result.text}", result))
        return scores

    def test_draft(self) -> list[Score]:
        """Tests verts sur le code, rouges sur ses mutants ; moyenne des mutants détectés."""
        scores = []
        for case in self.cases[CASES["test-draft"]]:
            source = case["source"].lstrip("\n")
            self._write("lib/sample.py", source)
            result = self._ask("test-draft", paths=("lib/sample.py",),
                               text="Écrire les tests de toutes les fonctions du fichier.")
            code, value = result.output.get("code", "") if result.status == "ok" else "", 0.0
            files = {"lib/__init__.py": "", "tests/test_sample.py": code}
            if code and self._sandbox({**files, "lib/sample.py": source}):
                killed = 0
                for old, new in case["mutants"]:
                    if source.count(old) < 1:
                        raise BoardError(f"mutant sans objet : {old}")
                    killed += not self._sandbox({**files, "lib/sample.py": source.replace(old, new, 1)})
                value = killed / len(case["mutants"])
            scores.append((value, f"{case['name']} {value:.2f} → {code or result.text}", result))
        return scores

    def code_draft(self) -> list[Score]:
        """Modification simple vérifiée par un test caché."""
        scores = []
        for case in self.cases[CASES["code-draft"]]:
            self._write("lib/sample.py", case["source"])
            result = self._ask("code-draft", paths=("lib/sample.py",), text=case["request"])
            good = False
            if result.status == "ok":
                self.delegation.apply(result.run)
                good = self._sandbox({
                    "lib/__init__.py": "", "tests/test_sample.py": case["test"],
                    "lib/sample.py": (self.root / "lib/sample.py").read_text(encoding="utf-8")})
            scores.append((float(good), f"{case['name']} → {result.text}", result))
        return scores


METHODS: dict[str, Callable[[Bench], list[Score]]] = {
    "commit-message": Bench.commit_message, "change-summary": Bench.change_summary,
    "analysis": Bench.analysis, "code-prereview": Bench.code_prereview,
    "doc-prereview": Bench.doc_prereview, "doc-draft": Bench.doc_draft,
    "test-draft": Bench.test_draft, "code-draft": Bench.code_draft}

TOOLS = [
    {"type": "function", "function": {"name": name, "description": text, "parameters": {
        "type": "object", "properties": properties, "required": list(properties)}}}
    for name, text, properties in (
        ("get_weather", "Météo d'une ville", {"city": {"type": "string"}}),
        ("read_file", "Lit des lignes d'un fichier", {
            "path": {"type": "string"}, "start": {"type": "integer"}, "end": {"type": "integer"}}),
        ("search", "Cherche un motif dans un répertoire", {
            "pattern": {"type": "string"}, "directory": {"type": "string"}}))]


def performance(delegation: Delegation, cases: Sequence[Case]) -> list[str]:
    """Mesure chargement, ingestion, génération, mémoire GPU et appels d'outils."""
    config = engine.load()
    lease = engine.lease_module(delegation.repo.root)
    directory = lease.runtime_dir() if lease else None
    if config is None or lease is None or directory is None:
        raise BoardError("moteur local ou coordination GPU indisponible")
    lines = []
    before = engine.gpu_memory_mib()
    with lease.inference_slot(directory, config.props_url, config.queue_seconds) as granted:
        if not granted or engine.foreign_compute(config.ignore_processes):
            raise BoardError("GPU occupé")

        def busy(tick: int) -> str:
            return "traitement prioritaire" if lease.priority_active(directory) else ""

        def ask(text: str, tokens: int, **body: Any) -> engine.Reply:
            return engine.request(config, {"messages": [{"role": "user", "content": text}],
                                           "max_tokens": tokens, "temperature": 0, "seed": 1, **body}, busy)

        sleeping = lease.server_sleeping(config.props_url)
        first = ask("Réponds : ok", 4)
        lines.append(f"premier token {first.first_token_s or first.seconds:.1f} s "
                     f"({'modèle endormi' if sleeping else 'modèle chargé'})")
        lines.append(f"mémoire GPU {before} → {engine.gpu_memory_mib()} Mio")
        for words in (250, 1000, 1500):
            # Environ 10 tokens par mot : jusqu'à 16 000, l'ordre de max_input_chars.
            # Texte distinct à chaque taille : pas de réutilisation du cache de préfixe.
            text = " ".join(f"mot{words}x{i}" for i in range(words))
            reply = ask(text + "\nRésume en un mot.", 8)
            lines.append(f"ingestion {reply.prompt_tokens} tokens : "
                         f"{reply.prompt_tps or 0:.0f} tokens/s")
        reply = ask("Écris une liste numérotée de 60 conseils de jardinage détaillés.", 600)
        lines.append(f"génération {reply.output_tokens} tokens : {reply.output_tps or 0:.0f} tokens/s")
        lines.append(f"mémoire GPU maximale observée {engine.gpu_memory_mib()} Mio")
        good = 0
        for case in cases:
            reply = ask(case["prompt"], 200, tools=TOOLS)
            calls = [(c["name"], json.loads(c["arguments"] or "{}")) for c in reply.tool_calls]
            good += calls == ([(case["name"], case["arguments"])] if case["name"] else [])
        lines.append(f"appels d'outils exacts {good}/{len(cases)}")
    return lines


def main(delegation: Delegation, names: Sequence[str], details: bool) -> int:
    """Évalue les tâches demandées et enregistre les scores suffisants."""
    config = engine.load()
    if config is None:
        raise BoardError(f"moteur local non configuré : {engine.config_path()}")
    unknown = set(names) - {*METHODS, "performance"}
    if unknown:
        raise BoardError(f"évaluation inconnue : {', '.join(sorted(unknown))}")
    parent = delegation.repo.root / "tmp/board-bench"
    parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=parent) as folder:
        bench = Bench(delegation, Path(folder))
        if not names or "performance" in names:
            print("\n".join(performance(delegation, bench.cases["tool"])), flush=True)
        for task in METHODS:
            if names and task not in names:
                continue
            start = time.monotonic()
            scores = METHODS[task](bench)
            mean = sum(s[0] for s in scores) / len(scores)
            limit = delegation.spec(task)["min_score"]
            rows = [bench.board.run(s[2].run) for s in scores]
            retried = sum(r["attempts"] > 1 for r in rows)
            refused = sum(r["status"] == "invalid" for r in rows)
            tokens = sum((r["prompt_tokens"] or 0) + (r["output_tokens"] or 0) for r in rows)
            summary = (f"{task} score {mean:.2f} (seuil {limit}) sur {len(scores)} cas, "
                       f"{retried} corrigés, {refused} refusés, {tokens} tokens, "
                       f"{time.monotonic() - start:.0f} s")
            print(("VALIDÉE  " if mean >= limit else "REFUSÉE  ") + summary, flush=True)
            if details:
                for value, text, _ in scores:
                    print(f"--- {value:.2f} {text}")
            delegation.board.record(
                f"eval:{task}:{config.model}", delegation.fingerprint(task, config),
                0 if mean >= limit else 1, time.monotonic() - start, summary)
    return 0
