"""Délégation : choix du moteur, contexte borné, contrôles et traçabilité.

Aucune production n'est exécutée ni écrite dans le dépôt par ``run`` ; ``apply``
l'écrit à la demande explicite de l'appelant. Voir ``docs/agents/DELEGATION.md``.
"""
from __future__ import annotations

import ast
from collections.abc import Callable, Mapping, Sequence
from contextlib import ExitStack
from dataclasses import asdict, dataclass, field
import hashlib
import inspect
import json
from pathlib import Path
import re
import sqlite3
import time
import tomllib
from typing import Any

from . import codex, engine, views
from .checks import SECRET
from .doccheck import section_span, unknown_references
from .repo import Repo, RepoError, matches
from .store import DELEGATES, LOCAL, Board, BoardError

MAX_FILE_BYTES = 400_000
PENDING_DAYS = 7  # âge maximal d'une délégation différée reprise
_FENCE = re.compile(r"^```\w*\n(.*)\n```\s*$", re.S)
CASES_FILE = ".agents/eval/cases.toml"
# Cas qui évaluent chaque tâche, dans CASES_FILE.
CASES = {"commit-message": "commit", "change-summary": "commit", "analysis": "analysis",
         "code-prereview": "code", "doc-prereview": "docreview", "doc-draft": "section",
         "test-draft": "tests", "code-draft": "edit"}
NEW = " (nouveau)"  # fin de l'en-tête d'un fichier non suivi, donné en entier
SECTION_GROWTH, SECTION_MARGIN = 1.6, 400  # allongement admis d'une section, en caractères
# Exécution affirmée, jamais visible dans un diff ; « Verify … » décrit un comportement.
_CLAIMED = re.compile(
    r"\b(?:tests?|suite|pytest)\b[^.\n]*\b(?:pass(?:es|ed|ing)?|succeed(?:s|ed)?|green)\b"
    r"|\b(?:ran|executed|running)\b[^.\n]*\b(?:tests?|suite|pytest)\b"
    r"|^-\s*(?:(?:was|were)\s+)?(?:verified|tested|validated|checked|confirmed)"
    r"(?:\s*\.?\s*$|\s+(?:manually|locally|on|with|by|against|via|using|that|in|the)\b)", re.I | re.M)
_TESTS = re.compile(r"(?<![a-z])tests?(?![a-z])", re.I)  # « tests/ », « test_x », « Tests »
# « est vérifié par » décrit un comportement ; « vérifié par », « a été vérifié » un constat.
_VERIFIED = re.compile(
    r"(?<!\best )(?<!\bsont )(?<!\bêtre )\b(?:vérifié|testé|validé)e?s?\s+(?:par|sur|sous|avec|contre)\b"
    r"|\b(?:a|ont) été (?:vérifié|testé|validé)e?s?\b|\btests? (?:ont )?(?:réussi|passé|passent)", re.I)
_FRENCH = re.compile(r"[àâçéèêëîïôùûœ]", re.I)


class Opaque(BoardError):
    """Fichier binaire ou trop volumineux : nommé dans un diff, refusé en contexte."""


class Oversized(Opaque):
    """Texte trop volumineux : son absence d'un diff est signalée comme une troncature."""


@dataclass(frozen=True)
class Request:
    """Demande de délégation, indépendante du moteur."""

    task: str
    paths: tuple[str, ...] = ()
    text: str = ""
    target: str = ""
    base: str = ""
    staged: bool = False
    item: int | None = None


@dataclass
class Context:
    """Contexte transmis au moteur et références servant aux contrôles."""

    prompt: str = ""
    sources: dict[str, str] = field(default_factory=dict)
    truncated: list[str] = field(default_factory=list)


@dataclass
class Result:
    """Résultat rendu à l'assistant."""

    run: int
    status: str
    engine: str
    text: str
    output: dict[str, Any] = field(default_factory=dict)


class Delegation:
    """Applique ``.agents/delegation.toml`` à une demande.

    Parameters
    ----------
    repo, board : Repo, Board
        Dépôt et tableau de la demande.
    policy : mapping, optional
        Politique ; par défaut celle du dépôt.

    Raises
    ------
    BoardError
        Politique absente ou invalide.
    """

    def __init__(self, repo: Repo, board: Board,
                 policy: Mapping[str, Any] | None = None) -> None:
        self.repo, self.board = repo, board
        if policy is None:
            try:
                policy = tomllib.loads(
                    (repo.root / ".agents/delegation.toml").read_text(encoding="utf-8"))
            except (OSError, ValueError) as error:
                raise BoardError(f".agents/delegation.toml : {error}") from error
        self.defaults, self.tasks = policy["defaults"], policy["tasks"]

    def spec(self, task: str) -> dict[str, Any]:
        """Retourne la tâche complétée par les défauts."""
        if task not in self.tasks:
            raise BoardError(f"tâche inconnue : {task} ; disponibles {', '.join(self.tasks)}")
        return {**self.defaults, **self.tasks[task]}

    def system(self, spec: Mapping[str, Any]) -> str:
        """Compose la consigne : mission du rôle, règles ciblées, tâche."""
        parts = []
        role = self.repo.root / f".agents/roles/{spec['role']}.md"
        if role.is_file():
            # La mission précède les étapes, propres aux assistants outillés.
            parts.append(re.split(r"^1\. ", role.read_text(encoding="utf-8"), flags=re.M)[0].strip())
        parts += [(self.repo.root / r).read_text(encoding="utf-8").strip()
                  for r in spec.get("rules", [])]
        parts.append(spec["instructions"].strip())
        return "\n\n".join(parts)

    def fingerprint(self, task: str, config: engine.EngineConfig | codex.CodexConfig) -> str:
        """Empreinte de la tâche, de ses contrôles et cas, et du moteur.

        Un changement exige une évaluation (moteur local) et remet à zéro le
        suivi d'efficacité. Les contrôles sont communs : modifier l'un d'eux
        concerne toutes les tâches.
        """
        spec = self.spec(task)
        cases: list[Any] = []
        path = self.repo.root / CASES_FILE
        if path.is_file():
            try:
                known = tomllib.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as error:
                raise BoardError(f"{CASES_FILE} illisible : {error}") from error
            cases = [known.get("revision"), known.get(CASES.get(task, ""))]
        # Préfixe Codex seulement : les empreintes du moteur local restent inchangées.
        model = config.model if isinstance(config, engine.EngineConfig) else (
            f"{codex.NAME}:{config.model}")
        data = json.dumps([spec, self.system(spec), model, config.extra, CHECKS_DIGEST,
                           cases], sort_keys=True)
        return hashlib.sha256(data.encode()).hexdigest()

    def _file(self, path: str, known: Sequence[str]) -> str:
        """Lit un fichier texte non ignoré du dépôt, sans secret apparent."""
        if path not in known:
            raise BoardError(f"fichier absent, ignoré ou hors dépôt : {path}")
        raw = (self.repo.root / path).read_bytes()
        if b"\0" in raw[:8192]:
            raise Opaque(f"fichier binaire : {path}")
        if len(raw) > MAX_FILE_BYTES:
            raise Oversized(f"fichier trop volumineux : {path}")
        text = raw.decode("utf-8", "replace")
        if SECRET.search(text):
            raise BoardError(f"secret probable dans {path}")
        return text

    def context(self, request: Request, spec: Mapping[str, Any]) -> Context:
        """Assemble le contexte minimal de la tâche.

        ``chemin::nom`` limite un fichier Python à une fonction ou une classe.

        Raises
        ------
        BoardError
            Fichier refusé, cible absente ou contexte trop volumineux.
        """
        out, budget, known = Context(), spec["max_input_chars"], self.repo.files()
        if spec["context"] == "diff":
            base = request.base or "HEAD"
            names = self.repo.changes(base, request.staged)
            wanted = self.repo.expand(request.paths) if request.paths else list(names)
            selected = [p for p in wanted if p in names]
            if not selected:
                raise BoardError("aucune modification à décrire")
            share = max(400, budget // len(selected))
            blocks = []
            for path in selected:
                try:
                    text = self._diff(path, base, request.staged, known)
                except Opaque as error:
                    text = f"--- {path} (nouveau, contenu non transmis)"
                    if isinstance(error, Oversized):
                        out.truncated.append(path)
                if len(text) > share:
                    out.truncated.append(path)
                    text = text[:share] + "\n[diff tronqué]"
                out.sources[path] = text
                blocks.append(text)
            stat = "\n".join(f"{code} {path}" for path, code in names.items() if path in selected)
            out.prompt = f"Files:\n{stat}\n\n" + "\n".join(blocks)
            out.prompt = out.prompt[:budget + 400 * len(selected)]
        else:
            if not request.paths:
                raise BoardError("paths obligatoire pour cette tâche")
            blocks = []
            paths = list(request.paths)
            if spec["context"] == "section":
                page = paths.pop(0)
                text = self._file(page, known)
                start, end = section_span(text, request.target)
                if start < 0:
                    raise BoardError(f"section absente ou ambiguë de {page} : {request.target!r}")
                out.sources[page] = text[start:end]
                blocks.append(f"=== SECTION À METTRE À JOUR ({page}) ===\n{text[start:end]}")
            for entry in paths:
                path, _, name = entry.partition("::")
                text = self._file(path, known)
                if name:
                    text = extract(text, name)
                    if not text:
                        raise BoardError(f"{name} introuvable dans {path}")
                out.sources[path] = text
                blocks.append(f"=== {path} ===\n{text}")
            out.prompt = "\n\n".join(blocks)
        if request.text:
            out.prompt += f"\n\n=== DEMANDE ===\n{request.text.strip()}"
        if len(out.prompt) > budget + 400 * max(1, len(out.sources)):
            raise BoardError(f"contexte trop volumineux ({len(out.prompt)} caractères, "
                             f"maximum {budget}) : réduire paths, ou cibler fichier.py::nom")
        return out

    def _diff(self, path: str, base: str, staged: bool, known: Sequence[str]) -> str:
        """Différence d'un fichier ; un fichier non suivi est donné en ajout."""
        if matches(path.lower(), ["*.fit", "*.fits", "*.fts", "*.xisf", "*.log", "*.env", "*.pem"]):
            return f"--- {path} (contenu non transmis)"
        args = ["diff", "--no-color", "-U2", *(["--cached"] if staged else []), base, "--", path]
        text = self.repo.git(*args, check=False)
        if not text and path in known:
            text = f"+++ {path}{NEW}\n" + self._file(path, known)
        if SECRET.search(text):
            raise BoardError(f"secret probable dans {path}")
        return text or f"--- {path}"

    def eligible(self, task: str, config: engine.EngineConfig) -> str:
        """Retourne le motif de refus du moteur local, ou une chaîne vide."""
        key = self.fingerprint(task, config)
        if self.board.valid(f"eval:{task}:{config.model}", key) is None:
            return "tâche non validée par board bench pour ce modèle"
        return self.inefficient(task, key)

    def inefficient(self, task: str, key: str) -> str:
        """Motif d'arrêt d'une tâche dont les productions récentes ne servent pas.

        Parameters
        ----------
        task : str
            Tâche.
        key : str
            Empreinte de la tâche pour le moteur considéré.
        """
        spec = self.spec(task)
        rows = [r for r in self.board.runs(task=task, limit=200)
                if r["policy"] == key and (r["outcome"] or r["status"] == "invalid")]
        rows = rows[:spec["window"]]
        useful = sum(r["outcome"] in ("accepted", "edited") for r in rows)
        if len(rows) >= spec["min_rated"] and useful < spec["min_useful"] * len(rows):
            return f"délégation inefficace ({useful} utiles sur {len(rows)})"
        return ""

    def run(self, request: Request, *, trial: bool = False) -> Result:
        """Traite une demande selon l'ordre de moteurs de la tâche.

        Parameters
        ----------
        request : Request
            Demande.
        trial : bool
            Ignore l'évaluation préalable ; réservé à l'utilisateur et aux bancs.

        Returns
        -------
        Result
            ``ok`` (production), ``invalid``, ``deferred`` (à reprendre) ou
            ``remote``. Un échec de Codex (quota, erreur) passe au moteur suivant.
        """
        spec = self.spec(request.task)
        reason, earlier = "politique", []  # earlier : échecs de Codex, rendus au distant
        for name in spec["engines"]:
            if name == "deterministic":
                text = facts(self.repo, self.board)
                return self._record(request, spec, "ok", "deterministic", text=text,
                                    output={"text": text})
            if name == "remote":
                break
            if name == codex.NAME:
                result, failure = self._codex(request, spec, trial)
                if result is not None:
                    return result
                if failure:
                    earlier.append(f"codex : {failure}")
                reason = "politique"
                continue
            try:
                config = engine.load()
                if config is None:
                    reason = "moteur local non configuré"
                    continue
                reason = "" if trial else self.eligible(request.task, config)
                if not reason:
                    return self._local(request, spec, config, "; ".join(earlier))
            except engine.EngineError as error:
                reason = str(error)
        return self._remote(request, spec, "; ".join(filter(None, [*earlier, reason])))

    def _codex(self, request: Request, spec: Mapping[str, Any],
               trial: bool) -> tuple[Result | None, str]:
        """Exécute la tâche sur Codex, contrôle la réponse, corrige une fois au plus.

        Codex n'est pas soumis à ``board bench`` (chaque évaluation consomme le
        quota du compte) mais au suivi d'efficacité de la tâche.

        Returns
        -------
        tuple
            Résultat ``ok`` ou ``invalid`` enregistré ; sinon ``None`` et le motif
            de passage au moteur suivant (vide si Codex n'est pas configuré).

        Raises
        ------
        BoardError
            Fichier refusé ou contexte trop volumineux.
        """
        try:
            config = codex.load()
        except engine.EngineError as error:
            return None, str(error)
        if config is None:
            return None, ""
        refusal = "" if trial else self.inefficient(
            request.task, self.fingerprint(request.task, config))
        if refusal:
            return None, refusal
        context = self.context(request, spec)
        schema = json.loads(spec["schema"])
        prompt = (f"{self.system(spec)}\n\n{context.prompt}\n\nN'utilise aucun outil. "
                  "Réponds uniquement par l'objet JSON demandé.")
        totals: dict[str, Any] = {"prompt_tokens": 0, "output_tokens": 0, "seconds": 0.0}
        raw, output, faults, attempt = "", {}, [], 0
        reply = engine.Reply()
        for attempt in range(1, spec["attempts"] + 1):
            ask = prompt if not faults else (
                f"{prompt}\n\n=== TA RÉPONSE PRÉCÉDENTE ===\n{raw}\n\n"
                f"Corrige : {' ; '.join(faults[:5])}")
            try:
                reply = codex.request(config, ask, schema, self.repo.root)
            except engine.EngineError as error:
                if attempt == 1:
                    return None, str(error)
                faults = [f"correction impossible : {error}"]
                break
            raw = reply.text
            totals["seconds"] += reply.seconds
            for name in ("prompt_tokens", "output_tokens"):
                value, total = getattr(reply, name), totals[name]
                totals[name] = None if value is None or total is None else total + value
            output, faults = check(spec["check"], raw, context, self.repo, request)
            if not faults:
                break
        measures = {"model": reply.model, "attempts": attempt, **totals}
        if faults:
            return self._record(request, spec, "invalid", codex.NAME,
                                reason="; ".join(faults)[:400],
                                text=f"production Codex refusée ({faults[0]}) ; "
                                     f"moteur distant, rôle {spec['role']}",
                                output=output, raw=raw, context=context, config=config,
                                **measures), ""
        notes = []
        if context.truncated:
            notes.append(f"contexte tronqué : {', '.join(context.truncated[:5])}")
        if output.pop("_dropped", 0):
            notes.append("constats sans citation exacte écartés")
        text = "\n".join([render(output), *notes])
        return self._record(request, spec, "ok", codex.NAME, text=text, output=output, raw=raw,
                            context=context, config=config, **measures), ""

    def _remote(self, request: Request, spec: Mapping[str, Any], reason: str,
                **measures: object) -> Result:
        """Rend la main à l'assistant."""
        return self._record(request, spec, "remote", "remote", reason=reason, text=(
            f"moteur distant, rôle {spec['role']} : {reason}"), **measures)

    def _local(self, request: Request, spec: Mapping[str, Any],
               config: engine.EngineConfig, earlier: str = "") -> Result:
        """Exécute la tâche sur le moteur local, ou diffère, ou rend la main.

        ``earlier`` : échec d'un moteur essayé avant, ajouté au motif d'un retour
        à l'assistant.
        """
        def remote(reason: str, **measures: object) -> Result:
            return self._remote(request, spec, "; ".join(filter(None, [earlier, reason])),
                                **measures)

        context = self.context(request, spec)
        lease = engine.lease_module(self.repo.root)
        directory = lease.runtime_dir() if lease else None
        if lease is None or directory is None:
            return remote("coordination GPU indisponible")
        start = time.monotonic()
        busy_text = ""
        with ExitStack() as stack:
            try:
                granted = stack.enter_context(lease.inference_slot(
                    directory, config.props_url, config.queue_seconds))
            except OSError as error:
                return remote(f"coordination GPU indisponible : {error}")
            waited = time.monotonic() - start
            if not granted:
                busy_text = "GPU réservé ou inférence en cours"
            else:
                others = engine.foreign_compute(config.ignore_processes)
                busy_text = f"GPU utilisé par {', '.join(others)}" if others else ""
            if not busy_text:
                def busy(tick: int) -> str:
                    if lease.priority_active(directory):
                        return "traitement d'images prioritaire"
                    if tick % engine.FOREIGN_EVERY == 0:
                        return ", ".join(engine.foreign_compute(config.ignore_processes))
                    return ""
                try:
                    return self._infer(request, spec, config, context, busy, waited)
                except engine.Preempted as error:
                    busy_text = f"interrompu : {error}"
                except engine.EngineError as error:
                    return remote(f"moteur local : {error}",
                                        model=config.model, wait_s=waited,
                                        seconds=time.monotonic() - start - waited)
        if spec["on_busy"] == "defer":
            return self._record(request, spec, "deferred", LOCAL, model=config.model,
                                reason=busy_text, wait_s=waited,
                                text=f"différé ({busy_text}) ; reprise : board pending")
        return remote(busy_text, model=config.model, wait_s=waited)

    def _infer(self, request: Request, spec: Mapping[str, Any], config: engine.EngineConfig,
               context: Context, busy: Callable[[int], str], waited: float) -> Result:
        """Interroge le modèle, contrôle la réponse, corrige une fois au plus."""
        messages = [{"role": "system", "content": self.system(spec)},
                    {"role": "user", "content": context.prompt}]
        body = {"temperature": spec["temperature"], "seed": 1,
                "max_tokens": spec["max_output_tokens"], **spec.get("extra", {}),
                "response_format": {"type": "json_schema", "json_schema": {
                    "name": request.task.replace("-", "_"), "strict": True,
                    "schema": json.loads(spec["schema"])}}}
        totals: dict[str, Any] = {"prompt_tokens": 0, "output_tokens": 0, "seconds": 0.0}
        faults: list[str] = []
        raw, output, attempt, restarts = "", {}, 0, 0
        reply = engine.Reply()
        for attempt in range(1, spec["attempts"] + 1):
            reply = engine.request(config, {**body, "messages": messages}, busy)
            raw = reply.text
            totals["seconds"] += reply.seconds
            restarts += reply.restarts
            for name, value in (("prompt_tokens", reply.prompt_tokens),
                                ("output_tokens", reply.output_tokens)):
                totals[name] = None if value is None or totals[name] is None else totals[name] + value
            output, faults = check(spec["check"], raw, context, self.repo, request)
            if reply.finish == "length":
                faults = ["réponse tronquée : plus courte"]
            if not faults:
                break
            messages = messages[:2] + [
                {"role": "assistant", "content": raw},
                {"role": "user", "content": "Corrige : " + " ; ".join(faults[:5])}]
        measures = {"model": reply.model or config.model, "attempts": attempt, "wait_s": waited,
                    "prompt_tps": reply.prompt_tps, "output_tps": reply.output_tps, **totals}
        restarted = "serveur relancé pendant la requête" if restarts else ""
        if faults:
            return self._record(request, spec, "invalid", LOCAL,
                                reason="; ".join(filter(None, [*faults, restarted]))[:400],
                                text=f"production locale refusée ({faults[0]}) ; "
                                     f"moteur distant, rôle {spec['role']}",
                                output=output, raw=raw, context=context, config=config, **measures)
        notes = []
        if context.truncated:
            notes.append(f"contexte tronqué : {', '.join(context.truncated[:5])}")
        if output.pop("_dropped", 0):
            notes.append("constats sans citation exacte écartés")
        text = "\n".join([render(output), *notes])
        return self._record(request, spec, "ok", LOCAL, text=text, output=output, raw=raw,
                            reason=restarted, context=context, config=config, **measures)

    def _record(self, request: Request, spec: Mapping[str, Any], status: str, name: str, *,
                text: str, output: Mapping[str, Any] | None = None, raw: str = "",
                context: Context | None = None,
                config: engine.EngineConfig | codex.CodexConfig | None = None,
                **columns: object) -> Result:
        """Enregistre la délégation et ses pièces, et borne le texte rendu."""
        files = {p.partition("::")[0]: self.repo.digest(p.partition("::")[0]) for p in (
            context.sources if context else request.paths)}
        key = self.fingerprint(request.task, config) if config else ""
        run = 0
        if not self.board.read_only:
            run = self.board.add_run(
                item=request.item, task=request.task, role=spec["role"], engine=name, policy=key,
                status=status, request=json.dumps(asdict(request), ensure_ascii=False),
                files=json.dumps(files), **columns)
            folder = self.board.path.parent / "runs" / str(run)
            if context is not None or output:
                folder.mkdir(parents=True, exist_ok=True, mode=0o700)
                (folder / "prompt.txt").write_text(context.prompt if context else "", encoding="utf-8")
                (folder / "response.txt").write_text(raw, encoding="utf-8")
                (folder / "output.json").write_text(
                    json.dumps(output or {}, ensure_ascii=False, indent=1), encoding="utf-8")
        limit = spec["return_chars"]
        body = text if len(text) <= limit else (
            text[:limit] + f"\n… {len(text) - limit} caractères de plus : board_query run={run}")
        head = f"r{run} {status} {name}"
        if name in DELEGATES and status == "ok":
            kind = "locaux" if name == LOCAL else name.capitalize()
            head += (f" {columns.get('model')} {float(str(columns.get('seconds'))):.0f} s, "
                     f"{columns.get('prompt_tokens')}+{columns.get('output_tokens')} tokens {kind}")
        shown = f"{head}\n{body}"
        if run:
            self.board.update_run(run, returned_chars=len(shown))
        return Result(run, status, name, shown, dict(output or {}))

    def output(self, run: int) -> dict[str, Any]:
        """Relit la production d'une délégation."""
        path = self.board.path.parent / "runs" / str(self.board.run(run)["id"]) / "output.json"
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise BoardError(f"r{run} : production illisible ({error})") from error
        return value if isinstance(value, dict) else {}

    def apply(self, run: int, target: str = "") -> str:
        """Écrit une production dans l'arbre de travail et retourne le fichier écrit.

        Refuse une production invalide, un fichier modifié depuis la délégation et
        l'écrasement d'un fichier de tests existant.
        """
        row = self.board.run(run)
        if row["status"] != "ok" or row["engine"] != LOCAL:
            raise BoardError(f"r{run} n'est pas une production locale valide")
        output, request = self.output(run), json.loads(row["request"])
        files = json.loads(row["files"])
        kind = self.spec(row["task"])["check"]
        if kind == "tests":
            if not re.fullmatch(r"tests/test_\w+\.py", target):
                raise BoardError("--target tests/test_<module>.py obligatoire")
            path = self.repo.root / target
            if path.exists():
                raise BoardError(f"{target} existe déjà : fusionner à la main")
            path.write_text(output["code"].rstrip() + "\n", encoding="utf-8")
            return target
        if kind not in ("section", "edits"):
            raise BoardError(f"{row['task']} ne produit pas de fichier")
        name = request["paths"][0].partition("::")[0]
        if self.repo.digest(name) != files[name]:
            raise BoardError(f"{name} modifié depuis la délégation")
        path = self.repo.root / name
        text = path.read_text(encoding="utf-8")
        if kind == "section":
            start, end = section_span(text, request["target"])
            if start < 0:
                raise BoardError(f"section introuvable dans {name}")
            tail = text[end:]
            new = output["section"].strip("\n") + "\n" + ("\n" if tail else "")
            text = text[:start] + new + tail
        else:
            text, faults = edit(text, output["edits"], name)
            if faults:
                raise BoardError("; ".join(faults))
        path.write_text(text, encoding="utf-8")
        return name

    def pending(self) -> list[str]:
        """Reprend les délégations différées récentes, dans l'ordre d'arrivée."""
        limit = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - PENDING_DAYS * 86400))
        out = []
        for row in reversed(self.board.runs(status="deferred", since=limit)):
            data = json.loads(row["request"])
            data["paths"] = tuple(data["paths"])
            try:
                result = self.run(Request(**data))
            except (BoardError, RepoError) as error:
                self.board.update_run(row["id"], status="error", reason=str(error)[:400])
                out.append(f"r{row['id']} abandonné : {error}")
                continue
            self.board.update_run(row["id"], status="resumed", reason=f"repris par r{result.run}")
            out.append(result.text)
            if result.status == "deferred":
                break  # GPU toujours occupé
        return out


def extract(text: str, name: str) -> str:
    """Extrait une fonction ou une classe Python, décorateurs compris."""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return ""
    lines = text.splitlines(keepends=True)
    for node in ast.walk(tree):
        if (isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                and node.name == name):
            first = min([node.lineno, *(d.lineno for d in node.decorator_list)])
            return "".join(lines[first - 1:node.end_lineno])
    return ""


def edit(text: str, edits: Sequence[Mapping[str, str]], name: str) -> tuple[str, list[str]]:
    """Applique des remplacements uniques ; retourne le texte et les anomalies."""
    for change in edits:
        count = text.count(change["search"]) if change["search"] else 0
        if count != 1:
            return text, [f"search présent {count} fois dans {name}, attendu 1"]
        text = text.replace(change["search"], change["replace"])
    if name.endswith(".py"):
        try:
            compile(text, name, "exec", dont_inherit=True)
        except (SyntaxError, ValueError) as error:
            return text, [f"Python invalide après modification : {error}"]
    return text, []


def _tests_changed(diff: str) -> bool:
    """Vrai si un chemin ou une ligne modifiée du diff parle de tests."""
    lines = diff.splitlines()
    if lines and not lines[0].endswith(NEW):
        lines = [line for line in lines if line.startswith(("+", "-"))]
    return any(map(_TESTS.search, lines))


def check(kind: str, raw: str, context: Context, repo: Repo,
          request: Request) -> tuple[dict[str, Any], list[str]]:
    """Contrôle une réponse sans LLM ; retourne la production et ses anomalies."""
    try:
        out = json.loads(raw)
        if not isinstance(out, dict):
            raise ValueError("objet attendu")
    except ValueError as error:
        return {}, [f"JSON invalide : {error}"]
    faults: list[str] = []
    everything = "\n".join(context.sources.values())
    try:
        if kind == "commit":
            subject, body = out["subject"].strip(), out["body"].strip()
            out.update(subject=subject, body=body)
            if not 10 <= len(subject) <= 72 or subject.endswith(".") or "\n" in subject:
                faults.append("subject: 10-72 characters, one line, no final period")
            if not body.startswith("- "):
                faults.append('body: bullet points starting with "- "')
            if len(_FRENCH.findall(subject + body)) > 2:
                faults.append("write in English")
            if _CLAIMED.search(body):
                faults.append("do not claim that tests or verifications were run")
            if _TESTS.search(body) and not any(map(_tests_changed, context.sources.values())):
                faults.append("no mention of tests: none in the changed lines")
            cited = set(re.findall(r"\b[\w/-]+\.(?:py|md|toml|sh|json)\b", subject + " " + body))
            unknown = [c for c in cited if c not in context.prompt]
            if unknown:
                faults.append(f"unknown files: {', '.join(unknown[:3])}")
        elif kind == "summary":
            unknown = [c["file"] for c in out["changes"] if c["file"] not in context.sources]
            if unknown or not out["changes"]:
                faults.append(f"fichiers absents du diff : {', '.join(unknown[:3]) or 'liste vide'}")
        elif kind == "quotes":
            kept = [e for e in out["evidence"] if _quoted(e, context)]
            if out["answer"].strip() != "INCONNU" and not kept:
                faults.append("aucun extrait copié mot pour mot des fichiers")
            out["evidence"] = kept
        elif kind == "findings":
            kept = [f for f in out["findings"] if _quoted(f, context)]
            out["_dropped"] = len(out["findings"]) - len(kept)
            out["findings"] = kept
        elif kind == "section":
            page = request.paths[0]
            old = context.sources[page]
            if out["section"].strip().splitlines()[0] != old.strip().splitlines()[0]:
                faults.append("conserver exactement le titre de la section")
            if section_span(out["section"].strip(), request.target)[1] < len(out["section"].strip()):
                faults.append("une seule section attendue")
            if len(out["section"]) > SECTION_GROWTH * len(old) + SECTION_MARGIN:
                faults.append("section trop allongée : ne changer que ce qui est faux")
            claims = [m.group() for m in _VERIFIED.finditer(out["section"]) if m.group() not in old]
            if claims:
                faults.append(f"vérification affirmée sans preuve : {claims[0]}")
            faults += [f"référence inconnue : {u}" for u in unknown_references(
                repo, page, out["section"]) if u not in everything]
        elif kind == "tests":
            match = _FENCE.match(out["code"].strip())
            out["code"] = match.group(1) if match else out["code"]
            tree = ast.parse(out["code"])
            names = [n.name for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)
                     and n.name.startswith("test_")]
            if len(names) < 2 or len(names) != len(set(names)):
                faults.append("au moins deux tests, de noms distincts")
            if not any(isinstance(n, (ast.Assert, ast.With)) for n in ast.walk(tree)):
                faults.append("aucune vérification")
        elif kind == "edits":
            name = request.paths[0].partition("::")[0]
            text = (repo.root / name).read_text(encoding="utf-8")
            new, problems = edit(text, out["edits"], name)
            faults += problems or ([] if new != text else ["aucune modification"])
        else:
            raise BoardError(f"contrôle inconnu : {kind}")
    except (KeyError, TypeError, AttributeError, IndexError, SyntaxError) as error:
        faults.append(f"réponse non conforme : {type(error).__name__} {error}")
    return out, faults


def _quoted(entry: Mapping[str, str], context: Context) -> bool:
    """Vérifie qu'une citation figure dans le fichier annoncé, aux espaces près."""
    quote = " ".join(entry["quote"].split())
    source = " ".join(context.sources.get(entry["file"], "").split())
    return len(quote) >= 4 and quote in source


def _checks_digest() -> str:
    """Empreinte du code qui contrôle les réponses, calculée au chargement du module."""
    parts = [inspect.getsource(f) for f in (
        check, _quoted, _tests_changed, edit, unknown_references, section_span)]
    parts += [f"{p.pattern}/{p.flags}" for p in (_FENCE, _CLAIMED, _TESTS, _VERIFIED, _FRENCH)]
    parts.append(f"{SECTION_GROWTH}/{SECTION_MARGIN}/{NEW}")
    return hashlib.sha256("\n".join(parts).encode()).hexdigest()


CHECKS_DIGEST = _checks_digest()


def render(output: Mapping[str, Any]) -> str:
    """Présente une production de façon compacte."""
    if "subject" in output:
        return f"{output['subject']}\n\n{output['body']}"
    if "changes" in output:
        return "\n".join(f"- {c['file']} [{c['impact']}] {c['change']}" for c in output["changes"])
    if "answer" in output:
        return "\n".join([output["answer"], *(
            f"> {e['file']} : {e['quote']}" for e in output["evidence"])])
    if "findings" in output:
        return "\n".join(f"- {f['file']} « {f['quote'].strip()} » : {f['problem']}"
                         for f in output["findings"]) or "aucun constat (ne vaut pas relecture)"
    if "section" in output:
        return f"section prête ({len(output['section'])} caractères) : board apply, puis git diff"
    if "code" in output:
        names = re.findall(r"^\s*def (test_\w+)", output["code"], re.M)
        return f"tests prêts : {', '.join(names)} ; board apply --target tests/test_<module>.py"
    if "edits" in output:
        return f"{len(output['edits'])} modification(s) prête(s) : board apply, puis git diff"
    return str(output.get("text", ""))


def facts(repo: Repo, board: Board) -> str:
    """Établit l'état de reprise sans LLM : branche, changements, tableau, contrôles."""
    base = repo.base()
    changed = repo.changes(base)
    groups: dict[str, int] = {}
    for path in changed:
        top = path.split("/")[0]
        groups[top] = groups.get(top, 0) + 1
    out = [f"branche {repo.branch} · base {base[:12]} · {len(changed)} fichiers modifiés",
           "  " + " · ".join(f"{k} {v}" for k, v in sorted(groups.items(), key=lambda x: -x[1])[:10])]
    recent = sorted((p for p in changed if (repo.root / p).is_file()),
                    key=lambda p: -(repo.root / p).stat().st_mtime)[:8]
    out.append(f"derniers modifiés : {', '.join(recent)}")
    active = board.items(active=True)
    out += [views.line(r) for r in active[:8]]
    try:
        pending = len(board.runs(status="deferred"))
    except sqlite3.Error:
        pending = 0
    if pending:
        out.append(f"délégations différées : {pending}")
    return "\n".join(out)


def report(board: Board, days: int) -> str:
    """Bilan par tâche : recours, issues, tokens locaux et tokens rendus.

    Les tokens rendus sont estimés à quatre caractères par token. Le gain net ne
    compte que les productions acceptées ou corrigées ; il suppose que
    l'assistant aurait lu le même contexte et produit une sortie équivalente.
    Les productions Codex comptent avec les productions locales (colonne
    ``loc.``) ; leurs tokens sont ceux du compte OpenAI.
    """
    since = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - days * 86400))
    lines = [f"{'tâche':16} {'dem.':>5} {'loc.':>5} {'rep.':>5} {'diff':>5} {'acc':>4} {'cor':>4} "
             f"{'rej':>4} {'tok.loc':>9} {'rendus':>7} {'gain':>8} {'s/prod':>7}"]
    groups: dict[str, list[sqlite3.Row]] = {}
    for row in board.runs(since=since):
        groups.setdefault(row["task"], []).append(row)
    for task, rows in sorted(groups.items()):
        ok = [r for r in rows if r["status"] == "ok" and r["engine"] in DELEGATES]
        counts = {o: sum(r["outcome"] == o for r in ok) for o in ("accepted", "edited", "rejected")}
        takeover = sum(r["status"] in ("remote", "invalid") for r in rows)
        local = sum((r["prompt_tokens"] or 0) + (r["output_tokens"] or 0) for r in rows)
        back = sum(r["returned_chars"] for r in rows) // 4
        useful = sum((r["prompt_tokens"] or 0) + (r["output_tokens"] or 0) for r in ok
                     if r["outcome"] in ("accepted", "edited"))
        mean = sum(r["seconds"] for r in ok) / len(ok) if ok else 0.0
        lines.append(f"{task:16} {len(rows):5} {len(ok):5} {takeover:5} "
                     f"{sum(r['status'] == 'deferred' for r in rows):5} {counts['accepted']:4} "
                     f"{counts['edited']:4} {counts['rejected']:4} {local:9} {back:7} "
                     f"{useful - back if ok else -back:8} {mean:7.1f}")
    lines.append("gain : estimation (tokens locaux des productions utiles moins tokens rendus) ; "
                 "productions sans issue non créditées.")
    return "\n".join(lines)
