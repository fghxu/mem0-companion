# Mem0 VS Code Copilot Adapter — Detailed Design

Companion to [SPEC.md](./SPEC.md) (requirements + decision log) and [TEST-PLAN.md](./TEST-PLAN.md) (TDD cases).
**Goal of this document:** a coding agent can implement the adapter from this document alone, without asking further questions. Where a fact was verified on the machine, it is stated as fact; where it must be verified on day 1, it is listed in SPEC §9 (V1–V10) and repeated here as a `VERIFY:` note.

> **2026-12-12 — Universal-memory supersede note.** The authoritative design for
> identity, scope, recall output, MCP tools, migration, and the Codex/Claude Code
> harnesses is now [UNIVERSAL-MEMORY-DESIGN.md](./UNIVERSAL-MEMORY-DESIGN.md)
> (requirements: [UNIVERSAL-MEMORY-SPEC.md](./UNIVERSAL-MEMORY-SPEC.md)).
> The scoping details in **§5.4, §6.2, §12.1, and §14** are superseded; the rest
> of this document remains valid architecture history.

Conventions: `~` = `C:\Users\Frank`. Python = the mem0-install venv interpreter unless stated otherwise. All paths in code are derived from config, never hardcoded.

---

## 1. High-level architecture

```text
┌────────────────────────────  HOSTS (same Copilot harness)  ───────────────────────────┐
│  VS Code (Copilot session target)          Copilot CLI (copilot.exe, bundled shim)    │
└───────────────┬──────────────────────────────────────────────┬───────────────────────┘
                │  reads hook files from  ~\.copilot\hooks\*.json  (both dialects)
                ▼
   ~\.copilot\hooks\mem0-adapter.json  ──►  adapter/hooks/dispatcher.py  <event> [args]
                │                                          │
   ┌────────────┴────────────┐              ┌─────────────┴───────────────┐
   │  RECALL EVENTS          │              │  CAPTURE EVENTS             │
   │  sessionStart           │              │  agentStop / Stop           │
   │  userPromptSubmitted    │              │  preCompact / PreCompact    │
   │  (+ SessionStart,       │              │  (+ periodic / idle flush   │
   │     UserPromptSubmit    │              │   spawned by hook_runner)   │
   │     aliases)            │              │                              │
   └────────────┬────────────┘              └─────────────┬───────────────┘
                ▼                                          ▼
     fast-path checks (ms)                          write handoff JSON (spool)
     - 1st prompt ≥ min chars?                      <data>\pending\<packet>.json
     - trigger phrase?                              return in ≤100 ms
                │                                          │
     ┌──────────┴──────────┐                     detached worker process
     │ warm_bridge=false   │                     adapter/core/flush_worker.py
     │ COLD SEARCH PATH    │                     (vendored, unchanged)
     │ fastembed only +    │                     │
     │ Qdrant REST         │                     ▼
     └──────────┬──────────┘            local_swap.flush_session  (patched into
                │                        memory_core; our code)
     ┌──────────┴──────────┐                     │
     │ warm_bridge=true    │              ┌─────┴──────────────────────────┐
     │ BRIDGE DAEMON       │              │ 1 read transcript since cursor │
     │ 127.0.0.1:8791      │              │   (events.jsonl, parser v1)   │
     │ holds fastembed +   │              │ 2 archive append (byte copy)  │
     │ qdrant client warm  │              │ 3 normalize → mem0 messages   │
     └──────────┬──────────┘              │ 4 mem0_local.get_memory().add │
                │                         │   (LLM 127.0.0.1:3030, Qdrant)│
                └──────────┬──────────┘   │ 5 results → provenance.db     │
                           ▼              │ 6 dedupe post-pass (knob)     │
              {"additionalContext":        └─────┬──────────────────────────┘
               "...memories + session ids                │
                + copilot --resume hint"}               ▼
                printed to stdout            ~\.mem0\vscode-copilot-plugin\
                (injected into the           ├── config.json
                 model prompt)                ├── provenance.db     (registry)
                                             ├── archive\<machine>\<sid>\
                                             │   ├── events.jsonl
                                             │   ├── meta.json
                                             │   └── checkpoints\
                                             ├── evidence.sqlite3  (vendored core)
                                             ├── pending\          (handoff spool)
                                             └── logs\
```

Explicit agent surfaces (independent of hooks):

```text
 VS Code mcp.json ──► mem0-local   (EXISTING add/search/list/update/delete; untouched)
                 └─► mem0-companion (NEW stdio MCP: conversation_search / conversation_open /
                                    conversation_list / memory_sources)
 CLI user tools  ──► python -m mem0_adapter open <session_id>   (viewer / resume hint)
                    python -m mem0_adapter backfill ...          (batch driver)
                    python -m mem0_adapter status                (diagnostics)
```

**Design principles**
1. Upstream code enters only through `scripts/sync_core.py` (vendoring + patch) from the user's fork `C:\git\github\mem0-oss` (`fghxu/mem0`, branch `main`). The fork's tracked files are never modified — it stays a clean, pullable mirror of `mem0ai/mem0`. (The future Codex/CC cloud-removal port is a fork *branch*, never a `main` change.)
2. The vendored core's machinery (evidence store, handoff/recovery, redaction, idle/periodic flush, scoping helpers) is reused as-is; our code replaces only the cloud transport and adds host-specific pieces (parser, archive, registry, recall, viewer).
3. Hooks never block the host: recall paths are time-boxed, capture is enqueue-and-return.
4. No cloud: patched core contains no non-loopback URL; telemetry hard-off; enforced by TC-NET-*.

---

## 2. Repository layout

```text
C:\git\mem0-companion\
├── docs\
│   ├── SPEC.md                  # requirements + ADR-001..012 (interview log)
│   ├── DESIGN.md                # this file
│   ├── TEST-PLAN.md             # 130 TDD cases (TC-*)
│   └── Installation.md          # agent-readable install runbook (pairs with install.ps1)
├── adapter\                     # the product
│   ├── hooks\
│   │   ├── hooks.json.template  # rendered by installer with absolute paths
│   │   └── dispatcher.py        # single hook entry point
│   ├── core\                    # VENDORED from agent-plugin-core/python (generated; do not hand-edit)
│   │   ├── memory_core.py       #   + appended LOCAL-SWAP patch block (see §4)
│   │   ├── hook_runner.py       #   unchanged
│   │   ├── flush_worker.py      #   unchanged
│   │   ├── mcp_server.py        #   unchanged (search_memories MCP tool)
│   │   ├── memory_cli.py        #   unchanged
│   │   ├── telemetry.py         #   + appended hard-disable patch
│   │   └── _harness_id.py       #   generated: HARNESS_ID="vscode-copilot"
│   ├── mem0_adapter\            # OUR package (pure additions)
│   │   ├── __init__.py
│   │   ├── config.py            # load/merge/precedence, defaults
│   │   ├── local_swap.py        # local transport impls + apply() patcher
│   │   ├── transcript.py        # events.jsonl reader (cursor, tolerant parse)
│   │   ├── parsers\
│   │   │   ├── __init__.py      # parser registry: name -> parser (versioned)
│   │   │   ├── copilot_events.py    # parser "copilot-events" v1
│   │   │   └── local_chatsessions.py# parser "local-chatsessions" v1 (backfill)
│   │   ├── normalizer.py        # transcript events → mem0 messages (bounds, excludes)
│   │   ├── capture.py           # worker-side capture pipeline (cursor→archive→add→registry)
│   │   ├── archive.py           # archive store (append, meta, checkpoints, gzip)
│   │   ├── provenance.py        # provenance.db registry (DDL, queries, tombstones)
│   │   ├── recall.py            # cold minimal search + ranking + context formatting
│   │   ├── bridge.py            # warm bridge HTTP daemon (stdlib http.server)
│   │   ├── trigger.py           # trigger-phrase matcher
│   │   ├── viewer.py            # transcript → Markdown renderer
│   │   ├── conversation_mcp.py  # stdio MCP server (conversation/memory tools)
│   │   ├── backfill.py          # batch driver + bundle import (CLI)
│   │   └── status.py            # diagnostics CLI
│   └── requirements.txt         # documents: none beyond the mem0-install venv
├── scripts\
│   ├── sync_core.py             # vendor + patch + static no-cloud check
│   ├── install.ps1              # installer (see §17, docs/design-and-specs/Installation.md)
│   ├── uninstall.ps1
│   └── run_conformance.py       # one-command smoke suite (exit code = gate)
├── tests\                       # pytest (see TEST-PLAN.md)
│   ├── unit\  ├── integration\  ├── fault\  ├── fixtures\  └── eval\
└── README.md
```

Import mechanics (important): `dispatcher.py` and every entry point insert BOTH `adapter\core` and the adapter root (parent of `mem0_adapter`) on `sys.path`, then import `memory_core` first. The appended patch block inside `memory_core.py` (§4) locates the adapter root from `__file__` and imports `mem0_adapter.local_swap`, which rebinds the cloud functions **before any consumer module runs** — so `hook_runner`/`flush_worker`/`mcp_server`'s `from memory_core import search_memories, api_key, ...` bindings resolve to the patched objects in every process, including the detached worker.

---

## 3. Component contracts (summary)

| Component | Contract | Tests |
|---|---|---|
| `dispatcher.py` | CLI `dispatcher.py <event> [--reason R]`; reads hook JSON from stdin; ≤100 ms for capture events; returns `{}`-safe output; never raises (log-and-exit-0 like the Kimi adapter) | TC-DIS-* |
| `sync_core.py` | `python scripts/sync_core.py [--upstream PATH] [--check]`: vendor (default upstream = the fork `C:\git\github\mem0-oss`) → patch → static audit; `--check` = CI drift mode | TC-VEN-*, TC-NET-* |
| `local_swap.py` | `apply(namespace)` rebinds `api_key`, `flush_session`, `search_memories`, `_doctor_mem0_authentication`, `forget_remote_repo`; provides `local_flush_session`, `local_search_memories` | TC-SWP-* |
| `transcript.py` | `read_events(path, start_offset) -> (events, new_offset, stats)`; tolerant; never raises on bad lines | TC-TRA-* |
| `parsers.copilot_events` | `parse(session_dir, cursor) -> SessionRecord + NormalizedEvents` | TC-PAR-* |
| `normalizer.py` | `to_messages(events, cfg) -> list[{role, content}]` bounded, excludes applied | TC-NRM-* |
| `capture.py` | `capture_session(session_id, reason, cfg) -> CaptureResult` (idempotent) | TC-CAP-* |
| `archive.py` | `append(session, path, offset)`, `snapshot_meta`, `copy_checkpoint`, `finalize` | TC-ARC-* |
| `provenance.py` | registry DDL §11; upserts, memory links, sync states, tombstones, queries | TC-PRV-* |
| `recall.py` | `search_and_format(query, ctx, cfg, timeout) -> (context_str, meta)` | TC-REC-* |
| `bridge.py` | `POST /search`, `GET /health`; single instance; idle shutdown | TC-BRG-* |
| `viewer.py` | `render(session_id, origin) -> Markdown path` (+ resume hint) | TC-VIW-* |
| `conversation_mcp.py` | 4 tools (schemas §14) | TC-MCP-* |
| `backfill.py` | CLI (§15); resumable, chronological, idempotent | TC-BKF-* |
| `config.py` | §16 precedence; typed access, validation, defaults | TC-CFG-* |

---

## 4. Vendoring & patch pipeline (`scripts/sync_core.py`)

```text
  C:\git\github\mem0-oss\integrations\agent-plugin-core\python\*.py    (the fork fghxu/mem0, branch main)
        │  1. copy *.py → adapter\core\
        │  2. write adapter\core\_harness_id.py
        │  3. append LOCAL-SWAP block to adapter\core\memory_core.py
        │  4. append DISABLE block to adapter\core\telemetry.py
        │  5. static no-cloud audit (fail = non-zero exit)
        ▼
  adapter\core\   (generated — never hand-edit; regenerate with sync_core.py)
```

**`_harness_id.py`** (generated content):
```python
HARNESS_ID = "vscode-copilot"
SOURCE_TAG = "VSCODE_COPILOT_PLUGIN"
PLATFORM_SOURCE = "MEM0_PLUGIN"      # unused after patch; kept for import compatibility
PLATFORM_APPLICATION = ""
```

**Block appended to `memory_core.py`** (exact text, applied by the script):
```python

# --- BEGIN LOCAL-SWAP PATCH (mem0-companion; applied by scripts/sync_core.py; do not hand-edit) ---
import sys as _ls_sys
from pathlib import Path as _ls_Path
_LS_ADAPTER_ROOT = _ls_Path(__file__).resolve().parent.parent
if str(_LS_ADAPTER_ROOT) not in _ls_sys.path:
    _ls_sys.path.insert(0, str(_LS_ADAPTER_ROOT))
from mem0_adapter import local_swap as _ls_swap
_ls_swap.apply(globals())
del _ls_sys, _ls_Path, _LS_ADAPTER_ROOT, _ls_swap
# --- END LOCAL-SWAP PATCH ---
```
Because Python executes the module body (including this block) before any `from memory_core import …` in `hook_runner`/`flush_worker`/`mcp_server`, every consumer binds the patched names. `local_swap.apply()` must therefore be **import-safe and side-effect-light** (no Qdrant/LLM connections at import; heavy objects are lazy singletons).

**Block appended to `telemetry.py`:**
```python

# --- BEGIN LOCAL PATCH (mem0-companion): telemetry hard-disabled — no-cloud constraint ---
def is_enabled() -> bool:  # noqa: F811
    return False
POSTHOG_API_KEY = ""
POSTHOG_CAPTURE_URL = "http://127.0.0.1:1/"
POSTHOG_BATCH_URL = "http://127.0.0.1:1/"
# --- END LOCAL PATCH ---
```

**Static no-cloud audit** (step 5, also run by conformance): scan every `*.py` under `adapter\` for string-literal URLs (`https?://…`); every match must have host in {`127.0.0.1`, `localhost`}; additionally assert the literal `api.mem0.ai` does not occur outside comments. `sync_core.py --check` re-runs the whole pipeline into a temp dir and diffs against `adapter\core\` (drift detection, mirroring upstream `build.py --check`).

> **Note 2026-12-08 (step 2 implementation):** the audit as written is unsatisfiable against the
> upstream sources as they exist at `cae3d8cd` — the vendored files themselves carry the literals
> `DEFAULT_API_URL = "https://api.mem0.ai"` (memory_core.py:31) and the two PostHog URLs
> (telemetry.py:95-96). Resolution implemented in `scripts\sync_core.py`: an explicit,
> reviewable **URL-neutralization table** (`URL_NEUTRALIZATIONS`) rewrites exactly those three
> literals to `http://127.0.0.1:1/…` during vendoring (pipeline step 3), and the audit then runs
> over the *generated* tree. Behaviorally the rewrite is redundant (the appended telemetry block
> re-binds the same constants, and `local_swap` replaces every caller of `DEFAULT_API_URL`), but it
> keeps TC-NET-01 a true static gate. If upstream changes those lines, `sync_core.py` fails loudly
> rather than silently skipping the substitution.

**Upstream updates:** pull `mem0ai/mem0` into the fork (`C:\git\github\mem0-oss`; origin is `git@github.com:fghxu/mem0` — add an `upstream` remote pointing at `mem0ai/mem0` once, then `git pull upstream main`) → re-run `sync_core.py` → review the (small) diff of vendored files → run conformance. Upstream changes to `flush_session`/`search_memories` signatures are absorbed by `local_swap` version checks (see §5.9).

---

## 5. Local swap layer (`mem0_adapter/local_swap.py`)

### 5.1 Binding (`apply(namespace: dict)`)
Rebinds in `memory_core`'s namespace (guard: idempotent, safe to call twice):
```python
def apply(ns):
    ns["api_key"] = _local_api_key
    ns["flush_session"] = local_flush_session
    ns["search_memories"] = local_search_memories
    ns["_doctor_mem0_authentication"] = _local_doctor
    ns["forget_remote_repo"] = _local_forget_repo
```

### 5.2 `_local_api_key() -> str`
Returns the sentinel `"local-stack"`. Purpose: satisfy the upstream `if not key: return {"status": "local-only"}` gates so the local path runs. Any *real* `MEM0_API_KEY` found in the environment is a **misconfiguration** on a no-cloud machine → log a warning and still return the sentinel (never use the real key; TC-SWP-05).

### 5.3 `local_flush_session(store, hook_input, reason) -> dict`
Same signature and store-bookkeeping contract as upstream `flush_session`, with the network replaced by the local pipeline. Pseudocode (full behavior contract):

```python
def local_flush_session(store, hook_input, reason):
    session_id = _session_id(hook_input)                 # upstream helper, unchanged
    if session_id == "unknown-session":
        return {"status": "error", "reason": "no-session-id"}
    repo = store.repo_for_session(session_id, hook_input.get("cwd"))
    prepared = store.prepare_flush(repo, session_id, reason)
    if prepared is None:
        return {"status": "nothing-to-flush"}
    packet_id, events = prepared

    cfg = config.load()
    result = capture.capture_session(session_id, reason="flush:" + reason, cfg=cfg,
                                      repo=repo, store=store)
    # capture_session returns one of:
    #   {"status": "semantic-succeeded", "memory_count": n, "duration_ms": ms,
    #    "memory_ids": [...], "archived_bytes": b}
    #   {"status": "nothing-to-flush"}          (no new transcript bytes)
    #   {"status": "error", "reason": "..."}    (stack unavailable → queued for retry)

    store.update_flush(packet_id,
                       status=result["status"], semantic_event_id="", error=result.get("reason", ""))
    store.operation(repo, session_id, "flush", result.get("duration_ms", 0.0),
                    result["status"].startswith("semantic") or result["status"] == "nothing-to-flush",
                    item_count=result.get("memory_count", 0))
    return result
```
Rules:
- **Idempotent:** `capture_session` internally uses the provenance cursor; a repeated call with unchanged transcript returns `nothing-to-flush`. Retries never duplicate (also guaranteed downstream by md5 dedup).
- **Failure semantics:** on Qdrant/LLM connection errors, return `{"status": "error", ...}`; the vendored retry machinery (flush_record requeue, `MAX_FLUSH_ATTEMPTS=5`, stale `.running` handoff recovery after 300 s, 7-day expiry) handles retries unchanged.
- **No event polling:** OSS `add()` is synchronous; there is no `_wait_for_event` equivalent. `semantic_event_id` stays `""`.
- The EvidenceStore `events` (hook signals) still mark what was *signaled*; the transcript cursor marks what was *extracted*. Both are recorded; only the cursor gates extraction.

### 5.4 `local_search_memories(store, repo, session_id, query, *, top_k=None, category=None, scope=None, run_id=None, operation="search", timeout=5) -> MemorySearchResult`

> **2026-12-12 — superseded (revision 3).** The default is now `scope=global`
> (`filters={"user_id": cfg.user_id}` — the configured identity). `repo`/`dir`
> are opt-in narrowing and match `project_id`/`dirs` only; `app_id`/`agent_id`
> are provenance, not narrowing keys. `mine` is a deprecated alias of `global`.
> No identity migration is required for this. The pseudocode below is retained
> as history; use [UNIVERSAL-MEMORY-DESIGN.md](./UNIVERSAL-MEMORY-DESIGN.md) §2–§4.

Keeps the upstream signature and bookkeeping; the body:

```python
cfg = config.load()
user = cfg.user_id                      # "frank"; never model-chosen
filters = {"user_id": user}
if run_id:
    filters["run_id"] = run_id
scope_f = resolve_search_scope(scope)
if scope_f in ("repo", "dir"):
    filters = {"AND": [filters, {"metadata": {"project_id": repo.project_id}}]}
    if scope_f == "dir" and repo.directory:
        filters["AND"].append({"metadata": {"dirs": {"contains": repo.directory}}})
limit = min(max(top_k or cfg.top_k, 1), 20)
try:
    with _timeout(timeout):
        results = memory().search(query, filters=filters, limit=limit * 3, threshold=cfg.threshold)
except Exception:
    return MemorySearchResult(False, 0, 0, [])            # graceful degrade, logged
ranked = _rank(results["results"], current_project=repo.project_id, cfg=cfg)[:limit]
# bookkeeping identical to upstream: store.unseen / mark_injected / operation / telemetry
return MemorySearchResult(True, matched_count=len(results["results"]),
                           already_shown_count=..., memories=ranked)
```
- `category`: accepted and validated against `CODING_MEMORY_CATEGORY_NAMES` (upstream behavior); applied as a client-side filter on `metadata.categories` — **we never write categories in v1, so category searches return empty; documented gap** (SPEC §8.6).
- `memory()` = lazy singleton around `mem0_local.get_memory()` (imported from the configured `mem0_install` root via `config.py` path injection; connection errors never raised at import).

### 5.5 Ranking (`_rank`)
`final = 0.65 * vector_score + 0.25 * recency_component + 0.10 * project_component`
- `vector_score` = Qdrant score normalized to [0,1] (cosine).
- `recency_component` = `exp(-age_days / 365)` where `age_days` = now − `metadata.session_start` (fallback `created_at`).
- `project_component` = 1.0 if `metadata.project_id == current_project` else 0.0.
- Suppression: drop memories the store marked injected this session (`unseen`), then fill from the remainder.

### 5.6 `_local_doctor(...) -> dict`
`{"status": "ok", "mode": "local", "qdrant": <reachable?>, "llm": <reachable?>, "store": <path>}` — replaces the platform auth check; powers `status` CLI and `mem0-companion` MCP health.

### 5.7 `_local_forget_repo(...)`
Local equivalent of upstream `forget_remote_repo`: delete via `memory().delete(...)` filtered by metadata, and tombstone in the registry (§11.5). Deletion always leaves a tombstone row.

### 5.8 Extraction instructions (merged, with echo rule)
`capture.py` passes `prompt=` to `add()`:
```python
INSTRUCTIONS = PROJECT_MEMORY_INSTRUCTIONS + "\n\n" + PERSONAL_MEMORY_INSTRUCTIONS + """

Echo rule: some messages may restate facts that were injected as recalled context
(marked with a "Mem0 recalled memories" header or [mem0-recall] tags). Do NOT
extract those restatements as new memories. Only extract new information established
in this conversation.
"""
```
(excludes: if `exclude.reasoning_text`, the normalizer drops `reasoningText`; if `exclude.tool_results`, tool result bodies are replaced by success/error markers.)

### 5.9 Upstream-drift guard
`local_swap.apply` asserts the presence of the upstream symbols it rebinds (`api_key`, `flush_session`, `search_memories`, `_doctor_mem0_authentication`, `forget_remote_repo`). A missing symbol (upstream refactor) raises a loud `LocalSwapError` at first import → conformance fails → human re-syncs deliberately. Never a silent no-op.

---

## 6. Hook wiring

### 6.1 `hooks.json.template` (rendered by installer; both dialects; `medium` coverage)

```json
{
  "version": 1,
  "hooks": {
    "sessionStart":     [{ "hooks": [ { "type": "command", "command": "{{PYTHON}} \"{{DISPATCHER}}\" session-start", "timeout": 6 } ] }],
    "SessionStart":     [{ "hooks": [ { "type": "command", "command": "{{PYTHON}} \"{{DISPATCHER}}\" session-start", "timeout": 6 } ] }],
    "userPromptSubmitted": [{ "hooks": [ { "type": "command", "command": "{{PYTHON}} \"{{DISPATCHER}}\" user-prompt", "timeout": 6 } ] }],
    "UserPromptSubmit": [{ "hooks": [ { "type": "command", "command": "{{PYTHON}} \"{{DISPATCHER}}\" user-prompt", "timeout": 6 } ] }],
    "agentStop":        [{ "hooks": [ { "type": "command", "command": "{{PYTHON}} \"{{DISPATCHER}}\" stop", "timeout": 3 } ] }],
    "Stop":             [{ "hooks": [ { "type": "command", "command": "{{PYTHON}} \"{{DISPATCHER}}\" stop", "timeout": 3 } ] }],
    "preCompact":       [{ "hooks": [ { "type": "command", "command": "{{PYTHON}} \"{{DISPATCHER}}\" flush --reason pre-compact", "timeout": 3 } ] }],
    "PreCompact":       [{ "hooks": [ { "type": "command", "command": "{{PYTHON}} \"{{DISPATCHER}}\" flush --reason pre-compact", "timeout": 3 } ] }]
  }
}
```
`full` coverage adds `PostToolUse`/`postToolUse` (matcher `.*`), `SubagentStart/Stop`(+camel), `sessionEnd`/`SessionEnd` — the installer renders the selected set from `hook_coverage`. `minimum` renders only sessionStart + agentStop pairs. Separate files per coverage are NOT used — one file, selected at render time.

### 6.2 `dispatcher.py` — event routing

```text
stdin JSON payload ──► sniff harness (see 6.3) ──► route:
  session-start  → core hook_runner action "session-start"  (records session start; no search)
  user-prompt    → first_prompt_memory_output (vendored: search once on 1st prompt ≥20 chars)
                   ELSE trigger.on_demand(payload) → search + inject
  stop           → default_record_stop (records last_assistant_message) + enqueue handoff
  flush          → enqueue handoff with reason
Wrap: hook_runner.entry_point / run() (vendored orchestration), stdout captured,
      only our additionalContext JSON printed. All exceptions → log_failure + exit 0.
```

Recall output contract (printed on stdout, Copilot-harness top-level form; Local-harness form handled by dialect sniffing — `VERIFY: V2/V9`):

> **2026-12-12 — superseded.** Each line now also includes the harness/host and
> the workspace tail; the footer is harness-aware (`copilot --resume`,
> `claude --resume`, `codex resume`) and falls back to the archive/MCP path when
> the host is unknown. See
> [UNIVERSAL-MEMORY-SPEC.md](./UNIVERSAL-MEMORY-SPEC.md) §7.

```json
{ "additionalContext": "Mem0 recalled memories from earlier work:\n• <fact>\n  [session 2ad09bbf-… · 2026-12-03 · project pretoolhook]\n• <fact2>\n…\nReopen a source chat: copilot --resume <full-session-id>" }
```
Hard budget: `max_context_chars` (default 4000). Every memory line MUST include the short session id; the footer MUST include one full resumable id (the highest-ranked memory's). No results → print nothing (fast no-op).

### 6.3 Harness sniffing
`hook_event_name` present + snake_case fields (`tool_use_id`, `stop_hook_active`) → Local dialect; camelCase event names → Copilot dialect. Normalization maps both to internal action names (table above). Unknown fields are preserved (never dropped) — payloads are logged (redacted) to `logs\hooks.jsonl` for diagnostics.

### 6.4 Fast paths (latency contract)
- `user-prompt`, not first prompt, no trigger-phrase match, `warm_bridge=false` → **exit within 150 ms** (no fastembed import: the first-prompt flag is read from the evidence store; phrase match is regex).
- `stop`/`flush` → write handoff + exit ≤ 100 ms.
- First-prompt cold search budget: ≤ 1.5 s wall (VERIFY at impl; TC-PER-01). Bridge mode: ≤ 500 ms.

---

## 7. Transcript parsing

### 7.1 `parsers/copilot_events.py` (parser id `copilot-events`, version 1)
Input: `<session_dir>/events.jsonl` (append-only). API:
```python
def parse(session_dir: Path, start_offset: int) -> ParsedSession
@dataclass ParsedSession:
    session_id: str; workspace_path: str | None; selected_model: str | None
    session_start: str | None; producer: str | None; host: str  # "vscode"|"copilot-cli"|"unknown"
    events: list[dict]        # raw event dicts, new lines only
    new_offset: int           # byte offset after last complete line
    stats: ParseStats         # lines_read, lines_skipped (malformed), bytes_read
```
Rules:
- Read from `start_offset`; only complete lines (a trailing partial line without `\n` is deferred — `new_offset` stops at the last `\n`). Never re-read old bytes.
- `session.start` supplies ids (sessionId, context.cwd, selectedModel, startTime, producer). `host`: `producer == "vscode-copilot-migration"` → `"vscode"`; else `"unknown"` (the harness doesn't distinguish VS Code vs CLI in `session.start` — `VERIFY: V10`-adjacent; provenance keeps `host` best-effort by design).
- Malformed JSON line → skipped, counted in `stats.lines_skipped`, logged; **never fatal**. >50% skipped lines → mark session `status="suspect"` in the registry (fail-loud diagnostic, extraction still proceeds on the parsed subset).
- Event types consumed downstream: `user.message`, `assistant.message`, `tool.execution_start`, `tool.execution_complete`, `session.task_complete`, `session.compaction_complete` (checkpoint copy), `subagent.started/completed` (evidence annotation). All other types are preserved in the archive but not extracted.

### 7.2 `parsers/local_chatsessions.py` (parser id `local-chatsessions`, version 1 — backfill only)
Input: `AppData\Roaming\Code\User\workspaceStorage\<hash>\chatSessions\*.jsonl`. Session id = filename stem; workspace = resolved from `<hash>\workspace.json` (parse `folder` URI; missing → `null`); `session_id` provenance = `null` (exempt, ADR-003). `VERIFY:` exact JSONL record schema on day 1 by inspecting 2–3 files (expected: one JSON object per line with role/content pairs — the design tolerates a `records: list` vs per-line shape via a flexible reader; the parser MUST ship a fixture-based unit test first, then a live sample check).

### 7.3 Parser registry
```python
PARSERS = {"copilot-events": copilot_events, "local-chatsessions": local_chatsessions}
def get_parser(name): ...
```
Every registry row stores `parser` + `parser_version`. Adding a format (phase 2: company-PC variants) = new module + registry row, no pipeline change (ADR-011).

---

## 8. Normalization → mem0 messages (`normalizer.py`)

```python
def to_messages(events: list[dict], cfg) -> list[dict]:
    # user.message            → {"role": "user",      "content": content}
    # assistant.message       → {"role": "assistant", "content": content + tool-request lines}
    # tool pair (start+complete) → rendered INTO the owning assistant message when the
    #   toolCallId matches a toolRequests entry of that message; otherwise a standalone
    #   assistant message:
    #   "[tool <name>] args: <bounded args 2000c> -> <success|error> result: <bounded 2500c>"
    # session.task_complete   → {"role": "assistant", "content": "Turn summary: <summary>"}
    # injected spans          → stripped when exclude.injected_spans (see 8.1)
```
Bounds (vendored constants): `MAX_COMMAND_CHARS=2000` (args), `MAX_RESULT_CHARS=2500` (results), per-flush episode cap `MAX_EPISODE_CHARS=12000`; chunking splits at **turn boundaries** so each `add()` batch stays under `MAX_EXTRACTION_INPUT_TOKENS=24000` tokens (est. `chars/4`). Never drop user/assistant message text (upstream guarantee preserved); only tool bodies are bounded.

### 8.1 Injected-span stripping (dedupe band ≥ 1)
The dispatcher records every injected context string (per session) into the evidence store setting `last_injected_context`. The normalizer removes any substring of a message matching a line from that record (≥ 30 chars, whitespace-normalized compare), replacing it with `[mem0-recall elided]`. Deterministic echo guard — no LLM judgment.

---

## 9. Capture worker pipeline (`capture.py`)

```text
capture_session(session_id, reason, cfg, repo, store)
  1. registry = provenance.open(cfg)
  2. row = registry.get_session(machine=cfg.machine_id, session_id)         # composite key
     if absent: create from parser session.start (origin="live", transcript_path, cursor=0)
  3. parsed = parsers.get_parser(row.parser).parse(session_dir, row.cursor)
     if parsed.new_offset == row.cursor and no new checkpoint: return {"status": "nothing-to-flush"}
  4. archive.append(row, parsed)                  # byte copy [cursor, new_offset), update meta
     archive.copy_checkpoint(...) on session.compaction_complete (checkpointPath files)
  5. messages = normalizer.to_messages(parsed.events, cfg)
     if not messages: advance cursor only; return nothing-to-flush
  6. for batch in chunk(messages):
        res = memory().add(batch, user_id=cfg.user_id, run_id=session_id,
                            metadata={...§11.2 provenance fields..., "event_range": [s, e]},
                            prompt=INSTRUCTIONS)
        for item in res["results"] where item["event"] == "ADD":
            registry.link_memory(mem0_id=item["id"], session, event_range, text_hash)
  7. registry.advance_cursor(machine, session_id, parsed.new_offset, stats)
  8. dedupe post-pass if cfg.dedupe >= 40 (§13)
  9. return {"status": "semantic-succeeded", "memory_count": n, "memory_ids": [...],
            "archived_bytes": b, "duration_ms": ms}
```
- LLM concurrency: the worker performs `add()` batches **sequentially** (one in flight); `backfill.llm_concurrency` raises this only for the batch driver, capped at 3 (endpoint cap 4 minus headroom).
- Machine id: stable value from `provenance.db` `machines` table (generated once from `machineguid`-style randomness; stored; overridable via `config.machine_id` for imports — the company-PC bundle manifest carries its own).

---

## 10. Archive

```text
<data>\archive\<machine-id>\<session_id>\
    events.jsonl          # appended copy (byte-identical prefix of the live file)
    meta.json             # {"session_id","machine","origin","parser","parser_version",
                          #  "workspace_path","project_id","session_start","content_hash",
                          #  "cursor","bytes","finalized":bool,"gz":bool,"updated_at"}
    checkpoints\cp-<n>.json    # copied compaction checkpoint files
```
- `append` opens live `events.jsonl` read-only, copies `[cursor, new_offset)`, appends; `content_hash` = sha256 of archived content, updated incrementally (hash state persisted in `meta.json` as hex + length).
- `finalize` (on `session.shutdown` event or backfill import): optional gzip of `events.jsonl` (config `archive.compress`), sets `finalized`.
- Retention: `archive.retention_days` (null = keep forever — default).
- Restoration path: `copilot sessions import <archive>\<sid>\events.jsonl` (VERIFY V7/V10).

---

## 11. Provenance registry (`provenance.db`, SQLite WAL)

### 11.1 DDL
```sql
CREATE TABLE machines(
  id TEXT PRIMARY KEY, label TEXT, first_seen TEXT NOT NULL);
CREATE TABLE sessions(
  machine_id TEXT NOT NULL, session_id TEXT NOT NULL,   -- composite PK (ADR-011)
  origin TEXT NOT NULL CHECK(origin IN ('live','backfill')),
  source_agent TEXT NOT NULL,        -- copilot-harness | local-harness | import
  host TEXT, status TEXT NOT NULL DEFAULT 'ok',   -- ok|suspect|partial|corrupt
  parser TEXT NOT NULL, parser_version TEXT NOT NULL,
  workspace_path TEXT, project_id TEXT, repo_root TEXT, git_remote TEXT, branch TEXT,
  session_start TEXT, session_end TEXT,
  transcript_path TEXT, archive_path TEXT,
  content_hash TEXT, cursor INTEGER NOT NULL DEFAULT 0, bytes INTEGER DEFAULT 0,
  event_count INTEGER DEFAULT 0, lines_skipped INTEGER DEFAULT 0,
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
  PRIMARY KEY (machine_id, session_id));
CREATE TABLE memories(
  memory_id TEXT PRIMARY KEY,        -- mem0 record UUID
  machine_id TEXT NOT NULL, session_id TEXT NOT NULL,
  event_range_start INTEGER, event_range_end INTEGER, text_hash TEXT,
  sync_state TEXT NOT NULL DEFAULT 'synced',  -- synced|pending|failed|tombstoned
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
  FOREIGN KEY (machine_id, session_id) REFERENCES sessions(machine_id, session_id));
CREATE TABLE dup_marks(              -- dedupe band 40-79 (mark-only)
  memory_id TEXT PRIMARY KEY, dup_of TEXT NOT NULL, similarity REAL, marked_at TEXT NOT NULL);
CREATE TABLE tombstones(             -- dedupe band 80-100 and explicit deletes
  memory_id TEXT PRIMARY KEY, reason TEXT NOT NULL, replaced_by TEXT,
  provenance_json TEXT,              -- full last-known record snapshot
  deleted_at TEXT NOT NULL);
CREATE TABLE sync_log(               -- append-only diagnostics
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, kind TEXT NOT NULL, detail TEXT);
```

### 11.2 Metadata written to Mem0 (per record, Q2/ADR-002 + Q9/ADR-009 + Q11)
```python
{"source_agent": "copilot-harness", "host": "vscode"|"copilot-cli"|"unknown",
 "session_id": <uuid or None>, "workspace_path": ..., "project_id": ...,
 "repo_root": ..., "git_remote": ..., "branch": ..., "git_sha": ...,
 "session_start": <ISO>, "origin": "live"|"backfill", "machine": <machine-id>,
 "capture_version": "1.0.0", "parser_version": "1", "event_range": [start, end],
 "dirs": ["", "sub/dir"] }  # run_id passed as API param = session_id when present
```

### 11.3 Key queries
- `memories_for_session(machine, sid)` → all memory ids + ranges (drives `memory_sources`, "everything from session X").
- `session_for_memory(memory_id)` → provenance block (drives recall output lines).
- `pending_sync()` → `sync_state IN (pending, failed)` → retry queue.
- Reconciliation job (`status --reconcile`): for each registry memory, `memory().get(id)`; missing → `sync_state=failed` (re-add from archive if content retained) — registry authoritative (ADR-002).

---

## 12. Recall paths

### 12.1 Cold path (`recall.py`, `warm_bridge=false`)
Minimal imports only: `fastembed` (dense encoder + BM25 sparse, same models as the stack), `urllib.request` (Qdrant REST `POST /collections/mem0/points/search` with hybrid prefetch — **mirror `mem0`'s query shape**: dense vector + sparse BM25 vector, filter, `limit`, `score_threshold`), `sqlite3` (evidence store for injected-marking). Never import `mem0`. Steps:

> **2026-12-12 — superseded (revision 3).** The default filter is
> `{"user_id": cfg.user_id}`; project metadata is not part of the default query.
> No identity migration is required. See
> [UNIVERSAL-MEMORY-DESIGN.md](./UNIVERSAL-MEMORY-DESIGN.md) §2/§6.

```text
embed(query) → qdrant hybrid search (filters: user_id=frank [+ project metadata])
→ drop threshold < 0.1 → rank (§5.5) → dedupe same-session repeats (keep best per session)
→ take top_k → format (§6.2 contract) → mark injected in evidence store
```
`VERIFY:` exact hybrid query payload vs the installed stack — implement by first recording the payload the OSS `Memory.search` produces (one-off instrumentation during development; TC-REC-01 asserts parity of results with `memory().search` on a fixture corpus, cosine ≥ 0.99 overlap on top-5).

### 12.2 Warm bridge (`bridge.py`, `warm_bridge=true`)
- stdlib `http.server` on `127.0.0.1:bridge_port`; endpoints: `GET /health` → `{"ok":true,"uptime_s":…,"model":"…"}`; `POST /search` body `{"query","project_id"?,"top_k"?,"filters"?}` → same result shape as §12.1.
- Holds one warm `recall.Searcher` (fastembed loaded once) + a Qdrant session.
- Lifecycle: dispatcher (and conversation MCP) lazily spawn it detached (same `detached_process_kwargs` as the core) if `/health` fails; single-instance lock `<data>\bridge.lock` (O_CREAT|O_EXCL with pid, stale after 60 s); idle shutdown after `bridge_idle_minutes` (default 30); logs to `<data>\logs\bridge.log`.
- Failure: bridge down and spawn fails → cold path fallback (config `bridge_fallback: true` default) → still degrade gracefully on total failure.

### 12.3 On-demand recall
- MCP path: the agent calls the existing `mem0-local` `search_memory` tool (already registered). We strengthen discoverability: `docs/design-and-specs/Installation.md` installs a user prompt file `recall.prompt.md` (`~\AppData\Roaming\Code\User\prompts\` — the VS Code user prompts folder) containing: *"Search the memory store (mem0-local search_memory) for: $ARGUMENTS; summarize results with their source sessions."* — and instruction text (AGENTS.md snippet) documenting trigger phrases.
- Trigger path (`trigger.py`): word-boundary, case-insensitive regex built from `on_demand_recall.phrases`; evaluated in the dispatcher **after** the first-prompt check and only when not already first prompt; on match → run the §12.1/§12.2 search with the full prompt as query and inject (same output contract).

---

## 13. Dedupe post-pass (knob `dedupe`, ADR-007)

Runs in `capture.py` step 8 after a successful flush, **only over the memories added by this flush**:

| Band | Action |
|---|---|
| 0 | none (built-ins only; duplicate-rate still reported by the harness) |
| 1–39 | guard only: injected-span stripping (§8.1) + echo rule in instructions (§5.8) — enabled at config load, nothing here |
| 40–79 | scan: for each new memory, `memory().search(text, filters={user_id}, limit=10)`; others with cosine ≥ `thr` where `thr = 0.97 − (dedupe−40)/39 × 0.07` (0.97→0.90) and `id != self` → `dup_marks` row (`dup_of` = older), excluded from recall ranking via registry join; **never delete** |
| 80–100 | + merge: for each marked pair, survivor = older record; `memory().update(survivor_id, merged_text)` where `merged_text = LLM-free union` (longer text wins; append " (consolidated <date>)" only if texts differ materially); union event ranges in registry; `memory().delete(loser_id)`; insert `tombstones(loser, reason='dedupe-merge', replaced_by=survivor)`; `thr` extends to `0.85` at 100; scan scope widens: filters drop the project restriction (user-wide) at ≥ 90 |

Duplicate-rate metric (all modes): after each flush, `dup_rate = marked_or_merged / added` written to `sync_log` and surfaced by `status`.

---

## 14. Conversation & memory MCP server (`conversation_mcp.py`)

> **2026-12-12 — superseded/extended.** This server becomes the canonical memory
> surface for every harness. It gains `memory_search` (server-side identity,
> `scope=global` default) and `memory_add`; `conversation_search`/`list` accept
> `machine` (default all machines); every result carries `resume_command`. See
> [UNIVERSAL-MEMORY-SPEC.md](./UNIVERSAL-MEMORY-SPEC.md) §4.5 and
> [UNIVERSAL-MEMORY-DESIGN.md](./UNIVERSAL-MEMORY-DESIGN.md) §7.

Registered in VS Code `mcp.json` as **`mem0-companion`** (alongside the untouched `mem0-local`). stdio MCP (mcp SDK ≥1.9,<2 — same pin as `mem0_mcp.py`). Identity: `user_id` defaults server-side to the machine user (config), never a model-chosen param (same rule as mem0-local).

| Tool | Input | Output |
|---|---|---|
| `conversation_search` | `query`, `project?`, `date_from?`, `date_to?`, `limit?` (default 10) | list of `{session_id, machine, origin, host, workspace, project, session_start, archive_path, matched_excerpt}` — searches the **registry + archive** (BM25 over a generated index of user/assistant message text per session — index file `<data>\archive-index.db`, FTS5, rebuilt incrementally in capture step 4b) |
| `conversation_open` | `session_id`, `machine?` | `{markdown_path, session_id, workspace, session_start, resume_command}` — renders the archive via `viewer.py`; `resume_command = "copilot --resume <id>"` (or `null` for Local-harness/imported sessions); **guaranteed** to return the markdown path (viewer is the guaranteed path, ADR-003) |
| `conversation_list` | `project?`, `origin?`, `date range?`, `limit?` | registry rows |
| `memory_sources` | `memory_id` | provenance block: session(s), event ranges, archive paths, sync state |

`viewer.py` renders: header (session id, workspace, dates, model), turn-index table, then per-turn user/assistant/tool blocks (reuse the proven rendering from `scratch/export_session.py` — tool args summarized, results bounded, reasoning hidden unless flag). Output: `<data>\renders\<sid>.md` (regenerated on demand).

---

## 15. Backfill driver (`backfill.py`)

CLI:
```text
python -m mem0_adapter backfill --source sessions      # this PC's 33 copilot-harness sessions
python -m mem0_adapter backfill --source chatsessions  # this PC's 144 local-harness sessions
python -m mem0_adapter backfill --source bundle --path D:\imports\company-pc-bundle
    [--limit N] [--dry-run] [--resume] [--machine LABEL] [--yes]
```
Algorithm (same for all sources):
1. Discover: enumerate `~\.copilot\session-state\*` (source sessions) / `workspaceStorage\*\chatSessions\*.jsonl` (chatsessions) / bundle manifest (see below).
2. Deduplicate discovery: composite key skip if already in registry (`--resume` semantics = default; `--dry-run` lists only).
3. Sort by `session_start` ascending (chronological — existing-memory retrieval in `add()` then sees history in order; ADR-011).
4. Per session: parse → **archive with `origin=backfill`** → normalize → `add()` with provenance (§11.2, `origin=backfill`) → registry rows; checkpoint after each session (`<data>\backfill-state.json`: processed keys, counts, failures); `--limit` for batching; failures recorded and skipped (never abort the run).
5. Report: sessions processed/skipped/failed, memories added, duplicate rate, wall time, LLM calls.

Import-bundle manifest (frozen contract, ADR-011) — a directory:
```text
<bundle>\manifest.json   {"machine_id","label","exported_at","source_pc","sessions":[
                           {"session_id","parser","relative_path","workspace_path?",
                            "session_start","checkpoint_files":[…]}]}
<bundle>\<relative_path>  transcript files (verbatim copies)
```
Company-PC export (phase 2) produces this via a small export script shipped in the design's follow-up notes; the driver consumes it unchanged.

---

## 16. Config schema & precedence (`config.py`)

- Defaults (SPEC §6) ← `config.json` ← env (`PLUGIN_OPTION_<NAME>`, `MEM0_CODE_*`, `MEM0_USER_ID`). Last write wins; unknown keys → warning at load, preserved (never dropped).
- Typed accessors with validation: `hook_coverage ∈ {full,medium,minimum}`; `dedupe ∈ [0,100]`; `warm_bridge` bool; paths normalized to absolute; `python_exe` default `<mem0_install>\.venv\Scripts\python.exe` (validated to exist at load, else warning + fallback to `sys.executable`).
- `machine_id`: from registry `machines` row; created on first use.
- Config is loaded by every entry point; a corrupt `config.json` → log + defaults (never crash a hook).

---

## 17. Install / uninstall

`scripts/install.ps1` (pair: `docs/design-and-specs/Installation.md` documents every variable — the target agent reads both):
```text
1. Params: -InstallRoot (default $PSScriptRoot\..), -DataDir, -Mem0Install, -HookCoverage,
           -WarmBridge, -RegisterTask (bridge), -WhatIf
2. Pre-flight: qdrant /healthz on 6333; LLM /v1/models on 3030; venv python imports
   mem0_local.get_memory() (construct a Memory; smoke add/search in a scratch scope
   user_id=install-check, then delete); hooks dir exists.
3. Vendor check: run scripts/sync_core.py --check (fail loudly on drift).
4. Write <DataDir>\config.json (from template + params).
5. Render hooks.json.template → ~\.copilot\hooks\mem0-adapter.json (absolute paths,
   quotes escaped; refuse to overwrite an existing different file without -Force).
6. Register MCP: add "mem0-companion" server to Code User mcp.json (idempotent JSON edit
   with backup mcp.json.mem0-companion.bak).
7. Optional: bridge scheduled task (logon trigger, RunLevel=Limited).
8. Smoke: run_conformance.py --group install (fake hook payloads, recall, capture
   round-trip into scratch scope, viewer, network-block audit). Exit code = gate.
9. Write <DataDir>\install-state.json (version, timestamp, params).
```
`uninstall.ps1` removes: the hooks file (only if it matches our marker comment), the MCP entry, the bridge task; **never** touches `<DataDir>` data (printed path + confirmation for optional `purge`).

---

## 18. Smoke / conformance / eval harness

- `scripts/run_conformance.py --group {install,smoke,eval,mini,fault,net,perf,dedupe}` — one command per gate; machine-readable JSON report at `<DataDir>\reports\<ts>.json` (mirrors upstream conformance shape).
- **Smoke** (SPEC §7 stage 1): fake payload matrix (both dialects × all wired events), recall injection, capture round-trip in a scratch scope (`user_id=smoke-test`, deleted after), reopen proof, idempotency, fault drills (Qdrant stopped via task, LLM endpoint refused), latency budgets.
- **Eval** (SPEC §7 stages 2–3): `tests/eval/questions/*.jsonl` — `{"id","question","expected_keywords":[..],"expected_session_id","project","scenario"}`; runner measures Recall@1/@5, session-ID accuracy, keyword hit-rate, latency; model comparison = `--model <name>` writing a temp `.env` override and re-running; reports compared side-by-side. Mini set (10–20 q) authored on live-captured + 33 sessions; full set (50 q) on the 177 backfilled corpus.
- **Fault drills** in `tests/fault/` use local port-blocking (bind an ephemeral port as a fake refused endpoint; stop the Qdrant task where permitted) — never external network.

---

## 19. Failure modes & degradation matrix

| Failure | Recall behavior | Capture behavior | User impact |
|---|---|---|---|
| Qdrant down | empty result in ≤ timeout; hook exits 0 | flush returns `error`; queued; retried ≤ 5; 7-day expiry | none in chat; memories delayed |
| LLM endpoint down | unaffected (search needs embeddings only) | extraction fails → queued as above | same |
| Transcript partially malformed | n/a | skipped lines counted; session `suspect` if >50% | diagnostic flag |
| Worker killed mid-flush | n/a | `.running` handoff stale after 300 s → recovered | none |
| VS Code loses session | memories still provenance-complete | archive serves viewer + `sessions import` restore | reopen still guaranteed |
| Bridge dead | cold fallback (config) or skip | n/a | slower first prompt |
| Config corrupt | defaults + warning | defaults + warning | none fatal |
| Upstream core refactor | `LocalSwapError` at import → conformance red | n/a | loud, by design (§5.9) |

---

## 20. Implementation order (TDD; each step = tests first, then code)

1. **Skeleton + config** (`config.py`, repo layout): TC-CFG-*.
2. **Vendoring** (`sync_core.py`, patch blocks, static audit): TC-VEN-*, TC-NET-01..02.
3. **Transcript parser + normalizer** (fixtures from real anonymized samples): TC-TRA-*, TC-PAR-*, TC-NRM-*.
4. **Archive + provenance registry**: TC-ARC-*, TC-PRV-*.
5. **Local swap (flush/search) + capture pipeline** (integration against a scratch Qdrant scope): TC-SWP-*, TC-CAP-*.
6. **Dispatcher + hooks template** (fake payloads): TC-DIS-*.
7. **Recall cold path + ranking + formatting**: TC-REC-*.
8. **Trigger phrases + conversation MCP + viewer**: TC-OND-*, TC-MCP-*, TC-VIW-*.
9. **Bridge**: TC-BRG-*.
10. **Dedupe post-pass**: TC-DDP-*.
11. **Backfill driver (both parsers)**: TC-BKF-*.
12. **Install/uninstall + conformance runner**: TC-INS-*.
13. **Fault drills + perf + eval harness + mini-eval**: TC-FLT-*, TC-PER-*, TC-EVL-*.
14. **Full backfill of 33 + 144 → author 50-question eval → run stage-3 gate.**

---

## 21. Risks & mitigations

| Risk | Mitigation |
|---|---|
| `events.jsonl` schema drift (preview format) | parser tolerant + `parser_version` + `suspect` status + conformance fixtures; sync/re-verify on VS Code upgrades |
| Hook dialect/behavior changes before GA | payload logging + smoke matrix re-run on every VS Code update; alias spellings both wired |
| Local extraction model quality (unmeasured) | eval harness + model comparison; instructions echo rule; dedupe knob |
| Embedder version drift vs collection | single shared venv (ADR-010); `sync_core` + smoke assert search parity |
| Recalled-context echo loop | deterministic span stripping + instructions rule + echo test (all modes) |
| Registry/Mem0 divergence | reconciliation job; registry authoritative; tombstones |
| No accidental cloud | static URL audit + runtime network-block round-trip + neutered telemetry (TC-NET-*) |
| Latency creep on first prompt | budgets in TC-PER-*; bridge as fallback upgrade |
