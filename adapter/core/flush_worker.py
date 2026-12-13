#!/usr/bin/env python3
"""Detached remote checkpoint worker.

Claude Code may cancel SessionEnd hooks as a print-mode process exits. The hook
therefore persists its input first and launches this process in a new session.
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

import telemetry
from memory_core import (
    EvidenceStore,
    MAX_FLUSH_ATTEMPTS,
    checkpoint_session,
    configure_harness,
    touch_handoff_heartbeat,
)

# preCompact can fire before the host has written the last transcript bytes.
# A first nothing-to-flush is retried this many times (env override, -1 = off)
# after a short delay instead of terminating over stale data.
LATE_TRANSCRIPT_RETRY_LIMIT = 1
LATE_TRANSCRIPT_DELAY_SECONDS = 1.0


def _late_transcript_retries_used(payload: dict) -> int:
    try:
        return max(0, int(payload.get("late_transcript_retries") or 0))
    except (TypeError, ValueError):
        return 0


def _late_transcript_retries_left(payload: dict) -> bool:
    try:
        limit = int(
            os.environ.get(
                "MEM0_CODE_LATE_TRANSCRIPT_RETRY", str(LATE_TRANSCRIPT_RETRY_LIMIT)
            )
        )
    except ValueError:
        limit = LATE_TRANSCRIPT_RETRY_LIMIT
    return _late_transcript_retries_used(payload) < limit


def main() -> int:
    if len(sys.argv) != 2:
        return 2
    handoff_path = Path(sys.argv[1])
    os.environ["MEM0_CODE_HANDOFF_PATH"] = str(handoff_path)
    harness = os.environ.get("MEM0_PLUGIN_HARNESS")
    if harness:
        source_tag = os.environ.get("MEM0_PLUGIN_SOURCE_TAG", "")
        configure_harness(
            harness,
            env_prefix=os.environ.get("MEM0_PLUGIN_ENV_PREFIX", ""),
            data_dir_name=os.environ.get("MEM0_PLUGIN_DATA_DIR_NAME", ""),
            source_tag=source_tag,
        )
        telemetry.init(harness=harness, source_tag=source_tag.upper())
    completed = False
    try:
        try:
            payload = json.loads(handoff_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as exc:
            # A corrupt or unreadable handoff can never succeed; retrying it
            # would loop until the 7-day pending expiry, so drop it with one
            # terminal line.
            print(json.dumps({
                "status": "discarded",
                "reason": f"unreadable-handoff: {type(exc).__name__}",
            }, sort_keys=True), flush=True)
            completed = True
            return 0
        delay = float(payload.get("delay_seconds") or 0)
        if delay > 0:
            payload.pop("delay_seconds", None)
            temporary = handoff_path.with_suffix(f".{os.getpid()}.tmp")
            try:
                temporary.write_text(json.dumps(payload), encoding="utf-8")
                temporary.replace(handoff_path)
            finally:
                temporary.unlink(missing_ok=True)
            time.sleep(delay)
            if not handoff_path.exists():
                return 0
        hook_input = payload.get("hook_input") or {}
        # --- BEGIN LOCAL PATCH (mem0-companion): capture context travels with the job ---
        if payload.get("capture_context"):
            hook_input["_capture_context"] = payload["capture_context"]
        # --- END LOCAL PATCH ---
        reason = str(payload.get("reason") or "checkpoint")
        wait_for_inflight = bool(payload.get("wait_for_inflight"))
        store = EvidenceStore()
        try:
            if wait_for_inflight:
                session_id = str(
                    hook_input.get("session_id") or "unknown-session"
                )
                repo = store.repo_for_session(session_id, hook_input.get("cwd"))
                deadline = time.monotonic() + float(
                    os.environ.get("MEM0_CODE_EXTRACTION_WAIT_SECONDS", "120")
                )
                while (
                    store.has_inflight_flush(repo.identity, session_id)
                    and time.monotonic() < deadline
                ):
                    touch_handoff_heartbeat()
                    time.sleep(0.25)
            # Hooks capture the conversation before handoff; the worker only flushes it.
            result = checkpoint_session(store, hook_input, reason)
            if (
                result.get("status") == "nothing-to-flush"
                and _late_transcript_retries_left(payload)
            ):
                # preCompact can fire before the host has written the last
                # transcript bytes. Retry after a short delay instead of
                # declaring a terminal nothing-to-flush over stale data. The
                # retry count lives in the still-running handoff file, so a
                # crash mid-retry cannot loop forever.
                payload["late_transcript_retries"] = (
                    _late_transcript_retries_used(payload) + 1
                )
                try:
                    handoff_path.write_text(json.dumps(payload), encoding="utf-8")
                except OSError:
                    pass
                touch_handoff_heartbeat()
                time.sleep(LATE_TRANSCRIPT_DELAY_SECONDS)
                result = checkpoint_session(store, hook_input, reason)
            if result.get("status") == "error" and result.get("reason") == "no-session-id":
                # Retrying cannot produce a session id; log the payload KEYS
                # (never values) and treat the handoff as terminal so it does
                # not retry for seven days.
                print(json.dumps({
                    "status": "discarded",
                    "reason": "no-session-id",
                    "payload_keys": sorted(str(key) for key in hook_input),
                }, sort_keys=True), flush=True)
                completed = True
                return 0
            print(json.dumps(result, sort_keys=True), flush=True)
            completed = result.get("status") in {
                "semantic-succeeded",
                "explicitly-stored",
                "nothing-to-flush",
            }
        finally:
            store.close()
        return 0
    finally:
        telemetry.flush()
        if completed:
            try:
                handoff_path.unlink()
            except OSError:
                pass
        elif handoff_path.suffix == ".running":
            try:
                handoff_path.replace(handoff_path.with_suffix(".json"))
            except OSError:
                pass


if __name__ == "__main__":
    raise SystemExit(main())
