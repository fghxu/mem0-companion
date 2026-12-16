# Phase 1 Report — Tags & Verbatim Mode

Branch `master` @ `439bfe2`. No commits made; all changes left in the working tree.

## 1. Status

**Complete.** All Phase 1 scope items (tags.py, provenance tags_json, capture
verbatim instructions + passive hashtags + observer skip, conversation_mcp
verbatim/tags/tag_match, local_swap payload helper + tag filter) implemented via
red/green TDD; targeted and full unit suites green except one pre-existing,
environment-caused failure (see §6).

## 2. Commands & results

Targeted Phase 1 files (red first, then green after each implementation step):

```
python -m pytest tests/unit/test_tags.py tests/unit/test_provenance.py tests/unit/test_memory_add.py tests/unit/test_memory_crud.py tests/unit/test_capture_fidelity.py -q
```

Result: **75 passed, 0 failed, 0 skipped** (verified via junit xml:
`total=75 failures=0 errors=0 skipped=0`).

Full unit suite (regression check):

```
python -m pytest tests/unit -q
```

Result: **889 tests, 1 failed, 0 errors, 0 skipped** (junit xml counts). The single
failure is `tests/unit/test_install_driver_contract.py::test_ins_09_what_if_prints_plan_and_writes_nothing`,
which is **pre-existing and environment-caused** — reproduced identically at clean
HEAD `439bfe2` in a throwaway worktree. Failure tail:

```
E   AssertionError: -WhatIf must succeed:
E     install.ps1: Program 'python.exe' failed to run: An error occurred trying to start process
E     'C:\git\ad-hoc\mem0-install\.venv\Scripts\python.exe' ... An Application Control policy
E     has blocked this file. At C:\git\mem0-companion\scripts\install.ps1:93 char:5
E     +     & $VenvPy @cmdArgs
E   assert 1 == 0
```

Red-phase evidence (each suite was run and observed failing before implementing):
- `test_tags.py`: 7 errors `ModuleNotFoundError: No module named 'tags'`.
- `test_provenance.py` (3 new): `TypeError: Registry.link_memory() got an unexpected keyword argument 'tags'` + missing `tags_json` column.
- `test_capture_fidelity.py`: 10 failures (missing INSTRUCTIONS rules, no `md["tags"]`, no `skipped-observer` status, `nothing-to-flush` for claude/codex = NEW-1).
- `test_memory_add.py` (11 new): `ToolInputError: Unknown argument: tags` / `verbatim`.
- `test_memory_crud.py` (10 new): `Unknown argument: tags` / `tag_match`, missing schema keys.

## 3. Files changed

`git status --short`:

```
 M adapter/mem0_adapter/capture.py
 M adapter/mem0_adapter/conversation_mcp.py
 M adapter/mem0_adapter/local_swap.py
 M adapter/mem0_adapter/provenance.py
A  docs/handoff-2026-12-16/recall-fidelity-review-response.md
 M docs/handoff-2026-12-16/review-findings-recall-fidelity.md
 M tests/acceptance/tdd-test-cases-recall-fidelity.md
 M tests/unit/test_memory_add.py
 M tests/unit/test_memory_crud.py
 M tests/unit/test_provenance.py
?? "New folder/"
?? adapter/mem0_adapter/tags.py
?? img/
?? tests/unit/test_capture_fidelity.py
?? tests/unit/test_tags.py
```

(The `docs/handoff-2026-12-16/*` and `tests/acceptance/*` entries plus `img/` and
`New folder/` were already present in the working tree at task start and were not
touched by me.)

`git diff --stat` (tracked files; new files are untracked so absent here):

```
 adapter/mem0_adapter/capture.py                    |  60 ++++++-
 adapter/mem0_adapter/conversation_mcp.py           | 147 +++++++++++++++--
 adapter/mem0_adapter/local_swap.py                 |  36 +++++
 adapter/mem0_adapter/provenance.py                 |  38 ++++-
 .../review-findings-recall-fidelity.md             |  13 +-
 tests/acceptance/tdd-test-cases-recall-fidelity.md |  79 +++++++--
 tests/unit/test_memory_add.py                      | 178 ++++++++++++++++++++-
 tests/unit/test_memory_crud.py                     | 167 +++++++++++++++++++
 tests/unit/test_provenance.py                      |  70 +++++++-
 9 files changed, 746 insertions(+), 42 deletions(-)
```

New (untracked) files I created: `adapter/mem0_adapter/tags.py`,
`tests/unit/test_tags.py`, `tests/unit/test_capture_fidelity.py`, and this report.

## 4. TDD coverage

| Test ID | Status | Location |
|---|---|---|
| T-TAG-01 | implemented | `tests/unit/test_tags.py::test_tags_module_is_stdlib_only_and_max_is_20` |
| T-TAG-02 | implemented | `test_has_fenced_code_detects_backtick_and_tilde_fences` |
| T-TAG-03 | implemented | `test_normalize_tag_and_normalize_tags` |
| T-TAG-04 | implemented | `test_normalize_tags_caps_at_20` |
| T-TAG-05 | implemented | `test_extract_hashtags_from_runbook_ignores_code_headings_numeric_and_urls` |
| T-TAG-06 | implemented | `test_extract_hashtags_ignores_tilde_fences_and_inline_code` |
| T-TAG-07 | implemented | `test_merge_tags_explicit_then_inline_dedupe_and_cap` |
| T-PRV-TAG-01 | implemented | `tests/unit/test_provenance.py::test_registry_migrates_legacy_memories_to_add_tags_json` |
| T-PRV-TAG-02 | implemented | `test_link_memory_persists_tags_and_none_preserves_previous_tags` |
| T-PRV-TAG-03 | implemented | `test_update_memory_tags_and_readers_parse_tags` |
| T-ADD-01 | implemented | `tests/unit/test_memory_add.py::test_verbatim_true_calls_add_infer_false_without_llm` |
| T-ADD-02 | implemented | `test_verbatim_false_forces_infer_true_with_instructions` |
| T-ADD-03 | implemented | `test_verbatim_omitted_fenced_code_under_4000_auto_selects_verbatim` |
| T-ADD-04 | implemented | `test_verbatim_omitted_fenced_code_over_4000_falls_back_to_infer_true` |
| T-ADD-05 | implemented | `test_verbatim_omitted_plain_prose_falls_back_to_infer_true` |
| T-ADD-06 | implemented | `test_verbatim_redacts_secrets_but_preserves_commands_and_os_paths` |
| T-ADD-07 | implemented | `test_memory_add_merges_tags_into_metadata_and_registry` |
| T-ADD-08 | implemented | `test_memory_add_prompt_typeerror_retries_without_prompt` |
| T-ADD-09 | implemented | `test_memory_add_schema_has_verbatim_and_tags` |
| T-ADD-10 | implemented | `test_memory_add_response_includes_verbatim_and_tags_on_error` |
| T-CRUD-01 | implemented | `tests/unit/test_memory_crud.py::test_memory_update_with_tags_updates_registry_and_payload` |
| T-CRUD-02 | implemented | `test_memory_update_without_tags_preserves_existing_tags_and_skips_payload_patch` |
| T-CRUD-03 | implemented | `test_memory_update_with_empty_tags_clears_tags` |
| T-CRUD-04 | implemented | `test_memory_update_survives_payload_patch_exception` |
| T-CRUD-05 | implemented | `test_memory_update_schema_has_tags` |
| T-CRUD-06 | implemented | `test_memory_search_forwards_explicit_tags_and_tag_match` |
| T-CRUD-07 | implemented | `test_memory_search_without_tags_does_not_force_hard_tag_filter` |
| T-CRUD-08 | implemented | `test_memory_search_schema_has_tags_and_tag_match` |
| T-CRUD-09 | implemented | `test_memory_search_rejects_invalid_tag_match` |
| T-CRUD-10 | implemented | `test_memory_row_and_sources_include_tags_and_verbatim` |
| T-CAP-01 | implemented | `tests/unit/test_capture_fidelity.py::test_capture_instructions_include_verbatim_and_negative_claim_rules` |
| T-CAP-02 | implemented | `test_capture_session_attaches_user_hashtags_to_batch_metadata_and_registry` |
| T-CAP-03 | implemented | `test_capture_skips_claude_mem_observer_and_subagent_paths` (parametrized: 3 keys × 2 flavours) |
| T-CAP-04 | implemented | `test_capture_end_to_end_extracts_claude_code_and_codex_transcripts` (NEW-1 fixed now, as permitted) |

Extra tests beyond the mandated IDs:
- `test_memory_add.py::test_memory_add_rejects_non_bool_verbatim` — RF-1 non-bool
  `verbatim` → `ToolInputError` (mandated by the task scope item 4; the TDD table has
  no dedicated ID for it).
- `test_tags.py::test_extract_hashtags_ignores_tilde_fences_and_inline_code` also
  asserts the `}`-lookahead case (`#upgrade_)`) from TDD §0 item 22.

## 5. Decisions & deviations

1. **NEW-1 implemented in Phase 1** (`capture.py` `to_messages(parsed.records if
   parsed.records else parsed.events)`). The task allowed deferring T-CAP-04 to
   Phase 3 or fixing NEW-1 now; the one-line fix made an end-to-end regression test
   cheap, so I did it now.
2. **`tags.py` extraction regex** follows TDD §0 item 10 + §0 item 22, not the raw
   spec §3.1 code: `{0,63}` (single-letter tags allowed), trailing `._/-` stripped
   after matching, and `\}` added to the lookahead. `normalize_tag`/`normalize_tags`
   are byte-identical to spec §3.1 (explicit-tag behavior unchanged).
3. **`_memory_row` tag enrichment** happens in `_with_registry_provenance` (which
   already fetches the registry row for `memory_list`): when payload metadata lacks
   tags but the registry row has them, the registry value is copied into metadata
   before `_memory_row` reads it. This keeps `_memory_row` a pure formatter and
   satisfies T-CRUD-10's registry-only-tags case. `call_memory_search` rows are not
   registry-enriched (unchanged call path); only `memory_list` is, matching existing
   behavior.
4. **`call_memory_update` payload patch** is wrapped twice (helper returns False on
   any exception, and the caller additionally swallows exceptions) per TDD §0 item 5
   and T-CRUD-04, so a raising double cannot fail the text update.
5. **`set_memory_payload_fields`** uses `memory(cfg).vector_store.update(vector_id=…,
   payload=…)` (verified present in the vendored
   `C:\git\github\mem0-oss\mem0\vector_stores\qdrant.py:518`). It never raises;
   returns bool.
6. **Observer skip** checks `transcript_path`/`transcriptPath`/`cwd` before opening
   the Registry, and `ref.path` right after `resolve_transcript`, per TDD §0 item 7.
   Matching: substring `claude-mem-observer-sessions`, or a path *component* equal to
   `subagents` (backslashes normalized to `/`). Returns `{"status":
   "skipped-observer"}`.
7. **Passive capture tags** are extracted per batch from `role == "user"` messages
   only, set as `md["tags"]` when non-empty, and passed as `tags=batch_tags or None`
   to `link_memory` (TDD §0 item 6). Assistant hashtags are excluded (asserted).
8. **`local_search_memories`** gained only `tags`/`tag_match` (Phase 1). The
   `is_explicit_recall_query` unseen bypass and `recall.rank` tag boost are Phase 2
   and were NOT added. The tag filter merges into Qdrant filters (`{"tags": [...]}`
   for any; `{"AND": [...]}` for all) AND applies an in-memory post-filter on hits,
   per spec §3.4.
9. **T-ADD-04 fence**: the TDD text says a ` ```powershell ` block >4000 chars; I
   build a 4000< len <20000 content with a normal triple-backtick fence. No
   deviation in behavior.
10. No spec/TDD errors found that blocked work. Minor observation: T-CRUD-02's
    "payload helper not called (or called only with text path)" — I implemented the
    strict reading (helper not called at all when `tags` absent).

## 6. Discoveries

- **NEW-1** (`capture.py:344` pre-change): `normalizer.to_messages(parsed.events, …)`
  sent raw claude/codex dicts through `copilot_events.records_from_events`, yielding
  zero messages for those harnesses. **Fixed** (Phase 1, with T-CAP-04 regression).
- **Pre-existing test failure** `tests/unit/test_install_driver_contract.py::test_ins_09_what_if_prints_plan_and_writes_nothing`:
  `scripts/install.ps1:93` invokes `C:\git\ad-hoc\mem0-install\.venv\Scripts\python.exe`,
  which this machine's Application Control policy blocks. Reproduces at clean HEAD
  `439bfe2` (verified in a temporary worktree, since removed). **Left as-is** —
  environment issue, unrelated to Phase 1, and not in scope.
- `Registry.link_memory` ON CONFLICT deliberately omits `session_id` (S710); I added
  `tags_json=COALESCE(excluded.tags_json, memories.tags_json)` alongside it, so a
  re-link with `tags=None` preserves prior tags and never steals the session
  (asserted in T-PRV-TAG-02).
- `session_for_memory` selects `m.*`, so `tags_json` flows automatically; the shared
  `_parse_tags` helper adds the parsed `"tags"` list to all three readers and is
  tolerant of malformed JSON (returns `[]`).
- `test_memory_crud.py`'s `Registry` test wrapper needed `update_memory_tags` and
  `get_memory` delegation added (done in the test file, not production code).

## 7. Reviewer checklist

Reproduce:

```
python -m pytest tests/unit/test_tags.py tests/unit/test_provenance.py tests/unit/test_memory_add.py tests/unit/test_memory_crud.py tests/unit/test_capture_fidelity.py -q
python -m pytest tests/unit -q
```

Expected: 75 passed; 889 tests / 1 failed (`test_ins_09`, pre-existing env issue —
confirm by checking out `439bfe2` in a worktree and running that one test).

Key assertions / files to inspect:
- `adapter/mem0_adapter/tags.py` — `_HASHTAG_RE` lookahead includes `\}`; extraction
  strips trailing `._/-`; `normalize_tag` unchanged from spec §3.1.
- `adapter/mem0_adapter/provenance.py` — `_migrate()` adds `memories.tags_json`;
  `link_memory` COALESCE; `update_memory_tags`; `_parse_tags` in the three readers.
- `adapter/mem0_adapter/capture.py` — `MEMORY_ADD_INSTRUCTIONS` (RF-3 exact text);
  two RF-4 rules appended to `INSTRUCTIONS`; `_is_observer_path`/`_hook_input_is_observer`
  called before Registry open and after `resolve_transcript`; batch `md["tags"]` +
  `link_memory(tags=…)`; NEW-1 `parsed.records if parsed.records else parsed.events`.
- `adapter/mem0_adapter/conversation_mcp.py` — RF-1 resolution table; RF-2 verbatim
  path uses `memory_core.redact` only (no home-path replacement); `prompt=` with
  `TypeError` retry; `verbatim`/`tags` in success AND error responses; `tags`/
  `tag_match` schema + validation; `_memory_row` `tags`/`verbatim`;
  `_with_registry_provenance` registry-tag enrichment; `call_memory_sources` `tags`.
- `adapter/mem0_adapter/local_swap.py` — `set_memory_payload_fields` (never raises);
  `local_search_memories(tags=, tag_match=)` filter merge + in-memory post-filter.

Uncertainties:
- Whether Phase 2 expects `call_memory_search` rows to be registry-tag-enriched too
  (currently only `memory_list` is, matching the pre-existing enrichment path).
- `set_memory_payload_fields` assumes the mem0 `Memory.vector_store` attribute; a
  future mem0 refactor could rename it (helper degrades to `False`, which is safe).

## 8. Next-phase preconditions

Phase 2 can assume:
- `mem0_adapter.tags` exists with `MAX_TAGS`, `has_fenced_code`, `normalize_tag`,
  `normalize_tags`, `extract_hashtags`, `merge_tags` (stdlib-only).
- `Registry` persists and returns `tags` (list) on `get_memory`,
  `memories_for_session`, `session_for_memory`; `link_memory(..., tags=)` and
  `update_memory_tags(memory_id, tags)` exist.
- `capture_session` writes user-turn hashtags into batch metadata `tags` and the
  registry; observer/subagent transcripts return `skipped-observer` before any row.
- `memory_add` stores `metadata["tags"]` and `metadata["verbatim"]`; `memory_search`
  forwards `tags`/`tag_match` into `local_search_memories`; `_memory_row` exposes
  `tags`/`verbatim`.
- `local_search_memories` accepts `tags`/`tag_match` (Phase 2 still needs to add
  `is_explicit_recall_query` unseen bypass and the `recall.rank` tag-overlap boost —
  neither was added here).
- `local_swap.set_memory_payload_fields(cfg, memory_id, fields) -> bool` exists.
- `MEMORY_ADD_INSTRUCTIONS` and hardened `INSTRUCTIONS` live in `capture.py`.
- Full unit suite is green except the pre-existing `test_ins_09` environment failure.
