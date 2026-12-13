"""TC-MCP-08…13 — universal recall MCP surface.

Covers the review-sensitive MCP rules:
* no ``user_id`` argument; default scope is the configured ``global``;
* ``_meta`` comes from request params, not tool arguments;
* ``repo``/``dir`` use the client workspace, never the server cwd;
* returned memory text is redacted;
* provenance/reopen fields are attached;
* ``machine`` is an optional read filter on conversation tools.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
for path in (ROOT / "adapter", ROOT / "adapter" / "core"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

import memory_core
from mem0_adapter import conversation_mcp as mcp
from mem0_adapter import local_swap


class FakeCfg:
    user_id = "frank"
    search_scope = "global"
    top_k = 5
    host = "vscode"
    source_agent = "vscode-copilot"
    machine_id = "machine-1"


class FakeRegistry:
    def get_session(self, machine, session_id):
        return None


class FakeCtx:
    def __init__(self):
        self.cfg = FakeCfg()
        self.registry = FakeRegistry()
        self.repo_calls = []

    def repo_for(self, cwd):
        self.repo_calls.append(cwd)
        return SimpleNamespace(project_id="proj-client")


def _tool(name: str) -> dict:
    return next(tool for tool in mcp.TOOL_DEFS if tool["name"] == name)


def _result(memories: list[dict]):
    return memory_core.MemorySearchResult(True, len(memories), 0, memories)


def test_mcp_08_memory_search_schema_has_no_user_id():
    tool = _tool("memory_search")
    props = tool["inputSchema"]["properties"]
    assert "user_id" not in props
    assert "query" in props
    assert "scope" in props


def test_mcp_08_default_scope_uses_configured_global(monkeypatch):
    ctx = FakeCtx()
    captured = {}

    def fake_search(_store, _repo, _session_id, _query, **kwargs):
        captured.update(kwargs)
        return _result([])

    monkeypatch.setattr(local_swap, "local_search_memories", fake_search)
    mcp.call_memory_search(ctx, {"query": "deployment"})
    assert captured["scope"] == "global"


def test_mcp_09_memory_search_returns_provenance_and_reopen_fields(monkeypatch):
    ctx = FakeCtx()
    memory = {
        "id": "mem-1",
        "memory": "Use exponential backoff.",
        "score": 0.9,
        "metadata": {
            "host": "claude-code",
            "session_id": "sess-1",
            "machine": "machine-1",
            "provenance_quality": "full",
            "workspace_path": "C:/git/demo",
            "project_id": "proj-1",
        },
    }

    monkeypatch.setattr(
        local_swap,
        "local_search_memories",
        lambda *_args, **_kwargs: _result([memory]),
    )
    monkeypatch.setattr(
        mcp,
        "reopen",
        SimpleNamespace(
            status_for=lambda meta, _registry: {
                "source_harness": meta.get("host"),
                "provenance_quality": meta.get("provenance_quality"),
                "reopenable": True,
                "reopen_command": None,
                "archive_path": "C:/archive/sess-1",
                "reopen_reason": None,
            }
        ),
        raising=False,
    )

    out = mcp.call_memory_search(ctx, {"query": "backoff"})
    row = out["memories"][0]
    # PI-4.1 names memory_id; the existing contract uses id. Expose both.
    assert row["id"] == "mem-1"
    assert row["memory_id"] == "mem-1"
    for key in (
        "source_harness",
        "provenance_quality",
        "reopenable",
        "reopen_command",
        "archive_path",
        "reopen_reason",
    ):
        assert key in row
    assert row["source_harness"] == "claude-code"


def test_mcp_12_recorded_source_harness_wins(monkeypatch):
    ctx = FakeCtx()
    memory = {
        "id": "mem-1",
        "memory": "fact",
        "metadata": {"host": "codex", "session_id": "sess-1"},
    }
    monkeypatch.setattr(
        local_swap,
        "local_search_memories",
        lambda *_args, **_kwargs: _result([memory]),
    )
    monkeypatch.setattr(
        mcp,
        "reopen",
        SimpleNamespace(
            status_for=lambda meta, _registry: {
                "source_harness": meta.get("host"),
                "provenance_quality": "full",
                "reopenable": False,
                "reopen_command": None,
                "archive_path": None,
                "reopen_reason": "no-archive",
            }
        ),
        raising=False,
    )

    row = mcp.call_memory_search(ctx, {"query": "fact"})["memories"][0]
    assert row["source_harness"] == "codex"
    assert row["source_harness"] != ctx.cfg.host


def test_mcp_13_meta_is_read_from_request_params(monkeypatch):
    ctx = FakeCtx()
    captured = {}

    def fake_search(_store, repo, _session_id, _query, **kwargs):
        captured["repo"] = repo
        captured["scope"] = kwargs.get("scope")
        return _result([])

    monkeypatch.setattr(local_swap, "local_search_memories", fake_search)
    monkeypatch.setattr(os, "getcwd", lambda: r"C:\server\wrong")
    monkeypatch.setattr(
        mcp,
        "reopen",
        SimpleNamespace(status_for=lambda *_args, **_kwargs: {}),
        raising=False,
    )

    request = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {
            "name": "memory_search",
            "arguments": {"query": "deployment", "scope": "repo"},
            "_meta": {
                "x-codex-turn-metadata": {
                    "workspaces": [r"C:\client\project"]
                }
            },
        },
    }
    response = mcp.handle_request(request, ctx)

    assert response["result"]["isError"] is not True
    assert ctx.repo_calls == [r"C:\client\project"]
    assert captured["scope"] == "repo"


def test_mcp_13_no_server_cwd_fallback_for_narrowing(monkeypatch):
    ctx = FakeCtx()
    captured = {}

    def fake_search(_store, repo, _session_id, _query, **kwargs):
        captured["repo"] = repo
        captured["scope"] = kwargs.get("scope")
        return _result([])

    monkeypatch.setattr(local_swap, "local_search_memories", fake_search)
    monkeypatch.setattr(os, "getcwd", lambda: r"C:\server\wrong")
    monkeypatch.setattr(
        mcp,
        "reopen",
        SimpleNamespace(status_for=lambda *_args, **_kwargs: {}),
        raising=False,
    )

    mcp.call_memory_search(
        ctx, {"query": "deployment", "scope": "repo"}, params={}
    )

    assert ctx.repo_calls == []
    assert captured["scope"] == "global"


def test_mcp_13_memory_text_is_redacted(monkeypatch):
    ctx = FakeCtx()
    memory = {
        "id": "mem-secret",
        "memory": "password: hunter2",
        "metadata": {"host": "vscode", "session_id": "sess-1"},
    }
    monkeypatch.setattr(
        local_swap,
        "local_search_memories",
        lambda *_args, **_kwargs: _result([memory]),
    )
    monkeypatch.setattr(
        mcp,
        "reopen",
        SimpleNamespace(status_for=lambda *_args, **_kwargs: {}),
        raising=False,
    )

    out = mcp.call_memory_search(ctx, {"query": "password"})
    text = out["memories"][0]["text"]
    assert "hunter2" not in text
    assert "[REDACTED]" in text


def test_mcp_11_memory_sources_includes_reopen_fields(monkeypatch):
    row = {
        "session_id": "sess-1",
        "machine_id": "machine-1",
        "origin": "live",
        "source_agent": "vscode-copilot",
        "host": "vscode",
        "title": "retry policy",
        "workspace_path": "C:/git/demo",
        "project_id": "proj-1",
        "repo_root": "C:/git/demo",
        "branch": "main",
        "archive_path": "C:/archive/sess-1",
        "session_start": "2026-12-01T00:00:00Z",
        "session_end": "2026-12-01T01:00:00Z",
        "event_range_start": 0,
        "event_range_end": 5,
        "sync_state": "ok",
    }

    class Registry:
        def session_for_memory(self, memory_id):
            return row

        def get_tombstone(self, memory_id):
            return None

        def is_dup_marked(self, memory_id):
            return False

    ctx = SimpleNamespace(registry=Registry(), cfg=FakeCfg())
    monkeypatch.setattr(
        mcp,
        "reopen",
        SimpleNamespace(
            status_for=lambda _meta, _registry: {
                "source_harness": "vscode",
                "provenance_quality": "full",
                "reopenable": True,
                "reopen_command": "copilot --resume sess-1",
                "archive_path": "C:/archive/sess-1",
                "reopen_reason": None,
            }
        ),
        raising=False,
    )

    out = mcp.call_memory_sources(ctx, {"memory_id": "mem-1"})
    for key in (
        "source_harness",
        "provenance_quality",
        "reopenable",
        "reopen_command",
        "archive_path",
        "reopen_reason",
    ):
        assert key in out


def test_mcp_10_machine_is_an_optional_read_filter():
    for name in ("conversation_search", "conversation_list"):
        props = _tool(name)["inputSchema"]["properties"]
        assert "machine" in props
        assert "user_id" not in props
