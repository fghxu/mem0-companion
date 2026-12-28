# Patch install — 2026-12-09 (hooks + pythonw + transcript resolver + LLM provider)

| | |
|---|---|
| **Applies to** | any machine already running the v1 install (repo at `23141b5` or earlier) |
| **Target revision** | `b5b52c6` (batches A–J, handoff-2026-12-09 conformance) |
| **Companion** | [Installation.md](./Installation.md) — the fresh-install guide, updated the same day |
| **Verified on** | this PC, 2026-12-09 (commands and outputs below are real, not expected values) |
| **Estimated time** | 10 minutes local, +10 if you enable Bedrock extraction |

---

## 0. TL;DR

```powershell
cd C:\git\mem0-companion
git pull --ff-only                                  # or: git checkout b5b52c6
Copy-Item "$env:USERPROFILE\.copilot\hooks\mem0-adapter.json" "$env:USERPROFILE\.copilot\hooks\mem0-adapter.json.bak-20261209"
.\scripts\install.ps1 -WhatIf                       # read the plan
.\scripts\install.ps1 -Force                        # re-render + re-register + smoke gate
```

Then: **reload the VS Code window** (`Developer: Reload Window`) and confirm §6.

---

## 1. What this patch changes

| # | Before (v1 install) | After | Why it matters |
|---|---|---|---|
| 1 | hooks file registered **8 keys** — both `sessionStart` and `SessionStart`, etc. | **4 keys**, camelCase only (2/4/8 for minimum/medium/full) | The Copilot harness honours both spellings, so every event fired **twice**: two process spawns, two console windows, two log records per event. `logs\hooks.jsonl` showed the same event at the same millisecond twice. |
| 2 | every hook command ran `python.exe` | `pythonw.exe` beside the stack interpreter (Windows); unchanged on POSIX | `python.exe` is console-subsystem, so each hook allocated a console window that lingered for as long as any attached child (minutes, when extraction was retrying). |
| 3 | `print()` calls could corrupt or crash the hook output | all diagnostics go through a guarded single path; `no-stdout` is logged once | Under `pythonw`, `sys.stdout`/`stderr` are `None` — and `print(..., file=None)` silently targets **stdout**, which must carry exactly one JSON object. |
| 4 | transcripts resolved from 3 fixed candidates, no `transcript_kind` | resolver with 4 documented candidates (session-state → payload `transcript_path` → `workspaceStorage\…\GitHub.copilot-chat\transcripts\` → configured globs), `transcript_kind` in the registry, `missing-transcript` status | VS Code chat sessions were found writing their transcript under `workspaceStorage`, not `~\.copilot\session-state\`. |
| 5 | echo guard partially wired | injected recall spans are stripped from extraction input on every band | A recalled fact restated in the next turn was being re-extracted as a new memory. |
| 6 | extraction LLM = whatever the stack config said | `llm` block: `auto` / `stack` / `openai` / `anthropic` / `aws_bedrock`; dialect detected from `base_url` exactly like `C:\git\cc\pretoolhook\src\LlmReview.ps1` | One code path serves the local `:3030` endpoint **and** the company Bedrock `/anthropic` endpoint. |
| 7 | no diagnostics surface | `python -m mem0_adapter status --paths`, `python -m mem0_adapter doctor --llm`, `hook_log_max_chars`, payload truncation *after* redaction | You can now see what is installed and why extraction failed without reading source. |

Test evidence for the new build: **582 tests collected, 581 passed, 1 skipped** (the skip is the stage-3 eval gate, which needs the authored `full50.jsonl`), exit 0.

---

## 2. Pre-flight

| Check | Command | Must show |
|---|---|---|
| Repo at the new revision | `git -C C:\git\mem0-companion log --oneline -1` | `b5b52c6 …` |
| Working tree sane | `git -C C:\git\mem0-companion status --short` | only untracked `scratch\` files |
| Repo venv has pytest | `Test-Path .\.venv\Scripts\pytest.exe` | `True` (the smoke gate needs it) |
| Qdrant up | `(Invoke-WebRequest http://127.0.0.1:6333/healthz -UseBasicParsing).Content` | `healthz check passed` |
| LLM (optional) | `(Invoke-WebRequest http://127.0.0.1:3030/v1/models -UseBasicParsing).StatusCode` | `200`; a failure does **not** block the install |
| Fork clean | `git -C C:\git\github\mem0-oss status --porcelain` | empty (the vendor-drift gate fails otherwise) |

> **Capture what you have before changing it.** The current hooks file cannot even be parsed by
> PowerShell (`ConvertFrom-Json` throws *"contains keys with different casing"* because it holds both
> spellings) — that is the double-registration defect, and it also means you cannot diff it with
> PowerShell tooling afterwards unless you saved a copy.

```powershell
$hooks = "$env:USERPROFILE\.copilot\hooks\mem0-adapter.json"
Copy-Item $hooks "$hooks.bak-20261209"
Copy-Item "$env:USERPROFILE\.mem0\vscode-copilot-plugin\config.json" `
          "$env:USERPROFILE\.mem0\vscode-copilot-plugin\config.json.bak-20261209"
```

---

## 3. Apply the patch

### 3.1 Dry run

```powershell
cd C:\git\mem0-companion
.\scripts\install.ps1 -WhatIf
```

Expect exit 0 and a plan naming four concrete targets, including:

```text
[WhatIf] would render hooks       -> C:\Users\<you>\.copilot\hooks\mem0-adapter.json (coverage=medium, hook-python=auto)
```

If `-WhatIf` exits non-zero, stop: the message names the failing gate (most often the missing fork
at `-Mem0Upstream`, or a broken stack venv import — see §8).

### 3.2 Real run

```powershell
.\scripts\install.ps1 -Force
```

`-Force` is required because the managed hooks file exists with **different** content (8 keys vs 4).
Without it the installer refuses — by design.

The run executes, in order: vendor-drift check → pre-flight → `config.json` merge (your hand-added
keys survive) → render hooks → MCP registration (idempotent, `.bak` written) → entry-point probes →
smoke gate (`run_conformance.py --group install`) → `install-state.json`. It must end with
`Install complete.`

### 3.3 What the hooks file must now look like

```powershell
$h = "$env:USERPROFILE\.copilot\hooks\mem0-adapter.json"
$j = Get-Content $h -Raw | ConvertFrom-Json          # now works; it threw before the patch
$j.hooks.PSObject.Properties.Name                    # expect exactly 4 names
$j.hooks.sessionStart[0].hooks[0].command
```

Verified output on this PC:

```text
sessionStart, userPromptSubmitted, agentStop, preCompact        # 4, no PascalCase twin

C:\git\ad-hoc\mem0-install\.venv\Scripts\pythonw.exe "C:\git\mem0-companion\adapter\mem0_adapter\dispatcher.py" session-start
```

Counts by coverage: `minimum` 2, `medium` 4, `full` 8. If you still see 8 keys at `medium`, the
render did not run (or an editor re-added the old file) — re-run §3.2.

### 3.4 Prove the rendered command actually runs

The installer probes the **stack interpreter** (`python.exe`), not the `pythonw.exe` it just wrote
into the hooks file, and the automated self-test is not wired into the installer yet (§7 G1). Run the
real thing by hand — this is the check that catches a broken interpreter path before the harness hits
it. It writes into a throwaway data dir, so your real store is untouched:

```powershell
$venv = 'C:\git\ad-hoc\mem0-install\.venv\Scripts'
$disp = 'C:\git\mem0-companion\adapter\mem0_adapter\dispatcher.py'
$tmp  = Join-Path $env:TEMP ("hookprobe-" + [guid]::NewGuid().ToString('N').Substring(0,8))
New-Item -ItemType Directory $tmp | Out-Null
$env:MEM0_CODE_DATA_DIR = $tmp
$env:PYTHONPATH = $null
'{"session_id":"patch-probe","hook_event_name":"sessionStart","cwd":"C:\\git\\mem0-companion"}' |
    & (Join-Path $venv 'pythonw.exe') $disp session-start
"exit=$LASTEXITCODE"
Get-ChildItem $tmp -Recurse -File | Select-Object Name, Length
Remove-Item $tmp -Recurse -Force; Remove-Item Env:\MEM0_CODE_DATA_DIR
```

Verified on this PC: `exit=0`, no console window, and the temp dir contains
`hooks.jsonl`, `evidence.sqlite3`, `provenance.db`. If `plugin-errors.log` appears instead, read it —
that is the interpreter or import failing exactly as the harness would see it.

---

## 4. Optional — enable Bedrock extraction on the company PC

Extraction is the only step that can use a remote model; embeddings, recall, the archive and the
registry stay local in every mode.

### 4.1 Install the SDK the transport needs

```powershell
$py = 'C:\git\ad-hoc\mem0-install\.venv\Scripts\python.exe'
# Anthropic Messages transport (the /anthropic route, x-api-key) — matches your pretoolhook config
& $py -m pip install anthropic
# OR: SigV4 through the AWS credential chain (no API key)
& $py -m pip install boto3
```

Neither SDK is present in the stack venv today; without the right one, capture reports
`llm-provider-missing` and the work stays queued (nothing is lost).

### 4.2 Point the adapter at the endpoint

`config.json` is deep-merged with the defaults, so a partial block is enough:

```json
{
  "llm": {
    "provider": "auto",
    "base_url": "https://bedrock-runtime.us-east-1.amazonaws.com/anthropic",
    "model": "<your model id>",
    "api_key": "",
    "api_key_env": "MEM0_LLM_API_KEY",
    "allow_cloud_egress": true
  }
}
```

Dialect detection (`auto`) — the same rules as `LlmReview.ps1`:

| `base_url` | Dialect |
|---|---|
| empty | stack endpoint untouched (`http://127.0.0.1:3030/v1`) |
| ends `/anthropic`, `/anthropic/v1`, `/v1/messages` | Anthropic Messages (`x-api-key` + `anthropic-version: 2023-06-01`; SDK appends `/v1/messages`) |
| host `api.anthropic.com` | Anthropic Messages |
| anything else | OpenAI chat-completions (Bearer; also covers Bedrock `/openai/v1`) |
| `provider: "aws_bedrock"` | boto3 + SigV4 (`aws_region`, optional `aws_profile`) |

`allow_cloud_egress` is **fail-closed**: a non-loopback `base_url` without it is rejected at config
load with `config: llm.allow_cloud_egress is false but base_url host is <host>`. The installer does
not set it for you yet (§7 G2), so the manual edit is required.

Keep the key out of `config.json` where possible: `api_key` → env var named by `api_key_env` →
OS keyring service `mem0-companion`, user `llm`.

### 4.3 Prove the round trip

```powershell
# One path is enough from 2026-12-10 (G3 fixed). On an older build add
# ;C:\git\mem0-companion\adapter\core or you get ModuleNotFoundError: memory_core.
$env:PYTHONPATH = 'C:\git\mem0-companion\adapter'
& 'C:\git\ad-hoc\mem0-install\.venv\Scripts\python.exe' -m mem0_adapter doctor --llm
```

Verified against the local endpoint (unchanged stack, `provider=auto`, empty base):

```text
provider: stack  dialect: openai-chat  model: deepseek-v4-flash
host: 127.0.0.1:3030  auth: stack default  egress: loopback
latency_ms: 1577  usage: {input: 30, output: 3}  result: ok
```

On the company PC expect `provider: anthropic  dialect: anthropic-messages  host: bedrock-runtime…`.
`error_class` values map to the reason codes the worker records: `llm-auth` (401/403, no retry storm),
`llm-throttled` (429, backoff), `llm-timeout`, `llm-unavailable`, `llm-provider-missing`.

### 4.4 Privacy

With a remote extraction endpoint enabled, what leaves the machine is: the normalized conversation
batch **plus the up-to-10 existing memories mem0 includes in the extraction prompt for semantic
dedupe**. Redaction (secret patterns, and home paths when `redact_home_paths` is true) runs
immediately before the call. Request and response bodies are never logged — `sync_log` keeps
`provider`, `model`, `host`, `status`, `latency_ms`, `usage`, `body_bytes`.

---

## 5. Rollback

```powershell
cd C:\git\mem0-companion
git checkout 23141b5                     # or: git switch -c before-patch 23141b5
Copy-Item "$env:USERPROFILE\.copilot\hooks\mem0-adapter.json.bak-20261209" `
          "$env:USERPROFILE\.copilot\hooks\mem0-adapter.json" -Force
Copy-Item "$env:USERPROFILE\.mem0\vscode-copilot-plugin\config.json.bak-20261209" `
          "$env:USERPROFILE\.mem0\vscode-copilot-plugin\config.json" -Force
```

Reload the VS Code window afterwards. The data dir is never touched by the patch, so memories,
archive and registry stay intact; the old code ignores the new `llm`/`hook_python` keys.

---

## 6. Verification checklist

| # | Check | Expected |
|---|---|---|
| 1 | `Get-Content $hooks -Raw \| ConvertFrom-Json` | parses (it threw before) |
| 2 | `$j.hooks.PSObject.Properties.Name.Count` | `4` at `medium` |
| 3 | command starts with `…\pythonw.exe` | yes on Windows |
| 4 | §3.4 probe | `exit=0`, no window, `hooks.jsonl` written |
| 5 | Reload window, send one prompt, then `Get-Content "$env:USERPROFILE\.mem0\vscode-copilot-plugin\logs\hooks.jsonl" -Tail 10` | **one** record per event, no same-millisecond twin |
| 6 | Watch the taskbar during a turn | no console window appears |
| 7 | `… -m mem0_adapter status --paths` (both PYTHONPATHs) | inventory lists `hook_python_resolved`; logs and DBs with sizes |
| 8 | After a completed turn, `Get-Content "$env:USERPROFILE\.mem0\vscode-copilot-plugin\flush-worker.log" -Tail 20` | a flush entry; `llm-*` reason only when the LLM is down |
| 9 | Recall: ask "what did we decide about X" | answer injects memory lines with `[session …]` and a `copilot --resume <id>` footer |

Items 5 and 6 are the manual sign-offs the test plan marks as **TC-HST-09** / V12–V13; nothing in CI
can prove them.

---

## 7. Known gaps in this build (record and fix later)

| # | Gap | Impact | Recommended fix |
|---|---|---|---|
| **G1** | `install.self_test_hook()` is implemented and tested but **never called** by `install.ps1` or exposed as a CLI verb; step 7b probes `python.exe` instead of the rendered `pythonw.exe` | a broken `pythonw` path would only surface in `plugin-errors.log` after the first turn | add `install self-test --python <resolved> --dispatcher …` and call it after `render-write` (DESIGN §17 step 5b) |
| **G2** | the LLM installer flags promised in DESIGN §22.8 (`-LlmBaseUrl`, `-LlmProvider`, SDK install, automatic `allow_cloud_egress`) are **not implemented** (the coding agent logged this itself as *D41*) | enabling Bedrock is a manual `config.json` + `pip install` + reload (§4) | add the flags, install the SDK into the stack venv, set `allow_cloud_egress` when the base is non-loopback, then run `doctor` |
| **G3** ~~open~~ **FIXED 2026-12-10** | `python -m mem0_adapter doctor --llm` raises `ModuleNotFoundError: No module named 'memory_core'` unless `adapter\core` is also on `PYTHONPATH` — `llm_provider.py` imports `memory_core` at module import time | the documented command fails in a plain shell; also contradicts the design's lazy-import rule | **Done:** `_redact_secrets()` imports `memory_core` lazily and self-bootstraps `adapter\core` onto `sys.path` (the `dispatcher.py` pattern). Pinned by `test_llm_16_module_imports_without_core_on_path`, which runs a subprocess with only `adapter` on `PYTHONPATH`. |
| **G4** | stage-3 eval gate is skipped (`full50.jsonl` not authored) | quality signal beyond the mini set is missing | author 50 questions, run `python -m mem0_adapter eval --questions … --min-recall5 0.85 --min-sid-acc 0.95` |
| **G5** | one manual case remains: TC-INS-09 readability + TC-HST-09 | — | §6 items 5–6 above |

Nothing in this list invalidates the patch: the local path is fully verified, and G1–G3 only affect
diagnostics/automation, not hook correctness.

---

## 8. Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `ConvertFrom-Json : … keys with different casing` | pre-patch hooks file with both spellings | expected before the patch; run §3.2, then it parses |
| hooks file still has 8 keys after install | `-Force` omitted (installer refused), or the file was restored from a backup | re-run `.\scripts\install.ps1 -Force`; re-check §3.3 |
| console window still flashes | rendered interpreter is `python.exe` (sibling `pythonw.exe` missing, or `-HookPython python`) | check `install-state.json` → `hook_python_resolved`; install a full Python distribution or pass `-HookPython pythonw` |
| every event still logged twice | VS Code not reloaded, so the old hooks file is still in memory | `Developer: Reload Window`, then re-check item 5 |
| `llm-provider-missing` in `flush-worker.log` | the selected transport's SDK is absent | `pip install anthropic` (or `boto3`) into the stack venv (§4.1) |
| `llm-auth` | 401/403 from the endpoint — bad or missing `x-api-key` | fix the key (`api_key`/`api_key_env`/keyring); note it does **not** retry |
| `config: llm.allow_cloud_egress is false but base_url host is <host>` | remote base without the flag | set `"allow_cloud_egress": true` (§4.2) |
| `ModuleNotFoundError: memory_core` from `doctor` | G3 — fixed 2026-12-10; only affects older builds | update the repo, or add `adapter\core` to `PYTHONPATH` as a workaround |
| `status` shows `missing-transcript` for a session | none of the 4 transcript locations matched | check the session's `transcripts\` folder exists; add its root to `transcript_search_roots` |
| installer aborts at the vendor gate | fork clone missing/dirty at `-Mem0Upstream` | clone `mem0-oss` or pass `-Mem0Upstream <path>`; the check is deliberately not skippable |

---

## 9. Reference — file inventory after the patch

| Path | State |
|---|---|
| `~\.copilot\hooks\mem0-adapter.json` | re-rendered: 4 camelCase keys, `pythonw.exe` |
| `~\.copilot\hooks\pre-tool-hook.json` | untouched (never owned by this installer) |
| `~\.mem0\vscode-copilot-plugin\config.json` | merged: gained `hook_python`, `llm`, `transcript_search_roots` |
| `~\.mem0\vscode-copilot-plugin\install-state.json` | gains `hook_python_resolved` |
| `~\.mem0\vscode-copilot-plugin\logs\hooks.jsonl` | one record per event from now on |
| `~\.mem0\vscode-copilot-plugin\flush-worker.log` | created on the first real flush |
| `%APPDATA%\Code\User\mcp.json` | `mem0-companion` entry unchanged, `.bak` refreshed |
