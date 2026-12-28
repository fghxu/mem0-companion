# Universal Memory — Detailed Design

Companion to [UNIVERSAL-MEMORY-SPEC.md](./UNIVERSAL-MEMORY-SPEC.md). This document is written so a coding agent can implement the change without re-deriving the design. It names the files, functions, filter shapes, migration steps, and tests.

**Status:** revision 3, 2026-12-12, after the [two design reviews](./DESIGN-REVIEWS-2026-12-12.md). The scope fix and identity migration are separate; see [UNIVERSAL-MEMORY-REVIEW-RESPONSE.md](./UNIVERSAL-MEMORY-REVIEW-RESPONSE.md). Supersedes the scoping parts of [DESIGN.md](./DESIGN.md) §5.4, §6.2, §12.1, §14 and [SPEC.md](./SPEC.md) ADR-009.

> **2026-12-13 — write-surface, reopen, and MCP-registration sections are superseded**
> by [PROVENANCE-INTEGRITY-DESIGN.md](./PROVENANCE-INTEGRITY-DESIGN.md):
> §7.4 `memory_add` (env-only session, now evidence-based), §6.4
> `reopen.status_for` (now `reopen_kind` + host-accurate UI/CLI split), §8.4
> capture context (now also used by `memory_add`), and §10.2's VS Code MCP
> target (now resolved from the file the host actually reads).

---

## 1. Architecture in one picture

```text
                         ┌──────────────────────────────┐
                         │  one Qdrant collection        │
                         │  user_id = "default"          │
                         │  project_id / app_id / …      │
                         │  = provenance + ranking only  │
                         └──────────────▲───────────────┘
                                        │
        ┌───────────────────────────────┼───────────────────────────────┐
        │                               │                               │
  VS Code / Copilot CLI          Claude Code                       Codex
  hooks (existing)               hooks (new)                       hooks/plugin (new)
        │                               │                               │
        └───────────────┬───────────────┴───────────────┬───────────────┘
                        ▼                               ▼
              adapter/mem0_adapter/dispatcher.py   adapter/mem0_adapter/conversation_mcp.py
              (capture + automatic recall)         (memory_search, memory_add,
                        │                          conversation_*, memory_sources)
                        ▼                               │
              local_search_memories  ◄──────────────────┘
              (scoping.build_search_filters)
                        │
                        ▼
              mem0 OSS Memory.search(filters={"user_id": "default"})
                        │
                        ▼
              recall.rank  →  project boost, never a project gate
```

Key invariant: **there is exactly one search implementation.** Hooks, the MCP server, and any harness adapter call `local_swap.local_search_memories` (or `scoping.build_search_filters` plus `recall.rank`). No second filter builder is allowed.

---

## 2. New module: `adapter/mem0_adapter/scoping.py`

This is the single source of truth for identity and scope.

```python
"""Canonical identity and search-scope construction (UNIVERSAL-MEMORY-SPEC)."""
from __future__ import annotations

import os
from typing import Any

USER_ID_DEFAULT = "default"
SCOPES = ("global", "repo", "dir", "mine")
DEFAULT_SCOPE = "global"
DEPRECATED_SCOPES = {"mine": "global"}
VERIFIED_RESUME_HOSTS = {"vscode", "copilot-cli"}
WILDCARD = {"*", "**"}


def _value(raw: Any) -> str:
    text = str(raw or "").strip()
    return "" if text in WILDCARD else text


def canonical_user_id(env: dict[str, str] | None = None) -> str:
    """Optional Phase 2 target identity; Phase 0 uses cfg.user_id (OS username).

    MEM0_USER_ID is reserved for future multi-user testing. Do not use this to
    change the Phase 0 write/read identity.
    """
    values = env or os.environ
    for key in ("MEM0_USER_ID", "MEM0_CODE_USER_ID", "MEM0_RESOLVED_USER_ID"):
        value = _value(values.get(key))
        if value:
            return value
    return USER_ID_DEFAULT


def resolve_scope(scope: str | None, cfg: Any = None) -> str:
    """Return a canonical scope name.

    Precedence: explicit argument -> cfg.search_scope -> global.
    Unknown values degrade to global (a hook must never fail on config).
    'mine' is a deprecated alias of 'global'.
    """
    value = _value(scope) or _value(getattr(cfg, "search_scope", "")) or DEFAULT_SCOPE
    value = value.lower()
    if value not in SCOPES:
        value = DEFAULT_SCOPE
    return DEPRECATED_SCOPES.get(value, value)


def build_search_filters(
    user: str,
    repo: Any = None,
    *,
    scope: str | None = None,
    run_id: str | None = None,
) -> dict[str, Any]:
    """Build the mem0 OSS filter for one search.

    - global/mine: {"user_id": <user>} (+ optional run_id)
    - repo: AND(user_id, project_id)
    - dir:  repo + dirs contains the relative directory

    The shape is top-level keys, never {"metadata": {...}} (mem0 OSS flattens
    caller metadata onto the payload and matches it as a top-level key).
    """
    user = _value(user)
    if not user:
        # Never invent an identity or fall back to the Phase 2 target.
        raise ValueError("invalid user identity; refusing to fall back to a default")
    filters: dict[str, Any] = {"user_id": user}
    if run_id:
        filters["run_id"] = _value(run_id)

    scope = resolve_scope(scope)
    if scope == "global":
        return filters

    project = _value(getattr(repo, "project_id", ""))
    if not project:
        # Unknown workspace: universal recall beats an empty result.
        return filters

    # project_id only. app_id can collide across Git hosts with the same
    # owner/name, so it is provenance, not a narrowing key.
    filters = {"AND": [filters, {"project_id": project}]}

    if scope == "dir":
        directory = _value(getattr(repo, "directory", ""))
        if directory:
            filters = {"AND": [filters, {"dirs": {"contains": directory}}]}
    return filters


def resume_command(host: str | None, session_id: str | None, *, verified_only: bool = True) -> str | None:
    """Harness-appropriate reopen command, or None when unverified/unknown.

    Phase 0 verifies only Copilot. Claude Code and Codex are added to
    VERIFIED_RESUME_HOSTS only after their actual-host commands are verified.
    """
    if not session_id:
        return None
    host = _value(host).lower()
    if verified_only and host not in VERIFIED_RESUME_HOSTS:
        return None
    if host in ("vscode", "copilot-cli"):
        return f"copilot --resume {session_id}"
    if host == "claude-code":
        return f"claude --resume {session_id}"
    if host == "codex":
        return f"codex resume {session_id}"
    return None


def create_core_search_filters():
    """Adapter for the vendored core's private (user, repo, scope) signature."""
    def _search_filters(user, repo, scope):
        return build_search_filters(user, repo, scope=scope, run_id=None)
    return _search_filters
```

### 2.1 Why repo narrowing uses `project_id` only

The official mem0-oss plugin's project lane writes `agent_id` and `app_id`, no `user_id`. It is tempting to add `app_id` to the `repo` filter, but `app_id` is often the repository name and can collide across Git hosts with the same owner/name. That would return another repository's memories. Keep `repo`/`dir` on the current `project_id`/directory filter. `app_id`/`agent_id` remain provenance; an agent-only record is not matched by Phase 0 and is only adopted by an approved optional Phase 2 migration.

### 2.2 Filter examples

```python
# global (the configured identity, not a hard-coded "default")
{"user_id": "frank"}

# global + explicit session
{"user_id": "frank", "run_id": "0f3c…"}

# repo (current project only)
{"AND": [
  {"user_id": "frank"},
  {"project_id": "fghxu-mem0-companion-768374ac67"}
]}

# dir
{"AND": [
  {"AND": [
    {"user_id": "frank"},
    {"project_id": "…"}
  ]},
  {"dirs": {"contains": "adapter/mem0_adapter"}}
]}
```

`recall.build_qdrant_filter` already supports nested `AND`/`OR`; the warm path delegates to mem0's own filter builder, which supports the same operators (SPEC E7). Add a stack smoke test (TC-UNI-04) that runs both paths on a fixture.

---

## 3. Config changes (`adapter/mem0_adapter/config.py`)

| Key | Old | Phase 0 (revision 3) |
|---|---|---|
| `user_id` | `""` → OS username | **Unchanged**: OS username. `default` is optional Phase 2 only. |
| `search_scope` | `"repo"` | `"global"` |
| `ENUMS["search_scope"]` | `("repo","dir","mine")` | `("global","repo","dir","mine")` |
| `search_scope_source` | — | new: `"default"` or `"user"`; lets upgrades distinguish a legacy default from an intentional setting |
| `host` | — | new key, default `""`; resolved from `source_agent`/harness profile, else `"unknown"` |
| `source_agent` | `"vscode-copilot"` | unchanged default; the installer writes the harness value |

Implementation notes:

- **Do not change the `user_id` default in Phase 0.** Leave `DEFAULTS["user_id"] = ""` and the existing OS-username resolution untouched. The scope fix uses `cfg.user_id` and never rewrites it.
- `DEFAULTS["search_scope"] = "global"`.
- Add `DEFAULTS["search_scope_source"] = "default"`; when the installer/`config.json` explicitly sets a scope, write `"user"`.
- Upgrade policy:
  - New installs: `search_scope="global"`, `search_scope_source="default"`.
  - Existing config with `search_scope` absent: use `global`.
  - Existing config with `search_scope_source="user"`: preserve the user's choice.
  - Existing config with `"dir"`/`"mine"`: preserve it.
  - Existing config with `"repo"` and no source: treat it as a legacy installer default. **Do not silently replace it.** Set `search_scope_source="user"` and warn so a later installer does not reinterpret it. Print the one-line switch; in Phase 0 change it only by editing `config.json` manually with a backup. `-UpgradeScope` is a Phase 5 installer convenience and must not be a Phase 0 dependency.
  - This satisfies the review's “don't replace an intentional repo/dir setting”; the Phase 5 installer can add the explicit one-flag upgrade.
- `Config.host`:
  ```python
  self.host = str(raw.get("host") or "").strip() or _host_for_source_agent(self.source_agent)
  ```
  `_host_for_source_agent` maps `vscode-copilot`→`vscode`, `copilot-cli`→`copilot-cli`, `claude-code`→`claude-code`, `codex`→`codex`, else `unknown`.
- `Config.search_scope` remains a string; validation accepts the four values.

Tests to update:

- `tests/unit/test_config.py::test_cfg_01_defaults` — assert `search_scope == "global"`; assert `user_id` is still the OS username (not `default`).
- `tests/unit/test_config.py::test_cfg_04_search_scope_enum` — `"global"` is now valid; use a genuinely invalid value (`"everything"`) for the error case.
- Add TC-UNI-01.

---

## 4. `adapter/mem0_adapter/local_swap.py`

Replace the private builder with the shared module:

```python
from mem0_adapter import scoping

def _build_search_filters(user: str, repo: Any, *, scope: str, run_id: str | None) -> dict:
    return scoping.build_search_filters(user, repo, scope=scope, run_id=run_id)
```

In `local_search_memories`:

```python
scope_f = scoping.resolve_scope(scope, cfg)
filters = scoping.build_search_filters(cfg.user_id, repo, scope=scope_f, run_id=run_id)
```

Remove the hardcoded `("repo", "dir", "mine")` tuple at line ~326. `mine` is normalized to `global` by `resolve_scope`; optionally log a one-line deprecation warning when the caller passed `mine` explicitly (not when it came from an old config; that would spam every hook).

Do not change the rank/dedupe/bookkeeping flow.

Tests:

- `tests/integration/test_swap_live.py::test_swp_08_repo_scope_narrows_by_project` stays valid (explicit `scope="repo"`).
- Add `test_swp_global_scope_returns_all_projects` (TC-UNI-06) using a scratch identity.
- Add a unit test that `_build_search_filters(..., scope="global")` has no `project_id`/`app_id`/`agent_id` keys (TC-UNI-02/07).

---

## 5. Vendored core patch (`adapter/core/memory_core.py`, via `scripts/sync_core.py`)

`adapter/core/*` is generated; never hand-edit it. Extend the `LOCAL-SWAP PATCH` block emitted by `scripts/sync_core.py` so it applies this after `local_swap.apply(globals())`:

```python
from mem0_adapter import scoping as _ls_scoping
globals()["SEARCH_SCOPES"] = _ls_scoping.SCOPES
globals()["DEFAULT_SEARCH_SCOPE"] = _ls_scoping.DEFAULT_SCOPE
if "_search_filters" in globals():
    globals()["_search_filters"] = _ls_scoping.create_core_search_filters()
```

Why:

- `adapter/core/mcp_server.py` imports `SEARCH_SCOPES` at module import time; the patch runs at the end of `memory_core` import, before the MCP module imports it, so the tool schema will advertise `global`.
- `memory_core.resolve_search_scope()` accepts `global` because `SEARCH_SCOPES` is patched.
- `memory_core.search_memories` is already rebound to `local_search_memories`; the `_search_filters` rebind is defense-in-depth for any future consumer.
- **Do not** rebind `memory_core.user_id()` in Phase 0. It must continue to return the configured identity; changing it to `default` would silently change the write/read identity. Phase 2 can add a rebind only after the approved migration.
- Do **not** add `_search_filters` to `REQUIRED_UPSTREAM_SYMBOLS`; it is private and may be renamed. Rebind only if present; log one warning otherwise.

`sync_core.py --check` must stay green after the patch generator change. Add a unit test that imports `memory_core` and asserts `SEARCH_SCOPES[0] == "global"` and `DEFAULT_SEARCH_SCOPE == "global"`.

`adapter/core/mcp_server.py`'s tool description string still says "'repo' (default)" because it is a vendored literal. The companion does **not** register that server; `conversation_mcp.py` is the canonical MCP surface. If a future harness registers the vendored server, patch the description in the same sync_core block or wrap the tool definition.

---

## 6. Recall output (`adapter/mem0_adapter/recall.py`)

### 6.1 Formatter

Replace the line builder with:

```python
def _workspace_tail(path: str | None) -> str:
    text = str(path or "").strip()
    if not text:
        return "unknown"
    parts = [p for p in text.replace("/", "\\").split("\\") if p]
    tail = "\\".join(parts[-2:]) if len(parts) >= 2 else (parts[-1] if parts else "")
    return f"…\\{tail}" if len(parts) > 2 else text


def format_recall(memories: list[dict], cfg) -> str:
    ...
    full_id: str | None = None
    footer_host: str = ""
    footer_command: str | None = None
    footer_archive: str | None = None
    for m in memories:
        ...
        # Use the RECORDED source harness; never cfg.host.
        host = str(meta.get("host") or meta.get("source_harness") or "unknown")
        workspace = _workspace_tail(meta.get("workspace_path"))
        project = str(meta.get("project_id") or meta.get("app_id") or "unknown")
        entry = (f"• {text}\n"
                 f"  [session {short} · {date} · {host} · {workspace} · project {project}]")
        ...
        if full_id is None and sid:
            full_id = sid
            footer_host = host
            footer_command = meta.get("reopen_command")      # already verified by the producer
            footer_archive = meta.get("archive_path")        # already verified to exist
    ...
    if footer_command:
        footer = f"Reopen a source chat: {footer_command}"
    elif footer_archive:
        footer = f"Open the archived source: {footer_archive}"
    elif full_id:
        reason = meta.get("reopen_reason") or "no verified reopen path"
        footer = f"Source chat cannot be reopened from this record ({reason})."
    else:
        footer = ""
```

Rules:

- The footer is included in `max_context_chars`.
- `footer_host` is the host of the memory that supplied `full_id`; never mix the session id from one memory with the host of another.
- If the top-ranked memory has no `session_id`, use the next memory that does (and its host). If **no** memory has a session id, omit the resume/archive footer; never fabricate a UUID.
- `reopen_command` and `archive_path` come from the producer (`memory_search`/`memory_sources`), which verifies the recorded host command and the archive entry. The formatter does **not** invent them.
- Both the recall path and `memory_search` must call the shared `reopen.status_for(meta, registry)` helper before formatting/returning; do not let the formatter read raw metadata fields that only one path populates.
- If neither exists, print the explicit “cannot be reopened” line with the reason.
- Keep the existing `dedupe_same_session` behavior; it is still useful for result variety.

### 6.4 Shared reopen status (`adapter/mem0_adapter/reopen.py`)

```python
from pathlib import Path

def status_for(meta: dict, registry=None) -> dict:
    """Return {source_harness, provenance_quality, reopenable, reopen_command,
    archive_path, reopen_reason} for one memory payload."""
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
    if archive_path and not Path(archive_path).is_file():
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
```

Use it in `local_flush_session`/`local_search_memories` (attach to each hit before
ranking) and in `conversation_mcp._memory_row`. `local_search_memories` opens
`provenance.open_registry(cfg)` lazily (or accepts an injected registry) and
attaches the status; a registry error must not fail recall — degrade to
`reopenable=False` with a reason. A migrated legacy record with no
registry/archive is `reopenable=False` unless the recorded host command is
verified; the reason is explicit.

### 6.2 Ranking

Keep the existing weights:

```text
final = 0.65 * vector_score + 0.25 * recency + 0.10 * same_project
```

`same_project` uses `project_id` equality with the current repo. No filter is applied for `global`. This is the "project-aware, not project-gated" behavior. If cross-project noise is measured in the eval, tune the weight later; do not reintroduce a default filter.

### 6.3 Tests

- `tests/unit/test_recall.py`: add assertions for `host`, workspace tail, project fallback, and resume footer.
- Update `TC-REC-08` (output contract).
- Add TC-UNI-06 for ranking.

---

## 7. MCP server (`adapter/mem0_adapter/conversation_mcp.py`)

### 7.1 Tool inventory

| Tool | Status | Notes |
|---|---|---|
| `memory_search` | **new** | Canonical universal recall surface. No `user_id` argument. |
| `memory_add` | **new, optional** | Manual save with provenance; server-side identity. |
| `memory_sources` | extend | Add `resume_command`. |
| `conversation_search` | extend | Add `machine?` (default all machines) and `resume_command` per row. |
| `conversation_open` | extend | Harness-aware `resume_command`. |
| `conversation_list` | extend | Add `machine?` (default all machines). |

### 7.2 `memory_search` schema

```json
{
  "type": "object",
  "properties": {
    "query": {"type": "string", "minLength": 1, "maxLength": 2000},
    "top_k": {"type": "integer", "minimum": 1, "maximum": 20},
    "scope": {"type": "string", "enum": ["global", "repo", "dir", "mine"]},
    "category": {"type": "string", "enum": ["project_knowledge", "decisions_and_constraints", "workflows", "problems_and_fixes", "results"]},
    "run_id": {"type": "string", "minLength": 1},
    "cwd": {"type": "string"}
  },
  "required": ["query"],
  "additionalProperties": false
}
```

- Default `scope` is `ctx.cfg.search_scope` (`global`).
- `run_id` is optional and **only** narrows to one session; omit it for universal recall. The tool description must say so.
- `cwd` is optional and must come from the client. The server also checks `params["_meta"]["x-codex-turn-metadata"]["workspaces"]`. It never uses the server's `os.getcwd()` for `repo`/`dir`; without a client workspace the request degrades to `global` with a warning.
- No `user_id` property. Unknown properties are rejected.
- Thread the whole MCP `params` into `_dispatch` (not just `arguments`) so `memory_search` can read `params["_meta"]`; `arguments` is `params.get("arguments")`. Keep the existing `_reject_unknown` on the arguments object.

### 7.3 `memory_search` implementation

```python
def call_memory_search(ctx, arguments, params=None):
    args = _as_object(arguments)
    _reject_unknown(args, {"query", "top_k", "scope", "category", "run_id", "cwd"})
    query = _require_str(args, "query")
    scope = _optional_str(args, "scope") or ctx.cfg.search_scope
    top_k = _optional_int(args, "top_k", default=ctx.cfg.top_k, lo=1, hi=20)
    category = _optional_str(args, "category")
    run_id = _optional_str(args, "run_id")
    cwd = _optional_str(args, "cwd") or _meta_workspace(params or {})
    if scope in ("repo", "dir") and not cwd:
        # Never narrow on the server's working directory: the MCP server may be
        # launched from anywhere. Degrade to universal recall instead.
        scope = "global"
    repo = ctx.repo_for(cwd) if scope in ("repo", "dir") else None

    from mem0_adapter import local_swap
    result = local_swap.local_search_memories(
        None, repo, None, query,
        top_k=top_k, category=category, scope=scope, run_id=run_id,
        operation="mcp-memory-search", cfg=ctx.cfg,
    )
    if not result.succeeded:
        raise ToolInputError("Memory search failed; the local stack may be unavailable.")
    return {
        "query": query,
        "count": len(result.memories),
        "memories": [_memory_row(m, ctx) for m in result.memories],
    }
```

`_memory_row`:

```python
def _memory_row(m, ctx):
    import memory_core

    meta = m.get("metadata") or {}
    status = reopen.status_for(meta, ctx.registry)
    return {
        "id": m.get("id"),
        "text": memory_core.redact(m.get("memory") or m.get("text") or ""),
        "score": m.get("score"),
        "session_id": meta.get("session_id"),
        "machine": meta.get("machine"),
        "source_agent": meta.get("source_agent"),
        "workspace": meta.get("workspace_path"),
        "project": meta.get("project_id") or meta.get("app_id"),
        "session_start": meta.get("session_start"),
        **status,
    }
```

`ConversationContext.repo_for(cwd)` returns `memory_core.resolve_repo(cwd)` or `None`; never raises. `reopen.status_for` queries the registry's `get_session(machine, session_id)` and returns `archive_path` only if the specific file exists. A verified command requires a specific session id and a verified host; a supported host alone is not enough. `command_verified(host)` returns true only for hosts whose resume command has been verified in the installed version (Phase 0: `vscode`, `copilot-cli`; Claude Code/Codex until V-03/V-04). This is the separation between “recallable” and “reopenable.” `_meta_workspace` reads request `params`, never tool arguments, and `_dispatch` must pass the full `params`:

```python
def _dispatch(ctx, name, arguments, params=None):
    if name == "memory_search":
        return call_memory_search(ctx, arguments, params)
    # existing tools keep their current signature
```

### 7.4 `memory_add` (optional)

```python
def call_memory_add(ctx, arguments):
    args = _as_object(arguments)
    _reject_unknown(args, {"content", "category"})
    content = _require_str(args, "content")
    metadata = ctx.memory_provenance()
    if category:
        metadata["categories"] = [category]
    from mem0_adapter import local_swap
    res = local_swap.memory(ctx.cfg).add(
        content, user_id=ctx.cfg.user_id, metadata=metadata, infer=True,
    )
    return {"status": "ok", "results": res.get("results", []), "provenance": metadata}
```

`memory_provenance()`:

```python
def memory_provenance(self):
    return {
        "source_agent": os.environ.get("MEM0_SOURCE_AGENT") or self.cfg.source_agent,
        "host": os.environ.get("MEM0_HOST") or self.cfg.host,
        "session_id": os.environ.get("MEM0_SESSION_ID") or None,
        "workspace_path": os.environ.get("MEM0_WORKSPACE_PATH") or os.getcwd(),
        "session_start": datetime.now(timezone.utc).isoformat(),
        "origin": "live",
        "channel": "mcp",
        "machine": self.cfg.machine_id,
        "capture_version": "universal-1",
    }
```

The installer exports `MEM0_SESSION_ID`/`MEM0_WORKSPACE_PATH` into the MCP server env where the harness provides them. If it cannot, `session_id` is `null` and `memory_sources` will say the memory has no provenance; that is honest.

### 7.5 Conversation tools

- `conversation_search`: add `"machine"` to `_reject_unknown` and pass `machine=_optional_str(args, "machine")`. `archive_index.search` already supports `None` = all machines.
- `conversation_list`: pass `machine=_optional_str(args, "machine")` to `registry.list_sessions`; `None` = all.
- `conversation_open`: replace the hardcoded `copilot --resume` with `scoping.resume_command(row.get("host"), session_id)`; `null` when unknown.
- `memory_sources`: add `"resume_command": scoping.resume_command(row.get("host"), row["session_id"])`.

Tests: TC-MCP-08…11.

---

## 8. Harness abstraction (`adapter/mem0_adapter/harnesses.py`)

```python
@dataclass(frozen=True)
class HarnessProfile:
    name: str
    host: str
    source_agent: str
    dialect: str          # "copilot" | "local"
    data_dir_name: str
    resume: str | None    # template with {session_id}
    transcript_format: str

PROFILES = {
    "vscode": HarnessProfile("vscode", "vscode", "vscode-copilot", "copilot",
                             "vscode-copilot-plugin", "copilot --resume {session_id}",
                             "copilot-events"),
    "copilot-cli": HarnessProfile("copilot-cli", "copilot-cli", "copilot-cli", "copilot",
                                  "vscode-copilot-plugin", "copilot --resume {session_id}",
                                  "copilot-events"),
    "claude-code": HarnessProfile("claude-code", "claude-code", "claude-code", "local",
                                  "claude-code-plugin", "claude --resume {session_id}",
                                  "claude-code-jsonl"),
    "codex": HarnessProfile("codex", "codex", "codex", "local",
                            "codex-plugin", "codex resume {session_id}",
                            "normalized-v1"),
}

HARNESS_ALIASES = {"vscode-copilot": "vscode"}

def get(name: str | None) -> HarnessProfile:
    key = (name or "").strip().lower()
    return PROFILES.get(HARNESS_ALIASES.get(key, key), PROFILES["vscode"])

def detect(payload: dict, env: dict[str, str], explicit: str = "") -> HarnessProfile:
    if explicit:
        return get(explicit)
    if env.get("CLAUDE_PROJECT_DIR") or env.get("CLAUDE_PLUGIN_ROOT"):
        return get("claude-code")
    if env.get("CODEX_HOME") or env.get("CODEX_SANDBOX"):
        return get("codex")
    if env.get("COPILOT_CLI") or env.get("COPILOT_AGENT"):
        return get("copilot-cli")
    return get("vscode")
```

- `resume_command()` in `scoping.py` is the only place that formats the command; `HarnessProfile.resume` is documentation/install metadata.
- The dispatcher passes `--harness` from the installed hook command, so runtime detection is only a fallback.
- `cfg.source_agent`/`cfg.host` are set from the profile at dispatcher entry. Do not let a harness profile change `user_id`.

### 8.1 Dispatcher changes (`adapter/mem0_adapter/dispatcher.py`)

- `_parse_args`: add `--harness` choices (`vscode`, `vscode-copilot`, `copilot-cli`, `claude-code`, `codex`); keep `""` as auto. `vscode-copilot` is an alias of `vscode`; existing installed hooks must keep working.
- `main`:
  ```python
  profile = harnesses.detect({}, os.environ, args.harness)
  cfg.source_agent = profile.source_agent
  cfg.host = profile.host
  _align_core_data_dir(cfg, profile.name)
  ```
- `capture.build_metadata`:
  ```python
  "source_agent": row.get("source_agent") or live_source_agent(cfg),
  "host": parsed.host or getattr(cfg, "host", "") or "unknown",
  ```
  Keep `live_source_agent(cfg)` using `cfg.source_agent`.
- `recall_output` unchanged: the `local` dialect already emits `hookSpecificOutput.additionalContext`; Claude Code and Codex use that form.
- `sniff_dialect` already returns `local` for PascalCase event names and for `tool_use_id` without `sessionId`. Add a unit test with Claude Code and Codex payloads.

### 8.2 Capture parsers

| Harness | Parser | Source | Notes |
|---|---|---|---|
| VS Code/Copilot CLI | existing `parsers.copilot_events` | `events.jsonl` | unchanged |
| Local-harness backfill | existing `parsers.local_chatsessions` | `chatSessions/*.jsonl` | unchanged |
| Claude Code | new `parsers/claude_code.py` | hook `transcript_path` | port `integrations/claude-code-plugin/adapters/claude/transcript.py`; follow the active branch by `uuid`/`parentUuid`; extract user/assistant text + tool results; apply the existing redaction. |
| Codex | new `parsers/codex.py` | **nullable `transcript_path`**; when present parse/archive it, when absent use `last_assistant_message` + user prompts | **message-only fallback**: `codex.parse_message_only(payload)` returns a `ParsedSession` with `provenance_quality="message-only"`; `messages.jsonl`, no full-transcript claim. Do not depend on `transcript_messages`. |

`capture.capture_session` selects the parser from `capture_context["parser"]` (falling back to `row["parser"]`/`cfg.source_agent`). Each parser sets `ParsedTranscript.host` to its profile host (`vscode`, `copilot-cli`, `claude-code`, `codex`); `build_metadata` uses `parsed.host`, not `cfg.host`, for the recorded source. The normalized message format passed to `mem0.add` is the existing `[{role, content}]` list, so the extraction pipeline does not change.

### 8.3 Archive & viewer

The current archive copies the source file and the viewer assumes Copilot `events.jsonl`. Add a format discriminator:

`meta.json` gains:
```json
{"format": "copilot-events|local-chatsessions|claude-code-jsonl|normalized-v1",
 "provenance_quality": "full|message-only|metadata-only|none"}
```

- VS Code/Copilot CLI: unchanged (`copilot-events`, `full`).
- Claude Code: copy the source JSONL verbatim (`claude-code-jsonl`, `full`); `viewer.py` gains `render_claude_code`.
- Codex with `transcript_path`: copy/parse the transcript (`codex-jsonl`, `full`).
- Codex with null `transcript_path`: write `messages.jsonl` with `{ts, role, content}` (`normalized-v1`, `message-only`); **do not** claim a full transcript.
- `archive_index.index_archive` reads `meta["format"]` and normalizes user/assistant text through the matching parser before indexing. Rows stay harness-agnostic.
- `backfill.py`: add `--source claude` / `--source codex` with `--path <transcript-root>`; discovery paths are V-01/V-08. Do not hardcode unverified directories.

The archive path is offered in recall only when the registry/archive entry exists. A `message-only` archive is clearly labeled partial; a migrated legacy record with no archive is not reopenable.

### 8.4 Capture context in the handoff (worker source of truth)

The review found a real gap: the hook sets harness/profile in memory, but the
detached worker reloads config independently. Fix it in the queued job.

`handoff.enqueue` gains a `capture_context` argument and writes it at the top
level of the handoff JSON:

```json
{
  "hook_input": {...},
  "reason": "stop",
  "capture_context": {
    "harness": "vscode",
    "source_agent": "vscode-copilot",
    "host": "vscode",
    "parser": "copilot-events",
    "transcript_path": "C:\\Users\\...\\events.jsonl",
    "transcript_format": "copilot-events",
    "provenance_quality": "full",
    "repo_snapshot": {
      "identity": "https://github.com/...",
      "root": "C:\\git\\...",
      "project_id": "...",
      "app_id": "...",
      "directory": ""
    }
  }
}
```

Flow:

1. `dispatcher.run` builds `capture_context` from the selected `HarnessProfile`, `cfg`, and the hook payload (transcript path), then calls `handoff.enqueue(..., capture_context=...)`.
2. `flush_worker` reads `capture_context` from the handoff and sets `hook_input["_capture_context"] = capture_context` before `checkpoint_session`.
3. `local_flush_session` reads `_capture_context`, applies `source_agent`/`host`, selects the parser, and uses `repo_snapshot` (or `store.repo_for_session` if the snapshot is incomplete).
4. Retries rewrite the handoff with `late_transcript_retries` but leave `capture_context` untouched.
5. If `capture_context` is missing (old handoff), fall back to the current config + a warning; never silently change the source.

All harness ports must go through the companion dispatcher (or an equivalent wrapper) so `capture_context` is built at the hook boundary. A port that calls the vendored `hook_runner` directly must pass the same fields; it must not rely on the worker's config reload.

Tests: TC-CTX-01…05. This is a Phase 1 requirement and must ship before any
cross-harness capture is claimed.

---

## 9. Optional identity migration (Phase 2)

> **Not a prerequisite for Phase 0.** The scope fix ships with the configured
> `user_id` and no data rewrite. This section is only for the user-approved
> identity unification.

### 9.1 CLI

```text
python -m mem0_adapter migrate --inventory-out D:\mem0-approval.json
python -m mem0_adapter migrate --rehearse --copy-collection mem0_copy --approve D:\mem0-approval.json
python -m mem0_adapter migrate --apply --approve D:\mem0-approval.json --backup-dir D:\mem0-backup
python -m mem0_adapter migrate --verify --approve D:\mem0-approval.json
python -m mem0_adapter migrate --rollback D:\mem0-approval.json

options:
  --qdrant-url http://127.0.0.1:6333
  --collection mem0
  --target-user-id default
  --batch-size 200
  --include-test-scopes
  --force
  --yes
```

Add `migrate` to `adapter/mem0_adapter/__main__.py`.

### 9.2 Algorithm

```python
def migrate(cfg, *, inventory_out, approve, rehearse, apply, verify, rollback, ...):
    if inventory_out:
        return write_inventory(scan(cfg), inventory_out)     # no writes

    approved = load_approved(approve)                        # explicit point IDs + evidence
    if rehearse:
        copy_collection(cfg, cfg.collection + "_copy")       # Qdrant snapshot/restore or scroll+upsert
        run_apply(cfg, approved, collection=cfg.collection + "_copy")
        assert verify_collection(cfg, approved, collection=cfg.collection + "_copy")
        run_rollback(cfg, approved, collection=cfg.collection + "_copy")
        assert verify_original(cfg, approved, collection=cfg.collection + "_copy")
        return {"status": "rehearsed"}

    if apply:
        backup(cfg)                                          # snapshot + provenance.db + config.json + archive-index.db
        run_apply(cfg, approved)                              # set target identity on approved points only
        assert verify_collection(cfg, approved)               # exact IDs, points_count, one agent-only record visible
        write_config_last(cfg)                                # user_id/target, with backup; only after verify
        return {"status": "applied", "approved": len(approved)}

    if verify:
        return verify_collection(cfg, approved)

    if rollback:
        run_rollback(cfg, approved)
        restore_config(cfg)
        return {"status": "rolled_back"}
```

The **only** config change is at the end of `--apply`, after `verify_collection`
passes. Phase 0's `search_scope="global"` is not part of this tool; it is the
scope fix and can ship independently.

### 9.3 Qdrant REST calls

Use stdlib `urllib.request` (same as `recall.py`), no `mem0` import:

- `GET /collections/{c}` → `result.points_count`
- `POST /collections/{c}/points/scroll` body `{limit, offset, with_payload: true, with_vector: false}`
- `POST /collections/{c}/points/payload` body `{"payload": {...}, "points": [...]}`
- `POST /collections/{c}/snapshots` (V-05; fallback: stop Qdrant and copy `storage/`)
- `DELETE /collections/{c}/snapshots/{name}` optional cleanup

### 9.4 Classification and approval

```python
from dataclasses import dataclass

TEST_SCOPES = ("smoke-test-", "test-", "install-check", "alex", "conc")

@dataclass
class Action:
    point_id: str
    old: dict
    new: dict

def classify_point(point, *, approved_ids, include_test_scopes):
    """Classify one Qdrant scroll record.

    ``point`` is the record wrapper: {"id": "<qdrant point id>", "payload": {...}}.
    The point id must come from the record, never from payload["id"].
    """
    pid = str(point.get("id") or "")
    payload = point.get("payload") or {}
    if not pid or pid not in approved_ids:
        return None                       # not approved; do not touch
    user = str(payload.get("user_id") or "")
    agent = str(payload.get("agent_id") or "")
    app = str(payload.get("app_id") or "")
    if not payload.get("data"):
        return None                       # not a memory
    if user == TARGET_USER_ID:
        return None                       # already migrated
    if user.startswith(TEST_SCOPES) and not include_test_scopes:
        return None
    # The approval list is the gate; ownership evidence is shown in the inventory,
    # not used to silently include or exclude an approved record.
    old = {
        "user_id": user,
        "user_id_present": "user_id" in payload,
        "agent_id": agent,
        "app_id": app,
        "migrated_from_present": "migrated_from" in payload,
        "migrated_from": payload.get("migrated_from"),
    }
    return Action(
        point_id=pid,
        old=old,
        new={"user_id": TARGET_USER_ID,
             "migrated_from": {"user_id": user, "agent_id": agent, "app_id": app}},
    )
```

`inventory_out` lists every candidate with
`{point_id, old_identity, user_id_present, migrated_from_present, evidence, proposed: "approve"|"skip", reason}`.
The `point_id` comes from the Qdrant scroll record, not `payload.id`.
The user edits/approves it; the tool never migrates an unapproved record.
`user_id_present` and `migrated_from_present` are required so rollback can
restore an **absent** field exactly (delete the key, do not write an empty
string) and can restore a pre-existing `migrated_from` object instead of
always deleting it.

Pure seams used by the unit tests (implement these before the CLI):

```python
def build_inventory(points, *, approved_ids, include_test_scopes=False) -> list[dict]
def classify_point(point, *, approved_ids, include_test_scopes=False) -> Action | None
def rollback_operations(actions) -> list[dict]   # {point_id, set: {...}, delete: [...]}
def assert_capture_idle(*, capture_active, force=False) -> None
def apply_actions(actions, *, backup, set_payload, verify, write_config) -> None
```

`apply_actions` must call `backup` first, then `set_payload` for every action,
then `verify`, and only then `write_config`.

### 9.5 Verify

- `points_count` unchanged.
- Every approved point has the target identity; every unapproved point is unchanged.
- Pick one approved agent-only point; call `memory().search("...", filters={"user_id": TARGET}, top_k=5)` and assert it is returned. If the stack is down, report `payload_only`.
- Assert reopen status is unchanged: no new archive/registry entry was created.

### 9.6 Rollback

- Rehearse first on the copy: apply → verify → rollback → verify original,
  including a record whose `user_id` was originally **absent**.
- Real rollback, only for points that the apply step actually changed:
  - `user_id_present == true` → `set_payload` the original `user_id`;
  - `user_id_present == false` → `delete_payload` the `user_id` key (do **not**
    write an empty string; that would not restore absence exactly);
  - `migrated_from_present == true` → `set_payload` the original
    `migrated_from` object;
  - `migrated_from_present == false` → delete the `migrated_from` key via
    `POST /collections/{c}/points/payload/delete`
    `{"keys": ["migrated_from"], "points": [...]}`.
- Restore `config.json` from its backup.
- Idempotent.

### 9.7 Config change last

- `write_config_last` backs up `config.json` and sets the target identity (and only then).
- If verification fails, config is not touched.
- The installer never changes `user_id` silently; it prints the migration status.

### 9.8 Coexistence with the official plugin

The official mem0-oss plugin writes two lanes:
- personal: `user_id=<OS>`, `app_id=<repo>`
- project: `agent_id=<project>`, `app_id=<repo>`, no `user_id`

Phase 0's global scope reads the current configured identity; agent-only records
without that identity are not visible until an approved migration adds it. That
is why Phase 2 exists — and why Phase 0 does not promise to adopt them.

If the official plugin remains installed and keeps writing:
- Its personal writes use `MEM0_USER_ID` (default OS username) unless configured to the target.
- Its project-lane writes still have no `user_id` and would be invisible until migrated.

Recommended state: **one capture engine** (the companion) per harness. Keep the
official plugin only for low-level CRUD; do not run two capture engines against
the same collection. The companion's local-swap already replaces
`flush_session`/`search_memories` when its vendored core is used; it does not
patch a separately installed official plugin.

---

## 10. Installer (`adapter/mem0_adapter/install.py`, `scripts/install.ps1`)

### 10.1 Parameters

`install.ps1` gains:

```powershell
-Harness vscode|copilot-cli|claude-code|codex|all   # default: vscode
-McpJson <path>                                     # per-harness override
-HooksFile <path>                                   # per-harness override
-UpgradeScope                                       # Phase 5 convenience: legacy "repo" -> "global", backup first
```

Phase 0 does not require this flag. Until the installer ships, the runbook uses
a manual `config.json` edit with a backup.

`install.py` gains `--harness` on `render-write`, `register-mcp`, `uninstall`.

### 10.2 Per-harness files

| Harness | Hooks | MCP |
|---|---|---|
| vscode | `%USERPROFILE%\.copilot\hooks\mem0-adapter.json` (existing) | `%APPDATA%\Code\User\mcp.json` (`servers`) |
| copilot-cli | same hooks file | `%USERPROFILE%\.copilot\mcp-config.json` (`mcpServers`) |
| claude-code | `%USERPROFILE%\.claude\settings.json` managed `hooks` block, **or** a generated plugin bundle under `%USERPROFILE%\.claude\plugins\mem0-companion\` (V-01) | `%USERPROFILE%\.claude.json` `mcpServers`, or `claude mcp add --scope user` (V-01) |
| codex | plugin bundle `%USERPROFILE%\.codex\plugins\mem0-companion\` with `plugin.json`, `hooks/hooks.json`, `.mcp.json` (V-02) | the same `.mcp.json` |

The hook command for every harness is the same dispatcher with `--harness <name> --plugin-data-dir <data>` (or the existing `--harness`/`MEM0_CODE_DATA_DIR` form). Use absolute paths to the stack venv and the dispatcher; relative paths break when the harness changes cwd.

`vscode` and `copilot-cli` share the same hooks file; `-Harness all` writes it once and registers the MCP server in both VS Code and Copilot CLI config files. `claude-code` and `codex` get their own managed blocks/bundles.

### 10.3 Managed-block rules

- VS Code/Copilot: keep the existing marker/backup/idempotent behavior.
- Claude Code/Codex: if writing a JSON/TOML settings file, add only a managed block keyed by `_mem0_companion` (or the plugin bundle), back up the original, and remove only that block on uninstall. Never rewrite unrelated hooks/servers.
- If a foreign hook file exists without our marker, refuse and print the exact patch to apply (same policy as VS Code).

### 10.4 Preflight

- Qdrant/LLM/venv checks unchanged.
- Detect the selected harness binary (`claude --version`, `codex --version`); missing → warning, skip that harness unless `-Force`.
- Detect duplicate capture engines (official mem0 plugin) and warn.
- Record the effective `user_id` and `MEM0_USER_ID` in the install report; **do not change them**. Phase 0 is identity-neutral.
- Apply the scope upgrade policy from §3: new configs get `global`; legacy installer-default `repo` upgrades with a backup; explicit `dir`/`mine`/user-marked values are preserved. This installer step is Phase 5; Phase 0 uses the manual edit in §13.1.
- Print the optional Phase 2 migration status; do not run it.

### 10.5 Uninstall

- Remove only the managed hooks/MCP entries for the selected harness.
- Preserve data, archives, and provenance unless `-PurgeData`.

---

## 11. File-by-file implementation map

| File | Change | Phase |
|---|---|---|
| `adapter/mem0_adapter/scoping.py` | **new** — constants, `resolve_scope`, `build_search_filters`, `resume_command`, `create_core_search_filters` | Phase 0 |
| `adapter/mem0_adapter/config.py` | `search_scope="global"`, enum, `search_scope_source`, `host`; **no `user_id` change** | Phase 0 |
| `adapter/mem0_adapter/local_swap.py` | use `scoping`; accept `global`; remove hardcoded tuple | Phase 0 |
| `scripts/sync_core.py` | extend the local-swap patch: `SEARCH_SCOPES`, `DEFAULT_SEARCH_SCOPE`, optional `_search_filters` | Phase 0 |
| `adapter/core/memory_core.py` | generated; no hand edit; regenerated by `sync_core.py` | Phase 0 |
| `adapter/mem0_adapter/handoff.py` | **new field** `capture_context` in the queued job | Phase 1 |
| `flush_worker` (vendored `adapter/core/flush_worker.py`) | pass `capture_context` to `checkpoint_session` | Phase 1 |
| `adapter/mem0_adapter/local_swap.py` | `local_flush_session` applies `capture_context` | Phase 1 |
| `adapter/mem0_adapter/dispatcher.py` | build `capture_context`; `--harness` wiring | Phase 1 |
| `adapter/mem0_adapter/harnesses.py` | **new** — profiles, detect, resume metadata | Phase 1 |
| `adapter/mem0_adapter/capture.py` | parser/repo from `capture_context`; recorded host | Phase 1 |
| `adapter/mem0_adapter/recall.py` | recorded host, workspace tail, reopen status | Phase 1 |
| `adapter/mem0_adapter/reopen.py` | **new** — shared `status_for(meta, registry)` used by recall and MCP | Phase 1 |
| `adapter/mem0_adapter/conversation_mcp.py` | `memory_search`, `memory_add`, `machine?`, reopen fields | Phase 1 |
| `adapter/mem0_adapter/migrate.py` | **new** — optional Phase 2 approval/rehearse/apply/rollback CLI | Phase 2 |
| `adapter/mem0_adapter/__main__.py` | add `migrate` verb | Phase 2 |
| `adapter/mem0_adapter/parsers/claude_code.py` | **new** — port the Claude transcript parser | Phase 3 |
| `adapter/mem0_adapter/parsers/codex.py` | **new** — nullable `transcript_path` + message-only fallback | Phase 4 |
| `adapter/mem0_adapter/archive.py` | `format` + `provenance_quality` in `meta.json` | Phase 3 |
| `adapter/mem0_adapter/archive_index.py` | format-aware indexing | Phase 3 |
| `adapter/mem0_adapter/viewer.py` | Claude/normalized renderers | Phase 3/4 |
| `adapter/mem0_adapter/install.py` | harness-aware hooks/MCP/managed blocks; scope upgrade policy | Phase 5 |
| `scripts/install.ps1`, `scripts/uninstall.ps1` | `-Harness`, per-harness files | Phase 5 |
| `tests/unit/test_config.py` | defaults/enum/scope-source tests | Phase 0 |
| `tests/unit/test_scoping.py` | **new** — TC-UNI-01…14 | Phase 0 |
| `tests/integration/test_swap_live.py` | TC-UNI-06/12 | Phase 0 |
| `tests/unit/test_capture_context.py` | **new** — TC-CTX-01…05 | Phase 1 |
| `tests/unit/test_handoff.py` | TC-CTX-01/04 | Phase 1 |
| `tests/unit/test_dispatcher.py` | TC-CTX-02/03 | Phase 1 |
| `tests/unit/test_reopen.py` | **new** — TC-REOPEN-01…06 | Phase 1 |
| `tests/unit/test_recall.py` | reopen formatter cases | Phase 1 |
| `tests/unit/test_mcp_universal.py` | **new** — TC-MCP-08…13 | Phase 1 |
| `tests/unit/test_conversation_mcp.py` | `machine?`, existing MCP regression | Phase 1 |
| `tests/unit/test_migrate.py` | **new** — TC-MIG-01/04/06/08/09/12/13/14 | Phase 2 |
| `tests/integration/test_migrate_live.py` | **new** — TC-MIG-02/03/05/07/11 | Phase 2 |
| `tests/unit/test_harnesses.py` | **new** — TC-HAR-01/03/04/08/11 | Phase 1/3 |
| `tests/integration/test_harness_live.py` | **new** — TC-HAR-02/06/07 | Phase 3/4 |
| `tests/fixtures/hooks/claude_code_*.json` | **new** | Phase 3 |
| `tests/fixtures/hooks/codex_*.json` | **new** | Phase 4 |
| `tests/fixtures/transcripts/claude_code_sample.jsonl` | **new** | Phase 3 |
| `tests/fixtures/migration/legacy_points.json` | **new** | Phase 2 |
| `tests/acceptance/*` | **new** — TC-ACT-01/02/03/05/06/07 (Phase 0), TC-ACT-04 (Phase 1), TC-HAR-09/10 (Phase 3/4) | Phases 0–4 |
| `docs/design-and-specs/User-Manual.md` | update defaults/scope/reopen in Phase 5 | Phase 5 |
| `docs/design-and-specs/TEST-PLAN.md` | add TC-UNI/TC-CTX/TC-REOPEN/TC-MIG/TC-HAR/TC-ACT | Phase 0/5 |

Do **not** edit `adapter/core/*` by hand. Regenerate with `python scripts/sync_core.py` and verify with `--check`.

---

## 12. Implementation order (red → green)

### Phase 0 — Copilot scope fix (ship first, no migration)

1. Add `tests/unit/test_scoping.py` with TC-UNI-01…14. Run red.
2. Add `scoping.py`.
3. Update `config.py`: `search_scope="global"`, enum, `search_scope_source`, `host`; **leave `user_id` untouched**.
4. Update `local_swap._build_search_filters` / `local_search_memories`.
5. Extend the `sync_core.py` patch block for scopes only; regenerate `adapter/core`; run `sync_core --check`.
6. Add TC-UNI-06/12 integration tests on a scratch identity. TC-UNI-10 remains a documented Phase 0 limitation until the optional Phase 2 migration.
7. Run the actual-host acceptance checklist TC-ACT-01/02/03/05/06/07 in VS Code/Copilot CLI. TC-ACT-04 (reopen evidence) is Phase 1.

Exit gate: a fact in project A is recalled from project B with the configured identity and **no migration**; explicit `repo` still narrows; a folderless chat captures and recalls.

### Phase 1 — Provenance/reopen separation + worker context

1. Add `harnesses.py` + tests.
2. Add `capture_context` to `handoff.enqueue`; pass it through `flush_worker` and `local_flush_session`.
3. Add TC-CTX-01…05 tests, including a retry with a changed config.
4. Update `format_recall` to use the recorded source harness and reopen status.
5. Add `memory_search`/`memory_add` and the reopen fields to `conversation_mcp.py`.
6. Add TC-REOPEN-01…06 and TC-MCP-08…13.
7. Verify the MCP handshake/tools list with the installed stack venv.
8. Run TC-ACT-04: reopen the source or return an explicit cannot-reopen reason.

Exit gate: `memory_search` returns a fact from another project with `source_harness`, `provenance_quality`, `reopenable`, and no fabricated command/archive.

### Phase 2 — Optional identity migration

1. Add `tests/unit/test_migrate.py` for inventory/approval/rehearse/rollback.
2. Implement `migrate.py` with `--inventory-out`, `--approve`, `--rehearse`, `--apply`, `--verify`, `--rollback`.
3. Add `tests/integration/test_migrate_live.py` on `mem0_test_<run>`; apply + rollback on a copy.
4. Add the `migrate` verb to `__main__.py`.
5. Run the inventory on the real collection **read-only**; do not apply without the user.

Exit gate: an approved agent-only record becomes visible to the target identity; rollback was proven on a copy; config changed last.

### Phase 3 — Claude Code

1. Port the Claude transcript parser; add fixtures.
2. Add archive `format`/`provenance_quality` + viewer renderer + index support.
3. Add installer support (managed hooks/MCP or plugin bundle; V-01).
4. Actual-host acceptance TC-HAR-09 in both directions.

### Phase 4 — Codex

1. Add `parsers/codex.py`: nullable `transcript_path` first; message-only fallback.
2. Add the Codex plugin bundle generator (V-02).
3. Add the normalized archive/viewer path and `provenance_quality`.
4. Actual-host acceptance TC-HAR-10 in both directions.

### Phase 5 — capability matrix, docs, full regression

1. Publish the capability matrix (automatic capture / MCP recall / backfill only / reopen).
2. Update `docs/design-and-specs/User-Manual.md` defaults, scope semantics, reopen status, troubleshooting.
3. Update `docs/design-and-specs/TEST-PLAN.md` counts and categories.
4. Run the full suite, smoke, net, fault, perf, dedupe, and the existing eval gates.
5. Update `PROGRESS.md`.

---

## 13. Operator runbooks

### 13.1 Phase 0 — scope fix (no migration)

```text
1. Install the new code. Do NOT run any identity migration.
2. Confirm config.json:
     "search_scope": "global",
     "search_scope_source": "default",   # use "user" after a manual edit
     "user_id": "<unchanged configured identity>"
   If the old config says "search_scope": "repo" and has no source marker,
   back up config.json and edit it manually. Do not let anything silently
   replace a user-marked "repo"/"dir" setting. The `-UpgradeScope` installer
   flag is a Phase 5 convenience and is not required for Phase 0.
3. Reload VS Code / restart the CLI so the hooks and MCP pick up the change.
4. Open a folderless chat, save a unique nonce fact.
5. Open a different workspace; confirm first-prompt recall returns the nonce.
6. In a later session, use a trigger phrase; confirm the same memory returns.
7. Record the exact source memory ID and session ID returned by both recall
   paths. The reopen status check (TC-ACT-04) is a Phase 1 step; do not gate
   Phase 0 on it.
8. Repeat in the other direction (save in workspace B, recall in the folderless chat).
9. Confirm an explicit "repo"/"dir" config still narrows when requested.
```

No Qdrant snapshot is required for Phase 0 because no memory is rewritten.

### 13.1a Phase 1 — reopen evidence

```text
1. Complete the Phase 0 scope checklist.
2. Open memory_sources for a recalled memory.
3. Confirm the session id and either:
     - a verified resume command for the recorded host and that specific
       session, or
     - an existing archive path, or
     - an explicit "cannot reopen" reason.
4. If the archive path is stored but the file is missing, confirm the tool
   says it cannot reopen; do not accept a fabricated path.
5. Repeat for a memory recorded by a different harness (once Phase 3/4 ships).
```

`-UpgradeScope` is not part of this runbook; it is an installer convenience.

### 13.2 Phase 2 — optional identity migration (only if approved)

```text
1. Phase 0 must be shipped and the Copilot acceptance checklist green.
2. Close VS Code, Copilot CLI, Claude Code, and Codex.
3. Back up:
     - Qdrant snapshot (or stop Qdrant and copy storage\)
     - provenance.db, config.json, archive-index.db
4. Build the approval inventory (read-only):
     python -m mem0_adapter migrate --inventory-out D:\mem0-approval.json
   Review every candidate; remove anything you do not recognize.
5. Rehearse on a copy:
     python -m mem0_adapter migrate --rehearse --copy-collection mem0_copy \
       --approve D:\mem0-approval.json
6. Apply to the real collection:
     python -m mem0_adapter migrate --apply --approve D:\mem0-approval.json \
       --backup-dir D:\mem0-backup
7. Verify:
     python -m mem0_adapter migrate --verify --approve D:\mem0-approval.json
   Only then change config.json (the tool does this last, with a backup).
8. If anything is wrong:
     python -m mem0_adapter migrate --rollback D:\mem0-approval.json
   or restore the Qdrant snapshot.
```

The identity migration is never a prerequisite for the Phase 0 scope fix, and
`config.json` is never changed before the data is verified.

---

## 14. Test strategy

- **Unit:** `scoping.py`, config defaults/scope-source, `format_recall`, reopen status, MCP schemas, harness profiles, `capture_context`, migration approval/rollback. No stack required.
- **Integration:** scratch identity `smoke-test-<run>` or throwaway collection `mem0_test_<run>`. Never write to the real configured identity in tests. The universal behavior is identity-agnostic; test it with a scratch `user_id`.
- **Migration (optional Phase 2):** throwaway collection with representative payloads:
  - companion: `user_id=frank`, `project_id=P`, `session_id=S`
  - official personal: `user_id=frank`, `app_id=A`
  - official project: `agent_id=G`, `app_id=A`, no `user_id`
  - already migrated: `user_id=default`
  - unapproved: any record not in the approval list
  - test: `user_id=smoke-test-x`
  - junk: no `data`
- **Harness:** fake hook payloads/fixtures for unit/integration. **Actual-host acceptance is separate**: TC-ACT-01/02/03/05/06/07 in Phase 0, TC-ACT-04 in Phase 1, and TC-HAR-09/10 in Phase 3/4. It uses the installed VS Code/Copilot/Claude Code/Codex hosts and is not replaced by fake payloads.
- **TDD scaffolds:** `tests/unit/test_scoping.py`, `test_reopen.py`, `test_capture_context.py`, `test_mcp_universal.py`, `test_harnesses.py`, and `test_migrate.py`; fixtures under `tests/fixtures/hooks/`, `tests/fixtures/transcripts/`, and `tests/fixtures/migration/`.
- **MCP:** in-process `handle_request` calls with a fake/scratch `ConversationContext`.
- **No-cloud:** existing TC-NET-* static/runtime audits stay in force.

Test IDs are defined in the spec §11. Keep the existing 197 cases green; TC-SWP-08 remains valid as an explicit-narrowing test.

---

## 15. Risks & mitigations

| Risk | Mitigation |
|---|---|
| Cross-project noise in recall | Keep the project ranking component; measure Recall@5 and precision with the eval set; tune the weight, do not reintroduce a gate. |
| Migration coupled to the scope fix | Phase 0 ships with no migration; Phase 2 is optional and approval-gated. |
| Migration adopts records without ownership | Explicit approval inventory; evidence displayed; unapproved records are untouched. |
| Migration corrupts the store | Backup, rehearsal on a copy, exact-ID verification, `points_count` check, rollback; never re-embed. |
| Config changed before data verified | `config.json` changes last, after `--verify`; installer never changes `user_id`. |
| Worker reloads config and loses the harness/parser | `capture_context` persisted in the handoff; retries preserve it. |
| Codex has no `transcript_messages` | Use nullable `transcript_path`; message-only fallback with `provenance_quality="message-only"`. |
| Reopen claimed without evidence | `reopenable`/`reopen_reason`; command only for verified hosts; archive only if an entry exists. |
| Two capture engines write different identities | Preflight detects official plugin hooks; recommend one engine; document the identity. |
| Claude Code/Codex hook paths differ | V-01/V-02; plugin-bundle fallback; installer refuses to write an unverified path. |
| Archive format divergence | `meta.format` + `provenance_quality` discriminator; generic normalized renderer. |
| `mem0` OSS nested `AND` behavior differs | TC-UNI-04 runs the filter through warm and cold paths; degrade to a flat `{"user_id", "project_id"}` filter if the stack rejects nested `AND`. |

---

## 16. Open items (must be verified on day 1)

| ID | Item | Fallback |
|---|---|---|
| V-01 | Claude Code user-level hooks path / managed block; MCP registration method. | Generated plugin bundle under the verified plugin root. |
| V-02 | Codex plugin root and hook installation path. | Use the official `codex-plugin` bundle shape at the verified root; refuse if unknown. |
| V-03 | `claude --resume <id>` | No command; archive only if an archive entry exists. |
| V-04 | `codex resume <id>` | No command; archive only if an archive entry exists. |
| V-05 | Qdrant snapshot endpoint on the installed version. | Stop Qdrant and copy `storage/`. |
| V-06 | Config upgrade marker: legacy default vs intentional `repo`/`dir`. | `search_scope_source`; upgrade only unmarked legacy defaults with a backup; preserve user-marked values. |
| V-07 | Folderless chat: hook `cwd`/workspace and repo identity. | Capture with `project_id=null`, `workspace_path=null`, `identity="local:unknown"`; still recallable. |
| V-08 | Codex `transcript_path` JSONL schema and null behavior. | Present → parse/archive; null → message-only + `provenance_quality="message-only"`. |
| V-09 | Worker config reload vs handoff context. | Persist `capture_context`; TC-CTX-04 retry test. |
| V-10 | Ownership evidence for Phase 2. | Machine id + session id or explicit user approval; skip everything else. |
| V-11 | `mem0-local` coexistence. | Make `mem0-companion` the canonical search surface; one capture engine per host. |
| V-12 | Actual-host acceptance harness. | Manual checklist TC-ACT-01/02/03/05/06/07 (Phase 0), TC-ACT-04 (Phase 1), TC-HAR-09/10 (Phase 3/4); logs/screenshots, no fake-payload substitute. |

---

## 17. Definition of done

### Phase 0

- Default `search_scope="global"`; `user_id` is the configured identity and is unchanged.
- A fact from project A is recalled from project B **without any migration**.
- Explicit `repo`/`dir` settings still narrow; no intentional setting is replaced.
- A folderless chat captures a fact and it is recalled from another workspace.
- Both first-prompt and later-trigger recall expose the exact source memory/session ID.
- Actual-host acceptance TC-ACT-01/02/03/05/06/07 passes; TC-ACT-04 is Phase 1.

### Phase 1

- `capture_context` is persisted in the handoff and used by the worker; retries keep the source.
- Recall uses the recorded source harness, never `cfg.host`.
- `memory_search`/`memory_sources` return `source_harness`, `provenance_quality`, `reopenable`, `reopen_command`, `archive_path`, `reopen_reason`.
- No command/archive is fabricated; a non-reopenable source says so explicitly.
- TC-ACT-04 passes: the source reopens or the tool returns an explicit cannot-reopen reason.

### Phase 2 (optional)

- Only approved records migrate; exact IDs and `points_count` verified.
- Rollback was proven on a copy; config changed last.
- Migration does not create archives or registry entries.

### Phases 3–5

- Claude Code and Codex pass actual-host acceptance in both directions.
- Codex with null `transcript_path` is reported as `message-only`.
- The capability matrix is published; docs/test plan updated.
- `sync_core --check` is green; `adapter/core` is generated, not hand-edited.
- The full existing suite plus TC-UNI/TC-CTX/TC-REOPEN/TC-MIG/TC-HAR/TC-ACT is green.
