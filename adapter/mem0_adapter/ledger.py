"""User-scoped SQLite ledger for memory lifecycle and Dream state."""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCHEMA_VERSION = "2"

DDL = """
CREATE TABLE IF NOT EXISTS schema_meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS memory_state(
  user_id TEXT NOT NULL, memory_id TEXT NOT NULL,
  kind TEXT NOT NULL CHECK(kind IN ('atomic','dream')),
  owner_machine_id TEXT, origin_session_id TEXT, origin_session_start TEXT,
  archived INTEGER NOT NULL DEFAULT 0,
  dream_state TEXT NOT NULL DEFAULT 'active' CHECK(dream_state IN (
    'active','decayed','deduped','consolidated_source','superseded','archived',
    'quarantined','archived_derivable','source_deleted','rolled_back','deleted','purged')),
  epistemic_status TEXT CHECK(epistemic_status IS NULL OR epistemic_status IN (
    'transcript_verified','user_asserted','unverifiable','quarantined','corrected',
    'consolidated','inferred','verified_procedure')),
  confidence REAL, decay_factor REAL NOT NULL DEFAULT 1.0, derivability TEXT,
  first_seen_at TEXT, last_seen_at TEXT, encounter_count INTEGER NOT NULL DEFAULT 1,
  superseded_by TEXT, valid_until TEXT, scope_qualifier TEXT, conflict_group_id TEXT,
  categories_json TEXT, last_dreamed_hash TEXT, last_dream_run_id TEXT,
  updated_at TEXT NOT NULL, PRIMARY KEY(user_id, memory_id));
CREATE INDEX IF NOT EXISTS idx_state_updated ON memory_state(user_id, updated_at);
CREATE TABLE IF NOT EXISTS memory_encounters(
  id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT NOT NULL, memory_id TEXT NOT NULL,
  machine_id TEXT NOT NULL, session_id TEXT NOT NULL, seen_at TEXT NOT NULL,
  encounter_source TEXT NOT NULL CHECK(encounter_source IN (
    'capture_dedupe','recall_observed','recall_verified','recall_echo','dream_merge')),
  counted INTEGER NOT NULL CHECK(counted IN (0,1)), new_memory_id TEXT,
  event_range_start INTEGER, event_range_end INTEGER, run_id TEXT,
  created_at TEXT NOT NULL,
  UNIQUE(user_id, memory_id, machine_id, session_id, encounter_source));
CREATE INDEX IF NOT EXISTS idx_enc_memory ON memory_encounters(user_id, memory_id, seen_at);
CREATE INDEX IF NOT EXISTS idx_enc_seen ON memory_encounters(user_id, created_at);
CREATE TABLE IF NOT EXISTS memory_edges(
  user_id TEXT NOT NULL, src_memory_id TEXT NOT NULL,
  relation TEXT NOT NULL CHECK(relation IN (
    'supersedes','contradicts','possible_conflict','recurrence_of','same_topic',
    'corrects','depends_on')),
  dst_memory_id TEXT NOT NULL, scope_qualifier TEXT,
  weight REAL NOT NULL DEFAULT 1.0, run_id TEXT, created_at TEXT NOT NULL,
  PRIMARY KEY(user_id, src_memory_id, relation, dst_memory_id));
CREATE INDEX IF NOT EXISTS idx_edges_dst ON memory_edges(user_id, dst_memory_id);
CREATE TABLE IF NOT EXISTS dream_counters(
  user_id TEXT PRIMARY KEY, adds_since_last_run INTEGER NOT NULL DEFAULT 0,
  updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS dream_runs(
  run_id TEXT PRIMARY KEY, user_id TEXT NOT NULL,
  trigger TEXT NOT NULL CHECK(trigger IN ('cli','scheduled','idle')),
  mode TEXT NOT NULL CHECK(mode IN ('plan','apply','orient')),
  pipeline_version TEXT NOT NULL, prompt_version TEXT NOT NULL,
  fast_model TEXT, smart_model TEXT,
  status TEXT NOT NULL CHECK(status IN (
    'RUNNING','PLANNED','COMMITTING','COMPLETED','PARTIAL','FAILED','DEFERRED_BUSY',
    'DEFERRED_RESOURCE','CIRCUIT_BREAKER_TRIPPED','ROLLED_BACK','ROLLED_BACK_AFTER_CRASH')),
  data_dir TEXT NOT NULL, worker_pid INTEGER, started_at TEXT NOT NULL,
  heartbeat_at TEXT NOT NULL, completed_at TEXT, qdrant_snapshot_name TEXT,
  ledger_backup_path TEXT, scanned_count INTEGER NOT NULL DEFAULT 0,
  clusters_evaluated INTEGER NOT NULL DEFAULT 0, clusters_cached INTEGER NOT NULL DEFAULT 0,
  proposals_created INTEGER NOT NULL DEFAULT 0, proposals_applied INTEGER NOT NULL DEFAULT 0,
  proposals_rejected INTEGER NOT NULL DEFAULT 0, fast_input_tokens INTEGER NOT NULL DEFAULT 0,
  fast_output_tokens INTEGER NOT NULL DEFAULT 0, smart_input_tokens INTEGER NOT NULL DEFAULT 0,
  smart_output_tokens INTEGER NOT NULL DEFAULT 0, dream_to_atomic_ratio REAL,
  error_detail TEXT, summary_json TEXT);
CREATE INDEX IF NOT EXISTS idx_runs_user ON dream_runs(user_id, started_at);
CREATE TABLE IF NOT EXISTS dream_checkpoints(
  user_id TEXT PRIMARY KEY, pipeline_version TEXT NOT NULL, last_run_id TEXT,
  watermark_at TEXT, last_completed_at TEXT, total_runs INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS dream_cluster_cache(
  user_id TEXT NOT NULL, cluster_key TEXT NOT NULL,
  status TEXT NOT NULL CHECK(status IN ('CLEAN','PROCESSED')),
  member_count INTEGER NOT NULL, run_id TEXT NOT NULL, evaluated_at TEXT NOT NULL,
  PRIMARY KEY(user_id, cluster_key));
CREATE TABLE IF NOT EXISTS dream_cluster_memos(
  user_id TEXT NOT NULL,
  cluster_key TEXT NOT NULL,
  memo_index INTEGER NOT NULL,
  memo_id TEXT NOT NULL,
  run_id TEXT NOT NULL,
  kind TEXT NOT NULL,
  theme TEXT,
  statement TEXT NOT NULL,
  project_id TEXT,
  supporting_ids_json TEXT NOT NULL,
  confidence REAL NOT NULL,
  raw_json TEXT,
  created_at TEXT NOT NULL,
  PRIMARY KEY(user_id, cluster_key, memo_index)
);
CREATE INDEX IF NOT EXISTS idx_memos_run ON dream_cluster_memos(user_id, run_id);
CREATE TABLE IF NOT EXISTS dream_artifacts(
  user_id TEXT NOT NULL, memory_id TEXT NOT NULL,
  dream_run_id TEXT NOT NULL REFERENCES dream_runs(run_id), dream_proposal_id TEXT NOT NULL,
  dream_kind TEXT NOT NULL CHECK(dream_kind IN (
    'consolidation','synthesis','verified_procedure','correction')),
  dream_state TEXT NOT NULL DEFAULT 'active' CHECK(dream_state IN (
    'active','superseded','archived','rolled_back','deleted','source_deleted','purged')),
  epistemic_status TEXT NOT NULL CHECK(epistemic_status IN (
    'consolidated','inferred','verified_procedure','corrected')),
  categories_json TEXT NOT NULL, project_id TEXT, theme_key TEXT,
  confidence REAL NOT NULL, decay_factor REAL NOT NULL DEFAULT 1.0,
  source_memory_count INTEGER NOT NULL, source_session_count INTEGER NOT NULL,
  first_seen_at TEXT NOT NULL, last_seen_at TEXT NOT NULL,
  encounter_count INTEGER NOT NULL, how_verified_json TEXT, traps_json TEXT,
  stale INTEGER NOT NULL DEFAULT 0, text_hash TEXT NOT NULL, char_count INTEGER NOT NULL,
  dream_model TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
  PRIMARY KEY(user_id, memory_id));
CREATE INDEX IF NOT EXISTS idx_art_state ON dream_artifacts(user_id, dream_state);
CREATE TABLE IF NOT EXISTS dream_lineage(
  user_id TEXT NOT NULL, child_memory_id TEXT NOT NULL, parent_memory_id TEXT NOT NULL,
  parent_owner_machine_id TEXT NOT NULL, parent_session_id TEXT NOT NULL,
  parent_event_start INTEGER, parent_event_end INTEGER,
  relation TEXT NOT NULL CHECK(relation IN (
    'consolidated_from','synthesized_from','procedure_from','corrects')),
  run_id TEXT NOT NULL, created_at TEXT NOT NULL,
  PRIMARY KEY(user_id, child_memory_id, parent_memory_id),
  FOREIGN KEY(user_id, child_memory_id) REFERENCES dream_artifacts(user_id, memory_id)
    ON DELETE CASCADE);
CREATE INDEX IF NOT EXISTS idx_lineage_parent ON dream_lineage(user_id, parent_memory_id);
CREATE TABLE IF NOT EXISTS dream_proposals(
  proposal_id TEXT PRIMARY KEY, user_id TEXT NOT NULL,
  run_id TEXT NOT NULL REFERENCES dream_runs(run_id) ON DELETE CASCADE,
  stage TEXT NOT NULL, action_type TEXT NOT NULL,
  status TEXT NOT NULL CHECK(status IN (
    'PROPOSED','VALIDATED','REJECTED','APPLIED','ABORTED_CAS','ROLLED_BACK')),
  reject_rule INTEGER, reject_reason TEXT, cluster_key TEXT,
  source_memory_ids_json TEXT NOT NULL, target_memory_id TEXT,
  proposal_json TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS dream_journal(
  id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT NOT NULL,
  run_id TEXT NOT NULL REFERENCES dream_runs(run_id) ON DELETE CASCADE,
  seq INTEGER NOT NULL, proposal_id TEXT,
  op_type TEXT NOT NULL CHECK(op_type IN (
    'QDRANT_INSERT','QDRANT_PATCH','LEDGER_ONLY','INDEX_WRITE')),
  target_memory_id TEXT NOT NULL, expected_token_json TEXT, fields_json TEXT,
  insert_payload_json TEXT, ledger_before_json TEXT, ledger_after_json TEXT,
  status TEXT NOT NULL CHECK(status IN (
    'PREPARED','APPLIED','ABORTED_CAS','ROLLED_BACK','ROLLBACK_CONFLICT','SKIPPED')),
  applied_token_json TEXT, conflict_json TEXT, applied_at TEXT, rolled_back_at TEXT,
  UNIQUE(run_id, seq));
CREATE INDEX IF NOT EXISTS idx_journal_target ON dream_journal(user_id, target_memory_id);
CREATE TABLE IF NOT EXISTS dream_open_questions(
  question_id TEXT PRIMARY KEY, user_id TEXT NOT NULL, project_id TEXT,
  question_text TEXT NOT NULL, source_memory_ids_json TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'open', run_id TEXT NOT NULL, created_at TEXT NOT NULL,
  resolved_by_memory_id TEXT);
CREATE TABLE IF NOT EXISTS dream_topic_pages(
  user_id TEXT NOT NULL, slug TEXT NOT NULL, title TEXT NOT NULL, file_path TEXT NOT NULL,
  status TEXT NOT NULL CHECK(status IN ('active','redirected','archived')),
  redirect_to_slug TEXT, line_count INTEGER NOT NULL, byte_count INTEGER NOT NULL,
  source_memory_ids_json TEXT NOT NULL, content_hash TEXT NOT NULL,
  last_dream_run_id TEXT NOT NULL, updated_at TEXT NOT NULL,
  PRIMARY KEY(user_id, slug));
"""

STATE_COLUMNS = (
    "kind", "owner_machine_id", "origin_session_id", "origin_session_start", "archived",
    "dream_state", "epistemic_status", "confidence", "decay_factor", "derivability",
    "first_seen_at", "last_seen_at", "encounter_count", "superseded_by", "valid_until",
    "scope_qualifier", "conflict_group_id", "categories_json", "last_dreamed_hash",
    "last_dream_run_id",
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class Aggregate:
    encounter_count: int
    first_seen_at: str | None
    last_seen_at: str | None

    def payload_fields(self, reset_decay: bool = False) -> dict[str, Any]:
        fields: dict[str, Any] = {
            "first_seen_at": self.first_seen_at,
            "last_seen_at": self.last_seen_at,
            "encounter_count": self.encounter_count,
        }
        if reset_decay:
            fields["decay_factor"] = 1.0
        return fields


class Ledger:
    def __init__(self, path: Path, user_id: str):
        self.path = Path(path)
        self.user_id = user_id
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.con = sqlite3.connect(str(self.path), timeout=30)
        self.con.row_factory = None
        self.con.execute("PRAGMA journal_mode=WAL")
        self.con.execute("PRAGMA foreign_keys=ON")
        self.con.execute("PRAGMA busy_timeout=30000")
        self.con.executescript(DDL)
        self.con.execute(
            "INSERT INTO schema_meta(key,value) VALUES('schema_version',?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (SCHEMA_VERSION,),
        )
        self.con.commit()

    @property
    def conn(self) -> sqlite3.Connection:
        return self.con

    def close(self) -> None:
        self.con.close()

    def add_encounter(
        self, memory_id: str, machine_id: str, session_id: str, *,
        seen_at: str | None = None, source: str = "capture_dedupe",
        counted: bool | None = None, new_memory_id: str | None = None,
        event_range: tuple[int, int] | list[int] | None = None,
        run_id: str | None = None,
    ) -> None:
        seen_at = seen_at or _now_iso()
        if counted is None:
            counted = source != "recall_echo"
        start, end = (event_range or (None, None))
        self.con.execute(
            "INSERT OR IGNORE INTO memory_encounters(user_id,memory_id,machine_id,session_id,"
            "seen_at,encounter_source,counted,new_memory_id,event_range_start,event_range_end,"
            "run_id,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (self.user_id, memory_id, machine_id, session_id, seen_at, source,
             int(bool(counted)), new_memory_id, start, end, run_id, _now_iso()),
        )
        self.con.commit()

    def aggregate(
        self, memory_id: str, *, origin: dict[str, Any] | None = None,
        payload_first_seen_at: str | None = None,
    ) -> Aggregate:
        origin = origin or {}
        origin_start = origin.get("session_start")
        origin_pair = (origin.get("machine_id"), origin.get("session_id"))
        rows = self.con.execute(
            "SELECT machine_id,session_id,seen_at,counted FROM memory_encounters "
            "WHERE user_id=? AND memory_id=?",
            (self.user_id, memory_id),
        ).fetchall()
        counted = [row for row in rows if row[3]]
        pairs = {
            (row[0], row[1])
            for row in counted
            if (row[0], row[1]) != origin_pair
        }
        dates = [row[2] for row in counted if row[2]]
        first_candidates = [value for value in (origin_start, payload_first_seen_at, *dates) if value]
        last_candidates = [value for value in (origin_start, *dates) if value]
        return Aggregate(
            encounter_count=1 + len(pairs),
            first_seen_at=min(first_candidates) if first_candidates else None,
            last_seen_at=max(last_candidates) if last_candidates else None,
        )

    def upsert_state(self, memory_id: str, **fields: Any) -> None:
        current = self.get_state(memory_id) or {}
        values = {
            key: fields[key] if key in fields else current.get(key)
            for key in STATE_COLUMNS
        }
        values.setdefault("kind", "atomic")
        values["kind"] = values["kind"] or "atomic"
        values["archived"] = int(bool(values["archived"]))
        values["dream_state"] = values["dream_state"] or "active"
        values["decay_factor"] = 1.0 if values["decay_factor"] is None else values["decay_factor"]
        values["encounter_count"] = (
            1 if values["encounter_count"] is None else values["encounter_count"]
        )
        assignments = ",".join(f"{key}=excluded.{key}" for key in STATE_COLUMNS)
        self.con.execute(
            f"INSERT INTO memory_state(user_id,memory_id,{','.join(STATE_COLUMNS)},updated_at) "
            f"VALUES(?,?,{','.join('?' for _ in STATE_COLUMNS)},?) "
            f"ON CONFLICT(user_id,memory_id) DO UPDATE SET {assignments},updated_at=excluded.updated_at",
            (self.user_id, memory_id, *(values[key] for key in STATE_COLUMNS), _now_iso()),
        )
        self.con.commit()

    def get_state(self, memory_id: str) -> dict[str, Any] | None:
        cursor = self.con.execute(
            "SELECT * FROM memory_state WHERE user_id=? AND memory_id=?",
            (self.user_id, memory_id),
        )
        row = cursor.fetchone()
        if row is None:
            return None
        columns = [item[0] for item in cursor.description]
        return dict(zip(columns, row))

    def add_edge(
        self, src_memory_id: str, relation: str, dst_memory_id: str, *,
        scope_qualifier: str | None = None, weight: float = 1.0,
        run_id: str | None = None,
    ) -> None:
        self.con.execute(
            "INSERT OR IGNORE INTO memory_edges(user_id,src_memory_id,relation,dst_memory_id,"
            "scope_qualifier,weight,run_id,created_at) VALUES(?,?,?,?,?,?,?,?)",
            (self.user_id, src_memory_id, relation, dst_memory_id, scope_qualifier,
             weight, run_id, _now_iso()),
        )
        self.con.commit()

    def increment_adds(self, user_id: str | None = None, n: int = 1) -> None:
        user_id = user_id or self.user_id
        self.con.execute(
            "INSERT INTO dream_counters(user_id,adds_since_last_run,updated_at) VALUES(?,?,?) "
            "ON CONFLICT(user_id) DO UPDATE SET adds_since_last_run=dream_counters.adds_since_last_run+excluded.adds_since_last_run,updated_at=excluded.updated_at",
            (user_id, n, _now_iso()),
        )
        self.con.commit()

    def reset_adds(self, user_id: str | None = None) -> None:
        user_id = user_id or self.user_id
        self.con.execute(
            "UPDATE dream_counters SET adds_since_last_run=0,updated_at=? WHERE user_id=?",
            (_now_iso(), user_id),
        )
        self.con.commit()


    def get_artifact(self, user_id: str, memory_id: str) -> dict | None:
        cursor = self.con.execute(
            "SELECT * FROM dream_artifacts WHERE user_id=? AND memory_id=?",
            (user_id, memory_id),
        )
        row = cursor.fetchone()
        if row is None:
            return None
        return dict(zip([item[0] for item in cursor.description], row))

    def lineage_for(self, user_id: str, child_memory_id: str) -> list[dict]:
        cursor = self.con.execute(
            "SELECT * FROM dream_lineage WHERE user_id=? AND child_memory_id=?",
            (user_id, child_memory_id),
        )
        return [dict(zip([item[0] for item in cursor.description], row)) for row in cursor.fetchall()]

    def artifacts_citing(self, user_id: str, parent_memory_id: str) -> list[dict]:
        cursor = self.con.execute(
            "SELECT * FROM dream_lineage WHERE user_id=? AND parent_memory_id=?",
            (user_id, parent_memory_id),
        )
        return [dict(zip([item[0] for item in cursor.description], row)) for row in cursor.fetchall()]

    def mark_artifacts_stale(self, user_id: str, *, parent_id: str) -> None:
        self.con.execute(
            "UPDATE dream_artifacts SET stale=1 WHERE user_id=? AND memory_id IN "
            "(SELECT child_memory_id FROM dream_lineage WHERE user_id=? AND parent_memory_id=?) "
            "AND dream_state='active'",
            (user_id, user_id, parent_id),
        )
        self.con.commit()

    def set_artifact_state(self, user_id: str, memory_id: str, state: str) -> None:
        self.con.execute(
            "UPDATE dream_artifacts SET dream_state=?,updated_at=? WHERE user_id=? AND memory_id=?",
            (state, _now_iso(), user_id, memory_id),
        )
        self.con.commit()

    def encounters_for(self, user_id: str, memory_id: str) -> list[dict]:
        cursor = self.con.execute(
            "SELECT * FROM memory_encounters WHERE user_id=? AND memory_id=? ORDER BY seen_at",
            (user_id, memory_id),
        )
        return [dict(zip([item[0] for item in cursor.description], row)) for row in cursor.fetchall()]


def _read_only(path: Path) -> sqlite3.Connection | None:
    if not path.is_file():
        return None
    try:
        return sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    except sqlite3.Error:
        return None


def unexamined_sessions(cfg) -> set[str]:
    """Return provenance sessions whose memories still need Dream examination."""
    registry_path = Path(cfg.registry_path)
    registry = _read_only(registry_path)
    if registry is None:
        return set()
    ledger_path = Path(cfg.shared_dir) / "memory-ledger.db"
    ledger_con = _read_only(ledger_path)
    try:
        rows = registry.execute(
            "SELECT m.memory_id,m.session_id FROM memories m "
            "LEFT JOIN tombstones t ON t.memory_id=m.memory_id "
            "WHERE m.sync_state!='tombstoned' AND t.memory_id IS NULL"
        ).fetchall()
        states: dict[str, str | None] = {}
        if ledger_con is not None:
            states = {
                str(memory_id): epistemic_status
                for memory_id, epistemic_status in ledger_con.execute(
                    "SELECT memory_id,epistemic_status FROM memory_state WHERE user_id=?",
                    (cfg.user_id,),
                ).fetchall()
            }
        return {
            str(session_id)
            for memory_id, session_id in rows
            if str(memory_id) not in states or states[str(memory_id)] is None
        }
    except sqlite3.Error:
        return set()
    finally:
        registry.close()
        if ledger_con is not None:
            ledger_con.close()


def open_ledger(cfg) -> Ledger:
    return Ledger(Path(cfg.shared_dir) / "memory-ledger.db", cfg.user_id)


__all__ = [
    "Ledger", "Aggregate", "open_ledger", "unexamined_sessions", "DDL", "SCHEMA_VERSION",
]
