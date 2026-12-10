"""Incremental JSONL transcript reader (DESIGN §7.1).

`read_events(path, start_offset) -> (events, new_offset, stats)` — tolerant, never
raises on bad lines; only complete lines (a trailing partial line is deferred).
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from mem0_adapter import platforms


@dataclass
class ReadStats:
    lines_read: int = 0
    lines_skipped: int = 0
    bytes_read: int = 0


def read_events(path: Path, start_offset: int) -> tuple[list[dict], int, ReadStats]:
    """Read complete JSONL lines from `start_offset` (byte cursor).

    Returns (events, new_offset, stats). `new_offset` stops at the last `\\n`, so a
    partial trailing line is deferred to the next read. Never raises.
    """
    events: list[dict] = []
    stats = ReadStats()
    path = Path(path)
    try:
        size = path.stat().st_size
    except OSError as exc:
        platforms.log_stderr(f"[mem0-adapter] transcript: cannot stat {path}: {exc}")
        return events, max(0, start_offset), stats

    if start_offset > size:  # file truncated/rotated under us: restart from 0
        platforms.log_stderr(
            f"[mem0-adapter] transcript: cursor {start_offset} > size {size} for {path}; "
            "restarting from 0"
        )
        start_offset = 0

    new_offset = start_offset
    try:
        with path.open("rb") as fh:
            fh.seek(start_offset)
            for raw in fh:
                if not raw.endswith(b"\n"):
                    break  # partial trailing line: defer
                new_offset += len(raw)
                stats.bytes_read += len(raw)
                stats.lines_read += 1
                line = raw.decode("utf-8", errors="replace").strip()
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
    except OSError as exc:
        platforms.log_stderr(f"[mem0-adapter] transcript: read error on {path}: {exc}")
    return events, new_offset, stats
