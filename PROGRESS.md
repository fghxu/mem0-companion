# PROGRESS.md — working state

*(The implementing agent's durable memory. **Update at every commit.** A fresh session starts by reading `docs\KICKOFF.md` + this file, then only the current step's doc sections. Keep each session note ≤ 5 lines, append-only.)*

**Updated:** 2026-12-08 (session 4)
**Current step:** 5 COMPLETE — local_swap real impl + capture pipeline (TC-SWP-*, TC-CAP-*) — 30 new tests green (full suite 158 passed, 1 skipped LLM-gated)
**Next step:** 6 — dispatcher + hooks template (TC-DIS)
**Last commit:** 07199ba `feat: capture pipeline + real local_swap bodies (TC-SWP/TC-CAP green)`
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
| 4 | archive + provenance registry (TC-ARC, TC-PRV) | DONE 2026-12-08 (21 tests green; commits 5e6961d, d30a968) |
| 5 | local_swap + capture pipeline (TC-SWP, TC-CAP) | DONE 2026-12-08 (30 tests green; commits 2ff1645, 07199ba) |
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
| V7 | `copilot sessions import` round-trip of archived transcript | RESOLVED 2026-12-08: import REJECTS raw events.jsonl (needs semantic-session format). Archive feeds the viewer (ADR-003 guaranteed path), not CLI import. Pinned by TC-ARC-09. |
| V8 | VS Code setting name to disable built-in Copilot Memory | OPEN |
| V9 | Local harness `UserPromptSubmit` injection support | OPEN (phase-2) |
| V10 | `sessions import` forks vs preserves session id | BLOCKED (V7): cannot import raw archive, so id comparison impossible without a raw→semantic converter (out of phase-1 scope) |

## Next action

Step 6: `dispatcher.py` + `hooks.json.template` (TC-DIS). Read DESIGN §6 (hook wiring, ~lines 339–388) + TEST-PLAN §12 area for TC-DIS. Dispatcher routes stdin JSON → vendored `hook_runner` actions (session-start / user-prompt / stop / flush), sniffs harness dialect (§6.3), prints only our `additionalContext` JSON, all exceptions → log + exit 0. Fast-path latency budgets in §6.4. Recall output contract in §6.2.

## Step-5 facts worth carrying

- `capture.capture_session(session_id, *, reason, cfg, repo=None, store=None, hook_input=None) -> {status, memory_count, memory_ids, archived_bytes, duration_ms}`. Statuses: `semantic-succeeded` | `nothing-to-flush` | `error`. Cursor advances ONLY after a successful add batch (replay-safe). `resolve_transcript()` finds `events.jsonl` via registry row → hook payload → `~\.copilot\session-state\<sid>\events.jsonl`. `build_metadata()` writes §11.2 fields (incl. `dirs`, `event_range`, `capture_version`). `INSTRUCTIONS` = §5.8 echo rule.
- `local_swap.memory(cfg=None)` = lazy singleton over `mem0_local.get_memory()`; `_inject_stack_path` puts `cfg.mem0_install` + its `.venv\Lib\site-packages` on sys.path (repo venv imports the stack — both CPython 3.11.15). `reset_memory_singleton()` is the test seam.
- **OSS filter shape (DESIGN §5.4 pseudocode was WRONG):** mem0 OSS `search()` requires a top-level `user_id`/`agent_id`/`run_id` and matches metadata as **top-level keys** — `{"metadata":{...}}` nesting and bare `{"AND":[...]}` both raise. Use `_build_search_filters`: repo scope → `{"user_id":u,"project_id":p}`; dir → adds `{"dirs":{"contains":d}}`; run_id → top-level. `search(query, filters=…, top_k=…, threshold=…)` (kwarg is `top_k`, NOT `limit`).
- `add(messages, user_id=, run_id=, metadata=, prompt=, infer=True)` — `prompt=` is the extraction-instructions kwarg in mem0ai 2.2.1. Result items: `{id, event, memory, role, actor_id}`; filter `event=="ADD"`. `infer=False` stores verbatim (no LLM) — used by live tests. `delete_all(user_id=)` for scratch cleanup.
- `local_flush_session(store, hook_input, reason, *, cfg=None)` and `local_search_memories(..., cfg=None)` accept an injected cfg (tests pass scratch cfg; production uses `load_config_safe()`).
- LLM (:3030) DOWN → live tests use `infer=False` (Qdrant+fastembed only). LLM-extraction round-trip (TC-CAP-01 live) gated behind `_tcp(127.0.0.1,3030)` skip. Do NOT start Unsloth Studio unattended.
- Vendored `memory_core` already has `local_swap.apply()` wired at import (step-2 patch), so `import memory_core` in tests yields the patched namespace; `MemorySearchResult(succeeded, matched_count, already_shown_count, memories)`.

## Step-4 facts worth carrying

- `archive.ArchiveStore(cfg, machine_id)`: `append(sid, live_path, cursor, new_offset, meta) -> {status, archived_bytes, content_hash}` (never raises; `status:"error"` on disk failure), `copy_checkpoint(sid, n, source_path)`, `finalize(sid)`, `snapshot_meta(sid)`, `archive_path(sid)`, `gc()`.
- `provenance.open_registry(cfg)` -> `Registry`: `upsert_session` (does NOT touch cursor), `advance_cursor`, `get_session`, `list_sessions`, `set_archive_path`, `set_status`, `link_memory` (upsert), `get_memory`, `memories_for_session`, `session_for_memory`, `set_sync_state`, `pending_sync`, `mark_dup`/`is_dup_marked`/`dup_marked_ids`, `tombstone`/`get_tombstone`, `record_dup_rate`/`last_dup_rate`, `log`. FK ON: a memory's session row must exist first.
- Registry DDL is idempotent and shared with config.py's `machines` table.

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
- `local_flush_session` / `local_search_memories` / `_local_forget_repo` were degrade stubs at step 2; **replaced with real bodies in step 5** (see Step-5 facts).
- `flush_session` is reached through `memory_core.checkpoint_session`'s globals, not a `hook_runner` import (dated note in TEST-PLAN §2).
- Vendored modules import each other flat (`import telemetry`, `from memory_core import …`) → tests must put `adapter\core` AND `adapter` on `sys.path`.

## Session notes (append-only)

- 2026-12-08 — Kickoff docs complete (SPEC/DESIGN/TEST-PLAN/KICKOFF). No code yet.
- 2026-12-08 (2) — Upstream source is now the user's fork `C:\git\github\mem0-oss` (origin git@github.com:fghxu/mem0, `main` @ cae3d8cd, clean tree). `sync_core.py` (step 2) vendors from it; fork tracked files are never modified. The original clone `C:\git\github\mem0` is no longer referenced — do not use it.
- 2026-12-08 (3) — Step 1 done: git init, skeleton dirs, `config.py` (377 lines) + 43 TC-CFG tests green. Decisions recorded: stack venv has no pytest/pip → repo `.venv` via `uv`; `load_config_safe()` is the never-raises hook entry helper; unknown config keys warned+preserved; explicit `python_exe` kept with warning when missing. No V-items touched.
- 2026-12-08 (4) — Steps 2–5 done this session. Step 5: `capture.py` + real `local_swap.py` bodies, 30 tests green (full suite 158 passed / 1 skipped LLM-gated). Key correction: DESIGN §5.4 search-filter pseudocode (`{"metadata":{…}}` / `{"AND":[…]}`) is INVALID for mem0 OSS — fixed to top-level metadata keys (recorded in Step-5 facts). Live tests run with `infer=False` (Qdrant only); LLM round-trip gated. No V-items touched.
