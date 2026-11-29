"""Recadrage du stack à la zone couverte par toutes les poses alignées."""

from collections.abc import Callable
import json
from pathlib import Path

from astropy.io import fits
import numpy as np
import pytest

from lib.siril import SirilSequence
from lib.stack_coverage import (
    INTERPOLATION_MARGIN_PIXELS, MAX_BORDER_BAND_PIXELS, StackCoverageCropper,
)

MARGIN = INTERPOLATION_MARGIN_PIXELS


@pytest.fixture
def write_frames(tmp_path: Path) -> Callable[[list[np.ndarray]], Path]:
    """Écrit des poses alignées r_light_NNN.fits et leur séquence incluse."""

    def create(frames: list[np.ndarray]) -> Path:
        paths = []
        for number, data in enumerate(frames, start=1):
            path = tmp_path / f'r_light_{number:03d}.fits'
            fits.writeto(path, data.astype(np.float32))
            paths.append(path)
        sequence = SirilSequence.from_files(tmp_path / 'r_light_.seq', 'r_light_', paths)
        return sequence.write()

    return create


def rgb(height: int = 60, width: int = 80, value: float = .5) -> np.ndarray:
    """Pose RGB uniforme, sans bord vide."""
    return np.full((3, height, width), value, dtype=np.float32)


def write_stack(path: Path, data: np.ndarray, **cards: float) -> Path:
    """Écrit un stack avec des mots-clés WCS facultatifs."""
    fits.writeto(path, data, fits.Header(cards))
    return path


def test_union_of_distortion_borders_is_cropped_with_margin(
    tmp_path: Path, write_frames: Callable[[list[np.ndarray]], Path],
) -> None:
    """Cas M33 : colonnes vides, ligne vide et ligne partiellement couverte."""
    first, second, third = rgb(), rgb(), rgb()
    first[:, :, :2] = 0           # deux colonnes vides au début
    second[:, -1, :] = 0          # dernière ligne vide
    third[:, 0, 10:30] = 0        # ligne 0 vide sur une partie seulement
    third[:, 30, 40] = 0          # trou intérieur isolé : pas un bord
    sequence = write_frames([first, second, third])
    stack = np.arange(3*60*80, dtype=np.float32).reshape(3, 60, 80)
    path = write_stack(tmp_path / 'stack.fits', stack, CRPIX1=40., CRPIX2=30.)

    report = StackCoverageCropper().post_process(sequence, path)

    assert report['status'] == 'cropped'
    assert report['empty_border_depth'] == dict(first_row=1, last_row=1,
                                                first_column=2, last_column=0)
    assert report['removed_pixels'] == dict(first_row=1+MARGIN, last_row=1+MARGIN,
                                            first_column=2+MARGIN, last_column=0)
    with fits.open(path) as hdul:
        np.testing.assert_array_equal(
            hdul[0].data, stack[:, 1+MARGIN:60-1-MARGIN, 2+MARGIN:])
        assert hdul[0].header['CRPIX1'] == 40. - (2+MARGIN)
        assert hdul[0].header['CRPIX2'] == 30. - (1+MARGIN)
    assert report['output_shape'] == [60 - 2*(1+MARGIN), 80 - (2+MARGIN)]
    assert not list(tmp_path.glob('*.tmp'))


def test_full_coverage_leaves_stack_untouched(
    tmp_path: Path, write_frames: Callable[[list[np.ndarray]], Path],
) -> None:
    """Sans bord vide, le stack n'est pas réécrit ; un trou intérieur est ignoré."""
    frame = rgb()
    frame[:, 20:22, 30:33] = 0
    sequence = write_frames([rgb(), frame])
    path = write_stack(tmp_path / 'stack.fits', rgb())
    before = path.read_bytes()

    report = StackCoverageCropper().post_process(sequence, path)

    assert report['status'] == 'unchanged'
    assert report['removed_pixels'] == dict.fromkeys(report['removed_pixels'], 0)
    assert path.read_bytes() == before


def test_corner_wedges_are_excluded_without_cropping_whole_band(
    tmp_path: Path, write_frames: Callable[[list[np.ndarray]], Path],
) -> None:
    """Un coin vide en biseau est exclu ; aucun pixel vide ne reste dans la découpe."""
    frame = rgb(80, 100)
    rows, columns = np.indices((80, 100))
    frame[:, rows + columns < 12] = 0        # biseau du coin (0, 0)
    frame[:, :, -1] = 0                      # dernière colonne vide
    sequence = write_frames([frame, rgb(80, 100)])
    path = write_stack(tmp_path / 'stack.fits', rgb(80, 100))

    report = StackCoverageCropper().post_process(sequence, path)

    removed = report['removed_pixels']
    kept = frame[:, removed['first_row']:80-removed['last_row'],
                 removed['first_column']:100-removed['last_column']]
    assert (kept != 0).all()
    assert max(removed.values()) <= 12 + MARGIN
    assert removed['last_column'] == 1 + MARGIN


def test_thin_strip_along_a_corner_is_removed_by_the_lateral_side(
    tmp_path: Path, write_frames: Callable[[list[np.ndarray]], Path],
) -> None:
    """Cas M33 : une colonne vide sur toute la bande haute ne vide pas le haut."""
    size = 2 * MAX_BORDER_BAND_PIXELS + 40
    frame = np.ones((size, size), dtype=np.float32)
    frame[:MAX_BORDER_BAND_PIXELS + 10, -1] = 0   # colonne vide près du coin
    frame[0, :] = 0                                # première ligne vide
    sequence = write_frames([frame])
    path = write_stack(tmp_path / 'stack.fits', np.ones((size, size), dtype=np.float32))

    report = StackCoverageCropper().post_process(sequence, path)

    assert report['empty_border_depth'] == dict(first_row=1, last_row=0,
                                                first_column=0, last_column=1)
    assert fits.getdata(path).shape == (size - 1 - MARGIN, size - 1 - MARGIN)


def test_monochrome_frames_are_supported(
    tmp_path: Path, write_frames: Callable[[list[np.ndarray]], Path],
) -> None:
    """Une image 2D et un NaN de bord sont traités comme des pixels sans donnée."""
    frame = np.ones((40, 40), dtype=np.float32)
    frame[-3:, :] = np.nan
    sequence = write_frames([frame])
    path = write_stack(tmp_path / 'stack.fits', np.ones((40, 40), dtype=np.float32))

    report = StackCoverageCropper().post_process(sequence, path)

    assert report['removed_pixels']['last_row'] == 3 + MARGIN
    assert fits.getdata(path).shape == (40 - 3 - MARGIN, 40)


def test_excluded_and_duplicated_entries_are_read_once(
    tmp_path: Path, write_frames: Callable[[list[np.ndarray]], Path],
) -> None:
    """Une pose exclue ne réduit pas le stack ; un doublon pondéré compte une fois."""
    rejected = rgb()
    rejected[:, :, :10] = 0
    sequence_path = write_frames([rgb(), rejected])
    sequence = SirilSequence.read(sequence_path)
    sequence.images[1].included = False
    sequence.duplicate(sequence.images[0])
    sequence.write()
    path = write_stack(tmp_path / 'stack.fits', rgb())

    report = StackCoverageCropper().post_process(sequence_path, path)

    assert report['status'] == 'unchanged'
    assert report['frame_count'] == 1


@pytest.mark.parametrize('case', ['stack_shape', 'frame_shape', 'empty_frame', 'no_frames'])
def test_inconsistent_inputs_raise_and_preserve_stack(
    tmp_path: Path, write_frames: Callable[[list[np.ndarray]], Path], case: str,
) -> None:
    """Les incohérences sont des erreurs explicites ; le stack reste intact."""
    frames = {
        'stack_shape': [rgb()],
        'frame_shape': [rgb(), rgb(61, 80)],
        'empty_frame': [rgb(), np.zeros((3, 60, 80))],
        'no_frames': [rgb()],
    }[case]
    sequence_path = write_frames(frames)
    if case == 'no_frames':
        sequence = SirilSequence.read(sequence_path)
        sequence.images[0].included = False
        sequence.write()
    path = write_stack(tmp_path / 'stack.fits', rgb(50, 80) if case == 'stack_shape' else rgb())
    before = path.read_bytes()

    with pytest.raises(ValueError):
        StackCoverageCropper().post_process(sequence_path, path)

    assert path.read_bytes() == before


def test_empty_border_deeper_than_band_is_rejected(
    write_frames: Callable[[list[np.ndarray]], Path], tmp_path: Path,
) -> None:
    """Une zone vide atteignant la bande explorée n'est pas recadrée à l'aveugle."""
    size = 4 * MAX_BORDER_BAND_PIXELS + 8
    frame = np.ones((size, size), dtype=np.float32)
    frame[:, :MAX_BORDER_BAND_PIXELS] = 0
    sequence = write_frames([frame])
    path = write_stack(tmp_path / 'stack.fits', np.ones((size, size), dtype=np.float32))

    with pytest.raises(ValueError, match='bande explorée'):
        StackCoverageCropper().post_process(sequence, path)


def test_run_stack_crops_before_final_astrometry(
    tmp_path: Path, simulated_registered_sequence: Callable[..., None],
) -> None:
    """Le stack publié et la résolution finale portent sur l'image recadrée."""
    from lib.drizzle import run_stack

    files = []
    for index in range(3):
        source = tmp_path / f'input-{index}.fits'
        data = np.ones((40, 40), dtype=np.float32)
        if index == 1:
            data[:, :2] = 0
        fits.writeto(source, data, fits.Header({'DATE-OBS': f'2026-09-15T00:00:0{index}'}))
        files.append(source)
        (tmp_path / f'light_{index + 1:03d}.fits').symlink_to(source)
    (tmp_path / 'light_.seq').write_text(
        "S 'light_' 1 3 3 3 0 6 0 0 0\n"
        + ''.join(f'I {index + 1} 1\n' for index in range(3))
        + ''.join('R0 2 2 .9 1 0 30 H 1 0 0 0 1 0 0 0 1\n' for _ in range(3)))
    solved_shapes = []

    class FakeSiril:
        """Simule l'alignement, l'empilement et la résolution astrométrique finale."""

        def run_commands(self, script, directory, name=None):
            """Écrit un stack non recadré puis observe l'image soumise à la résolution."""
            directory = Path(directory)
            if name == '04_applyreg':
                simulated_registered_sequence(directory, 'light_', 'r_light_')
            if name == '04_stacking':
                fits.writeto(tmp_path / 'final.fits', np.ones((40, 40), dtype=np.float32))
            if name == '06_final_astrometry':
                solved_shapes.append(fits.getdata(tmp_path / 'final.fits').shape)
            return True

    assert run_stack(
        FakeSiril(), files, {'drizzle': 'off', 'robust_realign': False,
                            'stellar_profile_filter': False,
                            'enable_stack_platesolve': False},
        tmp_path, tmp_path, 'light_', tmp_path / 'final', 'requires 1.2',
        'stack r_light_ rej 3 3 -out=final', 'min')
    report = json.loads((tmp_path / 'final.drizzle.json').read_text())
    assert report['coverage_crop']['status'] == 'cropped'
    assert report['coverage_crop']['removed_pixels']['first_column'] == 2 + MARGIN
    assert fits.getdata(tmp_path / 'final.fits').shape == (40, 40 - 2 - MARGIN)
    assert solved_shapes == [(40, 40 - 2 - MARGIN)]


def test_run_stack_keeps_unreadable_stack_and_reports_failure(
    tmp_path: Path, simulated_registered_sequence: Callable[..., None],
) -> None:
    """Un recadrage impossible est signalé sans faire échouer l'empilement."""
    from lib.drizzle import run_stack

    files = []
    for index in range(2):
        source = tmp_path / f'input-{index}.fits'
        fits.writeto(source, np.ones((20, 20), dtype=np.float32))
        files.append(source)
        (tmp_path / f'light_{index + 1:03d}.fits').symlink_to(source)
    (tmp_path / 'light_.seq').write_text(
        "S 'light_' 1 2 2 3 0 6 0 0 0\nI 1 1\nI 2 1\n"
        + 'R0 2 2 .9 1 0 30 H 1 0 0 0 1 0 0 0 1\n' * 2)

    class FakeSiril:
        """Produit un stack de géométrie incompatible avec les poses."""

        def run_commands(self, script, directory, name=None):
            """Écrit un stack 10x10 pour des poses 20x20."""
            if name == '04_applyreg':
                simulated_registered_sequence(directory, 'light_', 'r_light_')
            if name == '04_stacking':
                fits.writeto(tmp_path / 'final.fits', np.ones((10, 10), dtype=np.float32))
            return True

    assert run_stack(
        FakeSiril(), files, {'drizzle': 'off', 'robust_realign': False,
                            'stellar_profile_filter': False,
                            'enable_stack_platesolve': False},
        tmp_path, tmp_path, 'light_', tmp_path / 'final', 'requires 1.2',
        'stack r_light_ rej 3 3 -out=final', 'min')
    report = json.loads((tmp_path / 'final.drizzle.json').read_text())
    assert report['coverage_crop']['status'] == 'failed'
    assert 'géométries différentes' in report['coverage_crop']['error']
    assert fits.getdata(tmp_path / 'final.fits').shape == (10, 10)


def test_crop_preserves_extensions_and_removes_temporary_on_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Les extensions survivent à la découpe ; un échec laisse le stack intact."""
    path = tmp_path / 'stack.fits'
    profile = np.arange(16, dtype=np.uint8)
    fits.HDUList([fits.PrimaryHDU(rgb()), fits.ImageHDU(profile, name='ICCProfile')]).writeto(path)
    removed = dict(first_row=1, last_row=2, first_column=3, last_column=4)
    before = path.read_bytes()

    with monkeypatch.context() as patch:
        def fail(source: Path, target: Path) -> None:
            """Simule un remplacement impossible."""
            raise OSError('disque plein')
        patch.setattr('lib.stack_coverage.os.replace', fail)
        with pytest.raises(OSError, match='disque plein'):
            StackCoverageCropper.crop_fits(path, removed)
    assert path.read_bytes() == before
    assert [p.name for p in tmp_path.iterdir()] == ['stack.fits']

    assert StackCoverageCropper.crop_fits(path, removed) == (57, 73)
    with fits.open(path) as hdul:
        assert hdul[0].data.shape == (3, 57, 73)
        np.testing.assert_array_equal(hdul['ICCPROFILE'].data, profile)
