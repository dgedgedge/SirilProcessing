"""Client d'un moteur local compatible OpenAI, interruptible et borné.

La configuration de la machine est hors du dépôt, dans
``$XDG_CONFIG_HOME/agent-board/engine.toml``. Son absence désactive le moteur.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field, replace
import http.client
import importlib.util
import json
import os
from pathlib import Path
import socket
import subprocess
import threading
import time
import tomllib
from types import ModuleType
from typing import Any
from urllib.parse import urlsplit

WATCH_S = 0.5  # période de surveillance de la priorité
FOREIGN_EVERY = 4  # périodes entre deux lectures de nvidia-smi
RESTART_S = 30.0  # attente maximale d'un serveur relancé par son service
LOOPBACK = ("127.0.0.1", "localhost", "::1")


class EngineError(Exception):
    """Moteur absent, inaccessible ou réponse inexploitable."""


class Preempted(EngineError):
    """Requête interrompue au profit d'un traitement d'images."""


class Dropped(EngineError):
    """Connexion perdue avant tout token : le serveur s'est arrêté."""


class Unavailable(EngineError):
    """Serveur arrêté ou modèle en cours de chargement."""


@dataclass(frozen=True)
class EngineConfig:
    """Moteur de la machine.

    Attributes
    ----------
    base_url, model : str
        API et identifiant du modèle ; seule une adresse locale est admise.
    extra : dict
        Champs ajoutés à chaque requête, par exemple ``chat_template_kwargs``.
    max_seconds : float
        Durée maximale d'une requête, chargement du modèle compris.
    queue_seconds : float
        Attente maximale de la place d'inférence.
    ignore_processes : tuple of str
        Processus CUDA qui ne sont pas considérés comme concurrents.
    """

    base_url: str
    model: str
    extra: dict[str, Any] = field(default_factory=dict)
    max_seconds: float = 150.0
    queue_seconds: float = 20.0
    ignore_processes: tuple[str, ...] = ("llama-server",)

    @property
    def props_url(self) -> str:
        """Adresse d'état du serveur llama.cpp."""
        return self.base_url.rstrip("/").removesuffix("/v1") + "/props"


@dataclass
class Reply:
    """Réponse et mesures d'une requête ; un compteur inconnu vaut ``None``."""

    text: str = ""
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    finish: str = ""
    model: str = ""
    prompt_tokens: int | None = None
    output_tokens: int | None = None
    prompt_tps: float | None = None
    output_tps: float | None = None
    seconds: float = 0.0
    first_token_s: float | None = None
    restarts: int = 0  # arrêts du serveur repris pendant la requête


def config_path() -> Path:
    """Retourne le chemin de la configuration de la machine."""
    override = os.environ.get("AGENT_BOARD_ENGINE")
    if override:
        return Path(override)
    xdg = os.environ.get("XDG_CONFIG_HOME", "")
    base = Path(xdg) if os.path.isabs(xdg) else Path.home() / ".config"
    return base / "agent-board/engine.toml"


def load() -> EngineConfig | None:
    """Lit la configuration ; ``None`` si le moteur local n'est pas configuré.

    Raises
    ------
    EngineError
        Fichier illisible, champ invalide ou adresse non locale.
    """
    path = config_path()
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as error:
        raise EngineError(f"{path} : {error}") from error
    if data.get("enabled", True) is not True:
        return None
    try:
        config = EngineConfig(
            base_url=str(data["base_url"]), model=str(data["model"]),
            extra=dict(data.get("extra", {})),
            max_seconds=float(data.get("max_seconds", 150)),
            queue_seconds=float(data.get("queue_seconds", 20)),
            ignore_processes=tuple(data.get("ignore_processes", ["llama-server"])))
        target = urlsplit(config.base_url)
        if target.scheme != "http" or target.hostname not in LOOPBACK or not target.port:
            raise ValueError("base_url doit être une adresse HTTP locale avec port")
        if not (config.max_seconds > 0 and config.queue_seconds >= 0):
            raise ValueError("durées invalides")
    except (KeyError, TypeError, ValueError) as error:
        raise EngineError(f"{path} : {error}") from error
    return config


def lease_module(root: Path) -> ModuleType | None:
    """Charge ``lib/gpu_lease.py`` sans importer le paquet ``lib``."""
    path = root / "lib/gpu_lease.py"
    if not path.is_file():
        return None
    spec = importlib.util.spec_from_file_location("agentboard_gpu_lease", path)
    if spec is None or spec.loader is None:
        return None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def foreign_compute(ignore: tuple[str, ...]) -> list[str]:
    """Processus CUDA non ignorés ; vide sans ``nvidia-smi``.

    Complète les verrous pour les programmes qui ne les connaissent pas ; ne
    prédit pas leurs allocations futures.
    """
    try:
        result = subprocess.run(
            ["nvidia-smi", "--query-compute-apps=pid,process_name", "--format=csv,noheader"],
            text=True, capture_output=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return []
    if result.returncode:
        return []
    names = []
    for text in result.stdout.splitlines():
        pid, _, name = text.partition(", ")
        if name and not any(Path(name).name == i for i in ignore):
            names.append(f"{Path(name).name} ({pid.strip()})")
    return names


def gpu_memory_mib() -> int | None:
    """Mémoire GPU utilisée en Mio, toutes applications ; ``None`` si inconnue."""
    try:
        result = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
            text=True, capture_output=True, timeout=5)
        return int(result.stdout.split()[0])
    except (OSError, subprocess.TimeoutExpired, ValueError, IndexError):
        return None


def request(config: EngineConfig, body: dict[str, Any],
            busy: Callable[[int], str] = lambda tick: "") -> Reply:
    """Envoie une requête, reprise une fois si le serveur s'arrête avant de répondre.

    llama.cpp peut s'arrêter en rechargeant un modèle endormi ; son service le
    relance. La reprise reste soumise à ``busy`` et au délai total de la requête.
    Mêmes paramètres et erreurs que ``_once``.
    """
    start = time.monotonic()
    try:
        return _once(config, body, busy)
    except Dropped as error:
        dropped = error
    limit, tick = start + config.max_seconds, 0
    deadline = min(limit, time.monotonic() + RESTART_S)
    while time.monotonic() < deadline:
        time.sleep(WATCH_S)
        tick += 1
        reason = busy(tick)
        if reason:
            raise Preempted(reason)
        left = limit - time.monotonic()
        if left <= 0:
            break
        try:
            reply = _once(replace(config, max_seconds=left), body, busy)
        except Unavailable:
            continue
        reply.seconds, reply.restarts = time.monotonic() - start, 1
        return reply
    raise EngineError(f"{dropped} ; serveur non relancé")


def _once(config: EngineConfig, body: dict[str, Any], busy: Callable[[int], str]) -> Reply:
    """Envoie une requête en flux et peut l'interrompre à tout moment.

    Parameters
    ----------
    config : EngineConfig
        Moteur local.
    body : dict
        Corps ``chat/completions`` ; ``extra`` est ajouté par défaut.
    busy : callable
        Appelé périodiquement ; un texte non vide interrompt la requête.

    Raises
    ------
    Unavailable, Dropped
        Serveur arrêté ou en chargement ; connexion perdue avant tout token.
    Preempted
        ``busy`` a demandé l'arrêt ; la connexion est fermée, ce qui annule la
        génération côté serveur.
    EngineError
        Connexion, HTTP, délai ou réponse invalide.
    """
    target = urlsplit(config.base_url)
    payload = json.dumps({**config.extra, "model": config.model, **body, "stream": True,
                          "stream_options": {"include_usage": True}})
    link = http.client.HTTPConnection(target.hostname or "", target.port,
                                      timeout=config.max_seconds)
    stop, reason = threading.Event(), [""]
    start = time.monotonic()

    def watch() -> None:
        """Ferme la connexion si le GPU est réclamé ou le délai dépassé."""
        tick = 0
        while not stop.wait(WATCH_S):
            tick += 1
            reason[0] = busy(tick)
            if not reason[0] and time.monotonic() - start > config.max_seconds:
                reason[0] = "délai"
            if reason[0]:
                try:
                    connection.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass  # déjà fermée
                return

    reply = Reply()
    try:
        link.connect()
        # http.client détache sa socket à la lecture : garder la référence.
        connection = link.sock
        threading.Thread(target=watch, daemon=True).start()
        link.request("POST", target.path.rstrip("/") + "/chat/completions", payload,
                     {"Content-Type": "application/json"})
        answer = link.getresponse()
        if answer.status != 200:
            kind = Unavailable if answer.status == 503 else EngineError
            raise kind(f"HTTP {answer.status} : {answer.read(400).decode('utf-8', 'replace')}")
        done = _read(answer, reply, start)
    except (OSError, http.client.HTTPException, ValueError) as error:
        if reason[0] and reason[0] != "délai":
            raise Preempted(reason[0]) from error
        kind = EngineError
        if not reason[0] and isinstance(error, ConnectionRefusedError):
            kind = Unavailable
        elif not reason[0] and reply.first_token_s is None and isinstance(
                error, (ConnectionError, http.client.HTTPException)):
            kind = Dropped
        raise kind(reason[0] or f"{type(error).__name__}: {error}") from error
    finally:
        stop.set()
        link.close()
    reply.seconds = time.monotonic() - start
    if not done:
        if reason[0] and reason[0] != "délai":
            raise Preempted(reason[0])
        if not reason[0] and reply.first_token_s is None:
            raise Dropped("serveur arrêté avant de répondre")
        raise EngineError(reason[0] or "réponse interrompue")
    return reply


def _read(answer: http.client.HTTPResponse, reply: Reply, start: float) -> bool:
    """Lit le flux d'événements ; vrai si sa fin normale a été reçue."""
    parts: list[str] = []
    calls: dict[int, dict[str, Any]] = {}
    done = False
    for raw in answer:
        text = raw.decode("utf-8", "replace").strip()
        if not text.startswith("data:"):
            continue
        data = text[5:].strip()
        if data == "[DONE]":
            done = True
            break
        chunk = json.loads(data)
        if "error" in chunk:
            raise ValueError(str(chunk["error"])[:300])
        reply.model = chunk.get("model") or reply.model
        for choice in chunk.get("choices") or []:
            delta = choice.get("delta") or {}
            if reply.first_token_s is None and (delta.get("content") or delta.get("tool_calls")):
                reply.first_token_s = time.monotonic() - start
            if delta.get("content"):
                parts.append(delta["content"])
            for call in delta.get("tool_calls") or []:
                slot = calls.setdefault(call.get("index", 0), {"name": "", "arguments": ""})
                function = call.get("function") or {}
                slot["name"] += function.get("name") or ""
                slot["arguments"] += function.get("arguments") or ""
            reply.finish = choice.get("finish_reason") or reply.finish
        usage, timings = chunk.get("usage") or {}, chunk.get("timings") or {}
        reply.prompt_tokens = usage.get("prompt_tokens", reply.prompt_tokens)
        reply.output_tokens = usage.get("completion_tokens", reply.output_tokens)
        reply.prompt_tps = timings.get("prompt_per_second", reply.prompt_tps)
        reply.output_tps = timings.get("predicted_per_second", reply.output_tps)
    reply.text, reply.tool_calls = "".join(parts), list(calls.values())
    return done
