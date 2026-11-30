"""Astrométrie complète ou repli global, sans mutation des sources sélectionnées."""

import argparse
from collections.abc import Callable
import json
from pathlib import Path

from astropy.io import fits
import numpy as np
import pytest

from lib.siril import RegistrationData, SirilSequence
from lib.siril_api import SirilCommand
from lib.stack_astrometry import StackAstrometryProcessor


def write_wcs(path: Path) -> None:
    """Ajoute un WCS TAN-SIP valide à une image synthétique, sans changer ses pixels."""
    with fits.open(path, mode='update') as hdul:
        hdul[0].header.update({
            'CTYPE1': 'RA---TAN-SIP', 'CTYPE2': 'DEC--TAN-SIP',
            'CRPIX1': 32., 'CRPIX2': 32., 'CRVAL1': 210., 'CRVAL2': 54.,
            'CD1_1': -.0003, 'CD1_2': 0., 'CD2_1': 0., 'CD2_2': .0003,
            'A_ORDER': 3, 'B_ORDER': 3, 'A_2_0': 1e-7, 'B_0_2': -1e-7,
        })


@pytest.fixture
def selected_sequence(tmp_path: Path) -> SirilSequence:
    """Trois poses non contiguës, dont une rejetée ; la meilleure est la dernière."""
    paths = []
    for number in (2, 7, 11):
        source = tmp_path / f'source_{number}.fits'
        fits.writeto(source, np.full((64, 64), number, dtype='f4'))
        path = tmp_path / f'light_{number:03d}.fits'
        path.symlink_to(source)
        paths.append(path)
    sequence = SirilSequence.from_files(tmp_path / 'light_.seq', 'light_', paths)
    for image, fwhm in zip(sequence.images, (3., 2., 1.)):
        image.registrations['R0'] = RegistrationData(
            fwhm, fwhm, .9, 1., 0., 30, np.eye(3),
        )
    sequence.images[1].included = False
    sequence.write()
    return sequence


class FakeSiril:
    """Simule les effets Siril, notamment une séquence partiellement écrite."""

    def __init__(self, mode: str) -> None:
        """Choisit succès, échec total, partiel ou erreur de géométrie."""
        self.mode = mode
        self.names: list[str] = []

    def run_commands(
        self, operations: list[SirilCommand], directory: Path, name: str,
    ) -> bool:
        """N'opère que sur les deux poses sélectionnées et leurs copies physiques."""
        self.names.append(name)
        sequence = SirilSequence.read(Path(directory) / 'light_.seq')
        assert [image.number for image in sequence.images] == [2, 11]
        assert all(image.included for image in sequence.images)
        assert all(not image.filename.is_symlink() for image in sequence.images)
        if name == '04_astrometry':
            assert operations[1].name == 'setref'
            assert operations[1].arguments == ('light_', '2')  # Position, pas numéro 11.
            assert '-order=3' in operations[2].arguments
            for image in sequence.images:
                write_wcs(image.filename)
                # Inversion commune du repère céleste : la géométrie relative
                # reste valide et doit être acceptée.
                image.registration().homography = np.diag([1., -1., 1.])
            if self.mode in ('partial', 'exception', 'false', 'reference_excluded'):
                sequence.images[0].included = False
            if self.mode == 'geometry':
                sequence.images[0].registration().homography[0, 0] = 10
            if self.mode == 'missing_sip':
                for image in sequence.images:
                    with fits.open(image.filename, mode='update') as hdul:
                        for key in ('A_ORDER', 'B_ORDER', 'A_2_0', 'B_0_2'):
                            del hdul[0].header[key]
                        hdul[0].header['CTYPE1'] = 'RA---TAN'
                        hdul[0].header['CTYPE2'] = 'DEC--TAN'
            if self.mode != 'missing_distortion':
                sequence._lines.append('D0 4')
            sequence.write()
            if self.mode == 'exception':
                raise RuntimeError('Échec de la finalisation')
            return self.mode != 'false'
        assert name == '04_astrometry_fallback'
        assert not any(line.startswith('D0') for line in sequence.to_lines())
        assert not any(op.name == 'seqplatesolve' for op in operations)
        for image in sequence.images:
            assert 'CTYPE1' not in fits.getheader(image.filename)
            image.registration().homography[0, 2] = image.number
        if self.mode == 'reference_excluded':
            sequence.images[1].included = False
        sequence.write()
        return self.mode != 'fallback_failure'


@pytest.mark.parametrize('mode', [
    'partial', 'exception', 'false', 'geometry', 'missing_sip', 'missing_distortion',
])
def test_global_fallback_restores_every_selected_pose(
    selected_sequence: SirilSequence, mode: str,
) -> None:
    """Reprendre les deux poses, sans WCS partiel ni réintroduction de la pose 7."""
    path = selected_sequence.path
    originals = {image.filename.resolve(): image.filename.read_bytes()
                 for image in selected_sequence.images}
    fake = FakeSiril(mode)
    result = StackAstrometryProcessor(fake).post_process(
        path, path.parent / 'initial_astrometry.json', argparse.Namespace(),
    )
    assert result['status'] == 'failed'
    assert result['fallback'] == 'star_registration'
    assert result['fallback_status'] == 'completed'
    assert result['reference_number'] == 11
    assert fake.names == ['04_astrometry', '04_astrometry_fallback']
    actual = SirilSequence.read(path)
    assert [image.number for image in actual.images] == [2, 11]
    assert all(image.included for image in actual.images)
    assert actual.header[6] == '1'
    np.testing.assert_allclose(actual.images[1].registration().homography, np.eye(3))
    assert actual.images[0].registration().homography[0, 2] == -9
    assert not any(line.startswith('D0') for line in actual.to_lines())
    assert {source: source.read_bytes() for source in originals} == originals


def test_complete_astrometry_preserves_nonlinear_registration(
    selected_sequence: SirilSequence,
) -> None:
    """Ne pas remplacer une astrométrie complète par un nouvel alignement affine."""
    fake = FakeSiril('success')
    path = selected_sequence.path
    result = StackAstrometryProcessor(fake).post_process(
        path, path.parent / 'initial_astrometry.json', argparse.Namespace(),
    )
    assert result['status'] == 'completed' and result['fallback'] is None
    assert fake.names == ['04_astrometry']
    actual = SirilSequence.read(path)
    assert 'D0 4' in actual.to_lines()
    assert actual.images[0].registration().homography[1, 1] == -1
    assert fits.getheader(actual.images[0].filename)['A_ORDER'] == 3


def test_fallback_without_reference_is_an_audited_failure(
    selected_sequence: SirilSequence,
) -> None:
    """Une référence exclue par le repli donne une erreur explicite et un audit."""
    path = selected_sequence.path
    original = path.read_bytes()
    audit = path.parent / 'initial_astrometry.json'
    with pytest.raises(ValueError, match='référence de qualité'):
        StackAstrometryProcessor(FakeSiril('reference_excluded')).post_process(
            path, audit, argparse.Namespace(),
        )
    report = json.loads(audit.read_text())
    assert report['status'] == 'failed' and 'référence de qualité' in report['error']
    assert path.read_bytes() == original


def test_fallback_error_is_fatal_and_does_not_publish_partial_sequence(
    selected_sequence: SirilSequence, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Un repli en échec ne devient pas un stack apparemment réussi."""
    path = selected_sequence.path
    original = path.read_bytes()
    fake = FakeSiril('exception')
    execute = fake.run_commands

    def fail_fallback(operations: list[SirilCommand], directory: Path, name: str) -> bool:
        """Échoue uniquement pendant la seconde tentative stellaire."""
        if name == '04_astrometry_fallback':
            return False
        return execute(operations, directory, name)

    monkeypatch.setattr(fake, 'run_commands', fail_fallback)
    with pytest.raises(RuntimeError, match='04_astrometry_fallback'):
        StackAstrometryProcessor(fake).post_process(
            path, path.parent / 'initial_astrometry.json', argparse.Namespace(),
        )
    assert path.read_bytes() == original
    assert json.loads((path.parent / 'initial_astrometry.json').read_text())['status'] == 'failed'


@pytest.mark.parametrize('mode', ['success', 'exception', 'invalid_wcs'])
def test_final_resolution_preserves_stack_on_failure(tmp_path: Path, mode: str) -> None:
    """La résolution finale ne retourne pas les pixels et ne perd pas le stack."""
    source = tmp_path / 'final.fits'
    pixels = np.arange(64 * 64, dtype='f4').reshape(64, 64)
    fits.writeto(source, pixels)
    original = source.read_bytes()

    class FinalSiril:
        """Écrit seulement le candidat demandé, ou simule un échec du solveur."""

        def run_commands(
            self, operations: list[SirilCommand], directory: Path, name: str,
        ) -> bool:
            """Vérifie -noflip et crée une sortie indépendante du stack."""
            assert name == '06_final_astrometry'
            assert operations[2].arguments == ('-force', '-noflip')
            if mode == 'exception':
                raise RuntimeError('Pas de solution')
            fits.writeto(Path(directory) / 'solved.fits', pixels)
            if mode == 'success':
                write_wcs(Path(directory) / 'solved.fits')
            return True

    result = StackAstrometryProcessor(FinalSiril()).post_process(
        source, tmp_path / 'final_astrometry.json',
    )
    assert result['status'] == ('completed' if mode == 'success' else 'failed')
    np.testing.assert_array_equal(fits.getdata(source), pixels)
    if mode != 'success':
        assert source.read_bytes() == original


def test_astrometry_option_priority(tmp_path: Path) -> None:
    """La CLI permet le choix dans les deux sens sans sauvegarde implicite."""
    from lib.config import Config
    from lib.light_stacking import SessionStackingProcessor

    config = Config(tmp_path / 'settings.json')
    parser = argparse.ArgumentParser()
    config.register(SessionStackingProcessor, parser)
    assert config.parse_args(parser, []).enable_stack_platesolve is True
    assert config.parse_args(parser, ['--no-stack-platesolve']).enable_stack_platesolve is False
    config.set('enable_stack_platesolve', False)
    parser = argparse.ArgumentParser()
    config.register(SessionStackingProcessor, parser)
    assert config.parse_args(parser, []).enable_stack_platesolve is False
    assert config.parse_args(parser, ['--stack-platesolve']).enable_stack_platesolve is True


@pytest.mark.parametrize('mode', ['success', 'partial'])
@pytest.mark.parametrize('drizzle_mode', ['force', 'off'])
def test_pipeline_preserves_astrometry_outcome_through_final_stack(
    selected_sequence: SirilSequence, mode: str, drizzle_mode: str,
    simulated_registered_sequence: Callable[..., None],
) -> None:
    """L'ordre et les statuts sont conservés avec Drizzle ou interpolation standard."""
    from lib.drizzle import run_stack
    from lib.stacking_annotation import StackingAnnotation

    root = selected_sequence.path.parent
    final = root / 'final.fits'
    files = [image.filename.resolve() for image in selected_sequence.images]

    class PipelineSiril(FakeSiril):
        """Simule l'orchestration tout en exécutant le vrai moteur de repli Python."""

        def run_commands(
            self, operations: list[SirilCommand], directory: Path, name: str,
        ) -> bool:
            """Produit les sorties Siril aux frontières des étapes testées."""
            if name in ('04_astrometry', '04_astrometry_fallback'):
                return super().run_commands(operations, directory, name)
            self.names.append(name)
            if name == '04_applyreg':
                simulated_registered_sequence(directory, 'light_', 'r_light_')
            elif name == '04_stacking':
                fits.writeto(final, np.full((64, 64), .3, dtype='f4'))
            elif name == '06_final_astrometry':
                fits.writeto(Path(directory) / 'solved.fits', fits.getdata(final))
                write_wcs(Path(directory) / 'solved.fits')
            return True

    service = PipelineSiril(mode)
    assert run_stack(
        service, files, dict(enable_stack_platesolve=True, drizzle=drizzle_mode,
                             robust_realign=False, stellar_profile_filter=False),
        root, root, 'light_', root / 'final', [],
        'stack r_light_ mean none -out=final', 'min',
    )
    report = json.loads(final.with_suffix('.drizzle.json').read_text())
    assert report['initial_astrometry']['selected_count'] == 2
    expected_status = 'completed' if mode == 'success' else 'failed'
    assert report['initial_astrometry']['status'] == expected_status
    assert report['final_astrometry']['status'] == 'completed'
    assert report['final_selection']['independent_retained'] == 2
    assert service.names.index('04_astrometry') < service.names.index('04_applyreg')
    assert service.names.index('04_stacking') < service.names.index('06_final_astrometry')
    warning = 'Résolution astrométrique initiale : échec — alignement par étoiles'
    assert (warning in StackingAnnotation.describe(final)['lines']) == (mode == 'partial')


def test_nonconvergent_wcs_is_a_validation_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Une inversion SIP divergente est récupérable par le repli global."""
    from astropy.wcs import NoConvergence

    source = tmp_path / 'image.fits'
    fits.writeto(source, np.ones((64, 64), dtype='f4'))

    class DivergentWCS:
        """Simule la classe d'erreur spécifique d'Astropy, hors ValueError."""

        has_celestial = True

        def __init__(self, header: fits.Header, naxis: int) -> None:
            """Accepte les mêmes paramètres que le constructeur WCS testé."""

        def all_pix2world(self, pixels: list[list[float]], origin: int) -> np.ndarray:
            """Fournit une projection finie dont l'inverse ne converge pas."""
            return np.array([[210., 54.]])

        def all_world2pix(self, world: np.ndarray, origin: int) -> np.ndarray:
            """Déclenche l'erreur spécifique à la convergence SIP."""
            raise NoConvergence('SIP divergent')

    monkeypatch.setattr('lib.stack_astrometry.WCS', DivergentWCS)
    with pytest.raises(ValueError, match='WCS non inversible'):
        StackAstrometryProcessor._check_wcs(source)
