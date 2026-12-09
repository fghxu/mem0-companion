# Installation — Mem0 VS Code Copilot Adapter

One command per machine. `scripts\install.ps1` reuses the existing **mem0-install venv**
(no dependency duplication; the embedder stays in sync automatically). It writes the hook
file, the data dir + config, the MCP registration, an optional bridge task, then runs a
smoke gate. `scripts\uninstall.ps1` removes exactly what install wrote and never touches
your data dir unless you pass `-PurgeData`.

Everything is **local-only**: Qdrant at `127.0.0.1:6333` and the LLM at
`127.0.0.1:3030/v1`. No cloud calls are ever made (enforced by the no-cloud audit).

## Prerequisites

- The mem0 local stack already installed and running (Qdrant healthy; LLM optional — see
  `-WarmBridge`/pre-flight notes).
- PowerShell 5.1+ (Windows).
- The repo checked out (default `-InstallRoot` is the repo root).

## Run

```powershell
cd C:\git\mem0-companion
.\scripts\install.ps1 -HookCoverage medium
```

Preview without writing: add `-WhatIf`.

## Parameters

Each heading below is the exact `install.ps1` parameter name (kept in sync by the
doc-lint test, TC-INS-06).

### -InstallRoot

Repo root. Default: the parent of `scripts\` (i.e. `C:\git\mem0-companion`). Used to
locate `adapter\`, `scripts\sync_core.py`, and `scripts\run_conformance.py`.

### -DataDir

Where the adapter keeps its state: `config.json`, `provenance.db`, `archive\`,
`archive-index.db`, `renders\`, `logs\`, `reports\`, `install-state.json`.
Default: `%USERPROFILE%\.mem0\vscode-copilot-plugin`. Uninstall never deletes this unless
`-PurgeData`.

### -Mem0Install

Path to the existing mem0 install (its `.venv\Scripts\python.exe` is the runtime for the
hooks, dispatcher, MCP server, and bridge). Default: `C:\git\ad-hoc\mem0-install`.

### -Mem0Factory

Dotted `module:function` that returns a configured mem0 `Memory` object. Default: empty
= auto-detect by scanning the `-Mem0Install` folder for a `get_memory`/`build_memory`/
`make_memory`/`get_mem0` definition.

That bootstrap file is **not part of mem0 itself** — every local stack ships its own
under its own name (`mem0_local:get_memory` on one machine, `mem0_mcp:build_memory` on
another), which is why the installer detects it instead of assuming one layout. If the
scan finds several candidates it stops and asks you to name one; if it finds none it
warns and keeps the `mem0_local:get_memory` default, so set this explicitly for stacks
that wire their gateway in code. The chosen value is written to `config.json` as
`mem0_factory`.

### -HookCoverage

Which Copilot hook events to wire: `full`, `medium` (default), or `minimum`. Rendered
from `adapter\hooks\hooks.json.template` into
`%USERPROFILE%\.copilot\hooks\mem0-adapter.json` (both camelCase + PascalCase dialects).
`minimum` = sessionStart + agentStop; `medium` adds userPromptSubmitted + preCompact;
`full` adds PostToolUse, SubagentStart/Stop, sessionEnd.

### -WarmBridge

`$true`/`$false` (default `$false`). When true, recall uses the warm bridge daemon
(`bridge.py`) instead of the cold path, and the first prompt is faster. The bridge still
falls back to the cold path if it cannot start (`bridge_fallback`, default true).

### -RegisterTask

Switch. When present, registers a logon scheduled task (`mem0-adapter-bridge`,
RunLevel=Limited) that starts the warm bridge at sign-in. Only meaningful with
`-WarmBridge`.

### -Force

Switch. Overwrite an existing `mem0-adapter.json` hooks file even if its contents differ.
Without it, install refuses to overwrite a *different* managed file, and never overwrites
a file that is not ours (no `_mem0-adapter` marker).

### -WhatIf

Switch. Print the plan and exit without writing anything.

## What install does (DESIGN §17)

1. Vendor drift check (`sync_core.py --check`) — fails loudly before writing.
2. Pre-flight: Qdrant `/healthz`, LLM `/v1/models`, hooks dir exists, and the stack venv
   imports the **memory factory** — auto-detected from the stack root (see `-Mem0Factory`),
   since that bootstrap file is not part of mem0 and is named differently per install. A
   down LLM does **not** abort (extraction is unavailable but recall/capture degrade
   gracefully); a down Qdrant does.

   > **2026-12-08 note:** verified against this PC — `scripts\install.ps1` as written did
   > **not** satisfy this section (it aborted at pre-flight, and the LLM-down tolerance above
   > was not requested by the driver). Thirteen findings (D1–D13) with reproduction commands
   > are in [Installation-Findings.md](./Installation-Findings.md). **Resolved later the same
   > day:** all thirteen fixed and the installer run end-to-end on this PC (exit 0, PS 5.1 and
   > pwsh 7, LLM down) — see §5 of that file.
3. Write `<DataDir>\config.json`.
4. Render the hooks file (idempotent; `-Force` to overwrite a differing managed file).
5. Register the `mem0-companion` MCP server in `%APPDATA%\Code\User\mcp.json` (idempotent,
   with a `.mem0-companion.bak` backup). The existing `mem0-local` server is untouched.
6. Optional bridge scheduled task.
7. Smoke gate: `run_conformance.py --group install`.
8. Write `<DataDir>\install-state.json`.

## Uninstall

```powershell
.\scripts\uninstall.ps1
```

Removes the hooks file (only if it carries our marker), the `mem0-companion` MCP entry,
and the bridge task. Leaves the data dir and `mem0-local` untouched. Add `-PurgeData` to
delete the data dir (destructive; confirm first).

## On-demand recall (prompt file)

To make recall discoverable, drop this in the VS Code user prompts folder
(`%APPDATA%\Code\User\prompts\recall.prompt.md`):

> Search the memory store (mem0-local `search_memory`) for: $ARGUMENTS; summarize results
> with their source sessions.

The `mem0-companion` MCP server also exposes `conversation_search` / `conversation_open`
/ `conversation_list` / `memory_sources` over the archive.
