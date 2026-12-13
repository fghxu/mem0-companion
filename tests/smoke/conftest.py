"""Smoke fixtures for the 2026-12-11 fix suite (SMOKE-TESTS.md §0.4/§0.5).

Isolation contract (§0.3, non-negotiable):
1. Every test gets a fresh temp HOME (USERPROFILE+HOME) and a cleared MEM0_*/
   PLUGIN_OPTION_*/CLAUDE_PLUGIN_* environment BEFORE mem0_adapter/memory_core are
   used. No test may read or write the live %USERPROFILE%\\.mem0 or .copilot.
2. The LLM is always the FakeMemory seam (llm_provider.memory + local_swap.memory).
3. The dispatcher runs in-process for logic and as a subprocess for process edges.
4. A worker handoff is driven by the detached launch OR in-process, never both.
5. RUN_SMOKE_KEEP=1 keeps temp dirs and prints their paths.
6. The session-scoped live guard (§S1113) proves the real trees were not modified.
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
ADAPTER = ROOT / "adapter"
CORE = ADAPTER / "core"
for _p in (str(ADAPTER), str(CORE)):
    if _p not in sys.path:
        sys.path.insert(0, _p)


def _clear_plugin_env(monkeypatch) -> None:
    for key in list(os.environ):
        if key.startswith(("MEM0_", "PLUGIN_OPTION_", "CLAUDE_PLUGIN_",
                           "PLUGIN_DATA", "CLAUDE_PLUGIN_DATA")):
            monkeypatch.delenv(key, raising=False)


@pytest.fixture(autouse=True)
def _clear_autoschedule_caches():
    """Drop the process-global once-log and probe cache (S503/S506).

    Both are per-process dedupe state. When unit and smoke run in one pytest
    process, a unit test that logged "auto-flush disabled" or probed
    127.0.0.1:3030 would otherwise suppress the smoke test's own write/probe
    and make it fail for the wrong reason.
    """
    try:
        from mem0_adapter import autoschedule
    except ImportError:  # pragma: no cover - adapter always importable here
        yield
        return
    autoschedule._logged.clear()
    autoschedule._probe_cache.clear()
    yield


@pytest.fixture
def isolated_env(tmp_path, monkeypatch):
    """Fresh HOME + clean env. MEM0_CODE_DATA_DIR stays unset unless a case sets it."""
    _clear_plugin_env(monkeypatch)
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("MEM0_USER_ID", "smoke")
    return tmp_path


@pytest.fixture
def cfg(isolated_env, monkeypatch):
    from mem0_adapter.config import load_config

    c = load_config(data_dir=isolated_env / "data", env={"MEM0_USER_ID": "smoke"})
    monkeypatch.setenv("MEM0_CODE_DATA_DIR", str(c.data_dir))
    return c


@pytest.fixture
def default_cfg(isolated_env):
    """Default-dir resolution: no data_dir argument, no env override (S201/S203)."""
    from mem0_adapter.config import load_config

    return load_config(env={"MEM0_USER_ID": "smoke"})


# --------------------------------------------------------------------- fake memory


class FakeMemory:
    """Add-only fake with mem0-like exact-text dedupe; no network (SMOKE §0.4)."""

    def __init__(self, fail=False, dedupe=True):
        self.calls: list[dict] = []
        self.fail = fail
        self.dedupe = dedupe
        self.seen: set[str] = set()
        self.n = 0

    def add(self, messages, *, user_id=None, run_id=None, metadata=None,
            prompt=None, **kw):
        if self.fail:
            raise RuntimeError("simulated LLM down")
        self.calls.append({"messages": messages, "user_id": user_id,
                           "run_id": run_id, "metadata": metadata})
        out = []
        for m in messages:
            text = m["content"]
            if self.dedupe:
                if text in self.seen:
                    continue
                self.seen.add(text)
            self.n += 1
            out.append({"id": f"mem-{self.n}", "event": "ADD", "memory": text})
        return {"results": out}


@pytest.fixture
def fake_memory(monkeypatch):
    import mem0_adapter.llm_provider as lp
    import mem0_adapter.local_swap as swp

    fake = FakeMemory()
    monkeypatch.setattr(lp, "memory", lambda cfg=None: fake)
    monkeypatch.setattr(swp, "memory", lambda cfg=None: fake)
    monkeypatch.setattr(swp, "_MEMORY_SINGLETON", None)
    return fake


# --------------------------------------------------------------------- subprocess hook


def _run_hook(action, payload, *, data_dir=None, env_extra=None, timeout=60,
              interpreter=None):
    """Run the real dispatcher as a subprocess.

    ``data_dir=None`` deliberately leaves MEM0_CODE_DATA_DIR unset (the F2
    default-resolution case); pass cfg.data_dir to isolate F1/F3 behaviour.
    """
    env = os.environ.copy()
    env.pop("MEM0_CODE_DATA_DIR", None)
    for key in [k for k in env
                if k.startswith(("MEM0_", "PLUGIN_OPTION_", "CLAUDE_PLUGIN_"))]:
        if key not in ("MEM0_USER_ID",):
            env.pop(key, None)
    env.update({"PYTHONPATH": os.pathsep.join([str(ADAPTER), str(CORE)]),
                "MEM0_USER_ID": "smoke",
                "PYTHONIOENCODING": "utf-8"})
    if data_dir:
        env["MEM0_CODE_DATA_DIR"] = str(data_dir)
    env.update(env_extra or {})
    exe = interpreter or sys.executable
    stdin = payload if isinstance(payload, bytes) else json.dumps(payload).encode("utf-8")
    return subprocess.run(
        [exe, str(ADAPTER / "mem0_adapter" / "dispatcher.py"), *action],
        input=stdin, capture_output=True,
        env=env, timeout=timeout)


@pytest.fixture
def run_hook():
    return _run_hook


@pytest.fixture
def db():
    def query(path, sql, args=()):
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        con.row_factory = sqlite3.Row
        try:
            return [dict(r) for r in con.execute(sql, args)]
        finally:
            con.close()
    return query


@pytest.fixture
def session_state(isolated_env):
    """Write ~/.copilot/session-state/<sid>/events.jsonl from (role, text) pairs."""
    def make(sid, messages, *, cwd=None, start="2026-12-11T00:00:00Z"):
        sdir = isolated_env / ".copilot" / "session-state" / sid
        sdir.mkdir(parents=True, exist_ok=True)
        events = [{
            "type": "session.start",
            "data": {"sessionId": sid, "startTime": start, "selectedModel": "test-model",
                     "producer": "vscode-copilot-migration",
                     "context": {"cwd": str(cwd or ROOT)}}},
        ]
        for i, (role, text) in enumerate(messages, start=1):
            events.append({
                "type": "user.message" if role == "user" else "assistant.message",
                "timestamp": f"2026-12-11T00:00:{i:02d}Z",
                "data": {"content": text}})
        path = sdir / "events.jsonl"
        path.write_text("\n".join(json.dumps(e) for e in events) + "\n",
                        encoding="utf-8")
        return path
    return make


@pytest.fixture
def rendered_hooks():
    from mem0_adapter import install as install_mod

    def render(coverage="medium", python_exe=None):
        return install_mod.render_hooks(
            str(python_exe or sys.executable),
            str(ADAPTER / "mem0_adapter" / "dispatcher.py"),
            coverage, hook_python_mode="python")
    return render


def wait_flush_line(log: Path, timeout=25.0):
    """Tail flush-worker.log until a JSON line appears (SMOKE §0.5)."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if log.is_file():
            lines = [x for x in log.read_text("utf-8", "replace").splitlines() if x.strip()]
            if lines:
                return json.loads(lines[-1])
        time.sleep(0.2)
    raise AssertionError(f"no worker output in {log}")


@pytest.fixture
def wait_worker():
    return wait_flush_line


def pythonw_or_skip() -> str:
    """Resolved pythonw.exe next to the current interpreter, else skip (SMOKE §0.3.3)."""
    cand = Path(sys.executable).with_name("pythonw.exe")
    if not cand.is_file():
        pytest.skip("pythonw.exe not present next to the test interpreter")
    return str(cand)


@pytest.fixture
def pythonw():
    return pythonw_or_skip()


# --------------------------------------------------------------------- live guard (S1113)


def _tree_snapshot(root: Path, *, deep: bool):
    """(relpath -> (mtime_ns, size)) for files under ``root``.

    ``deep=False`` snapshots only top-level entries: the VS Code host writes
    session-state/telemetry concurrently with any test run, so the guard is strict
    where only our code writes (~/.mem0, ~/.copilot/hooks) and structural elsewhere.
    """
    out: dict[str, tuple[int, int]] = {}
    if not root.is_dir():
        return out
    it = root.rglob("*") if deep else root.iterdir()
    for p in it:
        try:
            if p.is_file():
                st = p.stat()
                out[p.relative_to(root).as_posix()] = (st.st_mtime_ns, st.st_size)
            elif deep is False and p.is_dir():
                out[p.name + "/"] = (0, 0)
        except OSError:
            continue
    return out


def _live_hook_lines(home: Path) -> int:
    """Total lines across the live hook audit logs (proof a real hook fired)."""
    total = 0
    for log in (home / ".mem0").glob("*/logs/hooks.jsonl"):
        try:
            with log.open("rb") as fh:
                total += sum(1 for _ in fh)
        except OSError:
            continue
    return total


def _live_worker_lines(home: Path) -> int:
    """Total lines across the live flush-worker logs (proof the live worker ran).

    The worker writes evidence/provenance/worker-log directly when it retries a
    handoff; no hook fires, so the hook audit log stays flat. Growth here is a
    second legitimate live-host explanation for ~/.mem0 churn.
    """
    total = 0
    for log in (home / ".mem0").glob("*/flush-worker.log"):
        try:
            with log.open("rb") as fh:
                total += sum(1 for _ in fh)
        except OSError:
            continue
    return total


@pytest.fixture(scope="session", autouse=True)
def live_write_guard(tmp_path_factory):
    """S1113: nothing in the suite may modify the real ``~/.mem0`` / ``~/.copilot``.

    Every test process runs with ``USERPROFILE``/``HOME`` pointed at its own temp
    dir, so a test *cannot* write into the live trees; the VS Code host that runs
    this very session can, and does, at every turn boundary. The guard therefore
    demands an explanation for each change:

    * a changed path naming test-tmp artifacts (``pytest-of-*``) -> the suite wrote
      into the live tree: always a failure;
    * any change at all with no growth in the live hook audit log -> unexplained:
      a failure;
    * changes while the live hook log grew -> the host fired real hooks mid-run:
      tolerated and reported.
    """
    if os.environ.get("RUN_SMOKE_TOUCH_LIVE") == "1":
        yield
        return
    home = Path(os.path.expanduser("~"))
    live_mem0 = home / ".mem0"
    live_copilot = home / ".copilot"
    before = {
        ".mem0": _tree_snapshot(live_mem0, deep=True),
        "hooks": _tree_snapshot(live_copilot / "hooks", deep=True),
        "copilot_top": _tree_snapshot(live_copilot, deep=False),
    }
    lines_before = _live_hook_lines(home)
    worker_before = _live_worker_lines(home)
    started = time.time()
    yield
    after_mem0 = _tree_snapshot(live_mem0, deep=True)
    before_mem0 = before[".mem0"]
    changed: list[str] = []
    for path, (mtime, size) in after_mem0.items():
        old = before_mem0.get(path)
        if old is None:
            changed.append(f"~/.mem0 gained {path}")
        elif old != (mtime, size):
            changed.append(f"~/.mem0 changed {path}")
    for path in before_mem0:
        if path not in after_mem0:
            changed.append(f"~/.mem0 lost {path}")
    after_hooks = _tree_snapshot(live_copilot / "hooks", deep=True)
    for path, val in after_hooks.items():
        old = before["hooks"].get(path)
        if old is None:
            changed.append(f"~/.copilot/hooks gained {path}")
        elif old != val:
            changed.append(f"~/.copilot/hooks changed {path}")
    after_top = _tree_snapshot(live_copilot, deep=False)
    for path in after_top:
        if path not in before["copilot_top"]:
            changed.append(f"~/.copilot gained top-level entry {path}")

    window = time.strftime("%H:%M:%S", time.localtime(started))
    if not changed:
        return
    # 1. A path that names test tmp space is the suite writing live: never tolerated.
    markers = ("pytest-of-", "pytest_temp", tmp_path_factory.getbasetemp().name)
    ours = [c for c in changed if any(m in c for m in markers)]
    if ours:
        pytest.fail("S1113: the smoke suite wrote into the live trees: "
                    + "; ".join(ours[:12]))
    # 2. Explain the rest: did the live host fire hooks or run its worker mid-run?
    #    A hook firing grows hooks.jsonl; a worker retry grows flush-worker.log
    #    (and rewrites evidence/provenance) without any hook. Either is the live
    #    install acting on its own schedule, not the suite writing into live trees.
    lines_after = _live_hook_lines(home)
    worker_after = _live_worker_lines(home)
    msg = (f"live trees changed during the smoke suite (window opened {window}): "
           + "; ".join(changed[:12]))
    if lines_after <= lines_before and worker_after <= worker_before:
        pytest.fail("S1113: " + msg
                    + " -- neither the live hook audit log nor the live flush-worker "
                      "log grew, so no live hook or worker can explain these writes. "
                      "Investigate before trusting the run.")
    grew = (lines_after - lines_before) + (worker_after - worker_before)
    print(f"S1113: tolerated ({grew} live hook/worker records written "
          "by the host during the run): " + msg)


# --------------------------------------------------------------------- misc fixtures


@pytest.fixture
def freeze_clock(monkeypatch):
    """Freeze wall-clock reads (F10 date rollover). Returns a setter."""
    import datetime as dt

    state = {"now": dt.datetime(2026, 12, 11, 23, 59, 59, 999000)}

    class FrozenDateTime(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return state["now"] if tz is None else state["now"].replace(tzinfo=tz)

    monkeypatch.setattr(dt, "datetime", FrozenDateTime)
    monkeypatch.setattr(time, "time", lambda: state["now"].timestamp())

    def set_now(value):
        state["now"] = value

    set_now.state = state
    return set_now


@pytest.fixture
def audit_lines():
    def read(path):
        p = Path(path)
        if not p.is_file():
            return []
        rows = [json.loads(x) for x in p.read_text("utf-8").splitlines() if x.strip()]
        return sorted(rows, key=lambda r: r.get("ts", ""))
    return read


@pytest.fixture
def stub_stack(isolated_env, monkeypatch):
    """Temp ``mem0_local`` whose load_config() raises: proves decoupling (F6)."""
    root = isolated_env / "stackstub"
    root.mkdir(parents=True, exist_ok=True)
    (root / "mem0_local.py").write_text(
        "def load_config(*a, **kw):\n"
        "    raise RuntimeError('loopback only')\n\n"
        "def get_memory(*a, **kw):\n"
        "    raise RuntimeError('loopback only')\n",
        encoding="utf-8")
    monkeypatch.syspath_prepend(str(root))
    sys.modules.pop("mem0_local", None)
    yield root
    sys.modules.pop("mem0_local", None)
