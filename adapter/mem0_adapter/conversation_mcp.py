#!/usr/bin/env python3
"""Conversation MCP server (DESIGN §14) — stdio JSON-RPC, registered as ``mem0-companion``.

Exposes the *archive* (not Mem0) to the agent: search past conversations, reopen one as
guaranteed Markdown, list sessions, and trace a memory back to its provenance. It is the
companion to the untouched ``mem0-local`` memory server, never a replacement.

Identity rule (mirrors mem0-local): there is no ``user_id`` argument on any tool. Reads
default to this machine's identity from config; the model never chooses a scope.

Hand-rolled JSON-RPC over stdio (same shape as the vendored ``mcp_server.py``) so the
server is light, importable, and testable without the mcp SDK. ``handle_request`` is pure;
``main()`` is the only I/O loop.
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from typing import Any

# Bootstrap (same pattern as dispatcher.py:27-31): VS Code launches this server by
# direct path from mcp.json with no PYTHONPATH, so make `mem0_adapter` importable
# from its own location first. `core` is included because memory_core backs the
# repo lookup and the evidence store (TC-PI-60..62).
_HERE = Path(__file__).resolve().parent
for _p in (_HERE.parent, _HERE.parent / "core"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from mem0_adapter import platforms

platforms.disable_mem0_telemetry()

from mem0_adapter import categories, reopen  # module-level so tests can substitute it
from mem0_adapter import tags as tags_mod

PROTOCOL_VERSION = "2024-11-05"
SERVER_NAME = "mem0-companion"
SERVER_VERSION = "0.1.0"

# Mirrors memory_core.CODING_MEMORY_CATEGORIES. Spelled out because memory_core is
# only importable once adapter/core is on sys.path (llm_provider gap G3), and the
# tool schema must be importable without it.
CATEGORIES: tuple[str, ...] = categories.USER_WRITABLE


class ToolInputError(ValueError):
    pass


# ----------------------------------------------------------------- tool schemas

TOOL_DEFS: list[dict[str, Any]] = [
    {
        "name": "conversation_search",
        "description": (
            "Full-text search over the user/assistant text of archived coding sessions. "
            "Use it to find a past conversation, not a memory. Returns the session id, "
            "where it happened, and a matched excerpt."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "minLength": 1, "maxLength": 2000},
                "project": {"type": "string"},
                "machine": {"type": "string", "description": "Restrict to one machine; default is all machines."},
                "date_from": {"type": "string", "description": "ISO date lower bound on session_start."},
                "date_to": {"type": "string", "description": "ISO date upper bound on session_start."},
                "limit": {"type": "integer", "minimum": 1, "maximum": 50},
            },
            "required": ["query"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": True, "idempotentHint": True, "openWorldHint": False},
    },
    {
        "name": "conversation_open",
        "description": (
            "Reopen an archived session as Markdown (the guaranteed path). Returns the "
            "markdown file path, and a resume command when the session can be resumed."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "session_id": {"type": "string", "minLength": 1},
                "machine": {"type": "string"},
            },
            "required": ["session_id"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": True, "idempotentHint": True, "openWorldHint": False},
    },
    {
        "name": "conversation_list",
        "description": "List archived sessions (newest first) with provenance.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "machine": {"type": "string", "description": "Restrict to one machine; default is all machines."},
                "origin": {"type": "string", "enum": ["live", "backfill"]},
                "date_from": {"type": "string"},
                "date_to": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 200},
            },
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": True, "idempotentHint": True, "openWorldHint": False},
    },
    {
        "name": "memory_search",
        "description": (
            "Search Mem0 memories (the same recall the hooks use) with provenance and "
            "reopen status attached to each hit. Scope defaults to the configured scope; "
            "repo/dir scopes use the caller-provided cwd, never the server directory."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "minLength": 1, "maxLength": 2000},
                "top_k": {"type": "integer", "minimum": 1, "maximum": 20},
                "scope": {"type": "string", "enum": ["global", "mine", "repo", "dir"]},
                "category": {
                    "type": "string",
                    "enum": list(categories.SEARCHABLE),
                    "description": "Allowed categories: " + ", ".join(categories.SEARCHABLE),
                },
                "run_id": {"type": "string"},
                "tags": {
                    "type": "array",
                    "items": {"type": "string", "minLength": 1, "maxLength": 64},
                    "maxItems": 20,
                    "description": "Optional tags to filter memories by.",
                },
                "tag_match": {
                    "type": "string",
                    "enum": ["any", "all"],
                    "description": "Match 'any' (default) or 'all' provided tags.",
                },
                "cwd": {"type": "string", "description": "Client workspace used for repo/dir scope."},
            },
            "required": ["query"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": True, "idempotentHint": True, "openWorldHint": False},
    },
    {
        "name": "memory_sources",
        "description": (
            "Trace a memory id back to its provenance: the session it came from, the "
            "event range, the archive path, and its sync state."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"memory_id": {"type": "string", "minLength": 1}},
            "required": ["memory_id"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": True, "idempotentHint": True, "openWorldHint": False},
    },
    {
        "name": "memory_add",
        "description": (
            "Save a durable fact. Always pass the current workspace path in `cwd` when a "
            "workspace is open: the server uses it to match the active chat session, and "
            "without it the write can only be matched by recency. Do not pass a user id; "
            "the server records host and identity. Use this instead of any other memory "
            "server — only this one writes provenance."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "content": {"type": "string", "minLength": 1, "maxLength": 20000},
                "category": {"type": "string", "enum": list(CATEGORIES)},
                "verbatim": {
                    "type": "boolean",
                    "description": (
                        "Store exact text with infer=False (no LLM splitting or rewriting). "
                        "Pass true for commands, scripts, runbooks, or explicit verbatim requests. "
                        "When omitted, fenced code blocks <= 4000 chars default to verbatim=true."
                    ),
                },
                "tags": {
                    "type": "array",
                    "items": {"type": "string", "minLength": 1, "maxLength": 64},
                    "maxItems": 20,
                    "description": (
                        "Optional topic tags (with or without leading #). Inline #hashtags "
                        "outside code blocks are also extracted automatically."
                    ),
                },
                "cwd": {
                    "type": "string",
                    "description": (
                        "Always pass the current workspace path when one is open; the "
                        "server uses it to match the active chat session."
                    ),
                },
            },
            "required": ["content"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "idempotentHint": False, "openWorldHint": False},
    },
    {
        "name": "memory_list",
        "description": (
            "List recent memories for this machine's identity, newest first, each with "
            "its provenance and reopen contract. Do not pass a user id; the server uses "
            "the configured identity."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
            },
            "required": [],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": True, "idempotentHint": True, "openWorldHint": False},
    },
    {
        "name": "memory_update",
        "description": (
            "Replace the text of one memory by id. The original session provenance is "
            "preserved. Secrets are redacted before the write."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "memory_id": {"type": "string", "minLength": 1},
                "text": {"type": "string", "minLength": 1, "maxLength": 20000},
                "tags": {
                    "type": "array",
                    "items": {"type": "string", "minLength": 1, "maxLength": 64},
                    "maxItems": 20,
                    "description": (
                        "Optional topic tags (with or without leading #). When supplied, "
                        "they replace the memory's tags; an empty list clears them."
                    ),
                },
            },
            "required": ["memory_id", "text"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "idempotentHint": True, "openWorldHint": False},
    },
    {
        "name": "memory_delete",
        "description": (
            "Delete one memory by id and record a tombstone, so a later memory_sources "
            "call reports why the id is gone instead of looking like missing provenance."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "memory_id": {"type": "string", "minLength": 1},
            },
            "required": ["memory_id"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "idempotentHint": True, "openWorldHint": False},
    },
    {
        "name": "wiki_list",
        "description": "List Dream wiki pages for the configured user.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "annotations": {"readOnlyHint": True, "idempotentHint": True, "openWorldHint": False},
    },
    {
        "name": "wiki_read",
        "description": "Read one Dream wiki page by slug, following redirects.",
        "inputSchema": {
            "type": "object",
            "properties": {"slug": {"type": "string", "minLength": 1}},
            "required": ["slug"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": True, "idempotentHint": True, "openWorldHint": False},
    },
]


# ----------------------------------------------------------------- tool implementations
# Each takes a `ctx` (see ConversationContext) so tests can inject a scratch cfg/registry.


def call_conversation_search(ctx, arguments: Any) -> dict[str, Any]:
    args = _as_object(arguments)
    _reject_unknown(args, {"query", "project", "machine", "date_from", "date_to", "limit"})
    query = _require_str(args, "query")
    limit = _optional_int(args, "limit", default=10, lo=1, hi=50)
    results = ctx.archive_index.search(
        query,
        # Reads default to ALL machines (TC-MCP-07); machine only narrows.
        machine=_optional_str(args, "machine"),
        project=_optional_str(args, "project"),
        date_from=_optional_str(args, "date_from"),
        date_to=_optional_str(args, "date_to"),
        limit=limit,
    )
    return {"query": query, "count": len(results), "results": results}


def call_conversation_open(ctx, arguments: Any) -> dict[str, Any]:
    from mem0_adapter import viewer

    args = _as_object(arguments)
    _reject_unknown(args, {"session_id", "machine"})
    session_id = _require_str(args, "session_id")
    machine = _optional_str(args, "machine") or ctx.machine_id
    res = viewer.render_archive(ctx.cfg, session_id, machine_id=machine,
                                registry=ctx.registry)
    if res.get("status") != "ok":
        # never fabricate a path; name the archive as the source of truth (TC-MCP-05)
        raise ToolInputError(res.get("error") or f"Session {session_id!r} not found in the archive.")
    # PI-4.6: add the UI fields. render_archive already proved the archive
    # exists, so status_for reads the session row rather than a fake path.
    row = ctx.registry.get_session(machine, session_id) or {}
    status = reopen.status_for({
        "host": row.get("host"),
        "session_id": session_id,
        # HP-2: a federated sibling row carries its own machine_id.
        "machine": row.get("machine_id") or machine,
        "session_start": row.get("session_start"),
    }, ctx.registry)
    return {
        **res,
        "workspace_path": res.get("workspace") or row.get("workspace_path"),
        "title": res.get("title") or row.get("title"),
        "ui_steps": status["ui_steps"],
        "terminal_cli_only": status["terminal_cli_only"],
        "terminal_cli_resume": status["terminal_cli_resume"],
        # CLI hosts only; a VS Code chat has no external reopen command.
        "resume_command": status["reopen_command"],
        "open_hint": f'code -r "{res["markdown_path"]}"',
    }


def call_conversation_list(ctx, arguments: Any) -> dict[str, Any]:
    args = _as_object(arguments)
    _reject_unknown(args, {"project", "machine", "origin", "date_from", "date_to", "limit"})
    origin = _optional_str(args, "origin")
    if origin is not None and origin not in ("live", "backfill"):
        raise ToolInputError("origin must be 'live' or 'backfill'.")
    limit = _optional_int(args, "limit", default=50, lo=1, hi=200)
    date_from = _optional_str(args, "date_from")
    date_to = _optional_str(args, "date_to")
    project = _optional_str(args, "project")

    rows = ctx.registry.list_sessions(machine=_optional_str(args, "machine"), origin=origin)
    if project:
        rows = [r for r in rows if r.get("project_id") == project]
    if date_from:
        rows = [r for r in rows if (r.get("session_start") or "") >= date_from]
    if date_to:
        rows = [r for r in rows if (r.get("session_start") or "") <= date_to]
    rows = sorted(rows, key=lambda r: r.get("session_start") or "", reverse=True)[:limit]
    return {"count": len(rows), "sessions": [_session_row(r) for r in rows]}


def _meta_workspace(params: Any) -> str | None:
    """Client workspace from request params ``_meta`` (never the server cwd)."""
    if not isinstance(params, dict):
        return None
    meta = params.get("_meta")
    if not isinstance(meta, dict):
        return None
    turn = meta.get("x-codex-turn-metadata")
    if isinstance(turn, dict):
        workspaces = turn.get("workspaces")
        if isinstance(workspaces, list) and workspaces:
            first = str(workspaces[0] or "").strip()
            return first or None
    return None


def call_memory_search(ctx, arguments: Any, params: Any = None) -> dict[str, Any]:
    from mem0_adapter import local_swap

    args = _as_object(arguments)
    _reject_unknown(args, {"query", "top_k", "scope", "category", "run_id", "cwd",
                           "tags", "tag_match"})
    query = _require_str(args, "query")
    top_k = _optional_int(args, "top_k", default=getattr(ctx.cfg, "top_k", 5), lo=1, hi=20)
    scope = _optional_str(args, "scope") or getattr(ctx.cfg, "search_scope", "global")
    run_id = _optional_str(args, "run_id")
    category = _optional_str(args, "category")
    # RF-10: only an explicit `tags` argument hard-filters; query hashtags are a
    # ranking signal (Phase 2), never an exclusion.
    raw_tags = args.get("tags")
    if raw_tags is not None and not isinstance(raw_tags, list):
        raise ToolInputError("tags must be an array of strings.")
    explicit_tags = tags_mod.normalize_tags(raw_tags) or None
    tag_match = args.get("tag_match", "any")
    if tag_match not in ("any", "all"):
        raise ToolInputError("tag_match must be 'any' or 'all'.")
    # repo/dir narrowing uses the CLIENT workspace; never the server cwd, and no
    # fallback to it — without a cwd the scope degrades to global (TC-MCP-13).
    cwd = _optional_str(args, "cwd") or _meta_workspace(params)
    repo = ctx.repo_for(cwd) if cwd else None
    if scope in ("repo", "dir") and repo is None:
        # No client workspace -> narrowing is impossible; degrade, never guess.
        scope = "global"
    from mem0_adapter import session_context

    ref = session_context.resolve_active_session(ctx.cfg, cwd=cwd, meta=params)
    result = local_swap.local_search_memories(
        None, repo, None, query,
        top_k=top_k, category=category, scope=scope, run_id=run_id,
        tags=explicit_tags, tag_match=tag_match,
        operation="mcp-memory-search", cfg=ctx.cfg,
    )
    memories = getattr(result, "memories", None) or []
    if memories and ref.source != "manual":
        _record_pull(ctx, ref.session_id, cwd, memories)
    # EC-4: enrich via the registry like call_memory_list, so registry tags and
    # sibling session metadata surface when the payload lacks them.
    return {"query": query, "count": len(memories),
            "memories": [_memory_row(_with_registry_provenance(m, ctx), ctx)
                         for m in memories]}


def _record_pull(ctx, session_id: str, cwd: str | None, memories: list[dict]) -> None:
    """Record MCP pulls for Turn-2 unseen filtering; never fail the search."""
    import memory_core

    path = Path(ctx.cfg.data_dir) / "evidence.sqlite3"
    if not path.exists():
        return
    store = None
    try:
        store = memory_core.EvidenceStore(path)
        repo = store.repo_for_session(session_id, cwd)
        store.mark_injected(session_id, repo.identity, memories)
    except Exception:
        pass
    finally:
        if store is not None:
            try:
                store.close()
            except Exception:
                pass


def _memory_row(m: dict, ctx) -> dict[str, Any]:
    """One memory in the MCP response: redacted text + provenance/reopen fields."""
    import memory_core

    meta = m.get("metadata") or {}
    try:
        status = reopen.status_for(meta, ctx.registry)
    except Exception:  # noqa: BLE001 - reopen bookkeeping must never fail recall
        status = {"reopenable": False, "reopen_reason": "no-archive"}
    text = str(m.get("memory") or m.get("text") or "")
    return {
        "id": m.get("id"),
        # PI-4.1: memory_id is the documented name; id stays for existing callers.
        "memory_id": m.get("id"),
        "text": memory_core.redact(text),
        "score": m.get("score"),
        "session_id": meta.get("session_id"),
        "machine": meta.get("machine") or meta.get("machine_id"),
        "host": meta.get("host"),
        "workspace": meta.get("workspace_path"),
        "project": meta.get("project_id"),
        "session_start": meta.get("session_start"),
        "tags": list(meta.get("tags") or []),
        "verbatim": bool(meta.get("verbatim", False)),
        "origin": meta.get("origin"),
        "dream_kind": meta.get("dream_kind"),
        "category": meta.get("category"),
        "categories": list(meta.get("categories") or []) if meta.get("categories") is not None else None,
        "first_seen_at": meta.get("first_seen_at"),
        "last_seen_at": meta.get("last_seen_at"),
        "encounter_count": meta.get("encounter_count"),
        "epistemic_status": meta.get("epistemic_status"),
        "dream_state": meta.get("dream_state"),
        "scope_qualifier": meta.get("scope_qualifier"),
        **status,
    }


def call_memory_add(ctx, arguments: Any, params: Any = None) -> dict[str, Any]:
    """Save a durable fact **with provenance** (PROVENANCE-INTEGRITY-SPEC PI-2).

    Order is the contract: resolve the session -> ensure the registry row -> sync
    the archive/index -> redact -> extract -> link every returned id. The archive
    therefore exists even when the extraction LLM is down, so the source stays
    discoverable. Identity is never an argument: ``cfg.user_id`` is used.
    """
    from datetime import datetime, timezone

    from mem0_adapter import (
        archive_sync,
        capture,
        llm_provider,
        session_context,
    )

    args = _as_object(arguments)
    _reject_unknown(args, {"content", "category", "cwd", "verbatim", "tags"})
    content = _require_str(args, "content")[:20000]
    category = _optional_str(args, "category")
    if category is not None and category not in CATEGORIES:
        if category in categories.RESERVED:
            raise ToolInputError(
                "Category 'synthesized_knowledge' is reserved for Dream. Allowed categories: "
                + ", ".join(CATEGORIES)
            )
        raise ToolInputError("Unknown memory category. Allowed categories: " + ", ".join(CATEGORIES))
    raw_verbatim = args.get("verbatim")
    if raw_verbatim is not None and not isinstance(raw_verbatim, bool):
        raise ToolInputError("verbatim must be a boolean.")
    raw_tags = args.get("tags")
    if raw_tags is not None and not isinstance(raw_tags, list):
        raise ToolInputError("tags must be an array of strings.")
    # RF-1: explicit boolean wins; otherwise fenced code <= 4000 chars is verbatim.
    if raw_verbatim is None:
        use_verbatim = tags_mod.has_fenced_code(content) and len(content) <= 4000
    else:
        use_verbatim = raw_verbatim
    merged_tags = tags_mod.merge_tags(raw_tags, content)
    # A missing cwd is the known cause of a recency/low match; the description and
    # the instruction block both require it whenever a workspace is open (PI-2.11).
    cwd = _optional_str(args, "cwd") or _meta_workspace(params)

    ref = session_context.resolve_active_session(ctx.cfg, cwd=cwd, meta=params)
    repo = ctx.repo_for(cwd) if cwd else None
    row = session_context.ensure_session(ctx.registry, ctx.cfg, ref, repo=repo,
                                         workspace_path=cwd)

    sync: dict[str, Any] = {"status": "skipped", "indexed": False}
    if ref.source != "manual":
        sync = archive_sync.sync_archive_and_index(
            ctx.cfg, session_id=ref.session_id, hook_input={"cwd": cwd},
            registry=ctx.registry, repo=repo,
        )

    quality = ("manual" if ref.source == "manual"
               else "full" if sync.get("status") == "ok"
               else "metadata-only")
    session_start = (row or {}).get("session_start") or (
        datetime.now(timezone.utc).isoformat(timespec="seconds")
    )

    metadata: dict[str, Any] = {
        "source_agent": getattr(ctx.cfg, "source_agent", None) or "vscode-copilot",
        "host": getattr(ctx.cfg, "host", None) or "unknown",
        "session_id": ref.session_id,
        "workspace_path": cwd or (row or {}).get("workspace_path"),
        "project_id": getattr(repo, "project_id", None) if repo else None,
        "repo_root": getattr(repo, "root", None) if repo else None,
        "git_remote": getattr(repo, "identity", None) if repo else None,
        "branch": getattr(repo, "branch", None) if repo else None,
        "session_start": session_start,
        "first_seen_at": session_start,
        "last_seen_at": session_start,
        "encounter_count": 1,
        "origin": "live",
        "machine": ctx.cfg.machine_id,
        "capture_version": capture.CAPTURE_VERSION,
        "provenance_quality": quality,
        "memory_source": "memory_add",
    }
    if category:
        metadata["categories"] = [category]
    if merged_tags:
        metadata["tags"] = merged_tags
    if use_verbatim:
        metadata["verbatim"] = True
    metadata = capture.strip_identity_keys(metadata)

    def _reopen() -> dict[str, Any]:
        try:
            return reopen.status_for(metadata, ctx.registry)
        except Exception:  # noqa: BLE001 - reopen must never fail a write
            return {"reopen_kind": "none", "reopenable": False, "actionable": False,
                    "reopen_reason": "no-archive", "title": None,
                    "ui_steps": [], "terminal_cli_only": False,
                    "terminal_cli_resume": None, "reopen_command": None,
                    "agent_instruction": reopen.STOP_INSTRUCTION}

    match = {"matched_on": ref.matched_on, "confidence": ref.confidence,
             "ambiguous": ref.ambiguous}

    if use_verbatim:
        # RF-2: infer=False never leaves the machine (local embeddings only), so
        # only secrets are redacted — commands and OS paths stay byte-identical.
        import memory_core

        messages = [{"role": "user", "content": memory_core.redact(content)}]
    else:
        messages = llm_provider.redact_before_egress(
            [{"role": "user", "content": content}], ctx.cfg
        )
    try:
        # llm_provider.memory() honours the configured extraction provider
        # (openai/anthropic/bedrock); for stack/auto it delegates to
        # local_swap.memory(), so the existing test seam still applies (PI-2.10).
        mem = llm_provider.memory(ctx.cfg)
        insert_marker, barrier_result = capture._begin_alias_insert(ctx.cfg, ref.session_id)
        if barrier_result:
            return barrier_result
        try:
            if use_verbatim:
                res = mem.add(
                    messages, user_id=ctx.cfg.user_id, run_id=ref.session_id,
                    metadata=metadata, infer=False,
                )
            else:
                res = mem.add(
                    messages, user_id=ctx.cfg.user_id, run_id=ref.session_id,
                    metadata=metadata, infer=True,
                    prompt=capture.MEMORY_ADD_INSTRUCTIONS,
                )
        except TypeError:
            # RF-3: an older mem0 add() has no `prompt` kwarg — retry without it.
            res = mem.add(
                messages, user_id=ctx.cfg.user_id, run_id=ref.session_id,
                metadata=metadata, infer=not use_verbatim,
            )
        finally:
            capture._unmark_alias_insert(insert_marker)
    except Exception as exc:  # noqa: BLE001 - a provider failure is a result, not an error
        return {
            "status": "error",
            "retryable": True,
            "reason": str(exc),
            "memory_ids": [],
            "session_id": ref.session_id,
            "session_source": ref.source,
            "session_match": match,
            "provenance_quality": quality,
            "archive_path": sync.get("archive_path"),
            "reopen": _reopen(),
            "verbatim": use_verbatim,
            "tags": merged_tags,
        }

    ids = [item.get("id") for item in (res or {}).get("results", []) if item.get("id")]
    for memory_id in ids:
        try:
            # link_memory never rewrites session_id on conflict (S710), so an
            # update of an older memory keeps its original provenance.
            ctx.registry.link_memory(memory_id, ctx.cfg.machine_id, ref.session_id,
                                     tags=merged_tags or None)
        except Exception:  # noqa: BLE001 - a link failure must not lose the memory
            pass

    return {
        "status": "ok",
        "memory_ids": ids,
        "session_id": ref.session_id,
        "session_source": ref.source,
        "session_match": match,
        "provenance_quality": quality,
        "archive_path": sync.get("archive_path"),
        "reopen": _reopen(),
        "verbatim": use_verbatim,
        "tags": merged_tags,
    }


def _with_registry_provenance(m: dict, ctx) -> dict:
    """Prefer the registry over payload metadata for machine/session (PI-4.1).

    The metadata a memory carries can name a machine this registry has no row
    for, which would silently drop the title and reopen fields. The registry is
    the provenance source of truth; metadata is the fallback.
    """
    meta = dict(m.get("metadata") or {})
    memory_id = m.get("id")
    if not memory_id:
        return {**m, "metadata": meta}
    try:
        row = ctx.registry.session_for_memory(memory_id)
    except Exception:  # noqa: BLE001 - provenance enrichment is best-effort
        row = None
    if row:
        meta["machine"] = row.get("machine_id") or meta.get("machine")
        meta["session_id"] = row.get("session_id") or meta.get("session_id")
        for key, column in (("host", "host"), ("workspace_path", "workspace_path"),
                            ("project_id", "project_id"),
                            ("session_start", "session_start")):
            if not meta.get(key) and row.get(column):
                meta[key] = row[column]
        # RF-10: the registry is the provenance source of truth for tags too —
        # passive capture writes tags only to tags_json, never to the payload.
        if not meta.get("tags") and row.get("tags"):
            meta["tags"] = row["tags"]
    return {**m, "metadata": meta}


def call_memory_list(ctx, arguments: Any) -> dict[str, Any]:
    """Recent memories for this machine's identity, with provenance (PI-6.1).

    mem0 2.x takes entity ids inside ``filters`` and caps with ``top_k``; a
    top-level ``user_id`` kwarg is rejected, and there is never one here.
    """
    from mem0_adapter import llm_provider

    args = _as_object(arguments)
    _reject_unknown(args, {"limit"})
    limit = _optional_int(args, "limit", default=20, lo=1, hi=100)
    try:
        res = llm_provider.memory(ctx.cfg).get_all(
            filters={"user_id": ctx.cfg.user_id}, top_k=min(300, limit * 3))
    except Exception as exc:  # noqa: BLE001 - a provider failure is a result
        return {"status": "error", "retryable": True, "reason": str(exc),
                "count": 0, "memories": []}
    items = [
        item for item in (res or {}).get("results") or []
        if not (item.get("metadata") or {}).get("archived")
    ]
    items.sort(key=lambda item: str(item.get("created_at") or ""), reverse=True)
    rows = [
        _memory_row(_with_registry_provenance(item, ctx), ctx)
        for item in items[:limit]
    ]
    return {"status": "ok", "count": len(rows), "memories": rows}


def call_memory_update(ctx, arguments: Any) -> dict[str, Any]:
    """Replace one memory's text, keeping its provenance (PI-6.2).

    ``text=`` is the mem0 2.x spelling (``data=`` is deprecated). Metadata is
    untouched, and ``link_memory`` is never re-issued, so an edit cannot steal
    the session the memory was born in (S710).
    """
    from mem0_adapter import llm_provider, local_swap

    args = _as_object(arguments)
    _reject_unknown(args, {"memory_id", "text", "tags"})
    memory_id = _require_str(args, "memory_id")
    try:
        artifact = ctx.ledger.get_artifact(ctx.cfg.user_id, memory_id)
    except Exception:
        artifact = None
    payload = local_swap.payload_for_memory(ctx.cfg, memory_id) or {}
    if artifact is not None or payload.get("origin") == "dream":
        raise ToolInputError(
            "Synthesized knowledge is regenerated by Dream. Update one of its supporting "
            "memories (see memory_sources) or add a new memory."
        )
    text = _require_str(args, "text")[:20000]
    norm_tags: list[str] | None = None
    if "tags" in args:
        raw_tags = args.get("tags")
        if not isinstance(raw_tags, list):
            raise ToolInputError("tags must be an array of strings.")
        norm_tags = tags_mod.normalize_tags(raw_tags)
    redacted = llm_provider.redact_before_egress(
        [{"role": "user", "content": text}], ctx.cfg)[0]["content"]
    from mem0_adapter import locks

    try:
        with locks.qdrant_write_lock(ctx.cfg, 5.0):
            try:
                res = llm_provider.memory(ctx.cfg).update(memory_id, text=redacted)
            except Exception as exc:  # noqa: BLE001 - a provider failure is a result
                return {"status": "error", "retryable": True, "reason": str(exc),
                        "memory_id": memory_id}
            out = {"status": "ok", "memory_id": memory_id,
                   "memory": (res or {}).get("memory") or redacted}
            if norm_tags is not None:
                # RF-5: tags live in the registry (authoritative) and best-effort in the
                # Qdrant payload. Neither may fail the text update that already succeeded.
                try:
                    ctx.registry.update_memory_tags(memory_id, norm_tags)
                except Exception:  # noqa: BLE001 - provenance write is best-effort
                    pass
                try:
                    import inspect

                    patch = local_swap.set_memory_payload_fields
                    supports_lock_held = "lock_held" in inspect.signature(patch).parameters
                    if supports_lock_held:
                        patch(ctx.cfg, memory_id, {"tags": norm_tags}, lock_held=True)
                    else:
                        # Legacy test doubles predate the lock_held keyword.
                        patch(ctx.cfg, memory_id, {"tags": norm_tags})
                except Exception:  # noqa: BLE001 - payload patch is best-effort
                    pass
                out["tags"] = norm_tags
            try:
                ctx.ledger.mark_artifacts_stale(ctx.cfg.user_id, parent_id=memory_id)
            except Exception:
                pass
            return out
    except locks.LockTimeout:
        return {"status": "error", "retryable": True, "reason": "write-lock-timeout",
                "memory_id": memory_id}


def call_memory_delete(ctx, arguments: Any) -> dict[str, Any]:
    """Delete a memory and tombstone its provenance (PI-6.3).

    The tombstone is written only after Qdrant confirms the delete, so a failed
    delete never marks a live memory as gone.
    """
    from mem0_adapter import llm_provider

    args = _as_object(arguments)
    _reject_unknown(args, {"memory_id"})
    memory_id = _require_str(args, "memory_id")
    from mem0_adapter import locks, orientation, payload_ops, local_swap

    try:
        with locks.qdrant_write_lock(ctx.cfg, 5.0):
            try:
                artifact = ctx.ledger.get_artifact(ctx.cfg.user_id, memory_id)
            except Exception:
                artifact = None
            payload = local_swap.payload_for_memory(ctx.cfg, memory_id) or {}
            already_tombstoned = ctx.registry.get_tombstone(memory_id) is not None
            if not already_tombstoned:
                try:
                    llm_provider.memory(ctx.cfg).delete(memory_id)
                except Exception as exc:  # noqa: BLE001 - a provider failure is a result
                    return {"status": "error", "retryable": True, "reason": str(exc),
                            "memory_id": memory_id}
                try:
                    ctx.registry.tombstone(memory_id, reason="memory_delete")
                except Exception as exc:  # noqa: BLE001 - the memory is gone either way
                    return {"status": "ok", "memory_id": memory_id,
                            "tombstoned": False, "reason": f"tombstone failed: {exc}"}
            archived_ids = set()
            try:
                lineage_rows = ctx.ledger.artifacts_citing(ctx.cfg.user_id, memory_id)
            except Exception:
                lineage_rows = []
            try:
                for lineage in lineage_rows:
                    artifact_id = lineage["child_memory_id"]
                    result = payload_ops.patch_payload(
                        ctx.cfg, artifact_id,
                        {"archived": True, "dream_state": "source_deleted"}, lock_held=True,
                    )
                    if result.status == "ok":
                        archived_ids.add(artifact_id)
                        ctx.ledger.set_artifact_state(ctx.cfg.user_id, artifact_id, "source_deleted")
                    elif result.status != "missing":
                        return {"status": "error", "retryable": True,
                                "reason": "cascade-incomplete", "memory_id": memory_id,
                                "deleted": True}
            except Exception:
                return {"status": "error", "retryable": True, "reason": "cascade-incomplete",
                        "memory_id": memory_id, "deleted": True}
            if artifact is not None or payload.get("origin") == "dream":
                try:
                    ctx.ledger.set_artifact_state(ctx.cfg.user_id, memory_id, "deleted")
                except Exception:
                    return {"status": "error", "retryable": True, "reason": "cascade-incomplete",
                            "memory_id": memory_id, "deleted": True}
            if orientation.index_path(ctx.cfg).exists() and not orientation.rewrite_without(
                ctx.cfg, {memory_id, *archived_ids}, lock_held=True
            ):
                return {"status": "error", "retryable": True,
                        "reason": "cascade-incomplete", "memory_id": memory_id,
                        "deleted": True}
            return {"status": "ok", "memory_id": memory_id, "tombstoned": True,
                    "cascade": {"artifacts_archived": len(archived_ids), "index_rewritten": True}}
    except locks.LockTimeout:
        return {"status": "error", "retryable": True, "reason": "write-lock-timeout",
                "memory_id": memory_id}


def call_wiki_list(ctx, arguments: Any) -> dict[str, Any]:
    args = _as_object(arguments)
    _reject_unknown(args, set())
    if not (getattr(ctx.cfg, "dream", {}) or {}).get("wiki_enabled", False):
        raise ToolInputError("Unknown tool: wiki_list")
    from mem0_adapter.dream import wiki

    return {"status": "ok", "pages": wiki.list_pages(ctx.cfg)}


def call_wiki_read(ctx, arguments: Any) -> dict[str, Any]:
    args = _as_object(arguments)
    _reject_unknown(args, {"slug"})
    slug = _require_str(args, "slug")
    if not (getattr(ctx.cfg, "dream", {}) or {}).get("wiki_enabled", False):
        raise ToolInputError("Unknown tool: wiki_read")
    from mem0_adapter.dream import wiki

    content = wiki.read_page(ctx.cfg, slug)
    return {"status": "ok" if content else "not-found", "slug": slug, "content": content}


def call_memory_sources(ctx, arguments: Any) -> dict[str, Any]:
    args = _as_object(arguments)
    _reject_unknown(args, {"memory_id"})
    memory_id = _require_str(args, "memory_id")
    from mem0_adapter import local_swap

    try:
        artifact = ctx.ledger.get_artifact(ctx.cfg.user_id, memory_id)
        lineage = ctx.ledger.lineage_for(ctx.cfg.user_id, memory_id)
    except Exception:
        artifact, lineage = None, []
    payload = local_swap.payload_for_memory(ctx.cfg, memory_id) or {}
    if artifact is not None or payload.get("origin") == "dream":
        parent_ids = [item["parent_memory_id"] for item in lineage] or list(payload.get("source_memory_ids") or [])
        sources = []
        for parent_id in parent_ids:
            parent_row = ctx.registry.session_for_memory(parent_id)
            tombstone = ctx.registry.get_tombstone(parent_id)
            parent_state = "unknown"
            if parent_row is not None:
                parent_state = "active"
                try:
                    state = ctx.ledger.get_state(parent_id)
                    parent_state = state.get("dream_state") if state else "active"
                except Exception:
                    pass
            elif tombstone is not None:
                parent_state = "tombstoned"
                provenance = tombstone.get("provenance_json") or {}
                if isinstance(provenance, str):
                    try:
                        provenance = json.loads(provenance)
                    except ValueError:
                        provenance = {}
                parent_row = provenance if isinstance(provenance, dict) else {}
            sources.append({
                "memory_id": parent_id, "parent_state": parent_state,
                "session_id": (parent_row or {}).get("session_id"),
                "machine": (parent_row or {}).get("machine_id"),
                "host": (parent_row or {}).get("host"),
                "title": (parent_row or {}).get("title"),
                "workspace": (parent_row or {}).get("workspace_path"),
                "project": (parent_row or {}).get("project_id"),
                "archive_path": (parent_row or {}).get("archive_path"),
                **reopen.status_for(parent_row or {}, ctx.registry),
            })
        return {
            "status": "ok", "memory_id": memory_id, "origin": "dream",
            "supporting_sources": sources,
            **reopen.status_for(payload or {"origin": "dream"}, ctx.registry),
        }
    row = ctx.registry.session_for_memory(memory_id)
    if row is None:
        # Distinguish the reasons so the caller is never left guessing (S709/S713).
        tomb = ctx.registry.get_tombstone(memory_id)
        if tomb:
            # Report the stored reason: a user delete must not read as a dedupe.
            reason = tomb.get("reason") or "dedupe"
            replaced = tomb.get("replaced_by")
            raise ToolInputError(
                f"Memory {memory_id!r} was tombstoned ({reason})"
                + (f", superseded by {replaced!r}." if replaced else "."))
        if ctx.registry.is_dup_marked(memory_id):
            raise ToolInputError(f"Memory {memory_id!r} is marked as a duplicate.")
        # PI-4.3: the stored Qdrant payload is the last provenance left.
        from mem0_adapter import local_swap

        payload = local_swap.payload_for_memory(ctx.cfg, memory_id)
        if payload and payload.get("session_id"):
            return {
                "status": "ok",
                "memory_id": memory_id,
                "provenance_quality": "metadata-only",
                "source": "payload",
                **reopen.status_for(payload, ctx.registry),
            }
        # PI-4.4: nothing is known. This is a normal result, not an error — the
        # caller must stop instead of probing host storage for a session id.
        return {
            "status": "no-provenance",
            "memory_id": memory_id,
            "reopen_kind": "none",
            "reopenable": False,
            "actionable": False,
            "agent_instruction": reopen.STOP_INSTRUCTION,
            "message": f"No provenance for memory {memory_id!r}.",
        }
    if ctx.registry.is_dup_marked(memory_id):
        # A dup-marked memory still has a row, but it is superseded (S713).
        raise ToolInputError(f"Memory {memory_id!r} is marked as a duplicate.")
    out = {
        "memory_id": memory_id,
        "session_id": row["session_id"],
        "machine": row["machine_id"],
        "origin": row.get("origin"),
        "source_agent": row.get("source_agent"),
        "host": row.get("host"),
        "title": row.get("title"),
        "workspace": row.get("workspace_path"),
        "project": row.get("project_id"),
        "repo_root": row.get("repo_root"),
        "branch": row.get("branch"),
        "archive_path": row.get("archive_path"),
        "session_start": row.get("session_start"),
        "session_end": row.get("session_end"),
        "event_range": [row.get("event_range_start"), row.get("event_range_end")],
        "sync_state": row.get("sync_state"),
        "tags": row.get("tags") or [],
    }
    # Reopen fields ride alongside the provenance row; the row's own archive_path
    # is authoritative (status_for only checks reopen-readiness, not existence).
    status = reopen.status_for({
        "host": row.get("host"),
        "source_harness": row.get("host"),
        "session_id": row["session_id"],
        "machine": row["machine_id"],
        "archive_path": row.get("archive_path"),
        "provenance_quality": row.get("provenance_quality") or "full",
    }, ctx.registry)
    for key, value in status.items():
        if key != "archive_path":
            out[key] = value
    try:
        out["memory_state"] = ctx.ledger.get_state(memory_id) or {}
        out["encounters"] = ctx.ledger.encounters_for(ctx.cfg.user_id, memory_id)
        out["derived_artifacts"] = [
            item["child_memory_id"]
            for item in ctx.ledger.artifacts_citing(ctx.cfg.user_id, memory_id)
        ]
    except Exception:
        pass
    return out


def _session_row(r: dict[str, Any]) -> dict[str, Any]:
    return {
        "session_id": r["session_id"],
        "machine": r["machine_id"],
        "origin": r.get("origin"),
        "host": r.get("host"),
        "title": r.get("title"),
        "workspace": r.get("workspace_path"),
        "project": r.get("project_id"),
        "session_start": r.get("session_start"),
        "session_end": r.get("session_end"),
        "archive_path": r.get("archive_path"),
    }


# ----------------------------------------------------------------- context


class ConversationContext:
    """Wires config + registry + archive index for the tools.

    Identity is fixed here (server-side), never a tool argument: ``machine_id`` comes
    from config and every read is scoped to it (TC-MCP-07).
    """

    def __init__(self, cfg, *, registry=None, archive_index=None, audit=None,
                 federate=True) -> None:
        from mem0_adapter import archive_index as ai
        from mem0_adapter import mcp_audit
        from mem0_adapter.provenance import open_registry

        self.cfg = cfg
        self.machine_id = cfg.machine_id
        self._own_registry = registry is None
        self._own_index = archive_index is None
        # HP-2 (TDD §0 item 4): each AUTO-OPENED slot federates independently with
        # sibling *-plugin data dirs; injected registry/archive_index slots are
        # used verbatim (never wrapped).
        from mem0_adapter import federation

        if registry is not None:
            self.registry = registry
        elif federate:
            self.registry = federation.open_federated_registry(cfg)
        else:
            self.registry = open_registry(cfg)
        if archive_index is not None:
            self.archive_index = archive_index
        elif federate:
            # registry enables a one-time auto-rebuild if the index predates the title column (F7).
            self.archive_index = federation.open_federated_archive_index(
                cfg, registry=self.registry)
        else:
            self.archive_index = ai.ArchiveIndex(ai.index_path(cfg),
                                                 registry=self.registry)
        # F10: audit sink; tests inject a collector instead of the file writer.
        self.audit = audit if audit is not None else mcp_audit
        self._initialized_logged = False

    @property
    def ledger(self):
        if getattr(self, "_ledger", None) is None:
            from mem0_adapter import ledger

            self._ledger = ledger.open_ledger(self.cfg)
        return self._ledger

    def repo_for(self, cwd: str):
        """Resolve a client workspace to a repo context; None on any failure."""
        import memory_core

        try:
            return memory_core.resolve_repo(cwd) or None
        except Exception:  # noqa: BLE001 - a bad client path must not fail the call
            return None

    def close(self) -> None:
        if getattr(self, "_ledger", None) is not None:
            self._ledger.close()
        if self._own_registry:
            self.registry.close()
        if self._own_index:
            self.archive_index.close()


# ----------------------------------------------------------------- argument helpers


def _as_object(arguments: Any) -> dict[str, Any]:
    if arguments is None:
        return {}
    if not isinstance(arguments, dict):
        raise ToolInputError("Tool arguments must be an object.")
    return arguments


def _reject_unknown(args: dict[str, Any], allowed: set[str]) -> None:
    unknown = set(args) - allowed
    if unknown:
        raise ToolInputError(f"Unknown argument: {sorted(unknown)[0]}")


def _require_str(args: dict[str, Any], key: str) -> str:
    v = args.get(key)
    if not isinstance(v, str) or not v.strip():
        raise ToolInputError(f"{key} must be a non-empty string.")
    return v.strip()


def _optional_str(args: dict[str, Any], key: str) -> str | None:
    v = args.get(key)
    if v is None:
        return None
    if not isinstance(v, str) or not v.strip():
        raise ToolInputError(f"{key} must be a non-empty string when provided.")
    return v.strip()


def _optional_int(args: dict[str, Any], key: str, *, default: int, lo: int, hi: int) -> int:
    v = args.get(key)
    if v is None:
        return default
    if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
        raise ToolInputError(f"{key} must be an integer from {lo} to {hi}.")
    return v


# ----------------------------------------------------------------- JSON-RPC


def _tool_response(payload: Any, *, is_error: bool = False) -> dict[str, Any]:
    text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
    return {"content": [{"type": "text", "text": text}], "isError": is_error}


def _dispatch(ctx: ConversationContext, name: str, arguments: Any,
              params: Any = None) -> dict[str, Any]:
    if name == "conversation_search":
        return call_conversation_search(ctx, arguments)
    if name == "conversation_open":
        return call_conversation_open(ctx, arguments)
    if name == "conversation_list":
        return call_conversation_list(ctx, arguments)
    if name == "memory_search":
        return call_memory_search(ctx, arguments, params)
    if name == "memory_add":
        return call_memory_add(ctx, arguments, params)
    if name == "memory_sources":
        return call_memory_sources(ctx, arguments)
    if name == "memory_list":
        return call_memory_list(ctx, arguments)
    if name == "memory_update":
        return call_memory_update(ctx, arguments)
    if name == "memory_delete":
        return call_memory_delete(ctx, arguments)
    if name in ("wiki_list", "wiki_read"):
        if not (getattr(ctx.cfg, "dream", {}) or {}).get("wiki_enabled", False):
            raise ToolInputError(f"Unknown tool: {name}")
        if name == "wiki_list":
            return call_wiki_list(ctx, arguments)
        return call_wiki_read(ctx, arguments)
    raise ToolInputError(f"Unknown tool: {name}")


def handle_request(message: Any, ctx: ConversationContext) -> dict[str, Any] | None:
    if not isinstance(message, dict):
        return None
    request_id = message.get("id")
    method = message.get("method")

    if method == "notifications/initialized":
        return None
    if method == "initialize":
        requested = (message.get("params") or {}).get("protocolVersion")
        # F10/S1003: one initialize line per process, with the client identity.
        if not ctx._initialized_logged:
            ctx._initialized_logged = True
            ctx.audit.record(server=SERVER_NAME, tool="initialize", kind="initialize",
                             rpc_id=request_id,
                             client=(message.get("params") or {}).get("clientInfo"))
        return {
            "jsonrpc": "2.0",
            "id": request_id,
            "result": {
                "protocolVersion": requested or PROTOCOL_VERSION,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            },
        }
    if method == "ping":
        return {"jsonrpc": "2.0", "id": request_id, "result": {}}
    if method == "tools/list":
        enabled = bool((getattr(ctx.cfg, "dream", {}) or {}).get("wiki_enabled", False))
        tools = TOOL_DEFS if enabled else [tool for tool in TOOL_DEFS if tool["name"] not in ("wiki_list", "wiki_read")]
        return {"jsonrpc": "2.0", "id": request_id, "result": {"tools": tools}}
    if method == "tools/call":
        params = message.get("params") or {}
        name = params.get("name")
        started = time.perf_counter()
        status = "ok"
        failure: Exception | None = None
        payload: Any = None
        try:
            if name in ("memory_search", "memory_add"):
                # _meta lives on params: memory_search reads the client workspace
                # from it, memory_add reads the session id (PI-2.2).
                payload = _dispatch(ctx, name, params.get("arguments"), params)
            else:
                payload = _dispatch(ctx, name, params.get("arguments"))
            result = _tool_response(payload)
        except ToolInputError as exc:
            status, failure = "error", exc
            result = _tool_response(str(exc), is_error=True)
        except Exception as exc:  # never leak a traceback to the agent
            status, failure = "error", exc
            result = _tool_response(f"Conversation tool failed: {exc}", is_error=True)
        finally:
            # F10/S1001: exactly one audit line per tools/call, ok or error.
            try:
                ctx.audit.record(server=SERVER_NAME, tool=str(name),
                                 arguments=params.get("arguments"), result=payload,
                                 status=status, error=failure,
                                 duration_ms=(time.perf_counter() - started) * 1000,
                                 rpc_id=request_id)
            except Exception:  # noqa: BLE001 - auditing must never break the call
                pass
        return {"jsonrpc": "2.0", "id": request_id, "result": result}
    if request_id is None:
        return None
    return {"jsonrpc": "2.0", "id": request_id,
            "error": {"code": -32601, "message": "Method not found"}}


def main(argv: list[str] | None = None) -> int:
    import argparse

    from mem0_adapter import mcp_audit
    from mem0_adapter.config import load_config

    # HP-1: an explicit --data-dir/--plugin-data-dir wins over inherited env
    # vars and config.json, without changing load_config's precedence: strip
    # the data-dir env keys from a per-call copy and set the flag value there.
    parser = argparse.ArgumentParser(
        prog="mem0-conversation-mcp",
        description="mem0-companion conversation/memory MCP server (stdio).",
    )
    parser.add_argument("--data-dir", "--plugin-data-dir", dest="data_dir",
                        default=None,
                        help="Override the plugin data directory (wins over "
                             "MEM0_CODE_DATA_DIR / PLUGIN_OPTION_DATA_DIR / config.json).")
    ns, _unknown = parser.parse_known_args(argv)

    if ns.data_dir:
        env = {k: v for k, v in os.environ.items()
               if k.upper() not in ("MEM0_CODE_DATA_DIR", "PLUGIN_OPTION_DATA_DIR")}
        env["MEM0_CODE_DATA_DIR"] = str(ns.data_dir)
        cfg = load_config(data_dir=ns.data_dir, env=env)
    else:
        cfg = load_config()
    mcp_audit.configure(cfg)
    ctx = ConversationContext(cfg)
    try:
        for raw_line in sys.stdin:
            try:
                message = json.loads(raw_line)
                response = handle_request(message, ctx)
            except json.JSONDecodeError:
                response = {"jsonrpc": "2.0", "id": None,
                            "error": {"code": -32700, "message": "Parse error"}}
            except Exception:
                response = {"jsonrpc": "2.0", "id": None,
                            "error": {"code": -32603, "message": "Internal error"}}
            if response is not None:
                sys.stdout.write(json.dumps(response, separators=(",", ":")) + "\n")
                sys.stdout.flush()
    finally:
        ctx.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
