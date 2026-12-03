"""Diagnostic de la couche stellaire seule, sans auto-étirement d'affichage."""

from pathlib import Path

import numpy as np

from lib.star_rendering import VISIBILITY_LEVEL, stellar_peak_positions
from lib.star_separation import validate_rgb
from lib.type_defs import JSONReport
from lib.diagnostic_style import DIAGNOSTIC_COLORS, apply_dark_diagnostic_style
from lib.render_exports import siril_display_planes


def write_star_diagnostic(
    before: np.ndarray, after: np.ndarray, report: JSONReport,
    destination: Path, *, row_order: str = "BOTTOM-UP",
) -> None:
    """Écrit deux vues centrales sans étirement et deux histogrammes avec axes log.

    Les vues RGB utilisent directement [0,1], sans gamma ni normalisation, sur
    le même carré central de 512 pixels au plus. Les histogrammes portent sur
    toute l'image : maximum RGB positif puis pics candidats aux mêmes positions.
    Les zéros sont exclus des axes log et leur fraction est affichée. Le seuil
    de 0,03 est un indicateur de contraste, pas un décompte d'étoiles physiques.
    Une orientation inconnue ou une géométrie incompatible lève ValueError.
    Le graphique utilise un fond noir et des textes clairs ; les niveaux
    des extraits RGB restent ceux des données. Leur sens haut/bas suit
    l'affichage natif Siril, indépendamment de la carte ROWORDER.
    Une sélection stellaire éventuelle ajoute son budget et l'effectif des
    pics effectivement renforcés, distincts du seuil de visibilité.
    """
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure

    validate_rgb(before)
    validate_rgb(after)
    if before.shape != after.shape or row_order not in ("BOTTOM-UP", "TOP-DOWN"):
        raise ValueError("Géométrie ou orientation du diagnostic stellaire invalide")
    figure = Figure(figsize=(14, 11))
    FigureCanvasAgg(figure)
    axes = figure.subplots(2, 2)
    positions = stellar_peak_positions(before)
    height, width = before.shape[1:]
    y, x = max(0, (height - 512) // 2), max(0, (width - 512) // 2)
    lower = min(
        float(np.min(data, where=data > 0, initial=1))
        for data in (before.max(axis=0), after.max(axis=0))
    )
    bins = np.geomspace(min(lower, 1e-7), 1, 100)
    for column, (data, label, color) in enumerate((
        (before, "Avant — étoiles linéaires positives", DIAGNOSTIC_COLORS[0]),
        (after, "Après — étoiles étirées", DIAGNOSTIC_COLORS[1]),
    )):
        displayed = siril_display_planes(data)
        crop = np.moveaxis(displayed[:, y:y + 512, x:x + 512], 0, -1)
        axes[0, column].imshow(crop, vmin=0, vmax=1)
        axes[0, column].set_title(label + "\nMême extrait central, affichage direct [0,1]")
        axes[0, column].axis("off")
        light = data.max(axis=0)
        for axis, values in (
            (axes[1, 0], light[light > 0]),
            (axes[1, 1], light[positions]),
        ):
            axis.hist(values, bins=bins, histtype="step", label=label, color=color)
    for axis, title, unit in (
        (axes[1, 0], "Couche d’étoiles entière — pixels positifs", "Pixels par classe"),
        (axes[1, 1], "Pics candidats — mêmes positions avant/après", "Pics par classe"),
    ):
        axis.set_ylim(0.8, max(2, axis.get_ylim()[1] * 1.1))
        axis.set(xscale="log", yscale="log", title=title,
                 xlabel="Intensité max RGB (log)", ylabel=unit + " (log)")
        axis.axvline(VISIBILITY_LEVEL, color="gray", linestyle=":", label="Seuil indicatif 0,03")
        axis.legend(fontsize=8)
        axis.grid(alpha=0.2)
    balance = report["histogram_balance"]
    initial, fixed, final = balance["before"], balance["fixed_gain"], report["visibility"]
    width_ratio = report["fwhm"]["median_ratio"]
    width_text = "non mesurable" if width_ratio is None else f"{width_ratio:.3f}"
    reasons = {
        "disabled": "adaptation désactivée",
        "profile contrast accepted": "contraste local admissible",
        "overlap width limit": "recouvrements hors garde ; base conservée",
        "insufficient distinct peaks": "pics distincts insuffisants",
        "width limit": "limite de largeur ; gain fixe conservé",
        "width limited": "force réduite par la limite de largeur",
        "requested strength": "force demandée admissible",
        "smooth power candidate": "courbe globale de puissance retenue",
    }
    annotation = (
        "OBJECTIF : répartir les amplitudes des pics sur une plage logarithmique plus large, "
        "pour relever les faibles contributions sans créer de source.\n"
        f"Pics candidats : {initial['candidate_count']} ; au-dessus de 0,03 : "
        f"linéaire {initial['above_threshold']}, gain fixe {fixed['above_threshold']}, "
        f"rendu adapté {final['above_threshold']}. "
        "Ce sont des indicateurs, pas des étoiles certifiées.\n"
        f"Force demandée / retenue : {balance['requested_strength']:.3f} / "
        f"{balance['accepted_strength']:.3f} ; essais : {len(balance['iterations'])} ; "
        f"arrêt : {reasons.get(balance['stop_reason'], balance['stop_reason'])}. "
        f"Rapport FWHM médian : {width_text}.\n"
        f"Pixels max RGB nuls exclus du log : {100 * np.mean(before.max(axis=0) == 0):.2f} % ; "
        "la visibilité finale dépend aussi du fond après recomposition."
    )
    appearance = report.get('appearance_quality', {})
    visibility = appearance.get('visibility', {})
    if visibility:
        lower = visibility.get('fraction_lower_bound')
        fraction = 'inconnue' if lower is None else f"≥ {100*lower:.1f} %"
        target = visibility.get('target_fraction')
        target_text = '' if target is None else f'≥ {100*target:g} % '
        annotation += (
            f"\nObjectif {target_text}visibles (contraste local Y ≥ 0,03) : {visibility['status']} ; "
            f"{visibility['visible_count']} / {visibility['candidate_count']} candidats, "
            f"fraction {fraction}, inconnus {visibility['unknown_count']} (non bloquant)."
        )
        metrics = appearance.get('shape', {}).get('metrics', {})
        measures = []
        for key, label in [('visible_diameter_px', 'Diamètre visible (px)'),
                           ('transition_width_px', 'Transition 80→20 % (px)'),
                           ('skirt_radius_ratio', 'Jupe r5/r50')]:
            value = metrics.get(key, {}).get('median')
            if value is not None:
                measures.append(f"{label} : {value:.3g}")
        if measures:
            annotation += "\n" + ' ; '.join(measures) + ' — mesures indicatives.'
    recomposed = report.get("recomposed_visibility", {})
    selection = report.get('boost_selection')
    search = report.get('asinh_search')
    if search:
        steps = ' ; '.join(
            f"{item['strength']:.4g} → {item['visible_count']} pics, ×"
            + ('?' if item['widening'] is None else f"{item['widening']:.2f}")
            + ('' if item.get('bright_widening') is None
               else f", brillantes ×{item['bright_widening']:.2f}")
            + ('' if item['accepted'] else ' refusé')
            for item in search['trials'])
        bright_limit = search.get('bright_max_widening')
        annotation += (
            f"\nAsinh simple : force retenue {search['selected_strength']:.4g} "
            f"(élargissement ≤ ×{search['max_widening']:g}"
            + ('' if bright_limit is None else f", brillantes ≤ ×{bright_limit:g}")
            + f", fond P{100*search['background_quantile']:g} "
            f"≤ {search['background_level_limit']:g}) ; essais : {steps}."
        )
    elif selection is not None and selection.get('curve_family') == 'smooth_power':
        annotation += (
            f"\nCourbe globale de puissance : exposant {selection['exponent']:g} ; "
            "même transformation pour tous les pixels."
        )
    elif selection is not None:
        label = ('Quantile de calibration' if selection.get('mode') == 'contrast_profiles'
                 else 'Fraction demandée')
        annotation += (
            f"\n{label} : "
            f"{100 * selection['fraction']:.1f} % ; "
            f"pics retenus : {selection['selected_count']} / {selection['eligible_count']} ; "
            f"renforcés : {selection.get('actually_boosted_count', 'non mesuré')}."
        )
    if recomposed:
        annotation += "\nContraste ajouté au fond ≥ 0,03 après fusion : " + "; ".join(
            f"{name.upper()} {metrics['above_threshold']} pics"
            for name, metrics in recomposed.items()
        ) + "."
    figure.suptitle("Diagnostic spécifique — image des étoiles seules", fontsize=16)
    figure.text(0.03, 0.025, annotation, fontsize=9, va="bottom",
                bbox={"pad": 8})
    figure.subplots_adjust(top=0.9, bottom=0.29, hspace=0.35, wspace=0.22)
    destination.parent.mkdir(parents=True, exist_ok=True)
    apply_dark_diagnostic_style(figure)
    figure.savefig(destination, dpi=120, facecolor=figure.get_facecolor(),
                   edgecolor=figure.get_edgecolor(), transparent=False)
    figure.clear()
