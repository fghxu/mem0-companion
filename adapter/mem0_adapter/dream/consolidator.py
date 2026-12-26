"""Deterministic consolidation eligibility rules."""
from __future__ import annotations

from mem0_adapter import entities


def archive_eligible_sources(sources: list[dict]) -> list[str]:
    eligible = []
    for source in sources:
        payload = source.get("payload") if isinstance(source.get("payload"), dict) else source
        metadata = payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {}
        meta = {**payload, **metadata}
        if meta.get("verbatim") or meta.get("memory_source") == "memory_add":
            continue
        text = str(payload.get("data") or payload.get("memory") or payload.get("text") or "")
        supplied = source.get("entities", meta.get("entities"))
        count = len(supplied) if supplied is not None else len(entities.extract(text))
        if count < 3:
            eligible.append(str(source.get("id") or source.get("memory_id") or payload.get("memory_id") or ""))
    return [value for value in eligible if value]


__all__ = ["archive_eligible_sources"]
