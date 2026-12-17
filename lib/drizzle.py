"""Conservative Drizzle diagnostics from Siril v4–v7 registration records."""

from __future__ import annotations


import argparse
import json
import logging
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
from astropy.io import fits

from lib.logging_utils import log_section
from lib.multiband_filters import R_GB_EXTRACTION_STRATEGY, STACK_SETTING_KEY
from lib.narrowband_extraction import COMPOSITE_PREFIX, align_red_plane, compose_frames, split_layers
from lib.quality_filter import (
    apply_quality_weights,
    filter_registration_geometry,
    filter_stellar_profiles,
    materialize_quality_weights,
    quality_mask,
)
from lib.siril import SequenceImage, SirilSequence
from lib.siril import Siril
from lib.type_defs import ConfigMap, JSONReport
from lib.siril_api import SirilCommand, command
from lib.stack_astrometry import StackAstrometryProcessor
from lib.stack_coverage import StackCoverageCropper
from lib.single_exposure import SingleExposureProcessor
from lib.stacking_annotation import StackingAnnotation

QUALITY_PIPELINE_VERSION = 21


def _registration_snapshot(images: Sequence[SequenceImage]) -> JSONReport:
    """Capture les résultats initiaux avant toute sélection Python.

    Les entrées sont des poses indépendantes. Le drapeau d'inclusion Siril et
    la validité des mesures sont conservés séparément ; aucun motif physique
    d'échec d'alignement n'est déduit des mesures manquantes. Le bilan Siril
    compte uniquement ses drapeaux ; les mesures invalides sont un diagnostic
    séparé, traité par le contrôle géométrique Python suivant.
    """
    frames: list[JSONReport] = []
    for index, image in enumerate(images):
        registration = image.registration()
        included = bool(image.included)
        valid = bool(registration.valid)
        reasons = []
        if not included:
            reasons.append('excluded_by_siril')
        if not valid:
            reasons.append('invalid_registration')
        measurements = {
            name: float(value) if np.isfinite(value) else None
            for name, value in zip(
                ('fwhm', 'weighted_fwhm', 'roundness', 'quality', 'background', 'nbstars'),
                registration.values,
            )
        }
        frames.append(dict(
            source=str(image.processing_path.resolve()), number=int(image.number),
            sequence_index=index, included=included, registration_valid=valid,
            status='aligned' if included else 'excluded',
            reasons=reasons, measurements=measurements,
        ))
    aligned = sum(frame['included'] for frame in frames)
    return dict(
        schema_version=1, stage='registration', input_count=len(frames),
        aligned_count=aligned, remaining_count=aligned,
        rejected_count=len(frames) - aligned,
        invalid_measurements_count=sum(frame['included'] and not frame['registration_valid'] for frame in frames),
        frames=frames,
    )


def _fallback_available_memory() -> tuple[int, str]:
    """Estimate available RAM where /proc/meminfo is absent (macOS, Windows)."""
    try:
        pages = os.sysconf("SC_AVPHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
        return pages, "sysconf:SC_AVPHYS_PAGES (RAM libre, repli conservateur)"
    except (AttributeError, ValueError, OSError):
        pass
    if sys.platform == "darwin":
        try:
            output = subprocess.run(
                ["vm_stat"], capture_output=True, text=True, check=True
            ).stdout
            size = int(re.search(r"page size of (\d+) bytes", output).group(1))
            pages = sum(
                int(re.search(rf"Pages {name}:\s+(\d+)", output).group(1))
                for name in ("free", "inactive", "speculative")
            )
            return pages * size, "vm_stat:free+inactive+speculative"
        except (OSError, AttributeError, ValueError, subprocess.SubprocessError):
            pass
    if sys.platform == "win32":
        import ctypes

        class MemoryStatus(ctypes.Structure):
            _fields_ = [
                ("length", ctypes.c_ulong),
                ("load", ctypes.c_ulong),
                ("total_phys", ctypes.c_ulonglong),
                ("avail_phys", ctypes.c_ulonglong),
                ("total_page", ctypes.c_ulonglong),
                ("avail_page", ctypes.c_ulonglong),
                ("total_virtual", ctypes.c_ulonglong),
                ("avail_virtual", ctypes.c_ulonglong),
                ("avail_extended", ctypes.c_ulonglong),
            ]

        status = MemoryStatus(length=ctypes.sizeof(MemoryStatus))
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            return status.avail_phys, "GlobalMemoryStatusEx:ullAvailPhys"
    return 0, "indisponible (budget RAM nul par prudence)"


def memory_resources(meminfo_path: Path | str = Path("/proc/meminfo")) -> JSONReport:
    """Use Linux's reclaim-aware RAM estimate; report swap separately."""
    values = {}
    try:
        for line in Path(meminfo_path).read_text().splitlines():
            key, _, raw = line.partition(":")
            if key in ("MemTotal", "MemFree", "MemAvailable", "SwapTotal", "SwapFree"):
                fields = raw.split()
                if len(fields) == 2 and fields[1] == "kB":
                    value = int(fields[0]) * 1024
                    if value >= 0:
                        values[key] = value
    except (OSError, ValueError):
        values = {}
    available = values.get("MemAvailable")
    source = "/proc/meminfo:MemAvailable"
    if available is None:
        available, source = _fallback_available_memory()
    return dict(
        available_memory_bytes=available,
        memory_available_source=source,
        total_memory_bytes=values.get("MemTotal"),
        free_memory_bytes=values.get("MemFree"),
        total_swap_bytes=values.get("SwapTotal"),
        free_swap_bytes=values.get("SwapFree"),
        swap_included_in_memory_budget=False,
    )


def validate_settings(cfg: ConfigMap) -> None:
    """Refuse les modes, facteurs et seuils Drizzle hors des domaines admis."""
    if cfg.get("drizzle_kernel", "auto") not in (
        "auto",
        "square",
        "gaussian",
        "turbo",
        "point",
    ):
        raise ValueError("Kernel Drizzle invalide")
    if cfg.get("drizzle", "auto") not in ("off", "auto", "force"):
        raise ValueError("Mode Drizzle invalide")
    for name, low, high in [("scale", 1, 3), ("pixfrac", 0.01, 1)]:
        value = cfg.get("drizzle_" + name, "auto")
        if value != "auto" and not low <= float(value) <= high:
            raise ValueError(f"drizzle_{name} doit être entre {low} et {high}, ou auto")
    for key, low, high in [
        ("min_frames", 3, 1000000),
        ("min_coverage", 0.01, 1),
        ("fwhm_limit", 0.1, 100),
        ("max_drift", 0.01, 1000000),
    ]:
        if "drizzle_" + key in cfg and not low <= float(cfg["drizzle_" + key]) <= high:
            raise ValueError(f"drizzle_{key} invalide")


def cache_matches(output: Path | str, cfg: ConfigMap) -> bool:
    """Vérifie le rapport du stack, la version du pipeline et les réglages mémorisés."""
    try:
        report = json.loads(Path(output).with_suffix(".drizzle.json").read_text())
        return (
            report.get("quality_pipeline_version") == QUALITY_PIPELINE_VERSION
            and report["status"] == "completed"
            and report["settings"] == cfg
        )
    except (OSError, ValueError, KeyError):
        return False


def read_registration(path: Path | str) -> list[tuple[np.ndarray, np.ndarray]]:
    """Compatibility view; all sequence parsing belongs to SirilSequence."""
    sequence = SirilSequence.read(path)
    return (
        sequence.to_lines(),
        [image.to_line().split() for image in sequence.images],
        [
            (image.registration().values, image.registration().homography)
            for image in sequence.images
        ],
    )


def coverage(points: np.ndarray, period: float = 1.0, bins: int = 4) -> float:
    """Mesure la fraction de cellules sous-pixel occupées sur une grille périodique."""
    phases = np.mod(points, period) / period
    # Torus distance: phases near 0 and 1 are neighbours, not independent.
    unique = []
    for p in phases:
        if not any(
            np.linalg.norm(np.minimum(abs(p - q), 1 - abs(p - q))) < 0.05
            for q in unique
        ):
            unique.append(p)
    hist, _, _ = np.histogram2d(
        phases[:, 0], phases[:, 1], bins=bins, range=[[0, 1], [0, 1]]
    )
    occupied = np.count_nonzero(hist) / hist.size
    probability = hist[hist > 0] / max(1, hist.sum())
    uniformity = float(np.exp(-np.sum(probability * np.log(probability))) / hist.size)
    return dict(
        occupied=float(occupied),
        uniformity=uniformity,
        independent_phases=len(unique),
        histogram=hist.astype(int).tolist(),
    )


def explain_reasons(
    result: JSONReport,
    cfg: ConfigMap,
    metadata: JSONReport,
    resources: JSONReport,
    records: list[JSONReport],
) -> list[dict[str, str]]:
    """Describe only failed checks, using the same thresholds as the decision."""
    details = []

    def add(code: str, message: str) -> None:
        """Ajoute un code et son explication au diagnostic partagé de décision."""
        details.append({"criterion": code, "message": message})

    n = result["images_retained"]
    for code in result["reasons"]:
        if code == "sampling":
            fwhm = result["fwhm_pixels"]
            if fwhm is None:
                cause = (
                    f"{n} poses retenues ; analyse nécessitant au moins 3 poses"
                    if n < 3
                    else "aucune FWHM positive disponible sur les poses retenues"
                )
                add(code, f"FWHM médiane indisponible : {cause}.")
            else:
                add(
                    code,
                    f"FWHM médiane = {fwhm:.3f} px ; activation exigeant une valeur strictement inférieure à {float(cfg.get('drizzle_fwhm_limit', 2.5)):.3f} px.",
                )
        elif code == "alignment":
            total = metadata["unique_inputs"]
            add(
                code,
                f"Sélection qualité/alignement : {n}/{total} poses indépendantes retenues ({100 * n / total:.2f} %) ; minimum requis = 90 % ({int(np.ceil(0.9 * total))} poses). {total - n} poses écartées au total ; ce critère ne distingue pas rejet qualité et échec d’alignement.",
            )
        elif code == "drift":
            drift = result["drift_px"]
            if drift is None:
                add(
                    code,
                    f"Dérive non calculée : {n} poses retenues ; au moins 3 poses nécessaires.",
                )
            else:
                add(
                    code,
                    f"Dérive lente estimée = {np.linalg.norm(drift):.3f} px (X={drift[0]:+.3f}, Y={drift[1]:+.3f}) ; norme requise strictement inférieure à {float(cfg.get('drizzle_max_drift', 10)):.3f} px.",
                )
        elif code == "resources":
            checks = [
                ("Mémoire RAM", "estimated_memory_bytes", "available_memory_bytes"),
                ("Disque de travail", "estimated_disk_bytes", "free_disk_bytes"),
                (
                    "Disque de sortie",
                    "estimated_output_bytes",
                    "free_output_disk_bytes",
                ),
            ]
            for label, need_key, free_key in checks:
                need, free = resources.get(need_key), resources.get(free_key)
                if need is None or free is None:
                    missing = ", ".join(
                        key
                        for key in (need_key, free_key)
                        if resources.get(key) is None
                    )
                    add(
                        code,
                        f"{label} : vérification impossible ; données absentes : {missing}.",
                    )
                elif need >= free:
                    add(
                        code,
                        f"{label} : besoin estimé {need / 2**30:.3f} Gio ({need} octets), disponible {free / 2**30:.3f} Gio ({free} octets) ; le besoin doit être strictement inférieur au disponible.",
                    )
        elif code == "translation_model":
            bad = []
            for record in records:
                if "homography" not in record:
                    continue
                h = np.array(record["homography"])
                for row, col in [(0, 0), (0, 1), (1, 0), (1, 1), (2, 0), (2, 1)]:
                    target = 1.0 if row == col else 0.0
                    limit = (1e-7 if row == 2 else 0.01) + 1e-5 * abs(target)
                    difference = abs(h[row, col] - target)
                    if difference > limit:
                        bad.append(
                            (
                                difference / limit,
                                record,
                                row,
                                col,
                                h[row, col],
                                target,
                                limit,
                            )
                        )
            if bad:
                _, record, row, col, value, target, limit = max(
                    bad, key=lambda item: item[0]
                )
                count = len({id(item[1]) for item in bad})
                source = record.get(
                    "source", f"pose index {record.get('sequence_index', '?')}"
                )
                add(
                    code,
                    f"Modèle de translation : {count}/{n} poses dépassent la tolérance des matrices. Dépassement relatif maximal sur {source} : H[{row},{col}]={value:.9g}, valeur attendue={target:g}, écart={abs(value - target):.9g} > tolérance={limit:.9g}. Ce test ne permet pas à lui seul d’attribuer l’écart à une rotation ou à une déformation.",
                )
        elif code == "image_count":
            add(
                code,
                f"Nombre de poses indépendantes : {n} ; minimum requis = {int(cfg.get('drizzle_min_frames', 30))}.",
            )
        elif code == "dithering":
            if n < 3:
                add(
                    code,
                    f"Dithering non analysé : {n} poses retenues ; au moins 3 nécessaires.",
                )
            else:
                if result["dither_count"] < 3:
                    add(
                        code,
                        f"Dithering : {result['dither_count']} sauts significatifs détectés ; minimum requis = 3 (seuil de saut = {result['jump_threshold_px']:.3f} px après retrait de la dérive).",
                    )
                if result.get("direction_count", 0) < 2:
                    add(
                        code,
                        f"Directions des sauts : {result.get('direction_count', 0)} secteurs angulaires occupés ; minimum requis = 2 secteurs de 45°.",
                    )
        elif code in ("coverage", "cfa"):
            if code == "cfa" and n < 60:
                add(code, f"CFA : {n} poses indépendantes ; minimum requis = 60.")
            coverages = (
                (result["cfa_coverage"] or {})
                if code == "cfa"
                else {"sub-pixel": result["coverage"]}
            )
            if not coverages:
                add(code, "Couverture CFA non calculée : moins de 3 poses retenues.")
            for label, cov in coverages.items():
                if cov is None:
                    add(
                        code,
                        f"Couverture {label} non calculée : {n} poses ; au moins 3 nécessaires.",
                    )
                    continue
                minimum = (
                    0.75
                    if code == "cfa"
                    else float(cfg.get("drizzle_min_coverage", 0.75))
                )
                for metric, title, threshold in [
                    ("occupied", "fraction de cellules occupées", minimum),
                    ("uniformity", "uniformité", 0.6),
                    ("independent_phases", "phases indépendantes", 12),
                ]:
                    if cov[metric] < threshold:
                        add(
                            code,
                            f"Couverture {label} : {title} = {cov[metric]:.4g} ; minimum requis = {threshold:.4g}.",
                        )
        else:
            add(code, str(code))
    return details


def analyse(
    records: list[JSONReport],
    cfg: ConfigMap,
    metadata: JSONReport,
    resources: JSONReport,
) -> JSONReport:
    """Décide du Drizzle selon échantillonnage, couverture, poses et mémoire.

    Retourne le diagnostic sans lancer Siril. Les critères sont détaillés dans
    docs/scripts/lightProcess/filter/stacking/DRIZZLE_SPECIFICATION.md."""
    n = len(records)
    validate_settings(cfg)
    points = np.array([[r["dx"], r["dy"]] for r in records], dtype=float).reshape(-1, 2)
    result = dict(
        images_retained=n,
        dithering_detected=False,
        dither_count=0,
        frequency_frames=None,
        amplitude_median_px=None,
        amplitude_min_px=None,
        amplitude_max_px=None,
        amplitude_xy_px=None,
        bidirectional=False,
        drift_px=None,
        coverage=None,
        cfa_coverage=None,
        fwhm_pixels=None,
    )
    if n >= 3:
        delta = np.diff(points, axis=0)
        contiguous = np.array(
            [
                Path(a.get("source", ".")).parent == Path(b.get("source", ".")).parent
                for a, b in zip(records, records[1:])
            ]
        )
        drift = (
            np.median(delta[contiguous], axis=0) if contiguous.any() else np.zeros(2)
        )
        residual = np.linalg.norm(delta - drift, axis=1)
        local = residual[contiguous]
        quiet = local[local <= np.median(local)] if len(local) else np.zeros(1)
        noise = 1.4826 * np.median(abs(quiet - np.median(quiet)))
        threshold = max(0.15, float(np.median(quiet) + 6 * noise))
        jumps = (residual > threshold) & contiguous
        # Reject isolated excursions followed immediately by a return.
        for i in range(len(delta) - 1):
            if (
                jumps[i]
                and jumps[i + 1]
                and np.linalg.norm(delta[i] + delta[i + 1] - 2 * drift) < threshold
            ):
                jumps[i : i + 2] = False
        indices = np.flatnonzero(jumps)
        vectors = delta[jumps] - drift
        amplitudes = np.linalg.norm(vectors, axis=1)
        directions = (
            np.unique(
                np.floor(
                    (np.arctan2(vectors[:, 1], vectors[:, 0]) + np.pi) / (np.pi / 4)
                ).astype(int)
            )
            if len(vectors)
            else []
        )
        result.update(
            dithering_detected=bool(len(indices) >= 3 and len(directions) >= 2),
            dither_count=len(indices),
            direction_count=len(directions),
            drift_px=(drift * (n - 1)).tolist(),
            noise_px=float(noise),
            jump_threshold_px=threshold,
            dither_indices=indices.tolist(),
            coverage=coverage(points),
        )
        if len(indices):
            result.update(
                frequency_frames=float(np.mean(np.diff(indices)))
                if len(indices) > 1
                else None,
                amplitude_median_px=float(np.median(amplitudes)),
                amplitude_min_px=float(min(amplitudes)),
                amplitude_max_px=float(max(amplitudes)),
                amplitude_xy_px=np.median(abs(vectors), axis=0).tolist(),
                bidirectional=bool(np.all(np.ptp(vectors, axis=0) > threshold)),
            )
        if metadata["native_cfa"]:
            # Each Bayer site repeats every two physical pixels (including G1/G2).
            pattern = metadata.get("bayer_pattern") or "RGGB"
            sites, green = {}, 0
            for index, color in enumerate(pattern):
                if color == "G":
                    green += 1
                    color = f"G{green}"
                sites[color] = coverage(points + (index % 2, index // 2), 2, 4)
            result["cfa_coverage"] = sites
        fwhm = [r["fwhm"] for r in records if r["fwhm"] > 0]
        result["fwhm_pixels"] = float(np.median(fwhm)) if fwhm else None
    cov = result["coverage"] or {}
    gates = dict(
        dithering=result["dithering_detected"],
        image_count=n >= int(cfg.get("drizzle_min_frames", 30)),
        coverage=cov.get("occupied", 0) >= float(cfg.get("drizzle_min_coverage", 0.75))
        and cov.get("independent_phases", 0) >= 12
        and cov.get("uniformity", 0) >= 0.6,
        sampling=result["fwhm_pixels"] is not None
        and result["fwhm_pixels"] < float(cfg.get("drizzle_fwhm_limit", 2.5)),
        alignment=n >= 0.9 * metadata["unique_inputs"],
        drift=result["drift_px"] is not None
        and np.linalg.norm(result["drift_px"])
        < float(cfg.get("drizzle_max_drift", 10)),
        resources=resources["sufficient"],
        cfa=not metadata["native_cfa"]
        or (
            n >= 60
            and all(
                c["occupied"] >= 0.75
                and c["uniformity"] >= 0.6
                and c["independent_phases"] >= 12
                for c in (result["cfa_coverage"] or {}).values()
            )
            and result["cfa_coverage"] is not None
        ),
    )
    gates["translation_model"] = all(
        np.allclose(np.array(r["homography"])[:2, :2], np.eye(2), atol=0.01)
        and np.allclose(np.array(r["homography"])[2, :2], 0, atol=1e-7)
        for r in records
        if "homography" in r
    )
    mode = cfg.get("drizzle", "auto")
    enabled = mode == "force" or (mode == "auto" and all(gates.values()))
    pixfrac = cfg.get("drizzle_pixfrac", "auto")
    pixfrac = (
        (0.8 if cov.get("uniformity", 0) >= 0.85 and n >= 100 else 1.0)
        if pixfrac == "auto"
        else float(pixfrac)
    )
    scale = cfg.get("drizzle_scale", "auto")
    scale = 2.0 if scale == "auto" else float(scale)
    kernel = cfg.get("drizzle_kernel", "auto")
    kernel = "square" if kernel == "auto" else kernel
    if (
        not 0 < pixfrac <= 1
        or not 1 <= scale <= 3
        or kernel not in ("square", "gaussian", "turbo", "point")
    ):
        raise ValueError("Paramètres Drizzle invalides")
    result["images_analysed"] = metadata["unique_inputs"]
    result.update(
        enabled=enabled,
        mode=mode,
        scale=scale,
        pixfrac=pixfrac,
        kernel=kernel,
        gates={k: bool(v) for k, v in gates.items()},
        drizzle_score=sum(gates.values()) / len(gates),
        reasons=[k for k, v in gates.items() if not v],
        decision=("CFA Drizzle" if metadata["native_cfa"] else "Drizzle")
        if enabled
        else "Drizzle désactivé",
        sampling_out=metadata["sampling_arcsec_px"] / scale
        if enabled and metadata["sampling_arcsec_px"]
        else metadata["sampling_arcsec_px"],
    )
    result["reason_details"] = explain_reasons(
        result, cfg, metadata, resources, records
    )
    return result


def write_skipped_drizzle(
    path: Path, decision: JSONReport, *, analysis_error: str | None = None,
) -> None:
    """Écrit les motifs et mesures de la décision Drizzle dans un fichier UTF-8.

    Réutilise gates et reason_details issus de analyse : aucun seuil scientifique
    n’est recalculé. Le mode off est distingué d’un rejet automatique. Les
    mesures absentes restent inconnues et une erreur d’analyse est signalée.
    Le dossier parent doit exister ; les erreurs d’écriture sont propagées.
    """
    lines = [
        "Étape non exécutée : Drizzle non sélectionné après analyse qualité.",
        f"Mode demandé : {decision['mode']}",
        ("Motif : désactivation explicite (mode off)." if decision['mode'] == 'off'
         else "Motif : critères d’activation automatique non satisfaits."),
        "",
        "Résultats des contrôles (NON SATISFAIT peut inclure une mesure indisponible) :",
    ]
    for criterion, passed in decision['gates'].items():
        lines.append(f"- {criterion} : {'SATISFAIT' if passed else 'NON SATISFAIT'}")
    lines.extend(["", "Raisons détaillées, mesures et seuils :"])
    details = decision['reason_details']
    lines.extend(f"- {item['message']}" for item in details)
    if not details:
        lines.append("Tous les critères qualité sont satisfaits ; seul le mode demandé désactive Drizzle.")
    lines.extend(["", "Mesures de l’analyse :"])
    for key, label in (
        ('images_analysed', 'Poses indépendantes analysées'),
        ('images_retained', 'Poses retenues'),
        ('fwhm_pixels', 'FWHM médiane (px)'),
        ('dither_count', 'Sauts de dithering détectés'),
        ('drift_px', 'Dérive X/Y (px)'),
        ('coverage', 'Couverture sous-pixel'),
        ('cfa_coverage', 'Couverture CFA par site'),
    ):
        value = decision.get(key)
        lines.append(f"- {label} : " + (
            'indisponible' if value is None
            else json.dumps(value, ensure_ascii=False, allow_nan=False)
        ))
    if analysis_error:
        lines.extend(["", f"Erreur lors de l’analyse qualité : {analysis_error}"])
    path.write_text('\n'.join(lines) + '\n', encoding='utf-8')


STACK_STAGES = (
    "02_registration",
    "03_quality",
    "04_drizzle",
    "05_stacking",
)


def reset_stage(path: Path | str) -> None:
    """Recreate a named stage, unlinking directory aliases rather than following them."""
    path = Path(path)
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.exists():
        shutil.rmtree(path)
    path.mkdir(parents=True)
    return path


def copy_stage_inputs(source: Path | str, destination: Path | str) -> None:
    """Copy scientific metadata and link FITS; omit scripts, logs and HTML indexes.

    Presentation pages are regenerated from each stage’s own results instead
    of being copied with the input data. Source pixels remain untouched.
    """

    def transfer(src: Path | str, dst: Path | str) -> str:
        """Copie un fichier d’étape en conservant les liens symboliques lorsque possible."""
        src, dst = Path(src), Path(dst)
        if src.name.lower().endswith((".fit", ".fits", ".fts", ".fit.fz", ".fits.fz")):
            dst.symlink_to(src.resolve())
        else:
            shutil.copy2(src, dst)
        return str(dst)

    for entry in Path(source).iterdir():
        if entry.resolve() == destination.resolve() or entry.name in STACK_STAGES:
            continue
        if entry.suffix in (".sps", ".log", ".html") or entry.name.endswith((".commands.json", ".registration.json")):
            continue
        target = destination / entry.name
        if entry.is_dir():
            shutil.copytree(
                entry, target, copy_function=transfer,
                ignore=shutil.ignore_patterns("*.html"),
            )
        else:
            transfer(entry, target)


def run_stack(
    siril: Siril,
    files: Sequence[Path],
    cfg: ConfigMap,
    input_dir: Path | str,
    work_dir: Path | str,
    sequence: str,
    output_path: Path | str,
    prepare: Sequence[SirilCommand],
    stack_line: SirilCommand | str,
    framing: str,
    stack_report: JSONReport | None = None,
) -> bool:
    """Register untouched inputs, diagnose, then apply exactly one resampling.

    Output discovery prefers .fits while accepting legacy .fit files; output_path
    remains the extensionless base for the associated drizzle report.
    Each executed stage starts with an INFO section banner, including optional
    CFA reconstruction, robust realignment and Drizzle capability checks.
    The preliminary Siril startup/version check is stored in 04_drizzle;
    it does not exercise the Drizzle resampling commands.

    The initial Siril result is persisted in registration.json before Python
    filters modify sequence inclusion. selection_flow records independent-frame
    counts at each selection boundary, with ordered quality/profile substeps;
    weighting repetitions never enter these counts. The local selection audit
    separates the complete inventory from poses admissible after registration.
    Optional astrometry runs only on retained independent poses, immediately
    before final resampling. Any partial solve triggers a global stellar
    realignment. Final image astrometry is attempted even when the optional
    pre-stack solve is disabled; its failure preserves the completed stack.
    The stack is then cropped to the rectangle covered by every aligned pose,
    since distortion correction can leave empty borders that framing=min keeps.
    A sole surviving exposure bypasses sequence processing, Drizzle and stacking;
    it is copied (individually demosaiced for CFA) then solved for downstream use.
    """
    log_section("Stacking — Alignement initial des images")
    if not siril.run_commands(
        [*prepare, command('close')], str(input_dir), name="01_registration"
    ):
        return False
    log_section("Stacking — Contrôle de qualité, sélection et pondération")
    registration_dir = Path(input_dir)
    quality_dir = reset_stage(Path(work_dir) / "03_quality")
    stacking_dir = reset_stage(Path(work_dir) / "05_stacking")
    capability_path = reset_stage(Path(work_dir) / "04_drizzle")
    copy_stage_inputs(registration_dir, quality_dir)
    input_dir = quality_dir
    try:
        image_sequence = SirilSequence.read(
            Path(input_dir) / f"{sequence}.seq", source_files=files
        )
    except (OSError, ValueError) as exc:
        logging.error("Séquence Siril illisible : %s", exc)
        return False
    images = image_sequence.images
    headers = [fits.getheader(image.processing_path) for image in images]
    first = headers[0]
    native = first.get("NAXIS", 0) == 2 and first.get("BAYERPAT", "").strip() in (
        "RGGB",
        "BGGR",
        "GRBG",
        "GBRG",
    )
    focal, pixel = first.get("FOCALLEN"), first.get("XPIXSZ")
    sampling = (
        206.265 * float(pixel) * float(first.get("XBINNING", 1)) / float(focal)
        if focal and pixel and float(focal) > 0
        else None
    )
    metadata = dict(
        native_cfa=bool(native),
        bayer_pattern=first.get("BAYERPAT"),
        focal_length_mm=focal,
        pixel_size_um=pixel,
        binning=[first.get("XBINNING", 1), first.get("YBINNING", 1)],
        dimensions=[first.get("NAXIS1"), first.get("NAXIS2")],
        sampling_arcsec_px=sampling,
        unique_inputs=len({str(Path(p).resolve()) for p in files}),
        effective_inputs=len(files),
    )
    records, error, effective_entries = [], None, 0
    geometry_checks = []
    stellar_report = None
    selection_decisions: list[JSONReport] = []
    selection_flow: list[JSONReport] = []
    registered: int | None = None
    try:
        # Compute quality thresholds on independent exposures, before weighting.
        unique_by_source = {}
        for i, image in enumerate(images):
            unique_by_source.setdefault(str(image.processing_path.resolve()), i)
        unique_indices = list(unique_by_source.values())
        independent_images = [images[i] for i in unique_indices]
        registration_report = _registration_snapshot(independent_images)
        api_path = registration_dir / '01_registration.registration.json'
        if api_path.is_file():
            with api_path.open(encoding='utf-8') as stream:
                registration_report['siril_api'] = json.load(stream)
        registration_path = registration_dir / 'registration.json'
        registration_temporary = registration_path.with_suffix('.json.tmp')
        registration_temporary.write_text(json.dumps(
            registration_report, indent=2, ensure_ascii=False, allow_nan=False,
        ) + '\n')
        registration_temporary.replace(registration_path)
        registered = int(registration_report['aligned_count'])
        selection_flow.append(dict(
            stage='registration', label='Registration initiale Siril',
            input_count=len(independent_images),
            rejected_count=len(independent_images) - registered,
            remaining_count=registered,
        ))
        geometry_checks.append(filter_registration_geometry(image_sequence))
        valid_registration = [
            image.included and image.registration().valid
            for image in independent_images
        ]
        after_geometry = int(sum(valid_registration))
        selection_flow.append(dict(
            stage='registration_geometry', label='Contrôle géométrique Python',
            input_count=registered, rejected_count=registered - after_geometry,
            remaining_count=after_geometry,
        ))
        unique_selection = quality_mask(
            independent_images, cfg, valid_registration, audit=selection_decisions
        )
        after_quality = int(unique_selection.sum())
        filter_steps: list[JSONReport] = []
        surviving = after_geometry
        filter_labels = {
            'max_fwhm': 'Plafond FWHM', 'fwhm_filter': 'Filtre FWHM',
            'fwhm_reject_percent': 'Pourcentage de rejet FWHM',
            'roundness_filter': 'Filtre de rondeur',
            'nbstars_filter': 'Filtre du nombre d’étoiles',
        }
        for criterion, label in filter_labels.items():
            checks = [check for frame in selection_decisions for check in frame['checks']
                      if check['criterion'] == criterion]
            rejected = sum(check['status'] == 'FAIL' for check in checks)
            enabled = any(check['status'] != 'DISABLED' for check in checks)
            filter_steps.append(dict(
                stage=criterion, label=label, input_count=surviving,
                rejected_count=rejected, remaining_count=surviving - rejected,
                enabled=enabled,
            ))
            surviving -= rejected
        selection_flow.append(dict(
            stage='quality_filters', label='Filtres qualité sur les mesures Siril',
            input_count=after_geometry, rejected_count=after_geometry - after_quality,
            remaining_count=after_quality, children=filter_steps,
        ))
        stellar_report = filter_stellar_profiles(
            independent_images, unique_selection, cfg
        )
        after_profiles = int(unique_selection.sum())
        profile_steps: list[JSONReport] = []
        profile_survivors = after_quality
        profile_reasons_seen: set[int] = set()
        for criterion, label in [('r80', 'Étalement R80'), ('elongation', 'Allongement cohérent')]:
            rejected_indices = {
                int(frame['sequence_index']) for frame in stellar_report.get('frames', [])
                if criterion in frame.get('reasons', [])
            } - profile_reasons_seen
            rejected = len(rejected_indices)
            profile_steps.append(dict(
                stage=criterion, label=label, input_count=profile_survivors,
                rejected_count=rejected, remaining_count=profile_survivors - rejected,
                enabled=bool(stellar_report.get('enabled')),
            ))
            profile_survivors -= rejected
            profile_reasons_seen.update(rejected_indices)
        selection_flow.append(dict(
            stage='stellar_profiles', label='Contrôle des profils stellaires',
            input_count=after_quality, rejected_count=after_quality - after_profiles,
            remaining_count=after_profiles, children=profile_steps,
        ))
        profiles_by_index = {frame['sequence_index']: frame
                             for frame in stellar_report.get('frames', [])}
        geometry_reasons = {str(Path(frame['filename']).resolve()): frame['reason']
                            for frame in geometry_checks[0].get('rejected', [])}
        for index, frame in enumerate(selection_decisions):
            if frame['source'] in geometry_reasons:
                frame['geometry_reason'] = geometry_reasons[frame['source']]
            profile = profiles_by_index.get(index)
            if profile is not None:
                frame['profile'] = {key: value for key, value in profile.items()
                                    if key not in ('stars', 'group')}
                if profile['status'] == 'rejected':
                    frame['reasons'].extend(profile.get('reasons', []))
            frame['profile_status'] = (
                profile['status'] if profile is not None else
                'DISABLED' if not stellar_report.get('enabled') else 'SKIPPED'
            )
            frame['status'] = 'accepted' if unique_selection[index] else 'rejected'
        logging.info(
            "Sélection qualité — bilan : %d image(s) retirée(s), %d/%d restante(s)",
            len(independent_images) - int(unique_selection.sum()),
            int(unique_selection.sum()),
            len(independent_images),
        )
        (quality_dir / "stellar_profiles.json").write_text(
            json.dumps(stellar_report, indent=2, ensure_ascii=False, allow_nan=False)
            + "\n"
        )
        selected_sources = {
            str(image.processing_path.resolve())
            for image, keep in zip(independent_images, unique_selection)
            if keep
        }
        seen = set()
        for i, image in enumerate(images):
            source = str(image.processing_path.resolve())
            registration = image.registration()
            if (
                source in seen
                or source not in selected_sources
                or not image.included
                or not registration.valid
            ):
                continue
            seen.add(source)
            h = registration.homography
            records.append(
                dict(
                    source=source,
                    sequence_index=i,
                    date_obs=headers[i].get("DATE-OBS"),
                    dx=float(h[0, 2] / h[2, 2]),
                    dy=float(h[1, 2] / h[2, 2]),
                    fwhm=registration.fwhm,
                    roundness=registration.roundness,
                    nbstars=registration.number_of_stars,
                    homography=h.tolist(),
                    dithering_headers={
                        key: headers[i][key]
                        for key in headers[i]
                        if "DITH" in key.upper()
                    },
                )
            )
        records.sort(key=lambda r: (r["date_obs"] or "", r["source"]))
        effective_entries = apply_quality_weights(
            image_sequence, records, cfg, expand=False
        )
    except (OSError, ValueError, IndexError, StopIteration) as exc:
        error = str(exc)
        records = []
    if stack_report is not None:
        stack_report.update(
            kept_unique_for_stack=len(records),
            kept_effective_for_stack=effective_entries,
            rejected_registration_quality=metadata["unique_inputs"] - len(records),
            weighted_extra_entries=max(0, effective_entries - len(records)),
        )
    log_section("Stacking — Analyse et choix du Drizzle")
    filter_setting = cfg.get(STACK_SETTING_KEY)
    extraction = (isinstance(filter_setting, Mapping)
                  and filter_setting.get("strategy") == R_GB_EXTRACTION_STRATEGY)
    scale = cfg.get("drizzle_scale", "auto")
    scale = 2 if scale == "auto" else float(scale)
    if extraction:
        # SPEC-002 : la grille des photosites R (demi-résolution) est drizzlée
        # ×2, ce qui rend la résolution CFA ; une autre échelle déformerait
        # le recalage des composantes.
        if scale != 2:
            logging.warning(
                "Extraction R/GB : échelle Drizzle %s ignorée, ×2 imposé "
                "(grille des photosites R vers la résolution CFA)", scale)
        scale = 2
    # Copie pour l'analyse seulement : cfg reste la clé de cache du rapport.
    analysis_cfg = {**cfg, "drizzle_scale": 2} if extraction else cfg
    # Pixels de sortie rapportés à la pose CFA : ×1 en extraction R/GB.
    pixel_factor = 1 if extraction else scale**2
    frame_bytes = int(
        first["NAXIS1"]
        * first["NAXIS2"]
        * (3 if native else first.get("NAXIS3", 1))
        * 4
        * pixel_factor
    )
    memory = memory_resources()
    available = memory["available_memory_bytes"]
    logging.info(
        "RAM disponible pour Drizzle : %.2f Gio (source : %s) ; swap libre : %s, non ajouté au budget RAM.",
        available / 2**30,
        memory["memory_available_source"],
        f"{memory['free_swap_bytes'] / 2**30:.2f} Gio"
        if memory["free_swap_bytes"] is not None
        else "inconnu",
    )
    resources = dict(
        pixel_multiplier=pixel_factor,
        estimated_disk_bytes=frame_bytes * (max(len(files), effective_entries) + 2) * 2,
        estimated_memory_bytes=frame_bytes * 8,
        **memory,
        free_disk_bytes=shutil.disk_usage(input_dir).free,
    )
    resources["estimated_output_bytes"] = frame_bytes * 2
    resources["free_output_disk_bytes"] = shutil.disk_usage(
        Path(output_path).parent
    ).free
    resources["sufficient"] = (
        frame_bytes * 2 < resources["free_output_disk_bytes"]
        and resources["estimated_disk_bytes"] < resources["free_disk_bytes"]
        and resources["estimated_memory_bytes"] < available
    )
    decision = analyse(records, analysis_cfg, metadata, resources)
    if extraction and decision["enabled"]:
        decision["sampling_out"] = metadata["sampling_arcsec_px"]
    if not error and len(records) == 1:
        decision['enabled'] = False
        decision['decision'] = 'Image unique, sans empilement'
    supported, capability_dir = None, None
    if decision["enabled"]:
        log_section("Stacking — Vérification de la compatibilité Drizzle")
        capability_dir = capability_path
        supported = siril.run_commands(
            [command('cd', capability_dir), command('close')],
            str(capability_dir),
            name="04_drizzle",
        )
        if not supported:
            raise RuntimeError(
                "La vérification de compatibilité Drizzle a échoué ; "
                f"consulter {capability_dir / '04_drizzle.log'}"
            )
    if capability_dir is None:
        write_skipped_drizzle(
            capability_path / "SKIPPED.txt", decision, analysis_error=error,
        )
    decision["siril_drizzle_supported"] = supported
    report = dict(
        schema_version=2,
        quality_pipeline_version=QUALITY_PIPELINE_VERSION,
        geometry_checks=geometry_checks,
        selection_decisions=selection_decisions,
        selection_flow=selection_flow,
        stellar_profiles=dict(
            report=str(quality_dir / "stellar_profiles.json"),
            **{
                k: v
                for k, v in stellar_report.items()
                if k != "frames"
            },
        )
        if stellar_report is not None
        else None,
        stages=dict(
            registration=str(registration_dir),
            quality=str(quality_dir),
            stacking=str(stacking_dir),
            capability=str(capability_path),
            capability_executed=capability_dir is not None,
        ),
        quality_selection=dict(
            independent_retained=len(records),
            effective_stack_entries=effective_entries,
            rejected=metadata["unique_inputs"] - len(records),
            before_drizzle=True,
        ),
        created_utc=datetime.now(timezone.utc).isoformat(),
        metadata=metadata,
        resources=resources,
        analysis=decision,
        frames=records,
        analysis_error=error,
        settings=cfg,
        status="pending",
        output=str(output_path),
    )
    report_path = Path(str(output_path) + ".drizzle.json")

    def save() -> None:
        """Persiste diagnostics, décisions et effectifs par étape sans les recalculer."""
        final = report.get('final_selection')
        if isinstance(final, dict) and isinstance(final.get('sources'), list):
            final_sources = set(final['sources'])
            for frame in selection_decisions:
                frame['final_status'] = 'retained' if frame['source'] in final_sources else 'excluded'
        selected_records = {record['source']: record for record in records}
        for frame in selection_decisions:
            record = selected_records.get(frame['source'])
            if record is not None:
                frame['weighting'] = {key: record[key] for key in (
                    'roundness_multiplicity', 'fwhm_multiplicity',
                    'quality_multiplicity', 'effective_stack_entries') if key in record}
        decisions_path = quality_dir / 'selection_decisions.json'
        decisions_temporary = decisions_path.with_suffix('.json.tmp')
        decisions_temporary.write_text(json.dumps(
            dict(schema_version=2, stage='pre_stack_selection', frames=selection_decisions,
                 input_count=registered, inventory_count=metadata['unique_inputs'],
                 selection_flow=selection_flow,
                 profile_references=stellar_report.get('references', []) if stellar_report else [],
                 complete=error is None, error=error),
            indent=2, ensure_ascii=False, allow_nan=False) + '\n')
        decisions_temporary.replace(decisions_path)
        stacked_audit = stacking_dir / decisions_path.name
        if stacked_audit.exists():
            stacked_temporary = stacked_audit.with_suffix('.json.tmp')
            stacked_temporary.write_bytes(decisions_path.read_bytes())
            stacked_temporary.replace(stacked_audit)
        temporary = report_path.with_suffix(".json.tmp")
        temporary.write_text(
            json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
        )
        temporary.replace(report_path)

    report["per_session"] = {}
    for session in sorted({str(Path(r["source"]).parent) for r in records}):
        session_records = [
            r for r in records if str(Path(r["source"]).parent) == session
        ]
        session_metadata = dict(metadata, unique_inputs=len(session_records))
        report["per_session"][session] = analyse(
            session_records, cfg, session_metadata, resources
        )
    for i, frame in enumerate(records):
        frame["fx"] = frame["dx"] % 1
        frame["fy"] = frame["dy"] % 1
        same_session = (
            i > 0
            and Path(frame["source"]).parent == Path(records[i - 1]["source"]).parent
        )
        frame["ddx"] = frame["dx"] - records[i - 1]["dx"] if same_session else None
        frame["ddy"] = frame["dy"] - records[i - 1]["dy"] if same_session else None
        frame["displacement_px"] = (
            float(np.hypot(frame["ddx"], frame["ddy"])) if same_session else None
        )
    if error:
        decision["reason_details"].insert(
            0,
            {
                "criterion": "analysis_error",
                "message": f"Analyse interrompue : {error}.",
            },
        )
    save()
    logging.info(
        "Analyse Drizzle\nImages analysées : %s ; retenues : %s\n"
        "Dithering détecté : %s ; dithers : %s ; fréquence : %s poses\n"
        "Amplitude médiane : %s px ; couverture : %s\n"
        "CFA : %s ; échantillonnage : %s arcsec/px ; FWHM : %s px\n"
        "Score : %.2f ; décision : %s ; pixfrac : %s ; kernel : %s\nRaisons : %s",
        metadata["unique_inputs"],
        decision["images_retained"],
        decision["dithering_detected"],
        decision["dither_count"],
        decision["frequency_frames"],
        decision["amplitude_median_px"],
        decision["coverage"],
        metadata["bayer_pattern"],
        sampling,
        decision["fwhm_pixels"],
        decision["drizzle_score"],
        decision["decision"],
        decision["pixfrac"],
        decision["kernel"],
        "\n  - " + "\n  - ".join(item["message"] for item in decision["reason_details"])
        if decision["reason_details"]
        else "tous les critères sont satisfaits",
    )
    if len(records) == 1:
        logging.info('Une seule pose retenue : Drizzle et empilement seront ignorés.')
    elif cfg.get("drizzle") == "off":
        logging.info("Drizzle désactivé explicitement (mode off).")
    elif not decision["enabled"]:
        logging.info(
            "Drizzle non activé automatiquement : voir les critères détaillés ci-dessus."
        )
    else:
        if decision["reasons"]:
            logging.warning(
                "Drizzle forcé malgré ces critères non satisfaits : %s",
                "; ".join(item["message"] for item in decision["reason_details"]),
            )
        logging.info(
            "Drizzle ×%s : pixels et stockage approximatif ×%s%s",
            decision["scale"],
            pixel_factor,
            " (grille des photosites R, résolution CFA rendue)" if extraction else "",
        )
    if error or not records:
        report["status"] = "failed"
        save()
        logging.error(
            "Sélection qualité impossible, empilement interrompu : %s",
            error or "aucune pose retenue",
        )
        return False
    logging.info(
        "Sélection AVANT Drizzle\n"
        "Images distinctes retenues      : %d\n"
        "Entrées après pondération       : %d\n"
        "Dont répétitions pour pondération : %d",
        len(records),
        effective_entries,
        effective_entries - len(records),
    )
    copy_stage_inputs(quality_dir, stacking_dir)
    # Even Siril builds that ignore exclusions during calibrate now see only
    # retained, independent poses. Weighted aliases are added after resampling.
    processing_sequence = SirilSequence.read(
        stacking_dir / f"{sequence}.seq", source_files=files
    )
    processing_sequence = processing_sequence.selected_registration_copy()
    processing_sequence.write()
    input_dir = stacking_dir
    prefix = sequence
    def execute(lines: Sequence[SirilCommand | str], name: str) -> bool:
        """Exécute une étape Siril nommée et indique son succès."""
        return siril.run_commands(
            [command('cd', stacking_dir), *(SirilCommand.from_text(line) if isinstance(line, str) else line for line in lines), command('close')],
            str(stacking_dir),
            name=name,
        )

    allowed = {image.number for image in image_sequence.images if image.included}
    sources_by_number = {
        image.number: str(image.processing_path.resolve())
        for image in image_sequence.images
    }

    def validate_new_registration(new_prefix: str) -> bool:
        """Contrôle les nouveaux alignements sans réintroduire les images déjà exclues."""
        nonlocal allowed
        try:
            aligned = SirilSequence.read(stacking_dir / f"{new_prefix}.seq")
            eligible_sources = {sources_by_number[number] for number in allowed
                                if number in sources_by_number}
            check = filter_registration_geometry(aligned, allowed_numbers=allowed)
            rejected_by_source = {
                sources_by_number[frame['number']]: frame['reason']
                for frame in check['rejected'] if frame['number'] in sources_by_number
            }
            for frame in selection_decisions:
                active = frame['source'] in eligible_sources
                reason = rejected_by_source.get(frame['source'])
                frame['checks'].append(dict(
                    criterion='registration_geometry', stage=new_prefix,
                    status='SKIPPED' if not active else 'FAIL' if reason else 'PASS',
                    rule='Transformation valide et échelles locales autorisées',
                    threshold=dict(min_scale=check['min_scale'], max_scale=check['max_scale']),
                    reason=reason,
                ))
                if active and reason:
                    frame['reasons'].append(reason)
            geometry_checks.append(check)
            allowed = {image.number for image in aligned.images if image.included}
            surviving_sources = {sources_by_number[number] for number in allowed
                                 if number in sources_by_number}
            selection_flow.append(dict(
                stage='registration_geometry', label='Contrôle géométrique : ' + new_prefix,
                input_count=len(eligible_sources),
                rejected_count=len(eligible_sources - surviving_sources),
                remaining_count=len(eligible_sources & surviving_sources),
            ))
            save()
            if not allowed:
                raise ValueError("aucune image après contrôle géométrique")
            return True
        except (OSError, ValueError, IndexError) as exc:
            logging.error("Alignement inutilisable avant rééchantillonnage : %s", exc)
            report["status"] = "failed"
            report["alignment_error"] = str(exc)
            save()
            return False

    def failed_stage() -> bool:
        """Marque l’étape en échec, enregistre le rapport et retourne False."""
        report["status"] = "failed"
        save()
        return False

    def finish_single_exposure(number: int) -> bool:
        """Transmet la seule pose survivante sans traitement de séquence.

        Repart de sa source calibrée pour éviter toute interpolation inutile.
        Préserve l'audit des rejets et, si un essai a déjà eu lieu, le statut
        astrométrique initial. La résolution finale agit sur une copie distincte.
        """
        source = Path(sources_by_number[number])
        log_section('Stacking — Image unique, empilement ignoré')
        try:
            prepared = SingleExposureProcessor(siril).post_process(
                source, Path(str(output_path) + '.fits'),
                argparse.Namespace(single_exposure_work_dir=stacking_dir / 'single_exposure'),
            )
        except (OSError, RuntimeError, ValueError) as exc:
            report['single_exposure_error'] = str(exc)
            failed_stage()
            raise
        report.update(
            stacking_skipped=True, single_exposure=prepared,
            output=prepared['output_image'], status='completed',
            final_selection=dict(independent_retained=1, effective_stack_entries=1,
                                 sources=[str(source)]),
        )
        report.setdefault('initial_astrometry', dict(
            status='skipped', reason='single_exposure', fallback=None,
        ))
        report['acquisition'] = StackingAnnotation.capture_acquisition([source])
        if stack_report is not None:
            stack_report.update(
                kept_unique_for_stack=1, kept_effective_for_stack=1,
                rejected_registration_quality=metadata['unique_inputs'] - 1,
                weighted_extra_entries=0, stacking_skipped=True,
            )
        log_section('Stacking — Résolution astrométrique de l’image unique')
        report['final_astrometry'] = StackAstrometryProcessor(siril).post_process(
            Path(prepared['output_image']), stacking_dir / 'final_astrometry.json',
        )
        save()
        return True

    def finish_remaining_exposure() -> bool:
        """Termine sur la seule pose restante, sauf en extraction R/GB.

        SingleExposureProcessor dématrice : une extraction annoncée ne doit
        pas devenir une image RGB silencieuse, ni être mise en cache.
        """
        if extraction:
            logging.error("Extraction R/GB impossible sur une seule pose retenue")
            report["extraction_error"] = "single_exposure"
            return failed_stage()
        return finish_single_exposure(next(iter(allowed)))

    if extraction and not native:
        logging.error("Extraction R/GB impossible : poses déjà dématricées ou non CFA")
        report["extraction_error"] = "not_native_cfa"
        return failed_stage()
    if len(allowed) == 1:
        return finish_remaining_exposure()
    if supported is False and cfg.get("drizzle") == "force":
        logging.error("Drizzle forcé impossible : Siril 1.4 requis")
        return failed_stage()
    if extraction:
        # SPEC-002 : composantes R et G+B extraites de chaque pose CFA puis
        # composées en HOO, pour un seul alignement des deux composantes.
        # Extraction Siril sans rééchantillonnage (ses options décalent les
        # composantes) ; recalage sur les photosites R dans compose_frames.
        # Drizzle admis : grille des photosites R puis Drizzle ×2 ; sinon la
        # composante rouge est suréchantillonnée ×2.
        half_resolution = bool(decision["enabled"])
        log_section("Stacking — Extraction R/GB et composition HOO")
        logging.info(
            "Extraction R/GB (%s) : composante rouge %s, bleu-vert %s ; %s",
            filter_setting.get("filter"), filter_setting["components"]["red"],
            filter_setting["components"]["blue_green"],
            "grille des photosites R puis Drizzle ×2" if half_resolution
            else "composante rouge suréchantillonnée ×2 (spline cubique, position des photosites R)")
        if not execute([f"seqextract_HaOIII {prefix}"], "04_rgb_extraction"):
            report["extraction_error"] = "siril_extraction_failed"
            return failed_stage()
        try:
            composed = compose_frames(stacking_dir, prefix, filter_setting["components"],
                                      half_resolution=half_resolution)
        except (OSError, ValueError) as exc:
            logging.error("Composition HOO impossible : %s", exc)
            report["extraction_error"] = str(exc)
            return failed_stage()
        report["rgb_extraction"] = dict(
            filter=filter_setting.get("filter"), profile=filter_setting.get("profile"),
            components=dict(filter_setting["components"]),
            mixed=list(filter_setting.get("mixed", [])),
            grid="half" if half_resolution else "full",
            frames=len(composed),
            red_interpolated=not half_resolution,
            blue_green_sites="G",
        )
        logging.info(
            "Composante %s tirée des seuls photosites G (sites B et R interpolés)",
            filter_setting["components"]["blue_green"])
        if not execute(
            [f"register {COMPOSITE_PREFIX}{prefix} -2pass "
             f"-transf={cfg.get('align_transform', 'affine')}"],
            "04_hoo_registration",
        ):
            report["extraction_error"] = "siril_registration_failed"
            return failed_stage()
        prefix = f"{COMPOSITE_PREFIX}{prefix}"
        if not validate_new_registration(prefix):
            return False
        if len(allowed) == 1:
            return finish_remaining_exposure()
        options = (f"-drizzle -scale={decision['scale']} -pixfrac={decision['pixfrac']} -kernel={decision['kernel']}"
                   if decision["enabled"] else "")
    elif decision["enabled"]:
        options = f"-drizzle -scale={decision['scale']} -pixfrac={decision['pixfrac']} -kernel={decision['kernel']}"
    else:
        options = ""
        if native:
            log_section("Stacking — Dématriçage et réalignement CFA")
            if not execute(
                [
                    f"calibrate {sequence} -debayer -prefix=debayer_",
                    f"register debayer_{sequence} -2pass -transf={cfg.get('align_transform', 'affine')}",
                ],
                "04_debayer_registration",
            ):
                return failed_stage()
            prefix = f"debayer_{sequence}"
            if not validate_new_registration(prefix):
                return False
            if len(allowed) == 1:
                return finish_remaining_exposure()
    if not decision["enabled"] and cfg.get("robust_realign", True):
        log_section("Stacking — Réalignement robuste")
        if not execute(
            [
                f"seqapplyreg {prefix} -filter-included -framing={framing}",
                f"register r_{prefix} -2pass -transf={cfg.get('align_transform', 'affine')}",
            ],
            "04_realign",
        ):
            return failed_stage()
        prefix = f"r_{prefix}"
        if not validate_new_registration(prefix):
            return False
        if len(allowed) == 1:
            return finish_remaining_exposure()
    astrometry = StackAstrometryProcessor(siril)
    report['initial_astrometry'] = dict(status='disabled', fallback=None)
    if cfg.get('enable_stack_platesolve', True):
        log_section("Stacking — Astrométrie des poses sélectionnées")
        # Compact again after the optional CFA/robust branches: a failed
        # solve must never resurrect an exposure rejected by those checks.
        selected = SirilSequence.read(stacking_dir / f'{prefix}.seq')
        selected = selected.selected_registration_copy()
        selected.write()
        try:
            report['initial_astrometry'] = astrometry.post_process(
                selected.path, stacking_dir / 'initial_astrometry.json',
                argparse.Namespace(align_transform=cfg.get('align_transform', 'affine')),
            )
        except (RuntimeError, OSError, ValueError, np.linalg.LinAlgError) as exc:
            audit = stacking_dir / 'initial_astrometry.json'
            if audit.is_file():
                report['initial_astrometry'] = json.loads(audit.read_text())
            report['alignment_error'] = str(exc)
            failed_stage()
            raise
        if report['initial_astrometry']['status'] == 'failed':
            if not validate_new_registration(prefix):
                return False
            if len(allowed) == 1:
                return finish_remaining_exposure()
        save()
    log_section(
        "Stacking — Application de l’alignement"
        + (" avec Drizzle" if decision["enabled"] else "")
    )
    if not execute(
        [f"seqapplyreg {prefix} -filter-included -framing={framing} {options}"],
        "04_applyreg",
    ):
        return failed_stage()
    log_section("Stacking — Préparation des pondérations finales")
    try:
        aligned = SirilSequence.read(stacking_dir / f"r_{prefix}.seq")
        final_sources, final_entries = materialize_quality_weights(
            aligned, records, sources_by_number, allowed
        )
    except (OSError, ValueError, KeyError) as exc:
        logging.error("Pondération finale impossible : %s", exc)
        report["weighting_error"] = str(exc)
        return failed_stage()
    report["final_selection"] = dict(
        independent_retained=len(final_sources),
        effective_stack_entries=len(allowed),
        sources=sorted(final_sources),
    )
    report["final_selection"]["effective_stack_entries"] = final_entries
    report['acquisition'] = StackingAnnotation.capture_acquisition(
        Path(source) for source in final_sources
    )
    if stack_report is not None:
        stack_report.update(
            kept_unique_for_stack=len(final_sources),
            kept_effective_for_stack=final_entries,
            rejected_registration_quality=metadata["unique_inputs"]
            - len(final_sources),
            weighted_extra_entries=final_entries - len(final_sources),
        )
    save()
    stack_call = SirilCommand.from_text(stack_line) if isinstance(stack_line, str) else stack_line
    final_stack = command(stack_call.name, f'r_{prefix}', *stack_call.arguments[1:], '-filter-included')
    log_section("Stacking — Empilement final")
    success = execute([final_stack], "04_stacking")
    success = success and any(
        Path(str(output_path) + ext).exists() for ext in (".fits", ".fit")
    )
    report["status"] = "completed" if success else "failed"
    if success:
        report["output"] = str(
            next(
                Path(str(output_path) + ext)
                for ext in (".fits", ".fit")
                if Path(str(output_path) + ext).exists()
            )
        )
        log_section("Stacking — Recadrage à la zone couverte par toutes les poses")
        try:
            report['coverage_crop'] = StackCoverageCropper().post_process(
                stacking_dir / f'r_{prefix}.seq', Path(report['output']),
            )
        except (OSError, ValueError) as exc:
            # Le stack non recadré reste celui de Siril : l'échec est signalé
            # dans le journal et le rapport, sans publier un recadrage douteux.
            logging.warning('Recadrage à la zone couverte impossible : %s', exc)
            report['coverage_crop'] = dict(status='failed', error=str(exc))
        log_section("Stacking — Résolution astrométrique du stack final")
        report['final_astrometry'] = astrometry.post_process(
            Path(report['output']), stacking_dir / 'final_astrometry.json',
        )
        if extraction:
            log_section("Stacking — Couches des composantes R/GB")
            # Après l'astrométrie : les couches héritent du WCS du composite.
            try:
                alignment = align_red_plane(Path(report['output']))
                report["rgb_extraction"]["red_alignment"] = alignment
                if alignment["applied"]:
                    logging.info(
                        "Composante %s réalignée sur %s : décalage mesuré (y, x) = "
                        "(%.3f ; %.3f) px ± (%.3f ; %.3f) sur %d étoiles",
                        filter_setting["components"]["red"], filter_setting["components"]["blue_green"],
                        *alignment["offset_px"], *alignment["uncertainty_px"], alignment["stars"])
                else:
                    logging.warning(
                        "Composante %s non réalignée sur %s (%s, %d étoile(s))",
                        filter_setting["components"]["red"], filter_setting["components"]["blue_green"],
                        alignment["reason"], alignment["stars"])
                layers = split_layers(
                    Path(report['output']), filter_setting["components"],
                    filter_setting.get("mixed", ()))
            except (OSError, ValueError) as exc:
                logging.error("Couches R/GB impossibles : %s", exc)
                report["status"] = "failed"
                report["extraction_error"] = str(exc)
                save()
                return False
            report["rgb_extraction"]["layers"] = {role: str(path) for role, path in layers.items()}
            for role, path in layers.items():
                logging.info("Couche %s : %s", filter_setting["components"][role], path)
    save()
    return success
