"""TC-DRM-02 and TC-DRM-05 tests (DRM-0.5, DRM-2.1, DRM-2.2; DESIGN-DREAM-003 §5.3, §7.1-7.2).

Covers the provenance.db additive columns, the capture_span argument on link_memory,
the live-transcript byte span + SHA-256 recorded per ADD, and the encounter field
stamping (`first_seen_at`, `last_seen_at`, `encounter_count`, session_start fallback)
on both capture paths.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from conftest import FakeMemory, seed_session_row

ROOT = Path(__file__).resolve().parents[2]
for _p in (ROOT / "adapter", ROOT / "adapter" / "core"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

# The pre-Phase-1A provenance.db DDL (sessions.origin CHECK + memories FK): an existing
# database created with these tables must gain the three nullable columns on open.
OLD_PROVENANCE_DDL = """
CREATE TABLE IF NOT EXISTS machines(
  id TEXT PRIMARY KEY, label TEXT, first_seen TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sessions(
  machine_id TEXT NOT NULL, session_id TEXT NOT NULL,
  origin TEXT NOT NULL CHECK(origin IN ('live','backfill')),
  source_agent TEXT NOT NULL,
  host TEXT, status TEXT NOT NULL DEFAULT 'ok',
  parser TEXT NOT NULL, parser_version TEXT NOT NULL,
  workspace_path TEXT, project_id TEXT, repo_root TEXT, git_remote TEXT, branch TEXT,
  session_start TEXT, session_end TEXT,
  transcript_path TEXT, transcript_kind TEXT, archive_path TEXT,
  title TEXT,
  content_hash TEXT, cursor INTEGER NOT NULL DEFAULT 0, bytes INTEGER DEFAULT 0,
  event_count INTEGER DEFAULT 0, lines_skipped INTEGER DEFAULT 0,
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
  PRIMARY KEY (machine_id, session_id));
CREATE TABLE IF NOT EXISTS memories(
  memory_id TEXT PRIMARY KEY,
  machine_id TEXT NOT NULL, session_id TEXT NOT NULL,
  event_range_start INTEGER, event_range_end INTEGER, text_hash TEXT,
  tags_json TEXT,
  sync_state TEXT NOT NULL DEFAULT 'synced',
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
  FOREIGN KEY (machine_id, session_id) REFERENCES sessions(machine_id, session_id));
"""


def _repo():
    import memory_core

    return memory_core.RepoContext(
        cwd="C:/proj", root="C:/proj", identity="https://example/repo",
        app_id="github", branch="main", head_sha="abc",
        project_id="proj-alpha", directory="",
    )


def _run_capture(cfg, transcript, session_id, *, fake, monkeypatch):
    from mem0_adapter import capture, llm_provider

    monkeypatch.setattr(llm_provider, "memory", lambda cfg=None: fake)
    hook_input = transcript.hook_input() if hasattr(transcript, "hook_input") else transcript
    return capture.capture_session(
        session_id, reason="flush:stop", cfg=cfg, repo=_repo(), hook_input=hook_input)


def _parsed(session_start=None, host="vscode"):
    return SimpleNamespace(session_start=session_start, workspace_path="C:/proj",
                           provenance_quality="full", host=host)


def _row(session_start=None):
    return {"session_id": "s1", "origin": "live", "source_agent": "vscode-copilot",
            "parser_version": "1", "session_start": session_start}


# ---------------------------------------------------------------- TC-DRM-02 (DRM-0.5, DRM-2.2)


def test_tc_drm_02_existing_provenance_db_gains_three_nullable_capture_columns(tmp_path):
    """TC-DRM-02 (DRM-0.5): an existing provenance.db gains the capture columns via migration."""
    from mem0_adapter import provenance

    path = tmp_path / "provenance.db"
    con = sqlite3.connect(str(path))
    con.executescript(OLD_PROVENANCE_DDL)
    con.execute(
        "INSERT INTO sessions(machine_id, session_id, origin, source_agent, parser, "
        "parser_version, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?)",
        ("mA", "s1", "live", "vscode-copilot", "copilot-events", "1",
         "2026-01-01T00:00:00Z", "2026-01-01T00:00:00Z"))
    con.execute(
        "INSERT INTO memories(memory_id, machine_id, session_id, created_at, updated_at) "
        "VALUES(?,?,?,?,?)",
        ("mem-old", "mA", "s1", "2026-01-01T00:00:00Z", "2026-01-01T00:00:00Z"))
    con.commit()
    con.close()

    reg = provenance.Registry(path)
    try:
        cols = {r[1]: r for r in reg.con.execute("PRAGMA table_info(memories)")}
        for name, decl in (("capture_cursor_start", "INTEGER"),
                           ("capture_cursor_end", "INTEGER"),
                           ("capture_span_sha256", "TEXT")):
            assert name in cols, f"migration did not add {name}"
            assert cols[name][3] == 0, f"{name} must be nullable"
            assert (cols[name][2] or "").upper() == decl
        row = reg.get_memory("mem-old")
        assert row is not None
        assert row["capture_cursor_start"] is None
        assert row["capture_cursor_end"] is None
        assert row["capture_span_sha256"] is None
    finally:
        reg.close()


def test_drm_0_5_provenance_constraints_stay_unchanged(tmp_path):
    """DRM-0.5: sessions.origin CHECK and the memories FK to sessions stay unchanged."""
    from mem0_adapter import provenance

    reg = provenance.Registry(tmp_path / "provenance.db")
    try:
        with pytest.raises(sqlite3.IntegrityError):
            reg.con.execute(
                "INSERT INTO sessions(machine_id, session_id, origin, source_agent, "
                "parser, parser_version, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?)",
                ("mA", "s-dream", "dream", "mem0-dream", "p", "1", "now", "now"))
        fks = list(reg.con.execute("PRAGMA foreign_key_list(memories)"))
        assert any(fk[2] == "sessions" for fk in fks), "memories FK to sessions was removed"
    finally:
        reg.close()


def test_tc_drm_02_link_memory_stores_span(make_cfg):
    """TC-DRM-02: link_memory(..., capture_span=(start, end, sha)) stores all three columns."""
    from mem0_adapter.provenance import open_registry

    cfg = make_cfg()
    reg = open_registry(cfg)
    try:
        seed_session_row(reg, cfg.machine_id, "s1")
        reg.link_memory("m1", cfg.machine_id, "s1", event_range=[0, 2], text_hash="h",
                        capture_span=(10, 42, "abc123"))
        row = reg.get_memory("m1")
        assert row["capture_cursor_start"] == 10
        assert row["capture_cursor_end"] == 42
        assert row["capture_span_sha256"] == "abc123"
        assert row["event_range_start"] == 0
        assert row["event_range_end"] == 2
    finally:
        reg.close()


def test_tc_drm_02_link_memory_keeps_first_span_on_conflict(make_cfg):
    """TC-DRM-02 (DRM-0.5): ON CONFLICT keeps the existing span with COALESCE."""
    from mem0_adapter.provenance import open_registry

    cfg = make_cfg()
    reg = open_registry(cfg)
    try:
        seed_session_row(reg, cfg.machine_id, "s1")
        reg.link_memory("m1", cfg.machine_id, "s1", event_range=[0, 1], text_hash="h1",
                        capture_span=(10, 42, "first"))
        reg.link_memory("m1", cfg.machine_id, "s1", event_range=[0, 2], text_hash="h2",
                        capture_span=(50, 90, "second"))
        row = reg.get_memory("m1")
        assert (row["capture_cursor_start"], row["capture_cursor_end"],
                row["capture_span_sha256"]) == (10, 42, "first")
        # existing conflict semantics are unchanged (event range / text hash still update)
        assert (row["event_range_start"], row["event_range_end"]) == (0, 2)
        assert row["text_hash"] == "h2"
        # a later link without a span never clears the recorded span
        reg.link_memory("m1", cfg.machine_id, "s1", event_range=[0, 3], capture_span=None)
        assert reg.get_memory("m1")["capture_span_sha256"] == "first"

        # a row first linked without a span accepts a later span (COALESCE(excluded, existing))
        reg.link_memory("m2", cfg.machine_id, "s1", event_range=[0, 1])
        reg.link_memory("m2", cfg.machine_id, "s1", event_range=[0, 1],
                        capture_span=(7, 9, "later"))
        row2 = reg.get_memory("m2")
        assert (row2["capture_cursor_start"], row2["capture_cursor_end"],
                row2["capture_span_sha256"]) == (7, 9, "later")
    finally:
        reg.close()


def test_tc_drm_02_federated_registry_forwards_capture_span(make_cfg):
    """DRM-0.5/§5.3: FederatedRegistry.link_memory forwards capture_span to the primary."""
    from mem0_adapter.federation import open_federated_registry

    cfg = make_cfg()
    fed = open_federated_registry(cfg)
    try:
        seed_session_row(fed, cfg.machine_id, "s1")
        fed.link_memory("m-fed", cfg.machine_id, "s1", event_range=[0, 1],
                        capture_span=(1, 5, "fed-sha"))
        row = fed.session_for_memory("m-fed")
        assert row["capture_cursor_start"] == 1
        assert row["capture_cursor_end"] == 5
        assert row["capture_span_sha256"] == "fed-sha"
    finally:
        fed.close()


def test_tc_drm_02_capture_records_span_and_sha_for_every_add(
        make_cfg, copilot_transcript, monkeypatch):
    """TC-DRM-02 (DRM-2.2): each ADD records (cursor, new_offset, sha256(bytes)) for its flush."""
    from mem0_adapter.provenance import open_registry

    cfg = make_cfg()
    fake = FakeMemory()
    tr = copilot_transcript("s-span")
    end1 = tr.turn("We deploy the adapter with pytest", "ok")
    res1 = _run_capture(cfg, tr, "s-span", fake=fake, monkeypatch=monkeypatch)
    assert res1["status"] == "semantic-succeeded", res1
    end2 = tr.turn("Run the unit suite after edits", "done")
    res2 = _run_capture(cfg, tr, "s-span", fake=fake, monkeypatch=monkeypatch)
    assert res2["status"] == "semantic-succeeded", res2
    raw = tr.bytes
    assert end2 > end1 > 0
    reg = open_registry(cfg)
    try:
        m1 = reg.get_memory("mem-1")
        m2 = reg.get_memory("mem-2")
        assert m1["capture_cursor_start"] == 0
        assert m1["capture_cursor_end"] == end1
        assert m1["capture_span_sha256"] == hashlib.sha256(raw[0:end1]).hexdigest()
        assert m2["capture_cursor_start"] == end1
        assert m2["capture_cursor_end"] == end2
        assert m2["capture_span_sha256"] == hashlib.sha256(raw[end1:end2]).hexdigest()
    finally:
        reg.close()


def test_tc_drm_02_capture_records_same_span_for_multiple_adds_in_one_flush(
        make_cfg, copilot_transcript, monkeypatch):
    """DRM-2.2: every ADD id of the flush gets the same (start, end, sha) span."""
    from mem0_adapter.provenance import open_registry

    cfg = make_cfg()
    fake = FakeMemory()
    fake.scripted_add = [{"results": [
        {"id": "a1", "event": "ADD", "memory": "fact one", "hash": "h1"},
        {"id": "a2", "event": "ADD", "memory": "fact two", "hash": "h2"},
    ]}]
    tr = copilot_transcript("s-multi")
    end1 = tr.turn("Two facts in one flush", "ok")
    res = _run_capture(cfg, tr, "s-multi", fake=fake, monkeypatch=monkeypatch)
    assert res["status"] == "semantic-succeeded", res
    digest = hashlib.sha256(tr.bytes[0:end1]).hexdigest()
    reg = open_registry(cfg)
    try:
        for mid in ("a1", "a2"):
            row = reg.get_memory(mid)
            assert (row["capture_cursor_start"], row["capture_cursor_end"],
                    row["capture_span_sha256"]) == (0, end1, digest)
    finally:
        reg.close()


def test_tc_drm_02_rotation_resets_span_start_to_zero(
        make_cfg, copilot_transcript, monkeypatch):
    """DRM-2.2/§7.2: a rotated (shorter) transcript restarts the span at byte 0."""
    from mem0_adapter.provenance import open_registry

    cfg = make_cfg()
    fake = FakeMemory()
    tr = copilot_transcript("s-rot")
    end1 = tr.turn("Original transcript question", "original answer")
    end1 = tr.offset
    assert end1 > 0
    res1 = _run_capture(cfg, tr, "s-rot", fake=fake, monkeypatch=monkeypatch)
    assert res1["status"] == "semantic-succeeded", res1

    rotated = [
        {"type": "session.start", "timestamp": "2026-12-14T09:00:00Z",
         "data": {"sessionId": "s-rot", "startTime": "2026-12-14T09:00:00Z",
                  "producer": "vscode-copilot-migration", "context": {"cwd": "C:/proj"}}},
        {"type": "user.message", "timestamp": "2026-12-14T09:00:05Z",
         "data": {"content": "Rotated shorter transcript"}},
    ]
    tr.path.write_bytes("".join(json.dumps(e) + "\n" for e in rotated).encode("utf-8"))
    end_new = tr.offset
    assert end_new < end1, "rotated file must be shorter than the stored cursor"
    res2 = _run_capture(cfg, tr, "s-rot", fake=fake, monkeypatch=monkeypatch)
    assert res2["status"] == "semantic-succeeded", res2
    reg = open_registry(cfg)
    try:
        m2 = reg.get_memory("mem-2")
        assert m2["capture_cursor_start"] == 0
        assert m2["capture_cursor_end"] == end_new
        assert m2["capture_span_sha256"] == hashlib.sha256(tr.bytes[0:end_new]).hexdigest()
    finally:
        reg.close()


def test_tc_drm_02_span_sha_is_null_when_bytes_cannot_be_read(
        make_cfg, copilot_transcript, monkeypatch):
    """DRM-2.2: when the live transcript bytes cannot be read the sha256 is NULL."""
    from mem0_adapter import capture
    from mem0_adapter.provenance import open_registry

    cfg = make_cfg()
    fake = FakeMemory()
    tr = copilot_transcript("s-unreadable")
    end1 = tr.turn("We pin the archive format", "ok")
    real = capture.resolve_parser("copilot-events", "live")

    class _DisappearingParser:
        def parse(self, target, cursor):
            parsed = real.parse(target, cursor)
            tr.path.unlink()  # bytes are gone before the span SHA is computed
            return parsed

    monkeypatch.setattr(capture, "resolve_parser", lambda name, origin: _DisappearingParser())
    res = _run_capture(cfg, tr, "s-unreadable", fake=fake, monkeypatch=monkeypatch)
    assert res["status"] == "semantic-succeeded", res
    reg = open_registry(cfg)
    try:
        row = reg.get_memory("mem-1")
        assert row["capture_cursor_start"] == 0
        assert row["capture_cursor_end"] == end1
        assert row["capture_span_sha256"] is None
    finally:
        reg.close()


def test_tc_drm_02_message_only_capture_records_no_span(make_cfg, monkeypatch):
    """DRM-2.2: message-only (Codex) captures record no capture span."""
    from mem0_adapter import capture, llm_provider
    from mem0_adapter.provenance import open_registry

    cfg = make_cfg()
    fake = FakeMemory()
    monkeypatch.setattr(llm_provider, "memory", lambda cfg=None: fake)
    monkeypatch.setattr(capture, "resolve_transcript", lambda *a, **k: None)
    hook = {"session_id": "s-codex", "cwd": "C:/proj",
            "user_prompt": "Use the flag --retries 3",
            "last_assistant_message": "Noted.",
            "timestamp": "2026-12-20T08:00:00Z",
            "_capture_context": {"parser": "codex-jsonl",
                                 "provenance_quality": "message-only"}}
    res = capture.capture_session("s-codex", reason="flush:stop", cfg=cfg, repo=_repo(),
                                  hook_input=hook)
    assert res["status"] == "semantic-succeeded", res
    assert res.get("provenance_quality") == "message-only"
    reg = open_registry(cfg)
    try:
        row = reg.get_memory("mem-1")
        assert row is not None
        assert row["capture_cursor_start"] is None
        assert row["capture_cursor_end"] is None
        assert row["capture_span_sha256"] is None
    finally:
        reg.close()


# ---------------------------------------------------------------- TC-DRM-05 (DRM-2.1)


def test_tc_drm_05_full_path_stamps_encounter_fields(
        make_cfg, copilot_transcript, monkeypatch):
    """TC-DRM-05 (DRM-2.1): full path stamps first/last_seen_at = session start, count = 1."""
    cfg = make_cfg()
    fake = FakeMemory()
    tr = copilot_transcript("s-stamp", start_time="2026-12-13T10:00:00Z")
    tr.turn("We chose Redis for caching", "Noted.")
    res = _run_capture(cfg, tr, "s-stamp", fake=fake, monkeypatch=monkeypatch)
    assert res["status"] == "semantic-succeeded", res
    md = fake.add_calls[0]["metadata"]
    assert md["session_start"] == "2026-12-13T10:00:00Z"
    assert md["first_seen_at"] == "2026-12-13T10:00:00Z"
    assert md["last_seen_at"] == "2026-12-13T10:00:00Z"
    assert md["encounter_count"] == 1


def test_tc_drm_05_third_flush_without_session_start_uses_registry_row(
        make_cfg, copilot_transcript, monkeypatch):
    """TC-DRM-05: a third Copilot flush has no session.start event; registry start is used."""
    cfg = make_cfg()
    fake = FakeMemory()
    tr = copilot_transcript("s-thirds", start_time="2026-12-13T10:00:00Z")
    tr.turn("first question", "answer one")
    assert _run_capture(cfg, tr, "s-thirds", fake=fake,
                        monkeypatch=monkeypatch)["status"] == "semantic-succeeded"
    tr.turn("second question", "answer two")
    assert _run_capture(cfg, tr, "s-thirds", fake=fake,
                        monkeypatch=monkeypatch)["status"] == "semantic-succeeded"
    tr.turn("third question", "answer three")
    res3 = _run_capture(cfg, tr, "s-thirds", fake=fake, monkeypatch=monkeypatch)
    assert res3["status"] == "semantic-succeeded", res3
    assert len(fake.add_calls) == 3
    for call in fake.add_calls[1:]:
        md = call["metadata"]
        assert md["session_start"] == "2026-12-13T10:00:00Z"
        assert md["first_seen_at"] == "2026-12-13T10:00:00Z"
        assert md["last_seen_at"] == "2026-12-13T10:00:00Z"
        assert md["encounter_count"] == 1


def test_tc_drm_05_message_only_path_stamps_encounter_fields(make_cfg, monkeypatch):
    """TC-DRM-05 (DRM-2.1): message-only path stamps the same encounter keys."""
    from mem0_adapter import capture, llm_provider

    cfg = make_cfg()
    fake = FakeMemory()
    monkeypatch.setattr(llm_provider, "memory", lambda cfg=None: fake)
    monkeypatch.setattr(capture, "resolve_transcript", lambda *a, **k: None)
    hook = {"session_id": "s-codex-2", "cwd": "C:/proj",
            "user_prompt": "Keep the retries at three",
            "last_assistant_message": "Done.",
            "timestamp": "2026-12-20T08:00:00Z",
            "_capture_context": {"parser": "codex-jsonl",
                                 "provenance_quality": "message-only"}}
    res = capture.capture_session("s-codex-2", reason="flush:stop", cfg=cfg, repo=_repo(),
                                  hook_input=hook)
    assert res["status"] == "semantic-succeeded", res
    md = fake.add_calls[0]["metadata"]
    assert md["session_start"] == "2026-12-20T08:00:00Z"
    assert md["first_seen_at"] == "2026-12-20T08:00:00Z"
    assert md["last_seen_at"] == "2026-12-20T08:00:00Z"
    assert md["encounter_count"] == 1


def test_drm_2_1_build_metadata_parser_start_wins_over_registry_row(make_cfg):
    """DRM-2.1/§7.1: the parser's session start takes precedence over the registry row."""
    from mem0_adapter import capture

    cfg = make_cfg()
    md = capture.build_metadata(
        cfg, None, _row("2026-10-01T00:00:00Z"), _parsed("2026-12-13T10:00:00Z"), (0, 1))
    assert md["session_start"] == "2026-12-13T10:00:00Z"
    assert md["first_seen_at"] == "2026-12-13T10:00:00Z"
    assert md["last_seen_at"] == "2026-12-13T10:00:00Z"
    assert md["encounter_count"] == 1


def test_drm_2_1_build_metadata_registry_start_used_when_parser_has_none(make_cfg):
    """DRM-2.1/§7.1: later flushes fall back to the registry row's session_start."""
    from mem0_adapter import capture

    cfg = make_cfg()
    md = capture.build_metadata(
        cfg, None, _row("2026-10-01T00:00:00Z"), _parsed(None), (0, 1))
    assert md["session_start"] == "2026-10-01T00:00:00Z"
    assert md["first_seen_at"] == "2026-10-01T00:00:00Z"
    assert md["last_seen_at"] == "2026-10-01T00:00:00Z"
    assert md["encounter_count"] == 1


def test_drm_2_1_build_metadata_utc_now_fallback_applies_to_all_three_dates(make_cfg):
    """DRM-2.1: when neither parser nor registry has a start, all dates use current UTC."""
    from mem0_adapter import capture

    cfg = make_cfg()
    before = datetime.now(timezone.utc) - timedelta(seconds=1)
    md = capture.build_metadata(cfg, None, _row(None), _parsed(None), (0, 1))
    after = datetime.now(timezone.utc) + timedelta(seconds=1)

    def _parse(value):
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))

    for key in ("session_start", "first_seen_at", "last_seen_at"):
        stamp = _parse(md[key])
        assert before <= stamp <= after, f"{key}={md[key]!r} not in the current-UTC window"
    assert md["session_start"] == md["first_seen_at"] == md["last_seen_at"]
    assert md["encounter_count"] == 1


def test_drm_2_1_strip_identity_keys_preserves_encounter_fields(make_cfg):
    """§7.1: strip_identity_keys still runs last and must not strip the new keys."""
    from mem0_adapter import capture

    cfg = make_cfg()
    md = capture.build_metadata(
        cfg, None, _row("2026-10-01T00:00:00Z"), _parsed(None), (0, 1))
    md.update({"user_id": "u", "run_id": "r", "agent_id": "a", "actor_id": "x"})
    stripped = capture.strip_identity_keys(md)
    for key in ("user_id", "run_id", "agent_id", "actor_id"):
        assert key not in stripped
    for key in ("first_seen_at", "last_seen_at", "encounter_count", "session_start"):
        assert key in stripped


def _scripted_add_batch(prefix: str, count: int) -> dict:
    return {"results": [
        {"id": f"{prefix}-{index}", "event": "ADD", "memory": f"fact {prefix} {index}"}
        for index in range(count)
    ]}


def test_fix_f2_three_captures_count_active_adds_and_spawn_once(
        make_cfg, copilot_transcript, monkeypatch):
    from mem0_adapter import ledger, local_swap
    from mem0_adapter.dream import runctl

    cfg = make_cfg(config_json={
        "archive": {"enabled": False},
        "reinforce": {"enabled": False},
        "dream": {"enabled": True, "idle_trigger_enabled": True,
                  "volume_trigger_count": 40},
    })
    fake = FakeMemory()
    fake.scripted_add = [_scripted_add_batch(f"flush-{flush}", 15) for flush in range(3)]
    monkeypatch.setattr(local_swap, "searcher", lambda cfg=None: None)
    spawned = []
    real_trigger = runctl.maybe_spawn_idle_run

    def trigger(cfg, *, adds, last_completed_at, spawn=None):
        return real_trigger(
            cfg, adds=adds, last_completed_at=last_completed_at,
            spawn=lambda: spawned.append(adds),
        )

    monkeypatch.setattr(runctl, "maybe_spawn_idle_run", trigger)
    transcript = copilot_transcript("s-volume")
    for flush in range(3):
        transcript.turn(f"question {flush}", f"answer {flush}")
        result = _run_capture(cfg, transcript, "s-volume", fake=fake, monkeypatch=monkeypatch)
        assert result["status"] == "semantic-succeeded", result

    led = ledger.open_ledger(cfg)
    try:
        row = led.con.execute(
            "SELECT adds_since_last_run FROM dream_counters WHERE user_id=?", (cfg.user_id,)
        ).fetchone()
        assert row is not None and row[0] == 45
    finally:
        led.close()
    assert spawned == [45]


def test_fix_f2_reinforcement_archived_adds_do_not_increment(
        make_cfg, copilot_transcript, monkeypatch):
    from mem0_adapter import ledger, reinforce
    from mem0_adapter.dream import runctl

    cfg = make_cfg(config_json={
        "archive": {"enabled": False},
        "reinforce": {"enabled": True},
        "dream": {"enabled": True, "idle_trigger_enabled": True},
    })
    fake = FakeMemory()
    fake.scripted_add = [_scripted_add_batch("archived", 15)]
    monkeypatch.setattr(
        reinforce, "run_pass",
        lambda cfg, *, new_memories, **kwargs: {
            "archived_ids": [item["id"] for item in new_memories],
            "reinforced_ids": [],
        },
    )
    monkeypatch.setattr(reinforce, "observe_recalls", lambda *args, **kwargs: {})
    trigger_adds = []
    monkeypatch.setattr(
        runctl, "maybe_spawn_idle_run",
        lambda cfg, *, adds, last_completed_at, spawn=None: trigger_adds.append(adds) or None,
    )
    transcript = copilot_transcript("s-archived")
    transcript.turn("question", "answer")
    result = _run_capture(cfg, transcript, "s-archived", fake=fake, monkeypatch=monkeypatch)
    assert result["status"] == "semantic-succeeded", result
    assert trigger_adds == [0]
    led = ledger.open_ledger(cfg)
    try:
        row = led.con.execute(
            "SELECT adds_since_last_run FROM dream_counters WHERE user_id=?", (cfg.user_id,)
        ).fetchone()
        assert row is None or row[0] == 0
    finally:
        led.close()


def test_fix_f2_message_only_capture_counts_active_adds(make_cfg, monkeypatch):
    from mem0_adapter import capture, ledger, llm_provider, local_swap
    from mem0_adapter.dream import runctl

    cfg = make_cfg(config_json={
        "archive": {"enabled": False},
        "reinforce": {"enabled": False},
        "dream": {"enabled": True, "idle_trigger_enabled": True,
                  "volume_trigger_count": 40},
    })
    fake = FakeMemory()
    fake.scripted_add = [_scripted_add_batch("codex", 15)]
    monkeypatch.setattr(llm_provider, "memory", lambda cfg=None: fake)
    monkeypatch.setattr(capture, "resolve_transcript", lambda *args, **kwargs: None)
    monkeypatch.setattr(local_swap, "searcher", lambda cfg=None: None)
    trigger_adds = []
    monkeypatch.setattr(
        runctl, "maybe_spawn_idle_run",
        lambda cfg, *, adds, last_completed_at, spawn=None: trigger_adds.append(adds) or None,
    )
    hook = {
        "session_id": "s-codex-volume", "cwd": "C:/proj",
        "user_prompt": "Keep the retries at three", "last_assistant_message": "Done.",
        "timestamp": "2026-12-20T08:00:00Z",
        "_capture_context": {"parser": "codex-jsonl",
                             "provenance_quality": "message-only"},
    }
    result = capture.capture_session(
        "s-codex-volume", reason="flush:stop", cfg=cfg, repo=_repo(), hook_input=hook,
    )
    assert result["status"] == "semantic-succeeded", result
    assert trigger_adds == [15]
    led = ledger.open_ledger(cfg)
    try:
        row = led.con.execute(
            "SELECT adds_since_last_run FROM dream_counters WHERE user_id=?", (cfg.user_id,)
        ).fetchone()
        assert row is not None and row[0] == 15
    finally:
        led.close()


def test_fix_f2_ledger_failure_is_best_effort(make_cfg, monkeypatch):
    from mem0_adapter import capture, ledger

    cfg = make_cfg()
    monkeypatch.setattr(ledger, "open_ledger", lambda cfg: (_ for _ in ()).throw(RuntimeError("ledger down")))
    capture._dream_after_capture(cfg, 15)
