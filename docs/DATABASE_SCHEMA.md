# Database Schema

This document lists the SQLite databases, FTS5 index, filesystem layouts, and Qdrant payload fields used by the implementation. Source of truth: DDL strings and query code in `adapter/core/memory_core.py`, `adapter/mem0_adapter/provenance.py`, `adapter/mem0_adapter/ledger.py`, `adapter/mem0_adapter/archive_index.py`, `adapter/mem0_adapter/archive.py`, `adapter/mem0_adapter/mcp_audit.py`, and `adapter/mem0_adapter/dream/`.

## Table of contents

- [Data directory map](#data-directory-map)
- [Evidence database `evidence.sqlite3`](#evidence-database-evidencesqlite3)
- [Provenance registry `provenance.db`](#provenance-registry-provenancedb)
- [Dream ledger `shared/memory-ledger.db`](#dream-ledger-sharedmemory-ledgerdb)
- [Archive FTS index `archive-index.db`](#archive-fts-index-archive-indexdb)
- [Archive and filesystem layouts](#archive-and-filesystem-layouts)
- [MCP audit log schema](#mcp-audit-log-schema)
- [Qdrant payload fields](#qdrant-payload-fields)
- [Migrations and compatibility](#migrations-and-compatibility)
- [Integrity and retention notes](#integrity-and-retention-notes)

## Data directory map

Primary per-harness data directories default to `%USERPROFILE%\.mem0\vscode-copilot-plugin`, `claude-code-plugin`, and `codex-plugin`. `shared_dir` defaults to the sibling `shared` directory. Paths are shown as Windows examples; platform helpers use host-appropriate joiners where implemented.

```text
<data_dir>/
  config.json
  install-state.json
  evidence.sqlite3
  provenance.db
  archive-index.db
  history.db (if stack_config synthesizes config; owned by Mem0)
  bridge.lock
  bridge.spawn
  flush-worker.log
  plugin-errors.log (actual writer location; status.py checks logs/plugin-errors.log)
  logs/
    hooks.jsonl
    bridge.log
    mcp/ (fallback if mcp_log_dir is unavailable)
  pending/
    <digest>.json | <digest>.running
  archive/
    <machine_id>/<session_id>/
      meta.json
      events.jsonl or messages.jsonl
      events.jsonl.gz or messages.jsonl.gz (when compressed)
      checkpoints/cp-<n>.json
  renders/
    <session_id>.md
  reports/
    <timestamp>-<group>.json (run_conformance)
<shared_dir>/
  memory-ledger.db
  locks/
    qdrant-write.lock
    dream.lock
    alias-insert.lock
    alias-swap.barrier
  dream/
    dream-index.<safe_user_id>.json
    logs/dream.jsonl(.1..4)
    backups/memory-ledger-<run_id>.db
    tmp/<run_id>/
    cold-archive/YYYY-MM.jsonl.gz
    task.xml (Windows scheduler)
    wiki/<safe_user_id>/*.md (when enabled)
```

The MCP audit directory is separate (`mcp_log_dir`, default `C:\temp\logs\mem0`) and contains `mcp-YYYY-MM-DD.jsonl`.

## Evidence database `evidence.sqlite3`

Opened by `memory_core.EvidenceStore` with WAL mode and 10 s busy timeout. An unreadable database is moved aside as `.corrupt-<epoch>` (with `-wal`/`-shm`) and recreated. Tables:

### `events`

| Column | Type / constraint | Meaning |
|---|---|---|
| `id` | INTEGER PRIMARY KEY AUTOINCREMENT | Event sequence id. |
| `repo_id` | TEXT NOT NULL | Repo identity used for session scoping. |
| `app_id` | TEXT NOT NULL | Legacy project/app namespace. |
| `session_id` | TEXT NOT NULL | Host session id. |
| `created_at` | TEXT NOT NULL | UTC timestamp. |
| `kind` | TEXT NOT NULL | `session_start`, `user_prompt`, `assistant_stop`, `tool_result`, `tool_failure`, `subagent_stop`, etc. |
| `payload_json` | TEXT NOT NULL | Event payload. |
| `flush_id` | TEXT | Packet id tagging selected events for a flush; NULL means available. |

Index: `events_session_idx(repo_id, session_id, flush_id, id)`.

### `session_scopes`

`session_id TEXT PRIMARY KEY, repo_id TEXT NOT NULL, app_id TEXT NOT NULL, root TEXT NOT NULL, branch TEXT NOT NULL, head_sha TEXT NOT NULL, created_at TEXT NOT NULL, directory TEXT NOT NULL DEFAULT ''`.

### `flushes`

`packet_id TEXT PRIMARY KEY, repo_id TEXT NOT NULL, app_id TEXT NOT NULL, session_id TEXT NOT NULL, reason TEXT NOT NULL, event_start INTEGER NOT NULL, event_end INTEGER NOT NULL, status TEXT NOT NULL, episode_event_id TEXT, semantic_event_id TEXT, error TEXT, attempts INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL, updated_at TEXT NOT NULL`.

Statuses used in code include `prepared`, `semantic-succeeded`, `nothing-to-flush`, `error`, `gave-up`; `attempts` is compared with `MAX_FLUSH_ATTEMPTS=5`.

### `retrievals`

`session_id TEXT NOT NULL, repo_id TEXT NOT NULL, memory_id TEXT NOT NULL, injected_at TEXT NOT NULL, rank INTEGER, score REAL, memory_text TEXT, context_chars INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(session_id, repo_id, memory_id)`.

Used for recall seen-filtering, injected-memory evidence, and Dream recall verification. Orientation records use IDs `orientation:<sha1[:8]>`.

### `operations`

`id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT NOT NULL, repo_id TEXT NOT NULL, session_id TEXT NOT NULL, operation TEXT NOT NULL, duration_ms REAL NOT NULL, success INTEGER NOT NULL, item_count INTEGER NOT NULL DEFAULT 0, request_chars INTEGER NOT NULL DEFAULT 0, response_chars INTEGER NOT NULL DEFAULT 0, error TEXT`.

### `sidekick_runs`

`repo_id TEXT NOT NULL, session_id TEXT NOT NULL, agent_id TEXT NOT NULL, agent_type TEXT NOT NULL, started_at TEXT NOT NULL, stopped_at TEXT, transcript_path TEXT, context_chars INTEGER NOT NULL DEFAULT 0, final_message TEXT, PRIMARY KEY(repo_id, session_id, agent_id)`. Index: `sidekick_runs_repo_idx(repo_id, started_at)`.

### `settings`

`key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT NOT NULL`. Used for per-session flags and counters, including `mem0.post_compact:<session_id>` and `mem0.auto_recall:<session_id>`.

## Provenance registry `provenance.db`

Opened by `provenance.Registry` with WAL, `foreign_keys=ON`, and 30 s busy timeout. The `machines` table is also created by `config._machine_id()` before the registry opens.

### `machines`

`id TEXT PRIMARY KEY, label TEXT, first_seen TEXT NOT NULL`.

### `sessions`

| Column | Type / constraint | Meaning |
|---|---|---|
| `machine_id` | TEXT NOT NULL | Composite key part. |
| `session_id` | TEXT NOT NULL | Composite key part. |
| `origin` | TEXT NOT NULL CHECK IN (`live`,`backfill`) | Session origin. |
| `source_agent` | TEXT NOT NULL | Harness/source identity. |
| `host` | TEXT | Reopen host (`vscode`, `claude-code`, `codex`, ...). |
| `status` | TEXT NOT NULL DEFAULT `ok` | `ok`, `suspect`, `missing-transcript`, etc. |
| `parser` | TEXT NOT NULL | Parser id (`copilot-events`, `local-chatsessions`, `claude-code-jsonl`, `codex-jsonl`, `manual`). |
| `parser_version` | TEXT NOT NULL | Parser version. |
| `workspace_path`, `project_id`, `repo_root`, `git_remote`, `branch` | TEXT | Repo provenance. |
| `session_start`, `session_end` | TEXT | Session timestamps. |
| `transcript_path`, `transcript_kind`, `archive_path` | TEXT | Live/archive locations. |
| `title` | TEXT | Derived first user message / install fallback. |
| `content_hash` | TEXT | Archived fragment/content hash. |
| `cursor`, `bytes`, `event_count`, `lines_skipped` | INTEGER | Extraction progress counters (cursor only changes via `advance_cursor`). |
| `created_at`, `updated_at` | TEXT NOT NULL | UTC timestamps. |

Primary key: `(machine_id, session_id)`.

### `memories`

| Column | Type / constraint | Meaning |
|---|---|---|
| `memory_id` | TEXT PRIMARY KEY | Mem0/Qdrant memory id. |
| `machine_id`, `session_id` | TEXT NOT NULL | Foreign key to `sessions(machine_id, session_id)`. |
| `event_range_start`, `event_range_end` | INTEGER | Source event/message range. |
| `text_hash` | TEXT | Provider-returned or computed hash. |
| `tags_json` | TEXT | JSON list of normalized tags. |
| `sync_state` | TEXT NOT NULL DEFAULT `synced` | `synced`, `pending`, `failed`, `tombstoned`. |
| `capture_cursor_start`, `capture_cursor_end` | INTEGER | Added by migration; captured byte span. |
| `capture_span_sha256` | TEXT | Added by migration; hash of captured span. |
| `created_at`, `updated_at` | TEXT NOT NULL | UTC timestamps. |

`link_memory()` uses `ON CONFLICT(memory_id)` and deliberately does not update `session_id`; tags/search spans preserve prior non-null values.

### `dup_marks`

`memory_id TEXT PRIMARY KEY, dup_of TEXT NOT NULL, similarity REAL, marked_at TEXT NOT NULL`.

### `tombstones`

`memory_id TEXT PRIMARY KEY, reason TEXT NOT NULL, replaced_by TEXT, provenance_json TEXT, deleted_at TEXT NOT NULL`.

### `sync_log`

`id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, kind TEXT NOT NULL, detail TEXT`. Kinds include `sync_state`, `tombstone`, `dup_rate`, provider error reason codes.

Migrations add `sessions.transcript_kind`, `sessions.title`, `memories.tags_json`, and the three capture columns if missing. A full export of archive/index is not stored here; the archive remains the transcript source of truth.

## Dream ledger `shared/memory-ledger.db`

Opened by `ledger.Ledger` for a configured user id; WAL mode. Schema version constant `SCHEMA_VERSION = "2"`. All tables are keyed/filtered by `user_id`.

### `schema_meta`

`key TEXT PRIMARY KEY, value TEXT NOT NULL`.

### `memory_state`

Primary key `(user_id, memory_id)`. Columns:

`user_id, memory_id, kind CHECK(kind IN ('atomic','dream')), owner_machine_id, origin_session_id, origin_session_start, archived INTEGER NOT NULL DEFAULT 0, dream_state NOT NULL DEFAULT 'active' CHECK(dream_state IN ('active','decayed','deduped','consolidated_source','superseded','archived','quarantined','archived_derivable','source_deleted','rolled_back','deleted','purged')), epistemic_status CHECK(epistemic_status IS NULL OR epistemic_status IN ('transcript_verified','user_asserted','unverifiable','quarantined','corrected','consolidated','inferred','verified_procedure')), confidence REAL, decay_factor REAL NOT NULL DEFAULT 1.0, derivability TEXT, first_seen_at, last_seen_at, encounter_count INTEGER NOT NULL DEFAULT 1, superseded_by, valid_until, scope_qualifier, conflict_group_id, categories_json, last_dreamed_hash, last_dream_run_id, updated_at NOT NULL`.

Index: `idx_state_updated(user_id, updated_at)`.

After an applied Dream patch, `last_dreamed_hash` equals the target payload hash at preparation time and `last_dream_run_id` equals the Dream run ID. Merged patches preserve these values when their fields do not include a hash. Verification uses the payload hash and provenance timestamps; `memory_state.updated_at` alone does not make a memory eligible again.

### `memory_encounters`

`id INTEGER PRIMARY KEY AUTOINCREMENT, user_id, memory_id, machine_id, session_id, seen_at, encounter_source CHECK(encounter_source IN ('capture_dedupe','recall_observed','recall_verified','recall_echo','dream_merge')), counted INTEGER CHECK(counted IN (0,1)), new_memory_id, event_range_start, event_range_end, run_id, created_at, UNIQUE(user_id, memory_id, machine_id, session_id, encounter_source)`. Indexes: `idx_enc_memory(user_id, memory_id, seen_at)`, `idx_enc_seen(user_id, created_at)`.

### `memory_edges`

`user_id, src_memory_id, relation CHECK(relation IN ('supersedes','contradicts','possible_conflict','recurrence_of','same_topic','corrects','depends_on')), dst_memory_id, scope_qualifier, weight REAL NOT NULL DEFAULT 1.0, run_id, created_at, PRIMARY KEY(user_id, src_memory_id, relation, dst_memory_id)`. Index: `idx_edges_dst(user_id, dst_memory_id)`.

### `dream_counters`

`user_id TEXT PRIMARY KEY, adds_since_last_run INTEGER NOT NULL DEFAULT 0, updated_at NOT NULL`.

### `dream_runs`

`run_id TEXT PRIMARY KEY, user_id, trigger CHECK(trigger IN ('cli','scheduled','idle')), mode CHECK(mode IN ('plan','apply','orient')), pipeline_version, prompt_version, fast_model, smart_model, status CHECK(status IN ('RUNNING','PLANNED','COMMITTING','COMPLETED','PARTIAL','FAILED','DEFERRED_BUSY','DEFERRED_RESOURCE','CIRCUIT_BREAKER_TRIPPED','ROLLED_BACK','ROLLED_BACK_AFTER_CRASH')), data_dir, worker_pid, started_at, heartbeat_at, completed_at, qdrant_snapshot_name, ledger_backup_path, scanned_count, clusters_evaluated, clusters_cached, proposals_created, proposals_applied, proposals_rejected, fast_input_tokens, fast_output_tokens, smart_input_tokens, smart_output_tokens, dream_to_atomic_ratio, error_detail, summary_json`. Index: `idx_runs_user(user_id, started_at)`.

At run completion, `fast_input_tokens`, `fast_output_tokens`, `smart_input_tokens`, and `smart_output_tokens` come from telemetry tier counters; `fast_model` and `smart_model` come from effective configuration; and `clusters_cached` comes from `snapshot.cached_cluster_count`.

### `dream_checkpoints`

`user_id TEXT PRIMARY KEY, pipeline_version, last_run_id, watermark_at, last_completed_at, total_runs INTEGER NOT NULL DEFAULT 0`.

### `dream_cluster_cache`

`user_id, cluster_key, status CHECK(status IN ('CLEAN','PROCESSED')), member_count, run_id, evaluated_at, PRIMARY KEY(user_id, cluster_key)`.

Both `CLEAN` and `PROCESSED` statuses cause an exact cluster-key match to be skipped before cluster selection. Cache keys include cache-key version 3, pipeline version 3.2.0, prompt version 2, effective model names, instructions hash, thresholds, and sorted member descriptors containing only `memory_id`, `hash`, `dream_state`, `project_id`, `origin`, `verbatim`, and `session_id`; categories remain excluded because they only affect membership (captured by member IDs in the key) and are not read by cluster prompts. Complete clusters may receive cache rows on `PARTIAL` apply runs; incomplete clusters and clusters whose submitted cluster-scoped proposal did not apply are not written. A readback mismatch blocks every complete cluster that submitted an operation to the mismatched target, even when the target is shared with another cluster or a global operation; global-stage failures without a mismatch and unmapped non-mismatch failures do not block complete clusters. Plan mode, `no_llm`, and orient-only runs do not write cache rows.

### `dream_cluster_memos`

`user_id, cluster_key, memo_index, memo_id, run_id, kind, theme, statement, project_id, supporting_ids_json, confidence, raw_json, created_at`, with primary key `(user_id, cluster_key, memo_index)`. Index: `idx_memos_run(user_id, run_id)`.

Only `COMPLETED` apply runs with LLM enabled persist fresh Stage 4 `MEMO` proposals. `PARTIAL`, deferred, failed, plan, `no_llm`, and orient-only runs do not write this table. A completed run replaces the memo set for each cluster key it evaluated: prior rows for those keys are deleted first, including when the new run produced zero memos. Rows are grouped by non-empty cluster key, indexed in proposal order, and assigned deterministic memo IDs. Malformed or legacy proposals without a cluster key or text are skipped.

For selected clusters, the collector loads rows in `memo_index` order into `snapshot.memo_cache` with `fresh=False` and `cached=True` only from `COMPLETED` source runs for the same user and run; if multiple completed runs have rows for the same key, only the latest completed run's rows are loaded, ordered by `COALESCE(completed_at, started_at) DESC`, `started_at DESC`, `run_id DESC`, then `memo_index`. Partial-run rows are never reused as cached inputs. Cached memos are reused by Stage 4 without an LLM call or duplicate `MEMO` proposals. Stages 5 and 6 process only fresh memos; cached memos may remain available for Stage 7B orientation. Rollback and cascade rollback delete memo rows belonging to the rolled-back run and do not restore a previous memo set.

### `dream_artifacts`

`user_id, memory_id, dream_run_id REFERENCES dream_runs(run_id), dream_proposal_id, dream_kind CHECK(dream_kind IN ('consolidation','synthesis','verified_procedure','correction')), dream_state CHECK(dream_state IN ('active','superseded','archived','rolled_back','deleted','source_deleted','purged')), epistemic_status CHECK(epistemic_status IN ('consolidated','inferred','verified_procedure','corrected')), categories_json, project_id, theme_key, confidence, decay_factor, source_memory_count, source_session_count, first_seen_at, last_seen_at, encounter_count, how_verified_json, traps_json, stale INTEGER NOT NULL DEFAULT 0, text_hash, char_count, dream_model, created_at, updated_at, PRIMARY KEY(user_id, memory_id)`. Index: `idx_art_state(user_id, dream_state)`.

### `dream_lineage`

`user_id, child_memory_id, parent_memory_id, parent_owner_machine_id, parent_session_id, parent_event_start, parent_event_end, relation CHECK(relation IN ('consolidated_from','synthesized_from','procedure_from','corrects')), run_id, created_at, PRIMARY KEY(user_id, child_memory_id, parent_memory_id)`, with FK child → `dream_artifacts(user_id,memory_id) ON DELETE CASCADE`. Index: `idx_lineage_parent(user_id, parent_memory_id)`.

### `dream_proposals`

`proposal_id TEXT PRIMARY KEY, user_id, run_id REFERENCES dream_runs ON DELETE CASCADE, stage, action_type, status CHECK(status IN ('PROPOSED','VALIDATED','REJECTED','APPLIED','ABORTED_CAS','ROLLED_BACK')), reject_rule, reject_reason, cluster_key, source_memory_ids_json, target_memory_id, proposal_json, created_at`.

### `dream_journal`

`id INTEGER PRIMARY KEY AUTOINCREMENT, user_id, run_id REFERENCES dream_runs ON DELETE CASCADE, seq, proposal_id, op_type CHECK(op_type IN ('QDRANT_INSERT','QDRANT_PATCH','LEDGER_ONLY','INDEX_WRITE')), target_memory_id, expected_token_json, fields_json, insert_payload_json, ledger_before_json, ledger_after_json, status CHECK(status IN ('PREPARED','APPLIED','ABORTED_CAS','ROLLED_BACK','ROLLBACK_CONFLICT','SKIPPED')), applied_token_json, conflict_json, applied_at, rolled_back_at, UNIQUE(run_id, seq)`. Index: `idx_journal_target(user_id, target_memory_id)`.

### `dream_open_questions`

`question_id TEXT PRIMARY KEY, user_id, project_id, question_text, source_memory_ids_json, status DEFAULT 'open', run_id, created_at, resolved_by_memory_id`.

### `dream_topic_pages`

`user_id, slug, title, file_path, status CHECK(status IN ('active','redirected','archived')), redirect_to_slug, line_count, byte_count, source_memory_ids_json, content_hash, last_dream_run_id, updated_at, PRIMARY KEY(user_id, slug)`.

## Archive FTS index `archive-index.db`

Opened with WAL and 30 s busy timeout. Table:

```sql
CREATE VIRTUAL TABLE IF NOT EXISTS conv USING fts5(
  session_id UNINDEXED, machine UNINDEXED, origin UNINDEXED, host UNINDEXED,
  workspace UNINDEXED, project UNINDEXED, session_start UNINDEXED,
  archive_path UNINDEXED, user_text, assistant_text, title UNINDEXED,
  tokenize='unicode61'
);
```

- Rows are keyed logically by `(machine, session_id)`; upsert deletes then inserts one row.
- Search uses `MATCH` over quoted OR terms (`_fts_query`) ordered by `bm25(conv)` and applies scalar `machine`, `project`, `date_from`/`date_to` filters.
- `snippet(conv, 8/9, ...)` produces matched excerpts from user/assistant text.
- A pre-title schema is dropped and recreated by `ArchiveIndex._ensure_schema()` and rebuilt from the registry when a registry is supplied.
- `archive_sync_index_max_bytes` skips indexing for archives larger than the cap; the index is a disposable accelerator.

## Archive and filesystem layouts

### Archive session directory

`ArchiveStore(cfg, machine_id).root = <data_dir>/archive/<machine_id>`; `session_dir = root/<session_id>`.

- `events.jsonl`: byte-identical appended copy of the live transcript from the archive cursor.
- `messages.jsonl`: message-only normalized-v1 archive for Codex notify without transcript bytes.
- `meta.json`: `session_id`, `machine`, `origin`, `parser`, `parser_version`, `format` (message-only), `provenance_quality`, `workspace_path`, `project_id`, `session_start`, `content_hash` (SHA-256), `cursor`, `bytes`, `finalized`, `gz`, `updated_at`, and extra caller metadata.
- `checkpoints/cp-<n>.json`: copied host compaction checkpoints.
- `events.jsonl.gz` or `messages.jsonl.gz`: optional compression only when `ArchiveStore.finalize()` is invoked with `archive.compress=true`.

### Render output

`<data_dir>/renders/<session_id>.md` generated by `viewer.render_archive()`. The renderer reads archived events/messages and never fabricates an archive path.

### Handoffs

`<data_dir>/pending/<sha256(cwd\0session_id\0reason)[:24]>.json` (queued) or `.running` (worker active). Atomic creation via `O_CREAT|O_EXCL`; stale `.running` older than `STALE_RUNNING_SECONDS` (from vendored core) can be recovered to `.json`.

### Locks

`<shared_dir>/locks/qdrant-write.lock`, `dream.lock`, `alias-insert.lock`, and temporary `alias-swap.barrier` files. `FileLock` writes a single null byte into an empty lock file for OS locking; file locking uses `msvcrt.locking` on Windows and `fcntl.flock` on POSIX, with an in-process RLock. The separate `<data_dir>/bridge.lock` stores the bridge PID as text and uses file mtime as heartbeat.

## MCP audit log schema

`mcp_audit.configure()` writes one JSON object per line to `<mcp_log_dir>/mcp-YYYY-MM-DD.jsonl`; `initialize` is logged once per server process. `ping` and `tools/list` are not logged. Fields include: `ts` (local ISO with offset), `epoch_ms`, `kind` (`initialize` or `tool`), `server`, `tool`, `conn`, `pid`, `cwd`, `status`, optional `rpc_id`, `duration_ms`, `client`, `args` (allowlisted/redacted/bounded summaries), `result` (counts/ids only), `error` (redacted/bounded), and `truncated`/size metadata as implemented. `mcp_log_include_args=false` suppresses argument summaries; `mcp_log_retention_days` prunes only files named `mcp-YYYY-MM-DD.jsonl`.

## Qdrant payload fields

Qdrant is accessed through the Mem0 stack and through the adapter's direct REST adapter (`qdrant_rest.QdrantRest`). The collection name/host/port come from stack topology.

### Core point fields

Mem0 supplies point ids, vectors, `data`/memory text, `hash`, `created_at`, `updated_at`, `user_id`, and in some versions `metadata`; the adapter's readers accept both flat payload fields and wrapped `metadata` where noted in code.

### Adapter-added atomic document metadata

Written by `capture.build_metadata()` / `memory_add` and relevant to recall/filters:

- Identity/provenance: `source_agent`, `host`, `session_id`, `workspace_path`, `project_id`, `repo_root`, `git_remote`, `branch`, `git_sha` (capture), `origin`, `machine`, `capture_version`, `parser_version`, `provenance_quality`.
- Time/lifecycle: `session_start`, `first_seen_at`, `last_seen_at`, `encounter_count`, `archived`, `dream_state`, `decay_factor`, `epistemic_status`, `scope_qualifier`, `confidence`, `superseded_by`, `archived_at`, `rev`.
- Search/behavior: `event_range` (`[start,end]`), `dirs` (list of relative directory prefixes), `tags` (normalized list), `categories` (list), `category` (some legacy/primary field), `verbatim`, `memory_source` (`memory_add`), `derivability`, `valid_until`, `conflict_group_id`, `last_dream_run_id`, `last_dreamed_hash`, `text_lemmatized`.
- Dream artifacts: `origin="dream"`, `host="dream"`, `source_agent="mem0-dream"`, `dream_kind`, `dream_run_id`, `dream_proposal_id`, `source_memory_ids`, `source_memory_count`, `source_session_count`, `first_seen_at`, `last_seen_at`, `encounter_count`, `categories`, `tags`, `confidence`, `archived`, `dream_state`, `decay_factor`, `rev`, `data`, `hash`, `text_lemmatized`, `project_id`, `dirs`, `derivation_depth`.

### Revision/CAS token

`payload_ops.token(payload)` is:

```json
{"hash": "<hash>", "updated_at": "<value>", "rev": 0}
```

`rev` increments on adapter patches/inserts; CAS compares the complete token. `archived=true` points are excluded by recall and lifecycle filters; `origin="dream"` marks generated artifacts.

## Migrations and compatibility

- `EvidenceStore._migrate()` creates tables/indexes, removes obsolete `sidekick_*` tables, and adds missing columns (`retrievals.rank/score/memory_text/context_chars`, `flushes.attempts`, `session_scopes.directory`).
- `provenance.Registry._migrate()` adds `sessions.transcript_kind`, `sessions.title`, `memories.tags_json`, `memories.capture_cursor_start`, `memories.capture_cursor_end`, `memories.capture_span_sha256`.
- `archive_index._ensure_schema()` detects a missing `title` column and rebuilds the FTS table from the registry.
- `ledger.Ledger` creates every table with `CREATE TABLE IF NOT EXISTS` and schema version metadata; no automatic destructive migration was found. Schema version 2 adds `dream_cluster_memos` and its run index without changing existing Dream proposal or journal columns.
- Dream rollback recovery uses ledger images (state, artifacts, lineage, encounters, edges, open questions, topic pages) and journal before/after fields; restore filters only known state columns. Rollback and cascade rollback also delete `dream_cluster_cache` and `dream_cluster_memos` rows for the rolled-back run.

## Integrity and retention notes

- `evidence.sqlite3` and `provenance.db` use WAL; `status` opens them read-only where possible and degrades to absence on corruption.
- Duplicate marks leave the original Qdrant point in place until merge band (≥80) or Dream operation; recall filters marked IDs.
- Tombstones retain reason/provenance metadata for `memory_sources`; `memory_delete` only tombstones after the Qdrant delete succeeds.
- Dream commit snapshots Qdrant and backs up the ledger before non-index writes; rollback/restore is journal-driven. Recovery artifacts are pruned only for recorded Dream runs beyond `snapshot_retention_count` (default 5).
- `ArchiveStore.finalize()`/`ArchiveStore.gc()` are implemented but not automatically called; see [ARCHITECTURE.md](ARCHITECTURE.md#implementation-findings-and-constraints).
- `mcp_audit` retention deletes only owned dated `mcp-*.jsonl` files; foreign files are untouched.
- The archive is treated as the source of truth for conversations; the FTS index is rebuildable and can be stale only if indexing failed or was skipped by the configured size cap.

## Related documents

- [IMPLEMENTATION_STATUS.md](IMPLEMENTATION_STATUS.md) — source-verified feature matrix and discrepancy report.
- [MEMORY_LIFECYCLE.md](MEMORY_LIFECYCLE.md)
- [DREAM_MECHANISM.md](DREAM_MECHANISM.md)
- [DATA_FLOW.md](DATA_FLOW.md)
- [CONFIGURATION_REFERENCE.md](CONFIGURATION_REFERENCE.md)
- [API_REFERENCE.md](API_REFERENCE.md)
