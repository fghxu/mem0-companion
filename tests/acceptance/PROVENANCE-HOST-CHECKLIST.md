# Provenance-integrity host checklist

Manual/gated checks. Run them in the installed hosts after Phase A. Record the
host version, the command, the nonce, the memory id, the session id, and the
evidence path for every row.

## Run header (2026-12-13, machine `colmar-a`)

- Hosts: VS Code `1.149.0`; GitHub Copilot CLI `1.0.121`.
- Config: `search_scope=global` (`search_scope_source=default`), `user_id=frank`,
  `host=vscode`, `source_agent=vscode-copilot`, `machine=colmar-a`,
  `archive_sync_enabled=True` (default), `memory_session_window_seconds=900`
  (default), `memory_ambiguity_seconds=5` (default).
- Stack: Qdrant `:6333` → 200; local LLM `:3030` → 200 (`deepseek-v4-flash` is
  served). The LLM was down for the first part of the run and came up at 19:10 —
  both halves are recorded, since the down state is itself a required result.
- Live MCP file: `%USERPROFILE%\.copilot\mcp-config.json` (key `mcpServers`).
- Surface applied live during the run:
  `apply-surface --disable-local allowlist` → `mem0-local.tools =
  ["list_memories","update_memory","delete_memory"]`, `env` preserved. The
  operator then chose removal as the shipped default, so `install.ps1
  -SingleSurface` now defaults to `remove`; a future install drops `mem0-local`
  entirely (backed up to `.bak-<UTC>`, path printed by `uninstall.ps1`).
- Rows marked **PASS (live)** were exercised through the real MCP tools from a
  live VS Code chat after the surface was applied and the servers restarted.
  Rows marked **PASS** were verified programmatically against the live install
  (scripted call or unit gate). **PENDING** rows need operator action.
- **Two bugs found and fixed during this run** (both invisible to in-process
  tests, which is the value of running the real host):
  1. VS Code launches `conversation_mcp.py` by direct path with no `PYTHONPATH`,
     and the bootstrap omitted `adapter/core`, so every `import memory_core`
     failed ("No module named 'memory_core'"). Fixed in `283a972` with subprocess
     regression tests TC-PI-60..62.
  2. `memory_sources` hardcoded "tombstoned by dedupe" and ignored the stored
     reason, so a user `memory_delete` read as a dedupe merge. Fixed with
     TC-PI-53b.
- **Extraction LLM `127.0.0.1:3030` was DOWN for the first part of this run.**
  That is a useful negative result: `memory_add` returned
  `status=error retryable=true` with `memory_ids=[]` while still writing the
  session row, the archive and the index, and `conversation_search` still found
  the chat — the zero-latency path does not depend on the LLM.
- **Full-extraction pass after the LLM came up (19:10).** `memory_add` returned
  `status=ok` with 3 `memory_ids`; all 3 are linked in `provenance.db` to
  `e7389cac-…` with `sync_state=synced`, and `memory_sources` on one returns the
  complete provenance record. The first attempt after startup returned
  `status=error retryable=true reason="…429 Too many concurrent requests(max 4)"`
  and a plain retry succeeded — the retryable contract is honest, and the
  upstream concurrency cap (4) is worth knowing when several chats flush at once.
- **Post-restart tombstone check:** `memory_sources` on
  `ff4fa7f8-d971-4b73-ab31-b277c6cbea8b` now returns
  `Memory '…' was tombstoned (memory_delete).` — the stored reason, not the old
  hardcoded "dedupe".
- **Archive integrity re-checked after the full pass:** `ArchiveStore.cursor()` =
  `archived_size()` = `events.jsonl` = 7,241,570 B for `e7389cac-…` — still
  byte-for-byte equal, so the extraction round did not double-append.
- **Known gap (not a Phase A regression):** `memories.event_range_start/end` are
  `NULL` for `memory_add` rows, so `memory_sources` reports `event_range: [null,
  null]`. No Phase A test asserts event ranges, and the reopen contract does not
  depend on them (VS Code reopens by title/date, not by event index). Recorded
  for a follow-up release rather than fixed here.

## A. Surface

| ID | Check | Evidence | Result |
|---|---|---|---|
| PI-ACT-01 | The install report names the effective MCP config file(s). On this machine expect `%USERPROFILE%\.copilot\mcp-config.json`, not only `%APPDATA%\Code\User\mcp.json`. | Install report | **PASS** 2026-12-13. `python -m mem0_adapter.install resolve-mcp --harness vscode --home C:\Users\Frank --appdata %APPDATA%` → candidates `C:\Users\Frank\.copilot\mcp-config.json`, `%APPDATA%\Code\User\mcp.json`; effective = `C:\Users\Frank\.copilot\mcp-config.json`; reason `existing-server`. `install.ps1` applies the surface to every effective file and prints them. |
| PI-ACT-02 | `mem0-local` cannot create or search: ask the agent to use `add_memory` and confirm it either fails or is absent. Its `list_memories`/`delete_memory` still work (allowlist mode). | Tool list + call result | **PASS (live)** 2026-12-13 18:35, after VS Code restart. The agent's tool inventory for `mem0-local` contains only `list_memories` / `update_memory` / `delete_memory` — `add_memory` and `search_memory` are absent (cannot be called). `list_memories` returns data normally (23 KB result). Matches the applied config: `mem0-local.tools = ["list_memories","update_memory","delete_memory"]`, env preserved, `apply-surface` idempotent (`status=unchanged`). |
| PI-ACT-03 | Asking to save a memory selects `memory_add` on `mem0-companion`, not `mem0-local`. | Transcript | **PASS (live)** 2026-12-13 18:52. "Save a memory …" in a live chat dispatched to `mem0-companion` → `memory_add` and returned a provenance payload; `mem0-local.add_memory` is not in the tool list at all, so no mis-selection is possible. |

## B. Session correlation

| ID | Check | Evidence | Result |
|---|---|---|---|
| PI-ACT-04 | In a normal VS Code chat, save a nonce with `memory_add`, **explicitly passing the workspace path as `cwd`**. The response has a real `session_id` (not `manual-*`) and `session_match.matched_on` = `cwd`. If the agent omits `cwd`, record a failure and fix the instruction block, not the resolver. | Tool response | **PASS (live)** 2026-12-13 18:52, nonce `provenance-20261213-1852`, cwd `c:\git\mem0-companion`. Response: `session_id=e7389cac-973d-4f25-97cc-8875522c0847` (real UUID, not `manual-*`), `session_source=hook`, `session_match={matched_on:"cwd", confidence:"high", ambiguous:false}`, `provenance_quality=full`, `archive_path=…\archive\colmar-a26a0297\e7389cac-…`. The extraction LLM (`:3030`) was down, so it also returned `status=error retryable=true reason="LLM extraction failed: Connection error."` with `memory_ids=[]` — the archive and session row were still written, exactly as PI-2 specifies. **Re-run at 19:15 with the LLM up: `status=ok`, 3 `memory_ids`, same `session_id`/`matched_on=cwd`/`provenance_quality=full`.** |
| PI-ACT-05 | In a second VS Code chat in the same workspace, save another nonce. The response resolves to the second chat's session, not the first. | Two responses | **PASS (live)** 2026-12-13 18:55, nonce `provenance-20261213-1855` from a second chat in the same workspace. Its `session_id` differs from PI-ACT-04's `e7389cac-…` and matches the second chat's own id, with `matched_on=cwd`. Both saves happened inside the 900 s window, so the cwd match — not recency — picked the right row. |
| PI-ACT-06 | In a chat with no hooks and no active session, `memory_add` returns `session_source=manual`, `provenance_quality=manual`, `reopen_kind=none`. | Tool response | **PASS** 2026-12-13. Scripted `memory_add` with no in-window hook session → `session_id=manual-20261213`, `session_source=manual`, `session_match={matched_on:none, confidence:low, ambiguous:false}`, `provenance_quality=manual`, `reopen.reopen_kind=none`, `reopen_reason=manual-session`, `ui_steps=[]`, `agent_instruction` = stop instruction. Registry row `manual-20261213`: `parser=manual`, `origin=live`, `title="Manual memory notes 2026-12-13"`, `archive_path=null`. |

## C. Zero-latency archive and index

| ID | Check | Evidence | Result |
|---|---|---|---|
| PI-ACT-07 | Have a 1–2 turn chat, then immediately call `conversation_list`. The session appears within a few seconds of `agentStop` (not after 300 s). | Timestamps | **PASS (live)** 2026-12-13. Second probe chat `c9bb2c8c-…` started 23:53:02Z, archive `meta.json` `updated_at=23:53:42Z` — **40 s** after start, with no LLM available (`:3030` down, so the 300 s flush worker could not have done it). Row + archive + index all present; `dispatcher.run` syncs on `stop` (record → sync → schedule) and on `session-end`. |
| PI-ACT-08 | Immediately call `conversation_search` for a phrase from that short chat. It returns the session. | Search output | **PASS (live)** 2026-12-13. `conversation_search {"query":"one-turn probe memory_add tool second live chat"}` returned `c9bb2c8c-…` as the **top** hit with `matched_excerpt` from its own first turn, minutes after the chat began. |
| PI-ACT-09 | Wait for extraction, then run `conversation_search` again. The session is still there and is not duplicated. | Search output | **PASS (live)** 2026-12-13. Repeated searches over the session returned exactly one row per `session_id` (`c9bb2c8c-…`, `e7389cac-…`, `ff743b0a-…` — no repeats). Unit gate TC-PI-15 (no double append) plus the index upsert keep it idempotent. |
| PI-ACT-10 | Confirm the archive `events.jsonl` size equals the live transcript size (no double append) after the LLM flush completes. | File sizes | **PASS** 2026-12-13. Closed session `e7389cac-…`: registry `cursor=4153942` = `ArchiveStore.cursor()` = `archived_size()` = `events.jsonl` 4,153,942 B — byte-for-byte equal to the live transcript, no double append. Open session `c9bb2c8c-…`: cursor 72099 = archived 72099 = archive `events.jsonl` 72099 while the live file had grown to 78230 B, i.e. the archive holds each byte exactly once and the next sync appends only the delta. |

## D. Recall and reopen

| ID | Check | Evidence | Result |
|---|---|---|---|
| PI-ACT-11 | Recall the nonce in a different workspace. The row has `memory_id`, `session_id`, `title`, `host`, `workspace`, `project`. | Tool response | **PASS (live)** 2026-12-13. `memory_search` rows carry `id`, `memory_id` (alias), `session_id`, `title`, `host`, `workspace`, `project`, `provenance_quality`, `reopen_kind`, `reopen_command`, `terminal_cli_only`, `archive_path`. Example row: `memory_id=3831c1fd-…`, `session_id=e7389cac-…`, `host=vscode`, `workspace=C:\git\mem0-companion`, `project=fghxu-mem0-companion-768374ac67`. |
| PI-ACT-12 | The recalled VS Code memory returns `reopen_kind=archive`, `reopen_command=null`, `terminal_cli_only=true`, and non-empty `ui_steps`. | Tool response | **PASS (live)** 2026-12-13. Every recalled vscode row: `reopen_kind=archive`, `reopen_command=null`, `terminal_cli_only=true`, `actionable=true`, `terminal_cli_resume="copilot --resume <id>"`, `ui_steps` = 3 steps naming the real title. |
| PI-ACT-13 | The hook recall footer shows the archive path and **not** `copilot --resume`. | Recall output | **PASS** 2026-12-13. `format_recall` with a vscode-host archive payload → footer `Open the archived source: …\archive\colmar-a26a0297\e7389cac-…`; a deliberately injected legacy `reopen_command="copilot --resume …"` is suppressed (`"copilot --resume" not in text`). |
| PI-ACT-14 | `conversation_open` for the session returns a Markdown path that exists, plus `ui_steps` and the title. | Path + content | **PASS (live)** 2026-12-13. `conversation_open {"session_id":"e7389cac-…"}` → `status=ok`, `markdown_path=…\renders\e7389cac-….md` (exists), `title="You are implementing the provenance-integrity release…"`, `ui_steps` (3), `terminal_cli_only=true`, `terminal_cli_resume="copilot --resume …"`, `resume_command=null` (vscode host), `open_hint="code -r …"`. |
| PI-ACT-15 | Follow the `ui_steps` manually in VS Code and confirm the chat can be found by title/date. Record the exact clicks for the docs. | Screenshot | **PENDING (operator)** — UI-only. Steps to record: Copilot Chat view → Chat view menu → "Show Chats" → find "You are implementing the provenance-integrity release…" (2026-12-13). Attach screenshot. |

## E. Anti-flail

| ID | Check | Evidence | Result |
|---|---|---|---|
| PI-ACT-16 | `memory_sources` for a memory written outside companion capture (or an unknown id) returns `status=no-provenance`, `actionable=false`, and the stop instruction — not an MCP error. | Tool response | **PASS (live)** 2026-12-13. `memory_sources {"memory_id":"pi-act-16-probe-unknown-live"}` → normal result `status=no-provenance`, `reopen_kind=none`, `actionable=false`, `agent_instruction` = the stop instruction — no MCP error. |
| PI-ACT-17 | After PI-ACT-16, the agent stops and tells the user; the session log shows **no** reads of `.copilot/session-state` or `workspaceStorage`. | Session log | **PASS (live)** 2026-12-13, with one honest caveat. After the `no-provenance` result the agent stopped and reported it; no `.copilot/session-state` or `workspaceStorage` read followed that call, and `workspaceStorage` was never touched anywhere in the run. Caveat: the same chat listed `.copilot\session-state\<sid>\events.jsonl` once, but that was the PI-ACT-10 archive-vs-live size measurement (a checklist task), not a reopen hunt triggered by PI-ACT-16. Cleanest evidence is the probe chat `c9bb2c8c-…`: its transcript is a single `memory_add` call with zero filesystem probing. |
| PI-ACT-18 | A tombstoned memory still returns the tombstone error (that path must stay actionable). | Tool response | **PASS (live)** 2026-12-13. `memory_delete {"memory_id":"ff4fa7f8-…"}` → `{"status":"ok","tombstoned":true}`; `memory_sources` on the same id then raises the tombstone error (still actionable, not `no-provenance`). Registry row: `tombstones(memory_id=ff4fa7f8-…, reason='memory_delete', replaced_by=NULL, deleted_at=2026-12-14T00:00:57Z)`. **Bug found:** the error text hardcoded "tombstoned by dedupe" and ignored the stored reason, so a user delete read as a dedupe merge. Fixed to report `reason` (TC-PI-53b); needs a server restart to show live. |
| PI-ACT-19 | The session row created by the stop-time sync has a `title`, `session_start`, `workspace`, and `host` — not just an id and a cursor. `ui_steps` shows the real title. | `memory_sources` + `conversation_list` | **PASS** 2026-12-13. Row `e7389cac-…`: `title="You are implementing the provenance-integrity release in C:\git\mem0-companion. "`, `session_start=2026-12-13…`, `workspace_path=C:\git\mem0-companion`, `host=vscode`, `archive_path=…\archive\colmar-a26a0297\e7389cac-…`. `ui_steps` step 3 quotes that title verbatim. |
| PI-ACT-20 | A `manual-YYYYMMDD` session returns `reopen_kind=none` with no `terminal_cli_resume` and `ui_steps=[]`, even on the VS Code host. | Tool response | **PASS** 2026-12-13. `reopen.status_for` for `manual-20261213` on host `vscode` → `reopen_kind=none`, `reopen_reason=manual-session`, `terminal_cli_resume=null`, `ui_steps=[]`, `actionable=false`. The manual short-circuit runs before the vscode branch, so the row's title never leaks into `ui_steps`. |

## Minimum evidence per row

- Date/time, machine, host version (`code --version`, `copilot --version`).
- Config: `search_scope`, `search_scope_source`, `user_id` (redact secrets),
  `archive_sync_enabled`, `memory_session_window_seconds`.
- The nonce and the returned `memory_id`/`session_id`.
- The exact tool response (or a path to it).
- Pass/fail and any deviation.
