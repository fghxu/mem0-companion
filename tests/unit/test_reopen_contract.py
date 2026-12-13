"""TC-PI-30…39 — host-accurate reopen and the anti-flail stop contract.

VS Code has no supported external URI for a chat session, so `copilot --resume`
must never be presented as an IDE reopen. A memory without provenance must make
the agent stop, not retry.
"""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
for path in (ROOT / "adapter", ROOT / "adapter" / "core"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

import mem0_adapter.local_swap as swp
from mem0_adapter import conversation_mcp as mcp
from mem0_adapter import recall, reopen
from mem0_adapter.config import load_config


class Registry:
    def __init__(self, rows: dict | None = None, *, tombstone=None, dup=False):
        self.rows = rows or {}
        self._tombstone = tombstone
        self._dup = dup

    def get_session(self, machine, session_id):
        return self.rows.get((machine, session_id))

    def session_for_memory(self, memory_id):
        row = self.rows.get(("memory", memory_id))
        return row

    def get_tombstone(self, memory_id):
        return self._tombstone

    def is_dup_marked(self, memory_id):
        return self._dup


def archive_dir(tmp_path: Path) -> Path:
    path = tmp_path / "archive" / "sess-1"
    path.mkdir(parents=True)
    (path / "events.jsonl").write_text("{}\n", encoding="utf-8")
    return path


def session_row(archive: Path | None, **extra) -> dict:
    row = {
        "session_id": "sess-1",
        "machine_id": "machine-1",
        "host": "vscode",
        "parser": "copilot-events",
        "title": "retry policy",
        "archive_path": str(archive) if archive else None,
        "workspace_path": "C:/git/proj-a",
        "project_id": "proj-1",
        "session_start": "2026-12-13T10:00:00Z",
        "origin": "live",
        "source_agent": "vscode-copilot",
        "repo_root": "C:/git/proj-a",
        "branch": "main",
        "session_end": None,
        "event_range_start": 0,
        "event_range_end": 2,
        "sync_state": "synced",
    }
    row.update(extra)
    return row


def meta(**overrides) -> dict:
    value = {"host": "vscode", "session_id": "sess-1", "machine": "machine-1",
             "provenance_quality": "full"}
    value.update(overrides)
    return value


# ---------------------------------------------------------------- TC-PI-30


def test_pi_30_vscode_archive_is_honest(tmp_path):
    registry = Registry({("machine-1", "sess-1"): session_row(archive_dir(tmp_path))})
    status = reopen.status_for(meta(), registry)

    assert status["reopen_kind"] == "archive"
    assert status["reopenable"] is True
    assert status["reopen_command"] is None
    assert status["terminal_cli_only"] is True
    assert status["terminal_cli_resume"] == "copilot --resume sess-1"
    # SPEC §4.2: a list of steps, not one pre-rendered sentence. It must not
    # reference a render path that conversation_open has not produced yet.
    assert isinstance(status["ui_steps"], list) and status["ui_steps"]
    assert all(isinstance(step, str) and step for step in status["ui_steps"])
    assert "{markdown}" not in " ".join(status["ui_steps"])
    assert status["title"] == "retry policy"
    assert status["actionable"] is True


# ---------------------------------------------------------------- TC-PI-31


def test_pi_31_vscode_without_archive_stops_the_agent(tmp_path):
    registry = Registry({
        ("machine-1", "sess-1"): session_row(None, parser="manual",
                                             title="Manual memory notes"),
    })
    status = reopen.status_for(meta(), registry)

    # A manual session must short-circuit before any host-specific branch: a VS
    # Code manual note must never carry copilot --resume or UI steps.
    assert status["reopen_kind"] == "none"
    assert status["reopenable"] is False
    assert status["actionable"] is False
    assert status["reopen_command"] is None
    assert status["terminal_cli_resume"] is None
    assert status["terminal_cli_only"] is False
    assert status["ui_steps"] == []
    assert "do not probe" in status["agent_instruction"].lower()
    assert status["reopen_reason"] in {"no-archive", "manual-session"}


# ---------------------------------------------------------------- TC-PI-32


def test_pi_32_copilot_cli_uses_a_real_terminal_command(tmp_path):
    registry = Registry({
        ("machine-1", "sess-1"): session_row(tmp_path / "missing",
                                             host="copilot-cli"),
    })
    status = reopen.status_for(meta(host="copilot-cli"), registry)

    assert status["reopen_kind"] == "terminal-cli"
    assert status["reopen_command"] == "copilot --resume sess-1"
    # CLI hosts use reopen_command; terminal_cli_resume is the VS Code-only
    # field for a command that cannot reopen the IDE chat.
    assert status["terminal_cli_resume"] is None
    assert status["terminal_cli_only"] is True


# ---------------------------------------------------------------- TC-PI-33


def test_pi_33_vscode_footer_never_prints_the_cli_command():
    cfg = SimpleNamespace(max_context_chars=4000)
    memory = {
        "id": "m1",
        "memory": "Use exponential backoff.",
        "score": 0.9,
        "metadata": {"session_id": "sess-1", "host": "vscode",
                     "workspace_path": "C:/git/proj-a", "project_id": "proj-1",
                     "session_start": "2026-12-13T10:00:00Z"},
        # legacy producer output that must be ignored for a vscode host
        "reopen_command": "copilot --resume sess-1",
        "reopen_kind": "archive",
        "archive_path": "C:/archive/sess-1",
        "title": "retry policy",
    }
    text = recall.format_recall([memory], cfg)
    assert "copilot --resume" not in text
    assert "C:/archive/sess-1" in text


# ---------------------------------------------------------------- TC-PI-34


def test_pi_34_no_reopen_path_says_so():
    cfg = SimpleNamespace(max_context_chars=4000)
    memory = {
        "id": "m1",
        "memory": "A fact.",
        "score": 0.9,
        "metadata": {"session_id": "sess-1", "host": "vscode"},
        "reopen_kind": "none",
        "reopen_reason": "no-archive",
        "actionable": False,
    }
    text = recall.format_recall([memory], cfg)
    assert "copilot --resume" not in text
    assert "cannot be reopened" in text.lower()


# ---------------------------------------------------------------- TC-PI-35


def test_pi_35_memory_sources_falls_back_to_the_payload(tmp_path, monkeypatch):
    registry = Registry()
    ctx = SimpleNamespace(registry=registry, cfg=SimpleNamespace(machine_id="machine-1"),
                          machine_id="machine-1")
    monkeypatch.setattr(
        swp, "payload_for_memory",
        lambda *_a, **_k: {"id": "mem-1", "session_id": "sess-1", "host": "vscode",
                           "machine": "machine-1", "title": "from payload"},
    )
    out = mcp.call_memory_sources(ctx, {"memory_id": "mem-1"})
    assert out["status"] == "ok"
    assert out["provenance_quality"] == "metadata-only"
    assert out["memory_id"] == "mem-1"


# ---------------------------------------------------------------- TC-PI-36


def test_pi_36_unknown_memory_returns_a_stop_instruction(tmp_path, monkeypatch):
    registry = Registry()
    ctx = SimpleNamespace(registry=registry, cfg=SimpleNamespace(machine_id="machine-1"),
                          machine_id="machine-1")
    monkeypatch.setattr(swp, "payload_for_memory", lambda *_a, **_k: None)

    out = mcp.call_memory_sources(ctx, {"memory_id": "ghost"})

    assert out["status"] == "no-provenance"
    assert out["reopen_kind"] == "none"
    assert out["actionable"] is False
    assert "do not probe" in out["agent_instruction"].lower()


# ---------------------------------------------------------------- TC-PI-37


def test_pi_37_tombstoned_memory_still_raises():
    registry = Registry(tombstone={"replaced_by": "mem-2"})
    ctx = SimpleNamespace(registry=registry, cfg=SimpleNamespace(machine_id="m"),
                          machine_id="m")
    with pytest.raises(mcp.ToolInputError) as exc:
        mcp.call_memory_sources(ctx, {"memory_id": "mem-old"})
    assert "tombstoned" in str(exc.value)


def test_pi_37_duplicate_memory_still_raises():
    registry = Registry(dup=True)
    ctx = SimpleNamespace(registry=registry, cfg=SimpleNamespace(machine_id="m"),
                          machine_id="m")
    with pytest.raises(mcp.ToolInputError) as exc:
        mcp.call_memory_sources(ctx, {"memory_id": "mem-dup"})
    assert "duplicate" in str(exc.value)


# ---------------------------------------------------------------- TC-PI-38


def test_pi_38_conversation_open_returns_ui_fields(tmp_path, monkeypatch):
    from mem0_adapter import viewer

    archive = archive_dir(tmp_path)
    registry = Registry({("machine-1", "sess-1"): session_row(archive)})
    ctx = SimpleNamespace(registry=registry, cfg=SimpleNamespace(machine_id="machine-1"),
                          machine_id="machine-1")

    monkeypatch.setattr(
        viewer, "render_archive",
        lambda *_a, **_k: {"status": "ok", "markdown_path": str(tmp_path / "renders" / "sess-1.md"),
                           "session_id": "sess-1", "workspace": "C:/git/proj-a",
                           "session_start": "2026-12-13T10:00:00Z",
                           "resume_command": "copilot --resume sess-1"},
    )

    out = mcp.call_conversation_open(ctx, {"session_id": "sess-1"})
    assert out["title"] == "retry policy"
    assert isinstance(out["ui_steps"], list) and out["ui_steps"]
    assert "{markdown}" not in str(out)
    assert out["markdown_path"]
    assert out["terminal_cli_only"] is True
    assert out["resume_command"] is None          # never presented as an IDE reopen
    assert "agent-host-session://" not in str(out)


# ---------------------------------------------------------------- TC-PI-39


def test_pi_39_no_fabricated_agent_host_uri(tmp_path):
    registry = Registry({("machine-1", "sess-1"): session_row(archive_dir(tmp_path))})
    status = reopen.status_for(meta(), registry)
    assert "agent-host-session://" not in str(status)
