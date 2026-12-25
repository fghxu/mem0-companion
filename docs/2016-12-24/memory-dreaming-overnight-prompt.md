OVERNIGHT TASK: implement the Memory Dreaming and Smart Runtime Recall feature in C:\git\github\mem0-companion-online, Phases 1A -> 1B -> 1C -> 2, with strict TDD. Work fully autonomously. Nobody will answer questions tonight: never ask, never wait. Decide, log the decision, continue.

## 1. SOURCES

- Spec (wins on conflict): docs/2016-12-24/memory-dreaming-smart-runtime-recall-spec.md
- Design: docs/2016-12-24/mem0-dreaming-architecture-v3.md
- Use only these two docs and the code. Do not open docs/design/, docs/research/ or any "* - Copy.md" file. Other docs they cite are background only.

## 2. DECISION RULE (instead of asking)

Spec says it -> do it. Spec silent -> follow the design. Both silent -> pick the smallest choice consistent with existing code. Record every conflict, gap or judgment call in the log (Decisions) and continue.

## 3. SAFETY (hard rules)

- Never modify adapter/core/ (vendored) or any requirements file. No new runtime packages. Only dream/* modules may import numpy or pydantic.
- Touch nothing outside the repo: no real ~/.mem0 data dirs, no real Qdrant collection, no LLM or network calls from code or tests, no install.py run, no real scheduled task / systemd / launchd install (mock subprocess), no real bridge spawn, no "dream run" on real data. Tests use tmp_path and doubles.
- Git: branch feature/dreaming. Stage files explicitly; never "git add -A" or "git add ." (untracked docs must stay out). Never touch master, never force-push, never rewrite history.

## 4. ENVIRONMENT

Test venv per README.md "Development" (create it if missing):

```
uv venv .venv --python 3.11
uv pip install --python .venv\Scripts\python.exe pytest "pydantic>=2" numpy
```

pydantic and numpy are test-venv only (at runtime they come with mem0ai).

If uv or Python 3.11 is unavailable, use "python -m venv .venv" with 3.11+.

Run tests: `.\.venv\Scripts\python.exe -m pytest tests\unit -q --tb=short`

Before any change, run the suite once and record the baseline in the log.

Baseline failures are not yours: report them, do not fix them.

## 5. PROGRESS LOG AND CONTEXT (your context is 256k; the session is long)

- Keep docs/2016-12-24/dreaming-implementation-log.md (plain ASCII, short): Baseline, Current phase/step, Done (TC/DRM -> test file::function), Decisions, Deviations, Open items, Blockers. Commit it with every GREEN.
- After any context reset: read the log and "git log --oneline -30", resume.
- Read docs only in view_range chunks, only the sections listed for the current phase. Keep output short (-q, --tb=short; rerun failures with -x).

## 6. TDD CYCLE for every roadmap step (design 17.x)

1. RED: write the step's tests first (map in item 8). Run them; each must fail for the right reason (missing code or wrong value), never a broken test. Commit "test(<phase>-<step>): ...".
2. GREEN: minimum code, as designed, to pass. Run the full unit suite. Commit "feat(<phase>-<step>): ..." together with the log update.
3. REFACTOR only while green. Never weaken or delete a test to get green. Change a test only when the spec proves it wrong, and log that change.

## 7. TEST RULES

- Files: the names in design 16.2. Doubles: design 16.1, as fixtures in tests/unit/conftest.py. tests/unit is not a package; copy the sys.path header used in tests/unit/test_bridge.py.
- Names: `test_tc_drm_NN_<behavior>` or `test_drm_X_Y_<behavior>`, with a docstring citing the TC and DRM ids. One test per independent TC bullet. For each DRM id listed without a TC: one test per MUST / MUST NOT clause.
- Assert exact spec values. Deterministic only: tmp_path, monkeypatch, fixed clock, fake LLM; no real Qdrant, LLM or fastembed.
- Timing budgets ("under N ms") go to tests/perf/ with the perf marker. Unit tests assert the structural proxy (no mem0 import, no Searcher built, ensure_bridge not called).
- Multiprocessing tests: module-level targets (Windows spawn), explicit timeouts, slow marker if over 5 s.
- Edit existing tests only where design 16.3 says so. Pass new keyword arguments only when they differ from the default, so old doubles still work.

## 8. PHASES (read list, step -> tests, gate)

### Phase 1A

Read: spec 4, 5.1, 5.3, 5.4 (3.1, 3.2, 3.9), 5.7 (not 6.3, 6.4), 5.8, 5.10, 5.11 (10.1, 10.2), 5.12 (11.4), 6.2, 6.3, 6.6, 6.7, 7.1, 8.1; design 1.2, 3, 4, 5, 6.1-6.3, 7, 8, 11 (not 11.3), 14, 15, 16, 17.1.

Dev defaults until the gate: reinforce.enabled=false, bridge_spawn_wait_seconds=4.0.

1. TC-DRM-01, 03 (lock parts), 04, 12 (ledger arithmetic).
2. TC-DRM-02, 16 (config warning); DRM-0.1, 2.3.
3. TC-DRM-17, 18, 23, 24; DRM-9.3, 9.6, 9.8.
4. TC-DRM-05 to 14, 16 (dedupe part); DRM-0.11.
5. TC-DRM-19 to 22; DRM-6.1, 6.2, 6.9, 7.3, 7.9.
6. TC-DRM-03 (MCP timeout), 15, 25; DRM-2.15, 3.9, 6.8, 10.1, 10.2.
7. TC-DRM-26; DRM-6.10.

Gate: all 1A tests green. Keep min_dense_cosine=0.78 and do NOT calibrate it (open item: no dataset). Then update the two `test_brg_05_*` tests (design 16.3 item 3), add failing tests for the new defaults, and flip reinforce.enabled=true and bridge_spawn_wait_seconds=0.

### Phase 1B

Read: spec 5.2, 5.5, 5.6, 5.7 (6.3, 6.4), 5.9 (8.1-8.4, 8.12-8.16), 6.1, 6.3, 7.2, 8.2; design 9.1-9.10, 9.12, 9.13, 10, 12.2, 12.3, 15, 17.2.

1. TC-DRM-27, 28, 29; DRM-1.4, 1.6, 1.10.
2. DRM-8.13, 8.14.
3. TC-DRM-30 to 41, 43; DRM-4.6 to 4.11, 5.7, 5.8, 8.1, 8.2, 8.3.
4. TC-DRM-42.

Gate: TC-DRM-27 to 43 green. Skip threshold calibration (design 17.2 step 5), the cloned-store plan and the operator review; log them as open items.

### Phase 1C

Read: spec 5.4, 5.9 (8.5-8.11), 5.11, 5.12, 6.4, 6.5, 7.3, 8.3; design 5.2, 5.4, 6.4-6.6, 7.7, 9.11, 11, 12.1, 12.4, 13, 14, 17.3.

1. TC-DRM-44, 45, 46, 54, 55; DRM-3.3, 3.4, 3.10, 8.6.
2. TC-DRM-51, 52.
3. TC-DRM-47, 48, 49; DRM-10.5.
4. TC-DRM-53; DRM-11.5.
5. TC-DRM-50.

Gate: TC-DRM-44 to 55 green (crash drills = TC-44 and 46 with doubles).

DRM-11.2 and 11.3 need an evaluation dataset that is not provided: skip them and log them as open items.

### Phase 2

Read: spec 5.13, 7.4, 8.4; design 9.14, 17.4.

1. TC-DRM-56.
2. TC-DRM-57 (shadow_alias stays opt-in, off by default).

Gate: TC-DRM-56 and 57 green. Skip the evaluation comparison; log it.

After each phase gate: unit suite green, perf suite run and logged, log committed, then "git push -u origin feature/dreaming" (if push fails, log it and continue).

## 9. BLOCKERS

If a step is still red after 3 genuinely different attempts: mark its failing tests xfail(strict=True, reason="BLOCKED B-n, see log"), log B-n with evidence, commit, and continue with the next step that does not depend on it. Stop only when every phase is done, or everything left depends on a blocker.

## 10. FINAL REPORT

Append to the log: status per phase, baseline vs final test counts, the full TC/DRM -> test function index, open items (calibrations, operator reviews, evaluation gates), decisions, deviations and blockers. Commit and push.
