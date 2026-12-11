# DESIGN — removing the `pythonw.exe` window from the hook path

| | |
|---|---|
| **Date** | 2026-12-10 |
| **Status** | Implemented and verified (`adapter/mem0_adapter/platforms.py`, TC-PYW-22/23) |
| **Commit** | `e81cac5` — `fix(hooks): run hook commands on a GUI interpreter, not a uv trampoline` |
| **Supersedes** | none |
| **Complements** | SPEC §3.10 (R-PYW-01/02/04/05), DESIGN §6.3/§6.4 (interpreter choice, stdio safety) |
| **Records** | `PROGRESS.md` item 34, `FIX-3-terminal-popup-trampoline.md`, `HANDOFF-terminal-popup-investigation.md` §14 |

---

## 1. Problem statement

Every hook event rendered by the adapter (`sessionStart`, `userPromptSubmitted`, `agentStop`,
`preCompact`) produced a **short-lived console window** on Windows. The window was titled with the
hook interpreter path:

```
C:\git\ad-hoc\mem0-install\.venv\Scripts\pythonw.exe
```

It appeared at the end of each agent turn (the `agentStop` hook) and occasionally at session start /
first prompt. It lasted roughly 0.1–0.5 s, was visible enough to be annoying, and could not be
suppressed by closing it, killing terminals, starting new chats or reloading VS Code, because a fresh
one was created on the next hook event.

**Non-goal.** The *other* terminal complaint — a VS Code **panel tab** revealed by the chat agent's
run-in-terminal tool — is a different mechanism and is documented separately (`FIX-3` §5,
`PROGRESS.md` item 33). This document is only about the **OS window** created by the hook process
tree.

---

## 2. Background: who launches hooks, and with what

There are two hook executors on a developer machine; both launch the adapter the same way — as a
**process**, never in a terminal:

| Executor | Used for | Launch |
|---|---|---|
| VS Code extension host (`GitHub.copilot-chat`) | VS Code chat sessions | `child_process.spawn(powershell.exe -ExecutionPolicy Bypass -NoProfile -NoLogo -Command "<hook>", {stdio:"pipe"})` |
| Copilot CLI runtime (`copilot-runtime.exe`, hooks.json under `~\.copilot\hooks\`) | CLI / SDK sessions | `pwsh.exe -nop -nol -c "<hook>"` with piped stdio |

Both parents are **console-less** processes. That is the crux: Windows' console rules are decided by
the *child's* PE subsystem and the *launcher's* creation flags, not by anything the adapter can do
from inside the hook process.

### 2.1 Windows console allocation in one paragraph

A process whose PE header declares `IMAGE_SUBSYSTEM_WINDOWS_CUI` (console) that is created **without**
`CREATE_NO_WINDOW`/`DETACHED_PROCESS` and **without** `STARTF_USESHOWWINDOW + SW_HIDE` gets a console.
If its parent has no console, Windows **allocates a new one**, and the console host displays a window.
On Windows 11 with the default terminal set to *"Let Windows decide"*, that host is **Windows
Terminal**. A process declaring `IMAGE_SUBSYSTEM_WINDOWS_GUI` (`pythonw.exe` when it is a real
interpreter) never allocates a console, whatever the launcher does.

Measured on this machine: `HKCU\Console\%%Startup` →
`DelegationConsole = DelegationTerminal = {00000000-0000-0000-0000-000000000000}` (*Let Windows
decide*), and a console child with `SW_HIDE` produced a `ConsoleWindowClass` window that was **never
visible** (`everVisible = 0`) — i.e. hiding works on this host.

---

## 3. Root cause

The venv's `pythonw.exe` is **not an interpreter**. uv writes a 45,568-byte **launcher trampoline**
there. The trampoline is itself a **console-subsystem** binary (measured: PE subsystem 3), and it
re-execs the real interpreter from `pyvenv.cfg` `home =` — specifically the **console** `python.exe`
of the uv-managed CPython, with default flags.

```
BEFORE
copilot-runtime.exe            (GUI-subsystem, no console)
└─ pwsh.exe -nop -nol -c '…'   (console; hidden by the launcher)
   └─ .venv\Scripts\pythonw.exe   PE subsystem 3 = CONSOLE   ← the trampoline
      └─ re-exec: …\uv\python\cpython-3.11-…\python.exe   CONSOLE, no CREATE_NO_WINDOW
         → Windows allocates a NEW console → Windows Terminal window
           (title = sys.executable = the venv pythonw path)
```

```
AFTER
copilot-runtime.exe
└─ pwsh.exe -nop -nol -c '…'          (console; hidden)
   └─ …\uv\python\cpython-3.11-…\pythonw.exe   PE subsystem 2 = GUI  → no console, no window
```

### 3.1 Why every earlier instrument missed it

| Instrument | Blind spot |
|---|---|
| `hooks.jsonl` `console_hwnd` (added in `56e73e6`) | Measured **inside the dispatcher**. `pythonw.exe` is GUI, so it always reported `0`. The console belonged to the *re-exec'd base* `python.exe` — a different process. |
| spies on `subprocess.run`/`Popen` | The console is allocated for the **interpreter itself**, before any adapter code runs. |
| 250 ms window polling | A 100 ms flash can fall between samples. (The final capture used **5 ms** sampling.) |
| "`pythonw.exe` never shows a console" | True for a real interpreter; **false** for a trampoline that re-execs `python.exe`. |

---

## 4. Requirements and constraints

| ID | Requirement |
|---|---|
| **R-WIN-01** | A hook process must not create a visible console/window on Windows in either executor. |
| **R-WIN-02** | The hook contract must not change: single JSON object on stdout, diagnostics on stderr, never exit non-zero (DESIGN §6.4, §19). |
| **R-WIN-03** | Hook latency must not regress materially (hooks are budgeted 3–6 s; observed ~0.5 s). |
| **R-WIN-04** | The fix must survive reinstall (`install.ps1 -Force`) and must not touch `adapter\core\*` (generated; `sync_core.py --check` green). |
| **R-WIN-05** | The adapter must keep working on a **stdlib-only** interpreter; MCP servers must keep using the venv (they need `mem0ai`). |
| **R-WIN-06** | The behaviour must be explainable and warn loudly when a substitution happens (no silent magic). |

**Hard constraint discovered during design:** the adapter cannot choose its own creation flags. The
launcher (extension host or CLI runtime) owns `CreateProcess`, and `hooks.json` carries only a command
**string**. The only lever available to the adapter is **which executable the string names**.

---

## 5. Options considered

| Option | Idea | Verdict |
|---|---|---|
| A | Keep `Scripts\pythonw.exe` (trampoline) | **Rejected** — console subsystem; root cause. |
| B | Use `Scripts\python.exe` and pre-set `CREATE_NO_WINDOW`/`SW_HIDE` | **Rejected** — impossible from inside; flags belong to the launcher. Still a console binary. |
| C | Copy `pythonw.exe`/`python311.dll` into `Scripts` | **Rejected** — duplicates a 6 MB DLL, breaks on interpreter upgrade, pollutes the venv. |
| D | Use the **base install's** `pythonw.exe` resolved from `pyvenv.cfg` `home` | **Chosen** — real GUI interpreter, stdlib-only adapter needs nothing else, survives upgrades (re-resolved at render time). |
| E | Use the `py`/`pyw` launcher | **Rejected** — not applicable to a venv (`pyw` cannot express "this venv"), registry ordering dependency. |
| F | HTTP hook type (runtime supports `HttpHookConfig`) | **Deferred** — would remove the child process entirely, but requires an always-on HTTP server in the adapter: an architecture change, not a fix. Tracked as future work (§12). |
| G | Shrink the flashing window | **Rejected** — the console size is chosen by the console host at creation; a smaller 100 ms flash is still a flash. Elimination is the only meaningful outcome. |
| H | Change the default terminal host to conhost | **Not needed** — hidden consoles already stay hidden (measured); a global UX change for no gain. |

### Decision log

- **ADR-1** — Resolve a **real GUI interpreter** rather than trying to hide a console. Rationale:
  hiding is not under our control; a GUI process cannot allocate a console at all.
- **ADR-2** — Detect the trampoline **structurally** (no `python*.dll` beside the exe) instead of
  by filename or by knowing uv. Rationale: the same layout appears in pipx/pip-style launchers and
  survives uv version changes; it degrades safely.
- **ADR-3** — Do the resolution in **`hook_python()`**, i.e. at *render* time, not at runtime.
  Rationale: one code path covers `install.ps1`, `render-write`, and every future reinstall; the
  hooks file stays a plain command string; the running hook has no extra work.
- **ADR-4** — Warn (loudly, and in the installer's `warnings` array) whenever a substitution occurs.
  Rationale: R-WIN-06; a silent interpreter swap would be un-debuggable later.

---

## 6. Chosen design

### 6.1 Contract

```
hook_python(python_exe, *, mode="auto", platform=None, warnings=None) -> str
```

Unchanged signature. New post-processing for Windows `python*.exe` inputs:

1. `mode="python"` → returned unchanged (**explicit opt-out**, may flash; documented).
2. Non-Windows, or a launcher-style name (`py`, `uv`, …) → unchanged (R-PYW-01 preserved).
3. `pythonw.exe` given → **`_unwrap_trampoline`** decides (this is the live hooks form).
4. `python.exe` given → sibling `pythonw.exe` chosen (existing logic), then **`_unwrap_trampoline`**.
5. `mode="pythonw"` explicit → sibling, then **`_unwrap_trampoline`** (was: return as-is).

`_unwrap_trampoline` must be **total**: it never raises, and on any doubt it returns its input
unchanged (fail-safe, never fail-broken).

### 6.2 Trampoline detection and resolution

```
_unwrap_trampoline(exe, warnings):
    if not isfile(exe)                      -> return exe          # nothing to inspect
    if _has_python_dll(dirname(exe))        -> return exe          # real interpreter
    home = _venv_home(dirname(exe))         # pyvenv.cfg "home =" of the venv
    if not home                             -> return exe          # embedded/odd layout
    real = join(home, basename(exe))
    if isfile(real) and _has_python_dll(home) -> warn; return real  # substitute
    return exe                                                     # incomplete base
```

Helpers:

| Helper | Contract |
|---|---|
| `_has_python_dll(directory) -> bool` | True iff `directory` contains `python*.dll` (case-insensitive). Treats `OSError` as False. |
| `_venv_home(scripts_dir) -> str \| None` | Reads `<scripts_dir>\..\pyvenv.cfg`, returns the value of the first `home =` line (stripped), or None. Never raises. |
| `_unwrap_trampoline(exe, warnings) -> str` | As above; appends one warning line naming both paths when it substitutes. |

### 6.3 Why the base interpreter is sufficient

`adapter\mem0_adapter\*.py` imports **standard library only** plus the vendored core (`adapter\core`,
which the adapter already puts on `sys.path`). No venv site-packages are needed for a hook. The MCP
servers (`mem0_mcp.py`, `conversation_mcp.py`) are configured in `mcp.json` and keep pointing at the
venv (`python.exe`) — untouched by this design.

### 6.4 Warning surface

`install.py render-write` prints:

```json
{ "hook_python_resolved": "C:\\Users\\…\\uv\\python\\cpython-3.11-windows-x86_64-none\\pythonw.exe",
  "status": "written",
  "warnings": ["platforms: …\\.venv\\Scripts\\pythonw.exe is a launcher trampoline (no python*.dll beside it); hooks use the real interpreter … instead, because the trampoline re-execs a console python.exe and Windows then shows a terminal window per hook."] }
```

`install.ps1` prints `Hook interpreter: <path>` from `hook_python_resolved`, so the effective
interpreter is visible without opening `hooks.json`.

---

## 7. Behaviour matrix / edge cases

| Input situation | Result | Rationale |
|---|---|---|
| uv venv `Scripts\pythonw.exe`, `home` set, base has DLL | base `pythonw.exe` | the fix |
| uv venv `Scripts\python.exe` | base `pythonw.exe` (sibling + unwrap) | same fix via the `python.exe` entry |
| venv `--copies`, DLL absent in `Scripts` | base `pythonw.exe` | same interpreter, GUI; harmless |
| conda env (`pythonw.exe` beside `python3xx.dll`) | unchanged | `_has_python_dll` true |
| embedded/portable Python, no `pyvenv.cfg` | unchanged | no `home`; fail-safe |
| `home` path missing or without DLL | unchanged + existing fallback warning | fail-safe |
| `py`, `uv`, other launchers | unchanged | R-PYW-01 |
| POSIX (`/usr/bin/python3`, `python3`) | unchanged | platform guard |
| `hook_python(mode="python")` | unchanged (console!) | explicit user choice; documented |
| Uppercase `PYTHONW.EXE` | handled | `_pythonw_name` preserves extension case (TC-PYW-02) |

---

## 8. Tests

| ID | Level | Asserts |
|---|---|---|
| **TC-PYW-22** | unit | Fake uv venv (trampolines + `pyvenv.cfg` `home=<base>` with `python311.dll`): `hook_python(<venv>\python.exe)` → `<base>\pythonw.exe`; warning contains "trampoline"; explicit `hook_python(<venv>\pythonw.exe)` → same. |
| **TC-PYW-23** | unit | An interpreter with `python*.dll` beside it is returned unchanged and produces no warning; POSIX and `py` launcher untouched. |

Existing TC-PYW-01..21 remain green (no signature or mode change). Full suite `tests/unit` +
`tests/fault`: **514 passed, 0 failed**. `scripts/sync_core.py --check`: **OK** (no core edit).

Future (optional) test: TC-PYW-24 — a Windows-only integration case that, when the real uv venv
exists, asserts `hook_python()` returns a path whose PE subsystem is **GUI** (2). Skipped elsewhere.

---

## 9. Verification evidence (2026-12-10)

### 9.1 PE subsystems

| Binary | Size | Subsystem |
|---|---|---|
| `<venv>\Scripts\python.exe` | 45,568 B | **CONSOLE (3)** — trampoline |
| `<venv>\Scripts\pythonw.exe` | 45,568 B | **CONSOLE (3)** — trampoline |
| `<uv home>\python.exe` | 91,648 B | CONSOLE (3) |
| `<uv home>\pythonw.exe` | 90,112 B | **GUI (2)** |
| `pwsh.exe` | — | CONSOLE (3) |

`<venv>\pyvenv.cfg`: `home = C:\Users\Frank\AppData\Roaming\uv\python\cpython-3.11-windows-x86_64-none`,
`uv = 0.11.13`, `version_info = 3.11.15`.

### 9.2 Controlled matrix — 5 ms flash sampler, console-less parent

| Spawned | Result |
|---|---|
| `<venv>\pythonw.exe` + `dispatcher.py stop` | **visible Windows Terminal**, title = venv pythonw path |
| `<venv>\python.exe` + `SW_HIDE` | no visible window |
| `<uv home>\pythonw.exe` + `dispatcher.py stop` (**the fix**) | **0 windows** |
| `<uv home>\python.exe` + `SW_HIDE` | no visible window |
| `pwsh -c '<hook>'` (no hide flags) | visible Windows Terminal, 1809×1165, ~346 ms |
| `pwsh -c '<hook>'` + `SW_HIDE` | `ConsoleWindowClass`, `everVisible=0`, ~283 ms |

### 9.3 Live captures

| Capture | Result |
|---|---|
| 50 s / 5 ms sampler across three real tool calls (runtime hooks) | **0 console-class windows** |
| 180 s / 5 ms detached sampler spanning a real **turn end** (`agentStop`) | **0 console-class windows** |
| End-to-end: real rendered hook command from a console-less parent, piped stdin | rc 0, empty stdout/stderr, `evidence.sqlite3` + `provenance.db` + `logs` created, **0 windows** |

### 9.4 Regression

`hooks.jsonl` kept receiving `session-start` / `user-prompt` / `stop` records (`console_hwnd: 0`)
after the change; Qdrant `points_count` stayed **11**; no adapter code other than `platforms.py`
changed.

---

## 10. Rollout

```powershell
$hooks = Join-Path $env:USERPROFILE '.copilot\hooks\mem0-adapter.json'
Copy-Item $hooks "$hooks.bak-trampoline-20261210" -Force                 # backup (done 2026-12-10)

$env:PYTHONPATH = 'C:\git\mem0-companion\adapter;C:\git\mem0-companion\adapter\core'
& C:\git\mem0-companion\.venv\Scripts\python.exe `
    C:\git\mem0-companion\adapter\mem0_adapter\install.py render-write `
    --python "C:\git\ad-hoc\mem0-install\.venv\Scripts\python.exe" `
    --dispatcher "C:\git\mem0-companion\adapter\mem0_adapter\dispatcher.py" `
    --coverage medium --target $hooks --force true
# expect hook_python_resolved = <uv home>\pythonw.exe  + the trampoline warning
```

`install.ps1 -Force` reaches the same code path (`render-write`), so the fix is part of a normal
reinstall. Acceptance check: `Hook interpreter:` line shows the base install; a turn produces no
window; `hooks.jsonl` still grows.

## 11. Rollback

Revert commit `e81cac5` and re-render (or restore the backup hooks file). The console windows
return; nothing else changes. No data migration, no config key, no hooks-shape change.

## 12. Risks, limitations and future work

| Risk | Mitigation |
|---|---|
| uv changes `pyvenv.cfg` semantics | `home =` is the standard venv key (PEP 405); failure path returns the original exe (no breakage). |
| Base interpreter removed by an upgrade | Re-render re-resolves; if the base is gone, the existing "pythonw not found" fallback warns. |
| Adapter later needs a third-party package | The design would have to be revisited (base interpreter has no site-packages). Today it is stdlib-only by contract. |
| User explicitly sets `hook_python=python` | Documented opt-out; console returns (their choice). |
| Other launchers hide the wrapper differently | Out of our control; measured hidden on both executors. |

**Future work (not in scope):**
1. **HTTP hooks** (`HttpHookConfig` exists in the CLI runtime) — would remove the child process and
   the wrapper entirely; needs a long-lived local server and a lifecycle story.
2. TC-PYW-24 (PE-subsystem assertion, Windows-only, skipped when the venv is absent).
3. If a launcher ever stops hiding its wrapper, a per-user console-host pin (conhost) is the
   documented fallback; today it is unnecessary and not applied.

## 13. Glossary

| Term | Meaning here |
|---|---|
| **Trampoline** | A small launcher stub that re-execs the real interpreter (uv/pipx style). |
| **GUI / console subsystem** | PE header flag deciding whether Windows may allocate a console (2 = GUI, 3 = console). |
| **`pyvenv.cfg` `home`** | Directory of the base interpreter a venv was created from (PEP 405). |
| **Flash sampler** | 5 ms `EnumWindows` loop recording console-class windows with lifetime/visibility (`C:\temp\flashwatch.ps1`, `flashwatch.py`). |
| **`console_hwnd`** | Diagnostic field in `hooks.jsonl`: `GetConsoleWindow()` of the dispatcher; blind to the interpreter's console. |
