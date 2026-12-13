"""TC-PI-10…19 — zero-latency archive + FTS index.

The archive must not wait for LLM extraction, must be idempotent, and must be
driven by the archive's own cursor so a later `capture_session` never appends
the same bytes twice.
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

import memory_core
import mem0_adapter.local_swap as swp
from mem0_adapter import archive_index as ai
from mem0_adapter import capture
from mem0_adapter.config import load_config
from mem0_adapter.provenance import open_registry


@pytest.fixture(scope="module")
def archive_sync():
    try:
        from mem0_adapter import archive_sync as module
    except Exception as exc:  # noqa: BLE001
        pytest.fail(f"mem0_adapter.archive_sync is not implemented: {exc}")
    return module


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    config = load_config(data_dir=tmp_path / "data", env={"MEM0_USER_ID": "smoke-test"})
    monkeypatch.setenv("MEM0_CODE_DATA_DIR", str(config.data_dir))
    return config


@pytest.fixture
def registry(cfg):
    reg = open_registry(cfg)
    yield reg
    reg.close()


@pytest.fixture
def store(cfg):
    evidence = memory_core.EvidenceStore(Path(cfg.data_dir) / "evidence.sqlite3")
    yield evidence
    evidence.close()


def write_transcript(tmp_path: Path, session_id: str, texts: list[str]) -> Path:
    path = tmp_path / f"{session_id}.jsonl"
    events = [{
        "type": "session.start",
        "data": {"sessionId": session_id, "startTime": "2026-12-13T10:00:00Z",
                 "producer": "vscode-copilot-migration", "context": {"cwd": "C:/proj"}},
    }]
    for text in texts:
        events.append({"type": "user.message", "data": {"content": text}})
    path.write_text("".join(json.dumps(e) + "\n" for e in events), encoding="utf-8")
    return path


def hook_input(path: Path) -> dict:
    return {
        "transcript_path": str(path),
        "cwd": "C:/proj",
        "_capture_context": {"parser": "copilot-events"},
    }


def archive_file(cfg, session_id: str) -> Path:
    return Path(cfg.data_dir) / "archive" / cfg.machine_id / session_id / "events.jsonl"


def call(archive_sync, cfg, registry, path, session_id, **kwargs):
    return archive_sync.sync_archive_and_index(
        cfg, session_id=session_id, hook_input=hook_input(path),
        registry=registry, **kwargs,
    )


# ---------------------------------------------------------------- TC-PI-10


def test_pi_10_sync_appends_archive_and_indexes(archive_sync, cfg, registry, tmp_path):
    sid = "sess-sync-10"
    path = write_transcript(tmp_path, sid, ["We decided to use Redis for caching."])
    result = call(archive_sync, cfg, registry, path, sid)

    assert result["status"] == "ok"
    assert result["appended_bytes"] == path.stat().st_size
    assert result["indexed"] is True

    archived = archive_file(cfg, sid)
    assert archived.is_file()
    assert archived.stat().st_size == path.stat().st_size

    row = registry.get_session(cfg.machine_id, sid)
    assert row and row["archive_path"]
    # The sync runs BEFORE capture_session, so it must not create a bare row:
    # title/session_start/host/workspace are needed by ui_steps and recall.
    assert row["title"] == "We decided to use Redis for caching."
    assert row["session_start"] == "2026-12-13T10:00:00Z"
    assert row["workspace_path"] == "C:/proj"
    assert row["host"] == "vscode"

    idx = ai.ArchiveIndex(ai.index_path(cfg))
    try:
        hits = idx.search("Redis", machine=None, limit=5)
        assert any(h["session_id"] == sid for h in hits)
    finally:
        idx.close()


def test_pi_10b_capture_preserves_the_sync_metadata(
    archive_sync, cfg, registry, store, tmp_path, monkeypatch
):
    """A pre-existing row must be enriched, not skipped, by capture_session.

    The sync creates the row first; capture's old `if row is None:` branch would
    then never fill title/session_start. Backfill must happen on the existing row.
    """
    sid = "sess-sync-10b"
    path = write_transcript(tmp_path, sid, ["First turn."])
    call(archive_sync, cfg, registry, path, sid)
    before = registry.get_session(cfg.machine_id, sid)

    fake = FakeMemory()
    monkeypatch.setattr(swp, "memory", lambda *_a, **_k: fake)
    repo = store.repo_for_session(sid, "C:/proj")
    capture.capture_session(
        sid, reason="stop", cfg=cfg, repo=repo, store=store,
        hook_input={"session_id": sid, "cwd": "C:/proj",
                    "transcript_path": str(path)},
    )

    after = registry.get_session(cfg.machine_id, sid)
    assert after["title"] == before["title"]
    assert after["session_start"] == "2026-12-13T10:00:00Z"
    assert after["workspace_path"] == "C:/proj"
    assert after["host"] == "vscode"
    assert after["transcript_path"] == str(path)


# ---------------------------------------------------------------- TC-PI-11


def test_pi_11_second_sync_is_byte_identical(archive_sync, cfg, registry, tmp_path):
    sid = "sess-sync-11"
    path = write_transcript(tmp_path, sid, ["A fact."])
    call(archive_sync, cfg, registry, path, sid)
    before = archive_file(cfg, sid).read_bytes()

    second = call(archive_sync, cfg, registry, path, sid)
    assert second["status"] == "ok"
    assert second["appended_bytes"] == 0
    assert archive_file(cfg, sid).read_bytes() == before


# ---------------------------------------------------------------- TC-PI-12


def test_pi_12_incremental_sync_appends_only_the_delta(
    archive_sync, cfg, registry, tmp_path
):
    sid = "sess-sync-12"
    path = write_transcript(tmp_path, sid, ["First fact."])
    call(archive_sync, cfg, registry, path, sid)
    first_size = path.stat().st_size

    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(
            {"type": "user.message", "data": {"content": "Second fact about Kafka."}}
        ) + "\n")
    second = call(archive_sync, cfg, registry, path, sid)

    assert second["appended_bytes"] == path.stat().st_size - first_size
    assert archive_file(cfg, sid).stat().st_size == path.stat().st_size

    idx = ai.ArchiveIndex(ai.index_path(cfg))
    try:
        assert any(h["session_id"] == sid for h in idx.search("Kafka", machine=None))
    finally:
        idx.close()


# ---------------------------------------------------------------- TC-PI-13


def test_pi_13_sync_does_not_move_the_extraction_cursor(
    archive_sync, cfg, registry, tmp_path
):
    sid = "sess-sync-13"
    path = write_transcript(tmp_path, sid, ["A fact."])
    call(archive_sync, cfg, registry, path, sid)
    row = registry.get_session(cfg.machine_id, sid)
    assert int(row["cursor"] or 0) == 0


# ---------------------------------------------------------------- TC-PI-14


def test_pi_14_sync_makes_no_llm_or_qdrant_call(
    archive_sync, cfg, registry, tmp_path, monkeypatch
):
    def boom(*_args, **_kwargs):
        raise AssertionError("archive sync must not touch the memory client")

    monkeypatch.setattr(swp, "memory", boom)
    sid = "sess-sync-14"
    path = write_transcript(tmp_path, sid, ["A fact."])
    result = call(archive_sync, cfg, registry, path, sid)
    assert result["status"] == "ok"


# ---------------------------------------------------------------- TC-PI-15


class FakeMemory:
    def __init__(self):
        self.add_calls = []
        self._n = 0

    def add(self, messages, *, user_id=None, run_id=None, metadata=None,
            prompt=None, infer=True, **_kw):
        self.add_calls.append({"messages": messages, "user_id": user_id,
                               "run_id": run_id, "metadata": metadata})
        results = []
        for message in messages:
            self._n += 1
            results.append({"id": f"mem-{self._n}", "event": "ADD",
                            "memory": message["content"]})
        return {"results": results}

    def search(self, *_args, **_kwargs):
        return {"results": []}


def test_pi_15_capture_after_sync_does_not_double_append(
    archive_sync, cfg, registry, store, tmp_path, monkeypatch
):
    sid = "sess-sync-15"
    path = write_transcript(tmp_path, sid, ["First turn.", "Second turn."])
    call(archive_sync, cfg, registry, path, sid)
    assert archive_file(cfg, sid).stat().st_size == path.stat().st_size

    fake = FakeMemory()
    monkeypatch.setattr(swp, "memory", lambda *_a, **_k: fake)

    repo = store.repo_for_session(sid, "C:/proj")
    capture.capture_session(
        sid, reason="stop", cfg=cfg, repo=repo, store=store,
        hook_input={"session_id": sid, "cwd": "C:/proj",
                    "transcript_path": str(path)},
    )

    assert archive_file(cfg, sid).stat().st_size == path.stat().st_size
    sent = " ".join(m["content"] for c in fake.add_calls for m in c["messages"])
    assert "First turn." in sent and "Second turn." in sent


# ---------------------------------------------------------------- TC-PI-16


def test_pi_16_missing_transcript_is_not_an_error(archive_sync, cfg, registry):
    result = archive_sync.sync_archive_and_index(
        cfg, session_id="sess-missing", hook_input={"cwd": "C:/nowhere"},
        registry=registry,
    )
    assert result["status"] == "no-transcript"
    assert result["appended_bytes"] == 0


# ---------------------------------------------------------------- TC-PI-17


def test_pi_17_rotated_transcript_is_not_appended(
    archive_sync, cfg, registry, tmp_path
):
    sid = "sess-sync-17"
    path = write_transcript(tmp_path, sid, ["One.", "Two."])
    call(archive_sync, cfg, registry, path, sid)
    before = archive_file(cfg, sid).read_bytes()

    path.write_text(
        json.dumps({"type": "user.message", "data": {"content": "rotated"}}) + "\n",
        encoding="utf-8",
    )
    result = call(archive_sync, cfg, registry, path, sid)
    assert result["status"] == "rotated"
    assert result["appended_bytes"] == 0
    assert archive_file(cfg, sid).read_bytes() == before


# ---------------------------------------------------------------- TC-PI-18


def test_pi_18_index_failure_does_not_fail_the_sync(
    archive_sync, cfg, registry, tmp_path, monkeypatch
):
    def boom(*_args, **_kwargs):
        return False

    monkeypatch.setattr(ai, "index_archive", boom)
    sid = "sess-sync-18"
    path = write_transcript(tmp_path, sid, ["A fact."])
    result = call(archive_sync, cfg, registry, path, sid)
    assert result["status"] == "ok"
    assert result["indexed"] is False
    assert archive_file(cfg, sid).is_file()


# ---------------------------------------------------------------- TC-PI-19


def test_pi_19_index_size_cap_is_respected(
    archive_sync, cfg, registry, tmp_path, monkeypatch
):
    monkeypatch.setattr(cfg, "archive_sync_index_max_bytes", 1, raising=False)
    sid = "sess-sync-19"
    path = write_transcript(tmp_path, sid, ["A fact."])
    result = call(archive_sync, cfg, registry, path, sid)
    assert result["status"] == "ok"
    assert result["indexed"] is False
    assert result["skipped_reason"] == "size-cap"
    assert archive_file(cfg, sid).is_file()
