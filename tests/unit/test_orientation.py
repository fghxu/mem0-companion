"""TC-DRM-19, TC-DRM-20 and DRM-6.1, 6.2, 6.9, 6.10, 7.9, 2.12 tests (DESIGN-DREAM-003 §8.4-8.5).

The orientation module is the Phase 1A reader + renderer: it loads
`<shared_dir>/dream/dream-index.<safe_user_id>.json`, renders the block within its
character budget, registers every bullet line as `orientation:<sha1[:8]>`, and
handles the post-compact flag and delete propagation.
"""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from conftest import FakeMemory, iso, md5, now_utc, utc_iso

ROOT = Path(__file__).resolve().parents[2]
for _p in (ROOT / "adapter", ROOT / "adapter" / "core"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

HEADER_PREFIX = "Mem0 recalled memories (orientation, curated "
HEADER_PINS = "Mem0 recalled memories (orientation, operator pins):"
PINS_CONFIG = {
    "user_profile": [
        "Senior DevOps engineer focused on Windows Server, AWS and Jenkins pipelines."],
    "standing_constraints": [
        "Keep adapter/core byte-for-byte vendored; extend under adapter/mem0_adapter."],
}


def _cfg_with_pins(make_cfg, **dream_extra):
    dream = {"orientation_pins": PINS_CONFIG}
    dream.update(dream_extra)
    return make_cfg(config_json={"dream": dream})


def _index(cfg, **overrides):
    now = now_utc()
    base = {
        "schema_version": 2,
        "user_id": cfg.user_id,
        "generated_at": iso(now),
        "dream_run_id": "dream-20261224T073000Z-a1b2c3",
        "generator": "dream",
        "user_profile": [
            {"text": "Senior DevOps engineer; primary stack is Windows Server, AWS and Jenkins.",
             "citations": ["9c04e2a1-0000-4000-8000-000000000001"]},
        ],
        "active_projects": [
            {"project_id": "github.com/fghxu/mem0-companion",
             "workspace_path": "C:\\git\\github\\mem0-companion-online",
             "last_session_at": iso(now - timedelta(days=1)),
             "session_count": 14,
             "summary": "Implementing Dreaming Phase 1A runtime foundation.",
             "citations": []},
        ],
        "standing_constraints": [
            {"text": "Keep adapter/core byte-for-byte vendored; extend under adapter/mem0_adapter.",
             "citations": ["3d88c0de-0000-4000-8000-000000000002"]},
        ],
        "topic_triggers": [
            {"topic": "jenkins crumb 403", "tags": ["jenkins"],
             "keywords": ["jenkins", "crumb", "403"],
             "category": "problems_and_fixes", "memory_count": 7, "wiki_slug": None},
        ],
    }
    base.update(overrides)
    return base


def _write_index(cfg, index):
    from mem0_adapter import orientation

    path = orientation.index_path(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(index), encoding="utf-8")
    return path


def _store(cfg):
    import memory_core

    return memory_core.EvidenceStore(Path(cfg.data_dir) / "evidence.sqlite3")


class _SpySearch:
    def __init__(self, memories=None):
        self.calls = []
        self.memories = list(memories or [])

    def __call__(self, store, repo, session_id, query, *, cfg):
        import memory_core

        self.calls.append({"query": query, "session_id": session_id})
        return memory_core.MemorySearchResult(True, len(self.memories), 0,
                                              list(self.memories))


def _prompt_payload(session_id, prompt, cwd=None):
    return {"hook_event_name": "userPromptSubmitted", "session_id": session_id,
            "cwd": str(cwd or Path.cwd()), "prompt": prompt}


def _recall_mem(mid="m-recall-1", text="RECALLED-MEMORY-TEXT", score=0.9):
    return {"id": mid, "memory": text, "score": score,
            "metadata": {"session_id": "2ad09bbf-0000-4000-8000-000000000001",
                         "project_id": "projX", "session_start": utc_iso(),
                         "host": "vscode", "workspace_path": "C:/proj",
                         "reopenable": False, "reopen_reason": "no-archive"}}


# ================================================================ DRM-6.1 index file + loader


def test_drm_6_1_safe_user_id_replaces_unsafe_chars():
    """DRM-6.1: every character outside [A-Za-z0-9._-] becomes '_'."""
    from mem0_adapter import orientation

    assert orientation.safe_user_id("fxu") == "fxu"
    assert orientation.safe_user_id("john.doe@corp/1") == "john.doe_corp_1"
    assert orientation.safe_user_id("a b\\c:d") == "a_b_c_d"
    assert orientation.safe_user_id("A-Z_09.ok") == "A-Z_09.ok"
    assert orientation.safe_user_id("") == ""


def test_drm_6_1_index_path_is_shared_dir_dream_index_safe_user(make_cfg, tmp_path):
    """DRM-6.1: <shared_dir>/dream/dream-index.<safe_user_id>.json."""
    from mem0_adapter import orientation

    cfg = make_cfg(env={"MEM0_USER_ID": "fxu"})
    expected = Path(cfg.shared_dir) / "dream" / "dream-index.fxu.json"
    assert Path(orientation.index_path(cfg)) == expected

    explicit = tmp_path / "custom-shared"
    cfg2 = make_cfg(config_json={"shared_dir": str(explicit)},
                    env={"MEM0_USER_ID": "a@b"})
    assert Path(orientation.index_path(cfg2)) == (
        explicit / "dream" / "dream-index.a_b.json")


def test_drm_6_1_load_index_rejects_missing_invalid_other_user_and_unknown_schema(make_cfg):
    """§6.3 rule 4: wrong user_id or unknown schema_version is ignored (None)."""
    from mem0_adapter import orientation

    cfg = make_cfg(env={"MEM0_USER_ID": "fxu"})
    assert orientation.load_index(cfg) is None  # missing

    path = orientation.index_path(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not-json", encoding="utf-8")
    assert orientation.load_index(cfg) is None  # invalid JSON

    path.write_text(json.dumps(_index(cfg, user_id="someone-else")), encoding="utf-8")
    assert orientation.load_index(cfg) is None  # other user

    for bad_version in (1, 99, 0, None, "2"):
        idx = _index(cfg)
        if bad_version is None:
            idx.pop("schema_version", None)
        else:
            idx["schema_version"] = bad_version
        path.write_text(json.dumps(idx), encoding="utf-8")
        assert orientation.load_index(cfg) is None, bad_version

    good = _index(cfg)
    path.write_text(json.dumps(good), encoding="utf-8")
    loaded = orientation.load_index(cfg)
    assert isinstance(loaded, dict)
    assert loaded["user_id"] == "fxu"
    assert loaded["schema_version"] == 2

    no_llm = _index(cfg, generator="orient-no-llm")
    path.write_text(json.dumps(no_llm), encoding="utf-8")
    assert orientation.load_index(cfg)["generator"] == "orient-no-llm"


def test_drm_6_2_topic_keywords_collects_lowercased_tags_and_keywords(make_cfg):
    """DRM-7.2/8.4: topic_keywords(index) returns the lower-cased trigger words."""
    from mem0_adapter import orientation

    cfg = make_cfg()
    idx = _index(cfg, topic_triggers=[
        {"topic": "Jenkins crumb 403", "tags": ["Jenkins"],
         "keywords": ["crumb", "403"], "category": "problems_and_fixes",
         "memory_count": 7, "wiki_slug": None}])
    keywords = orientation.topic_keywords(idx)
    assert {"jenkins", "crumb", "403"} <= set(keywords)
    assert all(k == k.lower() for k in keywords)
    assert orientation.topic_keywords(None) == set()
    assert orientation.topic_keywords({}) == set()


# ================================================================ DRM-6.2 block rendering + budget


def test_drm_6_2_build_block_four_sections_order_caps_and_no_citations(make_cfg):
    """DRM-6.2: four sections in order, <= 1800 chars, <=5 projects/constraints, <=25 topics."""
    from mem0_adapter import orientation

    cfg = make_cfg()
    now = now_utc()
    projects = []
    for i in range(1, 7):
        projects.append({
            "project_id": f"github.com/fghxu/PROJ-{i}",
            "workspace_path": f"C:\\git\\PROJ-{i}",
            "last_session_at": iso(now - timedelta(days=i)),
            "session_count": i, "summary": f"Summary PROJ-{i}", "citations": []})
    projects.append({
        "project_id": "github.com/fghxu/PROJ-OLD",
        "workspace_path": "C:\\git\\PROJ-OLD",
        "last_session_at": iso(now - timedelta(days=45)),
        "session_count": 2, "summary": "Summary PROJ-OLD", "citations": []})
    constraints = [{"text": f"CONSTRAINT-{i}", "citations": []} for i in range(1, 9)]
    topics = [{"topic": f"topic-{i}", "tags": [f"tag{i}"], "keywords": [f"kw{i}"],
               "category": "problems_and_fixes", "memory_count": i, "wiki_slug": None}
              for i in range(1, 31)]
    idx = _index(cfg, user_profile=[
        {"text": "Profile bullet one.", "citations": ["9c04e2a1-0000-4000-8000-000000000001"]},
        {"text": "Profile bullet two.", "citations": ["9c04e2a1-0000-4000-8000-000000000002"]},
    ], active_projects=projects, standing_constraints=constraints,
        topic_triggers=topics, generated_at=iso(now))
    lines = orientation.build_block(cfg, idx, compact=False)
    block = "\n".join(lines)

    assert lines[0] == f"{HEADER_PREFIX}{iso(now)[:10]}):"
    assert len(block) <= cfg.dream["orientation_max_chars"] == 1800
    positions = [block.index(marker) for marker in (
        "- User:", "- Active projects:", "- Standing constraints:", "- Memory topics (")]
    assert positions == sorted(positions), "sections must be rendered in DRM-6.2 order"

    # citations are never rendered
    assert "9c04e2a1-0000-4000-8000-000000000001" not in block
    assert "3d88c0de-0000-4000-8000-000000000002" not in block
    # profile bullets rendered and joined with ';'
    assert "Profile bullet one." in block and "Profile bullet two." in block
    flat = re.sub(r"\s*;\s*", ";", block)
    assert "Profile bullet one.;Profile bullet two." in flat
    # at most 5 active projects within the window; older project dropped
    assert "PROJ-OLD" not in block
    for i in range(1, 6):
        assert f"PROJ-{i}" in block
    assert "PROJ-6" not in block
    # at most 5 constraints
    for i in range(1, 6):
        assert f"CONSTRAINT-{i}" in block
    assert "CONSTRAINT-6" not in block
    # at most 25 topics
    for i in (1, 25):
        assert f"topic-{i}" in block
    for i in (26, 30):
        assert f"topic-{i}" not in block


def test_drm_6_2_active_projects_respect_window(make_cfg):
    """DRM-6.2: projects with no session in the last active_project_window_days are dropped."""
    from mem0_adapter import orientation

    cfg = make_cfg(config_json={"dream": {"active_project_window_days": 10}})
    now = now_utc()
    idx = _index(cfg, active_projects=[
        {"project_id": "p/fresh", "workspace_path": "C:\\fresh",
         "last_session_at": iso(now - timedelta(days=5)), "session_count": 1,
         "summary": "FRESH-PROJECT", "citations": []},
        {"project_id": "p/stale", "workspace_path": "C:\\stale",
         "last_session_at": iso(now - timedelta(days=20)), "session_count": 1,
         "summary": "STALE-PROJECT", "citations": []},
    ])
    block = "\n".join(orientation.build_block(cfg, idx, compact=False))
    assert "FRESH-PROJECT" in block
    assert "STALE-PROJECT" not in block


def test_drm_6_2_block_never_exceeds_orientation_max_chars(make_cfg):
    """DRM-6.2: rendered block length <= dream.orientation_max_chars."""
    from mem0_adapter import orientation

    cfg = make_cfg(config_json={"dream": {"orientation_max_chars": 300}})
    idx = _index(cfg)
    idx["topic_triggers"] = [
        {"topic": f"a fairly long topic name number {i}", "tags": [f"tag{i}"],
         "keywords": [f"kw{i}"], "category": "problems_and_fixes",
         "memory_count": 2, "wiki_slug": None} for i in range(15)]
    lines = orientation.build_block(cfg, idx, compact=False)
    assert len("\n".join(lines)) <= 300
    assert lines[0].startswith(HEADER_PREFIX)


def test_drm_6_2_pins_never_dropped_and_truncated_at_budget(make_cfg):
    """§8.4.3: pins are never dropped; pins alone over budget are truncated at the budget."""
    from mem0_adapter import orientation

    cfg = make_cfg(config_json={"dream": {
        "orientation_max_chars": 120,
        "orientation_pins": {"user_profile": ["P" * 300], "standing_constraints": []},
    }})
    lines = orientation.build_block(cfg, None, compact=False)
    block = "\n".join(lines)
    assert len(block) <= 120
    assert lines[0] == HEADER_PINS
    assert any(line.startswith("- User:") for line in lines)


def test_drm_6_2_bullet_lines_truncated_to_600_chars_with_ellipsis(make_cfg):
    """§8.4.4: each bullet line is at most 600 characters, longer ones end with '...'."""
    from mem0_adapter import orientation

    pin = "LONG-PIN-" + "x" * 900
    cfg = make_cfg()
    idx = _index(cfg, user_profile=[{"text": pin, "citations": []}],
                 standing_constraints=[], active_projects=[], topic_triggers=[])
    lines = orientation.build_block(cfg, idx, compact=False)
    user_lines = [line for line in lines if line.startswith("- User:")]
    assert user_lines
    for line in user_lines:
        assert len(line) <= 600
    assert user_lines[0].endswith("...")


def test_drm_6_2_drop_order_topics_tail_then_constraints_projects_user_bullets(make_cfg):
    """§8.4.3: over budget drops topics from the tail, then constraints/projects/user >3."""
    from mem0_adapter import orientation

    # (a) topics from the tail: first topic survives, the tail goes first
    cfg_t = make_cfg(name="t", config_json={"dream": {"orientation_max_chars": 260}})
    idx_t = _index(cfg_t, user_profile=[], standing_constraints=[], active_projects=[],
                   topic_triggers=[
                       {"topic": f"topic number {i:02d}", "tags": [f"tag{i}"],
                        "keywords": [f"kw{i}"], "category": "problems_and_fixes",
                        "memory_count": 2, "wiki_slug": None} for i in range(1, 11)])
    block_t = "\n".join(orientation.build_block(cfg_t, idx_t, compact=False))
    assert len(block_t) <= 260
    assert "topic number 01" in block_t
    assert "topic number 10" not in block_t

    # (b) constraints beyond 3
    cfg_c = make_cfg(name="c", config_json={"dream": {"orientation_max_chars": 820}})
    constraints = [{"text": f"CONSTRAINT-{i} " + "y" * 150, "citations": []}
                   for i in range(1, 6)]
    idx_c = _index(cfg_c, user_profile=[], active_projects=[],
                   standing_constraints=constraints, topic_triggers=[])
    block_c = "\n".join(orientation.build_block(cfg_c, idx_c, compact=False))
    assert len(block_c) <= 820
    for i in range(1, 4):
        assert f"CONSTRAINT-{i}" in block_c
    assert "CONSTRAINT-4" not in block_c and "CONSTRAINT-5" not in block_c

    # (c) projects beyond 3
    cfg_p = make_cfg(name="p", config_json={"dream": {"orientation_max_chars": 820}})
    now = now_utc()
    projects = []
    for i in range(1, 6):
        projects.append({
            "project_id": f"github.com/fghxu/PROJ-{i}",
            "workspace_path": f"C:\\git\\PROJ-{i}",
            "last_session_at": iso(now - timedelta(days=i)),
            "session_count": i, "summary": f"PROJ-{i} " + "z" * 150, "citations": []})
    idx_p = _index(cfg_p, user_profile=[], standing_constraints=[],
                   active_projects=projects, topic_triggers=[])
    block_p = "\n".join(orientation.build_block(cfg_p, idx_p, compact=False))
    assert len(block_p) <= 820
    for i in range(1, 4):
        assert f"PROJ-{i}" in block_p
    assert "PROJ-4" not in block_p and "PROJ-5" not in block_p

    # (d) user bullets beyond 3
    cfg_u = make_cfg(name="u", config_json={"dream": {"orientation_max_chars": 420}})
    profiles = [{"text": f"USER-BULLET-{i} " + "w" * 90, "citations": []}
                for i in range(1, 6)]
    idx_u = _index(cfg_u, user_profile=profiles, active_projects=[],
                   standing_constraints=[], topic_triggers=[])
    block_u = "\n".join(orientation.build_block(cfg_u, idx_u, compact=False))
    assert len(block_u) <= 420
    for i in range(1, 4):
        assert f"USER-BULLET-{i}" in block_u
    assert "USER-BULLET-4" not in block_u and "USER-BULLET-5" not in block_u


def test_drm_6_2_compact_mode_budget_and_contents(make_cfg):
    """§8.4.3: compact mode <= 900 chars, user line + first two projects + topic names."""
    from mem0_adapter import orientation

    cfg = _cfg_with_pins(make_cfg)
    now = now_utc()
    idx = _index(cfg, active_projects=[
        {"project_id": f"github.com/fghxu/PROJ-{i}", "workspace_path": f"C:\\git\\PROJ-{i}",
         "last_session_at": iso(now - timedelta(days=i)), "session_count": i,
         "summary": f"Summary PROJ-{i}", "citations": []} for i in range(1, 5)],
        topic_triggers=[
            {"topic": f"topic-{i}", "tags": [f"tag{i}"], "keywords": [f"kw{i}"],
             "category": "problems_and_fixes", "memory_count": i, "wiki_slug": None}
            for i in range(1, 6)])
    lines = orientation.build_block(cfg, idx, compact=True)
    block = "\n".join(lines)
    assert len(block) <= cfg.dream["orientation_compact_chars"] == 900
    assert lines[0].startswith(HEADER_PREFIX)
    assert "- User:" in block
    assert "PROJ-1" in block and "PROJ-2" in block
    assert "PROJ-3" not in block and "PROJ-4" not in block
    assert "topic-1" in block and "topic-5" in block
    # user pins are never dropped
    assert PINS_CONFIG["user_profile"][0].split(" focused")[0] in block


def test_drm_7_9_topic_map_lists_tags_counts_and_instruction_line(make_cfg):
    """DRM-7.9 (§8.4.2): topic map has '#tag topic (count)' entries and the instruction line."""
    from mem0_adapter import orientation

    cfg = make_cfg()
    idx = _index(cfg, topic_triggers=[
        {"topic": "jenkins crumb 403", "tags": ["jenkins"],
         "keywords": ["jenkins", "crumb", "403"],
         "category": "problems_and_fixes", "memory_count": 7, "wiki_slug": None},
        {"topic": "qdrant windows crash", "tags": ["qdrant"],
         "keywords": ["qdrant", "windows"], "category": "problems_and_fixes",
         "memory_count": 3, "wiki_slug": None},
    ])
    block = "\n".join(orientation.build_block(cfg, idx, compact=False))
    instruction = ("- Memory topics (call memory_search with these tags and your cwd "
                   "when they appear in tool output):")
    assert instruction in block
    assert "#jenkins jenkins crumb 403 (7)" in block
    assert "#qdrant qdrant windows crash (3)" in block
    # entries joined with ','
    flat = re.sub(r"\s*,\s*", ",", block)
    assert "#jenkins jenkins crumb 403 (7),#qdrant qdrant windows crash (3)" in flat


def test_drm_7_9_install_instruction_block_has_topic_trigger_sentence():
    """DRM-7.9 / §8.7.2: the installer-managed instruction block carries the topic guidance."""
    from mem0_adapter import install

    flat = " ".join(install.INSTRUCTION_BLOCK.split()).lower()
    assert "memory_search" in flat
    assert "topic" in flat
    assert "tool output" in flat
    assert "cwd" in flat
    assert "tags" in flat


# ================================================================ DRM-6.9 stale index


def test_drm_6_9_stale_index_header_and_block_still_injected(make_cfg):
    """DRM-6.9: older than orientation_max_age_days -> header says stale, block still injected."""
    from mem0_adapter import dispatcher, orientation

    cfg = _cfg_with_pins(make_cfg)
    older = iso(now_utc() - timedelta(days=45))
    _write_index(cfg, _index(cfg, generated_at=older))
    store = _store(cfg)
    try:
        out = dispatcher.run("user-prompt", _prompt_payload("s-stale", "hi"), cfg=cfg,
                             store=store, search_fn=_SpySearch())
        assert out and "additionalContext" in out
        first_line = out["additionalContext"].splitlines()[0]
        assert first_line.startswith(HEADER_PREFIX)
        assert first_line.endswith("):")
        assert "stale" in first_line
        # the block is still injected (index profile text present)
        assert "Senior DevOps engineer; primary stack" in out["additionalContext"]
    finally:
        store.close()


def test_drm_6_9_fresh_index_header_has_no_stale_flag(make_cfg):
    """DRM-6.9: within orientation_max_age_days the header has no stale marker."""
    from mem0_adapter import dispatcher

    cfg = _cfg_with_pins(make_cfg, orientation_max_age_days=10)
    _write_index(cfg, _index(cfg, generated_at=iso(now_utc() - timedelta(days=5))))
    store = _store(cfg)
    try:
        out = dispatcher.run("user-prompt", _prompt_payload("s-fresh", "hi"), cfg=cfg,
                             store=store, search_fn=_SpySearch())
        first_line = out["additionalContext"].splitlines()[0]
        assert first_line == f"{HEADER_PREFIX}{iso(now_utc() - timedelta(days=5))[:10]}):"
        assert "stale" not in first_line
    finally:
        store.close()


# ================================================================ TC-DRM-19 (DRM-6.5, 6.6, 2.12)


def test_tc_drm_19_turn1_short_prompt_with_pins_only_injects_block(make_cfg):
    """TC-DRM-19 (DRM-6.5, DRM-6.6): 'hi' (< min_query_chars) still gets the orientation block."""
    from mem0_adapter import dispatcher

    cfg = _cfg_with_pins(make_cfg)
    store = _store(cfg)
    spy = _SpySearch()
    try:
        out = dispatcher.run("user-prompt", _prompt_payload("s-t19", "hi"), cfg=cfg,
                             store=store, search_fn=spy)
        assert spy.calls == []
        assert out and "additionalContext" in out
        ctx = out["additionalContext"]
        lines = ctx.splitlines()
        assert lines[0] == HEADER_PINS
        assert "- User:" in ctx
        assert PINS_CONFIG["user_profile"][0] in ctx
        assert "- Standing constraints:" in ctx
        assert PINS_CONFIG["standing_constraints"][0] in ctx
        assert len(ctx) <= 1800
    finally:
        store.close()


def test_tc_drm_19_turn1_registers_orientation_ids_in_retrievals(make_cfg):
    """TC-DRM-19 (DRM-2.12): every bullet line is registered under orientation:<sha1[:8]>."""
    from mem0_adapter import dispatcher

    cfg = _cfg_with_pins(make_cfg)
    store = _store(cfg)
    try:
        cwd = str(Path.cwd())
        out = dispatcher.run("user-prompt", _prompt_payload("s-t19r", "hi", cwd=cwd),
                             cfg=cfg, store=store, search_fn=_SpySearch())
        lines = out["additionalContext"].splitlines()
        bullets = lines[1:]
        assert bullets and all(line not in ("",) for line in bullets)
        expected_ids = {
            "orientation:" + hashlib.sha1(line.encode("utf-8")).hexdigest()[:8]
            for line in bullets}
        repo = store.repo_for_session("s-t19r", cwd)
        injected = store.injected_memories("s-t19r", repo.identity)
        injected_ids = {m["id"] for m in injected}
        assert expected_ids <= injected_ids
        assert len(expected_ids) == len(bullets)
        # the header line is not registered
        header_id = ("orientation:" + hashlib.sha1(lines[0].encode("utf-8")).hexdigest()[:8])
        assert header_id not in injected_ids
        by_id = {m["id"]: m["memory"] for m in injected}
        for line in bullets:
            mid = "orientation:" + hashlib.sha1(line.encode("utf-8")).hexdigest()[:8]
            assert by_id[mid] == line
    finally:
        store.close()


def test_drm_2_12_register_lines_ids_are_sha1_prefixes(make_cfg):
    """DRM-2.12: register_lines marks each line with orientation:<first 8 hex of sha1>."""
    from mem0_adapter import orientation

    cfg = _cfg_with_pins(make_cfg)
    store = _store(cfg)
    try:
        lines = ["- User: alpha", "- Standing constraints: beta"]
        orientation.register_lines(store, "s-reg", "repo-identity", lines)
        injected = store.injected_memories("s-reg", "repo-identity")
        ids = {m["id"] for m in injected}
        for line in lines:
            assert ("orientation:" + hashlib.sha1(line.encode("utf-8")).hexdigest()[:8]) in ids
        assert {m["memory"] for m in injected} == set(lines)
    finally:
        store.close()


def test_tc_drm_19_short_prompt_emits_without_searcher_bridge_or_mem0(
        make_cfg, monkeypatch):
    """TC-DRM-19: no Searcher, no bridge spawn, no mem0 import on the Turn-1 orientation path."""
    from mem0_adapter import bridge, dispatcher, local_swap, recall

    cfg = _cfg_with_pins(make_cfg)
    monkeypatch.setattr(recall, "Searcher",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("Searcher built")))
    monkeypatch.setattr(local_swap, "searcher",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("cold searcher built")))
    monkeypatch.setattr(bridge, "ensure_bridge",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("ensure_bridge called")))
    store = _store(cfg)
    spy = _SpySearch()
    try:
        out = dispatcher.run("user-prompt", _prompt_payload("s-t19s", "hi"), cfg=cfg,
                             store=store, search_fn=spy)
        assert out and HEADER_PINS in out["additionalContext"]
        assert spy.calls == []
    finally:
        store.close()


def test_tc_drm_19_turn1_orientation_runs_in_fresh_process_without_heavy_imports(tmp_path):
    """TC-DRM-19: a fresh process emits the block and imports no mem0/fastembed."""
    data = tmp_path / "data"
    data.mkdir(parents=True)
    (data / "config.json").write_text(json.dumps({
        "dream": {"orientation_pins": {"user_profile": [
            "Senior DevOps engineer focused on Windows Server, AWS and Jenkins pipelines."]},
            "standing_constraints": []}}), encoding="utf-8")
    script = (
        "import sys, pathlib;"
        f"sys.path.insert(0, {str(ROOT / 'adapter')!r});"
        f"sys.path.insert(0, {str(ROOT / 'adapter' / 'core')!r});"
        "import os;"
        f"os.environ['MEM0_CODE_DATA_DIR'] = {str(data)!r};"
        "from mem0_adapter import dispatcher, orientation;"
        "from mem0_adapter.config import load_config;"
        "import memory_core;"
        f"cfg = load_config(data_dir={str(data)!r}, env={{'MEM0_USER_ID': 'smoke-test'}});"
        "store = memory_core.EvidenceStore(pathlib.Path(cfg.data_dir) / 'evidence.sqlite3');"
        "out = dispatcher.run('user-prompt', "
        "{'hook_event_name': 'userPromptSubmitted', 'session_id': 's', "
        "'cwd': '.', 'prompt': 'hi'}, cfg=cfg, store=store, "
        "search_fn=lambda *a, **k: None);"
        "bad = sorted(m for m in sys.modules if m == 'mem0' or m.startswith('mem0.')"
        " or m == 'fastembed' or m.startswith('fastembed.'));"
        "ok = bool(out and out.get('additionalContext'))"
        ";print(('BAD:' + ','.join(bad)) if bad else 'CLEAN', ok)"
    )
    res = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True,
                         timeout=60)
    assert "CLEAN True" in res.stdout, f"{res.stdout}{res.stderr}"


def test_tc_drm_19_capture_elides_echoed_orientation_pin_line(
        make_cfg, copilot_transcript, monkeypatch):
    """TC-DRM-19 (DRM-2.12): a later capture elides an assistant echo of a pin line."""
    from mem0_adapter import capture, dispatcher, llm_provider, normalizer

    cfg = _cfg_with_pins(make_cfg)
    store = _store(cfg)
    sid = "s-echo-orient"
    cwd = str(Path.cwd())
    try:
        out = dispatcher.run("user-prompt", _prompt_payload(sid, "hi", cwd=cwd),
                             cfg=cfg, store=store, search_fn=_SpySearch())
        lines = out["additionalContext"].splitlines()
        pin_line = next(line for line in lines if line.startswith("- User:"))
        assert len(pin_line) >= 30  # _strip_injected only elides spans of >= 30 chars

        repo = store.repo_for_session(sid, cwd)
        fake = FakeMemory()
        monkeypatch.setattr(llm_provider, "memory", lambda cfg=None: fake)
        tr = copilot_transcript(sid)
        tr.user("thanks")
        tr.assistant(pin_line + " Noted, I will remember that.")
        res = capture.capture_session(sid, reason="flush:stop", cfg=cfg, repo=repo,
                                      store=store, hook_input=tr.hook_input())
        assert res["status"] == "semantic-succeeded", res
        messages = fake.add_calls[0]["messages"]
        assistant = "\n".join(m["content"] for m in messages if m["role"] == "assistant")
        assert normalizer.ELIDED in assistant
        assert PINS_CONFIG["user_profile"][0] not in assistant
    finally:
        store.close()


def test_drm_6_5_orientation_disabled_emits_nothing(make_cfg):
    """DRM-6.5: dream.orientation_enabled=false suppresses the Turn-1 block."""
    from mem0_adapter import dispatcher

    cfg = _cfg_with_pins(make_cfg, orientation_enabled=False)
    store = _store(cfg)
    try:
        out = dispatcher.run("user-prompt", _prompt_payload("s-off", "hi"), cfg=cfg,
                             store=store, search_fn=_SpySearch())
        assert out is None
        repo = store.repo_for_session("s-off", str(Path.cwd()))
        assert store.injected_memories("s-off", repo.identity) == []
    finally:
        store.close()


def test_drm_6_5_pins_only_skips_when_no_index_and_no_pins(make_cfg):
    """DRM-6.5: no index file and empty pins -> nothing to inject."""
    from mem0_adapter import dispatcher

    cfg = make_cfg()
    store = _store(cfg)
    try:
        out = dispatcher.run("user-prompt", _prompt_payload("s-empty", "hi"), cfg=cfg,
                             store=store, search_fn=_SpySearch())
        assert out is None
    finally:
        store.close()


def test_drm_6_5_wrong_user_index_ignored_pins_only_header(make_cfg):
    """§6.3 rule 4 + DRM-6.5: an index file for another user_id falls back to pins only."""
    from mem0_adapter import dispatcher

    cfg = _cfg_with_pins(make_cfg)
    _write_index(cfg, _index(cfg, user_id="someone-else"))
    store = _store(cfg)
    try:
        out = dispatcher.run("user-prompt", _prompt_payload("s-other", "hi"), cfg=cfg,
                             store=store, search_fn=_SpySearch())
        ctx = out["additionalContext"]
        assert ctx.splitlines()[0] == HEADER_PINS
        assert "Senior DevOps engineer; primary stack" not in ctx
    finally:
        store.close()


def test_drm_6_5_first_prompt_prepends_orientation_before_recall(make_cfg):
    """DRM-6.5/§6.6: orientation comes before the recall heading on a long first prompt."""
    from mem0_adapter import dispatcher, recall

    cfg = _cfg_with_pins(make_cfg)
    store = _store(cfg)
    spy = _SpySearch([_recall_mem()])
    try:
        out = dispatcher.run(
            "user-prompt",
            _prompt_payload("s-first-long", "how do we fix the qdrant service crash loop?"),
            cfg=cfg, store=store, search_fn=spy)
        assert spy.calls, "long first prompt still uses the existing search path"
        ctx = out["additionalContext"]
        assert recall.RECALL_HEADING in ctx
        assert ctx.index("Mem0 recalled memories (orientation") < ctx.index(
            recall.RECALL_HEADING)
        assert "RECALLED-MEMORY-TEXT" in ctx
    finally:
        store.close()


def test_drm_6_5_orientation_counts_against_orientation_budget_not_max_context(make_cfg):
    """§6.6 rule 4: the orientation block is bounded by orientation_max_chars; recall budget stays."""
    from mem0_adapter import dispatcher, recall

    long_pin = "P" * 300
    cfg = make_cfg(config_json={
        "max_context_chars": 4000,
        "dream": {"orientation_max_chars": 200,
                  "orientation_pins": {"user_profile": [long_pin],
                                       "standing_constraints": []}},
    })
    store = _store(cfg)
    spy = _SpySearch([_recall_mem()])
    try:
        out = dispatcher.run(
            "user-prompt",
            _prompt_payload("s-budget", "how do we fix the qdrant service crash loop?"),
            cfg=cfg, store=store, search_fn=spy)
        ctx = out["additionalContext"]
        heading_at = ctx.index(recall.RECALL_HEADING)
        orient_part = ctx[:heading_at].strip()
        assert 0 < len(orient_part) <= 200
        assert "RECALLED-MEMORY-TEXT" in ctx[heading_at:]
    finally:
        store.close()


# ================================================================ TC-DRM-20 (DRM-6.7)


def test_tc_drm_20_copilot_pre_compact_flush_without_events_sets_flag(make_cfg):
    """TC-DRM-20 (DRM-6.7): flush reason pre-compact sets the flag even with no unflushed events."""
    from mem0_adapter import dispatcher

    cfg = make_cfg()
    store = _store(cfg)
    try:
        assert not store.has_unflushed_events(
            store.repo_for_session("s-pc", str(Path.cwd())).identity, "s-pc")
        out = dispatcher.run("flush", {"session_id": "s-pc", "cwd": str(Path.cwd())},
                             cfg=cfg, store=store, reason="pre-compact")
        assert out is None
        value = store.setting("mem0.post_compact:s-pc")
        assert value, "pre-compact flush must set the post-compact flag"
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        assert abs((datetime.now(timezone.utc) - parsed).total_seconds()) < 60
    finally:
        store.close()


def test_drm_6_7_non_pre_compact_flush_does_not_set_flag(make_cfg):
    """DRM-6.7: other flush reasons leave the post-compact flag unset."""
    from mem0_adapter import dispatcher

    cfg = make_cfg()
    store = _store(cfg)
    try:
        dispatcher.run("flush", {"session_id": "s-npc", "cwd": str(Path.cwd())},
                       cfg=cfg, store=store, reason="manual")
        assert store.setting("mem0.post_compact:s-npc") == ""
    finally:
        store.close()


def test_tc_drm_20_claude_session_start_compact_sets_flag(make_cfg):
    """TC-DRM-20 (DRM-6.7): Claude session-start with source == compact sets the flag."""
    from mem0_adapter import dispatcher

    cfg = make_cfg()
    store = _store(cfg)
    try:
        payload = {"hook_event_name": "SessionStart", "session_id": "s-claude-pc",
                   "source": "compact", "cwd": str(Path.cwd())}
        assert dispatcher.run("session-start", payload, cfg=cfg, store=store) is None
        value = store.setting("mem0.post_compact:s-claude-pc")
        assert value
        datetime.fromisoformat(value.replace("Z", "+00:00"))

        startup = {"hook_event_name": "SessionStart", "session_id": "s-claude-start",
                   "source": "startup", "cwd": str(Path.cwd())}
        dispatcher.run("session-start", startup, cfg=cfg, store=store)
        assert store.setting("mem0.post_compact:s-claude-start") == ""
    finally:
        store.close()


def test_drm_6_7_flag_helpers_set_and_pop(make_cfg):
    """§8.4/§8.5: set_post_compact_flag / pop_post_compact_flag use the evidence setting."""
    from mem0_adapter import orientation

    cfg = make_cfg()
    store = _store(cfg)
    try:
        assert orientation.pop_post_compact_flag(store, "s-missing") is False
        orientation.set_post_compact_flag(store, "s-x")
        assert store.setting("mem0.post_compact:s-x")
        assert orientation.pop_post_compact_flag(store, "s-x") is True
        assert store.setting("mem0.post_compact:s-x") == ""
        assert orientation.pop_post_compact_flag(store, "s-x") is False
    finally:
        store.close()


def test_tc_drm_20_next_prompt_injects_compact_block_exactly_once(make_cfg):
    """TC-DRM-20 (DRM-6.7): the next prompt injects the compact block once, then clears the flag."""
    import memory_core
    from mem0_adapter import dispatcher

    cfg = _cfg_with_pins(make_cfg)
    now = now_utc()
    _write_index(cfg, _index(cfg, active_projects=[
        {"project_id": f"github.com/fghxu/PROJ-{i}", "workspace_path": f"C:\\git\\PROJ-{i}",
         "last_session_at": iso(now - timedelta(days=i)), "session_count": i,
         "summary": f"Summary PROJ-{i} " + "s" * 60, "citations": []}
        for i in range(1, 5)]))
    store = _store(cfg)
    sid = "s-compact-next"
    cwd = str(Path.cwd())
    try:
        # make the session non-first so the next prompt is a Turn-2-style prompt
        memory_core.record_user_prompt(store, {"session_id": sid, "cwd": cwd,
                                               "prompt": "earlier question"})
        dispatcher.run("flush", {"session_id": sid, "cwd": cwd}, cfg=cfg, store=store,
                       reason="pre-compact")
        assert store.setting(f"mem0.post_compact:{sid}")

        out = dispatcher.run("user-prompt", _prompt_payload(sid, "ok", cwd=cwd),
                             cfg=cfg, store=store, search_fn=_SpySearch())
        assert out and "additionalContext" in out
        ctx = out["additionalContext"]
        lines = ctx.splitlines()
        assert lines[0].startswith(HEADER_PREFIX)
        assert len(ctx) <= cfg.dream["orientation_compact_chars"] == 900
        assert "PROJ-1" in ctx and "PROJ-2" in ctx
        assert "PROJ-3" not in ctx and "PROJ-4" not in ctx
        assert "jenkins crumb 403" in ctx  # topic names kept in compact mode
        assert store.setting(f"mem0.post_compact:{sid}") == "", "flag must be cleared"

        # the following prompt must not inject orientation again
        out2 = dispatcher.run("user-prompt", _prompt_payload(sid, "hi", cwd=cwd),
                              cfg=cfg, store=store, search_fn=_SpySearch())
        assert out2 is None
    finally:
        store.close()


def test_drm_6_7_compact_reinjection_disabled_by_config(make_cfg):
    """DRM-6.7: reinject_orientation_after_compact=false leaves the flag and injects nothing."""
    import memory_core
    from mem0_adapter import dispatcher

    cfg = make_cfg(config_json={
        "dream": {"orientation_pins": PINS_CONFIG},
        "recall_mid_session": {"reinject_orientation_after_compact": False}})
    store = _store(cfg)
    sid = "s-no-reinject"
    cwd = str(Path.cwd())
    try:
        memory_core.record_user_prompt(store, {"session_id": sid, "cwd": cwd,
                                               "prompt": "earlier question"})
        dispatcher.run("flush", {"session_id": sid, "cwd": cwd}, cfg=cfg, store=store,
                       reason="pre-compact")
        assert store.setting(f"mem0.post_compact:{sid}")
        out = dispatcher.run("user-prompt", _prompt_payload(sid, "hi", cwd=cwd),
                             cfg=cfg, store=store, search_fn=_SpySearch())
        assert out is None
        assert store.setting(f"mem0.post_compact:{sid}"), "disabled config must not clear the flag"
    finally:
        store.close()


# ================================================================ DRM-6.10 installer coverage


def test_drm_6_10_installer_coverage_tables_need_no_registration_change():
    """DRM-6.10: Copilot medium/full have preCompact; Claude medium has SessionStart; Codex PreCompact."""
    from mem0_adapter import install

    for coverage in ("medium", "full"):
        entries = install.COVERAGE_EVENTS[coverage]
        assert any(entry[0] == "preCompact" and entry[1] == "flush --reason pre-compact"
                   for entry in entries), coverage
    for coverage in ("medium", "full"):
        assert "SessionStart" in install.CLAUDE_COVERAGE[coverage], coverage
    assert install.CODEX_EVENTS.get("PreCompact", (None,))[0] == "flush --reason pre-compact"


# ================================================================ DRM-6 dream config validation (§6.2 rule 3)


def test_spec_6_2_dream_valid_values_load(make_cfg):
    """§6.2 rule 3: valid dream enum/range values load."""
    cfg = make_cfg(config_json={"dream": {
        "mode": "apply", "commit_mode": "shadow_alias",
        "instructions": "i" * 2000,
        "orientation_pins": {"user_profile": ["p" * 300] * 5,
                             "standing_constraints": ["c" * 300] * 5},
        "orientation_max_chars": 1, "orientation_compact_chars": 1,
        "orientation_max_age_days": 1, "active_project_window_days": 1,
        "tight_cosine_threshold": 0.0, "theme_cosine_threshold": 1.0,
    }})
    assert cfg.dream["mode"] == "apply"
    assert cfg.dream["commit_mode"] == "shadow_alias"


@pytest.mark.parametrize("dream_overrides", [
    {"mode": "dry-run"},
    {"commit_mode": "atomic"},
    {"instructions": "i" * 2001},
    {"orientation_pins": {"user_profile": ["p" * 301], "standing_constraints": []}},
    {"orientation_pins": {"user_profile": [], "standing_constraints": ["c" * 301]}},
    {"orientation_pins": {"user_profile": ["p"] * 6, "standing_constraints": []}},
    {"orientation_pins": {"user_profile": [], "standing_constraints": ["c"] * 6}},
    {"orientation_max_chars": 0},
    {"orientation_compact_chars": 0},
    {"orientation_max_age_days": 0},
    {"active_project_window_days": 0},
    {"tight_cosine_threshold": 1.5},
    {"theme_cosine_threshold": -0.1},
    {"enabled": "yes"},
    {"orientation_enabled": 1},
    {"decay_floor": 2.0},
    {"max_archive_fraction": 1.5},
])
def test_spec_6_2_dream_invalid_values_raise_config_error(make_cfg, dream_overrides):
    from mem0_adapter.config import ConfigError

    with pytest.raises(ConfigError):
        make_cfg(config_json={"dream": dream_overrides})


# ================================================================ DRM-6.8 delete propagation


def _rewrite_index(cfg):
    idx = {
        "schema_version": 2,
        "user_id": cfg.user_id,
        "generated_at": utc_iso(),
        "generator": "dream",
        "user_profile": [
            {"text": "Profile cites m1", "citations": ["m1"]},
            {"text": "Profile cites m2", "citations": ["m2"]},
        ],
        "standing_constraints": [
            {"text": "Constraint cites m1 and m3", "citations": ["m1", "m3"]},
            {"text": "Constraint cites m2", "citations": ["m2"]},
        ],
        "active_projects": [
            {"project_id": "proj-a", "workspace_path": "C:/a",
             "last_session_at": utc_iso(), "session_count": 2,
             "summary": "Project cites m1", "citations": ["m1"]},
            {"project_id": "proj-b", "workspace_path": "C:/b",
             "last_session_at": utc_iso(), "session_count": 3,
             "summary": "Project cites m2", "citations": ["m2"]},
        ],
    }
    return idx


def test_drm_6_8_rewrite_without_removes_intersecting_bullets(make_cfg, monkeypatch):
    """DRM-6.8: bullets whose citations intersect memory_ids are removed; others remain."""
    from mem0_adapter import locks, orientation

    cfg = make_cfg()
    _write_index(cfg, _rewrite_index(cfg))
    lock_calls = []

    class _SpyLock:
        def __init__(self, cfg_, timeout=None, **kw):
            lock_calls.append({"cfg": cfg_, "timeout": timeout})

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(locks, "qdrant_write_lock", _SpyLock)
    changed = orientation.rewrite_without(cfg, {"m1"})
    assert changed is True
    assert lock_calls and lock_calls[0]["cfg"] is cfg

    idx = orientation.load_index(cfg)
    assert idx is not None
    profile = [b["text"] if isinstance(b, dict) else b for b in idx["user_profile"]]
    assert profile == ["Profile cites m2"]
    constraints = [b["text"] if isinstance(b, dict) else b
                   for b in idx["standing_constraints"]]
    assert constraints == ["Constraint cites m2"]
    projects = [p["project_id"] for p in idx["active_projects"]]
    assert projects == ["proj-b"]


def test_drm_6_8_rewrite_without_atomic_replace_leaves_no_temp_file(make_cfg):
    """DRM-6.8: rewrite writes <file>.tmp then os.replace, leaving no leftover temp file."""
    from mem0_adapter import orientation

    cfg = make_cfg()
    path = _write_index(cfg, _rewrite_index(cfg))
    assert orientation.rewrite_without(cfg, {"m2"}) is True
    assert path.exists()
    json.loads(path.read_text(encoding="utf-8"))  # file is complete, valid JSON
    siblings = sorted(p.name for p in path.parent.iterdir())
    assert siblings == [path.name]


def test_drm_6_8_rewrite_without_tolerates_absent_and_malformed_citations(make_cfg):
    """DRM-6.8: bullets with missing/empty/string citations are handled without crashing."""
    from mem0_adapter import orientation

    cfg = make_cfg()
    idx = {
        "schema_version": 2,
        "user_id": cfg.user_id,
        "generated_at": utc_iso(),
        "generator": "dream",
        "user_profile": [
            {"text": "no citations key"},
            {"text": "empty citations", "citations": []},
            {"text": "scalar citation", "citations": "m1"},
            {"text": "list citation", "citations": ["m1"]},
        ],
        "standing_constraints": ["plain string bullet with no citations"],
        "active_projects": [],
    }
    _write_index(cfg, idx)
    assert orientation.rewrite_without(cfg, {"m1"}) is True
    after = orientation.load_index(cfg)
    texts = [b["text"] if isinstance(b, dict) else b for b in after["user_profile"]]
    assert "no citations key" in texts
    assert "empty citations" in texts
    assert "list citation" not in texts
    assert after["standing_constraints"] == ["plain string bullet with no citations"]


def test_drm_6_8_rewrite_without_returns_false_for_missing_or_invalid_index(make_cfg):
    """DRM-6.8: missing or corrupt index -> no write, returns False, never raises."""
    from mem0_adapter import orientation

    cfg = make_cfg(name="missing")
    assert orientation.rewrite_without(cfg, {"m1"}) is False
    assert not Path(orientation.index_path(cfg)).exists()

    cfg_bad = make_cfg(name="corrupt")
    path = Path(orientation.index_path(cfg_bad))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not-json", encoding="utf-8")
    assert orientation.rewrite_without(cfg_bad, {"m1"}) is False
    assert path.read_text(encoding="utf-8") == "{not-json"


def test_drm_6_8_rewrite_without_lock_timeout_returns_false_without_writing(
        make_cfg, monkeypatch):
    """DRM-6.8: when the qdrant write lock cannot be taken, rewrite aborts cleanly."""
    from mem0_adapter import locks, orientation

    cfg = make_cfg()
    path = _write_index(cfg, _rewrite_index(cfg))
    before = path.read_text(encoding="utf-8")

    class _BusyLock:
        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            raise locks.LockTimeout("busy")

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(locks, "qdrant_write_lock", _BusyLock)
    assert orientation.rewrite_without(cfg, {"m1"}) is False
    assert path.read_text(encoding="utf-8") == before


def test_drm_6_8_rewrite_without_no_matching_ids_keeps_file_valid(make_cfg):
    """DRM-6.8: deleting an id that no bullet cites leaves the index intact."""
    from mem0_adapter import orientation

    cfg = make_cfg()
    _write_index(cfg, _rewrite_index(cfg))
    orientation.rewrite_without(cfg, {"not-cited-anywhere"})
    idx = orientation.load_index(cfg)
    assert len(idx["user_profile"]) == 2
    assert len(idx["standing_constraints"]) == 2
    assert len(idx["active_projects"]) == 2
