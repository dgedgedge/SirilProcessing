"""Astrométrie transactionnelle des poses sélectionnées et du stack final.

La sélection de qualité reste indépendante de la résolution du ciel. Voir
docs/scripts/lightProcess/filter/stacking/ASTROMETRY.md pour le repli global.
"""

from __future__ import annotations

import argparse
from copy import deepcopy
import json
import logging
from pathlib import Path
import shutil

import numpy as np
from astropy.io import fits
from astropy.wcs import NoConvergence, WCS

from lib.processor import processor
from lib.quality_filter import filter_registration_geometry
from lib.siril import Siril, SirilSequence
from lib.siril_api import SirilCommand, command
from lib.type_defs import JSONReport


class StackAstrometryProcessor(processor):
    """Essaie une solution complète ; recalcule sinon tout l'alignement stellaire.

    Les essais se font sur des copies physiques, jamais sur les sources. Une
    séquence partiellement résolue n'est pas publiée. Les erreurs d'astrométrie
    sont non bloquantes ; celles du recalcul stellaire restent fatales.
    """

    def __init__(self, siril: Siril) -> None:
        """Réutilise le service Siril de l'orchestrateur sans changer ses réglages."""
        self.siril = siril

    @classmethod
    def add_arguments(cls, parser: argparse.ArgumentParser) -> None:
        """Les options publiques restent déclarées par SessionStackingProcessor."""

    def _execute(self, directory: Path, operations: list[SirilCommand], name: str) -> None:
        """Exécute un lot isolé ; un retour False équivaut à un échec explicite."""
        if not self.siril.run_commands(
            [command('cd', directory), *operations, command('close')],
            directory, name=name,
        ):
            raise RuntimeError(f'Échec Siril : {name}')

    @staticmethod
    def _check_wcs(path: Path) -> None:
        """Exige un WCS céleste fini et inversible au centre du FITS."""
        header = fits.getheader(path)
        wcs = WCS(header, naxis=2)
        if not wcs.has_celestial:
            raise ValueError(f'Résolution absente : {path.name}')
        center = [[(header['NAXIS1'] - 1) / 2, (header['NAXIS2'] - 1) / 2]]
        world = wcs.all_pix2world(center, 0)
        try:
            back = wcs.all_world2pix(world, 0)
        except NoConvergence as error:
            raise ValueError(f'WCS non inversible : {path.name}') from error
        if not np.isfinite(world).all() or not np.allclose(back, center, atol=1e-3, rtol=0):
            raise ValueError(f'WCS invalide : {path.name}')

    @staticmethod
    def _rebase(sequence: SirilSequence, reference_number: int) -> None:
        """Exprime chaque homographie dans le repère de la référence choisie.

        Pour chaque canal, H'i = inverse(Href) @ Hi. Cette opération ne
        rééchantillonne aucun pixel et ne change aucune mesure de qualité.
        Elle s'applique au repli stellaire, dépourvu de distorsions SIP.
        """
        index = next((i for i, image in enumerate(sequence.images)
                      if image.number == reference_number), None)
        # Une pose exclue est absente d'une copie limitée aux poses retenues.
        if index is None:
            raise ValueError('La référence de qualité ne peut pas être alignée')
        reference = sequence.images[index]
        if not reference.included:
            raise ValueError('La référence de qualité ne peut pas être alignée')
        for layer in sequence.registration_layers:
            inverse = np.linalg.inv(reference.registration(layer).homography)
            for image in sequence.images:
                if image.included:
                    registration = image.registration(layer)
                    registration.homography = inverse @ registration.homography
        sequence.header[6] = str(index)

    def _sequence(self, path: Path, directory: Path, transform: str) -> JSONReport:
        """Tente SIP d'ordre 3 sur toutes les poses sélectionnées, sinon repli global.

        Le classement de référence utilise FWHM croissante, rondeur puis nombre
        d'étoiles décroissants, enfin numéro de fichier. Le résultat conserve
        le statut initial même après un repli réussi. Les numéros non contigus
        sont conservés ; Siril setref utilise la position à partir de 1.
        """
        selected = SirilSequence.read(path).selected_registration_copy()
        best = min(selected.images, key=lambda image: (
            image.registration().fwhm, -image.registration().roundness,
            -image.registration().number_of_stars, image.number,
        ))
        reference_number = best.number
        reference_index = list(selected.images).index(best)
        selected.header[6] = str(reference_index)
        # Aucune donnée d'astrométrie ou d'overlap antérieure n'est transférée.
        candidate = deepcopy(selected)
        candidate.path = directory / path.name
        for image in candidate.images:
            destination = directory / image.filename.name
            shutil.copy2(image.filename, destination)
            image.filename = destination
            image.source_path = None
        candidate.write()
        baseline = candidate.path.read_bytes()
        result: JSONReport = dict(
            status='pending', selected_count=len(selected.images),
            reference_number=reference_number,
            reference_quality=dict(fwhm=best.registration().fwhm,
                                   roundness=best.registration().roundness,
                                   nbstars=best.registration().number_of_stars),
            fallback=None, work_dir=str(directory),
        )
        try:
            self._execute(directory, [
                command('setref', candidate.name, reference_index + 1),
                command('seqplatesolve', candidate.name, '-force', '-nocache',
                        '-order=3', f'-disto={directory / "ps_distortion"}'),
            ], '04_astrometry')
            solved = SirilSequence.read(candidate.path)
            expected = {image.number for image in selected.images}
            if ({image.number for image in solved.images} != expected
                    or not all(image.included for image in solved.images)):
                raise ValueError('Résolution astrométrique partielle')
            for image in solved.images:
                self._check_wcs(image.filename)
                if WCS(fits.getheader(image.filename), naxis=2).sip is None:
                    raise ValueError(f'Distorsion SIP absente : {image.filename.name}')
            if not any(line.startswith('D') for line in solved.to_lines()):
                raise ValueError('Correction des distorsions absente de la séquence')
            # Les homographies astrométriques peuvent partager une inversion
            # vers le repère céleste. Contrôler la géométrie RELATIVE, sans
            # modifier les matrices que seqapplyreg doit réellement appliquer.
            diagnostic = deepcopy(solved)
            diagnostic.path = directory / 'geometry.seq'
            self._rebase(diagnostic, reference_number)
            geometry = filter_registration_geometry(diagnostic)
            if geometry['rejected']:
                raise ValueError('Géométrie astrométrique invalide')
            result.update(status='completed', geometry=geometry)
            accepted = solved
        except (RuntimeError, OSError, ValueError, np.linalg.LinAlgError) as error:
            logging.warning('Astrométrie initiale échouée : %s ; repli global par étoiles', error)
            result.update(status='failed', error=str(error), fallback='star_registration',
                          fallback_status='pending')
            # Recréer TOUTES les poses et la séquence précédant l'essai : ni
            # exclusion partielle ni en-tête WCS modifié ne survit au repli.
            for original, image in zip(selected.images, candidate.images):
                image.filename.unlink(missing_ok=True)
                shutil.copy2(original.filename, image.filename)
            candidate.path.write_bytes(baseline)
            self._execute(directory, [
                command('register', candidate.name, '-2pass', '-selected',
                        f'-transf={transform}'),
            ], '04_astrometry_fallback')
            accepted = SirilSequence.read(candidate.path).selected_registration_copy()
            if not {image.number for image in accepted.images} <= {
                image.number for image in selected.images
            }:
                raise ValueError('Le repli a réintroduit une pose non sélectionnée')
            self._rebase(accepted, reference_number)
            accepted.write()
            result['fallback_status'] = 'completed'
        # Publier seulement un résultat complet, une fois Siril fermé. replace
        # remplace les liens locaux sans jamais écrire dans leur cible source.
        for image in accepted.images:
            image.filename.replace(path.parent / image.filename.name)
        accepted.write(path)
        return result

    def _image(self, path: Path, directory: Path) -> JSONReport:
        """Résout le stack final sans retourner ses pixels ni perdre le stack en échec."""
        candidate = directory / 'solved.fits'
        result: JSONReport = dict(status='pending', work_dir=str(directory))
        try:
            self._execute(directory, [
                command('load', path), command('platesolve', '-force', '-noflip'),
                command('save', candidate),
            ], '06_final_astrometry')
            self._check_wcs(candidate)
            candidate.replace(path)
            result['status'] = 'completed'
        except (RuntimeError, OSError, ValueError) as error:
            result.update(status='failed', error=str(error))
            logging.warning('Résolution du stack final échouée ; stack conservé : %s', error)
        return result

    def post_process(
        self, input_path: Path, output_path: Path,
        args: argparse.Namespace | None = None,
    ) -> JSONReport:
        """Traite une séquence sélectionnée (.seq) ou le FITS empilé final.

        Parameters
        ----------
        input_path : Path
            Produit de travail à mettre à jour, jamais une image source.
        output_path : Path
            Audit JSON ; son nom sans suffixe est le répertoire isolé d'essai.
        args : argparse.Namespace, optional
            ``align_transform`` (affine par défaut) pour le repli stellaire.

        Returns
        -------
        JSONReport
            Issue astrométrique, référence et éventuel repli, ou échec final
            non bloquant. Les erreurs du repli sont enregistrées puis relancées.

        Examples
        --------
        ``StackAstrometryProcessor(siril).post_process(seq, work / 'astro.json')``
        """
        path = Path(input_path).absolute()
        report = Path(output_path).absolute()
        directory = report.with_suffix('')
        if path == report or path.is_relative_to(directory):
            raise ValueError("L'entrée ne doit pas appartenir au répertoire d'essai")
        if directory.exists():
            shutil.rmtree(directory)
        directory.mkdir(parents=True)
        try:
            if path.suffix == '.seq':
                runtime = self._get_args(args)
                result = self._sequence(
                    path, directory, getattr(runtime, 'align_transform', 'affine'),
                )
            else:
                result = self._image(path, directory)
        except (RuntimeError, OSError, ValueError, np.linalg.LinAlgError) as error:
            report.write_text(json.dumps(dict(status='failed', error=str(error)), indent=2) + '\n')
            raise
        report.write_text(json.dumps(result, indent=2, ensure_ascii=False) + '\n')
        return result
