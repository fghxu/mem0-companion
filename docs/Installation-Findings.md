# Installation findings — `scripts\install.ps1` verified against this PC

**Date:** 2026-12-08
**Scope:** Verification only. `install.ps1` was **not executed**; no tracked file was
modified by the probes. Every defect below was reproduced with a read-only command.
**Verdict:** `.\scripts\install.ps1` **will not run correctly on this PC as written.**
It aborts at the pre-flight step, and two of the artifacts it *would* register are
broken at runtime.

Related: [Installation.md](./Installation.md) (the install doc), DESIGN §17.

---

## 1. What is correct (paths / settings match this PC)

| Item | Value on this PC | Result |
|---|---|---|
| `-Mem0Install` default | `C:\git\ad-hoc\mem0-install` | exists |
| Stack venv (`$VenvPy`) | `C:\git\ad-hoc\mem0-install\.venv\Scripts\python.exe` (3.11.15) | exists; `fastembed` + `mem0` import OK |
| Repo venv | `C:\git\mem0-companion\.venv\Scripts\python.exe` (3.11.15) | exists; has `pytest 9.2.0`, lacks `fastembed` |
| `adapter\mem0_adapter\dispatcher.py` | present | runs via direct path, exit 0 |
| `scripts\sync_core.py` | present | `--check` → `OK (adapter\core matches upstream C:\git\github\mem0-oss)` |
| `scripts\run_conformance.py` | present | hardcodes the **repo** venv (line 30) |
| `%USERPROFILE%\.copilot\hooks` | present (only `pre-tool-hook.json`) | no `mem0-adapter.json` yet → no overwrite conflict |
| `%APPDATA%\Code\User\mcp.json` | present (`mineru-local`, `mem0-local`) | writable; `mem0-local` must stay untouched |
| `-DataDir` default | `%USERPROFILE%\.mem0\vscode-copilot-plugin` | exists, no `config.json` yet |
| Qdrant `127.0.0.1:6333/healthz` | **UP** | pre-flight `qdrant=true` |
| LLM `127.0.0.1:3030/v1/models` | **DOWN** | pre-flight `llm=false` (KICKOFF forbids starting the LLM unattended) |

---

## 2. Defects

### D1 — Wrong interpreter for `-m mem0_adapter.*` (fatal, first blocker)
`install.ps1:21` sets `$VenvPy` to the **stack** venv, and lines 43/50/53/58/70 invoke
`-m mem0_adapter.install`. The stack venv has no `mem0_adapter` on its path and the
script never sets `PYTHONPATH`.

```
C:\git\ad-hoc\mem0-install\.venv\Scripts\python.exe: Error while finding module
specification for 'mem0_adapter.install' (ModuleNotFoundError: No module named 'mem0_adapter')
exit=1
```
`Invoke-Adapter` throws on `exit != 0` → install dies at step 2.

Note: the stack venv is the *intended* runtime (DESIGN §5/§16, ADR-010 "single shared
venv"; `config.py` resolves `python_exe` to `<mem0_install>\.venv\Scripts\python.exe`).
The bug is the **missing import path**, not the choice of venv. The repo venv is a test
runtime only (it has `pytest`; the stack venv has no `pytest`/`pip`) and cannot itself run
the adapter's heavy path (`import fastembed` → `ModuleNotFoundError`) because it reaches
the stack through `local_swap._inject_stack_path`.

### D2 — Pre-flight venv probe can never pass (`install.ps1:41`)
`& $VenvPy -c "import mem0_local"` fails: `mem0_local.py` lives at the stack **root**
(`C:\git\ad-hoc\mem0-install\mem0_local.py`), not in the venv's `site-packages`.

```
ModuleNotFoundError: No module named 'mem0_local'
```
So `$venvOk = $false`, which alone fails pre-flight. It passes when the probe's cwd is
the stack root (`cd C:\git\ad-hoc\mem0-install; python -c "import mem0_local"` → OK).

### D3 — Adapter output is never parsed as JSON (fatal even after D1/D2)
`Invoke-Adapter` (`install.ps1:26-29`) returns raw stdout, but lines 44 and 54 read
`$pf.ok` / `$render.status` as object properties. Reproduced with a working interpreter:

```
TYPE: Object[]        # array of output lines, not one JSON object
pf.ok => []           # property access on a string array -> $null
(-not pf.ok) => True  # -> Write-Error "Pre-flight failed" + exit 1
```
Fix: collect the whole output and `ConvertFrom-Json` it.

### D4 — A down LLM aborts the install (contradicts the doc)
`install.ps1:43` never passes `--llm-required`, and `install.py:239` defaults it to
`"true"` (`pre_flight(..., llm_required=True)`, `install.py:159`). With the LLM down,
`pre_flight` returns `ok=false` → exit 1.

[Installation.md](./Installation.md) step 2 states: *"A down LLM does **not** abort
(extraction is unavailable but recall/capture degrade gracefully)"* — the code supports
that (`llm_required=False`), the driver does not request it. Doc-vs-script contradiction.

Verified working combination:
```
python -m mem0_adapter.install pre-flight --qdrant true --llm false --venv true \
       --hooks-dir true --vendor true --llm-required false
→ {"ok": true, "failed": []}   exit=0
```

### D5 — Registered MCP entry would fail at runtime (`install.ps1:57`)
```powershell
$serverEntry = @{ command = $VenvPy; args = @('-m','mem0_adapter.conversation_mcp') }
```
VS Code would launch the stack venv with `-m mem0_adapter.conversation_mcp` and no
`PYTHONPATH` → the `mem0-companion` server never starts (same cause as D1). The existing
`mem0-local` server is unaffected.

The server itself is healthy when reachable — verified handshake (with `PYTHONPATH` set):
```
{"jsonrpc":"2.0","id":1,"result":{...,"serverInfo":{"name":"mem0-companion","version":"0.1.0"}}}
```

### D6 — `bridge.py` and `conversation_mcp.py` lack the `sys.path` bootstrap
`dispatcher.py:27-31` self-bootstraps (`sys.path.insert` for `adapter\` and
`adapter\core`), so direct-path invocation works with **no** `PYTHONPATH`. The two other
entry points do not, so they fail on their first deferred import:

```
File "...\adapter\mem0_adapter\bridge.py", line 327, in main
    from mem0_adapter.config import load_config
ModuleNotFoundError: No module named 'mem0_adapter'      exit=1
```
Same at `conversation_mcp.py:329`. Consequence: the `-RegisterTask` scheduled task
(`install.ps1:63`, `"$VenvPy" "...\bridge.py"` at logon) would crash on every sign-in.

Verified: with `PYTHONPATH=C:\git\mem0-companion\adapter`, `conversation_mcp.py` answers
the MCP handshake and `bridge.py` starts.

### D7 — `install.py` works by direct path (the cheap fix for D1)
```
python C:\git\mem0-companion\adapter\mem0_adapter\install.py pre-flight ... → exit 0
```
`install.py` imports only stdlib, so direct-path invocation needs no `PYTHONPATH`. The
`-m` form is what requires the path.

### D8 — Smoke gate runs on a different interpreter than the rest of the install
`install.ps1:67` calls `run_conformance.py`, which hardcodes the **repo** venv
(`run_conformance.py:30`, `VENV_PY = ROOT/.venv/Scripts/python.exe`). So the gate passes
in an environment the hooks/MCP/bridge do not use — it cannot catch D1/D5/D6. This is why
the install group was green while the driver is broken.

### D9 — Minor: `-Force` / boolean rendering is fine, but `-WhatIf` shadows a common parameter
`[switch]$WhatIf` is explicitly declared in both `install.ps1:15` and `uninstall.ps1:14`
while the scripts are `[CmdletBinding()]`. It binds correctly (probed: `whatif=True`), so
this is a style note, not a defect. Boolean/switch values reach Python as `True`/`False`,
which `install.py:_bool()` accepts.

---

## 3. Recommended fix set (not applied — verification was the request)

1. **Give every adapter invocation an import path.** Either
   `$env:PYTHONPATH = $Adapter` at the top of `install.ps1` (and `uninstall.ps1`), or use
   direct-path `.py` files for all subcommands (D7). Keep `$VenvPy` = stack venv — that is
   the design runtime (ADR-010).
2. **Fix the venv probe** (`install.ps1:41`): run it with cwd = `$Mem0Install`, or probe
   `import mem0, fastembed` plus a `sys.path`-injected `mem0_local` check.
3. **Parse the JSON**: `Invoke-Adapter` should
   `($out | Out-String) | ConvertFrom-Json` and return the object.
4. **Tolerate LLM-down**: pass `--llm-required false` (or make it a parameter, default
   `false`) so the driver matches Installation.md step 2.
5. **Bootstrap the two entry points**: copy the `dispatcher.py:27-31` `sys.path` block
   into `bridge.py` and `conversation_mcp.py` (module-level, before their deferred
   imports). This also makes the MCP entry and the bridge task work without `PYTHONPATH`.
6. **MCP entry**: `command = $VenvPy`, `args = @('-m','mem0_adapter.conversation_mcp')`
   is fine once (1)/(5) hold; alternatively use the direct path to `conversation_mcp.py`.
7. **Make the smoke gate honest**: run `run_conformance.py` with the stack venv, or add a
   driver-level check that the *registered* MCP command and hooks command actually start.

Suggested order: 5 → 1 → 3 → 4 → 2 → 6 → 7, then re-run this verification and
`run_conformance.py --group install`.

---

## 4. Probe log (read-only commands used)

| Probe | Command shape | Result |
|---|---|---|
| paths exist | `Test-Path` on venvs, scripts, hooks dir, mcp.json, data dir | all True |
| vendor check | stack venv `sync_core.py --check` | OK, exit 0 |
| D1 | stack venv `-m mem0_adapter.install pre-flight …` | ModuleNotFoundError, exit 1 |
| D1 (repo venv) | repo venv `-m mem0_adapter.install …` (no PYTHONPATH) | ModuleNotFoundError |
| D1 (fixed) | stack venv + `PYTHONPATH=adapter` | exit 0 |
| D2 | stack venv `-c "import mem0_local"` | ModuleNotFoundError |
| D2 (fixed) | same, cwd = `C:\git\ad-hoc\mem0-install` | OK, exit 0 |
| D3 | `$pf = <json lines>`; `$pf.ok`; `-not $pf.ok` | `[]` / `True` |
| D4 | `pre-flight … --llm-required false` | `ok=true`, exit 0 |
| D5/D6 | `conversation_mcp.py` direct path, no PYTHONPATH | ModuleNotFoundError at line 329 |
| D5 (fixed) | `conversation_mcp.py` + `PYTHONPATH`, `initialize` over stdin | handshake JSON, serverInfo `mem0-companion 0.1.0` |
| D6 | `bridge.py` direct path, no PYTHONPATH | ModuleNotFoundError at line 327 |
| D7 | `install.py` direct path, stack venv, no PYTHONPATH | `ok=true`, exit 0 |
| hooks render | `render-write --target scratch\pf\hooks.json` | `status=written`; commands use stack venv + `dispatcher.py` |
| hooks runtime | stack venv `dispatcher.py session-start` (fake payload, no PYTHONPATH) | exit 0 |
| deps | stack venv `import fastembed, mem0` / repo venv `import fastembed` | OK / ModuleNotFoundError |
| pytest | stack venv / repo venv | none / `9.2.0` |
| endpoints | `:6333/healthz`, `:3030/v1/models` | UP / DOWN |

Scratch artifacts written during probing: `scratch\pf\` (throwaway, untracked).

---

## 5. Resolution — 2026-12-08 (second pass: fixes applied, install run for real)

A second agent applied the §3 fix set; this pass reviewed that work, found **four more
defects (D10–D13)** that both earlier reviews missed, fixed them, and ran the installer
end-to-end on this PC. **Result: `install.ps1` now completes successfully (exit 0) under
Windows PowerShell 5.1 and pwsh 7, with the LLM down.**

### New defects found in the fix pass

**D10 — `$PSScriptRoot` is empty inside a param *default* under PS 5.1 + `[CmdletBinding()]`**
(fatal at parse time, both scripts). Reproduced:
```
Join-Path : Cannot bind argument to parameter 'Path' because it is an empty string.
```
pwsh 7 is unaffected — which is why the first verification pass (pwsh-shaped probes)
missed it. Fixed: default `''` and resolve in the body, in `install.ps1` and
`uninstall.ps1`.

**D11 — `$args` used as a function parameter name** (fatal, and it masked D1's fix).
`$args` is a PowerShell *automatic variable* and cannot be a parameter name, so
`function Invoke-Adapter($args)` bound **nothing**; `& $VenvPy @args` launched a bare
Python REPL. Visible in the first real run as the interpreter banner mid-install:
```
Python 3.11.15 (main, May 10 2026 ...) on win32
>>>
```
Reproduced in both shells (param-count 0 for an array splat). Fixed: renamed to
`$cmdArgs`. This is why "D1 proven interactively" did not make the script work.

**D12 — PS 5.1 strips double quotes from inline JSON arguments to native commands.**
`--params '{"mem0_install":"C:\\git\\..."}'` arrived as
`{mem0_install:C:\\\\git\\\\...}` → `json.decoder.JSONDecodeError`. pwsh 7 passes the
quotes but needs the *opposite* escaping (`\"`), so **no inline spelling is portable**.
Fixed: JSON now travels through temp files — `install.py` gained `--params-file` /
`--entry-file` (inline forms still accepted), and the writer uses
`[System.IO.File]::WriteAllText` (UTF-8 **without** BOM; PS 5.1's `-Encoding utf8` adds a
BOM that would break `json.loads`). Reader uses `utf-8-sig` to tolerate a hand-written BOM.

**D13 — `register_mcp` wrote into `mcpServers`, but VS Code's user `mcp.json` uses
`servers`** (silent, and the worst of the set). This PC's working `mem0-local` server
lives under `servers`; an entry written under `mcpServers` is never read by VS Code, and
`unregister_mcp` would then fail to remove it. Fixed: `_servers_key()` prefers an existing
`servers`/`mcpServers` map and defaults to `servers` for a new file.

### Fix status

| Finding | Status | Where |
|---|---|---|
| D1 stack venv can't resolve `-m` | fixed | `$env:PYTHONPATH = $Adapter` in both `.ps1` |
| D2 `mem0_local` probe | fixed | probe wrapped in `Push-Location $Mem0Install` |
| D3 JSON never parsed | fixed | `Invoke-AdapterJson` + `ConvertFrom-Json` |
| D4 LLM-down aborts | fixed | `--llm-required $false` on pre-flight |
| D5 MCP entry unrunnable | fixed | entry is now a direct path to `conversation_mcp.py` |
| D6 no bootstrap in bridge/MCP | fixed | `sys.path` bootstrap added to `bridge.py`, `conversation_mcp.py` |
| D7 direct path works | used | basis of the D5/D6 fix |
| D8 gate can't see driver defects | fixed | new step 7b probes dispatcher + MCP handshake on the stack venv with `PYTHONPATH` cleared |
| D9 `-WhatIf` style | no change | probed working |
| D10 `$PSScriptRoot` in param default | fixed | default `''` + body resolution, both scripts |
| D11 `$args` as parameter name | fixed | renamed `$cmdArgs` |
| D12 inline JSON quoting | fixed | `--params-file` / `--entry-file` |
| D13 `mcpServers` vs `servers` | fixed | `_servers_key()` in `install.py` |

### Regression tests added (`tests/unit/test_install.py`)
- `test_ps1_drivers_avoid_51_and_autovar_gotchas` — static lint pinning D10, D11 and
  D12 (no `$PSScriptRoot` in a param default; no `$args` parameter; no inline
  `--params`/`--entry` in the drivers).
- `test_cli_json_args_accept_files` — D12: `--*-file` forms, inline still works, BOM tolerated.
- `test_mcp_registers_into_vscode_servers_key` / `test_mcp_registers_into_mcpServers_when_that_is_present` — D13.

### Post-fix verification (this PC, LLM down)
- `install.ps1 -WhatIf` → exit 0 under **PS 5.1** and **pwsh 7**.
- `install.ps1` (real) → **exit 0**. Wrote `config.json`, `install-state.json`,
  `hooks\mem0-adapter.json` (2,769 B), added `mem0-companion` under `servers` in
  `mcp.json` (with `.mem0-companion.bak`); `mineru-local` and `mem0-local` untouched.
- Step 7b probes: dispatcher `session-start` exit 0 and MCP handshake returns
  `mem0-companion 0.1.0`, both on the stack venv with `PYTHONPATH` cleared.
- Installed MCP entry launched from the registered strings answers `initialize` and
  `tools/list` (`conversation_search`, …).
- Smoke gate inside the run: `install` group `ok=true` (no-cloud audit, vendor drift,
  pytest 16 passed).

---

## 2026-12-09 (second PC): D14 — the installer was welded to *this* PC's stack layout

Found when installing on a second machine. Its stack (`CopilotMemory`) failed pre-flight with
`ModuleNotFoundError: No module named 'mem0_local'`, and reported that the gateway is
configured in code + Windows Credential Manager rather than in a `.env`.

**Root cause — and the diagnosis the target machine's agent made was wrong.** It concluded the
machine "has not downloaded the official mem0 source code". Verified against the upstream fork
at the pinned commit `cae3d8cd` (`git ls-files`) *and* the installed `mem0` package
(`mem0.client`, `configs`, `memory`, …): **neither `mem0_local.py` nor `mem0_mcp.py` exists in
mem0.** Both are hand-written bootstraps that whoever set up a local stack wrote for that
machine. `mem0_local.get_memory` was never a mem0 API — our `local_swap.py` imported that one
filename unconditionally, so the adapter only ever worked against this PC's stack.

| # | Defect | Fix |
|---|---|---|
| D14 | `local_swap` hard-codes `import mem0_local`; `recall.load_topology` hard-crashes when the stack has no `config.json` | `mem0_factory` config key (`module:function`, default `mem0_local:get_memory`) + `parse_factory_spec`/`resolve_factory`; `stack_topology` overrides + tolerant layered `load_topology`; installer auto-detects via `scan-stack`/`probe-stack` and `-Mem0Factory` |

Two PowerShell gotchas surfaced while verifying the fix (both in `install.ps1`, both silent):

- **PS 5.1 drops empty-string arguments to native commands.** `--factory ''` never reached
  argparse, which then exited 2 on a missing value. Fixed by adding an argument-free
  `scan-stack` subcommand instead of relying on a default.
- **`@($obj).prop` member-enumerates *outside* the array wrap.** A single scan hit came back as
  a bare string, so `$cands[0]` was the character `'m'` and the installer probed a module named
  `m`. Fixed to `@(($scan | ConvertFrom-Json).candidates)`.

### Verification (this PC, LLM up)
- `tests/unit/test_stack_factory.py` — 18 new tests (spec parsing, factory resolution incl.
  missing module/attribute/non-callable, scan excluding nested + broken files, probe
  ok/failure/empty, 4 topology-layering cases, config + env wiring). Full unit suite green.
- `scan-stack` against the real stack → `["mem0_local:get_memory"]`; `probe-stack` with that
  factory → `ok: true`.
- `install.ps1 -WhatIf` → exit 0 under **PS 5.1** and **pwsh 7**, printing
  `Detected mem0 factory: mem0_local:get_memory`.
- Live: `local_swap.memory(cfg)` returns a `Memory`, and `Searcher.search()` returns hits —
  i.e. the new resolution path works against the real stack, not just fakes.

### On the second PC
`install.ps1 -Mem0Install <path to CopilotMemory>` auto-detects `mem0_mcp:build_memory`
(or pass it explicitly with `-Mem0Factory`). Because that stack has no `config.json`, add
`stack_topology` to the adapter's `config.json` to point recall at the right Qdrant
collection/dims. No mem0 repo clone is needed at runtime either way (see User-Manual §9).

---

## 2026-12-09 (same day): D15–D17 — three more machine-specific hardcodes

Writing the second-machine instructions surfaced three further places where the installer
assumed the original dev PC. Each was a hard failure with no documented workaround, i.e. a
target machine could not have completed the install even with D14 fixed.

| # | Defect | Fix |
|---|---|---|
| D15 | The vendor-drift gate required the fork clone at the hard-coded `C:\git\github\mem0-oss`. `sync_core.py` accepted `--upstream` but neither `install.ps1` nor `run_conformance.py` exposed it, so a machine storing the clone elsewhere could not install at all | New `-Mem0Upstream` parameter, forwarded to `sync_core.py --check` **and** to `run_conformance.py --upstream` (new flag) so both vendor checks use the same clone |
| D16 | MCP registration was hard-wired to VS Code's `%APPDATA%\Code\User\mcp.json`. The target machine's servers live in `~/.copilot/mcp-config.json` (Copilot **CLI**) — the entry would have been written to a file that machine's host never reads | New `-McpJson` on `install.ps1` and `uninstall.ps1` (must match at uninstall). The `servers`/`mcpServers` key is still auto-detected |
| D17 | A missing repo `.venv` (pytest) was only discovered at step 8 — *after* config, hooks and the MCP entry were written, leaving a half-installed machine | Existence check moved to step 1b with the exact `py -3.11 -m venv .venv ; pip install pytest` command; the smoke gate now invokes the repo interpreter directly instead of relying on `Invoke-Adapter`'s stack-venv binding |

Also fixed while documenting the upgrade path: **`write_config` clobbered hand-added keys.**
It wrote only the installer's own params, so a `stack_topology` block added for a
code-configured stack — or any tuned knob — was silently erased by the next `install.ps1`
run. It now merges into the existing file (params win on conflict, a corrupt file falls back
to params only). Two tests added.

### Verification
- `tests/unit/test_install.py` — 18 tests green, including the two new merge cases
  (`test_write_config_preserves_hand_added_keys`, `test_write_config_survives_corrupt_existing_file`);
  TC-INS-06 doc-lint passes with the two new parameter headings in place.
- `install.ps1 -WhatIf -Mem0Upstream <good> -McpJson <alt>` → exit 0 (PS 5.1);
  `-Mem0Upstream C:\nope\mem0` → exit 1 with `upstream source dir not found`, before writes.
- `run_conformance.py --group install --upstream <path>` → `ok: true`.
- `uninstall.ps1 -WhatIf -McpJson <alt>` → exit 0.
- **Real** `install.ps1` on this PC → exit 0, and a hand-added `top_k: 7` in `config.json`
  **survived** the run (D17/merge proven against the live install, not just fakes). Test key
  removed afterwards; `dispatcher.py session-start` still exits 0.

---

## 2026-12-13 (provenance-integrity host run): D18 — D6 regressed for `memory_core`

**Symptom in the live host.** Every `mem0-companion` tool that touches the evidence
store or the repo lookup failed in VS Code:

```
Conversation tool failed: No module named 'memory_core'
```

`memory_add`, `memory_search` with a `cwd`, and anything else reaching
`ConversationContext.repo_for()` / `session_context._open_evidence_store()` was
affected. `conversation_search`/`conversation_list`/`memory_sources` still worked,
which made it look like a data problem rather than an import problem.

**Root cause.** D6 was fixed by adding a bootstrap to `conversation_mcp.py`, but it
added only `adapter\` — not `adapter\core`:

```python
for _p in (_HERE.parent,):          # <- core missing
```

`mem0_adapter` therefore imported fine, and so did everything that imports only
stdlib or sibling modules. `memory_core` lives in `adapter\core\`, so it failed on
first use. `dispatcher.py`, `autoschedule.py` and `handoff.py` all use the correct
two-entry form (`_HERE.parent, _HERE.parent / "core"`); the MCP server was the
odd one out.

**Why the suite missed it.** Every test module that needs `memory_core` puts
`adapter\core` on `sys.path` itself (`test_conversation_mcp.py:15-17`), so the
in-process tests ran with the path the *test* provided, not the one the *server*
provides. A green suite said nothing about the launch path VS Code actually uses.

**Fix.** `conversation_mcp.py` now bootstraps `(_HERE.parent, _HERE.parent / "core")`
(`283a972`).

**Regression guard.** `tests/unit/test_conversation_mcp_bootstrap.py` launches the
server as a subprocess with `PYTHONPATH` removed from the environment — the only
shape that reproduces the host:

| Test | Guard |
|---|---|
| TC-PI-60 | `initialize` + `tools/list` answer with no `PYTHONPATH` |
| TC-PI-61 | `memory_search` with a `cwd` does not fail on `memory_core` |
| TC-PI-62 | `memory_add` with a `cwd` does not fail on `memory_core` |

Both were confirmed red against the unfixed server before the fix landed.

**Lesson for future entry points.** Any new `python <path>\file.py` entry point needs
its own bootstrap, and needs a subprocess test with a scrubbed environment. An
in-process test can never prove the launch path.

**Related, same run (D19).** `memory_sources` reported every tombstone as
"tombstoned by dedupe" and ignored the stored `reason`, so a user `memory_delete`
read as a dedupe merge. Fixed to report the reason (TC-PI-53b). Also host-only: the
unit test asserted only `"tombstoned" in msg`, so the wrong reason passed.
