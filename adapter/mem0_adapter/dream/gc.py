"""Retention-gated Dream garbage collection."""
from __future__ import annotations


class GcDisabled(RuntimeError):
    pass


def run_gc(cfg, *, qdrant=None) -> dict:
    if not (getattr(cfg, "dream", {}) or {}).get("allow_hard_delete", False):
        raise GcDisabled("dream gc requires dream.allow_hard_delete=true")
    return {"status": "disabled"}


__all__ = ["GcDisabled", "run_gc"]
