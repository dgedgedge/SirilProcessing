"""Catalogue des filtres multibandes et résolution par session (SPEC-002)."""
import json
from pathlib import Path

import pytest

from lib.multiband_filters import (
    R_GB_EXTRACTION_STRATEGY,
    RGB_STRATEGY,
    FilterCatalog,
    FilterCatalogError,
    FilterDeclarationError,
    group_sessions,
    normalize_name,
    resolve_filters,
)


@pytest.fixture(scope="module")
def catalog() -> FilterCatalog:
    """Catalogue livré."""
    return FilterCatalog.load()


def _declare(directory: Path, text: str) -> Path:
    """Crée ``directory`` et son filter.txt."""
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "filter.txt").write_text(text, encoding="utf-8")
    return directory


def test_shipped_catalog_covers_required_families(catalog: FilterCatalog) -> None:
    """Familles minimales de SPEC-FIL-004 présentes, chaque filtre référencé."""
    profiles = {item.profile.id for item in catalog.filters}
    assert {"ha-oiii", "sii-oiii", "sii-hbeta", "ha-oiii-hbeta", "ha-sii-oiii",
            "broadband-rgb"} <= profiles
    assert all(item.references for item in catalog.filters)


@pytest.mark.parametrize("name", ["optolong-l-extreme", "L-eXtreme", " l_extreme ",
                                  "LEXTREME", "Optolong L eXtreme"])
def test_identifiers_and_aliases_resolve(catalog: FilterCatalog, name: str) -> None:
    """Identifiant et alias, casse et séparateurs ignorés."""
    item = catalog.find(name)
    assert item.id == "optolong-l-extreme"
    assert item.profile.components == {"red": "Ha", "blue_green": "OIII"}
    assert item.profile.effective_strategy == R_GB_EXTRACTION_STRATEGY


def test_unknown_filter_points_to_the_list(catalog: FilterCatalog) -> None:
    """Un nom inconnu est refusé avec un renvoi vers --list-filters."""
    with pytest.raises(KeyError, match="--list-filters"):
        catalog.find("filtre-imaginaire")


def test_disabled_profile_falls_back_to_rgb(catalog: FilterCatalog) -> None:
    """SII/Hβ, à valider, garde le traitement RGB historique et le dit."""
    profile = catalog.find("alp-t-sii-hb").profile
    assert not profile.enabled
    assert profile.effective_strategy == RGB_STRATEGY
    assert "profil non activé" in catalog.describe()


def test_mixed_components_are_labelled(catalog: FilterCatalog) -> None:
    """Les composantes mélangées sont identifiées comme telles."""
    assert catalog.find("l-enhance").profile.component_label("blue_green") == "OIII+Hb (mélange)"
    assert catalog.find("triband-rgb-ultra").profile.component_label("red") == "Ha+SII (mélange)"


def test_list_shows_identifier_name_bands_profile_and_limits(catalog: FilterCatalog) -> None:
    """--list-filters : identifiant, nom, bandes, profil, limitations."""
    text = catalog.describe()
    block = text[text.index("optolong-l-extreme\n"):].split("\n\n")[0]
    assert "Optolong L-eXtreme" in block
    assert "Ha 656.3 nm (7 nm)" in block and "OIII 500.7 nm (7 nm)" in block
    assert "ha-oiii" in block and "Limitations" in block


def test_normalize_name() -> None:
    """Séparateurs uniformisés."""
    assert normalize_name("  Optolong  L_eXtreme. ") == "optolong-l-extreme"


@pytest.mark.parametrize("change, message", [
    (lambda data: data["profiles"]["ha-oiii"].update(strategy="magique"), "stratégie inconnue"),
    (lambda data: data["profiles"]["ha-oiii"].update(components={"red": "Ha"}), "composantes"),
    (lambda data: data["filters"][1].update(aliases=["l-extreme"]), "porté par"),
    (lambda data: data["filters"][0].update(profile="absent"), "profil inconnu"),
    (lambda data: data["filters"][0].pop("name"), "incomplet"),
])
def test_invalid_catalogs_are_refused(tmp_path: Path, change, message: str) -> None:
    """Catalogue incohérent : erreur explicite au chargement."""
    data = json.loads(Path("lib/multiband_filters.json").read_text(encoding="utf-8"))
    change(data)
    path = tmp_path / "catalog.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(FilterCatalogError, match=message):
        FilterCatalog.load(path)


def test_no_declaration_keeps_historical_processing(tmp_path: Path, catalog: FilterCatalog) -> None:
    """Sans filtre déclaré : aucun filtre résolu."""
    root = tmp_path / "M33"
    sessions = [root / "s1", root / "s2"]
    assert resolve_filters([(root, sessions)], root, catalog) == {
        sessions[0]: None, sessions[1]: None}


def test_single_session_declaration(tmp_path: Path, catalog: FilterCatalog) -> None:
    """Session unique : le filter.txt de la racine est celui de la session."""
    root = _declare(tmp_path / "NGC6960", "optolong-l-extreme\n")
    resolved = resolve_filters([(root, [root])], root, catalog)[root]
    assert resolved.filter.id == "optolong-l-extreme"
    assert resolved.source == str(root / "filter.txt")
    assert resolved.summary()["components"] == {"red": "Ha", "blue_green": "OIII"}


def test_root_declaration_is_inherited_and_locally_replaced(
    tmp_path: Path, catalog: FilterCatalog,
) -> None:
    """La racine donne le défaut, une session le remplace."""
    root = _declare(tmp_path / "M33", "l-extreme")
    s1, s2 = root / "s1", _declare(root / "s2", "l-ultimate")
    s1.mkdir()
    resolved = resolve_filters([(root, [s1]), (root, [s2])], root, catalog)
    assert resolved[s1].filter.id == "optolong-l-extreme"
    assert resolved[s1].source == str(root / "filter.txt")
    assert resolved[s2].filter.id == "optolong-l-ultimate"


def test_panel_declaration_applies_to_its_sessions(tmp_path: Path, catalog: FilterCatalog) -> None:
    """Mosaïque : session > panneau > objet."""
    root = _declare(tmp_path / "M31", "l-pro")
    north = _declare(root / "north", "l-extreme")
    south = root / "south"
    sessions = {north: [north / "n1"], south: [south / "s1"]}
    resolved = resolve_filters(list(sessions.items()), root, catalog)
    assert resolved[north / "n1"].filter.id == "optolong-l-extreme"
    assert resolved[south / "s1"].filter.id == "optolong-l-pro"


def test_cli_filter_applies_without_declaration_and_may_repeat_it(
    tmp_path: Path, catalog: FilterCatalog,
) -> None:
    """--filter seul, ou identique à la déclaration (alias compris)."""
    root = _declare(tmp_path / "M33", "optolong-l-extreme")
    resolved = resolve_filters([(root, [root])], root, catalog, cli_filter="L-eXtreme")
    assert resolved[root].source == "--filter"
    bare = tmp_path / "M42"
    assert resolve_filters([(bare, [bare])], bare, catalog, "l-pro")[bare].filter.id == "optolong-l-pro"


def test_cli_filter_conflict_is_located(tmp_path: Path, catalog: FilterCatalog) -> None:
    """--filter contredisant une déclaration applicable : arrêt localisé."""
    root = tmp_path / "M33"
    session = _declare(root / "s1", "l-ultimate")
    with pytest.raises(FilterDeclarationError) as error:
        resolve_filters([(root, [session])], root, catalog, cli_filter="l-extreme")
    assert str(session / "filter.txt") in error.value.problems[0]


@pytest.mark.parametrize("text, message", [
    ("", "fichier vide"), ("  \n\n", "fichier vide"),
    ("l-extreme l-pro", "une seule valeur"), ("inconnu", "filtre inconnu"),
])
def test_invalid_declarations_are_refused(
    tmp_path: Path, catalog: FilterCatalog, text: str, message: str,
) -> None:
    """Fichier vide, multiple ou inconnu : erreur avant tout calcul."""
    root = _declare(tmp_path / "M33", text)
    with pytest.raises(FilterDeclarationError, match=message):
        resolve_filters([(root, [root])], root, catalog)


@pytest.mark.parametrize("panel_text, root_text", [("inconnu", "l-pro"), ("l-pro", "l-extreme l-pro")])
def test_shadowed_invalid_declaration_is_still_refused(
    tmp_path: Path, catalog: FilterCatalog, panel_text: str, root_text: str,
) -> None:
    """Un filter.txt invalide du panneau ou de l'objet est signalé même si la session déclare."""
    root = _declare(tmp_path / "M31", root_text)
    panel = _declare(root / "north", panel_text)
    session = _declare(panel / "n1", "l-extreme")
    with pytest.raises(FilterDeclarationError, match="filtre inconnu|une seule valeur"):
        resolve_filters([(panel, [session])], root, catalog)


def test_unknown_cli_filter_is_refused(tmp_path: Path, catalog: FilterCatalog) -> None:
    """--filter inconnu."""
    root = tmp_path / "M33"
    with pytest.raises(FilterDeclarationError, match="--filter : filtre inconnu"):
        resolve_filters([(root, [root])], root, catalog, cli_filter="xyz")


def test_sessions_of_different_filters_form_separate_groups(
    tmp_path: Path, catalog: FilterCatalog,
) -> None:
    """SPEC-FIL-008 : filtres différents (ou absents) dans un même panneau, sans erreur."""
    root = tmp_path / "M33"
    s1, s2, s3 = _declare(root / "s1", "l-extreme"), root / "s2", _declare(root / "s3", "lextreme")
    s2.mkdir(parents=True)
    resolved = resolve_filters([(root, [s1, s2, s3])], root, catalog)
    groups = group_sessions([s1, s2, s3], resolved)
    assert [(group.suffix, group.sessions) for group in groups] == [
        ("optolong-l-extreme", (s1, s3)), ("sans-filtre", (s2,))]
