"""TC-DRM-47..49 for MCP lineage, update guards and delete cascade."""
from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from conftest import FakeMemory, FakeQdrantRest, md5

ROOT = Path(__file__).resolve().parents[2]
for _p in (ROOT / "adapter", ROOT / "adapter" / "core"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))


class Ctx:
    def __init__(self, cfg, registry):
        self.cfg = cfg
        self.registry = registry
        self.machine_id = cfg.machine_id
        self._ledger = None

    @property
    def ledger(self):
        if self._ledger is None:
            from mem0_adapter import ledger
            self._ledger = ledger.open_ledger(self.cfg)
        return self._ledger

    def repo_for(self, cwd):
        return None

    def close(self):
        if self._ledger is not None:
            self._ledger.close()
        self.registry.close()


def _ctx(make_cfg):
    from mem0_adapter.provenance import open_registry

    cfg = make_cfg()
    return Ctx(cfg, open_registry(cfg))


def _seed_run(ctx, run_id="dream-run"):
    con = ctx.ledger.con
    con.execute(
        "INSERT INTO dream_runs(run_id,user_id,trigger,mode,pipeline_version,prompt_version,status,data_dir,started_at,heartbeat_at) "
        "VALUES(?,?, 'cli','apply','3.0.0','1','COMPLETED',?,?,?)",
        (run_id, ctx.cfg.user_id, str(ctx.cfg.data_dir), "2026-12-25T00:00:00Z", "2026-12-25T00:00:00Z"),
    )
    con.commit()


def _artifact(ctx, memory_id="dream-1", parents=("p1", "p2", "p3")):
    _seed_run(ctx)
    con = ctx.ledger.con
    con.execute(
        "INSERT INTO dream_artifacts(user_id,memory_id,dream_run_id,dream_proposal_id,dream_kind,dream_state,epistemic_status,categories_json,confidence,source_memory_count,source_session_count,first_seen_at,last_seen_at,encounter_count,text_hash,char_count,created_at,updated_at) "
        "VALUES(?,?,?,'p','synthesis','active','inferred','[\"synthesized_knowledge\"]',0.9,3,2,'2026-01-01','2026-01-02',3,'h',10,'2026-01-01','2026-01-01')",
        (ctx.cfg.user_id, memory_id, "dream-run"),
    )
    for parent in parents:
        con.execute(
            "INSERT INTO dream_lineage(user_id,child_memory_id,parent_memory_id,parent_owner_machine_id,parent_session_id,relation,run_id,created_at) "
            "VALUES(?,?,?,?,?,'synthesized_from','dream-run','2026-01-01')",
            (ctx.cfg.user_id, memory_id, parent, ctx.cfg.machine_id, "s-" + parent),
        )
    con.commit()


def test_tc_drm_47_memory_sources_returns_parents_and_tombstoned_state(make_cfg):
    """TC-DRM-47 (DRM-3.7, DRM-3.9): synthesis sources include reopen fields and tombstones."""
    from mem0_adapter import conversation_mcp as mcp

    ctx = _ctx(make_cfg)
    try:
        _artifact(ctx)
        ctx.registry.tombstone("p2", reason="memory_delete", provenance={"session_id": "s-p2", "machine_id": ctx.cfg.machine_id})
        result = mcp.call_memory_sources(ctx, {"memory_id": "dream-1"})
        assert len(result["supporting_sources"]) == 3
        assert {item["parent_state"] for item in result["supporting_sources"]} >= {"unknown", "tombstoned"}
        assert "agent_instruction" not in result or "Stop: no session provenance" not in result["agent_instruction"]
    finally:
        ctx.close()


def test_tc_drm_48_atomic_sources_add_encounters_and_derived_artifacts(make_cfg):
    """TC-DRM-48 (DRM-3.8): atomic sources keep fields and add encounters/artifacts."""
    from mem0_adapter import conversation_mcp as mcp

    ctx = _ctx(make_cfg)
    try:
        _artifact(ctx, parents=("p1",))
        ctx.registry.upsert_session(ctx.cfg.machine_id, "s-p1", {
            "origin": "live", "source_agent": "copilot", "parser": "copilot-events",
            "parser_version": "1", "session_start": "2026-01-01",
        })
        ctx.registry.link_memory("p1", ctx.cfg.machine_id, "s-p1")
        ctx.ledger.add_encounter("p1", ctx.cfg.machine_id, "s-p1", source="capture_dedupe", counted=True)
        result = mcp.call_memory_sources(ctx, {"memory_id": "p1"})
        assert result["memory_id"] == "p1"
        assert "encounters" in result
        assert result["derived_artifacts"]
    finally:
        ctx.close()


def test_tc_drm_49_memory_update_rejects_dream_and_marks_parent_stale(make_cfg):
    """TC-DRM-49 (DRM-10.3): Dream updates are rejected; parent updates mark artifacts stale."""
    from mem0_adapter import conversation_mcp as mcp

    ctx = _ctx(make_cfg)
    try:
        _artifact(ctx, parents=("p1",))
        with pytest.raises(mcp.ToolInputError):
            mcp.call_memory_update(ctx, {"memory_id": "dream-1", "text": "changed"})
        fake = FakeMemory(FakeQdrantRest())
        import mem0_adapter.llm_provider as provider
        original = provider.memory
        provider.memory = lambda cfg=None: fake
        try:
            mcp.call_memory_update(ctx, {"memory_id": "p1", "text": "changed"})
        finally:
            provider.memory = original
        row = ctx.ledger.con.execute(
            "SELECT stale FROM dream_artifacts WHERE memory_id='dream-1'"
        ).fetchone()
        assert row[0] == 1
    finally:
        ctx.close()


def test_tc_drm_49_delete_parent_archives_artifacts_and_rewrites_index(make_cfg):
    """TC-DRM-49 (DRM-10.4, DRM-6.8): parent delete cascades and rewrites citations."""
    from mem0_adapter import conversation_mcp as mcp, orientation

    ctx = _ctx(make_cfg)
    try:
        _artifact(ctx, parents=("p1",))
        path = orientation.index_path(ctx.cfg)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({
            "schema_version": 2, "user_id": ctx.cfg.user_id, "generated_at": "2026-12-25T00:00:00Z",
            "user_profile": [{"text": "cites p1", "citations": ["p1"]}],
            "standing_constraints": [], "active_projects": [],
        }))
        qdrant = FakeQdrantRest()
        qdrant.add_point("dream-1", {"data": "artifact", "hash": md5("artifact"), "origin": "dream"})
        fake = FakeMemory(qdrant)
        import mem0_adapter.llm_provider as provider
        import mem0_adapter.qdrant_rest as qdrant_rest
        original = provider.memory
        original_for_cfg = qdrant_rest.QdrantRest.for_cfg
        provider.memory = lambda cfg=None: fake
        qdrant_rest.QdrantRest.for_cfg = classmethod(lambda cls, cfg: qdrant)
        try:
            result = mcp.call_memory_delete(ctx, {"memory_id": "p1"})
        finally:
            provider.memory = original
            qdrant_rest.QdrantRest.for_cfg = original_for_cfg
        assert result["status"] == "ok"
        assert result["cascade"]["artifacts_archived"] == 1
        assert orientation.load_index(ctx.cfg)["user_profile"] == []
    finally:
        ctx.close()


def test_fix_f5_delete_cascade_reports_failed_artifact_patch(make_cfg, monkeypatch):
    from mem0_adapter import conversation_mcp as mcp, llm_provider, payload_ops

    ctx = _ctx(make_cfg)
    try:
        _artifact(ctx, parents=("p1",))
        fake = FakeMemory(FakeQdrantRest())
        monkeypatch.setattr(llm_provider, "memory", lambda cfg=None: fake)
        monkeypatch.setattr(
            payload_ops, "patch_payload",
            lambda *args, **kwargs: SimpleNamespace(status="error"),
        )
        result = mcp.call_memory_delete(ctx, {"memory_id": "p1"})
        assert result == {
            "status": "error", "retryable": True, "reason": "cascade-incomplete",
            "memory_id": "p1", "deleted": True,
        }
    finally:
        ctx.close()


def test_fix_f5_delete_retry_skips_tombstone_and_reruns_cascade(make_cfg, monkeypatch):
    from mem0_adapter import conversation_mcp as mcp, llm_provider, payload_ops

    ctx = _ctx(make_cfg)
    try:
        _artifact(ctx, parents=("p1",))
        fake = FakeMemory(FakeQdrantRest())
        monkeypatch.setattr(llm_provider, "memory", lambda cfg=None: fake)
        monkeypatch.setattr(
            payload_ops, "patch_payload",
            lambda *args, **kwargs: SimpleNamespace(status="ok"),
        )
        ctx.registry.tombstone("p1", reason="memory_delete")
        result = mcp.call_memory_delete(ctx, {"memory_id": "p1"})
        assert result["status"] == "ok"
        assert fake.delete_calls == []
        assert result["cascade"]["artifacts_archived"] == 1
    finally:
        ctx.close()
