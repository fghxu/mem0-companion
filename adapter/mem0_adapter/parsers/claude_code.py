"""Parser `claude-code-jsonl` v1 — Claude Code transcript JSONL (DESIGN §8.2).

Input: the hook's ``transcript_path`` (one JSON object per line:
``{"type": "user"|"assistant", "uuid", "parentUuid", "sessionId", "timestamp",
"message": {"role", "content": str | [blocks]}}``). The active branch is
followed by ``uuid``/``parentUuid`` so sidechains and abandoned branches do
not pollute extraction; malformed lines are skipped and counted.

The archive stores the source verbatim as ``events.jsonl``, so ``parse`` also
accepts an archive directory (DESIGN §8.3, viewer/index replay path).
"""
from __future__ import annotations

import gzip
import json
from pathlib import Path

from mem0_adapter import platforms

from ._types import ParseStats, ParsedSession, Record

PARSER_ID = "claude-code-jsonl"
PARSER_VERSION = "1"

SUSPECT_RATIO = 0.5


def _resolve_path(target: Path) -> Path:
    target = Path(target)
    if target.is_dir():
        for name in ("events.jsonl", "transcript.jsonl"):
            candidate = target / name
            if candidate.is_file():
                return candidate
        return target / "events.jsonl"
    return target


def _read_lines(path: Path, start_offset: int) -> tuple[list[str], int, ParseStats]:
    stats = ParseStats()
    if path.suffix == ".gz":
        # gzipped archives are not byte-offset addressable; replay from 0.
        try:
            with gzip.open(path, "rt", encoding="utf-8", errors="replace") as fh:
                text = fh.read()
        except OSError:
            return [], start_offset, stats
        lines = text.splitlines()
        stats.lines_read = len(lines)
        return lines, start_offset, stats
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


def _content_text(content) -> str:
    """Flatten a Claude message content (str or block list) to text."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = [
            str(block.get("text") or "")
            for block in content
            if isinstance(block, dict) and block.get("type") == "text"
        ]
        return "\n".join(part for part in parts if part)
    return "" if content is None else str(content)


def _active_branch(
    nodes: dict[str, dict],
    order: list[str],
    anchor: str | None = None,
    leaf_uuid: str | None = None,
    multi_chain: bool = False,
) -> list[dict]:
    """Walk parentUuid from the anchor; return chain nodes in file order.

    HP-4: the anchor prefers the last non-sidechain ``user``/``assistant`` uuid
    (so trailing ``attachment``/snapshot records cannot truncate the chain),
    then ``last-prompt.leafUuid``, then the last uuid line. When ``multi_chain``
    (incremental ``start_offset > 0``), disconnected sub-chains whose common
    parent predates the offset are recovered by walking back from every
    unvisited non-sidechain message node; results stay in file order, without
    duplicates. Falls back to file order when the transcript has no uuid graph.
    """
    if not nodes or not order:
        return []
    if anchor and anchor in nodes:
        start: str | None = anchor
    elif leaf_uuid and leaf_uuid in nodes:
        start = leaf_uuid
    else:
        start = order[-1]

    visited: set[str] = set()

    def walk_back(current: str | None) -> None:
        while current and current in nodes and current not in visited:
            visited.add(current)
            parent = nodes[current].get("parentUuid")
            current = str(parent) if parent else None

    walk_back(start)
    if multi_chain:
        for key in order:
            if key in visited:
                continue
            node = nodes[key]
            if node.get("type") in ("user", "assistant") and not node.get("isSidechain"):
                walk_back(key)
    return [nodes[k] for k in order if k in visited and not nodes[k].get("isSidechain")]


def parse(target: Path, start_offset: int = 0) -> ParsedSession:
    """Parse a Claude Code transcript (live file or archive dir/events.jsonl)."""
    path = _resolve_path(target)
    lines, new_offset, stats = _read_lines(path, start_offset)

    nodes: dict[str, dict] = {}
    order: list[str] = []
    loose: list[dict] = []  # lines without a uuid, kept in file order
    session_id: str | None = None
    workspace_path: str | None = None
    selected_model: str | None = None
    session_start: str | None = None
    last_message_uuid: str | None = None
    leaf_uuid: str | None = None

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
        session_id = obj.get("sessionId") or session_id
        workspace_path = obj.get("cwd") or workspace_path
        selected_model = obj.get("model") or selected_model
        # HP-4: keep the EARLIEST timestamp seen, not the last line's.
        if session_start is None and obj.get("timestamp"):
            session_start = str(obj.get("timestamp"))
        # HP-4/A3: a "last-prompt" line carries leafUuid even when it has no
        # "uuid" of its own — capture it before the uuid branch splits.
        if obj.get("type") == "last-prompt" and obj.get("leafUuid"):
            leaf_uuid = str(obj.get("leafUuid"))
        uuid = obj.get("uuid")
        if uuid:
            key = str(uuid)
            nodes[key] = obj
            order.append(key)
            if obj.get("type") in ("user", "assistant") and not obj.get("isSidechain"):
                last_message_uuid = key
        else:
            loose.append(obj)

    branch = _active_branch(nodes, order, anchor=last_message_uuid, leaf_uuid=leaf_uuid,
                            multi_chain=start_offset > 0)
    events = branch + loose

    id_source = path.stem if path.name != "events.jsonl" else path.parent.name
    out = ParsedSession(
        parser=PARSER_ID,
        parser_version=PARSER_VERSION,
        session_id=session_id or id_source,
        workspace_path=workspace_path,
        selected_model=selected_model,
        session_start=session_start,
        producer="claude-code",
        host="claude-code",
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


def _records(events: list[dict]) -> list[Record]:
    records: list[Record] = []
    for i, ev in enumerate(events):
        etype = ev.get("type")
        message = ev.get("message") or {}
        ts = ev.get("timestamp")
        if etype == "user":
            tool_results = [
                block
                for block in (message.get("content") or [])
                if isinstance(block, dict) and block.get("type") == "tool_result"
            ] if isinstance(message.get("content"), list) else []
            if tool_results:
                for block in tool_results:
                    records.append(Record("tool", {
                        "tool_call_id": block.get("tool_use_id"),
                        "tool_name": "tool_result",
                        "arguments": {},
                        "success": not block.get("is_error", False),
                        "result": _content_text(block.get("content")),
                        "error": "",
                        "file_edits": [],
                        "shell_execution": {},
                        "orphan": False,
                    }, i, ts))
                continue
            content = _content_text(message.get("content"))
            if ev.get("isMeta"):
                continue  # harness-injected meta lines are not user turns
            records.append(Record("user", {
                "content": content,
                "transformed_content": None,
                "attachments": [],
                "turn_id": ev.get("uuid"),
            }, i, ts))
        elif etype == "assistant":
            tool_uses = [
                block
                for block in (message.get("content") or [])
                if isinstance(block, dict) and block.get("type") == "tool_use"
            ] if isinstance(message.get("content"), list) else []
            records.append(Record("assistant", {
                "content": _content_text(message.get("content")),
                "reasoning_text": None,
                "tool_requests": [
                    {"toolCallId": t.get("id"), "name": t.get("name"),
                     "arguments": t.get("input") or {}}
                    for t in tool_uses
                ],
                "model": ev.get("model"),
                "turn_id": ev.get("uuid"),
            }, i, ts))
        # unknown types: preserved in `events`, not extracted (forward-tolerant)
    return records


__all__ = ["PARSER_ID", "PARSER_VERSION", "parse"]
