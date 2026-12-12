"""Payload dialect normalization (FIX-DESIGN 2026-12-11 F1, RC-1).

VS Code Copilot delivers hook payloads in camelCase (``sessionId``,
``transcriptPath``, ``stopReason``); the whole companion pipeline (evidence store,
scheduling, handoff, worker) reads snake_case. The two spellings were never bridged,
so every modern hook event was recorded as ``unknown-session`` and the flush worker
returned ``no-session-id`` forever.

``canonicalize`` runs **exactly once**, at the top of ``dispatcher.run``, before
logging, evidence, scheduling, or handoff. It is additive: the original camelCase keys
stay in the payload (log fidelity, R-OBS-01), and a non-empty snake_case key always
wins, so the legacy snake_case dialect is untouched. Idempotent: canonicalizing a
canonical payload is a no-op.
"""
from __future__ import annotations

from typing import Any

#: camelCase -> snake_case. Covers every key observed in ``logs\hooks.jsonl`` on the
#: target PC plus the full-coverage tool/subagent keys (FIX-DESIGN F1/F4). Unknown
#: keys are preserved untouched.
CAMEL_TO_SNAKE: dict[str, str] = {
    "sessionId": "session_id",
    "transcriptPath": "transcript_path",
    "hookEventName": "hook_event_name",
    "lastAssistantMessage": "last_assistant_message",
    "initialPrompt": "initial_prompt",
    "toolName": "tool_name",
    "toolInput": "tool_input",
    "toolResponse": "tool_response",
    "toolUseId": "tool_use_id",
    "durationMs": "duration_ms",
    "agentId": "agent_id",
    "agentType": "agent_type",
    "agentTranscriptPath": "agent_transcript_path",
    "stopReason": "stop_reason",
}


def canonicalize(payload: Any) -> dict:
    """Return a copy of ``payload`` with snake_case aliases added.

    A non-empty snake_case key wins; an absent, ``None`` or empty-string alias is
    filled from the camelCase key (a stale empty snake value must not hide a valid
    id). Non-string values are copied verbatim — ``str()`` conversion is the
    consumer's job and must stay consistent between evidence and handoff. A
    non-dict payload canonicalizes to ``{}`` so a malformed hook input still routes
    as ``unknown`` and exits 0 (DESIGN §19).
    """
    if not isinstance(payload, dict):
        return {}
    out = dict(payload)
    for camel, snake in CAMEL_TO_SNAKE.items():
        if camel in payload and out.get(snake) in (None, ""):
            out[snake] = payload[camel]
    return out
