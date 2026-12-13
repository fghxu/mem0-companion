"""Codex JSONL transcript parser (Phase 4 stub, DESIGN §8).

Phase 1 registers the format so registry rows and capture_context can name it;
full parsing (normalized-v1 archive) lands with Phase 4 (TC-HAR-10).
"""
from __future__ import annotations

from pathlib import Path

from ._types import ParsedSession, ParseStats

PARSER_ID = "codex-jsonl"
PARSER_VERSION = "0"


def parse(target: Path, start_offset: int = 0) -> ParsedSession:
    """Not implemented until Phase 4; fails loud rather than silently capturing nothing."""
    raise NotImplementedError(
        "codex-jsonl parsing arrives with Phase 4 (UNIVERSAL-MEMORY-DESIGN §8)"
    )


__all__ = ["PARSER_ID", "PARSER_VERSION", "parse"]
