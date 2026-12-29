# Dream Token Usage Investigation

Status: investigation only; no configuration or scheduler changes made
Date: 2026-12-29
Branch: feature/dreaming-phase-1a
Audience: operator and coding agent

Follow-up: [dream-token-cost-analysis.md](./dream-token-cost-analysis.md) covers
design-vs-implementation root causes, the remediation plan, industry practice,
and Claude Haiku 5.5 / GPT-6 Luna benchmarks and cost projections.

## 1. Executive summary

The Dream apply pipeline is not currently incremental-only. Two consecutive
manual applies each processed approximately 1,100 memories and 100 clusters,
and each used approximately 8 million combined input and output tokens.

The second apply used more tokens than the first, not fewer:

- First apply: 8,123,417 combined input + output tokens, 193 LLM calls.
- Second apply: 8,672,746 combined input + output tokens, 233 LLM calls.
- Increase: 549,329 tokens (6.76%) and 40 additional LLM calls.

The second apply ended PARTIAL because of a Stage 6 LLM provider HTTP 502.
It did not end PARTIAL because of token limits or a readback mismatch.

The current cluster cache does not provide token savings in these runs. All
100 cache rows are PROCESSED, and the collector only skips clusters whose
cache status is CLEAN. PROCESSED clusters are evaluated again.

The checkpoint watermark remains 2026-12-13T08:03:50+00:00. Deferred work is
therefore holding the watermark at an old timestamp. This can cause old work
to be reconsidered, but the evidence does not prove that this is the only or
main cause of the high token use.

The immediate remediation should be to reduce and measure the work per run,
then fix the cache/watermark behavior so unchanged clusters can actually be
skipped. Increasing token budgets only permits more work; it does not reduce
cost.

## 2. Scope and evidence rules

This document separates:

- Observed facts: values read from the Dream ledger and current configuration.
- Code-derived behavior: what the current source does.
- Hypotheses: possible causes that still need measurement or a controlled run.

No Dream run was started for this investigation. No configuration, scheduler,
Qdrant, or ledger data was changed.

## 3. Observed run evidence

### 3.1 First manual apply

Run ID: dream-20261229T002748Z-2e975e

- Mode: apply
- Status: COMPLETED
- Started: 2026-12-29T00:27:48+00:00
- Completed: 2026-12-29T00:49:20+00:00
- Duration: approximately 21 minutes 32 seconds
- Memories scanned: 1,109
- Active managed memories: 1,101
- Selected clusters: 100
- Evaluated clusters: 100
- Clean clusters: 0
- Deferred clusters: 2,293
- Verification queue: 57
- Recall queue: 19
- Proposals created: 339
- Proposals applied: 158
- LLM calls: 193
- Input tokens: 4,215,117
- Output tokens: 3,908,300
- Smart-tier input tokens: 3,677,753
- Combined input + output tokens: 8,123,417
- Commit errors: none

Proposal stages:

- Stage 2A: 3
- Stage 2B: 58
- Stage 4: 160
- Stage 5: 2
- Stage 6: 15
- Stage 7A: 100
- Stage 7B: 1

### 3.2 Second manual apply

Run ID: dream-20261229T044025Z-646063

- Mode: apply
- Status: PARTIAL
- Started: 2026-12-29T04:40:25+00:00
- Completed: 2026-12-29T05:13:40+00:00
- Duration: approximately 33 minutes 15 seconds
- Memories scanned: 1,112
- Active managed memories: 1,103
- Selected clusters: 100
- Evaluated clusters: 100
- Clean clusters: 0
- Deferred clusters: 1,977
- Verification queue: 97
- Recall queue: 19
- Proposals created: 378
- Proposals applied: 198
- LLM calls: 233
- Input tokens: 4,701,633
- Output tokens: 3,971,113
- Smart-tier input tokens: 3,680,818
- Combined input + output tokens: 8,672,746
- Error: Stage 6 ProviderError (llm-unavailable; http-502)

Proposal stages:

- Stage 2A: 3
- Stage 2B: 98
- Stage 3: 2
- Stage 4: 156
- Stage 5: 2
- Stage 6: 17
- Stage 7A: 99
- Stage 7B: 1

### 3.3 Comparison

| Measurement | First apply | Second apply | Change |
| --- | ---: | ---: | ---: |
| Input tokens | 4,215,117 | 4,701,633 | +486,516 (+11.54%) |
| Output tokens | 3,908,300 | 3,971,113 | +62,813 (+1.61%) |
| Smart-tier input | 3,677,753 | 3,680,818 | +3,065 (+0.08%) |
| Combined input + output | 8,123,417 | 8,672,746 | +549,329 (+6.76%) |
| LLM calls | 193 | 233 | +40 |
| Proposals created | 339 | 378 | +39 |
| Proposals applied | 158 | 198 | +40 |

Smart-tier input is included in total input. It is not an additional token
pool to add to the combined total.

## 4. Current configuration

The saved Dream configuration currently includes:

```text
enabled = true
mode = apply
commit_mode = staged_journal
schedule_local_time = 02:30
max_wall_seconds = 3600
max_input_tokens_per_run = 10000000
max_output_tokens_per_run = 10000000
max_smart_input_tokens_per_run = 5000000
max_verifications_per_run = 200
max_recall_verifications_per_run = 100
max_clusters_per_run = 100
max_cluster_size = 50
session_cooldown_seconds = 1800
scheduled_quiet_seconds = 120
idle_quiet_seconds = 600
orientation_enabled = true
wiki_enabled = false
max_mutations_per_run = 500
max_decay_mutations_per_run = 2000
max_label_mutations_per_run = 1000
max_archive_fraction = 0.25
```

Current stage budget shares:

```text
2B.transcript = 0.15
2B.recall     = 0.05
7A            = 0.10
4             = 0.35
5             = 0.05
6             = 0.10
7B            = 0.05
```

The token limits are upper bounds. They do not make the pipeline incremental
and do not reduce the amount of work performed.

## 5. Checkpoint and cache evidence

Current checkpoint:

```text
last_run_id = dream-20261229T044025Z-646063
watermark_at = 2026-12-13T08:03:50+00:00
last_completed_at = 2026-12-29T05:13:40+00:00
total_runs = 8
```

Current cluster cache:

```text
Total rows: 100
PROCESSED: 100
CLEAN: 0
```

All 100 rows were written by the first apply at 2026-12-29T00:49:20+00:00.
The second apply ended PARTIAL, so it did not persist a new cluster-cache
batch.

The collector only moves a cluster to clean_clusters when its cache status is
CLEAN. PROCESSED clusters remain in the active cluster list and are evaluated
again.

## 6. Code-derived behavior

### 6.1 Stage 1 reads the full memory collection

collector.collect reads Qdrant points, provenance, sessions, ledger state,
artifacts, lineage, and encounters. It then builds verification candidates and
clusters from the snapshot.

This means a run is not restricted to only newly captured memories. Old
memories can be reconsidered when their state or hash does not match the
Dream state, or when they belong to selected clusters.

### 6.2 Deferred work holds the watermark at an old timestamp

The collector sets deferred_min_at when it defers in-flight sessions,
verification candidates beyond the per-run limit, or clusters beyond the
per-run cluster limit.

deferred_watermark returns the earlier of the run start and deferred_min_at.
The checkpoint stores that value as watermark_at.

The current watermark is 2026-12-13T08:03:50+00:00. This is consistent with
old deferred work being reconsidered. It is a likely contributor, but the
current evidence does not quantify how much of the token use it causes.

### 6.3 Cluster cache only skips CLEAN clusters

The collector reads dream_cluster_cache and marks a cluster clean only when
the cache status is CLEAN.

runctl._cache_statuses assigns:

- PROCESSED when proposals were applied for the cluster.
- CLEAN when the cluster was evaluated but no proposals were applied.

runctl persists cache rows only when the final run status is COMPLETED.

Therefore:

- A cluster with applied proposals is marked PROCESSED and is evaluated again.
- A cluster with no applied proposals can be marked CLEAN and skipped later.
- A PARTIAL run does not persist a new cache batch.

This is a cluster-evaluation cache, not an LLM response cache. It does not
reuse previous LLM outputs or avoid recomputing prompts for PROCESSED
clusters.

### 6.4 Plan-only cache is separate

Plan mode can read CLEAN statuses from the latest PLANNED run summary. Apply
mode does not consume that plan-only cache. This prevents a dry run from
marking work as applied, but it also means Plan and Apply do not share the
same cache behavior.

### 6.5 Runtime errors can change final status after commit

commit() advances the checkpoint when its own status is COMPLETED.

After commit, runctl checks result["partial"]. A runtime LLM error can set
that flag and change the final run status to PARTIAL without undoing the
checkpoint update.

This explains why the second run can be PARTIAL while the checkpoint points
to that run. It also means PARTIAL does not necessarily mean that all
checkpoint and cache side effects were rolled back.

### 6.6 Token accounting is per run, not a cost model

TokenBudget tracks input, output, and smart-tier input for one run. It uses
provider usage when available and estimates otherwise.

The separate dream_runs token columns were zero for the inspected runs. The
usable values are in dream_runs.summary_json under token_usage.

There is no persisted per-stage or per-prompt token breakdown in the current
run summary. That makes it difficult to prove which stage caused the largest
share of cost without adding instrumentation.

## 7. Possible causes, ranked by current evidence

### 7.1 High per-run workload limits

Evidence: 100 clusters, up to 200 verification candidates, up to 100 recall
verifications, and large mutation limits are configured.

Assessment: likely contributor. The pipeline is allowed to process a large
fraction of the collection in every run.

### 7.2 PROCESSED clusters are reevaluated

Evidence: all 100 cache rows are PROCESSED; the collector skips only CLEAN
clusters; both runs evaluated 100 clusters.

Assessment: strong contributor. The cache is present but not suppressing the
selected clusters in these runs.

### 7.3 Old deferred watermark

Evidence: watermark_at and deferred_min_at remain 2026-12-13T08:03:50+00:00.

Assessment: likely contributor. Old work can remain eligible, but its exact
token contribution is not yet measured.

### 7.4 Large Stage 4 reflection workload

Evidence: Stage 4 produced 160 proposals in the first run and 156 in the
second. The configured Stage 4 share is 0.35 of the input budget.

Assessment: likely major contributor. Stage 4 uses the smart tier and can
produce many memos, which later feed synthesis and procedure stages.

### 7.5 Stage 7A category updates

Evidence: Stage 7A produced 100 proposals in the first run and 99 in the
second.

Assessment: likely contributor. Each category assignment is a separate LLM
batch and a separate patch operation.

### 7.6 Stage 2B verification workload

Evidence: Stage 2B produced 58 proposals in the first run and 98 in the
second. The verification queue increased from 57 to 97.

Assessment: likely contributor, especially because transcript prompts can be
dense and use a conservative character-to-token estimate.

### 7.7 LLM retries and structured-output fallback

Evidence: the second run made 40 more LLM calls and ended with an HTTP 502.

Assessment: possible contributor. Retries, validation retries, and structured
output fallback can increase calls and tokens. The current summary does not
provide enough detail to quantify retries.

### 7.8 Token accounting limitations

Evidence: token columns are zero; only aggregate summary_json token_usage is
available.

Assessment: observability problem, not necessarily a direct token cause. It
prevents precise stage-level cost attribution.

## 8. Remediation options

### Option A: Reduce per-run workload immediately

This is the lowest-risk way to reduce cost without changing pipeline logic.

Suggested starting point, to be validated rather than assumed optimal:

```text
max_clusters_per_run = 25
max_verifications_per_run = 40
max_recall_verifications_per_run = 20
max_mutations_per_run = 50
max_decay_mutations_per_run = 500
max_label_mutations_per_run = 200
max_wall_seconds = 600
```

These are the built-in defaults in config.py. They are not a guarantee of a
specific token reduction. Measure one run after changing them.

Expected effect: fewer clusters, fewer LLM calls, fewer proposals, and lower
tokens per run. Deferred work may take more runs to catch up.

### Option B: Make cluster caching effective

Investigate why selected clusters are marked PROCESSED rather than CLEAN.

Required behavior to verify:

- Unchanged clusters with no applied proposals should become CLEAN.
- Later runs with the same cache key should skip those clusters.
- PROCESSED clusters should be reevaluated when their key changes.
- PARTIAL runs should not incorrectly mark unapplied work as CLEAN.

Expected effect: fewer Stage 4/5/6 LLM calls for unchanged clusters.

This requires code investigation and tests. It is not solved by adding a
configuration flag.

### Option C: Fix deferred-watermark progression

Investigate why deferred_min_at remains at 2026-12-13T08:03:50+00:00.

Required behavior to verify:

- Deferred work is retried without permanently pinning the watermark to an
  old timestamp.
- New work is processed even when older deferred work exists.
- The watermark advances only when the corresponding work is complete.

Expected effect: less repeated old work and more predictable incremental
processing.

This requires code investigation and tests. Manually editing the checkpoint
is not recommended because it can skip deferred work.

### Option D: Add per-stage token telemetry

Add read-only diagnostics that record, per run and prompt/stage:

- LLM calls
- Input tokens
- Output tokens
- Smart-tier input tokens
- Retry/fallback count
- Cache hits and misses
- Deferred reason counts

Expected effect: precise identification of the expensive stages. This does
not itself reduce tokens, but it makes remediation measurable.

### Option E: Reduce prompt size and output verbosity

Potential changes:

- Reduce transcript slice sizes.
- Limit the number of records sent in each smart-tier batch.
- Shorten system prompts where safe.
- Bound reflection memo count and synthesis output length.
- Avoid unnecessary orientation regeneration when nothing changed.

Expected effect: lower input and output tokens per call. Quality and evidence
requirements must be preserved.

### Option F: Use Plan mode for controlled evaluation

Plan mode does not commit memory changes, but it still performs LLM work and
writes run/proposal metadata. It is useful for measuring proposals without
applying them.

It is not a token-saving mode. Use it to compare workload settings before
allowing scheduled applies.

### Option G: Disable or limit expensive stages temporarily

The CLI supports --stages. This can isolate a stage for diagnosis, but it is
not a complete daily pipeline.

Example for a controlled Stage 7A measurement:

```powershell
$env:PYTHONPATH = 'C:\git\mem0-companion\adapter'
& 'C:\git\ad-hoc\mem0-install\.venv\Scripts\python.exe' -m mem0_adapter dream plan --trigger cli --force --stages 7A --data-dir 'C:\Users\Frank\.mem0\vscode-copilot-plugin' --json
```

Use Plan mode for this kind of measurement unless applying that stage is
intentional.

## 9. Recommended investigation order

1. Record the current configuration and run IDs.
2. Add per-stage token and cache telemetry.
3. Run one Plan-mode measurement with reduced workload limits.
4. Compare tokens, LLM calls, proposals, and deferred counts.
5. Investigate PROCESSED versus CLEAN cache behavior with focused tests.
6. Investigate deferred-watermark progression with focused tests.
7. Only then enable scheduled applies with the validated settings.

Do not increase token budgets to solve this problem. The current budgets are
already high enough to permit approximately 8 million tokens per run.

## 10. Validation criteria

A successful remediation should demonstrate:

- Lower combined input + output tokens per run.
- Fewer LLM calls for unchanged work.
- CLEAN cache entries for unchanged clusters with no applied proposals.
- Cache hits on a subsequent run with unchanged cluster keys.
- A watermark that advances without skipping deferred work.
- No new PARTIAL status caused by token-budget exhaustion.
- No regression in proposal quality or provenance.

## 11. Source references

- adapter/mem0_adapter/dream/collector.py: Stage 1 snapshot, watermark,
  cluster selection, and cluster cache reads.
- adapter/mem0_adapter/dream/runtime.py: LLM calls, stage execution, token
  budget errors, and runtime partial flag.
- adapter/mem0_adapter/dream/llm.py: token accounting and structured-output
  retries.
- adapter/mem0_adapter/dream/runctl.py: run lifecycle, cache statuses,
  checkpoint updates, and final PARTIAL handling.
- adapter/mem0_adapter/dream/commit_core.py: commit status and checkpoint
  updates.
- adapter/mem0_adapter/config.py: default workload and token settings.
- C:\Users\Frank\.mem0\shared\memory-ledger.db: observed run, checkpoint, and
  cluster-cache evidence.
- C:\Users\Frank\.mem0\vscode-copilot-plugin\config.json: observed runtime
  configuration.
