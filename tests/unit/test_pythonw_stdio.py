"""TC-PYW-08/09/10 + TC-DIS-07 — pythonw stdio safety and unknown-action tolerance.

Authority: SPEC §3.10 (R-PYW-04/05), DESIGN §6.4 (stdio safety), §6.5 (dispatcher
routing), §6.8 (installer self-test), TEST-PLAN §3 and §15.

``pythonw.exe`` allocates no console: when the parent supplies no handles, CPython sets
``sys.stdin``/``stdout``/``stderr`` to ``None``. Every hook path must survive that, and a
hook must never exit non-zero (DESIGN §19) — including for an action we do not know.
"""
from __future__ import annotations

import ctypes
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
for p in (ROOT / "adapter", ROOT / "adapter" / "core"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from mem0_adapter import dispatcher, install

DISPATCHER = ROOT / "adapter" / "mem0_adapter" / "dispatcher.py"


@pytest.fixture
def isolated_data(tmp_path, monkeypatch):
    """Point every config lookup at a throwaway data dir."""
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("MEM0_CODE_DATA_DIR", str(data))
    return data


def payload() -> dict:
    return {
        "hook_event_name": "sessionStart",
        "session_id": "pyw-stdio-test",
        "cwd": str(Path.cwd()),
        "prompt": "",
    }


# ------------------------------------------------------------------ TC-PYW-08


def test_pyw_08_self_test_with_bogus_interpreter_reports_not_ok(tmp_path):
    res = install.self_test_hook(
        str(tmp_path / "definitely-not-python.exe"), DISPATCHER, timeout=10
    )
    assert res["ok"] is False
    assert res["exit"] != 0 or res["error"]


def test_pyw_08b_self_test_installer_aborts_on_failure(tmp_path):
    """The installer must not write hooks for an interpreter that cannot run them."""
    res = install.self_test_hook(
        str(tmp_path / "nope.exe"), DISPATCHER, timeout=10
    )
    assert res["ok"] is False
    # The verdict is a dict, never an exception — the installer turns it into exit != 0.
    assert install.install_gate_ok([("hook self-test", res["ok"])]) is False


def test_pyw_08c_self_test_passes_with_the_real_interpreter():
    res = install.self_test_hook(sys.executable, DISPATCHER, timeout=60)
    assert res["ok"] is True, res
    assert res["exit"] == 0


def test_pyw_08d_self_test_accepts_empty_or_json_stdout():
    """stdout must be empty or exactly one JSON object (DESIGN §6.4/§6.8)."""
    assert install._parses_as_json_object("") is False
    assert install._parses_as_json_object('{"a": 1}') is True
    assert install._parses_as_json_object("not json") is False
    assert install._parses_as_json_object('[1, 2]') is False


# ------------------------------------------- F8 (2026-12-11): self-test temp isolation


def test_f8_self_test_runs_in_temp_dir_and_cleans_up(tmp_path):
    """S801/S802 core: the child writes only into a throwaway dir, removed after."""
    res = install.self_test_hook(sys.executable, DISPATCHER, timeout=60)
    assert res["ok"] is True, res
    temp = Path(res["temp_dir"])
    assert temp.name.startswith("mem0-selftest-")
    assert res["temp_cleaned"] is True
    assert not temp.exists()


def test_f8_self_test_bogus_interpreter_still_cleans_temp(tmp_path):
    """S802: a launch failure must not leak the temp dir and must report the error."""
    bogus = tmp_path / "definitely-not-python.exe"
    res = install.self_test_hook(str(bogus), DISPATCHER, timeout=10)
    assert res["ok"] is False
    assert res["error"]
    assert res["temp_cleaned"] is True
    assert not Path(res["temp_dir"]).exists()


def test_f8_self_test_leaves_real_data_dir_untouched(tmp_path, monkeypatch):
    """S801: the self-test must not create or modify anything in the real data dir."""
    data = tmp_path / "real-data"
    data.mkdir()
    (data / "evidence.sqlite3").write_bytes(b"sentinel")
    monkeypatch.setenv("MEM0_CODE_DATA_DIR", str(data))
    before = {p.name: p.stat().st_size for p in data.iterdir()}

    res = install.self_test_hook(sys.executable, DISPATCHER, timeout=60)
    assert res["ok"] is True, res

    after = {p.name: p.stat().st_size for p in data.iterdir()}
    assert after == before
    assert (data / "evidence.sqlite3").read_bytes() == b"sentinel"


# ------------------------------------------------------------------ TC-PYW-09


def test_pyw_09_dispatcher_survives_none_stdout(isolated_data, monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", None)
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    rc = dispatcher.main(["session-start"])
    assert rc == 0
    assert "no-stdout" in (isolated_data / "plugin-errors.log").read_text(encoding="utf-8")


def test_pyw_09b_no_stdout_marker_appears_once(isolated_data, monkeypatch):
    monkeypatch.setattr(sys, "stdin", None)
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    assert dispatcher.main(["session-start"]) == 0
    text = (isolated_data / "plugin-errors.log").read_text(encoding="utf-8")
    assert text.count("no-stdout") == 1


def test_pyw_09c_empty_payload_routes_as_unknown_and_exits_zero(isolated_data, monkeypatch):
    """stdin present but empty (pythonw with a closed pipe) must not crash (§6.4)."""

    class EmptyStdin:
        @staticmethod
        def read():
            return ""

    monkeypatch.setattr(sys, "stdin", EmptyStdin())
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    assert dispatcher.main(["session-start"]) == 0


def test_pyw_09e_real_subprocess_with_closed_stdio_exits_zero(isolated_data):
    """Proves the contract the way the harness does: a child with no stdio handles."""
    code = (
        "import sys; sys.stdin=None; sys.stdout=None; sys.stderr=None; "
        "sys.path.insert(0, r'{root}'); sys.path.insert(0, r'{core}'); "
        "from mem0_adapter import dispatcher; "
        "raise SystemExit(dispatcher.main(['session-start']))"
    ).format(root=ROOT / "adapter", core=ROOT / "adapter" / "core")
    import os

    env = dict(os.environ)
    env["MEM0_CODE_DATA_DIR"] = str(isolated_data)
    proc = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        timeout=120,
        env=env,
    )
    assert proc.returncode == 0, proc.stderr.decode("utf-8", "replace")
    assert b"Traceback" not in proc.stderr


# ------------------------------------------------------------------ TC-PYW-10


def test_pyw_10c_no_module_writes_directly_to_sys_stderr():
    """Static R-PYW-04 guard: diagnostics go through ``platforms.log_stderr`` only.

    A bare ``print(msg, file=sys.stderr)`` raises ``AttributeError`` under pythonw when
    stderr is None, and a bare ``print(msg)`` corrupts the single JSON object stdout is
    allowed to carry. Centralising the write is what makes both impossible.
    """
    import re

    pkg = ROOT / "adapter" / "mem0_adapter"
    offenders: list[str] = []
    for py in sorted(pkg.rglob("*.py")):
        rel = py.relative_to(ROOT).as_posix()
        if rel.endswith("mem0_adapter/platforms.py"):
            continue  # the one place allowed to touch stderr
        for lineno, line in enumerate(py.read_text(encoding="utf-8").splitlines(), 1):
            if "file=sys.stderr" in line or "file=sys.stdout" in line:
                offenders.append(f"{rel}:{lineno}: {line.strip()}")
    assert not offenders, "unguarded stdio write(s):\n" + "\n".join(offenders)


@pytest.mark.parametrize(
    "module_name",
    [
        "mem0_adapter.capture",
        "mem0_adapter.local_swap",
        "mem0_adapter.install",
        "mem0_adapter.archive_index",
        "mem0_adapter.dedupe",
        "mem0_adapter.backfill",
        "mem0_adapter.eval",
    ],
)
def test_pyw_10_log_helpers_survive_none_stderr(module_name, monkeypatch, capsys):
    """No exception, and nothing leaks to stdout either.

    ``print(msg, file=None)`` silently targets sys.stdout, so a naive None-guard would
    "pass" while corrupting the one JSON object stdout is allowed to carry (DESIGN §6.4).
    """
    import importlib

    module = importlib.import_module(module_name)
    monkeypatch.setattr(sys, "stderr", None)
    module._log("diagnostic that must not raise")  # must not raise
    assert capsys.readouterr().out == ""


def test_pyw_10b_log_failure_survives_none_stderr(isolated_data, monkeypatch):
    monkeypatch.setattr(sys, "stderr", None)
    dispatcher._log_failure(_Cfg(isolated_data), RuntimeError("boom"))
    text = (isolated_data / "plugin-errors.log").read_text(encoding="utf-8")
    assert "boom" in text


class _Cfg:
    def __init__(self, data_dir: Path) -> None:
        self.data_dir = data_dir


# ------------------------------------------------------------------ TC-DIS-07


def test_dis_07_unknown_action_exits_zero_and_logs(isolated_data, monkeypatch):
    monkeypatch.setattr(
        sys, "stdin", _Stdin(json.dumps({"hook_event_name": "sessionStart", "session_id": "s"}))
    )
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    assert dispatcher.main(["totally-unknown-action"]) == 0
    text = (isolated_data / "plugin-errors.log").read_text(encoding="utf-8")
    assert "totally-unknown-action" in text


def test_dis_07b_missing_action_exits_zero(isolated_data, monkeypatch):
    monkeypatch.setattr(sys, "stdin", _Stdin(""))
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    assert dispatcher.main([]) == 0


class _Stdin:
    def __init__(self, text: str) -> None:
        self._text = text

    def read(self) -> str:
        return self._text


# ===================================================== TC-PYW-11..15 (2026-12-10 fix)
#
# Authority: docs/design-and-specs/handoff-2026-12-10/FIX-git-console-window.md.
#
# After the hooks moved to pythonw.exe a console window flashed on every agentStop:
# the vendored memory_core._git() spawns git four times per repo resolution with no
# creationflags, and a console-subsystem child of a console-less parent gets a NEW
# console (a visible window). The fix is platforms.no_window_kwargs() + a drop-in
# _local_git rebound into memory_core by local_swap.apply().


def test_pyw_11_no_window_kwargs_on_windows(monkeypatch):
    """TC-PYW-11a: on nt the helper carries CREATE_NO_WINDOW."""
    import subprocess as _sp
    import types

    from mem0_adapter import platforms

    # Rebind the module reference, never mutate the real os module: patching
    # os.name globally breaks every other importer (pytest itself included).
    monkeypatch.setattr(platforms, "os", types.SimpleNamespace(name="nt"))
    assert platforms.no_window_kwargs() == {"creationflags": _sp.CREATE_NO_WINDOW}


def test_pyw_11b_no_window_kwargs_off_windows(monkeypatch):
    """TC-PYW-11b: elsewhere it is EMPTY - an unconditional creationflags raises
    ValueError on POSIX, so the empty dict is the whole portability story."""
    import types

    from mem0_adapter import platforms

    monkeypatch.setattr(platforms, "os", types.SimpleNamespace(name="posix"))
    assert platforms.no_window_kwargs() == {}


def test_pyw_12_git_is_rebound_in_the_vendored_namespace():
    r"""TC-PYW-12: after a production-style import, memory_core._git IS
    local_swap._local_git - the rebinding happened, not merely a dict entry.

    memory_core applies the swap at import time (the sync_core patch block calls
    local_swap.apply(globals())), so importing it with adapter and adapter\core on
    sys.path is exactly what the dispatcher and the detached worker do.
    """
    import memory_core

    from mem0_adapter import local_swap as swp

    assert memory_core._git is swp._local_git
    # and the required cloud rebindings still applied in the same pass
    assert memory_core.search_memories is swp.local_search_memories


def test_pyw_13_local_git_matches_upstream_output():
    """TC-PYW-13: byte-identical provenance output, and "" for a bogus cwd.

    The return contract is what provenance is built from, so the fix must not change
    a single character of it. Upstream _git is captured from the pristine vendored
    source (not the rebound symbol) by exec'ing the original body.
    """
    import subprocess

    from mem0_adapter import local_swap as swp

    repo = Path.cwd()
    if not (repo / ".git").exists():
        pytest.skip(f"{repo} is not a git tree")

    def upstream_git(cwd, *args):
        try:
            r = subprocess.run(
                ["git", "-C", cwd, *args],
                check=False, capture_output=True, text=True, timeout=0.5,
            )
        except (OSError, subprocess.TimeoutExpired):
            return ""
        return r.stdout.strip() if r.returncode == 0 else ""

    for args in (
        ("rev-parse", "--show-toplevel"),
        ("config", "--get", "remote.origin.url"),
        ("branch", "--show-current"),
        ("rev-parse", "HEAD"),
    ):
        assert swp._local_git(str(repo), *args) == upstream_git(str(repo), *args)

    # bogus cwd -> "" (never raises); same for a bogus subcommand
    assert swp._local_git(str(repo / "no-such-dir"), "rev-parse", "HEAD") == ""
    assert swp._local_git(str(repo), "not-a-real-subcommand") == ""


def test_pyw_14_apply_tolerates_missing_optional_git(monkeypatch, capsys):
    """TC-PYW-14: _git is a PRIVATE upstream symbol, so it must stay optional -
    a rename upstream may not brick the adapter, but must not fail silently either.
    """
    from mem0_adapter import local_swap as swp

    # (a) required symbols missing -> still a hard error (unchanged contract)
    with pytest.raises(swp.LocalSwapError):
        swp.apply({"api_key": lambda: "x"})

    # (b) required symbols present, _git absent -> applies cleanly + warns loudly
    ns = {name: (lambda: "orig") for name in swp.REQUIRED_UPSTREAM_SYMBOLS}
    assert "_git" not in ns
    swp.apply(ns)
    assert ns[swp._APPLIED_FLAG] is True
    assert ns["flush_session"] is swp.local_flush_session
    assert "_git" not in ns  # not invented out of thin air
    err = capsys.readouterr().err
    assert "console windows may reappear" in err

    # (c) _git present -> rebound
    ns2 = {name: (lambda: "orig") for name in swp.REQUIRED_UPSTREAM_SYMBOLS}
    ns2["_git"] = lambda *a, **k: "upstream"
    swp.apply(ns2)
    assert ns2["_git"] is swp._local_git

    # (d) the optional name must NOT have been promoted to required
    assert "_git" not in swp.REQUIRED_UPSTREAM_SYMBOLS
    assert swp.OPTIONAL_REBINDINGS == {"_git": swp._local_git}


_CHILD_CONSOLE = (
    "import ctypes;"
    "print(ctypes.windll.kernel32.GetConsoleWindow())"
)


@pytest.mark.skipif(os.name != "nt", reason="Windows-only console behaviour")
def test_pyw_15_no_window_kwargs_really_suppresses_the_console():
    """TC-PYW-15: the real Windows behaviour, not a mock.

    WITH the kwargs the child must have no console window (handle 0). WITHOUT them a
    console-subsystem child of a console-less parent gets a NEW console, i.e. a
    non-zero handle - the negative control that proves the probe is meaningful.

    Some CI/agent sessions run on a headless window station where even an allocated
    console has no window (handle 0 for every child) and AllocConsole() fails. That is
    detected by measurement, not assumed: if THIS process cannot obtain a console
    window at all, the negative control is not observable here and only the positive
    guarantee is asserted. On a normal interactive desktop the control is asserted.
    """
    import subprocess

    from mem0_adapter import platforms

    def spawn(**extra):
        r = subprocess.run(
            [sys.executable, "-c", _CHILD_CONSOLE],
            capture_output=True, text=True, timeout=60, **extra,
        )
        assert r.returncode == 0, r.stderr[-400:]
        return int(r.stdout.strip())

    with_flags = spawn(**platforms.no_window_kwargs())
    without_flags = spawn()
    assert with_flags == 0, f"CREATE_NO_WINDOW did not suppress the console: {with_flags}"

    # The negative control is only meaningful if a flagless child actually shows a
    # console window. On a headless window station (some CI/agent sessions) every
    # child reports 0 regardless of flags and AllocConsole() fails, so the control is
    # not observable there; asserting non-zero in that case would be a lie, and
    # dropping the control silently would be a fiction. Decide by measurement.
    if without_flags == 0:
        # Headless: only the positive guarantee above is provable. Pin the flag value
        # so a typo cannot make the positive assertion pass vacuously.
        assert platforms.no_window_kwargs() == {
            "creationflags": subprocess.CREATE_NO_WINDOW
        }
    else:
        # Interactive desktop: the flagless child proves the probe can see a console,
        # so with_flags == 0 above is a real suppression, not a blind spot.
        assert with_flags == 0 != without_flags


# ============================================================ TC-PYW-16..21
# FIX handoff #2 (docs/design-and-specs/handoff-2026-12-10/FIX-2-console-window-exhaustive.md).
#
# The git fix (f930a41) was necessary but not sufficient: config._machine_label()
# calls platform.system()/platform.release(), which on Windows run `cmd /c ver`
# through a shell with no creationflags. That fires inside config.load_config(),
# i.e. on EVERY hook event, in the dispatcher, the flush worker and the MCP.
#
# These tests are spawn-audit tests, so they share one recorder: a monkeypatched
# subprocess.run/Popen that records argv, shell and creationflags instead of
# starting a process. subprocess.run delegates to Popen, so ONE real process is
# TWO records - always count pairs (handoff §2 caveat).


class SpawnSpy:
    """Record every subprocess spawn instead of performing it.

    ``procs`` is the number of REAL processes. ``subprocess.run`` delegates to
    ``Popen``, so one spawn makes TWO records (handoff §2 caveat) - only the
    ``Popen`` record is a process. ``unflagged`` are the spawns that could
    allocate a console: shell=True, or neither CREATE_NO_WINDOW nor
    DETACHED_PROCESS in creationflags.
    """

    def __init__(self, monkeypatch, cold_platform: bool = False):
        import subprocess as _sp

        self.records: list[dict] = []
        self._popen = _sp.Popen
        monkeypatch.setattr(_sp, "Popen", self._popen_spy)
        monkeypatch.setattr(_sp, "run", self._run_spy)
        # platform._syscmd_ver imports subprocess inside the function, so the
        # module-level patch above already covers it.
        if cold_platform:
            # platform.uname() memoises into platform._uname_cache, so a second
            # caller in the same process sees no spawn at all. Empty the cache so
            # the audit cannot pass just because an earlier test already probed.
            import platform

            monkeypatch.setattr(platform, "_uname_cache", None, raising=False)

    # -- the two patched entry points -------------------------------------
    def _popen_spy(self, args=None, *a, **kw):
        self.records.append(self._shape(args, kw, "Popen"))
        return _FakeProc()

    def _run_spy(self, args=None, *a, **kw):
        self.records.append(self._shape(args, kw, "run"))
        return _FakeCompleted()

    @staticmethod
    def _shape(args, kw, via: str) -> dict:
        if isinstance(args, (str, bytes)):
            argv = [args]
        elif args is None:
            argv = []
        else:
            argv = [str(x) for x in args]
        return {
            "argv": argv,
            "shell": bool(kw.get("shell")),
            "flags": int(kw.get("creationflags") or 0),
            "via": via,
        }

    # -- queries -----------------------------------------------------------
    @property
    def procs(self) -> int:
        """Real spawns. Both entry points are stubbed (no delegation), so unlike a
        delegating recorder this one yields exactly one record per spawn."""
        return len(self.records)

    @property
    def unflagged(self) -> list[dict]:
        import subprocess as _sp

        ok = _sp.CREATE_NO_WINDOW | _sp.DETACHED_PROCESS
        return [r for r in self.records
                if r["shell"] or not (r["flags"] & ok)]

    def describe(self) -> str:
        return "; ".join(
            f"{'shell ' if r['shell'] else ''}flags={r['flags']!r} {' '.join(r['argv'])[:120]}"
            for r in self.records
        ) or "(no spawns)"


class _FakeProc:
    pid = 4242

    def __init__(self, *a, **k):
        pass

    def communicate(self, *a, **k):
        return (b"", b"")

    def wait(self, *a, **k):
        return 0

    def poll(self):
        return 0

    @property
    def returncode(self):
        return 0

    def terminate(self):
        pass

    def kill(self):
        pass


class _FakeCompleted:
    returncode = 0
    stdout = ""
    stderr = ""

    def check_returncode(self):
        return None


def test_pyw_16_load_config_spawns_no_processes(monkeypatch, isolated_data):
    """TC-PYW-16: config.load_config() must not start a single process.

    Red today: _machine_label() -> platform.system()/release() -> `cmd /c ver`
    with shell=True and no creationflags -> a new console under pythonw.

    cold_platform=True because platform.uname() memoises: with a warm cache the
    probe is invisible and the test would pass while a real hook still spawns.
    """
    from mem0_adapter import config as cfg_mod

    spy = SpawnSpy(monkeypatch, cold_platform=True)
    cfg = cfg_mod.load_config(data_dir=isolated_data)
    assert cfg is not None
    assert spy.records == [], f"load_config spawned processes: {spy.describe()}"


def test_pyw_17_dispatcher_stop_only_flagged_spawns(monkeypatch, isolated_data):
    """TC-PYW-17: a full `dispatcher stop` may only spawn flagged children.

    Every spawn must carry CREATE_NO_WINDOW or DETACHED_PROCESS, and none may
    use shell=True. Red today: the `ver` child fails both conditions. The cache
    is forced cold for the same reason as TC-PYW-16.
    """
    monkeypatch.setattr(sys, "stdin", _Stdin(json.dumps(payload())))
    spy = SpawnSpy(monkeypatch, cold_platform=True)
    rc = dispatcher.main(["stop"])
    assert rc == 0
    for rec in spy.records:
        assert not rec["shell"], f"shell=True on the hook path: {rec['argv']}"
        assert rec["flags"] & (subprocess.CREATE_NO_WINDOW | subprocess.DETACHED_PROCESS), (
            f"unflagged spawn on the hook path: {rec['argv']} flags={rec['flags']}"
        )


def test_pyw_18_no_platform_probes_in_adapter():
    r"""TC-PYW-18: static guard - no platform.* probe call in adapter\mem0_adapter.

    platform.system/release/uname/win32_ver/node/processor/architecture shell out
    (or read the registry) on Windows. The rule is enforced by this scan, not by
    review, because the module caches its result and a single in-process check can
    hide a second offender (that is exactly how handoff #1 missed release()).
    """
    import re

    src_dir = ROOT / "adapter" / "mem0_adapter"
    pattern = re.compile(
        r"platform\.(system|release|uname|win32_ver|node|processor|architecture)\s*\("
    )
    hits = []
    files = sorted(src_dir.glob("*.py"))
    assert files, f"no sources found under {src_dir}"
    for f in files:
        for i, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
            if line.lstrip().startswith("#"):
                continue  # prose in a comment is not a call
            if pattern.search(line):
                hits.append(f"{f.name}:{i}: {line.strip()}")
    assert hits == [], "platform.* probe on the hook path:\n" + "\n".join(hits)


@pytest.mark.skipif(os.name != "nt", reason="Windows-only label format")
def test_pyw_19_machine_label_is_windows_and_spawn_free(monkeypatch, isolated_data):
    """TC-PYW-19: the label is still informative, and costs no process.

    Must run in a FRESH process: `platform` caches its `ver` probe, so a test
    that already imported and called it in-process can pass while a real hook
    still spawns. The child does the call and reports its own spawn count.
    """
    child = (
        "import sys, json, subprocess as sp\n"
        f"sys.path.insert(0, {str(ROOT / 'adapter')!r})\n"
        f"sys.path.insert(0, {str(ROOT / 'adapter' / 'core')!r})\n"
        "n = 0\n"
        "_p, _r = sp.Popen, sp.run\n"
        "def _pc(*a, **k):\n"
        "    global n\n"
        "    n += 1\n"
        "    return _p(*a, **k)\n"
        "def _rr(*a, **k):\n"
        "    global n\n"
        "    n += 1\n"
        "    return _r(*a, **k)\n"
        "sp.Popen, sp.run = _pc, _rr\n"
        "from mem0_adapter import config\n"
        "label = config._machine_label()\n"
        "mid = config._new_machine_id()\n"
        "print(json.dumps({'label': label, 'id': mid, 'spawns': n}))\n"
    )
    from mem0_adapter import platforms as _pf

    r = subprocess.run(
        [sys.executable, "-c", child], capture_output=True, text=True, timeout=120,
        **_pf.no_window_kwargs(),
    )
    assert r.returncode == 0, r.stderr[-500:]
    data = json.loads(r.stdout.strip().splitlines()[-1])
    assert data["spawns"] == 0, f"_machine_label/_new_machine_id spawned: {data['spawns']}"
    assert isinstance(data["label"], str) and data["label"].strip()
    assert "Windows" in data["label"], data["label"]
    assert "-" in data["id"] and len(data["id"].rsplit("-", 1)[-1]) == 8, data["id"]


def test_pyw_20_flush_worker_only_flagged_spawns(tmp_path, monkeypatch):
    """TC-PYW-20: the detached worker's own run may only spawn flagged children.

    The handoff must carry a session that HAS evidence events: with nothing to
    flush, prepare_flush short-circuits and the worker never reaches
    config.load_config(), so the audit would pass vacuously (that is exactly how
    this case first went green without a fix). With events present the worker runs
    the real flush path, which calls load_config() -> _machine_label().
    """
    import memory_core

    data = tmp_path / "wdata"
    (data / "pending").mkdir(parents=True)
    monkeypatch.setenv("MEM0_CODE_DATA_DIR", str(data))
    monkeypatch.setenv("MEM0_USER_ID", "test-pyw20")

    sid = "sess-pyw20"
    store = memory_core.EvidenceStore(data / "evidence.sqlite3")
    try:
        repo = store.repo_for_session(sid, str(ROOT))
        store.record_event(repo, sid, "session_start", {"source": "startup"})
        store.record_event(repo, sid, "user_prompt", {"prompt": "durable fact"})
    finally:
        store.close()

    # The hook renames the handoff to .running before launching the worker.
    handoff = data / "pending" / "pyw20.running"
    handoff.write_text(
        json.dumps({
            "hook_input": {"session_id": sid, "cwd": str(ROOT),
                           "transcript_path": str(tmp_path / "missing.jsonl")},
            "reason": "checkpoint",
            "wait_for_inflight": False,
        }),
        encoding="utf-8",
    )
    monkeypatch.setattr(sys, "argv", ["flush_worker", str(handoff)])

    import flush_worker
    from mem0_adapter import config as cfg_mod

    # Non-vacuity guard: prove the run actually reached the config load, which is
    # the call that used to spawn `ver`. Without it the case passes on a run that
    # short-circuited and never touched the audited path.
    reached = {"n": 0}
    real_load = cfg_mod.load_config

    def _counting_load(**kw):
        reached["n"] += 1
        return real_load(**kw)

    monkeypatch.setattr(cfg_mod, "load_config", _counting_load)

    spy = SpawnSpy(monkeypatch, cold_platform=True)
    rc = flush_worker.main()
    assert rc == 0
    assert reached["n"] > 0, (
        "the worker never reached config.load_config() - the audit would be "
        "vacuous; the handoff must carry a session with evidence events"
    )
    for rec in spy.records:
        assert not rec["shell"], f"shell=True in the worker: {rec['argv']}"
        assert rec["flags"] & (subprocess.CREATE_NO_WINDOW | subprocess.DETACHED_PROCESS), (
            f"unflagged spawn in the worker: {rec['argv']} flags={rec['flags']}"
        )


def test_pyw_21_detached_children_keep_their_flags(monkeypatch, isolated_data):
    """TC-PYW-21: the two legitimate detached children keep their flags.

    Asserted as kwargs only - no process is started. The worker and the bridge
    deliberately use DETACHED_PROCESS (not CREATE_NO_WINDOW); this pins that so
    a future "just add CREATE_NO_WINDOW everywhere" change cannot regress them.
    """
    import memory_core

    kw = memory_core.detached_process_kwargs("win32")
    assert kw == {
        "creationflags": subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    }

    from mem0_adapter import bridge

    class _Cfg:
        python_exe = sys.executable

    spy = SpawnSpy(monkeypatch)
    assert bridge.spawn_bridge(_Cfg()) is True
    assert spy.procs == 1, spy.describe()
    rec = spy.records[-1]  # the Popen record
    assert rec["flags"] & subprocess.DETACHED_PROCESS
    assert rec["flags"] & subprocess.CREATE_NEW_PROCESS_GROUP
    assert not rec["shell"]
    # STARTF_USESHOWWINDOW/SW_HIDE are passed via startupinfo, which the shape
    # spy cannot see through kwargs alone - assert the real call instead.
    seen: dict = {}

    def _capture(cmd, **kwargs):
        seen.update(kwargs)
        return _FakeProc()

    monkeypatch.setattr(subprocess, "Popen", _capture)
    assert bridge.spawn_bridge(_Cfg()) is True
    if os.name == "nt":
        si = seen.get("startupinfo")
        assert si is not None, "bridge spawn lost its STARTUPINFO"
        assert si.dwFlags & subprocess.STARTF_USESHOWWINDOW
        assert si.wShowWindow == subprocess.SW_HIDE
        assert seen["creationflags"] & subprocess.DETACHED_PROCESS
    else:
        assert seen.get("start_new_session") is True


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
# Extended TDD matrix for the trampoline guard (DESIGN-pythonw-window-removal.md §8).
# TC-PYW-22/23 pin the substitution itself; the cases below pin the edge cases, the
# fail-safe paths, the explicit modes, the warning contract and the renderer wiring.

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
    # PI-3.9 added sessionEnd to medium coverage.
    assert set(hooks) == {"sessionStart", "userPromptSubmitted", "agentStop",
                          "preCompact", "sessionEnd"}
    expected_exe = str(base / "pythonw.exe")
    for key, entries in hooks.items():
        cmd = entries[0]["hooks"][0]["command"]
        assert expected_exe in cmd, (key, cmd)
        assert str(scripts) not in cmd, (key, cmd)
    assert any("trampoline" in w for w in warnings)
