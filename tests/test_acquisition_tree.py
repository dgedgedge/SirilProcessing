"""Structure imposée des données d'entrée : racine, panneaux, sessions, darks."""
from pathlib import Path

import pytest

from lib.acquisition_tree import AcquisitionTree, AcquisitionTreeError


def _tree(root: Path, *directories: str, files: tuple[str, ...] = ()) -> Path:
    """Crée ``root``, ses dossiers relatifs et quelques fichiers ordinaires."""
    root.mkdir(parents=True, exist_ok=True)
    for directory in directories:
        (root / directory).mkdir(parents=True, exist_ok=True)
    for name in files:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text("notes")
    return root


def test_sessions_with_root_dark_ignore_files_and_hidden_entries(tmp_path: Path) -> None:
    """Hors mosaïque : sessions triées, dark racine, fichiers et .cachés ignorés."""
    root = _tree(tmp_path / "M33", "s2/Light", "s1/light", "s1/flat", "s1/bias",
                 "Dark", ".thumbnails", files=("results.txt",))
    tree = AcquisitionTree.discover(root, mosaic=False)
    assert tree.sessions == (root / "s1", root / "s2")
    assert tree.dark_dir == root / "Dark"
    assert [panel.path for panel in tree.panels] == [root]


def test_single_session_root_keeps_its_dark_at_session_level(tmp_path: Path) -> None:
    """light/ direct : la racine est l'unique session et son dark lui appartient."""
    root = _tree(tmp_path / "M45", "Light", "Dark", "flat", files=("spcc.cfg",))
    tree = AcquisitionTree.discover(root, mosaic=False)
    assert tree.sessions == (root,)
    assert tree.dark_dir is None
    assert AcquisitionTree.session_dark_dir(root) == root / "Dark"


def test_single_session_refuses_other_directories(tmp_path: Path) -> None:
    """À côté de light/, seuls dark/, flat/ et bias/ sont admis."""
    root = _tree(tmp_path / "M45", "light", "dark", "bias", "notes", "night_2/light")
    with pytest.raises(AcquisitionTreeError) as error:
        AcquisitionTree.discover(root, mosaic=False)
    assert len(error.value.problems) == 2
    assert "seuls dark/, flat/ et bias/" in str(error.value)


def test_all_problems_are_reported_together(tmp_path: Path) -> None:
    """Toutes les anomalies sont listées avant tout calcul, avec la structure attendue."""
    root = _tree(tmp_path / "M33", "s1/light", "notes", "calib/flat")
    with pytest.raises(AcquisitionTreeError) as error:
        AcquisitionTree.discover(root, mosaic=False)
    assert error.value.problems == [
        f"{root / 'calib'} : n'est pas une session (light/ absent)",
        f"{root / 'notes'} : n'est pas une session (light/ absent)",
    ]
    assert "<racine>/<session>/light" in str(error.value)


@pytest.mark.parametrize("layout", [(), ("dark",)])
def test_root_without_session_is_refused(tmp_path: Path, layout: tuple[str, ...]) -> None:
    """Une racine vide, ou qui ne contient que des darks, n'a aucune session."""
    root = _tree(tmp_path / "empty", *layout)
    with pytest.raises(AcquisitionTreeError, match="aucune session"):
        AcquisitionTree.discover(root, mosaic=False)


def test_missing_root_is_refused(tmp_path: Path) -> None:
    """Un répertoire absent est signalé sans exception d'entrée-sortie."""
    with pytest.raises(AcquisitionTreeError, match="introuvable"):
        AcquisitionTree.discover(tmp_path / "absent", mosaic=False)


def test_mosaic_panels_sessions_and_dark_levels(tmp_path: Path) -> None:
    """Mosaïque : darks racine et panneau ; panneau à session unique sans dark de panneau."""
    root = _tree(tmp_path / "M31", "dark", "north/n1/light", "north/n2/light",
                 "north/Dark", "south/Light", "south/dark", files=("plan.txt",))
    tree = AcquisitionTree.discover(root, mosaic=True)
    north, south = tree.panels
    assert tree.dark_dir == root / "dark"
    assert (north.name, north.sessions, north.dark_dir) == (
        "north", (root / "north/n1", root / "north/n2"), root / "north/Dark")
    assert (south.sessions, south.dark_dir) == ((root / "south",), None)
    assert tree.sessions == (root / "north/n1", root / "north/n2", root / "south")


@pytest.mark.parametrize(("layout", "message"), [
    (("light", "a/light", "b/light"), "directement à la racine"),
    (("a/light",), "au moins 2"),
    (("a/light", "master_dark/s/light"), "réservé"),
    (("a/light", "b/notes"), "n'est pas une session"),
    (("a/light", "b"), "aucune session"),
])
def test_invalid_mosaic_structures(
    tmp_path: Path, layout: tuple[str, ...], message: str,
) -> None:
    """Racine sans panneaux, panneau unique ou nom réservé sont refusés."""
    root = _tree(tmp_path / "M31", *layout)
    with pytest.raises(AcquisitionTreeError, match=message) as error:
        AcquisitionTree.discover(root, mosaic=True)
    assert "<racine>/<panneau>/<session>/light" in str(error.value)


def test_ambiguous_dark_directories_are_refused(tmp_path: Path) -> None:
    """dark/ et Dark/ distincts au même niveau sont ambigus (systèmes sensibles à la casse)."""
    root = _tree(tmp_path / "M33", "s1/light", "dark", "Dark")
    if (root / "dark").samefile(root / "Dark"):
        pytest.skip("Système de fichiers insensible à la casse")
    with pytest.raises(AcquisitionTreeError, match="coexistent"):
        AcquisitionTree.discover(root, mosaic=False)
    with pytest.raises(AcquisitionTreeError, match="coexistent"):
        AcquisitionTree.session_dark_dir(root)


def test_sessions_of_is_the_lightprocessor_discovery(tmp_path: Path) -> None:
    """LightProcessor applique exactement la règle des conteneurs de sessions."""
    from lib.lightprocessor import LightProcessor

    root = _tree(tmp_path / "M33", "s1/light", "s2/light")
    assert LightProcessor.discover_subsessions(root) == [root / "s1", root / "s2"]
    with pytest.raises(AcquisitionTreeError):
        LightProcessor.discover_subsessions(_tree(tmp_path / "bad", "x"))


def test_flat_directories_belong_to_their_level(tmp_path: Path) -> None:
    """flat/ est admis à la racine et aux panneaux ; en session unique, il est à la session."""
    simple = _tree(tmp_path / "M33", "s1/light", "s2/light", "Flat")
    assert AcquisitionTree.discover(simple, mosaic=False).flat_dir == simple / "Flat"
    single = _tree(tmp_path / "M45", "light", "flat")
    assert AcquisitionTree.discover(single, mosaic=False).flat_dir is None
    mosaic = _tree(tmp_path / "M31", "flat", "north/n1/light", "north/Flat", "south/light",
                   "south/flat")
    tree = AcquisitionTree.discover(mosaic, mosaic=True)
    assert tree.flat_dir == mosaic / "flat"
    assert [panel.flat_dir for panel in tree.panels] == [mosaic / "north/Flat", None]


@pytest.mark.parametrize("name", ["master_flat", "flat_process", "dark_process"])
def test_level_directory_names_are_reserved_for_panels(tmp_path: Path, name: str) -> None:
    """Un panneau ne peut porter le nom d'un dossier de masters ou de journaux."""
    root = _tree(tmp_path / "M31", "a/light", f"{name}/light")
    with pytest.raises(AcquisitionTreeError, match="réservé"):
        AcquisitionTree.discover(root, mosaic=True)


def test_ambiguous_flat_directories_are_refused(tmp_path: Path) -> None:
    """flat/ et Flat/ distincts au même niveau sont ambigus."""
    root = _tree(tmp_path / "M33", "s1/light", "flat", "Flat")
    if (root / "flat").samefile(root / "Flat"):
        pytest.skip("Système de fichiers insensible à la casse")
    with pytest.raises(AcquisitionTreeError, match="coexistent"):
        AcquisitionTree.discover(root, mosaic=False)


def test_plural_calibration_directories_and_bias_levels(tmp_path: Path) -> None:
    """Darks/, Flats/ et bias/ (ou Bias/) admis à chaque niveau, jamais pris pour des sessions."""
    root = _tree(tmp_path / "Objet", "bias", "Darks", "Flats", "p1/Light", "p2/Light")
    tree = AcquisitionTree.discover(root, mosaic=False)
    assert tree.sessions == (root / "p1", root / "p2")
    assert (tree.dark_dir, tree.flat_dir, tree.bias_dir) == (
        root / "Darks", root / "Flats", root / "bias")
    mosaic = _tree(tmp_path / "M31", "Bias", "darks", "north/n1/light", "north/flats",
                   "north/n2/light", "north/bias", "north/n1/Bias", "south/light",
                   "south/Darks", "south/bias")
    tree = AcquisitionTree.discover(mosaic, mosaic=True)
    assert [panel.name for panel in tree.panels] == ["north", "south"]
    assert (tree.dark_dir, tree.bias_dir) == (mosaic / "darks", mosaic / "Bias")
    assert tree.panels[0].flat_dir == mosaic / "north/flats"
    # Panneau à session unique : ses dossiers de calibration sont ceux de la session.
    assert [panel.bias_dir for panel in tree.panels] == [mosaic / "north/bias", None]
    assert AcquisitionTree.session_dark_dir(mosaic / "south") == mosaic / "south/Darks"
    assert AcquisitionTree.session_bias_dir(mosaic / "north/n1") == mosaic / "north/n1/Bias"
    assert AcquisitionTree.session_flat_dir(mosaic / "north/n1") is None


def test_singular_and_plural_directories_are_ambiguous(tmp_path: Path) -> None:
    """dark/ et Darks/ (ou flat/ et flats/) au même niveau sont signalés ensemble."""
    root = _tree(tmp_path / "M33", "s1/light", "s1/flat", "s1/flats", "dark", "Darks")
    with pytest.raises(AcquisitionTreeError) as error:
        AcquisitionTree.discover(root, mosaic=False)
    assert any("dark/ et Darks/ coexistent" in problem for problem in error.value.problems)
    with pytest.raises(AcquisitionTreeError, match="flat/ et flats/ coexistent"):
        AcquisitionTree.session_flat_dir(root / "s1")


def test_plural_light_directories_are_sessions(tmp_path: Path) -> None:
    """lights/ et Lights/ désignent une session, unique ou parmi d'autres."""
    single = _tree(tmp_path / "M27", "Lights", "Darks")
    assert AcquisitionTree.discover(single, mosaic=False).sessions == (single,)
    root = _tree(tmp_path / "M33", "s1/lights", "s2/Lights", "s3/light")
    assert AcquisitionTree.discover(root, mosaic=False).sessions == (
        root / "s1", root / "s2", root / "s3")


@pytest.mark.parametrize("layout", [("light", "Lights"), ("s1/light", "s1/lights")])
def test_coexisting_light_directories_are_refused(
    tmp_path: Path, layout: tuple[str, ...],
) -> None:
    """Deux dossiers de lights au même niveau sont ambigus : aucun n'est ignoré."""
    root = _tree(tmp_path / "M33", *layout)
    with pytest.raises(AcquisitionTreeError, match="coexistent"):
        AcquisitionTree.discover(root, mosaic=False)


def test_restricted_tree_keeps_level_directories(tmp_path: Path) -> None:
    """Un sous-ensemble de sessions garde les dossiers de calibration de ses niveaux."""
    root = _tree(tmp_path / "M31", "A/a1/light", "A/a2/light", "B/b1/light", "A/flat", "dark")
    tree = AcquisitionTree.discover(root, mosaic=True)
    subset = tree.restricted([root / "A/a2"])
    assert [(panel.name, panel.sessions) for panel in subset.panels] == [("A", (root / "A/a2",))]
    assert subset.panels[0].flat_dir == root / "A/flat"
    assert subset.dark_dir == root / "dark"
