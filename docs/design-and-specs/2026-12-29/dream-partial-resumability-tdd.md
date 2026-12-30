# Dream Partial-Resumable Cluster Checkpointing — TDD Test Cases

All tests MUST run offline with temporary data directories, `FakeQdrantRest`,
temporary registries/ledgers, and fake LLM clients. No live provider, Qdrant,
or `C:\Users\...\.mem0` data may be used.

Suggested new test files:

- `tests/unit/test_dream_partial_resume_runtime.py`
- `tests/unit/test_dream_partial_resume_runctl.py`
- `tests/unit/test_dream_partial_resume_collector.py`

Existing tests to update where noted:

- `tests/unit/test_dream_cost_fix.py`
- `tests/unit/test_dream_cost_runtime.py`
- `tests/unit/test_dream_runtime_audit.py`

Each test below should be written first (RED) before implementing the
corresponding requirement.

---

## A. Runtime cluster progress

### TR-RESUME-01 — Successful cluster stages produce complete clusters

**Requirements:** DRM-RESUME-10..19, 20..23

**Setup**

- Snapshot with two selected clusters: `C1 = ("a", "b")` key `k1`,
  `C2 = ("c", "d")` key `k2`; all four points active, two sessions.
- Fake LLM client returns valid `ClusterTriage`, `ReflectionBatch`,
  `SynthesisProposal`, `ProcedureProposal` as needed; no failures.
- `runtime.execute(cfg, snapshot, run_id="resume-ok", stages=None, ...)` with a
  fake Qdrant/commit environment or via a minimal pipeline harness that
  exercises `_Runner.call`.

**Action:** execute the full cluster stages.

**Assert**

- `result["cluster_progress"]["complete"]` contains both `k1` and `k2`.
- `result["cluster_progress"]["incomplete"] == {}`.
- `result["partial"] is False`.

### TR-RESUME-02 — One reflection failure marks only that cluster incomplete

**Requirements:** DRM-RESUME-10..15, 20, 23

**Setup**

- Two selected clusters `k1`, `k2`; triage succeeds for both.
- Fake smart client raises `StructuredOutputError` when called for the
  `ReflectionBatch` of `k2` (identify by record IDs), succeeds for `k1`.

**Action:** execute stages including `4.reflect`.

**Assert**

- `result["partial"] is True`.
- `result["cluster_progress"]["complete"] == ["k1"]`.
- `result["cluster_progress"]["incomplete"]["k2"] == "structured-output"`.
- The error entry for stage 4 carries `cluster_key == "k2"`.
- `k1` is not blocked by `k2`'s error.

### TR-RESUME-03 — Each cluster-scoped stage maps its error to the cluster key

**Requirements:** DRM-RESUME-15, 20, 21

**Parametrize** the failing call per stage:

| Case | Stage / prompt key | Function | Cluster key source |
|---|---|---|---|
| 1 | `2B` / `2B.triage` | `_triage` | `key` |
| 2 | `2C` / `2C.reask` | `_triage` | `key` |
| 3 | `3` / `3.consolidate` | `_consolidation` | `key` |
| 4 | `4` / `4.reflect` | `_reflection` | `key` |
| 5 | `5` / `5.synthesis` | `_synthesis` | memo `cluster_key` |
| 6 | `6` / `6.procedure` | `_procedures` | memo `cluster_key` |

**Setup**

- Two clusters `k1` and `k2`; fake client succeeds for all calls except the
  chosen stage for `k2`.
- Construct minimal valid models for the other stage calls (or invoke the
  single stage helper directly with a `_Runner` whose `cluster_incomplete` is
  initialized).

**Assert**

- The failed call marks `k2` incomplete with the expected reason.
- `k1` remains complete when invoked through the full cluster stage flow.
- The `run.errors` entry has `stage`, `unit`, `error`, and `cluster_key ==
  "k2"` (where applicable).
- No raw prompt/memory text appears in errors/logs.

### TR-RESUME-04 — Disabled tier marks subsequent clusters incomplete

**Requirements:** DRM-RESUME-15, 18

**Setup**

- Fake client returns outputs above the output-cap tolerance three times so
  the smart tier is disabled (`output_cap_violations == 3`, `run.partial ==
  True`).
- Have a remaining selected cluster whose next smart reflection call is
  skipped because `tier in disabled_tiers`.
- Use `run.call(..., cluster_key="k2")` directly or run stage 4 with two
  clusters.

**Assert**

- The current valid call does not mark its own cluster incomplete.
- The subsequent call skipped due to the disabled tier returns `None` and
  marks `k2` incomplete with `tier-disabled`.
- `k1` (if it had already completed all its calls before disable) remains
  complete.

### TR-RESUME-05 — Token-budget failure marks the active cluster incomplete

**Requirements:** DRM-RESUME-15

**Setup**

- `_Runner` with `max_input_tokens_per_run=1` or monkeypatch
  `budget.allow` to return `False`.
- Call `run.call(..., cluster_key="k1")`.

**Assert**

- Returns `None`.
- `run.partial is True`.
- `run.errors[-1] == {"stage": ..., "unit": ..., "error": "token-budget",
  "cluster_key": "k1"}`.
- `run.cluster_progress()["incomplete"]["k1"] == "token-budget"`.

### TR-RESUME-06 — Wall-clock stop marks the active cluster incomplete

**Requirements:** DRM-RESUME-15

**Setup**

- `_Runner` with `started = time.monotonic() - 10_000` and
  `dream.max_wall_seconds = 1`.
- Call `run.call(..., cluster_key="k1")`.

**Assert**

- Returns `None`, `run.partial is True`.
- `k1` incomplete with reason `wall-time`.

### TR-RESUME-07 — Stage 5 embedding error marks its cluster incomplete and partial

**Requirements:** DRM-RESUME-22

**Setup**

- Fake smart client returns a valid `SynthesisProposal` for a memo with
  `cluster_key="k1"` and `parents=["a", "b"]`.
- Fake memory/embedding client raises on `embedding_model.embed`.
- Another memo for `k2` is not affected.

**Assert**

- `run.partial is True`.
- The Stage 5 error entry has `cluster_key == "k1"` and
  `error` containing the sanitized embedding diagnostic.
- `k1` is in `cluster_incomplete` with `embedding-error`.

### TR-RESUME-08 — Global-stage errors do not mark completed clusters incomplete

**Requirements:** DRM-RESUME-23

**Setup**

- Two selected clusters complete their cluster stages successfully.
- Inject a failure in a global stage, e.g. `2B.transcript` verification or
  `7A.categories`, using a fake client that raises for that prompt key.
- Run `runtime.execute` with fake Qdrant/commit or assert at `run` level after
  invoking `_verification` / `_categories` separately with a cluster-complete
  runner.

**Assert**

- `run.partial is True`.
- `run.cluster_progress()["complete"]` still contains both cluster keys.
- `run.cluster_progress()["incomplete"] == {}`.

### TR-RESUME-09 — Cluster with no eligible LLM work is complete/clean

**Requirements:** DRM-RESUME-11, 13

**Setup**

- Selected cluster with two members that do not qualify for triage (no near
  or escalated pairs), reflection (same session or inactive), etc.
- Run cluster stages; no LLM calls are made.

**Assert**

- The cluster appears in `cluster_progress()["complete"]`.
- No incomplete reason is recorded.

### TR-RESUME-10 — `cluster_progress` contains no memory or prompt text

**Requirements:** DRM-RESUME-19, 82

**Setup**

- Run one complete and one failing cluster with distinctive memory text and
  prompt marker strings.

**Assert**

- `json.dumps(result["cluster_progress"])` contains neither marker nor any
  memory text.
- Only cluster keys and bounded reason strings appear.

---

## B. runctl cache filtering and partial persistence

### TR-RESUME-11 — `_cache_statuses` complete-key filtering

**Requirements:** DRM-RESUME-30, 31, 32

**Setup**

- Snapshot with `cluster_keys={("a","b"):"k1", ("c","d"):"k2",
  ("e","f"):"k3"}`, `evaluated_clusters=[["a","b"],["c","d"],["e","f"]]`.
- Proposals: `p1` maps to `k1`, `p2` maps to `k2`, `p3` maps to `k3`.

**Action / Assert**

1. Legacy `complete_keys=None` call returns all evaluated keys (`k1..k3`),
   matching current behavior.
2. `complete_keys={"k1","k2"}`, `applied_ids=["p1"]` returns
   `{"k1": "PROCESSED", "k2": "CLEAN"}` and omits `k3`.
3. `complete_keys=set()` returns `{}`.
4. With `stages="4"` (not all cluster stages), returns `{}` regardless of
   `complete_keys`.

### TR-RESUME-12 — Partial apply persists only completed cluster cache rows

**Requirements:** DRM-RESUME-34, 36, 37, 38, 42

**Setup**

- Use a fake collector/snapshot with two clusters `k1`, `k2`,
  `evaluated_clusters`.
- Fake pipeline returns:
  - `proposals`: one applied proposal for `k1` (or no proposals; test both),
    and an error for `k2`;
  - `operations`: one deterministic operation for `k1` if needed, or empty;
  - `errors`: one stage-4 error mapped to `k2`;
  - `partial: True`;
  - `cluster_progress: {"complete": ["k1"], "incomplete": {"k2":
    "structured-output"}}`.
- Fake committer returns `status="COMPLETED"`, `applied_proposal_ids=["p1"]`
  when operations exist (so runctl sets overall `PARTIAL` from pipeline
  partial).
- `mode="apply"`, `force=True`.

**Assert**

- `result["status"] == "PARTIAL"`.
- `dream_cluster_cache` rows for this run:
  - `k1` exists with `PROCESSED` (or `CLEAN` if no applied proposal);
  - `k2` has no row.
- Existing prior row for `k2` (insert before run) is unchanged.
- `summary["cluster_progress"] == {"complete": 1, "incomplete": 1,
  "incomplete_reasons": {"k2": "structured-output"}}`.
- `result["cluster_progress"]` preserves the full key lists.

### TR-RESUME-13 — Partial apply persists CLEAN complete clusters

**Requirements:** DRM-RESUME-32, 36

**Setup**

- Pipeline returns no proposals for complete cluster `k1`, one error for `k2`,
  `partial: True`, no operations.
- Fake commit path not used or returns `applied=0`.

**Assert**

- `k1` gets a `CLEAN` cache row even though status is `PARTIAL`.
- `k2` gets no row.
- `dream_runs.status == "PARTIAL"`.

### TR-RESUME-14 — Cluster-scoped commit failure excludes affected cluster

**Requirements:** DRM-RESUME-34, 35

**Setup**

- Complete clusters `k1`, `k2`; submitted operations for cluster-scoped
  proposals `p1 -> k1` and `p2 -> k2`; fake commit returns `status="PARTIAL"`,
  `applied_proposal_ids=["p1"]` (or journal rows showing p2 aborted/skipped),
  or a readback mismatch naming the target of p2.
- Pipeline has `cluster_progress.complete=["k1","k2"]`, `partial=False`.

**Assert**

- `k1` is written to cache.
- `k2` is omitted.
- Overall status is `PARTIAL`.

Also assert the non-blocking cases:

- A validation-rejected proposal (not in `result["operations"]`) does not block
  its cluster; that cluster is cached `CLEAN` unless another applied proposal
  maps to it.
- A global-stage proposal/operation (no `cluster_key`, e.g. 7A/7B/5 refresh)
  that fails, even if it targets a cluster member, does **not** block the
  cluster's cache row.
- A failure string with no proposal/target mapping does **not** clear all
  cacheable statuses.

### TR-RESUME-15 — Legacy pipeline without cluster_progress stays completed-only

**Requirements:** DRM-RESUME-39

**Setup**

- Fake pipeline returns `partial: True`, proposals/operations, but **no**
  `cluster_progress`; and a second case with `partial: False`.

**Assert**

- Partial legacy run: no `dream_cluster_cache` row is written.
- Completed legacy run: existing cache behavior is unchanged (no new
  commit-result filtering).

### TR-RESUME-16 — Complete run cache behavior unchanged

**Requirements:** DRM-RESUME-02, 36

**Setup**

- Fake pipeline returns all clusters complete, `partial: False`,
  `cluster_progress.complete=["k1","k2"]`, `incomplete={}`; commit applies
  proposals for `k1`; `k2` has no proposals.

**Assert**

- `status == "COMPLETED"`.
- Cache rows `k1=PROCESSED`, `k2=CLEAN`.
- No regression from pre-patch behavior.

### TR-RESUME-17 — Plan, no_llm, and orient-only still write nothing

**Requirements:** DRM-RESUME-40

**Setup**

- Plan run with complete cluster progress and fake pipeline; apply run with
  `no_llm=True`; completed and partial `orient_only=True` runs.

**Assert**

- `dream_cluster_cache` and `dream_cluster_memos` row counts are unchanged
  (zero for a fresh temp ledger) for all four.
- Plan result status remains `PLANNED`; orient-only completed remains
  `COMPLETED`, partial remains `PARTIAL`.

### TR-RESUME-18 — Partial run rollback removes its cache rows

**Requirements:** DRM-RESUME-53

**Setup**

- Create a partial run that persisted one `k1` cache row (partial runs write
  no memo rows) and a completed run with its cache and memo rows; call
  `committer.rollback_run` for the partial run.

**Assert**

- Cache row for the partial run is deleted.
- Rows belonging to the other run are unaffected.

### TR-RESUME-18b — Partial runs write no memo rows; completed runs do

**Requirements:** DRM-RESUME-50, 51

**Setup**

- Run a fake apply pipeline that returns a Stage 4 MEMO proposal (with
  `cluster_key`, text, parents, memo_kind) and `partial: True` with one
  complete and one incomplete cluster.
- Then run a second fake apply pipeline with `partial: False` and a COMPLETED
  outcome, plus a completed cluster and a memo proposal.

**Assert**

- Partial run: its cache row for the complete cluster exists, and **no**
  `dream_cluster_memos` row has the partial run's `run_id`.
- Completed run: its memo row exists with the completed run's `run_id`.

### TR-RESUME-19 — Partial cluster is selected next run; completed cluster is skipped

**Requirements:** DRM-RESUME-36, 37 plus collector cache behavior

**Setup**

- End-to-end collector/runctl test with three candidate clusters and
  `limit_clusters=2` or `max_clusters_per_run=2`.
- First run: pipeline marks one selected cluster complete and one incomplete;
  commit persists cache row only for the complete one.
- Second `collector.collect` uses the same temp Qdrant/registry/ledger.

**Assert**

- On the second collect, the completed cluster appears in `clean_clusters` /
  `cached_cluster_count == 1` and is not in `clusters`.
- The previously incomplete cluster key is selected again (or remains in
  `deferred_clusters` if the selection window is filled by other uncached
  clusters, but it is never skipped as cached).
- No cache row exists for the incomplete key.

---

## C. Memo reuse safety

### TR-RESUME-20 — Partial-run memos are not loaded as cached memos

**Requirements:** DRM-RESUME-50, 51, 52

**Setup**

- Temp ledger with `dream_runs` rows:
  - `run-partial` status `PARTIAL`;
  - `run-complete` status `COMPLETED`.
- Insert `dream_cluster_memos` rows for cluster key `k1` from
  `run-partial` and key `k2` from `run-complete` (both with parent IDs and
  statements).
- Collect/load memo cache for clusters whose keys are `k1` and `k2` using the
  collector query logic.

**Assert**

- `snapshot.memo_cache` contains entries for `k2` only.
- It contains no entries from `run-partial`.
- If a `PARTIAL` run is followed by re-evaluation of the same cluster, Stage 4
  is not skipped due to partial-run memo rows.

### TR-RESUME-21 — Completed-run memo rows are still reused

**Requirements:** DRM-RESUME-50, 52

**Setup**

- Same as TR-RESUME-20 but only `run-complete` memo rows exist for selected
  cluster key.
- Run `runtime._reflection` with a snapshot containing `memo_cache` for the
  cluster key.

**Assert**

- `memo_cache_hits == 1`.
- No Stage 4 LLM call is made.
- `run.memos` contains the cached memo with `fresh=False` and `cached=True`.
- Stage 5/6 do not call the LLM for the cached memo (existing behavior).

---

## D. Cache key version 3

### TR-RESUME-22 — Cache key version and material tests

**Requirements:** DRM-RESUME-04..07, 60..62

**Update existing `tests/unit/test_dream_cost_fix.py::test_cost_versions_and_cache_key_material`
and `test_cache_key_covers_all_member_descriptor_fields`:**

- Assert `DREAM_PIPELINE_VERSION == "3.2.0"`.
- Assert `collector.CLUSTER_CACHE_KEY_VERSION == "3"`.
- Assert `prompts.PROMPT_VERSION == "2"`.
- Assert `cluster_key` changes for `memory_id`, `hash`, `dream_state`,
  `origin`, `verbatim`, `project_id`, `session_id`.
- Assert `cluster_key` does **not** change for changes only to `categories`,
  `tags`, `encounter_count`, or `epistemic_status`.

### TR-RESUME-23 — Category metadata update does not invalidate cluster cache

**Requirements:** DRM-RESUME-65

**Setup**

- Build a snapshot with one tight cluster `m1`, `m2`; compute key and cache row.
- Mutate only `m1`'s payload `categories` (e.g. `["workflows"]`) in the fake
  Qdrant point, leaving text/hash/dream_state/etc unchanged.
- Re-run `collector.collect` with the cache row present.

**Assert**

- The cluster key is unchanged.
- The cluster is skipped as cached (`cached_cluster_count == 1`).
- If `m1`'s text/hash changes instead, the key changes and the cluster is
  selected again.

### TR-RESUME-24 — Collector and runtime cache keys agree

**Requirements:** DRM-RESUME-63

**Setup**

- Snapshot with selected cluster and full points/provenance/states.

**Assert**

- `collector._cluster_key_for(snapshot, cfg, cluster)` equals
  `runtime._cluster_key(run, members)` for the same inputs.

---

## E. Verification progress with pinned watermark

### TR-RESUME-25 — Verified hash-matching memories are not requeued by a pinned watermark

**Requirements:** DRM-RESUME-70..74

**Setup**

- Temp ledger with `dream_checkpoints.watermark_at` older than the memories'
  provenance timestamps.
- Create 60 atomic points with provenance timestamps after the watermark.
- Mark 40 as verified:
  - `memory_state.epistemic_status="transcript_verified"`;
  - `last_dreamed_hash == payload.hash`;
  - `last_dream_run_id` set.
- Leave 20 with no state / mismatched hash.
- Config `dream.max_verifications_per_run=40`.

**Action:** `collector.collect(...)`.

**Assert**

- `snapshot.verification_queue` contains only the 20 unverified/stale-hash
  memories.
- None of the 40 verified hash-matching memories appear in `verification_queue`.
- The pinned watermark still causes `deferred_min_at` to reflect remaining
  unverified candidates, but does not requeue verified ones.

### TR-RESUME-26 — Existing committed-hash behavior remains

**Requirements:** DRM-RESUME-71, 74

**Update/keep `tests/unit/test_dream_cost_commit_hashes.py`:**

- Existing `test_committed_hash_controls_verification_queue` must remain green:
  unchanged verified hash -> not queued; changed payload hash -> queued.
- Existing self-seeding test (`memory_state.updated_at` / encounters / session
  updates do not requeue verified memory) must remain green.
- Add an assertion with provenance timestamp after the watermark to cover the
  pinned-watermark bug: verified hash-matching memory stays out of the queue.

### TR-RESUME-27 — Completed-run memo ordering uses run timestamps

**Requirements:** DRM-RESUME-86

- Two completed runs with opposite run-ID vs timestamp ordering (`run-z-older`
  earlier, `run-a-newer` later) must load only the newer run's memo rows.
- NULL/empty `completed_at` falls back to `started_at`; ties break by
  `started_at`, `run_id`, `memo_index`.

### TR-RESUME-28 — Completed run with zero memos clears prior memo rows

**Requirements:** DRM-RESUME-87, 88

- Insert completed-run memo rows for `k1`; run a completed pipeline that
  evaluates `k1` and produces no memo proposals.
- Assert no `dream_cluster_memos` rows remain for `k1`.

### TR-RESUME-29 — Mismatch and PROCESSED clarifications

**Requirements:** DRM-RESUME-90, 91

- A dict mismatch with an unknown proposal ID and a target mapped to a
  submitted cluster operation blocks that cluster.
- A target shared by two complete clusters plus a global operation blocks both
  clusters on readback mismatch.
- A global applied proposal with no explicit `cluster_key` never marks a
  complete cluster `PROCESSED` in the resumable path.

### TR-RESUME-30 — Finalization failure leaves no new cache/memo rows

**Requirements:** DRM-RESUME-94

- Monkeypatch `_finish_run` to raise before/after its commit and monkeypatch
  `_persist_run_memos` to raise after writing: the run returns `FAILED`, no
  new cache or memo rows exist for that run, and the persisted FAILED summary
  has `cluster_cache == {}`.
- Existing commit/journal/recovery tests remain the coverage for already-
  committed Qdrant/journal side effects.

---

## F. Non-regression suite

Run at minimum:

```powershell
python -m pytest `
  tests/unit/test_dream_partial_resume_runtime.py `
  tests/unit/test_dream_partial_resume_runctl.py `
  tests/unit/test_dream_partial_resume_collector.py `
  tests/unit/test_dream_cost_budget.py `
  tests/unit/test_dream_cost_commit_hashes.py `
  tests/unit/test_dream_cost_config.py `
  tests/unit/test_dream_cost_fix.py `
  tests/unit/test_dream_cost_runtime.py `
  tests/unit/test_dream_prompts.py `
  tests/unit/test_dream_runtime_audit.py `
  tests/unit/test_dream_scale.py `
  tests/unit/test_ledger.py `
  tests/unit/test_status_dream.py
```

Expected coverage changes:

- Existing tests asserting pipeline `3.1.0` or cache key version `2` updated to
  `3.2.0` / `3`.
- Existing tests asserting all member descriptor fields affect the cache key
  rewritten to the v3 exclusion list.
- Existing `test_run_partial_summary_contains_sanitized_errors` remains green
  and can be extended to assert `cluster_progress` is present and sanitized.
- Existing `test_cache_statuses_mark_only_applied_proposal_clusters_processed`
  remains green for the default `complete_keys=None` path.
