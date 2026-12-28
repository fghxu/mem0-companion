# PATCH-DREAM-008: Duplicate Target Inserts Freeze Dream Checkpoints

Applies to: branch feature/dreaming-phase-1a (after 6cf1b39, PATCH-DREAM-007)
Source: operator Dream apply run dream-20261228T115328Z-09a22a on a Windows PC,
2026-12-28, with budgets 10,000,000 / 10,000,000 / 5,000,000
Audience: the coding agent. This document is self-contained.

## 1. Summary

### 1.1 Incident

The operator ran a forced apply after raising all three Dream token budgets:

```text
run_id     dream-20261228T115328Z-09a22a
trigger    cli
mode       apply
status     PARTIAL
started    2026-12-28T11:53:28+00:00
completed  2026-12-28T12:08:55+00:00
```

The run made 134 LLM calls, created 428 proposals, applied 228, rejected 0, and
recorded 0 token-budget errors. The only failure in the commit summary was:

```text
mismatches = ["27266702-ef9f-57dc-96f7-f80aa98f4add"]
applied    = 228
aborted    = 0
conflicts  = []
```

Inspecting the ledger and Qdrant showed:

1. Journal seq 126 is `proposal 463c7353...`, a stage-5 `QDRANT_INSERT` with
   `update_artifact_id = 27266702-ef9f-57dc-96f7-f80aa98f4add`, after-image hash
   `a4fe54...`.
2. Journal seq 127 is `proposal a57d945b...`, another stage-5 `QDRANT_INSERT`
   with the same `update_artifact_id`, after-image hash `0758cb...`.
3. Both journal rows are `APPLIED`, and both proposals are `APPLIED` in
   `dream_proposals`.
4. The Qdrant point holds only the second proposal's text/hash (`0758cb...`),
   with `rev = 2`. The first proposal's readback therefore fails.
5. Because the run status is `PARTIAL`, `dream_checkpoints` did not advance:
   `watermark_at` stayed at `2026-12-13T08:03:50+00:00`, `last_run_id` stayed at
   the earlier run, and `dream_cluster_cache` remained empty.

This was not a token-budget failure. The run had enough budget and applied all
other 227 proposals. One duplicate write kept the checkpoint frozen, so the next
run repeats the same work.

### 1.2 Root cause chain

1. `runtime._synthesis` (`adapter/mem0_adapter/dream/runtime.py`, line 1000)
   evaluates each Reflection memo independently. When a synthesis matches an
   active synthesis artifact with cosine >= 0.85, it sets
   `proposal["update_artifact_id"]` and `target_memory_id` to that artifact. It
   keeps no set of artifacts already claimed in the run, so two memos can both
   claim the same artifact.
2. `runtime._insert` (line 189) builds a full-payload `QDRANT_INSERT` for that
   target, including `expected_token`, `expected_tokens`, `fields_json`, and a
   `ledger_after` artifact image.
3. `commit_core._coalesce_plan` (line 542) only looks for conflicting
   `QDRANT_PATCH` writers. Two `QDRANT_INSERT` operations for one target are both
   accepted. `commit_core._merged_patch` (line 804) merges patches only.
4. `commit_core._prepare_one` (line 675) reads the target once per operation and
   computes `rev = current.rev + 1` for both inserts, so both prepare `rev = 2`.
   `_components`/`_batches` put both inserts in the same component because
   `_operation_keys` adds `target:<id>`. `_guard_group` (line 754) checks both
   operations against the same pre-batch `points` map, so both pass CAS.
   `_apply_qdrant` (line 855) applies both sequentially; the second overwrites
   the first.
5. `commit_core._readback` (line 1078) reads the final point for every `APPLIED`
   journal row and compares it with that row's `insert_payload`. The first row
   now mismatches. `commit` (line 1373) maps any mismatch to `PARTIAL`, so the
   checkpoint and cluster cache do not advance. Both proposal rows were already
   marked `APPLIED`, and the ledger artifact points at the second proposal only.

The same batch-state hole exists for any two full or partial writers to one
target from different atomic groups, for example a `QDRANT_INSERT` and a
`QDRANT_PATCH` for the same artifact. Runtime stages do not normally produce
that pair, but the commit layer must not assume it cannot happen.

### 1.3 Rules for this patch

- Do not edit `adapter/core/`.
- Write each test first and watch it fail, then fix (TDD), as in patches 002 to
  007. The test file for this patch is already added:
  `tests/unit/test_dream_patch8.py`.
- Plain 7-bit ASCII in code comments and docs.
- Do not change the runtime prompt text or add an LLM call.
- Do not weaken `_readback`. It correctly reported that one of two writes was
  lost; the fix is to stop writing twice, not to hide the loss.
- No ledger schema migration is required.

## 2. P8-1: One full-payload write per target in commit (high)

### 2.1 Where

`adapter/mem0_adapter/dream/commit_core.py`:

- `_coalesce_plan` (line 542): preflight conflict resolution.
- `commit` (line 1373): status calculation, return value, `summary_json`.
- `_commit_legacy` (line 1121): same status/return contract.
- `_readback` (line 1078): unchanged on purpose (see 2.5).

### 2.2 Required commit preflight semantics

Run a full-write preflight inside `_coalesce_plan`, before any write and before
the existing patch field-conflict pass.

Definitions:

- A "write group" is one atomic group: `_group_key(operation)`.
- A "full write" is `op_type == "QDRANT_INSERT"`.
- A "partial write" is `op_type == "QDRANT_PATCH"`.

Rules:

1. At most one `QDRANT_INSERT` per `target_memory_id` may survive preflight in
   one commit, regardless of atomic group.
2. When several insert groups target the same memory id, keep one winner and
   reject every other insert group in full. Winner order is deterministic:

   ```text
   key = (stage_priority(stage), -float(confidence or 0.0), proposal_id)
   sort ascending, keep the first
   ```

   The representative operation for `stage`, `confidence`, and `proposal_id` is
   the insert operation that targets that memory id. `proposal_id` is the final
   tie-breaker. Missing confidence counts as 0.0.
3. If a target has a `QDRANT_INSERT` and a `QDRANT_PATCH` from a different atomic
   group, reject the insert group in full. The patch group continues through
   the existing patch merge path. A full payload built from the Stage 1 snapshot
   must not overwrite a targeted patch.
4. If one atomic group itself contains two inserts for the same target, or an
   insert and a patch for the same target, reject that whole atomic group. This
   is a malformed group; never apply only part of it.
5. Rejecting a group rejects every proposal in that group, including sibling
   proposals in the same atomic group. No operation from a rejected group is
   prepared, journaled, or written.
6. Remove rejected groups before the existing patch field-conflict pass, so
   their patches cannot cause or avoid field conflicts.

Rejection records keep the existing shape from `_coalesce_plan` (copy of the
operation plus `validation`), and add one top-level flag:

| Case | reject_rule | reject_reason | non_blocking |
| --- | --- | --- | --- |
| Losing duplicate insert proposal (the insert op) | 10 | `duplicate-target-insert` | true |
| Other proposal in the same losing atomic group | 3 | `atomic-group-rejected` | true |
| Insert group rejected because the same target has a patch | 10 | `conflicting-target-write` | true |
| Malformed group containing two same-target inserts or insert+patch | 10 | `conflicting-target-write` | true |
| Existing field-conflict source proposal | 10 | `field-conflict` | false |
| Existing field-conflict sibling proposal | 3 | `atomic-group-rejected` | false |

`non_blocking` is a boolean on every rejection record. Dedupe and full-write
conflicts are resolved plan choices, not unresolved patch field conflicts.
`field_conflict` cases keep `non_blocking = false` so their `PARTIAL` behaviour
does not change.

### 2.3 Status, checkpoint, journal, and counters

In both `commit` and `_commit_legacy`:

1. Persist all rejection records to `dream_proposals` as today:
   `status = 'REJECTED'`, `reject_rule`, `reject_reason`.
2. Split rejection records into:

   ```text
   blocking       = records with non_blocking false
   deduplicated   = records with non_blocking true
   conflict_ids   = proposal ids of blocking records
   dedup_ids      = proposal ids of deduplicated records
   ```

3. `status` is `PARTIAL` when there are readback mismatches, CAS aborts, write
   failures, or non-empty `conflict_ids`. Non-blocking dedupe records alone do
   not make the run `PARTIAL`. If accepted operations are empty, keep the
   existing `PARTIAL` no-operations path.
4. `summary_json` keeps `"conflicts": conflict_ids` and adds
   `"deduplicated": dedup_ids`.
5. The commit return dict keeps `"conflicts": conflict_ids` and adds
   `"deduplicated": dedup_ids`. Existing keys and counts stay unchanged.
6. `applied` and the journal contain only accepted operations. A deduped loser
   never appears in `dream_journal` and is never counted as `APPLIED`.
7. On `COMPLETED`, the run advances `dream_checkpoints` and resets
   `dream_counters.adds_since_last_run` exactly as today. The rejection of the
   loser does not block checkpoint advancement.
8. `proposals_rejected` already counts rejected proposal rows through
   `_update_run_counters`; no counter query change is required.

Acceptance for the incident: a run with two same-target synthesis inserts has
one journal row, one `APPLIED` proposal, one `REJECTED` duplicate proposal,
`status = COMPLETED`, `mismatches = []`, and a new `dream_checkpoints` row.

### 2.4 Confidence propagation

`runtime.execute` (line 1454) currently copies `proposal_id`, `run_id`, `stage`,
`atomic_group`, `cited_memory_ids`, and `expected_tokens` onto each operation.
Add:

```python
"confidence": float(proposal.get("confidence") or 0.0),
```

so the commit-layer winner order can use the proposal confidence. Do not store
confidence in Qdrant payload from this patch; the synthesis payload already
records its own bounded confidence.

### 2.5 Keep `_readback` strict

Do not change `_readback` to compare only the final physical state per target.
That would have hidden this incident: the first proposal claimed it applied,
while its content was overwritten. Keep per-`APPLIED`-row verification. After
the preflight there is only one full write per target and one journal row per
physical write, so every surviving row must read back successfully. A real
write corruption must still produce `PARTIAL` (test P8-8).

## 3. P8-2: Runtime synthesis target claims (medium)

### 3.1 Where

`adapter/mem0_adapter/dream/runtime.py`, `_synthesis` (line 1000).

### 3.2 Problem

`_synthesis` scans active synthesis artifacts independently for each memo. It
takes the first point whose cosine is >= 0.85 in snapshot iteration order. Two
memos can therefore emit two `SYNTHESIS` proposals with the same
`update_artifact_id`, and the iteration order decides the target. In the
incident both proposals reached the commit stage.

### 3.3 Fix

1. Compute the active synthesis artifact list once before the memo loop:
   `origin == "dream"`, `dream_kind == "synthesis"`, not `archived`.
2. Keep `claimed_artifacts: set[str]` for the run's Stage 5 pass.
3. After a valid `SynthesisProposal` is parsed, embed `parsed.text` once. Compute
   all existing matches with cosine >= 0.85 and sort them by
   `(-cosine, artifact_id)`.
4. Choose the first match whose id is not in `claimed_artifacts`.
5. If at least one match exists but every match is already claimed, do not add a
   proposal. Log `synthesis-target-claimed` with `stage="5"`, `unit=` the memo
   proposal id, and `target=` the matched artifact id, then continue to the next
   memo.
6. Otherwise add the proposal exactly once, set `target_memory_id` and
   `update_artifact_id` to the chosen artifact if one was chosen, and add the
   chosen id to `claimed_artifacts` before processing the next memo. Build the
   `QDRANT_INSERT` operation once after the final target is known.
7. If no existing artifact matches, keep today's behaviour: create a new
   synthesis artifact. If embedding raises, keep today's behaviour: append the
   Stage 5 error to `run.errors` and keep the new-artifact proposal.
8. Runtime claim selection is first-claim-wins in deterministic memo order. The
   commit layer in P8-1 remains the authoritative deterministic resolver if a
   duplicate ever reaches commit.

This prevents duplicate Stage 5 refresh proposals and avoids a pointless
validation/commit entry for a second memo that only matches a claimed artifact.
It cannot avoid the second LLM call because the text is needed before the
cosine check; that token cost is accepted.

## 4. TDD tests

File: `tests/unit/test_dream_patch8.py`.

Baseline observed on branch feature/dreaming-phase-1a before the fix:

```text
7 failed, 4 passed
```

Failing before the fix (new contract):

1. `test_p8_1_duplicate_target_inserts_keep_highest_confidence_and_complete`:
   reproduction of the incident. Weak proposal first, stronger proposal second,
   same stage and target. Asserts `COMPLETED`, no mismatches, no blocking
   conflicts, `deduplicated == ["p-weak"]`, one journal row for the winner,
   winner payload/rev, proposal statuses, rejection reason/rule, and a new
   checkpoint row.
2. `test_p8_2_duplicate_target_insert_prefers_earlier_stage`: earlier stage wins
   over a higher-confidence later stage; loser record is non-blocking rule 10
   `duplicate-target-insert`.
3. `test_p8_3_duplicate_target_insert_tie_breaks_by_proposal_id`: same stage and
   confidence picks the lexical proposal id.
4. `test_p8_4_duplicate_insert_rejects_whole_losing_atomic_group`: losing group
   loses its sibling patch too; sibling is rule 3 `atomic-group-rejected`, both
   records non-blocking; winner group survives.
5. `test_p8_5_same_target_insert_and_patch_rejects_insert`: same-target insert
   and patch end `COMPLETED`; insert is rejected with
   `conflicting-target-write`; patch applies and the existing payload text is
   not overwritten.
6. `test_p8_9_synthesis_claims_at_most_one_refresh_per_artifact`: two memos
   matching one existing synthesis produce one SYNTHESIS proposal, first claim
   wins, and `synthesis-target-claimed` is logged.
7. `test_p8_10_synthesis_uses_second_matching_artifact_when_first_is_claimed`:
   two existing matching artifacts receive one refresh each instead of both
   updating the first artifact.

Passing before and after (regression guards):

8. `test_p8_6_distinct_target_inserts_both_apply`: different targets both write.
9. `test_p8_7_single_refresh_update_still_applies`: one refresh still updates
   payload, rev, and ledger artifact.
10. `test_p8_8_readback_still_detects_real_write_corruption`: a corrupted stored
    payload still ends `PARTIAL` with the target in `mismatches`.
11. `test_p8_11_field_conflict_still_marks_run_partial`: existing patch
    field-conflict remains blocking, `conflicts` still reports the loser, and
    the run stays `PARTIAL`.

## 5. Order of work and acceptance

1. Run the new test file first and confirm the 7 failures above are the only
   failures and fail for the stated reasons.
2. Implement P8-1 in `_coalesce_plan`, `commit`, and `_commit_legacy`; propagate
   confidence in `runtime.execute`.
3. Implement P8-2 in `runtime._synthesis`.
4. Update `docs/DREAM_MECHANISM.md` sections that describe `_coalesce_plan`,
   commit status, and Stage 5 synthesis refresh selection.
5. Run `tests/unit/test_dream_patch8.py`, then the full unit suite. Report
   counts. Add no failures beyond the known environment-only ones.

Acceptance checks:

- All 11 tests in `tests/unit/test_dream_patch8.py` pass.
- A run with two same-target synthesis refreshes ends `COMPLETED`, writes one
  payload, rejects one proposal, and advances `dream_checkpoints`.
- Two different artifact targets still both apply; a real readback mismatch and
  a real patch field conflict still end `PARTIAL`.
- No duplicate `QDRANT_INSERT` reaches `_prepare`, `_batches`, or `_apply_qdrant`
  for one target in one commit.
