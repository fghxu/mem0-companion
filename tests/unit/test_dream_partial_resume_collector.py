"""Offline TDD coverage for Dream partial-resume collector behavior."""
from __future__ import annotations

import json
from pathlib import Path

from conftest import FakeQdrantRest, seed_session_row


def _insert_run(led, run_id, status, *, started_at="2026-01-01", completed_at=None):
    led.con.execute(
        "INSERT INTO dream_runs(run_id,user_id,trigger,mode,pipeline_version,prompt_version,status,"
        "data_dir,started_at,heartbeat_at,completed_at) VALUES(?,?,'cli','apply','3.2.0','2',?,?,?,?,?)",
        (run_id, led.user_id, status, "data", started_at, started_at, completed_at),
    )


def _insert_rejected_verification(led, run_id, memory_id, *, proposal_id,
                                  reject_rule=5, stage="2B", created_at="2026-01-01"):
    proposal = {
        "proposal_id": proposal_id,
        "stage": stage,
        "action_type": "VERIFY",
        "target_memory_id": memory_id,
    }
    led.con.execute(
        "INSERT INTO dream_proposals(proposal_id,user_id,run_id,stage,action_type,status,"
        "reject_rule,reject_reason,cluster_key,source_memory_ids_json,target_memory_id,"
        "proposal_json,created_at) VALUES(?,?,?,?,'VERIFY','REJECTED',?,'quote-not-in-slice',"
        "'','[]',?,?,?)",
        (proposal_id, led.user_id, run_id, stage, reject_rule,
         memory_id, json.dumps(proposal), created_at),
    )


def _insert_memo(led, run_id, key, statement, memo_index=0):
    led.con.execute(
        "INSERT INTO dream_cluster_memos(user_id,cluster_key,memo_index,memo_id,run_id,kind,"
        "theme,statement,project_id,supporting_ids_json,confidence,created_at) "
        "VALUES(?,?,?,?,?,'pattern','theme',? ,NULL,'[\"a\",\"b\"]',0.8,'now')",
        (led.user_id, key, memo_index, f"memo-{run_id}-{memo_index}", run_id, statement),
    )


def test_resume_versions_and_stable_cache_key_material(make_cfg):
    from mem0_adapter.dream import DREAM_PIPELINE_VERSION, collector, prompts

    assert DREAM_PIPELINE_VERSION == "3.2.0"
    assert collector.CLUSTER_CACHE_KEY_VERSION == "3"
    assert prompts.PROMPT_VERSION == "2"
    cfg = make_cfg()
    base = {
        "memory_id": "a", "hash": "h", "dream_state": "active", "origin": "capture",
        "verbatim": False, "project_id": "p", "session_id": "s",
        "categories": ["workflows"], "tags": ["one"], "encounter_count": 1,
        "epistemic_status": "transcript_verified",
    }

    def key(member):
        return collector.cluster_key(
            cfg, pipeline_version="3.2.0", prompt_version="2",
            fast_model="f", smart_model="s", members=[member],
        )

    original = key(base)
    for field, value in (
        ("memory_id", "b"), ("hash", "other"), ("dream_state", "archived"),
        ("origin", "dream"), ("verbatim", True), ("project_id", "other"),
        ("session_id", "other"),
    ):
        assert key({**base, field: value}) != original, field
    for field, value in (
        ("categories", ["results"]), ("tags", ["two"]),
        ("encounter_count", 2), ("epistemic_status", "unverifiable"),
    ):
        assert key({**base, field: value}) == original, field


def test_partial_run_memos_are_not_loaded_but_completed_run_memos_are(make_cfg, monkeypatch):
    from mem0_adapter import ledger
    from mem0_adapter.dream import collector

    cfg = make_cfg()
    qdrant = FakeQdrantRest()
    qdrant.add_point("a", {"user_id": cfg.user_id, "data": "fact", "hash": "h"}, [1.0])
    led = ledger.open_ledger(cfg)
    try:
        _insert_run(led, "run-partial", "PARTIAL")
        _insert_run(led, "run-complete", "COMPLETED")
        _insert_memo(led, "run-partial", "k1", "partial memo")
        _insert_memo(led, "run-complete", "k2", "complete memo")
        led.con.commit()

        def fake_cluster(snapshot, cfg, **kwargs):
            snapshot.clusters = [["a", "b"], ["c", "d"]]
            snapshot.cluster_keys = {("a", "b"): "k1", ("c", "d"): "k2"}
            return snapshot.clusters

        monkeypatch.setattr(collector, "_cluster", fake_cluster)
        snapshot = collector.collect(cfg, qdrant=qdrant, led=led, registries=[])
        assert set(snapshot.memo_cache) == {"k2"}
        assert snapshot.memo_cache["k2"][0]["text"] == "complete memo"
        assert snapshot.memo_cache["k2"][0]["fresh"] is False
        assert snapshot.memo_cache["k2"][0]["cached"] is True
    finally:
        led.close()


def test_mixed_run_memo_rows_ignore_partial_rows_and_use_latest_completed(make_cfg, monkeypatch):
    from mem0_adapter import ledger
    from mem0_adapter.dream import collector

    cfg = make_cfg()
    qdrant = FakeQdrantRest()
    qdrant.add_point("a", {"user_id": cfg.user_id, "data": "fact", "hash": "h"}, [1.0])
    led = ledger.open_ledger(cfg)
    try:
        _insert_run(led, "run-complete-1", "COMPLETED")
        _insert_run(led, "run-complete-2", "COMPLETED")
        _insert_run(led, "run-partial", "PARTIAL")
        _insert_memo(led, "run-complete-1", "k1", "older completed memo", memo_index=0)
        _insert_memo(led, "run-complete-2", "k1", "latest completed memo", memo_index=1)
        _insert_memo(led, "run-partial", "k1", "partial memo", memo_index=2)
        led.con.commit()

        def fake_cluster(snapshot, cfg, **kwargs):
            snapshot.clusters = [["a", "b"]]
            snapshot.cluster_keys = {("a", "b"): "k1"}
            return snapshot.clusters

        monkeypatch.setattr(collector, "_cluster", fake_cluster)
        snapshot = collector.collect(cfg, qdrant=qdrant, led=led, registries=[])
        assert [memo["text"] for memo in snapshot.memo_cache["k1"]] == ["latest completed memo"]
    finally:
        led.close()


def test_latest_completed_memo_run_uses_run_timestamps_not_run_id(make_cfg, monkeypatch):
    from mem0_adapter import ledger
    from mem0_adapter.dream import collector

    cfg = make_cfg()
    qdrant = FakeQdrantRest()
    qdrant.add_point("a", {"user_id": cfg.user_id, "data": "fact", "hash": "h"}, [1.0])
    led = ledger.open_ledger(cfg)
    try:
        _insert_run(led, "run-z-older", "COMPLETED",
                    started_at="2026-01-01", completed_at="2026-01-02")
        _insert_run(led, "run-a-newer", "COMPLETED",
                    started_at="2026-02-01", completed_at="2026-02-02")
        _insert_memo(led, "run-z-older", "k1", "older completed memo", memo_index=0)
        _insert_memo(led, "run-a-newer", "k1", "newer completed memo", memo_index=1)
        led.con.commit()

        def fake_cluster(snapshot, cfg, **kwargs):
            snapshot.clusters = [["a", "b"]]
            snapshot.cluster_keys = {("a", "b"): "k1"}
            return snapshot.clusters

        monkeypatch.setattr(collector, "_cluster", fake_cluster)
        snapshot = collector.collect(cfg, qdrant=qdrant, led=led, registries=[])
        assert [memo["text"] for memo in snapshot.memo_cache["k1"]] == ["newer completed memo"]
    finally:
        led.close()


def test_verified_hash_matching_memory_is_not_requeued_by_pinned_watermark(make_cfg):
    from mem0_adapter import ledger
    from mem0_adapter.dream import collector
    from mem0_adapter.provenance import Registry

    cfg = make_cfg(config_json={"dream": {"max_verifications_per_run": 1}})
    qdrant = FakeQdrantRest()
    registry = Registry(Path(cfg.data_dir) / "provenance.db")
    for index, memory_id in enumerate(("m1", "m2", "m3"), 1):
        stamp = f"2026-02-0{index}T00:00:00Z"
        qdrant.add_point(memory_id, {
            "user_id": cfg.user_id, "data": memory_id, "hash": f"h-{memory_id}",
            "updated_at": stamp, "rev": 1,
        }, [1.0, 0.0])
        session_id = f"session-{memory_id}"
        seed_session_row(registry, cfg.machine_id, session_id)
        registry.link_memory(memory_id, cfg.machine_id, session_id, text_hash=f"h-{memory_id}")
        registry.con.execute("UPDATE sessions SET updated_at='2025-01-01' WHERE session_id=?", (session_id,))
        registry.con.execute(
            "UPDATE memories SET created_at=?,updated_at=? WHERE memory_id=?", (stamp, stamp, memory_id),
        )
    registry.con.commit()
    led = ledger.open_ledger(cfg)
    try:
        led.upsert_state(
            "m1", kind="atomic", epistemic_status="transcript_verified",
            last_dreamed_hash="h-m1", last_dream_run_id="prior",
        )
        led.con.execute(
            "INSERT INTO dream_checkpoints(user_id,pipeline_version,watermark_at,total_runs) "
            "VALUES(?,?,?,1)", (cfg.user_id, "3.2.0", "2026-01-01T00:00:00Z"),
        )
        led.con.commit()
        snapshot = collector.collect(
            cfg, qdrant=qdrant, led=led, registries=[registry],
            run_started_at="2026-03-01T00:00:00Z",
        )
        assert snapshot.verification_queue == ["m3"]
        assert "m1" not in snapshot.verification_queue
        assert snapshot.deferred_min_at == "2026-02-02T00:00:00Z"
    finally:
        led.close()
        registry.close()


def test_category_only_change_preserves_cluster_cache_and_hash_change_reselects(make_cfg):
    from mem0_adapter import ledger
    from mem0_adapter.dream import collector
    from mem0_adapter.provenance import Registry

    cfg = make_cfg(config_json={"dream": {
        "tight_cosine_threshold": 0.99, "theme_cosine_threshold": 1.0,
        "session_cooldown_seconds": 1,
    }})
    qdrant = FakeQdrantRest()
    registry = Registry(Path(cfg.data_dir) / "provenance.db")
    for memory_id, vector in (("a", [1.0, 0.0]), ("b", [1.0, 0.0])):
        qdrant.add_point(memory_id, {
            "user_id": cfg.user_id, "data": memory_id, "hash": memory_id,
            "categories": ["workflows"], "updated_at": "2026-01-01", "rev": 1,
        }, vector)
        seed_session_row(registry, cfg.machine_id, f"session-{memory_id}")
        registry.link_memory(memory_id, cfg.machine_id, f"session-{memory_id}", text_hash=memory_id)
        registry.con.execute(
            "UPDATE sessions SET updated_at='2025-01-01' WHERE session_id=?",
            (f"session-{memory_id}",),
        )
        registry.con.execute(
            "UPDATE memories SET created_at='2026-01-01',updated_at='2026-01-01' WHERE memory_id=?",
            (memory_id,),
        )
    registry.con.commit()
    led = ledger.open_ledger(cfg)
    try:
        first = collector.collect(
            cfg, qdrant=qdrant, led=led, registries=[registry],
            run_started_at="2026-02-01T00:00:00Z",
        )
        assert len(first.clusters) == 1
        key = first.cluster_keys[tuple(first.clusters[0])]
        led.con.execute(
            "INSERT INTO dream_cluster_cache(user_id,cluster_key,status,member_count,run_id,evaluated_at) "
            "VALUES(?,?, 'CLEAN',2,'prior','old')", (cfg.user_id, key),
        )
        led.con.commit()
        qdrant.points["a"]["categories"] = ["results"]
        cached = collector.collect(
            cfg, qdrant=qdrant, led=led, registries=[registry],
            run_started_at="2026-02-01T00:00:00Z",
        )
        assert cached.cluster_keys[tuple(cached.clean_clusters[0])] == key
        assert cached.cached_cluster_count == 1
        assert cached.clusters == []
        qdrant.points["a"]["hash"] = "changed"
        changed = collector.collect(
            cfg, qdrant=qdrant, led=led, registries=[registry],
            run_started_at="2026-02-01T00:00:00Z",
        )
        assert changed.clusters == [["a", "b"]]
        assert changed.cluster_keys[tuple(changed.clusters[0])] != key
    finally:
        led.close()
        registry.close()


def test_changed_payload_hash_requeues_verified_memory(make_cfg):
    from mem0_adapter import ledger
    from mem0_adapter.dream import collector
    from mem0_adapter.provenance import Registry

    cfg = make_cfg()
    qdrant = FakeQdrantRest()
    qdrant.add_point("m1", {
        "user_id": cfg.user_id, "data": "new", "hash": "h2", "updated_at": "2026-02-01", "rev": 2,
    }, [1.0])
    registry = Registry(Path(cfg.data_dir) / "provenance.db")
    seed_session_row(registry, cfg.machine_id, "s1")
    registry.link_memory("m1", cfg.machine_id, "s1", text_hash="h2")
    registry.con.execute("UPDATE sessions SET updated_at='2025-01-01'")
    registry.con.execute("UPDATE memories SET created_at='2026-02-01',updated_at='2026-02-01'")
    registry.con.commit()
    led = ledger.open_ledger(cfg)
    try:
        led.upsert_state(
            "m1", kind="atomic", epistemic_status="transcript_verified",
            last_dreamed_hash="h1", last_dream_run_id="prior",
        )
        led.con.execute(
            "INSERT INTO dream_checkpoints(user_id,pipeline_version,watermark_at,total_runs) "
            "VALUES(?,?,?,1)", (cfg.user_id, "3.2.0", "2026-01-01T00:00:00Z"),
        )
        led.con.commit()
        snapshot = collector.collect(
            cfg, qdrant=qdrant, led=led, registries=[registry],
            run_started_at="2026-03-01T00:00:00Z",
        )
        assert snapshot.verification_queue == ["m1"]
    finally:
        led.close()
        registry.close()


def test_archived_atomic_memory_is_not_queued_for_verification(make_cfg):
    from mem0_adapter import ledger
    from mem0_adapter.dream import collector
    from mem0_adapter.provenance import Registry

    cfg = make_cfg(config_json={"dream": {"max_verifications_per_run": 1}})
    qdrant = FakeQdrantRest()
    registry = Registry(Path(cfg.data_dir) / "provenance.db")
    for memory_id, archived, stamp in (
        ("archived-newest", True, "2026-03-01T00:00:00Z"),
        ("active-older", False, "2026-02-01T00:00:00Z"),
    ):
        qdrant.add_point(memory_id, {
            "user_id": cfg.user_id, "data": memory_id, "hash": f"h-{memory_id}",
            "archived": archived, "updated_at": stamp, "rev": 1,
        }, [1.0, 0.0])
        session_id = f"session-{memory_id}"
        seed_session_row(registry, cfg.machine_id, session_id)
        registry.link_memory(memory_id, cfg.machine_id, session_id, text_hash=f"h-{memory_id}")
        registry.con.execute(
            "UPDATE sessions SET updated_at='2026-03-01T00:00:00Z' WHERE session_id=?",
            (session_id,),
        )
        registry.con.execute(
            "UPDATE memories SET created_at=?,updated_at=? WHERE memory_id=?",
            (stamp, stamp, memory_id),
        )
    registry.con.commit()
    led = ledger.open_ledger(cfg)
    try:
        led.con.execute(
            "INSERT INTO dream_checkpoints(user_id,pipeline_version,watermark_at,total_runs) "
            "VALUES(?,?,?,1)", (cfg.user_id, "3.2.0", "2026-01-01T00:00:00Z"),
        )
        led.con.commit()
        snapshot = collector.collect(
            cfg, qdrant=qdrant, led=led, registries=[registry],
            run_started_at="2026-04-01T00:00:00Z",
        )
        assert snapshot.verification_queue == ["active-older"]
        assert "archived-newest" not in snapshot.verification_queue
    finally:
        led.close()
        registry.close()


def _seed_unverified_memory(cfg, *, data="A sufficiently long technical fact about port 6333."):
    from mem0_adapter.provenance import Registry

    qdrant = FakeQdrantRest()
    qdrant.add_point("m1", {
        "user_id": cfg.user_id, "data": data, "hash": "h1",
        "updated_at": "2026-01-01T00:00:00Z", "rev": 1,
    }, [1.0, 0.0])
    registry = Registry(Path(cfg.data_dir) / "provenance.db")
    seed_session_row(registry, cfg.machine_id, "s1")
    registry.link_memory("m1", cfg.machine_id, "s1", text_hash="h1")
    registry.con.execute("UPDATE sessions SET updated_at='2025-01-01' WHERE session_id='s1'")
    registry.con.execute(
        "UPDATE memories SET created_at='2026-01-01',updated_at='2026-01-01' WHERE memory_id='m1'"
    )
    registry.con.commit()
    return qdrant, registry


def test_three_rejected_verification_proposals_skip_until_payload_updated_at_changes(make_cfg):
    from mem0_adapter import ledger
    from mem0_adapter.dream import collector

    cfg = make_cfg()
    qdrant, registry = _seed_unverified_memory(cfg)
    led = ledger.open_ledger(cfg)
    try:
        _insert_run(led, "old-run", "COMPLETED")
        for index, rule in enumerate((5, 3, 5)):
            _insert_rejected_verification(
                led, "old-run", "m1", proposal_id=f"rejected-{index}",
                reject_rule=rule, created_at=f"2026-02-0{index + 1}T00:00:00Z",
            )
        led.con.commit()

        skipped = collector.collect(
            cfg, qdrant=qdrant, led=led, registries=[registry],
            run_started_at="2026-04-01T00:00:00Z",
        )
        assert "m1" not in skipped.verification_queue

        qdrant.points["m1"]["updated_at"] = "2026-03-01T00:00:00Z"
        retried = collector.collect(
            cfg, qdrant=qdrant, led=led, registries=[registry],
            run_started_at="2026-04-01T00:00:00Z",
        )
        assert "m1" in retried.verification_queue
    finally:
        led.close()
        registry.close()


def test_verification_retry_limit_ignores_old_and_out_of_scope_rejections(make_cfg):
    from mem0_adapter import ledger
    from mem0_adapter.dream import collector

    cfg = make_cfg()
    qdrant, registry = _seed_unverified_memory(cfg)
    led = ledger.open_ledger(cfg)
    try:
        _insert_run(led, "old-run", "COMPLETED")
        for index in range(3):
            _insert_rejected_verification(
                led, "old-run", "m1", proposal_id=f"old-{index}",
                created_at=f"2025-12-0{index + 1}T00:00:00Z",
            )
        _insert_rejected_verification(
            led, "old-run", "m1", proposal_id="other-stage",
            stage="2A", created_at="2026-02-01T00:00:00Z",
        )
        _insert_rejected_verification(
            led, "old-run", "m1", proposal_id="other-rule",
            reject_rule=9, created_at="2026-02-02T00:00:00Z",
        )
        led.con.commit()
        snapshot = collector.collect(
            cfg, qdrant=qdrant, led=led, registries=[registry],
            run_started_at="2026-04-01T00:00:00Z",
        )
        assert "m1" in snapshot.verification_queue

        for index, rule in enumerate((5, 3)):
            _insert_rejected_verification(
                led, "old-run", "m1", proposal_id=f"fresh-{index}",
                reject_rule=rule, created_at=f"2026-02-1{index + 1}T00:00:00Z",
            )
        _insert_rejected_verification(
            led, "old-run", "m1", proposal_id="fresh-2",
            created_at="2026-02-13T00:00:00Z",
        )
        led.con.commit()
        exhausted = collector.collect(
            cfg, qdrant=qdrant, led=led, registries=[registry],
            run_started_at="2026-04-01T00:00:00Z",
        )
        assert "m1" not in exhausted.verification_queue
    finally:
        led.close()
        registry.close()
