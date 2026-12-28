# Phase 3 report — Cross-Harness Parity (recall-fidelity)

Branch `master` @ `439bfe2`. No commits made; all changes left in the working tree,
on top of the uncommitted Phase 1 + Phase 2 changes.

## 1. Status

**complete** — every Phase 3 scope item (1–9) is implemented and green; the only
full-suite failure is the pre-existing, environment-caused `test_ins_09`
(App Control blocks the external venv `python.exe`), reproduced identically at
clean `439bfe2` in the Phase 1 report.

## 2. Commands & results

All commands run from `C:\git\mem0-companion`.

| Command | Result |
| --- | --- |
| `python -m pytest tests/unit/test_install_harnesses.py -q` | **48 passed** |
| `python -m pytest tests/unit/test_install.py tests/unit/test_install_driver_contract.py -q` | 24 passed, **1 failed** (`test_ins_09`, pre-existing env) |
| `python -m pytest tests/unit/test_conversation_mcp.py tests/unit/test_federation.py tests/unit/test_transcript_resolve.py tests/unit/test_parsers.py tests/unit/test_install_harnesses.py tests/unit/test_reopen.py tests/unit/test_reopen_contract.py tests/unit/test_scoping.py tests/unit/test_capture_context.py tests/unit/test_capture_fidelity.py -q` | **173 passed** |
| `python -m pytest tests/unit -q` | **973 passed, 1 failed** (974 collected) |

Full-suite failure tail (the only failure):

```
FAILED tests/unit/test_install_driver_contract.py::test_ins_09_what_if_prints_plan_and_writes_nothing
  AssertionError: -WhatIf must succeed:
  install.ps1: Program 'python.exe' failed to run: ... An Application Control
  policy has blocked this file. ... 'C:\git\ad-hoc\mem0-install\.venv\Scripts\python.exe'
```

Note on a transient flake: `tests/unit/test_mcp_audit.py::test_two_writers_no_interleaving`
failed once in an intermediate full-suite run under load but passes in isolation
(`python -m pytest tests/unit/test_mcp_audit.py -q` → 21 passed) and in the final
full-suite run. `mcp_audit.py` and its test are untouched by Phase 3 (not in
`git status`), so this is a pre-existing timing flake, not a regression.

## 3. Files changed

`git status --short` (Phase 3 additions are the federation/transcript/parsers/install/scoping/reopen/dispatcher/autoschedule files, the two templates, the two scripts, and the matching test files; Phase 1/2 files also show as modified because nothing was committed):

```
 M .github/copilot-instructions.md
 M adapter/mem0_adapter/autoschedule.py
 M adapter/mem0_adapter/capture.py
 M adapter/mem0_adapter/config.py
 M adapter/mem0_adapter/conversation_mcp.py
 M adapter/mem0_adapter/dispatcher.py
 M adapter/mem0_adapter/install.py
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
?? adapter/mem0_adapter/federation.py
?? adapter/mem0_adapter/tags.py
?? docs/handoff-2026-12-16/phase-reports/
?? tests/unit/test_capture_fidelity.py
?? tests/unit/test_federation.py
?? tests/unit/test_tags.py
```

`git diff --stat` (tracked files; new files are untracked so not in the stat):

```
 .github/copilot-instructions.md                    |  11 +-
 adapter/mem0_adapter/autoschedule.py               |  11 +-
 adapter/mem0_adapter/capture.py                    |  60 +++-
 adapter/mem0_adapter/config.py                     |  37 +++
 adapter/mem0_adapter/conversation_mcp.py           | 197 +++++++++++--
 adapter/mem0_adapter/dispatcher.py                 |   7 +-
 adapter/mem0_adapter/install.py                    | 318 +++++++++++++++++++--
 adapter/mem0_adapter/local_swap.py                 |  96 ++++++-
 adapter/mem0_adapter/parsers/claude_code.py        |  67 +++--
 adapter/mem0_adapter/parsers/codex.py              |  27 +-
 adapter/mem0_adapter/provenance.py                 |  38 ++-
 adapter/mem0_adapter/recall.py                     |  91 ++++--
 adapter/mem0_adapter/reopen.py                     |   2 +-
 adapter/mem0_adapter/scoping.py                    |   6 +-
 adapter/mem0_adapter/session_context.py            |  52 +++-
 adapter/mem0_adapter/transcript.py                 |  56 +++-
 adapter/mem0_adapter/trigger.py                    |  18 +-
 .../review-findings-recall-fidelity.md             |  13 +-
 docs/templates/copilot-instructions-memory.md      |  11 +-
 scripts/install.ps1                                |  11 +-
 scripts/uninstall.ps1                              |   9 +-
 tests/acceptance/tdd-test-cases-recall-fidelity.md |  79 ++++-
 tests/unit/test_capture_context.py                 |  59 ++++
 tests/unit/test_config.py                          |  54 ++++
 tests/unit/test_conversation_mcp.py                |  77 +++++
 tests/unit/test_install_harnesses.py               | 265 ++++++++++++++++-
 tests/unit/test_local_swap.py                      | 149 ++++++++++
 tests/unit/test_memory_add.py                      | 178 +++++++++++-
 tests/unit/test_memory_crud.py                     | 167 +++++++++++
 tests/unit/test_parsers.py                         | 239 ++++++++++++++++
 tests/unit/test_provenance.py                      |  70 ++++-
 tests/unit/test_recall.py                          | 117 ++++++++
 tests/unit/test_reopen.py                          |  24 +-
 tests/unit/test_scoping.py                         |  14 +-
 tests/unit/test_session_context.py                 | 123 ++++++++
 tests/unit/test_transcript_resolve.py              | 114 ++++++++
 tests/unit/test_trigger.py                         |  23 ++
 37 files changed, 2745 insertions(+), 145 deletions(-)
```

New (untracked) Phase 3 source/test files: `adapter/mem0_adapter/federation.py`,
`tests/unit/test_federation.py`. (`adapter/mem0_adapter/tags.py`,
`tests/unit/test_tags.py`, `tests/unit/test_capture_fidelity.py` are Phase 1.)

The two handoff/TDD docs (`review-findings-recall-fidelity.md`,
`tdd-test-cases-recall-fidelity.md`) and `recall-fidelity-review-response.md`
show as modified/added — these were **pre-existing working-tree changes present
at task start** (recorded in the Phase 1 report); Phase 3 did not edit them.
`img/` and `New folder/` were likewise already present and untouched.

## 4. TDD coverage (Phase 3 test IDs)

| Test ID | Implemented |
| --- | --- |
| T-MCP-DIR-01 | `tests/unit/test_conversation_mcp.py::test_hp1_main_parses_data_dir_and_plugin_data_dir` |
| T-MCP-DIR-02 | `tests/unit/test_install_harnesses.py::test_codex_mcp_server_args_include_data_dir` (static `install.ps1` contract: per-harness `$serverEntry`/`$entryFile` with `$McpEntry, '--data-dir', $dd` inside the loop) |
| T-MCP-DIR-03 | `tests/unit/test_conversation_mcp.py::test_hp1_explicit_data_dir_precedence_over_env_and_file` (flag wins over `MEM0_CODE_DATA_DIR`) |
| T-FED-01 | `tests/unit/test_federation.py::test_discover_sibling_data_dirs_finds_only_db_dirs_excluding_primary` |
| T-FED-02 | `test_federation.py::test_federated_registry_primary_wins_and_cross_machine_fallback` |
| T-FED-03 | `test_federation.py::test_federated_registry_reads_sibling_memories_and_tombstones` |
| T-FED-04 | `test_federation.py::test_federated_registry_list_sessions_merges_dedupes_and_sorts` |
| T-FED-05 | `test_federation.py::test_federated_registry_writes_only_primary_and_close_closes_all` |
| T-FED-06 | `test_federation.py::test_federated_archive_index_searches_siblings_dedupes_and_writes_primary` |
| T-FED-07 | `test_federation.py::test_conversation_context_federates_by_default_but_not_with_injected_slots` |
| T-FED-08 | `test_federation.py::test_conversation_open_renders_sibling_archive_into_primary_renders` |
| T-FED-09 | `test_federation.py::test_local_swap_attach_reopen_status_finds_sibling_registry_session` |
| T-TRA-CC-01 | `tests/unit/test_transcript_resolve.py::test_resolve_discovers_claude_code_projects_transcript` |
| T-TRA-CC-02 | `test_transcript_resolve.py::test_resolve_claude_code_excludes_observer_and_subagents` |
| T-TRA-CC-03 | `test_transcript_resolve.py::test_resolve_discovers_codex_sessions_transcript` |
| T-TRA-CC-04 | `test_transcript_resolve.py::test_resolve_precedence_remains_copilot_payload_then_claude_then_codex` |
| T-TRA-CC-05 | `test_transcript_resolve.py::test_transcript_kinds_include_claude_code_and_codex` |
| T-PAR-CC-01 | `tests/unit/test_parsers.py::test_claude_parser_preserves_earliest_session_start` |
| T-PAR-CC-02 | `test_parsers.py::test_claude_parser_active_branch_ignores_trailing_non_message_uuid_records` |
| T-PAR-CC-03 | `test_parsers.py::test_claude_parser_uses_last_prompt_leaf_uuid_when_needed` |
| T-PAR-CC-04 | `test_parsers.py::test_claude_parser_sidechain_nodes_stay_excluded` |
| T-PAR-CC-05 | `test_parsers.py::test_claude_parser_start_offset_disconnected_parent_subchains` |
| T-PAR-CC-06 | `test_parsers.py::test_claude_parser_does_not_regress_existing_fixture` |
| T-PAR-CX-01 | `test_parsers.py::test_codex_parser_keeps_earliest_session_start_and_extracts_meta` |
| T-PAR-CX-02 | `test_parsers.py::test_codex_parser_flattens_content_blocks_and_inherits_outer_timestamp` |
| T-PAR-CX (extra) | `test_parsers.py::test_codex_parser_existing_fixture_still_parses` (regression guard) |
| T-CAP-04 | `tests/unit/test_capture_fidelity.py::test_capture_end_to_end_extracts_claude_code_and_codex_transcripts` (NEW-1: `parsed.records if parsed.records else parsed.events`) |
| T-CTX-05 | `tests/unit/test_capture_context.py::test_stop_hook_queues_capture_context_for_periodic_and_idle_handoffs` (NEW-4) |
| T-INS-CC-01 | `tests/unit/test_install_harnesses.py::test_remove_claude_block_preserves_foreign_hook_on_same_event` (+ updated `test_remove_claude_block_leaves_foreign_hooks` per §0-18) |
| T-INS-CC-02 | `test_install_harnesses.py::test_remove_claude_block_handles_managed_by_marker_group` |
| T-INS-CC-03 | `test_install_harnesses.py::test_claude_coverage_includes_session_start_in_medium_and_full` |
| T-INS-CC-04 | `test_install_harnesses.py::test_detect_claude_conflicts_flags_claude_mem_plugin` |
| T-INS-CC-05 | `test_install_harnesses.py::test_codex_hooks_render_targets_and_shape` |
| T-INS-CC-06 | `test_install_harnesses.py::test_codex_hooks_merge_remove_preserve_foreign_and_idempotent` |
| T-INS-CC-07 | `test_install_harnesses.py::test_set_codex_feature_flag_matrix` |
| T-INS-CC-08 | `test_install_harnesses.py::test_codex_mcp_server_args_include_data_dir` |
| T-INS-CC-09 | `test_install_harnesses.py::test_upsert_and_remove_instruction_block_preserve_existing_content` |
| T-INS-CC-10 | `test_install_harnesses.py::test_instruction_block_template_contains_verbatim_and_tags_guidance` |
| T-INS-CC-11 | `tests/unit/test_scoping.py::test_hp8_verified_resume_hosts_include_claude_code_and_codex` |
| T-INS-CC-12 | `tests/unit/test_reopen.py::test_reopen_04_...` / `test_reopen_06_...` (host→`unknown`) + `test_scoping.py:152-153` expect `claude --resume`/`codex resume` |
| T-INS-CC-13 | `test_install_harnesses.py::test_codex_render_write_merge_and_uninstall_roundtrip` (CLI `render-write`/`remove-hooks` codex + static `install.ps1` `--data-dir`/`set-codex-features` checks) |
| T-REOPEN-FIX-01 | `tests/unit/test_reopen.py::test_verified_cli_host_without_session_row_is_not_reopenable` |

Extra tests beyond the TDD tables: `test_parsers.py::test_codex_parser_existing_fixture_still_parses`
and the `write_claude_21x` fixture builder; the `install.ps1`/`uninstall.ps1`
static contracts are embedded inside T-INS-CC-08/13 rather than separate IDs.

## 5. Decisions & deviations

- **Group-level `_managed_by` marker on rendered Claude hooks.** `render_claude_hooks`
  now stamps each managed group with `"_managed_by": "mem0-companion"` in addition
  to the command-based match. This makes surgical removal independent of the exact
  dispatcher path/interpreter the operator installed with, and is what makes the
  pre-existing `test_uninstall_claude_removes_block_and_mcp` (which renders with
  `"py"`/`"d.py"` then removes) pass under the new group-level removal. The spec
  HP-5 explicitly allows the `_managed_by` signal as an alternative to command
  matching.
- **`set_codex_mcp_server` TOML escaping.** The existing `_toml_value` renders
  Windows paths as JSON-escaped TOML basic strings (`"C:\\..."`). T-INS-CC-08
  originally asserted the raw `str(dd)`; corrected the assertion to
  `json.dumps(str(dd))` (the rendered form). This is a test-side correction, not a
  behaviour change — the on-disk TOML is valid and round-trips.
- **`--data-dir` precedence (T-MCP-DIR-03).** Chose **flag wins** over
  `MEM0_CODE_DATA_DIR`/config.json, implemented via a filtered per-call env
  mapping (`config.load_config` itself is unchanged, so no global env mutation).
  This matches the review §2.7 decision and keeps `os.environ` untouched.
- **Federation is opt-out, not opt-in.** `ConversationContext` auto-federates
  sibling `*-plugin` data dirs only when **both** `registry` and `archive_index`
  are uninjected (and `federate=True`). Injecting either slot disables federation
  for both, so existing tests that inject fakes are unaffected.
- **`remove-hooks` extended to codex.** Previously claude-code-only; now handles
  `codex` via `remove_codex_hooks` (managed-group removal) while still erroring on
  other harnesses. `uninstall()` gained a `codex_hooks` param + `--codex-hooks`
  CLI flag so `uninstall.ps1` can strip codex `hooks.json` without routing it
  through the vscode `MARKER_KEY` check.
- **No new PowerShell params.** `install.ps1`/`uninstall.ps1` changes reuse
  existing params only, so `TC-INS-07` (param↔`docs/Installation.md` parity) stays
  green.
- **Phase 1/2 report conflicts:** none blocked Phase 3. The Phase 2 report's
  next-phase preconditions (Config knobs, trigger/session_context/recall/local_swap
  surfaces, Phase 1 surfaces) all held; nothing needed a minimal Phase 1/2 fix.

## 6. Discoveries (pre-existing issues)

- **`reopen.py:87` missing `and session`** (raised in review-response §3.1): a
  verified CLI host with no registry session row would report reopenable once
  `claude-code`/`codex` joined `VERIFIED_RESUME_HOSTS`. **Fixed** — now
  `if verified and terminal and host != "vscode" and session:`; regression test
  `test_verified_cli_host_without_session_row_is_not_reopenable`.
- **`install.ps1` shared MCP entry file** (review §2.12): `$serverEntry`/`$entryFile`
  were built once before the harness loop and reused for every harness, so the MCP
  entry never carried the per-harness `--data-dir`. **Fixed** — moved inside
  `foreach ($h in $Harnesses)` with `args = @($McpEntry, '--data-dir', $dd)` and a
  per-harness temp name.
- **`remove_claude_block` unconditional `hooks.pop`** (HP-5): deleted any hook on a
  managed event, including foreign user hooks. **Fixed** — surgical group-level
  removal (`_remove_managed_hook_groups`), event key dropped only when empty.
- **`test_mcp_audit.py::test_two_writers_no_interleaving` flake** (left as-is):
  occasionally fails under full-suite load (two subprocess writers racing on the
  audit dir); passes in isolation and on re-run. `mcp_audit.py`/test untouched by
  Phase 3 — out of scope, left unfixed.
- **`test_ins_09` env block** (left as-is): App Control policy blocks the external
  venv `python.exe`; environment-only, reproduced at clean `439bfe2`.

## 7. Reviewer checklist

Reproduce:
```
python -m pytest tests/unit/test_conversation_mcp.py tests/unit/test_federation.py tests/unit/test_transcript_resolve.py tests/unit/test_parsers.py tests/unit/test_install_harnesses.py tests/unit/test_reopen.py tests/unit/test_reopen_contract.py tests/unit/test_scoping.py tests/unit/test_capture_context.py tests/unit/test_capture_fidelity.py -q
# expect: 173 passed
python -m pytest tests/unit -q
# expect: 973 passed, 1 failed (test_ins_09 only)
```

Key assertions / files to spot-check:
- `adapter/mem0_adapter/federation.py` — writes route to primary only; reads fall
  back to siblings; `close()` closes all. Confirm `discover_sibling_data_dirs`
  never creates files in a sibling lacking a DB (inspect-only).
- `adapter/mem0_adapter/transcript.py` — Claude/Codex lookup runs **after** existing
  steps 3/4 and before `return None`; observer/subagent paths excluded; Codex glob
  needs the leading `*` for `rollout-<ts>-<sid>.jsonl`.
- `adapter/mem0_adapter/parsers/claude_code.py` — earliest `session_start`;
  message-anchored `_active_branch` with `leafUuid`; `start_offset>0` multi-chain.
- `adapter/mem0_adapter/parsers/codex.py` — `payload` envelope extraction; list
  content flattening; outer-timestamp propagation.
- `adapter/mem0_adapter/install.py` — `render-write`/`remove-hooks` codex branches,
  `set-codex-features` verb, `uninstall(codex_hooks=...)`; `render_claude_hooks`
  groups carry `_managed_by`.
- `scripts/install.ps1` — per-harness `$serverEntry` with `--data-dir $dd`;
  `if ($t.hooks)` render-write passes `--data-dir`; `if ($t.config)` calls
  `set-codex-features`. `scripts/uninstall.ps1` — codex uses `--codex-hooks`.
- `docs/templates/copilot-instructions-memory.md` + `.github/copilot-instructions.md`
  — marker-fenced verbatim/tags/`tag_match` guidance, no stale `mem0-local`
  instruction (the "Do not use any other memory server" bullet is intentional).

Uncertainties:
- `test_mcp_audit` flake is timing-dependent; a reviewer on a quieter machine may
  not see it. It is unrelated to Phase 3.
- Codex `hooks.json` event set/timeouts follow spec HP-6 (`SessionStart` 10,
  `UserPromptSubmit` 15, `PreCompact` 10, `Stop` 15); if the installed Codex build
  changes its hook contract, `CODEX_EVENTS` is the single place to adjust.

## 8. Next-phase preconditions (what Phase 4 can assume)

- `mem0_adapter.federation` exists: `discover_sibling_data_dirs`,
  `FederatedRegistry`, `FederatedArchiveIndex`, `open_federated_registry`,
  `open_federated_archive_index`. `ConversationContext(federate=True)` federates
  auto-opened slots; injected `registry`/`archive_index` bypass federation.
- `conversation_mcp.main(["--data-dir", ...])` pins the data dir (flag wins over
  env/config.json) via a filtered env mapping; `config.load_config` is unchanged.
- `transcript.resolve` discovers `claude-code` and `codex` transcripts (kinds added
  to `TRANSCRIPT_KINDS`); `parsers.claude_code`/`parsers.codex` produce earliest
  `session_start`, correct meta, flattened content, and honour `start_offset`.
- `capture.capture_session` passes `parsed.records if parsed.records else
  parsed.events` to the normalizer (NEW-1); observer/subagent skip is intact.
- `scoping.VERIFIED_RESUME_HOSTS == {vscode, copilot-cli, claude-code, codex}`;
  `reopen.status_for` requires a session row for terminal-CLI reopen.
- `dispatcher` stop branch builds `capture_context` and forwards it through
  `autoschedule.schedule_after_stop(..., capture_context=ctx)` into both
  `handoff.enqueue` calls (NEW-4).
- `install.py` renders/merges/removes Claude settings blocks and Codex `hooks.json`
  surgically, sets the `codex_hooks` feature flag, upserts/removes marker-fenced
  instruction blocks, and detects `claude-mem` conflicts; `install.ps1`/`uninstall.ps1`
  wire per-harness `--data-dir`, `set-codex-features`, and `--codex-hooks`.
- Full unit suite is green except `test_ins_09` (env-only) and the intermittent
  `test_mcp_audit` flake; Phase 4 must keep it that way.
