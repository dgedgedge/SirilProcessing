"""Classe les rendus par contraste utile, bosses lissées et compression brillante.

Les mesures restent relatives à une entrée fixe. Aucun numéro d'essai ni nom
d'objet n'intervient. Voir docs/scripts/postProcess/ghs-histogram-shape.md.
"""

from __future__ import annotations

import argparse
import math

import numpy as np

from lib.parameterized_component import ParameterizedComponent
from lib.type_defs import JSONReport
from lib.ghs_weak_structure import WeakStructureQuality, WeakStructureEvaluator

DEFAULT_CNR_FLOOR = .9
DEFAULT_TAIL_BONUS = .1
DEFAULT_REFERENCE_WEIGHT = 1.
# Séparation objet-ciel visée, en intensité [0,1] : niveau médian du corps de
# l'objet détecté au-dessus du ciel. Heuristique de rendu, sans valeur photométrique.
DEFAULT_OBJECT_TARGET = .1
OBJECT_VISIBILITY_WEIGHT = .5
# Visibilité minimale de l'objet (progress d'object_visibility, [0,1]) exigée
# du rendu de forme. Choisie par l'utilisateur d'après le jugement visuel de
# rendus : 0,09 inacceptable, 0,46 un peu sombre, 0,78 acceptable. Au-dessous,
# la recherche continue sur ce seul objectif ; 0 désactive l'exigence.
DEFAULT_OBJECT_MINIMUM = .75
# Coût, par doublement du bruit du ciel, d'une séparation très supérieure à la
# cible. Faible à dessein : il départage des candidats de qualité quasi égale.
# Au-delà de 0,05, un gain net de contraste/bruit serait sacrifié.
OVERSHOOT_NOISE_WEIGHT = .02
# Sans objet mesurable, un doublement du contraste diffus suffit au bonus d'ouverture.
VISIBILITY_WEIGHT = .2
SHAPE_WEIGHT = .5
BRIGHT_WEIGHT = .5
# Une bosse nouvelle de 0,1 dex coûte 0,5 point ; la queue rare est exclue.
RISE_SCALE_DEX = .1
RISE_WEIGHT = .5
CNR_DEFICIT_WEIGHT = 2.
# Un GHS n'est pas un débruitage : écraser les variations du ciel au-delà
# d'un facteur deux dégrade aussi les détails faibles de cette région et
# découpe les nébuleuses sur un fond moucheté.
MIN_SKY_NOISE_GAIN = .5
SKY_COMPRESSION_WEIGHT = 2.
# Sous ce bruit de ciel, relatif à l'entrée, un fond plus sombre vient d'une
# compression du ciel : son bonus décroît proportionnellement.
BACKGROUND_FULL_NOISE_GAIN = .7
# Prominence relative au sommet du pic, après lissage local des effectifs.
INITIAL_PEAK_RISE_SCALE = .1
INITIAL_PEAK_WEIGHT = .5
# Coût par doublement de la largeur du pic initial (chute à 10 % du sommet) :
# un pic étalé est un ciel plus bruité et une première pente affaiblie. Entre
# 0,05 et 0,2 le choix varie peu ; au-delà l'ouverture de l'objet est sacrifiée.
PEAK_WIDTH_WEIGHT = .1
# Élargissement maximal du pic initial avant la recherche finale, qui ne peut
# plus le resserrer : par l'égalisation seule, puis cumulé à la présentation.
# Un pic déjà élargi par l'expansion linéaire garde une marge relative à l'entrée.
EQUALIZATION_PEAK_LIMIT = 1.5
PRESENTATION_PEAK_LIMIT = 2.25
PRESENTATION_PEAK_MARGIN = 1.15
PEAK_WIDTH_REJECTION = 'initial peak widened'
# Niveau à 0,8 : part du bonus acquise par la portée du support, puis niveau
# log10 sous lequel la progression lointaine est nulle.
LEVEL_REACH_SHARE = .15
LEVEL_FLOOR_LOG10 = -3.
# Saturation du canal le plus lumineux : libre sous 0,05 % des pixels actifs,
# coût maximal à cinq fois cette part.
SATURATION_LEVEL = .995
SATURATION_LIMIT = .0005
SATURATION_WEIGHT = .5
# Disque ou bras étendus, hors corps lumineux : séparation visée au-dessus du
# ciel et CNR par cellule de la référence donnant tout le poids du bonus.
EXTENDED_TARGET = .05
EXTENDED_WEIGHT = .3
EXTENDED_FULL_CNR = 2.
# Faible émission reliée au corps (1,1–3 sigma du plan de ciel) : séparation
# visée, poids, et significativité de la médiane de référence donnant tout le
# poids. Moitié de la cible des parties étendues : plus faible par nature.
LINKED_FAINT_TARGET = .025
LINKED_FAINT_WEIGHT = .2
LINKED_FAINT_FULL_SIGNIFICANCE = 3.
# Ciel au noir : part de pixels actifs sous DARK_LEVEL (ghs_final_stretch)
# tolérée au-dessus de celle de l'entrée de la recherche, puis excès donnant
# toute la pénalité.
DARK_FREE_EXCESS = .02
DARK_FULL_EXCESS = .1
DARK_WEIGHT = 1.
HARD_SHAPE_REASONS = frozenset((
    'unmeasurable histogram shape', 'histogram peak displacement',
    'histogram shoulder lost', 'histogram shoulder advance',
    'histogram slope sign inversion',
))
# Tolérance d'aggravation du creux intermodal : 2 % du sommet local. Au-delà,
# une seconde bosse sombre est visible sur l'histogramme.
MAX_LOW_LIGHT_MODE_EXCESS = .02
LOW_LIGHT_MODE_REJECTION = 'new low-light histogram mode'
QUALITY_SELECTION_POLICY = 'weak_structure_background_cnr_shape_dark_modes'


class HistogramRenderQuality(ParameterizedComponent):
    """Composant de mesure sans transformation d'image ni position de pic imposée."""

    @classmethod
    def get_prefix(cls) -> str:
        """Identifie les options du classement indépendant des moteurs GHS."""
        return 'ghs_render_quality'

    @classmethod
    def add_arguments(cls, parser: argparse.ArgumentParser) -> None:
        """Déclare le seuil de suffisance et le bonus borné des objectifs lumineux."""
        WeakStructureQuality.add_arguments(parser)
        parser.add_argument('--ghs-quality-cnr-floor', type=float, default=DEFAULT_CNR_FLOOR,
                            help='Début de pénalité contraste/bruit en piecewise '
                                 '(défaut 0,9 ; ]0,1])')
        parser.add_argument('--ghs-quality-reference-weight', type=float, default=DEFAULT_REFERENCE_WEIGHT,
                            help='Poids du niveau logarithmique à 0,8 (défaut 1 ; [0,10])')
        parser.add_argument('--ghs-quality-object-target', type=float, default=DEFAULT_OBJECT_TARGET,
                            help="Séparation visée entre l'objet détecté et le ciel, en intensité "
                                 '(défaut 0,1 ; [0,1] ; 0 mesure le diffus global)')
        parser.add_argument('--ghs-quality-object-minimum', type=float, default=DEFAULT_OBJECT_MINIMUM,
                            help="Visibilité minimale de l'objet détecté exigée du rendu "
                                 '(défaut 0,75 ; [0,1] ; 0 désactive)')
        parser.add_argument('--ghs-quality-tail-bonus', type=float, default=DEFAULT_TAIL_BONUS,
                            help='Bonus maximal de la queue à 0,875 '
                                 '(défaut 0,1 ; [0,1])')

    @staticmethod
    def validate_options(args: argparse.Namespace) -> None:
        """Refuse les réglages non finis, booléens ou hors de leur domaine."""
        WeakStructureQuality.validate_sigma(getattr(args, 'ghs_weak_sigma', WeakStructureQuality.WEAK_SIGMA))
        reference_weight = getattr(args, 'ghs_quality_reference_weight', DEFAULT_REFERENCE_WEIGHT)
        if (isinstance(reference_weight, (bool, np.bool_)) or not math.isfinite(reference_weight)
                or not 0 <= reference_weight <= 10):
            raise ValueError('ghs-quality-reference-weight hors domaine')
        for name, default, lower_open in (
            ('ghs_quality_cnr_floor', DEFAULT_CNR_FLOOR, True),
            ('ghs_quality_tail_bonus', DEFAULT_TAIL_BONUS, False),
            ('ghs_quality_object_target', DEFAULT_OBJECT_TARGET, False),
            ('ghs_quality_object_minimum', DEFAULT_OBJECT_MINIMUM, False),
        ):
            value = getattr(args, name, default)
            if (isinstance(value, (bool, np.bool_)) or not math.isfinite(value)
                    or value > 1 or value < 0 or (lower_open and value == 0)):
                raise ValueError(name.replace('_', '-')+' hors domaine')

    @staticmethod
    def object_progress(profile: JSONReport) -> float | None:
        """Lit la visibilité de l'objet d'un profil noté, sans en inventer.

        Parameters
        ----------
        profile : JSONReport
            Profil enrichi par attach.

        Returns
        -------
        float or None
            progress d'object_visibility, dans [0,1] ; None si la qualité ou
            l'objet ne sont pas mesurables : aucune exigence ne s'applique alors.
        """
        visibility = (profile.get('render_quality') or {}).get('object_visibility') or {}
        return float(visibility['progress']) if visibility.get('available') else None

    @classmethod
    def object_floor_rank(cls, profile: JSONReport, minimum: float) -> tuple:
        """Classe un rendu quand la visibilité minimale n'est pas encore atteinte.

        Les rendus qui atteignent minimum passent devant et se départagent par
        histogram_selection_key, comme la recherche de qualité ; les autres se
        départagent par leur visibilité. Un rendu non sûr ou sans mesure
        d'objet est dernier.

        Parameters
        ----------
        profile : JSONReport
            Profil enrichi par attach.
        minimum : float
            Visibilité exigée, dans ]0,1].

        Returns
        -------
        tuple
            Clé comparable entre profils notés de la même recherche.
        """
        from lib.ghs_histogram_shape import histogram_selection_key

        key = histogram_selection_key(profile)
        progress = cls.object_progress(profile)
        if not key[0] or progress is None:
            return (0, (-math.inf,))
        if progress >= minimum:
            return (2, key)
        return (1, (progress,))

    @staticmethod
    def hard_shape_rejections(profile: JSONReport) -> list[str]:
        """Retourne les refus obligatoires de forme et de modes sombres.

        Les anciens audits sans garde de modes restent lisibles. Les pénalités
        continues de ratios et de contraste ne sont pas des refus structurels.
        """
        reasons = [reason for reason in profile.get('shape_preservation', {}).get('rejections', [])
                   if reason in HARD_SHAPE_REASONS or reason == LOW_LIGHT_MODE_REJECTION]
        reasons.extend(profile.get('low_light_mode_guard', {}).get('rejections', []))
        return list(dict.fromkeys(reasons))

    @staticmethod
    def low_light_mode_guard(reference: JSONReport, candidate: JSONReport) -> JSONReport:
        """Refuse une aggravation intermodale supérieure à 2 % du sommet.

        Parameters
        ----------
        reference, candidate : JSONReport
            Profils portant low_light_modes, produit sans spline par
            piecewise_histogram_profile. La référence reste fixe pendant la
            recherche ; les bosses natives sont admises à la tolérance additive.

        Returns
        -------
        JSONReport
            Audit indépendant avec fractions, seuil et motifs de rejet.
            Les anciens rapports sans mesure restent explicitement non certifiés.

        Raises
        ------
        ValueError
            Mesure déclarée exploitable mais non finie ou hors [0,1].
        """
        def measured(profile: JSONReport) -> float | None:
            """Lit une mesure exploitable sans assimiler son absence à zéro."""
            modes = profile.get('low_light_modes') or {}
            value = modes.get('prominence_fraction')
            if value is None or not modes.get('measurable'):
                return None
            if not math.isfinite(value) or not 0 <= value <= 1:
                raise ValueError('Proéminence des modes sombres GHS invalide')
            return float(value)

        first, last = measured(reference), measured(candidate)
        excess = max(0., last-first) if first is not None and last is not None else None
        rejected = excess is not None and excess > MAX_LOW_LIGHT_MODE_EXCESS+1e-12
        return dict(
            measurable=excess is not None, reference_prominence_fraction=first,
            prominence_fraction=last, excess_prominence_fraction=excess,
            maximum_excess=MAX_LOW_LIGHT_MODE_EXCESS,
            achieved=not rejected if excess is not None else None,
            rejections=[LOW_LIGHT_MODE_REJECTION] if rejected else [],
        )

    @staticmethod
    def initial_peak_ratio(reference: JSONReport, candidate: JSONReport) -> float | None:
        """Rapporte la largeur du pic initial à celle de la référence.

        Lit initial_peak.fall_width, distance en intensité du sommet à 10 % de
        chute. Une largeur absente donne None ; une largeur non finie ou non
        positive lève ValueError.
        """
        widths = [(item.get('initial_peak') or {}).get('fall_width')
                  for item in (reference, candidate)]
        if any(width is None for width in widths):
            return None
        if not all(math.isfinite(width) and width > 0 for width in widths):
            raise ValueError('Largeur du pic initial GHS invalide')
        return widths[1]/widths[0]

    @classmethod
    def presentation_peak_rejections(
        cls, reference: JSONReport, entry: JSONReport, candidate: JSONReport,
    ) -> list[str]:
        """Refuse une présentation élargissant le pic au-delà du cumul permis.

        reference est la forme avant égalisation, entry l'image reçue par la
        présentation. Le refus demande que le pic dépasse à la fois
        PRESENTATION_PEAK_LIMIT fois la référence et PRESENTATION_PEAK_MARGIN
        fois l'entrée : l'identité reste admise. Sans mesure, aucun refus.
        """
        total = cls.initial_peak_ratio(reference, candidate)
        step = cls.initial_peak_ratio(entry, candidate)
        widened = (total is not None and total > PRESENTATION_PEAK_LIMIT
                   and (step is None or step > PRESENTATION_PEAK_MARGIN))
        return [PEAK_WIDTH_REJECTION] if widened else []

    @staticmethod
    def level_progress(floor: JSONReport) -> float:
        """Mesure dans [0,1] la progression vers l'effectif visé à 0,8.

        Sans support jusqu'à 0,8, seule la portée du support compte, jusqu'à
        LEVEL_REACH_SHARE ; aucun niveau n'est extrapolé. Ensuite, la moitié du
        reste suit le logarithme de l'effectif depuis LEVEL_FLOOR_LOG10, pour
        guider un rendu encore lointain, et l'autre log10(1+N), qui prime près
        de la cible. Un seuil nul ou une mesure absente donne 0. Une cible sous
        10**LEVEL_FLOOR_LOG10 n'a pas de part lointaine.
        """
        target = floor.get('minimum_count', 0.)
        if not target > 0:
            return 0.
        prediction, goal = floor.get('predicted_log10_count'), math.log10(target)
        if prediction is None or not floor.get('reference_covered'):
            end = floor.get('support_end')
            if end is None:
                return 0.
            if not math.isfinite(end):
                raise ValueError('Portée du niveau GHS non finie')
            return LEVEL_REACH_SHARE*min(1., max(0., end)/.8)
        if prediction >= goal:
            return 1.
        far = (min(1., max(0., (prediction-LEVEL_FLOOR_LOG10)/(goal-LEVEL_FLOOR_LOG10)))
               if goal > LEVEL_FLOOR_LOG10 else 0.)
        near = math.log10(1+10**prediction)/math.log10(1+target)
        return LEVEL_REACH_SHARE+(1-LEVEL_REACH_SHARE)*(far+near)/2

    @staticmethod
    def middle_rise(profile: JSONReport) -> float | None:
        """Mesure la remontée maximale depuis la sortie du pic à 80 % du support.

        Retourne des dex, indépendamment de N et de la hauteur globale. Une
        forme absente reste None ; les fluctuations de la queue sont ignorées.
        """
        shape = profile.get('shape')
        if not shape or not shape.get('log_density'):
            return None
        values = np.asarray(shape['log_density'], dtype=float)
        if values.ndim != 1 or not np.isfinite(values).all():
            raise ValueError('Enveloppe de qualité invalide')
        coordinates = np.linspace(0, 1, values.size)
        values = values[coordinates <= .8]
        if not values.size:
            return None
        return float(np.max(values-np.minimum.accumulate(values)))

    @staticmethod
    def sample_measure(
        reference_light: np.ndarray, image: np.ndarray, thresholds: JSONReport, color_mode: str,
        *, weak_sigma: float = WeakStructureQuality.WEAK_SIGMA,
        weak_evaluator: WeakStructureEvaluator | None = None,
    ) -> JSONReport:
        """Mesure vite les régions fixes d'une grille spatiale, jamais d'un sondage trié.

        Parameters
        ----------
        reference_light : numpy.ndarray
            Luminosité 2D de l'entrée, aux mêmes coordonnées que image.
        image : numpy.ndarray
            RGB spatial CPU, avant toute recomposition, normalisé sur [0,1].
        thresholds : JSONReport
            Seuils figés sky/diffuse_low/diffuse_high/bright de cette phase.
        color_mode : str
            Mode human ou even partagé avec le moteur GHS.
        weak_sigma : float
            Seuil faible connecté en unités de bruit, entre 1 et 3 inclus.
        weak_evaluator : WeakStructureEvaluator or None
            Instance conservant les masques de cette référence pendant la phase.

        Returns
        -------
        JSONReport
            Médianes du ciel/diffus, bruit MAD des différences voisines et
            contrastes brillants, dans les mêmes unités que measure du finaliseur.
            Moins de 32 pixels/paires donne None, pas un contraste ou bruit nul.
        """
        from lib.auto_ghs import luminance
        from lib.ghs_final_stretch import MIN_REGION_PIXELS

        light = luminance(image, color_mode)
        if reference_light.shape != light.shape or light.ndim != 2:
            raise ValueError('Grille spatiale de qualité incompatible')
        sky = (reference_light > 1e-6) & (reference_light <= thresholds['sky'])
        diffuse = ((reference_light >= thresholds['diffuse_low'])
                   & (reference_light <= thresholds['diffuse_high']))
        bright = reference_light >= thresholds['bright']
        result: JSONReport = {}
        for name, mask in (('sky', sky), ('diffuse', diffuse)):
            result[name+'_median'] = (float(np.median(light[mask]))
                                     if np.count_nonzero(mask) >= MIN_REGION_PIXELS else None)
        pairs = sky[:, 1:] & sky[:, :-1]
        result['noise'] = None
        if np.count_nonzero(pairs) >= MIN_REGION_PIXELS:
            differences = (light[:, 1:]-light[:, :-1])[pairs]
            result['noise'] = float(
                1.4826*np.median(abs(differences-np.median(differences)))/math.sqrt(2),
            )
        result['highlight_contrast'] = None
        if np.count_nonzero(bright) >= MIN_REGION_PIXELS:
            low, high = np.percentile(light[bright], [10, 90])
            result['highlight_contrast'] = float((high-low)/(high+low+1e-12))
        result['local_contrast'] = None
        pairs = bright[:, 1:] & bright[:, :-1]
        if np.count_nonzero(pairs) >= MIN_REGION_PIXELS:
            delta = (light[:, 1:]-light[:, :-1])[pairs]
            total = (light[:, 1:]+light[:, :-1])[pairs]
            result['local_contrast'] = float(np.median(abs(delta)/np.maximum(total, 1e-12)))
        from lib.ghs_weak_structure import WeakStructureQuality
        result['weak_structure'] = WeakStructureQuality.measure(
            reference_light, light, weak_sigma=weak_sigma, evaluator=weak_evaluator,
        )
        return result

    @classmethod
    def attach(
        cls, profile: JSONReport, before: JSONReport, after: JSONReport,
        reference_shape: JSONReport, *, bright_retention: float,
        cnr_floor: float = DEFAULT_CNR_FLOOR, tail_bonus: float = DEFAULT_TAIL_BONUS,
        composite_before: JSONReport | None = None, composite_after: JSONReport | None = None,
        estimated: bool = False, reference_weight: float = DEFAULT_REFERENCE_WEIGHT,
        object_target: float = DEFAULT_OBJECT_TARGET,
    ) -> JSONReport:
        """Ajoute un score plafonné et ses composantes, sans modifier les mesures.

        Parameters
        ----------
        profile, reference_shape : JSONReport
            Profil candidat après BP et référence de forme immuable.
        before, after : JSONReport
            Mesures du fond, sur les mêmes masques : sky_median, diffuse_median,
            noise, highlight_contrast et local_contrast. Une référence non
            mesurable ne permet pas de certifier la qualité.
        bright_retention : float
            Conservation brillante demandée, éventuellement adaptée à la population.
        cnr_floor, tail_bonus : float
            Début de pénalité du contraste/bruit et bonus maximal de la queue à 0,875.
        reference_weight : float
            Poids maximal du niveau à 0,8, de 0 à 10, 1 par défaut.
        object_target : float
            Séparation objet-ciel donnant tout le bonus de visibilité ; 0 le
            mesure sur le diffus global P75-P95, comme sans objet détecté.
        composite_before, composite_after : JSONReport or None
            Mesures de fusion ; leur compression brillante est aussi pénalisée.
        estimated : bool
            True pour une estimation spatiale, False pour le champ entier.

        Returns
        -------
        JSONReport
            Copie enrichie de render_quality, y compris les contributions du
            score. Le bonus contraste/bruit sature à 100 % ; le bonus de
            visibilité croît jusqu'à la séparation visée de l'objet détecté ou,
            sans objet mesurable, jusqu'au doublement de la séparation diffus/ciel.
            Au-delà de cette séparation, ou de celle de l'entrée si elle est
            supérieure, le bruit ajouté au ciel coûte continûment : nul à la
            cible, il croît avec le dépassement et le logarithme du bruit.
            Le niveau à 0,8, mesuré sur le canal le plus lumineux, progresse
            depuis la portée du support (voir level_progress). La saturation
            de ce canal au-delà de SATURATION_LIMIT est pénalisée. Le disque ou
            les bras étendus ajoutent un bonus distinct, pondéré par leur CNR
            dans la référence : un objet noyé dans le bruit n'est pas ouvert.
            Si reference_shape porte search_entry_fallback, rien ne borne
            l'ouverture depuis l'égalisation : ce bonus est alors multiplié par
            cible/séparation au-delà de la séparation visée, et nul si l'objet
            n'est pas mesurable. Un pic initial plus large que celui de la
            référence coûte continûment, en logarithme du rapport des largeurs ;
            une largeur absente reste None et ne coûte rien.
            Les seuils à 0,8 et 0,875 ne sont jamais des priorités absolues.
            Un creux nouveau avant le pic et l'écrasement des variations du
            ciel sont pénalisés, et le bonus d'un fond plus sombre décroît avec
            cet écrasement ; une mesure de creux absente reste None.
            La remontée près du pic est mesurée sans la spline du corps et
            pénalisée relativement à celle de la même référence fixe. Une
            seconde bosse sombre significative relève en plus d’un rejet
            obligatoire, consigné dans low_light_mode_guard indépendamment du score.
        """
        cls.validate_options(argparse.Namespace(ghs_quality_cnr_floor=cnr_floor,
                                              ghs_quality_tail_bonus=tail_bonus,
                                              ghs_quality_reference_weight=reference_weight,
                                              ghs_quality_object_target=object_target))
        if not math.isfinite(bright_retention) or not 0 < bright_retention <= 1:
            raise ValueError('Conservation brillante de qualité invalide')
        result = dict(profile)
        result['low_light_mode_guard'] = cls.low_light_mode_guard(reference_shape, profile)
        quality: JSONReport = dict(available=False, estimated=estimated, cnr_retention=None,
                                   visibility_gain=None, score=None,
                                   policy=QUALITY_SELECTION_POLICY)
        result['render_quality'] = quality
        required = ('sky_median', 'diffuse_median', 'noise')
        if any(item.get(key) is None for item in (before, after) for key in required):
            return result
        if any(not math.isfinite(item[key]) for item in (before, after) for key in required):
            raise ValueError('Mesure de contraste/bruit non finie')
        initial = before['diffuse_median']-before['sky_median']
        final = after['diffuse_median']-after['sky_median']
        if initial <= 1e-7 or before['noise'] <= 1e-8 or after['noise'] <= 1e-8:
            return result
        gain = final/initial
        retention = gain*before['noise']/after['noise']
        if not math.isfinite(retention):
            raise ValueError('Mesure de contraste/bruit non finie')
        cnr_reward = min(1., max(0., retention))
        cnr_penalty = CNR_DEFICIT_WEIGHT*max(0., (cnr_floor-retention)/cnr_floor)**2
        noise_gain = after['noise']/before['noise']
        sky_penalty = SKY_COMPRESSION_WEIGHT*max(0., 1-noise_gain/MIN_SKY_NOISE_GAIN)**2
        visibility_reward = VISIBILITY_WEIGHT*min(1., math.log2(max(1., gain)))
        # La disponibilité ne dépend que des masques de référence : elle est la
        # même pour tous les candidats comparés, qui partagent donc une échelle.
        visibility = (WeakStructureQuality.object_visibility(before, after, object_target)
                      if object_target > 0 else dict(available=False))
        if visibility['available']:
            visibility_reward = OBJECT_VISIBILITY_WEIGHT*visibility['progress']
        overshoot, overshoot_noise_penalty = 0., 0.
        if visibility['available'] and visibility['separation'] > 0:
            # Une entrée déjà plus ouverte que la cible n'est pas un dépassement.
            needed = max(visibility['target'], visibility['reference_separation'])
            overshoot = max(0., 1-needed/visibility['separation'])
            overshoot_noise_penalty = (OVERSHOOT_NOISE_WEIGHT*overshoot
                                       * math.log2(max(1., noise_gain)))
        audit = profile.get('shape_preservation', {})
        deviations = []
        for value_key, limit_key, lower in (
            ('drop_retention', 'minimum_drop_retention', True),
            ('local_slope_retention', 'minimum_local_retention', True),
            ('distance', 'maximum_shape_distance', False),
            ('shoulder_change', 'maximum_shape_distance', False),
            ('slope_deformation', 'max_slope_stiffness', False),
            ('slope_stiffness', 'max_slope_stiffness', False),
        ):
            value, limit = audit.get(value_key), audit.get(limit_key)
            if value is not None and limit is not None and limit > 0:
                scale = max(1., limit) if value_key == 'local_slope_retention' else limit
                deviations.append(max(0., (limit-value if lower else value-limit)/scale)**2)
        if audit.get('policy') == 'shoulder_and_slope_ratios':
            deviations = []
        rise, reference_rise = cls.middle_rise(profile), cls.middle_rise(reference_shape)
        excess_rise = (max(0., rise-reference_rise)
                       if rise is not None and reference_rise is not None else None)
        rise_penalty = (RISE_WEIGHT*(excess_rise/RISE_SCALE_DEX)**2
                        if excess_rise is not None else 0.)
        valley = profile.get('prepeak_valley_dex')
        reference_valley = reference_shape.get('prepeak_valley_dex')
        excess_valley = (max(0., valley-reference_valley)
                         if valley is not None and reference_valley is not None else None)
        valley_penalty = (RISE_WEIGHT*(excess_valley/RISE_SCALE_DEX)**2
                          if excess_valley is not None else 0.)
        peak_rise = (profile.get('initial_peak') or {}).get('secondary_rise_fraction')
        reference_peak_rise = (reference_shape.get('initial_peak') or {}).get(
            'secondary_rise_fraction',
        )
        excess_peak_rise = (max(0., peak_rise-reference_peak_rise)
                            if peak_rise is not None and reference_peak_rise is not None else None)
        peak_penalty = (INITIAL_PEAK_WEIGHT*(excess_peak_rise/INITIAL_PEAK_RISE_SCALE)**2
                        if excess_peak_rise is not None else 0.)
        width = (profile.get('initial_peak') or {}).get('fall_width')
        reference_width = (reference_shape.get('initial_peak') or {}).get('fall_width')
        ratio = cls.initial_peak_ratio(reference_shape, profile)
        widening = math.log2(max(1., ratio)) if ratio is not None else None
        width_penalty = PEAK_WIDTH_WEIGHT*widening if widening is not None else 0.
        compressions = []
        measured_retention: JSONReport = {}
        for name, first, last in (('starless', before, after),
                                  ('composite', composite_before, composite_after)):
            if first is None or last is None:
                continue
            for key in ('highlight_contrast', 'local_contrast'):
                old, new = first.get(key), last.get(key)
                if any(value is not None and not math.isfinite(value) for value in (old, new)):
                    raise ValueError('Mesure de contraste brillant non finie')
                value = new/old if old is not None and old > 1e-7 and new is not None else None
                measured_retention[name+'_'+key] = value
                if value is not None:
                    compressions.append(max(0., (bright_retention-value)/bright_retention)**2)
        bright_penalty = BRIGHT_WEIGHT*max(compressions, default=0.)
        floor = profile.get('regression_floor', {})
        target = floor.get('minimum_count', 0.)
        prediction = floor.get('predicted_log10_count')
        if prediction is not None and not math.isfinite(prediction):
            raise ValueError('Prédiction de niveau non finie')
        target_log = math.log10(target) if target > 0 else None
        level_progress = cls.level_progress(floor)
        saturated = floor.get('saturated_fraction')
        saturation_penalty = 0.
        if saturated is not None:
            if not math.isfinite(saturated) or not 0 <= saturated <= 1:
                raise ValueError('Fraction saturée GHS invalide')
            saturation_penalty = SATURATION_WEIGHT*min(
                1., max(0., saturated/SATURATION_LIMIT-1)/4)
        extended = WeakStructureQuality.extended_visibility(
            before, after, EXTENDED_TARGET, EXTENDED_FULL_CNR)
        extended_reward = (EXTENDED_WEIGHT*extended['reliability']*extended['progress']
                           if extended['available'] else 0.)
        dark, reference_dark = after.get('dark_fraction'), before.get('dark_fraction')
        dark_excess, dark_penalty = None, 0.
        if dark is not None and reference_dark is not None:
            if not all(math.isfinite(v) and 0 <= v <= 1 for v in (dark, reference_dark)):
                raise ValueError('Part de pixels noirs invalide')
            dark_excess = max(0., dark-reference_dark-DARK_FREE_EXCESS)
            dark_penalty = DARK_WEIGHT*min(1., dark_excess/DARK_FULL_EXCESS)
        linked = WeakStructureQuality.linked_faint_visibility(
            before, after, LINKED_FAINT_TARGET, LINKED_FAINT_FULL_SIGNIFICANCE)
        linked_reward = (LINKED_FAINT_WEIGHT*linked['reliability']*linked['progress']
                         if linked['available'] else 0.)
        tail = profile.get('tail', {})
        tail_target, height = tail.get('target', 0.), tail.get('height')
        tail_progress = (min(1., max(0., height)/tail_target)
                         if tail_target and height is not None else 0.)
        reference_damping = 1.
        if reference_shape.get('search_entry_fallback'):
            reference_damping = 1-overshoot if visibility['available'] else 0.
        reference_reward = reference_weight*reference_damping*level_progress
        tail_reward = tail_bonus*tail_progress
        light_reward = reference_reward+tail_reward
        weak = WeakStructureQuality.compare(before, after)
        shape_penalty = SHAPE_WEIGHT*(WeakStructureQuality.shape_penalty(audit, weak)
                                      + sum(deviations))
        score = (cnr_reward+visibility_reward+light_reward
                 - cnr_penalty-shape_penalty-rise_penalty-bright_penalty
                 - valley_penalty-sky_penalty-peak_penalty-overshoot_noise_penalty
                 - width_penalty-saturation_penalty-dark_penalty
                 + extended_reward+linked_reward)
        background_discount = (weak.get('background_reward', 0.)
                               * (1-min(1., noise_gain/BACKGROUND_FULL_NOISE_GAIN)))
        score += weak['score_adjustment']-background_discount
        quality['weak_structure'] = weak
        quality['object_visibility'] = visibility
        quality['extended_visibility'] = extended
        quality['linked_faint_visibility'] = linked
        quality.update(dark_fraction=dark, reference_dark_fraction=reference_dark,
                       dark_excess=dark_excess, dark_penalty=dark_penalty)
        quality.update(extended_reward=extended_reward, linked_faint_reward=linked_reward, saturated_fraction=saturated,
                       saturation_penalty=saturation_penalty,
                       background_discount=background_discount)
        if not math.isfinite(score):
            raise ValueError('Score de qualité non fini')
        quality.update(available=True, cnr_retention=retention, cnr_floor=cnr_floor,
                       sufficient_cnr=retention >= cnr_floor, visibility_gain=gain,
                       cnr_reward=cnr_reward, cnr_penalty=cnr_penalty,
                       sky_noise_gain=noise_gain, sky_noise_gain_floor=MIN_SKY_NOISE_GAIN,
                       sky_compression_penalty=sky_penalty,
                       visibility_reward=visibility_reward, object_overshoot=overshoot,
                       overshoot_noise_penalty=overshoot_noise_penalty,
                       light_reward=light_reward,
                       reference_reward=reference_reward, reference_weight=reference_weight,
                       reference_damping=reference_damping,
                       reference_progress=level_progress, reference_target_log10=target_log,
                       tail_reward=tail_reward,
                       shape_penalty=shape_penalty, middle_rise_dex=rise,
                       reference_middle_rise_dex=reference_rise, excess_middle_rise_dex=excess_rise,
                       rise_penalty=rise_penalty, prepeak_valley_dex=valley,
                       reference_prepeak_valley_dex=reference_valley,
                       excess_prepeak_valley_dex=excess_valley,
                       prepeak_valley_penalty=valley_penalty,
                       initial_peak_rise_fraction=peak_rise,
                       reference_initial_peak_rise_fraction=reference_peak_rise,
                       excess_initial_peak_rise_fraction=excess_peak_rise,
                       initial_peak_penalty=peak_penalty,
                       initial_peak_width=width, reference_initial_peak_width=reference_width,
                       initial_peak_widening_log2=widening, peak_width_penalty=width_penalty,
                       bright_retention=measured_retention,
                       bright_target=bright_retention, bright_penalty=bright_penalty, score=score)
        return result
