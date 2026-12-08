"""Hook dispatcher (DESIGN §6).

Thin entry point the harness invokes per hook event. It reuses the vendored
orchestration primitives (``hook_runner`` + ``memory_core``) but owns the parts the
Copilot adapter changes:

* harness-dialect sniffing (§6.3) and redacted payload logging (§6.3),
* the recall output contract (§6.2): top-level ``{"additionalContext": ...}`` with a
  short session id on every line and a ``copilot --resume <full-id>`` footer,
* on-demand trigger-phrase routing (§12.3) layered after the first-prompt check.

Every path is exception-contained: any failure is logged and the process exits 0 so a
hook can never break the agent (DESIGN §19).
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Callable

# Bootstrap sys.path so this file works both as a script (harness invokes
# `python dispatcher.py <action>`) and under pytest. adapter/ -> mem0_adapter;
# adapter/core -> the vendored flat-import modules.
_HERE = Path(__file__).resolve().parent
for _p in (_HERE.parent, _HERE.parent / "core"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

# Vendored core (flat imports: adapter/core on sys.path). Importing these pulls NO
# fastembed/mem0 — the heavy client is reached only through the injected search seam.
import hook_runner
import memory_core
from memory_core import bounded

from mem0_adapter import recall as _recall
from mem0_adapter.config import load_config_safe

# The §6.2 output contract lives in recall.format_recall (single source of truth).
RECALL_HEADING = _recall.RECALL_HEADING
RESUME_FOOTER = _recall.RESUME_FOOTER

ACTIONS = ("session-start", "user-prompt", "stop", "flush")


# ----------------------------------------------------------------- dialect sniffing


_SNAKE_MARKERS = ("stop_hook_active", "tool_use_id", "session_id", "hook_event_name")


def sniff_dialect(payload: dict) -> str:
    """Return "copilot" or "local" (DESIGN §6.3).

    Local-harness payloads carry snake_case marker fields and PascalCase event names;
    Copilot-harness payloads use camelCase event names.
    """
    if any(k in payload for k in ("stop_hook_active", "tool_use_id")):
        return "local"
    event = str(payload.get("hook_event_name") or "")
    if event and event[0].isupper():
        return "local"
    return "copilot"


# ----------------------------------------------------------------- payload logging


def log_payload(cfg, action: str, payload: dict) -> None:
    """Append a redacted one-line record to ``<data>\\logs\\hooks.jsonl`` (§6.3)."""
    try:
        log_dir = Path(cfg.data_dir) / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        redacted = memory_core.redact(json.dumps(payload, ensure_ascii=False, default=str))
        with (log_dir / "hooks.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"action": action, "payload": redacted}) + "\n")
    except OSError:
        pass


def _log_failure(cfg, exc: Exception) -> None:
    try:
        (Path(cfg.data_dir) / "plugin-errors.log").parent.mkdir(parents=True, exist_ok=True)
        with (Path(cfg.data_dir) / "plugin-errors.log").open("a", encoding="utf-8") as fh:
            fh.write(f"{type(exc).__name__}: {exc}\n")
    except OSError:
        pass


# ----------------------------------------------------------------- recall formatting


def format_recall(memories: list[dict], cfg) -> str:
    """§6.2 contract text (delegates to recall.format_recall — single source of truth)."""
    return _recall.format_recall(memories, cfg)


def recall_output(memories: list[dict], cfg, *, dialect: str = "copilot") -> dict | None:
    """Emit the recall payload in the harness's expected injection form (§6.2, §6.3).

    Copilot harness: top-level ``{"additionalContext": ...}``. Local harness: the
    Claude-plugin ``hookSpecificOutput`` envelope (VERIFY V2/V9). No results -> None.
    """
    ctx = _recall.format_recall(memories, cfg)
    if not ctx:
        return None
    if dialect == "local":
        return {"hookSpecificOutput": {
            "hookEventName": "UserPromptSubmit", "additionalContext": ctx}}
    return {"additionalContext": ctx}


# ----------------------------------------------------------------- search seam


def _default_search(store, repo, session_id, query, *, cfg):
    from mem0_adapter import local_swap

    return local_swap.local_search_memories(
        store, repo, session_id, query, cfg=cfg, top_k=cfg.top_k, operation="recall",
    )


def _trigger_match(prompt: str, cfg) -> bool:
    rx = cfg.trigger_regex()
    return bool(rx and rx.search(prompt))


def _handle_user_prompt(store, payload, cfg, search_fn, *, dialect: str = "copilot") -> dict | None:
    repo, session_id, prompt, is_first = memory_core.record_user_prompt(store, payload)
    query: str | None = None
    if is_first and len(prompt) >= max(cfg.min_query_chars, 1):
        query = prompt
    elif not is_first and _trigger_match(prompt, cfg):
        query = prompt
    if query is None:
        return None
    result = search_fn(store, repo, session_id, bounded(query, 6000), cfg=cfg)
    memories = getattr(result, "memories", None) or []
    if not memories:
        return None
    # Redact memory text at the boundary (the cold path reads raw Qdrant payloads).
    memories = [{**m, "memory": memory_core.redact(m.get("memory") or m.get("text") or "")}
                for m in memories]
    return recall_output(memories, cfg, dialect=dialect)


# ----------------------------------------------------------------- routing


def run(action: str, payload: dict, *, cfg, store=None,
        search_fn: Callable | None = None, reason: str = "manual") -> dict | None:
    """Route one hook event. Returns the output dict to print, or None (silent)."""
    search_fn = search_fn or _default_search
    owns_store = store is None
    if store is None:
        store = memory_core.EvidenceStore(Path(cfg.data_dir) / "evidence.sqlite3")
    try:
        log_payload(cfg, action, payload)
        session_id = str(payload.get("session_id") or "unknown-session")
        dialect = sniff_dialect(payload)

        if action == "session-start":
            hook_runner.recover_pending_handoffs()
            memory_core.record_session_start(store, payload)
            return None

        if action == "user-prompt":
            return _handle_user_prompt(store, payload, cfg, search_fn, dialect=dialect)

        if action == "stop":
            repo, sid = hook_runner.default_record_stop(store, payload)
            if not hook_runner.schedule_periodic_checkpoint(store, payload, repo, sid):
                hook_runner.schedule_idle_flush(store, payload, repo, sid)
            return None

        if action == "flush":
            repo = store.repo_for_session(session_id, payload.get("cwd"))
            if reason == "session-end":
                hook_runner.default_record_stop(store, payload)
            if (not store.has_inflight_flush(repo.identity, session_id)
                    and store.prepare_flush(repo, session_id, reason) is not None):
                hook_runner.hand_off_flush(payload, reason)
            return None

        return None
    except Exception as exc:  # exception containment: never break the agent (§19)
        _log_failure(cfg, exc)
        return None
    finally:
        if owns_store:
            store.close()


# ----------------------------------------------------------------- CLI entry


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="dispatcher")
    parser.add_argument("action", choices=ACTIONS)
    parser.add_argument("--reason", default="manual")
    parser.add_argument("--harness", default="")
    args = parser.parse_args(argv)

    if args.harness:
        memory_core.configure_harness(args.harness)

    cfg = load_config_safe()
    try:
        payload = json.load(sys.stdin)
        if not isinstance(payload, dict):
            payload = {}
    except (json.JSONDecodeError, OSError):
        payload = {}

    out = run(args.action, payload, cfg=cfg, reason=args.reason)
    if out:
        print(json.dumps(out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
