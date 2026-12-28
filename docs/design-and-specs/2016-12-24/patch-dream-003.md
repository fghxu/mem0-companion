# Memory Dreaming Follow-up Patch After Live Verification (PATCH-DREAM-003)

## 1. Document Control

- Date: 2026-12-27.
- Baseline: branch `feature/dreaming-phase-1a` at `817ecdf` (PATCH-DREAM-002 implemented).
- Origin: the baseline was merged into a local repository and run against AWS Bedrock with the
  model `us.anthropic.claude-haiku-5-5`. That run found one blocker and two more problems.
  This document is the reviewed fix list. It is self-contained, because the local report is not
  in this repository.
- Authority: [the spec](./memory-dreaming-smart-runtime-recall-spec.md) wins over
  [the design](./mem0-dreaming-architecture-v3.md).
  [The previous patch](./memory-dreaming-live-bug-fix-patch.md) stays in force. This patch
  overrides it only where it says so.
- Reader: the coding agent. Read the whole document before starting.

### 1.1 Working rules

1. Stay on `feature/dreaming-phase-1a`. Never modify `adapter/core/` or a requirements file.
2. TDD per fix: a RED commit `test(fix-C<n>): ...`, then a GREEN commit `fix(C<n>): ...`.
  Never weaken an existing test.
3. After each fix, run these suites. Deselect the vendoring test, because it re-syncs
  `adapter/core` from the upstream checkout:

```powershell
python -m pytest tests\unit -q --deselect tests/unit/test_vendoring.py::test_ven_02_patch_block_appended_exactly_once
python -m pytest tests\smoke -q
python -m pytest tests\perf\test_orientation_latency.py -q
```

4. Run the unit suite once more in the venv that the README documents. It has pytest, pydantic
  and numpy, and no `mem0`, `fastembed` or `boto3`. A test may need those packages only if it
  uses `pytest.importorskip` (see C-5).
5. Unit tests use no real Qdrant, LLM or network. Items marked OPERATOR are run by the user.
6. Append each fix to `docs/2016-12-24/dreaming-implementation-log.md`.
## 2. Review Of The Local Verification

### 2.1 What was checked

1. On the review machine the baseline gives 1622 unit tests passed and 4 failed, smoke 177
  passed and perf 2 passed. Three failures are environmental and also fail on `master` there
  (`test_cfg_01_defaults`, `test_ins_09_what_if_prints_plan_and_writes_nothing`,
  `test_net_05b_blocked_recall_is_fast`). The fourth is new (C-5).
2. B-1 to B-5 and B-7 of PATCH-DREAM-002 are implemented as specified: valid Converse
  requests, cluster key unpacking, writes through `vector_store.insert`, safe error handling,
  apply diagnostics and the fixture repairs.
3. The local report lists three findings. All three were re-checked against `817ecdf`.

### 2.2 The three local findings

1. Finding 1, blocker: Bedrock rejects `temperature`. Confirmed and reproduced offline with a
  Bedrock stand-in that refuses any request carrying `inferenceConfig.temperature`: 5 of 5
  calls failed, 5 requests were sent, and the tier was not disabled.
- The cause is B-1 item 2 of PATCH-DREAM-002. The pre-patch code never sent `temperature` to
  Bedrock. The default `llm.temperature` is 0.1, and config validation does not allow null
  for `llm`, so every Bedrock call now carries it. Newer Claude models answer with
  "`temperature` is deprecated for this model."
- The test that was added checks AWS's request schema, which allows `temperature`, so it
  cannot see a model-level rejection. Fix: C-1.
2. Finding 2: the error message is lost. Confirmed and reproduced: `errors[0]` is exactly
  `LLMProviderError (llm-config)`.
- B-4 item 6 said to redact and cut the text. The implementation drops the text of every
  exception, and five tests pin that (see C-2). Dropping foreign exception text is right,
  because botocore echoes the whole prompt. It is too strict for provider errors that Dream
  builds itself, which is why finding 1 could not be diagnosed from the log. Fix: C-2.
3. Finding 3: the consolidation prompt does not list the allowed categories. Confirmed. Stage 9
  rejects any category outside `categories.SEARCHABLE`, the prompt names none, and the schema
  accepts any string. The rejection also drops the two archives of the same atomic group.
  That part is intended behavior. Fix: C-3.
### 2.3 Found during this review

1. The one repair retry carries no information. It appends `Validation error: ValidationError`,
  because `_diagnostic` keeps only the exception class name. Fix: C-2.
2. On the OpenAI dialect the `json_object` rung sends no schema and never contains the word
  "JSON". OpenAI refuses `json_object` mode without that word. This predates PATCH-DREAM-002.
  Fix: C-4.
3. `test_dream_insert_uses_mem0_lemmatized_text` imports `mem0`, so it fails in the documented
  test venv. Fix: C-5.

### 2.4 Local-only items

These need no upstream change: the `llm.aws_bearer_token_env` call in `resolve_endpoint`, the
`Searcher.warm()` change, and the local workaround for finding 1 (it retries every call once
without `temperature`; C-1 replaces it).

## 3. Fix Order

1. P0, blocks every real Bedrock run on newer models: C-1.
2. P1: C-2, C-3.
3. P2: C-4, C-5.

## 4. Fixes

### 4.1 C-1: Stop sending a temperature the model refuses (P0)

- Locations: `dream/llm.py` (`_bedrock_request`, `_http_json`, `StructuredLLM`) and
  `dream/runtime.py` (`_Runner`).
- Design: Section 10.3 rule 2 already remembers a capability rejection per endpoint "for the
  rest of the run". A rejected `temperature` is one more capability error with the same memory.
  The first request still carries `temperature`, so models that accept it keep the configured
  value.

Required change:
1. Add a provider error that carries allowlisted facts, and the helpers that fill it. Put this
  in `dream/llm.py`:

```python
class ProviderError(llm_provider.LLMProviderError):
    """Provider failure with prompt-safe diagnostics: no free text."""

    def __init__(self, message, *, reason, code="", params=()):
        super().__init__(message, reason=reason)
        self.code = code          # provider error code, or "http-<status>"
        self.params = tuple(params)  # known request parameters the message names

_PARAM_ALIASES = {
    "temperature": "temperature", "top_p": "top_p", "top_k": "top_k",
    "max_tokens": "max_tokens", "max_completion_tokens": "max_completion_tokens",
    "tool_choice": "tool_choice", "toolchoice": "tool_choice",
    "tools": "tools", "toolconfig": "tools",
    "response_format": "response_format", "json_schema": "json_schema",
    "reasoning": "reasoning",
}
_CODE_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]{2,63}$")

def _rejected_params(text: str) -> tuple[str, ...]:
    low = str(text or "").lower()
    found = []
    for name, canonical in _PARAM_ALIASES.items():
        pattern = r"(?<![a-z0-9_])" + re.escape(name) + r"(?![a-z0-9_])"
        if canonical not in found and re.search(pattern, low):
            found.append(canonical)
    return tuple(found)

def _safe_code(value) -> str:
    text = str(value or "")
    return text if _CODE_RE.match(text) else ""
```

2. Raise `ProviderError` instead of `LLMProviderError` in two places. Keep the reasons and the
  message text exactly as they are today:
- `_bedrock_request`, the `ClientError` branch: `code=_safe_code(code)` and
  `params=_rejected_params(message)`, where `message` is the service message.
- `_http_json`, the `HTTPError` branch: `code=f"http-{exc.code}"` and
  `params=_rejected_params(detail)`, where `detail` is the response body.
3. In `StructuredLLM`:
1. Add `self.send_temperature = True` and `self.temperature_dropped = False` to `__init__`.
2. Build the request with `temperature` only when
  `self.send_temperature and self.endpoint.temperature is not None`. A `None` temperature
  then sends no key at all (today the OpenAI dialect would send `null`).
3. Make this the first branch of `except Exception as exc`, before every other branch:

```python
if (
    self.send_temperature and "temperature" in request
    and isinstance(exc, ProviderError)
    and exc.reason == "llm-config" and "temperature" in exc.params
):
    self.send_temperature = False
    self.temperature_dropped = True
    continue
```

4. In `_Runner`, log `llm_temperature_dropped` once per tier. Keep a `temperature_logged` set,
  and call a small helper on both the success path and the failure path of `call`:

```python
def _note_client(self, tier: str) -> None:
    client = self.clients.get(tier)
    if getattr(client, "temperature_dropped", False) and tier not in self.temperature_logged:
        self.temperature_logged.add(tier)
        self.log("llm_temperature_dropped", tier=tier)
```

5. Add one sentence to design Section 10.3 rule 2: a 400, a 422 or a Bedrock
  `ValidationException` that names `temperature` stops sending it to that tier for the rest of
  the run, and the call is retried at once without using a rung or a repair.

Rules:

1. The drop happens at most once per `StructuredLLM`, which means once per tier per run. It
  costs one rejected request per tier per run.
2. The retry does not consume the repair attempt or a ladder step.
3. A rejection that persists after the drop is raised as an ordinary error. It cannot loop.
4. Only `llm-config` rejections count. A throttling or auth error whose text mentions
  `temperature` does not trigger the drop.
5. A dropped temperature is not an error: it adds nothing to `errors[]` and does not mark the
  run `PARTIAL`.

Tests (`tests/unit/test_llm_smart.py`, `tests/unit/test_dream_runtime_audit.py`):

1. Behavior, the test that was missing. A fake Bedrock client whose `converse` raises
  `ClientError` with code `ValidationException` and message "`temperature` is deprecated for
  this model." for any request that has `inferenceConfig.temperature`, and succeeds otherwise.
  Through `_Runner.call`, five calls all succeed, the client saw 6 requests, only the first
  carried `temperature`, `errors` is empty, `partial` is false, and there is exactly one
  `llm_temperature_dropped` event.
2. The same client rejects every request. One call raises `ProviderError` after exactly two
  requests.
3. A rejection that names `top_p` does not drop `temperature`.
4. A `ProviderError` with reason `llm-throttled` and `params=("temperature",)` does not drop it.
5. An endpoint with `temperature=None` sends no `temperature` key (OpenAI dialect and Bedrock).
6. `_rejected_params`: finds `temperature` and maps `toolChoice` to `tool_choice`, ignores
  `temperatures` and `my_temperature`, and is case-insensitive. `_safe_code` rejects text with
  spaces and text longer than 64 characters.
7. `_http_json` with a 400 body that names `temperature` gives `code == "http-400"` and
  `params == ("temperature",)`.
8. The existing `test_bedrock_request_matches_converse_service_model` is unchanged.
### 4.2 C-2: Diagnostics that identify the failure without leaking the prompt (P1)

- Location: `dream/llm.py` (`_diagnostic`, the repair retry in `StructuredLLM.call`).
- Problems:
  1. `_diagnostic` keeps only the exception class and reason, so `errors[]` and `dream.jsonl`
    say `LLMProviderError (llm-config)` and nothing else.
  2. The repair retry appends that same string, so the model is told only "ValidationError".

The rule stays as the implementation has it: free text from an exception is never stored.
Provider messages can echo the request. This is safe only when the stored text is made of
allowlisted parts. The parts are the exception class, the reason, a provider code that matches
`_CODE_RE`, and the names of known request parameters (`ProviderError.params` from C-1).

Required change:

1. Replace the exception branch of `_diagnostic`:

```python
def _diagnostic(value) -> str:
    if isinstance(value, BaseException):
        parts = [str(getattr(value, "reason", "") or "")]
        if isinstance(value, ProviderError):
            parts.append(value.code)
            if value.params:
                parts.append("rejected: " + ", ".join(value.params))
        detail = "; ".join(part for part in parts if part)
        label = type(value).__name__
        return (f"{label} ({detail})" if detail else label)[:300]
    ...  # the string branch is unchanged
```

For the failure in the local report this gives
`ProviderError (llm-config; ValidationException; rejected: temperature)`. A plain
`LLMProviderError` keeps today's `LLMProviderError (llm-auth)`.
2. Give the repair retry the location and the rule of each error, and never the input. Read
  only `loc` and `msg` of each item, because `input` echoes the model output:
```python
def _validation_detail(exc: ValidationError) -> str:
    items = exc.errors(include_url=False, include_context=False)
    return "; ".join(
        f"{'.'.join(str(part) for part in item.get('loc') or ())}: {item.get('msg')}"
        for item in items[:5]
    )[:600]
```

Replace `"\nValidation error: " + _diagnostic(exc)` with
`"\nYour previous reply was invalid: " + _validation_detail(exc)`. For a wrong category
the model now reads `categories.0: Input should be 'project_knowledge', ...`.
3. Do not store the text of `str(exc)` anywhere. These tests pin that rule and must pass with no
edit: `test_runner_disables_auth_tier_and_sanitizes_errors`,
`test_run_partial_summary_contains_sanitized_errors`,
`test_runner_sanitizes_arbitrary_exception_text`, `test_run_failure_log_is_sanitized` and
`test_bedrock_errors_have_safe_provider_reasons`.

Tests (`tests/unit/test_llm_smart.py`, `tests/unit/test_dream_runtime_audit.py`):

1. `_diagnostic(ProviderError(..., reason="llm-config", code="ValidationException",
  params=("temperature",)))` equals
  `ProviderError (llm-config; ValidationException; rejected: temperature)`.
2. A provider message that echoes a unique marker and names `top_p`: `errors[]`, the run
  summary and `dream.jsonl` contain `rejected: top_p` and not the marker.
3. A plain `LLMProviderError` with a marker and `api_key=...` in its text still stores only
  `LLMProviderError (llm-auth)`.
4. The repair request after an invalid category contains `categories.0: Input should be`, lists
  the allowed values, and does not contain the invalid value (use a unique marker as the
  value).

### 4.3 C-3: Name the allowed categories (P1)

- Locations: `dream/models.py`, `dream/prompts.py`.
- Problem: see 2.2 item 3. In one real run Stage 9 rejected a consolidation as
  `invalid-category`, and its two archives with it.
Required change:

1. In `models.py`, define one literal and use it for every category field. It must equal
  `categories.USER_WRITABLE`:

```python
DomainCategory = Literal[
    "project_knowledge", "decisions_and_constraints", "workflows",
    "problems_and_fixes", "results", "personal_profile",
]
```

Use `DomainCategory` for `SynthesisProposal.domain_category` and
`CategoryAssignment.category` (both repeat this literal today), and change
`ConsolidationProposal.categories` from `list[str]` to
`list[DomainCategory]` (still `max_length=2`). The tool schema now carries the enum, and a
bad value fails Pydantic validation first. That gives the repair retry of C-2 a chance to fix
it. Leave Stage 9 and its `invalid-category` rule unchanged.
2. In `prompts.py`, list the values wherever a category is chosen:
- `3.consolidate`: replace "At most 2 categories and 8 tags." with
  "categories: zero to two of project_knowledge, decisions_and_constraints, workflows,
  problems_and_fixes, results, personal_profile. Never invent a category." and a separate
  line "At most 8 tags.".
- `5.synthesis` and `5.refresh`: replace "domain_category is one of the allowed values."
  with the same six names.
- `6.procedure`: add "domain_category is workflows or problems_and_fixes.".

Tests (`tests/unit/test_dream_prompts.py`, `tests/unit/test_llm_smart.py`):

1. `set(typing.get_args(models.DomainCategory)) == set(categories.USER_WRITABLE)`.
2. `ConsolidationProposal` accepts each of the six values, and rejects `"debugging"` and a
  list of three.
3. The `3.consolidate`, `5.synthesis`, `5.refresh` and `7A.categories` templates each contain
  all six values. The `6.procedure` template contains both of its values.
4. The JSON schema of `ConsolidationProposal` has an `enum` on `categories.items`.
5. A fake LLM returns `categories=["debugging"]` and then `["workflows"]`. The call succeeds on
  the second reply, which is the repair retry.

### 4.4 C-4: The `json_object` rung always carries the schema (P2)

- Location: `dream/llm.py`, `StructuredLLM.call`, the final `else` branch.
- Problem: the instruction "Reply with one JSON object that matches this schema: ..." is added
  only when the provider is not `openai`. On the OpenAI dialect the model gets neither the
  schema nor the word "JSON", and OpenAI answers a `json_object` request without that word
  with a 400.
- Change: add the instruction for every provider, once, so that repair loops do not append it
  again:

```python
else:
    request["response_format"] = {"type": "json_object"}
    if "Reply with one JSON object" not in messages[-1]["content"]:
        messages[-1]["content"] += (
            "\nReply with one JSON object that matches this schema: " + json.dumps(schema)
        )
```

- Update design Section 10.3 item 4, which says that only other dialects get the instruction.

Tests (`tests/unit/test_llm_smart.py`):

1. Provider `openai`, `structured_mode="json_object"`: the user message contains the
  instruction and a property name of the schema.
2. After a first invalid reply (repair retry), the instruction appears exactly once.

### 4.5 C-5: Make the lemmatizer test hermetic (P2)

- Location: `tests/unit/test_dream_runtime_audit.py`,
  `test_dream_insert_uses_mem0_lemmatized_text`.
- Problem: it runs `from mem0.utils import lemmatization`, so it fails in the README venv.
- Change: the test checks Dream's wiring, not Mem0, so stub the modules in `sys.modules` with
`monkeypatch.setitem` instead of importing them. Build `mem0`, `mem0.utils` and
`mem0.utils.lemmatization` as `types.ModuleType` objects, give the last one a
`lemmatize_for_bm25` that returns `"running test"`, and keep the assertions. Do not use
`importorskip`, which would skip the wiring check on the venv that most developers use.
- Check: the test passes in a venv with only pytest, pydantic and numpy.

## 5. Alternatives Considered

1. Never send `temperature` to Bedrock. Rejected: it ignores the configured value on models that
  accept it. Capture, which goes through Mem0's own Converse code, sends it too.
2. A config switch such as `llm.send_temperature`. Rejected: `llm.temperature` cannot be null
  today, so the switch is new surface, and every user would need to know which models refuse.
3. Remember the rejection across runs. Rejected: it adds stored state to save one rejected
  request per tier per run.
4. Store the provider message, redacted and cut to 300 characters, behind a debug flag.
  Rejected for now: the allowlist gives the signal that was missing (the rejected parameter),
  and a full message can be read by calling `_bedrock_request` directly, as the local run did.

## 6. Validation And Done Criteria

1. C-1 to C-5 each have a RED and a GREEN commit and an implementation log entry.
2. Unit, smoke and perf suites pass, apart from failures that also occur on the baseline and
  are already listed in the log. The unit suite passes in the README venv (working rule 4).
3. The design is updated for C-1 and C-4 (one sentence each). A note in the implementation
  log records the diagnostic rule of C-2.
4. OPERATOR checks, run by the user:
1. On a model that refuses `temperature`, run `dream plan` and then `dream run`. The log
  shows one `llm_temperature_dropped` event per tier and no `llm_error` events.
2. Provoke a failure, for example a wrong model id. `errors[]` and `dream.jsonl` show a line
  like `ProviderError (llm-config; ValidationException)` and no prompt text.
3. Over a real run that reaches Stage 3, no consolidation is rejected as `invalid-category`.

## 7. Merge Back Into The Local Repository

1. Take the upstream version of `dream/llm.py` for C-1 and C-2. Delete the local workaround for
  finding 1, because it retries every call once and C-1 replaces it.
2. Keep the local `aws_bearer_token_env` call in `resolve_endpoint`. It does not overlap with
  these changes.
3. Keep the local `Searcher.warm()` change. It stays local.
4. After the merge, repeat the real Bedrock `dream plan` and `dream run`. Expect one
  `llm_temperature_dropped` event per tier and no `llm_error` events.
