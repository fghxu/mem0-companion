"""Regression tests for the audited Dream runtime implementations."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from pydantic import BaseModel

ROOT = Path(__file__).resolve().parents[2]
for _p in (ROOT / "adapter", ROOT / "adapter" / "core"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from conftest import FakeQdrantRest, seed_session_row


def test_collector_excludes_other_users_and_defers_inflight_seeds(make_cfg):
    from mem0_adapter import ledger
    from mem0_adapter.dream import collector
    from mem0_adapter.provenance import Registry

    cfg = make_cfg(config_json={"dream": {"session_cooldown_seconds": 900}})
    q = FakeQdrantRest()
    q.add_point("mine", {"user_id": cfg.user_id, "data": "mine", "hash": "h", "updated_at": "2099-01-01"})
    q.add_point("other", {"user_id": "someone-else", "data": "other", "hash": "h"})
    registry = Registry(Path(cfg.data_dir) / "provenance.db")
    seed_session_row(registry, cfg.machine_id, "active-session")
    registry.link_memory("mine", cfg.machine_id, "active-session", event_range=(0, 0), text_hash="h")
    registry.con.execute("UPDATE sessions SET updated_at='2099-01-01' WHERE session_id='active-session'")
    registry.con.commit()
    led = ledger.open_ledger(cfg)
    try:
        snapshot = collector.collect(
            cfg, qdrant=q, led=led, registries=[registry],
            run_started_at="2026-12-25T00:00:00Z",
        )
        assert set(snapshot.points) == {"mine"}
        assert snapshot.in_flight_ids == {"mine"}
        assert snapshot.verification_queue == []
        assert snapshot.deferred_min_at is not None
    finally:
        led.close()
        registry.close()


def test_collector_classifies_unmanaged_dream_point_without_artifact(make_cfg):
    from mem0_adapter import ledger
    from mem0_adapter.dream import collector

    cfg = make_cfg()
    q = FakeQdrantRest()
    q.add_point("dream-without-ledger", {"user_id": cfg.user_id, "origin": "dream", "data": "x"})
    led = ledger.open_ledger(cfg)
    try:
        snapshot = collector.collect(cfg, qdrant=q, led=led, registries=[])
        assert snapshot.points["dream-without-ledger"]["classification"] == "unmanaged"
        assert snapshot.unmanaged_count == 1
    finally:
        led.close()


def test_cluster_key_changes_with_member_state(make_cfg):
    from mem0_adapter.dream import collector

    cfg = make_cfg()
    member = {"memory_id": "m", "hash": "h", "dream_state": "active", "encounter_count": 1}
    first = collector.cluster_key(cfg, pipeline_version="3", prompt_version="1", fast_model="f", smart_model="s", members=[member])
    member["encounter_count"] = 2
    second = collector.cluster_key(cfg, pipeline_version="3", prompt_version="1", fast_model="f", smart_model="s", members=[member])
    assert first != second


def test_structured_llm_send_redacts_messages_and_charges_usage(make_cfg, monkeypatch):
    from mem0_adapter.dream import llm

    class Output(BaseModel):
        value: str

    cfg = make_cfg(config_json={
        "llm_smart": {"provider": "openai", "base_url": "http://127.0.0.1:3030/v1", "model": "local"},
        "dream": {"inter_call_delay_ms": 1},
    })
    seen = {}

    def fake_openai(endpoint, request):
        seen.update(request)
        return {"value": "ok"}, {"prompt_tokens": 7, "completion_tokens": 3}

    monkeypatch.setattr(llm, "_openai_request", fake_openai)
    monkeypatch.setattr(llm.time, "sleep", lambda _: None)
    structured = llm.StructuredLLM(cfg, "smart", llm.TokenBudget(cfg))
    result, _ = structured.call(Output, system="system", user="user")
    assert result.value == "ok"
    assert seen["messages"][1]["content"] == "user"
    assert structured.budget.used["input"] == 7
    assert structured.budget.used["output"] == 3
    assert structured.budget.used["smart_input"] == 7


def test_structured_llm_validation_has_one_repair_attempt(make_cfg):
    from mem0_adapter.dream import llm

    class Output(BaseModel):
        value: str

    cfg = make_cfg(config_json={"llm_smart": {"provider": "openai", "base_url": "http://127.0.0.1:3030/v1"}})
    calls = []

    def sender(endpoint, rung, request, schema):
        calls.append(request)
        return {"value": 1} if len(calls) == 1 else {"value": 2}

    structured = llm.StructuredLLM(cfg, "smart", llm.TokenBudget(cfg), sender=sender)
    with pytest.raises(llm.StructuredOutputError):
        structured.call(Output, system="system", user="user")
    assert len(calls) == 2


def test_extract_json_handles_braces_in_strings():
    from mem0_adapter.dream.llm import _extract_json

    assert _extract_json('prefix {"value":"}"} suffix') == {"value": "}"}


def test_gc_exports_before_delete_and_marks_purged(make_cfg):
    from mem0_adapter import ledger
    from mem0_adapter.dream import gc

    cfg = make_cfg(config_json={"dream": {"allow_hard_delete": True, "hard_delete_retention_days": 90}})
    q = FakeQdrantRest()
    q.add_point("old", {"user_id": cfg.user_id, "archived": True, "archived_at": "2020-01-01T00:00:00Z", "data": "old"}, [0.1])
    q.add_point("new", {"user_id": cfg.user_id, "archived": True, "archived_at": "2099-01-01T00:00:00Z", "data": "new"}, [0.2])
    led = ledger.open_ledger(cfg)
    try:
        result = gc.run_gc(cfg, qdrant=q, led=led)
        assert result["purged"] == 1
        assert "old" not in q.points and "new" in q.points
        assert led.get_state("old")["dream_state"] == "purged"
        import gzip
        archive = Path(result["archive"])
        assert archive.is_file()
        with gzip.open(archive, "rt", encoding="utf-8") as handle:
            assert "old" in handle.read()
    finally:
        led.close()


def test_gc_dry_run_does_not_delete(make_cfg):
    from mem0_adapter import ledger
    from mem0_adapter.dream import gc

    cfg = make_cfg(config_json={"dream": {"allow_hard_delete": True}})
    q = FakeQdrantRest()
    q.add_point("old", {"user_id": cfg.user_id, "archived": True, "archived_at": "2020-01-01T00:00:00Z"})
    led = ledger.open_ledger(cfg)
    try:
        result = gc.run_gc(cfg, qdrant=q, led=led, dry_run=True)
        assert result["status"] == "DRY_RUN"
        assert "old" in q.points
    finally:
        led.close()


def test_gc_delete_failure_restores_point_and_ledger(make_cfg):
    from mem0_adapter import ledger
    from mem0_adapter.dream import gc

    cfg = make_cfg(config_json={"dream": {"allow_hard_delete": True}})
    q = FakeQdrantRest()
    q.add_point("old", {"user_id": cfg.user_id, "archived": True, "archived_at": "2020-01-01T00:00:00Z"}, [0.1])
    led = ledger.open_ledger(cfg)
    led.upsert_state("old", kind="dream", archived=1, dream_state="archived")
    led.con.commit()
    original_delete = q.delete

    def fail_delete(ids):
        original_delete(ids)
        raise RuntimeError("delete failed")

    q.delete = fail_delete
    try:
        with pytest.raises(RuntimeError, match="delete failed"):
            gc.run_gc(cfg, qdrant=q, led=led)
        assert "old" in q.points
        assert q.vectors["old"] == [0.1]
        assert led.get_state("old")["dream_state"] != "purged"
    finally:
        led.close()


def test_commit_insert_is_journaled_and_read_back(make_cfg):
    from mem0_adapter import ledger
    from mem0_adapter.dream import committer

    cfg = make_cfg(config_json={"dream": {"enabled": True, "mode": "apply"}})
    q = FakeQdrantRest()
    led = ledger.open_ledger(cfg)
    led.con.execute(
        "INSERT INTO dream_runs(run_id,user_id,trigger,mode,pipeline_version,prompt_version,status,data_dir,started_at,heartbeat_at) "
        "VALUES('run-1',?,'cli','apply','3','1','RUNNING',?,?,?)",
        (cfg.user_id, str(cfg.data_dir), "2026-01-01T00:00:00Z", "2026-01-01T00:00:00Z"),
    )
    led.con.commit()
    try:
        result = committer.commit_operations(cfg, led, [{
            "run_id": "run-1", "proposal_id": "p1", "op_type": "QDRANT_INSERT",
            "target_memory_id": committer.artifact_id("p1"), "insert_payload": {"data": "artifact", "hash": "h"},
            "vector": [0.1], "expected_token": {},
        }], qdrant=q, run_started_at="2026-01-01T00:00:00Z")
        assert result["status"] == "COMPLETED"
        assert committer.artifact_id("p1") in q.points
        assert led.con.execute("SELECT status FROM dream_journal").fetchone()[0] == "APPLIED"
    finally:
        led.close()


def test_rollback_refuses_later_completed_writer(make_cfg):
    from mem0_adapter import ledger
    from mem0_adapter.dream import committer

    cfg = make_cfg()
    led = ledger.open_ledger(cfg)
    for run_id, status in (("old", "COMPLETED"), ("new", "COMPLETED")):
        led.con.execute(
            "INSERT INTO dream_runs(run_id,user_id,trigger,mode,pipeline_version,prompt_version,status,data_dir,started_at,heartbeat_at) "
            "VALUES(?,?,'cli','apply','3','1',?,?,?,?)",
            (run_id, cfg.user_id, status, str(cfg.data_dir), "2026-01-01T00:00:00Z", "2026-01-01T00:00:00Z"),
        )
        led.con.execute(
            "INSERT INTO dream_journal(user_id,run_id,seq,op_type,target_memory_id,status) VALUES(?,?,1,'QDRANT_PATCH','m', 'APPLIED')",
            (cfg.user_id, run_id),
        )
    led.con.commit()
    try:
        result = committer.rollback_run(cfg, led, "old", qdrant=FakeQdrantRest())
        assert result["status"] == "REFUSED"
    finally:
        led.close()


def test_wiki_front_matter_citations_and_mcp_redirect(make_cfg, tmp_path):
    from mem0_adapter import conversation_mcp
    from mem0_adapter.dream import wiki

    cfg = make_cfg(config_json={"dream": {"wiki_enabled": True}})
    source_id = "12345678-1234-5678-1234-567812345678"
    citation = wiki.citation_for(source_id)
    pages = wiki.publish_pages(cfg, [{
        "slug": "topic", "title": "Topic", "lines": [f"claim {citation}"],
        "source_memory_ids": [source_id],
    }], run_id="run-wiki")
    text = pages[0].read_text(encoding="utf-8")
    assert "dream_run_id" in text and citation in text
    wiki.write_pages(cfg, [{"slug": "old", "lines": ["old content"]}], root=wiki._root(cfg, None))
    wiki.rename_page(cfg, "old", "topic")
    assert wiki.read_page(cfg, "old") == text.strip()
    ctx = type("Ctx", (), {"cfg": cfg})()
    assert conversation_mcp.call_wiki_read(ctx, {"slug": "old"})["content"] == text.strip()
    assert conversation_mcp.call_wiki_list(ctx, {})["pages"]
    from mem0_adapter import ledger
    led = ledger.open_ledger(cfg)
    try:
        page = led.con.execute("SELECT status,redirect_to_slug FROM dream_topic_pages WHERE slug='old'").fetchone()
        assert page == ("redirected", "topic")
    finally:
        led.close()


def test_capture_alias_barrier_returns_retryable_error(make_cfg, monkeypatch):
    from mem0_adapter import capture

    cfg = make_cfg()
    barrier = Path(cfg.shared_dir) / "locks" / "alias-swap.barrier"
    barrier.parent.mkdir(parents=True, exist_ok=True)
    barrier.write_text("swap", encoding="utf-8")
    monkeypatch.setattr(capture.time, "monotonic", iter([0, 61]).__next__)
    monkeypatch.setattr(capture.time, "sleep", lambda _: None)
    result = capture._wait_for_alias_barrier(cfg, "session")
    assert result["retryable"] is True
    assert not (Path(cfg.data_dir) / "pending" / "alias-session.running").exists()


def test_capture_alias_insert_holds_lock_until_add_finishes(make_cfg):
    from mem0_adapter import capture, locks

    cfg = make_cfg()
    marker, error = capture._begin_alias_insert(cfg, "session")
    assert error is None
    try:
        with pytest.raises(locks.LockTimeout):
            with locks.alias_insert_lock(cfg):
                pass
    finally:
        capture._unmark_alias_insert(marker)
    with locks.alias_insert_lock(cfg):
        pass
    assert not (Path(cfg.data_dir) / "pending" / "alias-session.running").exists()
    capture._unmark_alias_insert(marker)
    with locks.alias_insert_lock(cfg):
        pass


def test_capture_alias_barrier_appearing_before_marker_is_not_missed(make_cfg, monkeypatch):
    from mem0_adapter import capture, locks

    cfg = make_cfg()
    barrier = Path(cfg.shared_dir) / "locks" / "alias-swap.barrier"
    barrier.parent.mkdir(parents=True, exist_ok=True)
    real_lock = locks.alias_insert_lock

    class BarrierLock:
        def __init__(self, inner):
            self.inner = inner

        def __enter__(self):
            result = self.inner.__enter__()
            barrier.write_text("swap", encoding="utf-8")
            return result

        def __exit__(self, *exc):
            return self.inner.__exit__(*exc)

    monkeypatch.setattr(locks, "alias_insert_lock", lambda cfg: BarrierLock(real_lock(cfg)))
    monkeypatch.setattr(capture, "_wait_for_alias_barrier", lambda cfg, session: {"status": "error", "retryable": True})
    marker, error = capture._begin_alias_insert(cfg, "session")
    assert marker is None
    assert error["retryable"] is True
    assert not (Path(cfg.data_dir) / "pending" / "alias-session.running").exists()


def test_run_disabled_and_plan_lifecycle(make_cfg, monkeypatch):
    from mem0_adapter.dream import runctl

    cfg = make_cfg(config_json={"dream": {"enabled": False, "mode": "plan"}})
    assert runctl.run(cfg)["status"] == "skipped: disabled"
    cfg.dream["enabled"] = True
    from mem0_adapter.dream import resources, quiescence, committer

    monkeypatch.setattr(resources, "apply_process_limits", lambda _: None)
    monkeypatch.setattr(resources, "check", lambda _: None)
    monkeypatch.setattr(quiescence, "check", lambda *args: None)
    monkeypatch.setattr(committer, "reconcile_runs", lambda *args, **kwargs: {"status": "OK"})
    result = runctl.run(cfg, qdrant=FakeQdrantRest())
    assert result["status"] == "PLANNED"


def test_wiki_split_pages_have_independent_front_matter_and_no_duplicate_publication(make_cfg):
    from mem0_adapter.dream import wiki

    cfg = make_cfg(config_json={"dream": {"wiki_enabled": True, "wiki_max_lines_per_page": 14}})
    points = [
        {"id": f"memory-{index}", "payload": {
            "user_id": cfg.user_id, "origin": "dream", "data": f"claim {index}",
            "tags": ["topic"], "session_id": f"session-{index}",
        }}
        for index in range(3)
    ]
    planned = wiki.plan_pages(cfg, points, run_id="run-split")
    assert len(planned) > 1
    for page in planned:
        assert page["content"].splitlines()[1] == f'slug: "{page["slug"]}"'
        assert page["content"].count("---") == 2
    written = wiki.compile_pages(cfg, points, run_id="run-split")
    assert len(written) == len(planned)
    for path in written:
        text = path.read_text(encoding="utf-8")
        assert text.count("---") == 2
        assert f'slug: "{path.stem}"' in text


def test_wiki_page_operations_include_index_and_topic_ledger_changes(make_cfg):
    from mem0_adapter.dream import wiki

    cfg = make_cfg(config_json={"dream": {"wiki_enabled": True}})
    page = {
        "slug": "topic", "title": "Topic", "path": wiki._root(cfg, None) / "topic.md",
        "content": f"---\nslug: \"topic\"\n---\nclaim {wiki.citation_for('memory-1')}\n",
        "source_memory_ids": ["memory-1"],
    }
    operations = wiki.page_operations(cfg, [page], run_id="run-wiki")
    assert [operation["target_memory_id"] for operation in operations] == ["wiki:topic", "wiki:index"]
    assert operations[0]["ledger_after"]["topic_pages"][0]["slug"] == "topic"
    assert "[[topic]]" in operations[1]["content"]
    index_page = operations[1]["ledger_after"]["topic_pages"][0]
    assert index_page["slug"] == "index"
    assert index_page["source_memory_ids"] == ["memory-1"]
    assert index_page["dream_run_id"] == "run-wiki"


def test_wiki_operations_include_redirect_and_split_metadata(make_cfg):
    from mem0_adapter.dream import wiki

    cfg = make_cfg(config_json={"dream": {"wiki_enabled": True}})
    base = wiki._root(cfg, None)
    base.mkdir(parents=True, exist_ok=True)
    old = base / "old.md"
    old.write_text(
        "---\nsource_memory_ids: [\"memory-1\"]\n---\nold claim\n", encoding="utf-8"
    )
    pages = [
        {
            "slug": "new", "title": "New", "path": base / "new.md",
            "content": "---\nslug: \"new\"\n---\nclaim " + wiki.citation_for("memory-1"),
            "source_memory_ids": ["memory-1"], "split_from": "old",
        },
        {
            "slug": "new-2", "title": "New 2", "path": base / "new-2.md",
            "content": "---\nslug: \"new-2\"\n---\nclaim " + wiki.citation_for("memory-2"),
            "source_memory_ids": ["memory-2"], "split_from": "old",
        },
    ]
    operations = wiki.page_operations(cfg, pages, run_id="run-split")
    redirect = next(
        operation for operation in operations
        if operation["target_memory_id"] == "wiki:old"
    )
    assert redirect["content"] == "MOVED TO [[new]]\n"
    page = redirect["ledger_after"]["topic_pages"][0]
    assert page["status"] == "redirected"
    assert page["redirect_to_slug"] == "new"
    assert page["source_memory_ids"] == ["memory-1"]
    assert wiki.validate_links(cfg, pages=[
        {"slug": operation["target_memory_id"][5:], "content": operation["content"]}
        for operation in operations
    ])["status"] == "VALIDATED"


def test_collector_skips_clean_cluster_and_persists_processed_cache(make_cfg):
    from mem0_adapter import ledger
    from mem0_adapter.dream import collector
    from mem0_adapter.provenance import Registry
    from conftest import seed_session_row

    cfg = make_cfg(config_json={"dream": {"enabled": True, "mode": "plan"}})
    q = FakeQdrantRest()
    for memory_id, vector in (("m1", [1.0, 0.0]), ("m2", [0.9, 0.1])):
        q.add_point(memory_id, {
            "user_id": cfg.user_id, "data": memory_id, "hash": memory_id,
            "updated_at": "2026-01-01", "rev": 1,
        }, vector)
    registry = Registry(Path(cfg.data_dir) / "provenance.db")
    seed_session_row(registry, cfg.machine_id, "session")
    for memory_id in ("m1", "m2"):
        registry.link_memory(memory_id, cfg.machine_id, "session", event_range=(0, 0), text_hash=memory_id)
    registry.con.execute("UPDATE sessions SET updated_at='2025-01-01T00:00:00Z' WHERE session_id='session'")
    registry.con.commit()
    led = ledger.open_ledger(cfg)
    try:
        first = collector.collect(cfg, qdrant=q, led=led, registries=[registry], run_started_at="2026-01-02T00:00:00Z")
        assert len(first.clusters) == 1
        key = first.cluster_keys[tuple(first.clusters[0])]
        led.con.execute(
            "INSERT INTO dream_cluster_cache(user_id,cluster_key,status,member_count,run_id,evaluated_at) "
            "VALUES(?,?,'CLEAN',2,'old','2026-01-01')", (cfg.user_id, key),
        )
        led.con.commit()
        second = collector.collect(cfg, qdrant=q, led=led, registries=[registry], run_started_at="2026-01-02T00:00:00Z")
        assert second.clusters == []
        assert second.clean_clusters == [["m1", "m2"]]
    finally:
        led.close()
        registry.close()


def test_stale_artifact_with_inactive_parent_is_archived(make_cfg):
    from mem0_adapter.dream import collector, runtime

    cfg = make_cfg(config_json={"dream": {"enabled": True, "mode": "plan"}})
    snapshot = collector.Snapshot(
        points={
            "artifact": {"id": "artifact", "classification": "dream", "payload": {
                "user_id": cfg.user_id, "origin": "dream", "data": "old artifact", "archived": False,
            }},
            "parent": {"id": "parent", "classification": "atomic", "payload": {
                "user_id": cfg.user_id, "data": "parent", "archived": True,
            }},
        },
        artifacts={"artifact": {"memory_id": "artifact", "dream_state": "active", "stale": 1}},
        lineage=[{"child_memory_id": "artifact", "parent_memory_id": "parent"}],
        refresh_queue=["artifact"],
        tokens={"artifact": {"hash": "h", "updated_at": "u", "rev": 1}},
    )
    result = runtime.execute(cfg, snapshot, run_id="run-refresh", no_llm=True, stages="5", qdrant=FakeQdrantRest())
    proposal = next(item for item in result["proposals"] if item["target_memory_id"] == "artifact")
    assert proposal["action_type"] == "ARCHIVE"
    assert proposal["fields"]["dream_state"] == "superseded"


def test_idle_volume_trigger_respects_configuration_and_interval(make_cfg):
    from mem0_adapter.dream import runctl

    cfg = make_cfg(config_json={"dream": {
        "enabled": True, "idle_trigger_enabled": True,
        "volume_trigger_count": 2, "min_interval_hours": 6,
    }})
    calls = []
    assert runctl.maybe_spawn_idle_run(cfg, adds=1, last_completed_at=None, spawn=lambda: calls.append(1)) is None
    assert runctl.maybe_spawn_idle_run(cfg, adds=2, last_completed_at="2099-01-01T00:00:00Z", spawn=lambda: calls.append(1)) is None
    result = runctl.maybe_spawn_idle_run(cfg, adds=2, last_completed_at="2020-01-01T00:00:00Z", spawn=lambda: calls.append(1))
    assert result["status"] == "spawned"
    assert calls == [1]


def test_dream_cli_is_registered():
    from mem0_adapter import __main__

    assert __main__._VERBS["dream"] == ("mem0_adapter.dream.cli", "main")


def test_validator_cas_only_applies_to_memory_targets(make_cfg):
    from mem0_adapter.dream import validator

    cfg = make_cfg()
    from mem0_adapter import payload_ops

    source = {"id": "source", "payload": {"user_id": cfg.user_id}}
    for target in ("orientation", "wiki:topic"):
        result = validator.validate_proposal(cfg, {
            "proposal_id": "index", "action_type": "INDEX_WRITE",
            "target_memory_id": target, "source_memory_ids": ["source"],
        }, snapshot={
            "points": {"source": source},
            "tokens": {"source": payload_ops.token(source["payload"])},
            "current_points": {"source": source},
        })
        assert result["status"] == "VALIDATED", result


def test_validator_distinguishes_new_artifacts_from_existing_memories(make_cfg):
    from mem0_adapter import payload_ops
    from mem0_adapter.dream import validator

    cfg = make_cfg()
    artifact_id = "12345678-1234-5678-1234-567812345678"
    parents = {
        f"parent-{index}": {"id": f"parent-{index}", "payload": {
            "user_id": cfg.user_id, "session_id": f"session-{index % 2}",
        }}
        for index in range(3)
    }
    proposal = {
        "proposal_id": "artifact", "action_type": "SYNTHESIS",
        "target_memory_id": artifact_id, "text": "A sufficiently long synthesized fact",
        "parents": list(parents), "categories": ["results"],
        "operations": [{"op_type": "QDRANT_INSERT", "insert_payload": {
            "categories": ["synthesized_knowledge", "results"],
            "source_memory_count": 3,
            "source_session_count": 2,
            "encounter_count": 2,
        }}],
    }
    parent_tokens = {
        memory_id: payload_ops.token(point["payload"])
        for memory_id, point in parents.items()
    }
    result = validator.validate_proposal(cfg, proposal, snapshot={
        "points": parents, "tokens": parent_tokens, "current_points": parents,
    })
    assert result["status"] == "VALIDATED", result

    memory_id = "87654321-4321-8765-4321-876543218765"
    token = payload_ops.token({"hash": "old", "updated_at": "old", "rev": 1})
    proposal.update({
        "action_type": "VERIFY", "target_memory_id": memory_id,
        "parents": [], "supporting_ids": [], "text": "", "categories": [], "operations": [],
    })
    snapshot = {
        "points": {memory_id: {"id": memory_id, "payload": {"user_id": cfg.user_id}}},
        "tokens": {memory_id: token},
        "current_points": {memory_id: {"id": memory_id, "payload": {
            "user_id": cfg.user_id, "hash": "new", "updated_at": "new", "rev": 2,
        }}},
    }
    result = validator.validate_proposal(cfg, proposal, snapshot=snapshot)
    assert result["status"] == "ABORTED_CAS"
    assert result["reject_reason"] == "cas-changed"

    del snapshot["tokens"][memory_id]
    result = validator.validate_proposal(cfg, proposal, snapshot=snapshot)
    assert result["status"] == "ABORTED_CAS"
    assert result["reject_reason"] == "cas-token-missing"


def _cluster_snapshot(cfg):
    from mem0_adapter.dream import collector

    snapshot = collector.Snapshot(
        points={
            memory_id: {
                "id": memory_id,
                "classification": "atomic",
                "payload": {
                    "user_id": cfg.user_id,
                    "data": memory_id,
                    "hash": memory_id,
                    "updated_at": "2026-01-01T00:00:00Z",
                    "rev": 1,
                },
            }
            for memory_id in ("a", "b", "c", "d")
        },
        vectors={
            "a": [1.0, 0.0], "b": [0.99, 0.01],
            "c": [0.0, 1.0], "d": [0.01, 0.99],
        },
        provenance={
            memory_id: {
                "memory_id": memory_id,
                "session_id": f"session-{memory_id}",
                "created_at": f"2026-01-0{index}T00:00:00Z",
                "updated_at": f"2026-01-0{index}T00:00:00Z",
            }
            for index, memory_id in enumerate(("a", "b", "c", "d"), 1)
        },
        verification_queue=["a", "b", "c", "d"],
    )
    return snapshot


def test_cluster_limit_defers_seeds_and_does_not_cache_unevaluated_clusters(make_cfg):
    from mem0_adapter import ledger
    from mem0_adapter.dream import collector, runctl
    from mem0_adapter.provenance import Registry

    cfg = make_cfg(config_json={"dream": {
        "tight_cosine_threshold": 0.9, "theme_cosine_threshold": 1.0,
        "session_cooldown_seconds": 1,
    }})
    q = FakeQdrantRest()
    registry = Registry(Path(cfg.data_dir) / "provenance.db")
    vectors = {
        "a": [1.0, 0.0], "b": [0.99, 0.01],
        "c": [0.0, 1.0], "d": [0.01, 0.99],
    }
    for index, memory_id in enumerate(("a", "b", "c", "d"), 1):
        stamp = f"2026-01-0{index}T00:00:00Z"
        q.add_point(memory_id, {
            "user_id": cfg.user_id, "data": memory_id, "hash": memory_id,
            "updated_at": stamp, "rev": 1,
        }, vectors[memory_id])
        session_id = f"session-{memory_id}"
        seed_session_row(registry, cfg.machine_id, session_id)
        registry.link_memory(memory_id, cfg.machine_id, session_id, event_range=(0, 0), text_hash=memory_id)
        registry.con.execute("UPDATE sessions SET updated_at='2025-12-01T00:00:00Z' WHERE session_id=?", (session_id,))
        registry.con.execute(
            "UPDATE memories SET created_at=?,updated_at=? WHERE memory_id=?", (stamp, stamp, memory_id)
        )
    registry.con.commit()
    led = ledger.open_ledger(cfg)
    try:
        snapshot = collector.collect(
            cfg, qdrant=q, led=led, registries=[registry],
            run_started_at="2026-01-02T00:00:00Z", limit_clusters=1,
        )
        assert len(snapshot.clusters) == 1
        assert len(snapshot.deferred_clusters) == 1
        assert snapshot.deferred_min_at == "2026-01-01T00:00:00Z"
        deferred_ids = {
            memory_id for cluster in snapshot.deferred_clusters for memory_id in cluster
        }
        assert deferred_ids
        expected_seed = min(
            snapshot.provenance[memory_id]["created_at"] for memory_id in deferred_ids
        )
        assert snapshot.deferred_min_at == expected_seed
        deferred_ids = {
            memory_id for cluster in snapshot.deferred_clusters for memory_id in cluster
        }
        assert not (deferred_ids & set(snapshot.verification_queue))
        assert set(snapshot.cluster_keys) == {
            tuple(cluster) for cluster in [*snapshot.clusters, *snapshot.deferred_clusters]
        }

        statuses = runctl._cache_statuses(snapshot, [])
        assert len(statuses) == 1
        runctl._persist_cluster_cache(led, "run-limit", snapshot, statuses)
        rows = led.con.execute(
            "SELECT cluster_key,status FROM dream_cluster_cache WHERE user_id=?", (cfg.user_id,)
        ).fetchall()
        assert len(rows) == 1
        assert rows[0][0] in statuses
    finally:
        led.close()
        registry.close()


@pytest.mark.parametrize("value", [True, False, 0, -1, 1.5, "1"])
def test_cluster_limit_rejects_non_positive_integer_values(make_cfg, value):
    from mem0_adapter import ledger
    from mem0_adapter.dream import collector

    cfg = make_cfg()
    led = ledger.open_ledger(cfg)
    try:
        with pytest.raises(ValueError, match="positive integer"):
            collector.collect(cfg, qdrant=FakeQdrantRest(), led=led, registries=[], limit_clusters=value)
    finally:
        led.close()


def test_watermark_boundary_retries_deferred_seed(make_cfg):
    from mem0_adapter import ledger
    from mem0_adapter.dream import collector
    from mem0_adapter.provenance import Registry

    cfg = make_cfg(config_json={"dream": {"session_cooldown_seconds": 1}})
    q = FakeQdrantRest()
    q.add_point("m1", {"user_id": cfg.user_id, "data": "m1", "hash": "h", "rev": 1})
    registry = Registry(Path(cfg.data_dir) / "provenance.db")
    seed_session_row(registry, cfg.machine_id, "session")
    registry.link_memory("m1", cfg.machine_id, "session", event_range=(0, 0), text_hash="h")
    registry.con.execute("UPDATE sessions SET updated_at='2026-01-01T00:00:00Z' WHERE session_id='session'")
    registry.con.execute("UPDATE memories SET created_at='2026-01-01T00:00:00Z',updated_at='2026-01-01T00:00:00Z' WHERE memory_id='m1'")
    registry.con.commit()
    led = ledger.open_ledger(cfg)
    try:
        led.con.execute(
            "INSERT INTO dream_checkpoints(user_id,pipeline_version,watermark_at,total_runs) VALUES(?,?,?,1)",
            (cfg.user_id, "3.0.0", "2026-01-01T00:00:00Z"),
        )
        led.con.commit()
        snapshot = collector.collect(
            cfg, qdrant=q, led=led, registries=[registry], run_started_at="2026-01-02T00:00:00Z"
        )
        assert "m1" in snapshot.verification_queue
    finally:
        led.close()
        registry.close()


def test_orient_only_writes_index_without_qdrant_snapshot(make_cfg, monkeypatch):
    from mem0_adapter import ledger, orientation
    from mem0_adapter.dream import runctl, resources, quiescence, committer

    cfg = make_cfg(config_json={"dream": {"enabled": True, "mode": "plan"}})
    monkeypatch.setattr(resources, "apply_process_limits", lambda _: None)
    monkeypatch.setattr(resources, "check", lambda _: None)
    monkeypatch.setattr(quiescence, "check", lambda *args: None)
    monkeypatch.setattr(committer, "reconcile_runs", lambda *args, **kwargs: {"status": "OK"})
    q = FakeQdrantRest()
    result = runctl.run(cfg, orient_only=True, no_llm=True, qdrant=q)
    assert result["status"] == "COMPLETED"
    assert orientation.index_path(cfg).is_file()
    assert q.snapshot_calls == 0
    led = ledger.open_ledger(cfg)
    try:
        assert led.con.execute("SELECT mode FROM dream_runs").fetchone()[0] == "orient"
        assert led.con.execute("SELECT op_type FROM dream_journal").fetchone()[0] == "INDEX_WRITE"
    finally:
        led.close()


def test_wiki_source_cas_rejects_changed_parent(make_cfg):
    from mem0_adapter import payload_ops
    from mem0_adapter.dream import validator

    cfg = make_cfg()
    source = {"id": "source", "payload": {"user_id": cfg.user_id, "hash": "new", "updated_at": "new", "rev": 2}}
    old_token = payload_ops.token({"hash": "old", "updated_at": "old", "rev": 1})
    result = validator.validate_proposal(cfg, {
        "proposal_id": "wiki", "action_type": "INDEX_WRITE",
        "target_memory_id": "wiki:topic", "source_memory_ids": ["source"],
    }, snapshot={
        "points": {"source": source},
        "tokens": {"source": old_token},
        "current_points": {"source": source},
    })
    assert result["status"] == "ABORTED_CAS"
    assert result["reject_reason"] == "cas-changed"
