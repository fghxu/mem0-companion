"""F10: daily MCP audit log (mcp_audit) unit tests.

Covers FIX-DESIGN F10.7: daily filename, date rollover, one line per call,
redaction/truncation, include_args=false, enabled=false, error path,
unwritable-dir fallback, both-dirs-fail silent drop, two concurrent writers,
retention, dir precedence, and the decorator contract.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from mem0_adapter import mcp_audit

PKG_PARENT = Path(mcp_audit.__file__).resolve().parent.parent


class _FrozenDt(datetime):
    """datetime subclass whose now() returns a controllable instant."""

    instant = datetime(2026, 12, 11, 9, 30, 15, 123000)

    @classmethod
    def now(cls, tz=None):
        del tz
        return cls.instant.astimezone()


@pytest.fixture()
def frozen_clock(monkeypatch):
    _FrozenDt.instant = datetime(2026, 12, 11, 9, 30, 15, 123000)
    monkeypatch.setattr(mcp_audit._datetime_mod, "datetime", _FrozenDt)
    yield _FrozenDt
    mcp_audit._state = None


@pytest.fixture()
def audit_dir(tmp_path, monkeypatch, frozen_clock):
    log_dir = tmp_path / "logs" / "mcp"
    monkeypatch.setenv("MEM0_CODE_MCP_LOG_DIR", str(log_dir))
    mcp_audit.configure(env={"MEM0_CODE_MCP_LOG_DIR": str(log_dir),
                             "MEM0_CODE_DATA_DIR": str(tmp_path / "data")})
    yield log_dir
    mcp_audit._state = None


def _lines(log_dir: Path) -> list[dict]:
    out = []
    for path in sorted(log_dir.glob("mcp-*.jsonl")):
        for raw in path.read_text(encoding="utf-8").splitlines():
            if raw.strip():
                out.append(json.loads(raw))
    return out


# ------------------------------------------------------------------ filenames


def test_daily_filename_and_single_line(audit_dir):
    mcp_audit.record(server="mem0-companion", tool="conversation_search",
                     arguments={"query": "hello"}, result={"count": 2},
                     status="ok", error=None, duration_ms=12.5, rpc_id=3)
    files = list(audit_dir.glob("mcp-*.jsonl"))
    assert [p.name for p in files] == ["mcp-2026-12-11.jsonl"]
    lines = _lines(audit_dir)
    assert len(lines) == 1
    rec = lines[0]
    assert rec["ts"].startswith("2026-12-11T09:30:15.123")
    assert rec["kind"] == "tool"
    assert rec["server"] == "mem0-companion"
    assert rec["tool"] == "conversation_search"
    assert rec["rpc_id"] == 3
    assert rec["status"] == "ok"
    assert rec["duration_ms"] == 12.5
    assert rec["pid"] == os.getpid()
    assert len(rec["conn"]) == 8
    assert int(rec["epoch_ms"]) == int(_FrozenDt.instant.timestamp() * 1000)
    assert rec["args"] == {"query": "hello"}
    assert rec["result"] == {"count": 2}


def test_date_rollover_new_file(audit_dir, frozen_clock):
    mcp_audit.record(server="mem0-companion", tool="conversation_list",
                     arguments=None, result={"sessions": [1, 2]}, status="ok",
                     error=None, duration_ms=1, rpc_id=1)
    frozen_clock.instant += timedelta(days=1)
    mcp_audit.record(server="mem0-companion", tool="conversation_list",
                     arguments=None, result={"sessions": [1, 2, 3]}, status="ok",
                     error=None, duration_ms=1, rpc_id=2)
    files = sorted(p.name for p in audit_dir.glob("mcp-*.jsonl"))
    assert files == ["mcp-2026-12-11.jsonl", "mcp-2026-12-12.jsonl"]
    assert [r["result"]["count"] for r in _lines(audit_dir)] == [2, 3]


# ------------------------------------------------------------------ summaries


def test_args_allowlist_per_tool(audit_dir):
    mcp_audit.record(server="mem0-companion", tool="conversation_open",
                     arguments={"session_id": "s-1", "junk": "x"},
                     result={"session_id": "s-1", "path": "C:\\x\\out.md"},
                     status="ok", error=None, duration_ms=2, rpc_id=1)
    rec = _lines(audit_dir)[0]
    assert rec["args"] == {"session_id": "s-1"}
    assert rec["result"] == {"session_id": "s-1"}


def test_add_memory_excerpt_and_redaction(audit_dir):
    secret = "my key is sk-abcdefghijklmnopqrstuvwxyz012345"
    mcp_audit.record(server="mem0-local", tool="add_memory",
                     arguments={"content": secret + " " + "tail" * 100},
                     result=None, status="ok", error=None, duration_ms=3, rpc_id=9)
    rec = _lines(audit_dir)[0]
    assert rec["args"]["content_chars"] > len(secret)
    assert "sk-" not in rec["args"]["content_excerpt"]
    assert "sk-abcdefghijklmnopqrstuvwxyz012345" not in json.dumps(rec)


def test_truncation_bound(audit_dir, monkeypatch):
    monkeypatch.setitem(mcp_audit._state, "max_chars", 20)
    mcp_audit.record(server="mem0-local", tool="search_memory",
                     arguments={"query": "q" * 300, "top_k": 5},
                     result={"results": list(range(50))}, status="ok",
                     error=None, duration_ms=4, rpc_id=2)
    rec = _lines(audit_dir)[0]
    summary = rec["args"]["query"]
    assert len(summary) <= 20
    assert summary.endswith("]")  # ...[+N] marker
    assert "q" * 21 not in summary
    assert rec["result"] == {"count": 50}


def test_unknown_tool_logs_nothing(audit_dir):
    mcp_audit.record(server="mem0-local", tool="mystery",
                     arguments={"b": 1, "a": 2}, result={"x": 1}, status="ok",
                     error=None, duration_ms=1, rpc_id=3)
    rec = _lines(audit_dir)[0]
    assert rec["args"] == {}
    assert "result" not in rec


def test_include_args_false(audit_dir, monkeypatch):
    monkeypatch.setitem(mcp_audit._state, "include_args", False)
    mcp_audit.record(server="mem0-local", tool="list_memories",
                     arguments={"user_id": "u"}, result={"memories": [1, 2, 3]},
                     status="ok", error=None, duration_ms=1, rpc_id=4)
    rec = _lines(audit_dir)[0]
    assert "args" not in rec
    assert rec["result"] == {"count": 3}


def test_error_path(audit_dir):
    mcp_audit.record(server="mem0-companion", tool="conversation_open",
                     arguments={"session_id": "missing"}, result=None,
                     status="error", error=ValueError("session not found"),
                     duration_ms=6, rpc_id=5)
    rec = _lines(audit_dir)[0]
    assert rec["status"] == "error"
    assert rec["error"] == {"type": "ValueError", "message": "session not found"}


def test_initialize_kind(audit_dir):
    mcp_audit.record(server="mem0-companion", tool="initialize",
                     kind="initialize", client={"name": "copilot-cli", "version": "1"},
                     rpc_id=0)
    rec = _lines(audit_dir)[0]
    assert rec["kind"] == "initialize"
    assert rec["client"] == {"name": "copilot-cli", "version": "1"}
    assert "args" not in rec


# ------------------------------------------------------------------ enabling


def test_disabled_writes_nothing(tmp_path, monkeypatch, frozen_clock):
    log_dir = tmp_path / "logs"
    mcp_audit.configure(env={"MEM0_CODE_MCP_LOG_DIR": str(log_dir),
                             "MEM0_CODE_MCP_LOG_ENABLED": "0",
                             "MEM0_CODE_DATA_DIR": str(tmp_path / "data")})
    mcp_audit.record(server="mem0-local", tool="list_memories", arguments=None,
                     result={}, status="ok", error=None, duration_ms=1, rpc_id=1)
    assert not log_dir.exists()


def test_record_never_raises_without_configure(frozen_clock):
    mcp_audit._state = None
    mcp_audit.record(server="mem0-local", tool="list_memories", arguments=None,
                     result={}, status="ok", error=None, duration_ms=1, rpc_id=1)
    assert mcp_audit._state is None  # record must not auto-configure


# ------------------------------------------------------------- fallback / drop


def test_unwritable_dir_falls_back(tmp_path, monkeypatch, frozen_clock):
    blocker = tmp_path / "blocker.txt"
    blocker.write_text("x", encoding="utf-8")
    data_dir = tmp_path / "data"
    mcp_audit.configure(env={
        "MEM0_CODE_MCP_LOG_DIR": str(blocker / "logs"),  # parent is a file
        "MEM0_CODE_DATA_DIR": str(data_dir),
    })
    mcp_audit.record(server="mem0-local", tool="list_memories", arguments=None,
                     result={}, status="ok", error=None, duration_ms=1, rpc_id=1)
    fallback = data_dir / "logs" / "mcp"
    lines = _lines(fallback)
    assert len(lines) == 1
    assert lines[0]["log_fallback"] is True


def test_both_dirs_fail_silently(tmp_path, frozen_clock):
    blocker = tmp_path / "blocker.txt"
    blocker.write_text("x", encoding="utf-8")
    mcp_audit.configure(env={
        "MEM0_CODE_MCP_LOG_DIR": str(blocker / "logs"),
        "MEM0_CODE_DATA_DIR": str(blocker / "data"),
    })
    mcp_audit.record(server="mem0-local", tool="list_memories", arguments=None,
                     result={}, status="ok", error=None, duration_ms=1, rpc_id=1)
    assert not (blocker / "data").exists()  # nothing written, nothing raised


# ------------------------------------------------------------------ retention


def test_retention_deletes_only_our_old_files(audit_dir, frozen_clock, tmp_path):
    audit_dir.mkdir(parents=True, exist_ok=True)
    (audit_dir / "mcp-2026-11-01.jsonl").write_text('{"x": 1}\n', encoding="utf-8")
    (audit_dir / "mcp-2026-12-10.jsonl").write_text('{"x": 2}\n', encoding="utf-8")
    (audit_dir / "mcp-notes.jsonl").write_text("keep\n", encoding="utf-8")
    (audit_dir / "server-2025-01-01.jsonl").write_text("keep\n", encoding="utf-8")
    mcp_audit.configure(env={"MEM0_CODE_MCP_LOG_DIR": str(audit_dir),
                             "MEM0_CODE_MCP_LOG_RETENTION_DAYS": "7",
                             "MEM0_CODE_DATA_DIR": str(tmp_path / "data")})
    mcp_audit.record(server="mem0-local", tool="list_memories", arguments=None,
                     result={}, status="ok", error=None, duration_ms=1, rpc_id=1)
    names = {p.name for p in audit_dir.iterdir()}
    assert "mcp-2026-11-01.jsonl" not in names
    assert "mcp-2026-12-10.jsonl" in names  # within 7 days of frozen today
    assert "mcp-notes.jsonl" in names       # unparseable date -> untouched
    assert "server-2025-01-01.jsonl" in names  # foreign stem -> untouched


def test_retention_zero_deletes_yesterday_keeps_today(audit_dir, frozen_clock, tmp_path):
    audit_dir.mkdir(parents=True, exist_ok=True)
    (audit_dir / "mcp-2026-12-10.jsonl").write_text('{"x": 2}\n', encoding="utf-8")
    mcp_audit.configure(env={"MEM0_CODE_MCP_LOG_DIR": str(audit_dir),
                             "MEM0_CODE_MCP_LOG_RETENTION_DAYS": "0",
                             "MEM0_CODE_DATA_DIR": str(tmp_path / "data")})
    mcp_audit.record(server="mem0-local", tool="list_memories", arguments=None,
                     result={}, status="ok", error=None, duration_ms=1, rpc_id=1)
    names = {p.name for p in audit_dir.iterdir()}
    assert "mcp-2026-12-10.jsonl" not in names
    assert "mcp-2026-12-11.jsonl" in names


# ------------------------------------------------------------- dir precedence


def test_resolve_dir_precedence(tmp_path):
    plugin_dir = tmp_path / "plugin"
    plugin_dir.mkdir()
    plugin2_dir = tmp_path / "plugin2"
    plugin2_dir.mkdir()
    install_dir = tmp_path / "install"
    install_dir.mkdir()
    (plugin_dir / "config.json").write_text(
        json.dumps({"mcp_log_dir": "audit", "mem0_install": str(install_dir)}),
        encoding="utf-8")
    (plugin2_dir / "config.json").write_text(
        json.dumps({"mem0_install": str(install_dir)}), encoding="utf-8")
    (install_dir / "config.json").write_text(
        json.dumps({"mcp_log_dir": "install-logs"}), encoding="utf-8")

    # env wins
    got = mcp_audit.resolve_log_dir({"MEM0_CODE_MCP_LOG_DIR": str(tmp_path / "env-logs"),
                                     "MEM0_PLUGIN_DATA_DIR": str(plugin_dir)})
    assert got == tmp_path / "env-logs"
    # plugin config next (relative -> vs config dir)
    got = mcp_audit.resolve_log_dir({"MEM0_PLUGIN_DATA_DIR": str(plugin_dir)})
    assert got == plugin_dir / "audit"
    # install config next (plugin config without mcp_log_dir)
    got = mcp_audit.resolve_log_dir({"MEM0_PLUGIN_DATA_DIR": str(plugin2_dir)})
    assert got == install_dir / "install-logs"
    # default last
    got = mcp_audit.resolve_log_dir({"MEM0_PLUGIN_DATA_DIR": str(tmp_path / "none")})
    assert got == Path(mcp_audit.DEFAULT_LOG_DIR)


# ------------------------------------------------------------------ decorator


def test_audit_tool_sync_and_signature(audit_dir):
    @mcp_audit.audit_tool("mem0-local", "add_memory")
    def add_memory(content: str, user_id: str | None = None) -> dict:
        return {"ok": True, "results": [{"id": "m1"}]}

    assert add_memory.__name__ == "add_memory"
    sig = inspect.signature(add_memory)
    assert list(sig.parameters) == ["content", "user_id"]
    assert sig.parameters["user_id"].default is None
    assert str(add_memory.__signature__) == str(inspect.signature(add_memory.__wrapped__))
    out = add_memory(content="hello")
    assert out["ok"] is True
    rec = _lines(audit_dir)[0]
    assert rec["server"] == "mem0-local"
    assert rec["tool"] == "add_memory"
    assert rec["args"] == {"content_chars": 5, "content_excerpt": "hello"}
    assert rec["status"] == "ok"
    assert rec["result"] == {"added": 1}


def test_audit_tool_async_and_error(audit_dir):
    @mcp_audit.audit_tool("mem0-local")
    async def search_memory(query: str) -> list:
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError):
        asyncio.run(search_memory("q"))
    rec = _lines(audit_dir)[0]
    assert rec["status"] == "error"
    assert rec["error"]["type"] == "RuntimeError"
    assert rec["args"]["query"] == "q"


# ------------------------------------------------------------- two writers


def test_two_writers_no_interleaving(audit_dir, tmp_path):
    script = (
        "import sys;"
        f"sys.path.insert(0, {str(PKG_PARENT)!r});"
        "from mem0_adapter import mcp_audit;"
        "mcp_audit.configure();"
        "mcp_audit.record(server='mem0-local', tool='list_memories',"
        " arguments={'i': 1}, result={}, status='ok', error=None,"
        " duration_ms=1, rpc_id=1)"
    )
    env = dict(os.environ,
               MEM0_CODE_MCP_LOG_DIR=str(audit_dir),
               MEM0_CODE_DATA_DIR=str(tmp_path / "data"))
    procs = [subprocess.Popen([sys.executable, "-c", script], env=env,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE)
             for _ in range(2)]
    for proc in procs:
        out, err = proc.communicate(timeout=60)
        assert proc.returncode == 0, err.decode(errors="replace")
    lines = _lines(audit_dir)  # every line must be valid JSON
    assert len(lines) == 2
    assert {len(rec["conn"]) for rec in lines} == {8}
    assert len({rec["conn"] for rec in lines}) == 2  # distinct per process


# ------------------------------------------------------------- status summary


def test_status_summary(audit_dir):
    mcp_audit.record(server="mem0-local", tool="list_memories", arguments=None,
                     result={}, status="ok", error=None, duration_ms=1, rpc_id=1)
    summary = mcp_audit.status_summary(env={"MEM0_CODE_MCP_LOG_DIR": str(audit_dir)})
    assert summary["dir"] == str(audit_dir)
    assert summary["writable"] is True
    assert summary["today_bytes"] > 0


def test_status_summary_missing_dir(tmp_path):
    summary = mcp_audit.status_summary(env={"MEM0_CODE_MCP_LOG_DIR":
                                            str(tmp_path / "absent")})
    assert summary["writable"] is None
    assert summary["today_bytes"] == 0
    assert not (tmp_path / "absent").exists()  # status must not create the dir
