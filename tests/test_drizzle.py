from lib.siril_api import format_commands as _format_commands, SirilCommand as _SirilCommand
import json
from collections.abc import Callable
from pathlib import Path
import numpy as np
import pytest
from astropy.io import fits
from lib.drizzle import QUALITY_PIPELINE_VERSION, analyse, coverage, read_registration, run_stack as _run_stack, validate_settings
from lib.siril import SirilSequence


def run_stack(*args, **kwargs):
    """Teste sélection/Drizzle sans l'astrométrie initiale, couverte séparément."""
    args = list(args)
    if len(args) > 2:
        args[2] = {'enable_stack_platesolve': False, **args[2]}
    if len(args) > 7 and isinstance(args[7], str):
        args[7] = [_SirilCommand.from_text(line) for line in args[7].splitlines() if line.strip()]
    return _run_stack(*args, **kwargs)


def metadata(n, cfa=False):
    return dict(native_cfa=cfa, unique_inputs=n, sampling_arcsec_px=1.41)


def records(points, fwhm=1.7):
    return [dict(dx=float(x), dy=float(y), fwhm=fwhm) for x,y in points]


def test_drift_and_guiding_are_not_dithering():
    rng = np.random.default_rng(1)
    points = np.arange(120)[:,None]*np.array([.01,.02])+rng.normal(0,.01,(120,2))
    result = analyse(records(points), {}, metadata(120), {'sufficient': True})
    assert not result['dithering_detected']
    assert not result['enabled']


def test_dither_and_sampling_decisions_are_distinct():
    rng = np.random.default_rng(12)
    points = np.repeat(rng.uniform(-5,5,(100,2)),3,axis=0)
    result = analyse(records(points), {}, metadata(300), {'sufficient': True})
    assert result['dithering_detected'] and result['enabled']
    assert result['frequency_frames'] == 3
    result = analyse(records(points,3.1), {}, metadata(300), {'sufficient': True})
    assert result['dithering_detected'] and not result['enabled']
    assert 'sampling' in result['reasons']


def test_repeated_and_integer_phases_not_independent():
    c = coverage(np.tile([[.999,.999],[.001,.001]],(50,1)))
    assert c['independent_phases'] == 1
    assert coverage(np.arange(100).reshape(50,2))['independent_phases'] == 1


def test_outlier_return_not_dither():
    points = np.zeros((60,2)); points[20] = [40,30]
    assert not analyse(records(points), {}, metadata(60), {'sufficient':True})['dithering_detected']


def test_force_and_off():
    assert analyse([], {'drizzle':'force'}, metadata(0), {'sufficient':False})['enabled']
    assert not analyse([], {'drizzle':'off'}, metadata(0), {'sufficient':False})['enabled']
    with pytest.raises(ValueError):
        validate_settings({'drizzle_scale':'nan'})


def test_siril_registration_parser(tmp_path):
    seq = tmp_path/'x.seq'
    seq.write_text("S 'x' 1 1 1 3 0 6 0 0 0\nI 1 1\nR0 1.7 1.8 .9 1 0 30 H 1 0 2.3 0 1 -1.2 0 0 1\n")
    _, _, rows = read_registration(seq)
    assert rows[0][1][0,2] == 2.3
    seq.write_text("S 'x' 1 1 1 3 0 99\n")
    with pytest.raises(ValueError):
        read_registration(seq)


@pytest.mark.parametrize('mode', ['force', 'auto', 'off'])
@pytest.mark.parametrize('bad_alignment', [False, True])
def test_pipeline_native_cfa_and_report(
    tmp_path: Path, mode: str, bad_alignment: bool,
    simulated_registered_sequence: Callable[..., None],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Vérifie scripts, rapport et bandeaux des seules étapes exécutées."""
    caplog.set_level("INFO")
    files=[]
    for i in range(4):
        f=tmp_path/f'input{i}.fits'
        h=fits.Header({'BAYERPAT':'RGGB','FOCALLEN':550,'XPIXSZ':3.76,'DATE-OBS':f'2026-09-15T00:00:0{i}'})
        fits.writeto(f,np.ones((10,10)),h);files.append(f)
        (tmp_path/f'light_{i+1:03d}.fits').symlink_to(f)
    seq=tmp_path/'light_.seq'
    seq.write_text("S 'light_' 1 4 4 3 0 6 0 0 0\n"+''.join(f'I {i+1} 1\n' for i in range(4))+''.join(f'R0 1.7 1.8 .9 1 0 30 H 1 0 {i} 0 1 {i} 0 0 1\n' for i in range(4)))
    class FakeSiril:
        scripts=[]
        def run_commands(self, script, *args, **kwargs):
            script = _format_commands(script)
            self.scripts.append(script)
            directory = Path(args[0])
            if kwargs.get('name') == '04_debayer_registration':
                overrides = {2: [[.951232,.0476758,114.759],[-.698402,-.0725698,2288.6],[0,0,1]]} if bad_alignment else None
                simulated_registered_sequence(directory, 'light_', 'debayer_light_', overrides)
            if kwargs.get('name') == '04_realign':
                from lib.siril import SirilSequence
                checked = SirilSequence.read(directory/'debayer_light_.seq')
                assert checked.images[1].included == (not bad_alignment)
                assert '-filter-included' in script
                simulated_registered_sequence(directory, 'debayer_light_', 'r_debayer_light_')
            if kwargs.get('name') == '04_applyreg':
                prefix = next(line.split()[1] for line in script.splitlines() if line.startswith('seqapplyreg '))
                simulated_registered_sequence(directory, prefix, f'r_{prefix}')
            if '\nstack ' in script:
                (tmp_path/'final.fit').touch()
            return True
    siril=FakeSiril()
    assert run_stack(siril, files, {'drizzle':mode}, tmp_path,tmp_path,'light_',tmp_path/'final','requires 1.2','stack r_r_light_ rej 3 3 -out=final','min')
    script=next(part for part in siril.scripts if '\nseqapplyreg ' in part
                and ('-drizzle' in part if mode == 'force' else
                     'seqapplyreg r_debayer_light_' in part))
    assert '-filter-included -framing=min' in script
    assert '-maximize' not in script
    report=json.loads((tmp_path/'final.drizzle.json').read_text())
    assert report['status']=='completed'
    registration = json.loads((tmp_path / 'registration.json').read_text())
    assert registration['input_count'] == registration['aligned_count'] == len(files)
    assert registration['rejected_count'] == 0
    assert len(registration['frames']) == len(files)
    flow = report['selection_flow']
    assert [step['stage'] for step in flow[:4]] == [
        'registration', 'registration_geometry', 'quality_filters', 'stellar_profiles']
    assert flow[0]['input_count'] == len(files)
    for previous, following in zip(flow, flow[1:]):
        assert following['input_count'] == previous['remaining_count']
    assert all(step['input_count'] == step['rejected_count'] + step['remaining_count'] for step in flow)

    decisions = report['selection_decisions']
    assert len(decisions) == len(files)
    assert {frame['source'] for frame in decisions} == {str(path.resolve()) for path in files}
    persisted = json.loads((tmp_path / '03_quality/selection_decisions.json').read_text())
    assert persisted['complete'] is True
    assert persisted['schema_version'] == 2
    assert persisted['input_count'] == len(files)
    assert persisted['profile_references'] == report['stellar_profiles']['references']
    assert persisted['selection_flow'] == report['selection_flow']
    assert all('limits' not in frame.get('profile', {}) for frame in decisions)
    assert persisted['frames'] == decisions
    final_sources = set(report['final_selection']['sources'])
    for frame in decisions:
        assert frame['checks'][0]['criterion'] == 'registration_validity'
        assert frame['final_status'] == ('retained' if frame['source'] in final_sources else 'excluded')
        if frame['source'] in final_sources:
            assert 'weighting' in frame

    assert len(report['frames'])==4
    if mode=='force':
        assert '-drizzle -scale=2.0' in script
        assert '-debayer' not in script
        assert '\nregister r_' not in script
    else:
        assert any('calibrate light_ -debayer -prefix=debayer_' in part for part in siril.scripts)
        assert report['final_selection']['independent_retained'] == (3 if bad_alignment else 4)
        assert any(check['rejected'] for check in report['geometry_checks']) == bad_alignment
        if bad_alignment:
            removed = [frame for frame in decisions if frame['final_status'] == 'excluded']
            assert removed
            assert any(check['criterion'] == 'registration_geometry' and check['status'] == 'FAIL'
                       for frame in removed for check in frame['checks'])
            assert all(frame['reasons'] for frame in removed)
        assert '-drizzle' not in script
    expected = [
        "Stacking — Alignement initial des images",
        "Stacking — Contrôle de qualité, sélection et pondération",
        "Stacking — Analyse et choix du Drizzle",
    ]
    if mode == 'force':
        expected.append("Stacking — Vérification de la compatibilité Drizzle")
    else:
        expected.extend([
            "Stacking — Dématriçage et réalignement CFA",
            "Stacking — Réalignement robuste",
        ])
    expected.extend([
        "Stacking — Application de l’alignement" + (" avec Drizzle" if mode == 'force' else ""),
        "Stacking — Préparation des pondérations finales",
        "Stacking — Empilement final",
        "Stacking — Recadrage à la zone couverte par toutes les poses",
        "Stacking — Résolution astrométrique du stack final",
    ])
    messages = [record.getMessage() for record in caplog.records]
    assert [message for message in messages if message.startswith("Stacking —")] == expected
    for title in expected:
        position = messages.index(title)
        assert messages[position - 1] == messages[position + 1] == "=" * 60


def test_invalid_debayer_alignment_stops_before_any_resampling(
    tmp_path: Path, simulated_registered_sequence: Callable[..., None],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Un alignement invalide n’annonce pas les étapes suivantes non exécutées."""
    caplog.set_level("INFO")
    from lib.siril import SirilSequence, RegistrationData
    files = [tmp_path/f'light_{i:03d}.fits' for i in range(1,4)]
    for path in files:
        fits.writeto(path, np.ones((20,20)), fits.Header({'BAYERPAT':'RGGB'}))
    sequence = SirilSequence.from_files(tmp_path/'light_.seq', 'light_', files)
    for image in sequence.images:
        image.registrations['R0'] = RegistrationData(2,2,.9,0,.01,200,np.eye(3))
    sequence.write()
    scripts = []
    class FakeSiril:
        def run_commands(self, script, working_dir, name=None):
            script = _format_commands(script)
            scripts.append(script)
            if name == '04_debayer_registration':
                mirrored = [[-1,0,19],[0,1,0],[0,0,1]]
                simulated_registered_sequence(working_dir, 'light_', 'debayer_light_',
                                              {i: mirrored for i in range(1,4)})
            return True
    assert not run_stack(FakeSiril(), files, {'drizzle':'off'}, tmp_path, tmp_path, 'light_',
                         tmp_path/'final', 'requires 1.2', 'stack r_light_ rej 3 3 -out=final', 'min')
    assert not any('seqapplyreg' in script or '\nstack ' in script for script in scripts)
    assert json.loads((tmp_path/'final.drizzle.json').read_text())['status'] == 'failed'
    assert "Stacking — Dématriçage et réalignement CFA" in caplog.text
    assert "Stacking — Application de l’alignement" not in caplog.text
    assert "Stacking — Empilement final" not in caplog.text


def test_resources_and_cfa_have_separate_gates():
    rng = np.random.default_rng(5)
    points = np.repeat(rng.uniform(-5,5,(20,2)), 2, axis=0)
    result = analyse(records(points), {}, metadata(40,True), {'sufficient':False})
    assert not result['enabled']
    assert 'resources' in result['reasons'] and 'cfa' in result['reasons']


def test_cache_requires_completed_matching_settings(tmp_path):
    from lib.drizzle import cache_matches
    output=tmp_path/'result.fits'
    report=tmp_path/'result.drizzle.json'
    assert not cache_matches(output, {'drizzle':'auto'})
    report.write_text(json.dumps({'quality_pipeline_version':QUALITY_PIPELINE_VERSION,'status':'completed','settings':{'drizzle':'auto'}}))
    assert cache_matches(output, {'drizzle':'auto'})
    assert not cache_matches(output, {'drizzle':'off'})
    report.write_text(json.dumps({'status':'failed','settings':{'drizzle':'auto'}}))
    assert not cache_matches(output, {'drizzle':'auto'})



def test_session_boundaries_are_not_dithers():
    data=[]
    for i in range(5):
        data += [dict(dx=i*20, dy=i*10, fwhm=1.7, source=f'/night{i}/frame{j}.fits') for j in range(20)]
    assert not analyse(data, {}, metadata(100), {'sufficient':True})['dithering_detected']


@pytest.mark.parametrize('mode', ['off', 'auto', 'force'])
@pytest.mark.parametrize('weighted', [False, True])
@pytest.mark.parametrize('abnormal_stars,raw_fwhm', [(2, 1.7), (60, 1.7), (30, 6.40424)])
def test_all_quality_controls_precede_drizzle(tmp_path, mode, weighted, abnormal_stars, raw_fwhm, simulated_registered_sequence):
    files=[]
    for i in range(6):
        f=tmp_path/f'light_{i+1:03d}.fits'
        fits.writeto(f,np.ones((10,10), dtype=np.float32))
        files.append(f)
    # One elongated exposure, one count anomaly or blurred exposure, four good ones.
    rounds=[.3,.8,.6,.7,.8,.9]
    stars=[30,abnormal_stars,30,30,30,30]
    seq=tmp_path/'light_.seq'
    seq.write_text("S 'light_' 1 6 6 3 2 6 0 0 0\nL 1\n"+
                   ''.join(f'I {i+1} 1\n' for i in range(6))+
                   ''.join(f'R0 {raw_fwhm if i == 1 else 1.7} 1.8 {r} 1 0 {n} H 1 0 {i*.2} 0 1 0 0 0 1\n' for i,(r,n) in enumerate(zip(rounds,stars))))
    original_seq = seq.read_text()
    calls = []
    cfg={'drizzle':mode,'roundness_filter':'.5','nbstars_filter':'10', 'max_fwhm': 6,
         'roundness_weighted':weighted,'robust_realign':False}
    class FakeSiril:
        def run_commands(self, script, *args, **kwargs):
            script = _format_commands(script)
            calls.append(Path(args[0]))
            if kwargs.get('name') == '04_applyreg':
                original = SirilSequence.read(Path(args[0])/seq.name)
                assert len(original.images) == 4
                assert all(image.included for image in original.images)
                simulated_registered_sequence(args[0], 'light_', 'r_light_')
            if '\nstack ' in script:
                assert seq.read_text() == original_seq
                _, images, reg = read_registration(Path(args[0])/('r_'+seq.name))
                assert all(image[2] == '1' for image in images)
                assert len(images)==len(reg)==(6 if weighted else 4)
                assert '-filter-included' in script
                report=json.loads((tmp_path/'final.drizzle.json').read_text())
                assert report['analysis']['images_retained']==4
                assert report['quality_selection']['effective_stack_entries']==(6 if weighted else 4)
                assert len(report['frames'])==4
                assert all(r['fwhm']<=6 and r['roundness']>=.5 and abs(r['nbstars']-30)<=10 for r in report['frames'])
                (tmp_path/'final.fit').touch()
            return True
    assert run_stack(FakeSiril(), files, cfg, tmp_path,tmp_path,'light_',tmp_path/'final',
                     'requires 1.2', 'stack r_light_ rej 3 3 -out=final', 'min')
    assert len(calls) == len(set(calls))+1  # applyreg and stack are separate processes
    assert calls[-2] == tmp_path/'05_stacking'
    assert calls[-1] == tmp_path/'05_stacking/final_astrometry'
    assert (tmp_path/'03_quality'/seq.name).read_bytes() != (tmp_path/'05_stacking'/seq.name).read_bytes()
    assert not list(tmp_path.glob('run_*'))
    assert not list(tmp_path.glob('03_stacking_*'))
    if mode != 'force':
        skipped = (tmp_path/'04_drizzle'/'SKIPPED.txt').read_text()
        assert 'non exécutée' in skipped
        analysis = json.loads((tmp_path/'final.drizzle.json').read_text())['analysis']
        assert f'Mode demandé : {mode}' in skipped
        for item in analysis['reason_details']:
            assert item['message'] in skipped
        for criterion, passed in analysis['gates'].items():
            assert f"{criterion} : {'SATISFAIT' if passed else 'NON SATISFAIT'}" in skipped
    else:
        assert tmp_path/'04_drizzle' in calls
    assert seq.read_text() == original_seq
    assert not (tmp_path/'light_007.fits').exists()


@pytest.mark.parametrize('version', [9, 10, 11, 12])
def test_old_quality_cache_is_invalidated(tmp_path, version):
    from lib.drizzle import cache_matches
    (tmp_path/'result.drizzle.json').write_text(json.dumps({'status':'completed','settings':{}}))
    assert not cache_matches(tmp_path/'result.fits', {})
    (tmp_path/'result.drizzle.json').write_text(json.dumps({'status':'completed','settings':{},'quality_pipeline_version':version}))
    assert not cache_matches(tmp_path/'result.fits', {})


def test_precise_reasons_distinguish_missing_and_exceeded():
    result=analyse(records(np.arange(12).reshape(6,2), 3.2),
                   {'drizzle_fwhm_limit':2.7,'drizzle_max_drift':4}, metadata(10), {'sufficient':True})
    messages={d['criterion']:d['message'] for d in result['reason_details']}
    assert '3.200 px' in messages['sampling'] and '2.700 px' in messages['sampling']
    assert '6/10' in messages['alignment'] and '9 poses' in messages['alignment']
    assert '14.142 px' in messages['drift'] and '4.000 px' in messages['drift']
    missing=analyse([], {}, metadata(10), {'sufficient':True})
    messages={d['criterion']:d['message'] for d in missing['reason_details']}
    assert 'indisponible' in messages['sampling'] and '0 poses' in messages['sampling']
    assert 'non calculée' in messages['drift']


def test_resource_reasons_report_only_failing_resources():
    resources={'sufficient':False, 'estimated_memory_bytes':2**31, 'available_memory_bytes':2**30,
               'estimated_disk_bytes':100, 'free_disk_bytes':200,
               'estimated_output_bytes':300, 'free_output_disk_bytes':250}
    result=analyse([], {}, metadata(1), resources)
    messages=[d['message'] for d in result['reason_details'] if d['criterion']=='resources']
    assert len(messages)==2
    assert 'Mémoire RAM' in messages[0] and '2.000 Gio' in messages[0] and '1.000 Gio' in messages[0]
    assert 'Disque de sortie' in messages[1] and '300 octets' in messages[1] and '250 octets' in messages[1]
    assert not any('Disque de travail' in m for m in messages)


def test_transform_reason_identifies_pose_coefficient_and_tolerance():
    frames=records(np.zeros((4,2)))
    for i,frame in enumerate(frames):
        frame.update(source=f'pose{i}.fits',homography=np.eye(3).tolist())
    frames[2]['homography'][0][1]=.02
    result=analyse(frames, {}, metadata(4), {'sufficient':True})
    message=next(d['message'] for d in result['reason_details'] if d['criterion']=='translation_model')
    assert '1/4 poses' in message and 'pose2.fits' in message
    assert 'H[0,1]=0.02' in message and 'tolérance=0.01' in message


def test_stage_transfer_isolates_metadata_and_references_fits(tmp_path):
    from lib.drizzle import copy_stage_inputs
    source=tmp_path/'registration';source.mkdir()
    dest=tmp_path/'stacking';dest.mkdir()
    (source/'light_.seq').write_text('original')
    fits.writeto(source/'light_001.fits',np.ones((4,4)))
    (source/'registration.commands.json').write_text('[]')
    (source/'index.html').write_text('registration report')
    (source/'distortion').mkdir()
    (source/'distortion'/'map.txt').write_text('calibration')
    (source/'distortion'/'index.html').write_text('distortion report')
    copy_stage_inputs(source,dest)
    assert (dest/'light_001.fits').is_symlink()
    assert (dest/'light_001.fits').resolve()==source/'light_001.fits'
    (dest/'light_.seq').write_text('selection changed')
    assert (source/'light_.seq').read_text()=='original'
    assert not (dest/'registration.commands.json').exists()
    assert not list(dest.rglob('*.html'))
    assert (source/'index.html').read_text() == 'registration report'
    assert (dest/'distortion'/'map.txt').read_text()=='calibration'


def test_reset_numbered_stage_cleans_previous_outputs_and_unlinks_alias(tmp_path):
    from lib.drizzle import reset_stage
    stage=tmp_path/'05_stacking'
    reset_stage(stage)
    (stage/'stale.fits').write_text('old')
    assert reset_stage(stage)==stage
    assert list(stage.iterdir())==[]
    elsewhere=tmp_path/'saved';elsewhere.mkdir()
    (elsewhere/'keep').write_text('preserve')
    alias=tmp_path/'04_drizzle';alias.symlink_to(elsewhere,target_is_directory=True)
    reset_stage(alias)
    assert not alias.is_symlink()
    assert (elsewhere/'keep').read_text()=='preserve'


def test_memory_budget_counts_reclaimable_ram_not_swap(tmp_path):
    from lib.drizzle import memory_resources
    meminfo=tmp_path/'meminfo'
    meminfo.write_text('MemTotal: 64000 kB\nMemFree: 1000 kB\nMemAvailable: 50000 kB\nSwapTotal: 8000 kB\nSwapFree: 6000 kB\n')
    result=memory_resources(meminfo)
    assert result['available_memory_bytes']==50000*1024
    assert result['free_memory_bytes']==1000*1024
    assert result['free_swap_bytes']==6000*1024
    assert not result['swap_included_in_memory_budget']
    assert result['memory_available_source']=='/proc/meminfo:MemAvailable'
    meminfo.write_text('MemAvailable: 0 kB\n')
    assert memory_resources(meminfo)['available_memory_bytes']==0


def test_memory_budget_fallback(tmp_path, monkeypatch):
    from lib.drizzle import memory_resources
    monkeypatch.setattr('lib.host_memory.os.sysconf', lambda key: {'SC_AVPHYS_PAGES':10, 'SC_PAGE_SIZE':4096}[key])
    result=memory_resources(tmp_path/'missing')
    assert result['available_memory_bytes']==40960
    assert result['free_swap_bytes'] is None
    assert result['memory_available_source'].startswith('sysconf:')


def test_memory_budget_macos_vm_stat(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from lib.drizzle import memory_resources
    def no_sysconf(key):
        raise ValueError('unrecognized configuration name')
    vm_stat = ('Mach Virtual Memory Statistics: (page size of 16384 bytes)\n'
               'Pages free: 10.\nPages inactive: 5.\nPages speculative: 1.\n')
    monkeypatch.setattr('lib.host_memory.os.sysconf', no_sysconf)
    monkeypatch.setattr('lib.host_memory.sys.platform', 'darwin')
    monkeypatch.setattr('lib.host_memory.subprocess.run', lambda *a, **k: SimpleNamespace(stdout=vm_stat))
    result = memory_resources(tmp_path / 'missing')
    assert result['available_memory_bytes'] == 16 * 16384
    assert result['memory_available_source'].startswith('vm_stat')


@pytest.mark.parametrize('mode', ['auto', 'off'])
def test_skipped_drizzle_explains_measurements_and_unavailable_checks(
    tmp_path: Path, mode: str,
) -> None:
    """Les motifs viennent du même diagnostic, avec seuils et mesures absentes."""
    from lib.drizzle import write_skipped_drizzle

    decision = analyse(
        records(np.zeros((2, 2))),
        {'drizzle': mode, 'drizzle_min_frames': 42},
        metadata(2), {'sufficient': True},
    )
    path = tmp_path / 'SKIPPED.txt'
    write_skipped_drizzle(path, decision, analysis_error='catalogue indisponible')
    text = path.read_text()
    assert f'Mode demandé : {mode}' in text
    assert ('désactivation explicite' in text) is (mode == 'off')
    assert 'Poses retenues : 2' in text
    assert 'FWHM médiane (px) : indisponible' in text
    assert 'catalogue indisponible' in text
    assert '42' in text
    for detail in decision['reason_details']:
        assert detail['message'] in text
    assert 'resources : SATISFAIT' in text
    assert 'sampling : NON SATISFAIT' in text


def test_explicitly_disabled_drizzle_does_not_claim_quality_failure(tmp_path: Path) -> None:
    """Une désactivation volontaire est expliquée même si tous les contrôles passent."""
    from lib.drizzle import write_skipped_drizzle

    path = tmp_path / 'SKIPPED.txt'
    write_skipped_drizzle(path, dict(
        mode='off', gates={'sampling': True, 'coverage': True}, reason_details=[],
        images_analysed=100, images_retained=100, fwhm_pixels=1.7,
    ))
    text = path.read_text()
    assert 'désactivation explicite' in text
    assert 'Tous les critères qualité sont satisfaits' in text
    assert 'NON SATISFAIT\n' not in text
    assert 'FWHM médiane (px) : 1.7' in text


def test_registration_snapshot_and_quality_counts_are_separate(
    tmp_path: Path, simulated_registered_sequence: Callable[..., None],
) -> None:
    """L'état Siril initial précède les filtres Python et leurs retraits distincts."""
    files = []
    for index in range(6):
        source = tmp_path / f'input-{index}.fits'
        fits.writeto(source, np.ones((12, 12)), fits.Header({'DATE-OBS': f'2026-09-15T00:00:0{index}'}))
        files.append(source)
        (tmp_path / f'light_{index + 1:03d}.fits').symlink_to(source)
    widths = [2, 2, 3, 4, 8, 2]
    roundness = [.9, .9, .7, .9, .9, .9]
    sequence = tmp_path / 'light_.seq'
    sequence.write_text(
        "S 'light_' 1 6 5 3 0 6 0 0 0\n"
        + ''.join(f'I {index + 1} {int(index != 5)}\n' for index in range(6))
        + ''.join(f'R0 {width} {width} {shape} 1 0 30 H 1 0 0 0 1 0 0 0 1\n'
                  for width, shape in zip(widths, roundness)))
    original = sequence.read_text()

    class FakeSiril:
        """Simule seulement les sorties de rééchantillonnage et d'empilement."""

        def run_commands(self, script, directory, name=None):
            """Préserve la sélection produite par le code Python testé."""
            script = _format_commands(script)
            directory = Path(directory)
            if name == '04_applyreg':
                simulated_registered_sequence(directory, 'light_', 'r_light_')
            if name == '04_stacking':
                (tmp_path / 'final.fit').touch()
            return True

    assert run_stack(
        FakeSiril(), files, {'drizzle': 'off', 'robust_realign': False,
                            'max_fwhm': 5, 'roundness_filter': '.85',
                            'stellar_profile_filter': False},
        tmp_path, tmp_path, 'light_', tmp_path / 'final', 'requires 1.2',
        'stack r_light_ rej 3 3 -out=final', 'min')
    snapshot = json.loads((tmp_path / 'registration.json').read_text())
    assert snapshot['input_count'] == 6
    assert snapshot['aligned_count'] == 5
    assert snapshot['rejected_count'] == 1
    assert snapshot['frames'][-1]['status'] == 'excluded'
    assert snapshot['frames'][-1]['reasons'] == ['excluded_by_siril']
    assert snapshot['frames'][4]['status'] == 'aligned'
    assert snapshot['frames'][4]['measurements']['fwhm'] == 8
    assert sequence.read_text() == original
    report = json.loads((tmp_path / 'final.drizzle.json').read_text())
    flow = report['selection_flow']
    assert [(step['input_count'], step['rejected_count'], step['remaining_count'])
            for step in flow] == [(6, 1, 5), (5, 0, 5), (5, 2, 3), (3, 0, 3)]
    children = {step['stage']: step for step in flow[2]['children']}
    assert children['max_fwhm']['rejected_count'] == 1
    assert children['roundness_filter']['rejected_count'] == 1
    assert children['nbstars_filter']['enabled'] is False
    audit = json.loads((tmp_path / '03_quality/selection_decisions.json').read_text())
    assert audit['inventory_count'] == 6
    assert audit['input_count'] == 5
    assert len(audit['frames']) == 6
    assert audit['selection_flow'] == flow


def test_initial_registration_snapshot_keeps_missing_measurements_unknown(tmp_path: Path) -> None:
    """Un échec conserve ses drapeaux sans sérialiser de NaN ni inventer sa cause."""
    from lib.drizzle import _registration_snapshot
    from lib.siril import RegistrationData, SirilSequence

    sources = [tmp_path / f'light_{index + 1:03d}.fits' for index in range(2)]
    for source in sources:
        fits.writeto(source, np.ones((8, 8)))
    sequence = SirilSequence.from_files(tmp_path / 'light_.seq', 'light_', sources)
    sequence.images[0].registrations['R0'] = RegistrationData(2, 2, .9, 1, 0, 30, np.eye(3))
    sequence.images[1].registrations['R0'] = RegistrationData(float('nan'), 2, .9, 1, 0, 30, np.eye(3))
    sequence.images[1].included = False
    snapshot = _registration_snapshot(sequence.images)
    assert snapshot['input_count'] == 2 and snapshot['aligned_count'] == 1
    failed = snapshot['frames'][1]
    assert failed['included'] is False and failed['registration_valid'] is False
    assert failed['measurements']['fwhm'] is None
    assert failed['reasons'] == ['excluded_by_siril', 'invalid_registration']
    json.dumps(snapshot, allow_nan=False)


def test_invalid_measurement_is_not_reported_as_a_siril_exclusion(tmp_path: Path) -> None:
    """Une mesure invalide encore incluse relève du contrôle Python suivant."""
    from lib.drizzle import _registration_snapshot
    from lib.siril import RegistrationData, SirilSequence

    source = tmp_path/'light_001.fits'
    fits.writeto(source, np.ones((8, 8), dtype='float32'))
    sequence = SirilSequence.from_files(tmp_path/'light_.seq', 'light_', [source])
    sequence.images[0].registrations['R0'] = RegistrationData(0, 0, 0, 0, 0, 0, np.eye(3))
    snapshot = _registration_snapshot(sequence.images)
    assert snapshot['aligned_count'] == 1 and snapshot['rejected_count'] == 0
    assert snapshot['invalid_measurements_count'] == 1
    assert snapshot['frames'][0]['included'] is True
    assert snapshot['frames'][0]['registration_valid'] is False
    assert snapshot['frames'][0]['reasons'] == ['invalid_registration']


R_GB_SETTING = {
    'filter': 'optolong-l-extreme', 'profile': 'ha-oiii', 'strategy': 'r-gb-extraction',
    'components': {'red': 'Ha', 'blue_green': 'OIII'}, 'mixed': [], 'composition': 8,
}


def _rgb_extraction_inputs(tmp_path: Path, bayer: bool = True) -> list[Path]:
    """Quatre poses CFA 10×10 (RGGB) liées en séquence ``light_`` alignée."""
    files = []
    for i in range(4):
        path = tmp_path / f'input{i}.fits'
        header = fits.Header({'FOCALLEN': 550, 'XPIXSZ': 3.76, 'DATE-OBS': f'2026-09-15T00:00:0{i}'})
        if bayer:
            header['BAYERPAT'] = 'RGGB'
        fits.writeto(path, np.ones((10, 10)), header)
        files.append(path)
        (tmp_path / f'light_{i+1:03d}.fits').symlink_to(path)
    (tmp_path / 'light_.seq').write_text(
        "S 'light_' 1 4 4 3 0 6 0 0 0\n" + ''.join(f'I {i+1} 1\n' for i in range(4))
        + ''.join(f'R0 1.7 1.8 .9 1 0 30 H 1 0 {i} 0 1 {i} 0 0 1\n' for i in range(4)))
    return files


def _rgb_fake_siril(
    tmp_path: Path, scripts: dict[str, str], simulated: Callable[..., None],
    fail: str | None = None, survivors: set[int] | None = None,
) -> object:
    """Siril simulé pour l'extraction R/GB : ``fail`` nomme l'étape en échec,
    ``survivors`` les poses gardées par le réalignement robuste."""

    class FakeSiril:
        def run_commands(self, script, *args, **kwargs):
            script = _format_commands(script)
            name = kwargs.get('name')
            scripts[name] = script
            directory = Path(args[0])
            if name == fail:
                return False
            if name == '04_rgb_extraction':
                for number in range(1, 5):
                    fits.writeto(directory / f'Ha_light_{number:03d}.fits', np.full((5, 5), 1.0))
                    fits.writeto(directory / f'OIII_light_{number:03d}.fits', np.full((10, 10), 2.0))
            if name == '04_hoo_registration':
                sequence = SirilSequence.read(directory / 'light_.seq')
                sequence.header[1] = 'hoo_light_'
                for image in sequence.images:
                    image.filename = directory / f'hoo_light_{image.number:03d}.fits'
                sequence.write(directory / 'hoo_light_.seq')
            if name == '04_realign':
                simulated(directory, 'hoo_light_', 'r_hoo_light_')
                if survivors is not None:
                    sequence = SirilSequence.read(directory / 'r_hoo_light_.seq')
                    for image in sequence.images:
                        image.included = image.number in survivors
                    sequence.write()
            if name == '04_applyreg':
                prefix = next(line.split()[1] for line in script.splitlines()
                              if line.startswith('seqapplyreg '))
                simulated(directory, prefix, f'r_{prefix}')
            if name == '04_stacking':
                planes = np.stack([np.full((8, 8), 1.0), np.full((8, 8), 2.0), np.full((8, 8), 2.0)])
                fits.writeto(tmp_path / 'final.fits', planes.astype(np.float32),
                             fits.Header({'FILTER': 'HOO'}))
            return True

    return FakeSiril()


def _run_rgb_stack(tmp_path: Path, siril: object, cfg: dict[str, object]) -> bool:
    """Lance run_stack sur la séquence ``light_`` des poses CFA de test."""
    files = sorted(tmp_path.glob('input*.fits'))
    return run_stack(siril, files, cfg, tmp_path, tmp_path, 'light_', tmp_path / 'final',
                     'requires 1.2', 'stack r_r_light_ rej 3 3 -out=final', 'min')


@pytest.mark.parametrize(('mode', 'scale'), [('off', 'auto'), ('force', 'auto'), ('force', 3)])
def test_r_gb_extraction_composes_stacks_and_publishes_layers(
    tmp_path: Path, mode: str, scale: object,
    simulated_registered_sequence: Callable[..., None], caplog: pytest.LogCaptureFixture,
) -> None:
    """Extraction sans rééchantillonnage Siril, composite HOO aligné, couches publiées.

    En extraction, Drizzle ×2 est imposé (grille des photosites R vers la
    résolution CFA) ; une autre échelle demandée est signalée puis ignorée,
    et les réglages mémorisés (clé de cache) restent ceux demandés.
    """
    _rgb_extraction_inputs(tmp_path)
    scripts: dict[str, str] = {}
    cfg = {'drizzle': mode, 'drizzle_scale': scale, 'multiband_filter': R_GB_SETTING}
    assert _run_rgb_stack(tmp_path, _rgb_fake_siril(tmp_path, scripts, simulated_registered_sequence),
                          cfg)
    assert 'seqextract_HaOIII light_' in scripts['04_rgb_extraction']
    assert '-resample' not in scripts['04_rgb_extraction']
    assert 'register hoo_light_ -2pass' in scripts['04_hoo_registration']
    assert '-debayer' not in ''.join(scripts.values())
    half = mode == 'force'
    with fits.open(tmp_path / '05_stacking' / 'hoo_light_001.fits') as hdul:
        assert hdul[0].data.shape == ((3, 5, 5) if half else (3, 10, 10))
        assert hdul[0].header['FILTER'] == 'HOO'
    assert ('-drizzle -scale=2.0 ' in scripts['04_applyreg']) == half
    assert ('04_realign' in scripts) == (not half)
    report = json.loads((tmp_path / 'final.drizzle.json').read_text())
    assert report['settings']['drizzle_scale'] == scale
    assert report['analysis']['scale'] == 2
    assert report['resources']['pixel_multiplier'] == 1
    ignored = [r for r in caplog.records if 'échelle Drizzle' in r.getMessage()]
    assert bool(ignored) == (scale == 3)
    extraction = report['rgb_extraction']
    assert extraction['grid'] == ('half' if half else 'full')
    assert extraction['red_interpolated'] is (not half) and extraction['frames'] == 4
    assert extraction['red_alignment']['applied'] is False
    assert extraction['blue_green_sites'] == 'G' and 'blue_balance' not in extraction
    assert extraction['red_alignment']['reason'] == 'insufficient_stars'
    assert extraction['layers'] == {'red': str(tmp_path / 'final_Ha.fits'),
                                    'blue_green': str(tmp_path / 'final_OIII.fits')}
    assert fits.getheader(tmp_path / 'final_Ha.fits')['FILTER'] == 'Ha'


@pytest.mark.parametrize(('fail', 'error'), [
    ('04_rgb_extraction', 'siril_extraction_failed'),
    ('04_hoo_registration', 'siril_registration_failed'),
])
def test_r_gb_extraction_reports_siril_failures(
    tmp_path: Path, fail: str, error: str, simulated_registered_sequence: Callable[..., None],
) -> None:
    """Un échec de Siril pendant l'extraction ou l'alignement HOO est qualifié."""
    _rgb_extraction_inputs(tmp_path)
    scripts: dict[str, str] = {}
    siril = _rgb_fake_siril(tmp_path, scripts, simulated_registered_sequence, fail=fail)
    assert not _run_rgb_stack(tmp_path, siril, {'drizzle': 'off', 'multiband_filter': R_GB_SETTING})
    report = json.loads((tmp_path / 'final.drizzle.json').read_text())
    assert report['status'] == 'failed' and report['extraction_error'] == error
    assert '04_stacking' not in scripts


def test_r_gb_extraction_refuses_a_single_survivor(
    tmp_path: Path, simulated_registered_sequence: Callable[..., None],
) -> None:
    """Une seule pose après réalignement : échec, jamais une pose dématricée."""
    _rgb_extraction_inputs(tmp_path)
    scripts: dict[str, str] = {}
    siril = _rgb_fake_siril(tmp_path, scripts, simulated_registered_sequence, survivors={1})
    assert not _run_rgb_stack(tmp_path, siril, {'drizzle': 'off', 'multiband_filter': R_GB_SETTING})
    report = json.loads((tmp_path / 'final.drizzle.json').read_text())
    assert report['status'] == 'failed' and report['extraction_error'] == 'single_exposure'
    assert 'single_exposure' not in report and not report.get('stacking_skipped')
    assert '04_applyreg' not in scripts and '04_stacking' not in scripts
    assert not (tmp_path / 'final.fits').exists()


def test_r_gb_extraction_needs_native_cfa_frames(tmp_path: Path) -> None:
    """Des poses sans motif de Bayer ne deviennent jamais un RGB silencieux."""
    files = _rgb_extraction_inputs(tmp_path, bayer=False)
    scripts = []

    class FakeSiril:
        def run_commands(self, script, *args, **kwargs):
            scripts.append(kwargs.get('name'))
            return True

    assert not run_stack(FakeSiril(), files, {'drizzle': 'off', 'multiband_filter': R_GB_SETTING},
                         tmp_path, tmp_path, 'light_', tmp_path / 'final', 'requires 1.2',
                         'stack r_r_light_ rej 3 3 -out=final', 'min')
    report = json.loads((tmp_path / 'final.drizzle.json').read_text())
    assert report['extraction_error'] == 'not_native_cfa'
    assert '04_rgb_extraction' not in scripts and '04_stacking' not in scripts
