"""Focused Stage 10 atomicity and recovery regression tests."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
for _p in (ROOT / "adapter", ROOT / "adapter" / "core"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from conftest import FakeMemory, FakeQdrantRest


def _run(cfg, run_id="run-recovery"):
    from mem0_adapter import ledger

    led = ledger.open_ledger(cfg)
    led.con.execute(
        "INSERT INTO dream_runs(run_id,user_id,trigger,mode,pipeline_version,prompt_version,status,data_dir,started_at,heartbeat_at) "
        "VALUES(?,?,'cli','apply','3.0.0','1','COMMITTING',?,?,?)",
        (run_id, cfg.user_id, str(cfg.data_dir), "2026-01-01T00:00:00Z", "2026-01-01T00:00:00Z"),
    )
    led.con.commit()
    return led


def test_new_insert_rolls_back_and_restores_ledger_images(make_cfg):
    from mem0_adapter.dream import committer

    cfg = make_cfg(config_json={"dream": {"enabled": True, "mode": "apply"}})
    q = FakeQdrantRest()
    memory = FakeMemory(q)
    led = _run(cfg)
    target = committer.artifact_id("new-proposal")
    try:
        result = committer.commit_operations(cfg, led, [{
            "run_id": "run-recovery", "proposal_id": "new-proposal", "op_type": "QDRANT_INSERT",
            "target_memory_id": target, "vector": [0.1],
            "insert_payload": {"user_id": cfg.user_id, "origin": "dream", "data": "artifact", "hash": "h"},
            "expected_token": {}, "parents": [],
            "ledger_after": {"dream_artifacts": {
                "user_id": cfg.user_id, "memory_id": target, "dream_run_id": "run-recovery",
                "dream_proposal_id": "new-proposal", "dream_kind": "synthesis", "dream_state": "active",
                "epistemic_status": "inferred", "categories_json": "[]", "confidence": 0.5,
                "decay_factor": 1.0, "source_memory_count": 1, "source_session_count": 1,
                "first_seen_at": "2026-01-01", "last_seen_at": "2026-01-01", "encounter_count": 1,
                "how_verified_json": "{}", "traps_json": "[]", "stale": 0, "text_hash": "h",
                "char_count": 8, "dream_model": "dream", "created_at": "2026-01-01", "updated_at": "2026-01-01",
            }},
        }], qdrant=q, memory_factory=lambda: memory)
        assert result["status"] == "COMPLETED"
        row = led.con.execute("SELECT fields_json,ledger_before_json FROM dream_journal").fetchone()
        assert json.loads(row[0]) == {}
        assert json.loads(row[1])["dream_artifacts"] is None
        assert led.get_artifact(cfg.user_id, target) is not None
        rolled = committer.rollback_run(cfg, led, "run-recovery", qdrant=q)
        assert rolled["status"] == "ROLLED_BACK"
        assert q.points[target]["archived"] is True
        assert q.points[target]["dream_state"] == "rolled_back"
        assert led.get_artifact(cfg.user_id, target) is None
    finally:
        led.close()


def test_index_write_rollback_uses_before_after_content(make_cfg, tmp_path):
    from mem0_adapter.dream import committer

    cfg = make_cfg(config_json={"dream": {"enabled": True, "mode": "apply"}})
    path = tmp_path / "index.json"
    path.write_text("before", encoding="utf-8")
    q = FakeQdrantRest()
    led = _run(cfg)
    try:
        result = committer.commit_operations(cfg, led, [{
            "run_id": "run-recovery", "proposal_id": "index", "op_type": "INDEX_WRITE",
            "target_memory_id": "orientation", "path": str(path), "content": "after",
        }], qdrant=q)
        assert result["status"] == "COMPLETED"
        assert path.read_text(encoding="utf-8") == "after"
        fields = json.loads(led.con.execute("SELECT fields_json FROM dream_journal").fetchone()[0])
        assert fields == {"content": ["before", "after"]}
        committer.rollback_run(cfg, led, "run-recovery", qdrant=q)
        assert path.read_text(encoding="utf-8") == "before"
    finally:
        led.close()


def test_changed_parent_aborts_entire_proposal_before_writes(make_cfg):
    from mem0_adapter import payload_ops
    from mem0_adapter.dream import committer

    cfg = make_cfg(config_json={"dream": {"enabled": True, "mode": "apply"}})
    q = FakeQdrantRest()
    q.add_point("parent", {"user_id": cfg.user_id, "data": "live", "hash": "live", "rev": 2})
    led = _run(cfg)
    try:
        result = committer.commit_operations(cfg, led, [
            {"run_id": "run-recovery", "proposal_id": "atomic", "op_type": "QDRANT_INSERT",
             "target_memory_id": committer.artifact_id("atomic"), "vector": [0.1],
             "insert_payload": {"user_id": cfg.user_id, "origin": "dream", "data": "artifact", "hash": "h"},
             "expected_token": {}, "parents": ["parent"],
             "expected_tokens": {"parent": payload_ops.token({"hash": "old", "updated_at": "old", "rev": 1})}},
            {"run_id": "run-recovery", "proposal_id": "atomic", "op_type": "QDRANT_PATCH",
             "target_memory_id": "parent", "fields": {"archived": True},
             "expected_token": payload_ops.token({"hash": "old", "updated_at": "old", "rev": 1}), "parents": []},
        ], qdrant=q, memory_factory=lambda: type("Mem", (), {"embedding_model": type("E", (), {"embed": lambda self, text, action: [0.1]})()})())
        assert result["aborted"] == 2
        assert committer.artifact_id("atomic") not in q.points
        assert q.points["parent"]["data"] == "live"
        assert q.points["parent"].get("archived") is not True
        assert {row[0] for row in led.con.execute("SELECT status FROM dream_journal")} == {"ABORTED_CAS"}
    finally:
        led.close()


def _proposal(led, cfg, proposal_id, target, run_id="run-recovery"):
    led.con.execute(
        "INSERT INTO dream_proposals(proposal_id,user_id,run_id,stage,action_type,status,"
        "source_memory_ids_json,target_memory_id,proposal_json,created_at) "
        "VALUES(?,?,?,'2','VERIFY','VALIDATED','[]',?,'{}','2026-01-01')",
        (proposal_id, cfg.user_id, run_id, target),
    )
    led.con.commit()


def test_write_failure_is_partial_and_preserves_write_failed_reason(make_cfg):
    from mem0_adapter import payload_ops
    from mem0_adapter.dream import committer

    cfg = make_cfg(config_json={"dream": {"enabled": True, "mode": "apply"}})
    q = FakeQdrantRest()
    q.add_point("m1", {"user_id": cfg.user_id, "data": "old", "hash": "old", "updated_at": "old", "rev": 1})
    led = _run(cfg)
    _proposal(led, cfg, "p1", "m1")
    try:
        q.fail_set_payload = RuntimeError("boom")
        result = committer.commit_operations(cfg, led, [{
            "run_id": "run-recovery", "proposal_id": "p1", "op_type": "QDRANT_PATCH",
            "target_memory_id": "m1", "fields": {"epistemic_status": "verified"},
            "expected_token": payload_ops.token(q.points["m1"]), "parents": [],
        }], qdrant=q)
        assert result["status"] == "PARTIAL"
        assert result["write_failures"]
        assert q.points["m1"]["data"] == "old"
        assert q.points["m1"].get("epistemic_status") is None
        row = led.con.execute("SELECT status,reject_reason FROM dream_proposals WHERE proposal_id='p1'").fetchone()
        assert row[0] == "REJECTED"
        assert "write-failed" in row[1]
        assert led.con.execute("SELECT status FROM dream_journal").fetchone()[0] == "SKIPPED"
    finally:
        led.close()


def test_write_failure_diagnostics_are_sanitized(make_cfg):
    from mem0_adapter import payload_ops
    from mem0_adapter.dream import committer

    marker = "sk-private-write-marker-123456"
    cfg = make_cfg(config_json={"dream": {"enabled": True, "mode": "apply"}})
    q = FakeQdrantRest()
    q.add_point("m1", {"user_id": cfg.user_id, "data": "old", "hash": "old", "updated_at": "old", "rev": 1})
    led = _run(cfg)
    _proposal(led, cfg, "p1", "m1")
    try:
        q.fail_set_payload = RuntimeError(f"{marker} api_key=super-secret-value")
        result = committer.commit_operations(cfg, led, [{
            "run_id": "run-recovery", "proposal_id": "p1", "op_type": "QDRANT_PATCH",
            "target_memory_id": "m1", "fields": {"epistemic_status": "verified"},
            "expected_token": payload_ops.token(q.points["m1"]), "parents": [],
        }], qdrant=q)
        assert result["status"] == "PARTIAL"
        persisted = json.dumps(result)
        assert marker not in persisted
        assert "super-secret-value" not in persisted
        assert all(len(item) <= 300 for item in result["write_failures"])
        row = led.con.execute(
            "SELECT reject_reason FROM dream_proposals WHERE proposal_id='p1'"
        ).fetchone()
        assert marker not in row[0]
        assert "super-secret-value" not in row[0]
    finally:
        led.close()


def test_deleted_refresh_target_aborts_instead_of_creating_artifact(make_cfg):
    from mem0_adapter.dream import committer

    cfg = make_cfg(config_json={"dream": {"enabled": True, "mode": "apply"}})
    q = FakeQdrantRest()
    led = _run(cfg)
    _proposal(led, cfg, "refresh", "existing-id")
    try:
        result = committer.commit_operations(cfg, led, [{
            "run_id": "run-recovery", "proposal_id": "refresh", "op_type": "QDRANT_INSERT",
            "target_memory_id": "existing-id", "update_artifact_id": "existing-id",
            "vector": [0.1], "insert_payload": {"user_id": cfg.user_id, "origin": "dream", "data": "new", "hash": "h"},
            "expected_token": {}, "parents": [],
        }], qdrant=q)
        assert result["status"] == "PARTIAL"
        assert result["aborted"] == 1
        assert "existing-id" not in q.points
        assert led.con.execute("SELECT status FROM dream_journal").fetchone()[0] == "ABORTED_CAS"
    finally:
        led.close()


def test_coalesced_patches_keep_independent_proposal_and_ledger_changes(make_cfg):
    from mem0_adapter import payload_ops
    from mem0_adapter.dream import committer

    cfg = make_cfg(config_json={"dream": {"enabled": True, "mode": "apply"}})
    q = FakeQdrantRest()
    q.add_point("m1", {"user_id": cfg.user_id, "data": "old", "hash": "old", "updated_at": "old", "rev": 1})
    led = _run(cfg)
    _proposal(led, cfg, "p1", "m1")
    _proposal(led, cfg, "p2", "m1")
    token = payload_ops.token(q.points["m1"])
    try:
        result = committer.commit_operations(cfg, led, [
            {"run_id": "run-recovery", "proposal_id": "p1", "stage": "2", "op_type": "QDRANT_PATCH",
             "target_memory_id": "m1", "fields": {"epistemic_status": "transcript_verified"}, "expected_token": token,
             "ledger_after": {"edges": [{"src_memory_id": "m1", "relation": "corrects", "dst_memory_id": "m2"}]}},
            {"run_id": "run-recovery", "proposal_id": "p2", "stage": "7A", "op_type": "QDRANT_PATCH",
             "target_memory_id": "m1", "fields": {"categories": ["results"]}, "expected_token": token,
             "ledger_after": {"edges": [{"src_memory_id": "m1", "relation": "same_topic", "dst_memory_id": "m3"}]}},
        ], qdrant=q)
        assert result["status"] == "COMPLETED"
        assert len(q.set_payload_calls) == 1
        assert q.points["m1"]["epistemic_status"] == "transcript_verified"
        assert q.points["m1"]["categories"] == ["results"]
        assert q.points["m1"]["rev"] == 2
        assert {row[0] for row in led.con.execute("SELECT status FROM dream_proposals")} == {"APPLIED"}
        assert led.con.execute("SELECT COUNT(*) FROM memory_edges WHERE run_id='run-recovery'").fetchone()[0] == 2
        assert led.con.execute("SELECT COUNT(*) FROM dream_journal WHERE status='APPLIED'").fetchone()[0] == 2
    finally:
        led.close()


def test_rollback_restores_existing_question_and_topic_page_images(make_cfg):
    from mem0_adapter import payload_ops
    from mem0_adapter.dream import committer

    cfg = make_cfg(config_json={"dream": {"enabled": True, "mode": "apply"}})
    q = FakeQdrantRest()
    q.add_point("m1", {"user_id": cfg.user_id, "data": "old", "hash": "old", "updated_at": "old", "rev": 1})
    led = _run(cfg)
    _proposal(led, cfg, "p1", "m1")
    led.con.execute(
        "INSERT INTO dream_open_questions(question_id,user_id,question_text,source_memory_ids_json,status,run_id,created_at) "
        "VALUES('q1',?,'before','[]','open','old','2026-01-01')", (cfg.user_id,),
    )
    led.con.execute(
        "INSERT INTO dream_topic_pages(user_id,slug,title,file_path,status,redirect_to_slug,line_count,byte_count,"
        "source_memory_ids_json,content_hash,last_dream_run_id,updated_at) "
        "VALUES(?,'topic','Before','before.md','active',NULL,1,6,'[]','old','old','2026-01-01')", (cfg.user_id,),
    )
    led.con.commit()
    try:
        result = committer.commit_operations(cfg, led, [{
            "run_id": "run-recovery", "proposal_id": "p1", "op_type": "QDRANT_PATCH",
            "target_memory_id": "m1", "fields": {"archived": True},
            "expected_token": payload_ops.token(q.points["m1"]),
            "ledger_after": {
                "open_questions": [{"question_id": "q1", "question_text": "after", "status": "resolved"}],
                "topic_pages": [{"slug": "topic", "title": "After", "path": "after.md", "content": "after"}],
            },
        }], qdrant=q)
        assert result["status"] == "COMPLETED"
        assert led.con.execute("SELECT question_text,status FROM dream_open_questions WHERE question_id='q1'").fetchone() == ("after", "resolved")
        assert led.con.execute("SELECT title,file_path FROM dream_topic_pages WHERE slug='topic'").fetchone() == ("After", "after.md")
        committer.rollback_run(cfg, led, "run-recovery", qdrant=q)
        assert led.con.execute("SELECT question_text,status FROM dream_open_questions WHERE question_id='q1'").fetchone() == ("before", "open")
        assert led.con.execute("SELECT title,file_path FROM dream_topic_pages WHERE slug='topic'").fetchone() == ("Before", "before.md")
    finally:
        led.close()


def test_rollback_recomputes_encounter_aggregate_from_remaining_rows(make_cfg):
    from mem0_adapter import payload_ops
    from mem0_adapter.dream import committer

    cfg = make_cfg(config_json={"dream": {"enabled": True, "mode": "apply"}})
    q = FakeQdrantRest()
    q.add_point("m1", {
        "user_id": cfg.user_id, "data": "old", "hash": "old", "updated_at": "old", "rev": 1,
        "encounter_count": 1, "machine": "origin-machine", "session_id": "origin-session",
    })
    led = _run(cfg)
    _proposal(led, cfg, "p1", "m1")
    led.upsert_state("m1", kind="atomic", owner_machine_id="origin-machine", origin_session_id="origin-session",
                     origin_session_start="2026-01-01", encounter_count=1)
    led.con.execute(
        "INSERT INTO memory_encounters(user_id,memory_id,machine_id,session_id,seen_at,encounter_source,counted,run_id,created_at) "
        "VALUES(?, 'm1','other-machine','other-session','2026-01-02','recall_verified',1,'old','2026-01-02')",
        (cfg.user_id,),
    )
    led.con.commit()
    try:
        result = committer.commit_operations(cfg, led, [{
            "run_id": "run-recovery", "proposal_id": "p1", "op_type": "QDRANT_PATCH",
            "target_memory_id": "m1", "fields": {"encounter_count": 2},
            "expected_token": payload_ops.token(q.points["m1"]),
            "ledger_after": {"encounters": [{
                "memory_id": "m1", "machine_id": "new-machine", "session_id": "new-session",
                "seen_at": "2026-01-03", "source": "dream_merge", "counted": True,
            }]},
        }], qdrant=q)
        assert result["status"] == "COMPLETED"
        assert q.points["m1"]["encounter_count"] == 2
        committer.rollback_run(cfg, led, "run-recovery", qdrant=q)
        assert led.con.execute("SELECT COUNT(*) FROM memory_encounters WHERE run_id='run-recovery'").fetchone()[0] == 0
        assert q.points["m1"]["encounter_count"] == 2
        assert led.get_state("m1")["encounter_count"] == 2
    finally:
        led.close()


def test_rollback_refresh_restores_previous_dense_vector(make_cfg):
    from mem0_adapter import payload_ops
    from mem0_adapter.dream import committer

    cfg = make_cfg(config_json={"dream": {"enabled": True, "mode": "apply"}})
    q = FakeQdrantRest()
    old = {
        "user_id": cfg.user_id, "origin": "dream", "data": "old text", "hash": "old-hash",
        "updated_at": "2026-01-01T00:00:00Z", "created_at": "2026-01-01T00:00:00Z", "rev": 1,
    }
    memory = FakeMemory(q)
    old_vector = memory.embedding_model.embed("old text", "add")
    q.add_point("artifact", old, old_vector)
    led = _run(cfg)
    _proposal(led, cfg, "refresh", "artifact")
    row = {
        "user_id": cfg.user_id, "memory_id": "artifact", "dream_run_id": "run-recovery",
        "dream_proposal_id": "refresh", "dream_kind": "synthesis", "epistemic_status": "inferred",
        "categories_json": "[]", "confidence": 0.5, "source_memory_count": 1, "source_session_count": 1,
        "first_seen_at": "2026-01-01", "last_seen_at": "2026-01-01", "encounter_count": 1,
        "text_hash": "old-hash", "char_count": 8, "created_at": "2026-01-01", "updated_at": "2026-01-01",
    }
    led.con.execute(
        f"INSERT INTO dream_artifacts({','.join(row)}) VALUES({','.join('?' for _ in row)})", tuple(row.values()),
    )
    led.con.commit()
    try:
        result = committer.commit_operations(cfg, led, [{
            "run_id": "run-recovery", "proposal_id": "refresh", "op_type": "QDRANT_INSERT",
            "target_memory_id": "artifact", "update_artifact_id": "artifact", "vector": [0.2],
            "insert_payload": {**old, "data": "new text", "hash": "new-hash",
                               "updated_at": "2026-01-02T00:00:00Z", "rev": 2},
            "expected_token": payload_ops.token(old), "parents": [],
            "ledger_after": {"dream_artifacts": {**row, "text_hash": "new-hash"}},
        }], qdrant=q, memory_factory=lambda: memory)
        assert result["status"] == "COMPLETED"
        assert q.vectors["artifact"] == [0.2]
        committer.rollback_run(cfg, led, "run-recovery", qdrant=q, memory_factory=lambda: memory)
        assert q.points["artifact"]["data"] == "old text"
        assert q.points["artifact"]["hash"] == "old-hash"
        assert q.vectors["artifact"] == old_vector
        assert len(memory.vector_store.insert_calls) == 2
        assert led.get_artifact(cfg.user_id, "artifact")["text_hash"] == "old-hash"
    finally:
        led.close()


def test_coalesced_patch_rolls_back_each_proposal_ledger_image(make_cfg):
    from mem0_adapter import payload_ops
    from mem0_adapter.dream import committer

    cfg = make_cfg(config_json={"dream": {"enabled": True, "mode": "apply"}})
    q = FakeQdrantRest()
    q.add_point("m1", {"user_id": cfg.user_id, "data": "old", "hash": "old", "updated_at": "old", "rev": 1})
    led = _run(cfg)
    _proposal(led, cfg, "p1", "m1")
    _proposal(led, cfg, "p2", "m1")
    token = payload_ops.token(q.points["m1"])
    try:
        result = committer.commit_operations(cfg, led, [
            {"run_id": "run-recovery", "proposal_id": "p1", "stage": "2", "op_type": "QDRANT_PATCH",
             "target_memory_id": "m1", "fields": {"epistemic_status": "transcript_verified"}, "expected_token": token,
             "ledger_after": {"edges": [{"src_memory_id": "m1", "relation": "corrects", "dst_memory_id": "m2"}]}},
            {"run_id": "run-recovery", "proposal_id": "p2", "stage": "7A", "op_type": "QDRANT_PATCH",
             "target_memory_id": "m1", "fields": {"categories": ["results"]}, "expected_token": token,
             "ledger_after": {"edges": [{"src_memory_id": "m1", "relation": "same_topic", "dst_memory_id": "m3"}]}},
        ], qdrant=q)
        assert result["status"] == "COMPLETED"
        assert led.con.execute("SELECT COUNT(*) FROM memory_edges WHERE run_id='run-recovery'").fetchone()[0] == 2
        committer.rollback_run(cfg, led, "run-recovery", qdrant=q)
        assert led.con.execute("SELECT COUNT(*) FROM memory_edges WHERE run_id='run-recovery'").fetchone()[0] == 0
        assert q.points["m1"]["epistemic_status"] is None
        assert q.points["m1"].get("categories") is None
    finally:
        led.close()


def test_rollback_recomputes_encounter_cache_for_referenced_memory(make_cfg):
    from mem0_adapter import payload_ops
    from mem0_adapter.dream import committer

    cfg = make_cfg(config_json={"dream": {"enabled": True, "mode": "apply"}})
    q = FakeQdrantRest()
    q.add_point("m1", {"user_id": cfg.user_id, "data": "old", "hash": "old", "updated_at": "old", "rev": 1})
    q.add_point("m2", {
        "user_id": cfg.user_id, "data": "other", "hash": "other", "updated_at": "old", "rev": 1,
        "machine": "origin-machine", "session_id": "origin-session", "encounter_count": 2,
    })
    led = _run(cfg)
    _proposal(led, cfg, "p1", "m1")
    led.upsert_state("m2", kind="atomic", owner_machine_id="origin-machine",
                     origin_session_id="origin-session", origin_session_start="2026-01-01",
                     encounter_count=2)
    led.con.execute(
        "INSERT INTO memory_encounters(user_id,memory_id,machine_id,session_id,seen_at,encounter_source,counted,run_id,created_at) "
        "VALUES(?, 'm2','other-machine','echo-session','2026-01-02','recall_echo',0,'old','2026-01-02')",
        (cfg.user_id,),
    )
    led.con.commit()
    try:
        result = committer.commit_operations(cfg, led, [{
            "run_id": "run-recovery", "proposal_id": "p1", "op_type": "QDRANT_PATCH",
            "target_memory_id": "m1", "fields": {"epistemic_status": "transcript_verified"},
            "expected_token": payload_ops.token(q.points["m1"]), "parents": [],
            "ledger_after": {"encounters": [{
                "memory_id": "m2", "machine_id": "new-machine", "session_id": "new-session",
                "seen_at": "2026-01-03", "source": "dream_merge", "counted": True,
            }]},
        }], qdrant=q)
        assert result["status"] == "COMPLETED"
        committer.rollback_run(cfg, led, "run-recovery", qdrant=q)
        assert led.con.execute("SELECT COUNT(*) FROM memory_encounters WHERE run_id='run-recovery'").fetchone()[0] == 0
        assert q.points["m2"]["encounter_count"] == 1
        assert led.get_state("m2")["encounter_count"] == 1
    finally:
        led.close()


def test_coalesced_patches_preserve_state_images_and_rollback(make_cfg):
    from mem0_adapter import payload_ops
    from mem0_adapter.dream import committer

    cfg = make_cfg(config_json={"dream": {"enabled": True, "mode": "apply"}})
    q = FakeQdrantRest()
    q.add_point("m1", {
        "user_id": cfg.user_id, "data": "old", "hash": "old", "updated_at": "old", "rev": 1,
        "epistemic_status": "unverifiable", "categories": ["project_knowledge"],
    })
    led = _run(cfg)
    _proposal(led, cfg, "p1", "m1")
    _proposal(led, cfg, "p2", "m1")
    led.upsert_state(
        "m1", kind="atomic", owner_machine_id="origin-machine", origin_session_id="origin-session",
        origin_session_start="2026-01-01", encounter_count=4, epistemic_status="unverifiable",
        categories_json='["project_knowledge"]', last_dreamed_hash="old", decay_factor=0.75,
    )
    for index in range(3):
        led.con.execute(
            "INSERT INTO memory_encounters(user_id,memory_id,machine_id,session_id,seen_at,encounter_source,counted,run_id,created_at) "
            "VALUES(?, 'm1', ?, ?, ?, 'recall_verified', 1, 'old', '2026-01-02')",
            (cfg.user_id, f"other-machine-{index}", f"other-session-{index}", f"2026-01-0{index + 2}"),
        )
    led.con.commit()
    before = led.get_state("m1")
    token = payload_ops.token(q.points["m1"])
    try:
        result = committer.commit_operations(cfg, led, [
            {
                "run_id": "run-recovery", "proposal_id": "p1", "stage": "2", "op_type": "QDRANT_PATCH",
                "target_memory_id": "m1", "fields": {"epistemic_status": "transcript_verified"},
                "expected_token": token, "parents": [],
            },
            {
                "run_id": "run-recovery", "proposal_id": "p2", "stage": "7A", "op_type": "QDRANT_PATCH",
                "target_memory_id": "m1", "fields": {"categories": ["results"]},
                "expected_token": token, "parents": [],
            },
        ], qdrant=q)
        assert result["status"] == "COMPLETED"
        state = led.get_state("m1")
        assert state["epistemic_status"] == "transcript_verified"
        assert state["categories_json"] == '["results"]'
        assert state["owner_machine_id"] == "origin-machine"
        assert state["origin_session_id"] == "origin-session"
        assert state["encounter_count"] == 4
        assert state["decay_factor"] == 0.75
        assert q.points["m1"]["epistemic_status"] == "transcript_verified"
        assert q.points["m1"]["categories"] == ["results"]

        committer.rollback_run(cfg, led, "run-recovery", qdrant=q)
        restored = led.get_state("m1")
        for key in ("owner_machine_id", "origin_session_id", "origin_session_start", "encounter_count",
                    "categories_json", "last_dreamed_hash", "decay_factor"):
            assert restored[key] == before[key]
        assert restored["epistemic_status"] == "unverifiable"
        assert q.points["m1"]["epistemic_status"] == "unverifiable"
        assert q.points["m1"]["categories"] == ["project_knowledge"]
    finally:
        led.close()


def test_batches_reject_connected_component_over_ten_operations():
    from mem0_adapter.dream import commit_core

    operations = [
        {
            "run_id": "run", "proposal_id": f"p{index}", "op_type": "QDRANT_PATCH",
            "target_memory_id": f"memory-{index}", "fields": {"value": index},
        }
        for index in range(11)
    ]
    for operation in operations:
        operation["atomic_group"] = "shared-group"
    import pytest
    with pytest.raises(ValueError, match="ten operations"):
        commit_core._batches(operations)


def test_batches_count_coalesced_patches_as_one_physical_operation():
    from mem0_adapter.dream import commit_core

    operations = [
        {
            "run_id": "run", "proposal_id": f"p{index}", "op_type": "QDRANT_PATCH",
            "target_memory_id": "shared", "fields": {f"field_{index}": index},
        }
        for index in range(11)
    ]
    batches = commit_core._batches(operations)
    assert len(batches) == 1
    assert len(batches[0]) == 11


def test_orientation_publication_drops_inactive_and_changed_citations(make_cfg, tmp_path):
    from mem0_adapter import payload_ops
    from mem0_adapter.dream import committer

    cfg = make_cfg(config_json={"dream": {"enabled": True, "mode": "apply"}})
    q = FakeQdrantRest()
    active = {"user_id": cfg.user_id, "data": "active", "hash": "active-hash", "updated_at": "old", "rev": 1}
    archived = {**active, "data": "archived", "hash": "archived-hash", "archived": True}
    changed = {**active, "data": "changed", "hash": "new-hash", "updated_at": "new", "rev": 2}
    old_changed = {**active, "data": "changed", "hash": "old-hash", "updated_at": "old", "rev": 1}
    for memory_id, payload in (("active", active), ("archived", archived), ("changed", changed)):
        q.add_point(memory_id, payload)
    path = tmp_path / "orientation.json"
    path.write_text("before", encoding="utf-8")
    index = {
        "schema_version": 2,
        "user_id": cfg.user_id,
        "user_profile": [
            {"text": "keep active", "citations": "active"},
            {"text": "drop missing", "citations": ["missing"]},
            {"text": "drop archived", "citations": ["archived"]},
            {"text": "drop changed", "citations": ["changed"]},
        ],
        "standing_constraints": [],
        "active_projects": [],
    }
    led = _run(cfg)
    try:
        result = committer.commit_operations(cfg, led, [{
            "run_id": "run-recovery", "proposal_id": "orientation", "op_type": "INDEX_WRITE",
            "target_memory_id": "orientation", "path": str(path), "content": json.dumps(index),
            "cited_memory_ids": ["active", "missing", "archived", "changed"],
            "expected_tokens": {
                "active": payload_ops.token(active),
                "archived": payload_ops.token(archived),
                "changed": payload_ops.token(old_changed),
            },
            "cas_exempt": True,
        }], qdrant=q)
        assert result["status"] == "COMPLETED", result
        published = json.loads(path.read_text(encoding="utf-8"))
        assert published["user_profile"] == [{"text": "keep active", "citations": ["active"]}]
        assert led.con.execute("SELECT status FROM dream_journal").fetchone()[0] == "APPLIED"
    finally:
        led.close()


def test_index_rollback_reports_changed_content_and_restores_missing_new_file(make_cfg, tmp_path):
    from mem0_adapter.dream import committer

    cfg = make_cfg(config_json={"dream": {"enabled": True, "mode": "apply"}})
    q = FakeQdrantRest()
    path = tmp_path / "index.json"
    path.write_text("before", encoding="utf-8")
    led = _run(cfg)
    try:
        result = committer.commit_operations(cfg, led, [{
            "run_id": "run-recovery", "proposal_id": "index", "op_type": "INDEX_WRITE",
            "target_memory_id": "orientation", "path": str(path), "content": "after",
        }], qdrant=q)
        assert result["status"] == "COMPLETED"
        path.write_text("later-live-change", encoding="utf-8")
        rolled = committer.rollback_run(cfg, led, "run-recovery", qdrant=q)
        assert rolled["status"] == "ROLLED_BACK"
        assert rolled["conflicts"]
        assert path.read_text(encoding="utf-8") == "later-live-change"
    finally:
        led.close()


def test_wiki_commit_rejects_broken_links_before_publication(make_cfg, tmp_path):
    from mem0_adapter.dream import committer

    cfg = make_cfg(config_json={"dream": {"enabled": True, "mode": "apply", "wiki_enabled": True}})
    q = FakeQdrantRest()
    path = tmp_path / "topic.md"
    led = _run(cfg)
    try:
        result = committer.commit_operations(cfg, led, [{
            "run_id": "run-recovery", "proposal_id": "wiki", "op_type": "INDEX_WRITE",
            "target_memory_id": "wiki:topic", "path": str(path),
            "content": "[[missing]]", "source_memory_ids": [],
        }], qdrant=q)
        assert result["status"] == "PARTIAL"
        assert result["write_failures"]
        assert not path.exists()
    finally:
        led.close()


def test_wiki_commit_validates_links_against_existing_pages(make_cfg, tmp_path):
    from mem0_adapter.dream import committer

    cfg = make_cfg(config_json={"dream": {"enabled": True, "mode": "apply", "wiki_enabled": True}})
    q = FakeQdrantRest()
    (tmp_path / "target.md").write_text("target", encoding="utf-8")
    path = tmp_path / "topic.md"
    led = _run(cfg)
    try:
        result = committer.commit_operations(cfg, led, [{
            "run_id": "run-recovery", "proposal_id": "wiki", "op_type": "INDEX_WRITE",
            "target_memory_id": "wiki:topic", "path": str(path),
            "content": "[[target]]", "source_memory_ids": [],
        }], qdrant=q)
        assert result["status"] == "COMPLETED"
        assert path.read_text(encoding="utf-8") == "[[target]]"
    finally:
        led.close()


def test_new_index_file_is_removed_on_rollback(make_cfg, tmp_path):
    from mem0_adapter.dream import committer

    cfg = make_cfg(config_json={"dream": {"enabled": True, "mode": "apply"}})
    q = FakeQdrantRest()
    path = tmp_path / "new-index.json"
    led = _run(cfg)
    try:
        result = committer.commit_operations(cfg, led, [{
            "run_id": "run-recovery", "proposal_id": "index", "op_type": "INDEX_WRITE",
            "target_memory_id": "orientation", "path": str(path), "content": "after",
        }], qdrant=q)
        assert result["status"] == "COMPLETED"
        assert path.exists()
        committer.rollback_run(cfg, led, "run-recovery", qdrant=q)
        assert not path.exists()
    finally:
        led.close()


def test_shadow_alias_commit_requires_alias_topology(make_cfg):
    from mem0_adapter import ledger
    from mem0_adapter.dream import committer

    cfg = make_cfg(config_json={"dream": {"enabled": True, "mode": "apply", "commit_mode": "shadow_alias"}})
    led = ledger.open_ledger(cfg)
    try:
        with pytest.raises(RuntimeError, match="active alias"):
            committer.commit_operations(cfg, led, [{
                "run_id": "run-recovery", "proposal_id": "p", "op_type": "LEDGER_ONLY",
                "target_memory_id": "m", "fields": {},
            }], qdrant=FakeQdrantRest())
    finally:
        led.close()
