# TDD Test Cases — Recall Fidelity, Verbatim/Tag Memory, Gateway Protocol & Cross-Harness Parity

**Target repository:** `C:\git\mem0-companion` (NOT `C:\git\cc\pretoolhook`).
**Specification:** `C:\git\mem0-companion\img\new-design\recall-fidelity-harness-parity-spec.md`.

Use **red/green TDD**: write/update tests first, run only the targeted files to confirm they fail for the missing behavior, implement, then re-run targeted tests and finally `tests/unit`.

Always use `tmp_path` config/data dirs. Never read or mutate the live root `config.json` or the live `~/.mem0` data dirs in tests.

## 0. Review corrections and implementation decisions (authoritative for these tests)

These resolve spec/code mismatches found during review. Apply them as written.

1. **Gateway identifiers (verified against installed gateway v2.15.2):**
   - The existing gateway method is `anthropicMessagesToLmMessages(...)` (single `l`), **not** `anthropicMessagesToLlmMessages`.
   - `tool_id_fn` alias extraction **must** match the real bundle shape `oB(j.callId,()=>...)` (inside `processAnthropicMessages`; `processStreamingAnthropicMessages` has the parallel `oB(ot.callId,()=>`). The spec regex requiring `,(()=>` matches zero occurrences in the installed bundle. Accept both `,()=>` and `,(()=>` forms.
   - Generated gateway code must use the extracted aliases (e.g. `${vscode_ns}.LanguageModelChatMessage`, `${vscode_ns}.LanguageModelToolCallPart`, `${vscode_ns}.LanguageModelToolResultPart`, `${vscode_ns}.LanguageModelTextPart`, `${vscode_ns}.LanguageModelChatToolMode`, `${uuid_call}`, `${http_err}`, `${tool_id_fn}`). Use `this.redactPromptString(...)` and `this.flattenMessageContent(...)` for redaction/flattening.
   - **Alias semantics:** real 2.15.2 values are `vscode_ns=de`, `uuid_call=$c`, `http_err=Kt`, `tool_id_fn=oB`. The fixture values in T-GW-01 (`fe`, `Sc`, `Wt`, `oB`) are synthetic — tests must not assert real-bundle values against the fixture. `extract_aliases` captures the identifier/namespace only for `uuid_call`; generated code emits `(0, ${uuid_call}.randomUUID)()` (not bare `${uuid_call}`).
2. **Transcript reference type:** `adapter/mem0_adapter/transcript.py` exposes `TranscriptRef` (not `TranscriptMatch`). New `transcript.resolve` branches return `TranscriptRef(path, "claude-code", session_id)` and `TranscriptRef(path, "codex", session_id)`.
3. **Config knobs:** adding a key only to `config.py:DEFAULTS` is not sufficient because `Config` has no `__getattr__`. Expose and validate these attributes on `Config`:
   - `max_per_session: int` default `2`
   - `sibling_min_score: float` default `0.72`
   - `memory_live_transcript_window_seconds: int` default `14400`
   - Also expose `memory_session_window_seconds: int` (default `900`, currently only monkeypatched in tests) and `memory_ambiguity_seconds`/`memory_manual_session_prefix` if needed for consistency.
   - Validation bounds (in `config._validate`, raising `ConfigError` via `load_config`): `max_per_session` integer `>= 1`; `sibling_min_score` number in `[0.0, 1.0]` (reject bool); `memory_live_transcript_window_seconds` integer `>= 60`; `memory_session_window_seconds` existing `>= 60` unchanged.
4. **Federation module:** create `adapter/mem0_adapter/federation.py` exporting:
   - `discover_sibling_data_dirs(primary_data_dir: Path) -> list[Path]`
   - `FederatedRegistry(primary: Registry, siblings: list[Registry])` with all writes delegated to `primary`, read fallbacks across siblings, and `close()` closing all connections.
   - `FederatedArchiveIndex(primary: ArchiveIndex, siblings: list[ArchiveIndex])` with writes to `primary` and merged/deduped `search`.
   - Discovery only *inspects* existing directories: only open a sibling registry when `provenance.db` exists there, and only open a sibling archive index when `archive-index.db` exists there (never create a DB while discovering).
   - `ConversationContext` federates by default only for auto-opened slots; if a caller injects `registry=` and/or `archive_index=`, do not federate that slot. `federate` kwarg may exist, defaulting to `True`.
   - `local_swap._attach_reopen_status` (private symbol, `local_swap.py:304`) must use the same federated registry lookup so recall can resolve a session archived by another harness.
5. **Payload field patch helper:** add `local_swap.set_memory_payload_fields(cfg, memory_id: str, fields: dict) -> bool` as best-effort. `call_memory_update` must swallow any exception from it and still return success for the text update when tags were supplied.
6. **Passive capture tags:** when `capture_session` puts `tags` in batch metadata, also pass `tags=batch_tags` to `registry.link_memory(...)` so `memory_sources`/`_memory_row` can read tags from the registry.
7. **Observer skip:** in `capture_session`, normalize and inspect the hook input's `transcript_path` and `cwd` (and resolved transcript path if available) for `claude-mem-observer-sessions` or a `subagents` path component; return `{"status": "skipped-observer"}` before parsing/archiving/extracting.
8. **Gateway patcher API and CLI contract (for tests):**
   - `scripts/patch_copilot_gateway.py` exports `MARKER`, `GatewayPatchError`, `discover_extension_js(home: Path | None = None)`, `extract_aliases(bundle: str) -> dict[str, str]`, `replace_js_method(bundle: str, signature_prefix: str, new_method_src: str) -> str`, `patch_bundle(bundle: str) -> str`, `is_patched(bundle: str) -> bool`, and `main(argv: list[str] | None = None) -> int`.
   - CLI prints JSON. `--check`: status `"not-installed"`, `"patched"`, or `"unpatched"`; exit `0`. `--apply`: `"not-installed"`, `"patched"`, or `"already-patched"`; exit `0`. `--revert`: `"reverted"`, `"no-backup"`, or `"not-installed"`; exit `0`. Unknown/unpatchable bundle errors exit non-zero with a clear message.
   - Backup file is `<extension.js>.mem0-orig.bak`; never overwrite an existing backup. Marker `/* mem0-companion-gateway-patch:v1 */` is present exactly once after patching and is removed on revert (revert restores the backup byte-for-byte). A successful `--revert` **consumes/removes** the `.mem0-orig.bak` file, so a second `--revert` returns `"no-backup"` (exit 0) without altering the file.
   - `discover_extension_js` sorts matching bundles by semantic version descending across both `~/.vscode/extensions` and `~/.vscode-insiders/extensions`; on equal versions, prefer stable `.vscode` over `.vscode-insiders` then lexical path order (deterministic tie-break).
9. **`call_memory_add` response:** success response adds `"verbatim": use_verbatim` and `"tags": merged_tags`; the error response should include the same two keys best-effort so callers can see the resolved mode.
10. **Tag extraction regex correction (see review §2.9):** the spec §3.1 `_HASHTAG_RE`/`_TAG_RE` pair returns `["upgrade", "install."]` for `"hello #upgrade, #install."`, rejects 1-char tags (`#a`), and keeps trailing `-`/`_`/`/`. Required behavior: extraction allows a single letter after `#` (e.g. `#a` -> `"a"`) and strips trailing `._/-` from extracted matches before `normalize_tag` (e.g. `#install.` -> `"install"`), while `normalize_tag` for explicit `tags` input is unchanged. Tests T-TAG-03/T-TAG-05/T-TAG-06 cover these edge cases.
11. **Claude/Codex hook marker convention (see review §2.10):** keep the existing top-level `_mem0_companion` marker (`CLAUDE_MARKER_KEY`, with `{"managed_by": "mem0-companion", ...}`) and remove it on uninstall; remove only managed groups matched by command containing `dispatcher.py` + `--harness claude-code`. Also treat a group carrying `"_managed_by": "mem0-companion"` or `"_mem0_companion"` as managed (forward compatibility per spec HP-5). Apply the same merge/remove rule to Codex `hooks.json`.
12. **Codex target addition (see review §2.11):** add `"hooks": ".codex/hooks.json"` to `HARNESS_TARGETS["codex"]` (T-INS-CC-05 relies on `harness_targets("codex")["hooks"]`).
13. **PowerShell per-harness MCP entry (see review §2.12):** `scripts/install.ps1` currently builds `$serverEntry`/`$entryFile` once before `foreach ($h in $Harnesses)`; move entry creation inside the loop with a per-harness temp file name so each harness's args include `"--data-dir", $dd`.
14. **`--data-dir` precedence test (see review §2.7):** add T-MCP-DIR-03 to lock the chosen precedence when `MEM0_CODE_DATA_DIR` or config.json `data_dir` is also present (decision required before implementation; test asserts the agreed behavior).
15. **Transcript lookup placement (see spec HP-3):** Claude Code and Codex lookups happen after existing steps 3 (workspaceStorage) and 4 (custom search roots), before returning `None`; T-TRA-CC-04 must assert this precedence too.
16. **Test setup helpers:** `capture_session` calls `llm_provider.memory(cfg)` internally (no injection arg) — T-CAP-02/T-CAP-03 must monkeypatch that. `viewer.render_archive` calls `get_parser(row["parser"])` — T-FED-08's sibling row must use a real parser id (`copilot-events`, `codex-jsonl`, `claude-code`, `local-chatsessions`) with a matching archive layout (e.g. `events.jsonl` for `copilot-events`).

---

## 1. Phase 1 — Tags and Verbatim Mode

### `tests/unit/test_tags.py` (new, RF-6/RF-7)

| ID | Test | Setup / Action | Assertions (red before implementation) |
|---|---|---|---|
| T-TAG-01 | `test_tags_module_is_stdlib_only_and_max_is_20` | Parse `adapter/mem0_adapter/tags.py` with `ast`. | `MAX_TAGS == 20`; top-level imports are only `__future__`, `re`, `typing` (no third-party imports). |
| T-TAG-02 | `test_has_fenced_code_detects_backtick_and_tilde_fences` | Call `tags.has_fenced_code` on plain text, inline backticks, ````` ```powershell\n...\n``` `````, and `~~~\n...\n~~~`. | True for both fenced forms; False for plain and inline-only; False for `""`/`None`. |
| T-TAG-03 | `test_normalize_tag_and_normalize_tags` | Call with `"#Upgrade"`, `"  install  "`, `"bad tag"`, `""`, `None`, `123`, `"a/b.c_d-e"`. | Valid results lower-cased and `#` stripped; invalid returns `None`; `normalize_tags` preserves first-seen order, dedupes, ignores invalid entries. |
| T-TAG-04 | `test_normalize_tags_caps_at_20` | Pass 25 unique tags to `normalize_tags`. | Result length is exactly 20 and equals the first 20 normalized tags. |
| T-TAG-05 | `test_extract_hashtags_from_runbook_ignores_code_headings_numeric_and_urls` | Input contains `#upgrade #install #splunk #UniversalForwarder`, a PowerShell fence containing `#check existing verion` and `# confirm new verion installed.`, inline `` `#code` ``, `# Title`, `#123`, `https://host/path#anchor`. | Exact result `["upgrade", "install", "splunk", "universalforwarder"]`; `"check"`/`"confirm"` absent; order preserved. |
| T-TAG-06 | `test_extract_hashtags_ignores_tilde_fences_and_inline_code` | Text outside/inside `~~~powershell` fence, inline backticks, punctuation-delimited tags (`#upgrade, #install.`), a single-letter tag (`#a`), and trailing punctuation (`#upgrade-`). | Only outside hashtags returned; `#upgrade, #install.` yields `["upgrade", "install"]` (trailing punctuation stripped, not `"install."`); `#a` yields `"a"`; `#upgrade-` yields `"upgrade"`. |
| T-TAG-07 | `test_merge_tags_explicit_then_inline_dedupe_and_cap` | `merge_tags(["#Foo", "BAR", "bad tag"], "Some text #bar #baz")`. | `["foo", "bar", "baz"]`; explicit order first; cap 20 respected. |

### `tests/unit/test_provenance.py` (RF-9)

| ID | Test | Setup / Action | Assertions |
|---|---|---|---|
| T-PRV-TAG-01 | `test_registry_migrates_legacy_memories_to_add_tags_json` | Build a legacy registry DB from current `DDL` with the `tags_json` column removed from `memories`, insert a session, then open `Registry`/`open_registry`. | `PRAGMA table_info(memories)` contains `tags_json`; `get_memory`/`memories_for_session` still work and return `"tags": []` for old rows. |
| T-PRV-TAG-02 | `test_link_memory_persists_tags_and_none_preserves_previous_tags` | Upsert session; `link_memory("m1", ..., tags=["upgrade"])`; read; call `link_memory("m1", ...)` with `tags=None`; call again with `tags=["install"]`. | After first: `get_memory("m1")["tags"] == ["upgrade"]`; after `None`: still `["upgrade"]`; after replacement: `["install"]`; `session_id` never rewritten by conflict update. |
| T-PRV-TAG-03 | `test_update_memory_tags_and_readers_parse_tags` | Upsert session and link memory with `tags=["a"]`; call `registry.update_memory_tags("m1", ["b", "c"])`. | `get_memory`, `memories_for_session`, and `session_for_memory` all expose `"tags": ["b", "c"]`; `updated_at` changed when clock advances (or at least write succeeds). |

### `tests/unit/test_memory_add.py` (RF-1..RF-3, RF-5, RF-8, RF-10)

Extend the test `FakeMemory.add` to record `infer`, `prompt`, and `metadata` on each call.

| ID | Test | Setup / Action | Assertions |
|---|---|---|---|
| T-ADD-01 | `test_verbatim_true_calls_add_infer_false_without_llm` | Seed active session; call `call_memory_add` with `{"content": "Run `chef-client -o x`", "verbatim": True, "cwd": ...}` against a fake whose `add` asserts it was not called with `infer=True`. | Status `ok`; last call `infer is False`; `prompt` not passed/None; `metadata["verbatim"] is True`; returned `verbatim is True`; `memory_ids` linked to the resolved session. |
| T-ADD-02 | `test_verbatim_false_forces_infer_true_with_instructions` | Same content with `"verbatim": False`. | Last call `infer is True`; `prompt == capture.MEMORY_ADD_INSTRUCTIONS`; `metadata.get("verbatim")` is not True; returned `verbatim is False`. |
| T-ADD-03 | `test_verbatim_omitted_fenced_code_under_4000_auto_selects_verbatim` | Content with a ` ```powershell ` block and total length <= 4000, no `verbatim` key. | `infer is False`; metadata verbatim true; result verbatim true. |
| T-ADD-04 | `test_verbatim_omitted_fenced_code_over_4000_falls_back_to_infer_true` | Content with fence and length > 4000 (under 20000), no verbatim key. | `infer is True`; `prompt == capture.MEMORY_ADD_INSTRUCTIONS`; result verbatim false. |
| T-ADD-05 | `test_verbatim_omitted_plain_prose_falls_back_to_infer_true` | Plain prose containing no fence. | `infer is True`; `prompt == capture.MEMORY_ADD_INSTRUCTIONS`; result verbatim false. |
| T-ADD-06 | `test_verbatim_redacts_secrets_but_preserves_commands_and_os_paths` | Content contains `password: hunter2`, `C:\devops\bin\splunk.exe`, and a PowerShell command. Call with `verbatim: True`. | Sent content has `hunter2` redacted; command and OS path remain byte-identical; no home-path replacement is applied on the verbatim/no-egress path. |
| T-ADD-07 | `test_memory_add_merges_tags_into_metadata_and_registry` | Call with `tags=["#Upgrade", "install"]`, content containing `#splunk #UniversalForwarder` (outside code), and `cwd`. | Returned `tags == ["upgrade", "install", "splunk", "universalforwarder"]`; `metadata["tags"]` matches; after the call `ctx.registry.get_memory(memory_id)["tags"]` matches (link_memory received tags). |
| T-ADD-08 | `test_memory_add_prompt_typeerror_retries_without_prompt` | Fake `add` signature explicitly has no `prompt` kwarg and raises `TypeError` when `prompt` is supplied; call `infer=True` path (plain prose or `verbatim: False`). | Status `ok`; fake observed two calls: one with prompt, one retry without `prompt`; first ERROR `TypeError` does not surface to caller. |
| T-ADD-09 | `test_memory_add_schema_has_verbatim_and_tags` | Inspect `TOOL_DEFS` for `memory_add`. | Properties include `verbatim` (boolean) and `tags` (array of strings, maxItems 20); `required` remains `["content"]`; `user_id` still absent. |
| T-ADD-10 | `test_memory_add_response_includes_verbatim_and_tags_on_error` | Fake raises provider error on `infer=True`. | Error result status is `error` and includes `verbatim is False` and normalized `tags` best-effort. |

### `tests/unit/test_memory_crud.py` (RF-5, RF-10, RF-11)

| ID | Test | Setup / Action | Assertions |
|---|---|---|---|
| T-CRUD-01 | `test_memory_update_with_tags_updates_registry_and_payload` | Link `mem-1` with session; monkeypatch `local_swap.set_memory_payload_fields` to capture `(cfg, memory_id, fields)`; call `call_memory_update(ctx, {"memory_id": "mem-1", "text": "new", "tags": ["#Upgrade", "install"]})`. | Response `ok`, `tags == ["upgrade", "install"]`; `registry.get_memory("mem-1")["tags"] == ["upgrade", "install"]`; payload helper called with `{"tags": ["upgrade", "install"]}`; fake `update` still called with `text=`. |
| T-CRUD-02 | `test_memory_update_without_tags_preserves_existing_tags_and_skips_payload_patch` | Memory already linked with tags; call update without `tags`. | Registry tags unchanged; payload helper not called (or called only with text path); response has no new `tags` key requirement. |
| T-CRUD-03 | `test_memory_update_with_empty_tags_clears_tags` | Call with `"tags": []`. | Registry tags become `[]`; response `tags == []`; payload helper receives `{"tags": []}`. |
| T-CRUD-04 | `test_memory_update_survives_payload_patch_exception` | Monkeypatch payload helper to raise `RuntimeError`. | `call_memory_update` still returns `status == "ok"` and the updated memory text. |
| T-CRUD-05 | `test_memory_update_schema_has_tags` | Inspect tool schema. | `memory_update` properties include `tags`; `required` remains `["memory_id", "text"]`; no `user_id`. |
| T-CRUD-06 | `test_memory_search_forwards_explicit_tags_and_tag_match` | Monkeypatch `local_swap.local_search_memories` with a capturing fake; call `call_memory_search(ctx, {"query": "upgrade splunk #splunk", "tags": ["#Upgrade", "install"], "tag_match": "all"})`. | Search call receives `tags == ["upgrade", "install"]` and `tag_match == "all"`; query passed unchanged. |
| T-CRUD-07 | `test_memory_search_without_tags_does_not_force_hard_tag_filter` | Call with query only. | Search call gets `tags is None`/absent or empty and `tag_match` default `"any"`; query hashtags are not turned into hard `tags` filter (ranking is handled in `recall.rank`). |
| T-CRUD-08 | `test_memory_search_schema_has_tags_and_tag_match` | Inspect `memory_search` schema. | Properties include `tags` array and `tag_match` enum `["any","all"]`; no `user_id`. |
| T-CRUD-09 | `test_memory_search_rejects_invalid_tag_match` | Call with `tag_match="bogus"`. | Raises `ToolInputError`. |
| T-CRUD-10 | `test_memory_row_and_sources_include_tags_and_verbatim` | Search/list row with metadata `tags`/`verbatim`; also registry-only tags enrichment case; call `call_memory_sources`. | `_memory_row` includes `tags` and `verbatim`; when metadata lacks tags but registry row has tags, row exposes registry tags; `memory_sources` output includes `tags`. |

### `tests/unit/test_capture_fidelity.py` (new, RF-4/RF-8/HP-4 observer skip)

Reuse the `write_transcript` style from `tests/unit/test_archive_sync.py` (`session.start` + `user.message` lines) and a `FakeMemory` recording `metadata`.

| ID | Test | Setup / Action | Assertions |
|---|---|---|---|
| T-CAP-01 | `test_capture_instructions_include_verbatim_and_negative_claim_rules` | Inspect `capture.INSTRUCTIONS`. | Contains a rule requiring shell/PowerShell/Chef/paths/config keys/CLI flags preserved verbatim in backticks; contains a rule forbidding extraction of negative/meta-absence statements (`no memory`, `no stored procedure`, `lacks tool or file access`, `could not verify`). |
| T-CAP-02 | `test_capture_session_attaches_user_hashtags_to_batch_metadata_and_registry` | User message: `"Upgrade #splunk #UniversalForwarder"`; assistant message: `"ok #assistanttag"`; monkeypatch `llm_provider.memory` to return a fake memory (capture_session has no memory-injection arg); call `capture.capture_session(...)`. | Fake `add` metadata has `tags == ["splunk", "universalforwarder"]` (assistant hashtag excluded); linked memory row in registry has same tags. |
| T-CAP-03 | `test_capture_skips_claude_mem_observer_and_subagent_paths` | Parametrize hook input `transcript_path`/`cwd` containing `claude-mem-observer-sessions` and paths containing a `subagents` directory component. Monkeypatch `llm_provider.memory` with a fake; call `capture_session`. | Returned `status == "skipped-observer"`; fake memory is never called; no archive written; no registry row created. |

---

## 2. Phase 2 — Recall Ranking, Session Correlation, Dedupe, Unseen

### `tests/unit/test_config.py`

| ID | Test | Action | Assertions |
|---|---|---|---|
| T-CFG-01 | `test_config_exposes_recall_fidelity_defaults` | Load config in tmp dir with no overrides. | `cfg.max_per_session == 2`; `cfg.sibling_min_score == 0.72`; `cfg.memory_live_transcript_window_seconds == 14400`; `cfg.memory_session_window_seconds == 900`. |
| T-CFG-02 | `test_config_honors_recall_fidelity_overrides_from_config_json` | Write `config.json` with `max_per_session: 3`, `sibling_min_score: 0.8`, `memory_live_transcript_window_seconds: 1800`, `memory_session_window_seconds: 1200`, load. | All four attributes reflect the file values. |
| T-CFG-03 | `test_config_validates_new_numeric_knobs` | Write invalid values (e.g. `max_per_session: -1`, `sibling_min_score: 1.5`, `memory_live_transcript_window_seconds: 10` or non-numeric) and load. | Raises `ConfigError` (fail-loud domain validation). |

### `tests/unit/test_session_context.py` (RF-13/RF-14)

Preserve all existing `TC-PI-01..09`; in particular `TC-PI-06` still resolves `"manual"` when the stale session has no transcript and `TC-PI-07` still returns `manual-YYYYMMDD`.

| ID | Test | Setup / Action | Assertions |
|---|---|---|---|
| T-SES-01 | `test_rf14_assistant_stop_tool_result_and_tool_failure_are_active_evidence` | Parametrize event kind `assistant_stop`, `tool_result`, `tool_failure`; seed a fresh event for a cwd session; resolve with `store`, `env={}`. | Resolves to that session with `source == "hook"`, `matched_on == "cwd"`, `confidence == "high"`. |
| T-SES-02 | `test_rf14_old_event_with_fresh_transcript_mtime_resolves_cwd_high` | Seed `user_prompt` 3000s old for `sess-live` at cwd; create a temp transcript file with current mtime; monkeypatch `transcript.resolve` to return `TranscriptRef(path, "session-state", "sess-live")`; resolve. | Returns `session_id == "sess-live"`, `source == "hook"`, `matched_on == "cwd"`, `confidence == "high"`. |
| T-SES-03 | `test_rf14_old_event_without_transcript_stays_manual` | Existing `TC-PI-06` style: old event, `transcript.resolve` returns `None` or path missing on disk. | `source == "manual"`, `matched_on == "none"`. |
| T-SES-04 | `test_rf14_old_event_with_stale_transcript_mtime_stays_manual` | Same but transcript file mtime is older than cutoff (e.g. 2000s ago). | `source == "manual"`. |
| T-SES-05 | `test_rf14_live_transcript_window_is_configurable_and_bounded` | Event age 3000s; set `cfg.memory_live_transcript_window_seconds = 100`; fresh transcript mtime now; resolve. | Old event is outside live window so not extended; resolves `"manual"`. Also test event age 50s within 100s window with fresh transcript resolves hook/cwd. |
| T-SES-06 | `test_rf14_live_transcript_extension_requires_cwd_root_match` | Old event for cwd A with fresh transcript; resolve with cwd B (no match). | Does not use cwd match from A; falls back to manual (or recency only if fresh candidates exist, per existing rules). |
| T-SES-07 | `test_rf13_manual_session_id_contract_unchanged` | Existing `TC-PI-07` assertion (`manual-\d{8}`, injected timezone preserved). | Still passes unchanged. |

### `tests/unit/test_recall.py` (RF-11/RF-12/RF-15)

| ID | Test | Setup / Action | Assertions |
|---|---|---|---|
| T-REC-TAG-01 | `test_rank_boosts_memories_with_matching_explicit_hashtags` | Two memories with identical vector/recency/project; first has `metadata.tags = ["splunk", "upgrade"]`, second has none. Call `rank(..., query="how to upgrade splunk #splunk #upgrade")`. | Tagged memory ranks first; base-order test with empty query/tags still preserves existing order. |
| T-REC-TAG-02 | `test_rank_boosts_matching_query_words_against_tags` | Same setup, query `"upgrade splunk forwarder"` (no `#`), tagged memory has `["upgrade","splunk"]`. | Tagged memory ranks first; bonus is capped and `final <= 1.0`. |
| T-REC-TAG-03 | `test_rank_without_tags_matches_existing_formula` | Memories with no metadata tags. | Order/score behavior identical to existing `test_rec_03/04/05` assertions (call `rank` directly and compare ordering). |
| T-REC-DED-01 | `test_dedupe_same_session_default_still_one_per_session` | Existing `test_rec_06` input; call bare `dedupe_same_session(hits)`. | Exactly one memory per session (`s1-a`, `s2-a`, `s3-a`) remains; existing test stays green. |
| T-REC-DED-02 | `test_dedupe_same_session_keeps_all_manual_and_memory_add_items` | Three memories with `session_id="manual-20261216"`; two with `session_id="sess-explicit"` and `memory_source="memory_add"`; call with default args. | All five kept regardless of scores/counts. |
| T-REC-DED-03 | `test_dedupe_same_session_allows_two_high_score_siblings` | One normal session with four items in input order with scores: 0.95, 0.80, 0.70, 0.90; call with `max_per_session=2, sibling_min_score=0.72`. | Exact rule applied in input order: keep item if `count == 0` or (`count < 2` and `score >= 0.72`). Kept = `[0.95, 0.80]` (0.70 dropped by `sibling_min_score`; 0.90 blocked because `count` already reached 2). |
| T-REC-DED-04 | `test_dedupe_same_session_first_item_kept_even_below_sibling_min_score` | Session item with score 0.50 only. | Kept (`count == 0` always kept). |
| T-REC-FMT-01 | `test_format_recall_renders_tags_and_groups_consecutive_session_headers` | Three memories: two consecutive with same `session_id="sess-1"`, one with `"sess-2"`; first has `metadata.tags=["splunk","upgrade"]`. Call `format_recall`. | `"[tags: #splunk #upgrade]"` (exact spacing or regex) present; `[session ` appears twice (once per distinct consecutive session), not three times; both texts present; output length <= `max_context_chars`. |
| T-REC-FMT-02 | `test_format_recall_budget_still_enforced_with_tags` | Existing `test_rec_09` scenario plus tags on memories. | `len(ctx) <= 4000`; highest-ranked memory still included. |

### `tests/unit/test_local_swap.py` (RF-10/RF-16)

Monkeypatch `swp._retrieve_hits` to capture filters and return controlled hits; avoid real Qdrant/mem0.

| ID | Test | Setup / Action | Assertions |
|---|---|---|---|
| T-LSW-01 | `test_local_search_tags_any_adds_qdrant_filter_and_post_filters_hits` | Hits: A tags `["splunk","upgrade"]`, B tags `["splunk"]`, C no tags. Call `local_search_memories(..., query="x", tags=["#Splunk","upgrade"], tag_match="any", cfg=cfg)`. | Captured `filters` contains tag-any condition for `["splunk","upgrade"]`; returned IDs include A and B, exclude C (post-filter fallback works even though fake `_retrieve_hits` ignored the filter). |
| T-LSW-02 | `test_local_search_tags_all_requires_every_tag_in_qdrant_and_post_filter` | Same hits; `tags=["splunk","upgrade"]`, `tag_match="all"`. | Captured `filters` wraps existing filters + `{"tags":"splunk"}` and `{"tags":"upgrade"}` under `AND`; returned only A; C and B excluded. |
| T-LSW-03 | `test_local_search_without_tags_does_not_add_tag_filter` | Call without tags. | Captured filters unchanged relative to `scoping.build_search_filters`; all hits eligible. |
| T-LSW-04 | `test_local_search_passes_query_context_to_rank` | Monkeypatch `recall.rank` with a wrapper capturing kwargs; call with query containing `#splunk`. | Captured rank kwargs include `query == original query` and (if used) `query_tags == ["splunk"]`; original keyword `current_project`/`cfg` still passed. |
| T-LSW-05 | `test_is_explicit_recall_query_detection` | Parametrize: `"what is the way to upgrade splunk forwarder that in our memory?"` True; `"remember when we installed splunk"` True; `"splunk #upgrade"` True; `"search memories for splunk"` True; `"hello world"` False; `""` False; phrase from `cfg.on_demand_recall["phrases"]` (case-insensitive) True. | Exact booleans. |
| T-LSW-06 | `test_explicit_recall_bypasses_store_unseen_but_still_marks_injected` | Fake store: `unseen` returns `[]` and records calls; `mark_injected`/`operation` record calls. Fake repo with identity/project. One hit from `_retrieve_hits`; explicit query `"what did we save about splunk?"`; `track_session` active. | Returned memories include the hit; `already_shown_count == 0`; `store.unseen` not called; `mark_injected` called with returned; `store.operation` called; result `succeeded` true. |
| T-LSW-07 | `test_nonexplicit_recall_still_uses_store_unseen` | Same fake store where `unseen` returns `[]`; query `"hello world"`. | `store.unseen` called; returned memories empty; `already_shown_count == len(ranked)`. |

---

## 3. Phase 3 — Cross-Harness Parity

### `tests/unit/test_conversation_mcp.py` / new `tests/unit/test_federation.py`

| ID | Test | Setup / Action | Assertions |
|---|---|---|---|
| T-MCP-DIR-01 | `test_hp1_main_parses_data_dir_and_plugin_data_dir` | Monkeypatch `config.load_config` to a sentinel-returning spy and `ConversationContext`/`mcp_audit.configure` to tiny fakes; set `sys.stdin = io.StringIO("")`; call `mcp.main(["--data-dir", str(target)])` and separately `--plugin-data-dir`. | `load_config` called with `data_dir == str(target)` (or Path equivalent) for both flag spellings; no crash; returns 0. |
| T-MCP-DIR-02 | `test_hp1_install_ps1_registers_mcp_args_with_data_dir` | Static contract check on `scripts/install.ps1` source: `serverEntry`/`entryFile` creation and MCP entry args include `"--data-dir"` with the per-harness data dir variable (`$dd` or `Get-HarnessDataDir`-derived) **inside** the harness loop. | `--data-dir` present in the MCP entry construction; entry file/serverEntry is created per harness (not a single pre-loop shared entry). (Also verify via `install.py` unit if a helper is introduced.) |
| T-MCP-DIR-03 | `test_hp1_explicit_data_dir_precedence_over_env_and_file` | Per the decision recorded for review §2.7: create target dir and another dir configured via `MEM0_CODE_DATA_DIR` / config.json `data_dir`; invoke `mcp.main(["--data-dir", str(target)])` (or the chosen override path) and assert the resolved `cfg.data_dir` follows the agreed precedence rule. | Test locks the agreed precedence; if flag-wins is chosen, explicit `--data-dir` wins over env/config.json; if current order is kept, test documents `env > file > arg`. |
| T-FED-01 | `test_discover_sibling_data_dirs_finds_only_db_dirs_excluding_primary` | Create `tmp/.mem0/{vscode-copilot-plugin,claude-code-plugin,codex-plugin,empty-plugin}`; put `provenance.db` in claude dir and `archive-index.db` in codex dir; primary has provenance. Call `discover_sibling_data_dirs(primary)` (import from `mem0_adapter.federation`). | Returns sorted `[claude-code-plugin, codex-plugin]` (resolved paths), excludes primary and empty dir; does not create any files in empty dir. |
| T-FED-02 | `test_federated_registry_primary_wins_and_cross_machine_fallback` | Primary and sibling registries with different machine_ids; same session id? Use primary session `p`, sibling session `s`. Construct `FederatedRegistry(primary, [sibling])`. | `get_session(sibling_machine, "s")` and `get_session(primary_machine, "s")` both return sibling row (session-id fallback handles machine mismatch); primary row wins for duplicate `(machine, session)`. |
| T-FED-03 | `test_federated_registry_reads_sibling_memories_and_tombstones` | Sibling has linked memory with tags, tombstoned memory, dup-marked memory. | `get_memory`, `session_for_memory`, `get_tombstone`, `is_dup_marked` resolve from sibling when absent in primary. |
| T-FED-04 | `test_federated_registry_list_sessions_merges_dedupes_and_sorts` | Both registries have sessions with overlapping `session_start`; limit test. | Merge dedupes `(machine_id, session_id)`, sorted by `session_start`, respects `limit` after merge if provided. |
| T-FED-05 | `test_federated_registry_writes_only_primary_and_close_closes_all` | Call `upsert_session`, `link_memory`, `advance_cursor`, `set_archive_path`, `update_memory_tags` on federated registry; close. | New/updated data exists only in primary DB; sibling DB byte/content unchanged; `close()` closes primary and sibling connections (subsequent access raises or `con.close` spy called). |
| T-FED-06 | `test_federated_archive_index_searches_siblings_dedupes_and_writes_primary` | Primary/sibling `ArchiveIndex` in separate dirs with sessions; include a duplicate `(machine, session_id)` across both. Call `federated.search("redis", limit=...)`. | Sibling-only session found; duplicate appears once; `limit` applied after dedupe; result order preserves primary relevance first then sibling-only; `upsert`/`remove` affect only primary. |
| T-FED-07 | `test_conversation_context_federates_by_default_but_not_with_injected_slots` | Create primary `cfg` dir and sibling `codex-plugin` with session row. `ctx1 = ConversationContext(cfg)`; `ctx2 = ConversationContext(cfg, registry=custom_reg, archive_index=custom_idx)`. | `call_conversation_list(ctx1, {})` includes sibling session; with injected objects, sibling is not scanned/mixed; `ctx1.close()` closes sibling handles. |
| T-FED-08 | `test_conversation_open_renders_sibling_archive_into_primary_renders` | Sibling codex plugin has session row + archive directory with a minimal readable `events.jsonl`/parser (row `parser` must be a real parser id such as `copilot-events` with matching `events.jsonl` layout, because `viewer.render_archive` calls `get_parser(row["parser"])`); call `call_conversation_open(federated_ctx, {"session_id": sid})`. | Returns `status == "ok"`; `markdown_path` is under primary `cfg.data_dir / "renders"`; title/workspace/status fields resolve from sibling row; no fake path. |
| T-FED-09 | `test_local_swap_attach_reopen_status_finds_sibling_registry_session` | Primary cfg with no session; sibling `claude-code-plugin` registry has session row with existing archive path; hit metadata references sibling session/machine. Call `swp._attach_reopen_status(cfg, [hit])` (or `local_search_memories` with fake retrieve). | Reopen status finds the sibling session (e.g. `archive_path`/`title`/`source_harness` populated; no `no-archive` for an existing sibling archive). |

### `tests/unit/test_transcript_resolve.py` (HP-3)

Set `CLAUDE_CONFIG_DIR` and `CODEX_HOME` to `tmp_path` subdirs via `monkeypatch.setenv`; use injected `home=tmp_path/"home"` so real user dirs are never touched.

| ID | Test | Setup / Action | Assertions |
|---|---|---|---|
| T-TRA-CC-01 | `test_resolve_discovers_claude_code_projects_transcript` | Create `<CLAUDE_CONFIG_DIR>/projects/-c-git-proj/<SID>.jsonl`; call `resolve(SID, None, home=...)`. | Returns `TranscriptRef` with `.kind == "claude-code"`, `.path == file`, `.session_id == SID`. |
| T-TRA-CC-02 | `test_resolve_claude_code_excludes_observer_and_subagents` | Create `projects/claude-mem-observer-sessions/<SID>.jsonl` and a real `projects/good/<SID>.jsonl`; also a path with `subagents` component. | Picks the real file; if only observer/subagents candidates exist returns `None`. |
| T-TRA-CC-03 | `test_resolve_discovers_codex_sessions_transcript` | Create `<CODEX_HOME>/sessions/2026/12/16/rollout-2026-12-16T00-00-00-<SID>.jsonl`; call resolve. | Returns kind `"codex"`, path == file. |
| T-TRA-CC-04 | `test_resolve_precedence_remains_copilot_payload_then_claude_then_codex` | Create all candidates with same SID; remove in order. Also cover workspaceStorage/custom-root candidates vs Claude/Codex. | Session-state wins over payload/Claude/Codex; payload wins over Claude/Codex; existing steps 3 (workspaceStorage) and 4 (custom roots) win over Claude/Codex (Claude/Codex lookup occurs before returning `None`); Claude wins over Codex when both exist. |
| T-TRA-CC-05 | `test_transcript_kinds_include_claude_code_and_codex` | Inspect `TRANSCRIPT_KINDS`. | Contains `"claude-code"` and `"codex"` in addition to existing kinds. |

### `tests/unit/test_parsers.py` (HP-4)

Add a fixture builder `write_claude_21x(path, *, include_disconnected=False)` producing JSONL lines in this order:
`queue-operation`, `user` (uuid u1, sessionId, timestamp T1, cwd), `assistant` (a1, parent u1, T2), `attachment` (uuid att, parent a1, T3), `user` (u2, parent a1, T4), `assistant` (a2, parent u2, T5), `file-history-snapshot`, `last-prompt` (leafUuid), `atis-latch`. Include a trailing attachment with a uuid and timestamp T6 (later than all messages) so the old anchor bug is observable.

| ID | Test | Action | Assertions |
|---|---|---|---|
| T-PAR-CC-01 | `test_claude_parser_preserves_earliest_session_start` | Parse fixture. | `parsed.session_start` equals the first timestamp (T1/queue timestamp if first), not the last line timestamp. |
| T-PAR-CC-02 | `test_claude_parser_active_branch_ignores_trailing_non_message_uuid_records` | Parse fixture. | `parsed.records` contains all user/assistant turns (`first`, `reply1`, `second`, `reply2`) in file order; trailing attachment/snapshot/queue/atis do not truncate the chain. |
| T-PAR-CC-03 | `test_claude_parser_uses_last_prompt_leaf_uuid_when_needed` | Fixture where latest user/assistant chain is referenced by `last-prompt.leafUuid` and a later non-message uuid has an unrelated parent. | Parser anchors on message chain / leafUuid and returns the full latest conversation chain. |
| T-PAR-CC-04 | `test_claude_parser_sidechain_nodes_stay_excluded` | Add `isSidechain: true` assistant node between chain nodes. | Sidechain node is not included in records. |
| T-PAR-CC-05 | `test_claude_parser_start_offset_disconnected_parent_subchains` | Write first turn lines, record byte offset; append turn 2 and a second disconnected branch whose `parentUuid` points before the offset (or is `None`). Parse with `start_offset=offset`. | Records include all new non-sidechain user/assistant nodes in file order, with no duplicates and no old turn records re-emitted. |
| T-PAR-CC-06 | `test_claude_parser_does_not_regress_existing_fixture` | Parse `tests/fixtures/transcripts/claude_code_sample.jsonl`. | Existing parser assertions remain true (no crash, records match expected basics). |

### `tests/unit/test_install_harnesses.py` (HP-1/HP-5/HP-6/HP-7/HP-8)

| ID | Test | Action | Assertions |
|---|---|---|---|
| T-INS-CC-01 | `test_remove_claude_block_preserves_foreign_hook_on_same_event` | Build settings with `hooks.Stop = [foreign_group, managed_group]` (managed from `render_claude_hooks`/`merge_claude_block`) and `hooks.PreToolUse` custom. Call `remove_claude_block`. | Only managed dispatcher/harness claude-code group removed (matched by command containing `dispatcher.py` + `--harness claude-code`); foreign group on `Stop` stays; `PreToolUse` byte-identical; existing top-level `_mem0_companion` marker removed; if an event list becomes empty the event key is removed. |
| T-INS-CC-02 | `test_remove_claude_block_handles_managed_by_marker_group` | Group carrying `"_managed_by": "mem0-companion"` (or `"_mem0_companion"`) inside the group dict. | Removed even if command wording differs; unrelated groups untouched. |
| T-INS-CC-03 | `test_claude_coverage_includes_session_start_in_medium_and_full` | Render `render_claude_hooks(..., coverage="medium")` and `"full"`. | `"SessionStart"` in both; command has `session-start --harness claude-code` and timeout `6`; `minimum` unchanged (does not gain SessionStart). |
| T-INS-CC-04 | `test_detect_claude_conflicts_flags_claude_mem_plugin` | Settings with `enabledPlugins: {"claude-mem@thedotmack": true}`, `false`, and absent. | True case returns non-empty list mentioning `claude-mem`; false/absent return `[]`. |
| T-INS-CC-05 | `test_codex_hooks_render_targets_and_shape` | Call `render_codex_hooks(...)` with data dir; check `harness_targets("codex")` too (requires adding `"hooks": ".codex/hooks.json"` to `HARNESS_TARGETS["codex"]`). | `harness_targets("codex")["hooks"].name == "hooks.json"` and parent `.codex`; rendered object has `SessionStart` (timeout 10), `UserPromptSubmit` (15), `PreCompact` (10, action `flush --reason pre-compact`), `Stop` (15); commands include `--harness codex --plugin-data-dir "<dir>"`. |
| T-INS-CC-06 | `test_codex_hooks_merge_remove_preserve_foreign_and_idempotent` | Merge rendered block into settings containing foreign `Stop`/`UserPromptSubmit` hooks and unrelated `PreToolUse`; merge twice; then remove. | Foreign groups preserved; second merge does not duplicate managed groups; remove deletes only managed codex dispatcher groups/`_managed_by` groups, removes empty events, preserves foreign and unrelated events. |
| T-INS-CC-07 | `test_set_codex_feature_flag_matrix` | Test empty string, existing `[features]` with other keys, existing `codex_hooks = false`, existing `true`, and idempotent call. | Ensures `codex_hooks = true` under `[features]`; preserves other keys/tables; no duplicate key; second call identical. |
| T-INS-CC-08 | `test_codex_mcp_server_args_include_data_dir` | Use `set_codex_mcp_server` with an entry built like installer; also test `scripts/install.ps1` static contract (or installer helper) for per-harness `--data-dir` in args. | Written `[mcp_servers.mem0-companion] args` contains `--data-dir` and the codex plugin dir; other servers and keys untouched. |
| T-INS-CC-09 | `test_upsert_and_remove_instruction_block_preserve_existing_content` | On a tmp file with existing `CLAUDE.md` text: upsert block (markers `<!-- mem0-companion:start -->`/`end`); upsert same again; upsert different block; remove. Also test absent path. | Existing content byte-preserved outside markers; block appended; second upsert idempotent (`unchanged`); third replaces only marker block; remove leaves existing content and no markers; absent remove does not create file; absent upsert creates file with markers. |
| T-INS-CC-10 | `test_instruction_block_template_contains_verbatim_and_tags_guidance` | Inspect `docs/templates/copilot-instructions-memory.md` and `.github/copilot-instructions.md`. | Both contain verbatim/tags/tag_match guidance and markers; no stale instruction to use `mem0-local`. |
| T-INS-CC-11 | `test_hp8_verified_resume_hosts_include_claude_code_and_codex` | Inspect `scoping.VERIFIED_RESUME_HOSTS`; call `scoping.resume_command`. | Hosts set includes `{"vscode","copilot-cli","claude-code","codex"}`; `claude --resume s1` / `codex resume s1` returned without `verified_only=False`. |
| T-INS-CC-12 | `test_reopen_tests_updated_for_verified_claude_code` | Existing `tests/unit/test_reopen.py`: update `test_reopen_04` and `test_reopen_06` expectations/inputs for Phase-1 verified hosts (either assert terminal-cli + command for claude-code, or use an unknown host to keep the archive/no-command intent). Also update `tests/unit/test_scoping.py` assertions for claude-code/codex. | Existing suite green with new contract. |

---

## 4. Phase 4 — Runtime LLM Hardening and Gateway Patcher

### `tests/unit/test_llm_provider_logic.py` (LLM-1/LLM-2/LLM-3)

| ID | Test | Setup / Action | Assertions |
|---|---|---|---|
| T-LLM-WRAP-01 | `test_wrap_generate_response_normalizes_developer_and_joins_system_messages` | Fake LLM with `generate_response(self, messages, **kw)` recording args/kwargs and returning a sentinel. Wrap via `llm_provider._wrap_generate_response_messages(fake)`. Call with messages `[developer, system, user, system]` (also call with `messages=` keyword). | Underlying receives one leading system message with content joined in encounter order by `"\n\n"`; no `developer` role remains; user message preserved; kwargs forwarded; return value forwarded. |
| T-LLM-WRAP-02 | `test_wrap_generate_response_leaves_already_single_system_unchanged` | Messages `[system, user]`. | Output passed through with one system message, same content. |
| T-LLM-WRAP-03 | `test_pin_llm_applies_wrapper_to_anthropic_and_aws_bedrock` | Construct fake LLM objects with `client` stub and provider strings `"anthropic"`/`"aws_bedrock"`; call `_pin_llm` (or `build_llm` with fakes) and invoke `generate_response`. | Wrapper is active for both providers; normalization happens (verify fake underlying gets normalized messages). |
| T-LLM-BED-01 | `test_aws_bedrock_test_connection_suppressed_by_default` | Inject fake `mem0.llms.aws_bedrock.AWSBedrockLLM` (and fake factory) into `sys.modules`; call the llm_provider build path for provider `aws_bedrock` with default `verify_connection` absent/false. | Fake `_test_connection` was not invoked during construction/startup (no ListFoundationModels call). |
| T-LLM-BED-02 | `test_aws_bedrock_test_connection_runs_when_verify_connection_true` | Same with `cfg.llm["verify_connection"] = True`. | Fake `_test_connection` was invoked (opt-in verification preserved). |
| T-LLM-OSS-01 | `test_upstream_mirror_optional` | `@pytest.mark.external` + skip when `<MEM0_OSS_ROOT>/mem0/llms/{aws_bedrock,anthropic}.py` absent; if present, inspect source. | `aws_bedrock._format_messages_anthropic` handles `developer` and joins multiple system parts; `_test_connection` gated by `getattr(self.config, "verify_connection", False)`; `anthropic.generate_response` joins system/developer parts. |

### `tests/unit/test_patch_copilot_gateway.py` (new, GW-1..GW-5)

Use `importlib.util.spec_from_file_location` (same pattern as `test_patch_stack_mcp.py`) to load `scripts/patch_copilot_gateway.py`. Build a synthetic minified bundle fixture containing:
- aliases: `fe.LanguageModelChatMessage.User`, `(0,Sc.randomUUID)()`, `throw new Wt(503,`, and `oB(j.callId,()=>` inside `processAnthropicMessages`;
- methods: `async processResponsesApi(e){...}`, `async processStreamingResponsesApi(e,r,n,i,o){...}`, `async processAnthropicMessages(e){...}`, `async processStreamingAnthropicMessages(e,r,n,i,o,s){...}`, plus helper methods `redactPromptString`, `flattenMessageContent`, `injectSystemPrompt`, `convertAnthropicContentToLMParts`, and **`anthropicMessagesToLmMessages`** (single-l `Lm`);
- methods contain braces inside strings/comments and nested template literals `${...}` to exercise balanced scanning.

| ID | Test | Action | Assertions |
|---|---|---|---|
| T-GW-01 | `test_extract_aliases_extracts_actual_minified_identifiers` | `extract_aliases(FIXTURE)`. | Returns `vscode_ns="fe"`, `uuid_call="Sc"`, `http_err="Wt"`, `tool_id_fn="oB"`. Also a second fixture with `oB(j.callId, (()=>...)` still extracts `oB`. |
| T-GW-02 | `test_extract_aliases_fails_clearly_when_anchor_missing` | Remove each anchor in turn (e.g. `LanguageModelChatMessage.User`, `randomUUID`, `throw new Wt(503,`, `oB(...callId...`). | Raises `GatewayPatchError` whose message names the missing alias/anchor; does not return partial wrong aliases. |
| T-GW-03 | `test_replace_js_method_handles_braces_strings_comments_and_nested_templates` | Place a method with `"}"`, `// }`, `/* } */`, `` `${ {a:1} }` `` inside; replace it with a new method. | Old method body gone; new method source inserted exactly; surrounding methods/bytes unchanged; resulting string is valid enough that a brace balance counter ends at zero. |
| T-GW-04 | `test_replace_js_method_errors_when_signature_missing` | Call with nonexistent signature. | Raises `GatewayPatchError` naming signature. |
| T-GW-05 | `test_patch_bundle_adds_marker_once_and_is_idempotent` | `once = patch_bundle(FIXTURE)`; `twice = patch_bundle(once)`. | `MARKER` appears exactly once in `once`; `is_patched(once) is True`; `twice == once`; each of the four gateway method names appears once; `anthropicMessagesToLmMessages` present (not the double-l typo). |
| T-GW-06 | `test_responses_patch_handles_developer_tools_and_function_calls` | Inspect patched source of `processResponsesApi` and `processStreamingResponsesApi`. | `role==="developer"` mapped to User with `[Developer]:`; `role==="system"` mapped with `[System]:`; `e.tools` mapped to `{name, description, inputSchema}` including `t.function` fallback; `tool_choice==="required"` => Required, `"none"` omits tools, else Auto; `function_call` parsed and coalesced into `LanguageModelToolCallPart`; `function_call_output` matched to preceding call -> `LanguageModelToolResultPart` with TextPart or orphan text fallback; non-stream output includes `function_call` items with `id: "fc_"`, `call_id`, `name`, `arguments`, `status: "completed"`; streaming emits `response.output_item.added`, `response.function_call_arguments.delta`, `.done`, `response.output_item.done`, includes items in `response.completed`, and uses `countTokens` with `Math.ceil(length/4)` fallback. |
| T-GW-07 | `test_anthropic_messages_patch_normalizes_developer_and_uses_converter` | Inspect patched source of `processAnthropicMessages` and `processStreamingAnthropicMessages`. | Both pre-normalize `role==="developer"` to user with `[Developer]: ` prefix; both call `this.anthropicMessagesToLmMessages(...)` on normalized messages; no raw direct `convertAnthropicContentToLMParts` path remains for normal message conversion. |
| T-GW-08 | `test_anthropic_streaming_state_machine_and_usage_patch` | Inspect patched source of `processStreamingAnthropicMessages`. | Contains `nextIdx`, `openTextIdx`, `sawToolUse`; text delta opens text block with `nextIdx++`; tool call closes open text block before `content_block_start` tool_use, increments index, emits `input_json_delta` and stop; stream end closes open text block or emits empty text start+stop when `nextIdx===0`; `stop_reason` is `tool_use` when tool seen else `end_turn`; token counts computed with `countTokens` fallback `Math.ceil(.../4)` and present in `message_start`/`message_delta` usage. |
| T-GW-09 | `test_discover_extension_js_sorts_semver_descending` | Monkeypatch `Path.home` to tmp with `.vscode/extensions/...-2.9.0/dist/extension.js` and `...-2.15.2/dist/extension.js`; separately add `.vscode-insiders/extensions/...-2.14.0/dist/extension.js` to prove cross-root semver sorting; also test equal-version tie (`.vscode` preferred over `.vscode-insiders`); test missing -> None. | Picks `2.15.2` over `2.9.0` and `2.14.0` (true semver, not lexicographic, across both roots); deterministic tie-break; returns `None` when absent. |
| T-GW-10 | `test_cli_check_not_installed_exits_zero` | Monkeypatch `Path.home` to empty tmp; call `gw.main(["--check"])` with capsys. | Return code 0; stdout parses as JSON with `status == "not-installed"`. |
| T-GW-11 | `test_cli_apply_check_revert_roundtrip` | Create temp extension bundle (synthetic fixture); run `--check` (expect `unpatched`), `--apply`, `--check`, `--apply` again, `--revert`, `--revert` again. | `--apply` writes marker, creates `.mem0-orig.bak` equal to original; second apply returns `already-patched` and does not alter file or backup; `--check` says `patched`; `--revert` restores byte-for-byte original and removes marker; second revert returns `no-backup` without altering file. All exit 0. |
| T-GW-12 | `test_cli_apply_with_explicit_extension_js_and_missing_file` | `--apply --extension-js <temp fixture>`; then `--extension-js <missing>`. | First patches specified file; missing path exits non-zero with clear error JSON/message (no traceback). |
| T-GW-13 | `test_cli_apply_on_unpatchable_bundle_fails_without_backup` | Bundle missing one alias/method. | Exit non-zero; original file unchanged; no backup file created or backup not overwritten. |

---

## 5. Final verification checklist

Run in `C:\git\mem0-companion` (use the repo venv `python` if available):

1. Phase 1: `python -m pytest tests/unit/test_tags.py tests/unit/test_provenance.py tests/unit/test_memory_add.py tests/unit/test_memory_crud.py tests/unit/test_capture_fidelity.py -q`
2. Phase 2: `python -m pytest tests/unit/test_config.py tests/unit/test_session_context.py tests/unit/test_recall.py tests/unit/test_local_swap.py -q`
3. Phase 3: `python -m pytest tests/unit/test_conversation_mcp.py tests/unit/test_federation.py tests/unit/test_transcript_resolve.py tests/unit/test_parsers.py tests/unit/test_install_harnesses.py tests/unit/test_reopen.py tests/unit/test_reopen_contract.py tests/unit/test_scoping.py -q`
4. Phase 4: `python -m pytest tests/unit/test_llm_provider_logic.py tests/unit/test_patch_copilot_gateway.py -q`
5. Full suite: `python -m pytest tests/unit -q`
6. Optional read-only check only: `python scripts/patch_copilot_gateway.py --check` (do **not** `--apply` to the real installed extension without explicit approval).
