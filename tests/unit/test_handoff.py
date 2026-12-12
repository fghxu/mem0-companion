"""F3 handoff unit tests (FIX-DESIGN 2026-12-11 F3).

Covers the adapter-owned handoff module's pure logic: stable-name enqueue
(S302/S315), single-writer dispatcher (S304), the stale reaper (S308/S309),
the invalid-threshold fallback (S323) and the gave-up event release (S307).
No LLM, no worker process — the launch seam is patched, the store is a real
temp SQLite file.
"""
from __future__ import annotations

import json
import sqlite3
import sys
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
for p in (ROOT / "adapter", ROOT / "adapter" / "core"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import hook_runner
import memory_core
from mem0_adapter import dispatcher, handoff


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    from mem0_adapter.config import load_config

    c = load_config(data_dir=tmp_path / "data", env={"MEM0_USER_ID": "smoke-test"})
    monkeypatch.setenv("MEM0_CODE_DATA_DIR", str(c.data_dir))
    return c


@pytest.fixture
def store(cfg):
    s = memory_core.EvidenceStore(Path(cfg.data_dir) / "evidence.sqlite3")
    yield s
    s.close()


@pytest.fixture
def launched(monkeypatch):
    calls: list[Path] = []
    monkeypatch.setattr(hook_runner, "_launch_handoff",
                        lambda p: (calls.append(Path(p)), True)[1])
    return calls


def pending(cfg) -> Path:
    return Path(cfg.data_dir) / "pending"


def age_flush(db_path: Path, packet_id: str, seconds: float) -> None:
    old = (datetime.now(timezone.utc) - timedelta(seconds=seconds)).isoformat()
    con = sqlite3.connect(db_path)
    try:
        con.execute("UPDATE flushes SET updated_at = ? WHERE packet_id = ?",
                    (old, packet_id))
        con.commit()
    finally:
        con.close()


def payload(sid="s1", cwd=None):
    return {"session_id": sid, "cwd": cwd or str(Path.cwd()), "prompt": "note this"}


# ------------------------------------------------------------- enqueue (S302/S315)


def test_enqueue_stable_name_and_replay_is_noop(cfg, store, launched):
    """S302 logic: same (cwd, session, reason) -> one file, one launch."""
    dispatcher.run("user-prompt", payload(), cfg=cfg, store=store,
                   search_fn=lambda *a, **k: None)
    p = Path(cfg.data_dir) / "evidence.sqlite3"
    repo = store.repo_for_session("s1", payload()["cwd"])

    first = handoff.enqueue(payload(), "pre-compact", repo, "s1")
    second = handoff.enqueue(payload(), "pre-compact", repo, "s1")
    assert first is not None and second is None
    assert len(launched) == 1
    files = list(pending(cfg).glob("*.json"))
    assert len(files) == 1 and files[0] == first
    # a different reason is a different handoff
    third = handoff.enqueue(payload(), "session-end", repo, "s1")
    assert third is not None and third != first
    assert len(list(pending(cfg).glob("*.json"))) == 2
    # the file carries the F3 envelope
    data = json.loads(first.read_text(encoding="utf-8"))
    assert data["session_id"] == "s1"
    assert data["reason"] == "pre-compact"
    assert data["wait_for_inflight"] is False
    assert data["attempts"] == 0
    assert p.is_file()


def test_enqueue_race_leaves_exactly_one_file(cfg, store, launched):
    """S315 logic: two concurrent enqueues of the same triple -> one file, one launch."""
    repo = store.repo_for_session("s1", payload()["cwd"])
    barrier = threading.Barrier(2)
    results: list = []

    def worker():
        barrier.wait()
        results.append(handoff.enqueue(payload(), "pre-compact", repo, "s1"))

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert len(list(pending(cfg).glob("*.json"))) == 1
    assert len(launched) == 1
    assert sum(1 for r in results if r is not None) == 1


def test_enqueue_skips_fresh_running(cfg, store, launched):
    """S309 logic: a live .running for the same name suppresses re-enqueue."""
    repo = store.repo_for_session("s1", payload()["cwd"])
    name = handoff.handoff_name(payload()["cwd"], "s1", "pre-compact")
    running = pending(cfg) / f"{name}.running"
    running.parent.mkdir(parents=True, exist_ok=True)
    running.write_text(json.dumps({"session_id": "s1", "repo_id": repo.identity}),
                       encoding="utf-8")
    assert handoff.enqueue(payload(), "pre-compact", repo, "s1") is None
    assert launched == []
    assert running.exists()


def test_enqueue_recovers_stale_running(cfg, store, launched):
    """S310 logic: a dead worker's .running is reverted to .json and relaunched."""
    repo = store.repo_for_session("s1", payload()["cwd"])
    name = handoff.handoff_name(payload()["cwd"], "s1", "pre-compact")
    running = pending(cfg) / f"{name}.running"
    running.parent.mkdir(parents=True, exist_ok=True)
    running.write_text(json.dumps({"session_id": "s1"}), encoding="utf-8")
    old = datetime.now().timestamp() - hook_runner.STALE_RUNNING_SECONDS - 5
    import os
    os.utime(running, (old, old))

    assert handoff.enqueue(payload(), "pre-compact", repo, "s1") == running.with_suffix(".json")
    assert not running.exists()
    assert launched == [running.with_suffix(".json")]


# ------------------------------------------------- single writer (S304)


def test_dispatcher_flush_never_writes_flushes_row(cfg, store, launched):
    """S304 logic: the dispatcher only enqueues; the worker is the sole writer."""
    dispatcher.run("session-start", payload(), cfg=cfg, store=store)
    dispatcher.run("user-prompt", payload(), cfg=cfg, store=store,
                   search_fn=lambda *a, **k: None)
    out = dispatcher.run("flush", payload(), cfg=cfg, store=store,
                         reason="pre-compact")
    assert out is None
    assert len(launched) == 1
    rows = store.conn.execute("SELECT * FROM flushes").fetchall()
    assert rows == []
    tagged = store.conn.execute(
        "SELECT COUNT(*) FROM events WHERE flush_id IS NOT NULL").fetchone()[0]
    assert tagged == 0


# ------------------------------------------------- stale reaper (S308/S309)


def _make_prepared(cfg, store, sid="s1", cwd=None):
    cwd = cwd or str(Path.cwd())
    dispatcher.run("user-prompt", payload(sid, cwd), cfg=cfg, store=store,
                   search_fn=lambda *a, **k: None)
    repo = store.repo_for_session(sid, cwd)
    packet_id, events = store.prepare_flush(repo, sid, "pre-compact")
    return packet_id, repo


def test_reconcile_reaps_stale_prepared_and_releases_events(cfg, store, launched, monkeypatch):
    """S308 logic: aged prepared row with no .running -> error, events released."""
    monkeypatch.setenv("MEM0_CODE_STALE_FLUSH_SECONDS", "60")
    packet_id, _ = _make_prepared(cfg, store)
    age_flush(Path(cfg.data_dir) / "evidence.sqlite3", packet_id, 61)

    assert handoff.reconcile(store) == 1
    row = store.flush_record(packet_id)
    assert row["status"] == "error"
    assert row["attempts"] == 1
    assert row["error"] == "orphaned-handoff"
    tagged = store.conn.execute(
        "SELECT COUNT(*) FROM events WHERE flush_id IS NOT NULL").fetchone()[0]
    assert tagged == 0
    # next flush proceeds: untagged events are visible again
    repo = store.repo_for_session("s1", str(Path.cwd()))
    assert store.has_unflushed_events(repo.identity, "s1")
    dispatcher.run("flush", payload(), cfg=cfg, store=store, reason="pre-compact")
    assert len(launched) == 1


def test_reconcile_boundary(cfg, store, monkeypatch):
    """S308 edge: threshold +/-1 s decides whether the row is reaped."""
    monkeypatch.setenv("MEM0_CODE_STALE_FLUSH_SECONDS", "60")
    packet_id, _ = _make_prepared(cfg, store)
    age_flush(Path(cfg.data_dir) / "evidence.sqlite3", packet_id, 59)
    assert handoff.reconcile(store) == 0
    assert store.flush_record(packet_id)["status"] == "prepared"
    age_flush(Path(cfg.data_dir) / "evidence.sqlite3", packet_id, 61)
    assert handoff.reconcile(store) == 1
    assert store.flush_record(packet_id)["status"] == "error"


def test_reconcile_skips_fresh_running(cfg, store, monkeypatch):
    """S309 logic: a fresh .running heartbeat for the session blocks the reap."""
    monkeypatch.setenv("MEM0_CODE_STALE_FLUSH_SECONDS", "60")
    packet_id, repo = _make_prepared(cfg, store)
    age_flush(Path(cfg.data_dir) / "evidence.sqlite3", packet_id, 3600)
    running = pending(cfg) / "live.running"
    running.parent.mkdir(parents=True, exist_ok=True)
    running.write_text(json.dumps({"session_id": "s1", "repo_id": repo.identity}),
                       encoding="utf-8")

    assert handoff.reconcile(store) == 0
    assert store.flush_record(packet_id)["status"] == "prepared"


# ------------------------------------------------- threshold fallback (S323)


@pytest.mark.parametrize("raw", ["-1", "0", "abc", "", "  ", "1.5"])
def test_stale_flush_seconds_falls_back_to_600(cfg, monkeypatch, raw):
    """S323 logic: invalid or non-positive MEM0_CODE_STALE_FLUSH_SECONDS -> 600."""
    monkeypatch.setenv("MEM0_CODE_STALE_FLUSH_SECONDS", raw)
    assert handoff._stale_flush_seconds() == 600


def test_stale_flush_seconds_valid(cfg, monkeypatch):
    monkeypatch.setenv("MEM0_CODE_STALE_FLUSH_SECONDS", "30")
    assert handoff._stale_flush_seconds() == 30


# ------------------------------------------------- gave-up release (S307)


def test_gave_up_releases_events_for_sixth_run(cfg, store):
    """S307 logic: five failed attempts -> gave-up + events released for re-extraction."""
    packet_id, _ = _make_prepared(cfg, store)
    for _ in range(memory_core.MAX_FLUSH_ATTEMPTS):
        store.update_flush(packet_id, status="error", error="add-failed: llm down")
    row = store.flush_record(packet_id)
    assert row["attempts"] == memory_core.MAX_FLUSH_ATTEMPTS
    assert row["status"] == "error"

    # sixth prepare: gives the packet up, releases its events, selects fresh
    repo = store.repo_for_session("s1", str(Path.cwd()))
    new_packet, events = store.prepare_flush(repo, "s1", "pre-compact")
    assert store.flush_record(packet_id)["status"] == "gave-up"
    assert events and new_packet == packet_id  # same range -> same deterministic id
    # the row is revived by the next update, events re-tagged
    tagged = store.conn.execute(
        "SELECT COUNT(*) FROM events WHERE flush_id = ?", (packet_id,)).fetchone()[0]
    assert tagged == len(events)
