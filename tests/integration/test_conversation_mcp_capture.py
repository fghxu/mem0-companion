"""Conversation MCP integration (DESIGN §14). TC-MCP-01, 03, 04, 06, 08.

Uses the real capture pipeline (FakeMemory seam — no LLM/Qdrant) to build the archive +
registry row, which in turn builds the FTS archive index incrementally (step 4b). Then the
MCP tools query that scratch data end-to-end.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
for p in (ROOT / "adapter", ROOT / "adapter" / "core"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import mem0_adapter.local_swap as swp
from mem0_adapter import archive_index as ai
from mem0_adapter import capture
from mem0_adapter import conversation_mcp as mcp
from mem0_adapter.config import load_config
from mem0_adapter.provenance import open_registry

sys.path.insert(0, str(ROOT / "tests" / "integration"))
from test_capture import FakeMemory  # reuse the offline memory seam


# ----------------------------------------------------------------- fixtures


@pytest.fixture
def cfg(tmp_path):
    return load_config(data_dir=tmp_path / "cfg", env={"MEM0_USER_ID": "smoke-test"})


def _events(session_id, *pairs):
    evs = [{
        "type": "session.start",
        "data": {"sessionId": session_id, "startTime": "2026-02-01T00:00:00Z",
                 "selectedModel": "gpt-5", "producer": "vscode-copilot-migration",
                 "context": {"cwd": "C:/proj/alpha"}},
    }]
    for role, text in pairs:
        evs.append({"type": f"{role}.message", "data": {"content": text}})
    return evs


def _write_session(tmp_path, session_id, events):
    sdir = tmp_path / "session-state" / session_id
    sdir.mkdir(parents=True, exist_ok=True)
    (sdir / "events.jsonl").write_text(
        "\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")
    return sdir


def _ctx(cfg):
    reg = open_registry(cfg)
    idx = ai.ArchiveIndex(ai.index_path(cfg))
    return mcp.ConversationContext(cfg, registry=reg, archive_index=idx)


# ---------------------------------------------------------------- TC-MCP-01


def test_mcp_01_search_hits_session_with_excerpt(cfg, tmp_path, monkeypatch):
    fake = FakeMemory()
    monkeypatch.setattr(swp, "memory", lambda: fake)
    sid = "sess-search"
    sdir = _write_session(tmp_path, sid, _events(
        sid,
        ("user", "how should we configure the retry policy for the API client"),
        ("assistant", "use exponential backoff capped at five seconds with jitter"),
    ))
    res = capture.capture_session(sid, reason="stop", cfg=cfg, repo=None,
                                  hook_input={"session_id": sid, "cwd": "C:/proj/alpha",
                                              "transcript_path": str(sdir / "events.jsonl")})
    assert res["status"] == "semantic-succeeded"

    ctx = _ctx(cfg)
    try:
        out = mcp.call_conversation_search(ctx, {"query": "exponential backoff"})
        assert out["count"] >= 1
        hit = out["results"][0]
        assert hit["session_id"] == sid
        assert hit["archive_path"]
        assert "backoff" in hit["matched_excerpt"].lower()
    finally:
        ctx.close()


# ---------------------------------------------------------------- TC-MCP-03


def test_mcp_03_open_guaranteed_markdown(cfg, tmp_path, monkeypatch):
    fake = FakeMemory()
    monkeypatch.setattr(swp, "memory", lambda: fake)
    sid = "sess-open"
    sdir = _write_session(tmp_path, sid, _events(
        sid, ("user", "document the retry policy"),
        ("assistant", "exponential backoff capped at five seconds")))
    capture.capture_session(sid, reason="stop", cfg=cfg,
                            hook_input={"session_id": sid, "cwd": "C:/proj/alpha",
                                        "transcript_path": str(sdir / "events.jsonl")})
    ctx = _ctx(cfg)
    try:
        out = mcp.call_conversation_open(ctx, {"session_id": sid})
        assert out["status"] == "ok"
        md = Path(out["markdown_path"])
        assert md.is_file()
        assert "exponential backoff capped at five seconds" in md.read_text(encoding="utf-8")
        # VS Code host: the archive is the reopen path; the CLI command is
        # terminal-only and must not be presented as an IDE reopen.
        assert out["resume_command"] is None
        assert out["terminal_cli_resume"] == f"copilot --resume {sid}"
        assert out["terminal_cli_only"] is True
        assert out["ui_steps"]
    finally:
        ctx.close()


# ---------------------------------------------------------------- TC-MCP-04


def test_mcp_04_local_harness_resume_null(cfg, tmp_path, monkeypatch):
    fake = FakeMemory()
    monkeypatch.setattr(swp, "memory", lambda: fake)
    sid = "sess-local"
    sdir = _write_session(tmp_path, sid, _events(
        sid, ("user", "local harness session about caching"),
        ("assistant", "we added a redis cache layer")))
    capture.capture_session(sid, reason="stop", cfg=cfg,
                            hook_input={"session_id": sid, "cwd": "C:/proj/alpha",
                                        "transcript_path": str(sdir / "events.jsonl")})
    # Flip the registry row to a local-harness parser (imported/local sessions are exempt).
    reg = open_registry(cfg)
    try:
        reg.upsert_session(cfg.machine_id, sid, {"parser": "local-chatsessions"})
    finally:
        reg.close()

    ctx = _ctx(cfg)
    try:
        out = mcp.call_conversation_open(ctx, {"session_id": sid})
        assert out["status"] == "ok"
        assert out["resume_command"] is None
        assert Path(out["markdown_path"]).is_file()
    finally:
        ctx.close()


# ---------------------------------------------------------------- TC-MCP-06


def test_mcp_06_memory_sources_provenance(cfg, tmp_path, monkeypatch):
    fake = FakeMemory()
    monkeypatch.setattr(swp, "memory", lambda: fake)
    sid = "sess-src"
    sdir = _write_session(tmp_path, sid, _events(
        sid, ("user", "what database are we using"),
        ("assistant", "postgres 16 with pgbouncer")))
    res = capture.capture_session(sid, reason="stop", cfg=cfg,
                                  hook_input={"session_id": sid, "cwd": "C:/proj/alpha",
                                              "transcript_path": str(sdir / "events.jsonl")})
    mem_id = res["memory_ids"][0]
    ctx = _ctx(cfg)
    try:
        out = mcp.call_memory_sources(ctx, {"memory_id": mem_id})
        assert out["session_id"] == sid
        assert out["archive_path"]
        assert out["event_range"] == [0, 1]
        assert out["sync_state"] == "synced"
    finally:
        ctx.close()


# ---------------------------------------------------------------- TC-MCP-08 incremental


def test_mcp_08_new_session_searchable_without_rebuild(cfg, tmp_path, monkeypatch):
    fake = FakeMemory()
    monkeypatch.setattr(swp, "memory", lambda: fake)
    # First session captured + indexed.
    s1 = "sess-first"
    d1 = _write_session(tmp_path, s1, _events(
        s1, ("user", "topic about kafka consumers"),
        ("assistant", "we tuned the kafka consumer group")))
    capture.capture_session(s1, reason="stop", cfg=cfg,
                            hook_input={"session_id": s1, "cwd": "C:/proj/alpha",
                                        "transcript_path": str(d1 / "events.jsonl")})
    ctx = _ctx(cfg)
    try:
        assert mcp.call_conversation_search(ctx, {"query": "kafka"})["count"] == 1
        # Second session captured — must be searchable with NO full rebuild.
        s2 = "sess-second"
        d2 = _write_session(tmp_path, s2, _events(
            s2, ("user", "topic about grpc streaming"),
            ("assistant", "we enabled grpc bidirectional streaming")))
        capture.capture_session(s2, reason="stop", cfg=cfg,
                                hook_input={"session_id": s2, "cwd": "C:/proj/alpha",
                                            "transcript_path": str(d2 / "events.jsonl")})
        # Same open index connection sees the new row.
        out = mcp.call_conversation_search(ctx, {"query": "grpc"})
        assert out["count"] == 1
        assert out["results"][0]["session_id"] == s2
        assert ctx.archive_index.count() == 2
    finally:
        ctx.close()
