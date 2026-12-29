"""Focused DRM-COST-35..38 budget and structured-LLM accounting tests."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest
from pydantic import BaseModel

ROOT = Path(__file__).resolve().parents[2]
for _p in (ROOT / "adapter", ROOT / "adapter" / "core"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))


class Output(BaseModel):
    value: str


def _cfg(make_cfg, **dream):
    return make_cfg(config_json={
        "llm_smart": {
            "provider": "openai",
            "base_url": "http://127.0.0.1:3030/v1",
            "temperature": 0.1,
        },
        "dream": dream,
    })


def _structured(make_cfg, sender, **dream):
    from mem0_adapter.dream import llm

    cfg = _cfg(make_cfg, **dream)
    budget = llm.TokenBudget(cfg)
    return llm.StructuredLLM(cfg, "smart", budget, sender=sender), budget


def test_cost_35_output_gate_preserves_default_and_positive_cap(make_cfg):
    from mem0_adapter.dream.llm import TokenBudget

    cfg = _cfg(make_cfg, max_output_tokens_per_run=1000)
    budget = TokenBudget(cfg)
    budget.used["output"] = 899
    assert budget.allow(0) is True
    assert budget.allow(0, max_output_tokens=101) is True
    assert budget.allow(0, max_output_tokens=102) is False
    assert budget.allow(0, max_output_tokens=0) is True
    assert budget.allow(0, max_output_tokens=-1) is True
    budget.used["output"] = 900
    assert budget.allow(0) is False


def test_cost_36_tier_counters_follow_all_reservation_settlements(make_cfg):
    from mem0_adapter.dream.llm import TokenBudget

    budget = TokenBudget(_cfg(make_cfg))
    assert budget.tier_used == {
        "fast": {"input": 0, "output": 0},
        "smart": {"input": 0, "output": 0},
    }
    fast = budget.reserve("fast", input_chars=400)
    smart = budget.reserve("smart", input_chars=800)
    assert budget.tier_used["fast"]["input"] == 100
    assert budget.tier_used["smart"]["input"] == 200
    budget.resize(fast, input_chars=800)
    assert budget.tier_used["fast"]["input"] == 200
    budget.release(fast, input_tokens=150, output_tokens=25)
    budget.release(smart, success=False)
    assert budget.tier_used == {
        "fast": {"input": 150, "output": 25},
        "smart": {"input": 0, "output": 0},
    }
    budget.charge_usage("smart", input_tokens=70, output_tokens=9)
    assert budget.tier_used["smart"] == {"input": 70, "output": 9}
    assert budget.used == {"input": 220, "output": 34, "smart_input": 70}
    assert budget.retries == 0
    assert budget.output_cap_violations == 0


def test_cost_37_validation_retry_charges_actual_usage_and_tracks_last_attempt(make_cfg):
    attempts = []

    def sender(endpoint, rung, request, schema):
        attempts.append(request)
        structured._last_usage = (
            {"prompt_tokens": 100, "completion_tokens": 50}
            if len(attempts) == 1
            else {"prompt_tokens": 110, "completion_tokens": 20}
        )
        return {"value": 1} if len(attempts) == 1 else {"value": "ok"}

    structured, budget = _structured(make_cfg, sender)
    result, _ = structured.call(
        Output, system="system", user="user", max_output_tokens=123,
    )
    assert result.value == "ok"
    assert len(attempts) == 2
    assert budget.retries == 1
    assert budget.used == {"input": 210, "output": 70, "smart_input": 210}
    assert budget.tier_used["smart"] == {"input": 210, "output": 70}
    assert budget.tier_used["fast"] == {"input": 0, "output": 0}
    assert budget.reserved == {}
    assert structured.last_usage == {"prompt_tokens": 110, "completion_tokens": 20}
    assert structured.last_input_tokens == 110
    assert structured.last_output_tokens == 20
    assert structured.last_requested_max_output == 123


def test_cost_37_failed_attempt_without_usage_rolls_back_reservation(make_cfg):
    attempts = []

    def sender(endpoint, rung, request, schema):
        attempts.append(request)
        structured._last_usage = {}
        return {"value": 1} if len(attempts) == 1 else {"value": "ok"}

    structured, budget = _structured(make_cfg, sender)
    structured.call(Output, system="system", user="user")
    assert len(attempts) == 2
    assert budget.retries == 1
    assert budget.used["output"] == len('{"value": "ok"}') // 4
    assert budget.reserved == {}
    assert structured.last_usage == {}
    assert structured.last_input_tokens == 0
    assert structured.last_output_tokens == 0


def test_cost_38_rung_and_temperature_retries_increment_retry_counter(make_cfg):
    attempts = []

    def sender(endpoint, rung, request, schema):
        attempts.append((rung, request))
        structured._last_usage = {"input_tokens": 10, "output_tokens": 2}
        if len(attempts) == 1:
            raise RuntimeError("tool_choice is not supported")
        if "temperature" in request:
            from mem0_adapter.dream import llm

            message = "temperature is deprecated for this model"
            raise llm.ProviderError(
                message, reason="llm-config", params=llm._rejected_params(message),
            )
        return {"value": "ok"}

    structured, budget = _structured(make_cfg, sender)
    result, _ = structured.call(Output, system="system", user="user")
    assert result.value == "ok"
    assert [rung for rung, _ in attempts] == ["tool_forced", "tool_auto", "tool_auto"]
    assert "temperature" in attempts[1][1]
    assert "temperature" not in attempts[2][1]
    assert budget.retries == 2
    assert budget.used == {"input": 30, "output": 6, "smart_input": 30}
    assert budget.tier_used["smart"] == {"input": 30, "output": 6}
    assert budget.reserved == {}


def test_cost_38_last_usage_is_reset_for_each_public_call(make_cfg):
    usages = iter((
        {"prompt_tokens": 11, "completion_tokens": 3},
        {"inputTokens": 12, "outputTokens": 4},
    ))

    def sender(endpoint, rung, request, schema):
        structured._last_usage = next(usages)
        return {"value": "ok"}

    structured, _ = _structured(make_cfg, sender)
    structured.call(Output, system="system", user="user", max_output_tokens=50)
    assert structured.last_input_tokens == 11
    assert structured.last_output_tokens == 3
    structured.call(Output, system="system", user="user")
    assert structured.last_usage == {"inputTokens": 12, "outputTokens": 4}
    assert structured.last_input_tokens == 12
    assert structured.last_output_tokens == 4
    assert structured.last_requested_max_output == structured.endpoint.max_tokens


@pytest.mark.parametrize("content", ["not json", '{"value":'])
def test_cost_37_provider_parse_failure_charges_usage(make_cfg, monkeypatch, content):
    from mem0_adapter.dream import llm

    cfg = _cfg(make_cfg)
    budget = llm.TokenBudget(cfg)
    structured = llm.StructuredLLM(cfg, "smart", budget)
    monkeypatch.setattr(llm, "_http_json", lambda *args, **kwargs: {
        "choices": [{"message": {"content": content}}],
        "usage": {"prompt_tokens": 100, "completion_tokens": 50},
    })
    with pytest.raises(llm.StructuredOutputError):
        structured.call(Output, system="system", user="user")
    assert budget.used == {"input": 100, "output": 50, "smart_input": 100}
    assert structured.last_input_tokens == 100
    assert structured.last_output_tokens == 50


def test_cost_19_structured_llm_sends_requested_max_tokens(make_cfg):
    seen = {}

    def sender(endpoint, rung, request, schema):
        seen.update(request)
        return {"value": "ok"}

    structured, _ = _structured(make_cfg, sender)
    structured.call(Output, system="system", user="user", max_output_tokens=1400)
    assert seen["max_tokens"] == 1400
    assert structured.last_requested_max_output == 1400


def test_cost_38_failed_non_retry_attempt_charges_available_usage(make_cfg):
    def sender(endpoint, rung, request, schema):
        structured._last_usage = {"prompt_tokens": 17, "completion_tokens": 5}
        raise RuntimeError("provider failed")

    structured, budget = _structured(make_cfg, sender)
    with pytest.raises(Exception):
        structured.call(Output, system="system", user="user")
    assert budget.used == {"input": 17, "output": 5, "smart_input": 17}
    assert budget.tier_used["smart"] == {"input": 17, "output": 5}
    assert budget.retries == 0
    assert budget.reserved == {}
    assert structured.last_input_tokens == 17
    assert structured.last_output_tokens == 5
