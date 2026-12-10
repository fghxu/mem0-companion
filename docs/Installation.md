# Installation — Mem0 VS Code Copilot Adapter

One command per machine. `scripts\install.ps1` reuses the machine's **existing mem0 stack
venv** (no dependency duplication; the embedder stays in sync automatically). It writes the
hook file, the data dir + config, the MCP registration, an optional bridge task, then runs a
smoke gate. `scripts\uninstall.ps1` removes exactly what install wrote and never touches
your data dir unless you pass `-PurgeData`.

Everything is **local-only**: Qdrant at `127.0.0.1:6333` and the LLM at
`127.0.0.1:3030/v1`. No cloud calls are ever made (enforced by the no-cloud audit).

> **Installing on a machine that is not the original dev PC?** Read
> [Installing on a second machine](#installing-on-a-second-machine) below **before** you
> run anything. Four things differ between machines and three of them abort the install
> with a confusing error.

## Prerequisites

1. **The mem0 local stack installed and running**, with its own `.venv`:
   - Qdrant healthy on `127.0.0.1:6333` (`GET /healthz` → `healthz check passed`).
     Required — install aborts without it.
   - An OpenAI-compatible LLM on `127.0.0.1:3030/v1`. **Optional** — with it down, fact
     extraction is unavailable but recall, archive and the MCP tools all still work.
   - A **memory factory**: a zero-argument function in the stack folder that returns a
     configured mem0 `Memory`. See [`-Mem0Factory`](#-mem0factory) — this file is *not*
     part of mem0 and its name differs per machine.
2. **This repo checked out**, plus a repo virtualenv containing `pytest` (the smoke gate
   runs it; the stack venv deliberately has none):
   ```powershell
   cd C:\path\to\mem0-companion
   py -3.11 -m venv .venv
   .\.venv\Scripts\pip install pytest
   ```
3. **A clone of the mem0 fork** — only for the vendor-drift gate in step 1, never at
   runtime. See [`-Mem0Upstream`](#-mem0upstream).
4. Windows PowerShell 5.1 or pwsh 7.

## Run

```powershell
cd C:\path\to\mem0-companion
.\scripts\install.ps1 -HookCoverage medium
```

Preview without writing anything: add `-WhatIf`. Always run that first on a new machine.

## Parameters

Each heading below is the exact `install.ps1` parameter name, and vice versa (kept in
sync in both directions by the doc-lint tests, TC-INS-06/07).

### -InstallRoot

Repo root. Default: the parent of `scripts\`. Used to locate `adapter\`,
`scripts\sync_core.py`, `scripts\run_conformance.py` and the repo `.venv`.

### -DataDir

Where the adapter keeps its state: `config.json`, `provenance.db`, `archive\`,
`archive-index.db`, `renders\`, `logs\`, `reports\`, `install-state.json`.
Default: `%USERPROFILE%\.mem0\vscode-copilot-plugin`. Uninstall never deletes this unless
`-PurgeData`.

### -Mem0Install

Path to the existing mem0 stack (its `.venv\Scripts\python.exe` is the runtime for the
hooks, dispatcher, MCP server, and bridge). Default: `C:\git\ad-hoc\mem0-install` — **this
is the original dev PC's path; almost every other machine must override it.**

### -Mem0Factory

Dotted `module:function` that returns a configured mem0 `Memory` object. Default: empty
= auto-detect by scanning the `-Mem0Install` folder for a `get_memory`/`build_memory`/
`make_memory`/`get_mem0` definition.

That bootstrap file is **not part of mem0 itself** — verified against the pinned upstream
commit and the installed `mem0` package: upstream ships no `mem0_local.py`. Each local
stack carries its own, under its own name (`mem0_local:get_memory` on one machine,
`mem0_mcp:build_memory` on another), which is why the installer detects it instead of
assuming one layout.

- **One candidate found** → used, and printed as `Detected mem0 factory: <spec>`.
- **Several** → install stops and lists them; re-run naming one.
- **None** → warns and keeps the `mem0_local:get_memory` default, so set this explicitly
  for stacks whose factory lives in site-packages or has an unusual name.

Whatever is chosen is written to `config.json` as `mem0_factory`. To see what a stack
offers without installing:

```powershell
$env:PYTHONPATH = "C:\path\to\mem0-companion\adapter"
& "<stack>\.venv\Scripts\python.exe" -m mem0_adapter.install scan-stack --mem0-install "<stack>"
```

### -Mem0Upstream

Path to a clone of the mem0 fork (must contain
`integrations\agent-plugin-core\python\*.py`). Default: `C:\git\github\mem0-oss`.

Used **only** by the vendor-drift gate (step 1), which proves the vendored `adapter\core\`
still matches upstream and that the cloud-neutralising patches still apply. It is a
supply-chain check, run at install so drift fails loudly. Nothing at runtime reads this
path.

If the clone is absent you get `sync_core: upstream source dir not found: <path>` and the
install aborts before writing anything. Either clone it or point at an existing copy:

```powershell
git clone git@github.com:fghxu/mem0 D:\src\mem0-oss
.\scripts\install.ps1 -Mem0Upstream D:\src\mem0-oss -Mem0Install D:\stacks\CopilotMemory
```

There is deliberately no `-SkipVendorCheck` switch (DESIGN §17 requires the check to fail
loudly on drift).

### -McpJson

Which MCP config file to register `mem0-companion` in. Default:
`%APPDATA%\Code\User\mcp.json` (**VS Code**). For the **Copilot CLI**, pass its file:

```powershell
.\scripts\install.ps1 -McpJson "$env:USERPROFILE\.copilot\mcp-config.json"
```

Pass the same value to `uninstall.ps1 -McpJson` or the entry will not be removed. The
server-map key is detected from the file (`servers` vs `mcpServers`), and a
`.mem0-companion.bak` backup is written.

### -HookCoverage

Which Copilot hook events to wire: `full`, `medium` (default), or `minimum`. Rendered
from `adapter\hooks\hooks.json.template` into
`%USERPROFILE%\.copilot\hooks\mem0-adapter.json` (both camelCase + PascalCase dialects).
`minimum` = sessionStart + agentStop; `medium` adds userPromptSubmitted + preCompact;
`full` adds PostToolUse, SubagentStart/Stop, sessionEnd.

### -HookPython

`auto` (default), `python`, or `pythonw`. Which interpreter the hook commands run.
`auto` resolves to `pythonw.exe` next to the stack interpreter on Windows when that
file exists (no console window flashes on every hook) and to `python.exe` otherwise;
on POSIX it is always `python.exe`. `python`/`pythonw` force one dialect and warn when
the file is missing instead of failing. The resolved path is printed by
`render-write`, stored in `install-state.json`, and shown by `status --paths` as
`hook_python_resolved`.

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

1. Vendor drift check (`sync_core.py --check --upstream <Mem0Upstream>`) — fails loudly
   before writing. Also fails early, before any writes, if the repo `.venv` is missing.
2. Pre-flight: Qdrant `/healthz`, LLM `/v1/models`, hooks dir exists, and the stack venv
   imports the **memory factory** — auto-detected from the stack root (see
   [`-Mem0Factory`](#-mem0factory)), since that bootstrap file is not part of mem0 and is
   named differently per install. A down LLM does **not** abort (extraction is unavailable
   but recall/capture degrade gracefully); a down Qdrant does.

   > **2026-12-08 note:** verified against this PC — `scripts\install.ps1` as written did
   > **not** satisfy this section (it aborted at pre-flight, and the LLM-down tolerance above
   > was not requested by the driver). Thirteen findings (D1–D13) with reproduction commands
   > are in [Installation-Findings.md](./Installation-Findings.md). **Resolved later the same
   > day:** all thirteen fixed and the installer run end-to-end on this PC (exit 0, PS 5.1 and
   > pwsh 7, LLM down) — see §5 of that file.
3. Write `<DataDir>\config.json`. Existing keys are **merged**, not replaced, so
   hand-added settings (`stack_topology`, a tuned `top_k`) survive a re-install.
4. Render the hooks file (idempotent; `-Force` to overwrite a differing managed file).
5. Register the `mem0-companion` MCP server in `<McpJson>` (idempotent, with a
   `.mem0-companion.bak` backup). Existing servers are untouched.
6. Optional bridge scheduled task.
7. Smoke gate: `run_conformance.py --group install` (no-cloud audit, vendor drift,
   `tests/unit/test_install.py`) — run with the **repo** venv.
7b. Driver-level verification: launches the **registered** dispatcher and MCP entry with
   `PYTHONPATH` cleared, exactly as the host will. This is what catches defects the repo-venv
   test suite structurally cannot see (Installation-Findings D8).
8. Write `<DataDir>\install-state.json`.

## Installing on a second machine

The adapter is machine-agnostic **by configuration**, not by assumption. Four things differ
between machines; check them before the first run.

### 1. Where the stack lives → `-Mem0Install`

The default is the original dev PC's path. Pass yours. The installer uses
`<Mem0Install>\.venv\Scripts\python.exe` as the runtime for every hook, the MCP server and
the bridge, so that venv must already contain mem0, qdrant-client, fastembed and mcp.

### 2. What the stack's memory factory is called → `-Mem0Factory`

**Do not be alarmed by `ModuleNotFoundError: No module named 'mem0_local'`.** That is not a
missing mem0 source checkout — `mem0_local.py` has never existed upstream. It was a
hand-written bootstrap on the original dev PC, and the adapter used to import that filename
unconditionally (defect **D14**, fixed 2026-12-09). It now auto-detects.

```powershell
.\scripts\install.ps1 -Mem0Install D:\stacks\CopilotMemory            # auto-detect
.\scripts\install.ps1 -Mem0Install D:\stacks\CopilotMemory -Mem0Factory mem0_mcp:build_memory
```

One caveat the installer cannot check for you: the factory must be callable **with no
arguments**. If the target stack's builder needs parameters, wrap it in a small
zero-argument function in the stack root and point `-Mem0Factory` at that wrapper.

### 3. No `config.json` in the stack → `stack_topology`

The recall path reads Qdrant host/port/collection and the embedder from
`<Mem0Install>\config.json`. That file is **optional** — if the stack configures its
gateway in code or in the OS credential store, add the values to the adapter's own config
instead:

```json
{ "stack_topology": { "host": "127.0.0.1", "port": 6333,
                      "collection": "copilot_memory", "dims": 1024 } }
```

Layer order: built-in defaults → `<Mem0Install>\config.json` (if present) →
`stack_topology` (wins). Blank/`null` values are ignored. **`embed_model` and `dims` must
match what the stack actually wrote to Qdrant**, or recall silently returns nothing.

Add it after install (the installer merges, so it is not overwritten):

```powershell
notepad "$env:USERPROFILE\.mem0\vscode-copilot-plugin\config.json"
```

### 4. VS Code vs Copilot CLI → `-McpJson`

Hooks are harness-level (`%USERPROFILE%\.copilot\hooks\`) and work for both. MCP
registration is not: the default target is VS Code's `%APPDATA%\Code\User\mcp.json`. If
the machine's MCP servers are configured in `~/.copilot/mcp-config.json`, that machine is
using the **Copilot CLI** — pass `-McpJson` (see above), and pass the same value to
`uninstall.ps1`.

### Recommended first run on a new machine

```powershell
cd C:\path\to\mem0-companion
py -3.11 -m venv .venv ; .\.venv\Scripts\pip install pytest      # once
.\scripts\install.ps1 -WhatIf `
    -Mem0Install  D:\stacks\CopilotMemory `
    -Mem0Upstream D:\src\mem0-oss `
    -McpJson      "$env:USERPROFILE\.copilot\mcp-config.json"
# check it prints "Detected mem0 factory: ..." and exits 0, then drop -WhatIf
```

After a successful install: **reload the VS Code window** (or restart the CLI) so the host
re-reads the hooks and MCP files. The LLM may stay down.

### Verifying a new install

```powershell
# factory resolves in the stack venv
& "<stack>\.venv\Scripts\python.exe" -m mem0_adapter.install probe-stack `
    --mem0-install "<stack>" --factory "<module:function>"        # -> "ok": true
# hooks are firing
Get-Content "$env:USERPROFILE\.mem0\vscode-copilot-plugin\logs\hooks.jsonl" -Tail 5
# MCP server answers
& "<stack>\.venv\Scripts\python.exe" "<repo>\adapter\mem0_adapter\conversation_mcp.py"   # send initialize
```

## Uninstall

```powershell
.\scripts\uninstall.ps1
# match the install target if you used -McpJson:
.\scripts\uninstall.ps1 -Mem0Install D:\stacks\CopilotMemory -McpJson "$env:USERPROFILE\.copilot\mcp-config.json"
```

Removes the hooks file (only if it carries our marker), the `mem0-companion` MCP entry,
and the bridge task. Leaves the data dir and any other MCP servers untouched.

## Uninstall parameters

Each heading below is the exact `uninstall.ps1` parameter name (kept in sync by the
doc-lint test, TC-INS-07).

### -InstallRoot

Repo root. Defaults to `uninstall.ps1`'s parent-of-parent, resolved in the script body.
Only needed when the repo moved between install and uninstall.

### -DataDir

The data dir recorded at install time (`%USERPROFILE%\.mem0\vscode-copilot-plugin` by
default). Uninstall reports it but never deletes it — see `-PurgeData`.

### -Mem0Install

Stack folder holding `.venv\Scripts\python.exe`, used to run the surgical uninstall
logic in `mem0_adapter.install`. Must match the value used at install time.

### -McpJson

MCP registration to clean up. Must match the `-McpJson` used at install time:
`%APPDATA%\Code\User\mcp.json` (VS Code, the default) or
`%USERPROFILE%\.copilot\mcp-config.json` (Copilot CLI). Only the `mem0-companion`
server is removed; sibling servers are preserved and a `.bak` is written.

### -PurgeData

Switch. Destructive: deletes the data dir (config, registry, evidence store, archive
index, logs) after the surgical removal. Without it the data dir is left in place so a
re-install picks up where this one stopped.

### -WhatIf

Switch. Print what would be removed and exit without touching anything.

## On-demand recall (prompt file)

To make recall discoverable, drop this in the VS Code user prompts folder
(`%APPDATA%\Code\User\prompts\recall.prompt.md`):

> Search the memory store (mem0-local `search_memory`) for: $ARGUMENTS; summarize results
> with their source sessions.

The `mem0-companion` MCP server also exposes `conversation_search` / `conversation_open`
/ `conversation_list` / `memory_sources` over the archive.

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `No module named 'mem0_local'` | Stack's factory has a different name | `-Mem0Factory <module:function>`; see §2 above |
| `upstream source dir not found` | No fork clone at the default path | `-Mem0Upstream <path>` |
| `Repo venv not found` | No `.venv` in the repo | `py -3.11 -m venv .venv ; .\.venv\Scripts\pip install pytest` |
| Pre-flight fails on `qdrant` | Qdrant not running | Start it; install aborts by design |
| Pre-flight fails on `venv_import` | Stack venv can't import the factory | Check `-Mem0Install` points at the stack **root** (where the factory `.py` sits), not at `\.venv` |
| Install succeeds, recall returns nothing | Wrong collection/dims for that stack | Set `stack_topology` (§3 above) |
| MCP tools missing in VS Code | Registered into the wrong file | Re-run with `-McpJson` pointing at the file that holds the machine's other servers |
| Hooks never fire | Hooks file stale or wrong python | Re-run `install.ps1 -Force`, then reload the window |

Full defect history (D1–D14) with reproduction commands:
[Installation-Findings.md](./Installation-Findings.md).
