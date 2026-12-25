"""Latency budgets for Phase 1A orientation and automatic recall (TC-DRM-19, TC-DRM-22).

- TC-DRM-19 (DRM-6.2): reading the orientation index and rendering the first-prompt
  block takes < 5 ms (p95).
- TC-DRM-22 (DRM-7.4/7.6): the Turn 2+ automatic recall skip path when the warm bridge
  is down returns within < 5 ms (p95) without constructing a cold Searcher.

Both measures are in-process handler costs (interpreter startup is excluded), matching
the style of `tests/perf/test_perf.py`.
"""
from __future__ import annotations

import json
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
for p in (ROOT / "adapter", ROOT / "adapter" / "core"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from mem0_adapter.config import load_config


def _p95(samples_ms: list[float]) -> float:
    s = sorted(samples_ms)
    return s[max(0, int(len(s) * 0.95) - 1)]


def _iso(offset_minutes: int) -> str:
    return (datetime.now(timezone.utc)
            - timedelta(minutes=offset_minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _perf_cfg(tmp_path, name: str, config_json: dict | None = None):
    data_dir = tmp_path / name
    data_dir.mkdir(parents=True, exist_ok=True)
    if config_json is not None:
        (data_dir / "config.json").write_text(json.dumps(config_json), encoding="utf-8")
    return load_config(data_dir=data_dir, env={"MEM0_USER_ID": "perf-user"})


def _sample_index(cfg) -> dict:
    projects = []
    for i in range(5):
        projects.append({
            "project_id": f"proj-{i}",
            "display_name": f"mem0-companion-{i}",
            "workspace_path": f"C:/git/mem0-{i}",
            "summary": f"Project summary {i} covering the adapter, hooks and tests " + "x" * 60,
            "last_active_at": _iso(i * 60),
            "memory_count": 12 + i,
        })
    topics = []
    for i in range(8):
        topics.append({
            "tag": f"tag{i}",
            "topic": f"topic {i} description",
            "count": 10 - i,
            "last_seen_at": _iso(i * 30),
        })
    return {
        "schema_version": 2,
        "user_id": cfg.user_id,
        "generated_at": _iso(0),
        "generator": "test",
        "user_profile": [
            "Senior engineer working on the mem0 companion adapter",
            "Prefers concise answers with file links",
            "Uses Windows and PowerShell",
        ],
        "standing_constraints": [f"Standing constraint number {i}" for i in range(10)],
        "active_projects": projects,
        "topic_map": topics,
        "open_questions": [],
        "source_stats": {"sessions": 20, "memories": 42},
    }


@pytest.mark.perf
def test_tc_drm_19_orientation_read_and_render_under_5ms_p95(tmp_path):
    """TC-DRM-19: orientation.load_index + build_block p95 < 5 ms."""
    from mem0_adapter import orientation

    cfg = _perf_cfg(tmp_path, "data-orient")
    path = Path(orientation.index_path(cfg))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(_sample_index(cfg)), encoding="utf-8")

    for _ in range(5):
        idx = orientation.load_index(cfg)
        assert idx is not None
        assert orientation.build_block(cfg, idx, compact=False)

    samples: list[float] = []
    for _ in range(200):
        start = time.perf_counter()
        idx = orientation.load_index(cfg)
        lines = orientation.build_block(cfg, idx, compact=False)
        samples.append((time.perf_counter() - start) * 1000.0)
        assert lines
    p95 = _p95(samples)
    assert p95 < 5.0, f"orientation read+render p95 {p95:.2f} ms exceeds 5 ms"


@pytest.mark.perf
def test_tc_drm_22_bridge_down_auto_recall_skip_path_under_5ms_p95(tmp_path, monkeypatch):
    """TC-DRM-22: bridge_only auto recall with the bridge down p95 < 5 ms, no Searcher."""
    from mem0_adapter import bridge, local_swap

    cfg = _perf_cfg(tmp_path, "data-auto", {
        "warm_bridge": True,
        "bridge_spawn_wait_seconds": 0,
        "bridge_search_timeout_ms": 1500,
        "dream": {"orientation_enabled": False},
        "recall_mid_session": {
            "enabled": True, "min_prompt_chars": 25, "min_dense_cosine": 0.78,
            "top_k": 3, "max_chars": 1800, "bridge_timeout_ms": 120,
            "max_injections_per_session": 8,
        },
    })
    monkeypatch.setattr(bridge, "bridge_alive_fast", lambda c: False)
    monkeypatch.setattr(bridge, "spawn_bridge_async", lambda c: True)
    monkeypatch.setattr(local_swap, "searcher",
                        lambda c=None: (_ for _ in ()).throw(AssertionError("cold Searcher built")))

    repo = type("Repo", (), {"project_id": "projX", "identity": "perf-identity"})()
    prompt = "Please explain why the production deployment is failing right now"

    for _ in range(5):
        res = local_swap.local_search_memories(
            None, repo, None, prompt, cfg=cfg, top_k=3, operation="auto-recall",
            retrieval="bridge_only", bridge_timeout=0.12, min_semantic=0.78)
        assert list(res.memories) == []

    samples: list[float] = []
    for _ in range(200):
        start = time.perf_counter()
        res = local_swap.local_search_memories(
            None, repo, None, prompt, cfg=cfg, top_k=3, operation="auto-recall",
            retrieval="bridge_only", bridge_timeout=0.12, min_semantic=0.78)
        samples.append((time.perf_counter() - start) * 1000.0)
        assert list(res.memories) == []
    p95 = _p95(samples)
    assert p95 < 5.0, f"auto recall skip path p95 {p95:.2f} ms exceeds 5 ms"
