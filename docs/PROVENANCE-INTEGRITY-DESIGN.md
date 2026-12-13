# Provenance Integrity — Detailed Design

Companion to [PROVENANCE-INTEGRITY-SPEC.md](./PROVENANCE-INTEGRITY-SPEC.md).
This document is implementation-ready: module APIs, exact data flow, cursor
rules, contracts, file map, phases, runbook, risks, and tests.

**Status:** revision 1 — 2026-12-13.
**Baseline:** universal-memory release complete (`e1e89f9` / `3110ed7`).
**Constraint:** no identity migration, no payload rewrite, no `config.json`
`user_id` change.

---

## 1. Architecture

```text
        ┌──────────────────────────────────────────────────────────────┐
        │ VS Code Copilot Chat / Copilot CLI / Claude Code / Codex     │
        └───────────────┬──────────────────────────┬───────────────────┘
                        │ hooks                    │ MCP tools/call
                        ▼                          ▼
        ┌───────────────────────────┐   ┌──────────────────────────────┐
        │ dispatcher.py             │   │ conversation_mcp.py          │
        │  session-start            │   │  memory_add  ───────────┐    │
        │  user-prompt              │   │  memory_search          │    │
        │  stop ──► record_stop     │   │  memory_sources         │    │
        │        ──► archive_sync   │   │  conversation_*         │    │
        │  session-end ─► archive   │   └──────────┬──────────────┘    │
        │  flush ──► handoff        │              │                   │
        └───────────┬───────────────┘              │                   │
                    │                              │                   │
                    ▼                              ▼                   ▼
        ┌───────────────────────────┐   ┌──────────────────┐  ┌──────────────────┐
        │ archive_sync.py (new)     │   │ session_context  │  │ local_swap       │
        │  append new bytes         │   │  (new)           │  │  mem0.add        │
        │  upsert session row       │   │  env/_meta/      │  │  mem0.search     │
        │  FTS re-index             │   │  evidence/manual  │  └──────────────────┘
        │  NO LLM, NO Qdrant        │   └──────────────────┘
        └───────────┬───────────────┘              │
                    │                              │
                    ▼                              ▼
        ┌───────────────────────────┐   ┌──────────────────────────────┐
        │ archive/<m>/<sid>/        │   │ provenance.db                │
        │  events.jsonl + meta.json │   │  sessions (EXTRACTION cursor)│
        │  (ARCHIVE cursor)         │   │  memories (links)            │
        └───────────────────────────┘   └──────────────────────────────┘
```

Two cursors, deliberately:

| Cursor | Owner | Meaning | Moves when |
|---|---|---|---|
| archive `meta.json:cursor` | `ArchiveStore` | bytes copied to the archive | `archive_sync` appends |
| `provenance.db sessions.cursor` | capture | bytes already extracted into Mem0 | extraction succeeds |

The archive may be **ahead** of extraction. Nothing may derive one from the
other.

---

## 2. `adapter/mem0_adapter/session_context.py` (new)

```python
@dataclass(frozen=True)
class SessionRef:
    session_id: str
    source: str        # "env" | "meta" | "hook" | "manual"
    matched_on: str    # "cwd" | "recency" | "none"
    confidence: str    # "high" | "low"
    ambiguous: bool
    workspace_path: str | None
    repo_root: str | None
    created: bool = False   # True when ensure_session inserted the row

META_SESSION_KEYS = ("session_id", "x-copilot-session-id", "x-codex-session-id")

def resolve_active_session(cfg, *, cwd=None, meta=None, store=None,
                           env=None, now=None) -> SessionRef
def manual_session_id(now=None, *, prefix=None) -> str
def ensure_session(registry, cfg, ref, *, repo=None, workspace_path=None) -> dict
```

### 2.1 Resolution order

1. **Env override** — `MEM0_SESSION_ID` (also accept `MEM0_CODE_SESSION_ID`).
   Blank, whitespace, `*`, `**` are ignored. `source="env"`, `confidence="high"`.
2. **Request `_meta`** — the first non-empty string among `META_SESSION_KEYS`
   at the top level of `params["_meta"]`, or inside
   `params["_meta"]["x-codex-turn-metadata"]`. `source="meta"`. This is
   best-effort; VS Code currently sends none (V-PI-04).
3. **Evidence store** — see §2.2. `source="hook"`.
4. **Manual** — `manual-YYYYMMDD` from the local date.
   `source="manual"`, `matched_on="none"`, `confidence="low"`,
   `workspace_path=cwd`.

### 2.2 Evidence query

Open `EvidenceStore(Path(cfg.data_dir) / "evidence.sqlite3")` when `store` is
not injected. Never raise: any SQLite/OS error degrades to manual.

```sql
SELECT e.session_id, e.kind, e.created_at, s.root
FROM events e
LEFT JOIN session_scopes s ON s.session_id = e.session_id
WHERE e.kind IN ('user_prompt', 'session_start')
ORDER BY e.created_at DESC, e.id DESC
LIMIT 100
```

Python post-processing:

1. Keep the first (newest) row per `session_id`.
2. Drop rows older than `now - memory_session_window_seconds`.
3. Normalize `cwd` and `root` with `os.path.normcase(os.path.normpath(...))`.
   A session matches when `cwd == root` or `cwd.startswith(root + os.sep)`.
4. If there are cwd matches: choose the newest. If a **second** distinct
   session also matches and its newest event is within
   `memory_ambiguity_seconds`, set `ambiguous=True` and `confidence="low"`;
   otherwise `confidence="high"`, `matched_on="cwd"`.
5. If there are no cwd matches: choose the newest surviving session,
   `matched_on="recency"`, `confidence="low"`.
6. If nothing survives: manual.

Rationale: a cwd match is the only signal that ties the MCP call to a specific
chat. Recency alone is a fallback, and it is labelled as such so a wrong
attribution is visible in the `memory_add` response.

### 2.3 `ensure_session`

For a `hook` ref the row usually already exists (the sync created it), but it
may not. For `manual`/`meta` it may not. Insert a minimal row when missing:

```python
{
  "origin": "live",                    # sessions.origin CHECK allows live|backfill
  "source_agent": cfg.source_agent,
  "host": cfg.host or "unknown",
  "parser": "manual" if ref.source == "manual" else parser_from_context,
  "parser_version": "1",
  "workspace_path": workspace_path,
  "project_id": getattr(repo, "project_id", None),
  "repo_root": getattr(repo, "root", None),
  "git_remote": getattr(repo, "identity", None),
  "branch": getattr(repo, "branch", None),
  "session_start": iso_now(),
  "title": f"Manual memory notes {YYYY-MM-DD}" if ref.source == "manual" else None,
}
```

`origin` is **not** extended to a new value: `sessions.origin` has
`CHECK(origin IN ('live','backfill'))` and rebuilding the table is out of scope.
Manual sessions are identified by `parser="manual"`, which the reopen contract
maps to `reopen_kind="none"` with `reopen_reason="manual-session"`.

---

## 3. `adapter/mem0_adapter/archive_sync.py` (new)

```python
def sync_archive_and_index(cfg, *, session_id, hook_input=None, store=None,
                           registry=None, repo=None, force_index=False) -> dict
```

Returns:

```json
{
  "status": "ok|disabled|no-transcript|rotated|error",
  "session_id": "…",
  "archive_path": "…|null",
  "appended_bytes": 0,
  "archived_bytes": 0,
  "content_hash": "…|null",
  "indexed": false,
  "skipped_reason": null,
  "parser": "copilot-events",
  "reason": null
}
```

### 3.1 Steps

1. **Disabled?** `cfg.archive_sync_enabled` false or `cfg.archive.enabled`
   false → `status="disabled"`.
2. **Resolve transcript** — `capture.resolve_transcript(cfg, session_id,
   hook_input)` (prefers the recorded row path, then R-TRA-01, then the payload
   `transcript_path`). `None` → `status="no-transcript"` (not an error: a
   folderless or already-deleted transcript is legitimate).
3. **Registry** — injected or `open_registry(cfg)`; close only if we opened it.
4. **Ensure row** — `get_session(machine, session_id)`; when missing, upsert
   with `origin="live"`, `source_agent`, `host`, `parser`, `parser_version`,
   `workspace_path`, `project_id`, `session_start` from the hook payload
   (`sessionId`, `cwd`, `session_start`/`startTime`) or defaults.
   `parser` selection order: existing row → `hook_input["_capture_context"]
   ["parser"]` → `cfg.source_agent` mapping (`vscode-copilot` →
   `copilot-events`) → `"copilot-events"`.
5. **Sizes** — `size = transcript.stat().st_size`; `cursor = ArchiveStore.cursor(
   session_id)` (new helper returning `int(meta.get("cursor") or 0)`).
   - `size < cursor` → `status="rotated"`; append nothing (rotation is handled
     by capture's existing reset logic; V-PI-05).
   - `size == cursor` and not `force_index` → `status="ok"`, `appended_bytes=0`,
     `indexed=False`; done.
6. **Append** — `ArchiveStore.append(session_id, transcript, cursor, size,
   meta={origin, parser, parser_version, format, provenance_quality,
   workspace_path, project_id, session_start})`. An `error` result →
   `status="error"` with the reason.
7. **Session row** — `registry.set_archive_path(machine, session_id,
   arc.archive_path(session_id))`; re-read the row for indexing.
8. **Index** — skip when the archived size exceeds `archive_sync_index_max_bytes`
   (`indexed=False`, `skipped_reason="size-cap"`). Otherwise
   `archive_index.index_archive(cfg, session_id, machine, Path(archive_dir),
   row)` (it replaces that session's FTS row, so repeat calls are idempotent).
   Index failures are logged; `status` stays `ok` with `indexed=False`.
9. **No LLM, no Qdrant.** Test asserts this by patching `local_swap.memory` to
   raise.

### 3.2 Why the archive cursor, not the provenance cursor

`capture.capture_session` currently calls:

```python
arc.append(session_id, transcript, cursor, parsed.new_offset, meta=…)
```

where `cursor` is the **provenance** cursor. Once the stop hook has already
archived those bytes, the flush would append them a second time. Change capture
step 4 to call this module instead:

```python
from mem0_adapter import archive_sync
sync = archive_sync.sync_archive_and_index(
    cfg, session_id=session_id, hook_input=hook_input, store=store,
    registry=registry, repo=repo, force_index=True,
)
```

`capture_session` keeps:
- parsing from the **provenance** cursor (`parser.parse(parse_target, cursor)`),
- `registry.advance_cursor(...)` only after extraction,
- compaction-checkpoint copies,
- the message-only path (`write_messages`) for Codex.

`archived_bytes` and `content_hash` come from the sync result. When
`appended_bytes == 0` because the archive is already ahead, the result still
carries the current archive size and hash (read from `meta.json`).

### 3.3 ArchiveStore additions

```python
def cursor(self, session_id: str) -> int:
    return int(self._load_meta(session_id).get("cursor") or 0)

def archived_size(self, session_id: str) -> int:
    return int(self._load_meta(session_id).get("bytes") or 0)
```

Also extend `_archive_exists` semantics in reopen: an archive directory counts
when it contains `events.jsonl` **or** `messages.jsonl` **or** either `.gz`
variant (Codex message-only).

---

## 4. `memory_add` (`conversation_mcp.py`)

### 4.1 Tool definition

```json
{
  "name": "memory_add",
  "description": "Save a durable fact. The server records the active session, host, and workspace automatically; do not pass a user id. Use this instead of any other memory server.",
  "inputSchema": {
    "type": "object",
    "properties": {
      "content": {"type": "string", "minLength": 1, "maxLength": 20000},
      "category": {"type": "string",
        "enum": ["project_knowledge", "decisions_and_constraints", "workflows",
                 "problems_and_fixes", "results"]},
      "cwd": {"type": "string", "description": "Client workspace; used only to match the active session."}
    },
    "required": ["content"],
    "additionalProperties": false
  },
  "annotations": {"readOnlyHint": false, "idempotentHint": false, "openWorldHint": false}
}
```

### 4.2 Implementation

```python
def call_memory_add(ctx, arguments, params=None):
    from mem0_adapter import archive_sync, capture, llm_provider, local_swap, reopen, session_context

    args = _as_object(arguments)
    _reject_unknown(args, {"content", "category", "cwd"})
    content = _require_str(args, "content")[:20000]
    category = _optional_str(args, "category")
    if category is not None and category not in CATEGORIES:
        raise ToolInputError("Unknown memory category.")
    cwd = _optional_str(args, "cwd") or _meta_workspace(params)

    ref = session_context.resolve_active_session(ctx.cfg, cwd=cwd, meta=params)
    repo = ctx.repo_for(cwd) if cwd else None
    row = session_context.ensure_session(ctx.registry, ctx.cfg, ref, repo=repo,
                                        workspace_path=cwd)

    sync = {"status": "skipped", "indexed": False}
    if ref.source != "manual":
        sync = archive_sync.sync_archive_and_index(
            ctx.cfg, session_id=ref.session_id, hook_input={"cwd": cwd},
            registry=ctx.registry, repo=repo,
        )

    quality = ("manual" if ref.source == "manual"
               else "full" if sync.get("status") == "ok"
               else "metadata-only")

    metadata = {
        "source_agent": ctx.cfg.source_agent,
        "host": ctx.cfg.host or "unknown",
        "session_id": ref.session_id,
        "workspace_path": cwd or row.get("workspace_path"),
        "project_id": getattr(repo, "project_id", None),
        "repo_root": getattr(repo, "root", None),
        "git_remote": getattr(repo, "identity", None),
        "branch": getattr(repo, "branch", None),
        "session_start": row.get("session_start") or utc_now(),
        "origin": "live",
        "machine": ctx.cfg.machine_id,
        "capture_version": capture.CAPTURE_VERSION,
        "provenance_quality": quality,
        "memory_source": "memory_add",
    }
    if category:
        metadata["categories"] = [category]
    metadata = capture.strip_identity_keys(metadata)

    messages = [{"role": "user", "content": content}]
    messages = llm_provider.redact_before_egress(messages, ctx.cfg)

    try:
        res = local_swap.memory(ctx.cfg).add(
            messages, user_id=ctx.cfg.user_id, run_id=ref.session_id,
            metadata=metadata, infer=True,
        )
    except Exception as exc:
        return _add_failure(exc, ctx, ref, quality, sync)

    ids = [r.get("id") for r in (res or {}).get("results", []) if r.get("id")]
    for mid in ids:
        try:
            ctx.registry.link_memory(mid, ctx.cfg.machine_id, ref.session_id)
        except Exception:
            pass

    status = reopen.status_for(metadata, ctx.registry)
    return {
        "status": "ok",
        "memory_ids": ids,
        "session_id": ref.session_id,
        "session_source": ref.source,
        "session_match": {"matched_on": ref.matched_on,
                          "confidence": ref.confidence,
                          "ambiguous": ref.ambiguous},
        "provenance_quality": quality,
        "archive_path": sync.get("archive_path"),
        "reopen": status,
    }
```

`_add_failure` returns `{"status": "error", "retryable": True, "reason": str(exc),
"session_id": …, "session_source": …, "provenance_quality": …, "reopen": …}` and
never raises.

**Ordering matters:** resolve → ensure row → sync → redact → `mem.add` → link.
The archive exists even if the LLM is down, so `conversation_search` and
`conversation_list` still work.

**Linking on UPDATE events:** `link_memory` deliberately does not overwrite
`session_id` on conflict (S710), so an update to an older memory keeps its
original provenance.

### 4.3 Dispatch

```python
def _dispatch(ctx, name, arguments, params=None):
    ...
    if name == "memory_add":
        return call_memory_add(ctx, arguments, params)
```

`handle_request` already passes `params` for `memory_search`; do the same for
`memory_add`.

---

## 5. `reopen.py` — host-accurate contract

```python
UI_STEPS_VSCODE = (
    "In VS Code, open Copilot Chat, open the Chat view menu and choose "
    "\"Show Chats\", then select \"{title}\" ({date}). The rendered transcript "
    "is at {markdown}."
)
STOP_INSTRUCTION = (
    "Stop: no session provenance exists for this memory. Tell the user it "
    "cannot be reopened. Do not probe VS Code, .copilot, or workspaceStorage "
    "paths; nothing there can be used to reopen it."
)
```

`status_for(meta, registry=None)` returns every field in SPEC §4.2.

Decision table:

| host | session row | archive exists | verified command | `reopen_kind` | `reopen_command` | `terminal_cli_resume` | `ui_steps` |
|---|---|---|---|---|---|---|---|
| `vscode` | yes | yes | n/a | `archive` | `null` | `copilot --resume …` | yes |
| `vscode` | yes | no | n/a | `none` | `null` | `copilot --resume …` | yes (no archive) |
| `vscode` | no | no | n/a | `none` | `null` | `null` | no |
| `copilot-cli` | yes | any | yes | `terminal-cli` | `copilot --resume …` | `null` | no |
| `claude-code` | yes | yes | no | `archive` | `null` | `null` | no |
| `claude-code` | yes | no | yes (V-03) | `terminal-cli` | `claude --resume …` | `null` | no |
| `codex` | yes | yes | no | `archive` | `null` | `null` | no |
| any | yes (`parser="manual"`) | no | — | `none` | `null` | `null` | no |
| any | no | no | — | `none` | `null` | `null` | no |

Rules:
- `reopenable = reopen_kind != "none"`.
- `actionable = reopenable`.
- `agent_instruction = STOP_INSTRUCTION` when not actionable; else `null`.
- `title` and `reopen_reason` always present.
- Never construct an `agent-host-session://` URI.
- `_archive_exists` accepts `events.jsonl`/`messages.jsonl` (+ `.gz`).

### 5.1 `format_recall`

Entry line gains the title when the producer attached one:

```text
• <text>
  [session 2ad09bbf… · 2026-12-03 · vscode · …\proj · project projX · "retry policy"]
```

Footer:

| Condition | Footer |
|---|---|
| `reopen_kind == "terminal-cli"` and command | `Reopen a source chat: <command>` |
| `archive_path` | `Open the archived source: <path>` |
| `reopen_kind == "none"` and a session id | `Source chat cannot be reopened from this record (<reason>). Tell the user; do not probe VS Code or .copilot storage.` |
| no session id | no footer |

Guard: if the recorded `host == "vscode"`, ignore a legacy `reopen_command`
field from metadata (older payloads) and prefer `reopen_kind`/`archive_path`.
This is the single line that prevents a stale `copilot --resume` from
reappearing.

---

## 6. `conversation_mcp.py` — recall and provenance

### 6.1 `_memory_row`

Add: `title`, `reopen_kind`, `actionable`, `agent_instruction`, `ui_steps`,
`terminal_cli_resume`, `terminal_cli_only`. Keep `reopen_command` (CLI hosts).
`title`/`ui_steps` come from `status_for`, which already has the session row.
No extra query for title.

### 6.2 `memory_sources`

```python
row = ctx.registry.session_for_memory(memory_id)
if row is None:
    tombstone -> raise (unchanged)
    dup_flagged -> raise (unchanged)
    payload = local_swap.payload_for_memory(ctx.cfg, memory_id)
    if payload and payload.get("session_id"):
        return {"status": "ok", "memory_id": memory_id,
                "provenance_quality": "metadata-only",
                "source": "payload", **reopen.status_for(payload, ctx.registry)}
    return {"status": "no-provenance", "memory_id": memory_id,
            "reopen_kind": "none", "reopenable": False, "actionable": False,
            "agent_instruction": reopen.STOP_INSTRUCTION,
            "message": f"No provenance for memory {memory_id!r}."}
# registry hit: existing fields + status_for fields (now including title/reopen_kind)
```

`local_swap.payload_for_memory` (new):

```python
def payload_for_memory(cfg, memory_id) -> dict | None:
    try:
        item = memory(cfg).get(memory_id)
    except Exception:
        return None
    if not item:
        return None
    meta = dict(item.get("metadata") or {})
    meta.setdefault("id", memory_id)
    return meta
```

V-PI-06: if `Memory.get` is unavailable in mem0 2.2.1, fall back to a Qdrant
REST scroll by id.

### 6.3 `conversation_open`

`viewer.render_archive` already returns `markdown_path`, `session_id`,
`workspace`, `session_start`, `resume_command`. Add `title` from the row.
`call_conversation_open` then augments:

```python
status = reopen.status_for({"host": row_host, "session_id": session_id,
                            "machine": row_machine, "archive_path": markdown_path},
                           ctx.registry)
return {**res, "title": row_title,
        "ui_steps": status["ui_steps"],
        "terminal_cli_only": status["terminal_cli_only"],
        "terminal_cli_resume": status["terminal_cli_resume"],
        "resume_command": status["reopen_command"],   # CLI hosts only
        "open_hint": f"code -r \"{res['markdown_path']}\""}
```

Not-found keeps its error (never a fake path).

---

## 7. Installer and surface (`install.py`, `scripts/install.ps1`)

### 7.1 MCP config resolution (G-5)

```python
MCP_CANDIDATES = {
    "vscode": (".copilot/mcp-config.json", "Code/User/mcp.json"),
    "copilot-cli": (".copilot/mcp-config.json",),
}

@dataclass
class MCPResolution:
    harness: str
    candidates: list[Path]      # every path that exists
    effective: list[Path]       # candidates that already contain our server
    reason: str                 # "existing-server" | "existing-file" | "default"

def resolve_mcp_configs(harness, *, home, appdata, server_name="mem0-companion",
                        exists=None) -> MCPResolution
```

Order: `effective` = existing files that contain `server_name`; if empty, all
existing candidates; if empty, the harness default. The install report prints
`effective_mcp_files`. Every `effective` file is written.

### 7.2 Surface policy

```python
LOCAL_CRUD_ALLOWLIST = ["list_memories", "update_memory", "delete_memory"]

def apply_memory_surface(path, server_entry, *, disable_local="allowlist",
                         keep_local=False, backup=True) -> dict
```

- `keep_local=True` → only register `mem0-companion`.
- `disable_local="allowlist"` (default) → if `mem0-local` exists, set its
  `tools` to `LOCAL_CRUD_ALLOWLIST`; leave every other key and every other
  server untouched; idempotent.
- `disable_local="remove"` → back up the file (`<path>.bak-<UTC>`) and remove the
  `mem0-local` entry only.

`uninstall` removes the `mem0-companion` entry and, **only when** `mem0-local`'s
`tools` exactly equals `LOCAL_CRUD_ALLOWLIST` (i.e. we wrote it), restores
`["*"]`. It never deletes `mem0-local` and never restores a removal (the backup
is named in the uninstall report instead).

Return shapes used by the tests:

```python
# apply_memory_surface
{"status": "added" | "updated" | "unchanged",
 "path": str(path),
 "disabled_local": "allowlisted" | "removed" | "absent" | "kept",
 "backups": [str(path)]}          # remove mode only; [] otherwise

# restore_memory_surface
{"status": "restored" | "absent",
 "path": str(path),
 "restored_local_tools": True | False}
```

`resolve_mcp_configs` returns the dataclass in §7.1; `effective` is ordered by
candidate priority and never contains a path that does not exist.

`scripts/install.ps1` additions:

```powershell
-SingleSurface allowlist|remove|keep   # default: allowlist
```

### 7.3 Instructions

- Update this repo's `.github/copilot-instructions.md` to reference
  `mem0-companion` tools only.
- Ship `docs/templates/copilot-instructions-memory.md` so an operator can paste
  the same guidance into any workspace. The installer does **not** overwrite a
  user's workspace instructions.
- `recall.prompt.md` does not exist in this repo; do not invent it.

---

## 8. Dispatcher and hook coverage

### 8.1 `dispatcher.run`

`stop`:

```python
if action == "stop":
    repo, sid = hook_runner.default_record_stop(store, payload)
    _sync_archive_guarded(cfg, store, payload, repo, sid)      # NEW
    autoschedule.schedule_after_stop(cfg, store, payload, repo, sid)
    return None
```

`session-end`:

```python
if reason == "session-end":
    repo, sid = hook_runner.default_record_stop(store, payload)
    _sync_archive_guarded(cfg, store, payload, repo, sid)      # NEW
handoff.enqueue(...)
```

`_sync_archive_guarded` swallows every exception into `_log_failure` so a hook
still exits 0.

Order: record → archive/index → schedule. The archive must exist even when
scheduling or the LLM fails.

### 8.2 Coverage

`install.COVERAGE_EVENTS`:

- `medium`: add `("sessionEnd", "session-end", 6)`.
- `agentStop` timeout 3 → 6 in `minimum`, `medium`, `full`.
- `preCompact` unchanged.
- Claude `CLAUDE_EVENTS`: `Stop` and `SessionEnd` timeouts 3 → 6;
  `CLAUDE_COVERAGE["medium"]` already contains `SessionEnd`.

Changing coverage requires re-rendering the hooks file (installer is
idempotent; `-Force` not needed when the marker matches).

---

## 9. Config (`config.py`)

| Key | Default | Validation |
|---|---|---|
| `memory_session_window_seconds` | `900` | int ≥ 60 |
| `memory_ambiguity_seconds` | `5` | int ≥ 0 |
| `memory_manual_session_prefix` | `"manual-"` | non-empty string |
| `archive_sync_enabled` | `true` | bool |
| `archive_sync_index_max_bytes` | `33554432` | int ≥ 0 |

Add to `DEFAULTS`; env overrides follow the existing `MEM0_CODE_*` /
`PLUGIN_OPTION_*` mechanism. No change to `user_id`, `search_scope`, or
`search_scope_source`.

---

## 10. Phase B — companion CRUD

| Tool | Implementation | Notes |
|---|---|---|
| `memory_list` | `local_swap.memory(cfg).get_all(user_id=cfg.user_id, limit=n)` (V-PI-08) | Attach provenance/reopen per row via `status_for`. |
| `memory_update` | `mem.update(memory_id, data=redacted_text)` (V-PI-08) | Preserve metadata; `link_memory` keeps the original session. |
| `memory_delete` | `mem.delete(memory_id)` then `registry.tombstone(memory_id, reason="memory_delete")` | `memory_sources` then raises the tombstone error. |

All three reject a `user_id` argument; all three are registered only on
`mem0-companion`. After they ship, `-SingleSurface remove` becomes the default.

---

## 11. File map

| File | Change | Phase |
|---|---|---|
| `adapter/mem0_adapter/session_context.py` | **new** — `SessionRef`, resolver, manual session, `ensure_session` | A |
| `adapter/mem0_adapter/archive_sync.py` | **new** — `sync_archive_and_index` | A |
| `adapter/mem0_adapter/archive.py` | `cursor()` / `archived_size()` helpers | A |
| `adapter/mem0_adapter/capture.py` | step 4 delegates to `archive_sync`; keep extraction + checkpoints | A |
| `adapter/mem0_adapter/conversation_mcp.py` | `memory_add`; `_memory_row` fields; `memory_sources` payload fallback + `no-provenance`; `conversation_open` augment; `_dispatch` passes `params` | A |
| `adapter/mem0_adapter/reopen.py` | `reopen_kind`, `ui_steps`, `terminal_cli_*`, `actionable`, `agent_instruction`, `title`, manual handling, archive variants | A |
| `adapter/mem0_adapter/recall.py` | title in entry; host-accurate footer; legacy `reopen_command` guard | A |
| `adapter/mem0_adapter/local_swap.py` | `payload_for_memory` | A |
| `adapter/mem0_adapter/dispatcher.py` | sync on `stop` and `session-end` | A |
| `adapter/mem0_adapter/install.py` | MCP resolution, surface policy, coverage/timeouts | A |
| `scripts/install.ps1` | `-SingleSurface` | A |
| `.github/copilot-instructions.md`, `docs/templates/copilot-instructions-memory.md` | companion-only guidance | A |
| `adapter/mem0_adapter/config.py` | five new keys | A |
| CRUD tools in `conversation_mcp.py` | Phase B | B |

---

## 12. Implementation order (red → green)

### Phase A

1. Add the red tests (already present in the repo from this change):
   `tests/unit/test_session_context.py`, `test_archive_sync.py`,
   `test_memory_add.py`, `test_reopen_contract.py`, `test_mcp_surface.py`.
2. `session_context.py` → green TC-PI-01…09.
3. `archive.py` helpers + `archive_sync.py` + `capture.py` integration →
   TC-PI-10…19.
4. `conversation_mcp.call_memory_add` + `local_swap.payload_for_memory` →
   TC-PI-20…29.
5. `reopen.py` + `recall.py` + `memory_sources` + `conversation_open` →
   TC-PI-30…39.
6. `install.py` resolution/surface + inline CRUD allowlist + docs →
   TC-PI-40…46.
7. Run the host checklist (`tests/acceptance/PROVENANCE-HOST-CHECKLIST.md`).
8. Update `PROGRESS.md`; commit.

### Phase B

1. Add `tests/unit/test_memory_crud.py`.
2. Implement `memory_list/update/delete`, then flip
   `-SingleSurface` default to `remove`.

---

## 13. Operator runbook

### 13.1 Upgrade an installed machine

```text
1. Install the new code. Do NOT run the identity migration.
2. Run the installer with -SingleSurface allowlist (default).
3. Confirm the install report lists the effective MCP file(s). On this machine
   that is %USERPROFILE%\.copilot\mcp-config.json.
4. Restart VS Code / Copilot CLI so hooks and MCP reload.
5. In a folderless chat, ask the agent to save a unique nonce fact with
   memory_add. Confirm the response has a real session_id and
   provenance_quality=full|metadata-only (never "absent").
6. Immediately call conversation_search for the nonce. It must return the
   session within seconds, before any LLM flush.
7. Call memory_sources with the returned memory_id. Expect the session id,
   title, host, workspace, and reopen_kind=archive for VS Code.
8. Start a new chat in another workspace and recall the nonce. Confirm the
   recall footer shows the archive path and NOT "copilot --resume".
9. In a memory-free chat, ask to save another nonce. Confirm the manual-session
   fallback is reported and the tool says reopen_kind=none with the stop text.
10. Confirm the agent does not probe .copilot/session-state or
    workspaceStorage after a no-provenance response.
```

### 13.2 Rollback

```text
1. Restore the backed-up MCP file(s) named in the install report.
2. Uninstall the companion entry (or restore the backup wholesale).
3. No memory data was rewritten; nothing else to roll back.
```

---

## 14. Risks and mitigations

| Risk | Mitigation |
|---|---|
| Stop-time sync is too slow for huge transcripts | Size cap + `indexed=false`; append is incremental; hook timeout 6 s; measure in the host checklist |
| Double-appending archive bytes | Archive cursor is the only append driver (D-PI-05, TC-PI-11/15) |
| Wrong session attributed to a memory | cwd match preferred, `session_match` reported, env override available; ambiguity flagged |
| `mem0-local` allowlist ignored by the host | Remove mode + CRUD warning; host checklist step |
| MCP file resolution still wrong on another machine | Manager writes **all** existing candidates and reports them; checklist verifies |
| Manual sessions pollute the session list | `parser="manual"`, title "Manual memory notes", `reopen_kind=none`; excluded from reopen claims |
| Legacy payloads still print `copilot --resume` | `format_recall` ignores `reopen_command` when host=vscode (TC-PI-33) |
| `memory_add` duplicates an existing memory | Existing dedupe knob; `memory_source` metadata makes manual adds identifiable; no automatic merge |
| Index cost on long sessions | Skip when no new bytes; size cap; re-index is per-session only |
| Agent still retries after a stop response | `actionable=false` + explicit instruction; TC-PI-31/36; host checklist step 10 |

---

## 15. Definition of done

- `mem0-companion` is the only server that can create/search memories; the
  install report names the effective MCP file(s).
- Every companion write has a session row and a memory link; `memory_sources`
  answers without an error.
- `conversation_search` and `conversation_list` return a short chat within
  seconds of `agentStop`.
- `capture_session` after the stop-time sync neither duplicates archive bytes
  nor skips turns.
- VS Code recalls report `reopen_kind=archive` with UI steps and never print
  `copilot --resume`.
- A no-provenance memory returns a stop instruction and the agent does not
  probe storage.
- TC-PI-01…46 green; the existing suite stays green; `sync_core --check` green.
- No identity migration was run and `config.json` `user_id` is unchanged.
