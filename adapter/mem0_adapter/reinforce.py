"""Capture-time reinforcement entry points."""
from __future__ import annotations


def run_pass(cfg, *, new_memories, **kwargs) -> dict:
    if not (getattr(cfg, "reinforce", {}) or {}).get("enabled", False) or not new_memories:
        return {"reinforced": 0, "archived_ids": [], "edges": 0}
    raise NotImplementedError("reinforcement pass is not implemented yet")


def observe_recalls(cfg, *, skip_ids=(), **kwargs) -> dict:
    if not (getattr(cfg, "reinforce", {}) or {}).get("enabled", False):
        return {"observed": 0}
    raise NotImplementedError("recall-observed refresh is not implemented yet")


__all__ = ["run_pass", "observe_recalls"]
