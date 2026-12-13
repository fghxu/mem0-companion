"""TC-PI-20…29 — `memory_add` writes provenance, not just a vector.

A manual save must be correlated to the active session, archived immediately,
and linked in `provenance.db`. It must never accept a `user_id` argument.
"""
from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
for path in (ROOT / "adapter", ROOT / "adapter" / "core"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

import memory_core
import mem0_adapter.local_swap as swp
from mem0_adapter import capture, conversation_mcp as mcp, transcript
from mem0_adapter.config import load_config
from mem0_adapter.provenance import open_registry


class FakeMemory:
    def __init__(self, *, fail: bool = False):
        self.fail = fail
        self.add_calls: list[dict] = []
        self._n = 0

    def add(self, messages, *, user_id=None, run_id=None, metadata=None,
            prompt=None, infer=True, **_kw):
        if self.fail:
            raise RuntimeError("simulated LLM down")
        self.add_calls.append({"messages": messages, "user_id": user_id,
                               "run_id": run_id, "metadata": metadata})
        results = []
        for message in messages:
            self._n += 1
            results.append({"id": f"mem-add-{self._n}", "event": "ADD",
                            "memory": message["content"]})
        return {"results": results}

    def search(self, *_args, **_kwargs):
        return {"results": []}


class FakeCtx:
    def __init__(self, cfg, registry):
        self.cfg = cfg
        self.registry = registry
        self.machine_id = cfg.machine_id

    def repo_for(self, cwd):
        if not cwd:
            return None
        return SimpleNamespace(
            project_id="proj-1", root=str(cwd), identity="https://example/repo",
            branch="main", head_sha="abc", directory="",
        )


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    config = load_config(data_dir=tmp_path / "data", env={"MEM0_USER_ID": "smoke-test"})
    monkeypatch.setenv("MEM0_CODE_DATA_DIR", str(config.data_dir))
    monkeypatch.delenv("MEM0_SESSION_ID", raising=False)
    return config


@pytest.fixture
def registry(cfg):
    reg = open_registry(cfg)
    yield reg
    reg.close()


@pytest.fixture
def ctx(cfg, registry):
    return FakeCtx(cfg, registry)


@pytest.fixture
def fake_memory(monkeypatch):
    fake = FakeMemory()
    monkeypatch.setattr(swp, "memory", lambda *_a, **_k: fake)
    return fake


def seed_session(cfg, session_id: str, root: str, *, age_seconds: int = 0) -> None:
    store = memory_core.EvidenceStore(Path(cfg.data_dir) / "evidence.sqlite3")
    try:
        repo = store.repo_for_session(session_id, root)
        store.record_event(repo, session_id, "user_prompt", {"text": "hi"})
        if age_seconds:
            when = (datetime.now(timezone.utc) - timedelta(seconds=age_seconds)).isoformat()
            store.conn.execute(
                "UPDATE events SET created_at=? WHERE session_id=?", (when, session_id)
            )
            store.conn.commit()
    finally:
        store.close()


def write_transcript(tmp_path: Path, session_id: str) -> Path:
    import json

    path = tmp_path / f"{session_id}.jsonl"
    events = [
        {"type": "session.start",
         "data": {"sessionId": session_id, "startTime": "2026-12-13T10:00:00Z",
                  "producer": "vscode-copilot-migration",
                  "context": {"cwd": "C:/proj"}}},
        {"type": "user.message", "data": {"content": "We chose Redis for caching."}},
    ]
    path.write_text("".join(json.dumps(e) + "\n" for e in events), encoding="utf-8")
    return path


# ---------------------------------------------------------------- TC-PI-20


def test_pi_20_schema_has_no_user_id():
    tool = next((t for t in mcp.TOOL_DEFS if t["name"] == "memory_add"), None)
    if tool is None:
        pytest.fail("memory_add is not defined on mem0-companion")
    props = tool["inputSchema"]["properties"]
    assert "user_id" not in props
    assert "content" in props
    assert tool["inputSchema"]["required"] == ["content"]
    # cwd stays optional (manual saves have none), but the description must ask
    # for it so the server can match the active chat session.
    assert "cwd" in props
    assert "cwd" in tool["description"].lower()
    with pytest.raises(mcp.ToolInputError):
        mcp.call_memory_add(FakeCtx(SimpleNamespace(machine_id="m", user_id="u"), None),
                            {"content": "x", "user_id": "y"})


# ---------------------------------------------------------------- TC-PI-21


def test_pi_21_write_uses_configured_identity_and_session(
    ctx, cfg, fake_memory
):
    seed_session(cfg, "sess-add-21", r"C:\git\proj-a")
    mcp.call_memory_add(ctx, {"content": "Use Redis for caching.",
                              "cwd": r"C:\git\proj-a"})

    assert fake_memory.add_calls
    call = fake_memory.add_calls[0]
    assert call["user_id"] == cfg.user_id
    assert call["run_id"] == "sess-add-21"
    meta = call["metadata"]
    assert meta["session_id"] == "sess-add-21"
    assert meta["machine"] == cfg.machine_id
    assert meta["host"] == cfg.host
    assert meta["source_agent"] == cfg.source_agent
    assert meta["project_id"] == "proj-1"


def test_pi_21b_uses_the_configured_extraction_provider(ctx, cfg, monkeypatch):
    """A manual save must honour llm.provider (openai/anthropic/bedrock), not
    always dial the local stack."""
    from mem0_adapter import llm_provider

    seed_session(cfg, "sess-add-21b", r"C:\git\proj-a")
    fake = FakeMemory()
    monkeypatch.setattr(llm_provider, "memory", lambda _cfg=None: fake)

    def no_direct_client(*_args, **_kwargs):
        raise AssertionError("memory_add must go through llm_provider.memory")

    monkeypatch.setattr(swp, "memory", no_direct_client)

    out = mcp.call_memory_add(ctx, {"content": "A fact.", "cwd": r"C:\git\proj-a"})
    assert out["status"] == "ok"
    assert fake.add_calls


# ---------------------------------------------------------------- TC-PI-22


def test_pi_22_registry_row_and_memory_link(ctx, cfg, fake_memory):
    seed_session(cfg, "sess-add-22", r"C:\git\proj-a")
    result = mcp.call_memory_add(ctx, {"content": "A durable fact.",
                                       "cwd": r"C:\git\proj-a"})

    assert result["status"] == "ok"
    assert result["memory_ids"] == ["mem-add-1"]

    row = ctx.registry.session_for_memory("mem-add-1")
    assert row is not None
    assert row["session_id"] == "sess-add-22"


# ---------------------------------------------------------------- TC-PI-23


def test_pi_23_archive_is_synced_before_the_llm_call(
    ctx, cfg, fake_memory, tmp_path, monkeypatch
):
    sid = "sess-add-23"
    seed_session(cfg, sid, r"C:\git\proj-a")
    path = write_transcript(tmp_path, sid)
    monkeypatch.setattr(
        capture, "resolve_transcript",
        lambda *_a, **_k: transcript.TranscriptRef(
            path=path, kind="payload", session_id=sid
        ),
    )

    mcp.call_memory_add(ctx, {"content": "A durable fact.", "cwd": r"C:\git\proj-a"})

    archived = Path(cfg.data_dir) / "archive" / cfg.machine_id / sid / "events.jsonl"
    assert archived.is_file()
    assert archived.stat().st_size == path.stat().st_size


# ---------------------------------------------------------------- TC-PI-24


def test_pi_24_secrets_are_redacted_before_egress(ctx, cfg, fake_memory):
    seed_session(cfg, "sess-add-24", r"C:\git\proj-a")
    mcp.call_memory_add(
        ctx,
        {"content": "The staging password: hunter2 is used.", "cwd": r"C:\git\proj-a"},
    )
    sent = fake_memory.add_calls[0]["messages"][0]["content"]
    assert "hunter2" not in sent
    assert "[REDACTED]" in sent


# ---------------------------------------------------------------- TC-PI-25


def test_pi_25_manual_fallback_is_reported(ctx, cfg, fake_memory):
    result = mcp.call_memory_add(ctx, {"content": "A manual note."})
    assert result["status"] == "ok"
    assert result["session_source"] == "manual"
    assert result["provenance_quality"] == "manual"
    assert result["session_id"].startswith("manual-")
    row = ctx.registry.get_session(cfg.machine_id, result["session_id"])
    assert row and row["parser"] == "manual"
    assert result["reopen"]["reopen_kind"] == "none"


# ---------------------------------------------------------------- TC-PI-26


def test_pi_26_llm_failure_is_structured_and_keeps_the_archive(
    ctx, cfg, tmp_path, monkeypatch
):
    sid = "sess-add-26"
    seed_session(cfg, sid, r"C:\git\proj-a")
    path = write_transcript(tmp_path, sid)
    monkeypatch.setattr(
        capture, "resolve_transcript",
        lambda *_a, **_k: transcript.TranscriptRef(
            path=path, kind="payload", session_id=sid
        ),
    )
    failing = FakeMemory(fail=True)
    monkeypatch.setattr(swp, "memory", lambda *_a, **_k: failing)

    result = mcp.call_memory_add(ctx, {"content": "A fact.", "cwd": r"C:\git\proj-a"})

    assert result["status"] == "error"
    assert result["retryable"] is True
    assert result["session_id"] == sid
    archived = Path(cfg.data_dir) / "archive" / cfg.machine_id / sid / "events.jsonl"
    assert archived.is_file()


# ---------------------------------------------------------------- TC-PI-27


def test_pi_27_response_carries_session_match_and_reopen(
    ctx, cfg, fake_memory
):
    seed_session(cfg, "sess-add-27", r"C:\git\proj-a")
    result = mcp.call_memory_add(ctx, {"content": "A fact.", "cwd": r"C:\git\proj-a"})

    match = result["session_match"]
    assert match["matched_on"] == "cwd"
    assert match["confidence"] == "high"
    assert match["ambiguous"] is False
    assert result["provenance_quality"] in {"full", "metadata-only"}
    for key in ("reopen_kind", "reopenable", "actionable", "reopen_reason"):
        assert key in result["reopen"]


# ---------------------------------------------------------------- TC-PI-28


def test_pi_28_memory_add_is_listed():
    names = {t["name"] for t in mcp.TOOL_DEFS}
    assert "memory_add" in names


# ---------------------------------------------------------------- TC-PI-29


def test_pi_29_cwd_match_beats_a_newer_unrelated_session(ctx, cfg, fake_memory):
    seed_session(cfg, "sess-wanted", r"C:\git\proj-a", age_seconds=120)
    seed_session(cfg, "sess-unrelated", r"C:\git\proj-b")
    result = mcp.call_memory_add(
        ctx, {"content": "A fact.", "cwd": r"C:\git\proj-a"}
    )
    assert result["session_id"] == "sess-wanted"
    assert result["session_match"]["matched_on"] == "cwd"
