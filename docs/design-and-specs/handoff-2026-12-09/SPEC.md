# Mem0 Companion — Requirements Specification (handoff edition)

| | |
|---|---|
| **Date stamp** | 2026-12-09 |
| **Version** | v2 — consolidated; supersedes `docs\SPEC.md` (v1, 2026-12-07/08) for the next implementation round |
| **Status** | Requirements frozen. 14 of 15 interview questions settled; Q15 is **OPEN but non-blocking** (default recorded) |
| **Owner** | Frank (single user, local-only) |
| **Product repo** | `C:\git\mem0-companion` — all product code lives here |
| **Upstream source** | fork `C:\git\github\mem0-oss` (`fghxu/mem0`, branch `main`) — vendoring source, tracked files never modified |
| **Companions** | [DESIGN.md](./DESIGN.md) (implementation contract) · [TEST-PLAN.md](./TEST-PLAN.md) (186 TDD cases) |
| **Audience** | the coding agent that will implement this without asking further questions |

> **Reading order for the implementer:** this file §3 (requirements) → §10 (decisions that constrain you) → DESIGN.md in full → TEST-PLAN.md §0 (TDD protocol). Do not re-litigate §10; implement it.

---

## 1. Purpose & scope

An adapter that gives **GitHub Copilot (VS Code session target and Copilot CLI — one shared harness)** persistent memory backed by a **strictly local** Mem0 OSS stack, with automatic capture, automatic recall, and full **provenance** (which chat a fact came from, reopenable).

**In scope (phase 1):** hook wiring → dispatcher; transcript-based capture; incremental archive; extraction with provenance metadata; automatic + on-demand recall; provenance registry; conversation viewer and MCP tools; backfill of this PC's history; warm-bridge recall option; installer/uninstaller; conformance + eval harness; **cross-platform hook interpreter selection** (new).

**Out of scope:** company-PC bulk import (phase 2 proper), the "dreaming" consolidation project, Claude/Codex session targets, Local-harness live capture (parsed for backfill only).

---

## 2. Glossary

| Term | Meaning |
|---|---|
| **Copilot harness** | The agent engine shared by VS Code's Copilot session target, the Copilot CLI and the Copilot app. One hook file format, one session store (`~\.copilot\`). |
| **Local harness** | VS Code's legacy built-in agent harness: PascalCase event names, storage in `workspaceStorage\*\chatSessions\*.jsonl`. Backfill source only. |
| **Transcript** | The append-only `events.jsonl` written by the Copilot harness per session (location variants — §3.9). |
| **Vendored core** | Upstream `integrations/agent-plugin-core/python/` files copied into `adapter\core\` and patched for local-only operation. Generated; never hand-edited. |
| **Provenance** | Fields tying a memory to its source conversation (§3.3). |
| **Origin** | `live` (hook captured while the session ran) vs `backfill` (imported from history). |
| **Data dir** | `~\.mem0\vscode-copilot-plugin\` — config, registry, archive, evidence store, spool, logs. |
| **The stack** | Local Mem0 install at `C:\git\ad-hoc\mem0-install`: mem0ai 2.2.1 + standalone Qdrant `127.0.0.1:6333` + fastembed hybrid (384-d dense + BM25) + SQLite history + LLM `127.0.0.1:3030/v1`. |
| **Hook command** | The exact string the harness executes for an event, e.g. `"…\pythonw.exe" "…\dispatcher.py" user-prompt`. |

---

## 3. Requirements

Priority: **P0** = blocks acceptance stage 1. **P1** = blocks stage 2/3. **P2** = documented, may ship later.

### 3.1 Capture (R-CAP-*)

| ID | Pri | Requirement |
|---|---|---|
| R-CAP-01 | P0 | At `agentStop`/`Stop` and `preCompact`/`PreCompact`, enqueue a capture job and return within ~100 ms; all heavy work in a detached worker. |
| R-CAP-02 | P0 | Capture content = transcript since the last byte cursor (user messages, assistant messages, tool calls with args/results, turn summaries, compaction checkpoints). Hooks signal **when**, never **what**. |
| R-CAP-03 | P0 | Incremental + idempotent: unchanged transcript ⇒ zero new writes. Mem0 md5 dedup is the second net only. |
| R-CAP-04 | P0 | Worker survives host exit; interrupted work recovers (stale `.running` after 300 s; `MAX_FLUSH_ATTEMPTS=5`; pending expiry 7 days). |
| R-CAP-05 | P1 | LLM unavailable ⇒ flush returns `error`, stays queued, retried later; **nothing is silently lost**. |

### 3.2 Recall (R-REC-*)

| ID | Pri | Requirement |
|---|---|---|
| R-REC-01 | P0 | On the **first prompt** of a session (≥ `min_query_chars` = 20), search and inject up to `top_k` memories as `additionalContext` — once per session. |
| R-REC-02 | P0 | Every recall line **must show the source session id** (short form) and the footer **must contain one full resumable id** plus `copilot --resume <id>`. |
| R-REC-03 | P0 | Recall never blocks or breaks chat: any failure ⇒ empty output, exit 0, failure logged. |
| R-REC-04 | P1 | On-demand recall: (a) trigger phrases in `userPromptSubmitted` run a semantic search and inject only on match; (b) agent-initiated search via the existing `mem0-local` MCP tool, strengthened by a user prompt file. |
| R-REC-05 | P1 | `warm_bridge=false` (default) = cold minimal-import path; `true` = bridge daemon. Both implemented and selectable. |

### 3.3 Provenance & reopen (R-PRV-*)

| ID | Pri | Requirement |
|---|---|---|
| R-PRV-01 | P0 | Every extracted fact carries metadata: `source_agent, host, session_id, run_id (=session_id), workspace_path, project_id, repo_root, git_remote, branch, git_sha, session_start, origin, machine, capture_version, parser_version, event_range, dirs`. |
| R-PRV-02 | P0 | `provenance.db` is the **authoritative** memory↔session map (composite key `(machine_id, session_id)`), including event ranges, archive path, sync state, dup marks, tombstones. |
| R-PRV-03 | P0 | Guaranteed reopen path = local transcript viewer (archive → Markdown). Best-effort: `copilot --resume <id>`. Never claim an unverified VS Code deep link. |
| R-PRV-04 | P2 | Local-harness (backfilled) sessions are exempt from the session-id requirement (`session_id = null`), and `conversation_open.resume_command = null`. |

### 3.4 Archive (R-ARC-*)

| ID | Pri | Requirement |
|---|---|---|
| R-ARC-01 | P0 | Append-only byte copy of the transcript per flush, independent of extraction; `meta.json` (cursor, bytes, sha256, parser, origin). |
| R-ARC-02 | P0 | Compaction checkpoint files copied on `session.compaction_complete`; `finalize` on `session.shutdown`. |
| R-ARC-03 | P2 | Optional gzip (`archive.compress`) and retention (`archive.retention_days`, default keep forever). |
| R-ARC-04 | P2 | Archive supports the viewer unconditionally; CLI `sessions import` requires a converter (see V7 finding) and is **not** a phase-1 dependency. |

### 3.5 Backfill (R-BKF-*)

| ID | Pri | Requirement |
|---|---|---|
| R-BKF-01 | P1 | Batch, resumable, checkpointed driver for this PC's ~33 Copilot-harness + ~144 Local-harness sessions; `--dry-run`, `--limit`, `--resume`, chronological. |
| R-BKF-02 | P1 | Idempotent by composite key + content hash; failures recorded and skipped, never abort the run. |
| R-BKF-03 | P2 | Import-bundle manifest contract frozen (phase 2 consumes it unchanged). |
| R-BKF-04 | P1 | Backfilled memories: `origin=backfill`, recency from `metadata.session_start` (OSS `add()` rejects `timestamp`). |

### 3.6 Dedupe / echo (R-DDP-*)

| ID | Pri | Requirement |
|---|---|---|
| R-DDP-01 | P0 | Deterministic echo guard in band ≥1: strip injected spans from extraction input, plus the echo rule in the extraction instructions. |
| R-DDP-02 | P1 | `dedupe` 0–100 knob with bands 0 / 1–39 / 40–79 (mark-only) / 80–100 (merge + tombstone); duplicate rate reported in **all** modes. |
| R-DDP-03 | P0 | No memory is ever deleted except by band 80–100 merge or explicit user request — and both always leave a tombstone row. |

### 3.7 No-cloud (R-NET-*)

| ID | Pri | Requirement |
|---|---|---|
| R-NET-01 | P0 | No request leaves the machine at runtime: no `api.mem0.ai`, no PostHog, no hosted anything. |
| R-NET-02 | P0 | Telemetry hard-disabled in the vendored core (`is_enabled() -> False`, URLs neutralised to `127.0.0.1:1`). |
| R-NET-03 | P0 | Enforced by two gates: static URL audit over `adapter\*.py` and a runtime network-blocked round-trip test. |
| R-NET-04 | P0 | A real `MEM0_API_KEY` in the environment is treated as misconfiguration (warning + sentinel key), never used. |

### 3.8 Configuration (R-CFG-*)

| ID | Pri | Requirement |
|---|---|---|
| R-CFG-01 | P0 | Single config file `<data>\config.json`; precedence defaults → file → environment (`PLUGIN_OPTION_*`, `MEM0_CODE_*`, `MEM0_USER_ID`, `MEM0_CODE_DATA_DIR`). |
| R-CFG-02 | P0 | Corrupt/unknown config never crashes a hook: log + defaults; unknown keys preserved with a warning. |
| R-CFG-03 | P0 | `hook_coverage ∈ {full, medium, minimum}`; `dedupe ∈ [0,100]`; validated on load. |
| R-CFG-04 | P0 | **`hook_coverage` is an install-time knob**: it selects what is rendered into the hooks file. Editing `config.json` alone changes nothing until a re-render (Q15 open item, default = install-time). |

### 3.9 Transcript discovery — NEW (R-TRA-*)

| ID | Pri | Requirement |
|---|---|---|
| R-TRA-01 | P0 | Resolve a session's transcript from **all** known locations, in order: (1) `~\.copilot\session-state\<sid>\events.jsonl`; (2) the `transcript_path` field of the hook payload if present and readable; (3) `<VS Code User>\workspaceStorage\*\GitHub.copilot-chat\transcripts\<sid>.jsonl` (newest mtime wins); (4) config `transcript_search_roots` globs. |
| R-TRA-02 | P0 | Record the resolved `transcript_path` + `transcript_kind` (`session-state` \| `copilot-chat-transcript` \| `payload` \| `custom`) in the registry. |
| R-TRA-03 | P0 | No transcript found ⇒ `status='missing-transcript'`, bounded retry, **never** an exception and never a silent success. |
| R-TRA-04 | P0 | Reader is tolerant: partial tail line deferred, malformed lines counted and skipped, >50 % skipped ⇒ `status='suspect'`. |

### 3.10 Hook wiring & platform behaviour — NEW (R-HST-*, R-PYW-*, R-XPL-*)

| ID | Pri | Requirement |
|---|---|---|
| R-HST-01 | P0 | The hooks file registers **exactly one key per event**, using the Copilot-harness camelCase spelling. Both-spellings registration is forbidden (it double-fires every event). |
| R-HST-02 | P0 | `len(hooks) == len(coverage_events)`: `minimum`=2, `medium`=4, `full`=8. No PascalCase keys in a rendered file. |
| R-HST-03 | P0 | One dispatcher, one user-level file `~\.copilot\hooks\mem0-adapter.json`, coexisting with the user's own hook files (never touched). |
| R-HST-04 | P1 | Legacy PascalCase spellings remain supported in the **dispatcher** (payload tolerance, backfill-adjacent diagnostics) but are never *registered*. |
| R-PYW-01 | P0 | On Windows the rendered hook command uses the sibling `pythonw.exe`; on every other platform the interpreter is used unchanged. |
| R-PYW-02 | P0 | Interpreter selection is verified at render time: if `pythonw.exe` does not exist next to the chosen interpreter, fall back to the original path and log a loud warning (never write a broken command). |
| R-PYW-03 | P0 | `config.hook_python ∈ {auto, python, pythonw}` (default `auto`) — an escape hatch if a corporate endpoint policy blocks `pythonw`. |
| R-PYW-04 | P0 | `pythonw` safety: no code path may write to a `None` `sys.stdout`/`sys.stderr`; all diagnostics go to log files. |
| R-PYW-05 | P0 | The installer proves a real hook round-trip **through the selected interpreter** (stdin payload in → JSON out) before writing the hooks file. |
| R-XPL-01 | P0 | The Python package must import and run on Windows **and** POSIX; no Windows-only assumption outside `platform`-guarded branches. Paths via `pathlib`/`os.path` expandvars. |
| R-XPL-02 | P1 | PowerShell scripts are Windows-only; each documents the equivalent Linux/macOS sequence for the target machine. |

### 3.11 Observability — NEW (R-OBS-*)

| ID | Pri | Requirement |
|---|---|---|
| R-OBS-01 | P0 | Every hook invocation is logged (redacted) to `<data>\logs\hooks.jsonl`; dispatcher exceptions to `logs\plugin-errors.log`; worker outcomes (incl. LLM errors) to `<data>\flush-worker.log`; bridge to `logs\bridge.log`. |
| R-OBS-02 | P0 | `python -m mem0_adapter status --paths` prints the data dir, the hooks file, the resolved interpreter, and each log/db with existence, size and last-write time. |
| R-OBS-03 | P1 | `status` reports: hook counts in the live hooks file, pending handoffs, registry totals, duplicate rate, last successful flush. |

### 3.12 Acceptance (R-ACC-*)

| ID | Pri | Requirement |
|---|---|---|
| R-ACC-01 | P0 | Stage 1 smoke suite, one command, exit code = gate (install, hook matrix, recall, capture round-trip in a scratch scope, reopen proof, no-cloud, faults, idempotency, latency). |
| R-ACC-02 | P1 | Stage 2 mini-eval: 10–20 questions; Recall@5 ≥ 0.70 as a tuning signal. |
| R-ACC-03 | P1 | Stage 3 full eval: 177 backfilled sessions, 50 questions, Recall@5 ≥ 0.85, session-id accuracy ≥ 0.95, duplicate rate reported, model-comparison matrix. |

### 3.13 Extraction LLM provider — local stack ⇄ AWS Bedrock (NEW 2026-12-09, R-LLM-*)

| ID | Pri | Requirement |
|---|---|---|
| R-LLM-01 | P0 | The **extraction** LLM is selected by `llm.provider` ∈ {`auto` (default), `stack`, `openai`, `anthropic`, `aws_bedrock`}. **`auto` derives the dialect from `llm.base_url` exactly like the reference client** (`C:\git\cc\pretoolhook`): a base ending `/anthropic`, `/anthropic/v1` or `/v1/messages`, or host `api.anthropic.com` → Anthropic Messages; anything else → OpenAI-compatible chat-completions; an empty `base_url` → the stack's own endpoint. **Both URL types are first-class**: `http://127.0.0.1:3030/v1` on this PC, `https://bedrock-runtime.<region>.amazonaws.com/anthropic` on the company PC — same code path, no per-machine branch. |
| R-LLM-02 | P0 | **Embeddings, recall, ranking and archiving stay local in every mode.** Switching the provider may never change the embedder, the vector collection or recall results. |
| R-LLM-03 | P0 | The stack stays the default. A non-loopback `llm.base_url` is rejected at config load unless `llm.allow_cloud_egress = true` (fail-closed against accidental egress). The installer sets that flag itself when the operator passes a non-loopback `-LlmBaseUrl` (recorded in `install-state.json` and printed); a hand-edited config that introduces a remote base without the flag still fails closed. |
| R-LLM-04 | P0 | Secret resolution order: `llm.api_key` → environment variable named by `llm.api_key_env` → OS keyring service `mem0-companion`. The value is never written to `hooks.jsonl`, `sync_log`, reports, `install-state.json` or `--whatif` output. |
| R-LLM-05 | P0 | A missing optional SDK (`anthropic` for the Anthropic transport, `boto3` for the native transport) yields `{"status": "error", "reason": "llm-provider-missing"}` plus the exact install command in `sync_log`; nothing is lost, the handoff is retried. |
| R-LLM-06 | P0 | Error mapping: 401/403 → `llm-auth` (surfaced immediately by `status`, not a silent retry storm); 408/timeout → `llm-timeout`; 429 → `llm-throttled`; 5xx/connection → `llm-unavailable`. Retries use exponential backoff with jitter, capped by `llm.max_retries`, inside the existing bounded queue (5 attempts, 7-day expiry). |
| R-LLM-07 | P0 | Redaction runs **before egress**: the vendored secret patterns, plus optional home-path normalisation (`llm.redact_home_paths`, default `true`, replaces the user's home prefix with `~`). |
| R-LLM-08 | P1 | `python -m mem0_adapter doctor --llm` performs a minimal round-trip through the configured provider and prints: dialect, model, endpoint host, auth mode, latency, token usage, and the raw error class on failure. |
| R-LLM-09 | P1 | The eval model comparison uses the same provider block; `--model X` overrides `llm.model` only. |
| R-LLM-10 | P1 | The OpenAI-compatible transport accepts **any** `/v1` base, including Bedrock's OpenAI route (`https://bedrock-runtime.<region>.amazonaws.com/openai/v1`) and a corporate gateway — no dialect-specific code is added for it. |

---

## 4. Hard constraints

1. **No cloud Mem0, ever.** No `api.mem0.ai`, no PostHog, no hosted Mem0 endpoint at runtime. Restricted corporate PC is the deployment target. **Amendment 2026-12-09:** the *extraction* LLM may be the company-approved AWS Bedrock endpoint, and only as an **explicit opt-in** (`llm.provider` + `llm.allow_cloud_egress = true`, R-LLM-03). Embeddings, recall, archive and provenance remain fully local in every mode.
2. **Local stack by default** (Qdrant, local LLM `:3030`, fastembed ONNX, SQLite). No Docker.
3. **Single user**, identity resolved server-side from the machine, never model-chosen.
4. **Upstream untouched**: the fork is a clean pullable mirror; product code only in `mem0-companion`; upstream enters via `scripts\sync_core.py`.
5. **Telemetry off**, forced and neutered.
6. **Reuse the vendored core** wherever the host matches; new code only where it differs.
7. **Hooks never block**: recall time-boxed, capture enqueue-and-return.
8. **No double firing**: exactly one hook key per event (R-HST-01).

---

## 5. Verified environment facts (2026-12-07 → 2026-12-09)

| # | Fact | Evidence |
|---|---|---|
| E1 | VS Code 1.149.0 x64; Copilot harness writes `session.start` with `copilotVersion` 1.0.116 (CLI-style numbering even for VS Code sessions) | transcript inspection |
| E2 | `~\.copilot\session-state\<uuid>\events.jsonl` — 33 transcripts, ~49.5 MB, avg 1.5 MB, max 6.1 MB. Complete event stream incl. tool args/results, fileEdits, compaction checkpoints, subagent events | directory + line inspection |
| E3 | **VS Code chat sessions may carry the transcript at** `<User>\workspaceStorage\<hash>\GitHub.copilot-chat\transcripts\<id>.jsonl`, and the hook payload / log record shows it as `transcript_path` | live `hooks.jsonl` record for session `e489282e` |
| E4 | Local-harness legacy store `workspaceStorage\*\chatSessions\*.jsonl` — 144 files | directory scan |
| E5 | CLI-created session `78b4b338…` uses the same `session-state` store; CLI and VS Code are one harness | CLI + store inspection |
| E6 | mem0ai 2.2.1: `add(messages, user_id, agent_id, run_id, metadata, infer, prompt)`; no `app_id`; `timestamp` rejected; caller metadata deep-copied onto every fact; identity keys stripped from metadata; additive extraction with semantic dedupe; md5(text) dedupe; **no UPDATE/DELETE events** | installed source |
| E7 | `search(filters=…)` requires ≥1 of user_id/agent_id/run_id; metadata operators supported | installed source |
| E8 | Qdrant 1.20.3 standalone on `127.0.0.1:6333` (task `QdrantServer`); collection `mem0` = fastembed BGE-small-en-v1.5 (384-d) + `Qdrant/bm25`, payload text key `data` | stack inspection |
| E9 | Local LLM `127.0.0.1:3030/v1`, model `deepseek-v4-flash`, **4-concurrent cap**; `mem0_local.get_memory()` at `C:\git\ad-hoc\mem0-install\mem0_local.py` | stack inspection |
| E10 | `pythonw.exe` present at `C:\git\ad-hoc\mem0-install\.venv\Scripts\pythonw.exe` | file check 2026-12-09 |
| E11 | **Double firing proven**: live `hooks.jsonl` shows the same event twice in the same millisecond (camel + Pascal keys registered); counts 108 user-prompt / 98 stop / 56 session-start / 8 flush | `logs\hooks.jsonl` |
| E12 | Live hooks file currently registers 8 keys, all invoking `python.exe` with a 3–6 s timeout; those windows linger 5–10 minutes | hooks file + user observation |
| E13 | `copilot sessions import` rejects a raw `events.jsonl` (needs a semantic-session header) ⇒ archive feeds the viewer, not CLI import | smoke test V7 |
| E14 | PowerShell 5.1: `$PSScriptRoot` is empty while parameter defaults are evaluated in `[CmdletBinding()]` scripts | reproduced |
| E15 | **Reference Bedrock client** in `C:\git\cc\pretoolhook`: `LlmReview.ps1` selects the Anthropic Messages dialect when the base URI ends `/anthropic` (or `/v1/messages`, or is `api.anthropic.com`), POSTs `{base}/v1/messages` with `x-api-key` + `anthropic-version: 2023-06-01`, a **top-level `system`**, a **required `max_tokens`**, and **no `seed`/`response_format`**; responses are read from typed `content[]` blocks. The tracked `config.json` defaults to `https://bedrock-runtime.us-east-1.amazonaws.com/anthropic` with `llm_second_opinion.enabled: false`; this PC's `config.local.json` currently points at `http://127.0.0.1:3030` (model `GLM-5.3`, no key). ⇒ the dialect is implemented and unit-tested there, but the Bedrock route is not the live path on this machine today (hence V15). | source inspection 2026-12-09 |
| E16 | mem0 2.2.1 ships both providers: `anthropic` → `AnthropicLLM` (official SDK; honours `config.anthropic_base_url` or `ANTHROPIC_BASE_URL`; sends `x-api-key` + `anthropic-version`, requires `max_tokens`) and `aws_bedrock` → `AWSBedrockLLM` (boto3/SigV4, `aws_region`). The stack's own llm section is `{"provider": "openai", "config": {"model": "deepseek-v4-flash", "openai_base_url": "http://127.0.0.1:3030/v1", "temperature": 0.1, "max_tokens": 2000}}` — `OpenAIConfig` honours `openai_base_url`, so **both dialects are the same mem0 mechanism with a different provider + base URL**. **Neither `anthropic` nor `boto3` is installed in the stack venv.** `mem0_local.load_config()` is public, so only the `llm` section has to be overridden. | fork + venv inspection |

---

## 6. Configuration surface

File `<data>\config.json` (data dir default `~\.mem0\vscode-copilot-plugin`, override `MEM0_CODE_DATA_DIR`). Precedence: defaults → file → env.

```jsonc
{
  "data_dir": "",
  "mem0_install": "C:\\git\\ad-hoc\\mem0-install",
  "python_exe": "",                  // default <mem0_install>\.venv\Scripts\python.exe (existence validated)

  "hook_coverage": "medium",         // full | medium | minimum   (install-time; Q4, Q15)
  "hook_python": "auto",             // auto | python | pythonw   (NEW — Q14)
  "copilot_memory": "enabled",       // enabled | disabled
  "warm_bridge": false,
  "bridge_port": 8791,
  "bridge_idle_minutes": 30,
  "bridge_fallback": true,

  "dedupe": 0,
  "dedupe_similarity_threshold": null,

  "user_id": "",
  "top_k": 5,
  "max_context_chars": 4000,
  "search_scope": "repo",            // repo | dir | mine
  "min_query_chars": 20,

  "on_demand_recall": { "enabled": true, "phrases": ["recall", "search memory", "what did we",
                                                     "last time", "previous session", "remember when"] },

  "archive": { "enabled": true, "compress": false, "retention_days": null },
  "exclude": { "reasoning_text": false, "tool_results": false, "injected_spans": true },
  "transcript_search_roots": [],     // NEW extra globs (R-TRA-01 step 4)

  "llm": {                          // NEW 2026-12-09 (R-LLM, Q16) — extraction only
    "provider": "auto",             // auto | stack | openai | anthropic | aws_bedrock
    "model": "",                    // empty = keep the stack's model
    "base_url": "",                 // empty = stack endpoint; local: http://127.0.0.1:3030/v1
                                     // company PC: https://bedrock-runtime.us-east-1.amazonaws.com/anthropic
    "api_key": "",                  // x-api-key for the anthropic transport
    "api_key_env": "MEM0_LLM_API_KEY",
    "aws_region": "us-east-1",      // aws_bedrock only
    "aws_profile": "",              // optional boto3 profile
    "max_tokens": 4096,
    "temperature": 0.1,
    "timeout_ms": 60000,
    "max_retries": 3,
    "concurrency": 1,
    "redact_home_paths": true,
    "allow_cloud_egress": false      // must be true for a non-loopback base_url
  },

  "backfill": { "batch_size": 1, "llm_concurrency": 1 },
  "eval": { "question_files": ["mini.jsonl", "full-50.jsonl"] }
}
```

---

## 7. Acceptance criteria

**Stage 1 — smoke (blocking, one command, exit code = gate):** install integrity; hook render matrix (single spelling, right interpreter); recall injection lands; capture round-trip into a scratch scope (`user_id=smoke-test`, deleted afterwards); reopen proof (viewer + `copilot --resume <id>` + session id surfaced); no-cloud audits; fault drills (Qdrant down, LLM down, worker kill, malformed JSONL); idempotency; latency budgets (enqueue ≤ 100 ms, cold recall ≤ 1.5 s, bridge ≤ 500 ms).

**Stage 2 — mini-eval (blocking):** 10–20 questions on live + Copilot-harness sessions; Recall@5 ≥ 0.70 (tuning signal); session-id accuracy reported.

**Stage 3 — full eval (blocking):** 177 backfilled sessions; 50 questions; Recall@5 ≥ 0.85; session-id accuracy ≥ 0.95; provenance present; project filtering correct; duplicate rate in every `dedupe` mode; model-comparison matrix (same questions, `.env` model swap).

---

## 8. Out of scope (recorded so the implementer does not build them)

1. Cloud-removal port for the Codex and Claude Code adapters → future fork **branch**.
2. "Dreaming": semantic consolidation, supersession, staleness.
3. Company-PC bulk import (manifest contract is frozen; the driver exists).
4. Local-harness **live** capture.
5. Per-prompt semantic recall (growth path behind the bridge).
6. Category filtering on search (accepted interface, empty result, documented gap).

---

## 9. Verification items

| # | Item | Method | Status |
|---|---|---|---|
| V1 | Which spellings a harness honours from one user-level file | register one spelling, emit marker | **RESOLVED by Q13** (camel = Copilot harness) |
| V2 | `additionalContext` actually lands in the model prompt | recall hook output + agent observation | open — smoke test |
| V3 | `agentStop` / `preCompact` payload shapes | dispatcher diagnostics | open — smoke test |
| V4 | Whether injected recall text appears in the transcript | diff transcript with/without injection | open |
| V5 | CLI honours user-level hooks outside prompt mode | CLI session + log check | open |
| V6 | Local harness supplies `transcript_path` | phase-2 | n/a |
| V7 | `copilot sessions import` round-trip | smoke test | **RESOLVED: not usable for raw archives** |
| V8 | VS Code setting that disables built-in Copilot Memory | settings search | open |
| V9 | Local-harness context injection | phase-2 | n/a |
| V10 | import creates forked vs identical id | blocked by V7 | **BLOCKED** |
| V11 | **NEW:** which of the three transcript locations each session type uses (E3) | inspect 5 sessions of each kind; assert resolver order | open — TC-PAR-09 |
| V12 | **NEW:** `pythonw.exe` hook round-trip (stdin payload in → JSON out) | installer self-test, then one real event | open — TC-PYW-04/05 |
| V13 | **NEW:** single-fire proof after reinstall (one `hooks.jsonl` line per event) | reload VS Code, run one turn, count | open — TC-HST-05 |
| V14 | **NEW:** corporate endpoint policy permits `pythonw.exe` | one smoke run on the company PC | open |
| V15 | **NEW:** Bedrock round-trip — one real extraction with `llm.base_url` set to the Bedrock `/anthropic` route (auto-detected), recording dialect, latency and token usage | `doctor --llm`, then a scratch-scope capture | open — TC-LLM-09 |
| V16 | **NEW:** redaction proof — a transcript containing a fake key produces an outbound body with no key material | fake `/anthropic` server records the request | open — TC-LLM-07 |
| V17 | **NEW:** egress guard — a non-loopback base URL without `allow_cloud_egress` is refused at config load | unit test | open — TC-LLM-03 |

---

## 10. Interview log — every question, the options offered, and the answer taken

Format: **context** → options (value / downside) → **decision** → consequence. Letters refer to the option ordering as presented to the user. Twelve questions were settled in the original interview (2026-12-07/08); Q13 and Q14 were settled 2026-12-09; Q15 is open with a recorded default.

---

### Q1 — Where does the product code live? (ADR-001)

**Context.** The upstream monorepo ships a shared core (`integrations/agent-plugin-core/python/`) plus thin per-host plugins, each with a *generated copy* of the core. No VS Code plugin exists. The core talks to the Mem0 cloud; we run a local stack, so transport functions must be swapped — without editing upstream files, because the fork will be pulled over time.

| Opt | What | Value | Downside |
|---|---|---|---|
| A | Separate repo `mem0-companion` + vendored core refreshed by a script + scripted patch | Zero merge conflicts by construction; own git history; matches the official pattern | Vendored snapshot; upstream fixes arrive on re-sync; small build tooling |
| B | Untracked sibling folder inside the mem0 clone | One tree; closest to the official recipe | No version control; `git clean` destroys it; would edit upstream files |
| C | Fork the repo, commit on a branch | Literal compliance; native tooling | Reintroduces the merge pain we are avoiding |
| D | Scripts inside the mem0-install folder | Colocated with the stack | An operational install folder is not a product repo |

**Decision: A.** Source of vendoring later moved to the user's own fork `C:\git\github\mem0-oss` without changing the decision.

---

### Q2 — Where does provenance live? (ADR-002)

**Context.** `add(metadata=…)` deep-copies metadata onto every extracted fact; identity fields are stripped; `search(filters=…)` supports metadata operators. The user requires "when mem0 saves facts it also saves provenance — e.g. session ids — so I can reopen the chat".

| Opt | What | Value | Downside |
|---|---|---|---|
| A | Hybrid: provenance in Mem0 metadata **and** a local SQLite registry as the authoritative map | Meets the literal requirement; filterable; survives dedup/merge/updates; answers "everything from session X" | Two stores to reconcile; extra backup target |
| B | Metadata only | Simplest | `update()` replaces payloads; hash-dedup hides extractions; no recovery |
| C | Registry only | Lean Mem0 records | Requirement unmet — recall returns bare facts |
| D | Provenance inside the memory text | Zero infrastructure | Pollutes embeddings/extraction; brittle; forbidden by the source doc |

**Decision: A.**

---

### Q3 — What does "reopen the chat" mean? (ADR-003)

**Context.** `copilot --resume <id>` exists; a programmatic VS Code deep link by session id is **unverified**; VS Code sessions can vanish (observed).

| Opt | What | Value | Downside |
|---|---|---|---|
| A | Tiered: guaranteed local transcript viewer + best-effort live `--resume` | Guaranteed verified path; survives session loss; works for imported sessions | Two UX tiers; we own the viewer |
| B | VS Code native only | Zero extra UI | Unverified link; sessions vanish |
| C | CLI resume only | One mechanism | TUI not VS Code; import identity unproven |
| D | All mechanisms in v1 | Maximal | Scope explosion; unverified pieces |

**Decision: A, with the user's rider:** the **session id must appear in the output** so the user can run `copilot --resume <id>` by hand. Local-harness sessions are exempt from the id requirement.

---

### Q4 — Which hook events are wired? (ADR-004)

**Context.** `sessionStart` and `userPromptSubmitted` can inject context. Upstream plugins wire 8–9 events because hooks are their only seam; here the transcript is already on disk, so per-tool hooks are pure tax (~300 ms/call).

| Opt | What | Value | Downside |
|---|---|---|---|
| A | The P0 four events → one dispatcher, user-level file | Full recall + capture with few invocations; no per-tool tax; coexists with the user's own hooks | The prompt fast path must be genuinely fast |
| B | Minimal two (`sessionStart` + `agentStop`) | Cheapest | No mid-session trigger; generic first query |
| C | Full upstream parity (8–9 events) | Maximal telemetry | Per-tool-call Python tax forever; redundant |
| D | Repo-level `.github/hooks/` | Per-repo commit | Contradicts all-workspaces scope; disabled in prompt mode |

**Decision: A, as a knob:** `hook_coverage: full | medium | minimum` (default `medium` = A; `full` = C; `minimum` = B), plus `copilot_memory: enabled | disabled`.
**Note (2026-12-09):** the *spellings* half of A is superseded by Q13 — one spelling, not two.

---

### Q5 — What content feeds extraction? (ADR-005)

**Context.** `events.jsonl` is a complete stream (tool args+results, fileEdits, errors, summaries, compaction checkpoints) — strictly richer than hook payloads.

| Opt | What | Value | Downside |
|---|---|---|---|
| A | Transcript is the only capture source; hooks only signal *when* | Richest input; zero per-tool cost; same source as the viewer; cursor idempotency; subagents/compaction free | We own a parser for a preview-format file |
| B | Hook payloads only | Simplest; upstream behaviour | Loses tool outcomes already on disk |
| C | Merge both | Completeness | Two paths to reconcile |
| D | `session-store.db` tables | Structured | `assistant_response` often NULL; no tool details; lock risk |

**Decision: A,** on condition that switching to the Copilot CLI keeps working (satisfied: same harness, same store).

---

### Q6 — Archive now or later? (ADR-006)

| Opt | What | Value | Downside |
|---|---|---|---|
| A | Archive from day 1, incrementally, inside the worker | Immune to session loss; the guaranteed reopen path always has content | One more component; trivial I/O |
| B | No archive | Zero work | Memories point at dead transcripts; guaranteed path breaks |
| C | Only at compact/shutdown | Less I/O | A crash loses exactly the tail that matters |
| D | Manual export | User control | Contradicts automatic capture |

**Decision: A.**

---

### Q7 — Duplication and the recall echo loop (ADR-007)

**Context.** Fact A is recalled → restated in a new chat → re-saved → snowball. Built-ins: semantic dedupe at extraction, `linked_memory_ids`, md5 dedupe, **no UPDATE/DELETE**, no consolidation. Local model quality is unmeasured, not known-weak.

| Opt | What | Value | Downside |
|---|---|---|---|
| A | Deterministic guards now (strip injected spans, echo rule, echo test); semantics later | Kills the loop regardless of model quality; measurable | Paraphrase drift only measured until "dreaming" |
| B | Trust built-ins, measure, decide later | Zero code | No visibility without the echo test |
| C | Full semantic dedup now | Best possible dedupe | That *is* the dreaming project; risky merges |
| D | Exclude assistant messages | Kills the echo source | Discards the highest-value content |

**Decision (refinement): a `dedupe` knob 0–100, default 0 (= B).** Bands: 1–39 guards; 40–79 near-duplicate scan that **marks** (never deletes); 80–100 merge-and-tombstone. Duplicate rate reported in all modes.

---

### Q8 — Runtime architecture for recall latency (ADR-008)

**Context.** Hooks are fresh processes; full mem0 import is seconds; fastembed load ~1 s; Qdrant REST is ms; the first-prompt search runs once per session.

| Opt | What | Value | Downside |
|---|---|---|---|
| A | Cold minimal-import path (fastembed + Qdrant REST, never mem0) ~1–1.5 s once per session | No new infrastructure; graceful failure | Once-per-session latency; a second search path to maintain |
| B | Warm bridge daemon from day 1 | ~300–500 ms every time | An always-on component |
| C | MCP-only (model decides to search) | No hook cost | Recall is not automatic — rejected by the source doc |
| D | Bridge + per-prompt semantic recall | Richest | Most expensive; noisy injection |

**Decision (refinement): implement A and B, selected by `warm_bridge` (default false); plus on-demand recall** — trigger phrases in the prompt hook and agent-initiated search through the existing `mem0-local` MCP tool.

---

### Q9 — Identity and project scoping (ADR-009)

**Context.** Upstream has a personal lane (`user_id`) and a project lane (`agent_id`); OSS has no server-side split, so emulating it costs 2× LLM calls against a 4-concurrent cap. Existing local data is `user_id=frank`.

| Opt | What | Value | Downside |
|---|---|---|---|
| A | Two lanes, full parity | Architectural parity; future sharing | Double extraction cost; heavier filters |
| B | Single lane `user_id=frank`, project identity in metadata, one extraction pass | Half the LLM cost; consistent with existing data; project-aware retrieval via metadata | No hard isolation; repo/dir/mine approximate |
| C | Project lane only | Clean projects | Personal facts scattered |
| D | One global pool | Simplest | No project awareness |

**Decision: B.**
**Addendum (hard):** strictly local, no cloud Mem0 requests; vendor patch removes platform code; telemetry neutered; same treatment for the Codex/Claude-Code adapters later.

---

### Q10 — Installation and runtime (ADR-010)

| Opt | What | Value | Downside |
|---|---|---|---|
| A | One `install.ps1` reusing the mem0-install venv | One command per machine; no dependency duplication; embedder stays in sync | Coupled to the stack layout (configurable paths mitigate) |
| B | Own uv venv | Isolation | Duplicated stack; embedder drift risk |
| C | Manual documentation | Flexibility | Snowflake machines |
| D | VS Code extension (vsix) | UX | Needless TS layer; sideload friction |

**Decision: A + an agent-readable `Installation.md`** documenting every script variable so a target machine's agent can install from the two files alone.

---

### Q11 — Phase-2 constraints locked into the phase-1 schema (ADR-011)

| Opt | What | Value | Downside |
|---|---|---|---|
| A | Lock all five constraints now and rehearse on this PC's 33 + 144 sessions | Phase 2 = parsers + driver on frozen contracts; local corpus is a truth-checkable rehearsal | ~a day of schema discipline |
| B | Lock constraints, company-PC scope only | Less work now | Skips the perfect rehearsal corpus |
| C | Lock only `origin` + `parser_version` | Minimal | Registry re-key and archive re-home later |
| D | Defer everything | Fastest now | A schema rewrite at phase 2 |

**Decision: A.** The five: composite registry key; origin-scoped archive paths; parser registry + version; recency on `session_start`; bundle manifest + batch driver.

---

### Q12 — Acceptance criteria (ADR-012)

| Opt | What | Value | Downside |
|---|---|---|---|
| A | Full target metrics now (30–100 questions) | Strongest signal | 33 sessions cannot support question diversity |
| B | Smoke only | Fast | No quality signal until after backfill |
| C | Staged: smoke → mini-eval → full eval riding the backfill | Right-sized rigor; cheap fixes early | Three gates to run |
| D | Manual checklist | Simple | Not rerunnable |

**Decision: A+B+C merged** — staged suite **plus** the full eval, with the backfill program in phase 1 so the eval has data: 177 sessions, **50 questions** (user: "100 takes too long").

---

### Q13 — Which spelling of each hook event is registered? (2026-12-09, NEW — supersedes the "both spellings" part of Q4)

**Context.** The v1 installer registered both alias spellings (`sessionStart` **and** `SessionStart`, etc.) because the plan was to support the Copilot harness and the legacy Local harness from one file. Reality on this machine: the Copilot harness honours **both**, so every event fires twice — proven in `logs\hooks.jsonl` (identical timestamp, one camel line, one Pascal line), and each firing spawns its own `python.exe`, i.e. its own console window. The Copilot harness and the CLI share the same hook vocabulary (E5); the Local harness is a phase-2 live target that is out of scope and only parsed for backfill.

| Opt | What | Value | Downside |
|---|---|---|---|
| A | **Register camelCase only** (the Copilot harness spelling); keep Pascal payload tolerance in the dispatcher | Halves spawns; no duplicate captures; one clear contract; matches the stated goal ("capture the session for the Copilot harness, same as Copilot CLI") | Local-harness live capture needs a separate renderer later (it was already out of scope) |
| B | Register PascalCase only | One key per event | Wrong vocabulary for the actual host — recall/capture would not fire |
| C | Keep both spellings, dedupe inside the dispatcher (lock file / idempotency token) | Preserves both hosts | Still pays double process spawn and double window; complexity in the hot path; masks the real fix |
| D | Runtime self-probe: register both, detect which fires, rewrite the file | Self-healing | Requires a mutation of the hooks file at runtime; slow convergence; still double-fires during the window |

**Decision: A.**
**Consequences.** `len(hooks)` becomes 2/4/8 for minimum/medium/full. `install.py` keeps the legacy table only as documentation. Dispatcher keeps dialect sniffing so pasted/legacy payloads still route (R-HST-04). Tests TC-HST-* pin the new contract.

---

### Q14 — Which interpreter runs the hook commands on Windows? (2026-12-09, NEW)

**Context.** Hook commands currently start `python.exe`. `python.exe` is a **console-subsystem** binary, so when a GUI host (VS Code/Electron) or a detached CLI spawn starts it without an inherited console, Windows allocates a new console and hands it to Windows Terminal — the visible window. The window closes only when **every** process attached to that console exits; with capture retries when the local LLM is unavailable, that can be minutes (user observed 5–10). The harness's 3–6 s timeout only kills the process it launched.

| Opt | What | Value | Downside |
|---|---|---|---|
| A | **Windows → sibling `pythonw.exe`; other platforms unchanged** | Windows: no console is ever allocated, so no window — regardless of which child is slow. POSIX behaviour untouched. Zero dependency change (same venv) | `sys.stdout/stderr` may be `None` ⇒ guards needed; startup errors become invisible ⇒ installer self-test required; endpoint policy may block it ⇒ fallback knob |
| B | Keep `python.exe`, suppress the window from inside Python | No interpreter change | Impossible: the console is allocated by the OS before our code runs, and the harness owns the spawn flags |
| C | Wrap the command in a hidden launcher (`wscript`/`.vbs`/`.cmd` with `start /b`) | Works without touching the interpreter | Extra moving part; quoting hazards; the wrapper is itself a console process |
| D | Move hook work into the always-on bridge and make hooks trivial | Ideal long-term | Still spawns *something* per event; large redesign; not needed to fix the symptom |

**Decision: A**, with three guardrails the user did not have to ask for but the decision requires: (1) `hook_python: auto|python|pythonw` escape hatch, (2) existence check + loud fallback, (3) installer round-trip proof through the chosen interpreter, plus `None`-stream guards in code (R-PYW-04/05).

---

### Q15 — Should `hook_coverage` take effect at runtime? (OPEN — non-blocking)

**Context.** Today `hook_coverage` is read only when rendering the hooks file. Editing `config.json` changes nothing until the installer re-renders and VS Code reloads.

| Opt | What | Value | Downside |
|---|---|---|---|
| A | Keep install-time only (current) | Simple, predictable; the hooks file is the single source of truth | Editing config silently does nothing until a re-render |
| B | Runtime-effective: dispatcher honours coverage (post-tool/trigger events already registered are ignored when the config says `medium`) | Config edit works immediately | Requires registering the superset *and* ignoring events — which is exactly the double-spawn cost we are removing |
| C | Installer watches `config.json` and re-renders automatically | Truly one-place config | A background watcher that rewrites a harness file |

**Default until the user answers: A** — implement install-time only, keep `hook_coverage` in `config.json` as the recorded intent, and have `status` warn when the live hooks file disagrees with the config. This is the only open question; it does **not** block any build step.

---

### Q16 — Which LLM does extraction use, and how does AWS Bedrock fit? (2026-12-09, NEW)

**Context.** Extraction (turning a transcript into facts) is the only place the adapter needs an LLM. Today it is the stack's OpenAI-compatible endpoint `http://127.0.0.1:3030/v1` (model `deepseek-v4-flash`, 4-concurrent cap). The user wants AWS Bedrock as an alternative, pointing at `C:\git\cc\pretoolhook` as a project that already calls it daily: `"base_uri": "https://bedrock-runtime.us-east-1.amazonaws.com/anthropic"`.

**What that reference actually implements** (evidence E15): a dialect switch on the base URI; `/anthropic` ⇒ POST `{base}/v1/messages`, headers `x-api-key` + `anthropic-version: 2023-06-01`, top-level `system`, required `max_tokens`, **no** `seed`/`response_format`, response text read from typed `content[]`; anything else ⇒ `{base}/v1/chat/completions` with `Authorization: Bearer`. Its tracked config points at the Bedrock route but the feature flag is off, and this PC's local override points at `:3030` — so the code path is tested there, the Bedrock endpoint is not the live path here today (V15 verifies it).

**What mem0 gives us** (evidence E16): a native `anthropic` provider that accepts `anthropic_base_url` (the official SDK then produces exactly the reference's wire format) and a native `aws_bedrock` provider (boto3 + SigV4). Neither SDK is installed in the stack venv, and `mem0_local.load_config()` lets us override only the `llm` section.

| Opt | What | Value | Downside |
|---|---|---|---|
| A | **Provider block in config; reuse mem0's providers** — `auto` detects the dialect from `base_url` (`stack` untouched, `openai` for `:3030`/gateways, `anthropic` for the Bedrock `/anthropic` route, `aws_bedrock` for SigV4); non-loopback bases require `allow_cloud_egress` | No hand-rolled HTTP; both URL types and both auth models covered; mem0 keeps its extraction/dedupe pipeline; testable against a fake local server serving both dialects | One optional SDK must be installed into the stack venv; three transports to document |
| B | Hand-roll an HTTP client replicating the PowerShell logic | No new SDK | We would have to reimplement mem0's extraction, existing-memory context and result parsing, or hack `LLMBase` — duplication and drift |
| C | Shell out to the PowerShell project for extraction | Reuses a working script | PowerShell dependency, no POSIX, poor error mapping, no usage/token data, prompt passing is awkward |
| D | Put a local proxy (LiteLLM) in front and keep the adapter unchanged | Adapter stays simple | Another always-on service to babysit; an extra hop between the token and the model |

**Decision: A.**

**User clarification (2026-12-09), folded into the decision:** both URL types must work from the same code. Therefore `llm.provider` defaults to **`auto`**, which detects the dialect from `llm.base_url` using the reference client's rules (`/anthropic`, `/anthropic/v1`, `/v1/messages`, `api.anthropic.com` → Anthropic Messages; anything else → OpenAI-compatible chat-completions; empty → the stack endpoint). The local PC keeps `http://127.0.0.1:3030/v1`; the company PC gets the Bedrock `/anthropic` base. Explicit `provider` values remain available to override detection.

**Consequences.** New module `mem0_adapter/llm_provider.py` (§22 of the design); config block above; the installer gains `-LlmBaseUrl`/`-LlmProvider` and an optional SDK install step; `doctor --llm` for verification; failure reasons `llm-auth`/`llm-throttled`/`llm-timeout`/`llm-unavailable`/`llm-provider-missing`; **embeddings and recall never leave the machine** (R-LLM-02).

**Privacy consequence, stated once and enforced by tests:** with a Bedrock provider enabled, the normalized conversation *and the up-to-10 similar existing memories that mem0 passes to the extraction prompt* are sent to that endpoint. That is why the opt-in flag exists, why redaction runs first, and why the local provider remains the default.

---

## 11. Traceability

| Requirement group | Decisions | Design sections | Test IDs |
|---|---|---|---|
| Capture | Q4, Q5, Q8 | §6, §7, §8, §9 | TC-DIS, TC-TRA, TC-PAR, TC-NRM, TC-CAP |
| Recall | Q3, Q8 | §12 | TC-REC, TC-OND, TC-BRG |
| Provenance / reopen | Q2, Q3, Q9 | §11, §14 | TC-PRV, TC-MCP, TC-VIW |
| Archive | Q6 | §10 | TC-ARC |
| Backfill | Q11, Q12 | §15 | TC-BKF |
| Dedupe / echo | Q7 | §13 | TC-DDP |
| No-cloud | Q9 addendum | §4, §5 | TC-NET, TC-SEC |
| Config / install | Q4, Q10, Q15 | §16, §17 | TC-CFG, TC-INS |
| Hook spelling | Q13 | §6.1–6.2 | TC-HST |
| Windows interpreter | Q14 | §6.3–6.6 | TC-PYW |
| Portability | Q14 | §6.3, §16 | TC-XPL |
| Observability | Q3, Q13, Q14 | §3, §19 | TC-DIS-07/08, TC-INS-09 |
| Acceptance | Q12 | §18 | TC-EVL, TC-SMK, TC-FLT, TC-PER |
| Extraction LLM / Bedrock | Q16 | §22 | TC-LLM, TC-NET-07 |

---

## 12. Change log against v1

| Date | Change |
|---|---|
| 2026-12-07/08 | v1: 12 interview decisions, requirements, acceptance staged. |
| 2026-12-08 | Fork moved to `fghxu/mem0`; local-swap/telemetry patch specified; V7 resolved (CLI import rejected). |
| 2026-12-09 | **v2 (this document).** Q13: one spelling per event. Q14: `pythonw` on Windows + guards + self-test + fallback. New requirements: transcript location variants (R-TRA-01..04), hook spelling (R-HST), platform behaviour (R-PYW/R-XPL), observability (R-OBS). Q15 opened (non-blocking, default A). Test plan expanded to 170 cases incl. TC-HST/TC-PYW/TC-XPL/TC-SEC. |
| 2026-12-09 | **Q16 added:** extraction LLM provider abstraction with AWS Bedrock, default remains the local stack; requirements R-LLM-01..10; hard-constraint 1 amended (no cloud **Mem0**; a remote LLM only as an explicit opt-in); config `llm` block; verification V15–V17; test plan extended with TC-LLM-01..15 + TC-NET-07 (186 total). **Q16 clarified:** provider defaults to `auto` and detects the dialect from `base_url` (reference-client rules), so one code path serves both the local `:3030` OpenAI-compatible URL and the company Bedrock `/anthropic` URL. |
