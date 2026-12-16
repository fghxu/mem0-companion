"""T-FED-* — cross-harness federation (HP-2, TDD Phase 3).

A primary data dir (e.g. ``vscode-copilot-plugin``) federates read-only with
sibling ``*-plugin`` data dirs (``claude-code-plugin``, ``codex-plugin``) that
hold their own ``provenance.db`` / ``archive-index.db`` under different
``machine_id`` values. Writes always stay in the primary.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from mem0_adapter import archive_index as ai
from mem0_adapter.federation import (
    FederatedArchiveIndex,
    FederatedRegistry,
    discover_sibling_data_dirs,
)
from mem0_adapter.provenance import Registry


def _reg(dir_path: Path) -> Registry:
    dir_path.mkdir(parents=True, exist_ok=True)
    return Registry(dir_path / "provenance.db")


def _idx(dir_path: Path) -> ai.ArchiveIndex:
    dir_path.mkdir(parents=True, exist_ok=True)
    return ai.ArchiveIndex(dir_path / "archive-index.db")


def _meta(**kw):
    base = {"host": "claude-code", "origin": "live", "source_agent": "claude-code",
            "parser": "claude-code-jsonl", "parser_version": "1",
            "session_start": "2026-12-16T10:00:00Z"}
    base.update(kw)
    return base


# ------------------------------------------------------------------ T-FED-01


def test_discover_sibling_data_dirs_finds_only_db_dirs_excluding_primary(tmp_path):
    root = tmp_path / ".mem0"
    primary = root / "vscode-copilot-plugin"
    claude = root / "claude-code-plugin"
    codex = root / "codex-plugin"
    empty = root / "empty-plugin"
    for d in (primary, claude, codex, empty):
        d.mkdir(parents=True)
    (claude / "provenance.db").write_bytes(b"x")
    (codex / "archive-index.db").write_bytes(b"x")
    (primary / "provenance.db").write_bytes(b"x")

    sibs = discover_sibling_data_dirs(primary)

    assert sibs == sorted([claude.resolve(), codex.resolve()])
    assert primary.resolve() not in sibs
    assert empty.resolve() not in sibs
    # inspect-only: discovery must never create files
    assert list(empty.iterdir()) == []


# ------------------------------------------------------------------ T-FED-02


def test_federated_registry_primary_wins_and_cross_machine_fallback(tmp_path):
    primary = _reg(tmp_path / "primary")
    sibling = _reg(tmp_path / "sib")
    primary.upsert_session("m-main", "p", _meta(host="copilot-cli"))
    sibling.upsert_session("m-claude", "s", _meta(host="claude-code"))

    fed = FederatedRegistry(primary, [sibling])

    row = fed.get_session("m-claude", "s")
    assert row is not None and row["machine_id"] == "m-claude"
    # machine mismatch still resolves via session-id fallback
    row2 = fed.get_session("m-main", "s")
    assert row2 is not None and row2["session_id"] == "s"
    # primary wins for duplicate (machine, session)
    primary.upsert_session("m-claude", "s", _meta(host="copilot-cli", title="primary-copy"))
    assert fed.get_session("m-claude", "s")["title"] == "primary-copy"


# ------------------------------------------------------------------ T-FED-03


def test_federated_registry_reads_sibling_memories_and_tombstones(tmp_path):
    primary = _reg(tmp_path / "primary")
    sibling = _reg(tmp_path / "sib")
    sibling.upsert_session("m-claude", "s", _meta())
    sibling.link_memory("mem-1", "m-claude", "s", tags=["redis"])
    sibling.link_memory("mem-2", "m-claude", "s")
    sibling.tombstone("mem-2", reason="user-delete")
    sibling.link_memory("mem-3", "m-claude", "s")
    sibling.mark_dup("mem-3", dup_of="mem-1", similarity=0.9)

    fed = FederatedRegistry(primary, [sibling])

    mem = fed.get_memory("mem-1")
    assert mem is not None and mem["tags"] == ["redis"]
    sess = fed.session_for_memory("mem-1")
    assert sess is not None and sess["session_id"] == "s"
    assert fed.get_tombstone("mem-2") is not None
    assert fed.is_dup_marked("mem-3") is True
    assert fed.dup_marked_ids() == {"mem-3"}
    mems = fed.memories_for_session("m-claude", "s")
    assert {m["memory_id"] for m in mems} == {"mem-1", "mem-3"}


# ------------------------------------------------------------------ T-FED-04


def test_federated_registry_list_sessions_merges_dedupes_and_sorts(tmp_path):
    primary = _reg(tmp_path / "primary")
    sibling = _reg(tmp_path / "sib")
    primary.upsert_session("m-main", "a", _meta(session_start="2026-12-10T00:00:00Z"))
    primary.upsert_session("m-main", "c", _meta(session_start="2026-12-12T00:00:00Z"))
    sibling.upsert_session("m-claude", "b", _meta(session_start="2026-12-11T00:00:00Z"))
    # duplicate (machine, session) across registries -> appears once
    sibling.upsert_session("m-main", "c", _meta(session_start="2026-12-12T00:00:00Z"))

    fed = FederatedRegistry(primary, [sibling])

    rows = fed.list_sessions()
    ids = [(r["machine_id"], r["session_id"]) for r in rows]
    assert ids == [("m-main", "a"), ("m-claude", "b"), ("m-main", "c")]
    limited = fed.list_sessions(limit=2)
    assert [(r["machine_id"], r["session_id"]) for r in limited] == [
        ("m-main", "a"), ("m-claude", "b")
    ]


# ------------------------------------------------------------------ T-FED-05


def test_federated_registry_writes_only_primary_and_close_closes_all(tmp_path):
    primary_dir = tmp_path / "primary"
    sib_dir = tmp_path / "sib"
    primary = _reg(primary_dir)
    sibling = _reg(sib_dir)
    sibling.upsert_session("m-claude", "s", _meta())
    sib_db = sib_dir / "provenance.db"
    before = sib_db.read_bytes()

    fed = FederatedRegistry(primary, [sibling])
    fed.upsert_session("m-main", "p", _meta())
    fed.link_memory("mem-x", "m-main", "p", tags=["t"])
    fed.advance_cursor("m-main", "p", cursor=10, bytes_read=100)
    fed.set_archive_path("m-main", "p", str(tmp_path / "arch"))
    fed.update_memory_tags("mem-x", ["t2"])

    assert sib_db.read_bytes() == before
    assert fed.get_memory("mem-x")["tags"] == ["t2"]

    fed.close()
    assert primary.con is not None


# ------------------------------------------------------------------ T-FED-06


def test_federated_archive_index_searches_siblings_dedupes_and_writes_primary(tmp_path):
    pdir = tmp_path / "primary"
    sdir = tmp_path / "sib"
    pidx = _idx(pdir)
    sidx = _idx(sdir)
    pidx.upsert(session_id="p1", machine="m-main", user_text="redis caching decision",
                assistant_text="we chose redis", session_start="2026-12-10T00:00:00Z")
    sidx.upsert(session_id="s1", machine="m-claude", user_text="redis session on claude",
                assistant_text="redis it is", session_start="2026-12-11T00:00:00Z")
    # duplicate (machine, session_id) across both indexes
    sidx.upsert(session_id="p1", machine="m-main", user_text="redis duplicate entry",
                assistant_text="dup", session_start="2026-12-10T00:00:00Z")

    fed = FederatedArchiveIndex(pidx, [sidx])
    results = fed.search("redis", limit=10)
    keys = [(r["machine"], r["session_id"]) for r in results]
    assert len(keys) == len(set(keys))
    assert ("m-main", "p1") in keys and ("m-claude", "s1") in keys
    # primary relevance first
    assert keys[0] == ("m-main", "p1")
    limited = fed.search("redis", limit=1)
    assert len(limited) == 1

    fed.upsert(session_id="p2", machine="m-main", user_text="redis again",
               assistant_text="x", session_start="2026-12-12T00:00:00Z")
    assert pidx.count() == 2
    assert sidx.count() == 2
    fed.remove(session_id="p2", machine="m-main")
    assert pidx.count() == 1
    fed.close()


# ------------------------------------------------------------------ T-FED-07/08


class _Cfg:
    def __init__(self, data_dir: Path):
        self.data_dir = data_dir
        self.registry_path = data_dir / "provenance.db"
        self.machine_id = "m-main"


def test_conversation_context_federates_by_default_but_not_with_injected_slots(tmp_path):
    from mem0_adapter.conversation_mcp import ConversationContext, call_conversation_list

    root = tmp_path / ".mem0"
    cfg = _Cfg(root / "vscode-copilot-plugin")
    cfg.data_dir.mkdir(parents=True)
    sib = _reg(root / "codex-plugin")
    sib.upsert_session("m-codex", "sx", _meta(host="codex", title="sibling session"))
    sib.close()

    ctx1 = ConversationContext(cfg)
    try:
        listed = call_conversation_list(ctx1, {})
        ids = [r["session_id"] for r in listed["sessions"]]
        assert "sx" in ids
    finally:
        ctx1.close()

    # injected slots are never federated
    custom_reg = _reg(tmp_path / "custom")
    custom_idx = _idx(tmp_path / "custom")
    ctx2 = ConversationContext(cfg, registry=custom_reg, archive_index=custom_idx)
    try:
        listed2 = call_conversation_list(ctx2, {})
        assert [r["session_id"] for r in listed2["sessions"]] == []
    finally:
        ctx2.close()


def test_conversation_open_renders_sibling_archive_into_primary_renders(tmp_path):
    from mem0_adapter.conversation_mcp import ConversationContext, call_conversation_open

    root = tmp_path / ".mem0"
    cfg = _Cfg(root / "vscode-copilot-plugin")
    cfg.data_dir.mkdir(parents=True)
    sib_dir = root / "codex-plugin"
    sib_dir.mkdir(parents=True)
    sib = Registry(sib_dir / "provenance.db")
    archive = sib_dir / "archive" / "sx"
    archive.mkdir(parents=True)
    (archive / "events.jsonl").write_text(
        '{"type":"user_message","timestamp":"2026-12-16T10:00:00Z",'
        '"data":{"message":"what did we decide about redis?"}}\n'
        '{"type":"assistant_message","timestamp":"2026-12-16T10:00:05Z",'
        '"data":{"message":"redis with jitter"}}\n',
        encoding="utf-8",
    )
    sib.upsert_session("m-codex", "sx", _meta(host="codex", parser="copilot-events",
                                              archive_path=str(archive),
                                              workspace_path="C:/git/proj",
                                              title="sibling session"))
    sib.close()

    ctx = ConversationContext(cfg)
    try:
        res = call_conversation_open(ctx, {"session_id": "sx"})
        assert res["status"] == "ok"
        md = Path(res["markdown_path"])
        assert md.is_file()
        assert md.parent == cfg.data_dir / "renders"
        assert res["title"] == "sibling session"
        assert res["workspace_path"] == "C:/git/proj"
    finally:
        ctx.close()


# ------------------------------------------------------------------ T-FED-09


def test_local_swap_attach_reopen_status_finds_sibling_registry_session(tmp_path):
    from mem0_adapter import local_swap as swp

    root = tmp_path / ".mem0"
    cfg = _Cfg(root / "vscode-copilot-plugin")
    cfg.data_dir.mkdir(parents=True)
    sib_dir = root / "claude-code-plugin"
    sib_dir.mkdir(parents=True)
    sib = Registry(sib_dir / "provenance.db")
    archive = sib_dir / "archive" / "cc1"
    archive.mkdir(parents=True)
    (archive / "events.jsonl").write_text("{}\n", encoding="utf-8")
    sib.upsert_session("m-claude", "cc1", _meta(host="claude-code",
                                                archive_path=str(archive),
                                                title="claude session"))
    sib.close()

    hit = {"metadata": {"session_id": "cc1", "machine": "m-claude",
                        "host": "claude-code", "terminal": True}}
    swp._attach_reopen_status(cfg, [hit])

    # status fields merge onto the hit itself (local_swap contract)
    assert hit["reopenable"] is True
    assert hit.get("reopen_reason") != "no-archive"
    assert hit.get("archive_path") == str(archive)


def test_conversation_context_federates_each_auto_slot_independently(tmp_path):
    """TDD §0 item 4 (A4): injecting ONE slot must still federate the OTHER
    auto-opened slot; the injected slot itself is never wrapped."""
    from mem0_adapter.conversation_mcp import ConversationContext, call_conversation_list

    root = tmp_path / ".mem0"
    cfg = _Cfg(root / "vscode-copilot-plugin")
    cfg.data_dir.mkdir(parents=True)
    sib = _reg(root / "codex-plugin")
    sib.upsert_session("m-codex", "sx", _meta(host="codex", title="sibling session"))
    sib.close()
    sib_idx = _idx(root / "codex-plugin")
    sib_idx.upsert(session_id="sy", machine="m-codex", user_text="sibling archive text",
                   assistant_text="x", origin="live", host="codex",
                   session_start="2026-12-16T10:00:00Z", archive_path="C:/arch/sy")
    sib_idx.close()

    # only registry injected -> auto archive_index still federates
    custom_reg = _reg(tmp_path / "custom")
    ctx = ConversationContext(cfg, registry=custom_reg)
    try:
        assert ctx.registry is custom_reg  # injected slot never wrapped
        assert hasattr(ctx.archive_index, "siblings")  # auto slot federated
        res = ctx.archive_index.search("sibling archive")
        assert any(r["session_id"] == "sy" for r in res)
    finally:
        ctx.close()

    # only archive_index injected -> auto registry still federates
    custom_idx = _idx(tmp_path / "custom2")
    ctx2 = ConversationContext(cfg, archive_index=custom_idx)
    try:
        listed = call_conversation_list(ctx2, {})
        ids = [r["session_id"] for r in listed["sessions"]]
        assert "sx" in ids
    finally:
        ctx2.close()
