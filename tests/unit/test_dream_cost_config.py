"""Focused tests for Dream token-cost configuration guardrails."""
from __future__ import annotations

import json

import pytest

from mem0_adapter import config


STAGE_OUTPUT_DEFAULTS = {
    "2B.transcript": 800,
    "2B.recall": 400,
    "2B.triage": 800,
    "2C.reask": 800,
    "3.consolidate": 1000,
    "4.reflect": 1600,
    "5.synthesis": 1000,
    "5.refresh": 1000,
    "6.procedure": 1400,
    "7A.categories": 800,
    "7B.orientation": 1200,
}


def _config(tmp_path, dream=None):
    tmp_path.mkdir(parents=True, exist_ok=True)
    if dream is not None:
        (tmp_path / "config.json").write_text(
            json.dumps({"dream": dream}), encoding="utf-8"
        )
    return config.load_config(data_dir=tmp_path, env={})


def test_cost_42_new_dream_defaults(tmp_path):
    cfg = _config(tmp_path)
    expected = {
        "max_cluster_prompt_tokens": 8000,
        "stage_output_tokens": STAGE_OUTPUT_DEFAULTS,
        "max_synthesis_calls_per_run": 10,
        "max_procedure_calls_per_run": 10,
    }
    assert {key: cfg.dream[key] for key in expected} == expected


def test_cost_42_stage_output_tokens_partial_override(tmp_path):
    cfg = _config(tmp_path, {"stage_output_tokens": {"4.reflect": 321}})
    assert cfg.dream["stage_output_tokens"]["4.reflect"] == 321
    assert cfg.dream["stage_output_tokens"]["2B.transcript"] == 800


@pytest.mark.parametrize(
    "key",
    (
        "max_cluster_prompt_tokens",
        "max_synthesis_calls_per_run",
        "max_procedure_calls_per_run",
    ),
)
@pytest.mark.parametrize("value", (0, -1, True, 1.5, "10"))
def test_cost_43_new_integer_keys_are_positive_integers(tmp_path, key, value):
    with pytest.raises(config.ConfigError):
        _config(tmp_path, {key: value})


@pytest.mark.parametrize(
    "caps",
    (
        [],
        {"": 100},
        {"4.reflect": 0},
        {"4.reflect": -1},
        {"4.reflect": True},
        {"4.reflect": 1.5},
        {"4.reflect": "1600"},
    ),
)
def test_cost_43_stage_output_tokens_validation(tmp_path, caps):
    with pytest.raises(config.ConfigError):
        _config(tmp_path, {"stage_output_tokens": caps})


def test_cost_44_design_defaults_have_no_warnings(tmp_path):
    assert config.dream_config_warnings(_config(tmp_path)) == []


@pytest.mark.parametrize(
    "key,limit",
    (
        ("max_input_tokens_per_run", 600000),
        ("max_output_tokens_per_run", 150000),
        ("max_smart_input_tokens_per_run", 400000),
        ("max_clusters_per_run", 100),
        ("max_verifications_per_run", 200),
        ("slice_tail_chars", 12000),
        ("slice_claim_max_chars", 24000),
    ),
)
def test_cost_44_warnings_only_above_thresholds(tmp_path, key, limit):
    assert config.dream_config_warnings(_config(tmp_path, {key: limit})) == []
    warnings = config.dream_config_warnings(
        _config(tmp_path / "above", {key: limit + 1})
    )
    assert len(warnings) == 1
    assert key in warnings[0]


def test_cost_44_warnings_are_non_fatal_and_complete(tmp_path):
    cfg = _config(
        tmp_path,
        {
            "max_input_tokens_per_run": 600001,
            "max_output_tokens_per_run": 150001,
            "max_smart_input_tokens_per_run": 400001,
            "max_clusters_per_run": 101,
            "max_verifications_per_run": 201,
            "slice_tail_chars": 12001,
            "slice_claim_max_chars": 24001,
        },
    )
    warnings = config.dream_config_warnings(cfg)
    assert len(warnings) == 7
    assert all(isinstance(warning, str) for warning in warnings)
