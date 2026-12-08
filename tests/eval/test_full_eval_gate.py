"""Stage-3 full-eval gate (DESIGN §18, SPEC §7 stage 3). TC-EVL-04.

The production gate: backfill the real corpus (33 Copilot + 144 Local sessions) into a
SCRATCH scope with real LLM extraction, then run 50 questions and assert Recall@5 >= 85%
and session-ID accuracy >= 95%.

This is a *user-driven production run*: it needs the LLM (:3030) up and the 50-question
set authored. It is gated OFF otherwise (skips loudly). It uses an isolated data dir + a
scratch user_id, so it never touches the real ``frank`` scope or the real archive. The
gate mechanism itself is proven by test_evl_03 (mini-eval) and the eval CLI.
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
from mem0_adapter import backfill
from mem0_adapter.config import load_config
from mem0_adapter.provenance import open_registry

ev = __import__("importlib").import_module("mem0_adapter.eval")


def _tcp(host, port, timeout=1.0):
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


LLM_UP = _tcp("127.0.0.1", 3030)
QDRANT_UP = _tcp("127.0.0.1", 6333)
FULL_SET = ROOT / "tests" / "eval" / "questions" / "full50.jsonl"

pytestmark = pytest.mark.skipif(
    not (LLM_UP and QDRANT_UP and FULL_SET.is_file()),
    reason="stage-3 gate needs LLM up + Qdrant + the authored 50-question set")


def test_evl_04_full_gate(tmp_path):  # pragma: no cover - gated on LLM + corpus
    uid = f"smoke-full-{uuid.uuid4().hex[:12]}"
    cfg = load_config(data_dir=tmp_path / "eval-data", env={"MEM0_USER_ID": uid})
    reg = open_registry(cfg)
    try:
        for source in ("sessions", "chatsessions"):
            backfill.run_backfill(cfg, source=source, mem=swp.memory(),
                                  searcher=swp.searcher(cfg), registry=reg,
                                  machine=cfg.machine_id)
        questions = ev.load_questions(FULL_SET)
        report = ev.run_eval(questions, ev.live_search_fn(cfg, scope=uid, top_k=5))
        agg = report["aggregate"]
        print(f"[TC-EVL-04] recall@5={agg['recall@5']} sid_acc={agg['session_id_accuracy']}")
        assert agg["recall@5"] >= 0.85, f"Recall@5 {agg['recall@5']} < 0.85"
        assert agg["session_id_accuracy"] >= 0.95, f"sid-acc {agg['session_id_accuracy']} < 0.95"
    finally:
        reg.close()
        try:
            swp.memory().delete_all(user_id=uid)
        except Exception:  # pragma: no cover
            pass
