"""TC-DRM-06 .. TC-DRM-13, TC-DRM-16 and DRM-0.11 tests (DESIGN-DREAM-003 §7.4-7.6, §16.2).

The reinforce pass runs in capture after provenance linking and cursor advance and
immediately before the legacy dedupe post-pass. TC-DRM-06..13 drive the real
capture_session with FakeMemory + FakeQdrantRest + FakeSearcher; direct run_pass
tests pin the revalidation and conflict-guard edges.
"""
from __future__ import annotations

import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from conftest import FakeMemory, FakeQdrantRest, FakeSearcher, iso, md5, now_utc, utc_iso

ROOT = Path(__file__).resolve().parents[2]
for _p in (ROOT / "adapter", ROOT / "adapter" / "core"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

REQUIRED_REINFORCE_KEYS = (
    "enabled", "cosine", "scope", "max_candidates", "recall_observed",
    "lock_timeout_seconds",
)


# ---------------------------------------------------------------- DRM-2.3 reinforce config + TC-DRM-16 warning


def test_drm_2_3_reinforce_block_defaults_and_development_enabled_false(make_cfg):
    """DRM-2.3: reinforce block exists; enabled defaults to false during Phase 1A development."""
    cfg = make_cfg()
    assert set(cfg.reinforce) == set(REQUIRED_REINFORCE_KEYS)
    assert cfg.reinforce["enabled"] is False
    assert cfg.reinforce["cosine"] == 0.90
    assert cfg.reinforce["scope"] == "user"
    assert cfg.reinforce["max_candidates"] == 10
    assert cfg.reinforce["recall_observed"] is True
    assert cfg.reinforce["lock_timeout_seconds"] == 10


@pytest.mark.parametrize("overrides", [
    {"scope": "project"},
    {"scope": "user"},
    {"cosine": 0.0},
    {"cosine": 1.0},
    {"enabled": True},
    {"recall_observed": False},
    {"max_candidates": 1},
    {"lock_timeout_seconds": 1},
])
def test_drm_2_3_reinforce_valid_values_load(make_cfg, overrides):
    """DRM-2.3/§6.2: valid reinforce values load without ConfigError."""
    cfg = make_cfg(config_json={"reinforce": overrides})
    for key, value in overrides.items():
        assert cfg.reinforce[key] == value


@pytest.mark.parametrize("overrides", [
    {"scope": "team"},
    {"scope": ""},
    {"cosine": -0.01},
    {"cosine": 1.01},
    {"cosine": "high"},
    {"cosine": True},
    {"max_candidates": 0},
    {"max_candidates": -1},
    {"max_candidates": "ten"},
    {"max_candidates": True},
    {"lock_timeout_seconds": 0},
    {"lock_timeout_seconds": -5},
    {"enabled": "yes"},
    {"recall_observed": 1},
])
def test_drm_2_3_reinforce_invalid_values_raise_config_error(make_cfg, overrides):
    """§6.2 rule 3: scope enum, cosine [0,1], positive ints, booleans are enforced."""
    from mem0_adapter.config import ConfigError

    with pytest.raises(ConfigError):
        make_cfg(config_json={"reinforce": overrides})


def test_tc_drm_16_config_warns_when_reinforce_enabled_and_dedupe_merge_band(make_cfg):
    """TC-DRM-16 (DRM-2.14): reinforce.enabled=true + dedupe=85 loads with a warning, not an error."""
    cfg = make_cfg(config_json={"dedupe": 85, "reinforce": {"enabled": True}})
    assert cfg.dedupe == 85
    assert cfg.reinforce["enabled"] is True
    matched = [w for w in cfg.warnings
               if "reinforce" in w.lower() and "dedupe" in w.lower()]
    assert matched, f"expected a warning naming reinforce and dedupe; got {cfg.warnings!r}"


@pytest.mark.parametrize("dedupe,expect_warning", [
    (80, True),   # merge band starts at 80
    (85, True),
    (100, True),
    (79, False),  # scan band only: no hard delete
    (40, False),
    (0, False),
])
def test_drm_2_14_warning_boundary_at_merge_band(make_cfg, dedupe, expect_warning):
    """DRM-2.14: the warning fires exactly when reinforce.enabled and dedupe >= 80."""
    cfg = make_cfg(config_json={"dedupe": dedupe, "reinforce": {"enabled": True}})
    matched = [w for w in cfg.warnings
               if "reinforce" in w.lower() and "dedupe" in w.lower()]
    assert bool(matched) is expect_warning, cfg.warnings


def test_drm_2_14_no_warning_when_reinforce_disabled(make_cfg):
    """DRM-2.14: dedupe >= 80 without reinforce enabled loads with no warning."""
    cfg = make_cfg(config_json={"dedupe": 85, "reinforce": {"enabled": False}})
    assert not [w for w in cfg.warnings
                if "reinforce" in w.lower() and "dedupe" in w.lower()]
