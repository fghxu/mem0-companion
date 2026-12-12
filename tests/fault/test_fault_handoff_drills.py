"""Handoff / retry fault drills (TEST-PLAN §23). Plan TC-FLT-02, 03, 06, 07.

``test_fault_drills.py`` numbers its own cases from the steps 1-14 build (its
``test_flt_06`` is the WAL-lock drill and its ``test_flt_07`` is the corrupt-config
drill, which is plan **TC-FLT-05**). The plan's FLT-02/03/06/07 are the handoff and
retry-budget cases and live here. Deviation D31 covers the numbering collision.

Offline: the LLM is a fake stack module on a refused loopback port; no worker ever
reaches the network (SPEC §4).
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
for p in (ROOT / "adapter", ROOT / "adapter" / "core"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import hook_runner
import memory_core
import mem0_adapter.local_swap as swp
from mem0_adapter import status as status_mod
from mem0_adapter.config import load_config
from mem0_adapter.provenance import open_registry

CORE = ROOT / "adapter" / "core"


@pytest.fixture
def cfg(tmp_path):
    return load_config(data_dir=tmp_path / "cfg", env={"MEM0_USER_ID": "smoke-test"})


def _refused_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


# ------------------------------------------------------------------ TC-FLT-02


FAKE_STACK = '''"""Fake mem0 stack: get_memory() -> object whose add() fails like a dead LLM."""


class _BrokenMemory:
    def add(self, messages, **kw):
        raise ConnectionRefusedError(
            "[WinError 10061] No connection could be made because the target machine "
            "actively refused it: 127.0.0.1:PORT"
        )

    def search(self, query, **kw):
        return {"results": []}


def get_memory():
    return _BrokenMemory()
'''


def _events(sid: str) -> list[dict]:
    return [
        {"type": "session.start", "data": {"sessionId": sid, "workspacePath": "C:/proj",
                                           "host": "vscode"}},
        {"type": "user.message", "data": {"content": "We chose Postgres 16 for storage."}},
    ]


def test_flt_02_llm_refused_flush_errors_handoff_requeued_reason_logged(tmp_path):
    """Plan TC-FLT-02: LLM port refused -> flush `error`, handoff requeued,
    `flush-worker.log` shows the reason. Red-first failure: silent success."""
    dead = _refused_port()
    data = tmp_path / "data"
    (data / "pending").mkdir(parents=True)

    stack = tmp_path / "fakestack"
    stack.mkdir()
    (stack / "fake_llm_stack.py").write_text(
        FAKE_STACK.replace("PORT", repr(dead)), encoding="utf-8"
    )

    sid = "sess-flt02"
    sdir = tmp_path / "session-state" / sid
    sdir.mkdir(parents=True)
    (sdir / "events.jsonl").write_text(
        "\n".join(json.dumps(e) for e in _events(sid)) + "\n", encoding="utf-8"
    )

    env = dict(os.environ)
    env["MEM0_CODE_DATA_DIR"] = str(data)
    env["MEM0_USER_ID"] = "smoke-test-fault"
    env["MEM0_CODE_MEM0_INSTALL"] = str(stack)
    env["MEM0_CODE_MEM0_FACTORY"] = "fake_llm_stack:get_memory"

    # The evidence store must hold events, or prepare_flush short-circuits to
    # nothing-to-flush before the LLM is ever reached.
    store = memory_core.EvidenceStore(data / "evidence.sqlite3")
    try:
        repo = store.repo_for_session(sid, "C:/proj")
        store.record_event(repo, sid, "session_start", {"source": "startup"})
        store.record_event(repo, sid, "user_prompt", {"prompt": "We chose Postgres 16."})
    finally:
        store.close()

    # The hook renames the handoff to .running before launching the worker, so the
    # worker always receives a .running path.
    handoff = data / "pending" / "flt02.running"
    handoff.write_text(json.dumps({
        "hook_input": {"session_id": sid, "cwd": "C:/proj",
                       "transcript_path": str(sdir / "events.jsonl")},
        "reason": "session-end",
    }), encoding="utf-8")

    log = data / "flush-worker.log"
    with open(log, "a", encoding="utf-8") as fh:
        r = subprocess.run(
            [sys.executable, str(CORE / "flush_worker.py"), str(handoff)],
            stdout=fh, stderr=fh, env=env, cwd=str(ROOT / "adapter"), timeout=120,
        )

    text = log.read_text(encoding="utf-8", errors="replace") if log.is_file() else ""
    assert "Traceback (most recent call last)" not in text, text
    # 1. the flush reported an error, not a silent success
    assert '"status": "error"' in text, f"worker did not report an error: {text}"
    # 2. the reason (the refused endpoint) is in the worker log
    assert "add-failed" in text and str(dead) in text, f"reason missing: {text}"
    # 3. the handoff was requeued (.running -> .json), not consumed
    assert not handoff.exists(), "worker left the handoff .running"
    assert handoff.with_suffix(".json").is_file(), "handoff was not requeued"
    assert r.returncode == 0

    # 4. the evidence store recorded the failed attempt (bounded-retry budget)
    store = memory_core.EvidenceStore(data / "evidence.sqlite3")
    try:
        row = store.conn.execute(
            "SELECT status, attempts, error FROM flushes WHERE session_id=?", (sid,)
        ).fetchone()
    finally:
        store.close()
    assert row is not None and row["status"] == "error"
    assert row["attempts"] >= 1
    assert "add-failed" in (row["error"] or "")


# ------------------------------------------------------------------ TC-FLT-03


def _write_running(data: Path, name: str = "flt03") -> Path:
    pending = data / "pending"
    pending.mkdir(parents=True, exist_ok=True)
    running = pending / f"{name}.running"
    running.write_text(json.dumps({
        "hook_input": {"session_id": "sess-killed", "cwd": "C:/proj"},
        "reason": "session-end",
    }), encoding="utf-8")
    return running


def _age(path: Path, seconds: float) -> None:
    old = time.time() - seconds
    os.utime(path, (old, old))


def test_flt_03_worker_killed_mid_flush_is_recovered_after_stale_window(
        tmp_path, monkeypatch):
    """Plan TC-FLT-03: worker killed mid-flush -> `.running` becomes recoverable
    after the stale window and is retried. Red-first failure: stuck forever."""
    data = tmp_path / "data"
    running = _write_running(data)
    monkeypatch.setenv("MEM0_CODE_DATA_DIR", str(data))

    launched: list[Path] = []
    monkeypatch.setattr(hook_runner, "_launch_handoff",
                        lambda p: launched.append(Path(p)) or False)

    # A live worker still owns the handoff: it must NOT be taken away.
    assert hook_runner.recover_pending_handoffs() == 0
    assert running.is_file(), "a fresh .running was recovered while still in flight"
    assert launched == []

    # Past the stale window the worker is gone; the handoff is recoverable again.
    _age(running, hook_runner.STALE_RUNNING_SECONDS + 60)
    hook_runner.recover_pending_handoffs()
    assert not running.exists(), "stale .running was not released"
    assert launched == [data / "pending" / "flt03.json"], "stale handoff not retried"
    assert (data / "pending" / "flt03.json").is_file()


# ------------------------------------------------------------------ TC-FLT-06


def test_flt_06_handoff_older_than_seven_days_is_dropped_without_retry(
        tmp_path, monkeypatch):
    """Plan TC-FLT-06: `.running` older than 7 days -> deleted, no retry storm.
    Red-first failure: infinite retries."""
    data = tmp_path / "data"
    running = _write_running(data, "flt06")
    monkeypatch.setenv("MEM0_CODE_DATA_DIR", str(data))

    launched: list[Path] = []
    monkeypatch.setattr(hook_runner, "_launch_handoff",
                        lambda p: launched.append(Path(p)) or False)

    _age(running, hook_runner.PENDING_EXPIRY_SECONDS + 3600)
    assert hook_runner.recover_pending_handoffs() == 0
    assert not running.exists()
    assert not (data / "pending" / "flt06.json").exists(), "expired handoff was retried"
    assert launched == [], "expired handoff launched a worker"


def test_flt_06b_young_handoff_inside_the_window_is_still_retried(
        tmp_path, monkeypatch):
    """Negative control for TC-FLT-06: the drop above is the expiry, not a broken
    recovery loop."""
    data = tmp_path / "data"
    handoff = data / "pending"
    handoff.mkdir(parents=True)
    young = handoff / "flt06b.json"
    young.write_text(json.dumps({"hook_input": {"session_id": "s"}, "reason": "stop"}),
                     encoding="utf-8")
    monkeypatch.setenv("MEM0_CODE_DATA_DIR", str(data))

    launched: list[Path] = []
    monkeypatch.setattr(hook_runner, "_launch_handoff",
                        lambda p: launched.append(Path(p)) or False)
    hook_runner.recover_pending_handoffs()
    assert launched == [young]


# ------------------------------------------------------------------ TC-FLT-04


def test_flt_04_malformed_lines_capture_succeeds_with_counts(tmp_path, monkeypatch, cfg):
    """Plan TC-FLT-04: transcript with 5 malformed lines -> capture succeeds on the
    rest, counts recorded. Red-first failure: abort.

    The parser-level drills (TC-TRA-03/07) prove the reader skips and flags; this
    proves the *pipeline* still extracts and still records the damage.
    """
    from mem0_adapter import capture

    class FakeMem:
        def __init__(self):
            self.n = 0

        def add(self, messages, **kw):
            out = []
            for _ in messages:
                self.n += 1
                out.append({"id": f"m-{self.n}", "event": "ADD", "memory": "x"})
            return {"results": out}

        def search(self, query, **kw):
            return {"results": []}

    fake = FakeMem()
    monkeypatch.setattr(swp, "memory", lambda: fake)

    sid = "sess-flt04"
    good = [
        {"type": "session.start", "data": {"sessionId": sid, "workspacePath": "C:/proj",
                                           "host": "vscode"}},
        {"type": "user.message", "data": {"content": "We use Python 3.12 here."}},
        {"type": "assistant.message", "data": {"content": "Noted, 3.12."}},
    ]
    lines = [json.dumps(good[0]), "{ not json", "also, not, json", "[1,2,3]",
             json.dumps(good[1]), "", json.dumps(good[2]), "trailing garbage"]
    sdir = tmp_path / "session-state" / sid
    sdir.mkdir(parents=True)
    (sdir / "events.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")

    res = capture.capture_session(
        sid, reason="stop", cfg=cfg,
        hook_input={"session_id": sid, "cwd": "C:/proj",
                    "transcript_path": str(sdir / "events.jsonl")},
    )
    assert res["status"] == "semantic-succeeded", res
    assert res["memory_count"] >= 1 and fake.n >= 1

    reg = open_registry(cfg)
    try:
        row = reg.get_session(cfg.machine_id, sid)
    finally:
        reg.close()
    assert row is not None
    assert row["lines_skipped"] == 4, row["lines_skipped"]
    assert row["cursor"] > 0, "cursor must advance past the malformed bytes"
    # 4 of 8 lines is exactly 50 %, which is not > SUSPECT_RATIO: still "ok".
    assert row["status"] == "ok"


# ------------------------------------------------------------------ TC-FLT-07


def test_flt_07_missing_transcript_bounded_attempts_then_gives_up(tmp_path, monkeypatch,
                                                                  cfg):
    """Plan TC-FLT-07: missing transcript for consecutive flushes -> bounded attempts,
    then terminal, and visible in ``status``. Red-first failure: unbounded retries."""
    class DeadMemory:
        def add(self, *a, **k):  # never reached: the transcript is gone first
            raise AssertionError("capture must not reach add() without a transcript")

    monkeypatch.setattr(swp, "memory", lambda: DeadMemory())

    sid = "sess-flt07"
    store = memory_core.EvidenceStore(tmp_path / "evidence-flt07.sqlite3")
    try:
        repo = store.repo_for_session(sid, "C:/proj")
        store.record_event(repo, sid, "session_start", {"source": "startup"})
        store.record_event(repo, sid, "user_prompt", {"prompt": "durable fact"})

        hook_input = {"session_id": sid, "cwd": "C:/proj",
                      "transcript_path": str(tmp_path / "gone" / "events.jsonl")}

        results = []
        for _ in range(memory_core.MAX_FLUSH_ATTEMPTS):
            results.append(swp.local_flush_session(store, hook_input, "session-end",
                                                   cfg=cfg))
        # F8: the flush result is a structured worker line, so assert the
        # status/error fields instead of exact dict equality.
        assert all(r["status"] == "error" and r["reason_code"] == "missing-transcript"
                   for r in results), results

        row = store.conn.execute(
            "SELECT status, attempts FROM flushes WHERE session_id=?", (sid,)
        ).fetchone()
        assert row["attempts"] == memory_core.MAX_FLUSH_ATTEMPTS
        assert row["status"] == "error"

        # The budget is spent: prepare_flush marks the packet gave-up and releases
        # its events (F3). The same call then re-prepares the identical event range
        # (deterministic packet_id, so the row is reused) and makes exactly one more
        # attempt — one attempt per call, never a retry storm, and the events are
        # re-tagged rather than silently dropped (S307 semantics).
        again = swp.local_flush_session(store, hook_input, "session-end", cfg=cfg)
        assert again["status"] == "error", again
        assert again["reason_code"] == "missing-transcript", again
        assert again["attempt"] == memory_core.MAX_FLUSH_ATTEMPTS + 1, again
        rows2 = store.conn.execute(
            "SELECT status, attempts FROM flushes WHERE session_id=?", (sid,)
        ).fetchall()
        assert len(rows2) == 1, rows2
        assert tuple(rows2[0]) == ("error", memory_core.MAX_FLUSH_ATTEMPTS + 1), rows2
        retagged = store.conn.execute(
            "SELECT COUNT(*) AS c FROM events WHERE flush_id IS NOT NULL"
        ).fetchone()
        assert retagged["c"] >= 1, "released events must be re-tagged, not lost"
    finally:
        store.close()

    # R-OBS-03: the terminal state is visible to the operator via `status`.
    monkeypatch.setenv("MEM0_CODE_DATA_DIR", str(cfg.data_dir))
    report = status_mod.status_report()
    assert report["registry"]["sessions_by_status"].get("missing-transcript") == 1


def test_flt_07_status_paths_reports_worker_log(tmp_path, monkeypatch, cfg):
    """R-OBS-02 / plan TC-FLT-07 visibility half: `status --paths` must surface the
    worker log whose reason TC-FLT-02 depends on."""
    payload = b"boom\n"
    (Path(cfg.data_dir) / "flush-worker.log").write_bytes(payload)
    monkeypatch.setenv("MEM0_CODE_DATA_DIR", str(cfg.data_dir))
    report = status_mod.status_report(paths_only=True)
    entry = {f["name"]: f for f in report["files"]}["worker_log"]
    assert entry["exists"] is True and entry["size_bytes"] == len(payload)
    assert entry["mtime"]
