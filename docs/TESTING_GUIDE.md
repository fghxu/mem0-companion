# Testing Guide

Audience: contributors and reviewers running or extending the test suite. The suite mixes pure unit tests, in-process smoke tests, optional live-stack integration tests, fault drills, performance budgets, evaluation gates, and operator checklists.

## Table of contents

- [Test layout](#test-layout)
- [Running tests](#running-tests)
- [Pytest markers](#pytest-markers)
- [Isolation contract and fixtures](#isolation-contract-and-fixtures)
- [Live-stack tests and gating](#live-stack-tests-and-gating)
- [Conformance runner and gates](#conformance-runner-and-gates)
- [Evaluation harness](#evaluation-harness)
- [Operator-only checks](#operator-only-checks)
- [Writing new tests](#writing-new-tests)
- [Known test-environment issues](#known-test-environment-issues)
- [Related documents](#related-documents)

## Test layout

```text
tests/
  unit/              Pure logic tests (~83 modules), no local stack required
    test_dream_*.py  Dream stages, validation, commit/recovery, patch5-7, scheduler, wiki, scale
    test_mcp_audit.py, test_no_cloud*.py, test_vendoring.py, ...
  integration/       Live-stack/HTTP/subprocess integration modules (~14)
    test_capture.py, test_dispatcher_recall.py, test_llm_provider_wire.py,
    test_*_live.py (Qdrant-gated), test_conversation_mcp_capture.py, test_sync.py
  smoke/             End-to-end fake-hook tests + isolation fixtures
  fault/             Fault drills (handoff/lock/retry)
  perf/              Latency/performance budgets
  eval/              Eval harness unit tests + question sets
    questions/mini.jsonl
  fixtures/          Hook payloads (VS Code/Claude/Codex), transcripts, legacy migration points,
                     fake_anthropic.py
  acceptance/        Markdown operator checklists and TDD case inventories (not pytest modules)
conftest.py          Adds adapter/ to sys.path for tests
pytest.ini           testpaths=tests, addopts=-q --tb=short, markers
```

## Running tests

Use the repository virtualenv (the conformance runner hard-codes `.venv\Scripts\python.exe` on Windows):

```powershell
# One module
& ".\.venv\Scripts\python.exe" -m pytest tests\unit\test_config.py -q

# One test
& ".\.venv\Scripts\python.exe" -m pytest tests\unit\test_mcp_audit.py::test_status_summary -q

# Entire unit suite
& ".\.venv\Scripts\python.exe" -m pytest tests\unit -q --tb=short

# Smoke group
& ".\.venv\Scripts\python.exe" -m pytest tests\smoke -q

# Integration slice (Qdrant/LLM-dependent tests skip when unavailable)
& ".\.venv\Scripts\python.exe" -m pytest tests\integration -q

# Fault and perf groups
& ".\.venv\Scripts\python.exe" -m pytest tests\fault -q
& ".\.venv\Scripts\python.exe" -m pytest tests\perf -q

# Evaluation harness (unit/self-contained portions)
& ".\.venv\Scripts\python.exe" -m pytest tests\eval -q
```

Notes:

- The root `conftest.py` inserts `adapter/` into `sys.path`; `tests/smoke/conftest.py` also adds `adapter/core`.
- `pytest.ini` defaults to `testpaths = tests`, `-q --tb=short`.
- Do not run live suites against production data; integration tests use scratch user IDs and temporary data dirs where implemented, but the Qdrant-backed tests write to the shared local Qdrant using random scope IDs and cleanup.
- `tests/unit/test_vendoring.py` can re-run `scripts/sync_core.py` and rewrite `adapter/core/` in place; treat it cautiously in a dirty working tree (see known issues).

## Pytest markers

Declared in `pytest.ini`:

| Marker | Meaning |
|---|---|
| `unit` | Pure unit tests, no local stack required. |
| `integration` | Needs local Qdrant/LLM stack (scratch scope only). |
| `smoke` | End-to-end via fake hook payloads. |
| `fault` | Fault drills. |
| `perf` | Latency/perf budgets. |
| `eval` | Evaluation harness. |
| `install` | Install/uninstall checks. |
| `security` | No-cloud / redaction audits. |
| `p0` | 2026-12-11 P0 gate (F1–F3 + acceptance). |
| `p1` | 2026-12-11 P1 (F4–F8). |
| `p2` | 2026-12-11 P2 (F10). |
| `p3` | 2026-12-11 P3 (best-effort). |
| `external` | Runs outside this repo (mem0-oss fork); skipped with a reason when unavailable. |
| `windows` | Windows-only case (`pythonw`/path semantics). |
| `slow` | Heavier than 5 seconds; never in the P0 gate. |

Example marker selection:

```powershell
& ".\.venv\Scripts\python.exe" -m pytest -m "security" -q
& ".\.venv\Scripts\python.exe" -m pytest -m "p0" -q
& ".\.venv\Scripts\python.exe" -m pytest -m "not slow and not windows" tests\unit -q
```

Not all tests carry markers; selecting by path is the reliable way to run a module. Several live modules have self-contained `skipif` gates based on TCP probes rather than markers.

## Isolation contract and fixtures

`tests/smoke/conftest.py` documents a non-negotiable isolation contract:

1. Every test gets a fresh temp `USERPROFILE`/`HOME` and cleared `MEM0_*`, `PLUGIN_OPTION_*`, `CLAUDE_PLUGIN_*`, `PLUGIN_DATA*` environment before `mem0_adapter`/`memory_core` is used. No test may read/write the live `%USERPROFILE%\.mem0` or `.copilot`.
2. The LLM is the `FakeMemory` seam (`llm_provider.memory` and `local_swap.memory` monkeypatched; `_MEMORY_SINGLETON` cleared).
3. Dispatcher runs in-process for logic and as a subprocess for process edges (both dialects).
4. A worker handoff is driven by the detached launch OR in-process, never both.
5. `RUN_SMOKE_KEEP=1` keeps temp dirs and prints their paths.
6. A session-scoped live write guard proves real `~/.mem0` and `~/.copilot` trees were not modified; changes are allowed only when the live host's own hook/worker logs grew during the run. `RUN_SMOKE_TOUCH_LIVE=1` disables the guard (use only deliberately).

Key fixtures in `tests/smoke/conftest.py`:

| Fixture | Purpose |
|---|---|
| `isolated_env` | Fresh temp home + cleared env + `MEM0_USER_ID=smoke`. |
| `cfg` / `default_cfg` | `load_config` with isolated data dir; default-dir resolution case. |
| `fake_memory` | Add-only fake with mem0-like exact-text dedupe; records calls; can fail; supports `dedupe=False`. |
| `run_hook` | Runs the real `dispatcher.py` as a subprocess with `PYTHONPATH=<adapter>;<core>`, `MEM0_USER_ID=smoke`, optional `MEM0_CODE_DATA_DIR`/env overrides. |
| `db` | Read-only SQLite query helper. |
| `session_state` | Writes `~/.copilot/session-state/<sid>/events.jsonl` from role/text pairs. |
| `rendered_hooks` | Renders VS Code hooks JSON via `install.render_hooks`. |
| `wait_flush_line` | Tails `flush-worker.log` until a JSON line appears. |
| `pythonw` | Resolved sibling `pythonw.exe` or skip. |
| `freeze_clock` | Freezes datetime/time for rollover tests. |
| `audit_lines` | Reads/sorts JSONL lines. |
| `live_write_guard` | Autouse session guard described above. |

Additional test doubles:

- `tests/fixtures/fake_anthropic.py` — local fake server for provider wire tests.
- `tests/fixtures/hooks/*.json` — captured hook payload shapes for VS Code/Claude/Codex.
- `tests/fixtures/transcripts/*` and top-level `copilot_*.jsonl`, `chatsessions_*.jsonl` — parser/backfill fixtures.
- `tests/fixtures/migration/legacy_points.json` — migration classification fixture.
- `llm_provider.set_memory_factory_for_tests` / `reset_memory_factory_for_tests` — alternate fake memory seam.
- `dream.runctl.run(..., qdrant=..., collector=..., committer=..., runtime=..., llm=..., memory=...)` — injected Dream seams.

## Live-stack tests and gating

Integration modules probe local services and skip rather than fail when unavailable:

- Qdrant probe: TCP `127.0.0.1:6333`; modules such as `test_backfill_live.py`, `test_dedupe_live.py`, `test_recall_live.py`, `test_swap_live.py`, `test_dream_live.py`, `test_reinforce_live.py`, `test_migrate_live.py` gate on it.
- LLM probe: TCP `127.0.0.1:3030`; `test_swap_live.py::test_cap_01_live_round_trip` and the full eval gate skip if down.
- `tests/integration/test_bridge_live.py` starts an in-process loopback bridge with a fake searcher; no external Qdrant needed.
- `tests/integration/test_llm_provider_wire.py` uses local fake HTTP servers (marked `integration`; some tests skip if mem0 packages unavailable).
- `tests/integration/test_sync.py` skips unless the upstream mem0-oss fork exists at its expected path.
- `tests/integration/test_migrate_live.py` has a module-level unconditional `pytest.mark.skip` with a stale "Phase 2 optional" reason; migration rules are covered in `tests/unit/test_migrate.py`.

Live tests use scratch user identities and temporary data dirs; they still write to the local Qdrant collection. Run them only against a development stack and clean up scratch scopes if tests fail midway.

## Conformance runner and gates

`scripts/run_conformance.py` maps groups to pytest selectors plus inline audits, writes a JSON report to `<data_dir>/reports/<UTC timestamp>-<group>.json` (default `~/.mem0/vscode-copilot-plugin/reports`), prints the report, and exits `0` only when every check passes.

```powershell
& ".\.venv\Scripts\python.exe" scripts\run_conformance.py --group install --data-dir "C:\temp\mem0-conformance"
& ".\.venv\Scripts\python.exe" scripts\run_conformance.py --group smoke --data-dir "C:\temp\mem0-conformance"
& ".\.venv\Scripts\python.exe" scripts\run_conformance.py --group net --upstream "C:\git\github\mem0-oss"
```

| Group | Checks |
|---|---|
| `install` | No-cloud audit, vendor-drift check (`sync_core.py --check`), `tests/unit/test_install.py`. |
| `smoke` | Vendor-drift check + `tests/unit/test_dispatcher.py`, `tests/integration/test_dispatcher_recall.py`, `tests/integration/test_capture.py`, `tests/unit/test_trigger.py`. |
| `net` | No-cloud audit + `tests/unit/test_no_cloud.py`. |
| `dedupe` | Vendor-drift check + `tests/unit/test_dedupe.py`, `tests/integration/test_dedupe_live.py`. |
| `fault` | Vendor-drift check + `tests/fault`. |
| `perf` | Vendor-drift check + `tests/perf`. |
| `mini` | Vendor-drift check + `tests/eval`. |
| `eval` | Vendor-drift check + `tests/eval` (same target as `mini`; full 50-question gate is not separately wired here). |

Runner facts:

- Uses `ROOT/.venv/Scripts/python.exe` explicitly; running it with another interpreter still executes tests in the repo venv.
- Invokes pytest with `-o addopts= -q --tb=short`.
- Missing test targets are reported as failed "not implemented yet".
- `--upstream <path>` overrides the default `C:\git\github\mem0-oss` used for vendor-drift; vendor check fails if the clone is absent.
- The report file is created under the selected data dir; use an isolated `--data-dir` in CI to avoid touching live data.

## Evaluation harness

- `tests/eval/test_mini_eval.py` runs the mini set (`tests/eval/questions/mini.jsonl`), skipped when Qdrant (and stack) is unreachable.
- `tests/eval/test_full_eval_gate.py` implements the Stage-3 50-question gate; it skips unless LLM `127.0.0.1:3030`, Qdrant `127.0.0.1:6333`, and `tests/eval/questions/full50.jsonl` exist. The full50 file is **not present** in the repository, so the full gate currently skips.
- Standing eval CLI:
  ```powershell
  & $py -m mem0_adapter eval --questions tests\eval\questions\mini.jsonl --scope smoke-eval --top-k 5 --min-recall5 0.85 --min-sid-acc 0.95
  ```
  Exit code `0` only when both recall@5 and session-id gates pass.

## Operator-only checks

Some behavior requires a real host/stack and is not fully automated:

- `tests/acceptance/*.md` are operator checklists/TDD inventories (`ACTUAL-HOST-CHECKLIST.md`, `PROVENANCE-HOST-CHECKLIST.md`, TDD case lists), not executed by pytest.
- Real-host checks for each harness: hook invocation, console behavior with `pythonw.exe`, exactly-once capture, MCP discovery/tool calls, reopen UI/resume flow, uninstall cleanup.
- Real Qdrant + real LLM Dream runs and rollback on a cloned/scratch collection; scheduler install/status/uninstall on target OSes.
- Installer driver-level checks on a clean user profile (`install.ps1` rejects absent repo venv/upstream clone; conformance install group runs at the end).
- Full evaluation over the real corpus with the authored 50-question set and real LLM extraction.
- Telemetry fresh-process verification (`MEM0_TELEMETRY=false` observed in mem0) and optional migration `--rehearse`/`--apply` on a scratch collection.
- Migrating real data without a backup is never a test.

## Writing new tests

- Prefer the nearest existing test module and fixtures. Add focused cases that fail before the change and pass after, including edge cases the patch spec calls out.
- Keep tests hermetic: use `isolated_env`/`tmp_path` and fake seams; never touch live `~/.mem0`, `~/.copilot`, or real config files.
- For dispatcher/hook changes, test both in-process logic and a subprocess edge; cover both Copilot and local dialects when injection is involved.
- For MCP changes, test valid inputs, schema rejection (unknown properties/bounds), missing/ambiguous session, provider failure, and registry/archive side effects.
- For Dream changes, use injected fake Qdrant/LLM/collector/committer; assert caps, journal/rollback behavior, and no-write guarantees (plan mode, CAS conflicts).
- For security-sensitive changes, add tests for redaction, egress refusal, and loopback-only behavior.
- If adding a test that mutates repository files, restore them or use a temporary copy; avoid the `test_vendoring` in-place resync pattern for new tests.
- Mark tests with the appropriate `pytest.ini` marker and, for Windows-only behavior, `windows` (and `slow` if heavier than 5 s).

## Known test-environment issues

These are documented in the implementation log/repository and are not product-behavior regressions:

- `tests/unit/test_mcp_audit.py::test_two_writers_no_interleaving` — two subprocess writers to a daily audit log; reported as intermittent under machine load.
- `tests/unit/test_no_cloud_runtime.py::test_net_03_patched_memory_core_makes_no_cloud_request_with_key_set` — reported known environment failure related to invalid user identity setup in some environments; run the rest of the module to confirm no-cloud behavior.
- `tests/unit/test_vendoring.py::test_ven_02_patch_block_appended_exactly_once` — re-runs `sync_core.py` and rewrites `adapter/core/` in place; keep it out of default local runs/CI gates unless the upstream clone is available and the working tree can be safely regenerated.
- `tests/integration/test_migrate_live.py` — unconditionally skipped (stale "Phase 2 optional" skip marker); not evidence that migration is untested (unit rules in `tests/unit/test_migrate.py`).
- `tests/eval/test_full_eval_gate.py` — skipped while `tests/eval/questions/full50.jsonl` is absent.
- Qdrant/LLM-gated integration modules skip with explicit reasons when loopback probes fail.
- `pythonw` fixture skips when the interpreter has no sibling `pythonw.exe` (for example non-Windows environments).
- `tests/smoke/conftest.py` live guard can fail a run if the live host modifies `~/.mem0` without growing its hook/worker logs; verify no test wrote live before disabling the guard.

When a suite run reports one of these, capture the full summary and environment (host, interpreter, stack state) and distinguish it from failures introduced by your change by re-running the changed test module first.

## Related documents

- [DEVELOPER_GUIDE.md](DEVELOPER_GUIDE.md)
- [TECHNICAL_GUIDE.md](TECHNICAL_GUIDE.md)
- [TROUBLESHOOTING.md](TROUBLESHOOTING.md)
- [API_REFERENCE.md](API_REFERENCE.md)
- [DREAM_MECHANISM.md](DREAM_MECHANISM.md)
- [CONFIGURATION_REFERENCE.md](CONFIGURATION_REFERENCE.md)
- [IMPLEMENTATION_STATUS.md](IMPLEMENTATION_STATUS.md)
