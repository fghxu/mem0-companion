# Mem0 VS Code Copilot Adapter — Requirements Specification

| | |
|---|---|
| **Status** | Approved — 12/12 interview decisions settled (2026-12-07/08) |
| **Owner** | Frank (single user, local-only) |
| **Implementation repo** | `C:\git\mem0-companion` (all product code) |
| **Upstream fork** | `C:\git\github\mem0-oss` — `fghxu/mem0`, branch `main` (vendoring source; tracked files never modified) |
| **Companion docs** | [DESIGN.md](./DESIGN.md) · [TEST-PLAN.md](./TEST-PLAN.md) · [Installation.md](./Installation.md) |
| **Source inputs** | Interview (this doc §10) · `D:\downloads\agent_memory_system_requirements.md` · live machine verification (§5) · mem0 monorepo inspection (the fork `C:\git\github\mem0-oss`, `fghxu/mem0`) |

> **2026-12-12 — Universal-memory supersede note (revision 3 after reviews).** The
> user has replaced the original project-scoped read policy with universal
> recall: **Phase 0 changes scope only** — default `global`, configured
> `user_id`, no payload rewrite, no `config.json` `user_id` rewrite. Project and
> workspace become ranking + provenance. Identity unification to `"default"` is
> an **optional Phase 2**, not a prerequisite. The authoritative requirements and
> design are [UNIVERSAL-MEMORY-SPEC.md](./UNIVERSAL-MEMORY-SPEC.md),
> [UNIVERSAL-MEMORY-DESIGN.md](./UNIVERSAL-MEMORY-DESIGN.md), and the
> [review response](./UNIVERSAL-MEMORY-REVIEW-RESPONSE.md). The scoping clauses of
> **§3.2, §6 (`user_id` / `search_scope`), ADR-009, and §8.1 (Codex/Claude Code
> are now in scope)** are superseded. The rest of this document remains valid
> historical context.

---

## 1. Purpose & scope

Build a **VS Code / GitHub Copilot adapter for Mem0 OSS**: automatic memory capture from Copilot agent sessions, automatic recall at session start, full **provenance** (the chat session ID is stored with every fact and surfaced in recall output so the original chat can be reopened), transcript archiving, and a backfill program for existing history.

The adapter targets the **Copilot agent harness** — the same engine and session store used by both VS Code's Copilot session target and the GitHub Copilot CLI (verified: §5.3). Switching between VS Code and the CLI requires **no adapter change**.

**In scope (phase 1):**
1. Hook wiring (4 lifecycle events, both harness dialects) → dispatcher.
2. Transcript-based capture from `~\.copilot\session-state\<uuid>\events.jsonl`.
3. Incremental transcript archive (source of truth).
4. Memory extraction via the local Mem0 stack with provenance metadata.
5. Automatic recall injection at first prompt + on-demand recall (MCP + trigger phrases).
6. Provenance registry (authoritative memory↔session map).
7. Conversation viewer + conversation/memory MCP tools.
8. **Backfill program** for this PC's existing sessions (33 Copilot-harness + 144 Local-harness) — required to provide eval data (ADR-012).
9. Warm-bridge alternative recall path (both cold and bridge implemented, knob-selected).
10. Installer (`install.ps1` + agent-readable `Installation.md`), uninstaller, smoke/eval harness.

**Out of scope (see §8):** company-PC bulk import (phase 2 proper), the "dreaming" consolidation project, Local-harness *live* capture (its storage is parsed for backfill only), Claude/Codex session-target dialects.

---

## 2. Glossary

| Term | Meaning |
|---|---|
| **Copilot harness** | The agent engine shared by VS Code's Copilot session target, the Copilot CLI, and the Copilot app. One hook format, one session store (`~\.copilot\`). |
| **Local harness** | VS Code's legacy built-in agent harness. Different event names (PascalCase), different storage (`workspaceStorage\*\chatSessions\*.jsonl`). Phase-2 live target; phase-1 backfill source. |
| **Session store** | `~\.copilot\session-store.db` (SQLite index) + `~\.copilot\session-state\<uuid>\events.jsonl` (raw transcript). |
| **Transcript** | The append-only `events.jsonl` written by the Copilot harness for every session. |
| **Vendored core** | The upstream `integrations/agent-plugin-core/python/` files copied into our repo and patched for local-only operation (see DESIGN §4). |
| **Provenance** | The set of fields tying a memory back to its source conversation: agent, host, session ID, machine, workspace/project, dates, event range, archive path. |
| **Origin** | `live` (captured by a hook while the session ran) vs `backfill` (imported from history). |
| **Data dir** | `~\.mem0\vscode-copilot-plugin\` — config, provenance.db, archive, evidence store, spool, logs. |
| **The stack** | The local Mem0 install at `C:\git\ad-hoc\mem0-install`: mem0ai 2.2.1 + standalone Qdrant (`127.0.0.1:6333`) + fastembed hybrid (dense 384-d + BM25) + SQLite history + local LLM endpoint (`127.0.0.1:3030/v1`). |

---

## 3. Core behavioral requirements

### 3.1 Automatic capture (no manual "save")
- At `agentStop` (turn end) and `preCompact`, the adapter **enqueues** a capture job and returns within ~100 ms; a detached background worker performs all heavy work.
- Capture content = the transcript (events.jsonl) since the last processed cursor — user messages, assistant messages, tool calls with arguments and results, per-turn summaries, compaction checkpoints. Hooks signal *when*, never *what* (ADR-005).
- Incremental: a byte-offset cursor per session; unchanged content is never reprocessed; Mem0's md5 hash dedup is the second safety net.
- The worker survives VS Code/CLI exit; interrupted work is recovered (stale-handoff recovery, bounded retries).

### 3.2 Automatic recall (no manual "search")

> **2026-12-12 — superseded.** "Project-scoped first" is replaced by **global
> recall by default**; project identity only boosts ranking. See
> [UNIVERSAL-MEMORY-SPEC.md](./UNIVERSAL-MEMORY-SPEC.md) §3–§4.

- On the **first prompt** of a session (≥ 20 chars), the adapter queries the local Mem0 (project-scoped first) and injects up to `top_k` memories as `additionalContext` into the model prompt — once per session, plus later prompts only when they match the on-demand trigger phrases.
- Recall output **must surface the session ID** of each memory's source conversation and a `copilot --resume <id>` hint.
- If the stack is unavailable, recall degrades silently and never blocks the chat.

### 3.3 Provenance & reopen
Every memory record carries (Q2/ADR-002, Q9/ADR-009):

| Field | Value |
|---|---|
| `source_agent` | `copilot-harness` (live) / `local-harness` (backfilled Local-harness sessions) |
| `host` | `vscode` / `copilot-cli` / `unknown` (best-effort) |
| `session_id` | the Copilot session UUID (Local-harness sessions: `null` — exempt by decision) |
| `run_id` (API param) | = `session_id` where available |
| `workspace_path` / `project_id` / `repo_root` / `git_remote` / `branch` / `git_sha` | project identity (metadata lane) |
| `session_start` | original conversation start timestamp (ISO) |
| `origin` | `live` / `backfill` |
| `machine` | origin machine id (composite registry key component) |
| `capture_version` / `parser_version` | pipeline identity |

The **provenance registry** (`provenance.db`) is the authoritative map (memory_id ↔ session, event ranges, archive paths, sync state, tombstones). The guaranteed reopen path is the **transcript viewer** (archive → Markdown); best-effort paths are `copilot --resume <id>` and the VS Code chat history. Never claim an unverified VS Code deep link.

### 3.4 Transcript archive (source of truth)
- The full original transcript is preserved independently of extraction — incremental append-copy per flush, compaction checkpoint files at compaction, content hash + registry record, optional gzip on finalization.
- Archive cost measured: 33 transcripts ≈ 49.5 MB (avg 1.5 MB) — negligible.
- Rationale: VS Code/CLI sessions can be lost (observed by the user); phase-2 imports exist only as archive copies; `copilot sessions import` can restore an archived transcript.

### 3.5 Backfill
- A batch, resumable, checkpointed driver processes this PC's **33 Copilot-harness + 144 Local-harness** sessions (the eval corpus), then (phase 2) the company-PC bundle.
- Chronological processing; idempotent by composite key `(machine, session_id)` + content hash.
- Backfilled memories: `origin=backfill`, recency ranked on `session_start` metadata (OSS `add()` rejects the `timestamp` param — verified), never on `created_at`.

### 3.6 Degradation & safety
- Qdrant/LLM down during recall: silent degrade, zero chat impact.
- Qdrant/LLM down during capture: queue + bounded retries + reconciliation; archive and registry keep working.
- Secret redaction (vendored core patterns) on all extracted content.
- **Hard no-cloud constraint** (ADR-009 addendum): the vendored core is *patched to remove* all Mem0-platform code; telemetry is hard-neutered; enforced by static + runtime network audits.

---

## 4. Hard constraints

1. **No cloud access, ever.** No `api.mem0.ai`, no PostHog, no hosted anything at runtime. Restricted company PC is the target environment. Enforced by tests.
2. **Local stack only**: Qdrant standalone `127.0.0.1:6333`, LLM `127.0.0.1:3030/v1` (4-concurrent cap), fastembed ONNX, SQLite. No Docker.
3. **Single user** (`frank`), identity enforced server-side; the model never chooses identity.
4. **Upstream untouched (fork)**: the fork at `C:\git\github\mem0-oss` (`fghxu/mem0`, `main`) is the vendoring source and its tracked files are never modified — it stays a clean, pullable mirror of `mem0ai/mem0` so upstream updates merge trivially. All product code lives in `C:\git\mem0-companion`; upstream flows in only via the re-runnable vendoring script. The original clone `C:\git\github\mem0` is no longer referenced by this project.
5. **`MEM0_TELEMETRY=false`** — forced (the vendored `telemetry.py` defaults ON and phones PostHog; hard-neutered in the patch).
6. Reuse the vendored core's battle-tested machinery (evidence store, flush worker, handoff recovery, redaction, scoping helpers) wherever possible; new code only where the host differs (transcript parsing, local transport, provenance).

---

## 5. Environment — verified facts (2026-12-07/08)

### 5.1 Machine
| Item | Value |
|---|---|
| OS / shell | Windows, pwsh 7 |
| VS Code | 1.149.0 x64 (agent hooks: public preview) |
| Copilot harness version (in `session.start`) | 1.0.116 (CLI-style numbering even for VS Code-initiated sessions) |
| Existing user hook | `~\.copilot\hooks\pre-tool-hook.json` (PascalCase, Claude-style nested groups) — fires in the Copilot harness, ~300 ms/tool call. Ours coexists as a separate file. |

### 5.2 Copilot harness storage (verified by inspection)
- `~\.copilot\session-state\<uuid>\events.jsonl` — **33 transcripts, 49.5 MB total, avg 1.5 MB, max 6.1 MB**. Event types include: `session.start` (sessionId, context.cwd, selectedModel, producer, copilotVersion), `user.message` (content, attachments, transformedContent), `assistant.message` (content, reasoningText, toolRequests), `tool.execution_start` (toolName, arguments, readOnly, mcp info), `tool.execution_complete` (result, success, error, fileEdits, shellExecution), `session.task_complete` (summary), `session.compaction_start/complete` (checkpointNumber, checkpointPath), `subagent.started/completed`, `session.shutdown` (codeChanges), `session.resume`, `hook.start/end`, `abort`.
- `~\.copilot\session-store.db` — SQLite: `sessions` (id, cwd, repository, host_type, branch, summary, timestamps), `turns` (user_message, assistant_response — **assistant_response frequently NULL**), `checkpoints` (compaction summaries: title/overview/history/work_done/technical_details/important_files/next_steps), `session_files` (file_path, tool_name, turn_index), FTS5 `search_index`.
- Local-harness legacy store: `AppData\Roaming\Code\User\workspaceStorage\*\chatSessions\*.jsonl` — **144 files** on this PC.
- Workspace-less sessions get cwd `C:\Users\Frank\.copilot\chats\<uuid>`.
- `producer` values seen: `copilot-agent` (31), `vscode-copilot-migration` (2).

### 5.3 Copilot CLI (VS Code-bundled shim `bin\copilot-shim\copilot.exe`)
- `-r, --resume [<value>]`, `--continue`; `copilot sessions import <transcript.jsonl>` (`--dry-run`, `--name`, `--working-directory`); `copilot memories import` (built-in Copilot Memory import exists).
- CLI-created session `78b4b338…` has its transcript in the same `session-state\<uuid>\` store as VS Code sessions → **one harness, one store**; VS Code and CLI sessions are interchangeable for capture, recall, and reopen.

### 5.4 Local Mem0 stack (installed, verified)
- mem0ai **2.2.1**; Qdrant server **1.20.3** standalone (`bin\qdrant.exe`, `127.0.0.1:6333`, scheduled task `QdrantServer`) — multi-process access OK (embedded single-writer limitation resolved 2026-12-06).
- fastembed `BAAI/bge-small-en-v1.5` (384-dim cosine) + `Qdrant/bm25` sparse → hybrid search. Collection `mem0`; payload text key `data`.
- Local LLM `http://127.0.0.1:3030/v1`, model `deepseek-v4-flash` (switch via `.env` `MEM0_LLM_MODEL`); **4-concurrent-request cap**.
- `mem0_local.get_memory()` config loader at `C:\git\ad-hoc\mem0-install\mem0_local.py`.
- Existing MCP server `mem0-local` (add/search/list/update/delete) registered in VS Code — stays; our conversation-tools MCP server is registered *alongside*.
- Existing data: `user_id=frank` scope (plus old `alex` test data — untouched).

### 5.5 mem0ai 2.2.1 behavior (verified from installed source)
- `add(messages, user_id=, agent_id=, run_id=, metadata=, infer=, prompt=)` — **no `app_id` param**; `timestamp` param raises (platform-only).
- Caller `metadata` is **deepcopied onto every extracted fact**; identity keys in metadata are stripped (scope only via params).
- Pipeline: embed whole input → vector-search top-10 existing memories (same scope) → **additive extraction** (LLM instructed: *"If new information is semantically equivalent to an Existing Memory with no meaningful new context, skip it"*; related-new facts get `linked_memory_ids`) → batch embed → **md5(text) hash dedup** → insert.
- **No UPDATE/DELETE events** in the additive flow — changed facts produce new records; staleness/contradiction unhandled (→ dreaming project).
- `search(query, filters=, top_k=, threshold=, rerank=)` — filters require ≥ 1 of `user_id`/`agent_id`/`run_id`; metadata filtering supported with operators (`eq`,`in`,`contains`,`gt`,`AND`/`OR`/`NOT`).
- OSS default LLM (when none configured): OpenAI `gpt-5-mini` — the reference point for extraction-model comparison. The hosted platform does not publish its extraction model.

---

## 6. Configuration surface

File: `~\.mem0\vscode-copilot-plugin\config.json` (JSON; location overridable via `MEM0_CODE_DATA_DIR`).
Precedence: built-in defaults → `config.json` → environment (`PLUGIN_OPTION_*`, `MEM0_CODE_*`).

```json
{
  "data_dir": "",                      // default ~\.mem0\vscode-copilot-plugin
  "mem0_install": "C:\\git\\ad-hoc\\mem0-install",
  "python_exe": "",                    // default: <mem0_install>\\.venv\\Scripts\\python.exe

  "hook_coverage": "medium",           // "full" | "medium" | "minimum"   (ADR-004)
  "copilot_memory": "enabled",         // "enabled" | "disabled"          (ADR-004 rider)
  "warm_bridge": false,                // false = cold recall; true = bridge daemon (ADR-008)
  "bridge_port": 8791,

  "dedupe": 0,                         // 0-100 aggressiveness             (ADR-007)
  "dedupe_similarity_threshold": null, // null = derive from `dedupe` band

  "user_id": "",                       // superseded 2026-12-12: default is "default"
  "top_k": 5,
  "max_context_chars": 4000,
  "search_scope": "repo",              // superseded 2026-12-12: default is "global"
  "min_query_chars": 20,

  "on_demand_recall": {
    "enabled": true,
    "phrases": ["recall", "research memory", "search memory", "search memories",
                "what did we", "last time", "previous session", "remember when",
                "do you remember", "memory on", "check memory"]
  },

  "archive": { "enabled": true, "compress": false, "retention_days": null },

  "exclude": { "reasoning_text": false, "tool_results": false, "injected_spans": true },

  "backfill": { "batch_size": 1, "llm_concurrency": 1 },

  "eval": { "question_files": ["mini.jsonl", "full-50.jsonl"] }
}
```

Notes:
- `copilot_memory: "disabled"` maps to the VS Code setting that turns off built-in Copilot Memory (exact setting name is a day-1 verification item, §9; if none exists in the installed build, the value is recorded and a warning is logged — never a silent no-op claim).
- `dedupe` band semantics are specified in ADR-007 and DESIGN §13.

---

## 7. Acceptance criteria (ADR-012)

**Stage 1 — Smoke suite (blocking, machine-reported, one command):**
hook payload matrix (both dialects), recall injection lands, capture round-trip (chat → enqueue → worker → archive + `memory.add` + registry row), reopen proof (viewer renders; `copilot --resume <id>` works; session ID surfaced), no-cloud audits (static URL scan + runtime network-blocked round-trip), fault drills (Qdrant/LLM down read & write, worker kill/resume, malformed JSONL), idempotency (unchanged cursor → zero new writes), latency budgets (capture enqueue ≤ 100 ms; recall ≤ 1.5 s cold / ≤ 500 ms bridge), install/uninstall verification.

**Stage 2 — Mini-eval (blocking):** 10–20 questions authored against the 33 live-captured + Copilot-harness sessions, spanning: bug root-cause/fix, decision + rationale, file path/command, project-only fact, "which chat was this?" provenance. Tuning signal (Recall@5 ≥ 70% at this scale), not the production bar.

**Stage 3 — Full eval (blocking, includes backfill):** 177 backfilled sessions (33 Copilot + 144 Local) + **50 diverse questions** (user decision: 50, not 100). Targets from the source requirements doc, honestly scaled: Recall@5 ≥ 85%, session-ID accuracy ≥ 95%, provenance present in answers, project filtering correct, duplicate rate reported in every `dedupe` mode, model-comparison matrix produced (same questions, `.env` model swap; optional benchmark-only cloud reference under an explicit flag the user controls).

> **2026-12-12 — revised target.** "Project filtering correct" is replaced by
> "**same-project ranking correct, no project filtering by default**" (the
> universal-memory direction). See
> [UNIVERSAL-MEMORY-SPEC.md](./UNIVERSAL-MEMORY-SPEC.md) §3 and §10; the eval must
> include a cross-workspace question whose answer comes from another project.

---

## 8. Out of scope / future work (marked by decision)

1. **Port the local-swap (cloud removal) to the Codex and Claude Code adapters** — same vendored-core pattern; explicitly requested to be recorded in the spec/design docs (2026-12-07). Home for this work: a dedicated branch in the user's fork (`C:\git\github\mem0-oss`, `fghxu/mem0`), kept mergeable with upstream `main` — never on `main` itself.
   > **2026-12-12 — promoted into scope.** Codex and Claude Code capture/recall are
   > now part of the universal-memory release. See
   > [UNIVERSAL-MEMORY-SPEC.md](./UNIVERSAL-MEMORY-SPEC.md) §8 and the harness
   > phases in [UNIVERSAL-MEMORY-DESIGN.md](./UNIVERSAL-MEMORY-DESIGN.md) §12.
2. **"Dreaming" project** — semantic consolidation (cluster near-duplicates, merge, tombstone superseded, mark stale/contradicted) and supersession handling; mem0ai 2.2.1 has no UPDATE/DELETE events, so this is our own scheduled pipeline (never assumed to exist in OSS).
3. **Company-PC bulk import** (phase 2 proper) — import-bundle manifest contract is frozen in phase 1 (ADR-011); the thousands of sessions arrive later through it.
4. **Local-harness live capture** — Local storage is parsed for backfill; live Local-harness hooks are a phase-2 addition (alias spellings already wired).
5. **Per-prompt semantic recall** (option D growth path) — enabled later via the warm bridge if measured value justifies it.
6. Category filtering on search — interface accepted, no local implementation (mem0ai OSS has no category extraction); documented gap, revisit with dreaming/classification.

---

## 9. Open verification items (day-1 smoke matrix — before or during first implementation steps)

| # | Item | Method |
|---|---|---|
| V1 | Which alias spellings each harness honors from one user-level hooks file | register both spellings → emit marker file per event → run a session in each target |
| V2 | `additionalContext` injection actually lands in the model prompt (Copilot harness, and CLI TUI) | recall hook prints context; verify agent sees it |
| V3 | `agentStop` / `preCompact` payload shapes on the installed Copilot harness | log payloads via dispatcher diagnostics |
| V4 | Whether injected recall text ever appears in `events.jsonl` (user.message content/transformedContent) | diff transcript with/without injection |
| V5 | CLI honors user-level hooks outside prompt mode (`copilot -p` disables *repo* hooks only) | run CLI session, check dispatcher log |
| V6 | Local harness `Stop`/`PreCompact` provide `transcript_path` | phase-2 check, noted for the parser work |
| V7 | `copilot sessions import` round-trip of an archived VS Code transcript | import `--dry-run` then real, then `--resume` |
| V8 | VS Code setting name that disables built-in Copilot Memory (for `copilot_memory: disabled`) | settings search + docs |
| V9 | Local harness `UserPromptSubmit` context-injection support | phase-2 check |
| V10 | `copilot sessions import` creates a forked vs. identical session id | compare store rows before/after |

> **V7 RESOLVED 2026-12-08 (step 4, `tests\smoke\test_archive_restore.py`):** `copilot
> sessions import` (CLI 1.0.121) does **not** accept the raw byte-identical
> `events.jsonl` archive. It requires a *semantic-session* JSONL (first record = a
> session header; different record types than the harness event stream). A real
> archived transcript fails `--dry-run` with `missing_session_header` +
> `unsupported_record_type` on every event. There is no CLI `export` to derive the
> target schema. **Consequence:** the archive feeds the **viewer** (the guaranteed
> reopen path per ADR-003), not CLI import; live reopen remains `copilot --resume <id>`
> against the harness store. A raw→semantic converter would be needed to make
> archive-only (phase-2) sessions CLI-importable — out of phase-1 scope. **V10 is
> therefore BLOCKED** on that converter (cannot import, so cannot compare ids).

---

## 10. Decision log — the interview (12 questions, 2026-12-07/08)

Each entry: context → options with value/downside → decision → consequences. Options are listed in the order presented; the decision letter refers to that ordering.

---

### ADR-001 — Where the code lives (merge-safety from upstream)

**Context.** The mem0 monorepo has an official plugin architecture: a shared core (`integrations/agent-plugin-core/python/` — hook engine, evidence store, redaction, scoping, background flush worker, MCP search tool) plus thin per-host plugins (Claude Code, Cursor, Codex, Kimi, Antigravity), each carrying a *generated copy* of the core. No VS Code plugin exists. The core talks to the Mem0 **cloud** platform; we run a fully local stack, so a small set of transport functions must be swapped — without editing upstream files, because the user will `git pull` the clone over time.

- **A) New, independently version-controlled package in `C:\git\mem0-companion` + vendored core refreshed by a sync script + scripted patch.** Value: zero merge conflicts by construction (upstream enters only via a re-runnable script); our product gets its own git history; matches the official "plugins carry a generated core copy" pattern. Downside: vendored core is a snapshot — upstream fixes arrive only on re-sync; we replicate a little build tooling.
- **B) Untracked sibling folder inside the mem0 clone.** Value: one tree, closest to the official recipe. Downside: no version control for our code; `git clean` destroys it; the recipe's build-registration steps would edit upstream files (violating the constraint).
- **C) Fork the repo, commit on a branch.** Value: literal compliance, native tooling. Downside: reintroduces exactly the merge pain the user wants to avoid.
- **D) Scripts inside the mem0-install folder.** Value: colocated with the stack. Downside: an operational install folder is not a product repo; muddies lifecycles and the second-PC rollout.

**Decision: A.**
**Consequences:** repo `C:\git\mem0-companion`; `scripts/sync_core.py` vendors + patches; the upstream source stays pristine; the "reuse strategy" question was absorbed here (total dropped 12 → 11).

> **Addendum (2026-12-08):** the upstream source is now the user's own fork, cloned at `C:\git\github\mem0-oss` (origin `git@github.com:fghxu/mem0`, branch `main`, HEAD `cae3d8cd` at time of writing, clean tree). Decision A is unchanged — the fork's tracked files are never modified; `sync_core.py` vendors from the fork. Owning the fork additionally gives the future Codex/Claude-Code cloud-removal port (§8.1) a proper home: a dedicated branch in `fghxu/mem0`, kept mergeable with upstream `main`.

---

### ADR-002 — Where provenance lives

**Context.** Verified: mem0ai 2.2.1 `add(metadata=…)` deepcopies metadata onto **every** extracted fact; identity fields are stripped from metadata (scope via API params); `search(filters=…)` supports metadata operators and requires ≥ 1 entity param. The user requires "when mem0 saves facts, it also saves the provenance — e.g. session ids — so I can reopen the chat."

- **A) Hybrid: provenance fields in Mem0 metadata + a local provenance registry (SQLite) as the authoritative map.** Value: satisfies the literal requirement (provenance saved with the fact, filterable, no join for the common case); the registry survives Mem0 updates/dedup-merges and answers "everything from session X" reliably; backfill fits the same schema. Downside: two stores to keep consistent (reconciliation step), one more backup target.
- **B) Mem0 metadata only.** Value: simplest, single source. Downside: `update()` replaces payloads (drift/loss); hash-dedup silently drops re-extractions (under-reporting); no recovery if the store is damaged.
- **C) Registry only.** Value: lean Mem0 records. Downside: the explicit requirement is unmet — MCP recall returns bare facts.
- **D) Provenance embedded in the memory text.** Value: zero infrastructure. Downside: pollutes embedding + extraction semantics; brittle; explicitly forbidden by the source requirements doc.

**Decision: A.** Field list as in §3.3; registry schema in DESIGN §11.

---

### ADR-003 — What "reopen the chat" means in phase 1

**Context.** Verified: `copilot --resume <id>` exists; `copilot sessions import` re-imports an archived transcript as a resumable session; VS Code/CLI share the store; a *programmatic* VS Code deep link by session ID is **unverified** (source doc rule: never claim an unverified reopen path). Phase-2 other-PC sessions will exist only as archive copies.

- **A) Tiered: guaranteed local transcript viewer + best-effort live reopen.** Value: guaranteed, verified path; survives VS Code session loss; works for phase-2 archived sessions (optionally re-imported); satisfies the never-claim-unverified rule by construction. Downside: two UX tiers; we own the viewer.
- **B) Native VS Code only.** Downside: unverified deep link; sessions vanish; phase-2 fails entirely.
- **C) CLI-resume as the one mechanism.** Downside: TUI not VS Code; import may fork identity (V10); untested end-to-end.
- **D) All mechanisms in v1.** Downside: scope explosion; unverified pieces; delays the core pipeline.

**Decision: A, with the user's rider:** the **session ID must be surfaced in the output** so the user can run `copilot --resume <id>` manually; Local-harness (phase-2) sessions are exempt from the session-ID requirement.

---

### ADR-004 — Which hook events are wired

**Context.** Official events: `sessionStart`, `userPromptSubmitted`, `preToolUse`, `postToolUse`, `postToolUseFailure`, `PermissionRequest`, `agentStop`, `preCompact`, `subagentStart/Stop`, `sessionEnd`, `errorOccurred`. `sessionStart`/`userPromptSubmitted` can inject `additionalContext`. Upstream plugins wire 8–9 events incl. `PostToolUse .*` — in those hosts hooks are the only seam; here the transcript is already on disk, so per-tool hooks are pure tax (measured ~300 ms/call class).

- **A) The P0 four, both alias spellings, one dispatcher, user-level file** (`sessionStart`/`SessionStart`, `userPromptSubmitted`/`UserPromptSubmit`, `agentStop`/`Stop`, `preCompact`/`PreCompact`). Value: full auto recall+capture with minimum invocations; zero per-tool tax; forward-compatible with the Local harness; coexists with the existing pre-tool hook. Downside: `userPromptSubmitted` fast path must be genuinely fast (→ ADR-008).
- **B) Minimal two (`sessionStart` + `agentStop`).** Downside: recall before the first prompt exists (generic query); no mid-session trigger.
- **C) Full upstream parity (8–9 events).** Downside: per-tool-call Python tax forever; redundant with the transcript.
- **D) Repo-level `.github/hooks/`.** Downside: per-repo opt-in contradicts all-workspaces scope; disabled by default in prompt mode.

**Decision: A — implemented as a configurable knob** (user refinement): `hook_coverage: full | medium | minimum` (default **medium** = option A; `full` = upstream parity incl. PostToolUse/subagents/sessionEnd; `minimum` = option B), plus `copilot_memory: enabled | disabled` (default enabled) for built-in Copilot Memory coexistence.

---

### ADR-005 — What content feeds extraction

**Context.** Verified: `events.jsonl` is a complete stream (tool args+results, fileEdits, errors, summaries, compaction checkpoints, subagent events) — strictly richer than hook payloads.

- **A) Transcript as the single capture source; hooks only signal *when*.** `agentStop` enqueues `{session_id, cursor, reason}`; the detached worker reads the transcript since the cursor, normalizes, archives, and flushes. Value: richest input; zero per-tool cost; same source as the viewer; cursor idempotency; subagent/compaction content for free. Downside: we own a parser coupled to a **preview-format** transcript (mitigated by tolerant parsing, `parser_version`, content hash, fail-loud diagnostics).
- **B) Hook payloads only (upstream behavior).** Downside: prompts + final answers only — tool outcomes lost despite sitting on disk.
- **C) Merge both sources.** Downside: two paths to reconcile; complexity without a phase-1 need.
- **D) `session-store.db` tables as source.** Downside: `turns.assistant_response` frequently NULL; no tool args/results; live-DB lock risk; less complete than events.jsonl.

**Decision: A,** with the user's condition that switching entirely to the Copilot CLI must keep working — satisfied by construction (verified: same harness, same store, same hooks).

---

### ADR-006 — Transcript archive now or later

**Context.** The source doc's §13.1: the archive is the source of truth. VS Code/CLI session loss is an observed failure mode. Append-only transcripts make incremental archiving nearly free (49.5 MB total today).

- **A) Archive from day 1, incrementally, inside the flush worker.** Value: immune to session loss; the guaranteed reopen path always has content; phase 2 reuses the same copy→process pipeline; `copilot sessions import` can restore. Downside: one more component (layout, hashing, retention) and trivial I/O.
- **B) No archive; trust the live store.** Downside: memories pointing at dead transcripts; the guaranteed reopen path silently breaks.
- **C) Archive only at `preCompact`/shutdown.** Downside: crash between them still loses the tail — the exact case that matters.
- **D) Manual/on-demand export.** Downside: contradicts the automatic requirement.

**Decision: A.**

---

### ADR-007 — Duplication & the echo loop

**Context.** User scenario: fact A recalled → restated in a new chat → re-saved → snowball of A's. Verified mem0ai 2.2.1 behavior: (1) semantic dedup at extraction — the top-10 similar existing memories are passed to the LLM with "skip semantically equivalent" instructions; (2) `linked_memory_ids` for related-new facts; (3) md5 exact-text dedup; (4) **no UPDATE/DELETE events** (staleness unhandled); (5) no consolidation job. The echo vector in our pipeline is the assistant restating a recalled fact (the injected context itself is hook-layer, likely not in the transcript — V4). Local model quality (deepseek-v4-flash) is **unmeasured**, not weak — the comparison is an explicit user goal.

- **A) Layered: deterministic guards now, semantic consolidation in the dreaming project.** Guards: strip injected spans from extraction input; echo rule in custom instructions; echo test in the harness. Value: loop killed deterministically regardless of model quality; measured before smart machinery is built. Downside: paraphrase drift only *measured* until dreaming.
- **B) Trust the built-ins; measure; decide later.** Value: zero code. Downside: no visibility without the echo test (which is most of A's cost).
- **C) Full semantic dedup now.** Downside: that *is* the dreaming project; risky merges destroy nuance; premature before measuring.
- **D) Exclude assistant messages from extraction.** Downside: discards the highest-value content.

**Decision (user refinement): a `dedupe` knob, 0–100, default 0 (= option B).** Bands: `1–39` deterministic guards; `40–79` + post-flush near-duplicate scan (threshold 0.97→0.90) that **marks** in the registry (never deletes); `80–100` + merge-and-tombstone (survivor updated with merged text + union provenance; loser deleted with a registry tombstone; threshold → 0.85; scope widens project → user-wide). Duplicate-rate is reported by the harness in **all** modes. Semantic consolidation stays in the dreaming project.

---

### ADR-008 — Runtime architecture (recall latency)

**Context.** Hooks are fresh Python processes; the full mem0 import chain is seconds-class; fastembed ONNX load ~1 s; Qdrant REST is ms; hook timeouts 3–6 s; the first-prompt search runs **once per session** (core's battle-tested design); the resident `mem0-local` MCP belongs to VS Code (not addressable from hooks); the local LLM caps at 4 concurrent.

- **A) Cold-process minimal-import recall (fastembed + direct Qdrant REST, never the full mem0 package), ~1–1.5 s once per session; reserve a `warm_bridge` knob.** Value: no new infrastructure; matches the vendored core's philosophy; graceful failure. Downside: measurable once-per-session latency; a small direct-Qdrant search path to maintain.
- **B) Warm bridge daemon from day 1.** Value: ~300–500 ms every time; amortizes all loads. Downside: an always-on component to babysit; the win matters only on the first prompt.
- **C) MCP-only recall (hint injection, model chooses to search).** Downside: rejected by the source doc §1.1 — recall must be automatic.
- **D) Bridge + per-prompt semantic recall.** Downside: most expensive point on the dial; noisy injection.

**Decision (user refinement): implement BOTH A and B, selected by `warm_bridge` (default false = A)** so both are testable from day 1. **Plus an on-demand D-variation** (user request): explicit recall via the existing `search_memory` MCP tool (strengthened with instructions/skill/prompt-file), and a deterministic trigger-phrase fast path in `userPromptSubmitted` (configurable phrase list) that runs a semantic search and injects only when triggered.

---

### ADR-009 — Identity & project scoping

> **2026-12-12 — superseded (revision 3).** Phase 0 uses the configured
> `user_id` and makes `scope=global` the default; no identity migration is
> required. `repo`/`dir` become optional narrowing; `mine` is a deprecated alias
> of `global`. Identity unification to `"default"` and legacy-record adoption are
> an optional Phase 2, approval-gated and config-last. The decision below is
> retained as history; the authoritative decision is
> [UNIVERSAL-MEMORY-SPEC.md](./UNIVERSAL-MEMORY-SPEC.md) §2 (D-01r…D-10r) and
> [UNIVERSAL-MEMORY-REVIEW-RESPONSE.md](./UNIVERSAL-MEMORY-REVIEW-RESPONSE.md).

**Context.** Upstream: two lanes (personal `user_id`, project `agent_id` from git remote hash, `app_id`, `run_id`, scopes repo/dir/mine). The platform splits extracted facts server-side; **OSS has no such split** — one `add()` with both IDs does user-style extraction; emulating the split costs 2× LLM calls per flush against the 4-concurrent cap. All existing local data is `user_id=frank`.

- **A) Two-lane, full upstream parity.** Value: architectural parity; future team sharing. Downside: double extraction cost; heavier filters.
- **B) Single lane: everything `user_id=frank`, project identity in metadata (`project_id`, `workspace_path`, `repo_root`, `git_remote`, `branch`, `dirs`); one extraction pass with merged instructions.** Value: half the LLM cost; consistent with the existing store and MCP; widest dedup visibility; project-*aware* retrieval via verified metadata filters (the actual requirement). Downside: no hard personal/project isolation; repo/dir/mine become approximations.
- **C) Project-lane only.** Downside: personal facts scattered per project.
- **D) One global pool.** Downside: no project-awareness (doc P0 unmet).

**Decision: B.**

**Addendum (hard constraint, 2026-12-07):** strictly local, restricted company PC — **no cloud Mem0 requests allowed**. The vendored-core patch must *remove* all platform code (URLs, transports, auth, headers) and hard-neuter telemetry; enforced by static + runtime network audits. **Follow-up recorded:** apply the same local-swap to the Codex and Claude Code adapters later.

---

### ADR-010 — Installation & runtime

**Context.** Deployment = hooks file + package + Python runtime + wiring (data dir, config, MCP entry, optional bridge task). Targets: this PC now, restricted company PC later. The stack's venv already holds exactly our imports; a second venv risks embedder-version drift against the collection.

- **A) One `install.ps1`, reuse the mem0-install venv.** Script does pre-flights, writes the hooks file (both spellings, absolute exec path), data dir + config, MCP registration, optional bridge task, smoke tests; `uninstall.ps1` removes exactly what install wrote. Value: one command per machine; zero dependency duplication; embedder sync automatic. Downside: coupled to the mem0-install layout (config paths mitigate).
- **B) Own uv venv.** Downside: duplicated stack; embedder-version drift risk.
- **C) Manual docs.** Downside: snowflake machines; contradicts the project's runbook culture.
- **D) VS Code extension (vsix).** Downside: needless TS layer and sideload friction.

**Decision (user refinement): A + an agent-readable `Installation.md`** documenting every script variable so a target machine's agent can read both files and perform the installation (mirrors the `HANDOFF-QDRANT-SERVER.md` pattern).

---

### ADR-011 — Phase-2 backfill constraints locked into phase-1 schema

**Context.** Phase 2 imports history that never fired a hook (company-PC thousands; this PC's 33 + 144). Structures that silently assume "live capture on this machine" cause migrations later.

- **A) Lock all five constraints now and scope the rehearsal to this PC's 33 + 144 sessions.** The five: composite registry key `(machine, session_id)`; origin-scoped archive paths; parser registry + `parser_version`; recency ranked on `session_start` metadata (OSS `add()` rejects `timestamp`); import-bundle manifest format; batch-driver requirement. Value: phase 2 = parsers + driver + bundle importer on frozen contracts; local sessions are a truth-checkable rehearsal. Downside: ~a day of extra schema discipline.
- **B) Lock constraints, company-PC-only scope.** Downside: skips the perfect rehearsal corpus and immediate value.
- **C) Lock only `origin` + `parser_version`.** Downside: registry re-key, archive re-home, ranking rework later — all guaranteed migrations.
- **D) Defer everything.** Downside: phase 2 starts with a schema rewrite, violating "extract once, stable identifiers".

**Decision: A.** User: "we can use the local (33+144) sessions to test."

---

### ADR-012 — Acceptance criteria

**Context.** Promised tests accumulated across the interview (no-cloud audits, echo test, model comparison, hook smoke matrix, latency budgets, capture round-trip, reopen proof, fault drills, idempotency, install verification). The source doc's §11 targets need 200–300 conversations; today's data is 33 (+144 after backfill).

- **A) Full §11 targets now (30–100 questions).** Downside: 33 sessions can't support question diversity; measuring an untuned system.
- **B) Smoke only; defer quality measurement.** Downside: no quality signal until after the expensive backfill.
- **C) Staged: smoke gates "working"; mini-eval (10–20 questions) gates "good"; full §11 eval rides the backfill rehearsal.** Value: right-sized rigor; cheap fixes caught early; full eval lands with the corpus that justifies it.
- **D) Manual checklist.** Downside: not rerunnable; no model comparison.

**Decision (user refinement): A+B+C merged** — the staged suite AND the full eval, with the **backfill program included in the phase-1 delivery** so the eval has data: 33 + 144 = 177 backfilled sessions, **50 diverse questions** (user: "100 takes too long"). See §7.

---

## 11. Traceability

| Requirement (§3) | ADR | Design section | Test IDs |
|---|---|---|---|
| Automatic capture | 004, 005, 008 | DESIGN §6, §7, §9 | TC-DIS-*, TC-PAR-*, TC-CAP-* |
| Automatic recall | 004, 008 | DESIGN §12, §13 | TC-REC-*, TC-OND-* |
| Provenance & reopen | 002, 003, 009 | DESIGN §11, §14 | TC-PRV-*, TC-MCP-* |
| Archive | 006 | DESIGN §10 | TC-ARC-* |
| Backfill | 011, 012 | DESIGN §15 | TC-BKF-* |
| Dedupe/echo | 007 | DESIGN §13 | TC-DDP-* |
| No-cloud | 009 addendum | DESIGN §4, §5 | TC-NET-* |
| Config & install | 004, 007, 008, 010 | DESIGN §16, §17 | TC-CFG-*, TC-INS-* |
| Acceptance | 012 | DESIGN §18 | TC-EVL-*, TC-SMK-*, TC-FLT-*, TC-PER-* |
