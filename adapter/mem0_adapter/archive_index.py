"""Archive full-text index (DESIGN §14) — ``<data>\\archive-index.db`` (FTS5).

Backs ``conversation_search``: a BM25 index over the user/assistant message text of every
captured session. The registry stays the provenance source of truth; this index is a
disposable accelerator rebuilt *incrementally* — capturing a new session upserts just that
session's row (TC-MCP-08), never a full rebuild.

The searchable columns are ``user_text``/``assistant_text``; every provenance dimension
(machine, project, origin, host, workspace, session_start, archive_path) is stored
UNINDEXED so a single query returns the full result record and supports scalar date
filters. Rows are keyed ``(machine, session_id)``; re-indexing a session replaces its row.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from mem0_adapter import platforms


def _log(msg: str) -> None:
    platforms.log_stderr(f"[mem0-adapter] archive-index: {msg}")


def index_path(cfg) -> Path:
    return Path(cfg.data_dir) / "archive-index.db"


_CONV_DDL = ("CREATE VIRTUAL TABLE IF NOT EXISTS conv USING fts5("
             "session_id UNINDEXED, machine UNINDEXED, origin UNINDEXED, "
             "host UNINDEXED, workspace UNINDEXED, project UNINDEXED, "
             "session_start UNINDEXED, archive_path UNINDEXED, "
             "user_text, assistant_text, title UNINDEXED, tokenize='unicode61')")


class ArchiveIndex:
    def __init__(self, path: Path, *, registry=None) -> None:
        """Open the index. ``registry`` (optional) enables auto-rebuild when the
        table schema is stale (F7: a pre-title index is dropped and rebuilt)."""
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.con = sqlite3.connect(str(self.path), timeout=30)
        self.con.row_factory = sqlite3.Row
        self.con.execute("PRAGMA journal_mode=WAL")
        self.con.execute("PRAGMA busy_timeout=30000")
        self.con.execute(_CONV_DDL)
        self.con.commit()
        self._ensure_schema(registry)

    def _ensure_schema(self, registry) -> None:
        """A pre-F7 conv table has no ``title`` column; FTS5 cannot ALTER it, so the
        table is dropped, recreated, and rebuilt from the registry (S706)."""
        row = self.con.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='conv'"
        ).fetchone()
        if row and "title" in (row["sql"] or ""):
            return
        try:
            self.con.execute("DROP TABLE IF EXISTS conv")
            self.con.execute(_CONV_DDL)
            self.con.commit()
        except sqlite3.Error as exc:
            _log(f"schema recreate failed: {exc}")
            return
        if registry is not None:
            try:
                n = rebuild_into(self, registry)
                _log(f"rebuilt archive index with title schema: {n} rows")
            except Exception as exc:
                _log(f"archive index rebuild failed: {exc}")

    def close(self) -> None:
        try:
            self.con.close()
        except sqlite3.Error:
            pass

    # -- write ---------------------------------------------------------------
    def upsert(self, *, session_id: str, machine: str, user_text: str, assistant_text: str,
               origin: str | None = None, host: str | None = None,
               workspace: str | None = None, project: str | None = None,
               session_start: str | None = None, archive_path: str | None = None,
               title: str | None = None) -> None:
        """Replace this session's row (incremental re-index)."""
        self.con.execute(
            "DELETE FROM conv WHERE machine=? AND session_id=?", (machine, session_id))
        self.con.execute(
            "INSERT INTO conv(session_id, machine, origin, host, workspace, project, "
            "session_start, archive_path, user_text, assistant_text, title) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (session_id, machine, origin, host, workspace, project, session_start,
             archive_path, user_text, assistant_text, title),
        )
        self.con.commit()

    def remove(self, *, session_id: str, machine: str) -> None:
        self.con.execute("DELETE FROM conv WHERE machine=? AND session_id=?", (machine, session_id))
        self.con.commit()

    def count(self) -> int:
        return self.con.execute("SELECT count(*) FROM conv").fetchone()[0]

    # -- read ----------------------------------------------------------------
    def search(self, query: str, *, machine: str | None = None, project: str | None = None,
               date_from: str | None = None, date_to: str | None = None,
               limit: int = 10) -> list[dict[str, Any]]:
        """BM25 search with optional scalar filters. Returns the DESIGN §14 record shape."""
        sql = ("SELECT session_id, machine, origin, host, workspace, project, session_start, "
               "archive_path, title, snippet(conv, 8, '[', ']', ' ~ ', 12) AS uex, "
               "snippet(conv, 9, '[', ']', ' ~ ', 12) AS aex "
               "FROM conv WHERE conv MATCH ?")
        args: list[Any] = [_fts_query(query)]
        if machine:
            sql += " AND machine=?"
            args.append(machine)
        if project:
            sql += " AND project=?"
            args.append(project)
        if date_from:
            sql += " AND session_start>=?"
            args.append(date_from)
        if date_to:
            sql += " AND session_start<=?"
            args.append(date_to)
        sql += " ORDER BY bm25(conv) LIMIT ?"
        args.append(max(1, int(limit)))
        rows = self.con.execute(sql, args).fetchall()
        out = []
        for r in rows:
            rec = dict(r)
            uex, aex = rec.pop("uex") or "", rec.pop("aex") or ""
            # snippet() marks the hit with '[' ']' in the column that matched; prefer it.
            rec["matched_excerpt"] = uex if "[" in uex else (aex if "[" in aex else (uex or aex))
            out.append(rec)
        return out


def _fts_query(query: str) -> str:
    """Make a user query safe for FTS5 MATCH: quote each bare term, OR them together.

    Prevents operator characters (``:``/``*``/quotes) in a natural-language query from
    raising a syntax error, and keeps ranking (bm25) meaningful.
    """
    terms = [t for t in query.replace('"', " ").split() if t]
    if not terms:
        return '""'
    return " OR ".join(f'"{t}"' for t in terms)


# ----------------------------------------------------------------- text extraction


def session_text(parsed) -> tuple[str, str]:
    """Join user and assistant message text from a ParsedSession's records."""
    user: list[str] = []
    assistant: list[str] = []
    for rec in parsed.records:
        d = rec.data or {}
        text = (d.get("content") or "").strip()
        if not text:
            continue
        if rec.kind == "user":
            user.append(text)
        elif rec.kind == "assistant":
            assistant.append(text)
    return "\n".join(user), "\n".join(assistant)


# ----------------------------------------------------------------- capture hook (4b)


def index_archive(cfg, session_id: str, machine: str, archive_dir: Path,
                  row: dict[str, Any], *, index: "ArchiveIndex | None" = None,
                  parsed=None) -> bool:
    """(Re-)index one archived session from its archive (the source of truth).

    Called from capture step 4b after the archive append. Returns True on success.
    ``index`` lets the auto-rebuild path reuse an already-open handle.
    ``parsed`` lets a caller that already parsed the archive (the stop-time sync)
    hand the result over instead of paying for a second full parse.
    """
    from mem0_adapter.parsers import get_parser

    try:
        if parsed is None:
            parser = get_parser(row.get("parser") or "copilot-events")
            parsed = parser.parse(Path(archive_dir), 0)
        user_text, assistant_text = session_text(parsed)
        if not user_text and not assistant_text:
            return False
        own = index is None
        idx = index or ArchiveIndex(index_path(cfg))
        try:
            idx.upsert(
                session_id=session_id,
                machine=machine,
                user_text=user_text,
                assistant_text=assistant_text,
                origin=row.get("origin"),
                host=row.get("host") or parsed.host,
                workspace=row.get("workspace_path") or parsed.workspace_path,
                project=row.get("project_id"),
                session_start=row.get("session_start") or parsed.session_start,
                archive_path=str(archive_dir),
                title=row.get("title"),
            )
        finally:
            if own:
                idx.close()
        return True
    except Exception as exc:  # index is disposable; never fail a capture for it
        _log(f"index failed for {session_id}: {exc}")
        return False


def rebuild(cfg, registry) -> int:
    """Full rebuild from the registry (fallback / install). Returns rows indexed."""
    n = 0
    for row in registry.list_sessions():
        ap = row.get("archive_path")
        if not ap:
            continue
        if index_archive(cfg, row["session_id"], row["machine_id"], Path(ap), row):
            n += 1
    return n


def rebuild_into(index: ArchiveIndex, registry) -> int:
    """Full rebuild into an already-open index (used by the auto-migration path)."""
    n = 0
    for row in registry.list_sessions():
        ap = row.get("archive_path")
        if not ap:
            continue
        if index_archive(None, row["session_id"], row["machine_id"], Path(ap), row,
                         index=index):
            n += 1
    return n
