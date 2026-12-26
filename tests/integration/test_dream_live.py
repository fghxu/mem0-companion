"""Live Dream storage tests with fake LLM responses and real Qdrant writes.

OPERATOR: run this file explicitly. The fake LLM only supplies deterministic
Stage 2B/3 responses; embeddings and Qdrant are real. Every test uses a unique
``smoke-test-*`` user and drops its scratch collection during teardown.
"""
from __future__ import annotations

import json
import os
import socket
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
for p in (ROOT / "adapter", ROOT / "adapter" / "core"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from mem0_adapter import ledger, local_swap, payload_ops, recall
from mem0_adapter.config import load_config
from mem0_adapter.dream import DREAM_NAMESPACE, committer, runctl
from mem0_adapter.provenance import open_registry
from mem0_adapter.qdrant_rest import QdrantRest

os.environ.setdefault("MEM0_TELEMETRY", "False")


def _tcp(host, port, timeout=1.0):
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


QDRANT_UP = _tcp("127.0.0.1", 6333)
pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not QDRANT_UP, reason="local Qdrant stack not reachable"),
]


@pytest.fixture
def scope(tmp_path, monkeypatch):
    uid = f"smoke-test-{uuid.uuid4().hex[:12]}"
    collection = f"mem0_smoke_{uuid.uuid4().hex[:12]}"
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "config.json").write_text(json.dumps({
        "shared_dir": str(tmp_path / "shared"),
        "stack_topology": {"collection": collection},
        "dream": {
            "enabled": True, "mode": "apply", "orientation_enabled": False,
            "wiki_enabled": False, "session_cooldown_seconds": 1,
        },
    }), encoding="utf-8")
    cfg = load_config(data_dir=data_dir, env={"MEM0_USER_ID": uid})
    local_swap._inject_stack_path(cfg)
    from mem0 import Memory

    memory = Memory.from_config({
        "vector_store": {"provider": "qdrant", "config": {
            "host": "127.0.0.1", "port": 6333, "collection_name": collection,
            "embedding_model_dims": 384,
        }},
        "embedder": {"provider": "fastembed", "config": {
            "model": "BAAI/bge-small-en-v1.5", "embedding_dims": 384,
        }},
        "llm": {"provider": "ollama", "config": {
            "model": "unused", "ollama_base_url": "http://127.0.0.1:11434",
        }},
        "history_db_path": str(tmp_path / "history.db"),
    })
    monkeypatch.setattr(local_swap, "_MEMORY_SINGLETON", memory)
    client = QdrantRest.for_cfg(cfg)
    yield uid, cfg, client, memory
    try:
        memory.close()
        client.drop()
    except Exception as exc:  # pragma: no cover - best-effort cleanup
        print(f"[test] scratch cleanup failed for {uid}: {exc}", file=sys.stderr)


def _seed(scope, text, *, session_id, session_start, created_at):
    uid, cfg, client, memory = scope
    result = memory.add(
        [{"role": "user", "content": text}], user_id=uid, run_id=session_id,
        infer=False,
        metadata={
            "origin": "live", "session_id": session_id,
            "session_start": session_start, "project_id": "proj-dream",
            "machine": cfg.machine_id, "parser_version": "1",
        },
    )
    memory_id = str(result["results"][0]["id"])
    registry = open_registry(cfg)
    try:
        registry.upsert_session(cfg.machine_id, session_id, {
            "origin": "live", "source_agent": "vscode-copilot", "host": "vscode",
            "parser": "copilot-events", "parser_version": "1",
            "project_id": "proj-dream", "session_start": session_start,
        })
        registry.link_memory(memory_id, cfg.machine_id, session_id, event_range=[0, 1])
        registry.con.execute(
            "UPDATE memories SET created_at=?, updated_at=? WHERE memory_id=?",
            (created_at, created_at, memory_id),
        )
        registry.con.execute(
            "UPDATE sessions SET session_start=?, updated_at=? WHERE machine_id=? AND session_id=?",
            (session_start, created_at, cfg.machine_id, session_id),
        )
        registry.con.commit()
    finally:
        registry.close()
    payload = payload_ops.get_points(cfg, [memory_id])[memory_id]
    payload.update({
        "origin": "live", "session_id": session_id, "session_start": session_start,
        "created_at": created_at, "updated_at": created_at,
        "first_seen_at": session_start, "last_seen_at": session_start,
        "encounter_count": 1, "archived": False, "dream_state": "active", "rev": 0,
    })
    client.set_payload(payload, [memory_id], wait=True)
    return memory_id


def _mark_examined(scope, memory_ids):
    """Keep Stage 2B verification out of these storage-focused scenarios."""
    _uid, cfg, _client, _memory = scope
    led = ledger.open_ledger(cfg)
    try:
        for memory_id in memory_ids:
            payload = payload_ops.get_points(cfg, [memory_id])[memory_id]
            led.upsert_state(
                memory_id, kind="atomic", archived=0, dream_state="active",
                epistemic_status="user_asserted", encounter_count=1,
                last_dreamed_hash=payload.get("hash"),
            )
        led.con.execute(
            "INSERT OR REPLACE INTO dream_checkpoints"
            "(user_id,pipeline_version,watermark_at,total_runs) VALUES(?,?,?,0)",
            (cfg.user_id, "3.0.0", "2999-01-01T00:00:00Z"),
        )
        led.con.commit()
    finally:
        led.close()


def _set_dense_vector(client, memory_id, first, second, sparse):
    record = client.retrieve([memory_id], with_vector=True)[0]
    payload = record.get("payload") or {}
    vector = [0.0] * 384
    vector[0], vector[1] = first, second
    client.upsert([{
        "id": memory_id,
        "vector": {"": vector, "bm25": sparse},
        "payload": payload,
    }])


def _payloads(client, ids):
    return {
        str(record["id"]): record.get("payload") or {}
        for record in client.retrieve(ids, with_vector=False)
    }


def test_dream_live_plan_changes_no_points(scope):
    _uid, cfg, client, _memory = scope
    text = "The repository uses pnpm as the package manager."
    old_id = _seed(
        scope, text, session_id="smoke-plan-old", session_start="2026-12-01T00:00:00Z",
        created_at="2026-12-01T00:00:00Z",
    )
    new_id = _seed(
        scope, text, session_id="smoke-plan-new", session_start="2026-12-02T00:00:00Z",
        created_at="2026-12-02T00:00:00Z",
    )
    _mark_examined(scope, [old_id, new_id])
    before = _payloads(client, [old_id, new_id])

    result = runctl.run(cfg, force=True, mode="plan", no_llm=True, stages="2A")

    assert result["status"] == "PLANNED"
    assert _payloads(client, [old_id, new_id]) == before


def test_dream_live_apply_archives_newer_duplicate_and_journals(scope):
    _uid, cfg, client, _memory = scope
    text = "The repository uses pnpm as the package manager."
    old_id = _seed(
        scope, text, session_id="smoke-apply-old", session_start="2026-12-01T00:00:00Z",
        created_at="2026-12-01T00:00:00Z",
    )
    new_id = _seed(
        scope, text, session_id="smoke-apply-new", session_start="2026-12-02T00:00:00Z",
        created_at="2026-12-02T00:00:00Z",
    )
    _mark_examined(scope, [old_id, new_id])

    result = runctl.run(cfg, force=True, mode="apply", no_llm=True, stages="2A")

    assert result["status"] == "COMPLETED", result
    points = _payloads(client, [old_id, new_id])
    assert points[new_id]["archived"] is True
    assert points[new_id]["dream_state"] == "deduped"
    assert points[new_id]["superseded_by"] == old_id
    assert points[old_id]["archived"] is not True
    led = ledger.open_ledger(cfg)
    try:
        rows = led.con.execute(
            "SELECT status FROM dream_journal WHERE run_id=?", (result["run_id"],),
        ).fetchall()
        assert rows and {row[0] for row in rows} == {"APPLIED"}
    finally:
        led.close()


class _HybridEmbedding:
    def __init__(self, memory, searcher):
        self.memory = memory
        self.searcher = searcher

    def embed(self, text, action="add"):
        dense = self.memory.embedding_model.embed(text, action)
        return {"": dense, "bm25": self.searcher._embed_sparse(text)}


def _fake_llm_factory(old_id, new_id, merged_text):
    from mem0_adapter.dream import models as dream_models

    class Client:
        def call(self, model, **_kwargs):
            if model is dream_models.ClusterTriage:
                parsed = dream_models.ClusterTriage(findings=[dream_models.ClusterFinding(
                    type="SEMANTIC_DUP", member_ids=[old_id, new_id], winner_id=old_id,
                    confidence=0.9, rationale="The records describe the same build choice.",
                )])
            elif model is dream_models.ConsolidationProposal:
                parsed = dream_models.ConsolidationProposal(
                    outcome="MERGE", source_ids=[old_id, new_id], text=merged_text,
                    archive_ids=[new_id], categories=["project_knowledge"], tags=[],
                )
            else:
                raise AssertionError(f"unexpected Dream model: {model}")
            return parsed, parsed.model_dump()

    return lambda _tier: Client()


def test_dream_live_merge_inserts_hybrid_point_and_rollback_restores(scope):
    _uid, cfg, client, memory = scope
    old_text = "The build uses pnpm workspaces across all packages."
    new_text = "The repository uses pnpm for package management."
    merged_text = "The repository uses pnpm for package management."
    old_id = _seed(
        scope, old_text, session_id="smoke-merge-old", session_start="2026-12-01T00:00:00Z",
        created_at="2026-12-01T00:00:00Z",
    )
    new_id = _seed(
        scope, new_text, session_id="smoke-merge-new", session_start="2026-12-02T00:00:00Z",
        created_at="2026-12-02T00:00:00Z",
    )
    # A cosine of 0.90 puts the pair in Stage 2B triage without Stage 2A dedupe.
    searcher = recall.Searcher(topology=recall.load_topology(cfg))
    searcher.warm()
    _set_dense_vector(client, old_id, 1.0, 0.0, searcher._embed_sparse(old_text))
    _set_dense_vector(
        client, new_id, 0.9, (1.0 - 0.9 ** 2) ** 0.5, searcher._embed_sparse(new_text),
    )
    _mark_examined(scope, [old_id, new_id])
    memory_factory = lambda: SimpleNamespace(
        embedding_model=_HybridEmbedding(memory, searcher),
    )

    result = runctl.run(
        cfg, force=True, mode="apply", stages="2B,3",
        llm_factory=_fake_llm_factory(old_id, new_id, merged_text),
        memory_factory=memory_factory,
    )

    assert result["status"] == "COMPLETED", result
    consolidation = next(
        proposal for proposal in result["proposals"]
        if proposal["action_type"] == "CONSOLIDATION"
    )
    dream_id = str(uuid.uuid5(DREAM_NAMESPACE, consolidation["proposal_id"]))
    assert dream_id == consolidation["target_memory_id"]
    record = client.retrieve([dream_id], with_vector=True)[0]
    assert record["payload"]["origin"] == "dream"
    vectors = record.get("vector") or {}
    assert isinstance(vectors, dict) and vectors.get("") and vectors.get("bm25")
    assert vectors["bm25"].get("indices") and vectors["bm25"].get("values")
    assert _payloads(client, [new_id])[new_id]["archived"] is True
    found = searcher.search(merged_text, filters={"user_id": cfg.user_id}, limit=10, threshold=0.0)
    assert dream_id in {str(item["id"]) for item in found}

    led = ledger.open_ledger(cfg)
    try:
        rolled = committer.rollback_run(cfg, led, result["run_id"])
        assert rolled["status"] == "ROLLED_BACK", rolled
    finally:
        led.close()
    restored = _payloads(client, [new_id])[new_id]
    assert restored["archived"] is False
    assert restored["dream_state"] == "active"
    assert restored.get("superseded_by") is None
    assert _payloads(client, [dream_id])[dream_id]["dream_state"] == "rolled_back"
