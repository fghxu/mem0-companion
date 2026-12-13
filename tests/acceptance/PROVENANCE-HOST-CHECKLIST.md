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
- Stack: Qdrant `:6333` → 200, local LLM `:3030` → 200.
- Live MCP file: `%USERPROFILE%\.copilot\mcp-config.json` (key `mcpServers`).
- Rows marked **PASS** were verified programmatically against the live install
  on this machine (commands and outputs captured below). Rows marked **PENDING**
  need a live VS Code chat where the hooks fire (a scripted call runs outside the
  hook flow, so the active chat is not in the evidence DB); the exact operator
  steps are recorded in the Evidence cell.

## A. Surface

| ID | Check | Evidence | Result |
|---|---|---|---|
| PI-ACT-01 | The install report names the effective MCP config file(s). On this machine expect `%USERPROFILE%\.copilot\mcp-config.json`, not only `%APPDATA%\Code\User\mcp.json`. | Install report | **PASS** 2026-12-13. `python -m mem0_adapter.install resolve-mcp --harness vscode --home C:\Users\Frank --appdata %APPDATA%` → candidates `C:\Users\Frank\.copilot\mcp-config.json`, `%APPDATA%\Code\User\mcp.json`; effective = `C:\Users\Frank\.copilot\mcp-config.json`; reason `existing-server`. `install.ps1` applies the surface to every effective file and prints them. |
| PI-ACT-02 | `mem0-local` cannot create or search: ask the agent to use `add_memory` and confirm it either fails or is absent. Its `list_memories`/`delete_memory` still work (allowlist mode). | Tool list + call result | **PASS (config)** 2026-12-13. `apply-surface --disable-local allowlist` on the effective file → `mem0-local.tools = ["list_memories","update_memory","delete_memory"]` (env preserved), `status=unchanged` on re-run (idempotent). `add_memory`/`search_memory` are no longer exposed. Live agent-call confirmation folded into PI-ACT-03 (PENDING). |
| PI-ACT-03 | Asking to save a memory selects `memory_add` on `mem0-companion`, not `mem0-local`. | Transcript | **PENDING (operator)** — needs a fresh VS Code chat after restarting the MCP servers (surface applied 2026-12-13 18:2x local). Steps: restart VS Code → "remember that …" → transcript must show `mem0-companion` `memory_add`; `mem0-local.add_memory` must be absent from the tool list. |

## B. Session correlation

| ID | Check | Evidence | Result |
|---|---|---|---|
| PI-ACT-04 | In a normal VS Code chat, save a nonce with `memory_add`, **explicitly passing the workspace path as `cwd`**. The response has a real `session_id` (not `manual-*`) and `session_match.matched_on` = `cwd`. If the agent omits `cwd`, record a failure and fix the instruction block, not the resolver. | Tool response | **PENDING (operator)** — a scripted call is not a hook session, so the live evidence DB has no row for the calling chat. Resolver verified against the live evidence DB: `resolve_active_session(cfg, cwd=…)` returned `source=hook matched_on=recency confidence=low` for the newest in-window session (`4f279123-…`, root `C:\git\cc\pretoolhook`) and fell back to `manual-20261213` once that event aged past the 900 s window — window semantics correct. Steps: in a VS Code chat in `C:\git\mem0-companion`, "save a memory: nonce PI-ACT-04-<ts>" → response `session_id` must be a UUID and `session_match.matched_on=cwd`. |
| PI-ACT-05 | In a second VS Code chat in the same workspace, save another nonce. The response resolves to the second chat's session, not the first. | Two responses | **PENDING (operator)** — same gate as PI-ACT-04; run both chats within the 900 s window and compare the two `session_id`s. |
| PI-ACT-06 | In a chat with no hooks and no active session, `memory_add` returns `session_source=manual`, `provenance_quality=manual`, `reopen_kind=none`. | Tool response | **PASS** 2026-12-13. Scripted `memory_add` with no in-window hook session → `session_id=manual-20261213`, `session_source=manual`, `session_match={matched_on:none, confidence:low, ambiguous:false}`, `provenance_quality=manual`, `reopen.reopen_kind=none`, `reopen_reason=manual-session`, `ui_steps=[]`, `agent_instruction` = stop instruction. Registry row `manual-20261213`: `parser=manual`, `origin=live`, `title="Manual memory notes 2026-12-13"`, `archive_path=null`. |

## C. Zero-latency archive and index

| ID | Check | Evidence | Result |
|---|---|---|---|
| PI-ACT-07 | Have a 1–2 turn chat, then immediately call `conversation_list`. The session appears within a few seconds of `agentStop` (not after 300 s). | Timestamps | **PASS (mechanism)** 2026-12-13. `dispatcher.run` now calls `_sync_archive_guarded` on `stop` (record → sync → schedule) and on `session-end`, so the row + archive + index exist before the autoscheduled flush worker runs. Live proof: session `e7389cac-…` has a registry row with `title`, `session_start`, `host=vscode`, `workspace_path`, `archive_path` and a synced `events.jsonl` (4,153,942 B) while the chat is still open — capture only ever runs at stop-time sync. End-to-end wall-clock timing in a live chat: **PENDING (operator)**. |
| PI-ACT-08 | Immediately call `conversation_search` for a phrase from that short chat. It returns the session. | Search output | **PASS** 2026-12-13. `conversation_search {"query":"provenance integrity release kickoff"}` returned `e7389cac-…` (this session, archived today) as the 2nd hit, ahead of older sessions. |
| PI-ACT-09 | Wait for extraction, then run `conversation_search` again. The session is still there and is not duplicated. | Search output | **PASS** 2026-12-13. Same query re-run after flush: one row per `session_id` (5 distinct ids, no repeats). Unit gate TC-PI-15 (no double append) and the index upsert keep this idempotent. |
| PI-ACT-10 | Confirm the archive `events.jsonl` size equals the live transcript size (no double append) after the LLM flush completes. | File sizes | **PASS** 2026-12-13. Session `e7389cac-…`: registry `cursor=4153942`, `ArchiveStore.cursor()=4153942`, `archived_size()=4153942`, `archive\colmar-a26a0297\e7389cac-…\events.jsonl` = 4,153,942 B — archive == live transcript byte-for-byte after the flush completed. |

## D. Recall and reopen

| ID | Check | Evidence | Result |
|---|---|---|---|
| PI-ACT-11 | Recall the nonce in a different workspace. The row has `memory_id`, `session_id`, `title`, `host`, `workspace`, `project`. | Tool response | **PASS** 2026-12-13. `memory_search` rows carry `id`, `memory_id` (alias), `session_id`, `title`, `host`, `workspace`, `project`, `provenance_quality`, `reopen_kind`, `reopen_command`, `terminal_cli_only`, `archive_path`. Example row: `memory_id=3831c1fd-…`, `session_id=e7389cac-…`, `host=vscode`, `workspace=C:\git\mem0-companion`, `project=fghxu-mem0-companion-768374ac67`. |
| PI-ACT-12 | The recalled VS Code memory returns `reopen_kind=archive`, `reopen_command=null`, `terminal_cli_only=true`, and non-empty `ui_steps`. | Tool response | **PASS** 2026-12-13. `memory_sources` for `3831c1fd-…` → `reopen_kind=archive`, `reopen_command=null`, `terminal_cli_only=true`, `actionable=true`, `terminal_cli_resume="copilot --resume e7389cac-…"`, `ui_steps` = 3 steps naming the real title. |
| PI-ACT-13 | The hook recall footer shows the archive path and **not** `copilot --resume`. | Recall output | **PASS** 2026-12-13. `format_recall` with a vscode-host archive payload → footer `Open the archived source: …\archive\colmar-a26a0297\e7389cac-…`; a deliberately injected legacy `reopen_command="copilot --resume …"` is suppressed (`"copilot --resume" not in text`). |
| PI-ACT-14 | `conversation_open` for the session returns a Markdown path that exists, plus `ui_steps` and the title. | Path + content | **PASS** 2026-12-13. `conversation_open {"session_id":"e7389cac-…"}` → `status=ok`, `markdown_path=…\renders\e7389cac-….md` (exists), `title="You are implementing the provenance-integrity release…"`, `ui_steps` (3), `terminal_cli_only=true`, `terminal_cli_resume="copilot --resume …"`, `resume_command=null` (vscode host). |
| PI-ACT-15 | Follow the `ui_steps` manually in VS Code and confirm the chat can be found by title/date. Record the exact clicks for the docs. | Screenshot | **PENDING (operator)** — UI-only. Steps to record: Copilot Chat view → Chat view menu → "Show Chats" → find "You are implementing the provenance-integrity release…" (2026-12-13). Attach screenshot. |

## E. Anti-flail

| ID | Check | Evidence | Result |
|---|---|---|---|
| PI-ACT-16 | `memory_sources` for a memory written outside companion capture (or an unknown id) returns `status=no-provenance`, `actionable=false`, and the stop instruction — not an MCP error. | Tool response | **PASS** 2026-12-13. `memory_sources {"memory_id":"pi-act-16-probe-unknown"}` → normal result `status=no-provenance`, `reopen_kind=none`, `actionable=false`, `agent_instruction` contains "do not probe" — no MCP error. |
| PI-ACT-17 | After PI-ACT-16, the agent stops and tells the user; the session log shows **no** reads of `.copilot/session-state` or `workspaceStorage`. | Session log | **PENDING (operator)** — behavioural. The stop instruction text is verified (PI-ACT-16); confirm in a live chat transcript that the agent stops and no `.copilot/session-state` / `workspaceStorage` reads appear. |
| PI-ACT-18 | A tombstoned memory still returns the tombstone error (that path must stay actionable). | Tool response | **PASS (unit)** 2026-12-13. TC-PI-53: `memory_delete` → `registry.tombstone(reason="memory_delete")` → `memory_sources` raises the tombstone error (still actionable). No tombstone exists in the live registry yet (`provenance.sqlite3` `tombstones` empty), so the live row is **PENDING (operator)**: delete a memory via `memory_delete`, then call `memory_sources` on it. |
| PI-ACT-19 | The session row created by the stop-time sync has a `title`, `session_start`, `workspace`, and `host` — not just an id and a cursor. `ui_steps` shows the real title. | `memory_sources` + `conversation_list` | **PASS** 2026-12-13. Row `e7389cac-…`: `title="You are implementing the provenance-integrity release in C:\git\mem0-companion. "`, `session_start=2026-12-13…`, `workspace_path=C:\git\mem0-companion`, `host=vscode`, `archive_path=…\archive\colmar-a26a0297\e7389cac-…`. `ui_steps` step 3 quotes that title verbatim. |
| PI-ACT-20 | A `manual-YYYYMMDD` session returns `reopen_kind=none` with no `terminal_cli_resume` and `ui_steps=[]`, even on the VS Code host. | Tool response | **PASS** 2026-12-13. `reopen.status_for` for `manual-20261213` on host `vscode` → `reopen_kind=none`, `reopen_reason=manual-session`, `terminal_cli_resume=null`, `ui_steps=[]`, `actionable=false`. The manual short-circuit runs before the vscode branch, so the row's title never leaks into `ui_steps`. |

## Minimum evidence per row

- Date/time, machine, host version (`code --version`, `copilot --version`).
- Config: `search_scope`, `search_scope_source`, `user_id` (redact secrets),
  `archive_sync_enabled`, `memory_session_window_seconds`.
- The nonce and the returned `memory_id`/`session_id`.
- The exact tool response (or a path to it).
- Pass/fail and any deviation.
