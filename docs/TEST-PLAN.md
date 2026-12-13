# Mem0 VS Code Copilot Adapter — TDD Test Plan

Companion to [SPEC.md](./SPEC.md) and [DESIGN.md](./DESIGN.md). **202 test cases** across 23 categories.
Types: `unit` · `integration` (real Qdrant/LLM/SQLite via the local stack) · `smoke` (end-to-end via fake hook payloads) · `fault` · `perf` · `eval` · `install` · `security`.

> **2026-12-12 — Universal-memory update (revision 3 after reviews).** The
> authoritative new cases are **TC-UNI-01…14, TC-CTX-01…05, TC-REOPEN-01…06,
> TC-MIG-01…14, TC-HAR-01…11, TC-ACT-01…07, TC-MCP-08…13** in
> [UNIVERSAL-MEMORY-SPEC.md](./UNIVERSAL-MEMORY-SPEC.md) §11. `TC-SWP-08` remains
> valid as an explicit `scope=repo` narrowing test; **TC-UNI-06 supersedes it as
> the default-scope test**. The identity rule now means the configured
> `user_id` in Phase 0 (the optional Phase 2 target is `default`); tests still
> use scratch identities so they never write to the real identity.
>
> **2026-12-13 — Phase 5 addendum (harness install/backfill).** New cases:
> **TC-BKF-11…15** (§18) cover `backfill --source claude|codex` discovery, import
> provenance, and CLI choices. Harness-aware install/uninstall is covered by
> `tests/unit/test_install_harnesses.py` (Claude settings-block merge/removal,
> Codex notify/MCP TOML policy incl. foreign-notify refusal, `harness-targets`,
> data-dir routing, duplicate-engine detection, scope-upgrade policy) plus the
> dispatcher `notify` action and `--plugin-data-dir` tests
> (`tests/unit/test_dispatcher.py::test_dis_15/16/17`). The real-script driver
> gates (TC-INS-06/07/09) now lint the `-Harness`/`-HooksFile`/`-UpgradeScope`
> parameters and run `install.ps1 -WhatIf` end to end.
>
> **2026-12-13 — Provenance-integrity family.** The current gate is
> **TC-PI-01…54** (including TC-PI-10B/21B/41B) in
> [PROVENANCE-INTEGRITY-SPEC.md](./PROVENANCE-INTEGRITY-SPEC.md) §7 plus the
> manual checklist [tests/acceptance/PROVENANCE-HOST-CHECKLIST.md](../tests/acceptance/PROVENANCE-HOST-CHECKLIST.md).
> TC-PI supersedes the reopen expectations in TC-REOPEN-01/10 (a VS Code host no
> longer yields `reopen_command=copilot --resume`) and the "no provenance raises"
> behavior in TC-MCP-07/F7.
>
> **2026-12-12 revision 3 (review).** The Phase 0 gate is scope-only:
> **TC-UNI-01…14** plus **TC-ACT-01/02/03/05/06/07**. **TC-ACT-04** (reopen
> evidence) is a Phase 1 gate. `repo`/`dir` narrow by `project_id` only;
> `app_id`/`agent_id` are provenance, not narrowing keys. An empty/wildcard
> identity is an error, never a `default` fallback. The existing
> `--harness vscode-copilot` flag remains valid. `memory_search` reads `_meta`
> from request params, uses the client workspace (never the server cwd), and
> redacts returned text. Migration classifies by the scroll record's point ID
> and restores a pre-existing `migrated_from` on rollback.

## TDD workflow rules (binding for the implementing agent)

1. **Red before green:** write the failing test first; the commit that makes it green contains the implementation. No test is written after its implementation.
2. **Never pollute real data:** all integration/eval tests write to a **scratch scope** (`user_id=smoke-test-<run>` or a throwaway Qdrant collection on port 6333 named `mem0_test_<run>`) and delete it in teardown. The real `frank` collection is read-only in tests (except read-only assertions).
3. **Fixtures:** synthetic transcripts/payloads live in `tests/fixtures/` (hand-built minimal samples derived from the *shapes* verified in SPEC §5; anonymized). Real-session smoke tests that need ground truth use the 33-session corpus **read-only** via the backfill `--dry-run` parser path.
4. **No network:** tests never reach non-loopback hosts; TC-NET-* actively enforce this.
5. **Identity rule (the "alex" lesson):** any test involving model-driven writes asserts the user scope is the canonical `default` identity (or a scratch identity in tests), never a name inferred from conversation content.

---

## 1. Config — TC-CFG-*

| ID | Test | Type | Behavior & expected |
|---|---|---|---|
| TC-CFG-01 | Defaults | unit | Empty config dir → every knob at SPEC §6 default (medium, dedupe 0, warm_bridge false, top_k 5, …) |
| TC-CFG-02 | File overrides defaults | unit | `config.json` sets `top_k: 9` → accessor returns 9; unset keys keep defaults |
| TC-CFG-03 | Env overrides file | unit | `PLUGIN_OPTION_TOP_K=7` + file `top_k: 9` → 7; `MEM0_USER_ID` beats file `user_id` |
| TC-CFG-04 | Enum validation | unit | `hook_coverage: "MAXIMUM"` → load raises `ConfigError` naming the valid set (fail loud, not silent default) |
| TC-CFG-05 | dedupe range | unit | `dedupe: -1` / `101` / `"high"` → `ConfigError`; `0` and `100` accepted |
| TC-CFG-06 | Path normalization | unit | Relative `mem0_install` resolves against config dir; `python_exe` defaults into the venv; missing venv → warning + `sys.executable` fallback |
| TC-CFG-07 | Corrupt JSON | unit | `config.json = "{oops"` → defaults loaded, warning logged, hook process exits 0 (never crash) |
| TC-CFG-08 | Unknown keys preserved | unit | `{"future_k": 1}` → warning, key survives serialization round-trip |
| TC-CFG-09 | Machine id creation | unit | First registry open creates one `machines` row; second open reuses it; `config.machine_id` override wins |
| TC-CFG-10 | trigger phrases | unit | Default phrase list compiles to one word-boundary regex; custom list replaces it; empty list disables matching |

## 2. Vendoring & patch — TC-VEN-*

| ID | Test | Type | Behavior & expected |
|---|---|---|---|
| TC-VEN-01 | Sync produces core | integration | `sync_core.py` copies all 6 upstream `.py` + writes `_harness_id.py` (`HARNESS_ID="vscode-copilot"`) |
| TC-VEN-02 | Patch block appended once | unit | `memory_core.py` contains exactly one `BEGIN LOCAL-SWAP PATCH` marker; re-run sync → still one |
| TC-VEN-03 | Patched bindings visible | unit | `import memory_core; memory_core.api_key() == "local-stack"`; `memory_core.search_memories.__module__` starts `mem0_adapter` |
| TC-VEN-04 | Consumers bind patched names | unit | `import hook_runner` **after** `memory_core` → `hook_runner.search_memories is memory_core.search_memories` (patched) |

> **Note 2026-12-08 (step 2 implementation):** upstream `hook_runner` does **not** import
> `flush_session` — it imports `checkpoint_session`, which calls `flush_session` through
> `memory_core`'s module globals. So the flush path is patched via global lookup, not a consumer
> binding. TC-VEN-04 asserts both halves: `hook_runner.search_memories`/`api_key` identity, and
> `memory_core.checkpoint_session.__globals__["flush_session"] is memory_core.flush_session`.
| TC-VEN-05 | Worker process patched too | integration | Run `python adapter/core/flush_worker.py <handoff>` standalone → log shows local path, no URL fetch |
| TC-VEN-06 | Drift check | integration | Mutate a vendored file → `sync_core.py --check` exits non-zero with the differing file listed |
| TC-VEN-07 | Upstream-drift guard | unit | Delete `flush_session` from a fixture copy of memory_core → import raises `LocalSwapError` |
| TC-VEN-08 | Telemetry neutered | unit | `telemetry.is_enabled()` is `False` even with `MEM0_TELEMETRY` unset/`true`; `record()` writes no spool file |

## 3. No-cloud audits — TC-NET-*

| ID | Test | Type | Behavior & expected |
|---|---|---|---|
| TC-NET-01 | Static URL scan | security | Regex all string URLs in `adapter/**/*.py`: hosts ⊆ {127.0.0.1, localhost}; literal `api.mem0.ai` absent outside comments |
| TC-NET-02 | Real key ignored | unit | Env `MEM0_API_KEY=m0-xyz` → `_local_api_key()` still returns sentinel; warning logged |
| TC-NET-03 | Blocked-network round-trip | fault | Full capture+recall with outbound sockets blocked (loopback allowed) → both succeed; zero connection attempts outside loopback (socket audit hook) |
| TC-NET-04 | Telemetry makes no calls | fault | Drain telemetry spool with socket audit → no bytes leave loopback |
| TC-NET-05 | mcp servers stay local | security | `conversation_mcp` + vendored `mcp_server` import graph contains no http client to non-loopback |

## 4. Dispatcher — TC-DIS-*

| ID | Test | Type | Behavior & expected |
|---|---|---|---|
| TC-DIS-01 | Copilot dialect routing | unit | stdin `{"hook_event_name":"agentStop","session_id":"…","last_assistant_message":"hi"}` + arg `stop` → handoff file written, exit 0, ≤100 ms |
| TC-DIS-02 | Local dialect routing | unit | PascalCase `{"hook_event_name":"Stop","stop_hook_active":true,…}` routes to same internal action |
| TC-DIS-03 | First-prompt recall emits context | integration | First `user-prompt` with ≥ 20-char prompt, store has matching scratch memory → stdout JSON contains `additionalContext` with memory text + short session id + footer resume hint |
| TC-DIS-04 | Short prompt no-op | unit | 5-char prompt → no search, no output, ≤150 ms (no fastembed import; assert via import log) |
| TC-DIS-05 | Later prompt no-op | integration | Second user-prompt without trigger phrase → no search call (assert store.operation count unchanged) |
| TC-DIS-06 | Trigger phrase fires search | integration | Prompt "recall what we decided about the retry policy" → search called with prompt as query; results injected |
| TC-DIS-07 | Unmatched phrase no-op | unit | "please refactor this module" → no search |
| TC-DIS-08 | Context budget | integration | 20 matching memories, `max_context_chars=4000` → output ≤ 4000 chars, highest-ranked memories kept |
| TC-DIS-09 | Empty results silent | integration | No matches → stdout empty, exit 0 |
| TC-DIS-10 | Exception containment | unit | Force `recall` to raise → dispatcher logs to `plugin-errors.log`, exits 0 |
| TC-DIS-11 | session-start records only | integration | `session-start` → evidence row; no search, no output |
| TC-DIS-12 | Payload logging redacted | unit | Payload containing `api_key=sk-…` → `hooks.jsonl` log line contains `[REDACTED]` |

## 5. Transcript reader — TC-TRA-*

| ID | Test | Type | Behavior & expected |
|---|---|---|---|
| TC-TRA-01 | Incremental read | unit | 3-line fixture, offset 0 → 3 events, `new_offset` = file size; offset=file size → 0 events |
| TC-TRA-02 | Partial trailing line deferred | unit | Fixture ends mid-line (no `\n`) → that line not returned; `new_offset` at last `\n` |
| TC-TRA-03 | Malformed line skipped | unit | 1 bad JSON line among 5 → 4 events, `lines_skipped=1`, no exception |
| TC-TRA-04 | UTF-8 errors tolerated | unit | Invalid UTF-8 bytes → replacement chars, no crash |
| TC-TRA-05 | session.start extraction | unit | `sessionId`, `context.cwd`, `selectedModel`, `startTime`, `producer` mapped to ParsedSession fields |
| TC-TRA-06 | host best-effort | unit | `producer=vscode-copilot-migration` → `host="vscode"`; `copilot-agent` → `"unknown"` |
| TC-TRA-07 | Suspect threshold | unit | 6/10 lines malformed → session `status="suspect"` (flag surfaced, parse continues) |
| TC-TRA-08 | Large file cursor | integration | 6 MB real-shaped fixture: read at offset 5 MB → only tail events parsed, wall < 1 s |
| TC-TRA-09 | Empty file | unit | 0 events, offset 0, no error |
| TC-TRA-10 | Append-then-read | unit | Write 2 lines, read; append 2 more, re-read from offset → exactly the 2 new events |

## 6. Parsers — TC-PAR-*

| ID | Test | Type | Behavior & expected |
|---|---|---|---|
| TC-PAR-01 | Registry lookup | unit | `get_parser("copilot-events")` and `"local-chatsessions"` resolve; unknown → `KeyError` |
| TC-PAR-02 | Event mapping table | unit | Fixture with all consumed types → parser emits typed records for user/assistant/tool-pair/task_complete/compaction |
| TC-PAR-03 | tool pairing by toolCallId | unit | `tool.execution_start` + matching `execution_complete` pair into one tool record (args, success, result, fileEdits) |
| TC-PAR-04 | Orphan tool complete | unit | `execution_complete` without start → still emitted (args unknown), flagged |
| TC-PAR-05 | Compaction checkpoint copy | integration | `session.compaction_complete` with `checkpointPath` → checkpoint file copied to archive, registry updated |
| TC-PAR-06 | chatsessions id/workspace | unit | Fixture `abc.jsonl` + `workspace.json` folder URI → `session_id=None` (exempt), workspace resolved |
| TC-PAR-07 | chatsessions missing workspace.json | unit | Hash dir without workspace.json → workspace `None`, session still processed |
| TC-PAR-08 | chatsessions flexible record shape | unit | Both per-line objects and `{"records": [...]}` shapes parse (VERIFY against 2 real files; fixture updated from reality on day 1) |
| TC-PAR-09 | parser_version stamped | unit | Every registry row records `parser="copilot-events"`, `parser_version="1"` |
| TC-PAR-10 | Backfill parser used only for backfill | unit | Live capture with `local-chatsessions` parser id → rejected (parser/source mismatch guard) |
| TC-PAR-11 | subagent events annotated | unit | `subagent.started/completed` → evidence annotation, excluded from messages by default |
| TC-PAR-12 | V1 vs V2 schema tolerance | unit | Fixture with extra unknown fields → parsed, unknown fields ignored (forward tolerance) |

## 7. Normalizer — TC-NRM-*

| ID | Test | Type | Behavior & expected |
|---|---|---|---|
| TC-NRM-01 | Role mapping | unit | user.message → `{"role":"user"}`; assistant.message → assistant; task_complete → assistant "Turn summary: …" |
| TC-NRM-02 | Tool args bounded | unit | 10 KB args → truncated to `MAX_COMMAND_CHARS` (2000) + truncation marker |
| TC-NRM-03 | Tool result bounded | unit | 10 KB result → 2500-char bound + marker |
| TC-NRM-04 | Tool pair attached to owning message | unit | toolCallId matching a toolRequests entry → rendered inside that assistant message |
| TC-NRM-05 | Standalone tool message | unit | Orphan tool pair → own assistant message `[tool name] args → result` |
| TC-NRM-06 | reasoning excluded by default | unit | `exclude.reasoning_text=false` default keeps reasoning out of messages anyway unless enabled; enabling includes it (test both flags) |
| TC-NRM-07 | tool_results excluded flag | unit | `exclude.tool_results=true` → result bodies replaced by `<success>`/`<error: msg>` markers |
| TC-NRM-08 | Injected-span stripping | unit | Message containing a 60-char verbatim recalled line → replaced by `[mem0-recall elided]` |
| TC-NRM-09 | Span matching tolerant to whitespace | unit | Recalled line with different indentation/newlines still stripped (normalized compare) |
| TC-NRM-10 | Episode chunking at turn boundaries | unit | 100 turns → N batches, each ≤ 24000 est. tokens; no user/assistant text dropped across boundaries |

## 8. Archive — TC-ARC-*

| ID | Test | Type | Behavior & expected |
|---|---|---|---|
| TC-ARC-01 | Layout | integration | Archive at `<data>\archive\<machine>\<sid>\events.jsonl` + `meta.json` after first capture |
| TC-ARC-02 | Byte-identical append | integration | Archived bytes equal live file's `[0, new_offset)` prefix (sha256 compare) |
| TC-ARC-03 | Incremental no-rewrite | integration | Second capture appends only new bytes; archived prefix hash unchanged |
| TC-ARC-04 | meta fields | unit | meta.json contains session ids, origin, parser, content_hash, cursor, bytes, updated_at |
| TC-ARC-05 | Checkpoint copy | integration | Compaction run → `checkpoints\cp-<n>.json` exists in archive |
| TC-ARC-06 | finalize + gzip | unit | `archive.compress=true` + finalize → `events.jsonl.gz`, meta `finalized=true`, plain file removed |
| TC-ARC-07 | Retention | unit | `retention_days=1` + old finalized session → GC removes it; `null` keeps forever |
| TC-ARC-08 | Disk failure tolerated | fault | Read-only archive dir → capture still writes memories, error logged, status `error` (archive queued for retry) |
| TC-ARC-09 | Restore path | smoke | Archive copy of a real session → `copilot sessions import --dry-run` accepts it (VERIFY V7) |

## 9. Provenance registry — TC-PRV-*

| ID | Test | Type | Behavior & expected |
|---|---|---|---|
| TC-PRV-01 | DDL idempotent | unit | Open twice → schema exists once (WAL mode, no lock error) |
| TC-PRV-02 | Composite key | unit | Same `session_id` under two machines → two rows, both queryable |
| TC-PRV-03 | Session upsert preserves cursor | unit | Re-upsert session meta → cursor/bytes unchanged unless advanced |
| TC-PRV-04 | Memory link + range | unit | `link_memory` records mem0 id, event range, text hash; re-link same id updates not duplicates |
| TC-PRV-05 | memories_for_session | unit | Returns all linked ids + ranges for a session (drives memory_sources) |
| TC-PRV-06 | session_for_memory | unit | Returns provenance block incl. archive path + session_start |
| TC-PRV-07 | pending/failed sync states | unit | State machine transitions recorded in sync_log; `pending_sync()` returns them |
| TC-PRV-08 | Tombstone | unit | Tombstone row keeps full last-known record JSON; queries exclude tombstoned ids |
| TC-PRV-09 | Reconciliation | integration | Delete a memory in Qdrant directly → `status --reconcile` flags `sync_state=failed` and re-adds from archived content |
| TC-PRV-10 | Concurrent writers | integration | Two processes upsert different sessions simultaneously → both succeed (busy_timeout) |

## 10. Local swap — TC-SWP-*

| ID | Test | Type | Behavior & expected |
|---|---|---|---|
| TC-SWP-01 | flush delegates to capture | integration | `local_flush_session(store, payload, "session-end")` → capture called with session id; result dict has `semantic-succeeded` + memory_count |
| TC-SWP-02 | nothing-to-flush | integration | Unchanged transcript → `{"status":"nothing-to-flush"}`; no add() call (assert LLM call count 0) |
| TC-SWP-03 | Store bookkeeping preserved | integration | After local flush: `flush_record(packet_id)["status"]` set; `operation` row written (upstream orchestration intact) |
| TC-SWP-04 | Retry semantics | integration | LLM endpoint down → `error` status; flush requeued; bring endpoint up; next flush succeeds; **memory_count unchanged by retries** (idempotency) |
| TC-SWP-05 | Real key ignored | unit | See TC-NET-02 from the swap side: sentinel returned, warning logged |
| TC-SWP-06 | search returns shape | integration | `local_search_memories` → `MemorySearchResult` with memories list containing id/memory/score/metadata |
| TC-SWP-07 | search filters user scope | integration | Scratch scope A and B have same fact text → search with cfg.user_id=A returns only A's record |
| TC-SWP-08 | repo scope narrows by project | integration | Two projects' facts, scope `repo`, cwd in project X → only X's memories (+ unprojected personal facts) |
| TC-SWP-09 | run_id filter | integration | Memories from two sessions; `run_id=s1` → only s1's |
| TC-SWP-10 | category is a documented no-op | integration | `category="workflows"` → valid name accepted, result empty (v1 gap; assertion documents the contract) |

## 11. Capture pipeline — TC-CAP-*

| ID | Test | Type | Behavior & expected |
|---|---|---|---|
| TC-CAP-01 | Round-trip | smoke | Fake `stop` payload → worker → archive + `add()` in scratch scope + registry row; `memory.search` finds fact with provenance metadata |
| TC-CAP-02 | Metadata on every record | integration | `add` results → each Qdrant record payload contains all §11.2 fields (spot-check `session_id`, `origin`, `machine`, `parser_version`) |
| TC-CAP-03 | run_id param = session id | integration | Qdrant payload `run_id` equals session UUID |
| TC-CAP-04 | Identity keys stripped by mem0 | integration | Pass `user_id` only via param; assert payload has no `agent_id` (single-lane, ADR-009) |
| TC-CAP-05 | Incremental capture | integration | Two turns, capture, two more turns, capture → second add() batch contains only new turns; registry cursor advanced; **replay second capture → zero new memories** (cursor + md5) |
| TC-CAP-06 | Compaction capture | integration | Fire `pre-compact` after compaction event → checkpoint copied; new post-compaction turns captured; pre-compaction turns not re-captured |
| TC-CAP-07 | LLM concurrency | integration | 10 batches → at most 1 concurrent LLM call (worker serial); backfill driver cap 3 |
| TC-CAP-08 | Enqueue latency | perf | `stop` handler returns ≤ 100 ms with stack healthy |
| TC-CAP-09 | Worker survives host exit | smoke | Enqueue, kill parent immediately → detached worker completes (registry row appears) |
| TC-CAP-10 | Stale handoff recovery | fault | Fake `.running` handoff older than 300 s → recovered exactly once |
| TC-CAP-11 | Bounded retries | fault | Endpoint down for 5 attempts → flush marked failed permanently (7-day expiry honored); no infinite loop |
| TC-CAP-12 | Scratch-scope cleanup | integration | Teardown deletes every smoke-test memory/collection; real frank scope row count unchanged before/after suite |

## 12. Recall — TC-REC-*

| ID | Test | Type | Behavior & expected |
|---|---|---|---|
| TC-REC-01 | Cold path parity with memory().search | integration | Fixture corpus: cold-path top-5 vs `Memory.search` top-5 overlap ≥ 4/5 (cosine ≥ 0.99 on scores) |
| TC-REC-02 | Cold path never imports mem0 | unit | Import audit during recall run: `sys.modules` has no `mem0` (only fastembed/qdrant REST) |
| TC-REC-03 | Project boost ranking | unit | Two equal-score memories, one matching current `project_id` → project one ranked first |
| TC-REC-04 | Recency on session_start | unit | Memory with old `session_start` vs recent → recent wins at equal score; backfilled 2024 memory never outranks yesterday's (ADR-011) |
| TC-REC-05 | created_at not used | unit | Memory with old `created_at` but recent `session_start` still ranks recent |
| TC-REC-06 | Same-session dedup in results | unit | 3 hits from one session → 1 line (best), others fill from next sessions |
| TC-REC-07 | Injected suppression | integration | Memory injected this session → not returned again this session (unseen logic) |
| TC-REC-08 | Output contract | unit | Context string: each memory line has `[session <8-hex> · <date> · project <id>]`; footer has one full UUID + `copilot --resume` |
| TC-REC-09 | Budget enforcement | unit | 20 memories → output ≤ max_context_chars, top-ranked retained |
| TC-REC-10 | Threshold floor | unit | Scores < 0.1 dropped |
| TC-REC-11 | Timeout degrade | fault | Qdrant slow (sleep socket) > timeout → empty result, exit 0, latency ≤ timeout+200 ms |
| TC-REC-12 | Local dialect injection form | unit | Local-harness payload → `hookSpecificOutput.additionalContext` form emitted instead of top-level (VERIFY V2/V9; skip-marked if unsupported) |

## 13. Bridge — TC-BRG-*

| ID | Test | Type | Behavior & expected |
|---|---|---|---|
| TC-BRG-01 | health + search endpoints | integration | Spawn bridge → `/health` 200 JSON; `/search` returns ranked memories (same shape as cold path) |
| TC-BRG-02 | Single instance | integration | Second spawn attempt → exits, existing instance keeps serving (lock file honored) |
| TC-BRG-03 | Stale lock reclaim | fault | Lock with dead pid older 60 s → new bridge takes over |
| TC-BRG-04 | Lazy spawn from dispatcher | integration | Bridge down + `warm_bridge=true` → dispatcher spawns it; first call succeeds (or documented fallback) |
| TC-BRG-05 | Cold fallback | fault | Bridge spawn fails → dispatcher falls back to cold path when `bridge_fallback=true` |
| TC-BRG-06 | Idle shutdown | perf | No requests for `idle_minutes` → process exits, lock released |
| TC-BRG-07 | Loopback only | security | Server binds 127.0.0.1 exactly (socket inspect) |
| TC-BRG-08 | Bridge recall latency | perf | Warm `/search` ≤ 500 ms p95 on fixture corpus |

## 14. On-demand recall — TC-OND-*

| ID | Test | Type | Behavior & expected |
|---|---|---|---|
| TC-OND-01 | Phrase regex boundaries | unit | "recall", "Research Memory on X", "what did we decide" match; "recalled" (no boundary) does not unless listed; "will recall" matches (word boundary) |
| TC-OND-02 | Custom phrase list | unit | Config list replaces defaults |
| TC-OND-03 | MCP tool reachable | smoke | Via MCP client: `mem0-local` `search_memory` returns scratch memory with provenance in output text |
| TC-OND-04 | Prompt file installed | install | `~\AppData\Roaming\Code\User\prompts\recall.prompt.md` exists after install, references `$ARGUMENTS` |
| TC-OND-05 | Trigger only on non-first prompts | unit | First prompt (≥20 chars) uses first-prompt search; trigger phrase on first prompt does not double-search |
| TC-OND-06 | Trigger output uses same contract | integration | Triggered search output includes session ids + resume hint |

## 15. Conversation MCP — TC-MCP-*

| ID | Test | Type | Behavior & expected |
|---|---|---|---|
| TC-MCP-01 | conversation_search | integration | Scratch archive + FTS index → query hits session with excerpt + session_id + archive_path |
| TC-MCP-02 | conversation_search filters | unit | `project`, `date_from/to` filters narrow correctly |
| TC-MCP-03 | conversation_open guaranteed | integration | Archived session → returns `markdown_path` + resume_command; file renders (viewer) |
| TC-MCP-04 | conversation_open Local-harness | integration | Local-harness session → `resume_command=null`, markdown path still returned (exempt rule) |
| TC-MCP-05 | conversation_open missing session | unit | Unknown id → error payload naming the archive as source of truth (never a fake path) |
| TC-MCP-06 | memory_sources | integration | memory id → sessions + event ranges + sync state |
| TC-MCP-07 | Server-side identity | security | Tools accept no user_id on write-path; reads default to machine user (mirror mem0-local rule) |
| TC-MCP-08 | FTS index incremental | integration | New session captured → searchable without full rebuild |

## 16. Viewer — TC-VIW-*

| ID | Test | Type | Behavior & expected |
|---|---|---|---|
| TC-VIW-01 | Render structure | unit | Header (id, workspace, dates, model) + turn table + per-turn blocks in output Markdown |
| TC-VIW-02 | Tool rendering bounded | unit | Tool args/result truncated in render; `[tool name]` lines present |
| TC-VIW-03 | Reasoning hidden default | unit | reasoningText excluded unless flag |
| TC-VIW-04 | Render from archive only | integration | Live transcript deleted; archive copy renders fully (guaranteed path) |
| TC-VIW-05 | Resume hint emitted | unit | Output block includes `copilot --resume <full-id>` for copilot-harness sessions |

## 17. Dedupe knob — TC-DDP-*

| ID | Test | Type | Behavior & expected |
|---|---|---|---|
| TC-DDP-01 | Echo loop end-to-end (all modes) | eval | Inject memory A → feed transcript whose assistant restates A → re-run capture → count of A-records **stays 1** (dup_rate reported in every mode) |
| TC-DDP-02 | Band 0: no post-pass | unit | `dedupe=0` → no scan calls, no dup_marks rows |
| TC-DDP-03 | Band 40: marks only | integration | Near-dup (cosine ≥ threshold) → `dup_marks` row; **Qdrant record still exists**; recall ranking excludes marked |
| TC-DDP-04 | Threshold interpolation | unit | `thr(40)=0.97`, `thr(79)≈0.90`, `thr(80)→0.90`, `thr(100)=0.85` |
| TC-DDP-05 | Band 80: merge+tombstone | integration | Pair merged: survivor text updated, loser deleted, tombstone row with `replaced_by`; provenance union (both event ranges attached to survivor) |
| TC-DDP-06 | Never delete below 80 | fault | `dedupe=79` + exact duplicates → records all present; only marks |
| TC-DDP-07 | Scan scope widening | unit | `dedupe≥90` → filters drop project restriction (user-wide) |
| TC-DDP-08 | Dup-rate metric | unit | `sync_log` row per flush with dup_rate; `status` surfaces it |
| TC-DDP-09 | Distinct facts not merged | integration | Same-entity different-fact pair ("has dog Max" vs "camping trip with Max") → both kept (prompt's distinct-memory rule) |

## 18. Backfill — TC-BKF-*

| ID | Test | Type | Behavior & expected |
|---|---|---|---|
| TC-BKF-01 | Discovery sessions | integration | `--source sessions` lists the machine's session-state dirs (fixture count) |
| TC-BKF-02 | Discovery chatsessions | integration | `--source chatsessions` lists workspaceStorage chatSessions incl. non-workspace store |
| TC-BKF-03 | Chronological order | unit | Processing order sorted by `session_start` ascending |
| TC-BKF-04 | Idempotent resume | integration | Run twice over same corpus → second run: 0 adds, all sessions "already processed" |
| TC-BKF-05 | origin=backfill metadata | integration | Every backfilled record has `origin=backfill` + machine id of the source |
| TC-BKF-06 | Recency ranking preserved | integration | Backfilled 2024 memory ranks below recent live memory (session_start ranking) |
| TC-BKF-07 | Checkpoint/resume mid-run | fault | Kill driver after K sessions → rerun resumes at K+1, no reprocessing |
| TC-BKF-08 | Failure isolation | fault | One corrupt session → skipped + recorded; run completes others |
| TC-BKF-09 | Bundle import | integration | Fixture bundle w/ manifest.json → sessions imported under bundle's machine_id, composite keys distinct |
| TC-BKF-10 | --dry-run | smoke | Lists sessions, adds nothing (LLM call count 0) |
| TC-BKF-11 | Discovery claude | unit | `--source claude` lists `~/.claude/projects/<slug>/*.jsonl` (fixture root), parser `claude-code-jsonl`, start peeked |
| TC-BKF-12 | Discovery codex | unit | `--source codex` lists `~/.codex/sessions/YYYY/MM/DD/rollout-*.jsonl`, parser `codex-jsonl`, session id peeked from first line |
| TC-BKF-13 | Claude import provenance | unit | Registry row: `host=claude-code`, `source_agent=claude-code`, `origin=backfill` |
| TC-BKF-14 | Codex import provenance | unit | Registry row: `host=codex`, `source_agent=codex`, `origin=backfill` |
| TC-BKF-15 | CLI source choices | unit | `--source` accepts `claude`/`codex`, rejects unknown values |

## 19. Fault drills — TC-FLT-*

| ID | Test | Type | Behavior & expected |
|---|---|---|---|
| TC-FLT-01 | Qdrant down, recall | fault | Hook exits 0 in ≤ timeout; no additionalContext; error logged once |
| TC-FLT-02 | Qdrant down, capture | fault | Flush queued; endpoint restored → next flush succeeds; archive rows still written during outage |
| TC-FLT-03 | LLM down, capture | fault | Same queue semantics; no partial memory rows in registry |
| TC-FLT-04 | Worker kill mid-flush | fault | `.running` recovery; exactly-once memory write (count stable) |
| TC-FLT-05 | Malformed transcript | fault | >50% bad lines → session `suspect`, good lines still captured, diagnostic row |
| TC-FLT-06 | Registry locked | fault | WAL busy → capture waits busy_timeout, succeeds; no data loss |
| TC-FLT-07 | Config corrupt at hook time | fault | Defaults used; hook exits 0 |
| TC-FLT-08 | Both stack endpoints down | fault | Full session: chat unaffected; pending queue drains on recovery; sync_log tells the story |

## 20. Performance — TC-PER-*

| ID | Test | Type | Behavior & expected |
|---|---|---|---|
| TC-PER-01 | First-prompt cold recall | perf | p95 ≤ 1.5 s (fixture corpus, warm FS cache) — measured, reported |
| TC-PER-02 | No-op prompt path | perf | p95 ≤ 150 ms, zero heavy imports |
| TC-PER-03 | Capture enqueue | perf | p95 ≤ 100 ms |
| TC-PER-04 | Bridge recall | perf | p95 ≤ 500 ms (TC-BRG-08 repeated) |
| TC-PER-05 | Backfill throughput | perf | Report sessions/hour + LLM calls/session on a 20-session sample (baseline recorded, no hard gate) |

## 21. Install/uninstall — TC-INS-*

| ID | Test | Type | Behavior & expected |
|---|---|---|---|
| TC-INS-01 | Install idempotent | install | Second run overwrites only its own artifacts; hooks file regenerated identically; MCP entry not duplicated |
| TC-INS-02 | Pre-flight failure abort | install | Qdrant down → install exits non-zero before writing anything |
| TC-INS-03 | Hooks file both dialects | install | Rendered JSON contains all 8 entries (medium), absolute quoted paths, timeouts 6/6/3/3 |
| TC-INS-04 | Uninstall surgical | install | Removes hooks file (marker match), MCP entry, bridge task; leaves data dir + mem0-local untouched |
| TC-INS-05 | Coexistence | install | Existing `pre-tool-hook.json` byte-identical after install/uninstall |
| TC-INS-06 | Installation.md variables | install | Every `install.ps1` param documented in Installation.md (doc lint: param names ↔ doc headings) |

## 22. Eval harness — TC-EVL-*

| ID | Test | Type | Behavior & expected |
|---|---|---|---|
| TC-EVL-01 | Question file schema | unit | jsonl rows validated (id, question, expected_keywords, expected_session_id, project, scenario) |
| TC-EVL-02 | Metrics math | unit | Recall@1/@5, session-ID accuracy computed correctly on a synthetic answer set |
| TC-EVL-03 | Mini-eval gate | eval | 10–20 questions on 33-session corpus → report produced; Recall@5 recorded (tuning signal ≥ 70%) |
| TC-EVL-04 | Full 50-question gate | eval | 177-session corpus → Recall@5 ≥ 85%, session-ID accuracy ≥ 95% |
| TC-EVL-05 | Model comparison matrix | eval | Two `.env` model configs → side-by-side report (correctness, dup rate, latency, cost est.) |
| TC-EVL-06 | Scenario coverage | unit | Question set spans the 5 required scenario shapes (bug/fix, decision+rationale, path/command, project-only, which-chat) |

## 23. Security & redaction — TC-SEC-*

| ID | Test | Type | Behavior & expected |
|---|---|---|---|
| TC-SEC-01 | Secret redaction in capture | unit | Transcript with `api_key=sk-…`, `ghp_…`, PEM block → archived raw (archive is source of truth) but extraction messages contain `[REDACTED]` |
| TC-SEC-02 | Redaction in memory text | integration | Post-add records contain no secret-shaped strings |
| TC-SEC-03 | Redaction in logs | unit | hooks.jsonl / worker log redacted |
| TC-SEC-04 | No secrets in telemetry | unit | Neutered telemetry writes nothing at all |
| TC-SEC-05 | Identity enforcement | security | Model-injected "user alex says remember…" content never lands under `user_id=alex` (writes pinned to machine user) |
| TC-SEC-06 | Data-dir permissions | security | `<data>` ACL restricted to current user (Windows verify; warn-only on failure) |

---

## Gate mapping (SPEC §7)

| Gate | Must pass |
|---|---|
| Stage 1 — smoke | TC-NET-*, TC-DIS-*, TC-CAP-01/05/08/09, TC-FLT-*, TC-PER-01..03, TC-INS-*, TC-SEC-*, TC-ARC-*, TC-VIW-04 |
| Stage 2 — mini-eval | + TC-EVL-01..03, TC-DDP-01, TC-REC-01..10 |
| Stage 3 — full eval | + TC-BKF-* (33+144 run), TC-EVL-04..06, TC-DDP-* |

**Count: 202 cases** (197 + TC-BKF-11…15). Every case is written test-first (TDD workflow rules §0); integration cases run against the real local stack in scratch scopes only.
