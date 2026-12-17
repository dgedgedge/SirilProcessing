"""Moteur Codex (OpenAI) : appel non interactif, isolé et borné, du CLI ``codex``.

Contrairement au moteur local, ce moteur envoie le contexte de la tâche aux
serveurs d'OpenAI, sur le compte ChatGPT connecté dans Codex. Il n'est utilisé
que s'il est activé dans la table ``[codex]`` de la configuration de la machine
(``engine.toml``, voir :func:`agentboard.engine.config_path`) et seulement pour
les tâches dont la politique le cite. Voir ``docs/agents/DELEGATION.md``.

Codex est un agent : il est lancé sans configuration utilisateur, sans session
conservée, en lecture seule, sans shell, connecteurs, greffons, navigateur ni
recherche web, dans un répertoire vide, et sans ``AGENTS.md`` du projet.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time
import tomllib
from typing import Any

from .engine import EngineError, Reply, config_path

NAME = "codex"
# Fonctions de Codex désactivées : outils d'exécution, de lecture d'image, de
# navigation, sous-agents, connecteurs et greffons (liste de Codex 0.176, actifs
# par défaut compris). Un nom inconnu d'une autre version est ignoré.
DISABLED = ("shell_tool", "unified_exec", "unified_exec_tty", "code_mode_host",
            "view_image", "image_generation", "multi_agent", "apps", "plugins",
            "remote_plugin", "browser_use", "browser_use_external", "in_app_browser",
            "computer_use", "in_app_local_automation", "skill_mcp_dependency_install",
            "tool_suggest", "hooks", "memories")
# Message d'échec d'un compte sans quota : limite d'usage ou de débit, crédits.
_EXHAUSTED = re.compile(
    r"usage.?limit|rate.?limit|quota|\b429\b|too many requests|credits?\b|insufficient", re.I)
WORK_DIR = "tmp/codex-delegate"  # sous la racine du dépôt, invisible de Git
# Seuls réglages admis dans [codex.extra] : aucun ne peut lever l'isolation.
EXTRA_KEYS = ("model_reasoning_effort", "model_reasoning_summary", "model_verbosity",
              "service_tier")


class Exhausted(EngineError):
    """Quota du compte épuisé : la demande passe au moteur suivant."""


@dataclass(frozen=True)
class CodexConfig:
    """Moteur Codex de la machine.

    Attributes
    ----------
    binary : str
        Exécutable ``codex``.
    model : str
        Modèle demandé ; vide pour le modèle par défaut de Codex.
    extra : dict
        Réglages transmis par ``-c``, parmi ``EXTRA_KEYS`` ; ils entrent dans
        l'empreinte des tâches.
    max_seconds : float
        Durée maximale d'un appel (s).
    review_seconds : float
        Durée maximale d'une relecture confiée à Codex (s), plus longue qu'une
        prélecture (:mod:`agentboard.review_codex`).
    """

    binary: str
    model: str = ""
    extra: dict[str, Any] = field(default_factory=dict)
    max_seconds: float = 300.0
    review_seconds: float = 1200.0


def find_binary() -> str | None:
    """Cherche ``codex`` dans le ``PATH``, puis dans l'extension VS Code d'OpenAI.

    Entre plusieurs versions de l'extension, la plus récemment installée l'emporte.
    """
    found = shutil.which("codex")
    if found:
        return found
    candidates = list(Path.home().glob(".vscode/extensions/openai.chatgpt-*/bin/*/codex"))
    candidates = [p for p in candidates if os.access(p, os.X_OK)]
    return str(max(candidates, key=lambda p: p.stat().st_mtime)) if candidates else None


def load() -> CodexConfig | None:
    """Lit la table ``[codex]`` ; ``None`` si elle est absente ou non activée.

    Le moteur exige ``enabled = true`` explicite : il envoie le code hors de la
    machine. Il ne dépend pas de l'activation du moteur local.

    Raises
    ------
    EngineError
        Fichier illisible, champ invalide ou exécutable introuvable.
    """
    path = config_path()
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8")).get(NAME)
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as error:
        raise EngineError(f"{path} : {error}") from error
    if not isinstance(data, dict) or data.get("enabled") is not True:
        return None
    try:
        binary = str(data.get("binary") or find_binary() or "")
        if not binary:
            raise ValueError("exécutable codex introuvable : renseigner [codex] binary")
        config = CodexConfig(binary=binary, model=str(data.get("model", "")),
                             extra=dict(data.get("extra", {})),
                             max_seconds=float(data.get("max_seconds", 300)),
                             review_seconds=float(data.get("review_seconds", 1200)))
        for name in ("max_seconds", "review_seconds"):
            value = getattr(config, name)
            if not (math.isfinite(value) and value > 0):
                raise ValueError(f"{name} doit être positif et fini")
        refused = sorted(set(config.extra) - set(EXTRA_KEYS))
        if refused:
            raise ValueError(f"extra n'admet que {', '.join(EXTRA_KEYS)} : {', '.join(refused)}")
    except (TypeError, ValueError) as error:
        raise EngineError(f"{path} [codex] : {error}") from error
    return config


def command(config: CodexConfig, schema: Path, work: Path) -> list[str]:
    """Construit la ligne de commande isolée ; la consigne est lue sur l'entrée."""
    args = [config.binary, "exec", "--ephemeral", "--json", "--sandbox", "read-only",
            "--skip-git-repo-check", "--ignore-user-config", "--ignore-rules",
            "-c", "approval_policy=never", "-c", "project_doc_max_bytes=0",
            "-c", "web_search=disabled", "--cd", str(work), "--output-schema", str(schema)]
    for name in DISABLED:
        args += ["--disable", name]
    if config.model:
        args += ["--model", config.model]
    for key, value in config.extra.items():
        args += ["-c", f"{key}={json.dumps(value)}"]
    return [*args, "-"]


def parse(stdout: str) -> tuple[str, Reply, str]:
    """Lit les événements JSONL de ``codex exec --json``.

    Returns
    -------
    tuple
        Dernier message de l'agent, mesures (tokens), et message d'échec ou ``""``.
    """
    reply, text, failure = Reply(), "", ""
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        kind = event.get("type")
        item = event.get("item") or {}
        if kind == "item.completed" and item.get("type") == "agent_message":
            text = str(item.get("text", ""))
        elif kind == "turn.completed":
            usage = event.get("usage") or {}
            reply.prompt_tokens = usage.get("input_tokens")
            reply.output_tokens = usage.get("output_tokens")
        elif kind == "turn.failed":
            failure = str((event.get("error") or {}).get("message", "échec du tour"))
        elif kind == "error" and not failure:
            failure = str(event.get("message", "erreur"))
    return text, reply, failure


def request(config: CodexConfig, prompt: str, schema: dict[str, Any], root: Path) -> Reply:
    """Soumet une consigne à Codex et rend sa réponse JSON brute.

    Parameters
    ----------
    config : CodexConfig
        Moteur.
    prompt : str
        Consigne complète : Codex n'a pas de message système séparé.
    schema : dict
        Schéma JSON imposé à la réponse.
    root : pathlib.Path
        Racine du dépôt ; un répertoire jetable est créé sous ``WORK_DIR``
        puis supprimé.

    Raises
    ------
    Exhausted
        Quota du compte épuisé.
    EngineError
        Exécutable absent, délai dépassé, échec signalé ou réponse vide.
    """
    base = root / WORK_DIR
    base.mkdir(parents=True, exist_ok=True)
    start = time.monotonic()
    with tempfile.TemporaryDirectory(dir=base) as folder:
        work = Path(folder) / "work"
        work.mkdir()
        schema_file = Path(folder) / "schema.json"
        schema_file.write_text(json.dumps(schema), encoding="utf-8")
        try:
            done = subprocess.run(command(config, schema_file, work), input=prompt,
                                  capture_output=True, text=True, errors="replace",
                                  timeout=config.max_seconds, check=False)
        except subprocess.TimeoutExpired as error:
            raise EngineError(f"délai de {config.max_seconds:.0f} s dépassé") from error
        except OSError as error:
            raise EngineError(f"lancement impossible : {error}") from error
    text, reply, failure = parse(done.stdout)
    reply.seconds, reply.model = time.monotonic() - start, config.model or NAME
    if done.returncode != 0 or failure:
        lines = done.stderr.strip().splitlines()
        message = failure or (lines[-1] if lines else f"code {done.returncode}")
        if _EXHAUSTED.search(message):
            raise Exhausted(f"quota épuisé : {message[:200]}")
        raise EngineError(message[:300])
    if not text:
        raise EngineError("réponse vide")
    reply.text, reply.finish = text, "stop"
    return reply
