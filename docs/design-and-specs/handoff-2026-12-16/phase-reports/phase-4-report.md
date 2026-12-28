# Phase 4 report — Runtime LLM hardening + Copilot gateway patcher (recall-fidelity)

Branch `master` @ `439bfe2`. No commits made; all changes left in the working tree,
on top of the uncommitted Phase 1 + Phase 2 + Phase 3 changes.

## 1. Status

**complete** — all four Phase-3 alignment fixes (A1–A4) and all Phase 4 scope items
(B1 llm_provider wrap/bedrock, B2 gateway patcher + T-GW-01..13, B3 upstream mirror
test) are implemented and green. The only full-suite failure is the pre-existing,
environment-caused `test_ins_09` (App Control blocks the external venv `python.exe`),
reproduced identically in the Phase 1–3 reports. `test_mcp_audit::test_two_writers_no_interleaving`
did not flake in the final run.

## 2. Commands & results

All commands run from `C:\git\mem0-companion`.

| Command | Result |
| --- | --- |
| `python -m pytest tests/unit/test_patch_copilot_gateway.py -q` | **16 passed** |
| `python -m pytest tests/unit/test_llm_provider_logic.py -q` | **77 passed** |
| `python -m pytest tests/unit/test_llm_provider_logic.py tests/unit/test_patch_copilot_gateway.py tests/unit/test_parsers.py tests/unit/test_install_harnesses.py tests/unit/test_conversation_mcp.py -q` | **186 passed** |
| `python -m pytest tests/unit -q` | **1002 passed, 1 failed** (1003 collected; the 1 failure is pre-existing `test_ins_09`) |
| `python scripts/patch_copilot_gateway.py --check` (read-only, real machine) | exit 0, `{"status": "unpatched", "path": "C:\\Users\\Frank\\.vscode\\extensions\\suhaibbinyounis.github-copilot-api-vscode-2.15.2\\dist\\extension.js"}` |

Full-suite failure tail (the only failure):

```
FAILED tests/unit/test_install_driver_contract.py::test_ins_09_what_if_prints_plan_and_writes_nothing
  AssertionError: -WhatIf must succeed:
  install.ps1: Program 'python.exe' failed to run: ... An Application Control
  policy has blocked this file. ... 'C:\git\ad-hoc\mem0-install\.venv\Scripts\python.exe'
```

Extra verification beyond pytest (synthetic + read-only on the real bundle):

- `node --check` on the patched **synthetic** fixture bundle → exit 0 (generated JS parses).
- `patch_bundle()` run **in memory** against the real 2.15.2 `extension.js` (1,554,340 B),
  aliases extracted `{'vscode_ns': 'de', 'uuid_call': '$c', 'http_err': 'Kt', 'tool_id_fn': 'oB'}`,
  patched size 1,560,778 B, marker count 1, and `node --check` on the patched copy written to
  `c:\temp` → exit 0. The real extension file was **never written**; the temp copy was deleted.

## 3. Files changed

`git status --short` (Phase 4 additions are `scripts/patch_copilot_gateway.py`,
`tests/unit/test_patch_copilot_gateway.py`, and the Phase-4 edits to `llm_provider.py` +
`test_llm_provider_logic.py`; everything else shows as modified because Phases 1–3 are
also uncommitted):

```
 M .github/copilot-instructions.md
 M adapter/mem0_adapter/autoschedule.py
 M adapter/mem0_adapter/capture.py
 M adapter/mem0_adapter/config.py
 M adapter/mem0_adapter/conversation_mcp.py
 M adapter/mem0_adapter/dispatcher.py
 M adapter/mem0_adapter/install.py
 M adapter/mem0_adapter/llm_provider.py
 M adapter/mem0_adapter/local_swap.py
 M adapter/mem0_adapter/parsers/claude_code.py
 M adapter/mem0_adapter/parsers/codex.py
 M adapter/mem0_adapter/provenance.py
 M adapter/mem0_adapter/recall.py
 M adapter/mem0_adapter/reopen.py
 M adapter/mem0_adapter/scoping.py
 M adapter/mem0_adapter/session_context.py
 M adapter/mem0_adapter/transcript.py
 M adapter/mem0_adapter/trigger.py
A  docs/handoff-2026-12-16/recall-fidelity-review-response.md
 M docs/handoff-2026-12-16/review-findings-recall-fidelity.md
 M docs/templates/copilot-instructions-memory.md
 M scripts/install.ps1
 M scripts/uninstall.ps1
 M tests/acceptance/tdd-test-cases-recall-fidelity.md
 M tests/unit/test_capture_context.py
 M tests/unit/test_config.py
 M tests/unit/test_conversation_mcp.py
 M tests/unit/test_install_harnesses.py
 M tests/unit/test_llm_provider_logic.py
 M tests/unit/test_local_swap.py
 M tests/unit/test_memory_add.py
 M tests/unit/test_memory_crud.py
 M tests/unit/test_parsers.py
 M tests/unit/test_provenance.py
 M tests/unit/test_recall.py
 M tests/unit/test_reopen.py
 M tests/unit/test_scoping.py
 M tests/unit/test_session_context.py
 M tests/unit/test_transcript_resolve.py
 M tests/unit/test_trigger.py
?? "New folder/"
?? adapter/mem0_adapter/federation.py
?? adapter/mem0_adapter/tags.py
?? docs/handoff-2026-12-16/phase-reports/
?? img/
?? scripts/patch_copilot_gateway.py
?? tests/unit/test_capture_fidelity.py
?? tests/unit/test_federation.py
?? tests/unit/test_patch_copilot_gateway.py
?? tests/unit/test_tags.py
```

`git diff --stat` (tracked files; totals across Phases 1–4):

```
 .github/copilot-instructions.md                    |  11 +-
 adapter/mem0_adapter/autoschedule.py               |  11 +-
 adapter/mem0_adapter/capture.py                    |  60 +++-
 adapter/mem0_adapter/config.py                     |  37 +++
 adapter/mem0_adapter/conversation_mcp.py           | 202 ++++++++++--
 adapter/mem0_adapter/dispatcher.py                 |   7 +-
 adapter/mem0_adapter/install.py                    | 359 ++++++++++++++++++++-
 adapter/mem0_adapter/llm_provider.py               |  97 ++++++
 adapter/mem0_adapter/local_swap.py                 |  96 +++++-
 adapter/mem0_adapter/parsers/claude_code.py        |  69 +++-
 adapter/mem0_adapter/parsers/codex.py              |  27 +-
 adapter/mem0_adapter/provenance.py                 |  38 ++-
 adapter/mem0_adapter/recall.py                     |  91 ++++--
 adapter/mem0_adapter/reopen.py                     |   2 +-
 adapter/mem0_adapter/scoping.py                    |   6 +-
 adapter/mem0_adapter/session_context.py            |  52 ++-
 adapter/mem0_adapter/transcript.py                 |  56 +++-
 adapter/mem0_adapter/trigger.py                    |  18 +-
 .../review-findings-recall-fidelity.md             |  13 +-
 docs/templates/copilot-instructions-memory.md      |  11 +-
 scripts/install.ps1                                |  26 +-
 scripts/uninstall.ps1                              |  19 +-
 tests/acceptance/tdd-test-cases-recall-fidelity.md |  79 ++++-
 tests/unit/test_capture_context.py                 |  59 ++++
 tests/unit/test_config.py                          |  54 ++++
 tests/unit/test_conversation_mcp.py                |  77 +++++
 tests/unit/test_install_harnesses.py               | 322 +++++++++++++++++-
 tests/unit/test_llm_provider_logic.py              | 218 +++++++++++++
 tests/unit/test_local_swap.py                      | 149 +++++++++
 tests/unit/test_memory_add.py                      | 178 +++++++++-
 tests/unit/test_memory_crud.py                     | 167 ++++++++++
 tests/unit/test_parsers.py                         | 304 +++++++++++++++++
 tests/unit/test_provenance.py                      |  70 +++-
 tests/unit/test_recall.py                          | 117 +++++++
 tests/unit/test_reopen.py                          |  24 +-
 tests/unit/test_scoping.py                         |  14 +-
 tests/unit/test_session_context.py                 | 123 +++++++
 tests/unit/test_transcript_resolve.py              | 114 +++++++
 tests/unit/test_trigger.py                         |  23 ++
 39 files changed, 3255 insertions(+), 145 deletions(-)
```

New untracked Phase 4 files (not in `git diff --stat`): `scripts/patch_copilot_gateway.py`
(~36 KB), `tests/unit/test_patch_copilot_gateway.py` (16 tests).

## 4. TDD coverage

### B1 — llm_provider (tests/unit/test_llm_provider_logic.py)

| Test ID | Implemented |
| --- | --- |
| T-LLM-WRAP-01 | `test_llm_wrap_01_developer_becomes_system_and_systems_coalesce` — developer→system, multiple systems coalesced into one leading `{"role":"system","content":"\n\n".join(parts)}` in encounter order, other messages/kwargs preserved, return value forwarded; wrapper applied by `_pin_llm` (anthropic, client=None) |
| T-LLM-WRAP-02 | `test_llm_wrap_02_keyword_messages_call_is_normalized` — `messages=` keyword call normalized identically |
| T-LLM-WRAP-03 | `test_llm_wrap_03_no_developer_single_system_is_unchanged` — no-op payload passes through byte-identical; double-wrap is idempotent |
| T-LLM-BED-01 | `test_llm_bed_01_build_llm_suppresses_bedrock_test_connection` — fake `mem0.llms.aws_bedrock` whose `__init__` calls `self._test_connection()`; `build_llm` constructs it without the probe firing |
| T-LLM-BED-02 | `test_llm_bed_02_verify_connection_true_keeps_the_probe` — `llm.verify_connection=true` leaves the real `_test_connection` in place (probe fires) |

### B3 — upstream mirror test

| Test ID | Implemented |
| --- | --- |
| T-LLM-OSS-01 | `test_llm_oss_01_upstream_bedrock_still_lacks_developer_handling` (`@pytest.mark.external`, read-only). Root discovery order per TDD §0 item 21: `MEM0_UPSTREAM` env → `<root>/../mem0-oss` → `<root>/../github/mem0-oss` → `~/mem0-upstream`; first containing `mem0/llms/aws_bedrock.py`, else `pytest.skip`. On this machine it **runs** via `C:\git\github\mem0-oss` and asserts the actual upstream state (see §5 for the wording deviation). |

### B2 — gateway patcher (tests/unit/test_patch_copilot_gateway.py, new)

| Test ID | Implemented |
| --- | --- |
| T-GW-01 | `test_extract_aliases_extracts_actual_minified_identifiers` (also covers the `,(()=>` paren variant via `FIXTURE_PAREN`) |
| T-GW-02 | `test_extract_aliases_fails_clearly_when_anchor_missing` (each of the four anchors removed in turn; error names the missing alias) |
| T-GW-03 | `test_replace_js_method_handles_braces_strings_comments_and_nested_templates` (`"}"`, `// }`, `/* } */`, `` `${ {a:1} }` ``; surrounding bytes unchanged; naive brace counter ends at 0) |
| T-GW-04 | `test_replace_js_method_errors_when_signature_missing` |
| T-GW-05 | `test_patch_bundle_adds_marker_once_and_is_idempotent` (marker once, `is_patched` True, `patch_bundle(patch_bundle(x)) == patch_bundle(x)`, each of the four method signatures once, `anthropicMessagesToLmMessages` present) |
| T-GW-06 | `test_responses_patch_handles_developer_tools_and_function_calls` (both responses methods; developer/system prefixes, injectSystemPrompt fallback, tools `{name,description,inputSchema}` + `t.function` fallback, tool_choice Required/none/Auto, function_call→ToolCallPart coalescing, function_call_output→ToolResultPart + orphan fallback, `fc_`/`call_id`/`completed` non-stream items, streaming `response.output_item.added`/`.function_call_arguments.delta`/`.done`/`.output_item.done`/`response.completed` with items, `countTokens` + `Math.ceil(` fallback) |
| T-GW-07 | `test_anthropic_messages_patch_normalizes_developer_and_uses_converter` (both anthropic methods; `[Developer]: ` pre-normalization, `e.system` + `[System]: ` kept, `this.anthropicMessagesToLmMessages(normalizedMessages)`, no `convertAnthropicContentToLMParts` path) |
| T-GW-08 | `test_anthropic_streaming_state_machine_and_usage_patch` (`nextIdx`, `openTextIdx`, `sawToolUse`, lazy text open, tool closes open text, `input_json_delta`, `nextIdx===0` empty-text end, `tool_use` vs `end_turn`, `countTokens`/`Math.ceil(` in `message_start`/`message_delta`) |
| T-GW-09 | `test_discover_extension_js_sorts_semver_descending` (2.15.2 > 2.9.0 > 2.14.0 across both roots; equal-version tie prefers `.vscode`; missing → None) |
| T-GW-10 | `test_cli_check_not_installed_exits_zero` |
| T-GW-11 | `test_cli_apply_check_revert_roundtrip` (check unpatched → apply "patched" + backup == original → check "patched" → apply "already-patched" (file+backup untouched) → revert byte-for-byte + backup consumed → revert "no-backup"; all exit 0) |
| T-GW-12 | `test_cli_apply_with_explicit_extension_js_and_missing_file` (explicit path patches; missing path exits non-zero with JSON error, no traceback) |
| T-GW-13 | `test_cli_apply_on_unpatchable_bundle_fails_without_backup` (exit 1, original unchanged, no backup created) |

Note: the TDD table lists 13 IDs; the file has 16 tests because T-GW-01's paren-variant,
T-GW-03's missing-signature companion, and an extra CLI check are split into separate
tests (see extras below).

### Phase-3 alignment items (A1–A4)

| Item | Implemented |
| --- | --- |
| A1 HP-7 installer wiring | `install.py`: canonical `INSTRUCTION_BLOCK` constant + `upsert-instruction`/`remove-instruction` CLI verbs. Tests: `test_instruction_block_constant_matches_template`, `test_upsert_and_remove_instruction_cli`, `test_install_ps1_upserts_instruction_files_per_harness` (static contract: claude-code → `<CLAUDE_DIR>/CLAUDE.md` from `$t.settings` parent, codex → `<CODEX_DIR>/AGENTS.md` from `$t.config` parent; no new params, TC-INS-07 green). `scripts/uninstall.ps1` removes the block for those harnesses (covered by the same static-contract test). |
| A2 HP-5 conflict surfacing | `install.ps1` detect loop prints each `$det.conflicts` warning; `llm_provider._ops_checks` reads `~/.claude/settings.json` via `install.detect_claude_conflicts`, never raises, never leaks secrets. Tests: `test_ops_checks_surfaces_claude_conflicts_never_raises`, `test_ops_checks_swallows_unreadable_claude_settings` (plus existing `test_detect_claude_conflicts_flags_claude_mem_plugin`). |
| A3 claude_code leafUuid | `parsers/claude_code.py` captures `leafUuid` from any `{"type":"last-prompt","leafUuid":...}` object even without `"uuid"` (moved out of the `if uuid:` branch). Test: `test_claude_parser_captures_leaf_uuid_from_uuidless_last_prompt` (parse regression proving `_active_branch` receives the leaf anchor). |
| A4 per-slot federation | `conversation_mcp.py` `ConversationContext` federates each auto-opened slot independently: injecting only `registry=` still federates the auto-opened `archive_index`, and vice versa; injected slots never wrapped. Test: `test_conversation_context_federates_each_auto_slot_independently` (tests/unit/test_federation.py). |

### Extra tests beyond the required IDs

- `test_extract_aliases_extracts_actual_minified_identifiers` also asserts the
  `oB(j.callId,(()=>` paren variant (T-GW-01 second-fixture requirement, kept in one test).
- `test_ops_checks_swallows_unreadable_claude_settings` — `_ops_checks` survives an
  unreadable `settings.json` (A2 hardening).
- Synthetic-bundle `node --check` was run manually (not a pytest test; node availability
  is environment-dependent) — see §2.

## 5. Decisions & deviations

1. **T-LLM-OSS-01 asserts actual upstream reality, not the TDD's aspirational wording.**
   The TDD sketch implies checking for `self._test_connection()` directly inside
   `AWSBedrockLLM.__init__` and a `verify_connection` gate discussion. In the real
   `C:\git\github\mem0-oss` checkout, `__init__` calls `self._initialize_aws_client()`
   (L80), which creates the boto3 client and calls `self._test_connection()` (L92)
   ungated; `_test_connection` is at L109 and `_format_messages_anthropic` at L151;
   neither `"developer"` nor `verify_connection` appears anywhere in the file. The test
   therefore asserts exactly that (probe reachable from `__init__` via
   `_initialize_aws_client`, ungated; no developer handling; no verify_connection),
   which is the mirror fact our `_pin_llm`/`_suppress_bedrock_test_connection` fixes
   compensate for. Suspected doc error in the TDD wording.
2. **`--apply` first-run status string is `"patched"`, not `"applied"`.** The TDD table
   says "`--apply` writes marker" without naming the status; the Phase-4 task text says
   `patched/already-patched/not-installed`, so `"patched"` is used consistently.
3. **Bedrock suppression is applied in three places** (spec said "before Memory.from_config /
   LlmFactory.create"): `_build_memory` (before `Memory.from_config`), `build_llm` (before
   `LlmFactory.create`), and it is idempotent (`_mem0_companion_suppressed` attribute), so
   repeated calls in one process are safe. Suppression monkeypatches
   `AWSBedrockLLM._test_connection` to a no-op only when `cfg.llm.get("verify_connection")`
   is not exactly `True`.
4. **Message wrapper idempotence** is tracked with `_mem0_companion_wrapped` on the function
   and `_mem0_companion_msg_wrapped` on `llm.config`, so `_pin_llm` being called twice on the
   same LLM (possible via `_build_memory` + `build_llm`) does not double-wrap.
5. **Gateway patcher replacement methods are generated from templates with alias
   placeholders** (`__VSC__`, `__UUID__`, `__HTTP__`, `__TOOL__`) rendered from
   `extract_aliases`, so the patch follows the live minified identifiers instead of
   hard-coding `de/$c/Kt/oB`. Templates preserve the real envelope fields, SSE event
   names, ping interval, error-event handling, `logRequest`, `runWithConcurrency`,
   `CancellationTokenSource`, `resolveModel/findModel/selectChatModels`, and 404/503
   handling observed in the real 2.15.2 bundle.
6. **Synthetic fixture brace-balance trick (T-GW-03):** the naive brace counter required by
   the TDD assertion counts braces inside strings too, so the fixture's `trickyMethod`
   includes `let d="{{"` to offset `let a="}"`. All four replacement templates are
   themselves naive-brace-balanced, so the whole patched bundle ends at zero.
7. **`--check` against the real extension was run read-only** (allowed by the task);
   `--apply`/`--revert` were exercised only against synthetic fixtures in tmp dirs.
   The in-memory `patch_bundle` run against the real bundle wrote only to `c:\temp`
   (deleted afterwards); the real `extension.js` is byte-identical (verified via
   `--check` still reporting `unpatched`).
8. **No new PowerShell parameters** were added (TC-INS-07 doc-lint stays green); the
   instruction upsert/remove in `install.ps1`/`uninstall.ps1` derives paths from the
   existing target table (`$t.settings`, `$t.config`).

## 6. Discoveries

- `C:\git\github\mem0-oss\mem0\llms\aws_bedrock.py:80,92,109,151` — upstream probe path is
  `__init__ → _initialize_aws_client → self._test_connection()` (ungated); no developer-role
  handling. Left as-is (read-only mirror; our side compensates in `llm_provider.py`).
- `adapter/mem0_adapter/llm_provider.py` `_pin_llm` (~L445) — the wrapper is applied at the
  very top, before the `client is None` early return, so providers without a live client
  still get normalized messages. Fixed in this phase.
- `scripts/install.ps1:93` (`& $VenvPy @cmdArgs`) — the pre-existing `test_ins_09` failure
  point: App Control blocks `C:\git\ad-hoc\mem0-install\.venv\Scripts\python.exe`.
  Environment-only; left unfixed per task instructions.
- Real gateway bundle `suhaibbinyounis.github-copilot-api-vscode-2.15.2` uses aliases
  `de/$c/Kt/oB` and contains `anthropicMessagesToLmMessages` (single-l) — the double-l
  typo variant is absent; the patcher asserts the single-l name survives patching.
  Left as-is (third-party bundle untouched).
- `tests/unit/test_mcp_audit.py::test_two_writers_no_interleaving` — known load flake;
  did not fire in the final full run. Left as-is.

## 7. Reviewer checklist

Reproduce:

```powershell
cd C:\git\mem0-companion
python -m pytest tests/unit/test_llm_provider_logic.py tests/unit/test_patch_copilot_gateway.py tests/unit/test_parsers.py tests/unit/test_install_harnesses.py tests/unit/test_conversation_mcp.py -q   # 186 passed
python -m pytest tests/unit -q   # 1002 passed, 1 failed (test_ins_09 only)
python scripts/patch_copilot_gateway.py --check   # read-only; see below
```

Key files/assertions:

- `adapter/mem0_adapter/llm_provider.py` — `_wrap_generate_response_messages`,
  `_suppress_bedrock_test_connection`, wrap call at top of `_pin_llm`, suppression calls
  in `_build_memory` and `build_llm`.
- `scripts/patch_copilot_gateway.py` — `MARKER`, `extract_aliases` (four anchors),
  `_scan_balanced` (strings/templates/comments), `replace_js_method`, `patch_bundle`
  (idempotent), CLI `--check/--apply/--revert/--extension-js` JSON output.
- `tests/unit/test_patch_copilot_gateway.py` — synthetic fixtures only; never touches the
  real extension.

**Real gateway `--check`: YES, run (read-only).** Exact output:

```
{"status": "unpatched", "path": "C:\\Users\\Frank\\.vscode\\extensions\\suhaibbinyounis.github-copilot-api-vscode-2.15.2\\dist\\extension.js"}
```
exit code 0. `--apply` was **never** run against the real extension. Additionally,
`patch_bundle` was exercised in memory against the real bundle and the result passed
`node --check` (exit 0), giving strong evidence the generated patch is syntactically
valid against the real minified code — but runtime behavior against a live gateway was
not (and per instructions must not be) tested.

Uncertainties:

- The generated gateway methods are validated by source-token assertions + `node --check`
  parse, not by executing the extension. A future live smoke test (user-driven) is the
  real acceptance gate.
- `discover_extension_js` assumes the folder-name suffix is the whole version
  (`...-2.15.2`); pre-release suffixes (e.g. `-2.16.0-beta1`) would fall back to lexical
  ordering.

## 8. Next-phase preconditions

Phase 5 can assume:

- `llm_provider` normalizes anthropic/bedrock message payloads (developer→system,
  single leading system) and suppresses the bedrock connection probe by default;
  `llm.verify_connection=true` opts back in.
- `scripts/patch_copilot_gateway.py` exists with the stable CLI contract
  (`--check/--apply/--revert/--extension-js`, JSON on stdout, statuses
  `not-installed|patched|unpatched|already-patched|reverted|no-backup|error`,
  backup suffix `.mem0-orig.bak`, marker `/* mem0-companion-gateway-patch:v1 */`) and is
  idempotent; the real extension on this machine is currently **unpatched**.
- `install.py` exposes `INSTRUCTION_BLOCK`, `upsert_instruction_block`,
  `remove_instruction_block`, `detect_claude_conflicts`, and the
  `upsert-instruction`/`remove-instruction` CLI verbs; `install.ps1`/`uninstall.ps1`
  wire CLAUDE.md/AGENTS.md instruction blocks and conflict printing without new params.
- Federation, tags/verbatim, recall/config/trigger, transcript/parsers, scoping/reopen,
  and dispatcher/autoschedule behavior from Phases 1–3 remain green (1003-test suite with
  only the known `test_ins_09` env failure).
- `tests/unit/test_llm_provider_logic.py::test_llm_oss_01_*` is marked
  `@pytest.mark.external` and skips cleanly when no upstream root exists; CI may deselect
  it with `-m "not external"`.
