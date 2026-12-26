"""Field-level rollback and crash-recovery inversion."""
from __future__ import annotations

from datetime import datetime, timezone


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def invert_fields(current: dict, changes: dict) -> dict:
    restored = {}
    conflicts = []
    for field, pair in changes.items():
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            continue
        before, after = pair
        if current.get(field) == after:
            if before != after:
                restored[field] = before
        elif current.get(field) == before:
            continue
        else:
            conflicts.append(field)
    return {"fields": restored, "conflicts": conflicts}


__all__ = ["invert_fields"]
