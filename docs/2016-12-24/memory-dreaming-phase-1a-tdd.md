Implement Phase 1A of the Memory Dreaming and Smart Runtime Recall feature in C:\git\github\mem0-companion-online using strict TDD. Phase 1A only.

Authoritative docs (the spec wins on conflict; report conflicts):

- docs/2016-12-24/memory-dreaming-smart-runtime-recall-spec.md (SPEC-DREAM-002)
- docs/2016-12-24/mem0-dreaming-architecture-v3.md (DESIGN-DREAM-003)

Use only these two docs. Other docs they cite are background; do not open them.

Your context is limited. Read in view_range chunks:

- Spec: 4, 5 (Phase 1A DRM ids only), 6.2, 6.6, 6.7, 7.1, 8.1.
- Design: 1.2, 3, 15, 16, 17.1, plus the Sections 5 to 8 and 11 that 15 cites.

## Setup

1. Create branch feature/dreaming-phase-1a.
2. Run python -m pytest tests/unit -q and record the baseline. Pre-existing failures are not yours; report them, do not fix them.

## TDD cycle for each design 17.1 step (1 to 7), in order

1. RED: write the tests for that step (map below) BEFORE any production code. Run them; each must fail for the right reason (missing module, attribute or wrong value), never because of a broken test. Commit "test(1A-N): ...".
2. GREEN: write the minimum code, as designed, to pass them. Then run the full tests/unit suite. Commit "feat(1A-N): ...".
3. REFACTOR only while green. Never weaken or delete a test to get green; if a test looks wrong against the spec, stop and report.

## Test map (step -> tests)

1. TC-DRM-01, 03 (lock parts), 04, 12 (ledger arithmetic).
2. TC-DRM-02, 16 (config warning); DRM-0.1, DRM-2.3.
3. TC-DRM-17, 18, 23, 24; DRM-9.3, DRM-9.6, DRM-9.8.
4. TC-DRM-05 to 14, 16 (dedupe part); DRM-0.11.
5. TC-DRM-19 to 22; DRM-6.1, 6.2, 6.9, 7.3, 7.9.
6. TC-DRM-03 (MCP timeout), 15, 25; DRM-2.15, 3.9, 6.8, 10.1, 10.2.
7. TC-DRM-26; DRM-6.10.

DRM ids listed above have no TC in spec 8.1: write one focused test per MUST/MUST NOT clause of each.

## Test rules

- Files: the names in design 16.2. Doubles: design 16.1, as fixtures in a new tests/unit/conftest.py. Copy the sys.path header used by existing tests (see tests/unit/test_bridge.py); tests/unit is not a package.
- Name tests test_tc_drm_NN_<behavior> or test_drm_X_Y_<behavior>, with a docstring citing the TC and DRM ids. One test per independent TC bullet.
- Assert exact values from the spec (dates, counts, strings, error codes).
- Unit tests are deterministic: tmp_path, monkeypatch, fixed clocks, no network, no real Qdrant, LLM or fastembed.
- Timing budgets (the "under 5 ms" items in TC-DRM-19 and 22) go in tests/perf/test_orientation_latency.py with the perf marker. In unit tests, assert the structural proxy instead (no Searcher built, no mem0 import, ensure_bridge not called).
- TC-DRM-03 multiprocessing: module-level targets (Windows spawn), explicit timeouts, and the slow marker if a test takes over 5 s.
- Do not edit existing tests, except those named in design 16.3 items 3 and 7.

Code rules: never modify adapter/core/; add no packages. Pass new keyword arguments only when they differ from the default. Development defaults: reinforce.enabled=false, bridge_spawn_wait_seconds=4.0.

## Exit gate

1. All Phase 1A tests and all baseline-passing tests pass.
2. Do NOT calibrate min_dense_cosine (no S15 dataset exists). Keep 0.78, read from config; list "calibration pending" as an open item.
3. RED first: update the two test_brg_05_* tests (design 16.3 item 3), then flip reinforce.enabled=true and bridge_spawn_wait_seconds=0.

Then stop and report: commits, baseline vs final test counts, the TC/DRM -> test function list, open items, and any spec/design conflicts.

If you lose context, resume from git log and this test map.
