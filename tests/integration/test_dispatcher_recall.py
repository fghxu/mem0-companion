"""Dispatcher recall-path integration (DESIGN §6.2, §12.3). TC-DIS-03, 05, 06, 08, 09, 11.

The search seam is injected (canned results) so these run without Qdrant/LLM while
still exercising the real first-prompt/trigger routing and the §6.2 output contract.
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

import memory_core
from mem0_adapter import dispatcher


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


class FixedSearch:
    def __init__(self, memories):
        self.memories = memories
        self.calls = []

    def __call__(self, store, repo, session_id, query, *, cfg):
        self.calls.append(query)
        return memory_core.MemorySearchResult(True, len(self.memories), 0, self.memories)


def _mem(text, sid, *, project="pretoolhook"):
    return {"id": sid, "memory": text, "score": 0.9,
            "metadata": {"session_id": sid, "project_id": project,
                         "session_start": "2026-12-03T00:00:00Z"}}


# ---------------------------------------------------------------- TC-DIS-03


def test_dis_03_first_prompt_emits_context(cfg, store):
    sid = "2ad09bbf-1234-5678-9abc-def012345678"
    spy = FixedSearch([_mem("We use pnpm workspaces for this repo.", sid)])
    payload = {"hook_event_name": "userPromptSubmitted", "session_id": "sess-03",
               "cwd": str(Path.cwd()),
               "prompt": "how should I set up the build tooling in this repository?"}
    out = dispatcher.run("user-prompt", payload, cfg=cfg, store=store, search_fn=spy)
    assert spy.calls, "first prompt >= min chars must search"
    assert out and "additionalContext" in out
    ctx = out["additionalContext"]
    assert "pnpm workspaces" in ctx
    assert sid[:8] in ctx                       # short session id on the line
    # DESIGN §6.1: no verified reopen evidence (no registry row) -> never fabricate
    # a resume command; the footer states the record cannot be reopened.
    assert "copilot --resume" not in ctx
    assert "cannot be reopened" in ctx.lower()


# ---------------------------------------------------------------- TC-DIS-05


def test_dis_05_later_prompt_no_search(cfg, store):
    memory_core.record_user_prompt(
        store, {"session_id": "sess-05", "cwd": str(Path.cwd()),
                "prompt": "the very first prompt in this session"}
    )
    ops_before = store.conn.execute(
        "SELECT COUNT(*) FROM operations WHERE operation LIKE '%search%'"
    ).fetchone()[0]
    spy = FixedSearch([])
    payload = {"hook_event_name": "userPromptSubmitted", "session_id": "sess-05",
               "cwd": str(Path.cwd()), "prompt": "now add a quick unit test please"}
    out = dispatcher.run("user-prompt", payload, cfg=cfg, store=store, search_fn=spy)
    assert out is None
    assert spy.calls == []
    ops_after = store.conn.execute(
        "SELECT COUNT(*) FROM operations WHERE operation LIKE '%search%'"
    ).fetchone()[0]
    assert ops_after == ops_before


# ---------------------------------------------------------------- TC-DIS-06


def test_dis_06_trigger_phrase_fires_search(cfg, store):
    memory_core.record_user_prompt(
        store, {"session_id": "sess-06", "cwd": str(Path.cwd()),
                "prompt": "the very first prompt in this session"}
    )
    spy = FixedSearch([_mem("The retry policy is exponential backoff capped at 5.", "aaaa1111-2222")])
    payload = {"hook_event_name": "userPromptSubmitted", "session_id": "sess-06",
               "cwd": str(Path.cwd()),
               "prompt": "recall what we decided about the retry policy"}
    out = dispatcher.run("user-prompt", payload, cfg=cfg, store=store, search_fn=spy)
    assert spy.calls == [payload["prompt"]]  # full prompt used as query
    assert out and "exponential backoff" in out["additionalContext"]


# ---------------------------------------------------------------- TC-DIS-08


def test_dis_08_context_budget(cfg, store):
    many = [
        _mem(f"Fact number {i} about the codebase and its many moving parts "
             f"which is fairly long so it consumes budget quickly when repeated.",
             f"sess-{i:04d}-uuid")
        for i in range(20)
    ]
    spy = FixedSearch(many)
    payload = {"hook_event_name": "userPromptSubmitted", "session_id": "sess-08",
               "cwd": str(Path.cwd()),
               "prompt": "what do we know about the codebase from earlier sessions?"}
    out = dispatcher.run("user-prompt", payload, cfg=cfg, store=store, search_fn=spy)
    assert out
    ctx = out["additionalContext"]
    assert len(ctx) <= cfg.max_context_chars
    assert "Fact number 0" in ctx  # highest-ranked kept


# ---------------------------------------------------------------- TC-DIS-09


def test_dis_09_empty_results_silent(cfg, store):
    spy = FixedSearch([])
    payload = {"hook_event_name": "userPromptSubmitted", "session_id": "sess-09",
               "cwd": str(Path.cwd()),
               "prompt": "what did we decide about the deployment strategy earlier?"}
    out = dispatcher.run("user-prompt", payload, cfg=cfg, store=store, search_fn=spy)
    assert out is None


# ---------------------------------------------------------------- TC-DIS-11


def test_dis_11_session_start_records_only(cfg, store):
    spy = FixedSearch([_mem("should not be used", "x")])
    payload = {"hook_event_name": "sessionStart", "session_id": "sess-11",
               "cwd": str(Path.cwd()), "model": "gpt"}
    out = dispatcher.run("session-start", payload, cfg=cfg, store=store, search_fn=spy)
    assert out is None
    assert spy.calls == []
    assert store.has_event(store.repo_for_session("sess-11", str(Path.cwd())).identity,
                           "sess-11", "session_start")
