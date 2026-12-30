# Excessive Token Usage Fix — Merge and Config Guide

Audience: coding agent working on the other PC that already has the
`feature/dreaming-phase-1a` branch and needs to merge the token-cost fixes.

The partial-resumability work supersedes the pipeline/cache versions and
partial-run cache/memo behavior described in this historical handoff. See
`dream-partial-resumability-spec.md` for the current contract.

## 1. Branch and commit map

- Base branch: `feature/dreaming-phase-1a`
- Base commit used for this work:
  `55d20557251e555b3ea5f69de58d621167d7450e` (`test: update installation
  documentation paths`)
- Fix branch: `excessive_token_usage_fix` (branched from the base above)

Commits on `excessive_token_usage_fix` on top of the base:

| Commit | Purpose |
|---|---|
| `5d6de58` | Added the 2026-12-29 token-cost analysis, design, spec, TDD, investigation, and agent-prompt docs. |
| `bbe873e` | `fix(dream): reduce token cost and repeated work` — core Dream code fix, config keys, telemetry, schema migration, and related documentation/tests. |
| `e5b3ad1` | `test(dream): cover cost fix acceptance and speed up cluster splitting` — acceptance tests plus the faster `_split_large_component` implementation. |
| `8146a61` | Added the Dream reporting/helper scripts, including `scripts/dream_token_usage.py`. |
| This document | Merge and operator configuration handoff. |

Verify the relationship before merging:

```powershell
git switch feature/dreaming-phase-1a
git log --oneline feature/dreaming-phase-1a..excessive_token_usage_fix
git diff --stat feature/dreaming-phase-1a...excessive_token_usage_fix
```

If `feature/dreaming-phase-1a` has not moved past `55d2055`, the merge can be a
fast-forward. If it has moved, use a normal merge and resolve conflicts in
favor of both changes; do not drop the new config keys, the
`dream_cluster_memos` table, or the tests.

```powershell
# Once excessive_token_usage_fix is available locally or fetched from origin:
git switch feature/dreaming-phase-1a
git merge --ff-only excessive_token_usage_fix
# If the branch has diverged, use `git merge excessive_token_usage_fix`
# and resolve conflicts before running the test suite.
```

## 2. Where the design documents live

### Existing Phase 1A / Dream baseline docs

These are already on `feature/dreaming-phase-1a` (and therefore also present
after merging `excessive_token_usage_fix`):

- `docs/design-and-specs/2016-12-24/mem0-dreaming-architecture-v3.md`
- `docs/design-and-specs/2016-12-24/memory-dreaming-smart-runtime-recall-spec.md`
- `docs/design-and-specs/2016-12-24/memory-dreaming-phase-1a-tdd.md`
- Other Phase 1A patch and implementation docs under
  `docs/design-and-specs/2016-12-24/`

### Excessive-token fix docs

These are **added by `excessive_token_usage_fix`** (not present on the original
Phase 1A base) under `docs/design-and-specs/2026-12-29/`:

| File | Contents |
|---|---|
| `dream-token-cost-analysis.md` | Root-cause analysis of the 8M+ token runs and projections. |
| `dream-token-cost-fix-design.md` | Detailed implementation design (cache ordering, memo reuse, watermark, caps, telemetry). |
| `dream-token-cost-fix-spec.md` | Numbered requirements (`DRM-COST-01` onward). |
| `dream-token-cost-fix-tdd.md` | TDD test cases and acceptance expectations. |
| `dream-token-cost-fix-agent-prompt.md` | The implementation prompt used for the code fix. |
| `dream-token-usage-investigation.md` | Earlier token-usage investigation and measurements. |
| `excessive-token-usage-merge-and-config-guide.md` | This handoff guide. |

Also updated by `bbe873e` / `e5b3ad1`: `docs/DREAM_MECHANISM.md`,
`docs/CONFIGURATION_REFERENCE.md`, `docs/DATABASE_SCHEMA.md`,
`docs/TECHNICAL_GUIDE.md`, `docs/DEVELOPER_GUIDE.md`,
`docs/IMPLEMENTATION_STATUS.md`, `docs/ARCHITECTURE.md`,
`docs/DEPLOYMENT_OPERATIONS.md`, and `docs/TROUBLESHOOTING.md`.

## 3. What the code fix does

The merge is not just a config change. `excessive_token_usage_fix` includes:

- Dream pipeline version `3.1.0` and prompt version `2`.
- Cluster cache key version `2`; old cache rows are treated as misses and do
  not need a destructive migration.
- `max_cluster_prompt_tokens` (default `8000`) with deterministic recursive
  splitting of oversized clusters.
- Cache check **before** `max_clusters_per_run` / `limit_clusters` selection.
- New additive table `dream_cluster_memos` (`SCHEMA_VERSION = "2"`); created
  automatically on ledger open. Rollback removes memo rows alongside cache
  rows.
- Reuse of cached Stage 4 memos; Stage 5/6 only process `fresh` memos.
- Verification/watermark/seeding changes and persisted `last_dreamed_hash` /
  `last_dream_run_id`.
- New config keys and validation:
  - `dream.max_cluster_prompt_tokens`
  - `dream.stage_output_tokens`
  - `dream.max_synthesis_calls_per_run` (default `10`)
  - `dream.max_procedure_calls_per_run` (default `10`)
  - `dream_config_warnings(cfg)` non-fatal warnings for excessively large
    budgets/limits.
- Per-prompt output caps passed to `StructuredLLM`; failed-attempt charging;
  tier counters, stage/prompt telemetry, persisted token/model columns, and
  `llm_usage`/`llm_error`/cap/tier log events.
- Stage 6 procedure prompt/validator contract (`15..1600` rendered chars).
- No changes to `adapter/core/`.

## 4. Live config fixes for the excessive token usage

These are **operator config changes**, not repository files. Do not copy the
local PC's `config.json` wholesale: the remote PC has its own data directory,
user id, and AWS Bedrock `llm` / `llm_smart` configuration. Update only the
`dream` section and preserve the existing provider/auth blocks.

### 4.1 Backup first

For a VS Code Copilot install, the file is typically
`%USERPROFILE%\.mem0\vscode-copilot-plugin\config.json`; for another host use
that host's data-dir `config.json` (respect `MEM0_CODE_DATA_DIR` if set).

```powershell
$p = "$env:USERPROFILE\.mem0\vscode-copilot-plugin\config.json"
Copy-Item -LiteralPath $p -Destination "$p.bak-$(Get-Date -Format 'yyyyMMdd-HHmmss')"
```

### 4.2 Roll back the drifted workload settings

The drifted settings that amplified token usage were replaced with the
following tested values:

| Key | Drifted value | Fixed value |
|---|---:|---:|
| `dream.slice_tail_chars` | `12000` | `3000` |
| `dream.slice_claim_max_chars` | `24000` | `6000` |
| `dream.max_clusters_per_run` | `100` | `25` |
| `dream.max_cluster_size` | `50` | `20` |
| `dream.max_cluster_prompt_tokens` | absent | `8000` |
| `dream.stage_budget_share` | custom 0.9 map | `{}` |
| `dream.max_verifications_per_run` | `200` | `40` |
| `dream.max_recall_verifications_per_run` | `100` | `20` |
| `dream.max_mutations_per_run` | `500` | `50` |
| `dream.max_decay_mutations_per_run` | `2000` | `500` |
| `dream.max_label_mutations_per_run` | `1000` | `200` |
| `dream.max_input_tokens_per_run` | `10000000` | `1000000` |
| `dream.max_output_tokens_per_run` | `10000000` | `400000` |
| `dream.max_smart_input_tokens_per_run` | `5000000` | `400000` |
| `dream.max_wall_seconds` | `3600` | `1800` |
| `dream.orientation_max_chars` | `4000` | `1800` |
| `dream.orientation_compact_chars` | `2000` | `900` |
| `dream.active_project_window_days` | `90` | `30` |

Also ensure these new defaults exist (or simply omit them so the code defaults
apply):

- `dream.max_synthesis_calls_per_run`: `10`
- `dream.max_procedure_calls_per_run`: `10`

### 4.3 Set the stage output caps

The code's built-in `stage_output_tokens` defaults are lower (see
`docs/CONFIGURATION_REFERENCE.md`). On the validated setup, structured
responses with reasoning tokens repeatedly truncated at the low caps, causing
`StructuredOutputError`, `PARTIAL` runs, and repeated work. Use these working
values as the starting point:

```json
{
  "dream": {
    "slice_tail_chars": 3000,
    "slice_claim_max_chars": 6000,
    "max_clusters_per_run": 25,
    "max_cluster_size": 20,
    "max_cluster_prompt_tokens": 8000,
    "stage_budget_share": {},
    "max_verifications_per_run": 40,
    "max_recall_verifications_per_run": 20,
    "max_mutations_per_run": 50,
    "max_decay_mutations_per_run": 500,
    "max_label_mutations_per_run": 200,
    "max_input_tokens_per_run": 1000000,
    "max_output_tokens_per_run": 400000,
    "max_smart_input_tokens_per_run": 400000,
    "max_wall_seconds": 1800,
    "orientation_max_chars": 1800,
    "orientation_compact_chars": 900,
    "active_project_window_days": 30,
    "max_synthesis_calls_per_run": 10,
    "max_procedure_calls_per_run": 10,
    "stage_output_tokens": {
      "2B.transcript": 1200,
      "2B.recall": 800,
      "2B.triage": 12000,
      "2C.reask": 12000,
      "3.consolidate": 12000,
      "4.reflect": 12000,
      "5.synthesis": 8000,
      "5.refresh": 8000,
      "6.procedure": 16000,
      "7A.categories": 8000,
      "7B.orientation": 12000
    }
  }
}
```

Notes for the remote Bedrock setup:

- Keep the existing `llm`, `llm_smart`, provider, model, API-key, and Bedrock
  region/profile settings untouched. Only the `dream` block above belongs in
  this migration.
- These caps are ceilings; a model that finishes earlier spends less. They
  provide headroom for reasoning tokens consumed before the structured JSON
  payload.
- If the configured Bedrock model has a lower hard maximum output limit than a
  cap, clamp that stage cap to the model's supported limit rather than letting
  the provider reject the request.
- `max_input_tokens_per_run=1000000` and
  `max_output_tokens_per_run=400000` will still emit non-fatal
  `dream_config_warning` messages because they exceed the design guardrails
  (`600000` / `150000`). The warnings are expected for this tested config and
  do not fail a run. For a strict guardrail-compliant 2-cluster test, you can
  temporarily use `600000` / `150000` / `400000`; increase only when moving
  beyond 2-cluster runs.
- Do not raise `max_clusters_per_run`, slices, or verification limits back to
  the drifted values. Start validation with `--limit-clusters 2`.

### 4.4 Verify the config loads

From the repository with the adapter on `PYTHONPATH`:

```powershell
$env:PYTHONPATH = "C:\git\mem0-companion\adapter"  # adjust repo path
python -c "from mem0_adapter.config import load_config, dream_config_warnings; cfg=load_config(data_dir=r'<data-dir>'); print(cfg.dream['stage_output_tokens']); print(cfg.dream['max_cluster_prompt_tokens']); print(dream_config_warnings(cfg))"
```

Confirm the stage caps, `max_cluster_prompt_tokens=8000`, and that the only
warnings (if any) are the documented guardrail warnings.

## 5. Validation after merging

Run the affected unit tests first:

```powershell
python -m pytest `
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

Then run one bounded apply pass, using the remote host's data directory and
existing Bedrock provider configuration:

```powershell
$env:PYTHONPATH = "<repo>\adapter"
python -m mem0_adapter dream run --trigger cli --force --limit-clusters 2 `
  --data-dir "<data-dir>" --json
```

Expected result on a clean merge and correctly applied config:

- `status: "COMPLETED"`
- `errors: []`
- no `llm_error`, `token-budget`, or `llm_output_over_cap` events for the run
- new `dream_runs` row with `pipeline_version="3.1.0"`,
  `prompt_version="2"`, nonzero fast/smart token counters, and populated
  `summary_json.telemetry`
- new `dream_cluster_cache` rows for the evaluated clusters (status
  `PROCESSED` or `CLEAN`)
- `dream_cluster_memos` rows created for the run's Stage 4 memos

Local validation reference (not a guarantee for the remote data set):
`dream-20261229T221056Z-b4be08` completed with zero errors, 72 LLM calls, and
302,571 tokens (`221,837` input / `80,734` output; fast `179,377`/`62,304`,
smart `42,460`/`18,430`).

Optional token breakdown after the run (the script is included in
`8146a61`):

```powershell
python scripts\dream_token_usage.py <run-id>
python scripts\dream_token_usage.py -last_n_dates 2
```

## 6. Scaling to the ~6000-memory remote PC

The config values above were validated locally on ~1390 active managed memories
with `--limit-clusters 2`. They are **not a capacity guarantee** for 6000
memories. The remote host needs to scale its execution plan, not just copy the
config.

What the remote agent should know:

1. **There is no hard memory-count limit in config.** The collector scans all
   eligible memories on every run to build clusters. `max_clusters_per_run`
   only limits how many clusters are evaluated per run; the rest are deferred.
   A 6000-memory library will therefore take many runs to drain.
2. **Expect roughly 300+ clusters.** On the local snapshot, ~1390 active
   memories produced about 69 clusters (2 selected + 67 deferred), close to the
   `max_cluster_size=20` ceiling. If the remote density is similar, 6000
   memories means roughly 300 clusters; if clustering is looser, it can be
   higher. Measure before running LLM stages:

   ```powershell
   python -m mem0_adapter dream plan --trigger cli --force --no-llm `
     --limit-clusters 10 --data-dir "<data-dir>" --json
   ```

   Read the snapshot's cluster/deferred counts, verification queue length,
   recall queue length, and uncategorized candidate count, and note how long
   Stage 1 takes. This spends no LLM tokens.
3. **Do not start the remote PC with 25 clusters per run.** Based on the local
   per-cluster measurements (about 52k total tokens per 20-member cluster plus
   roughly 147k verification and 51k category overhead per run), a 25-cluster
   run is roughly 1.4–1.5M tokens. That exceeds the 90% input/output gates
   (900k input / 360k output) for the `1,000,000 / 400,000` budget, so the run
   will stop as `PARTIAL`; because `PARTIAL` runs do not persist the cluster
   cache, the next run can repeat the same work. Use:
   - `--limit-clusters 2` for the first smoke/validation run;
   - `--limit-clusters 5` to `10` for routine progress runs;
   - consider setting `dream.max_clusters_per_run` to `10` on the remote data
     dir until the cache/watermark follow-ups below are fixed. Keep the config
     value at 25 only if the operator always passes `--limit-clusters`.
4. **Fixed per-run overhead dominates early 6000-memory runs.** Verification
   (40 transcript + ~20 recall calls) is ~147k tokens per run, and 7A
   categories is capped at 100 memories per run (5 batches, ~51k tokens).
   With thousands of uncategorized memories, category work alone can require
   many runs. The same verification candidates may be repeated while the
   watermark is pinned (see Section 7).
5. **Total budget implication.** At roughly 600k–700k tokens per 10-cluster
   run, 300 clusters is on the order of dozens of runs and tens of millions of
   tokens if verification/category overhead repeats. Do not launch a bulk
   catch-up on the remote PC until the two follow-up issues in Section 7 are
   fixed or explicitly accepted as a temporary cost.
6. **Bedrock limits still apply.** Keep the remote `llm` / `llm_smart` Bedrock
   provider blocks unchanged. If the Bedrock model's maximum output is below a
   configured stage cap, clamp that cap to the model limit instead of sending
   an unsupported `maxTokens` value.

## 7. Known follow-ups (do not block this merge)

The merged code fix is required to make runs complete and to stop the worst
repetition, but two pre-existing behaviors still need a separate follow-up:

1. **Cluster cache invalidation after Dream's own mutations.** The cache key
   includes member `hash`, `categories`, `tags`, `epistemic_status`, and
   similar mutable metadata. After a completed run applies Stage 7A category
   assignments, those fields change and the next run's cluster keys can no
   longer match the just-written cache rows. The next run therefore evaluates
   the same/near-same clusters again. Fix by excluding Dream-owned mutable
   fields from the cache-key descriptor or updating keys after commit.
2. **Verification queue repeat while the watermark is pinned.** When the
   verification candidate count exceeds `max_verifications_per_run`, the
   deferred candidates pin `deferred_min_at`, and the same verification
   candidates can be requeued on the next run. Fix candidate/watermark
   bookkeeping (or lower verification limits only as an explicit temporary
   token-saving tradeoff).

These issues were observed in the local verification run and are documented
here so the remote agent does not assume token usage will fall automatically
on every subsequent run. The merge itself should preserve the code and tests
from `excessive_token_usage_fix` unchanged.
