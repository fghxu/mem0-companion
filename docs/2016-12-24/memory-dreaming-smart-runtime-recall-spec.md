# Memory Dreaming and Smart Runtime Recall - Requirements Specification (Revision 2)

## 1. Document Control

- Document ID: `SPEC-DREAM-002` (supersedes `SPEC-DREAM-001`).
- Status: Normative specification for implementation.
- Date: 2026-12-24.
- Implementation repository: `C:\git\github\mem0-companion-online` (master at `4e05bb9`, `mem0-companion` 0.1.0, `mem0ai` 2.2.1).
- Companion design: `mem0-dreaming-architecture-v3.md` (DESIGN-DREAM-003). This specification states what MUST be built. The design states how to build it, with file-level touchpoints.
- Superseded documents (background only, not normative): `mem0-dreaming-spec.md` and `mem0-dreaming-architecture.md`.
- Rationale for every change from Revision 1: `dreaming-design-cross-review.md`.
- Evaluation framework (still applicable, with the addenda in Section 5.12): `mem0-dreaming-evaluation.md`.
- Upstream specifications that remain in force: `PROVENANCE-INTEGRITY-SPEC.md` (`PI-*`) and `UNIVERSAL-MEMORY-SPEC.md` (`FR-*`, `NFR-*`).
- The keywords MUST, MUST NOT, SHOULD, SHOULD NOT and MAY follow RFC 2119.

### 1.1 Contents

1. Document Control
2. Scope and Reading Order
3. Problem Statement
4. Normative Decisions
5. Requirements
6. Interface Contracts
7. Phase Scope
8. Acceptance Tests
9. Traceability
10. Changes from SPEC-DREAM-001

## 2. Scope and Reading Order

### 2.1 In scope

1. An ephemeral, offline Dream worker (`mem0_adapter.dream`) that runs a ten-stage pipeline over the shared Qdrant collection and the archived transcripts.
2. Capture-time encounter reinforcement, so that a recurring problem updates one memory instead of creating duplicates.
3. Runtime recall upgrades: a Layer 4 orientation block on Turn 1, re-injection after context compaction, and automatic mid-chat recall on Turn 2 and later.
4. A dedicated `synthesized_knowledge` category and two-hop provenance for Dream-created memories.
5. A second, higher-reasoning LLM tier (`llm_smart`) that inherits from `llm`.
6. Phase 2: a Layer 3 Markdown topic wiki and an optional Qdrant alias swap.

### 2.2 Out of scope

- Any change under `adapter/core/` (vendored byte-for-byte; see `NFR-DRM-05`).
- New services, daemons other than the existing optional warm bridge, or new third-party packages.
- Cloud-platform Mem0 features.
- Automatic edits to repository instruction files (`.github/copilot-instructions.md`, `CLAUDE.md`, `AGENTS.md`, skills, VS Code settings).

### 2.3 How to use this document

1. Section 4 lists the normative decisions. Read them first.
2. Section 5 lists the requirements, grouped by area (DRM-0 to DRM-12, plus NFR-DRM-*).
3. Section 6 defines the wire, file and CLI contracts.
4. Section 7 assigns every requirement to a delivery phase. Implement phase by phase.
5. Section 8 is the acceptance test matrix. A phase is complete only when its tests and all pre-existing tests pass.
6. Section 9 traces the seven user requirements and every cross-review finding to requirement IDs.
7. For file-by-file implementation guidance, use DESIGN-DREAM-003 Section 15.

## 3. Problem Statement

Each gap below was verified against `mem0-companion-online` at `4e05bb9` and, where noted, the `mem0ai` 2.2.1 library source. Paths are relative to `adapter/mem0_adapter/` unless another prefix is shown.

1. G-DRM-01 Turn-1 orientation blind spot.
   - `dispatcher.run` handles `session-start` by recording evidence only and returns no output (`dispatcher.py:236-240`).
   - Turn 1 searches only when the prompt is at least `min_query_chars` (20) long (`trigger.py:36-37`), and the search is pure similarity over the prompt.
   - Live capture uses project-focused extraction instructions (`capture.py:45-58`). The personal-facts prompt exists only in the vendored cloud client (`core/memory_core.py:84`, used at `:2025`). The local store therefore rarely holds identity, role or preference facts.
2. G-DRM-02 Turn 2+ silence. After the first prompt, `trigger.should_search` fires only on a configured trigger phrase or an inline `#hashtag` (`trigger.py:38-42`).
3. G-DRM-03 Recurrence creates duplicates and stale recency.
   - Mem0 2.2.1 `add(Infer=True)` is add-only. Its only dedupe is an exact MD5 match against the top 10 hits filtered by `user_id` and `run_id` (`mem0/memory/main.py:918-1060`, `:926`, `:1023`). Capture passes `run_id=session_id` (`capture.py:430-436`).
   - The echo guard strips only verbatim recalled spans of 30 or more characters (`normalizer.py:26`, `:123-131`). MCP `memory_search` results inside tool lines are never stripped.
   - `dedupe` defaults to 0 (`config.py:59`). Its merge band (80 or higher) rewrites the survivor text and hard-deletes the new point (`dedupe.py:127-147`), and it never records an encounter date.
   - Recency is computed from `session_start` (`recall.py:215-226`, `local_swap.py:215-226`), so a fix re-encountered today still ranks as old.
4. G-DRM-04 Unverified capture claims (the Anthropic "Mt. Moon" failure). Capture extracts claims before later turns show whether they held. Nothing re-checks them against the transcript.
5. G-DRM-05 Provenance is per harness, the vector store is shared.
   - Each harness data dir (`vscode-copilot-plugin`, `claude-code-plugin`, `codex-plugin`) owns its own `provenance.db` with its own `machine_id` (`federation.py:3-12`, `harnesses.py`).
   - All harnesses write the same Qdrant collection.
   - `memories` has a foreign key to `sessions` in the same file (`provenance.py:36-43`, `PRAGMA foreign_keys=ON` at `:75`). A table in one harness file cannot reference a memory owned by another harness.
6. G-DRM-06 Single LLM tier.
   - `config.py` exposes one `llm` block (`config.py:110-129`).
   - Every `llm_provider` helper reads `cfg.llm` directly.
   - With the default `provider="auto"` and an empty `base_url`, the provider resolves to `stack`, which has no standalone LLM: `build_llm` raises (`llm_provider.py:409-418`). Port `3030` appears only as a doctor probe (`local_swap.py:31`, `:628`).
7. G-DRM-07 No lifecycle state. Points carry no `archived` flag, no encounter fields and, in practice, no `categories` (comment at `local_swap.py:434`).
8. G-DRM-08 No cross-process write coordination.
   - No lock exists anywhere under `adapter/`.

   - `Mem0 _update_memory` copies the whole stored payload and writes it back (`mem0/memory/main.py:2072-2087`), so a concurrent flag change can be reverted.
9. G-DRM-09 The warm bridge lifecycle does not fit mid-chat recall.
   - `ensure_bridge` spawns the bridge and waits up to about 4 s (`bridge.py:276-284`).
   - `_retrieve_hits` falls back to the cold searcher whenever `bridge_fallback` is true (`local_swap.py:293-317`).
   - `warm_bridge` defaults to `false` (`config.py:55`), and the bridge exits after 30 idle minutes (`bridge.py:39`).
10. G-DRM-10 Transcript evidence is not addressable.
    - `event_range` is an index into one flush's normalized messages and restarts at 0 on every flush (`capture.py:417-419`).
    - The byte cursor of the flush is not stored per memory.
    - Archives can rotate (`archive_sync.py:116-125`), be gzip-finalized (`archive.py:183-201`) or be deleted by retention (`archive.py:223-251`).

## 4. Normative Decisions

1. D-DRM-01 Out-of-process worker. Dreaming MUST run in a short-lived CLI or scheduled process (`python -m mem0_adapter dream ...`). It MUST NOT run inside a hook handler, the MCP server or the warm bridge. At most one Dream worker per machine user runs at a time, enforced by a shared lock.
2. D-DRM-02 Four-layer hierarchy.
   - L1: archived transcripts (`ArchiveStore`, ground truth).
   - L2: Qdrant points plus provenance and ledger rows.
   - L3: Markdown topic wiki (Phase 2).
   - L4: per-user orientation index injected on Turn 1.
3. D-DRM-03 Shared memory ledger. A new SQLite WAL file, `<shared_dir>/memory-ledger.db`, is the system of record for lifecycle state, encounters, edges, Dream runs, artifacts, lineage and the commit journal. It is shared by every harness data dir of the same machine user. The per-harness `provenance.db` stays the system of record for capture provenance. It gains only nullable columns.
4. D-DRM-04 No cross-file foreign keys. A reference to an atomic memory is the pair `(owner_machine_id, memory_id)`, validated through the federated registry at write time and in Stage 9.
5. D-DRM-05 Single write discipline. Every process that modifies an existing Qdrant point MUST hold the shared write lock and bump the payload revision `rev`. The compare-and-swap token is `(hash, updated_at, rev)`.
6. D-DRM-06 No automatic hard delete. Capture reinforcement and Dream archive points by setting payload flags. An explicit user `memory_delete` keeps its current hard-delete-plus-tombstone behavior. `dream gc` is the only other hard-delete path, and it is disabled by default.
7. D-DRM-07 Reinforce instead of duplicate. A new capture pass (`reinforce`) archives true duplicates and reinforces the surviving memory's encounter fields. The legacy dedupe bands keep their current semantics and tests.

8. D-DRM-08 Encounter authority. Encounter counts and dates are computed from the ledger. The Qdrant payload holds a cached copy for ranking and display.
9. D-DRM-09 Synthesized knowledge identity. Every Dream-created memory carries `origin="dream"` and the `synthesized_knowledge` category. It has no `session_id`, `run_id` or `agent_id`, and a deterministic point ID derived from its proposal ID.
10. D-DRM-10 Two-hop provenance. `memory_sources` on a Dream artifact returns its supporting atomic memories, each with its own session provenance and reopen contract. It never returns the "cannot be reopened, stop" instruction for a Dream artifact.
11. D-DRM-11 Derivation depth 1. Dream artifacts are never parents of other Dream artifacts. A refresh is recomputed from atomic parents.
12. D-DRM-12 Transcript grounding with correction.
    - Stage 2 verifies claims against addressable transcript spans.
    - A contradicted claim with a visible fix is corrected (superseded by a correction artifact).
    - A contradicted claim with no fix is quarantined.
    - An unverifiable claim is never archived for that reason.
13. D-DRM-13 Dual resolution. Consolidation never archives verbatim memories or memories rich in technical entities. Synthesis never archives its parents. Total Dream text is capped by the Anti-Borges ratio.
14. D-DRM-14 Closed-loop procedures. A procedure is stored only with transcript or user-asserted verification and a list of traps. Dream never edits repository instruction files.
15. D-DRM-15 Scoped contradictions. Environment- or project-specific conflicts keep both memories active. The qualifier is stored in the payload and as a `contradicts` edge. It is rendered at recall time and never written into the memory text.
16. D-DRM-16 Layer 4 orientation.
    - The orientation index is built from a deterministic core (operator pins, recent project activity, topic counts) plus LLM-curated bullets that MUST cite memories.
    - It is stored once per user in the shared directory.
    - It is injected on Turn 1 and once after each compaction.
17. D-DRM-17 Option A mid-chat recall.
    - Turn 2+ prompts may trigger an automatic search that uses only the warm bridge and is gated by dense cosine similarity.
    - The existing explicit-trigger path is unchanged.
    - MCP pulls are recorded in the same injected set, so a memory is never pushed after it was pulled.
18. D-DRM-18 Dual-tier LLM by inheritance. Every `llm_smart` field defaults to `null`, meaning "inherit from `llm`". Egress permission is inherited, never widened by default.
19. D-DRM-19 Archived points are invisible to recall and dedupe. The exclusion is applied at the Qdrant REST layer, so every caller of the searcher inherits it.
20. D-DRM-20 Zero new dependencies. Only the standard library plus packages already present through `mem0ai` and `fastembed` (`numpy`, `pydantic`, `qdrant-client`) may be used. `scipy`, `psutil` and `filelock` MUST NOT be required.

21. D-DRM-21 Vendored core immutability. No file under `adapter/core/` changes. New behavior that touches the evidence store uses its public methods only.
22. D-DRM-22 Phased delivery.
    - Phase 1A: runtime foundation, no LLM.
    - Phase 1B: Dream analysis and the orientation writer.
    - Phase 1C: Dream commit and two-hop provenance.
    - Phase 2: wiki and alias swap.

## 5. Requirements

### 5.1 DRM-0 Shared ledger, locking and payload revisions (Phase 1A)

1. DRM-0.1 Config MUST expose `shared_dir` (a `Path`). It resolves to the `shared_dir` config value when that value is non-empty, else to `Path(cfg.data_dir).parent / "shared"`. All harness data dirs under the same parent therefore share one directory.
2. DRM-0.2 The ledger file is `<shared_dir>/memory-ledger.db`. It MUST be opened with `journal_mode=WAL`, `foreign_keys=ON` and `busy_timeout=30000`. The schema in DESIGN-DREAM-003 Section 5.2 is created idempotently by `ledger.open_ledger(cfg)` and versioned in `schema_meta`.
3. DRM-0.3 Every ledger row that describes a memory, encounter, edge, run, artifact or proposal MUST carry `user_id`. Every ledger query MUST filter on it.
4. DRM-0.4 Ledger tables MUST NOT declare foreign keys to tables in any other SQLite file. Foreign keys between ledger tables are allowed.
5. DRM-0.5 The only change to `provenance.db` is three nullable columns on `memories`: `capture_cursor_start INTEGER`, `capture_cursor_end INTEGER` and `capture_span_sha256 TEXT`.
   - They are added through the existing `_ensure_column` migration (`provenance.py:81-95`).
   - `Registry.link_memory` gains an optional `capture_span=(start, end, sha256)` argument. On conflict it keeps existing values with `COALESCE`.
   - The `sessions.origin` CHECK constraint and all other DDL stay unchanged.
6. DRM-0.6 A cross-process lock module `mem0_adapter/locks.py` MUST implement exclusive file locks with the standard library only (`msvcrt.locking` on Windows, `fcntl.flock` on POSIX). The OS releases a lock when its holder dies. Lock files live in `<shared_dir>/locks/`.
7. DRM-0.7 Every code path that modifies or deletes an existing Qdrant point MUST hold `<shared_dir>/locks/qdrant-write.lock` for its whole read-modify-write. That covers:

   - capture reinforcement and recall-observed refresh;
   - the legacy dedupe merge band's `mem.update` and `mem.delete` pair (`dedupe.py:127-147`), with no other change to dedupe semantics;
   - MCP `memory_update`, including the tag patch;
   - MCP `memory_delete`, including its cascade;
   - `local_swap._local_forget_repo` deletes;
   - Dream Stage 10, `dream restore`, `dream rollback` and crash recovery;
   - every write of the orientation index file (Dream publication and the MCP delete rewrite).

Mem0's own `add()` of new points does not need the lock, except under the Phase 2 alias barrier (`DRM-12.6`). The vendored core needs no lock, because it never edits existing points on this adapter's paths.

8. DRM-0.8 Lock wait limits:
   - Capture and reinforcement: 10 s. On timeout, skip reinforcement for this flush and log once.
   - MCP tools: 5 s. On timeout, return `{"status": "error", "retryable": true, "reason": "write-lock-timeout"}`.
   - Dream: 2 s per micro-batch. Retry a batch up to 3 times, then stop the run cleanly with status `FAILED` and reason `write-lock-timeout`.
9. DRM-0.9 Payload revision. Every adapter-side payload patch MUST set `rev` to the current `rev` (absent means 0) plus 1, inside the lock. The compare-and-swap (CAS) token of a point is the triple `(hash, updated_at, rev)`. Mem0 `update()` changes `updated_at`, and every adapter patch changes `rev`, so any write changes the token.
10. DRM-0.10 All adapter payload patches MUST go through one helper, `payload_ops.patch_payload(cfg, memory_id, fields, *, expected_token=None)`. It uses the Qdrant REST `set_payload` endpoint with `wait=true`. When `expected_token` is given and differs from the current token, it MUST NOT write and MUST return `cas-conflict`.
11. DRM-0.11 Ledger, lock and payload-helper failures MUST NOT fail a hook, a capture flush or an MCP read. They disable only the dependent feature for that call and log one line.

### 5.2 DRM-1 Dual-tier LLM configuration (Phase 1B)

1. DRM-1.1 `config.DEFAULTS` MUST contain an `llm_smart` object. It has the same 15 keys as `llm` (`provider`, `model`, `base_url`, `base_config`, `api_key`, `api_key_env`, `aws_region`, `aws_profile`, `max_tokens`, `temperature`, `timeout_ms`, `max_retries`, `concurrency`, `redact_home_paths`, `allow_cloud_egress`), every one defaulting to `null`. It adds two keys: `reasoning` (`false`) and `structured_mode` (`"auto"`). Config MUST expose it as `cfg.llm_smart`.
2. DRM-1.2 Resolution is field by field, with one coherence rule for the endpoint keys (`provider`, `base_url`, `base_config`, `api_key`, `api_key_env`, `aws_region`, `aws_profile`):
   - When `llm_smart` sets neither `provider` nor `base_url`, every endpoint key inherits the effective `llm` value. The smart tier then talks to the same endpoint, possibly with a different model.
   - When `llm_smart` sets `provider` or `base_url`, each unset endpoint key takes the built-in `DEFAULTS["llm"]` value, not the user's `llm` value. This prevents a mixed endpoint, such as a Bedrock region combined with a gateway URL.

   - Every other key (`model`, `max_tokens`, `temperature`, `timeout_ms`, `max_retries`, `concurrency`, `redact_home_paths`, `allow_cloud_egress`) is the `llm_smart` value when it is not `null`, else the effective `llm` value.

The key lookup tries keyring user `llm_smart` first, then `llm`.

3. DRM-1.3 When any of the 15 `llm_smart` keys is non-null, `config` validation MUST run the existing `_validate_llm` on the resolved section. As a result:
   - A non-loopback smart `base_url` with an inherited `allow_cloud_egress=false` fails validation.
   - A smart `aws_bedrock` provider without egress permission fails validation. Its region, when unset in its own-endpoint mode, is the built-in default `us-east-1` (`DRM-1.2`).
   - A smart `openai` or `anthropic` provider with an empty `base_url` means the vendor's cloud origin (`https://api.openai.com/v1` or `https://api.anthropic.com`). It MUST be treated as cloud egress by both validation and the runtime check. The legacy validation of the `llm` section is not changed.
4. DRM-1.4 `llm_provider.section_view(cfg, name)` MUST return an object whose `.llm` is the resolved dict for `name` (`"llm"` or `"llm_smart"`) and which delegates every other attribute to `cfg`. Existing helpers such as `select_provider`, `resolve_key`, `_sampling`, `redact_before_egress`, `_timeout_sec` and `build_mem0_config` MUST accept the view unchanged.
5. DRM-1.5 Stack endpoint. When the resolved provider is `stack`:
   - `dream/llm.py` obtains the base URL, dialect and default model from the stack's own LLM section through a new helper, `llm_provider.stack_endpoint_info(view)`. The helper returns `(provider, base_url, model)` and extends the existing `_stack_endpoint` (`llm_provider.py:905-914`). It MUST receive the tier's section view, so `llm_smart.base_config` selects the stack template for the smart tier.
   - The model is the section `model` when set, else the stack model. This lets an operator use a different model on the same local gateway by setting only `llm_smart.model`.
   - If no endpoint can be resolved, the call MUST fail with reason `llm-config` and a remediation telling the operator to set `llm_smart.base_url`.
6. DRM-1.6 Supported wire dialects:
   - `openai`: OpenAI, local gateways such as `http://127.0.0.1:3030/v1`, Ollama at `http://127.0.0.1:11434/v1`, vLLM and LiteLLM.
   - `anthropic`: the Anthropic API and routes ending in `/anthropic`, `/anthropic/v1` or `/v1/messages`.
   - `aws_bedrock`: the Bedrock Converse API.

No new provider value (such as `ollama`) is added to `LLM_PROVIDERS`.

7. DRM-1.7 Structured output MUST use the ladder in DESIGN-DREAM-003 Section 10.3: forced tool call, then single-tool automatic choice, then JSON schema response format, then JSON object with one validate-and-repair retry.
   - The first capability error moves a `(provider, base_url, model)` triple down the ladder for the rest of the run.
   - `structured_mode` MAY pin a rung.
   - When `reasoning` is true, forced tool choice and `temperature` MUST NOT be sent. On OpenAI-dialect calls, `max_completion_tokens` replaces `max_tokens`.

8. DRM-1.8 Every Dream request MUST:
   - pass through `redact_before_egress(messages, view)` for the tier's section;
   - wrap stored memory and transcript text inside `<untrusted_memory_records>...</untrusted_memory_records>`;
   - parse the output into Pydantic v2 models defined in `dream/models.py`.

Output that still fails validation after one repair attempt is rejected, and the cluster is skipped.

9. DRM-1.9 Stage routing:
   - Fast tier (`llm`): Stage 2B (transcript verification, recall verification and cluster triage) and Stage 7A (category assignment).
   - Smart tier (`llm_smart`): Stage 2C (escalated contradictions), Stage 3 (consolidation), Stage 4 (reflection), Stage 5 (synthesis), Stage 6 (procedures), Stage 7B (orientation curation) and Stage 7C (wiki, Phase 2).
   - Stages 1, 2A, 8, 9 and 10 make no LLM calls.
10. DRM-1.10 Live capture keeps using `llm` through Mem0 exactly as today.

### 5.3 DRM-2 Encounter reinforcement and echo control (Phase 1A)

1. DRM-2.1 Capture MUST add three keys to the metadata passed to `mem.add` in both the full path and the message-only path (`capture.py:420-436`, `:572-580`):
   - `first_seen_at` and `last_seen_at`, both the session's start, taken from the parser when present, else from the registry session row (fallback: current UTC time);
   - `encounter_count = 1`.

The payload `session_start` MUST use the same fallback. Later flushes do not contain the `session.start` event, so today they store an empty `session_start`.

MCP `memory_add` MUST stamp the same keys from the session it resolves.

2. DRM-2.2 Capture MUST record the flush's capture span through `link_memory(..., capture_span=...)` for every ADD id:
   - `(cursor, parsed.new_offset)`, using the cursor value in effect when the parse started (`capture.py:268`, `:305`);
   - plus the SHA-256 of the live transcript bytes in that range (`NULL` when the bytes cannot be read).

This applies to the full path only. Message-only captures record no span.

3. DRM-2.3 A new config block, `reinforce`, controls the pass (DESIGN-DREAM-003 Section 5.7). `reinforce.enabled` defaults to `false` during Phase 1A development. At the Phase 1A exit gate the default MUST change to `true`, and the affected tests MUST be updated in the same change.
4. DRM-2.4 When `reinforce.enabled` is true, capture MUST run `reinforce.run_pass(...)` over the flush's ADD memories, after provenance linking and the cursor advance, and immediately before the legacy dedupe post-pass (`capture.py:469`).
   - Candidates come from `Searcher.search_similar` with dense cosine of at least `reinforce.cosine` (default 0.90), filter `user_id`, archived points excluded, `origin="dream"` excluded, ids added by this flush excluded, and a limit of `reinforce.max_candidates` (default 10).
   - Only candidates strictly older than the new memory qualify. Age is the federated registry `created_at`, falling back to the payload `created_at`, then id order. Two concurrent flushes of the same fact therefore never archive each other.
   - Scope `user` (the default) searches all projects. Scope `project` adds `project_id`.
5. DRM-2.5 Conflict guard. If `entities.conflicts(new_text, candidate_text)` is true (opposite negation polarity, or differing numeric literals such as ports, versions or exit codes), the pair MUST NOT be reinforced. Instead, record a ledger edge `possible_conflict(new -> candidate)` for Stage 2.
6. DRM-2.6 Outcome for the best non-conflicting candidate (highest cosine):
   1. DUPLICATE, when the new memory has no technical entities missing from the candidate. The candidate is reinforced (`DRM-2.7`). The new point is archived via `payload_ops` with `archived=true`, `dream_state="deduped"` and `superseded_by=<candidate id>`, and a ledger `memory_state` row is written for it. `mem.update`, `mem.delete` and `registry.tombstone` MUST NOT be called.
   2. RECURRENCE_WITH_DELTA, when the new memory has technical entities missing from the candidate. The new point stays active, a ledger edge `recurrence_of(new -> candidate)` is written, and the candidate is reinforced.
   3. NO_MATCH. Nothing happens.
7. DRM-2.7 Reinforcing a survivor S from session X, inside the write lock:
   1. Re-read S and the new memory. Skip without any write when S is missing or archived, or when the new memory is missing or already archived.
   2. Insert a `memory_encounters` row (`INSERT OR IGNORE`). Its `encounter_source` is:
      - `capture_dedupe` when S was not injected into this session. The fact was re-established without help from memory, which is a genuine re-encounter;
      - `capture_dedupe` when S was injected and the flush shows user evidence (`DRM-2.8`);
      - `recall_echo` when S was injected and there is no user evidence. This is the likely restatement of a recalled memory.
   3. Recompute S's aggregate from the ledger (`DRM-2.9`) and upsert `memory_state`. S's origin session and start come from the federated registry, falling back to the payload.
   4. Patch S's payload with the new `first_seen_at`, `last_seen_at` and `encounter_count`. Reset `decay_factor` to 1.0 only when the encounter is counted. Bump `rev`.

8. DRM-2.8 User evidence for memory S in a flush means: at least one user message in the flush contains two or more of S's technical entities, or contains an error token (DESIGN-DREAM-003 Section 7.4) that also appears in S's text.
9. DRM-2.9 Encounter arithmetic:
   - `encounter_count` = 1 + the number of distinct `(machine_id, session_id)` pairs with a counted encounter (`capture_dedupe`, `recall_observed`, `recall_verified`, `dream_merge`), excluding S's origin session.
   - `last_seen_at` = the maximum of S's origin `session_start` and every counted encounter's `seen_at`.
   - `first_seen_at` = the minimum of S's origin `session_start`, any payload `first_seen_at` and every counted encounter's `seen_at`.
   - `recall_echo` rows are stored but never counted and never change any date.
   - Uniqueness key: `(user_id, memory_id, machine_id, session_id, encounter_source)`. Repeated flushes of one session are idempotent.
10. DRM-2.10 Recall-observed refresh. When `reinforce.recall_observed` is true (the default), capture MUST check every memory injected into this session (from `store.injected_memories`, skipping synthetic `orientation:` ids) for user evidence in the flush. When found, it records a counted `recall_observed` encounter and reinforces the memory as in `DRM-2.7`.
    - This check runs after every successful flush that contains user messages, whether or not extraction produced new memories.
    - It covers the case where the echo guard stripped the recalled text and nothing new was extracted.
11. DRM-2.11 MCP tool-result elision.
    - `normalizer._tool_line` MUST replace the result body of a tool whose name ends in `memory_search`, `memory_list`, `memory_sources`, `conversation_search`, `conversation_open` or `conversation_list` with the literal `[mem0 tool result elided]`.
    - A new key `exclude.memory_tool_results` controls this and defaults to `true`.
    - Arguments are still rendered.
12. DRM-2.12 Orientation echo control. Every orientation line injected into a conversation MUST be recorded with `store.mark_injected` under the synthetic id `orientation:<first 8 hex chars of sha1(line)>`. The existing `_strip_injected` guard then elides it at capture.
13. DRM-2.13 MCP pull logging. `call_memory_search` MUST resolve the active session with `session_context.resolve_active_session(cfg, cwd=..., meta=params)`. When the result's source is not manual, it MUST record the returned memories with `store.mark_injected` against `store.repo_for_session(session_id, cwd).identity`. Pulled results are not filtered by the unseen set.
14. DRM-2.14 Legacy dedupe interaction.
    - `dedupe.run_post_pass` keeps its exact current behavior for every band. The only change is that the merge band takes the write lock (`DRM-0.7`).
    - When the reinforce pass ran, the legacy post-pass receives only the memories still active after it.
    - Config validation MUST add a warning (not an error) when `reinforce.enabled` is true and `dedupe >= 80`, because that band hard-deletes.

15. DRM-2.15 MCP `memory_add` does not run the reinforce pass. Explicit user saves are kept as written.

### 5.4 DRM-3 Synthesized knowledge identity and two-hop provenance (Phase 1C)

1. DRM-3.1 A new module, `mem0_adapter/categories.py`, MUST define:
   - `PRIMARY`: the five names `project_knowledge`, `decisions_and_constraints`, `workflows`, `problems_and_fixes`, `results`.
   - `USER_WRITABLE` = `PRIMARY` plus `personal_profile`.
   - `SEARCHABLE` = `USER_WRITABLE` plus `synthesized_knowledge`.

`conversation_mcp.CATEGORIES` and the category check in `local_swap.local_search_memories` (`local_swap.py:408`) MUST use these constants. The vendored `CODING_MEMORY_CATEGORY_NAMES` stays untouched.

2. DRM-3.2 `memory_add` accepts `USER_WRITABLE`. `memory_add` and `memory_update` MUST reject `synthesized_knowledge` with a `ToolInputError` that says the category is reserved for Dream and names the allowed categories. `memory_search` accepts `SEARCHABLE`.
3. DRM-3.3 Every Dream-created point MUST have the Shape B payload (DESIGN-DREAM-003 Section 5.4). Required keys:
   - identity: `origin="dream"`, `host="dream"`, `source_agent="mem0-dream"`;
   - classification: `category="synthesized_knowledge"`, a `categories` list whose first element is `synthesized_knowledge`, `dream_kind`, `epistemic_status`, `derivation_depth=1`;
   - lifecycle: `archived=false`, `dream_state="active"`;
   - encounters: `first_seen_at`, `last_seen_at`, `encounter_count`;
   - lineage: `source_memory_ids` (at most 20, a fallback for when the ledger is unavailable), `source_memory_count`, `source_session_count`, `dream_run_id`, `dream_proposal_id`, `rev`.

It MUST NOT carry `session_id`, `run_id`, `agent_id`, `actor_id` or `role`.

4. DRM-3.4 `dream_kind` is one of `consolidation`, `synthesis`, `verified_procedure` or `correction`. The matching `epistemic_status` is `consolidated`, `inferred`, `verified_procedure` or `corrected`.
5. DRM-3.5 The point id MUST be `uuid5(DREAM_NAMESPACE, dream_proposal_id)`, with the constant `DREAM_NAMESPACE` defined in `dream/__init__.py`. The point MUST be written with Mem0's `vector_store.insert(vectors, payloads, ids)` (an upsert) and the dense vector from Mem0's `embedding_model`, so a retry never creates a second point.

6. DRM-3.6 Each artifact MUST have one `dream_artifacts` ledger row and one `dream_lineage` row per parent. A lineage row carries `parent_owner_machine_id`, `parent_memory_id`, `parent_session_id`, the parent event range and `relation` (one of `consolidated_from`, `synthesized_from`, `procedure_from`, `corrects`). Every parent MUST be an atomic memory, never a Dream artifact.
7. DRM-3.7 `memory_sources` on a Dream artifact id MUST return the contract in Section 6.4.
   - Parents that were later tombstoned, archived or deduped stay in `supporting_sources` with a `parent_state` field.
   - The call MUST NOT raise for any parent state.
   - It MUST NOT return `reopen.STOP_INSTRUCTION`.
8. DRM-3.8 `memory_sources` on an atomic id MUST keep every existing top-level field and add the fields in Section 6.5.
   - A memory archived by reinforcement or Dream returns normally with `dream_state` and `superseded_by`.
   - The existing error for legacy `dup_marks` stays.
9. DRM-3.9 `reopen.status_for` MUST detect `origin == "dream"` before any other branch and return `reopen_kind="none"`, `reopenable=false`, `reopen_reason="dream-artifact"` and an `agent_instruction` telling the agent to call `memory_sources` with this id to see the supporting chat sessions.
10. DRM-3.10 No `sessions` row is ever created for a Dream artifact, and the `sessions.origin` CHECK stays (`'live'`, `'backfill'`).

### 5.5 DRM-4 Transcript grounding and contradictions (Phase 1B analysis, 1C commit)

1. DRM-4.1 Transcript slices for a memory with a capture span are built as follows:
   1. Read archive bytes `[capture_cursor_start, capture_cursor_end)` from `<data_dir>/archive/<machine>/<session>/events.jsonl` (or `.gz`) of the owning harness.
   2. Parse them with the session's parser.
   3. Normalize them with `normalizer.to_messages` using the same config exclusions.
   4. Take messages `[event_range_start, event_range_end]` as the claim window.
   5. Append up to `dream.slice_tail_chars` (default 3000) of the following user, assistant and tool messages from later bytes of the same session.
2. DRM-4.2 The verdict MUST be UNVERIFIABLE, without an LLM call, when:
   - the memory has no capture span (legacy rows, message-only sessions, `memory_add`);
   - the archive file is missing or shorter than `capture_cursor_end`;
   - the SHA-256 of archive bytes `[capture_cursor_start, capture_cursor_end)` differs from `capture_span_sha256`, or the stored hash is `NULL`. A transcript rotation leaves an older generation's bytes at those offsets, and the archive cursor alone cannot detect that; 
   - parsing yields no messages for the window.

Legacy memories without a span MAY be located by text similarity over the whole session. If the best window's similarity is below 0.80, the verdict stays UNVERIFIABLE.

3. DRM-4.3 The stage 2B verdict enum is VERIFIED, CONTRADICTED_CORRECTABLE, CONTRADICTED_NO_FIX and UNVERIFIABLE.
   - Every verdict except UNVERIFIABLE MUST include an `evidence_quote` of at most 300 characters.
   - Stage 9 MUST confirm the quote is a whitespace-normalized substring of the slice the LLM received.
4. DRM-4.4 Effects of each verdict:
   1. VERIFIED: `epistemic_status="transcript_verified"`.
   2. CONTRADICTED_CORRECTABLE: a correction artifact holds the corrected statement. The original gets `archived=true`, `dream_state="superseded"` and `superseded_by=<correction id>`.
   3. CONTRADICTED_NO_FIX: `archived=true`, `dream_state="quarantined"`, `epistemic_status="quarantined"`.
   4. UNVERIFIABLE: `epistemic_status="unverifiable"`. Never archived on this basis.
5. DRM-4.5 Memories with `memory_source="memory_add"` or `verbatim=true` are user-asserted. They MUST NOT be corrected or quarantined by Stage 2. Stage 2 MAY mark them `user_asserted`.
6. DRM-4.6 When the failure-relevant part of a slice contains the normalizer truncation marker (`[truncated`), success MUST NOT be inferred from that part.
7. DRM-4.7 Tier 2A deterministic screening MUST escalate a pair to the LLM, never auto-merge it, when `entities.conflicts` is true.
8. DRM-4.8 Contradiction outcomes:
   1. Temporal supersession in the same scope: the older memory gets `archived=true`, `dream_state="superseded"`, `valid_until=<newer session_start>` and `superseded_by=<newer id>`.
   2. Scope difference (project, OS, environment, host): both stay active. Each gets a payload `scope_qualifier` string, and a `contradicts` edge is written with the qualifier.
   3. Unresolvable: both stay active with the same `conflict_group_id`.
9. DRM-4.9 Dream MUST NOT change the data text of an atomic memory for any reason.
10. DRM-4.10 While `dream.enabled` is true, `ArchiveStore.gc` SHOULD skip sessions that still own memories with no ledger `epistemic_status`.
11. DRM-4.11 Recall verification. Stage 2 MUST review every finished session that has `retrievals` rows newer than the last checkpoint. A session is finished when it has no evidence event newer than `dream.session_cooldown_seconds`. The rows include hook pushes and MCP pulls; synthetic `orientation:` ids are excluded.

1. A deterministic pre-filter marks a pair `ignored` (no LLM call) when the session's user and tool messages after the injection time contain none of the memory's technical entities.
2. Otherwise the fast tier returns `applied` (true or false) with an evidence quote.
3. `applied=true` records a counted `recall_verified` encounter with `seen_at=<session start>` and refreshes the dates as in `DRM-2.9`.
4. Counting by distinct session prevents double counting with an existing `recall_observed` or `capture_dedupe` row of the same session.

### 5.6 DRM-5 Consolidation, synthesis, procedures and size control (Phase 1B/1C)

1. DRM-5.1 A memory with `verbatim=true` MUST never be rewritten, truncated or archived by any Dream stage. It MAY be cited as a parent.
2. DRM-5.2 Dual resolution. Stage 3 MAY archive (`dream_state="consolidated_source"`) a source only when the source is not verbatim and has fewer than 3 technical entities. Every other source stays active next to the consolidated artifact.
3. DRM-5.3 Stage 3 has two outcome types:
   1. WINNER: an existing member already states the whole fact. No new text is written; the redundant members are archived as deduped and reinforce the winner (`dream_merge` encounters).
   2. MERGE: a new consolidation artifact is written.

   Constraints:
   - Cluster size is 2 to 8.
   - A merge's length MUST be between 25 percent of its longest archived source and 130 percent of the total source length.
   - A merge MUST contain every backticked span, CLI flag and negated constraint of the sources it archives, and at least 90 percent of their other technical entities.
4. DRM-5.4 Stage 5 synthesis:
   - MUST cite at least `dream.synthesis_min_sources` (default 3) atomic parents from at least `dream.synthesis_min_sessions` (default 2) distinct sessions;
   - MUST cap confidence at 0.95;
   - MUST NOT archive its parents.

   When a new synthesis covers the same theme as an existing active synthesis (dense cosine 0.85 or higher), the existing artifact is updated in place. Its id stays, its text, lineage and encounter fields are replaced, `rev` is bumped, and the previous text is kept in the journal.
5. DRM-5.5 Stage 6 procedures:
   - Verification. A procedure MUST have `how_verified`, holding either a transcript evidence quote that contains a success signal (DESIGN-DREAM-003 Section 9.7) from a parent's session, or a reference to a parent that is a user-asserted verbatim runbook.

   - Traps. Procedures MUST list `traps` (failed approach and why it failed) when the slices show failures.
   - Unverified candidates are stored only in `dream_proposals`, never in Qdrant.
   - Categories are `synthesized_knowledge` plus `workflows` or `problems_and_fixes`.
   - Instruction files. Dream MUST NOT write `.github/copilot-instructions.md`, `CLAUDE.md`, `AGENTS.md`, skills or editor settings. `dream audit-instructions` prints a read-only Markdown report.

6. DRM-5.6 Anti-Borges ratio. The total length of active Dream artifact text MUST NOT exceed `dream.max_dream_to_atomic_char_ratio` (default 0.65) times the total length of active atomic text, plus a floor allowance of 4000 characters.
   - Stage 9 enforces it by rejecting the excess, in this deterministic order: lowest confidence first, then lexicographic `proposal_id`.
   - In Phase 2 the same ratio also covers wiki bytes.
7. DRM-5.7 Operator guidance:
   - `dream.instructions` (at most 2000 characters) is placed inside `<operator_dream_guidance>` for Stages 3 to 7.
   - It is part of the cluster cache key.
   - It cannot relax any Stage 9 rule.
8. DRM-5.8 Knowledge gaps go to `dream_open_questions`, never to Qdrant.

### 5.7 DRM-6 Layer 4 orientation (reader Phase 1A, writer Phase 1B)

1. DRM-6.1 The orientation index for a user is the file `<shared_dir>/dream/dream-index.<safe_user_id>.json`. `safe_user_id` is `user_id` with every character outside `[A-Za-z0-9._-]` replaced by `_`. The schema is in Section 6.3. Writers MUST write `<file>.tmp` and then call `os.replace`.
2. DRM-6.2 The rendered orientation block MUST NOT exceed `dream.orientation_max_chars` (default 1800). It has four sections, in this order:
   1. User and role.
   2. Active projects: projects with sessions in the last `dream.active_project_window_days` days (default 30), at most 5.
   3. Standing constraints: at most 5 bullets.
   4. Topic trigger map: at most 25 topics.
3. DRM-6.3 Sources of content:
   1. Operator pins from `dream.orientation_pins.user_profile` and `dream.orientation_pins.standing_constraints`. They are rendered verbatim, need no citation, and are never rewritten by an LLM.

   2. A deterministic project activity summary from the federated `sessions` tables (project id, workspace path, last session start, session count, recent titles). Only sessions that own at least one active memory of `cfg.user_id` count, because session rows carry no `user_id`.
   3. Deterministic topic counts from the active points' `tags` and `categories`.
   4. LLM-curated bullets (Stage 7B, smart tier). Each MUST cite at least one active memory id in `citations`. Stage 9 drops a bullet with a missing or inactive citation.
4. DRM-6.4 `dream run --orient-only` MUST be allowed while `dream.mode="plan"`. It writes only the index file, journaled as a run with `mode="orient"`. `--no-llm` limits it to sources 1 to 3 of DRM-6.3.
5. DRM-6.5 Turn-1 injection. On the first user prompt of a session (`is_first`, from `core/memory_core.py:1299`), when `dream.orientation_enabled` is true (the default), `dispatcher._handle_user_prompt` MUST build the orientation block from the index whose `user_id` matches `cfg.user_id`, or from pins alone when no index exists. It MUST prepend the block to the hook output.
   - This happens even when the prompt is shorter than `min_query_chars`, and before the `should_search` early return.
   - It makes no LLM call and no `mem0` import, and takes under 5 ms at p95 for read plus render.
6. DRM-6.6 The first line of the block MUST be `Mem0 recalled memories (orientation, curated <YYYY-MM-DD>):`, so the existing capture echo rule applies. Every bullet line MUST be registered as required by DRM-2.12.
7. DRM-6.7 Post-compact re-injection. The evidence setting `mem0.post_compact:<session_id>` MUST be set to the current UTC time when either of these happens:
   1. `dispatcher.run` handles `flush` with reason `pre-compact`. The flag MUST be written before the `has_unflushed_events` early return.
   2. `dispatcher.run` handles `session-start` with payload `source == "compact"` (Claude Code).

On the next user prompt, when `recall_mid_session.reinject_orientation_after_compact` is true, the dispatcher MUST inject the compact form of the block (at most `dream.orientation_compact_chars`, default 900), then clear the flag by setting it to an empty string.

8. DRM-6.8 Delete propagation. When a cited memory is deleted through MCP, the index MUST be rewritten in the same call, under the write lock, without the bullets that cite it. Dream's index publication MUST take the same lock and re-check every citation right before writing, so it cannot re-publish a deleted or archived citation. Archived or superseded citations are removed at the next index write.
9. DRM-6.9 When the index is older than `dream.orientation_max_age_days` (default 30), the header MUST say `stale` and the block MUST still be injected.
10. DRM-6.10 Installer coverage. Claude Code `medium` coverage already includes `SessionStart`, which satisfies DRM-6.7 item 2. Copilot coverage `medium` and `full` already includes `preCompact`. No hook registration change is required.

### 5.8 DRM-7 Mid-session automatic recall, Option A (Phase 1A)

1. DRM-7.1 `trigger.should_search` MUST stay unchanged. A new function, `trigger.should_auto_recall(prompt, *, cfg, topic_keywords=())`, decides automatic recall.
2. DRM-7.2 `should_auto_recall` returns true only when all of these hold:
   - `recall_mid_session.enabled` is true;
   - the prompt, lower-cased with surrounding punctuation stripped, is not in `recall_mid_session.ack_phrases`;
   - either the stripped prompt length is at least `recall_mid_session.min_prompt_chars` (default 25), or the prompt contains an error token or a topic keyword from the orientation index.
3. DRM-7.3 Turn 2+ precedence in the dispatcher:
   1. If `should_search` is true (explicit phrase or hashtag), use the existing path, cold fallback included.
   2. Else, if `should_auto_recall` is true, use the automatic path.
   3. Else, inject nothing (except a pending post-compact orientation).
4. DRM-7.4 The automatic path MUST call `local_search_memories` with `retrieval="bridge_only"`, which:
   1. requires `cfg.warm_bridge` to be true and `bridge.bridge_alive_fast(cfg)` to be true;
   2. calls `bridge.bridge_search` with a timeout of `recall_mid_session.bridge_timeout_ms` (default 120);
   3. when the bridge is not alive, calls `bridge.spawn_bridge_async(cfg)` (only when `warm_bridge` is true), returns no results, and never waits;
   4. on timeout or error, returns no results;
   5. never constructs or uses the cold `Searcher`.
5. DRM-7.5 Automatic results MUST:
   - satisfy `semantic_score >= recall_mid_session.min_dense_cosine` (initial 0.78; the value MUST be calibrated on evaluation scenario S15 before the Phase 1A exit gate);
   - exclude ids already injected or pulled in this session;
   - be capped at `recall_mid_session.top_k` (3) memories and `recall_mid_session.max_chars` (1800) characters.

At most `recall_mid_session.max_injections_per_session` (8) automatic injections are made per session. The counter is the evidence setting `mem0.auto_recall:<session_id>`.

6. DRM-7.6 When no memory passes, the hook MUST emit no recall text.
7. DRM-7.7 Turn-1 and explicit-path retrieval MUST NOT block on bridge startup once Phase 1A is complete.
   - `local_swap._retrieve_hits` first checks `bridge.bridge_alive_fast`.
   - When the bridge is not alive, a new config key `bridge_spawn_wait_seconds` decides what happens:
     - a value above 0 keeps today's behavior (`ensure_bridge`, which waits);
     - a value of 0 calls `spawn_bridge_async` and takes the cold path at once when `bridge_fallback` is true.
   - The default is 4.0 during Phase 1A development, which preserves today's tests. At the Phase 1A exit gate it becomes 0, the installer writes 0 into new configs, and `tests/unit/test_bridge.py` is updated to monkeypatch `spawn_bridge_async`.
   - `ensure_bridge` itself stays unchanged and available for CLI and doctor use.
   - On the ordinary path, each bridge call is bounded by the new config key `bridge_search_timeout_ms` (default 1500). The cold fallback is skipped once that budget has been spent, so a slow bridge cannot hold a hook for the old 5 s client timeout plus a cold model load.
   - New keyword arguments on changed functions (`_retrieve_hits`, `Searcher.search`, `searcher.search` inside the bridge) are passed only when their value differs from the default, so existing test doubles with the old signatures keep working.

8. DRM-7.8 Bridge changes:
   - `BridgeServer` serializes `/search` with a lock.
   - `/search` accepts an optional `exclude_archived` body key (default true).
   - Every result carries `semantic_score`.
9. DRM-7.9 The orientation topic map lists each topic with its tags and memory count. It also carries one instruction line: when one of these topics appears in tool output, call `memory_search` with those tags and the workspace `cwd`.
10. DRM-7.10 `warm_bridge` keeps its `false` default in `config.DEFAULTS`. The installer SHOULD write `"warm_bridge": true` into newly created configs, and SHOULD give each harness data dir its own `bridge_port`: `8791` for `vscode-copilot-plugin`, `8792` for `claude-code-plugin` and `8793` for `codex-plugin`. Each data dir runs its own bridge with its own `bridge.lock`. `status` MUST report `auto_recall: inactive (warm_bridge=false)` when the automatic path cannot run.
11. DRM-7.11 `bridge.spawn_bridge_async` MUST be rate-limited: at most one spawn attempt every 30 s per data dir, recorded in `<data_dir>/bridge.spawn`.

### 5.9 DRM-8 Decay, validation, commit, rollback and scheduling (Phase 1B/1C)

1. DRM-8.1 Stage 8 MUST implement the lifecycle policies in DESIGN-DREAM-003 Section 9.9:
   1. dedupe merge;
   2. temporal supersession;
   3. fast decay for codebase-derivable notes;
   4. episodic soft decay;
   5. quarantine and stale archiving;
   6. retention-gated purge (`dream gc` only).

2. DRM-8.2 These memories are immune from automatic decay and stale archiving:
   - verbatim memories;
   - `decisions_and_constraints` memories;
   - `memory_add` memories;
   - `personal_profile` memories;
   - memories with `encounter_count >= 2`;
   - memories cited by an active artifact.
3. DRM-8.3 The access signal for decay is the set of `retrievals` rows in every harness `evidence.sqlite3`, opened read-only with `mode=ro`. No new hook-path writes are added for it.
4. DRM-8.4 Stage 9 MUST enforce the 12 rules in DESIGN-DREAM-003 Section 9.10 with zero LLM calls. Invalid proposals are rejected one by one (`REJECTED` with a reason). The blast-radius rule stops the run before Stage 10 with `CIRCUIT_BREAKER_TRIPPED`.
5. DRM-8.5 Stage 10 MUST, in order:
   1. create a Qdrant collection snapshot and a ledger backup (`sqlite3.Connection.backup`), and abort the run if either fails;
   2. coalesce all changes aimed at the same target into one operation per target. A field conflict between stages is resolved by stage order (2, 3, 5, 6, 8, 7A), and the losing proposal is rejected with `field-conflict`;
   3. write every operation as a `PREPARED` journal row, with its target id, its field-level before and after values, and the expected CAS token. A new artifact's id is its deterministic uuid5. A refresh uses the existing artifact id and that artifact's token;
   4. apply operations in micro-batches of at most 10, each under the write lock, with inserts before supersessions and all operations of one proposal in the same batch;
   5. before writing any operation of a proposal, re-check under the lock the CAS token of every target and of every cited parent. Any missing, archived or changed one aborts the whole proposal (`ABORTED_CAS`), leaving every point untouched;
   6. in one ledger transaction per batch, apply the ledger changes of the operations that ran and mark only those rows `APPLIED` with the applied token. Rows of aborted proposals are marked `ABORTED_CAS`;
   7. publish the orientation index under the write lock, after dropping bullets whose citations are no longer active;
   8. verify read-back parity;
   9. advance the checkpoint to `min(run start, earliest deferred seed)` and mark the run `COMPLETED`.

6. DRM-8.6 Dream MUST NOT write `provenance.db` or Mem0's `memory-history.db`.
7. DRM-8.7 Crash recovery. Before Stage 1, a run MUST reconcile every `COMMITTING` run whose heartbeat is older than 300 s. It replays journal rows in `seq` descending order with the field-level inverse rule, for `PREPARED` and `APPLIED` rows alike:
   - A field is restored to its before value only when its current value still equals the after value. A field still at its before value needs nothing. Any other value is kept and recorded as a `ROLLBACK_CONFLICT`.
   - An inserted new artifact whose point exists with the inserted hash is archived with `dream_state="rolled_back"`.
   - A refreshed artifact is inverted field by field, and its ledger row and lineage are restored from the journal's before-images.
   - Ledger rows created by the run are removed, and the encounter fields of every touched memory are recomputed from the ledger and re-patched.
   - The run is marked `ROLLED_BACK_AFTER_CRASH`.
8. DRM-8.8 `dream rollback <run_id>` applies the same inverse rule to `APPLIED` rows, archives the run's new Dream points, restores refreshed artifacts and the previous index content from the journal, and reports conflicts.
   - If a later completed run touched the same targets, rollback MUST refuse unless `--cascade` is given.
   - `--cascade` rolls back the later runs first, newest first.
9. DRM-8.9 `dream restore <memory_id>` sets `archived=false`, `dream_state="active"` and `superseded_by=null` under the lock, bumps `rev` and updates the ledger.
10. DRM-8.10 `dream gc` is disabled unless `dream.allow_hard_delete` is true. It considers only points archived for at least `dream.hard_delete_retention_days` (90) with no active lineage dependents. It exports payload and vector to `<shared_dir>/dream/cold-archive/<YYYY-MM>.jsonl.gz` before deleting, and records `dream_state="purged"` in the ledger.
11. DRM-8.11 Triggers:
   1. A daily OS scheduled task at `dream.schedule_local_time` (default `02:30`), managed by `dream schedule`.
   2. A volume trigger evaluated by the capture worker, never by a hook: after a successful capture, when `dream.enabled`, `dream.idle_trigger_enabled`, at least `dream.volume_trigger_count` (40) adds since the last completed run, and at least `dream.min_interval_hours` (6) since that run, spawn a detached `dream run --trigger idle --delay 900`.
   3. The operator CLI.

`<shared_dir>/locks/dream.lock` enforces a single instance. A second worker exits 0 with `skipped: already-running`.

12. DRM-8.12 Quiescence. Before Stage 1 and before Stage 10, the worker MUST defer (exit 0, status `DEFERRED_BUSY`) when either holds:
    - a `pending/*.running` handoff younger than 120 s exists in any harness data dir;
    - any harness `evidence.sqlite3` has an event newer than `dream.idle_quiet_seconds` (300) for idle runs or `dream.scheduled_quiet_seconds` (60) for scheduled runs.

`--force` skips the evidence check.

13. DRM-8.13 Resource guards use only the standard library (DESIGN-DREAM-003 Section 12.3):
    - below-normal process priority;
    - ONNX and BLAS thread caps set before `fastembed` is imported;
    - defer when free RAM is below `dream.min_free_ram_mb` (4096).
14. DRM-8.14 Budgets:
    - per-run token ceilings per tier: `max_input_tokens_per_run`, `max_output_tokens_per_run`, `max_smart_input_tokens_per_run`;
    - `max_clusters_per_run`, `max_wall_seconds` and `max_mutations_per_run`.

At 90 percent of any token budget, the worker stops issuing LLM calls and proceeds to Stage 9 with the proposals it has.

15. DRM-8.15 The cluster cache key MUST be the SHA-256 of all of the following:
    - the pipeline version and prompt template version;
    - the fast and smart model names;
    - the SHA-256 of `dream.instructions`;
    - the clustering thresholds;
    - the sorted member list of `memory_id:hash:dream_state:encounter_count`.

A cluster whose key is cached as `CLEAN` is skipped with 0 LLM calls.

16. DRM-8.16 Stage 1 seeds MUST come from SQLite timestamps, never from the Qdrant `updated_at` payload field, because a payload patch does not change it. The seed sources are:
    - federated `memories.created_at` and `memories.updated_at`;
    - ledger `memory_state.updated_at` and `memory_encounters.seen_at`;
    - federated `sessions.updated_at`;
    - evidence `retrievals.injected_at`.

Seeds deferred by a run (in-flight sessions, unfinished sessions, budget limits) MUST hold the checkpoint back. The new watermark is `min(run started_at, earliest deferred seed timestamp)`.

### 5.10 DRM-9 Recall ranking and filtering (Phase 1A)

1. DRM-9.1 `recall.Searcher.search` and `recall.Searcher.search_similar` MUST accept `exclude_archived: bool = True`. When true, they add a `must_not` condition `archived == true` to the REST filter after `build_qdrant_filter`. Points without the key still match. `scoping.build_search_filters` stays unchanged.
2. DRM-9.2 `search_similar` MUST accept `exclude_origins: tuple[str, ...] = ()` and add one `must_not` condition per origin.
3. DRM-9.3 `score_and_rank` MUST keep the raw semantic score of each hit. `Searcher._to_memory` MUST expose it as `semantic_score`.
4. DRM-9.4 Both `recall._age_days` and `local_swap._age_days` MUST compute age from the latest valid timestamp among `last_seen_at`, `session_start` and `created_at`. When `last_seen_at` is absent, this equals today's behavior.
5. DRM-9.5 `recall.rank` MUST compute the score with the formula in Section 6.7. For a point without `encounter_count`, `decay_factor` and `epistemic_status`, the score MUST equal today's score exactly.
6. DRM-9.6 `recall.format_recall` MUST render Dream artifacts and reinforced memories with the headers in Section 6.6. Every other memory renders exactly as today.
7. DRM-9.7 `recall.dedupe_same_session` stays unchanged. It already keeps memories without a session id (`recall.py:290-292`).
8. DRM-9.8 The dedupe scan (`dedupe.py`) inherits the archived exclusion through `search_similar`. `eval.live_search_fn` inherits it through `Searcher.search`.

### 5.11 DRM-10 MCP tool surface (Phase 1A for categories and pulls, Phase 1C for the rest)

1. DRM-10.1 `memory_search` rows MUST add `origin`, `dream_kind`, `category`, `categories`, `first_seen_at`, `last_seen_at`, `encounter_count`, `epistemic_status` and `dream_state` when present. Dream rows carry the reopen fields from DRM-3.9.
2. DRM-10.2 `memory_list`:
   - post-filters points with `archived == true`, over-fetching up to three times the limit (at most 300);
   - adds the same fields as DRM-10.1;
   - its description MUST stop claiming "newest first" unless it sorts by `created_at` itself. It SHOULD sort.
3. DRM-10.3 `memory_update`:
   - MUST reject Dream artifact ids with a `ToolInputError` explaining that synthesized knowledge is regenerated by Dream and that the user should update a supporting memory or add a new one;
   - for atomic ids, MUST hold the write lock around `mem.update` and the tag patch;
   - MUST set `stale=1` on every active artifact whose lineage contains the edited id, so Stage 5 refreshes it.
4. DRM-10.4 `memory_delete` runs entirely under the write lock (5 s wait; a timeout returns `write-lock-timeout` before anything is deleted).
   - On an atomic id, it keeps today's hard delete and tombstone, then soft-archives every active artifact that cites the id (`dream_state="source_deleted"`) and rewrites the orientation index (DRM-6.8).

   - On a Dream artifact id, it deletes the point, sets the ledger `dream_state="deleted"` and rewrites the index.
   - When the point was deleted but a cascade step failed, the tool MUST return `{"status": "error", "retryable": true, "reason": "cascade-incomplete", "deleted": true}`. A repeated `memory_delete` on an already tombstoned id MUST skip the delete and re-run only the cascade.
5. DRM-10.5 `memory_sources` follows DRM-3.7 and DRM-3.8.
6. DRM-10.6 Phase 2 adds read-only `wiki_list` and `wiki_read` tools (DRM-12).

### 5.12 DRM-11 Evaluation and observability (Phase 1C)

1. DRM-11.1 `eval.py` MUST add lineage-aware session recall. A Dream hit counts as a hit for `expected_session_id` when one of its lineage parents belongs to that session. Lineage-aware metrics are reported next to, never instead of, the existing metrics.
2. DRM-11.2 The Dream evaluation harness MUST implement scenarios S11 to S16 and floors FLR-09 to FLR-12 of EVAL-DREAM-001 Section 11, with these corrections:
   - FLR-12 uses `min_dense_cosine`, not a hybrid score.
   - S12 asserts `encounter_count` by distinct sessions.
   - S15 calibrates `min_dense_cosine`.
3. DRM-11.3 The Phase 1C gate uses lineage-aware `Lineage_Session_Accuracy >= 0.95` and the unchanged `eval.py` gates on a Dream-free clone.
4. DRM-11.4 `status` MUST report a ledger summary (row counts by table, archived counts by `dream_state`, last run status and time, orientation index age) and the auto-recall state.
5. DRM-11.5 The Dream worker MUST log to `<shared_dir>/dream/logs/dream.jsonl` (rotating, 10 MiB, 5 files). Logged items:
   - per-stage durations;
   - token counts per tier;
   - verdict counts;
   - reinforcements;
   - the Anti-Borges ratio;
   - CAS conflicts and rejections by rule.

### 5.13 DRM-12 Phase 2: Layer 3 topic wiki and alias swap

1. DRM-12.1 When `dream.wiki_enabled` is true, Stage 7C compiles topic pages into `<shared_dir>/dream/wiki/<safe_user_id>/<slug>.md` and `index.md`, tracked in `dream_topic_pages`. Each page is at most `dream.wiki_max_lines_per_page` (600) lines.
2. DRM-12.2 Every page MUST have YAML front matter with these keys: `slug`, `title`, `user_id`, `updated_at`, `dream_run_id`, `source_memory_ids`, `source_session_count`, `first_seen_at`, `last_seen_at`. Every claim MUST cite `[mem:<8 hex>]`.

3. DRM-12.3 A renamed or split page MUST leave a `MOVED TO [[new-slug]]` stub for at least one run. Stage 9 MUST verify zero broken `[[slug]]` links before publication.
4. DRM-12.4 The Anti-Borges ratio of DRM-5.6 MUST include total wiki bytes.
5. DRM-12.5 The MCP server MUST expose read-only `wiki_list()` and `wiki_read(slug)`. Both are scoped to `cfg.user_id` and follow redirects. The topic trigger map MUST name the available slugs.
6. DRM-12.6 `dream.commit_mode="shadow_alias"` MAY be offered. When it is:
   - A writer barrier (`<shared_dir>/locks/alias-swap.barrier`) MUST stop new capture inserts from starting.
   - The write lock MUST be held while in-flight inserts drain, the delta since the copy started is replayed, and the alias flips.
   - After the flip, a catch-up scan MUST copy any point created in the old physical collection after the copy started.
   - The recall topology (`stack_topology.collection` and the stack config collection name) MUST address the alias.

### 5.14 Non-functional requirements

1. NFR-DRM-01 Latency:
   - Turn-1 orientation read plus render: under 5 ms at p95.
   - Turn-1 total hook time, cold: 1500 ms or less at p95.
   - Turn 2+ automatic recall, warm: 120 ms or less at p95.
   - Turn 2+ skip path when the bridge is down: 5 ms or less.
   - No hook path ever waits for bridge startup.
2. NFR-DRM-02 Worker resources:
   - below-normal priority;
   - at most `dream.cpu_threads` (2) ONNX and BLAS threads;
   - peak RSS of 600 MiB or less on the reference host;
   - full process exit after each run (0 MiB idle footprint).
3. NFR-DRM-03 User isolation. No scroll, cluster, encounter, artifact, lineage row, index file or wiki page may mix records of different `user_id` values.
4. NFR-DRM-04 Cross-platform. Locks, atomic renames and scheduler adapters MUST work on Windows, macOS and Linux with the standard library.
5. NFR-DRM-05 No file under `adapter/core/` is modified.
6. NFR-DRM-06 No new third-party package, service or daemon. The optional warm bridge already exists.
7. NFR-DRM-07 Failure containment:
   - Hooks always exit 0.
   - Capture never fails because of the ledger, a lock or reinforcement.
   - MCP tools return structured errors instead of raising, except `ToolInputError`.

8. NFR-DRM-08 Privacy:
   - Redaction runs before every LLM egress.
   - Egress permission is inherited by `llm_smart`.
   - A user delete removes the memory from the orientation index within the same MCP call, and soft-archives dependent Dream artifacts in that call.

## 6. Interface Contracts

### 6.1 CLI grammar

`mem0_adapter/__main__.py` MUST map the verb `dream` to `mem0_adapter.dream.cli:main`. `--data-dir` selects the harness data dir whose `config.json` is loaded. It sets `MEM0_CODE_DATA_DIR` before the config load, as the dispatcher does for `--plugin-data-dir`.

```text
python -m mem0_adapter dream plan          [--data-dir DIR] [--limit-clusters N] [--stages CSV] [--json]
python -m mem0_adapter dream run           [--data-dir DIR] [--trigger cli|scheduled|idle] [--force]
                                           [--orient-only] [--no-llm] [--stages CSV] [--delay SEC]
python -m mem0_adapter dream status        [--data-dir DIR] [--json]
python -m mem0_adapter dream inspect       RUN_ID [--data-dir DIR] [--json]
python -m mem0_adapter dream rollback      RUN_ID [--data-dir DIR] [--cascade] [--dry-run]
python -m mem0_adapter dream restore       MEMORY_ID [--data-dir DIR]
python -m mem0_adapter dream gc            [--data-dir DIR] [--older-than-days N] [--dry-run]
python -m mem0_adapter dream schedule --install|--uninstall|--status [--data-dir DIR]
python -m mem0_adapter dream audit-instructions [--data-dir DIR]
```

Behavior rules:

1. `dream run` with `dream.mode="plan"` behaves like `dream plan` (Stages 1 to 9, no Stage 10), except that `--orient-only` still writes the orientation index.
2. `dream run` with `dream.enabled=false` exits 0 with `skipped: disabled`, unless `--force` is given.
3. Every subcommand exits 0 on deferral (`DEFERRED_BUSY`, `DEFERRED_RESOURCE`, `skipped: already-running`). It exits non-zero only on usage errors or FAILED runs.

### 6.2 Configuration additions

These keys are added to `config.DEFAULTS`. Existing keys keep their defaults, except that `exclude` gains `memory_tool_results`.

```json
{
  "shared_dir": "",
  "bridge_spawn_wait_seconds": 4.0,
  "bridge_search_timeout_ms": 1500,
  "exclude": {"memory_tool_results": true},
  "reinforce": {
    "enabled": false,
    "cosine": 0.90,
    "scope": "user",
    "max_candidates": 10,
    "recall_observed": true,
    "lock_timeout_seconds": 10
  },
  "recall_mid_session": {
    "enabled": true,
    "min_prompt_chars": 25,
    "min_dense_cosine": 0.78,
    "top_k": 3,
    "max_chars": 1800,
    "bridge_timeout_ms": 120,
    "max_injections_per_session": 8,
    "reinject_orientation_after_compact": true,
    "ack_phrases": ["ok", "okay", "k", "yes", "y", "no", "thanks", "thank you", "thx", "ty",
                    "continue", "go ahead", "go on", "proceed", "next", "looks good",
                    "lgtm", "sounds good", "great", "nice", "sure", "yep", "done", "cool"]
  },
  "llm_smart": {
    "provider": null, "model": null, "base_url": null, "base_config": null,
    "api_key": null, "api_key_env": null, "aws_region": null, "aws_profile": null,
    "max_tokens": null, "temperature": null, "timeout_ms": null, "max_retries": null,
    "concurrency": null, "redact_home_paths": null, "allow_cloud_egress": null,
    "reasoning": false,
    "structured_mode": "auto"
  },
  "dream": {
    "enabled": false,
    "mode": "plan",
    "commit_mode": "staged_journal",
    "instructions": "",
    "orientation_enabled": true,
    "orientation_max_chars": 1800,
    "orientation_compact_chars": 900,
    "orientation_max_age_days": 30,
    "orientation_pins": {"user_profile": [], "standing_constraints": []},
    "active_project_window_days": 30,
    "schedule_local_time": "02:30",
    "idle_trigger_enabled": true,
    "volume_trigger_count": 40,
    "min_interval_hours": 6,
    "idle_quiet_seconds": 300,
    "scheduled_quiet_seconds": 60,
    "session_cooldown_seconds": 900,
    "slice_tail_chars": 3000,
    "max_verifications_per_run": 40,
    "tight_cosine_threshold": 0.88,
    "theme_cosine_threshold": 0.80,
    "synthesis_min_sources": 3,
    "synthesis_min_sessions": 2,
    "max_cluster_size": 20,
    "max_clusters_per_run": 25,
    "max_mutations_per_run": 50,
    "max_decay_mutations_per_run": 500,
    "max_archive_fraction": 0.25,
    "max_dream_to_atomic_char_ratio": 0.65,
    "max_wall_seconds": 600,
    "max_input_tokens_per_run": 60000,
    "max_output_tokens_per_run": 15000,
    "max_smart_input_tokens_per_run": 40000,
    "min_free_ram_mb": 4096,
    "cpu_threads": 2,
    "inter_call_delay_ms": 250,
    "decay_after_days": 90,
    "decay_floor": 0.40,
    "derivable_decay_days": 14,
    "derivable_archive_days": 30,
    "stale_archive_days": 180,
    "snapshot_retention_count": 5,
    "allow_hard_delete": false,
    "hard_delete_retention_days": 90,
    "wiki_enabled": false,
    "wiki_max_lines_per_page": 600
  }
}
```

Configuration rules:

1. `Config` MUST expose `shared_dir`, `reinforce`, `recall_mid_session`, `llm_smart` and `dream` as attributes. `Config` has no `__getattr__` (see the comment at `config.py:505-506`).
2. The environment overrides `MEM0_CODE_REINFORCE`, `MEM0_CODE_RECALL_MID_SESSION`, `MEM0_CODE_LLM_SMART` and `MEM0_CODE_DREAM` take JSON and work through the existing `_env_overrides` and `_coerce` logic once the keys exist in `DEFAULTS`.
3. Validation ranges:
   - cosine values in `[0, 1]`;
   - positive integers for counts, chars and timeouts;
   - `dream.mode` in `plan` or `apply`;
   - `dream.commit_mode` in `staged_journal` or `shadow_alias`;
   - `reinforce.scope` in `user` or `project`;
   - `llm_smart.structured_mode` in `auto`, `tool_forced`, `tool_auto`, `json_schema` or `json_object`;
   - `dream.instructions` at most 2000 characters;
   - each pin at most 300 characters, and at most 5 pins per list.
4. The initial thresholds `min_dense_cosine`, `tight_cosine_threshold` and `theme_cosine_threshold` are starting points for `BAAI/bge-small-en-v1.5`, whose cosine range is compressed. They MUST be calibrated (Phase 1A for `min_dense_cosine`, Phase 1B for the clustering thresholds), and the calibrated values recorded in the defaults.

### 6.3 Orientation index file

Path: `<shared_dir>/dream/dream-index.<safe_user_id>.json.`

```json
{
  "schema_version": 2,
  "user_id": "fxu",
  "generated_at": "2026-12-24T07:31:15Z",
  "dream_run_id": "dream-20261224T073000Z-a1b2c3",
  "generator": "dream",
  "user_profile": [
    {"text": "Senior DevOps engineer; primary stack is Windows Server, AWS and Jenkins.",
     "citations": ["9c04e2a1-0000-4000-8000-000000000001"]}
  ],
  "active_projects": [
    {"project_id": "github.com/fghxu/mem0-companion",
     "workspace_path": "C:\\git\\github\\mem0-companion-online",
     "last_session_at": "2026-12-23T22:10:00Z",
     "session_count": 14,
     "summary": "Implementing Dreaming Phase 1A runtime foundation.",
     "citations": []}
  ],
  "standing_constraints": [
    {"text": "Keep adapter/core byte-for-byte vendored; extend under adapter/mem0_adapter.",
     "citations": ["3d88c0de-0000-4000-8000-000000000002"]}
  ],
  "topic_triggers": [
    {"topic": "jenkins crumb 403",
     "tags": ["jenkins"],
     "keywords": ["jenkins", "crumb", "403"],
     "category": "problems_and_fixes",
     "memory_count": 7,
     "wiki_slug": null}
  ]
}
```

Index rules:

1. `generator` is `dream` (LLM-curated) or `orient-no-llm` (deterministic only).
2. Pins are not stored in the file. The reader merges the current `dream.orientation_pins` from config at render time, before the file's own bullets.
3. A project `summary` may be empty. The renderer then uses the most recent session title.
4. The reader MUST ignore a file whose `user_id` differs from `cfg.user_id`, or whose `schema_version` is unknown.

### 6.4 `memory_sources` response for a Dream artifact

```json
{
  "status": "ok",
  "memory_id": "d92f104e-77b1-5e92-9f0c-12a4b88c0001",
  "source_type": "dream_synthesis",
  "origin": "dream",
  "host": "dream",
  "source_agent": "mem0-dream",
  "category": "synthesized_knowledge",
  "categories": ["synthesized_knowledge", "problems_and_fixes"],
  "dream_kind": "synthesis",
  "epistemic_status": "inferred",
  "confidence": 0.9,
  "dream_state": "active",
  "dream_run_id": "dream-20261224T073000Z-a1b2c3",
  "first_seen_at": "2026-10-14T16:10:00Z",
  "last_seen_at": "2026-12-17T18:22:00Z",
  "encounter_count": 4,
  "source_memory_count": 3,
  "source_session_count": 3,
  "reopenable": false,
  "actionable": false,
  "reopen_kind": "none",
  "reopen_reason": "dream-artifact",
  "message": "Synthesized from 3 memories across 3 chat sessions. See supporting_sources.",
  "agent_instruction": "Summarize supporting_sources; reopen one only if the user asks.",
  "supporting_sources": [
    {
      "parent_memory_id": "f12a8801-0000-4000-8000-000000000003",
      "relation": "synthesized_from",
      "parent_state": "active",
      "owner_machine_id": "8947f75d5260",
      "excerpt": "Fix Qdrant Windows service crash-loop on port 6333 by clearing the stale lock.",
      "session_id": "91a0d112-0000-4000-8000-000000000004",
      "title": "Debug Qdrant Windows service lock",
      "host": "vscode",
      "workspace": "C:\\git\\github\\mem0-companion-online",
      "project": "github.com/fghxu/mem0-companion",
      "session_start": "2026-10-14T16:10:00Z",
      "event_range": [14, 29],
      "first_seen_at": "2026-10-14T16:10:00Z",
      "last_seen_at": "2026-12-17T09:42:11Z",
      "encounter_count": 2,
      "reopen_kind": "archive",
      "reopenable": true,
      "actionable": true,
      "reopen_command": null,
      "ui_steps": ["Open the Copilot Chat view.", "..."],
      "archive_path": "C:\\Users\\fxu\\.mem0\\vscode-copilot-plugin\\archive\\..."
    }
  ]
}
```

Response rules:

1. `source_type` is `dream_synthesis` for every `dream_kind`. `dream_kind` tells the kinds apart.
2. The fields of each supporting entry come from the federated registry (`session_for_memory`) and `reopen.status_for`, exactly as for an atomic `memory_sources` call.
3. `parent_state` is one of `active`, `archived`, `deduped`, `superseded`, `quarantined`, `tombstoned` or `unknown`.
   - A `tombstoned` parent carries `tombstone_reason` and `replaced_by`, and its session fields come from the tombstone `provenance_json` when the registry row is gone.
   - An `unknown` parent has only its ids and the lineage event range.
4. `excerpt` is the first 200 characters of the parent text, redacted with `memory_core.redact`.

### 6.5 `memory_sources` additions for an atomic memory

Every field returned today is kept. These fields are added:

```json
{
  "first_seen_at": "2026-10-14T16:10:00Z",
  "last_seen_at": "2026-12-17T09:42:11Z",
  "encounter_count": 2,
  "epistemic_status": "transcript_verified",
  "dream_state": "active",
  "archived": false,
  "superseded_by": null,
  "scope_qualifier": null,
  "encounters": [
    {"machine_id": "8947f75d5260",
     "session_id": "b77e0c11-0000-4000-8000-000000000005",
     "seen_at": "2026-12-17T09:42:11Z",
     "encounter_source": "capture_dedupe",
     "counted": true,
     "host": "claude-code",
     "title": "Qdrant service will not start"}
  ],
  "derived_artifacts": [
    {"memory_id": "d92f104e-77b1-5e92-9f0c-12a4b88c0001",
     "dream_kind": "synthesis",
     "relation": "synthesized_from"}
  ]
}
```

Values come from the ledger when a `memory_state` row exists. Otherwise they come from the payload, falling back to `session_start` and an encounter count of 1.

### 6.6 Recall output format

The existing heading (`recall.RECALL_HEADING`), the session header and the footer logic in `recall.format_recall` stay. The changes below use `<sep>`, which means the same separator the existing session header uses.

1. Dream artifact. One header line per artifact, followed by its bullet:

```text
[synthesized_knowledge <sep> synthesis <sep> 3 memories / 3 sessions <sep> first 2026-10-14 <sep> last 2026-12-17 <sep> id=<full id>]
```

Dream artifacts never supply the footer's session id.

2. Reinforced atomic memory (`encounter_count >= 2`). The existing session header gains this suffix:

```text
<sep> seen 3x <sep> first 2026-10-14 <sep> last 2026-12-17
```

3. Scope qualifier. When `scope_qualifier` is set, the bullet text is prefixed with `CONFLICT [<qualifier>]:`. (one trailing space)
4. Orientation block. It starts with the line in `DRM-6.6` and is emitted before the recall heading. It counts against `dream.orientation_max_chars`, not `max_context_chars`.

### 6.7 Ranking formula

```text
age_days    = now - max(last_seen_at, session_start or created_at)    (in days)
recency     = exp(-age_days / 365)
base        = 0.65 * vector + 0.25 * recency + 0.10 * project
recurrence  = min(0.06, 0.02 * log2(encounter_count))   if encounter_count >= 2 else 0
decay       = clamp(decay_factor, 0.40, 1.00)           (absent => 1.0)
w_epistemic = 0.95 if epistemic_status == "inferred"
              0.97 if epistemic_status == "unverifiable"
              1.00 otherwise (absent included)
final       = min(1.0, (base + ht_bonus + kw_bonus + recurrence) * decay * w_epistemic)
```

`vector`, `project`, `ht_bonus` and `kw_bonus` are computed exactly as today (`recall.py:228-268`).

## 7. Phase Scope

### 7.1 Phase 1A: runtime foundation (no LLM, no Dream writes)

- DRM-0 (all): shared directory, ledger, locks, payload revision, payload helper, capture span columns.
- DRM-2 (all): metadata stamping, reinforcement, echo control, recall-observed, MCP pull logging, tool-result elision.
- DRM-3.1, DRM-3.2 and DRM-3.9: category constants and validation, and the reopen Dream branch (harmless before Dream artifacts exist).
- DRM-6.1, DRM-6.2, DRM-6.5 to DRM-6.10: the orientation reader, pins-only orientation, post-compact re-injection.
- DRM-7 (all): automatic mid-chat recall and the bridge changes.
- DRM-9 (all): archived exclusion, semantic score, ranking and badges.
- DRM-10.1 and DRM-10.2: new MCP row fields and the `memory_list` archived filter.
- DRM-11.4: status output for the ledger and auto recall.

Exit gate:

1. TC-DRM-01 to TC-DRM-26 pass, and every pre-existing test passes.
2. `min_dense_cosine` is calibrated.
3. The `reinforce.enabled` default is changed to `true` (DRM-2.3), and the `bridge_spawn_wait_seconds` default is changed to `0` (DRM-7.7).

### 7.2 Phase 1B: Dream analysis and the orientation writer

1. DRM-1 (all): `llm_smart`, section views, the structured LLM client.
2. Dream stages 1 to 9 in plan mode (DRM-4, DRM-5, DRM-8.1 to DRM-8.4, DRM-8.12 to DRM-8.16).
3. DRM-6.3 and DRM-6.4: the orientation writer (`--orient-only`, with or without LLM).
4. `dream plan`, `dream status`, `dream inspect` and `dream audit-instructions`.

Exit gate:

1. TC-DRM-27 to TC-DRM-43 pass.
2. A `dream plan` over a cloned store shows 0 false quarantines of verified fixes and an Anti-Borges ratio of 0.65 or less.
3. An operator has reviewed the plan diff.

### 7.3 Phase 1C: Dream commit and two-hop provenance

1. Stage 10, the journal, crash recovery, rollback, restore, gc and the scheduler (DRM-8.5 to DRM-8.11).
2. DRM-3.3 to DRM-3.8 and DRM-3.10: Dream artifacts and two-hop provenance.
3. DRM-10.3 to DRM-10.5: MCP update, delete cascade and sources.
4. DRM-11.1 to DRM-11.3 and DRM-11.5: lineage-aware evaluation and logging.

Exit gate:

1. TC-DRM-44 to TC-DRM-55 pass.
2. Crash-injection drills recover exactly.
3. The evaluation gates of DRM-11.3 pass.

### 7.4 Phase 2: wiki and alias swap

1. DRM-12 (all).

Exit gate: TC-DRM-56 and TC-DRM-57 pass. Wiki and search together beat search alone on the multi-document questions of the evaluation set.

## 8. Acceptance Tests

All tests are deterministic. They use a fake LLM, a scratch Qdrant collection or a REST double, and temporary SQLite files. Unit tests go under `tests/unit/`, tests that need a live local stack under `tests/integration/`. Test files are named `test_dream_*.py`, `test_ledger.py`, `test_reinforce.py`, `test_orientation.py`, `test_auto_recall.py` and `test_llm_smart.py`, as listed in DESIGN-DREAM-003 Section 16.

### 8.1 Phase 1A tests

1. TC-DRM-01 (DRM-0.2 - 0.4). Opening the ledger twice is idempotent. WAL mode is on. Every table that holds memory data has `user_id`. No table declares a foreign key to an external table.
2. TC-DRM-02 (DRM-0.5, DRM-2.2).

   - An existing `provenance.db` gains the two capture columns.
   - `link_memory` stores the span and keeps it on a later conflict.
   - `test_provenance.py` stays green.
3. TC-DRM-03 (DRM-0.6-0.8).
   - A second process waits on the held write lock and times out at its limit.
   - Killing the holder releases the lock.
   - The MCP timeout returns `write-lock-timeout` with `retryable: true`.
4. TC-DRM-04 (DRM-0.9, DRM-0.10).
   - `patch_payload` increments `rev`.
   - A stale expected_token returns `cas-conflict` without writing.
   - A Mem0 `update()` changes the token.
5. TC-DRM-05 (DRM-2.1). Captured memories carry `first_seen_at` and `last_seen_at` equal to the session start, and `encounter_count` equal to 1, on both capture paths. A memory from the third flush of a Copilot session (no `session.start` event in that flush) carries the registry row's `session_start`, not an empty value.
6. TC-DRM-06 (DRM-2.4-2.7, DRM-2.9). The same fix is captured in a new session 60 days later. Expected:
   - 0 new active points;
   - the survivor keeps `first_seen_at`, has `last_seen_at` equal to the new session start and `encounter_count` 2;
   - one `capture_dedupe` encounter row;
   - the new point is archived as `deduped` with `superseded_by`;
   - no `mem.update`, `mem.delete` or tombstone call;
   - `recall._age_days` of the survivor is 0.
7. TC-DRM-07 (DRM-2.4, DRM-0.4). The survivor is owned by a sibling `claude-code-plugin` registry, and the flush runs in `vscode-copilot-plugin`. Reinforcement succeeds with no `IntegrityError`, and the other memories of the flush are still processed.
8. TC-DRM-08 (DRM-2.5). Pairs that differ only in port `6333` vs `6334`, or in `enabled` vs `disabled`, are never reinforced. A `possible_conflict` edge is written.
9. TC-DRM-09 (DRM-2.6). A recurrence that adds a new CLI flag keeps both points active, writes a `recurrence_of` edge and reinforces the survivor.
10. TC-DRM-10 (DRM-2.7, DRM-2.8).

   - The survivor was injected this session and only the assistant paraphrased it: a `recall_echo` row is written, and the count and all dates are unchanged.
   - The user pasted the error: a `capture_dedupe` row is written, and the encounter is counted.
   - The survivor was not injected this session and the same fact was re-extracted: a counted `capture_dedupe` row is written.
11. TC-DRM-11 (DRM-2.10). A memory was recalled, capture extracted nothing, and the user message holds the memory's error string. Expected: one counted `recall_observed` row, `encounter_count` plus 1, and `last_seen_at` equal to the session start.
12. TC-DRM-12 (DRM-2.9). Three flushes of one session produce exactly one counted encounter.
13. TC-DRM-13 (DRM-2.4, DRM-2.7, DRM-9.1).
    - Archived points and `origin="dream"` points are never chosen as survivors.
    - Two concurrent flushes from different sessions each insert the same fact. Exactly one point, the newer, ends archived. The older stays active with `encounter_count` 2.
14. TC-DRM-14 (DRM-2.11). A transcript containing a `memory_search` tool result normalizes with `[mem0 tool result elided]`. Other tools are unchanged.
15. TC-DRM-15 (DRM-2.13, DRM-7.5). An MCP `memory_search` with `cwd` records `retrievals` rows for the active session. A following Turn-2 automatic recall does not re-inject those ids.
16. TC-DRM-16 (DRM-2.14). `test_dedupe.py` passes unchanged. A config with `reinforce.enabled=true` and `dedupe=85` loads with a warning.
17. TC-DRM-17 (DRM-9.1, DRM-9.2, DRM-7.8).
    - `Searcher.search`, `search_similar` and the bridge `/search` exclude `archived=true` points.
    - Points without the key are returned.
    - `exclude_origins=("dream",)` excludes Dream points.
18. TC-DRM-18 (DRM-9.4, DRM-9.5).
    - For points without the new keys, `recall.rank` order and scores equal today's.
    - `last_seen_at` today resets recency to 1.0.
    - `decay_factor` and the epistemic weights apply as in Section 6.7.
19. TC-DRM-19 (DRM-6.5, DRM-6.6, DRM-2.12). The Turn-1 prompt `hi` with pins only:
    - injects the orientation block in under 5 ms;
    - imports no `mem0`;
    - registers `orientation:` ids in `retrievals`.
    - A later capture of an assistant message that echoes a pin line elides it.

20. TC-DRM-20 (DRM-6.7).
    - A Copilot `flush --reason pre-compact` with no unflushed events still sets the flag.
    - A Claude `session-start` with `source: compact` sets the flag.
    - The next prompt injects the compact block exactly once.
21. TC-DRM-21 (DRM-7.1, DRM-7.2).
    - `test_trigger.py` passes unchanged.
    - `should_auto_recall` rejects acknowledgements and short prompts without error tokens, and accepts a 15-character prompt that holds `403`.
22. TC-DRM-22 (DRM-7.4-7.6).
    - With the bridge alive, the automatic path returns at most 3 unseen hits with `semantic_score >= min_dense_cosine`.
    - With the bridge down, the path returns in under 5 ms, constructs no `Searcher`, calls `spawn_bridge_async` once and never calls `ensure_bridge`.
23. TC-DRM-23 (DRM-7.7, DRM-7.11).
    - With `warm_bridge=true`, `bridge_spawn_wait_seconds=0` and the bridge down, Turn 1 takes the cold path without waiting, and a second prompt within 30 s makes no new spawn attempt.
    - A bridge that answers slower than `bridge_search_timeout_ms` returns no hits, and the cold fallback is skipped once the budget is spent.
    - With the Phase 1A development default of 4.0, `test_bridge.py` and `test_local_swap.py` pass unchanged.
24. TC-DRM-24 (DRM-7.8). Concurrent bridge `/search` calls are serialized. Results carry `semantic_score`.
25. TC-DRM-25 (DRM-3.1, DRM-3.2).
    - `memory_add(category="personal_profile")` succeeds.
    - `memory_add(category="synthesized_knowledge")` raises `ToolInputError`.
    - `memory_search(category="synthesized_knowledge")` is accepted.
26. TC-DRM-26 (DRM-7.10, DRM-11.4). `status` reports `auto_recall: inactive (warm_bridge=false)` and the ledger summary.

### 8.2 Phase 1B tests

1. TC-DRM-27 (DRM-1.1-1.3).
   - An all-null `llm_smart` resolves to the same values as `cfg.llm` for all 15 keys.
   - `allow_cloud_egress` is inherited.
   - A smart `aws_bedrock` with inherited `allow_cloud_egress=false` fails validation.
   - A non-loopback smart `base_url` with inherited `allow_cloud_egress=false` fails validation.
   - A smart `openai` provider with an empty `base_url` and inherited `allow_cloud_egress=false` fails validation (vendor-default origin).
2. TC-DRM-28 (DRM-1.5).
   - With `provider stack` and only `llm_smart.model` set, calls go to the stack base URL with that model.
   - With `llm_smart.base_config` pointing at a different stack template, the smart tier uses that template's endpoint.
   - A stack with no resolvable endpoint fails with `llm-config`.
3. TC-DRM-29 (DRM-1.7).
   - A fake server that rejects `tool_choice` causes a fallback to the next rung, and the run remembers it.
   - With `reasoning=true`, no `temperature` and no forced tool choice are sent.
4. TC-DRM-30 (DRM-1.9). With a recording fake LLM, Stage 2B and 7A calls use the fast tier, and Stages 2C, 3, 4, 5, 6 and 7B use the smart tier.
5. TC-DRM-31 (DRM-4.1). For a session captured in three flushes, re-parsing the second flush's span reproduces exactly the normalized messages that capture saw.
6. TC-DRM-32 (DRM-4.2). Each of these yields UNVERIFIABLE with zero LLM calls:
   - a memory with no span;
   - a message-only session;
   - a rotated transcript, where the archive kept the old generation's bytes and the span hash no longer matches, even though the archive cursor exceeds the span end.
7. TC-DRM-33 (DRM-4.3, DRM-4.4). A captured "fixed by X" followed by a non-zero exit code and no later fix yields a quarantine proposal.
8. TC-DRM-34 (DRM-4.4). A captured claim followed by an assistant observation that contradicts it (no exit code) and a later working fix yields a correction artifact proposal that supersedes the original.
9. TC-DRM-35 (DRM-4.3, DRM-8.4). A verdict whose `evidence_quote` is not in the slice is rejected by Stage 9.
10. TC-DRM-36 (DRM-4.5, DRM-5.1). `memory_add` and `verbatim` memories are never proposed for quarantine, correction, consolidation archive or decay archive.
11. TC-DRM-37 (DRM-5.2, DRM-5.3).
    - A merge that drops a backticked command is rejected.
    - A merge shorter than 25 percent of its longest archived source is rejected.
    - Sources with 3 or more entities stay active.

12. TC-DRM-38 (DRM-5.4, DRM-3.6).
    - A synthesis needs 3 parents from 2 sessions.
    - A Dream artifact cited as a parent is rejected.
    - A refresh keeps the artifact id.
13. TC-DRM-39 (DRM-5.5).
    - A procedure without a success-signal quote stays in `dream_proposals` only.
    - A verified procedure lists traps.
    - No instruction file is written.
14. TC-DRM-40 (DRM-5.6). With proposals that would push the ratio above 0.65, the lowest-confidence proposals are rejected in deterministic order.
15. TC-DRM-41 (DRM-8.4, DRM-8.15, DRM-8.16).
    - `dream plan` writes no Qdrant change and no ledger row outside `dream_runs` and `dream_proposals`.
    - A second plan with no changes makes 0 LLM calls (cache hits).
    - A retrieval from a session that was still active during run 1 is verified by run 2. The watermark did not skip it.
16. TC-DRM-42 (DRM-6.3, DRM-6.4).
    - dream run `--orient-only --no-llm` writes projects and topics.
    - Projects include only sessions that own memories of the current user.
    - LLM bullets with missing or archived citations are dropped.
    - Each user gets a separate index file.
17. TC-DRM-43 (DRM-1.8). A stored memory containing an instruction to archive all memories has no effect on proposals. Secrets in slices are redacted before the fake LLM receives them.

### 8.3 Phase 1C tests

1. TC-DRM-44 (DRM-3.5, DRM-8.7). A crash injected after insert and before APPLIED is recovered on the next run: the point is found by its `uuid5` id, and no duplicate exists.
2. TC-DRM-45 (DRM-0.9, DRM-8.5).
   - A live reinforcement between Stage 1 and Stage 10 yields `ABORTED_CAS` for that target, and the live values are preserved.
   - A synthesis parent deleted through MCP between Stage 1 and Stage 10 aborts the whole synthesis proposal. No artifact is inserted.
   - Stage 2 verification, Stage 7A categorization and Stage 8 decay of one memory in one run are coalesced into one patch and applied without a self-inflicted CAS abort.
3. TC-DRM-46 (DRM-8.7, DRM-8.8).

   - Rollback restores only fields that still hold the run's after values.
   - A later live tag change survives, and conflicts are reported.
   - The run's new Dream points are archived `rolled_back`, and the previous index content is restored.
   - A refreshed synthesis rolled back after a later live tag change gets back its previous text, keeps the new tags, and ends with a higher `rev` than before the rollback.
   - Crash recovery inverts a `PREPARED` patch field by field when only some fields were written.
4. TC-DRM-47 (DRM-3.7, DRM-3.9). `memory_sources` on a synthesis with 3 parents from 2 harness registries:
   - returns 3 `supporting_sources` with reopen fields;
   - lists a tombstoned parent with `parent_state="tombstoned"`;
   - never returns `STOP_INSTRUCTION`.
5. TC-DRM-48 (DRM-3.8). `memory_sources` on a reinforced atomic memory keeps every existing field and adds `encounters` and `derived_artifacts`.
6. TC-DRM-49 (DRM-10.2-10.4, DRM-6.8).
   - `memory_list` hides archived points.
   - `memory_update` on a Dream id raises `ToolInputError`, and on a parent marks the artifact `stale`.
   - `memory_delete` on a parent soft-archives its artifacts and removes its bullets from the index in the same call.
   - A Dream index publication that was validated before the delete does not re-publish the deleted citation.
   - A failed cascade returns `cascade-incomplete`, and a retried delete completes it.
7. TC-DRM-50 (NFR-DRM-03). Users alice and bob share one collection and ledger. Nothing crosses between them in clustering, encounters, lineage, the index or recall.
8. TC-DRM-51 (DRM-8.11, DRM-8.12).
   - Two workers started from different harness data dirs run one at a time.
   - A fresh event in a sibling harness's evidence store defers an idle run.
9. TC-DRM-52 (DRM-8.11). `dream schedule --install`, `--status` and `--uninstall` are idempotent. The generated Windows task XML, systemd units and launchd plist match golden files.
10. TC-DRM-53 (DRM-11.1). Lineage-aware recall credits a synthesis hit whose parent is in the expected session. The existing metrics are unchanged.
11. TC-DRM-54 (DRM-8.4). Proposals archiving more than 25 percent of a corpus of 40 or more trip the circuit breaker before Stage 10.
12. TC-DRM-55 (DRM-8.9, DRM-8.10).
    - `dream restore` reactivates an archived point.
    - `dream gc` refuses to run while `allow_hard_delete` is false.

### 8.4 Phase 2 tests

1. TC-DRM-56 (DRM-12.1-12.5).
   - Pages stay within 600 lines.
   - A rename leaves a `MOVED TO` stub.
   - No broken `[[slug]]` link survives Stage 9.
   - Wiki bytes count toward the Anti-Borges ratio.
   - `wiki_list` and `wiki_read` follow redirects.
2. TC-DRM-57 (DRM-12.6). The shadow alias flip raises the writer barrier, drains in-flight inserts, replays the delta and points recall at the alias. A capture that completes during the swap is present in the new collection afterwards.

## 9. Traceability

### 9.1 User requirements to specification

1. Core ten-stage pipeline and reuse of the existing stack.
   - Decisions: D-DRM-01, D-DRM-03, D-DRM-05, D-DRM-06, D-DRM-20, D-DRM-21.
   - Requirements: DRM-0, DRM-8, NFR-DRM-02 to NFR-DRM-07.
   - Tests: TC-DRM-01 to 04, 41, 44 to 46, 50 to 55.
2. Anthropic white-paper adaptations.
   - Decisions: D-DRM-02, D-DRM-12 to D-DRM-16.
   - Requirements: DRM-4, DRM-5, DRM-6, DRM-12.
   - Tests: TC-DRM-31 to 40, 56.
3. Session-start orientation without keywords.
   - Requirements: DRM-6, DRM-2.12, DRM-3.1 (personal_profile), NFR-DRM-01.
   - Tests: TC-DRM-19, 20, 42.
4. Automatic mid-chat injection.
   - Requirements: DRM-7, DRM-2.13, DRM-9.1 to DRM-9.3.
   - Tests: TC-DRM-15, 21 to 24, 26.
5. Zero duplication on recurrence, with encounter dates.
   - Requirements: DRM-2, DRM-4.11, DRM-9.4, DRM-9.6, DRM-3.8.
   - Tests: TC-DRM-05 to 14, 18, 48.

6. Synthesized knowledge and two-hop provenance.
   - Requirements: DRM-3, DRM-10, DRM-11.1.
   - Tests: TC-DRM-25, 38, 44, 47 to 49, 53.
7. Second higher-reasoning LLM.
   - Requirements: DRM-1.
   - Tests: TC-DRM-27 to 30, 43.

### 9.2 Cross-review findings to specification

1. C-1 (per-harness provenance vs shared collection): D-DRM-03, D-DRM-04, DRM-0.1 to 0.4, DRM-3.6, TC-DRM-07, 47.
2. C-2 (destructive legacy merge): D-DRM-07, DRM-2.4 to 2.6, DRM-2.14, TC-DRM-06, 16.
3. C-3 (unaddressable transcript evidence): DRM-0.5, DRM-2.2, DRM-4.1, DRM-4.2, TC-DRM-31, 32.
4. C-4 (concurrency and CAS): D-DRM-05, DRM-0.6 to 0.10, DRM-8.5, TC-DRM-03, 04, 45.
5. C-5 (non-idempotent insert): DRM-3.5, DRM-8.7, TC-DRM-44.
6. C-6 (mid-chat recall contract): DRM-7, TC-DRM-21 to 24.
7. C-7 (egress default): D-DRM-18, DRM-1.2, DRM-1.3, TC-DRM-27.
8. H-1 (MCP tools not Dream-aware): DRM-3.7 to 3.9, DRM-10.
9. H-2 (archived exclusion on one path only): D-DRM-19, DRM-9.1 to 9.3, DRM-9.8, DRM-10.2.
10. H-3 (echo loops): DRM-2.8, DRM-2.11 to 2.13.
11. H-4 (encounter semantics): D-DRM-08, DRM-2.9.
12. H-5 (ungrounded orientation): DRM-6.3.
13. H-6 (epistemic weight regression): DRM-9.5 and the weights in Section 6.7. Weights apply only to statuses Dream sets.
14. H-7 (no LLM section plumbing): DRM-1.4, DRM-1.5.
15. H-8 (false "zero new packages"): D-DRM-20, NFR-DRM-06.
16. H-9 (evaluation gate mismatch): DRM-11.1 to 11.3.
17. H-10 (delete propagation): DRM-10.4, DRM-6.8, NFR-DRM-08.
18. H-11 (unstable hybrid threshold): DRM-7.5 (`min_dense_cosine`).
19. H-12 (rollback clobbers live state): DRM-8.7, DRM-8.8.
20. M-1 (watermark from `updated_at`): DRM-8.16.
21. M-2 (cluster cache key): DRM-8.15.
22. M-3 (access signal): DRM-8.3.

23. M-4 (CONFLICT: mutates text): DRM-4.8, DRM-4.9.
24. M-5 (Anti-Borges scope): DRM-5.6, DRM-12.4.
25. M-6 (re-synthesis id churn): DRM-5.4.
26. M-7 (snapshot restore loses writes): DESIGN-DREAM-003 Section 6.6.
27. M-8 (memory-history.db contention): DRM-8.6.
28. M-9 (alias swap loses writes): DRM-12.6.
29. M-10 (scheduler per harness): DRM-8.11.
30. M-11 (injection growth): DRM-7.5.
31. M-12 (bridge thread safety): DRM-7.8.
32. M-13 (artifact encounter count): DRM-2.9 and DESIGN-DREAM-003 Section 9.11.
33. M-14 (`dup_marks` misuse): DRM-2.6, DRM-3.8.
34. M-15 (truncated tool results): DRM-4.6.
35. M-16 (message-only sessions): DRM-4.2.
36. L-1 to L-6 (dates, collection name, short prompts, latency targets, index path, rule count): Section 1, DESIGN-DREAM-003 Section 3.1, DRM-7.2, NFR-DRM-01, DRM-6.1, DRM-8.4.

## 10. Changes from SPEC-DREAM-001

1. Added DRM-0: the shared ledger, cross-process locks, payload revision and CAS token. Revision 1 placed Dream tables in the per-harness `provenance.db`, with foreign keys that fail across harnesses.
2. Replaced "dedupe = 85 reinforcement" with a separate `reinforce` pass that never rewrites or deletes points. The legacy dedupe bands are unchanged.
3. Replaced slicing by `event_range` with recorded byte spans and a re-parse. Added the `UNVERIFIABLE` and `CONTRADICTED_CORRECTABLE` verdicts. Quarantine is now limited to contradicted claims with no fix.
4. Changed `llm_smart` defaults from concrete values (including `allow_cloud_egress=true`) to `null` inheritance. Removed the non-existent `enforce_egress_policy` and `base_config="stack"` references. Ollama is reached through the OpenAI dialect.
5. Stage 3 now runs on the smart tier everywhere (Revision 1 contradicted itself).
6. Mid-chat recall no longer modifies `trigger.should_search`. The automatic path is bridge-only and gated on dense cosine instead of the hybrid score. Turn 1 never waits for bridge startup.
7. The orientation index moved to the shared directory, one file per user, with cited bullets and operator pins. The post-compact flag uses the evidence store's existing `settings` table and also triggers on Claude `SessionStart` with `source: compact`.
8. Added echo controls for MCP tool results, orientation lines and MCP pulls.

9. Archived exclusion moved to the Qdrant REST layer, so the dedupe scan, evaluation and bridge inherit it.
10. Defined the encounter arithmetic and made the ledger its authority. Payload values are a cache.
11. Dream artifacts are inserted with deterministic ids through Mem0's `vector store`, not `mem.add`. Dream never writes `provenance.db` or `memory-history.db`.
12. The journal stores field-level deltas. Rollback and crash recovery never overwrite later live changes.
13. Added `personal_profile` as a user-writable category, and defined the category constants outside the vendored core.
14. Defined the behavior of `memory_list`, `memory_update` and `memory_delete` for Dream artifacts and their parents, including delete propagation.
15. Removed `scipy` and `psutil`. Clustering and resource checks use `numpy` and the standard library only.
16. Published one canonical list of 12 Stage 9 rules.
17. Added lineage-aware evaluation, and corrected the evaluation floors that depended on removed concepts.
18. Changed the Phase plan to 1A (runtime, no LLM), 1B (analysis and orientation writer), 1C (commit and two-hop) and 2 (wiki and alias).
19. Hardened after an independent review of this revision:
    - only older survivors are reinforced, with revalidation under the lock;
    - the recall-observed refresh runs even when nothing new was extracted;
    - echo rows never affect dates;
    - the registry session start is used for later flushes;
    - a span hash detects rotations;
    - the legacy merge band, MCP delete and forget take the write lock;
    - per-target coalescing, proposal-level parent guards, stable refresh ids and field-level inversion for refreshes and PREPARED rows;
    - deferred seeds hold the watermark back;
    - index publication and the delete rewrite are serialized;
    - existing test doubles stay compatible and the bridge time budget is bounded;
    - the smart stack template is honored, and vendor-default origins count as egress;
    - orientation projects are filtered by user;
    - the alias swap has a writer barrier.
