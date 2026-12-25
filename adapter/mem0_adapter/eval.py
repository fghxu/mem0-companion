"""Eval harness (DESIGN §18, SPEC §7 stages 2-3).

Runs a question set against the recall path and reports Recall@1/@5, session-ID accuracy,
keyword hit-rate, and latency. Question files are JSONL rows:

  {"id","question","expected_keywords":[..],"expected_session_id","project","scenario"}

The harness is corpus-agnostic: it takes a ``search_fn(question, project) -> list[memory]``
so it can run against the live cold path, the bridge, or a fake in tests. Model comparison
(``--model``) writes a temp ``.env`` override and re-runs, then the reports are compared
side by side.

This module never touches the real ``frank`` scope: callers pass a scratch search_fn.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable

from mem0_adapter import platforms

REQUIRED_FIELDS = ("id", "question", "expected_keywords", "expected_session_id",
                   "project", "scenario")


def _log(msg: str) -> None:
    platforms.log_stderr(f"[mem0-adapter] eval: {msg}")


# ----------------------------------------------------------------- question schema


def load_questions(path: Path) -> list[dict]:
    """Load + validate a JSONL question file (TC-EVL-01). Raises on a bad row."""
    rows: list[dict] = []
    seen_ids: set[str] = set()
    for lineno, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        try:
            obj = json.loads(line)
        except ValueError as exc:
            raise ValueError(f"{path}:{lineno}: invalid JSON: {exc}") from exc
        _validate_question(obj, path, lineno)
        if obj["id"] in seen_ids:
            raise ValueError(f"{path}:{lineno}: duplicate question id {obj['id']!r}")
        seen_ids.add(obj["id"])
        rows.append(obj)
    return rows


def _validate_question(obj: Any, path: Path, lineno: int) -> None:
    if not isinstance(obj, dict):
        raise ValueError(f"{path}:{lineno}: row is not an object")
    missing = [f for f in REQUIRED_FIELDS if f not in obj]
    if missing:
        raise ValueError(f"{path}:{lineno}: missing field(s): {missing}")
    if not isinstance(obj["expected_keywords"], list) or not all(
            isinstance(k, str) for k in obj["expected_keywords"]):
        raise ValueError(f"{path}:{lineno}: expected_keywords must be a list of strings")
    for f in ("id", "question", "expected_session_id", "project", "scenario"):
        if not isinstance(obj[f], str) or not obj[f].strip():
            raise ValueError(f"{path}:{lineno}: {f} must be a non-empty string")


# ----------------------------------------------------------------- metrics (pure)


def recall_at_k(retrieved_session_ids: list[str], expected_session_id: str, k: int) -> float:
    """1.0 if the expected session appears in the top-k retrieved, else 0.0."""
    return 1.0 if expected_session_id in retrieved_session_ids[:k] else 0.0


def keyword_hit_rate(retrieved_texts: list[str], expected_keywords: list[str]) -> float:
    """Fraction of expected keywords present in the concatenated retrieved text."""
    if not expected_keywords:
        return 1.0
    blob = " ".join(retrieved_texts).lower()
    hits = sum(1 for kw in expected_keywords if kw.lower() in blob)
    return hits / len(expected_keywords)


def score_answer(question: dict, retrieved: list[dict], *, lineage_resolver=None) -> dict:
    """Score one answer, optionally crediting a Dream artifact's parent sessions."""
    sids = [m.get("session_id") or (m.get("metadata") or {}).get("session_id")
            for m in retrieved]
    if lineage_resolver is not None:
        lineage_sids = []
        for memory in retrieved:
            memory_id = str(memory.get("id") or "")
            for parent in lineage_resolver(memory_id) or []:
                session_id = parent.get("parent_session_id") or parent.get("session_id")
                if session_id:
                    lineage_sids.append(session_id)
        sids = lineage_sids or sids
    texts = [m.get("memory") or m.get("text") or "" for m in retrieved]
    return {
        "id": question["id"],
        "recall@1": recall_at_k(sids, question["expected_session_id"], 1),
        "recall@5": recall_at_k(sids, question["expected_session_id"], 5),
        "session_id_hit": 1.0 if question["expected_session_id"] in sids else 0.0,
        "keyword_hit_rate": keyword_hit_rate(texts, question["expected_keywords"]),
    }


def aggregate(scores: list[dict], latencies_ms: list[float]) -> dict:
    n = len(scores) or 1
    return {
        "n": len(scores),
        "recall@1": round(sum(s["recall@1"] for s in scores) / n, 4),
        "recall@5": round(sum(s["recall@5"] for s in scores) / n, 4),
        "session_id_accuracy": round(sum(s["session_id_hit"] for s in scores) / n, 4),
        "keyword_hit_rate": round(sum(s["keyword_hit_rate"] for s in scores) / n, 4),
        "latency_p95_ms": _p95(latencies_ms),
    }


def _p95(xs: list[float]) -> float:
    if not xs:
        return 0.0
    s = sorted(xs)
    return round(s[max(0, int(len(s) * 0.95) - 1)], 1)


# ----------------------------------------------------------------- runner


def run_eval(questions: list[dict], search_fn: Callable[[str, str | None], list[dict]],
             *, top_k: int = 5) -> dict:
    """Run the question set. ``search_fn(question, project) -> list[memory dicts]``.

    Returns ``{aggregate, per_question}``.
    """
    import time

    scores: list[dict] = []
    latencies: list[float] = []
    for q in questions:
        t0 = time.perf_counter()
        retrieved = search_fn(q["question"], q.get("project"))[:top_k]
        latencies.append((time.perf_counter() - t0) * 1000)
        scores.append(score_answer(q, retrieved))
    return {"aggregate": aggregate(scores, latencies), "per_question": scores}


# ----------------------------------------------------------------- model comparison


def compare_reports(reports: dict[str, dict]) -> dict:
    """Side-by-side aggregate comparison (TC-EVL-05)."""
    return {name: rep["aggregate"] for name, rep in reports.items()}


# ----------------------------------------------------------------- stage-3 gate CLI


def live_search_fn(cfg, *, scope: str, top_k: int = 5):
    """A search_fn over the live cold path, scoped to ``scope`` (a scratch user_id)."""
    from mem0_adapter import local_swap as swp

    swp._inject_stack_path(cfg)  # fastembed lives in the stack venv
    searcher = swp.searcher(cfg)
    searcher.warm()

    def fn(question: str, project: str | None) -> list[dict]:
        filters: dict[str, Any] = {"user_id": scope}
        if project:
            filters["project_id"] = project
        return searcher.search(question, filters=filters, limit=top_k, threshold=0.1)

    return fn


def main(argv: list[str] | None = None) -> int:
    import argparse

    from mem0_adapter.config import load_config

    ap = argparse.ArgumentParser(prog="mem0_adapter eval")
    ap.add_argument("--questions", required=True, help="JSONL question file")
    ap.add_argument("--scope", required=True, help="user_id to search (scratch scope)")
    ap.add_argument("--top-k", type=int, default=5)
    ap.add_argument("--min-recall5", type=float, default=0.85, help="stage-3 gate")
    ap.add_argument("--min-sid-acc", type=float, default=0.95, help="stage-3 gate")
    ap.add_argument("--model", help="optional model override written to a temp .env")
    args = ap.parse_args(argv)

    cfg = load_config()
    if args.model:
        _apply_model_override(cfg, args.model)

    questions = load_questions(Path(args.questions))
    report = run_eval(questions, live_search_fn(cfg, scope=args.scope, top_k=args.top_k),
                      top_k=args.top_k)
    agg = report["aggregate"]
    print(json.dumps({"aggregate": agg, "gate": {
        "min_recall5": args.min_recall5, "min_sid_acc": args.min_sid_acc,
        "recall5_pass": agg["recall@5"] >= args.min_recall5,
        "sid_acc_pass": agg["session_id_accuracy"] >= args.min_sid_acc}},
        indent=2, sort_keys=True))
    passed = agg["recall@5"] >= args.min_recall5 and agg["session_id_accuracy"] >= args.min_sid_acc
    return 0 if passed else 1


def _apply_model_override(cfg, model: str) -> None:
    """Point the stack's embedder/LLM at ``model`` via a temp env (TC-EVL-05)."""
    import os

    os.environ["MEM0_EVAL_MODEL"] = model
    _log(f"model override: {model}")


if __name__ == "__main__":
    raise SystemExit(main())
