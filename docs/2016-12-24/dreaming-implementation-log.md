MEMORY DREAMING IMPLEMENTATION LOG

Baseline
- Commit: f2f9cb53764ad6e70899ec08a32546b69561c84e.
- Branch: feature/dreaming-phase-1a (user override; do not create feature/dreaming).
- Environment: .venv, Python 3.11.15, pytest 9.2.0.
- Every unit run deselects tests/unit/test_vendoring.py::test_ven_02_patch_block_appended_exactly_once because it re-syncs adapter/core.
- Baseline command: .venv\Scripts\python.exe -m pytest tests\unit -q --tb=short --deselect tests/unit/test_vendoring.py::test_ven_02_patch_block_appended_exactly_once
- Baseline result: 1010 passed, 1 skipped, 1 deselected.
- A repeat run had one pre-existing failure: tests/unit/test_mcp_audit.py::test_two_writers_no_interleaving. Do not fix baseline failures.
- adapter/core is never staged or modified. If changed, restore with git checkout -- adapter/core.

Current phase/step
- Phases 1A, 1B, 1C and 2 have been implemented and hardened on feature/dreaming-phase-1a. The final hardening pass covers runtime recall, Stage 2A/2B/2C, Stage 3, scheduler adapters, status and commit ordering.
- RED commits: 272eaaf, 717d4c6, aaf673f, 0f262ff, ce46f25, ee73742, 95288d3.
- Test-only fixture correction: a94917e adds parser_version="1" to the MCP session fixture.
- Latest full unit result: 1580 passed, 1 deselected, with one unrelated pre-existing/environmental failure in test_no_cloud_runtime.py::test_net_03_patched_memory_core_makes_no_cloud_request_with_key_set (invalid empty user identity; also fails in isolation). Performance: 7 passed. Python compilation and git diff --check passed.
- PATCH-DREAM-001 F-2 RED: ddc0432. F-2 GREEN: capture now increments active adds after reinforcement/dedupe, evaluates the persisted counter on both full and message-only paths, and treats ledger/trigger failures as best effort. Focused F-2 and reinforcement regression tests pass; the disabled-Dream path no longer creates a ledger.
- PATCH-DREAM-001 F-3 RED: fd59665. F-3 GREEN: idle runs use cfg.python_exe and --data-dir, the adapter cwd, DEVNULL streams, detached Windows/POSIX flags, a non-blocking dream-lock guard, and an error result for OSError. Focused F-3 tests pass. Full run: 1582 passed, 1 deselected; the known MCP audit test passed in isolation, and the unrelated no-cloud identity failure remains.
- PATCH-DREAM-001 F-5 RED: 79cb836. F-5 GREEN: delete cascade accepts only ok/missing artifact patch results and returns retryable cascade-incomplete for every other status. Focused F-5 tests pass. Full run: 1585 passed, 1 deselected; only the unrelated no-cloud identity failure remains.
- PATCH-DREAM-001 F-8 RED: daf622b. F-8 GREEN: the spawned lock waiter reports waiting before FileLock, and the parent waits for that signal, holds for 0.5 s, then requires elapsed >= 0.3 s. The lock suite and five consecutive runs of the formerly flaky test pass. Full run: 1585 passed, 1 deselected; only the unrelated no-cloud identity failure remains.
- PATCH-DREAM-001 F-1 RED: 74bdfd0. F-1 GREEN: added bounded ASCII stage templates and prompt routing for every LLM call, prompt_version in run summaries, and complete Stage 7B pins/projects/tags input with the decisions encounter filter. Focused prompt/runtime tests pass. Full run: 1589 passed, 1 deselected; only the unrelated no-cloud identity failure remains. OPERATOR smoke plan not run.
- PATCH-DREAM-001 F-4 RED: b1323d5. F-4 GREEN: restored the Task Scheduler XML namespace and allowlisted only its exact URI in the no-cloud audit; other non-loopback URLs remain flagged. Focused scheduler/no-cloud tests pass. Full run: 1590 passed, 1 deselected; only the unrelated no-cloud identity failure remains. OPERATOR scheduler install/status/uninstall not run.
- PATCH-DREAM-001 F-6 RED: 0f9e4c4. F-6 GREEN: added operator-run live reinforcement and Dream scenarios covering scratch-user cleanup, plan immutability, duplicate archival and APPLIED journals, MERGE uuid5 insertion with dense/BM25 vectors, hybrid recall, and rollback. Python compilation and diff checks pass; the live tests were deliberately not executed. OPERATOR live run remains open. Fixture correction d9c3e7f preserves BM25 vectors when replacing dense vectors.
- PATCH-DREAM-001 F-7 RED: 6949cfe. F-7 GREEN: ArchiveStore.gc accepts an optional skip_sessions set, and ledger.unexamined_sessions reads provenance read-only to find sessions owning non-tombstoned memories with missing or NULL epistemic_status. Focused archive/ledger tests: 35 passed. No caller is added; future callers pass the set while Dream is enabled.
- PATCH-DREAM-001 F-9: documented the actual module mapping in design Section 15.1: runtime orchestration, commit_core/committer Stage 10, and runctl volume trigger. Documentation only; no production code change.
- PATCH-DREAM-001 F-6 isolation correction: c5eb530 gives each live test a unique Qdrant collection and history database, disables Mem0 telemetry, and drops the scratch collection during teardown. The live tests remain unexecuted by the coding agent.
- Final validation: focused patch tests 156 passed; full unit suite 1592 passed, 1 deselected, 1 failed (the known unrelated test_no_cloud_runtime.py::test_net_03_patched_memory_core_makes_no_cloud_request_with_key_set invalid-user-identity failure); performance 7 passed. Python compilation and git diff --check passed. adapter/core is unchanged. OPERATOR items remain open: F-1 real-model smoke plan, F-4 scheduler install/status/uninstall, and F-6 live integration run.
- Focused Dream/status/scheduler/transcript/commit/analyzer tests passed. Earlier full-suite runs had the known intermittent test_mcp_audit.py::test_two_writers_no_interleaving failure; the latest full run passed and adapter/core remained unchanged.

PATCH-DREAM-002 (deployment bug fixes)
- B-1 RED: e889513. B-1 GREEN: d053c7e. Bedrock Converse messages now use content blocks, preserve existing blocks, and forward temperature except for reasoning endpoints. Offline botocore service-model validation passes.
- B-2 RED: 1399669. B-2 GREEN: 5c25086. Corrected cluster-key/member unpacking and added direct, cache, pipeline-guard, and real-pipeline plan regressions.
- B-3 RED: bc46100. B-3 GREEN: 0759c62. Dream inserts and rollback text restoration now use Mem0's public vector_store.insert; Dream payloads use Mem0's lemmatizer when available. The three affected commit fixtures now supply FakeMemory.
- B-4 RED: 0b352b2. B-4 GREEN: b3cac86. Restricted repair retries to pydantic ValidationError, mapped Bedrock/HTTP provider reasons, disabled failing tiers, and bounded/redacted diagnostics. Follow-up RED: 0b51ad3; follow-up GREEN: 98a6c9c sanitizes run-failure logs/results and commit write-failure diagnostics. Prompt-safety RED: 771751b; prompt-safety GREEN: 3082a16 prevents SDK validation text from entering the ladder and persists exception types/provider reasons instead of raw exception text. Final edge-case RED: e5e9261; final GREEN: 5c583ae handles llm-unreachable, redacts string log fields, returns diagnostics on early apply deferral, and guarantees live collection cleanup when close fails.
- B-5 RED: 5fe47fe. B-5 GREEN: 1c70b80. Apply results now include sanitized errors, llm_calls, and token_usage from the run summary.
- B-7 RED: 2280a26. B-7 GREEN: 5ff67fe. Repaired the dedupe smoke stub, live fixture dependency skips, offline OpenAI configuration, fail-safe scratch cleanup, and removed the hybrid embedding wrapper. Offline fixture regressions pass; OPERATOR live tests were not executed.
- B-6 was not adopted (optional). Existing build_llm stack-path injection remains unchanged; no credential logic was added.
- Final targeted review follow-up: RED `068886f` / GREEN `b4502c5` exclude raw snapshot/proposal payloads from run summaries, sanitize commit rejection reasons, and cover provider fallback boundaries. RED `3748ab0` / GREEN `e54e062` add initial apply-deferral diagnostics and recursive log redaction. RED `b870d4f` / GREEN `ffe83ca` preserve the documented capability fallback, sanitize pipeline errors, and retain diagnostics after commit failures.
- Latest validation: focused Dream/LLM/commit/privacy tests passed; full unit suite has only the known unrelated test_no_cloud_runtime.py::test_net_03_patched_memory_core_makes_no_cloud_request_with_key_set invalid-user-identity failure; smoke passed with RUN_SMOKE_TOUCH_LIVE=1; performance: 2 passed; Python compilation passed. adapter/core and requirements files are unchanged. The branch has local commits and has not been pushed in this task.
- Latest validation: full unit suite 1613 passed, 1 deselected, 1 failed (the known unrelated test_no_cloud_runtime.py::test_net_03_patched_memory_core_makes_no_cloud_request_with_key_set invalid-user-identity failure). Smoke: 177 passed with RUN_SMOKE_TOUCH_LIVE=1 because the session live-tree guard detected unrelated host changes. Performance: 2 passed. Focused Dream/LLM/commit/privacy tests passed. adapter/core and requirements files are unchanged.
- OPERATOR items remain open: run tests/integration/test_reinforce_live.py and test_dream_live.py with mem0ai/fastembed; run scratch dream plan/apply with orientation enabled; retrieve an inserted Dream point with vectors and confirm a non-empty bm25 entry. The branch has local commits and has not been pushed in this task.

PATCH-DREAM-003 (post-live-verification fixes)
- C-1 RED: 2e8f19f. C-1 GREEN: abeb02a. Added allowlisted ProviderError metadata, one temperature drop per tier after an llm-config rejection, immediate retry without a rung or repair, and one llm_temperature_dropped event per tier. Updated design Section 10.3 rule 2. Focused Bedrock/runner tests, smoke, and performance passed; the full unit suite retains the known unrelated identity failure.
- C-2 RED: d2ffdcd. C-2 GREEN: 02fbfec. Provider diagnostics now retain only the exception class, reason, safe provider code, and rejected parameter names. Validation repair messages use field locations and rules without input text. Existing privacy tests passed; smoke and performance passed. The intermittent MCP audit test passed in isolation.
- C-3 RED: f1db653. C-3 GREEN: 37b25ac. Added DomainCategory matching categories.USER_WRITABLE, constrained ConsolidationProposal.categories, reused the literal in synthesis/category fields, and named allowed categories in the required prompts. Focused schema/prompt/repair tests, smoke, and performance passed; the full unit suite retains the known unrelated identity failure.
- C-4 RED: 0245456. C-4 GREEN: be7f834. json_object requests now include the schema instruction for every provider exactly once, including validation repair retries. Updated design Section 10.3 item 4. Focused tests, smoke, and performance passed; the intermittent MCP audit test passed in isolation.
- C-5 RED: a31996c. C-5 GREEN: edb1e78. The lemmatizer wiring test now stubs mem0 modules instead of importing mem0. The focused test passes in both the stack venv and README venv without mem0, fastembed, or boto3.
- Final validation: focused Dream/LLM/prompt/runtime tests passed in both environments. Stack-venv full unit run has only the known unrelated test_no_cloud_runtime.py::test_net_03_patched_memory_core_makes_no_cloud_request_with_key_set identity failure. README-venv full unit run additionally has the known intermittent test_mcp_audit.py::test_two_writers_no_interleaving failure; that test passes in isolation. Smoke passed with RUN_SMOKE_TOUCH_LIVE=1, performance passed (2 tests), and Python compilation passed. adapter/core and requirements files are unchanged. The README venv used for validation reports numpy absent despite the patch document describing it as present; no dependency files were changed.
- OPERATOR items remain open: run dream plan and dream run on a model that refuses temperature and verify one llm_temperature_dropped event per tier with no llm_error events; provoke a provider failure and verify safe diagnostics without prompt text; run a real Stage 3 consolidation and verify no invalid-category rejection. The branch has local commits and has not been pushed in this task. The pre-existing uncommitted edit to patch-dream-003.md was left untouched and unstaged.

PATCH-DREAM-004 (scale, scheduler and recovery fixes)
- P4-1 RED: 821130d. GREEN: 878b21b. Windows task XML now places StartWhenAvailable under Settings; structural XML regression and scheduler tests pass.
- P4-2 RED: e09eb35. GREEN: 2c36080. Added blocked NumPy edges, pure-Python fallback, encounter indexing, vector-free summaries and Stage 1 timeout handling. Follow-up RED: b14b20d / GREEN: d84f9d3 fixes matrix ordering; RED: 72c6f7b / GREEN: f56f5af stores float32 vectors lazily while retaining exact float64 boundary values.
- P4-3 RED: a94f9e3. GREEN: 13ce8cf. Stage 8 decay is quantized, no-op suppressed, oldest-first capped by max_decay_mutations_per_run=500, and score-only mutations use a separate validator cap. Follow-up RED/GREEN: e9f5659 / cbca383 keeps mixed decay/archive fields destructive.
- P4-4 RED: 73b665c. GREEN: 2bf55f5. Restore filters ledger state columns and reports a kept Qdrant change when the ledger update fails.
- P4-5 RED: 1489d1f. GREEN: cbeba31. Added Qdrant snapshot list/delete APIs and retention pruning for recorded Dream snapshots and backups only; foreign snapshots and delete failures are safe.
- P4-6 RED: 00c0a29. GREEN: 83e5c5d. Both commit paths persist qdrant_snapshot_name and ledger_backup_path; index-only commits store a null snapshot name.
- P4-7/P4-8 RED: ebf9336. GREEN: c1ef36b. Reconciliation marks stale RUNNING rows FAILED with killed-or-crashed; rollback dry-run returns would_restore and would_conflict without writes. Final dry-run coverage: e9f5659 / cbca383 includes new inserts and ledger-only rows.
- P4-9 RED: d0f1127. GREEN: 0473de1. Default runs honor orientation_enabled=false while explicit orient-only and stage selection still write the index.
- Design conflict: DRM-8.2 says encounter_count >= 2 is immune from decay, while P4-3 explicitly requires the encounter_count >= 3 formula and test. The implementation follows P4-3, keeps encounter_count == 2 immune, and allows >= 3 to decay.
- Final audit RED: 11f6d64. GREEN: c098ccf. NumPy conversion is deferred until clustering, legacy run rows use the standard backup path during retention, and dry-run plans include no-op patch/index rows while preserving per-row conflicts.
- Final validation: focused P4 suites passed. Full unit run has only the known unrelated test_no_cloud_runtime.py::test_net_03_patched_memory_core_makes_no_cloud_request_with_key_set invalid-user-identity failure and the known intermittent test_mcp_audit.py::test_two_writers_no_interleaving failure; the MCP test passes in isolation. Smoke and performance passed. Python compilation and git diff --check passed. adapter/core and requirements files are unchanged. The branch has local commits and has not been pushed.
- OPERATOR acceptance remains: install/status/uninstall the Windows task; run dream plan --force --no-llm on the real scratch collection and confirm PLANNED in under 60 seconds with the baseline pair count; run live Qdrant/LLM integration tests. No real Qdrant, LLM, scheduler installation or operator-corpus run was performed by the agent.

PATCH-DREAM-005 (ledger size, rollback order and verification cost)
- P5-1 RED: 9e54800. GREEN: d60dbe0. Proposal operations now store only target/parent CAS tokens; commit construction expands target, parents and cited ids without persisting the expanded map. Focused size, commit, citation and full-plan tests pass. Fixture measurement: 501 proposals, 0.6 MB JSON output, 1.3 KB largest stored proposal, 0.9 MB ledger.
- P5-2 RED: fe6f5f9. GREEN: 38c347f. Rollback blockers now require a strictly later started_at; cascade walks newer runs first and terminates. Follow-up RED/GREEN: 59510ec / 20b2c32 orders cascade by started_at rather than run id.
- P5-3 RED: ec72111. GREEN: ec1c61e. Added slice_claim_max_chars=6000 with cited-turn priority and omission markers, stage_budget_share={"2B": 0.5}, dense transcript estimates, and reservation-based stage accounting. Failed calls roll back reservations; successful calls settle them with actual usage. Follow-up reservation settlement: 20b2c32.
- P5-4 RED: 8da3fc1. GREEN: 0da0dd6. Run rows now record scanned/evaluated/proposal counters from summaries and persisted proposal/journal rows, including direct commits and aborted rows.
- Final validation: all 27 PATCH-DREAM-005 regression tests and related Dream/LLM/config/commit suites passed. Full unit run has only the known unrelated test_no_cloud_runtime.py::test_net_03_patched_memory_core_makes_no_cloud_request_with_key_set invalid-user-identity failure, reproduced in isolation. Smoke and performance passed. Python compilation and git diff --check passed. adapter/core and requirements files are unchanged. The branch has local commits and has not been pushed.
- OPERATOR acceptance remains: run the full-corpus no-LLM apply and verify ledger growth under 10 MB and JSON output under 5 MB; run the transcript probe and verify mean input tokens at most 5,000 per 2B.transcript call with Stage 3 receiving budget. No real Qdrant, LLM, scheduler installation or operator-corpus run was performed by the agent.

PATCH-DREAM-006 (token accounting, label mutations and stage budget pools)
- P6-1 RED: b6a1564. GREEN: 52cd7ea. Temperature retries now reserve and charge the retry attempt, including input, smart-input and stage-pool accounting.
- P6-2 RED: b6a1564 and 01a0884. GREEN: 1be4e10. Added max_label_mutations_per_run=200 and a separate label-only mutation bucket. Follow-up RED/GREEN: f849e16 / 6c13956 keeps archive and artifact actions destructive; caf220f / 7b17a2f prevents empty operation fields from bypassing the destructive cap.
- P6-3 RED: 313de91. GREEN: 46a347a. Added prompt-key-first budget pools, default shares {"2B.transcript": 0.30, "2B.recall": 0.10, "7A": 0.10}, max_recall_verifications_per_run=20, recent-first recall ordering, and share-sum validation. Follow-up RED/GREEN: 79d8d3b / 0288791 preserves destructive caps and parsed timestamp ordering; c81bc38 preserves proposal-free no-LLM recall behavior.
- P6-3 remainder-pool follow-up RED: 2411813. GREEN: 681918c. Unkeyed stages now share one remainder pool instead of receiving independent or unlimited budgets. Explicit prompt-key shares and legacy stage-only shares retain their existing behavior.
- P6-4 initial RED: 313de91. GREEN: 5b1afc1. Follow-up RED/GREEN: 79d8d3b / 0288791. The runner estimates the full system-plus-user prompt and classifies client budget refusals as token-budget rather than llm_error.
- P6-4 exact-prompt follow-up RED: 2411813, fd6a575 and c3aa683. GREEN: c861065. The runner preflights the structured client's exact initial messages, including schema and reasoning instructions, and active reservations are resized before each attempt. Persisted tool-auto rung behavior is preserved.
- P6-4 exhausted-budget follow-up RED: 59a3794. GREEN: f77cdda. An exhausted run refuses the call before constructing an LLM client; the exact structured-prompt check remains after client creation.
- Scale and reservation edge coverage: 358506a adds the fake-provider scenario with 100 transcript items, 300 recall items and 25 clusters, plus exact-prompt settlement and rollback checks. The P6 regression file contains 33 passing tests.
- Design choice: triage remains after recall verification. The separate 2B.recall pool and the shared remainder pool prevent recall checks from starving triage, Stage 3 and Stages 4-7. The existing global 90 percent run-budget guard remains in force.
- Final validation: focused P6/P5/LLM/runtime suites passed. Full unit suite with the two known unrelated failures deselected: 1736 passed, 7 skipped, 3 deselected. The unfiltered full run had only test_mcp_audit.py::test_two_writers_no_interleaving and test_no_cloud_runtime.py::test_net_03_patched_memory_core_makes_no_cloud_request_with_key_set failing; both were reproduced in isolation. Smoke: 177 passed. Performance: 7 passed. Python compilation and git diff --check passed. adapter/core and requirements files are unchanged.
- OPERATOR acceptance remains: run dream plan --force --json on the scratch operator corpus at default caps in three consecutive runs; verify PLANNED, no rejected proposals, output under 1 MB, non-zero first-call input usage, smart_input above 0, and at least one Stage 3 or Stage 4 call. No real Qdrant, LLM, scheduler installation or operator-corpus run was performed by the agent. The branch has local commits and has not been pushed.

PATCH-DREAM-007 (telemetry guard and rollback cache cleanup)
- P7-1 RED: 1244fb3. GREEN: f30dcbb. Added platforms.disable_mem0_telemetry() and applied it before mem0 or vendored-core imports in the Dream CLI, package entry point, dispatcher, conversation MCP, handoff, backfill, bridge, capture and Dream runtime paths. The guard overrides an inherited MEM0_TELEMETRY=true value.
- P7-1 follow-up RED/GREEN: expanded the fresh-process import tests in 49f83e0 and added a package-level guard in adapter/mem0_adapter/__init__.py so direct imports of adapter modules also disable telemetry before mem0 is imported.
- P7-2 RED: 1244fb3. GREEN: 0b63519. Successful rollback and each cascade rollback now delete dream_cluster_cache rows for the rolled-back run and user in the same ledger transaction. Dry-run rollback preserves cache rows. No-LLM applies no longer write CLEAN or PROCESSED cache statuses, including the post-commit path, so a later LLM run reevaluates those clusters.
- Tests: tests/unit/test_dream_patch7.py covers the Dream CLI, explicit telemetry override, fresh-process imports for dispatcher, conversation MCP, handoff, backfill, bridge, Dream runtime, autoschedule, eval, install, status, llm_provider, local_swap, session_context and mcp_audit; rollback and cascade cleanup; dry-run preservation; and no-LLM cache suppression followed by LLM reevaluation.
- Final validation: all 19 P7 tests passed. Focused P5/P6/P7/commit/runtime suites: 181 passed, 1 skipped. Full unit suite with the two known unrelated failures deselected: 1755 passed, 7 skipped, 3 deselected. The unfiltered full run had only test_mcp_audit.py::test_two_writers_no_interleaving and test_no_cloud_runtime.py::test_net_03_patched_memory_core_makes_no_cloud_request_with_key_set failing; both were reproduced in isolation. Smoke and performance: 184 passed. Python compilation and git diff --check passed. adapter/core and requirements files are unchanged.
- OPERATOR acceptance remains: start a fresh Dream process with MEM0_TELEMETRY unset and verify mem0.memory.telemetry.MEM0_TELEMETRY is False after the first Dream stage; run a Dream apply that builds a Memory object and confirm no mem0migrations collection is created. Run an apply/rollback/re-run cycle on the scratch operator corpus and confirm rolled-back cluster keys are evaluated again. No real Qdrant, LLM, scheduler installation or operator-corpus run was performed by the agent. The branch has local commits and has not been pushed.

Done
- Phase 1A RED tests and shared doubles are complete.
- TC-DRM-01..26 have initial coverage in the Phase 1A test files.
- The MCP fixture now satisfies existing registry validation without relaxing it.
- Phase 1A GREEN steps 1-2: config defaults/validation, ledger, locks, payload_ops, qdrant_rest, categories/entities, provenance capture spans and capture metadata stamping.
- Targeted foundation tests: 70 passed.
- Pre-existing suite: only the known flaky test_mcp_audit.py::test_two_writers_no_interleaving failed once and passed alone; no production change made for it.
- Phase 1A GREEN step 3: archived/origin exclusions, semantic_score, lifecycle ranking, recall badges/budget, bridge liveness/rate limiting/search serialization, retrieval budgets and bridge_only retrieval.
- Step 3 targeted tests: 42 passed; existing recall/bridge/local_swap/dedupe/scoping tests passed; pre-existing suite passed.
- Phase 1A GREEN step 4: reinforcement, conflict guard, encounter arithmetic, recall-observed refresh, dedupe write lock and MCP tool-result elision.
- Step 4 targeted tests: 115 passed; existing capture/dedupe/normalizer/provenance/memory_add tests passed; pre-existing suite passed.
- Test corrections: reinforce fixture project_id override no longer duplicates a keyword; lock timeout fixtures use the spec-required positive integer 1 second.
- Phase 1A GREEN step 5: orientation index/rendering/budgets, post-compact flags, automatic recall and dispatcher precedence, delete propagation, and installer topic guidance.
- Step 5 targeted tests passed; existing dispatcher/trigger/recall/install tests passed; pre-existing suite passed.
- Orientation test corrections: pin fixtures now respect the 300-character validation limit; long index bullets use index data rather than invalid pins; fresh-header assertion uses the seeded generated_at date; missing make_cfg fixture and subprocess semicolon fixed; compact assertion checks the seeded Jenkins topic. No assertions were weakened.
- MCP test correction: two pull-logging assertions now use the existing EvidenceStore.injected_memories `id` field instead of the nonexistent `memory_id` field. Production behavior was not changed for this correction.
- Existing test_memory_crud.py::test_pi_50_memory_list_returns_provenance now expects top_k=15 for limit=5 because DRM-10.2 explicitly requires over-fetch min(300, limit*3). The production payload-helper call remains compatible with legacy doubles that lack lock_held.
- Phase 1A GREEN step 6: MCP categories and validation, pull logging, lifecycle metadata/rows, Dream reopen branch, memory_list filtering/sorting, write locks and delete-time index rewrite.
- Step 6 targeted tests and existing MCP/CRUD/reopen suites passed; full pre-existing suite passed.
- Phase 1A GREEN step 7: status ledger/dream/auto_recall sections and installer harness defaults.
- Step 7 targeted tests passed. Full unit suite passed once; a repeat had 1393 passed and the known flaky test_mcp_audit.py::test_two_writers_no_interleaving failed once. No unrelated production change made.
- Phase 1A exit gate: reinforce.enabled=true and bridge_spawn_wait_seconds=0.0; added explicit default assertions and updated the two test_brg_05_* tests to stub spawn_bridge_async.
- Full unit suite passed after the gate; perf suite passed (2 tests). min_dense_cosine remains 0.78 because calibration data is unavailable.
- Phase 1B step 1 RED: tests/unit/test_llm_smart.py covers TC-DRM-27..30 and TC-DRM-43 plus token budgets. Failures are missing section_view/dream modules and smart validation behavior.
- Phase 1B GREEN step 1: smart-tier field inheritance, section views, stack endpoint selection, structured-output fallback, reasoning request shape, stage routing, inert prompts and token budgets.
- Full unit suite passed after removing literal vendor URLs from the no-cloud audit path. Legacy llm validation remains unchanged; vendor-origin egress validation applies to llm_smart.
- Phase 1B GREEN steps 2-4: resource limits, quiescence, transcript span slicing/integrity, deterministic verdict mapping and Stage 9 grounding/immunity validation.
- Test isolation correction: the resource test now checks that resources.py does not import NumPy instead of assuming NumPy is absent from the whole pytest process.
- Phase 1B GREEN steps 5: consolidation eligibility, synthesis minimums/refresh ids, procedure verification/traps, Anti-Borges rejection, plan-mode helpers, deferred watermarks and deterministic orientation writing.
- Full unit suite passed. Phase 1B threshold calibration, cloned-store plan and operator review remain open items as instructed.
- Phase 1C GREEN: deterministic commit guards/coalescing, crash reconciliation, field-level rollback, restore/gc guard, scheduler documents/commands, MCP lineage/update/delete cascade, user isolation and lineage-aware eval.
- Full unit suite passed after removing the scheduler XML namespace URL from the no-cloud audit path and preserving legacy delete behavior when no lineage exists.
- Rollback test corrections: tests now assert the spec rule that only after-valued fields are restored, already-restored fields remain unchanged, and later live changes are conflicts rather than restored fields.
- Phase 2 GREEN: user-scoped wiki pages, pagination, redirects, link validation, wiki-byte Anti-Borges accounting and opt-in shadow-alias swap with live-change replay.
- Final report: Phase 1A complete (TC-DRM-01..26); Phase 1B complete (TC-DRM-27..43); Phase 1C complete (TC-DRM-44..55); Phase 2 complete (TC-DRM-56..57), with additional hardening for cluster deferral, wiki journal metadata, alias synchronization and recovery edge cases.
- Final hardening: explicit data-dir loading without global environment mutation; host-aware scheduler adapters with checked errors, valid launchd/systemd/cron documents and idempotent fallback; scheduler status injected into Dream CLI while generic status remains side-effect-free.
- Runtime hardening: post-injection recall context and evidence validation, deterministic conflict screening, Stage 2A/2B/2C ordering and suppression, Stage 3 triage handoff and no-archive merge behavior, shared commit stage ordering, and truncated-evidence validation.
- Regression coverage: recall pre-filtering and unreadable archives, Stage 2C invalid/missing-slice suppression, Stage 3 handoff and merge eligibility, scheduler host/failure/fallback cases, transcript boundaries/gzip, status data-dir precedence, and commit sub-stage ordering.
- Baseline: 1010 passed, 1 skipped, 1 deselected. Latest full unit: 1577 passed, 1 deselected. Perf: 7 passed.
- Open items: min_dense_cosine and Dream threshold calibration; Phase 1B cloned-store plan/operator review; DRM-11.2/11.3 evaluation datasets; Phase 2 evaluation comparison.
- Decisions: stayed on feature/dreaming-phase-1a per user override; spec took precedence over design; no adapter/core or requirements changes; no real Qdrant/LLM/network/install/scheduler operations.
- Blockers: none for the current implementation. Delegated workers failed because their configured model was unavailable; implementation continued directly in the main session.
- Remaining limitations: the optional shadow-alias mode requires an explicit Qdrant client and active-alias topology; direct legacy wiki helper calls remain separate from the Dream journal path; calibration and evaluation datasets are still unavailable.

Decisions
- User instruction supersedes the overnight document branch and phase-stop instructions.
- Stay on feature/dreaming-phase-1a and push to that branch.
- Continue through Phases 1A, 1B, 1C and 2; do not stop after Phase 1A.
- Use the specification first, then the design, then the smallest compatible implementation.
- Keep development defaults reinforce.enabled=false and bridge_spawn_wait_seconds=4.0 until the Phase 1A gate.
- Keep min_dense_cosine=0.78; calibration is an open item.
- No new runtime packages, no adapter/core changes, no real Qdrant/LLM/network/install/scheduler/bridge operations.
- Stage 2 sub-stages coalesce in 2A, 2B, 2C, 2 order before 3, 5, 6, 8 and 7A; legacy stage 2 remains the umbrella.
- Explicit --data-dir uses a copied environment. Generic status does not invoke OS scheduler commands; Dream CLI injects scheduler.status into its report.
- Scheduler selection follows the host platform. Launchd uses Hour/Minute, systemd uses per-user units, and cron fallback is marker-based and idempotent. Launchd retry is limited to explicit already-loaded errors.
- Unreadable recall context may be sent with context_unavailable=true but cannot produce a verified encounter. Failed or invalid Stage 2C re-asks suppress the fast finding. Stage 3 requires a triage handoff and permits MERGE with no archive-eligible sources.
- Truncated evidence is matched by the rendered [n] message index.

Deviations
- The overnight document names C:\git\github\mem0-companion-online; the active repository is C:\git\mem0-companion.
- The requested test-only parser_version correction was committed separately before GREEN work.
- tests/unit/test_config.py::test_cfg_01_defaults now includes the spec-required exclude.memory_tool_results=True key; the old exact dictionary contradicted SPEC 6.2.

Open items
- Calibrate min_dense_cosine on evaluation scenario S15; no dataset is available.
- Phase 1B threshold calibration, cloned-store plan and operator review are open.
- DRM-11.2 and DRM-11.3 evaluation gates need an unavailable dataset.
- Phase 2 evaluation comparison is open.

Blockers
- None recorded yet.
