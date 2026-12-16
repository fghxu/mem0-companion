"""Adapter-owned auto-flush scheduling (FIX-DESIGN 2026-12-11 F5).

The vendored ``hook_runner.schedule_periodic_checkpoint`` / ``schedule_idle_flush``
gate on the legacy cloud ``api_key()`` — on a stack-only install that key never
exists, so nothing was ever scheduled (RC-5). This module replaces both call
sites in the dispatcher with the same ordering and the same
``MEM0_CODE_AUTO_FLUSH`` kill switch, but readiness is *provider validity*, not a
cloud key:

* ``extraction_ready`` — kill switch + ``select_provider`` validation only. A
  provider config error disables auto-flush with exactly one log line; runtime
  provider errors stay handled by the worker's requeue/attempts.
* The idle path may additionally probe the stack endpoint (TCP, 3 s budget,
  60 s cache) so a down stack degrades to "no flush" instead of a stream of
  failing workers. The probe never runs on the periodic path.
* Enqueue-only (F3): like every other dispatcher path, this module never
  prepares a packet — the detached worker is the single writer.

``memory_core.api_key()`` remains for the legacy search path only.
"""
from __future__ import annotations

import os
import socket
import sys
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

# Bootstrap sys.path like dispatcher.py: adapter/ -> mem0_adapter; adapter/core -> core.
_HERE = Path(__file__).resolve().parent
for _p in (_HERE.parent, _HERE.parent / "core"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import hook_runner

from mem0_adapter import handoff
from mem0_adapter.llm_provider import (
    LLMProviderError,
    _stack_endpoint,
    select_provider,
)

DEFAULT_IDLE_FLUSH_SECONDS = 300
PROBE_TIMEOUT_SECONDS = 3.0
PROBE_CACHE_SECONDS = 60.0

_KILL_SWITCH = "MEM0_CODE_AUTO_FLUSH"
_IDLE_SECONDS = "MEM0_CODE_IDLE_FLUSH_SECONDS"

_logged: set[str] = set()
_probe_cache: dict[tuple[str, int], tuple[float, bool]] = {}


def _log_once(cfg: Any, message: str) -> None:
    """One line per distinct message per process (S503)."""
    if message in _logged:
        return
    _logged.add(message)
    try:
        path = Path(cfg.data_dir) / "plugin-errors.log"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(f"{time.time():.3f} {message}\n")
    except OSError:
        pass


def auto_flush_enabled() -> bool:
    """``MEM0_CODE_AUTO_FLUSH`` kill switch (same values as the core, tolerant).

    Unset means enabled. Values are trimmed case- and whitespace-insensitively,
    so ``"TRUE "`` enables and ``false/0/no/off`` (and empty) disable (S502).
    """
    return os.environ.get(_KILL_SWITCH, "true").strip().lower() in {
        "1", "true", "yes", "on",
    }


def idle_flush_seconds() -> int:
    """Idle delay; invalid or negative values fall back to the 300 s default (S509).

    ``0`` is a legitimate value and disables the idle path.
    """
    raw = os.environ.get(_IDLE_SECONDS)
    if raw is None:
        return DEFAULT_IDLE_FLUSH_SECONDS
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return DEFAULT_IDLE_FLUSH_SECONDS
    return value if value >= 0 else DEFAULT_IDLE_FLUSH_SECONDS


def _provider_or_none(cfg: Any) -> str | None:
    if not auto_flush_enabled():
        return None
    try:
        return select_provider(cfg)
    except LLMProviderError as exc:
        _log_once(cfg, f"auto-flush disabled: {exc}")
        return None


def extraction_ready(cfg: Any) -> bool:
    """True when auto-flush may schedule: kill switch open + provider config valid."""
    return _provider_or_none(cfg) is not None


def _tcp_probe(host: str, port: int, timeout: float = PROBE_TIMEOUT_SECONDS) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def stack_probe_enabled() -> bool:
    """Opt-in switch for the idle-path stack probe (design: "optionally allow").

    Off by default: a down stack then surfaces as worker attempts, exactly as
    before F5. ``MEM0_CODE_STACK_PROBE`` in {1,true,yes,on} enables the probe so
    a down stack degrades to "no flush" instead of failing workers.
    """
    return os.environ.get("MEM0_CODE_STACK_PROBE", "").strip().lower() in {
        "1", "true", "yes", "on",
    }


def stack_up(cfg: Any) -> bool:
    """TCP liveness of the stack LLM endpoint, cached 60 s (S506).

    An unknown stack endpoint does not block flushing (the worker will report
    the real error). Only the idle path calls this; the periodic path never
    probes (S507).
    """
    base_url, _model = _stack_endpoint(cfg)
    if not base_url:
        return True
    parts = urlsplit(base_url)
    host = parts.hostname or ""
    if not host:
        return True
    port = parts.port or (443 if parts.scheme == "https" else 80)
    key = (host, port)
    now = time.monotonic()
    cached = _probe_cache.get(key)
    if cached and cached[0] > now:
        return cached[1]
    up = _tcp_probe(host, port)
    _probe_cache[key] = (now + PROBE_CACHE_SECONDS, up)
    return up


def schedule_after_stop(cfg: Any, store: Any, payload: dict, repo: Any,
                        session_id: str, *, capture_context: Any = None) -> bool:
    """Stop-path scheduling: periodic first, idle fallback (core ordering).

    NEW-4: ``capture_context`` (when provided) is forwarded to both enqueue
    paths so the detached worker keeps the harness/parser identity.

    Returns True when a handoff was queued (or one is already queued).
    """
    provider = _provider_or_none(cfg)
    if provider is None or session_id == "unknown-session":
        return False
    repo_id = repo.identity
    if store.checkpoint_due(repo_id, session_id):
        handoff.enqueue(payload, "periodic", repo, session_id,
                        capture_context=capture_context)
        return True
    delay = idle_flush_seconds()
    if delay <= 0:
        return False
    if store.has_inflight_flush(repo_id, session_id):
        return False
    if not store.has_unflushed_events(repo_id, session_id):
        return False
    if provider == "stack" and stack_probe_enabled() and not stack_up(cfg):
        return False
    handoff.enqueue(payload, "idle", repo, session_id, delay_seconds=delay,
                    capture_context=capture_context)
    return True
