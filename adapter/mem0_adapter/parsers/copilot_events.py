"""Parser `copilot-events` v1 — the Copilot harness `events.jsonl` (DESIGN §7.1).

Input: `<session_dir>/events.jsonl` (append-only). Reads only bytes at/after
`start_offset`; malformed lines are skipped and counted; >50% skipped marks the
session `suspect` (extraction still proceeds on the parsed subset).
"""
from __future__ import annotations

from pathlib import Path

from mem0_adapter import platforms
from mem0_adapter.transcript import read_events

from ._types import ParseStats, ParsedSession, Record

PARSER_ID = "copilot-events"
PARSER_VERSION = "1"

SUSPECT_RATIO = 0.5


def _result_text(result) -> str:
    """Flatten a tool result payload to text (shapes verified in SPEC §5.2 probes)."""
    if result is None:
        return ""
    if isinstance(result, str):
        return result
    if isinstance(result, dict):
        for key in ("content", "text", "output", "stdout"):
            v = result.get(key)
            if isinstance(v, str):
                return v
            if isinstance(v, list):  # content blocks
                parts = [b.get("text", "") for b in v if isinstance(b, dict)]
                return "\n".join(p for p in parts if p)
        return " ".join(f"{k}={v}" for k, v in result.items() if isinstance(v, (str, int, float, bool)))
    if isinstance(result, list):
        return "\n".join(_result_text(x) for x in result)
    return str(result)


def parse(session_dir: Path, start_offset: int = 0) -> ParsedSession:
    """Parse a copilot-harness session.

    Accepts either the session directory (``session-state/<sid>/``) or the transcript
    file itself (``<sid>.jsonl`` under workspaceStorage, R-TRA-01 step 3), because
    DESIGN §9 hands the parser ``ref.path`` for every non-session-state kind.
    """
    session_dir = Path(session_dir)
    if session_dir.is_file():
        path = session_dir
        # session-state/<sid>/events.jsonl keeps its id in the directory; a
        # workspaceStorage transcript keeps it in the file stem.
        id_source = (
            session_dir.parent.name
            if session_dir.name == "events.jsonl"
            else session_dir.stem
        )
    else:
        path, id_source = session_dir / "events.jsonl", session_dir.name
    events, new_offset, stats = read_events(path, start_offset)

    out = ParsedSession(
        parser=PARSER_ID,
        parser_version=PARSER_VERSION,
        session_id=None,
        workspace_path=None,
        selected_model=None,
        session_start=None,
        producer=None,
        host="unknown",
        events=events,
        new_offset=new_offset,
        stats=ParseStats(
            lines_read=stats.lines_read,
            lines_skipped=stats.lines_skipped,
            bytes_read=stats.bytes_read,
        ),
    )

    # session.start metadata (first occurrence wins; forward-tolerant .get everywhere)
    for i, ev in enumerate(events):
        if ev.get("type") != "session.start":
            continue
        data = ev.get("data") or {}
        ctx = data.get("context") or {}
        out.session_id = data.get("sessionId") or out.session_id
        out.workspace_path = ctx.get("cwd") or out.workspace_path
        out.selected_model = data.get("selectedModel") or out.selected_model
        out.session_start = data.get("startTime") or out.session_start
        out.producer = data.get("producer") or out.producer
        break
    if out.session_id is None:
        # fall back to the harness directory name (session-state\<uuid>) or, for a
        # workspaceStorage transcript, the file stem (<uuid>.jsonl)
        out.session_id = id_source
    out.harness_session_id = out.session_id
    out.host = "vscode" if out.producer == "vscode-copilot-migration" else "unknown"

    out.records = records_from_events(events)

    if stats.lines_read and stats.lines_skipped / stats.lines_read > SUSPECT_RATIO:
        out.suspect = True
        platforms.log_stderr(
            f"[mem0-adapter] {PARSER_ID}: session {out.session_id} suspect — "
            f"{stats.lines_skipped}/{stats.lines_read} lines malformed"
        )
    return out


def records_from_events(events: list[dict]) -> list[Record]:
    """Typed records from raw events (shared with the normalizer, DESIGN §8)."""
    records: list[Record] = []
    pending_tools: dict[str, tuple[int, dict]] = {}   # toolCallId -> (event_index, start data)
    for i, ev in enumerate(events):
        etype = ev.get("type")
        data = ev.get("data") or {}
        ts = ev.get("timestamp")
        if etype == "user.message":
            records.append(Record("user", {
                "content": data.get("content") or "",
                "transformed_content": data.get("transformedContent"),
                "attachments": data.get("attachments") or [],
                "turn_id": data.get("turnId"),
            }, i, ts))
        elif etype == "assistant.message":
            records.append(Record("assistant", {
                "content": data.get("content") or "",
                "reasoning_text": data.get("reasoningText"),
                "tool_requests": data.get("toolRequests") or [],
                "model": data.get("model"),
                "turn_id": data.get("turnId"),
            }, i, ts))
        elif etype == "tool.execution_start":
            pending_tools[str(data.get("toolCallId"))] = (i, data)
        elif etype == "tool.execution_complete":
            call_id = str(data.get("toolCallId"))
            start = pending_tools.pop(call_id, None)
            start_data = start[1] if start else {}
            start_index = start[0] if start else i
            records.append(Record("tool", {
                "tool_call_id": call_id,
                "tool_name": start_data.get("toolName") or data.get("toolName") or "unknown",
                "arguments": start_data.get("arguments") or {},
                "success": bool(data.get("success", True)),
                "result": _result_text(data.get("result")),
                "error": data.get("error") or "",
                "file_edits": data.get("fileEdits") or [],
                "shell_execution": data.get("shellExecution") or {},
                "orphan": start is None,
                "turn_id": data.get("turnId") or start_data.get("turnId"),
            }, start_index, ts))
        elif etype == "session.task_complete":
            records.append(Record("task_complete", {
                "summary": data.get("summary") or "",
                "success": bool(data.get("success", True)),
            }, i, ts))
        elif etype == "session.compaction_complete":
            records.append(Record("compaction", {
                "checkpoint_number": data.get("checkpointNumber"),
                "checkpoint_path": data.get("checkpointPath"),
                "summary_content": data.get("summaryContent") or "",
                "messages_removed": data.get("messagesRemoved"),
                "success": bool(data.get("success", True)),
            }, i, ts))
        elif etype in ("subagent.started", "subagent.completed"):
            records.append(Record("subagent", {
                "phase": "started" if etype.endswith("started") else "completed",
                "tool_call_id": data.get("toolCallId"),
                "agent_name": data.get("agentName"),
                "agent_description": data.get("agentDescription"),
                "duration_ms": data.get("durationMs"),
                "total_tool_calls": data.get("totalToolCalls"),
                "total_tokens": data.get("totalTokens"),
            }, i, ts))
        # all other event types: preserved in `events` (archive), not extracted

    # tool starts that never completed -> still emit (result unknown)
    for call_id, (idx, start_data) in pending_tools.items():
        records.append(Record("tool", {
            "tool_call_id": call_id,
            "tool_name": start_data.get("toolName") or "unknown",
            "arguments": start_data.get("arguments") or {},
            "success": True,
            "result": "",
            "error": "",
            "file_edits": [],
            "shell_execution": {},
            "orphan": True,
            "turn_id": start_data.get("turnId"),
        }, idx, None))

    return records
