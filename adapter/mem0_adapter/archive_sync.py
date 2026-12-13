"""Zero-latency archive + FTS index (PROVENANCE-INTEGRITY-DESIGN §3).

The archive is the source of truth for `conversation_search` and for reopen, so
it must not wait behind LLM extraction. This module copies new transcript bytes,
creates/enriches the registry row, and re-indexes the session — synchronously,
from `agentStop`, `sessionEnd`, and `memory_add`. It makes **no** LLM and **no**
Qdrant call.

Two cursors stay separate on purpose (D-PI-05): appends here are driven only by
the archive's own `meta.json` cursor, never by the provenance `sessions.cursor`.
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from mem0_adapter import archive as archive_mod
from mem0_adapter import archive_index
from mem0_adapter import capture
from mem0_adapter import harnesses
from mem0_adapter.parsers import get_parser

DEFAULT_PARSER = "copilot-events"


def _log(msg: str) -> None:
    from mem0_adapter import platforms

    platforms.log_stderr(f"[mem0-adapter] archive-sync: {msg}")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _result(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "status": "ok",
        "session_id": "",
        "archive_path": None,
        "appended_bytes": 0,
        "archived_bytes": 0,
        "content_hash": None,
        "indexed": False,
        "skipped_reason": None,
        "parser": DEFAULT_PARSER,
        "reason": None,
    }
    base.update(overrides)
    return base


def _sync_enabled(cfg) -> bool:
    if not getattr(cfg, "archive_sync_enabled", True):
        return False
    return bool((cfg.archive or {}).get("enabled", True))


def _parser_name(cfg, row: dict | None, hook_input: dict | None) -> str:
    """Existing row wins, then the capture context, then the harness profile."""
    ctx = (hook_input or {}).get("_capture_context") or {}
    for candidate in ((row or {}).get("parser"), ctx.get("parser")):
        if candidate:
            return str(candidate)
    profile = harnesses.get(getattr(cfg, "source_agent", ""))
    return profile.parser or DEFAULT_PARSER


def sync_archive_and_index(
    cfg,
    *,
    session_id: str,
    hook_input: dict | None = None,
    store=None,
    registry=None,
    repo=None,
    force_index: bool = False,
    respect_master_switch: bool = True,
) -> dict[str, Any]:
    """Append new transcript bytes, enrich the session row, re-index. Never raises.

    ``respect_master_switch`` is False only for ``capture_session``, which has its
    own ``cfg.archive.enabled`` gate: turning off the stop-time sync must not stop
    a flush from archiving.
    """
    del store  # reserved: the evidence store is not needed for an archive copy
    machine = getattr(cfg, "machine_id", "") or ""
    if respect_master_switch and not _sync_enabled(cfg):
        return _result(session_id=session_id, status="disabled",
                       skipped_reason="disabled")

    opened_here = None
    try:
        from mem0_adapter.provenance import open_registry

        if registry is None:
            opened_here = open_registry(cfg)
            registry = opened_here
        row = registry.get_session(machine, session_id)

        ref = capture.resolve_transcript(cfg, session_id, hook_input, row)
        parser_name = _parser_name(cfg, row, hook_input)
        if ref is None:
            # A folderless or already-deleted transcript is legitimate, not an error.
            return _result(session_id=session_id, status="no-transcript",
                           parser=parser_name, skipped_reason="no-transcript")

        arc = archive_mod.ArchiveStore(cfg, machine)
        archive_dir = arc.archive_path(session_id)
        try:
            size = ref.path.stat().st_size
        except OSError as exc:
            return _result(session_id=session_id, status="error", parser=parser_name,
                           archive_path=archive_dir, reason=f"stat: {exc}")
        cursor = arc.cursor(session_id)
        archived = arc.archived_size(session_id)

        if size < cursor:
            # Rotated/truncated under the archive cursor: appending from it would
            # duplicate bytes. capture's existing rotation reset handles it (V-PI-05).
            return _result(session_id=session_id, status="rotated", parser=parser_name,
                           archive_path=archive_dir, archived_bytes=archived,
                           content_hash=arc.snapshot_meta(session_id).get("content_hash"),
                           skipped_reason="rotated")
        if size == cursor and not force_index:
            return _result(session_id=session_id, status="ok", parser=parser_name,
                           archive_path=archive_dir, archived_bytes=archived,
                           content_hash=arc.snapshot_meta(session_id).get("content_hash"),
                           skipped_reason="no-new-bytes")

        appended = max(0, size - cursor)
        if appended:
            ares = arc.append(
                session_id,
                ref.path,
                cursor,
                size,
                meta={
                    "origin": (row or {}).get("origin") or "live",
                    "parser": parser_name,
                    "parser_version": (row or {}).get("parser_version") or "1",
                    "format": parser_name,
                    "provenance_quality": "full",
                    "workspace_path": (row or {}).get("workspace_path"),
                    "project_id": getattr(repo, "project_id", None) or (row or {}).get("project_id"),
                    "session_start": (row or {}).get("session_start"),
                },
            )
            if ares.get("status") != "ok":
                return _result(session_id=session_id, status="error", parser=parser_name,
                               archive_path=archive_dir, reason=ares.get("reason"))
            archived = int(ares.get("archived_bytes") or archived)

        # Parse the archive once; the same object feeds the metadata merge below and
        # the index write. The archive (not the live file) is the source of truth.
        try:
            parsed = get_parser(parser_name).parse(archive_dir, 0)
        except Exception as exc:  # noqa: BLE001 - metadata is best-effort
            _log(f"parse failed for {session_id}: {exc}")
            parsed = None

        # Derive, then merge: the sync runs before capture_session ever does, so a
        # bare row here would leave title/session_start/host empty forever (PI-3.5a).
        derived: dict[str, Any] = {
            "origin": (row or {}).get("origin") or "live",
            "source_agent": capture.live_source_agent(cfg),
            "parser": parser_name,
            "parser_version": (row or {}).get("parser_version") or "1",
            "transcript_path": str(ref.path),
            "transcript_kind": ref.kind,
        }
        if parsed is not None:
            derived.update({
                "host": capture.resolve_host(cfg, parsed),
                "parser": parsed.parser or parser_name,
                "parser_version": parsed.parser_version or "1",
                "workspace_path": parsed.workspace_path or (row or {}).get("workspace_path"),
                "session_start": parsed.session_start or (row or {}).get("session_start"),
                "title": (capture.derive_title(parsed, hook_input)
                          or (row or {}).get("title")
                          or (f"Session {session_id[:8]}" if row is None else None)),
                "status": "suspect" if parsed.suspect else (row or {}).get("status") or "ok",
            })
        derived.update({
            "project_id": getattr(repo, "project_id", None) or (row or {}).get("project_id"),
            "repo_root": getattr(repo, "root", None) or (row or {}).get("repo_root"),
            "git_remote": getattr(repo, "identity", None) or (row or {}).get("git_remote"),
            "branch": getattr(repo, "branch", None) or (row or {}).get("branch"),
        })
        row = registry.upsert_session(machine, session_id, derived)
        registry.set_archive_path(machine, session_id, archive_dir)

        result = _result(
            session_id=session_id,
            status="ok",
            archive_path=archive_dir,
            appended_bytes=appended,
            archived_bytes=archived,
            content_hash=arc.snapshot_meta(session_id).get("content_hash"),
            parser=(row or {}).get("parser") or parser_name,
        )

        cap = int(getattr(cfg, "archive_sync_index_max_bytes", 33554432) or 0)
        if cap and archived > cap:
            # A full re-index rewrites the whole FTS row; bound it so a huge session
            # cannot blow the hook budget (PI-3.6).
            result["skipped_reason"] = "size-cap"
            _log(f"index skipped for {session_id}: {archived} bytes > {cap}")
            return result
        try:
            result["indexed"] = bool(archive_index.index_archive(
                cfg, session_id, machine, Path(archive_dir),
                registry.get_session(machine, session_id) or row or {},
                parsed=parsed,
            ))
        except Exception as exc:  # noqa: BLE001 - the index is disposable
            _log(f"index failed for {session_id}: {exc}")
            result["indexed"] = False
        return result
    except Exception as exc:  # noqa: BLE001 - a sync failure must not fail the hook
        _log(f"sync failed for {session_id}: {exc}")
        return _result(session_id=session_id, status="error", reason=str(exc))
    finally:
        if opened_here is not None:
            opened_here.close()


__all__ = ["sync_archive_and_index"]
