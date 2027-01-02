# Technical Guide

Audience: technical support personnel and system administrators operating `mem0-companion`. This manual describes the **implemented** system in this repository: how components are installed, configured, started, stopped, connected, and diagnosed. Source code and tests are authoritative when documentation and implementation differ.

Related reference documents: [ARCHITECTURE.md](ARCHITECTURE.md), [CONFIGURATION_REFERENCE.md](CONFIGURATION_REFERENCE.md), [DATABASE_SCHEMA.md](DATABASE_SCHEMA.md), [API_REFERENCE.md](API_REFERENCE.md), [DREAM_MECHANISM.md](DREAM_MECHANISM.md), [DEPLOYMENT_OPERATIONS.md](DEPLOYMENT_OPERATIONS.md), [SECURITY.md](SECURITY.md), [TROUBLESHOOTING.md](TROUBLESHOOTING.md), and [TESTING_GUIDE.md](TESTING_GUIDE.md).

## Table of contents

- [1. System requirements and prerequisites](#1-system-requirements-and-prerequisites)
- [2. Manual installation, step by step](#2-manual-installation-step-by-step)
- [3. Installation commands and dependencies](#3-installation-commands-and-dependencies)
- [4. Environment variables and configuration](#4-environment-variables-and-configuration)
- [5. Project directory structure](#5-project-directory-structure)
- [6. Major modules and responsibilities](#6-major-modules-and-responsibilities)
- [7. Database systems and storage locations](#7-database-systems-and-storage-locations)
- [8. Internal service dependencies](#8-internal-service-dependencies)
- [9. Startup, shutdown, and restart procedures](#9-startup-shutdown-and-restart-procedures)
- [10. Complete information flow through the system](#10-complete-information-flow-through-the-system)
- [11. Logging and diagnostic procedures](#11-logging-and-diagnostic-procedures)
- [12. Database backup and restoration](#12-database-backup-and-restoration)
- [13. Upgrade and migration procedures](#13-upgrade-and-migration-procedures)
- [14. Common failure scenarios and troubleshooting](#14-common-failure-scenarios-and-troubleshooting)
- [15. Performance considerations and resource requirements](#15-performance-considerations-and-resource-requirements)
- [Support bundle and triage order](#support-bundle-and-triage-order)
- [Known operational constraints](#known-operational-constraints)
- [Related documents](#related-documents)

## 1. System requirements and prerequisites

The package has no server daemon, database server, or Docker requirement of its own. It runs inside the user's coding-agent host and depends on a separately managed local Mem0 stack/Qdrant deployment.

| Requirement | Verified implementation expectation | Verification / notes |
|---|---|---|
| Operating system | Windows is the primary deployment target for `scripts/install.ps1` and `scripts/uninstall.ps1`. The Python package and Dream scheduler have POSIX paths, but POSIX installation is manual (no POSIX driver is shipped). | PowerShell 5.1 and pwsh 7 are documented/tested targets for the drivers. |
| Python | CPython **3.11** is the verified environment: both the repo `.venv` and the local stack `.venv` are Python 3.11; installer error text instructs `py -3.11 -m venv .venv`. | Run `& $py --version`; source uses modern typing and should not be assumed to work on older interpreters without testing. |
| PowerShell | Windows PowerShell 5.1 or PowerShell 7 for `install.ps1` / `uninstall.ps1`. | `$PSVersionTable.PSVersion`. The drivers use temp files for JSON arguments because PowerShell quoting differs between 5.1 and 7. |
| Local Mem0 stack | A pre-existing stack root (`mem0_install`, default `C:\git\ad-hoc\mem0-install`) with `.venv\Scripts\python.exe`, a stack `config.json` (or `stack_topology` overrides), and an importable `Memory` factory (`mem0_factory`, default `mem0_local:get_memory`). | `install scan-stack` and `install probe-stack` validate candidates in the stack venv. |
| Qdrant | Local Qdrant REST endpoint, default `127.0.0.1:6333`; collection/embed model from stack config or `stack_topology` (`mem0`, `BAAI/bge-small-en-v1.5`, 384 dims in defaults). | `Invoke-WebRequest http://127.0.0.1:6333/healthz`; installer pre-flight probes this exact URL as a hard gate. |
| Embeddings | Local `fastembed` in the stack venv for cold recall/bridge, plus the stack's Mem0 embedding path for writes/Dream. | `recall.Searcher` imports `fastembed.TextEmbedding`/`SparseTextEmbedding` lazily. No cloud embedding is configured by this adapter. |
| Extraction / Dream LLM | Optional at install time (pre-flight LLM failure is a warning), required for automatic extraction and LLM-backed Dream stages. Local endpoint or explicitly approved remote provider. | Installer probes `http://127.0.0.1:3030/v1/models` only as a soft check; `doctor --llm` checks the actual configured provider. |
| Pydantic | Required for Dream structured-output models (`adapter/mem0_adapter/dream/models.py` and `dream/llm.py`). The Mem0 stack usually supplies it; verify in the stack venv. | `& $py -c "import pydantic; print(pydantic.__version__)"` in the stack `.venv`. |
| Provider SDKs (optional) | `anthropic` (`pip install anthropic`), `openai` (`pip install openai`), `boto3` (`pip install boto3`) are imported lazily only when that provider is selected; `keyring` is optional for key lookup. | Missing SDK errors map to `llm-provider-missing`; doctor prints remediation. |
| Repo test environment | Repository `.venv` with `pytest`. `install.ps1` checks that it exists and runs the install conformance group at the end. | Error message: `py -3.11 -m venv .venv ; .\.venv\Scripts\pip install pytest`. |
| Upstream clone | `C:\git\github\mem0-oss` (or `-Mem0Upstream`) must be a git clone for `scripts/sync_core.py --check`; the installer always runs this vendor-drift check and there is no skip switch. | `Test-Path "$Mem0Upstream\.git"`. Runtime execution does not need the upstream clone. |
| Host applications | One or more of VS Code (Copilot Chat), Copilot CLI, Claude Code, or Codex. Absent harness binaries cause that harness to be skipped during automated install unless `-Force`. | Hosts invoke hooks as short-lived subprocesses and launch the MCP server over stdio. |
| Hooks directory | The Windows driver's pre-flight hard-checks that `%USERPROFILE%\.copilot\hooks` exists (`$hooksDirOk = Test-Path ...`). | Create the directory (or install/launch the Copilot host that creates it) before running `install.ps1`. |
| Disk and permissions | User-writable data/log/archive directories and a writable MCP audit directory. No administrator elevation is required for per-user files; scheduled tasks run as the logged-on user. | Default data dir `%USERPROFILE%\.mem0\vscode-copilot-plugin`; default `mcp_log_dir` is `C:\temp\logs\mem0`. |

### Ports and network scope

- **Qdrant REST**: `127.0.0.1:6333` by default (`stack_topology` or stack config may override for recall; the PowerShell pre-flight still probes `127.0.0.1:6333`).
- **Local LLM endpoint**: commonly `127.0.0.1:3030`; the actual endpoint is whatever `llm.base_url` / `llm_smart.base_url` selects. Non-loopback `base_url` values and Bedrock require `llm.allow_cloud_egress=true`; `llm_smart` and Dream enforce their own vendor-cloud checks, but direct `llm.provider=openai` or `anthropic` with an empty `base_url` is not rejected by `_validate_llm` (verified gap; see [SECURITY.md](SECURITY.md) and [IMPLEMENTATION_STATUS.md](IMPLEMENTATION_STATUS.md)). Keep `provider=stack` or an explicit loopback `base_url` for local-only operation.
- **Warm bridge**: `127.0.0.1:<bridge_port>` (default `8791`; new sibling configs seed `8791`/`8792`/`8793`). No authentication; loopback-only.
- **MCP**: stdio pipes from the host; no listening port.
- **Hooks/worker**: local stdin JSON and files; no listening port.
- **No telemetry/cloud**: vendored endpoints are neutralized, Mem0 telemetry is disabled before imports, and static/runtime tests enforce loopback-only by default. See [SECURITY.md](SECURITY.md).

## 2. Manual installation, step by step

There are two implemented installation paths. The Windows script is a **driver** over Python primitives in `mem0_adapter.install`; the primitives can be invoked directly for manual/POSIX installation. Do not hand-write host configuration files when the primitives can merge them safely.

### 2.1 Automated driver (Windows, verified implementation flow)

Run from the repository root after satisfying the prerequisites:

```powershell
# Preview planned paths/writes. NOTE: -WhatIf still runs the repo-venv check,
# vendor check, stack scan/probe, harness detection, pre-flight probes, and MCP resolution.
.\scripts\install.ps1 -Harness vscode -HookCoverage medium -HookPython auto `
  -Mem0Install "C:\git\ad-hoc\mem0-install" -Mem0Upstream "C:\git\github\mem0-oss" -WhatIf

# Install one harness
.\scripts\install.ps1 -Harness vscode -HookCoverage medium -HookPython auto `
  -Mem0Install "C:\git\ad-hoc\mem0-install" -Mem0Upstream "C:\git\github\mem0-oss"

# Install every supported harness (vscode, copilot-cli, claude-code, codex)
.\scripts\install.ps1 -Harness all -HookCoverage medium -SingleSurface remove
```

Actual `install.ps1` flow (source-verified):

1. Resolve `-InstallRoot`, set `$VenvPy = <Mem0Install>\.venv\Scripts\python.exe`, `$RepoPy = <InstallRoot>\.venv\Scripts\python.exe`, and `PYTHONPATH=<InstallRoot>\adapter`.
2. Verify the repo `.venv` exists; abort with creation instructions if missing.
3. Run `python scripts\sync_core.py --check --upstream <Mem0Upstream>`; fail on vendor drift or missing clone.
4. If `-Mem0Factory` is empty, run `install scan-stack --mem0-install <Mem0Install>`. Multiple candidates stop the install until `-Mem0Factory` is supplied. Then run `install probe-stack`; an unimportable factory warns and lists candidates but does not abort.
5. For each selected harness, run `install detect --harness <h>` (binary probe and duplicate/foreign capture-engine warning) and optional conflict checks. A missing harness binary is skipped unless `-Force`.
6. Run pre-flight checks from `install.ps1`: Qdrant `http://127.0.0.1:6333/healthz` (hard), LLM `http://127.0.0.1:3030/v1/models` (soft), stack factory import, hooks directory, vendor check. `install pre-flight` fails the install if a hard check fails; LLM is `--llm-required false`.
7. Resolve per-harness targets with `install harness-targets` and effective MCP files with `install resolve-mcp` for VS Code/Copilot CLI (or the explicit `-McpJson`).
8. `-WhatIf`: print resolved target paths/planned actions and exit **without writing**, after probes have already run.
9. Per harness:
   - write/merge `config.json` via `install write-config` (siblings inherit only `stack_topology`, `llm`, `user_id` from the primary data dir via `--base-data-dir`);
   - render hooks with `install render-write` (JSON hooks file, Claude managed settings block, or Codex `hooks.json`);
   - for Claude Code/Codex, upsert the marker-fenced instruction block into `CLAUDE.md`/`AGENTS.md` with `install upsert-instruction`;
   - for Codex, set `notify` (`set-notify`), set `[features] codex_hooks = true` (`set-codex-features`), and write `[mcp_servers.mem0-companion]` (`set-mcp-toml`);
   - for JSON MCP hosts, call `install apply-surface` with the configured `-SingleSurface` policy (default `remove`);
   - optionally run `install upgrade-scope`;
   - write `install-state.json` with version `0.1.0`, parameters, and resolved hook interpreter.
10. Optionally register the logon bridge task (`schtasks /Create /TN "mem0-adapter-bridge" /TR ... /SC ONLOGON /RL LIMITED /F`) when `-RegisterTask`.
11. Driver-level probe directly starts the registered dispatcher (`session-start`) and sends an MCP `initialize` handshake with `PYTHONPATH` cleared, using the stack venv. This catches entry-point breakage that the repo-venv test cannot see.
12. Run `scripts\run_conformance.py --group install --data-dir <DataDir> --upstream <Mem0Upstream>` with the repo venv; a non-zero result throws `smoke gate failed`.

If a managed hooks file differs on reinstall, `render-write` refuses unless `-Force`; unmanaged or unparseable files are never overwritten even with force.

### 2.2 Manual installation using the Python installer primitives

This path works without PowerShell and is the basis for POSIX/manual installation. All writes still go through `mem0_adapter.install`, so managed markers, backups, and refusal rules are preserved. Replace placeholders with real paths.

**Step 1 — set variables and verify stack/Qdrant.**

```powershell
$Repo = "C:\path\to\mem0-companion"
$Stack = "C:\path\to\mem0-stack"
$Py = Join-Path $Stack ".venv\Scripts\python.exe"
$Dispatcher = Join-Path $Repo "adapter\mem0_adapter\dispatcher.py"
$McpEntry = Join-Path $Repo "adapter\mem0_adapter\conversation_mcp.py"
$env:PYTHONPATH = Join-Path $Repo "adapter"

Invoke-WebRequest -UseBasicParsing "http://127.0.0.1:6333/healthz" | Out-Null
& $Py -m mem0_adapter.install scan-stack --mem0-install $Stack
& $Py -m mem0_adapter.install probe-stack --mem0-install $Stack --factory "mem0_local:get_memory"
```

**Step 2 — choose harness data directories and write `config.json`.**

Data directory mapping is implemented in `install.ps1`: VS Code/Copilot CLI share `$DataDir`; Claude Code and Codex use siblings named `claude-code-plugin` and `codex-plugin` under the parent of `$DataDir`.

```powershell
$ShellHome = $env:USERPROFILE
$DataRoot = Join-Path $ShellHome ".mem0"
$DataDir = Join-Path $DataRoot "vscode-copilot-plugin"   # primary for vscode/copilot-cli
$DataClaude = Join-Path $DataRoot "claude-code-plugin"
$DataCodex = Join-Path $DataRoot "codex-plugin"

$params = @{
  mem0_install = $Stack
  mem0_factory = "mem0_local:get_memory"
  python_exe = $Py
  hook_coverage = "medium"
  hook_python = "auto"
  warm_bridge = $false
  search_scope = "global"
  source_agent = "vscode-copilot"
  host = "vscode"
  llm = @{ provider = "stack"; model = ""; base_url = "" }
} | ConvertTo-Json -Depth 5 -Compress
[System.IO.File]::WriteAllText("$env:TEMP\mem0-params.json", $params, [System.Text.UTF8Encoding]::new($false))

$paramsClaude = @{
  mem0_install = $Stack; mem0_factory = "mem0_local:get_memory"; python_exe = $Py
  hook_coverage = "medium"; hook_python = "auto"; warm_bridge = $false
  source_agent = "claude-code"; host = "claude-code"
} | ConvertTo-Json -Compress
[System.IO.File]::WriteAllText("$env:TEMP\mem0-params-claude.json", $paramsClaude, [System.Text.UTF8Encoding]::new($false))

$paramsCodex = @{
  mem0_install = $Stack; mem0_factory = "mem0_local:get_memory"; python_exe = $Py
  hook_coverage = "medium"; hook_python = "auto"; warm_bridge = $false
  source_agent = "codex"; host = "codex"
} | ConvertTo-Json -Compress
[System.IO.File]::WriteAllText("$env:TEMP\mem0-params-codex.json", $paramsCodex, [System.Text.UTF8Encoding]::new($false))

& $Py -m mem0_adapter.install write-config --data-dir $DataDir --params-file "$env:TEMP\mem0-params.json"
& $Py -m mem0_adapter.install write-config --data-dir $DataClaude --base-data-dir $DataDir --params-file "$env:TEMP\mem0-params-claude.json"
& $Py -m mem0_adapter.install write-config --data-dir $DataCodex --base-data-dir $DataDir --params-file "$env:TEMP\mem0-params-codex.json"
```

Sibling configs inherit only `stack_topology`, `llm`, and `user_id` from `--base-data-dir`. Edit the generated `<data_dir>\config.json` files to add LLM keys, `llm_smart`, `dream`, bridge ports, or other keys from [CONFIGURATION_REFERENCE.md](CONFIGURATION_REFERENCE.md). Later `write-config` calls merge and preserve existing keys.

**Step 3 — resolve exact host target paths (and MCP candidates).**

```powershell
& $Py -m mem0_adapter.install harness-targets --harness vscode --home $ShellHome --appdata $env:APPDATA
& $Py -m mem0_adapter.install resolve-mcp --harness vscode --home $ShellHome --appdata $env:APPDATA
& $Py -m mem0_adapter.install harness-targets --harness claude-code --home $ShellHome --appdata $env:APPDATA
& $Py -m mem0_adapter.install harness-targets --harness codex --home $ShellHome --appdata $env:APPDATA
```

Expected target shapes:

| Harness | Hook/config target | MCP target | Instruction file |
|---|---|---|---|
| `vscode` | `%USERPROFILE%\.copilot\hooks\mem0-adapter.json` | `%APPDATA%\Code\User\mcp.json`; `resolve-mcp` may also select existing `%USERPROFILE%\.copilot\mcp-config.json` | None by installer driver |
| `copilot-cli` | Same hooks file as `vscode` | `%USERPROFILE%\.copilot\mcp-config.json` | None |
| `claude-code` | Managed `hooks` block in `%USERPROFILE%\.claude\settings.json` | `%USERPROFILE%\.claude.json` | `%USERPROFILE%\.claude\CLAUDE.md` marker block |
| `codex` | `notify` + managed groups in `%USERPROFILE%\.codex\config.toml` / `hooks.json` | `[mcp_servers.mem0-companion]` in `%USERPROFILE%\.codex\config.toml` | `%USERPROFILE%\.codex\AGENTS.md` marker block |

**Step 4 — create per-harness MCP entry JSON files.**

```powershell
function Write-McpEntry($path, $dataDir) {
  $obj = @{ command = $Py; args = @($McpEntry, "--data-dir", $dataDir) } | ConvertTo-Json -Compress
  [System.IO.File]::WriteAllText($path, $obj, [System.Text.UTF8Encoding]::new($false))
}
Write-McpEntry "$env:TEMP\mem0-entry-vscode.json" $DataDir
Write-McpEntry "$env:TEMP\mem0-entry-claude.json" $DataClaude
Write-McpEntry "$env:TEMP\mem0-entry-codex.json" $DataCodex
```

**Step 5 — render/merge hooks.**

```powershell
& $Py -m mem0_adapter.install render-write --python $Py --dispatcher $Dispatcher `
  --coverage medium --hook-python auto --harness vscode --data-dir $DataDir `
  --target (Join-Path $ShellHome ".copilot\hooks\mem0-adapter.json")

& $Py -m mem0_adapter.install render-write --python $Py --dispatcher $Dispatcher `
  --coverage medium --hook-python auto --harness claude-code --data-dir $DataClaude `
  --target (Join-Path $ShellHome ".claude\settings.json")

& $Py -m mem0_adapter.install render-write --python $Py --dispatcher $Dispatcher `
  --hook-python auto --harness codex --data-dir $DataCodex `
  --target (Join-Path $ShellHome ".codex\hooks.json")
```

`render-write` prints JSON including `status`, `path`, `hook_python_resolved`, and warnings. `refused` means the target is unmanaged/unparseable or differs without `--force`.

**Step 6 — configure Codex and instruction blocks.**

```powershell
$codexCfg = Join-Path $ShellHome ".codex\config.toml"
& $Py -m mem0_adapter.install set-notify --config $codexCfg --python $Py --dispatcher $Dispatcher --data-dir $DataCodex --hook-python auto
& $Py -m mem0_adapter.install set-codex-features --config $codexCfg --key codex_hooks
& $Py -m mem0_adapter.install set-mcp-toml --config $codexCfg --name mem0-companion --entry-file "$env:TEMP\mem0-entry-codex.json"
& $Py -m mem0_adapter.install upsert-instruction --path (Join-Path $ShellHome ".claude\CLAUDE.md")
& $Py -m mem0_adapter.install upsert-instruction --path (Join-Path $ShellHome ".codex\AGENTS.md")
```

**Step 7 — register the MCP server and apply the single-surface policy.**

Use the effective files reported by `resolve-mcp` for VS Code/Copilot CLI; the paths below illustrate the known host targets.

```powershell
& $Py -m mem0_adapter.install apply-surface --mcp-json (Join-Path $ShellHome ".copilot\mcp-config.json") `
  --name mem0-companion --disable-local remove --entry-file "$env:TEMP\mem0-entry-vscode.json"
& $Py -m mem0_adapter.install apply-surface --mcp-json (Join-Path $env:APPDATA "Code\User\mcp.json") `
  --name mem0-companion --disable-local remove --entry-file "$env:TEMP\mem0-entry-vscode.json"
& $Py -m mem0_adapter.install apply-surface --mcp-json (Join-Path $ShellHome ".claude.json") `
  --name mem0-companion --disable-local keep --entry-file "$env:TEMP\mem0-entry-claude.json"
```

Use `--disable-local remove|allowlist|keep` deliberately. `remove` deletes `mem0-local` after a timestamped backup; `allowlist` leaves only `list_memories`, `update_memory`, `delete_memory`; `keep` leaves it untouched. Only write files that `resolve-mcp` reports as effective for that host.

**Step 8 — write install state and optionally register tasks.**

```powershell
@'{"hook_coverage":"medium","hook_python":"auto","warm_bridge":false}'@ | Set-Content -Encoding UTF8 "$env:TEMP\mem0-state.json"
& $Py -m mem0_adapter.install write-state --data-dir $DataDir --version 0.1.0 --params-file "$env:TEMP\mem0-state.json"

# Optional logon bridge task (Windows)
schtasks /Create /TN "mem0-adapter-bridge" /TR "`"$Py`" `"$Repo\adapter\mem0_adapter\bridge.py`"" /SC ONLOGON /RL LIMITED /F
# Optional Dream schedule (Windows Task Scheduler, systemd/cron, or launchd depending on OS)
& $Py -m mem0_adapter dream schedule install --data-dir $DataDir --json
```

**Step 9 — verify the manual install.**

```powershell
# Use an isolated data dir for smoke probes so production user data is not touched.
$env:MEM0_CODE_DATA_DIR = "$env:TEMP\mem0-manual-smoke"
'{"session_id":"manual-probe"}' | & $Py $Dispatcher session-start --harness vscode
$handshake = '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"probe","version":"0"}}}'
$handshake | & $Py $McpEntry --data-dir $DataDir | Out-String

# Production checks (after clearing the scratch override)
Remove-Item Env:\MEM0_CODE_DATA_DIR -ErrorAction SilentlyContinue
& $Py -m mem0_adapter status --paths --json
& $Py -m mem0_adapter doctor --llm --json
& "C:\path\to\mem0-companion\.venv\Scripts\python.exe" scripts\run_conformance.py --group install --data-dir $DataDir --upstream "C:\git\github\mem0-oss"
```

The MCP handshake must contain `mem0-companion`; the dispatcher probe must exit `0`. Restart/reload the host afterward so it reads the rendered hook and MCP files.

## 3. Installation commands and dependencies

### Driver scripts

| Command | Purpose |
|---|---|
| `.\scripts\install.ps1 [options]` | Windows install driver (pre-flight, stack discovery, config/hooks/MCP/instruction/state writes, optional task, probes, conformance). |
| `.\scripts\uninstall.ps1 [options]` | Removes only managed entries/config blocks; preserves data unless `-PurgeData`. |

Key `install.ps1` parameters: `-InstallRoot`, `-DataDir`, `-Mem0Install`, `-Mem0Factory`, `-Mem0Upstream`, `-McpJson`, `-HooksFile`, `-Harness vscode|copilot-cli|claude-code|codex|all`, `-HookCoverage minimum|medium|full`, `-HookPython auto|python|pythonw`, `-WarmBridge`, `-SourceAgent`, `-UpgradeScope`, `-SingleSurface allowlist|remove|keep`, `-RegisterTask`, `-Force`, `-WhatIf`.

Key `uninstall.ps1` parameters: `-InstallRoot`, `-DataDir`, `-Mem0Install`, `-McpJson`, `-Harness`, `-PurgeData`, `-WhatIf`. `uninstall.ps1 -WhatIf` exits before calling adapter removal primitives. `-PurgeData` deletes data directories without an additional prompt.

### Python installer subcommands

Run with the stack Python and `PYTHONPATH=<repo>\adapter`:

`pre-flight`, `probe-stack`, `scan-stack`, `render-write`, `harness-targets`, `remove-hooks`, `detect`, `upgrade-scope`, `register-mcp`, `unregister-mcp`, `resolve-mcp`, `apply-surface`, `restore-surface`, `set-notify`, `remove-notify`, `set-mcp-toml`, `remove-mcp-toml`, `write-config`, `write-state`, `uninstall`, `set-codex-features`, `upsert-instruction`, `remove-instruction`.

Representative commands:

```powershell
$env:PYTHONPATH = "C:\path\to\mem0-companion\adapter"
$py = "C:\path\to\mem0-stack\.venv\Scripts\python.exe"

& $py -m mem0_adapter.install scan-stack --mem0-install "C:\path\to\mem0-stack"
& $py -m mem0_adapter.install probe-stack --mem0-install "C:\path\to\mem0-stack" --factory "mem0_local:get_memory"
& $py -m mem0_adapter.install pre-flight --qdrant true --llm true --venv true --hooks-dir true --vendor true
& $py -m mem0_adapter.install resolve-mcp --harness vscode --home $env:USERPROFILE --appdata $env:APPDATA
& $py -m mem0_adapter.install upgrade-scope --config "$env:USERPROFILE\.mem0\vscode-copilot-plugin\config.json" --dry-run true
& $py -m mem0_adapter.install restore-surface --mcp-json "$env:APPDATA\Code\User\mcp.json"
```

### Vendor/core and verification commands

```powershell
# Verify vendored adapter/core matches upstream + local patch pipeline
& "C:\path\to\mem0-companion\.venv\Scripts\python.exe" scripts\sync_core.py --check --upstream "C:\git\github\mem0-oss"
# Static no-cloud URL-literal audit
& "C:\path\to\mem0-companion\.venv\Scripts\python.exe" scripts\sync_core.py --audit
# Rebuild adapter/core from upstream read-only clone (only when intentionally updating vendor)
& "C:\path\to\mem0-companion\.venv\Scripts\python.exe" scripts\sync_core.py --upstream "C:\git\github\mem0-oss"
# Repository tests and conformance gate
& "C:\path\to\mem0-companion\.venv\Scripts\python.exe" -m pytest tests\unit -q
& "C:\path\to\mem0-companion\.venv\Scripts\python.exe" scripts\run_conformance.py --group install --data-dir "$env:TEMP\mem0-conformance"
```

### Dependencies and their consumers

| Dependency | Required by | Notes |
|---|---|---|
| Python standard library (`sqlite3`, `http.server`, `json`, `argparse`, `pathlib`, `threading`, `urllib`, `hashlib`, `subprocess`, `msvcrt`/`fcntl`) | Adapter modules, config, transport, locks, MCP, bridge, installer | Core adapter is deliberately stdlib-first. |
| Mem0 stack package and stack `config.json` | Extraction/writes through `Memory`, Dream Qdrant access, stack topology discovery | Injected into `sys.path` through `local_swap`/`stack_config`; stack venv is the runtime Python. |
| `fastembed` | `recall.Searcher` cold path and warm bridge | Lazily imported inside search construction; missing/failed model load degrades recall. |
| Qdrant (HTTP REST) | All memory storage/recall/Dream commits; direct access via `qdrant_rest.QdrantRest` for recall/migration/Dream | Default `127.0.0.1:6333`, collection `mem0`. |
| `pydantic` | `dream/models.py`, `dream/llm.py` structured schemas | Needed for Dream LLM stages; doctor/Dream failure reports missing module. |
| `anthropic`, `openai`, `boto3` | `llm_provider`/Dream transports when corresponding provider is configured | Optional, lazy; `llm-provider-missing` reason and install hint when absent. |
| `keyring` | Optional API key resolution | Service `mem0-companion`, username `llm`; failures are swallowed. |
| `pytest` | Repo `.venv` tests/conformance | Not required in the stack runtime venv. |
| Git | Upstream clone check (`sync_core --check`) | Upstream is opened read-only by the vendor script; never hand-edit `adapter/core/`. |

## 4. Environment variables and configuration

### Configuration sources and precedence

`adapter/mem0_adapter/config.py::load_config()` merges:

1. `DEFAULTS` in `config.py`;
2. `<data_dir>/config.json` (JSON object; unknown keys preserved with warnings);
3. environment overrides.

Data directory selection is special because it also locates `config.json`:

- `read_dir = env_data_dir or argument data_dir or <home>/.mem0/vscode-copilot-plugin`, where env data-dir keys include `MEM0_CODE_DATA_DIR` and `PLUGIN_OPTION_DATA_DIR`;
- a `data_dir` value inside `config.json` is also honored, with final precedence `env data_dir > config.json data_dir > argument > default`;
- `--plugin-data-dir` on the dispatcher and `--data-dir`/`--plugin-data-dir` on `conversation_mcp` override ambient environment for that process.

`load_config()` raises `ConfigError` on invalid enum/range/domain values. Entry points use `load_config_safe()`, which records a warning and falls back to defaults so hooks/status can still operate. `Config.warnings` is surfaced by `status` and `doctor`.

### Environment variables used outside generic config mapping

| Variable | Consumer | Behavior |
|---|---|---|
| `PLUGIN_OPTION_<KEY>`, `MEM0_CODE_<KEY>` | `config.py` | Map to top-level DEFAULTS keys; values coerced to the default type (booleans accept 1/true/yes/on and 0/false/no/off; nested blocks must be JSON text). |
| `MEM0_CODE_DATA_DIR`, `PLUGIN_OPTION_DATA_DIR` | config, dispatcher, MCP, hooks, status | Data directory override; MCP/dispatcher flags take precedence for that process. |
| `MEM0_USER_ID` | config/scoping/core | Identity override for scratch/testing; normally `user_id` defaults to lower-cased OS username. |
| `MEM0_TELEMETRY` | package/entry points | Forced to `"false"` before mem0 imports; inherited true is overridden. |
| `MEM0_CODE_AUTO_FLUSH` | autoschedule/core | Auto-flush kill switch; false/0/no/off/empty disables. |
| `MEM0_CODE_IDLE_FLUSH_SECONDS` | autoschedule | Idle handoff delay (default 300 s); `0` disables the idle path. |
| `MEM0_CODE_STACK_PROBE` | autoschedule | Opt-in TCP probe of stack LLM on the idle path; off by default. |
| `MEM0_CODE_STALE_FLUSH_SECONDS` | handoff | Stale handoff threshold (default 600 s). |
| `MEM0_CODE_LATE_TRANSCRIPT_RETRY` | flush worker | Pre-compact `nothing-to-flush` retry count (default 1; `-1` disables). |
| `MEM0_CODE_EXTRACTION_WAIT_SECONDS` | flush worker | Max wait for an inflight flush on session-end (default 120 s). |
| `MEM0_SESSION_ID`, `MEM0_CODE_SESSION_ID` | session_context | Explicit session correlation for `memory_add` (blank/wildcards ignored). |
| `MEM0_LLM_API_KEY` | llm_provider default `api_key_env` | API key source when `llm.api_key_env` is not changed. |
| `MEM0_CODE_MCP_LOG_DIR`, `PLUGIN_OPTION_MCP_LOG_DIR` | mcp_audit | Override MCP audit directory (env > plugin config > stack config > default). |
| `MEM0_CODE_MCP_LOG_ENABLED`, `MEM0_CODE_MCP_LOG_INCLUDE_ARGS`, `MEM0_CODE_MCP_LOG_MAX_CHARS`, `MEM0_CODE_MCP_LOG_RETENTION_DAYS` | mcp_audit | Audit switches and retention. |
| `MEM0_API_KEY`, `PLUGIN_OPTION_API_KEY`, `CLAUDE_PLUGIN_OPTION_API_KEY`, `CLAUDE_PLUGIN_OPTION_MEM0_API_KEY` | vendored core/local_swap | Legacy key inputs; local-only swap uses sentinel `local-stack` and does not call cloud endpoints. |
| `CLAUDE_CONFIG_DIR`, `CLAUDE_PROJECT_DIR`, `CLAUDE_PLUGIN_ROOT`, `CODEX_HOME`, `CODEX_SANDBOX`, `COPILOT_CLI`, `COPILOT_AGENT` | harness/transcript detection | Used when explicit `--harness` is absent. |

Full key/default/validation reference: [CONFIGURATION_REFERENCE.md](CONFIGURATION_REFERENCE.md).

### Verification of critical defaults

- `search_scope="global"` (resolves to `user_id` filter only); `mine` is a deprecated alias of `global`.
- `top_k=5`, `max_context_chars=4000`, `min_query_chars=20`, `warm_bridge=false`, `bridge_port=8791`, `bridge_idle_minutes=30`, `bridge_fallback=true`, `bridge_search_timeout_ms=1500`.
- `dedupe=0`; `archive_sync_enabled=true`; `archive_sync_index_max_bytes=33554432`.
- `llm.provider="auto"`, `llm.api_key_env="MEM0_LLM_API_KEY"`, `llm.allow_cloud_egress=false`, `llm.redact_home_paths=true`.
- `dream.enabled=false`, `dream.mode="plan"`, `dream.commit_mode="staged_journal"`, `dream.schedule_local_time="02:30"`, `dream.max_mutations_per_run=50`, `dream.max_wall_seconds=10800`, `dream.min_free_ram_mb=4096`.

Example local configuration (`<data_dir>/config.json`):

```json
{
  "mem0_install": "C:\\git\\ad-hoc\\mem0-install",
  "mem0_factory": "mem0_local:get_memory",
  "hook_coverage": "medium",
  "hook_python": "auto",
  "search_scope": "global",
  "warm_bridge": true,
  "bridge_port": 8791,
  "mcp_log_dir": "C:\\temp\\logs\\mem0",
  "dedupe": 40,
  "llm": {
    "provider": "openai",
    "model": "local-fast-model",
    "base_url": "http://127.0.0.1:3030/v1",
    "api_key_env": "MEM0_LLM_API_KEY"
  },
  "llm_smart": {
    "provider": "anthropic",
    "model": "smart-model",
    "base_url": "http://127.0.0.1:3040/anthropic",
    "api_key_env": "MEM0_SMART_LLM_API_KEY"
  },
  "dream": {
    "enabled": true,
    "mode": "plan",
    "commit_mode": "staged_journal"
  }
}
```

Notes:

- A non-loopback `llm.base_url`/`llm_smart.base_url` is refused unless `allow_cloud_egress=true`; `aws_bedrock` also requires region and allowed model prefix. Direct `llm.provider=openai`/`anthropic` with an empty `base_url` is an exception to this validation (see [SECURITY.md](SECURITY.md)); `allow_cloud_egress=true` does not require HTTPS. Inherited stack embedder/Qdrant settings are not egress-checked by the adapter.
- Setting `llm_smart.provider` or `llm_smart.base_url` makes smart endpoint fields independent and they fall back to `DEFAULTS["llm"]` rather than the base endpoint/key; unset `model`/sampling still inherit from `llm`.
- Setting `warm_bridge` through `install.ps1` uses its `-WarmBridge` switch (default `false`) and overrides the fresh-config seed value. Set it explicitly in `config.json` if you need the bridge.
- Long-lived processes (`bridge`, `conversation_mcp`) read config at startup; hooks are short-lived and read per invocation; workers reload config per job.
- Validated keys with no active consumer outside `config.py`: `copilot_memory`, `dedupe_similarity_threshold`, `llm.concurrency`, `backfill.batch_size`, `backfill.llm_concurrency`, `eval.question_files`. Do not expect them to change runtime behavior. `dream.max_cluster_size` and `dream.max_cluster_prompt_tokens` are enforced during deterministic cluster splitting.

## 5. Project directory structure

### Repository layout

```text
mem0-companion/
  adapter/
    core/                       Vendored, patched agent-plugin-core (generated by scripts/sync_core.py)
      memory_core.py            EvidenceStore, core search/flush entry points, redaction, local-swap patch
      flush_worker.py           Detached worker main
      hook_runner.py            Hook helpers, handoff launch, pending recovery
      mcp_server.py             Legacy mem0-local MCP server
      memory_cli.py             Legacy memory CLI
      telemetry.py              Patched telemetry (disabled)
    mem0_adapter/
      __init__.py               Version, telemetry env guard
      __main__.py               Package CLI dispatch
      config.py                 DEFAULTS, merge, validation, path/identity resolution
      platforms.py              OS helpers, hook interpreter resolution, redaction/log helpers
      harnesses.py              Harness profiles and detection
      dispatcher.py             Hook action ingress, recall injection, archive sync, scheduling
      handoff.py                Atomic pending handoff files and stale reaper
      autoschedule.py           Stop-time periodic/idle flush scheduling
      capture.py                Incremental extraction, provenance linking, reinforcement/dedupe/Dream trigger
      transcript.py             Transcript path resolution and byte-cursor JSONL reader
      parsers/                  copilot-events, claude-code-jsonl, codex-jsonl, local-chatsessions
      normalizer.py             Message normalization, bounds, injected-span/memory-tool elision
      archive.py                Transcript archive store and meta/checkpoints
      archive_sync.py           Synchronous archive + registry enrich + FTS upsert
      archive_index.py          FTS5 conversation index
      viewer.py                 Markdown archive renderer
      reopen.py                 Reopen status contract/UI steps/STOP instruction
      provenance.py             SQLite provenance registry and migrations
      ledger.py                 Shared memory/Dream ledger schema and aggregation
      local_swap.py             Rebound core functions, cold/warm recall, bridge integration
      recall.py                 Hybrid search, ranking, recall formatting
      bridge.py                 Loopback warm HTTP bridge
      trigger.py                First/on-demand/mid-session trigger decisions
      dedupe.py                 Post-pass duplicate marking/merge bands
      reinforce.py              Capture-time and recall-observed reinforcement
      tags.py                   Tag normalization/hashtag extraction
      entities.py               Entity extraction helpers
      categories.py             Category constants
      orientation.py            Orientation index load/render/rewrite
      session_context.py        MCP active-session correlation
      conversation_mcp.py       stdio MCP server (`mem0-companion`)
      mcp_audit.py              Daily MCP audit JSONL
      federation.py             Cross-harness sibling registry/index reads
      llm_provider.py           Provider/dialect/key/egress/redaction/doctor/Memory factory
      stack_config.py           Stack config/topology discovery
      status.py                 Read-only diagnostics JSON and legacy quarantine
      install.py                Installer primitives and CLI
      backfill.py               Historical source import
      eval.py                   Evaluation CLI/runner
      migrate.py                Approved identity migration
      qdrant_rest.py            Qdrant REST client
      payload.py/payload_ops.py Payload canonicalization/CAS-checked patches
      locks.py                  OS/thread file locks
      dream/                    Dream pipeline (cli, scheduler, runctl, runtime, collector, analyzer,
                                consolidator, reflector, orienter, encounters, transcripts, prompts,
                                llm, models, validator, commit_core, committer, rollback, gc, wiki,
                                quiescence, resources)
  scripts/
    install.ps1                 Windows install driver
    uninstall.ps1               Windows uninstall driver
    sync_core.py                Vendor, patch, audit, drift check
    run_conformance.py          Group gate runner and report writer
    patch_stack_mcp.py          Optional mem0-local MCP audit patch
    patch_copilot_gateway.py    Optional gateway extension patch
  tests/
    unit/, integration/, smoke/, fault/, perf/, eval/, fixtures/, acceptance/
  docs/                         Current documentation and design-and-specs archive
  conftest.py                   Adds adapter/ to sys.path for tests
  pytest.ini                    testpaths, addopts, markers
```

### Runtime data layout

`<data_dir>` defaults to `%USERPROFILE%\.mem0\vscode-copilot-plugin`; Claude Code and Codex use sibling `claude-code-plugin`/`codex-plugin` directories. `shared_dir` defaults to `<data_dir parent>/shared` (normally `%USERPROFILE%\.mem0\shared`).

```text
<data_dir>/
  config.json                 Effective adapter configuration (written/merged by installer)
  install-state.json          Installer metadata/params/resolved hook interpreter
  evidence.sqlite3            EvidenceStore (hook events, flushes, retrievals, operations, settings)
  provenance.db               Registry (machines, sessions, memories, dup_marks, tombstones, sync_log)
  archive-index.db            FTS5 archive index (`conv`)
  history.db                  Stack-owned history DB when stack_config synthesizes it
  flush-worker.log            Detached worker stdout/stderr (append-only)
  plugin-errors.log          Hook/config errors (append-only; not rotated; status.py checks logs/plugin-errors.log instead)
  bridge.lock                 Warm bridge PID lock (mtime heartbeat; stale after 60 s)
  bridge.spawn                Lazy bridge spawn rate-limit marker (30 s)
  logs/
    hooks.jsonl               Redacted bounded hook records
    bridge.log                Warm bridge lifecycle/errors
    mcp/                      Fallback MCP audit dir when mcp_log_dir is unavailable
  pending/
    <digest>.json             Queued handoff jobs (stable hash of cwd/session/reason)
    <digest>.running          Active worker heartbeat
  archive/<machine_id>/<session_id>/
    events.jsonl              Byte-identical appended live transcript
    messages.jsonl            Codex/message-only normalized archive
    meta.json                 Archive cursor/hash/origin/parser/provenance metadata
    checkpoints/cp-<n>.json   Host compaction checkpoints
  renders/<session_id>.md     Generated conversation_open render cache
  reports/                    run_conformance JSON reports (`<ts>-<group>.json`)
  migrate-backups/            Identity migration file backups/journal

<shared_dir>/
  memory-ledger.db            Shared Dream/memory lifecycle ledger
  locks/
    qdrant-write.lock         Qdrant write mutex (5 s default timeout)
    dream.lock                Non-blocking Dream single-instance lock
    alias-insert.lock         Alias barrier/insert serialization (10 s timeout)
  dream/
    dream-index.<safe_user>.json   Orientation index
    logs/dream.jsonl(.1..4)        Dream structured log (10 MB rotation)
    backups/memory-ledger-<run>.db Ledger backups
    cold-archive/YYYY-MM.jsonl.gz  GC cold archive
    task.xml                       Windows scheduler task XML
    wiki/<safe_user>/*.md          Published wiki pages when enabled
```

The MCP audit directory is independent: default `mcp_log_dir = C:\temp\logs\mem0` (Windows literal), containing daily `mcp-YYYY-MM-DD.jsonl` files; overrides are resolved by `mcp_audit`/`status`.

## 6. Major modules and responsibilities

| Module / area | Responsibility | How it interacts |
|---|---|---|
| `__init__.py`, `__main__.py`, `platforms.py`, `config.py` | Version, telemetry guard, CLI dispatch, path/environment helpers, config loading/validation, OS process helpers, hook Python resolution. | Every process imports `platforms`/`config`; `__main__` dispatches `backfill/eval/install/status/doctor/bridge/conversation-mcp/migrate/dream` to module `main()`. |
| `harnesses.py` | Single source of harness profiles (`vscode`, `copilot-cli`, `claude-code`, `codex`): source/host/parser/data-dir mapping and detection. | Supplies dispatcher host/source defaults, installer target decisions, transcript parser selection, reopen commands. |
| `dispatcher.py` | Short-lived hook process: argument parsing, telemetry disable, data-dir alignment, payload canonicalization, redacted hook logging, action routing, recall emission, archive sync on stop, autoschedule/handoff, Codex notify. | Calls `memory_core.EvidenceStore`, `handoff`, `hook_runner`, `archive_sync`, `autoschedule`, `trigger`, `local_swap`, `recall`, `orientation`, `payload`; never calls `Memory.add` inline. |
| `handoff.py`, `autoschedule.py`, vendored `hook_runner.py`/`flush_worker.py` | Atomic pending handoff creation, detached process launch, stale `.running`/orphaned flush recovery, delayed idle/periodic scheduling, worker retries and `wait_for_inflight`. | Dispatcher creates/queues; worker invokes rebound `memory_core.flush_session` → `local_swap.local_flush_session`; stale recovery runs at dispatcher `session-start` and before enqueue. |
| `capture.py`, `transcript.py`, `parsers/*`, `normalizer.py` | Locate live transcripts, parse incremental byte offsets, normalize records to Mem0 messages with bounds/elision, build metadata, batch `Memory.add`, link provenance, advance cursor, run reinforcement/dedupe/Dream trigger. | Worker invokes `capture_session`; reads `provenance` cursor/context; calls `archive_sync`, `llm_provider`, `local_swap.memory`, `reinforce`, `dedupe`, `ledger`. |
| `archive.py`, `archive_sync.py`, `archive_index.py`, `viewer.py` | Append raw transcript bytes/message-only archives/checkpoints, maintain FTS5 conversation index, render archived sessions to Markdown. | Called synchronously by dispatcher stop/session-end and MCP `memory_add`; read by `conversation_search` and `conversation_open`; cursor independent of extraction cursor. |
| `provenance.py`, `ledger.py`, `locks.py` | SQLite schemas/migrations/queries for sessions/memory linkage/tombstones/dup marks and shared memory/Dream state; OS+thread locks for Qdrant/Dream/alias coordination. | Capture/MCP/backfill write provenance; Dream/commit/reinforce/GC read/write ledger; locks wrap Qdrant writes, Dream runs, alias barriers. |
| `local_swap.py`, `recall.py`, `bridge.py`, `trigger.py`, `tags.py`, `dedupe.py`, `reinforce.py`, `orientation.py`, `entities.py`, `categories.py` | Rebind vendored core entry points to local stack; implement cold hybrid recall/ranking/formatting, warm bridge, trigger decisions, tags, dedupe post-pass, reinforcement, orientation rendering. | Dispatcher/MCP call `local_search_memories`/`local_flush_session`; `recall.Searcher` uses `fastembed` + `qdrant_rest`; bridge serves `recall.Searcher` over loopback; `dedupe`/`reinforce` patch Qdrant via `payload_ops`/locks and ledger. |
| `conversation_mcp.py`, `mcp_audit.py`, `federation.py`, `reopen.py`, `session_context.py` | stdio MCP JSON-RPC server and tool schemas/validation; audit summaries; sibling registry/index federation; reopen contract; MCP write session correlation. | Host launches MCP; tool handlers read/write archive/registry/Qdrant/ledger via `local_swap`/`llm_provider`; federated reads walk sibling `*-plugin` dirs; audit written per call. |
| `llm_provider.py`, `stack_config.py` | Provider/dialect selection, base URL normalization, key resolution, egress gate, redaction, `Memory`/provider construction, doctor; stack topology/config discovery. | Used by capture/MCP `memory_add`/Dream; `local_swap.memory`/`searcher` use `stack_config`; `doctor` probes actual provider. |
| `status.py` | Read-only JSON diagnostics (paths, hooks, pending, evidence, MCP logs, registry, ledger, Dream, auto-recall, masked LLM/config) and `quarantine_legacy`. | Opens SQLite read-only, never mutates runtime; used by `doctor --quarantine-legacy` and operators. |
| `install.py`, `scripts/install.ps1`, `scripts/uninstall.ps1` | Installer primitives/CLI, per-harness target resolution, managed file rendering/merging, MCP surface policy, instruction blocks, state, preflight, uninstall. | Calls platform/config helpers; writes host config; invokes `run_conformance.py` at installer end; `uninstall` reverses only managed entries. |
| `backfill.py`, `eval.py`, `migrate.py`, `qdrant_rest.py` | Historical session import; eval question runner/gates; approved Qdrant identity migration with backup/journal/rollback; REST client for retrieval/payload/snapshot operations. | Backfill reuses parsers/capture metadata/archive/registry; eval uses scratch scope/searcher; migrate uses `QdrantRest`, config backup, journal, and capture-idle probe. |
| `payload.py`, `payload_ops.py`, `session_context.py` | Canonicalize hook payload keys; CAS-checked Qdrant payload patches with revision tokens; session resolution for MCP writes. | Dispatcher canonicalizes incoming payloads; `payload_ops` used by Dream/reinforce/delete/update; `session_context` used by `memory_add`. |
| `dream/*` | Offline plan/apply pipeline: guards/locks/heartbeat, collector snapshot/union-find clustering with size/token caps and cache-before-selection, deterministic screen, LLM stages via fast/smart tiers, durable cluster memo reuse, fresh-only Stages 5/6, per-call output caps, tier/stage/prompt telemetry, validation/caps/Anti-Borges, journaled commit, rollback/recovery/restore/GC, orientation/wiki, scheduler document/OS integration. | `runctl` orchestrates `collector` + `runtime` + `validator` + `committer`/`commit_core`; reads provenance/ledger/evidence/Qdrant; writes ledger/journal/Qdrant/index/wiki/backups; scheduler invokes CLI. Shared versions are pipeline 3.2.0, prompt 2, and cluster cache key 3. |
| `scripts/sync_core.py` | Copy upstream core, write harness ID, neutralize cloud URL literals, append local-swap/telemetry patches, write manifest, static audit and drift check. | Never writes upstream; `adapter/core` consumes patched files at runtime; installer/conformance run `--check`. |

### Component interaction diagram

```mermaid
flowchart LR
  Host[Agent host] -->|hook JSON stdin| D[dispatcher.py]
  Host -->|MCP stdio| M[conversation_mcp.py]
  Host -->|MCP stdio| Legacy[core/mcp_server.py]
  D -->|events/retrievals| E[(evidence.sqlite3)]
  D -->|archive sync| A[archive_sync.py]
  A --> AR[(archive + archive-index.db)]
  D -->|handoff file| H[handoff.py]
  H --> W[flush_worker.py]
  W --> C[capture.py]
  C --> TX[transcript/parsers/normalizer]
  C --> AR
  C --> P[(provenance.db)]
  C --> L[llm_provider / Memory.add]
  L --> S[Mem0 stack]
  S --> Q[(Qdrant)]
  D -->|user-prompt recall| R[local_swap/recall]
  R -->|cold| Q
  R -->|warm| B[bridge.py]
  B --> Q
  M --> AR
  M --> P
  M --> L
  M --> LD[(shared/memory-ledger.db)]
  DR[dream/runctl.py] --> LD
  DR --> Q
  DR --> P
  DR --> DLOG[(dream logs/backups)]
  SCH[scheduler] --> DR
  INST[install.py / install.ps1] --> Host
  INST --> D
  INST --> M
```

## 7. Database systems and storage locations

Full DDL, columns, indexes, statuses, Qdrant payload fields, and audit schema are in [DATABASE_SCHEMA.md](DATABASE_SCHEMA.md). Operational summary:

| Store | Location / owner | Key contents and access behavior |
|---|---|---|
| Evidence SQLite | `<data_dir>/evidence.sqlite3`, `memory_core.EvidenceStore` | WAL, 10 s busy timeout. Tables: `events`, `session_scopes`, `flushes`, `retrievals`, `operations`, `sidekick_runs`, `settings`. Written by dispatcher/worker/MCP recall tracking; read by dispatcher, Dream, status. Corrupt DB is quarantined to `.corrupt-<epoch>` and recreated. |
| Provenance SQLite | `<data_dir>/provenance.db`, `provenance.Registry` | WAL, `foreign_keys=ON`, 30 s busy timeout. Tables: `machines`, `sessions`, `memories`, `dup_marks`, `tombstones`, `sync_log`. Additive migrations add session/transcript/title/tag/capture columns. Read/written by capture, archive sync, MCP writes, reopen/federation, status, Dream collector. |
| Archive FTS5 | `<data_dir>/archive-index.db`, `archive_index.ArchiveIndex` | WAL, 30 s busy timeout. Virtual table `conv` indexed over user/assistant text with unindexed provenance columns; BM25 search; rebuilt/upserted per archived session. Skipped for archives over 33,554,432 bytes by default. |
| Dream/memory ledger | `<shared_dir>/memory-ledger.db`, `ledger.Ledger` | WAL, schema version 2. Tables: `schema_meta`, `memory_state`, `memory_encounters`, `memory_edges`, `dream_counters`, `dream_runs`, `dream_checkpoints`, `dream_cluster_cache`, `dream_cluster_memos`, `dream_artifacts`, `dream_lineage`, `dream_proposals`, `dream_journal`, `dream_open_questions`, `dream_topic_pages`. User-scoped; journal is the rollback/recovery source of truth. |
| Qdrant collection | Local Qdrant via stack/`stack_topology` (default `127.0.0.1:6333`, collection `mem0`) | Points carry memory text (`data`/memory), vector, `user_id`, `project_id`, `dirs`, provenance metadata, tags/categories, lifecycle fields (`archived`, `dream_state`, `decay_factor`, `epistemic_status`), revision/CAS token. Adapter reads/writes via stack `Memory` for capture/MCP and `qdrant_rest` for recall/migration/Dream. |
| Transcript archive/files | `<data_dir>/archive/<machine>/<session>/` | `events.jsonl` (byte-identical live transcript copy), `messages.jsonl` (message-only), `meta.json` (archive cursor/hash/parser/provenance), optional `checkpoints/cp-*.json`, optional `.gz` only if `ArchiveStore.finalize()` is invoked. Archive path is the source of truth for reopen/search. |
| Handoffs | `<data_dir>/pending/*.json`/`*.running` | Atomic JSON jobs keyed by `sha256(cwd\0session_id\0reason)[:24]`; worker heartbeat in `.running`; stale handoffs older than 7 days are discarded on recovery; orphaned `prepared` flushes reaped after `MEM0_CODE_STALE_FLUSH_SECONDS`. |
| Logs/audit | See [Log and audit locations](#log-and-audit-locations) | Hook audit, worker/error/bridge logs, MCP daily audit, Dream log/backups, conformance reports. |
| Renders | `<data_dir>/renders/<session_id>.md` | Generated by `viewer.render_archive` for `conversation_open`; safe to delete/regenerate. |
| Stack history | Stack-owned `history_db_path` (synthesized as `<data_dir>/history.db` when `stack_config` builds config) | Owned by Mem0; not managed by adapter schema/migrations. |

Storage rules:

- Do not edit SQLite databases manually; use documented commands or read-only queries for diagnosis. Always back up before upgrades, migrations, or Dream operations that mutate memory.
- The extraction cursor (`provenance.sessions.cursor`) and archive cursor (`archive/meta.json`) are deliberately separate; reprocessing is safe and incremental.
- WAL means `*.db-wal`/`*.db-shm` can exist during writes; use SQLite backup/`VACUUM INTO` or stop writers before file-copy backups.

## 8. Internal service dependencies

```mermaid
flowchart TD
  subgraph UserProc[User/host processes]
    H[Host hooks]
    MCP[MCP host]
    CLI[Operator CLI]
  end
  subgraph Adapter[Adapter processes]
    D[Dispatcher]
    W[Worker/capture]
    B[Bridge]
    CM[conversation_mcp]
    DR[Dream run]
    INS[Installer/conformance]
  end
  subgraph Local[Local services and stores]
    E[(evidence/provenance/FTS/ledger)]
    Q[(Qdrant :6333)]
    EMB[fastembed model]
    LLM[LLM endpoint]
    STACK[Mem0 stack Memory/config]
    UP[Upstream mem0-oss clone]
    HOST[Host config files]
  end
  H --> D
  MCP --> CM
  D --> E
  D --> W
  W --> STACK
  W --> Q
  W --> E
  W --> LLM
  CM --> E
  CM --> Q
  CM --> LLM
  CM --> STACK
  B --> Q
  B --> EMB
  D --> B
  DR --> E
  DR --> Q
  DR --> LLM
  CLI --> DR
  INS --> HOST
  INS --> STACK
  INS --> Q
  INS --> LLM
  INS --> UP
```

| Dependency | Used by | Protocol / default | Failure behavior |
|---|---|---|---|
| Qdrant REST | recall, bridge, capture (`Memory`), MCP memory tools, Dream, migrate | HTTP JSON REST `http://127.0.0.1:6333`, collection `mem0`; `qdrant_rest.QdrantRest` and stack `Memory`. | Recall returns empty/degraded; MCP memory operations return retryable errors where applicable; capture handoff requeued; Dream run fails/partials; bridge search returns empty/error; archive/index still works. |
| Mem0 stack `Memory`/factory | capture extraction, `memory_add`/search/update/delete via `llm_provider.memory`, Dream inserts/embeddings | Imported from stack venv injected into `sys.path`; provider/base config from `stack_config`/`llm_provider`. | Missing factory/config yields provider error (`llm-provider-missing` or stack error); doctor reports; capture fails retryably. |
| LLM endpoint (extraction/Dream) | `llm_provider` and `dream/llm.py` | `llm.base_url` (local default or approved remote), provider dialect selected from model/URL; `doctor --llm`. | Capture runs fail/retry; `memory_add` non-verbatim returns `retryable:true` (verbatim still needs stack embeddings but avoids LLM extraction); Dream defers/fails; archive/search unaffected. |
| `fastembed`/local model | cold `recall.Searcher`, warm bridge | Local dense + BM25 encoding; model from `stack_topology.embed_model`/stack config; no cloud. | Cold recall/bridge returns empty on model/transport error; `status`/logs record exceptions. |
| Local filesystem/SQLite | all processes | `<data_dir>` and `<shared_dir>`; WAL SQLite; OS file locks. | Missing/unwritable data dir produces contained hook errors; corrupt evidence is quarantined; corrupt provenance requires restore. |
| Host configuration | hooks/MCP/host CLI | `%USERPROFILE%\.copilot\hooks\mem0-adapter.json`, `%APPDATA%\Code\User\mcp.json` / `.copilot\mcp-config.json`, Claude `.claude/settings.json`/`.claude.json`, Codex `.codex/config.toml`/`hooks.json`. | Host does not fire hooks/launch MCP; `status --paths`/`install detect`/`resolve-mcp` diagnose targets; restart/reinstall fixes. |
| Windows Task Scheduler / systemd / launchd | optional bridge task and Dream schedule | `schtasks` task `mem0-adapter-bridge`; Dream `\Mem0CompanionDream` or generated units/plist. | Missing task means no bridge at logon/Dream schedule; manual run still works; `dream schedule status`; task logs/status. |
| Upstream mem0-oss clone | installer vendor-drift check and `sync_core.py` | Read-only git clone at `C:\git\github\mem0-oss`; `sync_core` never writes upstream. | Installer fails vendor check; runtime continues with existing patched `adapter/core`. |
| Network/cloud | optional remote LLM only in default config | Non-loopback `base_url` values and Bedrock require `llm.allow_cloud_egress=true`; direct provider with empty `base_url` and inherited stack/Qdrant endpoints are not gated (see [SECURITY.md](SECURITY.md)). | Validated non-loopback endpoints error; no telemetry/cloud fallback; a misconfigured direct provider can still reach the vendor default. |

Startup order:

1. Start/verify Qdrant (`http://127.0.0.1:6333/healthz`) and the stack services/embedding model.
2. Verify the stack factory imports and stack config/topology resolves (`probe-stack`, `status --paths`).
3. Configure/write adapter config (`config.json`) and host hooks/MCP entries.
4. Start/restart the host (or reload window) so hooks and `conversation_mcp` are launched.
5. Optionally start/warm the bridge (`warm_bridge=true`, logon task, or lazy start on recall).
6. Start/verify extraction LLM (`doctor --llm`) and optionally register Dream schedule (`dream.enabled=true` first).

## 9. Startup, shutdown, and restart procedures

### Processes and startup commands

| Process | How it starts | Foreground/manual command |
|---|---|---|
| Hook dispatcher | Host executes command from hooks JSON per event (short-lived). | `'{"session_id":"probe"}' | & $Py $Dispatcher session-start --harness vscode` |
| Flush worker | Dispatcher/worker spawns detached `flush_worker.py` for a pending handoff. | Do not start manually; inspect `pending/` and let the next hook/recovery launch it. |
| Warm bridge | Lazy spawn by `local_swap` when `warm_bridge=true`; `-RegisterTask` logon task; or manual CLI. | `& $Py -m mem0_adapter bridge` (blocking, binds `127.0.0.1:<bridge_port>`). |
| Conversation MCP | Host launches `conversation_mcp.py` over stdio from MCP config; not a standalone service. | Direct stdio probe: send JSON-RPC `initialize` to `& $Py $McpEntry --data-dir $DataDir`. |
| Legacy `mem0` MCP | Host MCP config if retained (`mem0-local`); single-surface policy can remove/allowlist it. | Host-managed; no adapter daemon. |
| Dream run | CLI `dream plan|run`, OS scheduler, or detached idle trigger from capture. | `& $Py -m mem0_adapter dream run --trigger cli --data-dir $DataDir --json` |
| Installer | Operator runs `install.ps1` or Python install subcommands. | See [section 2](#2-manual-installation-step-by-step). |

### Shutdown and restart

- **Host / MCP server**: close/restart the editor or CLI session. MCP stdio child processes exit with the host; no backend service to stop. Reload VS Code window (or restart CLI) after changing hooks/MCP/config.
- **Warm bridge**:
  - graceful stop: send Ctrl+C to foreground `python -m mem0_adapter bridge`, or stop the scheduled task with `schtasks /End /TN "mem0-adapter-bridge"` (delete with `/Delete`);
  - if needed, stop the PID recorded in `<data_dir>/bridge.lock`:
    ```powershell
    $lock = Join-Path $DataDir "bridge.lock"
    if (Test-Path $lock) {
      $bridgePid = [int](Get-Content $lock)
      Stop-Process -Id $bridgePid
    }
    ```
  - lock is OS-held and removed on normal exit; stale lock is reclaimed after 60 s/dead PID. Do not delete the lock while a bridge is serving.
- **Dream run**: let a run finish when possible. A process crash leaves `RUNNING`/`COMMITTING` state; the next run's `reconcile_runs()` recovers stale `COMMITTING` runs after 300 s heartbeat and marks stale `RUNNING` runs failed. `dream.lock` is an OS file lock; it releases when the process exits. Do not manually delete `dream_journal`/ledger backups.
- **Flush workers/handoffs**: do not delete `.json`/`.running` jobs while a worker is healthy. Let the worker finish; stale `.running` older than 300 s is recovered at session-start; pending jobs older than 7 days are discarded by recovery.
- **Scheduled tasks**: `dream schedule uninstall --json` removes Dream scheduler artifacts; `uninstall.ps1` deletes `mem0-adapter-bridge` if present but does not remove Dream scheduler entries (run the Dream command explicitly).
- **Config/code changes**: hooks are short-lived and reload config each invocation; long-lived bridge and MCP processes must be restarted (and host reloaded) to pick up new config/code. Dream and worker loads config per run/job. Any change to `adapter/core` or Python files requires restarting bridge/MCP and reloading the host for hooks.

### Restart checklist

1. Confirm no Dream run is `COMMITTING`; check `dream status --json`.
2. If changing data or restoring a backup, stop bridge/MCP/host and wait for pending workers/`pending/` to settle.
3. Restart Qdrant/stack if needed, then validate `http://127.0.0.1:6333/healthz`.
4. Reload host; validate hooks via `status --paths --json` and a small prompt; validate MCP via host tool list or `initialize` handshake.
5. Run `status --json` and `doctor --llm --json`; check bridge `/health` if enabled.

## 10. Complete information flow through the system

### 10.1 Hook ingress → evidence → archive → extraction

```mermaid
sequenceDiagram
  participant Host as Host
  participant D as dispatcher.py
  participant E as EvidenceStore
  participant H as handoff.py
  participant W as flush_worker.py
  participant C as capture.py
  participant T as transcript/parsers
  participant A as archive/archive_sync
  participant P as provenance.db
  participant M as Mem0/Qdrant
  participant L as LLM provider
  participant LD as shared ledger
  Host->>D: hook JSON on stdin
  D->>D: canonicalize payload; redacted bounded log
  D->>E: record session/prompt/tool/stop evidence
  D->>A: sync_archive_and_index on stop/session-end
  D->>H: autoschedule periodic/idle or flush/session-end enqueue
  H->>W: detached flush_worker.py on pending/<digest>.json
  W->>E: checkpoint_session / prepare_flush
  W->>C: local_swap.local_flush_session -> capture_session
  C->>P: read cursor/session context
  C->>T: resolve transcript; parse new bytes
  C->>A: append archive + FTS upsert
  C->>C: normalize, strip injected spans, redact
  C->>M: Memory.add(batch, user_id, run_id, metadata)
  M->>L: extraction prompt (redacted)
  M-->>C: returned ADD/UPDATE memory ids
  C->>P: link provenance; advance extraction cursor
  C->>LD: reinforce/dedupe/Dream counter
```

Source trace:

- `adapter/mem0_adapter/dispatcher.py::main` → `_parse_args` → env/data-dir alignment (`_align_core_data_dir`) → `load_config_safe()` → `read_payload()` → `run(action, payload, cfg, store)`.
- `dispatcher.run` → `payload.canonicalize` → `log_payload` → `memory_core.EvidenceStore` → action branch:
  - `session-start` → `handoff.reconcile` → `hook_runner.recover_pending_handoffs` → `record_session_start` (post-compact flag when `source=compact`).
  - `user-prompt` → `_handle_user_prompt` (see recall trace below).
  - `post-tool-use`/`subagent-*` → `memory_core.record_tool`/`record_subagent_start`/`stop`.
  - `stop` → `hook_runner.default_record_stop` → `build_capture_context` → `_sync_archive_guarded` → `autoschedule.schedule_after_stop`.
  - `flush`/`session-end` → record stop/archive for session-end → `handoff.reconcile` → `handoff.enqueue` if unflushed events; session-end sets `wait_for_inflight`.
  - `notify` → Codex message-only branch records user/assistant evidence and enqueues with `parser=codex-jsonl` and `provenance_quality=message-only`.
- `handoff.enqueue` writes `<data_dir>/pending/<sha256(cwd\0session_id\0reason)[:24]>.json` with `O_CREAT|O_EXCL` and launches `hook_runner._launch_handoff`.
- `flush_worker.main` reads the handoff (optional `delay_seconds`), copies `capture_context` into `hook_input["_capture_context"]`, waits for inflight flush when `wait_for_inflight`, calls `memory_core.checkpoint_session` → rebound `local_swap.local_flush_session` → `capture.capture_session`.
- `capture.capture_session` → `transcript.resolve`/existing registry path → parser (`copilot-events`, `claude-code-jsonl`, `codex-jsonl`, or `local-chatsessions` for backfill only) → `archive_sync.sync_archive_and_index` → `normalizer.to_messages`/`chunk_messages` → `llm_provider.redact_before_egress` → `llm_provider.memory(cfg).add(batches, user_id=cfg.user_id, run_id=session_id, metadata=md, prompt=INSTRUCTIONS)` → `registry.link_memory` → `registry.advance_cursor` → `reinforce.run_pass`/`observe_recalls` → `dedupe.run_post_pass` → `_dream_after_capture`.
- Constants/bounds: `normalizer.MAX_COMMAND_CHARS=2000`, `MAX_RESULT_CHARS=2500`, `MAX_EPISODE_CHARS=12000`, `MAX_EXTRACTION_INPUT_TOKENS=24000`; archive index cap 33,554,432 bytes; handoff `MAX_FLUSH_ATTEMPTS=5`.

### 10.2 Recall path (`user-prompt` and MCP search)

```mermaid
flowchart LR
  P[user-prompt] --> R[record_user_prompt]
  R --> O[orientation block if enabled]
  O --> Q{trigger.should_search?}
  Q -->|first prompt / trigger / hashtag| LS[local_search_memories]
  Q -->|not first and no trigger| AUTO{mid-session enabled,\nshould_auto_recall, budget?}
  AUTO -->|yes| BR[bridge_only search]
  AUTO -->|no| N[no injection]
  LS --> RT[bridge or cold retrieval]
  BR --> RT
  RT --> RK[rank + dedupe_same_session + exclusions]
  RK --> F[format_recall + reopen footer]
  F --> OUT[emit host dialect]
```

Source trace:

1. `dispatcher._handle_user_prompt` records prompt via `memory_core.record_user_prompt`, optionally prepends `orientation` (first prompt or post-compaction flag with `reinject_orientation_after_compact`).
2. `trigger.should_search` → first prompt requires `len(prompt) >= min_query_chars` (20); later prompts need `on_demand_recall.enabled` and a configured phrase regex or inline hashtag.
3. Otherwise `trigger.should_auto_recall` + per-session budget `mem0.auto_recall:<session_id>` → `_auto_search` calls `local_swap.local_search_memories(..., retrieval="bridge_only", top_k=3, bridge_timeout=0.12, min_semantic=0.78)`.
4. `local_swap._retrieve_hits` chooses cold path (`warm_bridge=false`) or warm bridge first with optional cold fallback (`warm_bridge=true`, `bridge_fallback=true`), bounded by `bridge_search_timeout_ms`; cold uses `recall.Searcher` (fastembed dense + BM25, Qdrant REST), warm uses `POST /search` to `bridge.py`.
5. `recall.rank` combines hybrid/recency/project/tag/recurrence signals with decay and epistemic weights; `dedupe_same_session` caps per source session; registry `dup_marks` and archived points are excluded; `reopen.status_for` attaches provenance/reopen metadata; `format_recall` builds bounded context; `dispatcher.recall_output`/`_emit` emits Copilot `additionalContext` or local `hookSpecificOutput` JSON.
6. MCP `memory_search` follows the same `local_swap.local_search_memories` path and records pulls through `_record_pull` (except manual sessions).

### 10.3 MCP memory and conversation flows

- **Protocol**: `conversation_mcp.py::main` creates `ConversationContext(cfg)` and loops over stdin JSON-RPC; `handle_request(message, ctx)` validates method/tool and calls `call_*`. `initialize`/`ping`/`tools/list`/`tools/call`; protocol `2024-11-05`; server `mem0-companion` version `0.1.0`.
- **Tools**: `conversation_search`, `conversation_open`, `conversation_list`, `memory_search`, `memory_add`, `memory_list`, `memory_update`, `memory_delete`, `memory_sources`, and optional `wiki_list`/`wiki_read` when `dream.wiki_enabled=true`. Unknown properties are rejected; no tool accepts `user_id`.
- **`memory_add` trace**: `call_memory_add` → `session_context.resolve_active_session` (env `MEM0_SESSION_ID`/`MEM0_CODE_SESSION_ID` → request `_meta` session keys → recent evidence cwd/recency → `manual-YYYYMMDD`) → `ensure_session` → non-manual `archive_sync.sync_archive_and_index` → build metadata (`memory_source=memory_add`, provenance quality) → `tags.merge_tags` → verbatim (`infer=False`, secret redaction only) or non-verbatim (`redact_before_egress`, `infer=True`, `MEMORY_ADD_INSTRUCTIONS`) → `llm_provider.memory(cfg).add` under alias-insert barrier → `registry.link_memory` → response with session/match/reopen/tags.
- **`memory_delete` trace**: under `qdrant_write_lock` checks existing tombstone; deletes via `Memory.delete` if not already tombstoned; writes tombstone only after successful delete; cascades `ledger.artifacts_citing` artifact patches (`archived=true`, `dream_state=source_deleted`), updates artifact state, rewrites orientation index if present; returns `cascade-incomplete` retryable error on partial failure.
- **Conversation tools**: `conversation_search` queries FTS5 `conv` (quoted OR terms, BM25) with optional `machine`/`project`/date/limit; `conversation_open` renders via `viewer.render_archive` to `<data_dir>/renders/<session>.md` and attaches `reopen.status_for` fields/UI steps/resume command; `conversation_list` reads federated registry rows newest `session_start` first.
- **Federation**: `ConversationContext` opens `FederatedRegistry`/`FederatedArchiveIndex`; reads walk primary then sibling `*-plugin` dirs containing `provenance.db`/`archive-index.db`; writes go to primary only.

### 10.4 Dream flow

- Entry: `dream.cli.main` (`plan|run|status|inspect|rollback|restore|gc|schedule|audit-instructions`) → `runctl.run(cfg, trigger, force, orient_only, no_llm, stages, ...)`.
- Guards/lifecycle: disabled skip (`dream.enabled=false` unless `--force`), non-blocking `dream.lock`, process limits (`resources.apply_process_limits`), RAM check (`min_free_ram_mb`), quiescence check across sibling data dirs (`pending/*.running` and recent evidence), `committer.reconcile_runs`, insert `RUNNING`, heartbeat thread every 15 s.
- Collection: `collector.collect` reads ledger/provenance/evidence/Qdrant points and vectors (read-only), classifies atomic/dream/unmanaged, builds verification/recall/refresh queues and union-find clusters (`tight_cosine_threshold`, `theme_cosine_threshold`, `max_cluster_size`, `max_cluster_prompt_tokens`). Cache checks precede `max_clusters_per_run` selection; `CLEAN` and `PROCESSED` matches are skipped. Deferred clusters do not pin the watermark or remove verification candidates.
- Execution: `runtime.execute` runs deterministic screen/recall prefilter (`2A`), transcript/recall verification (`2B`, fast), smart re-ask (`2C`), triage/consolidation (`3`), reflection (`4`), synthesis/refresh (`5`), verified procedures (`6`), categories (`7A`, fast), orientation (`7B`), decay (`8`), wiki (`7C`). Cached Stage 4 memos avoid reflection calls and do not trigger fresh-only Stages 5/6. `validator.validate_batch` applies schema/ownership/citation/grounding/immunity/merge/monotonicity/redaction/CAS/circuit-breaker/Anti-Borges rules plus blast-radius caps.
- Commit: `committer.commit_operations` -> `commit_core.commit` (no ops -> `SKIPPED`; coalesce conflicts; Qdrant snapshot/ledger backup; `COMMITTING` + `PREPARED` journal; micro-batches <=10 under write lock with CAS checks; apply Qdrant/ledger/index ops; readback verification; `COMPLETED`/`PARTIAL`; complete-cluster cache rows may be persisted on partial LLM applies). Applied patches record `last_dreamed_hash` and `last_dream_run_id`; `COMPLETED` apply runs with LLM enabled persist fresh Stage 4 memos to `dream_cluster_memos`.
- Recovery: `committer.reconcile_runs` replays stale `COMMITTING` runs after heartbeat >300 s and marks `ROLLED_BACK_AFTER_CRASH`; `rollback_run` refuses later completed writes unless `--cascade`, restores before-images only when current equals after-image, removes rolled-back cluster cache and memo rows; `restore_point` reactivates a memory; `gc` requires `allow_hard_delete=true`, writes cold archive, purges ledger/Qdrant.
- Scheduler: `dream/scheduler.py` writes Windows Task XML (`\Mem0CompanionDream`, `task.xml`), Linux systemd units or crontab marker, macOS LaunchAgent plist, all invoking `python -m mem0_adapter dream run --trigger scheduled --data-dir ...`.

### 10.5 Backfill and migration flows

- **Backfill**: `backfill.run_backfill(cfg, source, path, limit, dry_run, resume, machine)` discovers Copilot sessions, workspace `chatSessions`, bundles, Claude, or Codex transcripts; skips processed `(machine_id, session_id)` when resuming; parses each session, writes archive/index, normalizes, calls `Memory.add` with `origin=backfill`, records provenance, checkpoints state per session; failures isolated per session. Non-dry-run CLI requires `--yes`.
- **Migration**: `migrate.py` is opt-in only. `--inventory-out` scrolls Qdrant points; `--approve` loads IDs; `--rehearse` copies collection, applies payload changes/rollback on copy and drops it; `--apply --yes` backs up `config.json`/`provenance.db`/`archive-index.db`, takes Qdrant snapshot, sets payloads, verifies point count/target identity, updates `config.user_id` last, writes journal under `backup_dir`; `--verify` checks target IDs; `--rollback` restores journaled fields; non-loopback Qdrant is refused; capture must be idle unless `--force`.

## 11. Logging and diagnostic procedures

### Log and audit locations

| Location | Contents | Rotation/limits |
|---|---|---|
| `<data_dir>/logs/hooks.jsonl` | One JSON record per dispatcher action; redacted serialized payload bounded by `hook_log_max_chars` (default 2000), includes action/size/console diagnostics (`console_hwnd`, `ppid`). | Bounded per record; append-only. |
| `<data_dir>/plugin-errors.log` | Dispatcher/entry-point error type and message (`TypeError: ...`). Actual writers use the data-dir root; `status.py` checks `<data_dir>/logs/plugin-errors.log`, so its file entry may report missing. | Append-only, not rotated and not dispatcher-redacted; inspect/monitor and treat as sensitive. |
| `<data_dir>/flush-worker.log` | Worker stdout/stderr JSON outcome lines and errors. | Append-only, not rotated; inspect/rotate manually. |
| `<data_dir>/logs/bridge.log` | Bridge serving/idle/error events. | Append-only; inspect/rotate manually. |
| `%TEMP%/mem0-bridge-<user>-<port>.log` | Fallback when bridge cannot write `<data_dir>/logs/bridge.log`. | Environment-specific temp path. |
| MCP audit dir (`mcp_log_dir`, default `C:\temp\logs\mem0`) | Daily `mcp-YYYY-MM-DD.jsonl`: `ts`, `epoch_ms`, `kind`, `server`, `tool`, `conn`, `pid`, `cwd`, `status`, `rpc_id`, `duration_ms`, `client`, allowlisted/redacted `args`, summary `result`, `error`, truncation/size metadata. `initialize` once per process; `ping`/`tools/list` not logged. | Per-file lock/size guard; no raw query payloads; retention only for owned dated files; audit failures swallowed. |
| `<shared_dir>/dream/logs/dream.jsonl` (+`.1..4`) | Dream structured logs with redacted bounded values. | 10 MB rotation, 4 backups. |
| `<data_dir>/reports/` | `run_conformance.py` JSON reports `<UTC timestamp>-<group>.json`. | Append-only; prune manually. |
| `<data_dir>/pending/` | Handoff `.json`/`.running` jobs (contains hook_input/capture_context; restrict access). | Consumed/retried/expired (7-day pending recovery). |
| SQLite `sync_log`/`dream_runs`/`dream_journal` | Structured operational history/status; read via read-only SQL or `dream inspect`. | Grows with usage; backup/retention policy operator-owned. |

### Diagnostic commands

```powershell
$env:PYTHONPATH = "C:\path\to\mem0-companion\adapter"
$py = "C:\path\to\mem0-stack\.venv\Scripts\python.exe"
$data = "$env:USERPROFILE\.mem0\vscode-copilot-plugin"

& $py -m mem0_adapter status --json
& $py -m mem0_adapter status --paths --json
& $py -m mem0_adapter doctor --llm --json
& $py -m mem0_adapter dream status --json
& $py -m mem0_adapter status --json | ConvertFrom-Json | Format-List

# Explicit log paths
Get-Content "$data\logs\hooks.jsonl" -Tail 20 -ErrorAction SilentlyContinue
Get-Content "$data\plugin-errors.log" -Tail 50 -ErrorAction SilentlyContinue
Get-Content "$data\flush-worker.log" -Tail 50 -ErrorAction SilentlyContinue
Get-Content "$data\logs\bridge.log" -Tail 50 -ErrorAction SilentlyContinue
Get-ChildItem "$env:USERPROFILE\.mem0\shared\dream\logs" -ErrorAction SilentlyContinue
```

How to read the diagnostic surfaces:

- **`status`**: always JSON, exit 0 even on internal failure; inspect `warnings`, `hooks`, `pending_handoffs`, `legacy_data_dirs`, `evidence`, `mcp_log`, `registry`, `ledger`, `dream`, `auto_recall`, masked `llm`/`config`, and `files` (`--paths` gives paths/sizes/mtimes including resolved `hooks_file`). Auto-recall state is derived from `recall_mid_session.enabled` and `warm_bridge`; first-prompt/on-demand recall can still work with cold recall.
- **`doctor --llm`**: returns non-zero unless `report["result"] == "ok"`; inspect provider/dialect/model/host/auth scheme and key-presence label/egress/latency/usage/checks/remediation. Never echoes keys. `doctor --quarantine-legacy --dry-run` reports legacy split-dir handoffs; without `--dry-run` moves them to `pending-quarantine` without merging SQLite.
- **Log tracing**:
  ```powershell
  Select-String -Path "$data\logs\hooks.jsonl" -Pattern 'user-prompt|stop|flush|session-end' | Select-Object -Last 20
  Get-Content "$data\plugin-errors.log" -Tail 50
  Select-String -Path "$data\logs\bridge.log" -Pattern 'serving|idle|error' | Select-Object -Last 20
  ```
- **Read-only SQLite checks**:
  ```powershell
  $db = "$data\provenance.db"
  & $py -c "import sqlite3,sys; con=sqlite3.connect(f'file:{sys.argv[1]}?mode=ro', uri=True); print(con.execute('select count(*) from sessions').fetchone(), con.execute('select status,count(*) from memories group by status').fetchall()); print(con.execute('select reason,count(*) from tombstones group by reason').fetchall())" $db
  ```
  Use `?mode=ro` always; do not write SQLite directly.
- **Host wiring checks**:
  ```powershell
  & $py -m mem0_adapter.install resolve-mcp --harness vscode --home $env:USERPROFILE --appdata $env:APPDATA
  & $py -m mem0_adapter.install harness-targets --harness vscode --home $env:USERPROFILE --appdata $env:APPDATA
  ```
  Confirm hook commands point at the current repo and stack Python (`status --paths --json` shows resolved hook interpreter). `-HookPython pythonw` can drop hook stdout (recall injection) while capture/evidence still run; `plugin-errors.log` records `no-stdout` once.
- **Legacy/error logs**: `plugin-errors.log`, worker, and bridge logs are append-only and not automatically rotated; redact/archive them before sharing and prune according to policy.
- **MCP audit** is intentionally summary-only (no raw query text); for search/capture detail use `status`, evidence/provenance tables, and Dream inspect—not the audit file.

### Health checks summary

| Check | Healthy signal | Degraded action |
|---|---|---|
| `status --json` | no unexpected warnings; registry/ledger counts present; config masked | Fix config warnings, permissions, data-dir overrides. |
| `doctor --llm --json` | `result: "ok"` | Check provider endpoint/key/egress/model; install missing provider SDK; inspect remediation. |
| Qdrant | `Invoke-WebRequest http://127.0.0.1:6333/healthz` succeeds | Start Qdrant; verify `stack_topology`/stack config; memory writes/recall fail/degrade until healthy. |
| Bridge | `Invoke-WebRequest http://127.0.0.1:8791/health` returns `ok:true` (when enabled) | Check lock/port/log; recall falls back to cold if `bridge_fallback=true`. |
| Archive/index | `conversation_search` returns known session; archive files exist | Check size cap, parser, archive sync errors; re-run stop/session-end or capture. |
| Dream | `dream status --json`; no stale `COMMITTING` >300 s | Inspect run/proposals/journal and logs; use rollback/recovery commands. |

## 12. Database backup and restoration

### What to back up

| Item | Path | Why / notes |
|---|---|---|
| Adapter configuration/state | `<data_dir>/config.json`, `install-state.json` | Paths, LLM/provider settings, hook policy, installed state. |
| Evidence DB | `<data_dir>/evidence.sqlite3` (+ WAL/SHM) | Flush state, retrievals, evidence for Dream/recall correlation. |
| Provenance registry | `<data_dir>/provenance.db` | Session/memory links, titles, tags, tombstone/dup marks. |
| Archive FTS index | `<data_dir>/archive-index.db` | Rebuildable accelerator; include for fast restore. |
| Transcript archive | `<data_dir>/archive/` | Source of truth for conversation reopen/search/history. |
| Shared ledger | `<shared_dir>/memory-ledger.db` (+ WAL/SHM) | Dream/encounter/artifact lineage state. |
| Dream artifacts/backups | `<shared_dir>/dream/` | Orientation index, logs, ledger backups, cold archive, scheduler files, wiki. |
| MCP audit/logs (optional) | `mcp_log_dir`, `<data_dir>/logs/`, `flush-worker.log`, `reports/` | Investigation/audit; contains operational metadata (treat as sensitive). |
| Qdrant collection | Qdrant collection `mem0` (stack topology) | Vectors/payloads/Dream artifacts; use stack/Qdrant snapshot mechanism before upgrades/migrations/Dream apply. |

### Safe backup procedure

1. Stop host hooks/MCP, bridge task, Dream runs, and wait for pending `/pending` workers to finish. Confirm no `.running` jobs and no `COMMITTING` Dream run.
2. Create a destination folder with restrictive permissions.
3. For each SQLite DB, use SQLite's online backup API rather than copying live files (captures WAL state):
   ```powershell
   $backup = "C:\backup\mem0-$(Get-Date -Format yyyyMMdd-HHmmss)"
   New-Item -ItemType Directory -Path $backup | Out-Null
   $py = "C:\path\to\mem0-stack\.venv\Scripts\python.exe"
   $data = "$env:USERPROFILE\.mem0\vscode-copilot-plugin"
   $shared = "$env:USERPROFILE\.mem0\shared"
   foreach ($item in @(
     @{ src = "$data\evidence.sqlite3"; dst = "$backup\evidence.sqlite3" },
     @{ src = "$data\provenance.db"; dst = "$backup\provenance.db" },
     @{ src = "$data\archive-index.db"; dst = "$backup\archive-index.db" },
     @{ src = "$shared\memory-ledger.db"; dst = "$backup\memory-ledger.db" }
   )) {
     if (Test-Path $item.src) {
       & $py -c "import sqlite3,sys; s=sqlite3.connect(sys.argv[1]); d=sqlite3.connect(sys.argv[2]); s.backup(d); d.close(); s.close()" $item.src $item.dst
     }
   }
   Copy-Item "$data\config.json","$data\install-state.json" $backup -ErrorAction SilentlyContinue
   Copy-Item "$data\archive" (Join-Path $backup "archive") -Recurse -ErrorAction SilentlyContinue
   Copy-Item "$shared\dream" (Join-Path $backup "dream") -Recurse -ErrorAction SilentlyContinue
   ```
   For Qdrant, take a snapshot through your stack/Qdrant snapshot tooling (Dream/migration internally call the Qdrant snapshot API before mutating). Keep the collection name/topology with the backup.
4. Verify backup files exist and are non-empty; record repo commit, config paths, stack/Qdrant collection, and data-dir mappings.

### Restore procedure

1. Stop host hooks/MCP, bridge, Dream scheduler/tasks, and any workers. Move the existing `<data_dir>`/`<shared_dir>` aside rather than overwriting in place.
2. Restore `config.json`/`install-state.json` and SQLite DBs from the backup; restore `archive/` and `shared/dream/` (optional: `renders/` regenerates).
3. Restore Qdrant collection/snapshot to the configured collection/topology. Ensure `user_id`, `mem0_install`, `stack_topology`, and base URLs in restored config match the target environment.
4. Start Qdrant/stack first; verify factory probe and `status --json`/`doctor --llm --json`.
5. Reload host and run a scratch MCP search/`memory_add` and a conversation search; confirm provenance/reopen/archive paths.
6. Correct any stale absolute paths in restored config (installer rewrites hooks/MCP entries if repo/stack paths changed).

There is no automatic archive retention/compression (`ArchiveStore.finalize()/gc()` have no runtime caller); if manual retention is performed outside the product, take a verified backup before deleting archive files.

## 13. Upgrade and migration procedures

### Software/config upgrade

1. **Back up** data dir/SQLite DBs/archive/shared ledger and take a Qdrant snapshot.
2. **Stop writers**: host, bridge, Dream schedule/runs, wait for pending workers.
3. **Update code** (git pull/checkout). Never edit `adapter/core` manually.
4. **Vendor drift/audit** (especially after core or security changes):
   ```powershell
   & ".\.venv\Scripts\python.exe" scripts\sync_core.py --check --upstream "C:\git\github\mem0-oss"
   & ".\.venv\Scripts\python.exe" scripts\sync_core.py --audit
   ```
5. **Re-run installer** for each harness (or `-Harness all`), using `-UpgradeScope` for legacy `repo`→`global` scope upgrades and `-Force` where managed hook content changed. If paths moved, reinstall with matching `-McpJson`/`-Harness` and verify `resolve-mcp`/`harness-targets`.
6. **Schema migrations** run automatically when SQLite stores open (additive evidence/provenance/FTS/ledger changes); they are not downgrade migrations. Keep the backup if rolling back.
7. **Conformance/verification**:
   ```powershell
   & "C:\path\to\mem0-companion\.venv\Scripts\python.exe" scripts\run_conformance.py --group install --data-dir "$env:TEMP\mem0-conformance"
   & $py -m mem0_adapter status --json
   & $py -m mem0_adapter doctor --llm --json
   ```
8. **Reload host** so hooks/MCP pick up new code/config; restart bridge/MCP processes explicitly if running long-lived.
9. **Optional Dream scheduler**: rerun `dream schedule install` if the interpreter/path changed; `dream schedule uninstall` first if needed.

### Data/identity migration (optional Phase 2 tool)

Only for approved point/user-identity migration; never automatic. The CLI is `python -m mem0_adapter migrate`:

```powershell
$env:PYTHONPATH = "C:\path\to\mem0-companion\adapter"
& $py -m mem0_adapter migrate --inventory-out "$env:TEMP\migrate-inventory.json"
# Review and create/approve IDs file (point IDs to touch)
& $py -m mem0_adapter migrate --approve "$env:TEMP\approved.json" --rehearse
& $py -m mem0_adapter migrate --approve "$env:TEMP\approved.json" --apply --yes
& $py -m mem0_adapter migrate --approve "$env:TEMP\approved.json" --verify
# Undo if needed, using the same journal/backup dir:
& $py -m mem0_adapter migrate --approve "$env:TEMP\approved.json" --rollback --backup-dir "$data\migrate-backups"
```

Behavior and safeguards: refuses non-loopback Qdrant; `--inventory-out` writes an inventory and exits without writes; non-inventory verbs require `--approve` and approved IDs; `--apply` requires `--yes`; capture must be idle unless `--force`; backup of `config.json`/`provenance.db`/`archive-index.db`, Qdrant snapshot, apply/verify, and a journal in `<backup_dir>` (`migrate-journal.json`) with rollback restoring prior `user_id`/`migrated_from` presence/value. `--verify` exits non-zero if approved points are not at target. Back up independently before even rehearsing/applying.

### Rollback of software or Dream mutations

- **Software**: stop processes, restore prior code and matching data/Qdrant backup together; there is no downgrade script. Old code may ignore newer additive SQLite columns/tables but cannot recover data changed after backup.
- **Dream**: use `dream inspect <run_id> --json` then `dream rollback <run_id> --dry-run --json`; real rollback with `--cascade` if later completed runs touched targets; `dream restore <memory_id> --json` for a restored point. Cluster cache and memo rows for rolled-back runs are deleted. Crash recovery of stale `COMMITTING` runs happens automatically at next run's `reconcile_runs`.
- **Archive/retention**: no automatic finalize/gc; any manual deletion of `archive/` or `renders/` must follow your backup/retention policy.

## 14. Common failure scenarios and troubleshooting

| Scenario | Detection | Resolution |
|---|---|---|
| Installer fails repo venv check | `install.ps1` error "Repo venv not found" | Create `.venv` with `py -3.11 -m venv .venv` and install `pytest`. |
| Installer fails vendor check | `sync_core.py --check` non-zero/missing upstream clone | Point `-Mem0Upstream` at a real mem0-oss clone; update explicit patch tables if upstream drifted; no skip switch. |
| Installer reports multiple factories | `install scan-stack` output | Re-run with `-Mem0Factory module:function`; inspect `probe-stack` candidates. |
| Pre-flight Qdrant fail | `pre-flight failed: ...` | Start Qdrant at the hard-coded `127.0.0.1:6333/healthz`; installer does not read another probe host/port. |
| Pre-flight LLM false (soft) | Install continues with warning | Cosmetic if endpoint is not default `127.0.0.1:3030`; check actual provider with `doctor --llm --json`. |
| Hooks not firing | No `hooks.jsonl` growth; status paths mismatch | Restart host; inspect rendered hooks paths; verify host binary detected (`install detect --harness ...`); reinstall `-Force` if managed file needs update. |
| Hook console flashes / no output | `hook_python=auto` resolved to console Python; `plugin-errors.log` has `no-stdout` | Use `-HookPython pythonw` for windowless operation; use `python` if recall injection stdout must be emitted. Check `hook_python_resolved` in `status --paths`. |
| MCP server missing in host | Host tool list no `mem0-companion` | Verify effective MCP file with `resolve-mcp`, entry points to stack Python/current `conversation_mcp.py`, restart host; test initialize handshake directly. |
| `memory_add`/search retryable errors | MCP JSON `status:"error", retryable:true` or UI message | Check Qdrant/stack/Memory and `doctor --llm`; retry after health restored. Verbatim add still needs the stack for storage/embeddings. |
| No recall injection | `status` auto-recall inactive; hooks coverage missing `user-prompt`; no relevant hits; bridge down | Enable `warm_bridge` for mid-session auto recall; use `medium`/`full` coverage; use console `python` if `pythonw` drops stdout; ask explicitly for memory search. |
| Bridge health fails | `GET /health` fails; `bridge.log` | Check `warm_bridge`, `bridge_port` conflict, stale `bridge.lock` (60 s/dead PID), log path; cold fallback works when enabled. |
| Extraction not happening | `flush-worker.log` errors/no flush; LLM/provider missing; `MEM0_CODE_AUTO_FLUSH=0` | Fix provider (`doctor --llm`), check pending/handoffs, remove kill switch, inspect worker log; `stop` schedules idle flush after 300 s by default. |
| Pending jobs accumulate | `status` pending count/handoff `.running`; worker log | Fix LLM/Qdrant; do not delete jobs; stale `.running` >300 s recovered at session-start; jobs >7 days discarded; orphaned prepared flushed after 600 s. |
| Archive/search missing session | Archive files absent or session over 32 MiB cap; archive sync error | Check `archive_sync_enabled`/`archive.enabled`, hooks coverage for stop/session-end, cap; oversized sessions remain archived but unindexed. |
| Reopen missing path/command | `conversation_open` returns error or `reopen_kind=none` | Check federated registry/machine and archive transcript existence; manual sessions/unknown hosts have no resume command; do not probe VS Code storage. |
| Dream disabled/already running | `skipped: disabled` / `skipped: already-running` | Enable `dream.enabled` or use `--force`; wait for `dream.lock`; check process. |
| Dream deferred | `DEFERRED_BUSY` / `DEFERRED_RESOURCE` | Quiescence window (pending/recent evidence), RAM <4096 MB; retry later or adjust resources; `--force` bypasses quiescence but not lock. |
| Dream stale commit/recovery | `dream status` shows `COMMITTING` >300 s; inspect/run errors | Next run's `reconcile_runs()` rolls back/replays journal and marks `ROLLED_BACK_AFTER_CRASH`; inspect before rollback; use `dream inspect`. |
| Dream shadow_alias error | CLI `dream run`/commit raises requiring client/topology | Use `commit_mode="staged_journal"` for CLI/scheduled operation; shadow-alias requires programmatic Qdrant client and active alias topology. |
| Config warnings/defaults unexpectedly used | `status --json` warnings; `ConfigError` in safe mode | Fix invalid enum/range/JSON; verify `config.json` path and `MEM0_CODE_DATA_DIR`/flags; see [CONFIGURATION_REFERENCE.md](CONFIGURATION_REFERENCE.md). |
| Key/egress errors | `doctor --llm` auth/egress/remediation fields | Correct `llm.api_key_env` variable name/keyring, provider SDK, `allow_cloud_egress` and base URL (loopback unless explicitly cloud-approved). |
| Legacy split-dir handoffs | `status` legacy_data_dirs warning | `doctor --quarantine-legacy --dry-run`, then without `--dry-run` moves to `pending-quarantine`; never merge SQLite manually. |
| Migration refused | Non-loopback URL, missing approval, capture active, missing `--yes`/journal | Use loopback Qdrant, inventory/approve file, idle capture or `--force`, `--apply --yes`, same `--backup-dir` for rollback. |
| Data corruption | SQLite errors; quarantine messages | Evidence DB is auto-quarantined; provenance/ledger corruption requires restoring a verified backup; do not edit DBs manually. |

Full symptom-oriented reference: [TROUBLESHOOTING.md](TROUBLESHOOTING.md).

## 15. Performance considerations and resource requirements

### Resource profile

| Area | Budget/limit (default) | Operational impact |
|---|---|---|
| Hook timeout budget | 3–6 s per rendered hook action (Claude/VS Code); Codex hooks 10–15 s; dispatcher only does fast local work + archive sync + handoff. | Keep data dirs on fast local disk; huge transcripts slow synchronous `stop`/`session-end` archive sync. |
| Worker handoff | Detached process; extraction batches bounded by `MAX_EXTRACTION_INPUT_TOKENS=24000`; `MAX_FLUSH_ATTEMPTS=5`; worker wait for inflight on session-end up to 120 s. | LLM/Qdrant latency happens off the hook process; `pending/` grows while services are down. |
| Warm bridge idle/RAM | Disabled by default; `bridge_idle_minutes=30`; holds one warm fastembed dense+BM25 searcher. | Reduces cold-start embedding latency but consumes RAM and a loopback port; cold fallback keeps correctness. |
| Archive/index | Synchronous append + FTS upsert; index skipped above `archive_sync_index_max_bytes=33554432`; no automatic archive GC/compression. | Archive grows indefinitely; plan disk retention/backups; very large sessions pause stop exit and are unindexed. |
| SQLite stores | WAL mode; evidence/provenance/FTS/ledger grow with sessions/memories/Dream artifacts; busy timeouts 10–30 s. | Keep backups/retention; long-running readers/writers can contend; status uses read-only opens. |
| Recall limits | `top_k=5` default, max 20; `max_context_chars=4000`; first prompt query max 6000 chars; mid-session auto recall `top_k=3`, 1800 chars, 120 ms bridge timeout, 8 injections/session. | Tune `top_k`/context/cooldowns if prompts are slow or context noisy. |
| Dream resources | `min_free_ram_mb=4096`; `cpu_threads=2` sets OMP/MKL/OPENBLAS/ORT env defaults and lowers priority; `max_wall_seconds=10800`; `max_input_tokens_per_run=60000`, `max_output_tokens_per_run=15000`, `max_smart_input_tokens_per_run=40000`; global 90% guard; mutation caps 50 destructive / 500 decay / 200 label; archive fraction 0.25; Anti-Borges ratio 0.65; cluster cap 25; verification caps 40/20. | Dream defers when RAM/quiescence fail and marks runs `PARTIAL` when budgets/caps truncate; schedule off-hours and monitor `dream status`/logs. |
| Logs | `hook_log_max_chars=2000`, MCP audit `mcp_log_max_chars=300`; worker/error/bridge logs are append-only; Dream logs 10 MB ×4 rotation. | Monitor disk and scrub/share safely; implement log rotation externally for worker/bridge/plugin errors. |
| Conformance/tests | Repo `.venv` pytest; `run_conformance` group runs can be long and write reports under `<data_dir>/reports`. | Run with an isolated `--data-dir`; do not point tests at production data. |

### Performance tuning and diagnostics

| Symptom | Tuning / check | Tradeoff |
|---|---|---|
| Slow recall injection | Enable `warm_bridge=true`, keep bridge warm, reduce `top_k`/`max_context_chars`, use medium vs full hook coverage if extra events add overhead. | Bridge RAM/port; lower context loses detail; less coverage loses tool/subagent evidence. |
| Expensive extraction/Dream | Use smaller/faster extraction model; set Dream `enabled=false` or keep `mode=plan`; lower Dream budgets; schedule off-hours; use `--no-llm` deterministic stage selection for maintenance. | Fewer extracted/synthesized facts; `no_llm` skips LLM proposals and cluster cache writes. |
| Slow archive/stop | Check transcript sizes vs `archive_sync_index_max_bytes`; avoid indexing giant sessions on stop; keep archive on SSD. | Raising the cap indexes more but slows stop; lowering leaves large sessions searchable only in raw archive. |
| Duplicate clutter | Increase `dedupe` bands 40–79 (mark) or 80–100 (merge/tombstone); monitor dup rate in `status`. | Higher bands merge/tombstone more aggressively; manual memories are never collapsed. |
| Flush backlog | Check `pending/`, `flush-worker.log`, LLM/Qdrant health, `MAX_FLUSH_ATTEMPTS`; fix dependency rather than deleting pending jobs. | Deleting jobs loses capture; increasing attempts prolongs LLM/Qdrant outage backlog. |
| Dream deferrals | Check free RAM/quiescence/pending workers; relax schedule windows or resource thresholds deliberately. | Forcing/quiescence bypass risks running during active sessions; resource limits protect the host. |
| Performance measurement | Use `status --json` counts/timings, Qdrant-gated tests in `tests/perf`, and Dream logs/reports; compare with isolated baseline data dirs. | Perf tests may skip when Qdrant is unavailable; measure under representative model/collection size. |

## Support bundle and triage order

Collect:

1. `status --json` and `status --paths --json`.
2. `doctor --llm --json` (review for sensitive paths before sharing).
3. `dream status --json` and `dream inspect <failing_run_id> --json`.
4. Bounded tails of `<data_dir>/logs/hooks.jsonl` (redacted), `<data_dir>/plugin-errors.log` (root; `status.py` checks `logs/`), `<data_dir>/flush-worker.log`, `logs/bridge.log`, Dream log; note worker/error logs may contain exception text.
5. `config.json` with secrets removed and environment variable names (never values).
6. Host hook/MCP config files with unrelated entries/paths redacted; `install-state.json`.
7. Host/session id, timestamp, harness (`vscode`/`copilot-cli`/`claude-code`/`codex`), action/prompt reproduced, installed repo/stack paths, and whether config differs from defaults.

Triage order: config warnings → LLM/doctor → Qdrant/stack → hook/MCP wiring → dispatcher/worker/bridge logs → pending handoffs → provenance/archive → Dream locks/runs/recovery.

## Known operational constraints

- **Windows-centered drivers**: `install.ps1`/`uninstall.ps1` are PowerShell drivers; POSIX installation uses manual primitives. `-WhatIf` still executes prerequisites/probes.
- **Hard-coded installer probes**: Qdrant `http://127.0.0.1:6333/healthz` (hard) and LLM `http://127.0.0.1:3030/v1/models` (soft); non-default Qdrant host/port causes pre-flight failure unless the driver is changed.
- **Vendor gate**: installer requires repo `.venv` and upstream clone (`sync_core --check`); there is no skip switch.
- **Unused validated keys**: `copilot_memory`, `dedupe_similarity_threshold`, `llm.concurrency`, `backfill.batch_size`, `backfill.llm_concurrency`, `eval.question_files`.
- **Archive retention**: `ArchiveStore.finalize()`/`gc()` have no automatic caller; compression/retention keys have no automatic effect.
- **Shadow alias**: `commit_mode="shadow_alias"` needs programmatic Qdrant client and active-alias topology; CLI apply raises; `shadow_alias_swap` has no production caller.
- **No-cloud caveat**: layered protections (URL neutralization, local_swap rebinding, static audit, runtime tests), but vendored core still reads `MEM0_API_URL` in low-level helpers; direct `llm` provider with empty `base_url`, inherited stack/Qdrant endpoints, and plaintext HTTP remote `base_url` are not blocked as local-only; not an OS network firewall. See [SECURITY.md](SECURITY.md) and [IMPLEMENTATION_STATUS.md](IMPLEMENTATION_STATUS.md).
- **Diagnostics field limits**: `status` reports an LLM key *source* (`config`/`env`/`invalid-name`/`unset`, without keyring lookup), while `doctor.auth` reports the auth scheme/key-presence label, not a key source. `status.py` checks `logs/plugin-errors.log` though writers use `<data_dir>/plugin-errors.log`.
- **Logging/ACL limits**: `plugin-errors.log`, `flush-worker.log`, `bridge.log` are append-only/unrotated; `mcp_log_dir` defaults to `C:\temp\logs\mem0` and may not exist; only cached API-key/telemetry spool files get `0600`; no general data-dir ACL/encryption.
- **Uninstall**: `-PurgeData` deletes data directories without an extra prompt; uninstall never recreates a removed `mem0-local` entry (backups are printed).
- **Dream/decay**: recorded design conflict (`encounter_count == 2` immune vs `>=3` decays; assert categories/lineage/access immunity remain); `--orient-only` writes orientation index in plan mode; plan/no-LLM/orient-only runs do not persist cluster cache or memos. Partial apply runs may persist cache rows only for complete clusters and write no Stage 4 memos.
- **Dream cost controls**: `dream.stage_output_tokens` sets per-prompt output caps; `max_synthesis_calls_per_run` and `max_procedure_calls_per_run` default to 10. Run telemetry includes tier/stage/prompt usage and call counts, retries, output-cap violations, and memo cache hits. `dream_config_warnings` reports excessive budgets, cluster/verification counts, and slice sizes without blocking the run.
- **Tests/docs drift**: full 50-question eval set absent; `run_conformance` `mini`/`eval` share `tests/eval`; `test_migrate_live.py` is unconditionally skipped with stale reason; older `docs/design-and-specs` may conflict with current code (reopen hosts, hook counts, `mem0-local` policy, migrate options).

## Related documents

- [ARCHITECTURE.md](ARCHITECTURE.md) — component/process boundaries and design constraints.
- [DATA_FLOW.md](DATA_FLOW.md) — extended end-to-end sequences.
- [CONFIGURATION_REFERENCE.md](CONFIGURATION_REFERENCE.md) — every config key/default/validation.
- [DATABASE_SCHEMA.md](DATABASE_SCHEMA.md) — full schemas and payloads.
- [DREAM_MECHANISM.md](DREAM_MECHANISM.md) — Dream stages, budgets, journal, rollback, scheduler.
- [API_REFERENCE.md](API_REFERENCE.md) — CLI, MCP, hook, bridge contracts.
- [DEPLOYMENT_OPERATIONS.md](DEPLOYMENT_OPERATIONS.md) — install/upgrade/uninstall parameter details.
- [SECURITY.md](SECURITY.md) — trust boundaries, controls, hardening, residual risks.
- [TROUBLESHOOTING.md](TROUBLESHOOTING.md) — exhaustive symptom matrix.
- [TESTING_GUIDE.md](TESTING_GUIDE.md) — tests, gates, known environment issues.
- [IMPLEMENTATION_STATUS.md](IMPLEMENTATION_STATUS.md) — source-verified feature matrix, implementation status, discrepancy report, and live-verification gaps.