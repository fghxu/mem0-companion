"""TC-DRM-44..46 and TC-DRM-54..55 for Dream commit and recovery."""
from __future__ import annotations

import json
import sys
import uuid
from pathlib import Path

import pytest

from conftest import FakeMemory, FakeQdrantRest, md5

ROOT = Path(__file__).resolve().parents[2]
for _p in (ROOT / "adapter", ROOT / "adapter" / "core"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))


def _cfg(make_cfg, **dream):
    return make_cfg(config_json={"dream": {"enabled": True, "mode": "apply", **dream}})


def _run(cfg, run_id="dream-test"):
    from mem0_adapter import ledger

    led = ledger.open_ledger(cfg)
    con = led.con
    con.execute(
        "INSERT INTO dream_runs(run_id,user_id,trigger,mode,pipeline_version,prompt_version,status,data_dir,started_at,heartbeat_at) "
        "VALUES(?,?, 'cli','apply','3.0.0','1','COMMITTING',?,?,?)",
        (run_id, cfg.user_id, str(cfg.data_dir), "2026-12-25T00:00:00Z", "2026-12-25T00:00:00Z"),
    )
    con.commit()
    return led


def test_tc_drm_44_crash_after_insert_recovers_without_duplicate(make_cfg):
    """TC-DRM-44 (DRM-3.5, DRM-8.7): crash recovery finds the deterministic point."""
    from mem0_adapter.dream import committer

    cfg = _cfg(make_cfg)
    proposal_id = "proposal-1"
    point_id = str(uuid.uuid5(committer.DREAM_NAMESPACE, proposal_id))
    q = FakeQdrantRest()
    q.add_point(point_id, {"data": "artifact", "hash": md5("artifact"), "origin": "dream"})
    led = _run(cfg)
    try:
        con = led.con
        con.execute(
            "INSERT INTO dream_journal(user_id,run_id,seq,proposal_id,op_type,target_memory_id,insert_payload_json,status) "
            "VALUES(?,?,1,?,'QDRANT_INSERT',?,?,'PREPARED')",
            (cfg.user_id, "dream-test", proposal_id, point_id,
             json.dumps({"data": "artifact", "hash": md5("artifact")})),
        )
        con.commit()
        result = committer.reconcile_runs(cfg, led, qdrant=q)
        assert result["status"] == "ROLLED_BACK_AFTER_CRASH"
        assert q.points[point_id]["archived"] is True
        assert q.points[point_id]["dream_state"] == "rolled_back"
        assert len([key for key in q.points if key == point_id]) == 1
    finally:
        led.close()


def test_tc_drm_45_live_change_aborts_cas_and_preserves_live_values(make_cfg):
    """TC-DRM-45 (DRM-0.9, DRM-8.5): a live change between stages aborts CAS."""
    from mem0_adapter.dream import committer

    cfg = _cfg(make_cfg)
    q = FakeQdrantRest()
    q.add_point("m1", {"data": "live", "hash": md5("live"), "updated_at": "live", "rev": 2})
    result = committer.guard_proposal(cfg, "m1", {"hash": md5("old"), "updated_at": "old", "rev": 1}, qdrant=q)
    assert result == "ABORTED_CAS"
    assert q.points["m1"]["data"] == "live"


def test_tc_drm_45_deleted_parent_aborts_whole_synthesis(make_cfg):
    """TC-DRM-45: a deleted synthesis parent aborts the whole proposal."""
    from mem0_adapter.dream import committer

    cfg = _cfg(make_cfg)
    q = FakeQdrantRest()
    result = committer.guard_proposal(
        cfg, "artifact", {"hash": "h", "updated_at": "u", "rev": 0}, qdrant=q,
        parents=["deleted-parent"],
    )
    assert result == "ABORTED_CAS"
    assert "artifact" not in q.points


def test_tc_drm_45_coalesces_multiple_fields_into_one_patch(make_cfg):
    """TC-DRM-45: multiple stage changes to one memory become one patch."""
    from mem0_adapter.dream import committer

    operations = committer.coalesce_operations([
        {"proposal_id": "p1", "op_type": "QDRANT_PATCH", "target_memory_id": "m1", "fields": {"epistemic_status": "verified"}},
        {"proposal_id": "p2", "op_type": "QDRANT_PATCH", "target_memory_id": "m1", "fields": {"categories": ["results"]}},
    ])
    assert len(operations) == 1
    assert operations[0]["fields"] == {"epistemic_status": "verified", "categories": ["results"]}


def test_stage_2_substages_keep_their_order_when_coalescing():
    from mem0_adapter.dream import commit_core, committer

    operations = [
        {"proposal_id": "late", "stage": "3", "op_type": "QDRANT_PATCH", "target_memory_id": "m1", "fields": {"epistemic_status": "late"}},
        {"proposal_id": "smart", "stage": "2C", "op_type": "QDRANT_PATCH", "target_memory_id": "m1", "fields": {"epistemic_status": "smart"}},
        {"proposal_id": "fast", "stage": "2B", "op_type": "QDRANT_PATCH", "target_memory_id": "m1", "fields": {"epistemic_status": "fast"}},
        {"proposal_id": "deterministic", "stage": "2A", "op_type": "QDRANT_PATCH", "target_memory_id": "m1", "fields": {"epistemic_status": "deterministic"}},
    ]
    merged = committer.coalesce_operations(operations)
    assert merged[0]["fields"]["epistemic_status"] == "deterministic"
    assert merged[0]["field_conflicts"] == ["epistemic_status", "epistemic_status", "epistemic_status"]
    accepted, rejected = commit_core._coalesce_plan(operations)
    assert [item["proposal_id"] for item in accepted] == ["deterministic"]
    assert [item["proposal_id"] for item in rejected] == ["fast", "smart", "late"]
    assert all(item["validation"]["reject_reason"] == "field-conflict" for item in rejected)


def test_tc_drm_46_rollback_restores_only_after_values_and_reports_conflicts(make_cfg):
    """TC-DRM-46 (DRM-8.7-8.8): rollback preserves later live changes and reports conflicts."""
    from mem0_adapter.dream import rollback

    current = {"text": "dream", "tags": ["live"], "rev": 3}
    result = rollback.invert_fields(
        current, {"text": ["old", "dream"], "tags": ["old-tags", "dream-tags"]}
    )
    assert result["fields"]["text"] == "old"
    assert "tags" not in result["fields"]
    assert result["conflicts"] == ["tags"]


def test_tc_drm_46_prepared_partial_patch_is_inverted_field_by_field(make_cfg):
    """TC-DRM-46: PREPARED rows invert only fields still holding after values."""
    from mem0_adapter.dream import rollback

    current = {"text": "dream", "tags": "old"}
    result = rollback.invert_fields(current, {"text": ["old", "dream"], "tags": ["old", "dream"]})
    assert result["fields"] == {"text": "old"}
    assert "tags" not in result["fields"]
    assert result["conflicts"] == []


def test_tc_drm_54_circuit_breaker_trips_before_commit(make_cfg):
    """TC-DRM-54 (DRM-8.4): archiving over 25 percent of a 40-memory corpus trips the breaker."""
    from mem0_adapter.dream import validator

    proposals = [{"action_type": "ARCHIVE"} for _ in range(11)]
    result = validator.check_blast_radius(
        _cfg(make_cfg), proposals, active_managed_count=40, total_mutations=11
    )
    assert result == "CIRCUIT_BREAKER_TRIPPED"


def test_tc_drm_55_restore_reactivates_and_gc_is_disabled_by_default(make_cfg):
    """TC-DRM-55 (DRM-8.9-8.10): restore reactivates; gc requires explicit opt-in."""
    from mem0_adapter.dream import committer, gc

    cfg = _cfg(make_cfg)
    q = FakeQdrantRest()
    q.add_point("m1", {"data": "x", "hash": md5("x"), "archived": True, "dream_state": "archived"})
    committer.restore_point(cfg, "m1", qdrant=q)
    assert q.points["m1"]["archived"] is False
    assert q.points["m1"]["dream_state"] == "active"
    with pytest.raises(gc.GcDisabled):
        gc.run_gc(cfg, qdrant=q)


def test_tc_drm_55_restore_updates_existing_ledger_row(make_cfg):
    """P4-4 (DRM-8.9): restore updates an existing archived/deduped ledger row."""
    from mem0_adapter import ledger
    from mem0_adapter.dream import committer

    cfg = _cfg(make_cfg)
    q = FakeQdrantRest()
    q.add_point("m1", {
        "data": "x", "hash": md5("x"), "archived": True,
        "dream_state": "deduped", "superseded_by": "m0", "rev": 2,
    })
    led = ledger.open_ledger(cfg)
    try:
        led.upsert_state(
            "m1", kind="atomic", owner_machine_id="machine-1", encounter_count=4,
            archived=1, dream_state="deduped", superseded_by="m0",
        )
        result = committer.restore_point(cfg, "m1", qdrant=q, led=led)
        assert result is None
        assert q.points["m1"]["archived"] is False
        assert q.points["m1"]["dream_state"] == "active"
        assert q.points["m1"]["superseded_by"] is None
        assert q.points["m1"]["rev"] == 3
        state = led.get_state("m1")
        assert state["memory_id"] == "m1"
        assert state["user_id"] == cfg.user_id
        assert state["archived"] == 0
        assert state["dream_state"] == "active"
        assert state["superseded_by"] is None
        assert state["owner_machine_id"] == "machine-1"
        assert state["encounter_count"] == 4
    finally:
        led.close()


def test_tc_drm_55_restore_ledger_failure_reports_qdrant_kept(make_cfg, monkeypatch, capsys):
    """P4-4: a ledger failure is logged and the CLI reports the kept Qdrant change."""
    from mem0_adapter import ledger, payload_ops
    from mem0_adapter.dream import cli

    cfg = _cfg(make_cfg)
    q = FakeQdrantRest()
    q.add_point("m1", {
        "data": "x", "hash": md5("x"), "archived": True,
        "dream_state": "deduped", "superseded_by": "m0",
    })
    led = ledger.open_ledger(cfg)
    led.upsert_state(
        "m1", kind="atomic", archived=1, dream_state="deduped", superseded_by="m0",
    )
    led.close()

    monkeypatch.setattr(payload_ops, "_client", lambda _cfg: q)
    monkeypatch.setattr(cli, "_config", lambda _data_dir: cfg)
    original_upsert = ledger.Ledger.upsert_state

    def fail_upsert(self, memory_id, **fields):
        if memory_id == "m1":
            raise RuntimeError("ledger unavailable")
        return original_upsert(self, memory_id, **fields)

    monkeypatch.setattr(ledger.Ledger, "upsert_state", fail_upsert)
    assert cli.main(["restore", "m1"]) == 1
    captured = capsys.readouterr()
    assert "Qdrant change was kept" in captured.err + captured.out
    assert q.points["m1"]["archived"] is False
    assert q.points["m1"]["dream_state"] == "active"
    assert q.points["m1"]["superseded_by"] is None

    check = ledger.open_ledger(cfg)
    try:
        state = check.get_state("m1")
        assert state["archived"] == 1
        assert state["dream_state"] == "deduped"
        assert state["superseded_by"] == "m0"
    finally:
        check.close()
