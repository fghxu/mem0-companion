"""Shared reopen status for one memory payload (DESIGN §6.4).

Recall and reopening are separate promises: a supported host alone is not
enough — the helper requires a specific registry session row before offering a
resume command, and the archive path must exist on disk. Never fabricate a
command or a path.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from mem0_adapter import scoping


def _archive_exists(archive_path: str) -> bool:
    """True when the stored archive is a real file, or a capture directory that
    actually holds an events transcript. Live capture stores archive_path as a
    directory (archive/<machine>/<session>/events.jsonl), so a bare directory
    check is not enough — require the transcript inside it."""
    path = Path(archive_path)
    if path.is_file():
        return True
    return path.is_dir() and (path / "events.jsonl").is_file()


def status_for(meta: dict, registry: Any = None) -> dict[str, Any]:
    """Return {source_harness, provenance_quality, reopenable, reopen_command,
    archive_path, reopen_reason} for one memory payload."""
    meta = meta or {}
    host = str(meta.get("host") or meta.get("source_harness") or "unknown")
    session_id = meta.get("session_id")
    quality = meta.get("provenance_quality") or (
        "metadata-only" if session_id else "none"
    )
    session = (
        registry.get_session(meta.get("machine"), session_id)
        if (registry and session_id) else None
    )
    archive_path = (session or {}).get("archive_path") if session else None
    if archive_path and not _archive_exists(archive_path):
        archive_path = None
    # A verified host is not enough: require a specific session row as evidence
    # that the session exists before offering a resume command.
    command = (
        scoping.resume_command(host, session_id)
        if (session and scoping.command_verified(host)) else None
    )
    if not session_id:
        reason = "no-session-id"
    elif not session:
        reason = "no-archive"
    elif archive_path and quality == "message-only":
        reason = "partial-archive"
    elif command or archive_path:
        reason = None
    elif host == "unknown":
        reason = "no-archive"
    else:
        reason = "unverified-command"
    return {
        "source_harness": host,
        "provenance_quality": quality,
        "reopenable": bool(command or archive_path),
        "reopen_command": command,
        "archive_path": archive_path,
        "reopen_reason": reason,
    }
