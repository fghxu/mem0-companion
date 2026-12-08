# PROGRESS.md — working state

*(The implementing agent's durable memory. **Update at every commit.** A fresh session starts by reading `docs\KICKOFF.md` + this file, then only the current step's doc sections. Keep each session note ≤ 5 lines, append-only.)*

**Updated:** 2026-12-08 (session 3)
**Current step:** 3 COMPLETE — transcript reader + both parsers + normalizer (40 tests green)
**Next step:** 4 — archive + provenance registry (TC-ARC-*, TC-PRV-*)
**Last commit:** 524ee5e `feat: transcript reader + copilot-events/local-chatsessions parsers + normalizer`
**Repo:** `C:\git\mem0-companion` is now a git repo (`main`, no remote). Commits: 8696143 skeleton, 8c63dd0 config.
**Test runner:** repo venv `C:\git\mem0-companion\.venv\Scripts\python.exe -m pytest tests\<category> -q --tb=short -x`
(the stack venv `C:\git\ad-hoc\mem0-install\.venv` has **no pytest and no pip** — use `uv` for repo tooling;
`conftest.py` at repo root puts `adapter\` on `sys.path`).

## Build steps (DESIGN §20)

| # | Step | Status |
|---|---|---|
| 1 | repo skeleton + `mem0_adapter\config.py` (TC-CFG) | DONE 2026-12-08 (43 tests green; commits 8696143, 8c63dd0) |
| 2 | `scripts\sync_core.py` vendoring + patch + audit (TC-VEN, TC-NET-01/02) | DONE 2026-12-08 (24 tests green; commits 9c900dd, c6f7be5) |
| 3 | transcript parser + normalizer (TC-TRA, TC-PAR, TC-NRM) | DONE 2026-12-08 (40 tests green; commits 6e8d391, 524ee5e) |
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

Step 4: `adapter\mem0_adapter\archive.py` + `provenance.py`. Read DESIGN §10 (archive, ~line 458) + §11 (registry DDL/queries, ~line 475–528), TEST-PLAN §8 TC-ARC (~line 118) + §9 TC-PRV (~line 132). The `machines` table already exists (config.py `_MACHINES_DDL`); provenance.py owns the rest of §11.1 DDL. Tests first (red) → implement → commit.

## Step-3 facts worth carrying

- `transcript.read_events(path, start_offset) -> (events, new_offset, ReadStats)`; byte cursor, defers partial trailing line, restarts from 0 if cursor > size (truncation).
- `parsers.get_parser(name)` / `resolve_parser(name, origin)` — `local-chatsessions` is backfill-only (ValueError for `origin="live"`).
- `ParsedSession` fields: `session_id` (None for chatsessions; `harness_session_id` carries the stem), `workspace_path`, `selected_model`, `session_start`, `producer`, `host`, `events` (raw, never dropped), `records` (typed `Record(kind,data,event_index,timestamp)`), `new_offset`, `stats`, `suspect`, `parser`, `parser_version`.
- `normalizer.to_messages(records_or_raw_events, cfg, injected_lines=None)` + `chunk_messages(msgs)`; bounds 2000/2500/24000 est-tokens; compaction is NOT a message source (archive/checkpoint only); subagent records excluded from messages.
- Real-corpus sanity (scratch/parse_all_check.py, parse_chats_check.py): 34 transcripts / 27,370 events / 0 suspect; 144 chatSessions (48 genuinely empty — kind=0 meta only).
- Fixtures: `tests\fixtures\copilot_{basic,compaction,reasoning_injected,forward}.jsonl`, `chatsessions_{basic,alt}.jsonl` (regenerate via `scratch/make_fixtures.py`).

## Step-2 facts worth carrying

- `adapter\core\` is committed generated output. Regenerate only via `.\.venv\Scripts\python.exe scripts\sync_core.py`; `--check` = drift gate, `--audit` = no-cloud gate.
- Upstream @ `cae3d8cd` has 3 cloud URL literals; `URL_NEUTRALIZATIONS` in sync_core.py rewrites them (fails loudly if upstream drifts). See the dated note in DESIGN §4.
- `local_flush_session` / `local_search_memories` / `_local_forget_repo` are **degrade stubs** until step 5 (TC-SWP-*, TC-CAP-*).
- `flush_session` is reached through `memory_core.checkpoint_session`'s globals, not a `hook_runner` import (dated note in TEST-PLAN §2).
- Vendored modules import each other flat (`import telemetry`, `from memory_core import …`) → tests must put `adapter\core` AND `adapter` on `sys.path`.

## Session notes (append-only)

- 2026-12-08 — Kickoff docs complete (SPEC/DESIGN/TEST-PLAN/KICKOFF). No code yet.
- 2026-12-08 (2) — Upstream source is now the user's fork `C:\git\github\mem0-oss` (origin git@github.com:fghxu/mem0, `main` @ cae3d8cd, clean tree). `sync_core.py` (step 2) vendors from it; fork tracked files are never modified. The original clone `C:\git\github\mem0` is no longer referenced — do not use it.
- 2026-12-08 (3) — Step 1 done: git init, skeleton dirs, `config.py` (377 lines) + 43 TC-CFG tests green. Decisions recorded: stack venv has no pytest/pip → repo `.venv` via `uv`; `load_config_safe()` is the never-raises hook entry helper; unknown config keys warned+preserved; explicit `python_exe` kept with warning when missing. No V-items touched.
