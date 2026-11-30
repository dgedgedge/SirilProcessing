"""Recadrage du stack final au rectangle couvert par toutes les poses alignées.

Après ``seqapplyreg -framing=min``, Siril recadre selon les transformations
projectives, mais une correction de distorsion astrométrique peut encore
laisser des bords vides (pixels à zéro) dans certaines poses. Le stack hérite
alors de lignes ou colonnes vides ou partiellement couvertes, que les étapes
suivantes (gradient, StarNet, mesures GHS) interprètent comme du signal.
Voir docs/scripts/lightProcess/filter/stacking/COVERAGE_CROP.md.
"""

from __future__ import annotations

import argparse
from collections.abc import Iterable
import logging
import os
from pathlib import Path
from typing import TypedDict

from astropy.io import fits
import numpy as np

from lib.processor import processor
from lib.siril import SirilSequence
from lib.type_defs import JSONReport

LOGGER = logging.getLogger(__name__)

# Largeur maximale, en pixels, des bandes de bord lues dans chaque pose. Le
# recadrage projectif de Siril a déjà retiré l'essentiel ; il ne reste que les
# résidus de distorsion, de quelques pixels. Une bande bornée évite de relire
# chaque pose en entier. Une zone vide plus profonde est signalée en erreur.
MAX_BORDER_BAND_PIXELS = 128
# Fraction maximale d'une dimension explorée, pour les très petites images.
MAX_BORDER_FRACTION = .25
# Marge ajoutée du côté d'un bord vide : rayon du noyau Lanczos-4,
# interpolation par défaut de Siril pour seqapplyreg. Les pixels interpolés à
# moins de 4 pixels d'une zone vide combinent des zéros et sont biaisés.
INTERPOLATION_MARGIN_PIXELS = 4


class BorderDepths(TypedDict):
    """Profondeur des zones vides contiguës au bord, par ligne ou colonne.

    Les tableaux sont indexés dans l'ordre des données FITS : ``first_row``
    donne, pour chaque colonne, le nombre de lignes vides depuis la ligne 0.
    """

    first_row: np.ndarray
    last_row: np.ndarray
    first_column: np.ndarray
    last_column: np.ndarray
    band: dict[str, int]


SIDES = ('first_row', 'last_row', 'first_column', 'last_column')


class StackCoverageCropper(processor):
    """Recadre le stack sur la zone couverte par toutes les poses empilées.

    Le moteur mesure, dans chaque pose alignée, les zones vides contiguës aux
    quatre bords (pixels nuls sur tous les canaux ou non finis), fait leur
    union sur toutes les poses, puis recadre le stack au plus grand rectangle
    qui les exclut, avec une marge d'interpolation. Les trous isolés à
    l'intérieur d'une pose ne sont pas des bords et n'entraînent aucun
    recadrage. Le stack est remplacé atomiquement ; les poses sont seulement lues.
    """

    @classmethod
    def add_arguments(cls, parser: argparse.ArgumentParser) -> None:
        """Aucune option : le recadrage suit automatiquement la couverture mesurée."""

    @staticmethod
    def frame_border_depths(path: Path) -> BorderDepths:
        """Mesure la profondeur des bords vides d'une pose alignée.

        Parameters
        ----------
        path : Path
            FITS 2D ou 3D (canaux, lignes, colonnes), lu par mémoire projetée.

        Returns
        -------
        BorderDepths
            Profondeur en pixels pour chaque position le long de chaque bord.
            Une position entièrement vide sur la bande vaut la largeur de bande.

        Raises
        ------
        ValueError
            Si le FITS n'est pas une image 2D ou 3D exploitable.
        OSError
            Si le fichier ne peut pas être lu.

        Examples
        --------
        >>> import tempfile
        >>> data = np.ones((20, 20), dtype=np.float32)
        >>> data[:, :2] = 0
        >>> with tempfile.TemporaryDirectory() as folder:
        ...     path = Path(folder) / 'frame.fits'
        ...     fits.writeto(path, data)
        ...     depths = StackCoverageCropper.frame_border_depths(path)
        >>> int(np.median(depths['first_column']))
        2
        """
        with fits.open(path, memmap=True) as hdul:
            data = hdul[0].data
            if data is None or data.ndim not in (2, 3) or min(data.shape[-2:]) < 2:
                raise ValueError(f'Image 2D ou 3D attendue : {path}')
            cube = data if data.ndim == 3 else data[None]
            height, width = cube.shape[-2:]
            row_band = max(1, min(MAX_BORDER_BAND_PIXELS, int(height * MAX_BORDER_FRACTION)))
            column_band = max(1, min(MAX_BORDER_BAND_PIXELS, int(width * MAX_BORDER_FRACTION)))

            def empty(block: np.ndarray) -> np.ndarray:
                """Pixels sans donnée : nuls sur tous les canaux, ou non finis."""
                values = np.asarray(block, dtype=np.float32)
                return (values == 0).all(axis=0) | ~np.isfinite(values).all(axis=0)

            bands = dict(
                first_row=empty(cube[:, :row_band, :]),
                last_row=empty(cube[:, height-row_band:, :])[::-1],
                first_column=empty(cube[:, :, :column_band]).T,
                last_column=empty(cube[:, :, width-column_band:]).T[::-1],
            )
        result: dict[str, object] = {}
        for side, band in bands.items():
            valid = ~band
            first_valid = valid.argmax(axis=0)
            result[side] = np.where(valid.any(axis=0), first_valid, band.shape[0]).astype(np.int64)
        result['band'] = dict(rows=row_band, columns=column_band)
        return result  # type: ignore[return-value]

    @classmethod
    def coverage_box(
        cls, frames: Iterable[Path],
    ) -> tuple[tuple[int, int], dict[str, int], dict[str, int]]:
        """Calcule le rectangle couvert par l'union des bords vides des poses.

        Parameters
        ----------
        frames : iterable of Path
            Poses alignées de même géométrie que le stack.

        Returns
        -------
        tuple
            Forme (lignes, colonnes) des poses ; pixels retirés par côté, marge
            comprise ; profondeur vide mesurée par côté, sans marge.

        Raises
        ------
        ValueError
            Sans pose, avec des géométries différentes, ou si une zone vide
            atteint la limite de la bande explorée.

        Notes
        -----
        Le rectangle rétrécit d'un pixel à la fois. Chaque pas avance le côté
        dont la plus grande part des positions, entre les deux côtés voisins,
        est encore vide : une colonne vide près d'un coin est retirée par le
        côté latéral, sans approfondir tout le bord haut ou bas. Le pas s'arrête
        quand plus aucune position comprise n'est vide ; la boucle est finie
        car chaque côté est borné par sa bande. La marge d'interpolation
        n'est ajoutée qu'aux côtés réellement vides.
        """
        union: dict[str, np.ndarray] = {}
        shape: tuple[int, int] | None = None
        band = None
        count = 0
        for path in frames:
            depths = cls.frame_border_depths(path)
            frame_shape = (len(depths['first_column']), len(depths['first_row']))
            if shape is not None and frame_shape != shape:
                raise ValueError(f'Géométrie différente des autres poses : {path}')
            shape, band = frame_shape, depths['band']
            for side in SIDES:
                union[side] = (depths[side] if side not in union
                               else np.maximum(union[side], depths[side]))
            count += 1
        if not count or shape is None or band is None:
            raise ValueError('Aucune pose alignée pour mesurer la couverture')
        height, width = shape
        limits = {side: band['rows'] if side.endswith('row') else band['columns']
                  for side in SIDES}
        removed = dict.fromkeys(SIDES, 0)
        while True:
            # Positions le long de chaque bord encore dans le rectangle courant.
            spans = dict(
                first_row=slice(removed['first_column'], width-removed['last_column']),
                last_row=slice(removed['first_column'], width-removed['last_column']),
                first_column=slice(removed['first_row'], height-removed['last_row']),
                last_column=slice(removed['first_row'], height-removed['last_row']),
            )
            shares = {side: float(np.mean(union[side][spans[side]] > removed[side]))
                      if union[side][spans[side]].size else 0. for side in SIDES}
            side = max(SIDES, key=lambda name: (shares[name], -removed[name]))
            if not shares[side]:
                break
            if removed[side] + 1 >= limits[side]:
                raise ValueError(
                    f'Bord vide au-delà de la bande explorée ({limits[side]} px) : {side}'
                )
            removed[side] += 1
        depth = dict(removed)
        cropped = {side: value + INTERPOLATION_MARGIN_PIXELS if value else 0
                   for side, value in removed.items()}
        if (cropped['first_row'] + cropped['last_row'] >= height
                or cropped['first_column'] + cropped['last_column'] >= width):
            raise ValueError('Aucune zone commune à toutes les poses')
        return shape, cropped, depth

    @staticmethod
    def crop_fits(path: Path, removed: dict[str, int]) -> tuple[int, int]:
        """Remplace atomiquement un FITS par sa découpe, WCS décalé.

        CRPIX1/CRPIX2 sont diminués du nombre de colonnes et lignes retirées
        au début ; les coefficients SIP, relatifs à CRPIX, restent valides.
        Les extensions (profil ICC…) sont conservées sans découpe.

        Returns
        -------
        tuple of int
            Nouvelle forme (lignes, colonnes).
        """
        temporary = path.with_name(path.name + '.coverage.tmp')
        with fits.open(path) as hdul:
            data = hdul[0].data
            rows = slice(removed['first_row'], data.shape[-2]-removed['last_row'])
            columns = slice(removed['first_column'], data.shape[-1]-removed['last_column'])
            header = hdul[0].header.copy()
            for key, offset in (('CRPIX1', removed['first_column']),
                                ('CRPIX2', removed['first_row'])):
                if key in header:
                    header[key] = float(header[key]) - offset
            cropped = np.ascontiguousarray(data[..., rows, columns])
            try:
                fits.HDUList([
                    fits.PrimaryHDU(cropped, header), *(hdu.copy() for hdu in hdul[1:]),
                ]).writeto(temporary, overwrite=True)
                os.replace(temporary, path)
            finally:
                temporary.unlink(missing_ok=True)
        return int(cropped.shape[-2]), int(cropped.shape[-1])

    def post_process(
        self, input_path: Path, output_path: Path,
        args: argparse.Namespace | None = None,
    ) -> JSONReport:
        """Recadre le stack ``output_path`` d'après la séquence alignée ``input_path``.

        Parameters
        ----------
        input_path : Path
            Séquence Siril ``.seq`` des poses empilées ; seules les poses
            incluses sont lues, une fois par fichier réel.
        output_path : Path
            Stack FITS, remplacé atomiquement s'il doit être recadré.
        args : argparse.Namespace, optional
            Inutilisé ; présent pour l'interface commune.

        Returns
        -------
        JSONReport
            ``status`` vaut ``cropped`` ou ``unchanged`` ; formes avant et
            après, pixels retirés par côté et profondeurs vides mesurées.

        Raises
        ------
        ValueError
            Géométrie incohérente entre poses et stack, ou couverture introuvable.
        OSError
            Lecture ou écriture impossible.
        """
        sequence = SirilSequence.read(input_path)
        frames, seen = [], set()
        for image in sequence.images:
            resolved = image.filename.resolve()
            if image.included and resolved not in seen:
                frames.append(resolved)
                seen.add(resolved)
        shape, removed, depth = self.coverage_box(frames)
        stack_shape = tuple(int(size) for size in fits.getdata(output_path).shape[-2:])
        if stack_shape != shape:
            raise ValueError(f'Stack {stack_shape} et poses {shape} de géométries différentes')
        report: JSONReport = dict(
            frame_count=len(frames), input_shape=list(shape), empty_border_depth=depth,
            removed_pixels=removed, interpolation_margin=INTERPOLATION_MARGIN_PIXELS,
            band_limit=MAX_BORDER_BAND_PIXELS, axes='FITS data order: rows then columns',
        )
        if not any(removed.values()):
            return dict(report, status='unchanged', output_shape=list(shape))
        output_shape = self.crop_fits(Path(output_path), removed)
        LOGGER.info('Stack recadré à la zone couverte : %s -> %s (retraits %s)',
                    shape, output_shape, removed)
        return dict(report, status='cropped', output_shape=list(output_shape))
