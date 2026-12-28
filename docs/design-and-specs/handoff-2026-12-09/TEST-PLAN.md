# Mem0 Companion — TDD Test Plan (handoff edition)

| | |
|---|---|
| **Date stamp** | 2026-12-09 |
| **Cases** | **186** across 27 categories |
| **Companions** | [SPEC.md](./SPEC.md) · [DESIGN.md](./DESIGN.md) |
| **Rule** | Every case is written **before** the code it covers, failing for the stated reason, then made green. No case may be deleted to make a build pass. |

Levels: **U** unit · **I** integration (real SQLite/Qdrant or a local fake) · **F** fault drill · **P** performance · **M** manual/one-off verification.
Priority: **P0** = blocks acceptance stage 1 · **P1** = blocks stage 2/3 · **P2** = regression safety.

---

## 0. TDD protocol

1. **Red first.** Write the test, run it, confirm it fails *for the expected reason* (assertion, not import error). Record that reason in the commit message.
2. **One behaviour per test.** A test whose name contains "and" is usually two tests.
3. **Fixtures are checked in** under `tests\fixtures\` and are anonymised copies of real transcripts. Never read from `~\.copilot` in a test.
4. **No network.** A test that opens a socket must bind loopback itself or use a fake refused endpoint. Real Qdrant/LLM use requires `@pytest.mark.integration` **and** a scratch scope that the test deletes in `finally`.
5. **Scratch scopes only.** Any write into the real vector store uses `user_id` prefixed `test-` or `smoke-`/`install-check`, and the test must delete every id it created.
6. **No assertions on private internals** unless the contract is the internals (e.g. `_rank`). Assert observable output: files, exit codes, JSON on stdout, DB rows.
7. **Determinism.** No sleeps for correctness (only for the idle/bridge timers, with a shortened configured value). Time is injected or monkeypatched.
8. **Runner:** `& .\.venv\Scripts\python.exe -m pytest tests -q --tb=short -x` from the repo root. `scripts\run_conformance.py` is the gate for stages.

---

## 1. TC-CFG — configuration (6)

| ID | Test (given → when → then) | Lvl | Red-first failure | Pri |
|---|---|---|---|---|
| TC-CFG-01 | no `config.json` → `config.load()` → all defaults present, `hook_coverage == "medium"` | U | `AttributeError`/no module | P0 |
| TC-CFG-02 | `config.json` sets `top_k: 9` → load → `top_k == 9`, defaults for the rest | U | value ignored | P0 |
| TC-CFG-03 | env `MEM0_CODE_TOP_K=12` overrides file value 9 | U | file wins | P0 |
| TC-CFG-04 | `hook_coverage: "bogus"` → load → value falls back to `medium` + warning recorded | U | exception escapes | P0 |
| TC-CFG-05 | corrupt JSON (`{oops`) → load → defaults returned, no exception | U | `JSONDecodeError` raised | P0 |
| TC-CFG-06 | unknown key `"foo": 1` → load → key preserved in the merged mapping + warning | U | key dropped | P2 |

## 2. TC-XPL — cross-platform (5)

| ID | Test | Lvl | Red-first failure | Pri |
|---|---|---|---|---|
| TC-XPL-01 | `platform="linux"` → every path helper returns POSIX strings without `\` | U | hardcoded separators | P0 |
| TC-XPL-02 | `hook_python(..., mode="auto", platform="linux")` returns the input unchanged | U | Windows logic applied | P0 |
| TC-XPL-03 | config paths expand `~` and `%VAR%`/`$VAR` correctly on the host OS | U | literal tilde kept | P1 |
| TC-XPL-04 | source scan: no `C:\Users\` literal in `adapter\**\*.py` | U | hardcoded user path | P0 |
| TC-XPL-05 | registry timestamps are UTC ISO-8601 with `Z`/`+00:00` | U | naive local time | P2 |

## 3. TC-PYW — Windows interpreter selection and pythonw safety (10)

| ID | Test | Lvl | Red-first failure | Pri |
|---|---|---|---|---|
| TC-PYW-01 | win32 + `...\python.exe` + sibling `pythonw.exe` exists → returns `...\pythonw.exe` | U | returns python.exe | P0 |
| TC-PYW-02 | win32 + `...\Python.EXE` → `...\pythonw.EXE` (case preserved) | U | case mangled | P1 |
| TC-PYW-03 | win32 + sibling missing → returns `python.exe` **and** logs a warning | U | broken path returned | P0 |
| TC-PYW-04 | win32 + `mode="python"` → unchanged | U | mode ignored | P0 |
| TC-PYW-05 | win32 + `mode="pythonw"` → `pythonw.exe` even when the file is absent (explicit user choice) | U | silently downgraded | P1 |
| TC-PYW-06 | `python_exe="py"` (launcher) → unchanged on every platform | U | guessed a sibling | P1 |
| TC-PYW-07 | `render_hooks` on win32 → every command string starts with `"...\pythonw.exe"` | U | python.exe in command | P0 |
| TC-PYW-08 | `self_test_hook` with a bogus interpreter path → `{"ok": false}` and the installer returns non-zero | U | crash instead of a verdict | P0 |
| TC-PYW-09 | dispatcher invoked with `sys.stdout = None` and a valid payload → exit 0, no output, one `no-stdout` marker in `plugin-errors.log` | U | `AttributeError` on `print` | P0 |
| TC-PYW-10 | `capture._log()`/`local_swap._log()` with `sys.stderr = None` → no exception | U | `AttributeError` | P0 |
| TC-PYW-11 | `platforms.no_window_kwargs()` → `{"creationflags": CREATE_NO_WINDOW}` when `os.name == "nt"`, `{}` otherwise (both branches) | U | unconditional kwarg → `ValueError` on POSIX; missing kwarg → window returns | P0 |
| TC-PYW-12 | after a production-style import (both `adapter` and `adapter\core` on `sys.path`), `memory_core._git is local_swap._local_git` | U | rebinding never applied → console child per `git` call | P0 |
| TC-PYW-13 | `local_swap._local_git(repo, …)` output equals upstream `_git(...)` on a real repo for all four provenance calls; `""` for a bogus cwd instead of raising | U | provenance output changed / exception escapes | P0 |
| TC-PYW-14 | `apply()` with the five required symbols and **no** `_git` applies cleanly and logs "console windows may reappear"; still raises `LocalSwapError` for missing **required** symbols; `_git` not in `REQUIRED_UPSTREAM_SYMBOLS` | U | optional rebinding became a hard dependency → upstream rename bricks the adapter | P0 |
| TC-PYW-15 | Windows only: a console child spawned **with** `no_window_kwargs()` reports `GetConsoleWindow() == 0`; the flagless control reports non-zero where a console window is observable (headless window stations assert the positive guarantee + flag value only). Skipped on POSIX | I | mock-only proof; real suppression unverified | P0 |
| TC-PYW-16 | spawn spy (`subprocess.run`/`Popen`) → `config.load_config()` starts **zero** processes | U | `platform.system()`/`release()` → `cmd /c ver` with `shell=True` and no flags → a console per hook | P0 |
| TC-PYW-17 | spawn spy → `dispatcher.main(["stop"])` with a payload: every spawn carries `CREATE_NO_WINDOW` **or** `DETACHED_PROCESS`, and none uses `shell=True` | U | an unflagged console child anywhere on the hook path | P0 |
| TC-PYW-18 | static guard: `platform.(system\|release\|uname\|win32_ver\|node\|processor\|architecture)(` has **0** matches in `adapter\mem0_adapter\*.py` (comment lines excluded) | U | a probe reappears and the runtime tests only pass because the module cached an earlier result | P0 |
| TC-PYW-19 | Windows only: `config._machine_label()` returns a non-empty string containing `Windows` and spawns nothing — asserted in a **fresh process** | U | in-process proof passes while a real hook still spawns (the cache trap) | P0 |
| TC-PYW-20 | same spy over `flush_worker.main(<prepared handoff>)`: no unflagged spawn, no `shell=True`; the handoff must carry evidence events and the test asserts `load_config` was reached | U | the worker short-circuits to `nothing-to-flush` and the audit passes vacuously | P0 |
| TC-PYW-21 | `memory_core.detached_process_kwargs("win32")` == `DETACHED_PROCESS\|CREATE_NEW_PROCESS_GROUP`; `bridge.spawn_bridge` passes those flags + `STARTF_USESHOWWINDOW`/`SW_HIDE` (kwargs asserted, no process started) | U | a blanket "add `CREATE_NO_WINDOW` everywhere" change regresses the legitimately detached children | P0 |

> **2026-12-10 dated note (append-only, no existing case renumbered):** TC-PYW-11..15 added by
> [FIX-git-console-window.md](../handoff-2026-12-10/FIX-git-console-window.md) — after the hooks
> moved to `pythonw.exe`, the vendored `memory_core._git()` spawned `git` four times per repo
> resolution with no `creationflags`, and a console-subsystem child of a console-less parent gets a
> NEW console (a visible window) on every `agentStop`. Fixed without editing `adapter\core\*`:
> `platforms.no_window_kwargs()` + `local_swap._local_git()` rebound through a new
> `OPTIONAL_REBINDINGS`. This section now holds **15** cases (the heading count above is the
> original baseline and is left untouched per the append-only rule). TC-PYW-15's negative control
> is measurement-gated: on a headless window station `GetConsoleWindow()` is 0 for every child and
> `AllocConsole()` fails, so only the positive guarantee is assertable there.

> **2026-12-10 dated note #2 (append-only, no existing case renumbered):** TC-PYW-16..21 added by
> [FIX-2-console-window-exhaustive.md](../handoff-2026-12-10/FIX-2-console-window-exhaustive.md).
> TC-PYW-11..15 were necessary but not sufficient: `config._machine_label()` called
> `platform.system()`/`platform.release()`, which run `cmd /c ver` through a shell with no
> `creationflags`, and it runs inside `config.load_config()` — i.e. in **every** hook event, the
> flush worker and the conversation MCP. Fixed by building the label from `sys.getwindowsversion()`
> / `os.uname()` and the machine id from `socket.gethostname()`, with `platform` removed from the
> module. This section now holds **21** cases (the heading count above is the original baseline and
> is left untouched per the append-only rule). Two rules these cases encode: (a) any probe of a
> `platform`-like helper must run in a **fresh process** or with `platform._uname_cache` cleared,
> because the module memoises its `ver` probe — that is exactly how handoff #1 missed `release()`;
> (b) `subprocess.run` delegates to `Popen`, so a delegating recorder sees two records per process.
> TC-PYW-21 is a **regression guard**, not a red-first case: the worker and bridge flags were
> already correct, and it exists so a future blanket fix cannot flatten them.


## 4. TC-HST — hook file rendering and spelling (9)

| ID | Test | Lvl | Red-first failure | Pri |
|---|---|---|---|---|
| TC-HST-01 | `render_hooks(..., coverage="medium")` → exactly 4 keys `{sessionStart, userPromptSubmitted, agentStop, preCompact}` | U | 8 keys rendered | P0 |
| TC-HST-02 | any coverage → no key from `{SessionStart, UserPromptSubmit, Stop, PreCompact, PostToolUse, SubagentStart, SubagentStop, SessionEnd}` | U | Pascal key present | P0 |
| TC-HST-03 | `minimum` → 2 keys; `full` → 8 keys with the exact camel set | U | wrong set | P0 |
| TC-HST-04 | every entry: command contains the quoted absolute dispatcher path + the right action; timeouts are 6/6/3/3 | U | wrong action/timeout | P0 |
| TC-HST-05 | re-render twice → byte-identical file (idempotent) | U | ordering/timestamp churn | P0 |
| TC-HST-06 | existing different managed file without `force` → `{"status": "refused"}`; with `force` → written | U | silent overwrite | P0 |
| TC-HST-07 | file without our marker → never overwritten, even with `force` | U | user file clobbered | P0 |
| TC-HST-08 | unknown coverage → `ValueError` listing the valid values | U | silent default | P2 |
| TC-HST-09 | **after reinstall + one turn:** `logs\hooks.jsonl` contains exactly one record per event (no same-millisecond twin) | M | duplicate records | P0 |

## 5. TC-VEN — vendoring and patching (5)

| ID | Test | Lvl | Red-first failure | Pri |
|---|---|---|---|---|
| TC-VEN-01 | `sync_core.py --upstream <fixture>` → all core modules copied + `_harness_id.py` written with `HARNESS_ID="vscode-copilot"` | U | missing file | P0 |
| TC-VEN-02 | run twice → patch blocks appear exactly once (idempotent) | U | duplicated block | P0 |
| TC-VEN-03 | `telemetry.is_enabled() is False` and both PostHog URLs are `127.0.0.1:1` | U | telemetry live | P0 |
| TC-VEN-04 | pristine tree + `--check` → exit 0, no diff | U | false drift | P0 |
| TC-VEN-05 | hand-edit a vendored file → `--check` → non-zero + diff of the offending file | U | drift undetected | P0 |

## 6. TC-NET — no-cloud enforcement (7)

| ID | Test | Lvl | Red-first failure | Pri |
|---|---|---|---|---|
| TC-NET-01 | scan `adapter\**\*.py`: every URL literal has host in {127.0.0.1, localhost}; `api.mem0.ai` absent outside comments | U | cloud literal found | P0 |
| TC-NET-02 | inject a fixture file containing `https://api.mem0.ai/v1` → the audit fails and names the file+line | U | audit passes | P0 |
| TC-NET-03 | patched `memory_core` with `MEM0_API_KEY` set → no outbound request attempted (socket monkeypatched to fail the test) | U | request attempted | P0 |
| TC-NET-04 | `mem0_adapter` never imports `requests`, `httpx`, `openai` or `mem0` at module import time | U | heavy/cloud import | P0 |
| TC-NET-05 | recall with the network blocked → empty result, exit 0, `sync_log`/log entry written | F | exception or hang | P0 |
| TC-NET-06 | `local_swap._local_api_key()` with a real key in env → returns `"local-stack"` + warning | U | real key used | P0 |
| TC-NET-07 | `llm.provider=local` and a socket spy installed → an extraction run opens **no** outbound socket | U | egress | P0 |

## 7. TC-SEC — secret hygiene (4)

| ID | Test | Lvl | Red-first failure | Pri |
|---|---|---|---|---|
| TC-SEC-01 | payload containing `sk-…`, `ghp_…`, `AKIA…` → `hooks.jsonl` shows `[REDACTED]` | U | secret logged | P0 |
| TC-SEC-02 | long payload → logged record is truncated at the configured cap and marked `"truncated": true` | U | unbounded log | P2 |
| TC-SEC-03 | `add()` call args → `user_id` is never inside metadata; identity keys stripped | U | identity duplicated | P0 |
| TC-SEC-04 | `status --paths` prints no secret values, only paths and sizes | U | secret echoed | P1 |

## 8. TC-TRA — transcript discovery and reading (6)

| ID | Test | Lvl | Red-first failure | Pri |
|---|---|---|---|---|
| TC-TRA-01 | session-state transcript exists → resolver returns it with `kind="session-state"` | U | wrong path | P0 |
| TC-TRA-02 | no session-state dir, payload has `transcript_path` → that path, `kind="payload"` | U | ignored | P0 |
| TC-TRA-03 | only `workspaceStorage\*\GitHub.copilot-chat\transcripts\<sid>.jsonl` → found, `kind="copilot-chat-transcript"`; two candidates → newest mtime wins | U | not found | P0 |
| TC-TRA-04 | `transcript_search_roots` glob matches → `kind="custom"` | U | ignored | P1 |
| TC-TRA-05 | nothing anywhere → returns `None` (no exception) | U | exception | P0 |
| TC-TRA-06 | file ends with a partial line → `read_events` returns complete lines only, `new_offset` at the last `\n`; next call with appended bytes returns only the tail | U | duplicates or lost tail | P0 |

## 9. TC-PAR — parsers (8)

| ID | Test | Lvl | Red-first failure | Pri |
|---|---|---|---|---|
| TC-PAR-01 | fixture `session.start` → `session_id`, `workspace_path`, `selected_model`, `session_start`, `producer` populated | U | missing fields | P0 |
| TC-PAR-02 | parse with `start_offset = file_size` → zero events, offset unchanged | U | re-read | P0 |
| TC-PAR-03 | one malformed JSON line among good ones → parsed subset returned, `lines_skipped == 1` | U | exception | P0 |
| TC-PAR-04 | 60 % malformed → `stats` marks the session suspect | U | silent | P1 |
| TC-PAR-05 | `session.compaction_complete` → checkpoint number + path surfaced | U | dropped | P0 |
| TC-PAR-06 | `subagent.started/completed` → annotated, not extracted as messages | U | treated as message | P2 |
| TC-PAR-07 | `local_chatsessions` fixture (per-line objects) → messages extracted with `session_id=None` | U | crash | P1 |
| TC-PAR-08 | `local_chatsessions` fixture (`records: [...]` shape) → same result | U | crash | P1 |

## 10. TC-NRM — normalization (6)

| ID | Test | Lvl | Red-first failure | Pri |
|---|---|---|---|---|
| TC-NRM-01 | user + assistant events → two messages with the right roles and text | U | wrong mapping | P0 |
| TC-NRM-02 | tool start+complete whose `toolCallId` matches the assistant message's `toolRequests` → rendered inside that message | U | standalone message | P0 |
| TC-NRM-03 | orphan tool pair → standalone message, args ≤ 2000 chars, result ≤ 2500 chars | U | unbounded | P0 |
| TC-NRM-04 | `session.task_complete` → `"Turn summary: …"` assistant message | U | dropped | P1 |
| TC-NRM-05 | `exclude.reasoning_text = true` → reasoning absent from every message | U | reasoning leaks | P1 |
| TC-NRM-06 | message containing an injected block of ≥ 30 chars → replaced by `[mem0-recall elided]`; a 29-char near-match is left alone | U | echo survives / over-strip | P0 |

## 11. TC-ARC — archive (6)

| ID | Test | Lvl | Red-first failure | Pri |
|---|---|---|---|---|
| TC-ARC-01 | append range `[0, n)` → archive file equals the source prefix; meta `cursor=n`, `bytes=n` | U | bytes differ | P0 |
| TC-ARC-02 | `meta.content_hash` equals sha256 of the archived file | U | wrong hash | P0 |
| TC-ARC-03 | second append of `[n, m)` → file = first `m` bytes exactly, no duplication | U | duplicated block | P0 |
| TC-ARC-04 | compaction event with checkpoint files → copies under `checkpoints\cp-<n>.json` | U | missing copy | P1 |
| TC-ARC-05 | `archive.compress = true` + finalize → `events.jsonl.gz`, `finalized: true` | U | not compressed | P2 |
| TC-ARC-06 | `retention_days = null` → finalize deletes nothing | U | data deleted | P2 |

## 12. TC-PRV — provenance registry (8)

| ID | Test | Lvl | Red-first failure | Pri |
|---|---|---|---|---|
| TC-PRV-01 | fresh open → all six tables exist; `sessions` PK is `(machine_id, session_id)` | U | schema wrong | P0 |
| TC-PRV-02 | upsert the same session twice → one row, `updated_at` advances | U | duplicate row | P0 |
| TC-PRV-03 | link 3 memories to a session → `memories_for_session` returns all 3 with ranges | U | query empty | P0 |
| TC-PRV-04 | `session_for_memory` → full provenance block (session id, machine, origin, dates, archive path) | U | partial | P0 |
| TC-PRV-05 | memory with a `dup_marks` row → excluded from the recall candidate join | U | duplicate recalled | P1 |
| TC-PRV-06 | forget → memory row `sync_state='tombstoned'` + `tombstones` row with snapshot | U | row deleted silently | P0 |
| TC-PRV-07 | append 10 `sync_log` rows → `duplicate_rate()` computes correctly | U | wrong metric | P1 |
| TC-PRV-08 | capture with no transcript → session `status='missing-transcript'` persisted | U | status lost | P0 |

## 13. TC-SWP — local swap layer (7)

| ID | Test | Lvl | Red-first failure | Pri |
|---|---|---|---|---|
| TC-SWP-01 | `apply(ns)` → all five symbol names rebound to our functions | U | name missing | P0 |
| TC-SWP-02 | `apply(ns)` twice → idempotent, no error | U | second call explodes | P0 |
| TC-SWP-03 | `_local_api_key()` → `"local-stack"` | U | returns None | P0 |
| TC-SWP-04 | `local_flush_session` with no new transcript bytes → `{"status": "nothing-to-flush"}` | I | LLM called anyway | P0 |
| TC-SWP-05 | `local_flush_session` on a session with no resolvable transcript → `{"status": "error", "reason": "missing-transcript"}` | U | exception | P0 |
| TC-SWP-06 | `local_search_memories(scope="repo")` → filters contain `user_id` AND `metadata.project_id` | U | unscoped search | P0 |
| TC-SWP-07 | namespace missing `forget_remote_repo` → `LocalSwapError` naming the symbol | U | silent no-op | P0 |

## 14. TC-CAP — capture pipeline (8)

| ID | Test | Lvl | Red-first failure | Pri |
|---|---|---|---|---|
| TC-CAP-01 | happy path with the LLM faked → `semantic-succeeded`, archive grown, registry links, cursor advanced | I | step missing | P0 |
| TC-CAP-02 | second call, no new bytes → `nothing-to-flush`, memory count unchanged | I | duplicate facts | P0 |
| TC-CAP-03 | transcript with no extractable messages → cursor advanced, `nothing-to-flush` | U | infinite retry | P0 |
| TC-CAP-04 | `add()` receives `run_id == session_id` and metadata containing every §11.2 field | U | missing provenance | P0 |
| TC-CAP-05 | `add()` raises → `error`, cursor **not** advanced, registry `sync_state='failed'` | I | silent loss | P0 |
| TC-CAP-06 | 30 k chars of messages → chunked at turn boundaries, each `add()` ≤ 24 k tokens equivalent | U | oversized batch | P1 |
| TC-CAP-07 | `dedupe=0` → post-pass not called; `dedupe=50` → called once | U | called always/never | P1 |
| TC-CAP-08 | session resolved via the workspaceStorage transcript → registry stores `transcript_kind='copilot-chat-transcript'` | I | kind lost | P1 |

## 15. TC-DIS — dispatcher (8)

| ID | Test | Lvl | Red-first failure | Pri |
|---|---|---|---|---|
| TC-DIS-01 | `session-start` with a valid payload → exit 0, empty stdout, one `hooks.jsonl` record | U | crash/no log | P0 |
| TC-DIS-02 | `user-prompt` on the first prompt → `additionalContext` contains ≥1 memory line + footer `copilot --resume` | I | no injection | P0 |
| TC-DIS-03 | `user-prompt` on a later prompt without a trigger phrase → empty stdout, ≤ 150 ms, no fastembed import | U | heavy import | P0 |
| TC-DIS-04 | `user-prompt` containing "do you remember" → search runs, injection happens | U | phrase ignored | P1 |
| TC-DIS-05 | `stop` → handoff JSON written to `pending\`, stdout empty, ≤ 100 ms | U | inline work | P0 |
| TC-DIS-06 | `flush --reason pre-compact` → handoff carries `reason="pre-compact"` | U | reason lost | P0 |
| TC-DIS-07 | unknown action → exit 0 + `plugin-errors.log` entry | U | non-zero exit | P0 |
| TC-DIS-08 | PascalCase payload (`hook_event_name`) → routed identically to the camelCase payload | U | dropped | P1 |

## 16. TC-REC — cold recall (8)

| ID | Test | Lvl | Red-first failure | Pri |
|---|---|---|---|---|
| TC-REC-01 | fixture corpus → our hybrid payload yields ≥ 0.99 top-5 overlap with `memory().search()` | I | different results | P0 |
| TC-REC-02 | synthetic scores → `_rank` follows 0.65·vector + 0.25·recency + 0.10·project | U | wrong formula | P0 |
| TC-REC-03 | two hits from the same session → only the best is kept | U | duplicates | P1 |
| TC-REC-04 | hit below score 0.1 → dropped | U | noise injected | P1 |
| TC-REC-05 | output format: every memory line has `[session <8hex> · <date> · project <name>]`, footer has one full id | U | missing ids | P0 |
| TC-REC-06 | result set larger than the budget → truncated on a memory boundary, never mid-line | U | broken JSON | P0 |
| TC-REC-07 | zero results → prints nothing at all (not `{}`) | U | noise in prompt | P0 |
| TC-REC-08 | Qdrant refuses the connection → empty result, ≤ timeout, no exception | F | raise/hang | P0 |

## 17. TC-BRG — warm bridge (5)

| ID | Test | Lvl | Red-first failure | Pri |
|---|---|---|---|---|
| TC-BRG-01 | `GET /health` → `{"ok": true, "uptime_s": n}` | I | 404 | P1 |
| TC-BRG-02 | `POST /search` → same dict shape as the cold path (§12.1) | I | different shape | P1 |
| TC-BRG-03 | second daemon start → refuses because the lock is held | I | two daemons | P1 |
| TC-BRG-04 | lock older than 60 s → reclaimed | I | deadlock | P2 |
| TC-BRG-05 | bridge process killed → dispatcher falls back to cold path and still injects | F | no output | P1 |

## 18. TC-OND — trigger phrases (5)

| ID | Test | Lvl | Red-first failure | Pri |
|---|---|---|---|---|
| TC-OND-01 | "please recall our decision" → match | U | no match | P1 |
| TC-OND-02 | "RECALL" → match (case-insensitive) | U | case-sensitive | P1 |
| TC-OND-03 | "recalled memories are noisy" → no match (word boundary on "recall") | U | substring match | P1 |
| TC-OND-04 | `on_demand_recall.enabled = false` → no match even with a phrase | U | ignored flag | P1 |
| TC-OND-05 | prompt shorter than `min_query_chars` → no trigger search | U | wasted search | P2 |

## 19. TC-MCP — conversation tools (6)

| ID | Test | Lvl | Red-first failure | Pri |
|---|---|---|---|---|
| TC-MCP-01 | `conversation_search("dedupe")` → rows with session id, dates and a matched excerpt | I | empty | P1 |
| TC-MCP-02 | `conversation_open(sid)` → existing markdown path + `resume_command == "copilot --resume <sid>"` | I | missing path | P0 |
| TC-MCP-03 | Local-harness session → `resume_command is null`, markdown still returned | I | null path | P1 |
| TC-MCP-04 | `conversation_list(origin="backfill")` → only backfilled rows | I | unfiltered | P1 |
| TC-MCP-05 | `memory_sources(mid)` → session(s), event ranges, archive paths, sync state | I | partial | P0 |
| TC-MCP-06 | stdio handshake: `initialize` then `tools/list` → exactly the four tools with valid schemas | I | handshake fails | P1 |

## 20. TC-VIW — viewer (5)

| ID | Test | Lvl | Red-first failure | Pri |
|---|---|---|---|---|
| TC-VIW-01 | render a fixture → header with id/workspace/dates and one block per turn | U | malformed output | P0 |
| TC-VIW-02 | tool result of 50 k chars → truncated to the bound, `[...truncated]` marker | U | huge file | P2 |
| TC-VIW-03 | archive missing → clear error result, no traceback, no partial file | U | crash | P1 |
| TC-VIW-04 | render twice → byte-identical output | U | churn | P2 |
| TC-VIW-05 | `--show-reasoning` off → reasoning absent; on → present | U | flag ignored | P2 |

## 21. TC-DDP — dedupe and echo (6)

| ID | Test | Lvl | Red-first failure | Pri |
|---|---|---|---|---|
| TC-DDP-01 | `dedupe=0` with an injected-span in the transcript → span still stripped from the extraction input | U | echo reaches the LLM | P0 |
| TC-DDP-02 | `dedupe=20` → no `dup_marks` rows written | U | over-eager | P1 |
| TC-DDP-03 | `dedupe=50`, similarity 0.92 → one `dup_marks` row, **no** delete | I | deletion | P1 |
| TC-DDP-04 | threshold interpolation: 40→0.97, 60→0.935, 79→0.90 (within 1e-3) | U | wrong curve | P1 |
| TC-DDP-05 | `dedupe=90`, similarity 0.88 → survivor updated, loser deleted, tombstone with union ranges | I | data loss without trace | P1 |
| TC-DDP-06 | duplicate rate reported for 0, 20, 50 and 90 | U | missing metric | P1 |

## 22. TC-BKF — backfill (6)

| ID | Test | Lvl | Red-first failure | Pri |
|---|---|---|---|---|
| TC-BKF-01 | `--dry-run` over a fixture tree → lists N sessions, writes nothing (registry unchanged) | U | writes | P1 |
| TC-BKF-02 | already-registered session → skipped in a normal run | I | re-added | P1 |
| TC-BKF-03 | three fixtures with different `session_start` → processed in ascending order | U | wrong order | P1 |
| TC-BKF-04 | session 2 of 3 raises → run continues, failure recorded, sessions 1 and 3 stored | I | aborts | P1 |
| TC-BKF-05 | resume after interruption → processes only the remaining sessions | I | restarts | P1 |
| TC-BKF-06 | bundle manifest import → sessions registered with the manifest's `machine_id` and `origin='backfill'` | I | wrong machine | P2 |

## 23. TC-FLT — fault drills (7)

| ID | Test | Lvl | Red-first failure | Pri |
|---|---|---|---|---|
| TC-FLT-01 | Qdrant stopped → recall returns empty, exit 0, one log line | F | raise | P0 |
| TC-FLT-02 | LLM port refused → flush `error`, handoff requeued, `flush-worker.log` shows the reason | F | silent success | P0 |
| TC-FLT-03 | worker killed mid-flush → `.running` handoff becomes recoverable after the stale window and is retried | F | stuck forever | P0 |
| TC-FLT-04 | transcript with 5 malformed lines → capture succeeds on the rest, counts recorded | F | abort | P0 |
| TC-FLT-05 | corrupt `config.json` → dispatcher runs on defaults, exit 0 | F | crash | P0 |
| TC-FLT-06 | `.running` handoff older than 7 days → deleted, no retry storm | F | infinite retries | P1 |
| TC-FLT-07 | missing transcript for 3 consecutive flushes → bounded attempts then `failed`, visible in `status` | F | unbounded | P1 |

## 24. TC-PER — latency budgets (5)

| ID | Test | Lvl | Red-first failure | Pri |
|---|---|---|---|---|
| TC-PER-01 | `stop` end-to-end ≤ 100 ms (p95 of 20 runs) | P | slower | P0 |
| TC-PER-02 | non-first `user-prompt` without a trigger ≤ 150 ms | P | heavy imports | P0 |
| TC-PER-03 | first-prompt cold recall ≤ 1500 ms against the real stack | P | slower | P0 |
| TC-PER-04 | bridge recall ≤ 500 ms warm | P | slower | P1 |
| TC-PER-05 | dispatcher process does not import `mem0`, `torch` or `fastembed` on the capture path (assert `sys.modules`) | U | accidental import | P0 |

## 25. TC-INS — installer / uninstaller (10)

| ID | Test | Lvl | Red-first failure | Pri |
|---|---|---|---|---|
| TC-INS-01 | install twice with the same params → identical hooks file and config (idempotent) | U | churn | P0 |
| TC-INS-02 | existing different managed file without `-Force` → refuses, exit non-zero, file untouched | U | overwrite | P0 |
| TC-INS-03 | rendered file: 4 keys for `medium`, zero Pascal keys, interpreter is `pythonw.exe` on win32 | U | old contract | P0 |
| TC-INS-04 | config written from params; extra pre-existing keys preserved | U | keys lost | P1 |
| TC-INS-05 | MCP registration twice → one entry, one `.bak`, valid JSON both times | U | duplicates/corrupt | P0 |
| TC-INS-06 | `uninstall` removes the hooks file (marker match), the MCP entry and the task; leaves the user's `pre-tool-hook.json` untouched | U | foreign file deleted | P0 |
| TC-INS-07 | **doc lint:** every `param(...)` in `install.ps1` appears with identical spelling in `Installation.md`, and vice versa | U | drift | P1 |
| TC-INS-08 | pre-flight with the venv import broken → aborts with the reason, exit non-zero, nothing written | U | partial install | P0 |
| TC-INS-09 | `install.ps1 -WhatIf` → prints the intended actions, writes nothing (hooks, config, MCP all unchanged) | M | writes | P1 |
| TC-INS-10 | `status --paths` lists data dir, hooks file, resolved interpreter, and each log/db with exists/size/mtime | U | missing section | P1 |

## 26. TC-EVL — evaluation harness (5)

| ID | Test | Lvl | Red-first failure | Pri |
|---|---|---|---|---|
| TC-EVL-01 | question file validation: missing `expected_session_id` → clear error naming the record | U | silent skip | P1 |
| TC-EVL-02 | synthetic results → Recall@1/@5 computed exactly (hand-calculable fixture) | U | wrong metric | P1 |
| TC-EVL-03 | synthetic results → session-id accuracy exact | U | wrong metric | P1 |
| TC-EVL-04 | report JSON contains questions, metrics, latency, duplicate rate, model name, timestamp | U | incomplete | P2 |
| TC-EVL-05 | `--model B` → two reports written and comparable side by side | I | overwrite | P2 |

## 27. TC-LLM — extraction LLM provider: local `:3030` ⇄ AWS Bedrock (15)

Fake-server fixture: `tests\fixtures\fake_anthropic.py` (loopback, validates the Anthropic wire contract and records the body). No test may reach AWS.

| ID | Test | Lvl | Red-first failure | Pri |
|---|---|---|---|---|
| TC-LLM-01 | `provider="local"` → `build_mem0_config()` returns the stack config **unchanged** (deep equality) | U | path disturbed | P0 |
| TC-LLM-02 | `base_url="https://…/anthropic"` (auto) → only the `llm` section changes; `embedder`, `vector_store`, `history` are byte-identical to the stack config | U | embedder replaced | P0 |
| TC-LLM-03 | non-loopback `base_url` with `allow_cloud_egress=false` → `ConfigError` naming the host; with `true` → accepted | U | silent egress | P0 |
| TC-LLM-04 | loopback `base_url` with `allow_cloud_egress=false` → accepted (the fake server tests rely on it) | U | refused | P1 |
| TC-LLM-05 | `normalize_base_url`: `.../anthropic`, `.../anthropic/v1`, `.../anthropic/v1/messages` all → `.../anthropic` | U | duplicated `/v1/messages` | P0 |
| TC-LLM-06 | key resolution: `llm.api_key` wins over env; env wins over keyring; none present → empty string with a warning (gateway mode is allowed) | U | wrong precedence | P0 |
| TC-LLM-07 | transcript containing `sk-live-…` and `C:\Users\<user>\…` → the body recorded by the fake server contains neither; it contains `~` and `[REDACTED]` | I | leak | P0 |
| TC-LLM-08 | provider pointed at the fake server → request carries `anthropic-version: 2023-06-01`, `x-api-key` (when a key is set), top-level `system`, `max_tokens`, and **no** `seed`/`response_format`; the fake rejects a violating payload | I | wrong dialect | P0 |
| TC-LLM-09 | `doctor --llm` against the fake server → `result: ok` with dialect, model, host, auth mode, latency and usage | I | no report | P1 |
| TC-LLM-10 | fake server returns 401 → `llm-auth`, exactly **one** attempt; 429 → `llm-throttled`, `max_retries` attempts with growing delays, then `error` | I | retry storm / silent success | P0 |
| TC-LLM-11 | Anthropic transport selected while `anthropic` is absent → `llm-provider-missing`, the pip command in `sync_log`, archive intact, cursor **not** advanced | I | crash / data loss | P0 |
| TC-LLM-12 | `provider="aws_bedrock"` with no `aws_region` or a model lacking a provider prefix (`anthropic.`/`meta.`/…) → `ConfigError` naming the offending key | U | late opaque failure | P1 |
| TC-LLM-13 | same query, same corpus → the top-5 memory ids are identical with `local` and with a stubbed Bedrock provider (recall must not depend on the extraction provider) | I | recall drift | P0 |
| TC-LLM-14 | `select_provider` matrix: `http://127.0.0.1:3030/v1` → openai; `.../anthropic` → anthropic; `.../anthropic/v1` → anthropic; `.../v1/messages` → anthropic; `https://api.anthropic.com` → anthropic; empty base + `auto` → stack; explicit `provider` overrides detection in every case | U | wrong dialect for one of the two URL types | P0 |
| TC-LLM-15 | openai transport against the fake server at `/v1`: request is `POST /v1/chat/completions` with `Authorization: Bearer`, body `model`/`messages`/`max_tokens`/`temperature`, and the reply is read from `choices[0].message.content`; pointing at `http://127.0.0.1:<port>` without `/v1` gets normalised to `/v1` | I | local path broken by the Bedrock work | P0 |

---

## 28. Gate mapping

| Gate | Cases required green |
|---|---|
| **Install** | all TC-INS, TC-HST-01..07, TC-PYW-01..09, TC-LLM-03/04/06/12, TC-VEN-04/05 |
| **Stage 1 smoke** | TC-CFG, TC-PYW, TC-HST, TC-NET, TC-LLM-01..15, TC-TRA, TC-PAR, TC-NRM, TC-ARC, TC-PRV, TC-SWP, TC-CAP, TC-DIS, TC-REC, TC-VIW, TC-FLT, TC-PER, TC-SEC |
| **Stage 2 mini-eval** | above + TC-BRG, TC-OND, TC-MCP, TC-DDP, TC-EVL-01..04 (Recall@5 ≥ 0.70) |
| **Stage 3 full eval** | above + TC-BKF + TC-EVL-05 (Recall@5 ≥ 0.85, session-id ≥ 0.95) |
| **Manual sign-off** | TC-HST-09 (single fire), TC-INS-09 (WhatIf), V14 (pythonw on the company PC) |

## 29. Fixtures inventory (check in before step 3)

| Fixture | Purpose | Notes |
|---|---|---|
| `transcript_min.jsonl` | parser happy path | 12 lines, one session.start, one turn, one tool pair |
| `transcript_partial.jsonl` | partial tail | last line has no `\n` |
| `transcript_malformed.jsonl` | tolerance | 2 of 8 lines corrupt |
| `transcript_compaction.jsonl` | checkpoints | one `session.compaction_complete` |
| `transcript_subagent.jsonl` | subagent events | start/completed pair |
| `chatsessions_perline.jsonl` | Local-harness shape A | |
| `chatsessions_records.json` | Local-harness shape B | |
| `payload_session_start.json` | dispatcher | camelCase |
| `payload_session_start_pascal.json` | dialect tolerance | PascalCase |
| `payload_user_prompt.json` | dispatcher first prompt | includes `transcript_path` |
| `config_min.json` | config tests | |
| `config_corrupt.json` | config tests | invalid JSON |
| `questions_mini.jsonl` | eval | 10 questions with expected ids |
| `fake_anthropic.py` | LLM provider | loopback server serving **both** dialects (`/v1/messages` asserts top-level `system` + `max_tokens` + no `seed`/`response_format`; `/v1/chat/completions` asserts the OpenAI shape), records the body, scriptable 200/401/429 |
| `core_snapshot\` | vendoring diff | 6 small upstream files |

## 30. Test anti-patterns (reject in review)

1. Asserting a mock was called instead of asserting the observable outcome (file, row, stdout JSON).
2. A "regression test" that only re-states the implementation.
3. Timing assertions using `time.sleep`; use the injected clock.
4. Writing to the real collection with `user_id=frank`.
5. Skipping a case with `pytest.skip` because the stack is down — fault cases must simulate the failure instead.
6. Changing a TEST-PLAN contract in code without a dated note in `PROGRESS.md` and this file.

---

## 31. Requirement → test coverage

| Requirement | Cases |
|---|---|
| R-CAP-01..05 | TC-DIS-05/06, TC-CAP-01..08, TC-FLT-02/03 |
| R-REC-01..05 | TC-REC-01..08, TC-OND-01..05, TC-BRG-01..05 |
| R-PRV-01..04 | TC-PRV-01..08, TC-MCP-02..05, TC-VIW-01..05 |
| R-ARC-01..04 | TC-ARC-01..06 |
| R-BKF-01..04 | TC-BKF-01..06 |
| R-DDP-01..03 | TC-DDP-01..06, TC-NRM-06 |
| R-NET-01..04 | TC-NET-01..06, TC-SEC-01..04 |
| R-CFG-01..04 | TC-CFG-01..06 |
| R-TRA-01..04 | TC-TRA-01..06, TC-PAR-01..08, TC-CAP-08 |
| R-HST-01..04 | TC-HST-01..09 |
| R-PYW-01..05 | TC-PYW-01..10, TC-INS-03 |
| R-XPL-01..02 | TC-XPL-01..05, TC-DIS-08 |
| R-OBS-01..03 | TC-DIS-01/07, TC-INS-10, TC-SEC-01/02 |
| R-ACC-01..03 | TC-INS, TC-FLT, TC-PER, TC-EVL, TC-HST-09 |
| R-LLM-01..10 | TC-LLM-01..15, TC-NET-06/07 |

| **TC-PYW-22** | U | `hook_python()` unwraps a venv launcher **trampoline**: a `Scripts\pythonw.exe` with no `python*.dll` beside it and `pyvenv.cfg` `home = <base>` resolves to `<base>\pythonw.exe`; a warning in `warnings` names the trampoline. An explicit `pythonw` argument is unwrapped too. (PROGRESS item 34: the trampoline re-execs a console python.exe and Windows shows a terminal window per hook.) |
| **TC-PYW-23** | U | An interpreter that has `python*.dll` beside it is returned unchanged with no warning; POSIX paths and the `py` launcher are never rewritten. |

| **TC-PYW-24** | I (Windows) | The real uv venv's `Scripts\pythonw.exe` is PE subsystem **3 (console)** and `hook_python(<venv>\python.exe)` resolves to a path with subsystem **2 (GUI)**. Skips when the venv is absent or not Windows. |
| **TC-PYW-25** | U | `pyvenv.cfg` parsing is lenient: CRLF + padded `home   =   <base>` + extra keys unwraps; a missing `home` key and an empty file return the input unchanged without raising. |
| **TC-PYW-26** | U | Fail-safe paths: nonexistent input, `home` without the named exe, `home` without `python*.dll`, and no `pyvenv.cfg` all return the input unchanged and never raise. |
| **TC-PYW-27** | U | `mode="python"` never switches or unwraps (documented opt-out); `mode="pythonw"` resolves the sibling and unwraps a trampoline. |
| **TC-PYW-28** | U | Warning contract: exactly one warning naming the trampoline and the substitute on substitution; no warning when the interpreter is real. |
| **TC-PYW-29** | U | `render_hooks(..., coverage="medium", platform="win32")` renders all four events against the substituted GUI interpreter and none against the venv `Scripts` directory. |
