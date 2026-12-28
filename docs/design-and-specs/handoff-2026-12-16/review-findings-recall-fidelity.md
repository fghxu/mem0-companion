# Review findings — `recall-fidelity-harness-parity-spec.md`

**Reviewed:** 2026-12-16
**Spec:** `C:\git\mem0-companion\img\new-design\recall-fidelity-harness-parity-spec.md`
**Purpose:** list spec/code mismatches, underspecified details, and proposed resolutions so a second agent can confirm or challenge them before implementation.

The document was checked against the current `C:\git\mem0-companion` tree and the installed VS Code Copilot API Gateway extension (`suhaibbinyounis.github-copilot-api-vscode-2.15.2`). The per-image OCR `.md` files under `img/new-design/` match the compiled spec, so the findings below are **not OCR artifacts**.

---

## 1. Confirmed spec/code mismatches (blockers if followed literally)

### 1.1 Gateway method name is wrong
- **Spec (GW-4 in §6.2, §7.2):** calls `this.anthropicMessagesToLlmMessages(...)` and says it already exists on the gateway class. *(Note: the root-cause table RC-9 at spec line 86 already spells it correctly as `anthropicMessagesToLmMessages`; only §6.2 GW-4 and §7.2 carry the double-`l` typo and should be corrected.)*
- **Actual installed bundle (`dist/extension.js`):** the method is `anthropicMessagesToLlmMessages`? **No** — the real identifier is **`anthropicMessagesToLmMessages`** (single `l`).
- **Evidence:** searching the 2.15.2 bundle for `anthropicMessagesToLlmMessages` returns `False`; `anthropicMessagesToLmMessages` returns `True` and appears at offset ~1325050.
- **Proposed resolution:** use `this.anthropicMessagesToLmMessages(normalizedMessages)` everywhere in generated patches and tests. Keep a fallback/clear error if a future gateway version renames it.

### 1.2 `tool_id_fn` alias regex does not match the installed bundle
- **Spec (`extract_aliases`):** regex `([A-Za-z0-9_$]+)\([A-Za-z0-9_$]+\.callId,\(\(\)=>`.
- **Actual bundle:** inside `processAnthropicMessages` the code is `... oB(j.callId,()=>`...` (one open paren after the comma), not `,(()=>`. The streaming method `processStreamingAnthropicMessages` has a parallel occurrence `oB(ot.callId,()=>` (same `oB` identifier, different local variable name).
- **Evidence:** Python `re.search` with the spec regex over the 2.15.2 bundle returns `False`; `'oB(j.callId,()=>' in bundle` returns `True`; both occurrences were located (`oB(j.callId,()=>` in `processAnthropicMessages`, `oB(ot.callId,()=>` in `processStreamingAnthropicMessages`).
- **Proposed resolution:** accept both forms, e.g. `([A-Za-z0-9_$]+)\([A-Za-z0-9_$]+\.callId,\s*\(?\(\)\s*=>`, or a slightly broader call-id anchor. Add tests for both `,()=>` and `,(()=>`.

### 1.3 Transcript class name is wrong
- **Spec (HP-3):** says return `TranscriptMatch(path, "claude-code")`.
- **Actual code (`adapter/mem0_adapter/transcript.py`):** class is `TranscriptRef(path, kind, session_id)`.
- **Proposed resolution:** return `TranscriptRef`; update `TRANSCRIPT_KINDS` to include `"claude-code"` and `"codex"`.

### 1.4 Config knobs cannot be read from `Config` as written
- **Spec (RF-14/RF-15):** says add defaults to `config.py:DEFAULTS`; consumers use `getattr(cfg, "memory_live_transcript_window_seconds", ...)`, `getattr(cfg, "max_per_session", 2)`, `getattr(cfg, "sibling_min_score", 0.72)`.
- **Actual code (`config.py`):** `Config` only sets explicitly listed attributes in `__init__` and has no `__getattr__`. Even existing `memory_session_window_seconds`, `memory_ambiguity_seconds`, and `memory_manual_session_prefix` are in `DEFAULTS` but not exposed on `Config`; the existing test `test_pi_06_window_is_configurable` works only because it monkeypatches the attribute.
- **Impact:** config.json values for the new knobs would silently be ignored (always fall back to hard-coded defaults).
- **Proposed resolution:** add typed attributes to `Config` for:
  - `max_per_session: int` (default `2`)
  - `sibling_min_score: float` (default `0.72`)
  - `memory_live_transcript_window_seconds: int` (default `14400`)
  - and expose existing `memory_session_window_seconds` (default `900`) / related knobs.
  Add validation in `_validate` with explicit bounds, matching TDD T-CFG-03:
  - `max_per_session`: integer `>= 1`
  - `sibling_min_score`: number in `[0.0, 1.0]` (not bool)
  - `memory_live_transcript_window_seconds`: integer `>= 60` (consistent with existing `memory_session_window_seconds >= 60`)
  - `memory_session_window_seconds`: existing `>= 60` unchanged
  Add tests for defaults, overrides, and invalid values.

### 1.5 Existing tests will fail under `VERIFIED_RESUME_HOSTS` expansion
- **Spec (HP-8):** adds `claude-code` and `codex` to `VERIFIED_RESUME_HOSTS` and notes some tests need updating.
- **Actual affected tests:**
  - `tests/unit/test_scoping.py:152-153` asserts `resume_command("claude-code", "sess-1") is None` and same for `codex`.
  - `tests/unit/test_reopen.py::test_reopen_04_existing_archive_is_offered_without_a_command` uses `host="claude-code"` and asserts `reopen_command is None`.
  - `tests/unit/test_reopen.py::test_reopen_06_stored_archive_path_must_exist` uses `host="claude-code"` and asserts `reopenable is False` when archive is missing.
- **Impact:** after HP-8, a verified CLI host with a session row yields `terminal-cli` and a `claude --resume ...` command even when no archive exists.
- **Proposed resolution:** update those tests intentionally (either assert the Phase-1 verified CLI behavior, or change the test host to `"unknown"` if its purpose is to test archive/no-command/reopen failure behavior).
- **Other reopen/scoping tests checked and unaffected:** `tests/unit/test_reopen.py::test_reopen_09_message_only_archive_is_labelled_partial` (`host="codex"`) still passes because `reopen_kind` becomes `terminal-cli` while `reopen_reason` still hits the `partial-archive` branch; `tests/unit/test_harnesses.py::test_codex_profile_is_message_only_capable` (`profile.resume`) does not use `VERIFIED_RESUME_HOSTS`; `tests/unit/test_reopen_contract.py` has no `claude-code`/`codex` assertions.
- **Response §3.1 adds a latent bug at `reopen.py:87`:** `if verified and terminal and host != "vscode":` omits `and session`; once `claude-code`/`codex` are verified, a verified host with **no registry session row** would be reopenable. Fix to `and session` and add a regression test. Response §1.5 approved updating `test_reopen_04`/`test_reopen_06` to `host="unknown"` and `test_scoping.py:152-153` to expect the commands.

---

## 2. Underspecified areas and proposed resolutions (implemented in the TDD plan)

### 2.1 Read federation (HP-2)
The spec names `FederatedRegistry`, `FederatedArchiveIndex`, `discover_sibling_data_dirs`, and says to implement in `ConversationContext` and `local_swap.attach_reopen_status` (actual symbol is private: `_attach_reopen_status` at `local_swap.py:304`), but leaves several decisions open:

- **Module placement:** no home module or import path is given. Proposed: create `adapter/mem0_adapter/federation.py` exporting all three helpers, imported by `conversation_mcp.py` and `local_swap.py`. Tests import from `mem0_adapter.federation`.
- **Sibling discovery side effects:** searching for `*-plugin` dirs and opening a `Registry` would create `provenance.db` in sibling dirs that do not have one. Proposed: discovery only inspects existing dirs; open a sibling registry only if `provenance.db` exists, and a sibling archive index only if `archive-index.db` exists.
- **Injected objects in tests:** spec wording says both "do not scan siblings unless `federate=True` and `registry is None`" and "with injected `registry` / `archive_index`". Proposed: auto-opened slots federate by default; a caller-injected `registry` or `archive_index` is never replaced/federated. `federate` kwarg defaults to `True`.
- **Missing methods on `FederatedRegistry`:** writes (`upsert_session`, `advance_cursor`, `set_archive_path`, `set_status`, `link_memory`, `union_event_range`, `set_sync_state`, `mark_dup`, `tombstone`, `record_dup_rate`, `log`) delegate to primary; reads check primary then siblings. `memories_for_session` and `pending_sync`/`dup_marked_ids` behavior was not listed; proposed: delegate primary (or define explicitly). Must implement `close()` closing primary and all sibling connections.
- **`get_session(machine, session_id)` fallback:** proposed: primary exact `(machine, session_id)` → each sibling exact → fallback search by `session_id` across `[primary, *siblings]` to survive cross-harness `machine_id` differences.
- **`render_archive` / `call_conversation_open`:** `viewer.render_archive` calls `registry.get_session(machine, session_id)` and writes renders under `cfg.data_dir/renders`. Proposed: FederatedRegistry fallback makes the sibling row visible; pass/inspect the row's actual `machine_id`/`archive_path` and verify status/reopen fields resolve from the sibling row.
- **`local_swap._attach_reopen_status`:** currently opens only `open_registry(cfg)`, so recall of a memory written by another harness can miss the sibling session row. Proposed: use federation lookup (same discovery) in `_attach_reopen_status`; tests should cover a sibling registry session with an existing archive.
- **Federated archive search ordering:** spec says "sorts by rank/order". Proposed deterministic rule: query each index in primary-then-siblings order, preserve each index's relevance order, dedupe by `(machine, session_id)` keeping first occurrence, then truncate to `limit`. Confirm if a different ordering is desired.

### 2.2 `local_swap.set_memory_payload_fields` (RF-5)
- Spec names the helper but not how it patches Qdrant.
- Existing mem0 stack has `memory(cfg).vector_store.update(vector_id=memory_id, payload=fields)` (Qdrant helper calls `set_payload`), and `Memory.update(..., metadata=...)` also exists.
- Proposed: implement helper using the vector-store update path, best-effort returning `bool`; never raise; `call_memory_update` catches any exception and still succeeds for the text update. Tests should monkeypatch the helper rather than requiring live Qdrant.
- Open point: confirm whether tags-only updates should also touch Qdrant payload vs registry only (spec says both).

### 2.3 Passive capture tags into registry (RF-8/RF-9)
- `RF-8` only says put extracted user hashtags into `batch_metadata["tags"]` (Qdrant payload). `RF-9` adds `tags_json` to `memories`, and `RF-10` says `memory_sources` returns `tags` from the registry row.
- If `capture_session` never passes tags to `registry.link_memory(..., tags=batch_tags)`, passively captured memories will have tags in Qdrant but `memory_sources`/registry rows will show `[]`.
- Proposed: pass batch tags into `registry.link_memory` on every batch link; test both Qdrant metadata and registry `tags_json`.

### 2.4 Gateway patcher CLI/backup contract (GW-1..GW-5)
Spec only specifies `--check/--apply/--revert`, `"not-installed"` for `--check`, the marker, and `.mem0-orig.bak`. Missing details:
- JSON status values for existing patched/unpatched bundles and for `--apply`/`--revert`; exit codes for no-backup/unpatchable bundle.
- Whether backup is overwritten on repeated apply; whether revert keeps the backup.
- Proposed contract:
  - `--check`: `not-installed` / `patched` / `unpatched`, exit 0.
  - `--apply`: `not-installed` / `patched` / `already-patched`, exit 0; never overwrite an existing `.mem0-orig.bak`; idempotent second apply leaves file unchanged.
  - `--revert`: `reverted` / `no-backup` / `not-installed`, exit 0; restore backup byte-for-byte; marker removed. On a successful revert the `.mem0-orig.bak` file is **consumed/removed**, so a second `--revert` returns `no-backup` (exit 0) and leaves the file unchanged (matches TDD T-GW-11).
  - Unpatchable bundle / missing alias / missing method: non-zero exit with clear error and no partial write/backup.
- Open point: if a second agent prefers nonzero exit for `--revert` without backup, agree before tests are finalized (TDD T-GW-11 currently locks exit 0).

### 2.5 Gateway generated code helper/alias mapping
- Spec uses pseudocode `redact(...)`, `flatten(content)`, `vscode.LanguageModelToolCallPart`, etc. Real gateway has `this.redactPromptString`, `this.flattenMessageContent`, `this.injectSystemPrompt`, and vscode alias `de` (from `.LanguageModelChatMessage.User`).
- Proposed: generated code uses `this.redactPromptString(...)`, `this.flattenMessageContent(...)`, `this.injectSystemPrompt(...)`, and extracted aliases.
- **Alias semantics (verified against 2.15.2; response also verified 2.15.5):** the real bundle values are `vscode_ns=de`, `uuid_call=$c`, `http_err=Kt`, `tool_id_fn=oB` in 2.15.2 (2.15.5 reported `Ka`/`Bt`), so dynamic extraction is mandatory. The TDD fixture's `fe`/`Sc`/`Wt` are synthetic. `extract_aliases` captures the **namespace/identifier only** for `uuid_call` (`Sc`/`$c`), not the full `(0,Sc.randomUUID)()` expression — generated code must emit `(0, ${uuid_call}.randomUUID)()`.
- **Corrected `tool_id_fn` regex (verified):** use `r"([A-Za-z0-9_$]+)\([A-Za-z0-9_$]+\.callId,\s*\(?\(\)\s*=>"` — accepts both `,()=>` and `,(()=>`. Note: the regex quoted in the response (`([A-Za-z0-9_$]+)\(([A-Za-z0-9_$]+\.callId,\s*\(\)\s*=>`) has an unbalanced group and does not accept `,(()=>`.
- Note: the spec §0.3 landmark mentions `pin_llm`; the actual function is `_pin_llm` (`llm_provider.py:437`).
- Also ensure `_pin_llm` applies `_wrap_generate_response_messages` for anthropic and aws_bedrock even if the existing early `if client is None: return` branch could be reached; wrapper placement must precede that return.

### 2.6 Observer/subagent skip (HP-4 item 4)
- Spec says "if normalized `transcript_path` or `workspace_path` contains ...". `capture_session` receives `hook_input` (`transcript_path`, `cwd`), a resolved `ref`, and parsed workspace. It is unclear which is checked and whether skip happens before registry row creation.
- Proposed: check normalized hook input `transcript_path` and `cwd` early (before row/archive/parse); also check resolved transcript path if available; return `{"status": "skipped-observer"}` and create no registry row/archive.

### 2.7 `--data-dir` precedence in `load_config` (HP-1)
- Spec calls `load_config(data_dir=ns.data_dir)` from MCP `--data-dir`.
- Current `load_config` precedence is **env (`MEM0_CODE_DATA_DIR`/`PLUGIN_OPTION_DATA_DIR`) > config.json `data_dir` > argument > default**. Therefore a globally set env var or an explicit `data_dir` in config.json can override the MCP flag.
- Proposed clarification: for the MCP server, decide whether the explicit `--data-dir` must win over env/config.json. If yes, either change precedence carefully (risk to existing config tests) or pass an override mechanism so installer-registered per-harness servers cannot be redirected by a stale env var. Add a test for the chosen behavior (recorded as TDD T-MCP-DIR-03).

### 2.8 Minor input/format ambiguities (proposed choices)
- `memory_add` `verbatim` type validation: spec defines boolean table; proposed reject non-bool with `ToolInputError` (or coerce? choose explicit).
- `memory_search` invalid `tag_match`: proposed `ToolInputError` (only `"any"`/`"all"` allowed).
- `memory_update` `"tags": []`: proposed clears tags (distinguish key absent vs empty list).
- `format_recall` exact `[tags: #t1 #t2]` placement and grouped-session indentation: spec allows "provenance header or bullet line". Proposed: append tags to the provenance/session header line, keep grouped sibling sessions indented under the first bullet without repeating `[session ...]`; tests should assert occurrences/substrings rather than brittle whitespace.
- `dedupe_same_session` conflict resolution: spec says both "check `test_recall.py` first" and shows default `max_per_session=1`. Verified `test_rec_06` calls bare `dedupe_same_session(hits)` expecting 1 per session; keep default `1` and have `local_swap` pass cfg values (`2` default from config).

### 2.9 Spec `tags.py` regex does not satisfy RF-6/RF-7/T-TAG-06 edge cases (verified)
Running the exact §3.1 functions:
- `extract_hashtags("hello #upgrade, #install.")` returns `["upgrade", "install."]` (trailing `.` is captured because `.` is inside the greedy char class and `_TAG_RE` permits a trailing dot), contradicting T-TAG-06 which expects `install`.
- Single-letter hashtags (`#a`) never match because `_HASHTAG_RE` requires at least 2 characters (`[A-Za-z][...]{1,63}`), although `_TAG_RE` accepts 1-char explicit tags.
- Trailing `-`, `_`, `/` are kept (e.g. `#upgrade-` → `upgrade-`).
Proposed: fix the spec regex/extraction (allow 1-char tags after the leading letter, and strip trailing `._/-` from extracted matches before `normalize_tag`, or constrain the final character to `[A-Za-z0-9]`), keep `normalize_tag` behavior for explicit `tags` input unchanged, and add T-TAG-06/03 edge assertions (`#install.` → `install`, `#a` → `a`).

### 2.10 Existing Claude hook marker convention vs spec HP-5 (`_managed_by`)
- Actual code: `CLAUDE_MARKER_KEY = "_mem0_companion"` stored at top level of settings with `{"managed_by": "mem0-companion", "version": 1, "events": [...]}` (`install.py:190,242`); there is no per-group marker today.
- Spec HP-5 says groups may carry `"_managed_by": "mem0-companion"`, while TDD T-INS-CC-01 refers to `_mem0_companion` and T-INS-CC-02 expects a group-level `_managed_by` inside a hooks entry.
Proposed: keep the existing top-level `_mem0_companion` marker (removed on uninstall) and match managed groups by command containing `dispatcher.py` + `--harness claude-code`, **and** also honor a group-level `_managed_by: "mem0-companion"` (or `_mem0_companion` key) for forwards compatibility. Apply the same rule to Codex `hooks.json`.

### 2.11 Codex `hooks.json` target missing from `HARNESS_TARGETS`
- TDD T-INS-CC-05 expects `harness_targets("codex")["hooks"].name == "hooks.json"` under `.codex`, but `install.py:HARNESS_TARGETS["codex"]` currently has only `"config": ".codex/config.toml"`.
- Proposed: add `"hooks": ".codex/hooks.json"` to `HARNESS_TARGETS["codex"]` as part of HP-6 (spec HP-6 does not state this; add it).
- **Response §3.4 adds wiring gaps:** `install.py:render-write` needs an `elif harness == "codex"` merge branch; `install.ps1` `if ($t.hooks)` must pass `--data-dir $dd` and `if ($t.config)` must call a new `set-codex-features` verb; `uninstall` / `remove-hooks` must handle shared `.codex/hooks.json` via `remove_codex_hooks`; do not add new PowerShell params without `docs/Installation.md` parity (`TC-INS-07`).

### 2.12 `install.ps1` MCP entry file is built once before the harness loop
- `scripts/install.ps1` lines 259-261 create `$McpEntry`/`$serverEntry`/`$entryFile` **outside** `foreach ($h in $Harnesses)` and reuse the same entry file for codex `set-mcp-toml` and every `apply-surface` call.
- HP-1 requires per-harness `"--data-dir", <that harness's data dir>` in `args`. Proposed: move entry creation inside the loop using a per-harness temp filename (e.g. `mcp-entry-$h`), and ensure `install.py:apply_memory_surface`/`register_mcp` receive the per-harness entry file. TDD T-MCP-DIR-02 checks for `--data-dir` in the loop; add an assertion that the entry file/`$serverEntry` is per-harness.

### 2.13 Parser id / capture setup details used by tests
- `viewer.render_archive` calls `get_parser(row["parser"])`, so T-FED-08's sibling session row must use a real parser id (`copilot-events`, `codex-jsonl`, `local-chatsessions`, or **`claude-code-jsonl`** — NOT `claude-code`, per response §3.2 / `claude_code.py:22`) with a matching archive layout (e.g. `events.jsonl` for `copilot-events`).
- `capture_session` has no memory-injection parameter; it calls `llm_provider.memory(cfg)` internally (`capture.py:360`). T-CAP-02/T-CAP-03 should monkeypatch that (and observer skip must occur before registry row/archive/parse).

---

## 3. Other observations

- **Spec location vs workspace:** this spec targets `<MEM0_COMPANION_ROOT>` = `C:\git\mem0-companion`, but the chat that reviewed it was opened in `C:\git\cc\pretoolhook`. Ensure the implementation session uses `C:\git\mem0-companion` (and does not modify unrelated untracked `img/`, `New folder/`).
- **Existing invariants to keep green:** `TC-PI-06`/`TC-PI-07` in `test_session_context.py`, bare `dedupe_same_session` in `test_recall.py`, and existing provenance/MCP tests referenced in spec §0.2.
- **Gateway live apply:** `scripts/patch_copilot_gateway.py --apply` modifies an installed VS Code extension; keep it out of automated install/CI unless explicitly approved.
- **Optional upstream mirror (LLM-3):** `C:\git\mem0-oss` (the spec's `<MEM0_COMPANION_ROOT>/../mem0-oss`) is **not** present, but `C:\git\github\mem0-oss` **is** present and contains `mem0/llms/aws_bedrock.py` and `mem0/llms/anthropic.py`. It is also the repo's established fork location (`scripts/sync_core.py:DEFAULT_UPSTREAM`, `docs/DESIGN.md`, `install.ps1 -Mem0Upstream`). The spec's `<MEM0_OSS_ROOT>` resolution rule (`<root>/../mem0-oss` or `~/mem0-upstream`) does not include it, so LLM-3/LLM-OSS-01 would skip despite the checkout existing — decide whether to add `C:\git\github\mem0-oss` to the resolution rule. Keep upstream mirror tests `@pytest.mark.external` and skipped when absent. Also note the actual method name is `AWSBedrockLLM._format_messages_anthropic` (with leading underscore; spec LLM-3 omits it).

---

## 4. Test/prompt artifacts produced from this review

- TDD test cases: `C:\Users\Frank\.copilot\session-state\df51906c-c2f9-4345-8687-e9eac8cefed9\files\tdd-test-cases-recall-fidelity.md`
- Coding-agent prompt: `C:\Users\Frank\.copilot\session-state\df51906c-c2f9-4345-8687-e9eac8cefed9\files\coding-agent-prompt.md`

A second agent should confirm §1 fixes, §2 proposed contracts (especially federation module/ordering and `--data-dir` precedence), and whether any remaining open points need a different decision before red/green implementation starts.

### Proofread pass (2026-12-16)

- Re-verified every claim above against the live repo and the 2.15.2 bundle; corrected citations/names: RC-9 already uses `anthropicMessagesToLmMessages` (typo is in GW-4/§7.2); `_attach_reopen_status` is private; `_pin_llm` has a leading underscore; `C:\git\github\mem0-oss` exists; added backup-consumed-on-revert contract, config validation bounds, and checked unaffected reopen/harness tests.
- Added §2.9-§2.13 for hashtag regex edge cases, Claude hook marker convention (`_mem0_companion` vs `_managed_by`), Codex `HARNESS_TARGETS["hooks"]`, `install.ps1` per-harness entry file, and parser/capture test setup details.
- Minor spec typos for the implementer to fix in the spec text when touching it: HP-3 `` `/subagents//` `` → `/subagents/` (`\subagents\`); LLM-3 `format_messages_anthropic` → `_format_messages_anthropic`; GW-4/§7.2 `anthropicMessagesToLlmMessages` → `anthropicMessagesToLmMessages`.

### Response folded in (2026-12-16)

- `recall-fidelity-review-response.md` confirmed §1/§2 and recorded decisions (federation `open_federated_registry`, `--data-dir` CLI-flag-wins via filtered env, gateway 2.15.5 alias drift, `<MEM0_OSS_ROOT>` candidate list).
- Response corrections verified against code: `reopen.py:87` missing `and session`; parser id is `claude-code-jsonl`; `test_install_harnesses.py:132-146` contradiction; Codex `hooks.json` wiring gaps; NEW-1..NEW-4 (capture `parsed.records`, codex parser, trigger Turn 2+ `#hashtag`/phrases, stop-path `capture_context`).
- TDD updated at `tests/acceptance/tdd-test-cases-recall-fidelity.md` with these decisions and new cases `T-CAP-04`, `T-PAR-CX-01/02`, `T-TRG-TAG-01`, `T-CTX-05`, `T-INS-CC-13`, `T-REOPEN-FIX-01`.
