# Response to the Universal Memory design review

**Reviews:** [DESIGN-REVIEWS-2026-12-12.md](./DESIGN-REVIEWS-2026-12-12.md) (source images are local working-tree artifacts)
**Response date:** 2026-12-12
**Status:** accepted; this document is the **revision-3 response** to the
[UNIVERSAL-MEMORY-SPEC.md](./UNIVERSAL-MEMORY-SPEC.md) and
[UNIVERSAL-MEMORY-DESIGN.md](./UNIVERSAL-MEMORY-DESIGN.md) redesign.

> **Revision 3 — latest review (2026-12-12 23:32).** Review 2 is accepted in
> full. The normative changes are:
> - Phase 0 is a scope-only gate. Its acceptance checks the exact source
>   memory/session ID in both recall paths; reopen checks are Phase 1.
>   `-UpgradeScope` is a Phase 5 installer convenience; Phase 0 uses a manual
>   `config.json` edit with a backup.
> - `repo`/`dir` narrow by `project_id` only. `app_id`/`agent_id` stay
>   provenance, not narrowing keys. An empty/wildcard identity is an error,
>   never a fallback to `default`.
> - `--harness vscode-copilot` remains valid. Reopen requires a specific
>   session/archive, not just host support or a stored path.
> - `memory_search` reads `_meta` from request params, uses the client
>   workspace (never the server's cwd) for `repo`/`dir`, and redacts returned
>   text.
> - The migration classifier takes the Qdrant point ID from the scroll record,
>   preserves and restores a pre-existing `migrated_from`, and rolls back only
>   changed points.
> - The review transcript is committed at
>   [DESIGN-REVIEWS-2026-12-12.md](./DESIGN-REVIEWS-2026-12-12.md), so the
>   links no longer depend on untracked images.
> - TDD scaffolds live in `tests/unit/test_scoping.py`, `test_reopen.py`,
>   `test_capture_context.py`, `test_mcp_universal.py`, `test_harnesses.py`,
>   and `test_migrate.py`.

The review is right on all five points. The original proposal coupled two
different changes — a **read-eligibility fix** and an **identity migration** —
and the migration became a prerequisite for the fix. That is unnecessary and
riskier than it needs to be. The redesign below separates them.

---

## 1. Summary of the redesign

| # | Review point | Response |
|---|---|---|
| R-01 | The main decision is right: workspace ranks/explains, never gates recall. `mine` already does this; make it the default without rewriting data or overriding an intentional `repo`/`dir`. | **Accepted.** Revision 3 ships the **scope change first**, using the configured `user_id` (today: OS username) and no project filter. No memory rewrite, no identity migration, no config `user_id` change. |
| R-02 | Don't make migration a prerequisite. It can adopt records without ownership, changes config before verifying, and cannot restore an absent `user_id` exactly. | **Accepted.** Identity unification to `default` is now an **optional Phase 2**, not a prerequisite. It migrates only approved records, backs up first, verifies exact IDs, proves rollback on a **copy**, and changes config last. |
| R-03 | Carry the source harness/parser/transcript into the capture worker; the worker reloads config independently. Codex exposes nullable `transcript_path`, not `transcript_messages`. | **Accepted.** The handoff JSON now carries a `capture_context` (harness, source_agent, host, parser, transcript_path, repo snapshot). The worker and `local_flush_session` use that context, not a reloaded config decision. Codex prefers `transcript_path`; if null, capture is explicitly **message-only**. |
| R-04 | Recall and reopening are separate promises. Use the recorded source harness, not the recall harness. Offer reopen only when verifiable. | **Accepted.** `memory_search`/`memory_sources` return `source_harness`, `provenance_quality`, `reopenable`, `reopen_command`, `archive_path`, and `reopen_reason`. Migration never creates an archive or registry entry; a migrated record can be recallable but not reopenable. |
| R-05 | Ship the Copilot scope change first; test actual installed hosts; list capture/MCP/backfill capabilities. | **Accepted.** Phase 0 is Copilot-only and includes actual-host acceptance tests for the scope fix (folderless chat → other workspace → first-prompt and later-trigger recall, and the reverse). Reopen evidence is a Phase 1 check. A capability matrix is a Phase 5 deliverable and is not replaced by fake-payload tests. |

---

## 2. Revised decisions (supersede the previous spec)

| ID | Revision-3 decision |
|---|---|
| **D-01r** | The first release changes **scope only**: default `scope=global` uses the configured `user_id` and omits the project/workspace filter. The canonical identity is **not** changed in Phase 0. |
| **D-02r** | `repo` and `dir` remain opt-in narrowing by `project_id`/`dirs` only; `app_id`/`agent_id` are provenance. `mine` remains a deprecated alias of `global`. |
| **D-03r** | The configured `user_id` (today: OS username) stays the write/read identity until — and unless — the optional identity unification is approved. |
| **D-04r** | Identity unification to `default` is **Phase 2, optional**. It is not a prerequisite for cross-workspace recall. |
| **D-05r** | Migration is **approved-records-only**, backup-first, exact-ID-verified, rollback-tested on a copy, and config-last. It never creates provenance or archive entries. |
| **D-06r** | Capture provenance is **carried in the queued job** (`capture_context`), not re-derived from the worker's config reload. |
| **D-07r** | Recall and reopening are separate capabilities. A memory can be recallable and not reopenable; the API must say which and why. |
| **D-08r** | Copilot scope change ships first. Claude Code and Codex are later phases, each with actual-host acceptance tests and a capability-matrix entry. |
| **D-09r** | `MEM0_USER_ID` remains the future multi-user override; it is not required for Phase 0 and must not be silently changed by the installer. |

---

## 3. Revised phase plan

### Phase 0 — Copilot scope fix (ship first)

- Add `global` (and keep `mine` as an alias) to the scope model.
- Default `search_scope` to `global`; **do not** change `user_id`, do **not** migrate payloads, do **not** rewrite config `user_id`.
- Use the existing `local_search_memories` path with `filters={"user_id": cfg.user_id}`.
- Preserve explicit `repo`/`dir` settings.
- Config upgrade policy:
  - New installs: `search_scope="global"`, `search_scope_source="default"`.
  - Existing config with `search_scope` absent: use `global`.
  - Existing config with `search_scope_source="user"`: preserve the user's choice.
  - Existing config with `"dir"`/`"mine"`: preserve it.
  - Existing config with `"repo"` and no source: treat it as a legacy installer default. Do **not** silently replace it. Print the one-line switch; in Phase 0 change it only by editing `config.json` manually with a backup. `-UpgradeScope` is a Phase 5 convenience.
- Acceptance tests in the **actual installed VS Code/Copilot hosts**:
  1. Save a unique nonce fact from a **folderless chat** (no workspace).
  2. Open a different workspace; first-prompt recall returns the nonce and the exact source memory/session ID.
  3. Later-trigger recall returns it again in a new session, with the same exact source memory/session ID.
  4. Repeat the other direction: save in workspace B, recall in the folderless chat.
  5. Explicit `repo`/`dir` config still narrows.
  6. No memory rewrite and no config `user_id` change were required.
  7. Reopen evidence is **not** part of the Phase 0 gate; it is checked in Phase 1.

### Phase 1 — Provenance and reopening (Copilot first)

- Add `capture_context` to the handoff job:
  ```json
  {
    "harness": "vscode",
    "source_agent": "vscode-copilot",
    "host": "vscode",
    "parser": "copilot-events",
    "transcript_path": "C:\\Users\\...\\events.jsonl",
    "transcript_format": "copilot-events",
    "repo_snapshot": {"identity": "...", "root": "...", "project_id": "...", "app_id": "...", "directory": "..."}
  }
  ```
- `handoff.enqueue` persists it; `flush_worker` passes it to `checkpoint_session`; `local_flush_session` applies it to `cfg.source_agent`/`cfg.host` and the parser/repo selection. Retries keep the same context.
- Add `source_harness`/`host` to the memory metadata (already present in new captures; make it authoritative).
- `memory_search`/`memory_sources` return:
  - `source_harness`
  - `provenance_quality`: `full` | `message-only` | `none`
  - `reopenable`: boolean
  - `reopen_command`: string | null
  - `archive_path`: string | null
  - `reopen_reason`: `no-session-id` | `no-archive` | `unverified-command` | `partial-archive` | null
- Recall formatting uses the **recorded** `host`; it never substitutes the current `cfg.host`.
- If no verified reopen path exists, the footer says `Source chat cannot be reopened from this record.` Do not emit a fake UUID, a fake archive path, or a command for an unverified host.
- `memory_search` reads `_meta` from request params, uses the client workspace for `repo`/`dir` (never the server's working directory), and redacts returned text like the current hook.
- TC-ACT-04 is the Phase 1 reopen check: the source reopens, or the tool returns an explicit cannot-reopen reason.

### Phase 2 — Optional identity unification (approved records only)

Only if the user still wants one `default` identity across machines:

1. Build an approval list (`migration-inventory.json`) and dry-run report. The point ID comes from the Qdrant scroll record, never `payload.id`.
2. Copy the Qdrant snapshot, `provenance.db`, `config.json`, and `archive-index.db`.
3. Rehearse apply + rollback on a **copy** of the collection; verify exact point IDs and `points_count`, including a record whose `user_id` was originally **absent** (rollback deletes the key, it does not write an empty string).
4. Apply to approved records only. Preserve `agent_id`/`app_id`; add `migrated_from`.
5. Verify one approved agent-only record is visible to `{"user_id": "default"}`.
6. Change `config.json` **last**, with a backup. Never change config before the data is verified.
7. Keep the original identity in `migrated_from`; prove rollback.
8. Roll back only points actually changed, and restore a pre-existing `migrated_from` value instead of deleting it.

Records not on the approval list and test scopes are **not** migrated. Ownership
evidence is displayed in the inventory to inform approval; it is not a substitute
for it. Unapproved records remain recallable under their existing identity;
Phase 0 does not require them to move.

### Phase 3 — Claude Code

- Hooks, transcript parser, archive format, MCP registration.
- Actual-host acceptance: Claude Code → VS Code and VS Code → Claude Code.
- Reopen: `claude --resume` only if verified; archive always.

### Phase 4 — Codex

- Native hooks expose a nullable `transcript_path`.
- If present: parse and archive the transcript (`codex-jsonl`).
- If absent: capture `user_prompt` + `last_assistant_message` only; `provenance_quality="message-only"`; archive `messages.jsonl`; `memory_sources` says the transcript is partial. Do **not** claim a full archive.
- Do not depend on `transcript_messages`. If a host happens to provide it, treat it as an optional supplement, never the primary source.
- Actual-host acceptance: Codex → VS Code and VS Code → Codex.

### Phase 5 — Capability matrix and full regression

Publish and test the actual capabilities, not an undifferentiated “supported” label:

| Host | Automatic capture | MCP recall | Backfill only | Reopen guarantee |
|---|---|---|---|---|
| VS Code Copilot | yes (hooks) | yes (Phase 1) | no (live) | archive + verified `copilot --resume` |
| Copilot CLI | yes (hooks) | yes (Phase 1) | no (live) | verified `copilot --resume` |
| Claude Code | yes (Phase 3) | yes (Phase 3) | yes (transcript files, VERIFY) | verified `claude --resume` + archive |
| Codex | yes (Phase 4; message-only when no transcript) | yes (Phase 4) | yes (transcript files, VERIFY) | verified `codex resume` + archive; partial archive flagged |
| Imported bundle | no | yes | yes | archive only |

“MCP recall” means the `mem0-companion` `memory_search` tool is registered and
returns the fact. “Backfill only” means the host's history can be imported but
live hooks are not installed. They are not interchangeable.

---

## 4. What changes in the existing documents

- [UNIVERSAL-MEMORY-SPEC.md](./UNIVERSAL-MEMORY-SPEC.md):
  - D-01/D-06/D-09 are revised to the r-series above.
  - `global` uses the configured `user_id`; `default` is Phase 2.
  - Migration is optional/approved-records-only/config-last.
  - New requirements for `capture_context`, recall/reopen separation, capability matrix, and Copilot-first actual-host tests.
  - Phase table replaced with Phases 0–5 above.
- [UNIVERSAL-MEMORY-DESIGN.md](./UNIVERSAL-MEMORY-DESIGN.md):
  - `scoping.py` no longer forces `USER_ID_DEFAULT`; it takes `cfg.user_id`.
  - Config change is `search_scope="global"` only in Phase 0; `user_id` unchanged.
  - Handoff/worker section added; Codex parser uses `transcript_path` + message-only fallback.
  - Recall formatter uses recorded `source_harness`; reopen status fields added.
  - Migration section rewritten as optional Phase 2 with approval/rollback-on-copy.
  - File map and phase order updated.

---

## 5. Point-by-point response detail

### R-01 — Scope, not identity

The review is correct that the published `mine` path already demonstrates the
desired read semantics: keep the configured user filter, drop the workspace
filter. The redesign makes that the default and leaves the identity alone. This
is a behavior change, not a data change.

**Why this is safer:** no record is touched, no ownership is assumed, no
`user_id` is invented, and an explicit `repo`/`dir` setting is preserved. The
fix can be shipped and tested in Copilot immediately.

### R-02 — Migration is not a prerequisite

The previous proposal made `default` the write identity and rewrote every
legacy record. The review correctly identifies three problems:

1. It could adopt records without evidence that they belong to this user.
2. It changed config before the data was verified.
3. It could not restore an originally absent `user_id` exactly.

The redesign moves identity unification to an optional Phase 2 and adds
approval, backup, exact-ID verification, rollback rehearsal on a copy, and
config-last ordering. Phase 0 does not depend on it.

### R-03 — Carry the source context into the worker

The hook process has the harness/profile; the detached worker reloads config.
The redesign persists `capture_context` in the handoff file and threads it
through `flush_worker` → `local_flush_session` → `capture.capture_session`.
Retries reuse the same context, so a config reload or a different cwd cannot
silently change the source harness, parser, or transcript.

For Codex, the native hook field is `transcript_path` (nullable). The redesign
uses it when present and defines the absence case explicitly: message-only
capture, `provenance_quality="message-only"`, partial archive, no claim of a
full transcript.

### R-04 — Recall and reopen are separate

A migrated record can become eligible for recall without gaining an archive or
a registry entry. The redesign adds explicit reopen status fields and uses the
**recorded** source harness. It never offers a resume command for an unknown or
unverified host, and it never fabricates a session UUID or archive path.

### R-05 — Ship Copilot first

Phase 0 is Copilot-only. The acceptance test is an actual installed-host test,
not a fake payload: save in a folderless chat, recall in another workspace via
both recall paths, reopen the source, and repeat in the other direction. The
capability matrix is a deliverable; “supported” is not a single boolean.

---

## 6. Open items

1. **Config upgrade marker:** confirm how to distinguish a legacy installer
   default `search_scope="repo"` from an intentional user choice. Proposed:
   `search_scope_source` plus a backup-and-upgrade step; preserve `dir`/`mine`
   and any user-marked value.
2. **Folderless chat:** confirm the hook payload's `cwd`/workspace behavior and
   the repo identity used when there is no folder. The capture must succeed
   with no project and no workspace.
3. **Codex transcript schema:** verify the native JSONL shape if
   `transcript_path` is present; otherwise lock the message-only fallback.
4. **Resume commands:** verify `claude --resume` and `codex resume` in the
   installed host versions; if unverified, the archive is the only reopen path.
5. **Memory ownership evidence:** define the approval criteria for Phase 2
   (machine id, session id, workspace, explicit user approval).
