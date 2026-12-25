"""TC-DRM-53 for lineage-aware recall evaluation."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
for _p in (ROOT / "adapter", ROOT / "adapter" / "core"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))


def test_tc_drm_53_synthesis_hit_credits_parent_session(make_cfg):
    """TC-DRM-53 (DRM-11.1): a synthesis hit credits its parent's expected session."""
    from mem0_adapter import eval as eval_mod

    question = {
        "id": "q1", "question": "question", "expected_keywords": ["fact"],
        "expected_session_id": "parent-session", "project": "p", "scenario": "s",
    }
    retrieved = [{
        "id": "dream-1", "memory": "fact", "metadata": {"origin": "dream"},
        "source_memory_ids": ["parent-1"],
    }]
    lineage = {"dream-1": [{"parent_memory_id": "parent-1", "parent_session_id": "parent-session"}]}
    score = eval_mod.score_answer(question, retrieved, lineage_resolver=lambda memory_id: lineage.get(memory_id, []))
    assert score["session_id_hit"] == 1.0
    assert score["recall@1"] == 1.0


def test_tc_drm_53_existing_metrics_unchanged_without_lineage(make_cfg):
    """TC-DRM-53: existing metrics remain unchanged when no lineage resolver is supplied."""
    from mem0_adapter import eval as eval_mod

    question = {
        "id": "q1", "question": "question", "expected_keywords": ["fact"],
        "expected_session_id": "parent-session", "project": "p", "scenario": "s",
    }
    score = eval_mod.score_answer(question, [{"memory": "fact", "session_id": "other"}])
    assert score["session_id_hit"] == 0.0
    assert score["keyword_hit_rate"] == 1.0
