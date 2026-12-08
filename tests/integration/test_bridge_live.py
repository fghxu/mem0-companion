"""Warm bridge integration (DESIGN §12.2). TC-BRG-01, 04, 07, 08.

A real stdlib HTTP server runs in-process on an ephemeral 127.0.0.1 port with a fake
searcher (no fastembed/Qdrant), so the client helpers (health/search), the loopback bind,
lazy-spawn wiring, and warm latency are exercised over real sockets.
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

from mem0_adapter import bridge
from mem0_adapter import local_swap as swp
from mem0_adapter.config import load_config


class FakeSearcher:
    topology = {"embed_model": "BAAI/bge-small-en-v1.5", "host": "127.0.0.1",
                "port": 6333, "collection": "mem0", "dims": 384}

    def __init__(self):
        self.warmed = False

    def warm(self):
        self.warmed = True

    def search(self, query, *, filters, limit, threshold=0.1):
        return [{"id": "m1", "memory": f"hit for {query}", "score": 0.9,
                 "metadata": {"session_id": "s1", "session_start": "2026-01-01T00:00:00Z"}}]


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


@pytest.fixture
def live_bridge(tmp_path):
    cfg = load_config(data_dir=tmp_path / "data", env={"MEM0_USER_ID": "smoke-test"})
    cfg.bridge_port = _free_port()
    searcher = FakeSearcher()
    httpd = bridge.BridgeServer(("127.0.0.1", cfg.bridge_port), searcher, idle_minutes=30)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    # wait for it to accept
    for _ in range(50):
        if bridge.bridge_health(cfg) is not None:
            break
        time.sleep(0.02)
    try:
        yield cfg, httpd, searcher
    finally:
        httpd.shutdown()
        httpd.server_close()
        t.join(timeout=2)


# ---------------------------------------------------------------- TC-BRG-01


def test_brg_01_health_and_search(live_bridge):
    cfg, httpd, searcher = live_bridge
    h = bridge.bridge_health(cfg)
    assert h and h["ok"] is True and h["model"] == "BAAI/bge-small-en-v1.5"
    results = bridge.bridge_search(cfg, "postgres", filters={"user_id": "u"}, limit=5)
    assert results and results[0]["memory"] == "hit for postgres"
    assert results[0]["metadata"]["session_id"] == "s1"


def test_brg_01_bad_request_400(live_bridge):
    cfg, httpd, searcher = live_bridge
    # empty query -> 400 -> client returns None (transport/HTTP failure)
    assert bridge.bridge_search(cfg, "", filters={}, limit=5) is None


# ---------------------------------------------------------------- TC-BRG-07 loopback only


def test_brg_07_bound_to_loopback(live_bridge):
    cfg, httpd, searcher = live_bridge
    host, port = httpd.server_address[:2]
    assert host == "127.0.0.1"
    assert port == cfg.bridge_port


# ---------------------------------------------------------------- TC-BRG-04 lazy spawn


def test_brg_04_ensure_bridge_spawns_when_down(tmp_path, monkeypatch):
    cfg = load_config(data_dir=tmp_path / "data", env={"MEM0_USER_ID": "smoke-test"})
    cfg.bridge_port = _free_port()
    searcher = FakeSearcher()
    httpd = bridge.BridgeServer(("127.0.0.1", cfg.bridge_port), searcher, idle_minutes=30)

    started = {"n": 0}

    def fake_spawn(c):
        started["n"] += 1
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        return True

    monkeypatch.setattr(bridge, "spawn_bridge", fake_spawn)
    assert bridge.ensure_bridge(cfg) is True   # down -> spawn -> up
    assert started["n"] == 1
    httpd.shutdown()
    httpd.server_close()


# ---------------------------------------------------------------- TC-BRG-08 warm latency


def test_brg_08_warm_search_latency(live_bridge):
    cfg, httpd, searcher = live_bridge
    lat = []
    for _ in range(20):
        t0 = time.perf_counter()
        bridge.bridge_search(cfg, "retry policy", filters={"user_id": "u"}, limit=5)
        lat.append((time.perf_counter() - t0) * 1000)
    lat.sort()
    p95 = lat[int(len(lat) * 0.95) - 1]
    assert p95 <= 500  # DESIGN §12.2 / TC-BRG-08 budget


# ---------------------------------------------------------------- warm path end-to-end


def test_retrieve_hits_uses_warm_bridge(live_bridge, monkeypatch):
    cfg, httpd, searcher = live_bridge
    cfg.warm_bridge = True
    monkeypatch.setattr(bridge, "ensure_bridge", lambda c: True)
    hits = swp._retrieve_hits(cfg, "grpc", {"user_id": "u"}, 15)
    assert hits and hits[0]["memory"] == "hit for grpc"
