"""Contrôle du dernier export annoté et de la provenance des informations."""

import argparse
import json
from pathlib import Path

from astropy.io import fits
import numpy as np
from PIL import Image
import pytest

from lib.config import Config
from lib.final_annotation import FinalImageAnnotator
from lib.postprocess import PostProcessingProcessor
from lib.render_exports import read_render_image
from lib.type_defs import JSONReport


def test_final_panel_preserves_source_and_pixels(tmp_path: Path) -> None:
    """L'encart reste en bas à gauche, sans changer les pixels extérieurs."""
    source = tmp_path / "render.fits"
    header = fits.Header({"SPNLIN": True, "ROWORDER": "BOTTOM-UP",
                          "OBJECT": "M31", "EXPTIME": 120.0,
                          "INSTRUME": "Camera tres longue " * 12})
    data = np.random.default_rng(5).uniform(0, 1, (3, 450, 700)).astype('f4')
    fits.writeto(source, data, header)
    original = source.read_bytes()
    report = tmp_path / "final.json"
    result = FinalImageAnnotator().post_process(source, report, argparse.Namespace())
    assert result["status"] == "SUCCESS"
    assert json.loads(report.read_text()) == result
    left, top, right, bottom = result["panel_bounds"]
    assert 0 < left < right < 700 and 0 < top < bottom < 450
    assert left == 450 - bottom
    with Image.open(result["output_annotated_image"]) as image:
        actual = np.asarray(image)
    with read_render_image(source) as rendered:
        expected = np.asarray(rendered)
    mask = np.ones((450, 700), dtype=bool)
    mask[top:bottom + 1, left:right + 1] = False
    assert np.array_equal(actual[mask], expected[mask])
    assert np.any(actual[~mask] != expected[~mask])
    assert source.read_bytes() == original


def test_metadata_does_not_invent_mosaic_integration() -> None:
    """Le compteur d'un panneau ne devient pas une durée totale de mosaïque."""
    header = fits.Header({"EXPTIME": 120, "STACKCNT": 51, "LIVETIME": 6120,
                          "GAIN": 0, "FILTER": " ", "CCD-TEMP": -15.0})
    lines = FinalImageAnnotator.acquisition_lines(header)
    assert "Pose de référence : 120 s" in lines
    assert not any('Gain' in line or 'Température' in line or 'Offset' in line for line in lines)
    assert not any("6120" in line or "51" in line or "Filtre" in line for line in lines)
    assert "Informations non renseignées" in FinalImageAnnotator.acquisition_lines(fits.Header())


def test_panel_displays_initial_astrometry_failure(tmp_path: Path) -> None:
    """Le PNG et son audit gardent l'échec initial malgré une résolution finale réussie."""
    source = tmp_path / 'stack.fits'
    source.touch()
    source.with_suffix('.drizzle.json').write_text(json.dumps({
        'status': 'completed', 'output': str(source),
        'metadata': {'unique_inputs': 27},
        'final_selection': {'independent_retained': 20},
        'initial_astrometry': {'status': 'failed', 'fallback': 'star_registration'},
        'final_astrometry': {'status': 'completed'},
    }))
    rendered = tmp_path / 'render.fits'
    fits.writeto(rendered, np.full((3, 300, 600), .2, dtype='f4'),
                 fits.Header({'SPNLIN': True}))
    expected = 'Résolution astrométrique initiale : échec — alignement par étoiles'
    report = tmp_path / 'annotation.json'
    result = FinalImageAnnotator().post_process(
        rendered, report, argparse.Namespace(annotation_objects=False),
        acquisition_source=source,
    )
    assert result['status'] == 'SUCCESS'
    assert expected in result['lines']
    assert expected in json.loads(report.read_text())['lines']
    with Image.open(result['output_annotated_image']) as image:
        assert image.size == (600, 300)


@pytest.mark.parametrize('status,label', [
    ('accepted', 'appliqué'), ('retained_input', 'essai non retenu, entrée conservée'),
])
def test_aberration_panel_shows_compact_summary(
    tmp_path: Path, status: str, label: str,
) -> None:
    """Le PNG résume rondeur, largeur relative et décision sans les autres détails."""
    source = tmp_path / 'render.fits'
    fits.writeto(source, np.full((3, 300, 600), .2, dtype='f4'),
                 fits.Header({'SPNLIN': True}))
    original = source.read_bytes()
    treatments = {'aberration': {
        'status': status,
        'parameters': {'aberration_roundness_target': .88, 'aberration_max_fwhm_px': 3.8,
                       'aberration_edge_fwhm_ratio': 1.3,
                       'aberration_min_roundness_gain': .04, 'aberration_min_fwhm_gain': .07},
        'before': {'all': {'roundness': .72, 'fwhm_px': 4.},
                   'edge': {'roundness': .65, 'fwhm_px': 4.2},
                   'center': {'fwhm_px': 3.}},
        'quality': {'groups': {
            'all': {'roundness_gain': .08, 'fwhm_gain': .12,
                    'roundness_after': .8, 'fwhm_after_px': 3.52},
            'edge': {'roundness_gain': .1, 'fwhm_gain': .15,
                     'roundness_after': .75, 'fwhm_after_px': 3.57},
        }},
        'diffuse_flux': {'median_relative_change': -.23, 'measured_count': 20,
                         'loss_limit': -.08},
    }}
    result = FinalImageAnnotator().post_process(
        source, tmp_path / 'annotation.json', argparse.Namespace(annotation_objects=False),
        treatments=treatments,
    )
    lines = [line for line in result['lines'] if line.startswith('Aberration Remover :')]
    assert len(lines) == 1
    line = lines[0]
    assert label in line
    assert line == ('Aberration Remover : rondeur champ/bords 0,720/0,650 | '
                    'FWHM bords/centre 1,40 | ' + label)
    assert 'flux' not in line and 'gain requis' not in line
    with Image.open(result['output_annotated_image']) as image:
        assert image.size == (600, 300)
    assert source.read_bytes() == original


def test_skipped_aberration_hides_measurements_and_limits() -> None:
    """Les mesures initiales restent dans le rapport et ne surchargent pas le PNG."""
    line = FinalImageAnnotator.aberration_line({'aberration': {
        'status': 'skipped', 'before': {'all': {'roundness': .95, 'fwhm_px': 3.}},
        'parameters': {'aberration_roundness_target': .9},
    }})
    assert line == 'Aberration Remover : rondeur champ 0,950 | non déclenché'


def test_aberration_summary_omits_refusal_reason_and_invalid_values() -> None:
    """Le statut suffit ; motifs de refus et valeurs invalides restent omis."""
    line = FinalImageAnnotator.aberration_line({'aberration': {
        'status': 'retained_input', 'quality': {'reasons': ['insufficient_matches']},
        'before': {'all': {'roundness': float('nan')},
                   'edge': {'fwhm_px': 3.}, 'center': {'fwhm_px': 0.}},
    }})
    assert line == 'Aberration Remover : essai non retenu, entrée conservée'



@pytest.mark.parametrize('treatments,expected', [
    (None, 'non renseigné'), ({}, 'non appliqué'),
    ({'aberration': {'status': 'skipped'}}, 'non déclenché'),
    ({'aberration': {'status': 'skipped', 'reason': 'model_disabled'}}, 'désactivé'),
    ({'aberration': {'status': 'accepted', 'quality': None,
                     'diffuse_flux': {'median_relative_change': None}}}, 'appliqué'),
    ({'aberration': {'status': 'accepted', 'quality': {'groups': None},
                     'diffuse_flux': {'median_relative_change': float('nan')}}}, 'appliqué'),
    ({'restoration': {'selected_chain': ['sharpen:aberration_remover']}},
     'appliqué via restauration (ancien rapport)'),
])
def test_aberration_line_does_not_invent_missing_gains(
    treatments: JSONReport | None, expected: str,
) -> None:
    """Désactivation, archives et mesures absentes ne deviennent pas des gains nuls."""
    assert FinalImageAnnotator.aberration_line(treatments) == 'Aberration Remover : ' + expected


@pytest.mark.parametrize('treatments,expected', [
    (None, 'non renseignée'),
    ({}, 'aucune'),
    ({'restoration': {'status': 'accepted', 'selected_chain': [
        'denoise:graxpert', 'sharpen:siril',
    ], 'operations': [{'engine': 'cosmic_clarity', 'status': 'accepted'}]}},
     'Débruitage (GraXpert) → Déconvolution (Siril)'),
    ({'restoration': {'status': 'accepted', 'selected_chain': [
        'sharpen:cosmic_clarity', 'denoise:graxpert',
    ]}}, 'Déconvolution (Cosmic Clarity) → Débruitage (GraXpert)'),
    ({'restoration': {'status': 'no_safe_improvement', 'selected_chain': []}}, 'aucune'),
    ({'deconvolution': {'status': 'rejected', 'selected_engine': 'siril'},
      'denoise': {'status': 'accepted', 'selected_engine': 'cosmic_clarity'}},
     'Débruitage (Cosmic Clarity)'),
    ({'deconvolution': {'status': 'accepted', 'selected_step': 3},
      'denoise': {'status': 'accepted', 'secondary_algorithm': 'Anscombe VST'}},
     'Déconvolution (Siril) → Débruitage (Siril)'),
    ({'deconvolution': {'status': 'DISABLED'},
      'denoise': {'status': 'disabled'}}, 'aucune'),
    ({'restoration': {'status': 'accepted'}}, 'non renseignée'),
    ({'restoration': {'status': 'accepted', 'selected_chain': [None]}}, 'non renseignée'),
])
def test_panel_describes_only_applied_restoration(
    tmp_path: Path, treatments: JSONReport | None, expected: str,
) -> None:
    """L'encart et son audit décrivent le choix publié, sans lister les simples essais."""
    source = tmp_path / 'render.fits'
    fits.writeto(source, np.full((3, 240, 400), .2, dtype='f4'),
                 fits.Header({'SPNLIN': True}))
    result = FinalImageAnnotator().post_process(
        source, tmp_path / 'annotation.json',
        argparse.Namespace(annotation_objects=False), treatments=treatments,
    )
    assert result['status'] == 'SUCCESS'
    assert [line for line in result['lines'] if line.startswith('Restauration :')] == [
        'Restauration : ' + expected,
    ]
    assert Path(result['output_annotated_image']).is_file()


@pytest.mark.parametrize('enabled,nonlinear,size,status', [
    (False, True, 100, 'DISABLED'), (True, False, 100, 'SKIPPED'),
    (True, True, 20, 'SKIPPED'),
])
def test_skipped_exports(
    tmp_path: Path, enabled: bool, nonlinear: bool, size: int, status: str,
) -> None:
    """Les données linéaires, miniatures et désactivations ne créent pas d'image."""
    source = tmp_path / 'source.fits'
    fits.writeto(source, np.zeros((3, size, size)), fits.Header({'SPNLIN': nonlinear}))
    result = FinalImageAnnotator().post_process(
        source, tmp_path / 'report.json', argparse.Namespace(final_annotation=enabled),
    )
    assert result['status'] == status
    assert not list(tmp_path.glob('*.png'))


def test_annotation_options_follow_config(tmp_path: Path) -> None:
    """Le défaut actif peut être remplacé par JSON puis explicitement par CLI."""
    config = Config(tmp_path / 'settings.json')
    parser = argparse.ArgumentParser()
    config.register(PostProcessingProcessor, parser)
    assert config.parse_args(parser, []).final_annotation is True
    config.set('final_annotation', False)
    parser = argparse.ArgumentParser()
    config.register(PostProcessingProcessor, parser)
    assert config.parse_args(parser, []).final_annotation is False
    args = config.parse_args(parser, ['--final-annotation'])
    config.bind_parameters(args)
    assert FinalImageAnnotator()._get_args().final_annotation is True
    args.save_config = True
    assert config.save_requested(args)
    assert json.loads(Path(config.config_file).read_text())['final_annotation'] is True
    assert config.parse_args(parser, ['--no-final-annotation']).final_annotation is False


def test_last_stage_integration(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Le PNG vient du FITS exporté et l'audit final figure dans le rapport global."""
    from lib.postprocess import _PostProcessorSequence
    from lib.quality_preview import QualityMaskPreview

    source = tmp_path / 'source.fits'
    rendered = tmp_path / 'rendered.fits'
    fits.writeto(source, np.zeros((3, 120, 180), dtype='f4'))
    fits.writeto(rendered, np.full((3, 120, 180), 0.4, dtype='f4'),
                 fits.Header({'SPNLIN': True, 'OBJECT': 'M31'}))

    def sequence(
        self: _PostProcessorSequence, input_path: Path, output_path: Path,
        args: argparse.Namespace | None = None,
    ) -> JSONReport:
        """Fournit une sortie scientifique déterministe sans exécuter Siril."""
        return {
            'aberration': {'status': 'accepted',
                           'quality': {'groups': {'edge': {'roundness_gain': .1}}},
                           'diffuse_flux': {'median_relative_change': -.2}},
            'restoration': {'status': 'accepted', 'selected_chain': ['denoise:graxpert']},
            'autoghs': {'output_image': str(rendered)},
        }

    monkeypatch.setattr(_PostProcessorSequence, 'post_process', sequence)
    monkeypatch.setattr(QualityMaskPreview, 'ensure_for_run', lambda *args: None)
    monkeypatch.setattr(QualityMaskPreview, 'write_gradient_points', lambda *args: None)
    source.with_suffix('.drizzle.json').write_text(json.dumps({
        'status': 'completed', 'output': str(source),
        'metadata': {'unique_inputs': 20},
        'final_selection': {'independent_retained': 12, 'effective_stack_entries': 36},
    }))
    report = tmp_path / 'source_postprocess.json'
    result = PostProcessingProcessor().post_process(
        source, report, argparse.Namespace(enable_final_color=False),
    )
    assert result['output_image'] == str(report.with_suffix('.fits'))
    assert result['output_annotated_image'] == str(tmp_path / 'source_postprocess_annotated.png')
    assert result['treatments']['annotation']['status'] == 'SUCCESS'
    assert 'Images empilées (retenues/total) : 12/20' in result['treatments']['annotation']['lines']
    assert 'Restauration : Débruitage (GraXpert)' in result['treatments']['annotation']['lines']
    assert 'Aberration Remover : appliqué' in result['treatments']['annotation']['lines']
    assert json.loads(report.read_text()) == result['treatments']
    assert Path(result['output_image']).read_bytes() == rendered.read_bytes()


def test_invalid_render_is_fatal(tmp_path: Path) -> None:
    """Une erreur de données ne produit ni PNG ni audit de réussite."""
    source = tmp_path / 'invalid.fits'
    fits.writeto(source, np.full((3, 100, 100), np.nan), fits.Header({'SPNLIN': True}))
    with pytest.raises(ValueError):
        FinalImageAnnotator().post_process(source, tmp_path / 'report.json', argparse.Namespace())
    assert not list(tmp_path.glob('*.png'))
    assert not (tmp_path / 'report.json').exists()


@pytest.mark.parametrize('options', [
    {'annotation_magnitude': float('nan')}, {'annotation_magnitude': -1},
    {'annotation_magnitude': 26}, {'annotation_max_objects': -1},
    {'annotation_max_objects': 201},
])
def test_invalid_annotation_options(tmp_path: Path, options: dict[str, float]) -> None:
    """Les limites invalides échouent avant toute publication du PNG."""
    source = tmp_path / 'render.fits'
    fits.writeto(source, np.zeros((3, 120, 180)), fits.Header({'SPNLIN': True}))
    with pytest.raises(ValueError, match='annotation-'):
        FinalImageAnnotator().post_process(
            source, tmp_path / 'report.json', argparse.Namespace(**options),
        )
    assert not list(tmp_path.glob('*.png'))


def test_catalog_names_written_to_final_image(tmp_path: Path) -> None:
    """Le rendu final avec WCS produit les noms et leur audit sans moteur externe."""
    from astropy.wcs import WCS

    wcs = WCS(naxis=2)
    wcs.wcs.crval = [10.68479167, 41.26905556]
    wcs.wcs.crpix = [251, 201]
    wcs.wcs.cdelt = [-0.003, 0.003]
    wcs.wcs.ctype = ['RA---TAN', 'DEC--TAN']
    header = wcs.to_header()
    header['SPNLIN'] = True
    source = tmp_path / 'm31.fits'
    fits.writeto(source, np.full((3, 400, 500), 0.1, dtype='f4'), header)
    report = tmp_path / 'annotation.json'
    result = FinalImageAnnotator().post_process(source, report, argparse.Namespace())
    assert result['objects']['status'] == 'SUCCESS'
    assert any(label['label'] == 'Galaxie d’Andromède\nM31 / NGC0224'
               for label in result['objects']['labels'])
    assert Path(result['output_annotated_image']).is_file()
    assert json.loads(report.read_text()) == result
    result = FinalImageAnnotator().post_process(
        source, report, argparse.Namespace(annotation_objects=False),
    )
    assert result['objects']['status'] == 'DISABLED'


def test_acquisition_lines_start_with_metadata_without_title() -> None:
    """Une seule métadonnée suffit et n'est pas précédée d'un titre technique."""
    assert FinalImageAnnotator.acquisition_lines(
        fits.Header({'OBJECT': 'M33', 'INSTRUME': 'Camera', 'GAIN': 125})
    ) == ['Caméra : Camera']


def test_stack_settings_share_count_line_in_final_png(tmp_path: Path) -> None:
    """Le PNG associe les réglages aux poses retenues, sans trois lignes indépendantes."""
    from lib.stacking_annotation import StackingAnnotation

    source = tmp_path / 'stack.fits'
    source.touch()
    source.with_suffix('.drizzle.json').write_text(json.dumps({
        'status': 'completed', 'output': str(source),
        'metadata': {'unique_inputs': 27},
        'final_selection': {'independent_retained': 20},
        'acquisition': StackingAnnotation.summarize_headers([
            fits.Header({'CCD-TEMP': -15., 'GAIN': 100, 'OFFSET': 20}) for _ in range(20)
        ]),
    }))
    rendered = tmp_path / 'render.fits'
    fits.writeto(rendered, np.full((3, 300, 600), .2, dtype='f4'),
                 fits.Header({'SPNLIN': True, 'CCD-TEMP': -99., 'GAIN': 999, 'OFFSET': 999}))
    result = FinalImageAnnotator().post_process(
        rendered, tmp_path / 'annotation.json', argparse.Namespace(annotation_objects=False),
        acquisition_source=source,
    )
    expected = ('Images empilées (retenues/total) : 20/27 | '
                'Température : -15 °C | Gain : 100 | Offset : 20')
    assert expected in result['lines']
    assert not any(line.startswith(('Gain', 'Offset', 'Température')) for line in result['lines'])
    assert not any('999' in line or '-99' in line for line in result['lines'])
    with Image.open(result['output_annotated_image']) as image:
        assert image.size == (600, 300)


def test_unknown_counts_keep_reference_settings_together(tmp_path: Path) -> None:
    """Sans rapport, les réglages restent visibles et explicitement limités à la référence."""
    rendered = tmp_path / 'render.fits'
    fits.writeto(rendered, np.full((3, 200, 400), .2, dtype='f4'),
                 fits.Header({'SPNLIN': True, 'CCD-TEMP': -15., 'GAIN': 0, 'OFFSET': 20}))
    result = FinalImageAnnotator().post_process(
        rendered, tmp_path / 'annotation.json', argparse.Namespace(annotation_objects=False),
    )
    assert ('Images traitées : non renseigné | Température (référence) : -15 °C | '
            'Gain (référence) : 0 | Offset (référence) : 20') in result['lines']
