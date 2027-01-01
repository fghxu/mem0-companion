# Developer Guide

Audience: software developers who maintain or extend `mem0-companion`. This is the contributor manual for the repository: environment setup, source layout, module and interface contracts, important implementation types, LLM/prompt handling, SQLite and Qdrant access patterns, background execution, error/logging conventions, testing, and concrete change recipes.

This guide describes the **current implementation** in `adapter/`, `scripts/`, and `tests/`. It does not assume that a design document was implemented as written. Where a feature is partial, legacy-only, or has no runtime consumer, that is called out explicitly. For deeper subsystem explanations see [ARCHITECTURE.md](ARCHITECTURE.md), [DATA_FLOW.md](DATA_FLOW.md), [DREAM_MECHANISM.md](DREAM_MECHANISM.md), [DATABASE_SCHEMA.md](DATABASE_SCHEMA.md), and [TESTING_GUIDE.md](TESTING_GUIDE.md).

## Table of contents

- [1. Development environment setup](#1-development-environment-setup)
- [2. Source-code organization](#2-source-code-organization)
- [3. Module responsibilities](#3-module-responsibilities)
- [4. Internal interfaces and dependencies](#4-internal-interfaces-and-dependencies)
- [5. Important classes and functions](#5-important-classes-and-functions)
- [6. Data models and schemas](#6-data-models-and-schemas)
- [7. LLM integration and prompt management](#7-llm-integration-and-prompt-management)
- [8. Database abstraction and access patterns](#8-database-abstraction-and-access-patterns)
- [9. Background jobs and asynchronous processing](#9-background-jobs-and-asynchronous-processing)
- [10. Error handling and logging conventions](#10-error-handling-and-logging-conventions)
- [11. Testing framework and test organization](#11-testing-framework-and-test-organization)
- [12. How to add a new module](#12-how-to-add-a-new-module)
- [13. How to add a new memory-processing capability](#13-how-to-add-a-new-memory-processing-capability)
- [14. How to modify Dream functionality](#14-how-to-modify-dream-functionality)
- [15. How to add a new integration](#15-how-to-add-a-new-integration)
- [16. Common feature requests: where to change](#16-common-feature-requests-where-to-change)
- [17. Coding conventions and contribution guidelines](#17-coding-conventions-and-contribution-guidelines)
- [18. Implementation notes and known gaps](#18-implementation-notes-and-known-gaps)
- [19. Related documents](#19-related-documents)

## 1. Development environment setup

### 1.1 Verified runtime facts

The following facts were verified in the checked-out repository and its configured local environment:

| Item | Verified value or behavior |
|---|---|
| Repository root | `C:\git\mem0-companion` (Windows; PowerShell primary shell) |
| Repository test interpreter | `.venv\Scripts\python.exe`, Python `3.11.15`, pytest `9.2.0` |
| Adapter runtime dependencies | `adapter/requirements.txt` has only a `pytest` test dependency; the adapter itself is Python 3.11 standard library only |
| Stack interpreter and packages | Default stack install `C:\git\ad-hoc\mem0-install` with its own `.venv`; the requirements comment records `mem0ai 2.2.1`, `qdrant-client 1.20.0`, `fastembed 0.9.1`, `openai 3.63.0`, `mcp 1.26.0` |
| Upstream checkout for vendoring | `C:\git\github\mem0-oss`, source subdirectory `integrations\agent-plugin-core\python`; treated as read-only |
| Vendored output | `adapter\core\` with six upstream files plus generated `_harness_id.py` and `.sync-manifest.json` |
| Package install model | There is no root `pyproject.toml`, `setup.py`, or installed editable package; tests and direct entry points add `adapter\` and `adapter\core\` to `sys.path` |
| Default data root | `%USERPROFILE%\.mem0\vscode-copilot-plugin` (overridable by `MEM0_CODE_DATA_DIR` / config) |

`adapter\core\` is **generated**, not hand-edited. `scripts\sync_core.py` copies upstream files, neutralizes cloud URL literals, appends local-swap and telemetry patches, writes the harness id file, and records hashes in `adapter\core\.sync-manifest.json`.

### 1.2 First-time setup

1. Use a Windows machine with PowerShell for the primary installer workflow (`scripts\install.ps1`, `scripts\uninstall.ps1`, `pythonw.exe` behavior, Windows paths). Most Python modules are written portably, but the installer driver and some defaults assume Windows.
2. Install Python 3.11. The repository's documented setup uses `uv` to create a dedicated test virtualenv and install only `pytest`:

   ```powershell
   cd C:\git\mem0-companion
   uv venv .venv --python 3.11
   uv pip install --python .venv\Scripts\python.exe pytest
   ```

   The stack virtualenv (`C:\git\ad-hoc\mem0-install\.venv`) is the runtime environment for Mem0, Qdrant client libraries, embeddings, and LLM SDKs; it does not contain repository test tooling. Keep the repository `.venv` for tests and tooling.

3. Verify the test interpreter and a focused test module:

   ```powershell
   & ".\.venv\Scripts\python.exe" --version
   & ".\.venv\Scripts\python.exe" -m pytest --version
   & ".\.venv\Scripts\python.exe" -m pytest tests\unit\test_config.py -q
   ```

   No editable install is required. Root `conftest.py` inserts `adapter\` into `sys.path`; test and module bootstrap code also adds `adapter\core\` because the vendored modules use flat imports (`import memory_core`, `import hook_runner`).

4. Optional for live integration/evaluation work: have the local Qdrant service reachable on `127.0.0.1:6333` and the local LLM endpoint on `127.0.0.1:3030` (the installer and live tests probe these loopback ports). Unit tests do not require either service; integration tests use skip gates and scratch scopes/identities.

5. Optional for vendoring work: keep a read-only clone of the upstream fork at `C:\git\github\mem0-oss` (or pass another path to `scripts\sync_core.py --upstream`). Never modify the upstream checkout from this repository.

6. Keep tests and manual probes off production data. Set a scratch `MEM0_CODE_DATA_DIR`, clear `MEM0_*` overrides when needed, and use the test isolation fixtures. The smoke suite also verifies that live `%USERPROFILE%\.mem0` and `.copilot` trees were not touched.

### 1.3 Development commands

Run the smallest meaningful slice while iterating, then widen:

```powershell
# One module or one test
& ".\.venv\Scripts\python.exe" -m pytest tests\unit\test_config.py -q
& ".\.venv\Scripts\python.exe" -m pytest tests\unit\test_conversation_mcp.py::test_tools_list_and_initialize -q

# Unit suite
& ".\.venv\Scripts\python.exe" -m pytest tests\unit -q --tb=short

# In-process / subprocess smoke suite
& ".\.venv\Scripts\python.exe" -m pytest tests\smoke -q

# Integration tests (Qdrant/LLM-dependent cases skip when the stack is unavailable)
& ".\.venv\Scripts\python.exe" -m pytest tests\integration -q

# Fault/perf/eval groups
& ".\.venv\Scripts\python.exe" -m pytest tests\fault tests\perf tests\eval -q
```

Vendoring and no-cloud checks:

```powershell
# Verify adapter\core matches the patch pipeline output (drift check)
& ".\.venv\Scripts\python.exe" scripts\sync_core.py --check

# Static no-cloud audit over every adapter\*.py string token
& ".\.venv\Scripts\python.exe" scripts\sync_core.py --audit

# Rebuild adapter\core from the read-only upstream clone (only when intentionally updating the vendor)
& ".\.venv\Scripts\python.exe" scripts\sync_core.py --upstream "C:\git\github\mem0-oss"
```

Conformance gate runner:

```powershell
& ".\.venv\Scripts\python.exe" scripts\run_conformance.py --group smoke --data-dir "$env:TEMP\mem0-conformance"
```

`scripts\run_conformance.py` accepts `--group install|smoke|net|dedupe|fault|perf|mini|eval` and writes a JSON report to `<data_dir>\reports\<timestamp>-<group>.json`. See [TESTING_GUIDE.md](TESTING_GUIDE.md) for gate details and known environment issues.

Manual hook smoke test (dispatcher invoked as the harness would invoke it):

```powershell
$env:PYTHONPATH = "$PWD\adapter;$PWD\adapter\core"
$env:MEM0_CODE_DATA_DIR = "$env:TEMP\mem0-dev-smoke"
$env:MEM0_USER_ID = "dev-smoke"
'{"session_id":"dev-smoke","cwd":"' + $PWD.Path + '"}' |
  & ".\.venv\Scripts\python.exe" "adapter\mem0_adapter\dispatcher.py" session-start --harness vscode
```

Hooks exit `0` even when contained failures occur. Inspect `<data_dir>\logs\hooks.jsonl`, `<data_dir>\plugin-errors.log`, `<data_dir>\flush-worker.log`, and run `python -m mem0_adapter status` for the outcome.

### 1.4 Environment variables used during development

Configuration precedence is **built-in defaults → `config.json` → environment**. The full key surface and rules are in [CONFIGURATION_REFERENCE.md](CONFIGURATION_REFERENCE.md). The variables most often used by developers are:

| Variable | Purpose |
|---|---|
| `MEM0_CODE_DATA_DIR` | Moves the config file lookup and all runtime data under one isolated directory. |
| `MEM0_USER_ID` | Overrides the configured user identity. Identity is server-side and lower-cased; MCP tools never accept a `user_id` argument. |
| `MEM0_CODE_<KEY>` / `PLUGIN_OPTION_<KEY>` | Per-key environment overrides for **top-level** `DEFAULTS` keys, parsed with the key's type template; unknown knobs warn and are ignored. |
| `MEM0_TELEMETRY` | Forced to `false` by `platforms.disable_mem0_telemetry()` and package import; do not re-enable. |
| `MEM0_CODE_AUTO_FLUSH` | Kill switch for stop-path auto-flush scheduling; unset means enabled. |
| `MEM0_CODE_IDLE_FLUSH_SECONDS` | Idle flush delay; default `300`; `0` disables the idle path. |
| `MEM0_CODE_STALE_FLUSH_SECONDS` | Stale `prepared` flush reaper threshold; default `600`. |
| `MEM0_CODE_STACK_PROBE` | Opt-in idle-path TCP probe for a stack provider (`1/true/yes/on`). |
| `MEM0_CODE_MCP_LOG_DIR` | Overrides the MCP audit log directory; related switches include `MEM0_CODE_MCP_LOG_ENABLED`, `MEM0_CODE_MCP_LOG_MAX_CHARS`, `MEM0_CODE_MCP_LOG_INCLUDE_ARGS`, and `MEM0_CODE_MCP_LOG_RETENTION_DAYS`. |
| `PYTHONPATH` | Used for direct launches from the stack interpreter or scripts that do not bootstrap `adapter\` and `adapter\core\` themselves. |
| `RUN_SMOKE_KEEP` | Test-only: keeps temp smoke directories and prints their paths. |

## 2. Source-code organization

```text
mem0-companion/
├─ adapter/
│  ├─ hooks/
│  │  └─ hooks.json.template          # template for installed hook configuration
│  ├─ core/                           # GENERATED vendored agent-plugin-core; do not hand-edit
│  │  ├─ memory_core.py               # evidence store, repo resolution, local-swap applied at bottom
│  │  ├─ hook_runner.py               # stop recording, handoff launch/recovery, flush worker spawn
│  │  ├─ flush_worker.py              # detached worker entry point
│  │  ├─ mcp_server.py                # legacy stack-side MCP surface
│  │  ├─ memory_cli.py                # upstream memory CLI entry point
│  │  ├─ telemetry.py                 # telemetry disabled block appended by sync_core.py
│  │  ├─ _harness_id.py               # generated harness identity constants
│  │  └─ .sync-manifest.json          # upstream commit + file hashes + patch names
│  └─ mem0_adapter/
│     ├─ __init__.py                  # package version, CAPTURE_VERSION, telemetry env guard
│     ├─ __main__.py                  # `python -m mem0_adapter <verb>` dispatcher
│     ├─ dispatcher.py                # hook action router and stdout contract
│     ├─ payload.py                   # camelCase → snake_case canonicalization
│     ├─ config.py                    # DEFAULTS, merge/precedence, validation, Config
│     ├─ platforms.py                 # paths, telemetry guard, logging, hook interpreter, no-window flags
│     ├─ harnesses.py                 # harness profiles (vscode, copilot-cli, claude-code, codex)
│     ├─ handoff.py                   # durable handoff files and stale reaper
│     ├─ autoschedule.py              # provider-aware periodic/idle flush scheduling
│     ├─ capture.py                   # incremental extraction pipeline and metadata builder
│     ├─ transcript.py                # transcript location and incremental JSONL reader
│     ├─ parsers/                     # copilot_events, claude_code, codex, local_chatsessions
│     ├─ normalizer.py                # parser records → mem0 messages, bounds, chunking
│     ├─ archive.py                   # filesystem transcript archive store
│     ├─ archive_sync.py              # zero-latency archive + FTS sync after stop/session-end
│     ├─ archive_index.py             # FTS5 `archive-index.db`
│     ├─ provenance.py                # SQLite `provenance.db` registry
│     ├─ ledger.py                    # shared SQLite `memory-ledger.db` lifecycle/Dream store
│     ├─ federation.py                # read across sibling `*-plugin` data dirs
│     ├─ recall.py                    # cold hybrid recall/search ranking and formatting
│     ├─ local_swap.py                # local rebinding of vendored core functions + stack factory seam
│     ├─ bridge.py                    # optional loopback warm recall HTTP daemon
│     ├─ trigger.py                   # on-demand/auto recall decision helpers
│     ├─ dedupe.py                    # capture post-pass duplicate bands
│     ├─ reinforce.py                 # capture-time reinforcement and recall-observed refresh
│     ├─ tags.py, categories.py, entities.py
│     ├─ scoping.py                   # canonical identity and Qdrant filter shapes
│     ├─ reopen.py, viewer.py         # reopen contract and guaranteed Markdown rendering
│     ├─ session_context.py           # active-session resolution for MCP writes
│     ├─ conversation_mcp.py          # stdio JSON-RPC MCP server (`mem0-companion`)
│     ├─ mcp_audit.py                 # shared MCP invocation audit log (stdlib-only)
│     ├─ llm_provider.py              # LLM provider/dialect/key/egress/redaction/doctor
│     ├─ stack_config.py              # provider template resolution from stack config
│     ├─ payload_ops.py               # CAS-checked Qdrant payload patches
│     ├─ qdrant_rest.py               # stdlib Qdrant REST client
│     ├─ locks.py                     # cross-process file locks
│     ├─ orientation.py               # orientation index loading/rendering/delete propagation
│     ├─ status.py                    # read-only operator diagnostics
│     ├─ install.py                   # installer/uninstaller primitives and renderers
│     ├─ backfill.py, eval.py, migrate.py
│     └─ dream/                       # Dream subsystem (see next table)
├─ scripts/
│  ├─ install.ps1                     # Windows installer driver (PowerShell 5.1/pwsh 7)
│  ├─ uninstall.ps1                   # Windows uninstaller driver
│  ├─ sync_core.py                    # vendor + patch + audit + drift check
│  ├─ run_conformance.py              # gate runner writing JSON reports
│  ├─ patch_copilot_gateway.py        # optional patcher for Copilot API Gateway extension bundle
│  └─ patch_stack_mcp.py              # optional patcher adding mcp_audit decorators to stack MCP
├─ tests/
│  ├─ unit/                           # pure logic, ~84 modules, shared fakes in conftest.py
│  ├─ integration/                    # live-stack/HTTP/subprocess integration modules
│  ├─ smoke/                          # isolated end-to-end hook/worker tests
│  ├─ fault/, perf/, eval/            # fault drills, budgets, evaluation harness
│  ├─ fixtures/                       # transcripts, hook payloads, fake Anthropic server
│  └─ acceptance/                     # host checklists and TDD edge-case notes
├─ docs/
│  ├─ design-and-specs/               # historical specs, designs, patches, implementation logs
│  └─ *.md                            # generated documentation package
├─ conftest.py                        # adds adapter/ to sys.path for pytest
├─ pytest.ini                         # testpaths, addopts, markers
├─ README.md, CHANGELOG.md, PROGRESS.md
└─ .venv/                             # repository test/tooling virtualenv (not runtime stack)
```

`adapter/mem0_adapter/dream/` contains the Dream worker: `cli.py`, `runctl.py`, `runtime.py`, `collector.py`, `validator.py`, `committer.py`, `commit_core.py`, `rollback.py`, `gc.py`, `scheduler.py`, `quiescence.py`, `resources.py`, `llm.py`, `prompts.py`, `models.py`, `orientation` helpers (`orienter.py`), `encounters.py`, `consolidator.py`, `reflector.py`, `transcripts.py`, `wiki.py`, and `analyzer.py` (legacy, test-only — see section 18).

Generated or externally owned files:

- **Do not edit** `adapter/core/*.py` manually. Change `scripts/sync_core.py` patch tables and regenerate instead.
- `adapter/core/_harness_id.py` and `.sync-manifest.json` are generated outputs of `sync_core.py`.
- `scripts/patch_copilot_gateway.py` and `scripts/patch_stack_mcp.py` modify external installs; they are separate from this repository's source tree and have their own backup/check/apply contracts.

## 3. Module responsibilities

### 3.1 Entry points, configuration, and platform

| Module | Responsibility | Key entry points |
|---|---|---|
| `adapter/mem0_adapter/__init__.py` | Defines package version and `CAPTURE_VERSION`; sets `MEM0_TELEMETRY=false` at import. | `__version__`, `CAPTURE_VERSION` |
| `adapter/mem0_adapter/__main__.py` | CLI verb dispatch for `python -m mem0_adapter <verb>`; disables telemetry before lazy-importing the verb module. | `_VERBS`, `main(argv)` |
| `config.py` | Loads `config.json`, merges defaults/file/env, coerces types, validates domains, resolves data dir/user id/machine id/python path, exposes `Config`. | `DEFAULTS`, `ENUMS`, `Config`, `load_config`, `load_config_safe`, `ConfigError` |
| `platforms.py` | Cross-platform paths, telemetry kill, safe stderr/stdout logging, UTC timestamps, hook interpreter selection (`python`/`pythonw`/trampoline handling), and Windows no-window subprocess kwargs. | `disable_mem0_telemetry`, `log_stderr`, `log_stdout`, `hook_python`, `no_window_kwargs` |
| `harnesses.py` | Single source of truth for harness profile metadata: host, source agent, recall dialect, data-dir name, resume format, transcript format/parser. | `HarnessProfile`, `PROFILES`, `get`, `detect` |
| `payload.py` | Canonicalizes hook payloads by adding snake_case aliases for known camelCase keys while preserving original keys. | `CAMEL_TO_SNAKE`, `canonicalize` |
| `session_context.py` | Infers the active chat session for long-lived MCP writes from env metadata, evidence-store rows, cwd, recency, and live transcript state; creates manual sessions when no active session exists. | `resolve_active_session`, `ensure_session`, `manual_session_id`, `manual_title` |
| `scoping.py` | Canonical user identity, scope resolution (`global`/`mine`/`repo`/`dir`), Qdrant filter construction, verified resume-command formatting. | `canonical_user_id`, `resolve_scope`, `build_search_filters`, `resume_command`, `command_verified` |

### 3.2 Hook dispatch, handoff, capture, and archive

| Module | Responsibility | Key entry points |
|---|---|---|
| `dispatcher.py` | Hook process entry point: parse stdin payload, canonicalize once, route action, log redacted payloads, record evidence via vendored core, archive on stop/end, schedule handoffs, emit recall JSON, contain all failures and exit 0. | `ACTIONS`, `run`, `main`, `read_payload`, `build_capture_context`, `log_payload`, `_handle_user_prompt` |
| `handoff.py` | Durable handoff-file queue between dispatcher and detached worker: stable `(cwd, session, reason)` digest, exclusive JSON creation, `.running` heartbeat handling, stale-prepared reconciliation. | `enqueue`, `reconcile`, `handoff_name` |
| `autoschedule.py` | Replaces legacy cloud-key-gated scheduling in the dispatcher with provider-validity readiness; chooses periodic vs delayed idle handoff; optional stack TCP probe on the idle path only. | `schedule_after_stop`, `extraction_ready`, `auto_flush_enabled`, `idle_flush_seconds`, `stack_up` |
| `capture.py` | Single extraction pipeline for live flush and backfill: resolve transcript/parser, parse new bytes, merge registry metadata, archive, normalize/redact, call `mem.add()` in serial chunks, link provenance, advance cursor, reinforce/dedupe, volume Dream trigger. | `capture_session`, `_capture_message_only`, `build_metadata`, `resolve_transcript`, `strip_identity_keys` |
| `transcript.py` | Locates a session transcript across recorded registry path, Copilot session-state, payload path, VS Code workspaceStorage, configured roots, Claude, and Codex stores; reads incrementally by byte offset while tolerating partial lines. | `resolve`, `read_events`, `TranscriptRef`, `TRANSCRIPT_KINDS` |
| `parsers/` | Transcript-format parsers returning `ParsedSession`/`Record` objects; registry in `parsers/__init__.py` maps parser ids and blocks backfill-only parsers from live capture. | `PARSERS`, `get_parser`, `resolve_parser`, `parse` per parser |
| `normalizer.py` | Converts parser records to mem0 `{"role", "content"}` messages, bounds tool/result/episode sizes, strips injected recall spans, renders tool activity, and chunks messages at turn boundaries. | `to_messages`, `chunk_messages` |
| `archive.py` | File-system transcript source of truth under `<data>\archive\<machine>\<session>\`: append live byte ranges, copy checkpoints, write message-only archives, finalize/compress, maintain metadata and hash. | `ArchiveStore` |
| `archive_sync.py` | Runs the synchronous stop/session-end archive and FTS index pass before LLM work; resolves parser, checks master switch and size limits, and returns a status dict. | `sync_archive_and_index` |
| `archive_index.py` | FTS5 BM25 index `<data>\archive-index.db` for conversation search; incrementally upserts/removes session rows; can rebuild from the registry when its schema is stale. | `ArchiveIndex`, `index_path`, `index_archive`, `rebuild`, `rebuild_into` |
| `provenance.py` | Authoritative SQLite provenance registry (`provenance.db`): machines, sessions, memories, duplicate marks, tombstones, sync log; cursor and provenance-range updates. | `Registry`, `open_registry` |
| `federation.py` | Read-only discovery and facade over sibling `*-plugin` data dirs so MCP reads see other harnesses while writes stay in the primary dir. | `discover_sibling_data_dirs`, `open_federated_registry`, `open_federated_archive_index` |

### 3.3 Recall, bridge, MCP, LLM, and provider configuration

| Module | Responsibility | Key entry points |
|---|---|---|
| `recall.py` | Cold recall path: loads topology, builds Qdrant filters, embeds dense + BM25 sparse query, hydrates points from REST, scores/ranks/dedupes, and formats bounded recall text. Never imports `mem0`. | `Searcher`, `load_topology`, `build_qdrant_filter`, `score_and_rank`, `rank`, `dedupe_same_session`, `format_recall` |
| `local_swap.py` | Local implementations rebound into vendored `memory_core`: sentinel API key, `flush_session`, `search_memories`, doctor/forget helpers, lazy stack `Memory` singleton, recall/ranking integration, capture-context propagation. | `apply`, `memory`, `searcher`, `resolve_factory`, `local_search_memories`, `local_flush_session` |
| `bridge.py` | Optional warm recall daemon on `127.0.0.1`: holds one `Searcher`, serves `GET /health` and `POST /search`, enforces single-instance lock and idle shutdown, supports bounded spawn/wait/fallback helpers. | `serve`, `main`, `BridgeServer`, `BridgeHandler`, `ensure_bridge`, `spawn_bridge`, `bridge_search`, `bridge_health` |
| `trigger.py` | Small decision layer over configured trigger phrases and prompt/topic heuristics for explicit recall and mid-session auto-recall. | `matches`, `should_search`, `should_auto_recall` |
| `llm_provider.py` | Resolves provider/dialect/base URL, API keys, egress/redaction, builds mem0 config with only the `llm` section replaced, caches `Memory` clients, maps provider failures to reason codes, and provides `doctor`. Heavy SDKs are imported lazily. | `select_provider`, `select_dialect`, `normalize_base_url`, `resolve_key`, `build_mem0_config`, `memory`, `redact_before_egress`, `map_error`, `doctor` |
| `stack_config.py` | Resolves the mem0 config template from `llm.base_config`: `auto` (factory `load_config()` → install `config.json` → `stack_topology`), `none` (topology only), or an explicit JSON path. | `resolve_base_config` |
| `conversation_mcp.py` | Stdio JSON-RPC MCP server (`mem0-companion`) exposing conversation archive and provenance-aware memory tools to the agent; pure request handling separated from the stdio loop. | `TOOL_DEFS`, `ConversationContext`, `handle_request`, `_dispatch`, `call_*`, `main` |
| `mcp_audit.py` | Stdlib-only daily JSONL invocation audit shared by `mem0-companion` and the stack-side MCP server; allowlisted/redacted argument summaries and counts, never raw payloads; failures swallowed. | `configure`, `record`, `audit_tool`, `status_summary`, `resolve_log_dir` |

### 3.4 Memory lifecycle, operations, and tooling

| Module | Responsibility | Key entry points |
|---|---|---|
| `ledger.py` | Shared user-scoped SQLite lifecycle/Dream ledger (`<shared_dir>\memory-ledger.db`, schema version 2): memory state, encounters, edges, Dream counters/runs/checkpoints/cache/cluster memos/artifacts/lineage/proposals/journal/topic pages. | `Ledger`, `open_ledger`, `unexamined_sessions`, `Aggregate` |
| `reinforce.py` | Capture-time reinforcement against similar existing memories and recall-observed refresh; writes encounter/state updates and may archive duplicates. | `run_pass`, `observe_recalls` |
| `dedupe.py` | Legacy capture post-pass over newly added memories with configurable bands: mark-only at lower similarity, merge + tombstone at higher bands. | `run_post_pass`, `threshold_for`, `scan_filters` |
| `tags.py` | Tag normalization, `#hashtag` extraction outside fenced code, merge/dedupe, preserving explicit tags. | `normalize_tag`, `extract_hashtags`, `merge_tags` |
| `categories.py` | Shared category constants used by MCP schema and Dream validation (`PRIMARY`, `USER_WRITABLE`, `SEARCHABLE`, `RESERVED`). | constants only |
| `entities.py` | Deterministic text-entity helpers used by reinforcement, dedupe, and Dream consolidation/validation. | `extract`, `numeric_literals`, `negations`, `error_tokens`, `conflicts`, `new_entities`, `user_evidence` |
| `payload_ops.py` | CAS-checked Qdrant payload reads/patches with token `{hash, updated_at, rev}`, write-lock acquisition, and status result rather than exceptions. | `token`, `get_points`, `patch_payload`, `PatchResult` |
| `qdrant_rest.py` | Minimal stdlib REST client for Qdrant collections/points/payloads/snapshots and payload-index creation; no third-party client dependency. | `QdrantRest`, `scroll_filtered_records`, `ensure_payload_indexes` |
| `locks.py` | Cross-process and per-thread exclusive file locks via `msvcrt`/`fcntl`; helpers for Qdrant writes, Dream runs, and alias inserts. | `FileLock`, `LockTimeout`, `qdrant_write_lock`, `dream_lock`, `alias_insert_lock` |
| `reopen.py` | Shared reopen status: only offers a resume command when a real registry session, verified host command, and existing archive are present; never fabricates paths. | `status_for` |
| `viewer.py` | Guaranteed Markdown rendering from archived transcripts, not the live file; supports host-specific rendering. | `render`, `render_claude_code`, `render_archive` |
| `orientation.py` | Reads/renders the orientation index, registers injected lines in the evidence store, propagates deletion of cited memories. | `load_index`, `build_block`, `register_lines`, `rewrite_without`, `set_post_compact_flag` |
| `status.py` | Read-only diagnostics report: files, hook counts, pending handoffs, registry/ledger/evidence/Dream summaries, redacted config, LLM key-source label (`config`/`env`/`invalid-name`/`unset`), legacy handoff quarantine. | `status_report`, `quarantine_legacy`, `FILE_SPECS` |
| `install.py` | Testable installer core behind `install.ps1`: hook render/write, harness targets, Claude/Codex config merge, MCP registration/resolution, config/state writing, surface apply/restore, uninstall, stack probing. | `render_hooks`, `render_claude_hooks`, `render_codex_hooks`, `register_mcp`, `apply_memory_surface`, `restore_memory_surface`, `uninstall`, `main` |
| `backfill.py` | Imports historical sources (`sessions`, `chatsessions`, `claude-code`, `codex`, bundles) into archive + registry + memory store chronologically with state tracking and `origin=backfill`. | `discover`, `backfill_session`, `run_backfill`, `main` |
| `eval.py` | Question-set evaluation harness over the recall path: Recall@1/@5, session-id accuracy, keyword hit rate, latency, report comparison. | `load_questions`, `run_eval`, `score_answer`, `live_search_fn`, `main` |
| `migrate.py` | Optional user-approved identity migration of Qdrant points: inventory classification, approval file, idle capture guard, backup/journal, rehearsal, apply, rollback. | `build_inventory`, `classify_point`, `apply_actions`, `rollback_operations`, `main` |
| `archive_sync.py`, `backfill.py`, `eval.py`, `migrate.py` CLI entry | All expose `main(argv)` and are callable directly or through `python -m mem0_adapter`. | `main` |

### 3.5 Dream package (`adapter/mem0_adapter/dream/`)

| Module | Responsibility |
|---|---|
| `cli.py` | Dream CLI (`plan`, `run`, `status`, `inspect`, `rollback`, `restore`, `gc`, `schedule`, `audit-instructions`), config resolution including `--data-dir`, JSON/plain output, exit codes. |
| `runctl.py` | Run lifecycle: lock guard, resource/quiescence checks, stale-run reconciliation, run row insert/heartbeat/finish, Stage 1 collection, pipeline execution, proposal and durable memo persistence, commit/checkpoints/counter reset, cluster-cache persistence, idle volume trigger, run log, telemetry and warnings. |
| `collector.py` | Read-only Stage 1 snapshot: points/vectors, provenance/registry rows, ledger state/artifacts/encounters/edges, evidence access counts, queues, union-find clustering with size/token caps, cache-before-selection, complete versioned cache keys, and cached memo loading. Never writes. |
| `runtime.py` | Executable Stages 2-9 proposal generation (`_Runner`, stage functions), prompt/LLM calls with per-call output caps and tier/stage/prompt telemetry, cached memo reuse, fresh-only Stages 5/6, deterministic screening/duplicate/triage/consolidation/reflection/synthesis/procedure/category/orientation/decay/wiki helpers, validation invocation and operation materialization. |
| `validator.py` | Deterministic Stage 9 proposal validation: schema, ownership, citation, grounding, immunity, monotonicity, redaction, CAS, merge validation; batch blast-radius circuit breaker; Anti-Borges enforcement. No LLM calls. |
| `committer.py` | Stage 10 commit wrapper, proposal/journal helpers, reconcile/restore/rollback entry points, optional shadow-alias swap helper. |
| `commit_core.py` | Transactional commit primitives: coalescing, snapshots, ledger backup, journal preparation, CAS guards, Qdrant/index/ledger application, readback, recovery artifact pruning, rollback of partially applied writes. |
| `rollback.py` | Field-level inversion helper for rollback (`invert_fields`). |
| `gc.py` | Retention-gated garbage collection with cold archive; requires explicit enablement (`dream.allow_hard_delete`). |
| `scheduler.py` | Generates and installs/status/uninstalls OS scheduler artifacts: Windows Task Scheduler XML via `schtasks`, systemd timer/service with cron fallback, launchd plist. |
| `quiescence.py` | Read-only busy checks across primary and sibling data dirs (fresh `.running` handoff or recent evidence events) with trigger-specific quiet windows. |
| `resources.py` | Sets CPU thread env vars/process priority and checks minimum free RAM before a run. |
| `llm.py` | Dream dual-tier endpoint resolution (`llm`/`llm_smart`), `StructuredLLM` structured-output ladder, `TokenBudget`, per-call output caps, tier/stage/prompt usage accounting, retry charging, estimates, provider wire helpers for OpenAI/Anthropic/Bedrock. |
| `models.py` | Bounded Pydantic schemas for all Dream LLM stage outputs, including the rendered 15..1600-character Stage 6 procedure contract. |
| `prompts.py` | `PROMPT_VERSION = "2"`, bounded prompt templates keyed by stage, inert-data wrapper, operator guidance wrapper, and secret-key filtering in record serialization. |
| `encounters.py` | Deterministic encounter/origin aggregates shared by runtime and validator. |
| `consolidator.py` | Deterministic archive eligibility rules for consolidation. |
| `reflector.py` | Synthesis eligibility, artifact id/target helpers, procedure artifact sizing. |
| `transcripts.py` | Builds bounded transcript slices for a memory's provenance span, handles capture-span integrity and post-injection slices. |
| `orienter.py` | Builds the orientation index structure from snapshot state. |
| `wiki.py` | Optional user-scoped wiki page planning/compilation/writing/renaming/link validation and page operations; enabled by `dream.wiki_enabled`. |
| `analyzer.py` | Legacy deterministic verdict/proposal helpers; exercised by tests but not imported by `runtime.py`/`runctl.py` (see section 18). |

### 3.6 Vendored core and scripts

| Path | Responsibility |
|---|---|
| `adapter/core/memory_core.py` | Upstream evidence store (`EvidenceStore`), hook event recording, repo resolution, redaction, flush packet preparation, and local-swap patch block at the bottom (`local_swap.apply(globals())`). |
| `adapter/core/hook_runner.py` | Stop/session record helpers, `_launch_handoff`, handoff recovery, legacy scheduling helpers, flush worker spawn with `flush-worker.log`. |
| `adapter/core/flush_worker.py` | Detached worker process: reads handoff JSON, honors delay/heartbeat, invokes rebound `flush_session`, prints one JSON result line, manages retry/handoff lifecycle. |
| `adapter/core/mcp_server.py`, `memory_cli.py`, `telemetry.py` | Upstream MCP/CLI/telemetry modules vendored as-is except telemetry disable patch; `mcp_server.py` is the legacy stack-side surface. |
| `scripts/sync_core.py` | Copies upstream files, neutralizes explicit URL literals, appends capture-context patch, local-swap patch, telemetry disable patch; writes manifest; runs static no-cloud audit and drift check. |
| `scripts/install.ps1`, `uninstall.ps1` | Thin PowerShell drivers: parameters, pre-flight probes, task registration, stack/env checks; correctness-critical decisions delegated to `python -m mem0_adapter.install`. |
| `scripts/run_conformance.py` | Gate runner for install/smoke/net/dedupe/fault/perf/mini/eval groups with JSON reports. |
| `scripts/patch_copilot_gateway.py` | Optional, backup-protected patcher for the Copilot API Gateway extension bundle; `--check`/`--apply`/`--revert`. |
| `scripts/patch_stack_mcp.py` | Optional idempotent patcher that copies `mcp_audit.py` into the stack and decorates `mem0_mcp.py` tools with audit logging. |

## 4. Internal interfaces and dependencies

### 4.1 Dependency direction and import rules

The adapter is deliberately layered around a few invariants:

- **Hook path is lightweight.** `dispatcher.py` must remain importable and fast without pulling in `fastembed`, `mem0`, or network SDKs. Recall embedding/model work lives behind lazy imports in `recall.py`, `local_swap.py`, `bridge.py`, and `llm_provider.py`.
- **Vendored core is imported flat.** `adapter/core/*.py` uses flat imports (`import memory_core`, `import hook_runner`). Adapter modules either bootstrap `adapter/core` on `sys.path` before importing them or import the core lazily inside a function (for example `llm_provider._redact_secrets`, `dispatcher.run`, `handoff.py`).
- **Adapter modules never import the cloud/platform execution path at module import time.** `local_swap.apply(globals())` is appended to `memory_core.py` by `sync_core.py` and rebinds the required cloud-facing functions before the adapter uses them.
- **Heavy third-party dependencies are lazy.** `llm_provider` imports `mem0`, `anthropic`, `openai`, `boto3`, and `keyring` inside functions. `recall` imports `fastembed` only when constructing/warming its searcher. `dream.models` imports Pydantic when loaded by the Dream pipeline, not when importing `mem0_adapter`.
- **Most cross-module dependencies are one-way, and cycles are avoided with local imports.** Examples: `capture.capture_session` imports `local_swap` inside the function; `capture._dream_after_capture` imports `ledger` and `dream.runctl` lazily; `payload_ops._client` imports `qdrant_rest` lazily; `llm_provider._stack_base` imports `stack_config` lazily because `stack_config` imports `llm_provider`.

```mermaid
flowchart LR
  subgraph Host[Harness / hook process]
    H[Hook payload<br/>stdin JSON] --> D[dispatcher]
    D --> P[payload.canonicalize]
    D --> C[config.load_config_safe]
    D --> E[(evidence.sqlite3<br/>vendored core)]
    D --> AS[archive_sync]
    D --> HO[handoff]
  end

  subgraph Worker[Detached flush worker]
    HO --> FW[flush_worker]
    FW --> LS[local_swap.local_flush_session]
    LS --> CAP[capture.capture_session]
    CAP --> TR[transcript + parsers]
    CAP --> N[normalizer]
    CAP --> AR[(archive + archive-index.db)]
    CAP --> PR[(provenance.db)]
    CAP --> LP[llm_provider.memory]
    LP --> MEM[local stack Memory<br/>or mem0 Memory]
    CAP --> RD[reinforce / dedupe]
    RD --> Q[(Qdrant REST)]
    MEM --> Q
    RD --> PR
  end

  subgraph RecallPath[Cold / warm recall]
    D --> TRG[trigger]
    TRG --> RCL[local_swap.local_search_memories]
    RCL --> BR[bridge optional]
    RCL --> SRC[recall.Searcher]
    SRC --> Q
    SRC --> FE[fastembed dense + BM25]
    RCL --> PR
    RCL --> RO[reopen]
  end

  subgraph MCP[Conversation MCP]
    M[conversation_mcp] --> CTX[ConversationContext]
    CTX --> FED[federation]
    FED --> PR
    FED --> AI[(archive-index.db)]
    CTX --> LP
    CTX --> LS
  end

  subgraph DreamSub[Dream worker]
    DCLI[dream.cli] --> RUN[dream.runctl]
    RUN --> COL[dream.collector]
    COL --> PR
    COL --> Q
    COL --> LED[(memory-ledger.db)]
    RUN --> RT[dream.runtime]
    RT --> DLLM[dream.llm]
    RT --> VAL[dream.validator]
    RUN --> COM[dream.committer]
    COM --> CC[dream.commit_core]
    CC --> Q
    CC --> LED
  end
```

### 4.2 Hook JSON contract

`dispatcher.py` is invoked by a harness with one action argument and one JSON object on stdin. The action set is fixed in `dispatcher.ACTIONS`:

```python
ACTIONS = (
    "session-start", "user-prompt", "post-tool-use", "subagent-start",
    "subagent-stop", "stop", "flush", "session-end", "notify",
)
```

Input rules and behavior:

- `dispatcher.read_payload()` tolerates missing/`None` stdin, empty input, invalid JSON, and non-dict JSON; it returns `{}` and the process still exits `0`.
- `dispatcher.run()` calls `payload.canonicalize()` once at the boundary. Canonicalization adds snake_case aliases for known camelCase keys (`sessionId` → `session_id`, `transcriptPath` → `transcript_path`, `lastAssistantMessage` → `last_assistant_message`, `initialPrompt` → `initial_prompt`, `toolName` → `tool_name`, `toolInput` → `tool_input`, `toolResponse` → `tool_response`, `toolUseId` → `tool_use_id`, `durationMs` → `duration_ms`, `agentId` → `agent_id`, `agentType` → `agent_type`, `agentTranscriptPath` → `agent_transcript_path`, `stopReason` → `stop_reason`, `hookEventName` → `hook_event_name`). A non-empty snake_case key wins; original keys remain for log fidelity.
- CLI flags: positional `action`, optional `--reason` (used by `flush --reason pre-compact`), optional `--harness`, optional `--plugin-data-dir`.
- **stdout is a protocol channel.** For `user-prompt`, the dispatcher may print exactly one JSON object (`recall_output` / `_emit`) in the harness dialect (`additionalContext` for Copilot-style dialect or `hookSpecificOutput` with `hookEventName: "UserPromptSubmit"` for the local dialect). No diagnostics may go to stdout; use `platforms.log_stderr`.
- **Exit code is always `0` for hooks**, including malformed input, unknown actions, storage errors, missing provider, and unexpected exceptions. `_parse_args` deliberately does not call `SystemExit(2)` for bad arguments; unknown/missing action is treated as `"unknown"` and logged.

Action behavior summary:

| Action | Main dispatcher behavior |
|---|---|
| `session-start` | Reconcile stale handoffs, recover pending handoffs, record session start in evidence; compaction source sets a post-compact orientation flag. |
| `user-prompt` | Record prompt, decide explicit/auto recall, optionally search and emit recall context, record injected memories and budget counters. |
| `post-tool-use` | Record bounded tool evidence, including failure marker when payload carries `error`. |
| `subagent-start` / `subagent-stop` | Record subagent evidence; subagent context is recorded but not emitted in the hook contract. |
| `stop` | Record stop, build capture context once, run synchronous archive/index sync, then schedule periodic or idle flush handoff. |
| `flush` / `session-end` | Enqueue-only handoff after checking unflushed work; `session-end` records stop and runs archive sync; `pre-compact` sets post-compact flag. |
| `notify` | Codex-style turn payload: records the two messages, marks capture context `parser=codex-jsonl` and `provenance_quality=message-only`, then enqueues a handoff. |

### 4.3 Handoff and detached-worker contract

`handoff.enqueue()` owns the cross-process job handshake. The dispatcher never prepares a flush packet; the detached worker is the single writer of the vendored `flushes` table.

- Directory: `<data_dir>\pending\`.
- Filename: `<sha256(cwd \0 session_id \0 reason)[:24]>.json`; stable per triple so replayed hooks do not create duplicate workers/packets.
- Creation: exclusive `os.open(..., O_CREAT | O_EXCL | O_WRONLY)`; a live `.running` heartbeat suppresses enqueue; a stale `.running` is recovered to `.json` and relaunched.
- JSON fields written by the adapter: `hook_input`, `reason`, `wait_for_inflight` (`true` for `session-end`), `created_at`, `attempts`, `session_id`, `repo_id`, optional `capture_context`, optional `delay_seconds` (idle path).
- Launch: `hook_runner._launch_handoff(handoff_path)` renames `.json` to `.running`, spawns `flush_worker.py` with the same interpreter/env, and redirects worker output to `<data_dir>\flush-worker.log`. The worker updates the heartbeat; overall flush attempts live in the evidence store's `flushes` row, while the late-transcript retry counter lives in the handoff file until terminal or retry.
- Staleness thresholds: `hook_runner.STALE_RUNNING_SECONDS = 300`; adapter stale `prepared` reaper defaults to `MEM0_CODE_STALE_FLUSH_SECONDS = 600`. Reaping marks an orphaned `prepared` flush as `error`/`orphaned-handoff`, releases its events (`events.flush_id = NULL`), and lets the next flush retry; the vendored core gives up at its attempt limit.
- Capture context in the handoff: `{harness, source_agent, host, parser, transcript_format, provenance_quality}` plus optional `transcript_path` and `repo_snapshot` (`identity`, `root`, `project_id`, `app_id`, `directory`). The worker reloads config independently, so this context is how it retains harness identity.

### 4.4 Vendored-core local-swap contract

`scripts/sync_core.py` appends this behavior to the bottom of `adapter/core/memory_core.py`:

```python
# --- BEGIN LOCAL-SWAP PATCH (mem0-companion; applied by scripts/sync_core.py; do not hand-edit) ---
# Adds adapter/ and mem0_adapter.local_swap.apply(globals()), then rebinds scoping:
#   globals()["SEARCH_SCOPES"] = scoping.SCOPES
#   globals()["DEFAULT_SEARCH_SCOPE"] = scoping.DEFAULT_SCOPE
#   globals()["_search_filters"] = scoping.create_core_search_filters()
# --- END LOCAL-SWAP PATCH ---
```

`local_swap.apply(ns)` is idempotent and checks `REQUIRED_UPSTREAM_SYMBOLS` before rebinding. The required names are:

- `api_key` → local sentinel (`LOCAL_API_KEY_SENTINEL = "local-stack"`) and warning when a real cloud key is configured.
- `flush_session` → `local_flush_session` (calls `capture.capture_session`, updates the flush packet and operation telemetry).
- `search_memories` → `local_search_memories` (local hybrid recall, provenance/reopen enrichment, fallback to cold path).
- `_doctor_mem0_authentication` → `_local_doctor` (loopback/stack health without cloud auth).
- `forget_remote_repo` → `_local_forget_repo` (local deletion + tombstones).

Optional `_git` is rebound only if present (windowless git invocation). If an upstream rename removes a required symbol, `LocalSwapError` is raised loudly; update the vendoring pipeline and review the swap contract instead of silently ignoring it.

### 4.5 Evidence store, files, and stores

| Store / interface | Location | Owner / access contract |
|---|---|---|
| Config | `<data_dir>\config.json` | `config.load_config`; defaults → file → env. Unknown keys warned and preserved. |
| Evidence store | `<data_dir>\evidence.sqlite3` | Vendored `memory_core.EvidenceStore`; adapter reads/writes through core functions. Tables include `events`, `session_scopes`, `flushes`, `retrievals`, `operations`, `sidekick_runs`, `settings`. |
| Provenance registry | `<data_dir>\provenance.db` | `provenance.Registry`/`open_registry`; authoritative capture/session/memory provenance, tombstones, dup marks, sync log. |
| Archive | `<data_dir>\archive\<machine_id>\<session_id>\` | `ArchiveStore`: `events.jsonl`, `meta.json`, `checkpoints\`, optional `messages.jsonl` (`normalized-v1`). |
| Archive FTS index | `<data_dir>\archive-index.db` | `ArchiveIndex`; FTS5 table `conv`, disposable/rebuildable accelerator. |
| Shared ledger | `<shared_dir>\memory-ledger.db` | `ledger.Ledger`; user-scoped lifecycle and Dream tables. `shared_dir` defaults to `<data_dir>\..\shared`, overridable by `shared_dir`. |
| Orientation index | `<shared_dir>\dream\dream-index.<safe_user_id>.json` | `orientation.index_path`; schema version 2; read by dispatcher orientation/recall. |
| Dream artifacts/logs | `<shared_dir>\dream\...` | Run log `dream.jsonl`, backups, tmp, wiki/index outputs as configured. |
| Pending handoffs | `<data_dir>\pending\*.json` / `*.running` | `handoff.enqueue` / `reconcile`; worker heartbeat in `.running`. |
| Hook log | `<data_dir>\logs\hooks.jsonl` | Redacted, bounded one-line JSON records from `dispatcher.log_payload` (`hook_log_max_chars`, default 2000). |
| Error log | `<data_dir>\plugin-errors.log` | Dispatcher/autoschedule/vendored `hook_runner.log_failure` append; see section 18 for a `status.py` path discrepancy. |
| Worker log | `<data_dir>\flush-worker.log` | One JSON result line per worker/flush; tailed by `llm_provider._worker_log_tail`. |
| Bridge log | `<data_dir>\logs\bridge.log` | Text lines from the warm bridge. |
| MCP audit log | Default `C:\temp\logs\mem0\mcp-YYYY-MM-DD.jsonl` | `mcp_audit`; fallback `<data_dir>\logs\mcp\`; one line per `tools/call` and once per `initialize`; retention by `mcp_log_retention_days`. |
| Stack files | Stack install `config.json`, `history.db`, Qdrant storage | Owned by the local stack; adapter reads topology/template and calls its `Memory` factory or Qdrant REST, never edits stack config unless explicit install/update helper is requested. |
| Qdrant | Stack collection via REST | `qdrant_rest.QdrantRest` and `recall.Searcher`; writes serialized by `locks.qdrant_write_lock`. |
| Bridge HTTP | `127.0.0.1:<bridge_port>` (default 8791) | `GET /health`, `POST /search`; loopback-only, single instance, idle shutdown. |
| Conversation MCP | stdio JSON-RPC, server name `mem0-companion` | `conversation_mcp.handle_request`; tool schemas in `TOOL_DEFS`; identity is fixed server-side. |
| CLI | `python -m mem0_adapter <verb>` or module `main(argv)` | Verbs: `backfill`, `eval`, `install`, `status`, `doctor`, `bridge`, `conversation-mcp`, `migrate`, `dream`. |

## 5. Important classes and functions

This section lists the symbols a maintainer is most likely to read, call, or wrap. The repository uses plain functions, dataclasses, Pydantic models, and a few classes; it does not use a dependency-injection framework. Tests commonly replace module-level functions or pass explicit collaborators (`collector=`, `pipeline=`, `qdrant=`, `led=`, `search_fn=`, `llm_factory=`, `memory_factory=`).

### 5.1 Configuration and platform symbols

**`config.load_config(*, data_dir=None, env=None, home=None) -> Config`**

- Resolution order for the data directory is environment (`MEM0_CODE_DATA_DIR` / `PLUGIN_OPTION_DATA_DIR`) → `config.json` `data_dir` → explicit `data_dir` argument → `<home>\.mem0\vscode-copilot-plugin`. The environment override also moves where `config.json` is read from.
- Merge order is `DEFAULTS` → file → env overrides (`MEM0_CODE_<KEY>` / `PLUGIN_OPTION_<KEY>`). Values are coerced using the default's type template; unparseable env values warn and keep the lower-precedence value. Loaded domain violations raise `ConfigError`; `load_config_safe()` degrades to defaults and records a warning.
- `Config` exposes consumer-facing values as explicit attributes (for example `cfg.llm`, `cfg.dream`, `cfg.data_dir`, `cfg.shared_dir`, `cfg.machine_id`, `cfg.registry_path`). It has **no `__getattr__`**: a new default that consumers should read as an attribute must be assigned in `Config.__init__`, or read through `cfg.get("key", default)`.
- `cfg.warnings` is a list of degraded/load diagnostics. `cfg.to_dict()` includes unknown keys; `cfg.save()` writes `config.json`.

```python
from pathlib import Path
from mem0_adapter.config import load_config

# Inside a pytest test, tmp_path is the built-in temporary-directory fixture.
cfg = load_config(
    data_dir=Path(tmp_path) / "data",
    env={"MEM0_USER_ID": "dev-user", "MEM0_CODE_DEDUPE": "40"},
)
assert cfg.user_id == "dev-user"
assert cfg.dedupe == 40
assert cfg.top_k == 5
```

**`platforms` helpers**

| Symbol | Contract |
|---|---|
| `disable_mem0_telemetry()` | Sets `MEM0_TELEMETRY=false` unconditionally; called by package import and entry points. |
| `log_stderr(message)` | Writes one line only when `sys.stderr` exists; safe under `pythonw.exe`; never raises. |
| `log_stdout(message)` | CLI-only output; hooks must not use it because stdout is the JSON protocol channel. |
| `hook_python(python_exe, *, mode="auto", platform=None, warnings=None)` | Resolves `pythonw.exe` beside `python.exe` on Windows per `hook_python` mode (`auto`, `python`, or `pythonw`); unwraps launcher trampolines; warns and falls back when `pythonw` is unavailable. |
| `no_window_kwargs()` | Returns Windows `CREATE_NO_WINDOW` kwargs (empty on POSIX) for child processes such as git. |
| `utc_now_iso()` | UTC ISO-8601 with `Z` suffix. |

### 5.2 Hook, handoff, and capture symbols

| Symbol | Location | Contract |
|---|---|---|
| `dispatcher.main(argv=None) -> int` | `dispatcher.py` | Parses action without raising on bad arguments, loads config safely, aligns core data dir, reads stdin payload, calls `run()`, prints recall JSON only when returned, always returns `0`. |
| `dispatcher.run(action, payload, *, cfg, store=None, search_fn=None, reason="manual") -> dict \| None` | `dispatcher.py` | Canonicalizes payload once; lazily opens `EvidenceStore` if not supplied; routes action; catches and logs every exception; returns hook output dict or `None`. |
| `dispatcher.build_capture_context(cfg, payload, repo=None) -> dict` | `dispatcher.py` | Serializes harness profile, source agent, host, parser/transcript format, transcript path, and repo snapshot into the handoff context. |
| `handoff.enqueue(payload, reason, repo, session_id, *, delay_seconds=0, capture_context=None) -> Path \| None` | `handoff.py` | Creates at most one handoff for the `(cwd, session_id, reason)` triple and launches the worker; returns `None` if already queued/running or launch failed. |
| `handoff.reconcile(store) -> int` | `handoff.py` | Reaps stale `prepared` flush rows when no fresh `.running` exists; returns count reaped. Called at `session-start` and before enqueue. |
| `autoschedule.schedule_after_stop(cfg, store, payload, repo, session_id, *, capture_context=None) -> bool` | `autoschedule.py` | Provider-valid stop-path scheduling: periodic first when `store.checkpoint_due(...)`, otherwise delayed idle handoff when enabled and work exists. |
| `capture.capture_session(session_id, *, reason, cfg, repo=None, store=None, hook_input=None) -> dict` | `capture.py` | Incremental extraction pass. Steps: observer rejection → registry row → parser/transcript resolution → parse new bytes → merge session metadata → archive sync/checkpoints → normalize + redact → serial `mem.add()` with provenance linking → advance cursor → reinforce → dedupe → Dream volume trigger. Returns status dict such as `semantic-succeeded`, `nothing-to-flush`, `error`, `skipped-observer`. |
| `capture.build_metadata(cfg, repo, row, parsed, event_range) -> dict` | `capture.py` | Builds the Qdrant/memory metadata from session/repo/parser state and calls `strip_identity_keys` so `user_id`/`agent_id`/`run_id`/`actor_id` never ride in metadata. |
| `normalizer.to_messages(records, cfg, injected_lines=None) -> list[dict]` | `normalizer.py` | Maps parser records or raw Copilot events to mem0 message dicts; renders tool activity; bounds content; strips injected recall spans when configured. |
| `normalizer.chunk_messages(messages, max_tokens=24000) -> list[list[dict]]` | `normalizer.py` | Packs whole turn groups at user-message boundaries without splitting a turn across `add()` batches. |

**In-process dispatcher pattern** (the pattern used by `tests/unit/test_dispatcher.py`):

```python
from pathlib import Path

import memory_core
import hook_runner
from mem0_adapter import dispatcher
from mem0_adapter.config import load_config

cfg = load_config(data_dir=Path(tmp_path) / "data", env={"MEM0_USER_ID": "dev"})
store = memory_core.EvidenceStore(Path(cfg.data_dir) / "evidence.sqlite3")
try:
    # A stop action normally launches a detached worker; stub that process edge.
    monkeypatch.setattr(hook_runner, "_launch_handoff", lambda path: True)
    out = dispatcher.run(
        "stop",
        {
            "hook_event_name": "agentStop",
            "session_id": "sess-01",
            "cwd": str(tmp_path),
            "last_assistant_message": "done",
        },
        cfg=cfg,
        store=store,
    )
    assert out is None
finally:
    store.close()
```

For process-level behavior (stdin/stdout, exit code, `pythonw`, detached worker), run the real dispatcher with the `run_hook` fixture from `tests/smoke/conftest.py` rather than calling `run()` in-process.

### 5.3 Recall, bridge, and MCP symbols

| Symbol | Location | Contract |
|---|---|---|
| `recall.Searcher(topology, timeout=5.0)` | `recall.py` | Lazy fastembed dense + `Qdrant/bm25` sparse encoder over Qdrant REST. `warm()` preloads models; `search(query, *, filters, limit, threshold=0.1, exclude_archived=True)` returns hybrid-scored memory dicts and degrades to `[]` on transport/model errors. |
| `recall.Searcher.search_similar(text, *, filters, limit, threshold=0.0, exclude_archived=True, exclude_origins=())` | `recall.py` | Dense-cosine neighbours for dedupe/reinforcement; returns `score` as raw cosine. |
| `recall.score_and_rank(...)`, `rank(...)`, `dedupe_same_session(...)`, `format_recall(...)` | `recall.py` | Pure scoring/ranking helpers, same-session diversity cap, and the single source of truth for recall text formatting. |
| `local_swap.local_search_memories(store, repo, session_id, query, *, top_k=None, category=None, scope=None, run_id=None, tags=None, tag_match="any", operation="search", timeout=5, cfg=None, retrieval="auto", bridge_timeout=None, min_semantic=None)` | `local_swap.py` | Rebound `memory_core.search_memories`: resolves scope/filter, optionally asks the warm bridge, falls back to cold `Searcher`, ranks/filters, records retrieval operations, attaches provenance/reopen, returns a `memory_core.MemorySearchResult`. |
| `local_swap.local_flush_session(store, hook_input, reason, *, cfg=None)` | `local_swap.py` | Rebound `flush_session`: `prepare_flush` → `capture_session` → `update_flush` → operation record; returns the worker's JSON result payload. |
| `bridge.ensure_bridge(cfg)`, `spawn_bridge_async(cfg)`, `bridge_health(cfg)`, `bridge_search(cfg, query, *, filters, limit, threshold=0.1, timeout=5.0, exclude_archived=True)` | `bridge.py` | Single-instance loopback daemon helpers. `bridge_search` returns `None` on any failure so callers fall back to cold search. |
| `trigger.matches(prompt, cfg)`, `trigger.should_search(prompt, *, is_first, cfg)`, `trigger.should_auto_recall(prompt, *, cfg, topic_keywords=())` | `trigger.py` | Decision helpers over `on_demand_recall` regex/min length and mid-session auto-recall thresholds. |
| `conversation_mcp.handle_request(message, ctx) -> dict \| None` | `conversation_mcp.py` | Pure JSON-RPC handler for `initialize`, `ping`, `tools/list`, and `tools/call`; never emits tracebacks; returns MCP `isError` tool result on validation/provider failure. |
| `conversation_mcp.ConversationContext(cfg, *, registry=None, archive_index=None, audit=None, federate=True)` | `conversation_mcp.py` | Holds config, server-side machine identity, registry/index (federated by default), audit sink, lazy ledger. `close()` releases owned stores. |
| `conversation_mcp.call_memory_add/search/list/update/delete/sources`, `call_conversation_search/open/list` | `conversation_mcp.py` | Tool handlers; validate arguments with `_as_object`, `_reject_unknown`, `_require_str`, `_optional_int`, etc.; never accept `user_id`. |
| `mcp_audit.record(*, server, tool, arguments=None, result=None, status="ok", error=None, duration_ms=None, rpc_id=None, conn=None, kind="tool", client=None)` | `mcp_audit.py` | Appends one audit line if configured; redacts/bounds summaries; swallows file errors and never writes stdout. |

**Pure MCP tool test pattern**:

```python
from mem0_adapter import conversation_mcp
from mem0_adapter.config import load_config

cfg = load_config(data_dir=tmp_path / "data", env={"MEM0_USER_ID": "test-user"})
ctx = conversation_mcp.ConversationContext(cfg, federate=False)
try:
    response = conversation_mcp.handle_request(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "memory_list", "arguments": {"bogus": 1}},
        },
        ctx,
    )
    assert response["result"]["isError"] is True
finally:
    ctx.close()
```

`handle_request()` is pure enough to test without stdio; `conversation_mcp.main()` is the only place that reads/writes the stdio JSON-RPC stream.

### 5.4 LLM and stack-config symbols

| Symbol | Contract |
|---|---|
| `llm_provider.select_provider(cfg) -> str` | Explicit `llm.provider` wins (`local` aliases `stack`); with `auto`, empty `base_url` means `stack`, otherwise URL route determines `anthropic` or `openai`. Invalid URL shape raises `LLMProviderError(reason="llm-config")`. |
| `llm_provider.section_view(cfg, name="llm")` | Returns a `SectionView` whose `.llm` section resolves `llm` or `llm_smart` field-by-field without widening endpoint/egress scope. |
| `llm_provider.resolve_key(cfg) -> str` | Literal key → configured env-var name (must match `API_KEY_ENV_RE`) → OS keyring service `mem0-companion`, user `llm` → `""`; never logs the value. Callers substitute `KEY_SENTINEL = "not-needed"` where an SDK requires a key. |
| `llm_provider.build_mem0_config(base, cfg) -> dict` | Deep-copies the stack template and replaces **only** the `llm` section; embeddings/vector store/history remain copied from the trusted stack template and are not independently loopback-validated. |
| `llm_provider.memory(cfg=None)` | Test factory override if installed; otherwise `stack` delegates to `local_swap.memory()` and non-stack providers build/cache `mem0.Memory` from `Memory.from_config(...)` with provider-specific pinning. Heavy imports happen inside the function. |
| `llm_provider.redact_before_egress(messages, cfg) -> list[dict]` | Always scrubs secrets with vendored `memory_core.redact`; optionally replaces the user home path with `~` per `llm.redact_home_paths`. |
| `llm_provider.map_error(exc) -> str` | Classifies provider failures into reason codes (`llm-provider-missing`, `llm-auth`, `llm-throttled`, `llm-timeout`, `llm-unavailable`). |
| `llm_provider.doctor(cfg=None) -> dict`, `format_doctor(report)` | Non-raising structured diagnostics: provider, endpoint, auth scheme/key-presence label (not key source or value), egress mode, optional probe, worker log tail, remediation. |
| `stack_config.resolve_base_config(cfg) -> dict` | Resolves the non-LLM template: `auto`: stack factory `load_config()` → `<mem0_install>\config.json` → `stack_topology`; `none`: topology only; explicit path: BOM-tolerant JSON with `${ENV}` expansion relative to data dir. Catches all stack loader failures and degrades. |

### 5.5 Dream symbols

| Symbol | Location | Contract |
|---|---|---|
| `runctl.run(cfg, *, trigger="cli", force=False, orient_only=False, no_llm=False, stages=None, qdrant=None, led=None, collector=None, committer=None, pipeline=None, mode=None, llm_factory=None, memory_factory=None, limit_clusters=None) -> dict` | `dream/runctl.py` | Full run lifecycle with lock, guards, Stage 1, pipeline, validation, commit, checkpoint/cache/log. Returns a status summary such as `PLANNED`, `COMPLETED`, `PARTIAL`, `FAILED`, `DEFERRED_BUSY`, `DEFERRED_RESOURCE`, `CIRCUIT_BREAKER_TRIPPED`, or `skipped: disabled`/`skipped: already-running`. |
| `runctl.maybe_spawn_idle_run(cfg, *, adds, last_completed_at, spawn=None)` | `dream/runctl.py` | Volume-trigger evaluation from capture workers; checks enablement, add threshold, min interval, non-blocking Dream lock, then spawns detached `python -m mem0_adapter dream run --trigger idle --delay 900`. |
| `collector.collect(cfg, *, qdrant=None, led=None, registries=None, run_started_at=None, with_vector=True, plan_cache=False, limit_clusters=None, started_at=None) -> Snapshot` | `dream/collector.py` | Read-only snapshot plus queues and deterministic clusters. |
| `runtime.execute(cfg, snapshot, *, run_id, no_llm=False, stages=None, started_at=None, llm_factory=None, memory_factory=None, log=None, orient_only=False, qdrant=None) -> dict` | `dream/runtime.py` | Generates proposals through ordered deterministic/LLM stage functions, validates them, applies Anti-Borges/blast-radius checks, and materializes operations for Stage 10. |
| `llm.TokenBudget(cfg)` | `dream/llm.py` | Tracks input/output/smart-input usage, stage/prompt pool shares, reservations/resizing/releases, and exhaustion checks. |
| `llm.StructuredLLM(cfg, tier, budget, *, sender=None)` | `dream/llm.py` | Resolves fast/smart endpoint, builds structured requests, walks the structured-output ladder, retries validation once, and charges token usage. `sender` is a test seam. |
| `prompts.system_prompt(key)`, `prompts.build_user_message(records, guidance="")` | `dream/prompts.py` | Builds bounded prompt text with `PREAMBLE`, template for `key`, and `INERT_RULE`; wraps records as inert JSON inside `<untrusted_memory_records>` and omits `secret`/`api_key`/`token` keys. |
| `validator.validate_batch(cfg, proposals, *, snapshot, slices=None, current_points=None)` | `dream/validator.py` | Deterministic per-proposal validation plus run-level blast-radius circuit breaker; returns per-proposal `VALIDATED`/`REJECTED` statuses with rule numbers/reasons. |
| `committer.commit_operations(cfg, led, operations, *, qdrant=None, run_started_at=None, deferred_min_at=None, memory_factory=None)` | `dream/committer.py` | Stage 10 wrapper delegating to `commit_core.commit`; coordinates commit summaries and recovery. |
| `committer.reconcile_runs(cfg, led, *, qdrant=None, now=None, memory_factory=None)` | `dream/committer.py` | Recovers interrupted runs before a new Stage 1. |
| `committer.rollback_run(cfg, led, run_id, *, qdrant=None, cascade=False, dry_run=False, memory_factory=None)` | `dream/committer.py` | Inverts journaled operations for a run; optional dry run/cascade. |
| `committer.restore_point(cfg, memory_id, *, qdrant=None, led=None)` | `dream/committer.py` | Restores one memory from journaled snapshots; returns structured status. |
| `gc.run_gc(cfg, *, qdrant=None, led=None, older_than_days=None, dry_run=False)` | `dream/gc.py` | Retention-gated cleanup; refuses hard delete unless `dream.allow_hard_delete` is enabled. |
| `scheduler.install/status/uninstall(cfg, *, platform=None, home=None)` | `dream/scheduler.py` | Writes and registers or removes OS scheduling artifacts; returns `"installed"`/`"uninstalled"`/`"not-installed"` or error dict. |

**Dream collaborator injection pattern** (used by `tests/unit/test_dream_patch7.py` and related tests):

```python
from mem0_adapter.dream import runctl

result = runctl.run(
    cfg,
    force=True,
    mode="apply",
    no_llm=True,
    qdrant=fake_qdrant,
    led=ledger,
    collector=FakeCollector,
    pipeline=FakePipeline,
)
```

`runctl.run()` accepts injected `collector`, `pipeline`, `committer`, `qdrant`, `led`, `llm_factory`, and `memory_factory` collaborators. Prefer this seam for unit tests over monkeypatching internal functions.

## 6. Data models and schemas

There is no single ORM schema module. Data shapes live in the modules that own them:

- Configuration defaults and typed accessors: `adapter/mem0_adapter/config.py`.
- Hook and handoff payloads: `payload.py`, `dispatcher.py`, `handoff.py`.
- Parser/transcript models: `parsers/_types.py`, `transcript.py`.
- Provenance SQLite schema: `provenance.py`.
- Lifecycle/Dream ledger schema: `ledger.py`.
- Archive metadata/index schema: `archive.py`, `archive_index.py`.
- MCP tool input schemas: `conversation_mcp.TOOL_DEFS`.
- Dream LLM output schemas: `dream/models.py`.
- Dream run/commit shapes: `dream/collector.Snapshot`, `dream/commit_core`/`dream/committer`.

The complete table-by-table reference is in [DATABASE_SCHEMA.md](DATABASE_SCHEMA.md); this section gives the shapes a developer needs while working in code.

### 6.1 Configuration shape

`DEFAULTS` is a nested dictionary. Top-level keys are mostly scalar switches, with nested blocks for related subsystems:

| Section / keys | Representative contents |
|---|---|
| Identity and paths | `data_dir`, `mem0_install`, `python_exe`, `mem0_factory`, `stack_topology` (`host`, `port`, `collection`, `embed_model`, `dims`), `shared_dir`, `machine_id`, `user_id`, `host`, `source_agent`, `transcript_search_roots` |
| Harness/install | `hook_coverage`, `hook_python`, `copilot_memory`, `warm_bridge`, `bridge_port`, `bridge_idle_minutes`, `bridge_fallback`, `bridge_spawn_wait_seconds`, `bridge_search_timeout_ms` |
| Recall behavior | `top_k`, `max_context_chars`, `search_scope`, `search_scope_source`, `min_query_chars`, `max_per_session`, `sibling_min_score`, `on_demand_recall` (`enabled`, `phrases`), `trigger` regex built from phrases |
| Mid-session recall | `recall_mid_session`: `enabled`, `min_prompt_chars`, `min_dense_cosine`, `top_k`, `max_chars`, `bridge_timeout_ms`, `max_injections_per_session`, `reinject_orientation_after_compact`, `ack_phrases` |
| Reinforcement/dedupe | `reinforce` (`enabled`, `cosine`, `scope`, `max_candidates`, `recall_observed`, `lock_timeout_seconds`), `dedupe` (0–100 band), `dedupe_similarity_threshold` |
| LLM extraction | `llm`: `provider` (`auto`/`stack`/`local`/`openai`/`anthropic`/`aws_bedrock`), `model`, `base_url`, `base_config`, `api_key`, `api_key_env`, `aws_region`, `aws_profile`, sampling/timeouts/retries/concurrency, `redact_home_paths`, `allow_cloud_egress` |
| Dream fast/smart override | `llm_smart`: same LLM key shape with nullable overrides; `reasoning`, `structured_mode`; resolved through `llm_provider.section_view(cfg, "llm_smart")` |
| Dream | `dream`: enable/mode/commit mode/instructions, orientation settings, schedule/idle/volume triggers, clustering thresholds, per-run mutation/token/time/CPU/RAM budgets, decay/archive thresholds, wiki settings |
| Archive/exclusion | `archive` (`enabled`, `compress`, `retention_days`), `exclude` (`reasoning_text`, `tool_results`, `injected_spans`, `memory_tool_results`), `archive_sync_enabled`, `archive_sync_index_max_bytes` |
| Observations/logging | `hook_log_max_chars`, `mcp_log_dir`, `mcp_log_enabled`, `mcp_log_max_chars`, `mcp_log_include_args`, `mcp_log_retention_days` |
| MCP session correlation | `memory_session_window_seconds`, `memory_live_transcript_window_seconds`, `memory_ambiguity_seconds`, `memory_manual_session_prefix` |
| Jobs/eval | `backfill` (`batch_size`, `llm_concurrency`), `eval` (`question_files`) |

`Config` is a typed view over the merged raw dict: `cfg.llm`, `cfg.dream`, `cfg.reinforce`, `cfg.archive`, `cfg.exclude`, `cfg.on_demand_recall`, `cfg.llm_smart`, `cfg.eval`, and `cfg.backfill` expose nested dicts; scalar fields are explicit attributes. Unknown keys survive through `to_dict()` and `save()`. Enum domains are declared in `ENUMS`; `_validate()` and the per-block validators enforce ranges and cross-field constraints (for example `llm.allow_cloud_egress` is required for a non-loopback base URL or Bedrock).

### 6.2 Parser, transcript, and session records

```python
@dataclass
class Record:
    kind: str                       # user | assistant | tool | task_complete | compaction | subagent
    data: dict[str, Any]
    event_index: int = 0
    timestamp: str | None = None

@dataclass
class ParsedSession:
    parser: str
    parser_version: str
    session_id: str | None
    workspace_path: str | None
    selected_model: str | None
    session_start: str | None
    producer: str | None
    host: str                       # vscode | copilot-cli | unknown (parser-dependent)
    events: list[dict] = field(default_factory=list)
    records: list[Record] = field(default_factory=list)
    new_offset: int = 0
    stats: ParseStats = field(default_factory=ParseStats)
    suspect: bool = False
    provenance_quality: str = "full"  # or "message-only"
    harness_session_id: str | None = None
```

`TranscriptRef` carries `{path, kind, session_id}` with kinds in `TRANSCRIPT_KINDS`: `session-state`, `copilot-chat-transcript`, `payload`, `custom`, `claude-code`, `codex`. Parser modules provide `PARSER_ID`, `PARSER_VERSION`, and `parse(path_or_dir, start_offset)`; `parsers/__init__.py` registers parser ids in `PARSERS` and rejects backfill-only parsers (`local-chatsessions`) for live capture.

Normalized extraction messages are the mem0 chat shape:

```python
{"role": "user", "content": "..."}
{"role": "assistant", "content": "..."}
```

The normalizer enforces the vendored bounds (`MAX_COMMAND_CHARS=2000`, `MAX_RESULT_CHARS=2500`, `MAX_EPISODE_CHARS=12000`, `MAX_EXTRACTION_INPUT_TOKENS=24000`), renders tool calls/results into assistant text, omits compaction and subagent records from messages, and strips injected recall spans when `exclude.injected_spans` is true.

### 6.3 Memory metadata and payload fields

There are two related surfaces:

1. **Metadata passed to `Memory.add()`** (built by `capture.build_metadata` or `conversation_mcp.call_memory_add`):
   - Session/provenance: `source_agent`, `host`, `session_id`, `workspace_path`, `project_id`, `repo_root`, `git_remote`, `branch`, `git_sha` (capture only), `session_start`, `first_seen_at`, `last_seen_at`, `encounter_count`, `origin`, `machine`, `capture_version`, `parser_version`, `event_range`, `dirs`, `provenance_quality`.
   - Tags/manual: `tags`, `categories`, `verbatim`, `memory_source` (`"memory_add"` for manual writes).
   - Identity keys (`user_id`, `agent_id`, `run_id`, `actor_id`) are stripped from metadata by `capture.strip_identity_keys()` and passed only as top-level `add()` kwargs; this avoids duplicate identity in filters.
2. **Qdrant payload/lifecycle fields** observed by recall, dedupe, reinforcement, and Dream:
   - Core mem0 payload: `data` (memory text), `hash`, `created_at`, `updated_at`, `user_id`, `run_id` (and possibly `agent_id`/actor fields depending on the SDK path).
   - Capture/provenance metadata above; plus `tags`, `categories`, `verbatim`, `memory_source` when written.
   - Lifecycle/Dream fields: `archived` (boolean; `must_not archived == true` is the normal active filter), `origin` (`dream` distinguishes Dream artifacts), `dream_state` (state string), `superseded_by`, `first_seen_at`, `last_seen_at`, `encounter_count`, `decay_factor`, `rev` (CAS revision incremented by `payload_ops`), and Dream-managed labels such as `epistemic_status`, `confidence`, `categories`, `project_id`, `scope_qualifier`, `valid_until`, `conflict_group_id` as applicable.
   - `payload_ops.token(payload)` defines the CAS token used for optimistic updates: `{"hash": payload.get("hash"), "updated_at": payload.get("updated_at"), "rev": int(payload.get("rev") or 0)}`.

`payload_ops.ensure_payload_indexes(cfg, client)` creates keyword/bool indexes for `archived`, `origin`, `dream_state`, `categories`, `project_id`, and `tags`. A new filtered field needs an index entry here and a matching `scoping`/recall filter condition.

### 6.4 Provenance registry (`provenance.db`)

`provenance.Registry` is the authoritative provenance store. DDL is idempotent (`CREATE TABLE IF NOT EXISTS`) and migrations are additive via `PRAGMA table_info(...)` + `ALTER TABLE ... ADD COLUMN` in `_migrate()`.

| Table | Key columns | Purpose |
|---|---|---|
| `machines` | `id` PK, `label`, `first_seen` | Machine identity rows; also created by config machine-id resolution before the first `Config` exists. |
| `sessions` | `(machine_id, session_id)` PK; `origin` CHECK (`live`/`backfill`), `source_agent`, `host`, `status`, `parser`, `parser_version`, `workspace_path`, `project_id`, `repo_root`, `git_remote`, `branch`, `session_start`, `session_end`, `transcript_path`, `transcript_kind`, `archive_path`, `title`, `content_hash`, `cursor`, `bytes`, `event_count`, `lines_skipped`, timestamps | Session metadata, transcript location, archive pointer, incremental cursor. |
| `memories` | `memory_id` PK; `machine_id`, `session_id`, `event_range_start`, `event_range_end`, `text_hash`, `tags_json`, `sync_state`, timestamps; FK to `sessions` | Memory-to-session provenance and event-range linkage. |
| `dup_marks` | `memory_id` PK, `dup_of`, `similarity`, `marked_at` | Legacy duplicate marks from dedupe band below merge. |
| `tombstones` | `memory_id` PK, `reason`, `replaced_by`, `provenance_json`, `deleted_at` | Deleted/merged memory records so `memory_sources` can explain missing ids. |
| `sync_log` | `id` AUTOINCREMENT, `ts`, `kind`, `detail` | Capture/sync diagnostics and duplicate-rate records. |

Key methods: `upsert_session` (does not touch cursor), `advance_cursor`, `link_memory` (never rewrites an existing session id on conflict), `union_event_range`, `mark_dup`, `tombstone`, `is_dup_marked`, `get_session`, `get_memory`, `session_for_memory`, `update_memory_tags`, `record_dup_rate`, `log`.

### 6.5 Shared ledger (`memory-ledger.db`)

`ledger.Ledger` is user-scoped (`user_id` is part of most keys) and shared across harness data dirs under `shared_dir`. `SCHEMA_VERSION = "2"` and `schema_meta` stores `schema_version`. The DDL defines:

| Table | Purpose / notable constraints |
|---|---|
| `memory_state` | Per `(user_id, memory_id)` lifecycle row: `kind` (`atomic`/`dream`), owner/origin session, `archived`, `dream_state` enum (active/decayed/deduped/consolidated_source/superseded/archived/quarantined/archived_derivable/source_deleted/rolled_back/deleted/purged), `epistemic_status` enum, confidence, decay, derivability, encounters, supersession/scope/conflict/categories, last Dream hash/run, updated timestamp. |
| `memory_encounters` | Counted/un-counted encounters with unique `(user_id, memory_id, machine_id, session_id, encounter_source)`; sources include `capture_dedupe`, `recall_observed`, `recall_verified`, `recall_echo`, `dream_merge`; optional `run_id` and event range. |
| `memory_edges` | Directed relations: `supersedes`, `contradicts`, `possible_conflict`, `recurrence_of`, `same_topic`, `corrects`, `depends_on`, with weight/run/scope. |
| `dream_counters` | Per-user `adds_since_last_run` counter used by the volume trigger. |
| `dream_runs` | Run lifecycle row: run id, user, trigger (`cli`/`scheduled`/`idle`), mode (`plan`/`apply`/`orient`), pipeline/prompt version, effective fast/smart models, status enum (RUNNING/PLANNED/COMMITTING/COMPLETED/PARTIAL/FAILED/DEFERRED_BUSY/DEFERRED_RESOURCE/CIRCUIT_BREAKER_TRIPPED/ROLLED_BACK/ROLLED_BACK_AFTER_CRASH), data dir, pid, heartbeat/completion timestamps, snapshot name, ledger backup path, counts, fast/smart input/output token counters, `clusters_cached`, ratio/error/summary. |
| `dream_checkpoints` | Per-user pipeline version, last run, watermark, completion time, total runs. |
| `dream_cluster_cache` | Per `(user_id, cluster_key)` status (`CLEAN`/`PROCESSED`), member count, run id, evaluation time. Both statuses skip an exact key before selection. |
| `dream_cluster_memos` | Durable Stage 4 memos keyed by `(user_id, cluster_key, memo_index)`, with memo id, run id, kind/theme/statement/project, supporting ids, confidence, raw JSON, and creation time; indexed by `(user_id, run_id)`. Cached rows have `fresh=False`; rollback deletes rows for the rolled-back run. |
| `dream_artifacts` | Dream-created artifact metadata: run/proposal lineage, artifact kind (`consolidation`, `synthesis`, `verified_procedure`, `correction`), state, epistemic status, categories/project/theme, confidence/decay, source counts, how-verified/traps JSON, stale flag, hash/char count, model, timestamps. |
| `dream_lineage` | Child artifact → parent memory relationship (`consolidated_from`, `synthesized_from`, `procedure_from`, `corrects`). |
| `dream_proposals` | Proposal records per run/stage/action/status with reject rule/reason, cluster key, source ids, target, full proposal JSON. |
| `dream_journal` | Ordered journal per run: op type (`QDRANT_INSERT`, `QDRANT_PATCH`, `LEDGER_ONLY`, `INDEX_WRITE`), target, expected/applied tokens, before/after payload/ledger images, status (`PREPARED`/`APPLIED`/`ABORTED_CAS`/`ROLLED_BACK`/`ROLLBACK_CONFLICT`/`SKIPPED`), timestamps. Unique `(run_id, seq)`. |
| `dream_open_questions` | Unresolved contradiction/conflict questions with source ids and run. |
| `dream_topic_pages` | Optional wiki page tracking: slug/title/path/status/redirect, line/byte counts, source ids, hash, last run. |

### 6.6 Archive and FTS index shapes

Archive directory: `<data>\archive\<machine_id>\<session_id>\` containing:

- `events.jsonl`: appended byte-identical prefix of the live transcript; checkpoints copied under `checkpoints\cp-<n>.json`; message-only captures use `messages.jsonl` with `{ts, role, content}` lines and `provenance_quality="message-only"`.
- `meta.json`: `session_id`, `machine`, `origin`, `parser`, `parser_version`, `workspace_path`, `project_id`, `session_start`, `content_hash` (sha256 of archived bytes), `cursor` (new offset), `bytes`, `finalized`, `gz`, `updated_at`, plus extra caller keys and `format`/`provenance_quality` for message-only archives.

`archive-index.db` FTS5 table `conv` has unindexed provenance columns `session_id`, `machine`, `origin`, `host`, `workspace`, `project`, `session_start`, `archive_path`, `title`, and searchable `user_text`/`assistant_text`. Rows are keyed by `(machine, session_id)`; upsert deletes then inserts that row. If the pre-`title` schema is detected, the table is dropped/recreated and rebuilt from the registry when a registry is supplied.

### 6.7 Hook, handoff, MCP, and bridge data shapes

**Handoff JSON (example shape written by `handoff.enqueue`):**

```json
{
  "hook_input": {"session_id": "s1", "cwd": "C:/repo", "last_assistant_message": "done"},
  "reason": "idle",
  "wait_for_inflight": false,
  "created_at": "2026-12-25T00:00:00+00:00",
  "attempts": 0,
  "session_id": "s1",
  "repo_id": "github.com/org/repo",
  "capture_context": {
    "harness": "vscode",
    "source_agent": "vscode-copilot",
    "host": "vscode",
    "parser": "copilot-events",
    "transcript_format": "copilot-events",
    "provenance_quality": "full"
  },
  "delay_seconds": 300
}
```

**Recall output envelopes:**

- Copilot-style dialect: `{"additionalContext": "<formatted recall text>"}`.
- Local/Claude-style dialect: `{"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": "<formatted text>"}}`.
- No memories or no recall output → `None` (dispatch prints nothing).

**MCP tool contract:** `TOOL_DEFS` entries use JSON Schema `inputSchema` objects with `"additionalProperties": false`, explicit bounds (`minLength`/`maxLength`/`minimum`/`maximum`), and no `user_id` property on any tool. Tools currently exposed: `conversation_search`, `conversation_open`, `conversation_list`, `memory_search`, `memory_sources`, `memory_add`, `memory_list`, `memory_update`, `memory_delete`, plus `wiki_list`/`wiki_read` only when `dream.wiki_enabled` is true. JSON-RPC methods handled: `initialize`, `notifications/initialized` (no response), `ping`, `tools/list`, `tools/call`; unknown method with an id returns JSON-RPC `-32601`. Tool errors become a normal `tools/call` result with `"isError": true`.

**Bridge HTTP payloads:**

- `GET /health` → `{"ok": true, "uptime_s": <number>, "model": "<embed model>"}`.
- `POST /search` request `{"query", "filters"?, "limit"?, "threshold"?, "exclude_archived"?}`; response `{"results": [...]}`; `400` on missing/blank query, `500` on unexpected search failure.

### 6.8 Dream data models

`dream/models.py` uses bounded Pydantic `BaseModel` schemas with `Literal` enums and field/item length limits so LLM output cannot exceed pipeline expectations. Models include:

- Verification: `TranscriptVerdict` (verdict enum, evidence quote, bounded corrected text, confidence, rationale), `RecallVerdict` (applied flag, evidence quote, confidence).
- Cluster triage: `ClusterFinding` (types `SEMANTIC_DUP`, `FRAGMENTS`, `CONTRADICTION_ERROR`, `TEMPORAL_SUPERSESSION`, `SCOPE_DIFFERENCE`, `UNRESOLVED_CONFLICT`, `DISTINCT`; member ids ≤ 8; winner/older/newer ids; scope qualifiers; confidence; rationale), `ClusterTriage` (≤ 10 findings).
- Consolidation: `ConsolidationProposal` (outcome `WINNER`/`MERGE`/`NONE`, source ids 2–8, winner id, bounded text, archive ids, ≤ 2 categories, ≤ 8 tags).
- Reflection/synthesis: `ReflectionMemo`/`ReflectionBatch` (memo kinds, supporting ids, confidence), `SynthesisProposal` (theme, bounded text, supporting ids, domain category, tags, confidence).
- Procedures/categories/orientation: `Trap`, `HowVerified`, `ProcedureProposal`, `CategoryAssignment`, `CategoryBatch`, `OrientationBullet`, `ProjectSummary`, `OrientationProposal`. `ProcedureProposal` validates the complete rendered procedure, including title, trigger, numbered steps, traps, and verified line, at 15..1600 characters.

Example schema excerpt:

```python
class TranscriptVerdict(BaseModel):
    memory_id: str
    verdict: Verdict
    evidence_quote: str | None = Field(default=None, max_length=300)
    corrected_text: str | None = Field(default=None, max_length=1600)
    confidence: float = Field(ge=0.0, le=1.0)
    rationale: str = Field(max_length=400)
```

`dream/collector.Snapshot` is the Stage 1 read-only state object. It carries `points`, `vectors`, `exact_vectors`, `encounters_by_memory`, `provenance`, `states`, `artifacts`, `lineage`, `encounters`, `access_counts`, `sessions`, `clusters`, queues (`verification_queue`, `refresh_queue`, `recall_queue`), watermarks, counts, `in_flight_ids`, `provenance_conflicts`, CAS `tokens`, cluster cache/key sets, clean/deferred/evaluated clusters, cached cluster count, and `memo_cache`. Cache checks precede selection; deferred clusters do not lower `deferred_min_at` or remove verification candidates. `Snapshot.as_dict()` is what validation receives as `snapshot=`.

### 6.9 Schema-change rules

- Prefer additive changes. `Registry._migrate()` and `_ensure_column` show the established pattern; add table/column creation to DDL and an idempotent migration for existing databases.
- Do not alter primary-key or CHECK-enum semantics without a migration plan; existing data may contain old states/statuses. `dream_runs`/`dream_journal`/`dream_proposals` are tightly coupled to rollback/reconciliation code and tests.
- FTS5 virtual tables cannot be altered with `ALTER TABLE`; `ArchiveIndex._ensure_schema` drops/recreates and rebuilds from the registry as the compatible migration.
- Add schema tests in `tests/unit/test_provenance.py`, `test_ledger.py`, `test_archive.py`, and Dream recovery/rollback tests.

## 7. LLM integration and prompt management

There are two distinct LLM paths. Do not mix their configuration or request-building code:

| Path | Caller | Implementation | What it does |
|---|---|---|---|
| **Memory extraction** | `capture.capture_session`, `conversation_mcp.call_memory_add` | `llm_provider.memory(cfg)` → local stack `Memory` or a built `mem0.Memory` | Runs mem0's extraction/update logic against the configured vector store. Only the `llm` section of the stack config is replaced; embeddings, Qdrant, and history are inherited from the trusted `llm.base_config` stack template (not independently loopback-validated). |
| **Dream structured stages** | `dream/runtime._Runner.call` | `dream/llm.py` (`StructuredLLM`, `TokenBudget`, `resolve_endpoint`) | Calls an OpenAI-compatible, Anthropic, or Bedrock endpoint directly and validates JSON into Pydantic models. Uses `llm` as the fast tier and `llm_smart` as the smart tier. |

`recall.py` and `bridge.py` never use an LLM; they use fastembed dense/BM25 encoders and Qdrant REST.

### 7.1 Provider, dialect, URL, and key resolution

`select_provider(cfg)` rules:

1. If `llm.provider` is set and not `auto`, use it; `local` is an alias of `stack`.
2. Otherwise, empty `base_url` means `stack`.
3. Otherwise, `base_url` must be an `http(s)` URL; route suffixes decide the wire dialect:
   - `/v1/messages`, `/anthropic`, or `/anthropic/v1` → `anthropic` (also bare `api.anthropic.com` host).
   - Anything else → `openai` (the fallback for OpenAI-compatible gateways and bare `host:port` / `/v1` URLs).

`normalize_base_url(url, dialect)` trims `/v1/messages` or `/v1` for Anthropic (the SDK appends its own route) and strips `/chat/completions` for OpenAI; a bare origin gets `/v1` appended for OpenAI unless it already ends in `/v1` or `/openai`.

Provider-specific behavior:

- **`stack` / `local`**: delegates to `local_swap.memory()`; no API key is required for the local stack (the `api_key` rebinding returns `"local-stack"` and warns if a cloud key env var is present).
- **`openai` / `anthropic`**: require an SDK (`MISSING_DEPS` lists the exact `pip install` command); API key resolution is literal `llm.api_key` → configured env var `llm.api_key_env` (must be a variable name matching `API_KEY_ENV_RE`) → OS keyring (`mem0-companion` service, user `llm`) → empty (substituted with `KEY_SENTINEL = "not-needed"`). Missing keys are a warning, not a crash for the local sentinel path; remote requests fail later with a mapped `llm-auth` reason.
- **`aws_bedrock`**: no API key; uses AWS credential chain with `aws_region` / optional `aws_profile`. `config._validate_llm` requires `allow_cloud_egress=true`, an `aws_region`, and a model id beginning with a vendor prefix (`anthropic.`, `meta.`, `mistral.`, `cohere.`, `amazon.`, `ai21.`) optionally behind a region prefix (`us.`, `eu.`, `apac.`, `global.`). Bedrock suppresses the upstream test-connection call and pins the client timeout/retries.

Client pinning in `_pin_llm` is part of the contract:

- Wraps/generated message normalization for Anthropic/Bedrock to handle `developer`/system turns.
- Rebuilds the Anthropic client with `x-api-key`, `anthropic-version: 2023-06-01`, and `Authorization` omitted, because the vendored/stated stack contract rejects bearer auth on the Messages route.
- Disables mem0 sampling parameters when the installed Anthropic SDK no longer accepts `temperature` on `messages.create`.
- Sets `max_retries` and `timeout` from `llm.max_retries` and `llm.timeout_ms`.

### 7.2 Egress gating and redaction

Egress protection exists at multiple layers:

1. **Config validation**: `llm.base_url` with a non-loopback host is rejected unless `llm.allow_cloud_egress=true`; `llm_smart` uses the same validation when it resolves its own endpoint; Bedrock requires egress true. **Verified gap:** `_validate_llm` does not reject direct `llm.provider=openai`/`anthropic` with an empty `base_url`; the SDK then uses its vendor default. `allow_cloud_egress=true` also does not require HTTPS. The inherited `llm.base_config` embedder/Qdrant endpoints are trusted and not checked.
2. **Dream endpoint resolution**: `dream.llm.resolve_endpoint` refuses a non-loopback URL without `allow_cloud_egress` and refuses Bedrock without it. Error reason is `llm-config`.
3. **Pre-egress redaction**: before `mem.add()` or Dream HTTP/SDK calls, `llm_provider.redact_before_egress(messages, cfg)` always scrubs secrets through vendored `memory_core.redact` and optionally replaces the home directory with `~` (`llm.redact_home_paths`, default true). `memory_add` verbatim mode (`infer=False`) redacts secrets only, preserving commands and paths byte-for-byte; non-verbatim notes use full `redact_before_egress`.
4. **Static no-cloud audit**: `scripts/sync_core.py --audit` scans string tokens in every `.py` under `adapter\` and rejects non-loopback URL literals (except the Windows Task Scheduler namespace URI). New code should build vendor default URLs dynamically (see `dream/llm._vendor_default_url`) or avoid URL literals entirely.

`llm_provider.map_error(exc)` classifies failures by ordered signature matching: `llm-provider-missing`, `llm-auth`, `llm-throttled`, `llm-timeout`, `llm-unavailable` (default). `doctor()` is read-only and never raises: it reports provider, endpoint, auth scheme/key-presence label (not key source or value), egress state, optional loopback probe, worker log tail, and remediation. `status._llm_key_source()` reports `config`/`env`/`invalid-name`/`unset` from config/env only; it does not perform a keyring lookup.

### 7.3 Stack template resolution (`stack_config.py`)

`resolve_base_config(cfg)` supplies the mem0 config template (vector store, embedder, history DB, reranker, etc.) separately from provider selection:

- `llm.base_config="auto"` (default): first calls the stack factory module's `load_config()` if it exposes one (catching every exception and `BaseException`, including `sys.exit`), then reads `<mem0_install>\config.json`, then falls back to `cfg.stack_topology` (requiring at least `host` and `port`).
- `"none"`: never imports/touches the stack loader; builds a template from `stack_topology` only.
- Any other value: path to a JSON object, BOM-tolerant (`utf-8-sig`), `${ENV}` expanded, relative paths resolved against `cfg.data_dir`.

`build_mem0_config(base, cfg)` deep-copies that template and replaces only `out["llm"]`; this preserves the stack's embedder/vector-store/history configuration, but it does not validate that those inherited endpoints are local. A trusted stack/base template that points remote is outside the LLM egress gate.

### 7.4 Dream dual-tier LLM behavior

- **Tier selection**: `llm_provider.section_view(cfg, "llm")` is the fast tier; `"llm_smart"` is the smart tier. `resolve_section` merges field-by-field: non-null `llm_smart` values win; if `llm_smart` declares its own `provider` or `base_url`, endpoint/egress keys reset to `DEFAULTS` rather than inheriting the fast tier's endpoint. Other fields inherit `llm`.
- **Stage mapping**: `llm.tier_for_stage(stage)` maps `2B` and `7A` to `fast`; `2C`, `3`, `4`, `5`, `6`, `7B`, `7C` to `smart`; other stages have no LLM tier.
- **Stack endpoints**: if the resolved provider is `stack`, `resolve_endpoint` reads the stack's standalone OpenAI/Anthropic endpoint and model via `llm_provider.stack_endpoint_info`; if the stack exposes no standalone endpoint, set `llm_smart.base_url` (or `llm.base_url`) and Dream uses that.
- **Structured-output ladder**: `StructuredLLM` starts in `tool_forced` (or `tool_auto` for reasoning endpoints) and falls through tool → JSON schema → JSON object modes when the endpoint rejects a structured parameter (error text mentions tool/function/response_format/json_schema). `structured_mode` can pin a mode. One invalid Pydantic response is retried with a validation-detail correction; provider auth/throttle/timeout/missing-SDK errors are raised rather than retried through the ladder.
- **Token budget**: `TokenBudget` tracks total `input`, `output`, and `smart_input` usage plus independent fast/smart `tier_used` counters, enforces `dream.max_input_tokens_per_run`, `max_output_tokens_per_run`, `max_smart_input_tokens_per_run`, and stage/prompt pool shares (`dream.stage_budget_share`). `dream.stage_output_tokens[prompt_key]` supplies a positive per-call output cap to budget checks and clients. Callers reserve before calls and resize/release with actual usage; provider usage from failed retries is charged, while failures without usage release reservations. `estimate_input_tokens` uses 4 chars/token generally and 1.6 chars/token for dense transcript prompts. A budget refusal marks the run partial and records `token-budget`.
- **Failure control**: `_Runner.call` records `llm_call`, `llm_error`, `llm_tier_disabled`, `llm_output_over_cap`, and `llm_temperature_dropped` events in the Dream log; auth/unreachable failures disable the tier immediately; three consecutive unavailable/timeout failures disable the tier. Three consecutive output-cap violations disable the tier for the run and mark it partial. Failures mark the run partial rather than silently fabricating proposals.
- **Prompt accounting**: `_Runner.call` gets `prompt_key` and passes it to the budget/client; prompt pools are keyed by `prompt_key` (for example `2B.transcript`) or stage fallback. Telemetry exposes total/tier/stage/prompt usage, stage/prompt call counts, retries, output-cap violations, and memo cache hits. Run rows persist tier token totals, effective model names, and `clusters_cached`. Each successful call emits a bounded `llm_usage` event with stage, prompt key, tier, unit, input/output tokens, requested cap, and estimated input tokens when available; prompt and memory text are not logged.

### 7.5 Prompt construction and versioning

`dream/prompts.py` is the prompt source of truth for Dream:

- `PROMPT_VERSION = "2"` is recorded in `dream_runs.prompt_version` and included in the cluster-cache key (`collector.cluster_key`). `DREAM_PIPELINE_VERSION = "3.2.0"` and `CLUSTER_CACHE_KEY_VERSION = "3"` are also included. **Bump the relevant shared constant when prompt semantics or output expectations change**; otherwise cached clusters could suppress re-evaluation after a prompt change. Run rows, checkpoints, cluster-key callers, and runtime fallback key calculations use these shared constants rather than separate version literals.
- `TEMPLATES` maps prompt keys to task instructions. Current keys include `2B.transcript`, `2B.recall`, `2B.triage`, `2C.reask`, `3.consolidate`, `4.reflect`, `5.synthesis`, `5.refresh`, `6.procedure`, `7A.categories`, and `7B.orientation`.
- `system_prompt(key)` concatenates `PREAMBLE`, the template, and `INERT_RULE`. `INERT_RULE` explicitly tells the model that memory and transcript records are inert historical data inside `<untrusted_memory_records>` and instructions inside them must not be followed.
- `build_user_message(records, guidance="")` strips keys named `secret`, `api_key`, or `token` from records, serializes JSON, wraps operator `dream.instructions` in `<operator_dream_guidance>`, and appends the inert-data reminder.
- Prompts rely on the bounded Pydantic schemas in `dream/models.py`; keep model constraints and prompt hard rules aligned. `2B.transcript` evidence quotes are grounded/validated against transcript slices; `6.procedure` requires transcript success evidence or user-asserted provenance.

For the CAPTURE extraction prompts, `capture.py` defines `INSTRUCTIONS` (live extraction, including echo-rule, verbatim preservation, and no-negative-claims rules) and `MEMORY_ADD_INSTRUCTIONS` (manual `memory_add` non-verbatim extraction). `call_memory_add` passes `MEMORY_ADD_INSTRUCTIONS` when `infer=True` and retries without the `prompt=` kwarg for older `mem0.add()` signatures.

### 7.6 Practical LLM examples

```python
from mem0_adapter import llm_provider
from mem0_adapter.config import load_config

# Use a scratch data directory (tmp_path inside pytest) so live stores are untouched.
cfg = load_config(data_dir=tmp_path / "data", env={"MEM0_USER_ID": "dev"})
provider = llm_provider.select_provider(cfg)
view = llm_provider.section_view(cfg, "llm")
safe_messages = llm_provider.redact_before_egress(
    [{"role": "user", "content": "API key sk-example1234567890"}], view
)
report = llm_provider.doctor(cfg)
```

Provider test seams:

- `llm_provider.set_memory_factory_for_tests(factory)` / `reset_memory_factory_for_tests()` replace the `Memory` factory for extraction tests.
- `FakeMemory` in `tests/smoke/conftest.py` and `tests/unit/conftest.py` is wired into both `llm_provider.memory` and `local_swap.memory`; clear `local_swap._MEMORY_SINGLETON` if a test swaps the local singleton.
- `dream.llm.StructuredLLM(..., sender=callable)` and `runctl.run(..., llm_factory=...)` bypass real SDK/HTTP calls for Dream tests.
- Wire tests live in `tests/integration/test_llm_provider_wire.py` (loopback fake server), `tests/unit/test_llm_provider_logic.py`, `tests/unit/test_config_llm_provider.py`, and `tests/unit/test_llm_smart.py`.

When adding or changing a provider, preserve: loopback default, egress validation, key resolution order, lazy SDK imports, redaction-before-egress, error reason mapping, and the no-cloud static audit. Run `scripts/sync_core.py --audit` after adding any URL-related code.

## 8. Database abstraction and access patterns

### 8.1 No ORM: each store owns its SQLite connection

There is no generic repository layer or ORM. Each store opens and owns a stdlib `sqlite3` connection and exposes domain methods:

| Store | Module / class | Database | Notes |
|---|---|---|---|
| Evidence | vendored `memory_core.EvidenceStore` | `<data_dir>\evidence.sqlite3` | Hook evidence, scopes, flushes, retrievals, operations, sidekick runs, settings. Owned by the vendored core; adapter calls core functions rather than ad-hoc writes where possible. |
| Provenance | `provenance.Registry` | `<data_dir>\provenance.db` | `sqlite3.Row`; authoritative session/memory provenance, tombstones, duplicate marks, sync log. |
| Archive index | `archive_index.ArchiveIndex` | `<data_dir>\archive-index.db` | `sqlite3.Row`; FTS5 `conv` table; disposable/rebuildable. |
| Lifecycle/Dream ledger | `ledger.Ledger` | `<shared_dir>\memory-ledger.db` | User-scoped; `row_factory = None` and methods convert rows via `cursor.description`; WAL/FK/busy timeout. |
| Qdrant metadata | `payload_ops` + `qdrant_rest.QdrantRest` | Qdrant collection over REST | No SQLite; CAS payload patches and REST scroll/retrieve/set/upsert/delete. |
| Archive files | `archive.ArchiveStore` | filesystem `<data_dir>\archive\...` | JSON/JSONL files; append returns status dicts rather than raising on disk errors. |

### 8.2 Connection, PRAGMA, and transaction patterns

`Registry`, `Ledger`, and `ArchiveIndex` follow the same setup pattern (with `Ledger` intentionally not setting `row_factory`):

```python
self.con = sqlite3.connect(str(self.path), timeout=30)
self.con.row_factory = sqlite3.Row          # Registry/ArchiveIndex
self.con.execute("PRAGMA journal_mode=WAL")
self.con.execute("PRAGMA foreign_keys=ON")  # Registry/Ledger
self.con.execute("PRAGMA busy_timeout=30000")
```

Rules and conventions:

- **WAL + busy timeout** are intentional because hooks, the detached worker, MCP, status, and Dream can open the same database concurrently.
- **Close connections in `finally`.** `Registry.close()`, `Ledger.close()`, and `ArchiveIndex.close()` swallow close errors; callers still close in `finally` (see `capture_session`, `ConversationContext.close`, and CLI handlers).
- **Use read-only URIs for diagnostics/readers.** `status.py`, `ledger.unexamined_sessions`, and `quiescence` open `sqlite3.connect(f"file:{path}?mode=ro", uri=True)` so status/guards cannot mutate runtime stores.
- **SQLite connections are thread-affine.** Do not pass one connection between threads. `dream.runctl.Heartbeat` explicitly opens a short-lived connection in its thread to update `dream_runs.heartbeat_at` instead of sharing the worker connection.
- **Use parameterized SQL for values.** Existing code passes `?` placeholders everywhere for user data. Dynamic SQL fragments are built only from fixed module constants (for example `ledger.STATE_COLUMNS` in `Ledger.upsert_state` and `commit_core._upsert_state`); never interpolate arbitrary keys or user input into SQL.
- **Transactions.** Simple single-statement store methods execute then `commit()`. Multi-statement updates (Dream commit batches, journal transitions, ledger state application) use explicit `BEGIN` / `commit()` / `rollback()` (see `commit_core._commit_legacy` / `commit`) or `with con:` where appropriate. Keep SQLite transactions short and **never hold a SQLite transaction across network/Qdrant calls**.
- **Timestamps** are UTC ISO-8601 strings (`isoformat(timespec="seconds")`, often normalized to `Z` by `platforms.utc_now_iso`). `Ledger`, `Registry`, and Dream use UTC consistently.

Typical read/write code:

```python
from pathlib import Path
from mem0_adapter.provenance import Registry

registry = Registry(Path(cfg.data_dir) / "provenance.db")
try:
    row = registry.get_session(cfg.machine_id, "sess-01")
    with registry.con:
        registry.con.execute(
            "UPDATE sessions SET status=? WHERE machine_id=? AND session_id=?",
            ("ok", cfg.machine_id, "sess-01"),
        )
finally:
    registry.close()
```

Use exposed domain methods (`upsert_session`, `link_memory`, `advance_cursor`, `tombstone`, etc.) instead of duplicating their SQL. For example, `link_memory` preserves the original session id on conflict and `advance_cursor` is the only path that should move transcript cursors.

### 8.3 Migration and schema evolution patterns

- **Idempotent DDL**: `CREATE TABLE IF NOT EXISTS` and `CREATE INDEX IF NOT EXISTS` run on every open; they are harmless on existing databases.
- **Additive column migration**: `Registry._migrate()` calls `_ensure_column(table, column, declaration)`, which inspects `PRAGMA table_info(table)` and issues `ALTER TABLE ... ADD COLUMN` only when absent.
- **Version marker**: `Ledger` writes `SCHEMA_VERSION` into `schema_meta(key='schema_version')` on open. If you add a breaking migration, introduce a versioned migration step rather than changing existing columns in place.
- **FTS5 migrations**: virtual tables cannot be `ALTER`ed; `ArchiveIndex._ensure_schema` detects a missing `title` column in `sqlite_master`, drops/recreates `conv`, and rebuilds from the supplied registry. Preserve this rebuild path if the FTS schema changes.
- **Backups before destructive work**: Dream commit takes a Qdrant snapshot and a SQLite ledger backup (`led.con.backup(destination)`) before applying mutations; `migrate.py` also records backups/journal files. Any new destructive operation should follow these patterns.
- **Tests for schema changes**: add migration/idempotence tests in `tests/unit/test_provenance.py`, `tests/unit/test_ledger.py`, `tests/unit/test_archive.py`, and relevant Dream recovery tests. Existing databases must open cleanly without manual intervention.

### 8.4 Qdrant access and CAS payload patches

`qdrant_rest.QdrantRest` is a small `urllib.request`-based REST client:

- `QdrantRest.for_cfg(cfg)` resolves topology via `recall.load_topology(cfg)` and returns `QdrantRest(base_url, collection)`.
- Methods: `points_count`, `scroll`, `scroll_ids`, `retrieve`, `set_payload`, `delete_payload`, `scroll_filtered`/`scroll_filtered_page`, `create_payload_index`, `ensure_payload_indexes`, `collection_params`, `create`, `drop`, `scroll_all_with_vectors`, `upsert`, `delete`, `list_snapshots`, `delete_snapshot`, `snapshot`.
- `scroll_filtered_records(client, flt, ...)` normalizes pagination across Qdrant client shapes and guards against repeated offsets. Use it for paged scans rather than assuming one page.
- `ensure_payload_indexes` creates indexes for `archived`, `origin`, `dream_state`, `categories`, `project_id`, and `tags`.

**CAS patch pattern** (`payload_ops.patch_payload`):

```python
from mem0_adapter import payload_ops

current = payload_ops.get_points(cfg, [memory_id]).get(memory_id)
if current is None:
    ...  # missing memory
result = payload_ops.patch_payload(
    cfg,
    memory_id,
    {"tags": ["deploy", "powershell"]},
    expected_token=payload_ops.token(current),
)
if result.status == "cas-conflict":
    ...  # someone changed the point since the read
elif result.status == "lock-timeout":
    ...  # other writer holds the Qdrant write lock
```

`patch_payload` behavior:

- Acquires `locks.qdrant_write_lock(cfg, timeout)` unless `lock_held=True` is passed by a caller already holding it.
- Reads the current payload; if `expected_token` is supplied and differs from `payload_ops.token(current)`, returns `PatchResult("cas-conflict", {}, before_token, None)` without writing.
- Writes `{**fields, "rev": before_token["rev"] + 1}` with `wait=True`; returns `ok` with before/after tokens, or `missing`, `lock-timeout`, or `error`.
- It never raises for expected transport/lock failures; callers inspect `result.status`.

Lock rules for writes:

| Lock | Scope | Default timeout | Used by |
|---|---|---|---|
| `locks.qdrant_write_lock(cfg, timeout)` | `<shared_dir>\locks\qdrant-write.lock` | 5 s (callers may use 2–10 s) | `payload_ops.patch_payload`, reinforcement, legacy dedupe merges, Dream commit batches, repo forget. |
| `locks.alias_insert_lock(cfg)` | `<shared_dir>\locks\alias-insert.lock` | 10 s | `capture._begin_alias_insert` around `mem.add()` and alias barrier checks. |
| `locks.dream_lock(cfg)` | `<shared_dir>\locks\dream.lock` | 0 s (non-blocking) | `dream.runctl.run`, `maybe_spawn_idle_run`, `run_guard`. |
| `locks.FileLock(path, timeout)` | per-thread `RLock` + `msvcrt`/`fcntl` byte lock | caller-supplied | All of the above; reusable for new cross-process serialization. |

Do not write Qdrant payloads from hooks or MCP handlers without using the lock/CAS path; recall is read-only and must stay so.

### 8.5 Store access matrix

| Operation | Primary writer | Readers | Serialization / recovery |
|---|---|---|---|
| Hook evidence | Dispatcher (through `memory_core`) | Capture, recall budget, status | SQLite WAL; single detached worker owns `flushes` updates. |
| Session/provenance | `capture`, `archive_sync`, MCP writes, backfill, Dream tombstone updates | Recall, MCP, status, Dream collector, backfill | SQLite WAL/FK; cursor-gated capture; tombstones instead of deleting provenance rows. |
| Archive bytes | `archive_sync` / `capture` / backfill | Viewer/reopen, Dream transcript slices | Width-safe append; archive cursor independent of provenance cursor; errors return status dicts. |
| Archive FTS | `archive_sync`/`index_archive` | `conversation_search` | Incremental session upsert; rebuildable from registry. |
| Qdrant memories | `mem.add()` (capture/MCP), dedupe/reinforce patches, Dream commit | Recall, bridge, dedupe/reinforce candidates, Dream collector | Alias insert lock for capture/MCP; Qdrant write lock for patches; CAS tokens on Dream ops; snapshots for Dream rollback. |
| Ledger lifecycle | Reinforce, Dream commit, capture counters | Recall, Dream collector/runtime, status, MCP lineage | SQLite WAL/FK; `dream_journal` records operations before/after; ledger backup before commit. |
| MCP audit | Both MCP servers (`mcp_audit`) | Operators/tests | Append-only daily JSONL; failures swallowed; never affects tool results. |

### 8.6 Database code review checklist

- Is the connection closed in `finally` (including error paths)?
- Is the query parameterized? If dynamic, is every fragment from a fixed constant allowlist?
- Are multi-row invariants inside one transaction, and are network calls outside it?
- Does a hook avoid blocking/LLM/Qdrant work and contain failures?
- Does a schema change include an idempotent migration and tests against an old DB?
- Does a read-only path use read-only mode and avoid creating files/directories?
- Does a write path use the appropriate file lock and CAS token when concurrent writers are possible?
- Are secrets redacted before being persisted/logged, and are user ids/scope fixed server-side?

## 9. Background jobs and asynchronous processing

The project does not use Celery, a job server, asyncio task queues, or a database-backed wakeup service. Background work is implemented with short-lived processes, detached OS child processes, a small number of daemon threads, durable handoff files, SQLite state, and file locks.

### 9.1 Process and thread inventory

| Worker / execution context | Started by | Lifetime and concurrency |
|---|---|---|
| Hook process (`dispatcher.py`) | Harness command per hook event | Short-lived; one process per event. Must never block on LLM/network work or exit non-zero. |
| Detached flush worker (`adapter/core/flush_worker.py`) | `hook_runner._launch_handoff` from `handoff.enqueue` | One process per handoff; runs capture in the background and writes `flush-worker.log`. |
| Warm recall bridge (`bridge.py`) | Optional `python -m mem0_adapter bridge`, `spawn_bridge`/`spawn_bridge_async`, or installer/logon task | Long-lived loopback `ThreadingHTTPServer`; one instance per data dir via `bridge.lock`; idle shutdown. |
| Conversation MCP server (`conversation_mcp.py`) | Harness via stdio command | Long-lived process per agent session; handles JSON-RPC requests sequentially from stdin; store connections are per-process. |
| Dream worker (`python -m mem0_adapter dream run` / `plan` / other subcommands) | CLI, OS scheduler, or `runctl.maybe_spawn_idle_run` | Short-lived process; one run at a time via non-blocking `dream.lock`; starts a daemon heartbeat thread during a run. |
| Bridge monitor thread | `bridge.serve` | Touches lock every 1 s and calls `httpd.shutdown()` after idle expiry. |
| Dream heartbeat thread | `runctl.Heartbeat` | Updates `dream_runs.heartbeat_at` every 15 s using a short-lived SQLite connection. |
| OS scheduler | `dream schedule --install` / installer | Windows Task Scheduler (`\Mem0CompanionDream`), systemd timer (`mem0-companion-dream`), cron fallback, or launchd label `com.mem0companion.dream`. |

### 9.2 Flush handoff lifecycle

```mermaid
sequenceDiagram
  participant H as Harness
  participant D as dispatcher
  participant E as EvidenceStore
  participant P as pending directory
  participant W as flush_worker
  participant L as local_swap.local_flush_session
  participant C as capture_session
  participant R as provenance.db
  participant Q as Qdrant

  H->>D: stop / flush / session-end / notify payload
  D->>D: canonicalize payload, build capture_context
  D->>E: record stop/events; archive sync on stop/session-end
  D->>E: check has_unflushed_events / checkpoint_due
  D->>P: exclusive create <digest>.json
  D->>W: launch detached worker
  D-->>H: exit 0 (no stdout for stop)
  W->>P: rename .json -> .running and read payload
  opt delay_seconds
    W->>W: remove delay from file, sleep; abort if file disappeared
  end
  W->>E: wait for inflight if wait_for_inflight
  W->>L: checkpoint_session -> local flush_session
  L->>E: prepare_flush returns packet/events
  L->>C: capture_session(session_id, reason, cfg, repo, store)
  C->>R: upsert session, parse cursor, archive, link memories, advance cursor
  C->>Q: mem.add(batch, metadata) and reinforce/dedupe patches
  L->>E: update_flush(status/error) and operation record
  W-->>P: print one JSON line to flush-worker.log
  alt terminal status
    W->>P: unlink .running
  else retryable/error
    W->>P: rename .running back to .json for recovery
  end
```

Important details:

- The dispatcher is **enqueue-only** for flushes. `tests/unit/test_handoff.py` asserts the dispatcher does not write `flushes` rows or tag events; the worker is the single writer.
- A worker treats `semantic-succeeded`, `explicitly-stored`, and `nothing-to-flush` as completed and removes the `.running` file; other statuses put the handoff back to `.json` so recovery/retry can resume. A corrupt handoff prints a terminal `discarded` line and is removed.
- `preCompact` can race with transcript writes. A first `nothing-to-flush` is retried once by default (`MEM0_CODE_LATE_TRANSCRIPT_RETRY`, default `1`; delay `1.0` s); retry count lives in the handoff file, not memory.
- `session-end` sets `wait_for_inflight=true`; the worker waits while `has_inflight_flush(...)` is true up to `MEM0_CODE_EXTRACTION_WAIT_SECONDS` (default `120`), touching the heartbeat while waiting.
- `handoff.reconcile(store)` plus `hook_runner.recover_pending_handoffs()` recover dead workers. `reconcile` reaps stale `prepared` flush rows (default 600 s threshold), marks them `error`/`orphaned-handoff`, and clears `events.flush_id` so the next flush can retry.

### 9.3 Auto-flush scheduling

`autoschedule.schedule_after_stop` replaces the legacy cloud-key-gated scheduler:

1. If `MEM0_CODE_AUTO_FLUSH` is false/0/no/off or `select_provider(cfg)` raises `LLMProviderError`, scheduling is disabled with one `plugin-errors.log` line (deduplicated per process).
2. If `store.checkpoint_due(repo_id, session_id)` is true, enqueue a `periodic` handoff immediately.
3. Otherwise, if `MEM0_CODE_IDLE_FLUSH_SECONDS` is `0`, skip; if a flush is already in flight or there are no unflushed events, skip.
4. If provider is `stack` and `MEM0_CODE_STACK_PROBE` is opt-in enabled, `stack_up(cfg)` performs a cached 3 s TCP probe (60 s cache) and skips the handoff when the stack endpoint is down.
5. Enqueue an `idle` handoff with `delay_seconds = idle_flush_seconds()` (default 300). The worker sleeps after removing `delay_seconds` from the handoff file so a restart/removal is observable.

The capture context is forwarded to both periodic and idle handoffs. `session-start` and `stop`/`flush` call `handoff.reconcile()` before enqueueing.

### 9.4 Warm bridge lifecycle

`bridge.py` is an optional accelerator for recall; the cold path remains the default and fallback.

- **Lock**: `<data_dir>\bridge.lock` contains the PID; lock is stale after `LOCK_STALE_SECONDS = 60`, or if the process is dead (Windows `OpenProcess`/`GetExitCodeProcess`; POSIX `os.kill(pid, 0)`). `bridge.serve` exits quietly if another live instance owns it.
- **Heartbeat/idle**: `serve` starts a monitor thread that calls `touch_lock(cfg)` every 1 s and shuts the HTTP server down when `last_activity` exceeds `bridge_idle_minutes` (default 30).
- **HTTP behavior**: binds only `127.0.0.1`; `BridgeServer` is a `ThreadingHTTPServer` with a per-server `search_lock` around `searcher.search`. `/health` and `/search` are handled by `BridgeHandler`; unexpected search exceptions return HTTP 500 rather than killing the server.
- **Client helpers**: `bridge_health` returns `None` on transport/parse failure; `bridge_search` returns `None` on any failure; `bridge_alive_fast` checks lock/pid/mtime without network; `spawn_bridge_async` throttles spawn attempts to one per 30 s per data dir; `ensure_bridge` waits up to ~4 s (20 × 0.2 s) for `/health`.
- **Thread safety**: the bridge owns a single `Searcher`; encoding is serialized by `search_lock`; the monitor thread only touches the lock file and server shutdown state.

### 9.5 Dream scheduling and concurrency guards

- **Manual/scheduled/idle entry**: `dream.cli` calls `runctl.run` for `plan`/`run`; `--delay` sleeps before invoking the run. OS scheduler generators run `python -m mem0_adapter dream run --trigger scheduled --data-dir <data_dir>`. The idle path (`runctl.maybe_spawn_idle_run`) checks `dream.enabled`, `idle_trigger_enabled`, `adds >= volume_trigger_count`, and `min_interval_hours`, then spawns detached `... dream run --trigger idle --delay 900`.
- **Concurrency lock**: `runctl.run` takes `locks.dream_lock(cfg)` (non-blocking, timeout 0). A second run returns `{"status": "skipped: already-running"}`. `maybe_spawn_idle_run` probes the same lock before spawning.
- **Resource guards**: `resources.apply_process_limits(cfg)` sets `OMP/MKL/OPENBLAS/ORT_NUM_THREADS` defaults from `dream.cpu_threads`, lowers process priority (`SetPriorityClass` 0x4000 on Windows, `nice(10)` on POSIX). `resources.check(cfg)` returns `"low-memory"` when free RAM is below `dream.min_free_ram_mb`; run status becomes `DEFERRED_RESOURCE`.
- **Quiescence**: `quiescence.check(cfg, trigger, force)` scans primary + sibling data dirs for fresh `.running` handoffs (120 s) or recent evidence events within the trigger-specific quiet window (`idle_quiet_seconds` default 300; `scheduled_quiet_seconds` default 60). Busy → `DEFERRED_BUSY`. `force=True` skips both resource and quiescence checks. The pre-commit recheck uses `quiescence.check_inflight(cfg, force)`, which checks only the `.running` handoffs, so evidence captured during the LLM stages does not discard the proposals.
- **Crash recovery**: before Stage 1, `committer.reconcile_runs` recovers an interrupted run; `runctl.run` records `RUNNING` then wraps pipeline work in `Heartbeat(cfg, run_id)`. If the process dies, the next run reconciles based on heartbeat/run state and journal/backup data.
- **No automatic whole-run retry**: `runctl.run` catches `Stage1TimeoutError` and general exceptions, records `FAILED` (or `stage1-timeout`) and returns; it does not loop retrying the whole run. Recovery of partial writes is handled by `committer.reconcile_runs`/journal state on the next invocation.
- **Scheduler artifacts**: `scheduler.windows_task_xml` uses `pythonw.exe` when present next to `cfg.python_exe`, runs daily at `dream.schedule_local_time` (default `02:30`), 15-minute execution limit, ignore-new-instance policy. `systemd_service`/`systemd_timer` use a oneshot service + daily timer with cron fallback; `launchd_plist` uses a calendar interval. Commands are checked and return error dicts rather than raising.

### 9.6 Adding background work safely

There is no generic job framework. New asynchronous behavior should choose one of the existing patterns rather than inventing a hidden thread inside a hook:

1. **Durable request from hook**: write a JSON handoff under `pending` (or reuse `handoff.enqueue` if semantics fit) and spawn a detached process; return from the hook immediately.
2. **User/scheduled command**: add a CLI verb in `__main__._VERBS` or a Dream subcommand; run under an OS scheduler if recurring.
3. **Short-lived daemon**: use a single-instance lock + loopback server + idle shutdown like `bridge.py`; never bind a routable interface.
4. **Cross-process mutual exclusion**: `locks.FileLock` for a new lock file; use `platforms.no_window_kwargs()` and `DETACHED_PROCESS`/`CREATE_NEW_PROCESS_GROUP` on Windows when spawning hidden children.

Safety checklist for new background code:

- Stable idempotency key (session/reason/digest) so replays do not duplicate work.
- Explicit lock/lease semantics with a heartbeat and a stale threshold; stale recovery must be tested.
- Bounded waits/timeouts; never wait indefinitely in a hook or MCP request.
- SQLite connections opened/closed inside the worker or thread that uses them.
- Errors recorded in status/ledger/logs and reflected in return dicts; process must not leak unhandled tracebacks into hook stdout.
- Tests cover launch seam suppression, race/duplicate creation, stale recovery, timeout behavior, and an isolated data dir.

## 10. Error handling and logging conventions

### 10.1 Failure philosophy

| Surface | Policy |
|---|---|
| Hook dispatcher | **Contain everything and exit 0.** Malformed input, unknown action, storage failure, provider failure, or unexpected exception is logged and suppressed. Hook stdout is reserved for the one recall JSON object. |
| Detached flush worker | Runs one handoff, prints one JSON result line to `flush-worker.log`, and either finishes the `.running` file or renames it back to `.json` for recovery. Corrupt/no-session handoffs are terminally discarded with a single line. |
| MCP server | Tool validation/provider errors become MCP tool results with `isError: true`; never emit tracebacks. `handle_request` catches `ToolInputError` and general exceptions and still returns a result. Audit failures are swallowed. |
| Configuration | Parsing/coercion problems produce warnings and fall back; loaded domain/enum violations raise `ConfigError` from `load_config`; entry points that must not crash use `load_config_safe`, which degrades to defaults and records a warning. |
| Read-only diagnostics (`status`, `doctor`) | Non-raising. Missing/corrupt files yield `exists: false` or an `error` field in the report; doctor reports remediation instead of throwing. |
| Provider/LLM operations | Classify failures with `llm_provider.map_error` into reason codes; return status/error dicts from capture, MCP, Dream, and worker paths. Do not leak SDK tracebacks to the agent. |
| Dream writes | Refuse unsafe mutation when validation, CAS, locks, snapshots, or journal checks fail. Partial/aborted operations are journaled and recoverable; errors produce `PARTIAL`/`FAILED` statuses rather than silent success. |
| Destructive tooling | `gc` refuses unless `dream.allow_hard_delete` is enabled (`GcDisabled`); migration requires approval/inventory and an idle capture guard; repo forget records tombstones. |

### 10.2 Exception classes and reason codes

| Exception | Module | Meaning / handling |
|---|---|---|
| `ConfigError(ValueError)` | `config.py` | Domain/enum/range violation in loaded config. Hook/entry points use `load_config_safe`; CLI/tests may catch it. |
| `LocalSwapError(RuntimeError)` | `local_swap.py` | Missing config/factory, invalid `mem0_factory`, or required upstream symbol missing from vendored `memory_core`. Fail loudly so upstream drift is visible. |
| `LLMProviderError(RuntimeError)` | `llm_provider.py` | Provider config/auth/runtime failure with `.reason`; used by provider selection, config build, and doctor; Dream's `ProviderError` subclasses it. |
| `StructuredOutputError(RuntimeError)` | `dream/llm.py` | LLM returned invalid/non-structured output or token budget is exhausted; `_Runner.call` records it and marks run partial. |
| `LockTimeout(TimeoutError)` | `locks.py` | Could not acquire a file lock before timeout. Callers decide whether to retry (`payload_ops` returns `lock-timeout`, Dream commit retries lock acquisition up to 3 times). |
| `ToolInputError(ValueError)` | `conversation_mcp.py` | Invalid MCP tool name/arguments; converted to `isError: true` tool result. |
| `Stage1TimeoutError(RuntimeError)` | `dream/collector.py` | Stage 1 exceeded `dream.max_wall_seconds`; `runctl.run` records `FAILED`/`stage1-timeout`. |
| `GcDisabled(RuntimeError)` | `dream/gc.py` | Hard-delete/GC attempted without `dream.allow_hard_delete=true`. |

Reason codes from `llm_provider.map_error`: `llm-provider-missing`, `llm-auth`, `llm-throttled`, `llm-timeout`, `llm-unavailable`, plus `llm-config` from provider/config resolution. `capture` records `add-failed: <reason>: <detail>` in the registry sync log and returns an error status without advancing the transcript cursor, so the handoff can retry.

### 10.3 Result-dictionary conventions

Many adapter operations return structured dicts rather than raising for expected operational failures:

- **Capture**: `parse_flush = {"status": "semantic-succeeded", "memory_count", "memory_ids", "archived_bytes", "duration_ms", "dedupe", "dup_rate"}`, or `{"status": "nothing-to-flush"}`, `{"status": "error", "reason": ...}`, `{"status": "skipped-observer"}`.
- **Flush worker**: prints the capture/flush dict plus `packet_id`, `session_id`, `reason`, `reason_code`, `attempt`, `data_dir`; terminal discard lines use `{"status": "discarded", "reason": ...}`.
- **Payload CAS**: `PatchResult.status` is one of `ok`, `missing`, `cas-conflict`, `lock-timeout`, `error`.
- **MCP tools**: success payloads are JSON-serializable dicts inside `{"content": [{"type": "text", "text": ...}], "isError": false}`; validation failures use `isError: true` and a plain error message.
- **Dream**: statuses listed in section 6.5 and section 14 (`PLANNED`, `COMPLETED`, `PARTIAL`, `FAILED`, `DEFERRED_BUSY`, `DEFERRED_RESOURCE`, `CIRCUIT_BREAKER_TRIPPED`, `skipped: ...`). Commit results include `applied`, `aborted`, `write_failures`, `mismatches`.
- **Scheduler**: returns `"installed"`/`"uninstalled"`/`"not-installed"` or an error dict with `status`, `operation`, `platform`, `data_dir`, `error`.
- **Status/doctor**: always return a dictionary (or printable formatted text), with absent components represented explicitly rather than omitted where callers expect fields.

### 10.4 Logging destinations and formats

| Log | Path | Writer / format / retention |
|---|---|---|
| Hook payload log | `<data_dir>\logs\hooks.jsonl` | Dispatcher `log_payload`: one JSON object per action with `action`, `payload_chars`, `console_hwnd`, `ppid`, `payload`, optional `truncated`. Redaction runs on serialized JSON **before** truncation; cap is `hook_log_max_chars` (default 2000). Open failure swallowed. |
| Plugin errors | `<data_dir>\plugin-errors.log` | Dispatcher `_log_failure`, autoschedule `_log_once`, vendored `hook_runner.log_failure`, and core failure logging append `"<time> <Type>: <message>"`-style lines. Failures to write are swallowed. See section 18 for the `status.py` path mismatch. |
| Flush worker log | `<data_dir>\flush-worker.log` | Worker stdout redirected here by `hook_runner._launch_handoff`; one JSON line per worker/result. `llm_provider.doctor` tails the last lines with secret scrubbing. |
| Bridge log | `<data_dir>\logs\bridge.log` | Timestamped text lines for serving/idle/model-warm/lock events. |
| Dream run log | `<shared_dir>\dream\logs\dream.jsonl` | `runctl._write_log`: JSON lines with `at`, `event`, `run_id`, fields; strings recursively redacted and truncated to 300 chars. Rotates to `.1`–`.4` when the file exceeds 10 MB. |
| MCP audit log | Default `C:\temp\logs\mem0\mcp-YYYY-MM-DD.jsonl`; fallback `<data_dir>\logs\mcp\mcp-YYYY-MM-DD.jsonl` | `mcp_audit.record`: one JSON line per `tools/call` and once per `initialize`. Includes `ts`, `epoch_ms`, `kind`, `server`, `tool`, `conn`, `pid`, `cwd`, `status`, optional `rpc_id`, `duration_ms`, `client`, `args`, `result`, `error`. Per-tool allowlists redact/bound strings; `query` is included for search tools, `add_memory` logs `content_chars` + a bounded excerpt, and unrecognized tool names produce no argument summary. `ping`/`tools/list` are not logged. Retention applies only to `mcp-*.jsonl` dated files. |
| Status report | `<data_dir>\reports\...` for conformance runs; stdout for `python -m mem0_adapter status [--paths]` | `status.py` redacts secret-looking keys and inline token patterns; reports file existence/size/mtime and counts. |

Logging conventions for new code:

- Never write diagnostics to stdout from a hook or stdio MCP server. Use `platforms.log_stderr` (which is safe when stderr is `None`) or a file sink that swallows `OSError`.
- Prefer structured JSON lines with a `status`/`event` field for background workers and audit logs; keep messages bounded.
- Redact **before** truncating, so a secret cannot survive as a truncated remnant.
- Do not serialize raw memory text, full prompts, or full API payloads into audit/error logs unless a dedicated debug path is explicitly designed; log lengths, ids, counts, and status codes.
- Avoid logging environment variable values. `resolve_key` warns about missing/malformed key names but never logs the value; `status` reports a source label and `doctor` an auth scheme/key-presence label, never the key.
- Log file writes must not raise into the caller or hold locks; use `try/except OSError` around file I/O as existing sinks do.

### 10.5 Diagnostics in practice

```powershell
$env:PYTHONPATH = "$PWD\adapter;$PWD\adapter\core"
$env:MEM0_CODE_DATA_DIR = "$env:TEMP\mem0-dev-smoke"

& ".\.venv\Scripts\python.exe" -m mem0_adapter status --json
& ".\.venv\Scripts\python.exe" -m mem0_adapter doctor --llm

Get-Content "$env:MEM0_CODE_DATA_DIR\logs\hooks.jsonl" -Tail 5
Get-Content "$env:MEM0_CODE_DATA_DIR\plugin-errors.log" -Tail 20
Get-Content "$env:MEM0_CODE_DATA_DIR\flush-worker.log" -Tail 20
```

Use `status --paths` when the data directory, hook file, or interpreter path is uncertain. Use `doctor` for provider/endpoint/auth-scheme/egress diagnosis; it is designed to run even when the stack is down.

### 10.6 Error-handling review checklist

- Does a hook path avoid raising and always return `0`? Does it keep stdout clean unless returning a hook output object?
- Are operational failures returned as status dicts/enum values rather than uncaught exceptions? Are truly programming/config errors raised loudly instead?
- Are provider failures mapped to reason codes and recorded without advancing a cursor or losing pending work?
- Is a retry bounded and persisted (attempts/handoff/ledger), with stale recovery?
- Could an error message or log line contain a secret, raw credential, or full memory content? Run it through the redaction/bounding convention.
- Does a new destructive path require an explicit enable flag, snapshot/backup, journal, and rollback path?
- Are diagnostics safe on missing/corrupt files and read-only stores?

## 11. Testing framework and test organization

### 11.1 Framework and configuration

The test suite uses **pytest** (`9.2.0` in the repository `.venv`) under Python `3.11.15`. There is no `pytest-asyncio`/`unittest`-specific runner; tests are synchronous and use subprocesses for process-edge behavior. `pytest.ini` sets:

```ini
[pytest]
testpaths = tests
addopts = -q --tb=short
markers =
    unit, integration, smoke, fault, perf, eval, install, security,
    p0, p1, p2, p3, external, windows, slow
```

Marker meanings:

| Marker | Use |
|---|---|
| `unit` | Pure unit tests; no local stack required. |
| `integration` | Local-stack/HTTP/subprocess integration; Qdrant/LLM-dependent tests skip when unavailable; scratch scopes only. |
| `smoke` | End-to-end hook payload/worker tests with isolated env. |
| `fault` | Fault drills (Qdrant/LLM/provider failures). |
| `perf` | Latency/performance budgets. |
| `eval` | Evaluation harness and gates. |
| `install` | Install/uninstall logic checks. |
| `security` | No-cloud/redaction/secret-hygiene checks. |
| `p0`–`p3` | Fix-2026-12-11 acceptance gates. |
| `external` | Depends on the upstream mem0-oss fork; skipped with reason when unavailable. |
| `windows` | Windows-specific behavior (`pythonw`, path semantics). |
| `slow` | Heavy > 5 s tests; excluded from P0 gate. |

`conftest.py` at repository root adds `adapter\` to `sys.path`; individual test modules typically also insert `adapter\core\` so flat vendored imports work. Tests are run from the repository root with `.venv\Scripts\python.exe`.

### 11.2 Suite layout

| Directory | Contents and patterns |
|---|---|
| `tests/unit/` | ~84 modules of pure logic and isolated temporary stores. Shared doubles and fixtures are in `tests/unit/conftest.py`: `FakeQdrantRest` (in-memory payload/vector store with filter semantics), `FakeEmbeddingModel`, `FakeVectorStore`, `FakeMemory`, `FakeSearcher`, `CopilotTranscript`/`ClaudeTranscript` writers, `LockHolder`, `make_cfg`, `sibling_dirs`, `seed_session_row`, `backdate_memory_created`, `ledger_con`, `fake_qdrant`, `fake_memory`. Dream coverage spans `test_dream_plan.py`, `test_dream_runtime_audit.py`, `test_dream_prompts.py`, `test_dream_synthesis.py`, `test_dream_transcripts.py`, `test_dream_commit.py`, `test_dream_commit_recovery_edges.py`, `test_dream_recovery_artifacts.py`, `test_dream_patch5/6/7.py`, `test_dream_resources.py`, `test_dream_scheduler.py`, `test_dream_scale.py`, `test_dream_wiki.py`, `test_dream_isolation.py`, `test_dream_live_fixtures.py`, `test_dream_analyzer.py`. |
| `tests/integration/` | ~14 modules: `test_capture.py` (offline with a `FakeMemory` seam), `test_dispatcher_recall.py`, `test_conversation_mcp_capture.py`, `test_llm_provider_wire.py` (loopback fake server), `test_sync.py`, `test_harness_live.py`, live-stack tests `test_swap_live.py`, `test_recall_live.py`, `test_reinforce_live.py`, `test_dedupe_live.py`, `test_bridge_live.py`, `test_backfill_live.py`, `test_dream_live.py`, and `test_migrate_live.py` (currently unconditionally skipped). |
| `tests/smoke/` | Two test modules (`test_fix_2026_12_11.py`, `test_archive_restore.py`) plus shared `conftest.py`, enforcing the isolation contract: fresh temp `HOME`/`USERPROFILE`, cleared `MEM0_*`/`PLUGIN_OPTION_*`/`CLAUDE_PLUGIN_*` before adapter/core use, `FakeMemory` seams, dispatcher in-process and as subprocess, one worker launch path, and a session-scoped live-write guard that asserts real `~/.mem0`/`.copilot` trees were not modified. Fixtures include `isolated_env`, `cfg`, `default_cfg`, `fake_memory`, `run_hook`, `db` (read-only SQLite query helper), `session_state`, `rendered_hooks`, `wait_flush_line`, `pythonw`, `freeze_clock`, `audit_lines`, `stub_stack`, `live_write_guard`. |
| `tests/fault/` | Fault-injection drills for unavailable services/provider paths. |
| `tests/perf/` | Latency/performance budgets. |
| `tests/eval/` | Eval harness, mini eval, and stage-3 full gate (`test_full_eval_gate.py` skips unless Qdrant + LLM are up and `tests/eval/questions/full50.jsonl` exists; that corpus file is absent in this checkout). |
| `tests/fixtures/` | Copilot/Claude/Codex transcript fixtures, hook payloads, migration legacy points, and `fake_anthropic.py`. |
| `tests/acceptance/` | Host checklists and TDD edge-case notes (Markdown), used for live-host verification rather than pytest collection. |

### 11.3 Non-negotiable isolation rules

New tests must preserve the smoke/unit isolation contract:

1. Use `tmp_path`, `make_cfg`, `isolated_env`, or an explicit temporary `MEM0_CODE_DATA_DIR`. Never point tests at the live `%USERPROFILE%\.mem0`, `.copilot`, or the real stack data store.
2. Use `FakeMemory`/monkeypatch seams instead of real extraction calls. Patch both `llm_provider.memory` and `local_swap.memory` when testing extraction (and clear `local_swap._MEMORY_SINGLETON` when swapping a singleton).
3. Patch `hook_runner._launch_handoff` for in-process dispatcher tests that should not spawn a worker; use `run_hook` subprocess tests for launch/exit-code/stdout behavior.
4. Keep tests deterministic: use fixed timestamps/`freeze_clock`, temporary files, and bounded waits. Do not depend on wall-clock sleeps except bounded timeout tests.
5. Clear module-level caches when they affect test isolation (for example `tests/smoke/conftest.py` clears `autoschedule._logged` and `_probe_cache` before tests).
6. Do not silently weaken or skip a failing test; document known environment failures in [TESTING_GUIDE.md](TESTING_GUIDE.md) and keep new failures visible.

### 11.4 Test patterns used in this repository

**Configuration/fixture pattern** (`tests/unit/conftest.py` provides `make_cfg`):

```python
def test_my_setting_default_and_override(make_cfg):
    cfg = make_cfg()
    assert cfg.my_setting == "expected-default"

    cfg2 = make_cfg(env={"MEM0_CODE_MY_SETTING": "other"})
    assert cfg2.my_setting == "other"
```

If the setting is nested, remember environment overrides only map **top-level** `DEFAULTS` keys; test nested configuration through `config_json={...}` or direct `Config` construction as the existing config tests do.

**Process-edge smoke pattern** (`run_hook` fixture):

```python
def test_my_hook_exits_zero_and_keeps_stdout_clean(run_hook, cfg):
    result = run_hook(
        "user-prompt",
        {"session_id": "s1", "cwd": str(cfg.data_dir), "prompt": "short"},
        data_dir=cfg.data_dir,
    )
    assert result.returncode == 0
```

Check `result.stdout`/`result.stderr` for protocol purity, then inspect `cfg.data_dir` logs/DBs with the read-only `db` fixture. Use `wait_flush_line`/`wait_worker` when a test intentionally exercises the real detached worker.

**Fake-Qdrant / dream-collaborator pattern** (see `tests/unit/test_dream_patch7.py`):

```python
def test_new_stage_with_injected_collaborators(make_cfg, monkeypatch):
    from mem0_adapter.dream import resources, quiescence, runctl

    monkeypatch.setattr(resources, "apply_process_limits", lambda _cfg: None)
    monkeypatch.setattr(resources, "check", lambda _cfg: None)
    monkeypatch.setattr(quiescence, "check", lambda *args, **kwargs: None)

    result = runctl.run(
        make_cfg(),
        force=True,
        mode="plan",
        no_llm=True,
        qdrant=FakeQdrantRest(),
        collector=FakeCollector,
        pipeline=FakePipeline,
    )
    assert result["status"] == "PLANNED"
```

**MCP pure-handler pattern**: construct `ConversationContext(cfg, federate=False)`, call `conversation_mcp.handle_request(...)`, assert `isError`/payload, close the context in `finally`. Use a temp `mcp_log_dir` or inject `audit=` when asserting audit behavior.

**Subprocess/pure-import pattern**: when verifying import weight or telemetry guards, run a fresh interpreter with `subprocess.run([sys.executable, "-c", ...])` and a clean environment (see `test_dream_patch7.py` telemetry tests and `test_dispatcher.py` fastembed-import test).

### 11.5 Running tests and gates

```powershell
# Targeted iteration
& ".\.venv\Scripts\python.exe" -m pytest tests\unit\test_config.py -q
& ".\.venv\Scripts\python.exe" -m pytest tests\unit\test_dream_patch7.py -q
& ".\.venv\Scripts\python.exe" -m pytest tests\smoke -q
& ".\.venv\Scripts\python.exe" -m pytest tests\integration -q

# Whole unit suite (expect the known environment-specific failures documented in TESTING_GUIDE.md)
& ".\.venv\Scripts\python.exe" -m pytest tests\unit -q --tb=short

# Conformance gate groups
& ".\.venv\Scripts\python.exe" scripts\run_conformance.py --group install --data-dir "$env:TEMP\mem0-conformance"
& ".\.venv\Scripts\python.exe" scripts\run_conformance.py --group smoke --data-dir "$env:TEMP\mem0-conformance"

# Vendoring/no-cloud checks relevant to adapter/core and URL changes
& ".\.venv\Scripts\python.exe" scripts\sync_core.py --check
& ".\.venv\Scripts\python.exe" scripts\sync_core.py --audit
```

### 11.6 Known test-environment issues and skips

From the current test suite and [TESTING_GUIDE.md](TESTING_GUIDE.md):

- `tests/unit/test_mcp_audit.py::test_two_writers_no_interleaving` can fail under full-suite load and passes in isolation.
- `tests/unit/test_no_cloud_runtime.py::test_net_03_patched_memory_core_makes_no_cloud_request_with_key_set` reflects a known environment/test-setup failure unrelated to runtime behavior.
- `tests/unit/test_vendoring.py::test_ven_02_patch_block_appended_exactly_once` rewrites `adapter/core` in place; deselect it during normal local runs.
- `tests/integration/test_migrate_live.py` is unconditionally skipped in this checkout.
- `tests/eval/test_full_eval_gate.py` skips when the local LLM (`:3030`), Qdrant (`:6333`), or `tests/eval/questions/full50.jsonl` is absent.
- Qdrant/LLM integration tests skip on loopback service unavailability; `pythonw`-dependent smoke tests skip when `pythonw.exe` is not next to the test interpreter.

Run the exact failing test alone before assuming a regression; check whether an environment skip or full-suite contention explains it. Never hide new failures by adding broad skip markers.

### 11.7 Test design rules for changes

- Add a few focused cases that **fail before** the change and pass after; cover the changed edge cases, not arbitrary coverage targets.
- Prefer the nearest existing test module; add `tests/unit/test_<module>.py` for a new module and `tests/integration/` or `tests/smoke/` only when the behavior needs the real stack, process edge, or hook payload isolation.
- Assert observable contracts: return statuses/reason codes, database rows, Qdrant payload changes/CAS outcomes, handoff files, log fields, stdout purity, exit codes, and absence of writes on failure.
- Do not test constants, trivial accessors, or restate implementation internals. Test behavior, edge cases, and failure containment.
- For changes touching hooks/installer/network/Dream, run the relevant conformance group and `sync_core.py --audit`/`--check` when applicable.

## 12. How to add a new module

### 12.1 There is no plugin-discovery layer

There is no auto-discovery/plugin registry that scans `adapter/mem0_adapter` and registers modules. Modules are wired explicitly at their call sites:

- CLI verbs are listed in `mem0_adapter/__main__.py` `_VERBS`.
- Dream subcommands are listed in `dream/cli.py`.
- Transcript parsers are listed in `parsers/__init__.py` `PARSERS`.
- MCP tools are listed in `conversation_mcp.TOOL_DEFS` and `_dispatch`.
- Harness targets are listed in `install.HARNESS_TARGETS` and `harnesses.PROFILES`.
- Dream stages are called explicitly from `dream/runtime.execute` (Stage 2–8) and `dream/runctl.run` (lifecycle/commit).

Adding a module therefore means creating the file, importing/calling it from the right existing seam, adding configuration if needed, adding tests, and updating documentation.

### 12.2 Choose the location

| Kind of code | Put it in | Notes |
|---|---|---|
| Cross-cutting adapter capability | `adapter/mem0_adapter/<name>.py` | Standard library first; lazy-import heavy/stacks SDKs. |
| Dream-only stage/helper | `adapter/mem0_adapter/dream/<name>.py` | Follow read-only collector / proposal / validator / journal conventions. |
| Transcript format parser | `adapter/mem0_adapter/parsers/<name>.py` | Export `PARSER_ID`, `PARSER_VERSION`, `parse(...)`; register in `parsers/__init__.py`. |
| External tooling / install driver / vendor pipeline | `scripts/` | Keep decisions testable in Python (`install.py`, etc.) and PowerShell drivers thin. |
| Vendored core change | **Never** `adapter/core/*.py` | Change `scripts/sync_core.py` patch tables, regenerate, review drift. |
| Tests | `tests/unit/test_<name>.py`, or nearest existing suite | Use existing fixtures/doubles and isolation rules. |

### 12.3 Module shape and bootstrap pattern

Package modules rely on `adapter\` being on `sys.path` (tests/entry points do this). A file that may be launched **directly by path** (hook, bridge, MCP server, scheduled script) must bootstrap `adapter\` and `adapter\core\` before importing adapter/core modules, and must disable telemetry before any mem0 import.

Pattern from `conversation_mcp.py` / `dispatcher.py`:

```python
#!/usr/bin/env python3
"""One-line purpose and design reference (DESIGN §...)."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

_HERE = Path(__file__).resolve().parent
for _p in (_HERE.parent, _HERE.parent / "core"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from mem0_adapter import platforms

platforms.disable_mem0_telemetry()  # before any mem0 import


def run(cfg, *, dry_run: bool = False) -> dict[str, Any]:
    """Pure-ish operation returning a structured result (no SystemExit)."""
    return {"status": "ok", "dry_run": dry_run}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="mem0-adapter-my-verb")
    parser.add_argument("--data-dir")
    parser.add_argument("--json", action="store_true")
    ns = parser.parse_args(argv)
    from mem0_adapter.config import load_config_safe

    cfg = load_config_safe(data_dir=ns.data_dir) if ns.data_dir else load_config_safe()
    result = run(cfg)
    if ns.json:
        platforms.log_stdout(__import__("json").dumps(result, default=str))
    else:
        platforms.log_stdout(str(result))
    return 0 if result.get("status") != "error" else 1


if __name__ == "__main__":
    raise SystemExit(main())
```

This is a pattern sketch, not a registration API. Adapt it to the actual module; in particular, do not put `platforms.disable_mem0_telemetry()` at module level if the module is imported by the lightweight hook path unnecessarily — call it in the entry point/package path where mem0 could be imported, matching the existing entry point convention.

### 12.4 Wiring checklist

1. **Entry point**: add a verb in `__main__._VERBS` (`{"verb": ("mem0_adapter.module", "main")}`) and/or a Dream subcommand in `dream/cli.py`. CLI mains take `argv` and return an integer exit code; they must not import heavy modules at module import time.
2. **Import direction**: import sibling adapter modules at function scope if a cycle would result; import vendored core lazily or ensure the bootstrap added `adapter\core`. Never make `dispatcher` import `fastembed`, `mem0`, or network SDKs transitively on the short-prompt path.
3. **Configuration**: add defaults to `config.DEFAULTS`, expose consumer attributes in `Config.__init__` (or access via `cfg.get`), validate in `_validate`/section validator, and update [CONFIGURATION_REFERENCE.md](CONFIGURATION_REFERENCE.md). Do not add a validated-but-unused knob unless a consumer exists.
4. **Failure containment**: return structured results for expected operational failures; catch/log inside hooks; never print diagnostics to hook stdout; keep read-only diagnostics non-raising.
5. **Storage**: if the module writes, identify the owner store/lock/journal. Do not add a new SQLite file or Qdrant write path without migration, locking, backup/recovery, and tests.
6. **Network/security**: loopback-only defaults; egress requires explicit config; dynamic URL building for vendor defaults to pass the no-cloud audit; redact before egress/logging.
7. **Tests**: add focused unit tests using `make_cfg`/temporary dirs; add a subprocess test if the module has a direct-launch entry point; test failure paths and exit codes.
8. **Documentation**: add the module to [ARCHITECTURE.md](ARCHITECTURE.md) module/component listings, update [API_REFERENCE.md](API_REFERENCE.md) for CLI/MCP/API changes, [SECURITY.md](SECURITY.md) for boundary changes, and [CHANGELOG.md](../CHANGELOG.md) for user-visible behavior.

## 13. How to add a new memory-processing capability

“Memory-processing capability” can mean a capture-time pass, a synchronous MCP tool, a recall/ranking change, an offline Dream stage, or a backfill/import feature. Choose the execution boundary first; adding a hidden hook-time pass or direct Qdrant write is usually the wrong choice.

### 13.1 Decision guide

| Capability shape | Execution boundary | Main seam |
|---|---|---|
| Process newly captured memories after `mem.add()` | Detached flush worker → `capture.capture_session` step 8 | Add a best-effort post-pass near `reinforce`/`dedupe`; follow error containment and ledger/provenance rules. |
| Explicit user/agent read or write | Conversation MCP (`conversation_mcp.py`) | Add a `TOOL_DEFS` entry + `call_*` handler; reuse `ConversationContext`, `session_context`, redaction, archive sync, provenance/tombstones, and audit. |
| Change how recall finds/ranks/formats memories | Hook `user-prompt` recall or MCP `memory_search` | `recall.py` scoring/formatting + `local_swap.local_search_memories` + `scoping.py` filters; update `FakeSearcher`/tests. |
| Periodic/offline maintenance, dedupe/consolidation across sessions | Dream worker | Add/change a stage or validation rule in `dream/` (see section 14). |
| Import existing transcripts or migrate identities | Backfill/migration CLI | `backfill.py` / `migrate.py` with parser/registry/batch/approval/backup handling. |

### 13.2 Capture-time post-pass recipe

The capture pipeline is `capture.capture_session(...)`. Its post-success order (after all batches added, provenance linked, and cursor advanced) is:

1. `reinforce.run_pass` when `reinforce.enabled` (capture-time reinforcement; may archive new duplicates and write encounters/edges).
2. `reinforce.observe_recalls` (recall-observed refresh, skipping reinforced ids).
3. `dedupe.run_post_pass` over `active_new_memories` (legacy similarity bands: mark below merge band, merge/tombstone at high band).
4. `_dream_after_capture(cfg, n_active)` (increments volume counter and may spawn idle Dream).

To add a new best-effort post-pass:

1. **Implement it in its own module** under `adapter/mem0_adapter/` (for example `my_pass.py`), accepting explicit dependencies (`cfg`, `new_memories`, `registry`, `searcher`, `ledger`, etc.). Keep it deterministic and idempotent; read existing points before patching; use `payload_ops`/Qdrant locks for writes, `Registry` for provenance, and `Ledger` for lifecycle state.
2. **Call it from `capture.capture_session`** after provenance/cursor are committed and before `_dream_after_capture`. Follow the optional-pass pattern: skip when there are no active new memories; catch and log errors so a best-effort enrichment cannot turn a successful extraction into a lost cursor. Example sketch:

   ```python
   # Inside capture_session, after dedupe_stats is computed and before _dream_after_capture:
   try:
       from mem0_adapter import my_pass

       my_stats = my_pass.run(
           cfg,
           new_memories=active_new_memories,
           registry=registry,
           searcher=local_swap.searcher(cfg),
           mem=mem,
           user_id=cfg.user_id,
           project_id=getattr(repo, "project_id", None) if repo else None,
       )
   except Exception as exc:  # containment matches reinforce/dedupe
       _log(f"my pass failed for {session_id}: {exc}")
       my_stats = {"status": "error"}
   ```

   This is a sketch: there is no automatic post-pass registry. If the pass must be transactional with extraction, change the cursor/return-path handling deliberately and test failure/retry behavior.
3. **Metadata/payload**: capture-time fields belong in `capture.build_metadata`; manual memory fields belong in `conversation_mcp.call_memory_add`. Identity keys must stay out of metadata. Add an index in `qdrant_rest.ensure_payload_indexes` if the field is filtered.
4. **Provenance/lifecycle**: add methods/columns to `provenance.Registry` and/or `ledger.Ledger` using additive migrations; use `dream_journal` only for Dream transactional writes, not ad-hoc capture patches. Record duplicates via `tombstones`/`dup_marks` or `memory_state` as appropriate; never silently drop a memory reference.
5. **Tests**: cover successful enrichment, no-op, duplicate/concurrent write/CAS conflict, lock timeout, failure containment, and retry/idempotence. Use `FakeQdrantRest`/`FakeMemory`/`FakeSearcher` and `make_cfg`; add an integration test with fake memory if the pipeline order changes.
6. **Docs**: update [MEMORY_LIFECYCLE.md](MEMORY_LIFECYCLE.md), [DATA_FLOW.md](DATA_FLOW.md), [DATABASE_SCHEMA.md](DATABASE_SCHEMA.md), and configuration reference if a knob was added.

### 13.3 MCP tool recipe

Use the conversation MCP path when the agent/user needs an explicit read/write capability with provenance.

1. **Schema**: add an entry to `conversation_mcp.TOOL_DEFS` with a clear description, JSON Schema `inputSchema`, explicit bounds, `"additionalProperties": false`, and `annotations` (`readOnlyHint`, `idempotentHint`, `openWorldHint`). Never include a `user_id` argument. Candidate names must not conflict with the stack-side `mem0-local` server.
2. **Handler**: write `call_<tool>(ctx, arguments)` using the existing validation helpers:
   ```python
   def call_my_read(ctx, arguments: Any) -> dict[str, Any]:
       args = _as_object(arguments)
       _reject_unknown(args, {"limit"})
       limit = _optional_int(args, "limit", default=10, lo=1, hi=50)
       # Resolve identity from ctx.cfg / ctx.machine_id; never from arguments.
       return {"items": [], "count": 0, "limit": limit}
   ```
3. **Wiring**: add a branch in `_dispatch`. Pass `params` only to tools that need client `_meta` (`memory_search`, `memory_add` currently); `handle_request` already wraps results, converts `ToolInputError`/general errors to `isError`, and records exactly one audit line per `tools/call`.
4. **Behavior for writes**: follow `call_memory_add` / `call_memory_update` / `call_memory_delete`:
   - Resolve/ensure a session with `session_context.ensure_session` (using `cwd` when provided; server-side identity only).
   - Redact before egress/storage (`redact_before_egress`; secret-only for verbatim), strip identity keys from metadata, use `llm_provider.memory(ctx.cfg)`.
   - Wrap inserts with `capture._begin_alias_insert`; sync archive/index; link provenance; record tombstones on delete; attach reopen status where appropriate.
   - Return structured results for provider/tool failures rather than throwing; preserve existing provenance on updates.
5. **Audit**: `mcp_audit` is called automatically. If the new tool needs a useful argument/result summary, update `_ARG_ALLOWLIST`/`summarize_args`/`summarize_result` carefully, keeping values redacted/bounded and never logging raw secrets. Note the existing tool-name mismatch in section 18.
6. **Tests**: success, unknown/out-of-range/missing arguments, unknown tool, provider failure, identity/scope behavior, provenance/tombstone/audit side effects, and absence of `user_id` in `TOOL_DEFS`. Use `ConversationContext(..., federate=False)` and temp stores.
7. **Docs**: update [API_REFERENCE.md](API_REFERENCE.md), [USER_GUIDE.md](USER_GUIDE.md) for user-facing tools, and [SECURITY.md](SECURITY.md) if data exposure changes.

### 13.4 Recall and ranking recipe

The recall path spans pure scoring, storage filters, and orchestration:

- `scoping.build_search_filters(user, repo, scope, run_id)` owns scope/filter shape (top-level `user_id`, `run_id`, project/dir fields; never nested `metadata`).
- `recall.Searcher.search` fetches dense + BM25 candidates from Qdrant REST, calls `score_and_rank`, returns memory dicts. `recall.rank`, `dedupe_same_session`, and `format_recall` shape final ordering/text.
- `local_swap.local_search_memories` orchestrates scope/filter, bridge vs cold retrieval, ranking, same-session dedupe, provenance/reopen enrichment, and operation tracking.
- `trigger.matches`/`should_search`/`should_auto_recall` decide whether the dispatcher calls recall.
- `bridge.bridge_search` returns the same `Searcher.search` result shape; do not let warm and cold paths diverge.

When changing scoring/filters: update both cold `Searcher` and any bridge request/response expectations, update `FakeSearcher` if its contract changes, keep `format_recall` as the single text formatter, and test with synthetic points/metadata in `tests/unit/test_recall.py`, `test_auto_recall.py`, `test_scoping.py`, `test_trigger.py`, and `tests/integration/test_dispatcher_recall.py`. Check that archived memories and Dream artifacts remain excluded per scope/origin rules.

### 13.5 Backfill/import and migration recipe

- Add a source in `backfill.py` (`discover`, source roots, state file, `backfill_session`) using existing parsers/registry/archive paths and `origin="backfill"`. Keep it idempotent/restartable; batch settings live in `cfg.backfill`.
- For identity migration, use `migrate.py` inventory → approval file → idle-capture guard → backup/journal → rehearsal → apply → verification/rollback. Never perform ad-hoc Qdrant payload user-id rewrites; record actions and preserve provenance fields (`agent_id`/`app_id`).
- Tests: `tests/unit/test_backfill.py`, `tests/unit/test_migrate.py`, `tests/integration/test_backfill_live.py` (stack-gated), and existing sync/no-cloud checks.

### 13.6 Cross-cutting requirements for any new capability

- **Deterministic and idempotent**: replaying a hook/worker/MCP call must not duplicate memories or repeat destructive actions; use stable ids/digests, cursor gating, CAS tokens, and dedupe keys.
- **Identity server-side**: never accept `user_id` from tool arguments; `cfg.user_id`/`machine_id` are fixed by config and scope helpers.
- **Provenance first**: additive memories link to `(machine_id, session_id, event_range, text_hash)`; updates preserve original session provenance; deletes/merges record tombstones.
- **Bounded and redacted**: bound text/inputs; redact secrets before egress and logging; never log full prompts/memory content unless explicitly designed.
- **Failure containment**: hooks/listeners must not break the agent; background failures must be observable via status/logs/ledger; provider failures must not advance cursors or lose work.
- **Config and docs**: add defaults, validation, env override behavior where applicable, tests, and documentation. Do not invent an extension point in docs that the code does not implement.

## 14. How to modify Dream functionality

Dream is a multi-stage, journaled pipeline. Read [DREAM_MECHANISM.md](DREAM_MECHANISM.md) for the full stage specification and operator behavior, and [DATA_FLOW.md](DATA_FLOW.md) for the data path. This section maps changes to the actual modules and invariants.

### 14.1 Execution overview

`runctl.run(cfg, ...)` is the single entry point for CLI, scheduled, and idle runs:

1. Validate arguments (`limit_clusters` positive int) and `dream.enabled` unless `force=True`.
2. Acquire `locks.dream_lock(cfg)` (non-blocking); apply process limits.
3. Open/use `ledger.open_ledger(cfg)`.
4. Create `run_id`, evaluate `resources.check` and `quiescence.check`; record `DEFERRED_RESOURCE`/`DEFERRED_BUSY` and return if blocked.
5. Run `committer.reconcile_runs(...)` to recover an interrupted prior run.
6. Insert `dream_runs` row `RUNNING`; start `Heartbeat`.
7. Stage 1: `collector.collect(cfg, ...)` returns a read-only `Snapshot` (points, vectors, provenance, ledger rows, evidence counts, clusters, queues, watermarks, cache).
8. Stages 2–9: `runtime.execute(cfg, snapshot, ...)` runs ordered stage functions, builds proposals/operations, then `validator.validate_batch(...)`, atomic-group rejection, `validator.enforce_antiborges(...)`, and operation materialization.
9. Persist proposals (`_store_proposals`), compute cache statuses (`_cache_statuses`), and finish:
   - circuit breaker → `CIRCUIT_BREAKER_TRIPPED`;
   - plan mode (non-orient) → `PLANNED` (no Qdrant writes; only run/proposal ledger bookkeeping);
   - apply mode → `committer.commit_operations(...)` → `commit_core.commit(...)`; status `COMPLETED`/`PARTIAL`, checkpoint + counter reset, cluster cache persistence for complete clusters on completed and partial LLM applies.
10. Write `dream.jsonl` events and remove run temp dir; return summary dict.

`runtime.execute` ordered stages in the current implementation:

```
_screen_deterministic, _refresh_stale, _verification, _recall_verification,
_duplicates, _triage, _consolidation, _reflection, _synthesis, _procedures,
_categories, _orientation, _decay, _wiki
```

`orient_only` short-circuits to `_orientation(run, orient_only=True)`, then validation/publication behavior intended for index-only runs.

### 14.2 Where to make changes

| Change | Primary files / functions | Required companions |
|---|---|---|
| Add or alter a stage’s proposals | `dream/runtime.py` (`_Runner.add`, stage function, `execute` call order) | Add/adjust prompt key, Pydantic model, validator rules, operation shapes, journal/rollback, tests, docs. |
| Add/change an LLM task/prompt | `dream/prompts.py` (`TEMPLATES`, `PROMPT_VERSION`, `system_prompt`, `build_user_message`), `dream/models.py` | Update `runtime._Runner.call(...)` call site and `prompt_key`; map stage tier in `dream/llm.tier_for_stage` if needed; adjust `dream.stage_budget_share` and `dream.stage_output_tokens` defaults/validation; update prompt/runtime tests. Use the shared pipeline/prompt/cache-key constants; see section 18. |
| Change structured LLM transport/ladder/budget | `dream/llm.py` (`Endpoint`, `resolve_endpoint`, `StructuredLLM`, `TokenBudget`, request helpers) | Keep redaction-before-egress, reasoning/temperature handling, usage accounting; add wire/loopback tests and budget tests. |
| Add/change deterministic analysis helper | `dream/encounters.py`, `dream/consolidator.py`, `dream/reflector.py`, `dream/orienter.py`, `dream/transcripts.py`, `adapter/mem0_adapter/entities.py` | Keep deterministic and read-only; add unit tests with fixed data. |
| Add/alter validation rule / cap | `dream/validator.py` (`validate_proposal`, `validate_batch`, `check_blast_radius`, `enforce_antiborges`, rule helpers) | Add reject-rule tests, ensure atomic groups/CAS/anti-Borges cannot be bypassed; update rejection docs/status reporting. |
| Change commit/journal/rollback | `dream/commit_core.py`, `dream/committer.py`, `dream/rollback.py` | Preserve snapshot/backup → journal → CAS/locked apply → readback → reconcile/rollback ordering; test crash/partial-write recovery and rollback. |
| Add/change ledger fields/tables | `ledger.py` DDL/`STATE_COLUMNS`, `dream/commit_core.py` images/queries, `dream/runtime.py` state helpers | Additive migration; update `dream_journal` images, artifact/lineage writers, collector queries, status summary, tests; update [DATABASE_SCHEMA.md](DATABASE_SCHEMA.md). |
| Add/change run config knobs | `config.DEFAULTS["dream"]`, `_validate_dream`, `Config.__init__`, `dream_config_warnings` | Ensure a consumer exists; update [CONFIGURATION_REFERENCE.md](CONFIGURATION_REFERENCE.md) and tests. `dream.max_cluster_size` and `dream.max_cluster_prompt_tokens` are enforced by collector splitting. |
| Change scheduler/CLI | `dream/cli.py`, `dream/scheduler.py`, `dream/runctl.py` (`idle_run_command`, `maybe_spawn_idle_run`) | Keep CLI exit semantics and OS command generation checked; add CLI/scheduler tests; update [DREAM_MECHANISM.md](DREAM_MECHANISM.md)/[DEPLOYMENT_OPERATIONS.md](DEPLOYMENT_OPERATIONS.md). |
| Change recovery/GC/wiki | `dream/committer.py`, `dream/commit_core.py`, `dream/gc.py`, `dream/wiki.py`, `orientation.py` | Preserve rollback/idempotence and deletion propagation; test recovery, retention, citations/links. |

### 14.3 Dream safety invariants (do not bypass)

1. **Collector is read-only.** `dream/collector.py` reads Qdrant, registries, ledger, evidence, and transcripts; it must not write to them. The collector must remain dependency-injectable for tests and tolerate missing optional services where intended.
2. **Plan mode writes no Qdrant data.** Plan mode may write run/proposal ledger bookkeeping; `_persist_cluster_cache` and `_persist_run_memos` are skipped for plan mode, `no_llm`, orient-only, and non-`COMPLETED` runs for memos. Only `COMPLETED` apply runs with LLM enabled persist fresh Stage 4 memos. Complete clusters may receive cache rows on partial applies; incomplete clusters and clusters whose submitted cluster-scoped proposal did not apply or has a mapped readback mismatch are not cached. Final cache/memo writes share the run-status transaction so failed finalization leaves no new rows. `--orient-only` is the deliberate exception for publishing the orientation index.
3. **All mutations are proposals first.** Stage functions call `_Runner.add(...)`; validation decides `VALIDATED`/`REJECTED`; only validated proposals become operations. Corrective text/citations must be grounded, cited, and bounded by `validator.py`.
4. **Atomic groups and CAS.** Correction/consolidation insert-plus-archive operations share `atomic_group`; one rejected member rejects the group. Operations carry `expected_tokens` from the snapshot; `commit_core` checks CAS under the Qdrant write lock and aborts/rejects rather than overwriting concurrent changes unless explicitly `cas_exempt` (orient-only behavior).
5. **Journal before/with apply, and rollback inverse.** `commit_core` snapshots Qdrant and backs up the ledger, prepares and journals operations, applies in batches under locks, rolls back partially applied writes on error, reconciles/readbacks, and records outcome. Any new operation type or ledger mutation needs a journal image, inverse/rollback support (`rollback.invert_fields`/`_rollback_applied_operation`), and recovery tests.
6. **Bounds and safety valves.** Respect mutation caps (`max_mutations_per_run`, `max_decay_mutations_per_run`, `max_label_mutations_per_run`, `max_archive_fraction`), blast-radius breaker (`CIRCUIT_BREAKER_TRIPPED`), Anti-Borges ratio (`enforce_antiborges`), token budgets and per-prompt output caps (`TokenBudget`, `stage_output_tokens`), fresh-only Stage 5/6 call caps, wall-clock limits (`max_wall_seconds`), and per-run verification limits. Adding a stage must not route around `runctl.run` lock/guards or directly call commit.
7. **Prompt injection boundary.** Prompt templates use `system_prompt` + `build_user_message` with `<untrusted_memory_records>`/`INERT_RULE`; records are filtered of `secret`/`api_key`/`token` keys. Do not insert raw untrusted text into system instructions without preserving the inert-data framing.
8. **No whole-run automatic retry.** `runctl.run` records `FAILED`/`PARTIAL`; a next invocation performs recovery through `committer.reconcile_runs`. Do not add a hidden retry loop that repeats a whole run without lock/guard/idempotency accounting.
9. **No Dream MCP control tools.** `conversation_mcp` does not expose Dream run/rollback controls; wiki read/list tools are only exposed when `dream.wiki_enabled` is true. Do not assume a Dream MCP API exists.

### 14.4 TDD workflow for Dream changes

1. Start with a failing unit test using `make_cfg`, `FakeQdrantRest`, seeded registry/ledger rows, and injected `collector`/`pipeline`/`committer`/`llm_factory`/`memory_factory` as appropriate.
2. Validate deterministic stages without LLM calls (`no_llm=True`) first; then add a focused prompt/schema test for LLM stages.
3. Add validation tests for both accepted and rejected cases (rule number/reason), including atomic group/CAS/blast-radius/Anti-Borges interactions.
4. For commit/rollback changes, test:
   - journal rows and `dream_runs` outcome;
   - partial write failure/rollback and recovery of an interrupted run;
   - CAS conflict/abort and idempotent re-run;
   - snapshot/ledger backup cleanup and cluster-cache/memo behavior.
5. Run the focused Dream tests first, then `tests\unit\test_dream_*.py`, then the relevant conformance group and `scripts/run_conformance.py --group smoke` if hook/capture interaction changed.

## 15. How to add a new integration

“Integration” in this repository means either a new coding-agent host (harness) or a new external provider/service (LLM endpoint, storage API, etc.). The code has explicit seams for these, but no dynamic plugin API. The sections below list the actual files to change and the contracts to preserve.

### 15.1 Adding a new harness / coding-agent host

A harness integration touches identity, transcript parsing, hook rendering, MCP registration, capture context, and reopen behavior. Trace the existing `vscode`, `copilot-cli`, `claude-code`, and `codex` implementations as templates.

| Surface | Files / symbols to change | What to implement |
|---|---|---|
| Harness profile | `adapter/mem0_adapter/harnesses.py` (`HarnessProfile`, `PROFILES`, `HARNESS_ALIASES`, `detect`) | Add a profile with `name`, `host`, `source_agent`, `dialect` (`copilot`/`local`), `data_dir_name`, `resume` metadata, and `transcript_format`; add env-marker detection in `detect` if needed. A profile may change source/host/parser, **never `user_id`**. |
| Config host mapping | `config.HOST_FOR_SOURCE_AGENT`; `DEFAULTS["source_agent"]` defaults | Add source-agent → host mapping; ensure `resolved host`/`source_agent` follow the existing config-wins-over-profile rule in `dispatcher.main`. |
| Transcript location | `adapter/mem0_adapter/transcript.py` (`TRANSCRIPT_KINDS`, `resolve` order, exclusion rules) | Add the new store path/kind and candidate order; exclude observer/subagent transcripts; ensure resolution returns `TranscriptRef(path, kind, session_id)` and never raises on hostile paths. |
| Parser | `adapter/mem0_adapter/parsers/<name>.py`, `parsers/__init__.py` (`PARSERS`, `BACKFILL_ONLY`, `get_parser`, `resolve_parser`) | Export `PARSER_ID`, `PARSER_VERSION`, `parse(path_or_dir, start_offset)` returning `ParsedSession` with typed `Record`s; support incremental byte offsets and malformed-line tolerance. Register in `PARSERS`; add to `BACKFILL_ONLY` if it must never run live. Add fixtures under `tests/fixtures/`. |
| Payload dialect | `adapter/mem0_adapter/payload.py` (`CAMEL_TO_SNAKE`) | Add any new camelCase aliases the host sends; keep canonicalization additive and snake_case-wins. Add to `tests/unit/test_payload.py`. |
| Capture context | `dispatcher.build_capture_context`, `capture.live_source_agent`, `capture.resolve_host` | Ensure parser/format/source/host/repo snapshot travel to the detached worker; unknown parser host must fall back to configured host rather than fabricating. |
| MCP session correlation | `adapter/mem0_adapter/session_context.py` (`ENV_SESSION_KEYS`, `META_SESSION_KEYS`, `CODEX_META_KEY`) | Add env var/meta keys the host sends for active-session inference; preserve precedence (env → request `_meta` → evidence → manual) and ambiguity handling. |
| Installer targets | `adapter/mem0_adapter/install.py` (`HARNESS_TARGETS`, `harness_targets`, hook renderers/merge functions, MCP registration, surface apply/restore, `scripts/install.ps1`/`uninstall.ps1`) | Add target paths and render/merge/remove logic for hooks/settings/TOML/MCP/instructions; wire CLI subcommands and PowerShell parameter validation; keep uninstall round-trip safe and idempotent. |
| Reopen/resume | `scoping.resume_command`, `scoping.VERIFIED_RESUME_HOSTS`, `reopen.status_for`, `viewer.render*` | Only add a resume command after verifying it on the real host; update `command_verified` list and UI steps if needed. Archive Markdown rendering must remain the guaranteed fallback. |
| Tests | `test_harnesses.py`, `test_parsers.py`, `test_transcript_resolve.py`, `test_hooks_render.py`, `test_install_harnesses.py`, `test_install_driver_contract.py`, `tests/smoke/...`, `tests/fixtures/hooks/` | Cover profile/detection, parser incremental offsets/malformed lines, transcript resolution order, rendered hook actions/timeouts, MCP registration/removal, reopen contract, and a real subprocess hook payload test. Add acceptance checklist notes under `tests/acceptance/` if live-host verification is required. |
| Documentation | [ARCHITECTURE.md](ARCHITECTURE.md), [DATA_FLOW.md](DATA_FLOW.md), [API_REFERENCE.md](API_REFERENCE.md), [CONFIGURATION_REFERENCE.md](CONFIGURATION_REFERENCE.md), [SECURITY.md](SECURITY.md), [TROUBLESHOOTING.md](TROUBLESHOOTING.md), [CHANGELOG.md](../CHANGELOG.md) | Document new hook events/payloads, transcript layout, install targets, and any host-specific reopen/session behavior. |

Installation contract to preserve: `install.py` is the testable core; PowerShell drivers delegate decisions to it. Every managed hook/MCP/config block must be idempotently mergeable and removable, and `uninstall()`/`restore_memory_surface()` must not remove user-owned entries outside the managed block.

### 15.2 Adding a new LLM provider or wire dialect

The provider switch points are explicit in code; there is no provider registration API. To add a provider (or a new gateway dialect/endpoint shape), update all of these together:

1. **Config validation**: add the provider name to `config.LLM_PROVIDERS`; extend `_validate_llm`/`_validate_llm_smart` for required fields, endpoint URL rules, sampling/timeout constraints, and egress rules. Preserve “non-loopback requires `allow_cloud_egress=true`” and Bedrock-specific rules.
2. **Selection and dialect**: extend `llm_provider.select_provider` and `llm_provider.DIALECT_RULES`/`select_dialect`; adjust `normalize_base_url` for route trimming/appending expectations of the new SDK. Keep URL-route-based selection (never host-based except documented vendor defaults).
3. **Key resolution**: extend `resolve_key`/`_keyring_key` and `MISSING_DEPS`; preserve order literal → env-var name → keyring → sentinel and never log values. Ensure `api_key_env` remains a variable name validated by `API_KEY_ENV_RE`.
4. **Client/config build**: extend `build_mem0_config` and `_pin_llm` for SDK-specific headers/sampling/retry/timeout normalization; ensure only `llm` is replaced in the stack template and document that inherited embedder/vector-store endpoints are trusted rather than loopback-enforced. Add provider missing-SDK handling with exact install command.
5. **Dream structured transport**: extend `dream/llm.py` `resolve_endpoint`, request builders (`_openai_request`, `_anthropic_request`, `_bedrock_request`, `_http_json`) and `StructuredLLM` ladder behavior if the provider needs a different structured mode or message format. Preserve pre-egress redaction and budget charging.
6. **Diagnostics/errors**: add `ERROR_SIGNATURES`/`map_error` signatures, `doctor()` fields/probe handling, `REMEDIATION`, and auth/key-presence reporting. `doctor` must remain non-raising and print no secret value.
7. **No-cloud audit**: avoid non-loopback URL string literals under `adapter/`; build vendor default URLs dynamically as `_vendor_default_url` does. Run `scripts/sync_core.py --audit`.
8. **Tests**: `tests/unit/test_config_llm_provider.py`, `test_llm_provider_logic.py`, `test_llm_smart.py`, `tests/integration/test_llm_provider_wire.py` (fake server/loopback), `tests/unit/test_no_cloud.py`/`test_no_cloud_runtime.py`, plus doctor/redaction/error-mapping cases. Add a loopback fake for any new wire dialect.
9. **Docs/ops**: update [CONFIGURATION_REFERENCE.md](CONFIGURATION_REFERENCE.md), [TECHNICAL_GUIDE.md](TECHNICAL_GUIDE.md), [SECURITY.md](SECURITY.md), and [TROUBLESHOOTING.md](TROUBLESHOOTING.md). If a new optional SDK is needed, document its install command and keep it imported lazily from the stack venv.

### 15.3 Adding an external service, storage endpoint, or local daemon integration

For a new external service or storage API (not necessarily an LLM):

1. Implement a dedicated stdlib-first module under `adapter/mem0_adapter/` (for example `my_store.py`) that returns structured results and hides the transport/client. Use lazy imports for optional SDKs and avoid adding dependencies to `adapter/requirements.txt` unless absolutely required and reviewed.
2. Wire configuration through `config.DEFAULTS` + validation (with explicit loopback default and egress gating if non-loopback is possible). Do not hard-code URLs; the no-cloud audit scans string literals under `adapter/`.
3. Preserve identity server-side (`cfg.user_id` / `machine_id`); never accept `user_id` from an MCP tool argument. Redact secrets before egress and before logging.
4. If it writes memory state, integrate with existing stores and locks: `provenance.Registry`, `ledger.Ledger`, `payload_ops`/`locks.qdrant_write_lock`, and Dream journal if applicable. Add schema migrations/backups/rollback rather than side databases.
5. Add failure mapping/result statuses, bounded timeouts/retries, status/doctor visibility, and loopback/fake-server tests. For a daemon, follow `bridge.py` (single-instance lock, loopback bind, idle shutdown, no stdout diagnostics).
6. Update [ARCHITECTURE.md](ARCHITECTURE.md), [DATA_FLOW.md](DATA_FLOW.md), [SECURITY.md](SECURITY.md), [DEPLOYMENT_OPERATIONS.md](DEPLOYMENT_OPERATIONS.md), and [CHANGELOG.md](../CHANGELOG.md) for user-visible/operational changes.

## 16. Common feature requests: where to change

Use this map as a starting point, then verify call sites with code search. Tests listed are typical targets, not an exhaustive list.

| Feature request | Primary code locations | Tests and docs to update |
|---|---|---|
| Add/change a top-level config key | `config.DEFAULTS`, `Config.__init__` explicit attribute (or `cfg.get`), `_validate*`, optional env template behavior | `tests/unit/test_config.py`; [CONFIGURATION_REFERENCE.md](CONFIGURATION_REFERENCE.md), [CHANGELOG.md](../CHANGELOG.md) if user-visible |
| Add/change a nested config block value | `config.DEFAULTS["<block>"]`, `_validate_<block>`, consumer modules | Config tests using `config_json` (env overrides are top-level only); docs |
| Add a hook action/event | `dispatcher.ACTIONS`, `dispatcher.run` branch, `build_capture_context`, install hook render/coverage maps | `test_dispatcher.py`, `test_install*.py`, `test_hooks_render.py`; [API_REFERENCE.md](API_REFERENCE.md), [ARCHITECTURE.md](ARCHITECTURE.md) |
| Add an MCP tool | `conversation_mcp.TOOL_DEFS`, `call_*` handler, `_dispatch`; `mcp_audit` summary allowlist if needed; `session_context` if writes need session correlation | `test_conversation_mcp.py`, `test_mcp_*`, `test_memory_*`, `test_mcp_audit.py`; [API_REFERENCE.md](API_REFERENCE.md), [USER_GUIDE.md](USER_GUIDE.md) |
| Add/alter transcript parser | `parsers/<name>.py`, `parsers/__init__.py` `PARSERS`/`BACKFILL_ONLY`; `transcript.py` resolution/kind; fixtures | `test_parsers.py`, `test_transcript*.py`, `test_normalizer*.py`; [DATA_FLOW.md](DATA_FLOW.md), [ARCHITECTURE.md](ARCHITECTURE.md) |
| Add a new harness/host | Section 15.1: `harnesses.py`, `config.HOST_FOR_SOURCE_AGENT`, `transcript.py`, parser, `session_context.py`, `install.py`, PowerShell drivers, `scoping`/`reopen` | Harness/install/parser/resolve/smoke tests + acceptance checklist; architecture/API/deployment docs |
| Change capture normalization, truncation, or message filtering | `normalizer.py` (`to_messages`, `chunk_messages`, bounds, `_strip_injected`), `capture.capture_session` call order, `config.exclude` | `test_normalizer.py`, `test_normalizer_elision.py`, `test_capture.py`, `test_capture_fidelity.py`; [DATA_FLOW.md](DATA_FLOW.md) |
| Add a capture-time post-pass | Section 13.2: new module called from `capture.capture_session` step 8; metadata via `build_metadata`; provenance/ledger/payload index if needed | New unit tests with `FakeQdrantRest`/`FakeMemory`; `test_capture.py`, `test_capture_fidelity.py`; lifecycle/flow/schema docs |
| Change reinforcement/dedupe bands | `reinforce.py`, `dedupe.py`, `config.DEFAULTS` (`reinforce`, `dedupe*`), capture call order | `test_reinforce.py`, `test_dedupe.py`, `tests/integration/test_dedupe_live.py`; [MEMORY_LIFECYCLE.md](MEMORY_LIFECYCLE.md) |
| Change recall filters/scope/ranking/formatting | `scoping.py`, `recall.py` (`score_and_rank`, `rank`, `dedupe_same_session`, `format_recall`), `local_swap.local_search_memories`, `trigger.py`, `bridge.py` parity | `test_scoping.py`, `test_recall.py`, `test_auto_recall.py`, `test_trigger.py`, `test_bridge.py`, `test_dispatcher_recall.py`; architecture/data-flow docs |
| Add/modify a memory payload or lifecycle field | `capture.build_metadata`, `conversation_mcp.call_memory_add` metadata, `qdrant_rest.ensure_payload_indexes`, `scoping`/recall filters, `provenance`/`ledger` DDL + migrations, Dream state helpers | Schema/migration tests; `test_payload_ops.py`, `test_provenance.py`, `test_ledger.py`, recall/capture tests; [DATABASE_SCHEMA.md](DATABASE_SCHEMA.md), [MEMORY_LIFECYCLE.md](MEMORY_LIFECYCLE.md) |
| Change archive sync/viewer/reopen behavior | `archive.py`, `archive_sync.py`, `archive_index.py`, `viewer.py`, `reopen.py`, `scoping.resume_command`; `dispatcher.stop/session-end` order | `test_archive.py`, `test_archive_sync.py`, `test_viewer.py`, `test_reopen*.py`, smoke archive tests; lifecycle/data-flow/troubleshooting docs |
| Add/change Dream stage, prompt, model, or validation | Section 14.2: `dream/runtime.py`, `prompts.py`, `models.py`, `llm.py`, `validator.py`; update shared prompt/pipeline/cache-key constants | `tests/unit/test_dream_*.py`; [DREAM_MECHANISM.md](DREAM_MECHANISM.md), [DATA_FLOW.md](DATA_FLOW.md) |
| Change Dream commit/rollback/recovery/GC | `dream/commit_core.py`, `committer.py`, `rollback.py`, `gc.py`, `ledger.py`, `runctl.py` | `test_dream_commit*.py`, recovery/patch tests, `test_ledger.py`; [DREAM_MECHANISM.md](DREAM_MECHANISM.md), [DATABASE_SCHEMA.md](DATABASE_SCHEMA.md) |
| Change Dream scheduling/CLI | `dream/cli.py`, `dream/scheduler.py`, `runctl.maybe_spawn_idle_run`/`idle_run_command`, installer task registration | `test_dream_scheduler.py`, CLI tests; [DREAM_MECHANISM.md](DREAM_MECHANISM.md), [DEPLOYMENT_OPERATIONS.md](DEPLOYMENT_OPERATIONS.md) |
| Add a new LLM provider/dialect | Section 15.2: `config.py` LLM constants/validation, `llm_provider.py`, `stack_config.py`, `dream/llm.py` builder, `doctor`/error map | Provider/config/wire/doctor/no-cloud tests; configuration/security/troubleshooting docs |
| Change install/uninstall/MCP registration | `install.py` renderers/merge/register/surface/uninstall, `scripts/install.ps1`, `scripts/uninstall.ps1`; `adapter/hooks/hooks.json.template` | `test_install*.py`, `test_hooks_render.py`, conformance install group; [API_REFERENCE.md](API_REFERENCE.md), [DEPLOYMENT_OPERATIONS.md](DEPLOYMENT_OPERATIONS.md) |
| Change status/doctor/diagnostics | `status.py`, `llm_provider.doctor`/`format_doctor`, `mcp_audit.status_summary`, log path constants | `test_status*.py`, `test_mcp_audit.py`, doctor tests; [TROUBLESHOOTING.md](TROUBLESHOOTING.md), [TECHNICAL_GUIDE.md](TECHNICAL_GUIDE.md) |
| Add a backfill source or migration behavior | `backfill.py` discovery/state, parser/transcript support; `migrate.py` inventory/approval/apply/rollback | `test_backfill.py`, `test_migrate.py`, live stack tests; [TECHNICAL_GUIDE.md](TECHNICAL_GUIDE.md), [DEPLOYMENT_OPERATIONS.md](DEPLOYMENT_OPERATIONS.md) |
| Change redaction/secret hygiene/audit logging | `platforms.py`, `dispatcher.log_payload`, `llm_provider._redact_secrets`/`redact_before_egress`, `mcp_audit`, `dream/runctl._write_log`, `status._redact_*` | `test_secret_hygiene.py`, `test_mcp_audit.py`, `test_no_cloud*.py`, security docs |
| Change deletion/tombstones/orientation propagation | `conversation_mcp.call_memory_delete`, `local_swap._local_forget_repo`, `provenance.tombstone`, `ledger`, `orientation.rewrite_without` | MCP delete/sources tests, provenance/orientation tests; lifecycle/schema/security docs |
| Change vendored core behavior | `scripts/sync_core.py` explicit patch tables/manifest; regenerate `adapter/core`; never hand-edit | `test_vendoring.py`, `sync_core.py --check/--audit`, sync/core tests; [ARCHITECTURE.md](ARCHITECTURE.md), [TECHNICAL_GUIDE.md](TECHNICAL_GUIDE.md) |

## 17. Coding conventions and contribution guidelines

### 17.1 Language and style

- Target **Python 3.11** and use `from __future__ import annotations`. Public functions and non-trivial internal functions carry type hints; dataclasses are used for simple records, Pydantic models for validated LLM output.
- **Standard library first.** Adapter modules should not need third-party packages at import time. If an optional SDK is unavoidable, import it lazily inside the operation, raise/return a clear missing-dependency error, and keep the stack install responsible for the package.
- Avoid adding module-level network/file side effects. Module-level constants and fixtures are fine; reading files/Qdrant/LLM belongs in functions. `adapter/__init__.py` sets `MEM0_TELEMETRY=false`; do not remove or override it.
- Keep the existing module docstring style: one-line purpose plus design authority references where applicable (`DESIGN §...`, `SPEC R-...`, `TC-...`). Use comments to explain non-obvious reasons and invariants, not to restate code.
- Use `platforms.py` helpers for paths/interpreter/logging/no-window subprocess behavior instead of ad-hoc `os.name` or `print()` in hooks. Use `pathlib.Path` and Windows/POSIX-safe path handling.
- No repo-wide formatter/linter configuration is present (no `pyproject.toml`/`ruff`/`black` config verified); match the surrounding style and keep diffs focused.
- Errors should be explicit: raise domain/config errors for programmer/operator mistakes; contain expected hook/provider/storage failures as statuses/logs.

### 17.2 Security, privacy, and local-first invariants

1. **No cloud by default, no telemetry.** Keep `allow_cloud_egress` false by default; non-loopback URLs require explicit opt-in; `platforms.disable_mem0_telemetry()` and package import must run before mem0 imports; no non-loopback URL literals under `adapter/` (static audit).
2. **Loopback-only local services.** Bridge/MCP/Qdrant/LLM defaults bind/connect to `127.0.0.1`/`localhost`/`::1`; do not expose a routable interface.
3. **Identity server-side.** MCP tools never accept `user_id`; config/identity code is the only source. Never let a tool argument or prompt text choose a scope/identity.
4. **Redaction before egress and logging.** Secrets are scrubbed before external requests and log persistence; redact before truncation. Do not log raw credentials, keys, full prompts, or sensitive memory content in audit/error logs.
5. **Read-only depends on read-only access.** `status`, `doctor`, `dream status/inspect`, and `dream plan` must not mutate Qdrant data; use read-only SQLite connections for diagnostics. Plan mode writes only ledger run/proposal bookkeeping, not Qdrant points.
6. **No fabricated reopen.** `reopen.status_for` and `memory_sources` require real registry/archive evidence; never invent a path or resume command. Only verified hosts/resume formats are offered.
7. **Destructive operations require safeguards.** GC requires explicit `dream.allow_hard_delete`; Dream apply requires snapshots/backups/journal and CAS checks; migration requires approval/inventory and idle guard; deletes/merges leave tombstones.

### 17.3 Compatibility and traceability

- Preserve public contracts unless a design/patch document explicitly changes them: hook stdin JSON/stdout JSON/exit 0, action names, MCP tool schemas (`additionalProperties: false`, no `user_id`), CLI verbs, config precedence, SQLite schema compatibility, and `local_swap` required symbols.
- Do not hand-edit `adapter/core/`; update `scripts/sync_core.py` literal patches/manifest and regenerate. Review upstream drift failures; never silently skip a missing literal.
- Older design documents may be superseded by newer patch docs; verify current implementation and the implementation log (`PROGRESS.md`) before relying on a doc. When implementing a design/patch, add/update tests first and update the implementation log as required by the task.
- Keep comments/docstrings/design IDs accurate when behavior changes; stale references mislead future maintainers.
- Update documentation alongside code: configuration keys in [CONFIGURATION_REFERENCE.md](CONFIGURATION_REFERENCE.md), API/CLI/MCP in [API_REFERENCE.md](API_REFERENCE.md), architecture/flow/schema in the corresponding guides, operational behavior in [TECHNICAL_GUIDE.md](TECHNICAL_GUIDE.md)/[DEPLOYMENT_OPERATIONS.md](DEPLOYMENT_OPERATIONS.md), and user-visible changes in [CHANGELOG.md](../CHANGELOG.md).

### 17.4 Contribution workflow checklist

- [ ] Change is scoped to the request and traced to a design/patch or stated issue.
- [ ] Tests were written/updated first for new/fixed behavior, including edge cases and failure containment.
- [ ] Focused tests pass; relevant smoke/integration/conformance group run as needed.
- [ ] `scripts/sync_core.py --check` and `--audit` pass when touching `adapter/core`, providers, network strings, or telemetry.
- [ ] Tests use isolated temp data dirs/fakes and do not touch live `~/.mem0`, `.copilot`, or stack data.
- [ ] No secrets, keys, raw memory content, or sensitive payloads in code/logs/tests/docs/commits.
- [ ] Schema changes have additive migrations, backups/rollback where destructive, and schema/documentation updates.
- [ ] Config/API/CLI/MCP/architecture/relevant docs and CHANGELOG are updated for user-visible changes.
- [ ] No unrelated refactors, generated artifacts, or `.venv`/scratch files committed.

## 18. Implementation notes and known gaps

These are verified characteristics of the current tree that matter when maintaining or extending it. They are documentation notes; this guide does not modify runtime behavior.

1. **`plugin-errors.log` path mismatch in `status.py`.** `status.FILE_SPECS` lists `("plugin_errors", ("logs", "plugin-errors.log"))`, but `dispatcher._log_failure`, `autoschedule._log_once`, and vendored `hook_runner.log_failure` append to `<data_dir>\plugin-errors.log` at the data-dir root. Verify the actual path when diagnosing; the status file entry may report missing for a log that exists at the root.
2. **Dream version constants are shared.** `dream/__init__.py` defines `DREAM_PIPELINE_VERSION = "3.2.0"`, `dream/prompts.py` defines `PROMPT_VERSION = "2"`, and `dream/collector.py` defines `CLUSTER_CACHE_KEY_VERSION = "3"`. Run rows, checkpoints, cluster-key callers, and runtime fallback key calculations use these constants. Changing prompt semantics requires bumping the relevant constant so cache keys and run metadata change consistently.
3. **Dream cluster and memo controls are implemented.** `dream.max_cluster_size` and `dream.max_cluster_prompt_tokens` bound deterministic union-find component splits. `dream_cluster_memos` persists fresh Stage 4 memos for cached reuse; Stages 5/6 process only fresh memos. `dream.stage_output_tokens`, `max_synthesis_calls_per_run`, and `max_procedure_calls_per_run` control per-call output and fresh-only stage call caps.
4. **`dream/analyzer.py` is test-only/legacy in this tree.** It is imported by `tests/unit/test_dream_analyzer.py` but not by `dream/runtime.py` or `dream/runctl.py`; verify before assuming its helpers are part of the live pipeline.
5. **`shadow_alias_swap` has no CLI entry.** `committer.shadow_alias_swap` is implemented and tested (scheduler/alias tests), but `dream/cli.py` exposes only `plan`, `run`, `status`, `inspect`, `rollback`, `restore`, `gc`, `schedule`, and `audit-instructions`. Do not document a CLI flag that does not exist.
6. **No automatic whole-run Dream retry and no Dream MCP control tools.** `runctl.run` records `FAILED`/`PARTIAL`; stale runs are reconciled at the beginning of the next run via `committer.reconcile_runs`. MCP exposes archive/memory tools and optional wiki tools, not Dream run/rollback controls.
7. **Environment overrides cover top-level keys only.** `config._env_overrides` maps `MEM0_CODE_<KEY>`/`PLUGIN_OPTION_<KEY>` only when `<key>` is a top-level key in `DEFAULTS`; unknown env knobs warn and are ignored. Nested blocks such as `llm`, `dream`, `reinforce`, or `archive` must be set in `config.json` (or direct `Config` construction in tests).
8. **MCP audit allowlist uses stack-side tool names for summaries.** `mcp_audit._ARG_ALLOWLIST` and `summarize_args` special-case names such as `add_memory`, `update_memory`, `search_memory`, `list_memories`, while `conversation_mcp` passes `memory_add`, `memory_update`, `memory_search`, `memory_list`, etc. For conversation-side tool names not in the allowlist, the audit line is still written (with status/duration) but the `args` summary may be empty. Also, `conversation_search`/`search_memory` allow the `query` string (redacted then bounded); treat audit files as potentially sensitive and configure `mcp_log_enabled`, `mcp_log_include_args`, and retention accordingly.
9. **Test/corpus gaps.** `tests/integration/test_migrate_live.py` is unconditionally skipped; `tests/eval/questions/full50.jsonl` is absent so the full-eval gate skips; some live tests require operator Qdrant/LLM services. Known environment-specific unit failures are listed in section 11.6 and [TESTING_GUIDE.md](TESTING_GUIDE.md#known-test-environment-issues).
10. **No generic plugin/extension registry.** Adding modules, parsers, harnesses, MCP tools, providers, or Dream stages always requires explicit edits to the maps/call sites described in sections 12–15. Do not describe these as dynamic plugin points.
11. **Direct-provider egress validation gap.** `_validate_llm` rejects a non-loopback `base_url` and Bedrock without `allow_cloud_egress=true`, and `llm_smart`/Dream enforce vendor-cloud checks, but direct `llm.provider=openai`/`anthropic` with an empty `base_url` is not rejected; `build_mem0_config` then leaves the vendor default endpoint in place. `allow_cloud_egress=true` also permits plain HTTP remote URLs. This is recorded in [SECURITY.md](SECURITY.md) and [IMPLEMENTATION_STATUS.md](IMPLEMENTATION_STATUS.md); do not claim a complete local-only network boundary.
12. **Inherited stack template and topology are trusted.** `build_mem0_config` replaces only the `llm` section, and `recall.load_topology` accepts the configured `stack_topology` host/port without a loopback check. If the stack/base template points at remote Qdrant or embeddings, those requests are not gated by the LLM egress setting. Also distinguish the local-swap sentinel `"local-stack"` from the remote SDK sentinel `"not-needed"` when adding providers.
13. **Raw archive/evidence/log surfaces are not uniformly redacted.** See [SECURITY.md](SECURITY.md); do not generalize `redact_before_egress` or `hooks.jsonl` redaction to `plugin-errors.log`, `flush-worker.log`, `logs/bridge.log`, evidence tool payloads, or raw archive bytes.

## 19. Related documents

- [README.md](../README.md) — project overview and quick start.
- [ARCHITECTURE.md](ARCHITECTURE.md) — system architecture, components, process model, and design constraints.
- [DATA_FLOW.md](DATA_FLOW.md) — end-to-end capture, recall, MCP, backfill, migration, and Dream flows with sequence diagrams.
- [DREAM_MECHANISM.md](DREAM_MECHANISM.md) — comprehensive Dream stage/prompt/validation/commit/rollback behavior.
- [DATABASE_SCHEMA.md](DATABASE_SCHEMA.md) — full SQLite schemas, Qdrant payloads, and on-disk layouts.
- [CONFIGURATION_REFERENCE.md](CONFIGURATION_REFERENCE.md) — every configuration key, default, environment override, and validation rule.
- [API_REFERENCE.md](API_REFERENCE.md) — CLI commands, MCP tools, hook contracts, and bridge endpoints.
- [MEMORY_LIFECYCLE.md](MEMORY_LIFECYCLE.md) — memory creation, reinforcement, dedupe, decay, archival, deletion, and restoration.
- [TESTING_GUIDE.md](TESTING_GUIDE.md) — test layout, commands, fixtures, doubles, gates, and known environment issues.
- [SECURITY.md](SECURITY.md) — trust boundaries, local-only enforcement, redaction, secret handling, and destructive-operation safeguards.
- [IMPLEMENTATION_STATUS.md](IMPLEMENTATION_STATUS.md) — source-verified feature matrix, status classification, discrepancy report, and live-verification gaps.

- [TECHNICAL_GUIDE.md](TECHNICAL_GUIDE.md) — support/administrator manual for installation, operations, and diagnostics.
- [DEPLOYMENT_OPERATIONS.md](DEPLOYMENT_OPERATIONS.md) — install, upgrade, scheduling, backup, migration, and uninstall procedures.
- [TROUBLESHOOTING.md](TROUBLESHOOTING.md) — symptom-driven diagnostics and recovery.
- [USER_GUIDE.md](USER_GUIDE.md) — day-to-day user behavior and workflows.
- [FAQ.md](FAQ.md) — concise answers about behavior, scope, privacy, and limitations.
- [CHANGELOG.md](../CHANGELOG.md) — feature and fix history.
- [PROGRESS.md](../PROGRESS.md) — implementation progress log.
- [docs/design-and-specs/](design-and-specs/) — historical specifications, designs, reviews, patches, and implementation logs.











