"""Read-only quiescence checks across harness data directories."""
from __future__ import annotations

import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path

from mem0_adapter import federation


def _data_dirs(cfg) -> list[Path]:
    primary = Path(cfg.data_dir)
    return [primary, *federation.discover_sibling_data_dirs(primary)]


def _recent_event(data_dir: Path, cutoff: float) -> bool:
    path = data_dir / "evidence.sqlite3"
    if not path.is_file():
        return False
    try:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            row = con.execute("SELECT MAX(created_at) FROM events").fetchone()
        finally:
            con.close()
        if not row or not row[0]:
            return False
        stamp = datetime.fromisoformat(str(row[0]).replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        return stamp.timestamp() > cutoff
    except (sqlite3.Error, OSError, ValueError):
        return False


def _recent_running(data_dir: Path, cutoff: float) -> bool:
    pending = data_dir / "pending"
    try:
        for path in pending.glob("*.running"):
            if path.stat().st_mtime > cutoff:
                return True
    except OSError:
        pass
    return False


def check(cfg, trigger: str = "idle", force: bool = False, *, now: float | None = None) -> str | None:
    if force:
        return None
    now = time.time() if now is None else now
    dream = getattr(cfg, "dream", {}) or {}
    quiet = int(dream.get("scheduled_quiet_seconds" if trigger == "scheduled" else "idle_quiet_seconds", 300))
    for data_dir in _data_dirs(cfg):
        if _recent_running(data_dir, now - 120) or _recent_event(data_dir, now - quiet):
            return "DEFERRED_BUSY"
    return None


__all__ = ["check"]
