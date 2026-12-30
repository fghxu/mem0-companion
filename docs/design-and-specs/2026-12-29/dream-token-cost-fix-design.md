# Dream Token Cost Fix Design

Status: implementation design; superseded in part by `dream-partial-resumability-spec.md`
Date: 2026-12-29
Branch baseline: feature/dreaming-phase-1a at 55d2055

The partial-resumability specification supersedes the pipeline/cache versions,
cache-key member material, verification seeding, and partial-run cache/memo
reuse behavior described below. The remaining token-cost design requirements
are unchanged.
Related:
[dream-token-cost-analysis.md](./dream-token-cost-analysis.md),
[dream-token-cost-fix-spec.md](./dream-token-cost-fix-spec.md),
[dream-token-cost-fix-tdd.md](./dream-token-cost-fix-tdd.md),
[mem0-dreaming-architecture-v3.md](./mem0-dreaming-architecture-v3.md),
[memory-dreaming-smart-runtime-recall-spec.md](./memory-dreaming-smart-runtime-recall-spec.md)

## 1. Purpose and scope

This design fixes the token-cost and repetition defects identified in
`dream-token-cost-analysis.md` while preserving Dream's existing safety
invariants: shared write lock, payload CAS tokens, staged journal commit,
provenance lineage, plan-mode immutability, rollback, and deterministic
validation.

In scope:

1. Fix Stage 1 clustering so theme edges form union-find components instead of
   overlapping pair clusters, and enforce `max_cluster_size` and the cluster
   prompt-token cap.
2. Apply the cluster cache before selecting `max_clusters_per_run`, and skip
   any cluster whose exact cache key has already been evaluated.
3. Stop deferred clusters from pinning the checkpoint watermark and from
   removing verification candidates.
4. Stop Dream's own ledger/state writes from re-seeding verification, and
   persist `last_dreamed_hash` / `last_dream_run_id` for atomic memories.
5. Add durable Stage 4 memos and make Stage 5/6 process only fresh memos,
   eliminating repeated memo/procedure work.
6. Align the Stage 6 prompt/schema/validator length contract, and preserve
   original rejection reasons for single-proposal groups.
7. Add per-prompt output caps, accurate failed-attempt charging, tier counters,
   and persisted per-stage/per-prompt telemetry.
8. Add a bounded set of configuration keys and warnings for expensive configs.
9. Update the directly related documentation and tests.

Out of scope for this patch (separate follow-up after the cost fixes):

- Choosing or wiring a new LLM provider/model (Claude Haiku 5.5, GPT-6 Luna,
  effort/thinking controls, Responses API). The existing `llm_smart` contract
  remains unchanged except that per-call output caps are passed to
  `StructuredLLM.call`.
- Changing the live `C:\Users\Frank\.mem0\...` config, ledger, Qdrant data,
  scheduler task, or backups. The coding agent must not touch them.
- Building a dashboard or cost-pricing service; telemetry is persisted and
  logged so a later reporting layer can consume it.

## 2. Problem-to-fix map

| Observed problem | Design fix |
| --- | --- |
| 2,077 clusters for 831 memories; 2,022 pairs; overlapping members; 1,977 deferred | One union-find partition; theme edges union components; only multi-session or tight components kept (Section 4) |
| `max_cluster_size` unused; oversized clusters unbounded | Enforce `max_cluster_size` with deterministic greedy splitting; split token-oversized clusters recursively (Section 4.4-4.5) |
| Deferred clusters pin watermark at 2026-12-13 | Remove deferred-cluster `deferred_min_at` scan; keep watermark only for real deferred seeds (Section 4.7) |
| Deferred cluster members disappear from verification queue | Stop filtering the verification queue in `_cluster`/`collect` (Section 4.7) |
| 53/58 Stage 2B targets repeat | Persist `last_dreamed_hash`/`last_dream_run_id`; remove self-seeding from `memory_state.updated_at` and encounter timestamps (Sections 5 and 4.6) |
| All 100 clusters PROCESSED; cache key omits mutable fields | Enrich cache key; skip any matching key; cache-before-selection (Section 4.6 and 6.1) |
| Stage 4 memos regenerated; Stage 5/6 repeat | New `dream_cluster_memos` table; reuse cached memos; Stage 5/6 only process fresh memos (Section 6.2-6.3) |
| Stage 6 32/32 rejected as `artifact-text-bounds` | Add 15..1600 contract to prompt and `ProcedureProposal`; add per-call output cap; preserve original reject reason (Section 7) |
| 3.9M billed output vs ~0.09M visible JSON; `max_tokens` not honored | Per-prompt `stage_output_tokens`; pass to `StructuredLLM`; detect violations; disable tier after repeated violations (Section 8.1) |
| Failed validation attempts not charged | Settle failed attempts with actual provider usage when available (Section 8.2) |
| `dream_runs` token/model columns zero; `stage_used`/`prompt_used` discarded | Add tier counters, telemetry snapshot, run summary and SQL persistence (Section 8.3-8.4) |
| Config drift 10M/10M/5M with no warning | Add bounded defaults for new keys and non-fatal expensive-config warnings (Section 9) |

## 3. Versioning and cache invalidation

### 3.1 Central constants

Use the existing constants rather than string literals:

- `adapter/mem0_adapter/dream/__init__.py`:
  - `DREAM_PIPELINE_VERSION = "3.1.0"` (bumped from `"3.0.0"`).
- `adapter/mem0_adapter/dream/prompts.py`:
  - `PROMPT_VERSION = "2"` (Stage 6 prompt changes).
- `adapter/mem0_adapter/dream/collector.py`:
  - `CLUSTER_CACHE_KEY_VERSION = "2"` (new member descriptor and key material).

Every site currently hard-coding `"3.0.0"` or `"1"` uses the constants:

- `collector.collect` call to `cluster_key` (`pipeline_version`, `prompt_version`)
- `runtime._cluster_key`
- `runtime.execute`? (no version there)
- `runctl._insert_run` (`dream_runs` insert)
- `runctl.run` checkpoint insert
- `commit_core` checkpoint writes (two sites)
- `commit_core` run/version checks if any

Search for literal `"3.0.0"` and `prompt_version="1"` in `adapter/mem0_adapter/dream`
and replace them. Do not change `DREAM_NAMESPACE`.

### 3.2 What this invalidates

Bumping `DREAM_PIPELINE_VERSION` and `CLUSTER_CACHE_KEY_VERSION` plus the richer
member descriptor guarantees old `dream_cluster_cache` rows do not match new
keys. No destructive migration is needed. Existing `dream_runs` rows keep their
recorded versions; new runs record `3.1.0` and prompt version `2`. The new
memo table is additive.

`tests/unit/test_dream_prompts.py` currently asserts `PROMPT_VERSION == "1"`;
update it to compare against `prompts.PROMPT_VERSION` (or `"2"` explicitly,
matching the spec).

## 4. Stage 1: clustering, selection, cache ordering, and deferral

All changes are in `adapter/mem0_adapter/dream/collector.py` plus `Snapshot`
fields and `_summary_snapshot` in `runctl.py`.

### 4.1 Snapshot additions

Add fields to `Snapshot`:

- `cached_cluster_count: int = 0` - count of candidate clusters skipped because
  their key was in the cache (including plan-cache hints).
- `memo_cache: dict[str, list[dict]] = field(default_factory=dict)` - durable
  Stage 4 memos keyed by cluster key for selected clusters (Section 6.2).

Keep `clean_clusters` for compatibility, but define it as the cached clusters
encountered while filling the selection window (bounded by
`max_clusters_per_run`, so summaries stay bounded). `evaluated_clusters` is the
list of selected non-cached clusters actually evaluated in this run.

`_summary_snapshot` adds:

- `"cached_cluster_count": int(getattr(snapshot, "cached_cluster_count", 0))`
- keep `clean_clusters`, `deferred_clusters`, `evaluated_clusters`, and
  `cluster_keys` are never serialized.

### 4.2 Cluster member descriptor and cache key

Create a shared helper in `collector.py`:

```python
def cluster_member_descriptor(snapshot, memory_id: str) -> dict:
    ...
```

It returns:

```python
{
    "memory_id": memory_id,
    "hash": payload.get("hash"),
    "dream_state": payload.get("dream_state") or artifact/state or "active",
    "encounter_count": payload/artifact/state or 1,
    "categories": sorted(categories list),
    "epistemic_status": payload or state value or "",
    "tags": sorted(tags list),
    "project_id": payload.get("project_id") or "",
    "origin": payload.get("origin") or "",
    "verbatim": bool(meta.get("verbatim") or meta.get("memory_source") == "memory_add"),
    "session_id": provenance session id or payload session_id or "",
}
```

`_point_for_cache` returns this descriptor. `runtime._cluster_key` must use the
same helper (not its own 4-field dict).

`cluster_key` includes:

- `"cache_key_version": CLUSTER_CACHE_KEY_VERSION`
- `pipeline_version`
- `prompt_version`
- effective fast model name and effective smart model name
  (`llm_smart.model` when set, else `llm.model`; provider-local empty strings
  are acceptable)
- SHA-256 of `dream.instructions`
- `tight_cosine_threshold`, `theme_cosine_threshold`
- sorted member descriptors serialized with `sort_keys=True`,
  `separators=(",", ":")`
- the existing tests that pass only `memory_id`, `hash`, `dream_state`,
  `encounter_count` remain valid because new descriptor fields use `.get()`
  defaults; the key still changes when any member state changes.

### 4.3 Theme union-find algorithm

Replace the current `_cluster` body's edge handling with one partition:

1. Compute `eligible` exactly as today: classification in `("atomic","dream")`,
   not archived, not in-flight, non-empty vector.
2. Compute candidate pairs with `_edges(snapshot.vectors, eligible,
   lower_bound, ...)` where
   `lower_bound = min(tight, max(0.0, theme - 0.05), theme)` and keep the
   existing timeout/numpy-missing callbacks and exact boundary recheck.
3. Initialize one union-find over `eligible`.
4. For each `(i, j)` pair from `_edges`:
   - compute `sim` with `_cosine` on exact vectors;
   - if `sim >= tight`: `union(left, right)` and record this pair in
     `tight_pairs`;
   - else if `sim >= theme`: `union(left, right)`;
   - else if same non-empty `project_id` and identical `categories` on both
     payloads and `sim >= theme - 0.05`: `union(left, right)`;
   - otherwise ignore.
5. Build groups by `find(memory_id)`. For each group:
   - `has_tight = any(find(i) == root for (i, _) in tight_pairs)` (or mark the
     root set after unions).
   - `sessions = {session_id for members if non-empty}`.
   - Keep the component iff `len(group) >= 2` and
     (`has_tight` or `len(sessions) >= 2`).
6. Apply the size and token splits in Section 4.4.
7. Sort resulting clusters by `(newest_member_timestamp, tuple(sorted(members)))`
   descending on the timestamp, deterministically.

This replaces the current `clusters.append(sorted([left, right]))` behavior in
the thematic loop. It intentionally produces one cluster per connected
component, never overlapping pair clusters. A tight component that spans one
session is still kept; a non-tight single-session component is dropped.

### 4.4 Enforce `max_cluster_size`

Add helper `_split_large_component(snapshot, component, max_size)`:

- While `len(remaining) >= 2`:
  - pick the seed with the highest degree inside `remaining` (count neighbors
    with cosine >= `tight`; tie-break by smallest `memory_id`);
  - rank the other members by exact cosine to the seed descending; take at most
    `max_size - 1` members (tie-break by smallest `memory_id`);
  - emit `sorted([seed, *chosen])` (drop if fewer than 2 total);
  - remove emitted members from `remaining`.
- If one member remains, drop it (singletons are not clusters).
- Every emitted cluster has length `<= max_size`, members are partitioned, and
  ordering is deterministic.

Apply this to every kept component before token splitting. For components
already `<= max_size`, return as-is.

### 4.5 Cluster prompt-token cap

Add `max_cluster_prompt_tokens` to `dream` config (default 8000, positive
integer). Add helper:

```python
def cluster_estimated_tokens(snapshot, cluster) -> int:
    # Conservative estimate: system + schema + per-record metadata overhead.
    record_chars = sum(len(_text(payload)) + 350 for member in cluster)
    return (record_chars + 2000) // 4
```

Add `_split_oversized_cluster(snapshot, cluster, max_tokens)`:

- if `cluster_estimated_tokens <= max_tokens` or `len(cluster) < 2`: return
  `[cluster]` if len >= 2 else `[]`;
- compute the normalized centroid of the cluster's exact vectors;
- sort members by `(cosine(member, centroid), memory_id)` descending;
- split into `first = ordered[:ceil(n/2)]`, `second = ordered[ceil(n/2):]`;
- recurse on each half and concatenate.

Apply recursively after the max-size split. The result preserves all members
(except impossible singletons) and every emitted cluster has estimated tokens
`<= max_tokens` unless a single record alone exceeds it (then the single-member
split stays; do not lose data, and record a `cluster_over_token_cap` log event
if desired).

The existing cluster timeout callback must still run during these loops
(check `time.monotonic()` at the same coarse boundaries as `_edges`; do not
introduce per-pair Python time calls on the fast path).

### 4.6 Cache-before-selection

Change `_cluster` signature to accept `cached_keys: set[str] | None = None`
and return selected clusters as today. The selection algorithm becomes:

```python
all_candidates = sorted_clusters  # after splits
selected = []
deferred = []
clean = []
cached_count = 0
for cluster in all_candidates:
    key = cluster_key_for(snapshot, cluster)
    snapshot.cluster_keys[tuple(cluster)] = key
    if key in cached_keys:
        cached_count += 1
        if len(clean) < max_clusters:
            clean.append(cluster)
        continue
    if len(selected) < max_clusters:
        selected.append(cluster)
    else:
        deferred.append(cluster)
snapshot.clusters = selected
snapshot.deferred_clusters = deferred
snapshot.clean_clusters = clean
snapshot.cached_cluster_count = cached_count
snapshot.evaluated_clusters = list(selected)
```

Notes:

- Cached means `key in snapshot.cluster_cache` regardless of `CLEAN` or
  `PROCESSED`. The status remains diagnostic for reports; both are skip-able
  because the key fully describes inputs and the previous successful run
  completed all cluster stages for that key.
- `max_clusters_per_run` (and `limit_clusters`) limits selected uncached
  clusters, so cached clusters do not consume the selection budget.
- `cluster_keys` must contain keys for selected, clean, and deferred clusters
  for reporting/tests.
- `limit_clusters` validation remains a positive integer; when supplied, use
  `min(max_clusters_per_run, limit_clusters)` for selection.
- `collector.collect` reads cache rows before calling `_cluster`, builds the
  cached-key set, merges plan-cache hints from the latest `PLANNED` run summary
  (as today), and passes it in. Remove the old post-cluster cache loop.

### 4.7 Deferral, watermark, and verification queue

Remove:

- the deferred-cluster loop that computes `deferred_min_at` from every
  deferred member's timestamps;
- both places that delete deferred-cluster members from
  `snapshot.verification_queue` (`_cluster` tail and `collect` after
  `_cluster`).

Keep:

- in-flight atomic memory seeds setting `deferred_min_at`;
- in-flight retrieval seeds setting `deferred_min_at`;
- verification candidates beyond `max_verifications_per_run` setting
  `deferred_min_at` from their candidate timestamps.

Deferred clusters remain eligible next run because clustering is rebuilt from
all eligible points every run and cache-before-selection selects the next
uncached clusters. They do not need the watermark to be retried.

### 4.8 Verification seed sources (avoid self-seeding)

In `collector.collect`, replace the verification candidate timestamp logic:

- Compute `payload_hash = payload.get("hash")`.
- `needs_verify = (state is None) or (not state.get("epistemic_status")) or
  (state.get("last_dreamed_hash") != payload_hash)`.
- Provenance timestamp `prov_at = max(non-empty
  provenance.get("created_at"), provenance.get("updated_at"))`.
- If `prov_at` and `(watermark is None or prov_at >= watermark)`:
  `needs_verify = True`.
- If `needs_verify`, add candidate `(prov_at or state.get("updated_at") or
  run_started_at, memory_id)`.
- Do NOT include `memory_state.updated_at` or `encounter.seen_at` in the
  verification candidate timestamp list. Dream writes to `memory_state` and
  `memory_encounters` (transcript verify, recall verify, dream merge) must not
  create verification seeds.
- For in-flight atomic memories, set `deferred_min_at` from `prov_at` (or
  `state.updated_at` if no provenance) and skip the candidate.
- Session rows updated at or after the watermark: add their memory IDs only if
  that memory satisfies `needs_verify` (computed by the same state/hash rule).
  Do not re-add already verified, hash-unchanged memories just because the
  session row moved.
- Keep candidate de-duplication and newest-first sort by `(timestamp, id)`.
- Keep the cap `max_verifications_per_run`; deferral beyond the cap sets
  `deferred_min_at` from the deferred candidates.
- `encounters_by_memory` may remain on the snapshot for other consumers, but it
  is no longer read for verification candidate timestamps or cluster deferral.

`_point_for_cache` and `runtime._cluster_key` use the same descriptor helper
from Section 4.2.

## 5. Stage 10 ledger state: persist `last_dreamed_hash` and `last_dream_run_id`

File: `adapter/mem0_adapter/dream/commit_core.py`.

### 5.1 `_state_values`

Change the signature to:

```python
def _state_values(image, memory_id, payload, *, target_hash=None, run_id=None):
```

Rules:

- Start from `current = dict(image or {})`, apply existing field rules.
- Determine `hash_value`:
  - if `payload.get("hash")` is not None: use it;
  - else if `target_hash` is not None: use `target_hash`;
  - else preserve `current.get("last_dreamed_hash")`.
- Determine run id:
  - `run_id` argument if provided; else `payload.get("last_dream_run_id")` or
    existing `current.get("last_dream_run_id")`.
- `categories_json` and other fields keep existing behavior.

### 5.2 `_prepare_one`

- `LEDGER_ONLY`:
  - retrieve target payload with `client.retrieve([target], with_vector=False)`
    (best-effort; if unavailable, `current = {}`);
  - call `_state_values(..., fields, target_hash=current.get("hash"), run_id=run_id)`.
- `QDRANT_PATCH`:
  - call `_state_values(..., fields, target_hash=current.get("hash"), run_id=run_id)`.
- `QDRANT_INSERT`:
  - call `_state_values(..., payload, target_hash=payload.get("hash"), run_id=run_id)`.
- Store `operation["_target_hash"] = current.get("hash")` for patch/ledger
  operations and `operation["run_id"] = run_id` so merged operations can reuse
  it.

### 5.3 `_merged_patch`

When merging patches for one target, pass the first operation's
`_target_hash` and `run_id` into `_state_values`:

```python
state = _state_values(
    before_state, target, merged["fields"],
    target_hash=ordered[0].get("_target_hash"),
    run_id=ordered[0].get("run_id"),
)
```

The loop that copies non-field state deltas from each operation remains; it
must not overwrite `last_dreamed_hash` with `None` when the merged fields did
not include a hash (the initial `state` already has the target hash).

### 5.4 Result

After any applied Dream patch on atomic memory `m` with payload hash `h`,
`memory_state.last_dreamed_hash == h` and `last_dream_run_id == run_id`.
Changing the payload hash later (user update or Mem0 update) makes the memory
eligible for verification again because the hash differs. Ledger-only Dream
state changes that do not change the payload hash no longer re-seed
verification.

## 6. Cluster cache and durable Stage 4 memos

### 6.1 Cache key, skip, and reporting

Covered in Sections 4.2 and 4.6. Additional rules:

- `runctl._cache_statuses` keeps returning `{"key": "CLEAN"|"PROCESSED"}` for
  `snapshot.evaluated_clusters` using applied proposal IDs as today.
- `runctl._persist_cluster_cache` writes rows only for `evaluated_clusters`
  (selected non-cached). Clean/cached clusters already have rows.
- `runctl._finish_run` sets `dream_runs.clusters_cached` from
  `summary["snapshot"]["cached_cluster_count"]`.
- Plan mode: collector merges prior plan summary `cluster_cache` keys as cache
  hints; plan mode must not write `dream_cluster_cache`. A second unchanged
  plan still makes zero LLM calls.
- Rollback/cascade already deletes `dream_cluster_cache` rows by `run_id`; it
  must also delete `dream_cluster_memos` rows by `run_id` (Section 6.4).
- `no_llm` runs remain uncached.

### 6.2 `dream_cluster_memos` table

Add to `ledger.py` DDL (and bump `SCHEMA_VERSION = "2"`; additive migration):

```sql
CREATE TABLE IF NOT EXISTS dream_cluster_memos(
  user_id TEXT NOT NULL,
  cluster_key TEXT NOT NULL,
  memo_index INTEGER NOT NULL,
  memo_id TEXT NOT NULL,
  run_id TEXT NOT NULL,
  kind TEXT NOT NULL,
  theme TEXT,
  statement TEXT NOT NULL,
  project_id TEXT,
  supporting_ids_json TEXT NOT NULL,
  confidence REAL NOT NULL,
  raw_json TEXT,
  created_at TEXT NOT NULL,
  PRIMARY KEY(user_id, cluster_key, memo_index)
);
CREATE INDEX IF NOT EXISTS idx_memos_run ON dream_cluster_memos(user_id, run_id);
```

`memo_id` is deterministic:
`"memo:" + sha256(f"{cluster_key}:{memo_index}:{kind}:{statement}").hexdigest()[:32]`
or any documented deterministic format; it must not collide across clusters.
Rows have `user_id` so the ledger user-table invariant holds.

### 6.3 Collector and runtime behavior

Collector after selecting clusters:

- Collect selected cluster keys; query `dream_cluster_memos` for the user and
  those keys (`ORDER BY cluster_key, memo_index`).
- Populate `snapshot.memo_cache[key]` with dicts:

```python
{
    "proposal_id": row.memo_id,
    "parents": json.loads(row.supporting_ids_json),
    "text": row.statement,
    "memo_kind": row.kind,
    "theme": row.theme or "",
    "project_id": row.project_id,
    "confidence": row.confidence,
    "cluster_key": key,
    "fresh": False,
    "cached": True,
}
```

Runtime `_reflection`:

- For each selected cluster eligible for reflection (2+ active non-ambiguous
  members, 2+ sessions):
  - if `run.snapshot.memo_cache.get(key)` exists:
    - `run.memos.extend(cached_memos)`;
    - increment `run.memo_cache_hits` (per cluster or per memo; use per cluster);
    - make NO LLM call and NO MEMO proposals for that cluster;
  - otherwise call the smart model as today; add proposals with
    `"fresh": True`; append `run.memos`.

Persisting new memos (`runctl.run`, apply modes only):

- After `runtime.execute` returns proposals, if `mode != "plan"` (apply or
  orient? orient has no stage 4; apply only), call a helper
  `persist_run_memos(led, run_id, proposals)`:
  - group stage `4` / `action_type == "MEMO"` proposals with non-empty
    `cluster_key` and `text` by `cluster_key`; skip malformed/legacy proposals
    without a cluster key or text;
  - for each cluster key with proposals, assign `memo_index` in proposal order
    (0..n-1); insert or replace rows with `run_id`, `memo_id`, kind, theme,
    statement, project id, supporting_ids_json, confidence, raw_json
    (if present), created_at;
  - commit once.
- Persist on apply runs even if final status is PARTIAL (memos are derived
  from the snapshot and are safe to reuse; next run's cache row still only
  persists on COMPLETED). On rollback, delete rows by `run_id` in
  `committer.rollback_run` (and cascade rollback runs each rolled-back run).
- Plan mode must not write this table.

Runtime `_synthesis` and `_procedures`:

- Process only memos where `memo.get("fresh", True)` is true. Cached memos
  (fresh False) remain available to Stage 7B orientation candidates but do not
  trigger Stage 5/6 LLM calls.
- Stage 5/6 call caps: see Section 7.2.

### 6.4 Rollback and cascade

In `adapter/mem0_adapter/dream/committer.py::rollback_run`, alongside the
existing `DELETE FROM dream_cluster_cache WHERE run_id=? AND user_id=?`, add:

```sql
DELETE FROM dream_cluster_memos WHERE run_id=? AND user_id=?
```

Cascade rollback calls `rollback_run` for each later run, so each later run's
memos are deleted. A rollback of a run must not delete memos from earlier runs.

## 7. Stage 5/6 behavior and Stage 6 contract

### 7.1 Procedure length contract

- `prompts.TEMPLATES["6.procedure"]` adds a hard rule:
  "The complete rendered procedure (title, trigger, numbered steps, traps and
  verified line) must be between 15 and 1600 characters. Keep steps concise;
  do not exceed 1600 characters." Keep total template length `<= 2500`.
- `models.ProcedureProposal` gets a Pydantic `model_validator(mode="after")`
  that renders the text with `reflector.procedure_artifact(None,
  self.model_dump())` and raises `ValueError("procedure text must be 15..1600
  characters")` if outside 15..1600. Importing `reflector` lazily inside the
  validator avoids import cycles.
- `validator._schema_error` retains the `_ARTIFACT_ACTIONS` 15..1600 bound as
  a backstop. The validator must not reject a valid rendered procedure that
  passed the model validator.
- `runtime._procedures` continues to render via
  `reflector.procedure_artifact(run.cfg, parsed.model_dump())` and its
  `evidence_quote`/success check; it does not duplicate the length rule.
- The Stage 6 per-call output cap from `stage_output_tokens` is 1400 tokens by
  default (Section 8.1).

### 7.2 Call caps

Add config keys under `dream`:

- `max_synthesis_calls_per_run` (default 10, positive integer)
- `max_procedure_calls_per_run` (default 10, positive integer)

`_synthesis` and `_procedures` count actual `run.call` invocations (not just
successful returns) and stop issuing more calls once the cap is reached. They
do not set `run.partial` merely because a cap was reached; log a
`stage_cap_reached` event with stage and count. Existing test fixtures with
few calls are unaffected.

### 7.3 Preserve original rejection reasons for single proposals

In `runtime.execute`'s atomic-group pass: for a group of one proposal that is
already `REJECTED` or `ABORTED_CAS`, keep its existing validation unchanged.
Only overwrite with `atomic-group-rejected` when the group has more than one
proposal (or when a validated member was rejected because another group member
failed). This keeps Stage 6 diagnostics such as `unverified-procedure` and
`artifact-text-bounds` visible. Existing multi-member patch-8 behavior stays.

## 8. Output caps, budget accounting, and telemetry

### 8.1 Per-prompt output caps

Add config key `dream.stage_output_tokens` (JSON object; defaults below).
Validation: object with non-empty string keys, values positive integers;
unknown keys are allowed (forward compatibility) but default keys must be
documented.

```json
{
  "2B.transcript": 800,
  "2B.recall": 400,
  "2B.triage": 800,
  "2C.reask": 800,
  "3.consolidate": 1000,
  "4.reflect": 1600,
  "5.synthesis": 1000,
  "5.refresh": 1000,
  "6.procedure": 1400,
  "7A.categories": 800,
  "7B.orientation": 1200
}
```

In `runtime._Runner.call`:

- Resolve `cap = int((cfg.dream.get("stage_output_tokens") or {}).get(prompt_key, 0) or 0)`.
- Pass `max_output_tokens=cap or None` to both `self.budget.allow(...)` checks
  and to `client.call(...)`. Fake clients use `**kwargs` and ignore it.
- `StructuredLLM.call` already uses `max_output_tokens` for request
  `max_tokens`/`max_completion_tokens`; it also passes the resolved request cap
  to its internal `budget.allow(...)` call. Keep that behavior.

### 8.2 Budget accounting

Modify `TokenBudget` in `dream/llm.py`:

- Keep `used = {"input": 0, "output": 0, "smart_input": 0}` for compatibility.
- Add `tier_used = {"fast": {"input": 0, "output": 0}, "smart": {"input": 0, "output": 0}}`.
  Update it in `reserve`, `resize`, `release`, and `charge_usage`:
  - `reserve(tier, ...)`: add estimated input to `tier_used[tier]["input"]`.
  - `resize`: add delta input to `tier_used[tier]["input"]`.
  - `release(success=True, ...)`: add `(actual - estimated)` input delta and
    actual output to `tier_used[tier]`.
  - `release(success=False)`: subtract estimated input from `tier_used[tier]`.
  - `charge_usage`: add actual input/output to tier counters.
- Add `self.retries = 0`, `self.output_cap_violations = 0`.
- `allow` accepts optional `max_output_tokens: int | None = None`:
  - keep existing input/smart-input checks;
  - output check becomes:
    `if self.used["output"] >= self.limits["output"] * 0.9: return False`;
    if `max_output_tokens` is provided and
    `self.used["output"] + max_output_tokens > self.limits["output"]: return
    False` (when `max_output_tokens` is positive). Existing callers passing no
    cap keep old behavior.
- `StructuredLLM.call` failed-attempt accounting:
  - Before releasing a reservation on an exception, if `self._last_usage` has
    provider usage for the failed attempt, settle the reservation with that
    actual usage (`release(..., input_tokens=..., output_tokens=...,
    success=True)`) so the budget reflects billed tokens. If no usage is
    available, release with `success=False` as today.
  - Increment `self.budget.retries` on every retry branch (validation repair,
    capability rung fallback, temperature retry).
  - Track `self.last_usage`, `self.last_input_tokens`,
    `self.last_output_tokens`, `self.last_requested_max_output` after each
    attempt; reset per call.
- Output cap violation detection in `_Runner.call`:
  - after a successful client call, if `cap` is set and
    `client.last_output_tokens` exists and
    `output_tokens > cap + max(100, int(cap * 0.25))`:
    - increment `run.budget.output_cap_violations`;
    - log `llm_output_over_cap` with stage, prompt_key, requested cap,
      actual output tokens;
    - track consecutive violations per tier; after 3 consecutive violations
      for a tier, disable that tier for the rest of the run via
      `_disable_tier(tier, stage, reason="output-cap")` and set `run.partial =
      True`.
  - Do not fail a valid response solely because of a single cap violation.
- Tier disable logging: extend `_disable_tier` to accept an optional reason;
  existing `llm_tier_disabled` log event keeps fields plus `reason`.

### 8.3 Telemetry snapshot

`_Runner` adds:

- `stage_calls: dict[str, int]` and `prompt_calls: dict[str, int]`, incremented
  on each successful `client.call` return (using `stage`/`prompt_key`).
- `output_cap_violations: int` (or read from budget).
- `memo_cache_hits: int`.
- `warnings: list[str]` (config warnings, Section 9).

Add `_Runner.telemetry()` returning a JSON-safe dict:

```python
{
    "used": dict(self.budget.used),
    "tier_used": copy.deepcopy(self.budget.tier_used),
    "stage_used": dict(self.budget.stage_used),
    "prompt_used": dict(self.budget.prompt_used),
    "stage_calls": dict(self.stage_calls),
    "prompt_calls": dict(self.prompt_calls),
    "retries": int(self.budget.retries),
    "output_cap_violations": int(self.budget.output_cap_violations),
    "memo_cache_hits": int(self.memo_cache_hits),
}
```

`runtime.execute` return adds `"telemetry": run.telemetry()` while keeping
`"token_usage": run.budget.used`. `runctl.run` summary adds
`"telemetry": result.get("telemetry") or {}` and `"warnings": result.get("warnings") or []`.
Do not put full prompts or raw outputs in telemetry.

### 8.4 Run-row persistence and usage logs

`runctl._finish_run` (and `_insert_run` where helpful) populates:

- `fast_input_tokens = telemetry["tier_used"]["fast"]["input"]`
- `fast_output_tokens = telemetry["tier_used"]["fast"]["output"]`
- `smart_input_tokens = telemetry["tier_used"]["smart"]["input"]`
- `smart_output_tokens = telemetry["tier_used"]["smart"]["output"]`
- `fast_model`, `smart_model` from effective config helper (llm_smart model or
  fallback to llm model; fast = llm model)
- `clusters_cached = snapshot.get("cached_cluster_count", 0)`

Add an `llm_usage` log event in `_Runner.call` (and/or `StructuredLLM`) with
stage, prompt_key, tier, unit, input_tokens, output_tokens, requested cap, and
estimated input tokens when available. Use `_write_log` redaction; never log
prompt text or memory text. This event is the raw data needed to resolve the
estimate-vs-provider discrepancy observed in the analysis.

## 9. Config changes and guardrails

`adapter/mem0_adapter/config.py` `DEFAULTS["dream"]` additions:

- `"max_cluster_prompt_tokens": 8000`
- `"stage_output_tokens": { ...defaults from Section 8.1... }`
- `"max_synthesis_calls_per_run": 10`
- `"max_procedure_calls_per_run": 10`

`_validate_dream`:

- positive integer validation for `max_cluster_prompt_tokens`,
  `max_synthesis_calls_per_run`, `max_procedure_calls_per_run`;
- `stage_output_tokens` must be a dict with non-empty string keys and positive
  integer values;
- keep existing `stage_budget_share` rules.

`EXPECTED_DREAM_DEFAULTS` in `tests/unit/test_ledger.py` and
`CONFIGURATION_REFERENCE.md` must include the new keys.

Guardrail warnings:

- Add `dream_config_warnings(cfg) -> list[str]` in `config.py` (or
  `runctl.py`) returning non-fatal messages when:
  - `max_input_tokens_per_run > 60000 * 10` or
    `max_output_tokens_per_run > 15000 * 10` or
    `max_smart_input_tokens_per_run > 40000 * 10`;
  - `max_clusters_per_run > 100` or `max_verifications_per_run > 200`;
  - `slice_tail_chars > 12000` or `slice_claim_max_chars > 24000`.
- `runctl.run` includes `"warnings"` in result and summary and writes one
  `dream_config_warning` log event per warning. Warnings do not block runs.
- Optionally surface warnings in `dream status` if there is an existing
  status report path; do not change CLI exit codes.

## 10. Files and functions to change

| File | Changes |
| --- | --- |
| `adapter/mem0_adapter/dream/__init__.py` | `DREAM_PIPELINE_VERSION = "3.1.0"` |
| `adapter/mem0_adapter/dream/prompts.py` | `PROMPT_VERSION = "2"`; Stage 6 length rule |
| `adapter/mem0_adapter/dream/models.py` | `ProcedureProposal` total text length validator |
| `adapter/mem0_adapter/dream/collector.py` | descriptor helper, cluster key v2, union-find clustering, size/token splits, cache-before-selection, deferral/seed logic, memo cache load |
| `adapter/mem0_adapter/dream/runtime.py` | telemetry, output caps, cap violations, Stage 4 memo reuse/fresh flag, Stage 5/6 fresh-only + caps, cluster key helper, rejection diagnostic preservation, config warnings in execute |
| `adapter/mem0_adapter/dream/llm.py` | TokenBudget tier counters, output cap check, retry/failure charging, usage tracking |
| `adapter/mem0_adapter/dream/commit_core.py` | `_state_values` target hash/run id, `_prepare_one`, `_merged_patch`, pipeline version constants |
| `adapter/mem0_adapter/dream/runctl.py` | pipeline version constants, summary snapshot/telemetry, `_finish_run` token/model/cached columns, memo persistence, warnings |
| `adapter/mem0_adapter/dream/committer.py` | rollback deletes `dream_cluster_memos` by run_id |
| `adapter/mem0_adapter/ledger.py` | `dream_cluster_memos` DDL/index; `SCHEMA_VERSION = "2"` |
| `adapter/mem0_adapter/config.py` | new dream defaults/validation, budget warning helper |
| `docs/...` | update docs listed in Section 12 |

Do not modify `adapter/core/` or any live files under `C:\Users\Frank\.mem0`.

## 11. Compatibility, rollback, and edge cases

- Old cluster cache rows are harmless: new key material never matches them.
- Old `dream_proposals` and `dream_journal` rows stay readable; no column
  changes.
- New table is additive and created on ledger open; rollback deletes memo rows
  for the rolled-back run only.
- Plan mode remains read-only outside `dream_runs`/`dream_proposals`; it must
  not write memos or cluster cache.
- A cluster cached in a plan summary may have `PROCESSED` status; plan hints
  skip it as before.
- A failed/partial apply writes cache rows only for complete, commit-safe
  clusters. Partial-run memo rows are not written; only `COMPLETED` runs
  persist memos, and only memos from `COMPLETED` runs are loaded. If a rollback
  runs, memo rows tied to that run are removed.
- A cluster component whose only members are a single session is dropped
  unless it has a tight edge. A component whose split leaves a singleton drops
  that singleton.
- If a single memory's text alone exceeds `max_cluster_prompt_tokens`, keep it
  as a one-member split rather than dropping data; Stage 4 still skips
  clusters with fewer than two members.
- A cluster with no provenance session IDs is treated as single-session for
  the multi-session filter unless it has a tight edge.
- Existing `test_dream_scale.py::test_p4_2_deferral_uses_encounter_index`
  encodes the old deferred-cluster watermark behavior and must be rewritten
  (see TDD document); do not preserve a bug to keep that test green.
- Existing `test_dream_runtime_audit.py::test_cluster_limit_defers_seeds_and_does_not_cache_unevaluated_clusters`
  encodes old behavior (deferred watermark and queue removal) and must be
  rewritten.
- Existing `test_dream_prompts.py` expects prompt version `"1"`; update.
- Provider retries/rungs can still be triggered by validation errors; the new
  charging rules ensure they are counted.
- Existing fake LLM clients accept `**kwargs`; adding `max_output_tokens` to
  the call must not break them.

## 12. Documentation updates

At minimum update:

- `docs/DREAM_MECHANISM.md`: clustering section 4.4 (union-find components,
  max size, token split, cache-before-selection), verification seeds 4.2 and
  watermark/deferral, cluster cache section, Stage 6 contract, token/cost
  controls 6.4/14.3.
- `docs/CONFIGURATION_REFERENCE.md`: new dream keys (`max_cluster_prompt_tokens`,
  `stage_output_tokens`, `max_synthesis_calls_per_run`,
  `max_procedure_calls_per_run`), `max_cluster_size` now consumed.
- `docs/DATABASE_SCHEMA.md`: `dream_cluster_memos` table, schema version 2.
- `docs/ARCHITECTURE.md`, `docs/TECHNICAL_GUIDE.md`,
  `docs/DEVELOPER_GUIDE.md`: remove "`max_cluster_size` unused" statements,
  document new table/telemetry/version constants.
- `docs/IMPLEMENTATION_STATUS.md`: mark durable memo store and max_cluster_size
  as implemented/partial accurately.
- `dream-token-cost-analysis.md`: add a short "fix implemented" note only after
  code lands (do not edit before implementation).

## 13. Acceptance criteria

Functional:

1. A graph of k same-topic multi-session memories produces one cluster (or
   split-by-cap clusters) rather than k*(k-1)/2 pairs.
2. Every emitted cluster has at most `max_cluster_size` members and (unless a
   single record alone exceeds it) estimated tokens at most
   `max_cluster_prompt_tokens`.
3. On a second run with no input changes, collector selects zero uncached
   clusters, increments `cached_cluster_count`, and the apply/plan pipeline
   makes zero cluster-stage LLM calls (orientation may still make its one call
   if enabled and no cache is used for it).
4. Deferred clusters never change `deferred_min_at`, and deferred-cluster
   members remain eligible for the verification queue.
5. An in-flight seed, an in-flight retrieval, and a verification candidate
   beyond the per-run cap still hold `deferred_min_at` back as before.
6. Applying a Stage 2B patch writes `last_dreamed_hash` equal to the current
   payload hash and `last_dream_run_id` equal to the run id. A later run with
   unchanged memory content does not re-verify it. Changing the payload hash
   makes it eligible again.
7. An apply run writes Stage 4 memos to `dream_cluster_memos`; a selected
   cluster with cached memos makes zero Stage 4 LLM calls and adds no duplicate
   MEMO proposals; Stage 5/6 make zero calls for cached (fresh=False) memos.
8. Rollback and cascade rollback delete memo rows written by rolled-back runs.
9. Stage 6 prompt, model schema, and validator agree on 15..1600 characters; a
   normal procedure passes; single-proposal rejections preserve the original
   reject_reason.
10. Every LLM call receives a per-prompt output cap from
    `stage_output_tokens`; a provider returning output above the tolerance is
    counted, logged, and disables the tier after three consecutive violations.
11. Failed validation attempts with provider usage are charged to the budget;
    tier counters and telemetry reflect them.
12. `dream_runs` rows contain non-zero fast/smart token columns, model names,
    and `clusters_cached` when applicable; run summaries contain `telemetry`
    with `stage_used`/`prompt_used`/call counts/retries/violations.
13. Existing plan-mode, CAS, rollback, provenance, and no-cloud tests remain
    green except the known unrelated environment failure(s).

Quantitative check on a controlled local run (after code, not part of unit
tests):

- Cluster count on the ~1,100-memory collection drops from ~2,000 to a
  component count consistent with the fixed union-find (e.g., under ~200).
- Second unchanged apply/plan makes 0 cluster-stage LLM calls and at most the
  orientation call.
- Stage 2B target repeat rate is 0% for hash-unchanged memories.
- Stage 6 rejection rate for length bounds is 0% on valid outputs; total
  tokens per run are at most 1/10 of the 8M baseline for the same workload
  (target: under ~0.5-1.0M input + ~0.1-0.2M output under the tested provider).
