"""Dual-tier endpoint resolution and structured-output ladder."""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Callable

from mem0_adapter import llm_provider


@dataclass
class Endpoint:
    tier: str
    provider: str
    base_url: str
    model: str
    key: str
    timeout_s: float
    max_retries: int
    max_tokens: int
    temperature: float | None
    reasoning: bool
    aws_region: str
    aws_profile: str
    structured_mode: str


class StructuredOutputError(RuntimeError):
    pass


class TokenBudget:
    def __init__(self, cfg):
        self.cfg = cfg
        dream = getattr(cfg, "dream", {}) or {}
        self.limits = {
            "input": int(dream.get("max_input_tokens_per_run", 60000)),
            "output": int(dream.get("max_output_tokens_per_run", 15000)),
            "smart_input": int(dream.get("max_smart_input_tokens_per_run", 40000)),
        }
        self.used = {"input": 0, "output": 0, "smart_input": 0}

    def allow(self, input_chars: int) -> bool:
        estimated = max(0, int(input_chars)) // 4
        return all(self.used[key] + estimated <= limit * 0.9 for key, limit in self.limits.items())

    def charge(self, tier: str, *, input_chars: int = 0, output_chars: int = 0) -> None:
        self.used["input"] += max(0, int(input_chars)) // 4
        self.used["output"] += max(0, int(output_chars)) // 4
        if tier == "smart":
            self.used["smart_input"] += max(0, int(input_chars)) // 4


def tier_for_stage(stage: str) -> str | None:
    if stage in ("2B", "7A"):
        return "fast"
    if stage in ("2C", "3", "4", "5", "6", "7B", "7C"):
        return "smart"
    return None


def _loopback(url: str) -> bool:
    from urllib.parse import urlparse

    return urlparse(url).hostname in ("127.0.0.1", "localhost", "::1")


def resolve_endpoint(cfg, tier: str) -> Endpoint:
    view = llm_provider.section_view(cfg, "llm" if tier == "fast" else "llm_smart")
    provider = llm_provider.select_provider(view)
    section = view.llm
    base_url = str(section.get("base_url") or "")
    model = str(section.get("model") or "")
    if provider == "stack":
        stack_provider, stack_url, stack_model = llm_provider.stack_endpoint_info(view)
        if stack_provider not in ("openai", "anthropic") or not stack_url:
            raise llm_provider.LLMProviderError(
                "stack LLM has no standalone endpoint; set llm_smart.base_url (or llm.base_url)",
                reason="llm-config",
            )
        provider, base_url, model = stack_provider, stack_url, model or stack_model
    if provider in ("openai", "anthropic"):
        if not base_url:
            # Keep the SDK's vendor-default origin implicit; the egress check below
            # treats an empty URL for these providers as a cloud origin.
            base_url = ""
        else:
            base_url = llm_provider.normalize_base_url(base_url, provider)
        if (not base_url or not _loopback(base_url)) and not section.get("allow_cloud_egress"):
            raise llm_provider.LLMProviderError("cloud egress is disabled", reason="llm-config")
        key = llm_provider.resolve_key(view) or llm_provider.KEY_SENTINEL
    elif provider == "aws_bedrock":
        if not section.get("allow_cloud_egress"):
            raise llm_provider.LLMProviderError("Bedrock requires cloud egress", reason="llm-config")
        key = ""
    else:
        raise llm_provider.LLMProviderError(f"unsupported provider {provider}", reason="llm-config")
    return Endpoint(
        tier=tier, provider=provider, base_url=base_url, model=model, key=key,
        timeout_s=float(section.get("timeout_ms") or 60000) / 1000.0,
        max_retries=int(section.get("max_retries") or 0),
        max_tokens=int(section.get("max_tokens") or 2048),
        temperature=section.get("temperature"), reasoning=bool(section.get("reasoning")),
        aws_region=str(section.get("aws_region") or ""),
        aws_profile=str(section.get("aws_profile") or ""),
        structured_mode=str(section.get("structured_mode") or "auto"),
    )


def _inline_refs(schema: dict) -> dict:
    return schema


def _extract_json(text: str) -> dict:
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end < start:
        raise StructuredOutputError("no JSON object in LLM response")
    return json.loads(text[start:end + 1])


class StructuredLLM:
    def __init__(self, cfg, tier: str, budget: TokenBudget, *, sender: Callable | None = None):
        self.cfg = cfg
        self.tier = tier
        self.budget = budget
        self.endpoint = resolve_endpoint(cfg, tier)
        self.sender = sender
        self.current_rung = "tool_auto" if self.endpoint.reasoning else "tool_forced"

    def call(self, model_cls, *, system: str, user: str, max_output_tokens: int | None = None):
        schema = _inline_refs(model_cls.model_json_schema())
        name = model_cls.__name__
        messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]
        if self.endpoint.reasoning:
            messages[0]["content"] += " Respond only by calling the tool."
        while True:
            rung = self.current_rung
            request = {"messages": messages, "schema": schema, "rung": rung}
            if rung in ("tool_forced", "tool_auto"):
                request["tools"] = [{"type": "function", "function": {"name": name, "parameters": schema}}]
                if rung == "tool_forced":
                    request["tool_choice"] = {"type": "function", "function": {"name": name}}
            elif rung == "json_schema" and self.endpoint.provider == "openai":
                request["response_format"] = {"type": "json_schema", "json_schema": {"name": name, "schema": schema, "strict": False}}
            else:
                request["response_format"] = {"type": "json_object"}
            if not self.endpoint.reasoning:
                request["temperature"] = self.endpoint.temperature
                request["max_tokens"] = max_output_tokens or self.endpoint.max_tokens
            else:
                request["max_completion_tokens"] = max_output_tokens or self.endpoint.max_tokens
            try:
                raw = self.sender(self.endpoint, rung, request, schema) if self.sender else self._send(request)
                parsed = model_cls.model_validate(raw)
                return parsed, raw
            except Exception as exc:
                text = str(exc).lower()
                if any(word in text for word in ("tool", "tool_choice", "function", "response_format", "json_schema")):
                    rungs = ["tool_forced", "tool_auto", "json_schema", "json_object"]
                    if self.endpoint.reasoning:
                        rungs = ["tool_auto", "json_schema", "json_object"]
                    if self.endpoint.provider != "openai":
                        rungs = [rung for rung in rungs if rung != "json_schema"]
                    if rung in rungs and rungs.index(rung) + 1 < len(rungs):
                        self.current_rung = rungs[rungs.index(rung) + 1]
                        continue
                if "validation" in type(exc).__name__.lower():
                    messages[-1]["content"] += "\nValidation error: " + str(exc)
                    continue
                raise StructuredOutputError(str(exc)) from exc

    def _send(self, request: dict) -> dict:
        raise llm_provider.LLMProviderError("no LLM transport configured", reason="llm-unreachable")


__all__ = [
    "Endpoint", "StructuredLLM", "StructuredOutputError", "TokenBudget",
    "resolve_endpoint", "tier_for_stage",
]
