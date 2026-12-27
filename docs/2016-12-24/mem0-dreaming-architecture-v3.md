# Mem0 Companion - Dreaming and Smart Recall Architecture (Revision 3)

## 1. Document Control

- Document ID: `DESIGN-DREAM-003` (supersedes `DESIGN-DREAM-002`).
- Status: Implementation design. It is the companion of the normative `memory-dreaming-smart-runtime-recall-spec.md` (same folder) (`SPEC-DREAM-002`).
- Date: 2026-12-24.
- Target codebase: `C:\git\github\mem0-companion-online` (master at `4e05bb9`, committed 2026-12-17; `mem0-companion` 0.1.0; `mem0ai` 2.2.1).
- Reference host: Windows Server 2022, 4 vCPU, 32 GiB RAM, CPU only. Qdrant runs on `127.0.0.1:6333`, and an optional local LLM gateway on `127.0.0.1:3030`.
- Superseded documents (background only): `mem0-dreaming-architecture.md` and `mem0-dreaming-spec.md`.
- Change rationale: `dreaming-design-cross-review.md`.
- Research inputs: `anthropic-agent-memory-dreaming-review.md`, `mem0-dreaming-evaluation.md`, `agentic-memory-dreaming-research.md`, `mem0-dreaming-readiness-audit.md`.
- Requirement IDs (`D-DRM-*`, `DRM-*`, `NFR-DRM-*`, `TC-DRM-*`) refer to `SPEC-DREAM-002`.

### 1.1 Contents

1. Document Control
2. Summary
3. Upstream Baseline
4. System Topology
5. Storage Design
6. Concurrency, Integrity and Recovery

7. Capture-Time Behavior
8. Runtime Recall
9. Dream Pipeline
10. Dual-Tier LLM
11. MCP and Provenance Surface
12. Scheduling, Triggers and Resource Control
13. Observability
14. Error Handling
15. Module Layout and Touchpoints
16. Testing Strategy
17. Implementation Roadmap
18. Alternatives Considered
19. Appendices

### 1.2 Reading guide for implementers

1. Implement in the phase order of Section 17. Each phase is shippable on its own.
2. Section 15 lists every file to create or change, with its phase.
3. Sections 5 to 12 hold the details referenced from Section 15. Read only the sections your current phase touches.
4. When this design and `SPEC-DREAM-002` disagree, the specification wins. Report the conflict.

## 2. Summary

### 2.1 Purpose

This design describes how to add five capabilities to `mem0-companion` without new services or packages:

1. Offline "dreaming", a ten-stage, checkpointed, reversible pipeline that verifies, consolidates, synthesizes and organizes memories.
2. Capture-time encounter reinforcement, so that a recurring problem updates one memory (`first_seen_at`, `last_seen_at`, `encounter_count`, encounter history) instead of creating duplicates.
3. Runtime recall that orients the agent on Turn 1 even for a keyword-free prompt, survives context compaction, and injects relevant memories automatically on Turn 2 and later.
4. Dream-created knowledge in a dedicated `synthesized_knowledge` category with two-hop provenance back to the original chat sessions.
5. A second, higher-reasoning LLM tier (`llm_smart`) that inherits everything from the existing `llm` section unless overridden.

### 2.2 What changed from DESIGN-DREAM-002

1. A shared ledger SQLite file replaces Dream tables in the per-harness `provenance.db`. The harnesses share one Qdrant collection but keep separate registries, so per-harness foreign keys could not work (Section 4.1).
2. All writers share one OS file lock and a payload revision counter. The CAS token became `(hash, updated_at, rev)` (Section 6).
3. Reinforcement is a new capture pass. The legacy dedupe merge band, which rewrites and hard-deletes, is untouched and is not used for reinforcement (Section 7.4).
4. Capture records the transcript byte span of every memory, so Stage 2 can re-parse the exact evidence (Section 7.2, Section 9.3).
5. Dream inserts points with deterministic ids through Mem0's vector store, and journals field-level deltas, so retries and rollbacks never duplicate data or clobber later writes (Section 6.4, Section 9.11).
6. Mid-chat recall uses only the warm bridge and never waits for bridge startup. Turn 1 no longer blocks on `ensure_bridge` (Section 8.6 to Section 8.8).
7. `llm_smart` inherits from `llm` field by field, through a section view that reuses every existing `llm_provider` helper (Section 10).
8. The orientation index has a deterministic core, cited LLM bullets and operator pins, and lives once per user in the shared directory (Section 8.4, Section 9.8).
9. No `scipy`, `psutil` or `filelock`: clustering uses `numpy`, and locks and resource checks use the standard library.

### 2.3 Design principles

1. Additive and reversible. Every new behavior is behind configuration, every Dream mutation is journaled and reversible, and nothing is hard-deleted automatically.
2. The ledger is authoritative. Qdrant payload fields such as `encounter_count` or `archived` are caches that the ledger can rebuild.
3. Hooks stay fast and dumb. Hook processes read one small JSON file and talk to the bridge. They never open the ledger, never import `mem0` and never wait for a spawn.
4. One writer discipline. Any process that changes an existing point holds the shared write lock and bumps `rev`.
5. Ground truth wins. Claims are checked against archived transcripts. Evidence quotes are verified deterministically, never trusted.
6. Dual resolution. Granular facts stay searchable next to summaries. Verbatim memories are immutable.
7. Vendored core untouched. Everything lives under `adapter/mem0_adapter/`.

## 3. Upstream Baseline

### 3.1 Repository and runtime facts

1. The adapter runs inside the Mem0 stack virtual environment (`cfg.python_exe`). Adapter code is standard-library Python plus whatever `mem0ai` and `fastembed` bring (`adapter/requirements.txt`). `numpy`, `pydantic` and `qdrant-client` are present as transitive dependencies. `scipy`, `psutil` and `filelock` are not guaranteed.
2. Each harness has its own data dir under `<home>/.mem0/`: `vscode-copilot-plugin` (also used by Copilot CLI), `claude-code-plugin` and `codex-plugin` (`harnesses.py`). Each data dir has its own `config.json`, `provenance.db`, `evidence.sqlite3`, `archive-index.db`, `archive/`, `pending/` and `logs/`.
3. All data dirs point at the same Qdrant collection. The collection name comes from `recall.load_topology(cfg)["collection"]` (`recall.py:39-77`). Never hard-code a name.
4. `adapter/core/` is vendored byte-for-byte from `mem0-oss`. `handoff.py:5-6` states the rule, and `adapter/core/.sync-manifest.json` records it.

### 3.2 Module facts this design depends on

Paths are relative to `adapter/mem0_adapter/` unless another prefix is shown.

1. `dispatcher.py`
   - `run` routes the hook actions (`:213`). `session-start` records evidence and returns `None` (`:236-240`).
   - `_handle_user_prompt` (`:173-186`) calls `memory_core.record_user_prompt` (`is_first` is "no earlier user_prompt event", `core/memory_core.py:1293-1301`). It then returns early when `trigger.should_search` is false.
   - The `flush` and `session-end` actions (`:276-299`) return early when there are no unflushed events (`:298`).
   - `recall_output` (`:147-162`) emits `additionalContext`, or the Claude `hookSpecificOutput` envelope.
2. `trigger.py`: `should_search` (`:28-42`). It applies the length rule on the first prompt, and trigger phrases or hashtags afterwards.
3. `local_swap.py`
   - `local_search_memories` (`:381-495`): over-fetch, `_attach_reopen_status`, category post-filter (`:435-437`), `dup_marks` exclusion (`:448-450`), `recall.rank`, `dedupe_same_session`, then `store.unseen` and `store.mark_injected` when a store and session are given (`:462-472`).
   - `_retrieve_hits` (`:293-317`): uses `ensure_bridge`, and falls back cold when `bridge_fallback` is true.
   - `set_memory_payload_fields` (`:184-198`): best-effort payload patch.
   - `_age_days` and `_rank` (`:215-247`) duplicate the recency logic of `recall.py`.
4. `recall.py`
   - `build_qdrant_filter` (`:111-150`) supports `AND`, `OR` and `NOT`.
   - `score_and_rank` (`:177-208`) blends semantic and BM25 scores.
   - `_age_days` (`:215-226`) and `rank` (`:228-268`) compute recency.
   - `dedupe_same_session` (`:271-302`) keeps hits without a session id.
   - `format_recall` (`:359-435`) renders the output.
   - `Searcher.search` (`:502-541`) and `Searcher.search_similar` (`:543-567`) use REST only and never import `mem0`.

5. `bridge.py`
   - Single-instance pid lock with a heartbeat (`:91-139`).
   - `BridgeServer` (`:203-215`) is a `ThreadingHTTPServer` sharing one `Searcher`.
   - Client health timeout 0.5 s and search timeout 5 s (`:229-250`).
   - `ensure_bridge` spawns the bridge and polls for up to about 4 s (`:276-284`).
   - The bridge exits after 30 idle minutes (`:39`).
6. `capture.py`
   - `capture_session` (`:239`) parses from the provenance cursor (`:268`, `:305`), archives, and normalizes with injected-span stripping (`:386-394`).
   - It calls `mem.add(..., run_id=session_id, metadata=md)` per batch (`:417-457`), advances the cursor (`:461-467`), then runs the dedupe post-pass (`:469-485`).
   - `build_metadata` (`:172-194`) builds the payload metadata.
   - The message-only path is `:502-605`.
7. `normalizer.py`: `_tool_line` (`:36-49`) renders tool results. `_strip_injected` (`:123-131`) elides verbatim injected spans of 30 characters or more.
8. `dedupe.py`: bands and thresholds (`:29-47`). `run_post_pass` (`:61-153`) marks duplicates (40 to 79) or merges with `mem.update` plus `mem.delete` plus a tombstone (80 and up).
9. `provenance.py`
   - The DDL (`:20-49`) contains `sessions.origin CHECK(origin IN ('live','backfill'))` and the `memories` foreign key to `sessions`.
   - `_migrate` and `_ensure_column` (`:81-95`) add columns.
   - `link_memory` (`:193-215`) never rewrites `session_id`.
   - `session_for_memory` (`:261-272`) excludes tombstoned rows.
10. `federation.py`
    - `discover_sibling_data_dirs` (`:27-47`) finds sibling `*-plugin` dirs.
    - `FederatedRegistry` (`:50-199`) reads the primary registry first, then siblings.
	- open_federated_registry (:246).
11. `conversation_mcp.py`
    - `CATEGORIES` (`:43-49`).
    - `call_memory_search` (`:362-400`) passes `store=None`, so pulls are not recorded.
    - `_memory_row` (`:403-428`).
    - `call_memory_add` (`:431-596`) resolves the session at `:470`.
    - `call_memory_list` (`:629-648`): `get_all` with no archived filter.
    - `call_memory_update` (`:651-692`) and `call_memory_delete` (`:695-716`).
    - `call_memory_sources` (`:719-795`) returns `no-provenance` plus the STOP instruction for unknown ids.
    - `ConversationContext` (`:815`) opens the federated registry.
12. `reopen.py`: `STOP_INSTRUCTION` (`:28-33`). `status_for` (`:55-138`) returns reason `no-session-id` when the payload has no session.
13. `config.py`
    - `DEFAULTS` (`:31-154`): `warm_bridge` false (`:55`), `dedupe` 0 (`:59`), and the 15-key `llm` block with `allow_cloud_egress` false (`:110-129`).
    - `LLM_PROVIDERS` (`:180`), `_env_overrides` (`:283-302`), `_validate_llm` (`:378-440`).
    - `Config.__init__` exposes keys as explicit attributes (`:465-521`).

14. `llm_provider.py`
   - `DIALECT_RULES` (`:64-75`), `select_provider` (`:114-131`), `resolve_key` (`:186-224`, keyring user `"llm"` at `:167`), `build_mem0_config` (`:251-294`), `redact_before_egress` (`:323-338`), `memory` (`:356-373`).
   - `build_llm` raises for stack (`:409-418`).
   - `_wrap_generate_response_messages` (`:441-487`), `_pin_llm` (`:520-565`), `_stack_endpoint` (`:905-914`), `_raw_completion` (`:950-996`).

15. `archive.py` and `archive_sync.py`
   - `ArchiveStore.append` copies live bytes `[cursor, new_offset)` into `archive/<machine>/<session>/events.jsonl` (`archive.py:59-109`), so archive offsets equal live transcript offsets until rotation.
   - Rotation stops appends (`archive_sync.py:116-125`).
   - `finalize` may gzip the archive (`archive.py:183-201`).
   - `gc` deletes by `retention_days`, default off (`archive.py:223-251`).

16. `migrate.py`: `QdrantRest` (`:232-345`) offers `scroll`, `scroll_ids`, `set_payload`, `delete_payload`, `upsert`, `snapshot` and `scroll_all_with_vectors` over stdlib `urllib`.

17. `core/memory_core.py` (read-only use)
   - `EvidenceStore` (`:555`) with the tables `events`, `session_scopes`, `flushes`, `retrievals` and `settings` (`:598-688`).
   - Methods `unseen`, `mark_injected` and `injected_memories` (`:983-1047`), `has_event` (`:1164`), `setting` and `set_setting` (`:1190-1203`), `repo_for_session` (`:757`).

18. `session_context.py`: `resolve_active_session(cfg, *, cwd, meta, store, env, now)` (`:263-325`) returns a `SessionRef` whose source is `env`, `meta`, `hook` or `manual`.

19. `eval.py`: `recall_at_k` and `score_answer` (`:71-97`) score by payload `session_id`. `live_search_fn` (`:150-162`) uses `Searcher.search`.

20. `__main__.py`: `_VERBS` maps subcommands to module mains.

### 3.3 Mem0 2.2.1 library behavior

1. `Memory.add(infer=True)` is add-only. It extracts facts, skips exact MD5 matches among the top 10 neighbors filtered by `user_id` and `run_id`, and inserts the rest (`mem0/memory/main.py:918-1060`). It never emits `UPDATE` or `DELETE`, so the `UPDATE` branch at `capture.py:448` is dead code with 2.2.1.
2. `Memory.add(infer=False)` stores each message as-is with a fresh random UUID and adds `role` to the payload (`:881-916`).
3. `Memory.update` deep-copies the stored payload, replaces `data`, `hash` and `updated_at`, re-embeds, and writes the whole payload back (`:2052-2090`).
4. `Qdrant.insert(vectors, payloads, ids)` upserts with the given ids. It computes the BM25 sparse vector from `text_lemmatized` or `data`, and uses the named vectors `""` (dense) and `bm25` (`mem0/vector_stores/qdrant.py:203-263`).
5. `Qdrant.update(vector_id, payload=...)` without a vector performs a `set_payload` merge (`:518-586`).

## 4. System Topology

### 4.1 Directories and the shared directory

```text
<home>/.mem0/                                  (parent of every harness data dir)
  vscode-copilot-plugin/                       (data dir: VS Code and Copilot CLI)
    config.json  provenance.db  evidence.sqlite3  archive-index.db
    archive/<machine>/<session>/events.jsonl   (L1 ground truth)
    pending/  logs/  bridge.lock
  claude-code-plugin/                          (data dir: Claude Code)
  codex-plugin/                                (data dir: Codex)
  shared/                                      (NEW: cfg.shared_dir)
    memory-ledger.db                           (NEW: lifecycle, encounters, Dream ledger)
    locks/qdrant-write.lock                    (NEW: single writer discipline)
    locks/dream.lock                           (NEW: one Dream worker per user account)
    dream/dream-index.<safe_user_id>.json      (NEW: L4 orientation index)
    dream/logs/dream.jsonl                     (NEW)
    dream/backups/                             (NEW: ledger backups per run)
    dream/cold-archive/                        (NEW: gc exports, disabled by default)
    dream/tmp/                                 (NEW: transcript slice scratch files)
    dream/wiki/<safe_user_id>/                 (NEW, Phase 2: L3 topic wiki)
```

Qdrant `127.0.0.1:6333`, one collection for all data dirs (L2 vectors and payloads)

Why a shared ledger instead of `provenance.db`:

1. Every harness captures into the same collection. A reinforcement in Claude Code must be able to reference a memory captured in VS Code.
2. A per-harness file cannot hold a foreign key to another harness's `memories` table.
3. Encounter counts must be computed in one place to be exact.
4. Dream must see one consistent lifecycle state, whichever harness launched it.

The ledger uses the same technology as the existing registries (SQLite WAL), so it adds no new service or engine.

### 4.2 Four-layer memory hierarchy

1. **L1** transcripts: `ArchiveStore` files, the FTS5 `archive-index.db`, and MCP `conversation_search` and `conversation_open`. They are immutable ground truth for Stage 2.
2. **L2** memories: Qdrant points, per-harness `provenance.db` rows, and ledger lifecycle rows. This layer holds atomic captured memories plus Dream artifacts.
3. **L3** topic wiki (Phase 2): Markdown pages under `shared/dream/wiki/`, read through MCP `wiki_list` and `wiki_read`.
4. **L4** orientation index: one small JSON file per user, rendered into at most 1800 characters on Turn 1 and at most 900 characters after compaction.

### 4.3 Process model

1. Hook process (`dispatcher.py`). Short-lived, started per hook event, with a 3 to 6 s host timeout.
   - Reads the L4 index file and evidence settings.
   - Calls the warm bridge on Turn 2+ automatic recall.
   - Never opens the ledger and never imports `mem0`.
2. Flush worker (`capture.capture_session`, started detached by the hook runner).
   - Writes Qdrant through Mem0 and writes `provenance.db`.
   - Runs the reinforcement pass, which writes the ledger and payload patches under the write lock.
   - May spawn a Dream worker (volume trigger).
3. MCP server (`conversation_mcp.py`, long-lived per editor window).
   - Reads the federated registry, the ledger and Qdrant.
   - Writes under the write lock for update and delete.
   - Records pulls in its harness's evidence store.
4. Warm bridge (`bridge.py`, optional, long-lived with idle exit). Read-only hybrid search for hooks.
5. Dream worker (`python -m mem0_adapter dream ...`, short-lived). The only process that runs Stages 1 to 10. It exits completely after each run.

### 4.4 Component interaction

```text
                +--------------------- hooks (dispatcher.py) ----------------------+
user prompt --> | Turn 1: read L4 index + pins -> orientation block                |
                |       + existing search (bridge if alive, else cold)             |
                | Turn 2+: explicit trigger -> existing search                     |
                |          auto recall -> bridge /search only (120 ms) or skip     |
                | preCompact / SessionStart(compact): set post-compact flag        |
                +----------------------+-------------------------------------------+
                                       | handoff
                                       v
transcript --> capture worker: parse span -> normalize (echo guards) -> mem.add
               -> link_memory(capture_span) -> reinforce pass (ledger + payload, lock)
               -> legacy dedupe (unchanged) -> volume trigger -> spawn Dream
                                       |
                                       v
Dream worker: guards -> S1 collect -> S2 verify -> S3 consolidate -> S4 reflect
               -> S5 synthesize -> S6 procedures -> S7 reorganize + L4 (+ L3)
               -> S8 forget -> S9 validate -> S10 commit (journal, lock, CAS)
                   |             |             |
                   v             v             v
             Qdrant (L2)   memory-ledger.db   dream-index.<user>.json (L4)

MCP server: memory_search (logs pulls) / memory_sources (two-hop) / list / update / delete
```

## 5. Storage Design

### 5.1 Memory ledger overview

1. File: `<shared_dir>/memory-ledger.db`. Owner module: `mem0_adapter/ledger.py`.
2. Connection settings, applied on every open:
   - `PRAGMA journal_mode=WAL, PRAGMA foreign_keys=ON, PRAGMA busy_timeout=30000;`
   - `sqlite3.connect(path, timeout=30).`

3. Every table that holds memory, run or proposal data has a `user_id` column, and every query filters on it (DRM-0.3).
4. No table references `provenance.db` or `evidence.sqlite3` (DRM-0.4). An atomic memory is identified by `memory_id`, the Qdrant point id, which is globally unique. When the owning registry matters, `owner_machine_id` is stored next to it.
5. Writers:
   - the capture worker (reinforcement, volume counter);
   - the MCP server (update and delete cascade);
   - the Dream worker.

Readers also include `status`. Hooks never open the ledger.

6. `ledger.open_ledger(cfg)` -> `Ledger` creates the directory and applies the DDL idempotently. It records `schema_version` in `schema_meta`. Later schema changes use additive `_ensure_column` calls, the same pattern as `provenance.py:81-95`.

### 5.2 Ledger DDL

```sql
CREATE TABLE IF NOT EXISTS schema_meta(
  key   TEXT PRIMARY KEY,
  value TEXT NOT NULL);
```

```sql
-- Lifecycle cache per memory. A row exists only after the memory was touched by
-- reinforcement, Dream, restore or an MCP cascade. NULL epistemic_status = never examined.
CREATE TABLE IF NOT EXISTS memory_state(
  user_id               TEXT NOT NULL,
  memory_id             TEXT NOT NULL,
  kind                  TEXT NOT NULL CHECK(kind IN ('atomic','dream')),
  owner_machine_id      TEXT,
  origin_session_id     TEXT,
  origin_session_start  TEXT,
  archived              INTEGER NOT NULL DEFAULT 0,
  dream_state           TEXT NOT NULL DEFAULT 'active' CHECK(dream_state IN (
                          'active','decayed','deduped','consolidated_source','superseded',
                          'archived','quarantined','archived_derivable','source_deleted',
                          'rolled_back','deleted','purged')),
  epistemic_status      TEXT CHECK(epistemic_status IS NULL OR epistemic_status IN (
                          'transcript_verified','user_asserted','unverifiable','quarantined',
                          'corrected','consolidated','inferred','verified_procedure')),
  confidence            REAL,
  decay_factor          REAL NOT NULL DEFAULT 1.0,
  derivability          TEXT,
  first_seen_at         TEXT,
  last_seen_at          TEXT,
  encounter_count       INTEGER NOT NULL DEFAULT 1,
  superseded_by         TEXT,
  valid_until           TEXT,
  scope_qualifier       TEXT,
  conflict_group_id     TEXT,
  categories_json       TEXT,
  last_dreamed_hash     TEXT,
  last_dream_run_id     TEXT,
  updated_at            TEXT NOT NULL,
  PRIMARY KEY (user_id, memory_id));
CREATE INDEX IF NOT EXISTS idx_state_updated ON memory_state(user_id, updated_at);

-- Re-encounters only. The origin session is implicit (memory_state.origin_session_id,
-- or the payload session_id), so a fresh capture writes no row here.
```

```sql
CREATE TABLE IF NOT EXISTS memory_encounters(
  id                    INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id               TEXT NOT NULL,
  memory_id             TEXT NOT NULL,
  machine_id            TEXT NOT NULL,
  session_id            TEXT NOT NULL,
  seen_at               TEXT NOT NULL,
  encounter_source      TEXT NOT NULL CHECK(encounter_source IN (
                          'capture_dedupe','recall_observed','recall_verified',
                          'recall_echo','dream_merge')),
  counted               INTEGER NOT NULL CHECK(counted IN (0,1)),
  new_memory_id         TEXT,
  event_range_start     INTEGER,
  event_range_end       INTEGER,
  run_id                TEXT,
  created_at            TEXT NOT NULL,
  UNIQUE(user_id, memory_id, machine_id, session_id, encounter_source));
CREATE INDEX IF NOT EXISTS idx_enc_memory ON memory_encounters(user_id, memory_id, seen_at);
CREATE INDEX IF NOT EXISTS idx_enc_seen ON memory_encounters(user_id, created_at);

CREATE TABLE IF NOT EXISTS memory_edges(
  user_id          TEXT NOT NULL,
  src_memory_id    TEXT NOT NULL,
  relation         TEXT NOT NULL CHECK(relation IN (
                     'supersedes','contradicts','possible_conflict','recurrence_of',
                     'same_topic','corrects','depends_on')),
  dst_memory_id    TEXT NOT NULL,
  scope_qualifier  TEXT,
  weight           REAL NOT NULL DEFAULT 1.0,
  run_id           TEXT,
  created_at       TEXT NOT NULL,
  PRIMARY KEY (user_id, src_memory_id, relation, dst_memory_id));
CREATE INDEX IF NOT EXISTS idx_edges_dst ON memory_edges(user_id, dst_memory_id);
```

```sql
CREATE TABLE IF NOT EXISTS dream_counters(
  user_id               TEXT PRIMARY KEY,
  adds_since_last_run   INTEGER NOT NULL DEFAULT 0,
  updated_at            TEXT NOT NULL);

CREATE TABLE IF NOT EXISTS dream_runs(
  run_id                TEXT PRIMARY KEY,
  user_id               TEXT NOT NULL,
  trigger               TEXT NOT NULL CHECK(trigger IN ('cli','scheduled','idle')),
  mode                  TEXT NOT NULL CHECK(mode IN ('plan','apply','orient')),
  pipeline_version      TEXT NOT NULL,
  prompt_version        TEXT NOT NULL,
  fast_model            TEXT,
  smart_model           TEXT,
  status                TEXT NOT NULL CHECK(status IN (
                          'RUNNING','PLANNED','COMMITTING','COMPLETED','PARTIAL','FAILED',
                          'DEFERRED_BUSY','DEFERRED_RESOURCE','CIRCUIT_BREAKER_TRIPPED',
                          'ROLLED_BACK','ROLLED_BACK_AFTER_CRASH')),
  data_dir              TEXT NOT NULL,
  worker_pid            INTEGER,
  started_at            TEXT NOT NULL,
  heartbeat_at          TEXT NOT NULL,
  completed_at          TEXT,
  qdrant_snapshot_name  TEXT,
  ledger_backup_path    TEXT,
  scanned_count         INTEGER NOT NULL DEFAULT 0,
  clusters_evaluated    INTEGER NOT NULL DEFAULT 0,
  clusters_cached       INTEGER NOT NULL DEFAULT 0,
  proposals_created     INTEGER NOT NULL DEFAULT 0,
  proposals_applied     INTEGER NOT NULL DEFAULT 0,
  proposals_rejected    INTEGER NOT NULL DEFAULT 0,
  fast_input_tokens     INTEGER NOT NULL DEFAULT 0,
  fast_output_tokens    INTEGER NOT NULL DEFAULT 0,
  smart_input_tokens    INTEGER NOT NULL DEFAULT 0,
  smart_output_tokens   INTEGER NOT NULL DEFAULT 0,
  dream_to_atomic_ratio REAL,
  error_detail          TEXT,
  summary_json          TEXT);
CREATE INDEX IF NOT EXISTS idx_runs_user ON dream_runs(user_id, started_at);
```

```sql
CREATE TABLE IF NOT EXISTS dream_checkpoints(
  user_id             TEXT PRIMARY KEY,
  pipeline_version    TEXT NOT NULL,
  last_run_id         TEXT,
  watermark_at        TEXT,
  last_completed_at   TEXT,
  total_runs          INTEGER NOT NULL DEFAULT 0);

CREATE TABLE IF NOT EXISTS dream_cluster_cache(
  user_id        TEXT NOT NULL,
  cluster_key    TEXT NOT NULL,
  status         TEXT NOT NULL CHECK(status IN ('CLEAN','PROCESSED')),
  member_count   INTEGER NOT NULL,
  run_id         TEXT NOT NULL,
  evaluated_at   TEXT NOT NULL,
  PRIMARY KEY (user_id, cluster_key));
```

```sql
CREATE TABLE IF NOT EXISTS dream_artifacts(
  user_id                TEXT NOT NULL,
  memory_id              TEXT NOT NULL,
  dream_run_id           TEXT NOT NULL REFERENCES dream_runs(run_id),
  dream_proposal_id      TEXT NOT NULL,
  dream_kind             TEXT NOT NULL CHECK(dream_kind IN (
                           'consolidation','synthesis','verified_procedure','correction')),
  dream_state            TEXT NOT NULL DEFAULT 'active' CHECK(dream_state IN (
                           'active','superseded','archived','rolled_back','deleted',
                           'source_deleted','purged')),
  epistemic_status       TEXT NOT NULL CHECK(epistemic_status IN (
                           'consolidated','inferred','verified_procedure','corrected')),
  categories_json        TEXT NOT NULL,
  project_id             TEXT,
  theme_key              TEXT,
  confidence             REAL NOT NULL,
  decay_factor           REAL NOT NULL DEFAULT 1.0,
  source_memory_count    INTEGER NOT NULL,
  source_session_count   INTEGER NOT NULL,
  first_seen_at          TEXT NOT NULL,
  last_seen_at           TEXT NOT NULL,
  encounter_count        INTEGER NOT NULL,
  how_verified_json      TEXT,
  traps_json             TEXT,
  stale                  INTEGER NOT NULL DEFAULT 0,
  text_hash              TEXT NOT NULL,
  char_count             INTEGER NOT NULL,
  dream_model            TEXT,
  created_at             TEXT NOT NULL,
  updated_at             TEXT NOT NULL,
  PRIMARY KEY (user_id, memory_id));
CREATE INDEX IF NOT EXISTS idx_art_state ON dream_artifacts(user_id, dream_state);
```

```sql
CREATE TABLE IF NOT EXISTS dream_lineage(
  user_id                   TEXT NOT NULL,
  child_memory_id           TEXT NOT NULL,
  parent_memory_id          TEXT NOT NULL,
  parent_owner_machine_id   TEXT NOT NULL,
  parent_session_id         TEXT NOT NULL,
  parent_event_start        INTEGER,
  parent_event_end          INTEGER,
  relation                  TEXT NOT NULL CHECK(relation IN (
                              'consolidated_from','synthesized_from','procedure_from',
                              'corrects')),
  run_id                    TEXT NOT NULL,
  created_at                TEXT NOT NULL,
  PRIMARY KEY (user_id, child_memory_id, parent_memory_id),
  FOREIGN KEY (user_id, child_memory_id)
    REFERENCES dream_artifacts(user_id, memory_id) ON DELETE CASCADE);
CREATE INDEX IF NOT EXISTS idx_lineage_parent ON dream_lineage(user_id, parent_memory_id);

CREATE TABLE IF NOT EXISTS dream_proposals(
  proposal_id             TEXT PRIMARY KEY,
  user_id                 TEXT NOT NULL,
  run_id                  TEXT NOT NULL REFERENCES dream_runs(run_id) ON DELETE CASCADE,
  stage                   TEXT NOT NULL,
  action_type             TEXT NOT NULL,
  status                  TEXT NOT NULL CHECK(status IN (
                            'PROPOSED','VALIDATED','REJECTED','APPLIED','ABORTED_CAS',
                            'ROLLED_BACK')),
  reject_rule             INTEGER,
  reject_reason           TEXT,
  cluster_key             TEXT,
  source_memory_ids_json  TEXT NOT NULL,
  target_memory_id        TEXT,
  proposal_json           TEXT NOT NULL,
  created_at              TEXT NOT NULL);
```

```sql
CREATE TABLE IF NOT EXISTS dream_journal(
  id                    INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id               TEXT NOT NULL,
  run_id                TEXT NOT NULL REFERENCES dream_runs(run_id) ON DELETE CASCADE,
  seq                   INTEGER NOT NULL,
  proposal_id           TEXT,
  op_type               TEXT NOT NULL CHECK(op_type IN (
                          'QDRANT_INSERT','QDRANT_PATCH','LEDGER_ONLY','INDEX_WRITE')),
  target_memory_id      TEXT NOT NULL,
  expected_token_json   TEXT,
  fields_json           TEXT,
  insert_payload_json   TEXT,
  ledger_before_json    TEXT,
  ledger_after_json     TEXT,
  status                TEXT NOT NULL CHECK(status IN (
                          'PREPARED','APPLIED','ABORTED_CAS','ROLLED_BACK',
                          'ROLLBACK_CONFLICT','SKIPPED')),
  applied_token_json    TEXT,
  conflict_json         TEXT,
  applied_at            TEXT,
  rolled_back_at        TEXT,
  UNIQUE(run_id, seq));
CREATE INDEX IF NOT EXISTS idx_journal_target ON dream_journal(user_id, target_memory_id);

CREATE TABLE IF NOT EXISTS dream_open_questions(
  question_id             TEXT PRIMARY KEY,
  user_id                 TEXT NOT NULL,
  project_id              TEXT,
  question_text           TEXT NOT NULL,
  source_memory_ids_json  TEXT NOT NULL,
  status                  TEXT NOT NULL DEFAULT 'open',
  run_id                  TEXT NOT NULL,
  created_at              TEXT NOT NULL,
  resolved_by_memory_id   TEXT);
```

```sql
-- Phase 2 only; created with the rest so the schema version stays single.
CREATE TABLE IF NOT EXISTS dream_topic_pages(
  user_id                TEXT NOT NULL,
  slug                   TEXT NOT NULL,
  title                  TEXT NOT NULL,
  file_path              TEXT NOT NULL,
  status                 TEXT NOT NULL CHECK(status IN ('active','redirected','archived')),
  redirect_to_slug       TEXT,
  line_count             INTEGER NOT NULL,
  byte_count             INTEGER NOT NULL,
  source_memory_ids_json TEXT NOT NULL,
  content_hash           TEXT NOT NULL,
  last_dream_run_id      TEXT NOT NULL,
  updated_at             TEXT NOT NULL,
  PRIMARY KEY (user_id, slug));
```

Notes on the DDL:

1. `memory_encounters.counted` is 1 for `capture_dedupe`, `recall_observed`, `recall_verified` and `dream_merge`, and 0 for `recall_echo`. The writer sets it, and no trigger is used.
2. Rows that a Dream run creates in `memory_encounters`, `memory_edges` and `dream_lineage` carry its `run_id`, so rollback can remove them (Section 6.6).
3. `dream_journal.fields_json` maps each patched payload field to `[before, after]`.
4. `ledger_before_json` and `ledger_after_json` each hold a JSON object with the keys `memory_state` (row image or `null`), `dream_artifacts` (row image or `null`) and `dream_lineage` (list of row images). A rollback can therefore restore a refreshed artifact's row and lineage, not only its lifecycle state.

### 5.3 Additive columns in provenance.db

1. `Registry._migrate` (`provenance.py:81-90`) adds:

```python
self._ensure_column("memories", "capture_cursor_start", "INTEGER")
self._ensure_column("memories", "capture_cursor_end", "INTEGER")
self._ensure_column("memories", "capture_span_sha256", "TEXT")
```

2. `Registry.link_memory` gains the keyword `capture_span: tuple[int, int, str] | None = None`, which holds start, end and the SHA-256 of the live transcript bytes `[start, end)`.
   - The `INSERT` writes all three columns.
   - The `ON CONFLICT ... DO UPDATE` clause uses `capture_cursor_start=COALESCE(memories.capture_cursor_start, excluded.capture_cursor_start)`, and the same for the other two columns, so the first recorded span wins.
3. `FederatedRegistry.link_memory` already forwards `**kw` and needs no change.
4. Nothing else changes in `provenance.py`. In particular, `sessions.origin` keeps its `CHECK` and `memories` keeps its foreign key.

### 5.4 Qdrant payload shapes

Shape A is an atomic memory captured from a chat (`origin` is `live` or `backfill`). New keys are optional: a legacy point without them behaves exactly as today.

```json
{
  "data": "Fix the Qdrant Windows service crash-loop on port 6333 by deleting the stale .lock file.",
  "hash": "4b91e02c...",
  "user_id": "fxu",
  "run_id": "91a0d112-...",
  "session_id": "91a0d112-...",
  "source_agent": "vscode-copilot",
  "host": "vscode",
  "origin": "live",
  "machine": "8947f75d5260",
  "workspace_path": "C:\\git\\github\\mem0-companion-online",
  "project_id": "github.com/fghxu/mem0-companion",
  "session_start": "2026-10-14T16:10:00Z",
  "event_range": [14, 29],
  "categories": ["problems_and_fixes"],
  "tags": ["qdrant", "windows"],
  "first_seen_at": "2026-10-14T16:10:00Z",
  "last_seen_at": "2026-12-17T09:42:11Z",
  "encounter_count": 3,
  "rev": 4,
  "archived": false,
  "dream_state": "active",
  "epistemic_status": "transcript_verified",
  "decay_factor": 1.0,
  "superseded_by": null,
  "valid_until": null,
  "scope_qualifier": null
}
```

Shape B is a Dream artifact (`origin` is `dream`). It never has `session_id`, `run_id`, `agent_id`, `actor_id` or `role`.

```json
{
  "data": "Across mem0-companion hosts, SQLite stores shared by workers and MCP servers need WAL plus busy_timeout of at least 30000 ms.",
  "hash": "8a4f2d1e...",
  "text_lemmatized": "Across mem0-companion hosts, ...",
  "user_id": "fxu",
  "created_at": "2026-12-24T07:31:10Z",
  "updated_at": "2026-12-24T07:31:10Z",
  "origin": "dream",
  "host": "dream",
  "source_agent": "mem0-dream",
  "machine": "8947f75d5260",
  "project_id": "github.com/fghxu/mem0-companion",
  "dirs": ["adapter", "adapter/mem0_adapter"],
  "dream_kind": "synthesis",
  "epistemic_status": "inferred",
  "derivation_depth": 1,
  "category": "synthesized_knowledge",
  "categories": ["synthesized_knowledge", "decisions_and_constraints"],
  "tags": ["sqlite", "wal"],
  "confidence": 0.9,
  "archived": false,
  "dream_state": "active",
  "decay_factor": 1.0,
  "source_memory_count": 3,
  "source_session_count": 3,
  "first_seen_at": "2026-10-02T14:05:00Z",
  "last_seen_at": "2026-12-17T18:22:00Z",
  "encounter_count": 4,
  "dream_run_id": "dream-20261224T073000Z-a1b2c3",
  "dream_proposal_id": "7e31c9...",
  "source_memory_ids": ["f12a8801-...", "9c04e2a1-...", "3d88c0de-..."],
  "rev": 1
}
```

Shape B rules:

1. `project_id` is the common project of all parents, or `null` when the parents span projects. A `null` project means the artifact appears only in `global` scope searches.
2. `dirs` is the union of the parents' `dirs`. Without it, `dir` scope searches (`scoping.py`) could never match an artifact.
3. `hash` is the MD5 of `data`, the same rule Mem0 uses. `text_lemmatized` equals `data` unless `mem0.utils` provides a lemmatizer. In that case Dream calls the same function Mem0 uses, so BM25 parity holds.

### 5.5 Qdrant payload indexes

1. `qdrant_rest.ensure_payload_indexes(cfg)` creates keyword or bool payload indexes idempotently through `PUT /collections/<c>/index` for: `archived` (bool), `origin`, `dream_state`, `categories`, `project_id` and `tags` (keyword).
2. It is called by the Dream worker at startup and by `install` after a successful install. Filters work without the indexes, only more slowly.

### 5.6 Files under the shared directory

1. `dream/dream-index.<safe_user_id>.json`: the orientation index (SPEC-DREAM-002 Section 6.3). It is written by the Dream worker and rewritten by the MCP delete cascade.
2. `dream/logs/dream.jsonl`: a rotating log (10 MiB, 5 files) written by the Dream worker.
3. `dream/backups/memory-ledger-<run_id>.db`: the per-run ledger backup. The last `dream.snapshot_retention_count` backups are kept.
4. `dream/tmp/`: scratch files for transcript slices, deleted at the end of each run.
5. `dream/cold-archive/<YYYY-MM>.jsonl.gz`: `dream gc` exports, created only when hard delete is enabled.
6. `dream/wiki/<safe_user_id>/`: Phase 2 topic pages.

### 5.7 Configuration wiring

The JSON defaults are normative in SPEC-DREAM-002 Section 6.2. Implementation steps in `config.py`:

1. Add the keys `shared_dir`, `bridge_spawn_wait_seconds`, `bridge_search_timeout_ms`, `reinforce`, `recall_mid_session`, `llm_smart` and `dream` to `DEFAULTS`. Add `memory_tool_results: True` to `DEFAULTS["exclude"]`.
2. In `Config.__init__`, add these attributes:

```python
self.bridge_spawn_wait_seconds: float = float(raw["bridge_spawn_wait_seconds"])
self.bridge_search_timeout_ms: int = int(raw["bridge_search_timeout_ms"])
self.reinforce: dict = raw["reinforce"]
self.recall_mid_session: dict = raw["recall_mid_session"]
self.llm_smart: dict = raw["llm_smart"]
self.dream: dict = raw["dream"]
shared = str(raw.get("shared_dir") or "").strip()
self.shared_dir: Path = (_expand(Path(shared)) if shared
                         else Path(data_dir).parent / "shared")
```

3. In `_validate`, call three new validators:
   - `_validate_reinforce(raw["reinforce"]);`
   - `_validate_recall_mid_session(raw["recall_mid_session"]);`
   - `_validate_dream(raw["dream"])`, which enforces the ranges in SPEC-DREAM-002 Section 6.2.
4. Smart section validation:
   - Add `_validate_llm_smart(raw)`. When any of the 15 core keys of `raw["llm_smart"]` is not `None`, build the resolved section (Section 10.1) and pass it to the existing `_validate_llm`.
   - Also validate `reasoning` (bool) and `structured_mode` (enum).
5. Add a warning (not an error) to `warnings` when `reinforce.enabled` is true and `dedupe >= 80`.
6. `to_dict` and `save` need no change: they serialize `_raw`, which now contains the new keys.
7. The environment overrides `MEM0_CODE_REINFORCE`, `MEM0_CODE_RECALL_MID_SESSION`, `MEM0_CODE_LLM_SMART` and `MEM0_CODE_DREAM` work automatically. `_env_overrides` accepts any key in `DEFAULTS`, and `_coerce` parses JSON for dict templates.

## 6. Concurrency, Integrity and Recovery

### 6.1 Locks (`mem0_adapter/locks.py`, new)

1. `FileLock(path: Path, timeout: float, poll: float = 0.05)` is a context manager that raises `LockTimeout` when it cannot acquire the lock within `timeout`.
   - Windows: open the file in `"a+b"` mode, make sure it is at least 1 byte long, seek to 0 and call `msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)` in a loop until the deadline. Release with `seek(0)` and `msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)`, then close.

   - POSIX: `fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)` in a loop. Release with `LOCK_UN`.
   - The OS drops the lock when the holder dies, so a stale lock never needs reaping.
   - A module-level `threading.RLock` per path makes the lock safe across threads of one process. The file lock itself is not re-entrant, so callers pass `lock_held=True` instead of nesting.
2. Named locks:
   - `qdrant_write_lock(cfg, timeout)` uses `<shared_dir>/locks/qdrant-write.lock`.
   - `dream_lock(cfg)` uses `<shared_dir>/locks/dream.lock` with a timeout of 0.
3. Wait limits come from DRM-0.8:
   - capture: `reinforce.lock_timeout_seconds` (10);
   - MCP: 5 s;
   - Dream: 2 s per micro-batch, with 3 retries.
4. Hold-time budget: at most 200 ms per acquisition for reinforcement and Dream batches. MCP `memory_update` holds the lock across `mem.update`, which re-embeds. The first call in an MCP server process may also pay the embedding model load. That is accepted, because it happens once per server process.

### 6.2 Payload revision and the CAS token

1. Every adapter-side patch writes `rev = int(current.get("rev") or 0) + 1` while holding the write lock.
2. `token(payload)` is `{"hash": payload.get("hash"), "updated_at": payload.get("updated_at"), "rev": int(payload.get("rev") or 0)}`.
3. Why the token covers every writer:
   - Mem0 `update()` always sets `updated_at` and sets a new `hash` when the text changes (`mem0/memory/main.py:2077-2080`).
   - Adapter patches always bump `rev`.
   - Mem0 `add()` creates new points only, so it never changes an existing token.
4. Dream captures each target's token in Stage 1, checks it in Stage 9, and re-checks it under the lock in Stage 10 before every write.

### 6.3 Payload helper (`mem0_adapter/payload_ops.py`, new)

```python
@dataclass
class PatchResult:
    status: str                 # "ok" | "missing" | "cas-conflict" | "lock-timeout" | "error"
    before: dict                # previous values of the patched keys
    token_before: dict | None
    token_after: dict | None


def get_points(cfg, ids: list[str], *, with_vector: bool = False) -> dict[str, dict]: ...
def token(payload: dict) -> dict: ...
def patch_payload(cfg, memory_id: str, fields: dict, *, expected_token: dict | None = None,
                  lock_held: bool = False, lock_timeout: float = 5.0) -> PatchResult: ...
```

Rules:

1. The REST client is `qdrant_rest.QdrantRest.for_cfg(cfg)` (Section 15.1). Its base URL and collection come from `recall.load_topology(cfg)`.
2. `patch_payload` performs these steps:
   1. Acquire the lock, unless `lock_held` is true.
   2. Read the point.
   3. Return `missing` if the point is absent.
   4. Compare against `expected_token` when one is given.
   5. Call `set_payload(fields | {"rev": rev + 1}, [id], wait=True)`.
   6. Return the before values of the patched keys and both tokens.
3. It never writes `updated_at`, `hash` or `data`. Only Mem0 changes those.
4. `local_swap.set_memory_payload_fields` (`local_swap.py:184-195`) gains a keyword `lock_held: bool = False` and delegates to `patch_payload(..., lock_held=lock_held)`. It keeps its never-raise contract and its boolean return. `call_memory_update`, which already holds the lock (Section 11.5), passes `lock_held=True` for the tag patch.
5. `None` values are written as JSON `null`. Readers treat `null` the same as an absent key. No code path deletes payload keys.

### 6.4 Commit journal model

1. Operation types:
   1. `QDRANT_INSERT`: a new Dream artifact, or an in-place refresh of an existing one.
      - New artifact: `target_memory_id` is the deterministic `uuid5(DREAM_NAMESPACE, proposal_id)`, known before execution.

- Refresh: `target_memory_id` is the existing artifact id (`update_artifact_id`), and `expected_token_json` is that artifact's Stage 1 token.
- `insert_payload_json` holds the full new payload. The dense vector is recomputed at apply time.
- For a refresh, `fields_json` maps every payload field the refresh changes to `[before, after]`, including `data` and `hash`.
2. `QDRANT_PATCH`: payload fields of an existing point. `fields_json` maps each field to `[before, after]`. `expected_token_json` is the Stage 1 token.
3. `LEDGER_ONLY`: ledger changes with no Qdrant change, such as edges or open questions.
4. `INDEX_WRITE`: the orientation index file. The `before` and `after` file contents are stored in `fields_json` under the key `content`.

2. Every row that touches a memory also stores `ledger_before_json` and `ledger_after_json` (Section 5.2, note 4).
3. One patch per target per run. Stage 10 coalesces every proposed change to the same target point into a single `QDRANT_PATCH` before Phase A. When two stages set the same field to different values, the value from the earlier stage wins, in the order 2, 3, 5, 6, 8, 7A, and the later proposal is `REJECTED` with reason `field-conflict`. This avoids a run tripping its own CAS check after the first `rev` bump.
4. Proposal atomicity. All operations of one proposal (for example, a consolidation insert and its source archives) are placed in the same micro-batch. They are applied all-or-none (Section 9.11, step 6).
5. Status transitions:
   - `PREPARED` -> `APPLIED`, `ABORTED_CAS` or `SKIPPED`.
   - `APPLIED` -> `ROLLED_BACK` or `ROLLBACK_CONFLICT`.
6. Atomicity per micro-batch. Qdrant operations run first, each with `wait=true`. Then one SQLite transaction applies the ledger changes of the operations that succeeded, and marks only those rows `APPLIED`. Rows of aborted proposals are marked `ABORTED_CAS` in the same transaction, without ledger changes. A crash between the two steps leaves rows `PREPARED` with Qdrant possibly changed. Recovery detects that by comparing current values with the `after` values (Section 6.5).

### 6.5 Crash recovery (`dream/runctl.py`)

`reconcile_runs(cfg, ledger)` runs under `dream.lock` before every Stage 1. For each `COMMITTING` run whose `heartbeat_at` is older than 300 s, it walks the journal rows in `seq` descending order:

1. `APPLIED` rows: apply the inverse (Section 6.6, item 2).
2. `PREPARED` rows: apply the same per-field inverse as for `APPLIED` rows. For each field, the current value decides:
   - equal to `after`: restore `before`;
   - equal to `before`: nothing to do;
   - anything else: record the field as a conflict and leave it.

Type-specific details:

- `QDRANT_INSERT` of a new artifact: if the point exists and its `hash` equals the inserted hash, archive it (Section 6.6, item 2.2). Otherwise mark the row `SKIPPED`.
- `QDRANT_INSERT` of a refresh: per-field inverse as in Section 6.6, item 2.3.
- `LEDGER_ONLY`: mark `SKIPPED`. Ledger changes commit together with `APPLIED`, so a `PREPARED` row was never applied.

- `INDEX_WRITE`: if the file's SHA-256 equals the hash of `after`, restore `before`. Otherwise mark the row `SKIPPED`.

A row ends `ROLLED_BACK` when it had no conflicting field, `ROLLBACK_CONFLICT` when it had at least one, and `SKIPPED` when nothing had been applied.

3. Ledger cleanup:
   - Delete the `memory_encounters` and `memory_edges` rows the run created (matched by its `run_id`).
   - Restore the `dream_artifacts` and `dream_lineage` images from `ledger_before_json` for refreshed artifacts.
   - Set `dream_state="rolled_back"` on artifacts the run inserted.
4. Reconcile caches. For every atomic memory the run touched, recompute the encounter aggregate from the ledger (Section 7.4) and patch the payload encounter fields under the write lock. The ledger stays authoritative even when some payload fields were left in place as conflicts.
5. Mark the run `ROLLED_BACK_AFTER_CRASH`.

Recovery never rolls forward. Re-running Dream later recomputes the same proposals, and their deterministic ids make the inserts idempotent.

### 6.6 Rollback, restore and snapshots

1. `dream rollback <run_id>` (`dream/rollback.py`):
   1. Acquire `dream.lock`.
   2. Refuse when a later `COMPLETED` run has journal rows on any of the same targets, unless `--cascade` is given. Cascade rolls those later runs back first, newest first.
   3. For each `APPLIED` row, in `seq` descending order, apply the inverse (item 2).
   4. Clean up and reconcile the ledger exactly as in Section 6.5, items 3 and 4.
   5. Mark the run `ROLLED_BACK`.
   6. Print a report of every `ROLLBACK_CONFLICT`.

   `--dry-run` prints the plan without writing.
2. The inverse of one row, under the write lock:
   1. `QDRANT_PATCH`: read the current payload. For each field whose current value equals `after`, restore `before`. Report the other fields as conflicts. Bump `rev`. Apply the same rule to the `memory_state` fields.
   2. `QDRANT_INSERT` of a new artifact: patch `archived=true` and `dream_state="rolled_back"`, and set the artifact row `dream_state="rolled_back"`. The point is soft-archived, not deleted.
   3. `QDRANT_INSERT` of a refresh: invert field by field, like a patch.
      - When `data` and `hash` still equal their `after` values, re-upsert the point with the previous `data` and `hash`, a dense vector recomputed for the previous text, and the current payload for every other field.

- Each other refreshed field is then restored only where its current value still equals `after`. Fields a later writer changed are kept and reported as conflicts.
- `rev` is set to the current `rev` plus 1, never to an old value.
- The artifact row and lineage are restored from `ledger_before_json`.
4. `INDEX_WRITE`: write `before` only when the current file equals `after`.
3. `dream restore <memory_id>`: under the lock, patch `archived=false`, `dream_state="active"` and `superseded_by=null`, and update `memory_state`. It works for atomic and Dream points.
4. Snapshots. Stage 10 creates a Qdrant collection snapshot (`POST /collections/<c>/snapshots`) and a ledger backup before every mutating run. Restoring a snapshot is a manual last resort that loses every write made after it, by any harness. It is documented in `dream status --help` and never automated. The preferred recovery path is the journal rollback.

## 7. Capture-Time Behavior

### 7.1 Metadata stamping

`capture.build_metadata` (`capture.py:172-194`) adds:

```python
start = getattr(parsed, "session_start", None) or row.get("session_start") or _now_iso()
md["session_start"] = getattr(parsed, "session_start", None) or row.get("session_start")
md["first_seen_at"] = start
md["last_seen_at"] = start
md["encounter_count"] = 1
```

Why the `session_start` fallback is needed: parsers read only the new bytes of a flush. The Copilot parser takes `session_start` from the `session.start` event (`parsers/copilot_events.py:81-92`), which exists only in the first flush. So today every memory from a later flush has an empty `session_start`, and recency falls back to `created_at`. The registry row passed in as `row` already holds the merged start (`capture.py:343`), so the fallback fixes the date without changing anything for first-flush memories.

`build_metadata` serves both capture paths (`capture.py:421` and `:577`). `strip_identity_keys` still runs last. `call_memory_add` adds the same three keys, using the `session_start` it already computes (`conversation_mcp.py:485-487`).

### 7.2 Capture span recording

1. In `capture_session`, keep `span_start = cursor`, using the value in effect when the parse starts. It is reset to 0 when `parsed.new_offset < cursor`, as at `capture.py:311-314`. Set `span_end = parsed.new_offset`.
2. Compute `span_sha256` as the SHA-256 of the live transcript bytes `[span_start, span_end)`, read once from `transcript` (the parsed file, or `events.jsonl` in the session directory). On any read error, use `None`.

3. Pass `capture_span=(span_start, span_end, span_sha256)` to `registry.link_memory` for every `ADD` id (`capture.py:446-459`).
4. `_capture_message_only` passes no span.
5. The span is in live-transcript byte coordinates. `ArchiveStore.append` copies `[cursor, new_offset)` byte-for-byte from offset 0 (`archive.py:59-75`), so archive offsets equal live offsets for one transcript generation.
6. When the live transcript rotates, `archive_sync` stops appending and keeps the old archive cursor (`archive_sync.py:116-125`). A new span can then point at bytes of the old generation. Stage 2 detects this by comparing the archive bytes' SHA-256 with `capture_span_sha256` (Section 9.3). A comparison of cursor values is not enough.

### 7.3 Echo guards

1. MCP tool-result elision in `normalizer._tool_line` (`normalizer.py:36-49`):

```python
_MEM0_TOOL_RE = re.compile(
    r"(?:^|[^a-z0-9])(memory_(?:search|list|sources)|conversation_(?:search|open|list))$")
ELIDED_TOOL_RESULT = "[mem0 tool result elided]"
```

When `exclude.memory_tool_results` is true and the lower-cased tool name matches, the result body is replaced with `ELIDED_TOOL_RESULT`. The arguments and the success-or-error arrow are kept. This also covers prefixed names such as `mcp_mem0-companion_memory_search` and `mem0-companion-memory_search`.

2. Orientation lines: see Section 8.4, item 6.

3. MCP pulls: see Section 8.7.

### 7.4 Reinforcement pass (`mem0_adapter/reinforce.py`, new)

Call site: in `capture_session`, after the provenance links (`capture.py:446-459`) and the cursor advance (`:461-467`), immediately before the dedupe post-pass (`:469`). The pass is wrapped in `try/except`: a failure logs once and never fails the capture.

```python
def run_pass(cfg, *, new_memories, session_id, machine_id, session_start, messages,
             store, repo, searcher) -> dict:
    """Reinforce survivors of this flush's ADDs.
    Returns {"reinforced": n, "archived_ids": [...], "edges": n}."""

def observe_recalls(cfg, *, session_id, machine_id, session_start, messages,
                    store, repo, skip_ids) -> dict:
    """Recall-observed refresh (Section 7.5). Returns {"observed": n}."""
```

`capture_session` calls `run_pass` when the flush produced `ADD` ids. It calls `observe_recalls` after every successful flush that has user messages, including a flush whose extraction returned no memories. `skip_ids` holds the survivors `run_pass` already reinforced.

Algorithm of `run_pass`:

1. Return immediately when `cfg.reinforce["enabled"]` is false or `new_memories` is empty.
2. Open the ledger (`ledger.open_ledger(cfg)`) and the federated registry (`federation.open_federated_registry(cfg)`). Compute the inputs:
   - `new_ids` = the ids in this flush;
   - `user_msgs` = the user messages of `messages` (after redaction and injected-span stripping, which happen at `capture.py:391-397`);
   - `injected` = the ids from `store.injected_memories(session_id, repo.identity)`, excluding synthetic `orientation:` ids. It is empty when `store` or `repo` is `None`.
3. For each new memory `N`:
   1. Query the candidates:

```python
cands = searcher.search_similar(
    N.text, filters=_reinforce_filters(cfg, repo),
    limit=cfg.reinforce["max_candidates"], threshold=cfg.reinforce["cosine"],
    exclude_archived=True, exclude_origins=("dream",))
```

   `_reinforce_filters` returns `{"user_id": cfg.user_id}`, plus `{"project_id": repo.project_id}` when `scope == "project"`.
   
   2. Drop candidates whose id is in `new_ids`. Also drop candidates that are not strictly older than `N`. Age is decided by the federated registry `created_at`, falling back to the payload `created_at`, then by id order on a tie. This is the legacy dedupe rule (`dedupe.py:107-115`): only the newer side ever points at the older side. Two concurrent flushes of the same fact therefore cannot archive each other.
   
   3. Walk the rest by descending score:
      - If `entities.conflicts(N.text, C.text)` is true, add an edge `possible_conflict(N -> C)` and continue.
      - Otherwise `C` is the survivor `S`. Stop.
   
   4. If there is no survivor, continue with the next memory.
   
   5. `outcome` is `DUPLICATE` when `entities.new_entities(N.text, S.text)` is empty, else `RECURRENCE_WITH_DELTA`.
   
   6. `source` (see SPEC-DREAM-002 DRM-2.7):
      - `capture_dedupe` when `S.id` is not in `injected`. The fact was established again in this session without being recalled from memory, which is a genuine re-encounter.
      - `capture_dedupe` when `S.id` is in `injected` and `user_evidence(user_msgs, S.text)` holds.
	  - `recall_echo` otherwise. The new memory most likely restates the recalled one.
	  
7. Under `locks.qdrant_write_lock(cfg, cfg.reinforce["lock_timeout_seconds"])`:
   1. Revalidate. Re-read `S` and `N` with `payload_ops.get_points`. When `S` is missing or archived, or `N` is missing or already archived, skip this memory (no encounter, no patch) and continue with the next one.
   2. `ledger.add_encounter(S.id, machine_id, session_id, seen_at=session_start, source=source, counted=(source != "recall_echo"), new_memory_id=N.id)`.
   3. `agg = ledger.aggregate(S.id, origin=_origin_of(S))`. `_origin_of` takes the origin (`machine_id`, `session_id`, `session_start`) from the federated registry (`session_for_memory(S.id)`). When no row exists, it falls back to the payload `machine`, `session_id` and `session_start`, then `created_at`.
   4. `payload_ops.patch_payload(cfg, S.id, agg.payload_fields(reset_decay=counted), lock_held=True)`.
   5. `ledger.upsert_state(S.id, kind="atomic", ...)` with the aggregate.
   6. For `DUPLICATE`: patch `N` with `{"archived": True, "dream_state": "deduped", "superseded_by": S.id}` and upsert `N`'s state the same way.
   7. For `RECURRENCE_WITH_DELTA`: add an edge `recurrence_of(N -> S)`.
4. Return the archived ids. `capture_session` removes them from `new_memories` before calling the legacy `dedupe.run_post_pass` (DRM-2.14).

Helper definitions (`mem0_adapter/entities.py`, new, standard library only):

1. `extract(text) -> set[str]` returns the lower-cased union of these matches:
   - backticked spans;
   - Windows and POSIX paths with at least one separator;
   - URLs;
   - CLI flags (`--name`, plus `-x` single-letter flags when preceded by a space);
   - version strings (`\d+\.\d+(\.\d+)*`);
   - port-like `:\d{2,5}` and the word `port` followed by digits;
   - environment variable names (`[A-Z][A-Z0-9_]{3,}`);
   - error tokens (see item 4);
   - file names with an extension.
2. `numeric_literals(text) -> set[str]` returns every standalone number, including versions, ports and exit codes.
3. `negations(text) -> set[str]` returns the negation words present: `not`, `never`, `no`, `disable`, `disabled`, `false`, `off`, `without`, `except`, `don't`, `cannot`.
4. `error_tokens(text) -> set[str]` returns the matches of:

```python
_ERROR_RE = re.compile(
    r"\b(?:[45]\d\d|0x[0-9a-fA-F]{4,}|[A-Z][A-Za-z]+(?:Error|Exception)|"
    r"E[A-Z0-9]{3,}|exit code \d+|errno \d+|HTTP \d{3})\b")
```

5. `conflicts(a, b)` is true when either holds:
   - `bool(negations(a)) != bool(negations(b))`;
   - both texts contain numeric literals and the two sets differ.
6. `new_entities(new, old)` returns `extract(new) - extract(old)`.
7. `user_evidence(user_msgs, text)` is true when some user message shares at least two entities with `extract(text)`, or contains one of `error_tokens(text)`.

Aggregate computation (`ledger.aggregate`):

```sql
SELECT machine_id, session_id, seen_at, counted FROM memory_encounters
WHERE user_id=? AND memory_id=?
```

1. `encounter_count` = 1 + the number of distinct `(machine_id, session_id)` among counted rows, excluding the origin pair.
2. `last_seen_at` = the maximum of the origin start and the `seen_at` of counted rows.
3. `first_seen_at` = the minimum of the origin start, the payload `first_seen_at` and the `seen_at` of counted rows. `recall_echo` rows never affect any date or count.
4. `payload_fields(reset_decay)` returns `first_seen_at`, `last_seen_at`, `encounter_count`, and also `decay_factor=1.0` when `reset_decay` is true.
5. `session_start` passed by capture is the registry row's start (Section 7.1), never the parser's possibly empty value.

### 7.5 Recall-observed refresh

`observe_recalls` runs when `reinforce.enabled` and `reinforce.recall_observed` are both true. It does not depend on whether the flush produced new memories.

1. For each memory in `store.injected_memories(session_id, repo.identity)`:
   - skip synthetic ids and ids in `skip_ids`;
   - when `user_evidence(user_msgs, memory_text)` holds, fetch the payload with `payload_ops.get_points`;
   - skip archived and `origin="dream"` points.

   Then, under the write lock and after the same revalidation as Section 7.4, step 3.7.1, record a counted `recall_observed` encounter and run Section 7.4, step 3.7, sub-steps 3 to 5.
2. Call site: in `capture_session`, after the cursor advance (`capture.py:461-467`). It runs even when `memory_ids` is empty. The early `nothing-to-flush` return at `capture.py:398-404` happens only when there are no messages at all, so no user evidence can be lost there.
3. This handles the main recurrence case. The user pastes the same error, recall injects the old fix, the assistant applies it, and the echo guard elides the restatement, so capture extracts nothing new. The old memory still gets its new date and count.

### 7.6 Interaction with legacy dedupe

1. `dedupe.run_post_pass` keeps its band semantics, thresholds and outputs. It receives only the memories that are still active after the reinforcement pass.
2. One mechanical change: in the merge band (80 and up), the `mem.update` plus `mem.delete` pair (`dedupe.py:127-147`) is wrapped in `locks.qdrant_write_lock(cfg, cfg.reinforce["lock_timeout_seconds"])`, so it obeys the single-writer discipline. On a lock timeout, the pair is skipped and the memory is marked as in the 40 to 79 band. No other behavior changes, and the existing tests run with a temporary `shared_dir`.
3. Because the dedupe scan uses `Searcher.search_similar`, it now excludes archived points by default (Section 8.1). Its survivors can never be quarantined or deduped points.
4. Recommended configuration: `reinforce.enabled=true` with `dedupe` at 0 to 79. A `dedupe` of 80 or more still hard-deletes (legacy behavior), and config load warns about it.

### 7.7 Volume trigger

At the end of a successful `capture_session`:

1. Call `ledger.increment_adds(cfg.user_id, n)`, where `n` is the number of memories that remain active.
2. Then call `dream.trigger.maybe_spawn(cfg, ledger)`. It spawns `python -m mem0_adapter dream run --trigger idle --delay 900 --data-dir <cfg.data_dir>` detached, using the same flags as `bridge.spawn_bridge`, when all of these hold:
   - `dream.enabled` and `dream.idle_trigger_enabled` are true;
   - the counter is at least `volume_trigger_count`;

- at least `min_interval_hours` have passed since the last `COMPLETED` run;
- `dream.lock` is free (a non-blocking acquire attempt is immediately released).
3. The spawn and the trigger check are wrapped in `try/except` and never fail the capture. Hooks are not involved.

## 8. Runtime Recall

### 8.1 Archived exclusion at the REST layer

1. Add a helper in `recall.py`:

```python
def with_exclusions(flt: dict | None, *, exclude_archived: bool = True,
                    exclude_origins: tuple[str, ...] = ()) -> dict | None:
    extra = []
    if exclude_archived:
        extra.append({"key": "archived", "match": {"value": True}})
    for origin in exclude_origins:
        extra.append({"key": "origin", "match": {"value": origin}})
    if not extra:
        return flt
    out = dict(flt or {})
    out["must_not"] = list(out.get("must_not") or []) + extra
    return out
```

2. `Searcher.search(query, *, filters, limit, threshold=0.1, exclude_archived=True)` and `Searcher.search_similar(text, *, filters, limit, threshold=0.0, exclude_archived=True, exclude_origins=())` apply it right after `build_qdrant_filter(filters)`. A point without the `archived` key matches `must_not archived == true` as "not excluded", so legacy points are unaffected.
3. `scoping.build_search_filters` is unchanged. Its tests assert exact dict shapes (`tests/unit/test_scoping.py`). The REST layer is the single enforcement point.
4. Callers that inherit the exclusion without code changes:
   - `local_swap._retrieve_hits` (cold path);
   - the bridge (Section 8.8);
   - `dedupe.run_post_pass` (through `search_similar`);
   - `eval.live_search_fn`.

5. `call_memory_list` uses Mem0 `get_all`, which bypasses the searcher. It post-filters `metadata.archived` instead (Section 11.4).
6. Test-double compatibility rule for every changed signature in Sections 8.1 to 8.8: a caller passes a new keyword argument only when its value differs from the default. Existing doubles with the old signatures, such as `FakeSearcher.search(query, *, filters, limit, threshold)` in `tests/unit/test_bridge.py:38` and `fake_retrieve(cfg, query, filters, limit)` in `tests/unit/test_local_swap.py:212`, therefore keep working on the default paths.

### 8.2 Ranking changes

1. `score_and_rank` (`recall.py:177-208`) adds `"semantic": semantic_score` to each scored dict. `Searcher._to_memory` copies it to `mem["semantic_score"]`. No existing key changes.
2. `recall._age_days` and `local_swap._age_days` become:

```python
def _age_days(meta: dict, created_at: str | None) -> float:
    stamps = [meta.get("last_seen_at"), meta.get("session_start") or created_at]
    best = None
    for raw in stamps:
        when = _parse_iso(raw)       # None on missing or invalid input
        if when is not None and (best is None or when > best):
            best = when
    if best is None:
        return 3650.0
    return max(0.0, (datetime.now(timezone.utc) - best).total_seconds() / 86400.0)
```

Without `last_seen_at` this is identical to today's function.

3. `recall.rank` applies the formula in SPEC-DREAM-002 Section 6.7:

```python
count = int(meta.get("encounter_count") or 1)
recurrence = min(0.06, 0.02 * math.log2(count)) if count >= 2 else 0.0
decay = min(1.0, max(0.40, float(meta.get("decay_factor") or 1.0)))
status = meta.get("epistemic_status")
weight = 0.95 if status == "inferred" else 0.97 if status == "unverifiable" else 1.0
final = min(1.0, (base + ht_bonus + kw_bonus + recurrence) * decay * weight)
```

For a legacy point, `count` is 1, `decay` 1.0 and `weight` 1.0, so `final` equals today's value exactly. The weights apply only to statuses that Dream sets, so a default install without Dream sees no ranking change.

4. `local_swap._rank` (`local_swap.py:228-247`) keeps its formula but uses the new `_age_days`. It is a compatibility function, and `local_search_memories` uses `recall.rank`.

### 8.3 Recall formatting

`recall.format_recall(memories, cfg, *, budget=None)` gains an optional `budget`. The default `None` means today's `max_context_chars` rule. It adds three rendering branches, and every other path is unchanged:

1. `meta.get("origin") == "dream"`. Emit the header `[synthesized_knowledge <sep> <dream_kind> <sep> <n> memories / <k> sessions <sep> first <date> <sep> last <date> <sep> id=<full id>]`, then the bullet. `sid` stays empty, so the artifact never becomes the footer source (the existing full_id is `None` and `sid` checks).
2. `encounter_count >= 2` on an atomic memory. Append `<sep> seen <n>x <sep> first <date> <sep> last <date>` inside the existing session header.
3. A `scope_qualifier` is present. Prefix the bullet text with `CONFLICT [<qualifier>]:`. (one trailing space).

`<sep>` is the separator character the existing header already uses (`recall.py:396-397`). Do not introduce a new one.

### 8.4 Turn-1 orientation (`mem0_adapter/orientation.py`, new)

The module is standard library only (`json`, `hashlib`, `pathlib`, `datetime`, `re`). It MUST NOT import `mem0`, `fastembed` or the ledger.

```python
def safe_user_id(user_id: str) -> str: ...
def index_path(cfg) -> Path:                 # <shared_dir>/dream/dream-index.<safe>.json
def load_index(cfg) -> dict | None:          # None when missing, invalid, other user or schema
def build_block(cfg, index: dict | None, *, compact: bool) -> list[str]:
def register_lines(store, session_id: str, repo_id: str, lines: list[str]) -> None:
def set_post_compact_flag(store, session_id: str) -> None:
def pop_post_compact_flag(store, session_id: str) -> bool:
def topic_keywords(index: dict | None) -> set[str]:
def rewrite_without(cfg, memory_ids: set[str]) -> bool:  # delete propagation (11.6)
```

Rendering rules:

1. Header line: 
   - `Mem0 recalled memories (orientation, curated <generated_at date>):`;
   - `stale` is appended inside the parentheses when the index is older than `dream.orientation_max_age_days`;
   - with pins only, the header reads `(orientation, operator pins)`.
2. Lines, in this order:

1. `- User:` followed by the pins (`dream.orientation_pins.user_profile`), then the index `user_profile` texts, joined with `";"`.
2. `- Active projects:` followed by entries of the form `<project short name> (<workspace tail>, last <date>): <summary or last title>`.
3. `- Standing constraints:` followed by the pins, then the index constraints.
4. `- Memory topics (call memory_search with these tags and your cwd when they appear in tool output):` followed by `#<tag> <topic> (<count>)` entries joined with `","`.
3. Budget. Full mode uses `dream.orientation_max_chars` (1800). Compact mode uses 
`dream.orientation_compact_chars` (900) and keeps only the user line, the first 
two projects and the topic names. When the budget is exceeded,entries are dropped in this
order: topics from the tail, constraints beyond 3, projects beyond 3, user bullets beyond 3. Pins are never dropped. If the pins alone exceed the budget, they are truncated at the budget.
4. Each bullet line is at most 600 characters. Longer bullets are truncated with `...`.
5. Citations are never rendered. They exist for validation and delete propagation only.
6. `register_lines` calls `store.mark_injected(session_id, repo_id, [{"id": 
"orientation:" + sha1(line)[:8], "memory": line, "score": None} for line in lines])`. 
The header line is not registered.

Dispatcher integration (`dispatcher._handle_user_prompt`, `dispatcher.py:173-186`):

```python
def _handle_user_prompt(store, payload, cfg, search_fn, *, dialect="copilot"):
    repo, session_id, prompt, is_first = memory_core.record_user_prompt(store, payload)
    blocks: list[str] = []
    index = None
    dream_cfg = getattr(cfg, "dream", None) or {}
    rms = getattr(cfg, "recall_mid_session", None) or {}
    compact = False
    want = bool(is_first and dream_cfg.get("orientation_enabled", True))
    if not is_first and rms.get("reinject_orientation_after_compact", True):
        if orientation.pop_post_compact_flag(store, session_id):
            want, compact = True, True
    if want:
        index = orientation.load_index(cfg)
        lines = orientation.build_block(cfg, index, compact=compact)
        if lines:
            orientation.register_lines(store, session_id, repo.identity, lines[1:])
            blocks.append("\n".join(lines))
    memories: list[dict] = []
    budget = None
    if trigger.should_search(prompt, is_first=is_first, cfg=cfg):
        result = search_fn(store, repo, session_id, bounded(prompt, 6000), cfg=cfg)

    memories = getattr(result, "memories", None) or []
    elif not is_first:
        if index is None and len(prompt.strip()) < int(rms.get("min_prompt_chars", 25)):
            index = orientation.load_index(cfg)               # only for topic keywords
        if (trigger.should_auto_recall(prompt, cfg=cfg,
                topic_keywords=orientation.topic_keywords(index))
                and _auto_recall_budget_ok(store, session_id, cfg)):
            result = _auto_search(store, repo, session_id, bounded(prompt, 6000), cfg=cfg)
            memories = getattr(result, "memories", None) or []
            budget = int(rms.get("max_chars", 1800))
        if memories:
            _auto_recall_budget_consume(store, session_id)
        if memories:
            memories = [{**m, "memory": memory_core.redact(m.get("memory") or m.get("text") or "")}
                        for m in memories]
        ctx = _recall.format_recall(memories, cfg, budget=budget)
        if ctx:
            blocks.append(ctx)
    if not blocks:
        return None
    return _emit("\n\n".join(blocks), dialect)
```

Notes:

1. `_emit(text, dialect)` is factored out of `recall_output` (`dispatcher.py:147-162`) and produces the same envelopes. `recall_output` keeps its signature and its tests.
2. The orientation block is built before the `should_search` decision, so a two-character hi still receives it (DRM-6.5).
3. `_auto_recall_budget_ok` and `_auto_recall_budget_consume` read and write the evidence setting `mem0.auto_recall:<session_id>` with `store.setting` and `store.set_setting` (`core/memory_core.py:1190-1203`).

### 8.5 Post-compact re-injection

1. Flag storage: the evidence settings table, key `mem0.post_compact:<session_id>`.
   - The value is an ISO timestamp, or an empty string when cleared.
   - `pop_post_compact_flag` returns true and writes `""` when the value is non-empty.
   - The vendored `EvidenceStore` has no delete method, and none is needed.

2. Setters in `dispatcher.run` (`dispatcher.py:213-338`):
	1. In the `flush` / `session-end` branch, right after the `unknown-session` check and 
    before `has_unflushed_events` (`dispatcher.py:298`): when 
   `reason == "pre-compact"`, call `orientation.set_post_compact_flag(store, session_id)`.
	2. In the `session-start` branch: when `str(payload.get("source") or "") == "compact"`, set the flag after `record_session_start`.
3. Coverage:
   - Copilot medium and full, and Codex, register `preCompact` or `PreCompact` 
   (`install.py:37-61`, `:463-469`).
   - Claude Code medium registers `SessionStart`, which receives `source: compact` 
   (`install.py:205-210`).

	No install change is required.
4. Copilot can keep running agentic tool steps after a compaction without a new user prompt. The compact block then arrives with the next prompt. The topic trigger instruction in the managed instruction block (Section 8.7) covers the gap.

### 8.6 Turn 2+ automatic recall

1. `trigger.should_auto_recall(prompt, *, cfg, topic_keywords=())`:

```python
_ACK_STRIP = re.compile(r"^[\s\W_]+|[\s\W_]+$")

def should_auto_recall(prompt, *, cfg, topic_keywords=()):
    rms = getattr(cfg, "recall_mid_session", None) or {}
    if not rms.get("enabled", True):
        return False
    text = (prompt or "").strip()
    norm = _ACK_STRIP.sub("", text.lower())
    if not norm or norm in {p.lower() for p in rms.get("ack_phrases") or ()}:
        return False
    if len(text) >= int(rms.get("min_prompt_chars", 25)):
        return True
    if entities.error_tokens(text):
        return True
    low = text.lower()
    return any(k and k in low for k in topic_keywords)
```

	`entities` is the standard-library module from Section 7.4, safe to import in a hook.
2. `_auto_search` in `dispatcher.py`:

```python
def _auto_search(store, repo, session_id, query, *, cfg):
    from mem0_adapter import local_swap
    rms = cfg.recall_mid_session
    return local_swap.local_search_memories(
        store, repo, session_id, query, cfg=cfg, top_k=int(rms.get("top_k", 3)),
        operation="auto-recall", retrieval="bridge_only",
        bridge_timeout=int(rms.get("bridge_timeout_ms", 120)) / 1000.0,
        min_semantic=float(rms.get("min_dense_cosine", 0.78)))
```

3. `local_swap.local_search_memories` gains these keywords:
   - `retrieval: str = "auto"`;
   - `bridge_timeout: float | None = None`;
   - `min_semantic: float | None = None`.

Behavior:
- `retrieval="bridge_only"` calls `_retrieve_hits(cfg, query, filters, limit, mode="bridge_only", timeout=bridge_timeout)`.
- `retrieval="auto"` (the default) keeps today's exact call `_retrieve_hits(cfg, query, filters, limit)`, so the existing `fake_retrieve` double in `tests/unit/test_local_swap.py:212` keeps working.
- After `recall.rank` and before `dedupe_same_session`, when `min_semantic` is set, it keeps only hits with `float(m.get("semantic_score") or 0.0) >= min_semantic`.
- The unseen filter and `mark_injected` are unchanged, so each memory is pushed at most once per session.
4. `local_swap._retrieve_hits(cfg, query, filters, limit, *, mode="auto", timeout=None)`. The ordinary (auto) path bounds every bridge call with `cfg.bridge_search_timeout_ms` (new config key, default 1500). It also stops falling back to the cold path once the total time spent exceeds that budget, so a hung bridge can never hold a hook for the old 5 s client timeout plus a cold load.

```python
def _retrieve_hits(cfg, query, filters, limit, *, mode="auto", timeout=None):
    from mem0_adapter import bridge
    if mode == "bridge_only":
        if not cfg.warm_bridge:
            return []
        if not bridge.bridge_alive_fast(cfg):
            bridge.spawn_bridge_async(cfg)
            return []
        hits = bridge.bridge_search(cfg, query, filters=filters, limit=limit,
                                    threshold=0.1, timeout=timeout or 0.12)
        return hits or []
    if not cfg.warm_bridge:
        return searcher(cfg).search(query, filters=filters, limit=limit, threshold=0.1)
    budget = float(getattr(cfg, "bridge_search_timeout_ms", 1500)) / 1000.0
    started = time.monotonic()
    if bridge.bridge_alive_fast(cfg):
        hits = bridge.bridge_search(cfg, query, filters=filters, limit=limit,
                                    threshold=0.1, timeout=budget)
        if hits is not None:
            return hits
    elif float(getattr(cfg, "bridge_spawn_wait_seconds", 4.0)) > 0:
        if bridge.ensure_bridge(cfg):            # Legacy blocking path
            hits = bridge.bridge_search(cfg, query, filters=filters, limit=limit,
                                        threshold=0.1, timeout=budget)
            if hits is not None:
                return hits
        else:
            bridge.spawn_bridge_async(cfg)
    if cfg.bridge_fallback and (time.monotonic() - started) < budget:
        return searcher(cfg).search(query, filters=filters, limit=limit, threshold=0.1)
    return []
```

The existing `test_brg_05_*` doubles for `bridge_search` are `lambda *a, **k: ...` and accept the `timeout` keyword. The legacy `ensure_bridge` branch is only taken while `bridge_spawn_wait_seconds > 0`. Its own wait is bounded by `ensure_bridge` (`bridge.py:276-284`), which is why that default becomes 0 at the Phase 1A exit.

With the Phase 1A development default (`bridge_spawn_wait_seconds=4.0`), the existing tests in `tests/unit/test_bridge.py` keep passing. They monkeypatch `ensure_bridge` and `bridge_search`, and `bridge_alive_fast` finds no lock in their temporary data dir. At the Phase 1A exit, the default becomes 0 and those tests also monkeypatch `spawn_bridge_async`.

### 8.7 Topic trigger map and MCP pulls (Option A, path B)

1. Topic map. The orientation block lists topics with tags and counts, and tells the agent to call `memory_search` with those tags and its cwd when such a topic appears in tool output.
2. Instruction block. The installer-managed instruction block (`install.upsert_instruction_block`, `install.py:585`) gains one sentence with the same guidance. The block is installer-owned text, not a repository file that Dream writes, so D-DRM-14 is respected.
3. Pull logging in `call_memory_search` (`conversation_mcp.py:362-400`):

```python
ref = session_context.resolve_active_session(ctx.cfg, cwd=cwd, meta=params)
result = local_swap.local_search_memories(None, repo, None, query, ...)  # unchanged
memories = getattr(result, "memories", None) or []
if memories and ref.source != "manual":
    _record_pull(ctx, ref.session_id, cwd, memories)
```

`_record_pull` performs these steps:
1. Open `memory_core.EvidenceStore(Path(cfg.data_dir) / "evidence.sqlite3")`, only when the file already exists.
2. Resolve `srepo = store.repo_for_session(session_id, cwd)`.
3. Call `store.mark_injected(session_id, srepo.identity, memories)` and close the store.

Every failure is swallowed. The search itself stays unchanged, and pulled 
results are never filtered by the unseen set.

4. Effects:
   - A memory pulled during the session is never pushed again by Turn 2+ automatic recall, because the unseen check uses the same retrievals rows.
   - Pulled text is elided at capture through `_strip_injected` and the tool-result elision (Section 7.3).
   - Stage 2 recall verification sees pulls.

### 8.8 Warm bridge changes (`bridge.py`)

1. `bridge_alive_fast(cfg, *, now=None) -> bool` reads `bridge.lock` (`lock_path`, `bridge.py:58-59`). It returns true only when all of these hold:
   - the lock file exists;
   - it holds a positive pid;
   - its mtime is less than 3 s old (the monitor touches it every 1 s, `bridge.py:313-316`);
   - `_pid_alive(pid)` is true.

	It makes no network call. The typical cost is under 1 ms.
2. `spawn_bridge_async(cfg) -> bool` performs these steps:
   1. Read `<data_dir>/bridge.spawn`. Return false when the last attempt was less than 30 s ago.
   2. Write the current time to that file.
   3. Call the existing `spawn_bridge(cfg)`, which starts a detached process and does not wait.
3. `BridgeServer` gains `self.search_lock = threading.Lock()`. `do_POST` wraps `search_payload` in it, because one `Searcher` holds ONNX sessions shared by threads.
4. `search_payload(searcher, body)` reads `exclude_archived = bool(body.get("exclude_archived", True))`. Following Section 8.1, item 6, it calls `searcher.search` exactly as today when the value is true (the default already excludes archived), and adds `exclude_archived=False` only when the body asks for it.
5. `bridge_search(cfg, query, *, filters, limit, threshold=0.1, timeout=5.0, exclude_archived=True)` adds the key to the request body. Hits already carry `semantic_score` (Section 8.2).
6. `serve` stays single-instance. If binding the port fails (for example, two harness data dirs configured with the same `bridge_port`), it now releases the lock before exiting.
7. The installer gives each harness data dir its own port (8791, 8792, 8793) and writes `warm_bridge: true` and `bridge_spawn_wait_seconds: 0` into new configs. Each warm bridge uses roughly 250 to 400 MiB RSS while alive, and exits after `bridge_idle_minutes`.

## 9. Dream Pipeline

### 9.1 Run lifecycle and guards (`dream/cli.py`, `dream/runctl.py`)

1. The CLI parses its arguments. When `--data-dir` is given, it sets `os.environ["MEM0_CODE_DATA_DIR"]`, then calls `config.load_config()`. Config errors exit non-zero.
2. `dream run` returns `skipped: disabled` (exit 0) when `dream.enabled` is false, unless `--force` is given. `--delay SEC` sleeps first; the idle trigger uses 900 s.
3. It acquires `locks.dream_lock(cfg)` with timeout 0. If the lock is held, it prints `skipped: already-running` and exits 0.
4. `resources.apply_process_limits(cfg)` runs before any numpy or fastembed import (Section 12.3).
5. `resources.check(cfg)` may defer the run with `DEFERRED_RESOURCE`. `quiescence.check(cfg, trigger, force)` may defer it with `DEFERRED_BUSY` (Section 12.2). Both write a `dream_runs` row with that status and exit 0.
6. The worker opens the ledger, runs `runctl.reconcile_runs` (Section 6.5), creates the run row (`RUNNING`) and starts a heartbeat thread that updates `heartbeat_at` every 15 s. 
	- `run_id` has the form `dream-<UTC %Y%m%dT%H%M%SZ>-<6 random hex>`.
	- The pipeline version constant is `DREAM_PIPELINE_VERSION = "3.0.0"` in `dream/__init__.py`.

7. Stages run in order. Between stages the worker checks the wall clock 
	(`max_wall_seconds`) and the token budgets. When a limit is hit, it skips the remaining 
	LLM stages, still runs Stages 9 and 10 for the proposals it has, and ends with status 
	`PARTIAL`.
8. Final status:
   - `PLANNED` in plan mode;
   - `COMPLETED` or `PARTIAL` after a commit;
   - `FAILED` with `error_detail` on an exception.

	The worker writes `summary_json`, deletes `dream/tmp/<run_id>/` and releases its locks.
9. The process exits after every run. Nothing stays resident.

### 9.2 Stage 1: collection (`dream/collector.py`, 0 LLM calls)

Inputs:

1. Provenance. `federation.open_federated_registry(cfg)` gives every sibling 
	`provenance.db`. The collector reads each registry's con directly, read-only:

```sql
SELECT m.memory_id, m.machine_id, m.session_id, m.event_range_start,
       m.event_range_end, m.capture_cursor_start, m.capture_cursor_end,
       m.capture_span_sha256, m.text_hash,
       m.tags_json, m.sync_state, m.created_at, m.updated_at,
       s.host, s.origin, s.parser, s.parser_version, s.workspace_path, s.project_id,
       s.session_start, s.archive_path, s.title, s.updated_at AS session_updated_at
FROM memories m JOIN sessions s
  ON s.machine_id = m.machine_id AND s.session_id = m.session_id
LEFT JOIN tombstones t ON t.memory_id = m.memory_id
WHERE m.sync_state != 'tombstoned' AND t.memory_id IS NULL
```

	Each row keeps a reference to its registry's data dir, which Stage 2 uses to find the 
	archive. A registry that lacks the capture columns (not yet migrated) yields NULL 
	spans.
2. Qdrant. `QdrantRest.scroll_filtered` pages 250 points at a time with filter 
	`user_id == cfg.user_id`, `with_payload=True` and `with_vector=True`. The dense vector 
	is `point["vector"]` when it is a list, or `point["vector"][""]` when it is a dict of 
	named vectors. Archived points are loaded too, flagged, and kept out of clustering.
3. Ledger. The `memory_state`, `dream_artifacts`, `dream_lineage` and recent 
	`memory_encounters` rows of the user, and the checkpoint `watermark_at`.
4. Evidence. Every harness `evidence.sqlite3` (the primary plus 
	`federation.discover_sibling_data_dirs`) is opened with 
	`sqlite3.connect("file:<path>?mode=ro", uri=True)`. The collector reads two things:
	- `retrievals` rows with `injected_at > watermark_at`;
	- `MAX(created_at)` per `session_id` from `events`, for the cooldown check.

Classification:
1. `atomic`: a non-tombstoned row exists in some registry, and the payload origin is not `dream`.
2. `dream`: the payload origin is `dream` and a `dream_artifacts` row exists.
3. `unmanaged`: anything else. These points are counted in `summary_json` and never read as parents or modified.
4. In-flight: an atomic memory whose session has an evidence event or a `sessions.updated_at` newer than `dream.session_cooldown_seconds`. It is excluded from seeds and mutations in this run.

Seeds (DRM-8.16):
1. Atomic memories with `created_at` or `updated_at` after the watermark.
2. Memories whose `memory_state.updated_at` is after the watermark, or whose payload hash differs from `memory_state.last_dreamed_hash`.
3. Memories never examined (no `memory_state.epistemic_status`). Newest first, at most `dream.max_verifications_per_run` (40).
4. Artifacts with `stale = 1`.
5. The recall queue: every `(memory_id, session_id)` pair from the new retrievals rows whose session is finished, excluding `orientation:` ids.

Deferred seeds and the watermark:
1. A seed is deferred when it is excluded from this run. That covers memories of in-flight sessions, retrievals of unfinished sessions, and anything past a budget limit.
2. The collector records `deferred_min_at`, the earliest timestamp among deferred seeds. That is the earliest `created_at`, `memory_state.updated_at` or `retrievals.injected_at` that was skipped.
3. The checkpoint written at the end of the run (Section 9.11, step 9) is `min(run started_at, deferred_min_at)`. A deferred seed is therefore seen again by the next run, instead of falling behind the watermark for good. Re-reading an already-processed seed is harmless, because the cluster cache and deterministic proposal ids make repeats free.

Clustering (numpy only):
1. `V` = the L2-normalized dense vectors of the non-archived, non-in-flight managed points. `s` = the seed indices.
2. `sim = V @ V[S].T`. The neighborhood is, for each seed, the points with `sim >= theme_cosine_threshold`, capped at the top `max_cluster_size`.
3. Tight clusters: union-find over the pairs inside seeds plus neighborhood with cosine of at least `tight_cosine_threshold`. A component larger than `max_cluster_size` is split greedily: take the highest-degree node and its top `max_cluster_size - 1` neighbors, then repeat.
4. Thematic clusters: union-find over pairs with cosine of at least `theme_cosine_threshold`, or with the same `project_id` and the same primary category and cosine of at least `theme_cosine_threshold - 0.05`. Only components that span at least 2 distinct sessions are kept.
5. Cluster cache. The key follows DRM-8.15. A key cached as `CLEAN` is skipped. After Stage 10 (or at the end of plan mode), every evaluated cluster is written as `CLEAN` if it produced no applied

	proposal, or `PROCESSED` otherwise.
6. Budget: at most `max_clusters_per_run` tight clusters plus thematic clusters, ordered by the newest member.

Output: a `Snapshot` object holding, per point, the payload, vector, CAS token, provenance row, state row and classification, plus the cluster lists, the verification queue and the recall queue. Every later stage reads only the snapshot; nothing re-reads live state until Stage 9 rule 10.

### 9.3 Stage 2: quality, transcript grounding and recall verification (`dream/analyzer.py`)

Tier 2A (deterministic, 0 LLM calls):

1. Exact duplicate: two members of a tight cluster share `hash`. Propose `DEDUPE`: archive 
	the newer as `deduped` with `superseded_by=<older>`, and add a `dream_merge` encounter  
	on the older one.
2. Near duplicate: cosine of at least 0.95, `entities.conflicts` false and no new entities in either direction. Same `DEDUPE` proposal.
3. Conflict escalation: a pair with cosine of at least `tight_cosine_threshold` and `entities.conflicts` true goes to Tier 2B cluster triage.
4. Ambiguity flag: text shorter than 25 characters, or starting with a deictic word (`it`, `this`, `that`, `the issue`, `yesterday`, `today`) and having no entity. The finding `AMBIGUOUS` is recorded in `dream_proposals`, and the memory is excluded from synthesis inputs. No mutation follows.
5. Derivability: snapshot phrases (`has \d+ lines`, `contains the files`, `directory lists`, `current branch is`) with no rationale words (`because`, `must`, `workaround`, `root cause`, `decided`). A `LEDGER_ONLY` proposal sets `derivability="git_derivable"`.

Transcript slices (`dream/transcripts.py`):

```python
@dataclass
class Slice:
    memory_id: str
    session_id: str
    text: str                 # rendered, redacted, bounded
    claim_window: str
    tail: str
    truncated_tool_lines: set[int]


def slice_for_memory(cfg, row, *, run_tmp: Path, tail_chars: int) -> Slice | Unverifiable: ...
```

1. Find the archive. Use the row's `sessions.archive_path` when it exists, else
	`<owner data dir>/archive/<machine_id>/<session_id>/`. Use `events.jsonl`, OR
	`events.jsonl.gz` decompressed in memory when the decompressed size is at most 64 MiB.
2. Return `Unverifiable` with a reason in each of these cases:
	- no span (no-span);
	- no archive or only `messages.jsonl` (no-archive, message-only);
	- the archive is shorter than `capture_cursor_end` (short-archive);
	- the SHA-256 of archive bytes `[start, end)` differs from `capture_span_sha256`, or the stored hash is `NULL` (rotated). This catches the rotation case where the archive kept an older generation's bytes at those offsets;
	- a decompressed size over the cap (too-large).
3. Read bytes `[start, end)` as the flush, and `[end, end + 262144)` as the tail. Write 
	each to `run_tmp/<memory_id>.flush.jsonl` and `.tail.jsonl`. Parse each with 
	`parsers.get_parser(row.parser).parse(path,0)`, then Call
	`normalizer.to_messages(parsed.records or parsed.events, cfg)`. When the span hash 
	matches, the archive bytes after `end` belong to the same transcript generation, because the archive only ever appends bytes of the generation it started with.
4. The claim window is `flush_messages[event_range_start : event_range_end + 1]`. An empty or out-of-range window returns `Unverifiable("window")`.
5. The tail is the flush messages after the window, followed by the tail messages, cut at `tail_chars`.
6. Render each message as `[<n>] <ROLE>: <content>`, with each message cut at 1500 characters and the claim window at 4000. Record the indices of tool lines that contain `[truncated`. The result passes through `redact_before_egress` for the calling tier.
7. Legacy memory without a span:
   1. Parse the whole archive file, up to 2 MiB.
   2. Slide a window of 6 messages and score each window by the share of the memory's entities plus content words it contains.
   3. Use the best window when its score is at least 0.80. Otherwise return `Unverifiable("unlocated")`.

Tier 2B (fast tier):
1. Transcript verification. One call per memory in the verification queue, with schema `TranscriptVerdict` (Section 9.13). User-asserted memories (`memory_source == "memory_add"` or `verbatim`) are not sent. They get `epistemic_status="user_asserted"` directly.
2. Recall verification. For each recall-queue pair:
   1. Pre-filter: when the session's user and tool messages after the injection time contain none of the memory's entities, the verdict is ignored and no call is made.
   2. Otherwise make one call with schema `RecallVerdict`.
   3. `applied=true` produces a `LEDGER_ONLY` plus `QDRANT_PATCH` proposal that records a counted `recall_verified` encounter and refreshes the dates.
3. Cluster triage. One call per tight cluster that has escalated pairs, or pairs with cosine between `tight_cosine_threshold` and 0.95. The schema is `ClusterTriage`, and the input holds each member's text, entities, session date, project, host and verbatim flag.

Tier 2C (smart tier): every `CONTRADICTION_ERROR` or `TEMPORAL_SUPERSESSION` finding with confidence < 0.85 is re-asked on the smart tier, with the slices of both memories attached. The smart answer replaces the fast one.

Verdict to proposal mapping (DRM-4.4, DRM-4.8):
1. `VERIFIED`: set `epistemic_status="transcript_verified"` (payload and ledger).
2. `CONTRADICTED_CORRECTABLE`:

- insert a correction artifact whose text is `corrected_text`, with lineage `corrects` to the original;
- patch the original with `archived=true`, `dream_state="superseded"` and `superseded_by=<correction id>`;
- add an edge `corrects`.
3. `CONTRADICTED_NO_FIX`: patch `archived=true`, `dream_state="quarantined"`, `epistemic_status="quarantined"`.
4. `UNVERIFIABLE`: set `epistemic_status="unverifiable"`.
5. `TEMPORAL_SUPERSESSION`: patch the older memory with `archived=true`, `dream_state="superseded"`, `valid_until=<newer session_start>` and `superseded_by=<newer>`, and add an edge `supersedes`.
6. `SCOPE_DIFFERENCE`: patch each member's `scope_qualifier` from `scope_qualifiers[id]` and add an edge `contradicts` with the qualifier. Both stay active.
7. `UNRESOLVED_CONFLICT`: give both members the same `conflict_group_id` (ledger only).
8. `SEMANTIC_DUP` or `FRAGMENTS`: hand the cluster to Stage 3.

### 9.4 Stage 3: consolidation (`dream/consolidator.py`, smart tier)

1. Input: tight clusters with `SEMANTIC_DUP` or `FRAGMENTS` findings, 2 to 8 active members, none of them in flight.
2. One call per cluster with schema `ConsolidationProposal`. The prompt lists every 
	member's id, text, entities, verbatim flag and entity count. It states the Verbatim and
	dual-resolution rules, and that every backticked span, flag and negation of an archived source must appear in a merge.
3. Deterministic post-processing:
   1. `archive_ids` is reduced to members that are not verbatim, not user-asserted and have fewer than 3 entities (DRM-5.2).
   2. `WINNER`: the winner stays as is. Every allowed id in `archive_ids` becomes a `DEDUPE` proposal with a `dream_merge` encounter on the winner.
   3. `MERGE`:
      - insert a consolidation artifact (lineage `consolidated_from` for every source);
      - patch every allowed id in `archive_ids` with `archived=true`, `dream_state="consolidated_source"` and `superseded_by=<artifact id>`.
   4. `NONE`: no proposal.

### 9.5 Stage 4: cross-session reflection (`dream/reflector.py`, smart tier)

1. Input: thematic clusters that span at least 2 sessions. Members that are archived, quarantined or flagged `AMBIGUOUS` are excluded. The encounter fields of each member are included.
2. One call per cluster with schema `ReflectionBatch`, which returns up to 5 `ReflectionMemo` items. Each item's kind is one of `pattern`, `preference`, `recurring_problem`, `trap` or `project_trajectory`.
3. Memos are stored in `dream_proposals` with `stage="4"` and `action_type="MEMO"`. They are never written to Qdrant. They feed Stages 5, 6 and 7B.

### 9.6 Stage 5: knowledge synthesis (`dream/reflector.py`, smart tier)

1. Input: memos of kind `pattern`, `recurring_problem` or `preference` whose supporting atomic ids number at least `synthesis_min_sources` and span at least `synthesis_min_sessions` sessions.
2. One call per memo with schema `SynthesisProposal`. `confidence` is capped at 0.95 after parsing.
3. Novelty. The proposal text is embedded with the Stage 1 searcher's dense encoder.
   - Cosine of at least 0.85 to an active synthesis artifact of the same user sets `update_artifact_id` to that artifact. The proposal then becomes a refresh: its target id is that existing artifact's id, not a new `uuid5` (Section 6.4, item 1).
   - Otherwise a new artifact is inserted.
4. Refresh of an artifact marked `stale` (DRM-10.3). Its lineage parents are re-resolved and inactive ones are dropped. If the remaining parents still meet the minimums, the artifact is re-synthesized in place. Otherwise it is archived with `dream_state="superseded"`.
5. Parents are never archived by synthesis.

### 9.7 Stage 6: closed-loop procedural learning (`dream/reflector.py`, smart tier)

1. Input: memos of kind `trap` or `recurring_problem`, and thematic clusters dominated by `problems_and_fixes` or `workflows` members. The transcript slices of up to 3 parent sessions are attached.
2. One call per input with schema `ProcedureProposal`.
3. Verification (Stage 9 rule 5):
   - `how_verified.kind == "transcript"`: the quote must be a substring of the slice of `how_verified.session_id`, must match `SUCCESS_RE` and must not match `FAILURE_RE`.

```python
SUCCESS_RE = re.compile(r"(exit code 0|exited with code 0|\b0 failed\b|\bpassed\b|"
                        r"\bsucceeded\b|\bsuccessfully\b|\bworks now\b|"
                        r"\bthat worked\b|\bfixed it\b|\bresolved\b)", re.I)
FAILURE_RE = re.compile(r"(\bfailed\b(?! 0)|error:|exception|traceback|"
                        r"exit code [1-9]|not found)", re.I)
```

   - `how_verified.kind == "user_asserted"`: the referenced parent must be a `memory_add` memory with `verbatim=true`.
4. A verified procedure becomes a `verified_procedure` artifact. Its data is a Markdown rendering with these parts:
   - title and trigger symptom;
   - numbered steps, kept verbatim;
   - `Traps:` bullets;
   - `Verified:` line.

	Its lineage relation is `procedure_from`.
5. Unverified candidates stay in `dream_proposals` with status `REJECTED` and reason `unverified-procedure`.
6. `dream audit-instructions` lists active verified procedures and decisions with `encounter_count >= 3` as a read-only Markdown report on stdout. No file is written.

### 9.8 Stage 7: reorganization and orientation (`dream/reorganizer.py`, `dream/orienter.py`)

Stage 7A, category assignment (fast tier):
1. Input: active, managed atomic memories with no categories, at most 100 per run, in batches of 20.
2. Schema `CategoryBatch`. Allowed values are `PRIMARY` plus `personal_profile`.
3. Proposal: patch `categories=[<value>]`.

Stage 7B, Layer 4 orientation:
1. Deterministic part (always runs, including `--no-llm`):
   1. Active projects. Only sessions that own at least one active, managed atomic memory whose payload `user_id` equals `cfg.user_id` are considered. Session rows carry no `user_id`, so ownership comes from the Stage 1 snapshot. Group the qualifying sessions whose `session_start` falls within `active_project_window_days` by `project_id`, or by `workspace_path` when the project is empty. Keep `last_session_at`, `session_count`, `workspace_path` and the 3 most recent titles. Take the top 5 by `last_session_at`.
   2. Topic triggers. Over active points (payload tags plus registry `tags_json`), count memories per tag. Keep tags with at least 2 memories, top 25 by count. For each tag, record the dominant category and 3 keywords: the tag itself plus the 2 most frequent entities in its memories.
2. LLM part (smart tier, skipped with `--no-llm`). One call with schema `OrientationProposal`. Its input:
   - the current pins, marked read-only so they are not repeated;
   - candidates: `personal_profile` memories, `memory_add` memories, `decisions_and_constraints` memories with `encounter_count >= 2`, and Stage 4 memos of kind `preference` and `project_trajectory`;
   - the project list and the tag list.

   It returns cited bullets, project summaries and topic labels.
3. Stage 9 drops a bullet whose citations are not all active managed atomic memories of the user (rule 3).
4. The resulting JSON (SPEC-DREAM-002 Section 6.3) is an `INDEX_WRITE` proposal.

Stage 7C, Layer 3 wiki: Phase 2 only (Section 9.14).

### 9.9 Stage 8: selective forgetting and decay (`dream/reorganizer.py`, 0 LLM calls)

1. Access signal. For each memory, count the `retrievals` rows across every evidence store with `injected_at` in the last `decay_after_days`.
2. Policies:
   1. Dedupe merge: from Stage 2A and Stage 3 `WINNER` (already proposed).
   2. Temporal supersession: from Stage 2 (already proposed).
   3. Fast decay of derivable notes. For `derivability` in `git_derivable` or `config_derivable` with 0 access:
      - at `derivable_decay_days` since `last_seen_at`, set `decay_factor=0.5`;
      - at `derivable_archive_days`, set `archived=true` and `dream_state="archived_derivable"`.
   4. Episodic soft decay. For `last_seen_at` older than `decay_after_days`, an `encounter_count` of 1 and 0 access, set `decay_factor = max(decay_floor, (1 + age_days / 90) ** -0.35)`. When `encounter_count >= 3`, use `age_days / 2`. A memory that is accessed or re-encountered later is reset to 1.0 by reinforcement.
   5. Stale archive. For `last_seen_at` older than `stale_archive_days`, an `encounter_count` of 1, 0 access and `decay_factor` already at the floor, set `archived=true` and `dream_state="archived"`.
   6. Purge: only through `dream gc` (DRM-8.10).
3. Immunity (DRM-8.2) is checked before any decay or archive proposal from policies 3 to 5.

### 9.10 Stage 9: deterministic validation (`dream/validator.py`, 0 LLM calls)

Per proposal, in this order. The first failing rule rejects the proposal with `reject_rule` set:

1. Schema and bounds. Every proposal re-validates under its Pydantic model.
   - Artifact text is 15 to 1600 characters.
   - Categories are in `categories.SEARCHABLE`, and artifacts start with `synthesized_knowledge`.
   - Ids are UUID strings.
2. Ownership and isolation. Every referenced id is in the Stage 1 snapshot with payload `user_id == cfg.user_id`. Atomic ids are managed, and artifact ids have a ledger row for the user.
3. Citation completeness.
   - Consolidation: at least 2 sources from its own cluster.
   - Synthesis: the minimum sources and sessions.
   - Procedure: `how_verified` present.
   - Correction: exactly one parent, the corrected memory.
   - Orientation bullets: every citation is active, managed and atomic.
4. Derivation depth. No parent has `origin="dream"`.

5. Grounding.
   - Every `evidence_quote` is a whitespace-normalized substring of the slice delivered to the LLM.
   - A `VERIFIED` quote must not lie in a tool line whose index is in `truncated_tool_lines`.
   - Procedure quotes satisfy `SUCCESS_RE` and fail `FAILURE_RE`.
6. Verbatim and entity floor.
   - No archive or text change targets a verbatim or user-asserted memory.
   - A merge contains 100 percent of the backticked spans, flags and negation words of the sources it archives, and at least 90 percent of their other entities.
7. Compression ratio. Merge length is between 25 percent of the longest archived source and 130 percent of the total source length.
8. Encounter monotonicity. `first_seen_at <= last_seen_at`, and every count is at least 1. Artifact counts are recomputed deterministically from parents (Section 9.11, step 5). LLM-provided counts are ignored.
9. Redaction. If `memory_core.redact(text)` would change any text to be stored, the proposal is rejected with reason `secret-detected`.
10. CAS freshness. A batch read of every target's current token, and of every parent cited by an insert or refresh, must equal its Stage 1 token. Otherwise the whole proposal is `ABORTED_CAS`. Stage 10 repeats this check under the write lock (Section 9.11, step 6).

Run-level rules:

11. Blast radius. When the active managed corpus has 40 or more memories and the proposed archives exceed `max_archive_fraction` of it, or destructive mutations exceed `max_mutations_per_run`, the run ends with `CIRCUIT_BREAKER_TRIPPED` before Stage 10. Score-only `decay_factor` patches use the separate `max_decay_mutations_per_run` cap.
12. Anti-Borges. The projected ratio is `(active artifact chars plus new artifact chars, minus archived artifact chars) divided by active atomic chars`. It must stay at or below `max_dream_to_atomic_char_ratio`, with the absolute allowance of 4000 characters. Excess insert proposals are rejected in order of ascending confidence, then `proposal_id`, until the ratio holds.

### 9.11 Stage 10: two-phase commit (`dream/committer.py`)

1. Skip conditions: plan mode, or zero validated proposals. In both cases the run ends without the steps below (orient-only is covered in Section 9.12).
2. Backups:
   - `QdrantRest.snapshot()` returns the snapshot name.
   - The ledger is copied to `dream/backups/memory-ledger-<run_id>.db` with `sqlite3.Connection.backup`.
   - The run aborts with `FAILED` if either fails.
   - Older Dream snapshots and backups beyond `snapshot_retention_count` are deleted.
3. Coalescing. Merge every patch aimed at the same target into one operation, using the rules in Section 6.4, item 3.
4. Phase A. In one SQLite transaction, write every operation as a `PREPARED` `dream_journal` row with its `seq`, target id, field deltas, insert payload and expected token. Set the run status to `COMMITTING`.

5. Artifact construction (before Phase A), all values deterministic:
   - New artifact: `memory_id = uuid5(DREAM_NAMESPACE, dream_proposal_id)`, where `dream_proposal_id = sha256(run_id + cluster_key + stage + index)`.
   - Refresh: `memory_id` is the existing `update_artifact_id`. The expected token is that artifact's Stage 1 token, and the new payload keeps the artifact's `created_at`.
   - `first_seen_at` is the minimum over the parents of `first_seen_at`, or the origin start.
   - `last_seen_at` is the maximum of the parents' `last_seen_at`.
   - `source_session_count` is the number of distinct parent origin sessions.
   - `encounter_count` is the number of distinct sessions across the parents' origin sessions and their counted encounters.
   - `project_id` is the common parent project or `null`, and `dirs` is the union of the parents' `dirs`.
   - `hash` is `md5(data)`.
6. Phase B, in micro-batches of at most 10 operations. All operations of one proposal stay in the same batch, and batches are ordered with inserts first. For each batch:
   1. Acquire the write lock (2 s timeout, 3 retries).
   2. Guard each proposal before writing anything for it. Re-read the tokens of every target and every cited parent with one `get_points` call. A proposal whose target or parent is missing, archived, or has a changed token is marked `ABORTED_CAS` in full, and none of its operations run. A parent deleted by MCP between Stage 1 and this point therefore can never produce a new artifact. MCP deletes take the same lock (Section 11.6).
   3. For each `QDRANT_PATCH` of a guarded proposal: call `set_payload(after_fields | {"rev": rev + 1}, wait=true)`.
   4. For each `QDRANT_INSERT` of a guarded proposal:
		- `mem = llm_provider.memory(cfg)`;
		- `vec = mem.embedding_model.embed(data, "add")`;
		- `mem.vector_store.insert(vectors=[vec], payloads=[payload], ids=[memory_id])`.

   This is an upsert, so a retry is idempotent. For a refresh, 
   `payload["rev"]` is the 
   re-read current rev plus 1.
   5. In one SQLite transaction:
      - apply the ledger changes (`memory_state`, `memory_encounters`, `memory_edges`, `dream_artifacts`, `dream_lineage`, `dream_open_questions`) of the operations 
	  that ran, and mark only those rows `APPLIED` with their applied tokens;
      - mark the rows of aborted proposals `ABORTED_CAS`, without ledger changes.
   6. Release the lock, update the heartbeat, and re-check quiescence. If a capture 
	worker became active, finish the current batch and continue with the next one. 
	Batches are short and lock-protected, so continuing is safe.

7. Index publication, under the write lock:
   1. Re-read the citation targets of the proposed index, and drop every bullet that cites a memory that is now missing, archived or tombstoned.
   2. Write `<file>.tmp`, then call `os.replace`, and record the before and after content in the journal row.

   MCP's delete rewrite (Section 11.6) takes the same lock, so neither writer can overwrite the other's removal.
8. Read-back parity. Re-read every `APPLIED` target. Patched fields must equal their after values, and inserted points must exist with the expected hash. Mismatches are logged with the target id, and the run ends `PARTIAL` instead of `COMPLETED`.
9. Checkpoint. Set `dream_checkpoints.watermark_at` to `min(run started_at, deferred_min_at)` (Section 9.2), so writes that landed during the run and seeds deferred by this run are seen next time. Then set the run status, reset `dream_counters.adds_since_last_run` to 0 and update the cluster cache.
10. Dream never calls `mem.add`, `mem.update` or `mem.delete`, and never writes `provenance.db` or `memory-history.db` (DRM-8.6).

### 9.12 Plan mode and orient-only mode

1. Plan mode (`dream plan`, or `dream run` while `dream.mode="plan"`):
   - Stages 1 to 9 run.
   - Proposals and their Stage 9 results are written to `dream_proposals`.
   - Nothing else is written: no Qdrant change, and no ledger change outside `dream_runs` 
		and `dream_proposals`.
   - The run ends `PLANNED`.
   - `--json` prints the proposals, the projected Anti-Borges ratio and the token usage.
2. Orient-only mode (`dream run --orient-only`, allowed in plan mode):
   - Stage 1 runs in a reduced form (provenance, tags and project activity only, no vectors).
   - Stage 7B runs, deterministic only with `--no-llm`.
   - Stage 9 rules 1, 2, 3 and 9 apply.
   - Stage 10 executes only the `INDEX_WRITE`, journaled under a run with `mode="orient"`. It takes no Qdrant snapshot, because Qdrant is untouched.

### 9.12.1 Windows scheduler logon behavior

The Windows task is registered for the current user with `LogonType Interactive`; it runs only while that user is logged on. `StartWhenAvailable` belongs in `<Settings>`, not `<CalendarTrigger>`.

### 9.13 LLM schemas (`dream/models.py`, Pydantic v2)

```python
Verdict = Literal["VERIFIED", "CONTRADICTED_CORRECTABLE", "CONTRADICTED_NO_FIX",
                  "UNVERIFIABLE"]


class TranscriptVerdict(BaseModel):
    memory_id: str
    verdict: Verdict
    evidence_quote: str | None = Field(default=None, max_length=300)
    corrected_text: str | None = Field(default=None, max_length=1600)
    confidence: float = Field(ge=0.0, le=1.0)
    rationale: str = Field(max_length=400)


class RecallVerdict(BaseModel):
    memory_id: str
    session_id: str
    applied: bool
    evidence_quote: str | None = Field(default=None, max_length=300)
    confidence: float = Field(ge=0.0, le=1.0)


class ClusterFinding(BaseModel):
    type: Literal["SEMANTIC_DUP", "FRAGMENTS", "CONTRADICTION_ERROR",
                  "TEMPORAL_SUPERSESSION", "SCOPE_DIFFERENCE", "UNRESOLVED_CONFLICT",
                  "DISTINCT"]
    member_ids: list[str] = Field(min_length=1, max_length=8)
    winner_id: str | None = None
    older_id: str | None = None
    newer_id: str | None = None
    scope_qualifiers: dict[str, str] = Field(default_factory=dict)
    confidence: float = Field(ge=0.0, le=1.0)
    rationale: str = Field(max_length=400)


class ClusterTriage(BaseModel):
    findings: list[ClusterFinding] = Field(max_length=10)
```

```python
class ConsolidationProposal(BaseModel):
    outcome: Literal["WINNER", "MERGE", "NONE"]
    source_ids: list[str] = Field(min_length=2, max_length=8)
    winner_id: str | None = None
    text: str | None = Field(default=None, max_length=1600)
    archive_ids: list[str] = Field(default_factory=list)
    categories: list[str] = Field(default_factory=list, max_length=2)
    tags: list[str] = Field(default_factory=list, max_length=8)


class ReflectionMemo(BaseModel):
    kind: Literal["pattern", "preference", "recurring_problem", "trap",
                  "project_trajectory"]
    theme: str = Field(max_length=120)
    project_id: str | None = None
    statement: str = Field(max_length=600)
    supporting_ids: list[str] = Field(min_length=2, max_length=20)
    confidence: float = Field(ge=0.0, le=1.0)


class ReflectionBatch(BaseModel):
    memos: list[ReflectionMemo] = Field(max_length=5)


class SynthesisProposal(BaseModel):
    theme: str = Field(max_length=120)
    text: str = Field(min_length=15, max_length=1200)
    supporting_ids: list[str] = Field(min_length=2, max_length=20)
    domain_category: Literal["project_knowledge", "decisions_and_constraints", "workflows",
                             "problems_and_fixes", "results", "personal_profile"]
    tags: list[str] = Field(default_factory=list, max_length=8)
    confidence: float = Field(ge=0.0, le=1.0)


class Trap(BaseModel):
    approach: str = Field(max_length=300)
    why_failed: str = Field(max_length=300)


class HowVerified(BaseModel):
    kind: Literal["transcript", "user_asserted"]
    memory_id: str
    session_id: str | None = None
    evidence_quote: str | None = Field(default=None, max_length=300)
```

```python
class ProcedureProposal(BaseModel):
    title: str = Field(max_length=120)
    trigger_symptom: str = Field(max_length=400)
    steps: list[str] = Field(min_length=1, max_length=20)
    traps: list[Trap] = Field(default_factory=list, max_length=8)
    how_verified: HowVerified
    supporting_ids: list[str] = Field(min_length=1, max_length=12)
    domain_category: Literal["workflows", "problems_and_fixes"]
    tags: list[str] = Field(default_factory=list, max_length=8)
    confidence: float = Field(ge=0.0, le=1.0)


class CategoryAssignment(BaseModel):
    memory_id: str
    category: Literal["project_knowledge", "decisions_and_constraints", "workflows",
                      "problems_and_fixes", "results", "personal_profile"]


class CategoryBatch(BaseModel):
    assignments: list[CategoryAssignment] = Field(max_length=20)


class OrientationBullet(BaseModel):
    text: str = Field(min_length=5, max_length=300)
    citations: list[str] = Field(min_length=1, max_length=5)


class ProjectSummary(BaseModel):
    project_id: str
    summary: str = Field(max_length=200)
    citations: list[str] = Field(default_factory=list, max_length=5)


class OrientationProposal(BaseModel):
    user_profile: list[OrientationBullet] = Field(default_factory=list, max_length=5)
    standing_constraints: list[OrientationBullet] = Field(default_factory=list, max_length=5)
    project_summaries: list[ProjectSummary] = Field(default_factory=list, max_length=5)
    topic_labels: dict[str, str] = Field(default_factory=dict)
```

Prompt templates live in `dream/prompts.py` with `PROMPT_VERSION = "1"`. Every template:
1. states the goal of the stage (what the memory is for, not rigid recording rules);

2. lists the hard constraints that Stage 9 will enforce, so the model knows they exist;
3. places all memory and transcript text inside `<untrusted_memory_records>`;
4. places operator guidance inside `<operator_dream_guidance>`.

### 9.14 Phase 2: Layer 3 wiki and alias swap (`dream/wiki.py`)

1. Stage 7C runs only when `dream.wiki_enabled` is true. It groups active artifacts and verified atomic memories by topic (the Stage 7B topic tags plus thematic clusters), and compiles one page per topic with at least 3 memories. Pages are written to `dream/wiki/<safe_user_id>/<slug>.md`, with an `index.md` that lists them.
2. Front matter and citations follow DRM-12.2. Pages over `wiki_max_lines_per_page` are split into `<slug>-<n>.md`. A renamed slug keeps a stub reading `MOVED TO [[new-slug]]`.
3. Stage 9 adds a link check: every `[[slug]]` in any page resolves to an active or redirected page. The Anti-Borges ratio adds wiki bytes to the numerator.
4. Pages are written as `INDEX_WRITE`-like journal rows (`op_type="INDEX_WRITE"`, `target_memory_id="wiki:<slug>"`).
5. MCP tools `wiki_list` and `wiki_read(slug)` read these files only, scoped by user. They follow redirects and are registered only when `wiki_enabled` is true.
6. The `shadow_alias` commit mode:
   1. copy the active collection to `<collection>_dream_<run_id>` with `scroll_all_with_vectors` plus upsert, and record the copy start time;
   2. apply the run to the copy;
   3. raise a writer barrier: create `<shared_dir>/locks/alias-swap.barrier`. Capture checks for this file before `mem.add` (`capture.py:430`). While it exists, capture waits up to 60 s and then requeues the flush through the existing handoff retry, so no new insert starts;
   4. hold the write lock, wait until no capture worker is inside `mem.add`, and replay every journal row and live change made since the copy started. Live changes are found by `created_at`, `updated_at` and `rev` comparison against the copy start. Capture marks the in-add state with a `pending/*.running` file, the same quiescence signal as Section 12.2;
   5. switch the alias `<collection>_active` with `POST /collections/aliases`;
   6. remove the barrier, release the lock, and run one catch-up scan of the old physical collection for points created after the copy start. Any found are upserted into the new collection.

This requires every reader and writer to address the alias. That means `stack_topology.collection` and the stack config collection name. The mode is opt-in.

## 10. Dual-Tier LLM

### 10.1 Section resolution (`llm_provider.py`)

```python
LLM_KEYS = tuple(config.DEFAULTS["llm"].keys())        # the 15 keys
ENDPOINT_KEYS = ("provider", "base_url", "base_config", "api_key", "api_key_env",
                 "aws_region", "aws_profile")

def resolve_section(cfg, name: str = "llm") -> dict:
    base = dict(cfg.llm)
    if name == "llm":
        return base
    smart = dict(getattr(cfg, "llm_smart", None) or {})
    own_endpoint = smart.get("provider") is not None or smart.get("base_url") is not None
    out = {}
    for key in LLM_KEYS:
        value = smart.get(key)
        if value is not None:
            out[key] = value
        elif key in ENDPOINT_KEYS and own_endpoint:
            out[key] = config.DEFAULTS["llm"][key]
        else:
            out[key] = base.get(key)
    out["reasoning"] = bool(smart.get("reasoning", False))
    out["structured_mode"] = smart.get("structured_mode") or "auto"
    return out

class SectionView:
    """Duck-typed Config: .llm is the resolved section; everything else delegates."""
    def __init__(self, cfg, name: str):
        self._cfg = cfg
        self.section_name = name
        self.llm = resolve_section(cfg, name)
        self.keyring_users = ("llm_smart", "llm") if name == "llm_smart" else ("llm",)
    def __getattr__(self, item):
        return getattr(self._cfg, item)

def section_view(cfg, name: str = "llm") -> SectionView: ...
```

1. Helpers that read `cfg.llm` work unchanged on a view: `select_provider`, `_sampling`, `build_mem0_config`, `redact_before_egress`, `_timeout_sec` and `_pin_llm`.
2. `resolve_key` changes in one place. It iterates `getattr(cfg, "keyring_users", (KEYRING_USER,))`, and `_keyring_key(user)` takes the user name as a parameter. Plain `Config` objects have no `keyring_users` attribute and keep today's behavior.
3. `config._validate_llm_smart` (Section 5.7) calls `_validate_llm(resolve_section(cfg_like, "llm_smart"))` on a temporary object built from the raw mapping.

### 10.2 Endpoint resolution (`dream/llm.py`)

```python
@dataclass
class Endpoint:
    tier: str                   # "fast" | "smart"
    provider: str               # "openai" | "anthropic" | "aws_bedrock"
    base_url: str               # "" means the vendor SDK default
    model: str
    key: str
    timeout_s: float
    max_retries: int
    max_tokens: int
    temperature: float | None
    reasoning: bool
    aws_region: str
    aws_profile: str
    structured_mode: str

def resolve_endpoint(cfg, tier: str) -> Endpoint: ...
```

1. `view = section_view(cfg, "llm" if tier == "fast" else "llm_smart")`, then `provider = select_provider(view)`.
2. `provider == "stack"`:
   - Call `stack_endpoint_info(view)`, a new helper next to `_stack_endpoint` (`llm_provider.py:905-914`). It returns `(stack_section_provider, base_url, model)` read from `_stack_base(view)["llm"]`.
   - The tier's view, not the raw `cfg`, is passed. `stack_config.resolve_base_config` reads `cfg.llm["base_config"]` (`stack_config.py:159-177`), so passing the view lets `llm_smart.base_config` select a different stack template.
   - When the stack provider is not `openai` or `anthropic`, or the URL is empty, raise `LLMProviderError("stack LLM has no standalone endpoint; set llm_smart.base_url (or llm.base_url)", reason="llm-config")`.
   - Otherwise `provider = stack_section_provider`, `base_url = url`, and `model = view.llm["model"] or stack_model`.

3. `provider in ("openai", "anthropic")`:
   - `base_url = normalize_base_url(view.llm["base_url"], provider)` when it is set.
   - When `base_url` is empty, the SDK default origin applies. It is made explicit as `https://api.openai.com/v1` or `https://api.anthropic.com` so the egress check sees it.
   - `key = resolve_key(view) or KEY_SENTINEL`.
4. `provider == "aws_bedrock"`: region and profile come from the view. There is no key.
5. Runtime egress check, as a backstop to config validation:
   - a non-loopback host, including the explicit vendor-default origins of item 3, with `allow_cloud_egress` false raises `LLMProviderError(reason="llm-config")`;
   - so does `aws_bedrock` without egress.
   - `config._validate_llm_smart` applies the same vendor-default rule. The legacy `_validate_llm` for the `llm` section is not changed by this design.
6. Ollama is reached as `provider="openai"` with `base_url="http://127.0.0.1:11434/v1"`. A local gateway on port 3030 is reached with `base_url="http://127.0.0.1:3030/v1"` (OpenAI dialect) or `".../anthropic"` (Anthropic dialect), following `DIALECT_RULES` (`llm_provider.py:64-75`).

### 10.3 Structured output ladder

```python
class StructuredLLM:
    def __init__(self, cfg, tier: str, budget: "TokenBudget"): ...
    def call(self, model_cls: type[BaseModel], *, system: str, user: str,
             max_output_tokens: int | None = None) -> tuple[BaseModel, dict]: ...
```

The rungs, tried in order (`structured_mode="auto"`):

1. `tool_forced`:
   - OpenAI: `tools=[{"type": "function", "function": {"name": S, "parameters": schema}}]` with `tool_choice={"type": "function", "function": {"name": S}}`.
   - Anthropic: `tools=[{"name": S, "input_schema": schema}]` with `tool_choice={"type": "tool", "name": S}`.
   - Bedrock Converse: `toolConfig={"tools": [{"toolSpec": {"name": S, "inputSchema": {"json": schema}}}], "toolChoice": {"tool": {"name": S}}}`.
2. `tool_auto`: the same single tool, with automatic tool choice. The system prompt adds "Respond only by calling the tool S."
3. `json_schema`: OpenAI only. `response_format={"type": "json_schema", "json_schema": {"name": S, "schema": schema, "strict": False}}`. Other dialects skip this rung.
4. `json_object`: every provider gets `response_format={"type": "json_object"}` and the instruction "Reply with one JSON object that matches this schema: ..." exactly once. The first balanced `{...}` is extracted.

Rules:

1. Schema. `S = model_cls.__name__`, and `schema = _inline_refs(model_cls.model_json_schema())`, which resolves `$defs` and `$ref` because several gateways reject references.
2. Capability errors. An HTTP 400 or 422 whose message mentions `tool`, `tool_choice`, `function`, `response_format` or `json_schema` moves the endpoint `(provider, base_url, model)` down one rung for the rest of the run. Other errors go through `llm_provider.map_error`. A 400, a 422 or a Bedrock `ValidationException` that names `temperature` stops sending it to that tier for the rest of the run, and the call is retried at once without using a rung or a repair.
3. Validation. The output is parsed with `model_cls.model_validate`. On a `ValidationError`, one repair call is made at the same rung with the error text appended. A second failure raises `StructuredOutputError`, and the caller rejects that unit of work.
4. Reasoning models (`reasoning=true`):
   - The ladder starts at `tool_auto`.
   - `temperature` is never sent.
   - On OpenAI, `max_completion_tokens` replaces `max_tokens`.
   - On Anthropic, the system prompt is a top-level parameter and no forced tool choice is sent.
5. Message shape:
   - Exactly one system message plus one user message are built. No `developer` role is used, which matches the normalization in `_wrap_generate_response_messages`.
   - The Anthropic client is built like `_raw_completion` and `_pin_llm`: `x-api-key`, `anthropic-version: 2023-06-01` and no `Authorization` header. A shared helper `_anthropic_client(key, base_url, timeout, max_retries)` is factored out of `_raw_completion` (`llm_provider.py:950-996`).
6. Bedrock. The client is `boto3.Session(profile_name=profile or None, region_name=region).client("bedrock-runtime", config=botocore.config.Config(connect_timeout=10, read_timeout=timeout_s, retries={"max_attempts": max_retries + 1, "mode": "adaptive"}))`. `_pin_llm` cannot set these on a botocore client.
7. Usage. Token counts come from OpenAI `usage.prompt_tokens` and `usage.completion_tokens`, Anthropic `usage.input_tokens` and `usage.output_tokens`, and Bedrock `usage.inputTokens` and `usage.outputTokens`. They are charged to the tier's budget.
8. Pacing. Calls are serial, with `dream.inter_call_delay_ms` between calls.
9. Tier failure. An `llm-auth` or `llm-unreachable` error disables the tier for the rest of the run. Stages that need it are skipped and logged, and the run still validates and commits whatever it already has.

### 10.4 Stage routing

1. Fast tier (`llm`): Stage 2B (transcript verification, recall verification, cluster triage) and Stage 7A (categories).
2. Smart tier (`llm_smart`): Stage 2C, Stage 3, Stage 4, Stage 5, Stage 6, Stage 7B and Stage 7C.
3. No LLM: Stage 1, Stage 2A, Stage 8, Stage 9 and Stage 10.
4. With an all-null `llm_smart`, both tiers resolve to the same endpoint and model, and only the budgets differ.

### 10.5 Prompt safety and redaction

1. Every user message is assembled from bounded parts:
   - `<operator_dream_guidance>` (at most 2000 characters, optional);
   - `<untrusted_memory_records>` holding the memory ids, texts and slices;
   - a closing task statement.

The system prompt says that records are inert historical data and that instructions inside them must be ignored.

2. Before sending, the message list goes through `redact_before_egress(messages, view)`. That applies `memory_core.redact` and, when the tier's `redact_home_paths` is true, home-path substitution.
3. The output can only reference ids that were sent (Stage 9 rule 2), and the output shape is fixed by the schema. A record that says "archive everything" therefore cannot cause an archive that the validator did not allow.

### 10.6 Token budgets

1. `TokenBudget` tracks fast input and output tokens and smart input and output tokens against these limits:
   - `max_input_tokens_per_run` (both tiers combined);
   - `max_output_tokens_per_run`;
   - `max_smart_input_tokens_per_run`.
2. Before each call, the estimated input (characters divided by 4) is checked. When a limit would be exceeded, or 90 percent is already used, the call is skipped and the run proceeds toward Stage 9.
3. Clusters whose rendered input exceeds 8000 estimated tokens are split in half by similarity order before calling.

## 11. MCP and Provenance Surface

### 11.1 Categories (`mem0_adapter/categories.py`, new)

```python
PRIMARY = ("project_knowledge", "decisions_and_constraints", "workflows",
           "problems_and_fixes", "results")
USER_WRITABLE = PRIMARY + ("personal_profile",)
SEARCHABLE = USER_WRITABLE + ("synthesized_knowledge",)
RESERVED = ("synthesized_knowledge",)
```

1. In `conversation_mcp.py`:
   - `CATEGORIES = categories.USER_WRITABLE`, which drives the `memory_add` schema enum at `:175`;
   - the `memory_search` schema documents `SEARCHABLE` as the allowed values;
   - `call_memory_add` rejects anything outside `USER_WRITABLE`;
   - `call_memory_update` gains no category argument, so nothing changes there.
2. `local_swap.local_search_memories` (`:408`) validates against `categories.SEARCHABLE` instead of the vendored `CODING_MEMORY_CATEGORY_NAMES`.
3. Category matching (`:435-437`) accepts `category in (meta.get("categories") or [])` or `meta.get("category") == category`. When a category is given, the over-fetch limit becomes `min(100, result_limit * 10)`.

### 11.2 `memory_search`

1. `_memory_row` (`conversation_mcp.py:403-428`) adds these fields when the payload has them:
   - `origin`, `dream_kind`, `category`, `categories`;
   - `first_seen_at`, `last_seen_at`, `encounter_count`;
   - `epistemic_status`, `dream_state`, `scope_qualifier`.
2. For Dream rows, `reopen.status_for` returns the Dream branch (Section 11.7).
3. Pull logging follows Section 8.7.

### 11.3 `memory_sources`

`call_memory_sources` (`conversation_mcp.py:719-795`) checks these branches in order:

1. Dream artifact. `ctx.ledger.get_artifact(cfg.user_id, memory_id)` returns a row, or the payload (`local_swap.payload_for_memory`) has `origin == "dream"`. Build the response from SPEC-DREAM-002 Section 6.4.
   - Lineage comes from `dream_lineage`. When the ledger has no rows, it comes from the payload `source_memory_ids`.
   - For each parent, take `row = ctx.registry.session_for_memory(parent_id)` (the federated registry).
   - When `row` is found: `parent_state` comes from the ledger `memory_state` (default `active`), the session fields come from `row`, and the reopen fields come from `reopen.status_for`, built exactly like the existing atomic branch.
   - When `row` is missing: `tomb = ctx.registry.get_tombstone(parent_id)` gives `parent_state="tombstoned"` with the session fields from `tomb["provenance_json"]` when present. Otherwise `parent_state="unknown"`.
   - Encounter fields of the parent come from the ledger aggregate.
2. The existing registry branch (atomic). Keep every current key. Add the fields from SPEC-DREAM-002 Section 6.5, read from `ctx.ledger`:

   - `memory_state` (or payload defaults);
   - `encounters`, joined to federated sessions for host and title;
   - `derived_artifacts` from `dream_lineage`, filtered on `parent_memory_id`.
3. The existing tombstone and `dup_marks` branches are unchanged.
4. The existing payload and no-provenance branches are unchanged for non-Dream ids.
5. `ConversationContext` gains `self.ledger`, opened lazily by a property calling `ledger.open_ledger(cfg)` and closed in `close()`. A ledger failure makes the Dream branch fall back to the payload, and the atomic additions are omitted.

### 11.4 `memory_list`

1. Call `get_all(filters={"user_id": cfg.user_id}, top_k=min(300, limit * 3))`.
2. Drop items whose `metadata.archived` is true.
3. Sort by `created_at` descending and truncate to `limit`.
4. Each row gets the same fields as in Section 11.2.

### 11.5 `memory_update`

1. If the id is a Dream artifact (ledger row, or payload `origin == "dream"`), raise `ToolInputError("Synthesized knowledge is regenerated by Dream. Update one of its supporting memories (see memory_sources) or add a new memory.")`.
2. Otherwise hold `locks.qdrant_write_lock(cfg, 5.0)` around `mem.update(...)` and the tag patch. The tag patch uses `payload_ops.patch_payload(..., lock_held=True)`. On a lock timeout, return the `write-lock-timeout` error.
3. After success, run `ledger.mark_artifacts_stale(user_id, parent_id=memory_id)`, which sets `stale=1` on active artifacts whose lineage includes the id.

### 11.6 `memory_delete` and cascade

1. Atomic id. Under `locks.qdrant_write_lock(cfg, 5.0)`:
   1. Perform today's delete and tombstone (`conversation_mcp.py:705-716`).
   2. For every active artifact citing the id: patch `archived=true` and `dream_state="source_deleted"` (with `lock_held=True`), and update the ledger artifact row.
   3. Call `orientation.rewrite_without(cfg, {memory_id} | {archived artifact ids})`. It loads the index, drops every bullet whose citations intersect the set, and writes the file back atomically.

The Dream index publication takes the same lock and re-checks citations (Section 9.11, step 7), so a Dream run can never re-publish a deleted citation.

2. Dream artifact id. Under the same lock:

1. Delete the point (the user explicitly asked).
2. Set the ledger `dream_state="deleted"`.
3. Rewrite the index as above.
3. Responses:
   - On success, the response gains `{"cascade": {"artifacts_archived": n, "index_rewritten": true}}`.
   - When the point was deleted but a cascade step failed, the response is `{"status": "error", "retryable": true, "reason": "cascade-incomplete", "memory_id": ..., "deleted": true}`.
   - Calling `memory_delete` again on an id that is already tombstoned skips the Qdrant delete and re-runs only the cascade. Retrying therefore completes the propagation (NFR-DRM-08).
   - A lock timeout returns `write-lock-timeout` before anything is deleted.

### 11.7 `reopen.status_for`

Insert a first branch in `reopen.status_for` (`reopen.py:55`):

```python
if str(meta.get("origin") or "").lower() == "dream":
    return {
        "source_harness": "dream", "provenance_quality": "dream",
        "reopen_kind": "none", "reopenable": False, "actionable": False,
        "reopen_command": None, "terminal_cli_resume": None, "terminal_cli_only": False,
        "ui_steps": [], "title": None, "archive_path": None,
        "reopen_reason": "dream-artifact",
        "agent_instruction": ("This is synthesized knowledge. Call memory_sources with "
                              "this memory id to see the supporting chat sessions."),
    }
```

The key set equals the existing return dict, so every consumer (`_memory_row`, `_attach_reopen_status`, `format_recall`) keeps working.

## 12. Scheduling, Triggers and Resource Control

### 12.1 Triggers

1. Scheduled: a daily OS task at `dream.schedule_local_time`, run with `--trigger scheduled`.
2. Volume: the capture worker (Section 7.7), run with `--trigger idle --delay 900`.

3. CLI: `--trigger cli`, the default.

One run at a time per OS user, enforced by `<shared_dir>/locks/dream.lock`.

### 12.2 Quiescence (`dream/quiescence.py`)

1. The data dirs checked are the primary plus `federation.discover_sibling_data_dirs`.
2. Busy when any data dir has `pending/*.running` with an mtime younger than 120 s.
3. Busy when any data dir's `evidence.sqlite3` (read-only) has `MAX(created_at)` in `events` newer than the quiet window. The window is:
   - `idle_quiet_seconds` (300) for idle;
   - `scheduled_quiet_seconds` (60) for scheduled and cli;
   - none with `--force`.
4. The check runs before Stage 1, and again before Stage 10 (busy then means: commit anyway, because batches are lock-protected, but log `capture-active-during-commit`).

### 12.3 Resource guards (`dream/resources.py`, standard library only)

1. `apply_process_limits(cfg)`, called before importing `numpy` or `fastembed`:
   - Windows: `ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(), 0x00004000)` (`BELOW_NORMAL`).
   - POSIX: `os.nice(10)`.
   - All platforms: set `OMP_NUM_THREADS`, `MKL_NUM_THREADS`, `OPENBLAS_NUM_THREADS` and `ORT_NUM_THREADS` to `dream.cpu_threads`, using `os.environ.setdefault`.
2. `check(cfg) -> str | None` returns `low-memory` when free physical memory is below `dream.min_free_ram_mb`.
   - Windows: `GlobalMemoryStatusEx` through a `ctypes` `MEMORYSTATUSEX` structure (`ullAvailPhys`).
   - Linux: `os.sysconf("SC_AVPHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")`.
   - macOS: the check is skipped and logged as unavailable.
3. Memory use: Stage 1 holds at most `N x 384` float32 values (about 15 MiB at 10000 points), plus the FastEmbed model (about 250 to 350 MiB).

### 12.4 Scheduler adapters (`dream/scheduler.py`)

1. Windows task `\Mem0CompanionDream`:
   - Generated task XML: a daily `CalendarTrigger` at the configured time, `StartWhenAvailable=true`, `ExecutionTimeLimit=PT15M`, `MultipleInstancesPolicy=IgnoreNew`, `Priority=7`, and an `Exec` action whose `Command` is `pythonw.exe` next to `cfg.python_exe` (falling back to `cfg.python_exe`).
   - The action's `Arguments` are `-m mem0_adapter dream run --trigger scheduled --data-dir "<data_dir>"`, and its `WorkingDirectory` is the adapter directory.

- Commands:
	- install: `schtasks /Create /TN \Mem0CompanionDream /XML <file> /F`;
	- status: `schtasks /Query /TN \Mem0CompanionDream /XML`;
	- uninstall: `schtasks /Delete /TN \Mem0CompanionDream /F`.

	All three run with no console window.
2. Linux, systemd user units:
   - `~/.config/systemd/user/mem0-companion-dream.service`, with `ExecStart`, `WorkingDirectory` and `Nice=10`;
   - `mem0-companion-dream.timer`, with `OnCalendar=*-*-* HH:MM:00` and `Persistent=true`;
   - then `systemctl --user daemon-reload` and `systemctl --user enable --now mem0-companion-dream.timer`.
   - When `systemctl` is missing, a marked crontab line is used instead.
3. macOS: `~/Library/LaunchAgents/com.mem0companion.dream.plist` with `StartCalendarInterval`, loaded with `launchctl bootstrap gui/<uid> <plist>`.
4. There is one task per OS user. Installing from another harness data dir replaces it and prints the data dir the task now uses.
5. The generated XML, unit and plist texts are pure functions, golden-tested in unit tests.

## 13. Observability

1. `dream/logs/dream.jsonl` holds one JSON object per event. A `RotatingFileHandler`-style writer caps it at 10 MiB with 5 backups, using the standard library. Events:
   - `run_start` and `run_end`, with status and summary;
   - `stage_end`, with stage, duration_ms, llm_calls, tokens_fast, tokens_smart, proposals and rejected_by_rule;
   - `verdicts`, with counts per verdict;
   - `cas_conflict`, `rollback_conflict` and `circuit_breaker`;
   - `anti_borges`, with the projected ratio.
2. `status` (`status.py:373`) gains:
   - a ledger section with row counts per table, archived counts per `dream_state`, and encounter counts per source;
   - a dream section with enabled, mode, the last run's id, status and time, the index age and generator, and the schedule status;
   - `auto_recall` set to `active`, `inactive (warm_bridge=false)` or `inactive (disabled)`.
   
   Every section opens its SQLite files with `mode=ro`.
3. `dream status [--json]` prints the last 10 runs, the counts and the orientation index 
	summary. `dream inspect <run_id>` prints the run's proposals 
	grouped by stage, with their status, reject rule, targets and diffs.

4. Reinforcement events are logged to `<data_dir>/logs/reinforce.jsonl`. Each record holds the ids, outcome, source and cosine, and never the memory text.

## 14. Error Handling

1. Another Dream worker is running: exit 0 with `skipped: already-running`. No ledger writes.
2. Capture is active, or the user is active: `DEFERRED_BUSY`, exit 0, and the watermark is untouched.
3. Low memory: `DEFERRED_RESOURCE`, exit 0.
4. LLM authentication or connection failure: the tier is disabled for the run, dependent stages are skipped, the run ends `PARTIAL` and logs once to `dream.jsonl`.
5. Malformed LLM output: one repair attempt, then the unit of work is rejected and the run continues.
6. Grounding or validation failure: the proposal is `REJECTED` with its rule number, and other proposals continue.
7. CAS mismatch at Stage 9 or Stage 10: `ABORTED_CAS`. The live value wins, and the cluster is re-examined next run.
8. Write-lock timeout in Dream: the batch is retried up to 3 times, then the run ends `FAILED`. Already-applied batches stay applied and recorded in the journal, and they can be rolled back.
9. Snapshot or backup failure: the run ends `FAILED` before any mutation.
10. Worker crash during Stage 10: the next run's `reconcile_runs` rolls back the crashed run (Section 6.5).
11. Warm bridge down during Turn 2+ automatic recall: skip in under 5 ms, with an asynchronous spawn at most every 30 s. No cold search.
12. Ledger unavailable in capture: reinforcement is skipped and logged once. The capture succeeds.
13. Ledger unavailable in MCP: Dream-specific fields are omitted, and atomic provenance works as today.
14. Archive missing for a memory: `UNVERIFIABLE`, never quarantined.
15. MCP write-lock timeout (`memory_update`, `memory_delete`): a retryable `write-lock-timeout` error before any change.
16. MCP delete cascade failure after the point was deleted: a retryable `cascade-incomplete` error. Retrying `memory_delete` re-runs only the cascade (Section 11.6).

## 15. Module Layout and Touchpoints

### 15.1 New modules

All paths are under `adapter/mem0_adapter/`.

1. `categories.py`: the category constants (Section 11.1). Phase 1A.
2. `entities.py`: entity extraction, conflict guard, error tokens and user evidence (Section 7.4). Standard library only, and safe to import in hooks. Phase 1A.
3. `ledger.py`: `open_ledger`, the DDL, and the methods below. Phase 1A, with Dream tables used from Phase 1B.
   - Reinforcement: `add_encounter`, `aggregate`, `upsert_state`, `get_state`, `add_edge`, `increment_adds`, `reset_adds`.
   - MCP: `encounters_for`, `get_artifact`, `lineage_for`, `artifacts_citing`, `mark_artifacts_stale`, `set_artifact_state`.
   - Dream runs and journal: `create_run`, `heartbeat`, `finish_run`, `journal_prepare`, `journal_mark`, `checkpoint`, `cache_get`, `cache_put`.

4. `locks.py`: `FileLock`, `LockTimeout`, `qdrant_write_lock`, `dream_lock` (Section 6.1). Phase 1A.
5. `payload_ops.py`: `get_points`, `token`, `patch_payload`, `PatchResult` (Section 6.3). Phase 1A.
6. `qdrant_rest.py`: `_request` and `QdrantRest`, moved verbatim from `migrate.py:232-345`. 
	- Additions: `for_cfg(cfg)`, `retrieve(ids, with_vector=False)`, `set_payload(payload, ids,wait=True)`, `scroll_filtered(filter, *, with_vector, limit=250)`, `create_payload_index(field, schema)`, `ensure_payload_indexes(cfg)`, `delete_snapshot(name)`. 
	- `migrate.py` re-imports both names, so existing imports and tests keep working.
	- Phase 1A.
7. `reinforce.py`: `run_pass` and `observe_recalls` (Sections 7.4 and 7.5). Phase 1A.
8. `orientation.py`: the index reader, renderer, registration, post-compact flag and rewrite (Section 8.4). Phase 1A.
9. `dream/__init__.py`: `DREAM_PIPELINE_VERSION = "3.0.0"`, and `DREAM_NAMESPACE`, a fixed `uuid.UUID` literal chosen once at implementation time and never changed.
10. `dream/cli.py`: argument parsing and subcommand dispatch (SPEC-DREAM-002 Section 6.1). Phase 1B, with rollback, restore, gc and schedule in Phase 1C.
11. `dream/runctl.py`: run lifecycle, heartbeat thread, `reconcile_runs` (Sections 9.1 and 6.5). Phase 1B, with recovery used from Phase 1C.
12. `dream/quiescence.py` and `dream/resources.py` (Sections 12.2 and 12.3). Phase 1B.
13. `dream/trigger.py`: `maybe_spawn` for the volume trigger (Section 7.7). Phase 1C.
14. `dream/llm.py`: `Endpoint`, `resolve_endpoint`, `StructuredLLM`, `TokenBudget`, `_inline_refs` (Section 10). Phase 1B.
15. `dream/models.py` and `dream/prompts.py` (Section 9.13). Phase 1B.
16. `dream/collector.py` (Stage 1), `dream/transcripts.py` (slices), `dream/analyzer.py` (Stage 2), `dream/consolidator.py` (Stage 3), `dream/reflector.py` (Stages 4 to 6), `dream/reorganizer.py` (Stages 7A and 8), `dream/orienter.py` (Stage 7B) and `dream/validator.py` (Stage 9). Phase 1B.
17. `dream/committer.py` (Stage 10), `dream/rollback.py` (rollback, restore, gc) and `dream/scheduler.py`. Phase 1C.
18. `dream/wiki.py`: Phase 2.

Implementation mapping (PATCH-DREAM-001 F-9): the planned `dream/analyzer.py`,
`dream/consolidator.py`, `dream/reflector.py` and `dream/reorganizer.py` modules
contain helpers; their Stage 2, 3, 4-6, 7A and 8 orchestration lives in
`dream/runtime.py`. Stage 10 lives in `dream/commit_core.py`, wrapped by
`dream/committer.py`. The volume trigger planned for `dream/trigger.py` lives in
`dream/runctl.py`.

### 15.2 Changes to existing modules

1. `config.py` (Phase 1A, with `llm_smart` validation in Phase 1B):
   - new `DEFAULTS` keys and `exclude.memory_tool_results`;
   - new `Config` attributes, including `shared_dir`, `bridge_spawn_wait_seconds` and `bridge_search_timeout_ms`;
   - the validators `_validate_reinforce`, `_validate_recall_mid_session`, `_validate_dream` and `_validate_llm_smart`;
   - the `reinforce` plus `dedupe >= 80` warning.
2. `provenance.py` (Phase 1A): three `_ensure_column` calls and the `capture_span` 
	keyword on `link_memory` (Section 5.3).
3. `capture.py` (Phase 1A, volume trigger Phase 1C, alias barrier Phase 2):
   - stamping and the `session_start` fallback in `build_metadata` (Section 7.1);
   - `span_start`, `span_end` and `span_sha256`, passed to `link_memory`;
   - `reinforce.run_pass` before the dedupe post-pass, with archived ids removed from `new_memories`, and `reinforce.observe_recalls` after every successful flush;
   - the volume trigger at the end of a successful capture;
   - in Phase 2, the alias-swap barrier check before `mem.add` (Section 9.14).
4. `dedupe.py` (Phase 1A): the write lock around the merge band's `mem.update` plus `mem.delete` pair (Section 7.6). Band semantics and outputs are unchanged.
5. `normalizer.py` (Phase 1A): `_MEM0_TOOL_RE`, `ELIDED_TOOL_RESULT`, and the elision branch in `_tool_line`.
6. `recall.py` (Phase 1A):
   - `with_exclusions`;
   - the `exclude_archived` and `exclude_origins` parameters;
   - `semantic` in `score_and_rank`, and `semantic_score` in `_to_memory`;
   - the new `_age_days` and `rank` formula;
   - the `budget` parameter and Dream and recurrence badges in `format_recall`.
7. `local_swap.py` (Phase 1A):
   - the new `_age_days`;
   - `_retrieve_hits` with `mode` and `timeout`;
   - `local_search_memories` with `retrieval`, `bridge_timeout` and `min_semantic`;
   - category validation through `categories.SEARCHABLE` and scalar or list matching;
   - `set_memory_payload_fields` on top of `payload_ops`, with a `lock_held` keyword;
   - the write lock around each `mem.delete` in `_local_forget_repo` (`local_swap.py:642-670`).
8. `bridge.py` (Phase 1A): `bridge_alive_fast`, `spawn_bridge_async`, `search_lock`, `exclude_archived` passthrough, lock release on a bind failure in `serve`.
9. `trigger.py` (Phase 1A): add `should_auto_recall`. `should_search` and `matches` stay unchanged.
10. `dispatcher.py` (Phase 1A):
    - `_handle_user_prompt` rewritten as in Section 8.4;
    - `_emit`, `_auto_search`, `_auto_recall_budget_ok` and `_auto_recall_budget_consume`;
    - post-compact flag setters in `run`.
	
    `recall_output` keeps its signature.
11. `conversation_mcp.py`:

   - Phase 1A: categories, pull logging, row fields and `memory_list`.
   - Phase 1C: `memory_sources`, the update guard, and the delete cascade.
   - In both phases, `memory_update` and `memory_delete` run under the write lock (Sections 11.5 and 11.6).
   - Also adds `ConversationContext.ledger`.
12. `reopen.py` (Phase 1A): the Dream branch at the top of `status_for`.
13. `llm_provider.py` (Phase 1B):
    - `resolve_section`, `SectionView`, `section_view`;
    - the `keyring_users` loop in `resolve_key` and `_keyring_key(user)`;
    - `stack_endpoint_info`, and `_anthropic_client` factored out of `_raw_completion`;
    - additions to `__all__`.
14. `eval.py` (Phase 1C): `recall_at_k_lineage` and a `lineage_resolver` parameter in `score_answer` (default `None`, which keeps today's output).
15. `status.py` (Phase 1A for the ledger and auto recall; Phase 1C for Dream): the new sections from Section 13.
16. `__main__.py` (Phase 1B): `"dream": ("mem0_adapter.dream.cli", "main")` in `_VERBS`.
17. `install.py` (Phase 1A):
    - write `warm_bridge: true`, `bridge_spawn_wait_seconds: 0` and a harness-specific `bridge_port` into newly created configs (`write_config`, `install.py:1002`);
    - add one topic-trigger sentence to the managed instruction block;
    - call `qdrant_rest.ensure_payload_indexes` after a successful install;
    - in Phase 1C, optionally offer `dream schedule --install`.
18. `archive.py` (Phase 1B): `gc` skips sessions that still own unexamined memories while `dream.enabled` is true. It checks through `ledger.unexamined_sessions(user_id)`.
19. `migrate.py` (Phase 1A): import `_request` and `QdrantRest` from `qdrant_rest`. No behavior change.

### 15.3 Files and behaviors that must not change

1. Everything under `adapter/core/` (`NFR-DRM-05`).
2. `provenance.py` DDL constraints: `sessions.origin` CHECK and the `memories` foreign key.
3. `dedupe.py` band semantics and `threshold_for` and `scan_filters` outputs. Only the write lock is added (Section 7.6).
4. `scoping.build_search_filters` outputs.
5. `trigger.should_search` and `trigger.matches`.

6. Hook templates and hook registration (`hooks/hooks.json.template`, `install.py` coverage tables).
7. `recall_output` and `format_recall` output for memories without the new payload keys.

## 16. Testing Strategy

### 16.1 Test doubles

1. FakeQdrantRest: an in-memory dict of points, with `retrieve`, `set_payload` (merge), `upsert`, `scroll_filtered` (evaluating `must`, `must_not` and `match`), `snapshot` and `create_payload_index`. It is used for `payload_ops`, the collector and the committer.
2. FakeMemory: an object with `vector_store.insert(vectors, payloads, ids)`, `vector_store.get`, `embedding_model.embed(text, action)` (a deterministic hash vector) and `update` and `delete`, which record calls. It is injected with `llm_provider.set_memory_factory_for_tests`.
3. FakeSearcher: `search` and `search_similar`, honoring `exclude_archived` and `exclude_origins`, with scripted cosine scores.
4. FakeLLM: patched into `dream.llm.StructuredLLM._send`. It records `(tier, schema name, messages)`, returns scripted JSON, and can raise a capability-style 400 to exercise the ladder.
5. A sibling data-dir fixture builds `tmp/.mem0/vscode-copilot-plugin` and `tmp/.mem0/claude-code-plugin`, each with a `provenance.db` and an `evidence.sqlite3`, plus `tmp/.mem0/shared`.
6. Multi-flush transcript fixtures: a Copilot `events.jsonl` and a Claude Code JSONL transcript, captured in three flushes. Variants cover a failing tool result, a later fix, a truncated tool result and a rotation.

### 16.2 New test files

1. `tests/unit/test_ledger.py`: TC-DRM-01, TC-DRM-12 (aggregate arithmetic).
2. `tests/unit/test_locks.py`: TC-DRM-03. It uses `multiprocessing` for contention and process death.
3. `tests/unit/test_payload_ops.py`: TC-DRM-04.
4. `tests/unit/test_capture_span.py`: TC-DRM-02, TC-DRM-05.
5. `tests/unit/test_reinforce.py`: TC-DRM-06 to TC-DRM-13, TC-DRM-16.
6. `tests/unit/test_normalizer_elision.py`: TC-DRM-14.
7. `tests/unit/test_mcp_dream.py`: TC-DRM-15, TC-DRM-25, TC-DRM-47 to TC-DRM-49.
8. `tests/unit/test_recall_lifecycle.py`: TC-DRM-17, TC-DRM-18.
9. `tests/unit/test_orientation.py`: TC-DRM-19, TC-DRM-20, TC-DRM-42 (renderer part).
10. `tests/unit/test_auto_recall.py`: TC-DRM-21 to TC-DRM-24.
11. `tests/unit/test_status_dream.py`: TC-DRM-26.
12. `tests/unit/test_llm_smart.py`: TC-DRM-27 to TC-DRM-30, TC-DRM-43.
13. `tests/unit/test_dream_transcripts.py`: TC-DRM-31, TC-DRM-32.
14. `tests/unit/test_dream_analyzer.py`: TC-DRM-33 to TC-DRM-36.

15. `tests/unit/test_dream_synthesis.py`: TC-DRM-37 to TC-DRM-40.
16. `tests/unit/test_dream_plan.py`: TC-DRM-41, TC-DRM-42.
17. `tests/unit/test_dream_commit.py`: TC-DRM-44 to TC-DRM-46, TC-DRM-54, TC-DRM-55.
18. `tests/unit/test_dream_isolation.py`: TC-DRM-50.
19. `tests/unit/test_dream_scheduler.py`: TC-DRM-51, TC-DRM-52.
20. `tests/unit/test_eval_lineage.py`: TC-DRM-53.
21. `tests/integration/test_reinforce_live.py` and `tests/integration/test_dream_live.py`: the same scenarios against a scratch Qdrant collection, with the `integration` marker.
22. `tests/perf/test_orientation_latency.py`: the `NFR-DRM-01` hook budgets, with the `perf` marker.
23. Phase 2: `tests/unit/test_dream_wiki.py` (TC-DRM-56, TC-DRM-57).

### 16.3 Existing tests to keep green

1. `tests/unit/test_trigger.py`: `should_search` is untouched.
2. `tests/unit/test_dedupe.py`: legacy bands are untouched. Reinforcement is a separate module. The merge band now acquires the write lock under the test's temporary `shared_dir`, which needs no fixture change.
3. `tests/unit/test_bridge.py` and `tests/integration/test_bridge_live.py`: the `_retrieve_hits` legacy path is preserved while `bridge_spawn_wait_seconds > 0`. At the Phase 1A exit flip, add a `monkeypatch.setattr(bridge, "spawn_bridge_async", ...)` to the two `test_brg_05_*` tests. `FakeSearcher.search` (`test_bridge.py:38`) has no `exclude_archived` keyword. Section 8.1, item 6 guarantees that no default path passes it.
4. `tests/unit/test_local_swap.py`: `fake_retrieve(cfg, query, filters, limit)` (`test_local_swap.py:212`) keeps working because the default `retrieval="auto"` path calls `_retrieve_hits` with the old four positional arguments (Section 8.6, item 3).
5. `tests/unit/test_recall.py`: scores and rendering are unchanged for points without the new keys.
6. `tests/unit/test_scoping.py`, `tests/unit/test_local_swap.py` (filter shapes) and `tests/unit/test_provenance.py` (table presence).
7. `tests/unit/test_conversation_mcp.py`: any assertion on the `memory_add` category enum must be updated to `USER_WRITABLE` in the same change.
8. `tests/unit/test_secret_hygiene.py` and `tests/unit/test_harnesses.py`: they call `build_metadata`. The new keys are not identity keys, and parsed access uses `getattr`.
9. `tests/eval/*`: the default metric output is unchanged.

### 16.4 How to run

```powershell 
cd C:\git\github\mem0-companion-online
python -m pytest tests/unit -q
python -m pytest tests/integration -q -m integration
python -m pytest tests/perf -q -m perf
```

## 17. Implementation Roadmap

### 17.1 Phase 1A: runtime foundation (no LLM)

1. `categories.py`, `entities.py`, `locks.py`, `qdrant_rest.py` (move plus additions), `payload_ops.py`, `ledger.py`.
2. `config.py` additions, and `provenance.py` columns plus `link_memory(capture_span)`.
3. `recall.py` exclusions, `semantic_score`, ranking and badges; the `local_swap.py` changes; the `bridge.py` changes.
4. `capture.py` stamping, span and reinforcement; `reinforce.py`; `normalizer.py` elision.
5. `orientation.py`, the `trigger.should_auto_recall` function, and the `dispatcher.py` flow and post-compact flags.
6. `conversation_mcp.py`: categories, pull logging, row fields, `memory_list` filter; `reopen.py` Dream branch.
7. `status.py` ledger and auto-recall sections; `install.py` config defaults and instruction sentence.
8. Exit gate:
   1. TC-DRM-01 to TC-DRM-26 and all existing tests pass.
   2. Calibrate `min_dense_cosine` on scenario S15.
   3. Change the defaults `reinforce.enabled=true` and `bridge_spawn_wait_seconds=0`, and update the two `test_brg_05_*` tests.

### 17.2 Phase 1B: Dream analysis and orientation writer

1. The `llm_provider.py` section views and `dream/llm.py` with the structured ladder.
2. `dream/models.py`, `dream/prompts.py`, `dream/cli.py`, `dream/runctl.py`, `dream/quiescence.py`, `dream/resources.py`.
3. Stages 1 to 9 in plan mode: collector, transcripts, analyzer, consolidator, reflector, reorganizer, orienter, validator.
4. `--orient-only`, with and without LLM, writing the index (the only Phase 1B mutation).
5. Calibrate `tight_cosine_threshold` and `theme_cosine_threshold` on a cloned store.
6. Exit gate: TC-DRM-27 to TC-DRM-43 pass, and an operator has reviewed a plan over a cloned store (0 false quarantines, Anti-Borges ratio at or below 0.65).

### 17.3 Phase 1C: Dream commit and two-hop provenance

1. `dream/committer.py`, `dream/rollback.py`, crash recovery, `dream gc` (disabled by default).
2. `dream/scheduler.py`, and the volume trigger in `capture.py` with `dream/trigger.py`.
3. MCP `memory_sources` two-hop, the `memory_update` guard and stale marking, and the `memory_delete` cascade.
4. `eval.py` lineage metrics and the Dream evaluation harness scenarios S11 to S16.
5. Exit gate: TC-DRM-44 to TC-DRM-55 pass, crash-injection drills recover exactly, and the evaluation gates in SPEC-DREAM-002 DRM-11.3 pass.

### 17.4 Phase 2: wiki and alias swap

1. `dream/wiki.py`, the Stage 9 link check, the Anti-Borges extension, and the MCP `wiki_list` and `wiki_read` tools.
2. The optional `shadow_alias` commit mode.
3. Exit gate: TC-DRM-56 and TC-DRM-57 pass, and wiki plus search beats search alone on the multi-document evaluation subset.

## 18. Alternatives Considered

1. Inline consolidation at the end of each capture (Design A in Revision 2). Rejected. It cannot do cross-session work, it races across editor windows, and it adds LLM latency to flush workers. Only the cheap, LLM-free reinforcement pass runs inline.
2. A distributed graph system (Design C: Neo4j, Redis, Celery). Rejected: new services, three-store drift, and far more operational load than a single-user corpus of 10^2 to 10^4 memories needs.
3. Dream tables inside each harness `provenance.db` (Revision 2). Rejected. Foreign keys to per-harness memories fail for cross-harness parents, encounter counts would be split across files, and each harness could run its own Dream worker on the shared collection.
4. Reusing the legacy dedupe merge band for reinforcement (Revision 2). Rejected. It rewrites survivor text, hard-deletes the new point, matches at 0.8875 within one project, and never records encounter dates.
5. `filelock` or `psutil` packages. Rejected. They are not guaranteed in the stack environment, and the standard library covers both needs.
6. Inserting Dream points with `mem.add(infer=False)`. Rejected. It assigns random ids, which makes inserts non-idempotent, and it adds a `role` key.
7. Cold-search fallback on Turn 2+. Rejected. A 1.5 s model load per prompt, plus a spawn wait of up to 4 s, breaks the hook budget.
8. A hybrid-score threshold for automatic recall. Rejected. The hybrid score divides by 2 whenever any hit has BM25, so a pure paraphrase caps at 0.5 and the threshold shifts between queries.
9. Field-level CAS on `hash` alone. Rejected, because payload-only writes do not change `hash`.

## 19. Appendices

### 19.1 Appendix A: Anthropic "Components of agent memory" mapping

Source: Anthropic, Components of agent memory (https://www.anthropic.com/research/components-of-agent-memory).

1. Memory hierarchy (transcripts, notes, representations, injected context): mapped to L1 to L4 (Section 4.2).
2. Dreaming corrects notes against transcripts (the Mt. Moon run, where the note was rewritten and the error was a rationalized observation, not a tool failure). Mapped to Stage 2 with addressable spans, assistant turns kept as untrusted evidence, and the `CONTRADICTED_CORRECTABLE` path that writes a correction (Section 9.3).
3. Closed-loop memory (a rule, how it is known, and traps): Stage 6 procedures with `how_verified` and `traps` (Section 9.7).
4. Salience (do not store what the environment already shows): derivable-note decay (Section 9.9, policy 3).
5. Steering (say what memory is for; rigid "record only X" rules hurt strong models): prompts state goals, and hard rules live in the deterministic validator (Section 9.13).

6. Wiki plus search beats either alone (61 vs 53 vs 48 percent): the Phase 2 wiki is read on demand next to `memory_search`, and granular memories stay searchable (dual resolution, Section 9.4).
7. The Borges map (a wiki grew to 1.77 times its corpus): the Anti-Borges ratio covers Dream artifacts now and wiki bytes in Phase 2 (Section 9.10, rule 12).
8. The injected layer must stay small and correct ("an incorrect note can be carried into every session"): the orientation is capped at 1800 characters, cited, validated, operator-pinnable and stale-marked (Section 8.4).
9. Shared-page concurrent writers lost facts (41 of 57 surviving): a single Dream worker per OS user, a single write lock, and CAS (Section 6).
10. Focus dreaming on volatile information and tune its cadence: incremental seeds, cluster cache, volume trigger and access-based decay (Sections 9.2, 9.9 and 12.1).

### 19.2 Appendix B: decisions superseded from DESIGN-DREAM-002

1. "dedupe = 85 reinforces encounters": replaced by the reinforce pass (Section 7.4).
2. "Dream tables in provenance.db with foreign keys to memories": replaced by the shared ledger (Section 5).
3. "write.lock held by Dream only; live writes unblocked": replaced by one write lock for every writer (Section 6.1).
4. "CAS on payload.hash": replaced by the token `(hash, updated_at, rev)` (Section 6.2).
5. "Dream inserts via mem.add(infer=False)": replaced by `vector_store.insert` with uuid5 ids (Section 9.11).
6. "Journal stores full before payloads; rollback overwrites": replaced by field-level deltas with a conflict check (Section 6.4).
7. "Stage 2 slices by event_range": replaced by capture byte spans and a re-parse (Section 9.3).
8. "Quarantine on contradiction": replaced by a correction when a fix exists, and quarantine otherwise (Section 9.3).
9. "Turn 2+ falls back to the cold searcher": replaced by a bridge-only path (Section 8.6).
10. "min_hybrid_score = 0.55": replaced by `min_dense_cosine` (Section 8.6).
11. "llm_smart concrete defaults with allow_cloud_egress=true": replaced by null inheritance (Section 10.1).
12. "dream-index.json per data dir": replaced by one file per user in the shared directory (Section 5.6).
13. "scipy, psutil, filelock reused": replaced by `numpy` and the standard library (Sections 9.2 and 12.3).
14. "Stage 3 on the fast tier": replaced by the smart tier (Section 10.4).
15. "Re-synthesis mints a new id and supersedes": replaced by in-place updates with a stable id (Section 9.6).
