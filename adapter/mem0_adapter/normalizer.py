"""Normalization: parser records -> mem0 messages (DESIGN §8 + §8.1).

Bounds are the vendored constants (memory_core): MAX_COMMAND_CHARS=2000 (tool args),
MAX_RESULT_CHARS=2500 (tool results), MAX_EPISODE_CHARS=12000, and the per-batch cap
MAX_EXTRACTION_INPUT_TOKENS=24000 (est. chars/4). User/assistant message text is
never truncated (upstream guarantee); only tool bodies are bounded.

Injected-span stripping (§8.1) is a deterministic echo guard: any span matching a
previously injected recalled line (>= 30 chars, whitespace-normalized) is replaced
with `[mem0-recall elided]`.
"""
from __future__ import annotations

import json
import re
from typing import Any, Iterable

# Vendored bounds (memory_core constants; mirrored here so the normalizer imports no
# networked module). sync_core's audit keeps these loopback-free.
MAX_COMMAND_CHARS = 2000
MAX_RESULT_CHARS = 2500
MAX_EPISODE_CHARS = 12000
MAX_EXTRACTION_INPUT_TOKENS = 24000

ELIDED = "[mem0-recall elided]"
ELIDED_TOOL_RESULT = "[mem0 tool result elided]"
MIN_INJECTED_SPAN_CHARS = 30
_MEM0_TOOL_RE = re.compile(
    r"(?:^|[^a-z0-9])(memory_(?:search|list|sources)|conversation_(?:search|open|list))$"
)


def _bounded(value: Any, limit: int) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    if len(text) <= limit:
        return text
    return text[:limit] + f"… [truncated {len(text) - limit} chars]"


def _tool_line(rec: dict, cfg) -> str:
    """Render one tool pair: `[tool name] args: … -> success|error result: …`."""
    args = _bounded(rec.get("arguments") or {}, MAX_COMMAND_CHARS)
    name = rec.get("tool_name") or "unknown"
    success = bool(rec.get("success", True))
    exclude_results = bool((getattr(cfg, "exclude", None) or {}).get("tool_results"))
    if exclude_results:
        outcome = "<success>" if success else f"<error: {rec.get('error') or 'unknown'}>"
        return f"[tool {name}] args: {args} -> {outcome}"
    result = _bounded(rec.get("result") or "", MAX_RESULT_CHARS)
    if (getattr(cfg, "exclude", None) or {}).get("memory_tool_results", True) and _MEM0_TOOL_RE.search(
        str(name).lower()
    ):
        result = ELIDED_TOOL_RESULT
    arrow = "-> success" if success else f"-> error ({rec.get('error') or 'unknown'})"
    return f"[tool {name}] args: {args} {arrow} result: {result}"


def to_messages(
    records: Iterable[Any],
    cfg,
    injected_lines: Iterable[str] | None = None,
) -> list[dict]:
    """DESIGN §8 mapping.

    Accepts either parser `Record`s (kind + data — the normalized form both parsers
    produce) or raw copilot event dicts (the DESIGN §9 call site passes
    `parsed.events`). Raw events are converted via the copilot-events record builder.
    """
    records = list(records)
    if records and isinstance(records[0], dict):
        from mem0_adapter.parsers.copilot_events import records_from_events

        records = records_from_events(records)
    exclude = getattr(cfg, "exclude", {}) or {}
    keep_reasoning = bool(exclude.get("reasoning_text"))  # flag True => include reasoning
    strip_injected = bool(exclude.get("injected_spans", True))

    # tool records indexed by call id; ownership decided by assistant.toolRequests
    tools_by_id: dict[str, dict] = {}
    for rec in records:
        if rec.kind == "tool":
            tools_by_id[str(rec.data.get("tool_call_id"))] = rec.data
    owned: set[str] = set()

    messages: list[dict] = []
    for rec in records:
        data = rec.data
        if rec.kind == "user":
            content = data.get("content") or ""
            if content.strip():
                messages.append({"role": "user", "content": content})
        elif rec.kind == "assistant":
            parts: list[str] = []
            content = data.get("content") or ""
            if content.strip():
                parts.append(content)
            if keep_reasoning and data.get("reasoning_text"):
                parts.append(f"[reasoning] {data['reasoning_text']}")
            for req in data.get("tool_requests") or []:
                call_id = str(req.get("toolCallId")) if isinstance(req, dict) else ""
                tool = tools_by_id.get(call_id)
                if tool is not None:
                    owned.add(call_id)
                    parts.append(_tool_line(tool, cfg))
                elif isinstance(req, dict):
                    # requested but never completed: name + args only
                    parts.append(
                        f"[tool {req.get('name', 'unknown')}] args: "
                        f"{_bounded(req.get('arguments') or {}, MAX_COMMAND_CHARS)} -> (no result)"
                    )
            if parts:
                messages.append({"role": "assistant", "content": "\n".join(parts)})
        elif rec.kind == "tool":
            call_id = str(data.get("tool_call_id"))
            if call_id in owned:
                continue  # already rendered inside its owning assistant message
            messages.append({"role": "assistant", "content": _tool_line(data, cfg)})
        elif rec.kind == "task_complete":
            summary = (data.get("summary") or "").strip()
            if summary:
                messages.append({"role": "assistant", "content": f"Turn summary: {summary}"})
        # compaction records: checkpoint copy + archive only (DESIGN §9 step 4), NOT a
        # message source (§8 mapping table omits them). subagent records: evidence
        # annotation only, excluded from messages (TC-PAR-11).

    if strip_injected and injected_lines:
        messages = [_strip_injected(m, injected_lines) for m in messages]
    return messages


def _strip_injected(message: dict, injected_lines: Iterable[str]) -> dict:
    content = message["content"]
    for line in injected_lines:
        tokens = str(line).split()
        if not tokens or len(" ".join(tokens)) < MIN_INJECTED_SPAN_CHARS:
            continue
        pattern = r"\s+".join(re.escape(t) for t in tokens)
        content = re.sub(pattern, ELIDED, content)
    return {"role": message["role"], "content": content}


def chunk_messages(
    messages: list[dict], max_tokens: int = MAX_EXTRACTION_INPUT_TOKENS
) -> list[list[dict]]:
    """Split into `add()` batches at turn boundaries (DESIGN §8, TC-NRM-10).

    A *turn group* starts at a user message; groups are packed whole so no
    user/assistant text is dropped and no turn is split across batches.
    """
    groups: list[list[dict]] = []
    current: list[dict] = []
    for m in messages:
        if m["role"] == "user" and current:
            groups.append(current)
            current = [m]
        else:
            current.append(m)
    if current:
        groups.append(current)

    batches: list[list[dict]] = []
    batch: list[dict] = []
    batch_chars = 0
    for group in groups:
        group_chars = sum(len(m["content"]) for m in group)
        if batch and (batch_chars + group_chars) // 4 > max_tokens:
            batches.append(batch)
            batch, batch_chars = [], 0
        batch.extend(group)
        batch_chars += group_chars
    if batch:
        batches.append(batch)
    return batches
