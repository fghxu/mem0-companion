# Dream Token Cost: Design vs Implementation Findings, Fix Plan, and Model Options

Status: investigation and design findings only; no code, configuration, scheduler,
Qdrant, or ledger changes made
Date: 2026-12-29
Audience: operator and coding agent
Related: [dream-token-usage-investigation.md](./dream-token-usage-investigation.md),
[mem0-dreaming-architecture-v3.md](./mem0-dreaming-architecture-v3.md),
[memory-dreaming-smart-runtime-recall-spec.md](./memory-dreaming-smart-runtime-recall-spec.md),
[docs/DREAM_MECHANISM.md](../../DREAM_MECHANISM.md)

Implementation set: [dream-token-cost-fix-design.md](./dream-token-cost-fix-design.md),
[dream-token-cost-fix-spec.md](./dream-token-cost-fix-spec.md),
[dream-token-cost-fix-tdd.md](./dream-token-cost-fix-tdd.md), and the
ready-to-use [coding agent prompt](./dream-token-cost-fix-agent-prompt.md).

## 1. Executive summary

The question was whether the initial design ignored running cost, or whether the
implementation is wrong, and how to reduce token usage. The answer is:

1. The initial design did consider running cost. It set conservative defaults
   (60,000 input / 15,000 output / 40,000 smart-input tokens per run, 25
   clusters, 40 verifications, 600 seconds, 3,000-character transcript tail,
   6,000-character claim window) and documented that verifying the full corpus
   once is a one-time multi-million-token cost.
2. The design still has important blind spots and false assumptions, mainly
   around caching, deferral/watermark behavior, transient LLM output, and the
   absence of a hard cost ceiling.
3. The implementation has several concrete defects and one major configuration
   drift. These multiply the number of LLM calls and make the pipeline
   effectively non-incremental:
   - thematic clustering creates overlapping two-member clusters instead of
     union-find components (about 2,000 clusters for 831 clustered memories on
     this PC);
   - `last_dreamed_hash` is never written for atomic memories, so the same
     verification targets are verified again;
   - the cluster cache skips only `CLEAN` clusters, while every selected cluster
     becomes `PROCESSED` through label-only patches whose fields are not in the
     cache key, so previously evaluated clusters are re-evaluated;
   - Stage 4 memos are regenerated every run and are not durable, and Stage 6
     procedures are effectively 100% rejected by a validation bound that the
     prompt and schema do not communicate;
   - deferred clusters pin the checkpoint watermark to 2026-12-13, so the
     pipeline keeps reseeding old work.
4. The measured 8.1-8.7 million tokens per run are not explained by input prompt
   size alone. The dominant cost is output tokens: 3.9 million billed output
   tokens per run against about 0.09 million tokens of final structured JSON
   (about 43x). The local smart gateway also reports roughly 3x-5x more smart
   input tokens than the reconstructed prompts imply. The gateway/model in use
   (`deepseek-v4-flash` on the local port-3030 OpenAI-compatible endpoint)
   generates long hidden/verbose output, and a diagnostic probe showed it did
   not honor a requested `max_tokens` limit. This behavior must be verified
   against the real provider used on the work PC; it should not be assumed to
   transfer identically to Anthropic/OpenAI APIs.
5. Fixing the repetition/clustering/cache bugs and enforcing per-call output
   limits should reduce steady-state cost by one to two orders of magnitude.
   Configuration-only rollback is an immediate stopgap, but it cannot fix
   progress: with the current logic, a smaller budget produces repeated
   `PARTIAL` runs that never drain the backlog.
6. Claude Haiku 5.5 and GPT-6 Luna are both $0.10 input / $0.50 output per
   million tokens. At the current 8.4M-token run shape that is about $2.46 per
   run versus about $49 per run on Sonnet 5.6 or GPT-6.2 Sol. Public benchmarks
   put Haiku 5.5 ahead of GPT-6 Luna on capability, while independent
   Artificial Analysis data shows Haiku 5.5 is much more verbose and expensive
   per task at maximum effort. Model choice is secondary to fixing output
   bloat, effort/thinking settings, and repeated work; a small task-specific
   evaluation is recommended before switching the smart tier.

## 2. Scope and evidence rules

Evidence classes used below:

- Observed: values read from the ledger, current configuration, Qdrant payloads,
  and local logs. No Dream run was started for this analysis.
- Code-derived: behavior read from the current source tree.
- Hypothesis: a plausible cause that still needs a controlled measurement.
- External: provider documentation, pricing, and public benchmark pages
  accessed 2026-12-29.

The two inspected manual apply runs are:

- `dream-20261229T002748Z-2e975e` (first apply, `COMPLETED`)
- `dream-20261229T044025Z-646063` (second apply, `PARTIAL`)

The local smart endpoint (`llm_smart`, port 3030) was probed only with small
diagnostic requests. The local fast endpoint on port 33333 was off and was not
called. No sensitive memory text is quoted in this document.

## 3. What the measured runs actually did

### 3.1 Run totals

| Measurement | First apply | Second apply | Change |
| --- | ---: | ---: | ---: |
| Status | COMPLETED | PARTIAL (Stage 6 HTTP 502) | |
| LLM calls | 193 | 233 | +40 |
| Input tokens | 4,215,117 | 4,701,633 | +486,516 (+11.5%) |
| Output tokens | 3,908,300 | 3,971,113 | +62,813 (+1.6%) |
| Smart-tier input (subset of input) | 3,677,753 | 3,680,818 | +3,065 |
| Fast-tier input (derived: input - smart) | 537,364 | 1,020,815 | +483,451 |
| Combined input + output | 8,123,417 | 8,672,746 | +549,329 (+6.8%) |
| Proposals created / applied | 339 / 158 | 378 / 198 | |
| Memories scanned / active managed | 1,109 / 1,101 | 1,112 / 1,103 | |
| Clusters selected / deferred | 100 / 2,293 | 100 / 1,977 | |
| Verification / recall queues | 57 / 19 | 97 / 19 | |
| Clean clusters | 0 | 0 | |
| Cluster cache rows | 100 PROCESSED | 100 PROCESSED | |
| Checkpoint watermark | 2026-12-13T08:03:50+00:00 | 2026-12-13T08:03:50+00:00 | unchanged |

The second run ended PARTIAL because Stage 6 hit a provider HTTP 502, not
because it exhausted a token budget. Its checkpoint still points to that run
(`last_run_id` = second run) while the watermark stays at the old timestamp,
and no new cluster-cache batch was persisted.

### 3.2 Calls by stage

From `C:\Users\Frank\.mem0\shared\dream\logs\dream.jsonl`:

| Stage / prompt | First apply | Second apply |
| --- | ---: | ---: |
| 2B transcript verification | 45 | 73 |
| 2B recall verification | 13 | 13 |
| 2B cluster triage | 8 | 18 |
| Stage 3 consolidation | 6 | 9 |
| Stage 4 reflection | 98 | 95 |
| Stage 5 synthesis | 2 | 2 |
| Stage 6 procedure | 15 | 17 |
| Stage 7A categories | 5 | 5 |
| Stage 7B orientation | 1 | 1 |
| Total | 193 | 233 |

Average usage per call:

- Fast tier: 71 calls in run 1, 109 calls in run 2; fast input is about 7.6k to
  9.4k tokens per call.
- Smart tier: 122 calls in run 1, 124 calls in run 2; smart input is about
  29.7k to 30.1k tokens per call.
- Output is about 17k to 20k tokens per logical call on average. That is close
  to the configured `llm_smart.max_tokens` of 16,384 and implies most calls are
  spending their full output allowance or producing substantial hidden output.

### 3.3 Output tokens vs visible structured output

The stored `llm_output` of every proposal with LLM output was summed:

| Run | Visible raw LLM output (chars) | Approx. visible tokens (chars / 4) | Billed output tokens | Billed / visible |
| --- | ---: | ---: | ---: | ---: |
| First apply | 356,596 | ~89,000 | 3,908,300 | ~43.8x |
| Second apply | 364,734 | ~91,000 | 3,971,113 | ~43.6x |

About 98% of billed output tokens are not present in the structured response
stored by the pipeline. They are either hidden reasoning/thinking tokens,
verbose content discarded during tool-call parsing, or provider/gateway usage
accounting that does not reflect the final JSON. A small probe against the local
smart gateway showed a request with `max_tokens=100` returning 1,764 completion
tokens (a long prose preamble plus the tool call), so the current local gateway
is not a reliable hard cap for output length.

### 3.4 Prompt sizes reconstructed from data

To separate prompt bloat from call repetition:

- Stage 4 reflection: rebuilding the exact system prompt, schema, and record
  JSON for the 100 selected clusters of run 2 gives 367,038 characters total
  (average 3,670 per call, maximum 5,963). Even at one token per character this
  is about 0.37M tokens, about 10% of the measured 3.68M smart input.
- Stage 6 procedure: rebuilding the transcript slices for the 17 Stage 6 calls
  of run 2 gives 679,334 slice characters total (average about 40k per call,
  maximum about 71k). At the transcript density measured in patch 005 (1.5 to
  1.9 characters/token), this is roughly 0.36M to 0.45M tokens before records
  and schema.
- Stage 2B transcript: rebuilding the slices for the 73 transcript calls of run
  2 gives 1,874,568 characters total (average 25,679 per call). At 1.8
  characters/token this is roughly 1.04M tokens, which matches the measured
  fast-tier input of 1.02M very closely. Current configuration uses
  `slice_claim_max_chars=24000` and `slice_tail_chars=12000`, four times the
  design defaults of 6,000 and 3,000; patch 006 measured 4.3k to 6.3k input
  tokens per verification at the default slice sizes, and these runs average
  about 14k fast input tokens per transcript call.
- Remaining smart stages (3, 5, 7B) are small by prompt-text reconstruction.
  The measured 3.68M smart input is still roughly 3x to 5x larger than the
  reconstructed prompt text for all smart stages (dominated by Stage 6 slices).
  That gap is a real unknown:
  it could be provider/gateway prompt accounting, hidden gateway context, or
  an unlogged retry path. It cannot be resolved from the current telemetry;
  raw provider usage logging per call is needed.

### 3.5 Repetition across the two runs

- Selected cluster member sets: 51 of 100 are identical between runs; 61 of
  105 memories overlap.
- Deferred clusters: 2,293 then 1,977; 1,923 overlap.
- Stage 4 cluster keys: 49 of 98 first-run keys reappear in the second run.
- Stage 2B targets: 53 of 58 first-run targets reappear in the second run
  (targets 58 and 98 respectively).
- Stage 4 memos: 160 then 156; none of the memo texts is identical because the
  model rewrites them, but they are regenerated for the same underlying
  clusters.
- Stage 6: 15 calls then 17 calls, every one rejected. The original rejection
  reasons are 13/15 and 16/17 `artifact-text-bounds` plus 2/15 and 1/17
  `unverified-procedure`; a later atomic-group pass overwrites the public
  reason with `atomic-group-rejected`.

### 3.6 Clustering and state evidence

Current Qdrant / ledger state:

- 1,125 points; 1,110 active non-Dream points; 546 have no categories and 564
  have categories.
- 633 `memory_state` rows (625 atomic, 8 Dream). Only 8 rows have
  `last_dreamed_hash`, and those are the 8 Dream artifacts; 238 rows have an
  `epistemic_status`.
- Run 2 snapshot: 2,077 clusters total (100 selected, 1,977 deferred). Of
  these, 2,022 are two-member clusters and the largest has 10 members. 831
  unique memories appear in clusters; 633 memories appear in more than one
  cluster; one memory appears in 43 clusters.
- The earliest timestamp of any memory in a deferred cluster is
  `2026-12-13T08:03:49.842702+00:00`, which is exactly why `deferred_min_at`
  and the checkpoint watermark remain at `2026-12-13T08:03:50+00:00`.
- All 100 cluster-cache rows are `PROCESSED`; there are no `CLEAN` rows.
- `dream_runs` token columns (`fast_input_tokens`, `fast_output_tokens`,
  `smart_input_tokens`, `smart_output_tokens`), `fast_model`, and `smart_model`
  are all zero/null for every run. Only `summary_json.token_usage` has totals.

### 3.7 Configuration drift

Design/spec defaults versus the current runtime configuration:

| Setting | Design default | Runtime config | Multiplier |
| --- | ---: | ---: | ---: |
| `max_input_tokens_per_run` | 60,000 | 10,000,000 | 166.7x |
| `max_output_tokens_per_run` | 15,000 | 10,000,000 | 666.7x |
| `max_smart_input_tokens_per_run` | 40,000 | 5,000,000 | 125x |
| `max_clusters_per_run` | 25 | 100 | 4x |
| `max_cluster_size` | 20 | 50 | 2.5x (unused) |
| `max_verifications_per_run` | 40 | 200 | 5x |
| `max_recall_verifications_per_run` | 20 | 100 | 5x |
| `max_wall_seconds` | 600 | 3,600 | 6x |
| `slice_tail_chars` | 3,000 | 12,000 | 4x |
| `slice_claim_max_chars` | 6,000 | 24,000 | 4x |
| `max_mutations_per_run` | 50 | 500 | 10x |
| `max_decay_mutations_per_run` | 500 | 2,000 | 4x |
| `max_label_mutations_per_run` | 200 | 1,000 | 5x |
| `llm_smart.max_tokens` | inherits `llm.max_tokens` (4096 default) | 16,384 | 4x the 4096 default |

The saved `config.json` was changed on 2026-12-28 from a 1,024,000-token
budget, 25-cluster, 3,000/6,000-slice configuration to the current
10,000,000 / 10,000,000 / 5,000,000, 100-cluster, 12,000/24,000-slice
configuration. Patch 008 explicitly says the budgets were raised before a
run that still ended PARTIAL. Raising budgets makes the run finish more work
but does not reduce work per call or repeated work.

## 4. Is the design wrong or the implementation wrong?

### 4.1 What the design got right

- A per-run token budget concept with input, output, and smart-input ceilings.
- Conservative default workload limits and stage-budget shares.
- An explicit warning in patch 004 that the full-corpus verification is a
  one-time roughly 8-13M token cost and that plan mode still spends tokens.
- Transcript window bounds in patch 005 (`slice_claim_max_chars`) and denser
  token estimates for transcript JSON.
- A cluster cache, a deferred-seed watermark, and deterministic proposal IDs.
- The recognition that `max_cluster_size` and an oversized-cluster split are
  needed (both are specified in the architecture document).

So the initial design did not ignore running cost. It estimated it for the
knowledge it had at the time.

### 4.2 Design assumptions that are wrong or incomplete

1. **"Repeats are free" is false.** The architecture says re-reading an
   already-processed seed is harmless because "the cluster cache and
   deterministic proposal ids make repeats free." Deterministic proposal IDs
   deduplicate storage; they do not avoid LLM calls. The only cache skip is
   `CLEAN`, and every selected cluster can become `PROCESSED` again from
   label-only patches.
2. **The cache key and cache status do not describe what actually affects
   Stage 2B-7B.** The key contains `memory_id:hash:dream_state:encounter_count`
   and pipeline/model/instructions/threshold versions. It omits
   `categories`, `epistemic_status`, `tags`, and other fields that Stage 2B and
   7A update. A cluster receives `PROCESSED` when any applied proposal touches
   a member; the next run has the same key because those fields are not in
   the key, and `PROCESSED` is not skipped.
3. **Stage 4 memos are intentionally ephemeral in the design.** They are stored
   only as proposals and feed Stages 5, 6, and 7B for that run. That is fine
   only if the run selection is truly incremental. With the current cluster
   backlog and cache behavior, it means every run recomputes the same memos
   and their downstream synthesis/procedure work. Conversely, a cluster marked
   `CLEAN` after producing only validated MEMO proposals would be skipped
   next run, silently dropping those memos because there is no durable memo
   store.
4. **The budget model controls prompts, not the model's billed output.** The
   pre-call gate estimates input characters / 4 (or / 1.6 for transcripts)
   and checks a single output total at 90%. It does not set a per-prompt
   output cap; one call may consume the global 16,384-token output ceiling.
   It also assumes the provider honors `max_tokens` and that final structured
   output length represents billed output. Reasoning/thinking tokens and
   gateway output behavior break that assumption.
5. **The watermark rule does not account for queue-drain feasibility.**
   `min(run_started_at, deferred_min_at)` is safe only if deferred work can be
   drained. With thousands of deferred clusters and 100 selected per run
   (newest-first), the oldest deferred member pins the watermark forever. The
   design did not compare cluster-production rate with processing rate.
6. **The specified size guards are not enforced in the implementation.**
   `max_cluster_size` has no runtime consumer (the current docs already flag
   this). The design's "split clusters over 8,000 estimated tokens" rule also
   has no implementation. On a 5,000-memory corpus, a dense tight cluster can
   grow without bound and multiply per-call input cost.
7. **There is no hard cost ceiling or configuration safety bound.** Validation
   accepts 10M/10M/5M budgets, 100 clusters, 16,384 output tokens, and 3,600 s
   with no warning. The operator reasonably raised budgets to get runs to
   finish, which hid the underlying inefficiency.
8. **Stage 6's length contract is inconsistent across prompt, schema, and
   validator.** The prompt does not state a total procedure character limit;
   `ProcedureProposal` has no total length bound; `validator._schema_error`
   rejects any artifact text outside 15..1600 characters. The model writes
   2.9k to 9.3k characters and every procedure is rejected.

### 4.3 Implementation defects and deviations (ranked by cost impact)

#### A. Thematic clustering never unions, creating an O(n^2) pair explosion

`collector._cluster` (collector.py around lines 497-523) unions tight edges,
then loops over theme edges. For each qualifying pair in different sessions it
appends a two-member cluster:

```python
if left_session != right_session:
    clusters.append(sorted([left, right]))
```

It never calls `union(left, right)` for the theme edge and never checks that a
component spans at least two sessions, unlike the architecture's "Thematic
clusters: union-find over pairs ... Only components that span at least 2
distinct sessions are kept." Consequently a group of k topically related
memories produces up to k*(k-1)/2 overlapping pair clusters instead of one
component. On this PC this yields 2,077 clusters (2,022 of size 2) for 831
clustered memories; 633 memories appear in more than one cluster, up to 43
times. This is the main structural amplifier: it creates the 1,977 deferred
clusters, pins the watermark, and makes the same memory reappear in many
different clusters across runs.

At 5,000 memories the same threshold rule can produce an order-of-magnitude
larger number of pair clusters (a rough quadratic scaling from ~2,000 gives
tens of thousands), while only 100 are processed per run. This is the biggest
affordability risk on the work PC.

#### B. `last_dreamed_hash` is never updated for atomic memories

The collector adds a verification candidate when a memory has no state, no
`epistemic_status`, or a `last_dreamed_hash` different from the payload hash
(collector.py line 697). The intent is that once a memory is verified, its
hash is recorded and it is not re-verified unless its text changes.

`commit_core._state_values` (commit_core.py lines 258-279) sets:

```python
"last_dreamed_hash": payload.get("hash", current.get("last_dreamed_hash")),
```

For a `QDRANT_PATCH`, `_prepare_one` passes only the patch `fields` (for
example `{"epistemic_status": "unverifiable"}`) as `payload`; those fields do
not contain `hash`, so the value stays `None`. For `LEDGER_ONLY`, the same
applies. Only Dream inserts pass a full payload with a hash.

Observed result: only 8 of 633 `memory_state` rows have a non-null
`last_dreamed_hash`, all Dream artifacts. 53 of 58 first-run Stage 2B targets
are selected again in the second run, and one memory changed from
`transcript_verified` in run 1 to `unverifiable` in run 2 because it was
re-evaluated with a nondeterministic answer. Stage 2B transcript calls rose
from 45 to 73 and fast input rose from 0.54M to 1.02M.

Fix: in `_prepare_one`, set the state hash from the actual retrieved target
payload (`current.get("hash")`) for patches and ledger-only operations, and
record `last_dream_run_id` (currently also never set for atomic rows). Add a
regression test that applies a transcript verdict, runs collection again, and
asserts the memory is absent from the verification queue.

#### C. Cluster cache does not skip unchanged evaluated clusters

`collector.collect` skips a cluster only when `snapshot.cluster_cache[key] ==
"CLEAN"` (collector.py line 776). `runctl._cache_statuses` (runctl.py lines
334-355) marks a cluster `PROCESSED` if any applied proposal has an explicit
cluster key or touches a member ID, and `CLEAN` otherwise. Stage 2B label
patches (epistemic status) and Stage 7A category patches are applied proposals
with target IDs; `_proposal_cluster_keys` matches target IDs to every cluster
containing that member. In both inspected runs, every one of the 100 evaluated
clusters was touched by at least one such applied label/verification proposal,
so all 100 cache rows are `PROCESSED`.

The cache key is computed over member `memory_id:hash:dream_state:encounter_count`
plus versions/thresholds/instructions; it does not include `categories`,
`epistemic_status`, or `tags`. Thus the key is unchanged after a label patch,
but the status is `PROCESSED`, so the next run does not skip it. Observed:
51 of 100 selected cluster member sets are identical between runs, 49 of 98
Stage 4 cluster keys repeat, and Stage 4 still runs about 95 calls in each
run.

Two related defects:

- If a run has no operations at all, the `else` branch in `runctl.run`
  computes `_cache_statuses(snapshot, proposals)` with no applied-ID filter;
  any validated proposal (including ephemeral `MEMO` proposals) makes the
  cluster `PROCESSED`. If a cluster produced only MEMO proposals and no
  operations, it is marked `CLEAN`; the next run skips it and its memos are
  lost because there is no durable memo store.
- A `PARTIAL` run persists no cache rows at all (runctl.py around lines
  494-517), so work completed during a long partial run is redone next time.
  This matters because the current runs frequently end `PARTIAL` on a late
  provider error.

Fix direction:

- Make the cache key cover every field that can change any downstream output
  (include `categories`, `epistemic_status`, `tags`, maybe `last_dreamed_hash`
  and `last_dream_run_id`), or better, cache per stage/prompt key and store
  the output.
- Skip any cluster whose exact key was already evaluated, whether the status
  was `CLEAN` or `PROCESSED`; if an applied proposal changed an input, the
  next key differs and the cluster naturally re-runs.
- Do not let label-only patches (categories/epistemic status) mark a cluster
  `PROCESSED` for cluster-stage caching unless those fields are part of the
  key.
- Persist cache entries per cluster as they complete, including on a
  PARTIAL run, with an explicit status/fingerprint, rather than only after a
  whole-run COMPLETED.
- Persist Stage 4 memos durably (or include a memo hash in the cache) so that
  skipping a cluster cannot drop reflection output.

Expected effect: remove about half of the repeated Stage 4 calls immediately
on this PC; after fixing clustering, nearly all repeated cluster calls should
disappear when no inputs changed.

#### D. Stage 4 memos regenerate; Stage 6 procedures are 100% rejected

Stage 4 `_reflection` (runtime.py around lines 975-997) calls the smart model
once per selected cluster and stores each returned memo as a proposal with
`action_type="MEMO"`. Memos are not written to Qdrant or a durable table.
Stages 5, 6, and 7B consume `run.memos` in the same run. Because selected
clusters repeat, 160/156 memos are regenerated for every run, and 2 synthesis
calls plus 15-17 procedure calls run again downstream.

Stage 6 `_procedures` (runtime.py around lines 1063-1115) generates a
`ProcedureProposal` for every trap/recurring_problem memo, including transcript
slices of up to three parents. All 15/17 calls in the two runs produced text
between 2,883 and 9,346 characters. `validator._schema_error` rejects
`_ARTIFACT_ACTIONS` text outside 15..1600 characters as `artifact-text-bounds`
(validator.py lines 120-122), while the prompt asks for detailed steps and
exact commands and neither `ProcedureProposal` nor the prompt states a total
length limit. The result is 32/32 procedures rejected after paying for very
large prompts (about 679k slice characters in run 2) and large outputs (about
215k characters of rejected procedures across the two runs).

Fix direction:

- Align the contract: add a total-length bound to the procedure schema and
  prompt (or raise the validator bound intentionally), trim/truncate proposal
  text deterministically when possible, and add tests that a normal procedure
  passes.
- Do not run Stage 6 on regenerated memos; run it only when a durable memo is
  new/changed, and cap procedure calls per run.
- Reduce per-parent slice sizes for Stage 6 rather than sending up to three
  24,000+12,000-character slices per call.

#### E. Deferred clusters pin the watermark and starve older work

The cluster selection sorts all clusters by newest member timestamp and takes
the first `max_clusters_per_run`. Every remaining cluster's member timestamps
are scanned and the minimum is stored in `deferred_min_at` (collector.py lines
535-544). With 1,977 deferred pair clusters (and 2,293 in run 1), the oldest
memory in the corpus is always inside some deferred cluster, so
`deferred_min_at` stays at 2026-12-13. The checkpoint is then
`min(run_started_at, deferred_min_at)`, which pins it permanently.

Consequences:

- Every memory created/updated after the watermark remains a seed forever.
- The verification queue repeatedly starts with the newest memories and
  removes members of deferred clusters, so it cycles over a small subset
  instead of progressing through the backlog.
- No amount of reducing `max_clusters_per_run` or running nightly will drain a
  backlog that grows or stays large; the watermark cannot advance.

Fix direction: separate work queues from checkpoint watermarks. Maintain
per-stage durable cursors/queues with explicit states (pending, evaluated,
deferred, failed), process deferred clusters oldest-first or at least with a
dedicated cursor, and do not derive the seed watermark from arbitrary deferred
cluster membership. If deferred seeds must hold a watermark, only seeds
actually skipped for that reason (verification/recall) should affect it, not
every member of a deferred pair cluster.

#### F. Output, budget, and telemetry accounting gaps

- `TokenBudget.allow` checks `used["output"] > limit * 0.9` before a call, but
  does not estimate or cap the next call's output. With `llm_smart.max_tokens =
  16384` and a 10M output budget, the gate never binds until roughly 9M output
  tokens have already been spent. In both runs output was ~3.9M and the gate
  never fired.
- `StructuredLLM.call` passes `endpoint.max_tokens` for every prompt; no stage
  or prompt passes a smaller `max_output_tokens`. All 233 calls request up to
  16,384 output tokens.
- When a structured-output validation attempt fails, the code releases the
  reservation with `success=False`, which subtracts the estimate and never
  charges the actual tokens the failed attempt consumed. So the reported
  `token_usage` undercounts retries rather than overcounting them.
- Provider usage is only stored in `summary_json.token_usage`. `dream_runs`
  token columns and model columns are never updated; `TokenBudget.stage_used`
  and `TokenBudget.prompt_used` are calculated but not returned by `execute`
  or stored in the summary. This makes it impossible to know which stage or
  prompt caused the input/output spend without a controlled replay.
- The measured 3.68M smart input is about 4x-5x larger than the reconstructed
  prompt text for all smart stages. That may be provider/gateway overhead or a
  gateway accounting issue; raw per-request usage logging is required before
  blaming any one stage.
- The local smart gateway probe showed `max_tokens` was not enforced, and the
  config has `reasoning: false` while the gateway/model still emitted long
  prose/reasoning. `reasoning: false` is a request preference, not a guarantee
  of non-reasoning behavior.

Fix direction: see Section 6.2 (per-prompt output caps, provider compliance
checks, raw usage logging, persisting all token/model/stage counters, charging
failed attempts, and a hard dollar/token ceiling).

#### G. Configuration drift and absent guardrails

The current config is 125x to 667x the design token budgets and 4x the slice
sizes, and permits 100 clusters and 200 verifications per run. This was an
operator response to repeated token-budget PARTIALs, not a design default.
Validation has no upper bound or "expensive configuration" warning, and there
is no operator-visible estimated cost or dollar cap. Patch 008 documents that
budgets were raised to 10M / 10M / 5M before a run that still ended PARTIAL
from a duplicate insert.

#### H. Secondary costs (not the main driver, but worth fixing)

- Stage 7A categories: 546 of 1,110 active atomic points have no categories.
  The code processes at most 100 per run in batches of 20, so there is a 5-6
  run backlog. Five fast calls per run and about 16k estimated input tokens per
  run are small compared with the main issues, but the backlog and repeated
  7A candidate scans should be measured after fixes.
- Stage 7B orientation is one call per run with about 31 candidate memories
  and roughly 4.7k estimated input tokens; minor.
- Stage 2B recall verification is 13 calls/run; secondary but included in the
  same `max_verifications_per_run`/slice-size analysis.

## 5. Cost model and why the work PC is at risk

Write the cost per run approximately as:

```text
tokens_run = calls_run * (input_tokens_per_call + output_tokens_per_call)
```

The current system multiplies three independent factors:

1. **Call count**: 193-233 logical calls per run, with ~50-100 Stage 4 calls
   and 66-104 Stage 2B calls. Roughly half of the cluster work repeats on
   unchanged inputs.
2. **Output per call**: average ~17-20k billed output tokens per logical call,
   versus ~400 tokens of final structured JSON. The visible/billed gap is ~43x.
3. **Token limits and slice sizes**: 10M input / 10M output caps let the run
   continue for 21-33 minutes; 4x slice sizes multiply verification and
   procedure prompts; no per-call output cap.

The local gateway's actual billing behavior is part of factor 2. On the work
PC (which the design notes used real Bedrock calls with Haiku 5.5 fast and
Sonnet 5.6 smart), the per-call baseline measured in patch 006 was more
reasonable (transcript verification 4.3k-6.3k input tokens at default slices;
Sonnet reflection about 1.7k tokens per call). Do not assume the local
gateway's 43x output and 5x input ratios transfer to Bedrock; measure the
work PC's real provider usage after applying the code fixes and configuration
rollback. Either way, the call multiplication and missing caps are real.

Scaling projection for 5,000+ memories with the current code:

- Theme-pair cluster count grows roughly quadratically with density; from
  ~2,000 pairs at 1,100 memories, 5,000 memories could produce tens of
  thousands of pairs.
- Only 100 clusters are selected per run, newest-first; the deferred backlog
  and watermark pinning mean each run re-evaluates the newest 100 while older
  work never drains.
- Tight clusters are unbounded because `max_cluster_size` and the 8,000-token
  split are unused; a larger tight cluster increases prompt size linearly or
  worse per call.
- With Sonnet 5.6 ($2/$10) at the current run shape, 4.7M input + 4.0M output
  is about $49 per run, roughly $1,470 per month if run nightly. At GPT-6 Luna
  or Claude Haiku 5.5 prices ($0.10/$0.50) it is about $2.46 per run, roughly
  $74 per month, but the pipeline still would not converge. Fixing repetition
  and output caps is the difference between affordable and unaffordable.

## 6. How to fix token usage

### 6.1 Immediate safe stopgap (configuration and operations only)

Before any code change, the operator can stop the bleeding without touching
the ledger or Qdrant:

1. Disable the scheduled apply trigger and run only controlled plan or staged
   runs until fixes land. A smaller budget on broken logic produces repeated
   PARTIAL runs and no progress.
2. Reset the Dream workload settings toward design defaults or the patch 004
   guidance, for example:

```text
max_input_tokens_per_run = 250000
max_smart_input_tokens_per_run = 100000
max_output_tokens_per_run = 40000
max_clusters_per_run = 25
max_verifications_per_run = 40
max_recall_verifications_per_run = 20
max_wall_seconds = 600
slice_tail_chars = 3000
slice_claim_max_chars = 6000
max_mutations_per_run = 50
max_decay_mutations_per_run = 500
max_label_mutations_per_run = 200
max_cluster_size = 20   # documented as unused today; see code fix
```

If the goal is strictly bounded spend for a diagnostic run, use 60,000 /
40,000 / 15,000 (the design defaults) and `--limit-clusters 5` or `--stages`
for isolation. Do not raise these again to "make a run finish" until the
repetition and Stage 6 bugs are fixed.
3. Reduce per-call output pressure at the provider, not just the run total:
   set `llm_smart.max_tokens` to a sane structured-output size (for example
   1500-2500) and test with a provider/model that actually honors it. On the
   current local gateway `max_tokens` is not enforced, so also switch away
   from `deepseek-v4-flash` for Dream or verify the gateway behavior first.
4. Keep `mode = plan` (or `--no-llm` for deterministic checks) during
   investigation; remember that plan mode still calls the LLM and still
   spends tokens, so use small limits and a single stage for measurement.
5. Take the normal ledger backup; do not hand-edit `dream_checkpoints`.

This stopgap reduces dollars per run, but it does not solve correctness or
backlog progression. It is a safety belt, not the fix.

### 6.2 P0/P1 code fixes (required for real progress)

Suggested order and acceptance criteria:

1. **Fix thematic clustering (highest structural impact).**
   - Union theme edges in the same disjoint-set structure and emit each
     connected component only when it spans at least two distinct sessions.
   - Enforce `max_cluster_size`: split oversized components greedily as the
     architecture specifies, and add the specified >8,000 estimated token
     split before Stage 4/Stage 3 calls.
   - Add tests: a dense k-node component yields one cluster, not k*(k-1)/2
     pairs; no cluster exceeds `max_cluster_size`; no prompt exceeds the
     intended token cap.
   - Acceptance on this PC: total clusters should drop by one to two orders of
     magnitude; deferred cluster count and `deferred_min_at` should stop
     pinning at the oldest memory.

2. **Fix `last_dreamed_hash` and `last_dream_run_id` persistence.**
   - In `_prepare_one` for QDRANT_PATCH and LEDGER_ONLY, pass the actual
     retrieved target payload hash (not just patch fields) into
     `_state_values`, and set `last_dream_run_id`.
   - Add a test that applies a VERIFIED/UNVERIFIABLE verdict, runs Stage 1
     collection again with unchanged text, and asserts the target is not in
     the verification queue.
   - Acceptance: Stage 2B targets do not repeat across runs unless the memory
     hash or status genuinely changed; 2B transcript calls fall to the count
     of new/changed memories.

3. **Fix cluster caching and add durable memo storage.**
   - Include all state fields that affect any downstream stage in the cache
     key, or split cache entries per stage/prompt key.
   - Skip a cluster whenever its exact key has already been evaluated,
     regardless of `CLEAN`/`PROCESSED`; only re-run when the key changes.
   - Do not let 7A category or 2B epistemic label patches count as
     `PROCESSED` for cluster-stage caching unless those fields are in the key.
   - Persist cache entries per cluster even when the overall run ends
     PARTIAL, and do not let validated-only MEMO proposals mark a cluster
     CLEAN without durable output.
   - Persist Stage 4 memos durably (keyed by cluster key + prompt/model
     version) or include a memo content hash in the cluster cache so skipped
     clusters do not lose their memos.
   - Tests: an unchanged cluster makes zero LLM calls on the second run; a
     changed member hash/category causes exactly one re-run; a MEMO-only
     cluster is not dropped.
   - Acceptance: a second run with no new memories should make only the
     orientation call (or zero calls if orientation is disabled/unchanged),
     not ~200 calls.

4. **Fix watermark and queue progression.**
   - Stop deriving `deferred_min_at` from every member of every deferred
     cluster. Use durable per-stage work queues/cursors (pending -> evaluated
     / deferred / failed) and advance the checkpoint from actual completed
     seeds.
   - Process deferred work oldest-first (FIFO), or at least track an explicit
     oldest-deferred cursor, so the newest 100 clusters do not starve the
     backlog forever.
   - Tests: create a deferred backlog older than the watermark and verify the
     watermark advances after one run when deferred work is not a skipped seed;
     verify new memories are processed even when older deferred work exists.

5. **Fix Stage 6 contract and gating.**
   - Add a total character limit to `ProcedureProposal`/prompt schema and
     align `validator._schema_error` (either enforce 1600 in the prompt/schema
     or intentionally raise the validator bound and document it).
   - Only generate procedures for new/changed durable memos; cap procedure
     calls per run; reduce Stage 6 slice sizes.
   - Tests: a valid procedure produced by the prompt passes validation; a
     2k-character procedure is accepted or truncated deterministically, not
     rejected as an opaque atomic-group failure; repeated unchanged memos make
     zero procedure calls.
   - Acceptance: eliminate the current 15-17 wasted calls/run and the ~215k
     characters of rejected output.

6. **Add per-call output caps and verify provider compliance.**
   - Define per-prompt output limits, pass `max_output_tokens` into every
     `run.call` -> `StructuredLLM.call`, and enforce a post-call check. A
     starting table (tune with eval):
     - `2B.transcript`, `2B.recall`, `2B.triage`: 300-600 output tokens
     - `7A.categories`: 500-800 output tokens per batch
     - `4.reflect`: 1000-1500 output tokens per cluster
     - `5.synthesis`: 600-900 output tokens
     - `6.procedure`: 800-1600 output tokens
     - `7B.orientation`: 800-1200 output tokens
   - Treat a provider that cannot honor `max_tokens`/thinking caps as
     incompatible for Dream. For Anthropic/OpenAI models, set explicit effort
     / thinking settings (see Section 7) and test that returned completion
     tokens stay near the cap.
   - Add a test where a fake provider returns usage above the per-call cap and
     confirm the next call is blocked and the run records a clear metric.

7. **Repair token accounting and observability.**
   - Charge failed/retried attempts with actual provider usage or at least log
     their usage separately; do not hide them behind a rolled-back reservation.
   - Return and persist `stage_used`, `prompt_used`, call count by stage,
     retry/fallback count, cache hits/misses, deferred reason counts, and raw
     provider usage per call (input, output, cached, reasoning if reported).
   - Populate `dream_runs.fast_input_tokens`, `fast_output_tokens`,
     `smart_input_tokens`, `smart_output_tokens`, `fast_model`, `smart_model`
     (currently zero/null).
   - Log actual per-request prompt character count, estimated tokens, provider
     prompt tokens, and completion tokens so the 4x-5x smart input gap can be
     attributed.
   - Acceptance: after one run, the operator can see exact token/dollar cost
     by stage and prompt, and confirm that estimate vs actual discrepancy is
     understood.

8. **Restore configuration guardrails.**
   - Add validation upper bounds or explicit warnings for extreme Dream
     budgets (for example, reject or warn if input/output budgets exceed 100x
     design defaults unless `--allow-expensive` is set).
   - Add an optional per-run dollar cap or estimated-cost printout using
     configured prices; include `stage_budget_share` totals and model names in
     the status/report surface.
   - Keep the default `llm_smart` and fast models explicitly recorded in the
     run row.

### 6.3 Longer-term architecture and industry practice

The industry pattern for memory consolidation/"dreaming" is not "re-read the
whole collection with a big model every night." Common practices observed in
current systems and provider docs:

1. **Incremental, event-driven consolidation instead of periodic full scans.**
   - Letta documents "dreaming" as background subagents reviewing recent
     conversations, triggered after a number of completed agent steps or
     context compaction, and using a review-before-apply option. It does not
     describe rescanning all memory on a fixed nightly schedule.
   - Zep/Graphiti describes incremental graph construction where new data
     integrates without batch recomputation, with validity windows and
     provenance; facts are updated/invalidated rather than recomputed from
     scratch.
   - Mem0's newer algorithm emphasizes single-pass ADD-only extraction with
     entity linking and multi-signal retrieval; the default model in its
     README is GPT-6 Luna, and it explicitly markets token efficiency.
   - Letta's "sleep-time compute" paper (arXiv:2504.13171) shows offline
     precomputation can reduce test-time compute by about 5x on stateful
     reasoning tasks and amortize cost across related queries (about 2.5x
     lower average cost per query), but its benefit depends on query
     predictability and reuse. The lesson is to precompute incremental,
     reusable summaries, not to run an unconstrained nightly sweep.

2. **Layered caching.**
   - Content-addressed cache of LLM results keyed by hash of exact prompt
     (system + schema + model + instructions + input records). If any input
     changes, the key changes; if nothing changes, zero calls.
   - Durable derived artifacts (memos, synthesis, procedures) with source
     lineage so they are not regenerated each run.
   - Provider prompt caching for the fixed system prompt + tool schema prefix:
     Anthropic prompt cache reads cost 10% of base input (Claude Haiku 5.5:
     $0.01/MTok up to 100k), OpenAI prompt caching discounts cached input up
     to 95% (GPT-6 Luna cached input $0.01/MTok). This helps fixed-prefix
     overhead but not the unique memory/transcript payload.
   - Batch APIs for overnight work: 50% discount on both Anthropic and OpenAI
     (for example GPT-6 Luna and Claude Haiku 5.5), with completion windows
     measured in hours; a nightly Dream job is a good fit if it is not
     interactive.

3. **Model cascade and effort control.**
   - Deterministic filters first (hash/embedding/entity duplicate checks,
     length/rule checks, already-verified status), then a small/fast model for
     routine classification and extraction, then a smarter model only for
     low-confidence conflicts, high-value synthesis, or escalation.
   - Explicit reasoning/effort control: GPT-6 Luna supports reasoning effort
     `none`/`low`/`medium`/`high`/`xhigh`/`max`; Claude Haiku 5.5 supports
     adaptive thinking with `output_config.effort`. Set the lowest effort
     that passes a task-specific eval; do not pay for maximum-effort thinking
     on classification tasks.
   - Keep a hard per-run token/dollar cap and stage shares; fail closed rather
     than silently scaling budgets.

4. **Batching with measured tradeoffs.**
   - Stage 7A already batches 20 memories per call; batching reduces fixed
     schema overhead and call count. Batch only when the model stays accurate
     and output stays bounded; a larger prompt can increase output and latency.

5. **Observability as a cost control.**
   - Persist per-stage/per-prompt tokens, calls, retries, cache hits, and
     deferred counts; report cost per run and per memory changed. Without
     this, budget increases are flying blind.

Pitfalls to avoid (all observed here or in provider docs):

- cache keys that omit mutated state;
- "PROCESSED" statuses that re-run while "CLEAN" skips lose transient output;
- watermarks pinned by a queue that can never drain;
- providers/gateways that ignore `max_tokens` or bill reasoning tokens as
  output;
- retries that are not charged to the budget;
- assumptions that input-token price is the whole cost when output dominates;
- silent config drift from 60k to 10M tokens with no guardrail.

## 7. Cheap model options: Claude Haiku 5.5 vs GPT-6 Luna

### 7.1 Naming and availability (as of 2026-12-29)

The current official names are **Claude Haiku 5.5** and **GPT-6 Luna**. The
local gateway on port 3030 listed an older `gpt-5.6-luna` alias and
`deepseek-v4-flash`; it did not list Claude Haiku 5.5. Do not confuse the
older local alias with the current GPT-6 Luna API model.

Official sources:

- Anthropic models overview (Claude Haiku 5.5 released 2026-10-07):
  https://platform.claude.com/docs/en/models/overview
  and https://platform.claude.com/docs/en/models/haiku-5-5/overview
- OpenAI models:
  https://developers.openai.com/api/docs/models
  and https://developers.openai.com/api/docs/models/gpt-6-luna
- Anthropic announcement:
  https://www.anthropic.com/claude-haiku-5-5
- Artificial Analysis:
  https://artificialanalysis.ai/models/claude-haiku-5-5 and
  https://artificialanalysis.ai/models/gpt-6-luna

### 7.2 Specifications and pricing

| Item | Claude Haiku 5.5 | GPT-6 Luna |
| --- | --- | --- |
| Positioning | High-volume, latency-sensitive classification, extraction, routing | Most efficient model for focused, high-volume tasks |
| Context window | 1M tokens | 1.05M tokens |
| Max output | 128K tokens (300K batch beta) | 128K tokens |
| Input price | $0.10/MTok up to 100k prompt; $0.50/MTok over 100k | $0.10/MTok |
| Output price | $0.50/MTok up to 100k; $2.50/MTok over 100k | $0.50/MTok |
| Prompt cache read | $0.01/MTok (up to 100k) / $0.05 over 100k | $0.01/MTok (cached input) |
| Prompt cache write | $0.125/MTok / $0.625 over 100k | $0.125/MTok |
| Batch API | 50% discount | 50% discount |
| Reasoning / effort | Adaptive thinking on by default; `output_config.effort`, default medium; can disable thinking at high effort or below | `reasoning.effort`: none, low, medium (default), high, xhigh, max; Chat Completions function calling only with `reasoning_effort=none` |
| Structured output / tools | Tool use; Messages API; structured responses via tool calls and JSON outputs | Structured outputs, function calling, tools |
| Tokenizer note | New tokenizer; same text is about 30% more tokens than Haiku 4.5 | Standard GPT-6 family tokenizer |
| Platform IDs | `claude-haiku-5-5`; Bedrock `anthropic.claude-haiku-5-5` / `global.anthropic.claude-haiku-5-5` | `gpt-6-luna` |

For comparison, Claude Sonnet 5.6 and GPT-6.2 Sol are both $2 input / $10
output per MTok; GPT-6.3 Astra and Claude Fable 5.2 are at the high end
($8/$40 per MTok).

### 7.3 Public capability benchmarks

Anthropic's Haiku 5.5 announcement (2026-10-07) reports:

| Benchmark | Claude Haiku 5.5 | GPT-6 Luna | Claude Sonnet 5.5 (reference) |
| --- | ---: | ---: | ---: |
| GDPval-AA v2.1 (knowledge work) | 1620 | 1437 | 1840 |
| AA-Briefcase v1.1 | 1578 | 1336 | 1824 |
| OSWorld 2.1 offline subset | 72.4% | 48.9% | 83.9% |
| Humanity's Last Exam (no tools / with tools) | 45.9% / 57.4% | not listed | 56.9% / 64.5% |
| Terminal-Bench 4.0 | 39.2% | 16.4% | 70.6% |
| FrontierCode 1.1 (Main) | 46.4% | 42.4% | 52.1% |
| Chartography (no tools) | 46.4% | 29.1% | 61.6% |

These are vendor-reported benchmarks, not independent Dream evaluations, but
they consistently put Haiku 5.5 ahead of GPT-6 Luna on general reasoning and
agentic tasks while GPT-6 Luna is cheaper per task.

Artificial Analysis (AA Intelligence Index v5.1.1, both evaluated at Max
effort as shown on their pages):

| Metric | Claude Haiku 5.5 (Max) | GPT-6 Luna (Max) |
| --- | ---: | ---: |
| AA Intelligence Index | 34 | 24 |
| Input tokens per AA task | 27.9M | 12.5M |
| Output tokens per AA task | 281k | 89.6k |
| Cost per AA task | $2.28 | $0.27 |
| Time per AA task | 18.3 min | 10.8 min |

Interpretation: Haiku 5.5 is stronger on capability, but is much more verbose
and expensive per task at maximum effort. GPT-6 Luna is less capable overall
but more concise and roughly 8x cheaper per AA task at max effort. Both have
the same list price, so verbosity/effort control matters more than list price
for our output-heavy pipeline.

### 7.4 Fit for Dream's "smart" needs

Dream smart-tier tasks are:

- classification/triage of 2-10 short memory records;
- duplicate/contradiction/temporal-supersession detection;
- <=600-character reflection memos;
- bounded synthesis notes and, currently mostly rejected, procedures;
- strict JSON/tool schema with exact citations and evidence quotes.

There is no public benchmark for this pipeline. Based on positioning and
proxies:

- Claude Haiku 5.5 is positioned directly at classification/extraction/routing
  and scores substantially higher on Anthropic's benchmark table. It is the
  safer first choice for contradiction/temporal reasoning and grounding-heavy
  tasks, but adaptive thinking is on by default and it is verbose at high
  effort; it must be used at low effort/thinking disabled with strict output
  caps.
- GPT-6 Luna is positioned for focused high-volume extraction and triage and
  is much more concise/cheaper per task at max effort. It is the safer choice
  if output tokens/verbosity are the dominant cost and quality remains
  acceptable on our own eval. Note the API constraint: Chat Completions
  function calling only works with `reasoning_effort=none`; otherwise the
  Responses API is required.
- Sonnet 5.6 / GPT-6.2 Sol are 20x the token price of these models. Do not use
  them for all 100 clusters at the current 8M-token run shape ($49/run). If
  quality demands it, reserve a smarter model for Stage 2C low-confidence
  re-asks or final conflict resolution only.

Compatibility work needed in `dream/llm.py` before testing either model:

- Claude Haiku 5.5 rejects `temperature`, `top_p`, and `top_k`; the current
  non-reasoning path sends temperature when configured. Its thinking is
  adaptive by default; a small `max_tokens` can be consumed by thinking before
  any answer, so set `output_config.effort` low/medium, optionally disable
  thinking, and verify tool-call output length.
- GPT-6 Luna requires `reasoning_effort=none` for Chat Completions function
  calls (or use the Responses API, which this adapter does not currently
  implement). Add explicit effort configuration rather than leaving the
  default medium.
- Both providers support prompt caching and batch APIs; if Dream moves to
  direct APIs, batching the nightly job can cut cost 50%, and prompt caching
  can cut the fixed system+schema prefix cost by 90%, though most tokens here
  are unique memory/transcript content.

### 7.5 Cost at current and post-fix volumes

Using the second run (4.70M input + 3.97M output) at list prices:

| Model tier | Input cost | Output cost | Total per run | 30 nightly runs |
| --- | ---: | ---: | ---: | ---: |
| GPT-6 Luna / Claude Haiku 5.5 ($0.10/$0.50) | $0.47 | $1.99 | ~$2.46 | ~$74 |
| GPT-6.1 Terra ($1/$5) | $4.70 | $19.86 | ~$24.56 | ~$737 |
| Sonnet 5.6 / GPT-6.2 Sol ($2/$10) | $9.40 | $39.71 | ~$49.11 | ~$1,473 |
| GPT-6.3 Astra / Fable 5.2 ($8/$40) | $37.61 | $158.84 | ~$196.45 | ~$5,894 |

Notes:

- Haiku 5.5's new tokenizer produces ~30% more tokens for the same text; the
  input estimate above could be ~30% higher on Haiku (roughly $0.60 instead of
  $0.47), which is still small compared with output.
- Haiku's >100k prompt surcharge does not apply to individual Dream calls in
  this run (each prompt is far below 100k), but would apply if you ever send a
  single giant corpus prompt.
- After the fixes in Section 6.2, a realistic target is under ~0.5M-1.0M input
  and ~0.1M-0.2M output per incremental run. At Haiku 5.5 / GPT-6 Luna prices
  that is roughly $0.10-$0.25/run; at Sonnet 5.6 prices it is still roughly
  $1.5-$4/run. Repeat work, not the model list price, is the biggest lever.
- At 5,000+ memories, the current non-incremental design repeats the same
  per-run work; after fixing clustering/caching/watermark, cost should scale
  with changed memories, not corpus size. The design's one-time full-pass
  verification estimate (8-13M tokens for 5,407 memories) is roughly $1-$7 at
  Haiku/Luna prices if output is controlled; with the current 43x output
  behavior it could be hundreds of dollars.

### 7.6 Recommended task-specific evaluation before switching

Public benchmarks do not answer whether a model can satisfy Dream's schemas,
citation rules, and evidence checks. Run a bounded evaluation using existing
ledger proposals as the reference set:

- Sample 30 Stage 4 clusters, 30 Stage 2B transcript cases, 10 Stage 3
  triage/consolidation cases, 10 Stage 7A batches, 10 Stage 6 procedure cases,
  and 10 Stage 2C low-confidence conflicts (~100 calls per model).
- Run each candidate with effort set low/medium (Haiku 5.5: effort low,
  thinking disabled; GPT-6 Luna: reasoning_effort none or low), temperature
  omitted, strict tool schema, and per-call max output caps.
- Measure: schema validation pass rate, exact quote/grounding rate,
  supporting-ID validity, agreement with reference finding types, memo
  groundedness (human spot check), procedure length/validation pass rate,
  provider input/output/reasoning tokens per call, cost per run, latency, and
  retry rate.
- Acceptance gate: no hallucinated IDs/quotes, quality on the sampled cases at
  least comparable to the current smart model, every call within output caps,
  and cost per run below the target. Estimated eval cost at $0.10/$0.50 is
  roughly $0.10-$0.60 per model for 100 calls (plus human review time).

Recommendation: fix the pipeline issues first. Then set Haiku 5.5 as the
default smart tier only if it meets the task eval; otherwise use GPT-6 Luna at
low/no reasoning effort for the volume work, with a smarter model reserved for
rare escalations. On the work PC, measure real provider usage (Bedrock
Haiku/Sonnet) before and after the fix; do not extrapolate the local
gateway's inflated usage counts directly.

## 8. Recommended order of work

1. Stop the scheduled apply and reset Dream workload/token settings to safe
   values (Section 6.1). Do not edit the ledger checkpoint.
2. Add raw per-call usage logging and persist existing token/model/stage
   counters so the next controlled run is measurable.
3. Fix thematic clustering (union + `max_cluster_size` + 8,000-token split).
4. Fix `last_dreamed_hash`/`last_dream_run_id` updates.
5. Fix cluster cache semantics and persist durable Stage 4 memos.
6. Redesign watermark/deferred work progression.
7. Fix Stage 6 prompt/schema/validator alignment and gate it on durable memos.
8. Add per-prompt output caps and provider compliance checks.
9. Run a controlled no-LLM or small-limit plan/apply on this PC; verify:
   - cluster count is sane and no longer ~2,000 pairs;
   - second unchanged run makes zero (or only orientation) LLM calls;
   - no Stage 2B target repeats without a hash change;
   - no Stage 6 rejection due to text bounds;
   - watermark advances when no in-flight seeds are deferred;
   - per-stage tokens and dollar estimate are visible;
   - total tokens/run and cost targets are met.
10. Run the Haiku 5.5 vs GPT-6 Luna task eval and choose the smart tier.
11. Only then re-enable scheduled apply on the 1,100-memory PC, soak for a
    week, and project the same settings to the 5,000+ work PC.

Do not:

- raise token budgets to make a run finish;
- use the current 10M/10M/5M + 100-cluster config nightly;
- run the current code on the 5,000-memory work PC before fixing clustering,
  cache, and `last_dreamed_hash`;
- switch to Sonnet 5.6 as the default smart tier at the current volume;
- assume `max_tokens` or `reasoning: false` is enforced without testing the
  actual provider/gateway.

## 9. Source references

### Internal

- [dream-token-usage-investigation.md](./dream-token-usage-investigation.md) -
  observed run/ledger/config evidence and initial remediation options.
- [mem0-dreaming-architecture-v3.md](./mem0-dreaming-architecture-v3.md) -
  design Sections 9.2, 9.5-9.8, 9.14, 10.6.
- [memory-dreaming-smart-runtime-recall-spec.md](./memory-dreaming-smart-runtime-recall-spec.md) -
  defaults and DRM-8.14/8.15/8.16.
- [patch-dream-004.md](./patch-dream-004.md) - operator notes on LLM budgets
  (250k/100k/40k suggestion and full-corpus verification estimate).
- [patch-dream-005.md](./patch-dream-005.md) - measured transcript verification
  cost and claim-window issue.
- [patch-dream-006.md](./patch-dream-006.md) - stage shares and measured
  provider costs.
- [patch-dream-008-duplicate-target-insert.md](./patch-dream-008-duplicate-target-insert.md) -
  budget raise to 10M/10M/5M and PARTIAL duplicate-insert incident.
- [DREAM_MECHANISM.md](../../DREAM_MECHANISM.md) - current documented
  behavior, including `max_cluster_size` unused and durable memo store not
  supported.
- Code: [collector.py](../../../adapter/mem0_adapter/dream/collector.py)
  (cluster_key, _cluster, collect), [runtime.py](../../../adapter/mem0_adapter/dream/runtime.py)
  (_Runner.call, _reflection, _procedures, _categories, _orientation),
  [llm.py](../../../adapter/mem0_adapter/dream/llm.py) (TokenBudget,
  StructuredLLM, _charge_usage), [commit_core.py](../../../adapter/mem0_adapter/dream/commit_core.py)
  (_state_values, _prepare_one), [runctl.py](../../../adapter/mem0_adapter/dream/runctl.py)
  (_cache_statuses, _persist_cluster_cache, _finish_run),
  [validator.py](../../../adapter/mem0_adapter/dream/validator.py) (artifact
  text bounds), [models.py](../../../adapter/mem0_adapter/dream/models.py)
  (ProcedureProposal/ReflectionBatch).
- Local data: `C:\Users\Frank\.mem0\shared\memory-ledger.db`,
  `C:\Users\Frank\.mem0\vscode-copilot-plugin\config.json`,
  `C:\Users\Frank\.mem0\shared\dream\logs\dream.jsonl`,
  `C:\Users\Frank\.mem0\vscode-copilot-plugin\provenance.db`, local Qdrant
  collection `mem0`.

### External (accessed 2026-12-29)

- Anthropic, Claude Haiku 5.5 overview:
  https://platform.claude.com/docs/en/models/haiku-5-5/overview
- Anthropic, Claude Haiku 5.5 announcement (2026-10-07):
  https://www.anthropic.com/claude-haiku-5-5
- Anthropic, Haiku 5.5 what's new and migration guide:
  https://platform.claude.com/docs/en/models/haiku-5-5/whats-new-haiku-5-5
  and https://platform.claude.com/docs/en/models/haiku-5-5/migration-guide
- Anthropic, models overview and effort:
  https://platform.claude.com/docs/en/models/overview and
  https://platform.claude.com/docs/en/build-with-claude/effort
- Anthropic, prompt caching and batch processing:
  https://platform.claude.com/docs/en/build-with-claude/prompt-caching and
  https://platform.claude.com/docs/en/build-with-claude/batch-processing
- OpenAI, models overview and GPT-6 Luna:
  https://developers.openai.com/api/docs/models and
  https://developers.openai.com/api/docs/models/gpt-6-luna
- OpenAI, reasoning guide, structured outputs, prompt caching, batch, model
  selection:
  https://developers.openai.com/api/docs/guides/reasoning,
  https://developers.openai.com/api/docs/guides/structured-outputs,
  https://developers.openai.com/api/docs/guides/prompt-caching,
  https://developers.openai.com/api/docs/guides/batch,
  https://developers.openai.com/api/docs/guides/model-selection
- Artificial Analysis, Claude Haiku 5.5 and GPT-6 Luna:
  https://artificialanalysis.ai/models/claude-haiku-5-5 and
  https://artificialanalysis.ai/models/gpt-6-luna
- Letta, Memory & dreaming:
  https://docs.letta.com/configuration/memory/index.md
- Letta sleep-time compute paper (arXiv:2504.13171):
  https://arxiv.org/abs/2504.13171
- Zep/Graphiti README (incremental temporal context graph):
  https://github.com/getzep/graphiti
- Mem0 README (add-only extraction, token-efficiency benchmark, GPT-6 Luna
  default):
  https://github.com/mem0ai/mem0
