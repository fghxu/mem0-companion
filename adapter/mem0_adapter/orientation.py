"""Orientation index reader/renderer (standard library only)."""
from __future__ import annotations

import json
import re
from pathlib import Path


def safe_user_id(user_id: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "_", str(user_id or ""))


def index_path(cfg) -> Path:
    return Path(cfg.shared_dir) / "dream" / f"dream-index.{safe_user_id(cfg.user_id)}.json"


def load_index(cfg) -> dict | None:
    path = index_path(cfg)
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(value, dict) or value.get("schema_version") != 2:
        return None
    if value.get("user_id") != cfg.user_id:
        return None
    return value


__all__ = ["safe_user_id", "index_path", "load_index"]
