# FIX DESIGN — companion capture end to end (2026-12-11)

**Status:** proposed (only F9 is implemented in this change; everything else is a plan).
**Source of the defect list:** [PROBLEM-STATE.md](./PROBLEM-STATE.md) (transcribed from the
target PC's handoff brief).
**Reproduction:** on this PC, 2026-12-11 18:28 local — see §1.
**Executable cases:** [SMOKE-TESTS.md](./SMOKE-TESTS.md) (165 cases, gates, fixtures, agent prompt).
**Authority for prior decisions:** `docs/handoff-2026-12-09/SPEC.md` (Q13, one camelCase hook key
per event), `docs/update_install.md` (F5, legacy VS Code Local is backfill-only),
`docs/handoff-2026-12-10/*` (pythonw/console constraints).

---

## 0. TL;DR

Three defects explain every symptom in the brief, and they compound:

1. **The payload dialect is never normalized.** VS Code Copilot sends `sessionId` /
   `transcriptPath`; the whole companion pipeline reads `session_id`. Every modern hook event is
   recorded as `unknown-session`, and the flush worker returns `no-session-id` without ever
   touching the prepared packet.
2. **The hook process and the worker use two different data directories.** The dispatcher writes
   `evidence.sqlite3` under `~/.mem0/vscode-copilot-plugin` (config default) while
   `hook_runner`/`memory_core.data_dir()` write `pending/` and `flush-worker.log` — and start the
   worker with `MEM0_CODE_DATA_DIR` — under `~/.mem0/mem0-plugin`. Even with a correct session id,
   the worker opens the wrong evidence DB and finds no packet.
3. **A `prepared` flush is never reaped.** `has_inflight_flush()` treats `prepared` as in-flight
   forever, so one worker that dies (or never finds its packet) permanently blocks every later
   periodic/idle/session-end flush for that session.

The remaining reported items are narrower: full-coverage actions rendered by `install.py` are not
accepted by the dispatcher, scheduling is gated on the legacy `api_key()`, the non-stack LLM path
still imports the stack bootstrap (where a loopback `check_llm()` lives), `llm.api_key_env` is not
validated as a variable name, and provenance/`memory_sources` do not expose `source_agent` or a
title. Bedrock `temperature` is a two-line provider fix in the mem0 fork (implemented, §4 F9).

**New in this revision (requested 2026-12-11 18:40):** F10 adds an MCP invocation audit log so every
`mem0-local` / `mem0-companion` tool call can be correlated with the agentic chat. It is a design
addition, not yet implemented.

---

## 1. Reproduction on this PC

### 1.1 Live installation (read-only)

Measured against the real `%USERPROFILE%\.mem0` tree on this PC; nothing was modified.

| Probe | Result |
|---|---|
| `vscode-copilot-plugin\evidence.sqlite3` events | `unknown-session` **160**, `install-self-test` 57, one real session 33 |
| `vscode-copilot-plugin\evidence.sqlite3` flushes | **5** rows, all `status='prepared'`, `attempts=0`, oldest 2026-12-09T02:59Z |
| `vscode-copilot-plugin\provenance.db` | **0** sessions, **0** memories |
| `vscode-copilot-plugin\archive-index.db` | **0** conversation rows |
| `mem0-plugin\pending\*.json` | **17** files (pre-compact + idle), payloads carrying `sessionId` |
| `mem0-plugin\flush-worker.log` | repeated `{"reason": "no-session-id", "status": "error"}` |
| `logs\hooks.jsonl` (today) | camelCase: `{"sessionId", "timestamp", "cwd", "prompt"}` / `{"sessionId", …, "transcriptPath", "stopReason"}` |
| `logs\hooks.jsonl` (2026-12-11 05:14) | snake_case + `hook_event_name: "Stop"` — the legacy dialect still occurs |

This is the brief's picture exactly, with different counts: evidence in one directory, jobs and
worker in another, zero provenance, flushes stuck at `prepared`.

### 1.2 Controlled reproduction (temp HOME, real hook commands)

[`repro_handoff.py`](./repro_handoff.py) runs the installed dispatcher as a subprocess with a temp
`USERPROFILE`/`HOME`, a synthetic `~/.copilot/session-state/<sid>/events.jsonl`, and the real
camelCase payloads (session-start, user-prompt, `flush --reason pre-compact`).

Observed:

```
worker last    : {"reason": "no-session-id", "status": "error"}
evidence       : [{"session_id": "unknown-session", "n": 2}]
flushes        : [{"status": "prepared", "session_id": "unknown-session", "attempts": 0}]
pending(cfg)   : 0   pending(wrong): 1
worker log dir : mem0-plugin (wrong)
provenance     : 0 sessions / 0 memories
archive conv   : 0
```

### 1.3 Control run (the two intended fixes applied at the call site)

Same script, same transcript, but the payload uses the canonical `session_id` and the dispatcher
and worker share one data dir (`MEM0_CODE_DATA_DIR=<config dir>`); the LLM seam is a fake memory so
the test is offline.

```
pending        : ["8fe869a8a5fff865c24bf881-48f09a57.json"]
worker         : {"status": "semantic-succeeded", "memory_count": 2, "memory_ids": ["mem-1","mem-2"]}
flushes        : [{"status": "semantic-succeeded", "session_id": "11111111-…", "attempts": 0}]
provenance     : 1 session (source_agent=copilot-harness, cursor=606)
memories       : mem-1, mem-2 linked to the session
archive conv   : 1
memory_sources : source_agent=None, workspace_path="C:\\git\\mem0-companion", host="vscode"
```

The control proves the acceptance path is reachable with (a) a canonical session id and (b) one
data directory. It also exposes the F7 gap: `source_agent` is stored in the registry but not
returned by `memory_sources`, and there is no title.

### 1.4 What this proves, and what it does not

* Proves the two stacked root causes and the stuck-packet mechanism on this machine.
* Proves the acceptance shape (completed flush → provenance → archive → memory join).
* Does **not** exercise Bedrock (this PC has no AWS credentials) and does not exercise the
  target's `local_stack.py::check_llm`; F6 is a design fix, verified by unit tests with a stub
  stack module.
* Does not prove the `sessionEnd`/full-coverage payload keys (never registered on this PC); F4
  includes a payload-probe step before enabling full coverage.

---

## 2. Root causes

| ID | Symptom in the brief | Root cause | Anchor |
|---|---|---|---|
| RC-1 | `no-session-id`, all evidence under `unknown-session` | Payload is never canonicalized: `sessionId`/`transcriptPath` are ignored by `_session_id`, `dispatcher.run`, `hook_runner.hand_off_flush`, and the worker's wait loop. | [`dispatcher.py:196`](../../adapter/mem0_adapter/dispatcher.py#L196), [`memory_core.py:1257`](../../adapter/core/memory_core.py#L1257), [`hook_runner.py:170`](../../adapter/core/hook_runner.py#L170), [`flush_worker.py`](../../adapter/core/flush_worker.py) |
| RC-2 | pending/logs in `mem0-plugin`, evidence/registry in `vscode-copilot-plugin` | Two defaults: `config.DEFAULT_DATA_DIR_NAME = "vscode-copilot-plugin"` vs `configure_harness(name)` → `"<name>-plugin"`; the rendered hooks pass no data dir, so `hook_runner` uses `memory_core.data_dir()` (`~/.mem0/mem0-plugin`) while the dispatcher's `EvidenceStore` uses `cfg.data_dir`. The worker inherits the wrong `MEM0_CODE_DATA_DIR`. | [`config.py:27`](../../adapter/mem0_adapter/config.py#L27), [`memory_core.py:40`](../../adapter/core/memory_core.py#L40), [`memory_core.py:481`](../../adapter/core/memory_core.py#L481), [`hook_runner.py:97`](../../adapter/core/hook_runner.py#L97), [`install.py:103`](../../adapter/mem0_adapter/install.py#L103) |
| RC-3 | 3 flushes stuck at `prepared` | `prepared` counts as in-flight forever (`has_inflight_flush`), and nothing reconciles a packet whose worker died or looked in the wrong DB. The dispatcher also pre-prepares the packet, so a failed handoff leaves a permanent blocker. | [`memory_core.py:917`](../../adapter/core/memory_core.py#L917), [`memory_core.py:797`](../../adapter/core/memory_core.py#L797), [`dispatcher.py`](../../adapter/mem0_adapter/dispatcher.py) (flush branch) |
| RC-4 | `install.py` renders `session-end` but the dispatcher rejects it | `COVERAGE_EVENTS["full"]` contains `post-tool-use`, `subagent-start`, `subagent-stop`, `session-end`; `dispatcher.ACTIONS` has none of them. | [`install.py:52`](../../adapter/mem0_adapter/install.py#L52), [`dispatcher.py:46`](../../adapter/mem0_adapter/dispatcher.py#L46) |
| RC-5 | "idle/periodic scheduling checks the legacy `api_key()`" | `schedule_periodic_checkpoint`/`schedule_idle_flush` return False when `api_key()` is empty. The local swap masks it with a sentinel, but any path that binds the original function (or a non-vendored install) silently never schedules. | [`hook_runner.py:199`](../../adapter/core/hook_runner.py#L199), [`hook_runner.py:224`](../../adapter/core/hook_runner.py#L224), [`local_swap.py:500`](../../adapter/mem0_adapter/local_swap.py#L500) |
| RC-6 | companion Bedrock blocked by "loopback LLM"; `api_key_env` is a token | `_build_memory` always calls `_stack_base`, which hardcodes `from mem0_local import load_config`; a stack whose loader/factory enforces loopback blocks every provider. `llm.api_key_env` is never validated as an env-var name, so a token is silently used as a lookup key (and `resolve_key` logs the *name*, not the value). | [`llm_provider.py:224`](../../adapter/mem0_adapter/llm_provider.py#L224), [`llm_provider.py:363`](../../adapter/mem0_adapter/llm_provider.py#L363), [`config.py:259`](../../adapter/mem0_adapter/config.py#L259), [`llm_provider.py:183`](../../adapter/mem0_adapter/llm_provider.py#L183) |
| RC-7 | `memory_sources` does not identify harness/title/location | `session_for_memory` does not select `source_agent`/`title`; the registry has no title; `capture` only links `ADD` results and hardcodes `source_agent="copilot-harness"`. | [`provenance.py:226`](../../adapter/mem0_adapter/provenance.py#L226), [`conversation_mcp.py:170`](../../adapter/mem0_adapter/conversation_mcp.py#L170), [`capture.py:333`](../../adapter/mem0_adapter/capture.py#L333) |
| RC-8 | Bedrock rejects `temperature` | mem0's Bedrock LLM always puts `temperature` into Converse `inferenceConfig` and the Anthropic `InvokeModel` body. | fixed in `mem0-oss` §4 F9 |
| RC-9 | evidence DB polluted with `install-self-test` (57 rows here) | `install.self_test_hook` runs the real dispatcher without a temp data dir. | [`install.py`](../../adapter/mem0_adapter/install.py) `self_test_hook` |
| RC-10 | (latent) recall envelope could use the wrong dialect | `sniff_dialect` treats `stop_hook_active` as a local-harness marker, but VS Code Copilot also sends `stop_hook_active: false`. Harmless for `stop` today (no output) but wrong once `postToolUse` maps `toolUseId` → `tool_use_id`. | [`dispatcher.py`](../../adapter/mem0_adapter/dispatcher.py) `sniff_dialect` |

---

## 3. Design principles

1. **One canonical payload at one boundary.** Normalize `sessionId`/`transcriptPath` (and the
   tool/subagent keys) exactly once, in `dispatcher.run`, before logging, evidence, scheduling,
   handoff, or worker scheduling. Keep the original keys for legacy/log fidelity.
2. **One data directory, derived from config.** `cfg.data_dir` is the only authority. The
   dispatcher exports it as `MEM0_CODE_DATA_DIR` for the entire process tree (hook → worker), and
   the harness name never decides a path.
3. **Single writer for flush packets.** The worker owns `prepare_flush`; the dispatcher only
   inspects (`has_unflushed_events`) and enqueues. A packet can always be completed or abandoned.
4. **Every terminal state is terminal.** `no-session-id` is not retryable; a stale `prepared`
   packet is reaped; a failed worker increments attempts until `gave-up`.
5. **Adapter boundary over registration.** Never re-register PascalCase hook keys (R-HST-01);
   fix payload handling and action routing instead.
6. **No secrets in messages.** Validation and logs must never echo `llm.api_key` or
   `llm.api_key_env` values; report only "configured/unset/invalid-name".

---

## 4. Fix workstreams

### F1 — Canonicalize the payload once (P0, fixes RC-1, RC-10)

**New module** `adapter/mem0_adapter/payload.py`:

```python
CAMEL_TO_SNAKE = {
    "sessionId": "session_id",
    "transcriptPath": "transcript_path",
    "hookEventName": "hook_event_name",
    "lastAssistantMessage": "last_assistant_message",
    "initialPrompt": "initial_prompt",
    "toolName": "tool_name",
    "toolInput": "tool_input",
    "toolResponse": "tool_response",
    "toolUseId": "tool_use_id",
    "durationMs": "duration_ms",
    "agentId": "agent_id",
    "agentType": "agent_type",
    "agentTranscriptPath": "agent_transcript_path",
    "stopReason": "stop_reason",
}

def canonicalize(payload: dict) -> dict:
    """Return a copy with snake_case aliases added.

    A non-empty snake_case key wins; an absent, None or empty-string alias is filled
    from the camelCase key (a stale empty snake value must not hide a valid id).
    """
    out = dict(payload)
    for camel, snake in CAMEL_TO_SNAKE.items():
        if camel in payload and out.get(snake) in (None, ""):
            out[snake] = payload[camel]
    return out
```

* Call it at the **top of `dispatcher.run`**, before `log_payload` and before any branch. This
  covers in-process callers and the CLI. The raw camelCase keys remain in the payload, so
  `logs/hooks.jsonl` still records the original shape and the legacy snake_case path is untouched
  (idempotent additive alias).
* Fix `sniff_dialect`: local iff `hook_event_name` is present and starts uppercase, or
  `tool_use_id` is present **and** `sessionId` is absent. Do not classify on `stop_hook_active`.
* Defense in depth (optional, separate vendor sync): upstream `memory_core._session_id` and
  `hook_runner.hand_off_flush` read `session_id` **or** `sessionId`, so any future entry point
  that forgets to canonicalize still works. This requires a `mem0-oss`
  `integrations/agent-plugin-core` change + `scripts/sync_core.py` re-vendor; keep it out of the
  P0 patch so the vendor-drift gate stays untouched.

**Tests:** `tests/unit/test_payload.py` (map, idempotence, existing snake wins, unknown keys
preserved); `tests/unit/test_dispatcher.py` camelCase session-start/user-prompt/stop/flush record
the real id and not `unknown-session`; dialect sniff with `stop_hook_active` stays `copilot`.

### F2 — One data directory end to end (P0, fixes RC-2)

* In `dispatcher.main`, immediately after `cfg = load_config_safe()`:

```python
os.environ["MEM0_CODE_DATA_DIR"] = str(cfg.data_dir)
memory_core.configure_harness(
    args.harness or "vscode-copilot",
    data_dir_name=Path(cfg.data_dir).name,
)
```

  `data_dir()` now resolves to `cfg.data_dir` in the hook process; `hook_runner._launch_handoff`
  copies that env into the worker, so pending, flush-worker.log, evidence, provenance and archive
  all live in one place.
* Render `--harness vscode-copilot` in every hook command (`install.render_hooks`) so telemetry and
  `configure_harness()` agree even when the env override is absent. Keep `--harness copilot`
  accepted, but never let it derive a path: `data_dir_name` is always passed explicitly.
  `tests/unit/test_hooks_render.py` asserts exact command strings; update those expectations in the
  same commit.
* Add a startup diagnostic line (once, not per event) to `plugin-errors.log` or the hook log when
  `Path(cfg.data_dir).resolve() != memory_core.data_dir().resolve()` — that condition is now a bug,
  not an expected state.
* **Config read follows the override.** `config.load_config` currently computes
  `read_dir = arg_dir or default_dir`, so `MEM0_CODE_DATA_DIR=X` changes the runtime dir but still
  reads `config.json` from the default dir. Fix it to `read_dir = env_dir or arg_dir or default_dir`
  so a relocated data dir is self-contained; add a case for it in the smoke suite.
* **Expand the path.** A configured `data_dir` (config or env) is used with `Path(...).resolve()`
  today, so `~` and `%VAR%` stay literal and create a directory named `~`. Run
  `os.path.expandvars` + `Path.expanduser` before resolving, and test both spellings.
* **Legacy split-dir cleanup:** do not merge SQLite files. Add
  `python -m mem0_adapter.status` fields `legacy_data_dirs` (detect `~/.mem0/mem0-plugin`,
  `~/.mem0/copilot-plugin`), and a one-shot `python -m mem0_adapter.doctor --quarantine-legacy`
  that moves their `pending/*.json` to `<data>/pending-quarantine/` and leaves the files in place.
  Old evidence is not authoritative and must not be merged into the real store.

**Tests:** a subprocess test with a temp `USERPROFILE` and a `config.json` whose `data_dir` is a
custom path: after `session-start` + `flush`, the evidence row, `pending/`, `flush-worker.log` and
the worker's `MEM0_CODE_DATA_DIR` all resolve to that path; `~/.mem0/mem0-plugin` is not created.

### F3 — Flush lifecycle: single writer, terminal states, stale reaping (P0, fixes RC-3)

* **Dispatcher `flush` branch** stops calling `prepare_flush`. It only answers "is there work?" and
  enqueues:

```python
if action == "flush":
    repo = store.repo_for_session(session_id, payload.get("cwd"))
    if reason == "session-end":
        hook_runner.default_record_stop(store, payload)
    if not store.has_unflushed_events(repo.identity, session_id):
        return None
    handoff.enqueue(payload, reason, repo, session_id)
    return None
```

* **New `adapter/mem0_adapter/handoff.py`** (adapter-owned, so core stays vendored):
  - stable name: `<sha256(cwd|session_id|reason)[:24]>.json` (one file per session+reason);
  - atomic write via `.tmp` + `replace`;
  - if a `.running` sibling exists and is younger than 5 min, skip (a worker is already on it);
  - payload adds `{created_at, attempts, session_id, repo_id, reason}`;
  - launches the same `flush_worker.py` through `hook_runner._launch_handoff` (or a copied launcher
    with `MEM0_CODE_DATA_DIR` set).
* **Stale reaper** `handoff.reconcile(store)` called at `session-start` and before enqueue:
  - select `flushes` with `status='prepared'` and `updated_at` older than
    `MEM0_CODE_STALE_FLUSH_SECONDS` (default 600);
  - skip a packet if a matching `.running` handoff is fresh (heartbeat via
    `touch_handoff_heartbeat`);
  - otherwise `store.update_flush(packet_id, status="error", error="orphaned-handoff")`, which
    increments `attempts`; at `MAX_FLUSH_ATTEMPTS` the next `prepare_flush` marks it `gave-up`
    and creates a fresh packet.
* **Worker terminal handling** (small upstream patch to `flush_worker.py`, then re-vendor):
  - on `{"reason": "no-session-id"}` delete the handoff and log the payload **keys** (not values);
    retrying cannot succeed and today it retries for seven days;
  - include `packet_id` in the worker's JSON result;
  - keep `nothing-to-flush` terminal only when the transcript cursor equals the file size; if the
    file grew after the handoff, re-enqueue once with a short delay (`MEM0_CODE_LATE_TRANSCRIPT_RETRY`,
    default 1). This protects `preCompact`, where the transcript can lag the hook.
* **Release events when a packet gives up.** `prepare_flush` reuses a non-terminal packet, so new
  events queue behind a failing one. When it reaches `MAX_FLUSH_ATTEMPTS` and is marked `gave-up`,
  its events keep their `flush_id` and are never selected again (silent data loss). The same
  upstream patch must run `UPDATE events SET flush_id = NULL WHERE flush_id = ?` before the new
  packet is prepared; extraction is transcript-cursor-gated, so re-selecting them is safe. Add a
  unit test: five failed attempts, then a sixth flush extracts the original events.
* **Do not** let the dispatcher prepare a packet. This removes the "prepared with attempts=0
  forever" state for every non-worker failure.

**Tests:** dispatcher replayed twice for the same session+reason produces one pending file; a
prepared packet with an old timestamp is reaped and a new one is created; a `no-session-id` handoff
is deleted; a worker result updates the row to a terminal status; `has_inflight_flush` no longer
wedges the scheduler.

### F4 — Full-coverage actions (P1, fixes RC-4)

* Extend `dispatcher.ACTIONS` with `post-tool-use`, `subagent-start`, `subagent-stop`,
  `session-end`:
  - `post-tool-use` → `memory_core.record_tool(store, payload, failed=bool(payload.get("error")))`;
  - `subagent-start` → `context = memory_core.record_subagent_start(...)` (no output; the Copilot
    hook contract for subagent context is unproven);
  - `subagent-stop` → `memory_core.record_subagent_stop(...)`;
  - `session-end` → the same code path as `flush --reason session-end`.
* Before enabling `full`, **probe the real payloads**: render a temporary hooks file (all events,
  same commands plus a `--harness` tag) into a scratch HOME, run one real session, and capture
  `logs/hooks.jsonl`; the camelCase→snake_case map in F1 must be completed from those measurements,
  not guessed. Do not register both spellings (R-HST-01).
* Add a code invariant + test: every action string rendered by `install.render_hooks` exists in
  `dispatcher.ACTIONS`.

### F5 — Adapter readiness instead of the legacy `api_key()` (P1, fixes RC-5)

* Replace the `hook_runner.schedule_periodic_checkpoint` / `schedule_idle_flush` calls in the
  dispatcher with `mem0_adapter.autoschedule` (same ordering, same `MEM0_CODE_AUTO_FLUSH` kill
  switch, no cloud-key gate):

```python
def extraction_ready(cfg) -> bool:
    if not automatic_flush_enabled():          # existing env semantics
        return False
    try:
        select_provider(cfg)                   # validates the provider enum/URL
    except LLMProviderError as exc:
        log_once(f"auto-flush disabled: {exc}")
        return False
    return True                                # provider errors are handled by requeue/attempts
```

* Keep `store.checkpoint_due()` / `has_unflushed_events()` as the work gates.
* If the provider is `stack`, optionally allow a cheap TCP probe (`127.0.0.1:3030`) only for the
  **idle** path (never on `stop`, budget 3 s) and cache the result for 60 s; a down stack then
  degrades to "no flush" instead of a stream of failing workers.
* `api_key()` remains for the legacy search path only.

**Tests:** with `MEM0_API_KEY` unset and `local_swap` **not** applied, `stop` still schedules an
idle/periodic flush when there is work; the kill switch suppresses it; a config provider error
suppresses it with one log line.

### F6 — Decouple non-stack providers from the stack bootstrap (P1, fixes RC-6)

* New config key `llm.base_config`: `"auto"` (default) | `"none"` | a JSON path.
* New module `adapter/mem0_adapter/stack_config.py`:
  - explicit path → parse (BOM-tolerant, env-expanded);
  - `auto` → import the module from `cfg.mem0_factory` (`parse_factory_spec`) and call its
    `load_config()` **if** present; else read `<mem0_install>/config.json`; else `"none"`;
  - `none` → build from `cfg.stack_topology` when complete, otherwise raise
    `LLMProviderError(reason="llm-config")` naming `llm.base_config`/`stack_topology`.
* `_stack_base` must never hardcode `mem0_local`; it uses `stack_config` and **catches every
  exception** from a stack loader, logging a warning and falling back. A stack-side
  `check_llm()` (the target's `local_stack.py`) must not be able to fail a Bedrock/Anthropic
  extraction before the request is built.
* `_build_memory` uses the same resolver; the stack **factory** (`get_memory`) is never called for
  a non-stack provider.
* Validate `llm.api_key_env` in `_validate_llm`: non-empty must match
  `^[A-Za-z_][A-Za-z0-9_]*$`; otherwise `ConfigError("llm.api_key_env must name an environment
  variable, not contain a key value; the value was ignored")` — never echo the value. `resolve_key`
  ignores a non-name and logs a masked warning; `status._llm_key_source` reports `invalid-name`.
  The target PC's config value and `hooks.jsonl` audit log are never copied into this repo or the
  design; only the *shape* of the mistake (a token where a variable name belongs) is recorded.
* Bedrock validation:
  - accept region inference profiles: `BEDROCK_MODEL_PREFIXES` plus
    `("us.", "eu.", "apac.", "global.")` (D19 relaxation); keep the existing strict prefix rule
    for plain model ids;
  - require `llm.allow_cloud_egress=true` for `provider=aws_bedrock` (a Bedrock call is cloud
    egress even with no `base_url`);
  - `doctor --llm` reports `boto3` availability, credential-chain presence and region without
    sending a request.

**Tests:** stub stack modules whose `load_config()` raises (loopback check) → Bedrock config still
builds; `api_key_env` with a token value → `ConfigError` and no value in the message; `us.anthropic.*`
accepted, `not-a-model` rejected; `allow_cloud_egress=false` + Bedrock rejected.

### F7 — Provenance, title, `memory_sources` (P1, fixes RC-7)

* **Schema:** add `title TEXT` to `sessions` (`_ensure_column`, same pattern as
  `transcript_kind`), add it to `SESSION_COLUMNS`, and compute it in `capture`:
  - first `user` record content, whitespace-collapsed, 80 chars; fallback `initial_prompt` from
    the hook payload, then `harness_session_id`;
  - store on the missing-transcript row too; backfill computes the same value from the archive.
* **Archive index:** add `title UNINDEXED` to the FTS5 table. FTS5 cannot `ALTER`; on open, if the
  column is missing, drop and recreate `conv` and rebuild from the registry (the index is
  disposable by design). `conversation_search` returns `title`; `conversation_list` returns it from
  the registry.
* **`memory_sources`:** select and return `source_agent`, `title`, `workspace`, `repo_root`,
  `branch`, `host`, `project`, `archive_path`, `session_start/end`, `event_range`, `sync_state`.
  `session_for_memory` must include the new columns.
* **`source_agent`:** stop hardcoding. Use `cfg.source_agent` (new key, default
  `vscode-copilot`, written by install) for live capture; backfill keeps the parser-derived value.
  This is what makes `memory_sources` answer "right harness".
* **Memory join:** link every result with an `id` for events `ADD` **and** `UPDATE` (mem0's
  procedural/update path returns `UPDATE`), not just `ADD`; keep `memory_ids` for reporting as
  ADD ids. On dedupe merge, the survivor already has a row; `union_event_range` keeps both spans.
  `link_memory`'s `ON CONFLICT(memory_id)` deliberately does **not** rewrite `session_id`, so an
  UPDATE of a memory that was born in an earlier session keeps its original provenance; lock this
  in with a test (an UPDATE result must not steal the session join).
* **Explicit `mem0Local.remember` writes:** out of scope for capture provenance, by design.
  `memory_sources` must fail with a clear `No provenance for memory … (written outside companion
  capture)` message, and the stack-side `remember` tool can later write
  `{source_agent, workspace_path, session_id}` metadata with real session context. Never infer a
  link from memory text.

**Tests:** registry migration from a v1 DB; title truncation/fallback; `memory_sources` returns
`source_agent`/`title`; an `UPDATE` result creates a `memories` row; `conversation_list` includes
titles; archive index recreated when the column is missing.

### F8 — Diagnostics, status and install self-test (P2, fixes RC-9)

* `install.self_test_hook` runs with `MEM0_CODE_DATA_DIR` = a fresh temp dir and
  `MEM0_USER_ID=install-self-test`, then deletes the temp dir. The real evidence DB must not grow.
* `status` adds an `evidence` block: counts by `flushes.status`, oldest `prepared` age, pending
  queued/running, and a `data_dir_coherent` boolean (config vs `memory_core.data_dir()`), plus a
  warning for each legacy data dir it detects.
* `doctor` adds: hooks-actions ⊆ dispatcher actions; data-dir coherence; last 5 lines of
  `flush-worker.log`; config warnings (masked).
* Structured worker log: one JSON line per flush with `session_id`, `packet_id`, `reason`,
  `status`, `reason_code`, `attempt`, `duration_ms`, `data_dir` — enough to answer "where did it
  go?" without reading code.

### F9 — Bedrock: omit `temperature` (implemented)

In the mem0 fork (`C:\git\github\mem0-oss`), `mem0/llms/aws_bedrock.py`, two wire builders:

1. `_build_inference_config()` (Converse): `temperature` is omitted for `provider == "anthropic"`;
   other providers keep it.
2. `_prepare_input()` (Anthropic `InvokeModel` body): `temperature` removed.

Verified with a standalone module load (boto3 stubbed): Anthropic Converse config is
`{"maxTokens": 100}`, Anthropic invoke body has no `temperature`, and `meta`/`amazon` still carry
`temperature`. The mem0-oss tests were updated and a focused invoke-body test was added.

Why Anthropic-only: the rejection ("temperature is deprecated for this model") is a Claude-family
rule; the brief explicitly says not to remove the setting globally for models that support it.
The adapter still passes `llm.temperature` in its config for other providers.

For an **installed** mem0 that predates this fix, the durable adapter-side option (not implemented
here, listed for the target PC) is a `_pin_llm` shim that wraps `_build_inference_config` and
`_prepare_input` for `provider == "aws_bedrock"` and strips `temperature`, instead of editing
`site-packages`.

### F10 — MCP invocation audit log (new request, 2026-12-11 18:40)

**Problem.** There is no signal that an MCP tool was invoked. `logs/hooks.jsonl` records hook
deliveries, but a call to `mem0-local` (`add_memory`, `search_memory`, …) or to `mem0-companion`
(`conversation_search`, `conversation_open`, `conversation_list`, `memory_sources`) leaves no trace,
so an MCP call cannot be lined up with the agentic chat that produced it.

**Goal.** Every MCP tool invocation appends one JSON line to a daily log file with a precise
timestamp and a brief, redacted description of the call. The directory is a config item; the
default is `C:\temp\logs\mem0`. One file per local day, shared by both servers so a single
timestamp-ordered file tells the story.

#### F10.1 Scope and integration points

| Server | Tools | Where the log hook goes |
|---|---|---|
| `mem0-companion` (this repo) | `conversation_search`, `conversation_open`, `conversation_list`, `memory_sources` | `conversation_mcp.handle_request`, around the `tools/call` branch (one choke point; no per-tool edits) |
| `mem0-local` (the stack's `mem0_mcp.py`) | `add_memory`, `search_memory`, `list_memories`, `update_memory`, `delete_memory` | one `@audit_tool("mem0-local")` decorator per `@mcp.tool()` function, or a single FastMCP middleware if the installed SDK exposes one |

`initialize` is logged once per server process (client name/version from `clientInfo`, `pid`,
`cwd`, connection id) because it identifies which client/process produced the following lines.
`ping` and `tools/list` are not logged (noise, no user action).

The hook side needs no change: `hooks.jsonl` already covers hook deliveries. F10 covers the other
half of the correlation (agent → MCP).

#### F10.2 Record schema (one JSON object per line)

```json
{"ts":"2026-12-11T18:45:12.123-05:00","epoch_ms":1797032712123,"kind":"tool",
 "server":"mem0-companion","tool":"conversation_search","conn":"8f3a1c2d","rpc_id":7,
 "pid":12345,"cwd":"c:\\git\\mem0-companion",
 "args":{"query":"handoff","limit":10},"result":{"count":2},
 "status":"ok","duration_ms":12.4}
```

* `ts` — local ISO-8601 with UTC offset, millisecond precision; `epoch_ms` for machine joins.
* `server`, `tool`, `conn` (8 hex chars, one per server process), `rpc_id`, `pid`, `cwd`.
* `args` — a per-tool summary, never the raw payload:
  - `conversation_search`: `query` (bounded), `project`, `date_from`, `date_to`, `limit`;
  - `conversation_open`: `session_id`, `machine`;
  - `conversation_list`: `project`, `origin`, `date_from`, `date_to`, `limit`;
  - `memory_sources`: `memory_id`;
  - `add_memory`: `content_chars` + `content_excerpt` (first 120 chars, redacted);
  - `search_memory`: `query` (bounded), `top_k`, `user_id`;
  - `list_memories`: `user_id`;
  - `update_memory`: `memory_id`, `text_chars`;
  - `delete_memory`: `memory_id`.
* `result` — counts/ids only (`count`, `added`, `deleted`, `session_id`, …), never the full text.
* `status` — `ok` or `error`; `error` adds `{type, message}` (bounded, redacted).
* `duration_ms` — measured around the tool body.
* Redaction: reuse the vendored `memory_core.redact` when importable; otherwise a stdlib
  `re`-based scrubber with the same secret patterns. `mcp_log_max_chars` bounds every string.
  A log failure is swallowed: it must never fail the MCP call or write to stdout (stdio protocol).

#### F10.3 File layout, rotation, concurrency

* Path: `{mcp_log_dir}\mcp-YYYY-MM-DD.jsonl` using the **local** date of `ts`.
  Example: `C:\temp\logs\mem0\mcp-2026-12-11.jsonl`.
* One file per day shared by `mem0-companion` and `mem0-local`; the `server` field distinguishes
  the writer. (If the operator prefers isolation, `mcp-<server>-YYYY-MM-DD.jsonl` is a supported
  variant, but the default is one shared file for correlation.)
* Append-only, UTF-8, JSONL. Each call builds the current day's path, `mkdir(parents=True,
  exist_ok=True)`, then does a single `os.write` of the complete line on an
  `O_APPEND|O_CREAT|O_WRONLY` descriptor (or a cached handle that is reopened when the date
  changes). A single small write per line keeps two server processes from interleaving.
* Missing/unwritable directory: fall back to `<cfg.data_dir>\logs\mcp\` and set
  `"log_fallback":true` in the line; if that also fails, drop the line silently. Never raise.
* No deletion by default. Optional `mcp_log_retention_days` (null = keep) removes only files this
  module owns (`mcp-*.jsonl`) older than the cutoff at configure time.

#### F10.4 Config

Add to `DEFAULTS` (top level, next to `hook_log_max_chars`):

| Key | Default | Meaning |
|---|---|---|
| `mcp_log_dir` | `C:\temp\logs\mem0` | directory for daily `mcp-YYYY-MM-DD.jsonl` files |
| `mcp_log_enabled` | `true` | master switch |
| `mcp_log_max_chars` | `300` | per-field bound (query, excerpt, error) |
| `mcp_log_include_args` | `true` | `false` logs only server/tool/status/counts |
| `mcp_log_retention_days` | `null` | optional cleanup of old `mcp-*.jsonl` |

* Environment overrides work through the existing mapping: `MEM0_CODE_MCP_LOG_DIR`,
  `MEM0_CODE_MCP_LOG_ENABLED`, … (`ENV_PREFIXES`).
* A relative `mcp_log_dir` resolves against the directory of the config file that supplied it.
* The shared resolver (`mcp_audit.resolve_log_dir`) uses, in order:
  1. `MEM0_CODE_MCP_LOG_DIR` (works for both servers without either config);
  2. this plugin's config (`<data_dir>\config.json`, key `mcp_log_dir`);
  3. the stack config (`<mem0_install>\config.json`, key `mcp_log_dir`);
  4. the default `C:\temp\logs\mem0`.
  Install writes the key into the plugin config and (optionally) the stack config so one value
  governs both servers. The audit module reads those JSON files directly instead of calling
  `mem0_local.load_config()`, so it works in the stack without importing its loader.
* `status` reports the resolved `mcp_log_dir`, whether it is writable, and today's file size.

#### F10.5 Implementation sketch

New `adapter/mem0_adapter/mcp_audit.py` — **stdlib only** (no `mem0`, no `mem0_adapter`
imports), so the stack server can use a copy without the adapter on `sys.path`:

```python
def configure(cfg=None) -> None: ...          # resolve dir, retention, enable flag
def record(*, server, tool, arguments=None, result=None,
           status="ok", error=None, duration_ms=None,
           rpc_id=None, conn=None, kind="tool") -> None: ...
def audit_tool(server, tool_name=None):       # decorator for FastMCP tools
    def deco(fn):
        if inspect.iscoroutinefunction(fn):
            @functools.wraps(fn)
            async def awrapper(*a, **kw):
                started = time.perf_counter()
                try:
                    out = await fn(*a, **kw)
                    record(..., result=summarize(out), status="ok", ...)
                    return out
                except BaseException as exc:
                    record(..., status="error", error=exc, ...)
                    raise
            return awrapper
        @functools.wraps(fn)
        def wrapper(*a, **kw):
            started = time.perf_counter()
            try:
                out = fn(*a, **kw)
                record(..., result=summarize(out), status="ok", ...)
                return out
            except BaseException as exc:
                record(..., status="error", error=exc, ...)
                raise
        return wrapper
    return deco
```

Both sync and async tools must be supported (FastMCP allows either); the sync-only wrapper
would return a coroutine for an async tool and break the call. `functools.wraps` preserves
`__wrapped__`; if the installed FastMCP reads the raw signature, also set
`wrapper.__signature__ = inspect.signature(fn)`.

* `conversation_mcp.py`:
  - `main()` calls `mcp_audit.configure(cfg)` once.
  - `ConversationContext` gets an `audit` sink (default `mcp_audit`; tests inject a list
    collector, keeping `handle_request` testable).
  - In `handle_request`, `tools/call` is wrapped in `try/except/finally`; the `finally` calls
    `record(server="mem0-companion", tool=name, arguments=params.get("arguments"),
    result=summary, status=..., error=..., duration_ms=..., rpc_id=request_id, conn=_CONN)`.
  - `initialize` calls `record(kind="initialize", client=params.get("clientInfo"))`.
* `mem0-local` stack patch (optional, because `mem0_mcp.py` is user-owned):
  - ship `mcp_audit.py` next to `mem0_mcp.py` (installer copy) and add five decorators:
    ```python
    @mcp.tool()
    @audit_tool("mem0-local", "add_memory")
    def add_memory(content: str) -> dict: ...
    ```
    `functools.wraps` keeps the signature FastMCP uses for the schema.
  - or provide `scripts/patch_stack_mcp.py` that inserts the import + decorators idempotently
    (marker comment, `.bak` backup), and prints the manual snippet if the file shape differs.
  - `mem0-local` result summaries: `add_memory` → `added` count; `search_memory` → `count`;
    `list_memories` → `count`; `update_memory` → `{updated: id}`; `delete_memory` → `{deleted: id}`.

#### F10.6 What the user can do with it

* Pick the chat turn time, then read `mcp-2026-12-11.jsonl` around it: `tool`, `args.query` /
  `content_excerpt`, `status`, `duration_ms`, `server`.
* `conn`/`pid`/`cwd` distinguish the `mem0-local` and `mem0-companion` processes and repeated
  client sessions; `kind:"initialize"` names the client that connected.
* A failed tool shows `status:"error"` with the error class, so a silent agent retry is visible.

#### F10.7 Tests

* `tests/unit/test_mcp_audit.py`: daily filename, local-date rollover (freeze time), one line per
  call, redaction/truncation, `include_args=false`, `enabled=false`, provider error path,
  unwritable directory fallback, two writers (two `record()` calls with different `server`) in one
  file, retention.
* `tests/unit/test_conversation_mcp.py`: every `tools/call` writes exactly one line; tool input
  errors and unexpected exceptions log `status:"error"`; `initialize` logs once; no stdout
  pollution.
* stack-side test (or a tiny `pytest` in the stack): decorator preserves the FastMCP signature and
  logs success/error; `add_memory` logs `content_chars`/excerpt, not the full content.
* smoke: call one tool on each server, then read today's file and assert two `server` values and
  monotonically increasing `ts`.

#### F10.8 Risks

* `C:\temp` is often world-readable; default `mcp_log_include_args=true` logs query text and a
  content excerpt. Redaction + bounds are mandatory; document an ACL/alternate dir for sensitive
  machines. Never log API keys (the scrubber runs before truncation).
* Two processes appending: one `os.write` per line; JSONL tolerates interleaving. If a file lock is
  observed in practice, add a short `msvcrt.locking` retry (Windows) only around the write.
* Clock changes/midnight: the file name follows the local date of each call; a line is always
  written to the file its `ts` belongs to.
* `mem0-local` is a separate, user-owned server: the patch is optional, backed up, and idempotent;
  the companion server logs regardless.

---

## 5. Config and schema changes

| Change | Default | Notes |
|---|---|---|
| `source_agent` | `"vscode-copilot"` | written by install; used in registry + memory metadata |
| `llm.base_config` | `"auto"` | `auto` / `none` / path; F6 |
| `MEM0_CODE_STALE_FLUSH_SECONDS` | `600` | reaper threshold (env only) |
| `MEM0_CODE_LATE_TRANSCRIPT_RETRY` | `1` | one delayed retry when the transcript lags |
| `sessions.title` | `TEXT NULL` | migration via `_ensure_column` |
| `conv.title` | FTS5 column | drop/recreate + rebuild on schema change |
| `mcp_log_dir` | `C:\temp\logs\mem0` | daily `mcp-YYYY-MM-DD.jsonl`; F10 |
| `mcp_log_enabled` | `true` | master switch for the MCP audit log |
| `mcp_log_max_chars` | `300` | per-field bound after redaction |
| `mcp_log_include_args` | `true` | `false` logs tool/status/counts only |
| `mcp_log_retention_days` | `null` | optional cleanup of `mcp-*.jsonl` |

No change to hook registration shape, no extra hook keys, no cloud endpoints.

---

## 6. Test plan

| Level | Cases | What they prove |
|---|---|---|
| Unit | `test_payload.py`, camelCase dispatcher cases, dialect sniff | F1 |
| Unit | temp-HOME subprocess: custom `data_dir` used by evidence/pending/worker | F2 |
| Unit | handoff coalescing, stale reaper, `no-session-id` deletion, terminal status | F3 |
| Unit | every rendered action accepted; `session-end` routing | F4 |
| Unit | scheduling without `MEM0_API_KEY`; kill switch; provider error | F5 |
| Unit | stack loader raises → Bedrock config builds; `api_key_env` invalid; profile prefixes; egress gate | F6 |
| Unit | title migration/fallback; `memory_sources` fields; UPDATE link | F7 |
| Unit | self-test temp dir; status evidence block | F8 |
| Unit | `test_mcp_audit.py`: daily file, rollover, redaction, errors, fallback, two writers | F10 |
| Unit | every `conversation_mcp` tool call logs one line; `initialize` logged; stdout clean | F10 |
| Stack | `@audit_tool` preserves the FastMCP signature; success/error lines | F10 |
| mem0-oss | `TestBuildInferenceConfig` + invoke body | F9 |
| Integration | the control run in [`repro_handoff.py`](./repro_handoff.py) as a pytest (fake memory) | acceptance end-to-end |
| Smoke | rendered medium hooks in a temp HOME; worker in-process with fake memory; assert one dispatch per event, stable id, completed flush, archive row | brief's acceptance |
| Regression | `scripts/sync_core.py --check` stays green; full unit suite | no vendor drift |

The brief's acceptance is the integration case verbatim: replay a synthetic Copilot session
through the rendered hooks and worker; one dispatch per event; same session id throughout; completed
flush; indexed/openable archive; `memory_sources` identifies the right harness/title/location;
replay once to check duplicates.

---

## 7. Rollout on this PC

1. **Land F1–F3** (P0). Run the reproduction script; the BROKEN section must stop reproducing
   (it reports `NOT reproduced`) and the CONTROL section — real dispatcher routing, worker driven
   in-process with a fake memory seam — must pass.
2. **Heal the live install without touching evidence**: run `status` (new `legacy_data_dirs`
   warning), quarantine `~/.mem0/mem0-plugin/pending/*.json`, restart VS Code so the hook process
   picks up the rebuilt dispatcher, run one real session, verify:
   `flush status=semantic-succeeded`, `provenance.sessions=1`, `archive-index.conv=1`,
   `memory_sources` returns `source_agent`, `title`, `workspace`.
3. **Prove `preCompact` at `medium`** on a real compaction; only then consider `full`.
4. **Land F4–F8 and F10**; re-run the smoke replay; only after that consider backfill/recovery of
   old jobs. Keep existing evidence intact (quarantine, do not delete).
5. **Bedrock** applies to the target PC: install the fixed mem0 fork (or add the `_pin_llm` shim),
   set `llm.provider=aws_bedrock`, `aws_region`, `allow_cloud_egress=true`, and verify the outbound
   payload has no `temperature` for the Anthropic model.

Suggested commit sequence (one behavior per commit, each with its tests):

1. `fix(dispatcher): canonicalize Copilot payloads at the boundary` (F1)
2. `fix(runtime): derive one data dir from config for hook and worker` (F2)
3. `fix(flush): single-writer handoff, terminal states, stale reaper` (F3)
4. `feat(hooks): route post-tool/subagent/session-end actions` (F4)
5. `fix(schedule): adapter readiness instead of the legacy api_key gate` (F5)
6. `fix(llm): decouple stack config; validate api_key_env; bedrock egress/ids` (F6)
7. `feat(provenance): session title + source_agent in memory_sources` (F7)
8. `fix(install): self-test temp dir; status evidence summary` (F8)
9. `feat(mcp): daily audit log for mem0-companion and mem0-local tool calls` (F10)
10. `fix(bedrock): omit temperature for Anthropic models (mem0 fork)` (F9, done)

---

## 8. Risks and open questions

* **Core vendoring.** F3's worker terminal handling and F1's defense-in-depth touch the vendored
  `agent-plugin-core`. Prefer the adapter-owned `handoff.py` + a small upstream patch; budget a
  `sync_core.py` run and manifest update, and keep `--check` green.
* **Sampling policy.** F9 drops `temperature` only for Anthropic-on-Bedrock. If the target wants a
  per-model capability flag later, replace it with a retry-on-`ValidationException` that caches the
  no-temperature decision.
* **Title source.** First user message is stable and offline; `initialPrompt` is only present on
  `session-start` in the current payload. Use the first user record, fallback to the prompt.
* **Stale reaper vs long flushes.** Use the `.running` heartbeat; do not reap a packet whose worker
  is demonstrably alive. The 600 s default is intentionally conservative.
* **Full coverage payload keys.** Do not guess `toolName`/`toolInput`/`agentId`; measure with a
  scratch hooks file first (F4).
* **Explicit `remember`.** If the product requires provenance for manual writes, that is a
  separate stack-side change with real session context; do not infer from text.

---

## Appendix A — code index (this repo)

| Concern | File:line |
|---|---|
| Dispatcher actions / routing / session id | [`dispatcher.py:46`](../../adapter/mem0_adapter/dispatcher.py#L46), `:187`, `:196`, `:269` |
| Handoff, scheduling, worker launch | [`hook_runner.py:97`](../../adapter/core/hook_runner.py#L97), `:131`, `:170`, `:199`, `:224` |
| Data dir / session id / packet lifecycle | [`memory_core.py:40`](../../adapter/core/memory_core.py#L40), `:481`, `:797`, `:917`, `:957`, `:1257` |
| Hook coverage rendering | [`install.py:33`](../../adapter/mem0_adapter/install.py#L33), `:52`, `:77`, `:103` |
| Data dir default / LLM validation | [`config.py:27`](../../adapter/mem0_adapter/config.py#L27), `:259`, `:300`, `:473` |
| Provider build / stack base / key | [`llm_provider.py:183`](../../adapter/mem0_adapter/llm_provider.py#L183), `:224`, `:232`, `:363`, `:418` |
| Local flush / rebindings | [`local_swap.py:376`](../../adapter/mem0_adapter/local_swap.py#L376), `:500` |
| Registry schema / lookup | [`provenance.py:22`](../../adapter/mem0_adapter/provenance.py#L22), `:52`, `:226` |
| `memory_sources` | [`conversation_mcp.py:170`](../../adapter/mem0_adapter/conversation_mcp.py#L170), `:193` |
| Capture metadata / links | [`capture.py:89`](../../adapter/mem0_adapter/capture.py#L89), `:333` |
| Archive FTS | [`archive_index.py:38`](../../adapter/mem0_adapter/archive_index.py#L38) |
| Status | [`status.py:196`](../../adapter/mem0_adapter/status.py#L196) |
| MCP server / tool dispatch | [`conversation_mcp.py`](../../adapter/mem0_adapter/conversation_mcp.py) `handle_request`, `main` |
| MCP audit (new) | `adapter/mem0_adapter/mcp_audit.py` (F10) |
| Stack MCP server (external) | `C:\git\ad-hoc\mem0-install\mem0_mcp.py` (`add_memory`, `search_memory`, `list_memories`, `update_memory`, `delete_memory`) |
| Bedrock temperature | `C:\git\github\mem0-oss\mem0\llms\aws_bedrock.py` `_build_inference_config`, `_prepare_input` |

## Appendix B — payload shapes observed on this PC

```text
# sessionStart / userPromptSubmitted (2026-12-11, camelCase)
{"sessionId":"7333ce4e-…","timestamp":1797030272575,"cwd":"c:\\\\git\\\\mem0-companion",
 "source":"new","initialPrompt":"…","prompt":"…"}

# agentStop (2026-12-11, camelCase)
{"sessionId":"7333ce4e-…","timestamp":1797030683858,"cwd":"c:\\\\git\\\\mem0-companion",
 "transcriptPath":"c:\\\\Users\\\\Frank\\\\.copilot\\\\session-state\\\\7333ce4e-…\\\\events.jsonl",
 "stopReason":"end_turn","stop_hook_active":false}

# preCompact handoff written to ~/.mem0/mem0-plugin/pending (camelCase, no session_id)
{"hook_input":{"sessionId":"fe92e045-…","timestamp":1796952435644,
 "cwd":"c:\\\\Users\\\\Frank\\\\.copilot\\\\chats\\\\40ab8b51-…",
 "transcriptPath":"c:\\\\Users\\\\Frank\\\\.copilot\\\\session-state\\\\fe92e045-…\\\\events.jsonl",
 "trigger":"manual","customInstructions":""},"reason":"pre-compact","wait_for_inflight":false}

# legacy dialect (2026-12-11 05:14, still supported)
{"timestamp":"2026-12-11T05:14:19.229Z","hook_event_name":"Stop",
 "session_id":"e489282e-…","transcript_path":"…","stop_hook_active":false,"cwd":"…"}
```
