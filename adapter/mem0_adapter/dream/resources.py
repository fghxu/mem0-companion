"""Standard-library process and memory guards for Dream runs."""
from __future__ import annotations

import os


def apply_process_limits(cfg) -> None:
    dream = getattr(cfg, "dream", {}) or {}
    threads = str(int(dream.get("cpu_threads", 2)))
    for name in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS", "ORT_NUM_THREADS"):
        os.environ.setdefault(name, threads)
    if os.name == "nt":
        import ctypes

        ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(), 0x00004000)
    elif hasattr(os, "nice"):
        os.nice(10)


def _free_ram_mb() -> float:
    if os.name == "nt":
        import ctypes

        class MemoryStatus(ctypes.Structure):
            _fields_ = [
                ("length", ctypes.c_ulong), ("memory_load", ctypes.c_ulong),
                ("total_phys", ctypes.c_ulonglong), ("avail_phys", ctypes.c_ulonglong),
                ("total_page", ctypes.c_ulonglong), ("avail_page", ctypes.c_ulonglong),
                ("total_virtual", ctypes.c_ulonglong), ("avail_virtual", ctypes.c_ulonglong),
                ("avail_extended", ctypes.c_ulonglong),
            ]

        status = MemoryStatus()
        status.length = ctypes.sizeof(status)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status))
        return status.avail_phys / (1024 * 1024)
    try:
        return os.sysconf("SC_AVPHYS_PAGES") * os.sysconf("SC_PAGE_SIZE") / (1024 * 1024)
    except (AttributeError, ValueError, OSError):
        return float("inf")


def check(cfg) -> str | None:
    dream = getattr(cfg, "dream", {}) or {}
    if _free_ram_mb() < float(dream.get("min_free_ram_mb", 4096)):
        return "low-memory"
    return None


__all__ = ["apply_process_limits", "check"]
