"""Stage 1 collection helpers and watermark handling."""
from __future__ import annotations


def deferred_watermark(*, run_started_at: str, deferred_min_at: str | None) -> str:
    if not deferred_min_at:
        return run_started_at
    return min(run_started_at, deferred_min_at)


__all__ = ["deferred_watermark"]
