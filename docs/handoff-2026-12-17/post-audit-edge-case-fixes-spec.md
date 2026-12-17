# Post-Implementation Audit & Live-Install Edge-Case Fixes Specification

**Target Baseline:** `origin/master` @ `4a64c72` (`feat: recall-fidelity Phases 1-5`)

**Scope:** 6 surgical post-audit & live-install edge-case fixes (`EC-1`–`EC-6`) with red/green TDD regression tests (`T-EC-01`–`T-EC-07`).

**Companion TDD plan:** `tests/acceptance/tdd-test-cases-edge-case-fixes.md` is the authoritative test-case breakdown (exact fixture shapes, assertions, and optional node-based JS check). Implement red/green from that file; this spec is the requirement source.

**Constraints:**

- Generic and machine-independent (no hardcoded OS usernames, hostnames, or drive paths).
- Preserve all existing unit tests (`python -m pytest tests/unit -q`), including `TC-PI-06`, `TC-PI-07`, `test_rec_06`, `test_ond_02`, and `TC-INS-07` (`test_ins_07_param_and_doc_lists_match_both_ways` — do **not** add new PowerShell `param(...)` switches to `scripts/install.ps1` or `scripts/uninstall.ps1`; `install.py` CLI flags are fine).
- Never read or mutate live `~/.mem0`, `~/.claude/settings.json`, or installed VS Code extension files in tests (always use `tmp_path`; `monkeypatch` env vars when isolating `home`).
- Known pre-existing environment failures on this machine — do **not** fix or work around; report only: `tests/unit/test_install_driver_contract.py::test_ins_09_what_if_prints_plan_and_writes_nothing` (Application Control blocks `C:\git\ad-hoc\mem0-install\.venv\Scripts\python.exe` at `scripts/install.ps1:93`) and the intermittent `tests/unit/test_mcp_audit.py::test_two_writers_no_interleaving` flake under load (passes in isolation). The baseline full suite at `4a64c72` is **1002 passed, 1 failed (test_ins_09), 1003 collected**; after adding the new tests everything except `test_ins_09` must pass.
- Do not modify `C:\git\github\mem0-oss` (read-only upstream mirror), `img/`, `New folder/`, or the handoff/TDD docs. Do not commit unless asked; leave changes in the working tree.
- Line numbers below refer to `4a64c72`; locate symbols by name if they shift slightly.

## Summary Matrix

| ID | File (`origin/master` @ `4a64c72`) | Defect Found During Code Review / Live Host Testing | Required Test ID |
| --- | --- | --- | --- |
| EC-1 | `adapter/mem0_adapter/parsers/codex.py` (L80–84, L150–192) | `response_item.payload.id` (`msg_*` / `fc_*`) overwrites `session_meta.payload.id` (the real session UUID); direct `type == "message"` lines do not flatten list `content` blocks; non-dict `payload` is unguarded. | `T-EC-01` (`tests/unit/test_parsers.py`) |
| EC-2 | `scripts/patch_copilot_gateway.py` (L318–320) | `_RESPONSES` and `_STREAM_RESPONSES` track only scalar `lastCallId`, breaking parallel Codex tool calls (`call_1`, `call_2` → `output_1`, `output_2`) and leaving orphan `function_call` items as unpaired `LanguageModelToolCallPart` (which `vscode.lm` rejects with HTTP 400). | `T-EC-02` (`tests/unit/test_patch_copilot_gateway.py`) |
| EC-3 | `adapter/mem0_adapter/llm_provider.py` (L499–512) | `_suppress_bedrock_test_connection` monkeypatches `AWSBedrockLLM._test_connection` at the class level without saving the original method, so a subsequent `verify_connection=True` call in the same process stays stuck as a no-op. | `T-EC-03` (`tests/unit/test_llm_provider_logic.py`) |
| EC-4 | `adapter/mem0_adapter/conversation_mcp.py` (L395–397) | `call_memory_search` calls `_memory_row(m, ctx)` directly without `_with_registry_provenance(m, ctx)` (unlike `call_memory_list` at L588), dropping registry-authoritative `tags` and sibling-registry session metadata when absent from the Qdrant payload. | `T-EC-04` (`tests/unit/test_memory_crud.py`) |
| EC-5 | `adapter/mem0_adapter/transcript.py` (L69–94, L160–165) | `_claude_code_hit` and `_codex_hit` hardcode `os.path.expanduser("~")` instead of honoring `resolve(..., home=..., platform=...)` via `platforms._home(home_s, platform)` when `CLAUDE_CONFIG_DIR` / `CODEX_HOME` env vars are unset. | `T-EC-05` (`tests/unit/test_transcript_resolve.py`) |
| EC-6 | `adapter/mem0_adapter/install.py` (L974–994, L1359–1363, L1612–1613) & `scripts/install.ps1` (L80–87, L278–280) | Under `-Harness all`: (a) brand-new sibling dirs (`claude-code-plugin`, `codex-plugin`) do not inherit shared `stack_topology`/`llm`/`user_id` from the primary `$DataDir\config.json`, and (b) `copilot-cli` runs after `vscode` on the shared `$DataDir\config.json` and overwrites `host: "vscode"` / `source_agent: "vscode-copilot"` with `"copilot-cli"`. | `T-EC-06` (`tests/unit/test_install.py`), `T-EC-07` (`tests/unit/test_install_harnesses.py`) |

## Detailed Specifications

### EC-1 — Preserve `session_meta.payload.id` & Unify Block Flattening in `parsers/codex.py`

**Problem (`adapter/mem0_adapter/parsers/codex.py:80-84, 150-192`):** In real Codex CLI `rollout-<ts>-<uuid>.jsonl` files, line 1 is `{"type": "session_meta", "payload": {"id": "<real-session-uuid>", "cwd": "..."}}`, followed by `response_item` lines carrying per-item IDs such as `{"type": "response_item", "payload": {"type": "message", "id": "msg_123", ...}}` and `{"type": "response_item", "payload": {"type": "function_call", "id": "fc_456", ...}}`. Because line 80 evaluates `(obj.get("payload") or {}).get("id")` before `or session_id` on every line regardless of `obj["type"]`, the real session UUID is overwritten by `"msg_123"` / `"fc_456"`. Additionally, direct `type == "message"` lines at line 161 still run `str(ev.get("content") or "")` instead of flattening block lists.

**Required Fix:**

1. In `parse(...)` (`codex.py:80-84`), guard `isinstance(raw_payload, dict)` and restrict `payload.get("id")` to `obj.get("type") == "session_meta"` (and ignore top-level `obj.get("id")` on `response_item` / `event_msg` envelopes). A non-dict/null `payload` must never raise — treat it as `{}`.

   ```python
   etype = obj.get("type")
   raw_payload = obj.get("payload")
   payload = raw_payload if isinstance(raw_payload, dict) else {}
   if etype == "session_meta" and payload.get("id") and session_id is None:
       session_id = str(payload["id"])
   elif session_id is None:
       fallback = obj.get("session_id") or (
           obj.get("id") if etype not in ("response_item", "event_msg") else None
       )
       if fallback:
           session_id = str(fallback)
   workspace_path = obj.get("cwd") or payload.get("cwd") or workspace_path
   selected_model = obj.get("model") or payload.get("model") or selected_model
   ```

   - `session_meta.payload.id` (the real session UUID) is authoritative for `session_id`. Once a session id is set (from `session_meta.payload.id` or the first non-envelope fallback), later lines must **not** overwrite it — in particular `response_item.payload.id` (`msg_*`/`fc_*`), `event_msg` ids, and later top-level `obj["id"]` values are ignored. When no `session_meta` exists, the existing fallbacks (`obj.get("session_id")`, then a non-envelope `obj.get("id")`, then `target.stem` at line 89) stay unchanged.
   - `session_start` keeps the earliest timestamp logic unchanged (line 78-79).
   - `payload.get("cwd")` / `payload.get("model")` extraction stays as today (e.g. `turn_context.payload.cwd/model`), only the dict guard and `id` restriction change.

2. Extract a shared helper `_content_text(content) -> str` used by both direct `etype == "message"` lines and unwrapped `etype in ("response_item", "event_msg")` message payloads. Also guard the unwrap itself (`isinstance(raw_inner, dict)` before `dict(raw_inner)`); a non-dict/list/null `payload` on those envelopes must be ignored without raising.

   ```python
   def _content_text(content) -> str:
       if isinstance(content, str):
           return content
       if isinstance(content, list):
           parts = [
               str(block.get("text") or "")
               for block in content
               if isinstance(block, dict)
               and block.get("type") in ("input_text", "output_text", "text")
           ]
           return "\n".join(p for p in parts if p)
       return "" if content is None else str(content)
   ```

   - `etype == "message"`: `content = _content_text(ev.get("content"))` (same user/assistant record shape as today, so the existing `codex_jsonl_sample.jsonl` fixture still yields `"We decided to use exponential backoff."` / `"I will cap it at five seconds."`).
   - `etype in ("response_item", "event_msg")`: `raw_inner = ev.get("payload"); inner = dict(raw_inner) if isinstance(raw_inner, dict) else {}`; if `inner.get("type") == "message"`, keep the outer-timestamp propagation and set `inner["content"] = _content_text(inner.get("content"))` before recursing into `_records([inner])`.
   - Unknown block types are ignored; `None` -> `""`; non-string/list scalars -> `str(content)`.

### EC-2 — Coalesce Parallel Tool Calls & Downgrade Orphans in `scripts/patch_copilot_gateway.py`

**Problem (`scripts/patch_copilot_gateway.py:318-320`):** In `_RESPONSES` and `_STREAM_RESPONSES`, input conversion tracks a single `let lastCallId = null` and pushes a separate `Assistant([new __VSC__.LanguageModelToolCallPart(...)])` per `function_call`. When Codex issues parallel tool calls (`function_call` `call_1`, `function_call` `call_2`, followed by `function_call_output` `call_1`, `function_call_output` `call_2`):

1. `lastCallId` becomes `"call_2"`, so `output` for `"call_1"` fails `cid === lastCallId`.
2. `Assistant([ToolCallPart(call_1)])` is not immediately followed by a `User([ToolResultPart(call_1)])`, causing VS Code's `vscode.lm` API to reject the request with HTTP 400 (`tool_call_ids did not have response messages`).
3. An orphan `function_call` (e.g. after context truncation or cancellation) with no matching `function_call_output` also leaves an unpaired `LanguageModelToolCallPart`.

**Required Fix:** In both `_RESPONSES` (input array variable `r`, output message list `i`) and `_STREAM_RESPONSES` (input array variable `s`, output message list `f`), remove the scalar `lastCallId` pairing logic and replace `for(let item of arr)` with an index loop `for(let idx=0; idx<arr.length; idx++){let item=arr[idx];let t=item.type; ...}`. Keep the existing message/system/developer/assistant branches and `e.tools`/`tool_choice` mapping unchanged. Substitute `arr` = `r`/`s` and `msgs` = `i`/`f` in the following pseudocode (shown for `_RESPONSES`):

```js
if (t === "function_call") {
  let calls = [];
  let j = idx;
  while (j < arr.length && arr[j] && arr[j].type === "function_call") {
    let it = arr[j];
    let args = it.arguments ?? "";
    let cid = it.call_id || it.id || "";
    let parsed = typeof args === "string"
      ? (() => { try { return JSON.parse(args || "{}"); } catch { return {}; } })()
      : args;
    let raw = typeof args === "string" ? args : JSON.stringify(args ?? {});
    calls.push({ cid, name: it.name || "", parsed, raw });
    j++;
  }
  let outs = [];
  let k = j;
  while (k < arr.length && arr[k] && arr[k].type === "function_call_output") {
    let it = arr[k];
    let out = it.output ?? "";
    let outStr = typeof out === "string" ? out : this.flattenMessageContent(out);
    outs.push({ cid: it.call_id || "", text: outStr });
    k++;
  }
  let callIds = new Set(calls.map(x => x.cid).filter(Boolean));
  let outIds = new Set(outs.map(x => x.cid).filter(Boolean));
  let allPaired = calls.length > 0
    && calls.every(x => x.cid && outIds.has(x.cid))
    && outs.every(x => x.cid && callIds.has(x.cid));
  if (allPaired) {
    msgs.push(__VSC__.LanguageModelChatMessage.Assistant(
      calls.map(x => new __VSC__.LanguageModelToolCallPart(x.cid, x.name, x.parsed))));
    msgs.push(__VSC__.LanguageModelChatMessage.User(
      outs.map(x => new __VSC__.LanguageModelToolResultPart(x.cid, [
        new __VSC__.LanguageModelTextPart(this.redactPromptString(String(x.text)))
      ]))));
    idx = k - 1;                 // loop increment lands on k (first unconsumed item)
  } else {
    for (let c of calls) {
      msgs.push(__VSC__.LanguageModelChatMessage.Assistant(this.redactPromptString(
        `[Tool Call ${c.name}(${c.cid || "unknown"})]: ${c.raw}`)));
    }
    idx = j - 1;                 // loop increment lands on j (first trailing output / next item)
  }
  continue;
}
if (t === "function_call_output") {
  let out = item.output ?? "";
  let outStr = typeof out === "string" ? out : this.flattenMessageContent(out);
  let cid = item.call_id || "";
  msgs.push(__VSC__.LanguageModelChatMessage.User(this.redactPromptString(
    `[Tool Output (${cid || "unknown"})]: ${outStr}`)));
  continue;
}
```

Exact requirements and gotchas:

- **Remove the stale scalar pairing:** do not read or update `lastCallId` anywhere; delete its declaration and its uses in the `function_call`/`function_call_output` branches. The remaining `else if (t === "message" || !t)` branch and all other branches keep their current behavior.
- **Index advancement (both branches):** `j` is the index immediately after the consecutive `function_call` run; `k` is the index immediately after the consecutive `function_call_output` run that immediately follows `j`. Paired groups consume both runs via `idx = k - 1`; unpaired groups consume the call run via `idx = j - 1` so the loop's `idx++` lands on the first trailing output (or the next non-call item). Do **not** use `idx--` at the current item — that would re-process the same item (infinite loop). Never emit a `LanguageModelToolCallPart` for an unpaired call.
- **Standalone/orphan `function_call_output`:** unconsumed outputs (trailing outputs after a downgraded call group, outputs with no preceding call, outputs whose `call_id` is missing) must hit the `[Tool Output (...)]` user-text fallback above. Keep the exact literal `[Tool Output (` in the source (existing `T-GW-06` asserts it) and add the literal `[Tool Call `.
- **Pairing rule:** `allPaired` requires every call in the run to have a non-empty `cid` present in `outs`, and every output in the trailing run to have a non-empty `cid` present in `calls`. Partial/extra/missing ids downgrade the whole call group to `[Tool Call ...]` text, and all associated/trailing outputs fall back to `[Tool Output ...]` text.
- **Preserve conversions:** argument parsing keeps the `JSON.parse(args || "{}")` try/catch fallback `{}`; non-string `arguments` pass through as today; `outStr` uses `this.flattenMessageContent(out)` for non-string outputs; `this.redactPromptString` is applied to ToolResultPart text, `[Tool Output ...]` text, and downgraded `[Tool Call ...]` text. Tool constructors (`LanguageModelToolCallPart`, `LanguageModelToolResultPart`, `LanguageModelTextPart`) are unchanged.
- **Output side unchanged:** non-streaming `output` items and streaming SSE emissions (`response.output_item.added`, `response.function_call_arguments.*`, `response.output_item.done`, `response.completed`) keep their current behavior.
- Both templates are raw one-line JS strings in Python; preserve `node --check` validity after `patch_bundle(FIXTURE)` and after patching the real 2.15.2 bundle in memory.

### EC-3 — Reversible `_suppress_bedrock_test_connection` in `adapter/mem0_adapter/llm_provider.py`

**Problem (`adapter/mem0_adapter/llm_provider.py:499-512`):** `_suppress_bedrock_test_connection(cfg)` mutates `AWSBedrockLLM._test_connection` on the class without saving the original method. If a process first constructs an `aws_bedrock` LLM with default `verify_connection` (`False`/unset) and later constructs one with `cfg.llm["verify_connection"] = True`, line 499 (`if cfg.llm.get("verify_connection") is True: return`) returns early while `AWSBedrockLLM._test_connection` is still `_noop`.

**Required Fix:**

```python
def _suppress_bedrock_test_connection(cfg: Config) -> None:
    try:
        from mem0.llms.aws_bedrock import AWSBedrockLLM  # noqa: PLC0415 - Lazy by design
    except Exception:  # pragma: no cover - mem0 not importable in this env
        return
    if not hasattr(AWSBedrockLLM, "_orig_test_connection"):
        AWSBedrockLLM._orig_test_connection = AWSBedrockLLM._test_connection  # type: ignore[attr-defined]
    if cfg.llm.get("verify_connection") is True:
        AWSBedrockLLM._test_connection = AWSBedrockLLM._orig_test_connection  # type: ignore[attr-defined]
        return
    if getattr(AWSBedrockLLM._test_connection, "_mem0_companion_suppressed", False):
        return

    def _noop(self):  # noqa: ANN001 - mirrors the upstream no-arg method
        return None

    _noop._mem0_companion_suppressed = True  # type: ignore[attr-defined]
    AWSBedrockLLM._test_connection = _noop
```

Implementation notes:

- Import `AWSBedrockLLM` **before** the `verify_connection is True` branch (the current early return at line 499 skips the import and therefore cannot restore a method suppressed earlier in the same process). If the import fails, return silently as today.
- Save `_orig_test_connection` only once (`if not hasattr(AWSBedrockLLM, "_orig_test_connection")`) and never overwrite it with `_noop`; restoring assigns `AWSBedrockLLM._orig_test_connection` back. Keep the `_mem0_companion_suppressed` idempotence guard on `_noop`.
- The call sites (`_build_memory` before `Memory.from_config`, `build_llm` before `LlmFactory.create`) already call `_suppress_bedrock_test_connection(cfg)`; no call-site change is needed.
- `tests` for this toggle should use `llm_provider.build_llm` (it constructs a fresh LLM each call). `memory(cfg)`'s `_MEM0_MEMORY_CACHE` key does not include `verify_connection` and is out of scope for EC-3; note it in the report rather than adding a new cache dimension unless a test fails.

### EC-4 — Registry Provenance & Tag Enrichment on `call_memory_search` (`conversation_mcp.py`)

**Problem (`adapter/mem0_adapter/conversation_mcp.py:395-397`):** `call_memory_list` (line 588) enriches each item via `_memory_row(_with_registry_provenance(m, ctx), ctx)`, whereas `call_memory_search` (line 397) calls `_memory_row(m, ctx)` directly. When tags exist in `provenance.db` (`memories.tags_json`) but are absent on the Qdrant payload (for example after a best-effort payload patch failure in `memory_update`, or when resolving sibling-harness `host`/`workspace_path`/`session_start`), `memory_search` omits them.

**Required Fix (`conversation_mcp.py:395-397`):**

```python
memories = getattr(result, "memories", None) or []
return {"query": query, "count": len(memories),
        "memories": [_memory_row(_with_registry_provenance(m, ctx), ctx)
                     for m in memories]}
```

Implementation notes:

- `_with_registry_provenance` already copies `m["metadata"]`, looks up `ctx.registry.session_for_memory(memory_id)` inside `try/except`, fills missing `machine`/`session_id`/`host`/`workspace_path`/`project_id`/`session_start`, and copies registry `tags` only when payload `metadata["tags"]` is empty. Payload tags therefore still win over registry tags when both exist; no change to `_with_registry_provenance` is required.
- Do not change `_memory_row` itself or the `call_memory_list` path; this is only a missing enrichment call in `call_memory_search`.
- `provenance.memories` has an FK to `sessions`, so any test that calls `registry.link_memory(...)` for a synthetic memory must create a session row first (existing `test_memory_crud.py::link` helper does this).

### EC-5 — Honor Explicit `home` / `platform` in `transcript.py` Claude & Codex Discovery

**Problem (`adapter/mem0_adapter/transcript.py:69-94, 160-165`):** `resolve(session_id, ..., home=..., platform=...)` passes `home_s` and `platform` to `platforms._home(home_s, platform)` in steps 1 and 3, but steps 5 (`_claude_code_hit`) and 6 (`_codex_hit`) use `os.path.expanduser("~")` whenever `CLAUDE_CONFIG_DIR` / `CODEX_HOME` are unset in `os.environ`.

**Required Fix:** Accept `*, home_s: str | None = None, platform: str | None = None` in `_claude_code_hit` and `_codex_hit`, replace `os.path.expanduser("~")` with `platforms._home(home_s, platform)`, and pass `home_s=home_s, platform=platform` at lines 160 and 165. Exact shape:

```python
def _claude_code_hit(session_id: str, *, home_s: str | None = None,
                     platform: str | None = None) -> str | None:
    try:
        base = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(
            platforms._home(home_s, platform), ".claude")
        pattern = os.path.join(base, "projects", "*", f"{session_id}.jsonl")
        candidates = [p for p in _glob.glob(pattern) if not _excluded_transcript(p)]
    except (OSError, ValueError):
        return None
    return _newest(candidates)


def _codex_hit(session_id: str, *, home_s: str | None = None,
               platform: str | None = None) -> str | None:
    try:
        base = os.environ.get("CODEX_HOME") or os.path.join(
            platforms._home(home_s, platform), ".codex")
        pattern = os.path.join(base, "sessions", "*", "*", "*",
                               f"*{session_id}*.jsonl")
        candidates = [p for p in _glob.glob(pattern) if not _excluded_transcript(p)]
    except (OSError, ValueError):
        return None
    return _newest(candidates)
```

Implementation notes:

- Precedence stays: explicit env var (`CLAUDE_CONFIG_DIR` / `CODEX_HOME`) wins when set; otherwise use the `home`/`platform` arguments through `platforms._home(home_s, platform)` (which returns `home_s` unchanged when supplied and falls back to `USERPROFILE`/`HOME` when `None`).
- Update the calls in `resolve()` to `_claude_code_hit(session_id, home_s=home_s, platform=platform)` and `_codex_hit(session_id, home_s=home_s, platform=platform)`. Steps 1–4 and observer/subagent exclusion are unchanged.
- Do not change `platforms._home`; it already returns a string. `home` in `resolve()` is converted to `home_s = str(home) if home else None` (line 121).

### EC-6 — Multi-Harness (`-Harness all`) Sibling Config Seeding & Shared `DataDir` Host Preservation

**Problem (`adapter/mem0_adapter/install.py:974-994, 1359-1363, 1612-1613` & `scripts/install.ps1:80-87, 278-280`):** Live execution of `install.ps1 -Harness all` exposed two multi-harness bugs:

1. **Unseeded sibling `config.json`:** When `claude-code-plugin` or `codex-plugin` is created for the first time next to an already-configured primary `$DataDir` (`vscode-copilot-plugin`), `write_config` writes only the CLI `params`, omitting the operator's configured `stack_topology` (custom Qdrant collection/port/dims), `llm` (provider/model/region), and `user_id` from the primary `$DataDir\config.json`.
2. **Shared `vscode` + `copilot-cli` host overwrite:** `vscode` and `copilot-cli` share `$DataDir` (`vscode-copilot-plugin`). During `-Harness all`, `vscode` writes `host = "vscode"`, `source_agent = "vscode-copilot"`, and then `copilot-cli` immediately overwrites the **same** `$DataDir\config.json` with `host = "copilot-cli"`, `source_agent = "copilot-cli"` — causing `dispatcher.py` to misclassify subsequent VS Code sessions as `copilot-cli`.

**Required Fix:**

1. In `adapter/mem0_adapter/install.py`:
   - Define `SHARED_HARNESS_KEYS = ("stack_topology", "llm", "user_id")` and helper `_seed_from_base_data_dir(data_dir: Path, base_data_dir: Path | str | None) -> dict[str, Any]` that reads `<base_data_dir>/config.json` (when `base_data_dir` is given, exists, and `resolve()` differs from `data_dir.resolve()`) and returns a deep copy of `{k: raw[k] for k in SHARED_HARNESS_KEYS if k in raw}` (never copying `host`, `source_agent`, `machine_id`, `data_dir`, or `registry_path`).
   - Extend `write_config(data_dir: Path, params: dict, *, base_data_dir: Path | str | None = None) -> dict` to start from `merged = _seed_from_base_data_dir(data_dir, base_data_dir)`, deep-merge `existing` (via `config._deep_merge(merged, existing)`) on top so any key/subkey already customized in the sibling dir wins, and then `merged.update(params)`.
   - Add optional `--base-data-dir` to the `write-config` subparser (`install.py:1359`) and forward `base_data_dir=args.base_data_dir` at `install.py:1613`.

   Reference implementation:

   ```python
   SHARED_HARNESS_KEYS = ("stack_topology", "llm", "user_id")


   def _seed_from_base_data_dir(data_dir: Path, base_data_dir: Path | str | None) -> dict[str, Any]:
       """Inherit shared topology/LLM/identity keys from the primary data dir (EC-6).

       Never copies host/source_agent/machine_id/data_dir/registry_path. Missing,
       unreadable, non-dict, or same-dir config files yield {} (silent fallback).
       """
       if not base_data_dir:
           return {}
       try:
           base = Path(base_data_dir)
           if base.resolve() == Path(data_dir).resolve():
               return {}
           cfg_file = base / "config.json"
           if not cfg_file.is_file():
               return {}
           raw = json.loads(cfg_file.read_text(encoding="utf-8-sig"))
       except (OSError, ValueError):
           return {}
       if not isinstance(raw, dict):
           return {}
       seed = {k: raw[k] for k in SHARED_HARNESS_KEYS if k in raw}
       return json.loads(json.dumps(seed))  # deep copy; JSON-shaped values only


   def write_config(data_dir: Path, params: dict, *,
                    base_data_dir: Path | str | None = None) -> dict:
       data_dir = Path(data_dir)
       data_dir.mkdir(parents=True, exist_ok=True)
       path = data_dir / "config.json"
       merged = _seed_from_base_data_dir(data_dir, base_data_dir)
       if path.exists():
           try:
               existing = json.loads(path.read_text(encoding="utf-8-sig"))
               if isinstance(existing, dict):
                   from mem0_adapter import config as _config  # lazy import

                   merged = _config._deep_merge(merged, existing)
           except (OSError, ValueError):
               pass  # corrupt file: fall back to base seed + params
       merged.update(params)
       path.write_text(json.dumps(merged, indent=2, sort_keys=True) + "\n", encoding="utf-8")
       return {"status": "written", "path": str(path)}
   ```

   - Merge order is explicit: **base seed** (lowest) -> **existing sibling config** (deep-merged over seed; sibling customizations win, including nested subkeys like `llm.model`) -> **params** (shallow top-level update as today; `host`/`source_agent`/`mem0_install`/etc. win).
   - Existing behavior without `base_data_dir` must be byte-compatible with today's tests (`test_write_config_preserves_hand_added_keys`, `test_write_config_survives_corrupt_existing_file`, `test_cli_json_args_accept_files`). When `base_data_dir` is absent/same-dir/unreadable/non-dict -> `{}` seed.
   - CLI: `p = sub.add_parser("write-config"); p.add_argument("--data-dir", required=True); p.add_argument("--base-data-dir", default=""); ...` and handler:
     ```python
     elif args.cmd == "write-config":
         res = write_config(Path(args.data_dir),
                            _json_arg(args.params, args.params_file),
                            base_data_dir=args.base_data_dir or None)
     ```
     Existing callers/tests calling `write_config(data_dir, params)` positionally keep working (keyword-only optional arg).

2. In `scripts/install.ps1` (do **not** add any top-level `param(...)` switches so `TC-INS-07` stays green):
   - Update `Get-HarnessSourceAgent($h)` and add `Get-HarnessHost($h)` so that when `$h -eq 'copilot-cli'` **and** `($Harnesses -contains 'vscode')`, `source_agent` stays `$SourceAgent` (default `'vscode-copilot'`, honoring a custom `-SourceAgent`) and `host` stays `'vscode'`; when `-Harness copilot-cli` is run alone without `vscode`, both still write `'copilot-cli'`:

     ```powershell
     function Get-HarnessSourceAgent($h) {
         switch ($h) {
             'claude-code' { 'claude-code' }
             'codex'       { 'codex' }
             'copilot-cli' {
                 if ($Harnesses -contains 'vscode') { $SourceAgent } else { 'copilot-cli' }
             }
             default       { $SourceAgent }
         }
     }
     function Get-HarnessHost($h) {
         switch ($h) {
             'copilot-cli' {
                 if ($Harnesses -contains 'vscode') { 'vscode' } else { 'copilot-cli' }
             }
             default { $h }
         }
     }
     ```

     `$Harnesses` is defined at script scope (line 70) before these functions run, so the closures read it dynamically. Change the `$params` line at line 278 to use `source_agent = (Get-HarnessSourceAgent $h); host = (Get-HarnessHost $h)`. Do not touch `$h` itself or the `foreach ($h in $Harnesses)` ordering (`vscode` precedes `copilot-cli` in `-Harness all`).
   - In step `# 4. Write config.json` (lines 278-280), pass `--base-data-dir $DataDir` to `write-config` whenever `$dd -ne $DataDir` (PowerShell `-ne` is case-insensitive; `$dd` equals `$DataDir` for vscode/copilot-cli):

     ```powershell
     $wcArgs = @('-m','mem0_adapter.install','write-config','--data-dir',$dd,'--params-file',$paramsFile)
     if ($dd -ne $DataDir) { $wcArgs += @('--base-data-dir', $DataDir) }
     Invoke-AdapterJson $wcArgs
     ```

   - No other installer steps change (`-WhatIf` prints only config path; hooks/MCP/instruction writes already key off `$dd`). `uninstall.ps1` is unchanged.

## Required Red/Green TDD Tests

Full fixture shapes and step-by-step assertions are in `tests/acceptance/tdd-test-cases-edge-case-fixes.md`. Summary:

| ID | File | Test Function & Assertions |
| --- | --- | --- |
| T-EC-01 | `tests/unit/test_parsers.py` | `test_codex_parser_response_item_id_does_not_overwrite_session_meta_id`: rollout JSONL with `session_meta` (`payload.id="019a2730-real-session-uuid"`, earliest `ts=T1`), `response_item` user message (`payload.id="msg_12345"`, block-list content), `response_item` `function_call` (`payload.id="fc_67890"`), `response_item` assistant message (`payload.id="msg_99999"`, block-list content), a direct `type="message"` line with block-list content and a top-level `id`, an `event_msg` with top-level `id`, and non-dict `payload` lines (e.g. `"payload": "oops"` / `null`). Assert `parsed.session_id == "019a2730-real-session-uuid"`, `parsed.session_start == T1`, flattened contents (`"line one\nline two"` style, no `"[{"` repr), and no exception on non-dict payload. |
| T-EC-02 | `tests/unit/test_patch_copilot_gateway.py` | `test_responses_patch_coalesces_parallel_tool_calls_and_downgrades_orphans`: patch `FIXTURE`; assert both `processResponsesApi` and `processStreamingResponsesApi` contain `allPaired`, `callIds`, `outIds`, `calls.map`, `outs.map`, `LanguageModelToolCallPart`, `LanguageModelToolResultPart`, `[Tool Call `, `[Tool Output (`, and do **not** use `lastCallId`; assert `node --check` parse of the patched bundle when `node` is available. Optional (skip if `node` unavailable): execute the patched `processResponsesApi` with a minimal gateway stub — (a) two parallel calls + two matching outputs => 1 Assistant message with 2 ToolCallParts followed by 1 User message with 2 ToolResultParts; (b) orphan call => `[Tool Call ...]` text message, zero ToolCallParts, and trailing output as `[Tool Output ...]`. |
| T-EC-03 | `tests/unit/test_llm_provider_logic.py` | `test_llm_bed_03_verify_connection_restores_probe_after_suppression`: with `_install_fake_mem0_bedrock`, `build_llm` with omitted `verify_connection` (`calls["tested"] == 0`), then same process `build_llm` with `verify_connection=True` (`calls["tested"] == 1`), then omitted again (`calls["tested"] == 1` — suppressed again), then True again (`== 2`). Existing T-LLM-BED-01/02 stay green. |
| T-EC-04 | `tests/unit/test_memory_crud.py` | `test_memory_search_enriches_registry_tags`: create session row + `link_memory("mem-1", ..., tags=["registrytag"])`; monkeypatch `swp.local_search_memories` returning `SimpleNamespace(succeeded=True, matched_count=1, already_shown_count=0, memories=[{"id":"mem-1","memory":"hit","score":0.9,"metadata":{}}])`; call `call_memory_search(ctx, {"query": "hit"})`; assert row `tags == ["registrytag"]`; also check payload tags `["payloadtag"]` win over registry tags. |
| T-EC-05 | `tests/unit/test_transcript_resolve.py` | `test_resolve_honors_explicit_home_for_claude_and_codex_without_env`: `monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)` + `CODEX_HOME`; create `<tmp_home>/.claude/projects/proj/<SID>.jsonl` and `<tmp_home>/.codex/sessions/2026/12/16/rollout-1-<SID>.jsonl`; `resolve(SID, None, home=tmp_home)` -> kind `"claude-code"` and path; unlink Claude file; `resolve(SID, None, home=tmp_home)` -> kind `"codex"` and path. Existing env-set tests stay green. |
| T-EC-06 | `tests/unit/test_install.py` | `test_sibling_harness_inherits_base_stack_and_llm_without_stealing_host`: base `vscode-copilot-plugin/config.json` with `host="vscode"`, `source_agent="vscode-copilot"`, `machine_id="m1"`, `user_id="alice"`, `stack_topology={"collection":"c1","port":6333}`, `llm={"provider":"openai","model":"base-model","aws_region":"us-east-1"}`; run `install.main(["write-config","--data-dir",sibling,"--base-data-dir",base,"--params",'{"host":"claude-code","source_agent":"claude-code"}'])`; assert status 0, `stack_topology`/`llm`/`user_id` inherited, `host=="claude-code"`, `source_agent=="claude-code"`, `"machine_id" not in cfg`, `"host"` from base not copied. Then set `sibling/config.json` `llm["model"]="sibling-model"` and re-run; assert `cfg["llm"] == {"provider":"openai","model":"sibling-model","aws_region":"us-east-1"}` while other seeded keys remain. Existing `write_config` tests stay green. |
| T-EC-07 | `tests/unit/test_install_harnesses.py` | `test_install_ps1_passes_base_data_dir_and_preserves_vscode_host_under_all`: static source assertions on `scripts/install.ps1` — `function Get-HarnessHost`, a `copilot-cli` branch that checks `$Harnesses -contains 'vscode'` and returns `$SourceAgent` / `'vscode'` (with `'copilot-cli'` alone fallback), `host = (Get-HarnessHost $h)` in the `$params` line, and a conditional `--base-data-dir $DataDir` in the `write-config` invocation guarded by `$dd -ne $DataDir`. No new `param(...)` entries (`TC-INS-07` stays green). |

## Verification Commands

```
python -m pytest tests/unit/test_parsers.py tests/unit/test_patch_copilot_gateway.py tests/unit/test_llm_provider_logic.py tests/unit/test_memory_crud.py tests/unit/test_transcript_resolve.py tests/unit/test_install.py tests/unit/test_install_harnesses.py tests/unit/test_install_driver_contract.py -q
python -m pytest tests/unit -q
```

Expected: targeted run green; full suite green except the known pre-existing `test_ins_09` environment failure (see Constraints). If `test_mcp_audit::test_two_writers_no_interleaving` flakes under load, re-run it in isolation; it is unrelated.
