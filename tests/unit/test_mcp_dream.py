"""TC-DRM-15, TC-DRM-25 and DRM-2.1, DRM-2.15, DRM-3.9, DRM-10.1, DRM-10.2, DRM-0.7 tests.

Covers the MCP surface changes of Phase 1A: category constants and validation,
pull logging in `call_memory_search`, the Dream reopen branch, the new `_memory_row`
lifecycle fields, the `memory_list` archived filter and the write lock taken by
`memory_update` / `memory_delete`.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from conftest import FakeMemory, FakeQdrantRest, iso, md5, utc_iso

ROOT = Path(__file__).resolve().parents[2]
for _p in (ROOT / "adapter", ROOT / "adapter" / "core"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))


class FakeCtx:
    def __init__(self, cfg, registry):
        self.cfg = cfg
        self.registry = registry
        self.machine_id = cfg.machine_id

    def repo_for(self, cwd):
        if not cwd:
            return None
        return SimpleNamespace(
            project_id="proj-mcp",
            root=str(cwd),
            identity="https://example.test/repo.git",
            branch="main",
            head_sha="abc123",
            directory="",
        )


@pytest.fixture
def mcp_cfg(tmp_path, monkeypatch):
    from mem0_adapter.config import load_config

    monkeypatch.delenv("MEM0_SESSION_ID", raising=False)
    monkeypatch.delenv("MEM0_CODE_SESSION_ID", raising=False)
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    cfg = load_config(data_dir=data_dir, env={"MEM0_USER_ID": "smoke-test"})
    monkeypatch.setenv("MEM0_CODE_DATA_DIR", str(data_dir))
    return cfg


@pytest.fixture
def mcp_ctx(mcp_cfg):
    from mem0_adapter import conversation_mcp as mcp
    from mem0_adapter.provenance import open_registry

    registry = open_registry(mcp_cfg)
    ctx = FakeCtx(mcp_cfg, registry)
    yield ctx
    registry.close()


@pytest.fixture
def mem(monkeypatch):
    from mem0_adapter import llm_provider, local_swap

    fake = FakeMemory(FakeQdrantRest())
    monkeypatch.setattr(llm_provider, "memory", lambda cfg=None: fake)
    monkeypatch.setattr(local_swap, "memory", lambda cfg=None: fake)
    return fake


def _seed_session(cfg, session_id, cwd, *, session_start=None):
    import memory_core

    store = memory_core.EvidenceStore(Path(cfg.data_dir) / "evidence.sqlite3")
    try:
        memory_core.record_user_prompt(
            store, {"session_id": session_id, "cwd": cwd, "prompt": "earlier question"})
    finally:
        store.close()


def _store(cfg):
    import memory_core

    return memory_core.EvidenceStore(Path(cfg.data_dir) / "evidence.sqlite3")


def _result(memories):
    import memory_core

    return memory_core.MemorySearchResult(True, len(memories), 0, list(memories))


def _meta_mem(mid="mem-pull-1", text="PULLED MEMORY TEXT", **meta_extra):
    meta = {"session_id": "sess-pull", "project_id": "proj-mcp",
            "session_start": utc_iso(), "host": "vscode",
            "workspace_path": "C:/proj", "reopenable": False,
            "reopen_reason": "no-archive"}
    meta.update(meta_extra)
    return {"id": mid, "memory": text, "score": 0.9, "metadata": meta}


@pytest.fixture
def shared_store(monkeypatch):
    """FakeMemory + FakeQdrantRest wired into both Qdrant REST and Memory seams."""
    from mem0_adapter import llm_provider, local_swap, qdrant_rest

    q = FakeQdrantRest()
    fake = FakeMemory(q)
    monkeypatch.setattr(llm_provider, "memory", lambda cfg=None: fake)
    monkeypatch.setattr(local_swap, "memory", lambda cfg=None: fake)
    monkeypatch.setattr(qdrant_rest.QdrantRest, "for_cfg",
                        classmethod(lambda cls, cfg: q))
    return fake


# ================================================================ DRM-2.15 MCP memory_add


def test_drm_2_15_memory_add_does_not_run_reinforce_pass(mcp_ctx, mcp_cfg, mem, monkeypatch):
    """DRM-2.15: explicit saves are kept as written; no reinforce pass runs."""
    from mem0_adapter import conversation_mcp as mcp
    from mem0_adapter import reinforce

    def boom(*args, **kwargs):
        raise AssertionError("memory_add must never call reinforce.run_pass")

    monkeypatch.setattr(reinforce, "run_pass", boom)
    cwd = r"C:\git\proj-a"
    _seed_session(mcp_cfg, "sess-add-noreinforce", cwd)
    out = mcp.call_memory_add(mcp_ctx, {"content": "A fact saved by the user.",
                                        "cwd": cwd})
    assert out["status"] == "ok"
    assert out["memory_ids"] == ["mem-1"]
    point = mem.qdrant.points["mem-1"]
    assert not point.get("archived")
    assert point.get("encounter_count") == 1


def test_drm_2_15_memory_add_never_archives_new_point(mcp_ctx, mcp_cfg, mem, monkeypatch):
    """DRM-2.15: memory_add keeps the new point active even with reinforce enabled."""
    from mem0_adapter import conversation_mcp as mcp

    mcp_ctx.cfg.reinforce = {
        "enabled": True, "cosine": 0.90, "scope": "user", "max_candidates": 10,
        "recall_observed": True, "lock_timeout_seconds": 10,
    }
    cwd = r"C:\git\proj-a"
    _seed_session(mcp_cfg, "sess-add-active", cwd)
    out = mcp.call_memory_add(mcp_ctx, {"content": "Keep this active fact.",
                                        "cwd": cwd})
    assert out["status"] == "ok"
    assert not mem.qdrant.points["mem-1"].get("archived")


# ================================================================ DRM-2.1 MCP metadata stamping


def test_drm_2_1_memory_add_stamps_lifecycle_keys_from_resolved_session(
        mcp_ctx, mcp_cfg, mem):
    """DRM-2.1: MCP memory_add stamps first/last_seen_at and encounter_count=1."""
    from mem0_adapter import conversation_mcp as mcp

    sid = "sess-stamp-1"
    cwd = r"C:\git\proj-a"
    stamp = "2026-12-13T10:00:00+00:00"
    mcp_ctx.registry.upsert_session(
        mcp_cfg.machine_id, sid,
        {"origin": "live", "host": "vscode", "parser": "copilot-events",
         "parser_version": "1", "source_agent": "copilot", "session_start": stamp,
         "workspace_path": cwd})
    out = mcp.call_memory_add(
        mcp_ctx, {"content": "Stamped fact.", "cwd": cwd},
        params={"session_id": sid})
    assert out["status"] == "ok"
    meta = mem.add_calls[-1]["metadata"]
    assert meta["session_start"] == stamp
    assert meta["first_seen_at"] == stamp
    assert meta["last_seen_at"] == stamp
    assert meta["encounter_count"] == 1
    point = mem.qdrant.points["mem-1"]
    assert point["first_seen_at"] == stamp
    assert point["last_seen_at"] == stamp
    assert point["encounter_count"] == 1


def test_drm_2_1_memory_add_manual_session_uses_now_fallback(
        mcp_ctx, mcp_cfg, mem):
    """DRM-2.1: a manual save with no session row still stamps a non-empty start."""
    from mem0_adapter import conversation_mcp as mcp

    out = mcp.call_memory_add(mcp_ctx, {"content": "Manual note."})
    assert out["status"] == "ok"
    assert out["session_source"] == "manual"
    meta = mem.add_calls[-1]["metadata"]
    assert meta["session_start"]
    assert meta["first_seen_at"] == meta["session_start"]
    assert meta["last_seen_at"] == meta["session_start"]
    assert meta["encounter_count"] == 1


# ================================================================ TC-DRM-15 pull logging


def test_tc_drm_15_search_records_retrievals_for_active_session(
        mcp_ctx, mcp_cfg, monkeypatch):
    """TC-DRM-15 (DRM-2.13): MCP memory_search records retrievals for a meta session."""
    from mem0_adapter import conversation_mcp as mcp
    from mem0_adapter import local_swap

    sid = "sess-pull-meta"
    cwd = r"C:\git\proj-pull"
    _seed_session(mcp_cfg, sid, cwd)
    pulled = _meta_mem()
    calls = []

    def fake_search(*args, **kwargs):
        calls.append((args, kwargs))
        return _result([pulled])

    monkeypatch.setattr(local_swap, "local_search_memories", fake_search)
    out = mcp.call_memory_search(
        mcp_ctx, {"query": "qdrant", "cwd": cwd}, params={"session_id": sid})
    assert out["count"] == 1
    assert out["memories"][0]["id"] == "mem-pull-1"
    assert calls and calls[-1][1].get("operation") == "mcp-memory-search"

    store = _store(mcp_cfg)
    try:
        repo = store.repo_for_session(sid, cwd)
        rows = store.injected_memories(sid, repo.identity)
        assert [r["memory_id"] for r in rows] == ["mem-pull-1"]
    finally:
        store.close()


def test_tc_drm_15_search_records_retrievals_for_cwd_resolved_session(
        mcp_ctx, mcp_cfg, monkeypatch):
    """DRM-2.13: resolution via cwd (source hook) also records retrievals."""
    from mem0_adapter import conversation_mcp as mcp
    from mem0_adapter import local_swap

    sid = "sess-pull-hook"
    cwd = r"C:\git\proj-hook"
    _seed_session(mcp_cfg, sid, cwd)
    monkeypatch.setattr(local_swap, "local_search_memories",
                        lambda *a, **k: _result([_meta_mem("mem-pull-hook")]))
    out = mcp.call_memory_search(mcp_ctx, {"query": "qdrant", "cwd": cwd})
    assert out["count"] == 1
    store = _store(mcp_cfg)
    try:
        rows = store.injected_memories(sid, store.repo_for_session(sid, cwd).identity)
        assert [r["memory_id"] for r in rows] == ["mem-pull-hook"]
    finally:
        store.close()


def test_tc_drm_15_search_does_not_filter_pulled_results_by_unseen(
        mcp_ctx, mcp_cfg, monkeypatch):
    """DRM-2.13: pulled results are never filtered by the unseen set."""
    from mem0_adapter import conversation_mcp as mcp
    from mem0_adapter import local_swap

    sid = "sess-pull-unseen"
    cwd = r"C:\git\proj-unseen"
    _seed_session(mcp_cfg, sid, cwd)
    store = _store(mcp_cfg)
    try:
        repo = store.repo_for_session(sid, cwd)
        store.mark_injected(sid, repo.identity,
                            [{"id": "mem-already-seen", "memory": "ALREADY SEEN",
                              "score": 0.9}])
    finally:
        store.close()
    monkeypatch.setattr(
        local_swap, "local_search_memories",
        lambda *a, **k: _result([_meta_mem("mem-already-seen", "ALREADY SEEN")]))
    out = mcp.call_memory_search(
        mcp_ctx, {"query": "qdrant", "cwd": cwd}, params={"session_id": sid})
    assert out["count"] == 1
    assert out["memories"][0]["id"] == "mem-already-seen"


def test_tc_drm_15_manual_source_records_nothing_and_creates_no_evidence(
        mcp_ctx, mcp_cfg, monkeypatch):
    """DRM-2.13: a manual resolution (no session) writes no retrieval rows/file."""
    from mem0_adapter import conversation_mcp as mcp
    from mem0_adapter import local_swap

    monkeypatch.setattr(local_swap, "local_search_memories",
                        lambda *a, **k: _result([_meta_mem()]))
    assert not (Path(mcp_cfg.data_dir) / "evidence.sqlite3").exists()
    out = mcp.call_memory_search(mcp_ctx, {"query": "qdrant"})
    assert out["count"] == 1
    assert not (Path(mcp_cfg.data_dir) / "evidence.sqlite3").exists()


def test_tc_drm_15_pull_failure_is_swallowed(mcp_ctx, mcp_cfg, monkeypatch):
    """DRM-2.13: a pull-logging failure never fails the search."""
    from mem0_adapter import conversation_mcp as mcp
    from mem0_adapter import local_swap
    import memory_core

    sid = "sess-pull-fail"
    cwd = r"C:\git\proj-fail"
    _seed_session(mcp_cfg, sid, cwd)
    monkeypatch.setattr(local_swap, "local_search_memories",
                        lambda *a, **k: _result([_meta_mem("mem-pull-fail")]))

    class Boom:
        def __init__(self, *a, **k):
            raise RuntimeError("evidence store down")

    monkeypatch.setattr(memory_core, "EvidenceStore", Boom)
    out = mcp.call_memory_search(
        mcp_ctx, {"query": "qdrant", "cwd": cwd}, params={"session_id": sid})
    assert out["count"] == 1
    assert out["memories"][0]["id"] == "mem-pull-fail"


def test_tc_drm_15_pulled_ids_not_reinjected_by_turn2_auto_recall(
        mcp_cfg, mcp_ctx, monkeypatch):
    """TC-DRM-15 (DRM-7.5): a followed Turn-2 automatic recall skips pulled ids."""
    import memory_core
    from mem0_adapter import bridge, conversation_mcp as mcp, dispatcher, local_swap
    from mem0_adapter.provenance import open_registry

    cfg = mcp_cfg
    cfg.warm_bridge = True
    cfg.bridge_spawn_wait_seconds = 0
    cfg.recall_mid_session = {
        "enabled": True, "min_prompt_chars": 25, "min_dense_cosine": 0.78,
        "top_k": 3, "max_chars": 1800, "bridge_timeout_ms": 120,
        "max_injections_per_session": 8, "ack_phrases": ["ok"],
        "reinject_orientation_after_compact": True,
    }
    cfg.dream = {"enabled": False, "orientation_enabled": False}
    cwd = r"C:\git\proj-shared"
    sid = "sess-shared-pull"
    _seed_session(cfg, sid, cwd)
    pulled = _meta_mem("mem-shared", "SHARED PULLED MEMORY")
    real_local_search = local_swap.local_search_memories

    def router(store, repo, session_id, query, **kwargs):
        if kwargs.get("operation") == "mcp-memory-search":
            return _result([dict(pulled)])
        return real_local_search(store, repo, session_id, query, **kwargs)

    monkeypatch.setattr(local_swap, "local_search_memories", router)
    out = mcp.call_memory_search(
        mcp_ctx, {"query": "shared", "cwd": cwd}, params={"session_id": sid})
    assert out["count"] == 1

    monkeypatch.setattr(bridge, "bridge_alive_fast", lambda c: True)
    monkeypatch.setattr(bridge, "bridge_search", lambda *a, **k: [dict(pulled)])
    store = memory_core.EvidenceStore(Path(cfg.data_dir) / "evidence.sqlite3")
    try:
        payload = {"hook_event_name": "userPromptSubmitted", "session_id": sid,
                   "cwd": cwd,
                   "prompt": "Please explain why the production deployment failed"}
        res = dispatcher.run("user-prompt", payload, cfg=cfg, store=store)
        assert res is None or "SHARED PULLED MEMORY" not in str(res)
    finally:
        store.close()


# ================================================================ TC-DRM-25 categories


def test_tc_drm_25_categories_module_constants():
    """DRM-3.1: PRIMARY, USER_WRITABLE, SEARCHABLE and RESERVED are defined."""
    from mem0_adapter import categories

    primary = ("project_knowledge", "decisions_and_constraints", "workflows",
               "problems_and_fixes", "results")
    assert tuple(categories.PRIMARY) == primary
    assert tuple(categories.USER_WRITABLE) == primary + ("personal_profile",)
    assert tuple(categories.SEARCHABLE) == primary + ("personal_profile",
                                                      "synthesized_knowledge")
    assert tuple(categories.RESERVED) == ("synthesized_knowledge",)


def test_tc_drm_25_mcp_categories_and_schemas():
    """DRM-3.1: conversation_mcp uses USER_WRITABLE; search documents SEARCHABLE."""
    from mem0_adapter import categories, conversation_mcp as mcp

    assert tuple(mcp.CATEGORIES) == tuple(categories.USER_WRITABLE)
    tools = {t["name"]: t for t in mcp.TOOL_DEFS}
    add_cat = tools["memory_add"]["inputSchema"]["properties"]["category"]
    assert tuple(add_cat.get("enum") or ()) == tuple(categories.USER_WRITABLE)
    search_cat = tools["memory_search"]["inputSchema"]["properties"]["category"]
    text = json.dumps(search_cat)
    for name in categories.SEARCHABLE:
        assert name in text, name
    if "enum" in search_cat:
        assert set(search_cat["enum"]) == set(categories.SEARCHABLE)


def test_tc_drm_25_vendored_coding_category_names_unchanged():
    """DRM-3.1: memory_core.CODING_MEMORY_CATEGORY_NAMES stays untouched."""
    import memory_core
    from mem0_adapter import categories

    names = tuple(memory_core.CODING_MEMORY_CATEGORY_NAMES)
    assert names == tuple(categories.PRIMARY)
    assert "personal_profile" not in names
    assert "synthesized_knowledge" not in names


def test_tc_drm_25_memory_add_accepts_personal_profile_and_rejects_synthesized(
        mcp_ctx, mcp_cfg, mem):
    """TC-DRM-25 (DRM-3.2): personal_profile saves; synthesized_knowledge is rejected."""
    from mem0_adapter import conversation_mcp as mcp

    cwd = r"C:\git\proj-a"
    _seed_session(mcp_cfg, "sess-cat-1", cwd)
    out = mcp.call_memory_add(mcp_ctx, {"content": "I prefer concise answers.",
                                        "category": "personal_profile",
                                        "cwd": cwd})
    assert out["status"] == "ok"
    assert mem.add_calls[-1]["metadata"]["categories"] == ["personal_profile"]

    with pytest.raises(mcp.ToolInputError) as ei:
        mcp.call_memory_add(mcp_ctx, {"content": "Synthesized fact.",
                                      "category": "synthesized_knowledge",
                                      "cwd": cwd})
    msg = str(ei.value).lower()
    assert "dream" in msg
    assert "reserved" in msg or "synthesized_knowledge" in msg
    assert "personal_profile" in msg and "project_knowledge" in msg

    with pytest.raises(mcp.ToolInputError):
        mcp.call_memory_add(mcp_ctx, {"content": "x", "category": "not_a_category",
                                      "cwd": cwd})


def test_tc_drm_25_memory_search_accepts_synthesized_knowledge(
        mcp_ctx, mcp_cfg, monkeypatch):
    """TC-DRM-25: memory_search passes synthesized_knowledge through to local_swap."""
    from mem0_adapter import conversation_mcp as mcp
    from mem0_adapter import local_swap

    seen = {}

    def fake_search(*args, **kwargs):
        seen.update(kwargs)
        return _result([])

    monkeypatch.setattr(local_swap, "local_search_memories", fake_search)
    out = mcp.call_memory_search(
        mcp_ctx, {"query": "anything", "category": "synthesized_knowledge"})
    assert out["count"] == 0
    assert seen.get("category") == "synthesized_knowledge"


def test_tc_drm_25_local_search_validates_against_searchable(mcp_cfg, monkeypatch):
    """DRM-3.1: local_search_memories accepts every SEARCHABLE name, rejects unknown."""
    from mem0_adapter import categories, local_swap

    monkeypatch.setattr(local_swap, "_retrieve_hits", lambda *a, **k: [])
    monkeypatch.setattr(local_swap, "_attach_reopen_status", lambda cfg_, h: h)
    monkeypatch.setattr(local_swap, "_dup_marked_ids", lambda cfg_: set())
    repo = SimpleNamespace(project_id="proj-mcp", identity="id")
    for name in categories.SEARCHABLE:
        res = local_swap.local_search_memories(
            None, repo, None, "query", cfg=mcp_cfg, category=name)
        assert res.memories == []
    with pytest.raises(ValueError):
        local_swap.local_search_memories(None, repo, None, "query",
                                         cfg=mcp_cfg, category="bogus")


def test_drm_3_1_category_match_scalar_and_list_and_overfetch(mcp_cfg, monkeypatch):
    """§11.1: category matches scalar `category` or list `categories`; over-fetch x10."""
    from mem0_adapter import local_swap

    cfg = mcp_cfg
    cfg.top_k = 5
    stamp = utc_iso()
    seen_limits = []
    hits = [
        {"id": "h-list", "memory": "list match", "score": 0.9,
         "metadata": {"session_id": "s-list", "categories": ["synthesized_knowledge"],
                      "session_start": stamp}},
        {"id": "h-scalar", "memory": "scalar match", "score": 0.88,
         "metadata": {"session_id": "s-scalar", "category": "synthesized_knowledge",
                      "session_start": stamp}},
        {"id": "h-both", "memory": "both match", "score": 0.86,
         "metadata": {"session_id": "s-both",
                      "categories": ["synthesized_knowledge", "results"],
                      "session_start": stamp}},
        {"id": "h-other", "memory": "other category", "score": 0.84,
         "metadata": {"session_id": "s-other", "categories": ["results"],
                      "session_start": stamp}},
    ]

    def fake_retrieve(cfg_, query, filters, limit):
        seen_limits.append(limit)
        return [dict(h) for h in hits]

    monkeypatch.setattr(local_swap, "_retrieve_hits", fake_retrieve)
    monkeypatch.setattr(local_swap, "_attach_reopen_status", lambda cfg_, h: h)
    monkeypatch.setattr(local_swap, "_dup_marked_ids", lambda cfg_: set())
    repo = SimpleNamespace(project_id="proj-mcp", identity="id")
    res = local_swap.local_search_memories(
        None, repo, None, "query", cfg=cfg, category="synthesized_knowledge")
    ids = {m["id"] for m in res.memories}
    assert ids == {"h-list", "h-scalar", "h-both"}
    assert seen_limits == [50]  # min(100, result_limit(5) * 10)

    seen_limits.clear()
    res2 = local_swap.local_search_memories(
        None, repo, None, "query", cfg=cfg, top_k=20,
        category="synthesized_knowledge")
    assert seen_limits == [100]  # capped at 100
    assert res2.succeeded


# ================================================================ DRM-3.9 reopen Dream branch


class _ExplodingRegistry:
    def get_session(self, machine, sid):
        raise AssertionError("Dream branch must be detected before registry lookups")


def test_drm_3_9_reopen_status_dream_branch_exact_contract():
    """DRM-3.9: origin='dream' returns the Dream reopen contract before any branch."""
    from mem0_adapter import reopen

    row = reopen.status_for(
        {"origin": "dream", "host": "vscode", "session_id": "s-1",
         "machine": "m", "archive_path": "C:/arch/events.jsonl"},
        registry=_ExplodingRegistry())
    assert row["source_harness"] == "dream"
    assert row["provenance_quality"] == "dream"
    assert row["reopen_kind"] == "none"
    assert row["reopenable"] is False
    assert row["actionable"] is False
    assert row["reopen_command"] is None
    assert row["terminal_cli_resume"] is None
    assert row["terminal_cli_only"] is False
    assert row["ui_steps"] == []
    assert row["title"] is None
    assert row["archive_path"] is None
    assert row["reopen_reason"] == "dream-artifact"
    assert row["agent_instruction"] == (
        "This is synthesized knowledge. Call memory_sources with this memory id "
        "to see the supporting chat sessions.")

    baseline = reopen.status_for({"origin": "live"}, registry=None)
    assert set(row) == set(baseline)


def test_drm_3_9_reopen_status_dream_branch_case_insensitive():
    """DRM-3.9: origin matching is case-insensitive; other origins are unchanged."""
    from mem0_adapter import reopen

    for origin in ("Dream", "DREAM", " dream "):
        row = reopen.status_for({"origin": origin}, registry=_ExplodingRegistry())
        assert row["reopen_reason"] == "dream-artifact"
    row_live = reopen.status_for({"origin": "live"}, registry=None)
    assert row_live["reopen_reason"] != "dream-artifact"


# ================================================================ DRM-10.1 _memory_row fields


def test_drm_10_1_memory_row_adds_lifecycle_fields_when_present(mcp_ctx):
    """DRM-10.1: _memory_row adds the nine lifecycle fields when the payload has them."""
    from mem0_adapter import conversation_mcp as mcp

    meta = {
        "session_id": "s-1", "machine": "m", "host": "vscode",
        "workspace_path": "C:/proj", "project_id": "proj",
        "session_start": utc_iso(), "tags": ["qdrant"], "verbatim": False,
        "origin": "live", "dream_kind": "synthesis",
        "category": "results", "categories": ["results", "workflows"],
        "first_seen_at": "2026-12-01T00:00:00Z",
        "last_seen_at": "2026-12-10T00:00:00Z",
        "encounter_count": 3, "epistemic_status": "inferred",
        "dream_state": "active", "scope_qualifier": "proj",
    }
    row = mcp._memory_row({"id": "m-1", "memory": "Some text", "score": 0.8,
                           "metadata": meta}, mcp_ctx)
    assert row["origin"] == "live"
    assert row["dream_kind"] == "synthesis"
    assert row["category"] == "results"
    assert row["categories"] == ["results", "workflows"]
    assert row["first_seen_at"] == "2026-12-01T00:00:00Z"
    assert row["last_seen_at"] == "2026-12-10T00:00:00Z"
    assert row["encounter_count"] == 3
    assert row["epistemic_status"] == "inferred"
    assert row["dream_state"] == "active"
    # existing keys remain
    for key in ("id", "memory_id", "text", "score", "session_id", "machine",
                "host", "workspace", "project", "session_start", "tags",
                "verbatim"):
        assert key in row, key


def test_drm_10_1_memory_row_legacy_payload_fields_are_none_and_text_redacted(mcp_ctx):
    """DRM-10.1: absent payload keys yield None; redaction is unchanged."""
    from mem0_adapter import conversation_mcp as mcp

    row = mcp._memory_row(
        {"id": "m-2", "memory": "password: hunter2", "score": 0.5,
         "metadata": {"session_id": "s-2", "host": "vscode"}}, mcp_ctx)
    for key in ("origin", "dream_kind", "category", "categories", "first_seen_at",
                "last_seen_at", "encounter_count", "epistemic_status",
                "dream_state"):
        assert row.get(key) is None, key
    assert "hunter2" not in row["text"]


def test_drm_10_1_memory_row_dream_payload_gets_dream_reopen(mcp_ctx):
    """DRM-10.1: a Dream payload row carries the DRM-3.9 reopen fields."""
    from mem0_adapter import conversation_mcp as mcp

    row = mcp._memory_row(
        {"id": "dream-1", "memory": "Synthesized text", "score": 0.7,
         "metadata": {"origin": "dream", "host": "dream", "session_id": "s",
                      "dream_kind": "synthesis", "epistemic_status": "inferred",
                      "dream_state": "active"}}, mcp_ctx)
    assert row["reopen_kind"] == "none"
    assert row["reopen_reason"] == "dream-artifact"
    assert row["source_harness"] == "dream"
    assert row["provenance_quality"] == "dream"
    assert row["actionable"] is False
    assert "memory_sources" in row["agent_instruction"]


# ================================================================ DRM-10.2 memory_list


def _listing_item(mid, created_at, *, archived=False, text=None, **meta_extra):
    meta = {"session_id": f"sess-{mid}", "host": "vscode",
            "workspace_path": "C:/proj", "project_id": "proj-mcp",
            "session_start": created_at, "tags": []}
    if archived:
        meta["archived"] = True
    meta.update(meta_extra)
    return {"id": mid, "memory": text or f"Text for {mid}", "score": 0.5,
            "created_at": created_at, "metadata": meta}


def test_drm_10_2_memory_list_overfetches_and_hides_archived(mcp_ctx, mcp_cfg, mem):
    """DRM-10.2: get_all(filtered by user_id, top_k=min(300, limit*3)), archived hidden."""
    from mem0_adapter import conversation_mcp as mcp

    mem.all_memories = [
        _listing_item("a-old", "2026-12-01T00:00:00Z"),
        _listing_item("a-arch", "2026-12-05T00:00:00Z", archived=True),
        _listing_item("a-new", "2026-12-03T00:00:00Z"),
        _listing_item("a-mid", "2026-12-02T00:00:00Z",
                      first_seen_at="2026-12-02T00:00:00Z", encounter_count=2,
                      origin="live"),
    ]
    out = mcp.call_memory_list(mcp_ctx, {"limit": 2})
    assert out["status"] == "ok"
    call = mem.get_all_calls[-1]
    assert call["filters"] == {"user_id": mcp_cfg.user_id}
    assert call["top_k"] == 6  # min(300, 2 * 3)
    assert out["count"] == 2
    assert [r["id"] for r in out["memories"]] == ["a-new", "a-mid"]
    row = out["memories"][1]
    assert row["first_seen_at"] == "2026-12-02T00:00:00Z"
    assert row["encounter_count"] == 2
    assert row["origin"] == "live"


@pytest.mark.parametrize("limit,expected", [(1, 3), (20, 60), (100, 300)])
def test_drm_10_2_memory_list_top_k_cap(mcp_ctx, mem, limit, expected):
    """DRM-10.2: over-fetch is min(300, limit * 3)."""
    from mem0_adapter import conversation_mcp as mcp

    mem.all_memories = []
    out = mcp.call_memory_list(mcp_ctx, {"limit": limit})
    assert out["status"] == "ok"
    assert mem.get_all_calls[-1]["top_k"] == expected


def test_drm_10_2_memory_list_sorted_desc_with_limit(mcp_ctx, mem):
    """DRM-10.2: rows sort by created_at descending before truncation."""
    from mem0_adapter import conversation_mcp as mcp

    mem.all_memories = [
        _listing_item("x1", "2026-12-01T00:00:00Z"),
        _listing_item("x3", "2026-12-07T00:00:00Z"),
        _listing_item("x2", "2026-12-03T00:00:00Z"),
    ]
    out = mcp.call_memory_list(mcp_ctx, {"limit": 3})
    assert [r["id"] for r in out["memories"]] == ["x3", "x2", "x1"]


def test_drm_10_2_memory_list_archived_only_returns_empty(mcp_ctx, mem):
    """DRM-10.2: when every fetched point is archived, the result is empty."""
    from mem0_adapter import conversation_mcp as mcp

    mem.all_memories = [
        _listing_item("z1", "2026-12-01T00:00:00Z", archived=True),
        _listing_item("z2", "2026-12-02T00:00:00Z", archived=True),
    ]
    out = mcp.call_memory_list(mcp_ctx, {"limit": 20})
    assert out == {"status": "ok", "count": 0, "memories": []}


# ================================================================ DRM-0.7 write lock


class _SpyLock:
    def __init__(self, log):
        self.log = log

    def __call__(self, cfg, timeout=None, **kwargs):
        self.log.append({"cfg": cfg, "timeout": timeout, "kwargs": kwargs})
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _BusyLock:
    def __init__(self, *a, **k):
        pass

    def __enter__(self):
        from mem0_adapter import locks

        raise locks.LockTimeout("qdrant write lock busy")

    def __exit__(self, *exc):
        return False


def test_drm_0_7_memory_update_takes_write_lock(mcp_ctx, mem, monkeypatch):
    """DRM-0.7: memory_update runs mem.update under the qdrant write lock (5 s)."""
    from mem0_adapter import conversation_mcp as mcp
    from mem0_adapter import locks

    calls = []
    monkeypatch.setattr(locks, "qdrant_write_lock", _SpyLock(calls))
    mem.qdrant.add_point("upd-1", {"data": "old text", "hash": md5("old text")})
    out = mcp.call_memory_update(mcp_ctx, {"memory_id": "upd-1", "text": "new text"})
    assert out["status"] == "ok"
    assert calls and calls[0]["cfg"] is mcp_ctx.cfg
    assert calls[0]["timeout"] == pytest.approx(5.0)
    assert mem.update_calls and mem.update_calls[-1]["id"] == "upd-1"
    assert mem.qdrant.points["upd-1"]["data"] == "new text"


def test_drm_0_7_memory_update_lock_timeout_changes_nothing(mcp_ctx, mem, monkeypatch):
    """DRM-0.7 / DESIGN §14.15: lock timeout -> retryable write-lock-timeout, no write."""
    from mem0_adapter import conversation_mcp as mcp
    from mem0_adapter import locks

    monkeypatch.setattr(locks, "qdrant_write_lock", _BusyLock)
    mem.qdrant.add_point("upd-2", {"data": "keep me", "hash": md5("keep me")})
    out = mcp.call_memory_update(mcp_ctx, {"memory_id": "upd-2", "text": "changed"})
    assert out["status"] == "error"
    assert out["retryable"] is True
    assert out["reason"] == "write-lock-timeout"
    assert out["memory_id"] == "upd-2"
    assert mem.update_calls == []
    assert mem.qdrant.points["upd-2"]["data"] == "keep me"


def test_drm_0_7_memory_update_tags_patch_rev_bump(mcp_ctx, shared_store, monkeypatch):
    """DRM-0.7: the tag patch runs inside the lock and bumps payload rev to 1."""
    from mem0_adapter import conversation_mcp as mcp
    from mem0_adapter import locks

    mem = shared_store
    calls = []
    monkeypatch.setattr(locks, "qdrant_write_lock", _SpyLock(calls))
    mem.qdrant.add_point("upd-3", {"data": "tagged", "hash": md5("tagged")})
    out = mcp.call_memory_update(mcp_ctx, {"memory_id": "upd-3", "text": "tagged v2",
                                           "tags": ["qdrant"]})
    assert out["status"] == "ok"
    assert calls and calls[0]["cfg"] is mcp_ctx.cfg
    payload = mem.qdrant.points["upd-3"]
    assert payload["tags"] == ["qdrant"]
    assert int(payload.get("rev") or 0) == 1
    assert payload["data"] == "tagged v2"


def test_drm_0_7_memory_delete_takes_write_lock_and_tombstones(mcp_ctx, mem, monkeypatch):
    """DRM-0.7: memory_delete runs delete + tombstone under the write lock (5 s)."""
    from mem0_adapter import conversation_mcp as mcp
    from mem0_adapter import locks

    calls = []
    monkeypatch.setattr(locks, "qdrant_write_lock", _SpyLock(calls))
    mem.qdrant.add_point("del-1", {"data": "delete me", "hash": md5("delete me")})
    out = mcp.call_memory_delete(mcp_ctx, {"memory_id": "del-1"})
    assert out["status"] == "ok"
    assert out["tombstoned"] is True
    assert calls and calls[0]["cfg"] is mcp_ctx.cfg
    assert calls[0]["timeout"] == pytest.approx(5.0)
    assert mem.delete_calls == ["del-1"]
    assert "del-1" not in mem.qdrant.points


def test_drm_0_7_memory_delete_lock_timeout_deletes_nothing(mcp_ctx, mem, monkeypatch):
    """DESIGN §14.15: delete lock timeout returns write-lock-timeout before any change."""
    from mem0_adapter import conversation_mcp as mcp
    from mem0_adapter import locks

    monkeypatch.setattr(locks, "qdrant_write_lock", _BusyLock)
    mem.qdrant.add_point("del-2", {"data": "keep me", "hash": md5("keep me")})
    out = mcp.call_memory_delete(mcp_ctx, {"memory_id": "del-2"})
    assert out["status"] == "error"
    assert out["retryable"] is True
    assert out["reason"] == "write-lock-timeout"
    assert out["memory_id"] == "del-2"
    assert mem.delete_calls == []
    assert "del-2" in mem.qdrant.points
    assert mcp_ctx.registry.get_tombstone("del-2") is None


def test_drm_0_7_memory_update_provider_failure_keeps_provider_error(mcp_ctx, mem, monkeypatch):
    """Existing behavior: a provider failure stays a provider error, not a lock error."""
    from mem0_adapter import conversation_mcp as mcp
    from mem0_adapter import locks

    calls = []
    monkeypatch.setattr(locks, "qdrant_write_lock", _SpyLock(calls))
    mem.fail_update = RuntimeError("llm unreachable")
    out = mcp.call_memory_update(mcp_ctx, {"memory_id": "upd-x", "text": "t"})
    assert out["status"] == "error"
    assert out["reason"] == "llm unreachable"
    assert calls, "the write lock must still be taken around the call"
