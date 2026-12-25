"""Transcript slice construction with capture-span integrity checks."""
from __future__ import annotations

import gzip
import hashlib
from dataclasses import dataclass
from pathlib import Path

from mem0_adapter import normalizer
from mem0_adapter.parsers import get_parser


@dataclass
class Slice:
    memory_id: str
    session_id: str
    text: str
    claim_window: str
    tail: str
    truncated_tool_lines: set[int]


@dataclass
class Unverifiable:
    reason: str


def _archive_file(row: dict) -> Path | None:
    archive = row.get("archive_path")
    if not archive:
        return None
    path = Path(archive)
    if path.is_file():
        return path
    for name in ("events.jsonl", "events.jsonl.gz"):
        candidate = path / name
        if candidate.is_file():
            return candidate
    return None


def _read(path: Path) -> bytes:
    if path.suffix == ".gz":
        with gzip.open(path, "rb") as handle:
            return handle.read()
    return path.read_bytes()


def _render(messages: list[dict], start: int = 0) -> tuple[str, set[int]]:
    lines = []
    truncated = set()
    for index, message in enumerate(messages, start=start):
        content = str(message.get("content") or "")
        if len(content) > 1500:
            content = content[:1500] + "..."
        line = f"[{index}] {str(message.get('role') or 'unknown').upper()}: {content}"
        if "[truncated" in line:
            truncated.add(index)
        lines.append(line)
    return "\n".join(lines), truncated


def slice_for_memory(cfg, row: dict, *, run_tmp: Path, tail_chars: int):
    start = row.get("capture_cursor_start")
    end = row.get("capture_cursor_end")
    expected_hash = row.get("capture_span_sha256")
    if start is None or end is None or not expected_hash:
        return Unverifiable("no-span")
    path = _archive_file(row)
    if path is None:
        return Unverifiable("message-only" if (Path(row.get("archive_path") or "") / "messages.jsonl").exists() else "no-archive")
    try:
        raw = _read(path)
    except (OSError, EOFError):
        return Unverifiable("no-archive")
    if len(raw) < int(end):
        return Unverifiable("short-archive")
    if hashlib.sha256(raw[int(start):int(end)]).hexdigest() != expected_hash:
        return Unverifiable("rotated")
    run_tmp.mkdir(parents=True, exist_ok=True)
    flush_path = run_tmp / f"{row.get('memory_id')}.flush.jsonl"
    tail_path = run_tmp / f"{row.get('memory_id')}.tail.jsonl"
    flush_path.write_bytes(raw[int(start):int(end)])
    tail_path.write_bytes(raw[int(end):int(end) + 262144])
    parser = get_parser(row.get("parser") or "copilot-events")
    try:
        flush = parser.parse(flush_path, 0)
        tail = parser.parse(tail_path, 0)
    except Exception:
        return Unverifiable("parse")
    flush_messages = normalizer.to_messages(flush.records or flush.events, cfg)
    tail_messages = normalizer.to_messages(tail.records or tail.events, cfg)
    first = int(row.get("event_range_start") or 0)
    last = int(row.get("event_range_end") or first)
    if first < 0 or last < first or last >= len(flush_messages):
        return Unverifiable("window")
    claim_messages = flush_messages[first:last + 1]
    if not claim_messages:
        return Unverifiable("window")
    following = flush_messages[last + 1:] + tail_messages
    claim, claim_truncated = _render(claim_messages, first)
    tail_text, tail_truncated = _render(following, last + 1)
    tail_text = tail_text[:int(tail_chars)]
    truncated = claim_truncated | tail_truncated
    return Slice(
        memory_id=str(row.get("memory_id")), session_id=str(row.get("session_id")),
        text="\n".join(part for part in (claim, tail_text) if part),
        claim_window=claim, tail=tail_text, truncated_tool_lines=truncated,
    )


__all__ = ["Slice", "Unverifiable", "slice_for_memory"]
