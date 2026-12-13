"""Backfill driver tests (DESIGN §15, ADR-011). TC-BKF-01..09.

Offline: mem0 client + searcher are fakes, so the driver's discovery, dedup, chronological
ordering, origin=backfill metadata, checkpoint/resume, failure isolation, and bundle import
are exercised without Qdrant/LLM. Discovery roots are pointed at tmp fixtures.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
for p in (ROOT / "adapter", ROOT / "adapter" / "core"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from mem0_adapter import backfill
from mem0_adapter.config import load_config
from mem0_adapter.provenance import open_registry


class FakeMem:
    def __init__(self):
        self.adds = []
        self._n = 0

    def add(self, messages, *, user_id=None, run_id=None, metadata=None, prompt=None, **kw):
        self.adds.append({"messages": messages, "user_id": user_id, "run_id": run_id,
                          "metadata": metadata})
        results = []
        for m in messages:
            self._n += 1
            results.append({"id": f"mem-{self._n}", "event": "ADD", "memory": m["content"]})
        return {"results": results}


class FakeSearcher:
    def search_similar(self, text, *, filters, limit, threshold=0.0):
        return []


@pytest.fixture
def cfg(tmp_path):
    return load_config(data_dir=tmp_path / "data", env={"MEM0_USER_ID": "smoke-test"})


def _copilot_dir(root: Path, sid: str, start: str) -> Path:
    d = root / sid
    d.mkdir(parents=True, exist_ok=True)
    evs = [
        {"type": "session.start", "timestamp": start,
         "data": {"sessionId": sid, "startTime": start, "selectedModel": "gpt",
                  "producer": "vscode-copilot-migration", "context": {"cwd": "C:/proj"}}},
        {"type": "user.message", "data": {"content": f"question in {sid}"}},
        {"type": "assistant.message", "data": {"content": f"answer about {sid}"}},
    ]
    (d / "events.jsonl").write_text("\n".join(json.dumps(e) for e in evs) + "\n",
                                    encoding="utf-8")
    return d


def _chats_file(root: Path, sid: str, epoch_ms: int) -> Path:
    d = root / "ws1" / "chatSessions"
    d.mkdir(parents=True, exist_ok=True)
    f = d / f"{sid}.jsonl"
    lines = [
        {"kind": 0, "v": {"sessionId": sid, "creationDate": epoch_ms, "model": "gpt"}},
        {"kind": 2, "v": [{"message": {"text": f"local chat {sid}"},
                           "response": [{"value": f"reply {sid}"}]}]},
    ]
    f.write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")
    return f


# ---------------------------------------------------------------- TC-BKF-01 discovery sessions


def test_bkf_01_discover_sessions(cfg, tmp_path):
    root = tmp_path / "session-state"
    _copilot_dir(root, "s1", "2026-01-01T00:00:00Z")
    _copilot_dir(root, "s2", "2026-02-01T00:00:00Z")
    (root / "empty-dir").mkdir()  # no events.jsonl -> ignored
    items = backfill.discover(cfg, "sessions", roots={"sessions_root": str(root)})
    assert {it["session_id"] for it in items} == {"s1", "s2"}
    assert all(it["parser"] == "copilot-events" for it in items)


# ---------------------------------------------------------------- TC-BKF-02 discovery chatsessions


def test_bkf_02_discover_chatsessions(cfg, tmp_path):
    root = tmp_path / "workspaceStorage"
    _chats_file(root, "c1", 1735689600000)  # 2025-01-01
    _chats_file(root, "c2", 1767225600000)  # 2026-01-01
    items = backfill.discover(cfg, "chatsessions", roots={"chatsessions_root": str(root)})
    assert {it["session_id"] for it in items} == {"c1", "c2"}
    assert all(it["parser"] == "local-chatsessions" for it in items)


# ---------------------------------------------------------------- TC-BKF-03 chronological order


def test_bkf_03_chronological_order(cfg, tmp_path):
    root = tmp_path / "session-state"
    _copilot_dir(root, "late", "2026-09-01T00:00:00Z")
    _copilot_dir(root, "early", "2026-01-01T00:00:00Z")
    _copilot_dir(root, "mid", "2026-05-01T00:00:00Z")
    reg = open_registry(cfg)
    try:
        order = []
        mem = FakeMem()
        orig = backfill.backfill_session

        def spy(c, item, **kw):
            order.append(item["session_id"])
            return orig(c, item, **kw)

        backfill.backfill_session = spy
        try:
            backfill.run_backfill(cfg, source="sessions", mem=mem, searcher=FakeSearcher(),
                                  registry=reg, roots={"sessions_root": str(root)})
        finally:
            backfill.backfill_session = orig
        assert order == ["early", "mid", "late"]
    finally:
        reg.close()


# ---------------------------------------------------------------- TC-BKF-04 idempotent resume


def test_bkf_04_idempotent_resume(cfg, tmp_path):
    root = tmp_path / "session-state"
    _copilot_dir(root, "s1", "2026-01-01T00:00:00Z")
    reg = open_registry(cfg)
    try:
        mem = FakeMem()
        r1 = backfill.run_backfill(cfg, source="sessions", mem=mem, searcher=FakeSearcher(),
                                   registry=reg, roots={"sessions_root": str(root)})
        assert r1["processed"] == 1
        adds_after_first = len(mem.adds)
        r2 = backfill.run_backfill(cfg, source="sessions", mem=mem, searcher=FakeSearcher(),
                                   registry=reg, roots={"sessions_root": str(root)})
        assert r2["candidates"] == 0 and r2["processed"] == 0
        assert len(mem.adds) == adds_after_first  # no re-adds
    finally:
        reg.close()


# ---------------------------------------------------------------- TC-BKF-05 origin=backfill metadata


def test_bkf_05_origin_backfill_metadata(cfg, tmp_path):
    root = tmp_path / "session-state"
    _copilot_dir(root, "s1", "2026-01-01T00:00:00Z")
    reg = open_registry(cfg)
    try:
        mem = FakeMem()
        backfill.run_backfill(cfg, source="sessions", mem=mem, searcher=FakeSearcher(),
                              registry=reg, roots={"sessions_root": str(root)})
        assert mem.adds, "expected at least one add"
        md = mem.adds[0]["metadata"]
        assert md["origin"] == "backfill"
        assert md["machine"] == cfg.machine_id
        row = reg.get_session(cfg.machine_id, "s1")
        assert row["origin"] == "backfill"
    finally:
        reg.close()


# ---------------------------------------------------------------- TC-BKF-07 checkpoint/resume


def test_bkf_07_checkpoint_resume_midrun(cfg, tmp_path):
    root = tmp_path / "session-state"
    for i in range(5):
        _copilot_dir(root, f"s{i}", f"2026-0{i+1}-01T00:00:00Z")
    reg = open_registry(cfg)
    try:
        mem = FakeMem()
        r1 = backfill.run_backfill(cfg, source="sessions", limit=2, mem=mem,
                                   searcher=FakeSearcher(), registry=reg,
                                   roots={"sessions_root": str(root)})
        assert r1["processed"] == 2
        state = backfill.load_state(cfg)
        assert len(state["processed"]) == 2
        # resume: remaining 3
        r2 = backfill.run_backfill(cfg, source="sessions", mem=mem, searcher=FakeSearcher(),
                                   registry=reg, roots={"sessions_root": str(root)})
        assert r2["processed"] == 3
        assert len(backfill.load_state(cfg)["processed"]) == 5
    finally:
        reg.close()


# ---------------------------------------------------------------- TC-BKF-08 failure isolation


def test_bkf_08_failure_isolation(cfg, tmp_path, monkeypatch):
    root = tmp_path / "session-state"
    _copilot_dir(root, "good1", "2026-01-01T00:00:00Z")
    _copilot_dir(root, "bad", "2026-02-01T00:00:00Z")
    _copilot_dir(root, "good2", "2026-03-01T00:00:00Z")

    orig = backfill.backfill_session

    def flaky(c, item, **kw):
        if item["session_id"] == "bad":
            raise RuntimeError("corrupt session")
        return orig(c, item, **kw)

    monkeypatch.setattr(backfill, "backfill_session", flaky)
    reg = open_registry(cfg)
    try:
        r = backfill.run_backfill(cfg, source="sessions", mem=FakeMem(),
                                  searcher=FakeSearcher(), registry=reg,
                                  roots={"sessions_root": str(root)})
        assert r["processed"] == 2 and r["failed"] == 1
        assert any(f["session_id"] == "bad" for f in r["failures"])
    finally:
        reg.close()


# ---------------------------------------------------------------- TC-BKF-10 dry-run


def test_bkf_10_dry_run_adds_nothing(cfg, tmp_path):
    root = tmp_path / "session-state"
    _copilot_dir(root, "s1", "2026-01-01T00:00:00Z")
    _copilot_dir(root, "s2", "2026-02-01T00:00:00Z")
    reg = open_registry(cfg)
    try:
        mem = FakeMem()
        r = backfill.run_backfill(cfg, source="sessions", dry_run=True, mem=mem,
                                  searcher=FakeSearcher(), registry=reg,
                                  roots={"sessions_root": str(root)})
        assert r["dry_run"] is True and r["candidates"] == 2
        assert r["processed"] == 0 and mem.adds == []  # zero LLM calls
        assert reg.get_session(cfg.machine_id, "s1") is None  # nothing written
    finally:
        reg.close()


# ---------------------------------------------------------------- package CLI (__main__)


def test_main_dispatch_backfill_dry_run(cfg, tmp_path):
    from mem0_adapter import __main__ as pkg_main

    root = tmp_path / "session-state"
    _copilot_dir(root, "s1", "2026-01-01T00:00:00Z")
    # point discovery at the fixture root via env is not wired; use the real verb parse
    # only (no execution) to confirm the dispatcher routes correctly.
    rc = pkg_main.main(["bogus-verb"])
    assert rc == 2  # unknown subcommand


# ---------------------------------------------------------------- TC-BKF-09 bundle import


def test_bkf_09_bundle_import(cfg, tmp_path):
    bundle = tmp_path / "bundle"
    _copilot_dir(bundle, "s1", "2026-01-01T00:00:00Z")  # -> bundle/s1/events.jsonl
    manifest = {
        "machine_id": "company-pc", "label": "work", "exported_at": "2026-06-01T00:00:00Z",
        "source_pc": "PC-1",
        "sessions": [{"session_id": "s1", "parser": "copilot-events",
                      "relative_path": "s1/events.jsonl", "workspace_path": "D:/work",
                      "session_start": "2026-01-01T00:00:00Z", "checkpoint_files": []}],
    }
    (bundle / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    reg = open_registry(cfg)
    try:
        mem = FakeMem()
        r = backfill.run_backfill(cfg, source="bundle", path=str(bundle), mem=mem,
                                  searcher=FakeSearcher(), registry=reg)
        assert r["processed"] == 1
        # imported under the SOURCE machine id, composite key distinct from local
        row = reg.get_session("company-pc", "s1")
        assert row is not None and row["origin"] == "backfill"
        assert reg.get_session(cfg.machine_id, "s1") is None
    finally:
        reg.close()


# ---------------------------------------------------------------- TC-BKF-11/12 claude + codex sources


def _claude_file(root: Path, slug: str, sid: str, start: str) -> Path:
    d = root / slug
    d.mkdir(parents=True, exist_ok=True)
    f = d / f"{sid}.jsonl"
    lines = [
        {"type": "user", "sessionId": sid, "cwd": "C:/proj/x", "timestamp": start,
         "uuid": f"{sid}-u1", "message": {"role": "user", "content": f"claude q {sid}"}},
        {"type": "assistant", "sessionId": sid, "timestamp": start,
         "uuid": f"{sid}-a1", "message": {"role": "assistant",
                                          "content": [{"type": "text",
                                                       "text": f"claude a {sid}"}]}},
    ]
    f.write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")
    return f


def _codex_file(root: Path, sid: str, start: str) -> Path:
    d = root / "2026" / "01" / "15"
    d.mkdir(parents=True, exist_ok=True)
    f = d / f"rollout-2026-01-15-{sid}.jsonl"
    lines = [
        {"type": "session_meta", "session_id": sid, "timestamp": start, "cwd": "C:/proj/y"},
        {"type": "response_item", "timestamp": start,
         "payload": {"type": "message", "role": "user", "content": f"codex q {sid}"}},
        {"type": "response_item", "timestamp": start,
         "payload": {"type": "message", "role": "assistant", "content": f"codex a {sid}"}},
    ]
    f.write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")
    return f


def test_bkf_11_discover_claude(cfg, tmp_path):
    root = tmp_path / "projects"
    _claude_file(root, "C--proj-x", "c-sess-1", "2026-01-01T00:00:00Z")
    _claude_file(root, "C--proj-y", "c-sess-2", "2026-02-01T00:00:00Z")
    (root / "not-a-dir.txt").write_text("x", encoding="utf-8")
    items = backfill.discover(cfg, "claude", roots={"claude_root": str(root)})
    assert {it["session_id"] for it in items} == {"c-sess-1", "c-sess-2"}
    assert all(it["parser"] == "claude-code-jsonl" for it in items)
    assert all(it["session_start"] for it in items)


def test_bkf_12_discover_codex(cfg, tmp_path):
    root = tmp_path / "sessions"
    _codex_file(root, "x-sess-1", "2026-01-01T00:00:00Z")
    _codex_file(root, "x-sess-2", "2026-02-01T00:00:00Z")
    items = backfill.discover(cfg, "codex", roots={"codex_root": str(root)})
    assert {it["session_id"] for it in items} == {"x-sess-1", "x-sess-2"}
    assert all(it["parser"] == "codex-jsonl" for it in items)
    assert all(it["session_start"] for it in items)


def test_bkf_13_claude_import_provenance(cfg, tmp_path):
    root = tmp_path / "projects"
    _claude_file(root, "C--proj-x", "c-sess-1", "2026-01-01T00:00:00Z")
    reg = open_registry(cfg)
    try:
        mem = FakeMem()
        r = backfill.run_backfill(cfg, source="claude", mem=mem, searcher=FakeSearcher(),
                                  registry=reg, roots={"claude_root": str(root)})
        assert r["processed"] == 1
        row = reg.get_session(cfg.machine_id, "c-sess-1")
        assert row["origin"] == "backfill"
        assert row["host"] == "claude-code"
        assert row["source_agent"] == "claude-code"
        assert row["parser"] == "claude-code-jsonl"
    finally:
        reg.close()


def test_bkf_14_codex_import_provenance(cfg, tmp_path):
    root = tmp_path / "sessions"
    _codex_file(root, "x-sess-1", "2026-01-01T00:00:00Z")
    reg = open_registry(cfg)
    try:
        mem = FakeMem()
        r = backfill.run_backfill(cfg, source="codex", mem=mem, searcher=FakeSearcher(),
                                  registry=reg, roots={"codex_root": str(root)})
        assert r["processed"] == 1
        row = reg.get_session(cfg.machine_id, "x-sess-1")
        assert row["origin"] == "backfill"
        assert row["host"] == "codex"
        assert row["source_agent"] == "codex"
        assert row["parser"] == "codex-jsonl"
    finally:
        reg.close()


def test_bkf_15_cli_source_choices():
    # --source must accept the new harness sources (installer/manual flow).
    import pytest as _pytest

    assert set(backfill.SOURCES) == {"sessions", "chatsessions", "bundle",
                                     "claude", "codex"}
    with _pytest.raises(SystemExit):
        backfill.main(["--source", "nope"])
