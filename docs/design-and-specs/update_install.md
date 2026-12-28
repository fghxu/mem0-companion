# Patch install log — 2026-12-09 patch applied 2026-12-10

Command-by-command transcript of the live update of **this PC's** installation, per
[Installation-Patch-2026-12-09.md](./Installation-Patch-2026-12-09.md). Every command actually issued
is recorded with its **real** output (not the expected value), so the update can be traced, audited,
rolled back, or troubleshot.

| | |
|---|---|
| **Machine** | this PC, Windows, PowerShell 5.1 (`powershell`) unless noted |
| **Repo** | `C:\git\mem0-companion` |
| **From** | v1 install (hooks file with 8 keys / both spellings, `python.exe`) |
| **To** | `b5b52c6` (batches A–J, handoff-2026-12-09 conformance) |
| **Started** | 2026-12-10 (local) |
| **Operator** | Copilot SDK agent in VS Code; key decisions confirmed with the user (see below) |

## Decisions, and who made them

| # | Decision | Decided by | Reason |
|---|---|---|---|
| 1 | **No `git push`** of the 10 unpushed commits | **user** ("no") | The patch doc's `git pull --ff-only` is a no-op here because the repo is *already* at `b5b52c6` locally and 10 commits **ahead** of `origin/master`. Pushing later is what makes the doc work on the target PC. |
| 2 | **Skip patch §4 (Bedrock)** on this PC | **user** — "the bedrock is only for target PC (actually the target PC can use either 3030 and bedrock), this PC only uses 3030. make sure the installation.md covers the instructions about how to use bedrock" | Staying on `:3030` keeps `llm.allow_cloud_egress` false (fail-closed). The Bedrock instructions were written into `docs\Installation.md` instead — see §J. |
| 3 | Log location `docs\update_install.md` | **user** | Chosen from the offered options. |
| 4 | **Install first, docs after; the user commits** | **user** — "install first, make sure you record each command and response into the md file… so install now, and update the docs after. i will manually commit the files" | Nothing is committed or pushed by this session. |
| 5 | Ran `install.ps1 -Force` | installer contract | Required: the managed hooks file exists with different content (8 keys → 4). Without `-Force` the installer refuses by design. |

## Rollback pointers

Rollback is patch doc §5. The backups this run created are named in §B below. The data dir
(`~\.mem0\vscode-copilot-plugin\` memories, archive, registry) is **never** touched by the patch.

```powershell
cd C:\git\mem0-companion
git checkout 23141b5
Copy-Item "$env:USERPROFILE\.copilot\hooks\mem0-adapter.json.bak-20261209" `
          "$env:USERPROFILE\.copilot\hooks\mem0-adapter.json" -Force
Copy-Item "$env:USERPROFILE\.mem0\vscode-copilot-plugin\config.json.bak-20261209" `
          "$env:USERPROFILE\.mem0\vscode-copilot-plugin\config.json" -Force
# then: Developer: Reload Window
```

---

## A. Pre-flight (patch doc §2)

> Note: this session's shell is **PowerShell 7.6.1** (`pwsh`), not 5.1. The installer is tested under both.

### A1 — repo revision
```
PS> git -C C:\git\mem0-companion log --oneline -1
b5b52c6 docs(progress): final verification results (batch J)
```
Matches the patch doc's target revision. **No `git pull` was run** — see decision 1 above.

### A2 — working tree
```
PS> git -C C:\git\mem0-companion status --short
 M PROGRESS.md
 M docs/Installation.md
?? docs/Installation-Patch-2026-12-09.md
?? docs/update_install.md
?? scratch/...  (28 untracked probe files)
```
The two `M` files and the untracked patch doc are the **second reviewer's docs-only session**
(PROGRESS note 29). Per your instruction they are left uncommitted; you will commit them.
**No adapter code, script, or test file is modified** — the installer reads only committed files.

### A3 — repo venv has pytest (needed by the smoke gate)
```
PS> Test-Path .\.venv\Scripts\pytest.exe
True
```

### A4 — Qdrant
```
PS> (Invoke-WebRequest http://127.0.0.1:6333/healthz -UseBasicParsing).Content
healthz check passed
```

### A5 — local LLM (optional, does not block install)
```
PS> (Invoke-WebRequest http://127.0.0.1:3030/v1/models -UseBasicParsing).StatusCode
200
```

### A6 — fork clean (vendor-drift gate)
```
PS> git -C C:\git\github\mem0-oss status --porcelain
(empty)
```

**Pre-flight verdict: PASS on all six checks.**

---

## B. Before-state capture + backups (patch doc §2 note)

### B1 — the live hooks file is still v1 (this is the defect being fixed)
```
PS> Get-Item "$env:USERPROFILE\.copilot\hooks\mem0-adapter.json" | Select FullName, Length, LastWriteTime
FullName      : C:\Users\Frank\.copilot\hooks\mem0-adapter.json
Length        : 2769
LastWriteTime : 12/9/2026 2:24:02 AM

PS> (Get-Content $h -Raw | ConvertFrom-Json).hooks.PSObject.Properties.Name
THREW: Cannot convert the JSON string because it contains keys with different casing.
       Please use the -AsHashTable switch instead. The key that was attempted to be
       added to the existing key 'sessionStart' was 'SessionStart'.

PS> $t = Get-Content $h -Raw | ConvertFrom-Json -AsHashTable
key count via -AsHashTable: 8
keys: sessionStart, SessionStart, userPromptSubmitted, UserPromptSubmit,
      agentStop, Stop, preCompact, PreCompact
interpreters used:
C:\git\ad-hoc\mem0-install\.venv\Scripts\python.exe
```
Confirmed: **8 keys (both spellings) → every event double-fires**, and the interpreter is
`python.exe` (console subsystem → the lingering console windows). Both are what the patch fixes.

### B2 — backups created
```
PS> Copy-Item $hooks "$hooks.bak-20261209"
PS> Copy-Item "$env:USERPROFILE\.mem0\vscode-copilot-plugin\config.json" `
          "$env:USERPROFILE\.mem0\vscode-copilot-plugin\config.json.bak-20261209"

Name                           Length LastWriteTime
----                           ------ -------------
mem0-adapter.json.bak-20261209   2769 12/9/2026 2:24:02 AM
config.json.bak-20261209          154 12/9/2026 2:24:11 AM
```

### B3 — `config.json` before (no `hook_python`, no `llm`, no `transcript_search_roots`)
```json
{
  "hook_coverage": "medium",
  "mem0_factory": "mem0_local:get_memory",
  "mem0_install": "C:\\git\\ad-hoc\\mem0-install",
  "warm_bridge": false
}
```

### B4 — `install-state.json` before (no `hook_python_resolved`)
```json
{
  "installed_at": "2026-12-09T07:24:03+00:00",
  "params": {
    "hook_coverage": "medium",
    "mem0_factory": "mem0_local:get_memory",
    "mem0_install": "C:\\git\\ad-hoc\\mem0-install",
    "warm_bridge": false
  },
  "version": "0.1.0"
}
```

### B5 — data dir inventory before (17 files; memories/archive/registry untouched by this patch)
```
archive-index.db                       24576   archive-index.db-shm  32768   archive-index.db-wal  0
bridge.lock                                5   config.json             154   evidence.sqlite3  204800
install-state.json                       255   provenance.db         53248   provenance.db-shm 32768
provenance.db-wal                       4152   logs\bridge.log          68   logs\hooks.jsonl  171263
reports\20261208T163531Z-install.json    571   reports\20261208T163759Z-install.json  571
reports\20261209T070635Z-install.json    571   reports\20261209T072246Z-install.json  571
reports\20261209T072403Z-install.json    571
```

### B6 — foreign files that must survive (SHA256 baseline)
```
159965677930FFBB3DAAD92DDEFDDBBBF6B5DF843604B0047AA65C983154C4DB  ~\.copilot\hooks\pre-tool-hook.json
B69A6C2B87FBBD8CAEEDFE0BE6517E71350A3626678609E90D7D4D80540584A2  %APPDATA%\Code\User\mcp.json
```
MCP servers present before: `mineru-local, mem0-local, mem0-companion`.
`pre-tool-hook.json` must be **byte-identical** afterwards. `mcp.json` is expected to be
*rewritten* with identical server content (idempotent re-register + a `.bak` refresh), so its
hash may change — the check there is that the three server names and their commands are unchanged.

---

## C. Dry run (patch doc §3.1)

```
PS C:\git\mem0-companion> .\scripts\install.ps1 -WhatIf
== Mem0 Copilot Adapter install ==
sync_core --check: OK (C:\git\mem0-companion\adapter\core matches upstream C:\git\github\mem0-oss)
Detected mem0 factory: mem0_local:get_memory
[WhatIf] would write config       -> C:\Users\Frank\.mem0\vscode-copilot-plugin\config.json
[WhatIf] would render hooks       -> C:\Users\Frank\.copilot\hooks\mem0-adapter.json (coverage=medium, hook-python=auto)
[WhatIf] would register MCP entry -> C:\Users\Frank\AppData\Roaming\Code\User\mcp.json (server mem0-companion)
[WhatIf] would write install-state -> C:\Users\Frank\.mem0\vscode-copilot-plugin\install-state.json
[WhatIf] nothing was written
EXIT=0
```

Exit 0, four concrete targets named — matches the patch doc.

### C1 — proof the dry run really wrote nothing
```
PS> Get-FileHash pre-tool-hook.json, mcp.json -Algorithm SHA256
159965677930FFBB3DAAD92DDEFDDBBBF6B5DF843604B0047AA65C983154C4DB   (unchanged)
B69A6C2B87FBBD8CAEEDFE0BE6517E71350A3626678609E90D7D4D80540584A2   (unchanged)

PS> (Get-Item "$env:USERPROFILE\.copilot\hooks\mem0-adapter.json").Length
2769                                                                (unchanged)

PS> (Get-ChildItem "$env:USERPROFILE\.mem0\vscode-copilot-plugin\reports" | Measure-Object).Count
5                                                                   (no new install report)
```

---

## D. Real run (patch doc §3.2)

```
PS C:\git\mem0-companion> .\scripts\install.ps1 -Force
== Mem0 Copilot Adapter install ==
sync_core --check: OK (C:\git\mem0-companion\adapter\core matches upstream C:\git\github\mem0-oss)
Detected mem0 factory: mem0_local:get_memory

Hook interpreter: C:\git\ad-hoc\mem0-install\.venv\Scripts\pythonw.exe
{
  "checks": [
    { "detail": ["no-cloud audit: OK (adapter\\*.py loopback-only)"],
      "name": "no-cloud-audit", "passed": true },
    { "detail": ["sync_core --check: OK (C:\\git\\mem0-companion\\adapter\\core matches upstream C:\\git\\github\\mem0-oss)"],
      "name": "vendor-drift", "passed": true },
    { "name": "pytest:install", "passed": true, "summary": "18 passed in 0.29s" }
  ],
  "duration_ms": 972.1,
  "group": "install",
  "ok": true
}
report: C:\Users\Frank\.mem0\vscode-copilot-plugin\reports\20261210T052128Z-install.json
path                                                          status
----                                                          ------
C:\Users\Frank\.mem0\vscode-copilot-plugin\config.json        written
C:\Users\Frank\AppData\Roaming\Code\User\mcp.json             unchanged
C:\Users\Frank\.mem0\vscode-copilot-plugin\install-state.json written
Install complete. Data dir: C:\Users\Frank\.mem0\vscode-copilot-plugin
EXIT=0
```

Ends with `Install complete.`, exit 0, all three gate checks passed. Note `mcp.json` status
**`unchanged`** — the entry was already correct, so the installer did not rewrite it (idempotent).

---

## E. Verification (patch doc §3.3, §6)

### E1 — hooks file now parses and has 4 camelCase keys
```
PS> $h = "$env:USERPROFILE\.copilot\hooks\mem0-adapter.json"
PS> Get-Item $h | Select Length, LastWriteTime
Length        : 1461                     (was 2769)
LastWriteTime : 12/10/2026 12:21:26 AM

PS> (Get-Content $h -Raw | ConvertFrom-Json)   # threw before the patch
YES - parsed

PS> $j.hooks.PSObject.Properties.Name.Count
4
sessionStart
userPromptSubmitted
agentStop
preCompact
```

### E2 — every command uses pythonw.exe
```
sessionStart        -> C:\git\ad-hoc\mem0-install\.venv\Scripts\pythonw.exe "C:\git\mem0-companion\adapter\mem0_adapter\dispatcher.py" session-start
userPromptSubmitted -> C:\git\ad-hoc\mem0-install\.venv\Scripts\pythonw.exe "C:\git\mem0-companion\adapter\mem0_adapter\dispatcher.py" user-prompt
agentStop           -> C:\git\ad-hoc\mem0-install\.venv\Scripts\pythonw.exe "C:\git\mem0-companion\adapter\mem0_adapter\dispatcher.py" stop
preCompact          -> C:\git\ad-hoc\mem0-install\.venv\Scripts\pythonw.exe "C:\git\mem0-companion\adapter\mem0_adapter\dispatcher.py" flush --reason pre-compact
```
Byte-identical to the patch doc's verified output (it used the same stack venv path).

### E3 — config.json merged, not clobbered
```json
{
  "hook_coverage": "medium",
  "hook_python": "auto",
  "mem0_factory": "mem0_local:get_memory",
  "mem0_install": "C:\\git\\ad-hoc\\mem0-install",
  "warm_bridge": false
}
```
Gained `hook_python`; the pre-existing `warm_bridge: false` and `mem0_factory` survived the merge.
No `llm` block was written — correct, because §4 (Bedrock) was deliberately skipped and the
defaults keep the stack endpoint.

### E4 — install-state.json gained hook_python_resolved
```json
{
  "installed_at": "2026-12-10T05:21:28+00:00",
  "params": {
    "hook_coverage": "medium",
    "hook_python": "auto",
    "hook_python_resolved": "C:\\git\\ad-hoc\\mem0-install\\.venv\\Scripts\\pythonw.exe",
    "mem0_factory": "mem0_local:get_memory",
    "mem0_install": "C:\\git\\ad-hoc\\mem0-install",
    "warm_bridge": false
  },
  "version": "0.1.0"
}
```

### E5 — foreign files untouched (compare with §B6)
```
159965677930FFBB3DAAD92DDEFDDBBBF6B5DF843604B0047AA65C983154C4DB  pre-tool-hook.json   IDENTICAL
B69A6C2B87FBBD8CAEEDFE0BE6517E71350A3626678609E90D7D4D80540584A2  mcp.json             IDENTICAL
MCP servers after: mineru-local, mem0-local, mem0-companion                            (unchanged)
```
`mcp.json` was not rewritten at all (status `unchanged`), so no new `.bak` was needed.

### E6 — §3.4 probe: the rendered pythonw command really runs
```
PS> $env:MEM0_CODE_DATA_DIR = $tmp; $env:PYTHONPATH = $null
PS> '{"session_id":"patch-probe","hook_event_name":"sessionStart","cwd":"C:\\git\\mem0-companion"}' |
        & 'C:\git\ad-hoc\mem0-install\.venv\Scripts\pythonw.exe' $disp session-start
exit=0
PS> Get-ChildItem $tmp -Recurse -File
Rel                Length
evidence.sqlite3    65536
provenance.db       12288
logs\hooks.jsonl      179
PS> Test-Path "$tmp\plugin-errors.log"
False
```
Exit 0, **no console window**, no `plugin-errors.log`, and the three expected files were created.
`logs\hooks.jsonl` content:
```json
{"action": "session-start", "payload_chars": 98, "payload": "{\"session_id\": \"patch-probe\", ...}"}
```
Throwaway dir deleted afterwards.

---

## F. Diagnostics (patch doc §4.3, §6 items 7–8)

### F1 — `doctor --llm` with the DOCUMENTED single PYTHONPATH — **initially failed (gap G3)**
```
PS> $env:PYTHONPATH = 'C:\git\mem0-companion\adapter'
PS> & 'C:\git\ad-hoc\mem0-install\.venv\Scripts\python.exe' -m mem0_adapter doctor --llm
  File "C:\git\mem0-companion\adapter\mem0_adapter\llm_provider.py", line 28, in <module>
    from memory_core import redact as _redact_secrets
ModuleNotFoundError: No module named 'memory_core'
exit=1
```
Reproduced patch doc gap **G3** exactly. Root cause: `llm_provider.py` (written in batch I)
imported the vendored `memory_core` at **module import** time, but `memory_core` lives in
`adapter\core` and uses flat imports, so it needs that directory on `sys.path`. Every test file
adds `adapter\core` to `sys.path` itself, which is why 581 tests passed while the documented
command failed. This is my own defect, not the reviewer's speculation.

### F2 — workaround (both PYTHONPATHs) confirmed the provider itself is healthy
```
PS> $env:PYTHONPATH = 'C:\git\mem0-companion\adapter;C:\git\mem0-companion\adapter\core'
PS> & 'C:\git\ad-hoc\mem0-install\.venv\Scripts\python.exe' -m mem0_adapter doctor --llm
provider: stack  dialect: openai-chat  model: deepseek-v4-flash
host: 127.0.0.1:3030  auth: stack default  egress: loopback
latency_ms: 1579  usage: {input: 42, output: 4}  result: ok
detail: ok
exit=0
```
Local endpoint, loopback egress, real round trip. Matches the patch doc's verified output.

### F3 — G3 FIXED (red → green)
1. Red: new `test_llm_16_module_imports_without_core_on_path` (parametrized over
   `python -m mem0_adapter.llm_provider` and a direct import probe) runs a **subprocess with a
   controlled PYTHONPATH** containing only `adapter`. Failed with the same
   `ModuleNotFoundError: No module named 'memory_core'`.
2. Fix: `llm_provider.py` no longer imports `memory_core` at module level. `_redact_secrets()`
   now imports it lazily inside the function and self-bootstraps `adapter\core` onto `sys.path`
   if it is missing — the same pattern `dispatcher.py` uses, and it satisfies the design's
   lazy-import rule.
3. Green, and the documented command now works on **both** interpreters:
```
PS> $env:PYTHONPATH = 'C:\git\mem0-companion\adapter'
PS> & 'C:\git\ad-hoc\mem0-install\.venv\Scripts\python.exe' -m mem0_adapter doctor --llm
provider: stack  dialect: openai-chat  model: deepseek-v4-flash
host: 127.0.0.1:3030  auth: stack default  egress: loopback
latency_ms: 1875  usage: {input: 60, output: 6}  result: ok
exit=0

PS> & .\.venv\Scripts\python.exe -m mem0_adapter doctor --llm
provider: stack  dialect: openai-chat  model: deepseek-v4-flash
host: 127.0.0.1:3030  auth: stack default  egress: loopback
latency_ms: 1656  usage: {input: 85, output: 8}  result: ok
exit=0
```
Full suite after the fix: **583 passed, 1 skipped, exit 0** (581 + the 2 new G3 cases).

### F4 — `status --paths` inventory (§6 item 7)
```
PS> & 'C:\git\ad-hoc\mem0-install\.venv\Scripts\python.exe' -m mem0_adapter status --paths
{
  "config_path": "C:\\Users\\Frank\\.mem0\\vscode-copilot-plugin\\config.json",
  "config_warnings": [],
  "data_dir": "C:\\Users\\Frank\\.mem0\\vscode-copilot-plugin",
  "files": [
    { "exists": true, "name": "config",         "size_bytes": 182 },
    { "exists": true, "name": "install_state",  "size_bytes": 374 },
    { "exists": true, "name": "registry",       "size_bytes": 53248 },
    { "exists": true, "name": "evidence",       "size_bytes": 204800 },
    { "exists": true, "name": "archive_index",  "size_bytes": 24576 },
    { "exists": true, "name": "hooks_log",      "size_bytes": 171363 },
    { "exists": false, "name": "plugin_errors" },
    { "exists": true, "name": "bridge_log",     "size_bytes": 68 },
    { "exists": false, "name": "worker_log" },
    { "exists": true, "name": "hooks_file",     "size_bytes": 1461 }
  ],
  "hook_coverage": "medium",
  "hook_python_mode": "auto",
  "hook_python_resolved": "C:\\git\\ad-hoc\\mem0-install\\.venv\\Scripts\\pythonw.exe",
  "machine_id": "colmar-a26a0297",
  "python_exe": "C:\\git\\ad-hoc\\mem0-install\\.venv\\Scripts\\python.exe",
  "user_id": "frank"
}
exit=0
```
`hook_python_resolved` present (§6 item 7 satisfied). `plugin_errors` absent = no hook has failed.
`worker_log` absent simply means no flush has run since the patch.

### F5 — §6 item 5 evidence: the double-fire was real, and it is still in the log **history**
`logs\hooks.jsonl` records the payload verbatim, so the pre-patch double-fire is directly
visible — the same prompt appears twice, once per hook spelling, in the harness's two different
payload dialects:
```
x2  "now,I need you to update the current i"   - camelCase payload
                                                - snake_case payload
x2  "wait , ask question again. use vscode "   - camelCase payload
                                                - snake_case payload
x2  "wait , why you say I am not avaialbe?"    - camelCase payload
                                                - snake_case payload
```
`UserPromptSubmit` (PascalCase key) sends `hook_event_name`/`session_id`; `userPromptSubmitted`
(camelCase key) sends `sessionId`/numeric `timestamp`. Two keys → two spawns → two records.
**These are all pre-reload records.** The VS Code window still holds the old hooks file in
memory, so events keep double-firing until you reload (§H).

### F6 — `bridge.log` (the file you tagged)
```
2026-12-08T11:12:12 serving on 127.0.0.1:8791 idle=30.0m pid=40560
```
One line, from 2026-12-08, and `warm_bridge` is `false` in config — the warm bridge is disabled,
so this is a stale log from an earlier experiment, not a current failure. Nothing to fix here.

---

## G. Gates re-run after the G3 fix

```
PS> .\.venv\Scripts\python.exe -m pytest tests -q --tb=short
583 passed, 1 skipped, exit 0        (581 before + 2 new G3 cases)

PS> .\.venv\Scripts\python.exe scripts\sync_core.py --check
sync_core --check: OK (C:\git\mem0-companion\adapter\core matches upstream C:\git\github\mem0-oss)

PS> git -C C:\git\github\mem0-oss status --porcelain
(empty — fork untouched)

PS> .\scripts\uninstall.ps1 -WhatIf
[WhatIf] would remove hooks file, MCP entry, bridge task
EXIT=0
```

---

## H. What is NOT done — needs you (manual)

| # | Step | Why I cannot do it |
|---|---|---|
| **M1** | **`Developer: Reload Window`** in VS Code | Only you can run the command palette. Until you reload, the harness still holds the **old 8-key hooks file in memory**, so every event keeps double-firing and console windows can still flash. The file on disk is already correct. |
| **M2** | After reload: send one prompt, then check for **one** record per event | §6 item 5 / TC-HST-09. Command below. |
| **M3** | Watch the taskbar during a turn — no console window should appear | §6 item 6 / V12–V13. Nothing automated can see the screen. |
| **M4** | Recall smoke: ask "what did we decide about X" and confirm memory lines with `[session …]` + a `copilot --resume <id>` footer | §6 item 9. |
| **M5** | Commit the changed files yourself | You asked to do this manually. List in §I. |
| **M6** | Optional: push the 10 unpushed commits so the target PC can `git pull --ff-only` | You said no for now. |

### M2 command
```powershell
$d = "$env:USERPROFILE\.mem0\vscode-copilot-plugin"
Get-Content "$d\logs\hooks.jsonl" -Tail 10
```
Expect: for prompts sent **after** the reload, a single record each — not the camelCase/snake_case
pair documented in §F5.

---

## I. Files this session changed (for your commit)

| File | Change |
|---|---|
| `adapter/mem0_adapter/llm_provider.py` | **G3 fix** — lazy `memory_core` import + `adapter\core` self-bootstrap |
| `tests/unit/test_llm_provider_logic.py` | +`test_llm_16_module_imports_without_core_on_path` (2 cases, subprocess with controlled PYTHONPATH) |
| `docs/update_install.md` | this log (new) |
| `docs/Installation.md` | Bedrock step-by-step + G3 note corrected (see §J) |
| `docs/Installation-Patch-2026-12-09.md` | G3 marked fixed (see §J) |
| `PROGRESS.md` | dated note for the patch install + G3 fix |

Outside the repo (not committed, backed up in §B2):
`~\.copilot\hooks\mem0-adapter.json` (re-rendered), `~\.mem0\vscode-copilot-plugin\config.json`,
`install-state.json`, plus `*.bak-20261209` backups.

---

## J. Documentation updates (after the install, as you asked)

| File | Change |
|---|---|
| `docs/Installation.md` | New subsection **“Enabling AWS Bedrock extraction (step by step)”** — 7 numbered steps: which SDK into which venv, the three supported Bedrock routes in one table (`/anthropic` + `x-api-key`, `/openai/v1` + Bearer, native SigV4 with `aws_bedrock`/`aws_region`), the exact `config.json` block, the fail-closed `allow_cloud_egress` rule, key handling (env var / keyring, never printed), the `doctor --llm` proof, the privacy statement (conversation batch + up-to-10 existing memories leave the machine), and how to revert to local. Also corrected the `PYTHONPATH` guidance to the single-path form and reworded the G3 troubleshooting row as “fixed, only affects older builds”. |
| `docs/Installation-Patch-2026-12-09.md` | **G3 marked FIXED** with what was actually done and the test that pins it; §4.3 command changed to the single `PYTHONPATH`; troubleshooting row updated. |
| `docs/update_install.md` | this file. |

Doc-lint re-run after the edits:
```
PS> .\.venv\Scripts\python.exe -m pytest tests\unit\test_install_driver_contract.py -q --tb=short
7 passed
```
(That file contains the TC-INS-07 params ↔ `### -Name` heading lint for both drivers.)

---

## K. Result summary

| Patch doc item | Result |
|---|---|
| §2 pre-flight (6 checks) | **PASS** |
| §2 backups | created (`*.bak-20261209`) |
| §3.1 `-WhatIf` | exit 0, 4 targets, provably wrote nothing |
| §3.2 `-Force` | exit 0, `Install complete.`, 3 gates passed |
| §3.3 hooks file | parses now; **4** camelCase keys; all commands `pythonw.exe` |
| §3.4 rendered-command probe | exit 0, no window, 3 files written, no `plugin-errors.log` |
| §4 Bedrock | **not applied** (this PC stays on `:3030`); documented in `Installation.md` for the target PC |
| §6 item 7 `status --paths` | works; reports `hook_python_resolved` |
| §6 items 1–4 | **PASS** (see §E) |
| §6 items 5, 6, 9 | **awaiting you** — need a window reload (§H) |
| §7 G1 | still open (installer does not self-test the rendered `pythonw` command) |
| §7 G2 | still open (no `-LlmBaseUrl`/`-LlmProvider`; `allow_cloud_egress` is a manual edit) |
| §7 G3 | **FIXED this session**, red→green, +2 tests |
| §7 G4 | still open (stage-3 eval needs `full50.jsonl`) |
| §7 G5 | the two manual sign-offs (§H) |
| Suite | **583 passed, 1 skipped, exit 0** |
| Fork / `sync_core --check` | clean / OK |
| `pre-tool-hook.json`, `mcp.json` | byte-identical (SHA256 verified) |

**Nothing was pushed to origin and nothing was committed** — per your instruction the commit is yours.

---

## L. 2026-12-11 — Qdrant Web UI (`/dashboard`) enabled from `bin\static`

Request: serve the bundled Qdrant Web UI the user placed at
`C:\git\ad-hoc\mem0-install\bin\static\index.html`.

### L.1 Diagnosis (measured, not inferred)

| Step | Command | Response |
|---|---|---|
| L1 | `Invoke-WebRequest http://127.0.0.1:6333/dashboard` | `404 Not Found` (before the change) |
| L2 | `Invoke-RestMethod http://127.0.0.1:6333/` | `{"title":"qdrant - vector search engine","version":"1.20.3",...}` |
| L3 | `Get-ScheduledTask QdrantServer` → `Actions[0]` | `Execute=C:\git\ad-hoc\mem0-install\bin\qdrant.exe`, `Arguments=--config-path "C:\git\ad-hoc\mem0-install\config\config.yaml"`, `WorkingDirectory=C:\git\ad-hoc\mem0-install` |
| L4 | read `config/config.yaml` | only `log_level` + absolute `storage.storage_path` / `snapshots_path` — **no `service:` section** |

Cause, from the Qdrant 1.20.3 source (`src/actix/web_ui.rs`):

```rust
const DEFAULT_STATIC_DIR: &str = "./static";
pub const WEB_UI_PATH: &str = "/dashboard";
let web_ui_enabled = settings.service.enable_static_content.unwrap_or(true);
let static_folder = settings.service.static_content_dir.clone()
    .unwrap_or_else(|| DEFAULT_STATIC_DIR.to_string());
if !static_folder_path.exists() || !static_folder_path.is_dir() {
    log::warn!("Static content folder for Web UI '{}' does not exist", ...);  // -> no route -> 404
```

`static_content_dir` defaults to `./static`, **relative to the process working directory**
(`C:\git\ad-hoc\mem0-install`), but the UI lives in `bin\static`. Qdrant logged the warning and
registered no `/dashboard` route, hence the 404. Field names confirmed in `src/settings.rs`
(`service.static_content_dir: Option<String>`, `service.enable_static_content: Option<bool>`).

### L.2 Data-safety pre-flight (per the 2026-12-10 incident rules)

| Step | Command | Response |
|---|---|---|
| L5 | `(Invoke-RestMethod http://127.0.0.1:6333/collections/mem0).result.points_count` | **11** (before) |
| L6 | `POST http://127.0.0.1:6333/collections/mem0/snapshots` | `mem0-1452784817225243-2026-12-12-04-31-16-0.snapshot` (1090 MB) |
| L7 | `Copy-Item config.yaml config.yaml.bak-2026-12-11` | 165 B backup written |

Nothing under `…\data\qdrant-server`, the segment files or the snapshot folder was touched except
by Qdrant itself while writing the requested snapshot.

### L.3 Change applied

`C:\git\ad-hoc\mem0-install\config\config.yaml` (165 B → 478 B, UTF-8 no BOM, LF):

```yaml
log_level: INFO
service:
  # Serve the bundled Qdrant Web UI at http://127.0.0.1:6333/dashboard.
  # static_content_dir is relative to the process working directory unless it is
  # absolute, so pin it to the folder that actually holds the UI.
  enable_static_content: true
  static_content_dir: C:/git/ad-hoc/mem0-install/bin/static
storage:
  storage_path: C:/git/ad-hoc/mem0-install/data/qdrant-server
  snapshots_path: C:/git/ad-hoc/mem0-install/data/qdrant-server/snapshots
```

`storage.*` is byte-identical to before — only the `service:` block is new. No task change was
needed: the task already passes `--config-path` to this file, so the setting survives reboots.

### L.4 Restart (through the QdrantServer task, never a bare `Start-Process`)

The live process at the time was **not** task-owned: `Get-CimInstance Win32_Process` showed
`PID 13804`, `ParentProcessId 12000 = WindowsTerminal.exe` (terminal-launched), while the task sat in
`Ready` with `LastTaskResult 101`. So it was stopped by PID, then the task was used to start:

| Step | Command | Response |
|---|---|---|
| L8 | `Stop-Process -Id 13804 -Force` | process gone, port 6333 no longer answering |
| L9 | `Start-ScheduledTask -TaskName QdrantServer` | task `Running`, `LastTaskResult 267009` (`0x00041301` = still running) |
| L10 | `Get-CimInstance Win32_Process -Filter "Name='qdrant.exe'"` | `PID 33468`, parent `svchost.exe` (Task Scheduler), `--config-path "C:\git\ad-hoc\mem0-install\config\config.yaml"` |
| L11 | `Invoke-RestMethod http://127.0.0.1:6333/healthz` | up immediately |

This also repaired the orphan: the store is now served by a task-owned process again.

### L.5 Verification

| Step | Command | Response |
|---|---|---|
| L12 | `(Invoke-RestMethod …/collections/mem0).result.points_count` | **11** (after — unchanged) |
| L13 | `Invoke-WebRequest http://127.0.0.1:6333/dashboard` | `200`, `text/html; charset=utf-8`, `1790` B (= size of `bin\static\index.html`) |
| L14 | `…/dashboard/` and `…/dashboard/index.html` | `200`, same body |
| L15 | `…/dashboard/assets/index-B1URyTuE.js` | `200 text/javascript` |
| L16 | `…/dashboard/assets/index-BG9q9yEd.css` | `200 text/css` |
| L17 | `…/dashboard/favicon.ico` | `200 image/x-icon` |
| L18 | `…/dashboard/manifest.json` | `200 application/json` |
| L19 | `…/dashboard/assets/graph_layout_wasm_bg-BtPUwXsN.wasm` | `200 application/wasm` |
| L20 | `Invoke-RestMethod …/collections` | `mem0`, `mem0_entities`, `mem0migrations` |
| L21 | browser → `http://127.0.0.1:6333/dashboard#/collections` | renders; `mem0` shown **GREEN / 11 points**, `Qdrant v1.20.3` |

`index.html` references its assets absolutely as `/dashboard/…`, which matches the
`web::scope("/dashboard")` mount, so no path rewriting is needed.

**Known benign 404:** the UI requests `/dashboard/cloud/data.json` (a Qdrant Cloud promo tile). That
file is not part of the self-hosted build and is absent from the `qdrant-web-ui` repo's `public/`
folder — one console 404, no functional impact.

### L.6 Rollback

```powershell
Copy-Item C:\git\ad-hoc\mem0-install\config\config.yaml.bak-2026-12-11 `
          C:\git\ad-hoc\mem0-install\config\config.yaml -Force
Get-CimInstance Win32_Process -Filter "Name='qdrant.exe'" | Select-Object ProcessId
Stop-Process -Id <PID from above> -Force
Start-ScheduledTask -TaskName QdrantServer
```

Rollback only removes the `/dashboard` route; it cannot lose data, because `storage.*` is untouched
by this change. Snapshot available if recovery is ever needed:
`mem0-1452784817225243-2026-12-12-04-31-16-0.snapshot`.
