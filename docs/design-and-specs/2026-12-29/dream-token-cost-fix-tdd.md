# Dream Token Cost Fix TDD Plan

Status: TDD test cases for the coding agent; superseded in part by `dream-partial-resumability-tdd.md`
Date: 2026-12-29
Baseline: feature/dreaming-phase-1a at 55d2055

The partial-resumability TDD supersedes the version, cache-key, verification,
and partial-run cache/memo expectations below. The remaining test cases are
unchanged.
Design: [dream-token-cost-fix-design.md](./dream-token-cost-fix-design.md)
Spec: [dream-token-cost-fix-spec.md](./dream-token-cost-fix-spec.md)

## 1. Rules

- Write each test before the implementation; run it and confirm it fails for
  the expected reason, then implement the smallest change that makes it pass.
- Prefer a new file `tests/unit/test_dream_cost_fix.py` for new cases; update
  existing test files only where the spec intentionally changes behavior.
- Do not edit `adapter/core/`, live config, ledger, Qdrant, or scheduler state.
- Plain 7-bit ASCII in code, comments, and docs.
- Use existing fixtures/helpers: `make_cfg`, `FakeQdrantRest`, `FakeMemory`,
  `seed_session_row`, `Registry`, `ledger.open_ledger`.
- Run the focused file first, then the smallest related files, then the full
  unit suite. Never fix known unrelated baseline failures.

Commands (PowerShell, from `C:\git\mem0-companion`):

```powershell
.venv\Scripts\python.exe -m pytest tests\unit\test_dream_cost_fix.py -q --tb=short
.venv\Scripts\python.exe -m pytest tests\unit\test_dream_patch5.py tests\unit\test_dream_patch6.py tests\unit\test_dream_patch7.py tests\unit\test_dream_patch8.py tests\unit\test_dream_runtime_audit.py tests\unit\test_dream_scale.py tests\unit\test_dream_prompts.py tests\unit\test_dream_transcripts.py tests\unit\test_llm_smart.py tests\unit\test_ledger.py -q --tb=short
.venv\Scripts\python.exe -m pytest tests\unit -q --tb=short --deselect tests\unit\test_vendoring.py::test_ven_02_patch_block_appended_exactly_once
```

Known baseline caveats from `dreaming-implementation-log.md`:

- `tests/unit/test_no_cloud_runtime.py::test_net_03_patched_memory_core_makes_no_cloud_request_with_key_set`
  is a pre-existing environmental failure; do not fix it.
- `tests/unit/test_mcp_audit.py::test_two_writers_no_interleaving` can be
  intermittent; run it in isolation if it fails.
- `tests/unit/test_vendoring.py::test_ven_02_patch_block_appended_exactly_once`
  is deselected by convention.
- `adapter/core` must remain unchanged; verify with
  `git status --short adapter/core` and `git diff -- adapter/core`.

## 2. Existing tests that intentionally change

These tests encode old behavior that the spec replaces. Rewrite them; do not
delete the coverage.

1. `tests/unit/test_dream_runtime_audit.py::test_collector_skips_clean_cluster_and_persists_processed_cache`
   - Old: only a `CLEAN` row is skipped.
   - New: both `CLEAN` and `PROCESSED` rows are skipped. Assert
     `second.clusters == []`, `second.clean_clusters == [["m1", "m2"]]`,
     `second.cached_cluster_count == 1`, and that a subsequent run with one
     member hash changed selects the cluster again.
2. `tests/unit/test_dream_runtime_audit.py::test_cluster_limit_defers_seeds_and_does_not_cache_unevaluated_clusters`
   - Old: `deferred_min_at` came from the deferred cluster and deferred members
     were removed from the verification queue.
   - New: assert `len(snapshot.clusters) == 1`,
     `len(snapshot.deferred_clusters) == 1`, `snapshot.deferred_min_at is None`
     when only cluster deferral occurred, deferred IDs remain in the
     verification queue, and uncached clusters are selected before cached ones.
     Keep the cache-persist assertion for evaluated clusters only.
3. `tests/unit/test_dream_scale.py::test_p4_2_deferral_uses_encounter_index`
   - Old: deferred clusters read encounter `seen_at` to set `deferred_min_at`.
   - New replacement: `test_deferred_cluster_does_not_touch_encounter_index` -
     use `NoIteration` for `snapshot.encounters` (or a sentinel
     `encounters_by_memory` that raises if read) and assert
     `_cluster(snapshot, cfg)` succeeds, selects the expected cluster,
     `snapshot.deferred_min_at` remains `None`, and a verification queue
     member in the deferred cluster is not removed.
4. `tests/unit/test_dream_prompts.py::test_fix_f1_templates_are_bounded_ascii_and_end_with_inert_rule`
   - `prompts.PROMPT_VERSION == "1"` becomes `== "2"` (or compare to the
     constant and assert the constant is `"2"`); add assertions that the
     `6.procedure` template mentions `1600` and stays ASCII / <= 2500 chars.
5. `tests/unit/test_ledger.py`:
   - Add `"dream_cluster_memos"` to `LEDGER_TABLES`.
   - Add new keys/defaults to `EXPECTED_DREAM_DEFAULTS`:
     `max_cluster_prompt_tokens`, `stage_output_tokens` (exact dict from spec),
     `max_synthesis_calls_per_run`, `max_procedure_calls_per_run`.
   - Schema version assertion accepts `"2"` (or asserts `SCHEMA_VERSION`).
6. `tests/unit/test_dream_runtime_audit.py::test_cluster_key_changes_with_member_state`
   - Extend to assert changing `categories`, `epistemic_status`, `tags`,
     `project_id`, `session_id`, `origin`, or `verbatim` changes the key, and
     changing the prompt/pipeline/cache versions changes the key.

## 3. New test file and fixtures

Create `tests/unit/test_dream_cost_fix.py` (or split into `test_dream_cost_clustering.py`,
`test_dream_cost_cache.py`, `test_dream_cost_budget.py` if the file grows beyond
about 1,500 lines). Suggested helpers:

```python
def _point(memory_id, *, text="fact", hash_=None, vector=None, session="s",
           categories=None, epistemic=None, tags=None, updated="2026-01-01"):
    # return payload/point dicts and provenance row consistent with collector
    ...

def _snapshot(points, vectors, sessions=None):
    # build collector.Snapshot with provenance session IDs
    ...
```

Tests must not call a real LLM or network. Use `runtime._Runner` with a
`llm_factory` fake client (`def call(self, model, **kwargs)`) and
`FakeQdrantRest`; `_Runner.call` may pass `max_output_tokens` and fakes accept
`**kwargs`.

## 4. Phase 1: clustering and selection

### TC-COST-01: version constants are used and invalidate old keys

- File: `tests/unit/test_dream_cost_fix.py`
- Setup: build a minimal snapshot with one pair cluster and `make_cfg()`.
- Assert:
  - `dream.DREAM_PIPELINE_VERSION == "3.1.0"`;
  - `prompts.PROMPT_VERSION == "2"`;
  - `collector.CLUSTER_CACHE_KEY_VERSION == "2"`;
  - `collector.cluster_key(...)` changes when `pipeline_version` changes from
    `"3.0.0"` to `"3.1.0"` and when `prompt_version` changes from `"1"` to
    `"2"`;
  - a key computed with the same inputs is stable across calls.
- Why red: constants/literals and key material are not yet changed.

### TC-COST-02: theme edges union into one component, not pair clusters

- Setup: 4 memories A,B,C,D in distinct sessions, all with `project_id="p"`,
  same categories, and vectors forming a chain where each adjacent pair has
  cosine >= `theme_cosine_threshold` (e.g. A-B, B-C, C-D) but A-C/A-D below
  threshold; set `max_clusters_per_run=25`, `theme_cosine_threshold=0.80`,
  `tight_cosine_threshold=0.99`, `max_cluster_size=20`.
- Call `collector._cluster(snapshot, cfg)`.
- Assert: exactly one cluster containing `["A","B","C","D"]`; no two-member
  pair clusters; `snapshot.cached_cluster_count` unaffected.
- Also assert a 3-node clique yields 1 cluster, not 3.
- Why red: current code appends one pair per qualifying edge.

### TC-COST-03: tight edge keeps a single-session component; non-tight
single-session component is dropped

- Two memories in the same session with cosine >= tight -> one cluster.
- Two memories in the same session with cosine between theme and tight, same
  project/categories -> no cluster (component spans only one session and has no
  tight edge).
- A chain spanning 2 sessions via a same-session intermediate (session1-session1-session2)
  -> one component kept because distinct session count is 2.

### TC-COST-04: max_cluster_size splitting is deterministic and partitions

- Setup: 5 memories all cosine >= tight within 20-dim vectors; set
  `max_cluster_size=3`; give distinct `memory_id`s and deterministic session
  IDs; ensure `max_cluster_prompt_tokens` large.
- Call `_cluster`.
- Assert: no cluster has > 3 members; union of clusters is all memories exactly
  once (except allowed singleton if odd; for 5 expect clusters of 3 and 2);
  sorted member lists; running twice gives identical result (also compare
  NumPy and pure-Python fallback by monkeypatching `__import__` as in
  `test_p4_2_cluster_equivalence_at_planted_boundaries`).
- Also test `max_cluster_size=1`: no clusters of size >=2 (all singletons
  dropped) and no crash.

### TC-COST-05: oversized cluster token split preserves members and cap

- Setup: 8 memories with very long text (e.g. 4000 chars each), all near
  identical vectors, `max_cluster_size=20`,
  `max_cluster_prompt_tokens=3000` (so every cluster exceeds the cap even after
  halving until single-member splits).
- Call `_cluster`.
- Assert: every emitted cluster is either a single member (if one record alone
  exceeds cap) or has `collector.cluster_estimated_tokens(snapshot, cluster) <= 3000`;
  all 8 memories appear exactly once across emitted clusters (when splitting
  to singleton, single-member clusters are returned for the overflow case; the
  implementation may choose to emit single-member splits only to preserve
  data - see design Section 4.5); deterministic output across two calls.
- Also test with moderate long texts (e.g. 2200 chars, cap 3000) that splitting
  yields >=2 clusters each <= cap with all members preserved and no singletons
  if avoidable.

### TC-COST-06: cache-before-selection skips both statuses

- Setup: 3 two-member clusters with distinct newest timestamps (C1 newest, C3
  oldest), `max_clusters_per_run=1` (or `limit_clusters=1`), and insert a
  `PROCESSED` cache row for C1's key (and in a separate case a `CLEAN` row).
- Run a full `collector.collect` with `FakeQdrantRest` + `Registry` where
  deterministic vectors make C1/C2/C3.
- Assert:
  - `snapshot.clean_clusters` contains the cached cluster(s) up to the
    selection window;
  - `snapshot.cached_cluster_count >= 1`;
  - `snapshot.clusters` selects the first uncached cluster (C2), proving cached
    cluster C1 did not consume the cap;
  - `snapshot.deferred_clusters` contains C3 (and not the clean cluster);
  - `snapshot.evaluated_clusters == snapshot.clusters`;
  - `snapshot.cluster_keys` has keys for C1, C2, C3.
- Repeat with 2 cached clusters and cap=1 -> selected is C3, clean contains the
  first cached cluster(s) bounded by cap (document exact expected list).

### TC-COST-07: deferred clusters do not pin watermark or strip verification

- Setup: 4 memories `a..d` in two tight pairs; `limit_clusters=1`; no
  checkpoint; `max_verifications_per_run=40`; provenance created dates
  2026-01-01..04; registry sessions old; no epistemic status/hash state.
- Call `collector.collect`.
- Assert:
  - one selected cluster, one deferred cluster;
  - `snapshot.deferred_min_at is None` (only cluster deferral happened);
  - all four memories remain in `snapshot.verification_queue` (members of the
    deferred cluster are not removed);
  - `snapshot.cluster_keys` covers selected + deferred.
- Also run with `max_verifications_per_run=2`: assert the two beyond the cap
  set `deferred_min_at` to the earliest deferred candidate timestamp (proving
  real deferral still works).

### TC-COST-08: in-flight seed and in-flight retrieval still hold watermark

- Extend/keep existing cases:
  - in-flight memory seed sets `deferred_min_at` and is excluded from
    verification;
  - in-flight retrieval sets `deferred_min_at` and is excluded from recall
    queue;
  - assert neither is affected by the removed deferred-cluster logic.

## 5. Phase 2: verification seeds and committed hashes

### TC-COST-09: QDRANT_PATCH persists last_dreamed_hash and run id

- Setup: `FakeQdrantRest` point `m1` with payload `{"user_id":..., "data":...,
  "hash": "h1", "rev": 1}`; `ledger.open_ledger`; build a `runtime._Runner` with
  a fake client returning `TranscriptVerdict(VERIFIED, ...)` or call
  `committer` directly with a prepared QDRANT_PATCH operation `{"fields":
  {"epistemic_status": "transcript_verified"}, ...}`.
- Run commit/prepare/apply.
- Assert: `memory_state(m1)["last_dreamed_hash"] == "h1"`,
  `last_dream_run_id == run_id`, `epistemic_status == "transcript_verified"`.
- Repeat for LEDGER_ONLY field update (e.g. `epistemic_status`/decay) with a
  retrieved hash; assert same hash/run id.
- Repeat for QDRANT_INSERT (Dream artifact) and assert the inserted payload's
  hash/run id are recorded.

### TC-COST-10: merged patches preserve the target hash

- Setup: two QDRANT_PATCH operations on the same target in one batch, fields
  `{"epistemic_status": ...}` and `{"categories": [...]}` (no hash field),
  target hash `h2`.
- Run prepare/merge/commit.
- Assert merged `ledger_after.memory_state.last_dreamed_hash == "h2"`; neither
  operation clears it to null.

### TC-COST-11: unchanged memory is not re-verified after apply

- Setup: memory `m1` with hash `h1`, no state/epistemic; fake LLM returns
  VERIFIED; apply a run or directly commit the VERIFIED patch; then run
  `collector.collect` with the same Qdrant payload and a checkpoint watermark
  equal to the first run's start (or later than provenance).
- Assert: `m1` is NOT in `snapshot.verification_queue`; state has
  `epistemic_status=transcript_verified` and `last_dreamed_hash=h1`.
- Then mutate the payload hash to `h2` (simulating a memory update) and collect
  again; assert `m1` IS in `verification_queue`.

### TC-COST-12: Dream's own state/encounter updates do not self-seed

- Setup: memory already verified (`epistemic_status="transcript_verified"`,
  `last_dreamed_hash=payload_hash`), provenance created/updated before the
  watermark. Update only `memory_state.updated_at` to now and add a
  `memory_encounters` row; keep payload hash and provenance unchanged.
- Run `collector.collect` with `run_started_at` after all timestamps and a
  checkpoint watermark after provenance.
- Assert: memory is NOT in `verification_queue`; `deferred_min_at` is not
  altered by its timestamp.
- Also test: session row `updated_at` after watermark with member already
  verified/hash-unchanged does not add it; a new unverified member in that
  session is added.

### TC-COST-13: `last_dreamed_hash` controls verification for ledger-only state

- Setup: memory with state `epistemic_status="unverifiable"` but
  `last_dreamed_hash=None` -> in verification queue (legacy row needs one
  migration pass).
- After a patch sets hashes (or manually state update with hash) -> not in
  queue. This documents backward behavior for old rows.

## 6. Phase 3: cache, durable memos, Stage 5/6

### TC-COST-14: cache key includes all mutable member fields

- Build `cluster_key` with a member descriptor and mutate one field at a time:
  `categories`, `epistemic_status`, `tags`, `project_id`, `session_id`,
  `origin`, `verbatim`, `hash`, `dream_state`, `encounter_count`.
- Assert each mutation changes the key.
- Mutate non-key config fields (irrelevant) and assert key unchanged.

### TC-COST-15: apply persists Stage 4 memos and next run reuses them

- Setup: a two-member cross-session tight cluster; fake smart client returns
  one `ReflectionBatch` memo for Stage 4; fake clients for other stages return
  no proposals; `mode="apply"`, `force=True`, with `collector`/`pipeline` or
  real pipeline using `FakeQdrantRest` and tmp ledger.
- Run 1 (COMPLETED): assert one `dream_cluster_memos` row with cluster_key,
  memo_index 0, supporting_ids, kind, statement, run_id, and `fresh` was true
  during the run (e.g. capture from `run.memos`).
- Simulate same cluster selected again (delete cache row or run with a fresh
  snapshot whose crop removes cache): run 2 must load cached memo, make zero
  Stage 4 LLM calls, add no duplicate MEMO proposals, increment
  `memo_cache_hits`, and Stage 5/6 must make zero calls for cached memos
  (`fresh=False`).
- Assert plan mode run does not insert `dream_cluster_memos` rows.

### TC-COST-16: rollback and cascade delete memo rows

- Create two completed apply runs (or insert ledger rows) each with memo rows
  keyed by run_id; call `committer.rollback_run` for the first without cascade
  -> assert first run's memo rows gone, second's remain.
- Call cascade rollback on the earlier run -> assert later run's memo rows also
  gone; cluster cache behavior unchanged.

### TC-COST-17: Stage 5/6 only process fresh memos and honor caps

- Build a `runtime._Runner` with `snapshot.memo_cache` containing cached memos
  and a fake smart client:
  - `run.memos` with a mix of fresh and cached memos; call `_synthesis` and
    `_procedures`; assert only fresh memo units produce calls; cached memos
    produce none.
  - Set `max_synthesis_calls_per_run=1` / `max_procedure_calls_per_run=1` with
    3 eligible fresh memos; assert exactly one call each, no `run.partial`,
    and `stage_cap_reached` event/trace was logged (inject `log` callable and
    capture events).

### TC-COST-18: Stage 6 contract and diagnostics

- `ProcedureProposal` with a rendered text of 1600 chars validates; 1601 chars
  raises `ValidationError`; 14 chars raises; 15 chars validates (if valid
  fields).
- `prompts.TEMPLATES["6.procedure"]` contains `"1600"` and is ASCII <= 2500
  chars.
- A fake smart client returns a valid `ProcedureProposal` (title/steps/traps)
  whose rendered text is 1200 chars; run `_procedures` with transcript
  evidence + passing quote; assert proposal passes `validator.validate_proposal`
  (when validated context points/slices supplied) or at least
  `validator._schema_error` returns None.
- A single rejected PROCEDURE proposal goes through `runtime.execute` and
  keeps `validation.reject_reason == "unverified-procedure"` or
  `"artifact-text-bounds"`, not `"atomic-group-rejected"`. Verify a
  multi-proposal atomic group still gets `atomic-group-rejected`.

### TC-COST-19: Stage 6 call cap and output cap

- Fake smart client for Stage 6 returns a valid proposal; with
  `max_procedure_calls_per_run=2` and 5 trap memos, assert only 2 calls.
- Assert the `StructuredLLM` request for `6.procedure` carries
  `max_tokens == 1400` (or configured cap) via a sender spy in
  `tests/unit/test_llm_smart.py`-style test.

## 7. Phase 4: output caps, accounting, telemetry

### TC-COST-20: stage output caps are passed and validated

- `make_cfg(config_json={"dream": {"stage_output_tokens": {"4.reflect": 321}}})`;
  `_Runner` with fake client capturing kwargs; call `run.call(...,
  prompt_key="4.reflect")`; assert `kwargs["max_output_tokens"] == 321` and the
  budget allow/reserve path receives the same cap (spy on `TokenBudget.allow`).
- Missing key falls back to default cap (e.g. 1600) or None per design: assert
  configured default for `4.reflect` is 1600.
- Config validation: non-int/0/negative/empty-key `stage_output_tokens` raises
  `ConfigError`; defaults include every prompt key in `prompts.TEMPLATES`
  (except any intentionally omitted; all current keys are included).

### TC-COST-21: TokenBudget output gate and tier counters

- `TokenBudget.allow` with output used near 90% returns False as before;
  with output used + `max_output_tokens` > output limit returns False; with no
  cap behaves as before.
- Reserve/release/settle and charge_usage update
  `tier_used["fast"|"smart"]` correctly; a failed reservation subtracts only
  the estimate and restores prior counters.
- Existing `used` values stay as before.

### TC-COST-22: failed validation attempts are charged

- Use `StructuredLLM(..., sender=fake)` where attempt 1 returns a wrong-typed
  value with usage `{"prompt_tokens": 100, "completion_tokens": 50}` and
  attempt 2 returns valid with usage `{"prompt_tokens": 110,
  "completion_tokens": 20}`.
- Assert `budget.retries == 1`; `budget.used["input"] == 210`,
  `budget.used["output"] == 70`, `budget.used["smart_input"] == 210` (assuming
  tier smart); no reservation leaks (`budget.reserved == {}`).
- Also test failure with no usage: previous rollback behavior preserved
  (estimate subtracted, no output added).
- Test temperature retry and rung fallback increment `budget.retries`.

### TC-COST-23: output-cap violation detection and tier disable

- `_Runner` fake client returns `last_output_tokens = cap + 1000` for three
  calls on the same tier; assert `budget.output_cap_violations == 3`,
  `run.partial is True`, a `llm_tier_disabled` event with reason `output-cap`
  was logged (inject `log`), and subsequent `run.call` for that tier returns
  None without invoking client.
- A single violation below tolerance does not disable; within tolerance edge
  `cap + max(100, cap*0.25)` is not a violation per spec (test boundary).

### TC-COST-24: telemetry snapshot and run summary

- Run `runtime.execute` with fake clients and assert `result["telemetry"]`
  contains `used`, `tier_used`, `stage_used`, `prompt_used`, `stage_calls`,
  `prompt_calls`, `retries`, `output_cap_violations`, `memo_cache_hits`.
- Run `runctl.run` with a fake pipeline returning telemetry and `warnings`;
  assert `dream_runs` row has fast/smart input/output token columns, fast/smart
  model names, and `clusters_cached`; summary JSON includes `telemetry` and
  `warnings`.
- Assert `llm_usage` log event exists (parse `dream/logs/dream.jsonl`) with
  input/output tokens, stage, prompt_key, tier, unit, requested_cap; assert no
  memory text/prompt text appears in the log line.

### TC-COST-25: config warnings and defaults

- `config.dream_config_warnings(cfg)` returns warnings for
  `max_input_tokens_per_run=10_000_000`, output=10_000_000, clusters=100,
  slices=24_000; returns none for design defaults.
- `runctl.run` with expensive config includes warnings in result/summary and
  logs `dream_config_warning`; run still proceeds/status as expected.
- Config defaults/validation tests for new keys; update
  `EXPECTED_DREAM_DEFAULTS` in `test_ledger.py` and `test_cfg` validation
  parametrizations if any.

## 8. Phase 5: two-run acceptance and scale regression

### TC-COST-26: two-run fake pipeline makes zero repeated cluster calls

- Use real `collector.collect` + `runctl.run` with a fake pipeline/fake LLM factory
  that:
  - returns a valid Stage 4 `ReflectionBatch` for first run;
  - returns a CategoryBatch patch or VERIFY patch that applies;
  - records calls per stage/prompt_key.
- Seed a small Qdrant/registry with 2-4 memories in one cross-session tight
  cluster plus a session/recall-free setup; config `enabled=True, mode=apply`,
  `orientation_enabled=False`, `max_clusters_per_run=25`, `max_verifications_per_run=40`
  and maybe `max_verifications_per_run=0`? (positive integer required; use a
  separate test where verification queue causes one 2B call, then assert it
  does not repeat on run 2.)
- Run 1 until COMPLETED. Run 2 with no changes.
- Assert run 2 has no cluster-stage LLM calls (Stage 3/4/5/6 = 0), no Stage 2B
  target repeats (or 0 Stage 2B calls if memory was verified in run 1),
  `cached_cluster_count >= 1`, watermark advanced (or unchanged only if a real
  deferred seed exists), and summary/run-row telemetry reflects cache hits.
- This is the main regression test that would fail without all fixes.

### TC-COST-27: pairing regression / scale test

- Build 60 memories in 4 topic components across distinct sessions with dense
  theme edges (each component ~15 nodes, chain/clique), `max_clusters_per_run=10`,
  `max_cluster_size=20`, `max_cluster_prompt_tokens=8000`.
- Call `collector._cluster` (pure Python fallback optional) and assert:
  - number of clusters is small (e.g. <=10 components/splits, definitely not
    60*59/2 pairs);
  - no cluster has > max_cluster_size members; no cluster exceeds token cap
    (unless single-member overflow);
  - no duplicate membership across emitted clusters (each memory appears once).
- Also assert runtime of 60-node clustering is reasonable (< a couple of
  seconds with NumPy) and no full encounter scan occurs.

### TC-COST-28: existing behavior preserved

- Re-run focused existing suites and check:
  - CAS, staged journal, rollback, plan immutability, no-cloud audit, prompts,
    transcript bounding, stage shares, token budget 90% behavior, patch 7/8
    rollback/rejection tests.
- Add a check that `git diff -- adapter/core` is empty and no file under
  `C:\Users\Frank\.mem0` was modified by tests (tests use tmp_path).

## 9. Suggested commit order (red/green per phase)

1. `test: add failing cost-fix clustering and cache tests` (TC-COST-01..08, 14)
2. `fix(dream): union thematic clusters and enforce cluster caps`
3. `test: add verification hash and self-seed regressions` (TC-COST-09..13)
4. `fix(dream): persist dreamed hashes and stop self-seeding`
5. `test: add memo cache, Stage 5/6, and rollback regressions` (TC-COST-15..19)
6. `fix(dream): cache cluster evaluations and persist memos`
7. `test: add budget accounting, output caps, and telemetry regressions` (TC-COST-20..25)
8. `fix(dream): enforce output caps and persist token telemetry`
9. `test: add two-run acceptance and scale regressions` (TC-COST-26..27)
10. `docs: update Dream cost fix documentation`

Keep each commit focused; do not combine docs/test-only commits with unrelated
changes.

## 10. Definition of done

- All new tests pass; rewritten old tests pass; focused existing suites pass.
- Full unit suite has no new failures beyond the known baseline caveats.
- `git status --short adapter/core` is empty.
- Docs updated per spec DRM-COST-45.
- Report includes: test command results, files changed, any spec deviation,
  and remaining operator actions (config rollback, scratch run, model eval).
