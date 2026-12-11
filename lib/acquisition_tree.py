"""Structure imposée des données d'acquisition fournies à lightProcess.

Sans mosaïque, la racine contient les sessions : ``<racine>/<session>/light``.
Avec mosaïque, elle contient les panneaux, qui contiennent les sessions :
``<racine>/<panneau>/<session>/light``. Un dossier ``dark`` ou ``Dark`` est
admis à chaque niveau (racine, panneau, session) ; il contient des darks bruts
compilés en master darks dans l'arborescence de sortie (voir
``lib.darkprocess.DarkLib.build_level_masters``). Un dossier ``flat`` ou
``Flat`` est admis de même ; une session sans flat compatible utilise ceux du
premier niveau supérieur qui en a (voir ``LightProcessor``).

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

from dataclasses import dataclass
from pathlib import Path

LIGHT_DIR_NAMES = ("light", "Light")
"""Noms admis du dossier des poses d'une session, par ordre de priorité."""

DARK_DIR_NAMES = ("dark", "Dark")
"""Noms admis du dossier de darks bruts d'un niveau."""

FLAT_DIR_NAMES = ("flat", "Flat")
"""Noms admis du dossier de flats d'une session."""

MASTER_DARK_DIR_NAME = "master_dark"
"""Nom du dossier de sortie des masters d'un niveau ; interdit aux panneaux."""

DARK_PROCESS_DIR_NAME = "dark_process"
"""Dossier de travail persistant d'un niveau : journaux de création des masters."""

MASTER_FLAT_DIR_NAME = "master_flat"
"""Nom du dossier de sortie des master flats d'un niveau ; interdit aux panneaux."""

FLAT_PROCESS_DIR_NAME = "flat_process"
"""Dossier de travail persistant d'un niveau : journaux de création des master flats."""

RESERVED_PANEL_NAMES = frozenset((MASTER_DARK_DIR_NAME, DARK_PROCESS_DIR_NAME,
                                  MASTER_FLAT_DIR_NAME, FLAT_PROCESS_DIR_NAME))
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
        expected = (
            "<racine>/<panneau>/<session>/light (au moins deux panneaux)"
            if mosaic else "<racine>/<session>/light"
        )
        details = "\n".join(f"  - {problem}" for problem in self.problems)
        super().__init__(
            f"Structure d'entrée non conforme dans {root} :\n{details}\n"
            f"Structure attendue : {expected} ; dark/ et flat/ admis à chaque niveau."
        )


def _is_ignored(entry: Path) -> bool:
    """Indique si une entrée échappe au contrôle : fichier ou entrée cachée."""
    return entry.name.startswith(".") or not entry.is_dir()


def _light_dir(directory: Path) -> Path | None:
    """Retourne le dossier de poses d'un répertoire, s'il existe."""
    return next((directory / name for name in LIGHT_DIR_NAMES
                 if (directory / name).is_dir()), None)


def _level_dir(directory: Path, names: tuple[str, str], problems: list[str]) -> Path | None:
    """Retourne l'unique dossier de calibration ``names`` d'un niveau, ou None.

    Deux dossiers distincts (``dark`` et ``Dark`` par exemple) au même niveau
    sont ambigus et signalés dans ``problems``.
    """
    found = [directory / name for name in names if (directory / name).is_dir()]
    distinct = {path.resolve() for path in found}
    if len(distinct) > 1:
        problems.append(
            f"{directory} : {names[0]}/ et {names[1]}/ coexistent ; n'en garder qu'un")
        return None
    return found[0] if found else None


def _dark_dir(directory: Path, problems: list[str]) -> Path | None:
    """Retourne l'unique dossier de darks bruts d'un niveau, ou None."""
    return _level_dir(directory, DARK_DIR_NAMES, problems)


def _flat_dir(directory: Path, problems: list[str]) -> Path | None:
    """Retourne l'unique dossier de flats d'un niveau conteneur, ou None."""
    return _level_dir(directory, FLAT_DIR_NAMES, problems)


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
    """

    path: Path
    sessions: tuple[Path, ...]
    dark_dir: Path | None = None
    flat_dir: Path | None = None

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
    """

    root: Path
    mosaic: bool
    panels: tuple[AcquisitionPanel, ...]
    dark_dir: Path | None = None
    flat_dir: Path | None = None

    @property
    def sessions(self) -> tuple[Path, ...]:
        """Toutes les sessions, panneau par panneau."""
        return tuple(session for panel in self.panels for session in panel.sessions)

    @staticmethod
    def session_dark_dir(session: Path) -> Path | None:
        """Retourne le dossier de darks bruts d'une session, s'il existe.

        Raises
        ------
        AcquisitionTreeError
            Si dark/ et Dark/ distincts coexistent dans la session.
        """
        problems: list[str] = []
        found = _dark_dir(session, problems)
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
            est une session contenant light/ ou Light/ ; ou session unique avec
            light/ directement, à côté de ses seuls dark/ et flat/.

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
        children = [child for child in sorted(container.iterdir(),
                                              key=lambda path: path.name.lower())
                    if not _is_ignored(child)
                    and child.name not in DARK_DIR_NAMES + FLAT_DIR_NAMES]
        if _light_dir(container) is not None:
            # Session unique : seuls light, dark et flat sont admis à côté.
            for child in children:
                if child.name not in LIGHT_DIR_NAMES:
                    problems.append(
                        f"{child} : seuls dark/ et flat/ sont admis à côté de light/ "
                        "d'une session unique"
                    )
            return [container]
        sessions = []
        for child in children:
            if _light_dir(child) is None:
                problems.append(f"{child} : n'est pas une session (light/ absent)")
                continue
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
                       None if single else _flat_dir(root, []))

        if _light_dir(root) is not None:
            problems.append(
                f"{root} : light/ placé directement à la racine ; une mosaïque "
                "attend <racine>/<panneau>/<session>/light"
            )
        root_dark = _dark_dir(root, problems)
        root_flat = _flat_dir(root, problems)
        panels = []
        for child in sorted(root.iterdir(), key=lambda path: path.name.lower()):
            if (_is_ignored(child)
                    or child.name in DARK_DIR_NAMES + FLAT_DIR_NAMES + LIGHT_DIR_NAMES):
                continue
            if child.name in RESERVED_PANEL_NAMES:
                problems.append(f"{child} : nom de panneau réservé aux sorties")
                continue
            sessions = cls._collect_sessions(child, problems)
            single = sessions == [child]
            panels.append(AcquisitionPanel(
                child, tuple(sessions),
                None if single else _dark_dir(child, []),
                None if single else _flat_dir(child, [])))
        if len(panels) < MIN_MOSAIC_PANELS:
            problems.append(
                f"{root} : {len(panels)} panneau(x) ; une mosaïque en exige "
                f"au moins {MIN_MOSAIC_PANELS}"
            )
        if problems:
            raise AcquisitionTreeError(root, problems, mosaic)
        return cls(root, True, tuple(panels), root_dark, root_flat)
