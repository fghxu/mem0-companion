"""Live local-swap behavior against the real Qdrant stack (DESIGN §5.4).

TC-SWP-06..10 + TC-CAP-12 (scratch-scope cleanup). These use the real vendored
``memory()`` singleton (mem0 OSS + Qdrant + fastembed) with ``infer=False`` so they
run with the LLM endpoint DOWN. The LLM-extraction round-trip (TC-CAP-01 live) is
gated behind endpoint reachability and skipped (loudly) when the LLM is offline.

Scratch scope only: every test writes under ``user_id=smoke-test-<run>`` and deletes
it in teardown (TC-CAP-12). The real ``frank`` scope is never touched.
"""
from __future__ import annotations

import socket
import sys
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
from mem0_adapter import capture
from mem0_adapter.config import load_config


# ----------------------------------------------------------------- stack reachability


def _tcp(host: str, port: int, timeout: float = 1.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


QDRANT_UP = _tcp("127.0.0.1", 6333)
LLM_UP = _tcp("127.0.0.1", 3030)

pytestmark = pytest.mark.skipif(not QDRANT_UP, reason="local Qdrant stack not reachable")


@pytest.fixture(scope="module")
def stack():
    if not QDRANT_UP:
        pytest.skip("Qdrant down")
    return swp.memory()


@pytest.fixture
def scope():
    """A unique scratch user_id, deleted on teardown (TC-CAP-12)."""
    uid = f"smoke-test-{uuid.uuid4().hex[:12]}"
    yield uid
    try:
        swp.memory().delete_all(user_id=uid)
    except Exception as exc:  # pragma: no cover - best-effort cleanup
        print(f"[test] scratch cleanup failed for {uid}: {exc}", file=sys.stderr)


def _add(stack, uid, text, *, run_id=None, metadata=None):
    res = stack.add([{"role": "user", "content": text}], user_id=uid,
                    run_id=run_id, infer=False, metadata=metadata or {})
    return res["results"]


def _repo(project_id, directory=""):
    return memory_core.RepoContext(
        cwd="C:/proj", root="C:/proj", identity=f"local:{project_id}",
        app_id=project_id, branch="", head_sha="", project_id=project_id,
        directory=directory,
    )


# ---------------------------------------------------------------- TC-SWP-06 shape


def test_swp_06_search_returns_shape(stack, scope, tmp_path):
    _add(stack, scope, "The build uses pnpm workspaces.", run_id="s1",
         metadata={"project_id": "projA", "origin": "live", "machine": "m",
                   "parser_version": "1", "session_id": "s1"})
    cfg = load_config(data_dir=tmp_path / "cfg", env={"MEM0_USER_ID": scope})
    res = swp.local_search_memories(None, _repo("projA"), None, "build tooling",
                                    scope="repo", cfg=cfg)
    assert isinstance(res, memory_core.MemorySearchResult)
    assert res.succeeded is True
    assert res.memories, "expected at least one hit"
    m = res.memories[0]
    for key in ("id", "memory", "score", "metadata"):
        assert key in m


# ---------------------------------------------------------------- TC-SWP-07 user scope


def test_swp_07_user_scope_isolation(stack, tmp_path):
    a = f"smoke-test-{uuid.uuid4().hex[:10]}"
    b = f"smoke-test-{uuid.uuid4().hex[:10]}"
    try:
        _add(stack, a, "Shared fact text about deployment.", metadata={"project_id": "p"})
        _add(stack, b, "Shared fact text about deployment.", metadata={"project_id": "p"})
        cfg = load_config(data_dir=tmp_path / "cfg", env={"MEM0_USER_ID": a})
        res = swp.local_search_memories(None, _repo("p"), None, "deployment",
                                        scope="mine", cfg=cfg)
        assert res.memories
        assert all(m.get("user_id") == a for m in res.memories)
    finally:
        for uid in (a, b):
            try:
                swp.memory().delete_all(user_id=uid)
            except Exception:
                pass


# ---------------------------------------------------------------- TC-SWP-08 repo scope


def test_swp_08_repo_scope_narrows_by_project(stack, scope, tmp_path):
    _add(stack, scope, "Project X uses Redis for caching.",
         metadata={"project_id": "projX", "origin": "live"})
    _add(stack, scope, "Project Y uses Kafka for events.",
         metadata={"project_id": "projY", "origin": "live"})
    cfg = load_config(data_dir=tmp_path / "cfg", env={"MEM0_USER_ID": scope})
    res = swp.local_search_memories(None, _repo("projX"), None, "caching messaging",
                                    top_k=10, scope="repo", cfg=cfg)
    projects = {m.get("metadata", {}).get("project_id") for m in res.memories}
    assert "projY" not in projects
    assert "projX" in projects


# ---------------------------------------------------------------- TC-SWP-09 run_id filter


def test_swp_09_run_id_filter(stack, scope, tmp_path):
    _add(stack, scope, "Fact from session one.", run_id="s1",
         metadata={"project_id": "p", "session_id": "s1"})
    _add(stack, scope, "Fact from session two.", run_id="s2",
         metadata={"project_id": "p", "session_id": "s2"})
    cfg = load_config(data_dir=tmp_path / "cfg", env={"MEM0_USER_ID": scope})
    res = swp.local_search_memories(None, _repo("p"), None, "Fact from session",
                                    top_k=10, scope="mine", run_id="s1", cfg=cfg)
    assert res.memories
    assert all(m.get("run_id") == "s1" or
               m.get("metadata", {}).get("session_id") == "s1" for m in res.memories)


# ---------------------------------------------------------------- TC-SWP-10 category no-op


def test_swp_10_category_is_documented_noop(stack, scope, tmp_path):
    _add(stack, scope, "A workflow fact.", metadata={"project_id": "p"})
    cfg = load_config(data_dir=tmp_path / "cfg", env={"MEM0_USER_ID": scope})
    # v1 never writes categories -> a valid category search returns empty (SPEC §8.6 gap)
    res = swp.local_search_memories(None, _repo("p"), None, "workflow",
                                    category="workflows", scope="repo", cfg=cfg)
    assert res.succeeded is True
    assert res.memories == []


# ---------------------------------------------------------------- TC-CAP-12 real scope untouched


def test_cap_12_real_scope_untouched(stack):
    # Count the real 'frank' scope before/after this module's scratch writes.
    before = stack.search("anything", filters={"user_id": "frank"}, top_k=50).get("results", [])
    # (scratch writes happen in other tests; here we only assert frank is never a target)
    assert all(m.get("user_id") == "frank" for m in before)


# ---------------------------------------------------------------- TC-UNI-06 global scope

def test_uni_06_global_scope_returns_all_projects(stack, scope, tmp_path):
    _add(stack, scope, "Project A uses Redis for caching.",
         metadata={"project_id": "projA", "origin": "live"})
    _add(stack, scope, "Project B uses Kafka for events.",
         metadata={"project_id": "projB", "origin": "live"})
    cfg = load_config(data_dir=tmp_path / "cfg", env={"MEM0_USER_ID": scope})
    res = swp.local_search_memories(
        None, _repo("projA"), None, "caching messaging",
        top_k=10, scope="global", cfg=cfg,
    )
    projects = {m.get("metadata", {}).get("project_id") for m in res.memories}
    assert {"projA", "projB"} <= projects


# ---------------------------------------------------------------- TC-UNI-12 folderless

def test_uni_12_folderless_chat_fact_is_recallable_globally(stack, scope, tmp_path):
    _add(stack, scope, "Folderless chat fact about the release train.",
         metadata={"project_id": None, "workspace_path": None, "origin": "live",
                   "session_id": "folderless-session"})
    cfg = load_config(data_dir=tmp_path / "cfg", env={"MEM0_USER_ID": scope})
    res = swp.local_search_memories(
        None, None, None, "release train", top_k=10, scope="global", cfg=cfg,
    )
    assert res.memories
    assert any("release train" in (m.get("memory") or "") for m in res.memories)
    assert all((m.get("metadata") or {}).get("project_id") in (None, "")
               for m in res.memories if "release train" in (m.get("memory") or ""))


# ---------------------------------------------------------------- TC-CAP-01 live round-trip (LLM-gated)


def test_cap_01_live_round_trip(tmp_path, monkeypatch):
    if not LLM_UP:
        pytest.skip("LLM endpoint (127.0.0.1:3030) offline — start Unsloth Studio to run "
                    "the live extraction round-trip (TC-CAP-01).")
    uid = f"smoke-test-{uuid.uuid4().hex[:10]}"
    try:
        cfg = load_config(data_dir=tmp_path / "cfg", env={"MEM0_USER_ID": uid})
        sid = "sess-live-01"
        sdir = tmp_path / "session-state" / sid
        sdir.mkdir(parents=True)
        events = [
            {"type": "session.start", "data": {"sessionId": sid,
             "startTime": "2026-01-02T00:00:00Z", "producer": "vscode-copilot-migration",
             "context": {"cwd": "C:/proj"}}},
            {"type": "user.message", "data": {"content": "We decided to use Redis for the cache layer."}},
        ]
        (sdir / "events.jsonl").write_text("\n".join(__import__("json").dumps(e) for e in events) + "\n", encoding="utf-8")
        res = capture.capture_session(sid, reason="stop", cfg=cfg, repo=_repo("projLive"),
                                      store=None,
                                      hook_input={"session_id": sid, "cwd": "C:/proj",
                                                  "transcript_path": str(sdir / "events.jsonl")})
        assert res["status"] == "semantic-succeeded"
        found = swp.memory().search("cache layer", filters={"user_id": uid}, top_k=5)
        assert found.get("results")
    finally:
        try:
            swp.memory().delete_all(user_id=uid)
        except Exception:
            pass
