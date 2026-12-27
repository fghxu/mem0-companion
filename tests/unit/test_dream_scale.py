"""PATCH-DREAM-004 scale, timeout, and recovery regressions."""
from __future__ import annotations

import builtins
import json
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
for _p in (ROOT / "adapter", ROOT / "adapter" / "core"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from conftest import FakeQdrantRest


def _snapshot(vectors: dict[str, list[float]]):
    from mem0_adapter.dream import collector

    points = {}
    provenance = {}
    for index, memory_id in enumerate(vectors):
        points[memory_id] = {
            "id": memory_id,
            "payload": {
                "user_id": "user", "data": memory_id, "hash": memory_id,
                "updated_at": "2026-01-01", "categories": [],
            },
        }
        provenance[memory_id] = {
            "session_id": f"session-{index}", "updated_at": "2026-01-01",
            "created_at": "2026-01-01",
        }
    return collector.Snapshot(points=points, vectors=vectors, provenance=provenance)


def test_p4_2_edges_are_exact_ordered_and_match_fallback(make_cfg, monkeypatch):
    from mem0_adapter.dream import collector

    vectors = {
        "a": [1.0, 0.0],
        "b": [1.0, 0.0],
        "c": [0.88, (1 - 0.88**2) ** 0.5],
        "d": [0.0, 1.0],
    }
    order = list(vectors)
    expected = [
        (i, j) for i, left in enumerate(order)
        for j, right in enumerate(order[i + 1:], i + 1)
        if collector._cosine(vectors[left], vectors[right]) >= 0.88
    ]
    assert list(collector._edges(vectors, order, 0.88)) == expected

    real_import = builtins.__import__

    def without_numpy(name, *args, **kwargs):
        if name == "numpy" or name.startswith("numpy."):
            raise ImportError("numpy disabled")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", without_numpy)
    assert list(collector._edges(vectors, order, 0.88)) == expected


def test_p4_2_numpy_fallback_logs_once(make_cfg, monkeypatch):
    from mem0_adapter.dream import collector

    cfg = make_cfg()
    snapshot = _snapshot({"a": [1.0, 0.0], "b": [1.0, 0.0]})
    real_import = builtins.__import__

    def without_numpy(name, *args, **kwargs):
        if name == "numpy" or name.startswith("numpy."):
            raise ImportError("numpy disabled")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", without_numpy)
    assert collector._cluster(snapshot, cfg) == [["a", "b"]]
    log_path = Path(cfg.shared_dir) / "dream" / "logs" / "dream.jsonl"
    assert log_path.read_text(encoding="utf-8").count("dream_numpy_missing") == 1


def test_p4_2_cluster_timeout_raises_stage1_timeout(make_cfg, monkeypatch):
    from mem0_adapter.dream import collector

    cfg = make_cfg(config_json={"dream": {"max_wall_seconds": 1}})
    snapshot = _snapshot({"a": [1.0, 0.0], "b": [1.0, 0.0]})
    monkeypatch.setattr(collector.time, "monotonic", lambda: 1000.0)
    with pytest.raises(collector.Stage1TimeoutError):
        collector._cluster(snapshot, cfg, started_at=0.0)


def test_p4_2_run_timeout_is_failed_without_proposals(make_cfg, monkeypatch):
    from mem0_adapter import ledger
    from mem0_adapter.dream import collector, committer, quiescence, resources, runctl

    cfg = make_cfg(config_json={"dream": {"enabled": True, "mode": "plan"}})
    monkeypatch.setattr(resources, "apply_process_limits", lambda _: None)
    monkeypatch.setattr(resources, "check", lambda _: None)
    monkeypatch.setattr(quiescence, "check", lambda *args: None)
    monkeypatch.setattr(committer, "reconcile_runs", lambda *args, **kwargs: {"status": "OK"})

    class TimeoutCollector:
        @staticmethod
        def collect(*args, **kwargs):
            raise collector.Stage1TimeoutError()

    result = runctl.run(
        cfg, force=True, mode="plan", qdrant=FakeQdrantRest(), collector=TimeoutCollector,
    )
    assert result["status"] == "FAILED"
    assert result["error"] == "stage1-timeout"
    led = ledger.open_ledger(cfg)
    try:
        row = led.con.execute(
            "SELECT status,error_detail FROM dream_runs"
        ).fetchone()
        assert row == ("FAILED", "stage1-timeout")
        assert led.con.execute("SELECT COUNT(*) FROM dream_proposals").fetchone()[0] == 0
    finally:
        led.close()


def test_p4_2_deferral_uses_encounter_index(make_cfg):
    from mem0_adapter.dream import collector

    class NoIteration(list):
        def __iter__(self):
            raise AssertionError("raw encounters must not be scanned")

    snapshot = _snapshot({
        "a": [1.0, 0.0], "b": [1.0, 0.0],
        "c": [0.0, 1.0], "d": [0.0, 1.0],
    })
    snapshot.encounters = NoIteration()
    for memory_id in snapshot.provenance:
        snapshot.provenance[memory_id] = {}
    snapshot.encounters_by_memory = {
        "c": [{"memory_id": "c", "seen_at": "2026-01-02"}],
        "d": [{"memory_id": "d", "seen_at": "2026-01-03"}],
    }
    cfg = make_cfg(config_json={"dream": {"max_clusters_per_run": 1}})
    assert collector._cluster(snapshot, cfg) == [["a", "b"]]
    assert snapshot.deferred_min_at == "2026-01-02"


def test_p4_2_summary_never_serializes_vectors(make_cfg):
    from mem0_adapter.dream import collector

    snapshot = _snapshot({"a": [1.0, 0.0], "b": [1.0, 0.0]})
    snapshot.clusters = [["a", "b"]]
    serialized = json.dumps(snapshot.as_dict(), default=str)
    assert "vector" not in serialized
    assert "1.0" not in serialized


def _decay_runner(make_cfg, points, **dream):
    from mem0_adapter.dream import collector, runtime

    cfg = make_cfg(config_json={"dream": {"enabled": True, **dream}})
    snapshot = collector.Snapshot(points=points)
    return runtime._Runner(
        cfg, snapshot, "run-decay", no_llm=True, stages=None,
        started=time.monotonic(), llm_factory=None, memory_factory=None, log=None,
    )


def _old_point(memory_id: str, *, encounters: int = 1, decay_factor=None):
    payload = {
        "user_id": "user", "data": memory_id, "hash": memory_id,
        "created_at": "2025-01-01", "last_seen_at": "2025-01-01",
        "encounter_count": encounters, "categories": [],
    }
    if decay_factor is not None:
        payload["decay_factor"] = decay_factor
    return {"id": memory_id, "payload": payload, "classification": "atomic"}


def test_p4_3_decay_is_quantized_and_skips_noops(make_cfg, monkeypatch):
    from datetime import datetime, timezone
    from mem0_adapter.dream import runtime

    monkeypatch.setattr(runtime, "datetime", type("DateTime", (datetime,), {
        "now": classmethod(lambda cls, tz=None: datetime(2026, 1, 1, tzinfo=timezone.utc)),
    }))
    runner = _decay_runner(
        make_cfg,
        {
            "old": _old_point("old"),
            "same": _old_point("same", decay_factor=0.55),
            "frequent": _old_point("frequent", encounters=3),
        },
        decay_after_days=90,
    )
    runtime._decay(runner)
    proposals = {item["target_memory_id"]: item for item in runner.proposals}
    assert "same" not in proposals
    assert proposals["old"]["fields"]["decay_factor"] == 0.55
    assert proposals["frequent"]["fields"]["decay_factor"] == 0.70


def test_p4_3_decay_cap_is_oldest_first(make_cfg, monkeypatch):
    from datetime import datetime, timezone
    from mem0_adapter.dream import runtime

    monkeypatch.setattr(runtime, "datetime", type("DateTime", (datetime,), {
        "now": classmethod(lambda cls, tz=None: datetime(2026, 1, 1, tzinfo=timezone.utc)),
    }))
    points = {
        f"m{index}": _old_point(f"m{index}")
        for index in range(5)
    }
    points["m0"]["payload"]["last_seen_at"] = "2024-01-01"
    points["m1"]["payload"]["last_seen_at"] = "2024-06-01"
    runner = _decay_runner(make_cfg, points, max_decay_mutations_per_run=2)
    runtime._decay(runner)
    assert len(runner.proposals) == 2
    assert [item["target_memory_id"] for item in runner.proposals] == ["m0", "m1"]


def test_p4_3_score_only_mutations_use_separate_cap(make_cfg):
    from mem0_adapter.dream import validator

    cfg = make_cfg(config_json={"dream": {
        "max_mutations_per_run": 50, "max_decay_mutations_per_run": 2,
    }})
    proposals = [
        {"action_type": "LEDGER_ONLY", "fields": {"decay_factor": 0.75},
         "operations": [{"op_type": "QDRANT_PATCH"}]}
        for _ in range(3)
    ]
    assert validator.check_blast_radius(
        cfg, proposals, active_managed_count=100, total_mutations=3,
    ) == "CIRCUIT_BREAKER_TRIPPED"
    cfg.dream["max_decay_mutations_per_run"] = 3
    assert validator.check_blast_radius(
        cfg, proposals, active_managed_count=100, total_mutations=3,
    ) is None


def test_p4_3_destructive_batch_still_trips(make_cfg):
    from mem0_adapter.dream import validator

    cfg = make_cfg(config_json={"dream": {"max_archive_fraction": 0.25}})
    proposals = [{"action_type": "ARCHIVE"} for _ in range(11)]
    assert validator.check_blast_radius(
        cfg, proposals, active_managed_count=40, total_mutations=11,
    ) == "CIRCUIT_BREAKER_TRIPPED"


@pytest.mark.perf
def test_p4_2_numpy_cluster_scale_is_bounded(make_cfg):
    from mem0_adapter.dream import collector

    pytest.importorskip("numpy")
    import numpy as np

    rng = np.random.default_rng(7)
    vectors = {
        f"m{index}": rng.normal(size=384).tolist() for index in range(3000)
    }
    snapshot = _snapshot(vectors)
    cfg = make_cfg(config_json={"dream": {"max_clusters_per_run": 25}})
    started = time.monotonic()
    collector._cluster(snapshot, cfg)
    assert time.monotonic() - started < 5.0
