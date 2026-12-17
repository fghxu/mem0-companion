"""TC-TRA-01..03 — transcript *resolution* (DESIGN §7.1, SPEC R-TRA-01..03).

Distinct from test_transcript.py, which covers the byte-level reader (read_events).
The resolver answers "where is this session's transcript, and what kind is it", and its
answer is what R-TRA-02 requires to be persisted in the registry.

Every test injects `home=` so nothing reads the developer's real ~/.copilot
(TEST-PLAN §0.3 "never read from ~\\.copilot in a test").
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from mem0_adapter.transcript import TranscriptRef, resolve


SID = "e489282e-0000-4000-8000-000000000001"


def _write(path: Path, text: str = "{}\n") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _session_state(home: Path, sid: str = SID) -> Path:
    return _write(home / ".copilot" / "session-state" / sid / "events.jsonl")


# ---------------------------------------------------------------- R-TRA-01 order


def test_resolve_prefers_session_state_over_everything_else(tmp_path):
    home = tmp_path / "home"
    ss = _session_state(home)
    payload = _write(tmp_path / "payload.jsonl")
    ws = _write(
        home / "AppData" / "Roaming" / "Code" / "User" / "workspaceStorage" / "abc"
        / "GitHub.copilot-chat" / "transcripts" / f"{SID}.jsonl"
    )
    custom = _write(tmp_path / "custom" / f"{SID}.jsonl")

    ref = resolve(
        SID,
        {"transcript_path": str(payload)},
        transcript_search_roots=[str(tmp_path / "custom" / "*.jsonl")],
        home=home,
    )

    assert isinstance(ref, TranscriptRef)
    assert ref.path == ss
    assert ref.kind == "session-state"
    assert ref.session_id == SID
    assert {payload, ws, custom} != {ss}  # sanity: the losers really existed


def test_resolve_falls_back_to_payload_when_session_state_absent(tmp_path):
    home = tmp_path / "home"
    payload = _write(tmp_path / "payload.jsonl")

    ref = resolve(SID, {"transcript_path": str(payload)}, home=home)

    assert ref.kind == "payload"
    assert ref.path == payload


def test_resolve_payload_key_camelcase_and_snakecase_both_accepted(tmp_path):
    home = tmp_path / "home"
    a = _write(tmp_path / "a.jsonl")
    b = _write(tmp_path / "b.jsonl")

    assert resolve(SID, {"transcriptPath": str(a)}, home=home).path == a
    assert resolve(SID, {"transcript_path": str(b)}, home=home).path == b


def test_resolve_ignores_unreadable_payload_path(tmp_path):
    """A payload path that does not exist must not win over a real workspaceStorage hit."""
    home = tmp_path / "home"
    ws = _write(
        home / "AppData" / "Roaming" / "Code" / "User" / "workspaceStorage" / "abc"
        / "GitHub.copilot-chat" / "transcripts" / f"{SID}.jsonl"
    )

    ref = resolve(SID, {"transcript_path": str(tmp_path / "gone.jsonl")}, home=home)

    assert ref.kind == "copilot-chat-transcript"
    assert ref.path == ws


def test_resolve_workspaceStorage_newest_mtime_wins(tmp_path):
    home = tmp_path / "home"
    base = (
        home / "AppData" / "Roaming" / "Code" / "User" / "workspaceStorage"
    )
    older = _write(base / "aaa" / "GitHub.copilot-chat" / "transcripts" / f"{SID}.jsonl")
    newer = _write(base / "zzz" / "GitHub.copilot-chat" / "transcripts" / f"{SID}.jsonl")
    os.utime(older, (1_600_000_000, 1_600_000_000))
    os.utime(newer, (1_700_000_000, 1_700_000_000))

    ref = resolve(SID, None, home=home)

    assert ref.kind == "copilot-chat-transcript"
    assert ref.path == newer


def test_resolve_custom_roots_last_and_reported_as_custom(tmp_path):
    home = tmp_path / "home"
    hit = _write(tmp_path / "backup" / "store" / f"{SID}.jsonl")

    ref = resolve(
        SID, None, transcript_search_roots=[str(tmp_path / "backup" / "*" / "*.jsonl")],
        home=home,
    )

    assert ref.kind == "custom"
    assert ref.path == hit


def test_resolve_custom_root_supports_sid_placeholder(tmp_path):
    home = tmp_path / "home"
    hit = _write(tmp_path / "backup" / f"{SID}.jsonl")

    ref = resolve(
        SID, None, transcript_search_roots=[str(tmp_path / "backup" / "<sid>.jsonl")],
        home=home,
    )

    assert ref.path == hit


def test_resolve_custom_roots_never_beat_a_real_location(tmp_path):
    home = tmp_path / "home"
    ss = _session_state(home)
    _write(tmp_path / "backup" / f"{SID}.jsonl")

    ref = resolve(
        SID, None, transcript_search_roots=[str(tmp_path / "backup" / "*.jsonl")],
        home=home,
    )

    assert ref.path == ss


# ---------------------------------------------------------------- R-TRA-03 miss


def test_resolve_returns_none_when_nothing_found(tmp_path):
    assert resolve(SID, None, home=tmp_path / "home") is None


def test_resolve_never_raises_on_a_hostile_payload(tmp_path):
    """R-TRA-03: resolution is never fatal — a weird payload must not explode."""
    weird = {"transcript_path": "\x00 not a path", "transcriptPath": {"nested": 1}}

    assert resolve(SID, weird, home=tmp_path / "home") is None


def test_resolve_rejects_a_directory_as_a_transcript(tmp_path):
    d = tmp_path / "adir"
    d.mkdir()

    assert resolve(SID, {"transcript_path": str(d)}, home=tmp_path / "home") is None


# ---------------------------------------------------------------- registry column


def test_registry_stores_transcript_kind(tmp_path):
    """R-TRA-02 / TC-CAP-08: the resolved kind is persisted next to the path."""
    from mem0_adapter.config import load_config
    from mem0_adapter.provenance import open_registry

    cfg = load_config(data_dir=tmp_path / "cfg", env={"MEM0_USER_ID": "test-resolve"})
    reg = open_registry(cfg)
    try:
        reg.upsert_session(
            cfg.machine_id,
            "s1",
            {
                "origin": "live",
                "source_agent": "copilot-harness",
                "parser": "copilot-events",
                "parser_version": "1",
                "transcript_path": "/tmp/x/events.jsonl",
                "transcript_kind": "copilot-chat-transcript",
            },
        )
        row = reg.get_session(cfg.machine_id, "s1")
        assert row["transcript_kind"] == "copilot-chat-transcript"
    finally:
        reg.close()


def test_registry_migrates_an_existing_database(tmp_path):
    """A registry created before transcript_kind existed must gain the column."""
    import sqlite3

    from mem0_adapter.config import load_config
    from mem0_adapter.provenance import DDL, open_registry

    cfg = load_config(data_dir=tmp_path / "cfg", env={"MEM0_USER_ID": "test-resolve"})
    db = Path(cfg.registry_path)
    db.parent.mkdir(parents=True, exist_ok=True)

    # Build the pre-migration shape: the current DDL minus the new column.
    legacy = DDL.replace("transcript_kind TEXT, ", "").replace(
        "transcript_path TEXT, transcript_kind TEXT,", "transcript_path TEXT,"
    )
    con = sqlite3.connect(str(db))
    con.executescript(legacy)
    con.execute(
        "INSERT INTO sessions(machine_id,session_id,origin,source_agent,status,parser,"
        "parser_version,created_at,updated_at) VALUES('m','s','live','copilot-harness',"
        "'ok','copilot-events','1','2026-01-01T00:00:00+00:00','2026-01-01T00:00:00+00:00')"
    )
    con.commit()
    con.close()

    reg = open_registry(cfg)
    try:
        row = reg.get_session("m", "s")
        assert row is not None
        assert row["transcript_kind"] is None
        reg.upsert_session("m", "s", {"transcript_kind": "payload"})
        assert reg.get_session("m", "s")["transcript_kind"] == "payload"
    finally:
        reg.close()


# ------------------------------------------------- HP-3 Claude Code / Codex discovery (T-TRA-CC-*)


def _claude_dir(tmp_path: Path) -> Path:
    return tmp_path / "claude-config"


def _codex_dir(tmp_path: Path) -> Path:
    return tmp_path / "codex-home"


def test_resolve_discovers_claude_code_projects_transcript(tmp_path, monkeypatch):
    """T-TRA-CC-01"""
    cdir = _claude_dir(tmp_path)
    hit = _write(cdir / "projects" / "-c-git-proj" / f"{SID}.jsonl")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(cdir))

    ref = resolve(SID, None, home=tmp_path / "home")

    assert ref is not None
    assert ref.kind == "claude-code"
    assert ref.path == hit
    assert ref.session_id == SID


def test_resolve_claude_code_excludes_observer_and_subagents(tmp_path, monkeypatch):
    """T-TRA-CC-02"""
    cdir = _claude_dir(tmp_path)
    _write(cdir / "projects" / "claude-mem-observer-sessions" / f"{SID}.jsonl")
    good = _write(cdir / "projects" / "good" / f"{SID}.jsonl")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(cdir))

    ref = resolve(SID, None, home=tmp_path / "home")
    assert ref is not None and ref.path == good and ref.kind == "claude-code"

    # subagents component is excluded too
    (cdir / "projects" / "good").joinpath(f"{SID}.jsonl").unlink()
    _write(cdir / "projects" / "proj-x" / "subagents" / f"{SID}.jsonl")
    assert resolve(SID, None, home=tmp_path / "home") is None

    # only observer left -> None
    (cdir / "projects" / "proj-x" / "subagents").joinpath(f"{SID}.jsonl").unlink()
    assert resolve(SID, None, home=tmp_path / "home") is None


def test_resolve_discovers_codex_sessions_transcript(tmp_path, monkeypatch):
    """T-TRA-CC-03"""
    xdir = _codex_dir(tmp_path)
    hit = _write(xdir / "sessions" / "2026" / "12" / "16"
                 / f"rollout-2026-12-16T00-00-00-{SID}.jsonl")
    monkeypatch.setenv("CODEX_HOME", str(xdir))

    ref = resolve(SID, None, home=tmp_path / "home")

    assert ref is not None
    assert ref.kind == "codex"
    assert ref.path == hit


def test_resolve_precedence_remains_copilot_payload_then_claude_then_codex(
    tmp_path, monkeypatch
):
    """T-TRA-CC-04: steps 1-4 win; Claude beats Codex; both beat None."""
    home = tmp_path / "home"
    cdir = _claude_dir(tmp_path)
    xdir = _codex_dir(tmp_path)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(cdir))
    monkeypatch.setenv("CODEX_HOME", str(xdir))
    claude = _write(cdir / "projects" / "p" / f"{SID}.jsonl")
    codex = _write(xdir / "sessions" / "2026" / "12" / "16" / f"rollout-x-{SID}.jsonl")

    # Claude wins over Codex
    assert resolve(SID, None, home=home).path == claude

    # custom root (step 4) wins over Claude/Codex
    custom = _write(tmp_path / "backup" / f"{SID}.jsonl")
    ref = resolve(SID, None, transcript_search_roots=[str(tmp_path / "backup" / "*.jsonl")],
                  home=home)
    assert ref.path == custom and ref.kind == "custom"

    # workspaceStorage (step 3) wins over Claude/Codex
    ws = _write(home / "AppData" / "Roaming" / "Code" / "User" / "workspaceStorage"
                / "abc" / "GitHub.copilot-chat" / "transcripts" / f"{SID}.jsonl")
    assert resolve(SID, None, home=home).path == ws

    # payload (step 2) wins over everything below it
    payload = _write(tmp_path / "payload.jsonl")
    ref = resolve(SID, {"transcript_path": str(payload)}, home=home)
    assert ref.kind == "payload"

    # session-state (step 1) wins over all
    ss = _session_state(home)
    assert resolve(SID, {"transcript_path": str(payload)}, home=home).path == ss

    # removing copilot candidates falls through to Claude, then Codex
    ss.unlink()
    payload.unlink()
    ws.unlink()
    assert resolve(SID, None, home=home).path == claude
    claude.unlink()
    assert resolve(SID, None, home=home).path == codex


def test_transcript_kinds_include_claude_code_and_codex():
    """T-TRA-CC-05"""
    from mem0_adapter.transcript import TRANSCRIPT_KINDS

    assert "claude-code" in TRANSCRIPT_KINDS
    assert "codex" in TRANSCRIPT_KINDS
    assert {"session-state", "copilot-chat-transcript", "payload", "custom"} <= set(
        TRANSCRIPT_KINDS
    )


def test_resolve_honors_explicit_home_for_claude_and_codex_without_env(
    tmp_path, monkeypatch
):
    """T-EC-05 (EC-5): with CLAUDE_CONFIG_DIR / CODEX_HOME unset, the Claude
    and Codex lookups must search under the explicit ``home=`` argument, not
    the real user home. Env vars keep precedence when set."""
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("CODEX_HOME", raising=False)

    home = tmp_path / "home"
    claude = _write(home / ".claude" / "projects" / "proj-a" / f"{SID}.jsonl")
    codex = _write(home / ".codex" / "sessions" / "2026" / "12" / "16"
                   / f"rollout-1-{SID}.jsonl")

    ref = resolve(SID, None, home=home)
    assert ref is not None
    assert ref.kind == "claude-code"
    assert ref.path == claude
    assert ref.session_id == SID

    claude.unlink()
    ref2 = resolve(SID, None, home=home)
    assert ref2 is not None
    assert ref2.kind == "codex"
    assert ref2.path == codex

    # env vars still win over the explicit home
    env_claude = tmp_path / "env-claude"
    env_hit = _write(env_claude / "projects" / "proj-b" / f"{SID}.jsonl")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(env_claude))
    ref3 = resolve(SID, None, home=home)
    assert ref3 is not None
    assert ref3.kind == "claude-code"
    assert ref3.path == env_hit
