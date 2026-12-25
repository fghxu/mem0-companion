"""Provenance registry (DESIGN §11) — SQLite WAL, the authoritative provenance store.

The registry (not Mem0) is the source of truth for what was captured and where it came
from (ADR-002). Composite key `(machine_id, session_id)` per ADR-011 so an imported
company-PC session never collides with a local one.

`machines` DDL also lives in config.py (it must exist before the first config load);
`CREATE TABLE IF NOT EXISTS` everywhere keeps both idempotent (TC-PRV-01).
"""
from __future__ import annotations

import json
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

DDL = """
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
CREATE TABLE IF NOT EXISTS dup_marks(
  memory_id TEXT PRIMARY KEY, dup_of TEXT NOT NULL, similarity REAL, marked_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS tombstones(
  memory_id TEXT PRIMARY KEY, reason TEXT NOT NULL, replaced_by TEXT,
  provenance_json TEXT,
  deleted_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sync_log(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, kind TEXT NOT NULL, detail TEXT);
"""

SESSION_COLUMNS = (
    "origin", "source_agent", "host", "status", "parser", "parser_version",
    "workspace_path", "project_id", "repo_root", "git_remote", "branch",
    "session_start", "session_end", "transcript_path", "transcript_kind", "archive_path",
    "title",
    "content_hash",
)
CURSOR_COLUMNS = ("cursor", "bytes", "event_count", "lines_skipped")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Registry:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.con = sqlite3.connect(str(self.path), timeout=30)
        self.con.row_factory = sqlite3.Row
        self.con.execute("PRAGMA journal_mode=WAL")
        self.con.execute("PRAGMA foreign_keys=ON")
        self.con.execute("PRAGMA busy_timeout=30000")
        self.con.executescript(DDL)
        self._migrate()
        self.con.commit()

    def _migrate(self) -> None:
        """Add columns introduced after a registry was first created.

        ``CREATE TABLE IF NOT EXISTS`` is a no-op on an existing DB, so a database
        written before R-TRA-02 existed would otherwise lack ``transcript_kind`` and
        every upsert would fail.
        """
        self._ensure_column("sessions", "transcript_kind", "TEXT")
        self._ensure_column("sessions", "title", "TEXT")
        self._ensure_column("memories", "tags_json", "TEXT")
        self._ensure_column("memories", "capture_cursor_start", "INTEGER")
        self._ensure_column("memories", "capture_cursor_end", "INTEGER")
        self._ensure_column("memories", "capture_span_sha256", "TEXT")

    def _ensure_column(self, table: str, column: str, declaration: str) -> None:
        cols = {r[1] for r in self.con.execute(f"PRAGMA table_info({table})")}
        if column not in cols:
            self.con.execute(f"ALTER TABLE {table} ADD COLUMN {column} {declaration}")

    def close(self) -> None:
        try:
            self.con.close()
        except sqlite3.Error:
            pass

    # -- diagnostics ---------------------------------------------------------
    def log(self, kind: str, detail: str = "") -> None:
        self.con.execute(
            "INSERT INTO sync_log(ts, kind, detail) VALUES(?,?,?)", (_now_iso(), kind, detail)
        )
        self.con.commit()

    # -- sessions ------------------------------------------------------------
    def upsert_session(self, machine: str, session_id: str, meta: dict[str, Any]) -> dict:
        """Insert or update session meta. Cursor/byte counters are NOT touched here
        (TC-PRV-03): they only move via advance_cursor."""
        now = _now_iso()
        existing = self.get_session(machine, session_id)
        values = {c: meta.get(c, (existing or {}).get(c)) for c in SESSION_COLUMNS}
        # An absent or empty title preserves the existing one (S705); a non-empty
        # value replaces it.
        if meta.get("title"):
            values["title"] = meta["title"]
        else:
            values["title"] = (existing or {}).get("title")
        for key in ("origin", "source_agent", "parser", "parser_version"):
            if values.get(key) is None:
                raise ValueError(f"registry: session field {key!r} is required")
        if values.get("status") is None:
            values["status"] = "ok"
        if existing:
            sets = ", ".join(f"{c}=?" for c in SESSION_COLUMNS)
            self.con.execute(
                f"UPDATE sessions SET {sets}, updated_at=? WHERE machine_id=? AND session_id=?",
                (*[values[c] for c in SESSION_COLUMNS], now, machine, session_id),
            )
        else:
            cols = ["machine_id", "session_id", *SESSION_COLUMNS, "created_at", "updated_at"]
            self.con.execute(
                f"INSERT INTO sessions({', '.join(cols)}) "
                f"VALUES({', '.join('?' * len(cols))})",
                (machine, session_id, *[values[c] for c in SESSION_COLUMNS], now, now),
            )
        self.con.commit()
        return self.get_session(machine, session_id)

    def get_session(self, machine: str, session_id: str) -> dict | None:
        row = self.con.execute(
            "SELECT * FROM sessions WHERE machine_id=? AND session_id=?", (machine, session_id)
        ).fetchone()
        return dict(row) if row else None

    def list_sessions(self, machine: str | None = None, origin: str | None = None,
                      limit: int | None = None) -> list[dict]:
        sql = "SELECT * FROM sessions WHERE 1=1"
        args: list[Any] = []
        if machine:
            sql += " AND machine_id=?"
            args.append(machine)
        if origin:
            sql += " AND origin=?"
            args.append(origin)
        sql += " ORDER BY session_start"
        if limit:
            sql += " LIMIT ?"
            args.append(limit)
        return [dict(r) for r in self.con.execute(sql, args)]

    def advance_cursor(self, machine: str, session_id: str, *, cursor: int, bytes_read: int,
                       event_count: int = 0, lines_skipped: int = 0,
                       content_hash: str | None = None, status: str | None = None) -> None:
        self.con.execute(
            "UPDATE sessions SET cursor=?, bytes=?, event_count=?, lines_skipped=?, "
            "content_hash=COALESCE(?, content_hash), status=COALESCE(?, status), updated_at=? "
            "WHERE machine_id=? AND session_id=?",
            (cursor, bytes_read, event_count, lines_skipped, content_hash, status,
             _now_iso(), machine, session_id),
        )
        self.con.commit()

    def set_archive_path(self, machine: str, session_id: str, archive_path: str) -> None:
        self.con.execute(
            "UPDATE sessions SET archive_path=?, updated_at=? WHERE machine_id=? AND session_id=?",
            (archive_path, _now_iso(), machine, session_id),
        )
        self.con.commit()

    def set_status(self, machine: str, session_id: str, status: str) -> None:
        self.con.execute(
            "UPDATE sessions SET status=?, updated_at=? WHERE machine_id=? AND session_id=?",
            (status, _now_iso(), machine, session_id),
        )
        self.con.commit()

    # -- memories ------------------------------------------------------------
    def link_memory(self, memory_id: str, machine: str, session_id: str, *,
                    event_range: tuple[int, int] | list[int] | None = None,
                    text_hash: str | None = None, sync_state: str = "synced",
                    tags: list[str] | None = None,
                    capture_span: tuple[int, int, str | None] | None = None) -> None:
        start = event_range[0] if event_range else None
        end = event_range[1] if event_range and len(event_range) > 1 else None
        capture_start, capture_end, capture_sha = capture_span or (None, None, None)
        now = _now_iso()
        tags_json = json.dumps(tags) if tags is not None else None
        self.con.execute(
            # session_id is deliberately NOT in the DO UPDATE set: an UPDATE of a
            # memory born in an earlier session must not steal its provenance (S710).
            # tags_json=NULL preserves previously stored tags (RF-9).
            "INSERT INTO memories(memory_id, machine_id, session_id, event_range_start, "
            "event_range_end, text_hash, tags_json, sync_state, created_at, updated_at, "
            "capture_cursor_start, capture_cursor_end, capture_span_sha256) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(memory_id) DO UPDATE SET event_range_start=excluded.event_range_start, "
            "event_range_end=excluded.event_range_end, text_hash=excluded.text_hash, "
            "tags_json=COALESCE(excluded.tags_json, memories.tags_json), "
            "capture_cursor_start=COALESCE(memories.capture_cursor_start, excluded.capture_cursor_start), "
            "capture_cursor_end=COALESCE(memories.capture_cursor_end, excluded.capture_cursor_end), "
            "capture_span_sha256=COALESCE(memories.capture_span_sha256, excluded.capture_span_sha256), "
            "sync_state=excluded.sync_state, updated_at=excluded.updated_at",
            (memory_id, machine, session_id, start, end, text_hash, tags_json,
             sync_state, now, now, capture_start, capture_end, capture_sha),
        )
        self.con.commit()

    def update_memory_tags(self, memory_id: str, tags: list[str]) -> None:
        """Replace a memory's tags (RF-9). An empty list clears them."""
        self.con.execute(
            "UPDATE memories SET tags_json=?, updated_at=? WHERE memory_id=?",
            (json.dumps(tags or []), _now_iso(), memory_id),
        )
        self.con.commit()

    @staticmethod
    def _parse_tags(row: dict) -> dict:
        try:
            raw = row.get("tags_json")
            row["tags"] = json.loads(raw) if raw else []
        except (TypeError, ValueError):
            row["tags"] = []
        return row

    def union_event_range(self, memory_id: str, start: int | None, end: int | None) -> None:
        """Widen a survivor's event range to cover a merged-in record (DESIGN §13)."""
        if start is None and end is None:
            return
        self.con.execute(
            "UPDATE memories SET event_range_start=MIN(COALESCE(event_range_start,?), ?), "
            "event_range_end=MAX(COALESCE(event_range_end,?), ?), updated_at=? "
            "WHERE memory_id=?",
            (start, start, end, end, _now_iso(), memory_id),
        )
        self.con.commit()

    def get_memory(self, memory_id: str) -> dict | None:
        row = self.con.execute(
            "SELECT * FROM memories WHERE memory_id=? AND sync_state!='tombstoned'", (memory_id,)
        ).fetchone()
        return self._parse_tags(dict(row)) if row else None

    def memories_for_session(self, machine: str, session_id: str) -> list[dict]:
        rows = self.con.execute(
            "SELECT m.* FROM memories m LEFT JOIN tombstones t ON t.memory_id=m.memory_id "
            "WHERE m.machine_id=? AND m.session_id=? AND m.sync_state!='tombstoned' "
            "AND t.memory_id IS NULL ORDER BY m.event_range_start",
            (machine, session_id),
        ).fetchall()
        return [self._parse_tags(dict(r)) for r in rows]

    def session_for_memory(self, memory_id: str) -> dict | None:
        row = self.con.execute(
            "SELECT m.*, s.archive_path, s.session_start, s.session_end, s.origin, "
            "s.workspace_path, s.project_id, s.host, s.parser, s.parser_version, "
            "s.source_agent, s.title, s.repo_root, s.branch "
            "FROM memories m JOIN sessions s "
            "ON s.machine_id=m.machine_id AND s.session_id=m.session_id "
            "LEFT JOIN tombstones t ON t.memory_id=m.memory_id "
            "WHERE m.memory_id=? AND m.sync_state!='tombstoned' AND t.memory_id IS NULL",
            (memory_id,),
        ).fetchone()
        return self._parse_tags(dict(row)) if row else None

    def set_sync_state(self, memory_id: str, state: str) -> None:
        if state not in ("synced", "pending", "failed", "tombstoned"):
            raise ValueError(f"registry: invalid sync_state {state!r}")
        row = self.get_memory(memory_id)
        before = row["sync_state"] if row else None
        self.con.execute(
            "UPDATE memories SET sync_state=?, updated_at=? WHERE memory_id=?",
            (state, _now_iso(), memory_id),
        )
        self.con.commit()
        self.log("sync_state", f"{memory_id} {before} -> {state}")

    def pending_sync(self) -> list[dict]:
        rows = self.con.execute(
            "SELECT * FROM memories WHERE sync_state IN ('pending','failed') "
            "ORDER BY created_at"
        ).fetchall()
        return [dict(r) for r in rows]

    # -- dedupe marks / tombstones ------------------------------------------
    def mark_dup(self, memory_id: str, *, dup_of: str, similarity: float | None = None) -> None:
        self.con.execute(
            "INSERT OR REPLACE INTO dup_marks(memory_id, dup_of, similarity, marked_at) "
            "VALUES(?,?,?,?)",
            (memory_id, dup_of, similarity, _now_iso()),
        )
        self.con.commit()

    def is_dup_marked(self, memory_id: str) -> bool:
        return self.con.execute(
            "SELECT 1 FROM dup_marks WHERE memory_id=?", (memory_id,)
        ).fetchone() is not None

    def dup_marked_ids(self) -> set[str]:
        return {r[0] for r in self.con.execute("SELECT memory_id FROM dup_marks")}

    def tombstone(self, memory_id: str, *, reason: str, replaced_by: str | None = None,
                  provenance: dict | None = None) -> None:
        snapshot = json.dumps(provenance, sort_keys=True) if provenance else None
        self.con.execute(
            "INSERT OR REPLACE INTO tombstones(memory_id, reason, replaced_by, "
            "provenance_json, deleted_at) VALUES(?,?,?,?,?)",
            (memory_id, reason, replaced_by, snapshot, _now_iso()),
        )
        self.con.execute(
            "UPDATE memories SET sync_state='tombstoned', updated_at=? WHERE memory_id=?",
            (_now_iso(), memory_id),
        )
        self.con.commit()
        self.log("tombstone", f"{memory_id} reason={reason} replaced_by={replaced_by}")

    def get_tombstone(self, memory_id: str) -> dict | None:
        row = self.con.execute(
            "SELECT * FROM tombstones WHERE memory_id=?", (memory_id,)
        ).fetchone()
        return dict(row) if row else None

    # -- metrics (DESIGN §13 duplicate rate) ---------------------------------
    def record_dup_rate(self, added: int, marked_or_merged: int) -> None:
        rate = (marked_or_merged / added) if added else 0.0
        self.log("dup_rate", f"added={added} marked_or_merged={marked_or_merged} rate={rate:.4f}")

    def last_dup_rate(self) -> float | None:
        row = self.con.execute(
            "SELECT detail FROM sync_log WHERE kind='dup_rate' ORDER BY id DESC LIMIT 1"
        ).fetchone()
        if not row or "rate=" not in (row[0] or ""):
            return None
        try:
            return float(row[0].rsplit("rate=", 1)[1])
        except ValueError:
            return None


def open_registry(cfg, machine_id: str | None = None) -> Registry:
    """Open (and create-if-needed) the registry for this machine's data dir."""
    del machine_id  # machine is a row dimension, not a connection dimension
    return Registry(Path(cfg.registry_path))
