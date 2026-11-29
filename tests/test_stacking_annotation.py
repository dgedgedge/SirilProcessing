"""Comptes indépendants et provenance de l'encart d'empilement/mosaïque."""

import json
import os
from pathlib import Path

import pytest

from lib.stacking_annotation import StackingAnnotation


def stack(tmp_path: Path, name: str, retained: int = 12, total: int = 20) -> Path:
    """Écrit une image symbolique et un rapport terminé avec pondérations."""
    source = tmp_path / name / f'{name}_combined.fits'
    source.parent.mkdir(parents=True)
    source.touch()
    source.with_suffix('.drizzle.json').write_text(json.dumps({
        'status': 'completed', 'output': str(source),
        'metadata': {'unique_inputs': total, 'effective_inputs': total},
        'final_selection': {'independent_retained': retained,
                            'effective_stack_entries': retained * 3},
    }))
    return source


def mosaic(tmp_path: Path, panels: list[Path]) -> Path:
    """Référence les panneaux dans leur ordre de construction."""
    source = tmp_path / 'target_mosaic.fits'
    source.touch()
    source.with_suffix('.json').write_text(json.dumps({
        'output_image': str(source), 'input_files': [str(p) for p in panels],
    }))
    return source


def test_independent_frames_are_used_instead_of_weights(tmp_path: Path) -> None:
    """Afficher 12/20 et non les 36 entrées répétées de pondération."""
    source = stack(tmp_path, 'session')
    report = source.with_suffix('.drizzle.json')
    original = report.read_bytes()
    result = StackingAnnotation.describe(source)
    assert result['lines'] == ['Images empilées (retenues/total) : 12/20']
    assert result['panels'][0]['retained'] == 12
    assert report.read_bytes() == original


def test_mosaic_counts_each_panel_and_keeps_order(tmp_path: Path) -> None:
    """Conserver les deux rapports distincts sans inventer un cumul d'intégration."""
    first, second = stack(tmp_path, 'west', 12, 20), stack(tmp_path, 'east', 8, 15)
    result = StackingAnnotation.describe(mosaic(tmp_path, [second, first]))
    assert result['status'] == 'AVAILABLE'
    assert result['panel_count'] == 2
    assert result['lines'] == [
        'Mosaïque : 2 panneaux', 'Images empilées par panneau (retenues/total) :',
        'P1 · east : 8/15', 'P2 · west : 12/20',
    ]


def test_missing_panel_report_stays_unknown(tmp_path: Path) -> None:
    """Un rapport absent ne transforme pas un panneau en zéro pose."""
    first, second = stack(tmp_path, 'west'), stack(tmp_path, 'east')
    second.with_suffix('.drizzle.json').unlink()
    result = StackingAnnotation.describe(mosaic(tmp_path, [first, second]))
    assert result['status'] == 'PARTIAL' and result['panel_count'] == 2
    assert result['lines'][-1] == 'P2 · east : inconnu'


@pytest.mark.parametrize(
    'case', ['wrong_output', 'failed', 'invalid_count', 'modified', 'bad_json'],
)
def test_inconsistent_stack_metadata_is_omitted(tmp_path: Path, case: str) -> None:
    """Ne pas présenter un compte étranger, obsolète ou incomplet comme fiable."""
    source = stack(tmp_path, 'session')
    report = source.with_suffix('.drizzle.json')
    data = json.loads(report.read_text())
    if case == 'wrong_output':
        data['output'] = str(tmp_path / 'another.fits')
    elif case == 'failed':
        data['status'] = 'failed'
    elif case == 'invalid_count':
        data['final_selection']['independent_retained'] = True
    if case == 'modified':
        stamp = report.stat().st_mtime_ns + 1_000_000_000
        os.utime(source, ns=(stamp, stamp))
    else:
        report.write_text('{' if case == 'bad_json' else json.dumps(data))
    result = StackingAnnotation.describe(source)
    assert result['status'] == 'INVALID'
    assert result['lines'] == []


def test_panel_restacked_after_mosaic_is_not_counted(tmp_path: Path) -> None:
    """Éviter d'associer une nouvelle sélection à une ancienne mosaïque."""
    first, second = stack(tmp_path, 'west'), stack(tmp_path, 'east')
    source = mosaic(tmp_path, [first, second])
    report = second.with_suffix('.drizzle.json')
    stamp = source.with_suffix('.json').stat().st_mtime_ns + 1_000_000_000
    os.utime(report, ns=(stamp, stamp))
    result = StackingAnnotation.describe(source)
    assert result['status'] == 'PARTIAL'
    assert result['lines'][-1].endswith('inconnu')


def test_repeated_mosaic_panels_are_invalid(tmp_path: Path) -> None:
    """Ne pas compter deux fois un panneau identique."""
    first = stack(tmp_path, 'west')
    result = StackingAnnotation.describe(mosaic(tmp_path, [first, first]))
    assert result['status'] == 'INVALID' and not result['lines']


def test_absent_provenance_does_not_invent_counts(tmp_path: Path) -> None:
    """Une image sans rapport reste annotable sans compteur supposé."""
    result = StackingAnnotation.describe(tmp_path / 'image.fits')
    assert result['status'] == 'UNAVAILABLE' and not result['lines']


def test_oversized_report_is_not_loaded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Ne pas charger par erreur un audit volumineux de post-traitement."""
    source = stack(tmp_path, 'session')
    monkeypatch.setattr('lib.stacking_annotation.MAX_REPORT_BYTES', 1)
    result = StackingAnnotation.describe(source)
    assert result['status'] == 'INVALID'
    assert 'volumineux' in result['reason']


def test_numbered_handoff_preserves_original_stack_counts(tmp_path: Path) -> None:
    """Le relais physique retrouve les comptes du stack original sans les réécrire."""
    from lib.output_layout import OutputLayout

    original = stack(tmp_path, 'original')
    layout = OutputLayout(tmp_path / 'M33')
    layout.create()
    layout.handoff(original)
    layout.write_summary(layout.mosaic / 'mosaic.json', {
        'assembled': False, 'image_path': str(original), 'output_image': str(layout.image),
    })
    result = StackingAnnotation.describe(layout.image)
    assert result['status'] == 'AVAILABLE' and result['kind'] == 'stack'
    assert result['lines'] == ['Images empilées (retenues/total) : 12/20']


def test_numbered_mosaic_preserves_panel_counts(tmp_path: Path) -> None:
    """Le rapport générique de l'étape 02 identifie tous les panneaux explicitement."""
    from lib.output_layout import OutputLayout

    panels = [stack(tmp_path, name) for name in ('north', 'south')]
    layout = OutputLayout(tmp_path / 'M31')
    layout.create()
    layout.image.touch()
    layout.write_summary(layout.mosaic / 'mosaic.json', {
        'output_image': str(layout.image), 'input_files': [str(path) for path in panels],
    })
    result = StackingAnnotation.describe(layout.image)
    assert result['status'] == 'AVAILABLE' and result['panel_count'] == 2


@pytest.mark.parametrize('status', ['failed', 'completed', 'disabled', None])
def test_initial_astrometry_is_independent_of_final_solution(
    tmp_path: Path, status: str | None,
) -> None:
    """Une résolution finale réussie n'efface pas un échec initial enregistré."""
    source = stack(tmp_path, 'session')
    path = source.with_suffix('.drizzle.json')
    data = json.loads(path.read_text())
    data['final_astrometry'] = {'status': 'completed'}
    if status is not None:
        data['initial_astrometry'] = {'status': status, 'fallback': 'star_registration'}
    path.write_text(json.dumps(data))
    original = path.read_bytes()
    result = StackingAnnotation.describe(source)
    warnings = [line for line in result['lines'] if 'astrométrique' in line]
    assert warnings == (
        ['Résolution astrométrique initiale : échec — alignement par étoiles']
        if status == 'failed' else []
    )
    assert path.read_bytes() == original


def test_mosaic_astrometry_warning_identifies_only_failed_panel(tmp_path: Path) -> None:
    """Un échec initial concerne son panneau, sans contaminer les autres."""
    first, second = stack(tmp_path, 'west'), stack(tmp_path, 'east')
    path = second.with_suffix('.drizzle.json')
    data = json.loads(path.read_text())
    data['initial_astrometry'] = {'status': 'failed'}
    path.write_text(json.dumps(data))
    result = StackingAnnotation.describe(mosaic(tmp_path, [first, second]))
    assert result['lines'][-1] == 'P2 · Résolution astrométrique initiale : échec'
    assert sum('astrométrique' in line for line in result['lines']) == 1


def test_handoff_preserves_initial_astrometry_warning(tmp_path: Path) -> None:
    """Le relais du stack conserve l'avertissement de son rapport d'origine."""
    from lib.output_layout import OutputLayout

    original = stack(tmp_path, 'original')
    path = original.with_suffix('.drizzle.json')
    data = json.loads(path.read_text())
    data['initial_astrometry'] = {'status': 'failed', 'fallback': 'star_registration'}
    path.write_text(json.dumps(data))
    layout = OutputLayout(tmp_path / 'M33')
    layout.create()
    layout.handoff(original)
    layout.write_summary(layout.mosaic / 'mosaic.json', {
        'assembled': False, 'image_path': str(original), 'output_image': str(layout.image),
    })
    result = StackingAnnotation.describe(layout.image)
    assert result['lines'][-1].endswith('échec — alignement par étoiles')


def test_invalid_provenance_does_not_publish_astrometry_warning(tmp_path: Path) -> None:
    """Un échec étranger à l'image ne doit pas apparaître dans son encart."""
    source = stack(tmp_path, 'session')
    path = source.with_suffix('.drizzle.json')
    data = json.loads(path.read_text())
    data.update(output=str(tmp_path / 'other.fits'),
                initial_astrometry={'status': 'failed'})
    path.write_text(json.dumps(data))
    assert StackingAnnotation.describe(source)['lines'] == []


def test_stack_settings_capture_ranges_from_retained_sources(tmp_path: Path) -> None:
    """Les anciens rapports retrouvent les réglages des poses distinctes réellement retenues."""
    from astropy.io import fits
    import numpy as np

    source = stack(tmp_path, 'session', retained=2, total=3)
    paths = [tmp_path / f'pose_{i}.fits' for i in range(2)]
    for path, temperature in zip(paths, (-15., -10.)):
        fits.writeto(path, np.ones((4, 4)),
                     fits.Header({'CCD-TEMP': temperature, 'GAIN': 0, 'OFFSET': 20}))
    report = source.with_suffix('.drizzle.json')
    data = json.loads(report.read_text())
    data['final_selection']['sources'] = [str(path) for path in paths]
    report.write_text(json.dumps(data))
    original = report.read_bytes()
    result = StackingAnnotation.describe(source)
    assert result['lines'] == [
        'Images empilées (retenues/total) : 2/3 | Température : -15 à -10 °C | Gain : 0 | Offset : 20',
    ]
    assert report.read_bytes() == original


def test_mosaic_settings_are_per_panel_and_snapshots_are_preserved(tmp_path: Path) -> None:
    """Les réglages sauvegardés restent attachés à leur panneau sans utiliser le FITS final."""
    from astropy.io import fits

    panels = [stack(tmp_path, name) for name in ('west', 'east')]
    for panel, temperature, gain, offset in zip(panels, (-15., -10.), (100, 200), (20, 30)):
        path = panel.with_suffix('.drizzle.json')
        data = json.loads(path.read_text())
        data['acquisition'] = StackingAnnotation.summarize_headers([
            fits.Header({'CCD-TEMP': temperature, 'GAIN': gain, 'OFFSET': offset}),
        ])
        path.write_text(json.dumps(data))
    result = StackingAnnotation.describe(mosaic(tmp_path, panels))
    assert result['lines'][-2] == 'P1 · west : 12/20 | Température : -15 °C | Gain : 100 | Offset : 20'
    assert result['lines'][-1] == 'P2 · east : 12/20 | Température : -10 °C | Gain : 200 | Offset : 30'


def test_missing_and_invalid_acquisition_values_are_not_zero() -> None:
    """Les champs invalides sont omis ; une plage partielle précise son effectif."""
    from astropy.io import fits

    summary = StackingAnnotation.summarize_headers([
        fits.Header({'CCD-TEMP': -15., 'GAIN': 0}),
        fits.Header({'CCD-TEMP': 'NaN', 'GAIN': True, 'OFFSET': 'inconnu'}),
    ])
    assert StackingAnnotation.acquisition_text({'acquisition': summary}) == (
        'Température : -15 °C (1/2 poses renseignées) | Gain : 0 (1/2 poses renseignées)'
    )


def test_legacy_settings_ignore_source_modified_after_stacking(tmp_path: Path) -> None:
    """Ne pas attribuer à un ancien stack les réglages d'une nouvelle calibration."""
    from astropy.io import fits
    import numpy as np

    source = stack(tmp_path, 'session', retained=1)
    exposure = tmp_path / 'exposure.fits'
    fits.writeto(exposure, np.zeros((8, 8)), fits.Header({'GAIN': 999}))
    report = source.with_suffix('.drizzle.json')
    data = json.loads(report.read_text())
    data['final_selection']['sources'] = [str(exposure)]
    report.write_text(json.dumps(data))
    stamp = report.stat().st_mtime_ns + 1_000_000_000
    os.utime(exposure, ns=(stamp, stamp))
    assert StackingAnnotation.describe(source)['lines'] == [
        'Images empilées (retenues/total) : 1/20',
    ]
