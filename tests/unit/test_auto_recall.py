"""TC-DRM-21 .. TC-DRM-24 and DRM-7.3, DRM-7.11 tests (DESIGN-DREAM-003 §8.6-8.8).

Covers `trigger.should_auto_recall`, the Turn 2+ dispatcher precedence, the
bridge-only automatic path, the non-blocking bridge spawn policy, the warm bridge
serialization, and the recall_mid_session / bridge configuration surface.
"""
from __future__ import annotations

import io
import json
import os
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from conftest import FakeMemory, FakeQdrantRest, FakeSearcher, iso, utc_iso

ROOT = Path(__file__).resolve().parents[2]
for _p in (ROOT / "adapter", ROOT / "adapter" / "core"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))


def _bridge_cfg(make_cfg, **extra):
    data = {
        "warm_bridge": True,
        "bridge_spawn_wait_seconds": 0,
        "bridge_fallback": True,
        "bridge_search_timeout_ms": 1500,
    }
    data.update(extra)
    return make_cfg(config_json=data)


def _age_spawn_file(path: Path, seconds: float = 60.0) -> None:
    """Make a bridge.spawn stamp look `seconds` older, whatever format it uses."""
    raw = path.read_text(encoding="utf-8").strip()
    aged: str | None = None
    try:
        aged = repr(float(raw) - seconds)
    except ValueError:
        try:
            dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            aged = (dt - timedelta(seconds=seconds)).isoformat()
        except ValueError:
            aged = None
    if aged is not None:
        path.write_text(aged, encoding="utf-8")
    old = time.time() - seconds
    os.utime(path, (old, old))


# ---------------------------------------------------------------- recall_mid_session / bridge config (§6.2)


def test_spec_6_2_recall_mid_session_valid_overrides_load(make_cfg):
    cfg = make_cfg(config_json={"recall_mid_session": {
        "enabled": False, "min_prompt_chars": 10, "min_dense_cosine": 0.5,
        "top_k": 5, "max_chars": 999, "bridge_timeout_ms": 50,
        "max_injections_per_session": 2,
        "reinject_orientation_after_compact": False}})
    assert cfg.recall_mid_session["enabled"] is False
    assert cfg.recall_mid_session["min_prompt_chars"] == 10
    assert cfg.recall_mid_session["top_k"] == 5
    assert cfg.recall_mid_session["max_chars"] == 999
    assert cfg.recall_mid_session["bridge_timeout_ms"] == 50
    assert cfg.recall_mid_session["max_injections_per_session"] == 2


@pytest.mark.parametrize("overrides", [
    {"min_dense_cosine": -0.01},
    {"min_dense_cosine": 1.01},
    {"min_dense_cosine": "high"},
    {"min_prompt_chars": 0},
    {"min_prompt_chars": -1},
    {"top_k": 0},
    {"top_k": -2},
    {"max_chars": 0},
    {"bridge_timeout_ms": 0},
    {"max_injections_per_session": 0},
    {"enabled": "yes"},
    {"reinject_orientation_after_compact": 1},
])
def test_spec_6_2_recall_mid_session_invalid_values_raise(make_cfg, overrides):
    from mem0_adapter.config import ConfigError

    with pytest.raises(ConfigError):
        make_cfg(config_json={"recall_mid_session": overrides})


@pytest.mark.parametrize("overrides", [
    {"bridge_spawn_wait_seconds": -0.5},
    {"bridge_spawn_wait_seconds": "fast"},
    {"bridge_search_timeout_ms": 0},
    {"bridge_search_timeout_ms": -1},
    {"bridge_search_timeout_ms": "1500"},
])
def test_spec_6_2_bridge_keys_invalid_values_raise(make_cfg, overrides):
    from mem0_adapter.config import ConfigError

    with pytest.raises(ConfigError):
        make_cfg(config_json=overrides)


def test_spec_6_2_bridge_spawn_wait_zero_is_valid(make_cfg):
    cfg = make_cfg(config_json={"bridge_spawn_wait_seconds": 0})
    assert cfg.bridge_spawn_wait_seconds == 0.0


# ---------------------------------------------------------------- TC-DRM-23 (DRM-7.7) bridge spawn policy


def test_tc_drm_23_phase_1a_development_defaults(make_cfg):
    """TC-DRM-23: development defaults are 4.0 s spawn wait and 1500 ms search budget."""
    from mem0_adapter import bridge

    cfg = make_cfg()
    assert cfg.bridge_spawn_wait_seconds == 4.0
    assert cfg.bridge_search_timeout_ms == 1500
    assert callable(bridge.ensure_bridge)  # stays available for CLI and doctor use


def test_tc_drm_23_bridge_down_zero_wait_takes_cold_path_without_waiting(make_cfg, monkeypatch):
    """TC-DRM-23: bridge_spawn_wait_seconds=0 spawns async and goes cold at once."""
    from mem0_adapter import bridge, local_swap

    cfg = _bridge_cfg(make_cfg)
    spawns = []
    monkeypatch.setattr(bridge, "bridge_alive_fast", lambda cfg_: False)
    monkeypatch.setattr(bridge, "spawn_bridge_async",
                        lambda cfg_: spawns.append(cfg_) or True)

    def _ensure_boom(c):
        raise AssertionError("ensure_bridge must not wait when spawn wait is 0")

    monkeypatch.setattr(bridge, "ensure_bridge", _ensure_boom)
    cold = FakeSearcher(points=[{"id": "cold", "data": "cold hit", "user_id": "u"}])
    monkeypatch.setattr(local_swap, "searcher", lambda c=None: cold)
    started = time.monotonic()
    hits = local_swap._retrieve_hits(cfg, "q", {"user_id": "u"}, 15)
    elapsed = time.monotonic() - started
    assert [h["id"] for h in hits] == ["cold"]
    assert len(spawns) == 1
    assert elapsed < 0.5


def test_tc_drm_23_turn1_dispatcher_takes_cold_path_without_waiting(
        make_cfg, monkeypatch):
    """TC-DRM-23: Turn 1 with warm_bridge=true and spawn wait 0 never waits for spawn."""
    import memory_core
    from mem0_adapter import bridge, dispatcher, local_swap

    cfg = _bridge_cfg(make_cfg, dream={"orientation_enabled": False})
    monkeypatch.delenv("MEM0_SESSION_ID", raising=False)
    spawns = []
    monkeypatch.setattr(bridge, "bridge_alive_fast", lambda cfg_: False)
    monkeypatch.setattr(bridge, "spawn_bridge_async",
                        lambda cfg_: spawns.append(cfg_) or True)
    monkeypatch.setattr(bridge, "ensure_bridge",
                        lambda cfg_: (_ for _ in ()).throw(AssertionError("ensure_bridge called")))
    searcher = FakeSearcher(points=[{
        "id": "cold-1", "data": "COLD PATH HIT", "user_id": cfg.user_id,
        "session_id": "2ad09bbf-0000-4000-8000-000000000001",
        "project_id": "projX", "session_start": utc_iso(), "host": "vscode",
        "workspace_path": "C:/proj"}])
    monkeypatch.setattr(local_swap, "searcher", lambda c=None: searcher)
    store = memory_core.EvidenceStore(Path(cfg.data_dir) / "evidence.sqlite3")
    try:
        payload = {"hook_event_name": "userPromptSubmitted",
                   "session_id": "s-turn1-cold", "cwd": str(Path.cwd()),
                   "prompt": "how do we fix the qdrant windows service crash loop"}
        started = time.monotonic()
        out = dispatcher.run("user-prompt", payload, cfg=cfg, store=store)
        elapsed = time.monotonic() - started
        assert out and "COLD PATH HIT" in out["additionalContext"]
        assert len(spawns) == 1
        assert elapsed < 2.0
    finally:
        store.close()


def test_tc_drm_23_second_prompt_within_30s_makes_no_new_spawn_attempt(make_cfg, monkeypatch):
    """TC-DRM-23 (DRM-7.11): two prompts in 30 s produce one spawn attempt; cold both times."""
    from mem0_adapter import bridge, local_swap

    cfg = _bridge_cfg(make_cfg)
    monkeypatch.setattr(bridge, "bridge_alive_fast", lambda cfg_: False)
    spawn_calls = []
    monkeypatch.setattr(bridge, "spawn_bridge",
                        lambda cfg_: spawn_calls.append(cfg_) or True)
    monkeypatch.setattr(bridge, "ensure_bridge",
                        lambda cfg_: (_ for _ in ()).throw(AssertionError("ensure_bridge called")))
    cold = FakeSearcher(points=[{"id": "cold", "data": "cold hit", "user_id": "u"}])
    monkeypatch.setattr(local_swap, "searcher", lambda c=None: cold)
    hits1 = local_swap._retrieve_hits(cfg, "q1", {"user_id": "u"}, 15)
    hits2 = local_swap._retrieve_hits(cfg, "q2", {"user_id": "u"}, 15)
    assert [h["id"] for h in hits1] == ["cold"]
    assert [h["id"] for h in hits2] == ["cold"]
    assert len(spawn_calls) == 1
    assert (Path(cfg.data_dir) / "bridge.spawn").is_file()


def test_tc_drm_23_slow_bridge_returns_no_hits_and_skips_cold_fallback(make_cfg, monkeypatch):
    """TC-DRM-23: a bridge slower than bridge_search_timeout_ms yields [] and no cold load."""
    from mem0_adapter import bridge, local_swap

    cfg = _bridge_cfg(make_cfg, bridge_search_timeout_ms=100)
    monkeypatch.setattr(bridge, "bridge_alive_fast", lambda cfg_: True)
    seen = {}

    def slow_search(cfg_, query, *, filters, limit, threshold=0.1, timeout=5.0,
                    exclude_archived=True):
        seen["timeout"] = timeout
        time.sleep(0.15)
        return None  # client timeout

    monkeypatch.setattr(bridge, "bridge_search", slow_search)
    monkeypatch.setattr(local_swap, "searcher",
                        lambda c=None: (_ for _ in ()).throw(AssertionError("cold Searcher built")))
    started = time.monotonic()
    hits = local_swap._retrieve_hits(cfg, "q", {"user_id": "u"}, 15)
    elapsed = time.monotonic() - started
    assert hits == []
    assert seen["timeout"] == pytest.approx(0.1)
    assert elapsed >= 0.14
    assert elapsed < 2.0


def test_tc_drm_23_bridge_search_bounded_by_bridge_search_timeout_ms(make_cfg, monkeypatch):
    """DRM-7.7: the ordinary path bounds each bridge call by bridge_search_timeout_ms."""
    from mem0_adapter import bridge, local_swap

    cfg = _bridge_cfg(make_cfg)
    monkeypatch.setattr(bridge, "bridge_alive_fast", lambda cfg_: True)
    seen = {}

    def quick_none(cfg_, query, *, filters, limit, threshold=0.1, timeout=5.0,
                   exclude_archived=True):
        seen["timeout"] = timeout
        return None

    monkeypatch.setattr(bridge, "bridge_search", quick_none)
    cold = FakeSearcher(points=[{"id": "cold", "data": "cold", "user_id": "u"}])
    monkeypatch.setattr(local_swap, "searcher", lambda c=None: cold)
    hits = local_swap._retrieve_hits(cfg, "q", {"user_id": "u"}, 15)
    assert [h["id"] for h in hits] == ["cold"]
    assert seen["timeout"] == pytest.approx(1.5)


def test_tc_drm_23_bridge_hits_returned_when_within_timeout(make_cfg, monkeypatch):
    """DRM-7.7: a responsive bridge returns its hits and never touches the cold path."""
    from mem0_adapter import bridge, local_swap

    cfg = _bridge_cfg(make_cfg)
    monkeypatch.setattr(bridge, "bridge_alive_fast", lambda cfg_: True)
    seen = {}

    def bridge_ok(cfg_, query, *, filters, limit, threshold=0.1, timeout=5.0,
                  exclude_archived=True):
        seen["timeout"] = timeout
        return [{"id": "warm", "memory": "warm hit", "score": 0.9,
                 "semantic_score": 0.9}]

    monkeypatch.setattr(bridge, "bridge_search", bridge_ok)
    monkeypatch.setattr(local_swap, "searcher",
                        lambda c=None: (_ for _ in ()).throw(AssertionError("cold path used")))
    hits = local_swap._retrieve_hits(cfg, "q", {"user_id": "u"}, 15)
    assert [h["id"] for h in hits] == ["warm"]
    assert seen["timeout"] == pytest.approx(1.5)


def test_tc_drm_23_spawn_wait_positive_keeps_legacy_ensure_bridge_path(make_cfg, monkeypatch):
    """DRM-7.7: a value above 0 keeps today's blocking ensure_bridge behaviour."""
    from mem0_adapter import bridge, local_swap

    cfg = make_cfg(config_json={"warm_bridge": True,
                                "bridge_spawn_wait_seconds": 4.0,
                                "bridge_fallback": True})
    ensure_calls = []
    spawns = []
    monkeypatch.setattr(bridge, "bridge_alive_fast", lambda cfg_: False)
    monkeypatch.setattr(bridge, "ensure_bridge",
                        lambda cfg_: ensure_calls.append(cfg_) or True)
    monkeypatch.setattr(bridge, "spawn_bridge_async",
                        lambda cfg_: spawns.append(cfg_) or True)
    monkeypatch.setattr(bridge, "bridge_search",
                        lambda *a, **k: [{"id": "warm", "memory": "warm", "score": 0.9,
                                          "semantic_score": 0.9}])
    hits = local_swap._retrieve_hits(cfg, "q", {"user_id": "u"}, 15)
    assert [h["id"] for h in hits] == ["warm"]
    assert len(ensure_calls) == 1
    assert spawns == []


def test_tc_drm_23_spawn_wait_positive_ensure_failure_spawns_async_then_cold(
        make_cfg, monkeypatch):
    """DRM-7.7: ensure_bridge failure calls spawn_bridge_async and takes the cold fallback."""
    from mem0_adapter import bridge, local_swap

    cfg = make_cfg(config_json={"warm_bridge": True,
                                "bridge_spawn_wait_seconds": 4.0,
                                "bridge_fallback": True})
    monkeypatch.setattr(bridge, "bridge_alive_fast", lambda cfg_: False)
    monkeypatch.setattr(bridge, "ensure_bridge", lambda cfg_: False)
    spawns = []
    monkeypatch.setattr(bridge, "spawn_bridge_async",
                        lambda cfg_: spawns.append(cfg_) or True)
    cold = FakeSearcher(points=[{"id": "cold", "data": "cold", "user_id": "u"}])
    monkeypatch.setattr(local_swap, "searcher", lambda c=None: cold)
    hits = local_swap._retrieve_hits(cfg, "q", {"user_id": "u"}, 15)
    assert [h["id"] for h in hits] == ["cold"]
    assert len(spawns) == 1


def test_tc_drm_23_bridge_fallback_false_returns_empty_on_bridge_failure(make_cfg, monkeypatch):
    """DRM-7.7: with bridge_fallback=false a failed bridge returns no hits."""
    from mem0_adapter import bridge, local_swap

    cfg = _bridge_cfg(make_cfg, bridge_fallback=False)
    monkeypatch.setattr(bridge, "bridge_alive_fast", lambda cfg_: True)
    monkeypatch.setattr(bridge, "bridge_search", lambda *a, **k: None)
    monkeypatch.setattr(local_swap, "searcher",
                        lambda c=None: (_ for _ in ()).throw(AssertionError("fallback used")))
    assert local_swap._retrieve_hits(cfg, "q", {"user_id": "u"}, 15) == []


def test_tc_drm_23_warm_bridge_false_ignores_bridge_and_spawn(make_cfg, monkeypatch):
    """DRM-7.7: warm_bridge=false returns the cold path without touching the bridge."""
    from mem0_adapter import bridge, local_swap

    cfg = make_cfg(config_json={"warm_bridge": False, "bridge_spawn_wait_seconds": 0})
    monkeypatch.setattr(bridge, "bridge_alive_fast",
                        lambda cfg_: (_ for _ in ()).throw(AssertionError("bridge checked")))
    monkeypatch.setattr(bridge, "spawn_bridge_async",
                        lambda cfg_: (_ for _ in ()).throw(AssertionError("spawn attempted")))
    cold = FakeSearcher(points=[{"id": "cold", "data": "cold", "user_id": "u"}])
    monkeypatch.setattr(local_swap, "searcher", lambda c=None: cold)
    assert local_swap._retrieve_hits(cfg, "q", {"user_id": "u"}, 15)[0]["id"] == "cold"


def test_tc_drm_23_legacy_cold_searcher_double_without_exclude_archived_keeps_working(
        make_cfg, monkeypatch):
    """§8.1 item 6: the default cold path calls search without new keyword arguments."""
    from mem0_adapter import local_swap

    cfg = make_cfg()

    class _LegacyCold:
        def search(self, query, *, filters, limit, threshold=0.1):
            return [{"id": "legacy", "memory": "hit", "score": 0.8}]

    monkeypatch.setattr(local_swap, "searcher", lambda c=None: _LegacyCold())
    assert local_swap._retrieve_hits(cfg, "q", {"user_id": "u"}, 15)[0]["id"] == "legacy"


# ---------------------------------------------------------------- DRM-7.11 spawn_bridge_async rate limit


def test_drm_7_11_spawn_bridge_async_rate_limited_per_data_dir(make_cfg, monkeypatch):
    """DRM-7.11: at most one spawn attempt every 30 s per data dir; <data_dir>/bridge.spawn."""
    from mem0_adapter import bridge

    cfg = make_cfg()
    spawn_calls = []
    monkeypatch.setattr(bridge, "spawn_bridge",
                        lambda cfg_: spawn_calls.append(cfg_) or True)
    assert bridge.spawn_bridge_async(cfg) is True
    stamp = Path(cfg.data_dir) / "bridge.spawn"
    assert stamp.is_file()
    assert len(spawn_calls) == 1

    assert bridge.spawn_bridge_async(cfg) is False
    assert len(spawn_calls) == 1

    _age_spawn_file(stamp, 31)
    assert bridge.spawn_bridge_async(cfg) is True
    assert len(spawn_calls) == 2

    # each harness data dir has its own rate limit
    other = make_cfg(name="other-data")
    assert bridge.spawn_bridge_async(other) is True
    assert len(spawn_calls) == 3


def test_drm_7_11_spawn_failure_returns_false_and_still_rate_limits(make_cfg, monkeypatch):
    """DRM-7.11: a failed spawn returns False and still counts as the attempt."""
    from mem0_adapter import bridge

    cfg = make_cfg()
    spawn_calls = []
    monkeypatch.setattr(bridge, "spawn_bridge",
                        lambda cfg_: spawn_calls.append(cfg_) or False)
    assert bridge.spawn_bridge_async(cfg) is False
    assert (Path(cfg.data_dir) / "bridge.spawn").is_file()
    assert bridge.spawn_bridge_async(cfg) is False
    assert len(spawn_calls) == 1


# ---------------------------------------------------------------- TC-DRM-24 (DRM-7.8) bridge changes


class _ConcurrencySearcher:
    topology = {"embed_model": "m"}

    def __init__(self):
        self._lock = threading.Lock()
        self.current = 0
        self.max_seen = 0
        self.calls = 0

    def warm(self):
        pass

    def search(self, query, *, filters, limit, threshold=0.1, **kw):
        with self._lock:
            self.current += 1
            self.calls += 1
            self.max_seen = max(self.max_seen, self.current)
        time.sleep(0.15)
        with self._lock:
            self.current -= 1
        return [{"id": "m1", "memory": "hit", "score": 0.9, "semantic_score": 0.9}]


def _make_handler(bridge_mod, srv, body: bytes):
    """Minimal BridgeHandler subclass: real do_POST, in-memory body and _send."""
    class _Handler(bridge_mod.BridgeHandler):
        def __init__(self):
            self.server = srv
            self.path = "/search"
            self.headers = {"Content-Length": str(len(body))}
            self.rfile = io.BytesIO(body)
            self.sent = []

        def _send(self, code, obj):
            self.sent.append((code, obj))

    return _Handler()


def test_tc_drm_24_concurrent_bridge_search_calls_are_serialized():
    """TC-DRM-24 (DRM-7.8): BridgeServer serializes /search; results carry semantic_score."""
    from mem0_adapter import bridge

    searcher = _ConcurrencySearcher()
    srv = bridge.BridgeServer(("127.0.0.1", 0), searcher, idle_minutes=5)
    try:
        assert hasattr(srv, "search_lock"), "BridgeServer must own a search_lock"
        body = json.dumps({"query": "q"}).encode()
        handlers = [_make_handler(bridge, srv, body), _make_handler(bridge, srv, body)]
        errors: list[BaseException] = []

        def run(handler):
            try:
                handler.do_POST()
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=run, args=(h,)) for h in handlers]
        for t in threads:
            t.start()
        for t in threads:
            t.join(10)
        assert not errors, errors
        assert searcher.calls == 2
        assert searcher.max_seen == 1, "/search calls overlapped on one Searcher"
        for handler in handlers:
            assert handler.sent and handler.sent[0][0] == 200
            assert handler.sent[0][1]["results"][0]["semantic_score"] == 0.9
    finally:
        srv.server_close()


def test_tc_drm_24_bridge_search_payload_results_carry_semantic_score():
    """TC-DRM-24 (DRM-7.8): every bridge result carries semantic_score."""
    from mem0_adapter import bridge

    fake = FakeQdrantRest()
    fake.add_point("a", {"data": "hit", "user_id": "u"})
    searcher = FakeSearcher(qdrant=fake, scores={"a": 0.87})
    out = bridge.search_payload(searcher, {"query": "q", "filters": {"user_id": "u"}})
    assert out[0]["id"] == "a"
    assert out[0]["semantic_score"] == pytest.approx(0.87)


def test_drm_7_8_serve_releases_lock_when_binding_fails(make_cfg, monkeypatch):
    """§8.8.6: a bind failure (e.g. bridge_port collision) releases bridge.lock first."""
    from mem0_adapter import bridge

    cfg = make_cfg()

    class _Searcher:
        topology = {"embed_model": "m"}

        def warm(self):
            pass

    def _boom(*a, **k):
        raise OSError("address already in use")

    monkeypatch.setattr(bridge, "BridgeServer", _boom)
    try:
        rc = bridge.serve(cfg, searcher=_Searcher())
    except OSError:
        rc = None
    assert rc is None or rc != 0
    assert not bridge.lock_path(cfg).exists(), "bridge.lock left behind after bind failure"
