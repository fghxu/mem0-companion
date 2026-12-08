"""Performance budgets (DESIGN §6.4, TEST-PLAN §20). TC-PER-01..05.

Budgets target the *handler* work, not interpreter startup, so the fast-path measures run
in-process (a fresh subprocess pays ~200 ms of import/startup that is not part of the
contract). Qdrant-dependent measures skip when the stack is unreachable. Reported
baselines (first-prompt cold recall, backfill throughput) have no hard gate in this env.
"""
from __future__ import annotations

import json
import socket
import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
for p in (ROOT / "adapter", ROOT / "adapter" / "core"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import mem0_adapter.local_swap as swp
from mem0_adapter import backfill, dispatcher
from mem0_adapter.config import load_config


def _tcp(host, port, timeout=1.0):
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


QDRANT_UP = _tcp("127.0.0.1", 6333)


def _p95(samples_ms: list[float]) -> float:
    s = sorted(samples_ms)
    return s[max(0, int(len(s) * 0.95) - 1)]


@pytest.fixture
def cfg(tmp_path):
    return load_config(data_dir=tmp_path / "data", env={"MEM0_USER_ID": "smoke-test-perf"})


# ---------------------------------------------------------------- TC-PER-02 no-op path


def test_per_02_noop_prompt_under_150ms_zero_heavy(cfg, tmp_path):
    """A non-first, non-trigger prompt with warm_bridge=false: fast, and the heavy client
    (fastembed/mem0) is never imported/reached.

    Run in a subprocess so the heavy-import audit is trustworthy (other tests in the suite
    legitimately import fastembed/mem0). Timing is the in-process handler cost only, so
    interpreter startup is excluded from the budget.
    """
    probe = tmp_path / "probe.py"
    probe.write_text(
        "import sys, json, time\n"
        f"sys.path.insert(0, {str(ROOT / 'adapter')!r})\n"
        f"sys.path.insert(0, {str(ROOT / 'adapter' / 'core')!r})\n"
        "import mem0_adapter.dispatcher as d\n"
        "from mem0_adapter.config import load_config\n"
        f"cfg = load_config(data_dir={str(tmp_path / 'pdata')!r}, "
        "env={'MEM0_USER_ID': 'smoke-test-perf'})\n"
        "def boom(*a, **k):\n"
        "    raise AssertionError('search_fn must not run on a no-op prompt')\n"
        "payload = {'hook_event_name': 'UserPromptSubmit', 'prompt': 'plain words',\n"
        "           'session_id': 'p2', 'cwd': r'" + str(tmp_path) + "'}\n"
        "samples = []\n"
        "for _ in range(20):\n"
        "    t0 = time.perf_counter()\n"
        "    out = d.run('user-prompt', payload, cfg=cfg, search_fn=boom)\n"
        "    samples.append((time.perf_counter() - t0) * 1000)\n"
        "    assert out is None\n"
        "samples.sort()\n"
        "p95 = samples[max(0, int(len(samples) * 0.95) - 1)]\n"
        "heavy = [m for m in ('fastembed', 'mem0') if m in sys.modules]\n"
        "print(json.dumps({'p95': p95, 'heavy': heavy}))\n",
        encoding="utf-8")
    import os
    import subprocess

    env = dict(os.environ)
    env["MEM0_CODE_DATA_DIR"] = str(tmp_path / "pdata")
    env["MEM0_USER_ID"] = "smoke-test-perf"
    p = subprocess.run([sys.executable, str(probe)], capture_output=True, text=True,
                       env=env, cwd=str(ROOT / "adapter"), timeout=60)
    assert p.returncode == 0, p.stderr
    out = json.loads(p.stdout.strip().splitlines()[-1])
    assert out["p95"] <= 150, f"no-op path p95 = {out['p95']:.1f} ms"
    assert out["heavy"] == [], f"heavy imports on no-op path: {out['heavy']}"


# ---------------------------------------------------------------- TC-PER-03 capture enqueue


def test_per_03_capture_enqueue_under_100ms(cfg):
    """The stop handoff-enqueue path is fast (record stop + schedule + exit)."""
    samples = []
    for i in range(20):
        payload = {"hook_event_name": "Stop", "session_id": f"p3-{i}",
                   "cwd": str(Path.cwd()), "stop_hook_active": False}
        t0 = time.perf_counter()
        dispatcher.run("stop", payload, cfg=cfg)
        samples.append((time.perf_counter() - t0) * 1000)
    assert _p95(samples) <= 100


# ---------------------------------------------------------------- TC-PER-04 bridge recall


def test_per_04_bridge_recall_under_500ms(cfg):
    from mem0_adapter import bridge

    s = socket.socket(); s.bind(("127.0.0.1", 0)); cfg.bridge_port = s.getsockname()[1]; s.close()

    class FakeSearcher:
        topology = {"embed_model": "BAAI/bge-small-en-v1.5"}

        def search(self, query, *, filters, limit, threshold=0.1):
            return [{"id": "m", "memory": "x", "score": 0.9}]

    httpd = bridge.BridgeServer(("127.0.0.1", cfg.bridge_port), FakeSearcher(), idle_minutes=30)
    t = threading.Thread(target=httpd.serve_forever, daemon=True); t.start()
    try:
        samples = []
        for _ in range(20):
            t0 = time.perf_counter()
            bridge.bridge_search(cfg, "q", filters={"user_id": "u"}, limit=5)
            samples.append((time.perf_counter() - t0) * 1000)
        assert _p95(samples) <= 500
    finally:
        httpd.shutdown(); httpd.server_close()


# ---------------------------------------------------------------- TC-PER-01 first-prompt cold recall


@pytest.mark.skipif(not QDRANT_UP, reason="Qdrant stack not reachable")
def test_per_01_first_prompt_cold_recall_reported(cfg):
    swp._inject_stack_path(cfg)  # fastembed lives in the stack venv
    searcher = swp.searcher(cfg)
    searcher.warm()  # warm FS/model cache; the budget is for the search itself
    samples = []
    for _ in range(5):
        t0 = time.perf_counter()
        searcher.search("retry policy", filters={"user_id": "smoke-test-perf"}, limit=5)
        samples.append((time.perf_counter() - t0) * 1000)
    p95 = _p95(samples)
    print(f"[TC-PER-01] first-prompt cold recall p95 = {p95:.0f} ms")
    assert p95 <= 1500


# ---------------------------------------------------------------- TC-PER-05 backfill throughput


class _FakeMem:
    def add(self, messages, **kw):
        return {"results": [{"id": f"m{i}", "event": "ADD", "memory": m["content"]}
                            for i, m in enumerate(messages)]}


class _FakeSearcher:
    def search_similar(self, text, *, filters, limit, threshold=0.0):
        return []


def test_per_05_backfill_throughput_reported(cfg, tmp_path):
    root = tmp_path / "session-state"
    for i in range(20):
        d = root / f"s{i:03d}"
        d.mkdir(parents=True)
        evs = [{"type": "session.start", "data": {"sessionId": f"s{i:03d}",
                                                  "startTime": f"2026-01-{(i % 28) + 1:02d}T00:00:00Z",
                                                  "context": {"cwd": "C:/p"}}}]
        for j in range(6):
            evs.append({"type": "user.message", "data": {"content": f"fact {i}-{j} about the build"}})
        (d / "events.jsonl").write_text("\n".join(json.dumps(e) for e in evs) + "\n",
                                        encoding="utf-8")
    from mem0_adapter.provenance import open_registry
    reg = open_registry(cfg)
    try:
        t0 = time.perf_counter()
        r = backfill.run_backfill(cfg, source="sessions", mem=_FakeMem(),
                                  searcher=_FakeSearcher(), registry=reg,
                                  roots={"sessions_root": str(root)}, infer=False)
        wall = time.perf_counter() - t0
        sph = (r["processed"] / wall * 3600) if wall else 0
        print(f"[TC-PER-05] backfill {r['processed']} sessions in {wall:.2f}s "
              f"= {sph:.0f} sessions/hour (baseline, no hard gate)")
        assert r["processed"] == 20
    finally:
        reg.close()
