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


def test_p4_2_cluster_equivalence_at_planted_boundaries(make_cfg, monkeypatch):
    from mem0_adapter.dream import collector

    pytest.importorskip("numpy")
    import numpy as np

    rng = np.random.default_rng(19)
    vectors = {
        f"random-{index}": rng.normal(size=16).tolist()
        for index in range(296)
    }
    vectors.update({
        "near-a": [1.0, 0.0] + [0.0] * 14,
        "near-b": [0.999, (1 - 0.999**2) ** 0.5] + [0.0] * 14,
        "tight-a": [1.0, 0.0] + [0.0] * 14,
        "tight-b": [0.88, (1 - 0.88**2) ** 0.5] + [0.0] * 14,
        "theme-a": [0.0, 1.0] + [0.0] * 14,
        "theme-b": [0.80, (1 - 0.80**2) ** 0.5] + [0.0] * 14,
    })
    snapshot = _snapshot(vectors)
    cfg = make_cfg(config_json={"dream": {"max_clusters_per_run": 100}})
    with_numpy = collector._cluster(snapshot, cfg)

    real_import = builtins.__import__

    def without_numpy(name, *args, **kwargs):
        if name == "numpy" or name.startswith("numpy."):
            raise ImportError("numpy disabled")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", without_numpy)
    assert collector._cluster(snapshot, cfg) == with_numpy


def test_p4_2_collect_stores_float32_vectors_without_eager_numpy(make_cfg, monkeypatch):
    from mem0_adapter.dream import collector

    pytest.importorskip("numpy")
    import numpy as np

    qdrant = FakeQdrantRest()
    qdrant.add_point("m1", {
        "user_id": "test-user", "data": "fact", "hash": "h", "updated_at": "u",
    }, vector=[0.1, 0.2])
    snapshot = collector.collect(make_cfg(), qdrant=qdrant)
    assert isinstance(snapshot.vectors["m1"], np.ndarray)
    assert snapshot.vectors["m1"].dtype == np.float32


def test_p4_2_collect_defers_numpy_until_clustering(make_cfg, monkeypatch):
    from mem0_adapter.dream import collector

    pytest.importorskip("numpy")
    qdrant = FakeQdrantRest()
    qdrant.add_point("m1", {
        "user_id": "test-user", "data": "fact", "hash": "h", "updated_at": "u",
    }, vector=[0.1, 0.2])
    real_import = builtins.__import__
    imports = []

    def recording_import(name, *args, **kwargs):
        if name == "numpy" or name.startswith("numpy."):
            imports.append(name)
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", recording_import)
    original_cluster = collector._cluster
    monkeypatch.setattr(collector, "_cluster", lambda *args, **kwargs: [])
    cfg = make_cfg()
    snapshot = collector.collect(cfg, qdrant=qdrant)
    assert imports == []
    assert snapshot.vectors["m1"] == [0.1, 0.2]
    monkeypatch.setattr(collector, "_cluster", original_cluster)
    collector._cluster(snapshot, cfg)
    assert imports
    assert snapshot.vectors["m1"].dtype == __import__("numpy").float32


def test_p4_2_runtime_cosine_uses_exact_vectors(make_cfg):
    from datetime import datetime, timezone
    from mem0_adapter.dream import collector, runtime

    theta = __import__("math").acos(0.95)
    exact = [__import__("math").cos(theta), __import__("math").sin(theta)]
    snapshot = collector.Snapshot(
        points={
            "a": {"id": "a", "classification": "atomic", "payload": {
                "user_id": "test-user", "data": "a sufficiently long technical memory fact",
                "hash": "a", "created_at": "2025-01-01",
            }},
            "b": {"id": "b", "classification": "atomic", "payload": {
                "user_id": "test-user", "data": "a sufficiently long technical memory fact",
                "hash": "b", "created_at": "2025-01-02",
            }},
        },
        vectors={"a": [1.0, 0.0], "b": __import__("numpy").asarray(exact, dtype="float32")},
        exact_vectors={"a": [1.0, 0.0], "b": exact},
        clusters=[["a", "b"]],
        provenance={"a": {"created_at": "2025-01-01"}, "b": {"created_at": "2025-01-02"}},
    )
    runner = runtime._Runner(
        make_cfg(), snapshot, "run-exact", no_llm=True, stages={"2A"},
        started=time.monotonic(), llm_factory=None, memory_factory=None, log=None,
    )
    runtime._duplicates(runner)
    assert [item["action_type"] for item in runner.proposals] == ["DEDUPE"]


def test_p4_2_exact_threshold_pairs_match_float64(make_cfg):
    from mem0_adapter.dream import collector

    pytest.importorskip("numpy")
    vectors = {
        "a": [1.0, 0.0],
        "tight": [0.88, (1 - 0.88**2) ** 0.5],
        "theme": [0.80, (1 - 0.80**2) ** 0.5],
    }
    for threshold in (0.88, 0.80):
        expected = [
            (i, j) for i, left in enumerate(vectors)
            for j, right in enumerate(list(vectors)[i + 1:], i + 1)
            if collector._cosine(vectors[left], vectors[right]) >= threshold
        ]
        assert list(collector._edges(vectors, list(vectors), threshold)) == expected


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


def test_deferred_cluster_does_not_touch_encounter_index(make_cfg):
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
    snapshot.verification_queue = ["a", "b", "c", "d"]
    cfg = make_cfg(config_json={"dream": {"max_clusters_per_run": 1}})
    assert collector._cluster(snapshot, cfg) == [["a", "b"]]
    assert snapshot.deferred_clusters == [["c", "d"]]
    assert snapshot.deferred_min_at is None
    assert snapshot.verification_queue == ["a", "b", "c", "d"]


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
        "user_id": "test-user",
        "data": "The service configuration is stored in a durable technical fact with operational details.",
        "hash": memory_id,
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


def test_p4_3_repeated_plan_and_quantized_progression(make_cfg, monkeypatch):
    from datetime import datetime, timedelta, timezone
    from mem0_adapter.dream import runtime

    current = datetime(2026, 1, 1, tzinfo=timezone.utc)
    monkeypatch.setattr(runtime, "datetime", type("DateTime", (datetime,), {
        "now": classmethod(lambda cls, tz=None: current),
    }))
    runner = _decay_runner(make_cfg, {"old": _old_point("old")})
    runtime._decay(runner)
    first = runner.proposals[0]["fields"]["decay_factor"]
    assert first == 0.55

    repeated = _decay_runner(make_cfg, {"old": _old_point("old")})
    runtime._decay(repeated)
    assert repeated.proposals[0]["fields"]["decay_factor"] == first

    applied = _decay_runner(make_cfg, {
        "old": _old_point("old", decay_factor=first),
    })
    runtime._decay(applied)
    assert applied.proposals == []

    current += timedelta(days=120)
    advanced = _decay_runner(make_cfg, {
        "old": _old_point("old", decay_factor=first),
    })
    runtime._decay(advanced)
    assert advanced.proposals[0]["fields"]["decay_factor"] == 0.50


def test_p4_3_full_plan_keeps_duplicates_within_decay_cap(make_cfg, monkeypatch):
    from datetime import datetime, timezone
    from mem0_adapter import ledger
    from mem0_adapter.dream import collector, committer, quiescence, resources, runtime, runctl

    monkeypatch.setattr(resources, "apply_process_limits", lambda _: None)
    monkeypatch.setattr(resources, "check", lambda _: None)
    monkeypatch.setattr(quiescence, "check", lambda *args: None)
    monkeypatch.setattr(committer, "reconcile_runs", lambda *args, **kwargs: {"status": "OK"})
    monkeypatch.setattr(runtime, "datetime", type("DateTime", (datetime,), {
        "now": classmethod(lambda cls, tz=None: datetime(2026, 1, 1, tzinfo=timezone.utc)),
    }))
    points = {
        f"old-{index}": _old_point(f"old-{index}")
        for index in range(500)
    }
    for index in range(3):
        for suffix in ("a", "b"):
            memory_id = f"duplicate-{index}-{suffix}"
            point = _old_point(memory_id)
            point["payload"].update({
                "data": "The service configuration is stored in a durable technical fact with operational details.",
                "hash": "same-hash",
            })
            points[memory_id] = point
    snapshot = collector.Snapshot(points=points)
    from mem0_adapter import payload_ops
    snapshot.tokens = {
        memory_id: payload_ops.token(point["payload"])
        for memory_id, point in points.items()
    }
    snapshot.clusters = [[f"duplicate-{index}-a", f"duplicate-{index}-b"] for index in range(3)]
    snapshot.vectors = {
        memory_id: [1.0, 0.0] for memory_id in points
    }
    for memory_id in points:
        snapshot.provenance[memory_id] = {
            "session_id": f"session-{memory_id}", "created_at": "2025-01-01", "updated_at": "2025-01-01",
        }

    class Collector:
        @staticmethod
        def collect(*args, **kwargs):
            return snapshot

    cfg = make_cfg(config_json={"dream": {
        "enabled": True, "mode": "plan", "max_decay_mutations_per_run": 500,
    }})
    qdrant = FakeQdrantRest()
    for memory_id, point in points.items():
        qdrant.add_point(memory_id, point["payload"])
    result = runctl.run(
        cfg, force=True, mode="plan", no_llm=True, qdrant=qdrant, collector=Collector,
    )
    assert result["status"] == "PLANNED", result
    decay = [item for item in result["proposals"] if item["stage"] == "8"]
    duplicates = [item for item in result["proposals"] if item["action_type"] == "DEDUPE"]
    assert len(decay) <= 500
    assert len(duplicates) == 3, [(item["target_memory_id"], item["action_type"], item.get("validation")) for item in result["proposals"] if item["action_type"] != "LEDGER_ONLY" or item.get("validation", {}).get("original_status")]
    assert all(item["validation"]["status"] == "VALIDATED" for item in duplicates)
    led = ledger.open_ledger(cfg)
    try:
        assert led.con.execute("SELECT COUNT(*) FROM dream_proposals").fetchone()[0] == len(result["proposals"])
    finally:
        led.close()


def test_p4_3_score_only_mutations_use_separate_cap(make_cfg):
    from mem0_adapter.dream import validator

    cfg = make_cfg(config_json={"dream": {
        "max_mutations_per_run": 50, "max_decay_mutations_per_run": 2,
    }})
    proposals = [
        {"action_type": "LEDGER_ONLY", "fields": {"decay_factor": 0.75},
         "operations": [{"op_type": "QDRANT_PATCH", "fields": {"decay_factor": 0.75}}]}
        for _ in range(3)
    ]
    assert validator.check_blast_radius(
        cfg, proposals, active_managed_count=100, total_mutations=3,
    ) == "CIRCUIT_BREAKER_TRIPPED"
    cfg.dream["max_decay_mutations_per_run"] = 3
    assert validator.check_blast_radius(
        cfg, proposals, active_managed_count=100, total_mutations=3,
    ) is None


def test_p4_3_mixed_decay_and_archive_fields_stay_destructive(make_cfg):
    from mem0_adapter.dream import validator

    cfg = make_cfg(config_json={"dream": {
        "max_mutations_per_run": 1, "max_decay_mutations_per_run": 500,
    }})
    proposal = {
        "action_type": "ARCHIVE",
        "fields": {"decay_factor": 0.5, "archived": True},
        "operations": [{"op_type": "QDRANT_PATCH", "fields": {"decay_factor": 0.5}}],
    }
    assert validator.check_blast_radius(
        cfg, [proposal], active_managed_count=100, total_mutations=2,
    ) == "CIRCUIT_BREAKER_TRIPPED"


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
