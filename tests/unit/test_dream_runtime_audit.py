"""Regression tests for the audited Dream runtime implementations."""
from __future__ import annotations

import json
import sys
import time
import types
from pathlib import Path

import pytest
from pydantic import BaseModel

ROOT = Path(__file__).resolve().parents[2]
for _p in (ROOT / "adapter", ROOT / "adapter" / "core"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from conftest import FakeMemory, FakeQdrantRest, seed_session_row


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


def test_cluster_key_changes_only_with_stable_member_state(make_cfg):
    from mem0_adapter.dream import collector

    cfg = make_cfg()
    member = {"memory_id": "m", "hash": "h", "dream_state": "active", "encounter_count": 1}

    def key(value):
        return collector.cluster_key(
            cfg, pipeline_version="3", prompt_version="1", fast_model="f", smart_model="s",
            members=[value],
        )

    original = key(member)
    assert key({**member, "encounter_count": 2}) == original
    for field, value in (
        ("categories", ["workflows"]), ("epistemic_status", "transcript_verified"),
        ("tags", ["tag"]),
    ):
        assert key({**member, field: value}) == original, field
    for field, value in (
        ("project_id", "project"), ("session_id", "session"),
        ("origin", "capture"), ("verbatim", True), ("hash", "other"),
        ("dream_state", "archived"), ("memory_id", "other"),
    ):
        assert key({**member, field: value}) != original, field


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
    memory = FakeMemory(q)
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
        }], qdrant=q, memory_factory=lambda: memory, run_started_at="2026-01-01T00:00:00Z")
        assert result["status"] == "COMPLETED"
        assert committer.artifact_id("p1") in q.points
        assert memory.vector_store.insert_calls
        assert led.con.execute("SELECT status FROM dream_journal").fetchone()[0] == "APPLIED"
    finally:
        led.close()


def test_rollback_refuses_later_completed_writer(make_cfg):
    from mem0_adapter import ledger
    from mem0_adapter.dream import committer

    cfg = make_cfg()
    led = ledger.open_ledger(cfg)
    # P5-2: only a run that started strictly later is a blocker. Equal start
    # times are not "later" for each other.
    for run_id, status, started_at in (
        ("old", "COMPLETED", "2026-01-01T00:00:00Z"),
        ("new", "COMPLETED", "2026-01-02T00:00:00Z"),
    ):
        led.con.execute(
            "INSERT INTO dream_runs(run_id,user_id,trigger,mode,pipeline_version,prompt_version,status,data_dir,started_at,heartbeat_at) "
            "VALUES(?,?,'cli','apply','3','1',?,?,?,?)",
            (run_id, cfg.user_id, status, str(cfg.data_dir), started_at, started_at),
        )
        led.con.execute(
            "INSERT INTO dream_journal(user_id,run_id,seq,op_type,target_memory_id,status) VALUES(?,?,1,'QDRANT_PATCH','m', 'APPLIED')",
            (cfg.user_id, run_id),
        )
    led.con.commit()
    try:
        result = committer.rollback_run(cfg, led, "old", qdrant=FakeQdrantRest())
        assert result["status"] == "REFUSED"
        assert result["later_runs"] == ["new"]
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
        assert second.cached_cluster_count == 1
        q.points["m1"]["hash"] = "changed"
        third = collector.collect(cfg, qdrant=q, led=led, registries=[registry], run_started_at="2026-01-02T00:00:00Z")
        assert third.clusters == [["m1", "m2"]]
        assert third.cached_cluster_count == 0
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


def test_fix_f3_idle_run_command_uses_configured_python_and_data_dir(make_cfg):
    from mem0_adapter.dream import runctl

    cfg = make_cfg(config_json={"dream": {"enabled": True}})
    assert runctl.idle_run_command(cfg) == [
        str(cfg.python_exe), "-m", "mem0_adapter", "dream", "run",
        "--trigger", "idle", "--delay", "900", "--data-dir", str(cfg.data_dir),
    ]


def test_fix_f3_idle_spawn_uses_detached_process_and_lock_guard(make_cfg, monkeypatch):
    import subprocess
    from mem0_adapter import locks
    from mem0_adapter.dream import runctl

    cfg = make_cfg(config_json={"dream": {
        "enabled": True, "idle_trigger_enabled": True, "volume_trigger_count": 1,
    }})
    calls = []
    monkeypatch.setattr(subprocess, "Popen", lambda *args, **kwargs: calls.append((args, kwargs)))
    monkeypatch.setattr(runctl.os, "name", "nt")
    monkeypatch.setattr(subprocess, "DETACHED_PROCESS", 8, raising=False)
    monkeypatch.setattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 512, raising=False)
    monkeypatch.setattr(subprocess, "STARTF_USESHOWWINDOW", 1, raising=False)
    monkeypatch.setattr(subprocess, "SW_HIDE", 0, raising=False)
    result = runctl.maybe_spawn_idle_run(cfg, adds=1, last_completed_at=None)
    assert result["status"] == "spawned"
    assert len(calls) == 1
    args, kwargs = calls[0]
    assert args[0] == runctl.idle_run_command(cfg)
    assert kwargs["cwd"] == str(Path(runctl.__file__).resolve().parent.parent)
    assert kwargs["stdin"] == subprocess.DEVNULL
    assert kwargs["stdout"] == subprocess.DEVNULL
    assert kwargs["stderr"] == subprocess.DEVNULL
    assert kwargs["creationflags"] == 8 | 512
    assert kwargs["startupinfo"].dwFlags == 1
    assert kwargs["startupinfo"].wShowWindow == 0

    with locks.dream_lock(cfg):
        assert runctl.maybe_spawn_idle_run(cfg, adds=1, last_completed_at=None) == {
            "status": "skipped", "reason": "already-running",
        }
    assert len(calls) == 1


def test_fix_f3_idle_spawn_os_error_is_reported(make_cfg, monkeypatch):
    import subprocess
    from mem0_adapter.dream import runctl

    cfg = make_cfg(config_json={"dream": {
        "enabled": True, "idle_trigger_enabled": True, "volume_trigger_count": 1,
    }})
    monkeypatch.setattr(subprocess, "Popen", lambda *args, **kwargs: (_ for _ in ()).throw(OSError("spawn denied")))
    result = runctl.maybe_spawn_idle_run(cfg, adds=1, last_completed_at=None)
    assert result == {"status": "error", "reason": "spawn denied"}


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


def test_cluster_limit_defers_without_pinning_or_caching_unevaluated_clusters(make_cfg):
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
        assert snapshot.deferred_min_at is None
        deferred_ids = {
            memory_id for cluster in snapshot.deferred_clusters for memory_id in cluster
        }
        assert deferred_ids
        assert deferred_ids <= set(snapshot.verification_queue)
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


def _run_p4_9(make_cfg, monkeypatch, **run_options):
    from mem0_adapter.dream import collector, runctl, resources, quiescence, committer

    cfg = make_cfg(config_json={"dream": {
        "enabled": True, "mode": "apply", "orientation_enabled": False,
        "wiki_enabled": False,
    }})
    monkeypatch.setattr(resources, "apply_process_limits", lambda _: None)
    monkeypatch.setattr(resources, "check", lambda _: None)
    monkeypatch.setattr(quiescence, "check", lambda *args: None)
    monkeypatch.setattr(committer, "reconcile_runs", lambda *args, **kwargs: {"status": "OK"})
    snapshot = collector.Snapshot()

    class Collector:
        @staticmethod
        def collect(*args, **kwargs):
            return snapshot

    result = runctl.run(
        cfg, force=True, qdrant=FakeQdrantRest(), collector=Collector,
        no_llm=True, **run_options,
    )
    return cfg, result


def test_p4_9_default_apply_with_orientation_disabled_skips_stage_7b(make_cfg, monkeypatch):
    from mem0_adapter import ledger, orientation

    cfg, result = _run_p4_9(make_cfg, monkeypatch)
    assert result["status"] == "COMPLETED"
    assert not any(proposal.get("stage") == "7B" for proposal in result["proposals"])
    assert not orientation.index_path(cfg).exists()
    led = ledger.open_ledger(cfg)
    try:
        assert led.con.execute("SELECT op_type FROM dream_journal").fetchall() == []
    finally:
        led.close()


@pytest.mark.parametrize("run_options", [{"orient_only": True}, {"stages": "7B"}])
def test_p4_9_explicit_orientation_requests_write_index_with_flag_disabled(
    make_cfg, monkeypatch, run_options
):
    from mem0_adapter import ledger, orientation

    cfg, result = _run_p4_9(make_cfg, monkeypatch, **run_options)
    assert result["status"] == "COMPLETED"
    assert any(
        proposal.get("stage") == "7B" and proposal.get("action_type") == "ORIENTATION"
        for proposal in result["proposals"]
    )
    assert orientation.index_path(cfg).is_file()
    led = ledger.open_ledger(cfg)
    try:
        assert led.con.execute("SELECT op_type FROM dream_journal").fetchall() == [("INDEX_WRITE",)]
    finally:
        led.close()


def _qdrant_for_snapshot(snapshot):
    qdrant = FakeQdrantRest()
    for memory_id, point in snapshot.points.items():
        qdrant.add_point(memory_id, point["payload"], snapshot.vectors.get(memory_id))
    return qdrant


def _recall_snapshot(cfg, archive_path):
    from mem0_adapter.dream import collector
    from mem0_adapter import payload_ops

    point = {
        "id": "memory-1", "classification": "atomic",
        "payload": {
            "user_id": cfg.user_id, "data": "Use port 6333 and config.json",
            "hash": "h", "updated_at": "2026-01-01", "rev": 1,
            "session_start": "2026-12-13T10:00:00Z",
        },
    }
    return collector.Snapshot(
        points={"memory-1": point},
        tokens={"memory-1": payload_ops.token(point["payload"])},
        provenance={"memory-1": {
            "memory_id": "memory-1", "machine_id": cfg.machine_id,
            "session_id": "origin", "session_start": "2026-01-01T00:00:00Z",
            "created_at": "2026-01-01T00:00:00Z",
        }},
        sessions=[{
            "session_id": "recall-session", "machine_id": cfg.machine_id,
            "data_dir": str(cfg.data_dir), "session_start": "2026-12-13T10:00:00Z",
            "archive_path": str(archive_path), "parser": "copilot-events",
        }],
        recall_queue=[{
            "memory_id": "memory-1", "session_id": "recall-session",
            "data_dir": str(cfg.data_dir), "injected_at": "2026-12-13T10:00:04Z",
        }],
    )


def _recall_archive(cfg, tmp_path, text="Use port 6333 after injection"):
    from conftest import CopilotTranscript

    transcript = CopilotTranscript(tmp_path / "recall", "recall-session")
    transcript.user(text)
    archive = Path(cfg.data_dir) / "archive" / cfg.machine_id / "recall-session" / "events.jsonl"
    archive.parent.mkdir(parents=True, exist_ok=True)
    archive.write_bytes(transcript.bytes)
    return archive


def test_recall_prefilter_ignores_context_without_shared_entities(make_cfg, tmp_path, monkeypatch):
    from mem0_adapter.dream import collector, runtime

    cfg = make_cfg()
    archive = _recall_archive(cfg, tmp_path, "unrelated prose without technical tokens")
    snapshot = _recall_snapshot(cfg, archive)
    calls = []

    class Client:
        def call(self, *args, **kwargs):
            calls.append(args)
            raise AssertionError("pre-filter must not call the LLM")

    result = runtime.execute(
        cfg, snapshot, run_id="recall-filter", stages="2B", qdrant=_qdrant_for_snapshot(snapshot),
        llm_factory=lambda tier: Client(),
    )
    assert calls == []
    assert [item["action_type"] for item in result["proposals"]] == ["RECALL_IGNORED"]
    assert result["proposals"][0]["stage"] == "2A"


def test_recall_verified_requires_matching_quote_and_deduplicates_sessions(make_cfg, tmp_path):
    from mem0_adapter.dream import collector, models, runtime

    cfg = make_cfg()
    archive = _recall_archive(cfg, tmp_path)
    snapshot = _recall_snapshot(cfg, archive)
    snapshot.recall_queue.append(dict(snapshot.recall_queue[0]))
    calls = []

    class Client:
        def call(self, model, **kwargs):
            calls.append((model, kwargs))
            return models.RecallVerdict(
                memory_id="memory-1", session_id="recall-session", applied=True,
                evidence_quote="Use port 6333 after injection", confidence=0.9,
            ), {"applied": True}

    result = runtime.execute(
        cfg, snapshot, run_id="recall-verified", stages="2B", qdrant=_qdrant_for_snapshot(snapshot),
        llm_factory=lambda tier: Client(),
    )
    assert len(calls) == 1
    proposal = next(item for item in result["proposals"] if item["action_type"] == "LEDGER_ONLY")
    assert proposal["validation"]["status"] == "VALIDATED"
    assert result["operations"]
    assert proposal["stage"] == "2B"
    assert proposal["fields"]["encounter_count"] == 2
    encounter = proposal["operations"][0]["ledger_after"]["encounters"][0]
    assert encounter["seen_at"] == "2026-12-13T10:00:00Z"
    assert encounter["source"] == "recall_verified"
    assert encounter["counted"] is True


def test_recall_unreadable_archive_cannot_verify_encounter(make_cfg, tmp_path):
    from mem0_adapter.dream import runtime

    cfg = make_cfg()
    snapshot = _recall_snapshot(cfg, tmp_path / "missing")

    calls = []

    class Client:
        def call(self, model, **kwargs):
            calls.append((model, kwargs))
            return models.RecallVerdict(
                memory_id="memory-1", session_id="recall-session", applied=True,
                evidence_quote="unavailable context cannot ground this", confidence=0.9,
            ), {}

    result = runtime.execute(
        cfg, snapshot, run_id="recall-unreadable", stages="2B", qdrant=_qdrant_for_snapshot(snapshot),
        llm_factory=lambda tier: Client(),
    )
    assert len(calls) == 1
    assert calls[0][1]["user"].find("context_unavailable") >= 0
    assert result["proposals"] == []
    assert result["operations"] == []


def test_transcript_verdict_must_match_requested_memory(make_cfg, monkeypatch):
    from mem0_adapter.dream import models, runtime

    cfg = make_cfg()
    snapshot = _triage_snapshot(cfg)
    snapshot.verification_queue = ["old"]
    monkeypatch.setattr(runtime, "_slice", lambda run, memory_id: {"text": "exit code 2", "truncated_tool_lines": set()})

    class Client:
        def __init__(self, tier):
            self.tier = tier

        def call(self, model, **kwargs):
            if model is models.ClusterTriage:
                return models.ClusterTriage(findings=[]), {}
            return models.TranscriptVerdict(
                memory_id="new", verdict="CONTRADICTED_NO_FIX",
                evidence_quote="exit code 2", confidence=0.9, rationale="wrong id",
            ), {}

    result = runtime.execute(
        cfg, snapshot, run_id="verdict-wrong-id", stages="2B", qdrant=_qdrant_for_snapshot(snapshot),
        llm_factory=Client,
    )
    assert not [item for item in result["proposals"] if item["action_type"] == "QUARANTINE"]


def test_recall_rejects_missing_or_outside_evidence_and_existing_counted_pair(make_cfg, tmp_path):
    from mem0_adapter.dream import collector, models, runtime

    cfg = make_cfg()
    archive = _recall_archive(cfg, tmp_path)
    for quote in (None, "not present in the transcript"):
        snapshot = _recall_snapshot(cfg, archive)

        class Client:
            def call(self, model, **kwargs):
                return models.RecallVerdict(
                    memory_id="memory-1", session_id="recall-session", applied=True,
                    evidence_quote=quote, confidence=0.9,
                ), {}

        result = runtime.execute(
            cfg, snapshot, run_id="recall-invalid", stages="2B", qdrant=_qdrant_for_snapshot(snapshot),
            llm_factory=lambda tier: Client(),
        )
        assert not [item for item in result["proposals"] if item["action_type"] == "LEDGER_ONLY"]

    snapshot = _recall_snapshot(cfg, archive)
    snapshot.encounters = [{
        "memory_id": "memory-1", "machine_id": cfg.machine_id,
        "session_id": "recall-session", "encounter_source": "recall_observed", "counted": True,
    }]

    calls = []

    class Client:
        def call(self, model, **kwargs):
            calls.append((model, kwargs))
            raise AssertionError("counted pair must not be reviewed again")

    result = runtime.execute(
        cfg, snapshot, run_id="recall-existing", stages="2B", qdrant=_qdrant_for_snapshot(snapshot),
        llm_factory=lambda tier: Client(),
    )
    assert calls == []
    assert result["proposals"] == []


def _triage_snapshot(cfg):
    from mem0_adapter.dream import collector
    from mem0_adapter import payload_ops

    points = {}
    provenance = {}
    tokens = {}
    for memory_id, text, created in (
        ("old", "Use port 6333 because the old service requires it", "2026-01-01T00:00:00Z"),
        ("new", "Use port 6334 because the new service requires it", "2026-02-01T00:00:00Z"),
    ):
        payload = {
            "user_id": cfg.user_id, "data": text, "hash": memory_id,
            "updated_at": created, "rev": 1,
        }
        points[memory_id] = {"id": memory_id, "classification": "atomic", "payload": payload}
        provenance[memory_id] = {
            "memory_id": memory_id, "session_id": f"session-{memory_id}",
            "session_start": created, "created_at": created,
        }
        tokens[memory_id] = payload_ops.token(payload)
    return collector.Snapshot(
        points=points, provenance=provenance, tokens=tokens,
        vectors={"old": [1.0, 0.0], "new": [0.99, 0.01]},
        clusters=[["old", "new"]], cluster_keys={("old", "new"): "cluster-key"},
    )


def _consolidation_snapshot(cfg):
    from mem0_adapter import payload_ops

    snapshot = _triage_snapshot(cfg)
    for memory_id in ("old", "new"):
        payload = snapshot.points[memory_id]["payload"]
        payload["data"] = "Use port 6333 because the service requires it"
        payload["hash"] = memory_id
        snapshot.tokens[memory_id] = payload_ops.token(payload)
    snapshot.vectors = {"old": [1.0, 0.0], "new": [0.9, 0.435889894354]}
    return snapshot


def test_stage_2c_replaces_low_confidence_finding_with_slices(make_cfg, monkeypatch):
    from mem0_adapter.dream import models, runtime

    cfg = make_cfg()
    snapshot = _triage_snapshot(cfg)
    calls = []

    def slice_for(run, memory_id):
        return {"text": f"evidence for {memory_id}", "truncated_tool_lines": set()}

    monkeypatch.setattr(runtime, "_slice", slice_for)

    class Client:
        def __init__(self, tier):
            self.tier = tier

        def call(self, model, **kwargs):
            calls.append((self.tier, kwargs["user"]))
            if self.tier == "fast":
                return models.ClusterTriage(findings=[models.ClusterFinding(
                    type="TEMPORAL_SUPERSESSION", member_ids=["old", "new"],
                    older_id="old", newer_id="new", confidence=0.4, rationale="fast",
                )]), {"fast": True}
            assert "evidence for old" in kwargs["user"]
            assert "evidence for new" in kwargs["user"]
            return models.ClusterTriage(findings=[models.ClusterFinding(
                type="SCOPE_DIFFERENCE", member_ids=["old", "new"],
                scope_qualifiers={"old": "linux", "new": "windows"},
                confidence=0.95, rationale="smart",
            )]), {"smart": True}

    result = runtime.execute(
        cfg, snapshot, run_id="triage-smart", stages="2C", qdrant=_qdrant_for_snapshot(snapshot),
        llm_factory=Client,
    )
    assert [tier for tier, _ in calls] == ["fast", "smart"]
    proposals = [item for item in result["proposals"] if item["action_type"] == "SCOPE"]
    assert len(proposals) == 2
    assert all(item["validation"]["status"] == "VALIDATED" for item in proposals)
    assert len(result["operations"]) == 2
    assert {item["stage"] for item in proposals} == {"2C"}
    assert {item["fields"]["scope_qualifier"] for item in proposals} == {"linux", "windows"}
    assert not [item for item in result["proposals"] if item["action_type"] == "SUPERSEDE"]
    for proposal in proposals:
        edge = proposal["operations"][0]["ledger_after"]["edges"][0]
        assert edge["relation"] == "contradicts"
        assert edge["scope_qualifier"] == proposal["fields"]["scope_qualifier"]


def test_stage_2c_failed_reask_does_not_apply_fast_contradiction(make_cfg, monkeypatch):
    from mem0_adapter.dream import models, runtime

    cfg = make_cfg()
    snapshot = _triage_snapshot(cfg)
    monkeypatch.setattr(runtime, "_slice", lambda run, memory_id: {"text": memory_id, "truncated_tool_lines": set()})

    class Client:
        def __init__(self, tier):
            self.tier = tier

        def call(self, model, **kwargs):
            if self.tier == "fast":
                return models.ClusterTriage(findings=[models.ClusterFinding(
                    type="CONTRADICTION_ERROR", member_ids=["old", "new"],
                    confidence=0.4, rationale="fast",
                )]), {}
            return None

    result = runtime.execute(
        cfg, snapshot, run_id="triage-failed", stages="2C", qdrant=_qdrant_for_snapshot(snapshot),
        llm_factory=Client,
    )
    assert not [item for item in result["proposals"] if item["action_type"] == "LEDGER_ONLY"]


@pytest.mark.parametrize("failure", ["invalid-ids", "missing-slices"])
def test_stage_2c_unavailable_reask_suppresses_fast_contradiction(make_cfg, monkeypatch, failure):
    from mem0_adapter.dream import models, runtime

    cfg = make_cfg()
    snapshot = _triage_snapshot(cfg)
    if failure == "missing-slices":
        monkeypatch.setattr(runtime, "_slice", lambda run, memory_id: {"text": "", "reason": "no-span"})
    else:
        monkeypatch.setattr(runtime, "_slice", lambda run, memory_id: {"text": memory_id, "truncated_tool_lines": set()})

    class Client:
        def __init__(self, tier):
            self.tier = tier

        def call(self, model, **kwargs):
            if self.tier == "fast":
                return models.ClusterTriage(findings=[models.ClusterFinding(
                    type="CONTRADICTION_ERROR",
                    member_ids=["old", "missing"] if failure == "invalid-ids" else ["old", "new"],
                    confidence=0.4, rationale="fast",
                )]), {}
            raise AssertionError("an invalid finding cannot be re-asked")

    result = runtime.execute(
        cfg, snapshot, run_id=f"triage-{failure}", stages="2C", qdrant=_qdrant_for_snapshot(snapshot),
        llm_factory=Client,
    )
    assert not [item for item in result["proposals"] if item["action_type"] == "LEDGER_ONLY"]


def test_stage_3_requires_triage_finding_when_stage_2b_is_disabled(make_cfg):
    from mem0_adapter.dream import models, runtime

    cfg = make_cfg()
    snapshot = _consolidation_snapshot(cfg)
    calls = []

    class Client:
        def call(self, model, **kwargs):
            calls.append(model)
            return models.ConsolidationProposal(
                outcome="WINNER", source_ids=["old", "new"], winner_id="old",
                archive_ids=["new"],
            ), {}

    result = runtime.execute(
        cfg, snapshot, run_id="consolidation-without-triage", stages="3",
        qdrant=_qdrant_for_snapshot(snapshot), llm_factory=lambda tier: Client(),
    )
    assert calls == []
    assert result["proposals"] == []


def test_stage_3_consolidates_only_cluster_handed_off_by_triage(make_cfg, monkeypatch):
    from mem0_adapter.dream import models, runtime

    cfg = make_cfg()
    snapshot = _consolidation_snapshot(cfg)
    monkeypatch.setattr(runtime, "_slice", lambda run, memory_id: {"text": memory_id, "truncated_tool_lines": set()})
    calls = []

    class Client:
        def __init__(self, tier):
            self.tier = tier

        def call(self, model, **kwargs):
            calls.append((self.tier, model))
            if model is models.ClusterTriage:
                return models.ClusterTriage(findings=[models.ClusterFinding(
                    type="SEMANTIC_DUP", member_ids=["old", "new"], confidence=0.9, rationale="duplicate",
                )]), {}
            return models.ConsolidationProposal(
                outcome="WINNER", source_ids=["old", "new"], winner_id="old", archive_ids=["new"],
            ), {}

    result = runtime.execute(
        cfg, snapshot, run_id="consolidation-after-triage", stages="2B,3",
        qdrant=_qdrant_for_snapshot(snapshot), llm_factory=Client,
    )
    assert [model for _, model in calls] == [models.ClusterTriage, models.ConsolidationProposal]
    proposal = next(item for item in result["proposals"] if item["action_type"] == "DEDUPE")
    assert proposal["validation"]["status"] == "VALIDATED"
    assert result["operations"]


def test_stage_3_merge_keeps_sources_active_when_none_are_archive_eligible(make_cfg, monkeypatch):
    from mem0_adapter.dream import models, runtime

    cfg = make_cfg()
    snapshot = _consolidation_snapshot(cfg)
    for memory_id in ("old", "new"):
        snapshot.points[memory_id]["payload"]["data"] = (
            "Use port 6333 because the service requires it with ALPHA BETA GAMMA"
        )
        snapshot.tokens[memory_id] = __import__(
            "mem0_adapter.payload_ops", fromlist=["token"]
        ).token(snapshot.points[memory_id]["payload"])
    monkeypatch.setattr(runtime, "_slice", lambda run, memory_id: {"text": memory_id, "truncated_tool_lines": set()})

    class Client:
        def __init__(self, tier):
            self.tier = tier

        def call(self, model, **kwargs):
            if model is models.ClusterTriage:
                return models.ClusterTriage(findings=[models.ClusterFinding(
                    type="FRAGMENTS", member_ids=["old", "new"], confidence=0.9, rationale="fragments",
                )]), {}
            proposal = models.ConsolidationProposal(
                outcome="MERGE", source_ids=["old", "new"],
                text="Use port 6333 because the service requires it with ALPHA BETA GAMMA",
                archive_ids=["old", "new"], categories=["project_knowledge"],
            )
            return proposal, proposal.model_dump()

    result = runtime.execute(
        cfg, snapshot, run_id="consolidation-no-archive", stages="2B,3",
        qdrant=_qdrant_for_snapshot(snapshot), llm_factory=Client,
    )
    proposal = next(item for item in result["proposals"] if item["action_type"] == "CONSOLIDATION")
    assert proposal["validation"]["status"] == "VALIDATED"
    assert [item["action_type"] for item in result["proposals"]] == ["CONSOLIDATION"]
    assert len(result["operations"]) == 1
    assert result["operations"][0]["op_type"] == "QDRANT_INSERT"


def test_temporal_supersession_requires_newer_session_and_writes_edge(make_cfg, monkeypatch):
    from mem0_adapter.dream import models, runtime

    cfg = make_cfg()
    snapshot = _triage_snapshot(cfg)
    monkeypatch.setattr(runtime, "_slice", lambda run, memory_id: {"text": memory_id, "truncated_tool_lines": set()})

    class Client:
        def __init__(self, tier):
            self.tier = tier

        def call(self, model, **kwargs):
            return models.ClusterTriage(findings=[models.ClusterFinding(
                type="TEMPORAL_SUPERSESSION", member_ids=["old", "new"],
                older_id="old", newer_id="new", confidence=0.9, rationale="temporal",
            )]), {}

    result = runtime.execute(
        cfg, snapshot, run_id="triage-temporal", stages="2B", qdrant=_qdrant_for_snapshot(snapshot),
        llm_factory=Client,
    )
    proposal = next(item for item in result["proposals"] if item["action_type"] == "SUPERSEDE")
    assert proposal["validation"]["status"] == "VALIDATED"
    assert result["operations"]
    assert proposal["stage"] == "2B"
    assert proposal["fields"]["valid_until"] == "2026-02-01T00:00:00Z"
    edge = proposal["operations"][0]["ledger_after"]["edges"][0]
    assert edge == {"src_memory_id": "new", "relation": "supersedes", "dst_memory_id": "old"}

    snapshot.provenance["new"]["session_start"] = "2025-01-01T00:00:00Z"
    result = runtime.execute(
        cfg, snapshot, run_id="triage-reversed", stages="2B", qdrant=_qdrant_for_snapshot(snapshot),
        llm_factory=Client,
    )
    assert not [item for item in result["proposals"] if item["action_type"] == "SUPERSEDE"]


def test_unresolved_conflict_is_ledger_only_and_shared(make_cfg, monkeypatch):
    from mem0_adapter.dream import models, runtime

    cfg = make_cfg()
    snapshot = _triage_snapshot(cfg)
    monkeypatch.setattr(runtime, "_slice", lambda run, memory_id: {"text": memory_id, "truncated_tool_lines": set()})

    class Client:
        def __init__(self, tier):
            self.tier = tier

        def call(self, model, **kwargs):
            return models.ClusterTriage(findings=[models.ClusterFinding(
                type="UNRESOLVED_CONFLICT", member_ids=["old", "new"],
                confidence=0.9, rationale="unresolved",
            )]), {}

    result = runtime.execute(
        cfg, snapshot, run_id="triage-unresolved", stages="2B", qdrant=_qdrant_for_snapshot(snapshot),
        llm_factory=Client,
    )
    proposals = [item for item in result["proposals"] if item["action_type"] == "LEDGER_ONLY"]
    assert len(proposals) == 2
    assert all(item["validation"]["status"] == "VALIDATED" for item in proposals)
    assert len(result["operations"]) == 2
    assert len({item["fields"]["conflict_group_id"] for item in proposals}) == 1
    assert all(item["operations"][0]["op_type"] == "LEDGER_ONLY" for item in proposals)
    assert all("conflict_group_id" in item["operations"][0]["ledger_after"]["memory_state"] for item in proposals)


def test_ambiguous_memories_are_excluded_from_later_stages(make_cfg, monkeypatch):
    from mem0_adapter.dream import models, runtime

    cfg = make_cfg()
    snapshot = _triage_snapshot(cfg)
    snapshot.points["old"]["payload"]["data"] = "it"
    snapshot.tokens["old"] = __import__("mem0_adapter.payload_ops", fromlist=["token"]).token(
        snapshot.points["old"]["payload"]
    )
    monkeypatch.setattr(runtime, "_slice", lambda run, memory_id: {"text": memory_id, "truncated_tool_lines": set()})

    calls = []

    class Client:
        def __init__(self, tier):
            self.tier = tier

        def call(self, model, **kwargs):
            calls.append((self.tier, model, kwargs))
            raise AssertionError("ambiguous memory must not reach later LLM stages")

    result = runtime.execute(
        cfg, snapshot, run_id="ambiguous-excluded", stages="2,3,4,5", qdrant=_qdrant_for_snapshot(snapshot),
        llm_factory=Client,
    )
    assert calls == []
    assert [item["action_type"] for item in result["proposals"]] == ["AMBIGUOUS"]
    assert result["proposals"][0]["target_memory_id"] == "old"


def test_conflicting_duplicate_is_not_auto_merged_or_consolidated(make_cfg, monkeypatch):
    from mem0_adapter.dream import models, runtime

    cfg = make_cfg()
    snapshot = _triage_snapshot(cfg)
    snapshot.points["old"]["payload"]["hash"] = "same"
    snapshot.points["new"]["payload"]["hash"] = "same"
    monkeypatch.setattr(runtime, "_slice", lambda run, memory_id: {"text": memory_id, "truncated_tool_lines": set()})

    calls = []

    class Client:
        def __init__(self, tier):
            self.tier = tier

        def call(self, model, **kwargs):
            calls.append((self.tier, model, kwargs))
            if self.tier == "fast":
                return models.ClusterTriage(findings=[models.ClusterFinding(
                    type="DISTINCT", member_ids=["old", "new"], confidence=0.9, rationale="distinct",
                )]), {}
            raise AssertionError("conflicting pair must not be consolidated")

    result = runtime.execute(
        cfg, snapshot, run_id="conflict-not-merged", stages="2,3", qdrant=_qdrant_for_snapshot(snapshot),
        llm_factory=Client,
    )
    assert [tier for tier, _, _ in calls] == ["fast"]
    assert not [item for item in result["proposals"] if item["action_type"] in ("DEDUPE", "CONSOLIDATION", "ARCHIVE")]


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


def _runner_for_error_tests(make_cfg, client, events=None):
    from mem0_adapter.dream import collector, runtime

    cfg = make_cfg(config_json={"dream": {"enabled": True}})
    runner = runtime._Runner(
        cfg, collector.Snapshot(), "run-errors", no_llm=False, stages=None,
        started=time.monotonic(), llm_factory=lambda _tier: client, memory_factory=None,
        log=lambda event, **fields: events.append((event, fields)) if events is not None else None,
    )
    return runner


def test_runner_disables_auth_tier_and_sanitizes_errors(make_cfg):
    from mem0_adapter import llm_provider
    from mem0_adapter.dream import models

    marker = "private-memory-marker"
    secret = "api_key=super-secret-value"
    calls = []
    events = []

    class Client:
        def call(self, model, **kwargs):
            calls.append(model)
            raise llm_provider.LLMProviderError(
                f"{marker} {secret} " + "x" * 400, reason="llm-auth",
            )

    runner = _runner_for_error_tests(make_cfg, Client(), events)
    for index in range(5):
        assert runner.call(
            "smart", models.OrientationProposal, [{"text": marker}],
            "7B", f"unit-{index}", prompt_key="7B.orientation",
        ) is None
    assert len(calls) == 1
    assert runner.partial is True
    assert len([event for event, _ in events if event == "llm_tier_disabled"]) == 1
    persisted = json.dumps(runner.errors) + json.dumps(events)
    assert marker not in persisted
    assert secret not in persisted
    assert all(len(item["error"]) <= 300 for item in runner.errors)


def test_run_partial_summary_contains_sanitized_errors(make_cfg, monkeypatch):
    from mem0_adapter import ledger, llm_provider
    from mem0_adapter.dream import collector, models, runctl, resources, quiescence, committer

    marker = "private-summary-marker"
    cfg = make_cfg(config_json={"dream": {"enabled": True, "mode": "apply"}})
    monkeypatch.setattr(resources, "apply_process_limits", lambda _: None)
    monkeypatch.setattr(resources, "check", lambda _: None)
    monkeypatch.setattr(quiescence, "check", lambda *args: None)
    monkeypatch.setattr(committer, "reconcile_runs", lambda *args, **kwargs: {"status": "OK"})
    snapshot = collector.Snapshot()

    class Collector:
        @staticmethod
        def collect(*args, **kwargs):
            return snapshot

    class Client:
        def call(self, model, **kwargs):
            raise llm_provider.LLMProviderError(
                f"{marker} api_key=super-secret-value", reason="llm-auth",
            )

    result = runctl.run(
        cfg, force=True, mode="apply", qdrant=FakeQdrantRest(), collector=Collector,
        llm_factory=lambda _tier: Client(),
    )
    assert result["status"] == "PARTIAL"
    assert result["errors"]
    assert "llm_calls" in result
    assert "token_usage" in result
    led = ledger.open_ledger(cfg)
    try:
        summary = json.loads(led.con.execute("SELECT summary_json FROM dream_runs").fetchone()[0])
        assert summary["errors"]
        assert marker not in json.dumps(summary)
        assert "super-secret-value" not in json.dumps(summary)
    finally:
        led.close()


def test_run_summary_excludes_raw_snapshot_and_proposal_text(make_cfg, monkeypatch):
    from mem0_adapter import ledger
    from mem0_adapter.dream import collector, runctl, resources, quiescence, committer

    marker = "private-memory-text-marker"
    error_marker = "sk-private-error-marker-123456"
    cfg = make_cfg(config_json={"dream": {"enabled": True, "mode": "plan"}})
    monkeypatch.setattr(resources, "apply_process_limits", lambda _: None)
    monkeypatch.setattr(resources, "check", lambda _: None)
    monkeypatch.setattr(quiescence, "check", lambda *args: None)
    monkeypatch.setattr(committer, "reconcile_runs", lambda *args, **kwargs: {"status": "OK"})
    snapshot = collector.Snapshot(
        points={"m1": {"id": "m1", "payload": {
            "user_id": cfg.user_id, "data": marker, "hash": "h", "updated_at": "u",
        }}},
        scanned_count=1,
    )
    proposal = {
        "proposal_id": "p1", "run_id": "run-summary", "stage": "7B",
        "action_type": "ORIENTATION", "target_memory_id": "m1", "text": marker,
        "fields": {"note": marker}, "operations": [{"insert_payload": {"data": marker}}],
    }

    class Collector:
        @staticmethod
        def collect(*args, **kwargs):
            return snapshot

    class Pipeline:
        @staticmethod
        def execute(*args, **kwargs):
            return {
                "proposals": [proposal], "operations": [],
                "errors": [{"stage": "7B", "unit": "u", "error": f"{error_marker} api_key=super-secret-value"}],
                "llm_calls": 0, "token_usage": {}, "antiborges": {},
            }

    result = runctl.run(
        cfg, force=True, mode="plan", qdrant=FakeQdrantRest(),
        collector=Collector, pipeline=Pipeline,
    )
    assert result["status"] == "PLANNED"
    led = ledger.open_ledger(cfg)
    try:
        summary = json.loads(led.con.execute("SELECT summary_json FROM dream_runs").fetchone()[0])
        assert marker not in json.dumps(summary)
        assert error_marker not in json.dumps(summary)
        assert summary["snapshot"]["active_managed_count"] == 1
        assert summary["snapshot"]["scanned_count"] == 1
        assert summary["proposals"][0]["proposal_id"] == "p1"
        assert summary["prompt_version"]
        assert summary["cluster_cache"] == {}
        assert "super-secret-value" not in json.dumps(summary)
    finally:
        led.close()


def test_failed_apply_after_pipeline_preserves_sanitized_diagnostics(make_cfg, monkeypatch):
    from mem0_adapter.dream import collector, runctl, resources, quiescence, committer

    marker = "sk-private-pipeline-marker-123456"
    cfg = make_cfg(config_json={"dream": {"enabled": True, "mode": "apply"}})
    monkeypatch.setattr(resources, "apply_process_limits", lambda _: None)
    monkeypatch.setattr(resources, "check", lambda _: None)
    monkeypatch.setattr(quiescence, "check", lambda *args: None)
    monkeypatch.setattr(committer, "reconcile_runs", lambda *args, **kwargs: {"status": "OK"})
    snapshot = collector.Snapshot()

    class Collector:
        @staticmethod
        def collect(*args, **kwargs):
            return snapshot

    class Pipeline:
        @staticmethod
        def execute(*args, **kwargs):
            return {
                "proposals": [], "operations": [{"op_type": "INDEX_WRITE"}],
                "errors": [{"stage": "7B", "unit": "u", "error": f"{marker} api_key=super-secret-value"}],
                "llm_calls": 2, "token_usage": {"input": 3},
            }

    class Committer:
        @staticmethod
        def commit_operations(*args, **kwargs):
            raise RuntimeError("commit failed")

    result = runctl.run(
        cfg, force=True, mode="apply", qdrant=FakeQdrantRest(),
        collector=Collector, pipeline=Pipeline, committer=Committer,
    )
    assert result["status"] == "FAILED"
    assert result["llm_calls"] == 2
    assert result["token_usage"] == {"input": 3}
    assert result["errors"]
    log_path = Path(cfg.shared_dir) / "dream" / "logs" / "dream.jsonl"
    persisted = json.dumps(result) + log_path.read_text(encoding="utf-8")
    assert marker not in persisted
    assert "super-secret-value" not in persisted


def test_runner_sanitizes_arbitrary_exception_text(make_cfg):
    from mem0_adapter.dream import models

    marker = "private-arbitrary-marker"
    events = []

    class Client:
        def call(self, model, **kwargs):
            raise RuntimeError(f"{marker} api_key=super-secret-value")

    runner = _runner_for_error_tests(make_cfg, Client(), events)
    assert runner.call(
        "smart", models.OrientationProposal, [{"text": "record"}],
        "7B", "unit", prompt_key="7B.orientation",
    ) is None
    persisted = json.dumps(runner.errors) + json.dumps(events)
    assert marker not in persisted
    assert "super-secret-value" not in persisted
    assert all(len(item["error"]) <= 300 for item in runner.errors)


def test_run_failure_log_is_sanitized(make_cfg, monkeypatch):
    from mem0_adapter.dream import runctl, resources, quiescence, committer

    marker = "private-run-failure-marker"
    cfg = make_cfg(config_json={"dream": {"enabled": True, "mode": "apply"}})
    monkeypatch.setattr(resources, "apply_process_limits", lambda _: None)
    monkeypatch.setattr(resources, "check", lambda _: None)
    monkeypatch.setattr(quiescence, "check", lambda *args: None)
    monkeypatch.setattr(committer, "reconcile_runs", lambda *args, **kwargs: {"status": "OK"})

    class Collector:
        @staticmethod
        def collect(*args, **kwargs):
            raise RuntimeError(f"{marker} api_key=super-secret-value")

    result = runctl.run(
        cfg, force=True, mode="apply", qdrant=FakeQdrantRest(), collector=Collector,
    )
    assert result["status"] == "FAILED"
    log_path = Path(cfg.shared_dir) / "dream" / "logs" / "dream.jsonl"
    persisted = log_path.read_text(encoding="utf-8") + json.dumps(result)
    assert marker not in persisted
    assert "super-secret-value" not in persisted


def test_apply_early_return_includes_diagnostics(make_cfg, monkeypatch):
    from mem0_adapter.dream import collector, runctl, resources, quiescence, committer

    cfg = make_cfg(config_json={"dream": {"enabled": True, "mode": "apply"}})
    monkeypatch.setattr(resources, "apply_process_limits", lambda _: None)
    monkeypatch.setattr(resources, "check", lambda _: None)
    monkeypatch.setattr(quiescence, "check", lambda *args: None)
    monkeypatch.setattr(quiescence, "check_inflight", lambda *args: "busy")
    monkeypatch.setattr(committer, "reconcile_runs", lambda *args, **kwargs: {"status": "OK"})
    snapshot = collector.Snapshot()

    class Collector:
        @staticmethod
        def collect(*args, **kwargs):
            return snapshot

    class Pipeline:
        @staticmethod
        def execute(*args, **kwargs):
            return {
                "proposals": [], "operations": [{"op_type": "INDEX_WRITE"}],
                "errors": [{"stage": "7B", "unit": "u", "error": "failure"}],
                "llm_calls": 2, "token_usage": {"input": 3},
            }

    result = runctl.run(
        cfg, force=True, mode="apply", qdrant=FakeQdrantRest(),
        collector=Collector, pipeline=Pipeline,
    )
    assert result["status"] == "DEFERRED_BUSY"
    assert result["errors"]
    assert result["llm_calls"] == 2
    assert result["token_usage"] == {"input": 3}


def test_evidence_written_during_llm_stages_does_not_discard_proposals(make_cfg, monkeypatch):
    """Evidence captured while the LLM stages run must not discard the committed proposals."""
    import sqlite3
    from datetime import datetime, timezone

    from mem0_adapter.dream import collector, runctl, resources, committer

    cfg = make_cfg(config_json={"dream": {"enabled": True, "mode": "apply"}})
    monkeypatch.setattr(resources, "apply_process_limits", lambda _: None)
    monkeypatch.setattr(resources, "check", lambda _: None)
    monkeypatch.setattr(committer, "reconcile_runs", lambda *args, **kwargs: {"status": "OK"})
    committed = []

    def commit_operations(_cfg, _led, operations, **_kwargs):
        committed.append(operations)
        return {
            "status": "COMPLETED", "applied": 1, "aborted": 0, "write_failures": [],
            "mismatches": [], "applied_proposal_ids": [],
        }

    monkeypatch.setattr(committer, "commit_operations", commit_operations)

    class Collector:
        @staticmethod
        def collect(*args, **kwargs):
            return collector.Snapshot()

    class Pipeline:
        @staticmethod
        def execute(cfg_, *args, **kwargs):
            con = sqlite3.connect(Path(cfg_.data_dir) / "evidence.sqlite3")
            con.execute("CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY, created_at TEXT)")
            con.execute("INSERT INTO events(created_at) VALUES(?)", (datetime.now(timezone.utc).isoformat(),))
            con.commit()
            con.close()
            return {
                "proposals": [], "operations": [{"op_type": "INDEX_WRITE"}],
                "errors": [], "llm_calls": 1, "token_usage": {},
            }

    result = runctl.run(
        cfg, mode="apply", qdrant=FakeQdrantRest(), collector=Collector, pipeline=Pipeline,
    )
    assert result["status"] != "DEFERRED_BUSY"
    assert committed == [[{"op_type": "INDEX_WRITE"}]]


def test_recent_evidence_at_start_still_defers_apply_run(make_cfg, monkeypatch):
    """The pre-run guard still defers while chat evidence is fresh."""
    import sqlite3
    from datetime import datetime, timezone

    from mem0_adapter.dream import runctl, resources, committer

    cfg = make_cfg(config_json={"dream": {"enabled": True, "mode": "apply"}})
    monkeypatch.setattr(resources, "apply_process_limits", lambda _: None)
    monkeypatch.setattr(resources, "check", lambda _: None)
    monkeypatch.setattr(committer, "reconcile_runs", lambda *args, **kwargs: {"status": "OK"})
    data = Path(cfg.data_dir)
    data.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(data / "evidence.sqlite3")
    con.execute("CREATE TABLE events(id INTEGER PRIMARY KEY, session_id TEXT, created_at TEXT)")
    con.execute(
        "INSERT INTO events(session_id,created_at) VALUES('s',?)",
        (datetime.now(timezone.utc).isoformat(),),
    )
    con.commit()
    con.close()

    class Collector:
        @staticmethod
        def collect(*args, **kwargs):
            raise AssertionError("collector must not run while evidence is fresh")

    result = runctl.run(cfg, mode="apply", qdrant=FakeQdrantRest(), collector=Collector)
    assert result["status"] == "DEFERRED_BUSY"
    assert result["llm_calls"] == 0


def test_fresh_running_handoff_at_precommit_defers_without_commit(make_cfg, monkeypatch):
    from mem0_adapter.dream import collector, runctl, resources, committer

    cfg = make_cfg(config_json={"dream": {"enabled": True, "mode": "apply"}})
    monkeypatch.setattr(resources, "apply_process_limits", lambda _: None)
    monkeypatch.setattr(resources, "check", lambda _: None)
    monkeypatch.setattr(committer, "reconcile_runs", lambda *args, **kwargs: {"status": "OK"})
    committed = []

    def commit_operations(*args, **kwargs):
        committed.append(args)
        return {
            "status": "COMPLETED", "applied": 1, "aborted": 0, "write_failures": [],
            "mismatches": [], "applied_proposal_ids": [],
        }

    monkeypatch.setattr(committer, "commit_operations", commit_operations)

    class Collector:
        @staticmethod
        def collect(*args, **kwargs):
            return collector.Snapshot()

    class Pipeline:
        @staticmethod
        def execute(cfg_, *args, **kwargs):
            pending = Path(cfg_.data_dir) / "pending"
            pending.mkdir(parents=True, exist_ok=True)
            (pending / "inflight.running").write_text("{}", encoding="utf-8")
            return {
                "proposals": [], "operations": [{"op_type": "INDEX_WRITE"}],
                "errors": [], "llm_calls": 1, "token_usage": {},
            }

    result = runctl.run(
        cfg, mode="apply", qdrant=FakeQdrantRest(), collector=Collector, pipeline=Pipeline,
    )
    assert result["status"] == "DEFERRED_BUSY"
    assert committed == []


@pytest.mark.parametrize("resource_error,busy,status", [
    ("low-memory", None, "DEFERRED_RESOURCE"),
    (None, "busy", "DEFERRED_BUSY"),
])
def test_initial_deferral_includes_empty_apply_diagnostics(
    make_cfg, monkeypatch, resource_error, busy, status,
):
    from mem0_adapter.dream import runctl, resources, quiescence

    cfg = make_cfg(config_json={"dream": {"enabled": True, "mode": "apply"}})
    monkeypatch.setattr(resources, "apply_process_limits", lambda _: None)
    monkeypatch.setattr(resources, "check", lambda _: resource_error)
    monkeypatch.setattr(quiescence, "check", lambda *args: busy)

    result = runctl.run(cfg, force=True, mode="apply", qdrant=FakeQdrantRest())
    assert result["status"] == status
    assert result["errors"] == []
    assert result["llm_calls"] == 0
    assert result["token_usage"] == {}


def test_runner_disables_unreachable_tier_immediately(make_cfg):
    from mem0_adapter import llm_provider
    from mem0_adapter.dream import models

    calls = []
    events = []

    class Client:
        def call(self, model, **kwargs):
            calls.append(model)
            raise llm_provider.LLMProviderError("unreachable", reason="llm-unreachable")

    runner = _runner_for_error_tests(make_cfg, Client(), events)
    for index in range(3):
        runner.call(
            "smart", models.OrientationProposal, [{"text": "record"}],
            "7B", f"unit-{index}", prompt_key="7B.orientation",
        )
    assert len(calls) == 1
    assert len([event for event, _ in events if event == "llm_tier_disabled"]) == 1


def test_write_log_redacts_string_fields(make_cfg):
    from mem0_adapter.dream import runctl

    marker = "sk-private-log-marker-123456"
    cfg = make_cfg()
    runctl._write_log(cfg, "test_event", error=f"{marker} api_key=super-secret-value")
    persisted = (Path(cfg.shared_dir) / "dream" / "logs" / "dream.jsonl").read_text(encoding="utf-8")
    assert marker not in persisted
    assert "super-secret-value" not in persisted


def test_write_log_redacts_nested_fields(make_cfg):
    from mem0_adapter.dream import runctl

    marker = "sk-private-nested-marker-123456"
    cfg = make_cfg()
    runctl._write_log(
        cfg, "test_event",
        details={"error": f"{marker} api_key=super-secret-value"},
        items=[f"{marker} api_key=super-secret-value"],
    )
    persisted = (Path(cfg.shared_dir) / "dream" / "logs" / "dream.jsonl").read_text(encoding="utf-8")
    assert marker not in persisted
    assert "super-secret-value" not in persisted


def test_runner_disables_after_three_consecutive_unavailable_failures(make_cfg):
    from mem0_adapter import llm_provider
    from mem0_adapter.dream import models

    outcomes = iter([
        "error", "error", "success", "error", "error", "error", "error",
    ])
    calls = []
    events = []

    class Client:
        def call(self, model, **kwargs):
            calls.append(model)
            outcome = next(outcomes)
            if outcome == "error":
                raise llm_provider.LLMProviderError("temporary outage", reason="llm-unavailable")
            return models.OrientationProposal(), {}

    runner = _runner_for_error_tests(make_cfg, Client(), events)
    for index in range(7):
        runner.call(
            "smart", models.OrientationProposal, [{"text": "record"}],
            "7B", f"unit-{index}", prompt_key="7B.orientation",
        )
    assert len(calls) == 6
    assert len([event for event, _ in events if event == "llm_tier_disabled"]) == 1


def test_c1_runner_logs_temperature_drop_once_without_partial(make_cfg, monkeypatch):
    boto3 = pytest.importorskip("boto3")
    from botocore.exceptions import ClientError
    from mem0_adapter.dream import collector, models, runtime

    requests = []

    class FakeClient:
        def converse(self, **kwargs):
            requests.append(kwargs)
            if "temperature" in kwargs["inferenceConfig"]:
                raise ClientError(
                    {"Error": {
                        "Code": "ValidationException",
                        "Message": "temperature is deprecated for this model",
                    }},
                    "Converse",
                )
            return {"output": {"message": {"content": [{"toolUse": {"input": {}}}]}}}

    monkeypatch.setattr(
        boto3, "Session",
        lambda **_: types.SimpleNamespace(client=lambda *a, **k: FakeClient()),
    )
    cfg = make_cfg(config_json={"llm_smart": {
        "provider": "aws_bedrock", "model": "amazon.nova-lite-v1:0",
        "allow_cloud_egress": True, "temperature": 0.1,
    }, "dream": {"inter_call_delay_ms": 1}})
    events = []
    runner = runtime._Runner(
        cfg, collector.Snapshot(), "run-temperature", no_llm=False, stages=None,
        started=time.monotonic(), llm_factory=None, memory_factory=None,
        log=lambda event, **fields: events.append((event, fields)),
    )
    for index in range(5):
        assert runner.call(
            "smart", models.OrientationProposal, [{"text": "record"}],
            "7B", f"unit-{index}", prompt_key="7B.orientation",
        ) is not None
    assert len(requests) == 6
    assert runner.errors == []
    assert runner.partial is False
    assert len([event for event, _ in events if event == "llm_temperature_dropped"]) == 1


def test_c1_other_rejections_do_not_drop_temperature(make_cfg):
    from pydantic import BaseModel
    from mem0_adapter.dream import llm as dream_llm

    class Output(BaseModel):
        value: str

    for reason, message in (
        ("llm-config", "top_p is unsupported"),
        ("llm-throttled", "temperature is throttled"),
    ):
        calls = []

        def sender(endpoint, rung, request, schema):
            calls.append(request)
            raise dream_llm.ProviderError(
                message, reason=reason, params=dream_llm._rejected_params(message),
            )

        cfg = make_cfg(config_json={"llm_smart": {
            "provider": "openai", "base_url": "http://127.0.0.1:3030/v1",
        }})
        structured = dream_llm.StructuredLLM(cfg, "smart", dream_llm.TokenBudget(cfg), sender=sender)
        with pytest.raises(dream_llm.ProviderError):
            structured.call(Output, system="system", user="user")
        assert len(calls) == 1
        assert structured.send_temperature is True
        assert structured.temperature_dropped is False


def test_c2_runner_provider_diagnostic_excludes_prompt_marker(make_cfg):
    from mem0_adapter.dream import models

    marker = "private-provider-prompt-marker"
    events = []

    class Client:
        def call(self, model, **kwargs):
            from mem0_adapter.dream import llm

            raise llm.ProviderError(
                f"{marker} top_p is unsupported", reason="llm-config",
                code="ValidationException", params=("top_p",),
            )

    runner = _runner_for_error_tests(make_cfg, Client(), events)
    assert runner.call(
        "smart", models.OrientationProposal, [{"text": marker}],
        "7B", "unit", prompt_key="7B.orientation",
    ) is None
    persisted = json.dumps(runner.errors) + json.dumps(events)
    assert "rejected: top_p" in persisted
    assert marker not in persisted


def _check_lemmatizer_wiring(make_cfg, monkeypatch):
    from mem0_adapter.dream import collector, runtime

    mem0 = types.ModuleType("mem0")
    utils = types.ModuleType("mem0.utils")
    lemmatization = types.ModuleType("mem0.utils.lemmatization")
    lemmatization.lemmatize_for_bm25 = lambda text: "running test"
    monkeypatch.setitem(sys.modules, "mem0", mem0)
    monkeypatch.setitem(sys.modules, "mem0.utils", utils)
    monkeypatch.setitem(sys.modules, "mem0.utils.lemmatization", lemmatization)
    cfg = make_cfg()
    snapshot = collector.Snapshot()
    proposal = {"proposal_id": "p1", "parents": []}
    operation = runtime._insert(
        proposal, snapshot, cfg, "run-1", kind="synthesis",
        text="Running tests", categories=[], tags=[], confidence=0.8,
    )
    assert operation["insert_payload"]["text_lemmatized"] == "running test"


def test_dream_insert_uses_mem0_lemmatized_text(make_cfg, monkeypatch):
    _check_lemmatizer_wiring(make_cfg, monkeypatch)


def test_c5_lemmatizer_wiring_does_not_require_mem0(make_cfg, monkeypatch):
    class BlockMem0:
        def find_spec(self, fullname, path=None, target=None):
            if fullname == "mem0" or fullname.startswith("mem0."):
                raise ModuleNotFoundError("mem0 blocked for C-5")
            return None

    for name in list(sys.modules):
        if name == "mem0" or name.startswith("mem0."):
            monkeypatch.delitem(sys.modules, name, raising=False)
    monkeypatch.setattr(sys, "meta_path", [BlockMem0(), *sys.meta_path])
    _check_lemmatizer_wiring(make_cfg, monkeypatch)


def test_proposal_cluster_keys_match_members_explicit_keys_and_parents():
    from mem0_adapter.dream import collector, runctl

    snapshot = collector.Snapshot(cluster_keys={("a", "b"): "k1"})
    proposals = [
        {"target_memory_id": "a"},
        {"target_memory_id": "missing", "cluster_key": "explicit"},
        {"parents": ["b"]},
        {"target_memory_id": "missing"},
    ]
    assert runctl._proposal_cluster_keys(snapshot, proposals) == {"k1", "explicit"}
    assert runctl._proposal_cluster_keys(snapshot, [proposals[-1]]) == set()


def test_cache_statuses_mark_only_applied_proposal_clusters_processed():
    from mem0_adapter.dream import collector, runctl

    snapshot = collector.Snapshot(
        cluster_keys={("a", "b"): "k1", ("c", "d"): "k2"},
        evaluated_clusters=[["a", "b"], ["c", "d"]],
    )
    proposals = [
        {"proposal_id": "p1", "target_memory_id": "a"},
        {"proposal_id": "p2", "target_memory_id": "c"},
    ]
    assert runctl._cache_statuses(snapshot, proposals, applied_ids=["p1"]) == {
        "k1": "PROCESSED", "k2": "CLEAN",
    }


def test_plan_run_with_orientation_proposal_does_not_fail_cluster_cache(make_cfg, monkeypatch):
    from mem0_adapter.dream import collector, runctl, resources, quiescence, committer

    cfg = make_cfg(config_json={"dream": {"enabled": True, "mode": "plan"}})
    monkeypatch.setattr(resources, "apply_process_limits", lambda _: None)
    monkeypatch.setattr(resources, "check", lambda _: None)
    monkeypatch.setattr(quiescence, "check", lambda *args: None)
    monkeypatch.setattr(committer, "reconcile_runs", lambda *args, **kwargs: {"status": "OK"})
    snapshot = collector.Snapshot(
        cluster_keys={("a", "b"): "k1"}, clusters=[["a", "b"]],
        evaluated_clusters=[["a", "b"]],
    )

    class Collector:
        @staticmethod
        def collect(*args, **kwargs):
            return snapshot

    class Pipeline:
        @staticmethod
        def execute(*args, **kwargs):
            return {
                "proposals": [{
                    "proposal_id": "orientation", "stage": "7B",
                    "action_type": "ORIENTATION", "cluster_key": "",
                }],
                "operations": [], "errors": [], "token_usage": {},
            }

    result = runctl.run(
        cfg, force=True, mode="plan", qdrant=FakeQdrantRest(),
        collector=Collector, pipeline=Pipeline,
    )
    assert result["status"] == "PLANNED"


def test_real_pipeline_with_cluster_and_orientation_returns_planned(make_cfg, monkeypatch):
    from mem0_adapter.dream import models, runctl, resources, quiescence, committer

    cfg = make_cfg(config_json={"dream": {
        "enabled": True, "mode": "plan", "orientation_enabled": True,
        "wiki_enabled": False,
    }})
    monkeypatch.setattr(resources, "apply_process_limits", lambda _: None)
    monkeypatch.setattr(resources, "check", lambda _: None)
    monkeypatch.setattr(quiescence, "check", lambda *args: None)
    monkeypatch.setattr(committer, "reconcile_runs", lambda *args, **kwargs: {"status": "OK"})
    snapshot = _triage_snapshot(cfg)
    snapshot.evaluated_clusters = [["old", "new"]]
    qdrant = _qdrant_for_snapshot(snapshot)

    class Collector:
        @staticmethod
        def collect(*args, **kwargs):
            return snapshot

    class Client:
        def call(self, model, **kwargs):
            if model is models.ClusterTriage:
                parsed = models.ClusterTriage(findings=[models.ClusterFinding(
                    type="SEMANTIC_DUP", member_ids=["old", "new"], winner_id="old",
                    confidence=0.9, rationale="The records describe the same choice.",
                )])
            elif model is models.ConsolidationProposal:
                parsed = models.ConsolidationProposal(
                    outcome="WINNER", source_ids=["old", "new"], winner_id="old",
                    archive_ids=["new"],
                )
            elif model is models.CategoryBatch:
                parsed = models.CategoryBatch(assignments=[])
            elif model is models.OrientationProposal:
                parsed = models.OrientationProposal()
            else:
                raise AssertionError(f"unexpected Dream model: {model}")
            return parsed, parsed.model_dump()

    result = runctl.run(
        cfg, force=True, mode="plan", qdrant=qdrant, collector=Collector,
        llm_factory=lambda _tier: Client(),
    )
    assert result["status"] == "PLANNED", result
