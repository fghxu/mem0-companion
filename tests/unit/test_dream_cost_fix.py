"""Regression tests for the Dream token-cost fix."""
from __future__ import annotations

import math
from pathlib import Path

import pytest

from conftest import FakeQdrantRest, seed_session_row


def _snapshot(vectors, *, text_chars=10, sessions=None, categories=None):
    from mem0_adapter.dream import collector

    points = {}
    provenance = {}
    for index, memory_id in enumerate(vectors):
        points[memory_id] = {
            "id": memory_id,
            "classification": "atomic",
            "payload": {
                "user_id": "test-user",
                "data": "x" * text_chars,
                "hash": memory_id,
                "categories": categories or [],
                "project_id": "project" if categories else "",
            },
        }
        provenance[memory_id] = {
            "session_id": (sessions or {}).get(memory_id, f"session-{index}"),
            "created_at": f"2026-01-{index + 1:02d}T00:00:00Z",
            "updated_at": f"2026-01-{index + 1:02d}T00:00:00Z",
        }
    return collector.Snapshot(
        points=points,
        vectors={key: list(value) for key, value in vectors.items()},
        exact_vectors={key: list(value) for key, value in vectors.items()},
        provenance=provenance,
    )


def _unit(angle):
    return [math.cos(angle), math.sin(angle)]


def test_cost_versions_and_cache_key_material(make_cfg):
    from mem0_adapter.dream import DREAM_PIPELINE_VERSION, collector, prompts

    assert DREAM_PIPELINE_VERSION == "3.2.0"
    assert prompts.PROMPT_VERSION == "2"
    assert collector.CLUSTER_CACHE_KEY_VERSION == "3"
    cfg = make_cfg(config_json={"llm": {"model": "fast"}, "llm_smart": {"model": "smart"}})
    members = [{"memory_id": "a", "hash": "h", "dream_state": "active", "encounter_count": 1}]
    key = collector.cluster_key(
        cfg, pipeline_version=DREAM_PIPELINE_VERSION, prompt_version=prompts.PROMPT_VERSION,
        fast_model="fast", smart_model="smart", members=members,
    )
    assert key == collector.cluster_key(
        cfg, pipeline_version="3.2.0", prompt_version="2",
        fast_model="fast", smart_model="smart", members=members,
    )
    assert key != collector.cluster_key(
        cfg, pipeline_version="3.0.0", prompt_version="2",
        fast_model="fast", smart_model="smart", members=members,
    )
    assert key != collector.cluster_key(
        cfg, pipeline_version="3.2.0", prompt_version="1",
        fast_model="fast", smart_model="smart", members=members,
    )


def test_theme_chain_forms_one_partition_not_pairs(make_cfg):
    from mem0_adapter.dream import collector

    vectors = {
        "a": _unit(0.0),
        "b": _unit(0.5),
        "c": _unit(1.0),
        "d": _unit(1.5),
    }
    snapshot = _snapshot(vectors, categories=["workflows"])
    cfg = make_cfg(config_json={"dream": {
        "tight_cosine_threshold": 0.99,
        "theme_cosine_threshold": 0.80,
        "max_clusters_per_run": 25,
        "max_cluster_size": 20,
    }})
    assert collector._cluster(snapshot, cfg) == [["a", "b", "c", "d"]]


def test_tight_single_session_component_is_kept_but_theme_only_is_dropped(make_cfg):
    from mem0_adapter.dream import collector

    sessions = {"a": "same", "b": "same"}
    tight = _snapshot({"a": [1.0, 0.0], "b": [1.0, 0.0]}, sessions=sessions)
    theme = _snapshot(
        {"a": _unit(0.0), "b": _unit(0.5)}, sessions=sessions, categories=["workflows"],
    )
    cfg = make_cfg(config_json={"dream": {
        "tight_cosine_threshold": 0.99, "theme_cosine_threshold": 0.80,
    }})
    assert collector._cluster(tight, cfg) == [["a", "b"]]
    assert collector._cluster(theme, cfg) == []


def test_max_cluster_size_splits_deterministically_without_duplicates(make_cfg):
    from mem0_adapter.dream import collector

    snapshot = _snapshot({key: [1.0, 0.0] for key in "abcde"})
    cfg = make_cfg(config_json={"dream": {
        "tight_cosine_threshold": 0.99,
        "max_cluster_size": 3,
        "max_cluster_prompt_tokens": 8000,
    }})
    first = collector._cluster(snapshot, cfg)
    second = collector._cluster(snapshot, cfg)
    assert first == second
    assert sorted(len(cluster) for cluster in first) == [2, 3]
    assert sorted(memory_id for cluster in first for memory_id in cluster) == list("abcde")
    assert all(cluster == sorted(cluster) for cluster in first)
    assert collector._cluster(snapshot, make_cfg(config_json={"dream": {"max_cluster_size": 1}})) == []


def test_prompt_token_split_preserves_members_and_caps(make_cfg):
    from mem0_adapter.dream import collector

    snapshot = _snapshot({key: [1.0, 0.0] for key in "abcdefgh"}, text_chars=2200)
    cfg = make_cfg(config_json={"dream": {
        "tight_cosine_threshold": 0.99,
        "max_cluster_size": 20,
        "max_cluster_prompt_tokens": 3000,
    }})
    clusters = collector._cluster(snapshot, cfg)
    assert len(clusters) >= 2
    assert sorted(memory_id for cluster in clusters for memory_id in cluster) == list("abcdefgh")
    assert all(
        len(cluster) == 1 or collector.cluster_estimated_tokens(snapshot, cluster) <= 3000
        for cluster in clusters
    )
    assert clusters == collector._cluster(snapshot, cfg)


def test_token_split_drops_ordinary_singletons_but_keeps_overflow(make_cfg):
    from mem0_adapter.dream import collector

    snapshot = _snapshot({"a": [1.0, 0.0], "b": [1.0, 0.0]}, text_chars=100)
    assert collector._split_oversized_cluster(snapshot, ["a", "b"], 700) == []
    overflow = _snapshot({"a": [1.0, 0.0]}, text_chars=10000)
    assert collector._split_oversized_cluster(overflow, ["a"], 3000) == [["a"]]


def test_cache_key_covers_stable_member_descriptor_fields(make_cfg):
    from mem0_adapter.dream import collector

    cfg = make_cfg()
    base = {
        "memory_id": "a", "hash": "h", "dream_state": "active", "encounter_count": 1,
        "categories": ["workflows"], "epistemic_status": "transcript_verified",
        "tags": ["one"], "project_id": "p", "origin": "capture", "verbatim": False,
        "session_id": "s",
    }

    def key(member):
        return collector.cluster_key(
            cfg, pipeline_version="3.2.0", prompt_version="2",
            fast_model="f", smart_model="s", members=[member],
        )

    original = key(base)
    for field, value in (
        ("project_id", "other"), ("session_id", "other"),
        ("origin", "dream"), ("verbatim", True), ("hash", "other"),
        ("dream_state", "archived"), ("memory_id", "other"),
    ):
        changed = {**base, field: value}
        assert key(changed) != original, field
    for field, value in (
        ("categories", ["results"]), ("epistemic_status", "unverifiable"),
        ("tags", ["two"]), ("encounter_count", 2),
    ):
        changed = {**base, field: value}
        assert key(changed) == original, field


def _collect_three_clusters(make_cfg, cache_status):
    from mem0_adapter import ledger
    from mem0_adapter.dream import collector
    from mem0_adapter.provenance import Registry

    cfg = make_cfg(config_json={"dream": {
        "tight_cosine_threshold": 0.99,
        "theme_cosine_threshold": 1.0,
        "max_clusters_per_run": 1,
        "session_cooldown_seconds": 1,
    }})
    qdrant = FakeQdrantRest()
    registry = Registry(Path(cfg.data_dir) / "provenance.db")
    vectors = {
        "a": [1.0, 0.0], "b": [1.0, 0.0],
        "c": [0.0, 1.0], "d": [0.0, 1.0],
        "e": [-1.0, 0.0], "f": [-1.0, 0.0],
    }
    for index, memory_id in enumerate(vectors, 1):
        stamp = f"2026-01-{index:02d}T00:00:00Z"
        qdrant.add_point(memory_id, {
            "user_id": cfg.user_id, "data": memory_id, "hash": memory_id,
            "updated_at": stamp, "rev": 1,
        }, vectors[memory_id])
        session_id = f"session-{memory_id}"
        seed_session_row(registry, cfg.machine_id, session_id)
        registry.link_memory(memory_id, cfg.machine_id, session_id, event_range=(0, 0), text_hash=memory_id)
        registry.con.execute("UPDATE sessions SET updated_at='2025-01-01T00:00:00Z' WHERE session_id=?", (session_id,))
        registry.con.execute(
            "UPDATE memories SET created_at=?,updated_at=? WHERE memory_id=?", (stamp, stamp, memory_id),
        )
    registry.con.commit()
    led = ledger.open_ledger(cfg)
    try:
        first = collector.collect(
            cfg, qdrant=qdrant, led=led, registries=[registry],
            run_started_at="2026-02-01T00:00:00Z",
        )
        newest = first.clusters[0]
        key = first.cluster_keys[tuple(newest)]
        led.con.execute(
            "INSERT INTO dream_cluster_cache(user_id,cluster_key,status,member_count,run_id,evaluated_at) "
            "VALUES(?,?,?,2,'old','2026-01-01')",
            (cfg.user_id, key, cache_status),
        )
        led.con.commit()
        second = collector.collect(
            cfg, qdrant=qdrant, led=led, registries=[registry],
            run_started_at="2026-02-01T00:00:00Z",
        )
        return second
    finally:
        led.close()
        registry.close()


@pytest.mark.parametrize("status", ["CLEAN", "PROCESSED"])
def test_cache_before_selection_skips_both_statuses(make_cfg, status):
    snapshot = _collect_three_clusters(make_cfg, status)
    assert snapshot.clean_clusters == [["e", "f"]]
    assert snapshot.cached_cluster_count == 1
    assert snapshot.clusters == [["c", "d"]]
    assert snapshot.deferred_clusters == [["a", "b"]]
    assert snapshot.evaluated_clusters == snapshot.clusters
    assert len(snapshot.cluster_keys) == 3


def test_deferred_cluster_does_not_pin_watermark_or_strip_verification(make_cfg):
    from mem0_adapter import ledger
    from mem0_adapter.dream import collector
    from mem0_adapter.provenance import Registry

    cfg = make_cfg(config_json={"dream": {
        "tight_cosine_threshold": 0.99,
        "theme_cosine_threshold": 1.0,
        "session_cooldown_seconds": 1,
    }})
    qdrant = FakeQdrantRest()
    registry = Registry(Path(cfg.data_dir) / "provenance.db")
    for index, memory_id in enumerate(("a", "b", "c", "d"), 1):
        vector = [1.0, 0.0] if index <= 2 else [0.0, 1.0]
        stamp = f"2026-01-{index:02d}T00:00:00Z"
        qdrant.add_point(memory_id, {
            "user_id": cfg.user_id, "data": memory_id, "hash": memory_id,
            "updated_at": stamp, "rev": 1,
        }, vector)
        session_id = f"session-{memory_id}"
        seed_session_row(registry, cfg.machine_id, session_id)
        registry.link_memory(memory_id, cfg.machine_id, session_id, event_range=(0, 0), text_hash=memory_id)
        registry.con.execute("UPDATE sessions SET updated_at='2025-01-01T00:00:00Z' WHERE session_id=?", (session_id,))
        registry.con.execute(
            "UPDATE memories SET created_at=?,updated_at=? WHERE memory_id=?", (stamp, stamp, memory_id),
        )
    registry.con.commit()
    led = ledger.open_ledger(cfg)
    try:
        snapshot = collector.collect(
            cfg, qdrant=qdrant, led=led, registries=[registry],
            run_started_at="2026-02-01T00:00:00Z", limit_clusters=1,
        )
        assert len(snapshot.clusters) == 1
        assert len(snapshot.deferred_clusters) == 1
        assert snapshot.deferred_min_at is None
        assert set(snapshot.verification_queue) == {"a", "b", "c", "d"}
        assert len(snapshot.cluster_keys) == 2
    finally:
        led.close()
        registry.close()


def test_cluster_splitting_reuses_similarities_instead_of_recomputing_degrees(make_cfg, monkeypatch):
    from mem0_adapter.dream import collector

    vectors = {f"m{index:03d}": [1.0, 0.0] for index in range(80)}
    snapshot = _snapshot(vectors)
    cfg = make_cfg(config_json={"dream": {
        "tight_cosine_threshold": 0.99,
        "theme_cosine_threshold": 1.0,
        "max_cluster_size": 8,
        "max_cluster_prompt_tokens": 100000,
    }})
    calls = {"count": 0}
    original = collector._cosine

    def counting(left, right):
        calls["count"] += 1
        return original(left, right)

    monkeypatch.setattr(collector, "_cosine", counting)
    clusters = collector._cluster(snapshot, cfg)
    assert len(clusters) == 10
    assert all(len(cluster) == 8 for cluster in clusters)
    assert sorted(memory_id for cluster in clusters for memory_id in cluster) == sorted(vectors)
    assert calls["count"] <= 8000
