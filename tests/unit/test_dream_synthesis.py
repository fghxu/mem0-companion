"""TC-DRM-37..40 for consolidation, synthesis, procedures and size control."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
for _p in (ROOT / "adapter", ROOT / "adapter" / "core"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))


def _memory(mid, text, *, session="s1", entities=None, **meta):
    return {"id": mid, "memory": text, "metadata": {
        "user_id": "test-user", "session_id": session, "project_id": "p", **meta,
    }, "entities": entities or []}


def test_tc_drm_37_merge_dropping_backtick_command_is_rejected(make_cfg):
    """TC-DRM-37 (DRM-5.2-5.3): a merge must preserve backticked commands."""
    from mem0_adapter.dream import validator

    sources = [_memory("a", "Run `pytest tests/unit` now", entities=["pytest tests/unit"])]
    result = validator.validate_merge(make_cfg(), "Run the tests now", sources)
    assert result["status"] == "REJECTED"
    assert result["reject_rule"] == 6


def test_tc_drm_37_merge_shorter_than_25_percent_is_rejected(make_cfg):
    """TC-DRM-37: compression below 25 percent of the longest source is rejected."""
    from mem0_adapter.dream import validator

    sources = [_memory("a", "x" * 400, entities=["x"])]
    result = validator.validate_merge(make_cfg(), "x" * 50, sources)
    assert result["status"] == "REJECTED"
    assert result["reject_rule"] == 7


def test_tc_drm_37_sources_with_three_entities_stay_active(make_cfg):
    """TC-DRM-37 (DRM-5.2): sources with 3+ entities are not archive-eligible."""
    from mem0_adapter.dream import consolidator

    sources = [_memory("a", "one two three", entities=["one", "two", "three"])]
    result = consolidator.archive_eligible_sources(sources)
    assert result == []


def test_tc_drm_38_synthesis_requires_three_parents_from_two_sessions(make_cfg):
    """TC-DRM-38 (DRM-5.4): synthesis needs 3 parents from 2 sessions."""
    from mem0_adapter.dream import reflector

    parents = [
        _memory("a", "fact a", session="s1"), _memory("b", "fact b", session="s1"),
        _memory("c", "fact c", session="s2"),
    ]
    assert reflector.synthesis_eligible(parents, make_cfg()) is True
    assert reflector.synthesis_eligible(parents[:2], make_cfg()) is False
    assert reflector.synthesis_eligible(
        [_memory("a", "a", session="s1"), _memory("b", "b", session="s1"),
         _memory("c", "c", session="s1")], make_cfg()) is False


def test_tc_drm_38_dream_artifact_parent_is_rejected(make_cfg):
    """TC-DRM-38 (DRM-3.6): Dream artifacts cannot be synthesis parents."""
    from mem0_adapter.dream import validator

    proposal = {"proposal_id": "p", "action_type": "SYNTHESIS", "parents": ["dream-1"]}
    result = validator.validate_proposal(
        make_cfg(), proposal,
        snapshot={"points": {"dream-1": _memory("dream-1", "artifact", origin="dream")}},
    )
    assert result["status"] == "REJECTED"
    assert result["reject_rule"] == 4


def test_tc_drm_38_refresh_keeps_artifact_id(make_cfg):
    """TC-DRM-38: a synthesis refresh keeps the existing artifact id."""
    from mem0_adapter.dream import reflector

    proposal = {"update_artifact_id": "existing-id", "text": "new synthesis"}
    assert reflector.target_artifact_id(proposal) == "existing-id"


def test_tc_drm_39_unverified_procedure_stays_in_proposals_only(make_cfg):
    """TC-DRM-39 (DRM-5.5): an unverified procedure is rejected, never inserted."""
    from mem0_adapter.dream import reflector

    result = reflector.procedure_artifact(
        make_cfg(), {"title": "Fix", "steps": ["run it"], "how_verified": None}
    )
    assert result is None


def test_tc_drm_39_verified_procedure_lists_traps(make_cfg):
    """TC-DRM-39: a verified procedure includes traps and verification evidence."""
    from mem0_adapter.dream import reflector

    artifact = reflector.procedure_artifact(
        make_cfg(), {"title": "Fix", "steps": ["run it"],
                     "how_verified": {"kind": "transcript", "quote": "works now"},
                     "traps": ["Do not delete the lock"]},
    )
    assert artifact is not None
    assert "Traps:" in artifact
    assert "Verified:" in artifact
    assert "works now" in artifact


def test_tc_drm_40_antiborges_rejects_lowest_confidence_first(make_cfg):
    """TC-DRM-40 (DRM-5.6): excess insert proposals are rejected deterministically."""
    from mem0_adapter.dream import validator

    proposals = [
        {"proposal_id": "b", "action_type": "INSERT", "confidence": 0.8, "text": "x" * 5000},
        {"proposal_id": "a", "action_type": "INSERT", "confidence": 0.7, "text": "y" * 5000},
    ]
    rejected = validator.enforce_antiborges(
        make_cfg(config_json={"dream": {"max_dream_to_atomic_char_ratio": 0.0}}),
        proposals, active_atomic_chars=100, active_artifact_chars=0,
    )
    assert [item["proposal_id"] for item in rejected] == ["a", "b"]
