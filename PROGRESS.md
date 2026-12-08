# PROGRESS.md — working state

*(The implementing agent's durable memory. **Update at every commit.** A fresh session starts by reading `docs\KICKOFF.md` + this file, then only the current step's doc sections. Keep each session note ≤ 5 lines, append-only.)*

**Updated:** 2026-12-08 (kickoff)
**Current step:** 1 — repo skeleton + `mem0_adapter\config.py`
**Last commit:** none yet (repo not yet initialized for the adapter)

## Build steps (DESIGN §20)

| # | Step | Status |
|---|---|---|
| 1 | repo skeleton + `mem0_adapter\config.py` (TC-CFG) | NOT STARTED |
| 2 | `scripts\sync_core.py` vendoring + patch + audit (TC-VEN, TC-NET-01/02) | NOT STARTED |
| 3 | transcript parser + normalizer (TC-TRA, TC-PAR, TC-NRM) | NOT STARTED |
| 4 | archive + provenance registry (TC-ARC, TC-PRV) | NOT STARTED |
| 5 | local_swap + capture pipeline (TC-SWP, TC-CAP) | NOT STARTED |
| 6 | dispatcher + hooks template (TC-DIS) | NOT STARTED |
| 7 | recall cold path + ranking + formatting (TC-REC) | NOT STARTED |
| 8 | trigger phrases + conversation MCP + viewer (TC-OND, TC-MCP, TC-VIW) | NOT STARTED |
| 9 | warm bridge (TC-BRG) | NOT STARTED |
| 10 | dedupe post-pass (TC-DDP) | NOT STARTED |
| 11 | backfill driver, both parsers (TC-BKF) | NOT STARTED |
| 12 | install.ps1 + Installation.md + uninstall + run_conformance.py (TC-INS) | NOT STARTED |
| 13 | fault + perf + eval harness + mini-eval (TC-FLT, TC-PER, TC-EVL) | NOT STARTED |
| 14 | full backfill 33+144 + 50-question eval gate (TC-BKF, TC-EVL) | NOT STARTED |

## Verification items (SPEC §9) — record each result ONCE, never re-verify

| Item | Question | Status |
|---|---|---|
| V1 | alias spellings honored per harness | OPEN |
| V2 | `additionalContext` injection lands (VS Code + CLI) | OPEN |
| V3 | `agentStop`/`preCompact` payload shapes | OPEN |
| V4 | injected context appears in events.jsonl? | OPEN |
| V5 | CLI honors user-level hooks outside prompt mode | OPEN |
| V6 | Local harness `transcript_path` on Stop/PreCompact | OPEN (phase-2) |
| V7 | `copilot sessions import` round-trip of archived transcript | OPEN |
| V8 | VS Code setting name to disable built-in Copilot Memory | OPEN |
| V9 | Local harness `UserPromptSubmit` injection support | OPEN (phase-2) |
| V10 | `sessions import` forks vs preserves session id | OPEN |

## Next action

Step 1: create the repo skeleton per DESIGN §2 (`adapter\mem0_adapter\__init__.py`, `adapter\mem0_adapter\config.py`, `tests\unit\`, `tests\fixtures\`). First failing test: **TC-CFG-01** (config defaults), then the rest of the TC-CFG category, then commit.

## Session notes (append-only)

- 2026-12-08 — Kickoff docs complete (SPEC/DESIGN/TEST-PLAN/KICKOFF). No code yet.
- 2026-12-08 (2) — Upstream source is now the user's fork `C:\git\github\mem0-oss` (origin git@github.com:fghxu/mem0, `main` @ cae3d8cd, clean tree). `sync_core.py` (step 2) vendors from it; fork tracked files are never modified. The original clone `C:\git\github\mem0` is no longer referenced — do not use it.
