"""Mémoire vive disponible, pour dimensionner les calculs (Linux, macOS, Windows).

Linux : MemAvailable de /proc/meminfo, qui compte la mémoire récupérable
(caches) ; ailleurs, estimation prudente du système. La swap n'entre jamais
dans le budget.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

from lib.type_defs import JSONReport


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
