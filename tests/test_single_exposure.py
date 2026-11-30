"""Pose unique après sélection : publication sans séquence, source inchangée."""

from collections.abc import Callable
import json
from pathlib import Path

from astropy.io import fits
import numpy as np
import pytest

from lib.drizzle import run_stack
from lib.siril import RegistrationData, SirilSequence
from lib.siril_api import SirilCommand
from lib.single_exposure import SingleExposureProcessor
from lib.stacking_annotation import StackingAnnotation


@pytest.mark.parametrize('cfa', [False, True])
@pytest.mark.parametrize('drizzle_mode', ['off', 'force'])
def test_one_survivor_bypasses_sequence_processing(
    tmp_path: Path, cfa: bool, drizzle_mode: str,
) -> None:
    """Reproduit M101 : deux entrées, une seule alignée, sans séquence dématricée."""
    files = []
    for number in (1, 2):
        path = tmp_path / f'source_{number}.fits'
        header = fits.Header({'CCD-TEMP': -99 if number == 1 else -15,
                              'GAIN': 999 if number == 1 else 0, 'OFFSET': 20})
        if cfa:
            header['BAYERPAT'] = 'RGGB'
        fits.writeto(path, np.full((64, 64), number / 10, dtype='f4'), header)
        files.append(path)
        (tmp_path / f'light_{number:03d}.fits').symlink_to(path)
    initial = SirilSequence.from_files(
        tmp_path / 'light_.seq', 'light_', sorted(tmp_path.glob('light_*.fits')),
    )
    for image in initial.images:
        image.registrations['R0'] = RegistrationData(2., 2., .9, 1., 0., 30, np.eye(3))
    initial.images[0].included = False
    initial.header[6] = '1'
    initial.write()
    originals = [path.read_bytes() for path in files]
    calls = []

    class FakeSiril:
        """Refuse toute étape de séquence après l'alignement initial."""

        def run_commands(
            self, operations: list[SirilCommand], directory: Path, name: str,
        ) -> bool:
            """Autorise seulement le dématriçage individuel et la résolution finale."""
            calls.append(name)
            assert name in ('01_registration', 'single_exposure', '06_final_astrometry')
            if name == 'single_exposure':
                assert operations[1].name == 'calibrate_single'
                pixels = fits.getdata(Path(directory) / 'input.fits')
                np.testing.assert_array_equal(pixels, fits.getdata(files[1]))
                fits.writeto(Path(directory) / 'rgb_input.fits', np.stack([pixels] * 3))
            if name == '06_final_astrometry':
                return False  # La pose publiée reste disponible sans solution céleste.
            return True

    stats = {}
    settings = {'drizzle': drizzle_mode, 'stellar_profile_filter': False,
                'fwhm_weighted': True, 'roundness_weighted': True}
    assert run_stack(
        FakeSiril(), files, settings, tmp_path, tmp_path, 'light_', tmp_path / 'final',
        [], 'stack r_light_ mean none -out=final', 'min', stack_report=stats,
    )
    assert calls == (['01_registration', 'single_exposure', '06_final_astrometry']
                     if cfa else ['01_registration', '06_final_astrometry'])
    final = tmp_path / 'final.fits'
    expected = fits.getdata(files[1])
    np.testing.assert_array_equal(fits.getdata(final), np.stack([expected] * 3) if cfa else expected)
    assert [path.read_bytes() for path in files] == originals
    report = json.loads(final.with_suffix('.drizzle.json').read_text())
    assert report['status'] == 'completed' and report['stacking_skipped'] is True
    assert report['initial_astrometry']['status'] == 'skipped'
    assert report['final_astrometry']['status'] == 'failed'
    assert report['analysis']['enabled'] is False
    assert report['stages']['capability_executed'] is False
    assert report['acquisition']['CCD-TEMP'] == {'min': -15., 'max': -15., 'count': 1}
    assert report['acquisition']['GAIN']['max'] == 0
    assert report['final_selection'] == dict(
        independent_retained=1, effective_stack_entries=1, sources=[str(files[1])],
    )
    assert stats['weighted_extra_entries'] == 0
    assert stats['kept_effective_for_stack'] == stats['kept_unique_for_stack'] == 1
    assert StackingAnnotation.describe(final)['lines'] == [
        'Image unique, sans empilement (retenue/total) : 1/2 | '
        'Température : -15 °C | Gain : 0 | Offset : 20',
    ]
    assert not list((tmp_path / '05_stacking').glob('debayer_*.seq'))


@pytest.mark.parametrize('failure', ['false', 'invalid_rgb'])
def test_failed_demosaic_preserves_source_and_previous_output(
    tmp_path: Path, failure: str,
) -> None:
    """Une sortie invalide ne remplace ni la source ni un ancien produit valide."""
    source, destination = tmp_path / 'source.fits', tmp_path / 'final.fits'
    fits.writeto(source, np.ones((32, 32), dtype='f4'), fits.Header({'BAYERPAT': 'RGGB'}))
    destination.write_bytes(b'previous valid product')
    originals = source.read_bytes(), destination.read_bytes()

    class FakeSiril:
        """Simule un échec explicite ou un résultat encore monochrome."""

        def run_commands(
            self, operations: list[SirilCommand], directory: Path, name: str,
        ) -> bool:
            """Produit volontairement une sortie incompatible avec le contrat RGB."""
            if failure == 'false':
                return False
            fits.writeto(Path(directory) / 'rgb_input.fits', np.ones((32, 32)))
            return True

    with pytest.raises((ValueError, RuntimeError)):
        SingleExposureProcessor(FakeSiril()).post_process(source, destination)
    assert (source.read_bytes(), destination.read_bytes()) == originals


@pytest.mark.parametrize('stage', ['04_debayer_registration', '04_realign'])
def test_late_single_survivor_uses_original_calibrated_pixels(
    tmp_path: Path, stage: str, simulated_registered_sequence: Callable[..., None],
) -> None:
    """Une exclusion tardive ne déclenche pas de nouvel alignement d'une image seule."""
    files = []
    for number in (1, 2):
        source = tmp_path / f'source_{number}.fits'
        header = fits.Header({'BAYERPAT': 'RGGB'}) if stage == '04_debayer_registration' else fits.Header()
        fits.writeto(source, np.full((32, 32), number / 10, dtype='f4'), header)
        files.append(source)
        (tmp_path / f'light_{number:03d}.fits').symlink_to(source)
    seq = SirilSequence.from_files(tmp_path / 'light_.seq', 'light_', tmp_path.glob('light_*.fits'))
    for image in seq.images:
        image.registrations['R0'] = RegistrationData(2., 2., .9, 1., 0., 30, np.eye(3))
    seq.write()
    calls = []

    class FakeSiril:
        """Ne conserve qu'une pose au réalignement demandé."""

        def run_commands(
            self, operations: list[SirilCommand], directory: Path, name: str,
        ) -> bool:
            """Crée les métadonnées d'alignement, puis exclut la première pose."""
            calls.append(name)
            assert name not in ('04_applyreg', '04_stacking', '04_astrometry')
            if name == stage:
                prefix = 'debayer_light_' if stage == '04_debayer_registration' else 'r_light_'
                simulated_registered_sequence(directory, 'light_', prefix)
                aligned = SirilSequence.read(Path(directory) / f'{prefix}.seq')
                aligned.images[0].included = False
                aligned.write()
            elif name == 'single_exposure':
                pixels = fits.getdata(Path(directory) / 'input.fits')
                fits.writeto(Path(directory) / 'rgb_input.fits', np.stack([pixels] * 3))
            elif name == '06_final_astrometry':
                return False
            return True

    assert run_stack(
        FakeSiril(), files, dict(drizzle='off', stellar_profile_filter=False),
        tmp_path, tmp_path, 'light_', tmp_path / 'final', [],
        'stack r_light_ mean none -out=final', 'min',
    )
    assert stage in calls
    expected = fits.getdata(files[1])
    if stage == '04_debayer_registration':
        expected = np.stack([expected] * 3)
    np.testing.assert_array_equal(fits.getdata(tmp_path / 'final.fits'), expected)
