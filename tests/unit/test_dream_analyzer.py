"""TC-DRM-33..36 for deterministic analysis and validation (DRM-4.3-4.7)."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
for _p in (ROOT / "adapter", ROOT / "adapter" / "core"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))


def _memory(mid="m1", text="Use port 6333", **meta):
    return {"id": mid, "memory": text, "metadata": {"user_id": "test-user", **meta}}


def test_tc_drm_33_nonzero_exit_without_later_fix_quarantines(make_cfg):
    """TC-DRM-33 (DRM-4.3-4.4): a failed fix with no later success yields quarantine."""
    from mem0_adapter.dream import analyzer

    proposals = analyzer.verdict_to_proposals(
        "CONTRADICTED_NO_FIX", _memory(), evidence_quote="exit code 2",
        cfg=make_cfg(), slice_text="fixed by X\nexit code 2",
    )
    assert any(p["action_type"] == "QUARANTINE" for p in proposals)


def test_tc_drm_34_contradiction_with_later_fix_creates_correction(make_cfg):
    """TC-DRM-34 (DRM-4.4): a contradicted claim with a later fix creates a correction."""
    from mem0_adapter.dream import analyzer

    proposals = analyzer.verdict_to_proposals(
        "CONTRADICTED_CORRECTABLE", _memory(), evidence_quote="not working",
        cfg=make_cfg(), slice_text="not working\nfixed by deleting the lock\nworks now",
        corrected_text="Delete the stale lock file.",
    )
    assert any(p["action_type"] == "CORRECTION" for p in proposals)
    assert any(p["action_type"] == "SUPERSEDE" for p in proposals)


def test_tc_drm_35_evidence_quote_outside_slice_is_rejected(make_cfg):
    """TC-DRM-35 (DRM-4.3, DRM-8.4): Stage 9 rejects quotes outside the delivered slice."""
    from mem0_adapter.dream import validator

    proposal = {"proposal_id": "p1", "action_type": "VERIFY", "evidence_quote": "not present"}
    result = validator.validate_proposal(
        make_cfg(), proposal, snapshot={"points": {"m1": _memory()}}, slice_text="actual evidence"
    )
    assert result["status"] == "REJECTED"
    assert result["reject_rule"] == 5


def test_drm_4_3_evidence_quote_matching_json_escaped_tool_args_is_accepted(make_cfg):
    """Plain quotes from model output match JSON-escaped quotes in transcript tool args."""
    from mem0_adapter.dream import validator

    quote = 'rg -n "foo" README.md'
    proposal = {
        "proposal_id": "p1",
        "action_type": "VERIFY",
        "evidence_quote": quote,
        "evidence_required": True,
    }
    result = validator.validate_proposal(
        make_cfg(),
        proposal,
        snapshot={"points": {"m1": _memory()}},
        slice_text=(
            '[1] ASSISTANT: [tool shell] args: '
            '{"command": "rg -n \\"foo\\" README.md"} -> exit code 0'
        ),
    )
    assert result["status"] == "VALIDATED"


def test_drm_4_6_escaped_quote_from_truncated_tool_line_is_rejected(make_cfg):
    """JSON-escaped quote matching must still reject evidence from a truncated line."""
    from mem0_adapter.dream import validator

    proposal = {
        "proposal_id": "p1",
        "action_type": "VERIFY",
        "evidence_quote": 'rg -n "foo"',
        "evidence_required": True,
    }
    result = validator.validate_proposal(
        make_cfg(),
        proposal,
        snapshot={"points": {"m1": _memory()}},
        slice_text=(
            '[1] ASSISTANT: [tool shell] args: '
            '{"command": "rg -n \\"foo\\""} [truncated 20 chars]'
        ),
        truncated_tool_lines={1},
    )
    assert result["status"] == "REJECTED"
    assert result["reject_reason"] == "truncated-evidence"


def test_drm_4_6_truncated_line_uses_rendered_message_index(make_cfg):
    from mem0_adapter.dream import validator

    proposal = {"proposal_id": "p1", "action_type": "VERIFY", "evidence_quote": "passed"}
    result = validator.validate_proposal(
        make_cfg(), proposal, snapshot={"points": {"m1": _memory()}},
        slice_text="[0] USER: passed\n[7] TOOL: passed [truncated 20 chars]",
        truncated_tool_lines={7},
    )
    assert result["status"] == "REJECTED"
    assert result["reject_reason"] == "truncated-evidence"


def test_tc_drm_36_user_asserted_memories_are_immune(make_cfg):
    """TC-DRM-36 (DRM-4.5, DRM-5.1): memory_add and verbatim memories are never archived."""
    from mem0_adapter.dream import validator

    for meta in ({"memory_source": "memory_add"}, {"verbatim": True}):
        proposal = {"proposal_id": "p1", "action_type": "QUARANTINE", "target_memory_id": "m1"}
        result = validator.validate_proposal(
            make_cfg(), proposal, snapshot={"points": {"m1": _memory(**meta)}}, slice_text="evidence"
        )
        assert result["status"] == "REJECTED"
        assert result["reject_rule"] == 6


def test_drm_4_6_truncated_failure_part_cannot_verify_success(make_cfg):
    """DRM-4.6: a truncated failure-relevant tool line cannot prove success."""
    from mem0_adapter.dream import validator

    proposal = {"proposal_id": "p1", "action_type": "VERIFY", "evidence_quote": "passed"}
    result = validator.validate_proposal(
        make_cfg(), proposal, snapshot={"points": {"m1": _memory()}},
        slice_text="[1] tool: passed [truncated 20 chars]", truncated_tool_lines={1},
    )
    assert result["status"] == "REJECTED"
