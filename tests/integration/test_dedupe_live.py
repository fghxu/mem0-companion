"""Dedupe post-pass integration (DESIGN §13). TC-DDP-03, 06, 09.

Real Qdrant + fastembed (LLM not needed — memories seeded with ``infer=False``). Verifies
the end-to-end contract: band 40 marks near-dups but keeps the Qdrant record and excludes
it from recall; band 79 never deletes; distinct facts about the same entity are not merged.

Scratch scope only (``user_id=smoke-test-<run>``), deleted on teardown.
"""
from __future__ import annotations

import socket
import sys
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
for p in (ROOT / "adapter", ROOT / "adapter" / "core"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import mem0_adapter.local_swap as swp
from mem0_adapter import dedupe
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


def _seed(uid, text, *, run_id, project_id):
    res = swp.memory().add([{"role": "user", "content": text}], user_id=uid,
                           run_id=run_id, infer=False,
                           metadata={"project_id": project_id, "session_id": run_id,
                                     "session_start": "2026-01-01T00:00:00Z"})
    return res["results"][0]["id"]


def _link(reg, machine, mid, sid, rng):
    reg.upsert_session(machine, sid, {"origin": "live", "source_agent": "copilot-harness",
                                      "host": "vscode", "parser": "copilot-events",
                                      "parser_version": "1", "project_id": "projX"})
    reg.link_memory(mid, machine, sid, event_range=list(rng))


# ---------------------------------------------------------------- TC-DDP-03


def test_ddp_03_band40_marks_keeps_record_excludes_recall(tmp_path, scope):
    cfg = load_config(data_dir=tmp_path / "d40",
                      env={"MEM0_USER_ID": scope, "PLUGIN_OPTION_DEDUPE": "40"})
    reg = open_registry(cfg)
    try:
        # older + near-identical newer (cosine ~1.0 with infer=False)
        old_id = _seed(scope, "The repository uses pnpm as the package manager.",
                       run_id="s-old", project_id="projX")
        new_id = _seed(scope, "The repository uses pnpm as the package manager.",
                       run_id="s-new", project_id="projX")
        _link(reg, cfg.machine_id, old_id, "s-old", [0, 1])
        _link(reg, cfg.machine_id, new_id, "s-new", [0, 1])
        reg.con.execute("UPDATE memories SET created_at='2026-01-01T00:00:00+00:00' "
                        "WHERE memory_id=?", (old_id,))
        reg.con.execute("UPDATE memories SET created_at='2026-06-01T00:00:00+00:00' "
                        "WHERE memory_id=?", (new_id,))
        reg.con.commit()

        res = dedupe.run_post_pass(
            cfg, reg, new_memories=[{"id": new_id,
                                     "text": "The repository uses pnpm as the package manager."}],
            searcher=swp.searcher(cfg), mem=swp.memory(), user_id=scope, project_id="projX")
        assert res["marked"] == 1 and res["merged"] == 0
        assert reg.is_dup_marked(new_id)

        # Qdrant record STILL exists (band 40 never deletes) — direct cosine search finds it.
        found = swp.searcher(cfg).search_similar(
            "The repository uses pnpm as the package manager.",
            filters={"user_id": scope}, limit=10, threshold=0.5)
        assert new_id in {m["id"] for m in found}

        # recall ranking EXCLUDES the marked record.
        result = swp.local_search_memories(None, _Repo("projX"), None,
                                           "package manager", cfg=cfg, top_k=5)
        assert result.succeeded
        assert new_id not in {m["id"] for m in result.memories}
        assert old_id in {m["id"] for m in result.memories}
    finally:
        reg.close()


class _Repo:
    def __init__(self, project_id):
        self.project_id = project_id
        self.identity = f"repo:{project_id}"
        self.root = "C:/proj"
        self.directory = ""


# ---------------------------------------------------------------- TC-DDP-06 never delete < 80


def test_ddp_06_band79_exact_dups_all_present(tmp_path, scope):
    cfg = load_config(data_dir=tmp_path / "d79",
                      env={"MEM0_USER_ID": scope, "PLUGIN_OPTION_DEDUPE": "79"})
    reg = open_registry(cfg)
    try:
        ids = [_seed(scope, "CI runs on GitHub Actions with a matrix of three OSes.",
                     run_id=f"s-{i}", project_id="projX") for i in range(3)]
        for i, mid in enumerate(ids):
            _link(reg, cfg.machine_id, mid, f"s-{i}", [0, 1])
            reg.con.execute("UPDATE memories SET created_at=? WHERE memory_id=?",
                            (f"2026-0{i+1}-01T00:00:00+00:00", mid))
        reg.con.commit()

        res = dedupe.run_post_pass(
            cfg, reg,
            new_memories=[{"id": ids[2],
                           "text": "CI runs on GitHub Actions with a matrix of three OSes."}],
            searcher=swp.searcher(cfg), mem=swp.memory(), user_id=scope, project_id="projX")
        assert res["merged"] == 0  # never merge below 80
        assert res["marked"] >= 1
        # all three records still in Qdrant
        found = swp.searcher(cfg).search_similar(
            "CI runs on GitHub Actions with a matrix of three OSes.",
            filters={"user_id": scope}, limit=10, threshold=0.5)
        present = {m["id"] for m in found}
        assert set(ids) <= present
    finally:
        reg.close()


# ---------------------------------------------------------------- TC-DDP-09 distinct facts


def test_ddp_09_distinct_facts_not_merged(tmp_path, scope):
    cfg = load_config(data_dir=tmp_path / "d80",
                      env={"MEM0_USER_ID": scope, "PLUGIN_OPTION_DEDUPE": "80"})
    reg = open_registry(cfg)
    try:
        a = _seed(scope, "The user has a dog named Max.", run_id="s-a", project_id="projX")
        b = _seed(scope, "The user went camping with Max last summer.",
                  run_id="s-b", project_id="projX")
        _link(reg, cfg.machine_id, a, "s-a", [0, 1])
        _link(reg, cfg.machine_id, b, "s-b", [0, 1])
        reg.con.execute("UPDATE memories SET created_at='2026-01-01T00:00:00+00:00' "
                        "WHERE memory_id=?", (a,))
        reg.con.execute("UPDATE memories SET created_at='2026-06-01T00:00:00+00:00' "
                        "WHERE memory_id=?", (b,))
        reg.con.commit()

        res = dedupe.run_post_pass(
            cfg, reg, new_memories=[{"id": b,
                                     "text": "The user went camping with Max last summer."}],
            searcher=swp.searcher(cfg), mem=swp.memory(), user_id=scope, project_id="projX")
        assert res["merged"] == 0 and res["marked"] == 0  # distinct facts kept
        assert reg.get_memory(b) is not None
        assert not reg.is_dup_marked(b)
    finally:
        reg.close()
