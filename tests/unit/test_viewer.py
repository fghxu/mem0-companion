"""Viewer tests (DESIGN §14, ADR-003). TC-VIW-01..05.

TC-VIW-01/02/03/05 render a parsed transcript directly. TC-VIW-04 exercises the
guaranteed path: capture into the archive, delete the live transcript, then render from
the archive via the registry (no LLM/Qdrant needed — capture is faked by writing the
archive + registry row directly).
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

from mem0_adapter import viewer
from mem0_adapter.config import load_config
from mem0_adapter.parsers import get_parser


def _events() -> list[dict]:
    return [
        {"type": "session.start", "timestamp": "2026-12-03T10:00:00Z",
         "data": {"sessionId": "sess-viw", "startTime": "2026-12-03T10:00:00Z",
                  "selectedModel": "gpt-5", "producer": "vscode-copilot-migration",
                  "context": {"cwd": "C:/proj/viw"}}},
        {"type": "user.message", "timestamp": "2026-12-03T10:01:00Z",
         "data": {"content": "How do we configure the retry policy?"}},
        {"type": "assistant.message", "timestamp": "2026-12-03T10:02:00Z",
         "data": {"content": "We use exponential backoff capped at 5s.",
                  "reasoningText": "pondering the cap value very deeply " * 3,
                  "toolRequests": [{"toolCallId": "t1", "name": "grep",
                                    "arguments": {"pattern": "retry", "path": "C:/proj"}}]}},
        {"type": "tool.execution_start", "timestamp": "2026-12-03T10:02:01Z",
         "data": {"toolCallId": "t1", "toolName": "grep",
                  "arguments": {"pattern": "retry", "path": "C:/proj"}}},
        {"type": "tool.execution_complete", "timestamp": "2026-12-03T10:02:02Z",
         "data": {"toolCallId": "t1", "success": True,
                  "result": "x" * 6000}},
        {"type": "session.task_complete", "timestamp": "2026-12-03T10:03:00Z",
         "data": {"summary": "Documented the retry policy.", "success": True}},
    ]


def _write_session(tmp_path: Path) -> Path:
    sdir = tmp_path / "sess-viw"
    sdir.mkdir(parents=True, exist_ok=True)
    (sdir / "events.jsonl").write_text(
        "\n".join(json.dumps(e) for e in _events()) + "\n", encoding="utf-8")
    return sdir


def _parse(sdir: Path):
    return get_parser("copilot-events").parse(sdir, 0)


# ---------------------------------------------------------------- TC-VIW-01


def test_viw_01_render_structure(tmp_path):
    parsed = _parse(_write_session(tmp_path))
    md = viewer.render(parsed, resume_id="sess-viw")
    assert "# Session sess-viw" in md
    assert "**workspace**: `C:/proj/viw`" in md
    assert "**started**: 2026-12-03T10:00:00Z" in md
    assert "**model**: gpt-5" in md
    assert "## Turns" in md and "| # | timestamp | preview |" in md  # turn table
    assert "👤 User · turn 1" in md
    assert "🤖 Assistant" in md


# ---------------------------------------------------------------- TC-VIW-02


def test_viw_02_tool_rendering_bounded(tmp_path):
    parsed = _parse(_write_session(tmp_path))
    md = viewer.render(parsed)
    assert "[tool grep]" in md
    # 6000-char result must be truncated with the bounded marker
    assert "truncated" in md
    assert "x" * 6000 not in md


# ---------------------------------------------------------------- TC-VIW-03


def test_viw_03_reasoning_hidden_by_default(tmp_path):
    parsed = _parse(_write_session(tmp_path))
    md_default = viewer.render(parsed)
    assert "pondering the cap value" not in md_default
    md_with = viewer.render(parsed, include_reasoning=True)
    assert "pondering the cap value" in md_with


# ---------------------------------------------------------------- TC-VIW-05


def test_viw_05_resume_hint_for_copilot_sessions(tmp_path):
    parsed = _parse(_write_session(tmp_path))
    md = viewer.render(parsed, resume_id="sess-viw")
    assert "copilot --resume sess-viw" in md
    # no resume id -> no hint line
    md2 = viewer.render(parsed)
    assert "copilot --resume" not in md2


# ---------------------------------------------------------------- TC-VIW-04 (archive only)


def test_viw_04_render_from_archive_only(tmp_path, monkeypatch):
    monkeypatch.setenv("MEM0_CODE_DATA_DIR", str(tmp_path / "data"))
    cfg = load_config(data_dir=tmp_path / "data", env={"MEM0_USER_ID": "smoke-test"})
    sid = "sess-viw-arc"

    # Build the archive directly (no LLM/Qdrant): events.jsonl + meta.json + registry row.
    from mem0_adapter import archive as archive_mod
    from mem0_adapter.provenance import open_registry

    live = tmp_path / "live" / sid
    live.mkdir(parents=True)
    evs = _events()
    evs[0]["data"]["sessionId"] = sid  # harness id == provenance id (real capture)
    (live / "events.jsonl").write_text(
        "\n".join(json.dumps(e) for e in evs) + "\n", encoding="utf-8")
    live_events = live / "events.jsonl"
    arc = archive_mod.ArchiveStore(cfg, cfg.machine_id)
    raw = live_events.read_bytes()
    arc.append(sid, live_events, 0, len(raw),
               meta={"origin": "live", "parser": "copilot-events", "parser_version": "1",
                     "workspace_path": "C:/proj/viw", "project_id": "projV",
                     "session_start": "2026-12-03T10:00:00Z"})

    reg = open_registry(cfg)
    try:
        reg.upsert_session(cfg.machine_id, sid, {
            "origin": "live", "source_agent": "copilot-harness", "host": "vscode",
            "parser": "copilot-events", "parser_version": "1",
            "workspace_path": "C:/proj/viw", "project_id": "projV",
            "session_start": "2026-12-03T10:00:00Z", "transcript_path": str(live_events),
        })
        reg.set_archive_path(cfg.machine_id, sid, arc.archive_path(sid))
    finally:
        reg.close()

    # Delete the live transcript — the archive must still render fully.
    live_events.unlink()

    res = viewer.render_archive(cfg, sid)
    assert res["status"] == "ok"
    md_path = Path(res["markdown_path"])
    assert md_path.is_file()
    md = md_path.read_text(encoding="utf-8")
    assert "# Session sess-viw-arc" in md
    assert "exponential backoff capped at 5s" in md
    assert res["resume_command"] == "copilot --resume sess-viw-arc"


def test_viw_missing_archive_no_fake_path(tmp_path, monkeypatch):
    monkeypatch.setenv("MEM0_CODE_DATA_DIR", str(tmp_path / "data"))
    cfg = load_config(data_dir=tmp_path / "data", env={"MEM0_USER_ID": "smoke-test"})
    res = viewer.render_archive(cfg, "does-not-exist")
    assert res["status"] == "not-found"
    assert "markdown_path" not in res  # never a fake path
    assert "archive" in res["error"].lower()
