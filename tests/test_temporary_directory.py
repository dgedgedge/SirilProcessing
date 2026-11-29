"""Les fichiers temporaires des tests restent dans le répertoire tmp du projet."""
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

EXPECTED = Path(__file__).resolve().parents[1] / 'tmp' / 'pytest'


def test_tmp_path_stays_in_project(tmp_path: Path, request: pytest.FixtureRequest) -> None:
    """``tmp_path`` est visible du Siril Flatpak, sauf ``--basetemp`` explicite."""
    if request.config.getoption('basetemp'):
        pytest.skip('--basetemp demandé explicitement')
    assert tmp_path.resolve().is_relative_to(EXPECTED)


def test_tempfile_and_children_stay_in_project() -> None:
    """``tempfile`` suit la règle dans ce processus et dans ses enfants."""
    assert Path(tempfile.gettempdir()).resolve() == EXPECTED
    child = subprocess.run(
        [sys.executable, '-c', 'import tempfile; print(tempfile.gettempdir())'],
        capture_output=True, text=True, check=True, timeout=60,
    )
    assert Path(child.stdout.strip()).resolve() == EXPECTED
