"""Dispatcher unit tests (DESIGN §6). TC-DIS-01, 02, 04, 07, 10, 12.

In-process: the vendored recording primitives run against a real (temp) EvidenceStore,
but the two heavy seams — recall search and detached-handoff launch — are injected so
these tests need neither Qdrant nor the LLM. The recall *formatting* (TC-DIS-03/08/09)
is exercised with canned search results in the integration file.
"""
from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
for p in (ROOT / "adapter", ROOT / "adapter" / "core"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import memory_core
import hook_runner
from mem0_adapter import dispatcher


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    monkeypatch.setenv("MEM0_CODE_DATA_DIR", str(tmp_path / "data"))
    from mem0_adapter.config import load_config

    c = load_config(data_dir=tmp_path / "data", env={"MEM0_USER_ID": "smoke-test"})
    monkeypatch.setenv("MEM0_CODE_DATA_DIR", str(c.data_dir))
    return c


@pytest.fixture
def store(cfg):
    s = memory_core.EvidenceStore(Path(cfg.data_dir) / "evidence.sqlite3")
    yield s
    s.close()


class SpySearch:
    def __init__(self, result=None, raise_exc=False):
        self.calls = []
        self.result = result or memory_core.MemorySearchResult(True, 0, 0, [])
        self.raise_exc = raise_exc

    def __call__(self, store, repo, session_id, query, *, cfg):
        self.calls.append(query)
        if self.raise_exc:
            raise RuntimeError("boom: recall exploded")
        return self.result


def _mem(text, sid, *, project="projX", date="2026-12-03T00:00:00Z"):
    return {"id": f"m-{sid}", "memory": text, "score": 0.9,
            "metadata": {"session_id": sid, "project_id": project, "session_start": date}}


# ---------------------------------------------------------------- TC-DIS-01


def test_dis_01_copilot_stop_writes_handoff(cfg, store, monkeypatch):
    launched = []
    monkeypatch.setattr(hook_runner, "_launch_handoff", lambda p: launched.append(p) or True)
    payload = {"hook_event_name": "agentStop", "session_id": "sess-01",
               "cwd": str(Path.cwd()), "last_assistant_message": "hi"}
    t0 = time.perf_counter()
    out = dispatcher.run("stop", payload, cfg=cfg, store=store)
    dt = time.perf_counter() - t0
    assert out is None
    assert dispatcher.sniff_dialect(payload) == "copilot"
    pending = list((Path(cfg.data_dir) / "pending").glob("*.json"))
    assert pending, "stop must enqueue a handoff"
    assert launched, "handoff launch invoked"
    assert dt < 0.5  # handler budget (interpreter startup excluded)


# ---------------------------------------------------------------- TC-DIS-02


def test_dis_02_local_dialect_same_action(cfg, store, monkeypatch):
    launched = []
    monkeypatch.setattr(hook_runner, "_launch_handoff", lambda p: launched.append(p) or True)
    payload = {"hook_event_name": "Stop", "stop_hook_active": True,
               "session_id": "sess-02", "cwd": str(Path.cwd()),
               "last_assistant_message": "done"}
    assert dispatcher.sniff_dialect(payload) == "local"
    out = dispatcher.run("stop", payload, cfg=cfg, store=store)
    assert out is None
    assert list((Path(cfg.data_dir) / "pending").glob("*.json"))


# ---------------------------------------------------------------- TC-DIS-04


def test_dis_04_short_prompt_no_search_no_fastembed(cfg, store, monkeypatch):
    spy = SpySearch()
    payload = {"hook_event_name": "userPromptSubmitted", "session_id": "sess-04",
               "cwd": str(Path.cwd()), "prompt": "fix?"}  # < min_query_chars
    out = dispatcher.run("user-prompt", payload, cfg=cfg, store=store, search_fn=spy)
    assert out is None
    assert spy.calls == []

    # The fast-path "no embedding import" contract is about the dispatcher's own
    # import/run chain, so it must be checked in a fresh interpreter (other tests in
    # the suite legitimately import fastembed). Run the short-prompt path in a
    # subprocess and assert fastembed was never pulled in.
    script = (
        "import sys, json;"
        f"sys.path.insert(0, {str(ROOT / 'adapter')!r});"
        f"sys.path.insert(0, {str(ROOT / 'adapter' / 'core')!r});"
        "import os;"
        f"os.environ['MEM0_CODE_DATA_DIR'] = {str(cfg.data_dir)!r};"
        "from mem0_adapter import dispatcher;"
        "from mem0_adapter.config import load_config;"
        "import memory_core;"
        f"cfg = load_config(data_dir={str(cfg.data_dir)!r}, env={{'MEM0_USER_ID': 'smoke-test'}});"
        "import pathlib;"
        "store = memory_core.EvidenceStore(pathlib.Path(cfg.data_dir) / 'evidence.sqlite3');"
        "out = dispatcher.run('user-prompt', "
        "{'hook_event_name': 'userPromptSubmitted', 'session_id': 's', 'cwd': '.', 'prompt': 'fix?'}, "
        "cfg=cfg, store=store, search_fn=lambda *a, **k: None);"
        "print('FASTEMBED' if 'fastembed' in sys.modules else 'CLEAN', out)"
    )
    res = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=30)
    assert "CLEAN" in res.stdout, f"fast path pulled fastembed: {res.stdout}{res.stderr}"
    assert "None" in res.stdout  # short prompt -> no output


def test_dis_04b_module_import_stays_light():
    """Importing the dispatcher module alone must not pull fastembed/mem0."""
    script = (
        "import sys;"
        f"sys.path.insert(0, {str(ROOT / 'adapter')!r});"
        f"sys.path.insert(0, {str(ROOT / 'adapter' / 'core')!r});"
        "import mem0_adapter.dispatcher as d;"
        "heavy = [m for m in ('fastembed', 'mem0') if m in sys.modules];"
        "print('HEAVY:' + ','.join(heavy) if heavy else 'LIGHT')"
    )
    res = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=30)
    assert "LIGHT" in res.stdout, f"dispatcher import pulled heavy modules: {res.stdout}{res.stderr}"


# ---------------------------------------------------------------- TC-DIS-07


def test_dis_07_later_prompt_no_trigger_no_search(cfg, store):
    # pre-seed a prior prompt so this one is NOT the first prompt
    repo, sid, _p, _first = memory_core.record_user_prompt(
        store, {"session_id": "sess-07", "cwd": str(Path.cwd()), "prompt": "earlier question here"}
    )
    spy = SpySearch()
    payload = {"hook_event_name": "userPromptSubmitted", "session_id": "sess-07",
               "cwd": str(Path.cwd()), "prompt": "please refactor this module"}
    out = dispatcher.run("user-prompt", payload, cfg=cfg, store=store, search_fn=spy)
    assert out is None
    assert spy.calls == []


# ---------------------------------------------------------------- TC-DIS-10


def test_dis_10_exception_contained(cfg, store):
    spy = SpySearch(raise_exc=True)
    payload = {"hook_event_name": "userPromptSubmitted", "session_id": "sess-10",
               "cwd": str(Path.cwd()), "prompt": "how did we configure the retry policy earlier?"}
    out = dispatcher.run("user-prompt", payload, cfg=cfg, store=store, search_fn=spy)
    assert out is None  # never raises
    err_log = Path(cfg.data_dir) / "plugin-errors.log"
    assert err_log.is_file() and "recall exploded" in err_log.read_text(encoding="utf-8")


# ---------------------------------------------------------------- TC-DIS-12


def test_dis_12_payload_logged_redacted(cfg, store):
    payload = {"hook_event_name": "userPromptSubmitted", "session_id": "sess-12",
               "cwd": str(Path.cwd()), "prompt": "hello there",
               "api_key": "sk-supersecretvalue123"}
    dispatcher.run("user-prompt", payload, cfg=cfg, store=store, search_fn=SpySearch())
    log = Path(cfg.data_dir) / "logs" / "hooks.jsonl"
    assert log.is_file()
    line = log.read_text(encoding="utf-8")
    assert "[REDACTED]" in line
    assert "sk-supersecretvalue123" not in line
