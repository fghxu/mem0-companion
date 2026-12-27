"""Live reinforcement against Qdrant with an isolated scratch user.

OPERATOR: run this file explicitly. It uses the real Mem0 stack and fastembed;
no LLM extraction is requested because memories are seeded with ``infer=False``.
"""
from __future__ import annotations

import json
import os
import socket
import sys
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
for p in (ROOT / "adapter", ROOT / "adapter" / "core"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from mem0_adapter import local_swap, payload_ops, recall, reinforce
from mem0_adapter.config import load_config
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
    pytest.importorskip("mem0")
    pytest.importorskip("fastembed")
    uid = f"smoke-test-{uuid.uuid4().hex[:12]}"
    collection = f"mem0_smoke_{uuid.uuid4().hex[:12]}"
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "config.json").write_text(json.dumps({
        "shared_dir": str(tmp_path / "shared"),
        "stack_topology": {"collection": collection},
        "reinforce": {"enabled": True, "cosine": 0.90, "scope": "user"},
    }), encoding="utf-8")
    cfg = load_config(data_dir=data_dir, env={"MEM0_USER_ID": uid})
    local_swap._inject_stack_path(cfg)
    from mem0 import Memory

    memory = None
    client = QdrantRest.for_cfg(cfg)
    try:
        memory = Memory.from_config({
            "vector_store": {"provider": "qdrant", "config": {
                "host": "127.0.0.1", "port": 6333, "collection_name": collection,
                "embedding_model_dims": 384,
            }},
            "embedder": {"provider": "fastembed", "config": {
                "model": "BAAI/bge-small-en-v1.5", "embedding_dims": 384,
            }},
            "llm": {"provider": "openai", "config": {
                "model": "unused", "api_key": "dummy",
                "openai_base_url": "http://127.0.0.1:9/v1",
            }},
            "history_db_path": str(tmp_path / "history.db"),
        })
        monkeypatch.setattr(local_swap, "_MEMORY_SINGLETON", memory)
        yield uid, cfg, client, memory
    finally:
        try:
            if memory is not None:
                memory.close()
        finally:
            client.drop()


def _seed(scope, text, *, session_id, session_start, created_at):
    uid, cfg, client, memory = scope
    result = memory.add(
        [{"role": "user", "content": text}], user_id=uid, run_id=session_id,
        infer=False,
        metadata={
            "origin": "live", "session_id": session_id,
            "session_start": session_start, "project_id": "proj-live",
            "machine": cfg.machine_id, "parser_version": "1",
        },
    )
    memory_id = str(result["results"][0]["id"])
    registry = open_registry(cfg)
    try:
        registry.upsert_session(cfg.machine_id, session_id, {
            "origin": "live", "source_agent": "vscode-copilot", "host": "vscode",
            "parser": "copilot-events", "parser_version": "1",
            "project_id": "proj-live", "session_start": session_start,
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
    client.set_payload({
        "origin": "live", "session_id": session_id, "session_start": session_start,
        "created_at": created_at, "updated_at": created_at,
        "first_seen_at": session_start, "last_seen_at": session_start,
        "encounter_count": 1, "archived": False, "dream_state": "active", "rev": 0,
    }, [memory_id], wait=True)
    return memory_id


def test_reinforce_live_archives_duplicate_and_refreshes_survivor(scope):
    uid, cfg, client, _memory = scope
    text = "The repository uses pnpm as the package manager."
    old_id = _seed(
        scope, text, session_id="smoke-old", session_start="2026-01-01T00:00:00Z",
        created_at="2026-01-01T00:00:00Z",
    )
    new_id = _seed(
        scope, text, session_id="smoke-new", session_start="2026-02-01T00:00:00Z",
        created_at="2026-02-01T00:00:00Z",
    )
    before = payload_ops.get_points(cfg, [old_id])[old_id]
    searcher = recall.Searcher(topology=recall.load_topology(cfg))
    result = reinforce.run_pass(
        cfg, new_memories=[{"id": new_id, "text": text}],
        session_id="smoke-new", machine_id=cfg.machine_id,
        session_start="2026-02-01T00:00:00Z", messages=[{"role": "user", "content": text}],
        store=None, repo=None, searcher=searcher,
    )
    assert result["reinforced"] == 1
    assert result["archived_ids"] == [new_id]

    survivor = payload_ops.get_points(cfg, [old_id])[old_id]
    assert survivor["encounter_count"] == 2
    assert survivor["last_seen_at"] != before["last_seen_at"]
    assert survivor["rev"] == 1
    duplicate = payload_ops.get_points(cfg, [new_id])[new_id]
    assert duplicate["archived"] is True
    assert duplicate["dream_state"] == "deduped"
    assert duplicate["superseded_by"] == old_id

    found = searcher.search(text, filters={"user_id": uid}, limit=10, threshold=0.0)
    assert new_id not in {str(item["id"]) for item in found}
    assert client.retrieve([new_id], with_vector=False)
