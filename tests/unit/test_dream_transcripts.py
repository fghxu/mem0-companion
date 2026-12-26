"""TC-DRM-31 and TC-DRM-32 for transcript grounding (DRM-4.1-4.2)."""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import pytest

from conftest import CopilotTranscript

ROOT = Path(__file__).resolve().parents[2]
for _p in (ROOT / "adapter", ROOT / "adapter" / "core"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))


def _row(cfg, transcript: CopilotTranscript, start: int, end: int, **extra):
    return {
        "memory_id": "m1", "machine_id": cfg.machine_id, "session_id": transcript.session_id,
        "event_range_start": 0, "event_range_end": 1,
        "capture_cursor_start": start, "capture_cursor_end": end,
        "capture_span_sha256": hashlib.sha256(transcript.bytes[start:end]).hexdigest(),
        "parser": "copilot-events", "parser_version": "1",
        "archive_path": str(Path(cfg.data_dir) / "archive" / cfg.machine_id / transcript.session_id),
        **extra,
    }


def _archive(cfg, transcript: CopilotTranscript) -> Path:
    path = Path(cfg.data_dir) / "archive" / cfg.machine_id / transcript.session_id / "events.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(transcript.bytes)
    return path


def test_tc_drm_31_second_flush_span_reproduces_capture_messages(make_cfg, tmp_path):
    """TC-DRM-31 (DRM-4.1): re-parsing a capture span reproduces normalized messages."""
    from mem0_adapter.dream import transcripts

    cfg = make_cfg()
    transcript = CopilotTranscript(tmp_path / "s", "s")
    transcript.turn("first question", "first answer")
    start = transcript.offset
    transcript.turn("second question", "second answer")
    end = transcript.offset
    _archive(cfg, transcript)
    row = _row(cfg, transcript, start, end)
    result = transcripts.slice_for_memory(cfg, row, run_tmp=tmp_path / "tmp", tail_chars=3000)
    assert not isinstance(result, transcripts.Unverifiable)
    assert "second question" in result.claim_window
    assert "second answer" in result.claim_window
    assert "first question" not in result.claim_window


def test_tc_drm_32_no_span_is_unverifiable_without_llm(make_cfg, tmp_path):
    """TC-DRM-32 (DRM-4.2): a memory without a capture span is UNVERIFIABLE."""
    from mem0_adapter.dream import transcripts

    cfg = make_cfg()
    result = transcripts.slice_for_memory(
        cfg, {"memory_id": "m1", "session_id": "s", "event_range_start": 0, "event_range_end": 1},
        run_tmp=tmp_path, tail_chars=3000,
    )
    assert isinstance(result, transcripts.Unverifiable)
    assert result.reason == "no-span"


def test_tc_drm_32_message_only_archive_is_unverifiable(make_cfg, tmp_path):
    """TC-DRM-32: message-only archives never produce a full transcript verdict."""
    from mem0_adapter.dream import transcripts

    cfg = make_cfg()
    directory = Path(cfg.data_dir) / "archive" / cfg.machine_id / "s"
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "messages.jsonl").write_text("{}\n")
    result = transcripts.slice_for_memory(
        cfg, {"memory_id": "m1", "session_id": "s", "archive_path": str(directory),
              "capture_cursor_start": 0, "capture_cursor_end": 1,
              "capture_span_sha256": "x", "event_range_start": 0, "event_range_end": 1},
        run_tmp=tmp_path, tail_chars=3000,
    )
    assert isinstance(result, transcripts.Unverifiable)
    assert result.reason in ("message-only", "no-archive")


def test_tc_drm_32_rotated_archive_hash_mismatch_is_unverifiable(make_cfg, tmp_path):
    """TC-DRM-32: a rotated archive with a different span hash is UNVERIFIABLE."""
    from mem0_adapter.dream import transcripts

    cfg = make_cfg()
    transcript = CopilotTranscript(tmp_path / "s", "s")
    transcript.turn("old generation", "old answer")
    _archive(cfg, transcript)
    row = _row(cfg, transcript, 0, transcript.offset)
    row["capture_span_sha256"] = "0" * 64
    result = transcripts.slice_for_memory(cfg, row, run_tmp=tmp_path, tail_chars=3000)
    assert isinstance(result, transcripts.Unverifiable)
    assert result.reason == "rotated"


def test_after_injection_returns_only_later_user_and_tool_records(make_cfg, tmp_path):
    from mem0_adapter.dream import transcripts

    cfg = make_cfg()
    transcript = CopilotTranscript(tmp_path / "s", "s")
    transcript.user("before injection")
    injected_at = "2026-12-13T10:00:05Z"
    transcript.user("after injection about port 6333")
    transcript.assistant("assistant text is not pre-filter evidence")
    transcript.tool_start("call-1", "shell", {"command": "echo port 6333"})
    transcript.tool_complete("call-1", "port 6333 is listening")
    archive = _archive(cfg, transcript)
    row = {"archive_path": str(archive), "parser": "copilot-events"}
    result = transcripts.after_injection(cfg, row, injected_at)
    assert result is not None
    assert [item["role"] for item in result] == ["user", "tool"]
    assert "before injection" not in " ".join(item["content"] for item in result)
    assert "assistant text" not in " ".join(item["content"] for item in result)
    assert "port 6333" in result[0]["content"]
    assert "port 6333 is listening" in result[1]["content"]


def test_after_injection_distinguishes_empty_unreadable_and_missing_timestamps(make_cfg, tmp_path):
    from mem0_adapter.dream import transcripts

    cfg = make_cfg()
    transcript = CopilotTranscript(tmp_path / "s", "s")
    transcript.user("before")
    archive = _archive(cfg, transcript)
    row = {"archive_path": str(archive), "parser": "copilot-events"}
    assert transcripts.after_injection(cfg, row, "2026-12-13T10:00:05Z") == []
    assert transcripts.after_injection(cfg, row, "not-a-time") is None
    assert transcripts.after_injection(cfg, {"archive_path": str(tmp_path / "missing")}, "2026-12-13T10:00:05Z") is None
    archive.write_text('{"type":"user.message","data":{"content":"no timestamp"}}\n', encoding="utf-8")
    assert transcripts.after_injection(cfg, row, "2026-12-13T10:00:05Z") is None


def test_after_injection_bounds_content_and_handles_gzip(make_cfg, tmp_path):
    import gzip
    from mem0_adapter.dream import transcripts

    cfg = make_cfg()
    transcript = CopilotTranscript(tmp_path / "s", "s")
    transcript.user("x" * 100)
    archive = _archive(cfg, transcript)
    compressed = archive.with_name("events.jsonl.gz")
    with gzip.open(compressed, "wb") as handle:
        handle.write(archive.read_bytes())
    archive.unlink()
    row = {"archive_path": str(compressed), "parser": "copilot-events"}
    result = transcripts.after_injection(cfg, row, "2026-12-13T10:00:00Z", max_chars=10)
    assert result == [{"role": "user", "content": "x" * 10}]


def test_tc_drm_32_short_archive_is_unverifiable(make_cfg, tmp_path):
    """TC-DRM-32: an archive shorter than capture_cursor_end is UNVERIFIABLE."""
    from mem0_adapter.dream import transcripts

    cfg = make_cfg()
    directory = Path(cfg.data_dir) / "archive" / cfg.machine_id / "s"
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "events.jsonl").write_bytes(b"{}\n")
    result = transcripts.slice_for_memory(
        cfg, {"memory_id": "m1", "session_id": "s", "archive_path": str(directory),
              "capture_cursor_start": 0, "capture_cursor_end": 100,
              "capture_span_sha256": "x", "event_range_start": 0, "event_range_end": 1},
        run_tmp=tmp_path, tail_chars=3000,
    )
    assert isinstance(result, transcripts.Unverifiable)
    assert result.reason == "short-archive"
