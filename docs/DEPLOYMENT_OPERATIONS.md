# Deployment and Operations

Audience: administrators deploying and maintaining `mem0-companion` on a developer workstation. This document describes the actual installer/uninstaller drivers and scheduled tasks; it does not assume a server or container deployment. There is no daemon/service beyond optional loopback bridge and OS-scheduled Dream tasks.

## Table of contents

- [Supported platform and topology](#supported-platform-and-topology)
- [Prerequisites](#prerequisites)
- [Pre-install checklist](#pre-install-checklist)
- [Installing](#installing)
- [What the installer writes](#what-the-installer-writes)
- [Hook coverage modes](#hook-coverage-modes)
- [Memory surface policy](#memory-surface-policy)
- [LLM configuration and secrets](#llm-configuration-and-secrets)
- [Post-install verification](#post-install-verification)
- [Optional background task and Dream scheduling](#optional-background-task-and-dream-scheduling)
- [Upgrades and reinstall](#upgrades-and-reinstall)
- [Backup and restore](#backup-and-restore)
- [Uninstalling](#uninstalling)
- [Optional stack and gateway patches](#optional-stack-and-gateway-patches)
- [Monitoring and maintenance](#monitoring-and-maintenance)
- [Known deployment limitations](#known-deployment-limitations)
- [Related documents](#related-documents)

## Supported platform and topology

- **Primary driver**: `scripts/install.ps1` and `scripts/uninstall.ps1` are **Windows-only PowerShell** scripts. They are documented as working on Windows PowerShell 5.1 and PowerShell 7, and avoid native-argument quoting traps in function wrappers. POSIX installation is a manual path outside the drivers' scope.
- **Topology**:
  - The Mem0 stack lives at `-Mem0Install` (default `C:\git\ad-hoc\mem0-install`) with its `.venv`.
  - Qdrant is expected locally (installer pre-flight probes `http://127.0.0.1:6333/healthz` by default).
  - An extraction LLM endpoint may be local (pre-flight probes `http://127.0.0.1:3030/v1/models`) and is optional at install time; cloud LLMs require explicit egress permission.
  - The companion repo has its own `.venv` used by conformance tests; the drivers check it exists.
  - An upstream core clone at `-Mem0Upstream` (default `C:\git\github\mem0-oss`) is required only for the developer vendor-drift check (`git` clone with `.git`). Regular-user installs use `-SkipVendorCheck` and the vendored `adapter/core`.
- **Per-user installation**: files are written under `%USERPROFILE%`, `%APPDATA%`, and the configured data dirs. Elevation is not required for per-user hook/MCP files; scheduled tasks run at the logged-on user's privilege.

## Prerequisites

For a regular-user fresh-PC installation, run `scripts\install-mem0-stack.ps1` first. It requires Python 3.11.x, installs Mem0 and Qdrant under `%USERPROFILE%\.mem0\mem0-oss` without a Git clone, and verifies the local embedding models in the stack's `models\fastembed` cache. Then run `scripts\install-mem0-companion.ps1` to use that stack with `-SkipVendorCheck`. Both support `-WhatIf`. The stack installer preserves existing configuration and data and does not write API keys. For an online LLM, set `MEM0_LLM_API_KEY` in the user environment and pass `-LlmBaseUrl`, `-LlmModel`, and `-AllowCloudEgress` to the companion installer. Pass `-InstallVsCode` to install VS Code with winget when needed.

| Requirement | Why | Check |
|---|---|---|
| PowerShell 5.1 or 7 on Windows | Installer/uninstaller drivers | `$PSVersionTable.PSVersion` |
| Stack `.venv` Python | Runs `mem0_adapter` installer primitives and runtime; Mem0/Qdrant dependencies | `Test-Path "$Mem0Install\.venv\Scripts\python.exe"` |
| Repo `.venv` with `pytest` | Conformance install group runs at the end | `Test-Path ".\.venv\Scripts\python.exe"` |
| Upstream mem0-oss git clone (developer drift check only) | `sync_core.py --check`; regular users can use `-SkipVendorCheck` | `Test-Path "$Mem0Upstream\.git"` unless skipped |
| Qdrant reachable | Pre-flight hard gate; memory storage/recall | `curl http://127.0.0.1:6333/healthz` |
| LLM endpoint (optional) | Extraction and Dream; pre-flight reports it without failing install | Provider config + `doctor --llm` |
| Harness binary | `detect` skips an absent harness unless `-Force` | `-Force` to install anyway |

Create the repo venv if missing (from the error text in `install.ps1`):

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\pip install pytest
```

## Pre-install checklist

1. Back up your existing `~/.mem0` data directory (or at least `provenance.db`, `config.json`, `evidence.sqlite3`) if upgrading.
2. Close/restart target editors/CLIs after installation so they reload hooks/MCP configuration.
3. Decide:
   - `-Harness` (`vscode`, `copilot-cli`, `claude-code`, `codex`, or `all`);
   - `-HookCoverage` (`minimum`, `medium`, or `full`);
   - `-HookPython` (`auto`, `python`, or `pythonw`);
   - `-WarmBridge` (default off);
   - `-SingleSurface` (`remove` default, `allowlist`, or `keep`);
   - whether to run `-RegisterTask`, `-UpgradeScope`, `-Force`.
4. Ensure the extraction LLM config/key is ready if you want capture to work immediately (otherwise capture retries/fails gracefully while archive/recall still work).
5. Confirm Qdrant is running at the expected loopback address/port; the installer hard-codes `127.0.0.1:6333` for its Qdrant health probe.

## Installing

Preview first:

```powershell
.\scripts\install.ps1 -Harness vscode -WhatIf
```

> `-WhatIf` is **not** offline: it still runs the repo-venv check, vendor check unless `-SkipVendorCheck` is supplied, stack scan/probe, harness detection, pre-flight probes, and MCP resolution, then prints the planned target paths and exits without writing. A down Qdrant or missing repo venv/upstream clone still fails before the plan is printed unless the clone check is explicitly skipped.

Install for one harness (recommended first install):

```powershell
.\scripts\install.ps1 -Harness vscode -HookCoverage medium -HookPython auto -Mem0Install "C:\git\ad-hoc\mem0-install" -Mem0Upstream "C:\git\github\mem0-oss"
```

Multi-harness:

```powershell
.\scripts\install.ps1 -Harness all -SingleSurface remove -WarmBridge
```

Key parameters:

| Parameter | Default | Meaning |
|---|---|---|
| `-InstallRoot` | repo root (parent of `scripts`) | Path containing `adapter/` and `scripts/`. |
| `-DataDir` | `%USERPROFILE%\.mem0\vscode-copilot-plugin` | Primary data dir (VS Code/Copilot CLI). Claude/Codex siblings are created under the same parent. |
| `-Mem0Install` | `C:\git\ad-hoc\mem0-install` | Stack root; its `.venv` Python is used for rendering and runtime. |
| `-Mem0Factory` | `''` (auto-detect) | `module:function` for the stack `Memory` singleton. If scan finds multiple candidates the installer stops and asks you to pass one; if the chosen factory is not importable it warns and lists candidates (does not abort). |
| `-Mem0Upstream` | `C:\git\github\mem0-oss` | Upstream clone used by `sync_core.py --check` (must be a real git clone). |
| `-SkipVendorCheck` | off | Regular-user mode: use vendored core without the upstream clone; no-cloud and runtime checks still run. |
| `-McpJson` | `''` | Override target MCP JSON (must match live host config; VS Code vs Copilot CLI differ). |
| `-HooksFile` | `''` | Override hooks file (path resolution goes through `harness-targets`). |
| `-Harness` | `vscode` | Target host or `all`. |
| `-HookCoverage` | `medium` | `minimum`, `medium`, or `full` (see below). |
| `-HookPython` | `auto` | `auto` prefers sibling `pythonw.exe` on Windows; `python` uses console interpreter; `pythonw` forces windowless. |
| `-WarmBridge` | `false` | Enables the optional loopback recall bridge. |
| `-SourceAgent` | `vscode-copilot` | Harness identity stamped on captured sessions (rarely changed). |
| `-UpgradeScope` | off | Upgrade legacy installer-default `repo` scope to `global` (backup first; user-marked scopes/user_id untouched). |
| `-SingleSurface` | `remove` | Controls legacy `mem0-local` MCP entry (see below). |
| `-RegisterTask` | off | Registers `mem0-adapter-bridge` scheduled task at logon. |
| `-Force` | off | Install absent harnesses anyway; overwrite differing managed hooks files (unmanaged/unparseable files are still refused). |
| `-WhatIf` | off | Print planned writes, do not write. |

Installer sequence (source-verified):

1. Check repo `.venv` exists (error tells you how to create it).
2. Run `scripts/sync_core.py --check --upstream <Mem0Upstream>` unless `-SkipVendorCheck` is supplied (fails on drift or missing clone).
3. If `-Mem0Factory` unset, `scan-stack` under `-Mem0Install`; multiple candidates require explicit `-Mem0Factory`.
4. `probe-stack` imports the factory in the stack venv; failure warns with candidates.
5. For each selected harness: `detect` (binary + foreign capture engine warning) and optional conflict warnings; absent harness is skipped unless `-Force`.
6. Pre-flight: Qdrant/LLM/venv/hooks-dir/vendor checks. Qdrant/venv/etc. are hard gates; LLM failure is soft (`--llm-required false`).
7. Resolve per-harness targets and MCP files.
8. If `-WhatIf`: print planned writes and exit.
9. Per harness:
   - `write-config` into `<harness_data_dir>/config.json` (new sibling configs inherit only `stack_topology`, `llm`, `user_id` from the primary config);
   - `render-write` hooks file or managed settings block;
   - append/update marker-fenced instruction block for Claude/Codex;
   - register MCP in JSON or Codex TOML; set Codex feature flag and `notify`;
   - apply single-surface policy to JSON MCP files;
   - optionally `upgrade-scope`;
   - write `install-state.json` (version `0.1.0`, timestamp, params, resolved hook interpreter).
10. If `-RegisterTask`: create logon task `mem0-adapter-bridge`.
11. Driver-level probe: directly start the registered dispatcher session-start and MCP entry (using the stack venv, without relying on the script's `PYTHONPATH`).
12. Run `scripts/run_conformance.py --group install --data-dir <DataDir> --upstream <Mem0Upstream>` via the **repo** `.venv`; add `--skip-vendor-check` in regular-user mode. Non-zero fails the install (`smoke gate failed`).

If a managed hooks file differs on reinstall, `render-write` refuses unless `-Force`; unmanaged or unparseable files are always refused.

## What the installer writes

Data directories:

| Harness | Data directory |
|---|---|
| `vscode` | `%USERPROFILE%\.mem0\vscode-copilot-plugin` (or `-DataDir`) |
| `copilot-cli` | Same as `vscode` (shared hooks file and data dir) |
| `claude-code` | `<parent of DataDir>\claude-code-plugin` |
| `codex` | `<parent of DataDir>\codex-plugin` |

Hooks/config targets (resolved by `mem0_adapter.install harness-targets`):

| Harness | Hook/config target | MCP target | Notes |
|---|---|---|---|
| `vscode` | `%USERPROFILE%\.copilot\hooks\mem0-adapter.json` | `%APPDATA%\Code\User\mcp.json` (plus existing `.copilot\mcp-config.json` candidates resolved at install time) | Rendered command uses `--harness vscode-copilot`; hook Python resolved from mode. |
| `copilot-cli` | Same hooks JSON as `vscode` | `%USERPROFILE%\.copilot\mcp-config.json` | Shared with VS Code file; uses same data dir. |
| `claude-code` | Managed fragment merged into `%USERPROFILE%\.claude\settings.json`; marker `_mem0_companion` | `%USERPROFILE%\.claude.json` | Instruction block written to `%USERPROFILE%\.claude\CLAUDE.md`. |
| `codex` | Top-level `notify` in `%USERPROFILE%\.codex\config.toml` + managed groups in `%USERPROFILE%\.codex\hooks.json` | `[mcp_servers.mem0-companion]` in `config.toml` | Sets `[features] codex_hooks = true`; instruction block in `%USERPROFILE%\.codex\AGENTS.md`; foreign `notify` is refused. |

Additional facts:

- MCP entry: server `mem0-companion`, `command` = stack venv Python, `args` = `adapter\mem0_adapter\conversation_mcp.py --data-dir <per-harness-data-dir>`.
- Codex capture is message-only (`notify` sends the turn's user+assistant messages), so provenance is `message-only`, not full transcript.
- `write-config` has a new-directory seed with `warm_bridge=true` and per-harness ports (`8791` vscode/copilot-cli, `8792` claude-code, `8793` codex), but `install.ps1` always passes its `-WarmBridge` value (`false` by default) which overrides the seed. Set `warm_bridge`/`bridge_port` explicitly in `config.json` if desired.
- `.github/copilot-instructions.md` exists in the repo but the installer does not write it to user instruction files; only Claude/Codex blocks are written by the driver.
- Installer never modifies an unparseable config file; it reports refusal and exits.

## Hook coverage modes

`-HookCoverage` controls which events invoke the dispatcher. Exact rendered events:

| Mode | VS Code / Copilot CLI (2/5/8 events) | Claude Code (2/4/6 events) | Codex |
|---|---|---|---|
| `minimum` | `sessionStart`, `agentStop` | `Stop`, `SessionEnd` | Fixed four managed groups + `notify` (coverage does not vary) |
| `medium` (default) | `sessionStart`, `userPromptSubmitted`, `agentStop`, `preCompact`, `sessionEnd` | `SessionStart`, `UserPromptSubmit`, `Stop`, `SessionEnd` | Same fixed four |
| `full` | Adds `postToolUse`, `subagentStart`, `subagentStop` | Adds `PostToolUse`, `PreCompact` (all six events) | Same fixed four |

Codex `hooks.json` groups: `SessionStart` (10 s), `UserPromptSubmit` (15 s), `PreCompact` (10 s), `Stop` (15 s). Hook timeouts for VS Code/Claude: session/prompt/stop/end 6 s, post-tool/subagent/pre-compact 3 s.

`-HookPython`: `auto` selects sibling `pythonw.exe` on Windows when present (uv trampolines unwrapped when appropriate); `pythonw` suppresses console windows but also drops hook stdout (logged once). `python` uses console interpreter.

## Memory surface policy

The installer registers `mem0-companion` alongside or instead of the existing `mem0-local` (vendored Mem0 MCP) server. `-SingleSurface` controls what happens to `mem0-local`:

| Value | Behavior |
|---|---|
| `remove` (default) | Deletes `mem0-local` entry after a timestamped backup (`<mcp file>.bak-<UTC>`). Backups are printed. |
| `allowlist` | Leaves `mem0-local` with exactly `list_memories`, `update_memory`, `delete_memory`. |
| `keep` | Leaves `mem0-local` untouched. |

Uninstall removes only `mem0-companion`. It restores `mem0-local` tools to `["*"]` only if the current tool list is exactly the allowlist written by the installer; it **never recreates** a removed `mem0-local` entry (restore manually from the backup path printed by installer/uninstaller). If an older `mem0-local` entry has a different name/shape, installer warnings may require manual cleanup.

## LLM configuration and secrets

- `config.json` is written under each harness data dir. Edit it with an editor; installer re-runs merge keys and preserve existing values (installer params win for keys it writes).
- Provider options: `auto`, `stack`, `local`, `openai`, `anthropic`, `aws_bedrock`.
- Second, higher-smartness LLM uses `llm_smart` (Dream verification/smart tier); copy provider/base_url/model fields as documented in [CONFIGURATION_REFERENCE.md](CONFIGURATION_REFERENCE.md#llm_smart-dream-smart-tier). Setting `llm_smart.provider` or `base_url` makes smart endpoint fields independent and fall back to defaults rather than inheriting base endpoint/key; model/sampling still inherit unless set.
- Provide the key by environment variable named in `llm.api_key_env` (default `MEM0_LLM_API_KEY`), by OS keyring (`mem0-companion`/`llm`), or literally in `llm.api_key` (least preferred). `status` reports a key-source label (`config`/`env`/`invalid-name`/`unset`; it does not look up the keyring), and `doctor` reports the auth scheme/key-presence label; neither shows the key value.
- Non-loopback `base_url` values and Bedrock require `llm.allow_cloud_egress=true`; Dream endpoints and `llm_smart` vendor cloud origins are also checked. Verified gap: direct `llm.provider=openai`/`anthropic` with an empty `base_url` is not rejected by `_validate_llm` (the SDK vendor default applies), inherited stack/Qdrant endpoints are trusted, and `allow_cloud_egress=true` does not require HTTPS. Prefer `provider=stack` or explicit local loopback endpoints; see [SECURITY.md](SECURITY.md) and [IMPLEMENTATION_STATUS.md](IMPLEMENTATION_STATUS.md).
- After editing config:
  ```powershell
  $env:PYTHONPATH = "C:\path\to\mem0-companion\adapter"
  & "C:\git\ad-hoc\mem0-install\.venv\Scripts\python.exe" -m mem0_adapter doctor --llm --json
  ```

## Post-install verification

1. Restart VS Code/CLI so hooks and MCP load.
2. Run `status --json` and confirm paths/hook summary/config warnings.
3. Run `doctor --llm --json` and confirm `result: "ok"`.
4. In the host, ask the assistant to list recent memories or search a known memory; verify MCP tool availability.
5. Start a session, ask a question, end the session; confirm `status` registry/pending changes and log lines.
6. Check `install-state.json` for version/params/resolved hook interpreter; confirm hook process has no visible console when using `pythonw`.

## Optional background task and Dream scheduling

### Bridge logon task (`-RegisterTask`)

```powershell
.\scripts\install.ps1 -Harness vscode -WarmBridge -RegisterTask
```

Creates `mem0-adapter-bridge` via `schtasks /Create /TN "mem0-adapter-bridge" /TR "\"<stack-python>\" \"<adapter>\mem0_adapter\bridge.py\"" /SC ONLOGON /RL LIMITED /F`. Uninstall removes it if present. Without the task, the bridge is started lazily by recall when `warm_bridge=true` and idle-exits after `bridge_idle_minutes` (default 30); one spawn attempt per 30 s, lock at `<data_dir>/bridge.lock`.

### Dream scheduler

Dream is disabled by default (`dream.enabled=false`, `dream.mode="plan"`). The scheduler command is cross-platform in Python:

```powershell
& $py -m mem0_adapter dream schedule status --json
& $py -m mem0_adapter dream schedule install --json
& $py -m mem0_adapter dream schedule uninstall --json
```

- Windows: Task Scheduler task `\Mem0CompanionDream`, daily at `dream.schedule_local_time` (default `02:30`), `StartWhenAvailable`, 15-minute limit, ignore-new-instance policy, priority 7; XML generated under `<shared_dir>/dream/task.xml` and installed via `schtasks /Create /XML /F`.
- Linux: user systemd service/timer `mem0-companion-dream.service`/`.timer` (`OnCalendar`, `Persistent=true`, `Nice=10`), falling back to crontab marker `# mem0-companion-dream` when systemd is unavailable.
- macOS: LaunchAgent `com.mem0companion.dream` plist via `launchctl bootstrap`.
- Enable `dream.enabled=true` before scheduling; runs otherwise skip with `disabled`.
- Capture can also trigger a detached idle Dream run when `dream.enabled=true`, volume adds reach `volume_trigger_count` (40), and `min_interval_hours` (6) elapsed; command includes `--delay 900`.
- See [DREAM_MECHANISM.md](DREAM_MECHANISM.md) before enabling apply mode; `commit_mode="shadow_alias"` requires programmatic Qdrant client and is not usable from standard CLI apply.

## Upgrades and reinstall

- **Code update without moving paths**: rerun `install.ps1` for each harness (or `-Harness all`). It re-renders hooks/MCP/config/state and reruns conformance. If hooks content changed and file is managed, `render-write` may require `-Force`.
- **Moved repo or stack path**: hooks and MCP entries contain absolute paths. Reinstall with `-Force` and matching `-McpJson`/`-Harness`; verify MCP files resolve to new paths (`install resolve-mcp`) and check for stale entries in other MCP candidate files.
- **New upstream core**: run `sync_core.py --check`; if upstream drifted, update explicit patch tables (see [DEVELOPER_GUIDE.md](DEVELOPER_GUIDE.md)), rebuild, and rerun install/conformance.
- **Config upgrade**: `-UpgradeScope` migrates only the legacy installer-default `repo` search scope to `global`, with backup and without changing user-marked scope/user_id. Other new keys keep built-in defaults; unknown keys preserved with warnings.
- **Data schema**: additive migrations run on open (`provenance.Registry._migrate`, evidence/ledger setup). Back up the data dir and stop active hooks/agents before copying.
- **Version rollback**: restore previous code and matching data backup together; there is no downgrade script. Do not point old code at a newer data dir without backup.

## Backup and restore

Back up while no agents/hooks/workers/Dream runs are active:

- `<data_dir>\config.json`, `install-state.json`
- `evidence.sqlite3` (plus `-wal`/`-shm` if present; use SQLite backup/VACUUM INTO for a consistent copy)
- `provenance.db`
- `archive-index.db`
- `archive\` (raw transcripts + meta/checkpoints)
- `renders\` (cache; optional)
- `<shared_dir>\memory-ledger.db` and `<shared_dir>\locks` (if shared dir is used)
- Qdrant collection snapshot from the stack

Restore: stop processes, restore files to the same data paths, start Qdrant/bridge, verify `status`/doctor and a small search. Config contains secrets only if `llm.api_key` was used; prefer env/keyring and secure backups accordingly.

## Uninstalling

```powershell
# Preview
.\scripts\uninstall.ps1 -Harness vscode -WhatIf

# Remove one harness (match install-time -McpJson/-Harness)
.\scripts\uninstall.ps1 -Harness vscode -McpJson "C:\Users\<you>\AppData\Roaming\Code\User\mcp.json"

# Remove every harness's managed entries
.\scripts\uninstall.ps1 -Harness all

# Destructive: also delete data dirs
.\scripts\uninstall.ps1 -Harness all -PurgeData
```

Uninstaller behavior:

1. `restore-surface` for every resolved VS Code/Copilot CLI MCP file: removes `mem0-companion`; restores `mem0-local` tool allowlist only when exactly ours; prints backup paths for removed `mem0-local`.
2. Python `uninstall` subcommand per harness:
   - VS Code/Copilot CLI hooks file removed only when `_mem0-adapter` marker matches exactly (unmanaged/unparseable skipped);
   - Claude `settings.json` managed block removed only when `_mem0_companion` marker present;
   - Codex config.toml marked notify/MCP lines removed; `hooks.json` managed groups removed;
   - JSON/TOML MCP entry removed;
   - Claude `CLAUDE.md`/Codex `AGENTS.md` marker-fenced instruction block removed;
   - data dir removed only with `-PurgeData` (`shutil.rmtree(..., ignore_errors=True)`).
3. Deletes `mem0-adapter-bridge` scheduled task if it exists.
4. `-WhatIf` prints the plan and exits before any adapter removal calls.
5. **`-PurgeData` has no extra confirmation prompt** in the current drivers/Python path; it deletes `claude-code-plugin`/`codex-plugin` siblings and the primary data dir when selected. Treat it as irreversible and back up first.
6. Dream OS scheduler entries are managed separately via `dream schedule uninstall`; `uninstall.ps1` does not remove them.
7. The uninstaller does not recreate a removed `mem0-local` server entry; restore it manually from the `.bak-*` file if needed.

## Optional stack and gateway patches

These helper scripts modify external tools and are separate from adapter installation:

- `python scripts\patch_stack_mcp.py [--stack-dir C:\git\ad-hoc\mem0-install] [--dry-run]`
  - Copies `mcp_audit.py` beside the stack's `mem0_mcp.py`, inserts `from mcp_audit import audit_tool`, adds `@audit_tool("mem0-local", "<tool>")`, writes `mem0_mcp.py.bak` once, is idempotent, exits 3 with a manual snippet on unexpected file shape.
- `python scripts\patch_copilot_gateway.py (--check|--apply|--revert) [--extension-js PATH]`
  - Discovers the highest-version gateway extension under `~/.vscode/extensions` and `~/.vscode-insiders/extensions`; backs up once to `.mem0-orig.bak`; `--revert` restores byte-for-byte and removes the backup. Review the script before applying; extension updates can overwrite/change its target.

Always pass `--dry-run`/`--check` first and keep backups.

## Monitoring and maintenance

- Daily/periodic checks: `status --json`, `doctor --llm --json`, bridge `/health` (if enabled), `dream status --json`.
- Logs: `<data_dir>/logs/{hooks.jsonl,bridge.log}`, `<data_dir>/plugin-errors.log` (data-dir root; `status.py` checks `logs/plugin-errors.log`), `<data_dir>/flush-worker.log`, MCP audit daily JSONL (default `C:\temp\logs\mem0`, overrides `MEM0_CODE_MCP_LOG_DIR` etc., fallback `<data_dir>/logs/mcp`), Dream logs (10 MB rotation ×4). Worker/error/bridge logs and error text are append-only, not rotated automatically, and not guaranteed redacted.
- Pending handoffs: inspect `<data_dir>/pending/`; stale `.running` older than 300 s recovered at session start; pending jobs older than 7 days discarded; recovery launches at most 5; late transcript retry defaults to 1 retry after 1 s (`MEM0_CODE_LATE_TRANSCRIPT_RETRY`).
- Archive/index: index skips sessions over `archive_sync_index_max_bytes` (32 MiB default); no automatic archive finalize/gc caller exists.
- Backups: schedule periodic copies of provenance/evidence/ledger/archive and Qdrant snapshots before upgrades/migrations.
- Disk hygiene: monitor `archive/`, `renders/`, `pending/`, logs, Dream backups; prune render cache safely, archive only with explicit retention policy.

## Known deployment limitations

- Windows-only installer drivers; POSIX setup is manual.
- Installer probes hard-code `127.0.0.1:6333/healthz` (Qdrant hard gate) and `127.0.0.1:3030/v1/models` (LLM soft check). Moving services to other ports/hosts can yield false "llm: false" or abort install; use `-Force`? (No bypass for Qdrant pre-flight; adjust the driver or run on defaults.)
- The developer vendor check requires a real upstream Git clone; regular-user installs use `-SkipVendorCheck` and the vendored `adapter/core`.
- Direct `install.ps1` requires the repo `.venv`; `install-mem0-companion.ps1` creates it and installs `pytest` when missing.
- `install.self_test_hook()` exists and is tested but is not wired into `install.ps1` or a CLI subcommand; post-install probe uses `python.exe` rather than necessarily the rendered `pythonw.exe`; console-window/hook exactly-once behavior remains a manual check.
- `run_conformance.py` maps both `mini` and `eval` to `tests/eval`; the full 50-question eval gate is not separately wired there.
- MCP audit default dir `C:\temp\logs\mem0` may not exist on a fresh machine; audit failures are swallowed, so create the dir or set `MEM0_CODE_MCP_LOG_DIR`/`mcp_log_dir`.
- Egress gate limits: direct `llm.provider=openai`/`anthropic` with empty `base_url`, inherited stack/Qdrant endpoints, plain HTTP remote `base_url` with egress enabled, and raw `MEM0_API_URL` are verified caveats; local-only operation is not enforced as a network firewall.
- `config.py` validates some keys with no runtime consumer (`copilot_memory`, `dedupe_similarity_threshold`, `llm.concurrency`, `backfill.batch_size`, `backfill.llm_concurrency`, `eval.question_files`). `dream.max_cluster_size` and `dream.max_cluster_prompt_tokens` are enforced by collector splitting.
- Older documentation under `docs/design-and-specs/` occasionally conflicts with current code (hook event count, `mem0-local` default handling, migrate options, reopen verification); current code and [CHANGELOG.md](../CHANGELOG.md) win.

## Related documents

- [TECHNICAL_GUIDE.md](TECHNICAL_GUIDE.md)
- [CONFIGURATION_REFERENCE.md](CONFIGURATION_REFERENCE.md)
- [SECURITY.md](SECURITY.md)
- [DREAM_MECHANISM.md](DREAM_MECHANISM.md)
- [TROUBLESHOOTING.md](TROUBLESHOOTING.md)
- [API_REFERENCE.md](API_REFERENCE.md)
- [DATABASE_SCHEMA.md](DATABASE_SCHEMA.md)
- [IMPLEMENTATION_STATUS.md](IMPLEMENTATION_STATUS.md)
