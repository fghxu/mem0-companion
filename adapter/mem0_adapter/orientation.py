"""Orientation index reader, renderer and delete propagation (stdlib only)."""
from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path

HEADER_PREFIX = "Mem0 recalled memories (orientation, curated "
HEADER_PINS = "Mem0 recalled memories (orientation, operator pins):"
TOPIC_INSTRUCTION = (
    "- Memory topics (call memory_search with these tags and your cwd "
    "when they appear in tool output):"
)


def safe_user_id(user_id: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "_", str(user_id or ""))


def index_path(cfg) -> Path:
    return Path(cfg.shared_dir) / "dream" / f"dream-index.{safe_user_id(cfg.user_id)}.json"


def load_index(cfg) -> dict | None:
    try:
        value = json.loads(index_path(cfg).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(value, dict) or value.get("schema_version") != 2:
        return None
    if isinstance(value.get("schema_version"), bool) or value.get("user_id") != cfg.user_id:
        return None
    return value


def topic_keywords(index: dict | None) -> set[str]:
    if not index:
        return set()
    words: set[str] = set()
    for topic in index.get("topic_triggers") or []:
        if not isinstance(topic, dict):
            continue
        for key in ("tags", "keywords"):
            values = topic.get(key) or []
            if isinstance(values, str):
                values = [values]
            words.update(str(value).lower() for value in values if str(value))
    return words


def _text(item) -> str:
    return str(item.get("text") or "") if isinstance(item, dict) else str(item or "")


def _citations(item) -> set[str]:
    if not isinstance(item, dict):
        return set()
    values = item.get("citations") or []
    if isinstance(values, str):
        values = [values]
    return {str(value) for value in values if value}


def _parse(value) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed


def _short_project(project: dict) -> str:
    project_id = str(project.get("project_id") or "unknown")
    return project_id.rstrip("/").split("/")[-1] or project_id


def _project_line(project: dict) -> str:
    workspace = str(project.get("workspace_path") or "unknown")
    parts = [part for part in workspace.replace("/", "\\").split("\\") if part]
    tail = "\\".join(parts[-2:]) if parts else "unknown"
    date = str(project.get("last_session_at") or "")[:10] or "unknown"
    summary = str(project.get("summary") or project.get("last_title") or "")
    return f"{_short_project(project)} ({tail}, last {date}): {summary}"


def _topic_entry(topic: dict) -> str:
    tags = topic.get("tags") or []
    tag = str(tags[0]) if tags else str(topic.get("topic") or "topic")
    return f"#{tag} {topic.get('topic') or 'topic'} ({topic.get('memory_count') or 0})"


def _bullet(text: str) -> str:
    text = str(text or "")
    return text if len(text) <= 600 else text[:597] + "..."


def _render_sections(cfg, index: dict | None, compact: bool):
    dream = getattr(cfg, "dream", {}) or {}
    pins = dream.get("orientation_pins") or {}
    user_pins = [str(value) for value in pins.get("user_profile") or []]
    constraint_pins = [str(value) for value in pins.get("standing_constraints") or []]
    index = index or {}
    users = user_pins + [_text(item) for item in index.get("user_profile") or []]
    constraints = constraint_pins + [_text(item) for item in index.get("standing_constraints") or []]
    now = datetime.now(timezone.utc)
    window = int(dream.get("active_project_window_days", 30))
    projects = []
    for project in index.get("active_projects") or []:
        if not isinstance(project, dict):
            continue
        last = _parse(project.get("last_session_at"))
        if last is not None and (now - last).total_seconds() > window * 86400:
            continue
        projects.append(project)
    topics = [topic for topic in index.get("topic_triggers") or [] if isinstance(topic, dict)]
    if compact:
        projects = projects[:2]
        constraints = []
    else:
        projects = projects[:5]
        constraints = constraints[:5]
        topics = topics[:25]
    return users, projects, constraints, topics


def _lines_for(users, projects, constraints, topics, compact: bool) -> list[str]:
    lines: list[str] = []
    if users:
        lines.append(_bullet("- User: " + "; ".join(users)))
    if projects:
        lines.append(_bullet("- Active projects: " + _project_line(projects[0])))
        lines.extend(_bullet("  " + _project_line(project)) for project in projects[1:])
    if constraints:
        lines.append(_bullet("- Standing constraints: " + constraints[0]))
        lines.extend(_bullet("  " + value) for value in constraints[1:])
    if topics:
        lines.append(TOPIC_INSTRUCTION)
        lines.append(_bullet("  " + ", ".join(_topic_entry(topic) for topic in topics)))
    return lines


def build_block(cfg, index: dict | None, *, compact: bool) -> list[str]:
    dream = getattr(cfg, "dream", {}) or {}
    pins = dream.get("orientation_pins") or {}
    has_pins = bool(pins.get("user_profile") or pins.get("standing_constraints"))
    if index is None and not has_pins:
        return []
    if index is None:
        header = HEADER_PINS
    else:
        generated = _parse(index.get("generated_at"))
        stale = False
        if generated is not None:
            age = (datetime.now(timezone.utc) - generated).total_seconds() / 86400
            stale = age > int(dream.get("orientation_max_age_days", 30))
        date = str(index.get("generated_at") or "")[:10] or datetime.now(timezone.utc).strftime("%Y-%m-%d")
        marker = "stale, " if stale else ""
        header = f"{HEADER_PREFIX}{marker}{date}):"
    users, projects, constraints, topics = _render_sections(cfg, index, compact)
    budget = int(dream.get("orientation_compact_chars" if compact else "orientation_max_chars", 900 if compact else 1800))
    while True:
        lines = _lines_for(users, projects, constraints, topics, compact)
        block = "\n".join([header, *lines])
        if len(block) <= budget:
            return [header, *lines]
        if topics and len(topics) > 1:
            topics.pop()
        elif constraints and len(constraints) > 3:
            constraints = constraints[:3]
        elif projects and len(projects) > 3:
            projects = projects[:3]
        elif len(users) > 3:
            users = users[:3]
        else:
            break
    lines = _lines_for(users, projects, constraints, topics, compact)
    if not lines:
        return [header[:budget]]
    remaining = budget - len(header) - 1
    if remaining <= 0:
        return [header[:budget]]
    fitted: list[str] = []
    used = len(header) + 1
    for line in lines:
        available = budget - used - (1 if fitted else 0)
        if available <= 0:
            break
        if len(line) > available:
            line = line[:max(0, available - 3)] + "..." if available > 3 else line[:available]
        fitted.append(line)
        used += len(line) + 1
    return [header, *fitted]


def register_lines(store, session_id: str, repo_id: str, lines: list[str]) -> None:
    if not lines:
        return
    store.mark_injected(session_id, repo_id, [
        {
            "id": "orientation:" + hashlib.sha1(str(line).encode("utf-8")).hexdigest()[:8],
            "memory": str(line), "score": None,
        }
        for line in lines
    ])


def set_post_compact_flag(store, session_id: str) -> None:
    from datetime import datetime, timezone

    store.set_setting(
        f"mem0.post_compact:{session_id}",
        datetime.now(timezone.utc).isoformat(timespec="seconds"),
    )


def pop_post_compact_flag(store, session_id: str) -> bool:
    key = f"mem0.post_compact:{session_id}"
    if not store.setting(key):
        return False
    store.set_setting(key, "")
    return True


def rewrite_without(cfg, memory_ids: set[str], *, lock_held: bool = False) -> bool:
    from mem0_adapter import locks

    index = load_index(cfg)
    if index is None:
        return False
    removed = {str(value) for value in memory_ids}

    def _rewrite() -> None:
        for key in ("user_profile", "standing_constraints", "active_projects"):
            index[key] = [
                item for item in index.get(key) or []
                if not (_citations(item) & removed)
            ]
        path = index_path(cfg)
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(path.name + ".tmp")
        temporary.write_text(json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temporary, path)

    try:
        if lock_held:
            _rewrite()
        else:
            with locks.qdrant_write_lock(cfg, 5.0):
                _rewrite()
        return True
    except (locks.LockTimeout, OSError, ValueError):
        return False


__all__ = [
    "safe_user_id", "index_path", "load_index", "topic_keywords", "build_block",
    "register_lines", "set_post_compact_flag", "pop_post_compact_flag", "rewrite_without",
]
