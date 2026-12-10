"""Dedupe post-pass unit tests (DESIGN §13, ADR-007). TC-DDP-02, 04, 07, 08.

No Qdrant/LLM: the searcher is a fake returning scripted neighbours, so band selection,
threshold interpolation, scan-scope widening, marking/merging bookkeeping, and the
dup-rate metric are exercised directly.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
for p in (ROOT / "adapter", ROOT / "adapter" / "core"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from mem0_adapter import dedupe
from mem0_adapter.config import load_config
from mem0_adapter.provenance import open_registry


class FakeSearcher:
    def __init__(self, neighbours=None):
        self.neighbours = neighbours or []
        self.calls = []

    def search_similar(self, text, *, filters, limit, threshold=0.0):
        self.calls.append({"text": text, "filters": filters, "limit": limit,
                           "threshold": threshold})
        return [n for n in self.neighbours if n["score"] >= threshold]


class FakeMem:
    def __init__(self):
        self.updates = []
        self.deletes = []

    def update(self, mid, *, text=None, metadata=None):
        self.updates.append({"id": mid, "text": text})

    def delete(self, mid):
        self.deletes.append(mid)


@pytest.fixture
def cfg(tmp_path):
    def make(dedupe_val):
        return load_config(data_dir=tmp_path / f"d{dedupe_val}",
                           env={"MEM0_USER_ID": "smoke-test",
                                "PLUGIN_OPTION_DEDUPE": str(dedupe_val)})
    return make


@pytest.fixture
def reg(tmp_path):
    r = open_registry(load_config(data_dir=tmp_path / "reg",
                                  env={"MEM0_USER_ID": "smoke-test"}))
    yield r
    r.close()


def _seed_session(reg, machine, sid):
    reg.upsert_session(machine, sid, {"origin": "live", "source_agent": "copilot-harness",
                                      "host": "vscode", "parser": "copilot-events",
                                      "parser_version": "1", "project_id": "projX"})


# ---------------------------------------------------------------- TC-DDP-04 threshold


def test_ddp_04_threshold_interpolation():
    assert dedupe.threshold_for(40) == pytest.approx(0.97)
    assert dedupe.threshold_for(79) == pytest.approx(0.90, abs=1e-9)
    assert dedupe.threshold_for(80) == pytest.approx(0.90)
    assert dedupe.threshold_for(100) == pytest.approx(0.85)
    # monotonic non-increasing across the whole scan range
    vals = [dedupe.threshold_for(v) for v in range(40, 101)]
    assert all(a >= b for a, b in zip(vals, vals[1:]))


# ---------------------------------------------------------------- TC-DDP-07 scan scope


def test_ddp_07_scan_scope_widening():
    assert dedupe.scan_filters("u", "projX", 40) == {"user_id": "u", "project_id": "projX"}
    assert dedupe.scan_filters("u", "projX", 89) == {"user_id": "u", "project_id": "projX"}
    assert dedupe.scan_filters("u", "projX", 90) == {"user_id": "u"}
    assert dedupe.scan_filters("u", "projX", 100) == {"user_id": "u"}


# ---------------------------------------------------------------- TC-DDP-02 band 0 / guard


def test_ddp_02_band_zero_no_scan(cfg, reg):
    c = cfg(0)
    s = FakeSearcher(neighbours=[{"id": "old", "score": 0.99, "memory": "x",
                                  "created_at": "2026-01-01T00:00:00+00:00"}])
    res = dedupe.run_post_pass(c, reg, new_memories=[{"id": "m1", "text": "x"}],
                               searcher=s, mem=FakeMem(), user_id="u", project_id="projX")
    assert s.calls == []
    assert res == {"marked": 0, "merged": 0, "dup_rate": 0.0, "band": 0}
    assert reg.dup_marked_ids() == set()


def test_ddp_02_guard_band_no_post_pass(cfg, reg):
    c = cfg(20)  # 1..39 guard only
    s = FakeSearcher(neighbours=[{"id": "old", "score": 0.99, "memory": "x",
                                  "created_at": "2026-01-01T00:00:00+00:00"}])
    res = dedupe.run_post_pass(c, reg, new_memories=[{"id": "m1", "text": "x"}],
                               searcher=s, mem=FakeMem(), user_id="u", project_id="projX")
    assert s.calls == []
    assert res["band"] == 20 and res["marked"] == 0


# ---------------------------------------------------------------- marking (band 40)


def test_band40_marks_newer_against_older(cfg, reg):
    c = cfg(40)
    _seed_session(reg, c.machine_id, "s1")
    reg.link_memory("old", c.machine_id, "s1", event_range=[0, 1])
    reg.link_memory("new", c.machine_id, "s1", event_range=[2, 3])
    # make "old" strictly older
    reg.con.execute("UPDATE memories SET created_at='2026-01-01T00:00:00+00:00' "
                    "WHERE memory_id='old'")
    reg.con.execute("UPDATE memories SET created_at='2026-06-01T00:00:00+00:00' "
                    "WHERE memory_id='new'")
    reg.con.commit()

    s = FakeSearcher(neighbours=[{"id": "old", "score": 0.98, "memory": "we use postgres",
                                  "created_at": "2026-01-01T00:00:00+00:00"}])
    mem = FakeMem()
    res = dedupe.run_post_pass(c, reg, new_memories=[{"id": "new", "text": "we use postgres"}],
                               searcher=s, mem=mem, user_id="u", project_id="projX")
    assert res["marked"] == 1 and res["merged"] == 0
    assert reg.is_dup_marked("new")
    assert mem.deletes == [] and mem.updates == []  # never delete below 80


def test_band40_does_not_mark_older_side(cfg, reg):
    c = cfg(40)
    _seed_session(reg, c.machine_id, "s1")
    reg.link_memory("new", c.machine_id, "s1", event_range=[0, 1])
    reg.link_memory("old", c.machine_id, "s1", event_range=[2, 3])
    reg.con.execute("UPDATE memories SET created_at='2026-06-01T00:00:00+00:00' "
                    "WHERE memory_id='new'")
    reg.con.execute("UPDATE memories SET created_at='2026-01-01T00:00:00+00:00' "
                    "WHERE memory_id='old'")
    reg.con.commit()
    # scanning "new" (the newer one) finds "old" -> mark new. Scanning "old" finds "new"
    # but new is NOT older -> no mark.
    s = FakeSearcher(neighbours=[{"id": "new", "score": 0.98, "memory": "x",
                                  "created_at": "2026-06-01T00:00:00+00:00"}])
    res = dedupe.run_post_pass(c, reg, new_memories=[{"id": "old", "text": "x"}],
                               searcher=s, mem=FakeMem(), user_id="u", project_id="projX")
    assert res["marked"] == 0


# ---------------------------------------------------------------- TC-DDP-08 dup-rate metric


def test_ddp_08_dup_rate_metric(cfg, reg):
    c = cfg(40)
    _seed_session(reg, c.machine_id, "s1")
    reg.link_memory("old", c.machine_id, "s1", event_range=[0, 1])
    reg.link_memory("new", c.machine_id, "s1", event_range=[2, 3])
    reg.con.execute("UPDATE memories SET created_at='2026-01-01T00:00:00+00:00' "
                    "WHERE memory_id='old'")
    reg.con.execute("UPDATE memories SET created_at='2026-06-01T00:00:00+00:00' "
                    "WHERE memory_id='new'")
    reg.con.commit()
    s = FakeSearcher(neighbours=[{"id": "old", "score": 0.98, "memory": "x",
                                  "created_at": "2026-01-01T00:00:00+00:00"}])
    res = dedupe.run_post_pass(c, reg, new_memories=[{"id": "new", "text": "x"}],
                               searcher=s, mem=FakeMem(), user_id="u", project_id="projX")
    assert res["dup_rate"] == pytest.approx(1.0)
    assert reg.last_dup_rate() == pytest.approx(1.0)


# ---------------------------------------------------------------- band 80 merge


def test_band80_merge_updates_deletes_tombstones(cfg, reg):
    c = cfg(80)
    _seed_session(reg, c.machine_id, "s1")
    reg.link_memory("old", c.machine_id, "s1", event_range=[0, 1])
    reg.link_memory("new", c.machine_id, "s1", event_range=[5, 9])
    reg.con.execute("UPDATE memories SET created_at='2026-01-01T00:00:00+00:00' "
                    "WHERE memory_id='old'")
    reg.con.execute("UPDATE memories SET created_at='2026-06-01T00:00:00+00:00' "
                    "WHERE memory_id='new'")
    reg.con.commit()

    s = FakeSearcher(neighbours=[{"id": "old", "score": 0.95,
                                  "memory": "The project uses PostgreSQL 16",
                                  "created_at": "2026-01-01T00:00:00+00:00"}])
    mem = FakeMem()
    res = dedupe.run_post_pass(
        c, reg,
        new_memories=[{"id": "new", "text": "The project uses PostgreSQL 16 with pgbouncer"}],
        searcher=s, mem=mem, user_id="u", project_id="projX")

    assert res["merged"] == 1 and res["marked"] == 0
    assert mem.deletes == ["new"]
    assert mem.updates and mem.updates[0]["id"] == "old"
    assert "pgbouncer" in mem.updates[0]["text"]  # longer text wins
    assert reg.get_tombstone("new")["replaced_by"] == "old"
    assert reg.get_tombstone("new")["reason"] == "dedupe-merge"
    # event ranges unioned onto survivor
    surv = reg.get_memory("old")
    assert surv["event_range_start"] == 0 and surv["event_range_end"] == 9


def test_merge_identical_text_no_consolidated_note(cfg, reg):
    c = cfg(80)
    _seed_session(reg, c.machine_id, "s1")
    reg.link_memory("old", c.machine_id, "s1", event_range=[0, 1])
    reg.link_memory("new", c.machine_id, "s1", event_range=[2, 3])
    reg.con.execute("UPDATE memories SET created_at='2026-01-01T00:00:00+00:00' "
                    "WHERE memory_id='old'")
    reg.con.execute("UPDATE memories SET created_at='2026-06-01T00:00:00+00:00' "
                    "WHERE memory_id='new'")
    reg.con.commit()
    s = FakeSearcher(neighbours=[{"id": "old", "score": 0.99, "memory": "same fact",
                                  "created_at": "2026-01-01T00:00:00+00:00"}])
    mem = FakeMem()
    dedupe.run_post_pass(c, reg, new_memories=[{"id": "new", "text": "same fact"}],
                         searcher=s, mem=mem, user_id="u", project_id="projX")
    assert mem.updates[0]["text"] == "same fact"  # no "(consolidated ...)" suffix


# ---------------------------------------------------------------- no chaining


def test_does_not_chain_onto_marked_record(cfg, reg):
    c = cfg(40)
    _seed_session(reg, c.machine_id, "s1")
    reg.link_memory("a", c.machine_id, "s1", event_range=[0, 1])
    reg.link_memory("b", c.machine_id, "s1", event_range=[2, 3])
    reg.link_memory("new", c.machine_id, "s1", event_range=[4, 5])
    reg.con.execute("UPDATE memories SET created_at='2026-01-01T00:00:00+00:00' "
                    "WHERE memory_id='a'")
    reg.con.execute("UPDATE memories SET created_at='2026-02-01T00:00:00+00:00' "
                    "WHERE memory_id='b'")
    reg.con.execute("UPDATE memories SET created_at='2026-06-01T00:00:00+00:00' "
                    "WHERE memory_id='new'")
    reg.con.commit()
    reg.mark_dup("b", dup_of="a", similarity=0.95)  # b already superseded
    s = FakeSearcher(neighbours=[
        {"id": "b", "score": 0.99, "memory": "x", "created_at": "2026-02-01T00:00:00+00:00"},
        {"id": "a", "score": 0.98, "memory": "x", "created_at": "2026-01-01T00:00:00+00:00"},
    ])
    dedupe.run_post_pass(c, reg, new_memories=[{"id": "new", "text": "x"}],
                         searcher=s, mem=FakeMem(), user_id="u", project_id="projX")
    assert reg.get_memory("new")  # exists
    # new must point at a (the unmarked survivor), not the already-marked b
    row = reg.con.execute("SELECT dup_of FROM dup_marks WHERE memory_id='new'").fetchone()
    assert row and row[0] == "a"


# ---------------------------------------------------------------- plan TC-DDP-05
# (band 90, similarity 0.88 -> survivor updated, loser deleted, tombstone with union
#  ranges. 0.88 is deliberately chosen: threshold_for(90)=0.875 so it merges at 90,
#  while threshold_for(80)=0.90 means the same pair is left alone at 80. At >=90 the
#  scan also widens to user-wide, so project_id must NOT be in the filters.)


def test_plan_ddp_05_band90_similarity_088_merges_with_union_tombstone(cfg, reg):
    c = cfg(90)
    assert dedupe.threshold_for(90) == pytest.approx(0.875)

    _seed_session(reg, c.machine_id, "s1")
    reg.link_memory("old", c.machine_id, "s1", event_range=[0, 2])
    reg.link_memory("new", c.machine_id, "s1", event_range=[7, 11])
    reg.con.execute("UPDATE memories SET created_at='2026-01-01T00:00:00+00:00' "
                    "WHERE memory_id='old'")
    reg.con.execute("UPDATE memories SET created_at='2026-06-01T00:00:00+00:00' "
                    "WHERE memory_id='new'")
    reg.con.commit()

    s = FakeSearcher(neighbours=[{"id": "old", "score": 0.88,
                                  "memory": "The service listens on port 8080",
                                  "created_at": "2026-01-01T00:00:00+00:00"}])
    mem = FakeMem()
    res = dedupe.run_post_pass(
        c, reg,
        new_memories=[{"id": "new",
                       "text": "The service listens on port 8080 behind nginx"}],
        searcher=s, mem=mem, user_id="u", project_id="projX")

    assert res["merged"] == 1
    # survivor = older, updated with the longer text
    assert mem.updates and mem.updates[0]["id"] == "old"
    assert "nginx" in mem.updates[0]["text"]
    # loser deleted
    assert mem.deletes == ["new"]
    # tombstone records the replacement and the union of the event ranges
    tomb = reg.get_tombstone("new")
    assert tomb["reason"] == "dedupe-merge" and tomb["replaced_by"] == "old"
    surv = reg.get_memory("old")
    assert surv["event_range_start"] == 0 and surv["event_range_end"] == 11
    # >=90 widens the scan to user-wide (TC-DDP-07): no project filter
    assert all("project_id" not in call["filters"] for call in s.calls)


def test_plan_ddp_05b_same_pair_left_alone_at_band80(cfg, reg):
    """0.88 is below threshold_for(80)=0.90, so band 80 must not merge it."""
    c = cfg(80)
    _seed_session(reg, c.machine_id, "s1")
    reg.link_memory("old", c.machine_id, "s1", event_range=[0, 2])
    reg.link_memory("new", c.machine_id, "s1", event_range=[7, 11])
    reg.con.execute("UPDATE memories SET created_at='2026-01-01T00:00:00+00:00' "
                    "WHERE memory_id='old'")
    reg.con.commit()
    s = FakeSearcher(neighbours=[{"id": "old", "score": 0.88, "memory": "a fact",
                                  "created_at": "2026-01-01T00:00:00+00:00"}])
    mem = FakeMem()
    res = dedupe.run_post_pass(c, reg,
                               new_memories=[{"id": "new", "text": "a longer fact here"}],
                               searcher=s, mem=mem, user_id="u", project_id="projX")
    assert res["merged"] == 0 and res["marked"] == 0
    assert mem.deletes == [] and mem.updates == []
    assert reg.get_tombstone("new") is None
