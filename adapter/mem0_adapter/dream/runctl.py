"""Plan-mode and run-control helpers."""
from __future__ import annotations

from datetime import datetime, timezone


def plan_only(cfg, *, proposals: list[dict], cluster_key: str = "") -> dict:
    return {
        "status": "PLANNED", "qdrant_writes": 0,
        "ledger_writes_outside": {"dream_runs", "dream_proposals"},
        "llm_calls": 0, "cache_hit": bool(cluster_key), "proposals": proposals,
    }


def new_run_id(*, now: datetime | None = None) -> str:
    import secrets

    now = now or datetime.now(timezone.utc)
    return f"dream-{now.strftime('%Y%m%dT%H%M%SZ')}-{secrets.token_hex(3)}"


def run_guard(cfg) -> str | None:
    from mem0_adapter import locks

    try:
        with locks.dream_lock(cfg):
            return None
    except locks.LockTimeout:
        return "skipped: already-running"


__all__ = ["plan_only", "new_run_id", "run_guard"]
