# PATCH-DREAM-005: Ledger Size, Rollback Order and Verification Cost

Applies to: branch feature/dreaming-phase-1a (after 9777960, PATCH-DREAM-004)
Source: operator validation of PATCH-DREAM-004 on a Windows PC, 2026-12-27, on a scratch
copy of a real 5,414 memory collection and in one real scheduled run
Audience: the coding agent. This document is self-contained.

## 1. Summary

### 1.1 Why this patch

PATCH-DREAM-004 fixed the speed problem. A `--no-llm` plan on the full corpus now takes
31 s (was 24 minutes) and a real run started by Windows Task Scheduler finished and
exited 0. That validation exposed four more problems. None of them is a regression from
patch 004. They were hidden before because no run ever got far enough to show them.

1. P5-1 (blocker for nightly use): every proposal stores the CAS token of every memory in
   the corpus. One full run writes 369 MB into the ledger.
2. P5-2 (high): `dream rollback` cannot roll back the newest run when an older run touched
   the same memory, and `--cascade` then fails with a RecursionError.
3. P5-3 (high, cost): one transcript verification costs 6,000 to 18,000 input tokens.
4. P5-4 (low): run-row counters are never filled in.

P5-1 and P5-2 have a verified reference implementation in Sections 2.4 and 3.4. Apply the
diffs, add the tests, and keep the result identical to what is described here.

### 1.2 Rules for this patch

- Do not edit `adapter/core/`.
- Write each test first and watch it fail, then fix (TDD), as in patches 002 to 004.
- Keep the pure-Python fallbacks added in patch 004.
- Plain 7-bit ASCII in code comments and docs.
- Related: [PATCH-DREAM-004](./patch-dream-004.md) and
  [design v3](./mem0-dreaming-architecture-v3.md) sections 9.3, 9.11 and 9.12.
### 1.3 Evidence base

All numbers were measured on the operator PC (4 cores, Qdrant 1.20.3, 384-dim vectors,
5,414 memories). The LLM numbers used real memory text sent to Bedrock Haiku 5.5, so the
operator ran them on a scratch copy of the collection with the default 60,000 token cap.

## 2. P5-1: every proposal embeds the token map of the whole corpus (blocker)

### 2.1 Where

`adapter/mem0_adapter/dream/runtime.py`: `_patch` (line 151), `_insert` (line 173), the
triage conflict-group operation (line 829) and `execute` (line 1382).

### 2.2 Problem

Each operation is built with `"expected_tokens": {every memory id: token}`. For 5,414
memories that is 762 KB of JSON per operation. The operation lives inside the proposal, and
the proposal is stored in `dream_proposals.proposal_json` and returned by the CLI.

Measured with patch 004 applied:

1. One Stage 8 proposal is 762 KB. 500 of them (the default `max_decay_mutations_per_run`)
   are 381 MB.
2. One full apply run grew the ledger from 62 MB to 431 MB (+369 MB). A nightly run does this
   every night. The ledger is copied by `sqlite3` backup before every apply run, so the
   backup grows too. At 50,000 memories one operation would be 7 MB.
3. `dream plan --json` printed a 740 MB document. The scheduled task kept running about
   80 s after the run was recorded as finished, while it serialised the result.
4. Applying a run is also slower (63 s versus 30 s with the fix).

The map is only ever consulted for the target, the parents and the cited ids
(`commit_core.py` lines 796, 831 and 937 to 941). Nothing needs the rest.
### 2.3 Fix

1. Add `_tokens_for(snapshot, ids)` that returns the tokens for just those ids.
2. `_patch`, `_insert` and the triage operation store only `target + parents`.
3. In `execute`, when the commit operations are built, expand the map to
   `target + parents + cited ids` from the in-memory snapshot, and overlay the operation's
   own map. That expanded map is used only for the commit and is never stored.
4. Nothing else changes. `commit_core.py` keeps using `expected_tokens` as it does today.

### 2.4 Reference implementation (verified)

```diff
--- a/adapter/mem0_adapter/dream/runtime.py
+++ b/adapter/mem0_adapter/dream/runtime.py
@@ -149,4 +149,17 @@
+def _tokens_for(snapshot, ids) -> dict:
+    """CAS tokens for only the memories an operation can touch or cite."""
+    out = {}
+    for value in ids:
+        key = str(value)
+        if key in snapshot.tokens:
+            out[key] = snapshot.tokens[key]
+    return out
+
+
 def _patch(target: str, fields: dict, snapshot, proposal: dict, **extra) -> dict:
@@ _patch
-        "expected_tokens": {str(key): value for key, value in snapshot.tokens.items()},
-        "parents": list(proposal.get("parents") or []),
         }
         operation.update(extra)
+        operation["expected_tokens"] = _tokens_for(snapshot, [target, *(operation.get("parents") or [])])
         return operation
@@ _insert
      "expected_tokens": dict(snapshot.tokens), "parents": list(proposal.get("parents") or []),
+        "expected_tokens": _tokens_for(snapshot, [target, *(proposal.get("parents") or [])]),
+        "parents": list(proposal.get("parents") or []),
@@ _triage (conflict group operation)
-            "expected_tokens": dict(run.snapshot.tokens), "parents": [],
+            "expected_tokens": _tokens_for(run.snapshot, [memory_id]), "parents": [],
@@ execute
        for operation in proposal.get("operations") or []:
+            needed = [operation.get("target_memory_id"), *(operation.get("parents") or []), *cited_ids]
            operations.append({
                ...
-                "expected_tokens": operation.get("expected_tokens") or snapshot.tokens,
+                "expected_tokens": {**_tokens_for(snapshot, needed),
** (operation.get("expected_tokens") or {})},
           ...

### 2.5 Measured effect of the reference implementation

On a scratch copy of the real collection, default limits, `dream run --force --no-llm`:

- Ledger growth for one full apply: 3.2 MB (was 369 MB).
- Largest stored proposal: 0.9 KB (was 762 KB).
- `--json` output: 0.54 MB (was 740 MB).
- Apply wall time: 30.5 s (was 63 s).
- 503 patches journaled and applied. The Qdrant payload fingerprint (all payloads except
  `rev`) after the run was identical to the one produced by the unfixed code, so the commit
  result did not change.

### 2.6 Tests

1. Size: build a snapshot of 2,000 memories, create a `_patch` proposal, and assert that
   `expected_tokens` has exactly the target (and parents) and that its JSON is under 2 KB.
2. Commit still works: apply a patch, an insert with parents and a conflict-group operation
   through `commit_operations` with a fake client. Status must be `COMPLETED`.
3. Citation check: an `INDEX_WRITE` or consolidation that cites 3 memories must still pass
   the CAS check, and must fail when one cited memory changed after the snapshot.
4. Regression: the same proposal set before and after the change must produce the same
   Qdrant writes.

### 2.7 Acceptance

A full-corpus `dream run --force --no-llm` grows the ledger by less than 10 MB and prints a
`--json` document under 5 MB.

## 3. P5-2: rollback ordering is wrong and --cascade recurses forever (high)

### 3.1 Where

`adapter/mem0_adapter/dream/committer.py`, `rollback_run` (line 433, the `later` query).

### 3.2 Problem

The query that finds "later completed runs" selects every OTHER completed run that touched
any of the same memories, with no condition on time:

```sql
... WHERE r.status='COMPLETED' ... AND j.target_memory_id IN (...) AND j.run_id<>?
```

1. Run A (older) and run B (newer) touch 11 of the same memories with different fields
   (A set `decay_factor`, B set `epistemic_status`). `dream rollback B` is REFUSED with
   `later_runs: [A]`. The newest run can never be rolled back once an older run overlaps.
   Overlap between nightly runs is normal.
2. `dream rollback B --cascade` calls `rollback_run(A, cascade=True)`. For A the query finds B
   as "later", so it calls `rollback_run(B, cascade=True)`, and so on. The result is
   `maximum recursion depth exceeded` (reproduced on a real run). Nothing is modified before
   the loop, so no data is damaged, but the operator has no working rollback.
3. The only recovery left is a full snapshot restore, which loses all captures made after
the snapshot.

### 3.3 Fix

A run is "later" only if it started after the run being rolled back, and an older run is
never a blocker. Compare `started_at` (ISO 8601 UTC, sorts correctly). Cascade then walks
newest to oldest and always terminates because every recursive call goes to a strictly newer
run.

### 3.4 Reference implementation (verified)

```diff
--- a/adapter/mem0_adapter/dream/committer.py
+++ b/adapter/mem0_adapter/dream/committer.py
@@ rollback_run
        later = _rows(led.con.execute(
            "SELECT DISTINCT j.run_id FROM dream_journal j JOIN dream_runs r ON r.run_id=j.run_id "
-            "WHERE r.status='COMPLETED' AND r.user_id=? AND j.user_id=? AND j.target_memory_id IN (%s) AND
j.run_id<>?" % ...,
-            (led.user_id, led.user_id, *targets, run_id),
+            "WHERE r.status='COMPLETED' AND r.user_id=? AND j.user_id=? AND j.run_id<>? "
+            "AND r.started_at > (SELECT started_at FROM dream_runs WHERE run_id=? AND user_id=?) "
+            "AND j.target_memory_id IN (%s)" % ",".join("?" * len(targets or {""})),
+            (led.user_id, led.user_id, run_id, run_id, led.user_id, *targets),
        )) if targets else []
```

### 3.5 Tests

1. Fix the existing `test_rollback_refuses_later_completed_writer`. It gives both runs the
   same `started_at`, so "new" was never later. Use `2026-01-01` for old and `2026-01-02` for
   new. It must still return REFUSED with `later_runs == ["new"]`.
2. New: two overlapping completed runs. `rollback_run("new")` returns `ROLLED_BACK` and the
   older run stays `COMPLETED`. It fails on the unfixed code.
3. New: `rollback_run("old", cascade=True)` returns `ROLLED_BACK` and both runs end
   `ROLLED_BACK`. It fails on the unfixed code with RecursionError.
4. Equal `started_at` values are not "later" for each other.

### 3.6 Measured effect and acceptance

On the real-size scratch copy (5,414 memories, run A with 503 patches, run B with 37 patches,
12 shared memories):

- Rolling back B (the newest) succeeded, and the Qdrant fingerprint returned to the state
  after A.
- A third run B2 was applied. `rollback A` was REFUSED with `later_runs: [B2]` (correct), and
  `rollback A --cascade` rolled back B2 then A. The final fingerprint equalled the original
  corpus (only the `rev` counter, which only increases, differed).

## 4. P5-3: one transcript verification costs 6,000 to 18,000 input tokens (high, cost)

### 4.1 Where

`adapter/mem0_adapter/dream/transcripts.py`, `slice_for_memory` (line 65), used by
`runtime._slice` for Stage 2B.

### 4.2 Problem

The operator's design assumption was about 2,000 tokens per verification (a 3,000 character
tail plus the memory). Measured on five real memories with Haiku 5.5:

- Record sent to the model: 34,585, 34,749 and 34,871 characters (first three), then 9,707
  and 13,401 characters.
- Actual input tokens charged: 18,019, 18,056, 18,153, 6,342 and 7,590 (mean about 11,600).
  Output: 523, 281, 309, 313 and 236.

The cause is the claim window. `claim_messages = flush_messages[first:last + 1]` is every
message of the capture range. Each message is cut at 1,500 characters, but the number of
messages and the total are not capped. `slice_tail_chars` (3,000) caps only the part after
the claim. In the large records about 31,000 of the 34,600 characters are claim window, so
the cost varies by a factor of three with the length of the original capture range.

Consequences on the real runs (default 60,000 token cap, and a 250,000 cap):

1. With the default cap a run affords roughly 3 to 8 verifications. A 250,000 cap affords
   roughly 14 to 40. Both real runs with a 250,000 cap used 233,710 and 239,302 input tokens
   and then ended with `token-budget` errors on every remaining stage.
2. Stage 2B runs first, so it can consume the whole budget. In every real run
   `smart_input` was 0. Stages 3 to 7 (consolidation, reflection, synthesis, orientation, all
   on the smart tier) never ran.
3. Verifying all 5,249 unverified memories once would take roughly 33 to 95 million tokens.
   Draining the backlog at 14 to 40 per night would take 4 months to more than a year.

### 4.3 Fix

1. Add `dream.slice_claim_max_chars`, default 6,000. After rendering, if the claim window is
   longer, keep the messages that matter most and drop the rest with a marker line such as
   `[... N messages omitted ...]`. Priority order: messages whose index is in the memory's
   `cited_turn_ids` (the payload already has this field), then the messages nearest the end
   of the range, then the beginning. Never cut a message in the middle of a sentence unless
   it alone exceeds the cap.
2. Validate the key in `config.py` like the other positive integers.
3. Add a per-stage share of the token budget so one stage cannot starve the rest. Suggested
   `dream.stage_budget_share`, default `{"2B": 0.5}`: Stage 2B may use at most 50 percent of
   `max_input_tokens_per_run`. Stages with no entry share the remainder.
4. Charge the budget before the call using a better estimate than characters divided by
   4 for this prompt. The observed ratio is 1.5 to 1.9 characters per token (34,600
   characters to 18,000 tokens, 9,700 to 6,300) because JSON and transcript text tokenise
   densely.

### 4.4 Tests
1. A fixture transcript with 40 messages of 1,500 characters. With the default cap the
   claim window is at most 6,000 characters plus the marker, contains the cited turns, and
   keeps their order.
2. With `slice_claim_max_chars` set very large the output equals today's output.
3. Stage budget: a run with 100 queued verifications and a 100,000 token cap never charges
   more than 50,000 tokens to Stage 2B, and a later smart stage can still run.
4. The estimate used before the call must not be more than 25 percent below the real
   usage reported by the fake provider in the tests.

### 4.5 Acceptance

On the operator corpus, a run of the probe described in Section 7 reports a mean of at most
5,000 input tokens per transcript verification. Stage 3 gets at least some of the budget in
a run with the default settings.

## 5. P5-4: smaller items (low)

### 5.1 Run-row counters are never filled in

`dream_runs.scanned_count`, `clusters_evaluated`, `proposals_created`, `proposals_applied`
and `proposals_rejected` are 0 for every run, including runs that journaled 503 operations.
`dream status` and `dream inspect` therefore show empty counters.

Fix: update these columns when a run finishes, from the same values already written into
`summary_json` (`snapshot.scanned_count`, the evaluated cluster count, the proposal list and
the commit result). Test: after an apply run with known proposals, the columns equal the
counts in the journal and the proposal table.

### 5.2 The theme pass still calls pure-Python `_cosine` for every similar pair

`collector._cluster` computes the pair list with numpy, then re-checks each theme pair with
the pure-Python `_cosine`. In a profile of the real corpus that was 53,270 calls and the
largest part of `_cluster`. It is fast enough today. The number of similar pairs grows
roughly with the square of the corpus, so it is the next scaling limit.

Measured with the real `_cluster` on real vectors tiled with noise (pessimistic, because it
makes similar pairs very dense), with `OMP_NUM_THREADS=2` as Dream sets it:

- 5,400 memories: 10.0 s.
- 21,600 memories: 14.8 s.
- 54,000 memories: 91.6 s for `_cluster` plus 2.9 s for the cluster key loop, 222,172
  deferred pair clusters.

That is acceptable for the 15 minute task limit up to about 50,000 memories. Optional
improvement: have `_edges` yield the similarity it already computed, and call `_cosine` only
for pairs within 1e-4 of a threshold.

## 6. Order of work

1. P5-1 and P5-2 first. Both have verified reference diffs. They remove the remaining
   blockers for safe nightly use and for rollback.
2. P5-3 next. It changes what Dream can afford to do each night.
3. P5-4 last.
4. Run the whole unit suite. Add no failures beyond the known environment-only ones.

## 7. Operator acceptance procedure

Run by the operator on the real machine, not by the agent. Everything uses a scratch copy of
the collection; see the operator runbook sections 4.2 to 4.5.

```powershell
# size and speed of a full no-LLM apply on the scratch copy
Dream run --force --no-llm --json --data-dir $RData | Out-File $out -Encoding utf8
(Get-Item $out).Length / 1MB                 # expect under 5
(Get-Item "$RShared\memory-ledger.db").Length / 1MB  # grows by under 10 MB
```
For P5-3, the operator runs a small probe that wraps `Runner.call` and prints the real
input tokens of each LLM call without printing any memory text. Expect a mean of at most
5,000 tokens for `2B.transcript` calls.
