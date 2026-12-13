"""Shared parse result types for all parsers (DESIGN §7).

`ParsedSession` carries the raw events (never dropped, forward-tolerant) plus typed
`records` for the normalizer. `Record.kind` is the internal action name:
user | assistant | tool | task_complete | compaction | subagent.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class ParseStats:
    lines_read: int = 0
    lines_skipped: int = 0
    bytes_read: int = 0


@dataclass
class Record:
    kind: str                       # user|assistant|tool|task_complete|compaction|subagent
    data: dict[str, Any]
    event_index: int = 0            # index into ParsedSession.events
    timestamp: str | None = None


@dataclass
class ParsedSession:
    parser: str
    parser_version: str
    session_id: str | None          # provenance session id (None for local-chatsessions)
    workspace_path: str | None
    selected_model: str | None
    session_start: str | None
    producer: str | None
    host: str                       # "vscode" | "copilot-cli" | "unknown"
    events: list[dict] = field(default_factory=list)
    records: list[Record] = field(default_factory=list)
    new_offset: int = 0
    stats: ParseStats = field(default_factory=ParseStats)
    suspect: bool = False
    provenance_quality: str = "full"  # "full" | "message-only" (DESIGN §8)
    harness_session_id: str | None = None   # id as stored by the harness (filename stem etc.)
