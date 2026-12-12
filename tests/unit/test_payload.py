"""F1 unit tests (FIX-DESIGN 2026-12-11): payload canonicalization.

Covers the SMOKE-TESTS S111/S112/S106/S107/S108/S109 logic at unit level:
map completeness, idempotence, snake-wins, empty-fill, unknown-key preservation,
non-dict tolerance. The dispatcher-boundary behaviour lives in test_dispatcher.py.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
for p in (ROOT / "adapter", ROOT / "adapter" / "core"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from mem0_adapter.payload import CAMEL_TO_SNAKE, canonicalize


def test_map_covers_observed_copilot_keys():
    # Every key observed in logs/hooks.jsonl on the target PC must be mapped.
    for key in ("sessionId", "transcriptPath", "stopReason", "initialPrompt",
                "lastAssistantMessage", "hookEventName"):
        assert key in CAMEL_TO_SNAKE


def test_canonicalize_adds_snake_aliases():
    out = canonicalize({"sessionId": "abc", "transcriptPath": "t.jsonl",
                        "stopReason": "end_turn"})
    assert out["session_id"] == "abc"
    assert out["transcript_path"] == "t.jsonl"
    assert out["stop_reason"] == "end_turn"
    # original camelCase keys stay (log fidelity)
    assert out["sessionId"] == "abc"


def test_canonicalize_is_idempotent():
    p = {"sessionId": "abc", "prompt": "hi"}
    once = canonicalize(p)
    twice = canonicalize(once)
    assert twice == once


def test_existing_nonempty_snake_wins():
    out = canonicalize({"sessionId": "camel", "session_id": "snake"})
    assert out["session_id"] == "snake"


@pytest.mark.parametrize("empty", ["", None])
def test_empty_snake_is_filled_from_camel(empty):
    out = canonicalize({"sessionId": "camel", "session_id": empty,
                        "transcriptPath": "tp", "transcript_path": empty})
    assert out["session_id"] == "camel"
    assert out["transcript_path"] == "tp"


def test_unknown_keys_preserved_verbatim():
    nested = {"a": [1, {"b": 2}]}
    out = canonicalize({"weirdKey": nested, "prompt": "p"})
    assert out["weirdKey"] is nested
    assert out["prompt"] == "p"


def test_input_payload_not_mutated():
    p = {"sessionId": "abc"}
    canonicalize(p)
    assert p == {"sessionId": "abc"}


@pytest.mark.parametrize("bad", [[], "str", 5, None, {"nested": {}}])
def test_non_dict_or_unmapped_payload_tolerated(bad):
    out = canonicalize(bad)
    assert isinstance(out, dict)
    if isinstance(bad, dict):
        assert out == bad
    else:
        assert out == {}


def test_non_string_values_copied_not_stringified():
    for value in (0, True, [], {}, 12.5):
        out = canonicalize({"sessionId": value})
        assert out["session_id"] == value or (out["session_id"] is value)
