# Coding Agent Prompt — Dream Partial-Resumable Cluster Checkpointing

You are implementing a focused Dream reliability/cost fix in
`C:\git\mem0-companion`.

## Branch / base

- Current base branch: `excessive_token_usage_fix`
- Current base commit: `be498fb` (docs-only additions after the token-cost fix)
- Create a new working branch from this base, for example
  `dream-partial-resumability`, unless the operator tells you to work directly
  on the current branch.

## Required reading

Read these documents fully before editing:

1. `docs/design-and-specs/2026-12-29/dream-partial-resumability-design.md`
2. `docs/design-and-specs/2026-12-29/dream-partial-resumability-spec.md`
3. `docs/design-and-specs/2026-12-29/dream-partial-resumability-tdd.md`
4. Context only:
   - `docs/design-and-specs/2026-12-29/dream-token-cost-fix-spec.md`
   - `docs/design-and-specs/2026-12-29/dream-token-cost-fix-design.md`

## Goal

Make Dream `apply` runs resumable **per selected cluster**:

- If one cluster or one global stage fails, the run stays `PARTIAL`.
- Every cluster that completed all cluster-scoped work cleanly gets a
  `dream_cluster_cache` row (`CLEAN` or `PROCESSED`) immediately.
- Failed/incomplete/commit-incomplete clusters get **no** cache row.
- The next run skips completed clusters and retries only incomplete/deferred
  clusters.
- Make the related fixes required for that progress to survive:
  - persist Stage 4 memos only for `COMPLETED` runs, and load only completed-run
    memo rows;
  - bump cache key to v3 with stable inputs (exclude Dream-owned mutable
    metadata that cluster prompts do not use);
  - stop already-verified hash-matching memories from being requeued solely
    because the checkpoint watermark is pinned.

Do not expand scope beyond the design/spec.

## Exact scope

### 1. Versioning

- `adapter/mem0_adapter/dream/__init__.py`: `DREAM_PIPELINE_VERSION = "3.2.0"`.
- `adapter/mem0_adapter/dream/collector.py`:
  `CLUSTER_CACHE_KEY_VERSION = "3"`.
- `prompts.PROMPT_VERSION` remains `"2"`.
- No ledger schema change, no new tables.

### 2. Runtime per-cluster progress

File: `adapter/mem0_adapter/dream/runtime.py`.

Implement what `dream-partial-resumability-design.md` Section 4 and spec
requirements `DRM-RESUME-10` through `DRM-RESUME-23` require:

- `_Runner.cluster_order` / `_Runner.cluster_incomplete`;
- `begin_cluster_tracking()`, `mark_cluster_incomplete(cluster_key, reason)`,
  `cluster_progress()`;
- call `begin_cluster_tracking()` in `runtime.execute` before stages;
- add optional keyword-only `cluster_key` to `run.call`;
- mark cluster incomplete on tier-disabled skip, wall-time stop, both
  token-budget gates, budget-exhausted `StructuredOutputError`, and LLM
  exceptions with the reason taxonomy from the spec;
- include `cluster_key` in error entries/logs only when provided;
- pass `cluster_key` from all cluster-scoped call sites:
  `_triage` (2B and 2C), `_consolidation` (3), `_reflection` (4), `_synthesis`
  (5, from memo), `_procedures` (6, from memo);
- ensure Stage 5/6 `run.add` proposals carry the memo's `cluster_key`;
- in the Stage 5 embedding-exception branch set `run.partial = True` and mark
  its cluster incomplete with `embedding-error`;
- do not pass `cluster_key` from global stages: `2B.transcript`, `2B.recall`,
  `5.refresh`, `7A.categories`, `7B.orientation`;
- include `"cluster_progress": {"complete": [...], "incomplete": {...}}` in the
  result returned by `runtime.execute`.

Keep existing error/log shapes unchanged when `cluster_key` is not passed so
existing tests stay green.

### 3. runctl partial cache persistence

File: `adapter/mem0_adapter/dream/runctl.py`.

Implement spec requirements `DRM-RESUME-30` through `DRM-RESUME-43`:

- `_cache_statuses(..., complete_keys: set[str] | None = None)`:
  - `complete_keys=None` keeps current behavior exactly;
  - provided set filters evaluated keys to complete keys only;
  - `PROCESSED` if applied proposal maps to the key, else `CLEAN`;
  - omitted keys are never returned as `CLEAN`;
  - when `complete_keys` is provided and `applied_ids is None`, the applied
    set is empty (complete keys are `CLEAN`).
- Commit-result filtering is **proposal-scoped only**:
  - inspect operations submitted in `result["operations"]` that carry a
    `proposal_id`; a cluster key is blocked only if that proposal has an
    explicit `cluster_key` equal to the key and the proposal is not in the
    applied set (commit result `applied_proposal_ids` union `dream_journal`
    APPLIED union `dream_proposals` APPLIED), or a readback mismatch names a
    target used by one of that cluster's submitted operations.
  - never map by shared target membership, parents, wiki sources, legacy
    journal rows, or raw write-failure strings; never fail all clusters closed
    for an unmappable failure.
  - validation-rejected proposals and global-stage proposals/operations
    (no explicit `cluster_key`) never block a cluster even if they target a
    cluster member.
- Persist `_persist_cluster_cache` in apply mode on both `COMPLETED` and
  `PARTIAL` when real `cluster_progress` is present and cache statuses are
  non-empty.
- Keep fallback: if `result` has no `cluster_progress` (legacy/embedded test
  pipeline), persist only when status is `COMPLETED`, with no new filtering.
- Do not write cache rows or memo rows for plan, `no_llm`, orient-only,
  failed, circuit-breaker, or deferred-busy runs.
- Persist `dream_cluster_memos` only when the final run status is `COMPLETED`.
- Keep run status `PARTIAL` when partial; do not upgrade it.
- Do not overwrite/delete prior rows for incomplete clusters.
- Add summary field:

  ```json
  "cluster_progress": {
    "complete": 3,
    "incomplete": 1,
    "incomplete_reasons": {"<cluster-key>": "structured-output"}
  }
  ```

- Do not change `dream_runs.clusters_cached` semantics (it stays cache hits
  loaded at start).
- Preserve plan-mode cache-hint behavior as specified, but plan mode still
  writes no DB cache/memo rows.

### 4. Memo reuse safety

Files: `adapter/mem0_adapter/dream/collector.py` (query), tests.

- Persist `dream_cluster_memos` only when final run status is `COMPLETED`
  (apply, not `no_llm`, not `orient_only`).
- Load `dream_cluster_memos` rows for selected clusters only when the source
  `dream_runs` row has `status = 'COMPLETED'` for the same user/run; if
  multiple completed runs exist for a key, use the latest completed run only.
- Do not change rollback delete-by-run_id behavior.

### 5. Cache key v3

File: `adapter/mem0_adapter/dream/collector.py` and matching fallback in
`runtime._cluster_key`.

`DRM-RESUME-60` through `DRM-RESUME-65`:

- include only: `memory_id`, `hash`, `dream_state`, `origin`, `verbatim`,
  `project_id`, `session_id`;
- exclude: `categories`, `tags`, `encounter_count`, `epistemic_status`;
- retain top-level key material (cache version, pipeline/prompt version,
  effective fast/smart model, instructions hash, both cosine thresholds, sorted
  members);
- both collector and runtime key paths must agree for the same snapshot.

### 6. Verification candidate progress

File: `adapter/mem0_adapter/dream/collector.py`.

`DRM-RESUME-70` through `DRM-RESUME-75`:

- candidate requires `state is None`, missing/empty `epistemic_status`, or
  `last_dreamed_hash != payload.hash`;
- provenance timestamps remain ordering/deferral timestamps but do not requeue
  a verified memory whose hash matches;
- session rows still add only members satisfying `needs_verify`;
- changed payload hash must requeue;
- leave `2B.recall` unchanged.

## Tests and documentation

Follow `dream-partial-resumability-tdd.md`.

Add the three suggested new test files and update existing tests where
specified, especially:

- `tests/unit/test_dream_cost_fix.py` — pipeline `3.2.0`, cache key version
  `3`, new descriptor inclusion/exclusion keys.
- `tests/unit/test_dream_cost_runtime.py` — any `3.1.0` fixture/version
  expectations where behavior changes.
- `tests/unit/test_dream_runtime_audit.py` — partial summary and cache
  regressions.

Write tests first or alongside implementation; do not delete existing coverage
to make tests pass. Update directly related docs:
`docs/DREAM_MECHANISM.md`, `docs/DATABASE_SCHEMA.md` cache/memo notes, and
`docs/CONFIGURATION_REFERENCE.md` only if it documents affected behavior.

## Constraints

- Do **not** modify `adapter/core/`.
- Do **not** edit live data under `C:\Users\<user>\.mem0\` (config, ledger,
  Qdrant, logs, backups).
- Do **not** call live LLM endpoints, network services, or real Qdrant in
  tests; use temp dirs and existing fakes (`FakeQdrantRest`, temp `Registry`,
  temp ledgers, fake LLM clients).
- Do **not** commit secrets or API keys.
- Do **not** change the staged-journal commit protocol or ledger schema.
- Do **not** alter unrelated `2016-12-24` docs or the existing merge/config
  guide unless a direct reference is required.
- Preserve all existing behavior for `COMPLETED` runs, plan mode, `no_llm`,
  rollback, and commit recovery.

## Implementation order

1. Read the design/spec/TDD docs and inspect the current code/tests named in
   the design.
2. Add version/cache-key v3 changes and update existing key tests.
3. Add collector memo filter and verification candidate fix; add collector
   tests.
4. Add runtime cluster tracking and call-site mapping; add runtime tests.
5. Add runctl complete-key filtering, partial cache persistence, commit
   filtering, and summary fields; add runctl tests.
6. Update existing tests and docs.
7. Run the targeted suite from the TDD doc, then any additional relevant unit
   tests discovered during implementation.

## Validation commands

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

Report:

- files changed;
- requirements implemented (DRM-RESUME IDs);
- tests added/updated and exact command results;
- any spec ambiguity or follow-up discovered;
- confirmation that no live data, config, Qdrant, or `adapter/core` was
  modified.
