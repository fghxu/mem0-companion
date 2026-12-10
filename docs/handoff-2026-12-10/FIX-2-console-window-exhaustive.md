# FIX handoff #2 — 2026-12-10 — console window: exhaustive audit and the remaining cause

| | |
|---|---|
| **Date stamp** | 2026-12-10 |
| **Status** | Ready to implement. Supersedes the *scope* of `FIX-git-console-window.md` (that fix is correct and stays). |
| **Repo** | `C:\git\mem0-companion`, branch `master`, head `f930a41` |
| **Scope** | Close the *last* console-allocation source, and add the guards that make this class of bug impossible to miss again |
| **Audience** | the coding agent implementing this without further questions |

---

## 1. Why there is a second handoff (read this first)

The first handoff diagnosed **one** spawn (`memory_core._git`, four `git` calls per turn) and that spawn was
real: it allocated a console on every `agentStop`. The agent implemented it correctly (`f930a41`), and I
re-verified it: all four `git` children now carry `CREATE_NO_WINDOW = 0x08000000` (`134217728`).

**It was necessary but not sufficient.** The window still appears because there is a **second,
independent** spawn on the same path that the first analysis never enumerated. The mistake was
methodological: I stopped at the first offender instead of inventorying every process-creation site.

The method below is the acceptance bar for this handoff — and for any future window diagnosis.

---

## 2. How completeness was established

| Step | What was done | Result |
|---|---|---|
| A | Static inventory: every `subprocess.*`, `os.system`, `os.popen`, `os.spawn*`, `ctypes.windll`, `shell=True` under `adapter\` | 7 process-creation sites + 2 `platform.*` call sites; `ctypes` used only for handle queries, never a spawn |
| B | Per-helper probe **under `pythonw.exe`**, each helper in a **fresh process** (the `platform` module caches its probe, so one process can hide a second offender) | `platform.system()` → spawns `ver`; `platform.release()` alone in a fresh process → **also** spawns `ver`; `platform.machine()`, `platform.node()`, `sys.getwindowsversion()`, `socket.gethostname()` → no spawn |
| C | Per-entry-point spy (in-process `subprocess.run`/`Popen` recorder) run under `pythonw`: `dispatcher.main(["stop"])`, `dispatcher` other actions, `flush_worker` main with a prepared handoff, `conversation_mcp` initialize | complete spawn table in §3 |
| D | Flag decoding of every observed value | `0x08000000` `CREATE_NO_WINDOW`; `0x208` = `DETACHED_PROCESS(0x8)` + `CREATE_NEW_PROCESS_GROUP(0x200)` |

One caveat on the recorder: `subprocess.run` delegates to `Popen`, so a single real process appears as two
records (`run` + `Popen`). Count **pairs**, not records.

---

## 3. Complete spawn inventory — hook path

| # | Trigger | Call site | Spawn | Flags observed | Window? | Status |
|---|---|---|---|---|---|---|
| 1 | **every `config.load_config()`** → every hook event | `config.py:444 _machine_label()` ← `config.py:424 _machine_id()` ← `platform.system()` (and `platform.release()`) | `cmd /c ver` (`shell=True`) | **none** | **YES** | **OPEN — this handoff** |
| 2 | `agentStop`, `sessionStart`, `userPrompt`, worker | `memory_core._git` **rebound** to `local_swap._local_git` (`local_swap.py:478`, `OPTIONAL_REBINDINGS` line 515) | 4 × `git -C …` | `134217728` = `CREATE_NO_WINDOW` | no | **FIXED (`f930a41`), re-verified** |
| 3 | `agentStop`, idle/periodic flush | `hook_runner.py:118 _launch_handoff()` via `detached_process_kwargs()` | `pythonw.exe flush_worker.py <handoff>` | `520` = `DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP` | no | safe (asserted in TC-PYW-21) |
| 4 | `warm_bridge` only | `bridge.py:269 spawn_bridge()` | `pythonw.exe bridge.py` | `DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP` + `STARTF_USESHOWWINDOW`/`SW_HIDE` | no | safe (not on the default path) |
| 5 | install only | `install.py:253 self_test_hook()` | `<hook python> dispatcher.py session-start` | none (parent is the installer console) | n/a | out of scope |
| 6 | never (telemetry hard-disabled) | `telemetry.py:566` | — | none | no | dead code; do not touch |
| 7 | never | `bridge.py:72-78 ctypes.windll` | none — `OpenProcess`/`GetExitCodeProcess`/`CloseHandle` | — | no | safe |

Worker note: a real flush also calls `config.load_config()` inside the worker, so item 1 fires there too —
fixing it once covers dispatcher **and** worker.

---

## 4. The remaining defect (evidence)

`adapter\mem0_adapter\config.py`:

```python
def _machine_label() -> str:          # line 444
    import platform
    return f"{platform.system()} {platform.release()} {platform.machine()}"    # line 447
```

`platform.system()` and `platform.release()` are not pure: on Windows they run `cmd /c ver` through a
shell. Measured under `pythonw.exe`:

| Probe (fresh process each time) | Spawn |
|---|---|
| `platform.system()` | `ver`, `shell=True`, `creationflags: None` |
| `platform.release()` (called first) | `ver`, `shell=True`, `creationflags: None` |
| `platform.machine()` / `platform.node()` / `sys.getwindowsversion()` / `socket.gethostname()` | none |

`_machine_label()` is called from `_machine_id()` (line 424) on the `INSERT OR IGNORE INTO machines` row —
inside **`config.load_config()`**, which every entry point calls: dispatcher (all four actions), the flush
worker, the conversation MCP. That is the window still seen at `agentStop`.

Direct proof of the call-site chain:

```
pythonw -c "<spy>; config.load_config()"   →   ver  (shell=True, flags None) ×1 process
```

`cmd.exe` is console-subsystem; with a console-less `pythonw` parent Windows gives it a **new console** —
identical mechanism to `git`, one level up the stack.

---

## 5. Fix

### 5.1 `config.py` — subprocess-free label and id

```python
def _machine_label() -> str:
    """OS label without `platform.*` (it shells out to `ver` on Windows → console window)."""
    if os.name == "nt":
        v = sys.getwindowsversion()
        arch = os.environ.get("PROCESSOR_ARCHITECTURE", "unknown")
        return f"Windows {v.major}.{v.minor}.{v.build} ({arch})"
    try:
        u = os.uname()
    except AttributeError:                       # pragma: no cover - non-POSIX exotic
        return f"{os.name} (unknown)"
    return f"{u.sysname} {u.release} ({u.machine})"


def _new_machine_id() -> str:
    node = re.sub(r"[^a-z0-9-]+", "-", socket.gethostname().lower()).strip("-")
    suffix = uuid.uuid4().hex[:8]
    return f"{node or 'machine'}-{suffix}"
```

Notes: the label is informational (registry `machines.label`); existing rows keep their old value, so no
migration is needed. `socket.gethostname()` replaces `platform.node()` — same value, no probe. Keep the
`import platform` lines deleted from this module entirely.

### 5.2 Hard rule

**No `platform.system/release/uname/win32_ver/node/processor/architecture` anywhere on the hook path**
(`adapter\mem0_adapter\*.py` and the rebound core). Enforced by a static test, not review.

### 5.3 Do NOT

- Do not edit `adapter\core\*` (generated; `sync_core.py --check` must stay green).
- Do not add `shell=True` anywhere.
- Do not "fix" this by setting `subprocess` defaults globally (`CREATE_NO_WINDOW` on every child) — some
  children legitimately need different flags (the detached worker, the bridge).
- Do not touch the Qdrant restart rule from handoff #1 (always restart via the `QdrantServer` task).

### 5.4 Data-safety rules — non-negotiable (2026-12-10 incident)

On 2026-12-10 a bare `qdrant.exe` start repointed the service at an empty storage directory and the live
memory store appeared to vanish (`PROGRESS.md` item 30, User-Manual §7.5). Nothing in this handoff needs to
touch stored data, so:

1. **Never delete, move, rename or clean anything under** `C:\git\ad-hoc\mem0-install\storage`,
   `…\data\qdrant-server`, `…\data\qdrant`, or any `*.snapshot`/segment file.
2. **Never call** `delete_all`, `reset()`, `delete_user`, or a Qdrant collection delete/drop on the live
   collection — not even "to clean up test data".
3. **Do not stop or restart Qdrant** for this change. If you believe you must, stop and report instead.
4. **Do not run live integration tests** (`tests/integration`, `tests/eval`, or anything gated on
   `QDRANT_UP`) — they read and write the real collection, and one of them previously leaked a fixture into
   the real `frank` scope (`session_id: sess-net07`). Run `tests\unit` and `tests\fault` only.
5. **Baseline assertion:** before you start and after you finish, record
   `(Invoke-RestMethod http://127.0.0.1:6333/collections/mem0).result.points_count` — it must stay **11**.
   A different number means stop and report, do not "repair" it.
6. Belt and braces before any test run: create a snapshot (read-only to the data) with
   `POST http://127.0.0.1:6333/collections/mem0/snapshots` and record the returned snapshot name in your
   report.

---

## 6. Tests — write red first

| ID | Level | Red-first assertion |
|---|---|---|
| **TC-PYW-16** | U | spy `subprocess.run`/`Popen`, then call `config.load_config()` → **zero** spawns (today: one `ver` with `shell=True`) |
| **TC-PYW-17** | U | spy, then call `dispatcher.main(["stop"])` with a payload → every recorded spawn must have `creationflags & CREATE_NO_WINDOW` **or** `creationflags & DETACHED_PROCESS`, and **no** `shell=True` (today: `ver` fails both) |
| **TC-PYW-18** | U | static guard: scan `adapter\mem0_adapter\*.py` for `platform.(system|release|uname|win32_ver|node|processor|architecture)(`, must be **0 matches** (today: 2 in `config.py`) |
| **TC-PYW-19** | U (Windows) | `config._machine_label()` returns a non-empty string containing `Windows`, and spawns nothing |
| **TC-PYW-20** | U | same spy over `flush_worker.main(<prepared handoff>)` (from handoff #1's probe, promoted to a test): no unflagged spawn, no `shell=True` |
| **TC-PYW-21** | U | `hook_runner.detached_process_kwargs()` on Windows returns `DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP`, and `bridge.spawn_bridge` builds a `Popen` kwargs dict containing `DETACHED_PROCESS` + `STARTF_USESHOWWINDOW` (assert the kwargs, do not start a process) |

Cross-cutting requirement: any test that probes a `platform`-like helper must do it in a **fresh
subprocess**, because the module caches its `ver` result — an in-process test can pass while a real hook
still spawns (this is exactly how the first handoff missed `release()`).

Append TC-PYW-16..21 to `docs\handoff-2026-12-09\TEST-PLAN.md` under TC-PYW (append-only; do not renumber).

---

## 7. Diagnostic: never guess next time (required in this change)

Add two fields to the dispatcher's `logs/hooks.jsonl` record, computed at entry, before any work:

```python
import ctypes, os
console = ctypes.windll.kernel32.GetConsoleWindow() if os.name == "nt" else 0
record["console_hwnd"] = int(console)
record["ppid"] = os.getppid()
```

No subprocess, no cost, and it answers the only question that matters when a window appears:

| Observation | Conclusion | Action |
|---|---|---|
| `console_hwnd != 0` at entry | the console was **inherited from the launcher** (harness shell / task / terminal) — no Python-side change can remove that window | change how the hook is launched (or accept it); report the ppid to identify the launcher |
| `console_hwnd == 0` and every spawn is flagged | the window is **not ours** — likely the Copilot CLI/session process (the "Session finished" notification in VS Code) | identify the owning process, do not touch the adapter |
| `console_hwnd == 0` and an unflagged spawn exists | ours | fix that spawn and add it to §3 |

This is the part that turns "the window still appears" into a measurable fact instead of another guess.

---

## 8. Verification

| # | Check | Expected |
|---|---|---|
| 1 | TC-PYW-16..21 red before, green after | 6 new cases |
| 2 | `pytest tests\unit tests\fault -q` — **scoped on purpose**, no live integration tests | previous unit+fault count + 6, 0 failures |
| 3 | `sync_core.py --check` | OK, no drift |
| 4 | instrumented `dispatcher.main(["stop"])` under pythonw (re-run handoff #1's probe) | **zero** unflagged spawns; only the detached worker remains |
| 5 | instrumented `config.load_config()` | zero spawns |
| 6 | real turn, then `logs\hooks.jsonl` | every record now carries `console_hwnd` and `ppid`; `console_hwnd` is `0` |
| 7 | manual | no window at the end of a turn |
| 8 | re-install (`install.ps1 -WhatIf`, then `-Force`) | exit 0, `Install complete.`, hooks file still 4 camelCase keys + `pythonw` |
| 9 | live collection count before/after everything | both **11** (see §5.4) |

---

## 9. Out of scope

- Review gaps G1 (wire `install.self_test_hook`), G2/D41 (LLM installer flags), G3 (`doctor` PYTHONPATH),
  G4 (stage-3 questions) — unchanged.
- The `ver`/`git` findings do not change hook coverage, dispatcher routing, recall output or the LLM path.
- Qdrant storage rule (handoff #1, `PROGRESS.md` item 30) — unchanged.

---

## 10. Risks & rollback

| Risk | Mitigation |
|---|---|
| Label format changes for future `machines` rows | the column is informational; existing rows untouched; no migration |
| `os.uname()` absent on an exotic POSIX | guarded with `AttributeError` + fallback string |
| Static guard too broad (e.g. legitimate `platform` use later) | the guard scans only `adapter\mem0_adapter`; a future need can add an explicit allow-list entry with a comment |
| Behaviour change beyond flags | none: label/id values only, and `_new_machine_id()` keeps the same shape (`<node>-<8hex>`) |

Rollback: revert the single commit; nothing else depends on it.

---

## 11. Definition of done / report

- One commit: `fix(config): remove the platform ver subprocess from the hook path (TC-PYW-16..21)`.
- `PROGRESS.md` entry with: the six test IDs, suite counts, `sync_core --check`, the instrumented-stop
  result (number of spawns before/after), and one real `hooks.jsonl` line showing `console_hwnd`/`ppid`.
- Report back the §8 table as command → result, plus the raw `console_hwnd` value observed on a real turn.
  If `console_hwnd != 0`, stop and report it instead of guessing — that means the launcher owns the window.
