# Universal Memory — Requirements Specification

| | |
|---|---|
| **Status** | Revision 3 after the 2026-12-12 design reviews — Phase 0 scope fix is independent of the optional identity migration |
| **Owner** | Frank (single user, local-only) |
| **Implementation repo** | `C:\git\mem0-companion` |
| **Companion design** | [UNIVERSAL-MEMORY-DESIGN.md](./UNIVERSAL-MEMORY-DESIGN.md) |
| **Supersedes** | [SPEC.md](./SPEC.md) §3.2, §6 (`user_id` / `search_scope`), ADR-009 scoping; [DESIGN.md](./DESIGN.md) §5.4, §6.2, §12.1, §14 scoping |
| **Migration** | Optional Phase 2 — see §9; Phase 0 does not require it |
| **Superseded by** | [PROVENANCE-INTEGRITY-SPEC.md](./PROVENANCE-INTEGRITY-SPEC.md) for the write surface (`memory_add`), the reopen contract, and the MCP registration (2026-12-13) |

---

## 1. Purpose

The product is a **single-user universal memory system** for coding agents:

- **Save anywhere.** Any supported harness (VS Code Copilot, Copilot CLI, Claude Code, Codex) may produce facts.
- **Recall anywhere.** Any supported harness, in any workspace, on any later session, may recall those facts with no per-workspace configuration.
- **Provenance survives recall.** Every recalled fact must identify the source chat session, the harness, and the workspace (when available), and must provide a way to reopen the source conversation.
- **Project/workspace is context, not a read gate.** It may influence ranking and optional narrowing, but it must never make a memory invisible by default.

This is a change of read policy, not a re-capture. The companion already writes every captured fact under a personal `user_id` with project/workspace as metadata; the existing design then hides those facts behind a default `project_id` (or `app_id`) filter. Phase 0 removes that gate without rewriting any records. Official-plugin records may be agent-only (`agent_id`/`app_id`, no `user_id`); if the optional Phase 2 identity migration is approved, it adds the canonical identity to the approved records only. Phase 0 does not depend on it.

---

> **Revision 3 — 2026-12-12, after both reviews.** The scope fix and the
> identity migration are separate. Phase 0 changes **read eligibility only**:
> default `scope=global`, configured `user_id`, no payload rewrite, no config
> `user_id` rewrite. `repo`/`dir` narrow by `project_id` only; reopen evidence
> is Phase 1. Identity unification to `default` is an optional Phase 2. See
> [UNIVERSAL-MEMORY-REVIEW-RESPONSE.md](./UNIVERSAL-MEMORY-REVIEW-RESPONSE.md)
> and [DESIGN-REVIEWS-2026-12-12.md](./DESIGN-REVIEWS-2026-12-12.md).

## 2. Decisions (normative)

| ID | Decision | Rationale |
|---|---|---|
| **D-01r** | **Phase 0 changes scope only.** The default search scope is **`global`**; it uses the configured `user_id` (today: OS username) and omits the project/workspace filter. No memory rewrite, no identity migration, no config `user_id` rewrite. | A workspace may rank and explain a memory, but must not determine eligibility. The published `mine` path already has these semantics. |
| **D-02r** | `repo` and `dir` remain **opt-in narrowing**. They are never the default. An explicit `repo`/`dir` setting is preserved, not replaced. | Precision remains available without imposing it. |
| **D-03r** | `mine` is kept as a **deprecated alias of `global`**. | Backward compatibility; the single-user model makes them identical. |
| **D-04r** | The configured `user_id` remains the write/read identity until the user approves identity unification. | No ownership is assumed; no originally absent `user_id` is invented. |
| **D-05r** | Identity unification to `default` is **Phase 2, optional**. It is not a prerequisite for cross-workspace recall. | The review correctly separates eligibility from identity. |
| **D-06r** | If unification is run: approved records only, backup first, exact IDs verified, rollback proven on a **copy**, and `config.json` changed **last**. | The migration must be reversible and must not adopt records without evidence. |
| **D-07r** | Capture provenance travels with the **queued job** (`capture_context`: harness, source_agent, host, parser, transcript reference, repo snapshot). The worker must not re-derive it from a config reload. | Retries must keep the right source harness/parser/transcript. |
| **D-08r** | Recall and reopening are **separate promises**. Recall output uses the **recorded** source harness; reopen is offered only with a verified command or an existing archive. | A shared-pool memory may have no archive or registry entry. |
| **D-09r** | Copilot ships first. Claude Code and Codex follow with actual-host acceptance tests and a capability matrix (automatic capture / MCP recall / backfill only / reopen). | Hosts are not interchangeable; fake-payload tests are not enough. |
| **D-10r** | `MEM0_USER_ID` remains the future multi-user override; Phase 0 does not require it and the installer does not silently change it. | Future-proofing without coupling it to the scope fix. |

> **Process note:** the existing [KICKOFF.md](./KICKOFF.md) says "Do not re-open decisions" for ADR-001…012. This document is a **new user decision** (2026-12-12) that supersedes ADR-009's scoping clause. It is an ADR-013-class change, not an edit to the old decision.

---

## 3. Scope model

### 3.1 Identity

- **Phase 0 uses the configured `user_id`** (today: OS username; `MEM0_USER_ID` may override for future multi-user testing). No memory rewrite and no config `user_id` rewrite are part of Phase 0.
- The canonical `user_id="default"` is an **optional Phase 2** identity, not a prerequisite for cross-workspace recall.
- Server-side enforcement: no MCP tool, hook payload, or model output may choose a different `user_id`.
- Writes: every `add()` uses `user_id=cfg.user_id`.
- Reads: every default search uses `{"user_id": cfg.user_id}` and nothing else.

`user_id` is a **payload field / Mem0 entity key**, not a separate database. All facts live in the same Qdrant collection; the current configured id is simply the one key every write and read uses. Mem0 OSS requires at least one entity filter on `search`, so a single-pool search is expressed as `{"user_id": cfg.user_id}`. In Phase 0 it is not a multi-tenant boundary and not an ownership claim.

### 3.2 Search scopes

`USER_ID` below means the configured `cfg.user_id` (Phase 0: OS username; the optional Phase 2 target is `default`).

| Scope | Filter sent to Mem0 | Default? | Notes |
|---|---|---|---|
| `global` | `{"user_id": USER_ID}` | **Yes** | Universal recall. No project, dir, or run filter. |
| `mine` | same as `global` | No | Deprecated alias. Accepted to avoid breaking old configs. |
| `repo` | `{"AND": [{"user_id": USER_ID}, {"project_id": P}]}` (only when `P` is non-empty) | No | Opt-in narrowing to the current project's `project_id`. Do **not** add `app_id`/`agent_id` here: `app_id` can collide across Git hosts with the same owner/name. |
| `dir` | `repo` filter plus `{"dirs": {"contains": D}}` | No | Falls back to `repo` if the directory is empty, then to `global` if the repo is unknown. |

Rules:

1. `run_id` is **only** added when the caller explicitly requests it. Auto-recall never sends one. Omitting `run_id` returns memories from every session.
2. `category` remains an optional client-side filter on `metadata.categories`.
3. The filter shape is the **mem0 OSS** shape: top-level keys, `AND`/`OR`/`NOT`, no `{"metadata": {...}}` nesting. (The old DESIGN §5.4 pseudocode used the wrong shape; the code is authoritative.)
4. If `repo`/`dir` cannot resolve a project, the request degrades to `global` and logs one warning. It must never return an empty result because a workspace is not a git repository.
5. Wildcard identities (`"*"`) are rejected as before.
6. An empty or wildcard configured identity is an error, not a fallback to `default`. Hook/MCP callers must never invent an identity.
7. `repo`/`dir` use `project_id` only. `app_id`/`agent_id` remain provenance/metadata, not narrowing keys; this avoids matching a different repository with the same owner/name on another Git host.

### 3.3 What project/workspace may still do

- **Ranking:** same-project memories receive the existing project component (`0.10` weight). Cross-project memories are returned but ranked below an otherwise equal same-project memory.
- **Narrowing:** only when `scope=repo`/`dir` is explicitly requested.
- **Provenance:** always recorded and always surfaced.

---

## 4. Functional requirements

### 4.1 Save — universal writes

| ID | Requirement |
|---|---|
| FR-SAVE-01 | Every live capture writes `user_id = cfg.user_id` (the configured identity; `default` only after the optional Phase 2 unification). |
| FR-SAVE-02 | Capture writes provenance metadata on every fact: `source_agent`, `host`, `session_id`, `workspace_path`, `project_id`, `repo_root`, `git_remote`, `branch`, `git_sha`, `session_start`, `origin`, `machine`, `event_range`, `dirs`. |
| FR-SAVE-03 | Capture does **not** write `agent_id` or `app_id` for new companion records. Legacy `agent_id`/`app_id` values are preserved if a migration is run. |
| FR-SAVE-04 | `run_id` is written as the harness session id (provenance), but it is not a read scope unless requested. |
| FR-SAVE-05 | The MCP `memory_add` tool (SHOULD, optional) writes `user_id=cfg.user_id` and stamps `source_agent`, `host`, and `session_id` when the harness provides them. It must not accept a model-chosen `user_id`. |

### 4.2 Recall — universal reads

| ID | Requirement |
|---|---|
| FR-REC-01 | Auto-recall on the first prompt uses `scope=global` by default. |
| FR-REC-02 | On-demand trigger-phrase recall uses `scope=global` by default. |
| FR-REC-03 | A fact captured in workspace A is returned from workspace B with no config change. |
| FR-REC-04 | A fact captured in harness A is returned from harness B with no config change, once both harnesses are in scope (Phases 3–5). |
| FR-REC-05 | `repo`/`dir` narrowing is available in the MCP tool and in the config, but is never the default. |
| FR-REC-06 | The recall path degrades silently to an empty result on stack/LLM failure and never blocks a chat. |
| FR-REC-07 | The recall path never imports the full `mem0` package on the cold path (existing constraint). |

### 4.3 Provenance & reopen

| ID | Requirement |
|---|---|
| FR-PRV-01 | Every memory record keeps the provenance fields from FR-SAVE-02. |
| FR-PRV-02 | Recall output includes the short session id, the session date, the **recorded source harness**, the workspace (tail or full), and the project. |
| FR-PRV-03 | The footer uses the **recorded source harness**, never the harness doing the recall. It includes a resume command only when that command is verified for the recorded host **and the specific session is known**; otherwise it says the source cannot be reopened from this record. **Superseded in part:** for `host="vscode"` the footer shows the archive path, never `copilot --resume` (see PROVENANCE-INTEGRITY-SPEC PI-5). |
| FR-PRV-04 | `memory_sources` returns: `memory_id`, `session_id`, `machine`, `origin`, `source_agent`, `source_harness`, `title`, `workspace`, `project`, `repo_root`, `branch`, `archive_path`, `session_start`, `session_end`, `event_range`, `provenance_quality`, `reopenable`, `reopen_command`, `reopen_reason`, `sync_state`. |
| FR-PRV-05 | An archive path is offered only when the **specific file exists**; a resume command only when the recorded host is verified **and the specific session is in the registry/archive**. Never fabricate a UUID, archive path, or command. |
| FR-PRV-06 | Migration changes **eligibility only**. It does not create an archive or provenance registry entry; a migrated record may be recallable and not reopenable. |
| FR-PRV-07 | Recall formatting must **not** substitute the current `cfg.host` for a missing recorded host. Missing means `unknown` and `reopenable=false` (unless an archive exists). |

### 4.4 Harnesses

| ID | Requirement |
|---|---|
| FR-HAR-01 | **Phase 0 is Copilot-only.** VS Code Copilot and Copilot CLI keep the current dispatcher/hook file and get the scope fix first, verified in the actual installed hosts. |
| FR-HAR-02 | Claude Code is supported in Phase 3: `SessionStart`, `UserPromptSubmit`, `Stop`, `PreCompact`, `SessionEnd` hooks; transcript parsing from the hook's `transcript_path`; `hookSpecificOutput.additionalContext` recall form. |
| FR-HAR-03 | Codex is supported in Phase 4. The native hooks expose a nullable `transcript_path`: use it when present; when absent, capture is explicitly **message-only** (user prompts + `last_assistant_message`). Do not depend on `transcript_messages`. |
| FR-HAR-04 | A **capability matrix** is published and tested: automatic capture, MCP recall, backfill only, and reopen guarantee per host. Hosts are not interchangeable. |
| FR-HAR-05 | Harness identity is stamped in `source_agent`/`host`; cross-host recall is claimed only after the actual-host acceptance tests in §10. |
| FR-HAR-06 | The installer is idempotent, backs up foreign files, writes only managed blocks/entries, and uninstalls exactly what it wrote. It does not silently change `user_id`. |
| FR-HAR-07 | The queued capture job carries the source harness, parser, transcript reference, and repo snapshot; retries use that context, not a reloaded config decision. |
| FR-HAR-08 | The existing `--harness vscode-copilot` flag remains valid and resolves to the `vscode` profile. |

### 4.5 MCP surface

| Tool | Requirement |
|---|---|
| `memory_search` | **New.** `query` required; `top_k` 1–20 (default 5); `scope` `global`/`repo`/`dir`/`mine` (default `global`); `category?`; `run_id?`; `cwd?`. No `user_id` argument. Returns facts with **recorded-source** provenance and reopen status. |
| `memory_add` | **SUPERSEDED 2026-12-13 — now mandatory.** See [PROVENANCE-INTEGRITY-SPEC.md](./PROVENANCE-INTEGRITY-SPEC.md) PI-1.1/PI-2: `content` required; the server resolves the active session from evidence and writes provenance. The old "optional, provenance from the environment" wording is void because a stdio MCP server has no per-chat environment. |
| `memory_sources` | Existing; extend with `source_harness`, `provenance_quality`, `reopenable`, `reopen_command`, `reopen_reason`. |
| `conversation_search` | Existing; add `machine?` (default: all machines in the local registry) and return reopen status. |
| `conversation_open` | Existing; return a command only for the **recorded** source harness and only when verified; otherwise return the archive path or `null`. |
| `conversation_list` | Existing; add `machine?` (default: all machines). |

MCP narrowing rules: read `_meta` from the request `params`, never from tool arguments. Use the client-provided workspace for `repo`/`dir`; never fall back to the server's `os.getcwd()`. Redact returned memory text at the MCP boundary, as the current hook does.

> **2026-12-13 — superseded in part.** `mem0-companion` must be the only agent-facing memory surface; the "keep `mem0-local` for CRUD" assumption is replaced by an explicit CRUD tool allowlist and later companion CRUD. See [PROVENANCE-INTEGRITY-SPEC.md](./PROVENANCE-INTEGRITY-SPEC.md) PI-1 and PI-6.

### 4.6 Migration (optional Phase 2)

| ID | Requirement |
|---|---|
| FR-MIG-01 | Migration is **optional**. It is not a prerequisite for the Phase 0 scope fix. |
| FR-MIG-02 | It migrates **only approved records**. The approval list is reviewed by the user and recorded in an inventory file. |
| FR-MIG-03 | Every record requires **explicit user approval** in the inventory. Machine id, session id, and workspace are evidence shown to the user, not a substitute for approval. |
| FR-MIG-04 | It backs up the Qdrant snapshot, `provenance.db`, `config.json`, and `archive-index.db` before any write. |
| FR-MIG-05 | It preserves original identity fields (`migrated_from`), point IDs, vectors, `data`, and timestamps. It never re-embeds or deletes. |
| FR-MIG-06 | It is idempotent; records already at the target identity are skipped. |
| FR-MIG-07 | It verifies exact point IDs and `points_count`, and one approved agent-only record becomes visible to the target identity. |
| FR-MIG-08 | Rollback is proven on a **copy** of the collection before apply; the real rollback restores the original identity and restores or removes `migrated_from` according to its original presence. |
| FR-MIG-09 | `config.json` is changed **last**, after the data is verified, with a backup. The installer does not silently change `user_id`. |
| FR-MIG-10 | It skips test scopes (`smoke-test-*`, `test-*`, `install-check`, `alex`, `conc`) unless explicitly included. |
| FR-MIG-11 | It never creates an archive or provenance registry entry; reopen status is unchanged by migration. |
| FR-MIG-12 | It takes the point ID from the Qdrant scroll record, never `payload.id`; rollback restores a pre-existing `migrated_from` and touches only points that actually changed. |

### 4.7 Capture context (worker source of truth)

| ID | Requirement |
|---|---|
| FR-CTX-01 | `handoff.enqueue` persists a `capture_context` object: `harness`, `source_agent`, `host`, `parser`, `transcript_path`, `transcript_format`, `repo_snapshot`. |
| FR-CTX-02 | `flush_worker` reads `capture_context` from the handoff and passes it to `checkpoint_session`/`local_flush_session`. |
| FR-CTX-03 | `local_flush_session` applies `capture_context` to the capture (`source_agent`, `host`, parser, repo) instead of re-deriving those from a reloaded config. |
| FR-CTX-04 | A retry preserves the same `capture_context`; a changed config or cwd must not change the source harness/parser/transcript. |
| FR-CTX-05 | If `transcript_path` is absent (Codex), `capture_context` records `provenance_quality="message-only"` and the archive contains only the normalized messages; the system must not claim a full transcript. |

---

## 5. Non-functional requirements

| ID | Requirement |
|---|---|
| NFR-01 | Local-only: no cloud Mem0, no telemetry, no non-loopback host. Existing TC-NET-* audits remain. |
| NFR-02 | Recall latency budgets unchanged: cold ≤ 1.5 s, bridge ≤ 500 ms, capture enqueue ≤ 100 ms. |
| NFR-03 | A universal default must not increase `top_k`; the same 5 memories are returned, just from a wider candidate pool. |
| NFR-04 | The optional identity migration must be lossless, reversible, and proven on a copy before touching the real collection; no re-embedding. |
| NFR-05 | All identity decisions are server-side; a model cannot widen or narrow the identity. |
| NFR-06 | Every new behavior is covered by a TC-UNI/TC-CTX/TC-REOPEN/TC-MIG/TC-HAR test that fails on the old behavior. |
| NFR-07 | Cross-host support is claimed only after actual-installed-host acceptance tests, not fake payloads alone. |
| NFR-08 | Reopen status must be evidence-based: a command/archive is offered only when it is verified to exist. |

---

## 6. Data model

### 6.1 Memory payload (new writes)

```jsonc
{
  "data": "Fact text",
  "hash": "…",
  "created_at": "…",
  "updated_at": "…",
  "user_id": "<cfg.user_id; today the OS username; 'default' only after optional Phase 2>",
  "run_id": "<session-id>",
  "text_lemmatized": "…",
  "attributed_to": "user|assistant",
  // provenance metadata (top-level, mem0 OSS flattens caller metadata):
  "source_agent": "vscode-copilot|copilot-cli|claude-code|codex|local-harness|import",
  "host": "vscode|copilot-cli|claude-code|codex|unknown",
  "provenance_quality": "full|message-only|none",
  "session_id": "<uuid or null>",
  "workspace_path": "C:\\…",
  "project_id": "…",
  "repo_root": "…",
  "git_remote": "…",
  "branch": "…",
  "git_sha": "…",
  "session_start": "…",
  "origin": "live|backfill",
  "machine": "…",
  "capture_version": "…",
  "parser_version": "…",
  "event_range": [0, 3],
  "dirs": ["", "sub/dir"]
}
```

### 6.2 Legacy records after optional migration

Only if the user approves Phase 2:

- `user_id` becomes `"default"` for the approved records.
- `agent_id` and `app_id` are **preserved** (not deleted) for provenance only; they are not `repo`/`dir` narrowing keys.
- A `migrated_from` object is added:
  ```json
  {"user_id": "frank", "agent_id": "…", "app_id": "…", "migrated_at": "…"}
  ```
- No `data`, vector, point id, or `created_at` is changed.
- The record's `provenance_quality` and reopen status are **unchanged**. Migration cannot create an archive or registry entry.

### 6.3 Identity rules

- `user_id` is the only required read scope; in Phase 0 it is the configured identity.
- `agent_id`/`app_id`/`run_id` are never required for a default read.
- A record outside the approved migration list may keep its original identity and remain recallable under it. A record **inside** the approved list that still lacks the target identity after migration is a migration defect; the verifier must report it.
- A legacy record with no `session_id` is still recalled, but `reopenable=false` and `reopen_reason="no-session-id"`; `memory_sources` returns `reopen_command: null` and `archive_path: null`. Do not fabricate a session link.

---

## 7. Recall output contract

### 7.1 Format

```text
Mem0 recalled memories from earlier work:
• <fact text>
  [session 2ad09bbf… · 2026-12-03 · vscode · …\mem0-companion · project fghxu-mem0-companion-768374ac67]
• <fact text>
  [session 91c2… · 2026-11-28 · claude-code · …\other-repo · project unknown]
…
Reopen a source chat: copilot --resume <full-uuid>
```

- `session` = first 8 hex characters + `…`.
- `date` = `metadata.session_start[:10]` (fallback `created_at[:10]`).
- `host` = the **recorded** `metadata.host`/`source_harness` or `unknown`; never the current harness.
- `workspace` = last two path components of `metadata.workspace_path`, prefixed with `…` when truncated; `unknown` when absent.
- `project` = `metadata.project_id` or `metadata.app_id` or `unknown`.
- Footer: one full resumable UUID + a command **only if the recorded host command is verified**; otherwise say `Source chat cannot be reopened from this record.` Do not emit a fake UUID, archive path, or command.
- `provenance_quality` = `full` | `message-only` | `none`; `reopenable` = boolean; `reopen_reason` explains `no-session-id`, `no-archive`, `unverified-command`, or `partial-archive`.
- Budget: `max_context_chars` (default 4000); the footer is included in the budget.
- No results → print nothing (fast no-op).

### 7.2 Harness resume commands

| Host | Command | Status |
|---|---|---|
| `vscode`, `copilot-cli` | `copilot --resume <id>` | Verified in the existing product |
| `claude-code` | `claude --resume <id>` | **VERIFY** on day 1; no command until verified |
| `codex` | `codex resume <id>` | **VERIFY** on day 1; no command until verified |
| `unknown` | `null` | No command; archive only if an archive entry exists |

An archive path is offered only when a registry/archive entry actually exists. Never claim an unverified deep link or a missing archive.

### 7.3 Reopen recipes (workspace + chat history)

| Harness | If available | Otherwise |
|---|---|---|
| VS Code Copilot | Open `workspace_path` in VS Code → Chat view → History → the session id/title; `conversation_open` Markdown if archived | Say the source cannot be reopened from this record |
| Copilot CLI | Verified `copilot --resume <id>`; archive if present | Say the source cannot be reopened |
| Claude Code | Verified `claude --resume <id>`; archive if present | Say the source cannot be reopened |
| Codex | Verified `codex resume <id>`; archive if present (partial if `message-only`) | Say the source cannot be reopened |
| Imported / unknown | `conversation_open` Markdown only if archived, plus the recorded `workspace_path` | Say the source cannot be reopened |

`memory_sources` returns the full `workspace` and reopen status for the exact memory, so a user can go from a recalled fact to the workspace/archive when that evidence exists.

---

## 8. Harness matrix

| Harness | Hook file / mechanism | Transcript source | Recall injection | MCP registration |
|---|---|---|---|---|
| VS Code Copilot | `~/.copilot/hooks/mem0-adapter.json` (existing) | `~/.copilot/session-state/<id>/events.jsonl` | top-level `additionalContext` | `%APPDATA%\Code\User\mcp.json` (`servers`) |
| Copilot CLI | same hook file | same session store | top-level `additionalContext` | `~/.copilot/mcp-config.json` (`mcpServers`) |
| Claude Code | `~/.claude/settings.json` managed hooks block (VERIFY exact user-level path) | hook `transcript_path` JSONL | `hookSpecificOutput.additionalContext` | `~/.claude.json` user-scope `mcpServers` (or `claude mcp add --scope user`) |
| Codex | plugin bundle `~/.codex/plugins/mem0-companion/` with `plugin.json`, `hooks/hooks.json`, `.mcp.json` (VERIFY exact root) | nullable `transcript_path` when present; otherwise `last_assistant_message` + user prompts (`message-only`) | `hookSpecificOutput.additionalContext` | plugin `.mcp.json` (`mcpServers`) |

All harnesses use the same `dispatcher.py`, the same `local_search_memories`, and the same `mem0-companion` MCP server. Phase 0 ships Copilot only; Claude Code and Codex are later phases.

### 8.1 Capability matrix (not interchangeable)

| Host | Automatic capture | MCP recall | Backfill only | Reopen guarantee |
|---|---|---|---|---|
| VS Code Copilot | yes (hooks) | yes (Phase 1) | no (live) | archive + verified `copilot --resume` |
| Copilot CLI | yes (hooks) | yes (Phase 1) | no (live) | verified `copilot --resume` |
| Claude Code | yes (Phase 3) | yes (Phase 3) | yes (transcript files, VERIFY) | verified `claude --resume` + archive |
| Codex | yes (Phase 4; message-only when no transcript) | yes (Phase 4) | yes (transcript files, VERIFY) | verified `codex resume` + archive; partial archive flagged |
| Imported bundle | no | yes | yes | archive only |

A host is not “supported” just because its transcript can be backfilled. The matrix records exactly which capabilities were tested.

---

## 9. Optional identity migration (Phase 2)

> **This section is not a prerequisite for the Phase 0 scope fix.** Phase 0 ships
> with the configured `user_id` and no data rewrite. Read this section only if
> the user explicitly approves identity unification.

### 9.1 Preconditions

1. Phase 0 has shipped and the Copilot scope fix is verified in the actual hosts.
2. The user has approved a **record list** (inventory) for migration.
3. Capture and recall are paused; VS Code/CLI/Claude Code/Codex are closed or the hook file is disabled.
4. Qdrant is reachable; the collection name is known (default `mem0`).
5. A backup location exists with space for a Qdrant snapshot + `provenance.db` + `config.json` + `archive-index.db`.
6. A copy of the collection is available for apply/rollback rehearsal.

### 9.2 Ownership and approval

- The approval list is mandatory. A record is migratable only if it is explicitly approved in the inventory.
- Machine id, session id, and workspace are **evidence shown to the user**, not a substitute for approval.
- Records outside the approval list are **not** touched. They remain recallable under their existing identity.
- Test scopes (`smoke-test-*`, `test-*`, `install-check`, `alex`, `conc`) are skipped unless explicitly included.

### 9.3 Classification and inventory

| Payload shape | Action |
|---|---|
| `user_id == target` | Skip (already migrated). |
| Approved in the inventory | Set the target identity; record `migrated_from`. |
| `user_id` absent, `agent_id`/`app_id` present, approved | Set the target identity; keep `agent_id`/`app_id`; record `migrated_from`. |
| Not approved in the inventory | Skip and report; evidence is shown to inform approval. |
| Test scope | Skip by default. |
| No `data`/text | Report and skip (not a memory). |

The inventory is a JSON file with `{point_id, old_identity, user_id_present, new_identity, evidence}` for every approved record and a `skipped` list with reasons. `user_id_present` records whether the original payload had a `user_id` at all, so rollback can restore absence exactly.

### 9.4 Apply

- Rehearse apply + rollback on the **copy** first; verify exact point IDs and `points_count`.
- Qdrant `POST /collections/{collection}/points/payload` with a partial payload:
  ```json
  {"payload": {"user_id": "<target>", "migrated_from": {"user_id": "frank", "app_id": "…"}},
   "points": ["<id>", "…"]}
  ```
- Batches of 100–500 points; idempotent; retries on transient errors.
- Never delete or re-embed.
- `config.json` is changed **last**, only after the data is verified, with a backup. The installer never silently changes `user_id`.

### 9.5 Verify

- `points_count` unchanged.
- Count by identity before/after; every approved point has the target identity.
- Pick one approved agent-only record; assert a `{"user_id": "<target>"}` search returns it.
- Assert reopen status is unchanged: migration must not fabricate an archive or registry entry.

### 9.6 Rollback

- Rehearse first on the copy: apply → verify → rollback → verify original,
  including a record whose `user_id` was originally **absent**.
- Real rollback:
  - `user_id_present == true` → `set_payload` the original `user_id`;
  - `user_id_present == false` → `delete_payload` the `user_id` key (do **not**
    write an empty string; that would not restore absence exactly);
  - remove `migrated_from`.
- Restore `config.json` from its backup.
- If the store is corrupted, restore the Qdrant snapshot.
- Rollback is idempotent and was already proven on the copy.

### 9.7 Multiple machines / shared Qdrant

- If each machine has its own Qdrant, run the approved migration per collection.
- If multiple machines share one Qdrant, run the payload migration once; each machine's `config.json` is changed last and separately.
- Archive indexes are per machine; the conversation MCP searches all machines.

---

## 10. Acceptance criteria

### 10.1 Phase 0 — Copilot scope fix (no migration)

1. With no `search_scope` in `config.json`, the effective default is `global`; `user_id` is the configured identity. An existing legacy `"repo"` is preserved unless the operator edits `config.json` manually with a backup. `-UpgradeScope` is a Phase 5 installer convenience, not a Phase 0 dependency.
2. A fact captured in `C:\git\project-a` is recalled from `C:\git\project-b` without editing config and **without migrating any record**.
3. No record is rewritten; no `config.json` `user_id` is changed.
4. An explicit `repo`/`dir` setting is preserved and still narrows.
5. In actual installed hosts:
   - save a unique fact from a **folderless chat**;
   - recall it from a different workspace via first-prompt recall;
   - recall it again via later-trigger recall;
   - repeat in the other direction (save in workspace B, recall in the folderless chat).
6. Phase 0 verifies the exact source memory and session ID in both recall paths (first-prompt and later-trigger). Reopen status fields are not a Phase 0 gate; they are Phase 1.

### 10.2 Phase 1 — Provenance/reopen separation

7. Recall uses the **recorded** source harness; it never substitutes the current harness.
8. `memory_search`/`memory_sources` return `source_harness`, `provenance_quality`, `reopenable`, `reopen_command`, `archive_path`, `reopen_reason`.
9. The queued job carries `capture_context`; a retry keeps the same harness/parser/transcript/repo snapshot.
10. Reopen status is evidence-based: `memory_sources` gives the session id and either a verified command or an existing archive; otherwise it says the source cannot be reopened. A stored path that does not exist is not offered.

### 10.3 Phase 2 — Optional identity migration

11. Only approved records are migrated; every approved point has the target identity.
12. Rollback was proven on a copy; the real rollback restores the original identity, including any pre-existing `migrated_from` value.
13. `config.json` is changed last and backed up; no record was adopted without evidence.
14. Migration does not create an archive or registry entry; reopen status is unchanged.

### 10.4 Phase 3–5 — Harnesses and matrix

15. Claude Code and Codex pass actual-host acceptance in both directions before being called supported.
16. Codex with a null `transcript_path` is reported as `message-only`, not full transcript.
17. The capability matrix is published with automatic capture / MCP recall / backfill only / reopen per host.

### 10.5 Global

18. `scope=mine` behaves exactly like `global` and emits a deprecation warning.
19. All TC-UNI/TC-CTX/TC-REOPEN/TC-MIG/TC-HAR tests pass; the existing suite stays green.
20. No non-loopback network is used.

---

## 11. Test plan (new cases)

### 11.1 Universal scope — TC-UNI-*

| ID | Type | Behavior |
|---|---|---|
| TC-UNI-01 | unit | Defaults are the configured `user_id` (OS username in tests) and `search_scope="global"`; no identity migration is applied. |
| TC-UNI-02 | unit | `global` filter is exactly `{"user_id": cfg.user_id}`. |
| TC-UNI-03 | unit | `mine` filter equals `global`; `mine` is a deprecated alias (a one-line caller warning is optional). |
| TC-UNI-04 | unit | `repo` filter matches `project_id` only, when non-empty; `app_id`/`agent_id` are not added. |
| TC-UNI-05 | unit | `dir` adds `dirs.contains`; empty dir falls back to `repo`; unknown repo falls back to `global`. |
| TC-UNI-06 | integration | Fact in project A is recalled from project B by default **without migration**; same-project fact ranks first. |
| TC-UNI-07 | unit | No `app_id` appears in a `global` filter. |
| TC-UNI-08 | unit | `run_id` is added only when explicitly requested. |
| TC-UNI-09 | unit | Backfilled record with no `project_id` is visible by default. |
| TC-UNI-10 | integration | A record with `agent_id` only and no configured `user_id` is **not** returned by Phase 0 (documented limitation); it is only returned after an approved Phase 2 migration (TC-MIG-07). |
| TC-UNI-11 | unit | An explicit `search_scope="repo"`/`"dir"` setting is preserved, not replaced by the default. |
| TC-UNI-12 | integration | A folderless chat (no workspace/project) captures a fact; the fact is recalled by default with `project=unknown`. |
| TC-UNI-13 | unit | An empty or wildcard configured identity raises; it never falls back to `default`. |
| TC-UNI-14 | unit | `repo`/`dir` filters use `project_id` only; `app_id`/`agent_id` are not narrowing keys. |

### 11.2 Migration (optional Phase 2) — TC-MIG-*

| ID | Type | Behavior |
|---|---|---|
| TC-MIG-01 | unit | Dry-run produces an approval inventory with evidence; records not explicitly approved are skipped. |
| TC-MIG-02 | integration | Apply touches only approved records; preserves `agent_id`/`app_id`/vectors/IDs. |
| TC-MIG-03 | integration | Second apply is a no-op (idempotent). |
| TC-MIG-04 | unit | Test scopes are skipped by default; `--include-test-scopes` includes them. |
| TC-MIG-05 | integration | Apply/rollback is rehearsed on a copy; real rollback restores the original identity, including a record whose `user_id` was originally absent (key deleted, not set empty). |
| TC-MIG-06 | unit | Backup/inventory files are written before any write. |
| TC-MIG-07 | integration | An approved agent-only record becomes visible to the target identity. |
| TC-MIG-08 | fault | Refuses to run while a capture process is active unless `--force`. |
| TC-MIG-09 | unit | `config.json` changes **last**, after verification, with a backup; it is not changed before the data. |
| TC-MIG-10 | unit | The Phase 0 scope fix and TC-UNI-06 pass with migration disabled. |
| TC-MIG-11 | integration | Migration does not create an archive/registry entry; reopen status is unchanged. |
| TC-MIG-12 | unit | The classifier takes the Qdrant point ID from the scroll record, never from `payload.id`. |
| TC-MIG-13 | unit | Rollback restores a pre-existing `migrated_from` value instead of deleting it. |
| TC-MIG-14 | unit | Rollback touches only points that the apply step actually changed. |

### 11.3 Capture context — TC-CTX-*

| ID | Type | Behavior |
|---|---|---|
| TC-CTX-01 | unit | `handoff.enqueue` writes `capture_context` (harness, source_agent, host, parser, transcript_path, repo snapshot). |
| TC-CTX-02 | unit | `flush_worker` passes `capture_context` to `checkpoint_session`. |
| TC-CTX-03 | unit | `local_flush_session` applies `capture_context` even if the reloaded config says otherwise. |
| TC-CTX-04 | fault | A retry preserves the original `capture_context`; a changed config/cwd does not change it. |
| TC-CTX-05 | unit | Codex with a null `transcript_path` records `provenance_quality="message-only"` and writes only normalized messages. |

### 11.4 Reopen separation — TC-REOPEN-*

| ID | Type | Behavior |
|---|---|---|
| TC-REOPEN-01 | unit | Recall uses the recorded source harness, never `cfg.host`. |
| TC-REOPEN-02 | unit | Unknown host with no archive → `reopenable=false`, `reopen_reason="unverified-command"` or `"no-archive"`. |
| TC-REOPEN-03 | unit | Session id present but no archive/registry → `reopenable=false` with `reopen_reason="no-archive"`. |
| TC-REOPEN-04 | unit | Archive exists → `archive_path` offered even when no resume command is verified. |
| TC-REOPEN-05 | unit | Migrated legacy record with no provenance → recallable, `reopenable=false`, no fabricated command. |
| TC-REOPEN-06 | unit | A stored archive path that does not exist is not offered; `reopenable=false` with an explicit reason. |

### 11.5 Actual-host acceptance — TC-ACT-*

These run in the installed host, not with fake payloads; they are manual/gated, not unit tests.

| ID | Type | Behavior |
|---|---|---|
| TC-ACT-01 | acceptance | Save a unique fact from a folderless VS Code chat. |
| TC-ACT-02 | acceptance | Recall it from a different workspace via first-prompt recall. |
| TC-ACT-03 | acceptance | Recall it again via later-trigger recall in a new session. |
| TC-ACT-04 | acceptance | Reopen the source or get an explicit “cannot reopen” with the reason. |
| TC-ACT-05 | acceptance | Repeat the other direction: save in workspace B, recall in the folderless chat. |
| TC-ACT-06 | acceptance | Explicit `repo`/`dir` config still narrows; no migration was required. |
| TC-ACT-07 | acceptance | Both first-prompt and later-trigger recall expose the exact source memory/session ID; reopen fields are deferred to Phase 1. |

Phase 0 gates TC-ACT-01/02/03/05/06/07. TC-ACT-04 is a Phase 1 gate.

### 11.6 Harness — TC-HAR-*

| ID | Type | Behavior |
|---|---|---|
| TC-HAR-01 | unit | Claude Code payloads (PascalCase event names) are sniffed as `local`. |
| TC-HAR-02 | integration | Claude Code transcript → capture → recall round-trip in a scratch identity. |
| TC-HAR-03 | unit | Codex with `transcript_path` parses/archives the transcript; with null it falls back to message-only and **does not** require `transcript_messages`. |
| TC-HAR-04 | unit | Resume command mapping: vscode/copilot-cli → verified `copilot --resume`; claude-code/codex → only after verification; unknown → null. |
| TC-HAR-05 | unit | MCP registration writes the correct file/key per harness and is idempotent. |
| TC-HAR-06 | integration | Archive viewer renders a Claude Code transcript to Markdown. |
| TC-HAR-07 | integration | Archive viewer renders a normalized Codex transcript. |
| TC-HAR-08 | unit | `source_agent`/`host` are stamped per harness and survive recall. |
| TC-HAR-09 | acceptance | Claude Code ↔ VS Code actual-host round-trip before “supported” is claimed. |
| TC-HAR-10 | acceptance | Codex ↔ VS Code actual-host round-trip; message-only quality is surfaced. |
| TC-HAR-11 | unit | The existing `--harness vscode-copilot` flag remains valid and resolves to the `vscode` profile. |

### 11.7 MCP — TC-MCP-*

| ID | Type | Behavior |
|---|---|---|
| TC-MCP-08 | unit | `memory_search` schema has no `user_id`; `scope` default is `global`. |
| TC-MCP-09 | unit | `memory_search` returns provenance + reopen status fields. |
| TC-MCP-10 | unit | `conversation_search`/`list` accept `machine` and default to all machines. |
| TC-MCP-11 | unit | `memory_sources` includes `source_harness`, `provenance_quality`, `reopenable`, `reopen_command`, `archive_path`, `reopen_reason`. |
| TC-MCP-12 | unit | `memory_search` uses the recorded source harness, not the current harness. |
| TC-MCP-13 | unit | `memory_search` reads `_meta` from request params (not tool arguments), uses the client workspace for `repo`/`dir`, never the server cwd, and redacts returned text. |

---

## 12. Rollout phases

| Phase | Deliverable | Gate |
|---|---|---|
| **Phase 0** | Copilot scope fix only: `global` default, configured `user_id`, deprecated `mine`, no migration, no config `user_id` rewrite, explicit `repo`/`dir` preserved. | TC-UNI-01…14; TC-ACT-01/02/03/05/06/07 |
| **Phase 1** | Provenance/reopen separation + `capture_context` worker fix + `memory_search` MCP tool. | TC-CTX-*, TC-REOPEN-*, TC-MCP-08…13, TC-HAR-11; TC-ACT-04 |
| **Phase 2** | Optional identity unification: approval inventory, backup, rollback on a copy, config last. | TC-MIG-01…14 |
| **Phase 3** | Claude Code adapter (hooks + transcript + archive). | TC-HAR-01/02/04/06/08/09 |
| **Phase 4** | Codex adapter (`transcript_path` first; message-only fallback). | TC-HAR-03/05/07/08/10 |
| **Phase 5** | Capability matrix, docs/manual/test-plan, full regression, eval. | Existing gates + new cases |

Phase 0 and Phase 1 may ship together only if the worker-context fix is included; Phase 2 is optional and never blocks Phase 0/1. Phase 3/4 may be parallel once Phase 0/1 are green.

---

## 13. Non-goals

1. Multi-user isolation, per-user access control, or tenant separation. `MEM0_USER_ID` is reserved for a future release.
2. Cloud Mem0 or cross-machine live sync. Bundle import remains the cross-machine path.
3. The "dreaming" consolidation/supersession project.
4. Per-project access control or hard isolation.
5. Automatic merging of duplicate facts across projects beyond the existing dedupe knob.

---

## 14. Open items / VERIFY (day 1)

| ID | Item | Fallback |
|---|---|---|
| V-01 | Exact user-level Claude Code hooks path and whether `~/.claude/settings.json` accepts a managed block. | Write a generated plugin bundle under `~/.claude/plugins/mem0-companion/`. |
| V-02 | Exact Codex plugin root and hook installation path. | Use the official `codex-plugin` bundle shape under the verified root. |
| V-03 | `claude --resume <id>` syntax. | No command; archive only if an archive entry exists. |
| V-04 | `codex resume <id>` syntax. | No command; archive only if an archive entry exists. |
| V-05 | Qdrant snapshot API availability on the installed version. | Fall back to a storage-directory copy with Qdrant stopped. |
| V-06 | Config upgrade marker: how to distinguish a legacy installer-default `"repo"` from an intentional `repo`/`dir`. | Add `search_scope_source` (`default`/`user`); upgrade only unmarked legacy defaults with a backup; preserve `dir`/`mine` and user-marked values. |
| V-07 | Folderless chat behavior: hook `cwd`/workspace and repo identity when there is no folder. | Capture with `project_id=null`, `workspace_path=null`, `identity="local:unknown"`; still recallable. |
| V-08 | Codex `transcript_path` JSONL schema; behavior when null. | If present, parse/archive; if null, message-only capture + `provenance_quality="message-only"`. |
| V-09 | Worker config reload vs handoff context. | Persist `capture_context` in the handoff; worker uses it; add TC-CTX-04. |
| V-10 | Ownership evidence criteria for optional Phase 2. | Require machine id + session id or explicit user approval; skip everything else. |
| V-11 | `mem0-local` coexistence (official plugin writes). | Make `mem0-companion` the canonical search surface; do not run two capture engines; leave `mem0-local` for CRUD only. |
| V-12 | Actual-host acceptance harness. | Manual checklist: TC-ACT-01/02/03/05/06/07 (Phase 0), TC-ACT-04 (Phase 1), TC-HAR-09/10 (Phase 3/4); screenshots/log excerpts, no fake-payload substitute. |

---

## 15. References

- [UNIVERSAL-MEMORY-REVIEW-RESPONSE.md](./UNIVERSAL-MEMORY-REVIEW-RESPONSE.md) — point-by-point response and revision-3 rationale.
- [DESIGN-REVIEWS-2026-12-12.md](./DESIGN-REVIEWS-2026-12-12.md) — the durable transcript of both design reviews.
- [UNIVERSAL-MEMORY-DESIGN.md](./UNIVERSAL-MEMORY-DESIGN.md) — architecture, module changes, algorithm, migration runbook.
- [SPEC.md](./SPEC.md) — historical requirements; §3.2, §6, ADR-009 are superseded by this document.
- [DESIGN.md](./DESIGN.md) — historical design; §5.4, §6.2, §12.1, §14 scoping is superseded by this document and the new design.
- [TEST-PLAN.md](./TEST-PLAN.md) — existing 197 cases; TC-SWP-08 is superseded by TC-UNI-06.
- [User-Manual.md](./User-Manual.md) — user-facing behavior; update in Phase 5.
