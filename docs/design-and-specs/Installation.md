# Installation — Mem0 VS Code Copilot Adapter

One command per machine. `scripts\install.ps1` reuses the machine's **existing mem0 stack
venv** (no dependency duplication; the embedder stays in sync automatically). It writes the
hook file, the data dir + config, the MCP registration, an optional bridge task, then runs a
smoke gate. `scripts\uninstall.ps1` removes exactly what install wrote and never touches
your data dir unless you pass `-PurgeData`.

> **2026-12-12 — universal-memory upgrade in progress (revision 3 after reviews).**
> Phase 0 changes `search_scope` only; it does **not** change `user_id` and does
> **not** rewrite memories. Identity unification is an optional Phase 2. Follow
> [UNIVERSAL-MEMORY-DESIGN.md](./UNIVERSAL-MEMORY-DESIGN.md) §13 for the scope-fix
> runbook and §10 for per-harness files. Do not run the identity migration as
> part of the scope fix.

**Local by default:** Qdrant at `127.0.0.1:6333` and the LLM at `127.0.0.1:3030/v1`.
There is **no cloud Mem0 and no telemetry, ever** (enforced by static and runtime audits).
The one optional remote dependency is the **extraction LLM**: on a company PC it may point at an
approved AWS Bedrock endpoint instead of the local one — see
[LLM provider (extraction)](#llm-provider-extraction). Embeddings, recall, the archive and the
provenance registry stay local in every mode.

> **Installing on a machine that is not the original dev PC?** Read
> [Fresh-machine pre-flight checklist](#fresh-machine-pre-flight-checklist) below **before** you
> run anything. Several things differ between machines and most of them abort the install with a
> confusing error.
>
> **Upgrading an install made before 2026-12-09?** Follow
> [Installation-Patch-2026-12-09.md](./Installation-Patch-2026-12-09.md) first: it re-renders the
> hooks file (one camelCase key per event, `pythonw.exe` on Windows) and merges the new config keys.
> The two later fixes (`docs\design-and-specs\handoff-2026-12-10\FIX-*.md`) change code only — no re-render needed.

## Regular-user fresh-PC installers

`scripts\install-mem0-stack.ps1` installs the Mem0 Python environment and standalone Qdrant under `%USERPROFILE%\.mem0\mem0-oss` by default. It requires Python 3.11.x, installs the locked hash-verified dependencies, verifies the Qdrant archive SHA-256, and initializes the local dense and BM25 embedding models in the stack's `models\fastembed` cache. It does not clone `mem0-oss`. The stack layout is `.venv`, `bin\qdrant.exe`, `qdrant-config.yaml`, and `data\qdrant-server`.

`scripts\install-mem0-companion.ps1` then invokes `install.ps1` with `-SkipVendorCheck`, the selected stack path, and `mem0_local:get_memory`. It creates the repository test environment and hooks directory when needed. Both scripts support `-WhatIf`; neither script writes an API key. The extraction LLM is expected at `http://127.0.0.1:3030/v1` by default. For an online OpenAI-compatible LLM, set `MEM0_LLM_API_KEY` in the user environment and pass `-LlmBaseUrl`, `-LlmModel`, and `-AllowCloudEgress` to the companion installer. Pass `-InstallVsCode` to install VS Code with winget when it is missing.

## Prerequisites

> The **installer is Windows-only** (`install.ps1` / `uninstall.ps1`, `\.venv\Scripts\` layout).
> The Python package itself is OS-portable, but a POSIX install is a manual, out-of-scope path.

1. **The mem0 local stack installed and running**, with its own `.venv`:
   - Qdrant healthy on `127.0.0.1:6333` (`GET /healthz` → `healthz check passed`).
     Required, and the port is **hard-coded in the pre-flight probe** — a stack on another
     host/port aborts the install here.
   - An OpenAI-compatible LLM on `127.0.0.1:3030/v1`. **Optional** — with it down, fact
     extraction is unavailable but recall, archive and the MCP tools all still work. The probe is
     tolerant, so a machine that extracts with Bedrock instead can leave `:3030` off.
   - A **memory factory**: a zero-argument function in the stack folder that returns a
     configured mem0 `Memory`. See [`-Mem0Factory`](#-mem0factory) — this file is *not*
     part of mem0 and its name differs per machine.
   - The stack venv must be able to import the runtime it is built from:
     ```powershell
     & '<stack>\.venv\Scripts\python.exe' -c "import mem0, qdrant_client, fastembed, openai, mcp; print('ok')"
     ```
     Add `anthropic` (Anthropic Messages route) or `boto3` (SigV4 route) **only** if that machine
     extracts through Bedrock — see [LLM provider (extraction)](#llm-provider-extraction).
2. **This repo checked out**, plus a repo virtualenv **at exactly `<repo>\.venv`** containing
   `pytest` (the smoke gate runs it; the stack venv deliberately has none):
   ```powershell
   cd C:\path\to\mem0-companion
   py -3.11 -m venv .venv          # use `python -m venv` if the py launcher is absent
   .\.venv\Scripts\pip install pytest
   ```
   `install.ps1` refuses to start if `<repo>\.venv\Scripts\python.exe` is missing.
3. **Developer vendor check only:** `git` on PATH and a real clone of the upstream mem0 fork — the
   `fghxu/mem0` repository, **not** `mem0-companion`. It is used only by the vendor-drift gate, never
   at runtime. Regular-user installations using `-SkipVendorCheck` or `install-mem0-companion.ps1`
   do not need Git or this clone. For developer mode, the clone must be at the pinned commit and
   contain `.git`; see [`-Mem0Upstream`](#-mem0upstream).
4. **The hooks directory exists**: `%USERPROFILE%\.copilot\hooks`. The pre-flight checks it and
   aborts if it is missing — on a machine where Copilot has never used hooks it will not exist yet:
   ```powershell
   New-Item -ItemType Directory -Force "$env:USERPROFILE\.copilot\hooks" | Out-Null
   ```
5. Windows PowerShell 5.1 or pwsh 7. Corporate policy may block unsigned scripts; run the driver
   explicitly in that case:
   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\install.ps1 -WhatIf
   ```

## Run

> The defaults point at the **dev PC** (`-Mem0Install C:\git\ad-hoc\mem0-install`,
> `-Mem0Upstream C:\git\github\mem0-oss`). On any other machine pass your own values — see the
> [checklist](#fresh-machine-pre-flight-checklist) and the parameterized block under
> [Recommended first run](#recommended-first-run-on-a-new-machine).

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

Pass it explicitly when `%USERPROFILE%` is redirected or read-only (OneDrive folder redirection,
roaming profiles, a locked-down company image). It may live outside the repo and the stack.

### -Mem0Install

Path to the existing mem0 stack (its `.venv\Scripts\python.exe` is the runtime for the
hooks, dispatcher, MCP server, and bridge). Default: `C:\git\ad-hoc\mem0-install` — **this
is the original dev PC's path; almost every other machine must override it.**

Verify it before installing (the installer aborts if this interpreter cannot import the factory):

```powershell
Test-Path '<stack>\.venv\Scripts\python.exe'          # must be True
Test-Path '<stack>\.venv\Scripts\pythonw.exe'         # expected on Windows; hooks use it
```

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

Path to a clone of the **upstream mem0 repository** — the user's fork `fghxu/mem0`, **not** this
product repo (`mem0-companion`, which is installed from wherever you cloned it; see `-InstallRoot`).
The vendor pipeline reads `integrations\agent-plugin-core\python\*.py` from it (6 files) and copies
them, patched, into `adapter\core\`. Default: `C:\git\github\mem0-oss` — a dev-PC convenience only.

**The location is free.** Any folder on any drive works, as long as you pass it with `-Mem0Upstream`
and it contains the subpath above. Nothing at runtime reads this path — the adapter uses only the
vendored copy committed in this repo; the clone is opened read-only by the install-time check and by
`run_conformance.py --group install`.

**It must be a real git clone at the pinned commit.** `.sync-manifest.json` in the vendored tree
records commit `cae3d8cd` plus per-file hashes; the check rebuilds the tree from the clone and
byte-compares it **manifest included**, and the manifest's commit comes from `git rev-parse HEAD`.
So a folder copied **without `.git`** — or a machine **without `git` on PATH** — produces
`"commit": "unknown"` and the install stops with:

```text
.sync-manifest.json: differs from pipeline output (drift)
```

Get the clone one of two ways:

```powershell
# network + git available (https avoids SSH keys on a locked-down PC)
git clone https://github.com/fghxu/mem0 D:\src\mem0-oss
git -C D:\src\mem0-oss checkout cae3d8cd

# no network: copy the whole folder from a machine that already has it, .git included
robocopy \\dev-pc\share\mem0-oss D:\src\mem0-oss /E
```

If the clone is at a **different** commit, do not fake it: re-vendor deliberately and review the
diff, because this rewrites `adapter\core\`:

```powershell
python .\scripts\sync_core.py --upstream D:\src\mem0-oss    # rewrites adapter\core + manifest
python .\scripts\sync_core.py --check --upstream D:\src\mem0-oss
```

The gate exists to prove the vendored core still matches upstream and that the cloud-neutralising
patches still apply. Regular-user installations can use `-SkipVendorCheck` to use the vendored
core without a Git clone; this skips only the upstream comparison, not the no-cloud audit or
runtime pre-flight checks. Developers should leave the switch off.

Used **only** by that gate (step 1); nothing at runtime reads this path.

### -SkipVendorCheck

Switch. Skip the upstream mem0-oss clone and vendor-drift comparison, using the already-vendored
`adapter/core` instead. The no-cloud audit, Qdrant/venv/hooks pre-flight checks, and installer
tests still run. The default is off, preserving the developer drift check.

### -LlmBaseUrl

Optional OpenAI-compatible extraction LLM endpoint. Leave empty to use the stack's configured endpoint. A non-loopback URL requires `-AllowCloudEgress`.

### -LlmModel

Optional model name for `-LlmBaseUrl`. Leave empty to use the stack's configured model.

### -AllowCloudEgress

Switch. Explicitly permits extraction requests to a non-loopback LLM. The API key must come from the `MEM0_LLM_API_KEY` user environment variable; it is never written by the installer.

### -HooksFile

Optional override for the vscode/copilot-cli hooks file. Leave empty (the default)
to use the per-harness target resolved by `install.py harness-targets`
(`%USERPROFILE%\.copilot\hooks\mem0-adapter.json`).

### -Harness

Which host(s) to install for: `vscode` (default), `copilot-cli`, `claude-code`,
`codex`, or `all`. Each harness writes its own managed files (DESIGN §10.2):

| Harness | Hooks | MCP | Data dir |
|---|---|---|---|
| `vscode` | `%USERPROFILE%\.copilot\hooks\mem0-adapter.json` | `%APPDATA%\Code\User\mcp.json` | `.mem0\vscode-copilot-plugin` |
| `copilot-cli` | same hooks file | `%USERPROFILE%\.copilot\mcp-config.json` | same as `vscode` |
| `claude-code` | managed `hooks` block merged into `%USERPROFILE%\.claude\settings.json` | `%USERPROFILE%\.claude.json` (`mcpServers`) | `.mem0\claude-code-plugin` |
| `codex` | `notify` key in `%USERPROFILE%\.codex\config.toml` | `[mcp_servers.mem0-companion]` in the same file | `.mem0\codex-plugin` |

`all` installs every harness (the shared hooks file is written once). Preflight
probes the harness binary (`claude --version`, `codex --version`); a missing
binary skips that harness unless `-Force`, and a foreign mem0 capture engine
registered for the harness produces a warning (DESIGN §9.6/§10.4). Claude Code
capture is full-transcript via hooks; Codex capture is message-only (the
`notify` payload carries just the turn's two messages).

### -UpgradeScope

Switch (no value). Applies the scope upgrade policy from DESIGN §3 to each
selected harness's `config.json`: a legacy installer-default
`"search_scope": "repo"` (no `search_scope_source`) becomes `"global"` with a
timestamped backup of the config file. A `repo`/`dir`/`mine` value marked
`"search_scope_source": "user"`, or an explicit `dir`/`mine`, is preserved.
`user_id` is never touched. Without this switch the installer never changes
`search_scope`.

### -SingleSurface

`remove` (default), `allowlist`, or `keep`. Provenance integrity makes
`mem0-companion` the **only** agent-facing memory surface, because a second writer
creates memories with no session provenance. The policy is applied to every
effective MCP file in the same edit that registers `mem0-companion`:

| Value | Effect on `mem0-local` |
|---|---|
| `remove` (default) | The entry is deleted. The file is backed up to `<path>.bak-<UTC>` and the backup path is printed. Companion CRUD (`memory_list` / `memory_update` / `memory_delete`) covers what `mem0-local` used to do, with provenance. |
| `allowlist` | Its `tools` become `list_memories`, `update_memory`, `delete_memory` — reads and edits stay, create and search go. Every other key and server is untouched, and the operation is idempotent. Use this to keep the old server's read tools during a transition. |
| `keep` | Nothing; `mem0-local` stays fully enabled. Only for debugging. |

`mem0-local` is never deleted by `allowlist`/`keep`, and uninstall only re-enables
its write tools when they are exactly the allowlist we wrote. Under `remove`,
uninstall deletes only the `mem0-companion` entry and prints the backup path
(`<path>.bak-<UTC>`) so you can restore the `mem0-local` entry yourself — the
installer never guesses a server definition back into your config.

### -McpJson

Which MCP config file to register `mem0-companion` in. **Leave empty to resolve the
effective file(s)** (PI-1.6): every candidate that already contains
`mem0-companion`, otherwise every candidate that exists, otherwise the harness
default. For **VS Code** the candidates are
`%USERPROFILE%\.copilot\mcp-config.json` and `%APPDATA%\Code\User\mcp.json`; for the
**Copilot CLI** only the first applies. The resolved paths and the reason
(`existing-server` / `existing-file` / `default`) are printed, and **every**
effective file is written. Pass it only to override the resolution:

```powershell
.\scripts\install.ps1 -McpJson "$env:USERPROFILE\.copilot\mcp-config.json"
```

Pass the same value to `uninstall.ps1 -McpJson` or the entry will not be removed. The
server-map key is detected from the file (`servers` vs `mcpServers`), and a
`.mem0-companion.bak` backup is written. **The file and its parent folder are created if they do
not exist**, so a machine that has never configured an MCP server works without preparation.

### -HookCoverage

Which Copilot hook events to wire: `full`, `medium` (default), or `minimum`. Rendered
from `adapter\hooks\hooks.json.template` into
`%USERPROFILE%\.copilot\hooks\mem0-adapter.json` — **exactly one camelCase key per event**
(`sessionStart`, `userPromptSubmitted`, `agentStop`, `preCompact`, `sessionEnd`, plus the `full` extras).
Registering the PascalCase spelling as well makes the harness fire every event **twice**, which is
why it is never rendered: 2 keys for `minimum`, 5 for `medium`, 8 for `full`. `medium` includes
`sessionEnd` and the `agentStop`/`sessionEnd` hooks get a 6 s timeout so the synchronous
archive + index pass can finish (PI-3.9). The dispatcher still *tolerates* PascalCase payloads
(older transcripts, fixtures) but never registers them.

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

### -SourceAgent

String (default `vscode-copilot`). The harness identity stamped on live-captured
sessions (`provenance.sessions.source_agent`) and surfaced by `memory_sources`, so a
memory can be traced back to the harness that produced it. Rarely changed; the value is
written into `config.json` as `source_agent`. Backfill keeps the parser-derived identity
and ignores this key.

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

0. **Before anything is written** it refuses to continue unless: the repo venv exists
   (`<repo>\.venv`), the fork clone passes the vendor check unless `-SkipVendorCheck` is supplied,
   Qdrant answers on `127.0.0.1:6333`, and `%USERPROFILE%\.copilot\hooks` exists. Those are the
   failures a fresh machine hits first — see the checklist below.
1. Vendor drift check (`sync_core.py --check --upstream <Mem0Upstream>`) — fails loudly
   before writing unless `-SkipVendorCheck` is supplied. Also fails early, before any writes, if
   the repo `.venv` is missing.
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
7. Smoke gate: `run_conformance.py --group install` (no-cloud audit, vendor drift unless
   `-SkipVendorCheck` is supplied, `tests/unit/test_install.py`) — run with the **repo** venv.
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

`auto` detects the dialect from `base_url` with the same rules as the reference Anthropic client
used on the dev PC (`LlmReview.ps1`; the rules are restated in DESIGN §22.4, so the script itself
is not needed here):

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

## Fresh-machine pre-flight checklist

Every row is a **hard requirement of the installer**; the first four abort the run *before* anything
is written. Run this on the target PC and fix any ✗ before touching `install.ps1`.

| # | Requirement | Verify with | If it fails |
|---|---|---|---|
| 1 | Windows + PowerShell 5.1/7 | `$PSVersionTable.PSVersion` | the installer is Windows-only |
| 2 | `git` on PATH (developer vendor check only) | `git --version` | not required with `-SkipVendorCheck`; otherwise install Git for Windows |
| 3 | Repo venv at **`<repo>\.venv`** with pytest | `Test-Path .\.venv\Scripts\pytest.exe` | `py -3.11 -m venv .venv ; .\.venv\Scripts\pip install pytest` |
| 4 | Fork clone at commit **`cae3d8cd`, `.git` included** (developer vendor check only) | `git -C D:\src\mem0-oss rev-parse HEAD` | not required with `-SkipVendorCheck`; otherwise see [`-Mem0Upstream`](#-mem0upstream) |
| 5 | Hooks dir exists | `Test-Path "$env:USERPROFILE\.copilot\hooks"` | `New-Item -ItemType Directory -Force "$env:USERPROFILE\.copilot\hooks"` |
| 6 | Stack venv imports the runtime | `& '<stack>\.venv\Scripts\python.exe' -c "import mem0, qdrant_client, fastembed, openai, mcp; print('ok')"` | fix the stack; add `anthropic`/`boto3` only for Bedrock |
| 7 | Qdrant on **127.0.0.1:6333** (hard-coded) | `(Invoke-WebRequest http://127.0.0.1:6333/healthz -UseBasicParsing).Content` | a stack on another host/port must be exposed on 6333 first |
| 8 | Extraction LLM (optional) | `(Invoke-WebRequest http://127.0.0.1:3030/v1/models -UseBasicParsing).StatusCode` | install still succeeds; capture queues until a local LLM or Bedrock is configured |

## Installing on a second machine

The adapter is machine-agnostic **by configuration**, not by assumption. The four things that most
often differ are below; the checklist above covers the rest.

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
# once per machine (regular-user path; no mem0-oss clone)
.\scripts\install-mem0-stack.ps1
.\scripts\install-mem0-companion.ps1 -WhatIf
.\scripts\install-mem0-companion.ps1

# Developer path with an existing stack and upstream clone:
# .\scripts\install.ps1 -WhatIf `
#     -Mem0Install  D:\stacks\CopilotMemory `
#     -Mem0Upstream D:\src\mem0-oss `
#     -McpJson      "$env:USERPROFILE\.copilot\mcp-config.json"
# The regular-user wrapper passes mem0_local:get_memory explicitly.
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
$env:PYTHONPATH = '<repo>\adapter'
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

### -Harness

Must match the `-Harness` used at install time (or `all` to clean every harness).
Removes only that harness's managed entries: the vscode/copilot-cli hooks file and
MCP entry, the Claude Code `settings.json` managed block (foreign hooks preserved)
plus its `.claude.json` server, or the marked `notify`/`[mcp_servers.mem0-companion]`
lines in `%USERPROFILE%\.codex\config.toml` (DESIGN §10.5).

### -McpJson

MCP registration to clean up. Must match the `-McpJson` used at install time:
`%APPDATA%\Code\User\mcp.json` (VS Code, the default) or
`%USERPROFILE%\.copilot\mcp-config.json` (Copilot CLI). Only the `mem0-companion`
server is removed; sibling servers are preserved and a `.bak` is written. Ignored
for `claude-code`/`codex`, whose MCP files are resolved from `-Harness`.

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
| `.sync-manifest.json: differs from pipeline output (drift)` | the fork clone is missing `.git`/`git`, or is at a different commit than `cae3d8cd` | clone at the pinned commit with `.git`, or re-vendor deliberately (`sync_core.py --upstream …`) and review the diff |
| Pre-flight fails on `hooks_dir` | `%USERPROFILE%\.copilot\hooks` does not exist yet (fresh machine) | `New-Item -ItemType Directory -Force "$env:USERPROFILE\.copilot\hooks"` |
| Pre-flight fails on `qdrant` although Qdrant runs | it is not on `127.0.0.1:6333` — the probe is hard-coded | expose/forward port 6333, or move the stack |
| `Multiple mem0 factory candidates found` | the stack root has more than one `get_memory`/`build_memory`/`make_memory`/`get_mem0` definition | re-run with `-Mem0Factory <module:function>` |
| `Mem0Factory … is not callable with no arguments` / pre-flight `venv_import` | the factory needs parameters, or the stack venv lacks a dependency | wrap it in a zero-argument function in the stack root, or install the missing package |
| MCP tools missing but the file has the entry | the `mcp` package is absent from the stack venv | `& '<stack>\.venv\Scripts\python.exe' -m pip install "mcp>=1.9,<2"` |
| Everything worked, then stopped after moving folders | the hooks file and MCP entry contain **absolute paths** to the repo, the dispatcher and the stack interpreter | re-run `install.ps1 -Force` from the new location (and pass the same `-McpJson`) |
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
