"""TC-HAR-02/06/07 — harness parser and archive integration.

These use synthetic transcript fixtures, not a real host. Actual-host
acceptance remains manual (tests/acceptance/ACTUAL-HOST-CHECKLIST.md).
"""
from __future__ import annotations

from pathlib import Path

import pytest

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


def test_har_02_claude_code_transcript_parses():
    from mem0_adapter import parsers

    parsed = parsers.get_parser("claude-code-jsonl").parse(
        FIXTURES / "transcripts" / "claude_code_sample.jsonl"
    )
    assert parsed.host == "claude-code"
    kinds = [record.kind for record in parsed.records]
    assert "user" in kinds and "assistant" in kinds
    user_text = " ".join(
        str(record.data.get("content") or "")
        for record in parsed.records
        if record.kind == "user"
    )
    assistant_text = " ".join(
        str(record.data.get("content") or "")
        for record in parsed.records
        if record.kind == "assistant"
    )
    assert "exponential backoff" in user_text
    assert "five seconds" in assistant_text


def test_har_03_codex_transcript_path_parses():
    from mem0_adapter import parsers

    parsed = parsers.get_parser("codex-jsonl").parse(
        FIXTURES / "transcripts" / "codex_jsonl_sample.jsonl"
    )
    assert parsed.host == "codex"
    assert parsed.provenance_quality == "full"
    text = " ".join(str(record.data.get("content") or "") for record in parsed.records)
    assert "exponential backoff" in text


def test_har_07_codex_message_only_fallback():
    import json

    from mem0_adapter.parsers import codex

    payload = json.loads(
        (FIXTURES / "transcripts" / "codex_message_only.json").read_text(
            encoding="utf-8"
        )
    )
    parsed = codex.parse_message_only(payload)
    assert parsed.host == "codex"
    assert parsed.provenance_quality == "message-only"
    # The fixture has no transcript_messages; parsing must not require it.
    text = " ".join(str(record.data.get("content") or "") for record in parsed.records)
    assert "exponential backoff" in text


def test_har_06_archive_viewer_renders_claude_code():
    from mem0_adapter import viewer

    markdown = viewer.render_claude_code(
        FIXTURES / "transcripts" / "claude_code_sample.jsonl"
    )
    assert "exponential backoff" in markdown
    assert "five seconds" in markdown
