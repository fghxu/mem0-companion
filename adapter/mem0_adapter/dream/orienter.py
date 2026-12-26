"""Deterministic orientation index construction."""
from __future__ import annotations

from datetime import datetime, timezone

from mem0_adapter import entities


def _payload(point: dict) -> dict:
    payload = point.get("payload")
    return payload if isinstance(payload, dict) else point


def _meta(point: dict) -> dict:
    payload = _payload(point)
    metadata = payload.get("metadata")
    return {**payload, **metadata} if isinstance(metadata, dict) else payload


def _active(point: dict) -> bool:
    meta = _meta(point)
    return not meta.get("archived") and meta.get("origin") != "dream"


def build_index(
    cfg, *, sessions: list[dict], points: list[dict], llm_bullets: list[dict],
    standing_constraints: list[dict] | None = None,
    project_summaries: list[dict] | None = None,
    topic_labels: dict[str, str] | None = None, run_id: str | None = None,
    generator: str | None = None,
) -> dict:
    """Build the version-2 orientation index from owned, active memories.

    LLM output is only a source of cited bullets and labels.  Project activity and
    topic counts remain deterministic so ``--no-llm`` has a useful, stable result.
    """
    dream = getattr(cfg, "dream", {}) or {}
    now = datetime.now(timezone.utc)
    window = int(dream.get("active_project_window_days", 30))
    owned = {
        str(point.get("id")) for point in points
        if _meta(point).get("user_id") == cfg.user_id and _active(point)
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
        except (TypeError, ValueError):
            continue
        key = str(session.get("project_id") or session.get("workspace_path") or "unknown")
        entry = grouped.setdefault(key, {
            "project_id": session.get("project_id"), "workspace_path": session.get("workspace_path"),
            "last_session_at": session.get("session_start"), "session_count": 0,
            "titles": [], "citations": [],
        })
        entry["session_count"] += 1
        entry["last_session_at"] = max(entry["last_session_at"] or "", str(session.get("session_start") or ""))
        entry["citations"].extend(sorted(memory_ids & owned))
        if session.get("title"):
            entry["titles"].insert(0, str(session["title"]))
    summaries = {str(item.get("project_id")): item for item in project_summaries or []}
    projects = []
    for entry in sorted(grouped.values(), key=lambda item: item["last_session_at"] or "", reverse=True)[:5]:
        entry["titles"] = entry["titles"][:3]
        entry["citations"] = sorted(set(entry["citations"]))[:5]
        summary = summaries.get(str(entry.get("project_id")))
        entry["summary"] = (summary or {}).get("summary") or (entry["titles"][0] if entry["titles"] else "")
        if summary and summary.get("citations"):
            entry["citations"] = [str(value) for value in summary["citations"]]
        projects.append(entry)
    tag_counts: dict[str, int] = {}
    tag_entities: dict[str, dict[str, int]] = {}
    tag_categories: dict[str, str] = {}
    for point in points:
        if not _active(point) or _meta(point).get("user_id") != cfg.user_id:
            continue
        meta = _meta(point)
        tags = meta.get("tags") or []
        if isinstance(tags, str):
            tags = [tags]
        categories = meta.get("categories") or []
        if isinstance(categories, str):
            categories = [categories]
        for tag in tags:
            tag = str(tag).lower().lstrip("#")
            if not tag:
                continue
            tag_counts[tag] = tag_counts.get(tag, 0) + 1
            counts = tag_entities.setdefault(tag, {})
            text = str(_payload(point).get("data") or point.get("memory") or point.get("text") or "")
            for entity in entities.extract(text):
                counts[entity] = counts.get(entity, 0) + 1
            if categories:
                tag_categories[tag] = str(categories[0])
    labels = topic_labels or {}
    topics = []
    for tag, count in sorted(tag_counts.items(), key=lambda item: (-item[1], item[0]))[:25]:
        if count < 2:
            continue
        keywords = [tag, *[entity for entity, _ in sorted(tag_entities[tag].items(), key=lambda item: (-item[1], item[0]))[:2]]]
        topics.append({
            "topic": labels.get(tag) or tag, "tags": [tag], "keywords": keywords,
            "category": tag_categories.get(tag), "memory_count": count,
            "wiki_slug": tag if (dream.get("wiki_enabled") and count >= 3) else None,
        })
    active_ids = {
        str(point.get("id")) for point in points
        if _active(point) and _meta(point).get("user_id") == cfg.user_id
        and _meta(point).get("origin") != "dream"
    }

    def cited(items: list[dict]) -> list[dict]:
        kept = []
        for item in items:
            if not isinstance(item, dict):
                continue
            citations = item.get("citations") or []
            if isinstance(citations, str):
                citations = [citations]
            citations = [str(value) for value in citations if value]
            if citations and set(citations) <= active_ids:
                kept.append({**item, "citations": citations})
        return kept

    return {
        "schema_version": 2, "user_id": cfg.user_id,
        "generated_at": now.isoformat(timespec="seconds"),
        "dream_run_id": run_id,
        "generator": generator or "dream",
        "user_profile": cited(llm_bullets), "active_projects": projects,
        "standing_constraints": cited(standing_constraints or []),
        "topic_triggers": topics,
    }


__all__ = ["build_index"]
