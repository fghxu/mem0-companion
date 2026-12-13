"""Claude Code JSONL transcript parser (Phase 3 stub, DESIGN §8).

Phase 1 registers the format so registry rows and capture_context can name it;
full parsing lands with Phase 3 (TC-HAR-09).
"""
from __future__ import annotations

from pathlib import Path

from ._types import ParsedSession, ParseStats

PARSER_ID = "claude-code-jsonl"
PARSER_VERSION = "0"


def parse(target: Path, start_offset: int = 0) -> ParsedSession:
    """Not implemented until Phase 3; fails loud rather than silently capturing nothing."""
    raise NotImplementedError(
        "claude-code-jsonl parsing arrives with Phase 3 (UNIVERSAL-MEMORY-DESIGN §8)"
    )


__all__ = ["PARSER_ID", "PARSER_VERSION", "parse"]
