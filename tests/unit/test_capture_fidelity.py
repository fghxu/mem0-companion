"""T-CAP-01..04 — capture fidelity (RF-4/RF-8, HP-4 observer skip, NEW-1).

Authority: tests/acceptance/tdd-test-cases-recall-fidelity.md §1 (Phase 1),
§0 items 6, 7, 16, 20 (NEW-1).
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
for path in (ROOT / "adapter", ROOT / "adapter" / "core"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

import mem0_adapter.llm_provider as llp
from mem0_adapter import capture
from mem0_adapter.config import load_config
from mem0_adapter.provenance import open_registry


class FakeMemory:
    def __init__(self):
        self.add_calls: list[dict] = []

    def add(self, messages, **kwargs):
        self.add_calls.append({"messages": messages, **kwargs})
        return {"results": [{"id": f"mem-{len(self.add_calls)}", "event": "ADD",
                             "memory": "x", "hash": "h"}]}


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    config = load_config(data_dir=tmp_path / "data", env={"MEM0_USER_ID": "smoke-test"})
    monkeypatch.setenv("MEM0_CODE_DATA_DIR", str(config.data_dir))
    return config


def write_transcript(tmp_path: Path, session_id: str, turns: list[tuple[str, str]]) -> Path:
    """copilot-events transcript: session.start + user/assistant message lines."""
    path = tmp_path / f"{session_id}.jsonl"
    events = [{
        "type": "session.start",
        "data": {"sessionId": session_id, "startTime": "2026-12-13T10:00:00Z",
                 "producer": "vscode-copilot-migration", "context": {"cwd": "C:/proj"}},
    }]
    for role, text in turns:
        events.append({"type": f"{role}.message", "data": {"content": text}})
    path.write_text("".join(json.dumps(e) + "\n" for e in events), encoding="utf-8")
    return path


# ---------------------------------------------------------------- T-CAP-01


def test_capture_instructions_include_verbatim_and_negative_claim_rules():
    text = capture.INSTRUCTIONS
    lowered = text.lower()
    # rule 1: concrete commands preserved verbatim inside backticks
    assert "backticks" in lowered
    for token in ("shell", "powershell", "chef", "cli flags", "config key"):
        assert token in lowered, f"missing {token!r} in INSTRUCTIONS"
    assert "verbatim" in lowered
    # rule 2: negative / meta-absence statements must not be extracted
    assert "negative" in lowered and "meta-absence" in lowered
    for token in ("no memory", "no stored procedure", "lacks tool", "could not verify"):
        assert token in lowered, f"missing example {token!r} in INSTRUCTIONS"


# ---------------------------------------------------------------- T-CAP-02


def test_capture_session_attaches_user_hashtags_to_batch_metadata_and_registry(
    cfg, tmp_path, monkeypatch
):
    fake = FakeMemory()
    monkeypatch.setattr(llp, "memory", lambda *_a, **_k: fake)
    sid = "cap-tags-1"
    path = write_transcript(tmp_path, sid, [
        ("user", "Upgrade #splunk #UniversalForwarder on the box"),
        ("assistant", "ok #assistanttag"),
    ])
    res = capture.capture_session(
        sid, reason="stop", cfg=cfg,
        hook_input={"session_id": sid, "cwd": "C:/proj",
                    "transcript_path": str(path),
                    "_capture_context": {"parser": "copilot-events"}},
    )
    assert res["status"] == "semantic-succeeded", res
    assert fake.add_calls, "mem.add was never called"
    md = fake.add_calls[0]["metadata"]
    assert md["tags"] == ["splunk", "universalforwarder"]

    reg = open_registry(cfg)
    try:
        rows = reg.memories_for_session(cfg.machine_id, sid)
        assert [r["memory_id"] for r in rows] == ["mem-1"]
        assert rows[0]["tags"] == ["splunk", "universalforwarder"]
    finally:
        reg.close()


# ---------------------------------------------------------------- T-CAP-03


@pytest.mark.parametrize("key", ["transcript_path", "transcriptPath", "cwd"])
@pytest.mark.parametrize("flavour", ["observer", "subagents"])
def test_capture_skips_claude_mem_observer_and_subagent_paths(
    cfg, tmp_path, monkeypatch, key, flavour
):
    fake = FakeMemory()
    monkeypatch.setattr(llp, "memory", lambda *_a, **_k: fake)

    def no_registry(*_a, **_k):
        raise AssertionError("capture_session opened the Registry before the observer check")

    monkeypatch.setattr("mem0_adapter.provenance.open_registry", no_registry)

    if flavour == "observer":
        bad = str(tmp_path / "claude-mem-observer-sessions" / "s-obs.jsonl")
    else:
        bad = str(tmp_path / "session-x" / "subagents" / "agent-1.jsonl")
    payload = {"session_id": "obs-1", "cwd": "C:/proj"}
    payload[key] = bad

    res = capture.capture_session(
        "obs-1", reason="stop", cfg=cfg, hook_input=payload,
    )
    assert res["status"] == "skipped-observer"
    assert fake.add_calls == []
    assert not (Path(cfg.data_dir) / "archive").exists()


# ---------------------------------------------------------------- T-CAP-04


def _claude_transcript(path: Path, session_id: str) -> None:
    lines = [
        {"type": "user", "uuid": "u1", "parentUuid": None, "sessionId": session_id,
         "timestamp": "2026-12-13T10:00:00Z", "cwd": "C:/proj",
         "message": {"role": "user", "content": "Deploy the splunk forwarder please"}},
        {"type": "assistant", "uuid": "a1", "parentUuid": "u1", "sessionId": session_id,
         "timestamp": "2026-12-13T10:00:05Z",
         "message": {"role": "assistant",
                     "content": [{"type": "text", "text": "Run `chef-client -o splunk`"}]}},
    ]
    path.write_text("".join(json.dumps(o) + "\n" for o in lines), encoding="utf-8")


def _codex_transcript(path: Path, session_id: str) -> None:
    lines = [
        {"type": "session_meta", "payload": {"id": session_id, "cwd": "C:/proj"}},
        {"type": "message", "role": "user", "content": "How do I rotate the certs?",
         "timestamp": "2026-12-13T11:00:00Z", "session_id": session_id},
        {"type": "message", "role": "assistant",
         "content": "Run `certutil -renew` then restart IIS.",
         "timestamp": "2026-12-13T11:00:05Z"},
    ]
    path.write_text("".join(json.dumps(o) + "\n" for o in lines), encoding="utf-8")


@pytest.mark.parametrize("parser,writer", [
    ("claude-code-jsonl", _claude_transcript),
    ("codex-jsonl", _codex_transcript),
])
def test_capture_end_to_end_extracts_claude_code_and_codex_transcripts(
    cfg, tmp_path, monkeypatch, parser, writer
):
    """NEW-1 regression: to_messages must receive parsed.records, not raw dicts."""
    fake = FakeMemory()
    monkeypatch.setattr(llp, "memory", lambda *_a, **_k: fake)
    sid = f"e2e-{parser}"
    path = tmp_path / f"{sid}.jsonl"
    writer(path, sid)
    res = capture.capture_session(
        sid, reason="stop", cfg=cfg,
        hook_input={"session_id": sid, "cwd": "C:/proj",
                    "transcript_path": str(path),
                    "_capture_context": {"parser": parser}},
    )
    assert res["status"] == "semantic-succeeded", res
    assert fake.add_calls, "mem.add was never called"
    roles = {m["role"] for c in fake.add_calls for m in c["messages"]}
    assert "user" in roles and "assistant" in roles
    sent = " ".join(m["content"] for c in fake.add_calls for m in c["messages"])
    assert "splunk" in sent.lower() or "cert" in sent.lower()
