"""Recall cold-path integration (DESIGN §12.1). TC-REC-01, 07, 11.

TC-REC-01 asserts the cold path (fastembed + Qdrant REST, no mem0) reproduces the OSS
``Memory.search`` top-5 on a scratch fixture corpus. TC-REC-07 exercises injected-memory
suppression through the store. TC-REC-11 (fault) points the cold path at a black-hole
socket and asserts it degrades to empty within the timeout.

Scratch scope only (user_id=smoke-test-<run>), deleted on teardown. Real Qdrant required.
"""
from __future__ import annotations

import socket
import sys
import threading
import time
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
for p in (ROOT / "adapter", ROOT / "adapter" / "core"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import memory_core
import mem0_adapter.local_swap as swp
from mem0_adapter import recall
from mem0_adapter.config import load_config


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
    except Exception:
        pass


def _repo(project_id, directory=""):
    return memory_core.RepoContext(
        cwd="C:/proj", root="C:/proj", identity=f"local:{project_id}",
        app_id=project_id, branch="", head_sha="", project_id=project_id, directory=directory,
    )


CORPUS = [
    "The build uses pnpm workspaces across all packages.",
    "Redis is the cache layer chosen for the sessions service.",
    "The retry policy backs off exponentially with a five second cap.",
    "Kafka handles the event stream between the ingest and analytics services.",
    "Auth tokens are stored in an httpOnly cookie, never in localStorage.",
    "The team decided to defer the GraphQL migration to the next quarter.",
]


# ---------------------------------------------------------------- TC-REC-01 parity


def test_rec_01_cold_path_parity_with_memory_search(scope, tmp_path):
    stack = swp.memory()
    for text in CORPUS:
        stack.add([{"role": "user", "content": text}], user_id=scope, infer=False,
                  metadata={"project_id": "projP", "origin": "live"})

    cfg = load_config(data_dir=tmp_path / "cfg", env={"MEM0_USER_ID": scope})
    topo = recall.load_topology(cfg)
    searcher = recall.Searcher(topology=topo)

    query = "what cache and messaging systems did we pick"
    filters = {"user_id": scope}

    oss = stack.search(query, filters=filters, top_k=5, threshold=0.1)["results"]
    cold = searcher.search(query, filters=filters, limit=5, threshold=0.1)

    oss_ids = [m["id"] for m in oss]
    cold_ids = [m["id"] for m in cold]
    overlap = len(set(oss_ids) & set(cold_ids))
    assert overlap >= 4, f"top-5 overlap {overlap}/5: oss={oss_ids} cold={cold_ids}"

    # scores must track closely (cosine >= 0.99 overlap on scores)
    by_id = {m["id"]: m["score"] for m in oss}
    for m in cold:
        if m["id"] in by_id:
            assert abs(m["score"] - by_id[m["id"]]) < 0.02, (m["id"], m["score"], by_id[m["id"]])


# ---------------------------------------------------------------- TC-REC-07 injected suppression


def test_rec_07_injected_suppression(scope, tmp_path):
    stack = swp.memory()
    stack.add([{"role": "user", "content": "We use Postgres as the primary datastore."}],
              user_id=scope, infer=False, metadata={"project_id": "projS", "origin": "live"})

    cfg = load_config(data_dir=tmp_path / "cfg", env={"MEM0_USER_ID": scope})
    store = memory_core.EvidenceStore(Path(cfg.data_dir) / "evidence.sqlite3")
    try:
        repo = _repo("projS")
        sid = "sess-rec-07"
        first = swp.local_search_memories(store, repo, sid, "primary datastore",
                                          scope="repo", cfg=cfg)
        assert first.memories, "first search should return the fact"
        ids_first = {m["id"] for m in first.memories}

        second = swp.local_search_memories(store, repo, sid, "primary datastore",
                                           scope="repo", cfg=cfg)
        ids_second = {m["id"] for m in second.memories}
        assert not (ids_first & ids_second), "injected memory must not repeat this session"
        assert second.already_shown_count >= 1
    finally:
        store.close()


# ---------------------------------------------------------------- TC-REC-11 timeout degrade


def _blackhole():
    """A socket that accepts connections but never replies (forces a read timeout)."""
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    conns = []

    def serve():
        while True:
            try:
                c, _ = srv.accept()
                conns.append(c)  # hold open, never respond
            except OSError:
                break

    t = threading.Thread(target=serve, daemon=True)
    t.start()
    return srv, t, conns


def test_rec_11_timeout_degrade(tmp_path):
    srv, _t, conns = _blackhole()
    port = srv.getsockname()[1]
    try:
        topo = {"host": "127.0.0.1", "port": port, "collection": "mem0",
                "embed_model": "BAAI/bge-small-en-v1.5", "dims": 384}
        searcher = recall.Searcher(topology=topo, timeout=0.3)
        searcher.warm()  # isolate the transport timeout from the one-time model load
        t0 = time.perf_counter()
        out = searcher.search("anything", filters={"user_id": "nobody"}, limit=5, threshold=0.1)
        dt = time.perf_counter() - t0
        assert out == []  # graceful degrade
        assert dt <= 0.3 + 0.2, f"latency {dt:.3f}s exceeded timeout+200ms"
    finally:
        for c in conns:
            try:
                c.close()
            except OSError:
                pass
        srv.close()
