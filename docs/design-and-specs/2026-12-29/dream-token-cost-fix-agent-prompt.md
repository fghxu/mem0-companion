# Coding Agent Prompt: Dream Token Cost Fix

You are implementing the Dream token-cost fix in `C:\git\mem0-companion` on
branch `feature/dreaming-phase-1a` (baseline commit `55d2055`). Work
autonomously and follow TDD. Do not ask for confirmation unless blocked by a
contradiction in the documents.

This historical prompt is superseded in part by
`dream-partial-resumability-agent-prompt.md` for pipeline/cache versions,
cache-key material, verification seeding, and partial-run cache/memo behavior.

## Required reading, in order

1. `docs/design-and-specs/2016-12-29/dream-token-cost-fix-design.md`
2. `docs/design-and-specs/2016-12-29/dream-token-cost-fix-spec.md`
3. `docs/design-and-specs/2016-12-29/dream-token-cost-fix-tdd.md`
4. For context only: `docs/design-and-specs/2016-12-29/dream-token-cost-analysis.md`
5. Relevant existing code:
   - `adapter/mem0_adapter/dream/collector.py`
   - `adapter/mem0_adapter/dream/runtime.py`
   - `adapter/mem0_adapter/dream/llm.py`
   - `adapter/mem0_adapter/dream/commit_core.py`
   - `adapter/mem0_adapter/dream/runctl.py`
   - `adapter/mem0_adapter/dream/committer.py`
   - `adapter/mem0_adapter/dream/models.py`
   - `adapter/mem0_adapter/dream/prompts.py`
   - `adapter/mem0_adapter/dream/__init__.py`
   - `adapter/mem0_adapter/ledger.py`
   - `adapter/mem0_adapter/config.py`
   - `docs/DREAM_MECHANISM.md`, `docs/CONFIGURATION_REFERENCE.md`,
     `docs/DATABASE_SCHEMA.md`, `docs/ARCHITECTURE.md`,
     `docs/TECHNICAL_GUIDE.md`, `docs/DEVELOPER_GUIDE.md`,
     `docs/IMPLEMENTATION_STATUS.md`

Read only the sections you need; keep context focused.

## Hard constraints

- Do not modify `adapter/core/`.
- Do not modify live files under `C:\Users\Frank\.mem0`, the user's
  `config.json`, Qdrant data, ledger database, or Windows scheduled task.
- Do not call a real LLM, network endpoint, or local LLM ports such as 33333 or
  3030. All tests must use fake clients/senders and `tmp_path`.
- Use existing tools, fixtures, and tests. Do not add new dependencies.
- Plain 7-bit ASCII in code, comments, and docs. Do not add unnecessary
  comments; comment only non-obvious behavior.
- Make complete, surgical changes that satisfy the spec; do not fix unrelated
  pre-existing issues.
- TDD: write the failing tests first, run them, then implement the smallest
  change that passes. Do not weaken assertions to make tests pass; if a
  behavior genuinely changed by spec, update the specific old tests listed in
  the TDD document.
- Known unrelated baseline failure that must not be fixed:
  `tests/unit/test_no_cloud_runtime.py::test_net_03_patched_memory_core_makes_no_cloud_request_with_key_set`.
  The MCP audit concurrency test can be run in isolation if intermittent.
- Never fix a baseline failure by changing `adapter/core`.
- Do not edit the analysis document (`dream-token-cost-analysis.md`) until the
  implementation is verified; if updating it afterward, add only a short
  implementation-status note.

## Implementation order (follow the spec, not this list blindly)

### Step 0: baseline and guard checks

1. Run:
   ```powershell
   .venv\Scripts\python.exe -m pytest tests\unit\test_dream_prompts.py tests\unit\test_dream_patch5.py tests\unit\test_dream_patch6.py tests\unit\test_dream_patch7.py tests\unit\test_dream_patch8.py tests\unit\test_dream_runtime_audit.py tests\unit\test_dream_scale.py tests\unit\test_llm_smart.py tests\unit\test_ledger.py -q --tb=short
   ```
   Record the baseline failures. Do not fix known unrelated ones.
2. Confirm `git status --short adapters/core` is clean and branch is
   `feature/dreaming-phase-1a`.

### Step 1: version constants and prompt version

Implement spec DRM-COST-01..03 and design Sections 3.1-3.2:

- Bump `DREAM_PIPELINE_VERSION` to `"3.1.0"` in `dream/__init__.py`.
- Bump `prompts.PROMPT_VERSION` to `"2"` and add the Stage 6 length rule
  (DRM-COST-31).
- Add `collector.CLUSTER_CACHE_KEY_VERSION = "2"`.
- Replace hard-coded `"3.0.0"` / `"1"` in Dream code paths with the constants
  (collector call, runtime `_cluster_key`, runctl `_insert_run`/checkpoint,
  commit_core checkpoint writes).
- Update `test_dream_prompts.py` and any tests asserting old versions.

### Step 2: Stage 1 clustering, size/token caps, cache-before-selection

Implement design Sections 4.1-4.6 and spec DRM-COST-04..14:

- Add `Snapshot.cached_cluster_count` and `Snapshot.memo_cache`; update
  `_summary_snapshot` and `_finish_run`/`_insert_run` as required.
- Add `collector.cluster_member_descriptor(snapshot, memory_id)`, use it in
  `_point_for_cache`, `cluster_key`, and `runtime._cluster_key`.
- Rework `_cluster` to one union-find partition over tight/theme edges with
  session-span/tight filtering, deterministic greedy `max_cluster_size`
  splitting, and recursive `max_cluster_prompt_tokens` splitting.
- Add `max_cluster_prompt_tokens` config default/validation.
- Read cache rows before selection; skip both `CLEAN` and `PROCESSED` keys;
  select first `max_clusters_per_run` (or `limit_clusters`) uncached clusters;
  populate `clean_clusters` bounded by selection window, `cached_cluster_count`,
  `deferred_clusters`, `evaluated_clusters`, and `cluster_keys`.
- Remove deferred-cluster watermark scan and both verification-queue removal
  blocks.
- Update the old tests named in TDD Section 2.

### Step 3: verification seed sources and committed hashes

Implement design Sections 4.8 and 5 and spec DRM-COST-18..23:

- In `collector.collect`, remove `memory_state.updated_at` and encounter
  `seen_at` from verification candidate timestamps. Use state/hash and
  provenance timestamps; restrict session-added IDs to memories satisfying the
  state/hash rule. Preserve real deferrals (in-flight seeds, in-flight
  retrievals, verification cap) holding `deferred_min_at`.
- In `commit_core._state_values`, add `target_hash`/`run_id`; set
  `last_dreamed_hash` and `last_dream_run_id` for QDRANT_PATCH, LEDGER_ONLY,
  QDRANT_INSERT; preserve across merged patches (`_merged_patch`).
- Update `test_dream_scale.py::test_p4_2_deferral_uses_encounter_index` and
  any old tests that depend on encounter-index seed deferral.

### Step 4: durable Stage 4 memos and cache persistence

Implement design Section 6 and spec DRM-COST-24..29:

- Add `dream_cluster_memos` DDL/index and bump ledger `SCHEMA_VERSION` to `"2"`.
- Update `tests/unit/test_ledger.py` table lists/defaults.
- Collector loads cached memos for selected clusters into `snapshot.memo_cache`.
- Runtime `_reflection` reuses cached memos (fresh=False, no LLM/no MEMO
  proposals; increment `memo_cache_hits`) or calls LLM and marks fresh=True.
- `runctl.run` persists Stage 4 MEMO proposals in apply modes (even PARTIAL),
  not plan; deterministic `memo_id`; insert-or-replace by
  `(user_id, cluster_key, memo_index)`.
- `_synthesis`/`_procedures` skip non-fresh memos.
- Add memo count/cap keys `max_synthesis_calls_per_run` and
  `max_procedure_calls_per_run` (defaults 10) and enforce caps without setting
  partial.
- `committer.rollback_run` deletes `dream_cluster_memos` rows for the rolled-back
  run; cascade deletes each rolled-back run's rows.
- Verify plan mode writes no memo/cache rows; no_llm runs write no cache.

### Step 5: Stage 6 contract and rejection diagnostics

Implement design Section 7 and spec DRM-COST-30..33:

- Add Stage 6 prompt rule for 15..1600 rendered characters.
- Add `ProcedureProposal` model validator using `reflector.procedure_artifact`;
  keep `validator._schema_error` backstop.
- Preserve original `REJECTED`/`ABORTED_CAS` validation for single-proposal
  atomic groups in `runtime.execute`; keep multi-proposal group behavior.
- Add tests for 1600/1601/14/15 bounds, full procedure validation, rejection
  diagnostics, and cap enforcement.

### Step 6: output caps, budget accounting, telemetry, config warnings

Implement design Sections 8-9 and spec DRM-COST-34..44:

- Add `stage_output_tokens` config defaults and validation; pass per-prompt cap
  from `_Runner.call` to `client.call(max_output_tokens=...)`.
- Extend `TokenBudget` with `tier_used`, `retries`, `output_cap_violations`,
  optional `max_output_tokens` check in `allow`.
- Charge failed validation/rung/temperature attempts with actual provider usage
  when available; release `success=False` when unavailable; increment retries.
- Track `last_usage`/`last_input_tokens`/`last_output_tokens`/
  `last_requested_max_output` on `StructuredLLM`; detect output cap violations
  in `_Runner.call`; log `llm_output_over_cap`; disable tier after 3
  consecutive violations with reason `output-cap` and set partial.
- Add `_Runner` stage/prompt call counters and `telemetry()`, include
  `"telemetry"` in `execute`; include telemetry/warnings in run summary.
- Add `llm_usage` log event per call (no prompt/memory text).
- Persist token/model/clusters_cached columns in `dream_runs`; use effective
  model names (smart fallback to fast model). Implement
  `dream_config_warnings(cfg)` and emit `dream_config_warning` events.
- Add tests per TDD Section 7.

### Step 7: documentation

Update only directly related docs per spec DRM-COST-45:
`docs/DREAM_MECHANISM.md`, `docs/CONFIGURATION_REFERENCE.md`,
`docs/DATABASE_SCHEMA.md`, `docs/ARCHITECTURE.md`, `docs/TECHNICAL_GUIDE.md`,
`docs/DEVELOPER_GUIDE.md`, `docs/IMPLEMENTATION_STATUS.md`.
Remove stale "`max_cluster_size` unused" / "durable memo store not supported"
claims where the code now implements them. Keep docs ASCII.

### Step 8: verification

Run at minimum:

```powershell
.venv\Scripts\python.exe -m pytest tests\unit\test_dream_cost_fix.py -q --tb=short
.venv\Scripts\python.exe -m pytest tests\unit\test_dream_prompts.py tests\unit\test_dream_patch5.py tests\unit\test_dream_patch6.py tests\unit\test_dream_patch7.py tests\unit\test_dream_patch8.py tests\unit\test_dream_runtime_audit.py tests\unit\test_dream_scale.py tests\unit\test_llm_smart.py tests\unit\test_ledger.py tests\unit\test_dream_commit.py tests\unit\test_dream_commit_recovery_edges.py tests\unit\test_dream_synthesis.py tests\unit\test_dream_transcripts.py -q --tb=short
.venv\Scripts\python.exe -m pytest tests\unit -q --tb=short --deselect tests\unit\test_vendoring.py::test_ven_02_patch_block_appended_exactly_once
git diff --check
git status --short adapter/core
```

If `tests/unit/test_dream_cost_fix.py` is split, run all new cost-fix test
files. Do not run live/integration tests that call real models or Qdrant.

## Report format when finished

Return:

1. Summary of implemented areas and files changed.
2. New/updated test names and exact pass/fail counts.
3. Any spec deviation with reason and exact rule ID.
4. Known pre-existing failures observed (do not fix).
5. Operator-only follow-up steps (do not execute): apply the rollback config
   from the design, run a scratch/local plan/apply with no live config edit,
   inspect token telemetry, then evaluate Haiku 5.5 vs GPT-6 Luna.
