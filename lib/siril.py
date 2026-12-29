#!/bin/env python3
"""Exécution de Siril et manipulation de séquences FITS Siril."""

from __future__ import annotations

import argparse
import logging
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import tempfile
import time
import uuid
from collections.abc import Iterable, Sequence
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import numpy as np

from lib.cpu_config import CpuConfig
from lib.parameterized_component import ParameterizedComponent
from lib.siril_api import SirilCommand, SirilSession, command
from lib.registration_audit import SirilRegistrationAudit


class Siril(ParameterizedComponent):
    """Factory de sessions sirilpy autonomes et de lots de commandes typées.

    La configuration du moteur est validée sans ouvrir de session. Les appels
    possèdent ensuite leur processus, leurs préférences et leurs journaux.
    """

    CONFIG_DEFAULTS = {
        "siril_path": "siril",
        "siril_mode": "flatpak",
    }

    @classmethod
    def add_arguments(
        cls,
        parser: argparse.ArgumentParser,
    ) -> None:
        """Déclare les options du service avec leurs valeurs locales."""
        group = parser.add_argument_group("Exécution Siril")
        group.add_argument(
            "-s",
            "--siril-path",
            "--photometry-siril-path",
            dest="siril_path",
            default=cls.CONFIG_DEFAULTS["siril_path"],
            help="Exécutable Siril (en mode native/appimage ; sans effet en flatpak)",
        )
        group.add_argument(
            "-m",
            "--siril-mode",
            "--photometry-siril-mode",
            dest="siril_mode",
            choices=["native", "flatpak", "appimage"],
            default=cls.CONFIG_DEFAULTS["siril_mode"],
            help="Mode d'exécution de Siril",
        )

    # Attributs de classe pour la configuration globale par défaut
    _default_siril_path = "siril"
    _default_siril_mode = "flatpak"

    def __init__(
        self, siril_path: str | None = None, siril_mode: str | None = None
    ) -> None:
        """
        Initialise et valide Siril : constructeur > paramètres liés > défauts.

        Args:
            siril_path: Chemin explicite ; sinon paramètres liés, puis défauts globaux
            siril_mode: Mode explicite ; sinon paramètres liés, puis défauts globaux

        Raises:
            ValueError: Si la configuration n'est pas valide
        """
        bound = self._args
        self._siril_path = (
            siril_path
            if siril_path is not None
            else getattr(bound, "siril_path", self._default_siril_path)
        )
        self._siril_mode = (
            siril_mode
            if siril_mode is not None
            else getattr(bound, "siril_mode", self._default_siril_mode)
        )
        self._validated = False

        # Validation lors de l'initialisation
        if not self._validate_configuration():
            raise ValueError(
                f"Configuration Siril invalide: path='{self._siril_path}', mode='{self._siril_mode}'"
            )

    @classmethod
    def configure_defaults(
        cls, siril_path: str | None = None, siril_mode: str | None = None
    ) -> None:
        """
        Configure les valeurs par défaut pour toutes les instances Siril futures.
        Valide immédiatement la configuration.

        Args:
            siril_path: Chemin par défaut vers l'exécutable Siril
            siril_mode: Mode d'exécution par défaut ('native', 'flatpak', ou 'appimage')

        Raises:
            ValueError: Si la configuration n'est pas valide
        """
        if siril_path is not None:
            cls._default_siril_path = siril_path
        if siril_mode is not None:
            cls._default_siril_mode = siril_mode

        # Validation immédiate de la nouvelle configuration
        temp_instance = cls(
            siril_path=cls._default_siril_path,
            siril_mode=cls._default_siril_mode,
        )
        if not temp_instance._validated:
            # Restaurer les anciennes valeurs en cas d'échec
            if siril_path is not None:
                cls._default_siril_path = "siril"
            if siril_mode is not None:
                cls._default_siril_mode = "flatpak"
            raise ValueError(
                f"Configuration Siril invalide: path='{cls._default_siril_path}', mode='{cls._default_siril_mode}'"
            )

        logging.info(
            f"Configuration Siril globale mise à jour et validée: path={cls._default_siril_path}, mode={cls._default_siril_mode}"
        )

    @classmethod
    def get_default_config(cls) -> tuple[str, str]:
        """
        Retourne la configuration par défaut actuelle.

        Returns:
            Tuple (siril_path, siril_mode)
        """
        return cls._default_siril_path, cls._default_siril_mode

    @classmethod
    def create_with_defaults(cls) -> Siril:
        """
        Crée une nouvelle instance Siril avec la configuration par défaut.

        Returns:
            Instance Siril configurée avec les valeurs par défaut
        """
        return cls(
            siril_path=cls._default_siril_path,
            siril_mode=cls._default_siril_mode,
        )

    @property
    def siril_path(self) -> str:
        """Retourne le chemin vers Siril."""
        return self._siril_path

    @siril_path.setter
    def siril_path(self, path: str) -> str:
        """Définit le chemin vers Siril et re-valide la configuration."""
        old_path = self._siril_path
        self._siril_path = path
        self._validated = False
        if not self._validate_configuration():
            # Restaurer l'ancienne valeur en cas d'échec
            self._siril_path = old_path
            self._validated = True  # L'ancienne configuration était valide
            raise ValueError(f"Chemin Siril invalide: '{path}'")

    @property
    def siril_mode(self) -> str:
        """Retourne le mode d'exécution de Siril."""
        return self._siril_mode

    @siril_mode.setter
    def siril_mode(self, mode: str) -> str:
        """Définit le mode d'exécution de Siril et re-valide la configuration."""
        old_mode = self._siril_mode
        self._siril_mode = mode
        self._validated = False
        if not self._validate_configuration():
            # Restaurer l'ancienne valeur en cas d'échec
            self._siril_mode = old_mode
            self._validated = True  # L'ancienne configuration était valide
            raise ValueError(f"Mode Siril invalide: '{mode}'")

    @property
    def is_validated(self) -> bool:
        """Retourne True si la configuration a été validée avec succès."""
        return self._validated

    def _validate_configuration(self) -> bool:
        """
        Valide la configuration Siril actuelle.

        Returns:
            True si la configuration est valide, False sinon
        """
        try:
            # Validation du mode
            valid_modes = ["native", "flatpak", "appimage"]
            if self._siril_mode not in valid_modes:
                logging.error(
                    f"Mode Siril invalide: {self._siril_mode}. Modes valides: {valid_modes}"
                )
                self._validated = False
                return False

            # Validation selon le mode
            if self._siril_mode == "flatpak":
                # Vérifier si flatpak est disponible
                result = subprocess.run(
                    ["flatpak", "--version"],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                if result.returncode != 0:
                    logging.error("Flatpak n'est pas disponible sur ce système")
                    self._validated = False
                    return False

                # Vérifier si Siril est installé via flatpak
                result = subprocess.run(
                    ["flatpak", "list", "--app"],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                if result.returncode != 0 or "org.siril.Siril" not in result.stdout:
                    logging.error("Siril n'est pas installé via Flatpak")
                    self._validated = False
                    return False

            elif self._siril_mode in ["native", "appimage"]:
                # Vérifier si l'exécutable existe et est accessible
                if not shutil.which(self._siril_path) and not os.path.isfile(
                    self._siril_path
                ):
                    logging.error(f"Exécutable Siril introuvable: {self._siril_path}")
                    self._validated = False
                    return False

                # Vérifier si le fichier est exécutable
                if os.path.isfile(self._siril_path) and not os.access(
                    self._siril_path, os.X_OK
                ):
                    logging.error(
                        f"Le fichier Siril n'est pas exécutable: {self._siril_path}"
                    )
                    self._validated = False
                    return False

            logging.info(
                f"Configuration Siril validée: mode={self._siril_mode}, path={self._siril_path}"
            )
            self._validated = True
            return True

        except Exception as e:
            logging.error(
                f"Erreur lors de la validation de la configuration Siril: {e}"
            )
            self._validated = False
            return False

    def session(
        self, working_dir: Path | str, name: str = 'siril-api', *,
        initfile: Path | None = None,
    ) -> SirilSession:
        """Fournit une session API possédée, lancée automatiquement sans IHM.

        Le context manager démarre Siril et son Python officiel, expose api,
        puis ferme la connexion et le processus. Les chemins et préférences
        restent propres à cette instance ; aucun service global n'est créé.
        """
        if not self._validated:
            raise RuntimeError('Configuration Siril non valide')
        if self._siril_mode == 'flatpak':
            launcher = ['flatpak', 'run', '--share=network', '--command=siril-cli', 'org.siril.Siril']
        else:
            launcher = [self._siril_path]
        directory = Path(working_dir)
        safe_name = ''.join(c if c.isalnum() or c in '._-' else '_' for c in Path(name).stem)
        return SirilSession(launcher, directory, directory / f'{safe_name}.log', initfile=initfile,
                            setup=self.prepare_commands([]))

    @staticmethod
    def prepare_commands(operations: Sequence[SirilCommand]) -> list[SirilCommand]:
        """Prépare l'en-tête API commun sans lancement ni accès aux fichiers."""
        if not all(isinstance(operation, SirilCommand) for operation in operations):
            raise TypeError('Un lot Siril doit contenir des SirilCommand')
        return [command('requires', '1.4.4'), command('setcpu', CpuConfig.get_limit()),
                command('setext', 'fits'),
                *(operation for operation in operations if operation.name != 'requires')]

    def run_commands(
        self, commands: Sequence[SirilCommand], working_dir: Path | str,
        name: str | None = None, *, initfile: Path | None = None,
    ) -> bool:
        """Exécute des appels sirilpy.cmd typés, sans produire de script Siril.

        Sauvegarde le plan d'appels JSON et le journal de la session. La version
        minimale, la limite CPU et l'extension FITS sont appliquées par l'API.
        Une erreur d'appel ou de lancement lève RuntimeError et arrête le lot.
        Les tableaux et méthodes de lecture sont disponibles via session().api.
        Chaque register est audité avant close dans <nom>.registration.json,
        y compris les réalignements et les commandes échouées encore lisibles.
        """
        directory = Path(working_dir)
        safe_name, operations = self.write_plan(commands, directory, name)
        session = self.session(directory, safe_name, initfile=initfile)
        audit = SirilRegistrationAudit(directory / f'{safe_name}.registration.json', session.api)
        try:
            with session:
                for operation in operations[3:]:
                    logging.debug('sirilpy.cmd : %s', operation.render())
                    if operation.name == 'register':
                        audit.prepare(operation)
                    try:
                        session.api.cmd(operation.name, *operation.arguments)
                    except (OSError, RuntimeError, ValueError) as error:
                        if operation.name == 'register':
                            audit.capture(operation, command_error=str(error))
                        raise
                    if operation.name == 'register':
                        audit.capture(operation)
            if session.exit_code:
                raise RuntimeError(f'Siril terminé avec le code {session.exit_code}')
        except (OSError, RuntimeError, ValueError) as error:
            self.log_failure(session.exit_code, session.log_path)
            raise RuntimeError(f'Échec des appels sirilpy ; consulter {session.log_path} : {error}') from error
        return True

    def write_plan(
        self, commands: Sequence[SirilCommand], directory: Path, name: str | None,
    ) -> tuple[str, list[SirilCommand]]:
        """Nom sûr du lot et commandes préparées ; écrit leur plan <nom>.commands.json."""
        operations = list(commands)
        if not all(isinstance(operation, SirilCommand) for operation in operations):
            raise TypeError('run_commands attend des SirilCommand, jamais du texte SSF')
        name = name or 'siril_' + datetime.now().strftime('%Y%m%d_%H%M%S_%f')
        safe_name = ''.join(c if c.isalnum() or c in '._-' else '_' for c in Path(name).stem)
        directory.mkdir(parents=True, exist_ok=True)
        operations = self.prepare_commands(operations)
        plan = directory / f'{safe_name}.commands.json'
        plan.write_text(json.dumps([dict(method='cmd', command=operation.name,
                                        arguments=list(operation.arguments)) for operation in operations],
                                   indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
        logging.info('Appels sirilpy : %s', plan)
        return safe_name, operations

    @staticmethod
    def log_failure(exit_code: int | None, log_path: Path) -> None:
        """Journalise le signal d'un Siril interrompu et la fin de sa sortie."""
        if exit_code is not None and exit_code < 0:
            try:
                label = signal.Signals(-exit_code).name
            except ValueError:
                label = str(-exit_code)
            logging.error('Processus Siril interrompu par %s', label)
            if exit_code == -signal.SIGKILL:
                logging.error('SIGKILL : vérifier la pression mémoire et les journaux système')
        if log_path.is_file():
            with log_path.open('rb') as stream:
                stream.seek(max(0, log_path.stat().st_size - 64000))
                logging.error('Sortie Siril (%s) :\n%s', log_path,
                              stream.read().decode('utf-8', errors='replace'))


class PersistentSirilRunner:
    """Exécute des lots sirilpy dans une seule session Siril, ouverte au premier lot.

    Le lancement de Siril (environ 1 s) dominait les détections répétées
    d'une recherche. Chaque lot renvoie ses réglages (version, CPU,
    extension, puis ses propres commandes) et garde son plan
    <nom>.commands.json et son journal <nom>.log, extrait du journal de la
    session. Siril écrit sa sortie dans ce journal par son propre tampon :
    chaque lot se termine par un marqueur unique (``log``), attendu dans le
    journal avant la copie, pour que le journal d'un lot ne perde pas sa fin
    ni ne reçoive celle du précédent ; sans marqueur, la session est fermée
    pour que le lot suivant n'hérite pas de cette fin. Une erreur ferme la
    session (son journal devient définitif) avant la copie ; si Siril s'est
    arrêté, le lot est rejoué une fois dans une session neuve. Les lots avec ``register`` ou un
    fichier de préférences passent par une session propre (``Siril``).
    Les lots sont exécutés un à un (verrou). ``close`` termine Siril.
    """

    #: Attente maximale du marqueur de fin de lot dans le journal de session.
    LOG_MARKER_TIMEOUT_SECONDS = 10.

    def __init__(self, siril: Siril, name: str = 'siril_session') -> None:
        """Associe la configuration Siril validée et le nom du journal de session."""
        from threading import Lock

        self.siril, self.name = siril, name
        self.session: SirilSession | None = None
        self.launches = 0
        self._lock = Lock()

    def run_commands(
        self, commands: Sequence[SirilCommand], working_dir: Path | str,
        name: str | None = None, *, initfile: Path | None = None,
    ) -> bool:
        """Même contrat que ``Siril.run_commands`` : True, ou RuntimeError."""
        operations = list(commands)
        if initfile is not None or any(getattr(op, 'name', None) == 'register' for op in operations):
            return self.siril.run_commands(operations, working_dir, name, initfile=initfile)
        directory = Path(working_dir)
        safe_name, operations = self.siril.write_plan(operations, directory, name)
        log_path = directory / f'{safe_name}.log'
        with self._lock:
            for attempt in (1, 2):
                session, start = None, 0
                try:
                    session = self._open(directory)
                    start = session.log_path.stat().st_size if session.log_path.is_file() else 0
                    session.api.cmd('cd', directory)
                    for operation in operations:
                        logging.debug('sirilpy.cmd : %s', operation.render())
                        session.api.cmd(operation.name, *operation.arguments)
                    marker = f'siril-batch-end {safe_name} {uuid.uuid4().hex}'
                    session.api.log(marker)
                    end = self._wait_for_marker(session, start, marker.encode('utf-8'))
                    if end is None:   # fin du lot non bornée : le lot suivant ne doit pas la recevoir
                        self.close()  # le tampon vidé à la fermeture peut contenir le marqueur
                        end = self._marker_line(session.log_path, start, marker.encode('utf-8'))
                    self._extract_log(session.log_path, start, log_path, end)
                    return True
                except (OSError, RuntimeError, ValueError) as error:
                    stopped = session is None or session.process is None or session.process.poll() is not None
                    exit_code = None if session is None or session.process is None else session.process.poll()
                    self.close(abort=True)   # Siril arrêté : plus rien ne s'ajoute à son journal
                    if session is not None:
                        self._extract_log(session.log_path, start, log_path)
                    if attempt == 1 and stopped and session is not None:
                        logging.warning('Siril arrêté pendant %s (%s) : lot rejoué dans une session neuve',
                                        safe_name, error)
                        continue
                    self.siril.log_failure(exit_code, log_path)
                    raise RuntimeError(f'Échec des appels sirilpy ; consulter {log_path} : {error}') from error
        return True

    def _open(self, directory: Path) -> SirilSession:
        """Session courante, ou nouvelle session lancée et connectée."""
        if self.session is None:
            session = self.siril.session(directory, self.name)
            session.__enter__()
            self.session, self.launches = session, self.launches + 1
        return self.session

    def _wait_for_marker(self, session: SirilSession, start: int, marker: bytes) -> int | None:
        """Attend le marqueur de fin de lot dans le journal de session.

        Siril écrit dans l'ordre : toute la sortie du lot précède le marqueur.

        Args:
            session: Session dont le journal reçoit la sortie de Siril.
            start: Taille du journal de session au début du lot (octets).
            marker: Marqueur unique écrit par ``api.log`` en fin de lot.

        Returns:
            Position du début de la ligne du marqueur, ou None si Siril s'est
            arrêté ou si le délai est dépassé ; un avertissement le signale
            et l'appelant ferme alors la session.
        """
        deadline, pause = time.monotonic() + self.LOG_MARKER_TIMEOUT_SECONDS, .001
        while True:
            end = self._marker_line(session.log_path, start, marker)
            if end is not None:
                return end
            stopped = session.process is None or session.process.poll() is not None
            if stopped or time.monotonic() >= deadline:
                logging.warning('Fin du lot absente du journal Siril %s ; session fermée, '
                                'journal du lot copié jusqu\'à la fin', session.log_path)
                return None
            time.sleep(pause)
            pause = min(.05, pause * 2)

    @staticmethod
    def _marker_line(session_log: Path, start: int, marker: bytes) -> int | None:
        """Position du début de la ligne du marqueur après ``start``, ou None s'il est absent."""
        if not session_log.is_file():
            return None
        with session_log.open('rb') as stream:
            stream.seek(start)
            content = stream.read()
        found = content.find(marker)
        return None if found < 0 else start + content.rfind(b'\n', 0, found) + 1

    @staticmethod
    def _extract_log(session_log: Path, start: int, destination: Path, end: int | None = None) -> None:
        """Copie la sortie Siril d'un lot, de l'octet ``start`` à ``end`` exclu (fin du fichier si None)."""
        if session_log.is_file():
            with session_log.open('rb') as stream:
                stream.seek(start)
                destination.write_bytes(stream.read() if end is None else stream.read(max(0, end - start)))

    def close(self, *, abort: bool = False) -> None:
        """Ferme la session ouverte, sans erreur si aucune ne l'est."""
        session, self.session = self.session, None
        if session is not None:
            session.close(abort=abort)
            if session.exit_code and not abort:
                logging.warning('Session Siril %s terminée avec le code %s ; consulter %s',
                                self.name, session.exit_code, session.log_path)


@dataclass
class RegistrationData:
    """Quality measurements and image-to-reference transformation for one layer."""

    fwhm: float
    weighted_fwhm: float
    roundness: float
    quality: float
    background: float
    number_of_stars: int
    homography: np.ndarray
    _original: str = field(default="", repr=False)
    _snapshot: tuple = field(default=(), repr=False)

    @property
    def values(self) -> list[float]:
        """Retourne les six mesures Siril dans l’ordre du format de séquence."""
        return [
            self.fwhm,
            self.weighted_fwhm,
            self.roundness,
            self.quality,
            self.background,
            self.number_of_stars,
        ]

    @property
    def valid(self) -> bool:
        """Vérifie les mesures finies et une homographie 3 × 3 non singulière."""
        h = self.homography
        return (
            np.isfinite(self.values).all()
            and self.fwhm > 0
            and h.shape == (3, 3)
            and np.isfinite(h).all()
            and abs(np.linalg.det(h)) > 1e-8
            and abs(h[2, 2]) >= 1e-8
        )

    def to_line(self, layer: str) -> str:
        """Sérialise le canal et son homographie sans arrondir les mesures inchangées.

        Raises:
            ValueError: Si la matrice n’a pas la forme 3 × 3."""
        if np.asarray(self.homography).shape != (3, 3):
            raise ValueError("La transformation doit être une matrice 3 × 3")
        values = self.values + list(np.asarray(self.homography).ravel())
        if (
            self._original
            and self._original.split()[0] == layer
            and np.array_equal(values, self._snapshot, equal_nan=True)
        ):
            return self._original
        return (
            f"{layer} "
            + " ".join(format(v, ".17g") for v in self.values)
            + " H "
            + " ".join(format(v, ".17g") for v in np.asarray(self.homography).ravel())
        )


@dataclass
class SequenceImage:
    """One sequence entry; filename is its FITS, source_path its optional input."""

    number: int
    included: bool
    filename: Path
    source_path: Path | None = None
    registrations: dict[str, RegistrationData] = field(default_factory=dict)
    extra_fields: list[str] = field(default_factory=list)
    statistics: dict[str, str] = field(default_factory=dict)
    _original: str = field(default="", repr=False)

    @property
    def processing_path(self) -> Path:
        """Path to pass to native-pixel treatments, before sequence conversion."""
        return self.source_path if self.source_path is not None else self.filename

    def registration(self, layer: str | None = None) -> RegistrationData:
        """Retourne le canal demandé ou le premier disponible.

        Raises:
            ValueError: Si aucune transformation ne correspond au canal."""
        key = layer if layer is not None else next(iter(self.registrations), None)
        if key not in self.registrations:
            raise ValueError(
                f"Alignement manquant pour image {self.number}, canal {key}"
            )
        return self.registrations[key]

    def to_line(self) -> str:
        """Sérialise le numéro, l’inclusion et les champs supplémentaires de l’image."""
        tokens = ["I", str(self.number), str(int(self.included)), *self.extra_fields]
        return self._original if self._original.split() == tokens else " ".join(tokens)


class SirilSequence:
    """Read, edit and atomically write a sequence without rewriting FITS pixels.

    Use image.included to exclude an exposure. Keeping entries preserves Siril's
    positional references (reference image, statistics, overlap and astrometry).
    """

    EXTENSIONS = (".fit", ".fits", ".fts", ".fit.fz", ".fits.fz")

    def __init__(
        self,
        path: Path | str,
        header: Sequence[str],
        images: Sequence[SequenceImage],
        lines: Sequence[str],
    ) -> None:
        """Copie les métadonnées de séquence sans lire ni modifier les pixels FITS."""
        self.path = Path(path)
        self.header = list(header)
        self._images = list(images)
        self._lines = list(lines)

    @property
    def images(self) -> tuple[SequenceImage, ...]:
        """Stable sequence order; mutate image fields, not the positional list."""
        return tuple(self._images)

    @property
    def name(self) -> str:
        """Retourne le préfixe des fichiers images déclaré dans l’en-tête."""
        return self.header[1]

    @property
    def version(self) -> int:
        """Retourne la version entière du format Siril déclarée dans l’en-tête."""
        return int(self.header[7])

    @property
    def registration_layers(self) -> list[str]:
        """Liste les canaux d’alignement de la première image, ou aucun si vide."""
        return list(self.images[0].registrations) if self.images else []

    @classmethod
    def read(
        cls, path: Path | str, source_files: Iterable[Path | str] | None = None
    ) -> SirilSequence:
        """Lit une séquence FITS Siril de version 4 à 7 et valide ses indices.

        Les fichiers sources facultatifs sont associés dans l’ordre de la séquence.
        Les pixels ne sont pas chargés.

        Raises:
            OSError: Si le fichier de séquence ne peut pas être lu.
            ValueError: Si l’en-tête, la numérotation ou les alignements sont incohérents."""
        path = Path(path)
        lines = path.read_text(encoding="utf-8").splitlines()
        headers = [shlex.split(line) for line in lines if line.startswith("S ")]
        if len(headers) != 1 or len(headers[0]) < 8:
            raise ValueError("En-tête de séquence absent ou invalide")
        header = headers[0]
        if int(header[7]) not in (4, 5, 6, 7):
            raise ValueError("Version de séquence non prise en charge")
        if any(line.strip() in ("TS", "TA", "TF") for line in lines):
            raise ValueError(
                "Seules les séquences FITS en fichiers individuels sont prises en charge"
            )
        images = []
        for line in lines:
            if not line.startswith("I "):
                continue
            fields = line.split()
            if len(fields) < 3 or fields[2] not in ("0", "1"):
                raise ValueError("Entrée image invalide")
            number = int(fields[1])
            stem = f"{header[1]}{number:0{int(header[5])}d}"
            candidates = [path.parent / (stem + ext) for ext in cls.EXTENSIONS]
            existing = [p for p in candidates if p.exists()]
            if len(existing) > 1:
                raise ValueError(f"Fichier image ambigu : {stem}")
            filename = existing[0] if existing else candidates[0]
            images.append(
                SequenceImage(
                    number,
                    fields[2] == "1",
                    filename,
                    extra_fields=fields[3:],
                    _original=line,
                )
            )
        if len(images) != int(header[3]) or len({i.number for i in images}) != len(
            images
        ):
            raise ValueError("Nombre ou numérotation des images incohérent")
        if sum(i.included for i in images) != int(header[4]):
            raise ValueError("Nombre d’images incluses incohérent")
        groups = {}
        for line in lines:
            if re.match(r"^R[0-9*]\s", line):
                fields = line.split()
                if len(fields) != 17 or fields[7] != "H":
                    raise ValueError("Transformation Siril invalide")
                values = list(map(float, fields[1:7]))
                if not np.isfinite(values[5]) or not values[5].is_integer():
                    raise ValueError("Nombre d’étoiles invalide")
                h = np.array(fields[8:], dtype=float).reshape(3, 3)
                data = RegistrationData(
                    *values[:5],
                    int(values[5]),
                    h,
                    _original=line,
                    _snapshot=tuple(values + list(h.ravel())),
                )
                groups.setdefault(fields[0], []).append(data)
            match = re.match(r"^(M[0-9*])-(\d+)\s+(.*)$", line)
            if match:
                index = int(match[2])
                if index >= len(images):
                    raise ValueError("Statistiques hors des indices de séquence")
                images[index].statistics[match[1]] = match[3]
        for layer, rows in groups.items():
            if len(rows) != len(images):
                raise ValueError("Alignements manquants")
            for image, registration in zip(images, rows):
                image.registrations[layer] = registration
        sequence = cls(path, header, images, lines)
        if source_files is not None:
            sequence.bind_sources(source_files)
        return sequence

    @classmethod
    def from_files(
        cls, path: Path | str, prefix: str, files: Iterable[Path | str], layers: int = 1
    ) -> SirilSequence:
        """Construit une séquence incluse à partir de fichiers au préfixe commun.

        Raises:
            ValueError: Si la liste est vide ou sa numérotation ambiguë."""
        images, widths = [], set()
        for filename in sorted(map(Path, files)):
            match = re.fullmatch(
                re.escape(prefix) + r"(\d+)\.(?:fit|fits|fts)(?:\.fz)?", filename.name
            )
            if not match:
                raise ValueError(
                    f"Nom incompatible avec le préfixe {prefix} : {filename}"
                )
            widths.add(len(match[1]))
            images.append(SequenceImage(int(match[1]), True, filename))
        if (
            not images
            or len(widths) != 1
            or len({i.number for i in images}) != len(images)
        ):
            raise ValueError("Numérotation ambiguë ou séquence vide")
        images.sort(key=lambda i: i.number)
        header = [
            "S",
            prefix,
            str(images[0].number),
            str(len(images)),
            str(len(images)),
            str(widths.pop()),
            "0",
            "4",
            "0",
        ]
        return cls(
            path,
            header,
            images,
            [f"S '{prefix}' " + " ".join(header[2:]), f"L {layers}", "I"],
        )

    def bind_sources(self, files: Iterable[Path | str]) -> None:
        """Bind source filenames by sequence order, validating the correspondence size."""
        files = list(files)
        if len(files) != len(self.images):
            raise ValueError("Nombre de fichiers sources différent de la séquence")
        for image, path in zip(self.images, files):
            image.source_path = Path(path)

    def selected_registration_copy(self) -> SirilSequence:
        """Compact selected independent frames for a fresh registration stage.

        Preserve file numbers, measurements and the reference when retained.
        Build fresh sequence metadata rather than retaining index-based overlap
        or distortion records which would be invalid after compaction.
        FITS headers remain the source of astrometry for the next registration.
        """
        selected, seen = [], set()
        for image in self.images:
            source = image.processing_path.resolve()
            if image.included and source not in seen:
                selected.append(image)
                seen.add(source)
        if not selected:
            raise ValueError("Aucune pose sélectionnée")
        layers = next(
            (int(line.split()[1]) for line in self._lines if line.startswith("L ")), 1
        )
        result = self.from_files(
            self.path, self.name, [image.filename for image in selected], layers
        )
        # The version-specific S fields (e.g. variable-size / Drizzle flags in
        # v6) are mandatory for Siril, even though the Python reader is lenient.
        result.header = list(self.header)
        result.header[2] = str(result.images[0].number)
        originals = {image.number: image for image in selected}
        for image in result.images:
            original = originals[image.number]
            image.source_path = original.source_path
            image.registrations = deepcopy(original.registrations)
            image.statistics = deepcopy(original.statistics)
        ref_index = int(self.header[6])
        reference = (
            self.images[ref_index].number if 0 <= ref_index < len(self.images) else None
        )
        result.header[6] = str(
            next(
                (
                    i
                    for i, image in enumerate(result.images)
                    if image.number == reference
                ),
                0,
            )
        )
        return result

    def duplicate(self, image: SequenceImage) -> SequenceImage:
        """Append an independent entry and a FITS symlink for discrete weighting."""
        if not any(item is image for item in self.images):
            raise ValueError("Image étrangère à cette séquence")
        if not image.filename.is_file():
            raise ValueError(f"Image de séquence introuvable : {image.filename}")
        number = max(i.number for i in self.images) + 1
        extension = next(
            ext
            for ext in sorted(self.EXTENSIONS, key=len, reverse=True)
            if image.filename.name.endswith(ext)
        )
        filename = (
            self.path.parent / f"{self.name}{number:0{int(self.header[5])}d}{extension}"
        )
        clone = deepcopy(image)
        clone.number, clone.filename, clone._original = number, filename, ""
        filename.symlink_to(
            image.filename.resolve()
        )  # Refuse to overwrite any existing file.
        self._images.append(clone)
        return clone

    def to_lines(self) -> list[str]:
        """Reconstruit les lignes et indices de séquence en conservant les métadonnées.

        Raises:
            ValueError: Si la séquence est vide ou contient des numéros dupliqués."""
        if not self.images or len({i.number for i in self.images}) != len(self.images):
            raise ValueError("Séquence vide ou numérotation dupliquée")
        if any(i.number < 0 for i in self.images):
            raise ValueError("Numéro d’image négatif")
        if any(i.included not in (False, True) for i in self.images):
            raise ValueError("Inclusion attendue : True ou False")
        if any(c in self.name for c in "'\r\n"):
            raise ValueError("Nom de séquence incompatible avec le format Siril")
        header = list(self.header)
        header[3:5] = [str(len(self.images)), str(sum(i.included for i in self.images))]
        layers = self.registration_layers
        if any(set(i.registrations) != set(layers) for i in self.images):
            raise ValueError("Canaux d’alignement incohérents entre les images")
        output, written = [], set()
        for line in self._lines:
            key = line.split()[0] if line.strip() else ""
            if key == "S":
                output.append(
                    line
                    if shlex.split(line) == header
                    else f"S '{self.name}' " + " ".join(header[2:])
                )
            elif key == "I":
                if key not in written:
                    output.extend(i.to_line() for i in self.images)
                    written.add(key)
            elif re.fullmatch(r"R[0-9*]", key):
                if key not in written:
                    output.extend(i.registration(key).to_line(key) for i in self.images)
                    written.add(key)
            elif re.fullmatch(r"M[0-9*]-\d+", key):
                # Emit this layer's per-image statistics with correct positional indices.
                layer = key.split("-")[0]
                if layer not in written:
                    output.extend(
                        f"{layer}-{index} {image.statistics[layer]}"
                        for index, image in enumerate(self.images)
                        if layer in image.statistics
                    )
                    written.add(layer)
            else:
                output.append(line)
        for layer in layers:
            if layer not in written:
                output.extend(i.registration(layer).to_line(layer) for i in self.images)
        for layer in dict.fromkeys(
            layer for image in self.images for layer in image.statistics
        ):
            if layer not in written:
                output.extend(
                    f"{layer}-{index} {image.statistics[layer]}"
                    for index, image in enumerate(self.images)
                    if layer in image.statistics
                )
        return output

    def write(self, path: Path | str | None = None) -> Path:
        """Atomic metadata write; writing elsewhere does not copy the FITS files."""
        destination = Path(path) if path is not None else self.path
        lines = self.to_lines()
        destination.parent.mkdir(parents=True, exist_ok=True)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=destination.parent,
                prefix=destination.name + ".",
                suffix=".tmp",
                delete=False,
            ) as stream:
                temporary = Path(stream.name)
                stream.write("\n".join(lines) + "\n")
            temporary.replace(destination)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
        return destination
