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


# ---------------------------------------------------------------- TC-DIS-15 (Phase 5)


def test_dis_15_codex_notify_enqueues_message_only_handoff(cfg, store, monkeypatch):
    """Codex `notify` (DESIGN §8.2): enqueue a message-only handoff, never capture inline."""
    launched = []
    monkeypatch.setattr(hook_runner, "_launch_handoff", lambda p: launched.append(p) or True)
    payload = {"session_id": "cx-notify-1", "cwd": str(Path.cwd()),
               "user_prompt": "We decided to use exponential backoff.",
               "last_assistant_message": "I will cap it at five seconds."}
    out = dispatcher.run("notify", payload, cfg=cfg, store=store)
    assert out is None
    pending = list((Path(cfg.data_dir) / "pending").glob("*.json"))
    assert pending, "notify must enqueue a handoff"
    job = json.loads(pending[0].read_text(encoding="utf-8"))
    ctx = job.get("capture_context") or {}
    assert ctx.get("parser") == "codex-jsonl"
    assert ctx.get("provenance_quality") == "message-only"
    assert job["hook_input"]["user_prompt"].startswith("We decided")


def test_dis_16_notify_without_messages_is_silent(cfg, store):
    payload = {"session_id": "cx-notify-2", "cwd": str(Path.cwd())}
    out = dispatcher.run("notify", payload, cfg=cfg, store=store)
    assert out is None
    assert not list((Path(cfg.data_dir) / "pending").glob("*.json"))


def test_dis_17_plugin_data_dir_arg_sets_env(tmp_path, monkeypatch):
    """Per-harness installs route the data dir via --plugin-data-dir (DESIGN §10.2)."""
    monkeypatch.delenv("MEM0_CODE_DATA_DIR", raising=False)
    args = dispatcher._parse_args(["stop", "--harness", "codex",
                                   "--plugin-data-dir", str(tmp_path)])
    assert args.plugin_data_dir == str(tmp_path)
    # An unknown flag must still degrade to action=unknown, never SystemExit.
    assert dispatcher._parse_args(["--bogus-flag"]).action == "unknown"


# ---------------------------------------------------------------- F1 canonicalization
# FIX-DESIGN 2026-12-11 F1: camelCase Copilot payloads must record under the real
# session id (never `unknown-session`), while the raw camelCase shape stays in the log.

SID = "11111111-2222-3333-4444-555555555555"


def _camel(**extra):
    p = {"sessionId": SID, "timestamp": 1797030272575, "cwd": str(Path.cwd())}
    p.update(extra)
    return p


def _event_session_ids(store):
    return [r[0] for r in store.conn.execute("SELECT DISTINCT session_id FROM events")]


def test_f1_camel_session_start_records_real_id(cfg, store):
    """S101 logic: camelCase session-start → evidence under <sid>, no unknown-session."""
    dispatcher.run("session-start", _camel(source="new", initialPrompt="hello"),
                   cfg=cfg, store=store)
    assert _event_session_ids(store) == [SID]


def test_f1_camel_user_prompt_records_real_id(cfg, store):
    """S102 logic."""
    out = dispatcher.run("user-prompt", _camel(prompt="fix the flush worker"),
                         cfg=cfg, store=store, search_fn=SpySearch())
    assert out is None
    assert _event_session_ids(store) == [SID]


def test_f1_camel_stop_records_real_id(cfg, store, monkeypatch):
    """S103 logic: stop_hook_active:false (VS Code) must not break the id."""
    monkeypatch.setattr(hook_runner, "_launch_handoff", lambda p: True)
    dispatcher.run("stop", _camel(stop_hook_active=False, stopReason="end_turn",
                                  last_assistant_message="done"),
                   cfg=cfg, store=store)
    assert _event_session_ids(store) == [SID]


def test_f1_camel_flush_handoff_contains_session_id(cfg, store, monkeypatch):
    """S104 logic: the pending handoff JSON carries session_id (and keeps sessionId)."""
    launched: list[Path] = []
    monkeypatch.setattr(hook_runner, "_launch_handoff",
                        lambda p: launched.append(p) or True)
    dispatcher.run("session-start", _camel(source="new"), cfg=cfg, store=store)
    dispatcher.run("flush", _camel(trigger="auto"), cfg=cfg, store=store,
                   reason="pre-compact")
    # F3 makes the dispatcher a pure enqueuer (no prepare_flush); F1 only requires
    # the handoff payload to carry the canonical id. Accept either lifecycle.
    files = launched or list((Path(cfg.data_dir) / "pending").glob("*.json"))
    assert files, "flush must enqueue a handoff"
    data = json.loads(Path(files[0]).read_text(encoding="utf-8"))
    hook_input = data.get("hook_input", data)
    assert hook_input.get("session_id") == SID
    assert hook_input.get("sessionId") == SID


def test_f1_legacy_snake_payloads_still_work(cfg, store, monkeypatch):
    """S105 logic: the legacy dialect is untouched."""
    monkeypatch.setattr(hook_runner, "_launch_handoff", lambda p: True)
    legacy = {"timestamp": "2026-12-11T05:14:19.229Z", "hook_event_name": "Stop",
              "session_id": "e489282e-1111-2222-3333-444444444444",
              "transcript_path": "x", "stop_hook_active": False,
              "last_assistant_message": "finished",
              "cwd": str(Path.cwd())}
    assert dispatcher.sniff_dialect(canonicalize_payload(legacy)) == "local"
    dispatcher.run("stop", legacy, cfg=cfg, store=store)
    assert _event_session_ids(store) == ["e489282e-1111-2222-3333-444444444444"]


def canonicalize_payload(p):
    from mem0_adapter.payload import canonicalize as c
    return c(p)


def test_f1_both_spellings_snake_wins(cfg, store):
    """S106 logic: both present and non-empty → snake value used everywhere."""
    dispatcher.run("session-start",
                   {"sessionId": "camel-id", "session_id": "snake-id",
                    "cwd": str(Path.cwd())},
                   cfg=cfg, store=store)
    assert _event_session_ids(store) == ["snake-id"]


@pytest.mark.parametrize("empty", ["", None])
def test_f1_empty_snake_filled_from_camel(cfg, store, empty):
    """S107 logic: an empty/None snake value must not hide the camel id."""
    dispatcher.run("session-start",
                   {"sessionId": SID, "session_id": empty, "cwd": str(Path.cwd())},
                   cfg=cfg, store=store)
    assert _event_session_ids(store) == [SID]


def test_f1_dialect_sniff_copilot_stop_with_stop_hook_active():
    """S114 logic: VS Code stop payloads stay `copilot`."""
    payload = canonicalize_payload(_camel(stop_hook_active=False, stopReason="end_turn",
                                          transcript_path="t"))
    assert dispatcher.sniff_dialect(payload) == "copilot"


def test_f1_dialect_sniff_tool_use_id_without_session_is_local():
    """S116 logic: raw tool_use_id (no sessionId) is the local harness."""
    assert dispatcher.sniff_dialect({"tool_use_id": "tu-1"}) == "local"
    # camel wins: canonicalized Copilot postToolUse carries both → copilot
    assert dispatcher.sniff_dialect(
        canonicalize_payload({"toolUseId": "tu-1", "sessionId": SID})) == "copilot"


def test_f1_raw_log_keeps_camel_keys(cfg, store):
    """S117 logic: hooks.jsonl still records the delivered camelCase shape."""
    dispatcher.run("session-start", _camel(source="new"), cfg=cfg, store=store)
    line = (Path(cfg.data_dir) / "logs" / "hooks.jsonl").read_text(encoding="utf-8").strip()
    record = json.loads(line)
    inner = json.loads(record["payload"])
    assert inner.get("sessionId") == SID  # original camelCase key survived
    assert inner.get("session_id") == SID  # canonical alias too


def test_f1_non_dict_payload_exits_clean(cfg, store):
    """S113 logic: a non-dict payload records no evidence, logs the failure, no crash."""
    assert dispatcher.run("session-start", [], cfg=cfg, store=store) is None
    assert dispatcher.run("session-start", "str", cfg=cfg, store=store) is None
    assert _event_session_ids(store) == []
    err = Path(cfg.data_dir) / "plugin-errors.log"
    assert err.is_file() and "non-dict" in err.read_text(encoding="utf-8")


# ----------------------------------------------------------------- F4 actions


def test_f4_every_rendered_action_is_routable():
    """S401 invariant: every action install renders exists in dispatcher.ACTIONS."""
    from mem0_adapter import install

    for coverage, events in install.COVERAGE_EVENTS.items():
        for _key, action, _timeout in events:
            assert action.split(" ", 1)[0] in dispatcher.ACTIONS, (
                f"{coverage}: {action!r} not routable")


def test_f4_post_tool_use_records_event(cfg, store):
    dispatcher.run("post-tool-use",
                   _camel(toolName="Read", toolInput={"file_path": "a.py"}),
                   cfg=cfg, store=store)
    kinds = [r[0] for r in store.conn.execute(
        "SELECT kind FROM events WHERE session_id = ?", (SID,))]
    assert kinds == ["tool_result"]


def test_f4_post_tool_use_error_is_failure(cfg, store):
    dispatcher.run("post-tool-use",
                   _camel(toolName="Bash", toolInput={"command": "make"},
                          error="exit 2"),
                   cfg=cfg, store=store)
    kind, payload = store.conn.execute(
        "SELECT kind, payload_json FROM events WHERE session_id = ?", (SID,)).fetchone()
    assert kind == "tool_failure"
    assert json.loads(payload)["failed"] is True


def test_f4_subagent_start_and_stop(cfg, store):
    dispatcher.run("subagent-start", _camel(agentId="a1", agentType="explore"),
                   cfg=cfg, store=store)
    dispatcher.run("subagent-stop",
                   _camel(agentId="a1", agentType="explore",
                          lastAssistantMessage="done", agentTranscriptPath="t.jsonl"),
                   cfg=cfg, store=store)
    kinds = [r[0] for r in store.conn.execute(
        "SELECT kind FROM events WHERE session_id = ? ORDER BY id", (SID,))]
    assert kinds == ["subagent_start", "subagent_stop"]


def test_f4_session_end_routes_like_flush_with_stop(cfg, store, monkeypatch):
    """S403 logic: session-end records the stop then enqueues a session-end handoff."""
    launched = []
    monkeypatch.setattr(hook_runner, "_launch_handoff", lambda p: launched.append(p) or True)
    out = dispatcher.run("session-end",
                         _camel(lastAssistantMessage="wrap up"),
                         cfg=cfg, store=store, reason="manual")
    assert out is None
    kinds = [r[0] for r in store.conn.execute(
        "SELECT kind FROM events WHERE session_id = ?", (SID,))]
    assert "assistant_stop" in kinds
    handoffs = list((Path(cfg.data_dir) / "pending").glob("*.json"))
    assert len(handoffs) == 1
    assert json.loads(handoffs[0].read_text(encoding="utf-8"))["reason"] == "session-end"


def test_f4_session_end_without_work_queues_nothing(cfg, store, monkeypatch):
    launched = []
    monkeypatch.setattr(hook_runner, "_launch_handoff", lambda p: launched.append(p) or True)
    assert dispatcher.run("session-end", _camel(), cfg=cfg, store=store) is None
    assert launched == []


# ---------------------------------------------------------------- F5 autoschedule


def _f5_env(monkeypatch):
    """Neutral F5 env: no cloud key, kill switch open, probe off, default delay."""
    from mem0_adapter import autoschedule

    monkeypatch.delenv("MEM0_API_KEY", raising=False)
    monkeypatch.delenv("MEM0_CODE_AUTO_FLUSH", raising=False)
    monkeypatch.delenv("MEM0_CODE_STACK_PROBE", raising=False)
    monkeypatch.delenv("MEM0_CODE_IDLE_FLUSH_SECONDS", raising=False)
    autoschedule._logged.clear()
    autoschedule._probe_cache.clear()


def test_f5_stop_schedules_without_api_key(cfg, store, monkeypatch):
    """RC-5: with no MEM0_API_KEY and local_swap NOT applied, stop still queues idle."""
    _f5_env(monkeypatch)
    launched = []
    monkeypatch.setattr(hook_runner, "_launch_handoff", lambda p: launched.append(p) or True)
    dispatcher.run("stop", _camel(lastAssistantMessage="wrap up"), cfg=cfg, store=store)
    assert len(launched) == 1
    body = json.loads(Path(launched[0]).read_text(encoding="utf-8"))
    assert body["reason"] == "idle"
    assert body["delay_seconds"] == 300


def test_f5_kill_switch_suppresses_scheduling(cfg, store, monkeypatch):
    _f5_env(monkeypatch)
    monkeypatch.setenv("MEM0_CODE_AUTO_FLUSH", "false")
    launched = []
    monkeypatch.setattr(hook_runner, "_launch_handoff", lambda p: launched.append(p) or True)
    dispatcher.run("stop", _camel(lastAssistantMessage="wrap up"), cfg=cfg, store=store)
    assert launched == []


def test_f5_provider_error_logs_one_line(cfg, store, monkeypatch):
    _f5_env(monkeypatch)
    # Reassign, don't mutate: cfg.llm aliases the shared DEFAULTS["llm"] dict.
    cfg.llm = {**cfg.llm, "base_url": "not-a-url"}
    launched = []
    monkeypatch.setattr(hook_runner, "_launch_handoff", lambda p: launched.append(p) or True)
    dispatcher.run("stop", _camel(lastAssistantMessage="one"), cfg=cfg, store=store)
    dispatcher.run("stop", _camel(lastAssistantMessage="two"), cfg=cfg, store=store)
    assert launched == []
    log = Path(cfg.data_dir) / "plugin-errors.log"
    lines = [ln for ln in log.read_text(encoding="utf-8").splitlines()
             if "auto-flush disabled" in ln]
    assert len(lines) == 1


def test_f5_idle_seconds_falls_back_on_bad_values(monkeypatch):
    from mem0_adapter import autoschedule

    monkeypatch.setenv("MEM0_CODE_IDLE_FLUSH_SECONDS", "abc")
    assert autoschedule.idle_flush_seconds() == 300
    monkeypatch.setenv("MEM0_CODE_IDLE_FLUSH_SECONDS", "-5")
    assert autoschedule.idle_flush_seconds() == 300
    monkeypatch.setenv("MEM0_CODE_IDLE_FLUSH_SECONDS", "0")
    assert autoschedule.idle_flush_seconds() == 0


def test_f5_stack_probe_cached(monkeypatch):
    from mem0_adapter import autoschedule

    autoschedule._probe_cache.clear()
    calls = []

    def fake_probe(host, port, timeout=3.0):
        calls.append((host, port))
        return False

    class Cfg:
        data_dir = "."
        llm = {}

    monkeypatch.setattr(autoschedule, "_tcp_probe", fake_probe)
    monkeypatch.setattr(autoschedule, "_stack_endpoint",
                        lambda cfg: ("http://127.0.0.1:3030/v1", "m"))
    assert autoschedule.stack_up(Cfg()) is False
    assert autoschedule.stack_up(Cfg()) is False
    assert len(calls) == 1
