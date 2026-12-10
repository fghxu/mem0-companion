# Installation — Mem0 VS Code Copilot Adapter

One command per machine. `scripts\install.ps1` reuses the machine's **existing mem0 stack
venv** (no dependency duplication; the embedder stays in sync automatically). It writes the
hook file, the data dir + config, the MCP registration, an optional bridge task, then runs a
smoke gate. `scripts\uninstall.ps1` removes exactly what install wrote and never touches
your data dir unless you pass `-PurgeData`.

**Local by default:** Qdrant at `127.0.0.1:6333` and the LLM at `127.0.0.1:3030/v1`.
There is **no cloud Mem0 and no telemetry, ever** (enforced by static and runtime audits).
The one optional remote dependency is the **extraction LLM**: on a company PC it may point at an
approved AWS Bedrock endpoint instead of the local one — see
[LLM provider (extraction)](#llm-provider-extraction). Embeddings, recall, the archive and the
provenance registry stay local in every mode.

> **Installing on a machine that is not the original dev PC?** Read
> [Installing on a second machine](#installing-on-a-second-machine) below **before** you
> run anything. Four things differ between machines and three of them abort the install
> with a confusing error.

> **Upgrading an existing install?** Do not re-run the commands on this page first — follow
> [Installation-Patch-2026-12-09.md](./Installation-Patch-2026-12-09.md). It re-renders the hooks
> file (one camelCase key per event, `pythonw.exe` on Windows), merges the new config keys into your
> existing `config.json`, and has the single-fire / no-console-window verification steps.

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
`%USERPROFILE%\.copilot\hooks\mem0-adapter.json` — **exactly one camelCase key per event**
(`sessionStart`, `userPromptSubmitted`, `agentStop`, `preCompact`, plus the `full` extras).
Registering the PascalCase spelling as well makes the harness fire every event **twice**, which is
why it is never rendered: 2 keys for `minimum`, 4 for `medium`, 8 for `full`. The dispatcher still
*tolerates* PascalCase payloads (older transcripts, fixtures) but never registers them.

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
4. Render the hooks file (idempotent; `-Force` to overwrite a differing managed file): one
   camelCase key per event, with the interpreter chosen by `-HookPython` (`pythonw.exe` on
   Windows by default) and the absolute dispatcher path quoted in every command.
5. Register the `mem0-companion` MCP server in `<McpJson>` (idempotent, with a
   `.mem0-companion.bak` backup). Existing servers are untouched.
6. Optional bridge scheduled task.
7. Smoke gate: `run_conformance.py --group install` (no-cloud audit, vendor drift,
   `tests/unit/test_install.py`) — run with the **repo** venv.
7b. Driver-level verification: launches the **registered** dispatcher and MCP entry with
   `PYTHONPATH` cleared, exactly as the host will. This is what catches defects the repo-venv
   test suite structurally cannot see (Installation-Findings D8).

   > Note: this probe uses the **stack interpreter** (`python.exe`), not the `pythonw.exe` that was
   > just written into the hooks file, and the automated hook self-test is not wired into the driver
   > yet (see the patch guide §7, gap G1). Prove the rendered command yourself with
   > [Verify the rendered hook command](#verify-the-rendered-hook-command).
7c. The smoke gate covers no-cloud, vendor drift and the installer tests, but it cannot prove that a
   console window stays closed or that the harness fires each event once — those are the manual
   sign-offs in [Verifying a new install](#verifying-a-new-install).
8. Write `<DataDir>\install-state.json` (includes `hook_python_resolved`).

## LLM provider (extraction)

Extraction is the only step that can use a language model; embeddings, recall, archive and
registry are always local. The provider is selected from `config.json`:

```jsonc
"llm": {
  "provider": "auto",        // auto | stack | openai | anthropic | aws_bedrock
  "base_url": "",            // empty = the stack's own endpoint (http://127.0.0.1:3030/v1)
  "model": "",               // empty = keep the stack's model
  "api_key": "",             // prefer api_key_env or the OS keyring
  "api_key_env": "MEM0_LLM_API_KEY",
  "aws_region": "us-east-1", // aws_bedrock only
  "allow_cloud_egress": false
}
```

`auto` detects the dialect from `base_url` with the same rules as
`C:\git\cc\pretoolhook\src\LlmReview.ps1`:

| `base_url` | Dialect sent |
|---|---|
| empty | the stack config untouched (`http://127.0.0.1:3030/v1`, model from the stack) |
| ends `/anthropic`, `/anthropic/v1` or `/v1/messages` | Anthropic Messages — `POST {base}/v1/messages`, `x-api-key` + `anthropic-version: 2023-06-01`, top-level `system`, required `max_tokens`, no `seed`/`response_format` |
| host `api.anthropic.com` | Anthropic Messages |
| anything else | OpenAI chat-completions — `POST {base}/chat/completions`, `Bearer` (also covers Bedrock `/openai/v1`) |
| `provider: "aws_bedrock"` | boto3 + SigV4 through the AWS credential chain |

Rules that bite:

- A **non-loopback** `base_url` is refused at config load unless `allow_cloud_egress` is `true`
  (fail-closed against accidental egress). The installer does not set it for you yet.
- The transport's SDK must exist in the **stack** venv: `pip install anthropic` for the Anthropic
  route, `pip install boto3` for SigV4. Otherwise capture reports `llm-provider-missing` and the work
  stays queued — nothing is lost.
- Secrets resolve as `llm.api_key` → the env var named by `api_key_env` → OS keyring
  (`mem0-companion` / `llm`). They are never logged.
- With a remote endpoint, the conversation batch **and** the up-to-10 existing memories mem0 passes
  to the extraction prompt leave the machine. Secret redaction and home-path masking run first.

Verify with a one-token round trip:

```powershell
$env:PYTHONPATH = '<repo>\adapter'
& '<stack>\.venv\Scripts\python.exe' -m mem0_adapter doctor --llm
```

```text
provider: stack  dialect: openai-chat  model: deepseek-v4-flash
host: 127.0.0.1:3030  auth: stack default  egress: loopback
latency_ms: 1577  usage: {input: 30, output: 3}  result: ok
```

On a Bedrock machine expect `provider: anthropic  dialect: anthropic-messages`. Failure classes are
reported, never guessed: `llm-auth`, `llm-throttled`, `llm-timeout`, `llm-unavailable`,
`llm-provider-missing`.

> `doctor` needs only `adapter` on `PYTHONPATH`. Builds before 2026-12-10 also required
> `adapter\core` (patch-guide gap **G3**); that was fixed by importing the vendored scrubber
> lazily, so the single-path form is now correct everywhere.

### Enabling AWS Bedrock extraction (step by step)

Use this when the machine should extract memories with a company Bedrock model instead of the
local `:3030` server. **Only extraction changes** — embeddings, recall, the archive and the
registry stay local, and recall never leaves the machine in any mode. Staying on `:3030` is
equally valid: leaving `llm.base_url` empty does exactly that, so this section is optional.

**1. Install the SDK for the transport you chose** into the **stack** venv (not the repo `.venv`):

```powershell
$py = '<stack>\.venv\Scripts\python.exe'
& $py -m pip install anthropic    # Anthropic Messages route: /anthropic, x-api-key
# - or -
& $py -m pip install boto3        # provider "aws_bedrock": SigV4, no API key
```

Without the matching SDK, capture reports `llm-provider-missing` and the work stays queued —
nothing is lost, and you can switch back to the local endpoint at any time.

**2. Pick the route that matches your endpoint.** Three are supported; choose one:

| Route | `base_url` | `provider` | Auth |
|---|---|---|---|
| Bedrock, Anthropic Messages (same shape as `LlmReview.ps1`) | `https://bedrock-runtime.<region>.amazonaws.com/anthropic` | `auto` → `anthropic` | `x-api-key` |
| Bedrock, OpenAI-compatible | `https://bedrock-runtime.<region>.amazonaws.com/openai/v1` | `auto` → openai-chat | `Bearer` |
| Bedrock, native SigV4 (no key) | leave `base_url` empty | `aws_bedrock` | AWS credential chain + `aws_region` |

**3. Edit `config.json`** (`%USERPROFILE%\.mem0\vscode-copilot-plugin\config.json`). The `llm`
block is deep-merged with the defaults, so a partial block is enough:

```jsonc
{
  "llm": {
    "provider": "auto",
    "base_url": "https://bedrock-runtime.us-east-1.amazonaws.com/anthropic",
    "model": "<your model id>",
    "api_key": "",                          // leave empty; use the env var or keyring
    "api_key_env": "MEM0_LLM_API_KEY",
    "allow_cloud_egress": true              // REQUIRED for any non-loopback base_url
  }
}
```

For the SigV4 route instead, set `"provider": "aws_bedrock"`, `"aws_region": "us-east-1"`
(optionally `"aws_profile"`) and a Bedrock-prefixed `model`, and leave `base_url` empty.

`allow_cloud_egress` is **fail-closed**: a non-loopback `base_url` without it is rejected at
config load with `config: llm.allow_cloud_egress is false but base_url host is <host>`. The
installer will not set it for you (patch-guide gap **G2**), which is deliberate — remote
extraction must be an explicit edit.

**4. Keep the key out of the file.** Resolution order is `llm.api_key` → the env var named by
`api_key_env` → OS keyring service `mem0-companion`, user `llm`. Recommended (PowerShell):

```powershell
[Environment]::SetEnvironmentVariable('MEM0_LLM_API_KEY', '<key>', 'User')
```

`doctor` and `status` report the key only as `config` / `env` / `keyring` / `unset`; the value is
never printed, and request/response bodies are never logged.

**5. Prove the round trip:**

```powershell
$env:PYTHONPATH = '<repo>\adapter'
& '<stack>\.venv\Scripts\python.exe' -m mem0_adapter doctor --llm
```

Expect `provider: anthropic  dialect: anthropic-messages  host: bedrock-runtime…` and
`result: ok`. Then run one real turn and check `flush-worker.log` for a flush entry with no
`llm-*` reason.

**6. Privacy, before you enable it.** What leaves the machine is the normalized conversation
batch **plus the up-to-10 existing memories** mem0 includes in the extraction prompt for semantic
dedupe. Secret patterns are always redacted and home paths are masked when
`redact_home_paths` is true (default). `sync_log` keeps only `provider`, `model`, `host`,
`status`, `latency_ms`, `usage`, `body_bytes`.

**7. To go back to local:** set `"base_url": ""` (or delete the `llm` block) and, if you like,
`"allow_cloud_egress": false`. Nothing else changes; already-extracted memories are untouched.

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
# 1. factory resolves in the stack venv
& "<stack>\.venv\Scripts\python.exe" -m mem0_adapter.install probe-stack `
    --mem0-install "<stack>" --factory "<module:function>"        # -> "ok": true

# 2. hooks file: 4 camelCase keys at medium, pythonw on Windows, and it parses
$h = "$env:USERPROFILE\.copilot\hooks\mem0-adapter.json"
(Get-Content $h -Raw | ConvertFrom-Json).hooks.PSObject.Properties.Name   # sessionStart, userPromptSubmitted, agentStop, preCompact
(Get-Content $h -Raw | ConvertFrom-Json).hooks.sessionStart[0].hooks[0].command  # starts with ...\pythonw.exe

# 3. hooks are firing — exactly ONE record per event (no same-millisecond twin)
Get-Content "$env:USERPROFILE\.mem0\vscode-copilot-plugin\logs\hooks.jsonl" -Tail 10

# 4. MCP server answers
& "<stack>\.venv\Scripts\python.exe" "<repo>\adapter\mem0_adapter\conversation_mcp.py"   # send initialize

# 5. inventory: paths, sizes, resolved interpreter
$env:PYTHONPATH = '<repo>\adapter;<repo>\adapter\core'
& '<stack>\.venv\Scripts\python.exe' -m mem0_adapter status --paths
```

Then `Developer: Reload Window` so the host re-reads the hooks file, and watch a turn: **no console
window** should appear. Those two observations are the manual sign-offs (TC-HST-09, V12–V13) — nothing
in CI can prove them.

### Verify the rendered hook command

Runs the exact interpreter and dispatcher path from the hooks file against a throwaway data dir:

```powershell
$venv = '<stack>\.venv\Scripts'; $disp = '<repo>\adapter\mem0_adapter\dispatcher.py'
$tmp  = Join-Path $env:TEMP ("hookprobe-" + [guid]::NewGuid().ToString('N').Substring(0,8))
New-Item -ItemType Directory $tmp | Out-Null
$env:MEM0_CODE_DATA_DIR = $tmp; $env:PYTHONPATH = $null
'{"session_id":"install-probe","hook_event_name":"sessionStart","cwd":"<repo>"}' |
    & (Join-Path $venv 'pythonw.exe') $disp session-start
"exit=$LASTEXITCODE"                      # must be 0, no window
Get-ChildItem $tmp -Recurse -File | Select-Object Name, Length   # hooks.jsonl, evidence.sqlite3, provenance.db
Remove-Item $tmp -Recurse -Force; Remove-Item Env:\MEM0_CODE_DATA_DIR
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
| `ConvertFrom-Json : … keys with different casing` on the hooks file | pre-2026-12-09 file with both spellings | Expected on an unpatched machine — apply [the patch guide](./Installation-Patch-2026-12-09.md); a correctly rendered file parses |
| Hooks file shows 8 keys at `medium` | `-Force` was omitted (installer refuses a differing managed file) or an old backup was restored | `install.ps1 -Force`, then re-check the key count |
| A console window still flashes per hook | rendered interpreter is `python.exe` — no sibling `pythonw.exe`, or `-HookPython python` | check `install-state.json` → `hook_python_resolved`; pass `-HookPython pythonw` on a full Python install |
| Every event logged twice | VS Code was not reloaded, so the host still holds the old hooks file | `Developer: Reload Window` |
| `llm-provider-missing` in `flush-worker.log` | the selected transport's SDK is absent from the stack venv | `pip install anthropic` (Anthropic route) or `pip install boto3` (SigV4) |
| `llm-auth` | 401/403 from the endpoint — bad or missing `x-api-key` | fix the key; this class is **not** retried repeatedly by design |
| `config: llm.allow_cloud_egress is false but base_url host is …` | remote `base_url` without the opt-in flag | set `"allow_cloud_egress": true` in the `llm` block |
| `ModuleNotFoundError: No module named 'memory_core'` from `doctor` | build from before 2026-12-10 (gap G3, now fixed) | update the repo; as a workaround put **both** `adapter` and `adapter\core` on `PYTHONPATH` |
| Registry shows `missing-transcript` | none of the four transcript locations matched | confirm the session's transcript exists; add its root to `transcript_search_roots` |

Full defect history (D1–D14) with reproduction commands:
[Installation-Findings.md](./Installation-Findings.md).
