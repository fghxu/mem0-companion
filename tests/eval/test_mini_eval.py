"""Mini-eval live (DESIGN §18, SPEC §7 stage 2). TC-EVL-03.

Builds a small scratch corpus (memories seeded with ``infer=False`` so the LLM endpoint is
not required), authors questions against it, and runs the eval harness end-to-end through
the real cold-path recall. Asserts a report is produced with Recall@5 recorded. The real
tuning signal (>=70% on the 33-session live corpus) is a step-14 activity that needs the
LLM up; here we prove the mechanism on a scratch corpus. Scratch scope only.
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
from mem0_adapter.config import load_config

ev = __import__("importlib").import_module("mem0_adapter.eval")


def _tcp(host, port, timeout=1.0):
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


QDRANT_UP = _tcp("127.0.0.1", 6333)
pytestmark = pytest.mark.skipif(not QDRANT_UP, reason="local Qdrant stack not reachable")


# (session_id, project, [memory texts])
_CORPUS = [
    ("sess-retry", "payments", [
        "The payments service retry policy uses exponential backoff capped at 5 seconds.",
        "We chose pnpm over npm for faster installs in the payments monorepo.",
    ]),
    ("sess-db", "payments", [
        "The payments database is PostgreSQL 16 behind PgBouncer.",
        "Migrations are managed with Alembic in the payments service.",
    ]),
    ("sess-auth", "identity", [
        "Authentication uses OAuth2 with short-lived JWT access tokens.",
        "The identity service stores refresh tokens encrypted at rest.",
    ]),
    ("sess-deploy", "infra", [
        "Deployment target is Kubernetes with a Helm chart per service.",
        "CI runs on GitHub Actions with a matrix of three operating systems.",
    ]),
]


@pytest.fixture
def scope():
    uid = f"smoke-eval-{uuid.uuid4().hex[:12]}"
    yield uid
    try:
        swp.memory().delete_all(user_id=uid)
    except Exception as exc:  # pragma: no cover
        print(f"[test] cleanup failed {uid}: {exc}", file=sys.stderr)


def _seed(uid):
    for sid, project, texts in _CORPUS:
        for t in texts:
            swp.memory().add([{"role": "user", "content": t}], user_id=uid, run_id=sid,
                              infer=False,
                              metadata={"project_id": project, "session_id": sid,
                                        "session_start": "2026-01-01T00:00:00Z"})


def test_evl_03_mini_eval_report_produced(tmp_path, scope):
    cfg = load_config(data_dir=tmp_path / "data", env={"MEM0_USER_ID": scope})
    _seed(scope)
    searcher = swp.searcher(cfg)
    searcher.warm()

    def search_fn(question, project):
        filters = {"user_id": scope}
        if project:
            filters["project_id"] = project
        return searcher.search(question, filters=filters, limit=5, threshold=0.1)

    questions = ev.load_questions(ROOT / "tests" / "eval" / "questions" / "mini.jsonl")
    report = ev.run_eval(questions, search_fn)
    agg = report["aggregate"]
    assert agg["n"] == len(questions)
    # report produced with Recall@5 recorded (tuning signal, not a hard gate here)
    assert 0.0 <= agg["recall@5"] <= 1.0
    assert agg["recall@5"] > 0.0, "expected some recall on a matching scratch corpus"
    print(f"[TC-EVL-03] mini-eval recall@1={agg['recall@1']} recall@5={agg['recall@5']} "
          f"sid_acc={agg['session_id_accuracy']} kw={agg['keyword_hit_rate']} "
          f"p95={agg['latency_p95_ms']}ms")
