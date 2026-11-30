"""
Configuration pytest et fixtures communes pour les tests SirilProcessing
"""
import pytest
import tempfile
import os
import json
import numpy as np
from pathlib import Path
from astropy.io import fits
from astropy.time import Time
import sys

# Le Siril Flatpak ne voit pas /tmp : les fichiers temporaires restent dans le
# projet. Sous-dossier dédié, car tmp/ contient aussi des essais à conserver.
TEST_TEMP_ROOT = Path(__file__).resolve().parent.parent / 'tmp' / 'pytest'
TEST_TEMP_ROOT.mkdir(parents=True, exist_ok=True)
os.environ['TMPDIR'] = str(TEST_TEMP_ROOT)  # tempfile, sous-processus compris.
tempfile.tempdir = None  # Oublie un répertoire déjà mémorisé avant TMPDIR.
os.environ['PYTEST_DEBUG_TEMPROOT'] = str(TEST_TEMP_ROOT)  # tmp_path.

# Ajouter le répertoire lib au path pour les imports
sys.path.insert(0, str(Path(__file__).parent.parent / 'lib'))

from lib.config import Config
from fits_info import FitsInfo


@pytest.fixture(autouse=True)
def isolate_config(monkeypatch):
    """Chaque test dispose de sa propre instance de configuration."""
    # Les tests ne réservent pas le GPU et n'attendent pas le LLM local.
    monkeypatch.setenv('SIRIL_GPU_LEASE', '0')
    monkeypatch.setattr(Config, '_instance', None)
    from lib.parameterized_component import ParameterizedComponent

    def reset(cls):
        """Isole les instantanés de classe, y compris les adaptateurs chargés."""
        monkeypatch.setattr(cls, '_class_parameters', None)
        for child in cls.__subclasses__():
            reset(child)

    reset(ParameterizedComponent)


@pytest.fixture
def project_root():
    """Racine du projet."""
    return Path(__file__).parent.parent


@pytest.fixture
def light_process_sh(project_root):
    """Wrapper shell officiel de lightProcess."""
    wrapper = project_root / "bin" / "lightProcess.sh"
    if not wrapper.exists():
        pytest.fail(f"Wrapper lightProcess introuvable: {wrapper}")
    return wrapper


@pytest.fixture
def light_process_env(project_root):
    """Environnement de test forçant lightProcess.sh à utiliser le venv courant."""
    env = os.environ.copy()

    current_venv = Path(sys.prefix)
    activate = current_venv / "bin" / "activate"
    if activate.exists():
        env["VENV_DIR"] = str(current_venv)
        return env

    repo_venv = project_root / ".venv"
    if (repo_venv / "bin" / "activate").exists():
        env["VENV_DIR"] = str(repo_venv)
        return env

    pytest.skip("Aucun venv activable trouve pour tester lightProcess.sh")


@pytest.fixture
def temp_dir():
    """Répertoire temporaire pour les tests"""
    with tempfile.TemporaryDirectory() as temp_dir:
        yield Path(temp_dir)


@pytest.fixture
def sample_config():
    """Configuration de test avec valeurs par défaut"""
    return {
        "dark_library_path": "/tmp/test_darklib",
        "work_dir": "/tmp/test_work", 
        "siril_path": "siril",
        "siril_mode": "flatpak",
        "temperature_precision": 0.2,
        "max_age_days": 182,
        "rejection_param1": 3.0,
        "rejection_param2": 3.0
    }


@pytest.fixture
def valid_dark_fits(temp_dir):
    """Crée un fichier FITS dark valide pour les tests"""
    filepath = temp_dir / "valid_dark.fit"
    
    # Créer données d'image simulées (dark valide)
    data = np.random.normal(100, 15, (100, 100)).astype(np.uint16)
    data = np.clip(data, 0, 65535)
    
    # Créer en-tête FITS
    header = fits.Header()
    header['IMAGETYP'] = 'dark'
    header['EXPTIME'] = 300.0
    header['CCD-TEMP'] = -15.0
    header['GAIN'] = 125.0
    header['INSTRUME'] = 'TestCamera'
    header['XBINNING'] = 1
    header['YBINNING'] = 1
    header['DATE-OBS'] = '2023-10-27T20:00:00'
    
    # Sauvegarder le fichier FITS
    hdu = fits.PrimaryHDU(data=data, header=header)
    hdu.writeto(filepath, overwrite=True)
    
    return str(filepath)


@pytest.fixture  
def invalid_dark_fits(temp_dir):
    """Crée un fichier FITS dark invalide (capot ouvert) pour les tests"""
    filepath = temp_dir / "invalid_dark.fit"
    
    # Créer données avec lumière parasite (valeurs élevées)
    data = np.random.normal(300, 100, (100, 100)).astype(np.uint16)
    data = np.clip(data, 0, 65535)
    
    # Ajouter quelques "étoiles" (pixels très brillants)
    data[25:27, 25:27] = 2000
    data[75:77, 75:77] = 1800
    
    # Créer en-tête FITS  
    header = fits.Header()
    header['IMAGETYP'] = 'dark'
    header['EXPTIME'] = 300.0
    header['CCD-TEMP'] = -15.0
    header['GAIN'] = 125.0
    header['INSTRUME'] = 'TestCamera'
    header['XBINNING'] = 1
    header['YBINNING'] = 1
    header['DATE-OBS'] = '2023-10-27T20:00:00'
    
    # Sauvegarder le fichier FITS
    hdu = fits.PrimaryHDU(data=data, header=header)
    hdu.writeto(filepath, overwrite=True)
    
    return str(filepath)


@pytest.fixture
def bias_fits(temp_dir):
    """Crée un fichier FITS bias pour les tests"""
    filepath = temp_dir / "bias.fit"
    
    # Créer données bias (très faibles valeurs)
    data = np.random.normal(50, 5, (100, 100)).astype(np.uint16)
    data = np.clip(data, 0, 65535)
    
    # Créer en-tête FITS
    header = fits.Header()
    header['IMAGETYP'] = 'bias'
    header['EXPTIME'] = 0.0
    header['CCD-TEMP'] = -15.0
    header['GAIN'] = 125.0
    header['INSTRUME'] = 'TestCamera'
    header['XBINNING'] = 1
    header['YBINNING'] = 1
    header['DATE-OBS'] = '2023-10-27T20:00:00'
    
    # Sauvegarder le fichier FITS
    hdu = fits.PrimaryHDU(data=data, header=header)
    hdu.writeto(filepath, overwrite=True)
    
    return str(filepath)


@pytest.fixture
def config_instance(temp_dir):
    """Instance Config pour les tests avec fichier temporaire"""
    config_file = temp_dir / "test_config.json"
    config = Config(str(config_file))
    return config


@pytest.fixture
def sample_dark_group(temp_dir):
    """Groupe de fichiers dark similaires pour tests de groupement"""
    files = []
    
    for i in range(3):
        filepath = temp_dir / f"dark_{i:02d}.fit"
        
        # Données similaires mais légèrement différentes
        data = np.random.normal(100 + i*2, 15, (50, 50)).astype(np.uint16)
        data = np.clip(data, 0, 65535)
        
        # En-têtes identiques (même groupe)
        header = fits.Header()
        header['IMAGETYP'] = 'dark'
        header['EXPTIME'] = 300.0
        header['CCD-TEMP'] = -15.0 + i*0.1  # Variation minime de température
        header['GAIN'] = 125.0
        header['INSTRUME'] = 'TestCamera'
        header['XBINNING'] = 1
        header['YBINNING'] = 1
        header['DATE-OBS'] = f'2023-10-27T20:{i:02d}:00'
        
        hdu = fits.PrimaryHDU(data=data, header=header)
        hdu.writeto(filepath, overwrite=True)
        files.append(str(filepath))
    
    return files


@pytest.fixture
def simulated_registered_sequence():
    """Model Siril's per-file outputs using the sequence object API."""
    from lib.siril import SirilSequence
    def create(directory, source_prefix, output_prefix, overrides=None):
        directory = Path(directory)
        sequence = SirilSequence.read(directory/f'{source_prefix}.seq')
        sequence.header[1] = output_prefix
        for image in sequence.images:
            original = image.filename
            image.filename = directory/f'{output_prefix}{image.number:0{int(sequence.header[5])}d}.fits'
            image.filename.symlink_to(original.resolve())
            for registration in image.registrations.values():
                registration.homography = np.array((overrides or {}).get(image.number, np.eye(3)), dtype=float)
        sequence.write(directory/f'{output_prefix}.seq')
    return create
