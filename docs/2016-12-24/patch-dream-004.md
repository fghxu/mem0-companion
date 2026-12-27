# PATCH-DREAM-004: Scale, Scheduler and Recovery Fixes

Applies to: branch feature/dreaming-phase-1a (after 75ab727)
Source: operator rehearsal of Dream on a Windows PC, 2026-12-27, on a copy of a real
5,372 memory collection
Audience: the coding agent. This document is self-contained.

## 1. Summary

### 1.1 Why this patch

The operator tried to install the nightly scheduler and run Dream on the real corpus for the
first time. Nine problems showed up. Three of them block the nightly run completely:

1. The Windows task cannot be installed at all.
2. Stage 1 takes 24 minutes on 5,372 memories, but the task is killed after 15.
3. The first full run trips the circuit breaker and rejects every proposal.

The other six make recovery and operation harder. None of them is exercised by the current
unit tests, which is why they were not caught.

### 1.2 Items

1. P4-1 (blocker): Windows task XML is invalid, so `dream schedule --install` fails.
2. P4-2 (blocker): Stage 1 clustering is O(n^2) in pure Python.
3. P4-3 (blocker): Stage 8 decay floods the batch and trips the circuit breaker.
4. P4-4 (high): `dream restore MEMORY_ID` crashes after changing Qdrant.
5. P4-5 (medium): `snapshot_retention_count` is never enforced.
6. P4-6 (medium): the run row never records its snapshot and ledger backup.
7. P4-7 (medium): a killed run leaves a `RUNNING` row forever.
8. P4-8 (low): `rollback --dry-run` prints almost nothing.
9. P4-9 (low): `orientation_enabled: false` does not stop Stage 7B writing the index.

### 1.3 Rules for this patch
- Do not edit `adapter/core/`.
- Write each test first and watch it fail, then fix (TDD), as in patches 002 and 003.
- Keep every existing behaviour. P4-2 must produce the same clusters as today.
- Keep the pure-Python path as a fallback. Hooks run under a Python without numpy.
- Plain 7-bit ASCII in code comments and docs.
- Related: [PATCH-DREAM-003](./dreaming-patch-003-live-followup.md) and
  [design v3](./mem0-dreaming-architecture-v3.md) sections 9.9 and 9.11.

### 1.4 Evidence base

All numbers below were measured on the operator PC (4 cores, Qdrant 1.20.3, 384-dim vectors).
No LLM was called. Everything ran with `--no-llm` on scratch copies.

- Plan on the full copy: 24 minutes (09:09:50 to 09:33:52 UTC), then
  `CIRCUIT_BREAKER_TRIPPED`, 2,959 proposals, all rejected.
- Plan on a 404 memory project copy: 20 seconds, 231 proposals, all `VALIDATED`.
- Apply on the same 404 memory copy: 23 seconds, 2 journal rows, rollback clean.

## 2. P4-1: Windows task XML is invalid (blocker)

### 2.1 Where

`adapter/mem0_adapter/dream/scheduler.py`, `windows_task_xml`.

### 2.2 Problem

`StartWhenAvailable` is written inside `<CalendarTrigger>`. Task Scheduler only accepts it in
`<Settings>`. `schtasks /Create /XML` then fails:

```text
ERROR: The task XML contains an unexpected node.
(3,166):StartWhenAvailable:
```
`dream schedule --install` therefore never worked on Windows. The existing test
`test_tc_drm_52_windows_task_xml_is_deterministic_and_idempotent` only checks that the text
`StartWhenAvailable>true` appears somewhere, and mocks `subprocess.run`.

### 2.3 Fix

Move the element into `<Settings>`. This exact document was accepted by `schtasks /Create`
on the operator PC and the task ran with exit code 0:

```xml
<Triggers>
  <CalendarTrigger>
    <StartBoundary>2026-01-01T02:30:00</StartBoundary>
    <Enabled>true</Enabled>
    <ScheduleByDay><DaysInterval>1</DaysInterval></ScheduleByDay>
  </CalendarTrigger>
</Triggers>
<Settings>
  <StartWhenAvailable>true</StartWhenAvailable>
  <ExecutionTimeLimit>PT15M</ExecutionTimeLimit>
  <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
  <Priority>7</Priority>
</Settings>
```

### 2.4 Test

Replace the substring assertion with a structural one:

```python
import xml.etree.ElementTree as ET
ns = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
root = ET.fromstring(xml.split("?>", 1)[1])
assert root.find("t:Settings/t:StartWhenAvailable", ns).text == "true"
assert root.find("t:Triggers/t:CalendarTrigger/t:StartWhenAvailable", ns) is None
```

### 2.5 Notes

- The same fix is already applied in the operator's local repo. Apply the identical change so
  the next merge is clean.
- The registered task runs as the current user with `LogonType Interactive`, so it runs only
  while the user is logged on. Document this in the design (section 9.12). Do not change it.

## 3. P4-2: Stage 1 clustering is too slow (blocker)

### 3.1 Where

- `adapter/mem0_adapter/dream/collector.py`: `_cosine` (line 314) and `_cluster` (line 346).
- The same file, `collect` (about line 562): a per-memory scan of the encounters list.

### 3.2 Problem

`_cluster` compares every pair of eligible memories twice (the tight pass and the theme pass),
and every comparison calls `_cosine`, which recomputes both norms with generator sums over
384 values. Measured: 47 microseconds per pair.

1. 5,372 memories is 14.4 million pairs per pass. The measured plan took 24 minutes.
2. Stage 1 has no wall-clock limit. `max_wall_seconds` is checked only before an LLM call
   (`runtime.py` about line 321). The scheduled task is killed after 15 minutes, nothing is
   saved, and the next night starts again from zero.
3. The cost grows with the square of the corpus. Projected for the current code:
   about 5 hours at 20,000 memories, 33 hours at 50,000 and 131 hours at 100,000.

Two smaller traps sit in the same function and will bite at 50,000 memories:

4. `collect` scans the whole encounters list once per memory
  (`for row in encounters if str(row.get("memory_id")) == memory_id`). That is
  O(memories x encounters) and the encounters table grows with every recall.
5. Vectors are stored as Python lists of floats, about 12 KB each. At 50,000 memories that is
   roughly 600 MB. As float32 it is 77 MB.

### 3.3 Measured effect of the fix

Exact blocked matrix multiplication with numpy float32 (blocks of 1,024 rows, upper triangle
only), on the operator PC with all 4 cores:

- 5,397 real vectors: 0.10 s, 822 pairs at or above 0.88.
- 21,588 vectors (real vectors tiled with small noise): 1.4 s.
- 53,970 vectors (same method): 8.1 s, 20,362 pairs at or above 0.88.
- 50,000 random vectors: 6.9 s. This is the pure matrix-multiply floor.
- Extrapolating the quadratic growth: about 30 s at 100,000 and about 2 minutes at 200,000.
- Dream sets `OMP_NUM_THREADS` and friends to `cpu_threads` (2) in `apply_process_limits`.
  Expect up to 2x these times. Still far inside the 15 minute task limit.

The result is exact, so it gives the same pairs as `_cosine`. A previous check on 400 real
vectors gave identical pair sets at thresholds 0.88 and 0.75.

### 3.4 Fix

1. Add a helper `_edges(vectors, order, threshold)` that yields `(i, j)` index pairs with
   cosine at or above `threshold`, for `i < j`, in ascending `(i, j)` order. That order is
   identical to the current nested loops, so cluster order stays deterministic.
2. numpy path:
   - Import numpy lazily inside the helper, after `resources.apply_process_limits` has run,
     so the thread limits take effect. Never import it at module top.
   - Build a float32 matrix in `order`, L2-normalise rows. A zero-norm row or a vector whose
     length differs from the others has no edges (same as `_cosine` returning 0.0).
   - For each block of 1,024 rows compute `block @ matrix[start:].T`, take
     `np.nonzero(sims >= threshold - 1e-4)`, keep `j > i`.
   - For pairs within 1e-4 of the threshold, recompute with `_cosine` (float64) to decide.
   This keeps the result identical to today at the boundary.
3. Fallback: if `import numpy` fails, use the current pure-Python loops unchanged. Log one
   `dream_numpy_missing` event.
4. Use two blocked passes, never a stored pair list, so memory stays bounded:
   - Pass 1: union every pair at or above `tight_cosine_threshold`.
   - Pass 2: for pairs at or above `min(theme - 0.05, tight)`, apply the existing theme rule
     (same project and categories lowers the threshold by 0.05; sessions must differ; skip
     pairs already in one component).
5. Keep `snapshot.vectors` as float32 numpy arrays when numpy is available. Make sure
   `Snapshot.as_dict()` and the run summary never serialise vectors. Check this.
6. Build `encounters_by_memory: dict[str, list]` once in `collect` and use it in both the
   candidate loop and the deferral loop in `_cluster`.
7. Add a Stage 1 wall-clock limit. In `_cluster`, if `time.monotonic()` minus run start
   exceeds `dream.max_wall_seconds` (default 600), raise `Stage1TimeoutError`. `runctl.run`
   catches it, finishes the run as `FAILED` with `error_detail="stage1-timeout"`, and writes
   nothing else. A bounded, explained failure replaces a silent kill by the OS.

### 3.5 Tests

1. Equivalence: 300 random 16-dimension vectors with planted near-duplicates and pairs placed
   exactly on 0.88 and 0.80. `_cluster` with numpy and with numpy disabled
   (monkeypatch the import) must return identical cluster lists.
2. Scale: 3,000 random 384-dimension vectors. `_cluster` with numpy finishes in under 5
   seconds. Mark it `perf`. The pure-Python path would take several minutes.
3. Fallback: make `import numpy` raise. The pure-Python result is unchanged and one
   `dream_numpy_missing` event is logged.
4. Timeout: patch the clock past `max_wall_seconds`. The run ends `FAILED` with
   `stage1-timeout` and no `dream_proposals` rows.
5. Encounters index: 2,000 memories and 2,000 encounters. The candidate loop finishes in
   under 1 second.

### 3.6 Acceptance

On the operator's copy of the real collection, `dream plan --force --no-llm` finishes in
under 60 seconds, down from 24 minutes. The pair counts match the baseline (822 pairs at or
above 0.88 on 5,397 vectors).

### 3.7 Not in this patch (future)

At several hundred thousand memories, switch to incremental neighbour search. Only new or
changed memories ask Qdrant (HNSW, for example `points/search/matrix/pairs` or batched
`query` with `score_threshold`) for their neighbours, as the Mem0 write path does. Nightly cost
then depends on new memories, not corpus size. In a test on the real corpus the Qdrant matrix
API returned all 822 exact pairs at 0.88 or above in about 1 second, but at 50,000 memories
exact numpy takes about 8 seconds, so the extra complexity is not justified yet.

## 4. P4-3: Stage 8 floods the batch and trips the circuit breaker (blocker)

### 4.1 Where

- `adapter/mem0_adapter/dream/runtime.py`: `_decay` (line 1162).
- `adapter/mem0_adapter/dream/validator.py`: `check_blast_radius` (about line 513) and
  `validate_batch`.

### 4.2 Problem

On the full copy the plan held 2,959 proposals. 2,771 were Stage 8 `decay_factor` patches on
memories older than `decay_after_days` (90). The others were 184 `RECALL_IGNORED`, 2 Stage 2B
and 1 Stage 2A `LEDGER_ONLY`, and 1 `ORIENTATION`.

1. Every patch counts as a mutation. 2,771 is far above `max_mutations_per_run` (50), so
   `check_blast_radius` returned `CIRCUIT_BREAKER_TRIPPED` and `validate_batch` rejected
   every proposal. The ledger shows `reject_rule` 3 (`atomic-group-rejected`) on all of them.
   Nothing is applied, the same 2,771 come back the next night, and Dream never makes
   progress. The harmless proposals are lost too.
2. Even without the breaker, the factor `(1 + age/90) ** -0.35` changes a little every day.
   Every old memory would be re-proposed every night, forever.
3. The `encounters >= 3` branch sets `decay_factor = min(1.0, max(floor, age / 2))`. For any
   age of 90 days or more that is always 1.0, so it is a no-op write. Design 9.9 policy 4
   means `age_days / 2` is the age used inside the formula, that is
   `(1 + (age / 2) / 90) ** -0.35`.

### 4.3 Fix

1. Quantise: round the new `decay_factor` to the nearest 0.05, never below `decay_floor`.
   Emit a proposal only if it differs from the current `decay_factor` (payload value, else 1.0)
   by at least 0.05. Never emit a no-op.
2. Fix the `encounters >= 3` formula as in 4.2 item 3.
3. Add `dream.max_decay_mutations_per_run`, default 500. `_decay` emits at most that many
   score-only proposals per run, oldest first. The backlog on this corpus then drains in
   about 6 nights.
4. In `check_blast_radius`, count patches whose only field is `decay_factor` against
   `max_decay_mutations_per_run`, not against `max_mutations_per_run`. Archives from Stage 8
   (`archived_derivable`, `archived`) still count as destructive: they stay under
   `max_archive_fraction` and `max_mutations_per_run`.
5. Keep the fail-closed rule. If a destructive class is over its cap, reject the whole batch
   as today.

### 4.4 Tests

1. 500 synthetic memories older than 90 days plus 3 exact duplicates. The plan status stays
   `PLANNED`, the duplicate proposals survive, and Stage 8 emits no more than the cap.
2. Plan twice on the same day. The second plan emits 0 Stage 8 proposals after the first
   is applied (and the same count if nothing is applied).
3. Advance the clock 30 days. Only memories that cross a 0.05 step get a new proposal.
4. A memory with `encounter_count` 3 and age 400 days gets `decay_factor` below 1.0.
5. A destructive batch over `max_archive_fraction` still returns `CIRCUIT_BREAKER_TRIPPED`.

### 4.5 Acceptance

A plan on the full operator copy ends `PLANNED`, not `CIRCUIT_BREAKER_TRIPPED`.
## 5. P4-4: `dream restore MEMORY_ID` crashes (high)

### 5.1 Where

`adapter/mem0_adapter/dream/committer.py`, `restore_point` (line 73; failing call at line 90).

### 5.2 Problem

`current = led.get_state(memory_id)` returns the whole row, including `memory_id`,
`user_id` and `updated_at`. It is splatted into `led.upsert_state(memory_id, **{**current, ...})`,
which fails with:

```text
Ledger.upsert_state() got multiple values for argument 'memory_id'
```

Qdrant has already been un-archived by then, so the ledger still says archived and deduped.
The CLI returns exit code 1. The only test (`test_dream_commit.py::
test_tc_drm_55_restore_reactivates_and_gc_is_disabled_by_default`) has no ledger row, so it
passes.

### 5.3 Fix

Keep only the real state columns before the splat:

```python
current = {k: v for k, v in (led.get_state(memory_id) or {}).items() if k in ledger.STATE_COLUMNS}
```

If the ledger write still fails, log it and return a non-zero status that says the Qdrant
change was kept. Do not leave the two stores silently different.

### 5.4 Test
Create a ledger `memory_state` row with `archived=1, dream_state="deduped"`, archive the point
in a fake Qdrant, run `restore_point`. Assert Qdrant is active, the ledger row is active with
`superseded_by` cleared, and no exception is raised.

## 6. P4-5: snapshot retention is never enforced (medium)

### 6.1 Where

`adapter/mem0_adapter/qdrant_rest.py` (class `QdrantRest`) and `dream/commit_core.py`
(lines 1089 and 1328, the two commit paths).

### 6.2 Problem

`dream.snapshot_retention_count` (5) is validated and design 9.11 says older Dream snapshots
and ledger backups are deleted after a successful commit. Nothing deletes anything and
`QdrantRest` has no list or delete method. Each apply run leaves a snapshot of about 390 MB
and a ledger backup in `<shared>/dream/backups`. The collection already holds snapshots that
Dream did not create. They must never be touched.

### 6.3 Fix

1. Add `QdrantRest.list_snapshots()` (GET `/collections/<c>/snapshots`, returns name,
   creation_time, size) and `delete_snapshot(name)` (DELETE `.../snapshots/<name>`).
2. After a `COMPLETED` or `PARTIAL` apply commit, prune:
   - Take the runs of this user with a non-null `qdrant_snapshot_name` (see P4-6),
     newest first.
   - Keep the newest `snapshot_retention_count`. Delete the snapshot of every older run and
     the matching `memory-ledger-<run_id>.db`.
   - Delete only snapshots whose name is recorded in `dream_runs`. Never delete any other.
   - A failed delete is logged and never fails the run.
3. Print the pruned names in the run summary.

### 6.4 Tests
With a fake client holding 7 snapshots, 6 named in `dream_runs` plus one foreign snapshot:
after pruning with retention 3, exactly the 3 oldest Dream snapshots are deleted, the foreign
snapshot is still there, and the matching ledger backups are removed.

## 7. P4-6: the run row does not record its recovery artefacts (medium)

### 7.1 Where

`qdrant_rest.py` `snapshot()` (line 177) and `commit_core.py` lines 1089 and 1328.
`dream_runs.qdrant_snapshot_name` and `ledger_backup_path` exist in `ledger.py` (line 64) and
are never written.

### 7.2 Problem

`snapshot()` returns a bool, so the snapshot name is thrown away. To restore, the operator
has to guess from timestamps which snapshot belongs to which run.

### 7.3 Fix

1. `snapshot()` returns the snapshot name (str) on success and `None` on failure. Truthiness
   is unchanged, so `if not client.snapshot()` still works and mocks that return `True`
   keep working.
2. At both commit sites, after the snapshot and the ledger backup, run
   `UPDATE dream_runs SET qdrant_snapshot_name=?, ledger_backup_path=? WHERE run_id=?`.
   Store `None` when the commit is index-only and no snapshot was taken.
3. `dream inspect` already prints every run column, so both values appear with no further
   change.

### 7.4 Test

An apply run against a fake client returning `"snap-1"`: the run row holds `snap-1` and a
`ledger_backup_path` that exists. An index-only run stores `NULL` for the snapshot.
## 8. P4-7: a killed run leaves a RUNNING row (medium)

### 8.1 Where

`adapter/mem0_adapter/dream/committer.py`, `reconcile_runs` (line 287), called from
`runctl.run` while the Dream lock is held and before the new run row is inserted.

### 8.2 Problem

`reconcile_runs` only repairs `COMMITTING` runs. A run killed during collection, for example
by the 15 minute task limit, stays `RUNNING` forever. After a rollback restore it also shows
as `RUNNING`. It does not block later runs, because the lock is an OS file lock released when
the process dies. But `dream status` and `inspect` show a run that never ends.

### 8.3 Fix

In `reconcile_runs`, after the `COMMITTING` repair, mark every other `RUNNING` row of this
user as `FAILED` with `error_detail="killed-or-crashed"` and `completed_at` set. This is safe
because the caller holds the Dream lock, so no other worker can be alive. Exclude the current
run id if the call order is ever changed.

### 8.4 Test

Insert a `RUNNING` row with an old heartbeat, then call `runctl.run`. The old row becomes
`FAILED` with `killed-or-crashed` and the new run proceeds.

## 9. P4-8 and P4-9: smaller items (low)

### 9.1 P4-8: `rollback --dry-run` prints almost nothing

`committer.rollback_run` (line 338) returns only `later_runs` for a dry run. The design says it
prints the plan. Return, without writing anything:
```json
{"status": "DRY_RUN", "run_id": "...", "later_runs": [],
 "would_restore": [{"journal_id": 1, "op_type": "QDRANT_PATCH", "target_memory_id": "...",
   "fields": {"epistemic_status": {"current": "unverifiable", "restore_to": null,
                                    "will_restore": true}}}],
 "would_conflict": []}
```

Compute it by reading the current payloads with `client.retrieve` and comparing each recorded
`after` value. Test: after an applied run, a dry run lists every journal row, and a later
manual edit of one field appears under `would_conflict`.

### 9.2 P4-9: `orientation_enabled: false` still writes the index

`orientation_enabled` is read only by `dispatcher.py` (line 221), which injects the block
into new chats. Stage 7B (`runtime._orientation`, line 1102) runs regardless, so an apply run
with the flag off still writes `dream-index.<user>.json` and journals an `INDEX_WRITE`.
Skip Stage 7B when `orientation_enabled` is false, unless the stage was named in `--stages`
or `--orient-only` was given. Test: a default-stage apply run with the flag off produces no
`INDEX_WRITE`; `--orient-only` with the flag off still does.

## 10. Operator notes on LLM budget (no code change)

These explain what the operator will see after P4-2 and P4-3 land. They are configuration
guidance, not part of the code patch.

1. `max_input_tokens_per_run` (60,000) is the TOTAL input across both tiers, and a run stops
   at 90 percent of it (54,000). `max_smart_input_tokens_per_run` (40,000) is a subset of it.
   Usage is charged from the real usage returned by the provider.
2. Each call carries a fixed prompt of about 500 to 650 tokens (system prompt plus the
   structured-output schema). The average memory is 249 characters, about 62 tokens. A
   transcript verification adds the claim window and up to 3,000 characters (about 750
   tokens) of following conversation. That is roughly 1,500 to 2,500 tokens per verification
   (estimate; the transcript part was not measured).
3. Stage 2B verification runs first and takes up to 40 memories per run. At that size it
   uses most or all of the 54,000 tokens, so Stage 3 consolidation may never run in the
   first nights.
4. Suggested operator values once P4-2 and P4-3 are merged, for apply mode:
   `max_input_tokens_per_run` 250,000, `max_smart_input_tokens_per_run` 100,000,
   `max_output_tokens_per_run` 40,000 and `max_verifications_per_run` 100. That is about
   $1 per night at $4 per million tokens blended.
5. All 5,407 memories as plain text are only about 336,000 tokens. Verifying every memory
   once, with transcripts, is roughly 8 to 13 million tokens, a one-time cost. Plan mode
   spends tokens like apply mode but saves no results, so it re-verifies the same newest
   memories each night. Keep the plan-mode soak short.

## 11. Order of work and final acceptance

1. P4-1 first (one line move plus a test).
2. P4-2, then P4-3 (they unblock the nightly run).
3. P4-4 to P4-9 in any order.
4. Run the whole unit suite. Add no failures beyond the known environment-only ones.
5. Final acceptance on the operator PC, run by the operator, not by the agent:

```powershell
dream schedule --install --data-dir C:\Users\fxu\.mem0\vscode-copilot-plugin
dream plan --force --no-llm --json --data-dir <scratch copy of the full collection>
```

 Expected: `installed`, and a plan that ends `PLANNED` in under 60 seconds.
