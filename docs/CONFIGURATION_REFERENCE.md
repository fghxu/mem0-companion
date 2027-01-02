# Configuration Reference

> **Audience:** system administrators, technical support, and developers who need to inspect, change, or diagnose Mem0 Companion settings.
>
> **Scope:** this is the single source of truth for every option loaded by `adapter/mem0_adapter/config.py` and for the runtime environment variables read by the adapter and vendored core that are **not** `config.json` keys. It describes the implementation as it exists in this repository; it does not describe hypothetical or planned options.

## Table of contents

- [Configuration file and precedence](#configuration-file-and-precedence)
- [Environment-variable overrides](#environment-variable-overrides)
- [Validation and loading behavior](#validation-and-loading-behavior)
- [Restart and reload model](#restart-and-reload-model)
- [Core and path settings](#core-and-path-settings)
- [Stack topology](#stack-topology)
- [Hook, logging, and MCP audit settings](#hook-logging-and-mcp-audit-settings)
- [Warm bridge settings](#warm-bridge-settings)
- [Recall, session, and reinforcement settings](#recall-session-and-reinforcement-settings)
- [Archive, exclusions, backfill, and eval settings](#archive-exclusions-backfill-and-eval-settings)
- [LLM provider configuration](#llm-provider-configuration)
  - [`llm_smart` (Dream smart tier)](#llm_smart-dream-smart-tier)
- [Dream configuration](#dream-configuration)
- [Validated but currently unused keys](#validated-but-currently-unused-keys)
- [Runtime environment variables outside `config.json`](#runtime-environment-variables-outside-configjson)
- [Complete example configuration](#complete-example-configuration)
- [Inspecting and validating configuration](#inspecting-and-validating-configuration)

## Configuration file and precedence

The adapter reads and writes `<data_dir>\config.json`. The default data directory is `<home>\.mem0\vscode-copilot-plugin` on Windows (`<home>/.mem0/vscode-copilot-plugin` on POSIX). All defaults live in `DEFAULTS` in [`adapter/mem0_adapter/config.py`](../adapter/mem0_adapter/config.py).

Precedence, from lowest to highest:

1. Built-in `DEFAULTS`.
2. The `config.json` found in the selected read directory.
3. Environment overrides (`MEM0_CODE_*`, `PLUGIN_OPTION_*`, and `MEM0_USER_ID`).

Loading steps performed by `load_config()` in [`config.py`](../adapter/mem0_adapter/config.py):

1. **Data-directory resolution** — `MEM0_CODE_DATA_DIR` (or `PLUGIN_OPTION_DATA_DIR`) wins over the `data_dir` argument, then the `data_dir` value in `config.json`, then the default `<home>\.mem0\vscode-copilot-plugin`. Relative paths resolve against the argument directory, or against the default directory when no argument is supplied. `~`, `${VAR}`, `$VAR`, and `%VAR%` are expanded against the environment mapping passed to `load_config` (normally `os.environ`); an unset variable is left verbatim.
2. **Read directory** — `config.json` is read from the environment-selected data directory, or the argument directory, or the default directory. An environment-selected directory therefore relocates both the config file and runtime data, not only runtime data.
3. **Merge** — dictionaries are merged recursively and copied, so a caller cannot mutate module-level `DEFAULTS`. `dream.stage_budget_share` is a special case: a supplied mapping replaces the entire default share map rather than merging stage by stage.
4. **Normalization** — `data_dir` becomes an absolute resolved path; `mem0_install` resolves relative paths against `data_dir`; `python_exe` resolves relative paths against `data_dir` (an explicit missing executable is kept with a warning; an empty value uses `<mem0_install>\.venv\Scripts\python.exe` when present, otherwise the current interpreter with a warning); `shared_dir` expands `~` and environment variables and defaults to `<data_dir>\..\shared` (`data_dir.parent / "shared"`). A relative `shared_dir` is not rebased onto `data_dir`; it is left relative for the process that uses it.
5. **Identity defaults** — an empty `user_id` becomes the lower-cased OS user (`USERNAME`, `USER`, `LOGNAME`, or `getpass.getuser()`). An empty `machine_id` is generated/read from `provenance.db`'s `machines` table. An empty `host` is derived from `source_agent` via `HOST_FOR_SOURCE_AGENT`; `source_agent` defaults to `vscode-copilot`.
6. **Validation** — see [Validation and loading behavior](#validation-and-loading-behavior).

`Config` exposes the resolved values as attributes and through `Config.get()`; `Config.to_dict()` returns the merged mapping (including unknown keys) with `registry_path` omitted and the resolved `data_dir` included. `Config.save()` writes formatted JSON back to `<data_dir>\config.json`. Unknown keys in `config.json` produce a load warning and are preserved in the merged view and on save.

> **Important:** a hook process, flush worker, Dream CLI run, and MCP server each call `load_config()` independently. Editing `config.json` does not retroactively update a process that is already running. See [Restart and reload model](#restart-and-reload-model).

## Environment-variable overrides

For every **top-level** key in the tables below, the environment override names are:

- `MEM0_CODE_<KEY>` where `<KEY>` is the upper-cased top-level key name (for example `MEM0_CODE_TOP_K`).
- `PLUGIN_OPTION_<KEY>` as an equivalent alias.
- `MEM0_USER_ID` is an additional special alias for `user_id`.
- `MEM0_CODE_DATA_DIR` and `PLUGIN_OPTION_DATA_DIR` are additionally read while selecting the read/data directory.

Rules implemented by `_env_overrides()`:

- The prefix match is case-insensitive; the key suffix is lower-cased.
- An unknown `<PREFIX><KEY>` produces a warning and is ignored.
- Values are coerced to the type of the corresponding `DEFAULTS` value:
  - booleans accept `1`, `true`, `yes`, `on`, `0`, `false`, `no`, `off` (case-insensitive, trimmed);
  - integers and floats are parsed as such;
  - list and dictionary defaults require JSON text (for example `["a","b"]` or `{"host":"127.0.0.1","port":6333}`);
  - strings are accepted as-is;
  - null-default values are tried as integer, then float, then left as string (this matters for `mcp_log_retention_days` and `dedupe_similarity_threshold`).
- A value that cannot be coerced produces a warning and is ignored, leaving the lower-precedence value in effect.
- **Nested keys do not have individual environment names.** You cannot set `llm.model` with `MEM0_CODE_LLM_MODEL`. You can either edit the nested object in `config.json`, or set the whole block through the top-level env name using JSON (for example `MEM0_CODE_LLM` or `MEM0_CODE_LLM_SMART`). The JSON block is merged over the file/default block.
- An explicit environment override of `search_scope` forces `search_scope_source="user"` after merging. A legacy `config.json` with `"search_scope": "repo"` and no `search_scope_source` is preserved as a user choice with a warning; it is not silently upgraded.

## Validation and loading behavior

- `load_config()` raises `ConfigError` for a loaded value that violates an enum, range, regex, or required structure.
- An unparseable `config.json` or a JSON value that is not an object produces a warning and defaults are used. Wrong-shaped nested blocks likewise produce warnings during merge/coercion or a `ConfigError` when the domain validator rejects them.
- `load_config_safe()` catches `ConfigError` and returns a default-based `Config` with the error recorded in `cfg.warnings`. Hook entry points, status, and other non-fatal paths use the safe loader; CLI/config inspection paths can surface the violation.
- `cfg.warnings` is populated with unknown keys, bad env knobs, missing paths, legacy-search-scope notices, and the `reinforce.enabled` + `dedupe >= 80` caution.
- Validation happens only when config is loaded. There is no background config watcher and no hot reload.

The **Required?** column in the tables uses these meanings:

- **Optional** — a default or resolved default exists; omitting the key is valid.
- **Conditional** — optional in general, but a specific feature or provider mode needs it or requires a companion setting.
- **Unused** — the key exists in `DEFAULTS` and may be validated, but no production code path reads it for behavior.

## Restart and reload model

Module names in the **Used by** columns refer to files under `adapter/mem0_adapter/` unless prefixed with `core` (vendored `adapter/core/`). The **Restart / reload** column uses these abbreviations:

| Label | Meaning |
|---|---|
| `Hook` | No restart: the short-lived hook dispatcher loads config on the next event. |
| `Worker` | No restart: the detached flush worker loads config on the next handoff. |
| `Dream` | No restart: the Dream CLI/worker loads config on the next run. |
| `MCP` | **Restart required:** the conversation MCP server loads config once at process start. Restart the server (for example by reopening the chat/host MCP connection). |
| `Bridge` | **Restart required:** the warm bridge reads config in `serve()` at startup. Stop and restart the bridge process. |
| `Installer` | **Rerun the installer and reload the host:** rendered hook and MCP entries are stored in host files. |
| `All` | **Restart all long-lived processes** (and rerun the installer where hooks embed paths); a changed data/identity/storage location is not migrated automatically. |
| `None` | No runtime effect (unused or programmatic-only). |

## Core and path settings

| Key | Environment variable | Default | Required? | Description and validation | Used by | Restart / reload |
|---|---|---|---|---|---|---|
| `data_dir` | `MEM0_CODE_DATA_DIR`, `PLUGIN_OPTION_DATA_DIR` | `""` → `<home>\.mem0\vscode-copilot-plugin` | Optional | Root for `config.json`, databases, archive, logs, and pending handoffs. Env wins over `config.json` then CLI. Relative paths resolve against argument/default directory. Changing it does not move existing data. | config, all stores, dispatcher, conversation_mcp, bridge, CLI, install, status | All; migrate data manually or point both roots deliberately |
| `mem0_install` | `MEM0_CODE_MEM0_INSTALL`, `PLUGIN_OPTION_MEM0_INSTALL` | `C:\git\ad-hoc\mem0-install` | Conditional | Local mem0 stack installation. Relative values resolve against `data_dir`. Used for stack path injection, fallback base config, Qdrant/embedder topology, and stack MCP audit patching. | config, local_swap, stack_config, recall, llm_provider, mcp_audit, install, status | Next process; restart MCP and Bridge; rerun Installer if rendered interpreter paths change |
| `python_exe` | `MEM0_CODE_PYTHON_EXE`, `PLUGIN_OPTION_PYTHON_EXE` | `""` → `<mem0_install>\.venv\Scripts\python.exe` if present, otherwise current interpreter | Optional | Interpreter used for bridge spawning, Dream scheduler/worker, and status reporting. Explicit missing paths are kept with a warning. Rendered hook commands are produced by the installer and embed their own interpreter path. | config, bridge, dream/runctl, dream/scheduler, status, install | Restart Bridge; next Dream run; rerun Installer for rendered hooks |
| `mem0_factory` | `MEM0_CODE_MEM0_FACTORY`, `PLUGIN_OPTION_MEM0_FACTORY` | `mem0_local:get_memory` | Conditional for local/stack memory | Dotted `module:function` that returns a configured mem0 `Memory`. A module without `:` uses `get_memory`. The factory module can also supply `load_config()` for `llm.base_config="auto"`. | local_swap, stack_config, llm_provider, status (via stack) | Next hook/worker/Dream; restart MCP and Bridge |
| `shared_dir` | `MEM0_CODE_SHARED_DIR`, `PLUGIN_OPTION_SHARED_DIR` | `""` → `data_dir.parent\shared` | Optional | Shared ledger, locks, orientation index, Dream logs/backups/cold archive/wiki, and cross-harness coordination. `~`/env expanded; relative values are left relative. Must be a string. | config, ledger, locks, orientation, Dream, capture, archive_sync, status, federation | All; existing ledger/lock data is not moved automatically |
| `user_id` | `MEM0_USER_ID`, `MEM0_CODE_USER_ID`, `PLUGIN_OPTION_USER_ID` | `""` → lower-cased OS user | Optional resolved | Memory identity for writes, reads, and Dream. Not a tool argument in the conversation MCP server. Wildcards are rejected by scope builders. Changing it makes existing points/ledger rows under the old identity invisible unless migrated. | config, provenance, capture, recall, scoping, conversation_mcp, ledger, Dream, status | All; data under the old identity is not migrated automatically |
| `machine_id` | `MEM0_CODE_MACHINE_ID`, `PLUGIN_OPTION_MACHINE_ID` | `""` → generated and persisted in `provenance.db.machines` | Optional resolved | Machine identity for provenance and archive paths. Empty triggers creation/read of the stable value in the selected data directory's registry. | config, provenance, archive, archive_sync, conversation_mcp, federation, status | All; existing `<data_dir>\archive\<machine_id>` folders keep the old id |
| `host` | `MEM0_CODE_HOST`, `PLUGIN_OPTION_HOST` | `""` → derived from `source_agent` | Optional | Host label recorded in provenance and used by reopen status. Mapping is in `HOST_FOR_SOURCE_AGENT`; unknown agents fall back to `unknown`. | config, capture, provenance, reopen, dispatcher | Next hook/worker; restart MCP |
| `source_agent` | `MEM0_CODE_SOURCE_AGENT`, `PLUGIN_OPTION_SOURCE_AGENT` | `vscode-copilot` | Optional | Live capture/harness identity used for host mapping and provenance. The installer/profile may supply a harness-specific value; an explicit config value wins over the profile default. | config, capture, archive_sync, install, dispatcher | Next hook/worker; restart MCP |

## Stack topology

`stack_topology` is a nested block. Set it in `config.json` or supply the whole block as JSON in `MEM0_CODE_STACK_TOPOLOGY` / `PLUGIN_OPTION_STACK_TOPOLOGY`. Each field is read by `recall.load_topology()`, with missing/empty values filled from the stack `config.json` and finally the fallbacks shown below. `port` and `dims` are cast to integers at use time. There is no adapter-level loopback validation for these fields; keep the host loopback for a local-only deployment.

| Key | Environment variable | Default | Required? | Description and validation | Used by | Restart / reload |
|---|---|---|---|---|---|---|
| `stack_topology.host` | Whole block only: `MEM0_CODE_STACK_TOPOLOGY` or `PLUGIN_OPTION_STACK_TOPOLOGY` | `""` → stack config → `127.0.0.1` | Conditional | Qdrant host used by cold recall and Qdrant REST helpers. No host/egress validation in config loading. | recall, stack_config, llm_provider, migrate (loopback check at CLI), status | Next hook/worker/Dream; restart MCP and Bridge |
| `stack_topology.port` | Same whole-block env | `null` → stack config → `6333` | Conditional | Qdrant port; cast to integer at use. Must be supplied when `llm.base_config="none"` and no stack config exists. | recall, stack_config, llm_provider, migrate | Next hook/worker/Dream; restart MCP and Bridge |
| `stack_topology.collection` | Same whole-block env | `""` → stack config → `mem0` | Optional | Qdrant collection name. | recall, stack_config, llm_provider, migrate | Next hook/worker/Dream; restart MCP and Bridge |
| `stack_topology.embed_model` | Same whole-block env | `""` → stack config → `BAAI/bge-small-en-v1.5` | Optional | Embedding model name used when a base config is synthesized from topology. | stack_config, recall, llm_provider | Next hook/worker/Dream; restart MCP and Bridge |
| `stack_topology.dims` | Same whole-block env | `null` → stack config → `384` | Optional | Embedding dimension; cast to integer at use. | stack_config, recall | Next hook/worker/Dream; restart MCP and Bridge |

## Hook, logging, and MCP audit settings

| Key | Environment variable | Default | Required? | Description and validation | Used by | Restart / reload |
|---|---|---|---|---|---|---|
| `hook_coverage` | `MEM0_CODE_HOOK_COVERAGE`, `PLUGIN_OPTION_HOOK_COVERAGE` | `medium` | Optional | Enum `minimum` / `medium` / `full`. Controls which hooks the installer renders; it does not change behavior inside an already-running hook. | install, status | Installer + reload host |
| `hook_python` | `MEM0_CODE_HOOK_PYTHON`, `PLUGIN_OPTION_HOOK_PYTHON` | `auto` | Optional | Enum `auto` / `python` / `pythonw`. Resolves the interpreter used in rendered hook commands (`pythonw` suppresses the console window on Windows). | install, platforms, status | Installer + reload host |
| `copilot_memory` | `MEM0_CODE_COPILOT_MEMORY`, `PLUGIN_OPTION_COPILOT_MEMORY` | `enabled` | Unused | Enum `enabled` / `disabled` is validated, but no adapter production code reads it. | None | None |
| `hook_log_max_chars` | `MEM0_CODE_HOOK_LOG_MAX_CHARS`, `PLUGIN_OPTION_HOOK_LOG_MAX_CHARS` | `2000` | Optional | Integer ≥ 1. Cap for the redacted, serialized payload stored in `<data_dir>\logs\hooks.jsonl`; redaction runs before truncation. `0` is rejected with a `ConfigError`. | config, dispatcher | Hook |
| `mcp_log_dir` | `MEM0_CODE_MCP_LOG_DIR`, `PLUGIN_OPTION_MCP_LOG_DIR` | `C:\temp\logs\mem0` | Optional | Non-empty path for daily `mcp-YYYY-MM-DD.jsonl` audit files. Runtime resolver order is env, plugin `config.json`, stack `config.json`, then default. Relative values in a config file resolve against that config's directory. | mcp_audit, status | Restart MCP server |
| `mcp_log_enabled` | `MEM0_CODE_MCP_LOG_ENABLED`, `PLUGIN_OPTION_MCP_LOG_ENABLED` | `true` | Optional | Boolean; enables audit writes. An env value overrides the config value inside `configure()`. | mcp_audit | Restart MCP server |
| `mcp_log_max_chars` | `MEM0_CODE_MCP_LOG_MAX_CHARS`, `PLUGIN_OPTION_MCP_LOG_MAX_CHARS` | `300` | Optional | Integer ≥ 1; runtime uses at least `16`. Bounds redacted argument excerpts and error/result summaries. | mcp_audit | Restart MCP server |
| `mcp_log_include_args` | `MEM0_CODE_MCP_LOG_INCLUDE_ARGS`, `PLUGIN_OPTION_MCP_LOG_INCLUDE_ARGS` | `true` | Optional | Boolean; controls whether allowlisted, bounded, redacted argument summaries are written. Raw payloads are never written. | mcp_audit | Restart MCP server |
| `mcp_log_retention_days` | `MEM0_CODE_MCP_LOG_RETENTION_DAYS`, `PLUGIN_OPTION_MCP_LOG_RETENTION_DAYS` | `null` | Optional | `null` or integer ≥ 0. On `configure()`, deletes only owned `mcp-YYYY-MM-DD.jsonl` files older than the limit in the resolved log directory and fallback directory. Foreign filenames are untouched. | mcp_audit | Restart MCP server |

## Warm bridge settings

| Key | Environment variable | Default | Required? | Description and validation | Used by | Restart / reload |
|---|---|---|---|---|---|---|
| `warm_bridge` | `MEM0_CODE_WARM_BRIDGE`, `PLUGIN_OPTION_WARM_BRIDGE` | `false` | Optional | Boolean; enables bridge-first retrieval and bridge spawning from hook/MCP paths. New harness data directories created by the installer seed this to `true` with a per-harness port. | local_swap, bridge, install, status | Hook (next event); restart MCP for MCP-side bridge use |
| `bridge_port` | `MEM0_CODE_BRIDGE_PORT`, `PLUGIN_OPTION_BRIDGE_PORT` | `8791` | Optional | Integer ≥ 0. Loopback HTTP port bound on `127.0.0.1`. Installer seeds new configs with `8791` (vscode-copilot), `8792` (claude-code), `8793` (codex). | bridge, local_swap, install | Bridge + MCP |
| `bridge_idle_minutes` | `MEM0_CODE_BRIDGE_IDLE_MINUTES`, `PLUGIN_OPTION_BRIDGE_IDLE_MINUTES` | `30` | Optional | Integer ≥ 0. Idle timeout after which the bridge shuts down. | bridge | Bridge |
| `bridge_fallback` | `MEM0_CODE_BRIDGE_FALLBACK`, `PLUGIN_OPTION_BRIDGE_FALLBACK` | `true` | Optional | Boolean; allows cold-path search when the warm bridge is unavailable. | local_swap | Next hook/worker; restart MCP |
| `bridge_spawn_wait_seconds` | `MEM0_CODE_BRIDGE_SPAWN_WAIT_SECONDS`, `PLUGIN_OPTION_BRIDGE_SPAWN_WAIT_SECONDS` | `0.0` | Optional | Number ≥ 0. Wait budget after spawning a bridge before falling back. | local_swap | Next hook/worker; restart MCP |
| `bridge_search_timeout_ms` | `MEM0_CODE_BRIDGE_SEARCH_TIMEOUT_MS`, `PLUGIN_OPTION_BRIDGE_SEARCH_TIMEOUT_MS` | `1500` | Optional | Integer ≥ 1. Client timeout for bridge search requests. | local_swap | Next hook/worker; restart MCP |

## Recall, session, and reinforcement settings

| Key | Environment variable | Default | Required? | Description and validation | Used by | Restart / reload |
|---|---|---|---|---|---|---|
| `top_k` | `MEM0_CODE_TOP_K`, `PLUGIN_OPTION_TOP_K` | `5` | Optional | Non-negative integer; recall results are clamped at use time to `[1, 20]`. | local_swap, dispatcher, conversation_mcp, eval | Next hook/worker; restart MCP |
| `max_context_chars` | `MEM0_CODE_MAX_CONTEXT_CHARS`, `PLUGIN_OPTION_MAX_CONTEXT_CHARS` | `4000` | Optional | Non-negative integer; recall-formatted context budget. | dispatcher, recall, local_swap | Next hook/worker; restart MCP |
| `min_query_chars` | `MEM0_CODE_MIN_QUERY_CHARS`, `PLUGIN_OPTION_MIN_QUERY_CHARS` | `20` | Optional | Non-negative integer; minimum first-prompt length for recall. The vendored core also has a `MEM0_CODE_MIN_QUERY_CHARS` fallback; the adapter trigger uses `cfg.min_query_chars`. | config, trigger, dispatcher | Next hook; restart MCP |
| `search_scope` | `MEM0_CODE_SEARCH_SCOPE`, `PLUGIN_OPTION_SEARCH_SCOPE` | `global` | Optional | Enum `global` / `repo` / `dir` / `mine`. Controls default scope filtering. A legacy `repo` value in `config.json` without `search_scope_source` is preserved as user-marked and warned about. | scoping, dispatcher, conversation_mcp, local_swap, install | Next hook; restart MCP |
| `search_scope_source` | `MEM0_CODE_SEARCH_SCOPE_SOURCE`, `PLUGIN_OPTION_SEARCH_SCOPE_SOURCE` | `default` | Optional | Enum `default` / `user`. Records whether `search_scope` is shipped default or user-selected; an env `search_scope` override sets this to `user` after merge. | config, install | Next config load/install |
| `dedupe` | `MEM0_CODE_DEDUPE`, `PLUGIN_OPTION_DEDUPE` | `0` | Optional | Integer `[0, 100]`. Similarity band for duplicate handling. When `reinforce.enabled` is also true and this is ≥ 80, a load warning is added because duplicates may be hard-deleted. | capture, dedupe, backfill | Worker |
| `dedupe_similarity_threshold` | `MEM0_CODE_DEDUPE_SIMILARITY_THRESHOLD`, `PLUGIN_OPTION_DEDUPE_SIMILARITY_THRESHOLD` | `null` | Unused | `null` or number in `[0, 1]`. Validated but no production consumer. | None | None |
| `transcript_search_roots` | `MEM0_CODE_TRANSCRIPT_SEARCH_ROOTS`, `PLUGIN_OPTION_TRANSCRIPT_SEARCH_ROOTS` | `[]` | Optional | JSON list of glob patterns with `<sid>` substituted, searched after built-in transcript locations. Must be supplied as JSON via env or a list in `config.json`. | transcript, capture, platforms | Worker; next hook for capture context |
| `memory_session_window_seconds` | `MEM0_CODE_MEMORY_SESSION_WINDOW_SECONDS`, `PLUGIN_OPTION_MEMORY_SESSION_WINDOW_SECONDS` | `900` | Optional | Integer ≥ 60. Time window used to correlate hooks with the active MCP session. | session_context, conversation_mcp, status | Restart MCP server |
| `memory_live_transcript_window_seconds` | `MEM0_CODE_MEMORY_LIVE_TRANSCRIPT_WINDOW_SECONDS`, `PLUGIN_OPTION_MEMORY_LIVE_TRANSCRIPT_WINDOW_SECONDS` | `14400` | Optional | Integer ≥ 60. Window for considering a transcript live during active-session resolution. | session_context, conversation_mcp | Restart MCP server |
| `memory_ambiguity_seconds` | `MEM0_CODE_MEMORY_AMBIGUITY_SECONDS`, `PLUGIN_OPTION_MEMORY_AMBIGUITY_SECONDS` | `5` | Optional | Non-negative integer. Recency margin used to decide whether session resolution is ambiguous. | session_context, conversation_mcp | Restart MCP server |
| `memory_manual_session_prefix` | `MEM0_CODE_MEMORY_MANUAL_SESSION_PREFIX`, `PLUGIN_OPTION_MEMORY_MANUAL_SESSION_PREFIX` | `manual-` | Optional | Non-empty string prefix for synthetic manual sessions when no active session can be resolved. | session_context, conversation_mcp | Restart MCP server |
| `max_per_session` | `MEM0_CODE_MAX_PER_SESSION`, `PLUGIN_OPTION_MAX_PER_SESSION` | `2` | Optional | Integer ≥ 1. Per-session repetition cap for recall results. | recall, local_swap | Next hook/worker; restart MCP |
| `sibling_min_score` | `MEM0_CODE_SIBLING_MIN_SCORE`, `PLUGIN_OPTION_SIBLING_MIN_SCORE` | `0.72` | Optional | Number in `[0, 1]`. Minimum similarity for sibling-session recall candidates. | recall, local_swap | Next hook/worker; restart MCP |
| `archive_sync_enabled` | `MEM0_CODE_ARCHIVE_SYNC_ENABLED`, `PLUGIN_OPTION_ARCHIVE_SYNC_ENABLED` | `true` | Optional | Boolean; master switch for stop-time archive copy and FTS indexing. `archive.enabled` must also be true for sync. | archive_sync, capture, dispatcher, conversation_mcp | Next hook/worker; restart MCP |
| `archive_sync_index_max_bytes` | `MEM0_CODE_ARCHIVE_SYNC_INDEX_MAX_BYTES`, `PLUGIN_OPTION_ARCHIVE_SYNC_INDEX_MAX_BYTES` | `33554432` | Optional | Non-negative integer (default about 32 MiB). Skip FTS re-indexing when the archived session exceeds this size; the archive append still happens. | archive_sync, archive_index | Next hook/worker; restart MCP |

### Reinforcement block (`reinforce`)

Set this block in `config.json` or as a JSON object in `MEM0_CODE_REINFORCE` / `PLUGIN_OPTION_REINFORCE`.

| Key | Environment variable | Default | Required? | Description and validation | Used by | Restart / reload |
|---|---|---|---|---|---|---|
| `reinforce.enabled` | Whole block only | `true` | Optional | Boolean. Enables recall-based reinforcement during capture. | capture, reinforce | Worker |
| `reinforce.cosine` | Whole block only | `0.90` | Optional | Number in `[0, 1]`; similarity threshold for reinforcement matching. | reinforce | Worker |
| `reinforce.scope` | Whole block only | `user` | Optional | Enum `user` / `project`; scope of reinforcement matching. | reinforce | Worker |
| `reinforce.max_candidates` | Whole block only | `10` | Optional | Positive integer; candidate cap per operation. | reinforce | Worker |
| `reinforce.recall_observed` | Whole block only | `true` | Optional | Boolean; allows recall-observed events to count toward reinforcement. | reinforce | Worker |
| `reinforce.lock_timeout_seconds` | Whole block only | `10` | Optional | Positive integer; lock acquisition timeout in seconds. | reinforce, locks | Worker |

### Mid-session recall block (`recall_mid_session`)

Set this block in `config.json` or as a JSON object in `MEM0_CODE_RECALL_MID_SESSION` / `PLUGIN_OPTION_RECALL_MID_SESSION`.

| Key | Environment variable | Default | Required? | Description and validation | Used by | Restart / reload |
|---|---|---|---|---|---|---|
| `recall_mid_session.enabled` | Whole block only | `true` | Optional | Boolean; enables automatic non-first-prompt recall. | dispatcher, trigger, status | Next hook; restart MCP for status/reporting |
| `recall_mid_session.min_prompt_chars` | Whole block only | `25` | Optional | Positive integer; prompts shorter than this only auto-recall on error tokens or orientation topic keywords. | dispatcher, trigger | Next hook |
| `recall_mid_session.min_dense_cosine` | Whole block only | `0.78` | Optional | Number in `[0, 1]`; minimum dense similarity for auto-recall hits. | dispatcher, local_swap | Next hook; restart MCP |
| `recall_mid_session.top_k` | Whole block only | `3` | Optional | Positive integer; top-k for automatic recall. | dispatcher | Next hook |
| `recall_mid_session.max_chars` | Whole block only | `1800` | Optional | Positive integer; maximum injected characters for auto-recall output. | dispatcher, recall | Next hook |
| `recall_mid_session.bridge_timeout_ms` | Whole block only | `120` | Optional | Positive integer; bridge search timeout for automatic recall. | dispatcher | Next hook |
| `recall_mid_session.max_injections_per_session` | Whole block only | `8` | Optional | Positive integer; counter stored in evidence settings per session. | dispatcher | Next hook |
| `recall_mid_session.reinject_orientation_after_compact` | Whole block only | `true` | Optional | Boolean; re-inject orientation after a compaction flag is observed. | dispatcher, orientation | Next hook |
| `recall_mid_session.ack_phrases` | Whole block only | `["ok", "okay", "k", "yes", "y", "no", "thanks", "thank you", "thx", "ty", "continue", "go ahead", "go on", "proceed", "next", "looks good", "lgtm", "sounds good", "great", "nice", "sure", "yep", "done", "cool"]` | Optional | JSON list of strings; acknowledgement-only prompts are skipped by automatic recall. Only string type is validated. | trigger | Next hook |

### On-demand recall block (`on_demand_recall`)

Set this block in `config.json` or as a JSON object in `MEM0_CODE_ON_DEMAND_RECALL` / `PLUGIN_OPTION_ON_DEMAND_RECALL`.

| Key | Environment variable | Default | Required? | Description and validation | Used by | Restart / reload |
|---|---|---|---|---|---|---|
| `on_demand_recall.enabled` | Whole block only | `true` | Optional | Boolean; enables trigger-phrase matching for non-first prompts. Has no effect on the first prompt, which uses `min_query_chars`. | trigger, local_swap | Next hook/worker; restart MCP |
| `on_demand_recall.phrases` | Whole block only | `["recall", "research memory", "search memory", "search memories", "what did we", "last time", "previous session", "remember when", "do you remember", "memory on", "check memory", "in our memory", "in my memory", "from memory", "from our memory", "what did we save"]` | Optional | JSON list of strings. `Config.trigger_regex()` builds a word-boundary, case-insensitive alternation from non-empty strings. A custom list replaces the defaults. | config, trigger, local_swap | Next hook/worker; restart MCP |

## Archive, exclusions, backfill, and eval settings

These are nested blocks. Set them in `config.json` or supply the whole block as JSON with `MEM0_CODE_ARCHIVE` / `PLUGIN_OPTION_ARCHIVE`, `MEM0_CODE_EXCLUDE` / `PLUGIN_OPTION_EXCLUDE`, `MEM0_CODE_BACKFILL` / `PLUGIN_OPTION_BACKFILL`, or `MEM0_CODE_EVAL` / `PLUGIN_OPTION_EVAL`. Individual nested names are not environment knobs.

| Key | Environment variable | Default | Required? | Description and validation | Used by | Restart / reload |
|---|---|---|---|---|---|---|
| `archive.enabled` | Whole block only | `true` | Optional | Boolean controlling raw transcript archiving in capture, archive sync, and backfill. Disabling it stops automatic archive copies; it does not delete existing archives. No type validator beyond merge behavior. | archive_sync, capture, backfill, conversation_mcp | Next hook/worker; restart MCP |
| `archive.compress` | Whole block only | `false` | Conditional (direct call only) | Boolean read by `ArchiveStore.finalize()` to gzip `events.jsonl` when finalized. No automatic production caller of `finalize()` was found; it takes effect only when invoked programmatically. | archive (`finalize`) | None for automatic pipeline |
| `archive.retention_days` | Whole block only | `null` | Conditional (direct call only) | `null` or numeric age used by `ArchiveStore.gc()` to delete finalized sessions older than the limit. No automatic production caller of `gc()` was found. `null` means no automatic deletion. | archive (`gc`) | None for automatic pipeline |
| `exclude.reasoning_text` | Whole block only | `false` | Optional | Boolean; despite the key name, a truthy value **includes** reasoning text in normalized messages. Default false excludes it. | normalizer | Worker |
| `exclude.tool_results` | Whole block only | `false` | Optional | Boolean; true replaces tool result bodies with a success/error marker in extraction messages. | normalizer | Worker |
| `exclude.injected_spans` | Whole block only | `true` | Optional | Boolean; strips previously injected recall spans (at least 30 chars, whitespace-normalized) from extraction messages and replaces them with `[mem0-recall elided]`. | normalizer | Worker |
| `exclude.memory_tool_results` | Whole block only | `true` | Optional | Boolean (validated); elides results of `memory_*` / `conversation_*` tools in extraction messages. Other `exclude` subkeys are not individually type-validated. | normalizer | Worker |
| `backfill.batch_size` | Whole block only | `1` | Unused | Present in `DEFAULTS` only; the backfill CLI uses its own chunking and arguments. Not validated or read. | None | None |
| `backfill.llm_concurrency` | Whole block only | `1` | Unused | Present in `DEFAULTS` only; not validated or read. | None | None |
| `eval.question_files` | Whole block only | `["mini.jsonl", "full-50.jsonl"]` | Unused | Present in `DEFAULTS` only. The eval CLI requires an explicit `--questions` file and does not read this key. | None | None |

## LLM provider configuration

The `llm` block configures extraction and provider selection. Set it in `config.json`, or set the whole block with JSON in `MEM0_CODE_LLM` / `PLUGIN_OPTION_LLM`. Embeddings, the vector store, and recall do not use this block; they stay on the local stack unless the inherited stack base config itself points elsewhere.

`llm.provider` is resolved as follows (`select_provider()`): explicit value other than `auto` wins (`local` is an alias of `stack`); otherwise a non-empty `base_url` selects the dialect (`anthropic` for `/v1/messages`, `/anthropic`, `/anthropic/v1`, or `api.anthropic.com`; otherwise OpenAI-compatible); otherwise `stack`. Non-`stack` providers build a mem0 `Memory` whose non-LLM sections are copied from the `llm.base_config` template.

**Key resolution order** (`llm_provider.resolve_key()`): literal `llm.api_key` → environment variable named by `llm.api_key_env` (only if the name matches `^[A-Za-z_][A-Za-z0-9_]*$`) → OS keyring service `mem0-companion`, username `llm` → empty. A malformed `api_key_env` is ignored with a warning that never echoes the value. When no key is found, a warning is logged and SDK construction receives the `not-needed` sentinel; remote auth failures surface later as `llm-auth`.

**Egress validation:** a non-loopback `llm.base_url` requires `llm.allow_cloud_egress=true`. Bedrock always requires `llm.allow_cloud_egress=true`, a non-empty `aws_region`, and a model with a valid vendor prefix (optionally behind a region prefix such as `us.`). For the direct `llm` block, `_validate_llm()` does **not** require `allow_cloud_egress` when `provider` is `openai` or `anthropic` and `base_url` is empty; the vendor SDK then uses its default cloud endpoint. Set `base_url` explicitly (use a loopback URL for local gateways) and leave `allow_cloud_egress=false` for a strictly local setup. The `llm_smart` block does enforce the vendor-cloud check when its own endpoint fields are set.

| Key | Environment variable | Default | Required? | Description and validation | Used by | Restart / reload |
|---|---|---|---|---|---|---|
| `llm.provider` | Whole `llm` JSON block only | `auto` | Optional | Enum `auto` / `stack` / `local` / `openai` / `anthropic` / `aws_bedrock`. `local` aliases `stack`. `auto` derives from `base_url` or falls back to the stack. | llm_provider, capture, conversation_mcp, Dream, status | Next hook/worker/Dream; restart MCP and Bridge |
| `llm.model` | Whole `llm` JSON block only | `""` | Conditional | Model name passed to the provider. Required in practice for `openai` / `anthropic`; for Bedrock it must carry a vendor prefix after optional region prefix. Not range-validated as a string. | llm_provider, capture, Dream, status | Next hook/worker/Dream; restart MCP |
| `llm.base_url` | Whole `llm` JSON block only | `""` | Conditional | HTTP(S) endpoint. Non-loopback hosts require `allow_cloud_egress=true`. A URL whose path ends in `/anthropic`, `/anthropic/v1`, or `/v1/messages` selects the Anthropic dialect; otherwise OpenAI-compatible. `auto` with empty URL selects the stack. | llm_provider, capture, Dream, doctor, status | Next hook/worker/Dream; restart MCP |
| `llm.base_config` | Whole `llm` JSON block only | `auto` | Optional | `auto` tries `load_config()` from `mem0_factory`, then `<mem0_install>\config.json`, then `stack_topology`; `none` uses `stack_topology` only (requires `host` and `port`); any other string is a JSON path (BOM-tolerant, `${ENV}` expanded, relative to `data_dir`). | stack_config, llm_provider, capture, conversation_mcp | Next hook/worker/Dream; restart MCP |
| `llm.api_key` | Whole `llm` JSON block only | `""` | Conditional | Literal key. Highest-priority key source. Stored in plaintext in `config.json` and any config backup; prefer an env var or the OS keyring. Never echoed by `status` or `doctor`, but the file itself is readable. | llm_provider | Next hook/worker/Dream; restart MCP |
| `llm.api_key_env` | Whole `llm` JSON block only | `MEM0_LLM_API_KEY` | Optional | Name of the environment variable holding the key; must match `^[A-Za-z_][A-Za-z0-9_]*$`. Anything key-shaped is rejected by validation / ignored with a warning, and the value is not echoed. | llm_provider, config, status, doctor | Next hook/worker/Dream; restart MCP |
| `llm.aws_region` | Whole `llm` JSON block only | `us-east-1` | Conditional for Bedrock | Region string; required non-empty when `provider=aws_bedrock`. | llm_provider, doctor | Next hook/worker/Dream; restart MCP |
| `llm.aws_profile` | Whole `llm` JSON block only | `""` | Optional | AWS SDK profile name for Bedrock; empty uses the default credential chain. | llm_provider, doctor | Next hook/worker/Dream; restart MCP |
| `llm.max_tokens` | Whole `llm` JSON block only | `4096` | Optional | Integer ≥ 1; sampling limit forwarded to the LLM. | llm_provider | Next hook/worker/Dream; restart MCP |
| `llm.temperature` | Whole `llm` JSON block only | `0.1` | Optional | Number in `[0, 2]`; sampling temperature. | llm_provider | Next hook/worker/Dream; restart MCP |
| `llm.timeout_ms` | Whole `llm` JSON block only | `60000` | Optional | Non-negative integer; client timeout in milliseconds. | llm_provider | Next hook/worker/Dream; restart MCP |
| `llm.max_retries` | Whole `llm` JSON block only | `3` | Optional | Non-negative integer; SDK retry budget. | llm_provider | Next hook/worker/Dream; restart MCP |
| `llm.concurrency` | Whole `llm` JSON block only | `1` | Optional | Integer in `[1, 3]`; validated only, no production caller found. | None | None |
| `llm.redact_home_paths` | Whole `llm` JSON block only | `true` | Optional | Boolean; before egress, replaces the user's home directory string with `~` (secrets are always redacted regardless). | llm_provider (redact_before_egress), capture, Dream, conversation_mcp | Next hook/worker/Dream; restart MCP |
| `llm.allow_cloud_egress` | Whole `llm` JSON block only | `false` | Conditional | Boolean egress gate. Required true for non-loopback `base_url`, any Bedrock provider, and (in `llm_smart`/Dream resolution) OpenAI/Anthropic vendor cloud origins. See the validation caveat above for direct `llm` with an empty `base_url`. | config, llm_provider, Dream, status, doctor | Next hook/worker/Dream; restart MCP and Bridge |
| `llm.verify_connection` | Whole `llm` JSON block only | *(absent; behaves as false)* | Optional | Not present in `DEFAULTS`, but read by `llm_provider._suppress_bedrock_test_connection()`. When exactly `true`, restores the upstream Bedrock eager connection probe instead of suppressing it. Not validated; place it inside the `llm` object if needed. | llm_provider | Next extraction/MCP restart |

### `llm_smart` (Dream smart tier)

`llm_smart` is an optional field-by-field overlay used for the Dream smart tier. Every core key defaults to `null`, meaning "inherit from `llm`", with one important exception: if `llm_smart.provider` or `llm_smart.base_url` is non-null, the endpoint fields (`provider`, `base_url`, `base_config`, `api_key`, `api_key_env`, `aws_region`, `aws_profile`) reset to the built-in `DEFAULTS["llm"]` values rather than inheriting the base `llm` endpoint and key. Non-endpoint fields still inherit from `llm` unless overridden.

When any core `llm_smart` field is non-null, `_validate_llm_smart()` resolves the section and validates it with the same rules as `llm`, including rejecting OpenAI/Anthropic vendor cloud origins with an empty `base_url` unless `allow_cloud_egress=true`. `llm_smart.reasoning` must be a boolean and `llm_smart.structured_mode` must be one of the listed enum values.

| Key | Environment variable | Default | Required? | Description and validation | Used by | Restart / reload |
|---|---|---|---|---|---|---|
| `llm_smart.provider` | Whole `llm_smart` JSON block only | `null` | Optional | `null` inherits; otherwise same enum as `llm.provider`. Any non-null value of `provider` or `base_url` triggers endpoint reset. | config, llm_provider, Dream | Next Dream run / extraction |
| `llm_smart.model` | Whole block only | `null` | Optional | `null` inherits `llm.model`; otherwise model override. | llm_provider, Dream | Next Dream run / extraction |
| `llm_smart.base_url` | Whole block only | `null` | Optional | `null` inherits; otherwise endpoint URL with the same dialect and egress validation as `llm.base_url`. Setting it resets all endpoint fields. | llm_provider, Dream | Next Dream run / extraction |
| `llm_smart.base_config` | Whole block only | `null` | Optional | `null` inherits unless endpoint reset applies (then `auto`). | llm_provider, stack_config, Dream | Next Dream run / extraction |
| `llm_smart.api_key` | Whole block only | `null` | Optional | `null` inherits unless endpoint reset applies (then empty). Plaintext risk applies if set literally. | llm_provider, Dream | Next Dream run / extraction |
| `llm_smart.api_key_env` | Whole block only | `null` | Optional | `null` inherits unless endpoint reset applies (then `MEM0_LLM_API_KEY`). Regex-validated when resolved. | llm_provider, Dream | Next Dream run / extraction |
| `llm_smart.aws_region` | Whole block only | `null` | Conditional for smart Bedrock | `null` inherits unless endpoint reset applies (then `us-east-1`); required for Bedrock. | llm_provider, Dream | Next Dream run / extraction |
| `llm_smart.aws_profile` | Whole block only | `null` | Optional | `null` inherits unless endpoint reset applies (then empty). | llm_provider, Dream | Next Dream run / extraction |
| `llm_smart.max_tokens` | Whole block only | `null` | Optional | `null` inherits; otherwise integer ≥ 1. | llm_provider, Dream | Next Dream run / extraction |
| `llm_smart.temperature` | Whole block only | `null` | Optional | `null` inherits; otherwise number in `[0, 2]`. | llm_provider, Dream | Next Dream run / extraction |
| `llm_smart.timeout_ms` | Whole block only | `null` | Optional | `null` inherits; otherwise non-negative integer. | llm_provider, Dream | Next Dream run / extraction |
| `llm_smart.max_retries` | Whole block only | `null` | Optional | `null` inherits; otherwise non-negative integer. | llm_provider, Dream | Next Dream run / extraction |
| `llm_smart.concurrency` | Whole block only | `null` | Optional | `null` inherits; otherwise integer in `[1, 3]`; validated only. | None | None |
| `llm_smart.redact_home_paths` | Whole block only | `null` | Optional | `null` inherits; otherwise boolean. Secrets are always redacted. | llm_provider, Dream | Next Dream run / extraction |
| `llm_smart.allow_cloud_egress` | Whole block only | `null` | Conditional | `null` inherits; otherwise boolean. Required true for remote base URLs, Bedrock, and OpenAI/Anthropic vendor origins with no `base_url`. | config, llm_provider, Dream | Next Dream run / extraction |
| `llm_smart.reasoning` | Whole block only | `false` | Optional | Boolean; enables reasoning-mode handling in the Dream smart client. Not inherited from `llm`. | Dream (smart tier) | Next Dream run |
| `llm_smart.structured_mode` | Whole block only | `auto` | Optional | Enum `auto` / `tool_forced` / `tool_auto` / `json_schema` / `json_object`; chooses the structured-output request strategy. Not inherited from `llm`. | Dream (smart tier) | Next Dream run |

## Dream configuration

Set the `dream` block in `config.json` or as a JSON object in `MEM0_CODE_DREAM` / `PLUGIN_OPTION_DREAM`. The `dream.enabled` default is `false`; Dream does not run automatically until enabled and scheduled or invoked. `mode` defaults to `plan` (proposals only); `commit_mode` defaults to `staged_journal` (the other implemented mode is `shadow_alias`). See [DREAM_MECHANISM.md](DREAM_MECHANISM.md) for pipeline behavior.

| Key | Environment variable | Default | Required? | Description and validation | Used by | Restart / reload |
|---|---|---|---|---|---|---|
| `dream.enabled` | Whole `dream` JSON block only | `false` | Optional | Boolean; permits automatic/scheduled Dream processing. | Dream (runctl/scheduler/CLI), capture/dispatcher gates, status | Next Dream run; hook for status/gates |
| `dream.mode` | Whole block only | `plan` | Optional | Enum `plan` / `apply`. `plan` computes proposals without applying mutations. | Dream (runctl, committer) | Next Dream run |
| `dream.commit_mode` | Whole block only | `staged_journal` | Optional | Enum `staged_journal` / `shadow_alias`. Selects the commit path. | Dream (committer) | Next Dream run |
| `dream.instructions` | Whole block only | `""` | Optional | String up to 2000 characters; operator guidance wrapped as `<operator_dream_guidance>`. Not syntax-validated beyond type/length; stored in `config.json` and backups. | Dream (prompt builder) | Next Dream run |
| `dream.orientation_enabled` | Whole block only | `true` | Optional | Boolean; controls orientation index generation and first-prompt injection. | Dream, dispatcher, orientation, status | Next hook and Dream run |
| `dream.orientation_max_chars` | Whole block only | `1800` | Optional | Positive integer; maximum orientation block length. | orientation, Dream | Next hook and Dream run |
| `dream.orientation_compact_chars` | Whole block only | `900` | Optional | Positive integer; maximum orientation block length after compaction. | orientation, Dream | Next hook and Dream run |
| `dream.orientation_max_age_days` | Whole block only | `30` | Optional | Positive integer; stale orientation age. | orientation, Dream | Next hook and Dream run |
| `dream.orientation_pins.user_profile` | Whole block only | `[]` | Optional | List of at most 5 strings, each ≤ 300 chars; pinned operator profile lines. | orientation, Dream | Next hook and Dream run |
| `dream.orientation_pins.standing_constraints` | Whole block only | `[]` | Optional | List of at most 5 strings, each ≤ 300 chars; pinned standing constraints. | orientation, Dream | Next hook and Dream run |
| `dream.active_project_window_days` | Whole block only | `30` | Optional | Positive integer; active-project lookback window. | Dream (collector/analyzer), orientation | Next Dream run |
| `dream.schedule_local_time` | Whole block only | `02:30` | Optional | String (validator checks string type only). Used by Dream scheduler to render the Windows task trigger; use `HH:MM`. Changing it does not rewrite an installed task until `dream schedule --install` is rerun. | dream/scheduler | Rerun `dream schedule --install` (new scheduler artifacts); next run for status |
| `dream.idle_trigger_enabled` | Whole block only | `true` | Optional | Boolean; enables idle-triggered Dream runs. | Dream (runctl/autoschedule), status | Next Dream run |
| `dream.volume_trigger_count` | Whole block only | `40` | Optional | Positive integer; pending-memory volume trigger. | Dream (autoschedule/runctl) | Next Dream run |
| `dream.min_interval_hours` | Whole block only | `6` | Optional | Positive integer; minimum interval between automatic runs. | Dream (autoschedule/runctl) | Next Dream run |
| `dream.idle_quiet_seconds` | Whole block only | `300` | Optional | Positive integer; required agent idle quiet period for idle trigger. | Dream (quiescence) | Next Dream run |
| `dream.scheduled_quiet_seconds` | Whole block only | `60` | Optional | Positive integer; required quiet period for scheduled runs. | Dream (quiescence) | Next Dream run |
| `dream.session_cooldown_seconds` | Whole block only | `900` | Optional | Positive integer; per-session cooldown between runs. | Dream (runctl) | Next Dream run |
| `dream.slice_tail_chars` | Whole block only | `3000` | Optional | Positive integer; transcript tail size used in evidence slices. | Dream (collector) | Next Dream run |
| `dream.slice_claim_max_chars` | Whole block only | `6000` | Optional | Positive integer; maximum claimed slice length. | Dream (collector) | Next Dream run |
| `dream.stage_budget_share` | Whole block only | `{"2B.transcript": 0.30, "2B.recall": 0.10, "7A": 0.10}` | Optional | JSON object of stage name → number in `(0, 1]`, with total ≤ 0.9. Keys must be non-empty. Supplying a mapping replaces the default map. | Dream (budget planning) | Next Dream run |
| `dream.max_verifications_per_run` | Whole block only | `40` | Optional | Positive integer; verification work cap. | Dream (runtime) | Next Dream run |
| `dream.max_recall_verifications_per_run` | Whole block only | `20` | Optional | Positive integer; recall verification cap. | Dream (runtime) | Next Dream run |
| `dream.tight_cosine_threshold` | Whole block only | `0.88` | Optional | Number in `[0, 1]`; tight cluster threshold. | Dream (cluster/analysis) | Next Dream run |
| `dream.theme_cosine_threshold` | Whole block only | `0.80` | Optional | Number in `[0, 1]`; theme cluster threshold. | Dream (cluster/analysis) | Next Dream run |
| `dream.synthesis_min_sources` | Whole block only | `3` | Optional | Positive integer; minimum distinct sources for synthesis. | Dream (analysis/validator) | Next Dream run |
| `dream.synthesis_min_sessions` | Whole block only | `2` | Optional | Positive integer; minimum distinct sessions for synthesis. | Dream (analysis/validator) | Next Dream run |
| `dream.max_cluster_size` | Whole block only | `20` | Optional | Positive integer; maximum members per emitted cluster. Oversized union-find components are split deterministically. | Dream (collector) | Next Dream run |
| `dream.max_cluster_prompt_tokens` | Whole block only | `8000` | Optional | Positive integer; cap on estimated cluster prompt tokens. Oversized multi-member clusters are recursively split. | Dream (collector) | Next Dream run |
| `dream.max_clusters_per_run` | Whole block only | `25` | Optional | Positive integer; selected uncached cluster cap after cache checks. | Dream (collector/runtime) | Next Dream run |
| `dream.stage_output_tokens` | Whole block only | See defaults below | Optional | JSON object mapping non-empty prompt key strings to positive integer output caps. Configured prompt keys override defaults; unspecified default keys remain. | Dream (runner/client/budget) | Next Dream run |
| `dream.max_synthesis_calls_per_run` | Whole block only | `10` | Optional | Positive integer; attempted Stage 5 call cap for fresh memos. Reaching the cap does not itself mark the run partial. | Dream (runtime) | Next Dream run |
| `dream.max_procedure_calls_per_run` | Whole block only | `10` | Optional | Positive integer; attempted Stage 6 call cap for fresh memos. Reaching the cap does not itself mark the run partial. | Dream (runtime) | Next Dream run |
| `dream.max_mutations_per_run` | Whole block only | `50` | Optional | Positive integer; total mutation cap. | Dream (committer/validator) | Next Dream run |
| `dream.max_decay_mutations_per_run` | Whole block only | `500` | Optional | Positive integer; decay mutation cap. | Dream (decay stage) | Next Dream run |
| `dream.max_label_mutations_per_run` | Whole block only | `200` | Optional | Positive integer; label mutation cap. | Dream (label stage) | Next Dream run |
| `dream.max_archive_fraction` | Whole block only | `0.25` | Optional | Number in `[0, 1]`; maximum fraction of active points archived in a run. | Dream (validator/committer) | Next Dream run |
| `dream.max_dream_to_atomic_char_ratio` | Whole block only | `0.65` | Optional | Number in `[0, 1]`; maximum synthesized-to-atomic character ratio. | Dream (validator) | Next Dream run |
| `dream.max_wall_seconds` | Whole block only | `10800` | Optional | Positive integer; wall-clock limit for a run. | Dream (runtime) | Next Dream run |
| `dream.max_input_tokens_per_run` | Whole block only | `60000` | Optional | Positive integer; input-token budget. | Dream (runtime) | Next Dream run |
| `dream.max_output_tokens_per_run` | Whole block only | `15000` | Optional | Positive integer; output-token budget. | Dream (runtime) | Next Dream run |
| `dream.max_smart_input_tokens_per_run` | Whole block only | `40000` | Optional | Positive integer; smart-tier input budget. | Dream (runtime) | Next Dream run |
| `dream.min_free_ram_mb` | Whole block only | `4096` | Optional | Positive integer; preflight minimum free RAM in MiB. | Dream (runctl/preflight) | Next Dream run |
| `dream.cpu_threads` | Whole block only | `2` | Optional | Positive integer; CPU thread budget reported/used by Dream. | Dream (runtime) | Next Dream run |
| `dream.inter_call_delay_ms` | Whole block only | `250` | Optional | Positive integer; delay between LLM calls. | Dream (runtime/llm) | Next Dream run |
| `dream.decay_after_days` | Whole block only | `90` | Optional | Positive integer; age before importance decay begins. | Dream (decay stage) | Next Dream run |
| `dream.decay_floor` | Whole block only | `0.40` | Optional | Number in `[0, 1]`; minimum importance after decay. | Dream (decay stage) | Next Dream run |
| `dream.derivable_decay_days` | Whole block only | `14` | Optional | Positive integer; decay window for derivable memories. | Dream (decay stage) | Next Dream run |
| `dream.derivable_archive_days` | Whole block only | `30` | Optional | Positive integer; archive window for derivable memories. | Dream (decay/archive stage) | Next Dream run |
| `dream.stale_archive_days` | Whole block only | `180` | Optional | Positive integer; archive window for stale memories. | Dream (archive stage) | Next Dream run |
| `dream.snapshot_retention_count` | Whole block only | `5` | Optional | Positive integer; number of Dream snapshots/ledger backups retained. | Dream (committer/runctl) | Next Dream run |
| `dream.allow_hard_delete` | Whole block only | `false` | Optional | Boolean; gates hard-delete garbage collection (`dream gc`). Default false makes GC a no-op or report-only until enabled. | Dream (gc) | Next Dream run/CLI |
| `dream.hard_delete_retention_days` | Whole block only | `90` | Optional | Positive integer; age of archived points eligible for GC. | Dream (gc) | Next Dream run/CLI |
| `dream.wiki_enabled` | Whole block only | `false` | Optional | Boolean; enables wiki page generation and exposes `wiki_list`/`wiki_read` in the conversation MCP tool list. Tool list caching means MCP restart is needed to add/remove those tools. | Dream (wiki), conversation_mcp | Next Dream run; restart MCP server |
| `dream.wiki_max_lines_per_page` | Whole block only | `600` | Optional | Positive integer; wiki page size limit. | Dream (wiki) | Next Dream run |

Default `dream.stage_output_tokens` values are:

```text
2B.transcript 800
2B.recall 400
2B.triage 800
2C.reask 800
3.consolidate 1000
4.reflect 1600
5.synthesis 1000
5.refresh 1000
6.procedure 1400
7A.categories 800
7B.orientation 1200
```

Each cap is passed to the token-budget output gate and the LLM client for its prompt key. `dream_config_warnings(cfg)` returns non-fatal warnings when input, output, or smart-input budgets exceed 10 times their design defaults (600000, 150000, and 400000 tokens), `max_clusters_per_run` exceeds 100, `max_verifications_per_run` exceeds 200, `slice_tail_chars` exceeds 12000, or `slice_claim_max_chars` exceeds 24000. Dream run results include `warnings`, and each warning is logged as `dream_config_warning` without blocking the run.

## Validated but currently unused keys

The following keys exist in `DEFAULTS` and are loaded (some validated), but no production behavior reads them in this checkout:

- `copilot_memory` — validated enum; no consumer.
- `dedupe_similarity_threshold` — validated `null` or `[0, 1]`; no consumer.
- `llm.concurrency` and `llm_smart.concurrency` — validated `[1, 3]`; no client code applies it.
- `backfill.batch_size` and `backfill.llm_concurrency` — present in `DEFAULTS`; the backfill implementation does not read them and has its own CLI arguments/chunking.
- `eval.question_files` — present in `DEFAULTS`; the eval CLI requires `--questions` and ignores this key.
- `archive.compress` and `archive.retention_days` — read only inside `ArchiveStore.finalize()` and `ArchiveStore.gc()`. Those methods exist and are exercised by tests, but no automatic adapter caller invokes them; in the normal runtime these keys have no effect.
- `SectionView.keyring_users` — defined in `llm_provider.py` but unused; key resolution always uses keyring service `mem0-companion`, username `llm`.

Related implementation caveats that are not extra config keys:

- `dream.schedule_local_time` validation does not enforce `HH:MM` syntax; the scheduler's rendering expects that form.
- `dream.instructions` accepts any string up to 2000 characters and is passed as operator guidance; it is not a secret store and is visible in `config.json` and backups.
- Changing `mcp_log_*` keys does not update an already-running MCP server; restart it.
- Changing rendered hook settings (`hook_coverage`, `hook_python`) requires rerunning the installer; the hook files contain the rendered command.

## Runtime environment variables outside `config.json`

These variables are read directly by adapter or vendored core code and are not represented by a top-level `config.json` key. Unless stated otherwise, changing them requires restarting the process that reads them (or simply starting a new hook/worker/CLI process).

### Data directory, identity, and harness detection

| Variable | Default / behavior | Read by | Notes |
|---|---|---|---|
| `MEM0_CODE_DATA_DIR`, `PLUGIN_OPTION_DATA_DIR` | Unset → `config.json` `data_dir` → default data dir | config, dispatcher (`--plugin-data-dir` sets this before load), status/MCP `--data-dir` | Also affects where `config.json` is read. |
| `MEM0_PLUGIN_DATA_DIR`, `PLUGIN_DATA`, `CLAUDE_PLUGIN_DATA` | Unset → `~/.mem0/vscode-copilot-plugin` (or harness-specific core default) | core `memory_core.data_dir()`, mcp_audit fallback | Lower precedence than `MEM0_CODE_DATA_DIR` in the core. |
| `MEM0_USER_ID` | Unset → config `user_id` resolution | config (`user_id` override), core fallback | Wildcards are rejected by scope builders. |
| `MEM0_RESOLVED_USER_ID` | Unset | core `user_id()` fallback | Read after `MEM0_USER_ID`; adapter normally uses `cfg.user_id`. |
| `PLUGIN_OPTION_USER_ID`, `CLAUDE_PLUGIN_OPTION_USER_ID` | Unset | core `_plugin_option` fallback | Generic plugin-option aliases for core fallback paths. |
| `MEM0_PROJECT_ID` | Unset | core legacy project-id resolution | Used by vendored core's legacy repo/project mapping; adapter project resolution normally derives from git. |
| `USERPROFILE`, `HOME` | OS values | platforms, config default home | Used to derive default data dir and expand `~`; change before process start. |
| `USERNAME`, `USER`, `LOGNAME` | OS values | `config.default_user_id()` | Lower-cased to derive the default `user_id` only when `user_id` is empty. |
| `CLAUDE_CONFIG_DIR` | `~/.claude` | transcript resolver, harnesses (marker), platforms | Marker `CLAUDE_PROJECT_DIR` or `CLAUDE_PLUGIN_ROOT` selects the claude-code profile; `CLAUDE_CONFIG_DIR` changes Claude transcript root. |
| `CLAUDE_PROJECT_DIR`, `CLAUDE_PLUGIN_ROOT` | Unset | harnesses, core legacy MCP | Harness detection markers; `CLAUDE_PROJECT_DIR` is also used by legacy MCP repo resolution. |
| `CODEX_HOME`, `CODEX_SANDBOX` | `~/.codex` for `CODEX_HOME` | transcript resolver, harnesses | Either marker selects the codex profile. |
| `COPILOT_CLI`, `COPILOT_AGENT` | Unset | harnesses | Either marker selects the copilot-cli profile. |
| `PROCESSOR_ARCHITECTURE` | OS value | platforms/install interpreter helpers | Affects Windows architecture detection where used by installer/platform code. |

### Scheduling, hook, and worker controls

| Variable | Default / behavior | Read by | Notes |
|---|---|---|---|
| `MEM0_CODE_AUTO_FLUSH` | Default enabled; `false`, `0`, `no`, `off`, or empty disables | core `hook_runner`, `autoschedule` | Kill switch for automatic flush schedules. |
| `MEM0_CODE_IDLE_FLUSH_SECONDS` | `300`; `0` disables idle scheduling; invalid or negative falls back to `300` | core `hook_runner`, `autoschedule` | Integer seconds. |
| `MEM0_CODE_STACK_PROBE` | Off; enabled only for `1`, `true`, `yes`, `on` | autoschedule | Opt-in stack readiness probe. |
| `MEM0_CODE_STALE_FLUSH_SECONDS` | `600`; invalid or non-positive falls back to `600` | handoff | Age at which an owner-stale `.running` handoff is recoverable. |
| `MEM0_CODE_LATE_TRANSCRIPT_RETRY` | `1`; `-1` disables | core `flush_worker` | Number of late-transcript retries for a failed flush handoff. |
| `MEM0_CODE_HANDOFF_PATH` | Set internally by `flush_worker` when launching a worker | core `memory_core.flush_session` / worker | Internal handoff path; not intended as an operator setting. |
| `MEM0_CODE_EXTRACTION_WAIT_SECONDS` | `120` | core `memory_core`, `flush_worker` | Wait budget for an in-flight extraction. |
| `MEM0_CODE_EVENT_POLL_SECONDS` | `1`, with a minimum of `0.1` | core `memory_core` | Poll interval while waiting for extraction events. |
| `MEM0_CODE_SYNC_FLUSH` | Unset; exact `"1"` takes the synchronous core flush path | core `hook_runner` | Diagnostic/override path; normally asynchronous handoff. |
| `MEM0_CODE_MIN_QUERY_CHARS` | `20` | core `hook_runner` | Core fallback for first-prompt search length; adapter trigger uses `min_query_chars`. |
| `MEM0_CODE_SEARCH_ONCE_PER_SESSION` | `false` | core `memory_core` | Core legacy single-search gate. |
| `MEM0_CODE_SEARCH_SCOPE` | Core default scope (`repo` in vendored core unless a plugin option supplies another valid scope) | core `memory_core.search_scope()` | Adapter scope resolution uses `cfg.search_scope`; this is a core/legacy fallback. |
| `MEM0_PLUGIN_HARNESS`, `MEM0_PLUGIN_SOURCE_TAG`, `MEM0_PLUGIN_ENV_PREFIX`, `MEM0_PLUGIN_DATA_DIR_NAME` | Set by the worker launcher | core `flush_worker` | Internal worker identity/data-dir environment. |
| `MEM0_SESSION_ID`, `MEM0_CODE_SESSION_ID` | Unset | session_context | Session correlation; blank, `*`, and `**` are ignored. |
| `MEM0_EVAL_MODEL` | Unset | eval CLI / stack override | Set by `eval --model` as a process-local override; not a persistent config key. |

### Telemetry and legacy cloud controls

| Variable | Behavior | Read by | Notes |
|---|---|---|---|
| `MEM0_TELEMETRY` | Forced to `false` by `mem0_adapter/__init__.py` and `platforms.disable_mem0_telemetry()` before mem0 imports; vendored `telemetry.is_enabled()` is patched to return false | adapter import, platforms, vendored telemetry | Setting it to `true` in the shell does not re-enable telemetry in adapter processes. |
| `MEM0_API_URL` | Default `http://127.0.0.1:1` in vendored core; environment can override | low-level vendored `memory_core` helpers (`flush_session`, `search_memories`, deletion, ping) | The adapter's local_swap rebinds the high-level entry points, but raw/core helpers still read this env variable. Do not point it at a remote service; see [SECURITY.md](SECURITY.md). |
| `MEM0_API_KEY`, `PLUGIN_OPTION_API_KEY`, `CLAUDE_PLUGIN_OPTION_API_KEY`, `CLAUDE_PLUGIN_OPTION_MEM0_API_KEY` | Ignored by the local adapter; each is warned about once by `local_swap._local_api_key()` and a local sentinel is returned | local_swap, core legacy `api_key()` | A real cloud Mem0 key is treated as a misconfiguration on a no-cloud workstation. |
| `PLUGIN_OPTION_<NAME>`, `CLAUDE_PLUGIN_OPTION_<NAME>` | Generic core `_plugin_option` fallbacks for some core options (for example `search_scope`, `user_id`) | core `memory_core` | The adapter's config loader only recognizes top-level `MEM0_CODE_*` and `PLUGIN_OPTION_*` names from `DEFAULTS`. |
| `MEM0_CODE_MCP_LOG_*`, `PLUGIN_OPTION_MCP_LOG_*` | Overrides for the MCP audit switches and directory (see [Hook, logging, and MCP audit settings](#hook-logging-and-mcp-audit-settings)) | mcp_audit | The audit configure step caches these values at process start. |

## Complete example configuration

The following is a valid, local-first configuration showing the commonly changed settings. Unknown keys are preserved by the loader, but the keys below are all recognized in this version.

```json
{
  "data_dir": "C:\\Users\\<user>\\.mem0\\vscode-copilot-plugin",
  "mem0_install": "C:\\git\\ad-hoc\\mem0-install",
  "python_exe": "",
  "mem0_factory": "mem0_local:get_memory",
  "shared_dir": "",
  "warm_bridge": true,
  "bridge_port": 8791,
  "bridge_idle_minutes": 30,
  "bridge_fallback": true,
  "search_scope": "global",
  "top_k": 5,
  "max_context_chars": 4000,
  "min_query_chars": 20,
  "hook_coverage": "medium",
  "hook_python": "auto",
  "hook_log_max_chars": 2000,
  "mcp_log_dir": "C:\\temp\\logs\\mem0",
  "mcp_log_enabled": true,
  "mcp_log_max_chars": 300,
  "mcp_log_include_args": true,
  "mcp_log_retention_days": 14,
  "stack_topology": {
    "host": "127.0.0.1",
    "port": 6333,
    "collection": "mem0",
    "embed_model": "BAAI/bge-small-en-v1.5",
    "dims": 384
  },
  "llm": {
    "provider": "auto",
    "base_url": "http://127.0.0.1:3030",
    "model": "",
    "base_config": "auto",
    "api_key_env": "MEM0_LLM_API_KEY",
    "allow_cloud_egress": false,
    "redact_home_paths": true
  },
  "dream": {
    "enabled": false,
    "mode": "plan",
    "commit_mode": "staged_journal",
    "schedule_local_time": "02:30",
    "wiki_enabled": false
  }
}
```

A minimal remote-provider example (requires explicit egress permission and an explicit endpoint; keep the key out of the file when possible):

```json
{
  "llm": {
    "provider": "openai",
    "base_url": "https://api.openai.com/v1",
    "model": "gpt-4.1-mini",
    "api_key_env": "MEM0_LLM_API_KEY",
    "allow_cloud_egress": true,
    "redact_home_paths": true
  }
}
```

## Inspecting and validating configuration

All commands run from the repository root unless noted. Use the interpreter that runs the adapter (the stack or repository venv as appropriate).

1. **Show the resolved, masked configuration and paths.** Status masks credential-looking keys and inline secret patterns:

   ```powershell
   python -m mem0_adapter.status --json
   python -m mem0_adapter.status --paths
   ```

   `config_warnings` in the report lists unknown keys, bad env coercions, missing `python_exe`, legacy scope notices, and related warnings. `config` is the redacted merged view.

2. **Validate config loading without starting long-lived services.**

   ```powershell
   python -m mem0_adapter.status --paths
   ```

   `load_config()` raises on a domain violation; `status` uses `load_config_safe()` and reports the resulting warning instead of crashing. For a strict validation check in a script, call `load_config()` directly:

   ```powershell
   python -c "from mem0_adapter.config import load_config; c=load_config(); print(c.warnings)"
   ```

3. **Probe the configured extraction LLM** (this sends one minimal request through the configured provider; see [SECURITY.md](SECURITY.md) before permitting egress):

   ```powershell
   python -m mem0_adapter doctor --llm
   python -m mem0_adapter doctor --llm --json
   ```

4. **Inspect Dream configuration and scheduling status.**

   ```powershell
   python -m mem0_adapter dream status --json
   python -m mem0_adapter dream schedule --status --json
   ```

5. **Apply changes and restart only what needs it.** Classify the changed key using the [Restart and reload model](#restart-and-reload-model):

   - Hook-only settings take effect on the next hook event.
   - MCP settings require restarting the conversation MCP server/chat connection.
   - Bridge settings require restarting the bridge process.
   - Rendered hook settings require rerunning the installer and reloading the host.
   - Data-directory, identity, and shared-directory changes require restarting all processes and planning any data move; existing files are not moved automatically.

## Cross-references

- [ARCHITECTURE.md](ARCHITECTURE.md) — component responsibilities and process boundaries.
- [DATA_FLOW.md](DATA_FLOW.md) — where each setting is consumed along the request path.
- [DREAM_MECHANISM.md](DREAM_MECHANISM.md) — how the `dream` block drives pipeline behavior.
- [SECURITY.md](SECURITY.md) — storage locations, key handling, redaction, and egress caveats.
- [IMPLEMENTATION_STATUS.md](IMPLEMENTATION_STATUS.md) — source-verified feature matrix, status classification, discrepancy report, and live-verification gaps.
- [TROUBLESHOOTING.md](TROUBLESHOOTING.md) — symptom-driven diagnosis using `status` and `doctor`.
- [DEPLOYMENT_OPERATIONS.md](DEPLOYMENT_OPERATIONS.md) — installation and operational procedures.
