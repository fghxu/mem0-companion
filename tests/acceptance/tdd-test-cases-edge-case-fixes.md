# TDD Test Cases — Post-Audit Edge-Case Fixes (EC-1 … EC-6)

**Target repository:** `C:\git\mem0-companion` (baseline `origin/master` @ `4a64c72`).
**Specification:** `docs/design-and-specs/handoff-2026-12-17/post-audit-edge-case-fixes-spec.md`.
**Test IDs:** `T-EC-01` … `T-EC-07` (all are new or extended regression tests; no existing test expectations may be weakened).

Use **red/green TDD**: write/extend the tests below first, run them and confirm they fail for the stated missing behavior, implement the fix, re-run the targeted file, then run the full unit suite. Use `tmp_path` for every data/config/home directory; `monkeypatch` env vars when isolating `home`; never touch live `~/.mem0`, `~/.claude/settings.json`, the installed VS Code extension, `C:\git\github\mem0-oss`, `img/`, or `New folder/`. Do **not** edit the handoff/TDD docs or commit; leave changes in the working tree.

**Known pre-existing environment failures (do NOT fix or work around; report only):**
- `tests/unit/test_install_driver_contract.py::test_ins_09_what_if_prints_plan_and_writes_nothing` fails because Application Control blocks `C:\git\ad-hoc\mem0-install\.venv\Scripts\python.exe` at `install.ps1:93`.
- `tests/unit/test_mcp_audit.py::test_two_writers_no_interleaving` may flake under full-suite load; it passes in isolation.
- Baseline full suite at `4a64c72`: **1002 passed, 1 failed (`test_ins_09`), 1003 collected**.

---

## 0. Authoritative clarifications (apply exactly)

These resolve ambiguities found while reviewing the spec against `4a64c72`:

1. **EC-1 (`parsers/codex.py`)** — `session_meta.payload.id` is authoritative and must not be overwritten by any later line (including `response_item.payload.id`, `event_msg` ids, or later top-level `id`). Guard non-dict/null `payload` everywhere. `_content_text` is shared by direct `type="message"` lines and unwrapped `response_item`/`event_msg` message payloads. Existing `codex_jsonl_sample.jsonl` output must stay identical.
2. **EC-2 (`scripts/patch_copilot_gateway.py`)** — do **not** use `idx--` at the current item (infinite loop). Use `j` = index after the consecutive `function_call` run and `k` = index after the immediately following consecutive `function_call_output` run: paired groups set `idx = k - 1`; unpaired groups downgrade every call to `[Tool Call ...]` text and set `idx = j - 1` so the loop's `idx++` lands on the first trailing output. Delete `lastCallId` / scalar pairing entirely. Standalone or leftover outputs emit the `[Tool Output (...)]` user-text fallback. Keep existing `T-GW-06` source tokens (`LanguageModelToolCallPart`, `LanguageModelToolResultPart`, `LanguageModelTextPart`, `[Tool Output (`, `countTokens`, `Math.ceil(` etc.).
3. **EC-3 (`llm_provider.py`)** — import `AWSBedrockLLM` before checking `verify_connection` (otherwise a `True` build cannot restore a method suppressed by an earlier build in the same process). Save `_orig_test_connection` once, restore it when `verify_connection is True`, re-suppress on later default builds. Test toggling through `llm_provider.build_llm` (fresh instance per call). `memory(cfg)`'s `_MEM0_MEMORY_CACHE` key does not include `verify_connection`; out of scope — note it in the report unless a test requires changing it.
4. **EC-4 (`conversation_mcp.py`)** — `call_memory_search` must enrich via `_memory_row(_with_registry_provenance(m, ctx), ctx)`, identical to `call_memory_list`. Payload `metadata["tags"]` still wins over registry tags (existing helper behavior: `if not meta.get("tags")`). Link tests must create a `sessions` row before `link_memory` (FK).
5. **EC-5 (`transcript.py`)** — `_claude_code_hit` / `_codex_hit` accept keyword-only `home_s` and `platform`; use `platforms._home(home_s, platform)` only when the corresponding env var (`CLAUDE_CONFIG_DIR` / `CODEX_HOME`) is unset. Env vars keep precedence. Pass `home_s=home_s, platform=platform` from `resolve()`.
6. **EC-6 (`install.py` + `install.ps1`)** — `write_config` merge order is **base seed** (lowest; only `SHARED_HARNESS_KEYS = ("stack_topology", "llm", "user_id")`, deep copy, excludes `host`, `source_agent`, `machine_id`, `data_dir`, `registry_path`) → **existing sibling config** (deep-merged over seed via `config._deep_merge`, so nested sibling customizations win) → **params** (shallow top-level update, params win). `base_data_dir` missing/equal/same-dir/unreadable/non-dict → `{}` seed, no exception. In `install.ps1`, `copilot-cli` keeps `host = 'vscode'` and `source_agent = $SourceAgent` (not a hardcoded literal) only when `$Harnesses -contains 'vscode'`; `-Harness copilot-cli` alone still writes `'copilot-cli'` for both. Add `Get-HarnessHost($h)` and use it in `$params`; pass `--base-data-dir $DataDir` only when `$dd -ne $DataDir`. No new PowerShell `param(...)` switches (`TC-INS-07` must stay green).
7. **Reporting/tests:** do not edit existing test assertions except extending them as described; if an existing test must change for a legitimate reason (e.g. new token), document it in the report. Never weaken `TC-PI-06`, `TC-PI-07`, `test_rec_06`, `test_ond_02`, `TC-INS-07`.

---

## 1. EC-1 — `tests/unit/test_parsers.py`

### T-EC-01 — `test_codex_parser_response_item_id_does_not_overwrite_session_meta_id`

**Fixture (`tmp_path / "rollout.jsonl"`, JSON lines in this order):**

```json
{"type":"session_meta","timestamp":"2026-12-16T09:00:00Z","payload":{"id":"019a2730-real-session-uuid","cwd":"C:\\git\\proj","originator":"codex_cli_rs"}}
{"type":"response_item","timestamp":"2026-12-16T09:00:05Z","payload":{"type":"message","id":"msg_12345","role":"user","content":[{"type":"input_text","text":"line one"},{"type":"input_text","text":"line two"}]}}
{"type":"response_item","timestamp":"2026-12-16T09:00:06Z","payload":{"type":"function_call","id":"fc_67890","name":"shell","arguments":"{\"cmd\":\"ls\"}"}}
{"type":"response_item","timestamp":"2026-12-16T09:00:07Z","payload":{"type":"message","id":"msg_99999","role":"assistant","content":[{"type":"output_text","text":"answer"}]}}
{"type":"message","timestamp":"2026-12-16T09:00:08Z","id":"top-after","role":"user","content":[{"type":"input_text","text":"direct one"},{"type":"input_text","text":"direct two"}]}
{"type":"event_msg","id":"evt_999","timestamp":"2026-12-16T09:00:09Z","payload":{"type":"token_count","info":{}}}
{"type":"response_item","timestamp":"2026-12-16T09:00:10Z","payload":"oops"}
{"type":"response_item","timestamp":"2026-12-16T09:00:11Z","payload":null}
```

**Action:** `parsed = _codex_parser().parse(path)` (existing helper in `tests/unit/test_parsers.py`).

**Assertions (red before EC-1; currently `session_id` becomes `msg_99999`/`fc_67890`/`top-after`, direct block-content becomes a Python `list` `repr`, and the non-dict payload lines can raise):**
- `parsed.session_id == "019a2730-real-session-uuid"`
- `parsed.session_start == "2026-12-16T09:00:00Z"` (earliest, not the last line)
- `parsed.workspace_path == "C:\\git\\proj"`
- Extracted `Record`s for `kind in ("user", "assistant")` have contents in order:
  - `["line one\nline two", "answer", "direct one\ndirect two"]`
  - none contains `"[{"` or `"'type'"` (no Python list/dict repr)
- `parse()` does not raise on the non-dict `"payload": "oops"` / `null` lines; they remain in `parsed.events` as evidence.
- Existing tests in this file stay green, especially `test_codex_parser_keeps_earliest_session_start_and_extracts_meta`, `test_codex_parser_flattens_content_blocks_and_inherits_outer_timestamp`, and `test_codex_parser_existing_fixture_still_parses`.

---

## 2. EC-2 — `tests/unit/test_patch_copilot_gateway.py`

Reuse the existing `FIXTURE`, `gw`, `method_src`, `RESPONSES_SIG`, `STREAM_RESPONSES_SIG` helpers in this test file. Do not touch the real installed extension.

### T-EC-02a — `test_responses_patch_coalesces_parallel_tool_calls_and_downgrades_orphans` (source contract)

**Action:** `once = gw.patch_bundle(FIXTURE)`; `plain = method_src(once, RESPONSES_SIG)`; `stream = method_src(once, STREAM_RESPONSES_SIG)`.

**Assertions for both `plain` and `stream` (red before EC-2; current templates only have `lastCallId` scalar pairing):**
- present: `"allPaired"`, `"callIds"`, `"outIds"`, `"calls"`, `"outs"`, `"for (let idx"` or `"for(let idx"`, `"LanguageModelToolCallPart"`, `"LanguageModelToolResultPart"`, `"LanguageModelTextPart"`, `"[Tool Call "`, `"[Tool Output ("`.
- paired branch contains `calls.map` and `outs.map` (coalesced Assistant + User messages).
- absent: `"lastCallId"` anywhere in `plain` or `stream`.
- both still contain existing T-GW-06 tokens (`"function_call"`, `"function_call_output"`, `"countTokens"`, `"Math.ceil("`, etc.).
- `gw.patch_bundle` remains idempotent (`gw.patch_bundle(once) == once`) and `node --check` on the patched bundle succeeds when `node` is on `PATH`.

### T-EC-02b — `test_responses_patch_parallel_tool_call_execution_node` (optional runtime check; `pytest.skip` if `node` missing)

**Purpose:** prove the generated JS actually pairs parallel calls and downgrades orphans instead of only matching tokens.

**Setup:** `node = shutil.which("node")`; skip if absent. Build a temp JS file that: (1) defines minimal globals matching the template placeholders (`__VSC__`, `__HTTP__`, `__UUID__`), (2) inserts the patched `processResponsesApi` method source into an object whose `this` methods are stubbed, (3) calls `processResponsesApi({model: "fake", input: <case>})`, (4) prints JSON of the captured `messages` array passed to the fake model's `sendRequest`.

Minimal stub contract:
- `__VSC__.LanguageModelChatMessage = { User: (content) => ({ role: "user", content }), Assistant: (content) => ({ role: "assistant", content }) }`
- `__VSC__.LanguageModelToolCallPart = class { constructor(callId, name, input) { this.callId = callId; this.name = name; this.input = input; } }`
- `__VSC__.LanguageModelToolResultPart = class { constructor(callId, content) { this.callId = callId; this.content = content; } }`
- `__VSC__.LanguageModelTextPart = class { constructor(value) { this.value = value; } }`
- `__VSC__.LanguageModelChatToolMode = { Auto: "auto", Required: "required" }`
- `__VSC__.CancellationTokenSource = class { constructor() { this.token = { isCancellationRequested: false }; } dispose() {} }`
- `__HTTP__ = class extends Error { constructor(status, message, type, code) { super(message); this.status = status; this.type = type; this.code = code; } }`
- `__UUID__ = { randomUUID: () => "00000000-0000-4000-8000-000000000000" }`
- fake model: `{ id: "fake", sendRequest: async (messages, opts) => { captured.messages = messages; captured.opts = opts; return { stream: (async function*(){ yield new __VSC__.LanguageModelTextPart("ok"); })() }; }, countTokens: async () => 1 }`
- gateway stubs (`this`): `redactPromptString: (s) => String(s)`, `flattenMessageContent: (c) => Array.isArray(c) ? c.map(p => p.text || p.value || "").join("\n") : String(c ?? "")`, `injectSystemPrompt: () => []`, `resolveModel: () => ({})`, `findModel: () => fakeModel`, `runWithConcurrency: async (fn) => await fn()`, `logRequest: () => {}`.
- `__VSC__.lm = { selectChatModels: async () => [fakeModel] }`.

**Cases & assertions:**
1. **Parallel paired:**
   `input = [ {type:"function_call", call_id:"call_1", name:"a", arguments:"{\"x\":1}"}, {type:"function_call", call_id:"call_2", name:"b", arguments:"{}"}, {type:"function_call_output", call_id:"call_1", output:"out1"}, {type:"function_call_output", call_id:"call_2", output:"out2"} ]`
   → captured messages contain exactly one `Assistant` message whose content array has 2 `LanguageModelToolCallPart`s with `callId` `["call_1","call_2"]`, immediately followed by exactly one `User` message whose content array has 2 `LanguageModelToolResultPart`s with `callId` `["call_1","call_2"]`; no single-call Assistant messages for these calls.
2. **Orphan call + mismatched output:**
   `input = [ {type:"function_call", call_id:"call_9", name:"z", arguments:"{}"}, {type:"function_call_output", call_id:"call_other", output:"oops"} ]`
   → captured messages contain an `Assistant` with string content containing `[Tool Call z(call_9)]: {}`; zero `LanguageModelToolCallPart` instances; and a `User` with string content containing `[Tool Output (call_other)]: oops`.
3. **Partial pair (two calls, one output):**
   `input = [ {type:"function_call", call_id:"call_1", name:"a", arguments:"{}"}, {type:"function_call", call_id:"call_2", name:"b", arguments:"{}"}, {type:"function_call_output", call_id:"call_1", output:"out1"} ]`
   → both calls downgraded to `[Tool Call ...]` text (zero `LanguageModelToolCallPart`s); the trailing output is `[Tool Output (call_1)]: out1` (no ToolResultPart).
4. **Paired group then a message then a stray output:**
   `input = [ call_1 + matching output, {type:"message", role:"user", content:"hi"}, {type:"function_call_output", call_id:"later", output:"late"} ]`
   → first pair coalesced normally; message preserved; stray output is `[Tool Output (later)]: late`.

If node is absent, the source-contract test T-EC-02a must still run and pass.

---

## 3. EC-3 — `tests/unit/test_llm_provider_logic.py`

### T-EC-03 — `test_llm_bed_03_verify_connection_restores_probe_after_suppression`

Use existing `_install_fake_mem0_bedrock(monkeypatch)` and `make_cfg(tmp_path, llm=...)` helpers.

**Action (same process, same fake `AWSBedrockLLM` class):**

```python
calls = _install_fake_mem0_bedrock(monkeypatch)
off = make_cfg(tmp_path, llm={"provider": "aws_bedrock", "model": "anthropic.x",
                              "aws_region": "us-east-1", "allow_cloud_egress": True})
on = make_cfg(tmp_path, llm={"provider": "aws_bedrock", "model": "anthropic.x",
                             "aws_region": "us-east-1", "verify_connection": True,
                             "allow_cloud_egress": True})
lp.build_llm(off)
assert calls["tested"] == 0          # suppressed by default (red: existing T-LLM-BED-01)
lp.build_llm(on)
assert calls["tested"] == 1          # red before EC-3: class stays _noop forever
lp.build_llm(off)
assert calls["tested"] == 1          # suppressed again, no extra probe
lp.build_llm(on)
assert calls["tested"] == 2          # restored again
```

**Assertions:** the four counts above; `AWSBedrockLLM._orig_test_connection` exists on the fake class after the first call and is not `_noop`; existing `test_llm_bed_01_build_llm_suppresses_bedrock_test_connection` and `test_llm_bed_02_verify_connection_true_keeps_the_probe` remain green (so `build_llm` in a fresh process with `verify_connection=True` still tests once).

---

## 4. EC-4 — `tests/unit/test_memory_crud.py`

### T-EC-04 — `test_memory_search_enriches_registry_tags`

Use the existing `ctx`, `cfg`, `registry` fixtures in `tests/unit/test_memory_crud.py`.

**Setup / action:**
1. Create the session row and linked memory with registry tags (the `link(registry, cfg, ...)` helper does not accept tags; either call it then `registry.link_memory("mem-1", cfg.machine_id, "sess-old", tags=["registrytag"])`, or upsert session then `link_memory` with tags):
   - `registry._registry.upsert_session(cfg.machine_id, "sess-old", {"origin":"live","source_agent":"vscode-copilot","host":"vscode","parser":"copilot-events","parser_version":"1"})`
   - `registry.link_memory("mem-1", cfg.machine_id, "sess-old", tags=["registrytag"])`
2. Monkeypatch `swp.local_search_memories` (imported inside `call_memory_search` from `mem0_adapter.local_swap`, same module object) to return `SimpleNamespace(succeeded=True, matched_count=1, already_shown_count=0, memories=[{"id": "mem-1", "memory": "hit", "score": 0.9, "metadata": {}}])`; capture the call kwargs if useful.
3. `out = mcp.call_memory_search(ctx, {"query": "hit"})`.

**Assertions (red before EC-4: current `call_memory_search` calls `_memory_row` directly so `tags == []`):**
- `out["count"] == 1`
- `out["memories"][0]["id"] == "mem-1"`
- `out["memories"][0]["tags"] == ["registrytag"]`
- `out["memories"][0]["session_id"] == "sess-old"` and `out["memories"][0]["host"] == "vscode"` (sibling/provenance fields filled from the registry row when absent from payload)
- Payload tags win: monkeypatch again with `metadata={"tags": ["payloadtag"]}` and assert `out["memories"][0]["tags"] == ["payloadtag"]` (registry tag not overriding payload).
- Existing `test_memory_row_and_sources_include_tags_and_verbatim` and other `call_memory_search` tests stay green.

---

## 5. EC-5 — `tests/unit/test_transcript_resolve.py`

### T-EC-05 — `test_resolve_honors_explicit_home_for_claude_and_codex_without_env`

**Setup:**
- `monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)` and `monkeypatch.delenv("CODEX_HOME", raising=False)` (also ensure no `MEM0_*` home env leaks; use `_write` helper).
- `home = tmp_path / "home"`
- Create Claude transcript: `_write(home / ".claude" / "projects" / "proj-a" / f"{SID}.jsonl")`
- Create Codex transcript: `_write(home / ".codex" / "sessions" / "2026" / "12" / "16" / f"rollout-1-{SID}.jsonl")`

**Action / assertions (red before EC-5: `_claude_code_hit`/`_codex_hit` ignore `home` and read the real `~`):**
1. `ref = resolve(SID, None, home=home)`
   - `ref is not None`, `ref.kind == "claude-code"`, `ref.path == home / ".claude" / "projects" / "proj-a" / f"{SID}.jsonl"`, `ref.session_id == SID`
2. Unlink the Claude file; `ref2 = resolve(SID, None, home=home)`
   - `ref2 is not None`, `ref2.kind == "codex"`, `ref2.path == home / ".codex" / "sessions" / "2026" / "12" / "16" / f"rollout-1-{SID}.jsonl"`
3. Environment precedence stays: recreate/delegate a separate home with a `CLAUDE_CONFIG_DIR` pointing at `tmp_path / "env-claude"` containing `projects/proj-b/<SID>.jsonl` → `resolve(SID, None, home=home)` returns the env-dir file (`kind == "claude-code"`), proving env still wins over `home`.
4. Existing `T-TRA-CC-01..05` and other tests in this file stay green.

---

## 6. EC-6 — `tests/unit/test_install.py` (T-EC-06) and `tests/unit/test_install_harnesses.py` (T-EC-07)

### T-EC-06 — `test_sibling_harness_inherits_base_stack_and_llm_without_stealing_host` (`test_install.py`)

**Setup:**
```python
base = tmp_path / "vscode-copilot-plugin"
sibling = tmp_path / "claude-code-plugin"
base.mkdir()
base_cfg = {
    "host": "vscode",
    "source_agent": "vscode-copilot",
    "machine_id": "m1",
    "user_id": "alice",
    "data_dir": str(base),
    "registry_path": str(base / "provenance.db"),
    "stack_topology": {"collection": "c1", "port": 6333},
    "llm": {"provider": "openai", "model": "base-model", "aws_region": "us-east-1"},
    "top_k": 7,
}
(base / "config.json").write_text(json.dumps(base_cfg), encoding="utf-8")
```

**Action 1:** `rc = install.main(["write-config", "--data-dir", str(sibling), "--base-data-dir", str(base), "--params", json.dumps({"host": "claude-code", "source_agent": "claude-code"})])`

**Assertions (red before EC-6: sibling config gets only `host`/`source_agent` params):**
- `rc == 0`
- `cfg = json.loads((sibling / "config.json").read_text(encoding="utf-8"))`
- `cfg["stack_topology"] == base_cfg["stack_topology"]`
- `cfg["llm"] == base_cfg["llm"]`
- `cfg["user_id"] == "alice"`
- `cfg["host"] == "claude-code"` and `cfg["source_agent"] == "claude-code"` (params win)
- `"machine_id" not in cfg`, `"data_dir" not in cfg`, `"registry_path" not in cfg`
- `"top_k" not in cfg` (only shared keys are copied; non-shared keys are not)

**Action 2 (sibling customization survives re-run):** edit `sibling/config.json`: set `cfg["llm"]["model"] = "sibling-model"` (leave provider/aws_region untouched) and write it back; re-run the same `install.main([...])` command.

**Assertions:**
- `cfg2["llm"] == {"provider": "openai", "model": "sibling-model", "aws_region": "us-east-1"}` (existing sibling subkey wins; other base subkeys still seeded)
- `cfg2["stack_topology"] == base_cfg["stack_topology"]` and `cfg2["user_id"] == "alice"`
- `cfg2["host"] == "claude-code"` and `cfg2["source_agent"] == "claude-code"`
- No `machine_id`/`data_dir`/`registry_path` appeared.

**Additional direct-API checks (same test or sibling small tests):**
- `install.write_config(sibling, {"host": "claude-code"}, base_data_dir=base)` has the same merge semantics.
- `install.write_config(data, {"hook_coverage": "full"}, base_data_dir=data)` (same resolved dir) does not seed anything from itself; output is still exactly `{"hook_coverage": "full"}`.
- Existing `write_config` tests (`test_write_config_and_state`, `test_write_config_preserves_hand_added_keys`, `test_write_config_survives_corrupt_existing_file`, `test_cli_json_args_accept_files`) stay green.

### T-EC-07 — `test_install_ps1_passes_base_data_dir_and_preserves_vscode_host_under_all` (`test_install_harnesses.py`)

Static source contract on `scripts/install.ps1` (existing tests in this file use the same pattern; read source with `(ROOT / "scripts" / "install.ps1").read_text(encoding="utf-8")`).

**Assertions (red before EC-6 PS1 changes):**
- `"function Get-HarnessHost"` is present.
- In the `Get-HarnessHost` function body there is a `copilot-cli` branch containing `"$Harnesses -contains 'vscode'"`, returning `'vscode'` in that branch and `'copilot-cli'` otherwise. (Robust check: locate the function text from `function Get-HarnessHost` to the next `function ` or `\n}` and assert the substrings; accept minor whitespace differences.)
- In `Get-HarnessSourceAgent`, the `copilot-cli` branch checks `$Harnesses -contains 'vscode'`, returns `$SourceAgent` (not a hardcoded `'vscode-copilot'`) when true, and `'copilot-cli'` otherwise.
- The `$params = @{...}` line uses `host = (Get-HarnessHost $h)` (and still `source_agent = (Get-HarnessSourceAgent $h)`).
- The `write-config` invocation block contains a conditional on `$dd -ne $DataDir` that appends `--base-data-dir` with `$DataDir` to the args before calling `Invoke-AdapterJson`; assert both `"$dd -ne $DataDir"` and `"--base-data-dir"` appear in the source (and preferably in the same `write-config` block: split on `write-config` and examine the following chunk up to the next `Invoke-AdapterJson`).
- No new top-level `param(` entries: existing `TC-INS-07` test (`test_ins_07_param_and_doc_lists_match_both_ways`) stays green without touching `docs/design-and-specs/Installation.md`.
- Changed region still parses as valid PowerShell if `pwsh` is available (optional; skip if `pwsh` not on PATH): run `pwsh -NoProfile -Command "[System.Management.Automation.Language.Parser]::ParseFile('scripts/install.ps1',[ref]$null,[ref]$errs); if($errs.Count){exit 1}"` or equivalent.

**Manual/static sanity (not a test assertion):** confirm `-Harness copilot-cli` alone still writes `'copilot-cli'` (the `$Harnesses` list does not contain `'vscode'`).

---

## 7. Verification checklist

Run in `C:\git\mem0-companion`:

1. Per-feature red/green (write tests first, see them fail, implement, re-run):
   - `python -m pytest tests/unit/test_parsers.py -q` (T-EC-01)
   - `python -m pytest tests/unit/test_patch_copilot_gateway.py -q` (T-EC-02a; T-EC-02b if node present)
   - `python -m pytest tests/unit/test_llm_provider_logic.py -q` (T-EC-03)
   - `python -m pytest tests/unit/test_memory_crud.py -q` (T-EC-04)
   - `python -m pytest tests/unit/test_transcript_resolve.py -q` (T-EC-05)
   - `python -m pytest tests/unit/test_install.py -q` (T-EC-06)
   - `python -m pytest tests/unit/test_install_harnesses.py -q` (T-EC-07)
2. Combined targeted:
   ```
   python -m pytest tests/unit/test_parsers.py tests/unit/test_patch_copilot_gateway.py tests/unit/test_llm_provider_logic.py tests/unit/test_memory_crud.py tests/unit/test_transcript_resolve.py tests/unit/test_install.py tests/unit/test_install_harnesses.py tests/unit/test_install_driver_contract.py -q
   ```
3. Full suite:
   ```
   python -m pytest tests/unit -q
   ```
   Expected: **all passed except the pre-existing environment failure `test_ins_09`** (and the known intermittent `test_mcp_audit` flake — re-run that test in isolation if it appears).
4. Optional read-only gateway smoke: `python -c` or test invoking `scripts/patch_copilot_gateway.py` in-memory against the installed extension bundle is NOT required; do **not** run `--apply`/`--revert` on the real extension. If running `python scripts/patch_copilot_gateway.py --check` read-only, report its JSON output.
5. `git status --short` / `git diff --stat`; ensure no stray temp files.

**Final report format (return in your response and/or a phase report file):**
1. Status: complete / partial / blocked (reason)
2. Commands & results: exact pytest commands + pass/fail/skip counts; failure tails if any
3. Files changed: `git status --short`, `git diff --stat`
4. TDD coverage: T-EC-01..T-EC-07 (and optional T-EC-02b) → implemented test function / file or why not
5. Decisions & deviations from spec/TDD and why; suspected doc/test errors
6. Discoveries: pre-existing/out-of-scope issues (file:line), fixed/left
7. Reviewer checklist: reproduce commands, key assertions/files, uncertainties
