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
    """TC-DRM-23: exit-gate defaults are 0 s spawn wait and 1500 ms search budget."""
    from mem0_adapter import bridge

    cfg = make_cfg()
    assert cfg.bridge_spawn_wait_seconds == 0.0
    assert cfg.bridge_search_timeout_ms == 1500
    assert callable(bridge.ensure_bridge)  # stays available for CLI and doctor use


def test_tc_drm_23_exit_gate_defaults_enable_reinforcement_and_async_spawn(make_cfg):
    """Phase 1A exit gate: reinforcement and non-blocking bridge spawn are enabled."""
    cfg = make_cfg()
    assert cfg.reinforce["enabled"] is True
    assert cfg.bridge_spawn_wait_seconds == 0.0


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


# ================================================================ TC-DRM-21 (DRM-7.1, DRM-7.2)


def test_tc_drm_21_should_auto_recall_rejects_ack_phrases(make_cfg):
    """TC-DRM-21 (DRM-7.2): acknowledgements (case/punctuation insensitive) never auto-recall."""
    from mem0_adapter import trigger

    cfg = make_cfg()
    for phrase in cfg.recall_mid_session["ack_phrases"]:
        assert trigger.should_auto_recall(phrase, cfg=cfg) is False, phrase
        assert trigger.should_auto_recall(f"  {phrase.upper()}!  ", cfg=cfg) is False, phrase
    for text in ("", "   ", "!!!", "..."):
        assert trigger.should_auto_recall(text, cfg=cfg) is False, repr(text)
    # an ack word inside a real sentence is not an acknowledgement
    assert trigger.should_auto_recall(
        "ok please look at the production deployment failure now", cfg=cfg) is True


def test_tc_drm_21_should_auto_recall_length_threshold(make_cfg):
    """DRM-7.2: stripped prompt length >= min_prompt_chars (25) triggers auto recall."""
    from mem0_adapter import trigger

    cfg = make_cfg()
    assert trigger.should_auto_recall("a" * 24, cfg=cfg) is False
    assert trigger.should_auto_recall("b" * 25, cfg=cfg) is True
    assert trigger.should_auto_recall("   " + "a" * 24 + "   ", cfg=cfg) is False

    cfg10 = make_cfg(name="min10", config_json={
        "recall_mid_session": {"min_prompt_chars": 10}})
    assert trigger.should_auto_recall("c" * 9, cfg=cfg10) is False
    assert trigger.should_auto_recall("c" * 10, cfg=cfg10) is True


def test_tc_drm_21_should_auto_recall_accepts_short_prompt_with_error_token(make_cfg):
    """TC-DRM-21: a 15-character prompt holding 403 is accepted even below min_prompt_chars."""
    from mem0_adapter import trigger

    cfg = make_cfg()
    short_403 = "fix the 403 now"
    assert len(short_403) == 15
    assert trigger.should_auto_recall(short_403, cfg=cfg) is True
    assert trigger.should_auto_recall("403", cfg=cfg) is True
    assert trigger.should_auto_recall("Got FileNotFoundError", cfg=cfg) is True
    assert trigger.should_auto_recall("HTTP 503 on login", cfg=cfg) is True
    assert trigger.should_auto_recall("short plain remark", cfg=cfg) is False


def test_tc_drm_21_should_auto_recall_accepts_topic_keyword(make_cfg):
    """DRM-7.2: a short prompt containing an orientation topic keyword is accepted."""
    from mem0_adapter import trigger

    cfg = make_cfg()
    assert trigger.should_auto_recall(
        "Jenkins fails", cfg=cfg, topic_keywords={"jenkins", "crumb"}) is True
    assert trigger.should_auto_recall(
        "check the crumb", cfg=cfg, topic_keywords={"jenkins", "crumb"}) is True
    assert trigger.should_auto_recall(
        "hello there", cfg=cfg, topic_keywords={"jenkins"}) is False
    assert trigger.should_auto_recall(
        "Jenkins fails", cfg=cfg, topic_keywords=()) is False


def test_tc_drm_21_should_auto_recall_disabled_and_ack_config(make_cfg):
    """DRM-7.2: recall_mid_session.enabled=false disables everything; ack list is configurable."""
    from mem0_adapter import trigger

    cfg_off = make_cfg(name="off", config_json={
        "recall_mid_session": {"enabled": False}})
    assert trigger.should_auto_recall(
        "a long enough prompt that would normally trigger", cfg=cfg_off) is False
    assert trigger.should_auto_recall("HTTP 403", cfg=cfg_off) is False
    assert trigger.should_auto_recall(
        "jenkins", cfg=cfg_off, topic_keywords={"jenkins"}) is False

    custom = "that looks good to me right now"
    cfg_ack = make_cfg(name="ack", config_json={
        "recall_mid_session": {"ack_phrases": [custom]}})
    assert trigger.should_auto_recall(custom, cfg=cfg_ack) is False
    assert trigger.should_auto_recall(custom.upper() + ".", cfg=cfg_ack) is False


def test_tc_drm_21_should_search_stays_unchanged_and_disjoint(make_cfg):
    """TC-DRM-21 (DRM-7.1): should_search is untouched; auto recall is a separate decision."""
    from mem0_adapter import trigger

    cfg = make_cfg()
    long_plain = "please help me understand the current retry behaviour"
    assert trigger.should_search(long_plain, is_first=True, cfg=cfg) is True
    assert trigger.should_search(long_plain, is_first=False, cfg=cfg) is False
    assert trigger.should_auto_recall(long_plain, cfg=cfg) is True
    assert trigger.should_search(
        "what did we save about splunk?", is_first=False, cfg=cfg) is True
    assert trigger.should_search(
        "upgrade #splunk now", is_first=False, cfg=cfg) is True


# ================================================================ TC-DRM-22 (DRM-7.3 - 7.6)


def _auto_cfg(make_cfg, **rms_overrides):
    rms = {
        "enabled": True, "min_prompt_chars": 25, "min_dense_cosine": 0.78,
        "top_k": 3, "max_chars": 1800, "bridge_timeout_ms": 120,
        "max_injections_per_session": 8,
        "reinject_orientation_after_compact": True,
    }
    rms.update(rms_overrides)
    return make_cfg(config_json={
        "warm_bridge": True,
        "bridge_spawn_wait_seconds": 0,
        "bridge_search_timeout_ms": 1500,
        "dream": {"orientation_enabled": False},
        "recall_mid_session": rms,
    })


def _hit(mid, text, *, score=0.9, semantic=None, session_start=None):
    stamp = session_start or utc_iso()
    return {
        "id": mid, "memory": text, "score": score,
        "semantic_score": score if semantic is None else semantic,
        "created_at": stamp,
        "metadata": {"session_id": f"sess-{mid}", "project_id": "projX",
                     "session_start": stamp, "host": "vscode",
                     "workspace_path": "C:/proj", "reopenable": False,
                     "reopen_reason": "no-archive"},
    }


def _auto_payload(session_id, prompt, cwd=None):
    return {"hook_event_name": "userPromptSubmitted", "session_id": session_id,
            "cwd": str(cwd or Path.cwd()), "prompt": prompt}


def _turn2_store(cfg, session_id, cwd):
    import memory_core

    store = memory_core.EvidenceStore(Path(cfg.data_dir) / "evidence.sqlite3")
    memory_core.record_user_prompt(store, {"session_id": session_id, "cwd": cwd,
                                           "prompt": "earlier unrelated question"})
    return store


class _StubSearch:
    def __init__(self, memories=None):
        self.calls = []
        self.memories = list(memories or [])

    def __call__(self, store, repo, session_id, query, *, cfg):
        import memory_core

        self.calls.append({"query": query, "session_id": session_id})
        return memory_core.MemorySearchResult(True, len(self.memories), 0,
                                              list(self.memories))


AUTO_PROMPT = "Please explain why the production deployment is failing now"


def test_tc_drm_22_auto_path_returns_at_most_top_k_unseen_hits(make_cfg, monkeypatch):
    """TC-DRM-22 (DRM-7.4-7.5): bridge alive -> at most top_k (3) hits with semantic >= 0.78."""
    from mem0_adapter import bridge, dispatcher, local_swap

    cfg = _auto_cfg(make_cfg)
    stamp = utc_iso()
    monkeypatch.setattr(bridge, "bridge_alive_fast", lambda c: True)
    hits = [_hit(f"h{i}", f"AUTO-HIT-{i} text", score=0.95 - i * 0.02,
                 session_start=stamp) for i in range(1, 6)]
    calls = []

    def fake_bridge_search(cfg_, query, *, filters, limit, threshold=0.1, timeout=5.0,
                           exclude_archived=True):
        calls.append({"query": query, "filters": filters, "limit": limit,
                      "threshold": threshold, "timeout": timeout,
                      "exclude_archived": exclude_archived})
        return list(hits)

    monkeypatch.setattr(bridge, "bridge_search", fake_bridge_search)
    monkeypatch.setattr(local_swap, "searcher",
                        lambda c=None: (_ for _ in ()).throw(AssertionError("cold searcher built")))
    cwd = str(Path.cwd())
    store = _turn2_store(cfg, "s-auto", cwd)
    try:
        out = dispatcher.run("user-prompt", _auto_payload("s-auto", AUTO_PROMPT, cwd),
                             cfg=cfg, store=store)
        assert out and "additionalContext" in out
        ctx = out["additionalContext"]
        for i in (1, 2, 3):
            assert f"AUTO-HIT-{i} text" in ctx
        for i in (4, 5):
            assert f"AUTO-HIT-{i} text" not in ctx
        assert calls, "bridge_search was never called"
        assert calls[-1]["timeout"] == pytest.approx(0.12)
        assert calls[-1]["filters"] == {"user_id": cfg.user_id}
        assert calls[-1]["limit"] == 9  # top_k=3 over-fetched x3
        repo = store.repo_for_session("s-auto", cwd)
        injected = {m["id"] for m in store.injected_memories("s-auto", repo.identity)}
        assert {"h1", "h2", "h3"} <= injected
    finally:
        store.close()


def test_tc_drm_22_auto_path_filters_by_semantic_score_not_rank_score(make_cfg, monkeypatch):
    """DRM-7.5: min_dense_cosine gates on semantic_score, not the blended rank score."""
    from mem0_adapter import bridge, dispatcher, local_swap

    cfg = _auto_cfg(make_cfg)
    stamp = utc_iso()
    monkeypatch.setattr(bridge, "bridge_alive_fast", lambda c: True)
    hits = [
        _hit("hi-rank", "RANK-HIGH PASS", score=0.9, semantic=0.9, session_start=stamp),
        _hit("rank-only", "RANK-HIGH SEMANTIC-LOW", score=0.85, semantic=0.5,
             session_start=stamp),
        _hit("semantic-only", "SEMANTIC-PASS LOW-RANK", score=0.4, semantic=0.79,
             session_start=stamp),
    ]
    monkeypatch.setattr(bridge, "bridge_search", lambda *a, **k: list(hits))
    monkeypatch.setattr(local_swap, "searcher",
                        lambda c=None: (_ for _ in ()).throw(AssertionError("cold searcher built")))
    cwd = str(Path.cwd())
    store = _turn2_store(cfg, "s-sem", cwd)
    try:
        out = dispatcher.run("user-prompt", _auto_payload("s-sem", AUTO_PROMPT, cwd),
                             cfg=cfg, store=store)
        ctx = out["additionalContext"]
        assert "RANK-HIGH PASS" in ctx
        assert "SEMANTIC-PASS LOW-RANK" in ctx
        assert "RANK-HIGH SEMANTIC-LOW" not in ctx
    finally:
        store.close()


def test_drm_7_5_min_semantic_filter_runs_after_rank_before_dedupe(make_cfg, monkeypatch):
    """§8.6.3: min_semantic filter runs after recall.rank and before dedupe_same_session."""
    from mem0_adapter import local_swap

    cfg = make_cfg(config_json={"max_per_session": 1,
                                "recall_mid_session": {"top_k": 5}})
    stamp = utc_iso()

    def fake_retrieve(cfg_, query, filters, limit, *, mode="auto", timeout=None):
        return [
            {"id": "h1", "memory": "low semantic high rank", "score": 0.99,
             "semantic_score": 0.5,
             "metadata": {"session_id": "s1", "project_id": "projX",
                          "session_start": stamp}},
            {"id": "h2", "memory": "good semantic", "score": 0.8,
             "semantic_score": 0.9,
             "metadata": {"session_id": "s1", "project_id": "projX",
                          "session_start": stamp}},
            {"id": "h3", "memory": "other session", "score": 0.7,
             "semantic_score": 0.8,
             "metadata": {"session_id": "s2", "project_id": "projX",
                          "session_start": stamp}},
        ]

    monkeypatch.setattr(local_swap, "_retrieve_hits", fake_retrieve)
    monkeypatch.setattr(local_swap, "_attach_reopen_status", lambda cfg_, h: h)
    monkeypatch.setattr(local_swap, "_dup_marked_ids", lambda cfg_: set())
    res = local_swap.local_search_memories(
        None, SimpleNamespace(project_id="projX", identity="id"), None, "query",
        cfg=cfg, top_k=5, operation="auto-recall", retrieval="bridge_only",
        bridge_timeout=0.12, min_semantic=0.78)
    ids = {m["id"] for m in res.memories}
    assert "h1" not in ids
    assert ids == {"h2", "h3"}


def test_tc_drm_22_bridge_down_returns_fast_no_searcher_no_ensure_bridge(
        make_cfg, monkeypatch):
    """TC-DRM-22 (DRM-7.4, 7.6): bridge down -> [] fast, spawn async once, no Searcher/ensure."""
    from mem0_adapter import bridge, dispatcher, local_swap, recall

    cfg = _auto_cfg(make_cfg)
    spawns = []
    monkeypatch.setattr(bridge, "bridge_alive_fast", lambda c: False)
    monkeypatch.setattr(bridge, "spawn_bridge_async", lambda c: spawns.append(c) or True)
    monkeypatch.setattr(bridge, "ensure_bridge",
                        lambda c: (_ for _ in ()).throw(AssertionError("ensure_bridge called")))
    monkeypatch.setattr(bridge, "bridge_search",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("bridge_search called")))
    monkeypatch.setattr(local_swap, "searcher",
                        lambda c=None: (_ for _ in ()).throw(AssertionError("Searcher built")))
    monkeypatch.setattr(recall, "Searcher",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("Searcher built")))
    cwd = str(Path.cwd())
    store = _turn2_store(cfg, "s-down", cwd)
    try:
        started = time.monotonic()
        out = dispatcher.run("user-prompt", _auto_payload("s-down", AUTO_PROMPT, cwd),
                             cfg=cfg, store=store)
        elapsed = time.monotonic() - started
        assert out is None, "DRM-7.6: no memory passes -> no recall text"
        assert len(spawns) == 1
        assert elapsed < 1.0
    finally:
        store.close()


def test_tc_drm_22_auto_path_warm_bridge_false_returns_no_results(make_cfg, monkeypatch):
    """DRM-7.4: bridge_only requires warm_bridge=true; no spawn, no bridge call, no cold searcher."""
    from mem0_adapter import bridge, dispatcher, local_swap

    cfg = make_cfg(config_json={"warm_bridge": False,
                                "dream": {"orientation_enabled": False}})
    monkeypatch.setattr(bridge, "bridge_alive_fast",
                        lambda c: (_ for _ in ()).throw(AssertionError("bridge checked")))
    monkeypatch.setattr(bridge, "spawn_bridge_async",
                        lambda c: (_ for _ in ()).throw(AssertionError("spawn attempted")))
    monkeypatch.setattr(local_swap, "searcher",
                        lambda c=None: (_ for _ in ()).throw(AssertionError("cold searcher built")))
    cwd = str(Path.cwd())
    store = _turn2_store(cfg, "s-warm-off", cwd)
    try:
        out = dispatcher.run("user-prompt",
                             _auto_payload("s-warm-off", AUTO_PROMPT, cwd),
                             cfg=cfg, store=store)
        assert out is None
    finally:
        store.close()


@pytest.mark.parametrize("bridge_result", ["empty", "all_below_threshold", "none"])
def test_tc_drm_22_auto_path_no_memory_passes_emits_nothing(
        make_cfg, monkeypatch, bridge_result):
    """DRM-7.6: no passing memory (or bridge error/timeout) emits no recall text."""
    from mem0_adapter import bridge, dispatcher, local_swap

    cfg = _auto_cfg(make_cfg)
    monkeypatch.setattr(bridge, "bridge_alive_fast", lambda c: True)
    if bridge_result == "empty":
        monkeypatch.setattr(bridge, "bridge_search", lambda *a, **k: [])
    elif bridge_result == "none":
        monkeypatch.setattr(bridge, "bridge_search", lambda *a, **k: None)
    else:
        low = [_hit("low", "TOO-LOW-SEMANTIC", score=0.5, semantic=0.5)]
        monkeypatch.setattr(bridge, "bridge_search", lambda *a, **k: list(low))
    monkeypatch.setattr(local_swap, "searcher",
                        lambda c=None: (_ for _ in ()).throw(AssertionError("cold searcher built")))
    cwd = str(Path.cwd())
    sid = f"s-empty-{bridge_result}"
    store = _turn2_store(cfg, sid, cwd)
    try:
        out = dispatcher.run("user-prompt", _auto_payload(sid, AUTO_PROMPT, cwd),
                             cfg=cfg, store=store)
        assert out is None
    finally:
        store.close()


def test_tc_drm_22_auto_path_max_chars_budget(make_cfg, monkeypatch):
    """DRM-7.5: automatic recall output is capped at recall_mid_session.max_chars (1800)."""
    from mem0_adapter import bridge, dispatcher, local_swap

    cfg = _auto_cfg(make_cfg)
    stamp = utc_iso()
    hits = [_hit(f"long{i}", f"HIT-LONG-{i} " + "x" * 900, score=0.95 - i * 0.01,
                 session_start=stamp) for i in range(1, 4)]
    monkeypatch.setattr(bridge, "bridge_alive_fast", lambda c: True)
    monkeypatch.setattr(bridge, "bridge_search", lambda *a, **k: list(hits))
    monkeypatch.setattr(local_swap, "searcher",
                        lambda c=None: (_ for _ in ()).throw(AssertionError("cold searcher built")))
    cwd = str(Path.cwd())
    store = _turn2_store(cfg, "s-maxchars", cwd)
    try:
        out = dispatcher.run("user-prompt", _auto_payload("s-maxchars", AUTO_PROMPT, cwd),
                             cfg=cfg, store=store)
        ctx = out["additionalContext"]
        assert len(ctx) <= 1800
        assert "HIT-LONG-1" in ctx
        assert "HIT-LONG-3" not in ctx
    finally:
        store.close()


def test_tc_drm_22_auto_path_excludes_already_injected_ids(make_cfg, monkeypatch):
    """DRM-7.5: ids already injected or pulled in this session are never auto-recalled again."""
    from mem0_adapter import bridge, dispatcher, local_swap

    cfg = _auto_cfg(make_cfg)
    stamp = utc_iso()
    hit = _hit("dup-1", "ONE-TIME-AUTO-HIT", score=0.9, session_start=stamp)
    monkeypatch.setattr(bridge, "bridge_alive_fast", lambda c: True)
    monkeypatch.setattr(bridge, "bridge_search", lambda *a, **k: [dict(hit)])
    monkeypatch.setattr(local_swap, "searcher",
                        lambda c=None: (_ for _ in ()).throw(AssertionError("cold searcher built")))
    cwd = str(Path.cwd())
    store = _turn2_store(cfg, "s-unseen", cwd)
    try:
        out1 = dispatcher.run("user-prompt", _auto_payload("s-unseen", AUTO_PROMPT, cwd),
                              cfg=cfg, store=store)
        assert "ONE-TIME-AUTO-HIT" in out1["additionalContext"]
        out2 = dispatcher.run("user-prompt",
                              _auto_payload("s-unseen", AUTO_PROMPT + " please", cwd),
                              cfg=cfg, store=store)
        assert out2 is None
    finally:
        store.close()


def test_tc_drm_22_max_injections_per_session_counter(make_cfg, monkeypatch):
    """DRM-7.5: at most max_injections_per_session (8) automatic injections; mem0.auto_recall:<sid>."""
    from mem0_adapter import bridge, dispatcher, local_swap

    cfg = _auto_cfg(make_cfg)
    counter = {"n": 0}
    response = {"hit": []}

    def fake_bridge_search(*a, **k):
        return list(response["hit"])

    monkeypatch.setattr(bridge, "bridge_alive_fast", lambda c: True)
    monkeypatch.setattr(bridge, "bridge_search", fake_bridge_search)
    monkeypatch.setattr(local_swap, "searcher",
                        lambda c=None: (_ for _ in ()).throw(AssertionError("cold searcher built")))
    cwd = str(Path.cwd())
    sid = "s-budget"
    store = _turn2_store(cfg, sid, cwd)
    key = f"mem0.auto_recall:{sid}"
    try:
        # an empty result does not consume the injection budget
        out0 = dispatcher.run("user-prompt", _auto_payload(sid, AUTO_PROMPT, cwd),
                              cfg=cfg, store=store)
        assert out0 is None
        assert store.setting(key) == ""
        for i in range(1, 9):
            response["hit"] = [_hit(f"b{i}", f"BUDGET-HIT-{i}", score=0.9)]
            out = dispatcher.run("user-prompt", _auto_payload(sid, AUTO_PROMPT, cwd),
                                 cfg=cfg, store=store)
            assert out is not None, i
            assert f"BUDGET-HIT-{i}" in out["additionalContext"]
        assert store.setting(key) == "8"
        response["hit"] = [_hit("b9", "BUDGET-HIT-9", score=0.9)]
        out9 = dispatcher.run("user-prompt", _auto_payload(sid, AUTO_PROMPT, cwd),
                              cfg=cfg, store=store)
        assert out9 is None
        assert store.setting(key) == "8"
    finally:
        store.close()


def test_drm_7_4_bridge_only_calls_retrieve_hits_with_mode_and_timeout(make_cfg, monkeypatch):
    """DRM-7.4: retrieval='bridge_only' -> _retrieve_hits(mode='bridge_only', timeout=...)."""
    from mem0_adapter import local_swap

    cfg = make_cfg(config_json={"recall_mid_session": {"top_k": 2}})
    seen = {}

    def fake_retrieve(cfg_, query, filters, limit, *, mode="auto", timeout=None):
        seen.update({"mode": mode, "timeout": timeout, "limit": limit,
                     "filters": filters})
        return []

    monkeypatch.setattr(local_swap, "_retrieve_hits", fake_retrieve)
    monkeypatch.setattr(local_swap, "_attach_reopen_status", lambda cfg_, h: h)
    monkeypatch.setattr(local_swap, "_dup_marked_ids", lambda cfg_: set())
    res = local_swap.local_search_memories(
        None, SimpleNamespace(project_id="projX", identity="id"), None, "query",
        cfg=cfg, top_k=2, operation="auto-recall", retrieval="bridge_only",
        bridge_timeout=0.12, min_semantic=0.78)
    assert res.succeeded
    assert seen["mode"] == "bridge_only"
    assert seen["timeout"] == pytest.approx(0.12)


def test_drm_7_4_empty_bridge_result_skips_recall_postprocessing(make_cfg, monkeypatch):
    """DRM-7.4/7.6: an empty bridge result needs no registry, ranking, or dedupe work."""
    from mem0_adapter import local_swap, recall

    cfg = make_cfg(config_json={"warm_bridge": True})
    monkeypatch.setattr(local_swap, "_retrieve_hits", lambda *args, **kwargs: [])
    monkeypatch.setattr(
        local_swap, "_attach_reopen_status",
        lambda *args: (_ for _ in ()).throw(AssertionError("registry work performed")),
    )
    monkeypatch.setattr(
        local_swap, "_dup_marked_ids",
        lambda *args: (_ for _ in ()).throw(AssertionError("registry work performed")),
    )
    monkeypatch.setattr(
        recall, "rank",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("ranking performed")),
    )
    result = local_swap.local_search_memories(
        None, SimpleNamespace(project_id="projX", identity="id"), None, "query",
        cfg=cfg, retrieval="bridge_only", bridge_timeout=0.12,
    )
    assert result.succeeded
    assert result.memories == []


def test_drm_7_4_default_retrieval_keeps_legacy_four_arg_call(make_cfg, monkeypatch):
    """§8.6.3: retrieval='auto' calls _retrieve_hits(cfg, query, filters, limit) unchanged."""
    from mem0_adapter import local_swap

    cfg = make_cfg()
    called = []

    def fake_retrieve(cfg_, query, filters, limit):  # old-signature test double
        called.append((cfg_, query, filters, limit))
        return []

    monkeypatch.setattr(local_swap, "_retrieve_hits", fake_retrieve)
    monkeypatch.setattr(local_swap, "_attach_reopen_status", lambda cfg_, h: h)
    monkeypatch.setattr(local_swap, "_dup_marked_ids", lambda cfg_: set())
    res = local_swap.local_search_memories(
        None, SimpleNamespace(project_id="projX", identity="id"), None, "query",
        cfg=cfg)
    assert res.succeeded
    assert len(called) == 1


def test_drm_7_4_bridge_only_spawns_async_when_down_and_never_uses_cold(make_cfg, monkeypatch):
    """DRM-7.4: bridge_only spawns async when warm_bridge=true and the bridge is down."""
    from mem0_adapter import bridge, local_swap

    cfg = make_cfg(config_json={"warm_bridge": True, "bridge_spawn_wait_seconds": 0})
    spawns = []
    monkeypatch.setattr(bridge, "bridge_alive_fast", lambda c: False)
    monkeypatch.setattr(bridge, "spawn_bridge_async", lambda c: spawns.append(c) or True)
    monkeypatch.setattr(bridge, "bridge_search",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("search called")))
    monkeypatch.setattr(local_swap, "searcher",
                        lambda c=None: (_ for _ in ()).throw(AssertionError("cold searcher built")))
    res = local_swap.local_search_memories(
        None, SimpleNamespace(project_id="projX", identity="id"), None, "query",
        cfg=cfg, retrieval="bridge_only", bridge_timeout=0.12)
    assert res.memories == []
    assert spawns == [cfg]

    cfg_off = make_cfg(name="warm-off", config_json={"warm_bridge": False})
    spawns.clear()
    res2 = local_swap.local_search_memories(
        None, SimpleNamespace(project_id="projX", identity="id"), None, "query",
        cfg=cfg_off, retrieval="bridge_only", bridge_timeout=0.12)
    assert res2.memories == []
    assert spawns == []


def test_drm_7_4_bridge_only_timeout_or_error_returns_no_results_and_hits_pass(
        make_cfg, monkeypatch):
    """DRM-7.4: bridge_only returns [] on error/timeout and returns hits when warm."""
    from mem0_adapter import bridge, local_swap

    cfg = make_cfg(config_json={"warm_bridge": True, "bridge_spawn_wait_seconds": 0})
    monkeypatch.setattr(bridge, "bridge_alive_fast", lambda c: True)
    monkeypatch.setattr(bridge, "bridge_search", lambda *a, **k: None)
    monkeypatch.setattr(local_swap, "searcher",
                        lambda c=None: (_ for _ in ()).throw(AssertionError("cold searcher built")))
    res = local_swap.local_search_memories(
        None, SimpleNamespace(project_id="projX", identity="id"), None, "query",
        cfg=cfg, retrieval="bridge_only", bridge_timeout=0.12)
    assert res.memories == []

    warm_hit = _hit("warm-1", "WARM-HIT", score=0.9)
    monkeypatch.setattr(bridge, "bridge_search", lambda *a, **k: [dict(warm_hit)])
    monkeypatch.setattr(local_swap, "_attach_reopen_status", lambda cfg_, h: h)
    monkeypatch.setattr(local_swap, "_dup_marked_ids", lambda cfg_: set())
    res2 = local_swap.local_search_memories(
        None, SimpleNamespace(project_id="projX", identity="id"), None, "query",
        cfg=cfg, retrieval="bridge_only", bridge_timeout=0.12, min_semantic=0.78)
    assert [m["id"] for m in res2.memories] == ["warm-1"]


def test_drm_7_3_turn2_precedence_explicit_then_auto_then_nothing(make_cfg, monkeypatch):
    """DRM-7.3: explicit trigger > automatic recall > nothing; auto kwargs per §8.6.2."""
    from mem0_adapter import local_swap

    cfg = _auto_cfg(make_cfg)
    explicit = _StubSearch([_hit("explicit-hit", "EXPLICIT-PATH-HIT", score=0.9)])
    auto_calls = []

    def fake_local_search(store_, repo_, session_id_, query, **kwargs):
        import memory_core

        auto_calls.append({"query": query, **kwargs})
        return memory_core.MemorySearchResult(
            True, 1, 0, [_hit("auto-hit", "AUTO-PATH-HIT", score=0.9)])

    monkeypatch.setattr(local_swap, "local_search_memories", fake_local_search)
    cwd = str(Path.cwd())
    store = _turn2_store(cfg, "s-prec", cwd)
    try:
        # 1. explicit trigger phrase (long enough for auto too) -> existing path only
        out1 = dispatcher_run(cfg, store, "s-prec",
                              "what did we save about the splunk upgrade process?",
                              cwd, explicit)
        assert len(explicit.calls) == 1
        assert auto_calls == []
        assert "EXPLICIT-PATH-HIT" in out1["additionalContext"]

        # 2. hashtag trigger -> existing path only
        out2 = dispatcher_run(cfg, store, "s-prec",
                              "please check the deployment details #splunk now",
                              cwd, explicit)
        assert len(explicit.calls) == 2
        assert auto_calls == []
        assert "EXPLICIT-PATH-HIT" in out2["additionalContext"]

        # 3. plain long prompt -> automatic path with the design's kwargs
        out3 = dispatcher_run(cfg, store, "s-prec", AUTO_PROMPT, cwd, explicit)
        assert len(explicit.calls) == 2
        assert len(auto_calls) == 1
        kw = auto_calls[0]
        assert kw["retrieval"] == "bridge_only"
        assert kw["operation"] == "auto-recall"
        assert kw["top_k"] == 3
        assert kw["bridge_timeout"] == pytest.approx(0.12)
        assert kw["min_semantic"] == pytest.approx(0.78)
        assert "AUTO-PATH-HIT" in out3["additionalContext"]

        # 4. short non-ack prompt without error token or topic keyword -> nothing
        out4 = dispatcher_run(cfg, store, "s-prec", "hi", cwd, explicit)
        assert out4 is None
        assert len(explicit.calls) == 2
        assert len(auto_calls) == 1
    finally:
        store.close()


def dispatcher_run(cfg, store, session_id, prompt, cwd, search_fn):
    from mem0_adapter import dispatcher

    return dispatcher.run("user-prompt", _auto_payload(session_id, prompt, cwd),
                          cfg=cfg, store=store, search_fn=search_fn)


def test_drm_7_3_first_prompt_long_uses_existing_path_not_auto(make_cfg, monkeypatch):
    """DRM-7.3: a long first prompt uses the existing search path, never automatic recall."""
    from mem0_adapter import local_swap

    cfg = _auto_cfg(make_cfg)
    explicit = _StubSearch([_hit("first-hit", "FIRST-PROMPT-HIT", score=0.9)])
    auto_calls = []

    def fake_local_search(*args, **kwargs):
        auto_calls.append((args, kwargs))
        import memory_core

        return memory_core.MemorySearchResult(True, 0, 0, [])

    monkeypatch.setattr(local_swap, "local_search_memories", fake_local_search)
    cwd = str(Path.cwd())
    from mem0_adapter import dispatcher
    import memory_core

    store = memory_core.EvidenceStore(Path(cfg.data_dir) / "evidence.sqlite3")
    try:
        out = dispatcher.run("user-prompt",
                             _auto_payload("s-first", AUTO_PROMPT, cwd),
                             cfg=cfg, store=store, search_fn=explicit)
        assert len(explicit.calls) == 1
        assert auto_calls == []
        assert "FIRST-PROMPT-HIT" in out["additionalContext"]
    finally:
        store.close()
