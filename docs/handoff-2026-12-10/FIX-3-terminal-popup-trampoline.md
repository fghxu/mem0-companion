# FIX — terminal window pops up when the agent finishes (uv trampoline)

| | |
|---|---|
| **Date** | 2026-12-10 |
| **Status** | **FIXED and user-verified** (user: "it seems the fix worked") |
| **Repo** | `C:\git\mem0-companion`, branch `master` |
| **Primary change** | `adapter\mem0_adapter\platforms.py` — `hook_python()` unwraps a venv launcher **trampoline** |
| **Related change** | VS Code user settings (two keys, panel-tab variant of the same complaint) |
| **Tests** | TC-PYW-22, TC-PYW-23 (added to `tests\unit\test_pythonw_stdio.py`) |
| **Progress** | `PROGRESS.md` items 33 and 34 |
| **Design rationale** | `docs\handoff-2026-12-10\DESIGN-pythonw-window-removal.md` |
| **Investigation history** | `docs\handoff-2026-12-10\HANDOFF-terminal-popup-investigation.md` (§13, §14) |

---

## 1. Symptom

Every time an agent turn finished (and sometimes at session start / first prompt) a **terminal
window** appeared and then vanished. The user's screenshot showed a window whose title was

```
C:\git\ad-hoc\mem0-install\.venv\Scripts\pythonw.exe
```

It sometimes lingered for minutes, survived closing it, `Terminal: Kill All Terminals`, new chat
sessions, and window reloads. The user could not close VS Code to get rid of it.

There were in fact **two independent creators** producing similar-looking results:

| Variant | What appeared | Cause | Fixed in |
|---|---|---|---|
| **A — panel tab** | a tab in the VS Code terminal panel | chat agent's run-in-terminal tool terminal, *revealed* by a setting | `PROGRESS.md` item 33 (§5 below) |
| **B — OS window** | a Windows Terminal window titled with the venv `pythonw.exe` path | the hook interpreter is a **uv launcher trampoline** | this document (§2–§4) |

Variant B is the one that survived every earlier fix; it is the subject of this document.

---

## 2. Root cause

`<stack venv>\Scripts\pythonw.exe` is **not a real interpreter**. uv creates a 45,568-byte
**launcher trampoline** there (there is no `python*.dll` beside it). The trampoline re-execs the real
interpreter from the venv's `pyvenv.cfg` `home =` directory — and it re-execs the **console**
`python.exe`:

```
C:\git\ad-hoc\mem0-install\.venv\Scripts\pythonw.exe        (trampoline, GUI subsystem)
      └─ re-execs C:\Users\Frank\AppData\Roaming\uv\python\cpython-3.11-windows-x86_64-none\python.exe
                  (console subsystem, no CREATE_NO_WINDOW, no hidden STARTUPINFO)
```

The hook is launched by a **console-less parent** (the Copilot runtime, `copilot-runtime.exe`, which
runs hooks as `pwsh -nop -nol -c '<command>'` with piped stdio). A console-subsystem child of a
console-less parent gets a **brand-new console**, and on this machine **Windows Terminal is the
default console application**, so a Windows Terminal window appears. CPython sets the console title
to `sys.executable` — the trampoline path. That is the exact string in the screenshot.

It fired on **every** hook event rendered by the adapter, which is why it looked like it belonged to
"the agent finishing":

| Hook event | Command rendered |
|---|---|
| `sessionStart` | `…\pythonw.exe dispatcher.py session-start` |
| `userPromptSubmitted` | `…\pythonw.exe dispatcher.py user-prompt` |
| `agentStop` | `…\pythonw.exe dispatcher.py stop` |
| `preCompact` | `…\pythonw.exe dispatcher.py flush --reason pre-compact` |

### Why every earlier instrument missed it

| Instrument | What it measured | Why it was blind to this |
|---|---|---|
| `hooks.jsonl` `console_hwnd` | `GetConsoleWindow()` **inside the dispatcher** | `pythonw.exe` is a GUI-subsystem process, so the dispatcher always reports `0`. The console belongs to the **re-exec'd base `python.exe`** — a *different* process. |
| Process-creation spies on the dispatcher | `subprocess` calls made *by* the adapter | The console is allocated for the **interpreter itself** before the adapter runs; the adapter spawns nothing. |
| Earlier window watchers | windows while *probe* scripts ran | None was ever running at a **real hook event** (the hook lasts ≈0.5 s). |
| `pip`/`venv` assumptions | "`pythonw.exe` never allocates a console" | True for a **real** `pythonw.exe`; false for a **trampoline** that re-execs `python.exe`. |

---

## 3. Evidence (measured, reproducible)

### 3.1 Controlled matrix

`C:\temp\spawn_modes.py` — spawned each interpreter variant from a console-less `pythonw` parent
(exactly like `copilot-runtime.exe`) while CASCADIA/ConsoleWindowClass windows were watched:

| Mode | Interpreter spawned | Visible console window |
|---|---|---|
| `w` | `<venv>\Scripts\pythonw.exe` (**what the hooks used**) | **1 NEW Windows Terminal, title = the venv `pythonw.exe` path** |
| `e` | `<venv>\Scripts\python.exe` + `STARTF_USESHOWWINDOW`/`SW_HIDE` | none |
| `bw` | `<uv home>\pythonw.exe` (real GUI interpreter) | none |
| `be` | `<uv home>\python.exe` + `SW_HIDE` | none |

### 3.2 Live capture at a real turn end

Window watcher (`C:\temp\windowwatch.ps1` → `C:\temp\hookwin.csv`) recorded:

```
20:25:59.380,hwnd=1117920,pid=17228,WindowsTerminal,CASCADIA_HOSTING_WINDOW_CLASS,C:\git\ad-hoc\mem0-install\.venv\Scripts\pythonw.exe
20:25:59.383,hwnd=397270,pid=10064,python,PseudoConsoleWindow,
```

At the same moment `hooks.jsonl` gained the `stop` record (`console_hwnd: 0`), and the window was
already gone when inspected seconds later — a transient console, exactly as reported.

### 3.3 Layout facts

```
<venv>\Scripts\python.exe    45,568 B      <- trampoline
<venv>\Scripts\pythonw.exe   45,568 B      <- trampoline
<uv home>\python.exe         91,648 B      <- real CPython (console)
<uv home>\pythonw.exe        90,112 B      <- real CPython (GUI)
<venv>\pyvenv.cfg:
    home = C:\Users\Frank\AppData\Roaming\uv\python\cpython-3.11-windows-x86_64-none
    implementation = CPython
    uv = 0.11.13
```

---

## 4. The fix

### 4.1 Code change — `adapter\mem0_adapter\platforms.py`

`hook_python()` now runs every chosen `pythonw.exe` (or `python.exe`) through a trampoline guard:

```python
    if base.lower() == "pythonw.exe":
        return _unwrap_trampoline(python_exe, warnings)
    candidate = os.path.join(os.path.dirname(python_exe), _pythonw_name(base))
    if mode == "pythonw":
        return _unwrap_trampoline(candidate, warnings)   # explicit: the caller accepts the risk
    if os.path.isfile(candidate):
        return _unwrap_trampoline(candidate, warnings)
```

and three new helpers:

```python
def _has_python_dll(directory: str) -> bool:
    """True when ``directory`` looks like a real CPython install (``python3XX.dll`` beside it)."""
    try:
        names = os.listdir(directory)
    except OSError:
        return False
    return any(n.lower().startswith("python") and n.lower().endswith(".dll") for n in names)


def _venv_home(scripts_dir: str) -> str | None:
    """Return the ``home =`` path of the venv whose ``Scripts`` directory is ``scripts_dir``."""
    cfg = os.path.join(os.path.dirname(scripts_dir), "pyvenv.cfg")
    try:
        with open(cfg, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                key, sep, value = line.partition("=")
                if sep and key.strip().lower() == "home":
                    return value.strip() or None
    except OSError:
        return None
    return None


def _unwrap_trampoline(exe: str, warnings: list[str] | None) -> str:
    """Return a real interpreter for ``exe``, skipping a venv launcher trampoline (PROGRESS 34)."""
    scripts_dir = os.path.dirname(exe)
    if not os.path.isfile(exe) or _has_python_dll(scripts_dir):
        return exe  # real interpreter (or nothing to check): leave it alone
    home = _venv_home(scripts_dir)
    if home:
        real = os.path.join(home, os.path.basename(exe))
        if os.path.isfile(real) and _has_python_dll(home):
            message = (
                f"platforms: {exe} is a launcher trampoline (no python*.dll beside it); "
                f"hooks use the real interpreter {real} instead, because the trampoline "
                f"re-execs a console python.exe and Windows then shows a terminal window per hook."
            )
            if warnings is None:
                warnings = []
            warnings.append(message)
            return real
    return exe
```

**Why the base interpreter is sufficient:** the adapter (`adapter\mem0_adapter\*.py`) imports only
the **standard library** plus the vendored core, so it needs no venv packages. The MCP servers
(`mem0_mcp.py`, `conversation_mcp.py`) keep using the venv through `mcp.json` — untouched.

### 4.2 Tests — `tests\unit\test_pythonw_stdio.py`

| ID | Asserts |
|---|---|
| **TC-PYW-22** | A fake uv venv (trampolines + `pyvenv.cfg` `home = <base>` where `<base>` has `python311.dll`) resolves to `<base>\pythonw.exe`, and `warnings` mentions "trampoline". An explicit `pythonw` argument is unwrapped too (that was the live hooks form). |
| **TC-PYW-23** | An interpreter that has `python*.dll` beside it is returned unchanged with no warning; POSIX paths and the `py` launcher are never rewritten. |

### 4.3 Live apply (the exact commands)

```powershell
$hooks = Join-Path $env:USERPROFILE '.copilot\hooks\mem0-adapter.json'
Copy-Item $hooks "$hooks.bak-trampoline-20261210" -Force          # backup first

$env:PYTHONPATH = 'C:\git\mem0-companion\adapter;C:\git\mem0-companion\adapter\core'
& C:\git\mem0-companion\.venv\Scripts\python.exe `
    C:\git\mem0-companion\adapter\mem0_adapter\install.py render-write `
    --python "C:\git\ad-hoc\mem0-install\.venv\Scripts\python.exe" `
    --dispatcher "C:\git\mem0-companion\adapter\mem0_adapter\dispatcher.py" `
    --coverage medium --target $hooks --force true
```

Expected output:

```json
{
  "hook_python_resolved": "C:\\Users\\Frank\\AppData\\Roaming\\uv\\python\\cpython-3.11-windows-x86_64-none\\pythonw.exe",
  "status": "written",
  "warnings": ["platforms: C:\\git\\ad-hoc\\mem0-install\\.venv\\Scripts\\pythonw.exe is a launcher trampoline (no python*.dll beside it); hooks use the real interpreter … instead, …"]
}
```

Resulting `~\.copilot\hooks\mem0-adapter.json` — 1,601 B, **4 camelCase keys**, every command on the
real interpreter:

```json
"sessionStart"        -> "...\uv\python\cpython-3.11-windows-x86_64-none\pythonw.exe" "C:\git\mem0-companion\adapter\mem0_adapter\dispatcher.py" session-start
"userPromptSubmitted" -> "...\pythonw.exe" "...\dispatcher.py" user-prompt
"agentStop"           -> "...\pythonw.exe" "...\dispatcher.py" stop
"preCompact"          -> "...\pythonw.exe" "...\dispatcher.py" flush --reason pre-compact
```

`install.ps1 -Force` re-renders the same way, so the fix **survives reinstall** (it lives in the
renderer, not in the installed file).

---

## 5. Related settings change (variant A — the panel tab)

Not the cause of the OS window, but part of the same complaint and worth remembering. The VS Code
chat agent's run-in-terminal tool terminal was **revealed in the panel** because of a non-default
user setting:

```js
// VS Code 1.149.0, out\vs\workbench\workbench.desktop.main.js
_handleTerminalVisibility(e,t){
  let i=!!this._chatWidgetService.getWidgetBySessionResource(t);
  this._configurationService.getValue("chat.tools.terminal.outputLocation")==="terminal" && i &&
    (this._terminalService.setActiveInstance(e.instance), this._terminalService.revealTerminal(e.instance,!0))
}
```

`%APPDATA%\Code\User\settings.json`:

```jsonc
"chat.tools.terminal.outputLocation": "chat",            // was "terminal"; VS Code default is "chat"
"chat.tools.terminal.terminalProfile.windows": {          // pins the tool terminal's shell
    "path": "C:\\Program Files\\PowerShell\\7\\pwsh.exe"
},
"terminal.integrated.enablePersistentSessions": false,    // already set by the user; stops revival
```

Two facts worth remembering:

- **`chat.agent.terminal.showOnRun` does not exist in VS Code 1.149** (0 occurrences in the
  workbench bundle). Setting it (as an earlier mitigation did) does nothing.
- `terminal.integrated.focusAfterRun` is an **accessibility** setting for *Terminal: Run Selected
  Text In Active Terminal*; it is unrelated to the pop-up.

---

## 6. Verification (what was measured after the fix)

| Check | Result |
|---|---|
| Real rendered hook command (base `pythonw` + `dispatcher.py stop`, piped stdin, temp `MEM0_CODE_DATA_DIR`) | **rc 0**, empty stdout/stderr, `evidence.sqlite3` + `provenance.db` + `logs` created, **0 visible console windows** |
| Window watcher during live turns after the fix | no new CASCADIA/ConsoleWindowClass windows |
| `hooks.jsonl` after the fix | `session-start`, `user-prompt`, `stop` records keep arriving, `console_hwnd: 0`, e.g. `20:30:47 stop…`, `20:31:53 stop…` |
| `tests\unit` + `tests\fault` | **514 passed, 0 failed** |
| `scripts\sync_core.py --check` | **OK** (vendored core untouched) |
| Qdrant `points_count` | **11** (unchanged; no data touched) |
| User observation | "it seems the fix worked" |

---

## 7. Rollback

```powershell
git -C C:\git\mem0-companion checkout -- adapter/mem0_adapter/platforms.py tests/unit/test_pythonw_stdio.py
Copy-Item ~\.copilot\hooks\mem0-adapter.json.bak-trampoline-20261210 ~\.copilot\hooks\mem0-adapter.json -Force
```

Then re-run the render (with the reverted code) or leave the restored file. The console windows
return — nothing else changes.

---

## 8. If it ever comes back — how to re-diagnose in minutes

1. **Check the interpreter in the hooks file.** Any `pythonw.exe` whose directory has **no
   `python*.dll`** is a trampoline:
   ```powershell
   $o = Get-Content ~\.copilot\hooks\mem0-adapter.json -Raw | ConvertFrom-Json
   $o.hooks.PSObject.Properties | ForEach-Object { $_.Value[0].hooks[0].command }
   ```
2. **Prove the mechanism** with `C:\temp\spawn_modes.py` (runs a variant from a console-less parent
   and lets an external watcher look for windows).
3. **Catch it live**: start `C:\temp\windowwatch.ps1 -Seconds 120 -Out C:\temp\hookwin.csv` and run a
   turn. Expect either nothing (fixed) or a `CASCADIA_HOSTING_WINDOW_CLASS` row titled with a
   shell path (creator named in the title).
4. **Do not trust `console_hwnd`** in `hooks.jsonl` to detect this class of bug: it reports the
   *dispatcher's* console, not the interpreter's.

---

## 9. Data-safety rules that applied (keep applying)

- Never delete/move/rename anything under `C:\git\ad-hoc\mem0-install\storage`,
  `…\data\qdrant-server`, `…\data\qdrant`, or any `*.snapshot`/segment file.
- Never call `delete_all`, `reset()`, `delete_user`, or drop a live collection.
- Do not stop/restart Qdrant except through the `QdrantServer` scheduled task.
- No live integration tests (`tests\integration`, `tests\eval`, anything gated on `QDRANT_UP`); use
  `tests\unit` and `tests\fault`.
- Baseline: `(Invoke-RestMethod http://127.0.0.1:6333/collections/mem0).result.points_count` = **11**.
- Do not edit `adapter\core\*` (generated; `scripts\sync_core.py --check` must stay green).

---

## 10. One-paragraph summary (for a future reader)

A uv venv's `Scripts\pythonw.exe` is a launcher trampoline that re-execs the console `python.exe`
without a hidden console. The Copilot runtime launches hooks from a console-less parent, so Windows
allocated a new console for every hook and Windows Terminal displayed a window titled with the venv
`pythonw.exe` path — the "terminal pops up when the agent finishes". The adapter's
`platforms.hook_python()` now detects a trampoline (no `python*.dll` beside the exe), reads
`pyvenv.cfg` `home`, and renders the hooks against the real GUI `pythonw.exe` from that directory.
The hooks file is re-rendered with `install.py render-write --coverage medium --force true`; the fix
persists across reinstalls because it lives in the renderer. Separately, the chat tool terminal's
panel reveal was turned off with `chat.tools.terminal.outputLocation: "chat"` and its shell pinned
with `chat.tools.terminal.terminalProfile.windows`.
