"""Adapter-owned flush handoff (FIX-DESIGN 2026-12-11 F3).

The dispatcher must never prepare a flush packet — only answer "is there work?"
and enqueue a handoff for the detached worker, which is the single writer of the
``flushes`` table. This module lives in the adapter (not the vendored core) so
the core stays a byte-for-byte vendor of mem0-oss.

Two primitives:

* :func:`enqueue` — one stable-named handoff file per (cwd, session, reason).
  A replayed hook is a no-op while the ``.json`` (or a fresh ``.running``)
  exists, so N hooks produce at most one worker and one packet.
* :func:`reconcile` — the stale reaper. A ``prepared`` row older than
  ``MEM0_CODE_STALE_FLUSH_SECONDS`` (default 600) with no fresh ``.running``
  heartbeat is a crashed worker: mark it ``error``/``orphaned-handoff``
  (attempts+1) so ``has_inflight_flush`` stops wedging and the next flush
  proceeds. At ``MAX_FLUSH_ATTEMPTS`` the core's ``prepare_flush`` gives the
  packet up and releases its events.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# Bootstrap sys.path like dispatcher.py: adapter/ -> mem0_adapter; adapter/core -> core.
_HERE = Path(__file__).resolve().parent
for _p in (_HERE.parent, _HERE.parent / "core"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from mem0_adapter import platforms

platforms.disable_mem0_telemetry()

import hook_runner
import memory_core

DEFAULT_STALE_FLUSH_SECONDS = 600


def pending_dir() -> Path:
    return Path(memory_core.data_dir()) / "pending"


def handoff_name(cwd: Any, session_id: str, reason: str) -> str:
    """Stable digest for one (cwd, session, reason) triple (no uuid suffix)."""
    material = f"{cwd or ''}\0{session_id}\0{reason}"
    return hashlib.sha256(material.encode()).hexdigest()[:24]


def _stale_flush_seconds() -> int:
    """Reap threshold; any invalid or non-positive value falls back to 600 (S323)."""
    try:
        value = int(os.environ.get("MEM0_CODE_STALE_FLUSH_SECONDS", ""))
    except (TypeError, ValueError):
        return DEFAULT_STALE_FLUSH_SECONDS
    return value if value > 0 else DEFAULT_STALE_FLUSH_SECONDS


def _age_seconds(iso: Any) -> float | None:
    try:
        dt = datetime.fromisoformat(str(iso))
    except (TypeError, ValueError):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return max(0.0, (datetime.now(timezone.utc) - dt).total_seconds())


def _running_is_fresh(session_id: str, repo_id: str) -> bool:
    """True if a live worker heartbeats on a handoff for this session+repo."""
    now = time.time()
    for running in pending_dir().glob("*.running"):
        try:
            if now - running.stat().st_mtime > hook_runner.STALE_RUNNING_SECONDS:
                continue
            payload = json.loads(running.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, ValueError):
            continue
        hook_input = payload.get("hook_input") or {}
        if (
            str(payload.get("session_id") or hook_input.get("session_id") or "")
            == session_id
            and str(payload.get("repo_id") or "") in ("", repo_id)
        ):
            return True
    return False


def enqueue(payload: dict, reason: str, repo: Any, session_id: str,
            *, delay_seconds: float = 0,
            capture_context: dict | None = None) -> Path | None:
    """Write (at most) one handoff for this (cwd, session, reason) and launch it.

    Returns the handoff path when a worker was launched, else None (already
    queued or a worker is already running it). A write failure is swallowed —
    hooks must exit 0 (DESIGN §19) — and never leaves a partial ``.json``
    because the write goes to a unique ``.tmp`` first (S324). ``delay_seconds``
    (F5 idle path) makes the worker sleep before flushing.
    """
    directory = pending_dir()
    directory.mkdir(parents=True, exist_ok=True)
    handoff_path = directory / f"{handoff_name(payload.get('cwd'), session_id, reason)}.json"
    running_path = handoff_path.with_suffix(".running")
    if handoff_path.exists():
        return None
    if running_path.exists():
        if time.time() - running_path.stat().st_mtime <= hook_runner.STALE_RUNNING_SECONDS:
            return None
        # A dead worker's stale .running: recover it to .json and re-enqueue.
        try:
            running_path.replace(handoff_path)
        except OSError:
            return None
        if hook_runner._launch_handoff(handoff_path):
            return handoff_path
        return None
    handoff_payload = {
        "hook_input": payload,
        "reason": reason,
        # session-end must not race a running pre-compact worker (S303/S316).
        "wait_for_inflight": reason == "session-end",
        "created_at": memory_core.utc_now(),
        "attempts": 0,
        "session_id": session_id,
        "repo_id": getattr(repo, "identity", "") or "",
    }
    if capture_context:
        # DESIGN §8: the worker reloads config independently, so the harness
        # profile / parser / transcript / repo snapshot ride in the handoff.
        handoff_payload["capture_context"] = capture_context
    if delay_seconds and delay_seconds > 0:
        # F5 idle path: the worker sleeps delay_seconds before flushing.
        handoff_payload["delay_seconds"] = float(delay_seconds)
    # Exclusive create: two dispatchers racing the same triple leave exactly
    # one file (S315). A write failure (S324) never leaves a partial .json.
    try:
        fd = os.open(handoff_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        return None
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(handoff_payload))
    except OSError:
        try:
            handoff_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    if hook_runner._launch_handoff(handoff_path):
        return handoff_path
    return None


def reconcile(store: Any) -> int:
    """Reap orphaned ``prepared`` packets; returns how many were reaped.

    Called at session-start and before every enqueue. A ``prepared`` row whose
    handoff is missing (or whose ``.running`` heartbeat went stale) can never
    complete: the worker died between ``prepare_flush`` and ``update_flush``.
    Marking it ``error`` bumps attempts and clears the in-flight wedge; the
    core's ``prepare_flush`` reuses it on the next flush and gives it up (with
    event release) at MAX_FLUSH_ATTEMPTS.
    """
    threshold = _stale_flush_seconds()
    rows = store.conn.execute(
        "SELECT packet_id, session_id, repo_id, updated_at FROM flushes"
        " WHERE status = 'prepared'"
    ).fetchall()
    reaped = 0
    for row in rows:
        age = _age_seconds(row["updated_at"])
        if age is None or age <= threshold:
            continue
        if _running_is_fresh(str(row["session_id"]), str(row["repo_id"])):
            continue
        try:
            store.update_flush(
                str(row["packet_id"]), status="error", error="orphaned-handoff"
            )
            # A crashed worker tagged its events before dying; release them so
            # the next dispatcher flush sees work again. Re-extraction is safe:
            # capture is transcript-cursor-gated.
            with store.conn:
                store.conn.execute(
                    "UPDATE events SET flush_id = NULL WHERE flush_id = ?",
                    (str(row["packet_id"]),),
                )
            reaped += 1
        except Exception:
            continue
    return reaped
