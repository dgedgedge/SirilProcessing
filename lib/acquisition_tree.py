"""Structure imposée des données d'acquisition fournies à lightProcess.

Sans mosaïque, la racine contient les sessions : ``<racine>/<session>/light``.
Avec mosaïque, elle contient les panneaux, qui contiennent les sessions :
``<racine>/<panneau>/<session>/light``. Un dossier ``dark``, ``Dark``,
``darks`` ou ``Darks`` est admis à chaque niveau (racine, panneau, session) ;
il contient des darks bruts compilés en master darks dans l'arborescence de
sortie (voir ``lib.darkprocess.DarkLib.build_level_masters``). Un dossier
``flat``, ``Flat``, ``flats`` ou ``Flats`` est admis de même ; une session sans
flat compatible utilise ceux du premier niveau supérieur qui en a (voir
``LightProcessor``). Un dossier ``bias`` ou ``Bias`` est admis de même ; ses
offsets bruts sont compilés en master bias, utilisés pour calibrer les flats
qui n'ont pas de darkflat compatible.

Session unique : un conteneur de sessions (racine hors mosaïque, ou panneau)
peut être lui-même l'unique session, avec ``light`` directement à son niveau.
Il ne peut alors contenir, en plus, que ses dossiers dark et flat ; ce sont
ceux de la session. La racine d'une mosaïque contient toujours des
panneaux.

La validation ne lit que les noms de répertoires et ne modifie rien. Les
fichiers ordinaires et les entrées cachées (nom commençant par un point) sont
ignorés aux niveaux racine et panneau ; l'intérieur d'une session n'est pas
contrôlé ici. Toute autre entrée non conforme est signalée, et toutes les
anomalies sont réunies dans une seule exception avant tout calcul.

Exemple
-------
>>> tree = AcquisitionTree.discover(Path("M31"), mosaic=True)  # doctest: +SKIP
>>> [panel.name for panel in tree.panels]  # doctest: +SKIP
['nord', 'sud']
"""
from __future__ import annotations

from collections.abc import Callable, Collection
from dataclasses import dataclass, replace
from pathlib import Path

LIGHT_DIR_NAMES = ("light", "Light", "lights", "Lights")
"""Noms admis du dossier des poses d'une session, par ordre de priorité."""

DARK_DIR_NAMES = ("dark", "Dark", "darks", "Darks")
"""Noms admis du dossier de darks bruts d'un niveau ; un seul par niveau."""

FLAT_DIR_NAMES = ("flat", "Flat", "flats", "Flats")
"""Noms admis du dossier de flats d'un niveau ; un seul par niveau."""

BIAS_DIR_NAMES = ("bias", "Bias")
"""Noms admis du dossier de bias bruts d'un niveau ; un seul par niveau."""

CALIBRATION_DIR_NAMES = DARK_DIR_NAMES + FLAT_DIR_NAMES + BIAS_DIR_NAMES
"""Dossiers de calibration d'un niveau : ni sessions ni panneaux."""

MASTER_DARK_DIR_NAME = "master_dark"
"""Nom du dossier de sortie des masters d'un niveau ; interdit aux panneaux."""

DARK_PROCESS_DIR_NAME = "dark_process"
"""Dossier de travail persistant d'un niveau : journaux de création des masters."""

MASTER_FLAT_DIR_NAME = "master_flat"
"""Nom du dossier de sortie des master flats d'un niveau ; interdit aux panneaux."""

FLAT_PROCESS_DIR_NAME = "flat_process"
"""Dossier de travail persistant d'un niveau : journaux de création des master flats."""

MASTER_BIAS_DIR_NAME = "master_bias"
"""Nom du dossier de sortie des master bias d'un niveau ; interdit aux panneaux."""

BIAS_PROCESS_DIR_NAME = "bias_process"
"""Dossier de travail persistant d'un niveau : journaux de création des master bias."""

RESERVED_PANEL_NAMES = frozenset((MASTER_DARK_DIR_NAME, DARK_PROCESS_DIR_NAME,
                                  MASTER_FLAT_DIR_NAME, FLAT_PROCESS_DIR_NAME,
                                  MASTER_BIAS_DIR_NAME, BIAS_PROCESS_DIR_NAME))
"""Noms de dossiers de niveau, interdits aux panneaux dans 01_calibration."""

MIN_MOSAIC_PANELS = 2
"""Une mosaïque assemble au moins deux panneaux."""


class AcquisitionTreeError(ValueError):
    """Arborescence d'entrée non conforme ; ``problems`` liste chaque écart."""

    def __init__(self, root: Path, problems: list[str], mosaic: bool) -> None:
        """Conserve les écarts et rappelle la structure attendue dans le message."""
        self.root = root
        self.problems = list(problems)
        self.mosaic = mosaic
        aliases = "(ou Light, lights, Lights)"
        expected = (
            f"<racine>/<panneau>/<session>/light {aliases}, au moins deux panneaux"
            if mosaic else f"<racine>/<session>/light {aliases}"
        )
        details = "\n".join(f"  - {problem}" for problem in self.problems)
        super().__init__(
            f"Structure d'entrée non conforme dans {root} :\n{details}\n"
            f"Structure attendue : {expected} ; dark/ "
            "(Dark, darks, Darks) et flat/ (Flat, flats, Flats) et bias/ (Bias) admis "
            "à chaque niveau."
        )


def _is_ignored(entry: Path) -> bool:
    """Indique si une entrée échappe au contrôle : fichier ou entrée cachée."""
    return entry.name.startswith(".") or not entry.is_dir()


def _light_dir(directory: Path) -> Path | None:
    """Retourne le dossier de poses d'un répertoire, s'il existe."""
    return next((directory / name for name in LIGHT_DIR_NAMES
                 if (directory / name).is_dir()), None)


def _level_dir(directory: Path, names: tuple[str, ...], problems: list[str]) -> Path | None:
    """Retourne l'unique dossier ``names`` d'un niveau (poses ou calibration), ou None.

    Plusieurs dossiers distincts (``dark`` et ``Darks`` par exemple) au même
    niveau sont ambigus et signalés dans ``problems``. Sur un système de
    fichiers insensible à la casse, les variants d'un même dossier se
    confondent et ne sont pas ambigus.
    """
    found = [directory / name for name in names if (directory / name).is_dir()]
    distinct = {path.resolve(): path for path in found}
    if len(distinct) > 1:
        listed = " et ".join(f"{path.name}/" for path in distinct.values())
        problems.append(f"{directory} : {listed} coexistent ; n'en garder qu'un")
        return None
    return found[0] if found else None


def _dark_dir(directory: Path, problems: list[str]) -> Path | None:
    """Retourne l'unique dossier de darks bruts d'un niveau, ou None."""
    return _level_dir(directory, DARK_DIR_NAMES, problems)


def _flat_dir(directory: Path, problems: list[str]) -> Path | None:
    """Retourne l'unique dossier de flats d'un niveau conteneur, ou None."""
    return _level_dir(directory, FLAT_DIR_NAMES, problems)


def _bias_dir(directory: Path, problems: list[str]) -> Path | None:
    """Retourne l'unique dossier de bias bruts d'un niveau, ou None."""
    return _level_dir(directory, BIAS_DIR_NAMES, problems)


@dataclass(frozen=True)
class AcquisitionPanel:
    """Ensemble de sessions empilées ensemble ; la racine hors mosaïque.

    Attributes
    ----------
    path : Path
        Répertoire du panneau (la racine elle-même hors mosaïque).
    sessions : tuple[Path, ...]
        Sessions du panneau triées par nom, chacune avec un dossier light ;
        ``(path,)`` si le panneau est lui-même l'unique session.
    dark_dir : Path or None
        Darks bruts propres au panneau ; toujours None hors mosaïque, où les
        darks de ce niveau appartiennent à la racine, et pour un panneau à
        session unique, où ils appartiennent à la session.
    flat_dir : Path or None
        Flats communs aux sessions du panneau, mêmes règles que ``dark_dir``.
    bias_dir : Path or None
        Bias bruts du panneau, mêmes règles que ``dark_dir``.
    """

    path: Path
    sessions: tuple[Path, ...]
    dark_dir: Path | None = None
    flat_dir: Path | None = None
    bias_dir: Path | None = None

    @property
    def name(self) -> str:
        """Nom du répertoire du panneau, réutilisé pour ses sorties."""
        return self.path.name


@dataclass(frozen=True)
class AcquisitionTree:
    """Arborescence d'entrée validée : racine, panneaux et sessions.

    Attributes
    ----------
    root : Path
        Répertoire fourni en ligne de commande, chemin absolu.
    mosaic : bool
        Vrai si le premier niveau contient des panneaux.
    panels : tuple[AcquisitionPanel, ...]
        Panneaux triés par nom ; un seul, de chemin ``root``, hors mosaïque.
    dark_dir : Path or None
        Darks bruts de la racine.
    flat_dir : Path or None
        Flats de la racine, communs à toutes ses sessions.
    bias_dir : Path or None
        Bias bruts de la racine.
    """

    root: Path
    mosaic: bool
    panels: tuple[AcquisitionPanel, ...]
    dark_dir: Path | None = None
    flat_dir: Path | None = None
    bias_dir: Path | None = None

    @property
    def sessions(self) -> tuple[Path, ...]:
        """Toutes les sessions, panneau par panneau."""
        return tuple(session for panel in self.panels for session in panel.sessions)

    def restricted(self, sessions: Collection[Path]) -> AcquisitionTree:
        """Retourne l'arborescence limitée à ``sessions``, sans panneau vide.

        Les dossiers de calibration de chaque niveau sont conservés : un
        sous-ensemble de sessions (un filtre, par exemple) garde les darks,
        flats et bias de ses niveaux supérieurs.
        """
        kept = {Path(session) for session in sessions}
        panels = tuple(
            replace(panel, sessions=tuple(s for s in panel.sessions if s in kept))
            for panel in self.panels if any(s in kept for s in panel.sessions))
        return replace(self, panels=panels)

    @staticmethod
    def session_dark_dir(session: Path) -> Path | None:
        """Retourne le dossier de darks bruts d'une session, s'il existe.

        Raises
        ------
        AcquisitionTreeError
            Si plusieurs dossiers de darks distincts coexistent dans la session.
        """
        return AcquisitionTree._session_level_dir(session, _dark_dir)

    @staticmethod
    def session_flat_dir(session: Path) -> Path | None:
        """Retourne le dossier de flats d'une session, s'il existe.

        Raises
        ------
        AcquisitionTreeError
            Si plusieurs dossiers de flats distincts coexistent dans la session.
        """
        return AcquisitionTree._session_level_dir(session, _flat_dir)

    @staticmethod
    def session_bias_dir(session: Path) -> Path | None:
        """Retourne le dossier de bias bruts d'une session, s'il existe.

        Raises
        ------
        AcquisitionTreeError
            Si bias/ et Bias/ distincts coexistent dans la session.
        """
        return AcquisitionTree._session_level_dir(session, _bias_dir)

    @staticmethod
    def _session_level_dir(
            session: Path, finder: Callable[[Path, list[str]], Path | None]) -> Path | None:
        """Applique ``finder`` à une session et lève l'erreur en cas d'ambiguïté."""
        problems: list[str] = []
        found = finder(session, problems)
        if problems:
            raise AcquisitionTreeError(session, problems, mosaic=False)
        return found

    @staticmethod
    def sessions_of(container: Path) -> list[Path]:
        """Retourne les sessions d'un conteneur (racine ou panneau) validé.

        Parameters
        ----------
        container : Path
            Répertoire dont chaque sous-dossier non caché, hors dark/ et flat/,
            est une session contenant light/ (ou Light/, lights/, Lights/) ; ou
            session unique avec light/ directement, à côté de ses seuls dark/,
            flat/ et bias/.

        Returns
        -------
        list[Path]
            Sessions triées par nom, sans tenir compte de la casse ;
            ``[container]`` pour une session unique.

        Raises
        ------
        AcquisitionTreeError
            Si le conteneur est absent, n'a aucune session, contient un
            répertoire qui n'est pas une session ou, en session unique, un
            répertoire autre que dark/ ou flat/.
        """
        problems: list[str] = []
        sessions = AcquisitionTree._collect_sessions(Path(container), problems)
        if problems:
            raise AcquisitionTreeError(Path(container), problems, mosaic=False)
        return sessions

    @staticmethod
    def _collect_sessions(container: Path, problems: list[str]) -> list[Path]:
        """Ajoute à ``problems`` les écarts d'un conteneur et retourne ses sessions."""
        if not container.is_dir():
            problems.append(f"{container} : répertoire introuvable")
            return []
        _dark_dir(container, problems)
        _flat_dir(container, problems)
        _bias_dir(container, problems)
        children = [child for child in sorted(container.iterdir(),
                                              key=lambda path: path.name.lower())
                    if not _is_ignored(child)
                    and child.name not in CALIBRATION_DIR_NAMES]
        if _light_dir(container) is not None:
            # Session unique : seuls light, dark, flat et bias sont admis à côté.
            _level_dir(container, LIGHT_DIR_NAMES, problems)
            for child in children:
                if child.name not in LIGHT_DIR_NAMES:
                    problems.append(
                        f"{child} : seuls dark/, flat/ et bias/ sont admis à côté de light/ "
                        "d'une session unique"
                    )
            return [container]
        sessions = []
        for child in children:
            if _light_dir(child) is None:
                problems.append(f"{child} : n'est pas une session (light/ absent)")
                continue
            _level_dir(child, LIGHT_DIR_NAMES, problems)
            sessions.append(child)
        if not sessions:
            problems.append(f"{container} : aucune session")
        return sessions

    @classmethod
    def discover(cls, root: Path | str, mosaic: bool) -> AcquisitionTree:
        """Valide toute l'arborescence et retourne ses panneaux et sessions.

        Parameters
        ----------
        root : Path or str
            Répertoire d'entrée unique.
        mosaic : bool
            Vrai pour la structure racine/panneau/session.

        Returns
        -------
        AcquisitionTree
            Arborescence complète, chemins absolus.

        Raises
        ------
        AcquisitionTreeError
            Avec la liste de tous les écarts constatés, avant tout traitement.
        """
        root = Path(root).expanduser().absolute()
        problems: list[str] = []
        if not root.is_dir():
            raise AcquisitionTreeError(root, [f"{root} : répertoire introuvable"], mosaic)
        if not mosaic:
            sessions = cls._collect_sessions(root, problems)
            if problems:
                raise AcquisitionTreeError(root, problems, mosaic)
            # Une ambiguïté dark/Dark aurait déjà été signalée ci-dessus ; en
            # session unique, darks et flats sont ceux de la session.
            single = sessions == [root]
            return cls(root, False, (AcquisitionPanel(root, tuple(sessions)),),
                       None if single else _dark_dir(root, []),
                       None if single else _flat_dir(root, []),
                       None if single else _bias_dir(root, []))

        if _light_dir(root) is not None:
            problems.append(
                f"{root} : light/ placé directement à la racine ; une mosaïque "
                "attend <racine>/<panneau>/<session>/light"
            )
        root_dark = _dark_dir(root, problems)
        root_flat = _flat_dir(root, problems)
        root_bias = _bias_dir(root, problems)
        panels = []
        for child in sorted(root.iterdir(), key=lambda path: path.name.lower()):
            if (_is_ignored(child)
                    or child.name in CALIBRATION_DIR_NAMES + LIGHT_DIR_NAMES):
                continue
            if child.name in RESERVED_PANEL_NAMES:
                problems.append(f"{child} : nom de panneau réservé aux sorties")
                continue
            sessions = cls._collect_sessions(child, problems)
            single = sessions == [child]
            panels.append(AcquisitionPanel(
                child, tuple(sessions),
                None if single else _dark_dir(child, []),
                None if single else _flat_dir(child, []),
                None if single else _bias_dir(child, [])))
        if len(panels) < MIN_MOSAIC_PANELS:
            problems.append(
                f"{root} : {len(panels)} panneau(x) ; une mosaïque en exige "
                f"au moins {MIN_MOSAIC_PANELS}"
            )
        if problems:
            raise AcquisitionTreeError(root, problems, mosaic)
        return cls(root, True, tuple(panels), root_dark, root_flat, root_bias)
