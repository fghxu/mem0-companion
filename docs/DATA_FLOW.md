# Data Flow

This document traces how information moves through the **implemented** Mem0 Companion system. Each scenario is described independently with its entry point, source functions and modules, data transformations, database operations, external API calls, final output, and a Mermaid sequence diagram.

The component architecture is in [ARCHITECTURE.md](ARCHITECTURE.md); storage schemas are in [DATABASE_SCHEMA.md](DATABASE_SCHEMA.md); Dream stages and validation are in [DREAM_MECHANISM.md](DREAM_MECHANISM.md); configuration defaults are in [CONFIGURATION_REFERENCE.md](CONFIGURATION_REFERENCE.md). All source paths below are relative to the repository root.

## Table of contents

- [How to read this document](#how-to-read-this-document)
- [End-to-end overview](#end-to-end-overview)
- [1. A conversation containing new information](#1-a-conversation-containing-new-information)
- [2. Automatic memory extraction](#2-automatic-memory-extraction)
- [3. Manual memory creation](#3-manual-memory-creation)
- [4. Memory storage and indexing](#4-memory-storage-and-indexing)
- [5. Memory retrieval when a user asks a question](#5-memory-retrieval-when-a-user-asks-a-question)
- [6. Memory updates and corrections](#6-memory-updates-and-corrections)
- [7. Dream processing and consolidation](#7-dream-processing-and-consolidation)
- [8. Memory deletion](#8-memory-deletion)
- [9. Supporting flows: backfill and identity migration](#9-supporting-flows-backfill-and-identity-migration)
- [10. Error and degradation paths](#10-error-and-degradation-paths)
- [Related documents](#related-documents)

## How to read this document

### Common identities and stores

| Name | Meaning in the flows |
|---|---|
| `cfg` | Loaded `mem0_adapter.config.Config`; contains `data_dir`, `shared_dir`, `user_id`, `machine_id`, `llm`, `llm_smart`, `dream`, `reinforce`, `dedupe`, and all defaults. |
| `data_dir` | Per-harness plugin data directory (for example `~/.mem0/vscode-copilot-plugin`, `~/.mem0/claude-code-plugin`, `~/.mem0/codex-plugin`). |
| `shared_dir` | Shared per-user directory; defaults to `Path(data_dir).parent / "shared"`. Holds `memory-ledger.db`, Dream files, and locks. |
| `evidence.sqlite3` | Short-lived hook/conversation evidence (`events`, `session_scopes`, `flushes`, `retrievals`, `operations`, `sidekick_runs`, `settings`). |
| `provenance.db` | Authoritative session/memory provenance and lifecycle data (`machines`, `sessions`, `memories`, `dup_marks`, `tombstones`, `sync_log`). |
| `archive/` + `archive-index.db` | Raw archived transcript files (`events.jsonl`, or `messages.jsonl` for message-only captures) and rebuildable FTS5 conversation index `conv`. |
| `memory-ledger.db` | Shared per-user memory lifecycle and Dream state (`memory_state`, `memory_encounters`, `memory_edges`, `dream_*` tables). |
| Qdrant | Vector memory store; the collection and embedder are resolved from stack topology or stack config. |
| `Memory` | `mem0.Memory` instance returned by `llm_provider.memory(cfg)`; for provider `stack` it is the local stack factory from `local_swap.memory()`. |

### Conventions

- Code references use `path::function` or `path::Class.method`.
- "Database operations" lists adapter-visible SQLite/Qdrant/file writes and reads. It does not claim internal Mem0 history database behavior beyond what the adapter calls.
- "External API calls" distinguishes local filesystem/SQLite from Qdrant, local embedder, LLM endpoint, bridge HTTP, and OS commands.
- All hook actions exit `0`; failures are contained and recorded rather than propagated to the host.

## End-to-end overview

```mermaid
flowchart LR
    A[Host conversation] --> B[Dispatcher hook]
    B --> C[Evidence events + redacted hook log]
    B --> D[Archive raw transcript + FTS index]
    B --> E[Pending handoff file]
    E --> F[Detached flush worker]
    F --> G[Parse and normalize transcript]
    G --> H[Memory.add extraction]
    H --> I[Qdrant memory points]
    G --> J[Provenance registry + archive]
    B --> K[Recall hook]
    K --> L[local_search_memories]
    L --> M[Warm bridge or cold Searcher]
    M --> I
    M --> N[Ranked recall context]
    O[MCP client] --> P[mem0-companion MCP tools]
    P --> Q[Memory CRUD / conversation search / sources]
    Q --> I
    Q --> J
    Q --> R[Shared memory ledger]
    R --> S[Dream worker]
    S --> I
    S --> R
    S --> T[Orientation, wiki, backups, journal]
```

---

## 1. A conversation containing new information

This scenario covers the host event that introduces new information into the system: hooks record evidence, archive transcript bytes, and schedule extraction. Extraction itself is traced in [scenario 2](#2-automatic-memory-extraction).

### Entry point

- An installed host hook invokes `adapter/mem0_adapter/dispatcher.py::main` with an action such as `session-start`, `user-prompt`, `post-tool-use`, `stop`, `flush`, `session-end`, or Codex `notify`.
- Hook action and payload are supplied as CLI arguments and JSON on stdin. For example, the hooks file runs the configured interpreter with `dispatcher.py <action> --harness <harness> --plugin-data-dir <data_dir>` and sends event JSON on stdin.
- `main` parses arguments without exiting non-zero (`_parse_args`), optionally sets `MEM0_CODE_DATA_DIR` from `--plugin-data-dir`, loads config with `config.load_config_safe()`, detects the harness profile (`harnesses.detect`), applies configured `source_agent`/`host`, calls `_align_core_data_dir`, and then calls `dispatcher.run(action, payload, ...)`.

### Functions and modules involved

| Stage | Source and function | Behavior |
|---|---|---|
| Payload read | `adapter/mem0_adapter/dispatcher.py::read_payload` | Reads stdin tolerantly; empty, non-JSON, or non-dict payload becomes `{}`. |
| Canonicalization | `adapter/mem0_adapter/payload.py::canonicalize` | Adds snake_case aliases for Copilot camelCase keys once at the boundary; original keys are kept; non-empty snake keys win. |
| Hook logging | `adapter/mem0_adapter/dispatcher.py::log_payload` | Serializes payload, redacts secrets with `memory_core.redact`, bounds to `cfg.hook_log_max_chars` (default 2000), appends a line to `<data_dir>/logs/hooks.jsonl`. |
| Store open | `adapter/core/memory_core.py::EvidenceStore` | Opens `<data_dir>/evidence.sqlite3` in WAL mode; creates/migrates tables; quarantines a corrupt DB. |
| Session start | `dispatcher.py::run` → `handoff.reconcile`, `hook_runner.recover_pending_handoffs`, `memory_core.record_session_start` | Reaps stale handoffs/flush packets, recovers pending handoffs, records `session_start` evidence. `source=compact` sets a post-compaction orientation flag. |
| User prompt | `dispatcher.py::_handle_user_prompt` → `memory_core.record_user_prompt` | Records redacted `user_prompt` event and returns `(repo, session_id, prompt, is_first)`. Also may perform recall; see [scenario 5](#5-memory-retrieval-when-a-user-asks-a-question). |
| Tool evidence | `dispatcher.py::run` → `memory_core.record_tool(store, payload, failed=bool(payload.get("error")))` | Records bounded `tool_result` or `tool_failure` with tool name/args/result and repo-relative path when available. |
| Subagent evidence | `memory_core.record_subagent_start` / `record_subagent_stop` | Records subagent runs and bounded final messages; subagent hooks do not emit context. |
| Stop turn | `dispatcher.py::run` → `hook_runner.default_record_stop` | Records `assistant_stop`, deduplicating an immediate repeated identical response, and returns repo/session. |
| Capture context | `dispatcher.py::build_capture_context` | Snapshots harness profile, source agent, host, parser/format, transcript path, and repo snapshot into `_capture_context` for the detached worker. |
| Archive sync | `dispatcher.py::_sync_archive_guarded` → `archive_sync.sync_archive_and_index` | Appends new transcript bytes to the archive, merges session metadata, and refreshes FTS; swallows failures and logs them to `plugin-errors.log`. |
| Scheduling | `autoschedule.schedule_after_stop` → `handoff.enqueue` → `hook_runner._launch_handoff` | Chooses periodic or delayed idle extraction; creates an exclusive handoff file and spawns the detached `flush_worker.py` process. |
| Flush lifecycle | `handoff.enqueue`, `handoff.reconcile`, `hook_runner.recover_pending_handoffs` | Stable digest handoff names; stale `.running` recovery; PENDING expiry; capped recover launch count. |

### Data transformations

1. **Input hook JSON** → canonical payload with snake_case aliases (original fields preserved).
2. **Canonical payload** → redacted, bounded one-line JSON in `logs/hooks.jsonl` with `action`, `payload_chars`, Windows diagnostic fields (`console_hwnd`, `ppid` when on Windows), `payload`, and optional `truncated`.
3. **Payload fields** → evidence event payloads:
   - `session_start`: source/model/branch/head SHA bounded metadata.
   - `user_prompt`: redacted prompt text.
   - `tool_result`/`tool_failure`: bounded tool payload (`tool_name`, bounded input/result/error/success/path/repo_path).
   - `assistant_stop`: assistant text (bounded/redacted through core event recording).
   - `subagent_*`: bounded agent/type/transcript/final message.
4. **Live transcript bytes** → archive bytes:
   - `capture.resolve_transcript` / `transcript.resolve` locates the live transcript in this order: recorded registry path, `~/.copilot/session-state/<sid>/events.jsonl`, hook `transcript_path`/`transcriptPath`, VS Code `workspaceStorage/*/GitHub.copilot-chat/transcripts/<sid>.jsonl`, configured `transcript_search_roots`, Claude Code `projects/*/<sid>.jsonl`, Codex `sessions/*/*/*/<sid>*.jsonl`; observer/subagent paths are excluded.
   - `archive.ArchiveStore.append` copies bytes from the archive cursor to the current file size into `archive/<machine_id>/<session_id>/events.jsonl`.
   - `meta.json` records parser, parser version, workspace/project/session start, content hash, archive cursor, bytes, and timestamp.
   - Live file shrinking below the archive cursor produces status `rotated` and no append.
5. **Archived transcript** → FTS5 row:
   - `archive_index.index_archive` re-parses the archive with the session parser, joins user/assistant records into `user_text`/`assistant_text`, and replaces the session row in `conv` with metadata fields (session/machine/origin/host/workspace/project/start/archive path/title).
   - Sessions larger than `archive_sync_index_max_bytes` (default 33,554,432) skip the full re-index and return `skipped_reason="size-cap"`.
6. **Stop evidence/transcript context** → capture context:
   - `build_capture_context` produces a JSON object with `harness`, `source_agent`, `host`, `parser`, `transcript_format`, `provenance_quality`, optional `transcript_path`, and `repo_snapshot`.
   - `autoschedule` adds a periodic or idle handoff with this context and optional `delay_seconds` / `wait_for_inflight`.

### Database operations

- **`evidence.sqlite3`**
  - `events` inserts for session start, user prompt, tool result/failure, assistant stop, subagent start/stop.
  - `session_scopes` insert/read through `EvidenceStore.repo_for_session` (pins a session to its repository/project identity for every hook).
  - `flushes` reads by `handoff.reconcile` and `store.has_unflushed_events` / `has_inflight_flush` checks; the worker owns packet preparation and updates.
  - `sidekick_runs` inserts/updates on subagent start/stop.
- **`provenance.db`**
  - `archive_sync.sync_archive_and_index` calls `Registry.upsert_session` with derived host/parser/workspace/project/branch/title/status/transcript path/kind and `set_archive_path` after archive append.
  - Registry is read first to find an existing `transcript_path`, parser, workspace, or archive path.
- **`archive-index.db`**
  - `ArchiveIndex.upsert` deletes and inserts the session's FTS5 `conv` row when archive bytes are within the configured cap.
- **Filesystem**
  - `archive/<machine_id>/<session_id>/events.jsonl`, `meta.json`, optional `checkpoints/cp-N.json`.
  - `logs/hooks.jsonl` append; `plugin-errors.log` append on dispatcher exceptions.
  - `<data_dir>/pending/<digest>.json` atomically created; renamed `.running` by `hook_runner._launch_handoff`; worker log `<data_dir>/flush-worker.log` receives the detached worker stdout/stderr.

### External API calls

- **Host transcription and filesystem**: reads live transcript files from host or configured roots.
- **Git executable**: `memory_core.resolve_repo` / `local_swap._local_git` may run `git -C <cwd> ...` for repo identity, branch, and head SHA (best effort, 0.5 s timeout; `local_swap` uses windowless flags).
- **No LLM or Qdrant calls** occur in the `stop`, `session-start`, `post-tool-use`, `subagent-*`, `flush`, or `session-end` dispatcher paths. `user-prompt` may call recall Qdrant/bridge; see [scenario 5](#5-memory-retrieval-when-a-user-asks-a-question).
- **No remote service** is called for archive copy or FTS indexing.

### Final output

- For `session-start`, `post-tool-use`, `subagent-start`, `subagent-stop`, `stop`, `flush`, `session-end`, and `notify`: **no stdout** on the normal path (hook contracts are silent or recall-only). Hook process exits `0`.
- `user-prompt` may emit exactly one JSON object in the host dialect when recall/orientation produces context.
- Side effects: new evidence rows, redacted hook log line, archive byte append, updated `meta.json`, updated session metadata/provenance row, FTS row, and a pending handoff. If a handoff was launched, `flush-worker.log` receives worker output and extraction proceeds in [scenario 2](#2-automatic-memory-extraction).
- If the payload is empty/non-dict or an unexpected exception occurs, `plugin-errors.log` records it and the hook still exits `0`.

### Sequence diagram

```mermaid
sequenceDiagram
    autonumber
    participant Host as Coding-agent host
    participant D as dispatcher.py
    participant E as EvidenceStore
    participant AS as archive_sync
    participant AR as ArchiveStore
    participant AI as ArchiveIndex
    participant R as provenance.Registry
    participant AU as autoschedule + handoff
    participant W as flush_worker.py

    Host->>D: stdin JSON hook payload
    D->>D: read_payload, canonicalize(payload)
    D->>D: log_payload redacted and bounded
    D->>E: record session/prompt/tool/assistant events
    alt action is stop or session-end
        D->>AS: sync_archive_and_index(cfg, session_id, hook_input, repo)
        AS->>R: get_session + resolve transcript
        AS->>AR: append [cursor,size) bytes + meta.json
        AS->>R: upsert_session(metadata) + set_archive_path
        AS->>AI: index_archive parse archive -> FTS upsert
        AS-->>D: status, appended_bytes, indexed
        D->>AU: schedule_after_stop(periodic or idle)
    else action is flush or notify
        D->>AU: reconcile + enqueue handoff
    else action is user-prompt
        D->>E: record_user_prompt
        D-->>Host: optional additionalContext from recall
    end
    AU->>AU: write pending digest.json with O_EXCL
    AU->>W: spawn detached flush_worker.py
    W-->>D: extraction continues in separate process
```

---

## 2. Automatic memory extraction

This is the normal capture-to-Memory pipeline. It starts from a pending handoff created in [scenario 1](#1-a-conversation-containing-new-information) and produces durable memory points plus provenance, archive/FTS, and lifecycle updates.

### Entry point

- `adapter/core/flush_worker.py::main` runs as a detached process for one handoff path.
- It receives the handoff path as `sys.argv[1]`; `hook_runner._launch_handoff` renames `.json` to `.running`, opens `flush-worker.log`, copies harness environment variables, and spawns the worker with detached flags.
- The worker calls `memory_core.checkpoint_session(store, hook_input, reason)`. `checkpoint_session` calls the module-level `flush_session`, which is rebound by `local_swap.apply` (applied at the bottom of `memory_core.py`) to `local_swap.local_flush_session`.
- `local_flush_session` calls `capture.capture_session`, which is the single shared extraction path for live flush and backfill.

### Functions and modules involved

| Stage | Source and function | Behavior |
|---|---|---|
| Worker read | `adapter/core/flush_worker.py::main` | Reads handoff JSON; handles corrupt handoff; waits `delay_seconds`; sets `MEM0_CODE_HANDOFF_PATH`; copies handoff `capture_context` into `hook_input["_capture_context"]`. |
| Flush preparation | `local_swap.local_flush_session` → `memory_core.EvidenceStore.prepare_flush` | Resolves session/repo via capture context or `store.repo_for_session`; claims unpicked events into a flush packet; creates `flushes` row and tags events; returns `packet_id, events`. |
| Capture dispatch | `capture.capture_session` | Opens `provenance.Registry`, reads session row/parser/cursor, resolves transcript, parses incremental bytes, archives, normalizes, redacts, calls `Memory.add`, links provenance, advances cursor, runs reinforcement/dedupe, updates Dream counter. |
| Transcript location | `capture.resolve_transcript` → `transcript.resolve` | Existing registry `transcript_path` wins if it still exists; otherwise the ordered transcript resolver runs. |
| Parser | `adapter/mem0_adapter/parsers/get_parser(parser_name)` | Chooses Copilot, Claude Code, Codex, or local chatsessions parser; `parse(target, cursor)` returns `ParsedSession` with records, events, new offset, stats, metadata. |
| Session metadata | `Registry.get_session` / `upsert_session` | Merges workspace/project/repo/branch/session_start/parser/version/host/title/transcript path/kind/status each pass. |
| Archive + index | `capture.capture_session` → `archive_sync.sync_archive_and_index` and `ArchiveStore.copy_checkpoint` | Archives new bytes (with archive cursor), copies compaction checkpoints, updates registry archive path, refreshes FTS. |
| Normalization | `normalizer.to_messages` / `chunk_messages` | Converts records to role/content messages; bounds tool args/results; strips previously injected recall spans; excludes memory-tool results by default; chunks by turn boundaries under `MAX_EXTRACTION_INPUT_TOKENS=24000`. |
| Redaction | `llm_provider.redact_before_egress` | Replaces home paths with `~` when enabled and scrubs secrets immediately before the LLM/Memory call. |
| Extraction call | `llm_provider.memory(cfg)` → `Memory.add(batch, user_id=cfg.user_id, run_id=session_id, metadata=md, prompt=INSTRUCTIONS)` | Calls the configured provider and Mem0 stack; uses serial `Memory.add` batches. |
| Metadata | `capture.build_metadata`, `capture.strip_identity_keys` | Builds provenance metadata from repo/parsed session/row/event range; strips identity keys (`user_id`, `agent_id`, `run_id`, `actor_id`) because identity travels as add arguments. |
| Provenance link | `Registry.link_memory` | Links each returned ADD/UPDATE memory ID to machine/session/event range/text hash/tags/capture span. |
| Cursor advance | `Registry.advance_cursor` | Advances extraction cursor only after all batches succeed; records bytes/events/lines skipped/content hash/status. |
| Reinforcement | `reinforce.run_pass`, `reinforce.observe_recalls` | Searches dense-cosine neighbors, records encounters/conflicts/archives redundant new memories, updates survivor payload/state, records recall-observed encounters. |
| Dedupe post-pass | `dedupe.run_post_pass` | Applies configured duplicate band to newly added active memories: no-op/guard, mark near-duplicates, or merge + tombstone. |
| Dream trigger | `capture._dream_after_capture` | Increments shared ledger `dream_counters.adds_since_last_run`; evaluates `runctl.maybe_spawn_idle_run` and may spawn a delayed idle Dream process. |
| Worker completion | `local_swap.local_flush_session` / `flush_worker.main` | Updates `flushes` with status/error, records `operations`, emits a result line, removes handoff on terminal status or returns `.running` to `.json` for retry. |

### Data transformations

1. **Handoff JSON** contains `hook_input`, `reason`, `attempts`, `session_id`, `repo_id`, optional `capture_context`, `delay_seconds`, `wait_for_inflight`; worker moves `capture_context` into `hook_input["_capture_context"]`.
2. **Flush packet selection**:
   - `prepare_flush` selects events with `flush_id IS NULL` for the repo/session, ordered by id.
   - `select_checkpoint_events(force=reason != "periodic")` stops at a completed exchange boundary once `CHECKPOINT_EXCHANGES=5`, `CHECKPOINT_MESSAGES=10`, or `CHECKPOINT_SOURCE_CHARS=40000` is met; periodic requests return an empty selection if no threshold is reached, while non-periodic requests force the available events.
   - Packet ID is SHA-256 of `repo.identity \0 session_id \0 event_start \0 event_end` (first 32 chars); events are tagged with `flush_id`.
3. **Transcript bytes to parser records**:
   - Cursor comes from `provenance.sessions.cursor`; `parser.parse(parse_target, cursor)` reads only new bytes.
   - If `parsed.new_offset == cursor` and no compaction checkpoint exists, return `nothing-to-flush`.
   - If `parsed.new_offset < cursor` (truncated/rotated), restart span and archive range at `0`.
   - `span_sha256` is computed over the live byte range `[span_start, span_end]` and stored with ADD provenance; compaction checkpoints are copied to archive `checkpoints/`.
4. **Parser records to messages**:
   - User text is preserved; assistant text and reasoning are preserved according to `exclude.reasoning_text`; tool args/results are bounded (`MAX_COMMAND_CHARS=2000`, `MAX_RESULT_CHARS=2500`); memory-tool results are elided when `exclude.memory_tool_results` is true.
   - Previously injected recall lines of at least 30 chars are replaced with `[mem0-recall elided]`.
   - Messages are chunked into turn groups at user-message boundaries and packed under `MAX_EXTRACTION_INPUT_TOKENS=24000` estimated tokens.
5. **Redaction** replaces home path with `~` and scrubs secret patterns; if normalization yields no messages, cursor advances and the result is `nothing-to-flush`.
6. **Memory extraction results**: Mem0 `Memory.add` returns result items with `event` (`ADD`/`UPDATE` and possibly others), `id`, `memory`, `hash`. ADD IDs are collected as new memories; all ADD/UPDATE IDs are linked to provenance.
7. **Metadata for each batch** includes `source_agent`, `host`, `session_id`, workspace/project/repo root/git remote/branch/git SHA (when available), `session_start`, `first_seen_at`, `last_seen_at`, `encounter_count=1`, `origin`, `machine`, `capture_version`, `parser_version`, `event_range`, `dirs`, `provenance_quality`, and optional inline user hashtags. `event_range` is indexed against the normalized message batches.
8. **Message-only Codex path** (`_capture_message_only`): when no transcript is found and parser is `codex-jsonl`, `parsers.codex.parse_message_only(hook_input)` creates records from the notify payload; `ArchiveStore.write_messages` writes `messages.jsonl`; FTS is indexed; normalization/redaction/`Memory.add` proceeds without a byte cursor and with `provenance_quality="message-only"`.

### Database operations

- **`evidence.sqlite3`**
  - `prepare_flush`: reads `events`, creates or resumes `flushes` rows, sets `events.flush_id`, updates attempts/status on retry/give-up, releases events at max attempts.
  - `local_flush_session`: `update_flush(packet_id, status, error)`, `operation(...)` row for the flush and duration/success/item count, `flush_record` for attempt count; worker reads/writes `settings` only indirectly via recall tracking.
  - `_dream_after_capture`: reads `dream_counters.adds_since_last_run` and `dream_checkpoints.last_completed_at`; `ledger.increment_adds` increments the shared-ledger counter.
- **Archive files**
  - `archive_sync.sync_archive_and_index`/`capture` append new bytes to `archive/<machine>/<sid>/events.jsonl`, update `meta.json`, copy `checkpoints/`, and index into `archive-index.db` `conv`.
  - Message-only path writes `archive/<machine>/<sid>/messages.jsonl`.
- **`provenance.db`**
  - `sessions`: `get_session`/`upsert_session` updates parser metadata, title, host, workspace, project, repo, branch, session start, transcript path/kind, archive path, status; `advance_cursor` updates extraction cursor/bytes/event_count/lines_skipped/content_hash.
  - `memories`: `link_memory` for ADD/UPDATE; UPDATE preserves original `session_id`, widens/sets event range/hash, keeps existing tags unless new tags; ADD stores capture span; optional `tags_json` from user hashtags.
  - `dup_marks` / `tombstones` / `sync_log` may be written by dedupe/reinforcement below.
  - `sync_log` records provider/reinforce/dedupe messages through `Registry.log` when paths log errors.
- **Shared ledger (`memory-ledger.db`)**
  - Reinforcement inserts `memory_encounters` (sources such as `capture_dedupe`, `recall_observed`, `recall_echo` where uncounted), updates `memory_state` via `upsert_state`, and inserts `memory_edges` (`possible_conflict`, `recurrence_of`).
  - `_dream_after_capture` increments `dream_counters.adds_since_last_run`.
- **Qdrant**
  - `Memory.add` creates/updates memory points and vectors through the configured stack/provider.
  - Reinforcement `_refresh_survivor` patches survivor payload via `payload_ops.patch_payload(..., lock_held=True)` and archives redundant new memory payload (`archived=true`, `dream_state=deduped`, `superseded_by=survivor_id`) when no new entities exist.
  - Dedupe merge band calls `Memory.update` on survivor and `Memory.delete` on duplicate under `qdrant_write_lock`.
- **Logs**
  - `flush-worker.log` receives the worker's result line and logs; provider errors are also written through `Registry.log` and `platforms.log_stderr`.

### External API calls

- **Extraction LLM** through `Memory.add`: provider selected by `llm_provider.select_provider` and resolved through `build_mem0_config`/local stack; calls happen only after redaction and only when messages are non-empty.
- **Embedding + Qdrant** through the Mem0 stack for `Memory.add`; also `recall.Searcher.search_similar` (fastembed + Qdrant REST) for reinforcement and dedupe scans when enabled.
- **Qdrant REST direct** through `payload_ops.patch_payload` and `qdrant_rest.QdrantRest` for survivor/archive payload updates, deletes in dedupe, and related CAS operations.
- **No Mem0 cloud API or telemetry** is called; the vendored core's cloud `flush_session` is replaced by `local_swap`, and telemetry is disabled. The configured extraction provider can still be a deliberately configured remote LLM (with the caveats in [SECURITY.md](SECURITY.md)); inherited stack/Qdrant endpoints are not egress-checked.

### Final output

- `flush_worker` emits one JSON status line (captured into `flush-worker.log` by hook launch; direct invocation writes stdout). The result includes `status`, `memory_count`, `memory_ids`, `archived_bytes`, `duration_ms`, dedupe details, `packet_id`, `session_id`, `reason`, `reason_code`, `attempt`, and `data_dir` as applicable.
- Terminal statuses (`semantic-succeeded`, `explicitly-stored`, `nothing-to-flush`) remove the handoff; retryable statuses revert `.running` to `.json` for the next attempt.
- Persistent side effects: new Qdrant memory points, linked provenance rows, updated archive and FTS, updated extraction cursor, shared ledger encounters/state/edges, optional dedupe marks/tombstones, and updated flush evidence.

### Sequence diagram

```mermaid
sequenceDiagram
    autonumber
    participant H as Handoff file and worker spawn
    participant W as flush_worker.py
    participant L as local_swap.local_flush_session
    participant E as EvidenceStore
    participant C as capture.capture_session
    participant R as provenance.Registry
    participant P as parser + normalizer
    participant A as archive_sync + ArchiveIndex
    participant M as llm_provider.memory
    participant Q as Qdrant + stack
    participant LD as shared ledger

    H->>W: .running handoff path
    W->>W: read JSON, wait delay, copy capture_context
    W->>L: checkpoint_session -> rebound local_flush_session
    L->>E: prepare_flush(repo, session_id, reason)
    E-->>L: packet_id + selected events or nothing-to-flush
    L->>C: capture_session(session_id, cfg, repo, store, hook_input)
    C->>R: get_session + read parser/cursor
    C->>C: resolve_transcript + parser.parse(target, cursor)
    C->>R: upsert_session(metadata)
    C->>A: archive append + registry archive path + FTS upsert
    C->>P: to_messages + injected span strip
    C->>P: redact_before_egress
    loop batches from chunk_messages
        C->>M: Memory.add(batch, metadata, prompt)
        M->>Q: embed and write memory points
        C->>R: link_memory(ADD/UPDATE id, event range, hash, span)
    end
    C->>R: advance_cursor(new_offset)
    C->>LD: reinforce run_pass / observe_recalls encounters and edges
    C->>Q: reinforcement and dedupe payload updates/deletes
    C->>LD: _dream_after_capture increments adds counter
    C-->>L: status, memory IDs, dedupe, archived bytes
    L->>E: update_flush + operation
    W-->>H: remove terminal handoff or requeue .json
```

---

## 3. Manual memory creation

Manual memory creation is the synchronous MCP `memory_add` tool. It is the provenance-aware way for an agent or user to save a durable fact without waiting for a flush worker.

### Entry point

- MCP client sends `tools/call` with name `memory_add` over stdio to `adapter/mem0_adapter/conversation_mcp.py::main`.
- `handle_request(message, ctx)` routes `tools/call` to `_dispatch(ctx, name, arguments, params)`, which calls `call_memory_add(ctx, arguments, params)`.
- `ConversationContext` is created at MCP server startup with `cfg`, a federated registry/archive index (unless injected), and `mcp_audit` configured from `mcp_audit.configure(cfg)`.

### Functions and modules involved

| Stage | Source and function | Behavior |
|---|---|---|
| Request parse | `conversation_mcp.py::handle_request`, `_as_object`, `_reject_unknown`, `_require_str`, `_optional_str` | Requires `content`; allows only `content`, `category`, `cwd`, `verbatim`, `tags`; rejects unknown keys; content capped at 20,000 chars. |
| Category validation | `conversation_mcp.call_memory_add` + `categories.USER_WRITABLE` / `RESERVED` | Accepts user-writable categories; rejects reserved `synthesized_knowledge` with an instructional tool error; rejects unknown category. |
| Verbatim decision | `tags.has_fenced_code`, `tags.merge_tags` | Explicit boolean wins; otherwise fenced code block length <= 4000 defaults to verbatim. Explicit tags merged with inline `#hashtags` outside code fences. |
| Session resolution | `session_context.resolve_active_session(cfg, cwd, meta=params)` | Order: `MEM0_SESSION_ID`/`MEM0_CODE_SESSION_ID` env -> `params._meta` or Codex nested metadata session keys -> recent evidence rows for cwd/recency with live-transcript freshness -> synthetic `manual-YYYYMMDD`. Never raises. |
| Repo context | `ConversationContext.repo_for(cwd)` → `memory_core.resolve_repo(cwd)` | Best-effort repo/project identity; failures return `None`. |
| Session row | `session_context.ensure_session(ctx.registry, cfg, ref, repo=repo, workspace_path=cwd)` | Creates minimal registry session row if absent (`parser="manual"` for synthetic manual sessions; otherwise configured parser label). |
| Archive sync | `archive_sync.sync_archive_and_index(cfg, session_id, hook_input={"cwd": cwd}, registry=..., repo=repo)` | Runs only when `ref.source != "manual"`; may return `ok`, `rotated`, `no-transcript`, error, etc. |
| Metadata build | `call_memory_add` + `capture.strip_identity_keys` | Builds metadata with `source_agent`, `host`, `session_id`, `workspace_path`, `project_id`, `repo_root`, `git_remote`, `branch`, `session_start`, `first_seen_at`, `last_seen_at`, `encounter_count=1`, `origin="live"`, `machine`, `capture_version`, `provenance_quality`, `memory_source="memory_add"`, optional category/tags/verbatim. |
| Message prep and redaction | `memory_core.redact`, `llm_provider.redact_before_egress` | Verbatim path redacts only with `memory_core.redact` and sets `infer=False`; non-verbatim path redacts egress and sets `infer=True` with `MEMORY_ADD_INSTRUCTIONS`. |
| Memory add | `llm_provider.memory(cfg).add(...)` under `capture._begin_alias_insert` | Calls configured Mem0 `Memory`; falls back to `add` without `prompt` kwarg on `TypeError`; catches provider failure and returns retryable result. |
| Provenance link | `ctx.registry.link_memory` | Links every returned ID to the resolved session (`machine_id`, `session_id`, tags); preserves original session on conflict. |
| Reopen status | `reopen.status_for(metadata, ctx.registry)` | Computes `reopen_kind`, `reopenable`, command/archive/UI/reason fields for response. |
| Audit | `handle_request` finally block → `ctx.audit.record(...)` | Writes one redacted bounded MCP audit line regardless of success/error. |

### Data transformations

1. **Tool arguments** are validated and bounded; `content` is stripped/truncated to 20,000 chars; `tags` normalized to lowercase slug format max 20; `category` validated; `cwd` comes from tool argument or Codex `_meta` workspace.
2. **Session reference** becomes a `SessionRef` (`source`: `env`, `meta`, `hook`, or `manual`; `matched_on`: `cwd`, `recency`, `none`; `confidence`, `ambiguous`, `workspace_path`, `repo_root`).
3. **Content note** becomes:
   - verbatim: one redacted user message, `infer=False` (no LLM splitting/rewriting);
   - non-verbatim: one redacted user message plus `MEMORY_ADD_INSTRUCTIONS` prompt, `infer=True`.
4. **Metadata** becomes the Mem0 point's provenance fields; identity keys are stripped from metadata and passed as `user_id`/`run_id` arguments.
5. **Memory IDs** returned by `Memory.add` are linked to the resolved active session; response includes session source/match, quality (`manual`/`full`/`metadata-only`), archive path from sync, reopen status, verbatim flag, and merged tags.

### Database operations

- **`provenance.db`**
  - `ensure_session` inserts a missing session row with origin `live`, source agent/host, parser (`manual` for synthetic manual), parser version `"1"`, workspace/project/repo/branch, session start, manual title if manual, and `archive_path=None`.
  - For a non-manual active session, `archive_sync` upserts session metadata, appends archive bytes if needed, sets archive path, and indexes FTS.
  - `link_memory` inserts/updates `memories` rows for every returned ID with session/machine, tags; does not rewrite an existing memory's original session on conflict.
- **MCP audit JSONL**
  - `mcp_audit.record` appends an audit line for `memory_add` with `server="mem0-companion"`, tool, status, duration, redacted/bounded argument/result summary, client/connection/pid metadata; falls back to local logs if primary audit dir is unavailable.
- **Qdrant**
  - `Memory.add` writes/updates points and vectors through the configured stack/provider; no direct adapter payload patch occurs in `memory_add`.
- **No shared ledger write** is performed by `memory_add` itself (the memory has provenance; Dream/lifecycle state gets populated by reinforcement or Dream later). The evidence store is read only for session resolution.

### External API calls

- **Extraction LLM** (`infer=True`): calls configured provider through `llm_provider.memory` after egress redaction.
- **Local stack/Qdrant**: Mem0 `Memory.add` embeds and writes via stack embedder/vector store.
- **Embeddings** come from the stack, not the extraction LLM; verbatim `infer=False` avoids an extraction LLM split/rewrite but still writes through Mem0 stack.
- **No host transcript LLM call**; archive sync touches local files and SQLite only.
- **Tool error handling**: validation/provider failures return `isError: true` or a structured `status="error", retryable=true` payload rather than a traceback.

### Final output

- MCP `tools/call` result content is JSON text (not an exception): either
  - `{"status":"ok","memory_ids":[...],"session_id":...,"session_source":...,"session_match":...,"provenance_quality":...,"archive_path":...,"reopen":{...},"verbatim":bool,"tags":[...]}`, or
  - `{"status":"error","retryable":true,"reason":...,"memory_ids":[],"session_id":..., ...}` for provider failure.
- Validation errors (`ToolInputError`) become an MCP result with `isError=true` and the error text; unexpected exceptions become a generic `Conversation tool failed: ...` error result. One MCP audit line is always recorded.

### Sequence diagram

```mermaid
sequenceDiagram
    autonumber
    participant Agent as MCP client or agent
    participant S as conversation_mcp.py
    participant C as ConversationContext
    participant SC as session_context
    participant R as provenance.Registry
    participant AS as archive_sync
    participant LP as llm_provider
    participant M as Memory client
    participant Q as Qdrant + stack
    participant AU as mcp_audit

    Agent->>S: tools/call memory_add(content, cwd, tags, category, verbatim)
    S->>S: validate args, category, tags, verbatim rule
    S->>SC: resolve_active_session(cfg, cwd, meta)
    SC-->>S: SessionRef(session_id, source, match)
    S->>C: repo_for(cwd)
    S->>R: ensure_session(ref)
    alt non-manual active session
        S->>AS: sync_archive_and_index(session_id, ...)
        AS->>R: upsert session metadata + archive path + FTS
    end
    S->>S: build metadata, strip identity keys, redact content
    S->>LP: memory(cfg)
    LP-->>S: Memory instance for stack or remote provider
    S->>M: add(..., infer, metadata, prompt)
    M->>Q: extract/embed/write memory points
    M-->>S: results with memory IDs
    S->>R: link_memory(id, machine, session, tags)
    S->>S: reopen.status_for(metadata, registry)
    S-->>Agent: JSON result with memory_ids and provenance
    S->>AU: record tools/call audit line
```

---

## 4. Memory storage and indexing

This scenario describes where a memory lives and how it is indexed after a write, independent of whether the write came from capture or MCP.

### Entry point

There is no standalone "storage" command; storage is the side effect of these entry points:

- `capture.capture_session` after `Memory.add` returns `ADD`/`UPDATE` results.
- `conversation_mcp.call_memory_add` after `Memory.add`.
- `conversation_mcp.call_memory_update` / `call_memory_delete` and `local_swap._local_forget_repo` for updates/deletes.
- `reinforce.run_pass`/`observe_recalls` and `dedupe.run_post_pass` for automatic lifecycle changes.
- `dream` Stage 10 commit (`committer.commit_operations` → `commit_core.commit`) for Dream artifacts and patches.
- `archive_sync.sync_archive_and_index` / `capture.capture_session` for transcript archives and FTS.

### Functions and modules involved

| Data domain | Source and function | Behavior |
|---|---|---|
| Memory vector point | `llm_provider.memory(cfg).add` / `.update` / `.delete` | Mem0 stack/provider writes Qdrant point vectors/payloads and optional stack history DB. |
| Memory payload CAS/patch | `payload_ops.token`, `payload_ops.get_points`, `payload_ops.patch_payload` | Qdrant REST retrieve/set_payload under `qdrant_write_lock`; increments `rev`; token is `{hash, updated_at, rev}`. |
| Qdrant REST access | `qdrant_rest.QdrantRest`, `scroll_filtered_records` | Scroll/retrieve/set payload/delete/upsert/snapshot and payload-index creation helpers. |
| Provenance index | `provenance.Registry.link_memory` and `provenance.db` | Maps memory ID to machine/session/event range/text hash/tags/capture span; stores sessions/machines/tombstones/dup marks. |
| Transcript archive | `archive.ArchiveStore`, `archive_sync.sync_archive_and_index` | Raw transcript bytes and metadata on disk. |
| Conversation FTS | `archive_index.ArchiveIndex` / `index_archive` | FTS5 `conv` row per session over archived text and metadata. |
| Shared ledger | `ledger.Ledger`, `memory_state`, `memory_encounters`, `memory_edges` | Lifecycle state, encounter aggregates, relation edges, Dream artifacts/lineage/journal. |
| Reopen index/projection | `reopen.status_for`, `scopes`, `federation` | Computed at read time from registry + payload metadata; not a separate index. |
| Orientation/wiki projections | `orientation.index_path`, `dream/wiki.py` | Optional generated JSON/Markdown artifacts that cite active atomic memory IDs. |

### Data transformations

1. **Conversation or note text** → `Memory.add` extraction → one or more memory objects with:
   - a point ID,
   - memory text (`data` field on Qdrant payload; `memory` in API response),
   - dense vector (stack embedder) and potentially sparse/BM25 representation used by recall,
   - payload metadata.
2. **Metadata** is flattened onto the point payload by Mem0; adapter readers expect:
   - core fields: `data`, `hash`, `created_at`, `updated_at`, optional `user_id`, `agent_id`, `run_id`, `actor_id`, `role`, `expiration_date`;
   - provenance fields: `session_id`, `machine`/`machine_id`, `host`, `source_agent`, `workspace_path`, `project_id`, `repo_root`, `git_remote`, `branch`, `git_sha`, `session_start`, `first_seen_at`, `last_seen_at`, `encounter_count`, `origin`, `event_range`, `dirs`, `provenance_quality`, `capture_version`, `parser_version`, optional `memory_source`, `categories`, `category`, `tags`, `verbatim`;
   - lifecycle/Dream fields when present: `origin="dream"`, `dream_kind`, `epistemic_status`, `dream_state`, `decay_factor`, `superseded_by`, `valid_until`, `scope_qualifier`, `derivability`, `conflict_group_id`, `source_memory_count`, `source_session_count`, `source_memory_ids`, `dream_run_id`, `dream_proposal_id`, `rev`.
   - Adapter writes identity only as Mem0 add arguments / Qdrant payload top-level fields; `strip_identity_keys` removes duplicate identity keys from metadata dictionaries.
3. **Vector index**:
   - Mem0 stack writes the point into the configured Qdrant collection with dense vectors; the local stack may also use sparse/BM25 data for hybrid recall.
   - `recall.Searcher` reads the same collection using its own embedder (fastembed dense model + `Qdrant/bm25` sparse model) and returns memory dicts.
   - `qdrant_rest.ensure_payload_indexes(cfg)` can create keyword/bool indexes for `archived`, `origin`, `dream_state`, `categories`, `project_id`, and `tags` (helper exists; callers are operational/stack setup, not automatic on every write).
4. **Provenance record**:
   - `memories` row: `memory_id`, `machine_id`, `session_id`, `event_range_start/end`, `text_hash`, `tags_json`, `sync_state`, timestamps, capture cursor/span fields for full capture.
   - `sessions` row supplies archive path, title, workspace, project, host, parser, and offsets; `machines` supplies machine labels.
5. **Archive + FTS**:
   - Raw bytes are stored in `archive/<machine>/<session>/events.jsonl` (or `messages.jsonl`); parsed archive produces `conv` FTS row with `user_text`, `assistant_text`, `title`, and session metadata.
6. **Shared lifecycle ledger**:
   - `memory_state` holds normalized lifecycle fields (`kind`, owner/origin session, archived, `dream_state`, epistemic status, confidence, decay factor, counters, superseded/valid/scope/conflict fields, categories JSON, last-dreamed hash/run).
   - `memory_encounters` holds counted encounter rows (`capture_dedupe`, `recall_observed`, `recall_verified`, `dream_merge`; `recall_echo` uncounted).
   - `memory_edges` holds relation edges (`recurrence_of`, `possible_conflict`, `supersedes`, `contradicts`, `corrects`, `consolidated_from`, `synthesized_from`, `procedure_from` where emitted).

### Database operations

- **Qdrant**: point write/update/delete via Mem0 `Memory`, or direct `QdrantRest.retrieve/set_payload/upsert/delete` under adapter locks for CAS patch, Dream commit/recovery/GC, and migration.
- **`provenance.db`**: `memories` insert/update via `link_memory`; `sessions` metadata/cursor/archive path; `tombstones` and `dup_marks` on deletes/dedupe; `sync_log` for sync/duplicate metrics.
- **`archive/` files**: append bytes, meta JSON, checkpoints, message-only `messages.jsonl`.
- **`archive-index.db`**: FTS5 `conv` delete+insert per session.
- **`memory-ledger.db`**: `memory_state`, `memory_encounters`, `memory_edges`, `dream_artifacts`, `dream_lineage`, `dream_journal` for Dream-created or Dream-modified state.
- **`evidence.sqlite3`**: `retrievals` rows record which memory IDs were injected into a session; `operations` records search/flush operations; `settings` holds transient flags/budgets.
- **Logs/audit**: `logs/hooks.jsonl`, `flush-worker.log`, `mcp_log_dir/mcp-*.jsonl`; Dream logs/backups under shared Dream dir.

### External API calls

- **Mem0 stack/Qdrant**: point storage and vector indexing; Qdrant REST used directly where the adapter needs exact payload control (CAS patch, Dream, GC, migration, snapshots).
- **Embedder**: stack embedder during `Memory.add`/update; `fastembed` local models in `recall.Searcher` and the warm bridge.
- **No extraction LLM** is invoked by the storage/index operation itself; it is part of capture/manual creation before storage.
- **Stack history DB**: if configured in the Mem0 stack config, Mem0 may write its own history database; the adapter does not manage or migrate that file.

### Final output

- A durable Qdrant point (or updated/deleted point) and vector; a provenance registry row (or tombstone/dup mark); an archived transcript/FTS row when archived capture was involved; shared-ledger state/encounter/edge/artifact updates when capture reinforcement, dedupe, or Dream wrote them; and any generated orientation/wiki projections.

### Sequence diagram

```mermaid
sequenceDiagram
    autonumber
    participant Src as Capture or MCP or Dream
    participant Mem as Memory API
    participant Q as Qdrant
    participant PO as payload_ops / QdrantRest
    participant P as provenance.db
    participant A as archive + FTS
    participant L as shared memory-ledger.db
    participant R as recall / bridge readers

    Src->>Mem: add or update or delete(point, text, metadata)
    Mem->>Q: upsert point vector and flattened payload
    Mem-->>Src: result id, memory text, hash
    Src->>P: link_memory(id, machine, session, event range, hash, tags, capture span)
    Src->>A: archive_sync append transcript + FTS conv row
    Src->>L: reinforcement/dedupe/Dream write state, encounters, edges, artifacts
    Src->>PO: optional payload CAS patch or delete under lock
    PO->>Q: retrieve / set_payload / delete with rev increment
    R->>Q: dense and BM25 search or payload read
    R->>P: registry provenance, reopen status, dup marks
    R-->>R: rank, dedupe, format or return memory rows
```

---

## 5. Memory retrieval when a user asks a question

There are two user-facing retrieval paths:

- **Hook recall** on a user prompt (first-prompt recall, configured trigger phrases, hashtag prompts, or automatic mid-session recall).
- **MCP `memory_search`** when an agent explicitly calls the companion tool.

Both share `local_swap.local_search_memories` and `recall.Searcher`/warm bridge.

### Entry point

**Hook path:**

- Host sends `user-prompt` to `dispatcher.py main` → `dispatcher.run("user-prompt", ...)` → `_handle_user_prompt(store, payload, cfg, search_fn, dialect=...)`.
- `memory_core.record_user_prompt` records the prompt event and returns `(repo, session_id, prompt, is_first)`.
- Orientation block is optionally built from `<shared_dir>/dream/dream-index.<safe_user>.json` (`orientation.load_index` / `build_block` / `register_lines`).
- Decision: `trigger.should_search` for explicit/first-prompt search, otherwise `trigger.should_auto_recall` and `_auto_recall_budget_ok` for automatic mid-session bridge recall.
- `search_fn` defaults to `dispatcher._default_search` → `local_swap.local_search_memories(..., operation="recall")`; automatic mid-session uses `dispatcher._auto_search` with `retrieval="bridge_only"`, `top_k=3`, bridge timeout 120 ms, `min_semantic=0.78`.
- `recall.format_recall` renders bounded context; `_emit` returns the host dialect object.

**MCP path:**

- `adapter/mem0_adapter/conversation_mcp.py::handle_request` receives `tools/call` `memory_search`.
- `call_memory_search(ctx, arguments, params)` validates `query`, `top_k` (1–20), `scope`, `category`, `run_id`, `tags`, `tag_match`, `cwd`; resolves `repo = ctx.repo_for(cwd)` where `cwd` is explicit or Codex `_meta` workspace; calls `session_context.resolve_active_session` for pull tracking.
- Calls `local_swap.local_search_memories(None, repo, None, query, ..., operation="mcp-memory-search")`; records pulls via `_record_pull` when the session is not manual; enriches rows via `_with_registry_provenance` and `_memory_row`; audit logs the call.

### Functions and modules involved

| Function | Source | Behavior |
|---|---|---|
| Prompt decision | `trigger.should_search` | First prompt searches if length >= `min_query_chars` (default 20); later prompts search only if `on_demand_recall.enabled` and trigger regex (`cfg.trigger_regex()` from phrases) or inline hashtags match. |
| Auto recall decision | `trigger.should_auto_recall` | Non-first, `recall_mid_session.enabled`, not acknowledgement (`ack_phrases`, punctuation stripped), passes on min prompt chars (default 25), error token, or orientation topic keyword. |
| Orientation | `orientation.load_index`, `build_block`, `register_lines`, `topic_keywords` | Reads schema-version-2 index; renders pins/user/profile/projects/constraints/topics with age/staleness and size budget; registers orientation lines as injected evidence with `orientation:<hash>` IDs. |
| Search orchestration | `local_swap.local_search_memories` | Resolves scope/filters, fetches hits, attaches reopen status, post-filters category/tags/dup marks, ranks, deduplicates sessions, applies evidence unseen filtering, returns `MemorySearchResult`. |
| Filter construction | `scoping.resolve_scope`, `scoping.build_search_filters`, `recall.build_qdrant_filter`, `recall.with_exclusions` | Scope -> Qdrant filter; optional `run_id`, project/dir narrowing; tag filters; archive exclusion. |
| Retrieval transport | `local_swap._retrieve_hits`, `recall.Searcher.search`, `bridge.bridge_search` | Warm bridge path if configured/available, otherwise cold fastembed + Qdrant REST hybrid search. |
| Ranking | `recall.score_and_rank`, `recall.rank`, `recall.dedupe_same_session` | Hybrid score, confidence/recency/project/tag/recurrence/decay/epistemic weighting, same-session cap. |
| Formatting/output | `recall.format_recall`, `dispatcher._emit`, `conversation_mcp._memory_row` | Hook text with session/date/host/workspace/project/title/tags/reopen footer; MCP JSON rows with provenance/reopen fields. |
| Evidence tracking | `EvidenceStore.mark_injected`, `unseen`, `operation`, `_auto_recall_budget_ok`/`consume` | Tracks injected IDs and operation latency; enforces `max_injections_per_session` (default 8). |

### Data transformations

1. **Prompt query** is redacted by `record_user_prompt`, bounded to 6000 characters, then converted to:
   - explicit tag/hashtag filters (`tags.extract_hashtags`) for ranking;
   - scope filters over `user_id`, optional `run_id`, `project_id`, `dirs` contains;
   - category/tag hard filters when supplied.
2. **Cold retrieval (`recall.Searcher.search`)**:
   - loads fastembed dense `TextEmbedding(model_name=<topology embed_model>)` and `SparseTextEmbedding("Qdrant/bm25")`;
   - POSTs dense search and optional BM25 sparse search to Qdrant `/collections/<collection>/points/search` with `with_payload=True`, internal over-fetch `max(limit*4, 60)`;
   - normalizes BM25 scores; `score_and_rank` gates semantic score at threshold (default 0.1) and computes additive hybrid score `(semantic + bm25 + entity_boost) / max_possible`;
   - converts scored points to memory dicts with `id`, `memory`/`data`, `hash`, `created_at`, `updated_at`, `score`, `semantic_score`, promoted keys, and remaining `metadata`.
3. **Warm bridge retrieval (`bridge.py`)**:
   - `mode="bridge_only"` (automatic mid-session) returns `[]` when `warm_bridge=false` or bridge is not alive; spawns async bridge and returns empty rather than waiting.
   - normal mode checks bridge health; `ensure_bridge` may wait up to 4 s for spawn; bridge search timeout defaults to `bridge_search_timeout_ms` (1500 ms); falls back to cold `Searcher` when `bridge_fallback=true`.
   - bridge endpoint `/search` calls the same `Searcher.search` and returns `{results: [...]}`.
4. **Post-processing**:
   - `_attach_reopen_status` attaches reopen status per hit via federated registry, degrading per hit to non-reopenable.
   - exact category and tag post-filters mirror Qdrant filters (and enforce them for test doubles).
   - IDs returned by `provenance.Registry.dup_marked_ids()` are removed.
   - `recall.rank` computes `min(1.0, (0.65*vector + 0.25*recency + 0.10*project + explicit hashtag bonus + plain-query tag bonus + recurrence) * decay * epistemic_weight)` where decay floor is 0.40, recurrence is `min(0.06, 0.02*log2(encounter_count))` for count >= 2, and weights are `0.95` for `inferred`, `0.97` for `unverifiable`.
   - optional `min_semantic` filter; `dedupe_same_session(max_per_session=2, sibling_min_score=0.72)` keeps first hit per session and only keeps later hits at/above sibling score; `manual-*` and `memory_add` memories are never collapsed.
5. **Evidence and output**:
   - explicit recall queries (`is_explicit_recall_query`) bypass the already-shown filter but still mark injected; other hook-tracked queries use `store.unseen(session_id, repo.identity, ranked)` then `mark_injected`.
   - auto recall consumes per-session budget setting `mem0.auto_recall:<session_id>` when memories are produced.
   - hook output is a bounded recall block with one header per consecutive same-session group or artifact header for Dream artifacts; MCP output is a list of structured rows.

### Database operations

- **`evidence.sqlite3`**
  - `record_user_prompt` inserts a `user_prompt` event and checks whether a previous prompt exists (`is_first`).
  - `mark_injected` inserts/replaces `(session_id, repo_id, memory_id)` rows in `retrievals` with rank, score, bounded memory text, `injected_at`; `unseen` reads these rows to filter repeats.
  - `settings` stores `mem0.auto_recall:<session_id>` count and post-compaction flags (`mem0.post_compact:<session_id>`).
  - `operations` records recall/search operation duration, success, item count; `operation` is written on success and in failure paths where a tracked session exists.
  - MCP `_record_pull` opens evidence and marks pulled memories injected when the resolved session is not `manual`.
- **`provenance.db`**
  - Read-only for ranking/reopen/pull metadata: `_attach_reopen_status` reads federated registry; `_dup_marked_ids` reads `dup_marks`; MCP `_with_registry_provenance` reads session/memory rows.
- **Qdrant**: read-only `/points/search` and `/points` retrieve for cold search and payload/reopen checks.
- **Bridge files**: `bridge.lock`, `bridge.spawn`, `logs/bridge.log`; bridge process only serves reads.
- **Orientation index**: `<shared_dir>/dream/dream-index.<safe_user>.json` is read when orientation is loaded; no memory write occurs.

### External API calls

- **Qdrant REST** `POST /collections/<collection>/points/search` for dense and BM25 queries; this is a read.
- **Local fastembed models** for dense/sparse embeddings; model warm-up occurs once per `Searcher`/bridge process.
- **Warm bridge HTTP** `GET /health` and `POST /search` on `127.0.0.1:<bridge_port>` when enabled.
- **No extraction LLM call** is made during retrieval; `Memory.add` is not invoked.
- No LLM call is made by recall; default recall uses the local stack/embedder/Qdrant even when extraction uses a remote LLM. This is config/topology-dependent, not loopback-enforced: `recall.Searcher` uses the resolved `stack_topology` host/port, which may point to a remote service if configured.

### Final output

- **Hook**: one host-dialect JSON object with `additionalContext` containing orientation and/or `"Mem0 recalled memories from earlier work:"` blocks and footer, or no stdout when there are no blocks. The footer identifies a reopen command only when verified, or the archive path, or a non-actionable reason.
- **MCP**: JSON `{query, count, memories: [{id, memory_id, text, score, session_id, machine, host, workspace, project, session_start, tags, verbatim, origin, dream_kind, category, categories, first_seen_at, last_seen_at, encounter_count, epistemic_status, dream_state, scope_qualifier, ...reopen fields}]}` or a structured tool error.

### Sequence diagram

```mermaid
sequenceDiagram
    autonumber
    participant U as User prompt or MCP client
    participant H as dispatcher or conversation_mcp
    participant E as EvidenceStore
    participant O as orientation
    participant LS as local_swap.local_search_memories
    participant BR as bridge.py
    participant SR as recall.Searcher
    participant Q as Qdrant
    participant P as provenance / reopen
    participant RK as recall.rank + format

    U->>H: user-prompt or memory_search
    alt hook user-prompt
        H->>E: record_user_prompt (event, is_first)
        H->>O: load_index + build_block on first/post-compact
        O->>E: register orientation lines as injected
    else MCP memory_search
        H->>H: validate query/scope/tags/cwd
        H->>E: resolve active session for pull tracking
    end
    H->>LS: local_search_memories(query, filters, top_k)
    LS->>LS: resolve_scope + build_search_filters
    alt warm bridge enabled and selected
        LS->>BR: ensure_bridge or bridge_search /search
        BR->>SR: search with warm encoders
    else cold path or fallback
        LS->>SR: searcher(cfg).search
    end
    SR->>SR: fastembed dense and BM25 sparse
    SR->>Q: POST points/search dense and sparse
    Q-->>SR: scored payloads
    SR-->>LS: memory dicts with hybrid score
    LS->>P: attach reopen status + dup-mark filter
    LS->>RK: rank, min_semantic, dedupe_same_session
    alt tracked hook session
        LS->>E: unseen or explicit query + mark_injected
    end
    LS->>E: operation log and auto-recall budget
    LS-->>H: MemorySearchResult
    H-->>U: additionalContext or MCP JSON rows
```

---

## 6. Memory updates and corrections

Memory changes come from four implemented paths:

1. **Explicit MCP `memory_update`** (text/tags edit).
2. **Capture-time `UPDATE` results** from `Memory.add` (provenance event range/hash update).
3. **Capture reinforcement/dedupe** (encounter updates, archive redundant memories, or merge/tombstone duplicates).
4. **Dream corrections and consolidation** (transcript contradiction corrections, temporal supersession, merge artifacts) described in [scenario 7](#7-dream-processing-and-consolidation) and [DREAM_MECHANISM.md](DREAM_MECHANISM.md).

### 6.1 Explicit MCP update

#### Entry point

`conversation_mcp.py::call_memory_update` via `tools/call` `memory_update`.

#### Functions and modules involved

| Stage | Source and function | Behavior |
|---|---|---|
| Validation | `call_memory_update` | Allows only `memory_id`, `text`, `tags`; requires non-empty `memory_id`/`text` (text capped at 20,000 chars); validates tag array if present. |
| Artifact guard | `ctx.ledger.get_artifact`, `local_swap.payload_for_memory` | Rejects updates to Dream artifacts (`artifact` row or payload `origin="dream"`) with an explanation to update supporting memories or add new memory. |
| Redaction | `llm_provider.redact_before_egress` | Redacts text before writing to Qdrant. |
| Write | `llm_provider.memory(ctx.cfg).update(memory_id, text=redacted)` under `locks.qdrant_write_lock(ctx.cfg, 5.0)` | Updates the memory text/vector through Mem0 stack. |
| Tags | `ctx.registry.update_memory_tags`, `local_swap.set_memory_payload_fields` | Best-effort registry and payload tag updates; payload patch runs with `lock_held=True` where supported. |
| Derived artifact invalidation | `ctx.ledger.mark_artifacts_stale(ctx.cfg.user_id, parent_id=memory_id)` | Marks active child Dream artifacts as `stale=1` in the shared ledger for later refresh. |
| Audit/result | `handle_request` audit wrapper | One MCP audit line; tool response is JSON text. |

#### Data transformations

- Input `text` is stripped/capped and redacted; Mem0 updates the point text/vector and payload hash/updated time.
- Tags are normalized (`tags.normalize_tags`) and written to provenance `tags_json` and best-effort to Qdrant payload `tags`.
- Derived Dream artifacts that cite this memory are flagged `stale=1` in `dream_artifacts`, not immediately rewritten.

#### Database operations

- **Qdrant**: `Memory.update` modifies the point text/vector/payload; optional `payload_ops.patch_payload` updates `tags` with revision increment under lock.
- **`provenance.db`**: `memories.tags_json` updated if tags supplied; no `link_memory` is reissued, so the original session provenance is preserved.
- **`memory-ledger.db`**: `dream_artifacts.stale=1` for active children of this memory.
- **MCP audit**: one JSONL line.

#### External API calls

- Mem0 stack/Qdrant update (and stack embedder to re-embed changed text); no extraction LLM call is required for a direct `Memory.update`.
- Provider/Qdrant errors return `status="error", retryable=true`; write-lock timeout returns `reason="write-lock-timeout"`.

#### Final output

`{"status":"ok","memory_id":...,"memory":...}` plus optional `tags`; error result on provider/lock failure. Dream artifacts remain unchanged except for the stale flag.

#### Sequence diagram

```mermaid
sequenceDiagram
    autonumber
    participant A as MCP client or agent
    participant S as conversation_mcp.py
    participant L as shared ledger
    participant P as provenance.Registry
    participant LP as llm_provider
    participant LK as qdrant write lock
    participant M as Memory client
    participant Q as Qdrant

    A->>S: tools/call memory_update(memory_id, text, tags)
    S->>L: get_artifact(user_id, memory_id)
    S->>M: payload_for_memory(memory_id)
    alt Dream artifact or origin dream
        S-->>A: ToolInputError: synthesized knowledge cannot be edited
    else normal memory
        S->>LP: redact_before_egress(text)
        S->>LK: acquire qdrant_write_lock
        S->>M: update(memory_id, text=redacted)
        M->>Q: write updated point/vector/payload
        opt tags supplied
            S->>P: update_memory_tags(memory_id, tags)
            S->>Q: payload patch tags with lock held
        end
        S->>L: mark_artifacts_stale(parent_id=memory_id)
        S-->>A: status ok, memory text, optional tags
    end
```

### 6.2 Capture-time updates and automatic corrections

#### Entry point

Automatic updates happen inside `capture.capture_session` after `Memory.add` returns and inside post-processing calls `reinforce.run_pass`, `reinforce.observe_recalls`, and `dedupe.run_post_pass`; no separate user command is required.

#### Functions and modules involved

| Path | Source and function | Behavior |
|---|---|---|
| Extraction result handling | `capture.capture_session` | For each `event in ("ADD","UPDATE")` with an ID, calls `registry.link_memory(...)`. UPDATE widens/sets event range and hash, keeps original session ID. |
| Reinforcement | `reinforce.run_pass` | Searches dense cosine neighbors (`cfg.reinforce.cosine` default 0.90, `max_candidates` default 10, excludes archived and `origin=dream`), skips newer/self candidates, adds `possible_conflict` edge on entity conflict, otherwise refreshes survivor. |
| Survivor refresh | `reinforce._refresh_survivor` | Adds counted encounter (`capture_dedupe` or uncounted `recall_echo` depending on injected/user evidence), updates survivor payload aggregate fields (`first_seen_at`, `last_seen_at`, `encounter_count`, decays reset when counted) via `payload_ops.patch_payload`, upserts `memory_state`. |
| Redundancy archive | `reinforce.run_pass` | If new memory adds no new technical entities relative to survivor, archives it (`archived=true`, `dream_state=deduped`, `superseded_by=survivor_id`) and upserts ledger state. Otherwise adds `recurrence_of` edge. |
| Recall-observed refresh | `reinforce.observe_recalls` | For injected non-orientation memories with `entities.user_evidence` in user messages, refreshes survivor with `recall_observed` counted encounter. |
| Dedupe band | `dedupe.run_post_pass` | Band `<40`: no post-pass (`record_dup_rate` 0); band `40..79`: search dense cosine neighbors and `registry.mark_dup` newer IDs only; band `80..100`: additionally `Memory.update` survivor with union text, union event range, `Memory.delete` duplicate, and `registry.tombstone(reason="dedupe-merge", replaced_by=survivor)`. |
| Dream correction | `dream/runtime._verification`, `_triage`, `_consolidation`, `validator` | Transcript `CONTRADICTED_CORRECTABLE` creates `CORRECTION` insert + `SUPERSEDE` original in one atomic group; `TEMPORAL_SUPERSESSION` supersedes older with newer; `MERGE` creates consolidation artifact and archives sources; `UNRESOLVED_CONFLICT` records `conflict_group_id` without archiving. Details in [DREAM_MECHANISM.md](DREAM_MECHANISM.md). |

#### Data transformations

- **Provenance UPDATE**: the memory ID remains the same; provenance event range/hash is updated; the original session ID is never changed (`link_memory` `ON CONFLICT` update omits `session_id`).
- **Encounter aggregate**: `memory_encounters` rows with source; survivor payload and `memory_state` reflect count, first/last seen, and reset decay when counted.
- **Redundancy archive**: `archived=true`, `dream_state="deduped"`, `superseded_by=survivor_id`; original new memory remains in Qdrant as an archived point, excluded from normal recall by archive exclusion and Dream's active-point filtering.
- **Dedupe mark/merge**:
  - mark: `dup_marks(memory_id, dup_of, similarity)`; recall excludes marked IDs via `_dup_marked_ids`.
  - merge: survivor text becomes `longer_text (consolidated YYYY-MM-DD)` when texts differ; event range unioned; loser deleted from Qdrant and tombstoned with its session/machine/event-range provenance snapshot.
- **Dream correction** (when enabled and run): new `origin="dream"` correction artifact with `dream_kind="correction"`, epistemic `corrected`, provenance `corrects` edge; original memory patched `archived=true`, `dream_state="superseded"`, `superseded_by=<artifact id>`; source archive/deletes happen only through validated, journaled Stage 10 commit.

#### Database operations

- **`provenance.db`**: `memories` event range/text hash/tags updates; `dup_marks`; `tombstones` for merge; `sync_log` dup rate; UPDATE provenance links.
- **Qdrant**: `Memory.update`/`Memory.delete`; `payload_ops.patch_payload` for survivor aggregate fields; archive flags for redundant memories; Dream commit patches/inserts in corrections/consolidation.
- **Shared ledger**: `memory_encounters`, `memory_state`, `memory_edges` (`possible_conflict`, `recurrence_of`), `dream_artifacts` stale/state, Dream proposals/journal/lineage.
- **Evidence**: flush/operation rows from capture; recall-observed retrievals read from `retrievals`.

#### External API calls

- Extraction LLM via `Memory.add` if a capture batch produced UPDATE results; reinforcement/dedupe use local fastembed + Qdrant `search_similar`; Dream corrections/consolidation use Dream fast/smart LLM tiers and Qdrant writes through commit.
- No remote service is used for pure payload patch or tombstone.

#### Final output

- Updated survivor memory payload/state and encounter evidence; archived redundant memory or duplicate mark/tombstone; explicit MCP update response if invoked; Dream correction artifact/supersede patch and journal when Dream applies.

#### Sequence diagram

```mermaid
sequenceDiagram
    autonumber
    participant W as capture.capture_session
    participant P as provenance.Registry
    participant M as Memory client
    participant Q as Qdrant
    participant R as reinforce
    participant D as dedupe
    participant L as shared ledger
    participant DR as Dream runtime and validator

    W->>M: Memory.add batches
    M->>Q: write points
    M-->>W: results ADD/UPDATE
    W->>P: link_memory for UPDATE/ADD
    W->>R: run_pass(new_memories)
    R->>Q: search_similar dense cosine
    alt entity conflict
        R->>L: add_edge(new, possible_conflict, candidate)
    else older survivor and no conflict
        R->>L: add counted encounter + upsert memory_state
        R->>Q: patch survivor aggregates and reset decay
        alt no new entities
            R->>Q: archive new memory as deduped
            R->>L: upsert deduped state
        else new entities
            R->>L: add recurrence_of edge
        end
    end
    R->>L: observe_recalls -> recall_observed encounters
    W->>D: run_post_pass(active new memories)
    alt dedupe band 40..79
        D->>P: mark_dup(new, dup_of=older, similarity)
    else dedupe band 80..100
        D->>M: update survivor text union and delete duplicate
        D->>P: union_event_range + tombstone dedupe-merge
    end
    opt Dream apply correction or consolidation
        DR->>Q: validated correction insert/patch or consolidation insert
        DR->>L: journal, lineage, artifact state
    end
```

---

## 7. Dream processing and consolidation

Dream is the optional offline maintenance pipeline. It reads memory points, provenance, transcripts, and retrieval evidence; proposes verification, triage, consolidation, reflection/synthesis/procedures, categories, orientation, decay, and optional wiki; validates deterministically; and commits through a journal. It is disabled by default and defaults to plan mode. Full stage semantics, prompt rules, and safety rules are in [DREAM_MECHANISM.md](DREAM_MECHANISM.md).

### Entry point

- **Manual CLI**: `python -m mem0_adapter dream plan|run ...` → `adapter/mem0_adapter/__main__.py` dispatches `dream` to `mem0_adapter.dream.cli:main`.
- **OS scheduler**: Windows Task `\Mem0CompanionDream`, Linux systemd timer/cron, or macOS launchd runs `python -m mem0_adapter dream run --trigger scheduled --data-dir ...`.
- **Idle volume trigger**: `capture._dream_after_capture` after a successful flush increments `dream_counters.adds_since_last_run`; when `dream.enabled`, `idle_trigger_enabled`, adds >= `volume_trigger_count` (40), elapsed since `dream_checkpoints.last_completed_at` >= `min_interval_hours` (6), and `dream.lock` is free, `runctl.maybe_spawn_idle_run` spawns detached `python -m mem0_adapter dream run --trigger idle --delay 900 --data-dir ...`.
- `dream.cli.main` disables telemetry, loads config, and calls `runctl.run(cfg, trigger, force, orient_only, no_llm, stages, mode, limit_clusters)`.

### Functions and modules involved

| Stage | Source and function | Behavior |
|---|---|---|
| Run guard | `dream/runctl.py::run` | `dream.enabled=false` + no `--force` -> `skipped: disabled`; acquire non-blocking `dream.lock`; apply thread env/priority; record `DEFERRED_RESOURCE` if free RAM < `min_free_ram_mb`; record `DEFERRED_BUSY` if quiescence busy; reconcile stale commits; insert `RUNNING`; start 15-second `Heartbeat`. |
| Stage 1 collection | `dream/collector.py::collect` | Read-only snapshot from shared ledger (`memory_state`, artifacts, lineage, encounters, checkpoint, cache), federated `provenance.db`, federated `evidence.sqlite3`, and Qdrant user points/vectors; classify `atomic`/`dream`/`unmanaged`; build verification/refresh/recall queues; cluster with tight/theme thresholds; compute cache keys and clean clusters. |
| Pipeline orchestration | `dream/runtime.py::execute` | Runs stage order: deterministic screen, stale refresh, transcript verification, recall verification, deterministic duplicates, triage (with 2C re-ask), consolidation, reflection, synthesis, procedures, categories, orientation, decay, optional wiki; then Stage 9 validation/filtering and operation assembly. |
| Triage | `runtime._triage` | Fast `2B.triage`; `SEMANTIC_DUP`/`FRAGMENTS` mark clusters for consolidation; `TEMPORAL_SUPERSESSION` emits `SUPERSEDE`; `SCOPE_DIFFERENCE` emits `SCOPE`; contradictions/unresolved conflicts record `conflict_group_id`; low-confidence conflict/temporal findings re-ask smart `2C.reask`. |
| Consolidation | `runtime._consolidation`, `consolidator.archive_eligible_sources` | Only for clusters marked by triage; 2–8 active non-asserted non-ambiguous members with no entity conflicts; smart `3.consolidate`; `WINNER` archives redundant members as `deduped` and adds `dream_merge` encounter; `MERGE` inserts `CONSOLIDATION` artifact and archives eligible sources as `consolidated_source` in one atomic group; `NONE` no-op. |
| Other stages | `_screen_deterministic`, `_refresh_stale`, `_verification`, `_recall_verification`, `_duplicates`, `_reflection`, `_synthesis`, `_procedures`, `_categories`, `_orientation`, `_decay`, `_wiki` | See [DREAM_MECHANISM.md](DREAM_MECHANISM.md) for prompts, thresholds, and outputs. |
| Stage 9 validation | `dream/validator.py::validate_batch`, `validate_proposal`, `validate_merge`, `validate_batch`/`check_blast_radius`, `enforce_antiborges` | Rules 1–12: schema, ownership, citation, dream-parent, grounding, immunity, merge, monotonicity, redaction, CAS, circuit breaker, anti-Borges; atomic-group rejection; run-level breaker can end in `CIRCUIT_BREAKER_TRIPPED`. |
| Current points / orientation filter | `runtime.execute` | Re-retrieves cited/snapshot Qdrant points; filters orientation citations; rejects orientation if current points unavailable. |
| Commit | `dream/committer.py::commit_operations` → `dream/commit_core.py::commit` | Coalesces operations, snapshots Qdrant, backs up ledger, prepares before/after images and journal, sets `COMMITTING`, applies batches of <=10 physical operations under `qdrant_write_lock` with CAS, updates ledger/proposals/journal, reads back, updates checkpoint/counters. |
| Recovery / rollback / GC | `committer.reconcile_runs`, `committer.rollback_run`, `committer.restore_point`, `dream/gc.py::run_gc` | Recover stale `COMMITTING` runs before Stage 1; reverse journal on rollback/cascade; restore point; operator-gated hard delete with cold archive. |

### Data transformations

1. **Inputs → Snapshot**:
   - Qdrant points are filtered by `user_id`, classified `atomic`/`dream`/`unmanaged` using provenance and `dream_artifacts`; CAS tokens are computed per point (`payload_ops.token`: `{hash, updated_at, rev}`).
   - Provenance rows are joined to sessions; tombstoned/missing-provenance points become `unmanaged`; in-flight sessions are excluded using `session_cooldown_seconds`.
   - Evidence `retrievals` become recall queue entries; recent retrieval counts protect from decay; ledger artifacts/encounters/lineage feed queues and state.
   - Points with vectors are clustered by tight cosine union and secondary theme edges; clean cached clusters are removed from evaluation; limits produce deferred clusters and watermark.
2. **Snapshot + transcripts → proposals**:
   - Transcript slices (`transcripts.slice_for_memory`) bound evidence, prioritize cited turns, mark dropped/truncated lines, and support transcript verification; `after_injection` supplies post-injection recall context.
   - Stage-specific LLM prompts produce Pydantic proposals (verdicts, triage findings, consolidation text, memos, synthesis, procedures, categories, orientation).
   - Deterministic stages (screen, duplicates, decay) generate proposals without LLM.
   - Consolidation `MERGE` text is checked for compression bounds, preserved backticked spans/flags/negations, and entity retention; `archive_eligible_sources` filters verbatim/`memory_add` and >=3-entity sources.
3. **Proposals → operations**:
   - Stage 9 validation checks each proposal, rejects/aborts by rule, rejects atomic groups with any invalid member, applies circuit-breaker and anti-Borges limits, then translates validated proposals into `QDRANT_INSERT`, `QDRANT_PATCH`, `LEDGER_ONLY`, or `INDEX_WRITE` operations with proposal/run/stage/atomic group/cited IDs/expected tokens.
4. **Operations → commit**:
   - `_coalesce_plan` rejects conflicting field writers and atomic groups before any write.
   - Qdrant snapshot + SQLite ledger backup protect the commit; `_prepare` records before/after images; journal rows are PREPARED.
   - Batches merge patches to the same target, verify CAS under `qdrant_write_lock`, apply Qdrant payload/vector or index writes, update ledger images/status in a SQLite transaction, read back applied results, and finish `COMPLETED`/`PARTIAL`.
   - Plan mode returns `PLANNED` after storing proposals and without Qdrant writes or cache persistence. `--orient-only` writes only the orientation index (subject to validation/commit) even when configured mode is plan.

### Database operations

- **`memory-ledger.db`**
  - `dream_runs`: run lifecycle (`RUNNING`, `PLANNED`, `COMMITTING`, `COMPLETED`, `PARTIAL`, `FAILED`, `DEFERRED_*`, `CIRCUIT_BREAKER_TRIPPED`, `ROLLED_BACK*`), trigger/mode/heartbeat, counters/summary, snapshot/backup pointers.
  - `dream_proposals`, `dream_journal`; `dream_artifacts`, `dream_lineage`, `memory_state`, `memory_encounters`, `memory_edges`; `dream_checkpoints`, `dream_cluster_cache`, `dream_counters`.
- **Qdrant**
  - Read-only scroll/retrieve during Stage 1 and current-point validation; apply commit patches/inserts points and takes snapshots; GC deletes points after cold archive; rollback restores field images or soft-archives new inserts.
- **Files**
  - `<shared_dir>/dream/logs/dream.jsonl`, `<shared_dir>/dream/backups/memory-ledger-<run_id>.db`, `<shared_dir>/dream/tmp/<run_id>` (cleaned), orientation `<shared_dir>/dream/dream-index.<safe_user>.json`, optional wiki pages under `<shared_dir>/dream/wiki/<safe_user>/`, cold archive `<shared_dir>/dream/cold-archive/YYYY-MM.jsonl.gz`, Windows `task.xml`.
- **Transcript archives**: read-only evidence slices from `archive/<machine>/<session>/events.jsonl` or `.gz`; not modified by Dream.
- **Provenance/evidence**: read-only in Stage 1; not written by Dream except through its own Qdrant/ledger write path.

### External API calls

- **Qdrant REST**: scroll/retrieve, snapshot, set_payload/insert, delete; `dream/llm` for LLM calls (`urllib` OpenAI-compatible `/chat/completions`, Anthropic `/v1/messages`, or boto3 Bedrock `converse`); stack/Mem0 embedding for synthesis similarity/inserts when using `run.memory().embedding_model.embed` and commit insert through `Memory.vector_store.insert`.
- **LLM tiers**: fast `llm` for `2B`/`7A` stages; smart `llm_smart` for `2C/3/4/5/6/7B`; non-loopback remote endpoints require `allow_cloud_egress=true`; prompts are inert-data wrapped and redacted.
- **OS scheduler** only at `dream schedule --install|--status|--uninstall` (`schtasks`, `systemctl`/`crontab`, `launchctl`), not during every run.
- **No cloud call** in plan mode; `--no-llm` disables all LLM calls; apply only writes after Stage 9 and commit guards.

### Final output

- Plan: JSON result with `status="PLANNED"`, `run_id`, proposals, operations, errors, LLM calls, token usage, anti-Borges metrics; `dream_runs` row PLANNED; no Qdrant writes, no cluster-cache persistence.
- Apply: `COMPLETED` or `PARTIAL` with commit counts, `applied_proposal_ids`, mismatches/aborts/write failures/conflicts; updated Qdrant points, artifacts, lineage, ledger, checkpoint/counters, cluster cache for complete clusters (not for `no_llm` or orient-only), orientation index, optional wiki; or `FAILED`/deferred/breaker statuses with summaries and no new cache/memo rows. Recovery/rollback commands report status such as `ROLLED_BACK`, `ROLLED_BACK_AFTER_CRASH`, `REFUSED`, `DRY_RUN`, or conflicts.

### Sequence diagram

```mermaid
sequenceDiagram
    autonumber
    participant T as CLI / scheduler / idle hook
    participant C as dream.cli
    participant RC as runctl.run
    participant COM as committer.reconcile_runs
    participant COL as collector.collect
    participant RT as runtime.execute
    participant LLM as Dream LLM tiers
    participant VAL as validator
    participant COMM as commit_core.commit
    participant Q as Qdrant
    participant DB as shared ledger
    participant FS as files and orientation wiki

    T->>C: dream plan or run with options
    C->>RC: run(cfg, trigger, mode, stages, ...)
    RC->>RC: enabled/lock, process limits, resource and quiescence checks
    alt disabled, locked, deferred, or breaker conditions
        RC->>DB: insert deferred run row if applicable
        RC-->>C: skipped or DEFERRED status
    else active run
        RC->>COM: reconcile stale COMMITTING runs before Stage 1
        COM->>Q: retrieve targets/citations and reverse stale journal
        COM->>DB: mark ROLLED_BACK_AFTER_CRASH or FAILED
        RC->>DB: insert dream_runs RUNNING and start Heartbeat
        RC->>COL: collect(cfg, led, qdrant, with_vector, plan_cache)
        COL->>DB: read state, artifacts, lineage, encounters, cache
        COL->>Q: scroll user points and vectors
        COL->>COL: classify, queues, cluster, cache keys
        COL-->>RC: Snapshot
        RC->>RT: execute(cfg, snapshot, run_id, no_llm, stages, orient_only)
        RT->>RT: screen, duplicates, refresh, verification, triage
        RT->>LLM: fast and smart stage prompts where enabled
        LLM-->>RT: Pydantic proposals or sanitized errors
        RT->>RT: consolidation, reflection, synthesis, procedures, categories, orientation, decay, wiki
        RT->>Q: retrieve current points for cited IDs
        RT->>VAL: validate_batch and anti-Borges and breaker
        VAL-->>RT: validation results, atomic groups, operations
        RT-->>RC: proposals, operations, partial, usage
        RC->>DB: store dream_proposals
        alt plan without orient-only
            RC->>DB: finish PLANNED and return proposals/operations
        else apply or orient-only
            RC->>RC: recheck in-flight capture writes before commit
            alt operations present
                RC->>COMM: commit_operations
                COMM->>Q: snapshot and apply batches under write lock with CAS
                COMM->>DB: backup, journal PREPARED/APPLIED, ledger images, readback
                COMM->>Q: prune snapshots beyond retention
                COMM-->>RC: COMPLETED or PARTIAL
            else no operations
                RC->>DB: finish COMPLETED/PARTIAL and checkpoint if clean
            end
            RC->>DB: persist cluster cache only when COMPLETED and not no-llm
            RC->>DB: finish dream_runs status/summary/counters
            RC-->>C: result JSON
        end
        RC->>RC: stop Heartbeat and remove tmp run directory
    end
```

### Consolidation close-up

```mermaid
flowchart TD
    CL[Stage 1 cluster with atomic points] --> T[Stage 2B triage]
    T -->|SEMANTIC_DUP or FRAGMENTS| MARK[Mark cluster for consolidation]
    MARK --> C3[Stage 3 _consolidation: 2 to 8 active non-asserted non-ambiguous members no entity conflicts]
    C3 --> P[Smart prompt 3.consolidate]
    P -->|WINNER| W[Archive redundant eligible members: dream_state deduped + dream_merge encounter]
    P -->|MERGE| M[Insert CONSOLIDATION artifact + archive eligible sources in atomic group]
    P -->|NONE| N[No proposal]
    M --> MV[validate_merge: length, spans, flags, negations, entity retention]
    W --> V[Stage 9 validation rules and CAS]
    M --> V
    V --> CM[Stage 10 commit: snapshot, backup, journal, batches, readback]
    CM --> Q[Qdrant points + ledger artifact, lineage, proposals, journal]
```

---

## 8. Memory deletion

Deletion has several distinct paths. The adapter generally prefers archival/tombstoning or journaled Dream rollback; physical Qdrant deletion occurs in explicit MCP/repo-forget delete paths, the dedupe merge band, and operator-gated Dream GC.

### 8.1 Explicit MCP `memory_delete`

#### Entry point

`conversation_mcp.py::call_memory_delete` via `tools/call` `memory_delete`.

#### Functions and modules involved

| Stage | Source and function | Behavior |
|---|---|---|
| Validation/lock | `call_memory_delete`, `locks.qdrant_write_lock(ctx.cfg, 5.0)` | Allows only `memory_id`; lock timeout returns retryable `write-lock-timeout`; lock held through delete and cascade. |
| Prior state | `ctx.ledger.get_artifact`, `local_swap.payload_for_memory`, `ctx.registry.get_tombstone` | Detects Dream artifact and whether the memory is already tombstoned. |
| Qdrant delete | `llm_provider.memory(ctx.cfg).delete(memory_id)` | Called only if not already tombstoned; provider failure returns retryable error without tombstone. |
| Tombstone | `ctx.registry.tombstone(memory_id, reason="memory_delete")` | Updates `tombstones`, sets `memories.sync_state='tombstoned'`, logs; if tombstone fails, returns `status="ok", tombstoned=false` with reason. |
| Dream cascade | `ctx.ledger.artifacts_citing(user_id, memory_id)` → `payload_ops.patch_payload(..., {"archived": True, "dream_state": "source_deleted"}, lock_held=True)` → `ledger.set_artifact_state` | Archives each citing child artifact in Qdrant and ledger; patch errors other than missing return `cascade-incomplete` with `deleted=true`. |
| Deleted artifact marker | `ctx.ledger.set_artifact_state(user_id, memory_id, "deleted")` if artifact row or payload origin dream | Marks the deleted Dream artifact state in ledger; failure returns cascade-incomplete. |
| Orientation rewrite | `orientation.rewrite_without(cfg, {memory_id, *archived_ids}, lock_held=True)` | If orientation index exists, removes items citing deleted IDs atomically; failure returns cascade-incomplete. |
| Audit/result | `handle_request` | One audit line; JSON payload as MCP text. |

#### Data transformations

- The requested `memory_id` is checked against the shared ledger artifact table, the Qdrant payload, and the provenance tombstone table before any write.
- Deletion removes the Qdrant point when the registry has no prior tombstone. The tombstone keeps the memory ID, reason, timestamp, and `sync_state='tombstoned'`.
- Each Dream artifact that cites the deleted ID is patched to `archived=true`, `dream_state="source_deleted"`; the ledger artifact row is then changed to `source_deleted`. If the deleted ID itself is a Dream artifact, its ledger state becomes `deleted`.
- The orientation index is rewritten as the same JSON with citation-bearing entries removed for the deleted memory and every cascade-archived artifact.

#### Database operations

- **Qdrant**: physical point deletion through Mem0 `Memory.delete`; if the ID is already tombstoned, deletion is skipped to remain idempotent.
- **`provenance.db`**: `tombstones` row (reason `memory_delete`, timestamp); `memories.sync_state='tombstoned'`; `sync_log` entry.
- **`memory-ledger.db`**: `dream_artifacts.dream_state='source_deleted'` for citing artifacts; `dream_artifacts.dream_state='deleted'` for the deleted artifact itself if it was a Dream artifact.
- **Orientation index file**: rewritten without deleted/archived citations; atomic `.tmp` replace under lock.
- **No evidence event** is required; MCP audit records the call.

#### External API calls

- Mem0 stack/Qdrant delete; `payload_ops` direct Qdrant payload patches for cascade under the same lock (all local/stack). No LLM call.

#### Final output

- Success: `{"status":"ok","memory_id":...,"tombstoned":true,"cascade":{"artifacts_archived":N,"index_rewritten":true}}`.
- Partial cases: if tombstone write fails after Qdrant delete: `{"status":"ok", ..., "tombstoned":false, "reason":"tombstone failed: ..."}`; if cascade or orientation rewrite fails after delete: `{"status":"error","retryable":true,"reason":"cascade-incomplete","memory_id":...,"deleted":true}`; provider failure: retryable error without tombstone; lock timeout: retryable `write-lock-timeout`.

#### Sequence diagram

```mermaid
sequenceDiagram
    autonumber
    participant A as MCP client or agent
    participant S as conversation_mcp.py
    participant LK as qdrant_write_lock
    participant L as shared ledger
    participant P as provenance.Registry
    participant M as Memory client
    participant Q as Qdrant
    participant O as orientation.json

    A->>S: tools/call memory_delete(memory_id)
    S->>LK: acquire lock
    S->>L: get_artifact
    S->>M: payload_for_memory(memory_id)
    S->>P: get_tombstone(memory_id)
    alt not already tombstoned
        S->>M: delete(memory_id)
        M->>Q: delete point request
        S->>P: tombstone(memory_id, reason=memory_delete)
    end
    S->>L: artifacts_citing(memory_id)
    loop each citing artifact
        S->>Q: patch archived=true, dream_state=source_deleted
        S->>L: set_artifact_state(child, source_deleted)
    end
    opt deleted memory is Dream artifact
        S->>L: set_artifact_state(memory_id, deleted)
    end
    S->>O: rewrite_without deleted IDs under lock
    S-->>A: ok, tombstoned, cascade counts or structured partial error
```

### 8.2 Capture/dedupe deletion and repo forget

#### Entry point

- `capture.capture_session` → `dedupe.run_post_pass` when the dedupe band is 80–100 and a duplicate is merged.
- `local_swap._local_forget_repo` through the rebound `memory_core.forget_remote_repo` helper, and the core `memory_cli.py` `forget` command (`--yes` required).

#### Functions and modules involved

| Path | Source and function | Behavior |
|---|---|---|
| Dedupe merge | `dedupe.run_post_pass` (band 80–100) | Under `qdrant_write_lock`, updates survivor text, unions survivor event range, calls `mem.delete(mid)` (Qdrant) and `registry.tombstone(mid, reason="dedupe-merge", replaced_by=survivor_id, provenance={...})`. If lock or merge fails, falls back to `registry.mark_dup` without deleting. |
| Repo forget helper | `local_swap._local_forget_repo(repo, include_project_memory=False)` → `local_swap.apply` replaces core `forget_remote_repo` | Requires non-wildcard `cfg.user_id` and `repo.project_id`; searches `Memory.search("", filters={"user_id":..., "project_id":...}, top_k=200)`, deletes IDs under `qdrant_write_lock`, then best-effort tombstones each with reason `forget-repo`; returns `{status:"ok",deleted:N}` or error. |
| Core CLI forget | `adapter/core/memory_cli.py::main` `forget` command + `memory_core.forget_local_repo` / adapter-rebound `forget_remote_repo` | CLI requires `--yes` for deletion; `memory_cli` handles local repo forget (`store.forget_local_repo`) and remote option through the rebound local implementation. See [API_REFERENCE.md](API_REFERENCE.md) for CLI syntax. |
| Normal Dream behavior | `runtime._verification`/`_triage`/`_consolidation` | Usually **archives or supersedes**, not physically deletes. `QUARANTINE`, `SUPERSEDE`, `DEDUPE`, `ARCHIVE` set `archived=true` and a `dream_state`; rollback restores/soft-archives; `restore` reactivates. |

### 8.3 Operator-gated hard delete (Dream GC)

#### Entry point

`python -m mem0_adapter dream gc [--older-than-days N] [--dry-run]` → `adapter/mem0_adapter/dream/cli.py::main` → `dream/gc.py::run_gc`.

#### Functions and modules involved

| Stage | Source and function | Behavior |
|---|---|---|
| Gate | `gc.run_gc`, `GcDisabled` | Raises `GcDisabled` unless `dream.allow_hard_delete=true`; default age is `dream.hard_delete_retention_days` (90) or `--older-than-days`; days must be >= 1. |
| Candidate scan | `qdrant_rest.scroll_filtered_records` with filter `user_id` + `archived=true` | Selects archived points whose `archived_at` is at or before cutoff and that have no active lineage citation (`_active_lineage` query joins `dream_lineage` to active `dream_artifacts`). |
| Dry run | `run_gc(..., dry_run=True)` | Returns `{"status":"DRY_RUN","candidates":[ids],"purged":0}` without writes/deletes. |
| Apply | `run_gc` under `locks.qdrant_write_lock` | Re-retrieves each candidate; rechecks archived, archived_at cutoff, no active lineage, and `payload_ops.token(current) == payload_ops.token(scanned)`; appends full records (with vectors) to `<shared_dir>/dream/cold-archive/YYYY-MM.jsonl.gz`; deletes Qdrant points; updates `memory_state` to `archived=1`, `dream_state='purged'` in a ledger transaction. |
| Failure rollback | `run_gc` exception path | Rolls back ledger transaction and best-effort re-upserts purged records into Qdrant; raises the error. |

#### Data transformations

- Qdrant archived records (including vectors and payload) are serialized as one compact JSON object per line and appended to a monthly gzip cold archive.
- Candidate eligibility is re-evaluated under the write lock: still archived, archived date older than cutoff, no active Dream lineage, and matching payload token compared with the scan snapshot.
- The ledger state for each purged ID is normalized to `archived=1` and `dream_state='purged'`.

#### Database operations

- **Qdrant**: filtered scroll/retrieve for candidate scan and token recheck; point deletion on apply; best-effort upsert restore on delete/ledger failure.
- **`memory-ledger.db`**: `memory_state` upsert/update with `dream_state='purged'` and `archived=1` inside a transaction; transaction rollback on failure.
- **Filesystem**: append `<shared_dir>/dream/cold-archive/YYYY-MM.jsonl.gz`; no transcript or provenance DB write.

#### External API calls

- Qdrant REST scroll/retrieve/delete/upsert; local gzip file write; SQLite ledger transaction.
- Reads lineage and ledger; no LLM calls.

#### Final output

- Dry run: `status=DRY_RUN`, candidate IDs, purged 0.
- Apply: `{"status":"COMPLETED","archive":<path or null>,"candidates":[...],"purged":N}`; `GcDisabled` or retention validation error if gated/invalid.

#### Sequence diagram

```mermaid
sequenceDiagram
    autonumber
    participant Op as Operator
    participant CLI as dream.cli
    participant G as dream.gc.run_gc
    participant Q as Qdrant
    participant L as shared ledger
    participant F as cold-archive file

    Op->>CLI: dream gc --dry-run or --older-than-days N
    CLI->>G: run_gc(cfg, qdrant, led)
    alt allow_hard_delete is false
        G-->>CLI: GcDisabled error
    else allowed
        G->>Q: scroll archived points for user
        G->>L: check active lineage per candidate
        alt dry_run
            G-->>CLI: DRY_RUN candidates purged 0
        else apply
            G->>G: acquire qdrant_write_lock
            G->>Q: re-retrieve and recheck token, archived_at, lineage
            G->>F: append full records to YYYY-MM.jsonl.gz
            G->>Q: delete selected point IDs
            G->>L: update memory_state archived=1 dream_state=purged
            alt delete or ledger failure
                G->>L: rollback ledger transaction
                G->>Q: best-effort re-upsert records
                G-->>CLI: raise error
            else success
                G-->>CLI: COMPLETED archive path and purged count
            end
        end
    end
```

---

## 9. Supporting flows: backfill and identity migration

These are optional operator flows outside the eight primary scenarios; details live in [API_REFERENCE.md](API_REFERENCE.md), [TECHNICAL_GUIDE.md](TECHNICAL_GUIDE.md), and source modules.

### Backfill

- Entry: `python -m mem0_adapter backfill --source {sessions,chatsessions,bundle,claude,codex} [--path] [--limit N] [--dry-run] [--no-resume] [--machine ID] --yes` → `adapter/mem0_adapter/backfill.py::main` → `run_backfill`.
- `discover` enumerates candidates from Copilot session-state dirs, VS Code `chatSessions`, Claude projects, Codex sessions, or bundle manifests.
- Resume skips composite `(machine_id, session_id)` keys already in backfill state or registry; candidates sort by `session_start` ascending and apply `--limit`.
- `backfill_session` parses, upserts a registry session with `origin="backfill"`, writes archive bytes with `ArchiveStore.append` (origin backfill), indexes FTS, normalizes messages, runs `Memory.add` batches under alias-insert markers, links returned IDs, runs dedupe post-pass, and advances cursor.
- Failure is isolated per session and recorded in state/report; state is checkpointed after each session. `--dry-run` reports candidate count; without `--yes` the CLI exits 2 with instructions.

### Identity migration

- Entry: `python -m mem0_adapter migrate ...` → `adapter/mem0_adapter/migrate.py::main`; never automatic.
- `--inventory-out` scans Qdrant points and writes inventory with approve/skip decisions; `--approve` loads approved point IDs.
- `--rehearse` copies the collection, applies actions and rollback operations to the copy, verifies counts/payloads, and drops the copy.
- `--apply` requires `--yes`, refuses while capture is active unless `--force`, and orders operations as backup of adapter/registry/config → Qdrant snapshot/journal → `set_payload` for approved points → verify → write config last.
- Only approved points with `data`, not already target (`default`), and not excluded test scopes are touched; rollback restores exact prior `user_id`/`migrated_from` state for changed points only.

---

## 10. Error and degradation paths

| Failure | Observed behavior | Where handled |
|---|---|---|
| Empty or invalid hook payload | Logged to `plugin-errors.log`; no output; exit 0 | `dispatcher.run`, `read_payload` |
| Unknown hook action | Logged; exit 0 | `dispatcher.main` |
| Qdrant unavailable during recall | Search returns empty/failed `MemorySearchResult`; hook exits 0 | `local_swap.local_search_memories` exception path, `recall.Searcher.search` |
| Qdrant/LLM unavailable during extraction | Worker returns retryable error; handoff requeued until attempts give up; extraction cursor unchanged | `capture.capture_session`, `local_flush_session`, `flush_worker` |
| LLM auth/throttle/timeout/unavailable | `llm_provider.map_error` returns `llm-*` reason; structured error/result; no raw key in output | `llm_provider`, `capture`, `flush_worker`, `conversation_mcp`, `doctor` |
| Missing transcript | Registry records `missing-transcript`; capture returns error status; hook continues | `capture.capture_session` |
| Archive write failure | `archive_sync` logs and returns error status; capture/extraction can continue where possible | `ArchiveStore.append`, `sync_archive_and_index` |
| Corrupt evidence DB | `EvidenceStore` quarantines DB to `.corrupt-<epoch>` and recreates | `memory_core.EvidenceStore` |
| Corrupt/unreadable config | `load_config_safe`/warnings degrade to defaults; hooks never crash | `config.load_config`, `load_config_safe` |
| Bridge down/disabled | Auto-recall skips or cold path falls back when `bridge_fallback` true | `local_swap._retrieve_hits`, `bridge` |
| MCP invalid input | Tool error text with `isError: true`; no traceback | `conversation_mcp.handle_request`, `ToolInputError` |
| MCP tool provider failure | Structured JSON error result with `retryable: true` where implemented; audit line recorded | `call_memory_add`, `call_memory_update`, `call_memory_delete` |
| Dream validation/CAS failure | Proposal status `REJECTED`/`ABORTED_CAS`; run may become `PARTIAL`; no unsafe write | `validator`, `commit_core` |
| Dream commit crash/stale | Next run `reconcile_runs` reverses stale `COMMITTING` journal and marks run `ROLLED_BACK_AFTER_CRASH`; stale `RUNNING` becomes `FAILED`/`killed-or-crashed` | `committer.reconcile_runs` |
| Dream rollback conflict/refusal | Later completed writers return `REFUSED`; conflicts recorded per journal row | `committer.rollback_run` |
| GC gate/failure | `GcDisabled` unless opt-in; delete/ledger failure rolls back ledger and best-effort re-upserts records | `dream.gc.run_gc` |
| Backfill session failure | Session failure isolated; report/state records error; later sessions continue | `backfill.run_backfill` |

## Related documents

- [ARCHITECTURE.md](ARCHITECTURE.md) — components, processes, interfaces, storage, and design constraints.
- [MEMORY_LIFECYCLE.md](MEMORY_LIFECYCLE.md)
- [IMPLEMENTATION_STATUS.md](IMPLEMENTATION_STATUS.md) — source-verified feature matrix, discrepancy report, and live-verification gaps.
- [DATABASE_SCHEMA.md](DATABASE_SCHEMA.md) — SQLite/FTS/Qdrant schemas.
- [API_REFERENCE.md](API_REFERENCE.md) — exact MCP tool and CLI contracts.
- [DREAM_MECHANISM.md](DREAM_MECHANISM.md) — Dream deep dive and validation/commit details.
- [TROUBLESHOOTING.md](TROUBLESHOOTING.md) — diagnostic commands and symptom-based recovery.
