"""Backfill live integration (DESIGN §15). TC-BKF-05, 06.

Real Qdrant + fastembed (memories added with ``infer=False`` so the LLM endpoint is not
needed). Verifies a backfilled session lands in the store with ``origin=backfill`` and
that recency ranking (session_start, ADR-011) puts a recent live memory above an old
backfilled one. Scratch scope only, deleted on teardown.
"""
from __future__ import annotations

import json
import socket
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
for p in (ROOT / "adapter", ROOT / "adapter" / "core"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import mem0_adapter.local_swap as swp
from mem0_adapter import backfill
from mem0_adapter.config import load_config
from mem0_adapter.provenance import open_registry


def _tcp(host, port, timeout=1.0):
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


QDRANT_UP = _tcp("127.0.0.1", 6333)
pytestmark = pytest.mark.skipif(not QDRANT_UP, reason="local Qdrant stack not reachable")


@pytest.fixture
def scope():
    uid = f"smoke-test-{uuid.uuid4().hex[:12]}"
    yield uid
    try:
        swp.memory().delete_all(user_id=uid)
    except Exception as exc:  # pragma: no cover
        print(f"[test] cleanup failed {uid}: {exc}", file=sys.stderr)


def _copilot_dir(root: Path, sid: str, start: str, content: str) -> Path:
    d = root / sid
    d.mkdir(parents=True, exist_ok=True)
    evs = [
        {"type": "session.start", "timestamp": start,
         "data": {"sessionId": sid, "startTime": start, "selectedModel": "gpt",
                  "producer": "vscode-copilot-migration", "context": {"cwd": "C:/proj"}}},
        {"type": "user.message", "data": {"content": content}},
    ]
    (d / "events.jsonl").write_text("\n".join(json.dumps(e) for e in evs) + "\n",
                                    encoding="utf-8")
    return d


class _Repo:
    def __init__(self, project_id):
        self.project_id = project_id
        self.identity = f"repo:{project_id}"
        self.root = "C:/proj"
        self.directory = ""


# ---------------------------------------------------------------- TC-BKF-05 live


def test_bkf_05_backfilled_record_searchable_with_origin(tmp_path, scope):
    root = tmp_path / "session-state"
    _copilot_dir(root, "old-sess", "2024-01-01T00:00:00Z",
                 "The legacy build used Python 2.7 on Jenkins.")
    cfg = load_config(data_dir=tmp_path / "data", env={"MEM0_USER_ID": scope})
    reg = open_registry(cfg)
    try:
        r = backfill.run_backfill(cfg, source="sessions", mem=swp.memory(),
                                  searcher=swp.searcher(cfg), registry=reg,
                                  roots={"sessions_root": str(root)}, infer=False)
        assert r["processed"] == 1 and r["memories_added"] >= 1
        row = reg.get_session(cfg.machine_id, "old-sess")
        assert row["origin"] == "backfill"
        # searchable via the recall path (user-wide: backfilled records carry no project)
        res = swp.local_search_memories(None, _Repo("projX"), None,
                                        "legacy build Python Jenkins", cfg=cfg, top_k=5,
                                        scope="mine")
        assert res.succeeded and res.memories
    finally:
        reg.close()


# ---------------------------------------------------------------- TC-BKF-06 recency preserved


def test_bkf_06_recency_backfill_below_recent(tmp_path, scope):
    root = tmp_path / "session-state"
    _copilot_dir(root, "old-sess", "2024-01-01T00:00:00Z",
                 "The deployment target is Kubernetes.")
    cfg = load_config(data_dir=tmp_path / "data", env={"MEM0_USER_ID": scope})
    reg = open_registry(cfg)
    try:
        backfill.run_backfill(cfg, source="sessions", mem=swp.memory(),
                              searcher=swp.searcher(cfg), registry=reg,
                              roots={"sessions_root": str(root)}, infer=False)
        # a recent live memory (today) with the same topic
        recent = swp.memory().add(
            [{"role": "user", "content": "The deployment target is Kubernetes."}],
            user_id=scope, run_id="recent", infer=False,
            metadata={"project_id": "projX", "session_id": "recent",
                      "session_start": datetime.now(timezone.utc).isoformat(timespec="seconds")})
        recent_id = recent["results"][0]["id"]

        res = swp.local_search_memories(None, _Repo("projX"), None,
                                        "deployment target Kubernetes", cfg=cfg, top_k=5,
                                        scope="mine")
        ids = [m["id"] for m in res.memories]
        assert recent_id in ids
        # recent ranks above the 2024 backfilled record
        assert ids.index(recent_id) == 0
    finally:
        reg.close()
