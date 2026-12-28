"""Cross-platform helpers + Windows hook-interpreter selection.

Authority: SPEC §3.10 (R-XPL-01, R-PYW-01..03), DESIGN §6.3 (``hook_python``),
TEST-PLAN §2 (TC-XPL-*) and §3 (TC-PYW-01..06).

Two rules drive this module:

1. **Path construction is platform-parameterised.** Every helper takes an optional
   ``platform`` (``sys.platform`` by default) and joins with the matching path module, so
   a unit test can ask for POSIX output while running on Windows. Nothing here may
   hardcode a user directory (TC-XPL-04 scans the package for that).
2. **Never render a broken hook command.** ``hook_python`` only switches to
   ``pythonw.exe`` when the sibling file actually exists (``mode="auto"``); otherwise it
   keeps the working interpreter and records a loud warning (R-PYW-02).
"""
from __future__ import annotations

import ntpath
import os
import posixpath
import sys
from datetime import datetime, timezone

HOOK_PYTHON_MODES = ("auto", "python", "pythonw")

_DATA_DIR_NAME = "vscode-copilot-plugin"

_JOINERS = {"win32": ntpath}


def disable_mem0_telemetry() -> None:
    """Disable mem0 telemetry before any mem0 module is imported."""
    os.environ["MEM0_TELEMETRY"] = "false"


def _joiner(platform: str | None):
    return ntpath if _is_win(platform) else posixpath


def _is_win(platform: str | None) -> bool:
    return (sys.platform if platform is None else platform) == "win32"


def _norm(platform: str | None, path: str) -> str:
    joiner = _joiner(platform)
    return joiner.normpath(path)


# --------------------------------------------------------------------- paths


def data_dir(*, home: str | None = None, platform: str | None = None) -> str:
    """``<home>/.mem0/vscode-copilot-plugin`` in the host platform's spelling."""
    joiner = _joiner(platform)
    return _norm(platform, joiner.join(_home(home, platform), ".mem0", _DATA_DIR_NAME))


def registry_path(*, home: str | None = None, platform: str | None = None) -> str:
    """``<data>/provenance.db`` (DESIGN §11)."""
    joiner = _joiner(platform)
    return _norm(platform, joiner.join(data_dir(home=home, platform=platform), "provenance.db"))


def hooks_file(*, home: str | None = None, platform: str | None = None) -> str:
    """The one user-level hooks file this adapter owns (R-HST-03)."""
    joiner = _joiner(platform)
    return _norm(
        platform,
        joiner.join(_home(home, platform), ".copilot", "hooks", "mem0-adapter.json"),
    )


def venv_python(mem0_install: str, *, platform: str | None = None) -> str:
    """Interpreter inside the runtime stack's venv (SPEC §6 ``python_exe`` default)."""
    joiner = _joiner(platform)
    tail = (".venv", "Scripts", "python.exe") if _is_win(platform) else (".venv", "bin", "python")
    return _norm(platform, joiner.join(mem0_install, *tail))


def logs_dir(*, home: str | None = None, platform: str | None = None) -> str:
    joiner = _joiner(platform)
    return _norm(platform, joiner.join(data_dir(home=home, platform=platform), "logs"))


def vscode_user_dir(*, home: str | None = None, platform: str | None = None) -> str:
    """VS Code's ``User`` directory (R-TRA-01 step 3).

    Windows: ``<home>\\AppData\\Roaming\\Code\\User``. Linux: ``~/.config/Code/User``.
    macOS: ``~/Library/Application Support/Code/User``.

    Derived from ``home`` alone rather than ``%APPDATA%``/``$XDG_CONFIG_HOME`` so the
    result is reproducible in tests (TEST-PLAN §0.7) and cannot silently point at a
    different profile than the one used for every other path here. A redirected APPDATA
    is what ``config.transcript_search_roots`` (R-TRA-01 step 4) is for.
    """
    joiner = _joiner(platform)
    base = _home(home, platform)
    plat = (platform or sys.platform).lower()
    if "darwin" in plat:
        return _norm(
            platform,
            joiner.join(base, "Library", "Application Support", "Code", "User"),
        )
    if "win" in plat:
        return _norm(platform, joiner.join(base, "AppData", "Roaming", "Code", "User"))
    return _norm(platform, joiner.join(base, ".config", "Code", "User"))


def _home(home: str | None, platform: str | None) -> str:
    if home:
        return home
    if _is_win(platform):
        base = os.environ.get("USERPROFILE") or os.environ.get("HOME") or ""
        return base
    return os.environ.get("HOME") or posixpath.expanduser("~")


def expand_path(value: str) -> str:
    """Expand ``~`` plus the host platform's environment-variable syntax.

    Windows: ``%VAR%`` and ``$VAR``. POSIX: ``$VAR`` only — ``%VAR%`` is literal there,
    so it must survive untouched (TC-XPL-03). The result uses the host's separator, so a
    config file written with forward slashes still yields a usable path.
    """
    if not value:
        return value
    out = os.path.expandvars(value)
    if out.startswith("~"):
        out = os.path.expanduser(out)
    return os.path.normpath(out)


# --------------------------------------------------------------------- clock


def utc_now_iso() -> str:
    """UTC ISO-8601 with an explicit offset (TC-XPL-05: never naive local time)."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


# --------------------------------------------------------------------- interpreter


def hook_python(
    python_exe: str,
    *,
    mode: str = "auto",
    platform: str | None = None,
    warnings: list[str] | None = None,
) -> str:
    """Resolve the interpreter for rendered hook commands (DESIGN §6.3).

    ``mode``: ``auto`` (pythonw when the sibling exists) | ``python`` (never switch) |
    ``pythonw`` (always switch, even if the file is absent — an explicit user choice).
    POSIX and launcher-style interpreters (``py``, ``uv``) are returned unchanged.
    """
    if mode not in HOOK_PYTHON_MODES:
        raise ValueError(
            f"hook_python mode {mode!r} is invalid; expected one of {list(HOOK_PYTHON_MODES)}"
        )
    if mode == "python":
        return python_exe
    plat = sys.platform if platform is None else platform
    if plat != "win32":
        return python_exe  # POSIX: unchanged, always
    base = os.path.basename(python_exe)
    if base.lower() not in ("python.exe", "pythonw.exe"):
        return python_exe  # launcher (py, uv run) — do not guess a sibling
    if base.lower() == "pythonw.exe":
        return _unwrap_trampoline(python_exe, warnings)
    candidate = os.path.join(os.path.dirname(python_exe), _pythonw_name(base))
    if mode == "pythonw":
        return _unwrap_trampoline(candidate, warnings)  # explicit: the caller accepts the risk
    if os.path.isfile(candidate):
        return _unwrap_trampoline(candidate, warnings)
    message = (
        f"platforms: {candidate} not found next to {python_exe}; hooks will run "
        f"{base} (a console window may appear per hook). Install the full Python "
        f"distribution or set hook_python=python to silence this warning."
    )
    if warnings is None:
        warnings = []
    warnings.append(message)
    _warn_loud(message)
    return python_exe


def _pythonw_name(base: str) -> str:
    """``python.exe`` -> ``pythonw.exe``; ``Python.EXE`` -> ``pythonw.EXE`` (TC-PYW-02)."""
    stem = base[: len(base) - len("python.exe")]
    ext = base[len(base) - len(".exe") :]
    return f"{stem}pythonw{ext}"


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


def log_stderr(message: str) -> None:
    """Write one diagnostic line to stderr, if the process has one (R-PYW-04).

    Under ``pythonw.exe`` ``sys.stderr`` is ``None``, and ``print(msg, file=None)``
    silently targets **stdout** — which by contract carries exactly one JSON object
    (DESIGN §6.4). Every adapter ``_log()`` helper goes through here so a diagnostic can
    never corrupt the hook output or raise.
    """
    try:
        if sys.stderr is not None:
            print(message, file=sys.stderr)
    except Exception:  # pragma: no cover - a broken stderr must never break a hook
        pass


def log_stdout(message: str) -> None:
    """Write one line to stdout, if the process has one (R-PYW-04).

    Only CLI entry points (``status``, ``backfill``, ``eval``) may use this. A *hook*
    must keep stdout for exactly one JSON object (DESIGN §6.4), so the dispatcher never
    calls it.
    """
    try:
        if sys.stdout is not None:
            print(message)
    except Exception:  # pragma: no cover - a closed stdout must not break the CLI
        pass


def _warn_loud(message: str) -> None:
    log_stderr(message)


def no_window_kwargs() -> dict:
    """Kwargs that stop a console-subsystem child from allocating a console (Windows only).

    Under ``pythonw.exe`` the parent has no console, so Windows hands a **new** console
    (a visible window) to every console child unless ``CREATE_NO_WINDOW`` is set —
    ``capture_output=True`` does not help, because redirected pipes do not suppress
    console allocation. Empty dict elsewhere: passing ``creationflags`` on POSIX raises.

    Import-light and side-effect free — this module is imported by every hook process,
    so ``subprocess`` is imported lazily inside the Windows branch (R-PYW, FIX
    handoff 2026-12-10 §3.1).
    """
    if os.name != "nt":
        return {}
    import subprocess

    return {"creationflags": subprocess.CREATE_NO_WINDOW}
