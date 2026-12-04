"""Mode expérimental « champ stellaire » : amas sans nébulosité, rendu sans séparation.

Un amas stellaire sans nébuleuse ni grande galaxie dans le champ n'a pas de
fond diffus à traiter séparément : la séparation StarNet laisse le cœur non
résolu d'un globulaire dans la couche sans étoiles, et la recomposition le
traite alors comme une nébulosité. Ce mode rend l'image linéaire entière par
une seule courbe RGB globale (point noir commun, puis asinh lié à la
luminance), identique pour tous les pixels.

La détection combine le catalogue OpenNGC projeté par le WCS, la queue haute
de la couche sans étoiles rapportée à sa propre dispersion (un ciel sans
structure reste proche du bruit) et, pour un globulaire, la concentration de
la densité d'étoiles sur son empreinte. Les seuils sont
provisoires : ils viennent des mesures d'un seul lot de neuf cibles.
"""

from __future__ import annotations

import argparse
import functools
import logging
import math
from pathlib import Path

import numpy as np
from astropy.coordinates import SkyCoord
from astropy.io import fits
from astropy.wcs import WCS
from astropy.wcs.utils import pixel_to_skycoord, proj_plane_pixel_scales
from scipy.ndimage import gaussian_filter

from lib.annotation_catalog import AnnotationCatalog, SkyObject
from lib.auto_ghs import luminance
from lib.parameterized_component import ParameterizedComponent
from lib.star_rendering import (
    ASINH_REFINEMENTS, ASINH_STRENGTHS, VisibleStarWidening, clipping_metrics,
    color_drift, peak_visibility, stellar_peak_positions,
)
from lib.star_separation import validate_rgb
from lib.stretch_transfer import asinh_rgb
from lib.type_defs import JSONReport

LOGGER = logging.getLogger(__name__)

CLUSTER_TYPES = frozenset({'GCl', 'OCl'})
NEBULA_TYPES = frozenset({'RfN', 'EmN', 'HII', 'PN', 'SNR', 'Cl+N', 'Neb', 'DrkN'})
GALAXY_TYPES = frozenset({'G', 'GPair', 'GTrpl', 'GGroup'})
LARGE_GALAXY_ARCMIN = 3.  # Une galaxie plus grande impose le rendu en couches.
FOOTPRINT_SCALE = 1.5  # Rayon d'empreinte = 1,5 × demi-grand axe catalogue.
MIN_FOOTPRINT_ARCMIN = 1.
DENSITY_SMOOTHING = 2.  # Cellules de grille.
DENSITY_GRID_SIDE = 192  # Côté maximal de la grille de densité, comme les mesures GHS.
TAIL_BLOCK = 16  # Côté des blocs moyennés du fond sans étoiles, en pixels.
TAIL_QUANTILE = .99
TAIL_BORDER_FRACTION = .05  # Bords écartés de la mesure du fond.
TAIL_MIN_BLOCKS = 50
SHADOW_SIGMA = 2.8  # Point noir = médiane du ciel − 2,8 σ, comme l'autoétirement Siril.
CORE_FRACTION = .3  # Rayon du cœur contrôlé = 0,3 × demi-grand axe catalogue.
CORE_LOW_QUANTILE, CORE_HIGH_QUANTILE = .2, .95
CORE_SATURATION_LEVEL = .98  # Fraction du plafond de luminance.


@functools.lru_cache(maxsize=1)
def _catalogue() -> tuple[SkyObject, ...]:
    """Catalogue OpenNGC livré, lu une fois par processus."""
    return tuple(AnnotationCatalog.read())


def field_objects(header: fits.Header, shape: tuple[int, int]) -> tuple[list[JSONReport], JSONReport]:
    """Objets OpenNGC qui touchent le champ, en coordonnées des tableaux FITS.

    Un objet est retenu si sa distance au centre ne dépasse pas la
    demi-diagonale plus son demi-grand axe. x, y suivent l'indexation numpy
    data[y, x] (origine 0, sans retournement d'affichage) ; inside indique un
    centre dans l'image. radius_px est l'empreinte (FOOTPRINT_SCALE × demi-grand
    axe), None sans dimension cataloguée. Sans WCS céleste, la liste est vide
    et l'audit porte status='UNAVAILABLE'.
    """
    height, width = shape
    try:
        wcs = WCS(header, naxis=2).celestial
        if not wcs.has_celestial:
            return [], dict(status='UNAVAILABLE', reason='WCS céleste absent')
        center = pixel_to_skycoord((width - 1) / 2, (height - 1) / 2, wcs)
        corners = pixel_to_skycoord([0, width - 1, width - 1, 0],
                                    [0, 0, height - 1, height - 1], wcs)
        radius = float(center.separation(corners).deg.max())
        scale = float(np.mean(np.abs(proj_plane_pixel_scales(wcs)))) * 3600
        if not (math.isfinite(radius) and math.isfinite(scale) and scale > 0):
            raise ValueError('Empreinte céleste non finie')
    except (ValueError, KeyError) as error:
        return [], dict(status='UNAVAILABLE', reason=str(error))
    catalogue = _catalogue()
    coords = SkyCoord([obj.ra for obj in catalogue], [obj.dec for obj in catalogue], unit='deg')
    separation = center.separation(coords).deg
    margin = np.array([(obj.major_arcmin or 0) / 120 for obj in catalogue])
    near = np.flatnonzero(separation <= radius + margin)
    if near.size:
        x, y = wcs.all_world2pix(coords.ra.deg[near], coords.dec.deg[near], 0, quiet=True)
    else:
        x = y = np.array([])
    objects = []
    for index, column, row in zip(near, x, y):
        obj = catalogue[index]
        inside = bool(np.isfinite(column) and np.isfinite(row)
                      and 0 <= column < width and 0 <= row < height)
        objects.append(dict(
            name=obj.name, type=obj.object_type, messier=obj.messier,
            major_arcmin=obj.major_arcmin, magnitude=obj.magnitude,
            separation_deg=float(separation[index]), inside=inside,
            x=float(column) if inside else None, y=float(row) if inside else None,
            radius_px=(FOOTPRINT_SCALE * obj.major_arcmin * 30 / scale
                       if obj.major_arcmin else None),
        ))
    return objects, dict(status='SUCCESS', field_radius_deg=radius, pixel_scale_arcsec=scale,
                         touching=len(objects))


def principal_object(objects: list[JSONReport]) -> JSONReport | None:
    """Objet principal : Messier d'abord, puis le plus grand, puis le plus central."""
    inside = [obj for obj in objects if obj['inside']]
    if not inside:
        return None
    return min(inside, key=lambda obj: (not obj['messier'], -(obj['major_arcmin'] or 0),
                                        obj['separation_deg']))


def _footprint(objects: list[JSONReport], shape: tuple[int, int], stride: int) -> np.ndarray:
    """Union des disques d'empreinte des objets d'au moins 1′ sur la grille."""
    rows, columns = np.ogrid[0:shape[0]:stride, 0:shape[1]:stride]
    mask = np.zeros((rows.shape[0], columns.shape[1]), dtype=bool)
    for obj in objects:
        if obj['inside'] and obj['radius_px'] and obj['major_arcmin'] >= MIN_FOOTPRINT_ARCMIN:
            mask |= (columns - obj['x']) ** 2 + (rows - obj['y']) ** 2 <= obj['radius_px'] ** 2
    return mask


def background_tail(starless: np.ndarray, principal: JSONReport | None) -> JSONReport:
    """Queue haute du fond sans étoiles en unités de sa dispersion robuste.

    La luminance moyenne RGB, privée de TAIL_BORDER_FRACTION de chaque bord,
    est moyennée par blocs de TAIL_BLOCK pixels ; les blocs nuls (hors
    couverture) sont écartés. tail = (quantile TAIL_QUANTILE − médiane) /
    (1,4826 MAD) des blocs. Un ciel de bruit gaussien donne environ 2,3 ; une
    galaxie ou une nébuleuse forme une queue de plusieurs dizaines. Les blocs
    dont le centre est dans l'empreinte d'un amas principal sont exclus, pour
    que son cœur non résolu ne compte pas comme structure, sauf s'il en reste
    moins de TAIL_MIN_BLOCKS. tail vaut None si la dispersion est nulle ou si
    les blocs manquent. Ne dépend ni du niveau moyen ni du piédestal du ciel.
    """
    light = starless.mean(axis=0)
    height, width = light.shape
    margin = int(TAIL_BORDER_FRACTION * min(height, width))
    light = light[margin:height - margin, margin:width - margin]
    rows, columns = light.shape[0] // TAIL_BLOCK, light.shape[1] // TAIL_BLOCK
    if not rows or not columns:
        return dict(tail=None, block_count=0, cluster_excluded=False)
    blocks = light[:rows * TAIL_BLOCK, :columns * TAIL_BLOCK].reshape(
        rows, TAIL_BLOCK, columns, TAIL_BLOCK).mean(axis=(1, 3), dtype=np.float64)
    keep = blocks > 1e-6
    excluded = False
    if principal and principal['type'] in CLUSTER_TYPES and principal.get('radius_px'):
        centers_y = (np.arange(rows)[:, None] + .5) * TAIL_BLOCK + margin
        centers_x = (np.arange(columns)[None, :] + .5) * TAIL_BLOCK + margin
        outside = ((centers_x - principal['x']) ** 2 + (centers_y - principal['y']) ** 2
                   > principal['radius_px'] ** 2)
        if np.count_nonzero(keep & outside) >= TAIL_MIN_BLOCKS:
            keep &= outside
            excluded = True
    values = blocks[keep]
    if values.size < TAIL_MIN_BLOCKS:
        return dict(tail=None, block_count=int(values.size), cluster_excluded=excluded)
    center = float(np.median(values))
    spread = 1.4826 * float(np.median(np.abs(values - center)))
    high = float(np.quantile(values, TAIL_QUANTILE))
    return dict(tail=(high - center) / spread if spread > 0 else None,
                block_count=int(values.size), cluster_excluded=excluded,
                median=center, spread=spread, high=high, block=TAIL_BLOCK,
                quantile=TAIL_QUANTILE)


def density_concentration(
    stars: np.ndarray, objects: list[JSONReport], principal: JSONReport,
) -> float | None:
    """Densité moyenne de pics sur l'empreinte principale / moyenne hors empreintes.

    Les pics sont ceux de stellar_peak_positions sur la couche étoiles,
    comptés par cellule de grille puis lissés. La moyenne extérieure, et non
    la médiane, reste représentative d'un champ clairsemé où la plupart des
    cellules sont vides. None si l'empreinte ou le champ extérieur manque, ou
    si la densité extérieure est nulle.
    """
    stride = max(1, math.ceil(max(stars.shape[1:]) / DENSITY_GRID_SIDE))
    grid_shape = (-(-stars.shape[1] // stride), -(-stars.shape[2] // stride))
    rows, columns = stellar_peak_positions(stars)
    density = np.zeros(grid_shape)
    np.add.at(density, (np.minimum(rows // stride, grid_shape[0] - 1),
                        np.minimum(columns // stride, grid_shape[1] - 1)), 1)
    density = gaussian_filter(density, DENSITY_SMOOTHING)
    shape = (grid_shape[0] * stride, grid_shape[1] * stride)
    inside = _footprint([principal], shape, stride)[:grid_shape[0], :grid_shape[1]]
    outside = ~_footprint(objects, shape, stride)[:grid_shape[0], :grid_shape[1]]
    if not inside.any() or not outside.any():
        return None
    reference = float(density[outside].mean())
    return float(density[inside].mean() / reference) if reference > 0 else None


def detect_star_field(
    header: fits.Header, starless: np.ndarray, stars: np.ndarray, *,
    max_tail: float, min_concentration: float,
) -> JSONReport:
    """Décide si le champ est un amas seul, sans fond diffus à traiter à part.

    Critères, tous requis : objet principal GCl ou OCl ; aucune nébuleuse
    (NEBULA_TYPES) ni galaxie d'au moins LARGE_GALAXY_ARCMIN ne touche le
    champ ; queue du fond sans étoiles (background_tail) ≤ max_tail ; pour un globulaire,
    concentration de la densité d'étoiles ≥ min_concentration. Une mesure
    indisponible fait échouer son critère. Le rapport liste les motifs de refus
    dans reasons ; eligible vaut True si la liste est vide.
    """
    shape = starless.shape[1:]
    objects, audit = field_objects(header, shape)
    principal = principal_object(objects)
    reasons: list[str] = []
    if principal is None:
        reasons.append('aucun objet catalogué au centre dans le champ'
                       if audit['status'] == 'SUCCESS' else 'WCS indisponible')
    elif principal['type'] not in CLUSTER_TYPES:
        reasons.append(f"objet principal {principal['name']} de type {principal['type']}")
    nebulae = [obj['name'] + ' ' + obj['type'] for obj in objects if obj['type'] in NEBULA_TYPES]
    galaxies = [obj['name'] for obj in objects if obj['type'] in GALAXY_TYPES
                and (obj['major_arcmin'] or 0) >= LARGE_GALAXY_ARCMIN]
    if nebulae:
        reasons.append('nébuleuse dans le champ : ' + ', '.join(nebulae[:5]))
    if galaxies:
        reasons.append('grande galaxie dans le champ : ' + ', '.join(galaxies[:5]))
    tail = background_tail(starless, principal) if not reasons else None
    concentration = None
    if tail is not None:
        if tail['tail'] is None:
            reasons.append('fond sans étoiles non mesurable')
        elif tail['tail'] > max_tail:
            reasons.append(f"fond structuré : queue {tail['tail']:.1f} > {max_tail:g}")
        if not reasons and principal['type'] == 'GCl':
            concentration = density_concentration(stars, objects, principal)
            if concentration is None or concentration < min_concentration:
                reasons.append('concentration d’étoiles '
                               + ('non mesurable' if concentration is None
                                  else f'{concentration:.2f} < {min_concentration:g}'))
    return dict(
        eligible=not reasons, reasons=reasons, catalogue=audit, principal=principal,
        nebulae=nebulae, large_galaxies=galaxies,
        background_tail=tail,
        star_density_concentration=concentration,
        thresholds=dict(max_tail=max_tail, min_concentration=min_concentration,
                        large_galaxy_arcmin=LARGE_GALAXY_ARCMIN,
                        footprint_scale=FOOTPRINT_SCALE),
    )


def _core_metrics(light: np.ndarray, core: tuple[slice, slice, np.ndarray] | None,
                  ceiling: float) -> JSONReport | None:
    """Contraste relatif (P95−P20)/P95 et fraction saturée dans le disque du cœur."""
    if core is None:
        return None
    rows, columns, mask = core
    values = light[rows, columns][mask]
    high, low = np.quantile(values, (CORE_HIGH_QUANTILE, CORE_LOW_QUANTILE))
    return dict(contrast=float((high - low) / high) if high > 0 else 0.,
                saturated_fraction=float(np.mean(values >= CORE_SATURATION_LEVEL * ceiling)))


class StarFieldRenderer(ParameterizedComponent):
    """Rend un amas sans séparation par une seule courbe RGB globale.

    La courbe est un point noir commun aux trois canaux, suivi de asinh_rgb
    (lié à la luminance, sans renforcement des faibles niveaux, RGBBlend sous
    le plafond). La force la plus élevée est retenue sous quatre gardes :
    élargissement des étoiles visibles (mêmes groupes et limites que la
    couche étoiles), niveau médian du ciel rendu, contraste relatif du cœur
    de l'amas par rapport à l'entrée et fraction saturée du cœur.
    """

    default_mode = 'auto'
    default_sky_level = .10
    default_max_tail = 8.
    default_min_concentration = 2.
    default_core_contrast = .5
    default_core_saturation = .05

    @classmethod
    def get_prefix(cls) -> str:
        """Identifie le rendu expérimental des champs stellaires."""
        return 'star_field'

    @classmethod
    def add_arguments(cls, parser: argparse.ArgumentParser) -> None:
        """Déclare le mode, les seuils de détection et les gardes du rendu."""
        parser.add_argument(
            '--star-field', choices=('auto', 'off', 'force'), default=cls.default_mode,
            help=('Expérimental. auto : amas sans nébulosité rendu sans séparation '
                  'par une courbe globale ; off : toujours en couches ; force : '
                  'toujours sans séparation (défaut auto)'))
        parser.add_argument(
            '--star-field-sky-level', type=float, default=cls.default_sky_level,
            help='Niveau médian maximal du ciel rendu en champ stellaire (défaut 0,10)')
        parser.add_argument(
            '--star-field-max-tail', type=float, default=cls.default_max_tail,
            help=('Queue haute maximale du fond sans étoiles, (P99 − médiane) / dispersion '
                  'des blocs de 16 px ; un ciel sans structure vaut environ 2 à 3 (défaut 8)'))
        parser.add_argument(
            '--star-field-min-concentration', type=float, default=cls.default_min_concentration,
            help="Concentration minimale des étoiles d'un globulaire (défaut 2)")
        parser.add_argument(
            '--star-field-core-contrast', type=float, default=cls.default_core_contrast,
            help='Contraste relatif minimal du cœur rendu par rapport à l’entrée (défaut 0,5)')
        parser.add_argument(
            '--star-field-core-saturation', type=float, default=cls.default_core_saturation,
            help='Fraction maximale du cœur à la saturation (défaut 0,05)')

    @staticmethod
    def options(args: argparse.Namespace) -> argparse.Namespace:
        """Résout les défauts et refuse les seuils hors domaine."""
        parser = argparse.ArgumentParser(add_help=False)
        StarFieldRenderer.add_arguments(parser)
        options = argparse.Namespace(**{key: getattr(args, key, value) for key, value
                                       in vars(parser.parse_args([])).items()})
        for name, low, high in (('star_field_sky_level', 0, 1), ('star_field_max_tail', 0, math.inf),
                                ('star_field_core_contrast', 0, 1),
                                ('star_field_core_saturation', 0, 1),
                                ('star_field_min_concentration', 0, math.inf)):
            value = getattr(options, name)
            if not math.isfinite(value) or not low < value <= high:
                raise ValueError(f"{name.replace('_', '-')} hors de ]{low:g}, {high:g}]")
        return options

    @staticmethod
    def core_region(principal: JSONReport | None, shape: tuple[int, int],
                    ) -> tuple[slice, slice, np.ndarray] | None:
        """Disque du cœur : CORE_FRACTION × demi-grand axe autour du centre catalogue."""
        if not principal or not principal.get('radius_px') or principal.get('x') is None:
            return None
        radius = max(8., CORE_FRACTION * principal['radius_px'] / FOOTPRINT_SCALE)
        x, y = principal['x'], principal['y']
        top, bottom = max(0, int(y - radius)), min(shape[0], int(y + radius) + 1)
        left, right = max(0, int(x - radius)), min(shape[1], int(x + radius) + 1)
        if bottom - top < 4 or right - left < 4:
            return None
        rows, columns = np.ogrid[top:bottom, left:right]
        mask = (columns - x) ** 2 + (rows - y) ** 2 <= radius ** 2
        return slice(top, bottom), slice(left, right), mask

    @staticmethod
    def render(
        data: np.ndarray, principal: JSONReport | None, *, ceiling: float,
        channel_ceiling: float, max_widening: float, bright_max_widening: float,
        sky_level: float, core_contrast: float, core_saturation: float,
        color_mode: str = 'human',
    ) -> tuple[np.ndarray, JSONReport]:
        """Retient l'asinh global le plus fort sous les gardes du champ stellaire.

        data est le RGB linéaire entier dans [0,1]. Le point noir commun vaut
        max(0, médiane − SHADOW_SIGMA σ) de la luminance (σ = MAD normalisée) ;
        les canaux deviennent (x − b)/(1 − b), bornés à [0,1]. Les forces
        ASINH_STRENGTHS sont essayées jusqu'au premier refus, puis affinées par
        ASINH_REFINEMENTS moyennes géométriques ; sans essai admis, la force
        est divisée par deux jusqu'à 1. Un essai est admis si l'élargissement
        des étoiles faibles et moyennes reste ≤ max_widening, celui des
        brillantes ≤ bright_max_widening, la médiane de luminance rendue
        ≤ sky_level et, si le cœur est connu, si son contraste relatif reste
        ≥ core_contrast × celui de l'entrée et sa fraction saturée
        ≤ core_saturation. Une garde non mesurable n'est pas refusée.
        """
        validate_rgb(data)
        light = luminance(data, color_mode)
        median = float(np.median(light))
        sigma = 1.4826 * float(np.median(np.abs(light - median)))
        black = max(0., median - SHADOW_SIGMA * sigma)
        shifted = np.clip((data - black) / (1 - black), 0, 1).astype(np.float32)
        positions = stellar_peak_positions(shifted)
        guard = VisibleStarWidening(shifted, positions)
        core = StarFieldRenderer.core_region(principal, data.shape[1:])
        core_before = _core_metrics(luminance(shifted, color_mode), core, ceiling)
        trials: list[JSONReport] = []

        def attempt(strength: float) -> tuple[np.ndarray, JSONReport]:
            candidate = asinh_rgb(shifted, strength, ceiling, 1., color_mode,
                                  channel_ceiling).astype(np.float32)
            groups = guard.measure(candidate)
            ratios = [group['median_ratio'] for group in groups['groups']]
            measured = [ratio for ratio in ratios[:-1] if ratio is not None]
            widening, bright = (max(measured) if measured else None), ratios[-1]
            rendered_light = luminance(candidate, color_mode)
            sky = float(np.median(rendered_light))
            core_after = _core_metrics(rendered_light, core, ceiling)
            ratio = (None if core_after is None or not core_before['contrast']
                     else core_after['contrast'] / core_before['contrast'])
            accepted = ((widening is None or widening <= max_widening)
                        and (bright is None or bright <= bright_max_widening)
                        and sky <= sky_level
                        and (ratio is None or ratio >= core_contrast)
                        and (core_after is None
                             or core_after['saturated_fraction'] <= core_saturation))
            item = dict(strength=float(strength), widening=widening, bright_widening=bright,
                        sky_level=sky, core_contrast_ratio=ratio,
                        core_saturated_fraction=(None if core_after is None
                                                 else core_after['saturated_fraction']),
                        visible_count=peak_visibility(candidate, positions)['above_threshold'],
                        accepted=bool(accepted))
            trials.append(item)
            LOGGER.info('Champ stellaire : force %.4g ; élargissement %s / brillantes %s ; '
                        'ciel %.3f ; cœur %s ; %s', strength,
                        '?' if widening is None else f'{widening:.2f}',
                        '?' if bright is None else f'{bright:.2f}', sky,
                        '?' if ratio is None else f'{ratio:.2f}',
                        'admis' if accepted else 'refusé')
            return candidate, item

        best: tuple[np.ndarray, JSONReport] | None = None
        refused: float | None = None
        for strength in ASINH_STRENGTHS:
            result = attempt(strength)
            if not result[1]['accepted']:
                refused = strength
                break
            best = result
        stop_reason = 'strongest strength admissible' if refused is None else 'guard limit'
        if best is None:
            strength = ASINH_STRENGTHS[0]
            while best is None:
                strength = max(1., strength / 2)
                result = attempt(strength)
                if result[1]['accepted'] or strength == 1:
                    best = result
            stop_reason = 'reduced below grid' if best[1]['accepted'] else 'weakest strength'
        elif refused is not None:
            low, high = best[1]['strength'], refused
            for _ in range(ASINH_REFINEMENTS):
                middle = float(np.sqrt(low * high))
                result = attempt(middle)
                if result[1]['accepted']:
                    best, low = result, middle
                else:
                    high = middle
        rendered, chosen = best
        validate_rgb(rendered)
        return rendered, dict(
            method='common black point + global luminance-linked asinh + RGBBlend',
            render_mode='star_field', spatially_varying=False,
            black_point=dict(value=black, sky_median=median, sky_sigma=sigma,
                             shadow_sigma=SHADOW_SIGMA, formula='clip((x - b)/(1 - b), 0, 1)'),
            strength=chosen['strength'], ceiling=ceiling, channel_ceiling=channel_ceiling,
            color_mode=color_mode, limit_met=bool(chosen['accepted']), stop_reason=stop_reason,
            guards=dict(max_widening=max_widening, bright_max_widening=bright_max_widening,
                        sky_level=sky_level, core_contrast=core_contrast,
                        core_saturation=core_saturation),
            core=None if core is None else dict(
                center=[principal['x'], principal['y']],
                radius_px=float(max(8., CORE_FRACTION * principal['radius_px']
                                    / FOOTPRINT_SCALE)),
                before=core_before),
            trials=trials, candidate_count=int(positions[0].size),
            visibility=peak_visibility(rendered, positions),
            before=clipping_metrics(data), after=clipping_metrics(rendered),
            color=color_drift(data, rendered),
        )


def write_star_field_diagnostic(before: np.ndarray, after: np.ndarray, report: JSONReport,
                                destination: Path) -> None:
    """Écrit le cœur avant/après, une vue réduite et le détail des essais.

    L'entrée est montrée sous le même point noir avec un asinh de force 10
    (aperçu seulement) ; le rendu est affiché tel quel dans [0,1]. Le haut et
    le bas suivent l'affichage natif Siril.
    """
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure

    from lib.diagnostic_style import apply_dark_diagnostic_style
    from lib.render_exports import siril_display_planes

    height, width = after.shape[1:]
    core = report.get('core')
    x, y = (core['center'] if core else ((width - 1) / 2, (height - 1) / 2))
    half = int(min(256, max(64, 3 * (core['radius_px'] if core else 85))))
    top, left = max(0, int(y) - half), max(0, int(x) - half)
    window = (slice(None), slice(top, top + 2 * half), slice(left, left + 2 * half))
    black = report['black_point']['value']
    preview = asinh_rgb(np.clip((before[window] - black) / (1 - black), 0, 1), 10.,
                        report['ceiling'], 1., report['color_mode'])
    step = max(1, math.ceil(max(height, width) / 1200))
    figure = Figure(figsize=(18, 9))
    FigureCanvasAgg(figure)
    axes = figure.subplots(1, 3)
    for axis, image, title in (
        (axes[0], preview, 'Cœur — entrée, aperçu asinh 10'),
        (axes[1], after[window], f"Cœur — rendu retenu, force {report['strength']:.4g}"),
        (axes[2], after[:, ::step, ::step], 'Champ entier — rendu retenu'),
    ):
        axis.imshow(np.moveaxis(siril_display_planes(image), 0, -1), vmin=0, vmax=1)
        axis.set_title(title)
        axis.axis('off')
    guards = report['guards']
    lines = [
        f"Point noir commun {black:.5f} (ciel {report['black_point']['sky_median']:.5f} − "
        f"{SHADOW_SIGMA:g} σ) ; gardes : élargissement ≤ ×{guards['max_widening']:g}, "
        f"brillantes ≤ ×{guards['bright_max_widening']:g}, ciel ≤ {guards['sky_level']:g}, "
        f"contraste du cœur ≥ {guards['core_contrast']:g} × entrée, "
        f"cœur saturé ≤ {100 * guards['core_saturation']:g} %.",
    ]
    for item in report['trials']:
        def text(value: float | None, pattern: str) -> str:
            return '?' if value is None else format(value, pattern)
        lines.append(
            f"force {item['strength']:8.4g} : ×{text(item['widening'], '.2f')} / "
            f"brillantes ×{text(item['bright_widening'], '.2f')} ; ciel "
            f"{item['sky_level']:.3f} ; cœur {text(item['core_contrast_ratio'], '.2f')}, "
            f"saturé {text(item['core_saturated_fraction'], '.3f')} — "
            + ('admis' if item['accepted'] else 'refusé'))
    figure.suptitle('Champ stellaire — courbe globale unique, sans séparation', fontsize=16)
    figure.text(0.03, 0.02, '\n'.join(lines), fontsize=9, va='bottom', family='monospace')
    figure.subplots_adjust(top=0.9, bottom=0.05 + 0.022 * len(lines), wspace=0.05)
    destination.parent.mkdir(parents=True, exist_ok=True)
    apply_dark_diagnostic_style(figure)
    figure.savefig(destination, dpi=100, facecolor=figure.get_facecolor(), transparent=False)
    figure.clear()
