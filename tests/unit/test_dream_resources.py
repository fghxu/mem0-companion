"""Phase 1B steps 2: resource guards and quiescence (DRM-8.12-8.14)."""
from __future__ import annotations

import json
import os
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
for _p in (ROOT / "adapter", ROOT / "adapter" / "core"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))


def _cfg(make_cfg, **dream):
    return make_cfg(config_json={"dream": dream})


def test_drm_8_13_process_limits_set_thread_caps_without_numpy_import(make_cfg, monkeypatch):
    """DRM-8.13: process limits set ONNX/BLAS caps before heavy imports."""
    from mem0_adapter.dream import resources

    cfg = _cfg(make_cfg, cpu_threads=3)
    monkeypatch.delenv("OMP_NUM_THREADS", raising=False)
    monkeypatch.delenv("MKL_NUM_THREADS", raising=False)
    monkeypatch.delenv("OPENBLAS_NUM_THREADS", raising=False)
    monkeypatch.delenv("ORT_NUM_THREADS", raising=False)
    resources.apply_process_limits(cfg)
    for name in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS", "ORT_NUM_THREADS"):
        assert os.environ[name] == "3"
    import inspect

    assert "numpy" not in inspect.getsource(resources).lower()


def test_drm_8_13_low_memory_defers_resource_check(make_cfg, monkeypatch):
    """DRM-8.13: free RAM below min_free_ram_mb returns low-memory."""
    from mem0_adapter.dream import resources

    cfg = _cfg(make_cfg, min_free_ram_mb=4096)
    monkeypatch.setattr(resources, "_free_ram_mb", lambda: 100)
    assert resources.check(cfg) == "low-memory"
    monkeypatch.setattr(resources, "_free_ram_mb", lambda: 8192)
    assert resources.check(cfg) is None


def _evidence(path: Path, created_at: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE events(id INTEGER PRIMARY KEY, session_id TEXT, created_at TEXT)")
    con.execute("INSERT INTO events(session_id,created_at) VALUES('s',?)", (created_at,))
    con.commit()
    con.close()


def test_drm_8_12_quiescence_defers_on_recent_evidence(make_cfg, tmp_path):
    """DRM-8.12: recent evidence in any harness defers idle runs."""
    from mem0_adapter.dream import quiescence

    cfg = _cfg(make_cfg, idle_quiet_seconds=300)
    data = Path(cfg.data_dir)
    _evidence(data / "evidence.sqlite3", datetime.now(timezone.utc).isoformat())
    assert quiescence.check(cfg, "idle", False) == "DEFERRED_BUSY"
    assert quiescence.check(cfg, "idle", True) is None


def test_drm_8_12_quiescence_ignores_old_evidence_and_running_handoff_age(make_cfg, tmp_path):
    """DRM-8.12: old evidence and old running handoffs do not defer."""
    from mem0_adapter.dream import quiescence

    cfg = _cfg(make_cfg, idle_quiet_seconds=300)
    data = Path(cfg.data_dir)
    _evidence(data / "evidence.sqlite3", (datetime.now(timezone.utc) - timedelta(days=1)).isoformat())
    pending = data / "pending"
    pending.mkdir(parents=True, exist_ok=True)
    old = datetime.now().timestamp() - 200
    running = pending / "old.running"
    running.write_text("{}")
    os.utime(running, (old, old))
    assert quiescence.check(cfg, "idle", False) is None
    fresh = pending / "fresh.running"
    fresh.write_text("{}")
    assert quiescence.check(cfg, "idle", False) == "DEFERRED_BUSY"


def test_check_inflight_ignores_recent_evidence_but_defers_on_fresh_running_handoff(make_cfg, tmp_path):
    from mem0_adapter.dream import quiescence

    cfg = _cfg(make_cfg, idle_quiet_seconds=300)
    data = Path(cfg.data_dir)
    _evidence(data / "evidence.sqlite3", datetime.now(timezone.utc).isoformat())
    assert quiescence.check(cfg, "idle", False) == "DEFERRED_BUSY"
    assert quiescence.check_inflight(cfg, False) is None
    pending = data / "pending"
    pending.mkdir(parents=True, exist_ok=True)
    (pending / "fresh.running").write_text("{}")
    assert quiescence.check_inflight(cfg, False) == "DEFERRED_BUSY"
    assert quiescence.check_inflight(cfg, True) is None


def test_check_inflight_ignores_stale_running_handoff(make_cfg, tmp_path):
    from mem0_adapter.dream import quiescence

    cfg = _cfg(make_cfg, idle_quiet_seconds=300)
    pending = Path(cfg.data_dir) / "pending"
    pending.mkdir(parents=True, exist_ok=True)
    old = datetime.now().timestamp() - 200
    running = pending / "old.running"
    running.write_text("{}")
    os.utime(running, (old, old))
    assert quiescence.check_inflight(cfg, False) is None
