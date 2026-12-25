"""Warm bridge unit tests (DESIGN §12.2). TC-BRG-02, 03, 05, 06, 07 + payload builders.

No HTTP, no fastembed, no Qdrant: the lock, payload builders, idle logic, and the
warm/cold retrieval wiring are exercised directly with a fake searcher + monkeypatched
bridge client. The live HTTP round-trip is in tests/integration/test_bridge.py.
"""
from __future__ import annotations

import os
import sys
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

    def __init__(self, hits=None):
        self.calls = []
        self._hits = hits if hits is not None else [
            {"id": "m1", "memory": "we use postgres 16", "score": 0.9}]

    def warm(self):
        pass

    def search(self, query, *, filters, limit, threshold=0.1):
        self.calls.append({"query": query, "filters": filters, "limit": limit,
                           "threshold": threshold})
        return list(self._hits)


@pytest.fixture
def cfg(tmp_path):
    return load_config(data_dir=tmp_path / "data", env={"MEM0_USER_ID": "smoke-test"})


# ---------------------------------------------------------------- TC-BRG-02 single instance


def test_brg_02_second_acquire_fails_while_live(cfg):
    assert bridge.acquire_lock(cfg) is True
    # a live pid (ours) holds it -> a second acquire in the same "live" window fails
    assert bridge.acquire_lock(cfg) is False
    bridge.release_lock(cfg)
    # after release, a fresh acquire succeeds
    assert bridge.acquire_lock(cfg) is True


# ---------------------------------------------------------------- TC-BRG-03 stale lock reclaim


def test_brg_03_stale_dead_pid_reclaimed(cfg):
    p = bridge.lock_path(cfg)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("999999", encoding="utf-8")  # a pid that is not alive
    assert bridge.acquire_lock(cfg) is True   # reclaimed
    assert int(p.read_text(encoding="utf-8")) == os.getpid()


def test_brg_03_stale_old_mtime_reclaimed(cfg):
    assert bridge.acquire_lock(cfg) is True
    p = bridge.lock_path(cfg)
    old = time.time() - (bridge.LOCK_STALE_SECONDS + 5)
    os.utime(p, (old, old))
    bridge.release_lock(cfg)  # our pid no longer owns it after mtime bump? re-take:
    # Even though our pid is alive, the lock is older than the stale window -> reclaimable.
    p.write_text(str(os.getpid()), encoding="utf-8")
    os.utime(p, (old, old))
    assert bridge.acquire_lock(cfg) is True


# ---------------------------------------------------------------- payload builders


def test_health_payload_shape(cfg):
    ph = bridge.health_payload(FakeSearcher(), time.monotonic() - 12.0)
    assert ph["ok"] is True
    assert ph["model"] == "BAAI/bge-small-en-v1.5"
    assert ph["uptime_s"] >= 12.0


def test_search_payload_requires_query():
    with pytest.raises(ValueError):
        bridge.search_payload(FakeSearcher(), {"query": "  "})


def test_search_payload_passes_through():
    s = FakeSearcher()
    out = bridge.search_payload(s, {"query": "postgres", "filters": {"user_id": "u"},
                                    "limit": 7, "threshold": 0.2})
    assert out and out[0]["id"] == "m1"
    assert s.calls[0]["limit"] == 7 and s.calls[0]["threshold"] == 0.2


# ---------------------------------------------------------------- TC-BRG-06 idle shutdown


def test_brg_06_idle_expiry():
    srv = bridge.BridgeServer.__new__(bridge.BridgeServer)
    srv.started_monotonic = 100.0
    srv.last_activity = 100.0
    srv.idle_seconds = 30.0
    assert srv.idle_expired(now=120.0) is False
    assert srv.idle_expired(now=131.0) is True


# ---------------------------------------------------------------- TC-BRG-07 loopback only


def test_brg_07_server_binds_loopback(cfg):
    # The serve() address literal is 127.0.0.1 (never a routable interface).
    import inspect

    src = inspect.getsource(bridge.serve)
    assert '("127.0.0.1", int(cfg.bridge_port))' in src


# ---------------------------------------------------------------- TC-BRG-05 cold fallback


def test_brg_05_bridge_down_falls_back_to_cold(cfg, monkeypatch):
    cfg2 = load_config(data_dir=Path(cfg.data_dir),
                       env={"MEM0_USER_ID": "smoke-test", "PLUGIN_OPTION_WARM_BRIDGE": "true"})
    assert cfg2.warm_bridge is True
    cold = FakeSearcher(hits=[{"id": "cold", "memory": "cold hit", "score": 0.5}])
    monkeypatch.setattr(swp, "searcher", lambda c=None: cold)
    monkeypatch.setattr(bridge, "ensure_bridge", lambda c: False)  # spawn failed
    monkeypatch.setattr(bridge, "spawn_bridge_async", lambda c: True)
    hits = swp._retrieve_hits(cfg2, "q", {"user_id": "u"}, 15)
    assert hits and hits[0]["id"] == "cold"  # cold path used


def test_brg_05_bridge_search_none_falls_back(cfg, monkeypatch):
    cfg2 = load_config(data_dir=Path(cfg.data_dir),
                       env={"MEM0_USER_ID": "smoke-test", "PLUGIN_OPTION_WARM_BRIDGE": "true"})
    cold = FakeSearcher(hits=[{"id": "cold", "memory": "cold hit", "score": 0.5}])
    monkeypatch.setattr(swp, "searcher", lambda c=None: cold)
    monkeypatch.setattr(bridge, "ensure_bridge", lambda c: True)
    monkeypatch.setattr(bridge, "spawn_bridge_async", lambda c: True)
    monkeypatch.setattr(bridge, "bridge_search", lambda *a, **k: None)  # transport failed
    hits = swp._retrieve_hits(cfg2, "q", {"user_id": "u"}, 15)
    assert hits[0]["id"] == "cold"


def test_warm_bridge_off_uses_cold_directly(cfg, monkeypatch):
    assert cfg.warm_bridge is False  # default
    cold = FakeSearcher(hits=[{"id": "cold", "memory": "x", "score": 0.5}])
    monkeypatch.setattr(swp, "searcher", lambda c=None: cold)
    # ensure_bridge must NOT be called when warm_bridge is off
    monkeypatch.setattr(bridge, "ensure_bridge",
                        lambda c: (_ for _ in ()).throw(AssertionError("should not spawn")))
    hits = swp._retrieve_hits(cfg, "q", {"user_id": "u"}, 15)
    assert hits[0]["id"] == "cold"
