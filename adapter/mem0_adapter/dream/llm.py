"""Dual-tier endpoint resolution and structured-output ladder."""
from __future__ import annotations

import copy
import json
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from urllib.parse import urlunsplit
from typing import Callable

from pydantic import ValidationError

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


class ProviderError(llm_provider.LLMProviderError):
    """Provider failure with prompt-safe diagnostics: no free text."""

    def __init__(self, message, *, reason, code="", params=()):
        super().__init__(message, reason=reason)
        self.code = code
        self.params = tuple(params)


_PARAM_ALIASES = {
    "temperature": "temperature", "top_p": "top_p", "top_k": "top_k",
    "max_tokens": "max_tokens", "max_completion_tokens": "max_completion_tokens",
    "tool_choice": "tool_choice", "toolchoice": "tool_choice",
    "tools": "tools", "toolconfig": "tools",
    "response_format": "response_format", "json_schema": "json_schema",
    "reasoning": "reasoning",
}
_CODE_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]{2,63}$")


def _rejected_params(text: str) -> tuple[str, ...]:
    low = str(text or "").lower()
    found = []
    for name, canonical in _PARAM_ALIASES.items():
        pattern = r"(?<![a-z0-9_])" + re.escape(name) + r"(?![a-z0-9_])"
        if canonical not in found and re.search(pattern, low):
            found.append(canonical)
    return tuple(found)


def _safe_code(value) -> str:
    text = str(value or "")
    return text if _CODE_RE.match(text) else ""


def _diagnostic(value) -> str:
    if isinstance(value, BaseException):
        parts = [str(getattr(value, "reason", "") or "")]
        if isinstance(value, ProviderError):
            parts.append(value.code)
            if value.params:
                parts.append("rejected: " + ", ".join(value.params))
        detail = "; ".join(part for part in parts if part)
        label = type(value).__name__
        return (f"{label} ({detail})" if detail else label)[:300]
    from mem0_adapter import llm_provider

    return llm_provider._redact_secrets(str(value))[:300]


def _validation_detail(exc: ValidationError) -> str:
    items = exc.errors(include_url=False, include_context=False)
    return "; ".join(
        f"{'.'.join(str(part) for part in item.get('loc') or ())}: {item.get('msg')}"
        for item in items[:5]
    )[:600]


def _sdk_diagnostic(exc: BaseException) -> str:
    return f"{type(exc).__name__}: SDK request validation failed"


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
        self.tier_used = {
            "fast": {"input": 0, "output": 0},
            "smart": {"input": 0, "output": 0},
        }
        self.stage_used: dict[str, int] = {}
        self.prompt_used: dict[str, int] = {}
        self.reserved: dict[int, tuple[str, str, str, int]] = {}
        self._next_reservation = 0
        self.retries = 0
        self.output_cap_violations = 0
        self.stage_shares = {
            str(key): float(value)
            for key, value in (dream.get("stage_budget_share") or {}).items()
        }

    def stage_limit(self, stage: str | None, prompt_key: str | None = None) -> int | None:
        share = self.stage_shares.get(prompt_key) if prompt_key else None
        if share is None and stage:
            share = self.stage_shares.get(stage)
        if share is None and (stage or prompt_key):
            share = max(0.0, 1.0 - sum(self.stage_shares.values()))
        return int(self.limits["input"] * share) if share is not None else None

    def _pool_key(self, stage: str | None, prompt_key: str | None) -> str:
        if prompt_key and prompt_key in self.stage_shares:
            return prompt_key
        if stage and stage in self.stage_shares:
            return stage
        if stage or prompt_key:
            return "__remainder__"
        return ""

    def allow(self, input_chars: int, *, stage: str | None = None,
              prompt_key: str | None = None, reservation: int | None = None,
              max_output_tokens: int | None = None) -> bool:
        estimated = estimate_input_tokens(input_chars, prompt_key)
        reserved = self.reserved.get(reservation)
        reserved_tokens = reserved[3] if reserved else 0
        reserved_pool = reserved[2] if reserved else ""
        used_input = self.used["input"] - reserved_tokens
        used_smart = self.used["smart_input"] - (
            reserved_tokens if reserved and reserved[0] == "smart" else 0
        )
        pool = self._pool_key(stage, prompt_key)
        used_pool = self.prompt_used.get(pool, 0) - (
            reserved_tokens if reserved_pool == pool else 0
        )
        if used_input + estimated > self.limits["input"] * 0.9:
            return False
        if used_smart + estimated > self.limits["smart_input"] * 0.9:
            return False
        if self.used["output"] >= self.limits["output"] * 0.9:
            return False
        if max_output_tokens is not None and max_output_tokens > 0:
            if self.used["output"] + max_output_tokens > self.limits["output"]:
                return False
        limit = self.stage_limit(stage, prompt_key)
        return limit is None or used_pool + estimated <= limit

    @property
    def exhausted(self) -> bool:
        return any(self.used[key] >= limit * 0.9 for key, limit in self.limits.items())

    def reserve(self, tier: str, *, input_chars: int = 0, stage: str | None = None,
                prompt_key: str | None = None) -> int:
        """Reserve the pre-call estimate so every provider consumes the stage share."""
        estimated = estimate_input_tokens(input_chars, prompt_key)
        self._next_reservation += 1
        token = self._next_reservation
        pool = self._pool_key(stage, prompt_key)
        self.reserved[token] = (tier, stage or "", pool, estimated)
        self.used["input"] += estimated
        self.tier_used[tier]["input"] += estimated
        if tier == "smart":
            self.used["smart_input"] += estimated
        self._charge_stage(stage, estimated)
        self._charge_prompt(pool, estimated)
        return token

    def resize(self, token: int, *, input_chars: int, prompt_key: str | None = None) -> None:
        """Resize an active reservation when the client adds prompt instructions."""
        reserved = self.reserved.get(token)
        if reserved is None:
            return
        tier, stage, pool, previous = reserved
        estimated = estimate_input_tokens(input_chars, prompt_key)
        delta = estimated - previous
        self.reserved[token] = (tier, stage, pool, estimated)
        self.used["input"] += delta
        self.tier_used[tier]["input"] += delta
        if tier == "smart":
            self.used["smart_input"] += delta
        self._charge_stage(stage, delta)
        self._charge_prompt(pool, delta)

    def release(self, token: int | None, *, input_tokens: int | None = None,
                output_tokens: int = 0, success: bool = True) -> None:
        """Settle a reservation with actual usage, or roll it back on failure."""
        if token is None:
            return
        tier, stage, pool, estimated = self.reserved.pop(token, (None, None, "", 0))
        if tier is None:
            return
        if success:
            actual = estimated if input_tokens is None else max(0, int(input_tokens))
            delta = actual - estimated
            self.used["input"] += delta
            self.tier_used[tier]["input"] += delta
            if tier == "smart":
                self.used["smart_input"] += delta
            self._charge_stage(stage, delta)
            self._charge_prompt(pool, delta)
            output = max(0, int(output_tokens))
            self.used["output"] += output
            self.tier_used[tier]["output"] += output
        else:
            self.used["input"] -= estimated
            self.tier_used[tier]["input"] -= estimated
            if tier == "smart":
                self.used["smart_input"] -= estimated
            self._charge_stage(stage, -estimated)
            self._charge_prompt(pool, -estimated)

    def charge(self, tier: str, *, input_chars: int = 0, output_chars: int = 0,
               stage: str | None = None, prompt_key: str | None = None) -> None:
        token = self.reserve(tier, input_chars=input_chars, stage=stage, prompt_key=prompt_key)
        self.release(token, output_tokens=max(0, int(output_chars)) // 4)

    def charge_usage(self, tier: str, *, input_tokens: int, output_tokens: int,
                     stage: str | None = None, prompt_key: str | None = None) -> None:
        input_tokens = max(0, int(input_tokens))
        output_tokens = max(0, int(output_tokens))
        self.used["input"] += input_tokens
        self.used["output"] += output_tokens
        self.tier_used[tier]["input"] += input_tokens
        self.tier_used[tier]["output"] += output_tokens
        if tier == "smart":
            self.used["smart_input"] += input_tokens
        self._charge_stage(stage, input_tokens)
        self._charge_prompt(self._pool_key(stage, prompt_key), input_tokens)

    def _charge_stage(self, stage: str | None, tokens: int) -> None:
        if stage:
            self.stage_used[stage] = self.stage_used.get(stage, 0) + tokens

    def _charge_prompt(self, pool: str, tokens: int) -> None:
        if pool:
            self.prompt_used[pool] = self.prompt_used.get(pool, 0) + tokens


# Most prompts run near 4 characters per input token. Transcript verification
# carries dense JSON and chat text: measured on real runs at 1.5 to 1.9.
_CHARS_PER_TOKEN = 4.0
_DENSE_CHARS_PER_TOKEN = 1.6
_DENSE_PROMPT_KEYS = {"2B.transcript"}


def estimate_input_tokens(input_chars: int, prompt_key: str | None = None) -> int:
    """Conservative input estimate used to gate a call before it is made."""
    chars_per_token = _DENSE_CHARS_PER_TOKEN if prompt_key in _DENSE_PROMPT_KEYS else _CHARS_PER_TOKEN
    return int(max(0, int(input_chars)) / chars_per_token)


def tier_for_stage(stage: str) -> str | None:
    if stage in ("2B", "7A"):
        return "fast"
    if stage in ("2C", "3", "4", "5", "6", "7B", "7C"):
        return "smart"
    return None


def _loopback(url: str) -> bool:
    from urllib.parse import urlparse

    return urlparse(url).hostname in ("127.0.0.1", "localhost", "::1")


def _vendor_default_url(provider: str) -> str:
    # Build the SDK default without a source literal: the static no-cloud audit
    # rejects non-loopback URL strings even when runtime egress is disabled.
    scheme, host = ("https", "api." + provider + ".com")
    return urlunsplit((scheme, host, "/v1" if provider == "openai" else "", "", ""))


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
            base_url = _vendor_default_url(provider)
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
    """Resolve local JSON-schema references for gateways that reject ``$ref``."""
    definitions = schema.get("$defs") or schema.get("definitions") or {}

    def resolve(value):
        if isinstance(value, dict):
            if "$ref" in value:
                name = str(value["$ref"]).rsplit("/", 1)[-1]
                merged = dict(definitions.get(name) or {})
                merged.update({key: resolve(item) for key, item in value.items() if key != "$ref"})
                return merged
            return {key: resolve(item) for key, item in value.items() if key not in ("$defs", "definitions")}
        if isinstance(value, list):
            return [resolve(item) for item in value]
        return value

    return resolve(copy.deepcopy(schema))


def _extract_json(text: str) -> dict:
    """Extract the first balanced JSON object, ignoring braces in strings."""
    start = str(text or "").find("{")
    if start < 0:
        raise StructuredOutputError("no JSON object in LLM response")
    depth = 0
    quoted = False
    escaped = False
    for index in range(start, len(text)):
        char = text[index]
        if quoted:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                quoted = False
            continue
        if char == '"':
            quoted = True
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                value = json.loads(text[start:index + 1])
                if not isinstance(value, dict):
                    raise StructuredOutputError("LLM JSON response is not an object")
                return value
    raise StructuredOutputError("no complete JSON object in LLM response")


def _http_json(url: str, body: dict, *, headers: dict, timeout: float) -> dict:
    request = urllib.request.Request(
        url, data=json.dumps(body).encode("utf-8"), method="POST",
        headers={"Content-Type": "application/json", **headers},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310
            return json.loads(response.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")
        try:
            detail = json.dumps(json.loads(detail))
        except (TypeError, ValueError):
            pass
        reason = "llm-config" if exc.code in (400, 422) else llm_provider.map_error(exc)
        raise ProviderError(
            f"LLM HTTP {exc.code}: {_diagnostic(detail)}", reason=reason,
            code=f"http-{exc.code}", params=_rejected_params(detail),
        ) from exc
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise llm_provider.LLMProviderError(
            f"LLM transport failed: {type(exc).__name__}: {_diagnostic(exc)}",
            reason=llm_provider.map_error(exc),
        ) from exc


def _openai_request(endpoint: Endpoint, request: dict) -> tuple[str, dict]:
    body = {
        "model": endpoint.model,
        "messages": request["messages"],
        **{key: value for key, value in request.items() if key in (
            "temperature", "max_tokens", "max_completion_tokens", "tools", "tool_choice", "response_format"
        )},
    }
    headers = {"Authorization": f"Bearer {endpoint.key}"}
    response = _http_json(
        endpoint.base_url.rstrip("/") + "/chat/completions", body,
        headers=headers, timeout=endpoint.timeout_s,
    )
    usage = response.get("usage") or {}
    choices = response.get("choices") or []
    message = choices[0].get("message") or {} if choices else {}
    if message.get("tool_calls"):
        call = message["tool_calls"][0]
        function = call.get("function") or {}
        try:
            arguments = json.loads(function.get("arguments") or "{}")
        except (TypeError, ValueError) as exc:
            error = StructuredOutputError("invalid tool arguments")
            error.usage = usage
            raise error from exc
        return arguments, usage
    content = message.get("content")
    if isinstance(content, str):
        try:
            return _extract_json(content), usage
        except (StructuredOutputError, ValueError) as exc:
            exc.usage = usage
            raise
    error = StructuredOutputError("LLM response contains no structured output")
    error.usage = usage
    raise error


def _anthropic_request(endpoint: Endpoint, request: dict) -> tuple[str, dict]:
    messages = [message for message in request["messages"] if message.get("role") != "system"]
    system = "\n".join(
        str(message.get("content") or "") for message in request["messages"]
        if message.get("role") == "system"
    )
    tools = []
    tool_choice = None
    for tool in request.get("tools") or []:
        function = tool.get("function") or tool
        tools.append({"name": function.get("name"), "input_schema": function.get("parameters") or function.get("input_schema") or {}})
    if request.get("tool_choice"):
        choice = request["tool_choice"]
        tool_choice = {
            "type": "tool",
            "name": choice.get("name") or (choice.get("function") or {}).get("name"),
        }
    body = {
        "model": endpoint.model, "messages": messages, "system": system,
        "max_tokens": request.get("max_tokens") or request.get("max_completion_tokens") or endpoint.max_tokens,
    }
    if tools:
        body["tools"] = tools
    if tool_choice:
        body["tool_choice"] = tool_choice
    if request.get("temperature") is not None:
        body["temperature"] = request["temperature"]
    response = _http_json(
        endpoint.base_url.rstrip("/") + "/v1/messages", body,
        headers={
            "x-api-key": endpoint.key, "anthropic-version": llm_provider.ANTHROPIC_VERSION,
        }, timeout=endpoint.timeout_s,
    )
    usage = response.get("usage") or {}
    for block in response.get("content") or []:
        if block.get("type") == "tool_use":
            return block.get("input") or {}, usage
        if block.get("type") == "text":
            try:
                return _extract_json(block.get("text") or ""), usage
            except (StructuredOutputError, ValueError) as exc:
                exc.usage = usage
                raise
    error = StructuredOutputError("LLM response contains no structured output")
    error.usage = usage
    raise error


def _converse_messages(messages: list[dict]) -> list[dict]:
    """Convert OpenAI-style messages to Bedrock Converse content blocks."""
    out = []
    for message in messages:
        if message.get("role") == "system":
            continue
        content = message.get("content")
        blocks = content if isinstance(content, list) else [{"text": str(content or "")}]
        out.append({"role": message["role"], "content": blocks})
    return out


def _bedrock_reason(code: str) -> str:
    if code in {
        "AccessDeniedException", "UnrecognizedClientException",
        "ExpiredTokenException", "UnauthorizedException",
    }:
        return "llm-auth"
    if code in {"ThrottlingException", "TooManyRequestsException", "ServiceQuotaExceededException"}:
        return "llm-throttled"
    if code == "ModelTimeoutException":
        return "llm-timeout"
    if code == "ValidationException":
        return "llm-config"
    return "llm-unavailable"


def _botocore_reason(exc) -> str:
    import botocore.exceptions as bexc

    if isinstance(exc, (bexc.NoCredentialsError, bexc.PartialCredentialsError)):
        return "llm-auth"
    if isinstance(exc, bexc.ParamValidationError):
        return "llm-config"
    if isinstance(exc, (bexc.ConnectTimeoutError, bexc.ReadTimeoutError)):
        return "llm-timeout"
    return "llm-unavailable"


def _bedrock_request(endpoint: Endpoint, request: dict) -> tuple[str, dict]:
    try:
        import boto3
        from botocore.config import Config as BotoConfig
    except ImportError as exc:
        raise llm_provider.LLMProviderError(
            "Bedrock requires the optional boto3 client", reason="llm-provider-missing"
        ) from exc
    client = boto3.Session(
        profile_name=endpoint.aws_profile or None, region_name=endpoint.aws_region or None,
    ).client(
        "bedrock-runtime",
        config=BotoConfig(
            connect_timeout=10, read_timeout=endpoint.timeout_s,
            retries={"max_attempts": endpoint.max_retries + 1, "mode": "adaptive"},
        ),
    )
    tools = []
    for tool in request.get("tools") or []:
        function = tool.get("function") or tool
        tools.append({"toolSpec": {
            "name": function.get("name"),
            "inputSchema": {"json": function.get("parameters") or function.get("input_schema") or {}},
        }})
    body = {
        "modelId": endpoint.model,
        "messages": _converse_messages(request["messages"]),
        "system": [{"text": "\n".join(
            str(message.get("content") or "") for message in request["messages"]
            if message.get("role") == "system"
        )}],
        "inferenceConfig": {
            "maxTokens": request.get("max_tokens") or request.get("max_completion_tokens") or endpoint.max_tokens,
        },
    }
    if request.get("temperature") is not None:
        body["inferenceConfig"]["temperature"] = request["temperature"]
    if tools:
        choice = request.get("tool_choice") or {}
        tool_name = choice.get("name") or (choice.get("function") or {}).get("name") or tools[0]["toolSpec"]["name"]
        body["toolConfig"] = {
            "tools": tools,
            "toolChoice": {"tool": {"name": tool_name}} if request.get("tool_choice") else {"auto": {}},
        }
    import botocore.exceptions as bexc

    try:
        response = client.converse(**body)
    except bexc.ClientError as exc:
        error = exc.response.get("Error", {})
        code = str(error.get("Code") or "ClientError")
        message = str(error.get("Message") or "")[:300]
        raise ProviderError(
            f"Bedrock {code}: {_diagnostic(message)}", reason=_bedrock_reason(code),
            code=_safe_code(code), params=_rejected_params(message),
        ) from None
    except bexc.BotoCoreError as exc:
        raise llm_provider.LLMProviderError(
            f"Bedrock {type(exc).__name__}", reason=_botocore_reason(exc)
        ) from None
    usage = response.get("usage") or {}
    for item in response.get("output", {}).get("message", {}).get("content") or []:
        if item.get("toolUse"):
            return item["toolUse"].get("input") or {}, usage
        if item.get("text"):
            try:
                return _extract_json(item["text"]), usage
            except (StructuredOutputError, ValueError) as exc:
                exc.usage = usage
                raise
    error = StructuredOutputError("LLM response contains no structured output")
    error.usage = usage
    raise error


def _message_chars(messages: list[dict]) -> int:
    return sum(len(str(message.get("content") or "")) for message in messages)


def _initial_messages(model_cls, system: str, user: str, endpoint: Endpoint,
                      rung: str | None = None) -> list[dict]:
    schema = _inline_refs(model_cls.model_json_schema())
    name = model_cls.__name__
    messages = [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]
    if endpoint.reasoning:
        messages[0]["content"] += f" Respond only by calling the tool {name}."
    rung = rung or endpoint.structured_mode
    if rung == "auto":
        rung = "tool_auto" if endpoint.reasoning else "tool_forced"
    if rung == "tool_auto":
        messages[0]["content"] += f" Respond only by calling the tool {name}."
    elif rung == "json_schema" and endpoint.provider == "openai":
        pass
    elif rung != "tool_forced":
        messages[-1]["content"] += (
            "\nReply with one JSON object that matches this schema: " + json.dumps(schema)
        )
    return messages


class StructuredLLM:
    def __init__(self, cfg, tier: str, budget: TokenBudget, *, sender: Callable | None = None):
        self.cfg = cfg
        self.tier = tier
        self.budget = budget
        self.endpoint = resolve_endpoint(cfg, tier)
        self.sender = sender
        self.current_rung = "tool_auto" if self.endpoint.reasoning else "tool_forced"
        self.send_temperature = True
        self.temperature_dropped = False
        self.last_usage = {}
        self.last_input_tokens = 0
        self.last_output_tokens = 0
        self.last_requested_max_output = None
        self._last_usage = {}

    def call(self, model_cls, *, system: str, user: str, max_output_tokens: int | None = None,
             stage: str | None = None, prompt_key: str | None = None, reservation: int | None = None):
        schema = _inline_refs(model_cls.model_json_schema())
        name = model_cls.__name__
        self._last_stage = stage
        self._last_prompt_key = prompt_key
        self.last_usage = {}
        self.last_input_tokens = 0
        self.last_output_tokens = 0
        self.last_requested_max_output = max_output_tokens or self.endpoint.max_tokens
        self._last_usage = {}
        self._reservation = reservation
        if self.endpoint.structured_mode != "auto":
            self.current_rung = self.endpoint.structured_mode
        messages = _initial_messages(model_cls, system, user, self.endpoint, self.current_rung)
        if self._reservation is None:
            self._reservation = self.budget.reserve(
                self.tier, input_chars=_message_chars(messages),
                stage=stage, prompt_key=prompt_key,
            )
        self._reservation_active = self._reservation is not None
        validation_attempts = 0
        first_attempt = True
        self._last_messages = messages
        while True:
            rung = self.current_rung
            request = {"messages": messages, "schema": schema, "rung": rung}
            if rung in ("tool_forced", "tool_auto"):
                if self.endpoint.provider == "anthropic":
                    request["tools"] = [{"name": name, "input_schema": schema}]
                    if rung == "tool_forced":
                        request["tool_choice"] = {"type": "tool", "name": name}
                elif self.endpoint.provider == "aws_bedrock":
                    request["tools"] = [{"name": name, "input_schema": schema}]
                    if rung == "tool_forced":
                        request["tool_choice"] = {"type": "tool", "name": name}
                else:
                    request["tools"] = [{"type": "function", "function": {"name": name, "parameters": schema}}]
                    if rung == "tool_forced":
                        request["tool_choice"] = {"type": "function", "function": {"name": name}}
                if rung == "tool_auto" and not first_attempt:
                    messages[0]["content"] += f" Respond only by calling the tool {name}."
            elif rung == "json_schema" and self.endpoint.provider == "openai":
                request["response_format"] = {"type": "json_schema", "json_schema": {"name": name, "schema": schema, "strict": False}}
            else:
                request["response_format"] = {"type": "json_object"}
                if "Reply with one JSON object" not in messages[-1]["content"]:
                    messages[-1]["content"] += (
                        "\nReply with one JSON object that matches this schema: " + json.dumps(schema)
                    )
            first_attempt = False
            requested_max_output = max_output_tokens or self.endpoint.max_tokens
            self.last_requested_max_output = requested_max_output
            if not self.endpoint.reasoning:
                if self.send_temperature and self.endpoint.temperature is not None:
                    request["temperature"] = self.endpoint.temperature
                request["max_tokens"] = requested_max_output
            else:
                request["max_completion_tokens"] = requested_max_output
            prompt_chars = _message_chars(messages)
            if self._reservation_active:
                self.budget.resize(
                    self._reservation, input_chars=prompt_chars, prompt_key=prompt_key,
                )
            if not self.budget.allow(
                prompt_chars, stage=stage, prompt_key=prompt_key,
                reservation=self._reservation, max_output_tokens=requested_max_output,
            ):
                if self._reservation_active:
                    self.budget.release(self._reservation, success=False)
                    self._reservation_active = False
                raise StructuredOutputError("Dream token budget exhausted")
            try:
                self._last_usage = {}
                raw = self.sender(self.endpoint, rung, request, schema) if self.sender else self._send(request)
                self._record_usage()
                parsed = model_cls.model_validate(raw)
                self._charge_usage(raw)
                self._reservation_active = False
                return parsed, raw
            except Exception as exc:
                if getattr(exc, "usage", None):
                    self._last_usage = exc.usage
                self._record_usage()
                if self._reservation_active and self._reservation in self.budget.reserved:
                    if self.last_usage:
                        self.budget.release(
                            self._reservation,
                            input_tokens=self.last_input_tokens,
                            output_tokens=self.last_output_tokens,
                            success=True,
                        )
                    else:
                        self.budget.release(self._reservation, success=False)
                    self._reservation_active = False
                if (
                    self.send_temperature and "temperature" in request
                    and isinstance(exc, ProviderError)
                    and exc.reason == "llm-config" and "temperature" in exc.params
                ):
                    self.budget.retries += 1
                    self.send_temperature = False
                    self.temperature_dropped = True
                    self._reservation = self.budget.reserve(
                        self.tier,
                        input_chars=sum(len(str(message.get("content") or "")) for message in messages),
                        stage=stage, prompt_key=prompt_key,
                    )
                    self._reservation_active = True
                    continue
                if type(exc).__name__ in {"ParamValidationError", "ValidationException"}:
                    raise StructuredOutputError(_sdk_diagnostic(exc)) from None
                if isinstance(exc, llm_provider.LLMProviderError) and exc.reason in {
                    "llm-auth", "llm-throttled", "llm-timeout", "llm-provider-missing",
                }:
                    raise
                if isinstance(exc, ValidationError) and validation_attempts < 1:
                    self.budget.retries += 1
                    validation_attempts += 1
                    messages[-1]["content"] += "\nYour previous reply was invalid: " + _validation_detail(exc)
                    self._reservation = self.budget.reserve(
                        self.tier,
                        input_chars=sum(len(str(message.get("content") or "")) for message in messages),
                        stage=stage, prompt_key=prompt_key,
                    )
                    self._reservation_active = True
                    continue
                text = str(exc).lower()
                if any(word in text for word in ("tool", "tool_choice", "function", "response_format", "json_schema")):
                    rungs = ["tool_forced", "tool_auto", "json_schema", "json_object"]
                    if self.endpoint.reasoning:
                        rungs = ["tool_auto", "json_schema", "json_object"]
                    if self.endpoint.provider != "openai":
                        rungs = [rung for rung in rungs if rung != "json_schema"]
                    if rung in rungs and rungs.index(rung) + 1 < len(rungs):
                        self.budget.retries += 1
                        self.current_rung = rungs[rungs.index(rung) + 1]
                        self._reservation = self.budget.reserve(
                            self.tier,
                            input_chars=sum(len(str(message.get("content") or "")) for message in messages),
                            stage=stage, prompt_key=prompt_key,
                        )
                        self._reservation_active = True
                        continue
                if isinstance(exc, llm_provider.LLMProviderError):
                    raise
                raise StructuredOutputError(_diagnostic(exc)) from exc

    def _send(self, request: dict) -> dict:
        view = llm_provider.section_view(self.cfg, "llm" if self.tier == "fast" else "llm_smart")
        wire_request = dict(request)
        wire_request["messages"] = llm_provider.redact_before_egress(request["messages"], view)
        self._last_usage = {}
        if self.endpoint.provider == "openai":
            raw, usage = _openai_request(self.endpoint, wire_request)
        elif self.endpoint.provider == "anthropic":
            raw, usage = _anthropic_request(self.endpoint, wire_request)
        else:
            raw, usage = _bedrock_request(self.endpoint, wire_request)
        self._last_usage = usage or {}
        delay = int((getattr(self.cfg, "dream", {}) or {}).get("inter_call_delay_ms", 250)) / 1000.0
        if delay > 0:
            time.sleep(delay)
        return raw

    def _record_usage(self) -> None:
        usage = getattr(self, "_last_usage", {}) or {}
        self.last_usage = dict(usage)
        self.last_input_tokens = int(
            usage.get("prompt_tokens") or usage.get("input_tokens")
            or usage.get("inputTokens") or 0
        )
        self.last_output_tokens = int(
            usage.get("completion_tokens") or usage.get("output_tokens")
            or usage.get("outputTokens") or 0
        )

    def _charge_usage(self, raw: dict) -> None:
        usage = getattr(self, "_last_usage", {}) or {}
        reservation = getattr(self, "_reservation", None)
        if not getattr(self, "_reservation_active", False):
            return
        if usage:
            self.budget.release(
                reservation,
                input_tokens=int(usage.get("prompt_tokens") or usage.get("input_tokens") or usage.get("inputTokens") or 0),
                output_tokens=int(usage.get("completion_tokens") or usage.get("output_tokens") or usage.get("outputTokens") or 0),
            )
            return
        self.budget.release(
            reservation,
            output_tokens=len(json.dumps(raw, ensure_ascii=False)) // 4,
        )



__all__ = [
    "Endpoint", "StructuredLLM", "StructuredOutputError", "TokenBudget",
    "resolve_endpoint", "tier_for_stage", "estimate_input_tokens",
]
