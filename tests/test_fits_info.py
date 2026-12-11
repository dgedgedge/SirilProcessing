"""
Tests unitaires pour le module fits_info.py
Tests la lecture FITS, validation des darks, et statistiques d'image.
"""
import pytest
import numpy as np
from pathlib import Path

from fits_info import FitsInfo


class TestFitsInfoBasic:
    """Tests de base pour la classe FitsInfo"""
    
    def test_valid_dark_detection(self, valid_dark_fits):
        """Test que les darks valides sont correctement détectés"""
        info = FitsInfo(valid_dark_fits)
        
        assert info.is_dark() is True
        assert info.validData() is True
        assert info.temperature() == -15.0
        assert info.exptime() == 300.0
        assert info.gain() == 125.0
        assert info.camera() == "TestCamera"
        assert info.binning() == "1x1"

    def test_invalid_dark_detection(self, invalid_dark_fits):
        """Test que les darks invalides sont correctement détectés"""
        info = FitsInfo(invalid_dark_fits)
        
        assert info.is_dark() is True
        assert info.validData() is True


class TestFitsInfoStatistics:
    """Tests pour l'analyse statistique des images"""
    
    def test_analyze_image_statistics_valid_dark(self, valid_dark_fits):
        """Test l'analyse statistique d'un dark valide"""
        info = FitsInfo(valid_dark_fits)
        stats = info.analyze_image_statistics()
        
        assert stats is not None
        assert 'median' in stats
        assert 'std' in stats
        assert 'hot_pixels_percent' in stats
        
        # Vérifier que les valeurs sont dans les bonnes plages
        assert 80 <= stats['median'] <= 120  # Médiane autour de 100
        assert 10 <= stats['std'] <= 20      # Écart-type autour de 15
        assert stats['hot_pixels_percent'] < 0.1  # Très peu de pixels chauds

    def test_analyze_image_statistics_invalid_dark(self, invalid_dark_fits):
        """Test l'analyse statistique d'un dark invalide"""
        info = FitsInfo(invalid_dark_fits)
        stats = info.analyze_image_statistics()
        
        assert stats is not None
        assert stats['median'] > 200  # Médiane élevée (lumière)
        assert stats['hot_pixels_percent'] > 0.01  # Plus de pixels chauds


class TestFitsInfoValidation:
    """Tests pour la validation des darks (détection capot ouvert)"""
    
    def test_valid_dark_validation(self, valid_dark_fits):
        """Test qu'un dark valide passe la validation"""
        info = FitsInfo(valid_dark_fits)
        is_valid, reason = info.is_valid_dark()
        
        assert is_valid is True
        assert reason == "Valid dark frame"

    def test_invalid_dark_validation(self, invalid_dark_fits):
        """Test qu'un dark invalide échoue la validation"""
        info = FitsInfo(invalid_dark_fits)
        is_valid, reason = info.is_valid_dark()
        
        assert is_valid is False
        assert "too high" in reason.lower()

    def test_validation_with_custom_thresholds(self, valid_dark_fits):
        """Test la validation avec des seuils personnalisés"""
        info = FitsInfo(valid_dark_fits)
        
        # Test avec seuils très stricts
        is_valid, reason = info.is_valid_dark(max_median_adu=50.0)
        assert is_valid is False
        
        # Test avec seuils très laxistes  
        is_valid, reason = info.is_valid_dark(max_median_adu=500.0)
        assert is_valid is True


class TestFitsInfoGrouping:
    """Tests pour le groupement des darks"""
    
    def test_group_key_generation(self, valid_dark_fits):
        """Test la génération de clés de groupement"""
        info = FitsInfo(valid_dark_fits)
        
        # Test avec précision par défaut (0.5°C)
        group_key = info.group_key()
        expected = "TestCamera_T-15.0_E300_G125_B1x1"
        assert group_key == expected

    @pytest.mark.parametrize('exposure, expected', [
        (0.1, '0.1'), (0.25, '0.25'), (0.123456789, '0.123456789'),
        (0.000001, '0.000001'), (0.999999, '0.999999'),
        (0, '0'), (1, '1'), (1.9, '1'), (300, '300'),
    ])
    def test_group_key_exposure_precision(self, valid_dark_fits, exposure, expected):
        info = FitsInfo(valid_dark_fits)
        info.set_exptime(exposure)
        assert info.group_key() == f'TestCamera_T-15.0_E{expected}_G125_B1x1'

    def test_group_key_temperature_precision(self, valid_dark_fits):
        """Test l'effet de la précision de température sur le groupement"""
        info = FitsInfo(valid_dark_fits)
        
        # Test avec différentes précisions
        key_02 = info.group_key(temperature_precision=0.2)
        key_10 = info.group_key(temperature_precision=1.0)
        
        assert "T-15.0_" in key_02
        assert "T-15.0_" in key_10  # -15.0 arrondi à 1.0 reste -15.0

    def test_default_temperature_grouping(self, valid_dark_fits: Path) -> None:
        """Regrouper à 0,5 °C et conserver ce pas dans le master enregistré."""
        first = FitsInfo(valid_dark_fits)
        second = FitsInfo(valid_dark_fits)
        first.set_temperature(-15.05)
        second.set_temperature(-15.2)

        assert "T-15.0_" in first.group_key()
        assert first.is_equivalent(second)
        assert not first.is_equivalent(second, temperature_precision=0.2)

        first.update_header()
        assert FitsInfo(valid_dark_fits).temperature() == -15.0

    def test_is_equivalent_same_group(self, sample_dark_group):
        """Test que des darks du même groupe sont équivalents"""
        info1 = FitsInfo(sample_dark_group[0])
        info2 = FitsInfo(sample_dark_group[1])
        
        # Avec précision de température élevée, ils devraient être équivalents
        assert info1.is_equivalent(info2, temperature_precision=1.0) is True
        
        # Avec précision fine, ils pourraient être différents
        equiv_fine = info1.is_equivalent(info2, temperature_precision=0.05)
        # Le résultat dépend des variations de température dans sample_dark_group


class TestFitsInfoValidationReport:
    """Tests pour les rapports de validation"""
    
    def test_validation_report_structure(self, valid_dark_fits):
        """Test la structure du rapport de validation"""
        info = FitsInfo(valid_dark_fits)
        report = info.get_validation_report()
        
        required_keys = ['filepath', 'is_valid', 'reason', 'statistics', 
                        'exposure_time', 'temperature', 'camera']
        
        for key in required_keys:
            assert key in report
            
        assert report['filepath'] == valid_dark_fits
        assert report['is_valid'] is True
        assert report['statistics'] is not None

    def test_validation_report_invalid_dark(self, invalid_dark_fits):
        """Test le rapport de validation pour un dark invalide"""
        info = FitsInfo(invalid_dark_fits)
        report = info.get_validation_report()
        
        assert report['is_valid'] is False
        assert "too high" in report['reason'].lower()
        assert report['statistics']['median'] > 200


class TestFitsInfoErrorHandling:
    """Tests pour la gestion d'erreurs"""
    
    def test_nonexistent_file(self):
        """Test le comportement avec un fichier inexistant"""
        info = FitsInfo("/path/that/does/not/exist.fit")
        
        assert info.validData() is False
        assert info.analyze_image_statistics() is None

    def test_bias_frame_validation(self, bias_fits):
        """Test qu'un bias n'est pas validé comme dark"""
        info = FitsInfo(bias_fits)
        
        assert info.is_dark() is False
        assert info.is_bias() is True
        
        is_valid, reason = info.is_valid_dark()
        assert is_valid is False
        assert reason == "Not a dark frame"


@pytest.mark.parametrize(
    "gain, compatible", [(302, True), (304, True), (301, False),
                          (305, False), (302.49, True), (301.49, False)],
)
def test_gain_tolerance_preserves_strict_groups(
    valid_dark_fits: Path, gain: float, compatible: bool,
) -> None:
    """Tolérer une unité arrondie sans changer les sources ni le groupement."""
    first = FitsInfo(str(valid_dark_fits))
    second = FitsInfo(str(valid_dark_fits))
    first.gain_value = 303
    second.gain_value = gain
    original_key = second.group_key()
    assert first.is_equivalent(second, gain_tolerance=1) is compatible
    assert not first.is_equivalent(second)
    assert second.gain_value == gain
    assert second.group_key() == original_key


def _calibration_fits(path: Path, offset: object = None, imagetyp: str = "Dark Frame") -> Path:
    """Écrit un petit FITS de calibration, avec ``OFFSET`` facultatif."""
    from astropy.io import fits
    header = fits.Header({
        "DATE-OBS": "2026-01-04T08:09:49", "EXPTIME": 60.0, "CCD-TEMP": -8.0,
        "GAIN": 0, "IMAGETYP": imagetyp, "INSTRUME": "TestCamera",
        "XBINNING": 1, "YBINNING": 1,
    })
    if offset is not None:
        header["OFFSET"] = offset
    fits.writeto(path, np.zeros((4, 4), np.float32), header, overwrite=True)
    return path


@pytest.mark.parametrize(("offset", "segment"), [(35, "_O35_"), (0, "_O0_"), (None, "_G0_B")])
def test_offset_is_part_of_group_key(tmp_path: Path, offset: object, segment: str) -> None:
    """L'offset distingue les groupes ; absent, la clé historique est conservée."""
    info = FitsInfo(str(_calibration_fits(tmp_path / "dark.fit", offset)))

    assert info.offset() == offset
    assert segment in info.group_key()
    assert info.group_key().endswith("_B1x1")


def test_offset_mismatch_is_not_equivalent_but_missing_offset_is(tmp_path: Path) -> None:
    """Offsets différents incompatibles ; un offset absent reste toléré."""
    light = FitsInfo(str(_calibration_fits(tmp_path / "light.fit", 0, "Light Frame")))
    dark_35 = FitsInfo(str(_calibration_fits(tmp_path / "d35.fit", 35)))
    dark_0 = FitsInfo(str(_calibration_fits(tmp_path / "d0.fit", 0)))
    dark_unknown = FitsInfo(str(_calibration_fits(tmp_path / "dx.fit")))

    assert not light.is_equivalent(dark_35, gain_tolerance=1)
    assert light.is_equivalent(dark_0, gain_tolerance=1)
    assert light.is_equivalent(dark_unknown, gain_tolerance=1)
    assert dark_unknown.is_equivalent(light)
    assert dark_unknown.offset() is None


def test_update_header_writes_offset(tmp_path: Path) -> None:
    """Le master reçoit l'offset de ses sources."""
    from astropy.io import fits
    source = FitsInfo(str(_calibration_fits(tmp_path / "source.fit", 35)))
    master = FitsInfo(str(_calibration_fits(tmp_path / "master.fit")))

    master.update_header(source)

    assert fits.getheader(tmp_path / "master.fit")["OFFSET"] == 35


def _noisy_dark(path: Path, level: float, noise: float, ramp: float = 0.0,
                leak: float = 0.0, size: int = 512) -> str:
    """Dark synthétique : niveau, bruit de pixel, rampe et fuite d'angle en ADU."""
    from astropy.io import fits
    rng = np.random.default_rng(7)
    data = rng.normal(level, noise, (size, size))
    data += np.linspace(0.0, ramp, size)[None, :]
    data[: size // 4, : size // 4] += leak
    header = fits.Header({
        "IMAGETYP": "dark", "EXPTIME": 10.0, "CCD-TEMP": -6.0, "GAIN": 400,
        "OFFSET": 35, "INSTRUME": "TestCamera", "DATE-OBS": "2026-12-09T14:00:00",
    })
    fits.writeto(path, np.clip(data, 0, 65535).astype(np.uint16), header)
    return str(path)


def test_high_gain_dark_is_valid_despite_noise(tmp_path: Path) -> None:
    """Bruit de lecture fort face à un offset faible : dark uniforme accepté."""
    info = FitsInfo(_noisy_dark(tmp_path / "g400.fit", level=184, noise=71))

    is_valid, reason = info.is_valid_dark()

    assert is_valid, reason
    assert info.analyze_image_statistics()["background_variation"] < 0.2


@pytest.mark.parametrize("level", [101.0, 162.0])
@pytest.mark.parametrize("noise", [0.6, 2.0])
def test_low_noise_uniform_dark_is_not_rejected_by_quantization(
        tmp_path: Path, level: float, noise: float) -> None:
    """Bruit de quelques pas : l'arrondi des médianes de blocs ne rejette pas le dark."""
    info = FitsInfo(_noisy_dark(tmp_path / "faible.fit", level=level, noise=noise))

    is_valid, reason = info.is_valid_dark()

    assert is_valid, reason
    assert info.analyze_image_statistics()["background_variation"] < 0.2


@pytest.mark.parametrize(("ramp", "leak"), [(60.0, 0.0), (0.0, 10.0)])
def test_light_leak_or_gradient_is_rejected(tmp_path: Path, ramp: float, leak: float) -> None:
    """Gradient ou fuite d'angle de l'ordre du bruit : dark refusé, quel que soit le gain."""
    info = FitsInfo(_noisy_dark(tmp_path / "leak.fit", level=144, noise=6, ramp=ramp, leak=leak))

    is_valid, reason = info.is_valid_dark()

    assert not is_valid
    assert "Non-uniform background" in reason


@pytest.mark.parametrize(("light_temp", "dark_temp", "compatible"), [
    (-9.6, -10.0, True), (-9.6, -9.0, False), (-9.5, -10.0, True),
    (-9.4, -10.0, False), (-10.0, -10.0, True),
])
def test_temperature_tolerance_compares_measured_temperatures(
    tmp_path: Path, light_temp: float, dark_temp: float, compatible: bool,
) -> None:
    """L'écart mesuré remplace l'arrondi : −9,6 °C et −10,0 °C sont voisins, sans changer les clés."""
    from astropy.io import fits
    light = _calibration_fits(tmp_path / "light.fit", 0, "Light Frame")
    dark = _calibration_fits(tmp_path / "dark.fit", 0)
    for path, temperature in ((light, light_temp), (dark, dark_temp)):
        with fits.open(path, mode="update") as hdus:
            hdus[0].header["CCD-TEMP"] = temperature
    light_info, dark_info = FitsInfo(str(light)), FitsInfo(str(dark))
    keys = light_info.group_key(), dark_info.group_key()

    assert light_info.is_equivalent(dark_info, 0.5, temperature_tolerance=0.5) is compatible
    assert (light_info.group_key(), dark_info.group_key()) == keys
    assert dark_info.temperature() == dark_temp
