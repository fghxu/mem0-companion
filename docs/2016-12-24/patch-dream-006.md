# PATCH-DREAM-006: Token Accounting, Label Mutations and Stage Budget Pools

Applies to: branch feature/dreaming-phase-1a (after d2a9957, PATCH-DREAM-005)
Source: operator validation of PATCH-DREAM-005 on a Windows PC, 2026-12-27, on a scratch
copy of a real 5,429 memory collection, with real Bedrock calls (Haiku 5.5 fast tier, Sonnet
5.6 smart tier)
Audience: the coding agent. This document is self-contained.

## 1. Summary

#### 1.1 What patch 005 achieved (verified, no action needed)

- A full no-LLM plan prints 0.84 MB (was 740 MB). A full apply grows the ledger by 3.1 MB
  (was 369 MB). The largest stored proposal is 0.9 KB (was 762 KB).
- Rollback of the newest run works, `--cascade` terminates and returns the collection to the
  original payload fingerprint, and the run-row counters are filled in.
- A transcript verification now costs 4,300 to 6,300 input tokens (was 6,000 to 18,000).
- Stage 2B is capped at its 50 percent share (29,888 of 60,000 tokens measured).

#### 1.2 What is still wrong

Four problems, found because patch 005 finally lets the LLM stages run to the end:

1. P6-1 (medium, money): the first LLM call of each tier is never charged to the token budget.
2. P6-2 (high): a normal LLM plan ends `CIRCUIT_BREAKER_TRIPPED` and rejects every proposal,
   because label-only patches (Stage 7A categories, Stage 2B epistemic status) are counted
   against `max_mutations_per_run`.
3. P6-3 (high): the smart tier (Stage 3 consolidation, the main purpose of Dream) usually
   never runs, because Stage 2B recall checks use up Stage 2B's whole budget pool before
   cluster triage, which feeds Stage 3, gets any.
4. P6-4 (low): the budget check inside the LLM client and the one in the runner disagree
   near the cap, which logs spurious `StructuredOutputError` entries.

P6-1 and P6-2 have verified reference diffs. P6-3 and P6-4 are specified with the evidence.
#### 1.3 Rules for this patch

- Do not edit `adapter/core/`.
- Write each test first and watch it fail, then fix (TDD), as in patches 002 to 005.
- Plain 7-bit ASCII in code comments and docs.
- Related: [PATCH-DREAM-005](./patch-dream-005.md) and
  [design v3](./mem0-dreaming-architecture-v3.md) sections 9.3 and 9.10.

## 2. P6-1: the temperature retry skips the budget charge (medium)

#### 2.1 Where

`adapter/mem0_adapter/dream/llm.py`, `StructuredLLM.call`, the branch that handles a
rejected `temperature` (about line 619).

#### 2.2 Problem

Newer Claude models on Bedrock reject `temperature`. The first call of each client is sent
with it, is rejected, and is retried without it. In patch 005 the `except` block first
releases the reservation (`success=False`, `_reservation_active = False`), then the
temperature branch does `continue` WITHOUT reserving again. On the retry `_charge_usage`
returns at once because `_reservation_active` is false. The other two retry branches (invalid
reply, tool rung fallback) do reserve again. This one does not.

Result: the first call of every tier, every run, is missing from `used["input"]`,
`used["smart_input"]` and the stage pool. Bedrock still bills it.

Measured, real run, per-call usage printed by a probe that wraps `_Runner.call`:

```text
call    1 2B.transcript    fast    input_tokens=    0 output_tokens=    0    <- first Haiku call
call    2 2B.transcript    fast    input_tokens= 4325 ...
call   15 7B.orientation    smart    input_tokens=    0 output_tokens=    0    <- first Sonnet call
```
#### 2.3 Reference implementation (verified)

```diff
--- a/adapter/mem0_adapter/dream/llm.py
+++ b/adapter/mem0_adapter/dream/llm.py
@@ StructuredLLM.call, in the temperature branch
        self.send_temperature = False
        self.temperature_dropped = True
+
        self._reservation = self.budget.reserve(
+            self.tier,
+
            input_chars=sum(len(str(message.get("content") or "")) for message in messages),
+
            stage=stage, prompt_key=prompt_key,
+
        )
+
        self._reservation_active = True
        continue

```

#### 2.4 Test (fails before the fix with `assert 0 > 1000`, passes after)

```python
def test_p6_temperature_retry_is_still_charged(make_cfg):
    from pydantic import BaseModel
    from mem0_adapter.dream import llm as dream_llm

    class Output(BaseModel):
        value: str

    message = "temperature is deprecated for this model"
    calls = []

    def sender(endpoint, rung, request, schema):
        calls.append(request)
    if "temperature" in request:
        raise dream_llm.ProviderError(
            message, reason="llm-config", params=dream_llm._rejected_params(message))
    return {"value": "ok"}

cfg = make_cfg(config_json={"llm_smart": {
    "provider": "openai", "base_url": "http://127.0.0.1:3030/v1"}})
budget = dream_llm.TokenBudget(cfg)
structured = dream_llm.StructuredLLM(cfg, "smart", budget, sender=sender)
parsed, _ = structured.call(Output, system="system", user="u" * 4000,
    stage="2B", prompt_key="2B.transcript")
    assert len(calls) == 2 and "temperature" not in calls[1]
    assert budget.used["input"] > 1000
    assert budget.used["smart_input"] == budget.used["input"]
    assert budget.stage_used["2B"] == budget.used["input"]
    assert budget.reserved == {}

```

#### 2.5 Acceptance

A probe run shows a non-zero input token count for the first call of each tier.

## 3. P6-2: label-only patches trip the circuit breaker (high)

#### 3.1 Where

`adapter/mem0_adapter/dream/validator.py`: `_score_only_decay`, `check_blast_radius` and
`validate_batch`. `adapter/mem0_adapter/config.py`: the `dream` defaults and validator.

#### 3.2 Problem

Patch 004 counted decay-only patches against their own cap so Stage 8 could not trip the
breaker. Other non-destructive patches are still counted against `max_mutations_per_run`
(default 50, a limit meant for archives and rewrites). With the LLM stages running, a normal
plan holds:

- 60 Stage 7A `CATEGORY` patches (3 batches of 20, up to 100 per run), fields
  `{"categories": [...]}`;
- up to 17 Stage 2B patches that only set `epistemic_status` (`VERIFY`, `LEDGER_ONLY`) or
  `derivability`.

That is 77 against a cap of 50. `check_blast_radius` returns `CIRCUIT_BREAKER_TRIPPED` and
`validate_batch` rejects all 761 proposals, including the harmless ones. In apply mode a night
would change nothing. Measured on a scratch copy of the real collection at default caps:

```text
status CIRCUIT_BREAKER_TRIPPED | llm_calls 14 | 761 proposals, all REJECTED
mutation operations: decay_only 500, other 77
non-decay by stage/action: 7A CATEGORY 60, 2B LEDGER_ONLY 8, 2B CORRECTION 3,
        2B SUPERSEDE 3, 2B VERIFY 2, 2A LEDGER_ONLY 1
```

Why it was not seen earlier: before patch 005 the Stage 2B budget pool was never limited,
so it consumed the whole token budget and Stage 7A never ran.

#### 3.3 Fix

Add a third bucket: label-only patches, with their own cap `max_label_mutations_per_run`
(default 200), exactly parallel to the decay bucket. Corrections, supersessions, archives and
inserts keep counting against `max_mutations_per_run` and `max_archive_fraction`.

#### 3.4 Reference implementation (verified)

```diff
--- a/adapter/mem0_adapter/dream/validator.py
+++ b/adapter/mem0_adapter/dream/validator.py
+_LABEL_FIELDS = {"categories", "category", "epistemic_status", "derivability"}
+
+def _label_only(proposal: dict) -> bool:
+    """A non-destructive metadata patch: it relabels a memory and never hides or rewrites it."""
+    operations = proposal.get("operations") or []
+    fields = set(proposal.get("fields") or {})
+    return bool(operations) and bool(fields) and fields <= _LABEL_FIELDS and all(
+        operation.get("op_type") in ("QDRANT_PATCH", "LEDGER_ONLY")
+        and set(operation.get("fields") or {}) <= _LABEL_FIELDS
+        for operation in operations
+    )
@@ check_blast_radius(..., decay_mutations=None, label_mutations=None)
+    if label_mutations is None:
+        label_mutations = sum(len(p.get("operations") or []) for p in proposals if _label_only(p))
-    destructive_mutations = total_mutations - decay_mutations
+    destructive_mutations = total_mutations - decay_mutations - label_mutations
@@ (after the decay cap check)
+    if label_mutations > int(dream.get("max_label_mutations_per_run", 200)):
+        return "CIRCUIT_BREAKER_TRIPPED"
@@ validate_batch
+    label_mutations = sum(len(p.get("operations") or []) for p in active if _label_only(p))
    ... check_blast_radius(..., decay_mutations=decay_mutations, label_mutations=label_mutations)
--- a/adapter/mem0_adapter/config.py
+
+        "max_mutations_per_run": 50, "max_decay_mutations_per_run": 500,
+
+        "max_label_mutations_per_run": 200,
+
+    (add "max_label_mutations_per_run" to the positive integer list in _validate_dream)

```

#### 3.5 Tests

1. 60 `CATEGORY` patches plus 8 `LEDGER_ONLY` `epistemic_status` patches with
   `max_mutations_per_run` 50: `check_blast_radius` returns `None` (fails on current code).
2. 11 `CATEGORY` patches with `max_label_mutations_per_run` 10: `CIRCUIT_BREAKER_TRIPPED`.
3. 51 `CORRECTION` patches that set `archived`: `CIRCUIT_BREAKER_TRIPPED` (unchanged).
4. A mixed batch where the destructive part is within its cap and the label part is within its
cap is not tripped.

#### 3.6 Measured effect (end to end, with P6-1, real Bedrock, scratch copy, default caps)

```text
status PLANNED | llm_calls 25 | tokens input 54,878 smart_input 24,392 | created 230 | rejected 0
```

Output 0.18 MB. 513 existing Dream unit tests still pass with both changes.

## 4. P6-3: recall checks starve cluster triage, so Stage 3 never runs (high)

#### 4.1 Where

`adapter/mem0_adapter/dream/runtime.py`: `_recall_verification`, `_verification`, `_triage`
and the `run.call` stage labels. `adapter/mem0_adapter/dream/llm.py`: `TokenBudget.stage_limit`.
`adapter/mem0_adapter/config.py`: `stage_budget_share`.

#### 4.2 Problem

Patch 005 gives Stage 2B a 50 percent share of `max_input_tokens_per_run`. Everything in Stage
2B shares that one pool, and it is consumed in this order:

1. `_verification`: transcript checks, up to `max_verifications_per_run`.
2. `_recall_verification`: one call per injected memory in the recall queue. The queue held 261
   to 358 items on the real corpus and has no count cap.
3. `_triage`: classifies each cluster and hands consolidation clusters to Stage 3 (smart tier).

By the time triage runs the pool is empty. Measured with default caps, a real run:

```text
2B.transcript    5 calls   17,708 tokens
2B.recall        6 calls   12,180 tokens       (pool = 29,888 of 30,000, so it stops)
7A.categories    3 calls   22,212 tokens       (Stage 7A takes the leftover total budget)
errors: 2B token-budget x57, smart_input 0, no Stage 3 call
```

The same happened in the real scheduled run (smart_input 0, 23 calls, 54,495 tokens).

Control experiment (scratch only, `_recall_verification` replaced by a no-op, 2 verifications):

```text
2B.transcript    2 calls    ~11,000 tokens
2B.triage        1 call      9,745 tokens
4.reflect       22 calls    ~1,700 tokens each (Sonnet 5.6), 19 validated MEMO proposals
```

So Sonnet 5.6 works on real text through the tool-call rung, and the only thing preventing
it from running is the budget pool.

#### 4.3 Fix

1. Let `stage_budget_share` be keyed by `prompt_key` as well as by stage. Look up the
   prompt key first, then the stage. Default shares of `max_input_tokens_per_run`:
   `{"2B.transcript": 0.30, "2B.recall": 0.10, "7A": 0.10}`. Triage, Stage 3 and Stages 4 to 7
   then share the remaining 50 percent, and the smart-tier cap still applies.
2. Add `dream.max_recall_verifications_per_run`, default 20, and stop `_recall_verification`
   after that many calls. Take the most recent injections first.
3. Keep the validation of `stage_budget_share` (numbers in (0, 1]) and also require that
   the shares sum to at most 0.9.
4. Run triage before recall verification if that is simpler and keeps the cluster hand-off
   intact. State the choice in the implementation log.

#### 4.4 Tests

1. Budget: a fake provider and 100 queued transcript items, 300 recall items and 25 clusters.
   With a 100,000 token cap, transcript checks never exceed 30,000, recall checks never exceed
   10,000, and at least one triage call is made.
2. A triage call that returns a consolidation cluster is followed by a Stage 3 call (smart
   tier) in the same run.
3. `max_recall_verifications_per_run` stops recall checks at the configured count.
4. A share keyed by stage only (the patch 005 form, for example `{"2B": 0.5}`) still works.

#### 4.5 Acceptance

On the operator corpus, a plan at default caps reports `smart_input` above 0 and at least one
Stage 3 or Stage 4 call, in three consecutive runs.

## 5. P6-4: two budget checks disagree near the cap (low)

#### 5.1 Where

`runtime._Runner.call` calls `budget.allow(...)` with the size of the records only. Then
`StructuredLLM.call` (llm.py, about line 598) calls `budget.allow(...)` again with the size
of all messages, which also include the system prompt and the schema.

#### 5.2 Problem

When the pool is almost full, the runner's check passes and the client's larger estimate
fails. The client raises `StructuredOutputError("Dream token budget exhausted")`. The runner
logs it as an `llm_error` (not as the `token-budget` entry it logs for its own refusal),
marks the run partial, and releases the reservation. No Bedrock call is made, so no tokens
are billed. Measured in the real scheduled run on 2026-12-27:

```text
errors: 2B StructuredOutputError x23 (all within 12 seconds, about 0.5 s apart),
        2B token-budget x57, 4 token-budget x9, 6 token-budget x2, 7A token-budget x5
```

#### 5.3 Fix

Use one estimate. Make the runner pass the same character count to `budget.allow` as the
client does (system prompt plus user message), or have the client skip its own check when it
was given a reservation. Log a budget refusal as `token-budget` in both places. Test: with a
pool that has room for the records but not for the prompt, the runner records one
`token-budget` error and no `llm_error`.

## 6. Operator notes (no code change)

- Until P6-2 is merged the operator runs the plan-mode soak with `max_mutations_per_run` 100
  so the plan is not rejected. This only affects plan mode. It must be put back to 10 or 50
  before any apply run.
- LLM cost with patch 005 on this corpus, measured: transcript verification 4,300 to 6,300
  input tokens, recall check 1,300 to 2,700, category batch of 20 about 7,400, cluster triage
  about 9,700, Sonnet reflection about 1,700 per call.
- A run at the default 60,000 cap spends about 52,000 to 55,000 input tokens. The first call
  of each tier is not counted (P6-1), so real spend is a little higher.

## 7. Order of work and acceptance

1. P6-1 and P6-2 (reference diffs given). 2. P6-3. 3. P6-4. 4. Run the whole unit suite and
report the counts. Add no failures beyond the known environment-only ones.

Final acceptance, run by the operator on a scratch copy of the real collection at default
caps: `dream plan --force --json` ends `PLANNED`, rejects nothing, prints under 1 MB, and shows
a non-zero first-call token count and `smart_input` above 0.
