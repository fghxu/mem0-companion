"""Capture pipeline + local-flush orchestration (DESIGN §5.3, §9). TC-SWP-01..04, TC-CAP-01..07.

Fully offline: the mem0 Memory object is replaced by a FakeMemory seam (monkeypatched
onto ``local_swap.memory``), so these tests exercise the *pipeline* (registry cursor,
archive, normalization, metadata, batching, store bookkeeping) without Qdrant or the LLM.
The live search/round-trip behavior is in ``test_swap_live.py``.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

# Vendored core imports flat -> both adapter/ and adapter/core on sys.path.
ROOT = Path(__file__).resolve().parents[2]
for p in (ROOT / "adapter", ROOT / "adapter" / "core"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import memory_core  # vendored (patched: local_swap applied at import)
import mem0_adapter.local_swap as swp
from mem0_adapter import capture
from mem0_adapter.config import load_config
from mem0_adapter.provenance import open_registry


# ----------------------------------------------------------------- fake memory seam


class FakeMemory:
    """Records add()/search() calls; no network. Tracks in-flight adds for TC-CAP-07."""

    def __init__(self, *, fail=False):
        self.add_calls: list[dict] = []
        self.fail = fail
        self._inflight = 0
        self._max_inflight = 0
        self._n = 0

    def add(self, messages, *, user_id=None, run_id=None, metadata=None,
            prompt=None, infer=True, **kw):
        assert "agent_id" not in kw, "single-lane: capture must never pass agent_id"
        self._inflight += 1
        self._max_inflight = max(self._max_inflight, self._inflight)
        try:
            if self.fail:
                raise memory_core.LLMError("simulated LLM down") if hasattr(memory_core, "LLMError") else RuntimeError("simulated LLM down")
            self.add_calls.append({
                "messages": messages, "user_id": user_id, "run_id": run_id,
                "metadata": metadata, "prompt": prompt,
            })
            results = []
            for m in messages:
                self._n += 1
                results.append({"id": f"mem-{self._n}", "event": "ADD",
                                "memory": m["content"]})
            return {"results": results}
        finally:
            self._inflight -= 1

    def search(self, query, *, filters=None, top_k=20, threshold=0.1, **kw):
        return {"results": []}


@pytest.fixture
def fake_memory(monkeypatch):
    fake = FakeMemory()
    monkeypatch.setattr(swp, "memory", lambda: fake)
    return fake


# ----------------------------------------------------------------- session fixtures


def _events(*pairs):
    """Build copilot-harness events from (role, text) turn pairs."""
    evs = [{
        "type": "session.start",
        "data": {"sessionId": None, "startTime": "2026-01-02T00:00:00Z",
                 "selectedModel": "gpt", "producer": "vscode-copilot-migration",
                 "context": {"cwd": "C:/proj"}},
    }]
    for role, text in pairs:
        evs.append({"type": f"{role}.message", "data": {"content": text}})
    return evs


def _write_session(tmp_path: Path, session_id: str, events: list[dict]) -> Path:
    sdir = tmp_path / "session-state" / session_id
    sdir.mkdir(parents=True, exist_ok=True)
    (sdir / "events.jsonl").write_text(
        "\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8"
    )
    return sdir


def _append_events(sdir: Path, events: list[dict]) -> None:
    with open(sdir / "events.jsonl", "a", encoding="utf-8") as f:
        for e in events:
            f.write(json.dumps(e) + "\n")


@pytest.fixture
def cfg(tmp_path):
    return load_config(data_dir=tmp_path / "cfg", env={"MEM0_USER_ID": "smoke-test"})


def _capture(cfg, session_id, sdir, *, reason="stop", repo=None, store=None):
    return capture.capture_session(
        session_id, reason=reason, cfg=cfg, repo=repo, store=store,
        hook_input={"session_id": session_id, "cwd": "C:/proj",
                    "transcript_path": str(sdir / "events.jsonl")},
    )


# ---------------------------------------------------------------- TC-CAP-01 round-trip


def test_cap_01_round_trip(cfg, fake_memory, tmp_path):
    sid = "sess-cap01"
    sdir = _write_session(tmp_path, sid, _events(("user", "We chose Postgres 16 for storage.")))
    res = _capture(cfg, sid, sdir)
    assert res["status"] == "semantic-succeeded"
    assert res["memory_count"] >= 1
    # archive written
    arc = Path(cfg.data_dir) / "archive" / cfg.machine_id / sid / "events.jsonl"
    assert arc.is_file() and arc.stat().st_size > 0
    # add() called in scratch scope with run_id = session id
    assert fake_memory.add_calls and fake_memory.add_calls[0]["run_id"] == sid
    assert fake_memory.add_calls[0]["user_id"] == cfg.user_id
    # registry row exists with cursor advanced
    reg = open_registry(cfg)
    row = reg.get_session(cfg.machine_id, sid)
    assert row and row["cursor"] > 0 and row["origin"] == "live"
    # memories linked
    assert reg.memories_for_session(cfg.machine_id, sid)


# ---------------------------------------------------------------- TC-CAP-02 metadata


def test_cap_02_metadata_on_every_record(cfg, fake_memory, tmp_path):
    sid = "sess-cap02"
    sdir = _write_session(tmp_path, sid, _events(("user", "Fact A."), ("assistant", "Fact B.")))
    _capture(cfg, sid, sdir)
    required = {"session_id", "origin", "machine", "parser_version", "project_id",
                "capture_version", "event_range", "source_agent", "host"}
    for call in fake_memory.add_calls:
        md = call["metadata"]
        missing = required - set(md)
        assert not missing, f"metadata missing {missing}"
        assert md["origin"] == "live"
        assert md["capture_version"]


# ---------------------------------------------------------------- TC-CAP-03 run_id


def test_cap_03_run_id_equals_session_id(cfg, fake_memory, tmp_path):
    sid = "sess-cap03-uuid"
    sdir = _write_session(tmp_path, sid, _events(("user", "A fact.")))
    _capture(cfg, sid, sdir)
    assert all(c["run_id"] == sid for c in fake_memory.add_calls)


# ---------------------------------------------------------------- TC-CAP-04 no agent_id


def test_cap_04_identity_keys_stripped(cfg, fake_memory, tmp_path):
    sid = "sess-cap04"
    sdir = _write_session(tmp_path, sid, _events(("user", "A fact.")))
    _capture(cfg, sid, sdir)
    for call in fake_memory.add_calls:
        assert "agent_id" not in call["metadata"]
        assert call["user_id"] == cfg.user_id


# ---------------------------------------------------------------- TC-CAP-05 incremental


def test_cap_05_incremental_and_replay(cfg, fake_memory, tmp_path):
    sid = "sess-cap05"
    sdir = _write_session(tmp_path, sid, _events(("user", "Turn one."), ("assistant", "Reply one.")))
    r1 = _capture(cfg, sid, sdir)
    assert r1["status"] == "semantic-succeeded"
    first_batch = [m["content"] for c in fake_memory.add_calls for m in c["messages"]]
    assert any("Turn one." in c for c in first_batch)

    # two more turns
    _append_events(sdir, _events(("user", "Turn two."), ("assistant", "Reply two.")))
    fake_memory.add_calls.clear()
    r2 = _capture(cfg, sid, sdir)
    assert r2["status"] == "semantic-succeeded"
    second_batch = [m["content"] for c in fake_memory.add_calls for m in c["messages"]]
    assert any("Turn two." in c for c in second_batch)
    assert not any("Turn one." in c for c in second_batch)  # only new turns

    # replay with no new bytes -> nothing-to-flush, zero add()
    fake_memory.add_calls.clear()
    r3 = _capture(cfg, sid, sdir)
    assert r3["status"] == "nothing-to-flush"
    assert fake_memory.add_calls == []


# ---------------------------------------------------------------- TC-CAP-06 compaction


def test_cap_06_compaction_checkpoint_copied(cfg, fake_memory, tmp_path):
    sid = "sess-cap06"
    cp_file = tmp_path / "checkpoint-1.json"
    cp_file.write_text(json.dumps({"summary": "compacted"}), encoding="utf-8")
    sdir = tmp_path / "session-state" / sid
    sdir.mkdir(parents=True)
    events = _events(("user", "Before compaction."))
    events.append({"type": "session.compaction_complete",
                   "data": {"checkpointPath": str(cp_file), "compactionNumber": 1}})
    events.append({"type": "user.message", "data": {"content": "After compaction."}})
    (sdir / "events.jsonl").write_text("\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")

    r = _capture(cfg, sid, sdir, reason="pre-compact")
    assert r["status"] == "semantic-succeeded"
    cp_dir = Path(cfg.data_dir) / "archive" / cfg.machine_id / sid / "checkpoints"
    assert cp_dir.is_dir() and any(cp_dir.iterdir())
    batch = [m["content"] for c in fake_memory.add_calls for m in c["messages"]]
    assert any("After compaction." in c for c in batch)


# ---------------------------------------------------------------- TC-CAP-07 concurrency


def test_cap_07_serial_llm_calls(cfg, tmp_path, monkeypatch):
    sid = "sess-cap07"
    # many turns -> multiple batches
    turns = [(f"user", f"Fact number {i}.") for i in range(10)]
    sdir = _write_session(tmp_path, sid, _events(*turns))
    fake = FakeMemory()
    monkeypatch.setattr(swp, "memory", lambda: fake)
    r = _capture(cfg, sid, sdir)
    assert r["status"] == "semantic-succeeded"
    assert fake._max_inflight <= 1  # worker is serial


# ---------------------------------------------------------------- TC-SWP-01 flush delegates


def _seed_store(tmp_path, sid, cwd="C:/proj"):
    store = memory_core.EvidenceStore(tmp_path / "evidence.sqlite3")
    repo = store.repo_for_session(sid, cwd)
    store.record_event(repo, sid, "session_start", {"source": "startup"})
    store.record_event(repo, sid, "user_prompt", {"prompt": "hello"})
    return store, repo


def test_swp_01_flush_delegates_to_capture(cfg, fake_memory, tmp_path):
    sid = "sess-swp01"
    sdir = _write_session(tmp_path, sid, _events(("user", "A durable fact.")))
    store, repo = _seed_store(tmp_path, sid)
    hook_input = {"session_id": sid, "cwd": "C:/proj",
                  "transcript_path": str(sdir / "events.jsonl")}
    res = swp.local_flush_session(store, hook_input, "session-end", cfg=cfg)
    assert res["status"] == "semantic-succeeded"
    assert res["memory_count"] >= 1
    assert fake_memory.add_calls and fake_memory.add_calls[0]["run_id"] == sid


def test_swp_02_nothing_to_flush(cfg, fake_memory, tmp_path):
    sid = "sess-swp02"
    sdir = _write_session(tmp_path, sid, _events(("user", "A fact.")))
    store, repo = _seed_store(tmp_path, sid)
    hook_input = {"session_id": sid, "cwd": "C:/proj",
                  "transcript_path": str(sdir / "events.jsonl")}
    r1 = swp.local_flush_session(store, hook_input, "session-end", cfg=cfg)
    assert r1["status"] == "semantic-succeeded"
    n_after_first = len(fake_memory.add_calls)
    # second flush with no new events -> nothing-to-flush, no new add()
    r2 = swp.local_flush_session(store, hook_input, "session-end", cfg=cfg)
    assert r2["status"] == "nothing-to-flush"
    assert len(fake_memory.add_calls) == n_after_first


def test_swp_03_store_bookkeeping_preserved(cfg, fake_memory, tmp_path):
    sid = "sess-swp03"
    sdir = _write_session(tmp_path, sid, _events(("user", "A fact.")))
    store, repo = _seed_store(tmp_path, sid)
    hook_input = {"session_id": sid, "cwd": "C:/proj",
                  "transcript_path": str(sdir / "events.jsonl")}
    swp.local_flush_session(store, hook_input, "session-end", cfg=cfg)
    # a flush row exists with a terminal status
    row = store.conn.execute(
        "SELECT * FROM flushes WHERE session_id=? ORDER BY created_at LIMIT 1", (sid,)
    ).fetchone()
    assert row is not None and row["status"] == "semantic-succeeded"
    # an operation row was written
    op = store.conn.execute(
        "SELECT * FROM operations WHERE session_id=? AND operation LIKE 'flush%' LIMIT 1", (sid,)
    ).fetchone()
    assert op is not None


def test_swp_04_retry_semantics(cfg, tmp_path, monkeypatch):
    sid = "sess-swp04"
    sdir = _write_session(tmp_path, sid, _events(("user", "A fact worth extracting.")))
    store, repo = _seed_store(tmp_path, sid)
    hook_input = {"session_id": sid, "cwd": "C:/proj",
                  "transcript_path": str(sdir / "events.jsonl")}

    # endpoint down -> error status, flush requeued (not terminal)
    failing = FakeMemory(fail=True)
    monkeypatch.setattr(swp, "memory", lambda: failing)
    r1 = swp.local_flush_session(store, hook_input, "session-end", cfg=cfg)
    assert r1["status"] == "error"
    frow = store.conn.execute(
        "SELECT status, attempts FROM flushes WHERE session_id=?", (sid,)
    ).fetchone()
    assert frow["status"] not in ("semantic-succeeded", "gave-up")  # requeued
    assert frow["attempts"] >= 1

    # endpoint up -> next flush succeeds (same events re-processed)
    working = FakeMemory()
    monkeypatch.setattr(swp, "memory", lambda: working)
    r2 = swp.local_flush_session(store, hook_input, "session-end", cfg=cfg)
    assert r2["status"] == "semantic-succeeded"
    assert r2["memory_count"] >= 1

    # a third flush with no new events -> nothing-to-flush (no double capture)
    r3 = swp.local_flush_session(store, hook_input, "session-end", cfg=cfg)
    assert r3["status"] == "nothing-to-flush"
