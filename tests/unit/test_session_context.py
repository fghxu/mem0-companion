"""TC-PI-01…09 — active-session resolution for MCP writes.

The MCP server is long-lived and receives no per-chat session header, so a
write must be correlated from evidence the hooks already recorded. These tests
pin the order (env → request meta → evidence → manual), the cwd preference, the
recency fallback, ambiguity reporting, and the manual-session shape.
"""
from __future__ import annotations

import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
for path in (ROOT / "adapter", ROOT / "adapter" / "core"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

import memory_core
from mem0_adapter.config import load_config
from mem0_adapter.provenance import open_registry


@pytest.fixture(scope="module")
def session_context():
    try:
        from mem0_adapter import session_context as module
    except Exception as exc:  # noqa: BLE001
        pytest.fail(f"mem0_adapter.session_context is not implemented: {exc}")
    return module


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    config = load_config(data_dir=tmp_path / "data", env={"MEM0_USER_ID": "smoke-test"})
    monkeypatch.setenv("MEM0_CODE_DATA_DIR", str(config.data_dir))
    return config


@pytest.fixture
def store(cfg):
    evidence = memory_core.EvidenceStore(Path(cfg.data_dir) / "evidence.sqlite3")
    yield evidence
    evidence.close()


def seed(store, session_id: str, root: str, *, kind: str = "user_prompt",
         age_seconds: int = 0) -> None:
    repo = store.repo_for_session(session_id, root)
    store.record_event(repo, session_id, kind, {"text": "hello"})
    if age_seconds:
        when = (datetime.now(timezone.utc) - timedelta(seconds=age_seconds)).isoformat()
        store.conn.execute(
            "UPDATE events SET created_at=? WHERE session_id=?", (when, session_id)
        )
        store.conn.commit()


# ---------------------------------------------------------------- TC-PI-01


def test_pi_01_env_override_wins(session_context, cfg, store):
    seed(store, "sess-hook", r"C:\git\project-a")
    ref = session_context.resolve_active_session(
        cfg, cwd=r"C:\git\project-a", store=store,
        env={"MEM0_SESSION_ID": "sess-explicit"},
    )
    assert ref.session_id == "sess-explicit"
    assert ref.source == "env"
    assert ref.confidence == "high"


# ---------------------------------------------------------------- TC-PI-02


@pytest.mark.parametrize("value", ["", "   ", "*", "**"])
def test_pi_02_blank_or_wildcard_env_is_ignored(session_context, cfg, store, value):
    seed(store, "sess-hook", r"C:\git\project-a")
    ref = session_context.resolve_active_session(
        cfg, cwd=r"C:\git\project-a", store=store, env={"MEM0_SESSION_ID": value}
    )
    assert ref.session_id == "sess-hook"
    assert ref.source == "hook"


# ---------------------------------------------------------------- TC-PI-03


def test_pi_03_request_meta_session_key_is_accepted(session_context, cfg, store):
    ref = session_context.resolve_active_session(
        cfg, store=store, env={}, meta={"_meta": {"session_id": "sess-meta"}}
    )
    assert ref.session_id == "sess-meta"
    assert ref.source == "meta"


def test_pi_03_codex_meta_namespace_is_accepted(session_context, cfg, store):
    ref = session_context.resolve_active_session(
        cfg, store=store, env={},
        meta={"_meta": {"x-codex-turn-metadata": {"session_id": "sess-codex"}}},
    )
    assert ref.session_id == "sess-codex"
    assert ref.source == "meta"


# ---------------------------------------------------------------- TC-PI-04


def test_pi_04_cwd_match_is_high_confidence(session_context, cfg, store):
    seed(store, "sess-a", r"C:\git\project-a")
    seed(store, "sess-b", r"C:\git\project-b")
    ref = session_context.resolve_active_session(
        cfg, cwd=r"C:\git\project-a", store=store, env={}
    )
    assert ref.session_id == "sess-a"
    assert ref.matched_on == "cwd"
    assert ref.confidence == "high"
    assert ref.ambiguous is False


def test_pi_04_subdirectory_of_root_matches(session_context, cfg, store):
    seed(store, "sess-a", r"C:\git\project-a")
    ref = session_context.resolve_active_session(
        cfg, cwd=r"C:\git\project-a\adapter\mem0_adapter", store=store, env={}
    )
    assert ref.session_id == "sess-a"
    assert ref.matched_on == "cwd"


# ---------------------------------------------------------------- TC-PI-05


def test_pi_05_no_cwd_match_falls_back_to_recency(session_context, cfg, store):
    seed(store, "sess-old", r"C:\git\project-a", age_seconds=60)
    seed(store, "sess-new", r"C:\git\project-b")
    ref = session_context.resolve_active_session(
        cfg, cwd=r"C:\git\elsewhere", store=store, env={}
    )
    assert ref.session_id == "sess-new"
    assert ref.matched_on == "recency"
    assert ref.confidence == "low"


# ---------------------------------------------------------------- TC-PI-06


def test_pi_06_stale_sessions_are_ignored(session_context, cfg, store):
    seed(store, "sess-stale", r"C:\git\project-a", age_seconds=3600)
    ref = session_context.resolve_active_session(
        cfg, cwd=r"C:\git\project-a", store=store, env={}
    )
    assert ref.source == "manual"
    assert ref.matched_on == "none"


def test_pi_06_window_is_configurable(session_context, cfg, store, monkeypatch):
    seed(store, "sess-aged", r"C:\git\project-a", age_seconds=120)
    monkeypatch.setattr(cfg, "memory_session_window_seconds", 60, raising=False)
    ref = session_context.resolve_active_session(
        cfg, cwd=r"C:\git\project-a", store=store, env={}
    )
    assert ref.source == "manual"


# ---------------------------------------------------------------- TC-PI-07


def test_pi_07_manual_session_id_and_row(session_context, cfg):
    # An injected `now` must be used as-is: converting it to UTC or machine-local
    # time would make the date machine-dependent.
    ref = session_context.resolve_active_session(
        cfg, store=None, env={}, cwd=None,
        now=datetime(2026, 12, 13, 0, 30, tzinfo=timezone(timedelta(hours=14))),
    )
    assert ref.session_id == "manual-20261213"
    assert ref.source == "manual"
    assert re.fullmatch(r"manual-\d{8}", ref.session_id)

    registry = open_registry(cfg)
    try:
        row = session_context.ensure_session(registry, cfg, ref)
        assert row["origin"] == "live"          # sessions.origin CHECK
        assert row["parser"] == "manual"
        assert row["archive_path"] is None
        assert row["title"]
    finally:
        registry.close()


# ---------------------------------------------------------------- TC-PI-08


def test_pi_08_two_cwd_matches_in_the_same_instant_are_ambiguous(
    session_context, cfg, store
):
    seed(store, "sess-one", r"C:\git\project-a")
    seed(store, "sess-two", r"C:\git\project-a")
    ref = session_context.resolve_active_session(
        cfg, cwd=r"C:\git\project-a", store=store, env={}
    )
    assert ref.session_id in {"sess-one", "sess-two"}
    assert ref.ambiguous is True
    assert ref.confidence == "low"


# ---------------------------------------------------------------- TC-PI-09


def test_pi_09_missing_evidence_db_degrades_to_manual(session_context, cfg):
    # A data dir with no evidence.sqlite3 must not raise.
    ref = session_context.resolve_active_session(
        cfg, cwd=r"C:\git\project-a", store=None, env={}
    )
    assert ref.source == "manual"


def test_pi_09_corrupt_evidence_db_degrades_to_manual(session_context, cfg):
    db = Path(cfg.data_dir) / "evidence.sqlite3"
    db.parent.mkdir(parents=True, exist_ok=True)
    db.write_bytes(b"not a sqlite database")
    ref = session_context.resolve_active_session(
        cfg, cwd=r"C:\git\project-a", store=None, env={}
    )
    assert ref.source == "manual"


# ---------------------------------------------------------------- RF-14 (T-SES-01..07)


@pytest.mark.parametrize("kind", ["assistant_stop", "tool_result", "tool_failure"])
def test_rf14_assistant_stop_tool_result_and_tool_failure_are_active_evidence(
    session_context, cfg, store, kind
):
    seed(store, "sess-kind", r"C:\git\project-a", kind=kind)
    ref = session_context.resolve_active_session(
        cfg, cwd=r"C:\git\project-a", store=store, env={}
    )
    assert ref.session_id == "sess-kind"
    assert ref.source == "hook"
    assert ref.matched_on == "cwd"
    assert ref.confidence == "high"


def _fresh_transcript(tmp_path, monkeypatch, session_id, *, mtime_age_seconds=0):
    """Create a temp transcript file and monkeypatch transcript.resolve to it."""
    import os

    path = tmp_path / "transcripts" / f"{session_id}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{"hello": 1}\n', encoding="utf-8")
    when = time.time() - mtime_age_seconds
    os.utime(path, (when, when))
    from mem0_adapter import transcript

    monkeypatch.setattr(
        transcript, "resolve",
        lambda sid, hook_input=None, **kw: transcript.TranscriptRef(
            path, "session-state", sid
        ),
    )
    return path


def test_rf14_old_event_with_fresh_transcript_mtime_resolves_cwd_high(
    session_context, cfg, store, tmp_path, monkeypatch
):
    seed(store, "sess-live", r"C:\git\project-a", age_seconds=3000)
    _fresh_transcript(tmp_path, monkeypatch, "sess-live")
    ref = session_context.resolve_active_session(
        cfg, cwd=r"C:\git\project-a", store=store, env={}
    )
    assert ref.session_id == "sess-live"
    assert ref.source == "hook"
    assert ref.matched_on == "cwd"
    assert ref.confidence == "high"


def test_rf14_old_event_without_transcript_stays_manual(
    session_context, cfg, store, monkeypatch
):
    seed(store, "sess-stale", r"C:\git\project-a", age_seconds=3000)
    from mem0_adapter import transcript

    monkeypatch.setattr(transcript, "resolve", lambda *a, **kw: None)
    ref = session_context.resolve_active_session(
        cfg, cwd=r"C:\git\project-a", store=store, env={}
    )
    assert ref.source == "manual"
    assert ref.matched_on == "none"


def test_rf14_old_event_with_stale_transcript_mtime_stays_manual(
    session_context, cfg, store, tmp_path, monkeypatch
):
    seed(store, "sess-stale", r"C:\git\project-a", age_seconds=3000)
    _fresh_transcript(tmp_path, monkeypatch, "sess-stale", mtime_age_seconds=2000)
    ref = session_context.resolve_active_session(
        cfg, cwd=r"C:\git\project-a", store=store, env={}
    )
    assert ref.source == "manual"


def test_rf14_live_transcript_window_is_configurable_and_bounded(
    session_context, cfg, store, tmp_path, monkeypatch
):
    seed(store, "sess-live", r"C:\git\project-a", age_seconds=3000)
    _fresh_transcript(tmp_path, monkeypatch, "sess-live")
    monkeypatch.setattr(cfg, "memory_live_transcript_window_seconds", 100, raising=False)
    ref = session_context.resolve_active_session(
        cfg, cwd=r"C:\git\project-a", store=store, env={}
    )
    assert ref.source == "manual"  # 3000s old event is outside the 100s live window

    # A 50s-old event inside the 100s live window with a fresh transcript resolves.
    store2 = memory_core.EvidenceStore(Path(cfg.data_dir) / "evidence.sqlite3")
    try:
        seed(store2, "sess-recent", r"C:\git\project-a", age_seconds=50)
        _fresh_transcript(tmp_path, monkeypatch, "sess-recent")
        ref = session_context.resolve_active_session(
            cfg, cwd=r"C:\git\project-a", store=store2, env={}
        )
        assert ref.session_id == "sess-recent"
        assert ref.source == "hook"
        assert ref.matched_on == "cwd"
    finally:
        store2.close()


def test_rf14_live_transcript_extension_requires_cwd_root_match(
    session_context, cfg, store, tmp_path, monkeypatch
):
    seed(store, "sess-a", r"C:\git\project-a", age_seconds=3000)
    _fresh_transcript(tmp_path, monkeypatch, "sess-a")
    ref = session_context.resolve_active_session(
        cfg, cwd=r"C:\git\project-b", store=store, env={}
    )
    assert ref.source == "manual"
    assert ref.matched_on == "none"


def test_rf13_manual_session_id_contract_unchanged(session_context):
    ref = session_context.manual_session_id(
        datetime(2026, 12, 13, 0, 30, tzinfo=timezone(timedelta(hours=14)))
    )
    assert ref == "manual-20261213"
    assert re.fullmatch(r"manual-\d{8}", ref)
