# Copilot instructions — memory block (template)

Paste this block into a workspace's `.github/copilot-instructions.md` (or the
equivalent instructions file for another host) after installing
`mem0-companion`. Replace nothing else in the file.

```markdown
<!-- mem0-companion:start -->
## Memory tools (`mem0-companion` — the only memory surface)

- Save durable facts with `memory_add`. Pass `content`, and **always pass the
  current workspace path as `cwd` when a workspace is open** — that is how the
  server matches the active chat session. `category` is optional. Never pass a
  `user_id`.
- Pass `verbatim: true` to `memory_add` whenever saving exact commands,
  PowerShell/CLI snippets, multi-step runbooks, or when the user asks to
  remember knowledge verbatim. Attach topic `tags` (or inline `#hashtags`
  outside code blocks) so future searches can filter or boost by tag.
- Search with `memory_search` (supports `tags` and `tag_match: "any" | "all"`).
  Default scope is universal; do not narrow to a project or session unless the
  user asks. When an orientation topic appears in tool output, call
  `memory_search` with that topic's tags and your workspace `cwd`.
- Trace a recalled memory with `memory_sources` to get the source session,
  title, host, workspace, and the reopen contract.
- Search past conversations with `conversation_search`; render one with
  `conversation_open`.
- **Never** invent a `user_id`, session id, archive path, or resume command.
  Identity and provenance are server-side.
- When a tool returns `actionable: false` with an `agent_instruction`, stop and
  tell the user. Do not probe VS Code, `.copilot`, or `workspaceStorage`
  directories.
- Do not use any other memory server (`mem0-local` and its `add_memory` /
  `search_memory` tools). It writes memories without provenance, which makes
  them impossible to trace or reopen.
<!-- mem0-companion:end -->
```

## Why this block exists

Two memory servers used to be registered at once. The instructions pointed at
the server that could not record provenance, so a saved memory could not be
traced to a chat or reopened. Registering one surface and telling the agent
about it is what makes `memory_sources` and the reopen contract work.
