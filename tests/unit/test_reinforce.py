"""TC-DRM-06 .. TC-DRM-13, TC-DRM-16 and DRM-0.11 tests (DESIGN-DREAM-003 §7.4-7.6, §16.2).

The reinforce pass runs in capture after provenance linking and cursor advance and
immediately before the legacy dedupe post-pass. TC-DRM-06..13 drive the real
capture_session with FakeMemory + FakeQdrantRest + FakeSearcher; direct run_pass
tests pin the revalidation and conflict-guard edges.
"""
from __future__ import annotations

import json
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from conftest import (
    FakeMemory,
    FakeQdrantRest,
    FakeSearcher,
    backdate_memory_created,
    iso,
    ledger_con,
    md5,
    now_utc,
    seed_session_row,
    utc_iso,
)

ROOT = Path(__file__).resolve().parents[2]
for _p in (ROOT / "adapter", ROOT / "adapter" / "core"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

REQUIRED_REINFORCE_KEYS = (
    "enabled", "cosine", "scope", "max_candidates", "recall_observed",
    "lock_timeout_seconds",
)


# ---------------------------------------------------------------- DRM-2.3 reinforce config + TC-DRM-16 warning


def test_drm_2_3_reinforce_block_defaults_and_development_enabled_false(make_cfg):
    """DRM-2.3: reinforce block exists; enabled defaults to false during Phase 1A development."""
    cfg = make_cfg()
    assert set(cfg.reinforce) == set(REQUIRED_REINFORCE_KEYS)
    assert cfg.reinforce["enabled"] is False
    assert cfg.reinforce["cosine"] == 0.90
    assert cfg.reinforce["scope"] == "user"
    assert cfg.reinforce["max_candidates"] == 10
    assert cfg.reinforce["recall_observed"] is True
    assert cfg.reinforce["lock_timeout_seconds"] == 10


@pytest.mark.parametrize("overrides", [
    {"scope": "project"},
    {"scope": "user"},
    {"cosine": 0.0},
    {"cosine": 1.0},
    {"enabled": True},
    {"recall_observed": False},
    {"max_candidates": 1},
    {"lock_timeout_seconds": 1},
])
def test_drm_2_3_reinforce_valid_values_load(make_cfg, overrides):
    """DRM-2.3/§6.2: valid reinforce values load without ConfigError."""
    cfg = make_cfg(config_json={"reinforce": overrides})
    for key, value in overrides.items():
        assert cfg.reinforce[key] == value


@pytest.mark.parametrize("overrides", [
    {"scope": "team"},
    {"scope": ""},
    {"cosine": -0.01},
    {"cosine": 1.01},
    {"cosine": "high"},
    {"cosine": True},
    {"max_candidates": 0},
    {"max_candidates": -1},
    {"max_candidates": "ten"},
    {"max_candidates": True},
    {"lock_timeout_seconds": 0},
    {"lock_timeout_seconds": -5},
    {"enabled": "yes"},
    {"recall_observed": 1},
])
def test_drm_2_3_reinforce_invalid_values_raise_config_error(make_cfg, overrides):
    """§6.2 rule 3: scope enum, cosine [0,1], positive ints, booleans are enforced."""
    from mem0_adapter.config import ConfigError

    with pytest.raises(ConfigError):
        make_cfg(config_json={"reinforce": overrides})


def test_tc_drm_16_config_warns_when_reinforce_enabled_and_dedupe_merge_band(make_cfg):
    """TC-DRM-16 (DRM-2.14): reinforce.enabled=true + dedupe=85 loads with a warning, not an error."""
    cfg = make_cfg(config_json={"dedupe": 85, "reinforce": {"enabled": True}})
    assert cfg.dedupe == 85
    assert cfg.reinforce["enabled"] is True
    matched = [w for w in cfg.warnings
               if "reinforce" in w.lower() and "dedupe" in w.lower()]
    assert matched, f"expected a warning naming reinforce and dedupe; got {cfg.warnings!r}"


@pytest.mark.parametrize("dedupe,expect_warning", [
    (80, True),   # merge band starts at 80
    (85, True),
    (100, True),
    (79, False),  # scan band only: no hard delete
    (40, False),
    (0, False),
])
def test_drm_2_14_warning_boundary_at_merge_band(make_cfg, dedupe, expect_warning):
    """DRM-2.14: the warning fires exactly when reinforce.enabled and dedupe >= 80."""
    cfg = make_cfg(config_json={"dedupe": dedupe, "reinforce": {"enabled": True}})
    matched = [w for w in cfg.warnings
               if "reinforce" in w.lower() and "dedupe" in w.lower()]
    assert bool(matched) is expect_warning, cfg.warnings


def test_drm_2_14_no_warning_when_reinforce_disabled(make_cfg):
    """DRM-2.14: dedupe >= 80 without reinforce enabled loads with no warning."""
    cfg = make_cfg(config_json={"dedupe": 85, "reinforce": {"enabled": False}})
    assert cfg.reinforce["enabled"] is False
    assert not [w for w in cfg.warnings
                if "reinforce" in w.lower() and "dedupe" in w.lower()]


# ================================================================ helpers for TC-DRM-06..13

FACT = "Fix the Qdrant Windows service crash-loop on port 6333 by deleting the stale .lock file."
LOCK_FACT = "Fix the Qdrant crash-loop by deleting the stale lock file."
REPO_IDENTITY = "https://github.com/fghxu/mem0-companion"
REPO_PROJECT = "proj-alpha"


def _repo(project_id=REPO_PROJECT, identity=REPO_IDENTITY, root="C:/proj"):
    import memory_core

    return memory_core.RepoContext(
        cwd=root, root=root, identity=identity, app_id="github", branch="main",
        head_sha="abc", project_id=project_id, directory="",
    )


def _direct_cfg(make_cfg, cfg_json=None):
    cfg_data = {"reinforce": {"enabled": True}}
    for key, value in (cfg_json or {}).items():
        if isinstance(value, dict) and isinstance(cfg_data.get(key), dict):
            cfg_data[key] = {**cfg_data[key], **value}
        else:
            cfg_data[key] = value
    return make_cfg(config_json=cfg_data)


def _add_point(fake_qdrant, cfg, pid, text, *, created_at=None, session_id="s-old",
               **extra):
    stamp = created_at or utc_iso(-10)
    session_start = extra.pop("session_start", stamp)
    first_seen = extra.pop("first_seen_at", session_start)
    last_seen = extra.pop("last_seen_at", session_start)
    payload = {
        "data": text, "hash": md5(text), "user_id": cfg.user_id,
        "session_id": session_id, "run_id": session_id, "machine": cfg.machine_id,
        "origin": "live", "session_start": session_start, "created_at": stamp,
        "updated_at": stamp, "first_seen_at": first_seen, "last_seen_at": last_seen,
        "encounter_count": extra.pop("encounter_count", 1),
        "project_id": REPO_PROJECT,
    }
    payload.update(extra)
    fake_qdrant.add_point(pid, payload)
    return payload


def _seed_survivor(fake_qdrant, registry, cfg, *, mid="survivor-1", text=FACT,
                   session_id="s-old", session_start=None, created_at=None,
                   machine=None, extra=None, register=True, project_id=REPO_PROJECT):
    now = now_utc()
    session_start = session_start or iso(now - timedelta(days=60))
    created_at = created_at or session_start
    machine = machine or cfg.machine_id
    extra = dict(extra or {})
    project_id = extra.pop("project_id", project_id)
    payload = _add_point(
        fake_qdrant, cfg, mid, text, created_at=created_at, session_id=session_id,
        session_start=session_start, first_seen_at=session_start,
        last_seen_at=session_start, project_id=project_id, **extra)
    payload["machine"] = machine
    if register and registry is not None:
        seed_session_row(registry, machine, session_id, session_start=session_start,
                         project_id=project_id)
        registry.link_memory(mid, machine, session_id, event_range=[0, 1],
                             text_hash=md5(text))
        backdate_memory_created(registry, mid, created_at)
    return payload


def _duplicate_scenario(make_cfg, fake_qdrant, copilot_transcript, monkeypatch, *,
                        cfg_json=None, session_id="s-new", session_start=None,
                        seed_text=FACT, new_text=None, user_text=None,
                        assistant_text="Applied the fix.", score=0.96,
                        survivor_id="survivor-1", survivor_session="s-old",
                        survivor_start=None, survivor_created=None, seed_extra=None,
                        register=True, scripted_add=None, injected=None,
                        extra_points=None, seed_machine=None):
    """Capture one flush whose ADD duplicates the seeded survivor."""
    from mem0_adapter import capture, llm_provider, local_swap, provenance

    now = now_utc()
    session_start = session_start or iso(now)
    cfg = _direct_cfg(make_cfg, cfg_json)
    repo = _repo()
    registry = provenance.open_registry(cfg)
    try:
        _seed_survivor(
            fake_qdrant, registry, cfg, mid=survivor_id, text=seed_text,
            session_id=survivor_session, session_start=survivor_start,
            created_at=survivor_created, extra=seed_extra, register=register,
            machine=seed_machine)
    finally:
        registry.close()
    for pid, payload in (extra_points or {}).items():
        fake_qdrant.add_point(pid, payload)

    score_fn = score if callable(score) else (lambda text, pid, payload: score)
    searcher = FakeSearcher(qdrant=fake_qdrant, score_fn=score_fn)
    monkeypatch.setattr(local_swap, "searcher", lambda cfg=None: searcher)
    fake = FakeMemory(fake_qdrant)
    if scripted_add is None:
        text = new_text if new_text is not None else seed_text
        scripted_add = [{"results": [{"id": "new-1", "event": "ADD",
                                      "memory": text, "hash": md5(text)}]}]
    fake.scripted_add = scripted_add
    monkeypatch.setattr(llm_provider, "memory", lambda cfg=None: fake)

    tr = copilot_transcript(session_id, start_time=session_start)
    tr.turn(user_text if user_text is not None else seed_text, assistant_text)

    store = None
    try:
        if injected is not None:
            import memory_core

            store = memory_core.EvidenceStore(Path(cfg.data_dir) / "evidence.sqlite3")
            store.mark_injected(session_id, repo.identity,
                                [{"id": i, "memory": m, "score": 0.9}
                                 for i, m in injected])
        res = capture.capture_session(session_id, reason="flush:stop", cfg=cfg, repo=repo,
                                      store=store, hook_input=tr.hook_input())
    finally:
        if store is not None:
            store.close()
    return SimpleNamespace(
        cfg=cfg, fake=fake, qdrant=fake_qdrant, searcher=searcher, res=res, repo=repo,
        session_id=session_id, session_start=session_start, survivor_id=survivor_id,
        new_id="new-1", transcript=tr,
    )


class _StaticSearcher:
    """Returns scripted candidate dicts verbatim (bypasses filter evaluation)."""

    def __init__(self, results):
        self.results = list(results)
        self.calls = []

    def search_similar(self, text, *, filters, limit, threshold=0.0,
                       exclude_archived=True, exclude_origins=()):
        self.calls.append({"text": text, "filters": filters, "limit": limit,
                           "threshold": threshold,
                           "exclude_archived": exclude_archived,
                           "exclude_origins": tuple(exclude_origins or ())})
        return [dict(r) for r in self.results]


def _cand(pid, text, *, score=0.99, created_at=None, user_id="test-user", **payload):
    stamp = created_at or utc_iso(-100)
    pl = {"data": text, "user_id": user_id, "created_at": stamp,
          "session_start": stamp, "origin": "live"}
    pl.update(payload)
    return {"id": pid, "memory": text, "score": score, "created_at": stamp,
            "metadata": pl}


def _open_ledger(cfg):
    from mem0_adapter import ledger

    return ledger.open_ledger(cfg)


def _close_ledger(led):
    close = getattr(led, "close", None)
    if close is not None:
        try:
            close()
        except Exception:  # noqa: BLE001
            pass


def _ledger_counts(cfg):
    led = _open_ledger(cfg)
    try:
        con = ledger_con(led)
        return {
            "encounters": con.execute(
                "SELECT COUNT(*) FROM memory_encounters").fetchone()[0],
            "edges": con.execute("SELECT COUNT(*) FROM memory_edges").fetchone()[0],
            "state": con.execute("SELECT COUNT(*) FROM memory_state").fetchone()[0],
        }
    finally:
        _close_ledger(led)


# ================================================================ TC-DRM-06 duplicate outcome


def test_tc_drm_06_duplicate_creates_zero_new_active_points(
        make_cfg, fake_qdrant, copilot_transcript, monkeypatch):
    """TC-DRM-06 (DRM-2.4-2.7, DRM-2.9): the only active point after the flush is the survivor."""
    s = _duplicate_scenario(make_cfg, fake_qdrant, copilot_transcript, monkeypatch)
    assert s.res["status"] == "semantic-succeeded", s.res
    assert s.qdrant.active_ids(user_id=s.cfg.user_id) == {"survivor-1"}
    assert s.qdrant.points["new-1"]["archived"] is True


def test_tc_drm_06_survivor_keeps_first_seen_updates_last_seen_and_count(
        make_cfg, fake_qdrant, copilot_transcript, monkeypatch):
    """TC-DRM-06 (DRM-2.7, DRM-2.9): survivor dates and encounter_count 2 after 60 days."""
    s = _duplicate_scenario(
        make_cfg, fake_qdrant, copilot_transcript, monkeypatch,
        survivor_created=iso(now_utc() - timedelta(days=60)),
        survivor_start=iso(now_utc() - timedelta(days=60)))
    survivor = s.qdrant.points["survivor-1"]
    old_start = survivor["session_start"]
    assert survivor["first_seen_at"] == old_start
    assert survivor["last_seen_at"] == s.session_start
    assert survivor["encounter_count"] == 2
    assert survivor["decay_factor"] == 1.0
    assert survivor.get("rev", 0) >= 1
    assert survivor["data"] == FACT
    assert survivor["hash"] == md5(FACT)


def test_tc_drm_06_one_capture_dedupe_encounter_row_and_state_rows(
        make_cfg, fake_qdrant, copilot_transcript, monkeypatch):
    """TC-DRM-06 (DRM-2.6, DRM-2.7): exactly one capture_dedupe encounter; state for both."""
    s = _duplicate_scenario(make_cfg, fake_qdrant, copilot_transcript, monkeypatch)
    led = _open_ledger(s.cfg)
    try:
        con = ledger_con(led)
        rows = con.execute(
            "SELECT encounter_source, counted, machine_id, session_id, seen_at, "
            "new_memory_id, user_id FROM memory_encounters WHERE memory_id='survivor-1'"
        ).fetchall()
        assert len(rows) == 1
        assert tuple(rows[0]) == (
            "capture_dedupe", 1, s.cfg.machine_id, s.session_id, s.session_start,
            "new-1", s.cfg.user_id)
        state_s = con.execute(
            "SELECT kind, encounter_count, first_seen_at, last_seen_at, archived, "
            "origin_session_id FROM memory_state WHERE memory_id='survivor-1'"
        ).fetchone()
        assert state_s is not None
        assert state_s[0] == "atomic"
        assert state_s[1] == 2
        assert state_s[3] == s.session_start
        assert state_s[4] == 0
        assert state_s[5] == "s-old"
        state_n = con.execute(
            "SELECT archived, dream_state, superseded_by FROM memory_state "
            "WHERE memory_id='new-1'").fetchone()
        assert state_n is not None
        assert (state_n[0], state_n[1], state_n[2]) == (1, "deduped", "survivor-1")
    finally:
        _close_ledger(led)


def test_tc_drm_06_new_point_archived_deduped_with_superseded_by(
        make_cfg, fake_qdrant, copilot_transcript, monkeypatch):
    """TC-DRM-06 (DRM-2.6): DUPLICATE patches the new point archived/deduped/superseded_by."""
    s = _duplicate_scenario(make_cfg, fake_qdrant, copilot_transcript, monkeypatch)
    new = s.qdrant.points["new-1"]
    assert new["archived"] is True
    assert new["dream_state"] == "deduped"
    assert new["superseded_by"] == "survivor-1"
    assert new["data"] == FACT
    assert new["hash"] == md5(FACT)
    assert new["rev"] == 1
    # the archive patch went through payload_ops (set_payload wait=true), not mem.update
    assert any(c["ids"] == ["new-1"] and c["wait"] is True
               for c in s.qdrant.set_payload_calls)


def test_tc_drm_06_no_mem_update_delete_or_tombstone_calls(
        make_cfg, fake_qdrant, copilot_transcript, monkeypatch):
    """TC-DRM-06 (DRM-2.6): mem.update, mem.delete and registry.tombstone are never called."""
    from mem0_adapter import provenance

    s = _duplicate_scenario(make_cfg, fake_qdrant, copilot_transcript, monkeypatch)
    assert s.fake.update_calls == []
    assert s.fake.delete_calls == []
    assert "new-1" in s.qdrant.points, "the point is soft-archived, never hard-deleted"
    reg = provenance.open_registry(s.cfg)
    try:
        tombstones = reg.con.execute("SELECT COUNT(*) FROM tombstones").fetchone()[0]
        assert tombstones == 0
        assert reg.get_tombstone("new-1") is None
        assert reg.get_memory("new-1") is not None
    finally:
        reg.close()


def test_tc_drm_06_survivor_age_days_is_zero(make_cfg, fake_qdrant, copilot_transcript,
                                              monkeypatch):
    """TC-DRM-06: recall._age_days of the reinforced survivor is 0."""
    from mem0_adapter import recall

    s = _duplicate_scenario(make_cfg, fake_qdrant, copilot_transcript, monkeypatch)
    survivor = s.qdrant.points["survivor-1"]
    age = recall._age_days(survivor, survivor.get("created_at"))
    assert age == pytest.approx(0.0, abs=0.01)


# ================================================================ TC-DRM-07 sibling registry


def test_tc_drm_07_sibling_registry_survivor_reinforced_without_integrity_error(
        sibling_dirs, fake_qdrant, copilot_transcript, monkeypatch):
    """TC-DRM-07 (DRM-2.4, DRM-0.4): survivor owned by claude-code-plugin; flush in copilot."""
    from mem0_adapter import capture, ledger, llm_provider, local_swap, provenance

    copilot_cfg = sibling_dirs.copilot_cfg
    copilot_cfg.reinforce["enabled"] = True
    claude_cfg = sibling_dirs.claude_cfg
    now = now_utc()
    new_start = iso(now)
    old_start = iso(now - timedelta(days=60))

    claude_reg = provenance.open_registry(claude_cfg)
    try:
        seed_session_row(claude_reg, claude_cfg.machine_id, "s-claude-old",
                         session_start=old_start)
        claude_reg.link_memory("survivor-1", claude_cfg.machine_id, "s-claude-old",
                               event_range=[0, 1], text_hash=md5(FACT))
        backdate_memory_created(claude_reg, "survivor-1", old_start)
    finally:
        claude_reg.close()
    fake_qdrant.add_point("survivor-1", {
        "data": FACT, "hash": md5(FACT), "user_id": copilot_cfg.user_id,
        "session_id": "s-claude-old", "machine": claude_cfg.machine_id,
        "origin": "live", "session_start": old_start, "created_at": old_start,
        "first_seen_at": old_start, "last_seen_at": old_start,
        "encounter_count": 1, "project_id": REPO_PROJECT,
    })

    def score_fn(text, pid, payload):
        if pid in ("survivor-1", "new-1") and "Qdrant" in text:
            return 0.96
        return 0.2

    searcher = FakeSearcher(qdrant=fake_qdrant, score_fn=score_fn)
    monkeypatch.setattr(local_swap, "searcher", lambda cfg=None: searcher)
    fake = FakeMemory(fake_qdrant)
    other_text = "Unrelated note about the dashboard button colour."
    fake.scripted_add = [{"results": [
        {"id": "new-1", "event": "ADD", "memory": FACT, "hash": md5(FACT)},
        {"id": "new-2", "event": "ADD", "memory": other_text, "hash": md5(other_text)},
    ]}]
    monkeypatch.setattr(llm_provider, "memory", lambda cfg=None: fake)
    tr = copilot_transcript("s-copilot-new", start_time=new_start)
    tr.turn(FACT, "Applied the fix.")
    res = capture.capture_session("s-copilot-new", reason="flush:stop", cfg=copilot_cfg,
                                  repo=_repo(), hook_input=tr.hook_input())
    assert res["status"] == "semantic-succeeded", res
    assert res["memory_ids"] == ["new-1", "new-2"]

    assert fake_qdrant.points["new-1"]["archived"] is True
    assert fake_qdrant.points["new-1"]["superseded_by"] == "survivor-1"
    # the other memory of the flush is still processed normally
    assert fake_qdrant.points["new-2"].get("archived") is not True
    assert fake_qdrant.points["new-2"]["encounter_count"] == 1
    survivor = fake_qdrant.points["survivor-1"]
    assert survivor["encounter_count"] == 2
    assert survivor["last_seen_at"] == new_start

    led = ledger.open_ledger(copilot_cfg)
    try:
        con = ledger_con(led)
        enc = con.execute(
            "SELECT machine_id, session_id, encounter_source, counted, new_memory_id "
            "FROM memory_encounters WHERE memory_id='survivor-1'").fetchone()
        assert enc is not None
        assert tuple(enc) == (copilot_cfg.machine_id, "s-copilot-new",
                              "capture_dedupe", 1, "new-1")
        state = con.execute(
            "SELECT owner_machine_id, origin_session_id, origin_session_start "
            "FROM memory_state WHERE memory_id='survivor-1'").fetchone()
        assert state is not None
        assert tuple(state) == (claude_cfg.machine_id, "s-claude-old", old_start)
        assert con.execute(
            "SELECT COUNT(*) FROM memory_encounters WHERE memory_id='new-2'"
        ).fetchone()[0] == 0
    finally:
        _close_ledger(led)


# ================================================================ TC-DRM-08 conflict guard


def test_tc_drm_08_conflicting_port_is_never_reinforced_and_writes_possible_conflict_edge(
        make_cfg, fake_qdrant, copilot_transcript, monkeypatch):
    """TC-DRM-08 (DRM-2.5): port 6333 vs 6334 never reinforces; possible_conflict edge written."""
    seed_text = "Point the Qdrant client at port 6333 on localhost."
    new_text = "Point the Qdrant client at port 6334 on localhost."
    s = _duplicate_scenario(
        make_cfg, fake_qdrant, copilot_transcript, monkeypatch,
        seed_text=seed_text, new_text=new_text, user_text=new_text, score=0.99)
    assert s.res["status"] == "semantic-succeeded", s.res
    survivor = s.qdrant.points["survivor-1"]
    assert survivor["encounter_count"] == 1
    assert survivor["last_seen_at"] == survivor["session_start"]
    assert survivor["first_seen_at"] == survivor["session_start"]
    assert "rev" not in survivor or survivor["rev"] == 0
    assert s.qdrant.points["new-1"].get("archived") is not True
    assert _ledger_counts(s.cfg)["encounters"] == 0
    led = _open_ledger(s.cfg)
    try:
        con = ledger_con(led)
        edges = con.execute(
            "SELECT src_memory_id, relation, dst_memory_id, user_id FROM memory_edges"
        ).fetchall()
        assert [tuple(r) for r in edges] == [
            ("new-1", "possible_conflict", "survivor-1", s.cfg.user_id)]
    finally:
        _close_ledger(led)


def test_tc_drm_08_negation_polarity_conflict_never_reinforces(
        make_cfg, fake_qdrant, copilot_transcript, monkeypatch):
    """TC-DRM-08 (DRM-2.5): 'enabled' vs 'disabled' never reinforces; edge recorded."""
    seed_text = "Auto-reload is enabled for the adapter workspace."
    new_text = "Auto-reload is disabled for the adapter workspace."
    s = _duplicate_scenario(
        make_cfg, fake_qdrant, copilot_transcript, monkeypatch,
        seed_text=seed_text, new_text=new_text, user_text=new_text, score=0.98)
    survivor = s.qdrant.points["survivor-1"]
    assert survivor["encounter_count"] == 1
    assert "rev" not in survivor or survivor["rev"] == 0
    assert s.qdrant.points["new-1"].get("archived") is not True
    led = _open_ledger(s.cfg)
    try:
        edges = ledger_con(led).execute(
            "SELECT src_memory_id, relation, dst_memory_id FROM memory_edges").fetchall()
        assert [tuple(r) for r in edges] == [("new-1", "possible_conflict", "survivor-1")]
        assert ledger_con(led).execute(
            "SELECT COUNT(*) FROM memory_encounters").fetchone()[0] == 0
    finally:
        _close_ledger(led)


def test_drm_2_5_conflicting_best_candidate_skipped_next_candidate_reinforced(
        make_cfg, fake_qdrant):
    """DRM-2.5: walk candidates by descending score; skip conflicting ones, reinforce next."""
    from mem0_adapter import reinforce, provenance

    cfg = _direct_cfg(make_cfg)
    now = now_utc()
    old = iso(now - timedelta(days=10))
    new_text = "Point the Qdrant client at port 6334 on localhost."
    conflict_text = "Point the Qdrant client at port 6333 on localhost."
    ok_text = new_text  # identical text: no new entities -> DUPLICATE -> archived
    reg = provenance.open_registry(cfg)
    try:
        _seed_survivor(fake_qdrant, reg, cfg, mid="conflict-1", text=conflict_text,
                       session_id="s-c1", session_start=old, created_at=old)
        _seed_survivor(fake_qdrant, reg, cfg, mid="ok-1", text=ok_text,
                       session_id="s-c2", session_start=old, created_at=old)
    finally:
        reg.close()
    _add_point(fake_qdrant, cfg, "new-1", new_text, created_at=iso(now))
    searcher = _StaticSearcher([
        _cand("conflict-1", conflict_text, score=0.98, created_at=old),
        _cand("ok-1", ok_text, score=0.93, created_at=old),
    ])
    res = reinforce.run_pass(
        cfg, new_memories=[{"id": "new-1", "text": new_text}], session_id="s-new",
        machine_id=cfg.machine_id, session_start=iso(now), messages=[], store=None,
        repo=_repo(), searcher=searcher)
    assert res["archived_ids"] == ["new-1"]
    assert fake_qdrant.points["new-1"]["superseded_by"] == "ok-1"
    assert fake_qdrant.points["ok-1"]["encounter_count"] == 2
    assert fake_qdrant.points["conflict-1"]["encounter_count"] == 1
    led = _open_ledger(cfg)
    try:
        con = ledger_con(led)
        edges = con.execute(
            "SELECT src_memory_id, relation, dst_memory_id FROM memory_edges").fetchall()
        assert [tuple(r) for r in edges] == [("new-1", "possible_conflict", "conflict-1")]
        encs = con.execute(
            "SELECT memory_id FROM memory_encounters WHERE counted=1").fetchall()
        assert {r[0] for r in encs} == {"ok-1"}
    finally:
        _close_ledger(led)


# ================================================================ TC-DRM-09 recurrence with delta


def test_tc_drm_09_recurrence_with_new_cli_flag_writes_edge_and_keeps_both_active(
        make_cfg, fake_qdrant, copilot_transcript, monkeypatch):
    """TC-DRM-09 (DRM-2.6): RECURRENCE_WITH_DELTA keeps both points active, edge + reinforce."""
    seed_text = LOCK_FACT
    new_text = LOCK_FACT + " Pass `--verbose` when running the helper."
    s = _duplicate_scenario(
        make_cfg, fake_qdrant, copilot_transcript, monkeypatch,
        seed_text=seed_text, new_text=new_text, user_text=new_text, score=0.93,
        cfg_json={"reinforce": {"enabled": True, "cosine": 0.90}})
    assert s.res["status"] == "semantic-succeeded", s.res
    new = s.qdrant.points["new-1"]
    assert new.get("archived") is not True
    assert new["encounter_count"] == 1
    assert new["data"] == new_text
    survivor = s.qdrant.points["survivor-1"]
    assert survivor["encounter_count"] == 2
    assert survivor["last_seen_at"] == s.session_start
    assert survivor["first_seen_at"] == survivor["session_start"]
    led = _open_ledger(s.cfg)
    try:
        con = ledger_con(led)
        edges = con.execute(
            "SELECT src_memory_id, relation, dst_memory_id FROM memory_edges").fetchall()
        assert [tuple(r) for r in edges] == [("new-1", "recurrence_of", "survivor-1")]
        encs = con.execute(
            "SELECT memory_id, encounter_source, counted, new_memory_id "
            "FROM memory_encounters").fetchall()
        assert [tuple(r) for r in encs] == [
            ("survivor-1", "capture_dedupe", 1, "new-1")]
        assert con.execute(
            "SELECT COUNT(*) FROM memory_state WHERE memory_id='new-1' AND archived=1"
        ).fetchone()[0] == 0
    finally:
        _close_ledger(led)


def test_drm_2_6_no_match_leaves_everything_untouched(
        make_cfg, fake_qdrant, copilot_transcript, monkeypatch):
    """DRM-2.6: NO_MATCH (all candidates under the cosine threshold) does nothing."""
    s = _duplicate_scenario(
        make_cfg, fake_qdrant, copilot_transcript, monkeypatch, score=0.5)
    assert s.res["status"] == "semantic-succeeded", s.res
    assert s.qdrant.points["new-1"].get("archived") is not True
    survivor = s.qdrant.points["survivor-1"]
    assert survivor["encounter_count"] == 1
    assert "rev" not in survivor
    assert s.qdrant.set_payload_calls == []
    assert _ledger_counts(s.cfg) == {"encounters": 0, "edges": 0, "state": 0}


# ================================================================ TC-DRM-10 encounter_source


def test_tc_drm_10_injected_assistant_paraphrase_is_recall_echo(
        make_cfg, fake_qdrant, copilot_transcript, monkeypatch):
    """TC-DRM-10 (DRM-2.7, DRM-2.8): injected survivor + no user evidence -> recall_echo."""
    seed_text = "Delete the stale Qdrant lock file to stop the Windows service crash-loop."
    s = _duplicate_scenario(
        make_cfg, fake_qdrant, copilot_transcript, monkeypatch,
        seed_text=seed_text, new_text=seed_text,
        user_text="The service keeps restarting, can you help?",
        assistant_text="Try removing the stale lock file from the Qdrant data directory.",
        injected=[("survivor-1", seed_text)],
        seed_extra={"decay_factor": 0.5})
    survivor = s.qdrant.points["survivor-1"]
    assert survivor["encounter_count"] == 1
    assert survivor["first_seen_at"] == survivor["session_start"]
    assert survivor["last_seen_at"] == survivor["session_start"]
    assert survivor["decay_factor"] == 0.5  # not reset: the encounter was not counted
    assert survivor.get("rev", 0) >= 1      # the payload is still patched (rev bump)
    assert s.qdrant.points["new-1"]["archived"] is True
    led = _open_ledger(s.cfg)
    try:
        con = ledger_con(led)
        rows = con.execute(
            "SELECT encounter_source, counted FROM memory_encounters "
            "WHERE memory_id='survivor-1'").fetchall()
        assert [tuple(r) for r in rows] == [("recall_echo", 0)]
        state = con.execute(
            "SELECT encounter_count, first_seen_at, last_seen_at FROM memory_state "
            "WHERE memory_id='survivor-1'").fetchone()
        assert state is not None
        assert tuple(state) == (1, survivor["session_start"], survivor["session_start"])
    finally:
        _close_ledger(led)


def test_tc_drm_10_injected_with_user_evidence_counts_capture_dedupe(
        make_cfg, fake_qdrant, copilot_transcript, monkeypatch):
    """TC-DRM-10 (DRM-2.7, DRM-2.8): injected survivor + user pasted the error -> counted."""
    seed_text = "The Jenkins crumb request returns HTTP 403 until the crumb header is cached."
    user_text = "The Jenkins call fails again with HTTP 403, please check."
    s = _duplicate_scenario(
        make_cfg, fake_qdrant, copilot_transcript, monkeypatch,
        seed_text=seed_text, new_text=seed_text, user_text=user_text,
        assistant_text="Checking the crumb cache.", score=0.96,
        injected=[("survivor-1", seed_text)], seed_extra={"decay_factor": 0.5})
    survivor = s.qdrant.points["survivor-1"]
    assert survivor["encounter_count"] == 2
    assert survivor["last_seen_at"] == s.session_start
    assert survivor["first_seen_at"] == survivor["session_start"]
    assert survivor["decay_factor"] == 1.0  # counted -> decay reset
    led = _open_ledger(s.cfg)
    try:
        rows = ledger_con(led).execute(
            "SELECT encounter_source, counted FROM memory_encounters "
            "WHERE memory_id='survivor-1'").fetchall()
        assert [tuple(r) for r in rows] == [("capture_dedupe", 1)]
    finally:
        _close_ledger(led)


def test_tc_drm_10_not_injected_reinforces_as_counted_capture_dedupe(
        make_cfg, fake_qdrant, copilot_transcript, monkeypatch):
    """TC-DRM-10 (DRM-2.7): survivor not injected -> counted capture_dedupe row."""
    s = _duplicate_scenario(make_cfg, fake_qdrant, copilot_transcript, monkeypatch)
    survivor = s.qdrant.points["survivor-1"]
    assert survivor["encounter_count"] == 2
    assert survivor["last_seen_at"] == s.session_start
    led = _open_ledger(s.cfg)
    try:
        rows = ledger_con(led).execute(
            "SELECT encounter_source, counted FROM memory_encounters "
            "WHERE memory_id='survivor-1'").fetchall()
        assert [tuple(r) for r in rows] == [("capture_dedupe", 1)]
    finally:
        _close_ledger(led)


# ================================================================ DRM-2.7 revalidation / origin fallback


def test_drm_2_7_revalidation_skips_missing_survivor(make_cfg, fake_qdrant):
    """DRM-2.7 step 1: S missing at re-read -> skip this memory without any write."""
    from mem0_adapter import reinforce

    cfg = _direct_cfg(make_cfg)
    _add_point(fake_qdrant, cfg, "new-1", FACT, created_at=utc_iso())
    old = utc_iso(-100)
    searcher = _StaticSearcher([_cand("ghost", FACT, created_at=old)])
    res = reinforce.run_pass(
        cfg, new_memories=[{"id": "new-1", "text": FACT}], session_id="s-new",
        machine_id=cfg.machine_id, session_start=utc_iso(), messages=[], store=None,
        repo=_repo(), searcher=searcher)
    assert res["archived_ids"] == []
    assert fake_qdrant.set_payload_calls == []
    assert fake_qdrant.points["new-1"].get("archived") is not True
    assert _ledger_counts(cfg) == {"encounters": 0, "edges": 0, "state": 0}


def test_drm_2_7_revalidation_skips_archived_survivor(make_cfg, fake_qdrant):
    """DRM-2.7 step 1: S archived between search and lock -> skip, no write."""
    from mem0_adapter import reinforce

    cfg = _direct_cfg(make_cfg)
    old = utc_iso(-100)
    _add_point(fake_qdrant, cfg, "survivor-1", FACT, created_at=old,
               archived=True)
    _add_point(fake_qdrant, cfg, "new-1", FACT, created_at=utc_iso())
    searcher = _StaticSearcher([_cand("survivor-1", FACT, created_at=old,
                                      archived=True)])
    res = reinforce.run_pass(
        cfg, new_memories=[{"id": "new-1", "text": FACT}], session_id="s-new",
        machine_id=cfg.machine_id, session_start=utc_iso(), messages=[], store=None,
        repo=_repo(), searcher=searcher)
    assert res["archived_ids"] == []
    assert fake_qdrant.set_payload_calls == []
    assert fake_qdrant.points["new-1"].get("archived") is not True
    assert _ledger_counts(cfg) == {"encounters": 0, "edges": 0, "state": 0}


@pytest.mark.parametrize("new_state", ["missing", "archived"])
def test_drm_2_7_revalidation_skips_missing_or_archived_new_memory(
        make_cfg, fake_qdrant, new_state):
    """DRM-2.7 step 1: N missing or already archived -> skip, survivor untouched."""
    from mem0_adapter import reinforce

    cfg = _direct_cfg(make_cfg)
    old = utc_iso(-100)
    _add_point(fake_qdrant, cfg, "survivor-1", FACT, created_at=old)
    if new_state == "archived":
        _add_point(fake_qdrant, cfg, "new-1", FACT, created_at=utc_iso(),
                   archived=True)
    searcher = _StaticSearcher([_cand("survivor-1", FACT, created_at=old)])
    res = reinforce.run_pass(
        cfg, new_memories=[{"id": "new-1", "text": FACT}], session_id="s-new",
        machine_id=cfg.machine_id, session_start=utc_iso(), messages=[], store=None,
        repo=_repo(), searcher=searcher)
    assert res["archived_ids"] == []
    assert fake_qdrant.set_payload_calls == []
    assert fake_qdrant.points["survivor-1"]["encounter_count"] == 1
    assert "rev" not in fake_qdrant.points["survivor-1"]
    assert _ledger_counts(cfg) == {"encounters": 0, "edges": 0, "state": 0}


def test_drm_2_7_origin_falls_back_to_payload_when_registry_row_missing(
        make_cfg, fake_qdrant):
    """DRM-2.7 step 3: origin machine/session/start come from the payload when no registry row."""
    from mem0_adapter import reinforce

    cfg = _direct_cfg(make_cfg)
    old = "2026-01-01T00:00:00Z"
    _add_point(fake_qdrant, cfg, "survivor-1", FACT, created_at=old,
               session_id="s-payload", session_start=old, first_seen_at=old,
               last_seen_at=old, machine=cfg.machine_id)
    _add_point(fake_qdrant, cfg, "new-1", FACT, created_at=utc_iso())
    searcher = _StaticSearcher([_cand("survivor-1", FACT, created_at=old,
                                      session_id="s-payload")])
    res = reinforce.run_pass(
        cfg, new_memories=[{"id": "new-1", "text": FACT}], session_id="s-new",
        machine_id=cfg.machine_id, session_start=utc_iso(), messages=[], store=None,
        repo=_repo(), searcher=searcher)
    assert res["archived_ids"] == ["new-1"]
    survivor = fake_qdrant.points["survivor-1"]
    assert survivor["encounter_count"] == 2
    led = _open_ledger(cfg)
    try:
        state = ledger_con(led).execute(
            "SELECT owner_machine_id, origin_session_id, origin_session_start "
            "FROM memory_state WHERE memory_id='survivor-1'").fetchone()
        assert state is not None
        assert tuple(state) == (cfg.machine_id, "s-payload", old)
    finally:
        _close_ledger(led)


def test_drm_2_7_origin_session_start_falls_back_to_payload_created_at(
        make_cfg, fake_qdrant):
    """DRM-2.7 step 3: with no session_start anywhere, created_at is the origin start."""
    from mem0_adapter import reinforce

    cfg = _direct_cfg(make_cfg)
    old = "2026-01-01T00:00:00Z"
    new_start = utc_iso()
    payload = _add_point(fake_qdrant, cfg, "survivor-1", FACT, created_at=old,
                         session_id="s-payload", machine=cfg.machine_id)
    payload.pop("session_start", None)
    payload.pop("first_seen_at", None)
    payload.pop("last_seen_at", None)
    _add_point(fake_qdrant, cfg, "new-1", FACT, created_at=new_start)
    searcher = _StaticSearcher([_cand("survivor-1", FACT, created_at=old,
                                      session_id="s-payload")])
    res = reinforce.run_pass(
        cfg, new_memories=[{"id": "new-1", "text": FACT}], session_id="s-new",
        machine_id=cfg.machine_id, session_start=new_start, messages=[], store=None,
        repo=_repo(), searcher=searcher)
    assert res["archived_ids"] == ["new-1"]
    survivor = fake_qdrant.points["survivor-1"]
    assert survivor["first_seen_at"] == old
    assert survivor["last_seen_at"] == new_start
    led = _open_ledger(cfg)
    try:
        state = ledger_con(led).execute(
            "SELECT origin_session_start, encounter_count FROM memory_state "
            "WHERE memory_id='survivor-1'").fetchone()
        assert state is not None
        assert tuple(state) == (old, 2)
    finally:
        _close_ledger(led)


# ================================================================ TC-DRM-11 recall-observed refresh


def test_tc_drm_11_recall_observed_counts_and_updates_survivor(
        make_cfg, fake_qdrant, copilot_transcript, monkeypatch):
    """TC-DRM-11 (DRM-2.10): recalled memory + user error string, extraction empty -> counted."""
    seed_text = "The Jenkins crumb request returns HTTP 403 until the crumb header is cached."
    user_text = "The Jenkins call fails again with HTTP 403, please check."
    s = _duplicate_scenario(
        make_cfg, fake_qdrant, copilot_transcript, monkeypatch,
        seed_text=seed_text, user_text=user_text,
        assistant_text="Checking the crumb cache.",
        scripted_add=[{"results": []}], injected=[("survivor-1", seed_text)],
        seed_extra={"decay_factor": 0.5})
    assert s.res["status"] == "semantic-succeeded", s.res
    assert s.res["memory_count"] == 0
    survivor = s.qdrant.points["survivor-1"]
    assert survivor["encounter_count"] == 2
    assert survivor["last_seen_at"] == s.session_start
    assert survivor["first_seen_at"] == survivor["session_start"]
    assert survivor["decay_factor"] == 1.0
    assert survivor.get("rev", 0) >= 1
    led = _open_ledger(s.cfg)
    try:
        con = ledger_con(led)
        rows = con.execute(
            "SELECT encounter_source, counted, machine_id, session_id, seen_at, user_id "
            "FROM memory_encounters WHERE memory_id='survivor-1'").fetchall()
        assert len(rows) == 1
        assert tuple(rows[0]) == ("recall_observed", 1, s.cfg.machine_id,
                                  s.session_id, s.session_start, s.cfg.user_id)
        state = con.execute(
            "SELECT encounter_count, archived, first_seen_at, last_seen_at "
            "FROM memory_state WHERE memory_id='survivor-1'").fetchone()
        assert state is not None
        assert tuple(state) == (2, 0, survivor["session_start"], s.session_start)
    finally:
        _close_ledger(led)


def test_drm_2_10_observe_skips_orientation_synthetic_ids(
        make_cfg, fake_qdrant, copilot_transcript, monkeypatch):
    """DRM-2.10: injected ids starting with 'orientation:' are skipped even if a point exists."""
    seed_text = "The Jenkins crumb request returns HTTP 403 until the crumb header is cached."
    user_text = "The Jenkins call fails again with HTTP 403, please check."
    synthetic = {"data": seed_text, "user_id": "test-user", "origin": "live",
                 "session_id": "s-old", "session_start": utc_iso(-100),
                 "first_seen_at": utc_iso(-100), "last_seen_at": utc_iso(-100),
                 "encounter_count": 1}
    s = _duplicate_scenario(
        make_cfg, fake_qdrant, copilot_transcript, monkeypatch,
        seed_text=seed_text, user_text=user_text,
        scripted_add=[{"results": []}],
        injected=[("orientation:deadbeef", seed_text)],
        extra_points={"orientation:deadbeef": synthetic})
    assert s.res["status"] == "semantic-succeeded", s.res
    assert _ledger_counts(s.cfg)["encounters"] == 0
    assert s.qdrant.points["orientation:deadbeef"] == synthetic
    assert s.qdrant.set_payload_calls == []


def test_drm_2_10_observe_disabled_when_recall_observed_false(
        make_cfg, fake_qdrant, copilot_transcript, monkeypatch):
    """DRM-2.10: reinforce.recall_observed=false disables the observe pass."""
    seed_text = "The Jenkins crumb request returns HTTP 403 until the crumb header is cached."
    user_text = "The Jenkins call fails again with HTTP 403, please check."
    s = _duplicate_scenario(
        make_cfg, fake_qdrant, copilot_transcript, monkeypatch,
        seed_text=seed_text, user_text=user_text,
        cfg_json={"reinforce": {"enabled": True, "recall_observed": False}},
        scripted_add=[{"results": []}], injected=[("survivor-1", seed_text)])
    assert s.qdrant.points["survivor-1"]["encounter_count"] == 1
    assert s.qdrant.set_payload_calls == []
    assert _ledger_counts(s.cfg)["encounters"] == 0


def test_drm_2_10_observe_disabled_when_reinforce_disabled(
        make_cfg, fake_qdrant, copilot_transcript, monkeypatch):
    """DRM-2.10: observe_recalls only runs when reinforce.enabled is true."""
    seed_text = "The Jenkins crumb request returns HTTP 403 until the crumb header is cached."
    user_text = "The Jenkins call fails again with HTTP 403, please check."
    s = _duplicate_scenario(
        make_cfg, fake_qdrant, copilot_transcript, monkeypatch,
        seed_text=seed_text, user_text=user_text,
        cfg_json={"reinforce": {"enabled": False}},
        scripted_add=[{"results": []}], injected=[("survivor-1", seed_text)])
    assert s.res["status"] == "semantic-succeeded", s.res
    assert s.qdrant.points["survivor-1"]["encounter_count"] == 1
    assert s.qdrant.set_payload_calls == []
    assert not (Path(s.cfg.data_dir).parent / "shared" / "memory-ledger.db").exists()


def test_drm_2_10_observe_skips_ids_already_reinforced_in_flush(
        make_cfg, fake_qdrant, copilot_transcript, monkeypatch):
    """DRM-2.10: skip_ids holds survivors run_pass already reinforced in this flush."""
    seed_text = "The Jenkins crumb request returns HTTP 403 until the crumb header is cached."
    user_text = "The Jenkins call fails again with HTTP 403, please check."
    s = _duplicate_scenario(
        make_cfg, fake_qdrant, copilot_transcript, monkeypatch,
        seed_text=seed_text, new_text=seed_text, user_text=user_text,
        injected=[("survivor-1", seed_text)])
    survivor = s.qdrant.points["survivor-1"]
    assert survivor["encounter_count"] == 2  # not 3
    led = _open_ledger(s.cfg)
    try:
        rows = ledger_con(led).execute(
            "SELECT encounter_source, counted FROM memory_encounters "
            "WHERE memory_id='survivor-1'").fetchall()
        assert [tuple(r) for r in rows] == [("capture_dedupe", 1)]
    finally:
        _close_ledger(led)


@pytest.mark.parametrize("flag,value", [
    ("archived", True),
    ("origin", "dream"),
])
def test_drm_2_10_observe_skips_archived_and_dream_points(
        make_cfg, fake_qdrant, copilot_transcript, monkeypatch, flag, value):
    """DRM-2.10: archived and origin='dream' points are skipped by observe_recalls."""
    seed_text = "The Jenkins crumb request returns HTTP 403 until the crumb header is cached."
    user_text = "The Jenkins call fails again with HTTP 403, please check."
    point = {"data": seed_text, "user_id": "test-user", "session_id": "s-old",
             "session_start": utc_iso(-100), "first_seen_at": utc_iso(-100),
             "last_seen_at": utc_iso(-100), "encounter_count": 1,
             "created_at": utc_iso(-100), "origin": "live", flag: value}
    if flag == "archived":
        point["dream_state"] = "archived"
    else:
        point["dream_state"] = "active"
    s = _duplicate_scenario(
        make_cfg, fake_qdrant, copilot_transcript, monkeypatch,
        seed_text=seed_text, user_text=user_text,
        scripted_add=[{"results": []}],
        injected=[("special-1", seed_text)],
        extra_points={"special-1": point})
    assert s.res["status"] == "semantic-succeeded", s.res
    assert s.qdrant.points["special-1"]["encounter_count"] == 1
    assert s.qdrant.set_payload_calls == []
    assert _ledger_counts(s.cfg)["encounters"] == 0


def test_drm_2_10_observe_requires_user_evidence(
        make_cfg, fake_qdrant, copilot_transcript, monkeypatch):
    """DRM-2.8/2.10: no user evidence in the flush -> no recall_observed row."""
    seed_text = "The Jenkins crumb request returns HTTP 403 until the crumb header is cached."
    s = _duplicate_scenario(
        make_cfg, fake_qdrant, copilot_transcript, monkeypatch,
        seed_text=seed_text, user_text="Completely unrelated question about lunch.",
        scripted_add=[{"results": []}], injected=[("survivor-1", seed_text)])
    assert s.qdrant.points["survivor-1"]["encounter_count"] == 1
    assert s.qdrant.set_payload_calls == []
    assert _ledger_counts(s.cfg)["encounters"] == 0


def test_drm_2_10_observe_skips_missing_point_silently(
        make_cfg, fake_qdrant, copilot_transcript, monkeypatch):
    """DRM-2.10: an injected id with no Qdrant point is skipped without failing the flush."""
    seed_text = "The Jenkins crumb request returns HTTP 403 until the crumb header is cached."
    user_text = "The Jenkins call fails again with HTTP 403, please check."
    s = _duplicate_scenario(
        make_cfg, fake_qdrant, copilot_transcript, monkeypatch,
        seed_text=seed_text, user_text=user_text,
        scripted_add=[{"results": []}],
        injected=[("ghost-injected", seed_text)])
    assert s.res["status"] == "semantic-succeeded", s.res
    assert _ledger_counts(s.cfg)["encounters"] == 0


# ================================================================ TC-DRM-12 capture-level idempotency


def test_tc_drm_12_three_flushes_one_session_single_encounter(
        make_cfg, fake_qdrant, copilot_transcript, monkeypatch):
    """TC-DRM-12 (DRM-2.9): three flushes of one session produce exactly one counted encounter."""
    from mem0_adapter import capture, llm_provider, local_swap, provenance

    cfg = _direct_cfg(make_cfg)
    now = now_utc()
    old = iso(now - timedelta(days=60))
    new_start = iso(now)
    repo = _repo()
    registry = provenance.open_registry(cfg)
    try:
        _seed_survivor(fake_qdrant, registry, cfg, session_start=old, created_at=old)
    finally:
        registry.close()
    searcher = FakeSearcher(qdrant=fake_qdrant, default_score=0.96)
    monkeypatch.setattr(local_swap, "searcher", lambda cfg=None: searcher)
    fake = FakeMemory(fake_qdrant)
    monkeypatch.setattr(llm_provider, "memory", lambda cfg=None: fake)
    tr = copilot_transcript("s-flush3", start_time=new_start)
    for _ in range(3):
        tr.turn(FACT, "Applied the fix.")
        res = capture.capture_session("s-flush3", reason="flush:stop", cfg=cfg, repo=repo,
                                      hook_input=tr.hook_input())
        assert res["status"] == "semantic-succeeded", res
    # every duplicate new point is archived against the one survivor
    for mid in ("mem-1", "mem-2", "mem-3"):
        assert fake_qdrant.points[mid]["archived"] is True
        assert fake_qdrant.points[mid]["superseded_by"] == "survivor-1"
    survivor = fake_qdrant.points["survivor-1"]
    assert survivor["encounter_count"] == 2
    assert survivor["last_seen_at"] == new_start
    assert survivor["first_seen_at"] == old
    led = _open_ledger(cfg)
    try:
        rows = ledger_con(led).execute(
            "SELECT encounter_source, counted FROM memory_encounters "
            "WHERE memory_id='survivor-1'").fetchall()
        assert [tuple(r) for r in rows] == [("capture_dedupe", 1)]
    finally:
        _close_ledger(led)


# ================================================================ TC-DRM-13 exclusions and concurrency


def test_tc_drm_13_archived_and_dream_points_never_chosen_as_survivors(
        make_cfg, fake_qdrant, copilot_transcript, monkeypatch):
    """TC-DRM-13 (DRM-2.4, DRM-2.7, DRM-9.1): archived and origin='dream' points are skipped."""
    from mem0_adapter import capture, llm_provider, local_swap, provenance

    cfg = _direct_cfg(make_cfg)
    now = now_utc()
    new_start = iso(now)
    old = iso(now - timedelta(days=60))
    repo = _repo()
    reg = provenance.open_registry(cfg)
    try:
        _seed_survivor(fake_qdrant, reg, cfg, mid="active-1", text=FACT,
                       session_id="s-active-old", session_start=old, created_at=old)
        _seed_survivor(fake_qdrant, reg, cfg, mid="arch-1", text=LOCK_FACT,
                       session_id="s-arch-old", session_start=old, created_at=old,
                       extra={"archived": True, "dream_state": "archived"})
        _seed_survivor(fake_qdrant, reg, cfg, mid="dream-1", text=LOCK_FACT,
                       session_id="s-dream-old", session_start=old, created_at=old,
                       extra={"origin": "dream", "dream_state": "active",
                              "category": "synthesized_knowledge"})
    finally:
        reg.close()

    def score_fn(text, pid, payload):
        if pid in ("arch-1", "dream-1", "new-1"):
            return 0.99
        if pid == "active-1":
            return 0.93
        return 0.2

    searcher = FakeSearcher(qdrant=fake_qdrant, score_fn=score_fn)
    monkeypatch.setattr(local_swap, "searcher", lambda cfg=None: searcher)
    fake = FakeMemory(fake_qdrant)
    fake.scripted_add = [{"results": [{"id": "new-1", "event": "ADD",
                                       "memory": FACT, "hash": md5(FACT)}]}]
    monkeypatch.setattr(llm_provider, "memory", lambda cfg=None: fake)
    tr = copilot_transcript("s-new", start_time=new_start)
    tr.turn(FACT, "Applied the fix.")
    res = capture.capture_session("s-new", reason="flush:stop", cfg=cfg, repo=repo,
                                  hook_input=tr.hook_input())
    assert res["status"] == "semantic-succeeded", res
    assert fake_qdrant.points["new-1"]["archived"] is True
    assert fake_qdrant.points["new-1"]["superseded_by"] == "active-1"
    assert fake_qdrant.points["active-1"]["encounter_count"] == 2
    for untouched in ("arch-1", "dream-1"):
        assert "rev" not in fake_qdrant.points[untouched]
        assert fake_qdrant.points[untouched]["encounter_count"] == 1
    call = searcher.calls[-1]
    assert call["exclude_archived"] is True
    assert call["exclude_origins"] == ("dream",)
    assert call["filters"] == {"user_id": cfg.user_id}
    led = _open_ledger(cfg)
    try:
        mids = {r[0] for r in ledger_con(led).execute(
            "SELECT memory_id FROM memory_encounters").fetchall()}
        assert mids == {"active-1"}
    finally:
        _close_ledger(led)


def test_drm_2_4_no_active_candidate_leaves_new_active(
        make_cfg, fake_qdrant, copilot_transcript, monkeypatch):
    """DRM-2.4: when only archived/dream candidates exist, the new memory stays active."""
    from mem0_adapter import capture, llm_provider, local_swap, provenance

    cfg = _direct_cfg(make_cfg)
    now = now_utc()
    old = iso(now - timedelta(days=60))
    reg = provenance.open_registry(cfg)
    try:
        _seed_survivor(fake_qdrant, reg, cfg, mid="arch-1", text=LOCK_FACT,
                       session_id="s-arch", session_start=old, created_at=old,
                       extra={"archived": True, "dream_state": "archived"})
        _seed_survivor(fake_qdrant, reg, cfg, mid="dream-1", text=LOCK_FACT,
                       session_id="s-dream", session_start=old, created_at=old,
                       extra={"origin": "dream", "dream_state": "active"})
    finally:
        reg.close()
    searcher = FakeSearcher(qdrant=fake_qdrant, default_score=0.99)
    monkeypatch.setattr(local_swap, "searcher", lambda cfg=None: searcher)
    fake = FakeMemory(fake_qdrant)
    fake.scripted_add = [{"results": [{"id": "new-1", "event": "ADD",
                                       "memory": FACT, "hash": md5(FACT)}]}]
    monkeypatch.setattr(llm_provider, "memory", lambda cfg=None: fake)
    tr = copilot_transcript("s-new", start_time=iso(now))
    tr.turn(FACT, "Applied the fix.")
    res = capture.capture_session("s-new", reason="flush:stop", cfg=cfg, repo=_repo(),
                                  hook_input=tr.hook_input())
    assert res["status"] == "semantic-succeeded", res
    assert fake_qdrant.points["new-1"].get("archived") is not True
    assert fake_qdrant.set_payload_calls == []
    # the only candidate search returned was empty because both points were excluded
    call = searcher.calls[-1]
    assert call["exclude_archived"] is True and call["exclude_origins"] == ("dream",)
    assert _ledger_counts(cfg)["encounters"] == 0


def test_tc_drm_13_concurrent_flushes_older_active_newer_archived(
        make_cfg, fake_qdrant):
    """TC-DRM-13 (DRM-2.4, DRM-2.7): both flushes insert before either pass runs."""
    from mem0_adapter import reinforce, provenance

    cfg = _direct_cfg(make_cfg)
    now = now_utc()
    t_old = iso(now - timedelta(seconds=30))
    t_new = iso(now - timedelta(seconds=5))
    old_start = iso(now - timedelta(days=1))
    new_start = iso(now)
    fact = LOCK_FACT
    reg = provenance.open_registry(cfg)
    try:
        seed_session_row(reg, cfg.machine_id, "s-old", session_start=old_start)
        reg.link_memory("old-1", cfg.machine_id, "s-old", event_range=[0, 1],
                        text_hash=md5(fact))
        backdate_memory_created(reg, "old-1", t_old)
        seed_session_row(reg, cfg.machine_id, "s-new", session_start=new_start)
        reg.link_memory("new-1", cfg.machine_id, "s-new", event_range=[0, 1],
                        text_hash=md5(fact))
        backdate_memory_created(reg, "new-1", t_new)
    finally:
        reg.close()
    _add_point(fake_qdrant, cfg, "old-1", fact, created_at=t_old,
               session_id="s-old", session_start=old_start)
    _add_point(fake_qdrant, cfg, "new-1", fact, created_at=t_new,
               session_id="s-new", session_start=new_start)
    searcher = FakeSearcher(qdrant=fake_qdrant, default_score=0.97)
    # the older flush's pass runs while both points are active: the newer candidate
    # does not qualify as strictly older, so nothing is archived from that pass.
    res_old = reinforce.run_pass(
        cfg, new_memories=[{"id": "old-1", "text": fact}], session_id="s-old",
        machine_id=cfg.machine_id, session_start=old_start,
        messages=[{"role": "user", "content": fact}], store=None, repo=_repo(),
        searcher=searcher)
    assert res_old["archived_ids"] == []
    assert fake_qdrant.points["old-1"].get("archived") is not True
    # the newer flush's pass archives itself against the older survivor.
    res_new = reinforce.run_pass(
        cfg, new_memories=[{"id": "new-1", "text": fact}], session_id="s-new",
        machine_id=cfg.machine_id, session_start=new_start,
        messages=[{"role": "user", "content": fact}], store=None, repo=_repo(),
        searcher=searcher)
    assert res_new["archived_ids"] == ["new-1"]
    assert fake_qdrant.points["new-1"]["archived"] is True
    assert fake_qdrant.points["new-1"]["superseded_by"] == "old-1"
    assert fake_qdrant.points["old-1"].get("archived") is not True
    assert fake_qdrant.points["old-1"]["encounter_count"] == 2
    active = {pid for pid, p in fake_qdrant.points.items()
              if p.get("archived") is not True}
    assert active == {"old-1"}
    led = _open_ledger(cfg)
    try:
        rows = ledger_con(led).execute(
            "SELECT memory_id, session_id, counted FROM memory_encounters").fetchall()
        assert [tuple(r) for r in rows] == [("old-1", "s-new", 1)]
    finally:
        _close_ledger(led)


# ================================================================ DRM-2.4 age ordering + scope + filters


def test_drm_2_4_candidate_newer_than_new_memory_is_not_reinforced(make_cfg, fake_qdrant):
    """DRM-2.4: only candidates strictly older than the new memory qualify (registry created_at)."""
    from mem0_adapter import reinforce, provenance

    cfg = _direct_cfg(make_cfg)
    now = now_utc()
    t_cand = iso(now - timedelta(seconds=5))
    t_new = iso(now - timedelta(seconds=30))
    reg = provenance.open_registry(cfg)
    try:
        seed_session_row(reg, cfg.machine_id, "s-cand", session_start=iso(now))
        reg.link_memory("cand-new", cfg.machine_id, "s-cand", event_range=[0, 1],
                        text_hash=md5(LOCK_FACT))
        backdate_memory_created(reg, "cand-new", t_cand)
        seed_session_row(reg, cfg.machine_id, "s-new", session_start=iso(now))
        reg.link_memory("new-1", cfg.machine_id, "s-new", event_range=[0, 1],
                        text_hash=md5(FACT))
        backdate_memory_created(reg, "new-1", t_new)
    finally:
        reg.close()
    _add_point(fake_qdrant, cfg, "cand-new", LOCK_FACT, created_at=t_cand,
               session_id="s-cand")
    _add_point(fake_qdrant, cfg, "new-1", FACT, created_at=t_new, session_id="s-new")
    searcher = FakeSearcher(qdrant=fake_qdrant, default_score=0.99)
    res = reinforce.run_pass(
        cfg, new_memories=[{"id": "new-1", "text": FACT}], session_id="s-new",
        machine_id=cfg.machine_id, session_start=iso(now), messages=[], store=None,
        repo=_repo(), searcher=searcher)
    assert res["archived_ids"] == []
    assert fake_qdrant.points["new-1"].get("archived") is not True
    assert fake_qdrant.points["cand-new"]["encounter_count"] == 1
    assert fake_qdrant.set_payload_calls == []
    assert _ledger_counts(cfg)["encounters"] == 0


@pytest.mark.parametrize("cand_id,new_id,expect_archive", [
    ("aaa-cand", "zzz-new", True),   # candidate id sorts first -> treated as older
    ("zzz-cand", "aaa-new", False),  # candidate id sorts after -> treated as newer
])
def test_drm_2_4_age_tie_uses_id_order(make_cfg, fake_qdrant, cand_id, new_id,
                                       expect_archive):
    """DRM-2.4: equal created_at is broken by id order (lower id is older)."""
    from mem0_adapter import reinforce, provenance

    cfg = _direct_cfg(make_cfg)
    stamp = utc_iso(-60)
    reg = provenance.open_registry(cfg)
    try:
        seed_session_row(reg, cfg.machine_id, "s-pair", session_start=utc_iso())
        for mid in (cand_id, new_id):
            reg.link_memory(mid, cfg.machine_id, "s-pair", event_range=[0, 1],
                            text_hash=md5(FACT))
            backdate_memory_created(reg, mid, stamp)
    finally:
        reg.close()
    _add_point(fake_qdrant, cfg, cand_id, FACT, created_at=stamp)
    _add_point(fake_qdrant, cfg, new_id, FACT, created_at=stamp)
    searcher = FakeSearcher(qdrant=fake_qdrant, default_score=0.99)
    res = reinforce.run_pass(
        cfg, new_memories=[{"id": new_id, "text": FACT}], session_id="s-pair",
        machine_id=cfg.machine_id, session_start=utc_iso(), messages=[], store=None,
        repo=_repo(), searcher=searcher)
    if expect_archive:
        assert res["archived_ids"] == [new_id]
        assert fake_qdrant.points[new_id]["archived"] is True
        assert fake_qdrant.points[new_id]["superseded_by"] == cand_id
        assert fake_qdrant.points[cand_id]["encounter_count"] == 2
    else:
        assert res["archived_ids"] == []
        assert fake_qdrant.points[new_id].get("archived") is not True
        assert fake_qdrant.points[cand_id]["encounter_count"] == 1
        assert fake_qdrant.set_payload_calls == []


def test_drm_2_4_age_falls_back_to_payload_created_at(make_cfg, fake_qdrant):
    """DRM-2.4: no registry row -> payload created_at decides age; newer payload skipped."""
    from mem0_adapter import reinforce, provenance

    cfg = _direct_cfg(make_cfg)
    now = now_utc()
    reg = provenance.open_registry(cfg)
    try:
        seed_session_row(reg, cfg.machine_id, "s-new", session_start=iso(now))
        reg.link_memory("new-1", cfg.machine_id, "s-new", event_range=[0, 1],
                        text_hash=md5(FACT))
        backdate_memory_created(reg, "new-1", iso(now))
    finally:
        reg.close()
    old = iso(now - timedelta(days=30))
    _add_point(fake_qdrant, cfg, "payload-old", FACT, created_at=old)
    _add_point(fake_qdrant, cfg, "new-1", FACT, created_at=iso(now))
    searcher = FakeSearcher(qdrant=fake_qdrant, default_score=0.99)
    res = reinforce.run_pass(
        cfg, new_memories=[{"id": "new-1", "text": FACT}], session_id="s-new",
        machine_id=cfg.machine_id, session_start=iso(now), messages=[], store=None,
        repo=_repo(), searcher=searcher)
    assert res["archived_ids"] == ["new-1"]
    assert fake_qdrant.points["new-1"]["superseded_by"] == "payload-old"
    assert fake_qdrant.points["payload-old"]["encounter_count"] == 2

    # a candidate with a newer payload created_at than the new registry row is skipped
    cfg2 = _direct_cfg(make_cfg, {"reinforce": {"enabled": True}})
    # separate registry/data dir via make_cfg name to avoid state bleed
    fake2 = FakeQdrantRest()
    reg2 = provenance.open_registry(cfg2)
    try:
        seed_session_row(reg2, cfg2.machine_id, "s-new2", session_start=iso(now))
        reg2.link_memory("new-2", cfg2.machine_id, "s-new2", event_range=[0, 1],
                         text_hash=md5(FACT))
        backdate_memory_created(reg2, "new-2", iso(now - timedelta(days=5)))
    finally:
        reg2.close()
    _add_point(fake2, cfg2, "payload-newer", FACT, created_at=iso(now))
    _add_point(fake2, cfg2, "new-2", FACT, created_at=iso(now - timedelta(days=5)))
    res2 = reinforce.run_pass(
        cfg2, new_memories=[{"id": "new-2", "text": FACT}], session_id="s-new2",
        machine_id=cfg2.machine_id, session_start=iso(now), messages=[], store=None,
        repo=_repo(), searcher=FakeSearcher(qdrant=fake2, default_score=0.99))
    assert res2["archived_ids"] == []
    assert fake2.points["new-2"].get("archived") is not True
    assert fake2.points["payload-newer"]["encounter_count"] == 1


def test_drm_2_4_ids_added_by_this_flush_are_excluded(make_cfg, fake_qdrant):
    """DRM-2.4: ids added by this flush are never candidates for each other."""
    from mem0_adapter import reinforce, provenance

    cfg = _direct_cfg(make_cfg)
    stamp = utc_iso(-60)
    reg = provenance.open_registry(cfg)
    try:
        seed_session_row(reg, cfg.machine_id, "s-new", session_start=utc_iso())
        for mid in ("new-a", "new-b"):
            reg.link_memory(mid, cfg.machine_id, "s-new", event_range=[0, 1],
                            text_hash=md5(FACT))
            backdate_memory_created(reg, mid, stamp)
    finally:
        reg.close()
    _add_point(fake_qdrant, cfg, "new-a", FACT, created_at=stamp)
    _add_point(fake_qdrant, cfg, "new-b", FACT, created_at=stamp)
    searcher = FakeSearcher(qdrant=fake_qdrant, default_score=0.99)
    res = reinforce.run_pass(
        cfg, new_memories=[{"id": "new-a", "text": FACT}, {"id": "new-b", "text": FACT}],
        session_id="s-new", machine_id=cfg.machine_id, session_start=utc_iso(),
        messages=[], store=None, repo=_repo(), searcher=searcher)
    assert res["archived_ids"] == []
    assert fake_qdrant.points["new-a"].get("archived") is not True
    assert fake_qdrant.points["new-b"].get("archived") is not True
    assert fake_qdrant.set_payload_calls == []
    assert _ledger_counts(cfg)["encounters"] == 0


def test_drm_2_4_user_scope_searches_all_projects(
        make_cfg, fake_qdrant, copilot_transcript, monkeypatch):
    """DRM-2.4: scope 'user' (default) finds survivors in other projects."""
    s = _duplicate_scenario(
        make_cfg, fake_qdrant, copilot_transcript, monkeypatch,
        cfg_json={"reinforce": {"enabled": True, "scope": "user"}},
        seed_extra={"project_id": "other-project"})
    assert s.qdrant.points["new-1"]["archived"] is True
    assert s.qdrant.points["survivor-1"]["encounter_count"] == 2
    assert s.searcher.calls[-1]["filters"] == {"user_id": s.cfg.user_id}


def test_drm_2_4_project_scope_adds_project_id_filter(
        make_cfg, fake_qdrant, copilot_transcript, monkeypatch):
    """DRM-2.4: scope 'project' adds project_id, so another project's survivor is invisible."""
    s = _duplicate_scenario(
        make_cfg, fake_qdrant, copilot_transcript, monkeypatch,
        cfg_json={"reinforce": {"enabled": True, "scope": "project"}},
        seed_extra={"project_id": "other-project"})
    assert s.searcher.calls[-1]["filters"] == {
        "user_id": s.cfg.user_id, "project_id": REPO_PROJECT}
    assert s.qdrant.points["new-1"].get("archived") is not True
    assert s.qdrant.points["survivor-1"]["encounter_count"] == 1


def test_drm_2_4_search_similar_uses_configured_cosine_and_max_candidates(
        make_cfg, fake_qdrant, copilot_transcript, monkeypatch):
    """DRM-2.4: search_similar limit/threshold/exclusions come from config and constants."""
    s = _duplicate_scenario(
        make_cfg, fake_qdrant, copilot_transcript, monkeypatch,
        cfg_json={"reinforce": {"enabled": True, "cosine": 0.93, "max_candidates": 3}},
        score=0.95)
    call = s.searcher.calls[-1]
    assert call["limit"] == 3
    assert call["threshold"] == pytest.approx(0.93)
    assert call["exclude_archived"] is True
    assert call["exclude_origins"] == ("dream",)
    assert call["filters"] == {"user_id": s.cfg.user_id}
    assert s.qdrant.points["new-1"]["archived"] is True


def test_drm_2_3_run_pass_disabled_returns_without_search_or_ledger(make_cfg, fake_qdrant):
    """DRM-2.3: reinforce.enabled=false makes run_pass a no-op (no search, no ledger file)."""
    from mem0_adapter import reinforce

    cfg = make_cfg(config_json={"reinforce": {"enabled": False}})
    _add_point(fake_qdrant, cfg, "new-1", FACT)
    searcher = FakeSearcher(qdrant=fake_qdrant, default_score=0.99)
    res = reinforce.run_pass(
        cfg, new_memories=[{"id": "new-1", "text": FACT}], session_id="s-new",
        machine_id=cfg.machine_id, session_start=utc_iso(), messages=[], store=None,
        repo=_repo(), searcher=searcher)
    assert res["archived_ids"] == []
    assert searcher.calls == []
    assert not (Path(cfg.data_dir).parent / "shared" / "memory-ledger.db").exists()


def test_drm_2_4_run_pass_empty_new_memories_returns_without_search(make_cfg, fake_qdrant):
    """DRM-2.4: an empty new_memories list is a no-op."""
    from mem0_adapter import reinforce

    cfg = _direct_cfg(make_cfg)
    searcher = FakeSearcher(qdrant=fake_qdrant, default_score=0.99)
    res = reinforce.run_pass(
        cfg, new_memories=[], session_id="s-new", machine_id=cfg.machine_id,
        session_start=utc_iso(), messages=[], store=None, repo=_repo(),
        searcher=searcher)
    assert res["archived_ids"] == []
    assert searcher.calls == []
    assert not (Path(cfg.data_dir).parent / "shared" / "memory-ledger.db").exists()


# ================================================================ TC-DRM-16 dedupe interaction + lock


def test_tc_drm_16_dedupe_receives_only_active_memories_after_reinforce(
        make_cfg, fake_qdrant, copilot_transcript, monkeypatch):
    """TC-DRM-16 (DRM-2.14): the legacy dedupe post-pass gets only still-active new memories."""
    from mem0_adapter import dedupe as dedupe_mod

    recorded = {}

    def spy(cfg_, registry, *, new_memories, searcher, mem, user_id, project_id):
        recorded["ids"] = [m["id"] for m in new_memories]
        return {"marked": 0, "merged": 0, "dup_rate": 0.0, "band": cfg_.dedupe}

    monkeypatch.setattr(dedupe_mod, "run_post_pass", spy)
    unrelated = "Unrelated note about the dashboard colour palette."
    s = _duplicate_scenario(
        make_cfg, fake_qdrant, copilot_transcript, monkeypatch,
        cfg_json={"dedupe": 50},
        user_text=FACT,
        scripted_add=[{"results": [
            {"id": "new-1", "event": "ADD", "memory": FACT, "hash": md5(FACT)},
            {"id": "new-2", "event": "ADD", "memory": unrelated,
             "hash": md5(unrelated)},
        ]}],
        score=lambda text, pid, payload: (
            0.96 if (pid == "survivor-1" and text == FACT) else 0.2))
    assert s.res["status"] == "semantic-succeeded", s.res
    assert s.qdrant.points["new-1"]["archived"] is True
    assert s.qdrant.points["new-2"].get("archived") is not True
    assert recorded.get("ids") == ["new-2"]


def _dedupe_merge_setup(make_cfg, *, lock_timeout=10):
    from mem0_adapter import provenance

    cfg = make_cfg(config_json={
        "dedupe": 85,
        "reinforce": {"enabled": False, "lock_timeout_seconds": lock_timeout},
    })
    reg = provenance.open_registry(cfg)
    now = now_utc()
    seed_session_row(reg, cfg.machine_id, "s-old",
                     session_start=iso(now - timedelta(days=10)))
    reg.link_memory("survivor-old", cfg.machine_id, "s-old", event_range=[0, 1])
    backdate_memory_created(reg, "survivor-old", iso(now - timedelta(days=10)))
    seed_session_row(reg, cfg.machine_id, "s-new", session_start=iso(now))
    reg.link_memory("new-mem", cfg.machine_id, "s-new", event_range=[0, 1])
    return cfg, reg


class _DedupeSearcher:
    def __init__(self, results):
        self.results = list(results)

    def search_similar(self, text, *, filters, limit, threshold=0.0, **kw):
        return [dict(r) for r in self.results]


class _DedupeMem:
    def __init__(self, events=None):
        self.events = events if events is not None else []
        self.updates: list[str] = []
        self.deletes: list[str] = []

    def update(self, mid, *, text=None, metadata=None):
        self.updates.append(str(mid))
        self.events.append(("update", str(mid)))

    def delete(self, mid):
        self.deletes.append(str(mid))
        self.events.append(("delete", str(mid)))


def test_tc_drm_16_dedupe_merge_band_takes_write_lock(make_cfg, monkeypatch):
    """TC-DRM-16 (DRM-0.7, DRM-2.14): merge band's update+delete pair holds qdrant-write.lock."""
    from mem0_adapter import dedupe, locks

    cfg, reg = _dedupe_merge_setup(make_cfg)
    events: list = []
    real_lock = locks.qdrant_write_lock

    class _Spy:
        def __init__(self, inner):
            self.inner = inner

        def __enter__(self):
            events.append("lock-enter")
            return self.inner.__enter__()

        def __exit__(self, *exc):
            events.append("lock-exit")
            return self.inner.__exit__(*exc)

    def spy_lock(cfg_, timeout):
        events.append(("acquire", timeout))
        return _Spy(real_lock(cfg_, timeout))

    monkeypatch.setattr(locks, "qdrant_write_lock", spy_lock)
    mem = _DedupeMem(events)
    old = iso(now_utc() - timedelta(days=10))
    searcher = _DedupeSearcher([{"id": "survivor-old", "score": 0.95,
                                 "memory": "old text", "created_at": old}])
    try:
        stats = dedupe.run_post_pass(
            cfg, reg, new_memories=[{"id": "new-mem", "text": "new text"}],
            searcher=searcher, mem=mem, user_id=cfg.user_id,
            project_id=REPO_PROJECT)
        assert stats["merged"] == 1
        assert ("acquire", 10) in events
        in_lock = False
        for ev in events:
            if ev == "lock-enter":
                in_lock = True
            elif ev == "lock-exit":
                in_lock = False
            elif isinstance(ev, tuple) and ev[0] in ("update", "delete"):
                assert in_lock, f"{ev[0]} ran outside the write lock"
        assert ("update", "survivor-old") in events
        assert ("delete", "new-mem") in events
    finally:
        reg.close()


def test_tc_drm_16_dedupe_merge_lock_timeout_marks_dup_instead_of_merging(
        make_cfg, lock_holder):
    """DRM-2.14/§7.6: on lock timeout the merge pair is skipped and marked in the 40-79 band."""
    from mem0_adapter import dedupe, locks  # noqa: F401 - RED import fails until locks exists

    cfg, reg = _dedupe_merge_setup(make_cfg, lock_timeout=1)
    lock_path = Path(cfg.data_dir).parent / "shared" / "locks" / "qdrant-write.lock"
    lock_holder(lock_path)
    mem = _DedupeMem()
    old = iso(now_utc() - timedelta(days=10))
    searcher = _DedupeSearcher([{"id": "survivor-old", "score": 0.95,
                                 "memory": "old text", "created_at": old}])
    try:
        started = time.monotonic()
        stats = dedupe.run_post_pass(
            cfg, reg, new_memories=[{"id": "new-mem", "text": "new text"}],
            searcher=searcher, mem=mem, user_id=cfg.user_id,
            project_id=REPO_PROJECT)
        elapsed = time.monotonic() - started
        assert mem.updates == [] and mem.deletes == []
        assert stats["merged"] == 0
        assert stats["marked"] == 1
        assert elapsed < 5.0
        assert reg.is_dup_marked("new-mem")
        dup_of = reg.con.execute(
            "SELECT dup_of FROM dup_marks WHERE memory_id='new-mem'").fetchone()[0]
        assert dup_of == "survivor-old"
        assert reg.get_tombstone("new-mem") is None
    finally:
        reg.close()


# ================================================================ DRM-0.11 failure containment


def test_drm_0_11_ledger_failure_does_not_fail_capture_flush(
        make_cfg, fake_qdrant, copilot_transcript, monkeypatch, capsys):
    """DRM-0.11: a ledger failure disables reinforcement only, logs once, capture succeeds."""
    from mem0_adapter import ledger

    def boom(cfg):
        raise RuntimeError("ledger unavailable")

    monkeypatch.setattr(ledger, "open_ledger", boom)
    s = _duplicate_scenario(make_cfg, fake_qdrant, copilot_transcript, monkeypatch)
    assert s.res["status"] == "semantic-succeeded", s.res
    assert s.qdrant.points["new-1"].get("archived") is not True
    assert s.qdrant.points["survivor-1"]["encounter_count"] == 1
    err = capsys.readouterr().err
    lines = [line for line in err.splitlines() if "reinforce" in line.lower()]
    assert len(lines) == 1, f"expected exactly one reinforce log line, got: {err!r}"


def test_drm_0_11_lock_timeout_skips_reinforcement_and_logs_once(
        make_cfg, fake_qdrant, copilot_transcript, lock_holder, monkeypatch, capsys,
        tmp_path):
    """DRM-0.8/DRM-0.11: capture lock timeout skips reinforcement for the flush, logs once."""
    from mem0_adapter import locks  # noqa: F401 - RED import fails until locks exists

    lock_path = tmp_path / "shared" / "locks" / "qdrant-write.lock"
    lock_holder(lock_path)
    s = _duplicate_scenario(
        make_cfg, fake_qdrant, copilot_transcript, monkeypatch,
        cfg_json={"reinforce": {"enabled": True, "lock_timeout_seconds": 1}})
    assert s.res["status"] == "semantic-succeeded", s.res
    assert s.qdrant.points["new-1"].get("archived") is not True
    assert s.qdrant.points["survivor-1"]["encounter_count"] == 1
    assert s.qdrant.set_payload_calls == []
    err = capsys.readouterr().err
    lines = [line for line in err.splitlines() if "reinforce" in line.lower()]
    assert len(lines) == 1, f"expected one reinforce log line on lock timeout: {err!r}"


def test_drm_0_11_payload_helper_failure_does_not_fail_capture_flush(
        make_cfg, fake_qdrant, copilot_transcript, monkeypatch):
    """DRM-0.11: a payload-helper failure disables reinforcement only; the flush succeeds."""
    from mem0_adapter import payload_ops

    def boom(*args, **kwargs):
        raise RuntimeError("payload helper down")

    monkeypatch.setattr(payload_ops, "patch_payload", boom)
    s = _duplicate_scenario(make_cfg, fake_qdrant, copilot_transcript, monkeypatch)
    assert s.res["status"] == "semantic-succeeded", s.res
    assert s.qdrant.points["new-1"].get("archived") is not True
    assert s.qdrant.points["survivor-1"]["encounter_count"] == 1


def test_drm_0_11_searcher_failure_does_not_fail_capture_flush(
        make_cfg, fake_qdrant, copilot_transcript, monkeypatch):
    """DRM-0.11: a candidate search failure never fails the capture flush."""
    def boom(text, pid, payload):
        raise RuntimeError("search backend down")

    s = _duplicate_scenario(
        make_cfg, fake_qdrant, copilot_transcript, monkeypatch, score=boom)
    assert s.res["status"] == "semantic-succeeded", s.res
    assert s.searcher.calls, "the reinforce pass should have attempted the candidate search"
    assert s.qdrant.points["new-1"].get("archived") is not True
    assert s.qdrant.points["survivor-1"]["encounter_count"] == 1


# ================================================================ entities helpers (DESIGN §7.4)


def test_drm_2_5_entities_extract_returns_lowercased_union():
    """§7.4: extract() returns the lower-cased union of technical entity matches."""
    from mem0_adapter import entities

    text = ("Run `pytest tests/unit --maxfail=1` on C:\\git\\repo\\app.py and "
            "/usr/local/bin/tool with --verbose -x version 2.3.1 port 6333 :8080 "
            "set MEM0_CODE_DATA_DIR, see HTTP 403 and ENOENT or FileNotFoundError "
            "in config.yaml https://example.com/x")
    ents = entities.extract(text)
    assert all(e == e.lower() for e in ents)
    for token in ("pytest tests/unit --maxfail=1", "--verbose", "-x", "2.3.1",
                  "http 403", "enoent", "filenotfounderror", "mem0_code_data_dir",
                  "config.yaml", "https://example.com/x"):
        assert token in ents, f"missing entity {token!r} from {ents!r}"
    assert any("c:\\git\\repo\\app.py" in e for e in ents)
    assert any("/usr/local/bin/tool" in e for e in ents)
    assert any("6333" in e for e in ents)
    assert any(":8080" in e for e in ents)
    assert entities.extract("") == set()


def test_drm_2_5_entities_numeric_literals():
    """§7.4: numeric_literals() returns every standalone number."""
    from mem0_adapter import entities

    assert entities.numeric_literals("port 6333 and 6334 and exit code 2") == {
        "6333", "6334", "2"}
    assert entities.numeric_literals("no numbers here") == set()


def test_drm_2_5_entities_negations():
    """§7.4: negations() returns the negation words present."""
    from mem0_adapter import entities

    text = "do not, never, no, disable, disabled, false, off, without, except, don't, cannot"
    assert entities.negations(text) == {
        "not", "never", "no", "disable", "disabled", "false", "off", "without",
        "except", "don't", "cannot"}
    assert entities.negations("enable the feature") == set()


def test_drm_2_5_entities_error_tokens():
    """§7.4: error_tokens() matches the _ERROR_RE patterns only."""
    from mem0_adapter import entities

    text = ("HTTP 403 and 404; 0xDEADBEEF; FileNotFoundError; ValueError; "
            "ECONNREFUSED; exit code 2; errno 13")
    lowered = {t.lower() for t in entities.error_tokens(text)}
    for token in ("403", "0xdeadbeef", "filenotfounderror", "valueerror",
                  "econnrefused", "exit code 2", "errno 13"):
        assert token in lowered, f"missing error token {token!r} in {lowered!r}"
    assert entities.error_tokens("200 OK, plain text, 42") == set()


def test_drm_2_5_entities_conflicts():
    """§7.4: conflicts() = opposite negation polarity or differing numeric sets."""
    from mem0_adapter import entities

    assert entities.conflicts("Listen on port 6333", "Listen on port 6334") is True
    assert entities.conflicts("Feature enabled", "Feature disabled") is True
    assert entities.conflicts("Do not delete the lock", "Delete the lock") is True
    assert entities.conflicts("Use port 6333", "Use port 6333") is False
    assert entities.conflicts("Use port 6333", "Use the default port") is False
    assert entities.conflicts("Do not delete the lock", "Never remove the lock") is False
    assert entities.conflicts("plain text", "other plain text") is False


def test_drm_2_5_entities_new_entities_difference():
    """§7.4: new_entities(new, old) = extract(new) - extract(old)."""
    from mem0_adapter import entities

    old = "Run `pytest tests/unit` in the adapter."
    new = old + " Add `--maxfail=1`."
    diff = entities.new_entities(new, old)
    assert "--maxfail=1" in diff
    assert entities.new_entities(old, old) == set()


def test_drm_2_8_entities_user_evidence_rules():
    """DRM-2.8: >= 2 shared entities OR an error token from the memory text."""
    from mem0_adapter import entities

    mem = "Fix the `Qdrant.exe` crash-loop on port 6333 by clearing the lock."
    assert entities.user_evidence(
        ["`Qdrant.exe` is crashing on port 6333"], mem) is True
    assert entities.user_evidence(["`Qdrant.exe` is crashing"], mem) is False
    assert entities.user_evidence(
        ["still fails with HTTP 403"], "The Jenkins call returns HTTP 403") is True
    assert entities.user_evidence(
        ["still fails with HTTP 500"], "The Jenkins call returns HTTP 403") is False
    assert entities.user_evidence([], mem) is False
    assert entities.user_evidence(["The service keeps restarting"], mem) is False

