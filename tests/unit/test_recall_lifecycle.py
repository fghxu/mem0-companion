"""TC-DRM-17, TC-DRM-18 and DRM-9.3, DRM-9.6, DRM-9.8 tests (DESIGN-DREAM-003 §8.1-8.3).

Covers REST-layer archived exclusion, the semantic_score field, the ranking formula
(recency from last_seen_at, recurrence, decay, epistemic weights), the recall badges
and the inheritance of archived exclusion by dedupe and eval.
"""
from __future__ import annotations

import json
import math
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from conftest import (
    FakeQdrantRest,
    FakeSearcher,
    backdate_memory_created,
    iso,
    seed_session_row,
)

ROOT = Path(__file__).resolve().parents[2]
for _p in (ROOT / "adapter", ROOT / "adapter" / "core"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

TOPO = {"embed_model": "BAAI/bge-small-en-v1.5", "host": "127.0.0.1",
        "port": 6333, "collection": "mem0-test", "dims": 4}
SEP = " · "


def _stub_real_searcher(monkeypatch, fake: FakeQdrantRest, scores=None,
                        default_score=0.9):
    """Real recall.Searcher with embedding + REST stubbed against FakeQdrantRest."""
    from mem0_adapter import recall

    s = recall.Searcher(topology=dict(TOPO))
    monkeypatch.setattr(s, "_load_models", lambda: None)
    monkeypatch.setattr(s, "_embed_dense", lambda text: [0.0, 0.0, 0.0, 0.0])
    monkeypatch.setattr(s, "_embed_sparse",
                        lambda text: {"indices": [0], "values": [1.0]})
    bodies: list[dict] = []

    def _rest(body, deadline):
        bodies.append(body)
        if isinstance(body.get("vector"), dict):  # bm25 leg
            return []
        recs = fake.scroll_filtered(body.get("filter"), limit=body.get("limit", 100))
        return [{"id": r["id"],
                 "score": (scores or {}).get(r["id"], default_score),
                 "payload": r["payload"]} for r in recs]

    monkeypatch.setattr(s, "_rest", _rest)
    return s, bodies


# One shared "now" stamp so every _fresh_mem has an identical recency (exact ties stay ties).
_IMPORT_NOW = iso(datetime.now(timezone.utc))


def _fresh_mem(mid: str, vector: float, **meta) -> dict:
    now = _IMPORT_NOW
    md = {"project_id": "projX", "session_start": now}
    md.update(meta)
    return {"id": mid, "memory": mid, "score": vector, "metadata": md, "created_at": now}


def _vec_for_base(target_base: float) -> float:
    """Vector whose fresh, no-project, no-tag base equals target_base."""
    return (target_base - 0.25) / 0.65


def _ranked_ids(memories, cfg=None, project=None, **kw):
    from mem0_adapter import recall

    return [m["id"] for m in recall.rank(memories, current_project=project, cfg=cfg, **kw)]


def _simple_mem(mid: str, text: str, *, session_id: str = "sess-00000001",
                **meta) -> dict:
    now = iso(datetime.now(timezone.utc))
    md = {"session_id": session_id, "project_id": "projX", "host": "vscode",
          "session_start": now, "workspace_path": "C:/proj"}
    md.update(meta)
    return {"id": mid, "memory": text, "score": 0.8, "metadata": md,
            "created_at": now}


# ---------------------------------------------------------------- TC-DRM-17 (DRM-9.1, 9.2, 7.8)


def test_tc_drm_17_with_exclusions_builds_must_not_conditions():
    """DRM-9.1/9.2: with_exclusions appends archived/origin must_not conditions."""
    from mem0_adapter import recall

    flt = recall.build_qdrant_filter({"user_id": "u"})
    out = recall.with_exclusions(flt, exclude_archived=True)
    assert out["must_not"] == [{"key": "archived", "match": {"value": True}}]
    assert out["must"] == flt["must"]
    assert "must_not" not in flt, "input filter must not be mutated"

    out2 = recall.with_exclusions(flt, exclude_archived=True,
                                  exclude_origins=("dream", "backfill"))
    assert out2["must_not"] == [
        {"key": "archived", "match": {"value": True}},
        {"key": "origin", "match": {"value": "dream"}},
        {"key": "origin", "match": {"value": "backfill"}},
    ]

    existing = {"must": flt["must"],
                "must_not": [{"key": "tags", "match": {"value": "x"}}]}
    appended = recall.with_exclusions(existing, exclude_archived=True)
    assert len(appended["must_not"]) == 2
    assert existing["must_not"] == [{"key": "tags", "match": {"value": "x"}}]

    assert recall.with_exclusions(flt, exclude_archived=False) == flt
    assert recall.with_exclusions(None, exclude_archived=False) is None
    assert recall.with_exclusions(None, exclude_archived=True) == {
        "must_not": [{"key": "archived", "match": {"value": True}}]}


def test_tc_drm_17_search_excludes_archived_and_returns_points_without_key(monkeypatch):
    """TC-DRM-17: Searcher.search/search_similar exclude archived=true; legacy points return."""
    fake = FakeQdrantRest()
    fake.add_point("arch", {"data": "archived", "user_id": "u", "archived": True})
    fake.add_point("active", {"data": "active", "user_id": "u", "archived": False})
    fake.add_point("legacy", {"data": "legacy", "user_id": "u"})  # no archived key
    s, bodies = _stub_real_searcher(monkeypatch, fake)

    res = s.search("query", filters={"user_id": "u"}, limit=10)
    assert {m["id"] for m in res} == {"active", "legacy"}
    assert {"key": "archived", "match": {"value": True}} in bodies[0]["filter"]["must_not"]

    sim = s.search_similar("text", filters={"user_id": "u"}, limit=10)
    assert {m["id"] for m in sim} == {"active", "legacy"}
    assert {"key": "archived", "match": {"value": True}} in bodies[-1]["filter"]["must_not"]


def test_tc_drm_17_exclude_archived_false_returns_archived_points(monkeypatch):
    """DRM-9.1: exclude_archived=False opts out of the exclusion."""
    fake = FakeQdrantRest()
    fake.add_point("arch", {"data": "archived", "user_id": "u", "archived": True})
    fake.add_point("active", {"data": "active", "user_id": "u", "archived": False})
    s, bodies = _stub_real_searcher(monkeypatch, fake)

    res = s.search("query", filters={"user_id": "u"}, limit=10, exclude_archived=False)
    assert "arch" in {m["id"] for m in res}
    assert "must_not" not in bodies[0]["filter"]

    sim = s.search_similar("text", filters={"user_id": "u"}, limit=10,
                           exclude_archived=False)
    assert "arch" in {m["id"] for m in sim}


def test_tc_drm_17_search_similar_exclude_origins_dream(monkeypatch):
    """TC-DRM-17 (DRM-9.2): exclude_origins=('dream',) adds a must_not origin condition."""
    fake = FakeQdrantRest()
    fake.add_point("dream1", {"data": "dream", "user_id": "u", "origin": "dream"})
    fake.add_point("live1", {"data": "live", "user_id": "u", "origin": "live"})
    fake.add_point("noorigin", {"data": "legacy", "user_id": "u"})
    s, bodies = _stub_real_searcher(monkeypatch, fake)

    sim = s.search_similar("text", filters={"user_id": "u"}, limit=10,
                           exclude_origins=("dream",))
    assert {m["id"] for m in sim} == {"live1", "noorigin"}
    must_not = bodies[-1]["filter"]["must_not"]
    assert {"key": "origin", "match": {"value": "dream"}} in must_not
    assert {"key": "archived", "match": {"value": True}} in must_not


def test_tc_drm_17_bridge_search_payload_respects_exclude_archived_and_legacy_doubles():
    """TC-DRM-17 (DRM-7.8): /search accepts exclude_archived (default true); results carry semantic_score."""
    from mem0_adapter import bridge

    fake = FakeQdrantRest()
    fake.add_point("arch", {"data": "archived", "user_id": "u", "archived": True})
    fake.add_point("active", {"data": "active", "user_id": "u", "archived": False})
    searcher = FakeSearcher(qdrant=fake)

    default = bridge.search_payload(searcher, {"query": "q", "filters": {"user_id": "u"}})
    assert {m["id"] for m in default} == {"active"}
    assert searcher.calls[-1]["exclude_archived"] is True
    assert all(m["semantic_score"] == m["score"] for m in default)

    as_false = bridge.search_payload(
        searcher, {"query": "q", "filters": {"user_id": "u"}, "exclude_archived": False})
    assert {m["id"] for m in as_false} == {"arch", "active"}
    assert searcher.calls[-1]["exclude_archived"] is False

    as_true = bridge.search_payload(
        searcher, {"query": "q", "filters": {"user_id": "u"}, "exclude_archived": True})
    assert {m["id"] for m in as_true} == {"active"}
    assert searcher.calls[-1]["exclude_archived"] is True

    class _LegacySearcher:
        topology = {"embed_model": "m"}

        def search(self, query, *, filters, limit, threshold=0.1):
            return [{"id": "legacy-hit", "memory": "legacy", "score": 0.5}]

    # the default path (value true) must call search exactly as before
    assert bridge.search_payload(_LegacySearcher(), {"query": "q"})[0]["id"] == "legacy-hit"
    assert bridge.search_payload(
        _LegacySearcher(), {"query": "q", "exclude_archived": True})[0]["id"] == "legacy-hit"


def test_tc_drm_17_bridge_search_sends_exclude_archived_and_timeout(make_cfg, monkeypatch):
    """DRM-7.8/§8.8.5: bridge_search adds exclude_archived to the body and honours timeout."""
    from mem0_adapter import bridge

    cfg = make_cfg()
    sent = []

    class _Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return b'{"results": [{"id": "m1", "score": 0.9, "semantic_score": 0.9}]}'

    def fake_urlopen(req, timeout=None):
        sent.append({"url": req.full_url, "data": json.loads(req.data.decode()),
                     "timeout": timeout})
        return _Resp()

    monkeypatch.setattr(bridge.urlrequest, "urlopen", fake_urlopen)
    hits = bridge.bridge_search(cfg, "q", filters={"user_id": "u"}, limit=5,
                                threshold=0.1, timeout=0.12)
    assert hits[0]["semantic_score"] == 0.9
    assert sent[-1]["data"]["exclude_archived"] is True
    assert sent[-1]["timeout"] == pytest.approx(0.12)
    bridge.bridge_search(cfg, "q", filters={"user_id": "u"}, limit=5, exclude_archived=False)
    assert sent[-1]["data"]["exclude_archived"] is False


# ---------------------------------------------------------------- DRM-9.3 semantic_score


def test_drm_9_3_score_and_rank_keeps_raw_semantic_score():
    """DRM-9.3: score_and_rank adds 'semantic' equal to the raw semantic score."""
    from mem0_adapter import recall

    scored = recall.score_and_rank(
        [{"id": "a", "score": 0.72, "payload": {"data": "x"}},
         {"id": "b", "score": 0.40, "payload": {"data": "y"}}],
        bm25_scores={"a": 0.5}, threshold=0.1, top_k=5)
    by_id = {s["id"]: s for s in scored}
    assert by_id["a"]["semantic"] == 0.72
    assert by_id["a"]["score"] == pytest.approx((0.72 + 0.5) / 2.0)
    assert by_id["a"]["payload"] == {"data": "x"}
    assert by_id["b"]["semantic"] == 0.40
    assert by_id["b"]["score"] == pytest.approx(0.40 / 2.0)


def test_drm_9_3_searcher_to_memory_exposes_semantic_score():
    """DRM-9.3: Searcher._to_memory copies semantic -> semantic_score (fallback: score)."""
    from mem0_adapter import recall

    s = recall.Searcher(topology=dict(TOPO))
    m = s._to_memory({"id": "a", "score": 0.6, "semantic": 0.7,
                      "payload": {"data": "text"}})
    assert m["score"] == 0.6
    assert m["semantic_score"] == 0.7
    # search_similar has no 'semantic' key: the raw cosine is the semantic score
    m2 = s._to_memory({"id": "b", "score": 0.55, "payload": {"data": "text"}})
    assert m2["score"] == 0.55
    assert m2["semantic_score"] == 0.55


def test_tc_drm_17_hybrid_search_results_carry_semantic_score(monkeypatch):
    """DRM-9.3: hybrid Searcher.search results expose the raw dense score as semantic_score."""
    fake = FakeQdrantRest()
    fake.add_point("a", {"data": "x", "user_id": "u"})
    s, _ = _stub_real_searcher(monkeypatch, fake, scores={"a": 0.8})
    res = s.search("q", filters={"user_id": "u"}, limit=5)
    assert res[0]["semantic_score"] == pytest.approx(0.8)
    assert res[0]["score"] == pytest.approx(0.8)  # no bm25 leg -> max_possible 1.0


# ---------------------------------------------------------------- TC-DRM-18 (DRM-9.4, DRM-9.5)


@pytest.mark.parametrize("module_name", ["recall", "local_swap"])
def test_drm_9_4_age_days_uses_latest_valid_timestamp(module_name):
    """DRM-9.4: age uses the latest valid timestamp among last_seen_at/session_start/created_at."""
    import importlib

    mod = importlib.import_module(f"mem0_adapter.{module_name}")
    now = datetime.now(timezone.utc)
    old = iso(now - timedelta(days=200))
    recent = iso(now - timedelta(days=2))
    older = iso(now - timedelta(days=300))

    assert mod._age_days({"session_start": old}, old) == pytest.approx(200, abs=0.1)
    assert mod._age_days({"session_start": old, "last_seen_at": recent},
                         old) == pytest.approx(2, abs=0.1)
    assert mod._age_days({"session_start": old, "last_seen_at": recent},
                         recent) == pytest.approx(2, abs=0.1)
    # session_start newer than last_seen_at wins (latest valid)
    assert mod._age_days({"session_start": old, "last_seen_at": older},
                         recent) == pytest.approx(200, abs=0.1)
    # invalid last_seen_at falls back to the next valid timestamp
    assert mod._age_days({"session_start": old, "last_seen_at": "not-a-date"},
                         old) == pytest.approx(200, abs=0.1)
    assert mod._age_days({"last_seen_at": "garbage"}, recent) == pytest.approx(2, abs=0.1)
    # missing timestamps -> 3650.0
    assert mod._age_days({}, None) == 3650.0
    assert mod._age_days({"session_start": "not-a-date"}, None) == 3650.0
    assert mod._age_days({"last_seen_at": "not-a-date"}, "also-bad") == 3650.0
    # naive timestamp treated as UTC
    naive = (now - timedelta(days=10)).replace(tzinfo=None).isoformat()
    assert mod._age_days({"last_seen_at": naive}, None) == pytest.approx(10, abs=0.1)


def test_drm_9_4_local_swap_rank_uses_last_seen_at():
    """§8.2.4: local_swap._rank keeps its formula but uses the new _age_days."""
    from mem0_adapter import local_swap

    now = iso(datetime.now(timezone.utc))
    old = iso(datetime.now(timezone.utc) - timedelta(days=400))
    reinforced = {"id": "reinforced", "score": 0.5, "memory": "x",
                  "metadata": {"project_id": "p", "session_start": old,
                               "last_seen_at": now}}
    stale = {"id": "stale", "score": 0.62, "memory": "y",
             "metadata": {"project_id": "p", "session_start": old}}
    ranked = local_swap._rank([stale, reinforced], current_project=None)
    assert [m["id"] for m in ranked] == ["reinforced", "stale"]


def test_tc_drm_18_legacy_rank_order_equals_pre_change_formula(make_cfg):
    """TC-DRM-18 (DRM-9.5): legacy points (no new keys) rank exactly as the old formula."""
    from mem0_adapter import recall
    from mem0_adapter import tags as tags_mod

    cfg = make_cfg()
    now = datetime.now(timezone.utc)
    memories = [
        _fresh_mem("m1", 0.90, session_start="2024-01-01T00:00:00Z", project_id="projX"),
        _fresh_mem("m2", 0.85, session_start="2026-11-01T00:00:00Z", project_id="other"),
        _fresh_mem("m3", 0.80, session_start="2026-12-01T00:00:00Z", project_id="projX",
                   tags=["splunk", "upgrade"]),
        _fresh_mem("m4", 0.70, session_start="2025-06-01T00:00:00Z", project_id="projX",
                   tags=["splunk"]),
        _fresh_mem("m5", 0.95, session_start="2026-12-20T00:00:00Z", project_id="other"),
        _fresh_mem("m6", 0.60, session_start="2026-12-24T00:00:00Z", project_id="projX",
                   tags=["other"]),
    ]
    query = "how to upgrade splunk #splunk"

    def legacy_final(m):
        meta = m["metadata"]
        vector = min(max(float(m["score"]), 0.0), 1.0)
        when = datetime.fromisoformat(str(meta["session_start"]).replace("Z", "+00:00"))
        age = max(0.0, (now - when).total_seconds() / 86400.0)
        recency = math.exp(-age / 365.0)
        project = 1.0 if meta.get("project_id") == "projX" else 0.0
        base = 0.65 * vector + 0.25 * recency + 0.10 * project
        explicit = set(tags_mod.normalize_tags([])) | set(tags_mod.extract_hashtags(query))
        query_words = set(re.findall(r"[a-z0-9._/-]{3,}", query.lower())) - explicit
        mem_tags = set(tags_mod.normalize_tags(meta.get("tags")))
        ht = min(0.24, 0.12 * len(mem_tags & explicit))
        kw = min(0.12, 0.05 * len(mem_tags & query_words))
        return min(1.0, base + ht + kw)

    ordered = sorted(memories, key=legacy_final, reverse=True)
    expected = [m["id"] for m in ordered]
    actual = _ranked_ids(memories, cfg=cfg, project="projX", query=query)
    assert actual == expected


def test_tc_drm_18_last_seen_at_today_resets_recency(make_cfg):
    """TC-DRM-18 (DRM-9.4): last_seen_at near now resets recency to ~1.0 despite an old session."""
    from mem0_adapter import recall

    cfg = make_cfg()
    now = iso(datetime.now(timezone.utc))
    old = iso(datetime.now(timezone.utc) - timedelta(days=400))
    reinforced = _fresh_mem("reinforced", 0.5, session_start=old, last_seen_at=now)
    stale = _fresh_mem("stale", 0.62, session_start=old)
    ranked = recall.rank([stale, reinforced], current_project=None, cfg=cfg)
    assert [m["id"] for m in ranked] == ["reinforced", "stale"]


def test_tc_drm_18_decay_factor_applies_and_clamps(make_cfg):
    """TC-DRM-18 (§6.7): decay = clamp(decay_factor, 0.40, 1.00)."""
    cfg = make_cfg()
    decayed = _fresh_mem("decayed", 0.9, decay_factor=0.5)
    fresh = _fresh_mem("fresh", 0.6)  # absent decay_factor -> 1.0
    # (0.65*0.9 + 0.25) * 0.5 = 0.4175 < 0.65*0.6 + 0.25 = 0.64
    assert _ranked_ids([decayed, fresh], cfg=cfg) == ["fresh", "decayed"]

    # clamp to 0.40: 0.05 and 0.40 tie (both clamp to 0.40)
    a = _fresh_mem("a", 0.8, decay_factor=0.05)
    b = _fresh_mem("b", 0.8, decay_factor=0.40)
    assert _ranked_ids([a, b], cfg=cfg) == ["a", "b"]
    assert _ranked_ids([b, a], cfg=cfg) == ["b", "a"]

    # clamp to 1.00: 2.0 and 1.0 tie
    c = _fresh_mem("c", 0.8, decay_factor=2.0)
    d = _fresh_mem("d", 0.8, decay_factor=1.0)
    assert _ranked_ids([c, d], cfg=cfg) == ["c", "d"]
    assert _ranked_ids([d, c], cfg=cfg) == ["d", "c"]


def test_tc_drm_18_epistemic_weights_apply(make_cfg):
    """TC-DRM-18 (§6.7): inferred 0.95, unverifiable 0.97, everything else 1.00."""
    cfg = make_cfg()

    inferred = _fresh_mem("inferred", _vec_for_base(0.80),
                          epistemic_status="inferred")            # 0.80 * 0.95 = 0.76
    above = _fresh_mem("above", _vec_for_base(0.77))              # 0.77
    assert _ranked_ids([inferred, above], cfg=cfg) == ["above", "inferred"]

    unver = _fresh_mem("unver", _vec_for_base(0.80),
                       epistemic_status="unverifiable")           # 0.80 * 0.97 = 0.776
    slightly_above = _fresh_mem("slightly-above", _vec_for_base(0.778))
    assert _ranked_ids([unver, slightly_above], cfg=cfg) == ["slightly-above", "unver"]
    lower = _fresh_mem("lower", _vec_for_base(0.765))
    assert _ranked_ids([lower, unver], cfg=cfg) == ["unver", "lower"]

    for status in ("transcript_verified", "user_asserted", "quarantined", "corrected",
                   "consolidated", "verified_procedure", None):
        meta = {} if status is None else {"epistemic_status": status}
        x = _fresh_mem("x", _vec_for_base(0.80), **meta)
        y = _fresh_mem("y", _vec_for_base(0.80))
        assert _ranked_ids([x, y], cfg=cfg) == ["x", "y"], status
        assert _ranked_ids([y, x], cfg=cfg) == ["y", "x"], status


def test_tc_drm_18_recurrence_bonus_and_cap(make_cfg):
    """TC-DRM-18 (§6.7): recurrence = min(0.06, 0.02*log2(count)) when count >= 2."""
    cfg = make_cfg()

    # count 2 -> +0.02 pins the slope exactly
    a2 = _fresh_mem("count2", _vec_for_base(0.80), encounter_count=2)  # 0.82
    b = _fresh_mem("b", _vec_for_base(0.819))
    c = _fresh_mem("c", _vec_for_base(0.821))
    assert _ranked_ids([a2, b, c], cfg=cfg) == ["c", "count2", "b"]

    # count 4 -> +0.04
    a4 = _fresh_mem("count4", _vec_for_base(0.80), encounter_count=4)  # 0.84
    assert _ranked_ids([a4, _fresh_mem("b4", _vec_for_base(0.835)),
                        _fresh_mem("c4", _vec_for_base(0.845))],
                       cfg=cfg) == ["c4", "count4", "b4"]

    # count 8 -> +0.06
    a8 = _fresh_mem("count8", _vec_for_base(0.80), encounter_count=8)  # 0.86
    assert _ranked_ids([a8, _fresh_mem("b8", _vec_for_base(0.855)),
                        _fresh_mem("c8", _vec_for_base(0.865))],
                       cfg=cfg) == ["c8", "count8", "b8"]

    # capped at 0.06: count 64 / 1024 cannot exceed base + 0.06
    for count in (64, 1024):
        high = _fresh_mem(f"count{count}", _vec_for_base(0.80), encounter_count=count)
        ref = _fresh_mem("ref", _vec_for_base(0.87))
        assert _ranked_ids([high, ref], cfg=cfg) == ["ref", f"count{count}"], count

    # count 1 / 0 / absent -> no recurrence bonus
    base_mem = _fresh_mem("one", _vec_for_base(0.80), encounter_count=1)
    base_zero = _fresh_mem("zero", _vec_for_base(0.80), encounter_count=0)
    base_absent = _fresh_mem("absent", _vec_for_base(0.80))
    tiny = _fresh_mem("tiny", _vec_for_base(0.8005))
    for mem in (base_mem, base_zero, base_absent):
        assert _ranked_ids([mem, tiny], cfg=cfg) == ["tiny", mem["id"]]


def test_tc_drm_18_recurrence_is_inside_decay_and_epistemic_weights(make_cfg):
    """§6.7: final = min(1.0, (base + bonuses + recurrence) * decay * w_epistemic)."""
    cfg = make_cfg()
    # count 64 on base 0.80, decay 0.5, inferred:
    # right: (0.80 + 0.06) * 0.5 * 0.95 = 0.4085
    clever = _fresh_mem("clever", _vec_for_base(0.80), encounter_count=64,
                        decay_factor=0.5, epistemic_status="inferred")
    # base 0.70, decay 0.6, absent -> 0.42; legacy formula would rank clever (0.80) first
    plain = _fresh_mem("plain", _vec_for_base(0.70), decay_factor=0.6)
    assert _ranked_ids([clever, plain], cfg=cfg) == ["plain", "clever"]


# ---------------------------------------------------------------- DRM-9.6 format_recall badges


def _dream_mem(dream_id: str = "d92f104e-77b1-5e92-9f0c-12a4b88c0001") -> dict:
    return {
        "id": dream_id,
        "memory": "Synthesized fact about SQLite WAL.",
        "score": 0.9,
        "metadata": {
            "origin": "dream", "dream_kind": "synthesis",
            "source_memory_count": 3, "source_session_count": 3,
            "first_seen_at": "2026-10-14T16:10:00Z",
            "last_seen_at": "2026-12-17T18:22:00Z",
            "tags": [],
        },
    }


def test_drm_9_6_format_recall_dream_artifact_header(make_cfg):
    """DRM-9.6 (§6.6): Dream artifact header + bullet; never a session header or footer."""
    from mem0_adapter import recall

    cfg = make_cfg()
    dream = _dream_mem()
    out = recall.format_recall([dream], cfg)
    header = (f"[synthesized_knowledge{SEP}synthesis{SEP}3 memories / 3 sessions{SEP}"
              f"first 2026-10-14{SEP}last 2026-12-17{SEP}id={dream['id']}]")
    assert header in out
    assert out.startswith(recall.RECALL_HEADING)
    assert "Synthesized fact about SQLite WAL." in out
    assert "[session " not in out
    assert "Reopen a source chat" not in out
    assert "Open the archived source" not in out
    assert "cannot be reopened" not in out.lower()


def test_drm_9_6_dream_artifact_never_supplies_footer_and_atomic_still_does(make_cfg):
    """§6.6 rule 1: Dream artifacts never supply the footer's session id."""
    from mem0_adapter import recall

    cfg = make_cfg()
    dream = _dream_mem()
    atomic = _simple_mem(
        "m-atomic", "Atomic fact.", session_id="2ad09bbf-1234-5678-9abc-def012345678",
        reopenable=False, reopen_reason="no-archive")
    out = recall.format_recall([dream, atomic], cfg)
    assert f"id={dream['id']}" in out
    assert "[session 2ad09bbf…" in out
    # footer comes from the atomic memory (session 2ad09bbf…), not from the artifact
    assert "cannot be reopened" in out.lower()


def test_drm_9_6_format_recall_reinforced_header_suffix(make_cfg):
    """§6.6 rule 2: encounter_count >= 2 appends seen Nx · first · last to the session header."""
    from mem0_adapter import recall

    cfg = make_cfg()
    m = _simple_mem(
        "m-reinforced", "Reinforced fact.",
        session_id="2ad09bbf-0000-4000-8000-000000000001",
        encounter_count=3, first_seen_at="2026-10-14T16:10:00Z",
        last_seen_at="2026-12-17T09:42:11Z")
    out = recall.format_recall([m], cfg)
    assert f"{SEP}seen 3x{SEP}first 2026-10-14{SEP}last 2026-12-17]" in out
    assert out.count("[session ") == 1

    for count in (1, None):
        md = dict(m["metadata"])
        if count is None:
            md.pop("encounter_count", None)
        else:
            md["encounter_count"] = count
        out2 = recall.format_recall([{**m, "metadata": md}], cfg)
        assert "seen " not in out2
        assert "first 2026-10-14" not in out2


def test_drm_9_6_format_recall_scope_qualifier_prefix(make_cfg):
    """§6.6 rule 3: scope_qualifier prefixes the bullet with 'CONFLICT [<qualifier>]: '."""
    from mem0_adapter import recall

    cfg = make_cfg()
    m = _simple_mem("m-conflict", "Keep both memories active.",
                    scope_qualifier="Windows Server 2022 only")
    out = recall.format_recall([m], cfg)
    assert "• CONFLICT [Windows Server 2022 only]: Keep both memories active." in out
    # no qualifier -> no prefix; every legacy memory renders exactly as today
    plain = _simple_mem("m-plain", "Plain fact.")
    plain_out = recall.format_recall([plain], cfg)
    assert "• Plain fact." in plain_out
    assert "[session " in plain_out
    assert "CONFLICT" not in plain_out
    assert "seen " not in plain_out
    assert "synthesized_knowledge" not in plain_out


def test_drm_9_6_format_recall_budget_parameter(make_cfg):
    """§8.3: budget=None keeps max_context_chars; an explicit budget caps the block."""
    from mem0_adapter import recall

    cfg = make_cfg(config_json={"max_context_chars": 4000})
    long_text = "A" * 900
    mems = [_simple_mem(f"m{i}", f"fact {i} {long_text}", session_id=f"sess-{i:08d}")
            for i in range(4)]
    full = recall.format_recall(mems, cfg)
    capped = recall.format_recall(mems, cfg, budget=1500)
    assert len(full) <= 4000 and len(full) > 1500
    assert len(capped) <= 1500
    assert "fact 0" in capped


# ---------------------------------------------------------------- DRM-9.8 inheritance


def test_drm_9_8_dedupe_scan_inherits_archived_exclusion(make_cfg, monkeypatch):
    """DRM-9.8: dedupe.run_post_pass uses search_similar, which now excludes archived points."""
    from mem0_adapter import dedupe, provenance

    cfg = make_cfg(config_json={"dedupe": 50})
    reg = provenance.open_registry(cfg)
    try:
        seed_session_row(reg, cfg.machine_id, "s-old")
        reg.link_memory("survivor-active", cfg.machine_id, "s-old", event_range=[0, 1])
        backdate_memory_created(reg, "survivor-active", "2026-01-01T00:00:00Z")
        seed_session_row(reg, cfg.machine_id, "s-mid")
        reg.link_memory("new-mem", cfg.machine_id, "s-mid", event_range=[0, 1])

        fake = FakeQdrantRest()
        fake.add_point("new-mem", {"data": "new fact", "user_id": cfg.user_id,
                                   "project_id": "proj-alpha"})
        fake.add_point("survivor-active",
                       {"data": "same fact", "user_id": cfg.user_id,
                        "project_id": "proj-alpha", "archived": False})
        fake.add_point("old-archived",
                       {"data": "same fact archived", "user_id": cfg.user_id,
                        "project_id": "proj-alpha", "archived": True})
        # The archived point scores higher; without the exclusion it would win as survivor.
        s, bodies = _stub_real_searcher(monkeypatch, fake, scores={
            "survivor-active": 0.98, "old-archived": 0.99})

        class _Mem:
            def update(self, *a, **k):
                pass

            def delete(self, *a, **k):
                pass

        stats = dedupe.run_post_pass(
            cfg, reg, new_memories=[{"id": "new-mem", "text": "new fact"}],
            searcher=s, mem=_Mem(), user_id=cfg.user_id, project_id="proj-alpha")
        assert stats["marked"] + stats["merged"] == 1
        marked = list(reg.con.execute(
            "SELECT memory_id, dup_of FROM dup_marks"))
        assert [(r[0], r[1]) for r in marked] == [("new-mem", "survivor-active")]
        assert {"key": "archived", "match": {"value": True}} in bodies[0]["filter"]["must_not"]
    finally:
        reg.close()


def test_drm_9_8_eval_live_search_inherits_archived_exclusion(make_cfg, monkeypatch):
    """DRM-9.8: eval.live_search_fn uses Searcher.search and inherits archived exclusion."""
    from mem0_adapter import eval as eval_mod, local_swap

    cfg = make_cfg(config_json={"stack_topology": {"collection": "mem0-test"}})
    fake = FakeQdrantRest()
    fake.add_point("arch", {"data": "archived", "user_id": "scratch-user",
                            "archived": True})
    fake.add_point("active", {"data": "active", "user_id": "scratch-user",
                              "archived": False})
    s, _ = _stub_real_searcher(monkeypatch, fake, scores={"arch": 0.9, "active": 0.8})
    monkeypatch.setattr(local_swap, "searcher", lambda cfg=None: s)
    fn = eval_mod.live_search_fn(cfg, scope="scratch-user", top_k=5)
    out = fn("question", None)
    assert {m["id"] for m in out} == {"active"}
