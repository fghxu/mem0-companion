# Dream Partial-Resumable Cluster Checkpointing — Design

## 1. Problem

A Dream `apply` run is currently all-or-nothing for cluster progress.

Observed on the local 6000-memory preparation work:

- A run with one failed LLM call or one skipped stage ends `PARTIAL`.
- Validated proposals that did succeed are committed, but the cluster cache is
  not written because `runctl._persist_cluster_cache` is gated on
  `status == "COMPLETED"`.
- Every evaluated cluster is therefore selected again on the next run, paying
  for the same triage/reflection/synthesis/procedure LLM calls.
- `run.partial` is a single run-wide boolean. `run.errors` does not identify
  which cluster failed, and some cluster-scoped calls use non-cluster unit IDs
  (`4.reflect` uses the cluster index, `5.synthesis` and `6.procedure` use a
  memo proposal id).
- `_cache_statuses` only knows `CLEAN` and `PROCESSED`. It cannot distinguish
  a genuinely clean cluster from a cluster that was skipped because the run
  stopped or a call failed. That is why the existing code deliberately leaves
  the cache untouched on `PARTIAL`.

There are two additional causes of repeated work that would defeat the benefit
of persisting partial progress:

1. **Cache-key churn from Dream's own metadata updates.** Cache key v2 includes
   `categories`, `tags`, `encounter_count`, and `epistemic_status`. Non-cluster
   stages such as 7A categories and 2B verification mutate those fields, so a
   cluster that completed in run N can have a different key in run N+1 and
   miss the cache anyway.
2. **Verification requeue while the watermark is pinned.** The collector
   currently treats `provenance_at >= watermark` as a verification candidate
   condition even when `memory_state.last_dreamed_hash == payload.hash` and an
   `epistemic_status` already exists. When the verification queue exceeds
   `max_verifications_per_run`, the deferred candidate watermark stays pinned
   and the same already-verified memories are requeued every run.

## 2. Goals and non-goals

### Goals

- Keep the overall run status `PARTIAL` when any unit fails or any stage stops
  early.
- Track completion per selected cluster and persist a `dream_cluster_cache` row
  for every cluster that completed all of its cluster-scoped work cleanly, even
  when the run is `PARTIAL`.
- Never write a cache row for a failed, skipped, or commit-incomplete cluster.
- Allow the next run to skip completed clusters and retry only failed or
  unfinished clusters.
- Prevent partial-run Stage 4 memos from being treated as complete cached memos
  in a way that skips Stage 5/6 for an unfinished cluster.
- Make the cluster cache key stable across Dream-owned metadata changes that do
  not affect cluster-stage inputs.
- Stop already-verified, hash-unchanged memories from being requeued solely
  because the checkpoint watermark is pinned.
- Preserve plan-mode immutability, `no_llm` non-caching, staged-journal
  semantics, rollback semantics, and all existing completed-run behavior.

### Non-goals

- No change to the staged journal or commit protocol.
- No new ledger tables or schema version bump.
- No change to Stage 5/6 per-run call-cap semantics (those caps remain
  intentional best-effort limits and do not themselves mark a run partial).
- No per-retrieval progress tracking for `2B.recall`; the recall queue can
  still repeat while the watermark is pinned. This is a separate follow-up.
- No change to `plan` mode cache persistence (plan mode never writes
  `dream_cluster_cache` or `dream_cluster_memos`).
- No change to `adapter/core/`.
- No change to live config, Qdrant data, or ledger data from implementation or
  tests.

## 3. Terminology

- **Selected cluster**: a cluster in `snapshot.clusters` selected for evaluation
  in this run (uncached clusters up to `max_clusters_per_run`/`limit_clusters`).
- **Cluster-scoped stage**: a stage whose work belongs to a selected cluster
  and is skipped when that cluster is cached: 2A deterministic dedupe,
  2B triage, 2C reask, 3 consolidation, 4 reflection, 5 synthesis (fresh memos),
  6 procedures (fresh memos).
- **Global stage**: a stage that runs independently of the cluster selection
  and remains active even when clusters are cached: 2B transcript verification,
  2B recall verification, 5 refresh, 7A categories, 7B orientation, decay, wiki.
- **Complete cluster**: a selected cluster whose cluster-scoped work finished
  without any failed/skipped LLM call and whose operations, if any, applied
  cleanly.
- **Incomplete cluster**: a selected cluster with at least one error, skipped
  call because a tier/budget/wall-clock limit stopped work, or an operation
  that did not apply cleanly.

## 4. Design — Part A: Per-cluster completion tracking

### 4.1 Runtime state and API

File: `adapter/mem0_adapter/dream/runtime.py`.

Add to `_Runner`:

```python
self.cluster_order: list[str] = []
self.cluster_incomplete: dict[str, str] = {}
```

Add helper methods:

```python
def begin_cluster_tracking(self) -> None:
    """Register every selected cluster key in selection order."""

def mark_cluster_incomplete(self, cluster_key: str | None, reason: str) -> None:
    """Record the first reason a cluster cannot be cached; set partial."""

def cluster_progress(self) -> dict:
    """Return {"complete": [...keys...], "incomplete": {key: reason}}."""
```

`begin_cluster_tracking` uses `snapshot.cluster_keys[tuple(cluster)]`; if a key
is missing it computes the same key via `_cluster_key(self, members)` and
stores it on the snapshot for consistency. `runtime.execute` calls it
immediately after constructing `_Runner`.

`cluster_progress()` considers only keys in `cluster_order`:

- `complete` contains keys not present in `cluster_incomplete`.
- `incomplete` maps the remaining keys to their first reason.

`mark_cluster_incomplete`:

- ignores a falsy key;
- records the first reason with `setdefault`;
- sets `self.partial = True`;
- logs `cluster_incomplete` once per key with `cluster_key` and `reason`
  (bounded diagnostic fields only; no memory text or prompt text).

### 4.2 `run.call` changes

Change the signature to:

```python
def call(self, tier, model, records, stage, unit, *, prompt_key,
         cluster_key: str | None = None):
```

Add the optional `cluster_key` parameter to every internal error entry and
error/token-budget log when it is non-empty. When `cluster_key` is omitted,
existing error and log shapes remain unchanged for compatibility.

Failure/stop paths:

| Branch in `run.call` | Cluster action | Reason |
|---|---|---|
| `tier in self.disabled_tiers` (before call) | mark incomplete if `cluster_key` supplied | `tier-disabled` |
| `max_wall_seconds` reached | mark incomplete if `cluster_key` supplied | `wall-time` |
| token-budget gate before reservation | mark incomplete if `cluster_key` supplied | `token-budget` |
| token-budget gate after reservation | mark incomplete if `cluster_key` supplied | `token-budget` |
| exception with `StructuredOutputError("Dream token budget exhausted")` | mark incomplete if `cluster_key` supplied | `token-budget` |
| any other exception from provider/structured call | mark incomplete if `cluster_key` supplied | provider reason (`llm-auth`, `llm-unreachable`, `llm-unavailable`, `llm-timeout`), else `structured-output` for `StructuredOutputError`, else `llm-error` |

`no_llm`, disabled stage (`not self.enabled(stage)`), and empty `records` are
not failures. `runctl` already suppresses cache persistence for `no_llm` and
for stage-subset runs; no incomplete mark is needed for those paths.

An output-cap violation streak that disables a tier does not invalidate the
current call (its response was valid), but any later cluster call that is
skipped because of the disabled tier marks its cluster incomplete.

### 4.3 Cluster-scoped call-site mapping

Pass `cluster_key` at every cluster-scoped LLM call:

| Function | Stage | Existing unit | `cluster_key` value |
|---|---|---|---|
| `_triage` fast triage | `2B` | `key` | `key` |
| `_triage` smart reask | `2C` | `f"{key}:{index}"` | `key` |
| `_consolidation` | `3` | `key` | `key` |
| `_reflection` | `4` | `str(index)` (unchanged) | `key` |
| `_synthesis` | `5` | memo `proposal_id` | `memo.get("cluster_key")` |
| `_procedures` | `6` | memo `proposal_id` | `memo.get("cluster_key")` |

Also ensure Stage 5 and Stage 6 proposals carry the originating cluster key:

- `run.add("SYNTHESIS", ..., cluster_key=memo.get("cluster_key") or "")`
- `run.add("PROCEDURE", ..., cluster_key=memo.get("cluster_key") or "")`

The existing Stage 5 embedding-exception branch appends to `run.errors`
directly. It must also:

- set `run.partial = True`;
- call `mark_cluster_incomplete(memo.get("cluster_key"), "embedding-error")`;
- include `cluster_key` in the error dict when known.

Do **not** pass `cluster_key` from these global-stage calls:

- `_verification` (`2B.transcript`)
- `_recall_verification` (`2B.recall`)
- `_refresh_stale` (`5.refresh`)
- `_categories` (`7A.categories`)
- `_orientation` (`7B.orientation`)

A failure in a global stage makes the run `PARTIAL` but does not prevent
already-completed clusters from being cached. Those global stages run again on
the next run independently of the cluster cache.

### 4.4 `runtime.execute` output

Add to the returned dict:

```python
"cluster_progress": run.cluster_progress(),
```

Shape:

```json
{
  "complete": ["<cluster-key>", "..."],
  "incomplete": {"<cluster-key>": "structured-output"}
}
```

No memory text, prompt text, or provider response text is added.

## 5. Design — Part B: Persisting cache rows for complete clusters on PARTIAL

File: `adapter/mem0_adapter/dream/runctl.py`.

### 5.1 `_cache_statuses` filtering

Extend:

```python
def _cache_statuses(snapshot, proposals, applied_ids=None, *, stages=None,
                    complete_keys: set[str] | None = None) -> dict[str, str]:
```

- `complete_keys is None`: preserve current behavior exactly (legacy callers
  and tests).
- `complete_keys is not None`: only evaluated keys also present in
  `complete_keys` are returned.
- Status remains:
  - `PROCESSED` if at least one applied proposal maps to the cluster key;
  - `CLEAN` otherwise.
- When `complete_keys` is provided and `applied_ids` is `None`, the applied set
  is empty and every eligible complete key is `CLEAN`.

Incomplete/untracked keys are omitted entirely (never written as `CLEAN`).

### 5.2 Commit-result filtering (simple, proposal-scoped rule)

After commit, the only question is: did a **cluster-scoped proposal that was
submitted to commit** fail to apply cleanly? Do not map arbitrary journal,
legacy, target, shared-artifact, or global-operation evidence back to clusters.

Rule:

- Consider only operations in the pipeline's `result["operations"]` list that
  carry a `proposal_id`, and only when that proposal has a non-empty
  `cluster_key` belonging to a complete selected cluster.
- Block that cluster key when any such submitted proposal's `proposal_id` is
  not in the applied set (the applied set combines the commit result's
  `applied_proposal_ids`, `dream_journal` rows with `status='APPLIED'`, and
  `dream_proposals` rows with `status='APPLIED'`).
- Block a cluster key when a commit readback mismatch names a target used by
  one of its submitted operations (or when the mismatch entry carries the
  proposal id directly).
- Do **not** block a cluster for:
  - a proposal rejected during validation (its operations are not submitted);
  - a global-stage proposal or operation (no explicit `cluster_key`, e.g.
    2B transcript/recall, 5 refresh, 7A categories, 7B orientation, 7C wiki),
    even if it targets a cluster member;
  - a legacy operation without a proposal id (legacy path has no
    `cluster_progress` and keeps the old completed-only rule);
  - a write-failure string with no proposal/target mapping.

Do not fail the whole run's cache closed because a failure cannot be mapped to
a cluster. Unmapped failures belong to legacy/global behavior; they may leave
the overall run `PARTIAL` but must not erase complete-cluster progress.

### 5.3 Persistence condition

Replace the current `if status == "COMPLETED":` cache write with:

- If `mode == "apply"`, `orient_only` is false, `no_llm` is false, and a
  verified `cluster_progress` structure is present:
  - persist `_persist_cluster_cache(led, run_id, snapshot, cache_statuses)`
    whenever `cache_statuses` is non-empty, regardless of whether the overall
    status is `COMPLETED` or `PARTIAL`.
- If the pipeline result has no `cluster_progress` (legacy/embedded test
  pipelines): fall back to the old rule (persist only when `status ==
  "COMPLETED"`), with no new filtering.
- Plan mode keeps returning before any cache write; `PLANNED` summaries may
  carry only complete-cluster cache hints via `_cache_statuses(...,
  complete_keys=...)`, but still must never write `dream_cluster_cache` or
  `dream_cluster_memos`.
- Orient-only runs (completed or partial) never write cluster cache or memo
  rows.
- Failed/circuit-breaker/deferred runs retain existing no-cache behavior.

Existing rows for incomplete clusters are never deleted or overwritten by the
partial run.

### 5.4 Overall run status and summary

- Keep `dream_runs.status = "PARTIAL"` when `result["partial"]` or the commit
  result is partial.
- Add to the run summary:

```json
"cluster_progress": {
  "complete": 3,
  "incomplete": 1,
  "incomplete_reasons": {"<cluster-key>": "structured-output"}
}
```

Use counts plus the bounded incomplete key/reason map (at most
`max_clusters_per_run` entries). Keep existing `summary["cluster_cache"]` for
the cache statuses actually computed for complete clusters.

`dream_runs.clusters_cached` continues to mean cache hits loaded at the start
of the run (`snapshot.cached_cluster_count`), not rows written by this run.

## 6. Design — Part A follow-through: durable memo reuse safety

Files: `adapter/mem0_adapter/dream/collector.py`,
`adapter/mem0_adapter/dream/runctl.py`, docs/tests.

`dream_cluster_memos` rows are currently loaded for any selected cluster key
regardless of the source run's status. A partial run's Stage 4 memos are loaded
with `fresh=False`, so if Stage 5 or 6 failed for that cluster, the next run
skips Stage 5/6 entirely while re-evaluating the cluster. That would make a
per-cluster resume incomplete.

Requirement:

- `runctl` must persist `dream_cluster_memos` **only when the final run status
  is `COMPLETED`** (apply mode, not `no_llm`, not `orient_only`). Partial,
  deferred, circuit-breaker, failed, and orient-only runs write no memo rows.
  This removes both the partial-memo replacement hazard and any ambiguity
  about failure-path memo writes.
- `collector.collect` must load Stage 4 memo rows only from runs whose
  `dream_runs.status == "COMPLETED"` (joined by `run_id` and `user_id`). If
  multiple completed runs have rows for the same cluster key, load only the
  latest completed run's rows.
- An incomplete cluster loaded on the next run therefore runs Stage 4 again
  and Stage 5/6 process fresh memos normally. A cluster that completed in a
  `PARTIAL` run is already cached, so its memos are not needed.
- Existing rollback behavior deleting memo rows by `run_id` is unchanged.

## 7. Design — Part B: Cache key version 3

File: `adapter/mem0_adapter/dream/collector.py`,

- Bump `CLUSTER_CACHE_KEY_VERSION` from `"2"` to `"3"`.
- Keep `DREAM_PIPELINE_VERSION` bumped to `"3.2.0"` for this behavior change.
- Keep `PROMPT_VERSION = "2"` (no prompt template changes).

The cache key must describe the stable inputs that affect cluster evaluation,
not Dream's own output metadata. Member descriptor/key material includes:

- `memory_id`
- `hash` (content hash; changes when memory text is replaced)
- `dream_state`
- `origin`
- `verbatim`
- `project_id`
- `session_id`

The cache key must **exclude** fields that cluster stages do not receive and
that other stages mutate:

- `categories`
- `tags`
- `encounter_count`
- `epistemic_status`

Keep the existing top-level cache-key material: cache key version, pipeline
version, prompt version, effective fast/smart model names, instructions hash,
and both cosine thresholds.

Both `collector._cluster_key_for` / `cluster_member_descriptor` and
`runtime._cluster_key` must use the same descriptor helper/fields. Old v2 cache
rows become misses by construction; no destructive migration is required.

## 8. Design — Part C: Verification progress while watermark is pinned

File: `adapter/mem0_adapter/dream/collector.py`.

Change verification candidate seeding so a memory with a current, verified
state hash is not requeued merely because its provenance timestamp is at or
after the pinned watermark.

Candidate rule:

```text
needs_verify =
    state is None
    or not state.epistemic_status
    or state.last_dreamed_hash != payload.hash
```

Provenance timestamps remain the candidate ordering timestamp and remain the
source of `deferred_min_at` for in-flight/deferred work, but provenance alone
does not override a matching verified state hash. Session rows updated at or
after the watermark continue to add only members that satisfy `needs_verify`.

This supersedes the provenance branch of `DRM-COST-18` in
`dream-token-cost-fix-spec.md` for memories that already have a matching
`last_dreamed_hash` and non-empty `epistemic_status`. It preserves
`DRM-COST-23`: a changed payload hash becomes eligible again, and an unchanged
verified memory is not requeued.

Recall verification (`2B.recall`) is explicitly out of scope for this patch.

## 9. Versioning and compatibility

| Item | Value/behavior |
|---|---|
| `DREAM_PIPELINE_VERSION` | `"3.2.0"` |
| `CLUSTER_CACHE_KEY_VERSION` | `"3"` |
| `PROMPT_VERSION` | `"2"` (unchanged) |
| Ledger schema | unchanged (`schema_version = "2"`) |
| `dream_cluster_cache` table | unchanged columns; new rows from complete clusters may be written on `PARTIAL` |
| `dream_cluster_memos` table | unchanged columns; written only by `COMPLETED` runs and loaded only from `COMPLETED` runs |
| Old v2 cache rows | treated as misses; no migration |
| Plan / `no_llm` / orient-only | no cache or memo writes; preserve existing behavior |

Update existing tests that assert pipeline `3.1.0` or cache key version `2` as
part of this change. Do not silently delete conflicting old tests; update them
to the new spec.

## 10. Files expected to change

- `adapter/mem0_adapter/dream/__init__.py` — pipeline version.
- `adapter/mem0_adapter/dream/collector.py` — cache key v3, memo run-status
  filter, verification candidate rule.
- `adapter/mem0_adapter/dream/runtime.py` — cluster tracking, `run.call`
  `cluster_key`, call-site mapping, cluster progress.
- `adapter/mem0_adapter/dream/runctl.py` — complete-key cache filtering,
  partial cache persistence, commit-result filtering, summary fields.
- `docs/DREAM_MECHANISM.md`, `docs/DATABASE_SCHEMA.md` (cache-key/memo/partial
  behavior notes), and other directly affected docs.
- `tests/unit/test_dream_cost_fix.py` and
  `tests/unit/test_dream_cost_runtime.py` — update version/key expectations.
- New tests: `tests/unit/test_dream_partial_resume_runtime.py`,
  `tests/unit/test_dream_partial_resume_runctl.py`,
  `tests/unit/test_dream_partial_resume_collector.py`.
- `tests/unit/test_dream_runtime_audit.py` — partial summary/cache regression.

No changes to `adapter/core/`.

## 11. Risks and mitigations

| Risk | Mitigation |
|---|---|
| Marking an unevaluated cluster `CLEAN` | Only keys in `cluster_progress.complete` are eligible; `_cache_statuses` omits all other keys. |
| Caching a cluster whose submitted cluster-scoped proposal failed | Proposal-scoped commit filter excludes only clusters with unapplied submitted cluster-scoped proposals or mismatched submitted targets; global and unmapped failures do not block. |
| Config/stage-subset changes accidentally caching | Preserve `stages` and `no_llm` gates; fallback to old completed-only rule when progress data is absent. |
| Partial memo reuse skipping Stage 5/6 | `PARTIAL` runs write no memos, and memo cache loads only from `COMPLETED` runs; incomplete clusters rerun Stage 4 fresh. |
| Cache key churn from 7A/2B metadata updates | Cache key v3 excludes Dream-owned mutable fields that cluster prompts do not use. |
| Verification infinite requeue | Remove provenance-only requeue for matching verified state hashes. |
| Observability loss | Keep `PARTIAL` status; add `cluster_progress` summary and sanctioned `cluster_incomplete` log events with non-sensitive fields. |

## 12. Post-implementation review resolutions

The first implementation attempt exposed ambiguities in this design. They were
resolved as follows and are authoritative:

1. **Commit filtering is proposal-scoped, not a commit/journal state machine.**
   Only submitted operations from proposals with an explicit `cluster_key` can
   block a cluster. Unapplied proposals are not mapped by targets, parents,
   wiki sources, legacy journal rows, or raw failure strings. A readback
   mismatch is target-level truth and blocks every complete cluster that
   submitted an operation to that target (see Section 13). Unmapped non-mismatch
   failures never clear all cacheable statuses. See revised Section 5.2 and
   `DRM-RESUME-34`/`35`.
2. **Partial runs write no Stage 4 memos.** Memos are persisted only when the
   final run status is `COMPLETED`. This removes the completed-row replacement
   hazard and failure-path memo ambiguity. Collector loads only completed-run
   memo rows, using the latest completed run if several exist.
3. **Global-stage failures never block cluster cache rows.** A `7A`/`7B`/
   `2B.transcript`/`2B.recall`/`5.refresh` failure or failed operation on a
   cluster member leaves complete cluster rows intact; the run remains
   `PARTIAL` and the global stage retries next run.
4. **Orient-only runs never write cluster cache or memo rows**, completed or
   partial.
5. **`_cache_statuses(complete_keys=..., applied_ids=None)`** treats the
   applied set as empty, producing `CLEAN` for eligible complete keys.
6. **Legacy pipelines without `cluster_progress`** keep the pre-patch
   completed-only cache persistence with no new filtering.

## 13. Second-round ambiguity resolutions (validation review)

These answers are authoritative for the implementation and tests.

| # | Question | Decision |
|---|---|---|
| 1 | Cache key excludes categories while clustering uses them | Keep cache key v3 without categories. Categories only affect cluster membership; member IDs are part of the key, so any membership change produces a new key. Cluster-stage prompts do not read categories, so the same member set with different category metadata is safe to reuse. Add a spec note; do not include categories in the key and do not change clustering. |
| 2 | "Latest completed run" ordering | Order by `COALESCE(completed_at, started_at) DESC`, then `started_at DESC`, then `run_id DESC`, then `memo_index`. ISO timestamps compare lexicographically; NULL/empty `completed_at` falls back to `started_at`. |
| 3 | Completed-run memo replacement and rollback | A `COMPLETED` run replaces the entire memo set for each cluster key it evaluated (delete prior rows for those keys, insert its memos). No per-run history; schema stays unchanged. Rollback removes the rolled-back run's rows and does not restore the previous memo set; losing memo cache only causes safe Stage 4 re-reflection next time. |
| 4 | Newest completed run has no memos | That run still replaces the memo set for evaluated cluster keys, clearing older rows. Collector additionally picks only the latest completed run's rows. Older completed memos are never used when a newer completed run evaluated the key. |
| 5 | Write failures, aborts, conflicts | No direct inspection of diagnostic result fields. The applied-ID union (commit result `applied_proposal_ids` + `dream_journal` `APPLIED` + `dream_proposals` `APPLIED`) is authoritative because `commit_core` records per-proposal `REJECTED`/`ABORTED_CAS`/`SKIPPED` outcomes for write failures, CAS aborts, and coalesce conflicts. Submitted cluster-scoped proposals absent from the union block their cluster. |
| 6 | Mismatch precedence | Block by submitted `proposal_id` when present and known; additionally block by `target_memory_id` when present. A known proposal ID is not treated as a target. An unknown proposal ID does not prevent target-level blocking if the target maps to submitted cluster-scoped operations. |
| 7 | Shared targets and global failures | Target readback mismatch blocks every complete cluster that submitted an operation to that target, even if a global or shared operation also touched it. Global stage failures without a mismatch do not block anything. Shared-target ambiguity suppresses only non-mismatch mapping, never mismatch blocking. |
| 8 | `PROCESSED` status mapping | In the resumable path (`complete_keys` supplied), only applied proposals with an explicit `cluster_key` count toward `PROCESSED`. Legacy path (`complete_keys=None`) keeps `_proposal_cluster_keys` target/parent/source mapping. Status is diagnostic; both statuses skip. |
| 9 | Stage 5/6 per-run caps | Cap-limited clusters remain complete and cacheable. Caps are intentional per-run best-effort limits and do not set `run.partial`. Pending memos are not tracked as deferred work in this patch; marking the cluster incomplete would not help because cached completed-run memos are `fresh=False` and Stage 5/6 skip them. |
| 10 | Malformed `cluster_progress` | Fail closed for cache writes (persist no new cache rows) without failing the run; ignore unknown cluster keys by intersecting with snapshot evaluated/complete keys. |
| 11 | Failure after commit/finalization | Cache and memo writes share the final run-status transaction (`commit=False` until `_finish_run`). On finalization exception, roll back uncommitted writes, delete any rows for that run, clear `summary.cluster_cache`, and mark `FAILED`. Do not roll back already-committed Qdrant/journal/checkpoint side effects; existing journal/rollback/reconcile remains the recovery path. |
| 12 | `SKIPPED` commit result | Preserve the existing normalization: `SKIPPED` becomes `PARTIAL` when the pipeline is partial, otherwise `COMPLETED`. In real `commit_core`, non-empty operation batches that reject everything return `PARTIAL`; `SKIPPED` is for empty-operation/legacy embedded committers. Completed cache/memo rules still apply, and any submitted unapplied cluster-scoped proposal still blocks its cluster. |
