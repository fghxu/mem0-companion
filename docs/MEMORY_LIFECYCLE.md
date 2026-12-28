# Memory Lifecycle

This document describes how memories are created, linked to provenance, reinforced, deduplicated, reused, decayed, archived, updated, deleted, and restored in the current implementation.

## Table of contents

- [Memory kinds and source channels](#memory-kinds-and-source-channels)
- [Creation and provenance linkage](#creation-and-provenance-linkage)
- [Identity, scope, and metadata](#identity-scope-and-metadata)
- [Encounter accounting and reinforcement](#encounter-accounting-and-reinforcement)
- [Recall-time lifecycle rules](#recall-time-lifecycle-rules)
- [Dedupe bands and merge/tombstone behavior](#dedupe-bands-and-mergetombstone-behavior)
- [Dream lifecycle states](#dream-lifecycle-states)
- [Decay, stale archival, and derivability](#decay-stale-archival-and-derivability)
- [Update and tag changes](#update-and-tag-changes)
- [Delete, tombstone, cascade, rollback, and purge](#delete-tombstone-cascade-rollback-and-purge)
- [Reopen contract](#reopen-contract)
- [Lifecycle diagram](#lifecycle-diagram)
- [Limitations and observations](#limitations-and-observations)

## Memory kinds and source channels

| Kind | Created by | Primary provenance | Notes |
|---|---|---|---|
| Captured atomic memory | `capture_session()` after hook flush | Provenance link row in `provenance.db`, Mem0/Qdrant point metadata | Extracted by configured LLM from normalized session messages. |
| Explicit atomic memory | MCP `memory_add` | Registry row + session context; `memory_source="memory_add"` | Can be verbatim (`infer=False`) or extracted (`infer=True`); never collapsed by session dedupe. |
| Backfilled atomic memory | `backfill.run_backfill()` | Registry row with `origin="backfill"` | Parsed historical sessions imported in chronological order. |
| Dream artifact | Dream Stage 3/5/6/2B commit | `dream_artifacts`, `dream_lineage`, and Qdrant payload with `origin="dream"` | `dream_kind` is `consolidation`, `synthesis`, `verified_procedure`, or `correction`; not editable via `memory_update`. |
| Dream memo/proposal | Dream intermediate state | `dream_proposals` / run summary | Not a live Qdrant memory; only artifacts/operations can commit. |

## Creation and provenance linkage

### Live capture creation

1. The hook event and/or transcript bytes are archived and indexed synchronously.
2. The detached worker calls `capture_session()`, which parses new bytes from the session cursor and calls `Memory.add()` in batches.
3. `build_metadata()` attaches:
   - `source_agent`, `host`, `session_id`, `workspace_path`, `project_id`, `repo_root`, `git_remote`, `branch`, `git_sha`;
   - `session_start`, `first_seen_at`, `last_seen_at`, `encounter_count=1`, `origin`, `machine`;
   - `capture_version`, `parser_version`, `event_range`, `dirs` (directory chain), `provenance_quality`.
   - `tags` when user-turn hashtags are found.
4. Identity keys are not repeated inside metadata: `user_id` (Mem0 scope), `run_id` (= session id), and provenance identity are passed separately.
5. For every returned `ADD`/`UPDATE`, `provenance.Registry.link_memory()` records `memory_id`, machine/session, event range, text hash, tags, sync state, and capture span (`capture_cursor_start/end`, `capture_span_sha256` for ADD). An `UPDATE` of a memory born in an earlier session preserves the original session link.
6. The extraction cursor advances only after a successful `Memory.add()` loop.

### Explicit `memory_add` creation

- Requires `content`, optional `category`, `verbatim`, `tags`, `cwd`.
- Resolves or creates the active session; archives/indexes that session for non-manual sessions.
- `provenance_quality` is `full` for a synced live session, `manual` for synthetic manual sessions, or `metadata-only` when no archive sync occurred.
- Verbatim mode (`infer=False`) runs secret redaction only and keeps commands/paths byte-identical (aside from redaction). Otherwise `llm_provider.redact_before_egress` and extraction prompt `MEMORY_ADD_INSTRUCTIONS` apply.
- Its registry row is marked `memory_source="memory_add"` in metadata; recall treats these and `manual-*` sessions as never-collapsed explicit writes.

### Backfill creation

- Imports existing sessions with `origin="backfill"` in chronological order.
- Uses the same capture metadata/registry linkage and writes archive/index records.
- Failures are isolated per session; resumable state skips already processed composite keys.

### Dream artifact creation

Dream-created points have `origin="dream"`, `dream_kind`, `epistemic_status`, `confidence`, source counts/sessions, lineage rows, and a `dream_artifacts` row keyed to the creating run/proposal. They are committed atomically (or with groups) and can be superseded/archived/rolled back.

## Identity, scope, and metadata

- `cfg.user_id` is the only memory identity; default OS username; override via config/env. No MCP tool accepts `user_id`.
- `machine_id` identifies the capturing machine and is stored in `provenance.db.machines`.
- Search scope (`search_scope`, default `global`) controls filters:
  - `global` (and deprecated `mine`): `user_id` only;
  - `repo`: `AND(user_id, project_id)`;
  - `dir`: adds `dirs contains <relative directory>`.
- `project_id` is derived from repo context, including host hash; `app_id`/`agent_id` are provenance, not primary narrowing keys.
- `provenance.db.sessions` retains workspace, project, repo root/remote, branch, host, parser, title, timestamps, archive path, cursor/bytes/event counts, status.

## Encounter accounting and reinforcement

`ledger.memory_encounters` records per `(user_id, memory_id, machine_id, session_id, encounter_source)` rows with `counted` 0/1 and `seen_at`, plus `new_memory_id`, event range, and `run_id` where applicable. Sources are constrained to:

- `capture_dedupe` — new capture found an older similar survivor;
- `recall_observed` — a memory returned earlier was evidenced in later user messages;
- `recall_verified` — Dream recall verification accepted an LLM quote;
- `recall_echo` — injected memory repeated in user messages (not counted);
- `dream_merge` — Dream dedupe/consolidation encountered the survivor.

`ledger.aggregate()` computes first/last seen and counted encounter total. `reinforce._refresh_survivor()` updates the Qdrant payload (`first_seen_at`, `last_seen_at`, `encounter_count`, optional `decay_factor=1.0`) and upserts `memory_state` with origin and aggregate fields.

### Capture-time reinforcement (`reinforce.run_pass`)

Runs after capture when `reinforce.enabled=true`:

1. For each newly added memory, search similar non-Dream candidates (`reinforce.cosine`, default 0.90; scope `user` or `project`; limit `max_candidates`).
2. Prefer an older candidate (by registry `created_at`, tie-break id). Conflicts add `possible_conflict` edges; same-entity/near duplicates become a survivor candidate.
3. Under `qdrant_write_lock`, re-read points, skip if archived, determine source:
   - `capture_dedupe` unless survivor was injected and no new user evidence exists;
   - `recall_echo` when the new turns merely repeat an injected memory.
4. Refresh the survivor; if the new memory introduces no new entities, archive it (`archived=true`, `dream_state=deduped`, `superseded_by=survivor`) and add state; otherwise add a `recurrence_of` edge.

### Recall-observed refresh (`reinforce.observe_recalls`)

For memories in the evidence store's injected set, if user messages after injection contain user evidence for the memory and it is not archived/Dream, refresh its encounter aggregate (`recall_observed`).

## Recall-time lifecycle rules

- Points with `archived=true` are excluded by the recall path’s Qdrant filter (`with_exclusions` default).
- Memory IDs marked in `provenance.dup_marks` are filtered out of recall even though their Qdrant point remains when dedupe band < 80.
- Ranking includes lifecycle signals:
  - recency uses `last_seen_at` or `session_start`/`created_at` with exponential 365-day decay;
  - recurrence bonus `min(0.06, 0.02*log2(encounter_count))` for count ≥ 2;
  - `decay_factor` clamp to `[0.40, 1.0]`;
  - epistemic weights: `inferred` 0.95, `unverifiable` 0.97, otherwise 1.0.
- Explicit-memory queries (explicit recall regex, configured phrases, or hashtags via `is_explicit_recall_query()`) bypass the seen-memory filter and return previously injected memories again.
- Same-session dedupe limits regular sessions to `max_per_session` (default 2) with `sibling_min_score` (0.72); explicit `memory_add` and `manual-*` memories bypass this cap.

## Dedupe bands and merge/tombstone behavior

`cfg.dedupe` controls the capture post-pass (`dedupe.run_post_pass()`):

| Band | Behavior |
|---|---|
| 0 | No post-pass; `dup_rate=0` recorded. |
| 1–39 | Guard-only (injected-span stripping and echo rules run in normalization/reinforce); dedupe post-pass records 0. |
| 40–79 | Dense-cosine scan of new memories against older ones; near-duplicates are marked in `dup_marks` (`dup_of`, similarity) and excluded from recall; Qdrant point remains. |
| 80–100 | Scan + merge: scan thresholds 0.90 at 80 to 0.85 at 100; survivor (older) text is updated (`longer text wins`, with `(consolidated YYYY-MM-DD)` annotation if texts differ), event range is unioned, the newer memory is deleted and tombstoned (`reason="dedupe-merge"`, `replaced_by=survivor`). At `dedupe >= 90`, scan widens from project-scoped to user-wide. |

Threshold interpolation: at `dedupe <= 40` → 0.97; 41–79 interpolates 0.97→0.90; 80–100 interpolates 0.90→0.85. Only newer-side pairs are marked; already marked candidates are not chained. Lock timeouts or update/delete failures fall back to marking instead of merging.

## Dream lifecycle states

### `memory_state` (`memory-ledger.db`)

`kind` is `atomic` or `dream`; `dream_state` is one of:

`active`, `decayed`, `deduped`, `consolidated_source`, `superseded`, `archived`, `quarantined`, `archived_derivable`, `source_deleted`, `rolled_back`, `deleted`, `purged`.

`epistemic_status` (nullable) is one of `transcript_verified`, `user_asserted`, `unverifiable`, `quarantined`, `corrected`, `consolidated`, `inferred`, `verified_procedure`. Other fields: confidence, decay factor, derivability, first/last seen, encounter count, superseded_by, valid_until, scope qualifier, conflict group, categories, last dreamed hash, last dream run.

### `dream_artifacts`

`dream_kind` in `consolidation`, `synthesis`, `verified_procedure`, `correction`; `dream_state` in `active`, `superseded`, `archived`, `rolled_back`, `deleted`, `source_deleted`, `purged`; `epistemic_status` in `consolidated`, `inferred`, `verified_procedure`, `corrected`. Stores source counts, sessions, first/last seen, encounters, how-verified/traps JSON, stale flag, text hash/char count, model.

### `dream_lineage`

Links child artifact to parent atomic memory, including parent machine/session/event range and relation (`consolidated_from`, `synthesized_from`, `procedure_from`, `corrects`). Deleting a cited parent cascades archive of child artifacts; rollback can restore ledger images; GC refuses to delete active lineage parents.

## Decay, stale archival, and derivability

Dream Stage 8 applies decay only to managed active atomic memories not protected by user assertion, `decisions_and_constraints`/`personal_profile` categories, encounter_count == 2, active lineage citation, or recent access counts. See [DREAM_MECHANISM.md](DREAM_MECHANISM.md#stage-8-decay-_decay) for exact formulas. Encounter_count >= 3 halves effective age; count == 2 is immune; single-encounter memories at the decay floor and `stale_archive_days` are archived. Derivability values `git_derivable`/`config_derivable` decay/archive earlier.

## Update and tag changes

- `memory_update` replaces memory text through `llm_provider.memory(cfg).update(memory_id, text=redacted)` under `qdrant_write_lock`; provenance is preserved because `link_memory` is not called.
- Dream artifacts (or payload `origin=dream`) are rejected for update; users must edit a supporting memory or add a new memory instead.
- Optional `tags` on update replace registry tags authoritatively and best-effort patch the payload tags; empty list clears tags. Registry tags are used by recall/MCP enrichment when payload tags are absent.
- The update marks derived artifacts stale in the ledger so Dream can refresh them.
- Updates are idempotent by ID but do not create a new memory; a missing target returns provider error/result as implemented.

## Delete, tombstone, cascade, rollback, and purge

### `memory_delete`

1. Under `qdrant_write_lock`, checks for an existing tombstone; if absent, calls `Memory.delete(memory_id)` and records `provenance.tombstones` (`reason="memory_delete"`).
2. Finds Dream artifacts citing the memory via `ledger.artifacts_citing()`; patches each active child artifact `archived=true`, `dream_state=source_deleted`; updates artifact state. Non-ok/non-missing patch results return retryable `cascade-incomplete`.
3. If target itself is a Dream artifact, sets its artifact state `deleted`.
4. Rewrites orientation index to remove deleted IDs if the index exists; failure returns retryable `cascade-incomplete`.
5. Returns `{status:"ok", memory_id, tombstoned:true, cascade:{artifacts_archived, index_rewritten}}`.

### Tombstones and `memory_sources`

`tombstones` stores memory id, reason (`memory_delete`, `dedupe-merge`, `forget-repo`), optional `replaced_by`, `provenance_json`, `deleted_at`. `memory_sources` reports the stored reason instead of mislabelling deletes as dedupe. Duplicate-marked IDs report "marked as a duplicate". Missing provenance degrades to payload metadata (`source: payload`) or `status: no-provenance` with a stop instruction.

### Dream rollback/restore

- `dream rollback` reverses applied journaled operations, respects later completed runs unless `--cascade`, restores ledger/artifact/lineage states, soft-archives new Dream inserts as `rolled_back`, and removes rolled-back cluster cache rows.
- `dream restore <memory_id>` restores from journal/ledger state; conflicts are reported.
- `committer.reconcile_runs()` (invoked before each Dream run, not a standalone CLI verb) recovers stale `COMMITTING` runs; stale `RUNNING` runs become failed.

### Hard delete / GC

`dream gc` requires `dream.allow_hard_delete=true`; it archives eligible old archived points with no active lineage to a monthly gzip JSONL then purges from Qdrant and sets ledger `dream_state="purged"`.

### Repository forget

`local_swap._local_forget_repo()` is the lower-level repo forget helper (not exposed as an MCP tool in `TOOL_DEFS`): deletes user+project scoped points under `qdrant_write_lock` and tombstones each ID as `forget-repo`.

## Reopen contract

`reopen.status_for(meta, registry)` returns:

- `source_harness`, `provenance_quality`, `reopen_kind` (`terminal-cli`, `archive`, `none`), `reopenable`, `actionable`, `reopen_command`, `terminal_cli_resume`, `terminal_cli_only`, `ui_steps`, `title`, `archive_path`, `reopen_reason`, `agent_instruction`.

Precedence:

1. `origin="dream"` → `reopen_kind="none"`, `reopen_reason="dream-artifact"`, instruction to use `memory_sources`.
2. Manual session (`parser="manual"`) → `none`/`manual-session`, no UI steps/command.
3. Verified CLI-capable host with a registry session row and terminal command → `terminal-cli`.
4. Existing archive file/directory containing `events.jsonl` or `messages.jsonl` (or `.gz`) → `archive`.
5. Otherwise `none` with reason `no-session-id`, `no-archive`, or `unverified-command`. A message-only archive reports `partial-archive`.
6. VS Code host with session row → offers UI steps and a separate `terminal_cli_resume` command only; never presents a terminal command as an IDE reopen.

Archive path returned by registry is checked for an actual transcript file; missing paths are reported as `no-archive`, not fabricated.

## Lifecycle diagram

```mermaid
stateDiagram-v2
    [*] --> Active: Captured / memory_add / backfill atomic
    Active --> Reinforced: encounter aggregate / recurrence
    Active --> DupMarked: dedupe 40-79
    Active --> Deduped: dedupe 80-100 merge or Dream duplicate
    Active --> Superseded: Dream correction / newer replacement
    Active --> ConsolidatedSource: Dream merge
    Active --> Quarantined: contradicted with no fix
    Active --> ArchivedDerivable: derivable decay/archive
    Active --> Archived: decay/stale or wiki/GC eligibility
    Active --> Decayed: Dream decay factor
    Decayed --> Archived: stale threshold
    Archived --> SourceDeleted: delete cited parent
    Archived --> RolledBack: Dream rollback
    Archived --> Purged: Dream GC (hard delete opt-in)
    Active --> Deleted: memory_delete (tombstone)
    Deleted --> [*]
    Purged --> [*]
```

Dream artifact states are more limited: `active`, `superseded`, `archived`, `rolled_back`, `deleted`, `source_deleted`, `purged`.

## Limitations and observations

- The provenance manifest notes one known gap from live testing: `memories.event_range_start/end` can be `NULL` for `memory_add` rows; reopen does not depend on event ranges for VS Code UI steps.
- `provenance.Registry.pending_sync()` exists, but no periodic sync worker was found in adapter code; capture writes are synchronous and local.
- `archive.finalize()`/`archive.gc()` are not automatically invoked; see [ARCHITECTURE.md](ARCHITECTURE.md#implementation-findings-and-constraints).
- Dedupe merge uses an LLM-free "longer text wins" heuristic and is controlled by the `dedupe` band; it is distinct from Dream consolidation, which uses validation rules and artifacts.

## Related documents

- [DREAM_MECHANISM.md](DREAM_MECHANISM.md)
- [DATA_FLOW.md](DATA_FLOW.md)
- [DATABASE_SCHEMA.md](DATABASE_SCHEMA.md)
- [API_REFERENCE.md](API_REFERENCE.md)
- [TROUBLESHOOTING.md](TROUBLESHOOTING.md)
- [IMPLEMENTATION_STATUS.md](IMPLEMENTATION_STATUS.md) — source-verified feature matrix and discrepancy report.
