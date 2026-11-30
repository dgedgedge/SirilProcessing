"""Priorité des traitements d'images sur l'inférence locale, par verrous de fichiers.

Protocole (Linux, un utilisateur, bibliothèque standard seule) :

- ``priority.lock`` : verrou partagé tenu par chaque traitement pendant toute son
  exécution ; plusieurs traitements peuvent le tenir ensemble.
- ``infer.lock`` : verrou exclusif tenu pendant une inférence, une seule à la fois.
- ``release.json`` : adresse d'état du serveur d'inférence, écrite par le client.

L'inférence prend ``infer.lock`` **puis** vérifie ``priority.lock`` ; le traitement
prend ``priority.lock`` **puis** attend ``infer.lock``. Dans tous les ordres
possibles, soit l'inférence voit le traitement et renonce, soit le traitement
attend la fin de l'inférence, que sa priorité interrompt. ``flock`` est libéré
par le noyau à la mort du processus : aucun verrou périmé ne subsiste.

Le traitement n'échoue jamais à cause de ce module. Voir
``docs/scripts/postProcess/gpu-lease.md``.
"""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
import errno
import json
import logging
import os
from pathlib import Path
import stat
import time
from types import TracebackType
from urllib.error import URLError
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, build_opener

try:
    import fcntl
except ImportError:  # plateforme sans verrous POSIX : mécanisme inactif
    fcntl = None  # type: ignore[assignment]

DISABLE_ENV = "SIRIL_GPU_LEASE"  # « 0 » désactive la réservation (tests)
RELEASE_TIMEOUT_S = 90.0  # 60 s d'inactivité du serveur + déchargement
POLL_S = 0.5
PROBE_TIMEOUT_S = 2.0
_CHECKS = 3  # deux contrôles simultanés ne doivent pas simuler une priorité


def runtime_dir(create: bool = True) -> Path | None:
    """Retourne le répertoire de verrous de la session, ou ``None`` s'il manque.

    ``XDG_RUNTIME_DIR`` est utilisé, sinon ``/run/user/<uid>`` : les deux parties
    doivent obtenir le même chemin. Un répertoire d'un autre utilisateur, ou un
    lien symbolique, est refusé.
    """
    if fcntl is None:
        return None
    base = Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}")
    path = base / "siril-gpu"
    try:
        if create and base.is_dir():
            path.mkdir(mode=0o700, exist_ok=True)
        info = path.lstat()
    except OSError:
        return None
    return path if stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid() else None


def _open(path: Path) -> int:
    """Ouvre un fichier de verrou ; la lecture seule suffit à ``flock``."""
    try:
        return os.open(path, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600)
    except OSError as error:
        if error.errno not in (errno.EROFS, errno.EACCES):
            raise
        return os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW)


def _try_lock(descriptor: int, mode: int) -> bool:
    """Tente un verrou sans attendre."""
    try:
        fcntl.flock(descriptor, mode | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    return True


def priority_active(directory: Path) -> bool:
    """Indique si au moins un traitement tient la priorité."""
    descriptor = _open(directory / "priority.lock")
    try:
        for attempt in range(_CHECKS):
            if _try_lock(descriptor, fcntl.LOCK_EX):
                return False  # libéré à la fermeture
            if attempt + 1 < _CHECKS:
                time.sleep(0.02)
        return True
    finally:
        os.close(descriptor)


@contextmanager
def inference_slot(directory: Path, props_url: str, wait: float) -> Iterator[bool]:
    """Réserve l'unique place d'inférence.

    Parameters
    ----------
    directory : pathlib.Path
        Répertoire retourné par ``runtime_dir``.
    props_url : str
        Adresse d'état du serveur, transmise aux traitements.
    wait : float
        Attente maximale d'une inférence en cours, en secondes.

    Yields
    ------
    bool
        Faux si une autre inférence ou un traitement occupe le GPU. L'appelant
        doit ensuite surveiller ``priority_active`` et interrompre sa requête.
    """
    descriptor = _open(directory / "infer.lock")
    try:
        deadline = time.monotonic() + wait
        while not (held := _try_lock(descriptor, fcntl.LOCK_EX)):
            if time.monotonic() >= deadline or priority_active(directory):
                break
            time.sleep(min(POLL_S, 0.1))
        if held and not priority_active(directory):
            (directory / "release.json").write_text(
                json.dumps({"props_url": props_url}), encoding="utf-8")
            yield True
        else:
            yield False
    finally:
        os.close(descriptor)


def server_sleeping(props_url: str) -> bool | None:
    """Indique si le serveur a libéré le GPU ; ``None`` si son état est inconnu.

    Seule une adresse HTTP locale est interrogée. Un serveur injoignable est
    considéré comme libéré. La lecture de ``/props`` ne réveille pas llama.cpp.
    """
    target = urlsplit(props_url)
    if target.scheme != "http" or target.hostname not in ("127.0.0.1", "localhost", "::1"):
        return None
    try:
        with build_opener(ProxyHandler({})).open(props_url, timeout=PROBE_TIMEOUT_S) as reply:
            value = json.load(reply)
    except URLError as error:
        return True if isinstance(error.reason, ConnectionRefusedError) else None
    except (OSError, ValueError):
        return None
    state = value.get("is_sleeping") if isinstance(value, dict) else None
    return state if isinstance(state, bool) else None


class GpuLease:
    """Réserve le GPU pour un traitement, sans jamais l'empêcher.

    Parameters
    ----------
    enabled : bool
        Faux pour un calcul CPU : aucune réservation.
    timeout : float
        Attente maximale de la libération par l'inférence, en secondes.
    directory : pathlib.Path, optional
        Répertoire de verrous ; par défaut celui de la session.

    Notes
    -----
    À l'entrée : priorité déclarée, inférence en cours interrompue par son
    client, puis attente de l'endormissement du serveur. Passé ``timeout``, le
    traitement continue avec un avertissement. Les processus enfants sont
    couverts par le verrou du parent, dont ils n'héritent pas.

    Examples
    --------
    >>> with GpuLease(enabled=True):  # doctest: +SKIP
    ...     traiter()
    """

    def __init__(self, enabled: bool = True, *, timeout: float = RELEASE_TIMEOUT_S,
                 directory: Path | None = None) -> None:
        if not timeout >= 0:
            raise ValueError("Le délai de libération doit être positif ou nul")
        self.enabled = enabled and os.environ.get(DISABLE_ENV) != "0"
        self.timeout, self._directory = timeout, directory
        self._descriptor: int | None = None

    @property
    def held(self) -> bool:
        """Indique si la priorité est actuellement déclarée."""
        return self._descriptor is not None

    def __enter__(self) -> GpuLease:
        """Déclare la priorité puis attend la libération, dans la limite fixée."""
        if self._descriptor is not None:
            raise RuntimeError("Une réservation GPU active ne peut pas être imbriquée")
        directory = None
        if self.enabled:
            directory = self._directory or runtime_dir()
        if directory is None:
            return self
        try:
            self._descriptor = _open(directory / "priority.lock")
            fcntl.flock(self._descriptor, fcntl.LOCK_SH)
            self._wait_release(directory)
        except OSError as error:
            logging.warning("Réservation GPU indisponible : %s", error)
        except BaseException:
            self.close()  # __exit__ n'est pas appelé si l'entrée est interrompue
            raise
        return self

    def _wait_release(self, directory: Path) -> None:
        """Attend la fin de l'inférence puis l'endormissement du serveur."""
        deadline = time.monotonic() + self.timeout
        descriptor = _open(directory / "infer.lock")
        try:
            while not _try_lock(descriptor, fcntl.LOCK_EX):
                if time.monotonic() >= deadline:
                    logging.warning("Inférence locale toujours active après %.0f s", self.timeout)
                    return
                time.sleep(POLL_S / 5)
        finally:
            os.close(descriptor)
        try:
            props_url = json.loads(
                (directory / "release.json").read_text(encoding="utf-8"))["props_url"]
        except FileNotFoundError:
            return  # aucune inférence dans cette session
        except (ValueError, KeyError, TypeError):
            logging.warning("État du serveur d'inférence illisible : %s", directory)
            return
        announced = False
        while (state := server_sleeping(str(props_url))) is False:
            if time.monotonic() >= deadline:
                logging.warning("GPU non libéré par le LLM local après %.0f s ; "
                                "le traitement continue", self.timeout)
                return
            if not announced:
                logging.info("Attente de la libération du GPU par le LLM local")
                announced = True
            time.sleep(POLL_S)
        if state is None:
            logging.warning("État du serveur d'inférence inconnu ; le traitement continue")

    def close(self) -> None:
        """Rend la priorité ; sans effet si elle n'est pas tenue."""
        descriptor, self._descriptor = self._descriptor, None
        if descriptor is not None:
            os.close(descriptor)

    def __exit__(self, kind: type[BaseException] | None, value: BaseException | None,
                 traceback: TracebackType | None) -> None:
        """Rend la priorité sans masquer l'exception du traitement."""
        self.close()
