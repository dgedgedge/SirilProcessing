"""GHS mathématique, histogrammes, convergence et sélection CPU/CUDA/MPS."""

import argparse
import json
import re
import weakref
from contextlib import nullcontext
from pathlib import Path
from types import ModuleType, SimpleNamespace

import numpy as np
import pytest

from lib.type_defs import JSONReport

from lib.auto_ghs import (
    ComputeBackend,
    GHSOptimizer,
    HistogramAnalyzer,
    ghs_rgb,
    ghs_transfer,
    linear_blackpoint,
)


@pytest.mark.parametrize("B", [-5, -1, -0.2, 0, 0.1, 2, 15])
@pytest.mark.parametrize("D", [0, 0.01, 2, 10])
def test_ghs_monotonic_continuous_normalized(B: float, D: float) -> None:
    """Les quatre primitives et leurs raccords restent bornés et croissants."""
    x = np.unique(np.r_[np.linspace(0, 1, 10001), 0.01, 0.1, 0.8])
    y = ghs_transfer(x, D, B, SP=0.1, LP=0.01, HP=0.8)
    assert np.isfinite(y).all()
    assert y[0] == 0 and y[-1] == 1
    assert np.all(np.diff(y) >= -1e-12)
    if D == 0:
        np.testing.assert_array_equal(x, y)
    for boundary in (0.01, 0.1, 0.8):
        points = np.array([boundary - 1e-10, boundary, boundary + 1e-10])
        assert np.ptp(ghs_transfer(points, D, B, SP=0.1, LP=0.01, HP=0.8)) < 1e-5


def test_siril_reference_vectors() -> None:
    """Les oracles ont été exécutés dans Siril ; tolérance issue de l'écart < 1e-6 mesuré."""
    reference = json.loads(
        (Path(__file__).parent / "data/auto_ghs_siril_1_4_4.json").read_text()
    )
    data = np.asarray(reference["input"], dtype=np.float32)
    for case in reference["cases"]:
        actual = ghs_rgb(data, **case["parameters"])
        np.testing.assert_allclose(actual, case["output"], atol=2e-6, rtol=0)
    np.testing.assert_array_equal(
        linear_blackpoint(data, 0.01),
        np.asarray(reference["blackpoint"]["output"], dtype=np.float32),
    )


@pytest.mark.parametrize(
    "parameters",
    [
        {"D": -1},
        {"D": 11},
        {"D": 1, "B": 16},
        {"D": 1, "SP": 0.1, "LP": 0.2},
        {"D": np.nan},
    ],
)
def test_invalid_parameters(parameters: dict) -> None:
    """Une courbe invalide ne produit jamais un candidat apparemment valide."""
    with pytest.raises(ValueError):
        ghs_transfer(np.array([0.0, 1.0]), **parameters)


def test_histogram_peak_and_quantiles() -> None:
    """Un bruit gaussien a un pic mesurable ; les effectifs log restent verticaux."""
    rng = np.random.default_rng(9)
    data = np.array([rng.normal(0.15, 0.01, (128, 128))] * 3).astype(np.float32)
    analyzer = HistogramAnalyzer(1024)
    state = analyzer.analyze(data, ComputeBackend("cpu"))
    assert state.metrics["peak"] == pytest.approx(0.15, abs=0.005)
    assert state.metrics["range_width"] > 0.05
    assert not state.metrics["peak_ambiguous"]
    assert state.counts.sum() == 128 * 128
    assert len(state.rgb_counts) == 3


def test_constant_stops_and_optimizer_is_deterministic() -> None:
    """Le plateau constant n'est pas une erreur ; l'optimisation est reproductible."""
    backend = ComputeBackend("cpu")
    data = np.full((3, 32, 32), 0.02, dtype=np.float32)
    optimizer = GHSOptimizer()
    result, report = optimizer.optimize(data, "range", argparse.Namespace(), backend)
    np.testing.assert_array_equal(result, data)
    assert report["status"] == "NO_IMPROVEMENT"
    rng = np.random.default_rng(41)
    base = rng.normal(0.02, 0.002, (32, 32))
    data = np.array([base, base * 1.1, base * 0.9], dtype=np.float32)
    args = argparse.Namespace(ghs_max_iterations=2, ghs_bins=512)
    first, report = optimizer.optimize(data, "range", args, backend)
    second, again = optimizer.optimize(data, "range", args, backend)
    np.testing.assert_array_equal(first, second)
    assert report == again
    assert len(report["iterations"]) <= 2
    assert first.max() <= 1


def test_blackpoint_is_first_positive_rgb_value() -> None:
    """BP ignore les zéros et place exactement le premier RGB positif à zéro."""
    backend = ComputeBackend("cpu")
    analyzer = HistogramAnalyzer(1024)
    data = np.array([[[0, 0.02, 0.08]], [[0, 0.03, 0.1]],
                     [[0, 0.04, 0.12]]], dtype=np.float32)
    bp, _ = analyzer.blackpoint(data, backend)
    assert bp == float(data[data > 0].min())
    shifted = linear_blackpoint(data, bp)
    assert shifted[0, 0, 1] == 0
    assert np.all(shifted[data > bp] > 0)
    for constant in (0, 0.1, 1):
        bp, _ = analyzer.blackpoint(np.full((3, 8, 8), constant), backend)
        assert bp == 0


@pytest.mark.parametrize("device", ["numpy", "torch-cpu", "torch-cuda"])
def test_blackpoint_never_exceeds_one_by_float32_rounding(device: str) -> None:
    """Aucun dépassement de 1 par arrondi float32 ; une entrée > 1 n'est pas bornée.

    Avec 1 - BP calculé en float64 et un numérateur float32, x = 1 donnait
    1 + 1 ulp pour une partie des BP : le JPEG d'essai, contrôlé par
    validate_rgb, échouait alors sur ce seul arrondi.
    """
    points = np.random.default_rng(0).uniform(1e-4, 0.2, 2000)
    data = np.array([1, np.nextafter(np.float32(1), np.float32(0)), 0.5, 1.5],
                    dtype=np.float32)
    raw = np.array([(data - float(bp)) / (1 - float(bp)) for bp in points])
    assert (raw[:, :2] > 1).any()  # le défaut corrigé existe sur ces BP
    if device == "numpy":
        xp, convert, values = np, np.asarray, data
    else:
        torch = pytest.importorskip("torch")
        from lib.torch_backend import TorchArrayAPI

        name = device.removeprefix("torch-")
        if name == "cuda" and not torch.cuda.is_available():
            pytest.skip("CUDA indisponible")
        xp = TorchArrayAPI(SimpleNamespace(torch=torch, name=name, device=torch.device(name)))
        convert, values = (lambda t: t.cpu().numpy()), torch.from_numpy(data).to(name)
    for bp in points:
        shifted = convert(linear_blackpoint(values, float(bp), xp=xp))
        assert shifted.dtype == np.float32
        assert shifted[:3].max() <= 1
        assert shifted[3] > 1


@pytest.mark.parametrize("target", [0.8, 0.9, 1.0])
def test_optimizer_completes_dynamic_range(target: float) -> None:
    """RANGE atteint la cible paramétrée sur un fond peu étendu."""
    base = np.linspace(0.02, 0.03, 32 * 32).reshape(32, 32)
    data = np.array([base, base * 0.9, base * 0.8], dtype=np.float32)
    output, report = GHSOptimizer().optimize(
        data, "range", argparse.Namespace(
            ghs_max_iterations=1, ghs_bins=512, ghs_dynamic_target=target,
        ), ComputeBackend("cpu"),
    )
    dynamic = report["dynamic_range"]
    assert dynamic["target_reached"]
    assert np.ptp(output) >= target - 1e-6
    assert 0 <= output.min() <= output.max() <= 1
    assert dynamic["iterations"]
    assert dynamic["stop_reason"] == "target reached"
    assert all(record["gain"] <= 2 for record in dynamic["iterations"])
    assert all(record["BP"] > 0 for record in dynamic["iterations"])
    distance = float(data.min())-report["iterations"][0]["BP"]
    assert np.finfo(data.dtype).eps <= distance <= 2*np.finfo(data.dtype).eps


def test_dynamic_range_bound_and_already_wide_input() -> None:
    """La boucle respecte sa borne, n'invente rien sur constante et préserve le gamut."""
    optimizer = GHSOptimizer()
    analyzer = HistogramAnalyzer(512)
    backend = ComputeBackend("cpu")
    narrow = np.linspace(0, 1e-6, 3 * 32 * 32).reshape(3, 32, 32).astype(np.float32)
    output, report, history = optimizer.expand_dynamic_range(
        narrow, analyzer, backend, 0.9, 1,
    )
    assert not report["target_reached"]
    assert report["stop_reason"] == "max_iterations"
    assert len(history) == len(report["iterations"]) == 1
    for data in (narrow * 1e6, np.zeros_like(narrow), np.full_like(narrow, 0.1)):
        output, report, history = optimizer.expand_dynamic_range(
            data, analyzer, backend, 0.9, 32,
        )
        np.testing.assert_array_equal(output, data)
        assert history == report["iterations"] == []


@pytest.mark.parametrize("target", [0, -0.1, 1.1, float("nan"), float("inf")])
def test_dynamic_target_validation(target: float) -> None:
    """Une cible invalide est refusée avant tout calcul."""
    with pytest.raises(ValueError, match="ghs-dynamic-target"):
        GHSOptimizer.options(argparse.Namespace(ghs_dynamic_target=target))


def test_default_dynamic_target_is_full_starless_range() -> None:
    """Les défauts visent [0,1] et une égalisation à 0,7, avec surcharge possible."""
    assert GHSOptimizer.options(argparse.Namespace()).ghs_dynamic_target == 1.0
    assert GHSOptimizer.options(argparse.Namespace()).ghs_histogram_strength == 0.7
    overridden = GHSOptimizer.options(argparse.Namespace(ghs_dynamic_target=0.8))
    assert overridden.ghs_dynamic_target == 0.8


@pytest.mark.parametrize('engine', ['AutoGHS', 'Couleur finale'])
def test_backend_without_accelerator_warns_and_uses_cpu(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, engine: str,
) -> None:
    """Sans CUDA ni MPS, auto choisit le CPU avant calcul et l'annonce."""
    pytest.importorskip('torch')
    from lib.torch_backend import TorchComputeBackend

    monkeypatch.setattr(TorchComputeBackend, '_select_device', lambda self, requested: 'cpu')
    assert ComputeBackend('auto', engine=engine).name == 'cpu'
    assert any(r.levelname == 'WARNING' and engine in r.message
               and 'CUDA et MPS indisponibles' in r.message for r in caplog.records)
    caplog.clear()
    assert ComputeBackend('cpu', engine=engine).name == 'cpu'
    assert not [r for r in caplog.records if r.levelname == 'WARNING']


def test_backend_missing_torch_and_no_midrun_fallback(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    """Auto choisit CPU avant calcul ; GPU forcé et panne de calcul sont fatals."""
    import lib.torch_backend as torch_backend

    def unavailable(name: str) -> None:
        """Simule une installation sans PyTorch."""
        raise ImportError("no torch")

    monkeypatch.setattr(torch_backend.importlib, "import_module", unavailable)
    assert ComputeBackend("auto").name == "cpu"
    assert any(record.levelname == 'WARNING' and 'no torch' in record.message
               and 'AutoGHS' in record.message for record in caplog.records)
    for forced in ("cuda", "mps"):
        with pytest.raises(RuntimeError, match=f"{forced} indisponibles"):
            ComputeBackend(forced)
    monkeypatch.undo()
    backend = ComputeBackend("cpu")

    def fail(*args, **kwargs):
        """Simule une panne après initialisation du moteur."""
        raise RuntimeError("injected CUDA failure")

    monkeypatch.setattr("lib.auto_ghs.ghs_rgb", fail)
    rng = np.random.default_rng(77)
    data = rng.uniform(0.01, 0.03, (3, 32, 32)).astype(np.float32)
    with pytest.raises(RuntimeError, match="injected CUDA failure"):
        GHSOptimizer().optimize(data, "range", argparse.Namespace(), backend)


def test_cuda_parity_when_available() -> None:
    """Compare les deux moteurs sur les mêmes pixels quand PyTorch CUDA est disponible."""
    try:
        backend = ComputeBackend("cuda")
    except RuntimeError:
        pytest.skip("PyTorch CUDA indisponible")
    data = np.random.default_rng(59).uniform(0, 1, (3, 32, 32)).astype(np.float32)
    actual = backend.numpy(
        ghs_rgb(backend.xp.asarray(data), 2, 15, 0.12, xp=backend.xp)
    )
    np.testing.assert_allclose(actual, ghs_rgb(data, 2, 15, 0.12), atol=2e-6, rtol=0)


@pytest.mark.parametrize("policy", ["off", "balanced", "enhanced"])
def test_chroma_rgb_direction_and_gamut(policy: str) -> None:
    """La chroma optionnelle conserve la direction RGB, le gris et les bornes."""
    from lib.auto_ghs import render_chroma

    data = np.random.default_rng(71).uniform(0, 1, (3, 32, 32)).astype(np.float32)
    output = render_chroma(data, policy)
    light = data.mean(axis=0)
    np.testing.assert_allclose(output.mean(axis=0), light, atol=2e-7)
    assert output.min() >= 0 and output.max() <= 1
    if policy == "off":
        np.testing.assert_array_equal(output, data)
    else:
        delta = data - light[None]
        rendered_delta = output - light[None]
        cross = np.cross(delta, rendered_delta, axisa=0, axisb=0)
        assert abs(cross).max() < 2e-7
        assert np.ptp(output, axis=0).mean() >= np.ptp(data, axis=0).mean()
        gray = np.full_like(data, 0.2)
        np.testing.assert_allclose(render_chroma(gray, policy), gray, atol=1e-7)


@pytest.mark.parametrize("policy", ["balanced", "enhanced"])
def test_chroma_at_gamut_bounds_stays_in_unit_range(policy: str) -> None:
    """Un gain limité par une borne ne laisse aucun arrondi hors de [0,1].

    Un canal nul ou saturé impose un gain unité. L'ancienne forme
    light + gain·delta donnait environ -6e-8 ou 1+1e-7, refusés par
    validate_rgb avant le GHS de présentation (#288).
    """
    from lib.auto_ghs import render_chroma
    from lib.star_separation import validate_rgb

    data = np.random.default_rng(288).uniform(0, 1, (3, 200, 200)).astype(np.float32)
    data[0, :, :100] = 0
    data[1, :100] = 1
    output = render_chroma(data, policy)
    assert output.min() >= 0 and output.max() <= 1
    validate_rgb(output)


@pytest.mark.parametrize("policy", ["balanced", "enhanced"])
def test_chroma_keeps_half_of_channel_headroom(policy: str) -> None:
    """Un canal faible d'une zone saturée garde sa texture, jamais fixé à 0.

    Zone rouge bruitée : l'ancienne borne dure mettait le bleu exactement à 0
    sur 46 % des pixels en enhanced. Chaque canal parcourt désormais au plus
    la moitié de sa distance à 0 ou à 1.
    """
    from lib.auto_ghs import render_chroma

    rng = np.random.default_rng(301)
    color = np.array([0.30, 0.20, 0.03])[:, None, None]
    data = np.clip(color + rng.normal(0, 0.01, (3, 200, 200)), 0, 1).astype(np.float32)
    output = render_chroma(data, policy)
    tolerance = 4 * np.finfo(np.float32).eps
    assert (output >= 0.5 * data - tolerance).all()
    assert (1 - output >= 0.5 * (1 - data) - tolerance).all()
    assert np.count_nonzero(output == 0) == np.count_nonzero(data == 0)
    assert np.ptp(output, axis=0).mean() > np.ptp(data, axis=0).mean()


@pytest.mark.parametrize("engine", ["numpy", "torch"])
def test_chroma_projection_refuses_more_than_roundoff(engine: str) -> None:
    """La projection n'écrête que l'arrondi : une entrée à 1+1e-3 est refusée."""
    from lib.auto_ghs import render_chroma

    xp, convert = np, np.asarray
    if engine == "torch":
        torch = pytest.importorskip("torch")
        from lib.torch_backend import TorchArrayAPI

        xp = TorchArrayAPI(SimpleNamespace(torch=torch, name="cpu", device=torch.device("cpu")))
        convert = torch.from_numpy
    data = np.random.default_rng(302).uniform(0, 1, (3, 200, 200)).astype(np.float32)
    data[0, :, :100] = 0
    data[1, :100] = 1
    output = render_chroma(convert(data.copy()), "enhanced", xp=xp)
    assert float(output.min()) >= 0 and float(output.max()) <= 1
    data[2, 0, 0] = 1 + 1e-3
    with pytest.raises(ValueError, match="hors de \\[0,1\\]"):
        render_chroma(convert(data.copy()), "enhanced", xp=xp)
    data[2, 0, 0] = np.nan
    with pytest.raises(ValueError, match="hors de \\[0,1\\]"):
        render_chroma(convert(data), "enhanced", xp=xp)


def test_auto_cuda_selection_vram_guard_and_fatal_runtime(monkeypatch: pytest.MonkeyPatch) -> None:
    """Un double CUDA valide la sélection et la panne sans prétendre tester le matériel."""
    torch = pytest.importorskip('torch')
    from lib.torch_backend import TorchArrayAPI, TorchComputeBackend

    monkeypatch.setattr(TorchComputeBackend, '_select_device', lambda self, requested: 'cuda')
    monkeypatch.setattr(TorchComputeBackend, '_preflight', lambda self: None)
    monkeypatch.setattr('lib.torch_backend.release_accelerator_memory', lambda stage, collect=True: None)
    monkeypatch.setattr(torch.cuda, 'mem_get_info', lambda device: (10000, 20000))
    assert ComputeBackend("auto", 1000).name == "cuda"
    assert ComputeBackend("auto", 9000).name == "cpu"
    fits_budget = GHSOptimizer.estimate_working_bytes((3, 4, 4), 262144)
    mosaic_budget = GHSOptimizer.estimate_working_bytes((3, 5, 5), 262144)
    assert ComputeBackend('auto', fits_budget).name == 'cuda'
    oversized = ComputeBackend('auto', mosaic_budget)
    assert oversized.name == 'cpu' and oversized.required_bytes == mosaic_budget
    with pytest.raises(RuntimeError, match="cuda insuffisante"):
        ComputeBackend("cuda", 9000)
    backend = ComputeBackend("cuda", 1000)
    assert backend.device['free_bytes'] == 10000

    def failure(*args, **kwargs):
        """Panne après sélection : aucun moteur de remplacement n'est construit."""
        raise RuntimeError("CUDA runtime failed")

    monkeypatch.setattr(TorchArrayAPI, "asarray", failure)
    with pytest.raises(RuntimeError, match="CUDA runtime failed"):
        GHSOptimizer().optimize(
            np.full((3, 8, 8), 0.01, dtype=np.float32),
            "range",
            argparse.Namespace(),
            backend,
        )
    assert backend.name == "cuda"


def test_single_strategy_processor_contract(tmp_path: Path) -> None:
    """Le moteur GHS seul utilise RANGE par défaut et conserve le contrat FITS/rapport."""
    from astropy.io import fits

    source = tmp_path / "background.fits"
    data = np.random.default_rng(39).uniform(0.01, 0.03, (3, 16, 16)).astype(np.float32)
    fits.writeto(source, data)
    optimizer = GHSOptimizer()
    result = optimizer.post_process(
        source,
        tmp_path / "range.json",
        argparse.Namespace(
            compute_backend="cpu", ghs_max_iterations=1
        ),
    )
    assert Path(result["output_image"]).is_file()
    assert fits.getheader(result["output_image"])["SPNLIN"]
    assert fits.getheader(result["output_image"])["SPROLE"] == "STARLESS"


@pytest.mark.parametrize('legacy', ['both', 'peak', 'range'])
def test_obsolete_strategy_is_normalized_from_config_cli_and_api(
    tmp_path: Path, legacy: str,
) -> None:
    """Normalise les anciens choix vers RANGE sans réécrire la configuration."""
    from lib.config import Config

    path = tmp_path / 'settings.json'
    path.write_text(json.dumps({'ghs_strategy': legacy}))
    before = path.read_bytes()
    config = Config(path)
    parser = argparse.ArgumentParser()
    config.register(GHSOptimizer, parser)
    assert config.parse_args(parser, []).ghs_strategy == 'range'
    assert config.parse_args(parser, ['--ghs-strategy', legacy]).ghs_strategy == 'range'
    assert GHSOptimizer.options(argparse.Namespace(ghs_strategy=legacy)).ghs_strategy == 'range'
    assert '--ghs-strategy' not in parser.format_help()
    assert path.read_bytes() == before


def test_removed_peak_engine_is_not_executable() -> None:
    """Un appel direct ne peut plus déclencher une optimisation PEAK."""
    data = np.full((3, 8, 8), .1, dtype='f4')
    with pytest.raises(ValueError, match='Seule la stratégie range'):
        GHSOptimizer().optimize(data, 'peak', argparse.Namespace(), ComputeBackend('cpu'))


@pytest.mark.parametrize("limit", [0, 65, 1.5])
def test_dynamic_iteration_limit_validation(limit: float) -> None:
    """La boucle ne peut pas recevoir une limite non entière ou hors bornes."""
    with pytest.raises(ValueError, match="ghs-dynamic-max-iterations"):
        GHSOptimizer.options(argparse.Namespace(ghs_dynamic_max_iterations=limit))


@pytest.mark.parametrize("strength", [0.5, 0.7, 1.0])
def test_histogram_balancing_spreads_concentrated_intensities(strength: float) -> None:
    """L'égalisation étale un histogramme concentré et garde une courbe monotone."""
    level = np.linspace(0, 1, 128 * 128, dtype=np.float32).reshape(128, 128) ** 3
    data = np.array([level] * 3)
    output, report = GHSOptimizer().balance_histogram(
        data, HistogramAnalyzer(512), ComputeBackend("cpu"), strength, 4,
    )
    before = np.histogram(data[0], bins=32, range=(0, 1))[0]
    after = np.histogram(output[0], bins=32, range=(0, 1))[0]
    assert np.std(after) < np.std(before)
    assert np.all(np.diff(output[0].ravel()) >= 0)
    assert output.min() == 0 and output.max() == 1
    assert report["after"]["range_width"] > report["before"]["range_width"]


def test_histogram_balancing_preserves_colors_and_disable() -> None:
    """Le gain lié conserve les ratios et le gamut ; zéro reproduit l'entrée."""
    level = np.linspace(0.01, 0.8, 1024, dtype=np.float32).reshape(32, 32) ** 2
    data = np.array([level, 0.7 * level, 0.3 * level])
    optimizer, analyzer, backend = GHSOptimizer(), HistogramAnalyzer(512), ComputeBackend("cpu")
    output, report = optimizer.balance_histogram(data, analyzer, backend, 0.5, 4)
    np.testing.assert_allclose(output[1], 0.7 * output[0], atol=1e-7)
    np.testing.assert_allclose(output[2], 0.3 * output[0], atol=1e-7)
    assert output.min() >= 0 and output.max() <= 1
    disabled, report = optimizer.balance_histogram(data, analyzer, backend, 0, 4)
    np.testing.assert_array_equal(disabled, data)
    assert report["status"] == "disabled"
    constant = np.full_like(data, 0.1)
    output, report = optimizer.balance_histogram(constant, analyzer, backend, 1, 4)
    np.testing.assert_array_equal(output, constant)


def test_piecewise_balance_reduces_strength_against_a_fixed_reference() -> None:
    """La CDF réduit sa force plutôt que de transformer une pente en plateau."""
    centers = (np.arange(128)+.5)/128
    counts = np.rint(1000*10**(-2*centers)).astype(int)
    counts[4] = 20000
    levels = np.concatenate([
        (index+(np.arange(size)+.5)/size)/128 for index, size in enumerate(counts)
    ]).astype('f4')
    data = np.broadcast_to(levels, (3, 1, len(levels))).copy()
    original = data.copy()
    options = GHSOptimizer.options(argparse.Namespace(ghs_histogram_model='piecewise'))
    output, report = GHSOptimizer().balance_histogram(
        data, HistogramAnalyzer(), ComputeBackend('cpu'), .7, 4, options,
    )
    assert report['status'] == 'applied'
    assert 0 < report['strength'] < .7
    attempts = report['full_validation']
    assert any('slope ratio' in reason for reason in attempts[0]['rejections'])
    assert not attempts[-1]['rejections']
    for index, attempt in enumerate(attempts):
        assert attempt['parameters']['strength'] == pytest.approx(.7/2**index)
        assert attempt['profile']['shape_preservation']['drop_retention'] == pytest.approx(
            attempt['profile']['shape']['drop_dex']/report['shape_reference']['shape']['drop_dex'],
        )
    assert report['shape_preservation']['achieved']
    assert np.all(np.diff(output[0, 0]) >= 0)
    np.testing.assert_array_equal(data, original)
    np.testing.assert_array_equal(output[0], output[1])


def test_piecewise_balance_preserves_input_without_a_measurable_reference() -> None:
    """Une plage trop étroite ne fournit pas de certification de forme fictive."""
    data = np.broadcast_to(np.linspace(.01, .02, 1000, dtype='f4'), (3, 1, 1000)).copy()
    options = GHSOptimizer.options(argparse.Namespace(ghs_histogram_model='piecewise'))
    output, report = GHSOptimizer().balance_histogram(
        data, HistogramAnalyzer(), ComputeBackend('cpu'), .7, 4, options,
    )
    np.testing.assert_array_equal(output, data)
    assert report['reason'] == 'unmeasurable histogram shape'
    assert report['strength'] == 0
    assert not report['full_validation']


@pytest.mark.parametrize("option,value", [
    ("ghs_histogram_strength", -0.1), ("ghs_histogram_strength", 1.1),
    ("ghs_histogram_clip", 0.5), ("ghs_histogram_clip", float("nan")),
])
def test_histogram_parameters_are_validated(option: str, value: float) -> None:
    """Les paramètres d'égalisation sont validés avant l'optimisation."""
    with pytest.raises(ValueError, match="égalisation"):
        GHSOptimizer.options(argparse.Namespace(**{option: value}))


@pytest.mark.parametrize("strength", [-0.01, 10.01, float("nan"), float("inf")])
def test_final_strength_validation(strength: float) -> None:
    """La configuration et l’appel direct rejettent les forces hors domaine."""
    with pytest.raises(ValueError, match="ghs-final-strength"):
        GHSOptimizer.options(argparse.Namespace(ghs_final_strength=strength))
    with pytest.raises(ValueError, match="ghs-final-strength"):
        GHSOptimizer().final_stretch(
            np.full((3, 8, 8), .04, dtype=np.float32), HistogramAnalyzer(256),
            ComputeBackend("cpu"), strength,
        )


def test_fixed_final_stretch_keeps_reference_curve_and_endpoints() -> None:
    """Le mode fixe reste disponible pour comparer la courbe historique."""
    gray = np.linspace(0, 1, 1024, dtype=np.float32).reshape(32, 32)
    data = np.stack([gray, gray, gray])
    output, report = GHSOptimizer().final_stretch(
        data, HistogramAnalyzer(512), ComputeBackend("cpu"), 1.25, mode="fixed",
    )
    np.testing.assert_allclose(output, ghs_rgb(data, 1.25, B=0, SP=0, LP=0, HP=1))
    assert output[0, 1, 1] > data[0, 1, 1]
    assert output[0, 0, 0] == 0 and output[0, -1, -1] == 1
    assert np.all(np.diff(output[0].ravel()) >= 0)
    assert report["status"] == "applied"
    assert report["parameters"] == {"D": 1.25, "B": 0, "SP": 0, "LP": 0, "HP": 1}
    assert report["after"]["nonfinite_count"] == 0


def test_final_stretch_disable_constant_and_invalid_input() -> None:
    """Zéro et les constantes sont préservés ; une entrée NaN reste une erreur."""
    optimizer, analyzer, backend = GHSOptimizer(), HistogramAnalyzer(256), ComputeBackend("cpu")
    data = np.random.default_rng(96).uniform(0, .2, (3, 16, 16)).astype(np.float32)
    disabled, report = optimizer.final_stretch(data, analyzer, backend, 0)
    np.testing.assert_array_equal(disabled, data)
    assert report["status"] == "disabled"
    constant = np.full_like(data, .04)
    output, report = optimizer.final_stretch(constant, analyzer, backend, 1.25)
    np.testing.assert_array_equal(output, constant)
    assert report["status"] == "constant distribution"
    data[0, 0, 0] = np.nan
    with pytest.raises(ValueError, match="NaN/Inf"):
        optimizer.final_stretch(data, analyzer, backend, 1.25)


@pytest.mark.parametrize("chroma", ["off", "enhanced"])
def test_final_stretch_is_after_chroma_and_before_publication(
    chroma: str,
) -> None:
    """L’option ne change pas la recherche et reproduit l’étirement du fond déjà rendu."""
    base = np.random.default_rng(141).normal(.02, .003, (24, 24))
    data = np.array([base * 1.1, base, base * .9], dtype=np.float32)
    args = argparse.Namespace(
        ghs_max_iterations=1, ghs_bins=256, ghs_chroma=chroma, ghs_final_strength=0,
        ghs_final_mode="fixed",
    )
    optimizer, backend = GHSOptimizer(), ComputeBackend("cpu")
    baseline, old = optimizer.optimize(data, "range", args, backend)
    args.ghs_final_strength = 1.25
    output, new = optimizer.optimize(data, "range", args, backend)
    np.testing.assert_allclose(
        output, ghs_rgb(baseline, 1.25, B=0, SP=0, LP=0, HP=1), atol=1e-7,
    )
    assert old["iterations"] == new["iterations"]
    assert old["chroma_diagnostics"] == new["chroma_diagnostics"]
    assert old["presentation_stretch"]["status"] == "disabled"
    assert new["presentation_stretch"]["status"] == "applied"
    assert GHSOptimizer.options(argparse.Namespace()).ghs_final_strength == 1.25


@pytest.mark.parametrize('device', ['cuda', 'mps'])
def test_release_unused_gpu_pool_keeps_cpu_noop_and_propagates_errors(
    monkeypatch: pytest.MonkeyPatch, device: str,
) -> None:
    """Le ménage ne vide que le cache libre PyTorch du GPU choisi, sans masquer une panne."""
    from types import SimpleNamespace

    calls = []
    torch = SimpleNamespace(cuda=SimpleNamespace(empty_cache=lambda: calls.append('cuda')),
                            mps=SimpleNamespace(empty_cache=lambda: calls.append('mps')))
    backend = ComputeBackend('cpu')
    monkeypatch.setattr(backend.accelerator, 'torch', torch)
    backend.release_unused_memory()
    assert not calls
    monkeypatch.setattr(backend, 'name', device)
    backend.release_unused_memory()
    assert calls == [device]

    def failure() -> None:
        """Simule une panne de pilote pendant le nettoyage."""
        raise RuntimeError('GPU cache failure')

    monkeypatch.setattr(getattr(torch, device), 'empty_cache', failure)
    with pytest.raises(RuntimeError, match='GPU cache failure'):
        backend.release_unused_memory()


@pytest.fixture
def cuda_memory_backend(monkeypatch: pytest.MonkeyPatch) -> tuple[ComputeBackend, type[RuntimeError], list[str]]:
    """Fournit un backend CUDA simulé dont seule la saturation est récupérable."""
    torch = pytest.importorskip('torch')
    calls = []
    backend = ComputeBackend('cpu')
    monkeypatch.setattr(backend.accelerator, 'torch', torch)
    monkeypatch.setattr(backend, 'name', 'cuda')
    monkeypatch.setattr(backend, 'requested', 'auto')
    monkeypatch.setattr(backend, 'release_unused_memory', lambda: calls.append('free'))
    return backend, torch.OutOfMemoryError, calls


def test_auto_cuda_oom_retries_from_original_after_releasing_failed_frames(
    monkeypatch: pytest.MonkeyPatch, cuda_memory_backend: tuple[ComputeBackend, type[RuntimeError], list[str]],
) -> None:
    """La reprise utilise les sources intactes, libère le GPU et consigne le CPU."""
    backend, memory_error, calls = cuda_memory_backend
    optimizer = GHSOptimizer()
    source = np.full((3, 4, 4), .1, dtype='f4')
    stars = source * .2
    reference = source.copy()
    released = []
    def release() -> None:
        """Les tableaux de la pile interrompue sont déjà libérés avant la réserve."""
        assert released and released[0]() is None
        calls.append('free')

    monkeypatch.setattr(backend, 'release_unused_memory', release)

    def run(
        data: np.ndarray, strategy: str, args: argparse.Namespace,
        current_backend: ComputeBackend, rendered_stars: np.ndarray | None,
        headroom: float,
    ) -> tuple[np.ndarray, JSONReport]:
        """Retient un temporaire dans la pile interrompue puis simule la reprise."""
        calls.append(current_backend.name)
        assert data is source and rendered_stars is stars and headroom == .95
        if current_backend.name == 'cuda':
            temporary = np.ones(1024)
            released.append(weakref.ref(temporary))
            raise memory_error('VRAM exhausted')
        assert released[0]() is None
        return data.copy(), {'status': 'SUCCESS'}

    monkeypatch.setattr(optimizer, '_optimize_once', run)
    result, report = optimizer.optimize(source, 'range', argparse.Namespace(), backend, stars)
    np.testing.assert_array_equal(result, reference)
    np.testing.assert_array_equal(source, reference)
    assert calls == ['cuda', 'free', 'cpu']
    assert backend.name == 'cpu' and backend.requested == 'auto'
    assert backend.xp is np and backend.device['fallback_from'] == 'cuda'
    assert report['backend_fallback']['reason'] == 'VRAM exhausted'


@pytest.mark.parametrize('device,message,retried', [
    ('mps', 'MPS backend out of memory (MPS allocated: 7.9 GB)', True),
    ('mps', 'MPS kernel failure', False),
    ('cuda', 'MPS backend out of memory', False),
])
def test_mps_out_of_memory_message_triggers_cpu_retry(
    monkeypatch: pytest.MonkeyPatch, cuda_memory_backend: tuple[ComputeBackend, type[RuntimeError], list[str]],
    device: str, message: str, retried: bool,
) -> None:
    """MPS signale la saturation par un RuntimeError : seul son message déclenche la reprise."""
    backend, _, calls = cuda_memory_backend
    monkeypatch.setattr(backend, 'name', device)
    optimizer = GHSOptimizer()

    def run(
        data: np.ndarray, strategy: str, args: argparse.Namespace,
        current_backend: ComputeBackend, *rest: object,
    ) -> tuple[np.ndarray, JSONReport]:
        """Échoue sur le GPU, réussit sur CPU."""
        calls.append(current_backend.name)
        if current_backend.name != 'cpu':
            raise RuntimeError(message)
        return data.copy(), {'status': 'SUCCESS'}

    monkeypatch.setattr(optimizer, '_optimize_once', run)
    source = np.zeros((3, 2, 2), dtype='f4')
    if retried:
        _, report = optimizer.optimize(source, 'range', argparse.Namespace(), backend)
        assert calls == ['mps', 'free', 'cpu'] and backend.device['fallback_from'] == 'mps'
        assert report['backend_fallback']['from'] == 'mps'
    else:
        with pytest.raises(RuntimeError, match=re.escape(message)):
            optimizer.optimize(source, 'range', argparse.Namespace(), backend)
        assert calls == [device] and backend.name == device


@pytest.mark.parametrize('requested,error_kind', [('cuda','device'), ('auto','host'), ('auto','runtime')])
def test_cuda_retry_does_not_mask_other_errors(
    monkeypatch: pytest.MonkeyPatch, cuda_memory_backend: tuple[ComputeBackend, type[RuntimeError], list[str]],
    requested: str, error_kind: str,
) -> None:
    """CUDA forcé, RAM hôte et panne de calcul ne déclenchent aucune reprise."""
    backend, device_error, calls = cuda_memory_backend
    monkeypatch.setattr(backend, 'requested', requested)
    error_type = device_error if error_kind == 'device' else (MemoryError if error_kind == 'host' else RuntimeError)
    optimizer = GHSOptimizer()

    def fail(*args: object, **kwargs: object) -> None:
        """Échoue avant toute sélection d'un rendu."""
        calls.append('cuda')
        raise error_type('failure')

    monkeypatch.setattr(optimizer, '_optimize_once', fail)
    with pytest.raises(error_type, match='failure'):
        optimizer.optimize(np.zeros((3, 2, 2)), 'range', argparse.Namespace(), backend)
    assert calls == ['cuda'] and backend.name == 'cuda'


def test_cpu_retry_failure_is_not_retried_again(
    monkeypatch: pytest.MonkeyPatch, cuda_memory_backend: tuple[ComputeBackend, type[RuntimeError], list[str]],
) -> None:
    """Une reprise CPU qui échoue reste une erreur, sans boucle de reprises."""
    backend, device_error, calls = cuda_memory_backend
    optimizer = GHSOptimizer()

    def fail(
        data: np.ndarray, strategy: str, args: argparse.Namespace,
        current_backend: ComputeBackend, *rest: object,
    ) -> None:
        """Simule une saturation GPU suivie d'une RAM hôte insuffisante."""
        calls.append(current_backend.name)
        if current_backend.name == 'cuda':
            raise device_error('VRAM')
        raise MemoryError('host memory')

    monkeypatch.setattr(optimizer, '_optimize_once', fail)
    with pytest.raises(MemoryError, match='host memory'):
        optimizer.optimize(np.zeros((3, 2, 2)), 'range', argparse.Namespace(), backend)
    assert calls == ['cuda', 'free', 'cpu']


@pytest.mark.parametrize('shape,block,expected', [((3, 1, 1), 262144, 480),
                                               ((3, 2950, 7828), 262144, 4509276672)])
def test_ghs_vram_estimate_uses_final_rgb_geometry(shape: tuple[int, int, int], block: int, expected: int) -> None:
    """Les tailles réelles incluent le plein champ float32 et les blocs float64."""
    assert GHSOptimizer.estimate_working_bytes(shape, block) == expected


@pytest.mark.parametrize('shape,block', [((1, 10, 10), 256), ((3, 0, 10), 256),
                                        ((3, 10, 10), 0), ((3, 10, 10), True)])
def test_invalid_vram_geometry_or_block_is_rejected(shape: tuple[int, int, int], block: int) -> None:
    """Une taille invalide ne peut sous-estimer silencieusement la mémoire."""
    with pytest.raises(ValueError):
        GHSOptimizer.estimate_working_bytes(shape, block)



def test_cuda_memory_limit_triggers_automatic_cpu_retry() -> None:
    """Une saturation réelle PyTorch CUDA après sélection auto reproduit le résultat CPU."""
    backend = ComputeBackend('auto')
    if backend.name != 'cuda':
        pytest.skip('CUDA indisponible pour limiter la mémoire réelle')
    torch = backend.accelerator.torch
    # Plus de 1 Mo par plan complet : PyTorch doit réserver un nouveau segment,
    # au lieu de réutiliser le petit segment gardé par le précontrôle.
    source = .01 + .1 * np.random.default_rng(5).random((3, 384, 384), dtype=np.float32)
    reference = source.copy()
    args = argparse.Namespace(
        compute_backend='auto', ghs_max_iterations=1, ghs_quartile_iterations=0,
        ghs_final_strength=0, ghs_histogram_strength=0, ghs_dynamic_max_iterations=1,
    )
    torch.cuda.empty_cache()
    try:
        # Quelques octets autorisés : toute nouvelle réserve CUDA échoue.
        torch.cuda.set_per_process_memory_fraction(1e-9)
        output, report = GHSOptimizer().optimize(source, 'range', args, backend)
    finally:
        torch.cuda.set_per_process_memory_fraction(1.0)
        torch.cuda.empty_cache()
    expected, _ = GHSOptimizer().optimize(source, 'range', args, ComputeBackend('cpu'))
    np.testing.assert_array_equal(output, expected)
    np.testing.assert_array_equal(source, reference)
    assert backend.name == 'cpu' and backend.requested == 'auto'
    assert report['backend_fallback']['from'] == 'cuda'
    assert report['backend_fallback']['to'] == 'cpu'


def test_cdf_cannot_accept_a_blackpoint_budget_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    """Une forme admissible ne masque pas un dépassement cumulatif du BP en préparation."""
    import lib.auto_ghs as module
    from lib.ghs_blackpoint import HistogramBlackpointNormalizer

    source = np.repeat(np.linspace(.01, .8, 1024, dtype='f4').reshape(1, 32, 32), 3, axis=0)

    def exhausted(
        image: np.ndarray, *args: object, **kwargs: object,
    ) -> tuple[np.ndarray, JSONReport]:
        """Isole la garde cumulée des statistiques de forme de la CDF."""
        return image, dict(BP=0., loss_fraction=.002, status='budget exhausted')

    monkeypatch.setattr(HistogramBlackpointNormalizer, 'apply', staticmethod(exhausted))
    monkeypatch.setattr(module, 'piecewise_histogram_profile', lambda *args: {'measurable': True})
    monkeypatch.setattr(module, 'compare_histogram_shapes', lambda *args, **kwargs: dict(achieved=True, rejections=[]))
    args = GHSOptimizer.options(argparse.Namespace())
    output, report = GHSOptimizer().balance_histogram(
        source, HistogramAnalyzer(), ComputeBackend('cpu'), .35, 4., shape_options=args,
    )
    assert report['status'] == 'no admissible improvement'
    assert report['full_validation']
    assert all(r['rejections'] == ['cumulative blackpoint loss'] for r in report['full_validation'])
    np.testing.assert_array_equal(output, source)


def test_background_optimization_is_independent_of_rendered_stars(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Deux couches stellaires et réserves distinctes donnent le même fond et audit."""
    from lib.ghs_log_render import LogHistogramRenderer

    rng = np.random.default_rng(74)
    source = rng.uniform(0.01, 0.3, (3, 24, 24)).astype(np.float32)
    reference = source.copy()
    optimizer = GHSOptimizer()
    original_final = optimizer.final_stretch
    original_search = LogHistogramRenderer.search
    calls = {"presentation": 0, "histogram": 0}

    def check_final(*args: object, **kwargs: object) -> tuple[np.ndarray, JSONReport]:
        """Vérifie l'absence d'étoiles tout en exécutant la recherche réelle."""
        assert len(args) == 6
        assert kwargs.get("stars") is None
        calls["presentation"] += 1
        return original_final(*args, **kwargs)

    def check_search(
        self: LogHistogramRenderer, data: np.ndarray, analyzer: HistogramAnalyzer,
        backend: ComputeBackend, args: argparse.Namespace,
        stars: np.ndarray | None = None, headroom: float = 0.95,
        **kwargs: object,
    ) -> tuple[np.ndarray, JSONReport]:
        """Contrôle aussi la recherche histogramme réelle, sans recomposition."""
        assert stars is None
        calls["histogram"] += 1
        return original_search(self, data, analyzer, backend, args, stars, headroom, **kwargs)

    monkeypatch.setattr(optimizer, "final_stretch", check_final)
    monkeypatch.setattr(LogHistogramRenderer, "search", check_search)
    options = argparse.Namespace(
        ghs_max_iterations=1, ghs_bins=256, ghs_quartile_iterations=1,
        ghs_dynamic_max_iterations=1,
    )
    first, report = optimizer.optimize(
        source, "range", options, ComputeBackend("cpu"),
        rendered_stars=np.zeros_like(source), headroom=0.95,
    )
    second, again = optimizer.optimize(
        source, "range", options, ComputeBackend("cpu"),
        rendered_stars=np.full_like(source, 0.85), headroom=0.5,
    )
    np.testing.assert_array_equal(first, second)
    np.testing.assert_array_equal(source, reference)
    assert report == again
    assert calls == {"presentation": 2, "histogram": 2}


@pytest.mark.parametrize('widening,rejected', [(1.5, False), (1.51, True)])
def test_equalization_rejects_a_widened_initial_peak(
    monkeypatch: pytest.MonkeyPatch, widening: float, rejected: bool,
) -> None:
    """La validation pleine résolution refuse un pic initial élargi au-delà de 1,5 fois."""
    import lib.auto_ghs as module
    from lib.ghs_blackpoint import HistogramBlackpointNormalizer
    from lib.ghs_render_quality import EQUALIZATION_PEAK_LIMIT, PEAK_WIDTH_REJECTION

    assert EQUALIZATION_PEAK_LIMIT == 1.5
    source = np.repeat(np.linspace(.01, .8, 1024, dtype='f4').reshape(1, 32, 32), 3, axis=0)

    def unchanged(
        image: np.ndarray, *args: object, **kwargs: object,
    ) -> tuple[np.ndarray, JSONReport]:
        """Isole la garde de largeur du budget de point noir."""
        return image, dict(BP=0., loss_fraction=0., status='unchanged')

    profiles: list[JSONReport] = []

    def profile(*args: object) -> JSONReport:
        """Référence d'abord, à pic de 0,02, puis candidats élargis du facteur choisi."""
        width = .02 if not profiles else .02*widening
        profiles.append(dict(measurable=True, initial_peak=dict(fall_width=width)))
        return profiles[-1]

    monkeypatch.setattr(HistogramBlackpointNormalizer, 'apply', staticmethod(unchanged))
    monkeypatch.setattr(module, 'piecewise_histogram_profile', profile)
    monkeypatch.setattr(module, 'compare_histogram_shapes',
                        lambda *args, **kwargs: dict(achieved=True, rejections=[]))
    args = GHSOptimizer.options(argparse.Namespace())
    _, report = GHSOptimizer().balance_histogram(
        source, HistogramAnalyzer(), ComputeBackend('cpu'), .35, 4., shape_options=args,
    )
    assert report['shape_reference'] is profiles[0] and report['full_validation']
    flagged = [PEAK_WIDTH_REJECTION in item['rejections'] for item in report['full_validation']]
    assert all(flagged) if rejected else not any(flagged)
    if rejected:
        assert report['status'] == 'no admissible improvement'


def _report_differences(first: object, second: object, path: str = '') -> list[str]:
    """Liste les écarts non numériques entre deux rapports AutoGHS.

    Les réels peuvent différer d'un arrondi entre NumPy et PyTorch ; les
    empreintes SHA-256 dépendent des bits de ces réels et sont ignorées.
    Tout autre écart (statut, branche, refus, nombre d'itérations) compte.
    """
    if isinstance(first, dict) and isinstance(second, dict):
        return [item for key in sorted(set(first) | set(second), key=str)
                if not str(key).endswith('sha256')
                for item in _report_differences(first.get(key), second.get(key), f'{path}.{key}')]
    if isinstance(first, (list, tuple)) and isinstance(second, (list, tuple)):
        if len(first) != len(second):
            return [f'{path} : longueurs {len(first)} et {len(second)}']
        return [item for index, (a, b) in enumerate(zip(first, second))
                for item in _report_differences(a, b, f'{path}[{index}]')]
    if isinstance(first, float) and isinstance(second, float):
        return []
    return [] if first == second else [f'{path} : {first!r} et {second!r}']


def _refuse_float64(torch: ModuleType) -> object:
    """Contexte PyTorch qui échoue dès qu'une opération produit du float64.

    Le CPU de PyTorch accepte float64, contrairement aux GPU Apple : sans ce
    garde, le test MPS simulé ne détecterait pas un tenseur float64.
    """
    from torch.overrides import TorchFunctionMode

    class RefuseFloat64(TorchFunctionMode):
        """Vérifie le type de chaque sortie tensorielle."""

        def __torch_function__(self, func, types, args=(), kwargs=None):  # noqa: ANN001, ANN204
            """Exécute l'opération puis refuse une sortie float64."""
            result = func(*args, **(kwargs or {}))
            outputs = result if isinstance(result, (tuple, list)) else (result,)
            if any(isinstance(item, torch.Tensor) and item.dtype == torch.float64 for item in outputs):
                raise TypeError(f'float64 produit par {getattr(func, "__name__", func)}, absent sur MPS')
            return result

    return RefuseFloat64()


@pytest.mark.parametrize('device', ['cuda', 'mps'])
def test_torch_path_matches_numpy_decisions(monkeypatch: pytest.MonkeyPatch, device: str) -> None:
    """Le chemin PyTorch, exécuté sur CPU, reproduit les décisions et le rendu NumPy.

    NumPy ne peut pas lire un tenseur CUDA : toute conversion implicite est
    interdite ici aussi. mps calcule la courbe GHS en float32.
    """
    torch = pytest.importorskip('torch')

    def implicit(*args: object, **kwargs: object) -> None:
        """Signale un appel NumPy direct sur un tableau du moteur."""
        raise TypeError('conversion NumPy implicite d’un tenseur')

    rng = np.random.default_rng(7)
    y, x = np.mgrid[:64, :64] / 64
    nebula = .02 + .01 * np.exp(-((x-.5)**2 + (y-.4)**2) / .03)
    base = rng.normal(nebula, .0015)
    stars = np.zeros_like(base)
    for row, column in rng.integers(3, 61, (15, 2)):
        stars[row, column] += rng.uniform(.1, .9)
    data = np.clip(np.array([base*1.05 + stars, base + stars, base*.9 + stars]), 0, 1).astype('f4')
    expected, reference = GHSOptimizer().optimize(data, 'range', argparse.Namespace(), ComputeBackend('cpu'))
    backend = ComputeBackend('cpu')
    monkeypatch.setattr(backend.accelerator, 'torch', torch)
    monkeypatch.setattr(backend.accelerator, 'device', torch.device('cpu'))
    monkeypatch.setattr(backend.accelerator, 'name', device)
    monkeypatch.setattr(backend, 'name', device)
    monkeypatch.setattr(backend, 'release_unused_memory', lambda: None)
    monkeypatch.setattr(torch.Tensor, '__array__', implicit)
    with _refuse_float64(torch) if device == 'mps' else nullcontext():
        output, report = GHSOptimizer().optimize(data, 'range', argparse.Namespace(), backend)
    assert isinstance(output, np.ndarray) and output.dtype == np.float32
    assert _report_differences(reference, report) == []
    np.testing.assert_allclose(output, expected, rtol=0, atol=1e-6)


@pytest.mark.parametrize('parameters', [
    dict(D=6, B=15, SP=.2, LP=.1, HP=1), dict(D=6, B=5, SP=.02, LP=0, HP=.9),
    dict(D=10, B=15, SP=.2, LP=0, HP=1), dict(D=10, B=-5, SP=.002, LP=0, HP=1),
])
def test_float32_transfer_follows_float64_reference(parameters: dict[str, float]) -> None:
    """En float32 (MPS), la courbe reste à 2e-6 de la référence float64.

    Sans la séparation de SP, LP et HP en partie float32 et reste exact,
    l'arrondi de SP multiplié par une pente raide atteignait 6e-5.
    """
    values = np.linspace(0, 1, 400001, dtype=np.float32)
    reference = ghs_transfer(values.astype(np.float64), **parameters)
    np.testing.assert_allclose(ghs_transfer(values, **parameters), reference, rtol=0, atol=2e-6)


def test_blackpoint_rounded_to_one_is_refused() -> None:
    """Un BP < 1 arrondi à 1 en float32 annulerait le dénominateur : refusé."""
    data = np.full(4, 0.5, dtype=np.float32)
    with pytest.raises(ValueError, match="trop proche de 1"):
        linear_blackpoint(data, 1 - 2**-26)
    assert linear_blackpoint(data.astype(np.float64), 1 - 2**-26).max() == 0
