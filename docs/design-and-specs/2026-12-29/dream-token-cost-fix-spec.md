# Dream Token Cost Fix Spec

Status: normative specification for the token-cost fix patch; superseded in part by `dream-partial-resumability-spec.md`
Date: 2026-12-29
Branch baseline: feature/dreaming-phase-1a at 55d2055

The partial-resumability specification supersedes DRM-COST-01, DRM-COST-03,
DRM-COST-09, DRM-COST-10, and the affected verification/cache/memo behavior.
The remaining token-cost requirements are unchanged.
Design: [dream-token-cost-fix-design.md](./dream-token-cost-fix-design.md)
TDD: [dream-token-cost-fix-tdd.md](./dream-token-cost-fix-tdd.md)

## 1. Scope and terms

MUST / MUST NOT / SHOULD follow the repository's existing specification
conventions. "Cluster-stage LLM calls" means LLM calls made for Stage 2B
triage, Stage 3 consolidation, Stage 4 reflection, Stage 5 synthesis, and
Stage 6 procedures for a cluster. "Fresh memo" means a memo produced by Stage
4 in the current run; "cached memo" means a memo loaded from
`dream_cluster_memos` with `fresh=False`.

In scope: Sections 3-12 below. Out of scope: changing the live config, ledger,
Qdrant, scheduler, or model provider; changing `adapter/core/`; adding a new
LLM provider; changing the staged-journal commit protocol; building a cost
dashboard.

## 2. Version constants and cache invalidation

- **DRM-COST-01** `dream/__init__.py` MUST define
  `DREAM_PIPELINE_VERSION = "3.1.0"`. All Dream run rows, checkpoints,
  cluster-key calls, and runtime fallback key calculations MUST use this
  constant instead of the literal `"3.0.0"`.
- **DRM-COST-02** `dream/prompts.py` MUST define `PROMPT_VERSION = "2"` because
  the Stage 6 prompt changes. Tests MUST compare against the constant (or the
  new value), not the old `"1"`.
- **DRM-COST-03** `collector.py` MUST define
  `CLUSTER_CACHE_KEY_VERSION = "2"` and include it in `cluster_key` material.
  Existing cache rows from the old key MUST be treated as misses; no
  destructive cache migration is required.

## 3. Stage 1 clustering

- **DRM-COST-04 (one partition, no pair explosion)** `collector._cluster` MUST
  build a single union-find partition over eligible points:
  - Tight edges (`cosine >= tight_cosine_threshold`) MUST be unioned and MUST
    mark their connected component as tight.
  - Theme edges MUST be unioned when either `cosine >= theme_cosine_threshold`
    or the two points share a non-empty `project_id` and identical
    `categories` and have `cosine >= theme_cosine_threshold - 0.05`.
  - A component MUST be emitted as a cluster iff it has at least two members
    and either contains a tight edge or spans at least two distinct non-empty
    session IDs.
  - The implementation MUST NOT append a separate two-member cluster for each
    qualifying theme pair. Overlapping pair clusters are forbidden.
- **DRM-COST-05 (deterministic ordering)** Candidate clusters MUST be ordered
  by newest member timestamp descending, with a deterministic tie-break on the
  sorted member tuple. `provenance.updated_at` (or `created_at`, then empty
  string) is the member timestamp.
- **DRM-COST-06 (`max_cluster_size` enforced)** Every emitted cluster MUST have
  at most `dream.max_cluster_size` members. Oversized components MUST be split
  greedily and deterministically: choose the highest-degree remaining member
  (tie: smallest `memory_id`), take its top `max_cluster_size - 1` neighbors by
  exact cosine (tie: smallest `memory_id`), emit that cluster, and repeat.
  Remaining singletons are dropped. Splitting MUST partition members; it MUST
  NOT duplicate them across clusters.
- **DRM-COST-07 (prompt token cap)** `dream.max_cluster_prompt_tokens` (default
  8000, positive integer) MUST be enforced. The estimate MUST be
  `(sum(len(memory_text) + 350 for members) + 2000) // 4`. Any cluster above
  the cap with at least two members MUST be split into two halves sorted by
  cosine to the cluster centroid (descending, tie smallest `memory_id`) and
  recursively split until every emitted cluster is at or below the cap, or
  only one member remains. No member may be dropped except by the singleton
  rule in DRM-COST-06.
- **DRM-COST-08 (timeout/numpy behavior)** The existing Stage 1 timeout
  callback and NumPy-missing logging/fallback MUST remain effective during
  edge building and splitting. Pure-Python and NumPy paths MUST produce the
  same clusters for the same vectors/thresholds.

## 4. Cache-before-selection and cache keys

- **DRM-COST-09 (member descriptor)** `collector.cluster_member_descriptor`
  MUST include: `memory_id`, `hash`, `dream_state`, `encounter_count`,
  sorted `categories`, `epistemic_status`, sorted `tags`, `project_id`,
  `origin`, `verbatim` (true when `verbatim` or `memory_source ==
  "memory_add"`), and `session_id`. Missing values use empty string/list/1 as
  appropriate. `runtime._cluster_key` and `collector._point_for_cache` MUST use
  this descriptor (or the same fields), not a different subset.
- **DRM-COST-10 (cache key)** `collector.cluster_key` MUST include
  `cache_key_version`, `pipeline_version`, `prompt_version`, effective fast and
  smart model names (`llm_smart.model` when set, otherwise `llm.model`),
  SHA-256 of `dream.instructions`, both cosine thresholds, and sorted member
  descriptors. Changing any of categories, epistemic status, tags, hash,
  dream state, encounter count, model, prompt version, pipeline version,
  instructions, or thresholds MUST change the key.
- **DRM-COST-11 (skip both statuses)** Collector MUST skip a candidate cluster
  whenever its key exists in `dream_cluster_cache` with either `CLEAN` or
  `PROCESSED` status. Cache rows are diagnostic statuses; both mean the exact
  input key was already evaluated in a completed run. Plan-cache hints from the
  latest `PLANNED` summary MUST be treated the same way for plan mode.
- **DRM-COST-12 (cache before selection)** Collector MUST apply the cache
  check before truncating to `max_clusters_per_run` (and `limit_clusters`).
  Cached clusters MUST NOT consume the selection budget. `snapshot.clusters`
  MUST contain only selected uncached clusters; `snapshot.deferred_clusters`
  MUST contain uncached candidates beyond the limit; `snapshot.clean_clusters`
  MUST contain cached candidates encountered while filling the window (bounded
  by the selection limit);
  `snapshot.cached_cluster_count` MUST count all cached candidate clusters
  skipped (including plan hints).
- **DRM-COST-13 (key coverage)** `snapshot.cluster_keys` MUST contain the key
  for every candidate cluster (selected, clean, and deferred). Cache statuses
  are persisted only for clusters in `snapshot.evaluated_clusters`, which MUST
  equal the selected uncached clusters.
- **DRM-COST-14 (`no_llm` / plan invariants)** `no_llm` apply runs MUST NOT
  write `dream_cluster_cache` and MUST remain uncached. Plan mode MUST NOT
  write `dream_cluster_cache` or `dream_cluster_memos`. Rollback and cascade
  rollback MUST delete `dream_cluster_cache` rows for the rolled-back run (as
  today) and MUST delete `dream_cluster_memos` rows for the rolled-back run.

## 5. Deferral, watermark, and verification seeds

- **DRM-COST-15 (no deferred-cluster watermark pinning)** Deferred clusters
  (`snapshot.deferred_clusters`) MUST NOT contribute to `deferred_min_at` and
  MUST NOT hold the checkpoint watermark back. Deferred clusters stay eligible
  because clustering is rebuilt from all eligible points on every run.
- **DRM-COST-16 (verification queue independence)** Membership in a deferred
  cluster MUST NOT remove a memory from `snapshot.verification_queue`.
- **DRM-COST-17 (real deferrals still hold watermark)** In-flight atomic
  memory seeds, in-flight retrieval seeds, and verification candidates beyond
  `max_verifications_per_run` MUST still lower `deferred_min_at`, and the
  checkpoint rule `min(run_started_at, deferred_min_at)` MUST remain unchanged.
- **DRM-COST-18 (no Dream self-seeding)** Verification candidates MUST be
  selected by:
  - state missing, or no `epistemic_status`, or
    `memory_state.last_dreamed_hash != payload.hash`, or
  - provenance `created_at`/`updated_at` at or after the watermark.
  `memory_state.updated_at` and `memory_encounters.seen_at` MUST NOT by
  themselves make a memory a verification candidate. Session seeds (sessions
  updated at or after the watermark) MUST add only member memories that satisfy
  the state/hash rule; already verified memories with an unchanged payload hash
  MUST NOT be re-added just because the session row was updated.
- **DRM-COST-19 (candidate timestamps)** Candidate ordering timestamp MUST come
  from provenance `created_at`/`updated_at` (fallback `state.updated_at`, then
  `run_started_at`). The snapshot's encounter index may remain for other
  consumers, but it MUST NOT be scanned for verification candidate timestamps.

## 6. Persist Dream state hashes

- **DRM-COST-20 (`_state_values`)** `commit_core._state_values` MUST accept
  optional `target_hash` and `run_id` keyword arguments. It MUST set
  `last_dreamed_hash` to `payload["hash"]` when present, else `target_hash`
  when provided, else preserve the current value. It MUST set
  `last_dream_run_id` to `run_id` when provided, else preserve/derive as
  currently.
- **DRM-COST-21 (prepare-one)** For `QDRANT_PATCH` and `LEDGER_ONLY`,
  `_prepare_one` MUST pass the retrieved target payload's current `hash` as
  `target_hash` and the operation's `run_id`. For `QDRANT_INSERT`, it MUST pass
  the insert payload's hash. The prepared operation MUST retain
  `_target_hash` so merged patches can use it.
- **DRM-COST-22 (merged patches)** `_merged_patch` MUST pass the first
  operation's `_target_hash` and `run_id` into `_state_values` for the merged
  fields. Merging MUST NOT clear `last_dreamed_hash` to null when the merged
  fields do not include a hash.
- **DRM-COST-23 (result)** After an applied Dream patch (including a Stage 2B
  transcript verdict or LEDGER_ONLY patch), `memory_state.last_dreamed_hash`
  MUST equal the target payload hash at preparation time and
  `memory_state.last_dream_run_id` MUST equal the run id. A subsequent
  unchanged collection MUST NOT put that memory back in the verification queue;
  if the payload hash changes, it MUST become eligible again.

## 7. Durable Stage 4 memos

- **DRM-COST-24 (table)** `ledger.py` DDL MUST create
  `dream_cluster_memos(user_id, cluster_key, memo_index, memo_id, run_id,
  kind, theme, statement, project_id, supporting_ids_json, confidence,
  raw_json, created_at)` with primary key `(user_id, cluster_key, memo_index)`
  and an index on `(user_id, run_id)`. `SCHEMA_VERSION` MUST be `"2"`.
  `dream_cluster_memos` MUST be added to the ledger table lists/tests that
  assert every memory table has `user_id`.
- **DRM-COST-25 (collector load)** For selected clusters, collector MUST load
  cached memo rows by cluster key and populate `snapshot.memo_cache[key]` with
  memo dicts containing: `proposal_id` (memo_id), `parents`
  (supporting_ids_json), `text` (statement), `memo_kind` (kind), `theme`,
  `project_id`, `confidence`, `cluster_key`, `fresh=False`, `cached=True`.
  Rows are ordered by `memo_index`.
- **DRM-COST-26 (reflection reuse)** `_reflection` MUST:
  - if `snapshot.memo_cache.get(key)` exists for an eligible selected cluster:
    extend `run.memos` with those cached memos, increment `memo_cache_hits`,
    make no LLM call, and add no MEMO proposals;
  - otherwise call the smart model as today and mark each added memo proposal
    with `"fresh": True` (and append to `run.memos`).
- **DRM-COST-27 (persist)** In apply modes (not plan), `runctl.run` MUST
  persist Stage 4 MEMO proposals to `dream_cluster_memos` after
  `runtime.execute`, including on PARTIAL runs. Group only proposals with a
  non-empty `cluster_key` and `text` by `cluster_key`, assign `memo_index` in
  proposal order, and insert or replace rows with the run id and deterministic
  `memo_id`. Malformed/legacy proposals without a cluster key or text MUST be
  skipped rather than failing the run. Plan mode MUST NOT write this table.
- **DRM-COST-28 (fresh-only Stage 5/6)** `_synthesis` and `_procedures` MUST
  process only memos where `memo.get("fresh", True)` is true. Cached memos
  (`fresh=False`) MAY remain in `run.memos` for Stage 7B orientation, but MUST
  NOT trigger Stage 5/6 LLM calls.
- **DRM-COST-29 (rollback)** `committer.rollback_run` MUST delete
  `dream_cluster_memos` rows for the rolled-back run and user, alongside the
  existing cluster-cache delete. Cascade rollback MUST delete each later run's
  memo rows.

## 8. Stage 5/6 caps and Stage 6 contract

- **DRM-COST-30 (call caps)** `dream.max_synthesis_calls_per_run` (default 10)
  and `dream.max_procedure_calls_per_run` (default 10) MUST be positive
  integers. `_synthesis` and `_procedures` MUST count attempted `run.call`
  invocations and stop issuing new calls once the cap is reached. Reaching a
  cap MUST NOT set `run.partial`; log `stage_cap_reached` with stage and count.
- **DRM-COST-31 (prompt contract)** `prompts.TEMPLATES["6.procedure"]` MUST
  state that the complete rendered procedure (title, trigger, numbered steps,
  traps, verified line) must be between 15 and 1600 characters. The template
  MUST remain ASCII and at most 2500 characters.
- **DRM-COST-32 (schema contract)** `ProcedureProposal` MUST validate rendered
  text length using `reflector.procedure_artifact` in a Pydantic
  `model_validator(mode="after")`; text outside 15..1600 characters MUST raise a
  validation error. `validator._schema_error` keeps the 15..1600 backstop and
  MUST accept any valid rendered procedure.
- **DRM-COST-33 (reject diagnostics)** In `runtime.execute`'s atomic-group
  pass, a group of one proposal that is already `REJECTED` or `ABORTED_CAS`
  MUST keep its original validation/reject_reason. Only multi-proposal groups
  (or a validated member rejected because another group member failed) use
  `atomic-group-rejected`. Existing multi-member patch-8 behavior MUST remain.

## 9. Output caps and budget accounting

- **DRM-COST-34 (`stage_output_tokens`)** `dream.stage_output_tokens` MUST be a
  validated mapping of non-empty prompt key strings to positive integers. The
  defaults MUST be:

  ```text
  2B.transcript 800
  2B.recall 400
  2B.triage 800
  2C.reask 800
  3.consolidate 1000
  4.reflect 1600
  5.synthesis 1000
  5.refresh 1000
  6.procedure 1400
  7A.categories 800
  7B.orientation 1200
  ```

  `_Runner.call` MUST pass the cap for its `prompt_key` as
  `max_output_tokens` to both `budget.allow` checks and to the client.
  `StructuredLLM.call` MUST continue to apply it to request
  `max_tokens`/`max_completion_tokens` and to its internal `budget.allow`
  check.
- **DRM-COST-35 (budget output gate)** `TokenBudget.allow` MUST accept optional
  `max_output_tokens`. It MUST reject when `used["output"] >=
  limits["output"] * 0.9`, and when a positive `max_output_tokens` would make
  `used["output"] + max_output_tokens > limits["output"]`. Existing callers
  without the argument MUST retain the old 90 percent behavior.
- **DRM-COST-36 (tier counters)** `TokenBudget` MUST track
  `tier_used = {"fast": {"input": ..., "output": ...}, "smart": {...}}`
  independently of `used`. Reserve/resize/release/charge_usage MUST keep both
  in sync, including subtract/restore behavior for failed reservations.
- **DRM-COST-37 (failed-attempt charging)** On a structured-output validation
  failure, rung fallback, temperature retry, or other retry where the provider
  returned usage, the failed attempt's actual input/output tokens MUST be
  charged to the budget before the retry reservation. When no usage is
  available, the reservation MUST be released with `success=False` as before.
- **DRM-COST-38 (retry and violation counters)** `StructuredLLM` MUST record
  last usage/input/output/requested max cap and increment `budget.retries` on
  every retry branch. `_Runner.call` MUST detect an output-cap violation when
  `output_tokens > cap + max(100, int(cap * 0.25))`, increment
  `budget.output_cap_violations`, log `llm_output_over_cap` with stage,
  prompt_key, requested cap, and actual output tokens, and after 3 consecutive
  violations for a tier disable that tier for the run
  (`llm_tier_disabled` with `reason="output-cap"`) and set `run.partial=True`.
  A single violation alone MUST NOT fail a valid response.

## 10. Telemetry, persistence, and logs

- **DRM-COST-39 (runner telemetry)** `_Runner` MUST track `stage_calls`,
  `prompt_calls`, `memo_cache_hits`, and expose `telemetry()` returning:
  `used`, `tier_used`, `stage_used`, `prompt_used`, `stage_calls`,
  `prompt_calls`, `retries`, `output_cap_violations`, `memo_cache_hits`.
  `runtime.execute` MUST return `"telemetry"` while keeping `"token_usage"`.
- **DRM-COST-40 (run row columns)** `runctl._finish_run` MUST persist:
  `fast_input_tokens`, `fast_output_tokens`, `smart_input_tokens`,
  `smart_output_tokens` from telemetry tier counters; `fast_model` and
  `smart_model` from effective config; and `clusters_cached` from
  `snapshot.cached_cluster_count`. `_insert_run` MUST also record effective
  model names.
- **DRM-COST-41 (summary and logs)** The run summary MUST include `"telemetry"`
  and `"warnings"`. `_Runner.call` (or `StructuredLLM`) MUST emit a bounded
  `llm_usage` log event per call with stage, prompt_key, tier, unit, input and
  output tokens, requested cap, and estimated input tokens when available. No
  prompt text or memory text may be logged. Existing `_write_log` redaction
  applies.

## 11. Configuration

- **DRM-COST-42 (new defaults)** `config.DEFAULTS["dream"]` MUST include:
  - `max_cluster_prompt_tokens: 8000`
  - `stage_output_tokens: <defaults from DRM-COST-34>`
  - `max_synthesis_calls_per_run: 10`
  - `max_procedure_calls_per_run: 10`

  `tests/unit/test_ledger.py::EXPECTED_DREAM_DEFAULTS` and
  `docs/CONFIGURATION_REFERENCE.md` MUST be updated.
- **DRM-COST-43 (validation)** `_validate_dream` MUST validate the new integer
  keys as positive integers and `stage_output_tokens` as a mapping with
  non-empty string keys and positive integer values. Existing validation rules
  MUST remain unchanged.
- **DRM-COST-44 (warnings)** Add `dream_config_warnings(cfg) -> list[str]`
  returning non-fatal warnings when input/output/smart-input budgets exceed
  10x design defaults, clusters exceed 100, verifications exceed 200, or slices
  exceed 12,000/24,000 characters. `runctl.run` MUST include `"warnings"` in
  results/summary and log `dream_config_warning` once per warning without
  blocking the run.

## 12. Documentation and verification

- **DRM-COST-45 (docs)** The documentation listed in design Section 12 MUST
  be updated to describe the new clustering, cache-before-selection, deferral
  semantics, memo table, Stage 6 contract, output caps, telemetry, and config
  keys. Remove stale "`max_cluster_size` unused" and "durable memo store not
  supported" statements where they no longer apply.
- **DRM-COST-46 (regression)** All existing unit tests MUST remain green
  except the known unrelated environmental failure(s) documented in the
  implementation log. Tests that encode superseded behavior
  (`test_cluster_limit_defers_seeds_and_does_not_cache_unevaluated_clusters`,
  `test_p4_2_deferral_uses_encounter_index`, `PROMPT_VERSION == "1"`) MUST be
  rewritten to the new spec, not deleted silently. No changes to
  `adapter/core/`.
- **DRM-COST-47 (acceptance)** A controlled local/scratch run MUST show:
  cluster count reduced from pair explosion to component count; second
  unchanged run with zero cluster-stage LLM calls; no repeated Stage 2B target
  without a payload-hash change; Stage 6 valid procedures not rejected for
  length; token telemetry persisted by stage/prompt/tier; and total tokens/run
  at least an order of magnitude below the 8M baseline for the same workload.
