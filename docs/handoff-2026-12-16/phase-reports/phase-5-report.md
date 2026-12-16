# Phase 5 report — Final verification of Phases 1–4 (recall-fidelity)

Branch `master` @ `439bfe2`. No commits made; all Phase 1–4 changes remain in the
working tree. This phase ran verification only — no feature work, no edits to the
handoff/TDD docs, `C:\git\github\mem0-oss`, `img/`, or `New folder/`.

## 1. Status

**complete** — every Phase 1–4 targeted run and the full `tests/unit` suite are green
except the single pre-existing, environment-caused `test_ins_09` (App Control blocks the
external venv `python.exe`); the read-only gateway `--check` reports the real extension
`unpatched` with no backup; all 123 TDD test IDs map to real, collected, passing tests;
and all preserved invariants (TC-PI-06/07, `test_rec_06`, `test_ond_02`, TC-INS-07) are
green.

## 2. Commands & results

All commands run from `C:\git\mem0-companion`. Counts read from `--junitxml` (authoritative).

| # | Command | Result |
| --- | --- | --- |
| Phase 1 | `python -m pytest tests/unit/test_tags.py tests/unit/test_provenance.py tests/unit/test_memory_add.py tests/unit/test_memory_crud.py tests/unit/test_capture_fidelity.py -q` | **75 passed**, 0 failed, 0 skipped |
| Phase 2 | `python -m pytest tests/unit/test_config.py tests/unit/test_session_context.py tests/unit/test_recall.py tests/unit/test_local_swap.py tests/unit/test_trigger.py -q` | **150 passed**, 0 failed, 0 skipped |
| Phase 3 | `python -m pytest tests/unit/test_conversation_mcp.py tests/unit/test_federation.py tests/unit/test_transcript_resolve.py tests/unit/test_parsers.py tests/unit/test_install_harnesses.py tests/unit/test_reopen.py tests/unit/test_reopen_contract.py tests/unit/test_scoping.py tests/unit/test_capture_context.py tests/unit/test_capture_fidelity.py -q` | **178 passed**, 0 failed, 0 skipped |
| Phase 4 | `python -m pytest tests/unit/test_llm_provider_logic.py tests/unit/test_patch_copilot_gateway.py -q` | **93 passed**, 0 failed, 0 skipped (T-LLM-OSS-01 **ran**, not skipped — upstream root present) |
| Full | `python -m pytest tests/unit -q` | **1002 passed, 1 failed** (1003 collected; the 1 failure is pre-existing `test_ins_09`) |
| Gateway | `python scripts/patch_copilot_gateway.py --check` | exit **0**, `{"status": "unpatched", "path": "C:\\Users\\Frank\\.vscode\\extensions\\suhaibbinyounis.github-copilot-api-vscode-2.15.2\\dist\\extension.js"}` |

Full-suite failure tail (the only failure):

```
FAILED tests/unit/test_install_driver_contract.py::test_ins_09_what_if_prints_plan_and_writes_nothing
  AssertionError: -WhatIf must succeed:
  install.ps1: Program 'python.exe' failed to run: ... An Application Control
  policy has blocked this file. ... 'C:\git\ad-hoc\mem0-install\.venv\Scripts\python.exe'
```

Gateway `--check` post-conditions verified:
- `extension.js.mem0-orig.bak` exists? **False** (no backup created).
- `mem0-companion-gateway-patch` marker present in real `extension.js`? **False** (unpatched).

## 3. Files changed

`git status --short` (identical to the Phase 4 report — Phase 5 changed no tracked files;
the only new file is this report, under the already-untracked `phase-reports/` dir):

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

`git diff --stat` (tracked files; totals across Phases 1–4, unchanged by Phase 5):

```
 39 files changed, 3255 insertions(+), 145 deletions(-)
```

New untracked source/test/script files (not in `git diff --stat`):
`adapter/mem0_adapter/federation.py`, `adapter/mem0_adapter/tags.py`,
`scripts/patch_copilot_gateway.py`, `tests/unit/test_capture_fidelity.py`,
`tests/unit/test_federation.py`, `tests/unit/test_patch_copilot_gateway.py`,
`tests/unit/test_tags.py`, and `docs/handoff-2026-12-16/phase-reports/` (phase-1..5).

**Stray-file check:** no `.xml`/`.bak`/`.orig`/`gw_*.js`/junit files remain in the repo
(`git status` shows none; recursive repo scan for `*.xml`/`gw_*.js` excluding
`node_modules/.git/img/New folder` returned nothing). All Phase 4 `c:\temp` scratch
(`gw_*.js`, `b_*.xml`, `b_*.log`) was deleted. The only `c:\temp` files left are the
Phase 5 verification artifacts (`p5_ph1..4.{log,xml}`, `p5_full.{log,xml}`,
`p5_audit*.py`), which live outside the repo and are not part of the deliverable.

**Live-data check:** `~/.mem0/config.json` LastWriteTime is `2026-12-09 23:43:51` —
untouched by this work (today is 2026-12-16). The `~/.mem0/vscode-copilot-plugin/*`
files written today are the **live plugin's own runtime activity** (its hooks archiving
this very chat session `814194f0-…`), not the pytest runs — every test uses `tmp_path`.
No repo `config.json` is modified (`git status -- "*config.json"` empty).

## 4. TDD coverage (aggregate)

Method: extracted every `T-*`/`TC-*` ID from the TDD doc, mapped each to a test function
via (a) the `# ---- T-XXX` comment / `"""T-XXX.` docstring annotation parsed with `ast`,
(b) the exact function name the TDD table specifies, and (c) the rename documented in the
Phase 2/3 reports; then cross-checked each mapped function against the full-run junitxml
(parametrized `[case]` suffixes stripped).

**Totals: 123 required IDs → 123 mapped to real, collected, passing tests. 0 missing,
0 red, 0 unexpectedly skipped.** (T-LLM-OSS-01 ran green because the upstream root
`C:\git\github\mem0-oss` is present; it would `pytest.skip` cleanly when absent.)

Breakdown of how the 123 resolve:
- **100** carry an in-file `T-XXX` annotation and pass.
- **15** pass under the exact function name the TDD table specifies but lack the
  `# T-XXX` comment annotation (see §6 minor item): T-CFG-02/03, T-SES-02..07,
  T-REC-TAG-02/03, T-REC-DED-02/03/04, T-REC-FMT-02, T-FED-08.
- **7** pass under a Phase-report-documented rename: T-LSW-02..07 →
  `test_lsw_02..07_*`, T-MCP-DIR-02 → `test_codex_mcp_server_args_include_data_dir`.
- **1** is a meta-item (T-INS-CC-12) satisfied by updated existing tests, all passing:
  `test_reopen_04_existing_archive_is_offered_without_a_command`,
  `test_reopen_06_stored_archive_path_must_exist`,
  `test_har_04_resume_command_mapping` (asserts `claude --resume sess-1` /
  `codex resume sess-1`), `test_hp8_verified_resume_hosts_include_claude_code_and_codex`.

Full ID → test map (all `pass`):

| ID | test | ID | test |
| --- | --- | --- | --- |
| T-TAG-01 | test_tags_module_is_stdlib_only_and_max_is_20 | T-TAG-02 | test_has_fenced_code_detects_backtick_and_tilde_fences |
| T-TAG-03 | test_normalize_tag_and_normalize_tags | T-TAG-04 | test_normalize_tags_caps_at_20 |
| T-TAG-05 | test_extract_hashtags_from_runbook_ignores_code_headings_numeric_and_urls | T-TAG-06 | test_extract_hashtags_ignores_tilde_fences_and_inline_code |
| T-TAG-07 | test_merge_tags_explicit_then_inline_dedupe_and_cap | T-PRV-TAG-01 | test_registry_migrates_legacy_memories_to_add_tags_json |
| T-PRV-TAG-02 | test_link_memory_persists_tags_and_none_preserves_previous_tags | T-PRV-TAG-03 | test_update_memory_tags_and_readers_parse_tags |
| T-ADD-01 | test_verbatim_true_calls_add_infer_false_without_llm | T-ADD-02 | test_verbatim_false_forces_infer_true_with_instructions |
| T-ADD-03 | test_verbatim_omitted_fenced_code_under_4000_auto_selects_verbatim | T-ADD-04 | test_verbatim_omitted_fenced_code_over_4000_falls_back_to_infer_true |
| T-ADD-05 | test_verbatim_omitted_plain_prose_falls_back_to_infer_true | T-ADD-06 | test_verbatim_redacts_secrets_but_preserves_commands_and_os_paths |
| T-ADD-07 | test_memory_add_merges_tags_into_metadata_and_registry | T-ADD-08 | test_memory_add_prompt_typeerror_retries_without_prompt |
| T-ADD-09 | test_memory_add_schema_has_verbatim_and_tags | T-ADD-10 | test_memory_add_response_includes_verbatim_and_tags_on_error |
| T-CRUD-01 | test_memory_update_with_tags_updates_registry_and_payload | T-CRUD-02 | test_memory_update_without_tags_preserves_existing_tags_and_skips_payload_patch |
| T-CRUD-03 | test_memory_update_with_empty_tags_clears_tags | T-CRUD-04 | test_memory_update_survives_payload_patch_exception |
| T-CRUD-05 | test_memory_update_schema_has_tags | T-CRUD-06 | test_memory_search_forwards_explicit_tags_and_tag_match |
| T-CRUD-07 | test_memory_search_without_tags_does_not_force_hard_tag_filter | T-CRUD-08 | test_memory_search_schema_has_tags_and_tag_match |
| T-CRUD-09 | test_memory_search_rejects_invalid_tag_match | T-CRUD-10 | test_memory_row_and_sources_include_tags_and_verbatim |
| T-CAP-01 | test_capture_instructions_include_verbatim_and_negative_claim_rules | T-CAP-02 | test_capture_session_attaches_user_hashtags_to_batch_metadata_and_registry |
| T-CAP-03 | test_capture_skips_claude_mem_observer_and_subagent_paths | T-CAP-04 | test_capture_end_to_end_extracts_claude_code_and_codex_transcripts |
| T-CFG-01 | test_config_exposes_recall_fidelity_defaults | T-CFG-02 | test_config_honors_recall_fidelity_overrides_from_config_json |
| T-CFG-03 | test_config_validates_new_numeric_knobs | T-SES-01 | test_rf14_assistant_stop_tool_result_and_tool_failure_are_active_evidence |
| T-SES-02 | test_rf14_old_event_with_fresh_transcript_mtime_resolves_cwd_high | T-SES-03 | test_rf14_old_event_without_transcript_stays_manual |
| T-SES-04 | test_rf14_old_event_with_stale_transcript_mtime_stays_manual | T-SES-05 | test_rf14_live_transcript_window_is_configurable_and_bounded |
| T-SES-06 | test_rf14_live_transcript_extension_requires_cwd_root_match | T-SES-07 | test_rf13_manual_session_id_contract_unchanged |
| T-REC-TAG-01 | test_rank_boosts_memories_with_matching_explicit_hashtags | T-REC-TAG-02 | test_rank_boosts_matching_query_words_against_tags |
| T-REC-TAG-03 | test_rank_without_tags_matches_existing_formula | T-REC-DED-01 | test_dedupe_same_session_default_still_one_per_session |
| T-REC-DED-02 | test_dedupe_same_session_keeps_all_manual_and_memory_add_items | T-REC-DED-03 | test_dedupe_same_session_allows_two_high_score_siblings |
| T-REC-DED-04 | test_dedupe_same_session_first_item_kept_even_below_sibling_min_score | T-REC-FMT-01 | test_format_recall_renders_tags_and_groups_consecutive_session_headers |
| T-REC-FMT-02 | test_format_recall_budget_still_enforced_with_tags | T-LSW-01 | test_lsw_01_tags_any_filter_and_postfilter |
| T-LSW-02 | test_lsw_02_tags_all_filter_and_postfilter | T-LSW-03 | test_lsw_03_no_tags_no_tag_filter |
| T-LSW-04 | test_lsw_04_rank_receives_query_and_query_tags | T-LSW-05 | test_lsw_05_is_explicit_recall_query (+ test_lsw_05b_cfg_phrase_case_insensitive) |
| T-LSW-06 | test_lsw_06_explicit_query_bypasses_unseen | T-LSW-07 | test_lsw_07_non_explicit_query_uses_unseen |
| T-TRG-TAG-01 | test_turn2_explicit_memory_and_hashtag_prompts_trigger_search | T-MCP-DIR-01 | test_hp1_main_parses_data_dir_and_plugin_data_dir |
| T-MCP-DIR-02 | test_codex_mcp_server_args_include_data_dir | T-MCP-DIR-03 | test_hp1_explicit_data_dir_precedence_over_env_and_file |
| T-FED-01 | test_discover_sibling_data_dirs_finds_only_db_dirs_excluding_primary | T-FED-02 | test_federated_registry_primary_wins_and_cross_machine_fallback |
| T-FED-03 | test_federated_registry_reads_sibling_memories_and_tombstones | T-FED-04 | test_federated_registry_list_sessions_merges_dedupes_and_sorts |
| T-FED-05 | test_federated_registry_writes_only_primary_and_close_closes_all | T-FED-06 | test_federated_archive_index_searches_siblings_dedupes_and_writes_primary |
| T-FED-07 | test_conversation_context_federates_by_default_but_not_with_injected_slots | T-FED-08 | test_conversation_open_renders_sibling_archive_into_primary_renders |
| T-FED-09 | test_local_swap_attach_reopen_status_finds_sibling_registry_session | T-TRA-CC-01 | test_resolve_discovers_claude_code_projects_transcript |
| T-TRA-CC-02 | test_resolve_claude_code_excludes_observer_and_subagents | T-TRA-CC-03 | test_resolve_discovers_codex_sessions_transcript |
| T-TRA-CC-04 | test_resolve_precedence_remains_copilot_payload_then_claude_then_codex | T-TRA-CC-05 | test_transcript_kinds_include_claude_code_and_codex |
| T-PAR-CC-01 | test_claude_parser_preserves_earliest_session_start | T-PAR-CC-02 | test_claude_parser_active_branch_ignores_trailing_non_message_uuid_records |
| T-PAR-CC-03 | test_claude_parser_captures_leaf_uuid_from_uuidless_last_prompt (+ test_claude_parser_uses_last_prompt_leaf_uuid_when_needed) | T-PAR-CC-04 | test_claude_parser_sidechain_nodes_stay_excluded |
| T-PAR-CC-05 | test_claude_parser_start_offset_disconnected_parent_subchains | T-PAR-CC-06 | test_claude_parser_does_not_regress_existing_fixture |
| T-PAR-CX-01 | test_codex_parser_keeps_earliest_session_start_and_extracts_meta | T-PAR-CX-02 | test_codex_parser_flattens_content_blocks_and_inherits_outer_timestamp (+ test_codex_parser_existing_fixture_still_parses) |
| T-CTX-05 | test_stop_hook_queues_capture_context_for_periodic_and_idle_handoffs | T-INS-CC-01 | test_remove_claude_block_preserves_foreign_hook_on_same_event |
| T-INS-CC-02 | test_remove_claude_block_handles_managed_by_marker_group | T-INS-CC-03 | test_claude_coverage_includes_session_start_in_medium_and_full |
| T-INS-CC-04 | test_detect_claude_conflicts_flags_claude_mem_plugin | T-INS-CC-05 | test_codex_hooks_render_targets_and_shape |
| T-INS-CC-06 | test_codex_hooks_merge_remove_preserve_foreign_and_idempotent | T-INS-CC-07 | test_set_codex_feature_flag_matrix |
| T-INS-CC-08 | test_codex_mcp_server_args_include_data_dir | T-INS-CC-09 | test_upsert_and_remove_instruction_block_preserve_existing_content |
| T-INS-CC-10 | test_instruction_block_template_contains_verbatim_and_tags_guidance | T-INS-CC-11 | test_hp8_verified_resume_hosts_include_claude_code_and_codex |
| T-INS-CC-12 | test_reopen_04/06 + test_har_04_resume_command_mapping + test_hp8_verified_resume_hosts (meta) | T-INS-CC-13 | test_codex_render_write_merge_and_uninstall_roundtrip |
| T-REOPEN-FIX-01 | test_verified_cli_host_without_session_row_is_not_reopenable | T-LLM-WRAP-01 | test_llm_wrap_01_developer_becomes_system_and_systems_coalesce |
| T-LLM-WRAP-02 | test_llm_wrap_02_keyword_messages_call_is_normalized | T-LLM-WRAP-03 | test_llm_wrap_03_no_developer_single_system_is_unchanged |
| T-LLM-BED-01 | test_llm_bed_01_build_llm_suppresses_bedrock_test_connection | T-LLM-BED-02 | test_llm_bed_02_verify_connection_true_keeps_the_probe |
| T-LLM-OSS-01 | test_llm_oss_01_upstream_bedrock_still_lacks_developer_handling (ran; skips if no upstream) | T-GW-01 | test_extract_aliases_extracts_actual_minified_identifiers |
| T-GW-02 | test_extract_aliases_fails_clearly_when_anchor_missing | T-GW-03 | test_replace_js_method_handles_braces_strings_comments_and_nested_templates |
| T-GW-04 | test_replace_js_method_errors_when_signature_missing | T-GW-05 | test_patch_bundle_adds_marker_once_and_is_idempotent |
| T-GW-06 | test_responses_patch_handles_developer_tools_and_function_calls | T-GW-07 | test_anthropic_messages_patch_normalizes_developer_and_uses_converter |
| T-GW-08 | test_anthropic_streaming_state_machine_and_usage_patch | T-GW-09 | test_discover_extension_js_sorts_semver_descending |
| T-GW-10 | test_cli_check_not_installed_exits_zero | T-GW-11 | test_cli_apply_check_revert_roundtrip |
| T-GW-12 | test_cli_apply_with_explicit_extension_js_and_missing_file | T-GW-13 | test_cli_apply_on_unpatchable_bundle_fails_without_backup |
| TC-INS-07 | test_ins_07_param_and_doc_lists_match_both_ways | TC-PI-06 | test_pi_06_stale_sessions_are_ignored |
| TC-PI-07 | test_pi_07_manual_session_id_and_row | | |

## 5. Decisions & deviations

- **T-LLM-OSS-01 read-only mirror decision (TDD §0 item 21).** The maintainer updated the
  TDD doc for the read-only `mem0-oss` mirror; the test asserts the *actual* upstream state
  (`AWSBedrockLLM.__init__ → _initialize_aws_client → self._test_connection()` ungated; no
  `"developer"` handling; no `verify_connection`), which is what our `llm_provider` fixes
  compensate for. Left as-is per instructions; not edited.
- **Test-ID annotation gap (minor, non-blocking).** 23 of the 123 IDs pass under either the
  exact TDD-specified function name (15) or a Phase-report-documented rename (7), plus 1
  meta-item, but do not carry a `# T-XXX` comment / `"""T-XXX.` docstring in the test file.
  Coverage is complete; only the grep-by-ID convenience is affected. Not fixed here (would
  be a test-file edit outside verification scope); listed as a deferred minor item in §8.
- **No Phase-1..4 report conflicts surfaced** during verification; all four reports'
  claimed counts are consistent with the re-runs (Phase 4 report's "1002 passed, 1 failed"
  matches this Phase 5 full run exactly).

## 6. Discoveries

- `tests/unit/test_install_driver_contract.py::test_ins_09_what_if_prints_plan_and_writes_nothing`
  — **pre-existing, environmental, left as-is.** App Control blocks
  `C:\git\ad-hoc\mem0-install\.venv\Scripts\python.exe` invoked by `scripts/install.ps1:93`
  (`& $VenvPy @cmdArgs`). Reproduced identically in the Phase 1–4 reports and at clean
  `439bfe2`; not caused by this work.
- `tests/unit/test_mcp_audit.py::test_two_writers_no_interleaving` — **did NOT flake** in
  this Phase 5 full run (0 skips, 1 failure total = `test_ins_09` only). Known intermittent
  load flake; passes in isolation.
- **Test-ID annotation gap** (see §5): 23 IDs lack an in-file `T-XXX` annotation though the
  tests exist and pass. Left as-is (documentation nit, out of verification scope).
- No new bugs found in Phases 1–4 code during verification; no fixes were required.

## 7. Reviewer checklist

Reproduce:

```powershell
cd C:\git\mem0-companion
python -m pytest tests/unit/test_tags.py tests/unit/test_provenance.py tests/unit/test_memory_add.py tests/unit/test_memory_crud.py tests/unit/test_capture_fidelity.py -q        # 75 passed
python -m pytest tests/unit/test_config.py tests/unit/test_session_context.py tests/unit/test_recall.py tests/unit/test_local_swap.py tests/unit/test_trigger.py -q                  # 150 passed
python -m pytest tests/unit/test_conversation_mcp.py tests/unit/test_federation.py tests/unit/test_transcript_resolve.py tests/unit/test_parsers.py tests/unit/test_install_harnesses.py tests/unit/test_reopen.py tests/unit/test_reopen_contract.py tests/unit/test_scoping.py tests/unit/test_capture_context.py tests/unit/test_capture_fidelity.py -q   # 178 passed
python -m pytest tests/unit/test_llm_provider_logic.py tests/unit/test_patch_copilot_gateway.py -q                                                                                      # 93 passed
python -m pytest tests/unit -q                                                                                          # 1002 passed, 1 failed (test_ins_09 only)
python scripts/patch_copilot_gateway.py --check                                                                         # exit 0, status "unpatched"
```

Key files / assertions:
- `adapter/mem0_adapter/llm_provider.py` — `_wrap_generate_response_messages`,
  `_suppress_bedrock_test_connection`, wrap at top of `_pin_llm`.
- `scripts/patch_copilot_gateway.py` — `extract_aliases` (4 anchors), `replace_js_method`
  (brace/string/template/comment aware), idempotent `patch_bundle`, JSON CLI.
- `tests/unit/test_patch_copilot_gateway.py` — synthetic fixtures only; never touches the
  real extension.
- `adapter/mem0_adapter/federation.py`, `tags.py` — new modules, fully covered.

**Gateway `--check` output (read-only, this phase):**
```
{"status": "unpatched", "path": "C:\\Users\\Frank\\.vscode\\extensions\\suhaibbinyounis.github-copilot-api-vscode-2.15.2\\dist\\extension.js"}
```
exit 0. Confirmed: real `extension.js` has no patch marker and no `.mem0-orig.bak` exists.
`--apply`/`--revert` were **never** run against the real extension.

Uncertainties:
- The generated gateway methods are validated by source-token assertions + `node --check`
  parse (Phase 4), not by executing the live extension. Runtime behavior against a live
  gateway remains untested (per instructions).
- `discover_extension_js` sorts by the folder-name version suffix; pre-release suffixes
  (e.g. `-2.16.0-beta1`) fall back to lexical ordering (documented Phase 4 §7).

## 8. Remaining work / release notes

**Not done in code (requires a human / live host before release):**
1. **Real gateway `--apply` + live smoke test.** Run `python scripts/patch_copilot_gateway.py
   --apply` against the installed `github-copilot-api-vscode` extension on a machine where
   a live Copilot gateway conversation can be exercised, confirm developer/system prompts,
   tool calls, and token usage flow correctly, then `--revert` to restore. This phase only
   ran read-only `--check`.
2. **Live Claude Code host verification.** Install with the `claude-code` harness against a
   real `~/.claude` (or `CLAUDE_CONFIG_DIR`), confirm SessionStart hooks, transcript
   discovery (`projects/*/<sid>.jsonl`), `CLAUDE.md` instruction upsert, and reopen
   (`claude --resume <sid>`).
3. **Live Codex host verification.** Install with the `codex` harness against a real
   `~/.codex` (or `CODEX_HOME`), confirm `hooks.json` merge, `codex` feature flag, transcript
   discovery (`sessions/*/*/*/<sid>*.jsonl`), `AGENTS.md` upsert, and reopen
   (`codex resume <sid>`).
4. **Federation across real sibling data dirs.** Exercise `open_federated_registry` with
   two real harness data dirs to confirm cross-machine reopen and archive rendering.

**Known deferred minor items (non-blocking):**
- Add `# T-XXX` / `"""T-XXX.` annotations to the 23 tests that currently pass under
  doc-specified or renamed names (grep-by-ID audit convenience only; coverage is complete).
- `test_ins_09` will pass once the App Control policy allows the external venv `python.exe`
  (environment change, not a code change).
- `test_mcp_audit::test_two_writers_no_interleaving` remains a known intermittent load
  flake (passes in isolation; did not fire this run).

**Release readiness:** Phases 1–4 are functionally complete and green in the working tree
(1002/1003 unit tests, the 1 failure being the unrelated App Control environment issue).
All 123 TDD IDs are covered by passing tests and all preserved invariants hold. The only
gates before shipping are the manual/live-host validations in items 1–4 above.
