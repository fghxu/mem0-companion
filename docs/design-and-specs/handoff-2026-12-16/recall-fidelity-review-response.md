# Response to `review-findings-recall-fidelity.md` & Authoritative Pre-Implementation Delta

**Date:** 2026-12-16

**Baseline verified against:** `origin/master` (`439bfe2`) + `mem0-oss` (`mem0/memory/main.py`, `mem0/vector_stores/qdrant.py`, `mem0/llms/{aws_bedrock,anthropic}.py`) + VS Code Copilot API Gateway (`suhaibbinyounis.github-copilot-api-vscode` `2.15.2` & `2.15.5`)

**Companion docs (not repeated here):**

- `docs/handoff-2026-12-16/recall-fidelity-harness-parity-spec.md`
- `docs/handoff-2026-12-16/review-findings-recall-fidelity.md`
- `tests/acceptance/tdd-test-cases-recall-fidelity.md`

This document contains **only new decisions, confirmations, corrections** to the review/TDD plan, and **four newly uncovered upstream `origin/master` defects** that were previously masked on the authoring machine. Once the updates below are folded in, the remote coding agent is **cleared to start red/green TDD implementation immediately**.

---

## 1. Verdicts on Review §1 (Confirmed Spec/Code Mismatches)

*(Context note: `docs/handoff-2026-12-16/recall-fidelity-harness-parity-spec.md` is an OCR capture of the original Markdown spec. In addition to the minor OCR diffs already noted by the reviewer — `LLm` vs `Lm` in GW-4, `pin_Llm` vs `_pin_Llm`, `attach_reopen_status` vs `_attach_reopen_status`, `format_messages_anthropic` vs `_format_messages_anthropic`, `/subagents//` — watch three tiny OCR glitches in that file: line 144 dropped `\}` from the `_HASHTAG_RE` lookahead `(?=$|[\s,.;:!?)\]\"'])`, line 344 wrote `row.root` instead of dict access `row.get("root")`, and line 593 wrote `` `async processResponsesApi()` `` instead of prefix `` `async processResponsesApi(` `` without closing `)`.)

| Review Item | Verdict | Additional Implementation Detail Needed on `origin/master` |
|---|---|---|
| §1.1 `anthropicMessagesToLmMessages` | **Confirmed** | Verified single-`1` `this.anthropicMessagesToLmMessages(normalizedMessages)` in both `2.15.2` and `2.15.5`. **Two critical bundle invariants:** (1) `anthropicMessagesToLmMessages(arr)` accepts the **messages array** (`e.messages`), *not* the request object `e`, and does **not** process top-level `e.system` — keep the top-level `e.system` string/block-array extraction (`[System]: ...`) in both `processAnthropicMessages` and `processStreamingAnthropicMessages` before appending `...this.anthropicMessagesToLmMessages(normalizedMessages)`. (2) Inside `anthropicMessagesToLmMessages`, any `o.role !== "user"` falls into the `Assistant` branch, so pre-normalizing `role === "developer"` into `{ ...m, role: "user", content: "[Developer]: ..." }` before calling it is mandatory. |
| §1.2 `tool_id_fn` regex | **Confirmed** | Verified in both `2.15.2` (`oB(j.callId,()=>` / `oB(ot.callId,()=>`) and `2.15.5` (`oB(L.callId,()=>` / `oB(ct.callId,()=>`). Also verified why dynamic alias extraction is mandatory across point releases: `2.15.2` uses `uuid_call=$c`, `http_err=Kt`, whereas `2.15.5` uses `uuid_call=Ka`, `http_err=Bt`. Use `([A-Za-z0-9_$]+)\(([A-Za-z0-9_$]+\.callId,\s*\(\)\s*=>`. |
| §1.3 `TranscriptRef` | **Confirmed** | Return `TranscriptRef(path=..., kind="claude-code" \| "codex", session_id=session_id)` and add `"claude-code"`, `"codex"` to `TRANSCRIPT_KINDS` (`adapter/mem0_adapter/transcript.py:18-25`). |
| §1.4 `Config` attributes & bounds | **Confirmed** | Expose `max_per_session` (`2`, `int >= 1`), `sibling_min_score` (`0.72`, `float` in `[0.0, 1.0]`, reject `bool`), `memory_live_transcript_window_seconds` (`14400`, `int >= 60`), plus existing `memory_session_window_seconds` (`900`), `memory_ambiguity_seconds` (`5`), `memory_manual_session_prefix` (`"manual-"`), `archive_sync_enabled`, and `archive_sync_index_max_bytes` on `Config.__init__` (`adapter/mem0_adapter/config.py:441-487`). |
| §1.5 `VERIFIED_RESUME_HOSTS` & tests | **Confirmed + Bug Fix Required** | Updating `tests/unit/test_scoping.py:152-153` and changing `host="claude-code"` to `host="unknown"` in `tests/unit/test_reopen.py` (`test_reopen_04` and `test_reopen_06`, which test the unverified/archive-only fallback) is **approved**. **CRITICAL LATENT BUG IN** `adapter/mem0_adapter/reopen.py:87`: see §3.1 below — line 87 is missing `and session`. |

## 2. Authoritative Decisions on Review §2 & §3 Open Questions

- **§2.1 Read Federation (`adapter/mem0_adapter/federation.py`) — CONFIRMED:**
  - Module path `adapter/mem0_adapter/federation.py` exporting `discover_sibling_data_dirs`, `FederatedRegistry`, `FederatedArchiveIndex`, and `open_federated_registry(cfg)` is approved.
  - **Zero side effects on discovery:** inspect existing `*-plugin` directories under `primary_data_dir.parent`; open a sibling `Registry` only when `(d / "provenance.db").is_file()` and a sibling `ArchiveIndex` only when `(d / "archive-index.db").is_file()`.
  - **Injection rule:** `ConversationContext` federates auto-opened slots when `federate=True` (default) and never wraps caller-injected `registry=` or `archive_index=`.
  - **Method routing on `FederatedRegistry`:**
    - Writes (`upsert_session`, `advance_cursor`, `set_archive_path`, `set_status`, `link_memory`, `update_memory_tags`, `union_event_range`, `set_sync_state`, `mark_dup`, `tombstone`, `record_dup_rate`, `log`) and worker-local queue queries (`pending_sync`, `last_dup_rate`) delegate to `primary` only.
    - `dup_marked_ids()` returns the union across `[primary, *siblings]`.
    - `memories_for_session(machine, session_id)` checks `primary` then siblings for `(machine, session_id)`, falling back across `[primary, *siblings]` by `session_id` if empty.
    - `get_session(machine, session_id)` checks `primary` exact `(machine, session_id)` -> siblings exact -> fallback across `[primary, *siblings]` by `session_id` (`ORDER BY updated_at DESC LIMIT 1`).
    - `close()` closes `primary` and all sibling SQLite connections.
  - `call_conversation_open` (`adapter/mem0_adapter/conversation_mcp.py:264-270`): after `row = ctx.registry.get_session(machine, session_id) or {}`, pass `"machine": row.get("machine_id") or machine` into `reopen.status_for(...)`.
  - `local_swap._attach_reopen_status` (`adapter/mem0_adapter/local_swap.py:304`): use `federation.open_federated_registry(cfg)` instead of `open_registry(cfg)`.
  - `FederatedArchiveIndex.search` **ordering:** approved as proposed — query `[primary, *siblings]` in order, preserve each FTS5 index's BM25 relevance order, dedupe `(machine, session_id)` keeping first occurrence, then slice `[:limit]`.

- **§2.2 `local_swap.set_memory_payload_fields` & Qdrant Behavior — CONFIRMED:**
  - Verified in `mem0/memory/main.py:_update_memory`: `Memory.update(memory_id, text=...)` initializes `new_metadata = deepcopy(existing_memory.payload)`, so calling `memory_update` *without* `tags` (`T-CRUD-02`) preserves existing Qdrant `tags` automatically.
  - Verified in `mem0/vector_stores/qdrant.py:update`: `vector_store.update(vector_id=memory_id, payload=fields)` (with `vector=None`) executes Qdrant `SetPayloadOperation` (partial payload merge; never touches vectors or wipes sibling payload fields).
  - `memory_update` keeps `required: ["memory_id", "text"]` (no tags-only mode without `text`). When `"tags" in args` (`T-CRUD-01`, `T-CRUD-03`), update **both** `ctx.registry.update_memory_tags(memory_id, norm_tags)` and best-effort `local_swap.set_memory_payload_fields(ctx.cfg, memory_id, {"tags": norm_tags})`, swallowing exceptions from the payload helper so text updates never fail (`T-CRUD-04`).

- **§2.3 Passive Capture Tags in Registry — CONFIRMED:**
  - In `adapter/mem0_adapter/capture.py:396`, pass `tags=batch_tags or None` to `registry.link_memory(...)` in addition to setting `md["tags"] = batch_tags` so `memory_sources` and `_with_registry_provenance` return tags for passively captured memories.

- **§2.4 & §2.5 Gateway Patcher CLI, Backup Lifecycle, Helpers & `_pin_llm` — CONFIRMED:**

  - Approved all JSON status strings, exit-0 codes (`not-installed` / `patched` / `unpatched` / `already-patched` / `reverted` / `no-backup`), non-zero exit on unpatchable/missing `--extension-js`, and consuming `.mem0-orig.bak` on `--revert` (`T-GW-10…13`).
  - Approved semver-descending discovery across `.vscode/extensions` and `.vscode-insiders/extensions` with `.vscode` preferred on equal version (`T-GW-09`).
  - Confirmed `adapter/mem0_adapter/llm_provider.py:445-449`: `_pin_llm` has `if client is None: return` at line 448 on `origin/master`. Call `_wrap_generate_response_messages(llm)` **before** `if client is None: return` whenever `llm is not None and provider in ("anthropic", "aws_bedrock")`.

- **§2.6 Observer / Subagent Skip (`capture.py`) — CONFIRMED:**
  - Check normalized `hook_input` (`transcript_path`, `transcriptPath`, `cwd`) at the start of `capture_session` **before** opening/upserting any `Registry` row, and also check `ref.path` immediately after `resolve_transcript(...)` before row creation/archive/parse, returning `{"status": "skipped-observer"}`.

- **§2.7 `--data-dir` Precedence in `conversation_mcp.py:main` (`T-MCP-DIR-03`) — DECIDED (CLI Flag Wins Without Altering `config.load_config`):**
  - **Decision:** Explicit `--data-dir` / `--plugin-data-dir` passed to `conversation_mcp.py:main` **MUST win** over inherited `MEM0_CODE_DATA_DIR` / `PLUGIN_OPTION_DATA_DIR` env vars and `config.json["data_dir"]`.
  - **Implementation rule (preserves all `tests/unit/test_config.py` `TC-CFG-03` / `F2` tests):** Do **not** change `config.load_config`'s `env > file > arg > default` precedence. Instead, follow `adapter/mem0_adapter/dispatcher.py:440-441` using a clean per-call `env` mapping:

    ```python
    if ns.data_dir:
        env = {
            k: v for k, v in os.environ.items()
            if k.upper() not in ("MEM0_CODE_DATA_DIR", "PLUGIN_OPTION_DATA_DIR")
        }
        env["MEM0_CODE_DATA_DIR"] = str(ns.data_dir)
        cfg = load_config(data_dir=ns.data_dir, env=env)
    else:
        cfg = load_config()
    ```

    Because `load_config` (`config.py:638-659`) resolves `env_dir` ahead of `file_dir` and `arg_dir`, `cfg.data_dir` deterministically resolves to `ns.data_dir` without mutating `os.environ` in unit tests and without breaking `test_cfg_03_data_dir_env_beats_file` or `test_cfg_f2_env_wins_over_config_inside_env_dir`.

- **§2.8 & §2.9 Input Validation & `tags.py` Regex — CONFIRMED:**
  - Reject non-`bool` `verbatim` (when not `None`) and invalid `tag_match` with `ToolInputError`.
  - Approved §2.9 regex fix: allow single-character hashtags (`#a` -> `"a"`) via `#([A-Za-z][A-Za-z0-9._/-]{0,63})` and strip trailing `[._/-]` on extracted inline matches before `normalize_tag` (`"#upgrade, #install."` -> `["upgrade", "install"]`, `"#upgrade-"` -> `["upgrade"]`), keeping `normalize_tag` unchanged for explicit `tags=[...]`.

- **§3 `<MEM0_OSS_ROOT>` Portable Discovery (`T-LLM-OSS-01`) — CONFIRMED:**
  - Resolve `<MEM0_OSS_ROOT>` by checking candidates in order: `os.environ.get("MEM0_UPSTREAM")`, `<MEM0_COMPANION_ROOT>/../mem0-oss`, `<MEM0_COMPANION_ROOT>/../github/mem0-oss`, and `Path.home() / "mem0-upstream"`. Pick the first directory containing `mem0/llms/aws_bedrock.py`; otherwise `pytest.skip(...)`. Confirmed leading underscore on `AWSBedrockLLM._format_messages_anthropic`.

---

## 3. Corrections to the Review & TDD Plan (Preventing Immediate Test/Runtime Breakage)

### 3.1 Latent Bug in `adapter/mem0_adapter/reopen.py:87` Exposed by `HP-8`

On `origin/master`, `adapter/mem0_adapter/reopen.py:87-93` reads:

```python
    if verified and terminal and host != "vscode":
        kind, reopen_command = "terminal-cli", terminal    # 2. CLI host
    elif archive:                                          # 3. archive
        kind = "archive"
    else:
        kind = "none"                                      # 4. nothing
    if host == "vscode" and session:
```

Notice `host == "vscode"` checks `and session` (line 93), whereas line 87 omits `and session`. Once `claude-code` and `codex` are added to `VERIFIED_RESUME_HOSTS`, calling `reopen.status_for({"host": "claude-code", "session_id": "s1"}, registry=None)` would return `reopenable=True, reopen_command="claude --resume s1"` **with no session row in any registry**, violating `reopen.py:4-5` (*"requires a specific registry session row before offering a resume command"*) and `TC-REOPEN-07`.

- **Required fix:** change line 87 to `if verified and terminal and host != "vscode" and session:`. (Verified: `test_reopen_13`, `test_reopen_09`, and `test_pi_32` all populate a session row and stay green; add an assertion in `test_reopen.py` that `host="claude-code"` with `registry=None` returns `reopenable is False`.)

### 3.2 Parser ID Typo in Review §2.13 & TDD `T-FED-08` (`claude-code-jsonl`, NOT `claude-code`)

Review §2.13 and `tests/acceptance/tdd-test-cases-recall-fidelity.md` (§0 item 16 and `T-FED-08`) list `"claude-code"` as a valid parser ID.

- On `origin/master` (`adapter/mem0_adapter/parsers/claude_code.py:22`, `parsers/__init__.py:12`), `PARSER_ID = "claude-code-jsonl"`. Passing `"claude-code"` to `get_parser(...)` raises `KeyError`. Valid parser IDs are `"copilot-events"`, `"local-chatsessions"`, `"claude-code-jsonl"`, and `"codex-jsonl"`.

### 3.3 Existing Test Contradiction in `tests/unit/test_install_harnesses.py:132-146` (Review §2.10 / `T-INS-CC-01`)

On `origin/master`, `test_remove_claude_block_leaves_foreign_hooks` (`tests/unit/test_install_harnesses.py:132-146`) uses a synthetic unmarked entry:

```json
"Stop": [{"hooks": [{"type": "command", "command": "mine"}]}],
"_mem0_companion": {"events": ["Stop"]},
```

and asserts `"Stop" not in out["hooks"]`. Under surgical group-level removal (`T-INS-CC-01`), an unmarked `"command": "mine"` entry is indistinguishable from a foreign user hook on `Stop`.

- **Required fix:** update line 138 in `test_remove_claude_block_leaves_foreign_hooks` to use a genuine managed group (e.g. from `install.render_claude_hooks("py", "dispatcher.py", coverage="minimum")["hooks"]["Stop"]` or carrying `"_managed_by": "mem0-companion"`), alongside adding `T-INS-CC-01` and `T-INS-CC-02`.

### 3.4 Four Installer/Uninstaller Wiring Gaps When Adding `HARNESS_TARGETS["codex"]["hooks"]` (Review §2.11 & §2.12)

Adding `"hooks": ".codex/hooks.json"` to `HARNESS_TARGETS["codex"]` (`adapter/mem0_adapter/install.py:168`) triggers `$t.hooks` branches in both `scripts/install.ps1` and `scripts/uninstall.ps1` that currently assume VS Code's whole-file `_mem0-adapter` hooks format:

1. `scripts/install.ps1:276-280`: `if ($t.hooks)` invokes `render-write` **without** `'--data-dir', $dd`. Pass `'--data-dir', $dd` when `$h -eq 'codex'` (or for all harnesses if `test_ins_09` stays green) so Codex hooks receive `--plugin-data-dir "<codex-plugin>"`. Also invoke a `set-codex-features` CLI verb (calling `set_codex_feature_flag`) inside `if ($t.config)` (`scripts/install.ps1:286-291`) so `[features] codex_hooks = true` is actually written during install.
2. `adapter/mem0_adapter/install.py:1143-1188` (`render-write` CLI): currently has only `if harness == "claude-code": ... else: render_hooks(...) + write_hooks_file(...)`. Add `elif harness == "codex":` to read existing `hooks.json` (or `{}`), merge `render_codex_hooks(..., coverage=args.coverage, hook_python_mode=args.hook_python, data_dir=args.data_dir)` via `merge_codex_hooks`, back up `hooks.json.mem0-companion.bak` if existing, and write the merged JSON.
3. `adapter/mem0_adapter/install.py:889-900` (`uninstall`) & `1192-1210` (`remove-hooks`): `uninstall()` currently checks `hooks_file` only for VS Code's `MARKER_KEY` (`_mem0-adapter`) and unlinks the entire file. Because `.codex/hooks.json` is a shared user file like `.claude/settings.json`, when `config_toml is not None` (or `CLAUDE_MARKER_KEY` / managed codex groups exist in `hooks_file`), `uninstall()` and `remove-hooks --harness codex` **must** run `remove_codex_hooks(obj)` and write back remaining foreign hooks (unlinking only if no `"hooks"` or other keys remain).
4. **Doc-lint gate** (`tests/unit/test_install_driver_contract.py:66`, `TC-INS-07`): `test_ins_07_param_and_doc_lists_match_both_ways` enforces strict 1-to-1 parity between `param(...)` in `scripts/install.ps1` / `scripts/uninstall.ps1` and `### -Name` headings in `docs/Installation.md`. Do **not** add new PowerShell `param(...)` switches unless documented in `docs/Installation.md`.

---

## 4. Four Newly Uncovered Upstream `origin/master` Defects (Required for End-to-End Parity)

Auditing clean `origin/master` (`439bfe2`) without local machine edits exposed four upstream bugs that would break live Claude Code / Codex capture and Turn 2+ recall even if every item in the original spec were implemented verbatim:

### 4.1 `NEW-1` — Live Claude Code & Codex Transcripts Extract Zero Messages (`adapter/mem0_adapter/capture.py:344` + `normalizer.py:62-65`)

- **Upstream bug on `origin/master`:** `capture.py:344` calls:

  ```python
  messages = normalizer.to_messages(
      parsed.events, cfg, injected_lines=_injected_lines(store, repo, session_id)
  )
  ```

  Inside `normalizer.to_messages` (`adapter/mem0_adapter/normalizer.py:62-65`), whenever `records and isinstance(records[0], dict)`, it runs `copilot_events.records_from_events(records)` — which only recognizes Copilot `user.message` / `assistant.message` events! Because `claude_code.parse` and `codex.parse` keep raw harness JSON dicts in `parsed.events` and put normalized `Record` objects in `parsed.records`, every live `claude-code-jsonl` and `codex-jsonl` transcript capture on `origin/master` produces `messages == []` and exits at line 356 with `{"status": "nothing-to-flush"}`!
- **Required fix:** in `adapter/mem0_adapter/capture.py:344`, pass `parsed.records if parsed.records else parsed.events` to `normalizer.to_messages(...)` (keeping the `parsed.events` fallback so existing unit-test fakes that populate only `parsed.events` with Copilot dicts stay green).
- **Required test (`T-CAP-04` in `tests/unit/test_capture_fidelity.py`):** run `capture_session` end-to-end (with fake `llm_provider.memory`) against both a `claude-code-jsonl` transcript and a `codex-jsonl` rollout transcript and assert `status == "semantic-succeeded"` with non-empty user/assistant messages passed to `mem.add`.

### 4.2 `NEW-2` — Upstream `parsers/codex.py` Overwrites `session_start` and Stringifies Real Rollout Content Blocks (`adapter/mem0_adapter/parsers/codex.py:77-80, 157, 168-173`)

- **Upstream bugs on `origin/master`:**
  1. Line 80 (`session_start = obj.get("timestamp") or session_start`) has the exact same last-line overwrite bug as `claude_code.py:130` — it overwrites `session_start` with the *last* event's timestamp instead of keeping the earliest.
  2. Real Codex CLI `rollout-*.jsonl` transcripts store session/turn metadata inside `{"type": "session_meta", "payload": {"id": "...", "cwd": "..."}}` and `{"type": "turn_context", "payload": {"cwd": "...", "model": "..."}}`, which lines 77-79 miss (`obj.get("session_id")`, `obj.get("cwd")`, `obj.get("model")` are only checked at top level).
  3. Real Codex `response_item` messages store `content` as block lists `[{"type": "input_text"|"output_text", "text": "..."}]`. Line 157 (`content = str(ev.get("content") or "")`) turns those lists into Python `repr` strings (`"[{'type': 'input_text', ...}]"`), and line 173 (`records.extend(_records(inner))`) drops the outer envelope's `ev.get("timestamp")`.
- **Required fix in `adapter/mem0_adapter/parsers/codex.py`:**
  - Keep earliest timestamp: `session_start = session_start or obj.get("timestamp")`.
  - Extract `id`/`cwd` from `session_meta.payload` and `cwd`/`model` from `turn_context.payload` when top-level keys are absent.
  - Flatten `content` when `isinstance(content, list)` by joining `block["text"]` for dict blocks with `block.get("type") in ("input_text", "output_text", "text")`.
  - Propagate outer `ev.get("timestamp")` into `inner` (when `inner.get("timestamp")` is absent) when unwrapping `response_item` / `event_msg`.
- **Required tests (`T-PAR-CX-01`, `T-PAR-CX-02` in `tests/unit/test_parsers.py`):** verify earliest `session_start`, `session_meta` / `turn_context` extraction, list-block flattening (no Python list `repr`), and outer timestamp inheritance on a realistic Codex rollout JSONL fixture.

### 4.3 `NEW-3` — Turn 2+ Explicit Memory & `#hashtag` Queries Blocked by `trigger.should_search` (`adapter/mem0_adapter/trigger.py:21-30` & `config.py:84-96`)

- **Upstream gap on `origin/master`:** `dispatcher.py:175` gates every `UserPromptSubmit` recall on `trigger.should_search(prompt, is_first=is_first, cfg=cfg)`. On Turn 2+ (`is_first=False`), `should_search` calls `trigger.matches(prompt, cfg)`, which checks only `DEFAULTS["on_demand_recall"]["phrases"]`. Phrases like `"in our memory"`, `"in my memory"`, `"from memory"`, `"from our memory"`, and `"what did we save"` are absent from `DEFAULTS`, and Turn 2+ `#hashtag` prompts (`"how do we upgrade #splunk"`) return `False` — meaning `local_search_memories` (and `RF-16`'s `is_explicit_recall_query`) is never even reached after Turn 1!
- **Existing test invariant to preserve (`tests/unit/test_trigger.py:48-53`):** `test_ond_02` configures custom `phrases: ["brain lookup"]` and asserts `not trigger.matches("what did we decide", cfg)`. Therefore, **do not** add hardcoded English regexes inside `trigger.matches(prompt, cfg)`.
- **Required fix:**
  1. Append `"in our memory"`, `"in my memory"`, `"from memory"`, `"from our memory"`, `"what did we save"` to `DEFAULTS["on_demand_recall"]["phrases"]` in `adapter/mem0_adapter/config.py:84-96`.
  2. In `adapter/mem0_adapter/trigger.py:should_search`: when `not is_first` and `(cfg.on_demand_recall or {}).get("enabled", True)` is `True`, return `matches(prompt, cfg) or bool(tags.extract_hashtags(prompt))` (keeping `trigger.matches` strictly driven by `cfg.trigger_regex()`).
- **Required test (`T-TRG-TAG-01` in `tests/unit/test_trigger.py`):** verify Turn 2+ prompts with `"in our memory"` or inline `#splunk` satisfy `should_search(..., is_first=False, cfg=cfg)`, `on_demand_recall.enabled = False` still suppresses both, and all existing `test_ond_*` tests pass unchanged.

### 4.4 `NEW-4` — `Stop` Hook Drops `capture_context` on `periodic` and `idle` Background Handoffs (`adapter/mem0_adapter/dispatcher.py:261-269` & `autoschedule.py:157-180`)

- **Upstream bug on `origin/master`:** `dispatcher.py` attaches `capture_context=build_capture_context(cfg, payload, repo)` on `flush` / `session-end` (line 296) and `notify` (line 322), and `tests/unit/test_capture_context.py` tests `handoff.enqueue(..., capture_context=...)` directly. However, on `action == "stop"` (`dispatcher.py:261-269`), neither `_sync_archive_guarded` nor `autoschedule.schedule_after_stop` (`autoschedule.py:168,179`) builds or passes `capture_context` to `handoff.enqueue(...)`. When the detached `flush_worker` wakes up for a `periodic` or `idle` flush triggered by Claude Code or Codex `Stop`, `capture_context` is missing and the worker can fall back to `copilot-events` / `vscode` defaults whenever `config.json` left `source_agent` at default or `archive_sync` was skipped.
- **Required fix:**

     1. In `adapter/mem0_adapter/dispatcher.py:262` (`if action == "stop":`), compute `ctx = build_capture_context(cfg, payload, repo)`, set `payload.setdefault("_capture_context", ctx)` before `_sync_archive_guarded(...)`, and pass `capture_context=ctx` into `autoschedule.schedule_after_stop(cfg, store, payload, repo, sid, capture_context=ctx)`.
     2. In `adapter/mem0_adapter/autoschedule.py:schedule_after_stop`, accept optional `capture_context: dict | None = None` and forward `capture_context=capture_context` to both `handoff.enqueue(...)` calls (lines 168 and 179).
- **Required test (`T-CTX-05` in `tests/unit/test_capture_context.py`):** invoke `dispatcher.run("stop", payload, cfg=claude_or_codex_cfg, store=store)` and assert the queued pending JSON file contains non-empty `"capture_context"` with the harness's `parser`, `host`, and `source_agent`.
