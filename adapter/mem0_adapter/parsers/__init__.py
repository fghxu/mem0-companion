"""Parser registry (DESIGN §7.3).

Every registry row stores `parser` + `parser_version`. Adding a format (phase 2:
company-PC variants) = new module + registry row, no pipeline change (ADR-011).
`local-chatsessions` is backfill-only (TC-PAR-10).
"""
from __future__ import annotations

from . import claude_code_jsonl, codex_jsonl, copilot_events, local_chatsessions
from ._types import ParseStats, ParsedSession, Record

PARSERS = {
    copilot_events.PARSER_ID: copilot_events,
    local_chatsessions.PARSER_ID: local_chatsessions,
    # Phase 1 registration; full parsing arrives with Phases 3/4.
    claude_code_jsonl.PARSER_ID: claude_code_jsonl,
    codex_jsonl.PARSER_ID: codex_jsonl,
}

BACKFILL_ONLY = {local_chatsessions.PARSER_ID}


def get_parser(name: str):
    return PARSERS[name]  # KeyError for unknown (TC-PAR-01)


def resolve_parser(name: str, origin: str):
    """Guard parser/source mismatch: backfill-only parsers rejected for live capture."""
    parser = get_parser(name)
    if origin == "live" and name in BACKFILL_ONLY:
        raise ValueError(
            f"parser {name!r} is backfill-only; live capture must not use it (TC-PAR-10)"
        )
    return parser


__all__ = [
    "PARSERS",
    "ParseStats",
    "ParsedSession",
    "Record",
    "copilot_events",
    "get_parser",
    "local_chatsessions",
    "resolve_parser",
]
