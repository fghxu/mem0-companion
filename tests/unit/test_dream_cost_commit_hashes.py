"""Focused tests for Dream commit hash, run-id, and checkpoint metadata."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

from conftest import FakeMemory, FakeQdrantRest, seed_session_row

ROOT = Path(__file__).resolve().parents[2]
for _p in (ROOT / "adapter", ROOT / "adapter" / "core"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))


RUN_ID = "run-cost-hashes"
STARTED_AT = "2026-02-01T00:00:00Z"


def _cfg(make_cfg):
    return make_cfg(config_json={"dream": {"enabled": True, "mode": "apply"}})


def _run(cfg, run_id=RUN_ID):
    from mem0_adapter import ledger
    from mem0_adapter.dream import DREAM_PIPELINE_VERSION

    led = ledger.open_ledger(cfg)
    led.con.execute(
        "INSERT INTO dream_runs(run_id,user_id,trigger,mode,pipeline_version,prompt_version,status,data_dir,started_at,heartbeat_at) "
        "VALUES(?,?,'cli','apply',?,'1','COMMITTING',?,?,?)",
        (
            run_id,
            cfg.user_id,
            DREAM_PIPELINE_VERSION,
            str(cfg.data_dir),
            STARTED_AT,
            STARTED_AT,
        ),
    )
    led.con.commit()
    return led


def _point(cfg, memory_id="m1", hash_value="h1"):
    return {
        "user_id": cfg.user_id,
        "data": "fact",
        "hash": hash_value,
        "updated_at": "2026-01-01T00:00:00Z",
        "rev": 1,
    }


def _patch_operation(cfg, qdrant, op_type="QDRANT_PATCH", *, proposal_id="p1", stage="2B"):
    from mem0_adapter import payload_ops

    return {
        "run_id": RUN_ID,
        "proposal_id": proposal_id,
        "stage": stage,
        "op_type": op_type,
        "target_memory_id": "m1",
        "fields": {"epistemic_status": "transcript_verified"},
        "expected_token": payload_ops.token(qdrant.points["m1"]),
        "parents": [],
    }


def _insert_operation(cfg, *, target="artifact", hash_value="h-new"):
    return {
        "run_id": RUN_ID,
        "proposal_id": "insert-1",
        "stage": "5",
        "op_type": "QDRANT_INSERT",
        "target_memory_id": target,
        "vector": [0.1],
        "insert_payload": {
            "user_id": cfg.user_id,
            "origin": "dream",
            "data": "artifact",
            "hash": hash_value,
        },
        "expected_token": {},
        "parents": [],
    }


def _checkpoint(led):
    return led.con.execute(
        "SELECT pipeline_version,last_run_id FROM dream_checkpoints WHERE user_id=?",
        (led.user_id,),
    ).fetchone()


def test_state_values_hash_and_run_id_precedence_and_preservation():
    from mem0_adapter.dream import commit_core

    image = {
        "kind": "atomic",
        "last_dreamed_hash": "old-hash",
        "last_dream_run_id": "old-run",
    }
    values = commit_core._state_values(
        image, "m1", {}, target_hash="target-hash", run_id="new-run"
    )
    assert values["last_dreamed_hash"] == "target-hash"
    assert values["last_dream_run_id"] == "new-run"

    values = commit_core._state_values(
        image,
        "m1",
        {"hash": "payload-hash", "last_dream_run_id": "payload-run"},
        target_hash="target-hash",
        run_id="new-run",
    )
    assert values["last_dreamed_hash"] == "payload-hash"
    assert values["last_dream_run_id"] == "new-run"

    values = commit_core._state_values(image, "m1", {})
    assert values["last_dreamed_hash"] == "old-hash"
    assert values["last_dream_run_id"] == "old-run"

    values = commit_core._state_values(
        image, "m1", {"hash": None}, target_hash="target-hash"
    )
    assert values["last_dreamed_hash"] == "target-hash"
    assert values["last_dream_run_id"] == "old-run"

    values = commit_core._state_values(image, "m1", {}, run_id="")
    assert values["last_dream_run_id"] == ""


@pytest.mark.parametrize("op_type", ["QDRANT_PATCH", "LEDGER_ONLY"])
def test_prepare_one_retains_target_hash_and_run_id(make_cfg, op_type):
    from mem0_adapter.dream import commit_core

    cfg = _cfg(make_cfg)
    qdrant = FakeQdrantRest()
    qdrant.add_point("m1", _point(cfg))
    led = _run(cfg)
    try:
        prepared = commit_core._prepare_one(
            cfg,
            led,
            _patch_operation(cfg, qdrant, op_type),
            qdrant,
            RUN_ID,
        )
        assert prepared["_target_hash"] == "h1"
        assert prepared["run_id"] == RUN_ID
        state = prepared["ledger_after"]["memory_state"]
        assert state["last_dreamed_hash"] == "h1"
        assert state["last_dream_run_id"] == RUN_ID
        assert any(call["ids"] == ["m1"] for call in qdrant.retrieve_calls)
    finally:
        led.close()


@pytest.mark.parametrize("op_type", ["QDRANT_PATCH", "LEDGER_ONLY"])
def test_prepare_one_empty_fields_still_persists_hash_and_run_id(make_cfg, op_type):
    from mem0_adapter.dream import commit_core

    cfg = _cfg(make_cfg)
    qdrant = FakeQdrantRest()
    qdrant.add_point("m1", _point(cfg))
    led = _run(cfg)
    try:
        operation = _patch_operation(cfg, qdrant, op_type)
        operation["fields"] = {}
        operation["ledger_after"] = {"memory_state": {"confidence": 0.8}}
        prepared = commit_core._prepare_one(cfg, led, operation, qdrant, RUN_ID)
        state = prepared["ledger_after"]["memory_state"]
        assert state["last_dreamed_hash"] == "h1"
        assert state["last_dream_run_id"] == RUN_ID
        assert state["confidence"] == 0.8
    finally:
        led.close()


@pytest.mark.parametrize("op_type", ["QDRANT_PATCH", "LEDGER_ONLY"])
def test_prepare_one_empty_noop_does_not_create_state(make_cfg, op_type):
    from mem0_adapter.dream import commit_core

    cfg = _cfg(make_cfg)
    qdrant = FakeQdrantRest()
    qdrant.add_point("m1", _point(cfg))
    led = _run(cfg)
    try:
        operation = _patch_operation(cfg, qdrant, op_type)
        operation["fields"] = {}
        operation.pop("ledger_after", None)
        prepared = commit_core._prepare_one(cfg, led, operation, qdrant, RUN_ID)
        assert "memory_state" not in prepared.get("ledger_after", {})
    finally:
        led.close()


def test_prepare_one_insert_uses_insert_hash_and_run_id(make_cfg):
    from mem0_adapter.dream import commit_core

    cfg = _cfg(make_cfg)
    qdrant = FakeQdrantRest()
    led = _run(cfg)
    try:
        prepared = commit_core._prepare_one(
            cfg, led, _insert_operation(cfg), qdrant, RUN_ID
        )
        assert prepared["_target_hash"] == "h-new"
        state = prepared["ledger_after"]["memory_state"]
        assert state["last_dreamed_hash"] == "h-new"
        assert state["last_dream_run_id"] == RUN_ID
    finally:
        led.close()


def test_prepare_one_uses_prepared_run_id(make_cfg):
    from mem0_adapter.dream import commit_core

    cfg = _cfg(make_cfg)
    qdrant = FakeQdrantRest()
    qdrant.add_point("m1", _point(cfg))
    led = _run(cfg)
    try:
        operation = _patch_operation(cfg, qdrant)
        operation["run_id"] = "stale-run"
        prepared = commit_core._prepare_one(cfg, led, operation, qdrant, RUN_ID)
        assert prepared["run_id"] == RUN_ID
        assert prepared["ledger_after"]["memory_state"]["last_dream_run_id"] == RUN_ID
    finally:
        led.close()


def test_ledger_only_retrieval_failure_is_best_effort(make_cfg, monkeypatch):
    from mem0_adapter.dream import commit_core

    cfg = _cfg(make_cfg)
    qdrant = FakeQdrantRest()
    qdrant.add_point("m1", _point(cfg))
    led = _run(cfg)
    led.upsert_state(
        "m1", last_dreamed_hash="old-hash", last_dream_run_id="old-run"
    )
    try:
        operation = _patch_operation(cfg, qdrant, "LEDGER_ONLY")

        def unavailable(*args, **kwargs):
            raise RuntimeError("unavailable")

        monkeypatch.setattr(qdrant, "retrieve", unavailable)
        prepared = commit_core._prepare_one(cfg, led, operation, qdrant, RUN_ID)
        assert prepared["_target_hash"] is None
        state = prepared["ledger_after"]["memory_state"]
        assert state["last_dreamed_hash"] == "old-hash"
        assert state["last_dream_run_id"] == RUN_ID
    finally:
        led.close()


def test_merged_patch_keeps_first_target_hash_and_run_id(make_cfg):
    from mem0_adapter.dream import commit_core

    cfg = _cfg(make_cfg)
    qdrant = FakeQdrantRest()
    qdrant.add_point("m1", _point(cfg))
    led = _run(cfg)
    try:
        operations = [
            _patch_operation(cfg, qdrant, proposal_id="p1", stage="2B"),
            _patch_operation(cfg, qdrant, proposal_id="p2", stage="7A"),
        ]
        operations[1]["fields"] = {"categories": ["results"]}
        prepared = commit_core._prepare(cfg, led, operations, qdrant)
        prepared[1]["_target_hash"] = "later-hash"
        prepared[1]["run_id"] = "later-run"
        prepared[1]["ledger_after"]["memory_state"]["last_dreamed_hash"] = "later-hash"
        prepared[1]["ledger_after"]["memory_state"]["last_dream_run_id"] = "later-run"

        merged = commit_core._merged_patch(prepared)
        state = merged["ledger_after"]["memory_state"]
        assert merged["_target_hash"] == "h1"
        assert state["last_dreamed_hash"] == "h1"
        assert state["last_dream_run_id"] == RUN_ID
    finally:
        led.close()


@pytest.mark.parametrize("op_type", ["QDRANT_PATCH", "LEDGER_ONLY"])
def test_applied_patch_and_ledger_only_persist_hash_run_and_checkpoint(make_cfg, op_type):
    from mem0_adapter.dream import DREAM_PIPELINE_VERSION, committer

    cfg = _cfg(make_cfg)
    qdrant = FakeQdrantRest()
    qdrant.add_point("m1", _point(cfg))
    led = _run(cfg)
    try:
        result = committer.commit_operations(
            cfg,
            led,
            [_patch_operation(cfg, qdrant, op_type)],
            qdrant=qdrant,
            run_started_at=STARTED_AT,
        )
        assert result["status"] == "COMPLETED", result
        state = led.get_state("m1")
        assert state["last_dreamed_hash"] == "h1"
        assert state["last_dream_run_id"] == RUN_ID
        assert _checkpoint(led) == (DREAM_PIPELINE_VERSION, RUN_ID)
    finally:
        led.close()


def test_applied_insert_persists_hash_run_and_checkpoint(make_cfg):
    from mem0_adapter.dream import DREAM_PIPELINE_VERSION, committer

    cfg = _cfg(make_cfg)
    qdrant = FakeQdrantRest()
    led = _run(cfg)
    try:
        result = committer.commit_operations(
            cfg,
            led,
            [_insert_operation(cfg)],
            qdrant=qdrant,
            run_started_at=STARTED_AT,
            memory_factory=lambda: FakeMemory(qdrant),
        )
        assert result["status"] == "COMPLETED", result
        state = led.get_state("artifact")
        assert state["last_dreamed_hash"] == "h-new"
        assert state["last_dream_run_id"] == RUN_ID
        assert _checkpoint(led) == (DREAM_PIPELINE_VERSION, RUN_ID)
    finally:
        led.close()


def test_legacy_commit_checkpoint_uses_pipeline_version(make_cfg):
    from mem0_adapter.dream import DREAM_PIPELINE_VERSION, commit_core

    cfg = _cfg(make_cfg)
    qdrant = FakeQdrantRest()
    qdrant.add_point("m1", _point(cfg))
    led = _run(cfg)
    try:
        result = commit_core._commit_legacy(
            cfg,
            led,
            [_patch_operation(cfg, qdrant, "LEDGER_ONLY")],
            qdrant=qdrant,
            run_started_at=STARTED_AT,
        )
        assert result["status"] == "COMPLETED", result
        assert _checkpoint(led) == (DREAM_PIPELINE_VERSION, RUN_ID)
    finally:
        led.close()


def test_committed_hash_controls_verification_queue(make_cfg):
    from mem0_adapter.dream import collector, committer
    from mem0_adapter.provenance import Registry

    cfg = _cfg(make_cfg)
    qdrant = FakeQdrantRest()
    qdrant.add_point("m1", _point(cfg))
    registry = Registry(Path(cfg.data_dir) / "provenance.db")
    seed_session_row(registry, cfg.machine_id, "old-session")
    registry.link_memory("m1", cfg.machine_id, "old-session", text_hash="h1")
    registry.con.execute(
        "UPDATE sessions SET updated_at='2026-01-01T00:00:00Z'"
    )
    registry.con.execute(
        "UPDATE memories SET created_at='2026-01-01T00:00:00Z',updated_at='2026-01-01T00:00:00Z'"
    )
    registry.con.commit()
    led = _run(cfg)
    try:
        result = committer.commit_operations(
            cfg,
            led,
            [_patch_operation(cfg, qdrant)],
            qdrant=qdrant,
            run_started_at=STARTED_AT,
        )
        assert result["status"] == "COMPLETED", result
        unchanged = collector.collect(
            cfg,
            qdrant=qdrant,
            led=led,
            registries=[registry],
            run_started_at="2026-03-01T00:00:00Z",
            with_vector=False,
        )
        assert "m1" not in unchanged.verification_queue

        qdrant.points["m1"]["hash"] = "h2"
        changed = collector.collect(
            cfg,
            qdrant=qdrant,
            led=led,
            registries=[registry],
            run_started_at="2026-03-01T00:00:00Z",
            with_vector=False,
        )
        assert "m1" in changed.verification_queue
    finally:
        led.close()
        registry.close()


def test_dream_state_and_encounter_updates_do_not_self_seed_verification(make_cfg):
    from mem0_adapter import ledger
    from mem0_adapter.dream import collector
    from mem0_adapter.provenance import Registry

    cfg = _cfg(make_cfg)
    qdrant = FakeQdrantRest()
    qdrant.add_point("m1", _point(cfg, "m1", "h1"), [1.0, 0.0])
    registry = Registry(Path(cfg.data_dir) / "provenance.db")
    seed_session_row(registry, cfg.machine_id, "s1")
    registry.link_memory("m1", cfg.machine_id, "s1", event_range=(0, 0), text_hash="h1")
    registry.con.execute(
        "UPDATE memories SET created_at='2026-01-01T00:00:00Z',updated_at='2026-01-01T00:00:00Z' "
        "WHERE memory_id='m1'"
    )
    registry.con.execute(
        "UPDATE sessions SET updated_at='2026-04-04T00:00:00Z' WHERE session_id='s1'"
    )
    registry.con.commit()
    led = _run(cfg)
    try:
        led.upsert_state(
            "m1", kind="atomic", epistemic_status="transcript_verified",
            last_dreamed_hash="h1", last_dream_run_id=RUN_ID,
        )
        led.con.execute(
            "UPDATE memory_state SET updated_at='2026-04-02T00:00:00Z' "
            "WHERE user_id=? AND memory_id='m1'",
            (cfg.user_id,),
        )
        led.add_encounter(
            "m1", cfg.machine_id, "s1", seen_at="2026-04-03T00:00:00Z",
            source="recall_verified",
        )
        led.con.execute(
            "INSERT INTO dream_checkpoints(user_id,pipeline_version,last_run_id,watermark_at,"
            "last_completed_at,total_runs) VALUES(?,?,?,?,?,1) "
            "ON CONFLICT(user_id) DO UPDATE SET watermark_at=excluded.watermark_at",
            (cfg.user_id, "3.2.0", RUN_ID, "2026-02-01T00:00:00Z", "2026-02-01T00:00:00Z"),
        )
        led.con.commit()
        snapshot = collector.collect(
            cfg, qdrant=qdrant, led=led, registries=[registry],
            run_started_at="2026-04-05T00:00:00Z", with_vector=False,
        )
        assert "m1" not in snapshot.verification_queue
        assert snapshot.deferred_min_at is None

        qdrant.add_point("m2", _point(cfg, "m2", "h2"), [1.0, 0.0])
        registry.link_memory("m2", cfg.machine_id, "s1", event_range=(0, 0), text_hash="h2")
        registry.con.execute(
            "UPDATE memories SET created_at='2026-01-01T00:00:00Z',updated_at='2026-01-01T00:00:00Z' "
            "WHERE memory_id='m2'"
        )
        registry.con.commit()
        changed = collector.collect(
            cfg, qdrant=qdrant, led=led, registries=[registry],
            run_started_at="2026-04-05T00:00:00Z", with_vector=False,
        )
        assert "m2" in changed.verification_queue
        assert "m1" not in changed.verification_queue
    finally:
        led.close()
        registry.close()
