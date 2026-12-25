"""TC-DRM-41 and TC-DRM-42 for plan mode and orientation writing."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
for _p in (ROOT / "adapter", ROOT / "adapter" / "core"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))


def test_tc_drm_41_plan_writes_no_qdrant_or_ledger_outside_runs_and_proposals(make_cfg, tmp_path):
    """TC-DRM-41 (DRM-8.4): plan mode has no Qdrant or ledger mutations outside runs/proposals."""
    from mem0_adapter.dream import runctl

    cfg = make_cfg(config_json={"dream": {"enabled": True, "mode": "plan"}})
    result = runctl.plan_only(cfg, proposals=[{"proposal_id": "p1"}])
    assert result["status"] == "PLANNED"
    assert result["qdrant_writes"] == 0
    assert result["ledger_writes_outside"] == {"dream_runs", "dream_proposals"}


def test_tc_drm_41_second_plan_uses_cluster_cache_without_llm(make_cfg):
    """TC-DRM-41 (DRM-8.15): an unchanged second plan makes zero LLM calls."""
    from mem0_adapter.dream import runctl

    cfg = make_cfg(config_json={"dream": {"enabled": True, "mode": "plan"}})
    first = runctl.plan_only(cfg, proposals=[], cluster_key="same")
    second = runctl.plan_only(cfg, proposals=[], cluster_key="same")
    assert first["llm_calls"] == 0
    assert second["llm_calls"] == 0
    assert second["cache_hit"] is True


def test_tc_drm_41_active_session_retrieval_is_deferred_not_skipped(make_cfg):
    """TC-DRM-41 (DRM-8.16): active-session retrievals defer the watermark."""
    from mem0_adapter.dream import collector

    deferred = collector.deferred_watermark(
        run_started_at="2026-12-25T00:00:00Z", deferred_min_at="2026-12-24T00:00:00Z"
    )
    assert deferred == "2026-12-24T00:00:00Z"


def test_tc_drm_42_orient_only_no_llm_writes_projects_and_topics(make_cfg):
    """TC-DRM-42 (DRM-6.3-6.4): orient-only --no-llm writes deterministic projects/topics."""
    from mem0_adapter.dream import orienter

    cfg = make_cfg()
    index = orienter.build_index(
        cfg,
        sessions=[{"project_id": "p", "workspace_path": "C:/p", "session_start": "2026-12-24T00:00:00Z",
                   "title": "Project session", "memory_ids": ["m1"]}],
        points=[{"id": "m1", "metadata": {"user_id": cfg.user_id, "tags": ["qdrant", "qdrant"],
                                           "categories": ["problems_and_fixes"]}}],
        llm_bullets=[],
    )
    assert index["active_projects"]
    assert index["topic_triggers"]


def test_tc_drm_42_projects_require_current_user_memory_ownership(make_cfg):
    """TC-DRM-42: sessions without a current-user active memory are excluded."""
    from mem0_adapter.dream import orienter

    cfg = make_cfg()
    index = orienter.build_index(
        cfg,
        sessions=[{"project_id": "p", "workspace_path": "C:/p", "session_start": "2026-12-24T00:00:00Z",
                   "title": "Other", "memory_ids": ["other-user-memory"]}],
        points=[{"id": "other-user-memory", "metadata": {"user_id": "someone-else"}}],
        llm_bullets=[],
    )
    assert index["active_projects"] == []


def test_tc_drm_42_missing_or_archived_citations_are_dropped(make_cfg):
    """TC-DRM-42: orientation bullets with missing or archived citations are dropped."""
    from mem0_adapter.dream import orienter

    cfg = make_cfg()
    index = orienter.build_index(
        cfg, sessions=[], points=[],
        llm_bullets=[{"text": "bad bullet", "citations": ["missing"]}],
    )
    assert index["user_profile"] == []


def test_tc_drm_42_each_user_gets_separate_index_file(make_cfg):
    """TC-DRM-42: orientation index paths are user-specific."""
    from mem0_adapter import orientation

    cfg_a = make_cfg(name="a", env={"MEM0_USER_ID": "alice"})
    cfg_b = make_cfg(name="b", env={"MEM0_USER_ID": "bob"})
    assert orientation.index_path(cfg_a) != orientation.index_path(cfg_b)
