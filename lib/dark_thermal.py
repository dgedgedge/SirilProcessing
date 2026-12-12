"""Compatibilité thermique des master darks et des lights (SPEC-001).

Garantie (EXG-001) : un light n'est calibré avec un master dark que si
l'écart entre sa température et celle de **chacun** des darks ayant contribué
au master ne dépasse pas la tolérance (1,0 °C par défaut, borne incluse).

Les extrêmes suffisent à le démontrer : chaque dark de température ``Td``
admet les lights de ``[Td - tau ; Td + tau]`` ; l'intersection de ces
intervalles vaut ``[Dmax - tau ; Dmin + tau]`` (EXG-030). Pour un groupe de
lights ``[Lmin ; Lmax]``, le pire écart est
``max(|Lmin - Dmax|, |Lmax - Dmin|)`` (EXG-031).

Les températures sont comparées en décimal exact (EXG-041) : un flottant lu
dans un en-tête FITS est converti par sa représentation décimale la plus
courte (``repr``), qui restitue le texte de l'en-tête. Aucune marge
numérique n'est ajoutée : 1,0 °C est accepté, 1,01 °C refusé.

Les métadonnées des masters (EXG-020) sont écrites dans l'en-tête FITS
(``TEMPNOM``, ``TEMPMIN``, ``TEMPMAX``, ``TEMPMEAN``, ``TEMPSTD``, ``NDARKS``,
``TEMPSCHV``) et dans un manifeste JSON voisin (``<master>.thermal.json``) qui
liste les darks contributeurs et leurs températures d'origine. Un master sans
ces métadonnées, ou avec des bornes incohérentes, n'est jamais qualifié
automatiquement (EXG-021) : sa température nominale ne suffit pas.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from decimal import ROUND_FLOOR, Decimal, InvalidOperation
import json
import math
import os
from pathlib import Path
import statistics

DEFAULT_TOLERANCE_C = 1.0
"""Écart maximal dark/light par défaut, en °C (EXG-001, borne incluse)."""
DEFAULT_GROUP_WIDTH_C = 1.0
"""Largeur par défaut des groupes de température des darks et des lights, en °C."""
SCHEMA_VERSION = 1
"""Version du schéma des métadonnées thermiques des masters."""
MANIFEST_SUFFIX = ".thermal.json"
"""Suffixe du manifeste qui accompagne un master : ``X.fit`` → ``X.thermal.json``."""

KEY_NOMINAL = "TEMPNOM"
KEY_MIN = "TEMPMIN"
KEY_MAX = "TEMPMAX"
KEY_MEAN = "TEMPMEAN"
KEY_STD = "TEMPSTD"
KEY_SCHEMA = "TEMPSCHV"
KEY_COUNT = "NDARKS"


def to_decimal(value: object) -> Decimal:
    """Convertit une température ou une tolérance en décimal exact.

    Parameters
    ----------
    value : object
        Nombre ou texte numérique. Un ``float`` est converti par ``repr``,
        sa plus courte écriture décimale, sans arrondi applicatif.

    Returns
    -------
    Decimal
        Valeur finie.

    Raises
    ------
    ValueError
        Valeur absente, booléenne, non numérique ou non finie.

    >>> to_decimal(-9.30000019073486)
    Decimal('-9.30000019073486')
    >>> to_decimal('1.0')
    Decimal('1.0')
    """
    if value is None or isinstance(value, bool):
        raise ValueError(f"Température absente ou invalide : {value!r}")
    try:
        if isinstance(value, Decimal):
            number = value
        elif isinstance(value, float):
            number = Decimal(repr(value))
        elif isinstance(value, int):
            number = Decimal(value)
        elif isinstance(value, str):
            number = Decimal(value.strip())
        else:
            raise ValueError(f"Température non numérique : {value!r}")
    except InvalidOperation as error:
        raise ValueError(f"Température non numérique : {value!r}") from error
    if not number.is_finite():
        raise ValueError(f"Température non finie : {value!r}")
    return number


def validate_tolerance(value: object) -> Decimal:
    """Retourne la tolérance dark/light, finie et positive ou nulle (EXG-040)."""
    tolerance = to_decimal(value)
    if tolerance < 0:
        raise ValueError(f"Tolérance de température négative : {value!r}")
    return tolerance


def validate_group_width(value: object) -> Decimal:
    """Retourne une largeur de groupe de température finie et strictement positive."""
    width = to_decimal(value)
    if width <= 0:
        raise ValueError(f"Largeur de groupe de température non positive : {value!r}")
    return width


def nominal_temperature(temperature: object, width: object = DEFAULT_GROUP_WIDTH_C) -> Decimal:
    """Centre du groupe de température, intervalles semi-ouverts (EXG-011).

    Le groupe de centre ``c`` réunit ``[c - width/2 ; c + width/2[`` :
    ``c = floor(T / width + 1/2) × width``. Une température située sur une
    frontière appartient au groupe supérieur.

    >>> str(nominal_temperature(-9.5))
    '-9.0'
    >>> str(nominal_temperature(-10.5))
    '-10.0'
    >>> str(nominal_temperature(-9.6, 0.5))
    '-9.5'
    """
    step = validate_group_width(width)
    ratio = to_decimal(temperature) / step + Decimal("0.5")
    return ratio.to_integral_value(rounding=ROUND_FLOOR) * step


def format_temperature(value: Decimal | float) -> str:
    """Écriture d'une température dans une clé de groupe : ``-10.0``, ``-9.5``.

    >>> format_temperature(nominal_temperature(-0.4))
    '0.0'
    """
    return str(float(value) + 0.0)  # + 0.0 : jamais de « -0.0 »


@dataclass(frozen=True)
class ThermalRange:
    """Températures extrêmes réelles d'un ensemble de poses, en °C.

    ``mean`` et ``std`` (écart-type de population) sont descriptifs ;
    seuls les extrêmes interviennent dans la compatibilité.
    """

    minimum: Decimal
    maximum: Decimal
    mean: float | None = None
    std: float | None = None
    count: int = 0

    def __post_init__(self) -> None:
        if not (self.minimum.is_finite() and self.maximum.is_finite()):
            raise ValueError("Bornes de température non finies")
        if self.minimum > self.maximum:
            raise ValueError(
                f"Bornes de température inversées : {self.minimum} > {self.maximum}")

    @classmethod
    def from_temperatures(cls, values: Iterable[object]) -> ThermalRange:
        """Bornes, moyenne et écart-type de températures toutes valides.

        Raises
        ------
        ValueError
            Liste vide ou température absente, non numérique ou non finie.
        """
        numbers = [to_decimal(value) for value in values]
        if not numbers:
            raise ValueError("Aucune température")
        floats = [float(number) for number in numbers]
        return cls(min(numbers), max(numbers), statistics.fmean(floats),
                   statistics.pstdev(floats), len(numbers))

    @property
    def amplitude(self) -> Decimal:
        """Écart entre les extrêmes."""
        return self.maximum - self.minimum

    @property
    def center(self) -> float:
        """Moyenne si elle est connue, sinon milieu des extrêmes."""
        if self.mean is not None:
            return self.mean
        return float((self.minimum + self.maximum) / 2)

    def __str__(self) -> str:
        return f"[{self.minimum} ; {self.maximum}]"


def worst_gap(darks: ThermalRange, lights: ThermalRange) -> Decimal:
    """Plus grand écart entre un light et un dark des deux ensembles (EXG-031)."""
    return max(abs(lights.minimum - darks.maximum), abs(lights.maximum - darks.minimum))


def is_compatible(darks: ThermalRange, lights: ThermalRange,
                  tolerance: object = DEFAULT_TOLERANCE_C) -> bool:
    """Indique si chaque light est à ``tolerance`` au plus de chaque dark."""
    return worst_gap(darks, lights) <= validate_tolerance(tolerance)


def allowed_light_range(darks: ThermalRange,
                        tolerance: object = DEFAULT_TOLERANCE_C) -> tuple[Decimal, Decimal] | None:
    """Plage des lights exploitables ``[Dmax - tau ; Dmin + tau]``, ou None si vide (EXG-030)."""
    tau = validate_tolerance(tolerance)
    low, high = darks.maximum - tau, darks.minimum + tau
    return (low, high) if low <= high else None


def manifest_path(master: Path | str) -> Path:
    """Manifeste thermique d'un master : même nom, suffixe ``.thermal.json``."""
    master = Path(master)
    return master.with_name(master.stem + MANIFEST_SUFFIX)


def header_values(nominal: Decimal | None, thermal: ThermalRange) -> dict[str, object]:
    """Mots-clés FITS des métadonnées thermiques d'un master."""
    values: dict[str, object] = {
        KEY_MIN: float(thermal.minimum),
        KEY_MAX: float(thermal.maximum),
        KEY_MEAN: thermal.mean,
        KEY_STD: thermal.std,
        KEY_COUNT: thermal.count,
        KEY_SCHEMA: SCHEMA_VERSION,
    }
    if nominal is not None:
        values[KEY_NOMINAL] = float(nominal)
    return values


def read_master_range(header: Mapping[str, object] | None) -> tuple[ThermalRange | None, str]:
    """Bornes thermiques fiables d'un master, ou None avec le motif du refus (EXG-021).

    Un master n'est qualifié que s'il porte le schéma courant, des bornes
    numériques finies et ordonnées, et au moins un contributeur.
    """
    if header is None:
        return None, "en-tête illisible"
    if header.get(KEY_SCHEMA) != SCHEMA_VERSION:
        return None, "métadonnées thermiques absentes (master à reconstruire)"
    try:
        count = int(header.get(KEY_COUNT))  # type: ignore[arg-type]
        mean = header.get(KEY_MEAN)
        std = header.get(KEY_STD)
        thermal = ThermalRange(
            to_decimal(header.get(KEY_MIN)), to_decimal(header.get(KEY_MAX)),
            float(mean) if mean is not None else None,
            float(std) if std is not None else None, count)
    except (TypeError, ValueError) as error:
        return None, f"métadonnées thermiques invalides : {error}"
    if count < 1:
        return None, "métadonnées thermiques invalides : aucun dark contributeur"
    if thermal.mean is not None and not math.isfinite(thermal.mean):
        return None, "métadonnées thermiques invalides : moyenne non finie"
    return thermal, ""


def write_manifest(master: Path, nominal: Decimal | None, thermal: ThermalRange,
                   sources: Sequence[Mapping[str, object]],
                   acquisition: Mapping[str, object]) -> Path:
    """Écrit le manifeste thermique d'un master, de façon atomique.

    Parameters
    ----------
    master : Path
        Master décrit.
    nominal : Decimal or None
        Température nominale de son groupe.
    thermal : ThermalRange
        Extrêmes et statistiques des darks admis à l'intégration.
    sources : sequence of mapping
        Un élément par dark contributeur : ``path``, ``temperature_c`` (texte
        décimal d'origine), et facultativement ``date_obs``, ``size``,
        ``mtime_ns``.
    acquisition : mapping
        Caractéristiques de compatibilité non thermiques.
    """
    document = {
        "metadata_schema_version": SCHEMA_VERSION,
        "master": Path(master).name,
        "temperature_nominal_c": None if nominal is None else str(nominal),
        "temperature_min_c": str(thermal.minimum),
        "temperature_max_c": str(thermal.maximum),
        "temperature_mean_c": thermal.mean,
        "temperature_std_c": thermal.std,
        "dark_count": thermal.count,
        "source_darks": [dict(source) for source in sources],
        "acquisition_parameters": dict(acquisition),
    }
    target = manifest_path(master)
    temporary = target.with_name(target.name + ".tmp")
    temporary.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n",
                         encoding="utf-8")
    os.replace(temporary, target)
    return target


def read_manifest(master: Path | str) -> dict[str, object] | None:
    """Manifeste thermique d'un master, ou None s'il manque ou est illisible."""
    path = manifest_path(master)
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return document if isinstance(document, dict) else None


@dataclass(frozen=True)
class DarkCandidate:
    """Master dark compatible hors température, à un niveau de recherche.

    ``thermal`` vaut None pour un master non qualifiable ; ``reason`` en
    donne alors le motif.
    """

    path: str
    level: int
    level_name: str
    thermal: ThermalRange | None
    nominal: float | None = None
    reason: str = ""


@dataclass(frozen=True)
class DarkDecision:
    """Master retenu pour un ensemble de lights, avec son pire écart."""

    candidate: DarkCandidate
    lights: ThermalRange
    gap: Decimal


@dataclass
class DarkPlan:
    """Répartition de lights entre masters (EXG-032).

    ``parts`` associe chaque décision à ses lights, dans l'ordre des
    chemins des masters ; ``unmatched`` liste les lights sans master
    compatible, qui restent non calibrées.
    """

    parts: list[tuple[DarkDecision, list[int]]] = field(default_factory=list)
    unmatched: list[int] = field(default_factory=list)
    whole_group: bool = False


def rank_key(candidate: DarkCandidate, lights: ThermalRange) -> tuple:
    """Classement déterministe des masters éligibles d'un niveau (EXG-033).

    Pire écart, puis écart des moyennes, nombre de darks décroissant,
    amplitude du master et enfin chemin.
    """
    assert candidate.thermal is not None
    darks = candidate.thermal
    return (worst_gap(darks, lights), abs(darks.center - lights.center),
            -darks.count, darks.amplitude, candidate.path)


def choose_master(candidates: Sequence[DarkCandidate], lights: ThermalRange,
                  tolerance: object = DEFAULT_TOLERANCE_C) -> DarkDecision | None:
    """Master éligible du premier niveau qui en possède, le mieux classé.

    Les niveaux sont parcourus dans l'ordre croissant de ``level`` (session,
    panneau, racine, bibliothèque). Un master non qualifié n'est jamais
    éligible ; aucun classement ne rend éligible un master incompatible.
    """
    tau = validate_tolerance(tolerance)
    for level in sorted({candidate.level for candidate in candidates}):
        eligible = [candidate for candidate in candidates
                    if candidate.level == level and candidate.thermal is not None
                    and worst_gap(candidate.thermal, lights) <= tau]
        if eligible:
            best = min(eligible, key=lambda candidate: rank_key(candidate, lights))
            assert best.thermal is not None
            return DarkDecision(best, lights, worst_gap(best.thermal, lights))
    return None


def plan_masters(candidates: Sequence[DarkCandidate], temperatures: Sequence[object],
                 tolerance: object = DEFAULT_TOLERANCE_C) -> DarkPlan:
    """Répartit des lights entre masters compatibles (EXG-031, EXG-032).

    Un master qui couvre tout le groupe est préféré. Sinon, chaque light
    reçoit le meilleur master compatible avec sa propre température, et les
    lights sont réunies par master. Les extrêmes de chaque sous-groupe sont
    vérifiés de nouveau avant d'être retournés.

    Parameters
    ----------
    candidates : sequence of DarkCandidate
        Masters compatibles hors température.
    temperatures : sequence
        Température de chaque light, dans l'ordre des indices retournés.
    tolerance : float, optional
        Écart maximal dark/light, en °C.

    Raises
    ------
    ValueError
        Température de light absente ou invalide : aucune calibration
        automatique ne peut alors être démontrée (EXG-021).
    """
    if not temperatures:
        return DarkPlan()
    tau = validate_tolerance(tolerance)
    whole = choose_master(candidates, ThermalRange.from_temperatures(temperatures), tau)
    if whole is not None:
        return DarkPlan([(whole, list(range(len(temperatures))))], [], True)
    by_master: dict[str, list[int]] = {}
    chosen: dict[str, DarkCandidate] = {}
    unmatched: list[int] = []
    for index, temperature in enumerate(temperatures):
        decision = choose_master(candidates, ThermalRange.from_temperatures([temperature]), tau)
        if decision is None:
            unmatched.append(index)
            continue
        by_master.setdefault(decision.candidate.path, []).append(index)
        chosen[decision.candidate.path] = decision.candidate
    plan = DarkPlan(unmatched=unmatched)
    for path in sorted(by_master):
        indices = by_master[path]
        lights = ThermalRange.from_temperatures([temperatures[index] for index in indices])
        candidate = chosen[path]
        assert candidate.thermal is not None
        gap = worst_gap(candidate.thermal, lights)
        if gap > tau:  # impossible : chaque light est compatible avec ce master
            raise AssertionError(f"Sous-groupe incompatible avec {path} : {gap} > {tau}")
        plan.parts.append((DarkDecision(candidate, lights, gap), indices))
    return plan


def describe(decision: DarkDecision, tolerance: object) -> str:
    """Ligne de journal d'une décision acceptée (EXG-042)."""
    candidate = decision.candidate
    assert candidate.thermal is not None
    nominal = "inconnue" if candidate.nominal is None else f"{candidate.nominal:g} °C"
    return (f"master={candidate.path} niveau={candidate.level_name} nominal={nominal} "
            f"darks={candidate.thermal} lights={decision.lights} "
            f"écart_max={decision.gap} °C tolérance={to_decimal(tolerance)} °C décision=acceptée")
