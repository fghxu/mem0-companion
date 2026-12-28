# User Guide

Mem0 Companion gives your AI coding assistant **long-term memory of your work**. It quietly keeps track of what you built, decided, fixed, and documented across coding sessions, then brings the relevant parts back when you need them — in a new chat, a new day, or a different supported assistant.

This guide is written for everyday users of an already-installed companion. You do not need to know how it is implemented. If you administer the installation, see [DEPLOYMENT_OPERATIONS.md](DEPLOYMENT_OPERATIONS.md) and [CONFIGURATION_REFERENCE.md](CONFIGURATION_REFERENCE.md).

## Table of contents

- [1. What Mem0 Companion is](#1-what-mem0-companion-is)
- [2. What problems it solves](#2-what-problems-it-solves)
- [3. How it differs from conventional chatbot memory](#3-how-it-differs-from-conventional-chatbot-memory)
- [4. How automatic memory collection works](#4-how-automatic-memory-collection-works)
- [5. How to add memories manually](#5-how-to-add-memories-manually)
- [6. How the system automatically identifies useful information](#6-how-the-system-automatically-identifies-useful-information)
- [7. How to recall previously stored information](#7-how-to-recall-previously-stored-information)
- [8. How memory updates and corrections work](#8-how-memory-updates-and-corrections-work)
- [9. How to handle outdated or incorrect memories](#9-how-to-handle-outdated-or-incorrect-memories)
- [10. How to delete memories](#10-how-to-delete-memories)
- [11. Supported interfaces](#11-supported-interfaces)
- [12. Practical usage examples and recommended workflows](#12-practical-usage-examples-and-recommended-workflows)
- [Dream: how your long-term memory tidies itself](#dream-how-your-long-term-memory-tidies-itself)
- [Automatic vs explicit behavior at a glance](#automatic-vs-explicit-behavior-at-a-glance)
- [Privacy, safety, and data control](#privacy-safety-and-data-control)
- [Quick answers and limitations](#quick-answers-and-limitations)
- [Related documents](#related-documents)

## 1. What Mem0 Companion is

Mem0 Companion is a memory layer for AI coding assistants such as **GitHub Copilot in VS Code**, **Copilot CLI**, **Claude Code**, and **Codex**.

It does several things for you:

- **Watches your coding sessions** and learns durable facts, decisions, workflows, fixes, and project knowledge from them.
- **Keeps an archive of your conversations** so your assistant can find an earlier discussion and point you back to the original session.
- **Recalls relevant memories automatically** when you start or continue work, and lets you search memories or conversations on demand.
- **Lets you save important notes explicitly**, including exact commands or snippets that should not be rewritten.
- **Optionally runs Dream**, a maintenance process that consolidates, validates, and tidies your long-term memory.
- **Stays local by default**: memories and conversation archives live on your machine, and the companion disables cloud telemetry.

Think of it as a careful notebook that follows your coding work: it mostly writes itself, but you can also add, edit, search, and remove entries yourself.

## 2. What problems it solves

AI assistants normally remember only the current conversation. That creates repeated problems:

- **Re-explaining context.** Every new chat starts from zero; you explain the repo, conventions, and past decisions again.
- **Losing decisions.** You agreed on an approach three weeks ago, but the reasoning and the conversation are gone.
- **Repeating mistakes.** Known traps, failed attempts, and fixes are forgotten.
- **Disconnected sessions.** Work done in VS Code is invisible to a terminal-based assistant and vice versa.
- **Unverifiable notes.** A generated summary may not tell you which conversation it came from, so you cannot trust or reopen the source.
- **No control over memory.** In many chat tools you cannot easily list, fix, or delete what the assistant remembers.

Mem0 Companion addresses these by capturing memories from real sessions, attaching provenance (where each memory came from), recalling relevant knowledge automatically, and giving you direct control through your assistant.

## 3. How it differs from conventional chatbot memory

| Conventional chatbot memory | Mem0 Companion |
|---|---|
| Usually limited to one chat, one product, or one workspace | Works across VS Code Copilot, Copilot CLI, Claude Code, and Codex (as configured by your administrator) |
| May be a hidden summary you cannot inspect or edit | Memories can be listed, searched, updated, sourced, and deleted through your assistant |
| Often cloud-hosted and opaque | Local-first storage; no telemetry; the local stack is the default, and remote LLM use requires deliberate administrator configuration (with documented egress caveats in [SECURITY.md](SECURITY.md)) |
| Forgets where information came from | Keeps provenance and archived transcripts so memories can be traced back and re-opened |
| No distinction between a rough guess and verified knowledge | Uses confidence labels and Dream verification; synthesized knowledge is marked as unverifiable until checked |
| Captures only what you explicitly ask | Automatically extracts useful knowledge from normal coding sessions, while still supporting explicit "remember this" requests |
| Treats every note equally forever | Can reinforce frequently useful memories, hide duplicates, decay stale items, and archive or quarantine suspect ones |

Important nuance: Mem0 Companion is an assistant memory aid, not an oracle. It can miss something, recall the wrong detail, or contain an outdated note. You always have the source conversation and memory controls to check and correct it.

## 4. How automatic memory collection works

Automatic collection is **on by default after installation**, and requires no action from you during normal work.

### When collection happens

1. You work normally in a supported assistant.
2. The assistant sends lifecycle events (for example: session start, your prompt, a stop/end event) to the companion in the background.
3. When a session stops or ends, the companion:
   - saves and indexes the conversation transcript (so it remains searchable even if memory extraction fails), and
   - schedules or starts memory extraction in the background.
4. Extraction may begin right away or after a short idle delay configured by your administrator (commonly a few minutes). You can keep working; it does not block your editor or terminal.
5. Extracted memories are stored locally and linked back to the session they came from.

Codex can capture some sessions through turn notifications (`notify`), which contain only the user and assistant messages from that turn — this is stored as **message-only** with less context than a full transcript. When a full Codex session transcript is available through hooks, fuller context can be captured; Codex capture is generally less complete than the other hosts.

### What gets captured

The companion looks for durable, reusable information such as:

- decisions and constraints ("we chose X because Y");
- project facts and conventions;
- workflows and runbooks;
- problems and their fixes;
- results and outcomes;
- preferences or profile details you state explicitly.

Short-lived chatter, raw tool noise, and previously injected memory blocks are not meant to become memories. Commands and snippets may be stored more exactly when they are clearly important or explicitly saved.

### What if extraction cannot run?

- Your conversation is still archived and searchable.
- Extraction is retried in the background when the assistant or memory service is available again.
- Explicit manual memories return a retryable error instead of silently disappearing.

### How to tell whether a session was captured

Ask your assistant things like:

- "What do you remember from this session?"
- "List my recent memories."
- "Search my memories for the release checklist we just discussed."

If something important did not get captured, simply add it manually (see the next section). Explicit memories are immediate and reliable; automatic extraction is best-effort.

## 5. How to add memories manually

Manual memory is the right choice for decisions, rules, and snippets that must be remembered exactly, or when you do not want to wait for automatic extraction.

### How to ask

Just tell your assistant to remember something. Examples:

- **Project rule**
  > Remember: this repository uses `main` as the release branch; feature work goes on topic branches.
- **Decision**
  > Add a decision to memory: we chose staged journaling for Dream commits because it supports rollback.
- **Workflow**
  > Save this workflow: run unit tests first, then the install conformance group before merging.
- **Exact snippet (verbatim)**
  > Remember this verbatim PowerShell snippet:
  > ```
  > py -3.11 -m venv .venv
  > .\.venv\Scripts\pip install pytest
  > ```

When you ask, your assistant calls the companion's manual memory tool on your behalf. You do not need to call tools yourself.

### Useful options

| Option | What it does | Example |
|---|---|---|
| Category | Helps organize and search memories | `project_knowledge`, `decisions_and_constraints`, `workflows`, `problems_and_fixes`, `results`, `personal_profile` |
| Verbatim | Keeps exact text without LLM rewriting; ideal for commands, code, and runbooks. A fenced code block up to 4,000 characters defaults to verbatim. | "Remember this verbatim: …" |
| Tags / hashtags | Makes later recall and filtering precise. Up to 20 tags per memory; tags use lower-case letters, digits, dots, dashes, slashes, underscores. Inline `#hashtags` outside code blocks are also captured. | `#deployment #powershell` |
| Workspace | Your assistant passes the current workspace so the memory is linked to the right session and project. | Open the repo and ask from that workspace |

### What you get back

After a successful save, your assistant receives:

- one or more **memory IDs**;
- which **session** the memory was linked to (or a manual dated note session if no session matched);
- whether the content was stored **verbatim**;
- the **tags** applied;
- provenance/reopen information where available.

If the memory service or LLM is temporarily unavailable, you get a retryable error; ask again once your administrator confirms the service is back.

### Best practices for manual memories

- Keep each memory **self-contained**: include the project, decision, and date/version if they matter.
- Prefer **one fact or workflow per memory** rather than a long diary entry.
- Use **verbatim** for exact commands and scripts.
- Add **tags** like `#release`, `#database`, or `#bugfix` so you can filter later.
- **Do not store passwords, API keys, or private keys.** Secret redaction is best-effort, not a guarantee.
- A manual memory is **not** automatically rewritten by later Dream consolidation; it is treated as a trusted, explicit note.

## 6. How the system automatically identifies useful information

Automatic capture is not a transcript copy. The companion uses the configured extraction model plus deterministic safeguards to decide what is worth keeping.

### Signals it looks for

- **User-stated intent**: when you say "remember", "decide", "rule", "always", "never", or "the fix is", that is a strong signal.
- **Durable information**: decisions, constraints, workflows, root causes, fixes, reusable results, and project conventions.
- **Repetition or confirmation**: details that appear in the conversation or are confirmed by later messages.
- **Explicit code or commands**: fenced code and clear runbooks are often preserved more exactly.
- **Project/workspace context**: memories carry the workspace and project so project-specific searches stay relevant.

### Safeguards that improve quality

- **Don't remember the memory itself**: previously injected recall text and memory-tool output are stripped before extraction so the assistant does not loop on its own notes.
- **Secret redaction**: secrets and home paths are scrubbed before extraction where configured.
- **Bounded input**: very large transcripts are batched, and overly large command/output blocks are shortened.
- **Deduplication and reinforcement**: repeated captures do not endlessly duplicate the same fact; frequently reused or recurring memories are reinforced. Duplicate memories may be hidden or merged (merged text may show `(consolidated YYYY-MM-DD)`).
- **Manual/explicit memories are protected**: memories you asked to save are never collapsed by session deduplication or decay.
- **Epistemic labels**: user-asserted and transcript-verified memories are treated as more trustworthy than inferred or unverifiable synthesized notes.

### Why something might not be captured

- The extraction model was unavailable.
- The information was too vague, transient, or conversational (for example "ok, try again").
- Your administrator configured lower hook coverage (fewer lifecycle events are sent).
- The session has not finished flushing yet (there can be an idle delay).
- A Codex capture came from a turn notification (message-only) and lacked the full session context.

If a detail matters, save it explicitly rather than relying on automatic extraction.

## 7. How to recall previously stored information

You get relevant memories in two ways: **automatically** (without asking) and **explicitly** (by asking your assistant).

### Automatic recall

- **At the start of a session or conversation**, after you write a substantive prompt, the companion searches for relevant memories and gives your assistant a compact context block. Very short prompts and acknowledgements such as "ok" or "thanks" are skipped.
- **On later prompts**, your background context is refreshed when:
  - you use a recall-style phrase such as "what did we", "last time", "previous session", "remember when", "from memory", or "search memory";
  - your prompt contains a `#hashtag`; or
  - your administrator enabled mid-session automatic recall and the prompt is long enough and relevant enough.
- **Your memory changes are read-only during recall**: recall does not delete or rewrite memories. It may count that a memory was useful so frequently helpful entries rank higher later.

Automatic recall depends on installation settings, hook coverage, and whether the warm recall service is enabled. If nothing is injected, ask explicitly — explicit search works through the assistant's memory search tool when the MCP server and memory stack are available.

### Explicit recall

Ask in natural language:

- "Search my memories for the Qdrant configuration decision."
- "What do you remember about the installation fix?"
- "Only show memories tagged `#deployment` and `#powershell`."
- "What do you know about the release process in this repository?"
- "Show memories about the bug we fixed last week."
- "Find conversations where we discussed the Dream rollback."

Your assistant translates these into memory or conversation searches and returns the results.

### What search results can include

Each result is a compact memory with useful context:

- the memory text;
- score/confidence indicators where shown;
- tags and category;
- when it was first/last seen and how often it has been reinforced;
- whether it is a normal memory or a Dream-generated artifact;
- where it came from (session, workspace, project, archive) and whether you can reopen the source;
- for Dream artifacts: whether it is a consolidation, synthesis, verified procedure, or correction, and whether it is considered verifiable.

### Search scope and ranking

Your administrator chooses the default search scope:

- **global** (default): all your memories;
- **project/repository** or **directory**: narrower scope for a specific project. If the workspace cannot be identified, search falls back to a broader scope rather than showing nothing.

Results are ranked using relevance, recency, project match, tags, recurrence, decay, and trust labels. Older or unused memories may rank lower but are not necessarily gone. If you get nothing useful, try a more specific query, different wording, tags, or ask explicitly for a workspace/global search.

## 8. How memory updates and corrections work

You can change memories without starting over.

### Updating a memory

1. Find the memory and its ID:
   > "Search my memories for the port configuration decision. Show me the memory ID."
2. Ask for the update:
   > "Update memory `<memory-id>` to say the service now listens on port 3031, not 3030."
3. Optionally replace tags:
   > "Update memory `<memory-id>` and tag it `#networking` and `#current`."
4. The assistant writes the corrected text and keeps the **original source provenance**. A correction does not create a new unrelated session link.

Tags live with the memory record and are also reflected in search results; replacing tags replaces the old tag list, and an empty list clears tags.

### What cannot be edited directly

**Dream artifacts** (consolidated notes, synthesized knowledge, verified procedures, corrections) are **read-only** through normal memory update. This protects traceability: the generated note must remain accountable to its supporting source memories.

To change a Dream artifact:

1. Find its supporting source memories with "Where did memory `<dream-artifact-id>` come from?"
2. Update or delete the source memory that is wrong.
3. Ask your administrator to re-run Dream (in plan mode first if you want to preview changes).
4. Or add an explicit manual correction memory and tag it so it is easy to find.

### What happens after an update

- Updated text is saved under the same memory ID.
- Original provenance is preserved.
- Dream-related derived notes may be marked stale so a future Dream run can refresh or supersede them.
- Search may take a moment to reflect the change if a warm recall cache/bridge is running; explicit searches and later prompts should see it immediately once the update succeeds.

## 9. How to handle outdated or incorrect memories

Do not treat any memory as permanent truth — especially synthesized notes. Use this order of operations:

### 1. Check the source first

Ask:

> "Where did memory `<memory-id>` come from?"

The companion reports the source session, workspace, date, reopen availability, and for Dream artifacts the supporting source memories. If a source conversation can be opened, compare the original discussion with the stored memory.

### 2. Decide whether to update, delete, or supersede

| Situation | Best action |
|---|---|
| A detail changed (port, branch name, version, path) | **Update** the memory with the new fact, and optionally add a dated note such as "as of 2026-12, port is 3031". |
| The memory is wrong or misleading | **Update** it to the correct wording, or **delete** it and save a correct replacement. |
| The decision is obsolete but historically useful | Add a new memory stating the replacement with date/context; mark old one with a tag such as `#superseded` or let Dream detect the temporal change. |
| You are unsure whether a synthesized note is trustworthy | Use `memory_sources`/reopen to verify the sources. Treat "unverifiable" items as hypotheses, not facts. |
| A memory is a duplicate of another | Update the better one and delete the weaker duplicate (or ask your administrator about dedupe settings). |
| A secret was accidentally saved | Delete the memory immediately and rotate the secret; also ask your administrator about local archives and logs. |

### 3. Let Dream verify or quarantine when enabled

If Dream is enabled, a run can:

- verify a memory against the original transcript and label it **transcript-verified**;
- mark a claim **unverifiable** if no reliable evidence is found;
- create a **correction** if the transcript shows a fixable contradiction;
- **quarantine** a contradicted memory that cannot be corrected, which removes it from normal recall while keeping it for review;
- supersede older memories when a newer one clearly replaces them;
- refresh or archive stale synthesized notes.

Dream does not read your mind or guarantee truth. Its value is that it shows its work: you can verify its output through `memory_sources`, source conversations, and its labels.

### 4. Use explicit corrections for high-impact facts

For rules that must be followed (security constraints, release branches, deployment steps), save a clear manual memory with a category such as `decisions_and_constraints` or `workflows` and relevant tags. Explicit manual memories are trusted more than inferred/synthesized knowledge and are protected from automatic decay and dedupe collapse.

## 10. How to delete memories

Memory deletion is supported and permanent from the companion's perspective.

### How to delete

1. Find the memory ID:
   > "Search my memories for the temporary test note and show me its ID."
2. Ask for deletion:
   > "Delete memory `<memory-id>`."
3. The assistant confirms the result.

### What deletion does

- Removes the memory from the memory store (so recall/search no longer returns it).
- Records a **tombstone** so later synchronization or reprocessing cannot bring it back.
- **Archives Dream artifacts that cited it** and marks them as having a deleted source rather than silently leaving them active.
- Updates the orientation/topic summary if one exists.
- Returns a retryable error if cleanup cannot fully complete; retry after the service is healthy.

### What deletion does **not** do

- It does **not** delete the original archived conversation transcript, logs, or backups. If sensitive content exists in a transcript, contact your administrator about archive/data retention.
- It cannot be undone from the assistant. There is no "undelete"; you would have to save a new memory. Restoring from backup is an administrator operation.
- It only affects the configured memory backend/identity. If you use multiple installations or identities, ask your administrator.

### Delete vs update

- **Update** when the memory is mostly right but has a stale detail, wrong wording, or tags that need changing.
- **Delete** when the memory is wrong, redundant, sensitive, or no longer wanted.

## 11. Supported interfaces

Mem0 Companion is not a separate chat app. You use it through the assistant you already use.

### Supported hosts

| Assistant | How memory works for you |
|---|---|
| **VS Code Copilot Chat** | Hooks capture sessions and inject recall automatically; the companion's MCP tools are available to the assistant for explicit memory and conversation actions. Reopen shows chat UI steps (and may show a terminal resume command as a CLI-only option). |
| **Copilot CLI** | Same hooks/data model as VS Code; conversation reopen can provide `copilot --resume <id>`. |
| **Claude Code** | Memory hooks and companion tools are configured by the installer; reopen can provide `claude --resume <id>`. |
| **Codex** | Uses `notify` plus hooks; `notify` captures are message-only (current turn messages), so detail may be lower than full-transcript hosts. Reopen can provide `codex resume <id>`. |

Your administrator chooses which hosts are installed and may run a single memory surface policy that removes the older `mem0-local` server. If a host does not show memory tools, ask your administrator to check the installation.

### What you can do through your assistant

In natural language, ask your assistant to:

- **Search memories**: "search my memories for …", "what do you remember about …"
- **Save memories**: "remember …", "save this workflow …"
- **List recent memories**: "list my recent memories"
- **Update a memory**: "update memory `<id>` to …"
- **Delete a memory**: "delete memory `<id>`"
- **Trace a memory**: "where did memory `<id>` come from?"
- **Search conversations**: "find the conversation where we …"
- **List conversations**: "show my recent conversations about …"
- **Open a conversation**: "open the session where we fixed …" (you get a rendered archive path plus UI/resume instructions where supported)
- **Read Dream wiki pages** (if enabled by your administrator): "list wiki pages", "read wiki page `<slug>`"

Your assistant decides when to call one of these tools based on your request. The tools are strict and do not let the model choose another user's identity or a fabricated reopen path.

### No separate user dashboard

- There is no user-facing web dashboard to manage memories. Everything user-facing happens through your assistant.
- Maintenance commands (install, uninstall, Dream scheduling/apply, identity migration, backups, evaluation) are administrator operations and are documented in [DEPLOYMENT_OPERATIONS.md](DEPLOYMENT_OPERATIONS.md) and [TECHNICAL_GUIDE.md](TECHNICAL_GUIDE.md).

## 12. Practical usage examples and recommended workflows

### Workflow A — Starting work on a project

- Ask: **"What do you remember about this repository?"**
- Ask: **"Search my memories for decisions about the release process."**
- If you find a useful memory and need the original discussion: **"Open the conversation this came from."**

Why: gives your assistant project context without re-reading old chats.

### Workflow B — Recording a decision that must stick

- Say:
  > Remember: we chose staged journaling for Dream commits because it supports rollback. Tag it `#dream` `#decision`.
- Next day ask: **"What did we decide about Dream commits?"**

Why: explicit memory is immediate, trusted, and protected from undo.

### Workflow C — Saving a runbook or code snippet exactly

- Say:
  > Save this verbatim PowerShell snippet as a workflow tagged `#release`:
  > ```
  > .\.venv\Scripts\python.exe -m pytest tests\unit -q
  > .\.venv\Scripts\python.exe scripts\run_conformance.py --group install
  > ```

Why: fenced code up to 4,000 chars is kept exactly (secrets still redacted), avoiding an LLM rewriting your commands.

### Workflow D — Fixing a problem and finding it later

- Work through the bug normally; after the session ends, capture runs automatically.
- Later ask: **"What did we try for the startup error last week?"** or **"Search conversations for 'installer probe'."**

Why: the fix and its context are remembered with the session as evidence.

### Workflow E — Running with low hook coverage or an unavailable model

- If recall does not inject context automatically, ask explicitly: **"Search my memories for …"**
- If the extraction model is unavailable, the archive still exists; use conversation search or save the fact manually.

Why: explicit search and archive search are independent of automatic extraction.

### Workflow F — Correcting an outdated fact

- Find the memory and ask **"Update memory `<id>` to say …"**.
- If it is a Dream artifact, ask **"Where did memory `<id>` come from?"**, update the source memory, then ask your administrator to re-run Dream.
- If you are unsure, delete the incorrect memory and save a dated replacement.

Why: fixes the root rather than fighting generated notes.

### Workflow G — Reviewing your memory before an important task

- Ask **"List my recent memories about this project."**
- Check any synthesized or verified-procedure memory with **"Where did this come from?"** and open at least one source conversation.
- Delete stale notes; update changed facts; tag important ones.
- If Dream is enabled, ask your administrator to run a **plan** so you can review proposed changes before any apply.

Why: high-impact work deserves verified facts, not just plausible-sounding summaries.

## Dream: how your long-term memory tidies itself

Dream is a **major optional feature** of Mem0 Companion. It is the "librarian" that periodically reviews your long-term memory, checks it against evidence, merges related notes, and archives drift — while keeping a record of what it changed.

### What Dream is and why it exists

Automatic capture tends to accumulate many small atomic memories: some are duplicates, some are fragments, some are stale, and some are better understood together. Dream exists to:

- verify memories against the conversations they came from;
- find duplicates, fragments, contradictions, and outdated claims;
- consolidate related memories into clearer notes;
- synthesize patterns across multiple sessions (with clear "unverifiable" labelling until checked);
- extract reusable verified procedures and traps;
- label memories with categories and refresh a compact orientation/index of who you are and what matters in your projects;
- gently decay or archive memories that are stale or derivable from the code/config;
- optionally publish a local wiki of topics.

It is **disabled by default** and defaults to **plan** mode. Your administrator decides whether it runs, when, and whether it applies changes.

### What triggers Dream

Dream is not running every time you type. It runs only when configured and triggered:

- **A scheduled task** set up by your administrator (for example, once a day at a scheduled local time such as 02:30).
- **An idle/volume trigger** after captures: when Dream is enabled and enough new memories have accumulated (default 40), enough time has passed since the last completed run (default 6 hours), and the system is quiet, a background Dream run can be started after a short delay.
- **An explicit administrator command**: your administrator can run Dream manually in **plan** or **apply** mode, inspect runs, roll back, restore, or schedule it.

**There is no ordinary chat tool for running Dream.** As a user, you can ask your administrator to run it or check its status. You control Dream indirectly by updating/deleting source memories and asking your administrator to re-run it.

Dream skips or defers runs when it is disabled, another run is already in progress, the machine is busy/low on memory, or a session just wrote data. A skipped/deferred run is not a failure; it will be considered again later.

### What information Dream processes

Dream reviews your **already stored memory and evidence**, not arbitrary files on your computer:

- active atomic memories that came from automatic capture, manual "remember" notes, or backfill;
- source conversations and archived transcripts for verification when available;
- records of which memories were recalled and used;
- existing Dream artifacts, categories, and the orientation summary;
- optionally the topic wiki when enabled.

It ignores archived, deleted, or in-flight memories where appropriate. It respects your explicit memories: user-asserted notes and verbatim notes are protected from being merged away or decayed without strong safeguards.

### How Dream identifies important information

Dream combines deterministic checks with LLM assistance, then validates the output before anything is committed:

1. **Grouping**: related memories are clustered by similarity/topic and by explicit relationships.
2. **Verification against transcripts**: a fast model checks a memory against transcript evidence and labels it as verified, unverifiable, or contradicted.
3. **Triage**: it looks for duplicate meanings, fragments that belong together, contradictory facts, temporal replacements (newer fact supersedes older), and unresolved conflicts.
4. **Eligibility checks**: consolidation happens only when several memories are related and safe to merge; synthesis requires multiple supporting sources and sessions; procedures require strong evidence (a verified success in a transcript, or an explicit verbatim user-asserted note).
5. **Deterministic guardrails**: duplicate/ownership/citation/grounding checks, protected-memory rules, size/ratio caps, mutation budgets, time/token limits, and conflict handling. LLM output is never allowed to write directly without validation.

Dream also respects "unverifiable" epistemics: if it cannot confirm a synthesized claim from sources, that claim is labelled so you can treat it with appropriate caution.

### How Dream consolidates related memories

For a group of related memories, Dream may:

- **Choose a winner**: mark redundant older/weaker memories as superseded/archived while keeping one clear memory as the survivor.
- **Merge into a consolidation artifact**: write a new consolidated note that describes the shared truth, link it to its supporting source memories, and archive eligible originals so they do not clutter recall.
- **Leave things alone**: if memories are distinct, conflicting, protected (manual/verbatim), or too uncertain, no merge is performed.

Consolidated memory does not erase history: originals are archived or marked superseded, and the lineage is retained so you can trace the artifact back to its sources.

### How Dream handles contradictions and outdated information

Dream's behaviour depends on what the evidence supports:

- **A newer fact replaces an older one (temporal supersession)**: the newer memory can supersede the older one.
- **A correctable contradiction**: Dream can create a **correction** artifact and supersede the contradicted memory.
- **A contradiction that cannot be corrected from the transcript**: the memory can be **quarantined** (archived/hidden from normal recall but kept for review) rather than silently deleted.
- **An unresolved conflict**: it may remain as a flagged open question/edge for review rather than guessing.
- **A stale or code-derivable memory**: decay/archive rules can reduce its ranking or archive it, while `decisions_and_constraints`, `personal_profile`, manual/asserted memories, lineage-cited parents, and recently used memories are protected.
- **A low-confidence finding**: Dream can re-ask the smart model or suppress the finding if it cannot be justified.

**You remain in charge.** If Dream marks a true memory as questionable, verify the sources, update the source memory, and ask your administrator to re-run or restore. If Dream creates an incorrect synthesis, treat it as read-only and correct the source notes (or delete the bad source) rather than trying to edit the artifact directly.

### What Dream produces or updates

| Output | What it is | How you see it |
|---|---|---|
| **Consolidation** | A combined note built from several related memories, with lineage to sources. | Appears in memory search; marked as a Dream artifact (`consolidation`); sources visible via "where did this come from?" |
| **Synthesis** | A higher-level pattern or preference inferred from multiple sources/sessions. Treated as **unverifiable** until you check it. | Search result marked `synthesis`; verify sources before relying on it. |
| **Verified procedure** | A reusable how-to with trigger, steps, traps, and how it was verified. | Search result marked `verified_procedure`; source evidence listed. |
| **Correction** | A Dream-generated corrected statement paired with superseding the original. | Search result marked `correction`; lineage points to the old and new facts. |
| **Categories** | Labels such as `workflows`, `problems_and_fixes`, `decisions_and_constraints`, etc. | Visible in result metadata and filterable in memory search. |
| **Orientation summary** | A short, bounded overview of profile/preferences/active projects injected at the start of conversations. | You may notice your assistant starts with useful context; you can ask what it knows about your profile/projects. |
| **Decay/archive/supersede** | Lower ranking or archival of stale, duplicate, or superseded memories. | Fewer stale results; archived items are hidden from normal recall but kept for lineage/recovery. |
| **Wiki pages** (optional) | Bounded Markdown pages generated from active knowledge, with citations. | Only if your administrator enabled the wiki; your assistant can use the wiki list/read tools. |
| **Run reports/backups** | Journal, backups, run status, rollback metadata. | Your administrator can inspect runs and roll back if needed. |

### How Dream handles your manual corrections

If you correct a source memory (or save a new dated correction/decision), the next Dream run sees the updated source and may:

- refresh a stale artifact;
- supersede or archive an older synthesized note;
- leave the corrected source untouched (especially if it is manual/verbatim/asserted).

Because Dream artifacts are read-only to normal updates, edit the **source**, not the generated note. If you delete a source memory, any Dream artifacts that cited it are archived and marked as having a deleted source, and the orientation summary is updated.

### How to initiate or control Dream

As an ordinary user:

- **You cannot run Dream from chat** in the current implementation; there is no Dream-run tool in the companion MCP server.
- You can ask your administrator to:
  - enable Dream (it is off by default);
  - run it in **plan** mode first to preview proposals without changing memory;
  - run it in **apply** mode to commit validated changes;
  - pause, reschedule, or change its budgets;
  - inspect, roll back, restore a memory, or run garbage collection;
  - enable the optional wiki so you can list/read pages through your assistant.
- You control the inputs by:
  - saving clear manual memories for rules and procedures;
  - updating or deleting source memories that are wrong/outdated;
  - reviewing and correcting stale facts before a Dream run.

### How to verify Dream's results

Use the same user tools as for any memory:

1. **Search the topic**:
   > "What do you remember about our release checklist?"
   Look for results marked as consolidation, synthesis, verified procedure, or correction.
2. **Ask for sources**:
   > "Where did memory `<artifact-id>` come from?"
   For a Dream artifact, you get its supporting source memories instead of a direct session. Follow them with "where did this come from?" until you reach the original sessions.
3. **Check trust labels**: treat `transcript_verified` and `user_asserted` as stronger evidence; treat `unverifiable` as a hypothesis; `quarantined` items are hidden from normal recall and need review.
4. **Open the source conversation** where reopen is available and compare the original wording.
5. **Read the wiki** if enabled:
   > "List wiki pages" / "Read the wiki page for deployment."
6. **Ask your administrator** to inspect the Dream run report/journal if you need to know what changed, what was rejected, or what was rolled back.

### Realistic end-to-end Dream example

**Background:** Sam is a developer working across several sessions on a release tool. Over two weeks the companion automatically captures small memories, and Sam saves a few manual notes:

- "Release installs must use the signed installer task." (manual, tagged `#release`, `decisions_and_constraints`)
- "The stack previously used port 3030 for the local model." (captured)
- "We moved the local model to port 3031 after the conflict with the old service." (captured later)
- "PowerShell 5.1 strips quotes from JSON command-line arguments; write JSON to a temp file." (captured from a debugging session)
- a duplicate pair of notes about clearing the pending directory before migration
- a vague early note: "maybe the release needs a reset" (unverifiable)
- a runbook Sam saved verbatim with a fenced code block (manual, tagged `#release` `#powershell`)

Dream is enabled by Sam's administrator with a nightly schedule. One night, after enough new memories and a quiet period, Dream runs:

1. **Verification**: the port-3031 memory is verified against Sam's transcript; the vague "maybe reset" note has no supporting evidence and is marked `unverifiable`.
2. **Temporal supersession**: the newer port-3031 fact supersedes the older port-3030 note (the old note is not silently erased; it is archived/superseded with lineage).
3. **Duplicate consolidation**: the two pending-directory notes are merged into one clear consolidation memory; the redundant originals are archived and linked to the new note.
4. **Procedure extraction**: the PowerShell JSON quoting fix has transcript evidence showing it worked, so Dream creates a **verified procedure** ("write JSON arguments to a temp file before calling native commands") with traps/steps and citations.
5. **Synthesis (labelled unverifiable)**: across the release notes and process notes, Dream proposes a short "release readiness checklist" synthesis citing the manual release rule, the signed-installer note, and the verified procedure. Because it combines evidence into new guidance, it is marked `unverifiable` — Sam should verify it against the cited sources before treating it as fact.
6. **Protection**: Sam's manual release rule and verbatim runbook are not merged away or decayed; they are treated as trusted explicit notes.
7. **Orientation/decay**: Dream refreshes the short orientation summary so new sessions start with the active release constraints; old unrelated chat details rank lower or archive if stale.

**Sam's next session:**

- Sam asks: **"What's our release procedure?"** The assistant recalls the verified procedure and the trusted manual rule, with references to the synthesized checklist.
- Sam asks: **"Where did that checklist come from?"** The assistant traces it to the supporting memories and sessions. Sam opens the port evidence and confirms the 3031 change.
- Sam notices the synthesized checklist missed a new step. Sam does **not** edit the read-only Dream artifact; instead Sam asks to **save a manual memory** with the new step and tagged `#release`, and also updates the older capture note that is now wrong.
- Sam asks the administrator to run Dream again in plan mode; the next run refreshes or supersedes the stale synthesis while keeping the manual correction protected.

### Dream limitations and potential failure scenarios

- **Off by default:** if your administrator has not enabled Dream, none of this happens; nothing is wrong.
- **Plan vs apply:** in plan mode, Dream only proposes changes; no memories are changed until an apply is run by your administrator.
- **Skipped/deferred runs:** Dream may skip because it is disabled, already running, memory is low, or sessions are active. This is normal; ask your administrator to check status.
- **Budget/time limits:** runs are bounded by time, token, cluster, and mutation limits. A run may stop early or complete **partially** rather than doing everything.
- **Imperfect judgement:** Dream's LLM stages can miss a duplicate, misread a contradiction, or synthesize an inaccurate pattern. That is why synthesized knowledge is labelled and why source lineage exists.
- **Protected memories:** manual/verbatim memories, decisions, personal profile notes, lineage-cited parents, and recently used memories are intentionally hard to archive or decay. Some cleanup you might expect may therefore not happen.
- **Read-only artifacts:** you cannot edit Dream artifacts directly; fix sources or add corrections instead.
- **Deletion cascades:** deleting a source memory archives artifacts that cite it; if you delete an important source, derived knowledge may disappear from normal recall.
- **Quarantine hides memories:** a memory Dream cannot reconcile may be quarantined (hidden from normal recall but retained). If it is actually correct, update/restore it with your administrator's help.
- **Rollback limits:** rolling back a Dream run can be refused or report conflicts if a newer run changed the same memories. Your administrator can inspect and roll back with care.
- **Not all memories are touched:** short, unique, or low-value memories may never be consolidated; that is acceptable.
- **No automatic archive cleanup:** Dream's memory changes are not a substitute for a backup/retention plan; raw conversation archives remain unless your administrator manages them.

## Automatic vs explicit behavior at a glance

| What happens | Automatic? | Explicit user action needed? |
|---|---|---|
| Archive session transcript and index conversations | Yes, after session stop/end (when hooks are installed) | No; retain/backup policy is administrator-managed |
| Extract durable memories from sessions | Yes, when the extraction model is available and flush runs | No; for immediate/important facts, save explicitly |
| Recall on first substantive prompt | Yes, when recall is enabled and relevant memories match | No |
| Recall on trigger phrases/hashtags/selected mid-session conditions | Yes, when enabled | Sometimes: use a trigger phrase, `#hashtag`, or ask to search |
| Save a memory immediately | No | Yes: "Remember …" / "Save this verbatim …" |
| Update a memory or its tags | No | Yes: "Update memory `<id>` …" |
| Delete a memory | No | Yes: "Delete memory `<id>`" |
| Check where a memory came from | No | Yes: "Where did memory `<id>` come from?" |
| Search past conversations / open a session | No | Yes: "Find the conversation …" / "Open the session …" |
| Find duplicates / hide duplicates | Capture-time reinforcement and optional dedupe settings act automatically | Optional: raise dedupe with administrator; manual correction/delete |
| Dream verification, consolidation, synthesis, decay, wiki | Only if enabled by administrator and triggered by schedule/idle/manual | No user action to trigger; ask administrator to run/inspect; verify output with sources |
| Correct or delete outdated source memories | No | Yes: update/delete source, save dated correction, ask admin to re-run Dream |

## Privacy, safety, and data control

- **Local-first:** memories, conversation archives, provenance, and logs stay on your machine in the data directory configured by your administrator (default `%USERPROFILE%\.mem0\vscode-copilot-plugin`).
- **No telemetry; local by default:** the companion disables Mem0 telemetry and expects the stack, Qdrant, embeddings, bridge, and extraction LLM to remain local/loopback. Remote providers require deliberate administrator configuration; non-loopback `base_url` values and Bedrock are gated by cloud-egress settings, but this is not a firewall and some misconfigurations are not blocked (see [SECURITY.md](SECURITY.md) and [IMPLEMENTATION_STATUS.md](IMPLEMENTATION_STATUS.md)).
- **Best-effort secret redaction:** secrets are scrubbed in prompts, stored memory text, selected logs, and UI where implemented, but redaction is pattern-based and is not applied uniformly to raw conversation archives, evidence tool payloads, or every local log file. **Do not store passwords, API keys, tokens, or private keys in chats or memories.** If a secret is accidentally saved, delete the memory and rotate the secret; ask your administrator about transcripts/logs/backups.
- **Raw conversations are archived:** deleting a memory does not erase the original conversation archive. Ask your administrator about retention, backups, and local file permissions.
- **Tool audit is summary-only:** assistant memory tool calls are logged with redacted summaries, not full raw queries; logs may still include session ids, lengths, and timing.
- **No identity spoofing:** the assistant tools do not accept a user ID; your local installation defines the memory identity.
- **Read-only generated knowledge:** Dream artifacts cannot be edited or silently replaced by the assistant; lineage and rollback protect traceability.
- **Backups are administrator-owned:** ask your administrator for backup/restore before major changes, and do not treat Chat/CLI history as a backup.

## Quick answers and limitations

- **Why didn't my assistant recall something?** Recall only injects memories when relevance/trigger criteria are met and recall is enabled for your host. Ask explicitly: "Search my memories for …"
- **Why didn't a session become a memory yet?** Extraction can be delayed until the session ends/idle flush, the model may be unavailable, or nothing durable was recognised. Save important facts explicitly.
- **Can I edit a Dream-generated memory?** No; update its source memory(s) or add a manual correction, then ask your administrator to re-run Dream.
- **Why does update/delete/add sometimes report a retryable error?** The memory service or model is temporarily unavailable. Retry after your administrator confirms the service is healthy.
- **Why does a reopened conversation show no resume command?** The host may not expose programmatic resume, the session may be from an unknown/legacy source or a manual note, or the archive transcript may be missing. The returned archive/render path still lets you read it.
- **Why do some memories disappear from search?** They may be archived/superseded, marked as duplicates, tombstoned (deleted), quarantined by Dream, or outside the search scope. Ask your administrator to inspect if you expected to see one.
- **Can I use several assistants?** Yes; your administrator can install any of VS Code Copilot, Copilot CLI, Claude Code, and Codex. Conversation search can read sibling harness data directories on the same machine, and memory visibility depends on the configured identity and backend.
- **Where do I change settings or scheduling?** Settings, Dream enablement/schedule, and backups are administrator-managed; see [CONFIGURATION_REFERENCE.md](CONFIGURATION_REFERENCE.md) and [DEPLOYMENT_OPERATIONS.md](DEPLOYMENT_OPERATIONS.md).
- **Where do I get help if something is broken?** Ask your administrator with your query, approximate time, host, and any error message; give them [TROUBLESHOOTING.md](TROUBLESHOOTING.md).

## Related documents

- [FAQ.md](FAQ.md)
- [TROUBLESHOOTING.md](TROUBLESHOOTING.md)
- [MEMORY_LIFECYCLE.md](MEMORY_LIFECYCLE.md) (for readers who want the lifecycle detail)
- [DREAM_MECHANISM.md](DREAM_MECHANISM.md) (administrator/technical detail on Dream)
- [CONFIGURATION_REFERENCE.md](CONFIGURATION_REFERENCE.md)
- [DEPLOYMENT_OPERATIONS.md](DEPLOYMENT_OPERATIONS.md)
- [SECURITY.md](SECURITY.md)
- [IMPLEMENTATION_STATUS.md](IMPLEMENTATION_STATUS.md)
- [TECHNICAL_GUIDE.md](TECHNICAL_GUIDE.md)
