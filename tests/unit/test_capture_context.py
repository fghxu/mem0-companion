"""TC-CTX-* — capture context travels with the queued job.

The worker reloads config independently. The harness/parser/transcript/repo
snapshot must therefore be persisted in the handoff and used by the worker.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
for path in (ROOT / "adapter", ROOT / "adapter" / "core"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

import flush_worker
import hook_runner
import memory_core
from mem0_adapter import capture, handoff, local_swap
from mem0_adapter.config import load_config


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    config = load_config(
        data_dir=tmp_path / "data", env={"MEM0_USER_ID": "smoke-test"}
    )
    monkeypatch.setenv("MEM0_CODE_DATA_DIR", str(config.data_dir))
    return config


@pytest.fixture
def store(cfg):
    evidence = memory_core.EvidenceStore(Path(cfg.data_dir) / "evidence.sqlite3")
    yield evidence
    evidence.close()


@pytest.fixture
def launched(monkeypatch):
    calls: list[Path] = []
    monkeypatch.setattr(
        hook_runner,
        "_launch_handoff",
        lambda path: (calls.append(Path(path)), True)[1],
    )
    return calls


def _payload() -> dict:
    return {
        "session_id": "sess-ctx-1",
        "cwd": str(Path.cwd()),
        "prompt": "remember this",
    }


def _context() -> dict:
    return {
        "harness": "claude-code",
        "source_agent": "claude-code",
        "host": "claude-code",
        "parser": "claude-code-jsonl",
        "transcript_path": r"C:\Users\Frank\.claude\projects\demo\transcript.jsonl",
        "transcript_format": "claude-code-jsonl",
        "provenance_quality": "full",
        "repo_snapshot": {
            "identity": "https://github.com/example/demo",
            "root": r"C:\git\demo",
            "project_id": "proj-1",
            "app_id": "demo",
            "directory": "",
        },
    }


def test_ctx_01_enqueue_persists_capture_context(cfg, store, launched):
    payload = _payload()
    repo = store.repo_for_session("sess-ctx-1", payload["cwd"])
    context = _context()

    path = handoff.enqueue(
        payload, "stop", repo, "sess-ctx-1", capture_context=context
    )

    assert path is not None
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["capture_context"] == context


def _write_handoff(cfg, payload: dict, context: dict) -> Path:
    path = Path(cfg.data_dir) / "pending" / "ctx.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "hook_input": payload,
                "reason": "stop",
                "capture_context": context,
            }
        ),
        encoding="utf-8",
    )
    return path


def test_ctx_02_flush_worker_passes_capture_context(cfg, monkeypatch):
    context = _context()
    path = _write_handoff(cfg, _payload(), context)
    captured = {}

    class FakeStore:
        def __init__(self, *args, **kwargs):
            pass

        def close(self):
            pass

    def fake_checkpoint(_store, hook_input, reason):
        captured["hook_input"] = hook_input
        captured["reason"] = reason
        return {"status": "semantic-succeeded"}

    monkeypatch.delenv("MEM0_PLUGIN_HARNESS", raising=False)
    monkeypatch.setattr(flush_worker, "EvidenceStore", FakeStore)
    monkeypatch.setattr(flush_worker, "checkpoint_session", fake_checkpoint)
    monkeypatch.setattr(flush_worker.telemetry, "flush", lambda: None)
    monkeypatch.setattr(sys, "argv", ["flush_worker.py", str(path)])

    assert flush_worker.main() == 0
    assert captured["hook_input"]["_capture_context"] == context


def test_ctx_03_local_flush_session_applies_context(cfg, monkeypatch):
    context = _context()
    seen = {}

    class FakeStore:
        def repo_for_session(self, session_id, cwd):
            return SimpleNamespace(
                identity="repo-1",
                project_id="proj-1",
                root=r"C:\git\demo",
                branch="main",
                head_sha="abc123",
                directory="",
            )

        def prepare_flush(self, repo, session_id, reason):
            return "packet-1", []

        def update_flush(self, *args, **kwargs):
            pass

        def operation(self, *args, **kwargs):
            pass

        def flush_record(self, packet_id):
            return {"attempts": 0}

    def fake_capture(session_id, *, reason, cfg, repo, store, hook_input):
        seen["cfg"] = cfg
        seen["hook_input"] = hook_input
        return {"status": "semantic-succeeded", "memory_count": 1}

    monkeypatch.setattr(capture, "capture_session", fake_capture)

    hook_input = dict(_payload())
    hook_input["_capture_context"] = context
    result = local_swap.local_flush_session(
        FakeStore(), hook_input, "stop", cfg=cfg
    )

    assert result["status"] == "semantic-succeeded"
    assert seen["hook_input"]["_capture_context"] == context
    assert seen["cfg"].source_agent == "claude-code"
    assert seen["cfg"].host == "claude-code"


def test_ctx_04_retry_preserves_capture_context(cfg, monkeypatch):
    context = _context()
    path = _write_handoff(cfg, _payload(), context)
    calls: list[dict] = []

    class FakeStore:
        def __init__(self, *args, **kwargs):
            pass

        def close(self):
            pass

    def fake_checkpoint(_store, hook_input, reason):
        calls.append(dict(hook_input))
        if len(calls) == 1:
            return {"status": "nothing-to-flush"}
        return {"status": "semantic-succeeded"}

    monkeypatch.delenv("MEM0_PLUGIN_HARNESS", raising=False)
    monkeypatch.setattr(flush_worker, "EvidenceStore", FakeStore)
    monkeypatch.setattr(flush_worker, "checkpoint_session", fake_checkpoint)
    monkeypatch.setattr(flush_worker.telemetry, "flush", lambda: None)
    monkeypatch.setattr(flush_worker, "touch_handoff_heartbeat", lambda: None)
    monkeypatch.setattr(flush_worker, "LATE_TRANSCRIPT_DELAY_SECONDS", 0)
    monkeypatch.setenv("MEM0_CODE_LATE_TRANSCRIPT_RETRY", "1")
    monkeypatch.setattr(sys, "argv", ["flush_worker.py", str(path)])

    assert flush_worker.main() == 0
    assert len(calls) == 2
    assert calls[1]["_capture_context"] == context


def test_stop_hook_queues_capture_context_for_periodic_and_idle_handoffs(cfg, store,
                                                                         launched,
                                                                         monkeypatch):
    """T-CTX-05 (NEW-4): the stop branch builds the capture context once and
    forwards it to _sync_archive_guarded (via the payload) and to both
    schedule_after_stop enqueue paths (periodic and idle)."""
    from mem0_adapter import autoschedule, dispatcher

    autoschedule._logged.clear()
    autoschedule._probe_cache.clear()
    monkeypatch.delenv("MEM0_API_KEY", raising=False)
    monkeypatch.delenv("MEM0_CODE_AUTO_FLUSH", raising=False)
    monkeypatch.delenv("MEM0_CODE_STACK_PROBE", raising=False)
    monkeypatch.delenv("MEM0_CODE_IDLE_FLUSH_SECONDS", raising=False)

    cfg.harness = "claude-code"
    cfg.source_agent = "claude-code"
    cfg.host = "claude-code"
    seen_payloads: list[dict] = []

    def spy_sync(cfg_, store_, payload_, repo_, sid_):
        seen_payloads.append(payload_)

    monkeypatch.setattr(dispatcher, "_sync_archive_guarded", spy_sync)

    # --- periodic path: checkpoint_due forced True ---------------------------
    payload = _payload()
    monkeypatch.setattr(store, "checkpoint_due", lambda repo_id, sid: True)
    dispatcher.run("stop", payload, cfg=cfg, store=store)
    assert len(launched) == 1
    body = json.loads(Path(launched[0]).read_text(encoding="utf-8"))
    assert body["reason"] == "periodic"
    ctx = body.get("capture_context")
    assert ctx
    assert ctx["parser"] == "claude-code-jsonl"
    assert ctx["host"] == "claude-code"
    assert ctx["source_agent"] == "claude-code"
    assert seen_payloads and "_capture_context" in seen_payloads[0]
    assert seen_payloads[0]["_capture_context"] == ctx

    # --- idle path ------------------------------------------------------------
    launched.clear()
    seen_payloads.clear()
    store.close()
    store2 = memory_core.EvidenceStore(Path(cfg.data_dir) / "evidence.sqlite3")
    monkeypatch.setattr(store2, "checkpoint_due", lambda repo_id, sid: False)
    payload2 = _payload()
    payload2["last_assistant_message"] = "wrap up"
    dispatcher.run("stop", payload2, cfg=cfg, store=store2)
    assert len(launched) == 1
    body2 = json.loads(Path(launched[0]).read_text(encoding="utf-8"))
    assert body2["reason"] == "idle"
    ctx2 = body2.get("capture_context")
    assert ctx2 and ctx2["parser"] == "claude-code-jsonl"
    assert ctx2["host"] == "claude-code"
    assert seen_payloads and "_capture_context" in seen_payloads[0]
    store2.close()
