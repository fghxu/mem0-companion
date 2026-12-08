"""Eval harness unit tests (DESIGN §18). TC-EVL-01, 02, 05.

Schema validation and metric math are pure (no Qdrant/LLM): a fake search_fn drives the
runner, so Recall@k, session-ID accuracy, keyword hit-rate, and the comparison matrix are
checked against hand-computed expectations.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
for p in (ROOT / "adapter", ROOT / "adapter" / "core"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from mem0_adapter import eval as ev


# ---------------------------------------------------------------- TC-EVL-01 schema


def test_evl_01_shipped_questions_valid():
    """The shipped mini question set parses + validates (data-driven gate for step 14)."""
    rows = ev.load_questions(ROOT / "tests" / "eval" / "questions" / "mini.jsonl")
    assert len(rows) >= 10
    assert all(r["expected_session_id"] for r in rows)


def test_evl_01_valid_rows_load(tmp_path):
    f = tmp_path / "q.jsonl"
    f.write_text(
        '{"id":"q1","question":"why pnpm?","expected_keywords":["pnpm"],"expected_session_id":"s1","project":"p","scenario":"decision"}\n'
        '{"id":"q2","question":"what db?","expected_keywords":["postgres"],"expected_session_id":"s2","project":"p","scenario":"fact"}\n',
        encoding="utf-8")
    rows = ev.load_questions(f)
    assert len(rows) == 2 and rows[0]["id"] == "q1"


def test_evl_01_missing_field_rejected(tmp_path):
    f = tmp_path / "q.jsonl"
    f.write_text('{"id":"q1","question":"x"}\n', encoding="utf-8")
    with pytest.raises(ValueError, match="missing field"):
        ev.load_questions(f)


def test_evl_01_bad_keywords_rejected(tmp_path):
    f = tmp_path / "q.jsonl"
    f.write_text('{"id":"q1","question":"x","expected_keywords":"pnpm",'
                 '"expected_session_id":"s1","project":"p","scenario":"d"}\n', encoding="utf-8")
    with pytest.raises(ValueError, match="expected_keywords"):
        ev.load_questions(f)


def test_evl_01_duplicate_id_rejected(tmp_path):
    f = tmp_path / "q.jsonl"
    row = ('{"id":"q1","question":"x","expected_keywords":["a"],'
           '"expected_session_id":"s1","project":"p","scenario":"d"}')
    f.write_text(row + "\n" + row + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate"):
        ev.load_questions(f)


# ---------------------------------------------------------------- TC-EVL-02 metrics math


def test_recall_at_k():
    sids = ["a", "b", "c", "d", "e"]
    assert ev.recall_at_k(sids, "a", 1) == 1.0
    assert ev.recall_at_k(sids, "b", 1) == 0.0
    assert ev.recall_at_k(sids, "e", 5) == 1.0
    assert ev.recall_at_k(sids, "f", 5) == 0.0


def test_keyword_hit_rate():
    assert ev.keyword_hit_rate(["we use Postgres and pnpm"], ["postgres", "pnpm"]) == 1.0
    assert ev.keyword_hit_rate(["we use Postgres"], ["postgres", "pnpm"]) == 0.5
    assert ev.keyword_hit_rate(["x"], []) == 1.0


def test_score_answer_synthetic():
    q = {"id": "q1", "question": "why?", "expected_keywords": ["pnpm", "speed"],
         "expected_session_id": "s1", "project": "p", "scenario": "d"}
    retrieved = [
        {"session_id": "sX", "memory": "unrelated"},
        {"session_id": "s1", "memory": "chose pnpm for install speed"},
    ]
    sc = ev.score_answer(q, retrieved)
    assert sc["recall@1"] == 0.0
    assert sc["recall@5"] == 1.0
    assert sc["session_id_hit"] == 1.0
    assert sc["keyword_hit_rate"] == 1.0


def test_aggregate_math():
    scores = [
        {"recall@1": 1.0, "recall@5": 1.0, "session_id_hit": 1.0, "keyword_hit_rate": 1.0},
        {"recall@1": 0.0, "recall@5": 1.0, "session_id_hit": 0.0, "keyword_hit_rate": 0.5},
    ]
    agg = ev.aggregate(scores, [100.0, 200.0])
    assert agg["n"] == 2
    assert agg["recall@1"] == 0.5
    assert agg["recall@5"] == 1.0
    assert agg["session_id_accuracy"] == 0.5
    assert agg["keyword_hit_rate"] == 0.75


def test_run_eval_with_fake_search_fn():
    questions = [
        {"id": "q1", "question": "why pnpm?", "expected_keywords": ["pnpm"],
         "expected_session_id": "s1", "project": "p", "scenario": "d"},
        {"id": "q2", "question": "what db?", "expected_keywords": ["postgres"],
         "expected_session_id": "s2", "project": "p", "scenario": "d"},
    ]

    def search_fn(question, project):
        if "pnpm" in question:
            return [{"session_id": "s1", "memory": "we use pnpm"}]
        return [{"session_id": "s2", "memory": "we use postgres"}]

    res = ev.run_eval(questions, search_fn)
    assert res["aggregate"]["recall@1"] == 1.0
    assert res["aggregate"]["session_id_accuracy"] == 1.0
    assert res["aggregate"]["keyword_hit_rate"] == 1.0


# ---------------------------------------------------------------- TC-EVL-05 comparison


def test_compare_reports_side_by_side():
    reports = {
        "modelA": {"aggregate": {"recall@5": 0.8, "n": 10}},
        "modelB": {"aggregate": {"recall@5": 0.9, "n": 10}},
    }
    cmp = ev.compare_reports(reports)
    assert cmp["modelA"]["recall@5"] == 0.8 and cmp["modelB"]["recall@5"] == 0.9
