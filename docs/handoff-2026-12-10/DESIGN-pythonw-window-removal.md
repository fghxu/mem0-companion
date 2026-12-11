# DESIGN — removing the `pythonw.exe` window from the hook path

**Implementation specification (TDD).** This document is written to be handed to a code agent and
implemented without further questions. It contains the problem statement, the full specification, the
exact code, the complete red-first test suite (verbatim), the acceptance checklist, the rollout and
the rollback.

| | |
|---|---|
| **Date** | 2026-12-10 |
| **Status** | Implemented and verified — reference commit `e81cac5` |
| **Files** | `adapter/mem0_adapter/platforms.py` (implementation), `tests/unit/test_pythonw_stdio.py` (tests), `docs/handoff-2026-12-09/TEST-PLAN.md` (case registry) |
| **Supersedes** | none |
| **Complements** | SPEC §3.10 (R-PYW-01/02/04/05), DESIGN §6.3/§6.4 (interpreter choice, stdio safety) |
| **Records** | `PROGRESS.md` item 34, `FIX-3-terminal-popup-trampoline.md`, `HANDOFF-terminal-popup-investigation.md` §14 |
| **Tests** | TC-PYW-22 … TC-PYW-29 (8 cases; 6 are red-first for this change, 2 are regression pins) |

---

## 0. How to use this document (code agent)

1. Read §1–§7 (problem, constraints, decisions). Do **not** re-open the alternatives: §7 records why
   they were rejected.
2. Write the tests in §9 **first** and watch them fail for the stated reason (§9.3 matrix, §9.5 protocol).
3. Implement §8 exactly; copy the code in §8.2 (it is the reference implementation).
4. Run the acceptance checklist in §15. Done = every box ticked.
5. Apply to the live machine with §11, then verify with §10.

**Hard rules (violations are defects):**

- Do **not** edit `adapter/core/*` — it is generated; `scripts/sync_core.py --check` must stay green.
- The adapter must stay **standard-library only** (the hook must run on the base interpreter, which
  has no site-packages).
- Do **not** add third-party dependencies, `shell=True`, or new subprocess spawns.
- Do **not** change hook timeouts, coverage levels, event names or the stdio contract.
- Do **not** touch `mcp.json`, the MCP servers, recall, the LLM provider or Qdrant.
- Data safety: never delete/move anything under `C:\git\ad-hoc\mem0-install\storage`,
  `…\data\qdrant-server`, `…\data\qdrant`, or any `*.snapshot`/segment file; never call `delete_all`,
  `reset()`, `delete_user`; do not restart Qdrant except through the `QdrantServer` task; do not run
  `tests/integration`, `tests/eval` or anything gated on `QDRANT_UP`. Baseline:
  `(Invoke-RestMethod http://127.0.0.1:6333/collections/mem0).result.points_count` = **11**.

---

## 1. Problem statement

Every hook event rendered by the adapter (`sessionStart`, `userPromptSubmitted`, `agentStop`,
`preCompact`) produced a **short-lived console window** on Windows, titled with the hook interpreter
path:

```
C:\git\ad-hoc\mem0-install\.venv\Scripts\pythonw.exe
```

It appeared at the end of each agent turn (`agentStop`) and occasionally at session start / first
prompt, lasted ~0.1–0.5 s, and could not be suppressed by closing it, killing terminals, opening a
new chat or reloading VS Code — a fresh one appeared on the next hook event.

### 1.1 Scope

**In scope:** the OS window created by the hook interpreter on Windows, in both hook executors
(VS Code extension host and Copilot CLI runtime).

**Out of scope (different mechanism, already fixed):** the VS Code **panel tab** revealed by the
chat agent's run-in-terminal tool. That is governed by `chat.tools.terminal.outputLocation` (VS Code
default `"chat"`; this machine had `"terminal"`) and is documented in `FIX-3` §5 and `PROGRESS.md`
item 33. Do not conflate the two.

---

## 2. Background — who launches hooks

Both executors launch the adapter as a **process**, never in a terminal:

| Executor | Used by | Launch |
|---|---|---|
| VS Code extension host (`GitHub.copilot-chat`, built-in) | VS Code chat sessions | `child_process.spawn(powershell.exe -ExecutionPolicy Bypass -NoProfile -NoLogo -Command "<hook>", {stdio:"pipe"})` |
| Copilot CLI runtime (`copilot-runtime.exe`; hooks from `~\.copilot\hooks\`) | CLI / SDK sessions | `pwsh.exe -nop -nol -c "<hook>"`, piped stdio |

Both parents are **console-less**. The console decision is made by Windows from (a) the **child's PE
subsystem** and (b) the **launcher's creation flags** — neither of which the adapter can influence
from inside the hook process. The only lever the adapter owns is **which executable the command
string names**.

### 2.1 Windows console rules (the one paragraph that matters)

A PE image declaring `IMAGE_SUBSYSTEM_WINDOWS_CUI` (console) that is created without
`CREATE_NO_WINDOW` / `DETACHED_PROCESS` and without `STARTF_USESHOWWINDOW + SW_HIDE` gets a console.
If the parent has none, Windows **allocates a new one** and the console host shows a window. On
Windows 11 with the default terminal set to *Let Windows decide*, that host is **Windows Terminal**.
An image declaring `IMAGE_SUBSYSTEM_WINDOWS_GUI` (a real `pythonw.exe`) **never** allocates a
console, whatever the launcher does.

Measured on this machine: `HKCU\Console\%%Startup` →
`DelegationConsole = DelegationTerminal = {00000000-0000-0000-0000-000000000000}` (*Let Windows
decide*); a console child created with `SW_HIDE` produced a `ConsoleWindowClass` window that was
**never visible** (`everVisible = 0`) — hiding works on this host, and is irrelevant once the child
is a GUI image.

---

## 3. Root cause

The venv's `pythonw.exe` is **not an interpreter**. uv writes a 45,568-byte **launcher trampoline**
there. The trampoline is itself a **console-subsystem** image (measured: PE subsystem 3) and
re-execs the real interpreter from `pyvenv.cfg` `home =` — specifically the **console**
`python.exe` of the uv-managed CPython, with default flags.

```
BEFORE
copilot-runtime.exe                 (GUI-subsystem, no console)
└─ pwsh.exe -nop -nol -c '…'        (console; hidden by the launcher)
   └─ .venv\Scripts\pythonw.exe     PE subsystem 3 = CONSOLE   ← the trampoline
      └─ re-exec: …\uv\python\cpython-3.11-…\python.exe   CONSOLE, no CREATE_NO_WINDOW
         → Windows allocates a NEW console → Windows Terminal window
           (title = sys.executable = the venv pythonw path)
```

```
AFTER
copilot-runtime.exe
└─ pwsh.exe -nop -nol -c '…'                  (console; hidden)
   └─ …\uv\python\cpython-3.11-…\pythonw.exe   PE subsystem 2 = GUI  → no console, no window
```

### 3.1 Why every earlier instrument missed it

| Instrument | Blind spot |
|---|---|
| `hooks.jsonl` `console_hwnd` (`56e73e6`) | Measured **inside the dispatcher**. `pythonw.exe` is GUI, so it always reports `0`. The console belonged to the *re-exec'd base* `python.exe` — a different process. |
| spies on `subprocess.run`/`Popen` | The console is allocated for the **interpreter itself**, before adapter code runs. |
| 250 ms window polling | A ~100 ms flash can fall between samples. The final capture used **5 ms** sampling. |
| "`pythonw.exe` never shows a console" | True for a real interpreter; **false** for a trampoline that re-execs `python.exe`. |

---

## 4. Requirements

| ID | Requirement | How it is met |
|---|---|---|
| **R-WIN-01** | A hook process must not create a visible console/window on Windows in either executor. | Resolve a **GUI-subsystem** interpreter (§5). |
| **R-WIN-02** | The hook contract must not change: single JSON object on stdout, diagnostics on stderr, never exit non-zero. | Interpreter swap only; no stdio change. |
| **R-WIN-03** | Hook latency must not regress materially (budget 3–6 s; observed ~0.5 s). | No extra work at hook time — resolution happens at **render** time. |
| **R-WIN-04** | The fix must survive reinstall and must not touch `adapter\core\*`. | It lives in `hook_python()`, which `install.ps1` calls via `render-write`. |
| **R-WIN-05** | The adapter must keep working on a stdlib-only interpreter; MCP servers keep the venv. | Adapter imports only stdlib + vendored core; `mcp.json` untouched. |
| **R-WIN-06** | The substitution must be explainable and warn loudly. | One warning in the `warnings` list, printed by the installer (§8.4). |

---

## 5. Specification

### 5.1 Public contract (unchanged signature)

```python
def hook_python(
    python_exe: str,
    *,
    mode: str = "auto",          # "auto" | "python" | "pythonw"  (HOOK_PYTHON_MODES)
    platform: str | None = None, # defaults to sys.platform
    warnings: list[str] | None = None,
) -> str:
```

**Post-conditions:**

- Returns a string path; never raises (except the pre-existing `ValueError` for an invalid `mode`).
- On Windows, any returned `pythonw.exe` is guaranteed to be a **real GUI-subsystem interpreter**
  whenever one could be resolved; otherwise the input is returned unchanged.
- When a substitution happens, exactly one explanatory string is appended to `warnings`
  (creating the list if `warnings is None` does not help the caller — callers pass one; see §8.4).

### 5.2 Algorithm

```
hook_python(exe, mode, platform, warnings):
    validate mode
    if mode == "python":                 return exe          # explicit opt-out (may be console)
    if platform != win32:                return exe          # POSIX unchanged
    base = basename(exe)
    if base not in {python.exe, pythonw.exe}: return exe     # py / uv launchers
    if base == pythonw.exe:
        return _unwrap_trampoline(exe, warnings)             # ← THE FIX
    candidate = join(dirname(exe), pythonw(base))
    if mode == "pythonw":                return _unwrap_trampoline(candidate, warnings)
    if isfile(candidate):                return _unwrap_trampoline(candidate, warnings)
    warn "candidate not found next to …"; return exe          # existing fallback (unchanged)
```

```
_unwrap_trampoline(exe, warnings):
    if not isfile(exe):                          return exe   # nothing to inspect
    if _has_python_dll(dirname(exe)):            return exe   # real interpreter
    home = _venv_home(dirname(exe))              # pyvenv.cfg "home ="
    if home is None:                             return exe   # embedded / odd layout
    real = join(home, basename(exe))
    if not isfile(real):                         return exe   # incomplete base
    if not _has_python_dll(home):                return exe   # not a CPython root
    warnings.append(<exact text, §8.4>)
    return real                                              # the substitution
```

### 5.3 Helper contracts

| Helper | Signature | Contract |
|---|---|---|
| `_has_python_dll` | `(directory: str) -> bool` | True iff `directory` contains a file matching `python*.dll` (case-insensitive). Any `OSError` ⇒ `False`. |
| `_venv_home` | `(scripts_dir: str) -> str \| None` | Reads `<scripts_dir>\..\pyvenv.cfg`; returns the value of the **first** `home =` line, stripped, or `None`. Tolerates CRLF, padding and other keys. Any `OSError` ⇒ `None`. |
| `_unwrap_trampoline` | `(exe: str, warnings: list[str] \| None) -> str` | The algorithm above. Total function: never raises, fails safe by returning `exe`. |
| `_pythonw_name` | `(base: str) -> str` | Existing helper (TC-PYW-02); unchanged; preserves the extension case (`PYTHON.EXE` → `PYTHONW.EXE`). |

### 5.4 Behaviour matrix

| Input situation | Result | Why |
|---|---|---|
| uv venv `Scripts\pythonw.exe`, `home` set, base has DLL | base `pythonw.exe` | the fix |
| uv venv `Scripts\python.exe` | base `pythonw.exe` (sibling + unwrap) | same fix via the `python.exe` entry |
| venv `--copies` (DLL absent beside the stub) | base `pythonw.exe` | same interpreter, GUI; harmless |
| conda env (`python3xx.dll` beside the exe) | unchanged | `_has_python_dll` true |
| embedded / portable Python, no `pyvenv.cfg` | unchanged | no `home` → fail-safe |
| `home` missing the named exe | unchanged | fail-safe |
| `home` without `python*.dll` | unchanged | fail-safe |
| nonexistent input path | unchanged | `isfile` guard |
| `py`, `uv`, other launchers | unchanged | name guard (R-PYW-01) |
| POSIX (`python3`, `/usr/bin/python3`) | unchanged | platform guard |
| `mode="python"` | unchanged (console!) | documented opt-out |
| `mode="pythonw"` | sibling, then unwrap | explicit request still gets a GUI image |
| Uppercase `PYTHONW.EXE` | handled | `_pythonw_name` preserves case (TC-PYW-02) |

### 5.5 Invariants

- One camelCase hook key per event; 4 keys for `medium` (R-HST-01). Unchanged.
- The command is `<interpreter> "<dispatcher>" <action>`; only the interpreter token changes.
- Warning text is appended **once per call** (§9, TC-PYW-28).

### 5.6 Exact warning text (§8.4)

```text
platforms: {exe} is a launcher trampoline (no python*.dll beside it); hooks use the real
interpreter {real} instead, because the trampoline re-execs a console python.exe and Windows
then shows a terminal window per hook.
```

(One line in code; wrapped here for the document.)

---

## 6. Invariants preserved from the existing design

| Existing rule | Status |
|---|---|
| R-PYW-01/02: Windows uses the sibling `pythonw.exe` when present; elsewhere unchanged | Preserved; the sibling is then unwrapped if it is a trampoline. |
| R-PYW-04/05: stdio safety, never exit non-zero | Untouched — no hook-time code changes. |
| DESIGN §6.4: one JSON object on stdout | Untouched. |
| DESIGN §17 step 5: renderer decides the interpreter | Preserved; the resolution happens in `hook_python()` at render time. |
| `adapter\core\*` generated | Untouched (`sync_core.py --check` green). |

---

## 7. Options considered and rejected

| Option | Idea | Verdict |
|---|---|---|
| A | Keep `Scripts\pythonw.exe` (trampoline) | **Rejected** — console subsystem; root cause. |
| B | Use `Scripts\python.exe` with `CREATE_NO_WINDOW`/`SW_HIDE` | **Rejected** — impossible from inside; flags belong to the launcher; still a console image. |
| C | Copy `pythonw.exe` + `python311.dll` into `Scripts` | **Rejected** — 6 MB duplication, breaks on interpreter upgrade. |
| D | **Resolve the base `pythonw.exe` from `pyvenv.cfg` `home`** | **Chosen.** |
| E | `py`/`pyw` launcher | **Rejected** — cannot express "this venv"; registry-ordering dependency. |
| F | HTTP hooks (`HttpHookConfig` exists in the runtime) | **Deferred** — removes the child process entirely but needs an always-on adapter server (architecture change, §15). |
| G | Shrink the flashing window | **Rejected** — size is chosen by the console host at creation; a smaller flash is still a flash. |
| H | Pin the default terminal host to conhost | **Not needed** — hidden consoles already stay hidden; a global UX change for no gain. |

### Decision log

- **ADR-1** — Resolve a **real GUI interpreter** instead of trying to hide a console: hiding is not
  under our control; a GUI image cannot allocate a console at all.
- **ADR-2** — Detect the trampoline **structurally** (no `python*.dll` beside the exe), not by name or
  by knowing uv: the same layout appears in pipx/pip-style launchers and survives version changes;
  it degrades safely.
- **ADR-3** — Resolve at **render time** (`hook_python()`), not at hook run time: one code path for
  `install.ps1`, `render-write` and reinstall; zero hook-time cost.
- **ADR-4** — **Warn loudly** on substitution (R-WIN-06): a silent interpreter swap would be
  un-debuggable later.

---

## 8. Implementation guide (file by file)

### 8.1 Files to change

| File | Change |
|---|---|
| `adapter/mem0_adapter/platforms.py` | Add 3 helpers; wrap 3 return points in `hook_python()` (§8.2). |
| `tests/unit/test_pythonw_stdio.py` | Add 8 tests + 2 helpers (§9.2, §9.4). |
| `docs/handoff-2026-12-09/TEST-PLAN.md` | Append TC-PYW-22…29 rows (append-only). |
| `PROGRESS.md` | Append one dated item (append-only). |

Nothing else. Do not touch `adapter/core`, `install.py`, `hooks.json` templates or `mcp.json`.

### 8.2 `platforms.py` — the exact change

Modify three return points inside `hook_python()`:

```python
    if base.lower() == "pythonw.exe":
        return _unwrap_trampoline(python_exe, warnings)
    candidate = os.path.join(os.path.dirname(python_exe), _pythonw_name(base))
    if mode == "pythonw":
        return _unwrap_trampoline(candidate, warnings)  # explicit: the caller accepts the risk
    if os.path.isfile(candidate):
        return _unwrap_trampoline(candidate, warnings)
```

Add the three helpers **immediately after `_pythonw_name()`** (exact code; this is the reference
implementation):

```python
def _has_python_dll(directory: str) -> bool:
    """True when ``directory`` looks like a real CPython install (``python3XX.dll`` beside it).

    A venv created by ``uv`` (and pipx-style tools) puts a small **launcher trampoline** at
    ``Scripts\\pythonw.exe`` with no ``python*.dll`` around it; the real interpreter lives in
    the ``home =`` directory of ``pyvenv.cfg``.
    """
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
    """Return a real interpreter for ``exe``, skipping a venv launcher trampoline (PROGRESS 34).

    ``Scripts\\pythonw.exe`` of a uv venv is a 45 KB trampoline that re-execs the *console*
    ``python.exe`` with no hidden console. A GUI parent (the Copilot runtime) therefore makes
    Windows allocate a NEW console per hook, and Windows Terminal shows a window whose title
    is the trampoline path — the "terminal pops up when the agent finishes" defect. The real
    ``pythonw.exe`` from ``pyvenv.cfg`` ``home`` is a GUI-subsystem interpreter, so it never
    allocates a console. The adapter is stdlib-only, so the base install is sufficient.
    """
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

No import changes are needed (`os` is already imported).

### 8.3 Why the base interpreter is sufficient

`adapter\mem0_adapter\*.py` imports the **standard library** plus the vendored core only; the hook
needs no venv site-packages. The MCP servers (`mem0_mcp.py`, `conversation_mcp.py`) keep using the
venv through `mcp.json` — this design does not touch them.

### 8.4 Warning surface

`install.py render-write` prints (verified):

```json
{
  "hook_python_resolved": "C:\\Users\\…\\uv\\python\\cpython-3.11-windows-x86_64-none\\pythonw.exe",
  "status": "written",
  "warnings": ["platforms: …\\.venv\\Scripts\\pythonw.exe is a launcher trampoline …"]
}
```

`install.ps1` prints `Hook interpreter: <path>` from `hook_python_resolved`. Nothing else changes.

---

## 9. TDD workflow

### 9.1 Commands

```powershell
cd C:\git\mem0-companion
# red: the new cases must fail before the implementation
& .\.venv\Scripts\python.exe -m pytest tests/unit/test_pythonw_stdio.py -q --tb=short
# green: after §8.2
& .\.venv\Scripts\python.exe -m pytest tests/unit/test_pythonw_stdio.py -q
# full gate
& .\.venv\Scripts\python.exe -m pytest tests/unit tests/fault -q --tb=short
& .\.venv\Scripts\python.exe scripts\sync_core.py --check
```

### 9.2 Fixtures and helpers (add to the test file)

`_fake_venv` already exists in the file (introduced with TC-PYW-22); `_pe_subsystem` is new.
Both are shown here for orientation — the §9.4 block already contains them, so paste §9.4 **once**
and do not define `_fake_venv` twice.

```python
REAL_VENV_PY = Path(r"C:\git\ad-hoc\mem0-install\.venv\Scripts\python.exe")


def _pe_subsystem(path: Path) -> int:
    """IMAGE_OPTIONAL_HEADER.Subsystem: 2 = GUI (no console possible), 3 = CONSOLE."""
    import struct

    with open(path, "rb") as fh:
        data = fh.read(4096)
    e_lfanew = struct.unpack_from("<I", data, 0x3C)[0]
    assert data[e_lfanew : e_lfanew + 4] == b"PE\0\0"
    return struct.unpack_from("<H", data, e_lfanew + 4 + 20 + 68)[0]
```

`_fake_venv` (verbatim, already in the file):

```python
def _fake_venv(tmp_path: Path) -> tuple[Path, Path]:
    base = tmp_path / "base"
    base.mkdir()
    (base / "python.exe").write_bytes(b"real")
    (base / "pythonw.exe").write_bytes(b"real")
    (base / "python311.dll").write_bytes(b"dll")
    venv = tmp_path / "venv"
    scripts = venv / "Scripts"
    scripts.mkdir(parents=True)
    (venv / "pyvenv.cfg").write_text(
        f"home = {base}\nimplementation = CPython\nuv = 0.11.13\n", encoding="utf-8"
    )
    (scripts / "python.exe").write_bytes(b"trampoline")
    (scripts / "pythonw.exe").write_bytes(b"trampoline")
    return scripts, base
```

### 9.3 Test matrix

| ID | Red first? | Purpose | Fails before the change because |
|---|---|---|---|
| **TC-PYW-22** | **Yes** | Trampoline unwrapped to `<base>\pythonw.exe`; explicit `pythonw` input unwrapped too; warning mentions "trampoline". | `hook_python` returns the trampoline unchanged. |
| **TC-PYW-23** | No (regression pin) | An interpreter with `python*.dll` beside it is untouched; POSIX and `py` untouched. | — (guards against over-reach) |
| **TC-PYW-24** | **Yes** on a machine with the uv venv (skips otherwise) | The venv stub is CONSOLE (3) and the resolved interpreter is GUI (2). | The resolved interpreter is still the CONSOLE trampoline (subsystem 3, not 2). |
| **TC-PYW-25** | **Yes** (sub-case a) | `pyvenv.cfg` parsing: CRLF + padding + extra keys unwrap; missing `home` and empty file do not. | No parsing existed. |
| **TC-PYW-26** | No (fail-safe pin) | Nonexistent input, `home` without the exe, `home` without DLL, no `pyvenv.cfg` → input returned unchanged, no exception. | — |
| **TC-PYW-27** | **Yes** | `mode="python"` never unwraps (opt-out); `mode="pythonw"` unwraps. | `pythonw` mode returned the trampoline. |
| **TC-PYW-28** | **Yes** | Exactly one warning on substitution; none otherwise. | No warning existed. |
| **TC-PYW-29** | **Yes** | `render_hooks(..., coverage="medium", platform="win32")` names the substituted interpreter in all 4 events. | Renderer used the trampoline. |

Expected red evidence, **measured 2026-12-10 by reverting only `platforms.py` to `e81cac5^`**
(command in §9.5): **6 failures** —
`TC-PYW-22`, `TC-PYW-24`, `TC-PYW-25`, `TC-PYW-27`, `TC-PYW-28`, `TC-PYW-29` —
while `TC-PYW-23` and `TC-PYW-26` stay green (they pin the *absence* of over-reach and the fail-safe
paths). Typical assertion text:

```
assert '…\.venv\Scripts\pythonw.exe' == '…\base\pythonw.exe'
assert 3 == 2        # TC-PYW-24: resolved interpreter is still the CONSOLE trampoline
assert 0 == 1        # TC-PYW-28: the substitution warning was not emitted
```

### 9.5 Red/green protocol (exact steps)

The implementation already exists in this repository at `e81cac5`, so a code agent starting from
`master` must **reproduce red deliberately** before touching anything. Run these steps in order and
paste the red output into the PR/commit description.

```powershell
cd C:\git\mem0-companion

# 1) RED — put the pre-fix implementation in place (56e73e6 = e81cac5^)
git checkout e81cac5^ -- adapter/mem0_adapter/platforms.py
& .\.venv\Scripts\python.exe -m pytest tests/unit/test_pythonw_stdio.py -q --tb=line
#    EXPECT 6 failed: TC-PYW-22, TC-PYW-24, TC-PYW-25, TC-PYW-27, TC-PYW-28, TC-PYW-29
#    EXPECT TC-PYW-23 and TC-PYW-26 to pass (regression / fail-safe pins)

# 2) RESTORE — never leave the reverted file behind
git checkout HEAD -- adapter/mem0_adapter/platforms.py
git status --short          # must be empty

# 3) IMPLEMENT — apply §8.2 (this is the step the red run proves is needed)

# 4) GREEN — the same command must now report 39 passed
& .\.venv\Scripts\python.exe -m pytest tests/unit/test_pythonw_stdio.py -q

# 5) FULL GATE — 520 collected, 0 failed; no vendored-core drift
& .\.venv\Scripts\python.exe -m pytest tests/unit tests/fault -q --tb=short
& .\.venv\Scripts\python.exe scripts\sync_core.py --check
```

**If you are implementing on a revision that predates `e81cac5`** (no trampoline guard exists), skip
step 1: the red run is what you get from step 4 before step 3. The expected failure set is identical.

**If `TC-PYW-24` reports `skipped`**, the uv venv is absent on that machine — the other five red
failures are still the gate; do not delete or weaken the test.

Notes for the test file: `os`, `sys`, `pytest`, `Path` and the `sys.path` bootstrap already exist at
the top of `tests/unit/test_pythonw_stdio.py`; `struct` is imported locally inside `_pe_subsystem`.
Do not add new imports or new dependencies.

### 9.4 Verbatim test code (append to `tests/unit/test_pythonw_stdio.py`)

```python
# --------------------------------------------------------------------------- TC-PYW-22/23
# A uv/pipx-style venv Scripts\pythonw.exe is a launcher trampoline that re-execs the console
# python.exe with no hidden console. Spawned by a GUI parent (the Copilot runtime) Windows then
# allocates a NEW console per hook and Windows Terminal shows a window titled with the trampoline
# path - the "a terminal pops up when the agent finishes" defect (PROGRESS item 34). hook_python()
# must resolve the real interpreter from pyvenv.cfg `home` instead.


def _fake_venv(tmp_path: Path) -> tuple[Path, Path]:
    base = tmp_path / "base"
    base.mkdir()
    (base / "python.exe").write_bytes(b"real")
    (base / "pythonw.exe").write_bytes(b"real")
    (base / "python311.dll").write_bytes(b"dll")
    venv = tmp_path / "venv"
    scripts = venv / "Scripts"
    scripts.mkdir(parents=True)
    (venv / "pyvenv.cfg").write_text(
        f"home = {base}\nimplementation = CPython\nuv = 0.11.13\n", encoding="utf-8"
    )
    (scripts / "python.exe").write_bytes(b"trampoline")
    (scripts / "pythonw.exe").write_bytes(b"trampoline")
    return scripts, base


def test_TC_PYW_22_trampoline_unwrapped_to_real_interpreter(tmp_path):
    """TC-PYW-22: a venv trampoline resolves to the real GUI interpreter from pyvenv.cfg home."""
    from mem0_adapter import platforms

    scripts, base = _fake_venv(tmp_path)
    warnings: list[str] = []
    resolved = platforms.hook_python(
        str(scripts / "python.exe"), platform="win32", warnings=warnings
    )
    assert resolved == str(base / "pythonw.exe")
    assert any("trampoline" in w for w in warnings), warnings
    # an explicit pythonw argument is unwrapped too (the live hooks file passed pythonw.exe)
    assert platforms.hook_python(
        str(scripts / "pythonw.exe"), platform="win32", warnings=[]
    ) == str(base / "pythonw.exe")


def test_TC_PYW_23_real_interpreter_is_left_alone(tmp_path):
    """TC-PYW-23: an interpreter that has python*.dll beside it is never rewritten."""
    from mem0_adapter import platforms

    _scripts, base = _fake_venv(tmp_path)
    warnings: list[str] = []
    assert platforms.hook_python(
        str(base / "python.exe"), platform="win32", warnings=warnings
    ) == str(base / "pythonw.exe")
    assert warnings == []
    # posix + launchers stay untouched
    assert platforms.hook_python("python3", platform="linux") == "python3"
    assert platforms.hook_python("/usr/bin/python3", platform="linux") == "/usr/bin/python3"
    assert platforms.hook_python("py", platform="win32") == "py"


# --------------------------------------------------------------------------- TC-PYW-24..29
# Extended TDD matrix for the trampoline guard. TC-PYW-22/23 pin the substitution itself; the
# cases below pin the edge cases, the fail-safe paths, the explicit modes, the warning contract
# and the renderer wiring.

REAL_VENV_PY = Path(r"C:\git\ad-hoc\mem0-install\.venv\Scripts\python.exe")


def _pe_subsystem(path: Path) -> int:
    """IMAGE_OPTIONAL_HEADER.Subsystem: 2 = GUI (no console possible), 3 = CONSOLE."""
    import struct

    with open(path, "rb") as fh:
        data = fh.read(4096)
    e_lfanew = struct.unpack_from("<I", data, 0x3C)[0]
    assert data[e_lfanew : e_lfanew + 4] == b"PE\0\0"
    return struct.unpack_from("<H", data, e_lfanew + 4 + 20 + 68)[0]


@pytest.mark.skipif(os.name != "nt", reason="PE subsystem is a Windows concept")
def test_TC_PYW_24_resolved_interpreter_is_gui_subsystem():
    """TC-PYW-24: the resolved hook interpreter is GUI (cannot create a console).

    Also pins the defect itself: the venv trampoline is a CONSOLE binary.
    Skips when the uv venv is absent (other machines, CI).
    """
    from mem0_adapter import platforms

    venv_pythonw = REAL_VENV_PY.with_name("pythonw.exe")
    if not REAL_VENV_PY.is_file() or not venv_pythonw.is_file():
        pytest.skip("uv venv not present on this machine")
    assert _pe_subsystem(venv_pythonw) == 3, "venv trampoline should be a CONSOLE binary"
    resolved = platforms.hook_python(str(REAL_VENV_PY), platform="win32", warnings=[])
    assert _pe_subsystem(Path(resolved)) == 2, resolved


def test_TC_PYW_25_pyvenv_cfg_variants(tmp_path):
    """TC-PYW-25: pyvenv.cfg is parsed leniently; anything unparsable means 'no substitution'."""
    from mem0_adapter import platforms

    base = tmp_path / "base"
    base.mkdir()
    for name in ("python.exe", "pythonw.exe", "python311.dll"):
        (base / name).write_bytes(b"x")

    counter = {"n": 0}

    def make(cfg_text: str) -> Path:
        counter["n"] += 1
        scripts = tmp_path / f"venv-{counter['n']}" / "Scripts"
        scripts.mkdir(parents=True)
        (scripts / "python.exe").write_bytes(b"trampoline")
        (scripts / "pythonw.exe").write_bytes(b"trampoline")
        (scripts.parent / "pyvenv.cfg").write_text(cfg_text, encoding="utf-8", newline="")
        return scripts

    # CRLF, padded key/value, other keys first -> still resolved
    s1 = make(f"implementation = CPython\r\nhome   =   {base}   \r\nversion_info = 3.11.15\r\n")
    assert platforms.hook_python(
        str(s1 / "python.exe"), platform="win32", warnings=[]
    ) == str(base / "pythonw.exe")

    # no `home` key -> unchanged, no exception
    s2 = make("implementation = CPython\nversion_info = 3.11.15\n")
    assert platforms.hook_python(
        str(s2 / "python.exe"), platform="win32", warnings=[]
    ) == str(s2 / "pythonw.exe")

    # empty file -> unchanged
    s3 = make("")
    assert platforms.hook_python(
        str(s3 / "python.exe"), platform="win32", warnings=[]
    ) == str(s3 / "pythonw.exe")


def test_TC_PYW_26_fail_safe_paths(tmp_path):
    """TC-PYW-26: every incomplete layout returns the input unchanged (never raises)."""
    from mem0_adapter import platforms

    # the input itself does not exist
    missing = tmp_path / "nope" / "python.exe"
    assert platforms.hook_python(
        str(missing), platform="win32", warnings=[]
    ) == str(missing)

    def venv(name: str, home: Path | None) -> Path:
        scripts = tmp_path / name / "Scripts"
        scripts.mkdir(parents=True)
        (scripts / "python.exe").write_bytes(b"trampoline")
        (scripts / "pythonw.exe").write_bytes(b"trampoline")
        if home is not None:
            (scripts.parent / "pyvenv.cfg").write_text(f"home = {home}\n", encoding="utf-8")
        return scripts

    # home exists but lacks the named exe
    base_noexe = tmp_path / "base-noexe"
    base_noexe.mkdir()
    (base_noexe / "python311.dll").write_bytes(b"x")
    s1 = venv("venv-a", base_noexe)
    assert platforms.hook_python(
        str(s1 / "python.exe"), platform="win32", warnings=[]
    ) == str(s1 / "pythonw.exe")

    # home has the exe but no python*.dll (not a CPython root)
    base_nodll = tmp_path / "base-nodll"
    base_nodll.mkdir()
    (base_nodll / "pythonw.exe").write_bytes(b"x")
    s2 = venv("venv-b", base_nodll)
    assert platforms.hook_python(
        str(s2 / "python.exe"), platform="win32", warnings=[]
    ) == str(s2 / "pythonw.exe")

    # no pyvenv.cfg at all (embedded / portable layout)
    s3 = venv("venv-c", None)
    assert platforms.hook_python(
        str(s3 / "python.exe"), platform="win32", warnings=[]
    ) == str(s3 / "pythonw.exe")


def test_TC_PYW_27_modes(tmp_path):
    """TC-PYW-27: mode="python" is the documented opt-out; mode="pythonw" still unwraps."""
    from mem0_adapter import platforms

    scripts, base = _fake_venv(tmp_path)
    assert platforms.hook_python(
        str(scripts / "python.exe"), mode="python", platform="win32", warnings=[]
    ) == str(scripts / "python.exe")
    assert platforms.hook_python(
        str(scripts / "python.exe"), mode="pythonw", platform="win32", warnings=[]
    ) == str(base / "pythonw.exe")


def test_TC_PYW_28_warning_contract(tmp_path):
    """TC-PYW-28: exactly one warning when substituting; none when not."""
    from mem0_adapter import platforms

    scripts, base = _fake_venv(tmp_path)
    warnings: list[str] = []
    platforms.hook_python(str(scripts / "python.exe"), platform="win32", warnings=warnings)
    assert len(warnings) == 1
    assert "trampoline" in warnings[0]
    assert str(base / "pythonw.exe") in warnings[0]

    clean: list[str] = []
    platforms.hook_python(str(base / "python.exe"), platform="win32", warnings=clean)
    assert clean == []


def test_TC_PYW_29_render_hooks_uses_the_gui_interpreter(tmp_path):
    """TC-PYW-29: every rendered medium-coverage hook names the substituted interpreter."""
    scripts, base = _fake_venv(tmp_path)
    warnings: list[str] = []
    obj = install.render_hooks(
        str(scripts / "python.exe"),
        str(DISPATCHER),
        coverage="medium",
        platform="win32",
        warnings=warnings,
    )
    hooks = obj["hooks"]
    assert set(hooks) == {"sessionStart", "userPromptSubmitted", "agentStop", "preCompact"}
    expected_exe = str(base / "pythonw.exe")
    for key, entries in hooks.items():
        cmd = entries[0]["hooks"][0]["command"]
        assert expected_exe in cmd, (key, cmd)
        assert str(scripts) not in cmd, (key, cmd)
    assert any("trampoline" in w for w in warnings)
```

**Result on the reference machine (2026-12-10):** 39 tests in the file, all green; full gate
`tests/unit tests/fault` = **520 passed, 0 failed** (514 + 6 new).

---

## 10. Verification and evidence (measured)

### 10.1 PE subsystems

| Binary | Size | Subsystem |
|---|---|---|
| `<venv>\Scripts\python.exe` | 45,568 B | **CONSOLE (3)** — trampoline |
| `<venv>\Scripts\pythonw.exe` | 45,568 B | **CONSOLE (3)** — trampoline |
| `<uv home>\python.exe` | 91,648 B | CONSOLE (3) |
| `<uv home>\pythonw.exe` | 90,112 B | **GUI (2)** |
| `pwsh.exe` | — | CONSOLE (3) |

`<venv>\pyvenv.cfg`: `home = C:\Users\Frank\AppData\Roaming\uv\python\cpython-3.11-windows-x86_64-none`,
`uv = 0.11.13`, `version_info = 3.11.15`.

### 10.2 Controlled matrix — 5 ms flash sampler, console-less parent

| Spawned | Result |
|---|---|
| `<venv>\pythonw.exe` + `dispatcher.py stop` | **visible Windows Terminal**, title = venv pythonw path |
| `<venv>\python.exe` + `SW_HIDE` | no visible window |
| `<uv home>\pythonw.exe` + `dispatcher.py stop` (**the fix**) | **0 windows** |
| `<uv home>\python.exe` + `SW_HIDE` | no visible window |
| `pwsh -c '<hook>'` (no hide flags) | visible Windows Terminal, 1809×1165, ~346 ms |
| `pwsh -c '<hook>'` + `SW_HIDE` | `ConsoleWindowClass`, `everVisible=0`, ~283 ms |

### 10.3 Live captures

| Capture | Result |
|---|---|
| 50 s / 5 ms sampler across three real tool calls (runtime hooks) | **0 console-class windows** |
| 180 s / 5 ms detached sampler spanning a real turn end (`agentStop`) | **0 console-class windows** |
| End-to-end real rendered command from a console-less parent, piped stdin | rc 0, empty stdout/stderr, `evidence.sqlite3` + `provenance.db` + `logs` created, **0 windows** |

### 10.4 Regression

`hooks.jsonl` kept receiving `session-start` / `user-prompt` / `stop` records (`console_hwnd: 0`)
after the change; Qdrant `points_count` stayed **11**; only `platforms.py` changed in the adapter.

---

## 11. Rollout (apply to a live machine)

```powershell
$hooks = Join-Path $env:USERPROFILE '.copilot\hooks\mem0-adapter.json'
Copy-Item $hooks "$hooks.bak-trampoline-20261210" -Force                 # backup first

$env:PYTHONPATH = 'C:\git\mem0-companion\adapter;C:\git\mem0-companion\adapter\core'
& C:\git\mem0-companion\.venv\Scripts\python.exe `
    C:\git\mem0-companion\adapter\mem0_adapter\install.py render-write `
    --python "C:\git\ad-hoc\mem0-install\.venv\Scripts\python.exe" `
    --dispatcher "C:\git\mem0-companion\adapter\mem0_adapter\dispatcher.py" `
    --coverage medium --target $hooks --force true
```

Expected: `hook_python_resolved` = `<uv home>\pythonw.exe` **and** the trampoline warning.
`install.ps1 -Force` reaches the same path, so the fix is part of a normal reinstall.
Acceptance: `Hook interpreter:` shows the base install; one turn produces no window; `hooks.jsonl`
still grows.

## 12. Rollback

Revert commit `e81cac5` and re-render (or restore the backup hooks file). The console windows
return; nothing else changes — no data migration, no config key, no hooks-shape change.

## 13. Risks and limitations

| Risk | Mitigation |
|---|---|
| uv changes `pyvenv.cfg` semantics | `home =` is the standard venv key (PEP 405); any failure returns the original exe. |
| Base interpreter removed by an upgrade | Re-render re-resolves; if it is gone, the existing "pythonw not found" fallback warns. |
| Adapter later needs a third-party package | Design must be revisited (base interpreter has no site-packages). Today the adapter is stdlib-only by contract. |
| User sets `hook_python=python` | Documented opt-out; console returns by explicit choice. |
| Another launcher hides the wrapper differently | Out of our control; measured hidden on both executors. |

## 14. Future work

1. **HTTP hooks** (`HttpHookConfig` exists in the CLI runtime) — removes the child process and the
   wrapper entirely; needs a long-lived local server and a lifecycle story.
2. If a launcher ever stops hiding its wrapper, pinning the user's console host to conhost is the
   documented fallback; today it is unnecessary and not applied.
3. TC-PYW-24 covers the real-machine integration; no further manual PE checks are needed.

---

## 15. Acceptance checklist (definition of done)

- [ ] `pytest tests/unit/test_pythonw_stdio.py -q` → all pass (39 on the reference machine).
- [ ] `pytest tests/unit tests/fault -q` → 0 failed (520 on the reference machine).
- [ ] `python scripts/sync_core.py --check` → `OK` (no `adapter/core` drift).
- [ ] `render-write` prints `<uv home>\pythonw.exe` and the trampoline warning.
- [ ] `~\.copilot\hooks\mem0-adapter.json` has 4 camelCase keys, every command on the base
      `pythonw.exe`, and a backup exists.
- [ ] End-to-end: the rendered command from a console-less parent exits 0 and creates
      `evidence.sqlite3` + `provenance.db` + `logs` in a throwaway data dir.
- [ ] A real turn produces no console window (5 ms sampler) and `hooks.jsonl` grows.
- [ ] Qdrant `points_count` unchanged (11).
- [ ] `TEST-PLAN.md` has TC-PYW-22…29; `PROGRESS.md` has the dated item.

## 16. Glossary

| Term | Meaning |
|---|---|
| **Trampoline** | A small launcher stub that re-execs the real interpreter (uv/pipx style). |
| **GUI / console subsystem** | PE header flag deciding whether Windows may allocate a console (2 = GUI, 3 = console). |
| **`pyvenv.cfg` `home`** | Directory of the base interpreter a venv was created from (PEP 405). |
| **Flash sampler** | 5 ms `EnumWindows` loop recording console-class windows with lifetime/visibility (`C:\temp\flashwatch.ps1`, `flashwatch.py`). |
| **`console_hwnd`** | Diagnostic field in `hooks.jsonl`: `GetConsoleWindow()` of the dispatcher; blind to the interpreter's console. |

---

## Appendix A — related change (different mechanism, same complaint)

The VS Code **panel tab** variant is governed by (VS Code 1.149):

```js
_handleTerminalVisibility(e,t){
  let i=!!this._chatWidgetService.getWidgetBySessionResource(t);
  this._configurationService.getValue("chat.tools.terminal.outputLocation")==="terminal" && i &&
    (this._terminalService.setActiveInstance(e.instance), this._terminalService.revealTerminal(e.instance,!0))
}
```

Settings applied on this machine (see `PROGRESS.md` item 33): `chat.tools.terminal.outputLocation:
"chat"` (default), `chat.tools.terminal.terminalProfile.windows: pwsh` (pins the tool shell).
`chat.agent.terminal.showOnRun` does **not exist** in 1.149; `terminal.integrated.focusAfterRun`
is an accessibility setting for *Run Selected Text In Active Terminal*.

## Appendix B — reproducing the measurements

| Instrument | Path | Use |
|---|---|---|
| Flash sampler (PS) | `C:\temp\flashwatch.ps1` | `-Milliseconds 60000 -Out <csv>`; records console windows every 5 ms |
| Flash sampler (py, detached) | `C:\temp\flashwatch.py` | `pythonw flashwatch.py 180 <csv>`; survives a turn boundary |
| Spawn matrix | `C:\temp\spawn_modes.py` | runs one interpreter variant from a console-less parent |
| Window watcher (legacy, 250 ms) | `C:\temp\windowwatch.ps1` | slower; can miss short flashes |
| Process tree | `C:\temp\termtree.ps1` | resolved parent/grandparent of terminal-ish processes |
