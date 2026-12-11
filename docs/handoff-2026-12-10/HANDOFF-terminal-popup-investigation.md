# HANDOFF — "a terminal pops up when the agent finishes" (investigation state, 2026-12-10)

| | |
|---|---|
| **Date stamp** | 2026-12-10 |
| **Status** | **OPEN.** Two real defects were found and fixed; the reported pop-up persists. This document is the complete state so the next agent does not repeat eliminated work. |
| **Product repo** | `C:\git\mem0-companion`, branch `master`, head `56e73e6` |
| **Stack** | `C:\git\ad-hoc\mem0-install` (venv + Qdrant 6333 + LLM 3030) |
| **Editor** | VS Code 1.149.0 (Stable), workspace `mem0-companion.code-workspace` (2 folders) |

---

## 1. The project goal (context you need)

`mem0-companion` is a **local-only Mem0 memory adapter for the GitHub Copilot harness** (VS Code chat
target + Copilot CLI): hooks at `sessionStart` / `userPromptSubmitted` / `agentStop` / `preCompact`
capture the transcript, inject recalled memories, and keep a provenance registry. Everything is
documented in `docs\handoff-2026-12-09\{SPEC,DESIGN,TEST-PLAN}.md` (186+ test cases) and
`docs\handoff-2026-12-10\FIX-*.md`.

**This handoff is not about memory correctness.** It is about a *visual* defect the user sees while
using the adapter: **a terminal window/tab appears when an agent turn finishes.**

---

## 2. The wrong behaviour (exact description we have)

- It appears **at the end of an agent turn** ("when the agent completes the chat"), and occasionally at
  session start / first prompt.
- Earlier (before 2026-12-09) it was a real **console window** that lingered 5–10 minutes.
- The user's screenshot (2026-12-10) shows a **VS Code terminal panel** whose tab is titled with a path:
  `C:\git\ad-hoc\mem0-install\…`, tooltip reading
  `Default: C:\git\ad-hoc\mem0-install\.venv\Scripts\pythonw.exe  ctrl+alt+1`.
  ⇒ the terminal's **shell** is `…\.venv\Scripts\pythonw.exe` (an interpreter-path shell, not a shell profile).
- It **persists after**: closing the tab, `Terminal: Kill All Terminals`, starting a new chat session,
  reloading the window, and setting the default terminal profile back to PowerShell.

## 3. What is proven about the adapter (measurements, not opinions)

| # | Measurement | Command / artefact | Result |
|---|---|---|---|
| P1 | Hook processes own **no console** | every record in `~\.mem0\vscode-copilot-plugin\logs\hooks.jsonl` now carries `console_hwnd` + `ppid` | **`console_hwnd: 0`** on session-start, stop, user-prompt |
| P2 | The `stop` path spawns nothing that can show a console | in-process spy on `subprocess.run`/`Popen`, `dispatcher.main(["stop"])` under `pythonw` | 4× `git` = `CREATE_NO_WINDOW` (`134217728`); 1× worker = `520` (`DETACHED_PROCESS|CREATE_NEW_PROCESS_GROUP`); **no `ver`**, **no `shell=True`** |
| P3 | `config.load_config()` spawns nothing | same spy | zero spawns after `56e73e6` |
| P4 | A console child of `pythonw` is **invisible** even when a console is allocated | child prints `GetConsoleWindow()` + `IsWindowVisible()` | hwnd `1445586`, **visible `false`** (both with all stdio redirected and with stderr inherited) |
| P5 | Launching the MCP servers the way the editor does produces **no window** | timed A/B: `venv\python.exe` then `venv\pythonw.exe` running `conversation_mcp.py`, from a `pythonw` parent, window watcher running | **no window captured in either launch** |
| P6 | Hooks file is correct | `~\.copilot\hooks\mem0-adapter.json` | exactly 4 camelCase keys, all commands start with `…\.venv\Scripts\pythonw.exe`, timeouts 6/6/3/3 |
| P7 | The hook path cannot create a terminal on either executor | VS Code 1.149.0 `extensions\copilot\dist\extension.js` (`_spawn` → `child_process.spawn(powershell.exe -ExecutionPolicy Bypass -NoProfile -NoLogo -Command <cmd>, {stdio:"pipe"})`) for VS Code chat sessions; live process capture `copilot-runtime.exe → pwsh.exe -nop -nol -c '<cmd>'` (+ `conhost 0x4`) for CLI/SDK sessions | **no terminal in either path** — the pop-up is not a hook artifact |
| P8 | The pop-up is the chat *run-in-terminal tool* terminal being **revealed by a setting** | workbench `_handleTerminalVisibility`: `getValue("chat.tools.terminal.outputLocation")==="terminal" && i && (setActiveInstance(...), revealTerminal(instance,true))` | **creator named**: `RunInTerminalTool`; revealed only when that setting is `"terminal"` (default `"chat"`) |
| P9 | The pythonw shell came from the default terminal profile | registered setting `chat.tools.terminal.terminalProfile.windows` ("The terminal profile to use on Windows for chat agent's run in terminal tool", default `null` ⇒ fall back to the default profile) | at screenshot time the default profile resolved to `…\.venv\Scripts\pythonw.exe`; now PowerShell |
| P10 | Why it survived close/kill/reload | 02:42 `state.vscdb.backup` → `terminal.integrated.bufferState`: tool terminals persist as `{hideFromUser:true, forcePersist:true, icon:"chat-sparkle", executable:"…pwsh.exe"}`; `terminal.integrated.enablePersistentSessions` defaulted to `true` | revived on every load until the user set it to `false` (settings.json mtime 19:16:18) |
| P11 | Two earlier "mitigations" were inert | `chat.agent.terminal.showOnRun` = **0 occurrences** in the 1.149 workbench bundle; `terminal.integrated.focusAfterRun` is an accessibility setting for *Run Selected Text In Active Terminal* (NLS 30829) | neither could have suppressed the pop-up |

**Conclusion:** the adapter's hook path does not create the pop-up. The remaining cause is on the
**editor / launcher side**.

## 4. Hypotheses already tested and ELIMINATED (do not redo)

| Hypothesis | How it was tested | Result |
|---|---|---|
| Double event registration (both hook spellings) spawned two consoles | `logs\hooks.jsonl` timestamps before/after the single-spelling fix | eliminated (fixed, see §5; had no effect on the pop-up) |
| `git` subprocesses from `Memory` repo resolution | spy showed 4 unflagged spawns → fixed with `CREATE_NO_WINDOW` | **fixed** but **not** the visible cause (P4) |
| `platform.system()`/`release()` shelling out to `cmd /c ver` on every `config.load_config()` | spy + per-helper probes in fresh processes | **fixed** but **not** the visible cause (P4) |
| MCP servers launched with `python.exe` create a console | timed launch from a GUI parent (P5) | no window |
| A persisted terminal in workspace state references pythonw | copied `state.vscdb` (live file is locked) and searched | **no `pythonw` literal** in terminal/chat state |
| A task or launch config opens it | searched both workspace folders for `tasks.json`, `launch.json`, and the `.code-workspace` `tasks` block | **none exist** |
| The default terminal profile is pythonw | `settings.json` | now `terminal.integrated.defaultProfile.windows = "PowerShell"`; the profiles block has **no** pythonw entry — **problem persists anyway** |
| Chat terminal bound to the old session | `Terminal: Kill All Terminals` + new chat session + reload | problem persists |
| `chat.agent.terminal.showOnRun = false` would hide the pop-up | read the 1.149 workbench bundle | **eliminated — the setting does not exist** (0 occurrences); the earlier change was inert |
| `terminal.integrated.focusAfterRun = "terminal"` reveals the panel | setting schema + NLS 30829 | **eliminated —** it only affects *Terminal: Run Selected Text In Active Terminal* (accessibility) |

## 5. Changes shipped for this issue (keep; they are correct even though insufficient)

| Commit | What | Tests |
|---|---|---|
| `f930a41` | `platforms.no_window_kwargs()`; `local_swap._local_git()` (optional rebind of the vendored `_git`) | TC-PYW-11..15 |
| `56e73e6` | `config._machine_label()` / `_new_machine_id()` without `platform.*`; **`console_hwnd` + `ppid` added to every hook record** | TC-PYW-16..21 |

Also shipped earlier (unrelated to the pop-up, but part of the same period): single camelCase hook
spelling; `pythonw.exe` for hook commands; None-stdio guards; transcript resolver; LLM provider
(dual-dialect `auto`).

## 6. What "maybe helped a bit"

Honest answer: **nothing measurably changed the pop-up**. The two fixes removed real spawns and made
the hook path provably clean, but the user still reports the same pop-up after both. Treat every
"improvement" claim in earlier notes as unverified until measured with one of the instruments in §8.

## 7. Environment facts a next agent must know

1. **The stack venv `python.exe` is a `uv` shim**: `…\.venv\Scripts\python.exe` re-execs
   `C:\Users\Frank\AppData\Roaming\uv\python\cpython-3.11-…\python.exe`. Any launch produces a
   **two-process chain**; the inner process is the real interpreter. This matters when attributing
   windows and when reading process lists.
2. **MCP servers are started by `copilot-runtime.exe`** (observed pid 22952 at 03:16:31Z), not by
   `Code.exe` directly:
   `python.exe mem0_mcp.py` and `python.exe conversation_mcp.py`, each followed by a uv-python child.
3. **Flush workers are started as `pythonw.exe flush_worker.py`** (detached); several were observed in
   one minute — idempotency holds (nothing-to-flush), but they are frequent.
4. Relevant VS Code settings (user `settings.json`):
   - `"chat.agent.terminal.showOnRun": false` (set during the investigation)
   - `"chat.tools.terminal.outputLocation": "terminal"`
   - `"terminal.integrated.focusAfterRun": "terminal"`
   - `"terminal.integrated.defaultProfile.windows": "PowerShell"` (profile paths: pwsh, cmd, Git Bash)
   - `"terminal.integrated.enablePersistentSessions"` is **not set** (default `true`).
5. Workspace state (`…\workspaceStorage\44cd269c97edb66c56574a897398d2c4\state.vscdb`) contains
   `terminal.integrated.layoutInfo` (7 tabs), `chat.terminalSessions` (6 entries for chat session
   `e489282e…`), `terminalChat.toolSessionMappings` (1 entry). **No pythonw literal.**
6. The Qdrant store was separately repointed/fixed on 2026-12-10 — see `PROGRESS.md` item 30 and
   User-Manual §7.5. Do not conflate that with this issue.

## 8. Instruments already built (reuse them; paths are real)

| Script | What it captures | Notes |
|---|---|---|
| `C:\temp\windowwatch.ps1` | every **new visible top-level window**: ts, hwnd, pid, process, class, title | validated against Notepad |
| `C:\temp\eventwatch.ps1` | WMI process-creation events + windows | process part was unreliable (0 rows); window part works |
| `C:\temp\ptywatch.ps1` | new `python/pythonw/pwsh/conhost/OpenConsole` with **resolved parent** every 120 ms | produced the `copilot-runtime.exe` evidence |
| `C:\temp\spawn_audit.py` | per-helper spawn probe under pythonw | platform/`ver` evidence |
| `C:\temp\qdrant-repoint.ps1` | Qdrant storage recovery (needs elevation) | unrelated; do not run casually |

Hook-side diagnostics: `logs\hooks.jsonl` now has `console_hwnd` + `ppid` on every record.

## 9. Remaining unknowns and the recommended next steps (ranked)

1. **Name the creator from VS Code's own logs.** Set `Developer: Set Log Level…` → **Trace** for
   *Window* / *Extension Host* / *Terminal*, reproduce, then read
   `%APPDATA%\Code\logs\<yyyymmddThhmmss>\window*\renderer.log`, `main.log`, `exthost.log` for
   "terminal" / "pty" / "pythonw". This should name the extension id or command that opens it.
2. **Enumerate terminals with creation options.** A 30-line throwaway VS Code extension can log
   `vscode.window.terminals.map(t => ({ name: t.name, options: t.creationOptions }))` on
   `onDidOpenTerminal`. `creationOptions.shellPath` / `shellArgs` / `env` will identify the exact shell
   and the caller. This is the most direct evidence available.
3. **Check `chat.tools.terminal.*` and `terminal.integrated.tabs.*` settings** (not yet inspected):
   especially `terminal.integrated.tabs.title` (a value of `process`/`shell` changes the tab label) and
   any `chat.tools.terminal` profile/shell override.
4. **Fresh-workspace experiment** (no editor restart needed): `File → Open Folder` → `C:\temp`. If the
   pop-up disappears there, the cause is workspace-scoped state/extension activation; if it appears,
   it is global (an extension or the chat runtime).
5. **`terminal.integrated.enablePersistentSessions: false`** — the user has not confirmed trying this.
   If the tab stops returning with it off, it was a revived session.
6. **Clear stale chat-terminal keys** with the editor **closed**:
   `…\workspaceStorage\44cd269c97edb66c56574a897398d2c4\state.vscdb` →
   delete `chat.terminalSessions`, `terminalChat.toolSessionMappings` (backup first). The user cannot
   close the editor right now; treat as last resort.
7. **Check the Python extension**: whether an interpreter-named terminal is opened by an activation
   event, and `"python.terminal.activateEnvironment"` behaviour. A terminal whose *shell* is
   `…\.venv\Scripts\pythonw.exe` is characteristic of an interpreter-driven terminal, not a shell profile.

## 10. Data-safety rules (non-negotiable, learned the hard way)

- Never delete/move/rename anything under `C:\git\ad-hoc\mem0-install\storage`,
  `…\data\qdrant-server`, `…\data\qdrant`, or `*.snapshot` / segment files.
- Never call `delete_all`, `reset()`, `delete_user`, or drop a live collection.
- Do not stop/restart Qdrant; if you must, use the `QdrantServer` scheduled task (it carries
  `--config-path`), never a bare `qdrant.exe`.
- Do not run live integration tests (`tests\integration`, `tests\eval`, anything gated on `QDRANT_UP`)
  for this issue — they touch the real collection. Use `tests\unit` + `tests\fault`.
- Baseline: `(Invoke-RestMethod http://127.0.0.1:6333/collections/mem0).result.points_count` must stay
  **11**.

## 11. Out of scope / do not touch

- Hook coverage, dispatcher routing, recall output, LLM provider, provenance schema.
- `adapter\core\*` (generated; `scripts\sync_core.py --check` must stay green).
- The open review gaps G1 (self-test wiring), G2/D41 (LLM installer flags), G3 (`doctor` PYTHONPATH),
  G4 (stage-3 questions).

## 12. Definition of closure

Either of these closes the issue, with evidence attached:

- **A.** The creator is named and the fix applied, and **two consecutive** agent turns plus one reload
  produce no new terminal tab/window (window watcher CSV empty of new terminal windows; the tab count in
  the panel unchanged), or
- **B.** The pop-up is proven to be **expected VS Code behaviour** for a setting the user has
  (e.g. chat terminal panel), documented with the exact setting, and the user accepts it.

Report format: the §3 table re-run, the capture showing the creator (or its absence), the settings
changed, and the two-turn verification result.

---

## Appendix — timeline (UTC, 2026-12-10)

| Time | Event |
|---|---|
| 05:21 | Hooks re-rendered (4 camelCase keys, pythonw) |
| 05:42 | First single-fire record; `console_hwnd: 0` |
| 06:25–06:41 | Qdrant wrong-store incident (separate; fixed via `config.yaml` + task) |
| 07:43 | Hook record from agent turn in `D:\git\copilot\ad-hoc-1`, `console_hwnd: 0` |
| 02:59 (local) | Window watcher captured one WT window during **our own A/B test**, not a turn |
| 03:16 (local) | Reload capture: MCP servers spawned by `copilot-runtime.exe`; flush workers by `pythonw` |

---

## 13. ROOT CAUSE AND FIX (appended 2026-12-10 ~20:05 local, second takeover)

**The pop-up is expected VS Code behaviour for a setting the user had** (closure option B) **and it is
now fixed by settings only** — no adapter code was changed.

Creator: the **chat agent's run-in-terminal tool** (`RunInTerminalTool`). VS Code reveals its terminal
only when a non-default setting says so:

```js
// out\vs\workbench\workbench.desktop.main.js (VS Code 1.149.0)
_handleTerminalVisibility(e,t){
  let i=!!this._chatWidgetService.getWidgetBySessionResource(t);
  this._configurationService.getValue("chat.tools.terminal.outputLocation")==="terminal" && i &&
    (this._terminalService.setActiveInstance(e.instance), this._terminalService.revealTerminal(e.instance,!0))
}
```

| Setting | Description (NLS) | Default | This PC (before) |
|---|---|---|---|
| `chat.tools.terminal.outputLocation` | 31364 *"Where to show the output from the run in terminal tool."* — `"terminal"` = 31365 *"Reveal the terminal in the panel or editor in addition to chat."*, `"chat"` = 31363 *"Reveal the terminal output within chat only."* | `"chat"` | **`"terminal"`** |
| `chat.tools.terminal.terminalProfile.windows` | 31376 *"The terminal profile to use on Windows for chat agent's run in terminal tool."* | `null` (⇒ default profile) | unset |
| `terminal.integrated.enablePersistentSessions` | persist/revive terminal processes across reloads | `true` | set `false` by the user at 19:16:18 |

Why the tab's shell was `…\.venv\Scripts\pythonw.exe`: the tool terminal took its shell from the
**default terminal profile** (the per-tool pin above was unset) and at screenshot time the default
profile resolved to pythonw. Why it came back after closing the tab / `Kill All Terminals` / reload:
tool terminals are persisted as `{hideFromUser:true, forcePersist:true, icon:"chat-sparkle"}` (visible
in the 02:42 `state.vscdb.backup` → `terminal.integrated.bufferState`) and persistent sessions defaulted
to on, so the tab was revived on every load.

**Fix applied** (`%APPDATA%\Code\User\settings.json`, 3 keys, all reversible):
1. `"chat.tools.terminal.outputLocation": "chat"` — restores the VS Code default; stops the reveal.
2. `"chat.tools.terminal.terminalProfile.windows": {"path": "C:\\Program Files\\PowerShell\\7\\pwsh.exe"}`
   — the tool terminal can never inherit a pythonw (or any other changed) default profile again.
3. `"terminal.integrated.enablePersistentSessions": false` — already present; nothing is revived.

Verified live without a reload: settings.json parses; writing it at 20:02:43 made VS Code re-push
`agent-host-config.json` (mtime 20:02:43.732) with `"defaultShell": "C:\\Program Files\\PowerShell\\7\\pwsh.exe"`.
Qdrant `points_count` = **11** (unchanged).

Measured context (this session): a real SDK turn end at 19:46:20 produced **no** terminal.log line, no
new ConPTY and no layout change — SDK/CLI sessions use hidden agent-host capture terminals
(`hideFromUser`), so the reveal path above applies to the user's **native chat** sessions. Every
agent-host tool command still creates a hidden terminal instance (each logs *"Shell integration failed
to add capabilities within 10 seconds"*); that is by design, not the pop-up.

Remaining confirmation (human): one turn in the native chat UI should show no terminal tab and no panel
reveal; after the next reload nothing should be revived. If the tab still appears, last resort is §9.6
(delete `chat.terminalSessions` + `terminalChat.toolSessionMappings` with the editor closed, backup first).

---

## 14. THE REAL CREATOR — the venv `pythonw.exe` is a uv TRAMPOLINE (appended 2026-12-10 ~20:35)

§13 explained the VS Code **panel tab** variant. The window the user still saw after that change is a
**Windows Terminal window** created by the hook interpreter itself.

**Measured (controlled).** `C:\temp\spawn_modes.py`, run from a console-less `pythonw` parent exactly like
`copilot-runtime.exe`, spawning one interpreter variant at a time, with CASCADIA/ConsoleWindowClass
windows watched:

| Mode | Interpreter spawned | Windows |
|---|---|---|
| `w` | `.venv\Scripts\pythonw.exe` (what the hooks used) | **1 NEW Windows Terminal window, title `C:\git\ad-hoc\mem0-install\.venv\Scripts\pythonw.exe`** |
| `e` | `.venv\Scripts\python.exe` + SW_HIDE | none |
| `bw` | `…\uv\python\cpython-3.11-windows-x86_64-none\pythonw.exe` | none |
| `be` | base `python.exe` + SW_HIDE | none |

**Measured (live).** Window watcher running while a real turn ended:
`20:25:59.380,hwnd=1117920,pid=17228,WindowsTerminal,CASCADIA_HOSTING_WINDOW_CLASS,C:\git\ad-hoc\mem0-install\.venv\Scripts\pythonw.exe`
plus `PseudoConsoleWindow` owned by pid 10064 (a `python` process). The title is the exact string from the
user's screenshot.

**Mechanism.** `.venv\Scripts\pythonw.exe` is a 45,568-byte **uv launcher trampoline** with no
`python*.dll` beside it. It re-execs the **console** `python.exe` of the uv-managed CPython with default
flags. The parent has no console, so Windows allocates a NEW console; Windows Terminal (the default
terminal application on this PC) shows a window, and CPython sets the console title to `sys.executable`
(the venv pythonw path). Every adapter hook event fires it: `sessionStart`, `userPromptSubmitted`,
`agentStop`, `preCompact` — hence "a terminal appears when the agent finishes", plus occasional
session-start/first-prompt windows.

**Why every earlier instrument missed it.** `hooks.jsonl` `console_hwnd` is the **dispatcher's** console
(= 0: `pythonw` is GUI; the console belongs to the re-exec'd base `python.exe`, a different process), and
no window watcher had ever been running at a real hook event.

**Fix (code; survives reinstall).** `adapter\mem0_adapter\platforms.py` → `hook_python()` now calls
`_unwrap_trampoline()`: when the chosen `pythonw.exe` has no `python*.dll` in its directory, read
`home =` from the venv's `pyvenv.cfg` and return `<home>\pythonw.exe` (a real GUI-subsystem interpreter),
appending a warning that names the trampoline and the substitute. The adapter is stdlib-only, so the base
interpreter is sufficient; the MCP servers keep using the venv (`mcp.json`, unchanged).

**Tests.** TC-PYW-22 (fake venv → trampoline unwrapped to `<base>\pythonw.exe`, warning mentions
"trampoline"; an explicit `pythonw` argument is unwrapped too) and TC-PYW-23 (an interpreter with
`python311.dll` beside it is left alone; POSIX and the `py` launcher untouched).

**Live apply.** `install.py render-write --coverage medium --target ~\.copilot\hooks\mem0-adapter.json
--force true` → `hook_python_resolved = C:\Users\Frank\AppData\Roaming\uv\python\cpython-3.11-windows-x86_64-none\pythonw.exe`;
hooks file 1,601 B, 4 camelCase keys, every command on the real interpreter.

**End-to-end.** The real rendered command (base `pythonw` + `dispatcher.py stop`, piped stdin, temporary
`MEM0_CODE_DATA_DIR`) → rc 0, empty stdout/stderr, `evidence.sqlite3` + `provenance.db` + `logs` created,
**0 visible console windows**.

**Suite.** `tests/unit` + `tests/fault`: **514 passed, 0 failed**; `sync_core --check`: OK; Qdrant
`points_count`: **11**.

**Note.** The live hooks file had been rewritten at 20:27:49 (1,149 B, 3 keys, `agentStop` missing — not
by this agent). The render restored the canonical 4-key `medium` set; the 3-key file is preserved at
`mem0-adapter.json.bak-trampoline-20261210`. §13's settings remain in place.
