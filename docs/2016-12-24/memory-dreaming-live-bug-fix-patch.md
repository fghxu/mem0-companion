# Memory Dreaming Live Bug Fix Patch (PATCH-DREAM-002)

## 1. Document Control

- Date: 2026-12-26.
- Baseline: branch `feature/dreaming-phase-1a` at `550613e` (the common code).
- Origin: the common code was merged into a local repository and run against AWS Bedrock and a 
	real Qdrant stack. The merge found bugs that no test caught. This document is the reviewed 
	and corrected fix list for the common code. It is self-contained, because the merge notes 
	live only in the local repository.
- Authority: [the spec](./memory-dreaming-smart-runtime-recall-spec.md) wins over 
	[the design](./mem0-dreaming-architecture-v3.md). This patch overrides neither unless it 
	says so.
- Reader: the coding agent. Read the whole document before starting.

### 1.1 Working rules

1. Stay on `feature/dreaming-phase-1a`. Never modify `adapter/core/` or a requirements file.
2. TDD per fix: a RED commit `test(fix-B<n>): ...`, then a GREEN commit `fix(B<n>): ...`. 
	Never weaken an existing test.
3. After each fix, run all three suites. Deselect the vendoring test, because it re-syncs 
	`adapter/core` from the upstream checkout:

```powershell
python -m pytest tests\unit -q --deselect tests/unit/test_vendoring.py::test_ven_02_patch_block_appended_exactly_once
python -m pytest tests\smoke -q
python -m pytest tests\perf\test_orientation_latency.py -q
```

4. The smoke suite was not part of the earlier validation. It has one failure today (B-7).
5. Unit tests use no real Qdrant, LLM or network. Items marked OPERATOR are run by the user.
6. Append each fix to `docs/2016-12-24/dreaming-implementation-log.md`.
## 2. Review Of The Merge Analysis

The merge agent reported four bugs, three smaller fixes and six open observations. Every claim 
was re-checked against `550613e`. Bugs 1, 3 and 4 were reproduced on the common code with

offline scripts (botocore's own request validator, direct function calls, and 
`recall.score_and_rank`). No network or Qdrant was needed. The core of B-1 to B-4 was then 
prototyped in a scratch checkout. The Dream, LLM, commit and lineage unit tests pass with that 
prototype once three test doubles are adapted (named in B-3). The prototype is not part of 
this document; the specs below are what to implement.

### 2.1 The four bugs

1. Bug 1, Bedrock message format. Confirmed. botocore rejects the request that 
	`_bedrock_request` builds (`messages[0].content` must be a list). Fix: B-1.
2. Bug 3, swapped unpacking in `_proposal_cluster_keys`. Confirmed, and wider than reported. 
	Almost every proposal type (verification, correction, synthesis, procedure, category, 
	orientation) is added without a `cluster_key`. Any run that finds at least one cluster 
	therefore raises `TypeError`, after the LLM stages already ran. The only existing test calls 
	`_cache_statuses(snapshot, [])` with an empty proposal list, which never reaches the loop. 
	Fix: B-2.
3. Bug 4, missing BM25 vector. Confirmed, but the root cause is a spec deviation. DRM-3.5 says 
	Dream points MUST be written with Mem0's `vector_store.insert`. The code writes a REST 
	`client.upsert` with a dense vector only. The merge agent's local fix (a `point_vector` 
	helper) is not accepted as written: it keeps the deviation, reads the private members 
	`_has_bm25_slot` and `_encode_bm25`, and silently falls back to dense only if mem0 renames 
	them. Fix: B-3. The impact is real: with equal semantic scores, a dense-only Dream point 
	scores 0.40 against 0.85 for a normal memory, so Dream artifacts rank low in the searches 
	they exist to improve.
4. Bug 2, bearer token variable ignored. Not a common-code bug. `aws_bearer_token_env` and 
	`_configure_bedrock_auth` exist only in the local repository. No change is needed for it. 
	The general lesson (Dream built its own Bedrock client and skipped shared setup) is B-6.
### 2.2 The smaller fixes

1. `Searcher.warm()` returning the embedding size: local only. The common `warm()` is 
	declared `-> None`. No change.
2. `test_s712_dedupe_merge_survivor_keeps_both_ranges`: confirmed failing on the common code. 
	It is the only smoke failure. The stub config lacks `reinforce` and `shared_dir`, which 
	`dedupe.run_post_pass` now reads. Fix: B-7.
3. Live tests could not start: they configure the `ollama` provider, whose package is not in 
	the stack venv. A failed fixture setup also left scratch collections behind, because the 
	collection is created before the failure and the fixture has no cleanup for it. Fix: B-7.

### 2.3 The six observations that were not fixed

1. Temperature is not sent to Bedrock: confirmed, low severity. Included in B-1.
2. Fallback decided by keywords in the exception text: confirmed. B-4.
3. SDK errors treated as bad model output: confirmed, and worse than reported. The repair 
	retry appends the whole error text to the prompt, and botocore puts the offending request 
	values (the prompt) into that text. This was reproduced. B-4.
4. Memory text reaches the log and the run summary: confirmed. B-4.
5. Authentication errors do not fail fast: confirmed, and it is a spec deviation (design 
	Section 10.3 item 9 and Section 14 item 4). B-4.
6. The apply result omits errors: confirmed, low severity. B-5.

### 2.4 Findings the merge agent did not report

1. The DRM-3.5 deviation behind Bug 4 (above).
2. `runtime._insert` stores raw text in `text_lemmatized`. Design Section 5.4 item 3 requires 
	Mem0's own lemmatizer when it is available. Fix: B-3.
3. The common live test wraps the embedder so that the test adds the sparse vector. This hid 
	Bug 4. Fix: B-3 and B-7.
4. Bedrock exceptions are never mapped to `LLMProviderError` reasons. Fix: B-4.
## 3. Fix Order

1. P0, blocks every real run: B-1, B-2.
2. P1: B-3, B-4, B-7.
3. P2: B-5, B-6 (B-6 is optional).

## 4. Fixes

### 4.1 B-1: Bedrock Converse request (P0)

- Location: `adapter/mem0_adapter/dream/llm.py`, `_bedrock_request`.
- Problem: OpenAI-style messages (string `content`) are passed to `client.converse()` 
	unchanged. Converse needs a list of content blocks. Every Dream call on `aws_bedrock` fails 
	with a parameter validation error, so every LLM stage yields nothing. `inferenceConfig` also 
	drops the configured `temperature`.

Required change:

1. Add this helper and use it for `messages`. It passes through content that is already a list 
	of blocks, so a future caller is not corrupted:

```python
def _converse_messages(messages: list[dict]) -> list[dict]:
    """Convert OpenAI-style messages to Bedrock Converse content blocks."""
    out = []
    for message in messages:
        if message.get("role") == "system":
            continue
        content = message.get("content")
        blocks = content if isinstance(content, list) else [{"text": str(content or "")}]
        out.append({"role": message["role"], "content": blocks})
    return out
```
2. Add `temperature` to `inferenceConfig` when `request.get("temperature") is not None`. The
	caller already omits it for reasoning endpoints.

Tests (`tests/unit/test_llm_smart.py`):

1. Validate the real wire shape offline with botocore's service model. It needs no network or
   credentials and would have caught this bug:

```python
def test_bedrock_request_matches_converse_service_model(monkeypatch):
    boto3 = pytest.importorskip("boto3")
    botocore_session = pytest.importorskip("botocore.session")
    from botocore.validate import ParamValidator

    sent = {}

    class FakeClient:
        def converse(self, **kwargs):
            sent.update(kwargs)
            return {"output": {"message": {"content": [{"toolUse": {"input": {}}}]}}}

    monkeypatch.setattr(boto3, "Session",
                        lambda **_: types.SimpleNamespace(client=lambda *a, **k: FakeClient()))
    request = {"messages": [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}],
               "tools": [{"name": "T", "input_schema": {"type": "object"}}],
               "tool_choice": {"type": "tool", "name": "T"}, "temperature": 0.1}
    dream_llm._bedrock_request(_bedrock_endpoint(), request)    # Endpoint with provider aws_bedrock
    shape = (botocore_session.get_session().get_service_model("bedrock-runtime")
             .operation_model("Converse").input_shape)
    report = ParamValidator().validate(sent, shape)
    assert not report.has_errors(), report.generate_report()
    assert sent["inferenceConfig"]["temperature"] == 0.1
```
2. A message whose `content` is already a list of blocks is passed through unchanged.
3. A reasoning endpoint sends no `temperature`.

### 4.2 B-2: Cluster key unpacking (P0)

- Location: `adapter/mem0_adapter/dream/runctl.py`, `_proposal_cluster_keys`.
- Problem: `members_by_key` is built as `{key: set(member ids)}`, but the loop unpacks it as
  `for members, key in members_by_key.items()`. It evaluates `set & str` and raises
  `TypeError`. It fires whenever the snapshot has a cluster and a proposal has no
  `cluster_key`. Stage 7B always adds an `ORIENTATION` proposal, so this is nearly every run.
  `_cache_statuses` runs before the plan-mode return, so `dream plan` fails too, after the
  LLM tokens are spent. Nothing is committed.

Required change: swap the unpacking.

```python
for key, members in members_by_key.items():
    if ids & members:
        result.add(key)
```

Tests (`tests/unit/test_dream_runtime_audit.py`):

1. Unit: one cluster `("a", "b") -> "k1"`. A proposal with `target_memory_id` "a" gives
   `{"k1"}`. An explicit `cluster_key` is used as is. A proposal citing `parents` matches. No
   match gives an empty set.
2. `_cache_statuses` with `applied_ids` (the post-commit caller) marks only clusters of applied
   proposals `PROCESSED`, and the other evaluated clusters `CLEAN`.
3. Pipeline guard, the real regression test. `runctl.run` accepts `collector=` and `pipeline=`
   seams. Call `runctl.run(cfg, force=True, mode="plan", qdrant=FakeQdrantRest(),
   collector=..., pipeline=...)` where the collector returns a `Snapshot` with
   `cluster_keys={("a", "b"): "k1"}`, `clusters=[["a", "b"]]` and
   `evaluated_clusters=[["a", "b"]]`, and the pipeline returns one `ORIENTATION` proposal with
`cluster_key=""`. The status must be `PLANNED`. On `550613e` it is `FAILED` with the
`TypeError`, and with the one-line fix it is `PLANNED` (both verified). The existing live
tests restrict `stages` and disable orientation, which is why they missed this bug.
4. Stronger check, in addition: one run through the real `runtime.execute` with a recording
   fake LLM that returns valid output for every schema, orientation left enabled and all
   stages on, over points that form a cluster. It must also return `PLANNED`.

### 4.3 B-3: Write Dream points through Mem0 (P1)

- Locations: `dream/commit_core.py` (`_apply_qdrant`, `QDRANT_INSERT` branch),
  `dream/committer.py` (`_recover_record`, text restore), `dream/runtime.py` (`_insert`).
- Problem, part 1: spec DRM-3.5 and design Section 9.11 require `vector_store.insert`. The code
  calls `client.upsert([{"id", "vector", "payload"}])` with only the dense vector. Mem0's
  `Qdrant.insert` and `Qdrant.update` also build the `bm25` sparse vector
  (`mem0/vector_stores/qdrant.py`, `insert` and `update`). `recall.score_and_rank` divides by
  2.0 as soon as any candidate has a BM25 score, so a dense-only point loses about half its
  score.
- Problem, part 2: `_insert` sets `"text_lemmatized": text` (raw text). Design Section 5.4
  item 3 says to use Mem0's lemmatizer when it is available, so that BM25 matches what Mem0
  itself would store.
- Not acceptable: copying Mem0's private `_has_bm25_slot` / `_encode_bm25` logic into Dream.

Required change:

1. In `_apply_qdrant`, replace the REST upsert with the public Mem0 call. Keep
   `operation["vector"]` as an optional dense-vector override (tests use it). Keep `client`
   for `retrieve` and `set_payload`:

```python
mem = ...  # resolved exactly as today
vector = operation.get("vector")
if vector is None:
    vector = mem.embedding_model.embed(payload.get("data") or "", "add")
mem.vector_store.insert(vectors=[vector], payloads=[payload], ids=[target])
```

2. In `_recover_record`, restore text the same way, with `restored_payload`. The journal
   records `data`, `hash` and `text_lemmatized` together, so the restored payload is
   consistent. `insert` is an upsert, so a retry is idempotent.
3. In `runtime._insert`, set `text_lemmatized` from a small helper. When spaCy is missing,
   Mem0's function returns the text unchanged, so the helper is a safe superset:

```python
def _lemmatized(text: str) -> str:
    try:
        from mem0.utils.lemmatization import lemmatize_for_bm25
        return lemmatize_for_bm25(text) or text
    except Exception:  # noqa: BLE001 - lemmatizer is optional
        return text
```

4. No data migration is needed. Dream has not committed on real data.

Tests:

1. Unit: a `QDRANT_INSERT` goes through `FakeMemory.vector_store.insert` (assert
   `insert_calls`), and the text-restore path does too. The shared `FakeMemory` already has
   `vector_store.insert`, backed by the same `FakeQdrantRest`. With the change, exactly three
   existing tests fail, because they commit a `QDRANT_INSERT` with no usable memory object
   (no factory, or one that only exposes `embedding_model`). Adapt them by passing
   `memory_factory=lambda: FakeMemory(q)` (import `FakeMemory` from `conftest` where needed):
1. `test_dream_commit_recovery_edges.py::test_new_insert_rolls_back_and_restores_ledger_images`
2. `test_dream_commit_recovery_edges.py::test_rollback_refresh_restores_previous_dense_vector`
   (pass the existing `memory` to the commit call as well as the rollback call)
3. `test_dream_runtime_audit.py::test_commit_insert_is_journaled_and_read_back`
With those three adapted, all Dream, LLM, commit and lineage unit tests pass.
2. Unit: the inserted payload's `text_lemmatized` equals the helper output.
3. Live (`tests/integration/test_dream_live.py`, OPERATOR): delete the `_HybridEmbedding`
   wrapper and pass the real `Memory` as `memory_factory`. After the merge commit, retrieve the
   Dream point with vectors and assert it has a non-empty `bm25` sparse vector.

### 4.4 B-4: LLM error handling (P1)

- Locations: `dream/llm.py` (`_bedrock_request`, `_http_json`, `StructuredLLM.call`) and
  `dream/runtime.py` (`_Runner.call`).
- Problems:
1. The repair retry tests `"validation" in type(exc).__name__.lower()`. That matches
   pydantic `ValidationError` (intended, design Section 10.3 item 3), but also botocore
   `ParamValidationError` and Bedrock `ValidationException`. The retry appends `str(exc)` to
   the prompt. botocore puts the offending request values into that text, so the prompt is
   copied into the next request and into the logs.
2. The ladder fallback searches `str(exc)` for words such as "tool" or "function". An
   exception that echoes the prompt can match ordinary memory text and push the call to a
   weaker output mode.
3. Bedrock `ClientError` and `BotoCoreError` are never mapped to `LLMProviderError`
   reasons, so auth and throttling errors become `StructuredOutputError`.
4. Design Section 10.3 item 9 and Section 14 item 4: an `llm-auth` or `llm-unreachable`
   failure disables that tier for the rest of the run, the run ends `PARTIAL`, and one line
   is logged. `_Runner.call` catches everything and moves on to the next unit, so bad
   credentials are retried once per cluster and per memory.
5. `_Runner.call` stores `str(exc)` in `errors[]` (kept in the ledger run summary) and in
   `dream.jsonl`.

Required change:

1. Repair retry only when `isinstance(exc, pydantic.ValidationError)`. Keep the limit of one.
2. For an `LLMProviderError` whose reason is `llm-auth`, `llm-throttled`, `llm-timeout` or
   `llm-provider-missing`: no repair and no ladder step, re-raise at once. All other
   exceptions keep the existing keyword fallback, so the existing capability-error test
(`RuntimeError("400 tool_choice is not supported")`) still passes.
3. In `_http_json`, use reason `llm-config` for HTTP 400 and 422. Today they fall through
   `map_error` to `llm-unavailable`, which hides capability errors among outages.
4. In `_bedrock_request`, wrap the call. Build the message from the error code and the
   service message only, and use `from None` so the original text is not chained:

```python
import botocore.exceptions as bexc

try:
    response = client.converse(**body)
except bexc.ClientError as exc:
    error = exc.response.get("Error", {})
    code = str(error.get("Code") or "ClientError")
    raise llm_provider.LLMProviderError(
        f"Bedrock {code}: {str(error.get('Message') or '')[:300]}",
        reason=_bedrock_reason(code)) from None
except bexc.BotoCoreError as exc:
    # Never use str(exc): ParamValidationError text contains the request values.
    raise llm_provider.LLMProviderError(
        f"Bedrock {type(exc).__name__}", reason=_botocore_reason(exc)) from None
```

`_bedrock_reason(code)`: `AccessDeniedException`, `UnrecognizedClientException`,
`ExpiredTokenException`, `UnauthorizedException` -> `llm-auth`; `ThrottlingException`,
`TooManyRequestsException`, `ServiceQuotaExceededException` -> `llm-throttled`;
`ModelTimeoutException` -> `llm-timeout`; `ValidationException` -> `llm-config`; anything
else -> `llm-unavailable`. `_botocore_reason(exc)`: `NoCredentialsError` and
`PartialCredentialsError` -> `llm-auth`; `ParamValidationError` -> `llm-config`;
`ConnectTimeoutError` and `ReadTimeoutError` -> `llm-timeout`; anything else ->
`llm-unavailable`.
5. In `_Runner`, keep a set of disabled tiers and a consecutive-failure counter per tier. In
   `call`, return `None` at once for a disabled tier. On an `llm-auth` error, disable the tier
immediately. On `llm-unavailable` or `llm-timeout`, disable it after 3 consecutive
failures (a success resets the counter). `map_error` returns `llm-unavailable` for any
unrecognized error, so a single transient failure must not disable a tier. Mark the run
partial, and log one `llm_tier_disabled` event.
6. Everything stored in `errors[]` or logged is passed through `memory_core.redact` and cut to
   300 characters.

Tests (`tests/unit/test_llm_smart.py`, `tests/unit/test_dream_runtime_audit.py`):

1. A fake sender raises an exception named `ParamValidationError` whose text contains a unique
   marker. Exactly one attempt is made, and no later message contains the marker.
2. A pydantic validation failure still gets exactly one repair call.
3. A plain `RuntimeError("400 tool_choice is not supported")` still walks the ladder.
4. A fake Bedrock client raising `ClientError` with code `AccessDeniedException` gives
   `LLMProviderError(reason="llm-auth")` whose message has the code and not the prompt text.
   `ThrottlingException` gives `llm-throttled`.
5. A tier whose client raises `llm-auth` is called once across five units. The run ends
   `PARTIAL`, and the log has exactly one `llm_tier_disabled` event. Three consecutive
   `llm-unavailable` errors disable the tier, and a success in between resets the count.
6. Neither `errors[]` nor the log contains the marker text or an `api_key=...` secret.

### 4.5 B-5: Apply result carries errors (P2)

- Location: `dream/runctl.py`, `run`.
- Problem: plan mode returns `errors`, `token_usage` and `antiborges`, but the apply return
  has none of them. A `PARTIAL` result gives no reason unless the log is read.
- Change: add `errors`, `llm_calls` and `token_usage` to the apply return, built from the
  same sanitized values as the run summary (B-4 item 6).
- Test: an apply run whose fake LLM fails returns `PARTIAL` and a non-empty `errors` list.

### 4.6 B-6: One Bedrock setup function (P2, optional)

- Why: the local fork has to apply Bedrock credential setup at every Bedrock entry point.
Dream builds its own client, so it missed that step (Bug 2). A shared function keeps any
such patch in one place. It also lets `dream run` work under the repo venv, which has no
`boto3`, as `build_llm` already does for capture.
- Change: add to `llm_provider.py`, with no credential logic in the common code:

```python
def prepare_bedrock(cfg) -> None:
    """Shared Bedrock client setup for capture (build_llm, memory) and Dream."""
    local_swap._inject_stack_path(cfg)  # noqa: SLF001 - documented stack seam
```

Call it inside the `provider == "aws_bedrock"` branch of `build_llm` and `memory`, and in
the Bedrock branch of `dream/llm.resolve_endpoint`.
- Test: with `mem0_install` set to a temp directory that contains `.venv/Lib/site-packages`,
  `resolve_endpoint(cfg, "fast")` for Bedrock puts that directory on `sys.path`.

### 4.7 B-7: Test and fixture repairs (P1)

1. `tests/smoke/test_fix_2026_12_11.py::test_s712_dedupe_merge_survivor_keeps_both_ranges`:
   give the stub config `reinforce=cfg.reinforce` and `shared_dir=cfg.shared_dir`. The stub
   stands in for `Config`, which now carries these attributes. Do not add fallback code to
   `dedupe.py` for configs that `Config` never produces.
2. Live fixtures (`test_dream_live.py`, `test_reinforce_live.py`):
1. Configure the LLM as provider `openai` with a dummy key and
   `openai_base_url` `http://127.0.0.1:9/v1`. No call is ever made, and the package is
   present in the stack. Do not use `ollama`.
2. Drop the scratch collection even when setup fails before `yield` (wrap the setup in
   `try/except` and clean up, then re-raise).
3. Add `pytest.importorskip("mem0")` and `pytest.importorskip("fastembed")`, so a venv
   without them skips instead of erroring.
4. Remove `_HybridEmbedding` (B-3).

## 5. Validation And Done Criteria
1. Every fix B-1 to B-5 and B-7 has a RED and a GREEN commit and an implementation log entry
   (B-6 only if adopted).
2. Unit, smoke and perf suites pass, apart from failures that also occur on the baseline
   commit and are already listed in the log.
3. OPERATOR checks, run by the user and not by the agent:
1. Run the live tests with a Python that has `mem0ai`, `fastembed` and `pytest`:

```powershell
python -m pytest tests\integration\test_reinforce_live.py tests\integration\test_dream_live.py -q
```

2. On a scratch collection with synthetic data and orientation enabled, `dream plan`
   returns `PLANNED`. `dream run` in apply mode returns `COMPLETED` with `llm_call` log
   entries and no `llm_error` entries.
3. After a commit that inserts a Dream point, retrieve that point from Qdrant with
   `with_vector=true` and confirm that its vector has a `bm25` entry.

## 6. Merge Back Into The Local Repository

When these fixes are merged into the local repository, use this guide:

1. B-1 and B-2 match the local fix lines. Take the upstream version. The local unit tests for
   them can stay.
2. B-3: take the upstream version of both hunks and delete the local `commit_core.point_vector`
   helper, because it reads Mem0 private members.
3. Bug 2 stays local. Keep the local `_configure_bedrock_auth(view)` call. If B-6 is adopted,
   move that call into the local body of `prepare_bedrock` and remove the line from
   `dream/llm.py`.
4. The local `Searcher.warm()` change stays local. The common `warm()` returns `None`.
5. The B-7 smoke and live-fixture changes match the local ones. Take the upstream version.
