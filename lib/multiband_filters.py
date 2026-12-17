"""Catalogue des filtres multibandes et résolution du filtre de chaque session.

Met en œuvre les exigences SPEC-FIL-001 à SPEC-FIL-005 et SPEC-FIL-008 de
``docs/specifications/SPEC-002_FILTRES_MULTIBANDES.md`` :

- le catalogue ``multiband_filters.json`` décrit les filtres (fabricant, nom,
  alias, bandes publiées, références) et les profils de reconstruction qu'ils
  partagent ;
- un filtre se déclare par ``--filter`` ou par un fichier ``filter.txt`` placé
  dans une session, un panneau (mosaïque) ou l'objet ;
- la résolution, faite avant tout calcul, retient la déclaration la plus proche
  de la session et refuse un ``--filter`` qui la contredit ;
- les sessions sont regroupées par filtre : chaque groupe est empilé et traité
  séparément, sans jamais mélanger deux filtres dans un même stack (SPEC-FIL-008).

Sans aucune déclaration, aucun filtre n'est résolu : le traitement historique
s'applique. Le mot-clé FITS ``FILTER`` n'est pas lu (pas de sélection implicite).

Examples
--------
>>> catalog = FilterCatalog.load()
>>> catalog.find("L-eXtreme").id
'optolong-l-extreme'
>>> catalog.find("L-eXtreme").profile.components["red"]
'Ha'
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

CATALOG_PATH = Path(__file__).with_name("multiband_filters.json")
"""Catalogue livré avec le code ; données indépendantes du traitement."""

DECLARATION_FILE_NAME = "filter.txt"
"""Nom du fichier de déclaration du filtre dans un répertoire d'acquisition."""

RGB_STRATEGY = "rgb"
"""Stratégie historique : dématriçage RGB."""

R_GB_EXTRACTION_STRATEGY = "r-gb-extraction"
"""Stratégie à deux composantes : photosites R d'une part, G et B d'autre part."""

STRATEGIES = (RGB_STRATEGY, R_GB_EXTRACTION_STRATEGY)
"""Stratégies de reconstruction connues du code."""

COMPONENT_ROLES = ("red", "blue_green")
"""Rôles des composantes de l'extraction R/GB, dans l'ordre de production."""


class FilterCatalogError(ValueError):
    """Catalogue illisible ou incohérent."""


class FilterDeclarationError(ValueError):
    """Déclarations de filtre invalides ou contradictoires, toutes listées.

    Parameters
    ----------
    problems : sequence of str
        Un message par écart, avec sa localisation.
    """

    def __init__(self, problems: Sequence[str]) -> None:
        self.problems = list(problems)
        details = "\n".join(f"  - {problem}" for problem in self.problems)
        super().__init__(f"Déclaration de filtre invalide :\n{details}")


def normalize_name(name: str) -> str:
    """Forme de comparaison d'un identifiant ou alias.

    Casse ignorée ; espaces, soulignés et points deviennent des tirets, tirets
    multiples réduits. ``"Optolong L_eXtreme"`` devient ``"optolong-l-extreme"``.
    """
    return re.sub(r"[\s_.\-]+", "-", name.strip().lower()).strip("-")


@dataclass(frozen=True)
class FilterProfile:
    """Profil de reconstruction partagé par plusieurs filtres.

    Attributes
    ----------
    id : str
        Identifiant stable (``ha-oiii``…).
    label : str
        Nom lisible.
    strategy : str
        ``rgb`` ou ``r-gb-extraction``.
    enabled : bool
        Faux pour un profil dont la stratégie reste à valider : le traitement
        RGB historique s'applique alors, avec la limitation journalisée.
    components : Mapping[str, str]
        Nom de chaque composante produite, par rôle (``red``, ``blue_green``).
    mixed : tuple of str
        Rôles dont la composante mélange plusieurs raies non séparées.
    limitations : str
        Limites scientifiques du traitement effectivement appliqué.
    """

    id: str
    label: str
    strategy: str
    enabled: bool
    components: Mapping[str, str]
    mixed: tuple[str, ...]
    limitations: str

    @property
    def effective_strategy(self) -> str:
        """Stratégie réellement appliquée : RGB tant que le profil est désactivé."""
        return self.strategy if self.enabled else RGB_STRATEGY

    def component_label(self, role: str) -> str:
        """Nom de la composante ``role``, marqué « mélange » s'il y a lieu."""
        name = self.components[role]
        return f"{name} (mélange)" if role in self.mixed else name


@dataclass(frozen=True)
class FilterBand:
    """Bande transmise publiée ; ``None`` pour une valeur non vérifiée."""

    line: str
    center_nm: float | None
    fwhm_nm: float | None


@dataclass(frozen=True)
class MultibandFilter:
    """Référence commerciale du catalogue."""

    id: str
    manufacturer: str
    name: str
    aliases: tuple[str, ...]
    profile: FilterProfile
    bands: tuple[FilterBand, ...]
    references: tuple[str, ...]
    notes: str

    def describe_bands(self) -> str:
        """Bandes lisibles, par exemple ``Ha 656.3 nm (7 nm), OIII 500.7 nm (7 nm)``."""
        parts = []
        for band in self.bands:
            text = band.line
            if band.center_nm is not None:
                text += f" {band.center_nm:g} nm"
            if band.fwhm_nm is not None:
                text += f" ({band.fwhm_nm:g} nm)"
            parts.append(text)
        return ", ".join(parts) or "non publiées"


class FilterCatalog:
    """Catalogue validé, indexé par identifiant et alias normalisés.

    Parameters
    ----------
    filters : iterable of MultibandFilter
        Filtres du catalogue ; identifiants et alias uniques une fois normalisés.

    Raises
    ------
    FilterCatalogError
        Si un identifiant ou un alias est porté par deux filtres.
    """

    def __init__(self, filters: Iterable[MultibandFilter]) -> None:
        self.filters = tuple(filters)
        self._index: dict[str, MultibandFilter] = {}
        for item in self.filters:
            for name in (item.id, *item.aliases):
                key = normalize_name(name)
                other = self._index.get(key)
                if other is not None and other is not item:
                    raise FilterCatalogError(
                        f"Nom de filtre {name!r} porté par {other.id} et {item.id}")
                self._index[key] = item

    @classmethod
    def load(cls, path: Path | str = CATALOG_PATH) -> FilterCatalog:
        """Lit et valide le catalogue JSON.

        Raises
        ------
        FilterCatalogError
            Fichier illisible, profil inconnu ou incomplet, stratégie inconnue.
        """
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise FilterCatalogError(f"Catalogue des filtres illisible ({path}) : {error}") from error
        try:
            profiles = {key: cls._profile(key, value) for key, value in data["profiles"].items()}
            filters = []
            for entry in data["filters"]:
                profile = profiles.get(entry["profile"])
                if profile is None:
                    raise FilterCatalogError(
                        f"Filtre {entry['id']} : profil inconnu {entry['profile']!r}")
                filters.append(MultibandFilter(
                    id=entry["id"], manufacturer=entry["manufacturer"], name=entry["name"],
                    aliases=tuple(entry.get("aliases", ())), profile=profile,
                    bands=tuple(FilterBand(band["line"], band.get("center_nm"), band.get("fwhm_nm"))
                                for band in entry.get("bands", ())),
                    references=tuple(entry.get("references", ())),
                    notes=entry.get("notes", "")))
        except (KeyError, TypeError) as error:
            raise FilterCatalogError(f"Catalogue des filtres incomplet ({path}) : {error!r}") from error
        return cls(filters)

    @staticmethod
    def _profile(key: str, value: Mapping[str, object]) -> FilterProfile:
        """Construit un profil et vérifie la cohérence stratégie/composantes."""
        strategy = str(value["strategy"])
        if strategy not in STRATEGIES:
            raise FilterCatalogError(f"Profil {key} : stratégie inconnue {strategy!r}")
        components = dict(value.get("components") or {})
        if strategy == R_GB_EXTRACTION_STRATEGY and set(components) != set(COMPONENT_ROLES):
            raise FilterCatalogError(
                f"Profil {key} : composantes {', '.join(COMPONENT_ROLES)} requises")
        mixed = tuple(value.get("mixed") or ())
        if not set(mixed) <= set(components):
            raise FilterCatalogError(f"Profil {key} : composante mélangée inconnue")
        return FilterProfile(
            id=key, label=str(value["label"]), strategy=strategy,
            enabled=bool(value["enabled"]), components=components, mixed=mixed,
            limitations=str(value.get("limitations", "")))

    def find(self, name: str) -> MultibandFilter:
        """Retourne le filtre d'identifiant ou d'alias ``name``.

        Raises
        ------
        KeyError
            Si le nom est inconnu ; le message rappelle ``--list-filters``.
        """
        item = self._index.get(normalize_name(name))
        if item is None:
            raise KeyError(f"filtre inconnu {name!r} (voir --list-filters)")
        return item

    def describe(self) -> str:
        """Texte de ``--list-filters`` : un bloc par filtre, triés par identifiant."""
        blocks = []
        for item in sorted(self.filters, key=lambda entry: entry.id):
            profile = item.profile
            lines = [
                f"{item.id}",
                f"  Nom          : {item.manufacturer} {item.name}",
                f"  Alias        : {', '.join(item.aliases) or '-'}",
                f"  Bandes       : {item.describe_bands()}",
                f"  Profil       : {profile.id} ({profile.label})",
            ]
            if profile.effective_strategy == R_GB_EXTRACTION_STRATEGY:
                lines.append("  Traitement   : extraction R/GB, composantes "
                             + " et ".join(profile.component_label(role)
                                           for role in COMPONENT_ROLES))
            else:
                lines.append("  Traitement   : RGB historique"
                             + ("" if profile.enabled else " (profil non activé)"))
            if profile.limitations:
                lines.append(f"  Limitations  : {profile.limitations}")
            if item.notes:
                lines.append(f"  Notes        : {item.notes}")
            blocks.append("\n".join(lines))
        return "\n\n".join(blocks)


@dataclass(frozen=True)
class ResolvedFilter:
    """Filtre retenu pour une session et origine de sa déclaration.

    Attributes
    ----------
    filter : MultibandFilter
        Référence du catalogue.
    source : str
        ``--filter`` ou chemin du ``filter.txt`` retenu.
    """

    filter: MultibandFilter
    source: str

    @property
    def profile(self) -> FilterProfile:
        """Profil de reconstruction du filtre."""
        return self.filter.profile

    def summary(self) -> dict[str, object]:
        """Résumé JSON pour les rapports et les empreintes de cache (SPEC-FIL-009)."""
        profile = self.profile
        return {
            "filter": self.filter.id,
            "source": self.source,
            "profile": profile.id,
            "strategy": profile.effective_strategy,
            "components": dict(profile.components)
            if profile.effective_strategy == R_GB_EXTRACTION_STRATEGY else {},
            "mixed": list(profile.mixed),
            "limitations": profile.limitations,
        }


def read_declaration(directory: Path, catalog: FilterCatalog) -> tuple[MultibandFilter | None, list[str]]:
    """Lit le ``filter.txt`` d'un répertoire, s'il existe.

    Le fichier contient une seule valeur non vide ; les lignes vides et les
    espaces autour sont ignorés.

    Returns
    -------
    tuple
        Filtre déclaré (``None`` sans fichier ou en cas d'erreur) et liste des
        problèmes : fichier illisible, vide, à plusieurs valeurs, filtre inconnu.
    """
    path = Path(directory) / DECLARATION_FILE_NAME
    if not path.is_file():
        return None, []
    try:
        values = path.read_text(encoding="utf-8").split()
    except (OSError, UnicodeDecodeError) as error:
        return None, [f"{path} : illisible ({error})"]
    if not values:
        return None, [f"{path} : fichier vide"]
    if len(values) > 1:
        return None, [f"{path} : une seule valeur attendue, {len(values)} trouvées"]
    try:
        return catalog.find(values[0]), []
    except KeyError as error:
        return None, [f"{path} : {error.args[0]}"]


def resolve_filters(
    panels: Sequence[tuple[Path, Sequence[Path]]],
    root: Path,
    catalog: FilterCatalog,
    cli_filter: str | None = None,
) -> dict[Path, ResolvedFilter | None]:
    """Résout le filtre de chaque session avant tout calcul (SPEC-FIL-003, SPEC-FIL-008).

    Ordre de priorité : ``--filter`` ; ``filter.txt`` de la session ; celui du
    panneau (mosaïque, si distinct de la session) ; celui de l'objet. Une
    déclaration locale remplace celle des niveaux supérieurs, qui sont tout de
    même lus : un fichier invalide est signalé à tout niveau. ``--filter`` ne
    doit contredire, pour aucune session, la déclaration retenue. Des sessions d'un même
    panneau peuvent avoir des filtres différents : ``group_sessions`` les
    sépare ensuite.

    Parameters
    ----------
    panels : sequence of (Path, sequence of Path)
        Chaque panneau (la racine hors mosaïque) et ses sessions.
    root : Path
        Répertoire de l'objet.
    catalog : FilterCatalog
        Catalogue des filtres.
    cli_filter : str, optional
        Valeur de ``--filter``.

    Returns
    -------
    dict
        Filtre résolu par session, ``None`` sans déclaration.

    Raises
    ------
    FilterDeclarationError
        Avec tous les écarts : valeur inconnue, fichier vide ou multiple,
        conflit avec ``--filter``.
    """
    problems: list[str] = []
    declared: dict[Path, tuple[MultibandFilter | None, Path | None]] = {}

    def declaration(directory: Path) -> tuple[MultibandFilter | None, Path | None]:
        """Déclaration d'un niveau, lue une seule fois."""
        directory = Path(directory)
        if directory not in declared:
            item, errors = read_declaration(directory, catalog)
            problems.extend(errors)
            declared[directory] = (item, directory / DECLARATION_FILE_NAME if item else None)
        return declared[directory]

    forced = None
    if cli_filter is not None:
        try:
            forced = catalog.find(cli_filter)
        except KeyError as error:
            problems.append(f"--filter : {error.args[0]}")

    resolved: dict[Path, ResolvedFilter | None] = {}
    for panel, sessions in panels:
        levels = [Path(panel)] if Path(panel) != Path(root) else []
        levels.append(Path(root))
        for session in sessions:
            chain = [Path(session)] + [level for level in levels if level != Path(session)]
            # Tous les niveaux sont lus : un filter.txt invalide reste signalé
            # même quand une déclaration plus proche l'emporte (SPEC-FIL-003).
            levels_read = [declaration(directory) for directory in chain]
            local = next(((item, path) for item, path in levels_read if item), (None, None))
            item, path = local
            if cli_filter is not None:
                if item is not None and forced is not None and item.id != forced.id:
                    problems.append(
                        f"{session} : --filter {forced.id} contredit {path} ({item.id})")
                resolved[Path(session)] = (ResolvedFilter(forced, "--filter")
                                           if forced is not None else None)
            else:
                resolved[Path(session)] = ResolvedFilter(item, str(path)) if item else None
    if problems:
        raise FilterDeclarationError(problems)
    return resolved


NO_FILTER_SUFFIX = "sans-filtre"
"""Suffixe de sortie du groupe des sessions sans filtre déclaré."""


@dataclass(frozen=True)
class FilterGroup:
    """Sessions d'un même filtre, empilées ensemble et séparément des autres.

    Attributes
    ----------
    filter : MultibandFilter or None
        Filtre commun ; ``None`` pour les sessions sans déclaration.
    sessions : tuple of Path
        Sessions du groupe, dans l'ordre de l'arborescence.
    """

    filter: MultibandFilter | None
    sessions: tuple[Path, ...]

    @property
    def suffix(self) -> str:
        """Suffixe du nom de sortie : identifiant du filtre ou ``sans-filtre``."""
        return self.filter.id if self.filter is not None else NO_FILTER_SUFFIX


def group_sessions(
    sessions: Sequence[Path], resolved: Mapping[Path, ResolvedFilter | None],
) -> list[FilterGroup]:
    """Regroupe les sessions par filtre résolu (SPEC-FIL-008).

    Deux sessions ne partagent un groupe, donc un stack, que si elles ont le
    même filtre, ou aucun. Les groupes suivent l'ordre de leur première
    session ; les sessions gardent leur ordre.

    Examples
    --------
    >>> group_sessions([Path("a"), Path("b")], {Path("a"): None, Path("b"): None})[0].suffix
    'sans-filtre'
    """
    groups: dict[str | None, list[Path]] = {}
    filters: dict[str | None, MultibandFilter | None] = {}
    for session in sessions:
        entry = resolved.get(Path(session))
        key = entry.filter.id if entry is not None else None
        groups.setdefault(key, []).append(Path(session))
        filters[key] = entry.filter if entry is not None else None
    return [FilterGroup(filters[key], tuple(members)) for key, members in groups.items()]


STACK_SETTING_KEY = "multiband_filter"
"""Clé des réglages d'empilement décrivant le filtre du groupe (SPEC-FIL-009)."""


R_GB_COMPOSITION_VERSION = 8
"""Version de la composition R/GB, à incrémenter quand le recalage des
composantes change : elle invalide les stacks R/GB en cache (version 4 :
photosites R recalés comme Siril, puis plan rouge réaligné sur les étoiles
du plan bleu-vert après l'empilement ; version 5 : mesure de ce décalage à
fenêtres proportionnelles à la FWHM ; version 6 : réponse des photosites B
ramenée à celle des G dans la composante bleu-verte ; version 7 : bruit des
sites B égalisé sur celui des G ; version 8 : composante bleu-verte tirée
des seuls photosites G, sans correction B/G)."""


def stack_setting(resolved: ResolvedFilter | None) -> dict[str, object] | None:
    """Réglage d'empilement du filtre d'un groupe, ou ``None`` sans filtre.

    Contient ce dont dépendent les résultats (filtre, profil, stratégie,
    composantes), pas l'origine de la déclaration : déplacer un
    ``filter.txt`` sans changer de filtre n'invalide aucun stack.
    """
    if resolved is None:
        return None
    summary = resolved.summary()
    setting = {key: summary[key] for key in ("filter", "profile", "strategy", "components", "mixed")}
    if setting["strategy"] == R_GB_EXTRACTION_STRATEGY:
        setting["composition"] = R_GB_COMPOSITION_VERSION
    return setting


def keeps_cfa(stack_params: Mapping[str, object]) -> bool:
    """Vrai si l'empilement exige les poses CFA non dématricées.

    C'est le cas du Drizzle (``auto`` ou ``force``) et de l'extraction R/GB.
    """
    setting = stack_params.get(STACK_SETTING_KEY)
    extraction = (isinstance(setting, Mapping)
                  and setting.get("strategy") == R_GB_EXTRACTION_STRATEGY)
    return extraction or stack_params.get("drizzle", "off") != "off"
