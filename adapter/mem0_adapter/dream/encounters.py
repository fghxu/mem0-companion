"""Deterministic encounter aggregates shared by Dream runtime and validation."""
from __future__ import annotations

COUNTED_SOURCES = {"capture_dedupe", "recall_observed", "recall_verified", "dream_merge"}


def _payload(record: dict | None) -> dict:
    if not record:
        return {}
    payload = record.get("payload")
    return payload if isinstance(payload, dict) else record


def _meta(record: dict | None, provenance: dict | None = None) -> dict:
    payload = _payload(record)
    metadata = payload.get("metadata")
    merged = {**payload, **metadata} if isinstance(metadata, dict) else dict(payload)
    provenance = provenance if isinstance(provenance, dict) else record.get("provenance") if isinstance(record, dict) else None
    if isinstance(provenance, dict):
        merged.update(provenance)
    return merged


def counted(encounter: dict) -> bool:
    return bool(encounter.get("counted")) and encounter.get("encounter_source", encounter.get("source")) in COUNTED_SOURCES


def origin(record: dict | None, provenance: dict | None = None, state: dict | None = None) -> dict:
    meta = _meta(record, provenance)
    state = state or {}
    return {
        "machine_id": (
            meta.get("machine_id") or meta.get("machine")
            or state.get("owner_machine_id")
        ),
        "session_id": meta.get("session_id") or state.get("origin_session_id"),
        "session_start": (
            meta.get("session_start") or state.get("origin_session_start")
            or meta.get("first_seen_at") or meta.get("created_at")
        ),
    }


def atomic_aggregate(
    record: dict | None,
    *,
    provenance: dict | None = None,
    state: dict | None = None,
    encounters=(),
) -> dict:
    """Apply DRM-2.9 to one atomic memory, excluding its origin pair."""
    meta = _meta(record, provenance)
    memory_id = str(record.get("id") or record.get("memory_id") or "") if isinstance(record, dict) else ""
    if not memory_id:
        return {
            "encounter_count": int(meta.get("encounter_count") or 1),
            "first_seen_at": meta.get("first_seen_at"),
            "last_seen_at": meta.get("last_seen_at"),
        }
    origin_row = origin(record, provenance, state)
    origin_pair = (origin_row.get("machine_id"), origin_row.get("session_id"))
    pairs = set()
    dates = []
    for encounter in encounters:
        if not counted(encounter) or (
            encounter.get("memory_id") is not None
            and str(encounter.get("memory_id")) != memory_id
        ):
            continue
        pair = (encounter.get("machine_id"), encounter.get("session_id"))
        if pair != origin_pair:
            pairs.add(pair)
        if encounter.get("seen_at"):
            dates.append(str(encounter["seen_at"]))
    first_values = [
        value for value in (
            origin_row.get("session_start"), meta.get("first_seen_at"), *dates
        ) if value
    ]
    last_values = [value for value in (origin_row.get("session_start"), *dates) if value]
    return {
        "encounter_count": 1 + len(pairs),
        "first_seen_at": min(first_values) if first_values else None,
        "last_seen_at": max(last_values) if last_values else None,
    }


def artifact_aggregate(parents: list[dict], encounters=()) -> dict:
    """Apply Stage 10 artifact construction rules from architecture 9.11."""
    parent_ids = {
        str(parent.get("id") or parent.get("memory_id") or "")
        for parent in parents
    }
    parent_ids.discard("")
    origin_sessions = set()
    first_values = []
    last_values = []
    for parent in parents:
        meta = _meta(parent)
        session_id = str(meta.get("session_id") or "")
        if session_id:
            origin_sessions.add(session_id)
        first_values.extend(
            str(value) for value in (meta.get("first_seen_at"), meta.get("session_start")) if value
        )
        last_values.extend(
            str(value) for value in (meta.get("last_seen_at"), meta.get("session_start")) if value
        )
    encounter_sessions = set(origin_sessions)
    for encounter in encounters:
        if not counted(encounter) or (
            encounter.get("memory_id") is not None
            and str(encounter.get("memory_id")) not in parent_ids
        ):
            continue
        session_id = str(encounter.get("session_id") or "")
        if session_id:
            encounter_sessions.add(session_id)
        if encounter.get("seen_at"):
            first_values.append(str(encounter["seen_at"]))
            last_values.append(str(encounter["seen_at"]))
    return {
        "source_memory_count": max(1, len(parent_ids)),
        "source_session_count": max(1, len(origin_sessions)),
        "encounter_count": max(1, len(encounter_sessions)),
        "first_seen_at": min(first_values) if first_values else None,
        "last_seen_at": max(last_values) if last_values else None,
    }


__all__ = ["COUNTED_SOURCES", "atomic_aggregate", "artifact_aggregate", "counted", "origin"]
