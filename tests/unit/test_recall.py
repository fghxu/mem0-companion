"""Recall cold-path unit tests (DESIGN §12.1, §5.5, §6.2). TC-REC-02..06, 08..10, 12.

Pure logic (ranking, same-session dedup, budget, threshold gate, output contract) runs
offline. The mem0-free import audit (TC-REC-02) runs in a subprocess so other tests in
the suite that legitimately import mem0 don't pollute sys.modules.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
for p in (ROOT / "adapter", ROOT / "adapter" / "core"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from mem0_adapter import recall
from mem0_adapter.config import load_config


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    monkeypatch.setenv("MEM0_CODE_DATA_DIR", str(tmp_path / "data"))
    return load_config(data_dir=tmp_path / "data", env={"MEM0_USER_ID": "smoke-test"})


def _mem(mid, *, score=0.5, session_id="sess-aaaa1111", project="projX",
         session_start="2026-12-03T00:00:00Z", created_at="2026-12-03T00:00:00Z",
         memory="some fact text"):
    return {
        "id": mid, "memory": memory, "score": score, "created_at": created_at,
        "metadata": {"session_id": session_id, "project_id": project,
                     "session_start": session_start, "host": "vscode"},
    }


# ---------------------------------------------------------------- TC-REC-02


def test_rec_02_cold_path_never_imports_mem0():
    """Importing recall + constructing a Searcher must not pull mem0 (only fastembed/urllib)."""
    script = (
        "import sys;"
        f"sys.path.insert(0, {str(ROOT / 'adapter')!r});"
        f"sys.path.insert(0, {str(ROOT / 'adapter' / 'core')!r});"
        "from mem0_adapter import recall;"
        "s = recall.Searcher(topology={'host':'127.0.0.1','port':1,'collection':'mem0',"
        "                     'embed_model':'BAAI/bge-small-en-v1.5','dims':384});"
        "heavy = sorted(m for m in sys.modules if m == 'mem0' or m.startswith('mem0.'));"
        "print('MEM0:' + ','.join(heavy) if heavy else 'NOMEM0')"
    )
    res = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=60)
    assert "NOMEM0" in res.stdout, f"recall pulled mem0: {res.stdout}{res.stderr}"


# ---------------------------------------------------------------- TC-REC-03


def test_rec_03_project_boost_ranking(cfg):
    a = _mem("a", score=0.80, project="other", session_start="2026-12-03T00:00:00Z")
    b = _mem("b", score=0.80, project="projX", session_start="2026-12-03T00:00:00Z")
    ranked = recall.rank([a, b], current_project="projX", cfg=cfg)
    assert [m["id"] for m in ranked] == ["b", "a"]  # project match wins at equal score


# ---------------------------------------------------------------- TC-REC-04


def test_rec_04_recency_on_session_start(cfg):
    old = _mem("old", score=0.80, session_start="2024-01-01T00:00:00Z")   # backfilled 2024
    recent = _mem("recent", score=0.80, session_start="2026-12-07T00:00:00Z")
    ranked = recall.rank([old, recent], current_project="projX", cfg=cfg)
    assert [m["id"] for m in ranked] == ["recent", "old"]  # ADR-011: recent wins


# ---------------------------------------------------------------- TC-REC-05


def test_rec_05_created_at_not_used(cfg):
    # old created_at but recent session_start -> still ranks recent
    recent_start = _mem("recent_start", score=0.80, created_at="2020-01-01T00:00:00Z",
                        session_start="2026-12-07T00:00:00Z")
    old_start = _mem("old_start", score=0.80, created_at="2026-12-07T00:00:00Z",
                     session_start="2024-01-01T00:00:00Z")
    ranked = recall.rank([old_start, recent_start], current_project="projX", cfg=cfg)
    assert [m["id"] for m in ranked] == ["recent_start", "old_start"]


# ---------------------------------------------------------------- TC-REC-06


def test_rec_06_same_session_dedup_keeps_best():
    hits = [
        _mem("s1-a", score=0.90, session_id="sess-1"),
        _mem("s1-b", score=0.70, session_id="sess-1"),
        _mem("s1-c", score=0.80, session_id="sess-1"),
        _mem("s2-a", score=0.60, session_id="sess-2"),
        _mem("s3-a", score=0.50, session_id="sess-3"),
    ]
    out = recall.dedupe_same_session(hits)
    ids = [m["id"] for m in out]
    assert "s1-a" in ids and "s1-b" not in ids and "s1-c" not in ids  # best per session
    assert "s2-a" in ids and "s3-a" in ids                            # fill from next sessions
    assert len(out) == 3


# ---------------------------------------------------------------- TC-REC-08


def test_rec_08_output_contract(cfg):
    sid = "2ad09bbf-1234-5678-9abc-def012345678"
    memories = [_mem("m1", session_id=sid, project="pretoolhook",
                     session_start="2026-12-03T10:00:00Z", memory="Use pnpm workspaces.")]
    memories[0]["reopenable"] = True
    memories[0]["reopen_kind"] = "archive"
    memories[0]["archive_path"] = "C:/archive/sess-recall"
    # A legacy producer field must not leak for a VS Code host.
    memories[0]["reopen_command"] = f"copilot --resume {sid}"
    ctx = recall.format_recall(memories, cfg)
    assert "[session 2ad09bbf" in ctx            # short 8-hex session id
    assert "· 2026-12-03 ·" in ctx               # date
    assert "project pretoolhook]" in ctx         # project id
    assert "C:/archive/sess-recall" in ctx       # honest reopen path
    assert "copilot --resume" not in ctx         # never an IDE reopen claim


# ---------------------------------------------------------------- TC-REC-09


def test_rec_09_budget_enforcement(cfg, monkeypatch):
    monkeypatch.setattr(cfg, "max_context_chars", 4000, raising=False)
    memories = [
        _mem(f"m{i}", score=1.0 - i * 0.01, session_id=f"sess-{i:08d}",
             memory=("A fairly long memory sentence number " + str(i)) * 6)
        for i in range(20)
    ]
    ctx = recall.format_recall(memories, cfg)
    assert len(ctx) <= 4000
    assert "number 0" in ctx  # highest-ranked memory retained
    assert "number 19" not in ctx  # lowest-ranked dropped by the budget


# ---------------------------------------------------------------- TC-REC-10


def test_rec_10_threshold_floor():
    semantic = [
        {"id": "hi", "score": 0.30, "payload": {"data": "x"}},
        {"id": "lo", "score": 0.05, "payload": {"data": "y"}},
        {"id": "mid", "score": 0.12, "payload": {"data": "z"}},
    ]
    scored = recall.score_and_rank(semantic, bm25_scores={}, threshold=0.1, top_k=10)
    ids = {s["id"] for s in scored}
    assert "lo" not in ids          # < 0.1 dropped
    assert ids == {"hi", "mid"}


# ---------------------------------------------------------------- TC-REC-12


def test_rec_12_local_dialect_output_form(cfg):
    sid = "2ad09bbf-1234-5678-9abc-def012345678"
    memories = [_mem("m1", session_id=sid, project="p", memory="fact")]
    from mem0_adapter import dispatcher

    copilot = dispatcher.recall_output(memories, cfg, dialect="copilot")
    assert "additionalContext" in copilot
    assert "hookSpecificOutput" not in copilot

    local = dispatcher.recall_output(memories, cfg, dialect="local")
    assert local["hookSpecificOutput"]["hookEventName"] == "UserPromptSubmit"
    assert "additionalContext" in local["hookSpecificOutput"]
    assert local["hookSpecificOutput"]["additionalContext"] == copilot["additionalContext"]


def test_rec_13_recorded_host_does_not_fabricate_a_reopen_command(cfg):
    sid = "2ad09bbf-1234-5678-9abc-def012345678"
    memories = [_mem("m1", session_id=sid, project="p", memory="fact")]
    memories[0]["metadata"]["host"] = "claude-code"
    memories[0]["reopenable"] = False
    memories[0]["reopen_reason"] = "unverified-command"

    ctx = recall.format_recall(memories, cfg)
    assert "copilot --resume" not in ctx
    assert "cannot be reopened" in ctx.lower()


# ---------------------------------------------------------------- RF-11 tag boost (T-REC-TAG-01..03)


def _tagged(mid, tags, **kw):
    m = _mem(mid, **kw)
    m["metadata"]["tags"] = tags
    return m


def test_rank_boosts_memories_with_matching_explicit_hashtags(cfg):
    a = _tagged("a", ["splunk", "upgrade"], score=0.80, session_id="sess-a")
    b = _mem("b", score=0.80, session_id="sess-b")
    ranked = recall.rank([a, b], current_project="projX", cfg=cfg,
                         query="how to upgrade splunk #splunk #upgrade")
    assert [m["id"] for m in ranked] == ["a", "b"]
    # Empty query/tags: base formula order preserved (b was listed second but ties).
    ranked_base = recall.rank([b, a], current_project="projX", cfg=cfg)
    assert [m["id"] for m in ranked_base] == ["b", "a"]  # stable sort keeps input order


def test_rank_boosts_matching_query_words_against_tags(cfg):
    a = _tagged("a", ["upgrade", "splunk"], score=0.80, session_id="sess-a")
    b = _mem("b", score=0.80, session_id="sess-b")
    ranked = recall.rank([b, a], current_project="projX", cfg=cfg,
                         query="upgrade splunk forwarder")
    assert [m["id"] for m in ranked] == ["a", "b"]
    # Capped: a huge score cannot exceed 1.0 after bonuses.
    hot = _tagged("hot", ["upgrade", "splunk", "forwarder", "deploy", "retry"],
                  score=1.0, session_id="sess-hot", project="projX",
                  session_start="2026-12-07T00:00:00Z")
    ranked = recall.rank([hot], current_project="projX", cfg=cfg,
                         query="upgrade splunk forwarder deploy retry #upgrade #splunk")
    assert len(ranked) == 1  # no crash; final score is clamped to <= 1.0


def test_rank_without_tags_matches_existing_formula(cfg):
    a = _mem("a", score=0.80, project="other", session_start="2026-12-03T00:00:00Z")
    b = _mem("b", score=0.80, project="projX", session_start="2026-12-03T00:00:00Z")
    # Same query as the boosted test, but neither memory has tags -> base order.
    ranked = recall.rank([a, b], current_project="projX", cfg=cfg,
                         query="how to upgrade splunk #splunk #upgrade")
    assert [m["id"] for m in ranked] == ["b", "a"]


# ---------------------------------------------------------------- RF-15 dedupe (T-REC-DED-01..04)


def test_dedupe_same_session_default_still_one_per_session():
    hits = [
        _mem("s1-a", score=0.90, session_id="sess-1"),
        _mem("s1-b", score=0.70, session_id="sess-1"),
        _mem("s1-c", score=0.80, session_id="sess-1"),
        _mem("s2-a", score=0.60, session_id="sess-2"),
        _mem("s3-a", score=0.50, session_id="sess-3"),
    ]
    out = recall.dedupe_same_session(hits)
    assert [m["id"] for m in out] == ["s1-a", "s2-a", "s3-a"]


def test_dedupe_same_session_keeps_all_manual_and_memory_add_items():
    hits = [
        _mem("man-1", score=0.90, session_id="manual-20261216"),
        _mem("man-2", score=0.30, session_id="manual-20261216"),
        _mem("man-3", score=0.10, session_id="manual-20261216"),
        _mem("add-1", score=0.80, session_id="sess-explicit"),
        _mem("add-2", score=0.20, session_id="sess-explicit"),
    ]
    hits[3]["metadata"]["memory_source"] = "memory_add"
    hits[4]["metadata"]["memory_source"] = "memory_add"
    out = recall.dedupe_same_session(hits)
    assert [m["id"] for m in out] == ["man-1", "man-2", "man-3", "add-1", "add-2"]


def test_dedupe_same_session_allows_two_high_score_siblings():
    hits = [
        _mem("keep-95", score=0.95, session_id="sess-1"),
        _mem("keep-80", score=0.80, session_id="sess-1"),
        _mem("drop-70", score=0.70, session_id="sess-1"),
        _mem("drop-90", score=0.90, session_id="sess-1"),
    ]
    out = recall.dedupe_same_session(hits, max_per_session=2, sibling_min_score=0.72)
    assert [m["id"] for m in out] == ["keep-95", "keep-80"]


def test_dedupe_same_session_first_item_kept_even_below_sibling_min_score():
    hits = [_mem("only", score=0.50, session_id="sess-1")]
    out = recall.dedupe_same_session(hits, max_per_session=2, sibling_min_score=0.72)
    assert [m["id"] for m in out] == ["only"]


# ---------------------------------------------------------------- RF-12 format (T-REC-FMT-01..02)


def test_format_recall_renders_tags_and_groups_consecutive_session_headers(cfg):
    m1 = _tagged("m1", ["splunk", "upgrade"], session_id="sess-1", memory="First fact.")
    m2 = _mem("m2", session_id="sess-1", memory="Second fact.")
    m3 = _mem("m3", session_id="sess-2", memory="Third fact.")
    ctx = recall.format_recall([m1, m2, m3], cfg)
    assert "[tags: #splunk #upgrade]" in ctx
    assert ctx.count("[session ") == 2          # once per distinct consecutive session
    assert "First fact." in ctx and "Second fact." in ctx and "Third fact." in ctx
    assert len(ctx) <= cfg.max_context_chars


def test_format_recall_budget_still_enforced_with_tags(cfg, monkeypatch):
    monkeypatch.setattr(cfg, "max_context_chars", 4000, raising=False)
    memories = [
        _tagged(f"m{i}", ["splunk", "upgrade", f"tag{i}"],
                score=1.0 - i * 0.01, session_id=f"sess-{i:08d}",
                memory=("A fairly long memory sentence number " + str(i)) * 6)
        for i in range(20)
    ]
    ctx = recall.format_recall(memories, cfg)
    assert len(ctx) <= 4000
    assert "number 0" in ctx
