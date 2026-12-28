# Phase 2 report — Recall Ranking, Session Correlation, Dedupe, Unseen

Date: 2026-12-16 · Branch: `master` (on top of uncommitted Phase 1 changes) · No commits made.

## 1. Status

**Complete.** All Phase 2 test IDs implemented red→green; full unit suite green except the
one pre-existing environment failure (`test_ins_09`, App Control blocks an external venv
python — same failure documented in the Phase 1 report).

## 2. Commands & results

Red/green sequence (each feature: append tests → observe red → implement → green):

| Command | Result |
|---|---|
| `python -m pytest tests/unit/test_config.py -q` (after T-CFG red) | 73 passed |
| `python -m pytest tests/unit/test_trigger.py -q` (after T-TRG-TAG red) | 5 passed |
| `python -m pytest tests/unit/test_session_context.py -q` (after RF-14 red) | 25 passed |
| `python -m pytest tests/unit/test_recall.py -q` (after T-REC red) | 19 passed |
| `python -m pytest tests/unit/test_local_swap.py -q` (after T-LSW red) | 28 passed |

Targeted Phase 2 run (final):

```
python -m pytest tests/unit/test_config.py tests/unit/test_session_context.py tests/unit/test_recall.py tests/unit/test_local_swap.py tests/unit/test_trigger.py -q
```

→ **150 passed, 0 failed, 0 errors, 0 skipped** (junitxml-verified).

Full regression run:

```
python -m pytest tests/unit -q
```

→ **934 tests: 933 passed, 1 failed, 0 errors, 0 skipped.** The single failure is the
pre-existing environment issue, unchanged from Phase 1. Failure tail:

```
FAILED tests/unit/test_install_driver_contract.py::test_ins_09_what_if_prints_plan_and_writes_nothing
  AssertionError: -WhatIf must succeed:
  install.ps1: Program 'python.exe' failed to run: An error occurred trying to start process
  'C:\git\ad-hoc\mem0-install\.venv\Scripts\python.exe' ... An Application Control policy
  has blocked this file.
```

Phase 1 suites (`test_tags`, `test_provenance`, `test_memory_add`, `test_memory_crud`,
`test_capture_fidelity`) are included in the full run and stayed green. Preserved
invariants verified green: TC-PI-06 (`test_pi_06_stale_sessions_are_ignored`,
`test_pi_06_window_is_configurable`), TC-PI-07 (`test_pi_07_manual_session_id_and_row`),
`test_rec_06_same_session_dedup_keeps_best`, `test_ond_02_custom_phrase_list_replaces_defaults`.

## 3. Files changed

`git status --short` (Phase 1 files included — everything is one uncommitted working tree):

```
 M adapter/mem0_adapter/capture.py
 M adapter/mem0_adapter/config.py
 M adapter/mem0_adapter/conversation_mcp.py
 M adapter/mem0_adapter/local_swap.py
 M adapter/mem0_adapter/provenance.py
 M adapter/mem0_adapter/recall.py
 M adapter/mem0_adapter/session_context.py
 M adapter/mem0_adapter/trigger.py
A  docs/handoff-2026-12-16/recall-fidelity-review-response.md
 M docs/handoff-2026-12-16/review-findings-recall-fidelity.md
 M tests/acceptance/tdd-test-cases-recall-fidelity.md
 M tests/unit/test_config.py
 M tests/unit/test_local_swap.py
 M tests/unit/test_memory_add.py
 M tests/unit/test_memory_crud.py
 M tests/unit/test_provenance.py
 M tests/unit/test_recall.py
 M tests/unit/test_session_context.py
 M tests/unit/test_trigger.py
?? "New folder/"
?? adapter/mem0_adapter/tags.py
?? docs/handoff-2026-12-16/phase-reports/
?? img/
?? tests/unit/test_capture_fidelity.py
?? tests/unit/test_tags.py
```

Note: the three handoff/TDD doc modifications and `New folder/`, `img/` were already in the
working tree before this phase (input material); I did not edit them. `files/` held
temporary junitxml artifacts and was deleted after use.

`git diff --stat` (Phase 2 files only; full stat shown for context):

```
 adapter/mem0_adapter/config.py     |  37 +++++   (Phase 2)
 adapter/mem0_adapter/local_swap.py |  91 ++++++++- (Phase 1+2)
 adapter/mem0_adapter/recall.py     |  91 +++++---  (Phase 2)
 adapter/mem0_adapter/session_context.py | 52 ++++- (Phase 2)
 adapter/mem0_adapter/trigger.py    |  18 ++-   (Phase 2)
 tests/unit/test_config.py          |  54 +++++   (Phase 2)
 tests/unit/test_local_swap.py      | 149 +++++++++ (Phase 2)
 tests/unit/test_recall.py          | 117 ++++++++ (Phase 2)
 tests/unit/test_session_context.py | 123 ++++++++ (Phase 2)
 tests/unit/test_trigger.py         |  23 +++   (Phase 2)
 (Phase 1 files: capture.py 60, conversation_mcp.py 147, provenance.py 38,
  test_memory_add.py 178, test_memory_crud.py 167, test_provenance.py 70)
 18 files changed, 1434 insertions(+), 73 deletions(-)
```

## 4. TDD coverage

| Test ID | Implemented as |
|---|---|
| T-CFG-01 | `tests/unit/test_config.py::test_config_exposes_recall_fidelity_defaults` |
| T-CFG-02 | `tests/unit/test_config.py::test_config_honors_recall_fidelity_overrides_from_config_json` |
| T-CFG-03 | `tests/unit/test_config.py::test_config_validates_new_numeric_knobs` (parametrized, 11 bad values incl. bools, strings, out-of-range) |
| T-SES-01 | `tests/unit/test_session_context.py::test_rf14_assistant_stop_tool_result_and_tool_failure_are_active_evidence` (parametrized ×3) |
| T-SES-02 | `::test_rf14_old_event_with_fresh_transcript_mtime_resolves_cwd_high` |
| T-SES-03 | `::test_rf14_old_event_without_transcript_stays_manual` |
| T-SES-04 | `::test_rf14_old_event_with_stale_transcript_mtime_stays_manual` |
| T-SES-05 | `::test_rf14_live_transcript_window_is_configurable_and_bounded` (both halves: 3000s event outside window → manual; 50s event + fresh transcript → hook/cwd) |
| T-SES-06 | `::test_rf14_live_transcript_extension_requires_cwd_root_match` |
| T-SES-07 | `::test_rf13_manual_session_id_contract_unchanged` |
| T-REC-TAG-01 | `tests/unit/test_recall.py::test_rank_boosts_memories_with_matching_explicit_hashtags` |
| T-REC-TAG-02 | `::test_rank_boosts_matching_query_words_against_tags` (incl. clamp-to-1.0 check) |
| T-REC-TAG-03 | `::test_rank_without_tags_matches_existing_formula` |
| T-REC-DED-01 | `::test_dedupe_same_session_default_still_one_per_session` |
| T-REC-DED-02 | `::test_dedupe_same_session_keeps_all_manual_and_memory_add_items` |
| T-REC-DED-03 | `::test_dedupe_same_session_allows_two_high_score_siblings` (exact `[0.95, 0.80]` rule) |
| T-REC-DED-04 | `::test_dedupe_same_session_first_item_kept_even_below_sibling_min_score` |
| T-REC-FMT-01 | `::test_format_recall_renders_tags_and_groups_consecutive_session_headers` |
| T-REC-FMT-02 | `::test_format_recall_budget_still_enforced_with_tags` |
| T-LSW-01 | `tests/unit/test_local_swap.py::test_lsw_01_tags_any_filter_and_postfilter` |
| T-LSW-02 | `::test_lsw_02_tags_all_filter_and_postfilter` |
| T-LSW-03 | `::test_lsw_03_no_tags_no_tag_filter` |
| T-LSW-04 | `::test_lsw_04_rank_receives_query_and_query_tags` |
| T-LSW-05 | `::test_lsw_05_is_explicit_recall_query` (parametrized ×6) + extra `::test_lsw_05b_cfg_phrase_case_insensitive` (cfg-phrase case split into its own test) |
| T-LSW-06 | `::test_lsw_06_explicit_query_bypasses_unseen` |
| T-LSW-07 | `::test_lsw_07_non_explicit_query_uses_unseen` |
| T-TRG-TAG-01 | `tests/unit/test_trigger.py::test_turn2_explicit_memory_and_hashtag_prompts_trigger_search` |

Extra tests beyond the tables: `test_lsw_05b_cfg_phrase_case_insensitive` (T-LSW-05's
cfg-phrase case, kept separate for clarity). No Phase 2 ID was skipped.

## 5. Decisions & deviations

1. **Phase-1 report conflicts:** none — the Phase 1 report listed no blockers affecting
   Phase 2 (only the pre-existing `test_ins_09` env failure), so no minimal Phase-1 fixes
   were needed.
2. **`dedupe_same_session` bare default kept at `max_per_session=1`** (not 2). The task
   says "max_per_session=1 default" and `test_rec_06` calls it bare expecting one-per-session;
   the config default (2) is applied by the *caller* (`local_swap` passes
   `cfg.max_per_session`). This matches the TDD table (T-REC-DED-01 bare call → one per session).
3. **Exempt items never touch `seen_counts`** in `dedupe_same_session`: `memory_add` and
   `manual-*` memories are kept without consuming a session slot, so a later normal sibling
   of the same session is still treated as first (`count == 0`). TDD does not pin this case;
   chosen because exempt items are explicit writes, not recall siblings.
4. **`rank()` bonuses use `metadata.tags`** (normalized) vs `query_tags` + inline hashtags
   and lowercase query words ≥3 chars (`[a-z0-9._/-]{3,}`), per spec §3.2 formula
   (`min(0.24, 0.12·|∩ht|) + min(0.12, 0.05·|∩words|)`, final clamped ≤ 1.0). Explicit
   hashtags are removed from the word set so a tag can't double-count. Untagged memories get
   0 bonus → all pre-existing ranking tests pass unchanged.
5. **`recall.py` imports `mem0_adapter.tags`** at module top. `tags.py` is stdlib-only, so
   the TC-REC-02 "cold path never imports mem0" subprocess audit stays green (verified).
6. **`format_recall` grouping:** consecutive same-`session_id` memories share one
   `  [session …]` header emitted above the first bullet of the run; subsequent bullets are
   emitted without a header. Tags render inline on the bullet: `• text [tags: #a #b]`.
   Budget check is computed on the full tentative block (header + bullet) before appending,
   so `max_context_chars` is never exceeded (T-REC-FMT-02).
7. **RF-14 live-transcript extension** applies only to rows whose `root` matches the
   request cwd (case/sep-normalized) and whose `created_at` is inside
   `memory_live_transcript_window_seconds`; the effective timestamp becomes
   `max(created, mtime)`. `transcript.resolve` is called via the module attribute
   (`from mem0_adapter import transcript` inside the helper) so tests can monkeypatch
   `mem0_adapter.transcript.resolve`, and any exception / missing file degrades to "no
   extension" (preserves TC-PI-06).
8. **`is_explicit_recall_query`** uses the exact `_EXPLICIT_RECALL_RE` from spec §4.3 plus
   hashtag detection plus case-insensitive substring check of `cfg.on_demand_recall.phrases`.
   The bypass path still calls `store.mark_injected` + `store.operation` (RF-16) but skips
   `store.unseen`, and sets `already_shown_count = 0`.
9. **Trigger test resets `cfg._trigger_built = False`** after flipping
   `on_demand_recall["enabled"]` so the cached regex is rebuilt — test-only detail, no
   production impact.
10. **T-SES-05 second half** uses a second `EvidenceStore` handle on the same db file to
    seed the 50s-old event after the window override; equivalent to the TDD intent.
11. **`test_local_swap.py` gained the standard `adapter/core` sys.path bootstrap** (same
    pattern as `test_memory_add.py`) because `local_search_memories` imports `memory_core`
    (needed for `MemorySearchResult`).

## 6. Discoveries

- **Pre-existing:** `tests/unit/test_install_driver_contract.py::test_ins_09` fails in this
  environment because App Control blocks `C:\git\ad-hoc\mem0-install\.venv\Scripts\python.exe`
  (`scripts/install.ps1:93`). Not caused by Phase 1/2; left as-is (documented in Phase 1 report).
- **Pre-existing, benign:** `tests/unit/test_local_swap.py` never imported `memory_core`
  before because no test exercised `local_search_memories`; the new T-LSW tests needed the
  `adapter/core` path bootstrap. Fixed in-test (see §5.11); no production change.
- **Observation (left as-is):** `local_search_memories` returns hits straight from Qdrant
  payloads; registry-side tag enrichment for rows written before the Phase 1 `tags_json`
  migration depends on the Phase 3 backfill/migration story — Phase 2 assumes Phase 1's
  write-side tags are present.
- No other bugs found in Phase 1 code while building Phase 2.

## 7. Reviewer checklist

Reproduce:

```powershell
cd C:\git\mem0-companion
python -m pytest tests/unit/test_config.py tests/unit/test_session_context.py tests/unit/test_recall.py tests/unit/test_local_swap.py tests/unit/test_trigger.py -q   # 150 passed
python -m pytest tests/unit -q   # 933 passed, 1 pre-existing failure (test_ins_09)
```

Key assertions / files:

- `adapter/mem0_adapter/config.py` — new DEFAULTS keys (`max_per_session: 2`,
  `sibling_min_score: 0.72`, `memory_live_transcript_window_seconds: 14400`), 5 new
  on-demand phrases, `_validate` bounds (reject bools, ranges), 8 new `Config` attributes.
- `adapter/mem0_adapter/trigger.py` — `should_search`: first-prompt rule unchanged;
  non-first = `matches() or extract_hashtags()` gated on `on_demand_recall.enabled`.
- `adapter/mem0_adapter/session_context.py` — `EVIDENCE_KINDS` 5-tuple;
  `_live_transcript_ts()` + extension loop in `_resolve_from_evidence`.
- `adapter/mem0_adapter/recall.py` — `rank(query=, query_tags=)` bonuses;
  `dedupe_same_session(max_per_session=, sibling_min_score=)` with exemptions;
  `format_recall` tags + grouped headers.
- `adapter/mem0_adapter/local_swap.py` — `_EXPLICIT_RECALL_RE`, `is_explicit_recall_query()`,
  unseen bypass, cfg knobs into dedupe, `query`/`query_tags` into rank.

Uncertainties:

- Whether `format_recall`'s grouped header should also merge when the same session appears
  non-consecutively (spec says "consecutive"; implemented literally).
- `test_ins_09` remains environment-blocked; a machine without App Control should show 934/934.

## 8. Next-phase preconditions (what Phase 3 can assume)

- `Config` exposes: `max_per_session`, `sibling_min_score`,
  `memory_live_transcript_window_seconds`, `memory_session_window_seconds`,
  `memory_ambiguity_seconds`, `memory_manual_session_prefix`, `archive_sync_enabled`,
  `archive_sync_index_max_bytes` — all validated at load.
- `trigger.should_search` fires on hashtags + on-demand phrases for non-first turns when
  enabled; `trigger.matches()` remains strictly config-regex driven.
- `session_context.EVIDENCE_KINDS` includes `assistant_stop`/`tool_result`/`tool_failure`;
  live-transcript mtime extension is available and bounded by config.
- `recall.rank` accepts `query`/`query_tags`; `dedupe_same_session` accepts cfg knobs;
  `format_recall` renders `[tags: …]` and grouped session headers within budget.
- `local_swap.is_explicit_recall_query(query, cfg)` exists and the unseen bypass is wired;
  `local_search_memories` honors `tags`/`tag_match` (Phase 1) end-to-end with tests.
- Phase 1 surfaces unchanged: `mem0_adapter.tags` API, `provenance` tags columns/params,
  `capture` batch tags + observer skip, `conversation_mcp` verbatim/tags,
  `local_swap.set_memory_payload_fields`.
- Full unit suite is green except `test_ins_09` (env-only); Phase 3 must keep it that way.
