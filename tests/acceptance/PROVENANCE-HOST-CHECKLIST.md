# Provenance-integrity host checklist

Manual/gated checks. Run them in the installed hosts after Phase A. Record the
host version, the command, the nonce, the memory id, the session id, and the
evidence path for every row.

## A. Surface

| ID | Check | Evidence | Result |
|---|---|---|---|
| PI-ACT-01 | The install report names the effective MCP config file(s). On this machine expect `%USERPROFILE%\.copilot\mcp-config.json`, not only `%APPDATA%\Code\User\mcp.json`. | Install report | |
| PI-ACT-02 | `mem0-local` cannot create or search: ask the agent to use `add_memory` and confirm it either fails or is absent. Its `list_memories`/`delete_memory` still work (allowlist mode). | Tool list + call result | |
| PI-ACT-03 | Asking to save a memory selects `memory_add` on `mem0-companion`, not `mem0-local`. | Transcript | |

## B. Session correlation

| ID | Check | Evidence | Result |
|---|---|---|---|
| PI-ACT-04 | In a normal VS Code chat, save a nonce with `memory_add`, **explicitly passing the workspace path as `cwd`**. The response has a real `session_id` (not `manual-*`) and `session_match.matched_on` = `cwd`. If the agent omits `cwd`, record a failure and fix the instruction block, not the resolver. | Tool response | |
| PI-ACT-05 | In a second VS Code chat in the same workspace, save another nonce. The response resolves to the second chat's session, not the first. | Two responses | |
| PI-ACT-06 | In a chat with no hooks and no active session, `memory_add` returns `session_source=manual`, `provenance_quality=manual`, `reopen_kind=none`. | Tool response | |

## C. Zero-latency archive and index

| ID | Check | Evidence | Result |
|---|---|---|---|
| PI-ACT-07 | Have a 1–2 turn chat, then immediately call `conversation_list`. The session appears within a few seconds of `agentStop` (not after 300 s). | Timestamps | |
| PI-ACT-08 | Immediately call `conversation_search` for a phrase from that short chat. It returns the session. | Search output | |
| PI-ACT-09 | Wait for extraction, then run `conversation_search` again. The session is still there and is not duplicated. | Search output | |
| PI-ACT-10 | Confirm the archive `events.jsonl` size equals the live transcript size (no double append) after the LLM flush completes. | File sizes | |

## D. Recall and reopen

| ID | Check | Evidence | Result |
|---|---|---|---|
| PI-ACT-11 | Recall the nonce in a different workspace. The row has `memory_id`, `session_id`, `title`, `host`, `workspace`, `project`. | Tool response | |
| PI-ACT-12 | The recalled VS Code memory returns `reopen_kind=archive`, `reopen_command=null`, `terminal_cli_only=true`, and non-empty `ui_steps`. | Tool response | |
| PI-ACT-13 | The hook recall footer shows the archive path and **not** `copilot --resume`. | Recall output | |
| PI-ACT-14 | `conversation_open` for the session returns a Markdown path that exists, plus `ui_steps` and the title. | Path + content | |
| PI-ACT-15 | Follow the `ui_steps` manually in VS Code and confirm the chat can be found by title/date. Record the exact clicks for the docs. | Screenshot | |

## E. Anti-flail

| ID | Check | Evidence | Result |
|---|---|---|---|
| PI-ACT-16 | `memory_sources` for a memory written outside companion capture (or an unknown id) returns `status=no-provenance`, `actionable=false`, and the stop instruction — not an MCP error. | Tool response | |
| PI-ACT-17 | After PI-ACT-16, the agent stops and tells the user; the session log shows **no** reads of `.copilot/session-state` or `workspaceStorage`. | Session log | |
| PI-ACT-18 | A tombstoned memory still returns the tombstone error (that path must stay actionable). | Tool response | |
| PI-ACT-19 | The session row created by the stop-time sync has a `title`, `session_start`, `workspace`, and `host` — not just an id and a cursor. `ui_steps` shows the real title. | `memory_sources` + `conversation_list` | |
| PI-ACT-20 | A `manual-YYYYMMDD` session returns `reopen_kind=none` with no `terminal_cli_resume` and `ui_steps=[]`, even on the VS Code host. | Tool response | |

## Minimum evidence per row

- Date/time, machine, host version (`code --version`, `copilot --version`).
- Config: `search_scope`, `search_scope_source`, `user_id` (redact secrets),
  `archive_sync_enabled`, `memory_session_window_seconds`.
- The nonce and the returned `memory_id`/`session_id`.
- The exact tool response (or a path to it).
- Pass/fail and any deviation.
