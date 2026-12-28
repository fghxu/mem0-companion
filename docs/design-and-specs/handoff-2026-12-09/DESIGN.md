# Mem0 Companion — Detailed Design (handoff edition)

| | |
|---|---|
| **Date stamp** | 2026-12-09 |
| **Supersedes** | `docs\DESIGN.md` (v1) for the next implementation round |
| **Companions** | [SPEC.md](./SPEC.md) (requirements + interview log) · [TEST-PLAN.md](./TEST-PLAN.md) (186 TDD cases) |
| **Goal** | A coding agent implements the adapter from this document **alone**, test-first, without asking questions. |

**How to use this document**

1. Read §0 (rules) and §1 (architecture). Then implement in the order of §20, writing the tests named in each step **before** the code (red → green).
2. Every symbol name, file path, config key, table name and JSON shape in this document is a contract. If a contract seems wrong, stop and record a `PROGRESS.md` note — do not silently invent a different one.
3. Facts marked **VERIFY** are unverified on this machine; the test named next to them is the verification.
4. `~` = `C:\Users\Frank`. `<data>` = `~\.mem0\vscode-copilot-plugin` (configurable). "The stack" = `C:\git\ad-hoc\mem0-install`.

---

## 0. Non-negotiable implementation rules

| # | Rule | Why |
|---|---|---|
| N1 | Upstream files are **never** edited. `adapter\core\*` is generated; regenerate with `scripts\sync_core.py`. | Merge-safety (SPEC Q1) |
| N2 | No non-loopback URL in `adapter\**\*.py`; no cloud SDK call; telemetry returns `False`. | SPEC R-NET-01..03 |
| N3 | Hooks never raise and always exit 0. All failures are logged, never propagated to the chat. | A broken hook must not break the host |
| N4 | Capture events are enqueue-only (≤ 100 ms). No LLM, no embeddings, no parsing in the hook. | Host latency |
| N5 | **Exactly one hook key per event**, camelCase (SPEC Q13 / R-HST-01). Never render both spellings. | Double firing |
| N6 | On Windows the hook command uses `pythonw.exe`; elsewhere unchanged (SPEC Q14 / R-PYW-01). | Console windows |
| N7 | Nothing may write to a `None` stdio stream (R-PYW-04). | pythonw has no console |
| N8 | All file I/O uses `encoding="utf-8"`; all paths come from config/`pathlib`; no hardcoded user paths in product code. | Portability, TC-XPL |
| N9 | Tests never touch the real vector store or the real LLM without an explicit marker; scratch scopes are deleted. | Test hygiene |
| N10 | Every new module starts at < 400 lines; hooks/worker imports stay lazy so the fast paths stay fast. | Context + latency |

---

## 1. Architecture (high level)

```text
┌─────────────────────── HOST: one Copilot harness ───────────────────────┐
│  VS Code (Copilot session target)        Copilot CLI (copilot.exe)      │
└───────────────┬───────────────────────────────────┬────────────────────┘
                │ reads  ~\.copilot\hooks\*.json     │
                ▼                                   ▼
   ~\.copilot\hooks\mem0-adapter.json   ← rendered by the installer (ONE key per event)
                │
                │  "…\pythonw.exe"  (Windows)  |  "…/python3"  (POSIX)
                ▼
        adapter\hooks\dispatcher.py  <action> [--reason R]      (stdin = hook payload)
                │
   ┌────────────┴─────────────┐                     ┌──────────────────────────────┐
   │ RECALL actions           │                     │ CAPTURE actions              │
   │ session-start            │                     │ stop · flush · post-tool-use │
   │ user-prompt              │                     │ subagent-* · session-end      │
   └────────────┬─────────────┘                     └──────────────┬───────────────┘
                │                                                  │
   fast checks (ms, no heavy imports):                 write handoff JSON, exit ≤100 ms
   · first prompt of session? ≥ 20 chars?                          │
   · trigger phrase match?                                         ▼
                │                                     <data>\pending\<digest>-<rand>.json
                ▼                                                  │
   ┌────────────┴───────────────┐                        DETACHED worker (no console)
   │ warm_bridge = false        │                        adapter\core\flush_worker.py
   │ COLD: fastembed + Qdrant   │                                    │
   │ REST hybrid, never mem0    │                        local_swap.local_flush_session
   ├────────────────────────────┤                                    │
   │ warm_bridge = true         │                    ┌───────────────┴──────────────────┐
   │ BRIDGE 127.0.0.1:8791      │                    │ 1 resolve transcript (3 locations)│
   └────────────┬───────────────┘                    │ 2 parse since cursor (tolerant)   │
                │                                    │ 3 archive append + checkpoints     │
                ▼                                    │ 4 normalize → mem0 messages        │
     stdout JSON (only if sys.stdout                    5 memory().add(..., metadata=…)    │
     is not None):                                      6 registry links + cursor advance  │
     {"additionalContext": "…"}                          7 dedupe post-pass (knob)         │
                                                     └───────────────┬──────────────────┘
                                                                     ▼
                                          <data>\  config.json · provenance.db
                                                   archive\<machine>\<sid>\{events.jsonl,meta.json,checkpoints\}
                                                   evidence.sqlite3 · pending\ · logs\ · reports\
```

Agent-facing surfaces that do not depend on hooks:

```text
VS Code mcp.json ─┬─► mem0-local      (pre-existing add/search/list/update/delete — untouched)
                  └─► mem0-companion  (NEW: conversation_search / conversation_open /
                                        conversation_list / memory_sources)
CLI ──► python -m mem0_adapter status [--paths]     diagnostics + log inventory
        python -m mem0_adapter open <session_id>    viewer / resume hint
        python -m mem0_adapter backfill …           batch driver
        python -m mem0_adapter install …            render/write helpers used by install.ps1
```

Only one process may leave the machine, and only for extraction (NEW 2026-12-09, §22):

```text
flush worker ──► memory().add(...)  ──► mem0 llm provider chosen from llm.base_url (auto)
      ├── OpenAI-compatible base   → POST {base}/chat/completions        Bearer        ← :3030 today, company gateway
      ├── base ends /anthropic     → POST {base}/v1/messages             x-api-key     ← company Bedrock
      └── provider=aws_bedrock     → boto3 bedrock-runtime InvokeModel   SigV4         ← corporate profiles
   embeddings / recall / archive: ALWAYS local, never part of this path
```

**Design principles**

1. Upstream enters only through `scripts\sync_core.py` (vendor + patch + static audit) from the fork.
2. Reuse the vendored machinery (evidence store, handoff recovery, redaction, idle/periodic flush, scoping helpers); write new code only where the host differs.
3. Hooks are thin: recall is time-boxed, capture is enqueue-and-return.
4. Anything that can fail in a hook is wrapped: log, exit 0.

---

## 2. Repository layout

```text
C:\git\mem0-companion\
├── docs\
│   ├── SPEC.md, DESIGN.md, TEST-PLAN.md, Installation.md, Installation-Findings.md,
│   │   User-Manual.md, KICKOFF.md            # v1 (kept for history)
│   └── handoff-2026-12-09\                   # THIS handoff (authoritative)
│       ├── SPEC.md ├── DESIGN.md └── TEST-PLAN.md
├── adapter\
│   ├── hooks\
│   │   ├── hooks.json.template               # documentation of the rendered shape
│   │   └── dispatcher.py                     # single entry point (thin)
│   ├── core\                                 # GENERATED by sync_core.py — never hand-edit
│   │   ├── memory_core.py  (+ LOCAL-SWAP patch block)
│   │   ├── hook_runner.py  flush_worker.py  mcp_server.py  memory_cli.py
│   │   ├── telemetry.py    (+ hard-disable block)
│   │   └── _harness_id.py
│   └── mem0_adapter\
│       ├── __init__.py        config.py         local_swap.py
│       ├── transcript.py      normalizer.py     capture.py
│       ├── archive.py         provenance.py     recall.py
│       ├── bridge.py          trigger.py        viewer.py
│       ├── conversation_mcp.py backfill.py      eval.py
│       ├── install.py         archive_index.py  status.py
│       ├── llm_provider.py                    # NEW: extraction LLM selection (local ⇄ Bedrock)
│       ├── parsers\__init__.py  parsers\copilot_events.py  parsers\local_chatsessions.py
│       └── platforms.py                       # NEW: interpreter selection + OS helpers
├── scripts\
│   ├── sync_core.py  install.ps1  uninstall.ps1  run_conformance.py
└── tests\
    ├── unit\ integration\ fault\ perf\ smoke\ eval\ fixtures\
```

**Import mechanics (must not change).** Every entry point inserts `adapter\` and `adapter\core\` on `sys.path` before importing anything from `core`. `memory_core.py`'s appended patch block imports `mem0_adapter.local_swap` and rebinds the cloud transport **before** `hook_runner`/`flush_worker`/`mcp_server` can bind those names, so the patch applies in every process including the detached worker. Therefore `local_swap.apply()` must be import-safe: no connections, no network, lazy singletons only.

---

## 3. Component contracts

| Module | Contract (signature is binding) | Tests |
|---|---|---|
| `hooks\dispatcher.py` | `dispatcher.py <action> [--reason R]`; stdin = hook JSON; ≤ 100 ms for capture actions; never raises; exits 0. | TC-DIS, TC-HST |
| `mem0_adapter\platforms.py` | `hook_python(python_exe, *, mode="auto", platform=None) -> str`; `python_has_gui_subsystem(path) -> bool` | TC-PYW, TC-XPL |
| `install.py` | `render_hooks(python_exe, dispatcher_path, coverage, *, hook_python_mode) -> dict`; `write_hooks_file(target, obj, force=False)`; `register_mcp/unregister_mcp`; `pre_flight`; `self_test_hook(...)`; `write_config`; `uninstall`; CLI subcommands | TC-INS, TC-HST, TC-PYW |
| `sync_core.py` | `--upstream PATH`, `--check`, `--audit`; vendor → neutralise URLs → patch → static audit | TC-VEN, TC-NET |
| `local_swap.py` | `apply(ns)`; `local_flush_session(store, hook_input, reason)`; `local_search_memories(...)`; `_local_api_key`; `_local_doctor`; `_local_forget_repo` | TC-SWP |
| `transcript.py` | `resolve(session_id, payload, cfg) -> TranscriptRef`; `read_events(path, start_offset) -> (events, new_offset, stats)` | TC-TRA |
| `parsers\copilot_events.py` | `parse(session_dir, start_offset) -> ParsedSession` (id `copilot-events`, v1) | TC-PAR |
| `parsers\local_chatsessions.py` | `parse(path) -> ParsedSession` (id `local-chatsessions`, v1) | TC-PAR |
| `normalizer.py` | `to_messages(events, cfg) -> list[{role, content}]` | TC-NRM |
| `capture.py` | `capture_session(session_id, reason, cfg, repo, store) -> dict` (idempotent) | TC-CAP |
| `archive.py` | `append(ref, events)`; `snapshot_meta`; `copy_checkpoint`; `finalize` | TC-ARC |
| `provenance.py` | DDL §11.1; `open(cfg)`; session/memory upserts; queries; tombstones | TC-PRV |
| `recall.py` | `search_and_format(query, ctx, cfg, timeout) -> (context_str, meta)`; `Searcher` | TC-REC |
| `bridge.py` | `GET /health`, `POST /search`; single instance; idle shutdown | TC-BRG |
| `trigger.py` | `matches(prompt, cfg) -> bool` (word-boundary regex) | TC-OND |
| `viewer.py` | `render(session_id, origin) -> Path` (Markdown) | TC-VIW |
| `conversation_mcp.py` | 4 stdio MCP tools §14 | TC-MCP |
| `backfill.py` | CLI §15; resumable, chronological, idempotent | TC-BKF |
| `config.py` | §16 precedence, typed accessors, validation, defaults | TC-CFG || `llm_provider.py` | §22: `build_mem0_config(base, cfg)`, `validate_egress(cfg)`, `resolve_key(cfg)`, `redact_before_egress(batch, cfg)`, `doctor(cfg)` | TC-LLM |
---

## 4. Vendoring & patch pipeline

```text
C:\git\github\mem0-oss\integrations\agent-plugin-core\python\*.py      (fork fghxu/mem0, main)
      │ 1 copy *.py           → adapter\core\
      │ 2 write _harness_id.py (HARNESS_ID="vscode-copilot")
      │ 3 neutralise URLs     (explicit table: DEFAULT_API_URL, POSTHOG_* → 127.0.0.1:1)
      │ 4 append LOCAL-SWAP block to memory_core.py
      │ 5 append DISABLE block to telemetry.py
      │ 6 static audit (non-loopback URL ⇒ fail)
      ▼
adapter\core\   (generated; `--check` re-runs into a temp dir and diffs ⇒ CI drift gate)
```

**`_harness_id.py` (generated):**

```python
HARNESS_ID = "vscode-copilot"
SOURCE_TAG = "VSCODE_COPILOT_PLUGIN"
PLATFORM_SOURCE = "MEM0_PLUGIN"   # unused after patch; kept for import compatibility
PLATFORM_APPLICATION = ""
```

**Appended to `memory_core.py` (exact text):**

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

**Appended to `telemetry.py`:**

```python

# --- BEGIN LOCAL PATCH (mem0-companion): telemetry hard-disabled — no-cloud constraint ---
def is_enabled() -> bool:  # noqa: F811
    return False
POSTHOG_API_KEY = ""
POSTHOG_CAPTURE_URL = "http://127.0.0.1:1/"
POSTHOG_BATCH_URL = "http://127.0.0.1:1/"
# --- END LOCAL PATCH ---
```

**Static audit** (`sync_core.py` step 6, also TC-NET-01): scan every `*.py` under `adapter\`; every `https?://…` literal must have host ∈ {`127.0.0.1`, `localhost`}; assert `api.mem0.ai` does not appear outside comments. Neutralisation is a **table** (`URL_NEUTRALIZATIONS`), so an upstream change to those three literals fails loudly instead of silently passing.

---

## 5. Local swap layer (`local_swap.py`)

### 5.1 Binding

```python
def apply(ns: dict) -> None:       # idempotent; raises LocalSwapError on drift
    ns["api_key"] = _local_api_key
    ns["flush_session"] = local_flush_session
    ns["search_memories"] = local_search_memories
    ns["_doctor_mem0_authentication"] = _local_doctor
    ns["forget_remote_repo"] = _local_forget_repo
```

`apply()` asserts every upstream symbol exists (TC-SWP-07). A missing symbol raises `LocalSwapError` at first import — loud, never a silent no-op.

### 5.2 `_local_api_key() -> str`

Returns `"local-stack"`. Purpose: satisfy upstream `if not key: return "local-only"` gates. A real `MEM0_API_KEY` in the environment is a **misconfiguration** → warn + still return the sentinel (TC-SWP-05).

### 5.3 `local_flush_session(store, hook_input, reason) -> dict`

```python
def local_flush_session(store, hook_input, reason):
    session_id = _session_id(hook_input)
    if session_id == "unknown-session":
        return {"status": "error", "reason": "no-session-id"}
    repo = store.repo_for_session(session_id, hook_input.get("cwd"))
    prepared = store.prepare_flush(repo, session_id, reason)
    if prepared is None:
        return {"status": "nothing-to-flush"}
    packet_id, _events = prepared
    cfg = config.load()
    result = capture.capture_session(session_id, reason=f"flush:{reason}", cfg=cfg,
                                    repo=repo, store=store)
    store.update_flush(packet_id, status=result["status"], semantic_event_id="",
                       error=result.get("reason", ""))
    store.operation(repo, session_id, "flush", result.get("duration_ms", 0.0),
                    result["status"].startswith("semantic") or result["status"] == "nothing-to-flush",
                    item_count=result.get("memory_count", 0))
    return result
```

`capture_session` returns exactly one of:

```python
{"status": "semantic-succeeded", "memory_count": n, "memory_ids": [...],
 "archived_bytes": b, "duration_ms": ms}
{"status": "nothing-to-flush"}
{"status": "error", "reason": "missing-transcript" | "llm-unavailable" | "qdrant-unavailable" | ...}
```

Rules: idempotent via the registry cursor; failures return `error` and rely on the vendored retry machinery (`MAX_FLUSH_ATTEMPTS=5`, stale `.running` after 300 s, 7-day expiry); `semantic_event_id` stays `""` (OSS `add()` is synchronous, there is no event to wait for).

### 5.4 `local_search_memories(...)`

Keep the upstream signature and bookkeeping; body:

```python
cfg = config.load()
filters = {"user_id": cfg.user_id}                       # never model-chosen
if run_id: filters["run_id"] = run_id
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
    return MemorySearchResult(False, 0, 0, [])          # degrade, logged
ranked = _rank(results["results"], current_project=repo.project_id, cfg=cfg)[:limit]
```

`memory()` = lazy singleton around `mem0_local.get_memory()` (root from config; connection errors never raised at import).

### 5.5 Ranking

`final = 0.65·vector + 0.25·recency + 0.10·project`

- `vector` = Qdrant cosine score normalised to [0,1].
- `recency = exp(-age_days / 365)`, age from `metadata.session_start` (fallback `created_at`).
- `project = 1.0` if `metadata.project_id == current_project` else `0.0`.
- Drop memories already injected in this session (evidence store), then fill from the remainder.

### 5.6 Doctor / forget

`_local_doctor(...) -> {"status": "ok", "mode": "local", "qdrant": bool, "llm": bool, "store": path}`.
`_local_forget_repo(...)` deletes via metadata filter **and always leaves a tombstone**.

### 5.7 Extraction instructions (merged, echo rule)

```python
INSTRUCTIONS = PROJECT_MEMORY_INSTRUCTIONS + "\n\n" + PERSONAL_MEMORY_INSTRUCTIONS + """

Echo rule: some messages restate facts that were injected as recalled context
(marked with a "Mem0 recalled memories" header or [mem0-recall] tags). Do NOT
extract those restatements as new memories. Only extract new information
established in this conversation.
"""
```

---

## 6. Hook wiring (the 2026-12-09 delta lives here)

### 6.1 Render algorithm (`install.render_hooks`)

```python
# coverage -> list of (canonical_camel_key, dispatcher_action, timeout_seconds)
COVERAGE_EVENTS = {
    "minimum": [("sessionStart", "session-start", 6),
                ("agentStop", "stop", 3)],
    "medium":  [("sessionStart", "session-start", 6),
                ("userPromptSubmitted", "user-prompt", 6),
                ("agentStop", "stop", 3),
                ("preCompact", "flush --reason pre-compact", 3)],
    "full":    [("sessionStart", "session-start", 6),
                ("userPromptSubmitted", "user-prompt", 6),
                ("postToolUse", "post-tool-use", 3),
                ("subagentStart", "subagent-start", 3),
                ("subagentStop", "subagent-stop", 3),
                ("agentStop", "stop", 3),
                ("preCompact", "flush --reason pre-compact", 3),
                ("sessionEnd", "session-end", 3)],
}

LEGACY_SPELLINGS = {"sessionStart": "SessionStart", "userPromptSubmitted": "UserPromptSubmit",
                    "agentStop": "Stop", "preCompact": "PreCompact", "postToolUse": "PostToolUse",
                    "subagentStart": "SubagentStart", "subagentStop": "SubagentStop",
                    "sessionEnd": "SessionEnd"}          # documentation only — NEVER rendered

def render_hooks(python_exe, dispatcher_path, coverage="medium", *, hook_python_mode="auto"):
    events = COVERAGE_EVENTS[coverage]                   # KeyError -> ValueError
    hook_py = hook_python(python_exe, mode=hook_python_mode)
    hooks = {}
    for key, action, timeout in events:
        cmd = f'{hook_py} "{dispatcher_path}" {action}'
        hooks[key] = [{"hooks": [{"type": "command", "command": cmd, "timeout": timeout}]}]
    return {MARKER_KEY: MARKER, "version": 1, "hooks": hooks}
```

**Invariants** (assert them in code, not just tests): `len(hooks) == len(events)`; `set(hooks) & set(LEGACY_SPELLINGS.values()) == set()`; every command starts with the resolved interpreter and contains the quoted absolute dispatcher path.

### 6.2 Coverage table

| coverage | keys rendered | spawns on a typical turn |
|---|---|---|
| `minimum` | `sessionStart`, `agentStop` | 0 (2 per session) |
| `medium` *(default)* | + `userPromptSubmitted`, `preCompact` | 1 |
| `full` | + `postToolUse`, `subagentStart`, `subagentStop`, `sessionEnd` | 1 + 1 per tool call |

`hook_coverage` is read **only at render time** (SPEC Q15, default A). `status` warns when `<data>\config.json`'s value disagrees with the live hooks file.

### 6.3 Interpreter selection (`platforms.hook_python`) — NEW

```python
def hook_python(python_exe: str, *, mode: str = "auto", platform: str | None = None) -> str:
    """mode: auto | python | pythonw   (config.hook_python)"""
    plat = sys.platform if platform is None else platform
    if mode == "python":
        return python_exe
    if plat != "win32":
        return python_exe                     # POSIX: unchanged, always
    base = os.path.basename(python_exe)
    if base.lower() not in ("python.exe", "pythonw.exe"):
        return python_exe                     # launcher (py, uv run) — do not guess
    candidate = os.path.join(os.path.dirname(python_exe),
                             base[:-len("python.exe")] + "pythonw.exe" if base.lower() == "python.exe" else base)
    if mode == "pythonw":
        return candidate                      # explicit: caller accepts the risk
    return candidate if os.path.isfile(candidate) else python_exe   # auto + existence check
```

Rules: `auto` = pythonw **iff** the sibling file exists; otherwise keep `python.exe` and log a warning (R-PYW-02). The resolved value is stored in `<data>\install-state.json` as `hook_python_resolved` and printed by the installer so a support engineer can see it without guessing. Case is preserved (`Python.EXE` → `pythonw.EXE`).

### 6.4 stdio safety under `pythonw` — NEW

`pythonw.exe` never allocates a console. If the parent supplies no handles, Python sets `sys.stdin`, `sys.stdout`, `sys.stderr` to `None`.

| Rule | Implementation |
|---|---|
| Never write to a possibly-`None` stream | `if sys.stdout is not None: print(...)` in the dispatcher; `if sys.stderr is not None:` in every `_log()` helper (`local_swap`, `capture`, `install`, `status`) |
| Never read stdin without a guard | `raw = sys.stdin.read() if sys.stdin is not None else ""`; empty payload ⇒ route as `unknown` and exit 0 |
| All diagnostics go to files | `logs\hooks.jsonl`, `logs\plugin-errors.log`, `flush-worker.log` — never stdout |
| stdout carries **exactly one** JSON object | recall output only; nothing else may print |
| `None` stdout ⇒ log `no-stdout` once | the hook output is dropped deliberately, capture still runs |

The flush worker inherits `sys.executable` (so it becomes `pythonw` too). That is safe **because** its stdout/stderr are redirected to `<data>\flush-worker.log` by `hook_runner._launch_handoff` (`stdout=log_handle, stderr=log_handle`, `DETACHED_PROCESS`). Do not change that spawn.

### 6.5 `dispatcher.py` — routing

```text
stdin JSON ──► sniff dialect (6.6) ──► action from argv (authoritative) ──► route
  session-start   → core session-start bookkeeping (no search)
  user-prompt     → first_prompt_memory_output (once per session, ≥ min_query_chars)
                    ELSE trigger.matches(prompt) → search + inject
                    ELSE nothing (exit fast, no heavy imports)
  stop            → record last assistant message + enqueue handoff (reason "stop")
  flush           → enqueue handoff with --reason
  post-tool-use / subagent-* / session-end → record evidence only (no search, no parse)
Wrap: every branch inside try/except → log_failure() → exit 0.
```

Recall output (printed only when `sys.stdout is not None`):

```json
{"additionalContext": "Mem0 recalled memories from earlier work:\n• <fact>\n  [session 2ad09bbf · 2026-12-03 · project pretoolhook]\n• <fact 2>\n  [session 9c11e7a0 · 2026-12-05 · project mem0-companion]\nReopen a source chat: copilot --resume 2ad09bbf-…"}
```

Hard budget: `max_context_chars` (default 4000). Every memory line shows the short session id; the footer shows **one** full id (highest ranked). No results ⇒ print nothing.

### 6.6 Dialect sniffing (kept, even though only one spelling is registered)

`hook_event_name` + snake_case fields (`tool_use_id`, `stop_hook_active`) ⇒ Local dialect; camelCase ⇒ Copilot dialect. Both normalise to the same internal actions. Rationale: pasted fixtures, older payloads, and a future Local-harness renderer must not crash the dispatcher (R-HST-04). Unknown fields are preserved, never dropped.

### 6.7 Latency contract

| Path | Budget | Implementation constraint |
|---|---|---|
| capture (`stop`/`flush`/post-tool) | ≤ 100 ms | no parsing, no embeddings; write handoff + return |
| `user-prompt`, not first, no trigger | ≤ 150 ms | no fastembed import; first-prompt flag + regex only |
| first-prompt cold recall | ≤ 1.5 s | fastembed + one Qdrant REST call |
| first-prompt bridge recall | ≤ 500 ms | HTTP to the warm daemon |
| installer self-test | ≤ 10 s per interpreter | one subprocess round-trip |

### 6.8 Installer self-test through the selected interpreter — NEW (R-PYW-05)

```python
def self_test_hook(hook_python_exe: str, dispatcher: Path, timeout=10) -> dict:
    payload = {"hook_event_name": "SessionStart", "session_id": "install-self-test",
               "cwd": os.getcwd(), "prompt": ""}
    proc = subprocess.run([hook_python_exe, str(dispatcher), "session-start"],
                          input=json.dumps(payload).encode("utf-8"),
                          capture_output=True, timeout=timeout)
    out = proc.stdout.decode("utf-8", "replace").strip()
    ok = proc.returncode == 0 and (out == "" or _parses_as_json_object(out))
    return {"ok": ok, "exit": proc.returncode, "stdout": out[:400],
            "stderr": proc.stderr.decode("utf-8", "replace")[:400]}
```

`capture_output=True` gives the child real pipes, which is exactly what the harness does — this is what proves stdin/stdout survive `pythonw`. The installer **aborts** when `ok` is false and prints the captured stderr (otherwise a `pythonw` startup error would be invisible forever).

---

## 7. Transcript resolution & parsing

### 7.1 Resolution order (`transcript.resolve`) — NEW

```python
@dataclass
class TranscriptRef:
    path: Path
    kind: str        # session-state | copilot-chat-transcript | payload | custom
    session_id: str
```

1. `~\.copilot\session-state\<sid>\events.jsonl` if it exists.
2. The hook payload's `transcript_path` (or `transcriptPath`) if present and readable → `kind="payload"`.
3. `<VS Code User>\workspaceStorage\*\GitHub.copilot-chat\transcripts\<sid>.jsonl`, newest mtime wins → `kind="copilot-chat-transcript"`. (Verified shape: session `e489282e` on 2026-12-09.)
4. Each glob in `config.transcript_search_roots` (`<sid>` substituted / `*` allowed) → `kind="custom"`.

None found ⇒ return `None`; `capture_session` sets registry `status='missing-transcript'` and returns `{"status": "error", "reason": "missing-transcript"}` (bounded retries; never fatal).

### 7.2 `parsers/copilot_events.py` (`copilot-events` v1)

```python
def parse(session_dir: Path, start_offset: int) -> ParsedSession
@dataclass
class ParsedSession:
    session_id: str; workspace_path: str | None; selected_model: str | None
    session_start: str | None; producer: str | None; host: str     # vscode|copilot-cli|unknown
    events: list[dict]; new_offset: int; stats: ParseStats
```

Rules: read from `start_offset`; only complete lines (a trailing partial line defers the offset to the last `\n`); `session.start` supplies ids (`sessionId`, `context.cwd`, `selectedModel`, `startTime`, `producer`); malformed lines are counted and skipped; > 50 % skipped ⇒ `status='suspect'`; consumed event types: `user.message`, `assistant.message`, `tool.execution_start`, `tool.execution_complete`, `session.task_complete`, `session.compaction_complete`, `subagent.started/completed`.

### 7.3 `parsers/local_chatsessions.py` (`local-chatsessions` v1 — backfill only)

Session id = filename stem; workspace from `<hash>\workspace.json`; `session_id` provenance = `null` (exempt); tolerant reader accepting both `records: list` and per-line objects; fixture-based test ships before the live sample check.

### 7.4 Registry

`PARSERS = {"copilot-events": copilot_events, "local-chatsessions": local_chatsessions}`; `get_parser(name)` raises on unknown. Every registry row stores `parser` + `parser_version`. Adding a format = new module + row, no pipeline change.

---

## 8. Normalization → mem0 messages

```python
def to_messages(events, cfg) -> list[dict]:
    # user.message              -> {"role": "user", "content": content}
    # assistant.message         -> {"role": "assistant", "content": content + tool-request lines}
    # tool start+complete pair  -> rendered INTO the owning assistant message when toolCallId
    #                              matches; else a standalone assistant message:
    #   "[tool <name>] args: <≤2000c> -> <success|error> result: <≤2500c>"
    # session.task_complete     -> {"role": "assistant", "content": "Turn summary: <summary>"}
    # injected spans            -> replaced by "[mem0-recall elided]" when exclude.injected_spans
```

Bounds: `MAX_COMMAND_CHARS=2000`, `MAX_RESULT_CHARS=2500`, per-flush `MAX_EPISODE_CHARS=12000`, chunking at turn boundaries keeping each `add()` under `MAX_EXTRACTION_INPUT_TOKENS=24000` (est. chars/4). Never truncate user/assistant message text; only tool bodies.

**Injected-span stripping.** The dispatcher records each injected string per session (evidence store setting `last_injected_context`). The normalizer removes any line matching an injected line (≥ 30 chars, whitespace-normalised) and substitutes `[mem0-recall elided]`. Deterministic — no LLM judgement.

---

## 9. Capture pipeline (`capture.capture_session`)

```text
1 registry = provenance.open(cfg)
2 row = registry.get_session(machine=cfg.machine_id, session_id)      # composite key
  if absent: create from parser session.start (origin="live", cursor=0)
3 ref = transcript.resolve(session_id, hook_input, cfg)
  if ref is None: registry.set_status("missing-transcript"); return error
  parsed = parsers.get_parser(row.parser).parse(ref.path.parent if ref.kind=="session-state" else ref.path, row.cursor)
  if parsed.new_offset == row.cursor and no new checkpoint: return nothing-to-flush
4 archive.append(ref, parsed)          # byte copy [cursor,new_offset), update meta + content hash
  archive.copy_checkpoint(...) on session.compaction_complete
  archive_index.update(row, parsed)    # FTS5 incremental (step 4b)
5 messages = normalizer.to_messages(parsed.events, cfg)
  if not messages: advance cursor; return nothing-to-flush
6 for batch in chunk(messages):
      res = memory().add(batch, user_id=cfg.user_id, run_id=session_id,
                         metadata={...§11.2, "event_range": [s, e]}, prompt=INSTRUCTIONS)
      for item in res["results"] where item["event"] == "ADD":
          registry.link_memory(item["id"], row, event_range, text_hash)
7 registry.advance_cursor(machine, session_id, parsed.new_offset, stats)
8 if cfg.dedupe >= 40: dedupe.post_pass(new_ids, cfg)
9 return {"status": "semantic-succeeded", "memory_count": n, "memory_ids": [...],
          "archived_bytes": b, "duration_ms": ms}
```

`add()` batches are strictly sequential in the worker (endpoint cap 4). `machine_id` is created once and stored in the `machines` table (overridable for imports).

**Provider independence (NEW §22):** step 6 is the only place an LLM is involved, and it goes through `memory()`, which honours `llm.provider`/`llm.base_url`. Capture code never learns which provider is active; when the endpoint fails, failures surface as `llm-*` reasons (§22.9) and step 7 (cursor advance) is skipped, so the same bytes are retried later.

---

## 10. Archive

```text
<data>\archive\<machine-id>\<session_id>\
    events.jsonl                # appended byte-identical prefix of the live transcript
    meta.json                   # session_id, machine, origin, parser, parser_version,
                                # workspace_path, project_id, session_start, content_hash,
                                # cursor, bytes, finalized, gz, updated_at
    checkpoints\cp-<n>.json     # copied compaction checkpoint files
```

`append` opens the source read-only and copies `[cursor, new_offset)`; the sha256 state is persisted incrementally in `meta.json`. `finalize` (on `session.shutdown` or backfill import) optionally gzips and sets `finalized`. Retention default = forever. The archive feeds the **viewer**; CLI import needs a converter (V7), so it is not a dependency.

---

## 11. Provenance registry (`provenance.db`, SQLite WAL)

### 11.1 DDL

```sql
CREATE TABLE machines(id TEXT PRIMARY KEY, label TEXT, first_seen TEXT NOT NULL);

CREATE TABLE sessions(
  machine_id TEXT NOT NULL, session_id TEXT NOT NULL,          -- composite PK (phase-2 safe)
  origin TEXT NOT NULL CHECK(origin IN ('live','backfill')),
  source_agent TEXT NOT NULL,                                  -- copilot-harness | local-harness | import
  host TEXT, status TEXT NOT NULL DEFAULT 'ok',                -- ok|suspect|partial|corrupt|missing-transcript
  parser TEXT NOT NULL, parser_version TEXT NOT NULL,
  transcript_path TEXT, transcript_kind TEXT, archive_path TEXT,
  workspace_path TEXT, project_id TEXT, repo_root TEXT, git_remote TEXT, branch TEXT,
  session_start TEXT, session_end TEXT,
  content_hash TEXT, cursor INTEGER NOT NULL DEFAULT 0, bytes INTEGER DEFAULT 0,
  event_count INTEGER DEFAULT 0, lines_skipped INTEGER DEFAULT 0,
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
  PRIMARY KEY (machine_id, session_id));

CREATE TABLE memories(
  memory_id TEXT PRIMARY KEY, machine_id TEXT NOT NULL, session_id TEXT NOT NULL,
  event_range_start INTEGER, event_range_end INTEGER, text_hash TEXT,
  sync_state TEXT NOT NULL DEFAULT 'synced',                   -- synced|pending|failed|tombstoned
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
  FOREIGN KEY (machine_id, session_id) REFERENCES sessions(machine_id, session_id));

CREATE TABLE dup_marks(memory_id TEXT PRIMARY KEY, dup_of TEXT NOT NULL,
                       similarity REAL, marked_at TEXT NOT NULL);

CREATE TABLE tombstones(memory_id TEXT PRIMARY KEY, reason TEXT NOT NULL, replaced_by TEXT,
                        provenance_json TEXT, deleted_at TEXT NOT NULL);

CREATE TABLE sync_log(id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL,
                      kind TEXT NOT NULL, detail TEXT);
```

### 11.2 Metadata written to Mem0 (per record)

```python
{"source_agent": "copilot-harness", "host": "vscode" | "copilot-cli" | "unknown",
 "session_id": <uuid or None>, "workspace_path": ..., "project_id": ..., "repo_root": ...,
 "git_remote": ..., "branch": ..., "git_sha": ..., "session_start": <ISO>,
 "origin": "live" | "backfill", "machine": <machine-id>, "capture_version": "1.0.0",
 "parser_version": "1", "event_range": [start, end], "dirs": ["", "sub/dir"]}
```

`run_id` is passed as an API **param** (identity keys are stripped from metadata).

### 11.3 Queries

`memories_for_session(machine, sid)`, `session_for_memory(memory_id)`, `pending_sync()`, `duplicate_rate()`, `reconcile()` (registry authoritative: a memory missing from the store ⇒ `sync_state='failed'`).

---

## 12. Recall paths

### 12.1 Cold (`warm_bridge=false`)

Minimal imports only: `fastembed` (dense + BM25), `urllib.request` (Qdrant REST), `sqlite3`. Never import `mem0`.

```text
embed(query) → hybrid search (dense + sparse prefetch, filters user_id [+ project metadata])
→ drop score < 0.1 → rank (§5.5) → one best hit per session
→ top_k → format (§6.5) → mark injected in the evidence store
```

**VERIFY (TC-REC-01):** the hybrid query payload must match what `memory().search()` produces — assert ≥ 0.99 top-5 overlap on a fixture corpus.

### 12.2 Warm bridge (`warm_bridge=true`)

stdlib `http.server` on `127.0.0.1:bridge_port`; `GET /health` → `{"ok": true, "uptime_s": …}`; `POST /search` `{"query","project_id"?,"top_k"?}` → same shape as 12.1. Holds one warm `Searcher`. Single-instance lock `<data>\bridge.lock` (O_CREAT|O_EXCL, stale after 60 s); lazy spawn detached by the dispatcher when `/health` fails; idle shutdown after `bridge_idle_minutes`; logs to `logs\bridge.log`; on failure fall back to cold when `bridge_fallback` (default true).

### 12.3 On-demand

- Trigger phrases (`trigger.matches`): word-boundary, case-insensitive regex from `on_demand_recall.phrases`, evaluated **after** the first-prompt check; on match run the same search with the full prompt and inject.
- MCP path: the agent calls the existing `mem0-local` `search_memory`; the installer drops `recall.prompt.md` into `%APPDATA%\Code\User\prompts\` and an AGENTS.md snippet documenting the phrases.

---

## 13. Dedupe post-pass (knob `dedupe`)

Runs only over memories added by this flush.

| Band | Action |
|---|---|
| 0 | built-ins only; duplicate rate still reported |
| 1–39 | guards only (span stripping §8 + echo rule §5.7) — enabled at config load |
| 40–79 | for each new memory `search(text, filters={user_id}, limit=10)`; others ≥ `thr` and `id != self` → `dup_marks` row (`dup_of` = older); excluded from recall via registry join; **never delete**; `thr = 0.97 − (dedupe−40)/39 × 0.07` |
| 80–100 | + merge: survivor = older; `update(survivor, merged_text)` (longer text wins, " (consolidated <date>)" only if materially different); union event ranges; `delete(loser)`; tombstone `reason='dedupe-merge'`; `thr` → 0.85 at 100; at ≥ 90 the scan scope widens to user-wide |

`dup_rate = (marked + merged) / added` per flush → `sync_log` and `status`.

---

## 14. Conversation & memory MCP server (`mem0-companion`)

stdio MCP (`mcp>=1.9,<2`), registered alongside the untouched `mem0-local`. Identity is server-side; never a model-chosen `user_id`.

| Tool | Input | Output |
|---|---|---|
| `conversation_search` | `query`, `project?`, `date_from?`, `date_to?`, `limit?=10` | `[{session_id, machine, origin, host, workspace, project, session_start, archive_path, matched_excerpt}]` — FTS5 over `archive-index.db` + registry join |
| `conversation_open` | `session_id`, `machine?` | `{markdown_path, session_id, workspace, session_start, resume_command}`; `resume_command = "copilot --resume <id>"` or `null`; **always returns a markdown path** (guaranteed tier) |
| `conversation_list` | `project?`, `origin?`, dates, `limit?` | registry rows |
| `memory_sources` | `memory_id` | provenance block: sessions, event ranges, archive paths, sync state |

Viewer output `<data>\renders\<sid>.md`: header (id, workspace, dates, model), turn table, then user/assistant/tool blocks (args summarised, results bounded, reasoning hidden unless a flag).

---

## 15. Backfill driver

```text
python -m mem0_adapter backfill --source sessions|chatsessions|bundle
    [--path DIR] [--limit N] [--dry-run] [--resume] [--machine LABEL] [--yes]
```

Discover → skip already-registered composite keys → sort by `session_start` → per session parse → archive (`origin=backfill`) → normalize → `add()` with provenance → registry rows → checkpoint after each session in `<data>\backfill-state.json`. Failures recorded and skipped (never abort). `--dry-run` lists only.

Bundle manifest (frozen):

```json
{"machine_id": "...", "label": "...", "exported_at": "...", "source_pc": "...",
 "sessions": [{"session_id": "...", "parser": "copilot-events", "relative_path": "...",
               "workspace_path": "...", "session_start": "...", "checkpoint_files": ["..."]}]}
```

---

## 16. Configuration (`config.py`)

- Precedence: defaults (SPEC §6) → `<data>\config.json` → environment (`PLUGIN_OPTION_<NAME>`, `MEM0_CODE_<NAME>`, `MEM0_USER_ID`, `MEM0_CODE_DATA_DIR`). Last write wins; unknown keys warn and are preserved.
- Validation: `hook_coverage ∈ {full,medium,minimum}`; `hook_python ∈ {auto,python,pythonw}`; `dedupe ∈ [0,100]`; `warm_bridge` bool; paths absolute; `python_exe` default `<mem0_install>\.venv\Scripts\python.exe` (existence validated; warning + `sys.executable` fallback).
- Corrupt JSON ⇒ log + defaults, never raise into a hook.
- Env var naming: upper-cased key with the prefix, e.g. `MEM0_CODE_HOOK_COVERAGE`, `MEM0_CODE_HOOK_PYTHON`.
- `llm.*` validation (§22.2): provider ∈ {auto, stack, openai, anthropic, aws_bedrock}; a non-loopback `base_url` requires `allow_cloud_egress`; `aws_bedrock` requires `aws_region` and a model string with a provider prefix; `max_tokens ≥ 1`; `concurrency ∈ [1,3]`.

---

## 17. Install / uninstall

`scripts\install.ps1` is a thin driver over `python -m mem0_adapter install …` (all logic lives in `install.py`, which is unit-tested).

```text
1 Params: -InstallRoot (default: resolve $PSScriptRoot in the BODY — see 17.5),
          -DataDir, -Mem0Install, -HookCoverage, -HookPython, -WarmBridge, -RegisterTask, -WhatIf, -Force
2 Pre-flight: Qdrant /healthz; LLM /v1/models; venv imports mem0_local.get_memory(); hooks dir exists
3 Vendor check: sync_core.py --check
4 Write <data>\config.json (from params + template); unknown/extra keys preserved
5 Resolve the hook interpreter: hook_python(<python_exe>, mode=hook_python) → print it
5b Self-test BOTH the selected interpreter and the dispatcher (6.8); abort on failure
6 Render the hooks file (single spelling, 6.1) → ~\.copilot\hooks\mem0-adapter.json
   refuse to overwrite a different file without -Force; never touch other hook files
7 Register MCP "mem0-companion" (idempotent JSON edit + .bak)
8 Optional bridge scheduled task (logon, RunLevel=Limited)
9 Smoke: run_conformance.py --group install (fake payloads, recall, capture into a scratch
   scope, viewer, network-block audit). Exit code = gate
10 Write <data>\install-state.json (version, timestamp, params, hook_python_resolved)
```

`uninstall.ps1` removes the hooks file **only** when the `_mem0-adapter` marker matches, the MCP entry, and the bridge task. `<data>` is never deleted without `-Purge` and a printed confirmation.

### 17.5 Installer constraints learned the hard way (do not regress)

| # | Constraint | Reason |
|---|---|---|
| I1 | PowerShell must not parse the adapter's JSON itself | Windows PowerShell 5.1 returns objects/strings inconsistently; use `Out-String` + `ConvertFrom-Json`, or let Python do the parsing |
| I2 | Every `python -m mem0_adapter …` call sets `$env:PYTHONPATH = $Adapter` | Otherwise the module is not importable from the install root |
| I3 | The venv probe runs with `Push-Location $Mem0Install` | `mem0_local` imports its own siblings |
| I4 | Pre-flight uses `--llm-required false` for the install gate | The installer must still render hooks when the LLM is down; the LLM is required only for capture |
| I5 | The MCP entry is a **direct path** to `conversation_mcp.py` | `-m` indirection failed to launch under `mcp.json` |
| I6 | `$InstallRoot` defaults to `''` and is resolved in the body | PS 5.1: `$PSScriptRoot` is empty during parameter default evaluation in `[CmdletBinding()]` scripts |
| I7 | Any new PowerShell parameter must appear in `docs\Installation.md` with identical spelling | TC-INS-06 lints the two files against each other |
| I8 | File writes are UTF-8 without BOM; JSON is `ensure_ascii=False, indent=2, sort_keys=True` | Diffability + idempotency (TC-INS-01) |

---

## 18. Conformance / eval harness

`scripts\run_conformance.py --group {install,hooks,smoke,eval,mini,fault,net,perf,dedupe}` → machine-readable report `<data>\reports\<UTC>-<group>.json`, exit code = gate.

- **hooks** (new): render matrix, single-spelling invariant, interpreter resolution, self-test.
- **smoke**: payload matrix, recall injection, capture round-trip in a scratch scope (`user_id=smoke-test`, deleted), reopen proof, idempotency, latency.
- **fault**: Qdrant stopped via its task where permitted, LLM port refused, worker kill/resume, malformed JSONL, missing transcript.
- **eval**: `tests\eval\questions\*.jsonl` — `{"id","question","expected_keywords":[…],"expected_session_id","project","scenario"}`; metrics Recall@1/@5, session-id accuracy, keyword hit-rate, latency; `--model` swaps `.env` and re-runs for the comparison matrix.

---

## 19. Failure modes & degradation matrix

| Failure | Recall | Capture | User impact |
|---|---|---|---|
| Qdrant down | empty result ≤ timeout, exit 0 | flush `error` → queued, ≤ 5 attempts, 7-day expiry | none in chat; memories delayed |
| LLM down | unaffected (embeddings only) | extraction fails → queued | same; **no new memories until it returns** |
| Transcript missing in all locations | n/a | `status='missing-transcript'`, retried | diagnostic, no crash |
| Malformed transcript lines | n/a | skipped + counted; `suspect` if > 50 % | diagnostic flag |
| Worker killed mid-flush | n/a | `.running` stale after 300 s → recovered | none |
| Session lost by VS Code | memories complete | archive serves the viewer | reopen still guaranteed |
| Bridge dead | cold fallback | n/a | slower first prompt |
| `pythonw` blocked by policy | n/a | hooks fail loudly in `plugin-errors.log` | set `hook_python: "python"` |
| `pythonw` self-test fails at install | n/a | install aborts with captured stderr | visible, not silent |
| Bedrock 401/403 (`llm-auth`) | n/a | flush `error`, cursor not advanced; `status` shows `llm-auth` until config is fixed | loud, no retry storm |
| Bedrock 429 (`llm-throttled`) | n/a | backoff with jitter ≤ `llm.max_retries`, then the normal bounded queue | delayed memories |
| Bedrock timeout / unreachable | n/a | `llm-timeout` / `llm-unavailable`, queued | delayed memories |
| Optional SDK missing | n/a | `llm-provider-missing` + the pip command in `sync_log` | install-time visible |
| Prompt exceeds the model's context | n/a | batch split smaller, retried once; then `error` | delayed memories |
| Config corrupt | defaults + warning | defaults + warning | none fatal |
| Upstream refactor | `LocalSwapError` at import | same | loud, by design |

---

## 20. Implementation order (TDD: tests first, then code)

| Step | Deliverable | Test IDs (write first) |
|---|---|---|
| 1 | Skeleton, `config.py`, `platforms.py` | TC-CFG-*, TC-XPL-01/02, TC-PYW-01/02/03 |
| 2 | `sync_core.py` + patch blocks + static audit | TC-VEN-*, TC-NET-01/02, TC-SEC-01 |
| 3 | `transcript.py` + `parsers\*` + fixtures | TC-TRA-*, TC-PAR-* |
| 4 | `normalizer.py` (+ span stripping) | TC-NRM-*, TC-DDP-01 |
| 5 | `archive.py` + `provenance.py` | TC-ARC-*, TC-PRV-* |
| 6 | `local_swap.py` + `capture.py` (scratch scope) | TC-SWP-*, TC-CAP-* |
| 7 | `dispatcher.py` + `install.render_hooks` (single spelling, pythonw) | TC-DIS-*, TC-HST-01..04, TC-PYW-04/05/06 |
| 8 | `recall.py` cold path + ranking + formatting | TC-REC-* |
| 9 | `trigger.py`, `conversation_mcp.py`, `viewer.py`, `archive_index.py` | TC-OND-*, TC-MCP-*, TC-VIW-* |
| 10 | `bridge.py` | TC-BRG-* |
| 11 | dedupe post-pass | TC-DDP-02..06 |
| 12 | `backfill.py` (both parsers + bundle) | TC-BKF-* |
| 13 | `install.py` self-test + `install.ps1`/`uninstall.ps1` + conformance | TC-INS-*, TC-HST-05..08, TC-PYW-07..09 |
| 14 | fault drills, perf, eval harness, mini-eval | TC-FLT-*, TC-PER-*, TC-EVL-* |
| 15 | Full backfill (33 + 144) → author 50 questions → stage-3 gate | TC-EVL-05/06 |
| 16 | **Extraction LLM provider (dual-URL: local `:3030` / Bedrock)** (§22): module, config, installer SDK step, doctor | TC-LLM-01..15, TC-NET-07 |

Each step ends with: full suite green, `sync_core.py --check` clean (if step ≥ 2), and a `PROGRESS.md` line.

---

## 21. Risks & mitigations

| Risk | Mitigation |
|---|---|
| `events.jsonl` schema drift (preview format) | tolerant parser, `parser_version`, `suspect` status, fixtures per VS Code upgrade |
| Transcript location changes again (E3 shows it already varies) | resolver order + `transcript_search_roots` + `status='missing-transcript'` (never silent) |
| Hook vocabulary changes | dispatcher tolerates both dialects; only one is registered; payloads logged |
| `pythonw` blocks/refuses in a corporate image | existence check, `hook_python` knob, install self-test, documented fallback |
| Startup failure invisible under `pythonw` | install self-test aborts with captured stderr; runtime errors go to `plugin-errors.log` |
| Local model extraction quality unmeasured | eval harness + model comparison + echo rule + dedupe knob |
| Embedder version drift | single shared venv; smoke asserts search parity |
| Recalled-context echo loop | deterministic span stripping + instructions + echo test |
| Registry/Mem0 divergence | reconciliation job; registry authoritative; tombstones |
| Accidental cloud | static audit + runtime network-block round-trip + neutered telemetry |
| Latency creep | budgets in TC-PER-*, bridge as the upgrade path |
| Bedrock dialect/auth drift (the reference project changes) | the dialect is documented once (§22.4–22.7) and pinned by fake-server tests; `doctor --llm` reports the live dialect |
| Accidental data egress to a model endpoint | loopback guard + `allow_cloud_egress` + redaction before egress + tests that inspect the outbound body (TC-LLM-03/07) |
| Bedrock quotas/TPS throttling during backfill | `llm.concurrency` default 1, `backfill.llm_concurrency` cap 3, 429 backoff with jitter |

---

## 22. Extraction LLM provider: local ⇄ AWS Bedrock (NEW 2026-12-09)

### 22.1 Where an LLM is allowed

Only inside `memory().add()` in the worker (fact extraction, plus the existing-memory context mem0 builds for semantic dedupe). **Never** in a hook, **never** for embeddings, **never** for recall, and the dedupe merge is deliberately LLM-free (§13).

### 22.2 Config

```jsonc
"llm": {
  "provider": "auto",             // auto | stack | openai | anthropic | aws_bedrock
  "model": "",
  "base_url": "",                 // empty = the stack endpoint; local: http://127.0.0.1:3030/v1
                                    // company PC: https://bedrock-runtime.us-east-1.amazonaws.com/anthropic
  "api_key": "",
  "api_key_env": "MEM0_LLM_API_KEY",
  "aws_region": "us-east-1",
  "aws_profile": "",
  "max_tokens": 4096,
  "temperature": 0.1,
  "timeout_ms": 60000,
  "max_retries": 3,
  "concurrency": 1,
  "redact_home_paths": true,
  "allow_cloud_egress": false
}
```

Validation at load (never raise inside a hook — hook paths only *read* the provider name): provider in the enum; `max_tokens ≥ 1`; `concurrency ∈ [1,3]`; `aws_bedrock` requires `aws_region` and a model string carrying an upstream provider prefix (`anthropic.`, `meta.`, `mistral.`, `cohere.`, `amazon.`, `ai21.`); a **non-loopback** `base_url` requires `allow_cloud_egress = true`, otherwise the load fails with `ConfigError("llm.allow_cloud_egress is false but base_url host is <host>")`. The installer sets the flag itself when `-LlmBaseUrl` is non-loopback, and records it in `install-state.json`.

### 22.3 Module contract (`mem0_adapter/llm_provider.py`)

```python
def resolve_key(cfg) -> str:
    """llm.api_key -> os.environ[llm.api_key_env] -> keyring('mem0-companion', 'llm'). """

def normalize_base_url(url: str) -> str:
    """Accept .../anthropic, .../anthropic/v1 or .../anthropic/v1/messages; return .../anthropic.
    The Anthropic SDK appends /v1/messages itself, so a full endpoint URL must be trimmed."""

def select_provider(cfg) -> str:
    """llm.provider: auto (default) | stack | openai | anthropic | aws_bedrock.
    auto  = derive the dialect from llm.base_url with the reference client's rules (22.4);
            an empty base_url means the stack endpoint."""

def build_mem0_config(base: dict, cfg) -> dict:
    """base = mem0_local.load_config(); copy.deepcopy; replace ONLY base['llm'].
    stack / auto+empty base -> unchanged (byte-identical to today)
    openai     -> {'provider':'openai','config':{'model','api_key','openai_base_url',
                    'max_tokens','temperature'}}          # :3030 today, gateway, Bedrock /openai/v1
    anthropic  -> {'provider':'anthropic','config':{'model','api_key','anthropic_base_url',
                    'max_tokens','temperature'}}          # Bedrock /anthropic
    aws_bedrock-> {'provider':'aws_bedrock','config':{'model','aws_region',
                    'max_tokens','temperature'}}"""

def memory():
    cfg = config.load()
    if select_provider(cfg) == "stack":
        return _stack.get_memory()                      # unchanged path (local default)
    base = _stack.load_config()
    return Memory.from_config(build_mem0_config(base, cfg))

def redact_before_egress(messages: list[dict], cfg) -> list[dict]:
    """Vendored secret patterns + optional home-path -> '~' replacement. Always applied."""

def doctor(cfg) -> dict:
    """One minimal request; returns dialect, model, host, auth mode, latency_ms, usage, error_class."""
```

Lazy-import rule: `llm_provider` must not import `anthropic`, `boto3` or `mem0` at module import time (hooks and the fast paths import `config`/`platforms`, not this module). `memory()` performs the import inside the function so a missing SDK raises a mapped error, not an `ImportError` at dispatcher start.

### 22.4 Dialect detection (one switch for both URL types)

The rules are copied from the reference client (`C:\git\cc\pretoolhook\src\LlmReview.ps1`), so the adapter accepts exactly the URLs that project accepts.

| `llm.base_url` (trimmed) | Dialect | mem0 provider | Sent to |
|---|---|---|---|
| empty | stack | (none — `get_memory()` unchanged) | whatever the stack config says (`openai_base_url` `http://127.0.0.1:3030/v1`) |
| ends `/anthropic` | anthropic-messages | `anthropic` | `{base}/v1/messages` |
| ends `/anthropic/v1` | anthropic-messages | `anthropic` | `{base}/messages` after normalising to `.../anthropic` |
| ends `/v1/messages` | anthropic-messages | `anthropic` | that URL (normalised back to `.../anthropic`) |
| host is `api.anthropic.com` | anthropic-messages | `anthropic` | `{base}/v1/messages` |
| anything else | openai-chat | `openai` | `{base}/chat/completions` |

Normalisation: for `anthropic`, strip a trailing `/v1` or `/v1/messages` (the SDK appends `/v1/messages` itself, so a full endpoint URL would otherwise become `/v1/messages/v1/messages`). For `openai`, ensure the base ends in `/v1` (the SDK appends `/chat/completions`), e.g. `http://127.0.0.1:3030` → `http://127.0.0.1:3030/v1`. An explicit `provider` value (`openai`/`anthropic`/`aws_bedrock`/`stack`) skips detection.

### 22.5 Transport 1 — OpenAI-compatible chat-completions (this PC's `:3030`, gateways, Bedrock `/openai/v1`)

| Element | Contract |
|---|---|
| Endpoint | `POST {base}/chat/completions`, base ending in `/v1` |
| Headers | `Authorization: Bearer <key>`; the stack accepts any sentinel, the installer writes the key when one is configured |
| Body | `model`, `messages`, `temperature`, `max_tokens`, optional `response_format: {type: json_object}` when JSON mode is requested |
| Response | `choices[0].message.content` |
| Notes | this is exactly what the stack already uses (`provider: openai`, `openai_base_url: http://127.0.0.1:3030/v1`, model `deepseek-v4-flash`), so the local path is the *unchanged* stack config. Caveat carried over from the reference: `gpt-6*` models on Bedrock's OpenAI route want `max_completion_tokens` instead of `max_tokens` — document it, do not special-case it in v1. |

Implemented by mem0's `openai` provider with `openai_base_url` — **do not hand-roll the HTTP call** (Q16 option A).

### 22.6 Transport 2 — Anthropic Messages (company Bedrock `/anthropic`)

| Element | Contract |
|---|---|
| Endpoint | `POST {base}/v1/messages`, base normalised to `.../anthropic` |
| Headers | `x-api-key: <key>` (only when a key is resolved) and `anthropic-version: 2023-06-01`; **no** `Authorization: Bearer` |
| Body | `model`, `max_tokens` (**required**), `system` as a **top-level** string, `messages`, `temperature`; **no** `seed`, **no** `response_format` (an unknown field is a 400) |
| Response | `content[]` typed blocks; concatenate the `type == "text"` blocks; `usage.input_tokens/output_tokens` recorded |
| Errors | 400 invalid request (bad field/model), 401/403 auth, 429 throttle, 5xx upstream |

Implemented by mem0's `anthropic` provider with `anthropic_base_url`.

### 22.7 Transport 3 — `aws_bedrock` (SigV4, optional)

mem0's `aws_bedrock` provider: `boto3.client("bedrock-runtime", region_name=aws_region, profile_name=aws_profile or None)`, request body built per upstream model family (`anthropic_version: bedrock-2023-05-31` for Anthropic models). Credentials follow the standard chain (env → shared config/profile → instance role); `aws_profile` is applied by exporting `AWS_PROFILE` for the call. Requires `boto3`.

### 22.8 Choosing / dependencies

| Provider | Auth | Extra dependency | Use when |
|---|---|---|---|
| `auto` → stack (default) | none | none | normal operation on this PC; zero egress |
| `auto`/`openai` | Bearer | `openai` (already installed for the stack) | `:3030`, a company gateway, Bedrock `/openai/v1` |
| `auto`/`anthropic` | `x-api-key` + `anthropic-version` | `anthropic` | the company Bedrock `/anthropic` route (the reference project's default) |
| `aws_bedrock` | SigV4 via the AWS chain | `boto3` | corporate profiles/roles when no API key is issued |

SDKs are **not** installed in the stack venv today (E16). The installer gains `-LlmBaseUrl` / `-LlmProvider` and, when the selected provider needs a missing SDK, runs `python -m pip install <anthropic|boto3>` into the stack venv (or prints the exact command with `-WhatIf`), then `doctor --llm` proves the round-trip.

### 22.9 Failure mapping

| Condition | Reason code | Retried? | Where it shows |
|---|---|---|---|
| SDK missing | `llm-provider-missing` | no (until installed) | `sync_log`, `status`, installer |
| 401/403 | `llm-auth` | no (bounded queue keeps the payload) | `flush-worker.log`, `status` |
| 408/timeout | `llm-timeout` | yes, backoff + jitter | `flush-worker.log` |
| 429 | `llm-throttled` | yes, longer backoff | `flush-worker.log` |
| 5xx / connection reset / DNS | `llm-unavailable` | yes | `flush-worker.log` |
| prompt too long | batch split once, then `error` | once | `flush-worker.log` |

In every failure the archive, cursor and registry stay consistent: archiving happened in step 4, so a retry reprocesses the same bytes and mem0's md5 dedupe protects against double extraction.

### 22.10 Privacy and egress

- What leaves the machine: the normalized conversation batch **plus the existing memories mem0 includes in the extraction prompt for semantic dedupe**. Nothing else — no embeddings, no archive files, no registry rows, no hooks payloads.
- Redaction (secrets + home paths) runs immediately before the call.
- Requests and responses are **not** logged verbatim; only `{provider, model, host, status, latency_ms, usage, body_bytes}` goes to `sync_log`.
- The loopback guard (§22.2) makes accidental egress a config error, not a surprise.

### 22.11 `doctor --llm`

```text
provider: anthropic  dialect: anthropic-messages  model: <model>
host: bedrock-runtime.us-east-1.amazonaws.com  auth: x-api-key  egress: ALLOWED
latency_ms: 812  usage: {input: 9, output: 3}  result: ok
```
On failure it prints `error_class` (`auth|throttle|timeout|network|missing-sdk|bad-request`) and the remediation line (never the key).

### 22.12 Test seams

- `tests/fixtures/fake_anthropic.py`: a loopback HTTP server that validates the Anthropic wire contract (top-level `system`, required `max_tokens`, absence of `seed`/`response_format`, `anthropic-version` header) and records the request body for assertions. The provider is pointed at `http://127.0.0.1:<port>/anthropic`, so **no test touches AWS**.
- `llm_provider.memory` accepts an injected factory (`set_memory_factory_for_tests`) so capture tests can run with a stub LLM.

---

## 23. Open questions

Only one, and it does not block any step:

| # | Question | Working default |
|---|---|---|
| Q15 | Should `hook_coverage` take effect at runtime instead of only at render time? | **No** — install-time only; `status` warns when config and the live hooks file disagree. |

Anything discovered during implementation that contradicts this document goes into `PROGRESS.md` as a dated note; the implementer does not stop to ask.
