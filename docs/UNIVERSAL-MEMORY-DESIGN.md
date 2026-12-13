# Universal Memory — Detailed Design

Companion to [UNIVERSAL-MEMORY-SPEC.md](./UNIVERSAL-MEMORY-SPEC.md). This document is written so a coding agent can implement the change without re-deriving the design. It names the files, functions, filter shapes, migration steps, and tests.

**Status:** approved direction, 2026-12-12. Supersedes the scoping parts of [DESIGN.md](./DESIGN.md) §5.4, §6.2, §12.1, §14 and [SPEC.md](./SPEC.md) ADR-009.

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
WILDCARD = {"*", "**"}


def _value(raw: Any) -> str:
    text = str(raw or "").strip()
    return "" if text in WILDCARD else text


def canonical_user_id(env: dict[str, str] | None = None) -> str:
    """The single-user identity; MEM0_USER_ID is reserved for future multi-user tests."""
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
    - repo: AND(user_id, OR(project_id, app_id, agent_id))
    - dir:  repo + dirs contains the relative directory

    The shape is top-level keys, never {"metadata": {...}} (mem0 OSS flattens
    caller metadata onto the payload and matches it as a top-level key).
    """
    user = _value(user) or USER_ID_DEFAULT
    filters: dict[str, Any] = {"user_id": user}
    if run_id:
        filters["run_id"] = _value(run_id)

    scope = resolve_scope(scope)
    if scope == "global":
        return filters

    branches: list[dict[str, Any]] = []
    project = _value(getattr(repo, "project_id", ""))
    app_id = _value(getattr(repo, "app_id", ""))
    if project:
        branches.append({"project_id": project})
    if app_id:
        branches.append({"app_id": app_id})
    for agent_id in _legacy_agent_ids(repo):
        if agent_id not in {project, app_id}:
            branches.append({"agent_id": agent_id})

    if not branches:
        # Unknown workspace: universal recall beats an empty result.
        return filters

    repo_filter = branches[0] if len(branches) == 1 else {"OR": branches}
    filters = {"AND": [filters, repo_filter]}

    if scope == "dir":
        directory = _value(getattr(repo, "directory", ""))
        if directory:
            filters = {"AND": [filters, {"dirs": {"contains": directory}}]}
    return filters


def _legacy_agent_ids(repo: Any) -> list[str]:
    """Legacy official-plugin shared-lane ids, if the repo context exposes them."""
    values: list[str] = []
    for value in getattr(repo, "agent_ids", []) or []:
        value = _value(value)
        if value and value not in values:
            values.append(value)
    return values


def resume_command(host: str | None, session_id: str | None) -> str | None:
    """Harness-appropriate reopen command, or None when unverified/unknown."""
    if not session_id:
        return None
    host = _value(host).lower()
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

### 2.1 Why the repo branch includes `app_id`

The official mem0-oss plugin's project lane writes `agent_id` and `app_id`, no `user_id`. After migration the record has `user_id="default"`, so global recall works without touching `agent_id`. The `repo` narrowing path still wants to match the legacy project lane; `app_id` is the stable repository key, so it is enough. `agent_id` is a fallback for records where `app_id` is absent. Do not add a wildcard `agent_id` branch; that would match every project.

### 2.2 Filter examples

```python
# global
{"user_id": "default"}

# global + explicit session
{"user_id": "default", "run_id": "0f3c…"}

# repo (companion record or legacy official record)
{"AND": [
  {"user_id": "default"},
  {"OR": [
    {"project_id": "fghxu-mem0-companion-768374ac67"},
    {"app_id": "mem0-companion"}
  ]}
]}

# dir
{"AND": [
  {"AND": [
    {"user_id": "default"},
    {"OR": [{"project_id": "…"}, {"app_id": "…"}]}
  ]},
  {"dirs": {"contains": "adapter/mem0_adapter"}}
]}
```

`recall.build_qdrant_filter` already supports nested `AND`/`OR`; the warm path delegates to mem0's own filter builder, which supports the same operators (SPEC E7). Add a stack smoke test (TC-UNI-04) that runs both paths on a fixture.

---

## 3. Config changes (`adapter/mem0_adapter/config.py`)

| Key | Old | New |
|---|---|---|
| `user_id` | `""` → OS username | `"default"`; `MEM0_USER_ID` may override for future multi-user testing |
| `search_scope` | `"repo"` | `"global"` |
| `ENUMS["search_scope"]` | `("repo","dir","mine")` | `("global","repo","dir","mine")` |
| `host` | — | new key, default `""`; resolved from `source_agent`/harness profile, else `"unknown"` |
| `source_agent` | `"vscode-copilot"` | unchanged default; the installer writes the harness value |

Implementation notes:

- Add `DEFAULT_MEMORY_USER_ID = "default"` near the top of the module.
- `DEFAULTS["user_id"] = DEFAULT_MEMORY_USER_ID`.
- Delete the `if not raw["user_id"]: raw["user_id"] = default_user_id()` fallback in `load_config` (around line 651). Keep `default_user_id()` for the `machine_id` fallback only; do not repurpose it.
- `load_config` must warn (not fail) if `MEM0_USER_ID` is set to a value other than `default` in single-user mode:
  `config: MEM0_USER_ID=<x> overrides the single-user identity; this is reserved for future multi-user testing`.
- `Config.host`:
  ```python
  self.host = str(raw.get("host") or "").strip() or _host_for_source_agent(self.source_agent)
  ```
  `_host_for_source_agent` maps `vscode-copilot`→`vscode`, `copilot-cli`→`copilot-cli`, `claude-code`→`claude-code`, `codex`→`codex`, else `unknown`.
- `Config.search_scope` remains a string; validation accepts the four values.

Tests to update:

- `tests/unit/test_config.py::test_cfg_01_defaults` — assert `user_id == "default"`, `search_scope == "global"`.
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
if "user_id" in globals():
    globals()["user_id"] = _ls_scoping.canonical_user_id
```

Why:

- `adapter/core/mcp_server.py` imports `SEARCH_SCOPES` at module import time; the patch runs at the end of `memory_core` import, before the MCP module imports it, so the tool schema will advertise `global`.
- `memory_core.resolve_search_scope()` accepts `global` because `SEARCH_SCOPES` is patched.
- `memory_core.search_memories` is already rebound to `local_search_memories`; the `_search_filters` and `user_id` rebinds are defense-in-depth for any future consumer (and for a harness port that uses the vendored hook runner directly).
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
    for m in memories:
        ...
        host = str(meta.get("host") or getattr(cfg, "host", "") or "unknown")
        workspace = _workspace_tail(meta.get("workspace_path"))
        project = str(meta.get("project_id") or meta.get("app_id") or "unknown")
        entry = (f"• {text}\n"
                 f"  [session {short} · {date} · {host} · {workspace} · project {project}]")
        ...
        if full_id is None and sid:
            full_id = sid
            footer_host = host
    ...
    resume = scoping.resume_command(footer_host, full_id)
    footer = (f"Reopen a source chat: {resume}" if resume
              else f'Open the archive with conversation_open("{full_id}")')
```

Rules:

- The footer is included in `max_context_chars`.
- `footer_host` is the host of the memory that supplied `full_id`; never mix the session id from one memory with the host of another.
- If the top-ranked memory has no `session_id`, use the next memory that does (and its host). If **no** memory has a session id, omit the footer (or print only "Archive available via conversation_list"); never fabricate a UUID.
- If `host` is `unknown` or the resume command is unverified, use the archive/MCP fallback. Never invent a command.
- Keep the existing `dedupe_same_session` behavior; it is still useful for result variety.

### 6.2 Ranking

Keep the existing weights:

```text
final = 0.65 * vector_score + 0.25 * recency + 0.10 * same_project
```

`same_project` uses `project_id` or `app_id` equality with the current repo. No filter is applied for `global`. This is the "project-aware, not project-gated" behavior. If cross-project noise is measured in the eval, tune the weight later; do not reintroduce a default filter.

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
| `memory_add` | **new, phase 2** | Manual save with provenance; server-side identity. |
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
- `cwd` is optional; the server also checks `_meta.x-codex-turn-metadata.workspaces` and `os.getcwd()` when `scope` is `repo`/`dir`.
- No `user_id` property. Unknown properties are rejected.
- Thread the whole MCP `params` into `_dispatch` (not just `arguments`) so `memory_search` can read `params["_meta"]`; `arguments` is `params.get("arguments")`. Keep the existing `_reject_unknown` on the arguments object.

### 7.3 `memory_search` implementation

```python
def call_memory_search(ctx, arguments):
    args = _as_object(arguments)
    _reject_unknown(args, {"query", "top_k", "scope", "category", "run_id", "cwd"})
    query = _require_str(args, "query")
    scope = _optional_str(args, "scope") or ctx.cfg.search_scope
    top_k = _optional_int(args, "top_k", default=ctx.cfg.top_k, lo=1, hi=20)
    category = _optional_str(args, "category")
    run_id = _optional_str(args, "run_id")
    cwd = _optional_str(args, "cwd") or _meta_workspace(args) or os.getcwd()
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
    meta = m.get("metadata") or {}
    session_id = meta.get("session_id")
    host = meta.get("host")
    return {
        "id": m.get("id"),
        "text": m.get("memory") or m.get("text") or "",
        "score": m.get("score"),
        "session_id": session_id,
        "machine": meta.get("machine"),
        "host": host or "unknown",
        "source_agent": meta.get("source_agent"),
        "workspace": meta.get("workspace_path"),
        "project": meta.get("project_id") or meta.get("app_id"),
        "session_start": meta.get("session_start"),
        "resume_command": scoping.resume_command(host, session_id),
        "archive_path": ctx.archive_path_for(meta.get("machine"), session_id),
    }
```

`ConversationContext.repo_for(cwd)` returns `memory_core.resolve_repo(cwd)` or `None`; never raises. `archive_path_for` queries the registry's `get_session(machine, session_id)` and returns `archive_path` or `None`.

### 7.4 `memory_add` (phase 2)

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

def get(name: str | None) -> HarnessProfile:
    return PROFILES.get((name or "").strip().lower(), PROFILES["vscode"])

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

- `_parse_args`: add `--harness` choices (`vscode`, `copilot-cli`, `claude-code`, `codex`); keep `""` as auto.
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
| Codex | new `parsers/codex.py` | `transcript_messages` in the hook payload, else `last_assistant_message` + user prompts | phase-1 message-level capture; transcript-file discovery is V-08. |

`capture.capture_session` selects the parser by `row["parser"]` or `cfg.source_agent`. Each parser sets `ParsedTranscript.host` to its profile host (`vscode`, `copilot-cli`, `claude-code`, `codex`); `build_metadata` uses `parsed.host or cfg.host or "unknown"`. The normalized message format passed to `mem0.add` is the existing `[{role, content}]` list, so the extraction pipeline does not change.

### 8.3 Archive & viewer

The current archive copies the source file and the viewer assumes Copilot `events.jsonl`. Add a format discriminator:

`meta.json` gains `"format": "copilot-events" | "local-chatsessions" | "claude-code-jsonl" | "normalized-v1"`.

- VS Code/Copilot CLI: unchanged (`copilot-events`).
- Claude Code: copy the source JSONL verbatim (`claude-code-jsonl`); `viewer.py` gains `render_claude_code`.
- Codex (and any harness without a transcript file): write `messages.jsonl` with `{ts, role, content, tool_name?, tool_input?, tool_result?}` (`normalized-v1`); `viewer.py` gains `render_normalized`.
- `archive_index.index_archive` reads `meta["format"]` and normalizes user/assistant text through the matching parser before indexing. Rows stay harness-agnostic.
- `backfill.py`: add `--source claude` / `--source codex` with `--path <transcript-root>`; discovery paths are V-01/V-08. Do not hardcode unverified directories.

This is the minimum needed to satisfy FR-PRV-05 (archive is the guaranteed reopen path) for the new harnesses. The full transcript quality tier per harness:

| Harness | Phase-1 capture quality |
|---|---|
| VS Code/Copilot CLI | full transcript |
| Claude Code | full transcript (hook path) |
| Codex | message-level (prompts + final assistant message); transcript parser fast-follow |

---

## 9. Migration tool (`adapter/mem0_adapter/migrate.py`)

### 9.1 CLI

```text
python -m mem0_adapter migrate --dry-run
python -m mem0_adapter migrate --apply --backup-dir D:\mem0-backup
python -m mem0_adapter migrate --verify
python -m mem0_adapter migrate --rollback <inventory.json>

options:
  --qdrant-url http://127.0.0.1:6333
  --collection mem0
  --batch-size 200
  --include-test-scopes
  --include-user-id <id>   (repeatable)
  --force
  --yes
```

Add `migrate` to `adapter/mem0_adapter/__main__.py`.

### 9.2 Algorithm

```python
def migrate(cfg, *, dry_run, apply, verify, rollback, ...):
    normalize_config(cfg, dry_run=dry_run)   # user_id=default, search_scope=global + .bak
    client = QdrantClient(url, collection)
    total = client.count()
    inventory = []
    skipped = []
    offset = None
    while True:
        points, offset = client.scroll(limit=batch_size, offset=offset,
                                       with_payload=True, with_vector=False)
        if not points:
            break
        for p in points:
            action = classify(p.payload)
            if action is None:
                skipped.append(...)
            else:
                inventory.append({"id": p.id, "old": action.old, "new": {"user_id": "default"}})
        if offset is None:
            break

    report = summarize(inventory, skipped, total)
    if dry_run:
        return report

    backup(cfg, client)                      # snapshot + provenance.db + config.json
    write_inventory(inventory, backup_dir)   # rollback source
    for batch in chunks(inventory, batch_size):
        client.set_payload({"user_id": "default", "migrated_from": batch.old},
                           points=batch.ids)
    return verify_migration(client, total, inventory)
```

`normalize_config`:

```python
def normalize_config(cfg, *, dry_run):
    """Rewrite <data>/config.json with user_id=default, search_scope=global.

    The installer's write_config preserves hand-added keys and old values, so an
    upgrade would otherwise keep user_id=frank / search_scope=repo. Back up the
    original as config.json.pre-universal.bak. Print any MEM0_USER_ID /
    MEM0_CODE_SEARCH_SCOPE env override that would still win at load time.
    """
    raw = json.loads(cfg.config_path.read_text(encoding="utf-8")) if cfg.config_path.is_file() else {}
    changes = {}
    if raw.get("user_id") != "default":
        changes["user_id"] = "default"
    if raw.get("search_scope") != "global":
        changes["search_scope"] = "global"
    if dry_run or not changes:
        return changes
    if cfg.config_path.is_file():
        shutil.copy2(cfg.config_path, cfg.config_path.with_suffix(".json.pre-universal.bak"))
    cfg.config_path.parent.mkdir(parents=True, exist_ok=True)
    raw.update(changes)
    cfg.config_path.write_text(json.dumps(raw, indent=2) + "\n", encoding="utf-8")
    return changes
```

This is a P1 requirement: a machine upgraded with an old `config.json` must not keep the old scope.

### 9.3 Qdrant REST calls

Use stdlib `urllib.request` (same as `recall.py`), no `mem0` import:

- `GET /collections/{c}` → `result.points_count`
- `POST /collections/{c}/points/scroll` body `{limit, offset, with_payload: true, with_vector: false}`
- `POST /collections/{c}/points/payload` body `{"payload": {...}, "points": [...]}`
- `POST /collections/{c}/snapshots` (V-05; fallback: stop Qdrant and copy `storage/`)
- `DELETE /collections/{c}/snapshots/{name}` optional cleanup

### 9.4 Classification

```python
TEST_SCOPES = ("smoke-test-", "test-", "install-check", "alex", "conc")

def classify(payload):
    user = str(payload.get("user_id") or "")
    agent = str(payload.get("agent_id") or "")
    app = str(payload.get("app_id") or "")
    if user == "default":
        return None  # already migrated
    if not payload.get("data"):
        return None  # not a memory
    if user.startswith(TEST_SCOPES) and not include_test_scopes:
        return None
    if user and user not in legacy_user_allowlist and user not in include_user_ids:
        return None  # unknown identity, report only
    if not user and not (agent or app):
        return None  # nothing to anchor; report
    return Action(old={"user_id": user, "agent_id": agent, "app_id": app})
```

`legacy_user_allowlist` = `{OS username, getpass.getuser(), "frank", current MEM0_USER_ID}`. The report lists every skipped point and why.

### 9.5 Verify

- `points_count` unchanged.
- `count(user_id="default") == total - skipped`.
- Pick one migrated agent-only point; call `memory().search("...", filters={"user_id": "default"}, top_k=5)` and assert the point is returned. If the LLM/embedder is down, skip the semantic check and report `payload_only`.
- Pick a companion point from project A; run a global search from a repo B context via `local_search_memories`; assert it is returned.

### 9.6 Rollback

- For each inventory row: `set_payload` the original `user_id`; remove `migrated_from` with `POST /collections/{c}/points/payload/delete` `{"keys": ["migrated_from"], "points": [...]}`.
- Restore `config.json` from `config.json.pre-universal.bak`.
- Idempotent: rows already rolled back are skipped.

### 9.7 Coexistence with the official plugin

The official mem0-oss plugin writes two lanes:
- personal: `user_id=<OS>`, `app_id=<repo>`
- project: `agent_id=<project>`, `app_id=<repo>`, no `user_id`

After migration, every record has `user_id="default"`, so a global read sees both lanes. But if the official plugin remains installed and keeps writing:
- Its personal writes use `MEM0_USER_ID` (default OS username) unless configured to `default`.
- Its project-lane writes still have no `user_id` and would be invisible.

Therefore the installer's preflight must detect duplicate capture engines:
- Look for official plugin hook files (`~/.claude/settings.json` hooks containing `mem0`; Codex plugin dir; VS Code `mem0-local` entry) and warn.
- Recommended state: **one capture engine** (the companion) per harness. Keep the official plugin only if it is configured with `MEM0_USER_ID=default` and its project-lane writes are patched to include `user_id=default`; otherwise disable its hooks.
- The companion's local-swap already replaces `flush_session`/`search_memories` when its vendored core is used. It does not patch a separately installed official plugin.

The design does not require deleting old `agent_id`/`app_id` data; it requires stopping new two-lane writes.

---

## 10. Installer (`adapter/mem0_adapter/install.py`, `scripts/install.ps1`)

### 10.1 Parameters

`install.ps1` gains:

```powershell
-Harness vscode|copilot-cli|claude-code|codex|all   # default: vscode
-McpJson <path>                                     # per-harness override
-HooksFile <path>                                   # per-harness override
```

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
- Check that `MEM0_USER_ID` is unset or `default`.

### 10.5 Uninstall

- Remove only the managed hooks/MCP entries for the selected harness.
- Preserve data, archives, and provenance unless `-PurgeData`.

---

## 11. File-by-file implementation map

| File | Change | Phase |
|---|---|---|
| `adapter/mem0_adapter/scoping.py` | **new** — constants, `resolve_scope`, `build_search_filters`, `resume_command`, `create_core_search_filters` | P0 |
| `adapter/mem0_adapter/config.py` | `user_id="default"`, `search_scope="global"`, enum, `host`, env warning | P0 |
| `adapter/mem0_adapter/local_swap.py` | use `scoping`; accept `global`; remove hardcoded tuple | P0 |
| `scripts/sync_core.py` | extend the local-swap patch: `SEARCH_SCOPES`, `DEFAULT_SEARCH_SCOPE`, optional `_search_filters` | P0 |
| `adapter/core/memory_core.py` | generated; no hand edit; regenerated by `sync_core.py` | P0 |
| `adapter/mem0_adapter/recall.py` | host/workspace line, harness-aware footer, workspace tail | P2 |
| `adapter/mem0_adapter/harnesses.py` | **new** — profiles, detect, resume metadata | P3 |
| `adapter/mem0_adapter/dispatcher.py` | `--harness` profile wiring, host/source_agent | P3 |
| `adapter/mem0_adapter/capture.py` | host fallback, parser selection, metadata | P3 |
| `adapter/mem0_adapter/parsers/claude_code.py` | **new** — port the Claude transcript parser | P3 |
| `adapter/mem0_adapter/parsers/codex.py` | **new** — `transcript_messages`/fallback parser | P4 |
| `adapter/mem0_adapter/archive.py` | `format` in `meta.json`, normalized append | P3 |
| `adapter/mem0_adapter/archive_index.py` | format-aware indexing | P3 |
| `adapter/mem0_adapter/viewer.py` | Claude/normalized renderers | P3/P4 |
| `adapter/mem0_adapter/conversation_mcp.py` | `memory_search`, `memory_add`, `machine?`, `resume_command` | P2/P3 |
| `adapter/mem0_adapter/install.py` | harness-aware hooks/MCP/managed blocks | P5 |
| `adapter/mem0_adapter/migrate.py` | **new** — migration CLI | P1 |
| `adapter/mem0_adapter/__main__.py` | add `migrate` verb | P1 |
| `scripts/install.ps1`, `scripts/uninstall.ps1` | `-Harness`, per-harness files | P5 |
| `tests/unit/test_config.py` | defaults/enum tests | P0 |
| `tests/unit/test_scoping.py` | **new** — TC-UNI-01…05/07/09 | P0 |
| `tests/integration/test_swap_live.py` | TC-UNI-06/10 | P0 |
| `tests/unit/test_recall.py` | host/workspace/footer | P2 |
| `tests/unit/test_conversation_mcp.py` | TC-MCP-08…11 | P2 |
| `tests/unit/test_migrate.py` | **new** — TC-MIG-01/04/05/06/08/09 | P1 |
| `tests/integration/test_migrate_live.py` | **new** — TC-MIG-02/03/07 | P1 |
| `tests/unit/test_harnesses.py` | **new** — TC-HAR-01/04/05/08 | P3 |
| `tests/integration/test_harness_live.py` | **new** — TC-HAR-02/06/07 | P3/P4 |
| `tests/fixtures/hooks/claude_code_*.json` | **new** | P3 |
| `tests/fixtures/hooks/codex_*.json` | **new** | P4 |
| `tests/fixtures/transcripts/claude_code_sample.jsonl` | **new** | P3 |
| `tests/fixtures/migration/legacy_points.json` | **new** | P1 |
| `docs/User-Manual.md` | update defaults/scope/reopen in P5 | P5 |
| `docs/TEST-PLAN.md` | add TC-UNI/TC-MIG/TC-HAR/TC-MCP | P0/P5 |

Do **not** edit `adapter/core/*` by hand. Regenerate with `python scripts/sync_core.py` and verify with `--check`.

---

## 12. Implementation order (red → green)

### P0 — identity + scope (one focused change)

1. Add `tests/unit/test_scoping.py` with TC-UNI-01/02/03/04/05/07/09. Run red.
2. Add `scoping.py`.
3. Update `config.py` defaults/enums/host and the config tests.
4. Update `local_swap._build_search_filters` / `local_search_memories`.
5. Extend the `sync_core.py` patch block; regenerate `adapter/core`; run `sync_core --check`.
6. Add TC-UNI-06/10 integration tests on a scratch identity.
7. Run the full unit suite + the swap integration suite.

Exit gate: a fact in project A is recalled from project B with the default config; explicit `repo` still narrows.

### P1 — migration

1. Add `tests/unit/test_migrate.py` with classification/dry-run/rollback tests using a fake Qdrant client.
2. Implement `migrate.py` against the fake client.
3. Add `tests/integration/test_migrate_live.py` on `mem0_test_<run>` with legacy payloads.
4. Add the `migrate` verb to `__main__.py`.
5. Run the dry-run on the real collection **read-only**; inspect the report. Do not apply to real data without the user.

Exit gate: a legacy agent-only point becomes visible to a `user_id=default` search; rollback works.

### P2 — recall provenance + MCP

1. Add `tests/unit/test_recall.py` assertions for host/workspace/footer.
2. Update `format_recall`.
3. Add TC-MCP-08…11 tests.
4. Add `memory_search` (and optionally `memory_add`) to `conversation_mcp.py`.
5. Verify the MCP handshake/tools list with the installed stack venv.

Exit gate: `memory_search` returns a fact from another project with `session_id`, `host`, `workspace`, `resume_command`.

### P3 — Claude Code

1. Add `harnesses.py` + tests.
2. Wire `dispatcher.py` `--harness`.
3. Port the Claude transcript parser; add fixtures.
4. Add archive `format` + viewer renderer + index support.
5. Add installer support (managed hooks/MCP or plugin bundle; V-01).
6. Smoke: fake Claude hook payload → capture → recall.

### P4 — Codex

1. Add `parsers/codex.py` + fixtures (`transcript_messages` and fallback).
2. Add the Codex plugin bundle generator (V-02).
3. Add the normalized archive/viewer path.
4. Smoke: fake Codex hook payload → capture → recall.

### P5 — docs, manual, full regression

1. Update `docs/User-Manual.md` defaults, scope semantics, troubleshooting.
2. Update `docs/TEST-PLAN.md` counts and categories.
3. Run the full suite, smoke, net, fault, perf, dedupe, and the existing eval gates.
4. Update `PROGRESS.md`.

---

## 13. Migration runbook (operator)

```text
1. Close VS Code, Copilot CLI, Claude Code, and Codex.
2. Back up:
     - Qdrant: POST /collections/mem0/snapshots (or stop Qdrant and copy storage\)
     - %USERPROFILE%\.mem0\vscode-copilot-plugin\provenance.db
     - %USERPROFILE%\.mem0\vscode-copilot-plugin\config.json
     - %USERPROFILE%\.mem0\vscode-copilot-plugin\archive-index.db
3. Set the new code (install / PYTHONPATH). Normalize `config.json`:
   `python -m mem0_adapter migrate --dry-run` reports the planned rewrite; the
   apply step writes `user_id="default"` / `search_scope="global"` and backs up
   the old file as `config.json.pre-universal.bak`. Unset `MEM0_USER_ID` /
   `MEM0_CODE_SEARCH_SCOPE` unless they are set to `default` / `global`.
4. Dry run:
     python -m mem0_adapter migrate --dry-run
   Review counts: already-migrated / legacy-personal / agent-only / test-skipped / unknown.
5. Apply:
     python -m mem0_adapter migrate --apply --backup-dir D:\mem0-backup
6. Verify:
     python -m mem0_adapter migrate --verify
   Also run one manual search from a DIFFERENT workspace:
     memory_search("a fact from another project")  → must return it.
7. Install the new hooks/MCP for every harness:
     .\scripts\install.ps1 -Harness all
8. Open a new session in project B and ask about a fact from project A.
   The recall line must show session/host/workspace; the footer must give a
   resume command or the archive path.
9. If anything is wrong:
     python -m mem0_adapter migrate --rollback <inventory.json>
   or restore the Qdrant snapshot.
```

The migration must be run **after** the new code is installed and **before** any new capture, so no new record is written under the old identity.

---

## 14. Test strategy

- **Unit:** `scoping.py`, config defaults, `format_recall`, MCP schemas, harness profiles, migration classification, resume mapping. No stack required.
- **Integration:** scratch identity `smoke-test-<run>` or throwaway collection `mem0_test_<run>`. Never write to the real `default` scope in tests. The universal behavior is identity-agnostic; test it with a scratch `user_id`.
- **Migration:** throwaway collection with representative payloads:
  - companion: `user_id=frank`, `project_id=P`, `session_id=S`
  - official personal: `user_id=frank`, `app_id=A`
  - official project: `agent_id=G`, `app_id=A`, no `user_id`
  - already migrated: `user_id=default`
  - test: `user_id=smoke-test-x`
  - junk: no `data`
- **Harness:** fake hook payloads/fixtures; no real Claude Code/Codex process required for unit/integration. Smoke tests may invoke the dispatcher directly with the fixture stdin.
- **MCP:** in-process `handle_request` calls with a fake/scratch `ConversationContext`.
- **No-cloud:** existing TC-NET-* static/runtime audits stay in force.

Test IDs are defined in the spec §11. Keep the existing 197 cases green; TC-SWP-08 remains valid as an explicit-narrowing test.

---

## 15. Risks & mitigations

| Risk | Mitigation |
|---|---|
| Cross-project noise in recall | Keep the project ranking component; measure Recall@5 and precision with the eval set; tune the weight, do not reintroduce a gate. |
| Migration corrupts the store | Dry-run, snapshot, inventory, `points_count` check, rollback; never re-embed. |
| Two capture engines write different identities | Preflight detects official plugin hooks; recommend one engine; document `MEM0_USER_ID=default`. |
| Codex/Claude Code hook paths differ from the docs | V-01/V-02; plugin-bundle fallback; installer refuses to write an unverified path. |
| Archive format divergence | `meta.format` discriminator + generic normalized renderer; no viewer assumes Copilot for new harnesses. |
| `mem0` OSS `OR` filter behavior differs | TC-UNI-04 runs the same filter through the warm path and the cold path; degrade to a flat `project_id` filter if the stack rejects `OR`. |
| `app_id` legacy records remain invisible | Migration sets `user_id=default` on agent-only points; verifier asserts one. |
| `MEM0_USER_ID` left set on the target PC | Config warning + installer preflight; migration classifies the old id. |

---

## 16. Open items (must be verified on day 1)

| ID | Item | Fallback |
|---|---|---|
| V-01 | Claude Code user-level hooks path / managed block; MCP registration method. | Generated plugin bundle under the verified plugin root. |
| V-02 | Codex plugin root and hook installation path. | Use the official `codex-plugin` bundle shape at the verified root; refuse if unknown. |
| V-03 | `claude --resume <id>` | Footer uses archive / `conversation_open`. |
| V-04 | `codex resume <id>` | Footer uses archive / `conversation_open`. |
| V-05 | Qdrant snapshot endpoint on the installed version. | Stop Qdrant and copy `storage/`. |
| V-06 | Vendored patch can replace `SEARCH_SCOPES`/`DEFAULT_SEARCH_SCOPE`. | Keep every harness on `local_search_memories`; the vendored `_search_filters` is not called. |
| V-07 | `mem0-local` coexistence. | Make `mem0-companion` the only canonical search surface; disable/avoid the official app-scoped search tool. |
| V-08 | Codex transcript discovery. | Message-level capture; parser fast-follow. |

---

## 17. Definition of done

- Default config = `user_id="default"`, `search_scope="global"`.
- A fact from project A is recalled from project B in every supported harness.
- Recall output includes session/host/workspace/project and a verified resume/archive path.
- `memory_search` MCP tool returns provenance and never accepts `user_id`.
- Legacy companion and official-plugin records are visible after migration; rollback works.
- `repo`/`dir` narrowing still works when explicitly requested.
- `sync_core --check` is green; `adapter/core` is generated, not hand-edited.
- The full existing suite plus TC-UNI/TC-MIG/TC-HAR/TC-MCP is green.
- The user manual and test plan describe the new defaults.
