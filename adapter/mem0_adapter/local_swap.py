"""Local transport implementations that replace the platform/cloud functions in the
vendored ``memory_core`` (DESIGN §5).

Import-safe and side-effect-light: no Qdrant/LLM connections at import time; heavy
objects are lazy singletons (full behavior lands with step 5, TC-SWP-*).

``apply(namespace)`` is called from the LOCAL-SWAP patch block appended to
``adapter\\core\\memory_core.py`` by ``scripts\\sync_core.py`` (DESIGN §4), so every
consumer (``hook_runner``, ``flush_worker``, ``mcp_server``) binds the patched names.

DESIGN §5.9 upstream-drift guard: the upstream symbols we rebind must exist, else a
loud ``LocalSwapError`` at first import — never a silent no-op.
"""
from __future__ import annotations

import sys
from typing import Any, Callable

LOCAL_API_KEY_SENTINEL = "local-stack"

# (namespace name -> our replacement) — DESIGN §5.1
REQUIRED_UPSTREAM_SYMBOLS = (
    "api_key",
    "flush_session",
    "search_memories",
    "_doctor_mem0_authentication",
    "forget_remote_repo",
)

_APPLIED_FLAG = "_mem0_local_swap_applied"


class LocalSwapError(RuntimeError):
    """Upstream drift: a symbol we must rebind is missing from memory_core."""


def _log(msg: str) -> None:
    print(f"[mem0-adapter] {msg}", file=sys.stderr)


# ---------------------------------------------------------------- §5.2


def _local_api_key() -> str:
    """Sentinel so upstream's `if not key: local-only` gates take the local path.

    A real MEM0_API_KEY on a no-cloud machine is a misconfiguration: warn, never use it.
    """
    import os

    for name in (
        "MEM0_API_KEY",
        "PLUGIN_OPTION_API_KEY",
        "CLAUDE_PLUGIN_OPTION_API_KEY",
        "CLAUDE_PLUGIN_OPTION_MEM0_API_KEY",
    ):
        if (os.environ.get(name) or "").strip():
            _log(
                f"warning: {name} is set but this adapter is local-only; "
                "the key is ignored (no-cloud constraint, SPEC §4)"
            )
            break
    return LOCAL_API_KEY_SENTINEL


# ---------------------------------------------------------------- §5.3 / §5.4 stubs
# Step 5 (TC-SWP-*, TC-CAP-*) replaces these bodies with the real local pipeline.
# Until then they degrade gracefully: no network, no writes, honest status strings.


def local_flush_session(store: Any, hook_input: dict, reason: str) -> dict:
    return {"status": "error", "reason": "local-pipeline-not-implemented"}


def local_search_memories(
    store: Any,
    repo: Any,
    session_id: str | None,
    query: str,
    *,
    top_k: int | None = None,
    category: str | None = None,
    scope: str | None = None,
    run_id: str | None = None,
    operation: str = "search",
    timeout: float = 5,
) -> Any:
    import memory_core

    return memory_core.MemorySearchResult(False, 0, 0, [])


def _local_doctor(repo: Any) -> dict:
    """DESIGN §5.6 shape; reachability probes land with step 5."""
    return {"ok": True, "status": "ok", "mode": "local", "detail": "local-stack"}


def _local_forget_repo(repo: Any, *, include_project_memory: bool = False) -> dict:
    return {"status": "error", "error": "local-pipeline-not-implemented"}


REBINDINGS: dict[str, Callable[..., Any]] = {
    "api_key": _local_api_key,
    "flush_session": local_flush_session,
    "search_memories": local_search_memories,
    "_doctor_mem0_authentication": _local_doctor,
    "forget_remote_repo": _local_forget_repo,
}


# ---------------------------------------------------------------- §5.1 / §5.9


def apply(ns: dict) -> None:
    """Rebind cloud functions in ``memory_core``'s namespace. Idempotent."""
    if ns.get(_APPLIED_FLAG):
        return
    missing = [name for name in REQUIRED_UPSTREAM_SYMBOLS if name not in ns]
    if missing:
        raise LocalSwapError(
            "local_swap.apply: upstream memory_core is missing required symbol(s) "
            f"{missing} — upstream drifted; re-run scripts/sync_core.py and review "
            "DESIGN §5.9 before continuing (no silent no-op)."
        )
    for name, fn in REBINDINGS.items():
        ns[name] = fn
    ns[_APPLIED_FLAG] = True
