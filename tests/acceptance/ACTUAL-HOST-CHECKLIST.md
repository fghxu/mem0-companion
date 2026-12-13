# Actual-host acceptance checklist

These are manual/gated checks. They run in the installed hosts, not with fake
hook payloads. Record the host version, command, nonce, memory ID, session ID,
and evidence path for every row.

## Phase 0 — Copilot scope fix

Hosts: VS Code Copilot Chat and Copilot CLI.

| ID | Check | Evidence | Result |
|---|---|---|---|
| TC-ACT-01 | Save a unique nonce fact from a **folderless chat** (no workspace). | Nonce, memory ID | |
| TC-ACT-02 | Open a different workspace; first-prompt recall returns the nonce and the exact source memory/session ID. | Recall output | |
| TC-ACT-03 | Open a later session; trigger recall returns the nonce again with the same exact source memory/session ID. | Recall output | |
| TC-ACT-05 | Repeat the other direction: save in workspace B, recall in the folderless chat. | Nonce, recall output | |
| TC-ACT-06 | An explicit `search_scope=repo` or `dir` config still narrows; the global default does not. | Config, recall output | |
| TC-ACT-07 | Both recall paths expose the exact source memory/session ID; no reopen fields are required in Phase 0. | Recall output | |

Do **not** gate Phase 0 on TC-ACT-04. Reopen evidence is Phase 1.

## Phase 1 — Reopen evidence

| ID | Check | Evidence | Result |
|---|---|---|---|
| TC-ACT-04 | `memory_sources` gives the session id and either a verified resume command for the recorded host/session, an existing archive path, or an explicit cannot-reopen reason. | `memory_sources` output | |
| TC-REOPEN-06 | If a stored archive path is missing on disk, the tool says cannot reopen; it does not fabricate a path. | Negative fixture | |

## Phase 3/4 — Other harnesses

| ID | Check | Evidence | Result |
|---|---|---|---|
| TC-HAR-09 | Claude Code → VS Code and VS Code → Claude Code actual-host round-trip. | Nonce, recall output, archive path | |
| TC-HAR-10 | Codex → VS Code and VS Code → Codex actual-host round-trip; null `transcript_path` is surfaced as `message-only`. | Nonce, recall output, provenance quality | |

## Minimum evidence per row

- Date/time and machine.
- Host name and version (`code --version`, `copilot --version`, `claude --version`, `codex --version`).
- Config values: `search_scope`, `search_scope_source`, `user_id` (redact secrets).
- Nonce fact and memory ID.
- Session ID and whether it came from first-prompt or later-trigger recall.
- The exact recall output (or a path to it).
- For reopen: the command/archive path offered, or the reason it was not.
- Pass/fail and any deviation.
