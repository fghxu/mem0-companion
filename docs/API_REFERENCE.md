# API Reference

This reference covers executable interfaces in the current source tree: package/CLI commands, hook dispatcher contracts, the `mem0-companion` MCP server, the legacy `mem0-local` MCP search tool, the warm bridge HTTP API, and key Python entry points. Exact configuration keys are in [CONFIGURATION_REFERENCE.md](CONFIGURATION_REFERENCE.md).

## Table of contents

- [Command invocation conventions](#command-invocation-conventions)
- [Package CLI (`python -m mem0_adapter`)](#package-cli-python--m-mem0_adapter)
- [Hook dispatcher contract](#hook-dispatcher-contract)
- [MCP server `mem0-companion`](#mcp-server-mem0-companion)
- [MCP legacy tool `search_memories`](#mcp-legacy-tool-search_memories)
- [Warm bridge HTTP API](#warm-bridge-http-api)
- [Installer CLI (`python -m mem0_adapter.install`)](#installer-cli-python--m-mem0_adapterinstall)
- [Dream CLI](#dream-cli)
- [Status and doctor CLIs](#status-and-doctor-clis)
- [Backfill, eval, and migrate CLIs](#backfill-eval-and-migrate-clis)
- [Python module entry points](#python-module-entry-points)
- [Related documents](#related-documents)

## Command invocation conventions

- The adapter package lives at `adapter/`; run package commands with the adapter root on `PYTHONPATH` (the PowerShell installer sets this automatically):
  ```powershell
  $env:PYTHONPATH = "C:\path\to\mem0-companion\adapter"
  & "C:\path\to\stack\.venv\Scripts\python.exe" -m mem0_adapter <verb> [args]
  ```
- `python -m mem0_adapter.<module>` also works for modules with `main()` (for example `mem0_adapter.install`, `mem0_adapter.dream.cli`, `mem0_adapter.status`, `mem0_adapter.backfill`, `mem0_adapter.eval`, `mem0_adapter.migrate`, `mem0_adapter.bridge`, `mem0_adapter.conversation_mcp`).
- Repository tests use `.venv\Scripts\python.exe -m pytest`; `conftest.py` adds `adapter/` to `sys.path`.
- Exit codes are command-specific; `status` and hook dispatcher intentionally return `0` on degradation. `doctor --llm` returns non-zero when the LLM probe is not `ok`.

## Package CLI (`python -m mem0_adapter`)

`adapter/mem0_adapter/__main__.py` dispatches:

| Verb | Module main | Purpose |
|---|---|---|
| `backfill` | `mem0_adapter.backfill:main` | Import historical sessions. |
| `eval` | `mem0_adapter.eval:main` | Run question-set evaluation. |
| `install` | `mem0_adapter.install:main` | Installer primitives/subcommands. |
| `status` | `mem0_adapter.status:main` | JSON diagnostics. |
| `doctor` | `mem0_adapter.llm_provider:main` | Probe extraction LLM and quarantine legacy handoffs. |
| `bridge` | `mem0_adapter.bridge:main` | Run the warm recall bridge in-process. |
| `conversation-mcp` | `mem0_adapter.conversation_mcp:main` | Run the stdio conversation/memory MCP server. |
| `migrate` | `mem0_adapter.migrate:main` | Optional approved identity migration. |
| `dream` | `mem0_adapter.dream.cli:main` | Dream plan/apply/status/inspect/rollback/restore/gc/schedule/audit. |

Unknown/missing verb prints usage to stderr and returns `2`. The entry point disables mem0 telemetry before importing modules.

## Hook dispatcher contract

CLI: `python adapter/mem0_adapter/dispatcher.py <action> [--reason <reason>] [--harness <name>] [--plugin-data-dir <path>]`.

- `action`: one of `session-start`, `user-prompt`, `post-tool-use`, `subagent-start`, `subagent-stop`, `stop`, `flush`, `session-end`, `notify`; unknown/missing actions are logged and return `0`.
- Payload: JSON object on stdin. `payload.canonicalize()` adds snake_case aliases for camelCase Copilot keys while retaining original keys. Empty/invalid/non-object input is logged and produces no stdout.
- `--plugin-data-dir` overrides `MEM0_CODE_DATA_DIR` before config load.
- `--harness` resolves a harness profile; configured `source_agent`/`host` values take precedence when configured, otherwise the profile supplies them. The profile never changes `user_id`.
- stdout: no output for non-injecting actions; `user-prompt` may emit exactly one JSON object in the host dialect:
  - Copilot: `{"additionalContext": "<recall context>"}`.
  - Local harness: `{"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": "<recall context>"}}`.
- `post-tool-use` records bounded tool evidence; subagent start/stop only record evidence (no output, since Copilot subagent-context injection is unproven).
- Every contained exception is logged to `<data_dir>/plugin-errors.log` (data-dir root; `status.py` checks `logs/plugin-errors.log`) and the process returns `0`; a hook cannot break the host agent.
- `stop` synchronously archives/indexes the transcript, then calls `autoschedule.schedule_after_stop()` (provider-validity readiness, `MEM0_CODE_AUTO_FLUSH` kill switch, periodic checkpoint when due, otherwise an idle handoff after `MEM0_CODE_IDLE_FLUSH_SECONDS`, default 300 s). `flush`/`session-end` never prepare a packet in-process: if the evidence store has unflushed events they enqueue a detached handoff under `<data_dir>/pending/`; `session-end` also syncs the archive and sets `wait_for_inflight=true`. An already-queued or fresh-running handoff for the same `(cwd, session, reason)` is a no-op. `notify` records the turn's two messages as evidence and enqueues a message-only Codex handoff.
- `MEM0_CODE_SYNC_FLUSH=1` is a vendored core compatibility env for synchronous flush; the adapter's normal path uses handoffs.

## MCP server `mem0-companion`

Entry point: `python -m mem0_adapter conversation-mcp [--data-dir <path>]` or direct path `adapter/mem0_adapter/conversation_mcp.py`. Server name `mem0-companion`; protocol version `2024-11-05`; stdio JSON-RPC; handshake `initialize`, `ping`, `tools/list`, `tools/call`. `initialize` logs one audit line; `ping`/`tools/list` are not logged. Tool calls are validated and audited; errors return MCP content with `isError: true` and no traceback.

Common rules:

- No tool accepts `user_id`; identity is server-side `cfg.user_id`.
- Unknown properties are rejected (`additionalProperties: false`); invalid types/ranges produce a tool error.
- Wiki tools appear only when `dream.wiki_enabled=true`; otherwise calling them returns `Unknown tool`.
- `memory_search` and `memory_add` receive request `params._meta` for client workspace/session hints (Codex metadata keys supported).

### Tool: `conversation_search`

- Input: `query` (required string 1–2000), `project`, `machine`, `date_from`, `date_to`, `limit` (default 10, 1–50). Unknown fields rejected.
- Output: `{"query": str, "count": int, "results": [{session_id, machine, origin, host, workspace, project, session_start, archive_path, title, matched_excerpt}]}`.
- Defaults to all machines unless `machine` given. FTS query quotes terms and ORs them; BM25 ordering.

### Tool: `conversation_open`

- Input: `session_id` (required), `machine` (optional; defaults to configured machine).
- Output on success: `{"status":"ok", "markdown_path": str, "session_id": str, "workspace": ..., "session_start": ..., "workspace_path": ..., "title": ..., "ui_steps": [...], "terminal_cli_only": bool, "terminal_cli_resume": str|null, "resume_command": str|null, "open_hint": "code -r \"<path>\""}`.
- It renders from the archived session into `<data_dir>/renders/<session_id>.md`; missing archive returns a tool error and never a fabricated path.

### Tool: `conversation_list`

- Input: `project`, `machine`, `origin` (`live`|`backfill`), `date_from`, `date_to`, `limit` (default 50, 1–200).
- Output: `{"count": int, "sessions": [{session_id, machine, origin, host, title, workspace, project, session_start, session_end, archive_path}]}`, newest `session_start` first.

### Tool: `memory_search`

- Input: `query` (required 1–2000), `top_k` (1–20; default cfg.top_k), `scope` (`global`,`mine`,`repo`,`dir`; default cfg.search_scope), `category` (`project_knowledge`,`decisions_and_constraints`,`workflows`,`problems_and_fixes`,`results`,`personal_profile`,`synthesized_knowledge`), `run_id`, `tags` (array of strings, each 1–64 chars, max 20), `tag_match` (`any`|`all`, default `any`), `cwd` (client workspace; also read from request `_meta`).
- Only an explicit `tags` argument hard-filters; query `#hashtags` are soft ranking boosts, not filters.
- Output: `{"query": str, "count": int, "memories": [memory_row...]}` where each row includes `id`, `memory_id`, redacted `text`, `score`, `session_id`, `machine`, `host`, `workspace`, `project`, `session_start`, `tags`, `verbatim`, `origin`, `dream_kind`, `category`, `categories`, `first_seen_at`, `last_seen_at`, `encounter_count`, `epistemic_status`, `dream_state`, `scope_qualifier`, and reopen status fields (`source_harness`, `provenance_quality`, `reopen_kind`, `reopenable`, `actionable`, `reopen_command`, `terminal_cli_resume`, `terminal_cli_only`, `ui_steps`, `title`, `archive_path`, `reopen_reason`, `agent_instruction`).
- If `scope` is `repo`/`dir` and no client `cwd` resolves a repo, scope degrades to `global` (never uses server cwd). Pulls are recorded in the evidence store when a non-manual session resolves.

### Tool: `memory_add`

- Input: `content` (required 1–20000), optional `category` (user-writable categories only; `synthesized_knowledge` reserved and rejected), `verbatim` (boolean), `tags` (array max 20), `cwd`.
- Behavior/output on success:
  ```json
  {
    "status": "ok",
    "memory_ids": ["..."],
    "session_id": "...",
    "session_source": "env|meta|hook|manual",
    "session_match": {"matched_on": "cwd|recency|none", "confidence": "high|low", "ambiguous": false},
    "provenance_quality": "manual|full|metadata-only",
    "archive_path": "...|null",
    "reopen": {"reopen_kind": "...", "...": "..."},
    "verbatim": false,
    "tags": ["..."]
  }
  ```
- On provider failure: `status:"error"`, `retryable:true`, `reason`, `memory_ids:[]`, session/archive/reopen fields still returned. Archive/index/session work does not depend on extraction LLM.
- `use_verbatim`: explicit `verbatim` wins; otherwise fenced code block ≤4000 chars sets true. Verbatim uses `infer=False`, redacts secrets only; non-verbatim uses `infer=True` with extraction prompt and secrets/home redaction.

### Tool: `memory_list`

- Input: `limit` (optional 1–100, default 20).
- Fetches `min(300, limit*3)` from Mem0, filters `archived=true`, sorts by `created_at` desc, enriches registry provenance, returns `{"status":"ok","count":int,"memories":[memory_row...]}`. Provider failure returns error object with `count:0`.

### Tool: `memory_update`

- Input: `memory_id` (required), `text` (required 1–20000), optional `tags` (array; replace; empty clears).
- Rejects Dream artifacts / `origin=dream` with tool error. Redacts text before write; uses `Memory.update(memory_id, text=...)` under qdrant write lock; tags update registry and best-effort payload; marks derived artifacts stale. Output: `{"status":"ok","memory_id":...,"memory":..., "tags":[...]?}` or error `{status:"error", retryable:true, reason, memory_id}`.

### Tool: `memory_delete`

- Input: `memory_id` (required).
- Deletes the vector via Mem0/Qdrant first, then writes the registry tombstone (`memory_delete`) only after a successful delete, so a failed delete never marks a live memory as gone. Cascades citing artifacts (`archived=true`, `dream_state=source_deleted`), marks artifact deleted if target is Dream, and rewrites the orientation index if present.
- Output: `{"status":"ok","memory_id":...,"tombstoned":true,"cascade":{"artifacts_archived":int,"index_rewritten":true}}` (or `tombstoned:false` with `reason:"tombstone failed: ..."` when the vector is gone but tombstone write failed). Retryable errors include `write-lock-timeout` and `cascade-incomplete` with `deleted:true` where applicable.

### Tool: `memory_sources`

- Input: `memory_id` (required).
- For Dream artifacts: `{"status":"ok","memory_id":...,"origin":"dream","supporting_sources":[...parent rows...], ...reopen fields}`.
- For registry-backed memory: provenance fields (`session_id`, `machine`, `origin`, `source_agent`, `host`, `title`, `workspace`, `project`, `repo_root`, `branch`, `archive_path`, `session_start`, `session_end`, `event_range`, `sync_state`, `tags`, reopen fields, optional `memory_state`, `encounters`, `derived_artifacts`).
- Tombstoned IDs raise a tool error containing the stored reason; duplicate-marked IDs raise a duplicate tool error; missing registry may return payload fallback (`provenance_quality:"metadata-only","source":"payload"`) or `{"status":"no-provenance",...,"agent_instruction":...}`.

### Tools: `wiki_list` and `wiki_read`

- Available only when `dream.wiki_enabled=true`; otherwise calls return `Unknown tool`.
- `wiki_list`: `{}` → `{"status":"ok","pages":[slug, ...]}` (sorted page slugs from `wiki.list_pages`).
- `wiki_read`: `{"slug": str}` → `{"status":"ok"|"not-found","slug":str,"content":str}`; a missing page returns `content: ""`.

## MCP legacy tool `search_memories`

The vendored `adapter/core/mcp_server.py` exposes server name `mem0`, protocol `2024-11-05`, tool `search_memories`:

- Input: `query` (required 1–2000), `top_k` (1–20), `category` (one of the five coding categories), `scope` (`global`,`repo`,`dir`,`mine`; default from core/env), `run_id`. No `user_id`.
- Output: one text content item from `memory_core.format_search_result()`; errors return `isError: true` with a generic message ("Memory search failed." for internal exceptions).
- The installer's single-surface policy can remove/allowlist this server; see [DEPLOYMENT_OPERATIONS.md](DEPLOYMENT_OPERATIONS.md).

## Warm bridge HTTP API

Started by `python -m mem0_adapter bridge` or lazily by recall. Binds strictly `127.0.0.1:<bridge_port>` (default 8791). No authentication is implemented because it is loopback-only; protect the local machine accordingly.

### `GET /health`

Response 200:

```json
{"ok": true, "uptime_s": 12.3, "model": "BAAI/bge-small-en-v1.5"}
```

Other paths return 404 `{"ok": false, "error": "not found"}`.

### `POST /search`

Request JSON:

```json
{
  "query": "required non-empty string",
  "filters": {"user_id": "frank"},
  "limit": 10,
  "threshold": 0.1,
  "exclude_archived": true
}
```

Response 200: `{"results": [memory dicts from recall.Searcher.search]}`. Missing query → 400 `{"ok":false,"error":"query is required"}`; internal failure → 500 with error message. `exclude_archived` defaults true; `search_payload` normalizes semantic score field. The handler serializes searches with a lock.

## Installer CLI (`python -m mem0_adapter.install`)

All subcommands print one JSON object (except where noted). Main installer logic is in `adapter/mem0_adapter/install.py`; PowerShell wrappers call these verbs.

| Subcommand | Required / optional options | Effect / output |
|---|---|---|
| `pre-flight` | `--qdrant --llm --venv --hooks-dir --vendor [--llm-required]` (values parsed by `_bool`) | `{"ok": bool, "checks": {...}, "failed": [...]}`; LLM is soft-failed when `llm-required=false`. |
| `probe-stack` | `--mem0-install --factory` | `{"ok", "factory", "error", "candidates"}`. |
| `scan-stack` | `--mem0-install` | `{"candidates": ["module:function", ...]}`. |
| `render-write` | `--python --dispatcher --coverage --target [--force true|false] [--harness vscode|copilot-cli|claude-code|codex] [--data-dir] [--hook-python auto|python|pythonw]` | Renders hooks file or merges Claude/Codex managed block; returns status/path/resolved interpreter/warnings; refuses to overwrite unmanaged files. |
| `harness-targets` | `--harness --home --appdata` | JSON map of host target paths. |
| `remove-hooks` | `--target --harness` | Removes managed Claude/Codex hook groups (VSCode removal is handled by `uninstall`). |
| `detect` | `--harness [--settings] [--config]` | `{"harness","binary","duplicate_engine", optionally "conflicts"}`. |
| `upgrade-scope` | `--config [--dry-run true|false]` | Upgrades legacy installer-default `repo` scope to `global` with backup; never touches user-marked scope/user_id. |
| `register-mcp` | `--mcp-json --name (--entry \| --entry-file) [--harness]` | Idempotent JSON MCP server registration; Codex explains to use `set-mcp-toml`. |
| `unregister-mcp` | `--mcp-json --name [--harness]` | Removes only that server entry. |
| `resolve-mcp` | `--harness --home --appdata [--name]` | Resolves candidate/effective MCP files. |
| `apply-surface` | `--mcp-json --name (--entry \| --entry-file) [--disable-local allowlist|remove|keep] [--keep-local true|false]` | Registers companion and disables/keeps `mem0-local` per policy; backups on removal; returns status/disabled_local/backups. |
| `restore-surface` | `--mcp-json [--name]` | Removes companion and restores only the documented local allowlist. |
| `set-notify` / `remove-notify` | `--config` + notification args / `--config` | Codex config.toml notify management; refuses foreign notify. |
| `set-mcp-toml` / `remove-mcp-toml` | `--config --name (--entry \| --entry-file)` / `--config --name` | Codex TOML `[mcp_servers.<name>]` management. |
| `write-config` | `--data-dir (--params \| --params-file) [--base-data-dir]` | Merges inherited shared keys + existing config + params; writes `config.json`. |
| `write-state` | `--data-dir --version (--params \| --params-file)` | Writes `install-state.json`. |
| `uninstall` | `--hooks-file --mcp-json [--name] [--data-dir] [--purge-data true|false] [--settings] [--config-toml] [--codex-hooks]` | Surgical removal of managed hooks/MCP/notify (instruction removal is separate); `--purge-data true` recursively removes only `data_dir`, with no confirmation prompt. |
| `set-codex-features` | `--config [--key codex_hooks]` | Sets `<key> = true` under `[features]`. |
| `upsert-instruction` / `remove-instruction` | `--path` | Marker-fenced `mem0-companion` instruction block management; preserves content outside markers. |

## Dream CLI

See [DREAM_MECHANISM.md](DREAM_MECHANISM.md#cli-reference) for all commands and options. The `dream` verb accepts `--data-dir` and `--json` on every subcommand; `plan`/`run` accept trigger/force/orient-only/no-llm/stages/delay/limit-clusters; `inspect`/`rollback` accept run_id; rollback accepts cascade/dry-run; `restore` takes memory_id; `gc` takes older-than-days/dry-run; `schedule` takes install/uninstall/status; `audit-instructions` prints a read-only Markdown report.

## Status and doctor CLIs

### `python -m mem0_adapter status [--paths] [--json]`

- Always prints JSON (pretty indented; `--json` is accepted for parity).
- `--paths` returns data dir, config path, user/machine id, hook coverage/mode, resolved hook python, config warnings, file existence/size/mtime entries (config.json, install-state.json, provenance.db, evidence.sqlite3, archive-index.db, logs/hooks.jsonl, logs/plugin-errors.log, logs/bridge.log, `<data_dir>/flush-worker.log`, live hooks file). Note: `status.py` checks `logs/plugin-errors.log`, while the actual writers write `<data_dir>/plugin-errors.log`.
- Without `--paths` adds hook summary (keys, count, managed marker, legacy spellings), pending handoff counts, legacy data dirs, evidence flush summary, MCP log status, warnings, registry counts/tombstone/dup counts/statuses/sync log/last flush/dup rate, ledger/dream summary, auto_recall state (`active`, `inactive (disabled)`, `inactive (warm_bridge=false)`), masked LLM section, and redacted config.
- Never creates files or opens SQLite writable; errors degrade. Returns `0` even on internal errors.

### `python -m mem0_adapter doctor --llm [--json]`

- Without `--llm`: prints help and returns `2`.
- With `--llm`: constructs `llm_provider.doctor(load_config_safe())`, which probes the configured extraction provider without touching the vector store; returns `0` when `report["result"] == "ok"` else `1`. Report includes provider, dialect, model, host, auth scheme and key-presence label (not a key source or value), egress, latency, usage, checks, remediation; JSON when `--json`.
- `doctor --quarantine-legacy [--dry-run]`: calls `status.quarantine_legacy`; moves legacy split-dir handoff jobs to `<data>/pending-quarantine` without merging SQLite; prints JSON and exits `1` if failed.

## Backfill, eval, and migrate CLIs

### Backfill

`python -m mem0_adapter backfill --source {sessions,chatsessions,bundle,claude,codex} [--path DIR] [--limit N] [--dry-run] [--resume|--no-resume] [--machine ID] [--yes]`

- Writes require `--yes` unless `--dry-run`; without `--yes` exits `2` with guidance.
- `--path` is used for `bundle` (source directory) and as a source override where implemented.
- Prints JSON report: `source`, `candidates`, `processed`, `skipped`, `failed`, `memories_added`, `dry_run`, `wall_ms`, `failures`.

### Eval

`python -m mem0_adapter eval --questions FILE --scope USER [--top-k 5] [--min-recall5 0.85] [--min-sid-acc 0.95] [--model NAME]`

- Question JSONL rows require `id`, `question`, `expected_keywords` (list of strings), `expected_session_id`, `project`, `scenario`.
- `--scope` is a scratch user id; `--model` sets `MEM0_EVAL_MODEL` environment for the process (effective override depends on stack support).
- Prints JSON `{aggregate, gate}` where aggregate has `n`, `recall@1`, `recall@5`, `session_id_accuracy`, `keyword_hit_rate`, `latency_p95_ms`; exits `0` only when both recall@5 and session-id gates pass, else `1`.

### Migrate

`python -m mem0_adapter migrate [--inventory-out FILE] [--approve FILE] [--rehearse] [--apply] [--verify] [--rollback] [--qdrant-url URL] [--collection NAME] [--target-user-id default] [--batch-size 200] [--backup-dir DIR] [--include-test-scopes] [--force] [--yes]`

- Refuses non-loopback `--qdrant-url` (exit 2).
- `--inventory-out` writes inventory and exits without writes.
- Non-inventory verbs require `--approve` with approved point IDs; no actions → exit 2.
- `--rehearse` runs clone apply/rollback verification; `--apply` requires `--yes`; capture-active refuses unless `--force`; backup/journal default under `<data_dir>/migrate-backups`.
- `--verify` checks approved points reached target; `--rollback` restores journaled points.

## Python module entry points

Useful programmatic seams (import from `adapter/` with `adapter/core` as needed):

| Module / function | Contract |
|---|---|
| `config.load_config` / `load_config_safe` | Load/merge/validate config; `Config` exposes typed attributes and `to_dict`/`save`. |
| `capture.capture_session(session_id, *, reason, cfg, repo=None, store=None, hook_input=None)` | One incremental extraction pass; returns status dict. |
| `local_swap.local_search_memories(store, repo, session_id, query, *, top_k=None, category=None, scope=None, run_id=None, tags=None, tag_match="any", operation="search", timeout=5, cfg=None, retrieval="auto", bridge_timeout=None, min_semantic=None)` | Local recall returning `MemorySearchResult`. |
| `local_swap.local_flush_session(store, hook_input, reason, *, cfg=None)` | Worker flush implementation called through rebound `memory_core.flush_session`. |
| `local_swap.memory(cfg=None)` | Cached stack `Memory` singleton. |
| `provenance.open_registry(cfg)` | Open/create `provenance.db`; `Registry` read/write methods. |
| `ledger.open_ledger(cfg)` | Open/create shared `memory-ledger.db`; `Ledger` helpers. |
| `dream.runctl.run(cfg, **options)` | Programmatic Dream run (supports injected qdrant/collector/committer/runtime/llm/memory factories for tests). |
| `dream.committer.commit_operations/rollback_run/reconcile_runs/restore_point/shadow_alias_swap` | Stage 10/recovery APIs; shadow-alias requires explicit Qdrant client/topology. |
| `install.render_hooks`/`render_claude_hooks`/`render_codex_hooks`/`apply_memory_surface`/`uninstall` | Installer primitives returning JSON-serializable dicts. |
| `llm_provider.doctor`, `select_provider`, `select_dialect`, `normalize_base_url`, `resolve_key`, `build_mem0_config`, `redact_before_egress`, `memory` | LLM/provider seams; heavy SDKs imported lazily. |
| `archive.ArchiveStore`, `archive_index.ArchiveIndex`, `viewer.render_archive` | Archive/FTS/render primitives. |
| `conversation_mcp.ConversationContext`, `.handle_request` | MCP server core; `handle_request` is pure given context (I/O only in `main`). |
| `dispatcher.run(action, payload, cfg, store=None, search_fn=None, reason=...)` | In-process hook routing for tests/embedding. |
| `llm_provider.set_memory_factory_for_tests` / `reset_memory_factory_for_tests` | Test seam for fake Memory clients. |

## Related documents

- [CONFIGURATION_REFERENCE.md](CONFIGURATION_REFERENCE.md)
- [DATA_FLOW.md](DATA_FLOW.md)
- [DATABASE_SCHEMA.md](DATABASE_SCHEMA.md)
- [DREAM_MECHANISM.md](DREAM_MECHANISM.md)
- [DEPLOYMENT_OPERATIONS.md](DEPLOYMENT_OPERATIONS.md)
- [TROUBLESHOOTING.md](TROUBLESHOOTING.md)
- [IMPLEMENTATION_STATUS.md](IMPLEMENTATION_STATUS.md)
