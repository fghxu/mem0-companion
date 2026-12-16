"""TC-PRV-01..08, TC-PRV-10 — provenance registry (adapter\\mem0_adapter\\provenance.py).

Authority: DESIGN §11.1 (DDL), §11.3 (key queries), TEST-PLAN §9.
TC-PRV-09 (reconciliation vs Qdrant) is integration and lands with step 5.
"""
import json
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from mem0_adapter.config import load_config
from mem0_adapter.provenance import DDL, Registry, open_registry


def cfg(tmp_path):
    d = tmp_path / "cfg"
    d.mkdir(exist_ok=True)
    return load_config(data_dir=d, env={})


def upsert(reg, machine, sid, **kw):
    meta = {"origin": "live", "source_agent": "copilot-harness", "host": "unknown",
            "parser": "copilot-events", "parser_version": "1",
            "workspace_path": "c:\\git\\x", "session_start": "2026-12-01T00:00:00Z"}
    meta.update(kw)
    return reg.upsert_session(machine, sid, meta)


# ---------------------------------------------------------------- TC-PRV-01


def test_prv_01_ddl_idempotent(tmp_path):
    c = cfg(tmp_path)
    r1 = open_registry(c)
    r2 = open_registry(c)
    # schema present exactly once, WAL mode on
    with sqlite3.connect(c.registry_path) as con:
        assert con.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        names = {row[0] for row in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
    for t in ("machines", "sessions", "memories", "dup_marks", "tombstones", "sync_log"):
        assert t in names
    r1.close(); r2.close()


# ---------------------------------------------------------------- TC-PRV-02


def test_prv_02_composite_key(tmp_path):
    reg = open_registry(cfg(tmp_path))
    upsert(reg, "mA", "same-sid")
    upsert(reg, "mB", "same-sid")
    a = reg.get_session("mA", "same-sid")
    b = reg.get_session("mB", "same-sid")
    assert a and b
    assert a["machine_id"] == "mA" and b["machine_id"] == "mB"
    assert len(reg.list_sessions()) == 2
    reg.close()


# ---------------------------------------------------------------- TC-PRV-03


def test_prv_03_upsert_preserves_cursor(tmp_path):
    reg = open_registry(cfg(tmp_path))
    upsert(reg, "mA", "s1")
    reg.advance_cursor("mA", "s1", cursor=5000, bytes_read=5000,
                       event_count=42, lines_skipped=1)
    # re-upsert meta only -> cursor unchanged
    upsert(reg, "mA", "s1", workspace_path="c:\\git\\y")
    row = reg.get_session("mA", "s1")
    assert row["cursor"] == 5000 and row["bytes"] == 5000
    assert row["event_count"] == 42 and row["lines_skipped"] == 1
    assert row["workspace_path"] == "c:\\git\\y"  # meta updated
    reg.close()


# ---------------------------------------------------------------- TC-PRV-04


def test_prv_04_memory_link_and_range(tmp_path):
    reg = open_registry(cfg(tmp_path))
    upsert(reg, "mA", "s1")
    reg.link_memory("mem-1", "mA", "s1", event_range=(3, 9), text_hash="abc")
    row = reg.get_memory("mem-1")
    assert row["memory_id"] == "mem-1"
    assert row["event_range_start"] == 3 and row["event_range_end"] == 9
    assert row["text_hash"] == "abc"
    assert row["sync_state"] == "synced"
    # re-link same id updates, not duplicates
    reg.link_memory("mem-1", "mA", "s1", event_range=(3, 12), text_hash="def")
    with sqlite3.connect(cfg(tmp_path).registry_path) as con:
        n = con.execute("SELECT COUNT(*) FROM memories WHERE memory_id='mem-1'").fetchone()[0]
    assert n == 1
    assert reg.get_memory("mem-1")["event_range_end"] == 12
    reg.close()


# ---------------------------------------------------------------- TC-PRV-05


def test_prv_05_memories_for_session(tmp_path):
    reg = open_registry(cfg(tmp_path))
    upsert(reg, "mA", "s1")
    reg.link_memory("m-1", "mA", "s1", event_range=(0, 5), text_hash="a")
    reg.link_memory("m-2", "mA", "s1", event_range=(6, 10), text_hash="b")
    upsert(reg, "mA", "other")  # FK: a memory's session row must exist first
    reg.link_memory("m-3", "mA", "other", event_range=(0, 1), text_hash="c")
    rows = reg.memories_for_session("mA", "s1")
    ids = {r["memory_id"] for r in rows}
    assert ids == {"m-1", "m-2"}
    assert all("event_range_start" in r and "event_range_end" in r for r in rows)
    reg.close()


# ---------------------------------------------------------------- TC-PRV-06


def test_prv_06_session_for_memory(tmp_path):
    c = cfg(tmp_path)
    reg = open_registry(c)
    upsert(reg, "mA", "s1", session_start="2026-12-01T00:00:00Z")
    reg.set_archive_path("mA", "s1", str(c.data_dir / "archive" / "mA" / "s1"))
    reg.link_memory("mem-9", "mA", "s1", event_range=(2, 4), text_hash="h")
    block = reg.session_for_memory("mem-9")
    assert block["session_id"] == "s1" and block["machine_id"] == "mA"
    assert block["session_start"] == "2026-12-01T00:00:00Z"
    assert block["archive_path"].endswith("s1")
    assert block["event_range_start"] == 2
    reg.close()


# ---------------------------------------------------------------- TC-PRV-07


def test_prv_07_pending_sync_states(tmp_path):
    reg = open_registry(cfg(tmp_path))
    upsert(reg, "mA", "s1")
    reg.link_memory("ok-1", "mA", "s1", event_range=(0, 1), text_hash="a")
    reg.link_memory("pend-1", "mA", "s1", event_range=(0, 1), text_hash="b", sync_state="pending")
    reg.link_memory("fail-1", "mA", "s1", event_range=(0, 1), text_hash="c", sync_state="failed")
    pend = {r["memory_id"] for r in reg.pending_sync()}
    assert pend == {"pend-1", "fail-1"}
    # transition recorded in sync_log
    reg.set_sync_state("pend-1", "synced")
    with sqlite3.connect(cfg(tmp_path).registry_path) as con:
        logs = con.execute("SELECT kind, detail FROM sync_log").fetchall()
    assert any("pend-1" in (d or "") for _k, d in logs)
    assert "pend-1" not in {r["memory_id"] for r in reg.pending_sync()}
    reg.close()


# ---------------------------------------------------------------- TC-PRV-08


def test_prv_08_tombstone(tmp_path):
    reg = open_registry(cfg(tmp_path))
    upsert(reg, "mA", "s1")
    reg.link_memory("gone-1", "mA", "s1", event_range=(0, 2), text_hash="a")
    snapshot = reg.get_memory("gone-1")
    reg.tombstone("gone-1", reason="dedupe-merge", replaced_by="keep-1",
                  provenance=snapshot)
    # tombstone row keeps full last-known record JSON
    t = reg.get_tombstone("gone-1")
    assert t["reason"] == "dedupe-merge" and t["replaced_by"] == "keep-1"
    assert json.loads(t["provenance_json"])["memory_id"] == "gone-1"
    # queries exclude tombstoned ids
    assert "gone-1" not in {r["memory_id"] for r in reg.memories_for_session("mA", "s1")}
    assert reg.session_for_memory("gone-1") is None
    reg.close()


# ---------------------------------------------------------------- TC-PRV-10


def test_prv_10_concurrent_writers(tmp_path):
    c = cfg(tmp_path)
    open_registry(c).close()  # ensure schema
    script = tmp_path / "writer.py"
    script.write_text(
        "import sys\n"
        f"sys.path.insert(0, {str(Path(__file__).resolve().parents[2] / 'adapter')!r})\n"
        "from mem0_adapter.config import load_config\n"
        "from mem0_adapter.provenance import open_registry\n"
        f"c = load_config(data_dir={str(c.data_dir)!r}, env={{}})\n"
        "reg = open_registry(c)\n"
        "sid = sys.argv[1]\n"
        "reg.upsert_session('mA', sid, {'origin':'live','source_agent':'copilot-harness',"
        "'parser':'copilot-events','parser_version':'1'})\n"
        "reg.close()\n",
        encoding="utf-8",
    )
    procs = [
        subprocess.Popen([sys.executable, str(script), f"sess-{i}"])
        for i in range(6)
    ]
    codes = [p.wait(timeout=30) for p in procs]
    assert all(code == 0 for code in codes), codes
    reg = open_registry(c)
    sids = {r["session_id"] for r in reg.list_sessions("mA")}
    assert {f"sess-{i}" for i in range(6)} <= sids
    reg.close()


# ---------------------------------------------------------------- dup_marks (band 40-79)


def test_dup_marks_roundtrip(tmp_path):
    reg = open_registry(cfg(tmp_path))
    upsert(reg, "mA", "s1")
    reg.link_memory("a", "mA", "s1", event_range=(0, 1), text_hash="a")
    reg.link_memory("b", "mA", "s1", event_range=(0, 1), text_hash="b")
    reg.mark_dup("b", dup_of="a", similarity=0.93)
    assert reg.is_dup_marked("b") is True
    assert reg.is_dup_marked("a") is False
    reg.close()


# ---------------------------------------------------------------- F7: title column


def test_f7_title_migration_from_old_schema(tmp_path):
    """A v1 DB without title/transcript_kind gains both; old rows read back null."""
    c = cfg(tmp_path)
    path = Path(c.registry_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
    con.executescript(
        "CREATE TABLE sessions("
        "machine_id TEXT NOT NULL, session_id TEXT NOT NULL,"
        "origin TEXT NOT NULL, source_agent TEXT NOT NULL, host TEXT,"
        "status TEXT NOT NULL DEFAULT 'ok', parser TEXT NOT NULL,"
        "parser_version TEXT NOT NULL, workspace_path TEXT, project_id TEXT,"
        "repo_root TEXT, git_remote TEXT, branch TEXT,"
        "session_start TEXT, session_end TEXT, transcript_path TEXT,"
        "archive_path TEXT, content_hash TEXT,"
        "cursor INTEGER NOT NULL DEFAULT 0, bytes INTEGER DEFAULT 0,"
        "event_count INTEGER DEFAULT 0, lines_skipped INTEGER DEFAULT 0,"
        "created_at TEXT NOT NULL, updated_at TEXT NOT NULL,"
        "PRIMARY KEY(machine_id, session_id));")
    con.execute(
        "INSERT INTO sessions(machine_id, session_id, origin, source_agent, parser,"
        "parser_version, created_at, updated_at) VALUES('mA','old','live','x',"
        "'copilot-events','1','2026-01-01T00:00:00+00:00','2026-01-01T00:00:00+00:00')")
    con.commit()
    con.close()

    reg = Registry(path)
    try:
        row = reg.get_session("mA", "old")
        assert row["title"] is None
        assert row["transcript_kind"] is None
        reg.upsert_session("mA", "old", {"title": "t"})
        assert reg.get_session("mA", "old")["title"] == "t"
    finally:
        reg.close()


def test_f7_title_upsert_semantics(tmp_path):
    """Absent/empty title preserves; non-empty replaces (S705)."""
    reg = open_registry(cfg(tmp_path))
    try:
        upsert(reg, "mA", "s1", title="first")
        upsert(reg, "mA", "s1")
        assert reg.get_session("mA", "s1")["title"] == "first"
        upsert(reg, "mA", "s1", title="")
        assert reg.get_session("mA", "s1")["title"] == "first"
        upsert(reg, "mA", "s1", title="second")
        assert reg.get_session("mA", "s1")["title"] == "second"
    finally:
        reg.close()


def test_f7_update_link_does_not_steal_session(tmp_path):
    """link_memory on an existing memory_id never rewrites its session_id (S710)."""
    reg = open_registry(cfg(tmp_path))
    try:
        upsert(reg, "mA", "s-origin")
        upsert(reg, "mA", "s-other")
        reg.link_memory("m1", "mA", "s-origin", event_range=(0, 1))
        reg.link_memory("m1", "mA", "s-other", event_range=(5, 9))
        row = reg.get_memory("m1")
        assert row["session_id"] == "s-origin"
        assert [row["event_range_start"], row["event_range_end"]] == [5, 9]
    finally:
        reg.close()


# ---------------------------------------------------------------- RF-9: tags_json


def test_registry_migrates_legacy_memories_to_add_tags_json(tmp_path):
    """T-PRV-TAG-01: legacy DB without memories.tags_json gains it on open."""
    c = cfg(tmp_path)
    path = Path(c.registry_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    legacy_ddl = DDL.replace("tags_json TEXT,", "")
    assert "tags_json" not in legacy_ddl
    con = sqlite3.connect(path)
    con.executescript(legacy_ddl)
    con.execute(
        "INSERT INTO sessions(machine_id, session_id, origin, source_agent, parser,"
        "parser_version, created_at, updated_at) VALUES('mA','old','live','x',"
        "'copilot-events','1','2026-01-01T00:00:00+00:00','2026-01-01T00:00:00+00:00')")
    con.execute(
        "INSERT INTO memories(memory_id, machine_id, session_id, created_at, updated_at)"
        "VALUES('old-1','mA','old','2026-01-01T00:00:00+00:00','2026-01-01T00:00:00+00:00')")
    con.commit()
    con.close()

    reg = Registry(path)
    with sqlite3.connect(path) as con2:
        cols = {r[1] for r in con2.execute("PRAGMA table_info(memories)")}
    assert "tags_json" in cols
    row = reg.get_memory("old-1")
    assert row is not None and row["tags"] == []
    rows = reg.memories_for_session("mA", "old")
    assert [r["memory_id"] for r in rows] == ["old-1"]
    assert rows[0]["tags"] == []
    reg.close()


def test_link_memory_persists_tags_and_none_preserves_previous_tags(tmp_path):
    """T-PRV-TAG-02: tags=None on re-link preserves prior tags; session never stolen."""
    reg = open_registry(cfg(tmp_path))
    try:
        upsert(reg, "mA", "s1")
        upsert(reg, "mA", "s-other")
        reg.link_memory("m1", "mA", "s1", event_range=(0, 1), tags=["upgrade"])
        assert reg.get_memory("m1")["tags"] == ["upgrade"]
        reg.link_memory("m1", "mA", "s-other", event_range=(2, 3))
        row = reg.get_memory("m1")
        assert row["tags"] == ["upgrade"]
        assert row["session_id"] == "s1"  # never rewritten by conflict update
        reg.link_memory("m1", "mA", "s-other", event_range=(2, 3), tags=["install"])
        assert reg.get_memory("m1")["tags"] == ["install"]
    finally:
        reg.close()


def test_update_memory_tags_and_readers_parse_tags(tmp_path):
    """T-PRV-TAG-03: update_memory_tags visible in all three readers."""
    reg = open_registry(cfg(tmp_path))
    try:
        upsert(reg, "mA", "s1")
        reg.link_memory("m1", "mA", "s1", event_range=(0, 1), tags=["a"])
        before = reg.get_memory("m1")["updated_at"]
        reg.update_memory_tags("m1", ["b", "c"])
        assert reg.get_memory("m1")["tags"] == ["b", "c"]
        assert reg.memories_for_session("mA", "s1")[0]["tags"] == ["b", "c"]
        assert reg.session_for_memory("m1")["tags"] == ["b", "c"]
        assert reg.get_memory("m1")["updated_at"] >= before
    finally:
        reg.close()


def test_f7_session_for_memory_new_fields(tmp_path):
    """session_for_memory carries source_agent/title/repo_root/branch (S708)."""
    reg = open_registry(cfg(tmp_path))
    try:
        upsert(reg, "mA", "s1", source_agent="vscode-copilot", title="the title",
               repo_root="C:\\repo", branch="main")
        reg.link_memory("m1", "mA", "s1", event_range=(0, 2))
        block = reg.session_for_memory("m1")
        assert block["source_agent"] == "vscode-copilot"
        assert block["title"] == "the title"
        assert block["repo_root"] == "C:\\repo"
        assert block["branch"] == "main"
    finally:
        reg.close()
