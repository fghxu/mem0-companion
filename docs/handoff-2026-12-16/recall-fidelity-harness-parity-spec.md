# Recall Fidelity, Verbatim/Tag Memory, Gateway Protocol & Cross-Harness Parity — Design & Implementation Specification

**Status:** Approved for implementation (cold-agent self-contained)
**Scope:**

- `<MEM0_COMPANION_ROOT>` (`adapter/mem0_adapter/`, `scripts/`, `docs/templates/`, `tests/`)
- `<MEM0_OSS_ROOT>` (optional sibling `mem0-oss` checkout: `mem0/llms/aws_bedrock.py`, `mem0/llms/anthropic.py`; also enforced at runtime in `adapter/mem0_adapter/llm_provider.py` so packaged `mem0ai` wheels work without an editable fork)
- Local Copilot API Gateway extension (`suhaibbinyounis.github-copilot-api-vscode-*`), patched portably via `scripts/patch_copilot_gateway.py`

**Extends:** PROVENANCE-INTEGRITY-DESIGN.md, PROVENANCE-INTEGRITY-SPEC.md, UNIVERSAL-MEMORY-SPEC.md

## 0. Cold-Start Agent Orientation (Read First)

A fresh coding agent session on **any** machine (Windows, macOS, or Linux) can implement and verify every requirement in this document directly without prior chat history.

### 0.1 Path & Environment Conventions (No Hardcoded Machine Paths)

All paths in this specification use portable placeholders resolved dynamically at runtime:

| Placeholder | Resolution Rule |
| --- | --- |
| `<MEM0_COMPANION_ROOT>` | Git repository root containing `pytest.ini`, `conftest.py`, `adapter/`, `scripts/`, `tests/`. |
| `<MEM0_OSS_ROOT>` | Optional sibling `mem0-oss` checkout (`<MEM0_COMPANION_ROOT>/../mem0-oss` or `~/mem0-upstream`). Tests touching it use `@pytest.mark.external` and `pytest.skip(...)` when absent. |
| `<MEM0_HOME>` | `Path.home() / ".mem0"` (unless `MEM0_CODE_DATA_DIR` overrides a specific plugin dir). |
| `<HARNESS_DATA_DIR>` | Per-harness plugin state dir under `<MEM0_HOME>`: `vscode-copilot-plugin` (default), `copilot-plugin`, `claude-code-plugin`, `codex-plugin`. |
| `<CLAUDE_DIR>` | `Path(os.environ.get("CLAUDE_CONFIG_DIR") or (Path.home() / ".claude"))`. |
| `<CODEX_DIR>` | `Path(os.environ.get("CODEX_HOME") or (Path.home() / ".codex"))`. |
| `<GATEWAY_EXT_JS>` | Latest matching `dist/extension.js` under `~/.vscode/extensions/suhaibbinyounis.github-copilot-api-vscode-*/` or `~/.vscode-insiders/extensions/suhaibbinyounis.github-copilot-api-vscode-*/` (or explicit `--extension-js <path>`). |

### 0.2 How to Run Existing & New Tests

`conftest.py` at `<MEM0_COMPANION_ROOT>/conftest.py` automatically adds `adapter/` to `sys.path`.

- **Unit & install tests** (no live Qdrant or cloud credentials required; runs with any Python 3.11+ interpreter with `pytest`):

  ```
  python -m pytest tests/unit -q
  ```

- **Stack interpreter discovery** (when running integration tests against an installed local Mem0 stack): Read `Config.python_exe` via `python -c "from mem0_adapter.config import load_config_safe; print(load_config_safe().python_exe)"` (resolved by `config.py` from `<mem0_install>/.venv`).
- **Existing provenance tests you MUST keep green** (`tests/unit/test_session_context.py`, `test_provenance.py`, `test_reopen_contract.py`, `test_memory_add.py`, `test_memory_crud.py`, `test_install_harnesses.py`):
  - Do **not** break `TC-PI-06` (`age_seconds=3600` with no live transcript on disk resolves to `source == "manual"`) or `TC-PI-07` (`manual_session_id(now)` returns `"manual-YYYYMMDD"` matching `r"manual-\d{8}"`). Sections 4.1 and 4.2 below are specifically designed to preserve both invariants.

### 0.3 Exact Codebase Landmarks

| File (relative to `<MEM0_COMPANION_ROOT>`) | Key Existing Symbols |
| --- | --- |
| `adapter/mem0_adapter/conversation_mcp.py` | `CATEGORIES`, `TOOL_DEFS`, `ConversationContext`, `call_memory_add`, `call_memory_search`, `call_memory_list`, `call_memory_update`, `call_memory_delete`, `call_memory_sources`, `call_conversation_search`, `call_conversation_open`, `call_conversation_list`, `_memory_row`, `_with_registry_provenance`, `main` |
| `adapter/mem0_adapter/provenance.py` | `DDL`, `Registry` (`_migrate`, `_ensure_column`, `upsert_session`, `get_session`, `list_sessions`, `link_memory`, `get_memory`, `session_for_memory`, `is_dup_marked`, `get_tombstone`), `open_registry` |
| `adapter/mem0_adapter/archive_index.py` | `index_path` (`<data_dir>/archive-index.db`), `ArchiveIndex` (`upsert`, `remove`, `search`) |
| `adapter/mem0_adapter/recall.py` | `build_qdrant_filter`, `score_and_rank`, `rank`, `dedupe_same_session`, `format_recall` |
| `adapter/mem0_adapter/local_swap.py` | `_retrieve_hits`, `attach_reopen_status`, `local_search_memories`, `payload_for_memory` |
| `adapter/mem0_adapter/session_context.py` | `EVIDENCE_KINDS`, `SessionRef`, `resolve_active_session`, `_resolve_from_evidence`, `manual_session_id`, `ensure_session` |
| `adapter/mem0_adapter/capture.py` | `CAPTURE_VERSION`, `INSTRUCTIONS`, `capture_session`, `strip_identity_keys` |
| `adapter/mem0_adapter/transcript.py` | `resolve(session_id, hook_input, search_roots=...)` |
| `adapter/mem0_adapter/parsers/claude_code.py` | `parse(target, start_offset=0)`, `_active_branch(nodes, order)`, `_records(events)` |
| `adapter/mem0_adapter/scoping.py` | `VERIFIED_RESUME_HOSTS`, `build_search_filters`, `resume_command` |
| `adapter/mem0_adapter/llm_provider.py` | `memory`, `build_llm`, `build_mem0_config`, `pin_llm`, `redact_before_egress` |
| `adapter/mem0_adapter/install.py` | `CLAUDE_EVENTS`, `CLAUDE_COVERAGE`, `render_claude_hooks`, `merge_claude_block`, `remove_claude_block`, `render_codex_notify`, `set_codex_notify`, `set_codex_mcp_server`, `apply_memory_surface` |
| `adapter/core/memory_core.py` | `EvidenceStore` (events table with `kind` in `session_start`, `user_prompt`, `assistant_stop`, `tool_result`, `tool_failure`, `subagent_start`, `subagent_stop`), `unseen`, `mark_injected`, `redact` |

## 1. Problem Statement & Root-Cause Matrix

### 1.1 Motivating Cross-Harness Scenario

1. In **VS Code Copilot**, a user saves an operational runbook containing inline hashtags (`#upgrade #install #splunk #UniversalForwarder`), a CLI command (`chef-client -o devops_splunk::upgrade-windows`), and a fenced multi-line PowerShell verification block containing `# comment` lines.
2. Later in **Codex CLI** (or **Claude Code**), the user asks *"what is the way to upgrade splunk forwarder that in our memory?"*.
3. Without the fixes in this specification:
   - `memory_add` runs `infer=True`, rewriting commands into prose, dropping the PowerShell snippet, and stripping `#hashtags`.
   - If the chat paused on an interactive tool prompt (`ask_user`) for > 15 minutes before `memory_add`, `session_context.py` misses the live session and falls back to `manual-YYYYMMDD`, where `dedupe_same_session` collapses all manual saves from that day to a single item.
   - In Codex CLI routed through the local Copilot API Gateway (`/v1/responses`), `role: "developer"` messages (carrying `UserPromptSubmit` recalled memories) and `tools` are silently dropped, causing the agent to claim it has no stored procedure and no tools — and passive `Stop` capture then extracts that negative disclaimer into Qdrant, polluting future searches!
   - In Claude Code / Codex MCP calls, `conversation_mcp.py` ignores CLI args and opens `vscode-copilot-plugin` instead of the active harness's plugin directory, isolating session provenance across harnesses.

### 1.2 Verified Root-Cause Table

| Layer | ID | Component | Verified Defect |
| --- | --- | --- | --- |
| Ingestion & Tags | RC-1 | `conversation_mcp.py:call_memory_add` | Hardcodes `infer=True`; lacks `verbatim` (`infer=False`) and `tags` support. |
| Ingestion & Tags | RC-2 | `capture.py:INSTRUCTIONS` | Does not enforce verbatim backticked CLI/code preservation or forbid extracting negative *"no memory / no tool access"* assistant disclaimers. |
| Correlation & Recall | RC-3 | `session_context.py:_resolve_from_evidence` | Checks only `("user_prompt", "session_start")` within `900s` and ignores live transcript file `mtime` (missing sessions active via `ask_user` / tool turns). |
| Correlation & Recall | RC-4 | `recall.py:dedupe_same_session` & `local_swap.py:local_search_memories` | Hard-caps to `1` memory per `session_id` (even `manual-YYYYMMDD` and `memory_add` records); `store.unseen()` suppresses previously shown memories even on explicit *"in our memory"* queries. |
| Harness Parity | RC-5 | `conversation_mcp.py:main` + `install.py` / `scripts/install.ps1` | `main()` discards `argv` (`del argv`), always loading `vscode-copilot-plugin`; sibling `*-plugin` registries (`provenance.db`, `archive-index.db`) have separate `machine_id` values and are invisible across harnesses. |
| Harness Parity | RC-6 | `transcript.py:resolve` + `parsers/claude_code.py` | `transcript.resolve()` lacks `<CLAUDE_DIR>/projects` and `<CODEX_DIR>/sessions` discovery; `claude_code.py` overwrites `session_start` with the *last* line's timestamp and `_active_branch` can anchor on non-message trailing records. |
| Harness Parity | RC-7 | `install.py` / `scripts/install.ps1` / `scoping.py` | Codex installer lacks `<CODEX_DIR>/hooks.json` and `features.codex_hooks = true`; `remove_claude_block` pops entire event arrays (clobbering foreign hooks on the same event); agent instruction blocks (`CLAUDE.md`, `AGENTS.md`) aren't managed; `claude-code` & `codex` aren't in `VERIFIED_RESUME_HOSTS`; `doctor` doesn't warn on competing `claude-mem` plugin. |
| Gateway & LLM | RC-8 | Gateway `/v1/responses` | Drops `role === "developer"` messages and ignores `e.tools`, `function_call`, and `function_call_output`. |
| Gateway & LLM | RC-9 | Gateway `/v1/messages` | Streaming state machine writes post-`tool_use` text deltas to a closed `tool_use` block index; uses raw part conversion instead of existing `this.anthropicMessagesToLmMessages(e.messages)`; hardcodes `input_tokens: 0`, `output_tokens: 0`. |
| Gateway & LLM | RC-10 | `aws_bedrock.py`, `anthropic.py`, `llm_provider.py` | Multiple `system` messages overwrite instead of joining; `role == "developer"` dropped (Bedrock) or HTTP 400 (Anthropic); `AWSBedrockLLM` runs `bedrock:ListFoundationModels` on every startup. |

## 2. Verbatim Mode (`infer=False`) & Extraction Fidelity

### 2.1 Normative Requirements (`RF-1`..`RF-5`)

- **RF-1 (`verbatim` resolution rule — deterministic MUST)**: `memory_add` accepts optional `"verbatim": boolean`. Effective `use_verbatim: bool` MUST be computed as:

  | Caller `args.get("verbatim")` | Condition on `content` | Effective `use_verbatim` | `mem.add(...)` call |
  | --- | --- | --- | --- |
  | `True` | Any | `True` | `infer=False` (no LLM call) |
  | `False` | Any | `False` | `infer=True, prompt=MEMORY_ADD_INSTRUCTIONS` |
  | `None` (omitted) | `tags.has_fenced_code(content)` and `len(content) <= 4000` | `True` | `infer=False` (no LLM call) |
  | `None` (omitted) | No fenced code block, or `len(content) > 4000` | `False` | `infer=True, prompt=MEMORY_ADD_INSTRUCTIONS` |

- **RF-2 (Verbatim execution contract)**:
  - When `use_verbatim` is `True`:
    1. Apply secret redaction via `memory_core.redact(content)` — do **not** run home-path replacement on `use_verbatim=True` when `infer=False` never leaves the machine (`local_swap` embedder + local Qdrant; zero cloud LLM egress!), or only redact secrets so OS commands/paths stay intact. *(Note: if a cloud embedder were ever configured, `redact_before_egress` applies; in `mem0-companion`, embeddings are strictly local per `R-LLM-01`.)*
    2. Set `metadata["verbatim"] = True`.
    3. Call `llm_provider.memory(ctx.cfg).add([{"role": "user", "content": safe_text}], user_id=ctx.cfg.user_id, run_id=ref.session_id, metadata=metadata, infer=False)`.
    4. Note that mem0's `Memory.add(..., infer=False)` skips `self.llm` completely, so `verbatim=True` succeeds even if the extraction LLM is unreachable!
- **RF-3 (`MEMORY_ADD_INSTRUCTIONS` when `use_verbatim` is `False`)**: Define `MEMORY_ADD_INSTRUCTIONS` in `capture.py` (imported by `conversation_mcp.py`) and pass `prompt=capture.MEMORY_ADD_INSTRUCTIONS` to `mem.add(..., infer=True, prompt=...)` (with a `TypeError` fallback retry without `prompt=` if a test fake `Memory.add` does not accept `prompt`):

  ```python
  MEMORY_ADD_INSTRUCTIONS = """Extract durable technical knowledge from the user's note.
  1. Keep cohesive multi-step procedures, runbooks, and command+verification pairs together in a single memory rather than splitting them into disconnected fragments.
  2. Preserve EVERY shell command, PowerShell pipeline, Chef recipe, registry path, file path, URL, CLI flag, config key, and version string VERBATIM inside backticks. Never paraphrase a command into prose.
  3. Never invent facts not present in the note.
  """
  ```


- **RF-4 (Passive `capture.INSTRUCTIONS` hardening)**: Append two explicit rules to `capture.INSTRUCTIONS` in `adapter/mem0_adapter/capture.py`:
  - *"Preserve shell commands, PowerShell pipelines, Chef recipes, registry paths, file paths, config keys, and CLI flags verbatim inside backticks — never paraphrase a concrete command into prose."*
  - *"NEVER extract negative or meta-absence statements claiming that the assistant or user has no memory, found no stored procedure, lacks tool or file access, or could not verify information."*
- **RF-5 (`memory_update` tag & text fidelity)**: Extend `memory_update` in `conversation_mcp.py` to accept optional `tags: list[str]`. When `tags` is provided:
  - Normalize via `tags.normalize_tags(tags)`.
  - Update `tags_json` in `ctx.registry.update_memory_tags(memory_id, norm_tags)`.
  - Update payload `"tags"` in Qdrant via a helper `local_swap.set_memory_payload_fields(cfg, memory_id, {"tags": norm_tags})` (best-effort; never fail text update if payload patch is unsupported by a test double).

## 3. First-Class Tags & `#hashtags` Specification

### 3.1 New Module: `adapter/mem0_adapter/tags.py`

Create `adapter/mem0_adapter/tags.py` with pure stdlib functions (zero third-party imports):

```python
from __future__ import annotations
import re
from typing import Any, Iterable

MAX_TAGS = 20
_TAG_RE = re.compile(r"^[a-z0-9][a-z0-9._/-]{0,63}$")
_FENCED_CODE_RE = re.compile(r"(?ms)(^```[^\n]*\n.*?^```|^~~~[^\n]*\n.*?^~~~|```.*?```|~~~.*?~~~)")
_INLINE_CODE_RE = re.compile(r"`[^`\n]+`")
# Preceded by start-of-string or whitespace; starts with ASCII letter so #123,
# markdown headings ("# Title"), and URL fragments ("https://x#sec") never match.
_HASHTAG_RE = re.compile(r"(?<!\S)#([A-Za-z][A-Za-z0-9._/-]{1,63})(?=$|[\s,.;:!?)\]\"'])")


def has_fenced_code(text: str) -> bool:
    return bool(_FENCED_CODE_RE.search(text or ""))


def normalize_tag(raw: Any) -> str | None:
    if not isinstance(raw, str):
        return None
    cleaned = raw.strip().lstrip("#").strip().lower()
    if not cleaned or not _TAG_RE.match(cleaned):
        return None
    return cleaned


def normalize_tags(values: Iterable[Any] | None, *, max_tags: int = MAX_TAGS) -> list[str]:
    if not values:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in values:
        tag = normalize_tag(item)
        if tag and tag not in seen:
            seen.add(tag)
            out.append(tag)
            if len(out) >= max_tags:
                break
    return out


def extract_hashtags(text: str, *, max_tags: int = MAX_TAGS) -> list[str]:
    if not text:
        return []
    stripped = _FENCED_CODE_RE.sub("\n", text)
    stripped = _INLINE_CODE_RE.sub(" ", stripped)
    raw = [m.group(1) for m in _HASHTAG_RE.finditer(stripped)]
    return normalize_tags(raw, max_tags=max_tags)


def merge_tags(explicit: Iterable[Any] | None, text: str = "", *, max_tags: int = MAX_TAGS) -> list[str]:
    combined = list(explicit or []) + extract_hashtags(text, max_tags=max_tags)
    return normalize_tags(combined, max_tags=max_tags)
```

- **RF-6 & RF-7 Verification Rule**: Given input containing `#upgrade #install #splunk #UniversalForwarder` above a ` ```powershell ` block that contains `#check existing verion` and `# confirm new verion installed.`, `extract_hashtags(text)` MUST return `["upgrade", "install", "splunk", "universalforwarder"]` and MUST NOT include `"check"` or `"confirm"`.

### 3.2 Storage & Registry Schema (`RF-8`..`RF-9`)

- **RF-8 (Qdrant payload + `infer=True` lexical preservation)**:
  - In `call_memory_add`: compute `merged_tags = tags.merge_tags(raw_tags, content)`.
  - If `merged_tags` is non-empty, set `metadata["tags"] = merged_tags`.
  - In `capture.py:capture_session`: for each turn batch, extract inline hashtags from `role == "user"` messages only (`extract_hashtags(user_text)`); if non-empty, set `batch_metadata["tags"] = batch_tags`.
- **RF-9 (`Registry` schema migration in `adapter/mem0_adapter/provenance.py`)**:
  - In `Registry._migrate()`, add:

    ```python
    self._ensure_column("memories", "tags_json", "TEXT")
    ```

  - Extend `Registry.link_memory`:

    ```python
    def link_memory(self, memory_id: str, machine: str, session_id: str, *,
                    event_range: tuple[int, int] | list[int] | None = None,
                    text_hash: str | None = None, sync_state: str = "synced",
                    tags: list[str] | None = None) -> None:
    ```

    Serialize `tags_json = json.dumps(tags) if tags is not None else None` in `ON CONFLICT(memory_id) DO UPDATE` set `tags_json = COALESCE(excluded.tags_json, memories.tags_json)`.
  - Add `Registry.update_memory_tags(self, memory_id: str, tags: list[str]) -> None`: `UPDATE memories SET tags_json=?, updated_at=? WHERE memory_id=?`.
  - In `get_memory`, `memories_for_session`, and `session_for_memory`, parse `tags_json` into `"tags": json.loads(row["tags_json"]) if row.get("tags_json") else []`.

### 3.3 MCP Tool Schemas & Signatures (`RF-10`..`RF-12`)

Update `TOOL_DEFS` and handlers in `adapter/mem0_adapter/conversation_mcp.py`:

1. `memory_add` `inputSchema.properties` — add:

   ```json
   "verbatim": {
     "type": "boolean",
     "description": (
       "Store exact text with infer=False (no LLM splitting or rewriting). "
       "Pass true for commands, scripts, runbooks, or explicit verbatim requests. "
       "When omitted, fenced code blocks <= 4000 chars default to verbatim=true."
     )
   },
   "tags": {
     "type": "array",
     "items": {"type": "string", "minLength": 1, "maxLength": 64},
     "maxItems": 20,
     "description": "Optional topic tags (with or without leading #). Inline #hashtags outside code blocks are also extracted automatically.",
   },
   ```

   `call_memory_add` return dict adds `"verbatim": use_verbatim` and `"tags": merged_tags`.

2. `memory_search` `inputSchema.properties` — add:

   ```json
   "tags": {
     "type": "array",
     "items": {"type": "string", "minLength": 1, "maxLength": 64},
     "maxItems": 20,
     "description": "Optional tags to filter memories by.",
   },
   "tag_match": {
     "type": "string",
     "enum": ["any", "all"],
     "description": "Match 'any' (default) or 'all' provided tags.",
   },
   ```

   - Note: In `call_memory_search`:
     - Only apply hard Qdrant tag filtering when `args.get("tags")` is explicitly passed by the caller (`explicit_tags = normalize_tags(args.get("tags"))`).
     - Inline `#hashtags` inside `query` are passed as `query_tags` for ranking boost (not hard exclusion, so older untagged memories can still match unless `tags=[...]` was explicitly passed).
3. `memory_update` `inputSchema.properties` — add optional `"tags"` (same schema as `memory_add`), returning `"tags": norm_tags` when supplied.
4. `_memory_row(m, ctx)` & `_with_registry_provenance(m, ctx)` — include:
   - `"tags": list(meta.get("tags") or [])` (enriched from `row.get("tags")` when `meta.get("tags")` is empty)
   - `"verbatim": bool(meta.get("verbatim", False))`
   - Also include `"tags": row.get("tags") or []` in `call_memory_sources` output.

### 3.4 Filter & Ranking Rules in `local_swap.py` and `recall.py`

1. **Qdrant Tag Filter** (`local_swap.py:local_search_memories`): Extend signature:

```python
def local_search_memories(
    store: Any,
    repo: Any,
    session_id: str | None,
    query: str,
    *,
    top_k: int | None = None,
    category: str | None = None,
    scope: str | None = None,
    run_id: str | None = None,
    tags: list[str] | None = None,
    tag_match: str = "any",
    operation: str = "search",
    timeout: float = 5,
    cfg: Any = None,
) -> Any:
```

When `tags` is non-empty (`norm_tags = normalize_tags(tags)`):

- Merge into `filters`:
  - `tag_match == "any"` → add condition `{"tags": norm_tags}` (`recall._field_condition` already translates a `list` value into Qdrant `{"key": "tags", "match": {"any": norm_tags}}`).
  - `tag_match == "all"` → wrap in `{"AND": [existing_filters, *[{"tags": t} for t in norm_tags]]}` so every tag is required in Qdrant `must`!
- Also apply an in-memory post-filter fallback on `hits` (`set(norm_tags) & set(meta_tags)` for `"any"`, `set(norm_tags).issubset(set(meta_tags))` for `"all"`) so test doubles (`FakeSearcher` / `bridge`) that ignore nested `AND` list filters still honor `tags` and `tag_match` identically!

2. **Tag-Overlap Boost in `recall.py:rank`** (`RF-11`): Extend signature (backward-compatible keyword defaults):

   ```python
   def rank(
       memories: list[dict],
       *,
       current_project: str | None,
       cfg=None,
       query: str = "",
       query_tags: list[str] | None = None,
   ) -> list[dict]:
   ```

   - Base score remains `base = 0.65 * vector + 0.25 * recency + 0.10 * project`.
   - Compute `explicit_ht = set(normalize_tags(query_tags)) | set(extract_hashtags(query))`.
   - Compute `query_words = {w for w in re.findall(r"[a-z0-9._/-]{3,}", (query or "").lower())} - explicit_ht`.
   - For a memory with `mem_tags = set(normalize_tags((m.get("metadata") or {}).get("tags")))`:
     - `ht_bonus = min(0.24, 0.12 * len(mem_tags & explicit_ht))`
     - `kw_bonus = min(0.12, 0.05 * len(mem_tags & query_words))`
     - `final = min(1.0, base + ht_bonus + kw_bonus)`
   - When `mem_tags` is empty (all existing tests!), `ht_bonus == 0.0` and `kw_bonus == 0.0`, preserving 100% of existing `test_recall.py` assertions!

3. **`format_recall` Tag Rendering** (`RF-12`): In `recall.format_recall`, if `meta.get("tags")` is non-empty, append `[tags: #t1 #t2]` to the provenance header or bullet line within `max_context_chars`.

## 4. Session Correlation, Multi-Chunk Dedupe & `unseen` Recall Fixes

### 4.1 Active-Session Resolution (`adapter/mem0_adapter/session_context.py`)

- **RF-13 (Preserve `manual-YYYYMMDD` contract + prevent collision in `dedupe_same_session`)**:
  - Keep `manual_session_id(now)` returning `f"{label}{stamp:%Y%m%d}"` so `TC-PI-07` (`test_pi_07_manual_session_id_and_row`) and PROVENANCE-INTEGRITY-SPEC `PI-2.3` remain 100% green.
  - Prevent same-day manual saves from colliding during recall via **RF-15** below (`dedupe_same_session` never collapses `manual-*` or `memory_source == "memory_add"`).
- **RF-14 (Broader `EVIDENCE_KINDS` + live-transcript `mtime` correlation)**:
  1. Update `EVIDENCE_KINDS` in `session_context.py` using the exact `events.kind` values written by `adapter/core/memory_core.py`:

     ```python
     EVIDENCE_KINDS = (
         "user_prompt",
         "session_start",
         "assistant_stop",
         "tool_result",
         "tool_failure",
     )
     ```

  2. Add config default `"memory_live_transcript_window_seconds": 14400` (4 hours) in `config.py:DEFAULTS` (keeping `"memory_session_window_seconds": 900` unchanged so `TC-PI-06` passes untouched).
  3. In `_resolve_from_evidence(cfg, store, cwd, now)`:
     - Primary cutoff remains `cutoff = now - timedelta(seconds=window)` (`900s` default).
     - Live-transcript extension: when `target = _norm_path(cwd)` is non-empty and a candidate row's `root` matches `target` (`_matches(row.root, target)`), if `created < cutoff` **and** `created >= now - timedelta(seconds=live_window)`:
       - Call `transcript.resolve(session_id, {"cwd": cwd})` inside a `try/except`.
       - If a live transcript path exists on disk (`res.path` is a file), read `mtime = datetime.fromtimestamp(res.path.stat().st_mtime, tz=timezone.utc)`.
       - If `mtime >= cutoff`, treat `effective_ts = max(created, mtime)` as fresh!
     - *Why this is rock-solid*: In unit test `TC-PI-06`, `"sess-stale"` has no transcript file on disk, so `age_seconds=3600` still resolves to `"manual"`. In real life, answering `ask_user` in VS Code / Claude Code / Codex updates the live session `.jsonl` file on disk immediately before `memory_add` runs, so `mtime` is `< 5s` old and resolves the exact chat session with `confidence="high"`!

### 4.2 Multi-Chunk Session Deduplication (`adapter/mem0_adapter/recall.py`)

- **RF-15 (`dedupe_same_session` with `max_per_session` & manual/explicit exemption)**: Update `dedupe_same_session` signature (defaulting `max_per_session=1` when called with no args ONLY if required by existing unit tests — **check `tests/unit/test_recall.py` first**):
  - **Important compatibility rule**: Inspect `tests/unit/test_recall.py` before changing the bare default!
    - Add `"max_per_session": 2` and `"sibling_min_score": 0.72` to `config.py:DEFAULTS`.
    - Signature:

      ```python
      def dedupe_same_session(
          memories: list[dict],
          *,
          max_per_session: int = 1,
          sibling_min_score: float = 0.72,
      ) -> list[dict]:
      ```

    - In `local_swap.py:local_search_memories`, call: `recall.dedupe_same_session(ranked, max_per_session=getattr(cfg, "max_per_session", 2), sibling_min_score=getattr(cfg, "sibling_min_score", 0.72))`!
    - Behavior inside `dedupe_same_session`:
      1. If `meta.get("memory_source") == "memory_add"` or `sid.startswith("manual-")`: **always keep** (never increment or block on `seen_counts[sid]`).
      2. Otherwise, for `sid`:
         - Count `count = seen_counts.get(sid, 0)`.
         - Keep if `count == 0` OR (`count < max_per_session` and `float(m.get("score") or 0.0) >= sibling_min_score`).

         - Increment `seen_counts[sid] = count + 1` when kept.
       - In `recall.format_recall`: if consecutive memories share the same non-empty `sid`, emit the `[session ...]` provenance header once above the first bullet and indent sibling bullets underneath without repeating the identical `[session ...]` header.

### 4.3 Explicit Recall Bypass for `store.unseen()` (`adapter/mem0_adapter/local_swap.py`)

- **RF-16 (`is_explicit_recall_query`)**: Add helper in `local_swap.py`:

  ```python
  _EXPLICIT_RECALL_RE = re.compile(
      r"\b(in (?:our |my )?memor(?:y|ies)|from memor(?:y|ies)|stored procedure|"
      r"saved (?:fact|note|procedure|runbook)|what did we save|remember when|"
      r"do you remember|search memor(?:y|ies)|check memor(?:y|ies)|recall)\b",
      re.IGNORECASE,
  )

  def is_explicit_recall_query(query: str, cfg: Any = None) -> bool:
      if not query:
          return False
      if tags.extract_hashtags(query):
          return True
      if _EXPLICIT_RECALL_RE.search(query):
          return True
      phrases = ((getattr(cfg, "on_demand_recall", None) or {})).get("phrases") or []
      lowered = query.lower()
      return any(isinstance(p, str) and p and p.lower() in lowered for p in phrases)
  ```

  In `local_search_memories`, when `track_session` is `True`:
  - If `is_explicit_recall_query(query, cfg)` is `True`: set `returned = ranked`, `already_shown = 0`, and still call `store.mark_injected(session_id, repo.identity, returned)` + `store.operation(...)`.
  - Otherwise keep existing `returned = store.unseen(session_id, repo.identity, ranked)`.

## 5. Cross-Harness Parity: Claude Code, Codex CLI & VS Code Copilot

### 5.1 `--data-dir` CLI Support & Cross-Harness Read Federation (`HP-1`..`HP-2`)

- **HP-1 (`conversation_mcp.py:main` CLI flags + installer MCP args)**:
  1. Update `main(argv: list[str] | None = None) -> int` in `adapter/mem0_adapter/conversation_mcp.py`:

     ```python
     parser = argparse.ArgumentParser(prog="conversation_mcp", add_help=True)
     parser.add_argument("--data-dir", "--plugin-data-dir", dest="data_dir", default=None)
     ns, _ = parser.parse_known_args(argv)
     cfg = load_config(data_dir=ns.data_dir) if ns.data_dir else load_config()
     ```

  2. Update `install.py` and `scripts/install.ps1` so every registered `mem0-companion` MCP server entry includes `"--data-dir", str(target_data_dir)` in its `args`:
     - `vscode` / `copilot-cli`: `<MEM0_HOME>/vscode-copilot-plugin` (or explicit `-DataDir`)
     - `claude-code`: `<MEM0_HOME>/claude-code-plugin`
     - `codex`: `<MEM0_HOME>/codex-plugin`
- **HP-2 (Federated Read View across sibling `*-plugin` directories)**: Note: Each `*-plugin` directory has its **own** `provenance.db`, its **own** `archive-index.db`, and its **own** generated `machine_id` (e.g., `<host>-6f9463a4` in `vscode-copilot-plugin` vs `<host>-722de8f7` in `codex-plugin`)! Implement lightweight read federation in `ConversationContext` (`conversation_mcp.py`) and `local_swap.attach_reopen_status`:

1. Sibling discovery helper `discover_sibling_data_dirs(primary_data_dir: Path) -> list[Path]`:
   - Inspect `primary_data_dir.parent`: if it exists, collect sorted subdirectories matching `*-plugin` whose resolved path `!= primary_data_dir.resolve()` and that already contain `provenance.db` or `archive-index.db`.
   - Guard with `cfg` or explicit constructor injection: when `ConversationContext(cfg, registry=custom_reg, archive_index=custom_idx)` is called in unit tests with injected `registry` / `archive_index`, do **not** scan sibling dirs unless `federate: bool = True` and `registry is None` (and only scan `Path(cfg.data_dir).parent` for `*-plugin` siblings, so `tmp_path / "data"` in unit tests sees zero siblings unless a test creates `tmp_path / "claude-code-plugin"`).
2. `FederatedRegistry` (delegates **all write methods** strictly to `self.primary: Registry`, and on **read methods** checks `self.primary` first, then sibling `Registry` instances):
   - `get_session(machine, session_id)`: check `primary.get_session(machine, session_id)` → check each sibling `reg.get_session(machine, session_id)` → if still `None` and `session_id` is non-empty, fallback `SELECT * FROM sessions WHERE session_id=? ORDER BY updated_at DESC LIMIT 1` across `[primary, *siblings]` (handling cross-plugin `machine_id` mismatch!).
   - `session_for_memory(memory_id)`: check `primary`, then siblings.
   - `get_memory(memory_id)`, `get_tombstone(memory_id)`, `is_dup_marked(memory_id)`: check `primary`, then siblings.
   - `list_sessions(machine=None, origin=None, limit=None)`: merge rows from `[primary, *siblings]` deduplicated by `(row["machine_id"], row["session_id"])`, sorted by `session_start`.
   - `render_archive` in `call_conversation_open`: if the matched session row came from a sibling registry, pass that sibling's `archive_path` / `machine_id` (rendered Markdown still writes cleanly into `ctx.cfg.data_dir / "renders"`).
3. `FederatedArchiveIndex`:
   - Writes (`upsert`, `remove`) go strictly to `self.primary`.
   - `search(...)` queries `[primary, *siblings]`, deduplicates by `(r["machine"], r["session_id"])`, sorts by rank/order, and truncates to `limit`.

### 5.2 Transcript Discovery & Claude Code `2.1.x` Parser Fixes (`HP-3`..`HP-4`)

- **HP-3 (`adapter/mem0_adapter/transcript.py:resolve`)**: When `session_id` is non-empty and Step 1 (Copilot `session-state`) + Step 2 (`hook_input["transcript_path"]`) did not find a file, before returning `None`:
  - **Claude Code lookup**: Search `<CLAUDE_DIR>/projects/*/<session_id>.jsonl` (where `<CLAUDE_DIR>` = `Path(os.environ.get("CLAUDE_CONFIG_DIR") or (Path.home() / ".claude"))`). Exclude paths containing `claude-mem-observer-sessions` or `/subagents//` (`\subagents\`). Return `TranscriptMatch(path, "claude-code")`.
  - **Codex lookup**: Search `<CODEX_DIR>/sessions/*/*/*/<session_id>*.jsonl` (where `<CODEX_DIR>` = `Path(os.environ.get("CODEX_HOME") or (Path.home() / ".codex"))`). Return `TranscriptMatch(path, "codex")`.
- **HP-4 (`adapter/mem0_adapter/parsers/claude_code.py`)**:
  1. Fix `session_start` overwrite bug (line 124): Change:

     ```python
     session_start = obj.get("timestamp") or session_start
     ```

     to:

     ```python
     if session_start is None and obj.get("timestamp"):
         session_start = obj.get("timestamp")
     ```

     so `session_start` keeps the **earliest** timestamp in the transcript, not the last!
  2. **Message-anchored `_active_branch` + `leafUuid` support**: Claude Code `2.1.x` emits `{"type": "queue-operation"}`, `{"type": "attachment", "uuid": ...}`, `{"type": "file-history-snapshot"}`, `{"type": "last-prompt", "leafUuid": ...}`, and `{"type": "atis-latch"}`.
     - Track `last_message_uuid: str | None` (updated whenever an object with `uuid` has `obj.get("type") in ("user", "assistant")` and `not obj.get("isSidechain")`) and `leaf_uuid: str | None` (`obj.get("leafUuid")` from `"last-prompt"`).
     - Anchor `_active_branch` starting from `last_message_uuid` (preferred, because it guarantees the chain contains the latest `user`/`assistant` turn even if trailing `attachment` or snapshot nodes follow it), falling back to `leaf_uuid` (if in `nodes`), then `order[-1]`.
  3. **Incremental `start_offset > 0` disconnected-parent safety**: When `start_offset > 0`, a turn slice may contain multiple independent sub-chains whose common `parentUuid` was before `start_offset`. If walking back from `last_message_uuid` misses earlier non-sidechain `user`/`assistant` nodes present in `nodes` (because a branch or hook reset `parentUuid` prior to `start_offset`), walk back from each unvisited non-sidechain `user`/`assistant` leaf in `order` and emit reachable nodes in file `order` without duplicates.
  4. **Observer/sidechain session skip in `capture.py`**: In `capture_session`, if normalized `transcript_path` or `workspace_path` contains `"claude-mem-observer-sessions"` or `os.sep + "subagents" + os.sep`, skip capture cleanly (`status="skipped-observer"`) so third-party headless observer sessions are never recursively indexed.

### 5.3 Installer, Codex `hooks.json`, Instructions & Resume Verification (`HP-5`..`HP-8`)

- **HP-5 (Non-destructive Claude Code hook management & `claude-mem` conflict check)**:

1. Fix `remove_claude_block(settings: dict) -> dict` in `adapter/mem0_adapter/install.py`:
   - Do **not** `hooks.pop(event, None)` unconditionally! If the user also has a custom hook under `Stop` or `UserPromptSubmit`, `hooks.pop` would delete their hook.
   - Instead, for each `event` in `list(hooks.keys())`, filter `hooks[event]` to remove only group dicts whose inner `"hooks"` commands reference `"dispatcher.py"` with `"--harness claude-code"` (or carry `"_managed_by": "mem0-companion"`). Delete `hooks[event]` only when the filtered list becomes empty! Leave unrelated events (such as `PreToolUse`) byte-identical.
2. Update `CLAUDE_EVENTS` and `CLAUDE_COVERAGE` in `install.py` to include `"SessionStart": ("session-start", 6)` in `"medium"` and `"full"` coverage (`dispatcher.py` already handles `SessionStart` for `claude-code`!).
3. Add `detect_claude_conflicts(settings: dict) -> list[str]` in `install.py` (surfaced in install reports and `doctor`): if `(settings.get("enabledPlugins") or {}).get("claude-mem@thedotmack")` is `True`, emit a clear warning explaining that `claude-mem` is also enabled and may inject duplicate session memory unless disabled.

- **HP-6 (Codex `hooks.json` + `config.toml` full parity in `install.py` & `scripts/install.ps1`)**:
  1. Add `CODEX_EVENTS` and `render_codex_hooks` / `merge_codex_hooks` / `remove_codex_hooks` in `adapter/mem0_adapter/install.py` targeting `<CODEX_DIR>/hooks.json`:

     ```json
     {
       "hooks": {
         "SessionStart": [
           {
             "hooks": [
               {
                 "type": "command",
                 "command": "<hook_py> \"<dispatcher_path>\" session-start --harness codex --plugin-data-dir \"<codex_data_dir>\"",
                 "timeout": 10
               }
             ]
           }
         ],
         "UserPromptSubmit": [
           {
             "hooks": [
               {
                 "type": "command",
                 "command": "<hook_py> \"<dispatcher_path>\" user-prompt --harness codex --plugin-data-dir \"<codex_data_dir>\"",
                 "timeout": 15
               }
             ]
           }
         ],
         "PreCompact": [
           {
             "hooks": [
               {
                 "type": "command",
                 "command": "<hook_py> \"<dispatcher_path>\" flush --reason pre-compact --harness codex --plugin-data-dir \"<codex_data_dir>\"",
                 "timeout": 10
               }
             ]
           }
         ],
         "Stop": [
           {
             "hooks": [
               {
                 "type": "command",
                 "command": "<hook_py> \"<dispatcher_path>\" stop --harness codex --plugin-data-dir \"<codex_data_dir>\"",
                 "timeout": 15
               }
             ]
           }
         ]
       }
     }
     ```

     Use the same non-destructive command-matching merge/remove pattern as `HP-5` so foreign Codex hooks are preserved!
  2. Add `set_codex_feature_flag(toml_text: str, key: str = "codex_hooks", value: bool = True) -> str` in `install.py` ensuring `codex_hooks = true` is set under `[features]` in `<CODEX_DIR>/config.toml`.
  3. Ensure `set_codex_mcp_server` writes `"--data-dir", str(codex_data_dir)` in `args`.

- **HP-7 (Marker-fenced Agent Instruction Block Management)**: Update `docs/templates/copilot-instructions-memory.md` (and `.github/copilot-instructions.md` in `<MEM0_COMPANION_ROOT>`) and add `upsert_instruction_block(path: Path, block: str) -> dict` / `remove_instruction_block(path: Path) -> dict` in `install.py` using HTML comment markers:

  ```markdown
  <!-- mem0-companion:start -->
  ## Memory tools (`mem0-companion` — the only memory surface)

  - Save durable facts with `memory_add`. Pass `content`, and **always pass the
    current workspace path as `cwd` when a workspace is open** — that is how the
    server matches the active chat session. Never pass a `user_id`.
  - Pass `verbatim: true` to `memory_add` whenever saving exact commands,
    PowerShell/CLI snippets, multi-step runbooks, or when the user asks to
    remember knowledge verbatim. Attach topic `tags` (or inline `#hashtags`
    outside code blocks) so future searches can filter or boost by tag.
  - Search with `memory_search` (supports `tags` and `tag_match: "any" | "all"`).
    Default scope is universal; do not narrow to a project unless the user asks.
  - Trace a recalled memory with `memory_sources`; search past chats with
    `conversation_search`; reopen an archived chat with `conversation_open`.
  - **Never** invent a `user_id`, session id, archive path, or resume command.
    When `actionable: false` is returned with an `agent_instruction`, stop and
    tell the user.
  <!-- mem0-companion:end -->
  ```

  - On `-Harness claude-code`: idempotently upsert this fenced block at the end of `<CLAUDE_DIR>/CLAUDE.md`, preserving 100% of existing user content outside the markers!
  - On `-Harness codex`: idempotently upsert this fenced block at the end of `<CODEX_DIR>/AGENTS.md`.

- **HP-8 (`scoping.VERIFIED_RESUME_HOSTS`)**: Update `VERIFIED_RESUME_HOSTS` in `adapter/mem0_adapter/scoping.py`:

  ```python
  VERIFIED_RESUME_HOSTS = {"vscode", "copilot-cli", "claude-code", "codex"}
  ```

  *(Note: Update any test in `tests/unit/test_reopen*.py` or `test_scoping.py` that explicitly asserted `claude-code` / `codex` were Phase-0 unverified so tests match the Phase-1 verified contract: `claude --resume <session_id>` and `codex resume <session_id>`.)*

## 6. Portable Gateway Patcher & Mem0 Anthropic/Bedrock Runtime Fixes

### 6.1 Runtime LLM Provider Hardening (`adapter/mem0_adapter/llm_provider.py` + optional `<MEM0_OSS_ROOT>`)

Because target machines may run `mem0` from a standard PyPI `mem0ai` wheel in `<mem0_install>/.venv/Lib/site-packages` rather than an editable checkout of `<MEM0_OSS_ROOT>`, **all LLM fixes MUST be applied at runtime inside `adapter/mem0_adapter/llm_provider.py`** (and additionally mirrored to `<MEM0_OSS_ROOT>/mem0/llms/{aws_bedrock.py, anthropic.py}` if `<MEM0_OSS_ROOT>` exists on disk):

- **LLM-1 (Runtime message normalizer in `llm_provider._pin_llm`)**: Wrap `llm.generate_response` on `anthropic` and `aws_bedrock` LLM instances with `_wrap_generate_response_messages(llm)`:
  1. Normalize any input message with `role == "developer"` to `{"role": "system", "content": msg["content"]}`.
  2. Coalesce multiple `role == "system"` messages into a **single** leading `{"role": "system", "content": "\n\n".join(parts)}` message before delegating to the underlying `generate_response` — preventing `AWSBedrockLLM._format_messages_anthropic` and `AnthropicLLM.generate_response` from overwriting earlier `system` messages or failing HTTP 400 on `"developer"`.
- **LLM-2 (Suppress `AWSBedrockLLM._test_connection` control-plane call)**: Before calling `Memory.from_config(target)` / `LlmFactory.create("aws_bedrock", ...)` in `llm_provider.py`, patch `AWSBedrockLLM._test_connection = lambda self: None` (unless `cfg.llm.get("verify_connection")` is `True`) so startup never makes a redundant `bedrock:ListFoundationModels` HTTPS control-plane call.
- **LLM-3 (Upstream mirror when `<MEM0_OSS_ROOT>` exists)**: If `<MEM0_OSS_ROOT>/mem0/llms/aws_bedrock.py` and `<MEM0_OSS_ROOT>/mem0/llms/anthropic.py` exist alongside the repo:
  - In `aws_bedrock.py`:`format_messages_anthropic`: append `system` and `developer` message contents into a list and join with `"\n\n"`; gate `_test_connection()` behind `getattr(self.config, "verify_connection", False)`.
  - In `anthropic.py`:`generate_response`: append `system` and `developer` message contents into a list and join with `"\n\n"`.

### 6.2 Portable Gateway Patcher Script: `scripts/patch_copilot_gateway.py` (`GW-1`…`GW-5`)

Create `<MEM0_COMPANION_ROOT>/scripts/patch_copilot_gateway.py` (with unit-testable pure string-transform functions importable from tests!) that discovers and patches `suhaibbinyounis.github-copilot-api-vscode-*/dist/extension.js` on **any** OS/machine without hardcoded paths or fragile byte offsets.

**CLI Contract**

```bash
python scripts/patch_copilot_gateway.py --check [--extension-js <path>]
python scripts/patch_copilot_gateway.py --apply [--extension-js <path>]
python scripts/patch_copilot_gateway.py --revert [--extension-js <path>]
```

- **Discovery (`discover_extension_js()`)**: Searches `[Path.home() / ".vscode" / "extensions", Path.home() / ".vscode-insiders" / "extensions"]` for `suhaibbinyounis.github-copilot-api-vscode-*/dist/extension.js`, sorting by semantic version descending. If none is installed on a machine, `--check` exits `0` with `"status": "not-installed"` (never crashing `install.ps1`!).
- **Idempotency & Backup**: Uses marker `/* mem0-companion-gateway-patch:v1 */`. Before modifying `extension.js`, creates `<extension.js>.mem0-orig.bak` if not already present; `--revert` restores from `.mem0-orig.bak`.
- **Brace-Balanced Method Replacement (`replace_js_method(bundle: str, signature_prefix: str, new_method_src: str) -> str`)**: Finds `signature_prefix` (e.g. `async processResponsesApi()`), scans forward respecting JS string literals (`'...'`, `"..."`, `` `...` `` with `${...}` template nesting) and comments to find the exact matching closing `}` of the method body, and replaces that method cleanly.
- **Dynamic Minifier Alias Extraction (`extract_aliases(bundle: str) -> dict[str, str]`)**: Extracts local minified identifiers from the existing method bodies via regex (failing safe with a clear error if any anchor is unrecognized):
  - `vscode_ns`: matched from `([A-Za-z0-9_$]+)\.LanguageModelChatMessage\.User` (e.g. `fe`)
  - `uuid_call`: matched from `\(\s*0\s*,\s*([A-Za-z0-9_$]+)\.randomUUID\s*\)\(\)` (e.g. `(0,Sc.randomUUID)()`)
  - `http_err`: matched from `throw new ([A-Za-z0-9_$]+)\(503,` (e.g. `Wt`)
  - `tool_id_fn`: matched from `([A-Za-z0-9_$]+)\([A-Za-z0-9_$]+\.callId,\(\(\)=>` inside `processAnthropicMessages` (e.g. `oB`)

**Exact Gateway Method Fixes Applied by `patch_copilot_gateway.py`**

1. **`GW-1` & `GW-2` — `processResponsesApi(e)` & `processStreamingResponsesApi(e,r,n,i,o)`**:
   - **Input normalization helper (inline)**:
     - `e.instructions` → `LanguageModelChatMessage.User("[System]: " + redact(e.instructions))` (else `this.injectSystemPrompt(...)`).
     - For each item in `e.input` (string or array):
       - String → `User(redact(item))`
       - `{type: "message"}` (or missing `type`):
         - `role === "system"` → `User("[System]: " + redact(flatten(content)))`
         - `role === "developer"` → `User("[Developer]: " + redact(flatten(content)))` *(fixes Codex `UserPromptSubmit` hook recall + permissions!)*
         - `role === "user"` → `User(redact(flatten(content)))`
         - `role === "assistant"` → `Assistant(redact(flatten(content)))`
       - `{type: "function_call", call_id, id, name, arguments}` → parse JSON `arguments` (default `{}`), coalesce consecutive `function_call` items into `Assistant([new vscode.LanguageModelToolCallPart(call_id || id, name, parsedArgs), ...])`

       - `{type: "function_call_output", call_id, output}` → stringify `output` (string or array), coalesce consecutive `function_call_output` items whose `call_id` matches a preceding `function_call` into `User([new vscode.LanguageModelToolResultPart(call_id, [new vscode.LanguageModelTextPart(redact(outStr))], ...)])` (or fallback `User("[Tool Output (" + call_id + ")]: " + redact(outStr))` if orphan).
   - **Tools forwarding**:
     - Map `e.tools` entries (`t.type === "function"` with `t.name || t.function?.name`) → `{name, description: t.description || t.function?.description || "", inputSchema: t.parameters || t.function?.parameters || {type: "object", properties: {}}}` and set `reqOpts.tools` + `reqOpts.toolMode` (`tool_choice === "required"` → `Required`, else `Auto`; if `tool_choice === "none"`, omit `reqOpts.tools`).
   - **Output emission**:
     - Non-streaming `processResponsesApi`: collect text into `message` item AND collect each `LanguageModelToolCallPart` into `{type: "function_call", id: "fc_" + uuid, call_id: part.callId || ("call_" + uuid), name: part.name, arguments: typeof part.input === "string" ? part.input : JSON.stringify(part.input ?? {}), status: "completed"}` inside `output[]`.
     - Streaming `processStreamingResponsesApi`: lazily open the `message` output item on text deltas, and for each `LanguageModelToolCallPart` emit `response.output_item.added` (`type: "function_call"`, `status: "in_progress"`), `response.function_call_arguments.delta`, `response.function_call_arguments.done`, and `response.output_item.done` (`status: "completed"`), then include all completed items in the final `response.completed` payload with real `countTokens` usage!

2. **`GW-3`, `GW-4`, `GW-5` — `processAnthropicMessages(e)` & `processStreamingAnthropicMessages(e,r,n,i,o,s)`**:
   - **Safe `developer` role + orphan `tool_use`/`tool_result` pairing (`GW-4`)**:
     - Pre-normalize `e.messages`: map any `{role: "developer", content}` to `{role: "user", content: "[Developer]: " + text}`, then convert `messages` via `this.anthropicMessagesToLlmMessages(normalizedMessages)` (which already exists on the gateway class and safely downgrades orphan `tool_use` / `tool_result` blocks after `Esc` or `/compact` instead of crashing `vscode.lm`!).
   - **Streaming content-block state machine (`GW-3`)**:
     - Replace unconditional index-`0` text block start with explicit `nextIdx = 0`, `openTextIdx = null`, `sawToolUse = false`:
       - On text delta `txt`: if `openTextIdx === null`, emit `content_block_start` (`index: nextIdx`, `{type: "text", text: ""}`) and set `openTextIdx = nextIdx++`; emit `content_block_delta` (`index: openTextIdx`, `text_delta`).
       - On `LanguageModelToolCallPart`: if `openTextIdx !== null`, emit `content_block_stop` (`index: openTextIdx`) and set `openTextIdx = null`; set `toolIdx = nextIdx++`, `sawToolUse = true`; emit `content_block_start` (`tool_use`), `content_block_delta` (`input_json_delta`), `content_block_stop` (`index: toolIdx`).
       - On stream end (when not cancelled): if `openTextIdx !== null`, close it; else if `nextIdx === 0`, emit empty text block `start` + `stop` at `index: 0`. Set `stop_reason: sawToolUse ? "tool_use" : "end_turn"`.
   - **Token usage reporting (`GW-5`)**:
     - Compute `inputTokens` before `message_start` via `await L.countTokens(b)` (wrapped in `try`/`catch` with `Math.ceil(b.length / 4)` fallback) and `outputTokens` before `message_delta` via `await L.countTokens(k)` (with `Math.ceil(k.length / 4)` fallback) so Claude Code's context meter and `PreCompact` hook receive real token counts!

---

## 7. Phased Implementation Checklist & Test Matrix

### 7.1 Execution Order (Follow Phase by Phase)

1. **Phase 1 — Tags & Verbatim Mode (`adapter/mem0_adapter/tags.py`, `provenance.py`, `capture.py`, `conversation_mcp.py`, `local_swap.py`)**
   - Implement `tags.py` (`RF-6`, `RF-7`).
   - Add `memories.tags_json` migration + `link_memory(..., tags=...)` + `update_memory_tags` in `provenance.py` (`RF-9`).
   - Add `MEMORY_ADD_INSTRUCTIONS` + hardened `INSTRUCTIONS` + passive user-turn hashtag attachment in `capture.py` (`RF-3`, `RF-4`, `RF-8`).
   - Add `verbatim` + `tags` to `memory_add`, `tags` + `tag_match` to `memory_search`, `tags` to `memory_update`, and `tags` + `verbatim` to `_memory_row` in `conversation_mcp.py` (`RF-1`, `RF-2`, `RF-5`, `RF-10`).
   - Run `python -m pytest tests/unit/test_tags.py tests/unit/test_memory_add.py tests/unit/test_memory_crud.py tests/unit/test_provenance.py -q`.

2. **Phase 2 — Recall Ranking, Session Correlation & Multi-Chunk Dedupe (`config.py`, `session_context.py`, `recall.py`, `local_swap.py`)**
   - Add `max_per_session: 2`, `sibling_min_score: 0.72`, `memory_live_transcript_window_seconds: 14400` to `config.py:DEFAULTS`.
   - Update `session_context.py` (`EVIDENCE_KINDS` + live-transcript `mtime` check, preserving `TC-PI-06` and `TC-PI-07`) (`RF-13`, `RF-14`).
   - Update `recall.py` (`rank` tag-overlap bonus, `dedupe_same_session` `max_per_session` + `manual/memory_add` exemption, `format_recall` grouped session headers + `[tags: ...]`) (`RF-11`, `RF-12`, `RF-15`).
   - Update `local_swap.py` (`tags` / `tag_match` Qdrant + post-filter, `is_explicit_recall_query` unseen bypass) (`RF-10`, `RF-16`).
   - Run `python -m pytest tests/unit/test_session_context.py tests/unit/test_recall.py tests/unit/test_local_swap.py -q`.

3. **Phase 3 — Cross-Harness Parity (`conversation_mcp.py`, `transcript.py`, `parsers/claude_code.py`, `scoping.py`, `install.py`, `scripts/install.ps1`, `docs/templates/`)**

   - Add `--data-dir` / `--plugin-data-dir` parsing to `conversation_mcp.py:main` and `FederatedRegistry` + `FederatedArchiveIndex` to `ConversationContext` (`HP-1`, `HP-2`).
   - Add Claude Code (`<CLAUDE_DIR>/projects`) and Codex (`<CODEX_DIR>/sessions`) lookup to `transcript.py:resolve` (`HP-3`).
   - Fix `parsers/claude_code.py` (`session_start` first-timestamp, message-anchored `_active_branch`, `start_offset > 0` multi-chain safety) + observer skip in `capture.py` (`HP-4`).
   - Update `scoping.VERIFIED_RESUME_HOSTS` (`HP-8`), `install.py`, `scripts/install.ps1`, `docs/templates/copilot-instructions-memory.md`, and `.github/copilot-instructions.md` (`HP-5`, `HP-6`, `HP-7`).
   - Run `python -m pytest tests/unit/test_parsers.py tests/unit/test_transcript_resolve.py tests/unit/test_install.py tests/unit/test_install_harnesses.py tests/unit/test_reopen.py tests/unit/test_reopen_contract.py tests/unit/test_conversation_mcp.py -q`.

4. **Phase 4 — Runtime LLM Hardening & Portable Gateway Patcher (`llm_provider.py`, `scripts/patch_copilot_gateway.py`, optional `<MEM0_OSS_ROOT>`)**
   - Add `_wrap_generate_response_messages` (`developer` → `system` + multi-`system` join) and `AWSBedrockLLM._test_connection` bypass in `adapter/mem0_adapter/llm_provider.py` (`LLM-1`, `LLM-2`), plus upstream edits in `<MEM0_OSS_ROOT>` when present (`LLM-3`).
   - Implement `scripts/patch_copilot_gateway.py` (`GW-1`…`GW-5`) and unit tests `tests/unit/test_patch_copilot_gateway.py` against synthetic minified JS fixtures.
   - Run `python -m pytest tests/unit/test_llm_provider_logic.py tests/unit/test_patch_copilot_gateway.py -q`.

5. **Phase 5 — Full Regression Suite & Optional Local Apply**
   - Run the full unit suite: `python -m pytest tests/unit -q`.
   - Run `python scripts/patch_copilot_gateway.py --check` (and `--apply` if a local gateway extension is installed and approval is given).

### 7.2 Required Automated Test Cases

| Test File | Cases to Add / Verify |
|---|---|
| `tests/unit/test_tags.py` *(new)* | `extract_hashtags` ignores PowerShell `#comments` inside ``` ```powershell ``` fences, inline `` `#code` ``, `#` Markdown Headings, `#123`, and `https://host/path#anchor`, while extracting `#upgrade #install #splunk #UniversalForwarder`; `has_fenced_code` detection; `MAX_TAGS = 20` cap & order-preserving dedupe. |
| `tests/unit/test_memory_add.py` | `verbatim=True` calls `mem.add(..., infer=False)` with zero LLM dependency; `verbatim=None` auto-selects `infer=False` on fenced code `<= 4000` chars and `infer=True` on plain prose; `tags` + inline `#hashtags` stored in Qdrant metadata and `Registry.memories.tags_json`. |
| `tests/unit/test_memory_crud.py` | `memory_search(tags=[...], tag_match="any")`. |
| `tests/unit/test_session_context.py` | All existing `TC-PI-01…09` pass unchanged; `assistant_stop` / `tool_result` events count as active evidence; `cwd` candidate with old event (`3000s`) but fresh live transcript file `mtime` (`2s` ago) resolves with `source="hook"`, `matched_on="cwd"`, `confidence="high"`. |
| `tests/unit/test_recall.py` & `test_local_swap.py` | Tag-overlap boost in `rank()`; `dedupe_same_session` keeps distinct `manual-*` and `memory_add` items plus `max_per_session=2` high-score siblings grouped in `format_recall`; `is_explicit_recall_query` bypasses `store.unseen()`. |
| `tests/unit/test_conversation_mcp.py` | `main(["--data-dir", ...])` loads target dir; `FederatedRegistry` & `FederatedArchiveIndex` resolve sessions/archives from sibling `claude-code-plugin` and `codex-plugin` even when `machine_id` differs, while writes stay in primary `data_dir`. |
| `tests/unit/test_parsers.py` & `test_transcript_resolve.py` | Claude Code `2.1.x` fixture (`queue-operation`, `attachment`, `user`, `assistant`, `file-history-snapshot`, `last-prompt`, `atis-latch`) preserves earliest `session_start`, full `user`/`assistant` chain, and `start_offset > 0` incremental turns; `transcript.resolve` discovers `<CLAUDE_DIR>/projects/**/*.jsonl` and `<CODEX_DIR>/sessions/**/*.jsonl`. |
| `tests/unit/test_install_harnesses.py` | Non-destructive `remove_claude_block` preserves foreign hooks on shared events; Codex `hooks.json` + `features.codex_hooks = true` + `--data-dir` rendered/merged/removed cleanly; `upsert_instruction_block` preserves existing `CLAUDE.md` / `AGENTS.md` content outside markers; `detect_claude_conflicts` flags `claude-mem@thedotmack`. |
| `tests/unit/test_llm_provider_logic.py` | `_wrap_generate_response_messages` normalizes `developer` → `system` and joins multiple `system` messages with `"\n\n"`; `AWSBedrockLLM._test_connection` suppressed by default. |
| `tests/unit/test_patch_copilot_gateway.py` *(new)* | Synthetic minified bundle tests for `extract_aliases`, `replace_js_method` (including nested template literals), `/v1/responses` (`developer` role + `tools` + `function_call` round-trip), `/v1/messages` (post-`tool_use` text block index + `anthropicMessagesToLlmMessages` + token counts), idempotency, and `--revert`. |
