# Provenance Integrity — Requirements Specification

| | |
|---|---|
| **Status** | Revision 1 — 2026-12-13, after the post-implementation design-gap analysis |
| **Owner** | Frank (single user, local-only) |
| **Implementation repo** | `C:\git\mem0-companion` |
| **Companion design** | [PROVENANCE-INTEGRITY-DESIGN.md](./PROVENANCE-INTEGRITY-DESIGN.md) |
| **Source analysis** | [20261213-145958-analysis.md](./20261213-145958-analysis.md) |
| **Response / corrections** | [20261213-145958-response.md](./20261213-145958-response.md) |
| **Supersedes** | [UNIVERSAL-MEMORY-SPEC.md](./UNIVERSAL-MEMORY-SPEC.md) FR-SAVE-05 (`memory_add` optional), FR-PRV-03/05 (reopen evidence), FR-MCP §4.5 (surface split), and the default hook-coverage/`vscode` MCP-target assumptions |
| **Migration** | None. This release does not change `user_id`, rewrite payloads, or run the Phase 2 identity migration |

---

## 1. Problem statement

The universal-memory release made **recall** workspace-agnostic, but it did not
make **provenance** a property of every write, and it left two competing memory
servers registered. The result, reproduced on the target PC: a fact saved in one
VS Code chat is recallable in the next chat, but its `memory_id` has no session
row, so it cannot be traced or reopened — and the agent burns minutes probing
VS Code storage instead of stopping.

This document specifies the fix as a self-contained release:
**one memory surface, provenance at write time, archive/index without waiting for
the LLM, and an honest reopen contract.**

### 1.1 Verified evidence

| ID | Observation | Evidence (verified 2026-12-13) |
|---|---|---|
| G-1 | Two memory servers are live and the workspace instructions prefer the one without provenance. `mem0-local` writes straight to Qdrant with no session metadata and no `provenance.db` row. | `%USERPROFILE%\.copilot\mcp-config.json` registers `mem0-local` and `mem0-companion`; `.github/copilot-instructions.md` tells the agent to call `add_memory`/`search_memory`. |
| G-2 | Companion writes have no session binding when invoked as an MCP tool; `memory_add` does not exist. A stdio MCP server is long-lived and receives no per-chat session header, so an env-only `MEM0_SESSION_ID` can never be populated. | `conversation_mcp.py` exposes `conversation_search/open/list`, `memory_search`, `memory_sources`; no `memory_add`. `TOOL_DEFS` has no session input. |
| G-3 | Archive + FTS index wait behind LLM extraction, which waits behind the idle timer. | `install.py` `COVERAGE_EVENTS["medium"]` omits `sessionEnd`; `autoschedule.DEFAULT_IDLE_FLUSH_SECONDS = 300`; `memory_core.CHECKPOINT_EXCHANGES = 5` / `CHECKPOINT_SOURCE_CHARS = 40000`; `capture.capture_session` archives and indexes at step 4 *inside the worker*, before extraction at step 6. |
| G-4 | `host="vscode"` is reported as reopenable with `copilot --resume`, which opens a terminal TUI, not the IDE chat. When provenance is missing, `memory_sources` raises an error, so the agent retries instead of stopping. | `scoping.resume_command()` maps `vscode` → `copilot --resume <id>`; `reopen.VERIFIED_RESUME_HOSTS` includes `vscode`; `viewer.render_archive()` returns `RESUME_HINT`; `conversation_mcp.call_memory_sources()` raises `ToolInputError`. |
| G-5 | The installer's VS Code MCP target is not the file the running host reads. | `install.HARNESS_TARGETS["vscode"]["mcp"] == Code/User/mcp.json`, which contains `{"servers": {}}`, while the live tools come from `.copilot/mcp-config.json`. |

---

## 2. Decisions (normative)

| ID | Decision | Rationale |
|---|---|---|
| **D-PI-01** | `mem0-companion` is the **only agent-facing memory surface**. `mem0-local` must not be able to create or search memories. | A second writer bypasses provenance by construction. Two servers with overlapping tools also make tool choice nondeterministic. |
| **D-PI-02** | Provenance is a **write invariant**, not an optional tool feature. Every companion-written memory carries `session_id`, `host`, `source_agent`, `machine`, `workspace_path`, `origin`, and a `provenance.db` link. | A memory without provenance is a dead end: `memory_sources` cannot answer and the source cannot be reopened. |
| **D-PI-03** | Session correlation is **evidence-based**, in this order: explicit env override → MCP request metadata (if the host provides it) → the evidence store's most recent session matching the client cwd → synthetic `manual-<YYYYMMDD>`. The resolver reports `source`, `matched_on`, and `confidence`. | The MCP process cannot see the chat id, so it must infer from state the hooks already wrote. Silent guessing would mis-attribute memories; reporting the match makes errors visible. |
| **D-PI-04** | Archive copy + FTS indexing are **independent of LLM extraction** and run synchronously on `agentStop`, `sessionEnd`, and `memory_add`. | The archive is the source of truth for both `conversation_search` and reopen; it must not wait minutes for an LLM. |
| **D-PI-05** | The **archive cursor** (`archive/<machine>/<session>/meta.json`) and the **extraction cursor** (`provenance.db sessions.cursor`) are separate. The archive may lead; extraction catches up. | One cursor forces a choice between double-appending bytes or skipping extraction. They measure different things. |
| **D-PI-06** | Recall is **self-contained**: one call returns `memory_id`, `session_id`, `title`, `host`, `workspace`, `project`, and the reopen contract. | The failure mode was a chain of follow-up probes. A single response must be enough to decide what to do next. |
| **D-PI-07** | Reopen is **host-accurate**. VS Code offers the rendered Markdown + UI steps; a terminal resume command is labelled `terminal_cli_only` and is never presented as an IDE reopen. | There is no supported external URI for a VS Code chat session. Pretending otherwise wastes the agent's time. |
| **D-PI-08** | Absence of provenance is a **stop condition**, returned as a normal (non-error) result with `actionable=false` and an explicit `agent_instruction`. | MCP errors invite retries. A successful call with a definitive "stop" is the only way to end the loop. |
| **D-PI-09** | Destructive CRUD may remain on `mem0-local` until the companion provides equivalents, but only via an explicit tool allowlist that excludes `add_memory`/`search_memory`. | Removing the only delete/update path would be a data-loss regression. |
| **D-PI-10** | The installer **resolves and manages the MCP file(s) the host actually reads**, and reports which one it used. | Writing an unused file makes every configuration change a silent no-op (G-5). |
| **D-PI-11** | This release performs **no identity migration, no payload rewrite, and no `config.json` `user_id` change**. | The optional Phase 2 migration remains separate and approval-gated. |
| **D-PI-12** | Every behavior here is covered by unit/integration tests **and** a host checklist; a green unit suite alone is not acceptance. | G-3 and G-4 were invisible to the existing suite because they are host-timing and host-UX properties. |

---

## 3. Requirements

### 3.1 Single memory surface (PI-1)

| ID | Requirement |
|---|---|
| PI-1.1 | `mem0-companion` exposes `memory_add`, `memory_search`, `memory_sources`, `conversation_search`, `conversation_list`, `conversation_open`. `memory_add` is **mandatory** (not optional). |
| PI-1.2 | No companion tool accepts a `user_id`. The server uses `cfg.user_id` for every read and write. |
| PI-1.3 | The installer must prevent `mem0-local` from creating or searching memories. Default: an explicit `tools` allowlist of `["list_memories","update_memory","delete_memory"]`. Fallback when the host ignores the allowlist: remove the server entry, back up the file, and print the missing-CRUD warning. |
| PI-1.4 | The installer must manage **every existing** MCP config candidate (see PI-1.6), so a host reading either file sees the same surface. |
| PI-1.5 | Uninstall removes only the companion entry (and only the allowlist it wrote). It must not re-enable `mem0-local` writes by accident, and must not delete `mem0-local`. |
| PI-1.6 | The effective MCP config is resolved as: (a) every candidate path that exists **and** already contains `mem0-companion` (these are effective), (b) otherwise every candidate that exists, (c) otherwise the harness default. Candidates for VS Code/Copilot on Windows are `%USERPROFILE%\.copilot\mcp-config.json` and `%APPDATA%\Code\User\mcp.json`. |
| PI-1.7 | The shipped workspace instruction snippet and this repo's `.github/copilot-instructions.md` must point only at companion tools. A brief prohibition naming `mem0-local` is allowed; an instruction to call its tools is not. |
| PI-1.8 | `mem0-local` may be removed entirely only after PI-6 ships. |

### 3.2 Session-correlated writes (PI-2)

| ID | Requirement |
|---|---|
| PI-2.1 | `memory_add` resolves a session before writing (D-PI-03) and writes `session_id` into the memory metadata and into `provenance.db` (`upsert_session` + `link_memory` per returned memory id). |
| PI-2.2 | Resolution order: `MEM0_SESSION_ID` env (non-empty, non-wildcard) → MCP request `_meta` session key (allowlist: `session_id`, `x-copilot-session-id`, `x-codex-session-id`) → evidence store → synthetic manual session. |
| PI-2.3 | The evidence-store lookup considers `user_prompt` and `session_start` events within `memory_session_window_seconds` (default 900). A client `cwd` matches a session when it equals or is under `session_scopes.root` (case-insensitive, separators normalized). A cwd match beats a newer non-matching session. |
| PI-2.4 | The resolver returns `SessionRef{session_id, source, matched_on, confidence, workspace_path, repo_root, ambiguous}`. If two different sessions match the same cwd within `ambiguity_seconds` (default 5), `ambiguous=true` and confidence is `low`. |
| PI-2.5 | A manual session id is `manual-YYYYMMDD` (local date). Its registry row uses `origin="live"`, `parser="manual"`, `source_agent=cfg.source_agent`, `host=cfg.host`, `archive_path=null`, `provenance_quality="manual"`. The `sessions.origin` CHECK constraint is not changed. |
| PI-2.6 | `memory_add` redacts secrets before the text reaches the extraction LLM, using the same `redact_before_egress` path as capture. |
| PI-2.7 | When the session is a hooked session and a transcript resolves, `memory_add` runs the archive/index sync (PI-3) **before** calling the LLM, so the source is discoverable even if extraction fails. |
| PI-2.8 | LLM failure returns a structured result (`status="error"`, `retryable=true`, plus session/provenance fields); it must not raise an unhandled MCP error and must not discard the archive. |
| PI-2.9 | The `memory_add` response reports `session_id`, `session_source`, `session_match`, `provenance_quality`, the created `memory_ids`, and the reopen contract for the resolved session. |
| PI-2.10 | `memory_add` writes through the **configured extraction provider** (`llm_provider.memory(cfg)`), so `openai`/`anthropic`/`aws_bedrock` installs work. It must not hard-code the local stack client. |
| PI-2.11 | The `memory_add` tool description and the shipped instruction block tell the agent to pass `cwd` whenever a workspace is open. `cwd` stays optional in the schema (manual saves have none), but a missing `cwd` is the known cause of a `recency`/`low` match. |

### 3.3 Zero-latency archive and index (PI-3)

| ID | Requirement |
|---|---|
| PI-3.1 | A new `sync_archive_and_index` operation appends new transcript bytes to the archive, upserts the session row, and (re)indexes the session for `conversation_search`. It performs **no** LLM or Qdrant call. |
| PI-3.2 | It runs synchronously in the `stop` and `session-end` dispatcher branches, and in `memory_add` (PI-2.7). |
| PI-3.3 | Appends are driven by the **archive meta cursor**, not the provenance cursor (D-PI-05). A second call with no new bytes must append nothing and leave the archive byte-identical. |
| PI-3.4 | `capture_session` must use the same archive path so bytes are never appended twice; extraction continues to use the provenance cursor and must still see every unextracted turn. |
| PI-3.5 | The session row must exist (with `archive_path`) as soon as the sync succeeds, so `conversation_list` and `conversation_search` return the session immediately. |
| PI-3.5a | The sync must also populate the metadata a later `capture_session` would have derived: `title` (first user message, via `capture.derive_title`), `session_start`, `workspace_path`, `host`, and the repo fields when a repo is known. Indexing reuses the same parse. |
| PI-3.5b | `capture_session` must **backfill** missing `title`, `session_start`, `workspace_path`, `host`, `repo_root`, `git_remote`, and `branch` on an existing row. The old `if row is None:` guard is not sufficient once the sync creates the row first. |
| PI-3.6 | Indexing is skipped when no bytes were appended and the index row already exists. Full re-indexing is bounded by `archive_sync_index_max_bytes` (default 33 554 432); above the bound the sync reports `indexed=false` and logs one line instead of blocking the hook. |
| PI-3.7 | Transcript rotation (live size < archive cursor) must not append duplicate bytes. The sync reports `rotated=true` and leaves extraction to the existing rotation logic. |
| PI-3.8 | A sync failure is contained: the hook still exits 0 and the dispatcher records the failure once. |
| PI-3.9 | `medium` hook coverage includes `sessionEnd`, and the `agentStop`/`Stop`/`sessionEnd` hook timeouts are 6 s (they were 3 s). |

### 3.4 Self-contained recall (PI-4)

| ID | Requirement |
|---|---|
| PI-4.1 | Each `memory_search` row includes `memory_id` (and the existing `id` alias), `session_id`, `title`, `host`, `workspace`, `project`, `session_start`, and every reopen field in PI-5. |
| PI-4.2 | The hook recall footer uses the **recorded** host and includes the session title when the registry has one. |
| PI-4.3 | `memory_sources` falls back to the Qdrant payload when the registry has no row, returning `provenance_quality="metadata-only"` when the payload carries session metadata. |
| PI-4.4 | When neither registry nor payload has provenance, `memory_sources` returns a normal result: `{status:"no-provenance", reopen_kind:"none", actionable:false, agent_instruction:...}` plus the requested `memory_id`. Tombstoned and duplicate-marked memories keep their existing error behavior. |
| PI-4.5 | No tool may return a resume command or archive path it has not verified (file exists / session row exists). |
| PI-4.6 | `conversation_open` returns `title`, `markdown_path`, `workspace_path`, `session_id`, `ui_steps`, `terminal_cli_only`, and `terminal_cli_resume` for VS Code; it keeps its not-found error. |

### 3.5 Host-accurate reopen and anti-flail (PI-5)

| ID | Requirement |
|---|---|
| PI-5.1 | The reopen contract has exactly one `reopen_kind`: `"archive"`, `"terminal-cli"`, or `"none"`. |
| PI-5.2 | For `host="vscode"`: `reopen_kind="archive"` when an archive exists; `reopen_command` is `null`; `terminal_cli_resume` is `copilot --resume <id>` with `terminal_cli_only=true`; `ui_steps` describes the Chat view path using the session title. |
| PI-5.3 | For `host="copilot-cli"`: a verified `copilot --resume <id>` is `reopen_kind="terminal-cli"`. |
| PI-5.4 | For `claude-code`/`codex`: the existing verified-only rules apply; the archive alone still yields `reopen_kind="archive"`. |
| PI-5.5 | `reopen_kind="none"` always carries `actionable=false` and an `agent_instruction` that says to stop, tell the user, and not probe VS Code, `.copilot`, or `workspaceStorage` paths. |
| PI-5.6 | The instruction is returned by `memory_search`, `memory_sources`, and the hook footer (short form). |
| PI-5.7 | No tool constructs an `agent-host-session://` URI from a Copilot chat session id. A hint may reference the real session id or title only. |
| PI-5.8 | `memory_sources` never raises for missing provenance; it returns PI-4.4. |

### 3.6 CRUD parity (PI-6, Phase B)

| ID | Requirement |
|---|---|
| PI-6.1 | `memory_list` returns recent memories for `cfg.user_id` with provenance/reopen fields; no `user_id` argument. |
| PI-6.2 | `memory_update` updates text by `memory_id`, preserves metadata, and does not steal the original session link. |
| PI-6.3 | `memory_delete` deletes from Qdrant and writes a tombstone; a later `memory_sources` reports the tombstone error. |
| PI-6.4 | After PI-6 ships, the installer removes `mem0-local` entirely by default. |

---

## 4. Contracts

### 4.1 `memory_add`

```json
{
  "content": "string (required, 1..20000)",
  "category": "project_knowledge|decisions_and_constraints|workflows|problems_and_fixes|results",
  "cwd": "client workspace used for session matching"
}
```

Response (always a normal MCP result):

```json
{
  "status": "ok",
  "memory_ids": ["..."],
  "session_id": "…",
  "session_source": "env|meta|hook|manual",
  "session_match": {"matched_on": "cwd|recency|none", "confidence": "high|low", "ambiguous": false},
  "provenance_quality": "full|metadata-only|manual",
  "archive_path": "…|null",
  "reopen": { "reopen_kind": "archive|terminal-cli|none", "…": "…" }
}
```

On LLM failure: `status="error"`, `retryable=true`, `reason`, plus the same
session/provenance fields.

### 4.2 Reopen contract (all consumers)

| Field | Type | Meaning |
|---|---|---|
| `reopen_kind` | `"archive" \| "terminal-cli" \| "none"` | The one decision a caller needs. |
| `reopenable` | bool | `reopen_kind != "none"` (kept for compatibility). |
| `archive_path` | string \| null | Existing archive directory/file only. |
| `reopen_command` | string \| null | Verified **terminal** command (CLI hosts only). |
| `terminal_cli_resume` | string \| null | A true terminal command even when it cannot reopen an IDE chat. |
| `terminal_cli_only` | bool | `bool(reopen_command or terminal_cli_resume)`: true whenever the payload carries a terminal command, including copilot-cli/claude/codex. |
| `ui_steps` | list[string] | Short UI steps (VS Code); `[]` for CLI hosts and non-reopenable records. Never contains an unrendered placeholder such as `{markdown}` and never depends on a render file existing. |
| `title` | string \| null | Session title from the registry. |
| `reopen_reason` | `no-session-id \| no-archive \| unverified-command \| partial-archive \| manual-session \| null` | Why it cannot reopen. |
| `actionable` | bool | False when the caller must stop. |
| `agent_instruction` | string \| null | Explicit stop text when `actionable=false`. |

### 4.3 Stop instruction (exact text)

```text
Stop: no session provenance exists for this memory. Tell the user it cannot be
reopened. Do not probe VS Code, .copilot, or workspaceStorage paths; nothing
there can be used to reopen it.
```

When a session exists but has no archive/command, use the same sentence with
`reopen_reason` substituted for "no session provenance exists".

### 4.4 Reopen precedence (normative)

1. A manual session (`sessions.parser == "manual"`) is evaluated **first**:
   `reopen_kind="none"`, `reopen_reason="manual-session"`, no command, no
   `terminal_cli_resume`, no `ui_steps`. It must never inherit a host branch.
2. A CLI host with a verified command (`copilot-cli`, and claude-code/codex once
   V-03/V-04 pass) yields `terminal-cli`.
3. Otherwise an existing archive yields `archive`.
4. Otherwise `none`.

`ui_steps` are produced only for `host="vscode"` and only when a session row
exists. They describe the Chat view path and the session title; they must not
mention a render file (that is `conversation_open`'s output).

---

## 5. Config surface

| Key | Default | Meaning |
|---|---|---|
| `memory_session_window_seconds` | `900` | Max age of an evidence-store session considered active. |
| `memory_ambiguity_seconds` | `5` | Two cwd matches within this window make the match ambiguous. |
| `memory_manual_session_prefix` | `"manual-"` | Synthetic session id prefix. |
| `archive_sync_enabled` | `true` | Master switch for PI-3 sync. |
| `archive_sync_index_max_bytes` | `33554432` | Above this archive size, skip full re-index. |

No `user_id`, no `search_scope`, and no `search_scope_source` change.

---

## 6. Acceptance criteria

1. With only `mem0-companion` able to write/search, a fact saved through
   `memory_add` has a `provenance.db` session row and a linked memory id.
2. `memory_sources` for that id returns the session, title, host, workspace, and
   `reopen_kind`.
3. A memory written outside companion capture returns `no-provenance` with
   `actionable=false` and the stop instruction, **not** an MCP error.
4. `conversation_search` finds the transcript of a short (1–2 turn) chat within
   seconds of `agentStop`, not after 300 s.
5. `conversation_list` includes that session immediately after `agentStop`.
6. `capture_session` run after the stop-time sync does not duplicate archive
   bytes, and extraction still processes every turn.
7. `memory_add` inside a VS Code chat without `MEM0_SESSION_ID` attributes the
   memory to the active chat session (cwd match).
8. A memory added with no active evidence session gets a `manual-YYYYMMDD`
   session, `provenance_quality="manual"`, and `reopen_kind="none"`.
9. `memory_search` on a `host="vscode"` memory returns `reopen_kind="archive"`,
   `reopen_command=null`, `terminal_cli_only=true`, and non-empty `ui_steps`.
10. The hook recall footer for a VS Code memory never prints `copilot --resume`.
11. The installer writes the surface into every effective MCP config and
    reports which file(s) it used.
12. Uninstall restores the prior file from backup and removes only the
    companion entry.
13. No identity migration ran; `config.json` `user_id` is unchanged.
14. All TC-PI-* tests pass, including the CRUD cases (TC-PI-50…54), and the
    existing suite stays green. The CRUD module is committed red; the release
    gate is the full TC-PI set, so Phase A is not released on its own.

---

## 7. Test plan (new cases)

| ID | Type | Behavior |
|---|---|---|
| TC-PI-01 | unit | `MEM0_SESSION_ID` wins when non-empty and non-wildcard. |
| TC-PI-02 | unit | Blank/wildcard env values are ignored; resolution continues. |
| TC-PI-03 | unit | Request `_meta` session keys are an accepted source. |
| TC-PI-04 | unit | A cwd under a session root matches with `confidence=high`. |
| TC-PI-05 | unit | A non-matching cwd falls back to the most recent session with `confidence=low`. |
| TC-PI-06 | unit | Sessions older than the window are ignored → manual. |
| TC-PI-07 | unit | Manual session uses `manual-YYYYMMDD`, `origin=live`, `parser=manual`. An injected `now` is used as-is (no UTC/local conversion), so the date is machine-independent. |
| TC-PI-08 | unit | Two same-cwd sessions within the ambiguity window set `ambiguous=true`. |
| TC-PI-09 | unit | A missing evidence DB degrades to manual without raising. |
| TC-PI-10 | unit | Sync appends the full transcript and creates the archive + registry row, including `title`, `session_start`, `workspace_path`, and `host`. |
| TC-PI-10B | unit | `capture_session` on the pre-existing row backfills/preserves that metadata instead of skipping it. |
| TC-PI-11 | unit | A second sync with no new bytes appends nothing (byte-identical archive). |
| TC-PI-12 | unit | An appended transcript syncs only the delta. |
| TC-PI-13 | unit | Sync does not move the provenance `sessions.cursor`. |
| TC-PI-14 | unit | Sync makes no LLM or Qdrant call. |
| TC-PI-15 | unit | `capture_session` after sync does not double-append and still extracts all turns. |
| TC-PI-16 | unit | A missing transcript returns `no-transcript` without raising. |
| TC-PI-17 | unit | A rotated/truncated transcript reports `rotated=true` and appends nothing. |
| TC-PI-18 | unit | An indexing failure leaves the sync successful with `indexed=false`. |
| TC-PI-19 | unit | The sync respects `archive_sync_index_max_bytes`. |
| TC-PI-20 | unit | `memory_add` schema has no `user_id`; `content` is required. |
| TC-PI-21 | unit | `memory_add` writes `session_id` into Qdrant metadata and uses `cfg.user_id`. |
| TC-PI-21B | unit | `memory_add` writes through `llm_provider.memory(cfg)`, not the stack client directly. |
| TC-PI-22 | unit | `memory_add` creates the registry row and links every returned memory id. |
| TC-PI-23 | unit | `memory_add` syncs the archive/index before the LLM call. |
| TC-PI-24 | unit | `memory_add` redacts secrets before the LLM call. |
| TC-PI-25 | unit | Manual fallback is used with no active session and reported as `manual`. |
| TC-PI-26 | unit | An LLM failure returns a structured `retryable` result and keeps the archive. |
| TC-PI-27 | unit | The response carries session source/match and reopen fields. |
| TC-PI-28 | unit | `memory_add` is present in `tools/list`. |
| TC-PI-29 | unit | A cwd-mismatched latest session is not used when a cwd match exists. |
| TC-PI-30 | unit | VS Code + archive → `reopen_kind=archive`, no `reopen_command`, `terminal_cli_only=true`, `ui_steps` is a non-empty list with no `{markdown}` placeholder. |
| TC-PI-31 | unit | Manual session on a VS Code host → `reopen_kind=none`, no command/`terminal_cli_resume`/`ui_steps`, stop instruction present (manual precedence). |
| TC-PI-32 | unit | Copilot CLI + session row → `reopen_kind=terminal-cli`, `reopen_command` present, `terminal_cli_resume` null, `terminal_cli_only=true`. |
| TC-PI-33 | unit | Recall footer for VS Code prints the archive, never `copilot --resume`. |
| TC-PI-34 | unit | Recall footer with no reopen path prints the cannot-reopen line. |
| TC-PI-35 | unit | `memory_sources` falls back to payload metadata on registry miss. |
| TC-PI-36 | unit | `memory_sources` returns `no-provenance` (not an error) when nothing is known. |
| TC-PI-37 | unit | Tombstoned/duplicate memories still raise their specific errors. |
| TC-PI-38 | unit | `conversation_open` returns `title`, `ui_steps`, `terminal_cli_only`, and no fabricated URI. |
| TC-PI-39 | unit | Status fields never contain an `agent-host-session://` URI. |
| TC-PI-40 | unit | The MCP resolver reports both existing candidates and flags the effective one. |
| TC-PI-41 | unit | `disable_mem0_local` applies the CRUD allowlist by default. |
| TC-PI-41B | unit | The same policy works on a file that uses `mcpServers` instead of `servers`. |
| TC-PI-42 | unit | The allowlist mode is idempotent and preserves other servers. |
| TC-PI-43 | unit | Removal mode backs up the file and removes only `mem0-local`. |
| TC-PI-44 | unit | Uninstall removes only the companion entry and does not re-enable `mem0-local` writes. |
| TC-PI-45 | unit | The repo instructions point only at companion tools; any `mem0-local` mention is a prohibition. |
| TC-PI-46 | unit | The resolver reports `reason="default"` and the harness default when no candidate file exists. |
| TC-PI-50 | unit | `memory_list` calls `get_all(filters={"user_id": ...}, top_k=n)` (mem0 2.x shape), returns provenance + `memory_id`/`id`, and has no `user_id` arg. |
| TC-PI-51 | unit | `memory_update` calls `update(id, text=...)` (not the deprecated `data=`) and preserves the original session link. |
| TC-PI-52 | unit | `memory_delete` deletes and tombstones. |
| TC-PI-53 | unit | A tombstoned id then raises the tombstone error from `memory_sources`. |
| TC-PI-54 | unit | CRUD tools appear only in the companion surface. |

---

## 8. Phases

| Phase | Deliverable | Gate |
|---|---|---|
| **A (P0)** | Session context, `memory_add`, zero-latency sync, self-contained recall, host-accurate reopen, MCP surface resolution | TC-PI-01…46; host checklist |
| **B (P0.5, same release)** | `memory_list/update/delete` and the prompt templates; `mem0-local` stays allowlisted | TC-PI-50…54; host checklist |

Phase A and Phase B ship in **one release**: the CRUD tests are committed and
red, so a Phase A-only commit cannot claim a green suite. Internal red→green
commits are fine; the release gate is the full TC-PI set. `mem0-local` remains
allowlisted in this release (removal is a later, separate decision).

> **2026-12-13 — removal default landed.** The host checklist answered V-PI-01 /
> V-PI-09 (PI-ACT-02/03 PASS live: the host honours the `tools` allowlist, and
> companion CRUD `memory_list`/`memory_update`/`memory_delete` is live), so
> `-SingleSurface` now defaults to **`remove`** (TC-PI-47). `allowlist` stays
> available for a transition; `keep` stays debug-only. PI-1.3 and PI-6 #14
> describe the earlier allowlist default and are superseded here.
| **C (P2)** | Reconcile legacy un-provenanced memories (opt-in inventory; no rewrite without approval) | Not required for A/B |

Phase C is explicit about not repeating the Phase 2 migration mistake: inventory
only, no payload writes without approval.

---

## 9. Non-goals

1. Changing `user_id`, running the identity migration, or rewriting payloads.
2. Multi-user isolation.
3. A supported external URI for VS Code chat sessions (it does not exist).
4. Cloud sync or cross-machine live recall.
5. Automatic deletion of `mem0-local` data.

---

## 10. Open items (verify on day 1)

| ID | Item | Fallback |
|---|---|---|
| V-PI-01 | Does the installed host honor an MCP `tools` allowlist? | Remove the `mem0-local` entry and print the CRUD warning. |
| V-PI-02 | Which MCP file does VS Code Copilot read on this machine (G-5)? | Manage every existing candidate. |
| V-PI-03 | Exact VS Code Chat UI path/title for "Show Chats" and a stable shortcut. | Return title + workspace + archive path, mark `ui_steps` as best-effort. |
| V-PI-04 | Does `params["_meta"]` ever carry a session id in VS Code? | Rely on the evidence store (PI-2.3). |
| V-PI-05 | Transcript rotation behavior with a pre-existing archive (duplicate risk). | Report `rotated=true`; do not append. |
| V-PI-06 | `mem0` 2.2.1 `Memory.get(memory_id)` availability for the payload fallback. | Scroll Qdrant REST by id. |
| V-PI-07 | Hook budget for large transcripts (sync cost). | Size cap + `indexed=false`. |
| V-PI-08 | `scripts/uninstall.ps1` must resolve the effective MCP file(s), not only `harness-targets`; verify against a `.copilot/mcp-config.json` install. | Use `resolve_mcp_configs` + `restore_memory_surface`. |
| V-PI-09 | Does the installed host honor the `tools` allowlist on `mem0-local`? (repeated from V-PI-01 for Phase B removal.) | Remove the entry, back up, print the CRUD warning. |

Verified during review (record once, do not re-check): `mem0 2.2.1` exposes
`Memory.get_all(*, filters=None, top_k=20)`, `Memory.update(memory_id, text=...)`
(`data=` is deprecated), `Memory.get(memory_id)` returning
`{id, memory, metadata}`, and `Memory.delete(memory_id)`.
