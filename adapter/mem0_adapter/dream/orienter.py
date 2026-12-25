"""Deterministic orientation index construction."""
from __future__ import annotations

from datetime import datetime, timezone

from mem0_adapter import entities


def _active(point: dict) -> bool:
    meta = point.get("metadata") or {}
    return not meta.get("archived") and meta.get("origin") != "dream"


def build_index(cfg, *, sessions: list[dict], points: list[dict], llm_bullets: list[dict]) -> dict:
    dream = getattr(cfg, "dream", {}) or {}
    now = datetime.now(timezone.utc)
    window = int(dream.get("active_project_window_days", 30))
    owned = {
        str(point.get("id")) for point in points
        if (point.get("metadata") or {}).get("user_id") == cfg.user_id and _active(point)
    }
    grouped: dict[str, dict] = {}
    for session in sessions:
        memory_ids = {str(value) for value in session.get("memory_ids") or []}
        if not memory_ids & owned:
            continue
        try:
            started = datetime.fromisoformat(str(session.get("session_start") or "").replace("Z", "+00:00"))
            if started.tzinfo is None:
                started = started.replace(tzinfo=timezone.utc)
            if (now - started).total_seconds() > window * 86400:
                continue
        except ValueError:
            continue
        key = str(session.get("project_id") or session.get("workspace_path") or "unknown")
        entry = grouped.setdefault(key, {
            "project_id": session.get("project_id"), "workspace_path": session.get("workspace_path"),
            "last_session_at": session.get("session_start"), "session_count": 0,
            "titles": [], "citations": [],
        })
        entry["session_count"] += 1
        entry["last_session_at"] = max(entry["last_session_at"] or "", str(session.get("session_start") or ""))
        if session.get("title"):
            entry["titles"].insert(0, str(session["title"]))
    projects = []
    for entry in sorted(grouped.values(), key=lambda item: item["last_session_at"] or "", reverse=True)[:5]:
        entry["summary"] = entry["titles"][0] if entry["titles"] else ""
        entry["titles"] = entry["titles"][:3]
        projects.append(entry)
    tag_counts: dict[str, int] = {}
    tag_entities: dict[str, dict[str, int]] = {}
    tag_categories: dict[str, str] = {}
    for point in points:
        if not _active(point) or (point.get("metadata") or {}).get("user_id") != cfg.user_id:
            continue
        meta = point.get("metadata") or {}
        tags = meta.get("tags") or []
        if isinstance(tags, str):
            tags = [tags]
        for tag in tags:
            tag = str(tag).lower()
            tag_counts[tag] = tag_counts.get(tag, 0) + 1
            counts = tag_entities.setdefault(tag, {})
            for entity in entities.extract(str(point.get("memory") or point.get("text") or "")):
                counts[entity] = counts.get(entity, 0) + 1
            categories = meta.get("categories") or []
            if categories:
                tag_categories[tag] = str(categories[0])
    topics = []
    for tag, count in sorted(tag_counts.items(), key=lambda item: (-item[1], item[0]))[:25]:
        if count < 2:
            continue
        keywords = [tag, *[entity for entity, _ in sorted(tag_entities[tag].items(), key=lambda item: (-item[1], item[0]))[:2]]]
        topics.append({
            "topic": tag, "tags": [tag], "keywords": keywords,
            "category": tag_categories.get(tag), "memory_count": count, "wiki_slug": None,
        })
    active_ids = {
        str(point.get("id")) for point in points
        if _active(point) and (point.get("metadata") or {}).get("user_id") == cfg.user_id
        and (point.get("metadata") or {}).get("origin") != "dream"
    }
    bullets = [
        bullet for bullet in llm_bullets
        if bullet.get("citations") and set(bullet["citations"]) <= active_ids
    ]
    return {
        "schema_version": 2, "user_id": cfg.user_id,
        "generated_at": now.isoformat(timespec="seconds"), "generator": "dream",
        "user_profile": bullets, "active_projects": projects,
        "standing_constraints": [], "topic_triggers": topics,
    }


__all__ = ["build_index"]
