"""Conversation MCP unit tests (DESIGN §14). TC-MCP-02, TC-MCP-05, TC-MCP-07.

These exercise the pure JSON-RPC layer + tool dispatch against a scratch cfg/registry/
index (no LLM, no Qdrant). The archive index is populated directly.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
for p in (ROOT / "adapter", ROOT / "adapter" / "core"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from mem0_adapter import archive_index as ai
from mem0_adapter import conversation_mcp as mcp
from mem0_adapter.config import load_config


def _cfg(tmp_path):
    return load_config(data_dir=tmp_path / "data", env={"MEM0_USER_ID": "smoke-test"})


def _ctx(tmp_path):
    cfg = _cfg(tmp_path)
    idx = ai.ArchiveIndex(ai.index_path(cfg))
    idx.upsert(session_id="s-alpha", machine=cfg.machine_id,
               user_text="how do we configure the retry policy",
               assistant_text="we use exponential backoff capped at five seconds",
               origin="live", host="vscode", workspace="C:/proj/alpha", project="projA",
               session_start="2026-01-05T00:00:00Z", archive_path="C:/arch/s-alpha")
    idx.upsert(session_id="s-beta", machine=cfg.machine_id,
               user_text="migrate the database to postgres",
               assistant_text="ran the alembic migration against postgres 16",
               origin="backfill", host="vscode", workspace="C:/proj/beta", project="projB",
               session_start="2026-03-10T00:00:00Z", archive_path="C:/arch/s-beta")
    from mem0_adapter.provenance import open_registry
    reg = open_registry(cfg)
    return mcp.ConversationContext(cfg, registry=reg, archive_index=idx)


# ---------------------------------------------------------------- TC-MCP-02 filters


def test_mcp_02_project_filter(tmp_path):
    ctx = _ctx(tmp_path)
    try:
        res = mcp.call_conversation_search(ctx, {"query": "postgres", "project": "projB"})
        assert [r["session_id"] for r in res["results"]] == ["s-beta"]
        # wrong project -> nothing
        res2 = mcp.call_conversation_search(ctx, {"query": "postgres", "project": "projA"})
        assert res2["results"] == []
    finally:
        ctx.close()


def test_mcp_02_date_range_filter(tmp_path):
    ctx = _ctx(tmp_path)
    try:
        res = mcp.call_conversation_search(
            ctx, {"query": "retry OR postgres",
                  "date_from": "2026-02-01T00:00:00Z", "date_to": "2026-12-31T00:00:00Z"})
        ids = {r["session_id"] for r in res["results"]}
        assert ids == {"s-beta"}  # s-alpha (Jan) excluded by date_from
    finally:
        ctx.close()


# ---------------------------------------------------------------- TC-MCP-05 missing


def test_mcp_05_open_missing_names_archive(tmp_path):
    ctx = _ctx(tmp_path)
    try:
        with pytest.raises(mcp.ToolInputError) as ei:
            mcp.call_conversation_open(ctx, {"session_id": "does-not-exist"})
        msg = str(ei.value).lower()
        assert "archive" in msg
    finally:
        ctx.close()


def test_mcp_05_missing_never_fabricates_path(tmp_path):
    ctx = _ctx(tmp_path)
    try:
        resp = mcp.handle_request(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
             "params": {"name": "conversation_open",
                        "arguments": {"session_id": "nope"}}}, ctx)
        assert resp["result"]["isError"] is True
        text = resp["result"]["content"][0]["text"]
        assert "markdown_path" not in text  # never a fake path
    finally:
        ctx.close()


# ---------------------------------------------------------------- TC-MCP-07 identity


def test_mcp_07_no_user_id_argument_on_any_tool():
    for tool in mcp.TOOL_DEFS:
        props = set(tool["inputSchema"].get("properties", {}))
        assert "user_id" not in props
        if tool["name"] in ("conversation_search", "conversation_list", "conversation_open"):
            assert "machine" in props
        else:
            assert "machine" not in props


def test_mcp_07_reads_default_to_all_machines(tmp_path):
    ctx = _ctx(tmp_path)
    try:
        ctx.archive_index.upsert(session_id="s-foreign", machine="other-pc",
                                 user_text="postgres on the other machine",
                                 assistant_text="postgres there too")
        res = mcp.call_conversation_search(ctx, {"query": "postgres"})
        machines = {r["machine"] for r in res["results"]}
        assert machines == {ctx.machine_id, "other-pc"}
    finally:
        ctx.close()


def test_mcp_07_machine_argument_narrows_reads(tmp_path):
    ctx = _ctx(tmp_path)
    try:
        ctx.archive_index.upsert(session_id="s-foreign", machine="other-pc",
                                 user_text="postgres on the other machine",
                                 assistant_text="postgres there too")
        res = mcp.call_conversation_search(
            ctx, {"query": "postgres", "machine": ctx.machine_id}
        )
        assert all(r["machine"] == ctx.machine_id for r in res["results"])
        assert "s-foreign" not in [r["session_id"] for r in res["results"]]
    finally:
        ctx.close()


# ---------------------------------------------------------------- protocol plumbing


def test_tools_list_and_initialize(tmp_path):
    ctx = _ctx(tmp_path)
    try:
        init = mcp.handle_request({"jsonrpc": "2.0", "id": 0, "method": "initialize",
                                   "params": {"protocolVersion": "2024-11-05"}}, ctx)
        assert init["result"]["serverInfo"]["name"] == "mem0-companion"
        listing = mcp.handle_request({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, ctx)
        names = {t["name"] for t in listing["result"]["tools"]}
        assert {"conversation_search", "conversation_open",
                "conversation_list", "memory_sources"} <= names
        assert "memory_search" in names
        assert mcp.handle_request({"method": "notifications/initialized"}, ctx) is None
    finally:
        ctx.close()


def test_unknown_method_and_bad_args(tmp_path):
    ctx = _ctx(tmp_path)
    try:
        err = mcp.handle_request({"jsonrpc": "2.0", "id": 9, "method": "bogus/method"}, ctx)
        assert err["error"]["code"] == -32601
        bad = mcp.handle_request(
            {"jsonrpc": "2.0", "id": 10, "method": "tools/call",
             "params": {"name": "conversation_search", "arguments": {"query": "x", "user_id": "z"}}},
            ctx)
        assert bad["result"]["isError"] is True
    finally:
        ctx.close()


# ---------------------------------------------------------------- F7 memory_sources fields


def test_f7_memory_sources_returns_full_fields(tmp_path):
    ctx = _ctx(tmp_path)
    try:
        ctx.registry.upsert_session(ctx.machine_id, "s-alpha", {
            "origin": "live", "source_agent": "vscode-copilot", "parser": "copilot-events",
            "parser_version": "1", "title": "retry policy chat",
            "repo_root": "C:/proj/alpha", "branch": "main", "host": "vscode",
            "workspace_path": "C:/proj/alpha", "project_id": "projA",
            "session_start": "2026-01-05T00:00:00Z"})
        ctx.registry.link_memory("mem-f7", ctx.machine_id, "s-alpha", event_range=(0, 3))
        out = mcp.call_memory_sources(ctx, {"memory_id": "mem-f7"})
        for key in ("source_agent", "title", "workspace", "repo_root", "branch",
                    "host", "project", "archive_path", "event_range", "sync_state"):
            assert key in out, key
        assert out["source_agent"] == "vscode-copilot"
        assert out["title"] == "retry policy chat"
        assert out["repo_root"] == "C:/proj/alpha"
        assert out["branch"] == "main"
        assert out["event_range"] == [0, 3]
    finally:
        ctx.close()


def test_f7_memory_sources_unknown_id_returns_a_stop_contract(tmp_path):
    """A memory with no provenance must end the probe loop, not invite retries."""
    ctx = _ctx(tmp_path)
    try:
        out = mcp.call_memory_sources(ctx, {"memory_id": "ghost"})
        assert out["status"] == "no-provenance"
        assert out["reopen_kind"] == "none"
        assert out["actionable"] is False
        assert "do not probe" in out["agent_instruction"].lower()
    finally:
        ctx.close()


# ---------------------------------------------------------------- F10 audit sink


class _AuditSink:
    """Collects record() kwargs instead of writing files."""

    def __init__(self):
        self.records: list[dict] = []

    def record(self, **kwargs):
        self.records.append(kwargs)


def _audit_ctx(tmp_path):
    cfg = _cfg(tmp_path)
    idx = ai.ArchiveIndex(ai.index_path(cfg))
    from mem0_adapter.provenance import open_registry
    reg = open_registry(cfg)
    sink = _AuditSink()
    return mcp.ConversationContext(cfg, registry=reg, archive_index=idx, audit=sink), sink


def test_f10_tools_call_records_one_line(tmp_path):
    ctx, sink = _audit_ctx(tmp_path)
    try:
        resp = mcp.handle_request(
            {"jsonrpc": "2.0", "id": 7, "method": "tools/call",
             "params": {"name": "conversation_search",
                        "arguments": {"query": "postgres"}}}, ctx)
        assert resp["result"]["isError"] is not True
        assert len(sink.records) == 1
        rec = sink.records[0]
        assert rec["server"] == "mem0-companion"
        assert rec["tool"] == "conversation_search"
        assert rec["status"] == "ok"
        assert rec["rpc_id"] == 7
        assert rec["arguments"] == {"query": "postgres"}
        assert rec["result"]["count"] == 0  # empty index; shape is what matters
        assert rec["error"] is None
        assert rec["duration_ms"] >= 0
    finally:
        ctx.close()


def test_f10_error_call_records_error(tmp_path):
    ctx, sink = _audit_ctx(tmp_path)
    try:
        resp = mcp.handle_request(
            {"jsonrpc": "2.0", "id": 8, "method": "tools/call",
             "params": {"name": "conversation_open",
                        "arguments": {"session_id": "nope"}}}, ctx)
        assert resp["result"]["isError"] is True
        assert len(sink.records) == 1
        rec = sink.records[0]
        assert rec["status"] == "error"
        assert isinstance(rec["error"], mcp.ToolInputError)
        assert rec["result"] is None
    finally:
        ctx.close()


def test_f10_initialize_logged_once(tmp_path):
    ctx, sink = _audit_ctx(tmp_path)
    try:
        for i in range(3):
            mcp.handle_request({"jsonrpc": "2.0", "id": i, "method": "initialize",
                                "params": {"clientInfo": {"name": "copilot-cli"}}}, ctx)
        assert len(sink.records) == 1
        rec = sink.records[0]
        assert rec["kind"] == "initialize"
        assert rec["client"] == {"name": "copilot-cli"}
    finally:
        ctx.close()


def test_f10_ping_and_tools_list_not_logged(tmp_path):
    ctx, sink = _audit_ctx(tmp_path)
    try:
        mcp.handle_request({"jsonrpc": "2.0", "id": 1, "method": "ping"}, ctx)
        mcp.handle_request({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, ctx)
        mcp.handle_request({"method": "notifications/initialized"}, ctx)
        mcp.handle_request({"jsonrpc": "2.0", "id": 3, "method": "bogus/method"}, ctx)
        assert sink.records == []
    finally:
        ctx.close()


def test_f10_audit_failure_does_not_break_call(tmp_path):
    class _Boom:
        def record(self, **kwargs):
            raise RuntimeError("audit down")

    cfg = _cfg(tmp_path)
    idx = ai.ArchiveIndex(ai.index_path(cfg))
    from mem0_adapter.provenance import open_registry
    ctx = mcp.ConversationContext(cfg, registry=open_registry(cfg),
                                  archive_index=idx, audit=_Boom())
    try:
        resp = mcp.handle_request(
            {"jsonrpc": "2.0", "id": 9, "method": "tools/call",
             "params": {"name": "conversation_search",
                        "arguments": {"query": "postgres"}}}, ctx)
        assert resp["result"]["isError"] is not True
        assert resp["result"]["content"][0]["text"]
    finally:
        ctx.close()


# ------------------------------------------------ HP-1: --data-dir CLI flag (T-MCP-DIR)


def test_hp1_main_parses_data_dir_and_plugin_data_dir(tmp_path, monkeypatch):
    """T-MCP-DIR-01: both flag spellings reach load_config as data_dir."""
    import io

    calls = []

    def fake_load_config(**kw):
        calls.append(kw)
        return _cfg(tmp_path)

    class _Ctx:
        def __init__(self, cfg):
            pass

        def close(self):
            pass

    monkeypatch.setattr("mem0_adapter.config.load_config", fake_load_config)
    monkeypatch.setattr(mcp, "ConversationContext", _Ctx)
    monkeypatch.setattr("mem0_adapter.mcp_audit.configure", lambda cfg: None)
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))

    assert mcp.main(["--data-dir", str(tmp_path / "target")]) == 0
    assert mcp.main(["--plugin-data-dir", str(tmp_path / "target2")]) == 0
    assert len(calls) == 2
    assert calls[0].get("data_dir") == str(tmp_path / "target")
    assert calls[1].get("data_dir") == str(tmp_path / "target2")


def test_hp1_explicit_data_dir_precedence_over_env_and_file(tmp_path, monkeypatch):
    """T-MCP-DIR-03: flag wins over env and config.json; os.environ untouched."""
    import io

    target = tmp_path / "target"
    env_dir = tmp_path / "env-dir"
    file_dir = tmp_path / "file-dir"
    for d in (target, env_dir, file_dir):
        d.mkdir()
    (file_dir / "config.json").write_text(
        json.dumps({"data_dir": str(file_dir)}), encoding="utf-8")

    monkeypatch.setenv("MEM0_CODE_DATA_DIR", str(env_dir))
    monkeypatch.setenv("PLUGIN_OPTION_DATA_DIR", str(env_dir))
    before = dict(os.environ)

    seen = {}
    from mem0_adapter import config as config_mod

    _real_load = config_mod.load_config

    def spy_load_config(**kw):
        cfg = _real_load(**kw)
        seen["cfg_data_dir"] = Path(cfg.data_dir)
        return cfg

    monkeypatch.setattr(config_mod, "load_config", spy_load_config)

    class _Ctx:
        def __init__(self, cfg):
            pass

        def close(self):
            pass

    monkeypatch.setattr(mcp, "ConversationContext", _Ctx)
    monkeypatch.setattr("mem0_adapter.mcp_audit.configure", lambda cfg: None)
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))

    assert mcp.main(["--data-dir", str(target)]) == 0
    assert seen["cfg_data_dir"] == target.resolve() or seen["cfg_data_dir"] == target
    assert dict(os.environ) == before
