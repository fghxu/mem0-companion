"""Parser `codex-jsonl` v1 — Codex transcript + message-only fallback (DESIGN §8.2).

Two entry points:

- ``parse(transcript_path)`` — Codex JSONL transcript (``{"type": "message",
  "role", "content"}`` lines, forward-tolerant for other event types).
  ``provenance_quality="full"``.
- ``parse_message_only(payload)`` — when the hook carries no ``transcript_path``:
  build a minimal session from ``user_prompt`` / ``last_assistant_message``.
  ``provenance_quality="message-only"``; the archive then stores
  ``messages.jsonl`` (``normalized-v1``), never a full-transcript claim.
"""
from __future__ import annotations

import json
from pathlib import Path

from mem0_adapter import platforms

from ._types import ParseStats, ParsedSession, Record

PARSER_ID = "codex-jsonl"
PARSER_VERSION = "1"

SUSPECT_RATIO = 0.5


def _read_lines(path: Path, start_offset: int) -> tuple[list[str], int, ParseStats]:
    stats = ParseStats()
    try:
        with open(path, "rb") as fh:
            fh.seek(start_offset)
            chunk = fh.read()
    except OSError:
        return [], start_offset, stats
    new_offset = start_offset + len(chunk)
    text = chunk.decode("utf-8", "replace")
    if not text:
        return [], new_offset, stats
    lines = text.splitlines()
    stats.lines_read = len(lines)
    stats.bytes_read = len(chunk)
    return lines, new_offset, stats


def parse(target: Path, start_offset: int = 0) -> ParsedSession:
    """Parse a Codex JSONL transcript (or an archive dir holding events.jsonl)."""
    target = Path(target)
    if target.is_dir():
        # Archive replay: a full transcript is stored verbatim as events.jsonl;
        # a message-only session stores messages.jsonl (normalized-v1).
        for name in ("events.jsonl", "messages.jsonl"):
            candidate = target / name
            if candidate.is_file():
                target = candidate
                break
    lines, new_offset, stats = _read_lines(target, start_offset)

    events: list[dict] = []
    session_id: str | None = None
    workspace_path: str | None = None
    selected_model: str | None = None
    session_start: str | None = None
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            stats.lines_skipped += 1
            continue
        if not isinstance(obj, dict):
            stats.lines_skipped += 1
            continue
        events.append(obj)
        # NEW-2: keep the EARLIEST timestamp; extract ids from envelope payloads.
        if session_start is None and obj.get("timestamp"):
            session_start = str(obj.get("timestamp"))
        # EC-1: session_meta.payload.id is the real session UUID and is
        # authoritative; response_item/event_msg payload ids (msg_*/fc_*) and
        # envelope ids must never overwrite it. Once set, it never changes.
        etype = obj.get("type")
        raw_payload = obj.get("payload")
        payload = raw_payload if isinstance(raw_payload, dict) else {}
        if etype == "session_meta" and payload.get("id") and session_id is None:
            session_id = str(payload["id"])
        elif session_id is None:
            fallback = obj.get("session_id") or (
                obj.get("id") if etype not in ("response_item", "event_msg") else None
            )
            if fallback:
                session_id = str(fallback)
        workspace_path = obj.get("cwd") or payload.get("cwd") or workspace_path
        selected_model = obj.get("model") or payload.get("model") or selected_model

    out = ParsedSession(
        parser=PARSER_ID,
        parser_version=PARSER_VERSION,
        session_id=session_id or target.stem,
        workspace_path=workspace_path,
        selected_model=selected_model,
        session_start=session_start,
        producer="codex",
        host="codex",
        events=events,
        new_offset=new_offset,
        stats=stats,
        provenance_quality="full",
    )
    out.harness_session_id = out.session_id
    out.records = _records(events)

    if stats.lines_read and stats.lines_skipped / stats.lines_read > SUSPECT_RATIO:
        out.suspect = True
        platforms.log_stderr(
            f"[mem0-adapter] {PARSER_ID}: session {out.session_id} suspect — "
            f"{stats.lines_skipped}/{stats.lines_read} lines malformed"
        )
    return out


def parse_message_only(payload: dict) -> ParsedSession:
    """Message-only fallback when no transcript file exists (DESIGN §8.2).

    Never requires ``transcript_messages``; uses the hook payload's
    ``user_prompt`` and ``last_assistant_message`` only.
    """
    payload = payload or {}
    events: list[dict] = []
    records: list[Record] = []
    prompt = str(payload.get("user_prompt") or "")
    answer = str(payload.get("last_assistant_message") or "")
    ts = str(payload.get("timestamp") or "") or None
    if prompt.strip():
        events.append({"type": "message", "role": "user", "content": prompt})
        records.append(Record("user", {"content": prompt}, len(events) - 1, ts))
    if answer.strip():
        events.append({"type": "message", "role": "assistant", "content": answer})
        records.append(
            Record("assistant", {"content": answer}, len(events) - 1, ts)
        )
    session_id = str(payload.get("session_id") or "") or None
    out = ParsedSession(
        parser=PARSER_ID,
        parser_version=PARSER_VERSION,
        session_id=session_id,
        workspace_path=str(payload.get("cwd") or "") or None,
        selected_model=str(payload.get("model") or "") or None,
        session_start=ts,
        producer="codex",
        host="codex",
        events=events,
        records=records,
        provenance_quality="message-only",
    )
    out.harness_session_id = session_id
    return out


def _content_text(content) -> str:
    """Flatten a Codex message content value (EC-1).

    Strings pass through; block lists join their text blocks with newlines;
    ``None`` becomes ``""``; anything else falls back to ``str``.
    """
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = [
            str(block.get("text") or "")
            for block in content
            if isinstance(block, dict)
            and block.get("type") in ("input_text", "output_text", "text")
        ]
        return "\n".join(p for p in parts if p)
    return "" if content is None else str(content)


def _records(events: list[dict]) -> list[Record]:
    records: list[Record] = []
    for i, ev in enumerate(events):
        etype = ev.get("type")
        ts = ev.get("timestamp")
        if etype is None and ev.get("role"):
            # messages.jsonl (normalized-v1) rows: {ts, role, content}
            etype = "message"
            ts = ts or ev.get("ts")
        if etype == "message":
            role = str(ev.get("role") or "")
            content = _content_text(ev.get("content"))
            if role == "user":
                records.append(Record("user", {"content": content}, i, ts))
            elif role == "assistant":
                records.append(Record("assistant", {
                    "content": content,
                    "reasoning_text": None,
                    "tool_requests": [],
                    "model": ev.get("model"),
                }, i, ts))
            # developer/system messages: preserved in events, not extracted
        elif etype in ("response_item", "event_msg"):
            # Codex wraps payloads in response_item/event_msg envelopes; unwrap
            # a message payload when present, otherwise keep it as raw evidence.
            raw_inner = ev.get("payload")
            inner = dict(raw_inner) if isinstance(raw_inner, dict) else {}
            if inner.get("type") == "message":
                # NEW-2: the outer envelope carries the timestamp; propagate it.
                if not inner.get("timestamp") and ts:
                    inner["timestamp"] = ts
                # NEW-2/EC-1: flatten list content blocks instead of str(list).
                inner["content"] = _content_text(inner.get("content"))
                records.extend(_records([inner]))
        # other event types (token counts, rollouts): evidence only
    return records


__all__ = ["PARSER_ID", "PARSER_VERSION", "parse", "parse_message_only"]
