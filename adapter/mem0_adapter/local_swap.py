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

import math
import re
import socket
import subprocess
import sys
import time
from datetime import datetime, timezone
from typing import Any, Callable

from mem0_adapter import platforms, scoping

LOCAL_API_KEY_SENTINEL = "local-stack"

# Stack endpoints (loopback only — SPEC §4 no-cloud). Used by the doctor probe.
QDRANT_HOST, QDRANT_PORT = "127.0.0.1", 6333
LLM_HOST, LLM_PORT = "127.0.0.1", 3030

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
    platforms.log_stderr(f"[mem0-adapter] {msg}")  # pythonw: stderr may be None (§6.4)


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


# ---------------------------------------------------------------- lazy mem0 client


_MEMORY_SINGLETON: Any = None


def _inject_stack_path(cfg) -> None:
    """Put the configured mem0 install + its venv site-packages on sys.path so the
    repo venv can import ``mem0_local``/``mem0`` (DESIGN §5.4 path injection)."""
    import os

    root = str(getattr(cfg, "mem0_install", "") or "").strip()
    if not root:
        return
    for p in (root, os.path.join(root, ".venv", "Lib", "site-packages"),
              os.path.join(root, ".venv", "lib", "site-packages")):
        if p and os.path.isdir(p) and p not in sys.path:
            sys.path.insert(0, p)


DEFAULT_FACTORY_SPEC = "mem0_local:get_memory"


def parse_factory_spec(spec: str | None) -> tuple[str, str]:
    """Split a ``"module:function"`` factory spec. A bare module name means
    ``<module>:get_memory`` (the historical shape)."""
    text = str(spec or DEFAULT_FACTORY_SPEC).strip()
    module, _, func = text.partition(":")
    module = module.strip()
    func = func.strip() or "get_memory"
    if not module:
        raise LocalSwapError(f"mem0_factory {spec!r} is missing its module name")
    return module, func


def resolve_factory(cfg=None) -> Callable[[], Any]:
    """Import the configured stack factory and return the callable.

    The module name comes from ``config.mem0_factory`` because the bootstrap that
    builds a configured ``Memory`` is NOT part of mem0 itself — it is whatever the
    local stack happens to ship (``mem0_local.get_memory`` here, ``mem0_mcp.build_memory``
    elsewhere). Hard-coding one name welded the adapter to a single machine.
    """
    if cfg is None:
        from mem0_adapter import config as _config

        cfg = _config.load_config_safe()
    _inject_stack_path(cfg)
    module_name, func_name = parse_factory_spec(getattr(cfg, "mem0_factory", ""))
    try:
        module = __import__(module_name, fromlist=[func_name])
    except ImportError as exc:
        raise LocalSwapError(
            f"cannot import the mem0 stack factory {module_name!r} "
            f"(mem0_install={getattr(cfg, 'mem0_install', '')!r}): {exc}. "
            f"Set mem0_factory in {getattr(cfg, 'config_path', 'config.json')} to the "
            "module:function that returns a configured mem0 Memory on this machine "
            f"(current: {getattr(cfg, 'mem0_factory', '') or DEFAULT_FACTORY_SPEC!r})."
        ) from exc
    factory = getattr(module, func_name, None)
    if factory is None:
        raise LocalSwapError(
            f"module {module_name!r} has no attribute {func_name!r} "
            f"(mem0_factory={module_name}:{func_name})"
        )
    if not callable(factory):
        raise LocalSwapError(
            f"mem0_factory target {module_name}:{func_name} is not callable"
        )
    return factory


def memory(cfg=None):
    """Lazy singleton around the configured stack factory. Connection errors never
    raised at import; they surface on first use and are handled by the callers."""
    global _MEMORY_SINGLETON
    if _MEMORY_SINGLETON is not None:
        return _MEMORY_SINGLETON
    _MEMORY_SINGLETON = resolve_factory(cfg)()
    return _MEMORY_SINGLETON


def reset_memory_singleton() -> None:
    """Test seam: drop the cached client."""
    global _MEMORY_SINGLETON
    _MEMORY_SINGLETON = None


def payload_for_memory(cfg, memory_id: str) -> dict | None:
    """Qdrant payload metadata for one memory id (SPEC PI-4.3 fallback).

    Used when the provenance registry has no row: the metadata mem0 stored with
    the memory is the only provenance left. Returns the flattened metadata dict
    (with ``id`` set) or None on any failure — never raises.
    """
    try:
        item = memory(cfg).get(memory_id)  # mem0 2.x: {id, memory, metadata}
    except Exception:  # noqa: BLE001 - provenance lookup must never raise
        return None
    if not item:
        return None
    meta = dict(item.get("metadata") or {})
    meta.setdefault("id", memory_id)
    return meta


def set_memory_payload_fields(
    cfg, memory_id: str, fields: dict, *, lock_held: bool = False
) -> bool:
    """Best-effort CAS payload patch; never raises into a text update."""
    from mem0_adapter import payload_ops

    result = payload_ops.patch_payload(
        cfg, memory_id, fields, lock_held=lock_held
    )
    return result.status == "ok"


# ---------------------------------------------------------------- §5.4 filter builder


def _build_search_filters(user: str, repo: Any, *, scope: str, run_id: str | None) -> dict:
    """OSS-correct filter shape (delegates to :mod:`mem0_adapter.scoping`).

    mem0 OSS requires a top-level ``user_id``/``agent_id``/``run_id`` and matches
    metadata fields as *top-level* keys (it rejects the ``{"metadata": {...}}`` nesting
    the platform API uses). ``scoping.build_search_filters`` is the single source of
    truth for the scope model (UNIVERSAL-MEMORY-DESIGN §2/§4).
    """
    return scoping.build_search_filters(user, repo, scope=scope, run_id=run_id)


# ---------------------------------------------------------------- §5.5 ranking


def _age_days(meta: dict, created_at: str | None) -> float:
    from mem0_adapter import recall

    return recall._age_days(meta, created_at)


def _rank(memories: list[dict], *, current_project: str | None) -> list[dict]:
    """final = 0.65*vector + 0.25*recency + 0.10*project (DESIGN §5.5)."""
    scored: list[tuple[float, dict]] = []
    for m in memories:
        try:
            vector = min(max(float(m.get("score", 0.0)), 0.0), 1.0)
        except (TypeError, ValueError):
            vector = 0.0
        meta = m.get("metadata") or {}
        recency = math.exp(-_age_days(meta, m.get("created_at")) / 365.0)
        project = 1.0 if current_project and meta.get("project_id") == current_project else 0.0
        final = 0.65 * vector + 0.25 * recency + 0.10 * project
        scored.append((final, m))
    scored.sort(key=lambda t: t[0], reverse=True)
    return [m for _, m in scored]


# ---------------------------------------------------------------- §5.4 search (cold path)


_SEARCHER_SINGLETON: Any = None
_SEARCHER_KEY: tuple | None = None


def searcher(cfg=None) -> Any:
    """Cached cold-path :class:`recall.Searcher` (fastembed loaded once per process).

    Keyed on the stack topology so a config change rebuilds it. Never imports mem0.
    """
    global _SEARCHER_SINGLETON, _SEARCHER_KEY
    from mem0_adapter import recall

    if cfg is None:
        from mem0_adapter import config as _config

        cfg = _config.load_config_safe()
    topo = recall.load_topology(cfg)
    key = (topo["host"], topo["port"], topo["collection"], topo["embed_model"], topo["dims"])
    if _SEARCHER_SINGLETON is None or _SEARCHER_KEY != key:
        _SEARCHER_SINGLETON = recall.Searcher(topology=topo)
        _SEARCHER_KEY = key
    return _SEARCHER_SINGLETON


def reset_searcher() -> None:
    """Test seam: drop the cached searcher."""
    global _SEARCHER_SINGLETON, _SEARCHER_KEY
    _SEARCHER_SINGLETON = None
    _SEARCHER_KEY = None


def _dup_marked_ids(cfg) -> set[str]:
    """Memory ids marked as duplicates (DESIGN §13). Empty set on any registry error."""
    try:
        from mem0_adapter.provenance import open_registry

        reg = open_registry(cfg)
        try:
            return reg.dup_marked_ids()
        finally:
            reg.close()
    except Exception:
        return set()


def _retrieve_hits(
    cfg, query: str, filters: dict, limit: int, *, mode: str = "auto",
    timeout: float | None = None,
) -> list[dict]:
    """Warm-bridge-first retrieval with cold-path fallback (DESIGN §12.2).

    When ``warm_bridge`` is off, this is exactly the cold path. When on, we try the
    bridge (spawning it lazily if down); any bridge failure falls back to the cold
    path when ``bridge_fallback`` is true (the default), so a broken bridge can never
    break a hook.
    """
    from mem0_adapter import bridge

    if mode == "bridge_only":
        if not cfg.warm_bridge:
            return []
        if not bridge.bridge_alive_fast(cfg):
            bridge.spawn_bridge_async(cfg)
            return []
        return bridge.bridge_search(
            cfg, query, filters=filters, limit=limit, threshold=0.1,
            timeout=0.12 if timeout is None else timeout,
        ) or []

    if not cfg.warm_bridge:
        return searcher(cfg).search(query, filters=filters, limit=limit, threshold=0.1)

    wait = float(getattr(cfg, "bridge_spawn_wait_seconds", 4.0))
    if wait > 0:
        if not bridge.ensure_bridge(cfg):
            bridge.spawn_bridge_async(cfg)
            if cfg.bridge_fallback:
                return searcher(cfg).search(
                    query, filters=filters, limit=limit, threshold=0.1
                )
            return []
    elif not bridge.bridge_alive_fast(cfg):
        bridge.spawn_bridge_async(cfg)
        if cfg.bridge_fallback:
            return searcher(cfg).search(query, filters=filters, limit=limit, threshold=0.1)
        return []

    budget = float(getattr(cfg, "bridge_search_timeout_ms", 1500)) / 1000.0
    started = time.monotonic()
    hits = bridge.bridge_search(
        cfg, query, filters=filters, limit=limit, threshold=0.1, timeout=budget
    )
    if hits is not None:
        return hits
    if time.monotonic() - started >= budget or not cfg.bridge_fallback:
        return []
    return searcher(cfg).search(query, filters=filters, limit=limit, threshold=0.1)


def _attach_reopen_status(cfg: Any, hits: list[dict]) -> list[dict]:
    """Attach reopen.status_for fields to each hit (DESIGN §6.4).

    The registry opens lazily and any failure degrades to reopenable=False —
    recall must never fail over reopen bookkeeping.
    """
    from mem0_adapter import reopen

    registry = None
    try:
        from mem0_adapter import federation

        # HP-2: federate so a session captured by a sibling harness resolves.
        registry = federation.open_federated_registry(cfg)
    except Exception as exc:  # noqa: BLE001 - degrade, never raise
        _log(f"reopen registry unavailable: {exc}")
    try:
        for m in hits:
            try:
                status = reopen.status_for(m.get("metadata") or {}, registry)
            except Exception as exc:  # noqa: BLE001 - per-hit degrade
                _log(f"reopen status failed: {exc}")
                status = {"source_harness": "unknown", "provenance_quality": "none",
                          "reopenable": False, "reopen_command": None,
                          "archive_path": None, "reopen_reason": "no-archive"}
            m.update(status)
    finally:
        if registry is not None:
            try:
                registry.close()
            except Exception:  # noqa: BLE001
                pass
    return hits


_EXPLICIT_RECALL_RE = re.compile(
    r"\b(in (?:our |my )?memor(?:y|ies)|from memor(?:y|ies)|stored procedure"
    r"|saved (?:fact|note|procedure|runbook)|what did we save|remember when"
    r"|do you remember|search memor(?:y|ies)|check memor(?:y|ies)|recall)\b",
    re.IGNORECASE,
)


def is_explicit_recall_query(query: str, cfg: Any) -> bool:
    """RF-16: does the user *ask* to see stored memories?

    Such queries bypass the session unseen-dedupe — the user explicitly wants
    the memory shown, even if it was injected earlier in this session.
    """
    if not query or not query.strip():
        return False
    from mem0_adapter import tags as tags_mod

    if tags_mod.extract_hashtags(query):
        return True
    if _EXPLICIT_RECALL_RE.search(query):
        return True
    phrases = (getattr(cfg, "on_demand_recall", None) or {}).get("phrases") or []
    q = query.lower()
    return any(p and p.lower() in q for p in phrases)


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
    tags: list[str] | None = None,
    tag_match: str = "any",
    operation: str = "search",
    timeout: float = 5,
    cfg: Any = None,
    retrieval: str = "auto",
    bridge_timeout: float | None = None,
    min_semantic: float | None = None,
) -> Any:
    import memory_core
    from mem0_adapter import recall
    from mem0_adapter import tags as tags_mod

    if not query or not query.strip():
        return memory_core.MemorySearchResult(False, 0, 0, [])
    if cfg is None:
        from mem0_adapter import config as _config

        cfg = _config.load_config_safe()

    from mem0_adapter import categories

    if category is not None and category not in categories.SEARCHABLE:
        raise ValueError(f"Unknown memory category: {category}")

    result_limit = min(max(top_k if top_k is not None else cfg.top_k, 1), 20)
    scope_f = scoping.resolve_scope(scope, cfg)
    filters = scoping.build_search_filters(cfg.user_id, repo, scope=scope_f, run_id=run_id)

    # RF-10: explicit tag filter. "any" rides as a top-level list (Qdrant
    # should-match); "all" wraps everything in AND (Qdrant must). The in-memory
    # post-filter below re-applies the same rule so doubles that ignore nested
    # filters honour tags/tag_match identically.
    norm_tags = tags_mod.normalize_tags(tags)
    if norm_tags:
        if tag_match == "all":
            filters = {"AND": [filters, *[{"tags": t} for t in norm_tags]]}
        else:
            filters = {**filters, "tags": norm_tags}

    started = time.perf_counter()
    track_session = store is not None and bool(session_id)
    try:
        # Retrieval: warm bridge when enabled (DESIGN §12.2), else the cold path
        # (§12.1). Both return the same memory-dict shape; over-fetch, then rank
        # (§5.5) -> same-session dedup -> take top_k.
        fetch_limit = result_limit * 3
        if category:
            fetch_limit = min(100, result_limit * 10)
        if retrieval == "bridge_only":
            hits = _retrieve_hits(
                cfg, query, filters, fetch_limit, mode="bridge_only",
                timeout=bridge_timeout,
            )
        else:
            hits = _retrieve_hits(cfg, query, filters, fetch_limit)
        if not hits:
            elapsed = (time.perf_counter() - started) * 1000
            if track_session:
                store.operation(repo, session_id, operation, elapsed, True, item_count=0)
            return memory_core.MemorySearchResult(True, 0, 0, [])
        hits = _attach_reopen_status(cfg, hits)
        # v1 never writes categories -> category searches return empty (SPEC §8.6 gap).
        if category:
            hits = [
                item for item in hits
                if (item.get("metadata") or {}).get("category") == category
                or category in ((item.get("metadata") or {}).get("categories") or [])
            ]
        if norm_tags:
            wanted = set(norm_tags)
            if tag_match == "all":
                hits = [m for m in hits
                        if wanted <= set((m.get("metadata") or {}).get("tags") or [])]
            else:
                hits = [m for m in hits
                        if wanted & set((m.get("metadata") or {}).get("tags") or [])]
        # Exclude memories marked as duplicates by the dedupe post-pass (DESIGN §13).
        # Band 40-79 keeps the Qdrant record but suppresses it from recall via the registry.
        marked = _dup_marked_ids(cfg)
        if marked:
            hits = [m for m in hits if m.get("id") not in marked]
        ranked = recall.rank(
            hits,
            current_project=getattr(repo, "project_id", None),
            cfg=cfg,
            query=query,
            query_tags=tags_mod.extract_hashtags(query),
        )
        if min_semantic is not None:
            ranked = [
                item for item in ranked
                if float(item.get("semantic_score", item.get("score", 0.0)) or 0.0)
                >= min_semantic
            ]
        ranked = recall.dedupe_same_session(
            ranked,
            max_per_session=getattr(cfg, "max_per_session", 2),
            sibling_min_score=getattr(cfg, "sibling_min_score", 0.72),
        )[:result_limit]
        if track_session:
            if is_explicit_recall_query(query, cfg):
                # RF-16: an explicit "show me memory" request ignores the
                # already-shown set, but the injection is still recorded.
                returned = ranked
                already_shown = 0
                store.mark_injected(session_id, repo.identity, returned)
            else:
                returned = store.unseen(session_id, repo.identity, ranked)
                store.mark_injected(session_id, repo.identity, returned)
                already_shown = len(ranked) - len(returned)
        else:
            returned, already_shown = ranked, 0
        elapsed = (time.perf_counter() - started) * 1000
        if track_session:
            store.operation(repo, session_id, operation, elapsed, True,
                            item_count=len(returned))
        return memory_core.MemorySearchResult(
            succeeded=True, matched_count=len(hits),
            already_shown_count=already_shown, memories=returned,
        )
    except Exception as exc:  # graceful degrade, logged
        elapsed = (time.perf_counter() - started) * 1000
        _log(f"search failed: {exc}")
        if track_session:
            try:
                store.operation(repo, session_id, operation, elapsed, False, error=str(exc))
            except Exception:
                pass
        return memory_core.MemorySearchResult(False, 0, 0, [])


# ---------------------------------------------------------------- §5.3 flush


def _repo_from_capture_context(snapshot: Any) -> Any:
    """Rebuild a RepoContext from the handoff snapshot (DESIGN §8 step 3).

    Returns None when the snapshot is incomplete — the caller then falls back
    to ``store.repo_for_session`` (the worker's own cwd resolution).
    """
    import memory_core

    if not isinstance(snapshot, dict):
        return None
    identity = str(snapshot.get("identity") or "")
    root = str(snapshot.get("root") or "")
    project_id = str(snapshot.get("project_id") or "")
    if not (identity and root and project_id):
        return None
    return memory_core.RepoContext(
        cwd=root, root=root, identity=identity,
        app_id=str(snapshot.get("app_id") or ""), branch="", head_sha="",
        project_id=project_id, directory=str(snapshot.get("directory") or ""),
    )


def _apply_capture_context(store: Any, hook_input: dict, cfg: Any,
                           session_id: str) -> Any:
    """Apply the handoff's capture_context; returns the repo to flush with.

    The worker's config may predate the hook; the handoff is authoritative for
    harness identity (never for user_id — DESIGN §8). We deliberately do NOT
    pre-create the registry row here: ``capture.capture_session`` owns row
    creation (title, session_start, parser) and must see ``row is None`` to
    populate it. Only the identity fields and an optional repo snapshot are
    applied; capture_session then records them via ``live_source_agent(cfg)``.
    """
    ctx = hook_input.get("_capture_context") or {}
    if not isinstance(ctx, dict) or not ctx:
        return None
    if ctx.get("source_agent"):
        cfg.source_agent = str(ctx["source_agent"])
    if ctx.get("host"):
        cfg.host = str(ctx["host"])
    return _repo_from_capture_context(ctx.get("repo_snapshot"))


def local_flush_session(store: Any, hook_input: dict, reason: str, *, cfg: Any = None) -> dict:
    import memory_core
    from mem0_adapter import capture

    started = time.perf_counter()
    session_id = memory_core._session_id(hook_input)
    if session_id == "unknown-session":
        # Must stay byte-exact: flush_worker intercepts this pair to discard the
        # handoff terminally (and the repro harness greps for "no-session-id").
        return {"status": "error", "reason": "no-session-id"}
    if cfg is None:
        from mem0_adapter import config as _config

        cfg = _config.load_config_safe()
    repo = _apply_capture_context(store, hook_input, cfg, session_id)
    if repo is None:
        repo = store.repo_for_session(session_id, hook_input.get("cwd"))
    prepared = store.prepare_flush(repo, session_id, reason)
    if prepared is None:
        return {
            "status": "nothing-to-flush",
            "session_id": session_id,
            "packet_id": "",
            "reason": reason,
            "reason_code": "",
            "attempt": 0,
            "duration_ms": round((time.perf_counter() - started) * 1000, 1),
            "data_dir": str(memory_core.data_dir()),
        }
    packet_id, _events = prepared

    result = capture.capture_session(
        session_id, reason="flush:" + reason, cfg=cfg, repo=repo, store=store,
        hook_input=hook_input,
    )
    if "duration_ms" not in result:
        result["duration_ms"] = round((time.perf_counter() - started) * 1000, 1)

    store.update_flush(
        packet_id,
        status=result["status"],
        semantic_event_id="",
        error=result.get("reason", ""),
    )
    store.operation(
        repo, session_id, "flush", result.get("duration_ms", 0.0),
        result["status"].startswith("semantic") or result["status"] == "nothing-to-flush",
        item_count=result.get("memory_count", 0),
    )
    # F8/S806: the flush worker prints this dict verbatim as one JSON line per
    # flush, so it carries the fields needed to answer "where did it go?".
    # ``reason`` is the flush trigger; ``reason_code`` is the error text (if any).
    try:
        attempt = int(store.flush_record(packet_id)["attempts"])
    except (TypeError, KeyError, ValueError):
        attempt = 0
    error_text = str(result.get("reason", "") or "")
    result = {
        **result,
        "packet_id": packet_id,
        "session_id": session_id,
        "reason": reason,
        "reason_code": error_text,
        "attempt": attempt,
        "data_dir": str(memory_core.data_dir()),
    }
    return result


# ---------------------------------------------------------------- §5.6 doctor


def _probe_tcp(host: str, port: int, timeout: float = 1.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _local_doctor(repo: Any = None, *, cfg: Any = None) -> dict:
    """DESIGN §5.6: local health for `status` CLI and MCP health."""
    if cfg is None:
        from mem0_adapter import config as _config

        cfg = _config.load_config_safe()
    qdrant = _probe_tcp(QDRANT_HOST, QDRANT_PORT)
    llm = _probe_tcp(LLM_HOST, LLM_PORT)
    return {
        "ok": bool(qdrant),
        "status": "ok" if qdrant else "degraded",
        "mode": "local",
        "qdrant": qdrant,
        "llm": llm,
        "store": str(cfg.data_dir),
    }


# ---------------------------------------------------------------- §5.7 forget


def _local_forget_repo(repo: Any, *, include_project_memory: bool = False) -> dict:
    """Delete this user's memories for this repo (DESIGN §5.7). Always tombstones."""
    from mem0_adapter import config as _config

    cfg = _config.load_config_safe()
    if not cfg.user_id or not getattr(repo, "project_id", None):
        return {"status": "error", "error": "Refusing to forget: wildcard scope"}
    filters = {"user_id": cfg.user_id, "project_id": repo.project_id}
    try:
        # Constructing the client dials Qdrant, so it belongs INSIDE the guard: with the
        # stack down this must degrade to an error dict like every other local_* helper,
        # not raise into the caller (DESIGN §5.7, fault-tolerance rule in §1.4).
        mem = memory(cfg)
        found = mem.search("", filters=filters, top_k=200)
        ids = [m.get("id") for m in found.get("results", []) if m.get("id")]
        from mem0_adapter import locks

        with locks.qdrant_write_lock(cfg, 5.0):
            for mid in ids:
                mem.delete(mid)
        try:
            from mem0_adapter.provenance import open_registry

            reg = open_registry(cfg)
            try:
                for mid in ids:
                    reg.tombstone(mid, reason="forget-repo")
            finally:
                reg.close()
        except Exception as exc:  # tombstone best-effort
            _log(f"forget: tombstone failed: {exc}")
        return {"status": "ok", "deleted": len(ids)}
    except Exception as exc:
        _log(f"forget failed: {exc}")
        return {"status": "error", "error": str(exc)}


def _local_git(cwd: str, *args: str) -> str:
    """``memory_core._git`` with a windowless child process (FIX handoff 2026-12-10).

    ``git.exe`` is a console-subsystem program. The hook interpreter is now
    ``pythonw.exe``, which has no console, so Windows allocated a NEW console (a
    visible window) for each of the four ``git`` calls ``_resolve_repo_cached()``
    makes per resolution — the flicker the user saw at every ``agentStop``.

    Behaviour is otherwise identical to upstream: 0.5 s timeout, ``""`` on any
    failure, stripped stdout on exit 0. Only the spawn flags differ, so provenance
    output stays byte-identical (TC-PYW-13).
    """
    try:
        result = subprocess.run(
            ["git", "-C", cwd, *args],
            check=False,
            capture_output=True,
            text=True,
            timeout=0.5,
            **platforms.no_window_kwargs(),
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return result.stdout.strip() if result.returncode == 0 else ""


REBINDINGS: dict[str, Callable[..., Any]] = {
    "api_key": _local_api_key,
    "flush_session": local_flush_session,
    "search_memories": local_search_memories,
    "_doctor_mem0_authentication": _local_doctor,
    "forget_remote_repo": _local_forget_repo,
}

#: Private upstream symbols we rebind *if present*. ``_git`` must NOT join
#: REQUIRED_UPSTREAM_SYMBOLS: an upstream rename must not brick the adapter, it must
#: only bring the console window back (loudly). TC-PYW-14 pins the tolerance.
OPTIONAL_REBINDINGS: dict[str, Callable[..., Any]] = {"_git": _local_git}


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
    for name, fn in OPTIONAL_REBINDINGS.items():
        if name in ns:
            ns[name] = fn
        else:
            _log(f"local_swap: upstream {name!r} not found; console windows may reappear")
    ns[_APPLIED_FLAG] = True
