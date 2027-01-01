"""Vérité terrain synthétique pour masques, bruit et perte de signal diffus."""

import argparse
from copy import deepcopy
import json
from pathlib import Path

import numpy as np
import pytest
from astropy.io import fits
from scipy.ndimage import gaussian_filter

from lib.restoration_quality import QualityReference, RestorationQuality
from lib.deconvolution_quality import assess_denoising, assess_quality, artifact_metrics
from lib.config import Config


def test_dense_stars_do_not_turn_sky_into_diffuse_signal(tmp_path: Path) -> None:
    """Le lissage des étoiles ne doit pas fabriquer une nébulosité dans un ciel connu."""
    rng = np.random.default_rng(42)
    yy, xx = np.indices((384, 384))
    stars = np.zeros(xx.shape)
    for y in range(24, 384, 32):
        for x in range(24, 384, 32):
            stars += 0.03 * np.exp(-((xx - x) ** 2 + (yy - y) ** 2) / (2 * 1.5**2))
    noise = gaussian_filter(rng.normal(0, 0.001, xx.shape), 0.7)
    source = tmp_path / "stars.fits"
    fits.writeto(source, (0.1 + stars + noise).astype("float32"))
    reference = QualityReference(source)
    assert reference.star_mask.mean() > 0.1
    assert reference.object_mask.mean() < 0.2
    assert reference.sky_mask.mean() > 0.35
    candidate = tmp_path / "denoised.fits"
    fits.writeto(candidate, (0.1 + stars + 0.6 * noise).astype("float32"))
    result = reference.noise(fits.getdata(candidate)[None])
    assert result["max_noise_ratio"] == pytest.approx(0.6, abs=0.03)
    assert result["status"] == "PASS"
    assert reference.audit()["metrics_version"] == 3
    assert (
        reference.audit()["segmentation"]["per_channel"][0][0]["observed_dispersion"]
        > 0
    )


def test_large_object_does_not_veto_known_corner_sky(tmp_path: Path) -> None:
    """Une forte couverture du signal ne rend pas automatiquement incertain le ciel des coins."""
    emission = np.full((512, 512), 0.02)
    for ys in (slice(0, 144), slice(368, 512)):
        for xs in (slice(0, 144), slice(368, 512)):
            emission[ys, xs] = 0
    source = tmp_path / "large.fits"
    noise = np.random.default_rng(19).normal(0, 0.0005, emission.shape)
    fits.writeto(source, (0.1 + emission + noise).astype("float32"))
    reference = QualityReference(source)
    occupied = reference.star_mask | reference.object_mask | reference.uncertain_mask
    assert occupied.mean() > 0.65
    assert reference.sky_mask[emission > 0].mean() < 0.01
    assert len(reference.tiles) >= 4
    assert reference.audit()["quadrant_count"] == 4
    assert reference.noise(reference.data)["max_noise_ratio"] == pytest.approx(1)


@pytest.fixture
def galaxy(tmp_path):
    """Galaxie diffuse sur un ciel blanc connu, avec détail cohérent en filament."""
    rng = np.random.default_rng(190)
    yy, xx = np.indices((384, 384))
    diffuse = 0.012 * np.exp(-((xx - 192) ** 2 / 1800 + (yy - 192) ** 2 / 700))
    diffuse += 0.006 * np.exp(-((yy - 170) ** 2) / 12 - (xx - 192) ** 2 / 1600)
    noise = rng.normal(0, 0.001, diffuse.shape)
    source = tmp_path / "galaxy.fits"
    fits.writeto(source, (0.1 + diffuse + noise).astype("float32"))
    return source, diffuse, noise


def test_sky_excludes_galaxy_and_masks_are_fixed(galaxy, tmp_path):
    """Un débruitage propre baisse le bruit sans redéfinir le ciel admissible."""
    source, diffuse, noise = galaxy
    reference = QualityReference(source)
    core = diffuse > 0.004
    assert reference.object_mask[core].mean() > 0.8
    assert reference.sky_mask[core].mean() < 0.05
    candidate = tmp_path / "denoised.fits"
    fits.writeto(candidate, (0.1 + diffuse + noise * 0.6).astype("float32"))
    audit = reference.evaluate(candidate)
    assert audit["noise"]["status"] == "PASS"
    assert audit["noise"]["max_noise_ratio"] == pytest.approx(0.6, abs=0.03)
    assert audit["diffuse"]["status"] != "FAIL"
    assert deepcopy(reference) is reference
    assert not reference.sky_mask.flags.writeable
    assert audit["reference"]["masks_sha256"] == reference.mask_fingerprint
    json.dumps(audit, allow_nan=False)


@pytest.mark.parametrize('factor, expected', [(0.2, 'FAIL'), (1.8, 'PASS')])
def test_signed_diffuse_loss(
    galaxy: tuple[Path, np.ndarray, np.ndarray], tmp_path: Path,
    factor: float, expected: str,
) -> None:
    """Une perte corroborée échoue ; une augmentation comparable reste admise."""
    source, diffuse, noise = galaxy
    reference = QualityReference(source, argparse.Namespace(compute_backend='cpu'))
    candidate = tmp_path / 'signed_diffuse.fits'
    fits.writeto(candidate, (0.1 + factor * diffuse + noise).astype('float32'))
    audit = reference.evaluate(candidate)['diffuse']
    assert audit['status'] == expected
    measured = [entry for entry in audit['per_region'] if entry.get('value') is not None]
    assert measured
    assert any(abs(entry['value']) > .05 for entry in measured)
    for entry in measured:
        assert entry['value'] == pytest.approx(
            (entry['flux_after'] - entry['flux_before']) / entry['flux_before']
        )
        assert entry['threshold'] == -.05
    if factor > 1:
        assert all(entry['value'] > 0 for entry in measured)
        assert all(entry['status'] != 'FAIL' for entry in audit['per_region'])
    else:
        failed = [entry for entry in measured if entry['status'] == 'FAIL']
        assert failed
        assert all(entry['value'] < -.05 for entry in failed)
        assert all(entry['block_interval'][1] < 0 for entry in failed)
        assert all(any(scale['residual_median'] < 0 and scale['significant']
                       for scale in entry['multiscale']) for entry in failed)


def test_erased_diffuse_signal_is_corrobated(galaxy, tmp_path):
    """La suppression du signal ne peut pas être compensée par un bon bruit."""
    source, diffuse, noise = galaxy
    reference = QualityReference(
        source, argparse.Namespace(quality_enforce_diffuse=True)
    )
    candidate = tmp_path / "erased.fits"
    fits.writeto(candidate, (0.1 + 0.2 * diffuse + 0.5 * noise).astype("float32"))
    audit = reference.evaluate(candidate)
    assert audit["noise"]["max_noise_ratio"] < 0.7
    assert audit["diffuse"]["status"] == "FAIL"
    metrics = dict(max_noise_ratio=0.5, max_ring_fraction=0, diffuse=audit["diffuse"])
    comparison = dict(
        status="validated",
        before_fwhm_px={"mean": 4},
        after_fwhm_px={"mean": 4},
        paired_ratio={"median": 1},
        before_roundness={"mean": 1},
        after_roundness={"mean": 1},
    )
    assert "diffuse_signal_loss" in assess_denoising(comparison, metrics)


def test_red_only_signal_is_excluded(galaxy, tmp_path):
    """L’union des exclusions protège une source invisible en vert/bleu."""
    _, diffuse, noise = galaxy
    source = tmp_path / "red.fits"
    fits.writeto(
        source,
        np.stack([0.1 + diffuse + noise, 0.1 + noise, 0.1 + noise]).astype("float32"),
    )
    reference = QualityReference(source)
    assert reference.sky_mask[diffuse > 0.004].mean() < 0.05


def test_nebula_dominated_field_yields_unknown(tmp_path):
    """Un champ couvert d’émission cohérente n’est pas artificiellement du ciel."""
    yy, xx = np.indices((256, 256))
    emission = 0.03 * np.exp(-((xx - 128) ** 2 + (yy - 128) ** 2) / 90000)
    noise = np.random.default_rng(5).normal(0, 0.0002, xx.shape)
    source = tmp_path / "nebula.fits"
    fits.writeto(source, (0.1 + emission + noise).astype("float32"))
    reference = QualityReference(source)
    result = reference.noise(reference.data)
    assert result["status"] == "UNKNOWN"
    assert result["max_noise_ratio"] is None
    assert reference.sky_mask.mean() < 0.3
    comparison = dict(
        status="validated",
        before_fwhm_px={"mean": 4},
        after_fwhm_px={"mean": 4},
        paired_ratio={"median": 1},
        before_roundness={"mean": 1},
        after_roundness={"mean": 1},
    )
    assert "noise_unknown" in assess_denoising(
        comparison, dict(max_noise_ratio=None, max_ring_fraction=0)
    )


def test_correlated_noise_is_audited(tmp_path):
    """La corrélation et le bootstrap accompagnent la dispersion, hors médiane3x3."""
    rng = np.random.default_rng(90)
    noise = gaussian_filter(rng.normal(0, 0.001, (256, 256)), 0.7)
    source = tmp_path / "correlated.fits"
    fits.writeto(source, (0.1 + noise).astype("float32"))
    reference = QualityReference(source)
    result = reference.noise(reference.data)
    assert result["max_noise_ratio"] == pytest.approx(1)
    assert result["status"] == "UNKNOWN"  # Aucun gain démontré.
    correlations = result["per_channel"][0]["lag1_correlation_before_after"]
    assert np.median([pair[0] for pair in correlations]) > 0.3


def test_metadata_and_invalid_pixels_are_rejected(galaxy, tmp_path):
    """Les métriques ne masquent pas un retournement ou une altération du FITS."""
    source, _, _ = galaxy
    with fits.open(source, mode="update") as hdul:
        hdul[0].header["ROWORDER"] = "TOP-DOWN"
    reference = QualityReference(source)
    candidate = tmp_path / "flipped.fits"
    fits.writeto(
        candidate, fits.getdata(source), fits.Header({"ROWORDER": "BOTTOM-UP"})
    )
    with pytest.raises(ValueError, match="Orientation"):
        reference.evaluate(candidate)
    fits.writeto(candidate, fits.getdata(source)[:20], overwrite=True)
    with pytest.raises(ValueError, match="Géométrie"):
        reference.evaluate(candidate)


def test_quality_configuration_priority_and_persistence(tmp_path):
    """Les nouvelles options suivent CLI > JSON > défauts existants."""
    config = Config(tmp_path / "settings.json")
    config.set("quality_min_noise_gain", 0.1)
    parser = argparse.ArgumentParser()
    config.add_arguments(parser)
    config.register(RestorationQuality, parser)
    args = config.parse_args(parser, ["--quality-min-noise-gain", ".07", "-S"])
    assert args.quality_min_noise_gain == 0.07
    assert args.quality_mode == "reliable"
    assert config.save_requested(args)
    assert (
        json.loads((tmp_path / "settings.json").read_text())["quality_min_noise_gain"]
        == 0.07
    )


def test_unknown_noise_does_not_claim_quality():
    """Une déconvolution peut avoir du gain stellaire mais un bruit UNKNOWN."""
    comparison = dict(
        status="validated",
        before_fwhm_px={"mean": 4},
        after_fwhm_px={"mean": 3},
        paired_ratio={"median": 0.75},
        before_roundness={"mean": 1},
        after_roundness={"mean": 1},
    )
    result = assess_quality(comparison, dict(max_noise_ratio=None, max_ring_fraction=0))
    assert result["criteria"]["noise"]["status"] == "UNKNOWN"
    assert result["accepted"]  # Pas de dégradation inventée à partir d’une absence.


def test_common_matching_and_legacy_policy():
    """Tous les moteurs utilisent les mêmes seuils ; l’auto historique reste explicite."""
    from lib.cosmic_clarity.processors import CosmicClaritySharpenProcessor

    args = argparse.Namespace(
        deconvolution_match_radius=1.3,
        deconvolution_min_stars=12,
        deconvolution_min_match_fraction=0.8,
    )
    radius, minimum, fraction, audit = (
        CosmicClaritySharpenProcessor._matching_thresholds(
            args, Path("/nonexistent.tsv"), 0
        )
    )
    assert (radius, minimum, fraction) == (1.3, 12, 0.8)
    assert audit["mode"] == "common"
    args.quality_mode = "legacy"
    args.deconvolution_force_manual_matching = True
    assert (
        CosmicClaritySharpenProcessor._matching_thresholds(args, Path("/none.tsv"), 0)[
            3
        ]["mode"]
        == "forced-manual"
    )


def test_segmentation_does_not_execute_gradient(galaxy, monkeypatch):
    """Les diagnostics ne réexécutent ni le RBF ni un deuxième gradient."""
    from lib.postprocess import GradientExtractor

    def forbidden(*args, **kwargs):
        """Détecte une confusion entre diagnostic du ciel et correction."""
        raise AssertionError("Aucune extraction de gradient autorisée")

    monkeypatch.setattr(GradientExtractor, "correct_gradient", forbidden)
    source, _, _ = galaxy
    original = source.read_bytes()
    QualityReference(source)
    assert source.read_bytes() == original


def test_invalid_quality_parameters_are_rejected(galaxy):
    """Les seuils ne sont ni silencieusement corrigés ni ignorés."""
    source, _, _ = galaxy
    with pytest.raises(ValueError, match="qualité"):
        QualityReference(source, argparse.Namespace(quality_scales=[float("nan")]))


def test_auxiliary_fits_extensions_are_preserved(tmp_path):
    """Le contrôle de géométrie inclut les HDU, sans modifier une table auxiliaire."""
    source, candidate = tmp_path / "source.fits", tmp_path / "candidate.fits"
    data = np.random.default_rng(7).normal(0.1, 0.001, (128, 128)).astype("float32")
    table = fits.BinTableHDU.from_columns(
        [fits.Column(name="index", format="J", array=[1, 2])]
    )
    fits.HDUList([fits.PrimaryHDU(data), table]).writeto(source)
    reference = QualityReference(source)
    with fits.open(source) as hdul:
        hdul.writeto(candidate)
    assert reference.evaluate(candidate)["noise"]["max_noise_ratio"] == pytest.approx(1)
    fits.writeto(candidate, data, overwrite=True)
    with pytest.raises(ValueError, match="Extensions"):
        reference.evaluate(candidate)


def test_weak_wings_can_contaminate_historic_dark_pixels(galaxy):
    """Le percentile de luminosité n’établit pas l’absence de signal connu."""
    source, diffuse, _ = galaxy
    data = fits.getdata(source)
    historic = data <= np.percentile(data, 40)
    weak_wings = (diffuse > 0.0003) & (diffuse < 0.001)
    assert (historic & weak_wings).sum() > 100
    reference = QualityReference(source)
    assert (reference.object_mask & weak_wings).sum() > 100


def test_aliased_reference_shares_sealed_maps_under_copy_path(tmp_path: Path) -> None:
    """Une copie identique de l'image reprend les cartes, scellées, sous son chemin."""
    from shutil import copyfile
    from lib.restoration_quality import reference_for

    rng = np.random.default_rng(3)
    source, snapshot = tmp_path / "source.fits", tmp_path / "snapshot.fits"
    fits.writeto(source, (0.1 + rng.normal(0, 0.001, (128, 128))).astype("float32"))
    copyfile(source, snapshot)
    reference = QualityReference(source)
    alias = reference.aliased(snapshot)
    assert alias.path == snapshot.resolve() and reference.path == source.resolve()
    assert alias.sky_mask is reference.sky_mask and alias.data is reference.data
    with pytest.raises(AttributeError, match="immuable"):
        alias.path = source
    args = argparse.Namespace(_quality_reference=alias)
    assert reference_for(snapshot, args) is alias
    assert reference_for(source, argparse.Namespace(_quality_reference=reference)) is reference


@pytest.mark.parametrize(
    ("radesys", "after_radesys", "rejected"),
    [("ICRS", "ICRS", False), ("FK5", "FK5", True), ("ICRS", "FK5", True)],
)
def test_metadata_ignores_equinox_only_in_icrs(
    tmp_path: Path, radesys: str, after_radesys: str, rejected: bool,
) -> None:
    """EQUINOX retiré : sans effet en ICRS, modification du WCS en FK5."""
    from astropy.io import fits as _fits
    from lib.restoration_quality import QualityReference

    data = np.zeros((4, 4), np.float32)
    before = _fits.Header({"CTYPE1": "RA---TAN", "RADESYS": radesys, "EQUINOX": 2000.0})
    after = _fits.Header({"CTYPE1": "RA---TAN", "RADESYS": after_radesys})
    source, candidate = tmp_path / "source.fits", tmp_path / "candidate.fits"
    _fits.writeto(source, data, before)
    _fits.writeto(candidate, data, after)

    if rejected:
        with pytest.raises(ValueError, match="WCS"):
            QualityReference.validate_metadata(source, candidate)
    else:
        QualityReference.validate_metadata(source, candidate)


@pytest.mark.parametrize(
    ("key", "after_value", "rejected"),
    [
        ("PC2_1", 0.992628853415211, False),
        ("A_4_0", 1.0000000000001e-15, False),
        ("PC2_1", 0.99262885, True),
        ("CRPIX1", 1000.001, True),
        ("PC1_2", 1e-17, True),
        ("A_4_0", 5e-13, True),
        ("PC2_1", None, True),
        ("B_2_0", 1e-6, True),
        ("CRVAL1A", 10.0, True),
        ("CUNIT1", "arcsec", True),
        ("CROTA2", 1.0, True),
        ("LONPOLE", 0.0, True),
        ("PSFTYPE", "MOFFAT", False),
        ("CDATE", "2026-12-29", False),
        ("CTYPE1", "RA---SIN", True),
    ],
)
def test_metadata_tolerates_only_rounding_of_numeric_wcs(
    tmp_path: Path, key: str, after_value: float | str | None, rejected: bool,
) -> None:
    """Arrondi relatif accepté ; vrai écart, terme nul ou SIP minuscule modifié,
    clé WCS retirée ou ajoutée, texte changé refusés ; clé hors WCS ajoutée admise."""
    from astropy.io import fits as _fits
    from lib.restoration_quality import QualityReference

    data = np.zeros((4, 4), np.float32)
    values = {
        "CTYPE1": "RA---TAN-SIP", "CRPIX1": 1000.0, "PC1_2": 0.0,
        "PC2_1": 0.99262885341521, "A_4_0": 1e-15,
    }
    before = _fits.Header(values)
    changed = {**values, key: after_value}
    after = _fits.Header({k: v for k, v in changed.items() if v is not None})
    source, candidate = tmp_path / "source.fits", tmp_path / "candidate.fits"
    _fits.writeto(source, data, before)
    _fits.writeto(candidate, data, after)

    if rejected:
        with pytest.raises(ValueError, match="WCS"):
            QualityReference.validate_metadata(source, candidate)
    else:
        QualityReference.validate_metadata(source, candidate)


@pytest.mark.parametrize(('kind', 'tolerance'), [('cuda', 1e-5), ('mps', 5e-3)])
def test_mask_blurs_on_tensor_path_keep_masks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str, tolerance: float,
) -> None:
    """Flous des masques par le chemin PyTorch (float64 par passe pour CUDA,
    float32 pour MPS), exécuté sur tenseurs CPU : un ulp d'écart au plus par
    passe, donc au plus quelques pixels de masque basculés au seuil (1e-4 du
    champ) ; les cartes, réestimées sur le ciel, à 1e-5 près en CUDA ; en MPS,
    un pixel de ciel basculé décale la MAD de sa tuile d'un rang (5e-3) ; le moteur est consigné dans l'audit."""
    import torch
    from lib.torch_backend import TorchComputeBackend

    rng = np.random.default_rng(5)
    yy, xx = np.indices((256, 256))
    image = 0.1 + 0.02 * np.exp(-((xx - 128) ** 2 + (yy - 128) ** 2) / (2 * 40.**2))
    for y, x in rng.integers(10, 246, (40, 2)):
        image += 0.05 * np.exp(-((xx - x) ** 2 + (yy - y) ** 2) / (2 * 1.5**2))
    image += rng.normal(0, 0.001, image.shape)
    source = tmp_path / 'field.fits'
    fits.writeto(source, image.astype('float32'))
    cpu = QualityReference(source, argparse.Namespace(compute_backend='cpu'))

    def tensor_backend(self, args):
        backend = TorchComputeBackend('cpu')
        backend.name, backend.torch, backend.device = kind, torch, torch.device('cpu')
        return backend

    monkeypatch.setattr(QualityReference, '_mask_backend', tensor_backend)
    other = QualityReference(source, argparse.Namespace(compute_backend='cpu'))
    for name in ('sky_mask', 'star_mask', 'object_mask', 'uncertain_mask'):
        assert np.mean(getattr(other, name) != getattr(cpu, name)) <= 1e-4, name
    for first, second in zip(cpu.backgrounds + cpu.sigmas, other.backgrounds + other.sigmas):
        np.testing.assert_allclose(second, first, rtol=tolerance)
    assert len(other.tiles) == len(cpu.tiles)
    assert other.audit()['segmentation']['compute_backend']['name'] == kind
    assert cpu.audit()['segmentation']['compute_backend']['name'] == 'cpu'


@pytest.mark.parametrize('kind', ['cuda', 'mps'])
@pytest.mark.parametrize('dtype', ['float32', 'float64'])
def test_tile_statistics_tensor_path_is_exact(kind: str, dtype: str) -> None:
    """Statistiques des tuiles PyTorch (tenseurs CPU) identiques au bit près à
    la boucle NumPy : tuiles inégales, écrêtage, effectifs pairs et impairs,
    tuiles sous 32 échantillons et sans différences admissibles ; float64
    sur MPS passe par NumPy."""
    import torch
    from lib.torch_backend import TorchComputeBackend

    rng = np.random.default_rng(11)
    plane = (0.1 + rng.normal(0, 0.01, (150, 133))).astype(dtype)
    plane[rng.random(plane.shape) < 0.02] += 0.5          # valeurs aberrantes à écrêter
    excluded = rng.random(plane.shape) < 0.3
    excluded[:50, :45] = True                              # tuile sans échantillon
    excluded[100:, :50] = rng.random((50, 50)) < 0.995     # tuile sous 32 échantillons
    excluded[50:100, 60:100] = True
    excluded[50:100, 60:100:2] = False                     # valeurs sans différence admissible
    reference = object.__new__(QualityReference)
    backend = TorchComputeBackend('cpu')
    backend.name, backend.torch, backend.device = kind, torch, torch.device('cpu')
    object.__setattr__(reference, 'mask_backend', backend)
    expected = QualityReference._tile_statistics(plane, excluded, 3, 3)
    actual = reference._tile_statistics_torch(plane, excluded, 3, 3)
    assert np.isnan(expected[0][0, 0]) and np.isnan(expected[0][2, 0])
    for first, second in zip(expected, actual):
        np.testing.assert_array_equal(second, first)


def test_concurrent_channels_match_serial_preparation(tmp_path, monkeypatch):
    """Canaux RGB préparés dans des threads : masques, cartes et audit identiques à la série."""
    rng = np.random.default_rng(5)
    yy, xx = np.indices((160, 192))
    planes = []
    for channel, amplitude in enumerate((.012, .008, .015)):
        plane = .1 + amplitude * np.exp(-((xx - 96) ** 2 / 900 + (yy - 80) ** 2 / 400))
        for y, x in ((30, 40), (120, 150), (60 + channel, 170)):
            plane += .05 * np.exp(-((xx - x) ** 2 + (yy - y) ** 2) / 4.)
        planes.append(plane + rng.normal(0, .001, plane.shape))
    source = tmp_path / 'rgb.fits'
    fits.writeto(source, np.stack(planes).astype('float32'))
    args = argparse.Namespace(compute_backend='cpu')

    def prepared(mode):
        monkeypatch.setenv('SIRIL_PARALLEL_MODE', mode)
        return QualityReference(source, args)

    serial, threads = prepared('serial'), prepared('thread')
    for name in ('invalid', 'star', 'object', 'uncertain', 'sky'):
        np.testing.assert_array_equal(getattr(threads, name + '_mask'), getattr(serial, name + '_mask'))
    for first, second in zip(threads.backgrounds + threads.sigmas, serial.backgrounds + serial.sigmas):
        np.testing.assert_array_equal(first, second)
    assert threads.segmentation_audit == serial.segmentation_audit
    assert threads.mask_fingerprint == serial.mask_fingerprint
    assert threads.channel_workers() == 3   # mode thread encore actif
    monkeypatch.setenv('SIRIL_PARALLEL_MODE', 'serial')
    assert serial.channel_workers() == 1


def test_shared_diffuse_supports_match_per_channel_supports(tmp_path):
    """Supports de la convolution normalisée calculés une fois pour les canaux :
    objets, zones incertaines et audit identiques au calcul dans chaque canal."""
    rng = np.random.default_rng(9)
    yy, xx = np.indices((150, 170))
    plane = .1 + .01 * np.exp(-((xx - 85) ** 2 / 700 + (yy - 75) ** 2 / 300))
    for y, x in ((30, 40), (110, 140)):
        plane += .05 * np.exp(-((xx - x) ** 2 + (yy - y) ** 2) / 4.)
    plane += rng.normal(0, .001, plane.shape)
    source = tmp_path / 'mono.fits'
    fits.writeto(source, plane.astype('float32'))
    reference = QualityReference(source, argparse.Namespace(compute_backend='cpu'))
    assert reference.star_mask.any()
    supports = reference.diffuse_supports(lambda function, tasks: [function(*t) for t in tasks])
    assert sorted(supports) == sorted(float(s) for s in reference.scales)
    residual = reference.data[0] - reference.backgrounds[0]
    shared = reference._diffuse_objects(residual, reference.sigmas[0], supports)
    alone = reference._diffuse_objects(residual, reference.sigmas[0])
    np.testing.assert_array_equal(shared[0], alone[0])
    np.testing.assert_array_equal(shared[1], alone[1])
    assert shared[2] == alone[2]


def test_channel_workers_follow_available_memory(monkeypatch):
    """Canaux simultanés bornés par la RAM disponible et la mémoire GPU libre."""
    from types import SimpleNamespace
    import lib.host_memory
    from lib.restoration_quality import CHANNEL_HOST_BYTES_PER_PIXEL, CHANNEL_HOST_MEMORY_FRACTION

    monkeypatch.delenv('SIRIL_PARALLEL_MODE', raising=False)
    pixels = 1000 * 1000
    extra = pixels * CHANNEL_HOST_BYTES_PER_PIXEL / CHANNEL_HOST_MEMORY_FRACTION

    def workers(ram, backend=SimpleNamespace(name='cpu'), channels=3):
        monkeypatch.setattr(lib.host_memory, 'memory_resources',
                            lambda: dict(available_memory_bytes=int(ram)))
        reference = SimpleNamespace(data=np.zeros((channels, 1000, 1000), np.float32),
                                    mask_backend=backend)
        return QualityReference.channel_workers(reference)

    assert workers(10 * extra) == 3 and workers(1.5 * extra) == 2 and workers(0) == 1
    assert workers(10 * extra, channels=1) == 1
    cuda = SimpleNamespace(name='cuda', required_bytes=100, device_info=dict(free_bytes=250))
    assert workers(10 * extra, cuda) == 2
    mps = SimpleNamespace(name='mps', required_bytes=100,
                          device_info=dict(recommended_bytes=1000, driver_allocated_bytes=900))
    assert workers(10 * extra, mps) == 1
    monkeypatch.setenv('SIRIL_PARALLEL_MODE', 'serial')
    assert workers(10 * extra) == 1
