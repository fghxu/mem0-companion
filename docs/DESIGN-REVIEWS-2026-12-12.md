# Design reviews — 2026-12-12

This is the durable transcript of the two Universal Memory design reviews.
The source images (`20261212_224638.jpg` and `20261212_233209.jpg`) are local
working-tree artifacts; the text below is the review record that the design
documents link to.

## Review 1 — 2026-12-12 22:46

I reviewed the published design, spec, and source code at GitHub commit
`06e5c3d`. The local modified checkout was not used as evidence.

The design gets the main decision right: **a workspace can help rank and
explain memories, but it shouldn't determine which memories are eligible for
recall.** The published local search code already does this with `mine`: it
keeps the configured user filter and omits the workspace filter. The Copilot
fix can make this the default without rewriting anyone's memories or replacing
an intentional `repo` or `dir` setting.

**Don't make the migration a prerequisite for that fix.** The proposed
migration can adopt records without confirming ownership, changes config
before verifying the data, and cannot restore an originally absent `user_id`
exactly. If switching to a fixed identity is still useful, migrate only
approved records, back up before any writes, verify exact IDs, prove rollback
on a copy, and change config last.

**Carry the source harness into the capture worker.** The design sets the
harness on the hook's config, but the published worker code loads config
independently. Save the harness, parser, and transcript reference with the
queued job so retries keep the right source. The native Codex hooks expose a
nullable `transcript_path`, not the `transcript_messages` array in the
proposal. Prefer that path and define what gets saved when it is absent.

**Treat recall and reopening as separate promises.** Moving a memory into the
shared pool doesn't give it an archive or a provenance registry entry. Use the
recorded source harness, not the harness doing the recall. Offer an archive or
resume command only when it can be verified; otherwise say the source can't be
reopened.

**Ship the Copilot scope change first.** Before claiming cross-harness support,
test in the actual installed hosts: automatically save a unique fact from a
folderless chat, retrieve that exact memory through both first-prompt and
later-trigger recall in another host, and reopen its source. Repeat in the
other direction. List which hosts support automatic capture, MCP recall, or
backfill only; those aren't interchangeable.

## Review 2 — 2026-12-12 23:32

I reviewed revision 2 of the design, spec, and the six companion doc updates at
`a720b51`. Code references are from that GitHub revision, not the modified
local checkout.

**Start the Phase 0 Copilot fix with two clarifications. Don't hand off the
entire design as implementation-ready.** Revision 2 correctly makes migration
optional, keeps capture context with queued work, prefers Codex's transcript
path, and requires real-host acceptance.

1. **Change the default, not explicit narrowing.** Use the existing `mine`
   behavior for `global`. Keep `repo`/`dir` on their current project/directory
   filters: the new `app_id` match can match another repo with the same
   owner/name on a different Git host. Reject invalid identities rather than
   falling back to `default`. Keep ambiguous old `repo` configs unchanged
   unless the operator opts in.
2. **Make the Phase 0 gate runnable on its own.** The Phase 0 acceptance
   criteria require reopen status introduced in Phase 1, and the Phase 0
   runbook advertises `-UpgradeScope` while the implementation map puts
   installer work in Phase 5. For Phase 0, verify the exact source
   memory/session ID in both recall paths and document the manual config edit
   unless the flag ships now. Move the new reopen checks to Phase 1.

Before later phases:

- **Hooks and reopening:** Keep the existing `--harness vscode-copilot` flag
  valid. The reopen helper must check that the specific session or archive is
  available, not just that its host is supported or a path is stored.
- **MCP:** The search example reads `meta` from tool arguments rather than
  request params. Use the client workspace, not the server's working
  directory, for explicit narrowing. Redact returned text as the current hook
  does.
- **Optional migration:** The classifier must take Qdrant's point ID from the
  record, not its payload. Roll back only points actually changed and restore
  previous field values, including any existing `migrated_from`.

Two doc fixes: the spec header still calls migration required, and the
review/response links point to files absent from the published commit.
