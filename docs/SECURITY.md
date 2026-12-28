# Security Guide

> **Audience:** users, administrators, and reviewers who need to understand where Mem0 Companion stores information, what can leave the local machine, and which security controls are actually implemented.
>
> **Scope and honesty:** this document is based on the source code in this repository. It does not claim privacy guarantees that the code does not enforce. Where a control is partial, best-effort, or has a known gap, that is stated explicitly.

## Table of contents

- [Security model and trust assumptions](#security-model-and-trust-assumptions)
- [Where information is stored](#where-information-is-stored)
- [Does data leave the local machine?](#does-data-leave-the-local-machine)
- [External services that can receive information](#external-services-that-can-receive-information)
- [API key handling](#api-key-handling)
- [Redaction and secret handling](#redaction-and-secret-handling)
- [Access controls and isolation](#access-controls-and-isolation)
- [Backup security](#backup-security)
- [Memory deletion and retention](#memory-deletion-and-retention)
- [Prompt-injection and memory-integrity considerations](#prompt-injection-and-memory-integrity-considerations)
- [Residual risks and limitations](#residual-risks-and-limitations)
- [Security checklist for operators](#security-checklist-for-operators)

## Security model and trust assumptions

Mem0 Companion is designed as a **single-user, local-first** memory layer. Its security model assumes:

- The workstation and the OS user account are trusted.
- Host applications (VS Code, Copilot CLI, Claude Code, Codex, or another configured harness) and the local mem0 stack are trusted.
- Files under the user's profile and the configured data directories are protected by OS account permissions and, where required, full-disk or folder encryption.
- The host model's own network behavior is governed by the host application, not by this adapter.

The adapter does **not** implement:

- multi-tenant authentication or authorization;
- encryption at rest for databases, archives, logs, backups, or configuration;
- authentication on the loopback bridge HTTP server;
- a general network firewall;
- a full data-loss-prevention (DLP) scanner.

Anyone who can run code as the same OS user, read the data directories, or connect to loopback services can read the stored memories, transcripts, logs, and configuration. Use OS access controls and disk encryption as the primary protection for data at rest.

## Where information is stored

All paths below are relative to `data_dir`, `shared_dir`, or the user's home/AppData/stack locations as noted. The default `data_dir` is `%USERPROFILE%\.mem0\vscode-copilot-plugin`; the default `shared_dir` is the sibling `.mem0\shared` directory. Per-harness data directories can also exist (`vscode-copilot-plugin`, `claude-code-plugin`, `codex-plugin`) and share `shared_dir`.

### Data directory (`<data_dir>`)

| Path | What can be stored | Sensitivity notes |
|---|---|---|
| `config.json` | All adapter settings, including `user_id`, `host`, paths, stack topology, Dream instructions, and (if used) a literal `llm.api_key` | Plaintext. Prefer `api_key_env` or the OS keyring instead of a literal key. Backups of this file can also contain the key. |
| `install-state.json` | Installer version, install timestamp, recorded parameters, resolved interpreter | Reveals local paths and installation details. Not mode-hardened by the installer. |
| `provenance.db` (+ `-wal`, `-shm`) | SQLite `machines`, `sessions`, `memories`, `dup_marks`, `tombstones`, `sync_log`: session titles, workspace paths, repo roots, git remotes/branches, host/source agent, tags, memory-to-session links, lifecycle/tombstone data | Plaintext; contains project and usage metadata even after a memory is deleted (tombstones and history remain). |
| `evidence.sqlite3` (+ `-wal`, `-shm`) | SQLite `events` (prompt/assistant/tool/subagent events as JSON), `session_scopes`, `flushes`, `retrievals` (including injected memory text), `operations`, `settings` | Prompts and assistant stop messages are redacted before evidence writes; tool payloads are bounded but not run through the redactor, so tool output/commands can retain secrets or sensitive data. Retrieval rows can contain recalled memory text. |
| `archive-index.db` | FTS5 full-text index over archived transcripts | Contains transcript-derived text. Rebuildable, not a redaction layer. |
| `history.db` | Stack/mem0 history database when synthesized from `stack_topology` | Stack-owned memory history; content depends on the stack. |
| `bridge.lock`, `bridge.spawn` | Warm bridge single-instance lock and spawn metadata | Operational metadata. |
| `flush-worker.log` | Detached flush-worker output/error log | Error text can contain paths, commands, or exception details; not a guarantee of secret scrubbing. |
| `plugin-errors.log` | Hook/dispatcher/autoschedule error lines | Written as raw `ExceptionType: message` text at the data-dir root. Not scrubbed. `status` expects a copy under `logs\plugin-errors.log`, but the actual writers use the root path. |
| `logs\hooks.jsonl` | Redacted, bounded one-line record of each hook payload, plus action, size, console/process diagnostics | Redaction runs on serialized JSON before truncation; the remainder is still sensitive usage/transcript data. |
| `logs\bridge.log` | Warm bridge startup, shutdown, and error messages | Does not log search queries in the bridge server, but error text can contain local paths. |
| `logs\mcp\` | Fallback MCP audit directory when the primary audit directory is unavailable | Contains daily audit JSONL files (see below). |
| `pending\` | Handoff JSON snapshots and `.running` files for detached flush workers | Can include session/workspace/repo context and handoff metadata. |
| `archive\<machine_id>\<session_id>\events.jsonl` | Byte-identical appended copy of the live transcript (or `messages.jsonl` for message-only archives such as Codex), plus `meta.json` and `checkpoints\cp-<n>.json` | **Raw transcripts.** Archived bytes are copied verbatim without secret redaction. Tool outputs, prompts, paths, and any secrets in the transcript remain. |
| `renders\`, `reports\` | Generated render/report artifacts | Content depends on the operation; may include memory/transcript excerpts. |
| `migrate-backups\<timestamp>\` | Copies of `config.json`, `provenance.db`, `archive-index.db`, an adapter config copy when applicable, and `migrate-journal.json` | Plaintext backups; `config.json` can contain a literal API key. `migrate` also takes a Qdrant collection snapshot. |
| `api-key` | Legacy key cache written by vendored `memory_core.cache_plugin_api_key()` with `0o600` via temp-and-replace | The adapter dispatcher does not call this path; it can exist from legacy core usage. Do not place a cloud key here for a local-only setup. |
| `telemetry-salt`, `telemetry.jsonl`, `telemetry-identity.json` | Vendored telemetry spool/salt paths | Code paths exist, but telemetry is hard-disabled in adapter processes (`MEM0_TELEMETRY=false` and patched `telemetry.is_enabled()`), so these should not be produced by the adapter. Verify their absence if in doubt. |

### Shared directory (`<shared_dir>`)

| Path | What can be stored | Sensitivity notes |
|---|---|---|
| `memory-ledger.db` | SQLite ledger: memory state, encounters, edges, Dream counters/runs/checkpoints/cluster cache/artifacts/lineage/proposals/journal/open questions/topic pages | Plaintext and central to Dream. Contains memory IDs, candidate text/proposals, lineage, journal before/after images, and operator influence. |
| `locks\` | `qdrant-write.lock`, `dream.lock`, `alias-insert.lock`, `alias-swap.barrier` | Concurrency coordination only, not authentication. |
| `dream\dream-index.<safe_user>.json` | Orientation index: curated memories, pins, project entries, topic triggers, citations | Plaintext; injected into prompts. |
| `dream\logs\dream.jsonl` (+ `.1` … `.4`) | Rotated Dream run logs (redacted strings, bounded) | Redacted recursively to 300 chars per string; rotation at 10 MB with 4 backups. Do not treat as fully insensitive. |
| `dream\backups\memory-ledger-<run_id>.db` | SQLite backup of the ledger taken before Dream commits | Plaintext ledger backup; retained according to `dream.snapshot_retention_count` (best effort). |
| `dream\tmp\<run_id>\` | Temporary run data | Depends on the run; may contain transcript/memory slices. |
| `dream\cold-archive\YYYY-MM.jsonl.gz` | Gzip of points purged by Dream GC | Gzip is compression, **not** encryption. Purged content remains readable here. |
| `dream\task.xml` | Windows Task Scheduler XML for the Dream schedule | Reveals interpreter, adapter path, and configuration paths. |
| `dream\wiki\<safe_user>\*.md` | Dream wiki pages with front matter and citations | Plaintext synthesized knowledge when `dream.wiki_enabled` is true. |

### MCP audit log, host files, and stack files

| Location | What can be stored | Sensitivity notes |
|---|---|---|
| `C:\temp\logs\mem0\mcp-YYYY-MM-DD.jsonl` (default) or `<data_dir>\logs\mcp\` fallback | One JSON line per MCP tool call (`mem0-local` and `mem0-companion`), `initialize`, status, duration, connection ID, and allowlisted, redacted, bounded argument/result/error summaries | The default directory is outside the user profile; its inherited filesystem ACLs can be broader than `.mem0`. Set `mcp_log_dir` to a user-private path and/or `mcp_log_retention_days`. Raw payloads are not logged, but summaries and metadata are. |
| `~/.copilot/hooks/mem0-adapter.json`, `<harness hooks files>` | Managed hook definitions with interpreter and adapter paths, coverage, and data-dir argument | Contains local paths, not memory content. |
| `~/.copilot/mcp-config.json`, `%APPDATA%\Code\User\mcp.json`, `~/.claude.json`, `~/.claude/settings.json`, `~/.codex/config.toml`, `~/.codex/hooks.json` | Installer-managed MCP server entries and hooks; can contain exact Python interpreter and data-dir paths | The installer merges managed blocks and creates `.mem0-companion.bak` / `.bak` backups; it refuses to overwrite files it does not own. |
| `config.json.<stamp>.bak`, `mcp.json.<server>.bak`, `mcp.json...bak-<UTC>`, `*.mem0-companion.bak`, `settings.json.mem0-companion.bak`, `config.toml.mem0-companion.bak` | Installer/scope-upgrade backups of host and adapter config | Plaintext; `config.json` backup can contain a literal LLM key. |
| Stack installation (`mem0_install`, default `C:\git\ad-hoc\mem0-install`) | Stack `config.json`, Qdrant storage/collection data, stack `history.db`, optionally patched `mem0_mcp.py` + `mem0_mcp.py.bak`, and copied `mcp_audit.py` | Qdrant points contain memory text plus metadata and embeddings. Stack config can point to endpoints of its own. |
| Patched gateway extension (`~/.vscode/extensions/.../dist/extension.js` and `.mem0-orig.bak`) | When `scripts\patch_copilot_gateway.py --apply` is used, the patched gateway bundle and its original backup | Modifies a third-party extension bundle; it does not change where memory data is stored, but the patched extension participates in model traffic. Review before applying. |
| OS keyring | Optional LLM key under service `mem0-companion`, username `llm` | Stored by the OS keyring provider; not in the `.mem0` tree. The adapter never reads the key value into logs or status output. |

## Does data leave the local machine?

### Default local-only behavior

In the default configuration, the memory pipeline is intended to stay on the local machine:

- **Telemetry is hard-disabled.** `adapter/mem0_adapter/__init__.py` and `platforms.disable_mem0_telemetry()` set `MEM0_TELEMETRY=false` before mem0 imports. The vendored `telemetry.py` has PostHog URLs neutralized to loopback and `POSTHOG_API_KEY=""`; its `is_enabled()` is patched to always return `False`.
- **Mem0 cloud is swapped out.** `local_swap.apply()` rebinds `memory_core.api_key`, `flush_session`, `search_memories`, `_doctor_mem0_authentication`, and `forget_remote_repo` to local implementations; the local key function warns about and ignores real cloud Mem0 keys; `memory_core.DEFAULT_API_URL` is `http://127.0.0.1:1`.
- **Static and runtime tests guard the source tree.** `scripts/sync_core.py --audit` scans every Python string token under `adapter/` against allowed loopback hosts and rejects known cloud hosts; runtime tests in `tests/unit/test_no_cloud*.py` and `test_secret_hygiene.py` enforce that key paths do not open non-loopback sockets.
- **MCP is stdio JSON-RPC** and the warm bridge binds `127.0.0.1` only.
- **Qdrant and embeddings default to the local stack** (`127.0.0.1:6333` and local embedding model unless the stack config says otherwise). `migrate` refuses a non-loopback Qdrant URL.
- **The extraction LLM defaults to the stack** (`llm.provider=auto` with no `base_url` selects `stack`) or a loopback `base_url`.

### Caveats to the no-cloud claim

The local-only guarantee is **not an OS firewall**. It is a combination of source configuration, patching, and tests. Verified caveats:

1. **Direct `llm` provider with an empty `base_url`.** `_validate_llm()` requires `allow_cloud_egress=true` for a non-loopback `base_url` and for Bedrock, and `llm_smart`/Dream additionally reject OpenAI/Anthropic vendor cloud origins with no `base_url`. In the direct `llm` block, however, `provider: openai` or `provider: anthropic` with an empty `base_url` is not rejected by `_validate_llm()`; `build_mem0_config()` leaves the SDK's vendor endpoint default in place. If you configure a remote provider, set an explicit `base_url` (or `provider=stack`) and do not rely on `allow_cloud_egress=false` alone as a block for that combination.
2. **Non-loopback Qdrant topology is not egress-gated by config validation.** `stack_topology.host` and stack `config.json` are used directly by recall/Qdrant helpers. `migrate` checks loopback before acting, but ordinary recall does not enforce it. Keep the stack topology loopback for local-only operation.
3. **Inherited stack base config is trusted.** For non-stack LLM providers, `build_mem0_config()` copies the base config from the stack (`llm.base_config`) and replaces only the `llm` section. If that base config points to a remote vector store or remote embedder, those components can send data to that service without an adapter egress check. The adapter treats the stack config as trusted operator data.
4. **`MEM0_API_URL` is read by low-level vendored helpers.** `local_swap` rebinds the high-level entry points, but raw `memory_core` helpers still read `MEM0_API_URL`. A malicious or mistaken environment value can redirect those specific helpers. Leave it unset for normal operation.
5. **The host model itself is outside this boundary.** Recall injects remembered text into the host's prompt/context and MCP returns memory text to the agent. The host application decides whether and where to send that context (for example, to a hosted model). This is governed by the host's privacy settings, not by Mem0 Companion.
6. **The patched gateway extension and stack code are trusted code.** `scripts\patch_copilot_gateway.py` rewrites the installed gateway extension to forward tool/developer traffic; `scripts\patch_stack_mcp.py` copies the audit helper into the stack and adds a decorator. Review these changes like any other code change.
7. **`llm.base_url` HTTPS is not required.** When `allow_cloud_egress=true`, a non-loopback URL may be `http://` as well as `https://`. A plaintext HTTP URL sends the bearer/API key and message content without transport encryption. Use HTTPS for remote endpoints.

### Where information leaves the machine when egress is enabled

When a remote provider or remote stack endpoint is configured and permitted, the following can leave the machine:

- **Extraction/update LLM traffic** — normalized conversation messages, tool summaries, `memory_add` notes (unless verbatim handling applies), `memory_update` text, prompts, model name/sampling settings, and authorization headers. Secret redaction and optional home-path replacement run first, but redaction is pattern-based and best-effort.
- **Dream LLM traffic** — memory records, transcript slices, cluster evidence, verification/refresh prompts, operator guidance (`dream.instructions`), and summaries. Dream wraps memory records as untrusted data in the prompt, which is an injection mitigation, not a network control. Dream logs are redacted; proposal/ledger text in local DBs is not encrypted.
- **`doctor --llm`** — one minimal probe request to the configured extraction LLM. The probe message is passed through `redact_before_egress`; the report does not include the key.
- **Remote Qdrant or embedder** — memory text, metadata, query text, and embeddings if the stack/topology points there. There is no adapter-level egress gate for these components.
- **AWS Bedrock** — boto3 resolves credentials through the normal AWS credential chain (environment, profile, or role metadata) and sends the request to Bedrock when the provider is used. `doctor` on Bedrock inspects the SDK/credential chain and sends no model request.

## External services that can receive information

| Service | When it receives data | What it can receive | Controls and caveats |
|---|---|---|---|
| Configured local LLM gateway (`stack` provider or loopback `base_url`) | Normal extraction, MCP memory writes/updates, Dream, `doctor --llm` | Messages, memory text, Dream prompts, model/sampling fields | Loopback by default; verify the gateway itself does not forward data elsewhere. |
| OpenAI-compatible endpoint (`openai` or custom URL) | When `llm.provider` selects it or an OpenAI dialect URL is configured and used | Conversation/memory content, prompts, model, auth bearer | Non-loopback `base_url` requires `allow_cloud_egress=true`; HTTPS is not enforced; empty `base_url` + explicit provider has the validation caveat above. |
| Anthropic Messages endpoint (`anthropic` or `/anthropic`, `/v1/messages`) | Same as above with Anthropic dialect | Conversation/memory content, prompts, model, `x-api-key` | Same egress and HTTPS caveats. |
| AWS Bedrock | When `provider=aws_bedrock` and an LLM call is made | Conversation/memory content, prompts, model, region/profile-selected credentials | Requires `allow_cloud_egress=true`, region, and vendor-prefixed model; credentials from the SDK chain; `doctor` makes no Bedrock request. |
| Remote Qdrant / remote embedder | If stack config or `stack_topology` points to a non-loopback service | Memory text, metadata, queries, embeddings | No adapter egress gate on Qdrant/embedder; `migrate` refuses non-loopback Qdrant. Keep local unless deliberately configured. |
| OS keyring | When resolving or storing the LLM key | LLM key value | Local OS facility; adapter never logs the value. |
| Host coding agent / model | Every recall context injection and MCP response | Recalled memories, provenance, archive references, Dream wiki text | Host-governed traffic and retention; not controlled by this adapter. |
| Mem0 cloud (`api.mem0.ai`) / PostHog telemetry | **Disabled in adapter code** | None from adapter paths | Cloud hosts are rejected by static audit, telemetry is patched off, and local swap rebinds cloud calls. Low-level `MEM0_API_URL` remains an environment exception; do not set it. |

No adapter code sends data to any other external service by default. The static audit currently allows loopback hosts (`127.0.0.1`, `localhost`, `[::1]`, `::1`) and the Windows Task Scheduler XML namespace URI; it rejects `api.mem0.ai` and `us.i.posthog.com`. Passing the audit is evidence of source intent, not a runtime firewall.

## API key handling

### Resolution order

`llm_provider.resolve_key()` resolves the key in this order, returning the first usable source:

1. Literal `llm.api_key` from the resolved section.
2. Environment variable named by `llm.api_key_env` (default `MEM0_LLM_API_KEY`), only if the name matches `^[A-Za-z_][A-Za-z0-9_]*$`.
3. OS keyring entry `get_password("mem0-companion", "llm")`.
4. Empty string; callers substitute the non-secret sentinel `not-needed` for SDK client construction.

For `llm_smart`, the section resolution rules determine whether the smart tier inherits `llm` key fields or resets them when its own endpoint is selected. The keyring lookup itself is fixed to service `mem0-companion` and username `llm`; `SectionView.keyring_users` is defined but not used for lookup.

### Handling properties and limits

- `api_key_env` must be a variable name. A value that looks like a token is rejected by config validation or ignored with a warning that does not echo the value.
- `status` masks credential-looking config keys and inline token patterns. Its `llm.api_key` field is reported as a **source label** (`config`, `env`, `invalid-name`, or `unset`), never a value; it does not distinguish a keyring-resolved key in the status label.
- `doctor` reports the auth scheme and whether a key resolved (for non-Bedrock); it never prints the key. Provider exceptions are mapped and diagnostic text is redacted, though errors are text and pattern redaction is best-effort.
- A literal `llm.api_key` in `config.json` is stored in plaintext and is copied into config backups. Use `api_key_env` or the OS keyring for production use, and restrict ACLs on `config.json` and any backups.
- Legacy cloud Mem0 environment keys (`MEM0_API_KEY`, `PLUGIN_OPTION_API_KEY`, `CLAUDE_PLUGIN_OPTION_API_KEY`, `CLAUDE_PLUGIN_OPTION_MEM0_API_KEY`) are ignored by `local_swap._local_api_key()` with a warning and a local sentinel. They are not used for LLM authentication.
- The vendored core's legacy `cache_plugin_api_key()` can write `<data_dir>\api-key` with mode `0o600` via temp-and-replace; the adapter dispatcher does not invoke it. Avoid placing cloud keys there.
- AWS credentials for Bedrock are handled by the AWS SDK credential chain (`aws_profile`, environment/shared credentials, or role metadata) and are never read or logged by the adapter's key resolver.
- A missing key is not a hard failure for a local stack that accepts a sentinel; a remote provider fails later as an auth error. Do not assume a missing key means no egress attempt if an endpoint is misconfigured.
- OS keyring failures/import errors are swallowed and resolution falls through to empty; there is no remote key service.

## Redaction and secret handling

### Patterns and where they apply

Secret redaction uses patterns in vendored `memory_core.SECRET_PATTERNS` (and mirrored patterns in `mcp_audit.py` for the standalone stack copy). They cover common bearer/token/API-key assignments, `sk-`/`m0-`/`mem0_sk-`/`psk-` tokens, AWS `ASIA`/`AKIA` keys, GitHub/Slack token prefixes, private key blocks, and JSON secret fields. Redaction text is `[REDACTED]`.

Applied by the implementation:

- **Before LLM egress:** `llm_provider.redact_before_egress()` redacts secrets in message content and, when `llm.redact_home_paths=true` (default), replaces the user's exact home-directory string with `~`. Used by capture extraction, non-verbatim `memory_add`, `memory_update`, Dream wire requests, and the `doctor --llm` probe.
- **MCP memory writes and reads:** `memory_add` verbatim mode uses `memory_core.redact(content)` (secrets only; commands and OS paths stay byte-identical), non-verbatim mode uses pre-egress redaction; `memory_update` redacts before calling `Memory.update`; MCP memory response rows redact text; dispatcher recall formatting redacts recalled memory text before injection.
- **Hook audit log:** `logs\hooks.jsonl` serializes the payload, redacts the serialized string, then bounds it, so nested and boundary-straddling secrets are handled before truncation.
- **MCP audit:** `mcp_audit` redacts then bounds allowlisted argument/error/result summaries. Note that its per-tool allowlist was written around stack-side tool names (`add_memory`, `search_memory`, etc.), while the conversation MCP server sends names such as `memory_add`, `memory_search`; therefore some argument summaries may be empty, and `conversation_search`/`search_memory` queries are bounded/redacted when matched. The audit line is still written with status/duration.
- **Status and doctor:** `status` recursively masks credential-looking keys and inline token patterns in its output; `doctor` scrubs worker-log lines and warning text.
- **Dream:** Dream prompts wrap memory records as untrusted data, strip `secret`/`api_key`/`token` keys when building user messages, and the validator rejects proposals containing secret patterns. Dream log values are recursively redacted and truncated to 300 chars; `dream.jsonl` rotates at 10 MB with four backups.

### Where redaction is not applied

- **Raw archive transcripts** under `archive\<machine_id>\<session_id>\` are copied byte-identically and are never retroactively redacted.
- **Evidence-store tool payloads** (`evidence.sqlite3` events for tool results/failures) are bounded but not passed through `redact()`; commands and tool outputs can retain secrets.
- **`plugin-errors.log`**, **`flush-worker.log`**, and **`logs\bridge.log`** are not guaranteed to be redacted; exception text and local paths can appear in them.
- **`config.json`** and its backups are not redacted on disk; a literal `llm.api_key` or Dream instruction text is stored as written.
- **Provenance rows, archive `meta.json`, ledger tables, and Dream databases** are plaintext and can contain workspace paths, titles, memory/proposal text, and journal images. Only the explicit surfaces above receive redaction.
- **Redaction is best-effort pattern matching, not DLP.** Secrets split across chunks, encoded/obfuscated values, unusual formats, or non-matching personal data may survive. Home-path replacement only replaces the exact home directory string and only when `redact_home_paths` is true; it does not remove other local paths, usernames in transcript body text, or project names.

Do not place secrets in memories, Dream guidance, tags, or transcripts if you cannot accept that they may be stored locally in raw archives/logs and processed by a configured LLM.

## Access controls and isolation

### Process and interface boundaries

- **Conversation MCP server:** stdio JSON-RPC, launched by the host; there is no network listener. Tool schemas use strict `additionalProperties: false` and explicit bounds. Identity (`user_id`, `machine_id`) is fixed server-side in `ConversationContext`; no MCP tool accepts a `user_id` argument, and scope builders reject wildcard/blank identities. This prevents accidental cross-user scope widening through tool arguments, not access by another local process that can launch the server or read the database.
- **Warm bridge:** unauthenticated HTTP on `127.0.0.1` (`GET /health`, `POST /search`). Any local process or user able to reach the port can search memories. It has a single-instance lock and idle shutdown, which are availability controls, not authentication. Keep it loopback and protect the OS account/firewall accordingly.
- **Hook dispatcher/worker:** local stdin/stdout hooks and detached worker processes; each can read the configured data directory and stack files. Their handoff files are protected only by filesystem permissions.
- **Installer and uninstaller:** the installer refuses to overwrite an unmanaged hooks file or an unparseable settings file and merges managed blocks; uninstall removes managed entries. These are integrity safeguards against clobbering user configuration, not authorization controls.

### Data isolation

- Separate harness data directories (`vscode-copilot-plugin`, `claude-code-plugin`, `codex-plugin`) separate provenance, archives, evidence, and logs per harness, while `shared_dir` holds the shared ledger, locks, and Dream artifacts.
- Federation discovers sibling `*-plugin` data directories read-only for session/conversation reads; writes still target the primary configured data directory. Failures in siblings are skipped best-effort.
- Session/conversation queries read across machines for the same identity by default unless narrowed with a `machine` argument; `memory_*` tools are scoped by the configured `user_id`. Provenance uses a composite `(machine_id, session_id)` key.
- There is **no security boundary** between identities on the same OS account/filesystem. Anyone who can edit `config.json`, set `MEM0_USER_ID`, open the SQLite files, or run the CLI/MCP server under the account can access or alter the data. Different `user_id` values are logical scoping, not isolation between mutually untrusted users.

### Integrity and concurrency protections

- File locks (`FileLock`: thread RLock plus OS file lock) protect Qdrant writes, Dream runs, alias insertion, and bridge single-instance use; Qdrant payload updates use CAS revision tokens; SQLite uses WAL and busy timeouts; corrupt evidence databases can be quarantined with a `.corrupt-<epoch>` name.
- Dream uses staged journals, snapshots, crash reconciliation, rollback, and targeted restore to avoid corrupting memory state. These protect against races and crashes, not against a malicious local user who can edit the files.
- Handoff files use exclusive creation (`O_CREAT | O_EXCL`), `.running` heartbeats, and stale recovery. Do not treat them as tamper-proof.

## Backup security

### Backup artifacts produced by the implementation

- **Dream commits:** Qdrant snapshot (unless index-only) plus SQLite ledger backup at `<shared_dir>\dream\backups\memory-ledger-<run_id>.db`; the ledger journal stores before/after images. Retention follows `dream.snapshot_retention_count` (default 5) with best-effort pruning. Cold archive files from GC are written under `<shared_dir>\dream\cold-archive\YYYY-MM.jsonl.gz`.
- **Installer/config changes:** `config.json.<stamp>.bak`, `<mcp.json>.<server>.bak` (and `.bak-<UTC>` when removing `mem0-local`), `.mem0-companion.bak` for Claude/Codex settings/config, and the upgrade-scope backup. The installer reports backup paths where applicable.
- **Migration (`migrate`):** `<data_dir>\migrate-backups\<timestamp>\` with `config.json`, `provenance.db`, `archive-index.db` (plus an adapter config copy if needed) and `migrate-journal.json`; it also takes a Qdrant snapshot and verifies counts/target before writing config. `migrate` requires an approval file, `--apply`, `--yes`, an idle capture state unless `--force`, and refuses a non-loopback Qdrant URL. Rollback uses the journal.
- **Patching scripts:** `scripts\patch_stack_mcp.py` writes `mem0_mcp.py.bak` before modifying the stack; `scripts\patch_copilot_gateway.py --apply` writes a one-time `extension.js.mem0-orig.bak` backup.
- **Archive finalize/GC:** `ArchiveStore.finalize()` and `gc()` exist, including optional gzip and age-based removal, but no automatic production caller invokes them. Backups/archives are not rotated by a background service.

### Security properties and gaps

- Backups are **plaintext** unless the storage medium itself encrypts them. They can contain a literal LLM key, raw transcripts, memories, evidence, logs, and configuration. Protect backup directories with restrictive ACLs and encrypted storage.
- There is no backup encryption, offsite replication policy, or automatic restore-verification workflow in the adapter. `migrate` and Dream journal logic provide specific recovery paths, not a general disaster-recovery service.
- For consistent manual backups, stop processes that may be writing (`conversation-mcp`, `bridge`, Dream worker, hooks) or use SQLite-safe backup methods; copying a live SQLite database together with its WAL/SHM files is safer than copying only the main file. Restore both the ledger/Qdrant snapshot pair as appropriate; restoring a ledger backup without the corresponding Qdrant snapshot does not recreate deleted vector points.
- Dream's ledger backup and Qdrant snapshot can restore Dream-managed state via rollback/restore tooling, but they are not a substitute for an independent backup of the data directory and Qdrant storage.
- Uninstall preserves the data directory unless `-PurgeData` is used; `uninstall` purges only `data_dir` (not `shared_dir`), and the PowerShell `-PurgeData` implementation has no confirmation prompt despite the script comment. Backups under home/AppData, `shared_dir`, the stack install, OS keyring entries, and Qdrant storage are not removed by that purge. Delete them explicitly if decommissioning.

## Memory deletion and retention

### MCP `memory_delete`

1. Acquires the Qdrant write lock.
2. Calls the configured provider `Memory.delete(memory_id)`. If this fails, the tool returns an error and does not tombstone.
3. On confirmed deletion, writes a tombstone to `provenance.db` with `reason="memory_delete"`. If tombstoning fails, the tool returns `status: ok` with `tombstoned: false` because the vector point is already gone.
4. Cascades to Dream artifacts citing the deleted memory: patches them to `archived=true`, `dream_state="source_deleted"`, updates ledger state, and marks artifact state `deleted` for the deleted artifact itself.
5. Rewrites the orientation index to remove deleted/cascaded IDs. A failure here or during cascading returns `cascade-incomplete` (deletion is already true).

**Not deleted by `memory_delete`:** raw archive transcripts, `evidence.sqlite3` events, provenance session rows, log files, Dream ledger history/tombstones, shared backups, and Qdrant snapshots. This separation preserves provenance and audit history; plan separate cleanup if you need raw transcript removal.

### MCP `memory_update`

- Rejects updates to Dream-synthesized artifacts (artifact row or payload `origin == "dream"`) with an instruction to update a supporting memory or add a new memory.
- Redacts the replacement text before calling the provider update, preserving provenance/session metadata.
- Optional tags update the registry and best-effort Qdrant payload; citing Dream artifacts are marked stale.
- Does not alter raw archive transcripts or other historical copies.

### Repository forget and local deletion

`local_swap._local_forget_repo()` searches with repo filters under the write lock (empty query, up to 200 hits), deletes via the local provider, and tombstones each with reason `forget-repo`. Like `memory_delete`, it does not remove raw archives, logs, or historical ledger rows.

### Dream hard-delete garbage collection

- Disabled unless `dream.allow_hard_delete=true` (default `false`).
- `dream gc` selects `archived=true` points older than `dream.hard_delete_retention_days` (default 90) with no active lineage, validates with CAS checks, writes a gzip cold archive under `<shared_dir>\dream\cold-archive\YYYY-MM.jsonl.gz`, and deletes Qdrant points inside the lock; ledger state is marked `memory_state` purged.
- `--dry-run` reports candidates. There is no interactive confirmation prompt in the CLI; the config flag plus invoking the CLI is the gate.
- **The cold archive still contains the purged data.** Gzip is not encryption and does not erase the record.
- `dream rollback` and targeted `dream restore <memory_id>` can restore Dream-created/archived state and reactivate memory/ledger rows; they are recovery functions, not a way to guarantee permanent erasure.

### Retention summary

| Data | Automatic deletion? | Notes |
|---|---|---|
| Vector memory points | Only by explicit `memory_delete`, `memory_forget_repo`, or enabled `dream gc` | `dream gc` is off by default. |
| Provenance tombstones/history | No automatic expiry found | Remains after deletion to explain missing IDs. |
| Raw archive transcripts | No automatic deletion in normal runtime | `archive.retention_days`/`compress` only apply if someone calls `ArchiveStore.finalize()`/`gc()`. |
| Evidence store | No automatic expiry found | SQLite WAL/SHM can retain old pages briefly. |
| MCP audit logs | Optional via `mcp_log_retention_days` applied at server configure | Deletes only owned `mcp-YYYY-MM-DD.jsonl`; `null` disables retention. |
| Dream logs | Rotation at 10 MB with four backups | Not age-based deletion. |
| Dream cold archive | Not deleted by the adapter | Explicitly written by GC. |
| Dream backups/snapshots | Pruned to `snapshot_retention_count` best-effort | No encryption/offsite policy. |
| Hook/worker/bridge/error logs | No automatic expiry found | Manual cleanup or disk-level policy needed. |
| Uninstall | Removes managed host entries; preserves `data_dir` unless `purge_data` | `-PurgeData` has no confirmation prompt and does not purge `shared_dir`, backups, Qdrant storage, or keyring entries. |

## Prompt-injection and memory-integrity considerations

Stored memories and transcripts are untrusted content by the time they are recalled:

- Dream prompts wrap memory records in `<untrusted_memory_records>` and include an inert-data rule; operator guidance is separately marked as `<operator_dream_guidance>`; `build_user_message()` removes secret-like keys, and the validator rejects proposals containing secret patterns. These reduce prompt-injection surface in Dream but are not complete defenses against adversarial text.
- Ordinary recalled memories are injected into the host model's context without taint tracking or sanitization beyond display redaction. Treat recalled text as untrusted input to the host model, just like any retrieved document.
- When provenance is missing, `memory_sources`/`conversation_open` return a stop instruction instead of guessing or probing VS Code, `.copilot`, or `workspaceStorage` paths. This is an integrity and privacy boundary for reopen behavior, not authentication.

## Residual risks and limitations

1. **Plaintext at rest:** memories, transcripts, evidence, logs, configuration, SQLite databases, and backups are not encrypted by the adapter.
2. **No user authentication or multi-user isolation:** `user_id` is logical scoping; local processes under the same account can read/alter everything. The loopback bridge is unauthenticated.
3. **Best-effort redaction only:** raw archives, evidence tool payloads, error/worker logs, provenance, and ledger databases can retain secrets or sensitive text; regexes miss novel/encoded/split secrets.
4. **Egress validation gaps:** direct `llm` OpenAI/Anthropic with empty `base_url`; no loopback requirement on Qdrant/stack base config; HTTPS not required for remote `base_url`; `MEM0_API_URL` env on low-level helpers.
5. **Default MCP audit directory outside the profile:** `C:\temp\logs\mem0` may inherit broader directory ACLs; change it and set retention.
6. **No automatic archive retention:** `archive.compress`/`retention_days` are not wired to a production caller.
7. **Uninstall data purge behavior:** `-PurgeData` deletes only `data_dir` with no interactive confirmation and leaves `shared_dir`, Qdrant, and other backups.
8. **Dream GC off by default and cold archives retain data:** enabling hard delete is a deliberate administrative action; gzip is not erasure.
9. **Host/third-party trust:** host models, patched gateway extension, stack code, and local gateway services are outside the adapter's enforcement boundary.
10. **No DLP/PII classification:** the adapter does not classify personal data or prevent it from being stored or sent to a deliberately configured remote provider.

## Security checklist for operators

- Keep `allow_cloud_egress=false`, `provider=stack` (or a loopback `base_url`), and loopback Qdrant/embedder topology unless remote processing is explicitly approved.
- Prefer `llm.api_key_env` or the OS keyring (`mem0-companion` / `llm`); avoid a literal key in `config.json` and check backups after edits.
- Protect `data_dir`, `shared_dir`, stack data, and backup directories with restrictive NTFS/OS ACLs and disk encryption.
- Set `mcp_log_dir` to a user-private location and configure `mcp_log_retention_days`; review `plugin-errors.log`, `flush-worker.log`, and raw archive retention periodically.
- Review `config.json` changes for Dream instructions, custom `base_config` paths, and provider endpoints; do not point `MEM0_API_URL` at a remote service.
- Keep the bridge bound to loopback; remember any local process that can reach its port can search memories.
- Before decommissioning, explicitly remove `shared_dir`, stack Qdrant data/storage, home/AppData config backups, and keyring entries in addition to any `-PurgeData` action.
- Treat recalled memories and transcripts as untrusted model input; do not store credentials in memories or conversation transcripts.

## Cross-references

- [CONFIGURATION_REFERENCE.md](CONFIGURATION_REFERENCE.md) — every key, default, validation rule, and runtime environment variable.
- [ARCHITECTURE.md](ARCHITECTURE.md) — components, storage, and process boundaries.
- [DATA_FLOW.md](DATA_FLOW.md) — where data is copied, indexed, emitted, and retained.
- [DATABASE_SCHEMA.md](DATABASE_SCHEMA.md) — SQLite tables and stored fields.
- [DREAM_MECHANISM.md](DREAM_MECHANISM.md) — Dream prompts, logs, rollback, and GC behavior.
- [IMPLEMENTATION_STATUS.md](IMPLEMENTATION_STATUS.md) — source-verified feature matrix, status classification, discrepancy report, and live-verification gaps.
- [DEPLOYMENT_OPERATIONS.md](DEPLOYMENT_OPERATIONS.md) — install, backup, migration, and uninstall procedures.
