# Dream Partial-Resumable Cluster Checkpointing — Specification

This specification is normative for the next Dream cost/resumability patch.
Where it conflicts with `dream-token-cost-fix-spec.md`, this document wins for
the affected behavior (notably `DRM-COST-18` verification seeding, cache key
version/material, and partial-run cache persistence).

## 1. Scope

- **DRM-RESUME-01** The patch MUST make Dream `apply` runs resumable per
  selected cluster when the run ends `PARTIAL`.
- **DRM-RESUME-02** The patch MUST preserve existing behavior for `COMPLETED`
  runs, plan-mode immutability, `no_llm` non-caching, staged-journal commits,
  rollback, and all existing concurrency/commit guarantees.
- **DRM-RESUME-03** The patch MUST NOT modify `adapter/core/`, add a database
  table, or bump the ledger schema version.

## 2. Versioning

- **DRM-RESUME-04** `dream/__init__.py` MUST set
  `DREAM_PIPELINE_VERSION = "3.2.0"`.
- **DRM-RESUME-05** `collector.CLUSTER_CACHE_KEY_VERSION` MUST be `"3"`.
- **DRM-RESUME-06** `prompts.PROMPT_VERSION` MUST remain `"2"`; no prompt
  template changes are required.
- **DRM-RESUME-07** Old cache-key rows MUST be treated as misses. No
  destructive cache migration is required.

## 3. Per-cluster completion tracking in runtime

- **DRM-RESUME-10** `_Runner` MUST track selected cluster keys in selection
  order and maintain a mapping of incomplete cluster keys to a bounded reason
  string.
- **DRM-RESUME-11** `runtime.execute` MUST register every selected cluster from
  `snapshot.clusters` before running stages. The key MUST be
  `snapshot.cluster_keys[tuple(cluster)]`; if absent, it MUST be computed with
  the same `_cluster_key(run, members)` path and stored on the snapshot.
- **DRM-RESUME-12** `_Runner` MUST provide `mark_cluster_incomplete(cluster_key,
  reason)` which:
  - ignores an empty/None key;
  - records the first reason for the key without overwriting an earlier reason;
  - sets `run.partial = True`;
  - emits a bounded `cluster_incomplete` log event with the key and reason.
- **DRM-RESUME-13** `_Runner.cluster_progress()` MUST return:
  - `complete`: selected keys with no recorded incomplete reason;
  - `incomplete`: selected keys mapped to their first reason.
- **DRM-RESUME-14** `run.call` MUST accept an optional keyword-only
  `cluster_key: str | None = None`.
- **DRM-RESUME-15** When `cluster_key` is supplied, `mark_cluster_incomplete`
  MUST be called on these paths:
  - tier already disabled before the call: reason `tier-disabled`;
  - `max_wall_seconds` reached: reason `wall-time`;
  - token-budget gate failure before or after reservation: reason
    `token-budget`;
  - `StructuredOutputError("Dream token budget exhausted")`: reason
    `token-budget`;
  - provider exception: reason `llm-auth`, `llm-unreachable`, `llm-unavailable`,
    or `llm-timeout` when present; otherwise `structured-output` for
    `StructuredOutputError`, otherwise `llm-error`.
- **DRM-RESUME-16** Error entries and error/token-budget log events produced by
  `run.call` MUST include `cluster_key` when the caller supplied one. When
  `cluster_key` is omitted, the existing error/log shape MUST remain unchanged.
- **DRM-RESUME-17** `no_llm`, disabled stage, and empty `records` early returns
  are not failures and MUST NOT mark a cluster incomplete.
- **DRM-RESUME-18** An output-cap violation streak that disables a tier MUST
  NOT mark the current cluster incomplete merely because the current response
  was valid. Subsequent calls skipped due to the disabled tier MUST mark their
  cluster incomplete with `tier-disabled`.
- **DRM-RESUME-19** `runtime.execute` MUST include `cluster_progress` in its
  returned result:

  ```json
  {
    "complete": ["<cluster-key>", "..."],
    "incomplete": {"<cluster-key>": "structured-output"}
  }
  ```

  It MUST contain no memory text, prompt text, or raw provider response.

## 4. Cluster-scoped call sites

- **DRM-RESUME-20** The following cluster-scoped calls MUST pass the
  originating cluster key:
  - `_triage` fast triage (`2B.triage`): cluster key;
  - `_triage` smart reask (`2C.reask`): cluster key;
  - `_consolidation` (`3.consolidate`): cluster key;
  - `_reflection` (`4.reflect`): cluster key (the `unit` argument MAY remain
    `str(index)` for compatibility);
  - `_synthesis` (`5.synthesis`): the source memo's `cluster_key`;
  - `_procedures` (`6.procedure`): the source memo's `cluster_key`.
- **DRM-RESUME-21** Stage 5 and Stage 6 proposals added with `run.add` MUST
  carry `cluster_key` from the source memo when present.
- **DRM-RESUME-22** The Stage 5 embedding-exception branch MUST set
  `run.partial = True`, call `mark_cluster_incomplete(cluster_key,
  "embedding-error")`, and include `cluster_key` in its error entry when known.
- **DRM-RESUME-23** Global-stage calls MUST NOT pass `cluster_key`:
  `2B.transcript`, `2B.recall`, `5.refresh`, `7A.categories`,
  `7B.orientation`. A global-stage failure MAY set `run.partial = True` but
  MUST NOT make completed clusters incomplete.

## 5. Cache status computation and persistence

- **DRM-RESUME-30** `runctl._cache_statuses` MUST accept keyword-only
  `complete_keys: set[str] | None = None`.
- **DRM-RESUME-31** When `complete_keys is None`, `_cache_statuses` MUST keep
  its current behavior exactly (legacy caller compatibility).
- **DRM-RESUME-32** When `complete_keys` is provided:
  - only evaluated cluster keys that are also in `complete_keys` may appear in
    the returned mapping;
  - a returned key is `PROCESSED` when at least one applied proposal **with an
    explicit `cluster_key` equal to that key** maps to it, otherwise `CLEAN`;
    global proposals mapped only by target/parents MUST NOT mark a cluster
    `PROCESSED` in this path;
  - keys not in `complete_keys` are omitted (never returned as `CLEAN`);
  - when `applied_ids` is `None`, the applied set is empty and every eligible
    complete key is `CLEAN`.
- **DRM-RESUME-33** Existing stage-subset gating in `_cache_statuses` MUST be
  preserved: a run with a partial cluster-stage selection returns `{}` and
  writes no cache statuses.
- **DRM-RESUME-34** After commit, for the new resumable path
  (`complete_keys is not None`), a complete cluster key MUST be excluded from
  cacheable statuses when:
  - a proposal with a non-empty `cluster_key` equal to that key, whose
    operation was submitted in the pipeline's `result["operations"]`, has a
    `proposal_id` not present in the applied set (the applied set combines the
    commit result's `applied_proposal_ids`, `dream_journal` rows with
    `status='APPLIED'`, and `dream_proposals` rows with `status='APPLIED'`);
    or
  - a commit readback mismatch names one of that cluster's submitted
    `proposal_id` values or one of its submitted operation targets.

  For readback mismatches, target-level truth wins: every complete cluster that
  submitted an operation to the mismatched target is blocked, even when a
  shared or global operation also touched that target. A dict mismatch entry
  blocks by `proposal_id` when it names a submitted cluster-scoped proposal
  and additionally blocks by `target_memory_id` when that target maps to
  submitted cluster-scoped operations. A string mismatch is treated as a
  submitted/completed proposal ID if it matches one, otherwise as a target.

  The following MUST NOT block a cluster:
  - proposals rejected during validation whose operations were not submitted;
  - global-stage proposals or operations lacking an explicit `cluster_key`
    when they fail without a target readback mismatch;
  - legacy operations without a `proposal_id`;
  - write-failure strings or journal rows that do not map to a submitted
    cluster-scoped proposal through the applied set.
- **DRM-RESUME-35** A non-mismatch failure that cannot be mapped to a submitted
  cluster-scoped proposal MUST NOT clear the run's cacheable statuses and MUST
  NOT make the run fail closed for caching. Mapping of unapplied proposals
  MUST NOT infer cluster membership from shared targets, parent citations,
  wiki sources, or legacy journal rows. Readback mismatches are mapped by
  target as stated in DRM-RESUME-34.
- **DRM-RESUME-36** In apply mode, with a real `cluster_progress` present from
  the pipeline and `orient_only` false, complete-cluster cache statuses MUST be
  persisted whenever they are non-empty, even when run status is `PARTIAL`.
- **DRM-RESUME-37** The run status MUST remain `PARTIAL` when
  `result["partial"]` is true or the commit result is partial. Persisting
  completed-cluster cache rows MUST NOT change the run status to `COMPLETED`.
- **DRM-RESUME-38** Rows for incomplete clusters MUST NOT be inserted,
  replaced, or deleted by the partial run; prior rows for those keys remain
  untouched.
- **DRM-RESUME-39** If a pipeline result has no `cluster_progress` field
  (legacy/embedded pipeline), cache persistence MUST fall back to the previous
  rule: persist only when status is `COMPLETED`, with no new commit-result
  filtering.
- **DRM-RESUME-40** Plan mode, `no_llm` runs, and orient-only runs MUST NOT
  write `dream_cluster_cache` or `dream_cluster_memos`. Plan-mode summaries may
  contain complete-cluster cache hints, but plan persistence rules remain
  unchanged.
- **DRM-RESUME-41** Failed, circuit-breaker, and deferred-busy runs retain
  existing no-cache behavior and MUST NOT write `dream_cluster_cache` or
  `dream_cluster_memos`.
- **DRM-RESUME-42** The run summary MUST include:

  ```json
  "cluster_progress": {
    "complete": 3,
    "incomplete": 1,
    "incomplete_reasons": {"<cluster-key>": "structured-output"}
  }
  ```

  The values are non-sensitive counts/keys/reason strings only.
- **DRM-RESUME-43** `dream_runs.clusters_cached` MUST continue to report cache
  hits loaded at the start of the run (`snapshot.cached_cluster_count`), not
  rows written by this run.

## 6. Memo reuse safety

- **DRM-RESUME-50** `runctl` MUST persist `dream_cluster_memos` only when the
  final run status is `COMPLETED` (apply mode, not `no_llm`, not
  `orient_only`). `PARTIAL`, deferred-busy, circuit-breaker, failed, plan, and
  orient-only runs MUST NOT write memo rows for the run.
- **DRM-RESUME-51** `collector.collect` MUST load `dream_cluster_memos` rows
  for selected clusters only when the source run in `dream_runs` has
  `status = "COMPLETED"` for the same `user_id` and `run_id`. If multiple
  completed runs have rows for the same cluster key, only the latest completed
  run's rows are loaded.
- **DRM-RESUME-52** An incomplete cluster retried on a later run MUST therefore
  re-run Stage 4 unless a completed-run memo cache exists for its key, and
  Stage 5/6 MUST process its fresh memos normally.
- **DRM-RESUME-53** Rollback MUST continue deleting cache rows and memo rows by
  `run_id` and `user_id`.

## 7. Cache key version 3

- **DRM-RESUME-60** `collector.cluster_member_descriptor` (or the shared key
  descriptor helper) MUST include only these member fields in cache-key
  material:
  `memory_id`, `hash`, `dream_state`, `origin`, `verbatim`, `project_id`,
  `session_id`.
- **DRM-RESUME-61** Cache-key material MUST exclude `categories`, `tags`,
  `encounter_count`, and `epistemic_status`.
- **DRM-RESUME-62** `collector.cluster_key` MUST retain the existing top-level
  material: `cache_key_version`, `pipeline_version`, `prompt_version`,
  effective fast and smart model names, `instructions_sha256`,
  `tight_cosine_threshold`, `theme_cosine_threshold`, and sorted member
  descriptors.
- **DRM-RESUME-63** `runtime._cluster_key` MUST use the same descriptor
  fields/helper as `collector._cluster_key_for` so a key computed in runtime
  equals the collector key for the same snapshot.
- **DRM-RESUME-64** A change to a member's `hash`, `dream_state`, `origin`,
  `verbatim`, `project_id`, or `session_id` MUST change the cluster key.
- **DRM-RESUME-65** A change only to `categories`, `tags`, `encounter_count`,
  or `epistemic_status` MUST NOT change the cluster key.

## 8. Verification progress

- **DRM-RESUME-70** Verification candidate seeding MUST select an atomic memory
  when any of these hold:
  - `memory_state` is missing;
  - `epistemic_status` is missing/empty;
  - `last_dreamed_hash != payload.hash`.
- **DRM-RESUME-71** Provenance `created_at`/`updated_at` at or after the
  checkpoint watermark MUST NOT by itself make a memory a candidate when
  `memory_state.last_dreamed_hash == payload.hash` and `epistemic_status` is
  non-empty. This supersedes the provenance branch of `DRM-COST-18`.
- **DRM-RESUME-72** Provenance timestamps MUST remain the candidate ordering
  timestamp and the source of `deferred_min_at` for in-flight/deferred work.
- **DRM-RESUME-73** Session rows updated at or after the watermark MUST add
  only member memories satisfying the state/hash rule, not already verified
  hash-unchanged memories.
- **DRM-RESUME-74** Changing a memory's payload hash MUST make it eligible for
  verification again.
- **DRM-RESUME-75** Recall verification (`2B.recall`) is out of scope and MUST
  keep its current behavior.

## 9. Documentation and tests

- **DRM-RESUME-80** Update directly affected documentation:
  `docs/DREAM_MECHANISM.md`, `docs/CONFIGURATION_REFERENCE.md` if applicable,
  `docs/DATABASE_SCHEMA.md` for cache/memo notes, and the token-cost docs where
  they assert cache key v2/pipeline 3.1.0 or partial cache behavior.
- **DRM-RESUME-81** Update existing tests that assert pipeline `3.1.0`, cache
  key version `2`, or all cache-key descriptor fields. Rewrite them to the new
  contract rather than deleting coverage.
- **DRM-RESUME-82** Add focused tests for the requirements in Sections 3–8 as
  specified in `dream-partial-resumability-tdd.md`.
- **DRM-RESUME-83** No test may require network access, real Qdrant, a live
  provider, or a live user data directory.
- **DRM-RESUME-84** No implementation or test step may edit
  `C:\Users\<user>\.mem0\...` live config, ledger, or Qdrant data.

## 10. Acceptance summary

The patch is acceptable when:

1. A two-cluster apply run where one cluster fails and the other completes
   exits `PARTIAL`, writes a cache row only for the completed cluster, and the
   next run selects the failed cluster without re-running the completed one.
2. A complete cluster with no proposals is written as `CLEAN`; a complete
   cluster with applied proposals is written as `PROCESSED`; no incomplete
   cluster receives a cache row.
3. A cluster with an aborted operation, write failure, or readback mismatch is
   not cached.
4. A global-stage failure (verification, categories, orientation) leaves
   completed cluster cache rows intact while the overall run remains `PARTIAL`.
5. A partial run's Stage 4 memos are not reused as cached `fresh=False` inputs
   by the next run.
6. Cache key v3 changes when content/identity fields change and does not change
   for category/tag/encounter/epistemic metadata-only changes.
7. Already-verified hash-unchanged memories do not return to the verification
   queue solely because the watermark is pinned.
8. Existing completed-run, plan-mode, `no_llm`, rollback, commit-recovery, and
   `adapter/core` tests remain green.

## 11. Validation-review clarifications

- **DRM-RESUME-85 (categories in clustering vs cache key)** Categories MAY
  affect cluster membership through the collector's theme-edge rule, but MUST
  remain excluded from cache-key material. Member IDs are part of the key, so
  a membership change produces a different key; cluster prompts do not read
  categories, so reusing a cached evaluation for the same member set after a
  category-only change is safe.
- **DRM-RESUME-86 ("latest completed run" ordering)** Completed-run memo
  ordering MUST use `COALESCE(completed_at, started_at) DESC`, then
  `started_at DESC`, then `run_id DESC`, then `memo_index`. NULL/empty
  `completed_at` falls back to `started_at`.
- **DRM-RESUME-87 (completed-run memo replacement)** A `COMPLETED` apply run
  MUST replace the entire memo set for every cluster key it evaluated: delete
  prior `dream_cluster_memos` rows for those keys before inserting its new
  rows. A completed run that produced zero memos for an evaluated key therefore
  clears older memo rows for that key. No per-run memo history is kept.
- **DRM-RESUME-88 (memo rollback)** Rolling back a completed run deletes that
  run's memo rows and does not restore a previous memo set. Losing memo cache
  is safe because it only causes Stage 4 re-reflection later.
- **DRM-RESUME-89 (write failures/aborts/conflicts)** Cluster commit filtering
  MUST rely on the applied-ID union, not on parsing `write_failures`,
  `aborted`, or `conflicts` diagnostic fields. `commit_core` records per-
  proposal `REJECTED`/`ABORTED_CAS`/`SKIPPED` outcomes for those failures, so a
  submitted cluster-scoped proposal absent from the applied union blocks its
  cluster.
- **DRM-RESUME-90 (mismatch precedence and shared targets)** A readback
  mismatch MUST block by submitted `proposal_id` when known and by
  `target_memory_id` when that target maps to submitted cluster-scoped
  operations. Target-level mismatch blocks every mapped complete cluster even
  when the target is shared with another cluster or a global operation. An
  unknown proposal ID MUST NOT prevent target-level blocking.
- **DRM-RESUME-91 (PROCESSED status)** In the resumable path, only applied
  proposals with an explicit `cluster_key` count toward `PROCESSED`. The legacy
  `complete_keys=None` path keeps `_proposal_cluster_keys` mapping.
- **DRM-RESUME-92 (Stage 5/6 caps)** Stage 5/6 per-run cap-limited clusters
  remain complete and cacheable; caps do not mark the run partial and pending
  memos are not deferred by this patch.
- **DRM-RESUME-93 (malformed progress)** Malformed `cluster_progress` MUST fail
  closed for cache writes (no new cache rows) without failing the run. Unknown
  cluster keys in otherwise valid progress are ignored by intersecting with
  snapshot evaluated/complete keys.
- **DRM-RESUME-94 (finalization failure)** Cache and memo writes MUST share the
  final run-status transaction (`commit=False` until `_finish_run`). If
  finalization raises, delete any cache/memo rows for that run, clear
  `summary.cluster_cache`, mark the run `FAILED`, and leave already-committed
  Qdrant/journal/checkpoint side effects in place for existing recovery paths.
- **DRM-RESUME-95 (SKIPPED commit result)** A `SKIPPED` commit result keeps the
  existing normalization (`PARTIAL` when the pipeline is partial, otherwise
  `COMPLETED`). Normal completed cache/memo rules apply; submitted unapplied
  cluster-scoped proposals still block their cluster. Real `commit_core`
  returns `PARTIAL` when a non-empty operation batch rejects everything.
