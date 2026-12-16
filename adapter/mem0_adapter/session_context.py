"""Active-session resolution for MCP writes (PROVENANCE-INTEGRITY-DESIGN §2).

A stdio MCP server is long-lived and receives no per-chat session header, so a
write cannot learn its chat from the environment. This module infers the session
from state the hooks already recorded, in a fixed order:

    MEM0_SESSION_ID  ->  request ``_meta``  ->  evidence store  ->  manual-YYYYMMDD

Every resolution reports ``source``/``matched_on``/``confidence`` so a
mis-attribution is visible in the ``memory_add`` response instead of silent. A
missing or corrupt evidence database degrades to a manual session; this module
never raises.
"""
from __future__ import annotations

import os
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping

from mem0_adapter.parsers import PARSERS

ENV_SESSION_KEYS = ("MEM0_SESSION_ID", "MEM0_CODE_SESSION_ID")
IGNORED_ENV_VALUES = {"", "*", "**"}
META_SESSION_KEYS = ("session_id", "x-copilot-session-id", "x-codex-session-id")
CODEX_META_KEY = "x-codex-turn-metadata"

# Evidence rows that prove a session was live (RF-14: assistant turns and tool
# activity also prove the chat was active, so they count as evidence too).
EVIDENCE_KINDS = (
    "user_prompt",
    "session_start",
    "assistant_stop",
    "tool_result",
    "tool_failure",
)

_EVIDENCE_SQL = (
    "SELECT e.session_id, e.kind, e.created_at, s.root "
    "FROM events e "
    "LEFT JOIN session_scopes s ON s.session_id = e.session_id "
    f"WHERE e.kind IN ({', '.join('?' * len(EVIDENCE_KINDS))}) "
    "ORDER BY e.created_at DESC, e.id DESC "
    "LIMIT 100"
)


@dataclass(frozen=True)
class SessionRef:
    """What ``resolve_active_session`` learned about the active chat."""

    session_id: str
    source: str                     # "env" | "meta" | "hook" | "manual"
    matched_on: str                 # "cwd" | "recency" | "none"
    confidence: str                 # "high" | "low"
    ambiguous: bool
    workspace_path: str | None
    repo_root: str | None
    created: bool = False           # True when ensure_session inserted the row


def _now(now: datetime | None) -> datetime:
    value = now if now is not None else datetime.now(timezone.utc)
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def _env_value(env: Mapping[str, str] | None, key: str) -> str:
    if env is None:
        return ""
    try:
        return str(env.get(key) or "")
    except Exception:  # noqa: BLE001 - a broken mapping must not break a write
        return ""


def _clean_env_session(env: Mapping[str, str] | None) -> str | None:
    """First usable env session id; blank/whitespace/wildcards are ignored."""
    for key in ENV_SESSION_KEYS:
        value = _env_value(env, key).strip()
        if value and value not in IGNORED_ENV_VALUES:
            return value
    return None


def _clean_meta_session(meta: Mapping[str, Any] | None) -> str | None:
    """First non-empty session key in ``params["_meta"]`` (incl. the Codex namespace)."""
    if not isinstance(meta, Mapping):
        return None
    block = meta.get("_meta")
    if not isinstance(block, Mapping):
        block = meta
    namespaces: list[Mapping[str, Any]] = [block]
    nested = block.get(CODEX_META_KEY)
    if isinstance(nested, str):
        try:
            import json

            nested = json.loads(nested)
        except Exception:  # noqa: BLE001
            nested = None
    if isinstance(nested, Mapping):
        namespaces.append(nested)
    for namespace in namespaces:
        for key in META_SESSION_KEYS:
            value = namespace.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return None


def _norm_path(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        return os.path.normcase(os.path.normpath(text))
    except (OSError, ValueError):
        return os.path.normcase(text)


def _matches(root: str, cwd: str) -> bool:
    """True when cwd equals root or sits under it (normalized, separator-aware)."""
    if not root or not cwd:
        return False
    if cwd == root:
        return True
    return cwd.startswith(root.rstrip("\\/") + os.sep)


def _parse_ts(value: Any) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed


def _open_evidence_store(cfg, store):
    """Injected store, or a fresh EvidenceStore. Returns (store, owns_it)."""
    if store is not None:
        return store, False
    try:
        import memory_core

        path = Path(cfg.data_dir) / "evidence.sqlite3"
        if not path.exists():
            return None, False
        return memory_core.EvidenceStore(path), True
    except Exception:  # noqa: BLE001 - corrupt/absent DB degrades to manual
        return None, False


def _evidence_rows(store) -> list[dict[str, Any]]:
    try:
        cursor = store.conn.execute(_EVIDENCE_SQL, EVIDENCE_KINDS)
        return [dict(row) for row in cursor.fetchall()]
    except (sqlite3.Error, OSError, AttributeError):
        return []


def _candidates(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Newest row per session id, newest first."""
    seen: dict[str, dict[str, Any]] = {}
    for row in rows:
        session_id = str(row.get("session_id") or "")
        if not session_id or session_id == "unknown-session":
            continue
        seen.setdefault(session_id, row)
    return list(seen.values())


def _live_transcript_ts(session_id: str, cwd: str | None, cutoff: datetime):
    """mtime of the session's live transcript when it is fresher than ``cutoff``.

    RF-14: answering a question in the IDE updates the session's ``.jsonl`` on
    disk immediately, so a fresh mtime proves the session is still active even
    when its last evidence row is old. Returns ``None`` when no transcript file
    exists or resolving fails — callers then treat the row as stale (TC-PI-06).
    """
    try:
        from mem0_adapter import transcript

        res = transcript.resolve(session_id, {"cwd": cwd})
        path = getattr(res, "path", None)
        if path is None:
            return None
        path = Path(path)
        if not path.is_file():
            return None
        mtime = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)
    except Exception:  # noqa: BLE001 - resolution must never break a write
        return None
    return mtime if mtime >= cutoff else None


def _resolve_from_evidence(cfg, store, cwd: str | None, now: datetime):
    window = int(getattr(cfg, "memory_session_window_seconds", 900) or 900)
    live_window = int(getattr(cfg, "memory_live_transcript_window_seconds", 14400) or 14400)
    ambiguity = int(getattr(cfg, "memory_ambiguity_seconds", 5) or 0)
    cutoff = now - timedelta(seconds=window)
    live_cutoff = now - timedelta(seconds=live_window)
    target = _norm_path(cwd)

    fresh: list[dict[str, Any]] = []
    for row in _candidates(_evidence_rows(store)):
        created = _parse_ts(row.get("created_at"))
        if created is None:
            continue
        root = _norm_path(row.get("root"))
        if created < cutoff:
            # RF-14 live-transcript extension: an old row for the *current* cwd
            # counts as fresh when its transcript file was just written.
            if target and _matches(root, target) and created >= live_cutoff:
                mtime = _live_transcript_ts(str(row.get("session_id") or ""), cwd, cutoff)
                if mtime is not None:
                    created = max(created, mtime)
            if created < cutoff:
                continue
        fresh.append({"row": row, "created": created, "root": root})
    if not fresh:
        return None

    fresh.sort(key=lambda item: item["created"], reverse=True)
    matches = [item for item in fresh if _matches(item["root"], target)] if target else []
    if matches:
        best = matches[0]
        ambiguous = False
        for other in matches[1:]:
            if abs((best["created"] - other["created"]).total_seconds()) <= ambiguity:
                ambiguous = True
                break
        return SessionRef(
            session_id=str(best["row"]["session_id"]),
            source="hook",
            matched_on="cwd",
            confidence="low" if ambiguous else "high",
            ambiguous=ambiguous,
            workspace_path=str(best["row"].get("root") or "") or None,
            repo_root=str(best["row"].get("root") or "") or None,
        )

    best = fresh[0]
    return SessionRef(
        session_id=str(best["row"]["session_id"]),
        source="hook",
        matched_on="recency",
        confidence="low",
        ambiguous=False,
        workspace_path=str(best["row"].get("root") or "") or None,
        repo_root=str(best["row"].get("root") or "") or None,
    )


def resolve_active_session(
    cfg,
    *,
    cwd: str | None = None,
    meta: Mapping[str, Any] | None = None,
    store=None,
    env: Mapping[str, str] | None = None,
    now: datetime | None = None,
) -> SessionRef:
    """Resolve the session a manual write belongs to. Never raises."""
    stamp = _now(now)
    if env is None:
        env = os.environ

    explicit = _clean_env_session(env)
    if explicit:
        return SessionRef(
            session_id=explicit,
            source="env",
            matched_on="none",
            confidence="high",
            ambiguous=False,
            workspace_path=str(cwd or "") or None,
            repo_root=None,
        )

    from_meta = _clean_meta_session(meta)
    if from_meta:
        return SessionRef(
            session_id=from_meta,
            source="meta",
            matched_on="none",
            confidence="high",
            ambiguous=False,
            workspace_path=str(cwd or "") or None,
            repo_root=None,
        )

    evidence_store, owns = _open_evidence_store(cfg, store)
    if evidence_store is not None:
        try:
            ref = _resolve_from_evidence(cfg, evidence_store, cwd, stamp)
        except Exception:  # noqa: BLE001 - resolution must never break a write
            ref = None
        finally:
            if owns:
                try:
                    evidence_store.close()
                except Exception:  # noqa: BLE001
                    pass
        if ref is not None:
            return ref

    return SessionRef(
        session_id=manual_session_id(stamp, prefix=getattr(cfg, "memory_manual_session_prefix", None)),
        source="manual",
        matched_on="none",
        confidence="low",
        ambiguous=False,
        workspace_path=str(cwd or "") or None,
        repo_root=None,
    )


def manual_session_id(now: datetime | None = None, *, prefix: str | None = None) -> str:
    """Synthetic ``manual-YYYYMMDD`` id.

    An injected ``now`` is used **as-is** — no UTC or machine-local conversion —
    so the date never depends on the test machine's timezone (TC-PI-07).
    """
    label = str(prefix or "manual-").strip() or "manual-"
    stamp = now if now is not None else datetime.now()
    return f"{label}{stamp:%Y%m%d}"


def manual_title(now: datetime | None = None) -> str:
    stamp = now if now is not None else datetime.now()
    return f"Manual memory notes {stamp:%Y-%m-%d}"


def _parser_for(cfg, source: str) -> str:
    """Parser label for a row the hooks never created. Manual rows use "manual"."""
    if source == "manual":
        return "manual"
    agent = str(getattr(cfg, "source_agent", "") or "").strip().lower()
    for name in PARSERS:
        if name in agent or agent in name:
            return name
    return "copilot-events"


def ensure_session(
    registry,
    cfg,
    ref: SessionRef,
    *,
    repo=None,
    workspace_path: str | None = None,
) -> dict:
    """Guarantee a registry row for ``ref``; return the row.

    A ``hook`` ref usually already has a row (the stop-time sync created it). A
    ``manual``/``meta``/``env`` ref usually does not, so insert a minimal one.
    ``origin`` stays ``live`` because ``sessions.origin`` has
    ``CHECK(origin IN ('live','backfill'))``; manual sessions are identified by
    ``parser='manual'``, which the reopen contract maps to ``reopen_kind="none"``.
    """
    machine = getattr(cfg, "machine_id", "") or ""
    existing = registry.get_session(machine, ref.session_id)
    if existing:
        return existing

    workspace = (
        str(workspace_path or "") or ref.workspace_path or ref.repo_root or None
    )
    manual = ref.source == "manual"
    meta = {
        "origin": "live",
        "source_agent": getattr(cfg, "source_agent", None) or "vscode-copilot",
        "host": getattr(cfg, "host", None) or "unknown",
        "parser": _parser_for(cfg, ref.source),
        "parser_version": "1",
        "workspace_path": workspace,
        "project_id": getattr(repo, "project_id", None),
        "repo_root": getattr(repo, "root", None) or ref.repo_root,
        "git_remote": getattr(repo, "identity", None),
        "branch": getattr(repo, "branch", None),
        "session_start": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "title": manual_title() if manual else None,
        "archive_path": None,
    }
    row = registry.upsert_session(machine, ref.session_id, meta)
    if row is not None:
        row = dict(row)
        row["created"] = True
    return row or {}


__all__ = [
    "CODEX_META_KEY",
    "META_SESSION_KEYS",
    "SessionRef",
    "ensure_session",
    "manual_session_id",
    "manual_title",
    "resolve_active_session",
]
