"""Deterministic consolidation eligibility rules."""
from __future__ import annotations

from mem0_adapter import entities


def archive_eligible_sources(sources: list[dict]) -> list[str]:
    eligible = []
    for source in sources:
        meta = source.get("metadata") or {}
        if meta.get("verbatim") or meta.get("memory_source") == "memory_add":
            continue
        text = str(source.get("memory") or source.get("text") or "")
        supplied = source.get("entities")
        count = len(supplied) if supplied is not None else len(entities.extract(text))
        if count < 3:
            eligible.append(str(source.get("id")))
    return eligible


__all__ = ["archive_eligible_sources"]
