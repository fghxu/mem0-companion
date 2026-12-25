"""Capture-time reinforcement and recall-observed refresh."""
from __future__ import annotations

from mem0_adapter import entities, ledger, locks, payload_ops


def _enabled(cfg) -> bool:
    return bool((getattr(cfg, "reinforce", {}) or {}).get("enabled", False))


def _filters(cfg, repo) -> dict:
    filters = {"user_id": cfg.user_id}
    if (cfg.reinforce.get("scope") == "project") and getattr(repo, "project_id", None):
        filters["project_id"] = repo.project_id
    return filters


def _injected(store, repo, session_id) -> set[str]:
    if store is None or repo is None:
        return set()
    try:
        return {
            str(item.get("id")) for item in store.injected_memories(
                session_id, repo.identity
            )
            if item.get("id") and not str(item.get("id")).startswith("orientation:")
        }
    except Exception:
        return set()


def _user_messages(messages) -> list[str]:
    return [
        str(message.get("content") or "")
        for message in messages or ()
        if isinstance(message, dict) and message.get("role") == "user"
    ]


def _created(registry, memory_id: str, candidate: dict) -> str:
    try:
        row = registry.get_memory(memory_id)
    except Exception:
        row = None
    return (row or {}).get("created_at") or candidate.get("created_at") or ""


def _older(candidate: dict, new_id: str, new_created: str, registry) -> bool:
    candidate_id = str(candidate.get("id"))
    candidate_created = _created(registry, candidate_id, candidate)
    if candidate_created and new_created and candidate_created != new_created:
        return candidate_created < new_created
    return candidate_id < new_id


def _origin(registry, payload: dict) -> dict:
    try:
        row = registry.session_for_memory(str(payload.get("id") or ""))
    except Exception:
        row = None
    row = row or {}
    return {
        "machine_id": row.get("machine_id") or payload.get("machine"),
        "session_id": row.get("session_id") or payload.get("session_id"),
        "session_start": (
            row.get("session_start") or payload.get("session_start")
            or payload.get("created_at")
        ),
    }


def _state_fields(origin: dict, aggregate) -> dict:
    return {
        "kind": "atomic",
        "owner_machine_id": origin.get("machine_id"),
        "origin_session_id": origin.get("session_id"),
        "origin_session_start": origin.get("session_start"),
        "first_seen_at": aggregate.first_seen_at,
        "last_seen_at": aggregate.last_seen_at,
        "encounter_count": aggregate.encounter_count,
        "archived": 0,
        "dream_state": "active",
    }


def _refresh_survivor(
    cfg, led, registry, survivor_id: str, payload: dict, *,
    machine_id: str, session_id: str, session_start: str,
    source: str, new_memory_id: str | None = None,
) -> None:
    counted = source != "recall_echo"
    led.add_encounter(
        survivor_id, machine_id, session_id, seen_at=session_start,
        source=source, counted=counted, new_memory_id=new_memory_id,
    )
    origin = _origin(registry, payload)
    aggregate = led.aggregate(
        survivor_id, origin=origin, payload_first_seen_at=payload.get("first_seen_at")
    )
    payload_ops.patch_payload(
        cfg, survivor_id, aggregate.payload_fields(reset_decay=counted), lock_held=True
    )
    led.upsert_state(survivor_id, **_state_fields(origin, aggregate))


def run_pass(
    cfg, *, new_memories, session_id, machine_id, session_start, messages,
    store, repo, searcher,
) -> dict:
    if not _enabled(cfg) or not new_memories:
        return {"reinforced": 0, "archived_ids": [], "edges": 0}
    led = ledger.open_ledger(cfg)
    from mem0_adapter import federation

    registry = federation.open_federated_registry(cfg)
    archived_ids: list[str] = []
    reinforced_ids: list[str] = []
    reinforced = 0
    edge_count = 0
    try:
        new_ids = {str(item["id"]) for item in new_memories}
        injected = _injected(store, repo, session_id)
        user_messages = _user_messages(messages)
        for item in new_memories:
            new_id = str(item["id"])
            text = str(item.get("text") or "")
            new_payload = payload_ops.get_points(cfg, [new_id]).get(new_id) or {}
            candidates = searcher.search_similar(
                text, filters=_filters(cfg, repo),
                limit=cfg.reinforce["max_candidates"],
                threshold=cfg.reinforce["cosine"], exclude_archived=True,
                exclude_origins=("dream",),
            )
            new_created = _created(registry, new_id, new_payload)
            survivor = None
            for candidate in sorted(candidates, key=lambda value: value.get("score", 0), reverse=True):
                candidate_id = str(candidate.get("id") or "")
                if not candidate_id or candidate_id in new_ids:
                    continue
                if not _older(candidate, new_id, new_created, registry):
                    continue
                candidate_text = str(candidate.get("memory") or "")
                if entities.conflicts(text, candidate_text):
                    led.add_edge(new_id, "possible_conflict", candidate_id)
                    edge_count += 1
                    continue
                survivor = candidate
                break
            if survivor is None:
                continue
            survivor_id = str(survivor["id"])
            with locks.qdrant_write_lock(cfg, cfg.reinforce["lock_timeout_seconds"]):
                points = payload_ops.get_points(cfg, [new_id, survivor_id])
                new_payload = points.get(new_id)
                survivor_payload = points.get(survivor_id)
                if (
                    new_payload is None or survivor_payload is None
                    or new_payload.get("archived") is True
                    or survivor_payload.get("archived") is True
                ):
                    continue
                source = (
                    "capture_dedupe"
                    if survivor_id not in injected
                    or entities.user_evidence(user_messages, str(survivor_payload.get("data") or ""))
                    else "recall_echo"
                )
                _refresh_survivor(
                    cfg, led, registry, survivor_id, survivor_payload,
                    machine_id=machine_id, session_id=session_id,
                    session_start=session_start, source=source, new_memory_id=new_id,
                )
                reinforced += 1
                reinforced_ids.append(survivor_id)
                if not entities.new_entities(text, str(survivor_payload.get("data") or "")):
                    payload_ops.patch_payload(
                        cfg, new_id,
                        {"archived": True, "dream_state": "deduped", "superseded_by": survivor_id},
                        lock_held=True,
                    )
                    led.upsert_state(
                        new_id, kind="atomic", archived=1, dream_state="deduped",
                        superseded_by=survivor_id,
                    )
                    archived_ids.append(new_id)
                else:
                    led.add_edge(new_id, "recurrence_of", survivor_id)
                    edge_count += 1
        return {
            "reinforced": reinforced, "archived_ids": archived_ids, "edges": edge_count,
            "reinforced_ids": reinforced_ids,
        }
    finally:
        registry.close()
        led.close()


def observe_recalls(
    cfg, *, session_id, machine_id, session_start, messages, store, repo, skip_ids,
) -> dict:
    if not _enabled(cfg) or not cfg.reinforce.get("recall_observed", True):
        return {"observed": 0}
    if store is None or repo is None:
        return {"observed": 0}
    led = ledger.open_ledger(cfg)
    from mem0_adapter import federation

    registry = federation.open_federated_registry(cfg)
    observed = 0
    try:
        user_messages = _user_messages(messages)
        injected = store.injected_memories(session_id, repo.identity)
        for item in injected:
            memory_id = str(item.get("id") or "")
            if not memory_id or memory_id.startswith("orientation:") or memory_id in set(skip_ids):
                continue
            if not entities.user_evidence(user_messages, str(item.get("memory") or "")):
                continue
            points = payload_ops.get_points(cfg, [memory_id])
            payload = points.get(memory_id)
            if payload is None or payload.get("archived") is True or payload.get("origin") == "dream":
                continue
            with locks.qdrant_write_lock(cfg, cfg.reinforce["lock_timeout_seconds"]):
                current = payload_ops.get_points(cfg, [memory_id]).get(memory_id)
                if current is None or current.get("archived") is True or current.get("origin") == "dream":
                    continue
                _refresh_survivor(
                    cfg, led, registry, memory_id, current,
                    machine_id=machine_id, session_id=session_id,
                    session_start=session_start, source="recall_observed",
                )
                observed += 1
        return {"observed": observed}
    finally:
        registry.close()
        led.close()


__all__ = ["run_pass", "observe_recalls"]
