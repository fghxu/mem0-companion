# Architecture

Mem0 Companion is a local-first adapter around four coding-agent hosts and an existing Mem0/Qdrant runtime. It captures session evidence, archives and indexes transcripts, extracts durable memories, recalls memories through hooks and MCP tools, and maintains memory state through optional Dream runs.

This document describes the **implemented architecture** in the current source tree. The adapter-specific code lives in [`adapter/mem0_adapter/`](../adapter/mem0_adapter/). The vendored core lives in [`adapter/core/`](../adapter/core/) and is managed by [`scripts/sync_core.py`](../scripts/sync_core.py); it must not be hand-edited. The vendoring manifest records upstream commit `cae3d8cda89437863e047a311688d7f44cceef60` from `C:\git\github\mem0-oss\integrations\agent-plugin-core\python` with the local-swap and telemetry patches.

Related documents: [DATA_FLOW.md](DATA_FLOW.md) traces concrete scenarios through this architecture; [DATABASE_SCHEMA.md](DATABASE_SCHEMA.md) lists tables and payload fields; [CONFIGURATION_REFERENCE.md](CONFIGURATION_REFERENCE.md) lists every setting; [DREAM_MECHANISM.md](DREAM_MECHANISM.md) covers the maintenance pipeline; [SECURITY.md](SECURITY.md) documents controls; [TECHNICAL_GUIDE.md](TECHNICAL_GUIDE.md) documents installation and operations; [TESTING_GUIDE.md](TESTING_GUIDE.md) documents validation.

## Table of contents

1. [Purpose and scope](#1-purpose-and-scope)
2. [High-level architecture](#2-high-level-architecture)
3. [Component relationships and interfaces](#3-component-relationships-and-interfaces)
4. [Module responsibilities](#4-module-responsibilities)
5. [Process model, background workers, and scheduled tasks](#5-process-model-background-workers-and-scheduled-tasks)
6. [Databases and storage](#6-databases-and-storage)
7. [LLM integration](#7-llm-integration)
8. [External dependencies](#8-external-dependencies)
9. [Harness and identity model](#9-harness-and-identity-model)
10. [Reliability, concurrency, and failure containment](#10-reliability-concurrency-and-failure-containment)
11. [Security and trust boundaries](#11-security-and-trust-boundaries)
12. [Design decisions and constraints](#12-design-decisions-and-constraints)
- [Implementation findings and constraints](#implementation-findings-and-constraints)
- [Related documents](#related-documents)

## 1. Purpose and scope

Mem0 Companion adds four capabilities around the vendored agent-plugin core:

1. **Capture and archive**: host hooks write session evidence to a local SQLite store, copy transcript bytes into a local archive, and index those archives for full-text conversation search.
2. **Automatic memory extraction**: a detached flush worker parses incremental transcript bytes, normalizes turns into Mem0 messages, calls the configured extraction provider through a Mem0 `Memory` object, and links every returned memory ID back to its session, event range, and capture span.
3. **Recall and access**: a hook-time recall path injects relevant memories into a user prompt; a stdio MCP server exposes provenance-aware memory CRUD, conversation search/open/list, memory sources, and optional Dream wiki tools.
4. **Maintenance and operations**: optional Dream planning/applying, deduplication/reinforcement, backfill, identity migration, installer, status/doctor diagnostics, warm recall bridge, and a per-user shared memory ledger.

The vendored `adapter/core/` contains the upstream hook runner, evidence store, flush worker, legacy MCP server, and telemetry client. The adapter package adds provenance, archival, local recall, MCP tools, LLM routing, Dream, installation, and nearly all policy decisions.

### Scope and non-goals

- The adapter is designed for one local user identity per data directory. Multi-user migration is an explicit optional tool, not automatic behavior.
- Embeddings and vector storage are intended to remain on the configured Mem0/Qdrant stack even when an extraction LLM is remote. `build_mem0_config` replaces only the `llm` section, but the inherited stack/base template is trusted: if that template or `stack_topology` points to a remote service, no separate adapter egress gate blocks it. See [IMPLEMENTATION_STATUS.md](IMPLEMENTATION_STATUS.md) and [SECURITY.md](SECURITY.md).
- Hosts are coding agents: VS Code Copilot, Copilot CLI, Claude Code, and Codex. There is no browser UI or hosted service.
- There is no distributed queue or cross-machine scheduler. Coordination uses filesystem handoffs, SQLite WAL databases, and file locks on one machine.
- Dream is an offline maintenance process, disabled by default (`dream.enabled=false`) and defaulting to plan mode (`dream.mode=plan`).

## 2. High-level architecture

```mermaid
flowchart TB
    subgraph Hosts[Hosts and clients]
        VSC[VS Code Copilot]
        CCLI[Copilot CLI]
        CLAUDE[Claude Code]
        CODEX[Codex]
    end

    subgraph Processes[Process boundary]
        HOOK[Hook dispatcher]
        WORKER[Detached flush worker]
        BRIDGE[Optional warm bridge]
        MCP[mem0-companion MCP server]
        LEGACY[Legacy mem0-local MCP server]
        DREAM[Dream worker and scheduler]
        ADMIN[Installer, status, backfill, migrate, eval, doctor]
    end

    subgraph Adapter[adapter mem0_adapter]
        CAP[Capture and normalization]
        REC[Recall, ranking, orientation]
        PROV[Provenance and archive index]
        LLM[LLM provider routing]
        DPK[Dream pipeline]
        STATE[CAS payload and locks]
        MCPT[MCP tools and audit]
    end

    subgraph Core[adapter core]
        MC[memory_core EvidenceStore and hook helpers]
        HR[hook_runner and flush_worker]
    end

    subgraph LocalStores[Local SQLite and files]
        EDB[(evidence.sqlite3)]
        PDB[(provenance.db)]
        AIDX[(archive-index.db)]
        ARC[(archive and renders)]
        LED[(shared memory-ledger.db)]
        PEND[(pending handoffs)]
        LOGS[(logs and MCP audit)]
        BRFILES[(bridge lock and spawn)]
    end

    subgraph External[External local services]
        QDR[(Qdrant collection)]
        STACK[Mem0 stack and embedding models]
        LLMEP[Configured extraction LLM]
    end

    VSC --> HOOK
    CCLI --> HOOK
    CLAUDE --> HOOK
    CODEX --> HOOK
    VSC --> MCP
    CCLI --> MCP
    CLAUDE --> MCP
    CODEX --> MCP
    CODEX --> LEGACY
    HOOK --> MC
    HOOK --> PEND
    HOOK --> EDB
    HOOK --> REC
    HOOK --> WORKER
    HOOK --> LOGS
    WORKER --> MC
    WORKER --> CAP
    WORKER --> PROV
    WORKER --> LLM
    WORKER --> STACK
    WORKER --> ARC
    WORKER --> AIDX
    WORKER --> LED
    CAP --> PROV
    CAP --> REC
    CAP --> LLM
    REC --> BRIDGE
    REC --> QDR
    BRIDGE --> QDR
    MCP --> MCPT
    MCPT --> PROV
    MCPT --> REC
    MCPT --> LLM
    MCPT --> STATE
    MCPT --> LED
    MCPT --> QDR
    MCPT --> LOGS
    DREAM --> DPK
    DPK --> PROV
    DPK --> QDR
    DPK --> LED
    DPK --> ARC
    DPK --> LLMEP
    ADMIN --> PDB
    ADMIN --> ARC
    ADMIN --> AIDX
    ADMIN --> LED
    STACK --> QDR
    LLM --> LLMEP
    MCPT --> STACK
    PROV --> PDB
    PROV --> AIDX
    REC --> STACK
    HOOK --> BRFILES
    BRIDGE --> BRFILES
```

The architecture is deliberately split by **trust and lifecycle**:

- **Hook writes are small and local**: evidence, logs, handoffs, and synchronous stop-time archive/index updates. Hooks never wait for extraction.
- **Extraction is detached**: the flush worker is the only process that performs normal automatic `Memory.add` extraction from transcript data; it runs after the hook returns.
- **Recall is read-only to memory state but records evidence**: both hook recall and MCP `memory_search` read Qdrant and write retrieval/operation evidence. MCP `memory_add`/`update`/`delete` are synchronous write tools.
- **Dream writes are staged and journaled**: Dream cannot write directly from LLM output; Stage 9 validation and Stage 10 commit sit between proposal generation and Qdrant/file writes.
- **The archive is the transcript source of truth**; Qdrant is the memory vector/search source of truth; provenance SQLite is the authoritative session/memory lineage registry.

## 3. Component relationships and interfaces

### 3.1 Request and data paths

```mermaid
flowchart LR
    subgraph Ingress
        HK[Hook JSON stdin]
        MP[MCP JSON-RPC stdio]
        CLI[CLI arguments]
        SCH[OS scheduler or idle spawn]
        HTTP[Warm bridge HTTP]
    end

    subgraph AdapterServices
        DISPATCH[dispatcher.run routing]
        CAPTURE[capture and normalize]
        RECALL[local_search_memories]
        DREAMSVC[dream runctl and runtime]
        INSTALL[install and maintenance CLIs]
    end

    subgraph Stores
        E[evidence]
        P[provenance]
        A[archive and FTS]
        L[shared ledger]
        Q[Qdrant]
        F[files: locks, orientation, wiki, backups]
    end

    HK --> DISPATCH
    MP --> MCPTOOLS[conversation_mcp tools]
    CLI --> INSTALL
    SCH --> DREAMSVC
    HTTP --> BRIDGE[BridgeServer]
    DISPATCH --> E
    DISPATCH --> A
    DISPATCH --> PEND[Pending handoff]
    PEND --> WORK[flush_worker]
    WORK --> CAPTURE
    CAPTURE --> P
    CAPTURE --> A
    CAPTURE --> Q
    CAPTURE --> L
    DISPATCH --> RECALL
    MCPTOOLS --> RECALL
    MCPTOOLS --> P
    MCPTOOLS --> L
    MCPTOOLS --> Q
    MCPTOOLS --> E
    RECALL --> BRIDGE
    BRIDGE --> Q
    RECALL --> Q
    RECALL --> E
    DREAMSVC --> L
    DREAMSVC --> Q
    DREAMSVC --> F
    INSTALL --> P
    INSTALL --> A
    INSTALL --> L
```

### 3.2 Interface contracts

| Interface | Producer | Consumer | Contract / implementation notes |
|---|---|---|---|
| Host hook command | Installer and host hooks file | `dispatcher.py` | `dispatcher.py <action> [--reason ...] [--harness ...] [--plugin-data-dir ...]`; JSON payload on stdin; optional one JSON object on stdout; process exits 0 for hook actions. Actions: `session-start`, `user-prompt`, `post-tool-use`, `subagent-start`, `subagent-stop`, `stop`, `flush`, `session-end`, `notify`. |
| Hook recall response | `dispatcher._handle_user_prompt` | Host hook runtime | Copilot dialect: `{"additionalContext": "..."}`; local/Claude dialect: `{"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": "..."}}`. No output when there are no blocks. |
| Handoff files | `handoff.enqueue` | `flush_worker.py` | `<data_dir>/pending/<sha256(cwd\0session_id\0reason)[:24]>.json`, later renamed `.running`. Contains `hook_input`, `reason`, `wait_for_inflight`, `attempts`, `session_id`, `repo_id`, optional `capture_context`, optional `delay_seconds`. Exclusive creation prevents duplicate workers. |
| Evidence store API | `memory_core.EvidenceStore` and core helpers | Dispatcher, worker, recall, backfill | SQLite WAL database; events, session scopes, flushes, retrievals, operations, sidekick runs, settings. Shared by processes through the file system, not IPC. |
| Provenance registry API | `provenance.Registry`, `federation.FederatedRegistry` | Capture, worker, MCP, recall, Dream | SQLite WAL; writes go to primary registry; MCP and recall read primary plus sibling `*-plugin` dirs. Composite session key `(machine_id, session_id)`. |
| Archive files | `archive.ArchiveStore`, `archive_sync` | Capture, MCP conversation tools, viewer, Dream evidence slices | `<data_dir>/archive/<machine_id>/<session_id>/events.jsonl` (or `messages.jsonl` for Codex message-only), `meta.json`, optional `checkpoints/cp-N.json`. Archived bytes, not live host files, are the source of truth. |
| Archive FTS index | `archive_index.ArchiveIndex` | MCP conversation tools, `conversation_search` | `<data_dir>/archive-index.db`, FTS5 virtual table `conv(session_id UNINDEXED, ..., user_text, assistant_text, title UNINDEXED)`. Rebuildable/disposable accelerator. |
| Warm bridge HTTP | `bridge.py` | `local_swap._retrieve_hits` and other local callers | Bound to `127.0.0.1:<bridge_port>` (default 8791). `GET /health` -> JSON readiness; `POST /search` with `{query, filters, limit, threshold, exclude_archived}` -> `{results: [...]}`. Single-instance lock and idle shutdown. |
| MCP stdio | `conversation_mcp.py` | MCP clients | Line-delimited JSON-RPC 2.0, protocol `2024-11-05`, server name `mem0-companion`, version `0.1.0`. Methods `initialize`, `ping`, `tools/list`, `tools/call`. Tools: `conversation_search`, `conversation_open`, `conversation_list`, `memory_search`, `memory_add`, `memory_sources`, `memory_list`, `memory_update`, `memory_delete`; optional `wiki_list`, `wiki_read` only when wiki is enabled. |
| MCP stdio (legacy) | `adapter/core/mcp_server.py` | Codex/legacy clients | Server name `mem0`, protocol `2024-11-05`; single `search_memories` tool backed by the core `search_memories` path. Installer's MCP surface policy can remove or disable this competing surface; see [`install.py`](../adapter/mem0_adapter/install.py). |
| CLI verbs | `adapter/mem0_adapter/__main__.py` | Operator, scripts, scheduler | `python -m mem0_adapter {backfill, eval, install, status, doctor, bridge, conversation-mcp, migrate, dream} ...`. Each verb maps to a module `main(argv)`. |
| Qdrant REST | `qdrant_rest.QdrantRest` and `recall.Searcher` | Recall, CAS patch, Dream, GC, migration | Qdrant collection configured through stack topology; `POST /collections/<collection>/points/scroll`, `/points`, `/points/payload`, `/points/payload/delete`, `/points/search`, `/points/delete`, `/snapshots`, etc. Mem0 `Memory` uses its own Qdrant client for add/update/delete. |
| LLM endpoint | `llm_provider` and `dream.llm` | Capture, MCP `memory_add`, Dream | Extraction uses `llm` settings via `Memory` or stack factory; Dream uses `llm` fast tier and `llm_smart` smart tier. OpenAI-compatible and Anthropic routes are HTTP; AWS Bedrock uses boto3. Non-loopback remote URLs require `allow_cloud_egress=true`; Bedrock always requires it. |
| Configuration | `config.load_config` | All processes | Precedence: built-in `DEFAULTS`, then `<data_dir>/config.json`, then environment overrides (`MEM0_CODE_<NAME>` / `PLUGIN_OPTION_<NAME>`), plus special `MEM0_CODE_DATA_DIR`, `MEM0_USER_ID`, `MEM0_TELEMETRY`. Invalid loaded domains fail loud; bad files or env values degrade with warnings. |
| File locks | `locks.FileLock` and helpers | Workers, MCP write tools, Dream, alias swap | Cross-process exclusive lock files under `<shared_dir>/locks/` with in-process `RLock`; `qdrant-write.lock`, `dream.lock`, `alias-insert.lock`, plus alias barrier files. |

### 3.3 Representative component interaction

```mermaid
sequenceDiagram
    participant H as Coding-agent host
    participant D as dispatcher.py
    participant E as EvidenceStore
    participant A as archive_sync + archive_index
    participant W as flush_worker.py
    participant C as capture.capture_session
    participant P as provenance.Registry
    participant M as Memory / LLM provider
    participant Q as Qdrant
    participant R as recall.Searcher

    H->>D: hook JSON on stdin
    D->>D: canonicalize + log_payload (redacted, bounded)
    alt stop or session-end
        D->>E: record assistant_stop / session events
        D->>A: sync_archive_and_index(cfg, session_id, ...)
        A->>P: upsert session metadata + archive_path
        A-->>D: archive append status + indexed flag
        D->>W: enqueue handoff (periodic or delayed idle)
    else user-prompt
        D->>E: record_user_prompt plus optional orientation and recall
        D->>R: local_search_memories -> Qdrant / bridge
        R-->>D: ranked memories
        D-->>H: additionalContext JSON
    else flush
        D->>W: enqueue handoff (no inline extraction)
    end
    W->>C: local_flush_session -> capture_session
    C->>P: read cursor + upsert metadata + link returned memories
    C->>A: archive transcript increment + FTS update
    C->>M: Memory.add(normalized messages, metadata)
    M->>Q: write extracted memory vectors and payloads
    C->>P: advance_cursor + audit log
    C->>E: update flush status and operations
```

## 4. Module responsibilities

### 4.1 Process entry points

| File | Main symbols | Responsibility |
|---|---|---|
| [`adapter/mem0_adapter/__main__.py`](../adapter/mem0_adapter/__main__.py) | `_VERBS`, `main` | Package CLI dispatcher; disables Mem0 telemetry before importing any verb. |
| [`adapter/mem0_adapter/dispatcher.py`](../adapter/mem0_adapter/dispatcher.py) | `main`, `run`, `read_payload`, `_handle_user_prompt`, `_sync_archive_guarded`, `build_capture_context`, `log_payload` | Hook process router; canonical input, redacted hook logging, event recording, recall emission, synchronous archive sync, handoff scheduling; always exits 0 for hook actions. |
| [`adapter/core/flush_worker.py`](../adapter/core/flush_worker.py) | `main` | Detached worker for one handoff; waits for delay/wait-for-inflight, runs `memory_core.checkpoint_session`, updates worker log and handoff status. |
| [`adapter/mem0_adapter/bridge.py`](../adapter/mem0_adapter/bridge.py) | `serve`, `main`, `BridgeServer`, `bridge_search`, `ensure_bridge`, `spawn_bridge`, `bridge_alive_fast` | Optional long-lived local HTTP recall server with one warm `recall.Searcher`; no memory writes and no mem0 import. |
| [`adapter/mem0_adapter/conversation_mcp.py`](../adapter/mem0_adapter/conversation_mcp.py) | `main`, `handle_request`, `_dispatch`, `call_memory_*`, `call_conversation_*`, `call_wiki_*`, `ConversationContext` | Stdio MCP server exposing archive, memory, provenance, and optional wiki tools; validates tool arguments and records redacted MCP audit lines. |
| [`adapter/mem0_adapter/dream/cli.py`](../adapter/mem0_adapter/dream/cli.py) | `main` | Dream CLI (`plan`, `run`, `status`, `inspect`, `rollback`, `restore`, `gc`, `schedule`, `audit-instructions`); disables telemetry and calls `runctl`/recovery/scheduler modules. |
| [`adapter/mem0_adapter/install.py`](../adapter/mem0_adapter/install.py) | `main`, `render_hooks`, `render_claude_hooks`, `render_codex_hooks`, `register_mcp`, `apply_surface`, `uninstall`, `write_config` | Install/uninstall primitives: hooks files, Claude settings, Codex config, MCP registration, instruction blocks, config/state writing, preflight and stack probing. |
| [`adapter/mem0_adapter/status.py`](../adapter/mem0_adapter/status.py) | `status_report`, `main` | Non-raising diagnostic report: files, hooks, pending handoffs, evidence/registry/ledger summaries, Dream status, LLM config summary, masked config. |
| [`adapter/mem0_adapter/llm_provider.py`](../adapter/mem0_adapter/llm_provider.py) | `main`, `doctor`, `format_doctor`, `select_provider`, `build_mem0_config`, `memory`, `build_llm`, `redact_before_egress` | LLM provider selection, stack template resolution, Mem0 config construction, Mem0 `Memory` factory, error mapping, redaction, doctor diagnostics. |

### 4.2 Hook, capture, archive, and transcript modules

| File | Main symbols | Responsibility |
|---|---|---|
| [`adapter/mem0_adapter/payload.py`](../adapter/mem0_adapter/payload.py) | `canonicalize` | Add snake_case aliases for Copilot camelCase hook keys exactly once at the boundary; preserve original keys and non-empty snake_case values. |
| [`adapter/mem0_adapter/trigger.py`](../adapter/mem0_adapter/trigger.py) | `matches`, `should_search`, `should_auto_recall` | Decide first-prompt recall by minimum length, later on-demand recall by configured trigger phrase or hashtag, and mid-session automatic recall around acknowledgements, prompt length, error tokens, and topic keywords. |
| [`adapter/mem0_adapter/handoff.py`](../adapter/mem0_adapter/handoff.py) | `enqueue`, `reconcile`, `handoff_name`, `_running_is_fresh` | Atomic handoff file creation with stable digest names; stale worker recovery; reaping orphaned `prepared` flush packets. |
| [`adapter/mem0_adapter/autoschedule.py`](../adapter/mem0_adapter/autoschedule.py) | `schedule_after_stop`, `extraction_ready`, `auto_flush_enabled`, `idle_flush_seconds`, `stack_up` | Stop-path flush scheduling: periodic checkpoint first, idle fallback with optional delayed handoff; provider-validity gate; optional cached TCP probe of stack LLM on idle path only. |
| [`adapter/mem0_adapter/capture.py`](../adapter/mem0_adapter/capture.py) | `capture_session`, `_capture_message_only`, `build_metadata`, `resolve_transcript`, `resolve_host`, `derive_title`, `_dream_after_capture` | Incremental parsing and capture pipeline: transcript resolution, metadata merge, archive sync, normalization, `Memory.add` batches, provenance linking, cursor advance, reinforcement/dedupe calls, Dream counter hook. |
| [`adapter/mem0_adapter/normalizer.py`](../adapter/mem0_adapter/normalizer.py) | `to_messages`, `chunk_messages`, `_strip_injected` | Convert parser records to Mem0 messages; bound tool args/results; optionally include/exclude reasoning; strip previously injected recall spans and memory-tool results; chunk at turn boundaries by estimated token budget. |
| [`adapter/mem0_adapter/parsers/`](../adapter/mem0_adapter/parsers/) | `get_parser`, `resolve_parser`, `copilot_events.parse`, `claude_code.parse`, `codex.parse`, `codex.parse_message_only`, `local_chatsessions.parse` | Parse host-specific transcript formats into `ParsedSession`/`Record` structures; support incremental byte offsets. |
| [`adapter/mem0_adapter/transcript.py`](../adapter/mem0_adapter/transcript.py) | `resolve`, `read_events`, `TranscriptRef`, `ReadStats` | Locate live transcripts in the documented order; read complete JSONL lines from a byte cursor without raising; report missing transcripts. |
| [`adapter/mem0_adapter/archive.py`](../adapter/mem0_adapter/archive.py) | `ArchiveStore` | Append raw bytes into `archive/<machine_id>/<session_id>/events.jsonl`, write message-only archives, copy compaction checkpoints, finalize/gzip, retention helpers. |
| [`adapter/mem0_adapter/archive_sync.py`](../adapter/mem0_adapter/archive_sync.py) | `sync_archive_and_index` | Synchronous archive append and FTS index refresh for stop/session-end/memory_add; never raises; returns status/reason/indexed details. |
| [`adapter/mem0_adapter/archive_index.py`](../adapter/mem0_adapter/archive_index.py) | `ArchiveIndex`, `index_archive`, `rebuild`, `session_text` | FTS5 `conv` index over archived session user/assistant text with metadata columns and BM25 search. |
| [`adapter/mem0_adapter/viewer.py`](../adapter/mem0_adapter/viewer.py) | `render`, `render_archive`, `render_claude_code` | Render archived sessions to Markdown under `renders/<session_id>.md` for `conversation_open`. |
| [`adapter/mem0_adapter/session_context.py`](../adapter/mem0_adapter/session_context.py) | `resolve_active_session`, `ensure_session`, `manual_session_id`, `manual_title` | Resolve which session a manual memory write belongs to using env, MCP `_meta`, evidence recency/workspace, and manual fallback; ensure a registry session row exists. |

### 4.3 Provenance, state, vector, and safety modules

| File | Main symbols | Responsibility |
|---|---|---|
| [`adapter/mem0_adapter/provenance.py`](../adapter/mem0_adapter/provenance.py) | `Registry`, `open_registry` | SQLite WAL registry for machines, sessions, memories, duplicate marks, tombstones, and sync log. Authoritative provenance and session metadata. |
| [`adapter/mem0_adapter/federation.py`](../adapter/mem0_adapter/federation.py) | `discover_sibling_data_dirs`, `FederatedRegistry`, `FederatedArchiveIndex`, `open_federated_registry`, `open_federated_archive_index` | Read across sibling `*-plugin` data dirs while writing to primary; discover existing DBs without creating files. |
| [`adapter/mem0_adapter/ledger.py`](../adapter/mem0_adapter/ledger.py) | `Ledger`, `open_ledger`, DDL constants, `SCHEMA_VERSION = "2"` | Shared per-user `memory-ledger.db`: memory state, encounters, edges, Dream counters/runs/checkpoints/cache, durable cluster memos, artifacts, lineage, proposals, journal, open questions, topic pages. |
| [`adapter/mem0_adapter/payload_ops.py`](../adapter/mem0_adapter/payload_ops.py) | `token`, `get_points`, `patch_payload`, `PatchResult` | Compare-and-swap payload patching through Qdrant REST, revision increment, and write-lock handling. |
| [`adapter/mem0_adapter/qdrant_rest.py`](../adapter/mem0_adapter/qdrant_rest.py) | `QdrantRest`, `_request`, `scroll_filtered_records`, `ensure_payload_indexes` | Standard-library Qdrant REST wrapper used by adapter-side reads, payload patches, snapshots, GC, migration, and Dream. |
| [`adapter/mem0_adapter/locks.py`](../adapter/mem0_adapter/locks.py) | `FileLock`, `LockTimeout`, `qdrant_write_lock`, `dream_lock`, `alias_insert_lock` | Cross-process file locks with in-process RLock, Windows `msvcrt` and POSIX `fcntl` backends. |
| [`adapter/mem0_adapter/local_swap.py`](../adapter/mem0_adapter/local_swap.py) | `memory`, `resolve_factory`, `searcher`, `local_search_memories`, `local_flush_session`, `_local_doctor`, `_local_forget_repo`, `apply` | Rebinds vendored core cloud functions to local implementations; owns cold retrieval, local flush, local forget, and search/fetch paths. |
| [`adapter/mem0_adapter/reinforce.py`](../adapter/mem0_adapter/reinforce.py) | `run_pass`, `observe_recalls` | Capture-time reinforcement: cosine similarity candidates, conflict edges, encounter aggregation, survivor payload updates, redundant-new-memory archival or recurrence edges, recall-observed refresh. |
| [`adapter/mem0_adapter/dedupe.py`](../adapter/mem0_adapter/dedupe.py) | `run_post_pass`, `threshold_for`, `scan_filters`, `_consolidated` | Config-banded duplicate handling over newly added memories: mark near-duplicates, or merge + tombstone at high bands. |
| [`adapter/mem0_adapter/entities.py`](../adapter/mem0_adapter/entities.py) | `extract`, `negations`, `numeric_literals`, `conflicts`, `new_entities`, `user_evidence`, `error_tokens` | Deterministic technical entity and conflict helpers used by reinforcement, dedupe, and Dream. |
| [`adapter/mem0_adapter/tags.py`](../adapter/mem0_adapter/tags.py) | `normalize_tag`, `normalize_tags`, `extract_hashtags`, `merge_tags`, `has_fenced_code` | Tag normalization and inline hashtag extraction outside code fences; verbatim code-block detection. |
| [`adapter/mem0_adapter/categories.py`](../adapter/mem0_adapter/categories.py) | `PRIMARY`, `USER_WRITABLE`, `SEARCHABLE`, `RESERVED` | Shared category lists for MCP and Dream; `synthesized_knowledge` is reserved for Dream artifacts. |
| [`adapter/mem0_adapter/reopen.py`](../adapter/mem0_adapter/reopen.py) | `status_for`, `_archive_exists`, `STOP_INSTRUCTION` | Compute reopen contract fields (`reopen_kind`, `reopen_command`, `archive_path`, UI steps, reason) without fabricating commands or paths. |
| [`adapter/mem0_adapter/scoping.py`](../adapter/mem0_adapter/scoping.py) | `resolve_scope`, `build_search_filters`, `canonical_user_id`, `command_verified`, `resume_command` | Canonical identity and scope-to-Qdrant filter construction; verified resume command formatting per host. |
| [`adapter/mem0_adapter/platforms.py`](../adapter/mem0_adapter/platforms.py) | `disable_mem0_telemetry`, `hook_python`, `data_dir`, `vscode_user_dir`, `no_window_kwargs`, `log_stderr`, `log_stdout` | Cross-platform path/interpreter helpers, Windows `pythonw` trampoline handling, telemetry kill switch, windowless child-process flags, safe logging. |

### 4.4 Recall, LLM, MCP, and operations modules

| File | Main symbols | Responsibility |
|---|---|---|
| [`adapter/mem0_adapter/recall.py`](../adapter/mem0_adapter/recall.py) | `Searcher`, `load_topology`, `build_qdrant_filter`, `score_and_rank`, `rank`, `dedupe_same_session`, `format_recall` | Hybrid dense+BM25 Qdrant search, hybrid scoring, recency/project/tag/recurrence/decay ranking, same-session collision handling, bounded recall text formatting with reopen footer. |
| [`adapter/mem0_adapter/orientation.py`](../adapter/mem0_adapter/orientation.py) | `load_index`, `build_block`, `register_lines`, `set_post_compact_flag`, `pop_post_compact_flag`, `rewrite_without`, `index_path` | Render orientation context from the Dream index and operator pins; register orientation evidence; rewrite citations after deletion; detect stale index age. |
| [`adapter/mem0_adapter/bridge.py`](../adapter/mem0_adapter/bridge.py) | `BridgeServer`, `BridgeHandler`, `bridge_health`, `bridge_search`, `ensure_bridge`, `spawn_bridge_async`, `serve` | Optional warm HTTP recall process with single-instance lock, heartbeat mtime, idle timeout, and read-only search. |
| [`adapter/mem0_adapter/llm_provider.py`](../adapter/mem0_adapter/llm_provider.py) | `resolve_section`, `section_view`, `select_provider`, `resolve_key`, `build_mem0_config`, `memory`, `build_llm`, `redact_before_egress`, `doctor` | Extraction provider abstraction, local/remote egress policy, key resolution, Mem0 config creation, provider pinning, secret/home redaction, doctor probing. |
| [`adapter/mem0_adapter/stack_config.py`](../adapter/mem0_adapter/stack_config.py) | `resolve_base_config` | Resolve the provider template from stack factory, `<mem0_install>/config.json`, `llm.base_config` path, or `stack_topology`; never lets a broken stack block a non-stack provider. |
| [`adapter/mem0_adapter/conversation_mcp.py`](../adapter/mem0_adapter/conversation_mcp.py) | `TOOL_DEFS`, `handle_request`, `call_memory_search`, `call_memory_add`, `call_memory_update`, `call_memory_delete`, `call_memory_sources`, `call_conversation_*`, `ConversationContext` | Stdio MCP tools, argument validation, response shaping, MCP audit recording, federated archive/provenance access. |
| [`adapter/mem0_adapter/mcp_audit.py`](../adapter/mem0_adapter/mcp_audit.py) | `configure`, `record`, `status_summary`, `resolve_log_dir`, `audit_tool` | Daily JSONL MCP audit log with argument/result summary, redaction/bounds, fallback dir, retention and status summary. |
| [`adapter/mem0_adapter/backfill.py`](../adapter/mem0_adapter/backfill.py) | `discover`, `run_backfill`, `backfill_session`, `load_state`, `save_state`, `main` | Import historical sessions from Copilot, chatsessions, Claude Code, Codex, or bundles with archive, FTS, extraction, registry, dedupe, and resumable state. |
| [`adapter/mem0_adapter/migrate.py`](../adapter/mem0_adapter/migrate.py) | `classify_point`, `build_inventory`, `apply_actions`, `rollback_operations`, `main` | Explicit optional identity migration with inventory approval, rehearsal, journal, backup, apply, verify, and rollback. |
| [`adapter/mem0_adapter/eval.py`](../adapter/mem0_adapter/eval.py) | `load_questions`, `run_eval`, `score_answer`, `aggregate`, `main` | Recall evaluation harness over JSONL question sets (`Recall@1/@5`, session-ID accuracy, keyword hit rate, latency p95). |
| [`adapter/mem0_adapter/harnesses.py`](../adapter/mem0_adapter/harnesses.py) | `HarnessProfile`, `PROFILES`, `get`, `detect` | Single source of truth for host, source agent, dialect, default data dir, parser/format, and resume metadata. |
| [`adapter/mem0_adapter/install.py`](../adapter/mem0_adapter/install.py) | rendering and install primitives listed above | Host-specific hook/config/MCP installation and uninstallation primitives. |
| [`adapter/mem0_adapter/dream/`](../adapter/mem0_adapter/dream/) | `cli`, `runctl`, `collector`, `runtime`, `validator`, `committer`, `commit_core`, `llm`, `prompts`, `models`, `scheduler`, `quiescence`, `resources`, `transcripts`, `orienter`, `wiki`, `gc`, `rollback` | Offline Dream pipeline and scheduler; details in [DREAM_MECHANISM.md](DREAM_MECHANISM.md). |
| [`scripts/`](../scripts/) | `install.ps1`, `uninstall.ps1`, `sync_core.py`, `run_conformance.py`, patch helpers | Windows installer/uninstaller, vendoring/audit, conformance runner, and stack/patch helpers. |

### 4.5 Vendored core (`adapter/core/`)

| File | Responsibility |
|---|---|
| [`memory_core.py`](../adapter/core/memory_core.py) | `EvidenceStore` SQLite schema and event/flush/retrieval/operation helpers; repo resolution; repo context; redaction and bounding; compression/checkpoint event selection; original upstream flush/search/forget functions replaced by `local_swap.apply()`; doctor helpers. |
| [`hook_runner.py`](../adapter/core/hook_runner.py) | Handoff launch (`_launch_handoff`), pending handoff recovery, stop/event helpers, core hook entry point. |
| [`flush_worker.py`](../adapter/core/flush_worker.py) | Detached flush process, handoff state machine, delay/wait handling, retry/terminal cleanup. |
| [`mcp_server.py`](../adapter/core/mcp_server.py) | Legacy `mem0` MCP server exposing `search_memories`. |
| [`memory_cli.py`](../adapter/core/memory_cli.py) | Core status/forget CLI; adapter installation can apply MCP surface policy around it. |
| [`telemetry.py`](../adapter/core/telemetry.py) | Upstream telemetry client, hard-disabled by local patch and `platforms.disable_mem0_telemetry()` / `os.environ["MEM0_TELEMETRY"]="false"`. |

Vendoring is owned by `scripts/sync_core.py`; `adapter/core/.sync-manifest.json` records file hashes, upstream commit, and applied patches (`url-neutralize`, `local-swap`, `telemetry-disable`, `flush-capture-context`). `sync_core.py --check` is the drift gate.

## 5. Process model, background workers, and scheduled tasks

### 5.1 Process boundaries

| Process | Started by | Lifespan | Primary writes | Does not do |
|---|---|---|---|---|
| `dispatcher.py` | Host hook command | Short-lived, one hook action per process | `evidence.sqlite3`, `logs/hooks.jsonl`, `plugin-errors.log`, pending handoffs, synchronous archive/FTS on stop/session-end | Blocking extraction; waiting for the LLM; non-zero exit for hook errors |
| `flush_worker.py` | `hook_runner._launch_handoff()` from handoff enqueue | Detached, one handoff job per process, can outlive host | `evidence.sqlite3` flush/operation rows, provenance DB, archive files, FTS index, Qdrant memories via `Memory.add`, shared ledger encounters/edges/counters, worker log | Handling host hook stdout; editing install/host files |
| `bridge.py` | Lazy spawn from `local_swap`/dispatcher, Windows logon task if registered, or `python -m mem0_adapter bridge` | Long-lived until idle timeout (`bridge_idle_minutes`, default 30) or signal | `bridge.lock`, `logs/bridge.log`, optional `bridge.spawn` | Writing Qdrant or memory state; importing mem0 |
| `conversation_mcp.py` | MCP host from `mcp.json` / `.claude.json` / Codex MCP config | Long-lived stdio server while the host runs | Provenance/archive/index on `memory_add`/`conversation_open`, Qdrant writes on memory tools, shared ledger state/artifacts, MCP audit JSONL | Accepting a model-supplied `user_id`; exposing archive paths to tool callers |
| `dream.cli` / Dream worker | Manual CLI, OS scheduler, capture-hook idle volume trigger | One run per process; lock-protected; plan or apply | Ledger tables, Dream backup/snapshot artifacts, Qdrant points/patches on apply, orientation index, optional wiki files, `dream/logs/dream.jsonl` | Qdrant writes in plan mode; bypassing Stage 9 validation or locks |
| `install.py` / PowerShell installer | Operator/script | One command | `config.json`, install state, hook files, Claude/Codex config, MCP config, instruction blocks, optional Windows bridge task | Removing unmanaged user content; modifying `adapter/core` |
| `backfill.py` / `migrate.py` / `eval.py` / `status.py` / `llm_provider.py doctor` | Operator/script | One command | Backfill/migration outputs and state/journal; status/doctor are diagnostic and non-writing except optional migration backup/journal | Automatic background execution; silent destructive changes |

`local_swap.apply()` rebinds the core `memory_core` namespace (`api_key`, `flush_session`, `search_memories`, `_doctor_mem0_authentication`, `forget_remote_repo`, and optionally `_git`) so the vendored worker and prompts execute local adapter behavior rather than the neutralized upstream cloud path. `local_swap` is applied when adapter code imports/initializes; the core must remain compatible with the required symbols.

### 5.2 Background workers

| Background worker | Mechanism | Trigger | Shutdown / retry behavior |
|---|---|---|---|
| Flush worker | `flush_worker.py` detached process via `hook_runner._launch_handoff` | `autoschedule.schedule_after_stop` periodic/idle, `stop`/`session-end`/`flush`/`notify` dispatcher paths | Handoff removed on terminal statuses; `.running` reverts to `.json` for retry on non-terminal failure; max attempts in `memory_core.prepare_flush` (5); pre-compact `nothing-to-flush` may retry once. |
| Warm recall bridge | `bridge.py` HTTP server, one per data dir | Optional (default `warm_bridge=false`); lazy `ensure_bridge`/`spawn_bridge_async`, `python -m mem0_adapter bridge`, or Windows logon scheduled task if installer registered it | Idle monitor thread shuts down after `bridge_idle_minutes`; single-instance lock; spawn rate-limited by `bridge.spawn` (30 s). |
| Dream idle worker | Detached `python -m mem0_adapter dream run --trigger idle --delay 900 --data-dir ...` spawned by `runctl.maybe_spawn_idle_run` from `capture._dream_after_capture` | After capture flush when `dream.enabled`, `idle_trigger_enabled`, adds >= `volume_trigger_count` (40), elapsed since `last_completed_at` >= `min_interval_hours` (6), and `dream.lock` is free | Sleeps `--delay 900`; then normal run guards apply. No separate timer process. |
| Dream heartbeat thread | `runctl.Heartbeat`, SQLite thread | Active while a Dream run is in progress | Updates `dream_runs.heartbeat_at` every 15 s on a short-lived SQLite connection; stopped in context-manager exit. |
| Bridge monitor thread | `bridge.serve` `threading.Thread` | While bridge server serves | Updates lock mtime every second; shuts server down on idle expiry. |
| MCP audit flush? | No separate audit thread; `mcp_audit.record` appends one line per `tools/call` synchronously | Every MCP tool call | Never fails the tool call. |

### 5.3 Scheduled tasks

The adapter creates scheduled tasks only when an operator explicitly asks; it does not install them implicitly.

| Task / mechanism | Creator | Platform | Schedule / command |
|---|---|---|---|
| Windows bridge logon task `mem0-adapter-bridge` | `scripts/install.ps1 -RegisterTask` (optional) | Windows | `schtasks /Create /TN "mem0-adapter-bridge" /TR "\"<VenvPy>\" \"<Adapter>\mem0_adapter\bridge.py\"" /SC ONLOGON /RL LIMITED /F` |
| Dream Windows task `\Mem0CompanionDream` | `python -m mem0_adapter dream schedule --install` via `dream/scheduler.py` | Windows | Daily XML task at `dream.schedule_local_time` (default `02:30`), `StartWhenAvailable`, `ExecutionTimeLimit=PT15M`, `MultipleInstancesPolicy=IgnoreNew`, `Priority=7`; runs `pythonw.exe` if sibling exists else configured python, with `-m mem0_adapter dream run --trigger scheduled --data-dir "<data_dir>"`. XML is written to `<shared_dir>/dream/task.xml`. |
| Dream systemd user timer `mem0-companion-dream.timer` | `dream schedule --install` | Linux with systemd user | `OnCalendar=*-*-* HH:MM:00`, `Persistent=true`, `Nice=10` service; enabled with `systemctl --user enable --now mem0-companion-dream.timer`. |
| Dream cron entry | `dream schedule --install` fallback when systemctl unavailable | Linux cron | User crontab line at configured hour/minute with marker `# mem0-companion-dream`. |
| Dream launchd agent `com.mem0companion.dream` | `dream schedule --install` | macOS | `~/Library/LaunchAgents/com.mem0companion.dream.plist`, `StartCalendarInterval` hour/minute, `launchctl bootstrap gui/<uid> ...`. |
| Idle Dream spawn | `capture._dream_after_capture` + `runctl.maybe_spawn_idle_run` | All platforms | Detached process with `--trigger idle --delay 900`; no OS task registration and no persistent timer. |

```mermaid
flowchart TD
    HOST[Host hook event] --> DISP[dispatcher.py]
    DISP -->|stop/session-end/flush/notify| HANDOFF[pending handoff file]
    HANDOFF --> WORKER[flush_worker.py detached]
    WORKER --> CAP[capture_session]
    CAP --> DREAMHOOK[_dream_after_capture]
    DREAMHOOK -->|threshold met| IDLE[detached dream run --trigger idle]
    DISP -->|user-prompt recall| SEARCH[local_search_memories]
    SEARCH -->|warm_bridge true| BRIDGE[bridge.py 127.0.0.1]
    SEARCH -->|cold path| SEARCHER[recall.Searcher]
    INSTALL[install.ps1 -RegisterTask] --> TASK1[Windows logon task mem0-adapter-bridge]
    TASK1 --> BRIDGE
    DREAMSCHED[dream schedule --install] --> TASK2[Windows Task / systemd timer / cron / launchd]
    TASK2 --> DREAMRUN[dream run --trigger scheduled]
    DREAMRUN --> DREAMWORKER[dream worker process]
```

## 6. Databases and storage

### 6.1 Storage map

```mermaid
flowchart TB
    subgraph DD[data_dir]
        CFG[config.json and install-state.json]
        EDB[(evidence.sqlite3 WAL)]
        PDB[(provenance.db WAL)]
        AIDX[(archive-index.db FTS5 WAL)]
        ARC[archive/machine/session/events.jsonl or messages.jsonl + meta.json]
        REND[renders/session.md]
        PEND[pending/*.json and *.running]
        LOGS[logs/hooks.jsonl, plugin-errors.log, bridge.log, flush-worker.log]
        BRT[bridge.lock and bridge.spawn]
    end
    subgraph SH[shared_dir default data_dir parent / shared]
        LED[(memory-ledger.db WAL)]
        DLOG[dream/logs/dream.jsonl]
        DORI[dream/dream-index.user.json]
        DBACK[dream/backups/ledger backup db]
        DCOLD[dream/cold-archive/YYYY-MM.jsonl.gz]
        DWIKI[dream/wiki/user/*.md]
        DTMP[dream/tmp/run_id]
        DTASK[dream/task.xml]
        LOCKS[locks/qdrant-write.lock, dream.lock, alias-insert.lock]
    end
    subgraph EXT[External]
        QDR[(Qdrant collection)]
        MEM0DB[Stack history_db_path e.g. data_dir/history.db]
        AUDIT[mcp_log_dir default C:/temp/logs/mem0/mcp-YYYY-MM-DD.jsonl]
    end
    CFG --> EDB
    EDB --> PEND
    PEND --> ARC
    ARC --> AIDX
    ARC --> REND
    PDB --> ARC
    PDB --> AIDX
    LED --> QDR
    QDR --> MEM0DB
    AUDIT --> LOGS
```

### 6.2 Store ownership and semantics

| Store | Location | Owner / writer | Format and key contents | Durability / recovery |
|---|---|---|---|---|
| Plugin config | `<data_dir>/config.json` | Installer or operator; `config.Config.save()` | JSON merged over `DEFAULTS`; unknown keys preserved. | Human-editable; invalid JSON degrades with warnings; invalid loaded domains raise `ConfigError`. |
| Install state | `<data_dir>/install-state.json` | `install.write_install_state` | Version, timestamp, install params. | Informational; not used for runtime decisions. |
| Evidence DB | `<data_dir>/evidence.sqlite3` | `memory_core.EvidenceStore`; core helpers; worker; recall; backfill | WAL; `events`, `session_scopes`, `flushes`, `retrievals`, `operations`, `sidekick_runs`, `settings`. | Corrupt DB is quarantined to `.corrupt-<epoch>` by `EvidenceStore` and recreated; events are short-lived hook evidence unless moved into archives/memories. |
| Provenance registry | `<data_dir>/provenance.db` | `provenance.Registry`; `archive_sync`; capture; MCP `memory_add`/`memory_delete`; backfill | WAL; `machines`, `sessions`, `memories`, `dup_marks`, `tombstones`, `sync_log`; sessions keyed by `(machine_id, session_id)` and include parser/workspace/project/archive/cursor/title fields. | Authoritative provenance; forwarding-key and capture-span columns migrate with `_migrate`; tombstone records reason/replacement/provenance snapshot. |
| Archive plus FTS | `<data_dir>/archive/...` and `<data_dir>/archive-index.db` | `archive.ArchiveStore`, `archive_sync`, `archive_index`, `backfill` | Raw `events.jsonl` (or `messages.jsonl`) + `meta.json`; FTS5 `conv` with session metadata, user_text, assistant_text, title. | Archive is transcript source of truth; FTS index is disposable/rebuildable. `ArchiveStore.finalize()`/`gc()` exist but no automatic runtime caller was found. |
| Renders | `<data_dir>/renders/<session_id>.md` | `viewer.render_archive` via MCP `conversation_open` | Markdown rendering of archived session. | Safe to regenerate; missing archive yields an explicit not-found response. |
| Pending handoffs | `<data_dir>/pending/` | `handoff`, `flush_worker`, `hook_runner` | Atomic `.json` handoff files, `.running` active worker files; stable SHA-256 names for live handoffs. | Created with `O_CREAT|O_EXCL`; stale `.running` recovered; orphaned `prepared` flush rows reaped by `handoff.reconcile`. |
| Logs | `<data_dir>/logs/` (hook/bridge logs), `<data_dir>/plugin-errors.log`, `<data_dir>/flush-worker.log`, `<shared_dir>/dream/logs/` | Dispatcher, worker, bridge, Dream | Hook JSONL and Dream JSONL are redacted/bounded; `plugin-errors.log`, `flush-worker.log`, and `logs/bridge.log` are append-only text and not guaranteed redacted. Dream rotates `dream.jsonl` at 10 MB with four backups. | Best-effort; logging failures are swallowed so hooks/workers do not fail for diagnostics. `status.py` checks `logs/plugin-errors.log` while the writers use the data-dir root. |
| MCP audit | `mcp_log_dir` default `C:\temp\logs\mem0\mcp-YYYY-MM-DD.jsonl` | `mcp_audit.record` and shared patched stack server | One JSON line per initialize/tool call: timestamp, server, tool, status, connection, duration, redacted bounded args/result/error. | Fallback to `<data_dir>/logs/mcp`; optional retention days; never breaks tool call. |
| Shared ledger | `<shared_dir>/memory-ledger.db` (default `<data_dir parent>/shared`) | `ledger.Ledger`; reinforce; Dream commit/rollback; MCP delete/update artifact state | WAL; schema version 2; `schema_meta`, `memory_state`, `memory_encounters`, `memory_edges`, `dream_counters`, `dream_runs`, `dream_checkpoints`, `dream_cluster_cache`, `dream_cluster_memos`, `dream_artifacts`, `dream_lineage`, `dream_proposals`, `dream_journal`, `dream_open_questions`, `dream_topic_pages`. | Per-user durable state and Dream journal/rollback foundation; Stage 4 memos are reusable by cluster key; Dream backs up to `dream/backups/memory-ledger-<run_id>.db` before apply commit. |
| Locks and coordination | `<shared_dir>/locks/`, `<data_dir>/bridge.lock`, `<data_dir>/bridge.spawn`, alias barrier | `locks.py`, `bridge.py`, Dream, alias swap | Exclusive lock files with in-process RLock; bridge pid/mtime lock; spawn timestamp; alias barrier marker. | Stale bridge locks handled by liveness/mtime; Dream stale commits recovered via heartbeat age; lock timeouts surface structured errors. |
| Qdrant vector store | Configured Qdrant collection (default `127.0.0.1:6333`, collection `mem0` resolved via stack topology) | Mem0 `Memory` for add/update/delete; adapter CAS patch, Dream, GC, migration through Qdrant REST | Points with vector + payload: `data`/memory text, hash, user/provenance and flattened metadata fields, Dream artifact fields (`origin`, `dream_kind`, `epistemic_status`, `dream_state`, `decay_factor`, `encounter_count`, `source_memory_ids`, lineage, etc.); `rev` for CAS. | External service; Dream takes snapshots and journals before writes; GC cold-archives before hard delete; payload indexes can be ensured with `qdrant_rest.ensure_payload_indexes`. |
| Stack history | Stack-configured `history_db_path` (e.g. `<data_dir>/history.db` synthesized from topology) | Mem0 stack | Owned by Mem0, not adapter; not managed by adapter migrations. | Depends on Mem0 stack. |

### 6.3 Storage transformations

- **Hook event → evidence**: `dispatcher.run` canonicalizes payload aliases, records redacted bounded hook payload to `logs/hooks.jsonl`, then core helpers insert ordered `events` rows (`session_start`, `user_prompt`, `assistant_stop`, `tool_result`, `tool_failure`, `subagent_start`, `subagent_stop`) with repo/app/session identity.
- **Live transcript bytes → archive**: `archive_sync` or `capture` reads `[cursor,size)` from the live transcript into `archive/<machine>/<session>/events.jsonl`; `meta.json` stores content hash, cursor, bytes, parser, workspace, project, session start; compaction checkpoint files copy under `checkpoints/`.
- **Archive → FTS row**: `archive_index.index_archive` parses the archive through the session parser, joins user/assistant text, and upserts one `conv` row per session.
- **Archive/normalized messages → memories**: `normalizer.to_messages` converts parser records into role/content messages, bounds tool bodies, strips injected recall spans, redacts before egress, and `chunk_messages` batches turns. `Memory.add` creates points; capture links returned IDs with event ranges, text hash, tags, and capture span.
- **Memory payload mutation → paired ledger state**: capture reinforcement/dedupe, MCP update/delete, and Dream writes update the Qdrant payload and the ledger/provenance/tombstone state in the same operation; Dream uses journal before/after images for reverse recovery.

## 7. LLM integration

### 7.1 Extraction provider architecture

```mermaid
flowchart LR
    CFG[config.json + env] --> LP[llm_provider.select_provider]
    CFG --> SC[stack_config.resolve_base_config]
    LP -->|stack or local| LOCAL[local_swap.memory -> mem0_factory]
    LP -->|openai or anthropic| MB[build_mem0_config]
    LP -->|aws_bedrock| MB
    SC --> MB
    MB --> MEM[mem0.Memory.from_config]
    MEM --> LLM[configured LLM provider]
    MEM --> EMB[stack embedder]
    MEM --> Q[Qdrant vector store]
    LOCAL --> STACK[Stack Memory factory]
    STACK --> LLM
    STACK --> EMB
    STACK --> Q
    LP --> RED[redact_before_egress]
    RED --> MEM
    LOCAL --> DREAM[Dream separate llm.py path]
```

`llm_provider.memory(cfg)` is the single extraction-Memory factory:

1. `select_provider(cfg)`: explicit `llm.provider` other than `auto` wins (`local` is an alias of `stack`); otherwise an empty `base_url` means `stack`; otherwise the URL selects the dialect (`/v1/messages`, `/anthropic`, `/anthropic/v1`, or `api.anthropic.com` -> `anthropic`; default otherwise `openai`).
2. For `stack`, `local_swap.memory()` resolves the configured `mem0_factory` (`module:function`, default `mem0_local:get_memory`) after adding stack path/site-packages; it returns the local Mem0 `Memory`.
3. For remote providers, `stack_config.resolve_base_config` resolves the non-LLM template (`auto`: stack factory `load_config()` -> `<mem0_install>/config.json` -> `stack_topology`; `none`: topology only; other: explicit JSON path). `build_mem0_config` deep-copies the template and replaces only the `llm` section. Embeddings, vector store, history, and reranker remain template-owned; the adapter does not validate that inherited endpoints are local or loopback.
4. `_build_memory` carefully creates `mem0.Memory.from_config` and caches by provider/model/base URL/region; `_pin_llm` sets client timeout/retry policy, fixed Anthropic headers and sampling compatibility, normalizes developer/system messages for Anthropic-family backends, and suppresses the eager Bedrock connectivity probe unless `llm.verify_connection` is true.

`build_llm(cfg)` builds only the Mem0 LLM instance for diagnostics/tests; it is not used for normal capture when `stack` has no standalone endpoint.

### 7.2 Provider settings, egress, and keys

- `llm` is the extraction provider and Dream fast tier; `llm_smart` is the Dream smart tier and inherits any unset field from `llm` through `resolve_section()`.
- A non-loopback OpenAI/Anthropic `base_url` is rejected unless `llm.allow_cloud_egress=true`; AWS Bedrock always requires `allow_cloud_egress=true`, `aws_region`, and a model suitable for the provider. The local stack is the default and requires no cloud key.
- **Verified egress caveat:** `_validate_llm` does not reject the direct `llm` block when `provider` is `openai` or `anthropic` and `base_url` is empty; `build_mem0_config` then leaves the SDK vendor default in place. `llm_smart` and Dream perform their own vendor-cloud checks. For strict local operation use `provider=stack` or an explicit loopback `base_url`. See [SECURITY.md](SECURITY.md).
- Key resolution order: `llm.api_key` literal -> `llm.api_key_env` environment variable (the configured value must look like an environment variable name; a literal-looking value is ignored with a warning) -> OS keyring service `mem0-companion`, user `llm` -> empty. The local-swap key function returns `LOCAL_API_KEY_SENTINEL = "local-stack"`; remote SDK construction uses `KEY_SENTINEL = "not-needed"`; no key value is logged.
- Messages pass through `redact_before_egress`: secret redaction always runs; home path replacement with `~` when `llm.redact_home_paths` is true (default true). Capture redacts normalized messages immediately before `Memory.add`; MCP `memory_add`/`memory_update` redacts before `Memory.add` or `Memory.update`.
- Error signatures are mapped by `map_error` to `llm-provider-missing`, `llm-auth`, `llm-throttled`, `llm-timeout`, or `llm-unavailable`; `doctor` reports the provider, dialect, host, auth, egress, latency, usage, error class, remediation, and operational checks without exposing keys.
- `llm.max_retries` (default 3) and `llm.timeout_ms` (default 60000) configure the SDK client where applicable. Capture failures classify the provider error and leave the provenance extraction cursor unchanged so the handoff can retry.

### 7.3 Dream LLM path

Dream uses a separate implementation in [`adapter/mem0_adapter/dream/llm.py`](../adapter/mem0_adapter/dream/llm.py) for structured stage calls:

- Fast tier (`llm`) for `2B.transcript`, `2B.recall`, `2B.triage`, `7A.categories`; smart tier (`llm_smart`) for `2C.reask`, `3.consolidate`, `4.reflect`, `5.synthesis`, `5.refresh`, `6.procedure`, `7B.orientation` (tier map also includes `7C` but current wiki stage makes no LLM call).
- Direct OpenAI-compatible HTTP `/chat/completions`, Anthropic HTTP `/v1/messages`, or Bedrock boto3 `converse`; structured output rungs `tool_forced`/`tool_auto` -> `json_schema` (OpenAI) -> `json_object`, with one schema-validation retry, temperature rejection handling, token-budget reservations, per-stage shares, request redaction, and sanitized errors.
- `dream.stage_output_tokens` supplies a per-prompt output cap to budget checks and clients. Telemetry tracks total and fast/smart tier usage, stage/prompt usage and call counts, retries, output-cap violations, and memo cache hits. Run rows persist tier token totals, effective model names, and `clusters_cached`.
- `DREAM_PIPELINE_VERSION = "3.2.0"`, `PROMPT_VERSION = "2"`, and `CLUSTER_CACHE_KEY_VERSION = "3"` are shared constants used by run metadata, checkpoints, and cluster-cache keys rather than separate version literals at call sites.
- Prompts wrap records inside `<untrusted_memory_records>` with an inert-data rule; details and exact stage behavior are in [DREAM_MECHANISM.md](DREAM_MECHANISM.md).

### 7.4 Embeddings and vector search

The extraction LLM is **not** the embedder. The local stack's embedder/vector store are inherited from the stack template, and `recall.Searcher` does local recall without importing mem0:

- `recall.load_topology(cfg)` resolves host, port, collection, embed model, and dimensions from stack config/`stack_topology` (default topology `127.0.0.1:6333`, collection `mem0`).
- `recall.Searcher` lazily loads `fastembed.TextEmbedding(model_name=<embed_model>)` and `fastembed.SparseTextEmbedding("Qdrant/bm25")`.
- `search` performs dense vector search and BM25 sparse search through Qdrant REST `/collections/<collection>/points/search`, then combines with `score_and_rank`; `search_similar` uses raw dense cosine for reinforcement/dedupe.
- Default recall uses local/loopback endpoints even when capture uses a remote extraction LLM. This is not enforced for `stack_topology` or an inherited stack template: `recall.Searcher` uses whatever host/port the resolved topology contains, and `build_mem0_config` does not inspect inherited embedder/vector-store URLs.

## 8. External dependencies

### 8.1 Runtime and libraries

[`adapter/requirements.txt`](../adapter/requirements.txt) records that the adapter itself is **Python 3.11 standard library only** and relies on the existing local Mem0 runtime virtual environment for the heavy runtime stack; it lists only `pytest` for the repository's test environment. The repository comment identifies a reference stack venv with `mem0ai 2.2.1`, `qdrant-client 1.20.0`, `fastembed 0.9.1`, `openai 3.63.0`, and `mcp 1.26.0`; treat these as the observed/reference environment, not a pinned requirement of this repository.

| Dependency | Used by | Requiredness and notes |
|---|---|---|
| Python 3.11+ standard library | All adapter modules and vendored core | Standard-library modules include `sqlite3`, `urllib`, `subprocess`, `threading`, `http.server`, `argparse`, `json`, etc. Adapter modules keep optional integrations lazy. |
| SQLite | Evidence, provenance, ledger, archive index, MCP/stack state | Local filesystem databases; WAL mode where implemented; SQLite is part of Python. |
| Mem0 Python package (`mem0ai`) and local factory | `llm_provider.memory`, `local_swap.memory`, capture, MCP, Dream inserts | Required to create/update/delete extraction memories and to build remote-provider `Memory` objects; optional until used; missing package maps to `llm-provider-missing` with install remediation. |
| Qdrant server | Memory vector storage, hybrid recall, Dream scans/commits, GC, migration | Required for memory reads/writes; absent/error paths degrade recall to empty and worker extraction to retryable error. Default local endpoint 6333; configurable. |
| fastembed | `recall.Searcher` dense and sparse encoders; local stack embeddings | Required for cold recall and bridge warm-up; lazily imported; search failures degrade to `[]`; stack embedder also uses configured models. |
| OpenAI / Anthropic / boto3 client libraries | Remote extraction provider; Dream local HTTP does not need the SDK for OpenAI/Anthropic but uses boto3 for Bedrock | Optional; selected provider determines which library is needed. `MISSING_DEPS` provides provider-specific install hints. |
| Local Mem0 stack (`mem0_install`, `mem0_factory`, stack config) | Default extraction path, stack embedder, Qdrant configuration | The default source of the Mem0 `Memory` factory and non-LLM config; `mem0_factory` is configurable for installations with a different bootstrap module. |
| Configured extraction LLM endpoint | Capture and MCP non-verbatim `memory_add`; optional Dream tiers | Usually a local loopback endpoint from stack config; remote endpoints require explicit egress opt-in. Bedrock uses AWS credentials. |
| Host coding agents | Hook events, MCP server registration, transcripts, session IDs | VS Code Copilot, Copilot CLI, Claude Code, Codex; each has its own hook/config/profile shape. |
| Git executable | `memory_core.resolve_repo` / `local_swap._local_git` | Optional best-effort repo identity, branch, SHA; failures degrade to local/unknown identity; Windows `_local_git` avoids console windows. |
| OS scheduler tools | Dream schedule and optional bridge task | `schtasks` (Windows), `systemctl`/`crontab` (Linux), `launchctl` (macOS); install/status/uninstall return structured errors when unavailable. |
| Windows `pythonw.exe` | Hook command rendering when available and Dream Windows task | Used to avoid console windows; `platforms.hook_python` only selects it when a real sibling interpreter exists (and unwraps uv launcher trampolines when possible). |

### 8.2 External service boundaries

- **Qdrant**: network calls are local REST by default (`127.0.0.1:6333`); adapter-side calls use `qdrant_rest.QdrantRest`; Mem0 `Memory`/local stack use their own Qdrant client. No Qdrant credential configuration is implemented in the adapter itself.
- **LLM provider**: OpenAI-compatible HTTP, Anthropic Messages HTTP, or AWS Bedrock through boto3. Non-loopback `base_url` and Bedrock require `allow_cloud_egress=true`, and cloud URL literals are neutralized in vendored code and guarded by no-cloud tests/audits; however, direct OpenAI/Anthropic with an empty `base_url` is not rejected by `_validate_llm` (see the egress caveat above). `allow_cloud_egress=true` also does not require HTTPS.
- **Host filesystem/transcript roots**: `transcript.resolve` reads host-managed transcript files under Copilot session-state/workspaceStorage, configured search roots, Claude projects, or Codex sessions; observer/subagent paths are excluded.
- **OS task scheduler**: only written by explicit install/schedule commands; no hidden daemon registration.
- **MCP clients**: host processes communicate over stdio JSON-RPC; no network listener is opened by `conversation_mcp.py`.
- **Warm bridge**: local loopback HTTP only (`127.0.0.1`) and read-only by design.

## 9. Harness and identity model

[`harnesses.py`](../adapter/mem0_adapter/harnesses.py) is the single profile source; `dispatcher.main` resolves `--harness` or environment markers (`CLAUDE_PROJECT_DIR`/`CLAUDE_PLUGIN_ROOT`, `CODEX_HOME`/`CODEX_SANDBOX`, `COPILOT_CLI`/`COPILOT_AGENT`) and never changes `user_id`.

| Harness | Host | Source agent | Parser / transcript format | Default data dir | Resume command |
|---|---|---|---|---|---|
| `vscode` | `vscode` | `vscode-copilot` | `copilot-events` | `vscode-copilot-plugin` | `copilot --resume <session_id>` |
| `copilot-cli` | `copilot-cli` | `copilot-cli` | `copilot-events` | `vscode-copilot-plugin` | `copilot --resume <session_id>` |
| `claude-code` | `claude-code` | `claude-code` | `claude-code-jsonl` | `claude-code-plugin` | `claude --resume <session_id>` |
| `codex` | `codex` | `codex` | `normalized-v1` (parser `codex-jsonl`) | `codex-plugin` | `codex resume <session_id>` |

Identity rules:

- `cfg.user_id` is resolved from `user_id` config / environment (`MEM0_USER_ID`, `MEM0_CODE_USER_ID`, `PLUGIN_OPTION_USER_ID`, etc.) or defaults to the lower-cased OS user. It is never accepted as an MCP tool argument.
- `machine_id` is generated from the local hostname plus a random suffix and stored in `provenance.db.machines`, unless configured/overridden. Session provenance is keyed by `(machine_id, session_id)`, so a backfilled/imported session does not collide with a local session ID.
- Search scope defaults to `global` (`user_id` only); `repo` adds `project_id`; `dir` adds a `dirs` contains filter; `mine` is a deprecated alias of `global`. Unknown/absent repo workspace degrades to `global` instead of returning nothing.
- `reopen.status_for` only offers a resume command or archive path when the registry session and archive/command evidence actually support it; manual sessions, Dream artifacts, tombstoned/duplicate memories, and unknown hosts get explicit non-actionable statuses/instructions.
- Sibling harness data directories under the same parent are discovered by `federation` when they contain `provenance.db` or `archive-index.db`; MCP/read paths can see them, writes stay primary.

## 10. Reliability, concurrency, and failure containment

- **Hook containment**: `dispatcher.run` catches all exceptions, logs to `plugin-errors.log`, and `main` returns 0 for unknown/error hook actions. Empty/invalid stdin is logged as a failure and produces no stdout. A hook failure must never break the coding-agent host.
- **Handoff idempotence**: `handoff.enqueue` names a file by a digest of `(cwd, session_id, reason)` and uses exclusive create; a replay while `.json` or a fresh `.running` exists is a no-op. `reconcile` reaps stale `prepared` flush packets and releases their events; `prepare_flush` caps attempts at `MAX_FLUSH_ATTEMPTS=5` and gives up with event release.
- **Cursor safety**: archive cursor (`archive/meta.json`) and extraction cursor (`provenance.sessions.cursor`) are separate. The archive cursor prevents double-appending bytes; the extraction cursor advances only after successful extraction, so retries are safe. Transcript truncation/rotation resets from byte 0 when the parser detects it.
- **SQLite resilience**: evidence/provenance/ledger use WAL and busy timeouts; corrupt `evidence.sqlite3` is quarantined and recreated; config and status paths degrade with warnings rather than crashing hooks; migrations add missing columns with `ALTER TABLE`.
- **Locks**: `locks.FileLock` combines an in-process `RLock` with Windows `msvcrt` or POSIX `fcntl` exclusive locks. `dream.lock` is non-blocking (`timeout=0`); `qdrant-write.lock` guards payload patches, MCP updates/deletes, commit batches, GC, and alias swaps; `alias-insert.lock` serializes capture inserts with alias barrier handling.
- **LLM and Qdrant degradation**: missing providers/packages map to `llm-provider-missing`; capture returns retryable worker errors without advancing the extraction cursor; recall catches search errors and returns empty/failed results; MCP tool failures return structured error results; bridge failures fall back to cold recall when `bridge_fallback` is true.
- **Dream containment**: plan mode never writes memory state; apply validation rejects unsafe proposals; commit takes a Qdrant snapshot and ledger backup, journals before/after images, uses CAS, applies bounded batches under lock, reads back writes, and can recover or roll back. `runctl` catches exceptions and records `FAILED` with sanitized diagnostics; no automatic whole-run retry exists.
- **Archive/index containment**: `archive_sync` never raises; FTS indexing is best-effort above the configured size cap; archive failures are logged and extraction continues where possible.
- **Data-loss guards**: `memory_delete` deletes Qdrant first, tombstones only after Qdrant confirmation, and reports cascade-incomplete states; `dedupe` merge tombstones the loser after delete; `Dream` archives rather than hard-deletes except operator-gated GC; migration requires approval and backup/journal.
- **Observation/diagnostic safety**: hook logs, MCP audit, Dream logs, and status reports redact secrets and bound lengths; `doctor` scrubs the worker-log tail it displays, while `flush-worker.log`, `plugin-errors.log`, and `logs/bridge.log` themselves are not guaranteed redacted. `status`/`doctor` never raise and never expose provider keys; `status` reports key source labels (`config`/`env`/`invalid-name`/`unset`) and `doctor.auth` is an auth-scheme/key-presence label, not a key source.

## 11. Security and trust boundaries

- **Untrusted host input**: hook payloads, prompts, transcripts, and memory text are untrusted data. `dispatcher.log_payload` redacts the serialized payload before bounding/truncating; normalizer bounds tool arguments/results; capture strips injected recall spans and memory-tool results; Dream wraps records in `<untrusted_memory_records>` with an inert-data rule.
- **Local-only egress boundary**: vendored cloud URL literals are neutralized; `local_swap` replaces core cloud API calls with local implementations; `platforms.disable_mem0_telemetry()` and `MEM0_TELEMETRY=false` disable telemetry across entry points; `sync_core --audit` and no-cloud tests guard egress. Validated non-loopback `base_url` values and Bedrock require explicit `allow_cloud_egress=true`; direct `llm.provider=openai`/`anthropic` with empty `base_url`, inherited stack/Qdrant endpoints, plain HTTP remote URLs, and raw `MEM0_API_URL` remain verified caveats, so this is not a complete network boundary.
- **MCP boundary**: no tool accepts `user_id`; identity comes from server config and client metadata/cwd hints; tool argument schemas use `additionalProperties: false`; validation returns tool errors (`isError: true`) instead of Python tracebacks; conversation tools accept search filters but not archive paths; missing provenance returns a stop instruction rather than probing host storage.
- **Secret boundary**: secret redaction runs on hook logs, MCP audit, Dream logs/errors, provider prompts, and provider diagnostics; raw archives, evidence tool payloads, `plugin-errors.log`, `flush-worker.log`, and `logs/bridge.log` are not guaranteed redacted. API keys are not echoed; `llm.api_key_env` must name an environment variable; `llm_provider.resolve_key` never logs the resolved key; MCP audit summaries redact and bound arguments/results.
- **Write boundary**: Qdrant writes take `qdrant_write_lock` or are coordinated through the local capture/Memory path; MCP `memory_update`/`memory_delete` reject Dream artifacts for update, tombstone after delete, cascade-archive derived artifacts, and rewrite orientation citations; Dream uses CAS tokens and journals; GC requires `dream.allow_hard_delete=true`; migration requires explicit approval/apply flags and backups.
- **Path and identity boundary**: `config.data_dir`/`shared_dir` and transcript search roots come from config/env, not model tool input; MCP server `--data-dir` pins the data directory; `local_swap._local_api_key` ignores stray cloud keys and uses a local sentinel; Python subprocesses for git/windowless helpers use `platforms.no_window_kwargs()`.
- **Trust in local stack**: the local Mem0 factory and its config are trusted local code/config. `stack_config` catches every stack-loader exception (including `BaseException`) so a broken stack cannot block a direct provider or hook; the user is responsible for filesystem permissions of data directories, logs, and MCP audit output.

## 12. Design decisions and constraints

| Decision | Implementation consequence |
|---|---|
| Keep vendored core distinct from adapter additions | Upstream files live in `adapter/core/`; all companion behavior belongs in `adapter/mem0_adapter/`; `scripts/sync_core.py` owns copies, patches, manifest, and drift checks. |
| Local-first, no-cloud default | Default extraction path is the local stack; validated non-loopback `base_url` values and Bedrock require egress opt-in; telemetry is disabled; no cloud API key is accepted for the local path. Direct provider with empty `base_url` and inherited stack/Qdrant endpoints remain documented caveats (see findings below). |
| Provenance registry is the source of truth | Memory payload metadata is supplemental; registry rows govern session identity, titles, tags, tombstone reason, capture spans, and reopen status. |
| Archive is the transcript source of truth | `conversation_search`/`conversation_open` and viewer render from archived bytes, not live host storage; missing archive yields explicit status and never fabricates a path. |
| Separate cursors for archive and extraction | Archive cursor (`meta.json`) protects byte copying; provenance cursor protects retryable extraction; both must advance independently. |
| One memory write surface | Installer can remove or allowlist the legacy `mem0-local` MCP surface so `mem0-companion` owns provenance-aware memory tools; `-SingleSurface` defaults to `remove`. |
| Filesystem/IPC instead of distributed queue | Handoff JSON files, SQLite WAL, and file locks are simple, auditable, and resilient on one machine; cross-machine concurrency is out of scope. |
| Deterministic guards around optional LLM | Hooks, archive search, and deterministic dedupe/recall work without an extraction LLM; Dream validates LLM output deterministically and enforces budgets/blast-radius caps. |
| Reversible maintenance | Capture dedupe marks or tombstones; Dream archives rather than physically deleting; every apply commit has snapshot, backup, journal, CAS, and rollback metadata. |

## Implementation findings and constraints

The following were verified in the current source tree and should be treated as current limitations or maintenance notes:

1. **Validated/persisted keys without an active consumer:** `copilot_memory`, `dedupe_similarity_threshold`, `llm.concurrency`, `backfill.batch_size`, `backfill.llm_concurrency`, and `eval.question_files` appear in defaults/validation/tests but no runtime behavior outside `config.py` consumes them in this tree. `dream.max_cluster_size` is consumed by deterministic cluster splitting, and `dream.max_cluster_prompt_tokens` bounds estimated cluster prompt size.
2. **Archive retention helpers are not automatically scheduled:** `ArchiveStore.finalize()` and `ArchiveStore.gc()` exist, but no runtime caller was found outside tests. `archive.retention_days` therefore has no automatic effect unless code calls `gc()`.
3. **Shadow-alias commit mode is programmatic:** `dream.commit_mode="shadow_alias"` is validated and `committer.commit_operations`/`shadow_alias_swap` support parts of it, but they require an explicit Qdrant client and an active-alias topology. The standard CLI `dream run` path does not supply a Qdrant client, so CLI apply under shadow-alias mode raises rather than silently switching collections. The supported CLI default is `staged_journal`.
4. **Windows-specific defaults in a cross-platform package:** the installer probes fixed loopback URLs (`127.0.0.1:6333`, `127.0.0.1:3030`) and defaults to Windows paths; tests and docs must be read with that context. `mcp_log_dir` defaults to `C:\temp\logs\mem0`, which should be overridden on non-Windows systems.
5. **Some operator validations remain unperformed by automated tests:** real-host acceptance checklists, real Bedrock/Anthropic/OpenAI wire behavior, scheduled task installation, cloned-store Dream calibration, and operator-corpus Dream apply/rollback runs require an operator-controlled environment. See [`tests/acceptance/`](../tests/acceptance/) and the implementation log in `docs/design-and-specs/2016-12-24/dreaming-implementation-log.md`.
6. **Documentation drift in historical material:** older design notes may state that Claude Code/Codex reopen commands are unverified; current `scoping.VERIFIED_RESUME_HOSTS` includes both hosts, while reopen still requires a registry session row and an archive or command that is actually available.
7. **Legacy analyzer and wiki helpers:** `dream/analyzer.py` verdict helpers are imported by unit tests only; `runtime.py` performs its own deterministic logic. Legacy `wiki.write_pages`/`publish_pages`/`compile_pages`/`rename_page` remain for direct callers/tests and are separate from the Stage 7C journaled `page_operations` path.
8. **Live bridge and MCP are process-local state:** the bridge caches one `Searcher` per configured topology and the MCP server opens `ConversationContext`/federation per process; configuration or topology changes require process restart for a new client/searcher. The adapter includes no cross-process cache invalidation beyond file mtime/lock checks.
9. **Direct-provider egress validation gap and inherited-endpoint trust:** `_validate_llm` rejects non-loopback `base_url` values and Bedrock without `allow_cloud_egress=true` and does not require HTTPS, but it does not reject direct `llm.provider=openai`/`anthropic` with an empty `base_url`; inherited `llm.base_config` embedder/vector-store endpoints and `stack_topology` host/port are trusted and not loopback-gated. `MEM0_API_URL` is still read by low-level vendored helpers. This is not an enforced local-only network boundary; see [SECURITY.md](SECURITY.md) and [IMPLEMENTATION_STATUS.md](IMPLEMENTATION_STATUS.md).
10. **Redaction is surface-specific:** raw archive bytes, evidence tool payloads, `plugin-errors.log`, `flush-worker.log`, and `logs/bridge.log` are not guaranteed redacted; hook logs, MCP audit, Dream logs, status output, and pre-egress prompts have specific redaction/bounding behavior. Do not infer uniform scrubbing from the presence of `memory_core.redact`.
11. **Diagnostics fields and log paths:** `status._llm_key_source` reports `config`/`env`/`invalid-name`/`unset` without keyring lookup; `doctor.auth` reports an auth scheme/key-presence label, not a key source; `status.FILE_SPECS` checks `logs/plugin-errors.log` while writers append to `<data_dir>/plugin-errors.log`.
12. **Most implementation paths are source-verified only:** live Qdrant/LLM, real host hooks/MCP, OS scheduler installation, migration, patch scripts, and full evaluation corpus behavior were not exercised for this documentation pass; see [IMPLEMENTATION_STATUS.md](IMPLEMENTATION_STATUS.md).

## Related documents

- [DATA_FLOW.md](DATA_FLOW.md) — scenario-level traces from entry point to storage/output.
- [MEMORY_LIFECYCLE.md](MEMORY_LIFECYCLE.md) — memory states, dedupe, reinforcement, archive, Dream effects, and retention.
- [DATABASE_SCHEMA.md](DATABASE_SCHEMA.md) — full SQLite tables, FTS schema, Qdrant payload fields, and file layouts.
- [DREAM_MECHANISM.md](DREAM_MECHANISM.md) — Dream triggers, stages, prompts, validation, commit, rollback, GC, and limits.
- [SECURITY.md](SECURITY.md) — controls, trust boundaries, and limitations.
- [CONFIGURATION_REFERENCE.md](CONFIGURATION_REFERENCE.md) — every configuration setting and validation rule.
- [API_REFERENCE.md](API_REFERENCE.md) — MCP tool and CLI contracts.
- [TECHNICAL_GUIDE.md](TECHNICAL_GUIDE.md) — installation, operations, diagnostics, backup, and upgrades.
- [DEVELOPER_GUIDE.md](DEVELOPER_GUIDE.md) — repository development, vendoring, and extension guidance.
- [TESTING_GUIDE.md](TESTING_GUIDE.md) — test layout, commands, and validation gates.
- [IMPLEMENTATION_STATUS.md](IMPLEMENTATION_STATUS.md) — source-verified feature matrix, status classification, discrepancy report, and live-verification gaps.
