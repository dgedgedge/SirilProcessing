"""Énumération exhaustive, mutualisation et décision sur la sortie finale."""
from lib.siril_api import format_commands as _format_commands, SirilCommand as _SirilCommand

import argparse
import json
from pathlib import Path

from astropy.io import fits
import numpy as np
import pytest

from lib.restoration_chains import RestorationChainProcessor
from lib.restoration import RestorationComparisonProcessor
from lib.processor import processor
from lib.postprocess import _PostProcessorSequence
from lib.type_defs import JSONReport


@pytest.mark.parametrize("aberration", [False, True])
@pytest.mark.parametrize("numbered", [False, True])
@pytest.mark.parametrize(
    "reverse,variants,operations", [(False, 12, 11), (True, 18, 17)]
)
def test_all_chains_are_evaluated_and_intermediates_cached(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reverse: bool,
    variants: int, operations: int,
    caplog: pytest.LogCaptureFixture, numbered: bool, aberration: bool,
) -> None:
    """Vérifie cache, scores et séquences réellement atteintes dans les traces."""
    caplog.set_level("DEBUG")
    report = tmp_path / "report.json"
    work = tmp_path / "report_work"
    if numbered:
        (tmp_path / "01_calibration").mkdir()
        report = tmp_path / "05_restoration/restoration.json"
        work = report.parent
    source = tmp_path / "source.fits"
    data = np.random.default_rng(1).normal(0.1, 0.001, (128, 128)).astype("float32")
    data[0, 0] = 0
    fits.writeto(source, data)
    calls, finals, masks = [], [], []

    def engine(code):
        """Fabrique un processor déterministe dont la sortie encode son parcours."""

        class Fake(processor):
            """Moteur sans GPU, avec score local volontairement trompeur."""

            @classmethod
            def add_arguments(cls, parser):
                """Aucune option propre au faux moteur."""

            def post_process(
                self, input_path: Path, output_path: Path,
                args: argparse.Namespace | None = None,
            ) -> JSONReport:
                """Encode l’entrée effective et l’opération dans un vrai FITS."""
                assert Path(output_path).parent.parent == work
                assert args._restoration_work_dir == Path(output_path).parent
                assert args._quality_reference.path == Path(input_path)
                np.testing.assert_array_equal(
                    args._quality_reference.data[0], fits.getdata(input_path),
                )
                calls.append((code, Path(input_path)))
                changed = fits.getdata(input_path).copy()
                changed[0, 0] = changed[0, 0] * 10 + code
                destination = Path(output_path).with_suffix(".fits")
                fits.writeto(destination, changed, fits.getheader(input_path))
                return dict(
                    status="accepted",
                    output_image=str(destination),
                    selection_score=code,
                    comparison=dict(pairs=[dict(id=i) for i in range(50)]),
                    artifacts=dict(channels=[dict(raw=list(range(50)))],
                                   high_frequency_residual=[dict(raw=list(range(50)))]),
                )

        Fake.__name__ = "Fake" + str(code)
        return Fake

    denoisers = [(str(code), engine(code)) for code in (1, 2, 3)]
    sharpeners = [(str(code), engine(code)) for code in (4, 5)]
    if aberration:
        sharpeners.append(("aberration_remover", engine(6)))
        variants += 1 + len(denoisers)
        operations = variants - 1

    def engines(cls, args):
        """Expose tous les moteurs disponibles selon l’opération."""
        return denoisers if cls.operation == "denoise" else sharpeners

    def final(self, original, candidate, reference, work, args, operations):
        """La meilleure sortie finale n’est pas celle des meilleurs scores locaux."""
        assert original == reference.path == source
        np.testing.assert_array_equal(reference.data[0], data)
        assert work.name == "verification_finale"
        assert work.parent == candidate.parent
        assert args._restoration_reference_catalog.parent.name == "00_mask_origine"
        masks.append(reference.mask_fingerprint)
        value = int(round(fits.getdata(candidate)[0, 0]))
        finals.append(value)
        return dict(
            status="accepted",
            selection_score=10 if value == 14 else 0.1,
            comparison=dict(pairs=[dict(id=i) for i in range(50)]),
            rejection_reasons=[],
        )

    monkeypatch.setattr(RestorationComparisonProcessor, "engines", classmethod(engines))
    monkeypatch.setattr(RestorationChainProcessor, "_final_evaluation", final)
    args = argparse.Namespace(restoration_reverse_order=reverse, restoration_early_stop=False)
    result = RestorationChainProcessor().post_process(
        source, report, args
    )
    assert (report.parent / "index.html").is_file()
    assert result['input_preview']['status'] == 'written'
    assert result['result_preview']['status'] == 'written'
    for preview_result in [result['input_preview'], result['result_preview']]:
        assert Path(preview_result['output_jpeg']).is_file()
    html = (report.parent / 'index.html').read_text()
    assert Path(result['input_preview']['output_jpeg']).name in html
    assert Path(result['result_preview']['output_jpeg']).name in html
    common_stretch = result['input_preview']['stretch']
    assert all(operation['result_preview']['stretch'] == common_stretch
               for operation in result['operations'])

    assert (work / "00_mask_origine/index.html").is_file()
    assert len(result["variants"]) == variants
    assert result["operation_count"] == operations == len(calls)
    assert len(finals) == variants - 1
    assert result["duration_seconds"] >= 0
    durations = result["timings"]
    assert durations["preparation_seconds"] >= 0
    assert durations["publication_seconds"] >= 0
    processing_keys = [key for key in durations if key.endswith("_processing_seconds")]
    preparation_keys = [key for key in durations if key.endswith("_preparation_seconds")]
    final_keys = [key for key in durations if key.startswith("final_")]
    assert len(processing_keys) == operations
    assert len(preparation_keys) == operations
    assert len(final_keys) == len(finals)
    assert all(value >= 0 for value in durations.values())
    assert result["cache_hits"]["operations"] == sum(
        step["reused"] for variant in result["variants"] for step in variant["steps"]
    )
    assert result["cache_hits"]["operations"] > 0
    expected_engine_totals = {}
    for entry in result["operations"]:
        key = f"{entry['operation']}:{entry['engine_name']}"
        expected_engine_totals[key] = expected_engine_totals.get(key, 0) + entry["duration_seconds"]
    assert result["engine_duration_seconds"] == expected_engine_totals
    assert "Durée cumulée — Restauration" in caplog.text
    assert result["selected_chain"] == ["denoise:1", "sharpen:4"]
    assert result["report_schema_version"] == 2
    for row in result["variants"]:
        if row["chain"]:
            assert "pairs" not in row["comparison"]
            assert len(json.loads(Path(row["audit_path"]).read_text())["comparison"]["pairs"]) == 50
    for variant in result["variants"]:
        chain = variant["chain"]
        assert len(chain) <= 2
        assert len({item.split(':')[0] for item in chain}) == len(chain)
        if "sharpen:aberration_remover" in chain:
            assert chain[0] == "sharpen:aberration_remover"
            assert chain.count("sharpen:aberration_remover") == 1
    if aberration:
        assert any(variant["chain"] == [
            "sharpen:aberration_remover", "denoise:1",
        ] for variant in result["variants"])
        assert any(code == 6 for code, _ in calls)
        assert all(path == source for code, path in calls if code == 6)
    assert len(set(masks)) == 1
    assert fits.getdata(source)[0, 0] == 0
    assert fits.getdata(result["output_image"])[0, 0] == 14
    # Rejouer toutes les signatures de pixels, pas seulement la chaîne gagnante.
    operation_reports = {item["operation_id"]: item for item in result["operations"]}
    for variant in result["variants"]:
        expected_value, expected_input = 0, source
        for step in variant["steps"]:
            operation_report = operation_reports[step["operation_id"]]
            assert Path(operation_report["input_image"]) == expected_input
            assert operation_report["input_sha256"] == step["input_sha256"]
            assert operation_report["input_sha256"] == RestorationChainProcessor._fingerprint(
                expected_input,
            )
            assert fits.getdata(expected_input)[0, 0] == expected_value
            code = 6 if step["engine"] == "aberration_remover" else int(step["engine"])
            expected_value = expected_value * 10 + code
            expected_input = Path(operation_report["output_image"])
            assert fits.getdata(expected_input)[0, 0] == expected_value
        assert Path(variant["output_image"]) == expected_input
    rows = result["summary"]["rows"]
    assert len(rows) == variants
    assert sum(row["decision"] == "selected" for row in rows) == 1
    assert any(
        step["reused"] for variant in result["variants"] for step in variant["steps"]
    )
    assert "CHAÎNES COMPLÈTES" in Path(result["summary_path"]).read_text()
    assert Path(result["quality_preview_path"]).is_file()
    assert Path(result["quality_preview_path"]).name == "common_masks.png"
    assert Path(result["quality_preview_path"]).parent == work / "00_mask_origine"
    assert not (work / "001").exists()
    assert not list(work.glob("final_*"))
    assert any(work.glob("*_denoise_*/*.fits"))
    assert not list(work.glob("[0-9][0-9]_*.fits"))
    assert not list(work.glob("[0-9][0-9]_*.json"))
    expected_names = {}
    for variant in result["variants"]:
        treatment_path = []
        for step in variant["steps"]:
            treatment_path.append(f"{step['operation']}_{step['engine']}")
            expected_names.setdefault(
                step["operation_id"],
                f"{step['operation_id']:02d}_" + "_then_".join(treatment_path),
            )
    for operation in result["operations"]:
        operation_report = Path(operation["report_path"])
        assert operation_report.is_file()
        assert operation["audit_path"] == str(operation_report)
        assert "pairs" not in operation["comparison"]
        detailed = json.loads(operation_report.read_text())
        assert len(detailed["comparison"]["pairs"]) == 50
        assert "channels" in detailed["artifacts"]
        assert "high_frequency_residual" not in detailed["artifacts"]
        local_text = Path(operation["verification_path"])
        assert local_text.parent == operation_report.parent
        assert "VÉRIFICATIONS LOCALES" in local_text.read_text()
        assert Path(operation["result_image_path"]) == operation_report.with_suffix(".fits")
        assert operation["result_image_role"] == "accepted_output"
        assert Path(operation["result_image_path"]).is_file()
        assert operation_report.parent.name == operation_report.stem
        assert operation_report.parent.name == expected_names[operation["operation_id"]]
        assert Path(operation["output_image"]).parent == operation_report.parent
        input_image = Path(operation["input_image"])
        expected_parent = (work / "00_mask_origine" if input_image == source
                           else input_image.parent)
        assert Path(operation["input_mask_path"]).parent == expected_parent
        assert Path(operation["input_mask_path"]).is_file()
        assert Path(operation["input_mask_preview_path"]).is_file()
    used_masks = {entry["input_mask_path"] for entry in result["operations"]}
    written_masks = {str(path) for path in work.rglob("*masks.fits")}
    assert used_masks == written_masks
    assert len(written_masks) < len(result["operations"])
    for variant in result["variants"]:
        if variant["chain"]:
            final_text = Path(variant["verification_path"])
            assert final_text.parent.parent == Path(variant["output_image"]).parent
            assert "VÉRIFICATIONS FINALES" in final_text.read_text()
            assert (final_text.parent / "verification.json").is_file()
            assert str(final_text) in Path(result["summary_path"]).read_text()
    messages = [record.getMessage() for record in caplog.records]
    titles = [message for message in messages if message.startswith((
        "Restauration — Préparation", "Restauration — Calcul ",
        "Restauration — Contrôle final de la variante", "Restauration — Classement",
    ))]
    assert titles[0] == "Restauration — Préparation de la référence et des masques"
    assert titles[-1] == "Restauration — Classement et publication du résultat"
    assert sum(title.startswith("Restauration — Calcul ") for title in titles) == operations
    assert sum("Contrôle final de la variante" in title for title in titles) == len(finals)
    calculation_titles = [title for title in titles if title.startswith("Restauration — Calcul ")]
    assert calculation_titles[0].endswith(": Débruitage avec 1")
    assert any(title.endswith(": Netteté avec 4") for title in calculation_titles)
    forward_sequence = "Débruitage avec 1 → Netteté avec 4"
    assert any(title.endswith(": " + forward_sequence) for title in calculation_titles)
    assert any(
        "préparation du calcul #" in message and forward_sequence in message
        for message in messages
    )
    assert any(
        message.startswith("Durée — Restauration — calcul #")
        and forward_sequence in message for message in messages
    )
    reverse_sequence = "Netteté avec 4 → Débruitage avec 1"
    assert any(reverse_sequence in title for title in calculation_titles) == reverse

    for title in titles:
        position = messages.index(title)
        assert messages[position - 1] == messages[position + 1] == "-" * 60
    reused = [record for record in caplog.records if "réutilisé pour la variante" in record.getMessage()]
    assert reused and all(record.levelname == "DEBUG" for record in reused)


def test_sequence_uses_one_restoration_after_gradient_and_photometry() -> None:
    """Les deux modes gardent une seule restauration avant AutoGHS facultatif."""
    sequence = _PostProcessorSequence()
    historic = sequence._selected_processors(
        argparse.Namespace(restoration_compare_chains=False)
    )
    assert [step.get_prefix() for step in historic] == [
        "gradient",
        "photometry",
        "aberration",
        "deconvolution",
        "denoise",
        "autoghs",
    ]
    competitive = sequence._selected_processors(argparse.Namespace())
    assert [step.get_prefix() for step in competitive] == [
        "gradient",
        "photometry",
        "aberration",
        "restoration",
        "autoghs",
    ]


def test_identity_remains_selectable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Préserve l'identité et la source, même après nettoyage d'une ancienne arborescence."""
    source = tmp_path / "source.fits"
    fits.writeto(
        source,
        np.random.default_rng(3).normal(0.1, 0.001, (128, 128)).astype("float32"),
    )
    monkeypatch.setattr(
        RestorationComparisonProcessor, "engines", classmethod(lambda cls, args: [])
    )
    result = RestorationChainProcessor().post_process(
        source, tmp_path / "report.json", argparse.Namespace(restoration_early_stop=False))
    assert result["output_image"] == str(source)
    assert result["selected_chain"] == []
    assert result["operation_count"] == 0
    work = tmp_path / "report_work"
    legacy = work / "001"
    legacy.mkdir()
    (legacy / "obsolete.fits").write_bytes(b"obsolete")
    result = RestorationChainProcessor().post_process(
        source, tmp_path / "report.json", argparse.Namespace(restoration_early_stop=False))
    assert not legacy.exists()
    assert Path(result["quality_preview_path"]).parent == work / "00_mask_origine"
    assert source.is_file()
    protected = work / "source.fits"
    protected.write_bytes(source.read_bytes())
    with pytest.raises(ValueError, match="réinitialisé"):
        RestorationChainProcessor().post_process(protected, tmp_path / "report.json")
    assert protected.is_file()


def test_final_catalogs_use_relative_siril_output_names(tmp_path, monkeypatch):
    """Siril ne retire pas les guillemets des flags : les sorties restent relatives."""
    from lib.restoration_quality import QualityReference

    source = tmp_path / "source.fits"
    candidate = tmp_path / "candidate.fits"
    data = np.random.default_rng(4).normal(0.1, 0.001, (128, 128)).astype("float32")
    fits.writeto(source, data)
    fits.writeto(candidate, data)
    scripts = []

    class Runner:
        """Simule seulement l’écriture des catalogues annoncés par findstar."""

        def run_commands(self, script, directory, name):
            """Refuse les flags à chemins absolus ou entourés de guillemets."""
            script = _format_commands(script)
            scripts.append(script)
            for line in script.splitlines():
                if line.startswith("findstar "):
                    output = line.split("-out=")[1]
                    assert '"' not in output and "/" not in output
                    (Path(directory) / output).write_text("catalog")
            return True

    monkeypatch.setattr("lib.siril.Siril", lambda **kwargs: Runner())
    comparison = dict(
        status="validated",
        pairs=[],
        before_fwhm_px={"mean": 4},
        after_fwhm_px={"mean": 4},
        paired_ratio={"median": 1},
        before_roundness={"mean": 1},
        after_roundness={"mean": 1},
    )
    monkeypatch.setattr(
        "lib.quality_star_processors.StarComparisonProcessor._process", lambda *a, **k: dict(comparison)
    )
    monkeypatch.setattr(
        "lib.quality_processors.ArtifactQualityProcessor._process",
        lambda *a, **k: dict(
            max_noise_ratio=0.5, max_ring_fraction=0, noise={"proven_gain": 0.4}
        ),
    )
    reference = QualityReference(source)
    treatment = RestorationChainProcessor()
    for name in ("final_1", "final_2"):
        result = treatment._final_evaluation(
            source,
            candidate,
            reference,
            tmp_path / name,
            argparse.Namespace(
                _restoration_reference_catalog=tmp_path / "00_mask_origine/common_reference.tsv",
            ),
            ("denoise",),
        )
        assert result["status"] == "accepted"
        assert result["criteria"]["noise"]["status"] == "PASS"
        assert result["criteria"]["global_noise_reduction"]["value"] == 0.5
    assert (tmp_path / "00_mask_origine/common_reference.tsv").is_file()
    assert sum("reference.tsv" in script for script in scripts) == 1


def test_chain_parameters_bind_to_late_children(tmp_path):
    """La nouvelle classe respecte la liaison hiérarchique et les défauts sauvegardés."""
    from lib.config import Config
    from lib.denoising import SirilNoiseReductionProcessor

    config = Config(tmp_path / "settings.json")
    config.set("quality_mask_growth", 7)
    parser = argparse.ArgumentParser()
    config.register(RestorationChainProcessor, parser)
    args = config.parse_args(parser, ["--denoise-modulation", ".4"])
    config.bind_parameters(args)
    assert RestorationChainProcessor()._get_args().quality_mask_growth == 7
    assert SirilNoiseReductionProcessor()._get_args().quality_mask_growth == 7
    assert SirilNoiseReductionProcessor()._get_args().denoise_modulation == 0.4


@pytest.mark.parametrize(
    "failure_status,decision",
    [("failed", "technical_error"), ("no_safe_improvement", "local_rejection")],
)
def test_local_and_global_exclusions_keep_child_audit_and_summary(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failure_status: str,
    decision: str,
) -> None:
    """Un rejet local réutilisé et un rejet global gardent leurs causes distinctes."""
    import json

    source = tmp_path / "source.fits"
    fits.writeto(
        source,
        np.random.default_rng(8).normal(0.1, 0.001, (128, 128)).astype("float32"),
    )
    calls = []

    def engine(name: str, status: str) -> type[processor]:
        """Fabrique un moteur simulant rejet, incident audité ou réussite locale."""

        class Fake(processor):
            """Moteur indépendant avec audit scientifique avant erreur éventuelle."""

            @classmethod
            def add_arguments(cls, parser: argparse.ArgumentParser) -> None:
                """Ne déclare aucune option supplémentaire."""

            def post_process(
                self,
                input_path: Path,
                output_path: Path,
                args: argparse.Namespace | None = None,
            ) -> JSONReport:
                """Écrit un audit puis produit une image ou une erreur technique."""
                calls.append(name)
                criteria = {
                    "roundness": dict(status="FAIL", value=0.03, threshold=0.01)
                }
                if status in {"failed", "no_safe_improvement"}:
                    output_path.write_text(
                        json.dumps(dict(status=status, criteria=criteria))
                    )
                    raise RuntimeError("checkpoint incompatible")
                if status == "rejected":
                    return dict(
                        status=status,
                        criteria=criteria,
                        rejection_reasons=["roundness_degraded"],
                    )
                destination = output_path.with_suffix(".fits")
                fits.writeto(destination, fits.getdata(input_path) * 0.99)
                return dict(status=status, output_image=str(destination))

        Fake.__name__ = name
        return Fake

    denoisers = [
        ("reject", engine("Reject", "rejected")),
        ("fail", engine("Fail", failure_status)),
    ]
    sharpeners = [("pass", engine("Pass", "accepted"))]
    monkeypatch.setattr(
        RestorationComparisonProcessor,
        "engines",
        classmethod(
            lambda cls, args: denoisers if cls.operation == "denoise" else sharpeners
        ),
    )
    monkeypatch.setattr(
        RestorationChainProcessor,
        "_final_evaluation",
        lambda *a, **k: dict(
            status="rejected",
            rejection_reasons=["stellar_rings"],
            criteria={"rings": dict(status="FAIL", value=0.12, threshold=0.1)},
        ),
    )
    result = RestorationChainProcessor().post_process(
        source, tmp_path / "report.json", argparse.Namespace(restoration_early_stop=False))
    assert len(result["variants"]) == 6 and result["operation_count"] == len(calls) == 3
    assert result["selected_chain"] == []
    assert result["operations"][1]["criteria"]["roundness"]["value"] == 0.03
    for operation in result["operations"]:
        saved = json.loads(Path(operation["report_path"]).read_text())
        if operation["status"] == "failed":
            assert saved["result_image_path"] is None
            assert not Path(operation["report_path"]).with_suffix(".fits").exists()
        else:
            path = Path(saved["result_image_path"])
            assert path == Path(operation["report_path"]).with_suffix(".fits")
            assert path.is_file()
            if operation["status"] != "accepted":
                assert saved["result_image_role"] == "retained_input"
                assert path.read_bytes() == source.read_bytes()
    rows = result["summary"]["rows"]
    assert [row["decision"] for row in rows] == [
        "selected",
        "local_rejection",
        decision,
        "final_rejection",
        "local_rejection",
        decision,
    ]
    text = Path(result["summary_path"]).read_text()
    assert "checkpoint incompatible" in text and "stellar_rings" in text
    assert "rings=FAIL ; value=0.12 ; threshold=0.1" in text
    assert "calcul #1 réutilisé" in text


@pytest.mark.parametrize('operations,expected', [
    (('sharpen',), .2 + .4 + .1 - .02 - .04),
    (('denoise',), .1 - .02 - .04),
    (('denoise', 'sharpen'), .2 + .4 + .1 - .02 - .04),
])
def test_final_score_decomposition_preserves_existing_formula(
    operations: tuple[str, ...], expected: float,
) -> None:
    """Les termes expliquent exactement le score, sans double comptage du gain bruit."""
    details = RestorationChainProcessor.score_details(
        dict(before_fwhm_px={'mean': 4}, after_fwhm_px={'mean': 3.6},
             paired_ratio={'median': .8}),
        dict(noise={'proven_gain': .1}, max_ring_fraction=.1, max_noise_ratio=1.2),
        operations,
    )
    assert details['total'] == pytest.approx(expected)
    assert sum(details['contributions'].values()) == pytest.approx(expected)
    assert details['fwhm_mean_ratio'] == .9
    assert details['contributions']['rings'] == pytest.approx(-.02)
    assert details['contributions']['excess_noise'] == pytest.approx(-.04)


def test_score_does_not_present_missing_noise_gain_as_measured_zero() -> None:
    """Un gain absent reste inconnu dans les mesures, avec une contribution nulle."""
    details = RestorationChainProcessor.score_details(
        dict(before_fwhm_px={'mean': 4}, after_fwhm_px={'mean': 4},
             paired_ratio={'median': 1}),
        dict(noise={}, max_ring_fraction=0, max_noise_ratio=None), ('denoise',),
    )
    assert details['useful_noise_gain'] is None
    assert details['contributions']['useful_noise_gain'] == 0
    assert details['total'] == 0


@pytest.mark.parametrize("operations,rejected", [
    (("denoise", "sharpen"), False),
    (("sharpen",), True),
])
def test_final_ghost_check_skipped_after_denoising(tmp_path, monkeypatch, operations, rejected):
    """Contre la référence non débruitée, l'excès d'autocorrélation d'une chaîne
    débruitée n'est pas jugé (le débruitage seul le fait monter) ; sans débruitage, si."""
    from lib.quality_processors import RestorationEvaluationProcessor

    comparison = dict(status="validated", pairs=[])
    artifacts = dict(max_noise_ratio=0.5, max_ring_fraction=0, max_stellar_ghost=0.06,
                     min_stellar_peak_ratio=1.05, noise={"proven_gain": 0.4})
    monkeypatch.setattr(RestorationEvaluationProcessor, "post_process", lambda *a, **k: dict(
        comparison=comparison, artifacts=artifacts, processing={}))
    seen = {}

    def assess(comparison, judged, **kwargs):
        seen["ghost"] = judged.get("max_stellar_ghost")
        seen["thresholds"] = (kwargs["max_stellar_ghost"], kwargs["min_stellar_peak_ratio"])
        reasons = [] if seen["ghost"] is None else ["stellar_ghosts"]
        return dict(reasons=reasons, criteria={})

    monkeypatch.setattr("lib.deconvolution_quality.assess_quality", assess)
    monkeypatch.setattr(RestorationChainProcessor, "score_details",
                        lambda self, *a: dict(total=0.5))
    reference = argparse.Namespace(data=None, top_down=False)
    monkeypatch.setattr("lib.restoration_quality.normalized_planes", lambda path: None)
    result = RestorationChainProcessor()._final_evaluation(
        tmp_path / "in.fits", tmp_path / "out.fits", reference, tmp_path / "work",
        argparse.Namespace(deconvolution_max_stellar_ghost=.03,
                           deconvolution_min_stellar_peak_ratio=.98), operations)
    assert seen["thresholds"] == (.03, .98)
    assert (result["status"] == "rejected") is rejected
    assert seen["ghost"] == (0.06 if rejected else None)
    if not rejected:
        ghost = result["criteria"]["stellar_ghosts"]
        assert ghost["status"] == "UNKNOWN" and ghost["value"] == 0.06
        assert ghost["reason"] == "JUDGED_AT_SHARPEN_STEP"
    assert result["artifacts"]["max_stellar_ghost"] == 0.06
