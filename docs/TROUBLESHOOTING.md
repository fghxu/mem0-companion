# Troubleshooting

Audience: users, administrators, and support engineers diagnosing `mem0-companion`. Start with the quick diagnostics, then find the matching symptom. Commands assume:

```powershell
$env:PYTHONPATH = "C:\path\to\mem0-companion\adapter"
$py = "C:\git\ad-hoc\mem0-install\.venv\Scripts\python.exe"
$data = "$env:USERPROFILE\.mem0\vscode-copilot-plugin"
```

## Table of contents

- [Quick diagnostics](#quick-diagnostics)
- [Hooks and installation issues](#hooks-and-installation-issues)
- [LLM and configuration issues](#llm-and-configuration-issues)
- [Memory storage and Qdrant issues](#memory-storage-and-qdrant-issues)
- [Recall and bridge issues](#recall-and-bridge-issues)
- [MCP server and tools issues](#mcp-server-and-tools-issues)
- [Conversation search and reopen issues](#conversation-search-and-reopen-issues)
- [Memory add/update/delete issues](#memory-addupdatedelete-issues)
- [Dream issues](#dream-issues)
- [Handoff, archive, and queue issues](#handoff-archive-and-queue-issues)
- [Migration issues](#migration-issues)
- [Known test-environment failures](#known-test-environment-failures)
- [Collecting a support bundle](#collecting-a-support-bundle)
- [Related documents](#related-documents)

## Quick diagnostics

```powershell
& $py -m mem0_adapter status --json
& $py -m mem0_adapter status --paths --json
& $py -m mem0_adapter doctor --llm --json
& $py -m mem0_adapter dream status --json
Get-Content "$data\plugin-errors.log" -Tail 50 -ErrorAction SilentlyContinue
Get-Content "$data\flush-worker.log" -Tail 50 -ErrorAction SilentlyContinue
Get-Content "$data\logs\hooks.jsonl" -Tail 20 -ErrorAction SilentlyContinue
```

`status` and `doctor` share `load_config_safe()`: invalid config domains degrade to defaults with warnings in the JSON. Fix warnings before chasing downstream symptoms. `status` is read-only and always exits `0`; inspect the JSON.

## Hooks and installation issues

| Symptom | Likely cause | Check / fix |
|---|---|---|
| Hooks never run | Host not restarted; wrong harness/files; binary absent at install (skipped without `-Force`) | Restart host; run `install harness-targets --harness <h> --home $env:USERPROFILE --appdata $env:APPDATA` and confirm host config points to the returned paths; reinstall with `-Force`. |
| `install.ps1` fails "Repo venv not found" | Repo `.venv` missing (installer runs conformance) | Create it as printed: `py -3.11 -m venv .venv; .\.venv\Scripts\pip install pytest`. |
| `install.ps1` fails vendor check | Upstream `-Mem0Upstream` missing/not a git clone or `adapter/core` drifted | Point `-Mem0Upstream` at a real clone of mem0-oss; run `python scripts\sync_core.py --check --upstream <path>`; rebuild via `sync_core.py` if intentional drift. No skip switch exists. |
| `install.ps1` stops with multiple factory candidates | Stack exposes multiple `Memory` factories | Re-run with `-Mem0Factory module:function` (candidates printed). |
| `probe-stack` warns chosen factory not importable | Wrong module/function or stack venv incomplete | Check warning/candidates; use one of the printed candidates or repair stack `.venv`. |
| `render-write` refuses hooks file | Existing file is unmanaged/unparseable or managed content differs | Inspect the file; managed files can be overwritten with `-Force`; unmanaged files are refused by design — move/merge manually. |
| Pre-flight fails on Qdrant | Qdrant unreachable at hard-coded `127.0.0.1:6333/healthz` | Start stack Qdrant; the installer does not read another probe host/port from config; adjust script or run loopback on default port. |
| Pre-flight shows `llm: false` but install continues | LLM soft check against hard-coded `127.0.0.1:3030/v1/models`; moved port/provider | This is cosmetic for pre-flight; verify real provider with `doctor --llm`. |
| `-WhatIf` fails before printing plan | `-WhatIf` still performs venv check, vendor check, stack probe, harness detect, pre-flight, MCP resolve | Fix those prerequisites first; `-WhatIf` only suppresses writes. |
| Hook flashes a console window | `hook_python=auto` didn't pick `pythonw.exe` or host invokes python console | Set `-HookPython pythonw` (or fix uv trampoline resolution); confirm `hook_python_resolved` in `render-write`/`status --paths`. |
| Hook output silently missing under `pythonw` | `pythonw` has no stdout; dispatcher logs `no-stdout: hook output dropped` once and continues | Expected tradeoff. Use `-HookPython python` if recall injection is required and console flash is acceptable. |
| Installed for one harness but another still has old hooks | `-Harness` selects one; targets are separate | Re-run with `-Harness all` or the specific harness; check `detect` for duplicate/foreign capture engine warnings. |
| Codex `notify` refused | Foreign `notify` present in `config.toml` | The installer never overwrites foreign notify; merge/remove manually or use only `hooks.json` management. |
| Codex MCP registration error via `register-mcp` | Codex uses TOML, not JSON | Use `set-mcp-toml`/`config.toml` (installer does this); `register-mcp` intentionally returns an error for codex. |
| Claude/Codex config refused as unparseable | Invalid JSON/TOML | Fix syntax (backup exists as `.mem0-companion.bak` when rewritten previously); installer refuses to rewrite unparseable files. |
| `mem0-local` disappeared after install | Default `-SingleSurface remove` deleted it after backup | Restore manually from printed `<mcp>.bak-<UTC>` if needed; or reinstall with `-SingleSurface keep`/`allowlist`. Uninstall never recreates a removed entry. |
| Uninstall leaves data | Data preserved unless `-PurgeData` | Delete data dirs manually after backup, or rerun uninstall with `-PurgeData` (destructive, no extra prompt). |
| Dream scheduled task still present after uninstall | `uninstall.ps1` only removes `mem0-adapter-bridge` | Run `python -m mem0_adapter dream schedule uninstall --json`. |
| Hooks point to old repo/stack path | Absolute paths rendered at install | Reinstall with `-Force` and matching `-McpJson`/`-Harness`; clean stale entries in other MCP candidate files. |

## LLM and configuration issues

| Symptom | Likely cause | Check / fix |
|---|---|---|
| `doctor --llm` returns non-zero | Endpoint unreachable, wrong provider/model/dialect, missing key, egress refused | Run `doctor --llm --json` and read `checks`/`remediation`. Confirm provider/base_url/model, loopback reachability, key env/keyring, `allow_cloud_egress` for remote. |
| `non-loopback base_url refused` | Remote endpoint without `llm.allow_cloud_egress=true` | Use local endpoint, or intentionally enable cloud egress and configure key/HTTPS. Remember `allow_cloud_egress=true` allows plain HTTP remote URLs and direct `llm.provider=openai`/`anthropic` with empty `base_url` is not blocked by `_validate_llm` (see [IMPLEMENTATION_STATUS.md](IMPLEMENTATION_STATUS.md)). |
| Unexpected remote LLM traffic | Direct `llm.provider` set to `openai`/`anthropic` with empty `base_url`; inherited stack/base config points remote Qdrant/embedder; `MEM0_API_URL` set | Inspect `status --json` masked config and stack config; use `provider=stack` or explicit loopback `base_url`; keep stack topology/embedder local; leave `MEM0_API_URL` unset. |
| `aws_bedrock` error | Missing region/model prefix or egress | Set region, vendor/region model prefix, `allow_cloud_egress=true`, valid AWS credentials; inspect doctor Bedrock section. |
| `api_key_env` warning; key reported unset | `llm.api_key_env` contains a value that looks like a key instead of a variable name | Set `llm.api_key_env` to a variable name (default `MEM0_LLM_API_KEY`) and put the key in that env var; or use keyring `mem0-companion`/`llm`. |
| Capture silently doesn't extract | LLM down/unset or `MEM0_CODE_AUTO_FLUSH=0` | Check `status` warnings/LLM section, `flush-worker.log`, `MEM0_CODE_AUTO_FLUSH`; test `doctor --llm`. |
| Config seems ignored / defaults used | `load_config_safe` degraded on `ConfigError` or wrong data dir | Inspect `status --json` warnings and `status --paths`; verify `MEM0_CODE_DATA_DIR`/`-DataDir`; validate `dream.*`, `llm.*`, `search_scope`, numeric domains. |
| Unknown config keys warned | Keys from a newer/older config preserved but unrecognized | Warnings list them; correct spelling or remove before upgrade. |
| Validated setting seems to have no effect | Some keys are validated but unused (for example `llm.concurrency`, `backfill.batch_size`). `dream.max_cluster_size` and `dream.max_cluster_prompt_tokens` are enforced by collector splitting. | Check [CONFIGURATION_REFERENCE.md](CONFIGURATION_REFERENCE.md#validated-but-currently-unused-keys). Use the active keys (`max_clusters_per_run`, etc.). |
| Second smart LLM not used/fallback behavior unexpected | `llm_smart` partial inheritance rules | Setting `llm_smart.provider` or `base_url` makes smart endpoint fields independent and fall back to smart defaults, not base endpoint/key; model/sampling still inherit unless set. See [CONFIGURATION_REFERENCE.md](CONFIGURATION_REFERENCE.md#llm_smart-dream-smart-tier). |

## Memory storage and Qdrant issues

| Symptom | Likely cause | Check / fix |
|---|---|---|
| `memory_add`/search return retryable errors | Qdrant/Mem0 stack down or LLM extraction failed | Check Qdrant `http://127.0.0.1:6333/healthz`, stack logs, `doctor` for extraction; retry. `memory_add` may still return session/archive fields. |
| Recall/search returns nothing | Nothing relevant, scope narrowing, dedupe marks/archived/tombstoned, backfilled records lack `project_id` | Ask global search; check scope; inspect registry status; empty result is valid behavior. |
| Scope `repo`/`dir` behaves like global | Client `cwd`/project not resolved or backfilled records lack `project_id` | Scope falls back to `global` by design when project identity is unknown; use host cwd or global. |
| Duplicate-looking memories | Dedupe band 0 or 1–39 (post-pass/guard only) or extraction variations | Raise `dedupe` to 40–79 (mark duplicates hidden from recall) or 80–100 (merge/tombstone); manual memories are never collapsed. |
| `memory_id` not found after delete | Tombstoned record blocks reappearance | Expected; re-add intentionally creates a new memory. |
| Provenance DB/evidence errors | Corrupt DB, schema mismatch, disk permission | Check `status` warnings and logs; evidence corrupt DBs are quarantined; restore provenance backup if unrecoverable. |

## Recall and bridge issues

| Symptom | Likely cause | Check / fix |
|---|---|---|
| No automatic recall context | Auto recall disabled, `warm_bridge=false`, hook coverage missing `user-prompt`, no relevant memories, hook `pythonw` dropping stdout | Check `status` auto-recall state and hook summary; use `medium`/`full` coverage for VS Code/Claude; use `python` if output is required; ask explicitly to search memory. |
| Bridge `/health` fails | Warm bridge not enabled/started, port conflict, stale lock | Check `warm_bridge`/`bridge_port`, `<data_dir>/bridge.lock`, `bridge.log`; `POST /search` only on 127.0.0.1; cold fallback happens automatically when enabled. |
| Recall slow | Cold embeddings/search, large context, LLM contention | Enable warm bridge, reduce `top_k`/`max_context_chars`, or check stack CPU; measure with perf tests. |
| Bridge log absent | Log dir unwritable or fallback temp log | Check `status --paths`; `local_swap` may write `%TEMP%/mem0-bridge-<user>-<port>.log`. |

## MCP server and tools issues

| Symptom | Likely cause | Check / fix |
|---|---|---|
| `mem0-companion` server missing in host | MCP not registered for that host/config or host not restarted | Verify host MCP file/TOML (`install resolve-mcp`), entry command Python path, restart host; check `mcp_log_dir` writable. |
| Unknown tool error | Wrong tool name or optional wiki tools disabled | Tool list: conversation/memory tools always, `wiki_list`/`wiki_read` only when `dream.wiki_enabled=true`. |
| "additional properties" / validation error | Tool called with unknown or out-of-range fields | Follow schema in [API_REFERENCE.md](API_REFERENCE.md); no `user_id` argument is accepted; bounds enforced. |
| `memory_add` category rejected | Used reserved `synthesized_knowledge` or invalid value | Use one of the six writable categories or omit. |
| No session match on `memory_add` | No env/meta/evidence session match; falls back to `manual-YYYYMMDD` | Expected. Session resolution order: env (`MEM0_SESSION_ID`/`MEM0_CODE_SESSION_ID`) → `_meta`/Codex namespace → evidence cwd/recency → manual. |
| `memory_update` rejects memory | Target is a Dream artifact | Dream artifacts are read-only; update source memory and re-run Dream. |
| `memory_sources` says no provenance | Memory not in registry or payload lacks session metadata | Returns `no-provenance` with an instruction not to probe VS Code internals; provenance may be `metadata-only` fallback from payload. |
| Audit directory missing | Default `C:\temp\logs\mem0` absent; audit failures are swallowed | Create the directory or set `MEM0_CODE_MCP_LOG_DIR`/`mcp_log_dir`. |

## Conversation search and reopen issues

| Symptom | Likely cause | Check / fix |
|---|---|---|
| Conversation search misses a session | Not archived/indexed; session over `archive_sync_index_max_bytes` (32 MiB); FTS terms all absent | Check archive dir/meta; session-end archives/indexes; oversized sessions remain archived but unindexed; try distinctive terms (quoted OR matching). |
| `conversation_open` error | Wrong machine/session id or archive missing | Search first; ensure `machine` matches where archived; archived transcript must exist (`events.jsonl`/`messages.jsonl` or `.gz`). |
| `conversation_open` returns no resume command | Manual session, unverified/unknown host, no session registry, missing archive, or host limitation | Manual sessions override; VS Code offers UI steps and optional CLI resume only; Codex capture is message-only; stop instruction means no provenance — do not probe host storage. |
| Wrong/no reopen path | Archive path stored in registry points elsewhere/missing | `status --paths`; registry session row vs disk; restore archive backup or leave non-reopenable. |
| Render cache grows | `renders/` stores generated Markdown | Safe to delete; regenerates on next open. |

## Memory add/update/delete issues

| Symptom | Error/behavior | Fix |
|---|---|---|
| `memory_add` status `error` with `retryable:true` | LLM/provider/Qdrant failure during add | Retry after `doctor --llm`/Qdrant health; session/archive metadata in response is still useful. |
| `memory_add` returns multiple `memory_ids` | Extraction/inference produced multiple memories | Expected for non-verbatim; use `verbatim:true` or fenced code for exact storage. |
| `memory_update` fails with retryable error | Qdrant/LLM unreachable or CAS/lock issue | Check stack; retry; tags update registry then best-effort payload. |
| `memory_update` errors after Qdrant write | Derived-artifact mark failed (reported) | Inspect response/error; registry/payload may be updated while derived artifact needs manual attention. |
| `memory_delete` returns `cascade-incomplete` | Vector deleted but artifact cascade/index rewrite failed | Retry delete (tombstone makes vector delete idempotent) or inspect Dream artifacts citing the id. |
| `memory_delete` missing provenance/stop instruction | Memory id not in registry and no payload | Confirm id; nothing deleted or stop per provenance rules. |
| `memory_add` stored code verbatim but changed whitespace | Fenced-code detection only under 4000 chars; explicit `verbatim` needed otherwise | Pass `verbatim:true` or shorten/keep fenced code block. |

## Dream issues

| Symptom | Cause / resolution |
|---|---|
| `skipped: disabled` | `dream.enabled=false`; enable in config or use `--force` for one run. |
| `skipped: already-running` | `dream.lock` held by another run; wait or inspect processes. |
| Run status `DEFERRED_BUSY` | Pending worker markers or recent evidence in primary/sibling data dirs within quiet window; retry later or use `--force` (bypasses quiescence, not lock). |
| `DEFERRED_RESOURCE` | Free RAM below `dream.min_free_ram_mb` (4096 MB); free memory. |
| `FAILED` `stage1-timeout` | Wall time exceeded `dream.max_wall_seconds` during clustering; reduce `--limit-clusters`, `max_wall_seconds` scope, or corpus. |
| `CIRCUIT_BREAKER_TRIPPED` | Validation rejection/abort threshold exceeded; inspect run proposals/errors in `dream inspect <run_id>`. |
| `PARTIAL` | Some proposals rejected/aborted/CAS conflicts/readback mismatch/budget truncation; inspect journal/proposals. Not a crash; check status/error_detail. |
| Stale `COMMITTING` run | Recovery happens on next run attempt (`reconcile_runs`) when heartbeat older than 300 s: rolls back journaled changes and marks `ROLLED_BACK_AFTER_CRASH`; inspect before/after with `dream inspect`. |
| `rollback` refused `later-completed-run` | A newer completed run touched same targets; use `--cascade` intentionally after `--dry-run`. |
| Rollback conflicts | Current field values no longer equal after-image; conflicts reported and left untouched; inspect and resolve manually/restore. |
| `shadow_alias` raises on CLI apply | Requires explicit programmatic Qdrant client and active `*_active` alias topology; CLI does not pass one. Use `staged_journal` for scheduled/CLI operation. |
| GC refuses | Requires `dream.allow_hard_delete=true` and `--older-than-days` ≥ 1; check retention/lineage. |
| Wiki tools missing | `dream.wiki_enabled=false`; enable and restart/refresh MCP. |
| No cluster cache gains | `no_llm` applies and plan runs do not persist cache rows; apply runs with LLM enabled persist rows only for complete, commit-safe clusters. |

See [DREAM_MECHANISM.md](DREAM_MECHANISM.md) for command syntax and stage behavior.

## Handoff, archive, and queue issues

| Symptom | Cause / resolution |
|---|---|
| `pending/` jobs accumulate | Worker failing repeatedly (LLM/Qdrant down) or detached launch failing. Check `flush-worker.log` and `plugin-errors.log`; fix provider; stale `.running` >300 s recovered at session-start; pending >7 days discarded; recovery launches ≤5. |
| Job stuck `prepared` | Orphaned worker; `handoff.reconcile` marks it `error`/`orphaned-handoff` after `MEM0_CODE_STALE_FLUSH_SECONDS` (600 s) and releases events. |
| Duplicate extraction worry | Handoff filenames are stable per `(cwd, session, reason)` with exclusive create; capture uses transcript extraction cursor and structured metadata; reconcile is safe. |
| Legacy split-dir pending jobs | Detect in `status`; `python -m mem0_adapter doctor --quarantine-legacy --dry-run`, then without `--dry-run` moves to `pending-quarantine`; never merges SQLite. |
| Archive/index did not sync on stop | Check dispatcher logs; archive sync runs before scheduling on `stop` and again on `session-end`; if hook coverage omits stop/session-end or host never calls them, archive may lag. |
| Huge session not searchable | Exceeds `archive_sync_index_max_bytes` (default 32 MiB); archived only. |
| Logs contain `no-stdout` | Running under `pythonw`; hook output dropped by design (capture/evidence still run). |

## Migration issues

| Symptom | Cause / resolution |
|---|---|
| `refusing non-loopback Qdrant URL` | Migration only permits loopback Qdrant; use a local tunnel/endpoint or keep default. |
| `--approve FILE is required` / `no approved point IDs` | Non-inventory verbs require an explicit approval file with IDs; inventory first. |
| Capture active refusal | `assert_capture_idle` blocks while capture active; wait or `--force` (dangerous). |
| `--apply` refused without `--yes` | Explicit confirmation required. |
| `--rollback` no journal | Default backup dir `<data_dir>/migrate-backups/migrate-journal.json`; pass the same `--backup-dir` used for apply. |
| `--verify` non-zero/not_at_target | Some approved points lack target user_id or are missing; inspect JSON and journal before re-running. |

## Known test-environment failures

When running tests locally you may see these environment-specific failures unrelated to product bugs:

- `tests/unit/test_mcp_audit.py::test_two_writers_no_interleaving` — intermittent under machine load (timing/locking contention).
- `tests/unit/test_no_cloud_runtime.py::test_net_03_patched_memory_core_makes_no_cloud_request_with_key_set` — known failure in some environments due to invalid user identity setup; verify with the rest of `test_no_cloud_runtime.py`.
- `tests/unit/test_vendoring.py::test_ven_02_patch_block_appended_exactly_once` — re-syncs `adapter/core` during the test; normally deselected to avoid mutating the working tree.

See [TESTING_GUIDE.md](TESTING_GUIDE.md#known-test-environment-issues).

## Collecting a support bundle

1. `status --json`, `status --paths --json`, `doctor --llm --json`, `dream status --json`.
2. Bounded tails of logs listed in [TECHNICAL_GUIDE.md](TECHNICAL_GUIDE.md#log-and-audit-locations).
3. `config.json` (secrets removed), host MCP/hooks config with unrelated entries redacted.
4. Harness, timestamp, action/prompt that failed, and whether it reproduces on a scratch data dir.
5. If Dream-related: `dream inspect <run_id> --json` and relevant run log tail.
6. If installer-related: full `install.ps1`/`uninstall.ps1` output plus `install-state.json`.
7. Note whether `-SingleSurface`/`-HookPython`/`-Harness` differed from defaults.

## Related documents

- [TECHNICAL_GUIDE.md](TECHNICAL_GUIDE.md)
- [DEPLOYMENT_OPERATIONS.md](DEPLOYMENT_OPERATIONS.md)
- [CONFIGURATION_REFERENCE.md](CONFIGURATION_REFERENCE.md)
- [API_REFERENCE.md](API_REFERENCE.md)
- [DREAM_MECHANISM.md](DREAM_MECHANISM.md)
- [TESTING_GUIDE.md](TESTING_GUIDE.md)
- [FAQ.md](FAQ.md)
- [SECURITY.md](SECURITY.md)
- [IMPLEMENTATION_STATUS.md](IMPLEMENTATION_STATUS.md)
