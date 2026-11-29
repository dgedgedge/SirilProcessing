"""Publication d'une pose sélectionnée sans construire de séquence ni empiler.

Voir docs/scripts/lightProcess/filter/stacking/SINGLE_EXPOSURE.md. Une copie
distincte protège la pose calibrée lors de la résolution finale ultérieure.
"""

from __future__ import annotations

import argparse
from pathlib import Path
import shutil

from astropy.io import fits

from lib.processor import processor
from lib.siril import Siril
from lib.siril_api import command
from lib.type_defs import JSONReport


class SingleExposureProcessor(processor):
    """Prépare une pose unique pour les traitements suivants, sans rééchantillonnage.

    Les images monochromes ou RGB sont copiées à l'identique ; les images CFA
    sont dématricées individuellement avec Siril. Aucune registration, séquence,
    pondération ou commande stack n'est exécutée.
    """

    def __init__(self, siril: Siril) -> None:
        """Réutilise le service Siril fourni par l'orchestrateur du stacking."""
        self.siril = siril

    @classmethod
    def add_arguments(cls, parser: argparse.ArgumentParser) -> None:
        """Aucune option utilisateur : la pose unique déclenche ce parcours automatiquement."""

    def post_process(
        self, input_path: Path, output_path: Path,
        args: argparse.Namespace | None = None,
    ) -> JSONReport:
        """Publie une copie FITS, avec dématriçage individuel si nécessaire.

        Parameters
        ----------
        input_path : Path
            Pose calibrée conservée, jamais modifiée.
        output_path : Path
            Image transmise à la suite, distincte de l'entrée.
        args : argparse.Namespace, optional
            ``single_exposure_work_dir`` fixe le répertoire de travail interne.
            Par défaut, utiliser ``single_exposure`` près de la sortie.

        Returns
        -------
        JSONReport
            Sortie publiée et indication du dématriçage effectué. Les erreurs
            Siril ou d'E/S restent fatales et ne publient pas de candidat invalide.
        """
        source, destination = Path(input_path).resolve(), Path(output_path).absolute()
        if source == destination.resolve():
            raise ValueError('La sortie doit être distincte de la pose calibrée')
        directory = Path(getattr(
            args, 'single_exposure_work_dir', destination.parent / 'single_exposure',
        )).absolute()
        directory.mkdir(parents=True, exist_ok=True)
        candidate = directory / 'single_image.fits'
        if source == candidate.resolve():
            raise ValueError('Le candidat ne doit pas remplacer la pose calibrée')
        candidate.unlink(missing_ok=True)
        header = fits.getheader(source)
        cfa = header.get('NAXIS') == 2 and str(header.get('BAYERPAT', '')).strip() in (
            'RGGB', 'BGGR', 'GRBG', 'GBRG',
        )
        if cfa:
            staged = directory / 'input.fits'
            if staged.resolve() == source:
                raise ValueError('La copie de travail doit être distincte de la source')
            staged.unlink(missing_ok=True)
            shutil.copy2(source, staged)
            candidate = directory / 'rgb_input.fits'
            candidate.unlink(missing_ok=True)
            if not self.siril.run_commands([
                command('cd', directory),
                command('calibrate_single', staged.name, '-debayer', '-prefix=rgb_'),
                command('close'),
            ], directory, name='single_exposure'):
                raise RuntimeError('Échec du dématriçage de la pose unique')
            result_header = fits.getheader(candidate)
            if result_header.get('NAXIS') != 3 or result_header.get('NAXIS3') != 3:
                raise ValueError('Le dématriçage individuel ne produit pas une image RGB')
        else:
            shutil.copy2(source, candidate)
        destination.parent.mkdir(parents=True, exist_ok=True)
        candidate.replace(destination)
        return dict(status='completed', input_image=str(source),
                    output_image=str(destination), debayered=cfa, stacking_skipped=True)
