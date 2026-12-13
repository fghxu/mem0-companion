# Universal Memory — Requirements Specification

| | |
|---|---|
| **Status** | Approved direction — 2026-12-12 (supersedes the scoping clauses of SPEC ADR-009) |
| **Owner** | Frank (single user, local-only) |
| **Implementation repo** | `C:\git\mem0-companion` |
| **Companion design** | [UNIVERSAL-MEMORY-DESIGN.md](./UNIVERSAL-MEMORY-DESIGN.md) |
| **Supersedes** | [SPEC.md](./SPEC.md) §3.2, §6 (`user_id` / `search_scope`), ADR-009 scoping; [DESIGN.md](./DESIGN.md) §5.4, §6.2, §12.1, §14 scoping |
| **Migration** | Required — see §9 and the runbook in the design doc |

---

## 1. Purpose

The product is a **single-user universal memory system** for coding agents:

- **Save anywhere.** Any supported harness (VS Code Copilot, Copilot CLI, Claude Code, Codex) may produce facts.
- **Recall anywhere.** Any supported harness, in any workspace, on any later session, may recall those facts with no per-workspace configuration.
- **Provenance survives recall.** Every recalled fact must identify the source chat session, the harness, and the workspace (when available), and must provide a way to reopen the source conversation.
- **Project/workspace is context, not a read gate.** It may influence ranking and optional narrowing, but it must never make a memory invisible by default.

This is a change of read policy, not a re-capture. The companion already writes every captured fact under a personal `user_id` with project/workspace as metadata; the existing design then hides those facts behind a default `project_id` (or `app_id`) filter. Official-plugin records may be agent-only (`agent_id`/`app_id`, no `user_id`); the migration adds the canonical identity to them. That gate is removed.

---

## 2. Decisions (normative)

| ID | Decision | Rationale |
|---|---|---|
| **D-01** | The canonical memory identity is the fixed string **`default`**. All writes and all reads use `user_id = "default"`. | Single-user product. One identity means one pool. No OS-username dependence, no per-machine drift. |
| **D-02** | The default search scope is **`global`**. Only `{"user_id": "default"}` is sent to Mem0. | A fact saved in workspace A must be recallable from workspace B with zero configuration. |
| **D-03** | `repo` and `dir` remain **opt-in narrowing** values. They are never the default. | Users may still ask "only this project" when they want precision. |
| **D-04** | `mine` is kept as a **deprecated alias of `global`** so existing configs do not fail. | Backward compatibility; the single-user model makes "mine" and "global" identical. |
| **D-05** | `project_id`, `app_id`, `agent_id`, `workspace_path`, `repo_root`, `branch`, `session_id`, `host`, and `source_agent` are **provenance/metadata**. They are never required for a default read. | Provenance and ranking need them; universal recall must not depend on them. |
| **D-06** | A one-time **migration** rewrites legacy payloads to `user_id = "default"`, including records written by the official mem0-oss plugin. | Existing data must remain visible without re-embedding or re-capture. |
| **D-07** | The **`mem0-companion` MCP server** is the canonical memory/recall surface for every harness. It exposes `memory_search` with a server-side identity and no model-chosen `user_id`. | One contract, one behavior, every harness. The external `mem0-local` server may remain for low-level CRUD but is not the canonical recall path. |
| **D-08** | Recall output **must** surface `session_id`, `host`, `workspace` (when available), and a reopen path (harness resume command or archive Markdown). | The user must be able to look back at the original chat. |
| **D-09** | The canonical user id may be overridden by `MEM0_USER_ID` **for future multi-user testing only**. It is unset/`default` in the single-user product. | Future-proofing without changing today's behavior. |

> **Process note:** the existing [KICKOFF.md](./KICKOFF.md) says "Do not re-open decisions" for ADR-001…012. This document is a **new user decision** (2026-12-12) that supersedes ADR-009's scoping clause. It is an ADR-013-class change, not an edit to the old decision.

---

## 3. Scope model

### 3.1 Identity

- Constant: `USER_ID_DEFAULT = "default"`.
- Config key: `user_id` (default `"default"`; `MEM0_USER_ID` may override for future multi-user testing).
- Server-side enforcement: no MCP tool, hook payload, or model output may choose a different `user_id`.
- Writes: every `add()` uses `user_id=cfg.user_id`.
- Reads: every default search uses `{"user_id": cfg.user_id}` and nothing else.

`user_id` is a **payload field / Mem0 entity key**, not a separate database. All facts live in the same Qdrant collection; `user_id="default"` is simply the one key every write and read uses. Mem0 OSS requires at least one entity filter on `search`, so a single-pool search is expressed as `{"user_id": "default"}`. In this release it is not a multi-tenant boundary.

### 3.2 Search scopes

| Scope | Filter sent to Mem0 | Default? | Notes |
|---|---|---|---|
| `global` | `{"user_id": USER_ID}` | **Yes** | Universal recall. No project, dir, or run filter. |
| `mine` | same as `global` | No | Deprecated alias. Accepted to avoid breaking old configs. |
| `repo` | `{"AND": [{"user_id": USER_ID}, {"OR": [{"project_id": P}, {"app_id": A}, {"agent_id": G}]}]}` (only non-empty branches) | No | Opt-in narrowing. Matches companion records (`project_id`) and official-plugin records (`app_id` / `agent_id`). The standard companion `RepoContext` supplies `project_id` and `app_id`; `agent_id` is added only when the context exposes legacy agent ids. |
| `dir` | `repo` filter plus `{"dirs": {"contains": D}}` | No | Falls back to `repo` if the directory is empty, then to `global` if the repo is unknown. |

Rules:

1. `run_id` is **only** added when the caller explicitly requests it. Auto-recall never sends one. Omitting `run_id` returns memories from every session.
2. `category` remains an optional client-side filter on `metadata.categories`.
3. The filter shape is the **mem0 OSS** shape: top-level keys, `AND`/`OR`/`NOT`, no `{"metadata": {...}}` nesting. (The old DESIGN §5.4 pseudocode used the wrong shape; the code is authoritative.)
4. If `repo`/`dir` cannot resolve a project, the request degrades to `global` and logs one warning. It must never return an empty result because a workspace is not a git repository.
5. Wildcard identities (`"*"`) are rejected as before.

### 3.3 What project/workspace may still do

- **Ranking:** same-project memories receive the existing project component (`0.10` weight). Cross-project memories are returned but ranked below an otherwise equal same-project memory.
- **Narrowing:** only when `scope=repo`/`dir` is explicitly requested.
- **Provenance:** always recorded and always surfaced.

---

## 4. Functional requirements

### 4.1 Save — universal writes

| ID | Requirement |
|---|---|
| FR-SAVE-01 | Every live capture writes `user_id = cfg.user_id` (default `default`). |
| FR-SAVE-02 | Capture writes provenance metadata on every fact: `source_agent`, `host`, `session_id`, `workspace_path`, `project_id`, `repo_root`, `git_remote`, `branch`, `git_sha`, `session_start`, `origin`, `machine`, `event_range`, `dirs`. |
| FR-SAVE-03 | Capture does **not** write `agent_id` or `app_id` for new companion records. Legacy `agent_id`/`app_id` values are preserved by migration. |
| FR-SAVE-04 | `run_id` is written as the harness session id (provenance), but it is not a read scope unless requested. |
| FR-SAVE-05 | The MCP `memory_add` tool (SHOULD, phase 2) writes `user_id=default` and stamps `source_agent`, `host`, and `session_id` when the harness provides them. It must not accept a model-chosen `user_id`. |

### 4.2 Recall — universal reads

| ID | Requirement |
|---|---|
| FR-REC-01 | Auto-recall on the first prompt uses `scope=global` by default. |
| FR-REC-02 | On-demand trigger-phrase recall uses `scope=global` by default. |
| FR-REC-03 | A fact captured in workspace A is returned from workspace B with no config change. |
| FR-REC-04 | A fact captured in harness A is returned from harness B with no config change. |
| FR-REC-05 | `repo`/`dir` narrowing is available in the MCP tool and in the config, but is never the default. |
| FR-REC-06 | The recall path degrades silently to an empty result on stack/LLM failure and never blocks a chat. |
| FR-REC-07 | The recall path never imports the full `mem0` package on the cold path (existing constraint). |

### 4.3 Provenance & reopen

| ID | Requirement |
|---|---|
| FR-PRV-01 | Every memory record keeps the provenance fields from FR-SAVE-02. |
| FR-PRV-02 | Recall output includes the short session id, the session date, the harness/host, the workspace (tail or full), and the project. |
| FR-PRV-03 | The footer includes one full resumable session id and a harness-appropriate command: `copilot --resume <id>`, `claude --resume <id>`, `codex resume <id>`, or an archive/MCP fallback when the harness is unknown or the command is unverified. |
| FR-PRV-04 | `memory_sources` returns the full provenance block: `memory_id`, `session_id`, `machine`, `origin`, `source_agent`, `host`, `title`, `workspace`, `project`, `repo_root`, `branch`, `archive_path`, `session_start`, `session_end`, `event_range`, `resume_command`, `sync_state`. |
| FR-PRV-05 | The archive viewer remains the **guaranteed** reopen path; a resume command is best-effort and must never be claimed if unverified. |

### 4.4 Harnesses

| ID | Requirement |
|---|---|
| FR-HAR-01 | VS Code Copilot and Copilot CLI remain supported with the current dispatcher and hook file. |
| FR-HAR-02 | Claude Code is supported: `SessionStart`, `UserPromptSubmit`, `Stop`, `PreCompact`, `SessionEnd` hooks; transcript parsing from the hook's `transcript_path`; `hookSpecificOutput.additionalContext` recall form. |
| FR-HAR-03 | Codex is supported: the same hook events through the Codex plugin bundle; capture uses `transcript_messages` when present, otherwise user prompts + `last_assistant_message`; recall uses `hookSpecificOutput.additionalContext`. |
| FR-HAR-04 | Every harness registers the same `mem0-companion` MCP server and gets the same `memory_search` contract. |
| FR-HAR-05 | Harness identity is stamped in `source_agent`/`host`; a fact captured by any harness is recallable by any other. |
| FR-HAR-06 | The installer is idempotent, backs up foreign files, writes only managed blocks/entries, and uninstalls exactly what it wrote. |

### 4.5 MCP surface

| Tool | Requirement |
|---|---|
| `memory_search` | **New.** `query` required; `top_k` 1–20 (default 5); `scope` `global`/`repo`/`dir`/`mine` (default `global`); `category?`; `run_id?`. No `user_id` argument. Returns facts with provenance and `resume_command`. |
| `memory_add` | **SHOULD, phase 2.** `content` required; server-side `user_id`; optional provenance from the harness environment. |
| `memory_sources` | Existing; extend with `resume_command`. |
| `conversation_search` | Existing; add `machine?` (default: all machines in the local registry) and return `resume_command`. |
| `conversation_open` | Existing; return a harness-appropriate `resume_command` (or `null`). |
| `conversation_list` | Existing; add `machine?` (default: all machines). |

### 4.6 Migration

| ID | Requirement |
|---|---|
| FR-MIG-01 | A migration tool rewrites legacy payloads to `user_id=default` **without re-embedding, deleting, or changing point IDs**. |
| FR-MIG-02 | It handles companion records (`user_id` = OS username/legacy user, `project_id`) and official-plugin records (`user_id`/`agent_id`/`app_id`, possibly no `user_id`). |
| FR-MIG-03 | It skips obvious test scopes (`smoke-test-*`, `test-*`, `install-check`, `alex`, `conc`) by default; an explicit flag can include them. |
| FR-MIG-04 | It is idempotent: a record already at `user_id=default` is skipped. |
| FR-MIG-05 | It produces an inventory file and a Qdrant snapshot/backup before applying; rollback restores the previous identity fields. |
| FR-MIG-06 | It verifies that an agent-only legacy record becomes visible to a `{"user_id": "default"}` search. |
| FR-MIG-07 | It refuses to run while a capture/recall process is active unless `--force`; the runbook requires the adapters to be paused/closed. |
| FR-MIG-08 | It **normalizes `config.json`**: `user_id` becomes `"default"`, `search_scope` becomes `"global"`, with the old file backed up. Existing `MEM0_USER_ID`/`MEM0_CODE_SEARCH_SCOPE` env overrides are reported and must be removed or set to the new values. Without this, an upgraded machine would keep the old `repo`/`frank` values and stay workspace-scoped. |

---

## 5. Non-functional requirements

| ID | Requirement |
|---|---|
| NFR-01 | Local-only: no cloud Mem0, no telemetry, no non-loopback host. Existing TC-NET-* audits remain. |
| NFR-02 | Recall latency budgets unchanged: cold ≤ 1.5 s, bridge ≤ 500 ms, capture enqueue ≤ 100 ms. |
| NFR-03 | A universal default must not increase `top_k`; the same 5 memories are returned, just from a wider candidate pool. |
| NFR-04 | Migration must be lossless and reversible; no re-embedding (vectors and IDs unchanged). |
| NFR-05 | All identity decisions are server-side; a model cannot widen or narrow the identity. |
| NFR-06 | Every new behavior is covered by a TC-UNI/TC-MIG/TC-HAR test that fails on the old behavior. |

---

## 6. Data model

### 6.1 Memory payload (new writes)

```jsonc
{
  "data": "Fact text",
  "hash": "…",
  "created_at": "…",
  "updated_at": "…",
  "user_id": "default",
  "run_id": "<session-id>",
  "text_lemmatized": "…",
  "attributed_to": "user|assistant",
  // provenance metadata (top-level, mem0 OSS flattens caller metadata):
  "source_agent": "vscode-copilot|copilot-cli|claude-code|codex|local-harness|import",
  "host": "vscode|copilot-cli|claude-code|codex|unknown",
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

### 6.2 Legacy records after migration

- `user_id` becomes `"default"`.
- `agent_id` and `app_id` are **preserved** (not deleted) for provenance and optional `repo` narrowing.
- A `migrated_from` object is added:
  ```json
  {"user_id": "frank", "agent_id": "…", "app_id": "…", "migrated_at": "…"}
  ```
- No `data`, vector, point id, or `created_at` is changed.

### 6.3 Identity rules

- `user_id` is the only required read scope.
- `agent_id`/`app_id`/`run_id` are never required for a default read.
- A record with `agent_id` but no `user_id` after migration is a migration defect; the verifier must report it.
- A legacy record with no `session_id` is still recalled, but it has no reopen path; `memory_sources` must return `resume_command: null` and `archive_path: null` and say why. Do not fabricate a session link.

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
- `host` = `metadata.host` or `unknown`.
- `workspace` = last two path components of `metadata.workspace_path`, prefixed with `…` when truncated; `unknown` when absent.
- `project` = `metadata.project_id` or `metadata.app_id` or `unknown`.
- Footer: one full resumable UUID + the harness-appropriate command.
- If the host is unknown or the resume command is unverified: `Open the archive: <markdown_path>` or `Use conversation_open("<session-id>")`.
- Budget: `max_context_chars` (default 4000); the footer is included in the budget.
- No results → print nothing (fast no-op).

### 7.2 Harness resume commands

| Host | Command | Status |
|---|---|---|
| `vscode`, `copilot-cli` | `copilot --resume <id>` | Verified in the existing product |
| `claude-code` | `claude --resume <id>` | **VERIFY** on day 1; fall back to archive if the command is rejected |
| `codex` | `codex resume <id>` | **VERIFY** on day 1; fall back to archive if the command is rejected |
| `unknown` | `null` | Use the archive viewer / `conversation_open` |

The archive Markdown is always the guaranteed path. Never claim an unverified deep link.

### 7.3 Reopen recipes (workspace + chat history)

| Harness | Guaranteed | Best-effort |
|---|---|---|
| VS Code Copilot | Open `workspace_path` in VS Code, then the Chat view → History → the session id/title; `conversation_open` returns the Markdown archive | `copilot --resume <id>` (Copilot CLI path) |
| Copilot CLI | `copilot --resume <id>`; `conversation_open` Markdown | — |
| Claude Code | `claude --resume <id>` (VERIFY); `conversation_open` Markdown | — |
| Codex | `codex resume <id>` (VERIFY); `conversation_open` Markdown | — |
| Imported / unknown | `conversation_open` Markdown + the recorded `workspace_path` | — |

`memory_sources` returns the full `workspace` and `resume_command` for the exact memory, so a user can always go from a recalled fact to the workspace and the archive even when a harness-specific resume command is unavailable.

---

## 8. Harness matrix

| Harness | Hook file / mechanism | Transcript source | Recall injection | MCP registration |
|---|---|---|---|---|
| VS Code Copilot | `~/.copilot/hooks/mem0-adapter.json` (existing) | `~/.copilot/session-state/<id>/events.jsonl` | top-level `additionalContext` | `%APPDATA%\Code\User\mcp.json` (`servers`) |
| Copilot CLI | same hook file | same session store | top-level `additionalContext` | `~/.copilot/mcp-config.json` (`mcpServers`) |
| Claude Code | `~/.claude/settings.json` managed hooks block (VERIFY exact user-level path) | hook `transcript_path` JSONL | `hookSpecificOutput.additionalContext` | `~/.claude.json` user-scope `mcpServers` (or `claude mcp add --scope user`) |
| Codex | plugin bundle `~/.codex/plugins/mem0-companion/` with `plugin.json`, `hooks/hooks.json`, `.mcp.json` (VERIFY exact root) | `transcript_messages` in the hook payload when present; otherwise final message + user prompts | `hookSpecificOutput.additionalContext` | plugin `.mcp.json` (`mcpServers`) |

All harnesses use the same `dispatcher.py`, the same `local_search_memories`, the same `mem0-companion` MCP server, and the same canonical identity.

---

## 9. Migration requirements

### 9.1 Preconditions

1. The new code is installed (writes `user_id=default`).
2. Capture and recall are paused; VS Code/CLI/Claude Code/Codex are closed or the hook file is disabled.
3. Qdrant is reachable; the collection name is known (default `mem0`).
4. A backup location exists with space for a Qdrant snapshot + `provenance.db` + `config.json` + `archive-index.db`.
5. **`config.json` is normalized** to `user_id="default"` and `search_scope="global"`; the old file is backed up as `config.json.pre-universal.bak`. `MEM0_USER_ID` and `MEM0_CODE_SEARCH_SCOPE` must be unset or set to the new values. This step is mandatory: the installer preserves existing config keys, so an upgrade would otherwise keep the old `"frank"`/`"repo"` values.

### 9.2 Classification

| Payload shape | Action |
|---|---|
| `user_id == "default"` | Skip (already migrated). |
| `user_id` in `{OS username, "frank", current MEM0_USER_ID, "default"}` | Set `user_id="default"`; record `migrated_from.user_id`. |
| `user_id` absent, `agent_id` or `app_id` present | Set `user_id="default"`; keep `agent_id`/`app_id`; record `migrated_from`. |
| `user_id` in test scopes (`smoke-test-*`, `test-*`, `install-check`, `alex`, `conc`) | Skip by default; `--include-test-scopes` to include. |
| `user_id` other | Report and skip by default; `--include-user-id <id>` to include. |
| No `data`/text | Report and skip (not a memory). |

### 9.3 Apply

- Qdrant `POST /collections/{collection}/points/payload` with a partial payload:
  ```json
  {"payload": {"user_id": "default", "migrated_from": {"user_id": "frank", "app_id": "…"}},
   "points": ["<id>", "…"]}
  ```
- Batches of 100–500 points; idempotent; retries on transient errors.
- Never delete or re-embed.

### 9.4 Verify

- Count by `user_id` before/after.
- Pick one agent-only legacy point; assert a `{"user_id": "default"}` search returns it.
- Pick one companion point from project A; assert a global search from project B returns it.
- Assert no point lost: `points_count` unchanged.

### 9.5 Rollback

- Read the inventory; `set_payload` the original `user_id`; remove `migrated_from`.
- Restore `config.json` from `config.json.pre-universal.bak` (the old `user_id`/`search_scope`).
- If the store is corrupted, restore the Qdrant snapshot.
- Rollback is idempotent.

### 9.6 Multiple machines / shared Qdrant

- If each machine has its own Qdrant, run the migration once per collection.
- If multiple machines share one Qdrant, run the payload migration once; `default` is global. **Each machine's `config.json` still needs its own normalization** (`user_id="default"`, `search_scope="global"`).
- Archive indexes are per machine; the conversation MCP must search all machines after the change.

---

## 10. Acceptance criteria

1. With no `user_id` or `search_scope` in `config.json`, the effective values are `default` and `global`.
2. A fact captured in `C:\git\project-a` is recalled from `C:\git\project-b` without editing config.
3. A fact captured by VS Code is recalled by Claude Code and Codex, and vice versa.
4. Recall output contains the session id, host, workspace tail, project, and a resume/archive path.
5. `memory_sources` returns the full provenance block and `resume_command`.
6. A legacy `agent_id`-only record is visible after migration.
7. The migration is idempotent and reversible; `points_count` is unchanged.
8. An upgraded machine's `config.json` is normalized to `default`/`global`; the old file is backed up.
9. `repo` and `dir` narrowing still work when explicitly requested.
10. `scope=mine` behaves exactly like `global` and emits a deprecation warning.
11. All TC-UNI/TC-MIG/TC-HAR tests pass; the existing suite stays green.
12. No non-loopback network is used.

---

## 11. Test plan (new cases)

### 11.1 Universal scope — TC-UNI-*

| ID | Type | Behavior |
|---|---|---|
| TC-UNI-01 | unit | Defaults are `user_id="default"`, `search_scope="global"`. |
| TC-UNI-02 | unit | `global` filter is exactly `{"user_id":"default"}`. |
| TC-UNI-03 | unit | `mine` filter equals `global` and emits a deprecation warning. |
| TC-UNI-04 | unit | `repo` filter matches `project_id`, `app_id`, or `agent_id`, only when non-empty. |
| TC-UNI-05 | unit | `dir` adds `dirs.contains`; empty dir falls back to `repo`; unknown repo falls back to `global`. |
| TC-UNI-06 | integration | Fact in project A is recalled from project B by default; same-project fact ranks first. |
| TC-UNI-07 | unit | No `app_id` appears in a `global` filter. |
| TC-UNI-08 | unit | `run_id` is added only when explicitly requested. |
| TC-UNI-09 | unit | Backfilled record with no `project_id` is visible by default. |
| TC-UNI-10 | integration | A record with `agent_id` only and `user_id=default` is returned by a default search. |

### 11.2 Migration — TC-MIG-*

| ID | Type | Behavior |
|---|---|---|
| TC-MIG-01 | unit | Dry-run classifies legacy, agent-only, already-migrated, and test scopes. |
| TC-MIG-02 | integration | Apply sets `user_id=default` and preserves `agent_id`/`app_id`/vectors/IDs. |
| TC-MIG-03 | integration | Second apply is a no-op (idempotent). |
| TC-MIG-04 | unit | Test scopes are skipped by default; `--include-test-scopes` includes them. |
| TC-MIG-05 | integration | Rollback restores the original identity fields. |
| TC-MIG-06 | unit | Backup/inventory files are written before apply. |
| TC-MIG-07 | integration | Agent-only record becomes visible after apply. |
| TC-MIG-08 | fault | Refuses to run while a capture process is active unless `--force`. |
| TC-MIG-09 | unit | `config.json` normalization writes `user_id="default"`/`search_scope="global"`, backs up the old file, and reports env overrides. |

### 11.3 Harness — TC-HAR-*

| ID | Type | Behavior |
|---|---|---|
| TC-HAR-01 | unit | Claude Code payloads (PascalCase event names) are sniffed as `local`. |
| TC-HAR-02 | integration | Claude Code transcript → capture → recall round-trip in a scratch identity. |
| TC-HAR-03 | unit | Codex payload with `transcript_messages` is captured; fallback to final message works. |
| TC-HAR-04 | unit | Resume command mapping: vscode/copilot-cli → `copilot --resume`; claude-code → `claude --resume`; codex → `codex resume`; unknown → null. |
| TC-HAR-05 | unit | MCP registration writes the correct file/key per harness and is idempotent. |
| TC-HAR-06 | integration | Archive viewer renders a Claude Code transcript to Markdown. |
| TC-HAR-07 | integration | Archive viewer renders a normalized Codex transcript. |
| TC-HAR-08 | unit | `source_agent`/`host` are stamped per harness and survive recall. |

### 11.4 MCP — TC-MCP-*

| ID | Type | Behavior |
|---|---|---|
| TC-MCP-08 | unit | `memory_search` schema has no `user_id`; `scope` default is `global`. |
| TC-MCP-09 | unit | `memory_search` returns provenance + `resume_command`. |
| TC-MCP-10 | unit | `conversation_search`/`list` accept `machine` and default to all machines. |
| TC-MCP-11 | unit | `memory_sources` includes `resume_command`. |

---

## 12. Rollout phases

| Phase | Deliverable | Gate |
|---|---|---|
| **P0** | Identity + scope model: `default`/`global`, deprecated `mine`, filter builder, config defaults. | TC-UNI-01…09 |
| **P1** | Migration tool + runbook; verify legacy/official-plugin records. | TC-MIG-*; migration verification on a copy |
| **P2** | Recall provenance + harness-aware resume; `memory_search` MCP tool. | TC-UNI-10, TC-MCP-08…11 |
| **P3** | Claude Code adapter (hooks + transcript + archive viewer). | TC-HAR-01/02/04/06/08 |
| **P4** | Codex adapter (plugin bundle + capture + viewer). | TC-HAR-03/05/07/08 |
| **P5** | Docs/manual/test-plan updates; full regression; eval. | Existing gates + new cases |

P0/P1 may ship together; P3/P4 may be parallel once P0/P2 are green.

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
| V-03 | `claude --resume <id>` syntax. | Footer uses archive Markdown / `conversation_open`. |
| V-04 | `codex resume <id>` syntax. | Footer uses archive Markdown / `conversation_open`. |
| V-05 | Qdrant snapshot API availability on the installed version. | Fall back to a storage-directory copy with Qdrant stopped. |
| V-06 | Whether the vendored `memory_core` patch can safely replace `SEARCH_SCOPES`, `DEFAULT_SEARCH_SCOPE`, and `_search_filters` at import time. | Keep all harness search paths on `local_search_memories`; the vendored `_search_filters` is not called. |
| V-07 | Whether `mem0-local` can be configured with `MEM0_USER_ID=default` without rewriting its project-lane writes. | Make `mem0-companion` the only canonical search surface; leave `mem0-local` for CRUD only. |
| V-08 | Codex transcript file discovery beyond `transcript_messages`. | Phase-1 capture = user prompts + final assistant message; transcript parser is a fast-follow. |

---

## 15. References

- [UNIVERSAL-MEMORY-DESIGN.md](./UNIVERSAL-MEMORY-DESIGN.md) — architecture, module changes, algorithm, migration runbook.
- [SPEC.md](./SPEC.md) — historical requirements; §3.2, §6, ADR-009 are superseded by this document.
- [DESIGN.md](./DESIGN.md) — historical design; §5.4, §6.2, §12.1, §14 scoping is superseded by this document and the new design.
- [TEST-PLAN.md](./TEST-PLAN.md) — existing 197 cases; TC-SWP-08 is superseded by TC-UNI-06.
- [User-Manual.md](./User-Manual.md) — user-facing behavior; update in P5.
