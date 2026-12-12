# SMOKE TESTS — fix design 2026-12-11

**Purpose.** One executable catalog for [FIX-DESIGN.md](./FIX-DESIGN.md), written so an agent can
implement and run it without re-deriving scenarios. Every case has a stable ID, a Given/When/Then
shape, explicit assertions, and the edge variants that are easy to miss.

**Status:** spec only; no smoke test code exists yet. F9 is implemented; F1–F8 and F10 are planned.

---

## 0. Runner contract

### 0.1 Layout

```
tests/smoke/test_fix_2026_12_11.py        # one test per case, named test_s<id>_<slug>
tests/smoke/conftest.py                   # fixtures below (shared by the smoke package)
tests/smoke/helpers.py                    # sqlite/json/log readers, worker waiter
tests/smoke/fixtures/                     # payload JSONs, synthetic events.jsonl
```

`pytest.ini` already registers `smoke`; add `-m smoke`. The existing
`scripts/run_conformance.py` gets a `--group fix-2026-12-11` alias that runs this file.

### 0.2 Commands

```powershell
# P0 gate (F1-F3 + acceptance replay), the coding agent's first target
.\.venv\Scripts\python.exe -m pytest tests\smoke\test_fix_2026_12_11.py -m "smoke and p0" -q

# Everything implemented in this repo
.\.venv\Scripts\python.exe -m pytest tests\smoke\test_fix_2026_12_11.py -q

# Machine-readable report (one entry per case)
$env:RUN_SMOKE_JSON = "$env:TEMP\smoke-fix-2026-12-11.json"
```

Markers: `p0` (F1–F3 + acceptance), `p1` (F4–F8), `p2` (F10), `external` (F9, mem0-oss),
`windows` (pythonw / path cases), `slow` (>5 s, never in P0).

### 0.3 Isolation contract (non-negotiable)

1. Every test sets `USERPROFILE` and `HOME` to a fresh `tmp_path` **before** importing
   `mem0_adapter`/`memory_core`, and clears every `MEM0_*`, `PLUGIN_OPTION_*`,
   `CLAUDE_PLUGIN_*` variable except the ones the case sets. No test may read or write
   `C:\Users\<user>\.mem0` or `C:\Users\<user>\.copilot`.
2. The LLM is always a fake: monkeypatch `mem0_adapter.llm_provider.memory` and
   `mem0_adapter.local_swap.memory` to a `FakeMemory` seam. No Qdrant, no port 3030, no AWS.
3. The dispatcher is exercised twice: in-process (`dispatcher.run`) for logic, and as a
   subprocess (`sys.executable dispatcher.py <action>`) for process boundaries. pythonw cases
   are Windows-only and use the resolved `pythonw.exe` when present, else `pytest.skip`.
4. Worker handoffs are driven either by the real detached launch (subprocess cases) or by calling
   `flush_worker.main()` in-process after patching the LLM seam (logic cases). Never both for the
   same handoff.
5. `RUN_SMOKE_KEEP=1` keeps temp dirs and prints their paths; default deletes them in teardown.
6. A final guard case hashes the live `%USERPROFILE%\.mem0` tree before/after the suite and fails
   if anything changed.

### 0.4 Shared fixtures

| Fixture | Contract |
|---|---|
| `isolated_env` | temp HOME, clean env, `MEM0_CODE_DATA_DIR` unset unless the case sets it |
| `plugin_cfg` | `load_config(data_dir=tmp/data, env={...})`; also writes `config.json` for subprocess cases |
| `default_cfg` | `load_config()` with the temp HOME and **no** `data_dir` argument (S201/S203 default resolution) |
| `session_state` | writes `~/.copilot/session-state/<sid>/events.jsonl` from `(role, text)` pairs |
| `fake_memory` | `add()` returns one `ADD` per message; records calls; optional hash-dedupe/fail modes |
| `store` | `EvidenceStore(<cfg.data_dir>/evidence.sqlite3)` |
| `run_hook` | subprocess dispatcher with payload + env; returns (exit, stdout, stderr) |
| `wait_worker` | tails `flush-worker.log` until a JSON line or timeout (default 20 s) |
| `db` | read-only sqlite query helper (events/flushes/sessions/memories/conv) |
| `rendered_hooks` | `install.render_hooks(..., coverage)` object and command list |
| `freeze_clock` | monkeypatch `datetime.now`/`time.time` for date/rollover cases |
| `audit_lines` | reads `mcp-*.jsonl`, returns parsed dicts sorted by `ts` |
| `stub_stack` | temp module `mem0_local.py` whose `load_config()` raises `RuntimeError("loopback only")` |

### 0.5 Fixture skeletons (copy into `conftest.py`)

```python
import json, os, subprocess, sys, time
from pathlib import Path
import pytest

ROOT = Path(__file__).resolve().parents[2]   # tests/smoke/conftest.py -> repo root
ADAPTER = ROOT / "adapter"

@pytest.fixture
def isolated_env(tmp_path, monkeypatch):
    for key in list(os.environ):
        if key.startswith(("MEM0_", "PLUGIN_OPTION_", "CLAUDE_PLUGIN_")):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("MEM0_USER_ID", "smoke")
    return tmp_path

@pytest.fixture
def cfg(isolated_env, monkeypatch):
    from mem0_adapter.config import load_config
    c = load_config(data_dir=isolated_env / "data", env={"MEM0_USER_ID": "smoke"})
    monkeypatch.setenv("MEM0_CODE_DATA_DIR", str(c.data_dir))
    return c

@pytest.fixture
def default_cfg(isolated_env):
    from mem0_adapter.config import load_config
    return load_config(env={"MEM0_USER_ID": "smoke"})

class FakeMemory:
    """Add-only fake with mem0-like exact-hash dedupe; no network."""
    def __init__(self, fail=False):
        self.calls, self.fail, self.seen, self.n = [], fail, set(), 0
    def add(self, messages, *, user_id=None, run_id=None, metadata=None, prompt=None, **kw):
        if self.fail:
            raise RuntimeError("simulated LLM down")
        self.calls.append({"messages": messages, "run_id": run_id, "metadata": metadata})
        out = []
        for m in messages:
            text = m["content"]
            if text in self.seen:
                continue
            self.seen.add(text); self.n += 1
            out.append({"id": f"mem-{self.n}", "event": "ADD", "memory": text})
        return {"results": out}

@pytest.fixture
def fake_memory(monkeypatch):
    import mem0_adapter.llm_provider as lp
    import mem0_adapter.local_swap as swp
    fake = FakeMemory()
    monkeypatch.setattr(lp, "memory", lambda cfg=None: fake)
    monkeypatch.setattr(swp, "memory", lambda cfg=None: fake)
    return fake

def _run_hook(action, payload, *, data_dir=None, env_extra=None):
    """Run the real dispatcher. data_dir=None deliberately leaves the env unset
    (that is the F2 default-dir case); pass cfg.data_dir to isolate F1/F3 cases."""
    env = os.environ.copy()
    env.pop("MEM0_CODE_DATA_DIR", None)
    env.update({"PYTHONPATH": str(ADAPTER), "MEM0_USER_ID": "smoke",
                "PYTHONIOENCODING": "utf-8"})
    if data_dir:
        env["MEM0_CODE_DATA_DIR"] = str(data_dir)
    env.update(env_extra or {})
    return subprocess.run(
        [sys.executable, str(ADAPTER / "mem0_adapter" / "dispatcher.py"), *action],
        input=json.dumps(payload).encode(), capture_output=True, env=env, timeout=30)

@pytest.fixture
def run_hook():
    return _run_hook

@pytest.fixture
def db():
    import sqlite3
    def query(path, sql, args=()):
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        con.row_factory = sqlite3.Row
        try:
            return [dict(r) for r in con.execute(sql, args)]
        finally:
            con.close()
    return query

def wait_flush_line(log: Path, timeout=20.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if log.is_file():
            lines = [x for x in log.read_text("utf-8", "replace").splitlines() if x.strip()]
            if lines:
                return json.loads(lines[-1])
        time.sleep(0.2)
    raise AssertionError(f"no worker output in {log}")
```

Notes: F1/F3 cases call `run_hook(..., data_dir=cfg.data_dir)` to isolate the behavior under test.
F2 cases call it with `data_dir=None` (default) so the real default/env resolution is exercised.

### 0.6 Case template

```python
@pytest.mark.smoke
@pytest.mark.p0
def test_s101_camelcase_session_start(isolated_env, default_cfg, run_hook, db):
    """S101: a camelCase session-start is recorded under the real session id."""
    sid = "11111111-2222-3333-4444-555555555555"
    payload = {"sessionId": sid, "cwd": str(ROOT), "source": "new",
               "timestamp": 1797030272575}
    proc = run_hook(["session-start"], payload)          # no data-dir override: F2 path
    assert proc.returncode == 0
    rows = db(default_cfg.data_dir / "evidence.sqlite3",
              "select distinct session_id from events")
    assert [r["session_id"] for r in rows] == [sid]
```

Rules: one assertion block per given/when/then; always include the S-ID in the docstring; assert
`returncode == 0` for every hook; never assert on wall-clock time except `>=`/`<=` bounds.

---

## 1. Gate structure

| Gate | Cases | Exit criterion |
|---|---|---|
| **P0** | S1xx core, S2xx core, S3xx core, S1101, S1113 | all pass; the old reproduction reports `NOT reproduced` |
| **P1** | F4–F8 cases | all pass; `medium` end-to-end remains green |
| **P2** | F10 cases + F9 external | all pass; audit file has two servers in one day |
| **Full** | every case + live-write guard | `pytest tests/unit` + smoke green; `sync_core --check` green |

A case is *smoke* only if it runs offline in < 20 s; anything heavier is marked `slow` and moved to
`tests/integration`.

### 1.1 Case-to-design map

| Design item | Cases |
|---|---|
| F1 canonicalization | S101–S120 |
| F2 one data directory | S201–S216 |
| F3 flush lifecycle | S301–S328 |
| F4 full coverage | S401–S410 |
| F5 scheduling | S501–S510 |
| F6 provider/stack | S601–S615 |
| F7 provenance/title | S701–S716 |
| F8 diagnostics/self-test | S801–S806 |
| F9 Bedrock (mem0-oss) | S901–S908 |
| F10 MCP audit | S1001–S1022 |
| Acceptance | S1101–S1114 |

---

## 2. F1 — payload canonicalization

| ID | Priority | Scenario | Assertions | Edge variants |
|---|---|---|---|---|
| S101 | P0 | camelCase `session-start` through the dispatcher | evidence `session_id == <sid>`; no `unknown-session`; one event | sid with spaces/unicode; `source` missing |
| S102 | P0 | camelCase `user-prompt` | prompt recorded under `<sid>`; recall gate still works | empty prompt; 6 000-char prompt; prompt with `\r\n` |
| S103 | P0 | camelCase `stop` | stop recorded under `<sid>`; no unknown row | `stop_hook_active:false` (VS Code); missing `last_assistant_message` |
| S104 | P0 | camelCase `flush --reason pre-compact` | prepared packet has `<sid>`; pending JSON contains `session_id` **and** `sessionId` | trigger auto/manual; missing `cwd` |
| S105 | P1 | legacy snake_case payloads | identical result to S101–S104 | `hook_event_name:"Stop"`, `transcript_path` |
| S106 | P0 | both spellings present, both non-empty | snake value wins everywhere | values differ; camel looks newer |
| S107 | P0 | snake key present but empty string / `None` | camel value fills it (no `unknown-session`) | `""`, `null` for `session_id`/`transcript_path` |
| S108 | P1 | mixed payload (`sessionId` + `transcript_path`) | both resolved; transcript found | one key camel, one snake |
| S109 | P1 | non-string `sessionId` (int/bool/list/dict) | no exception; `str()` used consistently in evidence/pending; transcript lookup returns None | `0`, `true`, `[]`, `{}` |
| S110 | P1 | sid with leading/trailing whitespace | verbatim value used consistently in evidence, pending, worker | `" <sid> "`; assert no silent trim |
| S111 | P0 | canonicalize twice | second call is a no-op (`==`) | payload already canonical |
| S112 | P1 | input payload mutation | original dict unchanged (copy); unknown keys preserved | nested dict/list values untouched |
| S113 | P0 | non-dict JSON / empty stdin / invalid JSON | dispatcher exits 0; no evidence; failure logged, nothing on stdout | `[]`, `"str"`, `{`, empty stream |
| S114 | P1 | dialect sniff on real Copilot `stop` | `copilot` despite `stop_hook_active:false` | same with `toolUseId` present |
| S115 | P1 | legacy local payload | `local`; recall envelope still `hookSpecificOutput` | `hook_event_name:"UserPromptSubmit"` |
| S116 | P1 | `tool_use_id` + `sessionId` | `copilot` (camel wins) | `tool_use_id` only → local |
| S117 | P1 | raw log fidelity | `logs/hooks.jsonl` still contains the original camelCase keys | secret redaction still applies |
| S118 | P3 | 200 KB payload | log bounded to `hook_log_max_chars`; no crash; exit 0 | prompt at the bound, bound+1 |
| S119 | P2 | sid containing `..\\..\\x` | never used as a path component for writes; transcript resolution returns None; temp dir unchanged | absolute-looking sid |
| S120 | P1 | `transcriptPath` is a directory / missing / permission-denied | resolver treats it as absent and falls back to session-state; no exception; error state is `missing-transcript`, not a crash | directory, nonexistent, unreadable file |

---

## 3. F2 — one data directory

| ID | Priority | Scenario | Assertions | Edge variants |
|---|---|---|---|---|
| S201 | P0 | default config | evidence, provenance, archive, pending, worker log all under `~/.mem0/vscode-copilot-plugin`; `~/.mem0/mem0-plugin` **not created** | run from a repo with no config |
| S202 | P0 | `config.json` sets a custom absolute `data_dir` | every artifact lands there; no default-dir writes | path with spaces; path with unicode |
| S203 | P0 | `MEM0_CODE_DATA_DIR=X` with `config.json` inside X | X's config is read (new `read_dir = env_dir or …` fix); artifacts in X | config absent in X → defaults |
| S204 | P0 | env X vs config declaring Y | env wins; Y untouched; config read from X | relative `data_dir` in X |
| S205 | P1 | `MEM0_PLUGIN_DATA_DIR` also set | F2's exported `MEM0_CODE_DATA_DIR` wins for the child; no third dir | both env vars point at different dirs |
| S206 | P1 | relative `data_dir` | resolved exactly as `config.load_config` documents; assert the absolute path | `.\data`, `../data` |
| S207 | P1 | trailing slash / mixed separators | same resolved dir; no `\\` artifacts | `X\`, `X/`, `X\\` |
| S208 | P0 | worker child env | child sees `MEM0_CODE_DATA_DIR == cfg.data_dir`; worker opens the same evidence DB | assert via a worker-written line or a probe script |
| S209 | P1 | two sessions in one repo, interleaved | two session rows; one data dir; no cross-session flush | interleave start/prompt/stop |
| S210 | P1 | two repos in one data dir | repo identities pinned; no cross-repo events | branch switch mid-session |
| S211 | P2 | read-only data dir | hook exits 0; error contained; no partial DB; no crash | parent exists but dir unwritable |
| S212 | P2 | legacy `~/.mem0/mem0-plugin` with pending | status reports `legacy_data_dirs`; nothing auto-merged; quarantine command moves jobs | legacy dir with `.running` |
| S213 | P1 | `--harness copilot` alone | still uses cfg `data_dir` (no `copilot-plugin` dir) | `--harness vscode-copilot` |
| S214 | P1 | custom harness + custom dir name | `configure_harness(data_dir_name=...)` cannot override the env; cfg wins | empty dir name |
| S215 | P2 | data dir moved between runs | second run uses the new dir; old data untouched | config edit only |
| S216 | P1 | `~` and `%VAR%` in `data_dir` | expanded before resolve; no directory literally named `~`; env var missing → clear behavior | `~\\mem0`, `%TEMP%\\mem0` |

---

## 4. F3 — flush lifecycle

| ID | Priority | Scenario | Assertions | Edge variants |
|---|---|---|---|---|
| S301 | P0 | `flush` with an empty store | no pending, no packet, exit 0 | no evidence DB at all |
| S302 | P0 | two pre-compact flushes, same session | exactly one pending file; second call is a no-op while `.json`/`.running` exists | calls 1 ms apart |
| S303 | P1 | pre-compact then session-end | two reasons handled without duplicate packets; session-end waits for inflight | session-end first |
| S304 | P0 | dispatcher enqueue | `flushes` table has **no** row before the worker runs (single writer) | assert after `run()` with launch patched |
| S305 | P0 | worker success | `status in {semantic-succeeded, nothing-to-flush}`; pending deleted; archive row; memory linked | `nothing-to-flush` with cursor==size |
| S306 | P0 | worker LLM error | `status='error'`, `attempts=1`, handoff retained | fake memory raises `RuntimeError` |
| S307 | P0 | five consecutive errors | packet `gave-up`; events `flush_id IS NULL`; sixth run creates a new packet and extracts | attempts counter exactly 5 |
| S308 | P0 | stale `prepared` older than threshold, no running file | reaped to `error` (attempts+1); next flush proceeds | threshold boundary ±1 s |
| S309 | P1 | stale `prepared` with fresh `.running` | not reaped; no duplicate worker | heartbeat just refreshed |
| S310 | P1 | `.running` older than `STALE_RUNNING_SECONDS` | recovered to `.json`; retried | exactly at threshold |
| S311 | P0 | legacy handoff without any session id | worker logs one terminal line, deletes the file, exits 0; no seven-day loop | payload with `sessionId` only |
| S312 | P1 | corrupt handoff JSON | quarantined/deleted, one error line, no crash, no retry loop | empty file; truncated JSON |
| S313 | P2 | leftover `.tmp` | ignored; never treated as work | `.tmp` newer than `.json` |
| S314 | P2 | handoff older than 7 days | deleted by recovery; no launch | exactly 7 days |
| S315 | P0 | two dispatchers race (same session+reason) | one pending file, one worker, one packet | start both simultaneously |
| S316 | P1 | session-end while pre-compact worker runs | waits up to `MEM0_CODE_EXTRACTION_WAIT_SECONDS`; one packet; no duplicate | timeout forced to 0 |
| S317 | P1 | transcript unchanged at flush | terminal `nothing-to-flush`; no stuck `prepared` | file missing entirely |
| S318 | P1 | transcript grows after handoff | one delayed retry extracts the new bytes | two growth events |
| S319 | P0 | replay the same handoff twice | first completes; second is a no-op; no duplicate memories | worker killed between runs |
| S320 | P1 | worker dies after `add` before cursor advance | retry does not duplicate (hash dedupe + cursor); `FakeMemory` must dedupe by text hash for this case | fake memory without dedupe is a separate negative control |
| S321 | P2 | branch switch between events | repo pinned per session; no cross-repo packet | cwd changes |
| S322 | P1 | flush for `unknown-session` | no handoff; terminal log only | legacy payload |
| S323 | P3 | invalid `MEM0_CODE_STALE_FLUSH_SECONDS` | falls back to 600; no crash | `-1`, `abc`, empty |
| S324 | P2 | handoff write permission denied | hook exits 0; error logged; no partial `.json` | directory replaced by a file |
| S325 | P1 | payload has no `cwd` | dispatcher and worker resolve the same pinned `session_scopes` repo (not the process cwd, which can be the install dir) | worker started from another cwd |
| S326 | P1 | dispatcher and worker write the same evidence DB concurrently | WAL/busy_timeout prevents `database is locked`; both rows visible; no lost event | 10 concurrent hook events |
| S327 | P1 | transcript truncated/rotated under the cursor | `read_events` restarts from 0; no crash; cursor recovers; no duplicate memory | file shrinks to 0, then regrows |
| S328 | P2 | transcript with >50% malformed lines | session marked `suspect`; extraction proceeds on the valid subset; no crash | all lines malformed |

---

## 5. F4 — full coverage actions

| ID | Priority | Scenario | Assertions | Edge variants |
|---|---|---|---|---|
| S401 | P1 | render `full` | exactly one camelCase key per event; every action in `dispatcher.ACTIONS`; no PascalCase | compare against `COVERAGE_EVENTS` |
| S402 | P1 | render `medium` / `minimum` | exact key sets; no postToolUse/subagent in medium | count and names |
| S403 | P1 | `session-end` | records stop then flushes; reason `session-end`; one handoff | no events → no handoff |
| S404 | P1 | `post-tool-use` camelCase | `tool_result` event with tool name/path/command summary; failure sets `tool_failure` | `toolResponse`, `error`, missing `toolInput` |
| S405 | P1 | `subagent-start` | `subagent_start` event; context only on first start; no stdout | missing agent id/type |
| S406 | P1 | `subagent-stop` | `subagent_stop` event; final message/transcript when present | missing transcript |
| S407 | P1 | unknown action | exit 0; `plugin-errors.log` names it; nothing on stdout | typo of a real action |
| S408 | P1 | `flush --reason pre-compact --harness vscode-copilot` | argparse accepts the order; reason preserved | `--harness` first |
| S409 | P2 | one event dispatch per payload | full coverage does not double-record (no PascalCase key) | send each event once |
| S410 | P2 | uninstall/refuse rules | marker file only; user hooks untouched | foreign hooks file |

---

## 6. F5 — scheduling readiness

| ID | Priority | Scenario | Assertions | Edge variants |
|---|---|---|---|---|
| S501 | P1 | `api_key()` empty, `local_swap` not applied | `stop` still schedules periodic/idle when work exists | simulate target PC by monkeypatching `hook_runner.api_key` |
| S502 | P1 | kill switch | `MEM0_CODE_AUTO_FLUSH` in `{false,0,no,off}` suppresses; `{unset,true,1,yes,on}` allows | `"TRUE "`, `""` |
| S503 | P1 | invalid provider config | one log line, no handoff, exit 0 | base_url malformed |
| S504 | P1 | no unflushed events | no handoff | session-start only |
| S505 | P1 | `checkpoint_due` false and idle false | no handoff | in-flight packet |
| S506 | P2 | stack TCP probe down (idle) | no handoff; probe cached 60 s; `stop` unaffected | probe refused/timeout |
| S507 | P2 | probe budget | `stop` never blocks on the probe | monkeypatched 10 s connect |
| S508 | P1 | default enabled | `MEM0_CODE_AUTO_FLUSH` unset → schedules | first stop of a session |
| S509 | P3 | invalid idle seconds | default 300 | `-5`, `abc` |
| S510 | P1 | session-start | reaps stale flushes and recovers pending | mixed `.json`/`.running` |

---

## 7. F6 — provider and stack decoupling

| ID | Priority | Scenario | Assertions | Edge variants |
|---|---|---|---|---|
| S601 | P1 | stack `load_config()` raises `check_llm` loopback | non-stack provider build continues; warning logged once | module import raises at import time; loader calls `sys.exit` (BaseException) |
| S602 | P1 | factory module missing | falls back to `<mem0_install>/config.json`, then topology, then clear error | all three missing |
| S603 | P1 | `llm.base_config` path | valid JSON (BOM, `${ENV}`), invalid JSON → clear error, relative path resolves | path with spaces |
| S604 | P1 | `llm.base_config="none"` | complete `stack_topology` builds; incomplete → `LLMProviderError("llm-config")` naming the key | host only |
| S605 | P1 | non-stack never calls the factory | sentinel `get_memory` counter stays 0 | provider openai/anthropic/aws_bedrock |
| S606 | P1 | `api_key_env` valid name + env set | key resolved, not logged | lowercase name |
| S607 | P1 | `api_key_env` looks like a token | `ConfigError`/warning without the value; `resolve_key` returns `""`; status says `invalid-name` | `sk-…`, `m0-…`, 40-hex |
| S608 | P1 | `api_key_env` invalid names | leading digit, dash, space, unicode, newline all rejected; empty allowed; surrounding whitespace is stripped before validation | `"1KEY"`, `"MY-KEY"`, `" MY_KEY "`, `"\\nKEY"` |
| S609 | P2 | literal `llm.api_key` wins | resolve_key returns literal; no key in logs | literal + env both set |
| S610 | P2 | `status` key source | `config`/`env`/`unset`/`invalid-name`; never a value | keyring present |
| S611 | P1 | Bedrock ids | `us./eu./apac./global.` + plain prefixes accepted; invalid rejected; missing region rejected | ARN without `provider_override` |
| S612 | P1 | egress gate | Bedrock with `allow_cloud_egress=false` rejected; true accepted | no `base_url` |
| S613 | P1 | base_url hosts | remote rejected without egress; loopback (`127.0.0.1`, `localhost`, `::1`) allowed; userinfo stripped from host check | uppercase host |
| S614 | P1 | `load_config_safe` on a domain error | defaults + warning; no secret in the warning | invalid `llm.provider` |
| S615 | P2 | doctor Bedrock without boto3 | `warn`, no crash, remediation mentions `pip install boto3` | boto3 import raises non-ImportError |

---

## 8. F7 — provenance, title, memory_sources

| ID | Priority | Scenario | Assertions | Edge variants |
|---|---|---|---|---|
| S701 | P1 | title derivation | first non-empty user message, whitespace-collapsed, 80 chars | exactly 80/81; tabs/newlines |
| S702 | P1 | no user message | falls back to `initial_prompt`, then session id | prompt empty |
| S703 | P1 | first user message empty | second non-empty message becomes the title | all empty |
| S704 | P1 | registry migration | old DB gains `title`; existing rows null; inserts still work | `transcript_kind` also missing |
| S705 | P1 | upsert without title | existing title preserved | explicit `title=""` |
| S706 | P1 | archive index old schema | table recreated with `title`; rebuild indexes; search still works | archive missing |
| S707 | P1 | `conversation_search` / `conversation_list` | results include `title`; filters/sort unchanged | unicode title |
| S708 | P1 | `memory_sources` | returns `source_agent`, `title`, `workspace`, `repo_root`, `branch`, `host`, `project`, `archive_path`, `event_range`, `sync_state` | missing archive path |
| S709 | P1 | unknown memory id | clear "No provenance" error; no fabricated fields | tombstoned id |
| S710 | P1 | `UPDATE` result | id linked; memory_sources works; **original session_id preserved** (no steal) | UPDATE of another session's memory |
| S711 | P1 | `ADD`-only result | unchanged behavior | mixed ADD/UPDATE |
| S712 | P2 | dedupe merge | survivor keeps both event ranges; loser tombstoned | merge failure |
| S713 | P2 | tombstoned/dup memory | `memory_sources` refuses; `session_for_memory` returns None | `dup_marks` |
| S714 | P1 | source_agent | live uses configured harness; backfill uses parser-derived; custom config wins | empty value |
| S715 | P1 | missing transcript row | title still set; status `missing-transcript` | no prompt |
| S716 | P2 | title JSON safety | newline/emoji/CJK survive round-trip | 200-char input |

---

## 9. F8 — diagnostics, status, self-test

| ID | Priority | Scenario | Assertions | Edge variants |
|---|---|---|---|---|
| S801 | P1 | install self-test | uses a temp dir; real evidence counts unchanged; temp removed | self-test passes |
| S802 | P1 | self-test failure | temp still removed; verdict includes stderr | bad interpreter |
| S803 | P1 | `status` evidence block | flush counts by status, oldest prepared age, pending queued/running, `data_dir_coherent`, legacy dirs | no DBs |
| S804 | P2 | `status --paths` | no DB open required; no traceback on missing files | corrupted sqlite |
| S805 | P1 | `doctor` | hooks actions ⊆ dispatcher; unknown action flagged; config masked | malformed hooks JSON |
| S806 | P1 | worker log | one JSON line per flush with required fields; unicode safe | worker exception |

---

## 10. F10 — MCP invocation audit log

| ID | Priority | Scenario | Assertions | Edge variants |
|---|---|---|---|---|
| S1001 | P2 | one tool call | one JSON line in `mcp-YYYY-MM-DD.jsonl`; parses; required fields; duration ≥ 0 | call twice → two lines |
| S1002 | P2 | timestamps | `ts` local with offset; `epoch_ms` matches; file date == `ts` date | freeze 23:59:59.999 → 00:00:00.001 |
| S1003 | P2 | `initialize` | logged once with `clientInfo`; `tools/list`/`ping` not logged | missing `clientInfo` |
| S1004 | P2 | all four companion tools | one line each; `args` summary per tool; result counts | empty args for `conversation_list` |
| S1005 | P2 | tool input error | `status:"error"`, error type/message bounded; call still returns `isError` | unknown tool name |
| S1006 | P2 | unexpected exception | logged error; stdout carries only the JSON-RPC response | exception with newline |
| S1007 | P2 | redaction | `api_key`/`authorization`/`token`/`password` never present; secret in `query` redacted | secret straddling the truncation bound |
| S1008 | P2 | `include_args=false` | only server/tool/status/counts; no query/excerpt | `enabled=false` → no file |
| S1009 | P2 | truncation | every string ≤ `mcp_log_max_chars`; truncation marker present | 300/301 chars |
| S1010 | P2 | retention | old `mcp-*.jsonl` removed; today's and foreign files untouched | `0`, `1`, `365` days |
| S1011 | P2 | directory handling | missing dir created; trailing slash, relative, `~` resolve; path with spaces/unicode | dir replaced by a file |
| S1012 | P2 | unwritable dir | fallback to `<data_dir>/logs/mcp`; `log_fallback:true`; call succeeds | fallback also unwritable → silent |
| S1013 | P2 | two writers | two processes × 100 lines → 200 valid JSON lines; both `server` values | simultaneous start |
| S1014 | P2 | rotation/truncation | file deleted between calls → recreated; external truncate → append works | file locked → call succeeds |
| S1015 | P2 | log failure | monkeypatched write raises; tool call still succeeds; no stdout pollution | disk full simulated |
| S1016 | P2 | stack decorator | sync **and async** functions; signature preserved; return dict/list/str/None; exception re-raised | `**kwargs`, defaults |
| S1017 | P2 | stack tool summaries | `add_memory` logs `content_chars`+excerpt (not full), `search_memory` query bounded, list count, update/delete ids | empty content; 100 KB content |
| S1018 | P2 | both servers one file | lines from both servers in the same daily file; `server` distinguishes; sort by `ts` | same millisecond |
| S1019 | P2 | config precedence | env > plugin config > stack config > default; unreadable configs ignored; relative path resolves | env invalid path |
| S1020 | P2 | connection identity | `conn` changes per process; `pid`/`cwd` present; `initialize` line matches | restart server |
| S1021 | P2 | JSONL safety | newlines/tabs/emoji escaped; each line parses independently | 10 KB excerpt |
| S1022 | P2 | retention + rotation | today's file never deleted; non-`mcp-*.jsonl` untouched | file named `mcp-old.txt` |

---

## 11. F9 — Bedrock (external, mem0-oss)

| ID | Priority | Scenario | Assertions | Edge variants |
|---|---|---|---|---|
| S901 | P2 | Anthropic Converse | `inferenceConfig` has no `temperature`; `maxTokens` present | `temperature=0` and `0.5` |
| S902 | P2 | Anthropic InvokeModel body | no `temperature`; `anthropic_version` present | `temperature=None` |
| S903 | P2 | tools path (Converse) | no `temperature`; toolConfig intact | system + tools |
| S904 | P2 | non-Anthropic providers | `temperature` kept for `meta`/`amazon`/`minimax` | `model_kwargs` temperature |
| S905 | P2 | inference profiles | `us./eu./ap./global.` detected as anthropic | `provider_override` |
| S906 | P2 | top_p rules | Anthropic/MiniMax omit `topP`; Nova keeps when set | top_p absent |
| S907 | P2 | boto3 missing | ImportError message names `pip install boto3` | module reload |
| S908 | P2 | streaming/standard paths | both use the patched builders | if supported |

Run these from `C:\git\github\mem0-oss` with its own test environment (boto3 installed). If that
environment is unavailable, mark `external` and skip with a loud reason.

---

## 12. End-to-end acceptance

| ID | Priority | Scenario | Assertions |
|---|---|---|---|
| S1101 | P0 | synthetic Copilot session through rendered **medium** hooks + real worker | one dispatch per event; one session id in evidence/pending/provenance/archive; flush terminal; archive indexed and openable via `viewer`; `conversation_search` finds the text; `memory_sources` returns the session/agent/title/location |
| S1102 | P0 | replay S1101 | no duplicate memories; cursor unchanged or advanced; no duplicate pending; second flush is `nothing-to-flush` |
| S1103 | P1 | two sessions interleaved (same repo) | two provenance rows; two scopes; no cross-session memory links; one data dir |
| S1104 | P1 | session with only start/stop | a handoff may be written for the `session_start` event, but the worker ends terminal `nothing-to-flush`; no stuck `prepared` | no evidence events at all |
| S1105 | P1 | preCompact before first prompt | no crash; either no handoff or a terminal `nothing-to-flush`; no stuck packet |
| S1106 | P1 | pythonw hook process (Windows) | capture works with `sys.stdout is None`; no recall output; error log notes dropped stdout |
| S1107 | P1 | worker killed mid-flush | pending recovers; attempts increments; eventual success or `gave-up` with events released |
| S1108 | P1 | MCP query during capture | SQLite busy_timeout prevents failure; all rows consistent |
| S1109 | P2 | config data-dir change between sessions | new session writes to the new dir; old data untouched |
| S1110 | P2 | full coverage after payload probe | every event recorded once; no double hook invocation |
| S1111 | P2 | camelCase and legacy sessions in sequence | both produce valid provenance; same data dir |
| S1112 | P2 | temp path with spaces/unicode | all paths and JSON logs work |
| S1113 | P0 | live-write guard | autouse session fixture: snapshot the real `~/.mem0` and `~/.copilot` mtimes/sizes at session start, compare at teardown; fail the suite on any change | opt-in `RUN_SMOKE_TOUCH_LIVE=1` for manual live checks |
| S1114 | P1 | memory_sources after replay | identifies the right harness, title, workspace, archive |

---

## 13. Edge-case checklist (use when adding a case)

* **Empty / null / wrong type** — `""`, `null`, `0`, `false`, `[]`, `{}` for every field that
  drives a decision.
* **Both dialects** — every payload case should run camelCase and snake_case, plus both present.
* **Time** — midnight, DST forward/back, clock set backwards, future mtimes, expiry boundaries.
* **Concurrency** — two hooks, two workers, two MCP servers, SQLite WAL, one file appended by two
  processes.
* **Failure injection** — LLM raises, stack loader raises, SQLite locked, file permission denied,
  disk full (simulate with an unwritable dir), corrupt JSON, missing file, killed process.
* **Config precedence** — default < config file < env; relative vs absolute; BOM; invalid JSON;
  unknown keys; `ConfigError` → defaults; secret never echoed.
* **Windows specifics** — `pythonw`, spaces/unicode/long paths, `\\` vs `/`, case-insensitive
  paths, read-only dirs, file locks, `C:\temp`.
* **Security** — secrets in prompts/args/results/logs; redaction before truncation; no raw audit
  log; no cloud calls.
* **Replay / idempotence** — same payload twice, same handoff twice, same session twice, hook
  re-delivery.
* **Data migration** — old registry without `title`, old archive index schema, legacy data dirs,
  stale pending from the broken build.

---

## 14. Definition of done for the smoke suite

1. `pytest tests\smoke\test_fix_2026_12_11.py -m "smoke and p0" -q` green.
2. Full smoke green, including S1113 (no live writes).
3. `pytest tests\unit -q` green; `scripts\sync_core.py --check` green.
4. The reproduction harness reports `NOT reproduced` for the BROKEN section and passes CONTROL.
5. `RUN_SMOKE_JSON` report lists every case with `passed`/`skipped`/`failed`; no silent skips
   except `external`/`windows` with a printed reason.

---

## Appendix A — coding agent prompt (copy-paste)

```text
You are implementing the 2026-12-11 companion capture fix in C:\git\mem0-companion
(Windows, PowerShell). Work until the acceptance gates pass; do not stop at a plan.

Read first, in this order:
1. docs\handoff-2026-12-11\PROBLEM-STATE.md   (the target PC's report)
2. docs\handoff-2026-12-11\FIX-DESIGN.md      (approved design F1-F10 + rollout)
3. docs\handoff-2026-12-11\SMOKE-TESTS.md     (case catalog; your definition of done)
4. PROGRESS.md                                (runner, conventions, deviations, vendor rules)

Goal: implement F1-F8 and F10 from FIX-DESIGN, and the smoke cases in SMOKE-TESTS.
F9 (Bedrock temperature) is already implemented in C:\git\github\mem0-oss
(mem0/llms/aws_bedrock.py + tests/llms/test_aws_bedrock.py); do not redo it, keep those edits.
If that fork has a runnable test env, run S901-S908; otherwise mark them `external` with a reason.

Hard constraints (violating one is a bug):
- Never read or write the live %USERPROFILE%\.mem0 or %USERPROFILE%\.copilot in tests.
  Every test sets USERPROFILE/HOME to a fresh tmp dir and clears MEM0_*/PLUGIN_* env first.
- No network, no AWS, no live Qdrant, no LLM. Use the FakeMemory seam
  (monkeypatch mem0_adapter.llm_provider.memory and mem0_adapter.local_swap.memory).
- adapter\core is vendored (scripts\sync_core.py). Do not hand-edit it. If a core change is
  unavoidable (F3 worker terminal handling / gave-up event release, F1 defense-in-depth),
  make it in C:\git\github\mem0-oss\integrations\agent-plugin-core\python, run
  scripts\sync_core.py, update adapter\core\.sync-manifest.json, and keep
  `scripts\sync_core.py --check` green. Prefer adapter-owned code first.
- Never register PascalCase hook keys; exactly one camelCase key per event (SPEC R-HST-01).
- Keep legacy snake_case payloads working end to end.
- Never log or echo llm.api_key / llm.api_key_env values or raw audit logs.
- Windows-only cases use pythonw when present, otherwise pytest.skip with a reason.

Work order (one local commit per step, tests in the same commit; do not push):
1. F1 payload.py + canonicalize at dispatcher.run + sniff_dialect fix + S101-S120.
2. F2 MEM0_CODE_DATA_DIR from cfg in dispatcher.main + config read_dir=env_dir + path expansion +
   render --harness vscode-copilot + legacy-dir detection + S201-S216.
3. F3 adapter handoff.py (stable name, single writer), dispatcher flush without prepare_flush,
   stale reaper, worker terminal handling, gave-up event release + S301-S328.
4. F4 dispatcher actions post-tool-use/subagent-start/subagent-stop/session-end + S401-S410.
5. F5 mem0_adapter.autoschedule readiness (no api_key gate) + S501-S510.
6. F6 stack_config.py decoupling + api_key_env validation + Bedrock ids/egress + S601-S615.
7. F7 sessions.title migration + capture title + archive-index title + memory_sources fields +
   ADD/UPDATE link + S701-S716.
8. F8 install self-test temp dir + status evidence block + doctor checks + S801-S806.
9. F10 mcp_audit.py + conversation_mcp tools/call logging + initialize + mem0-local decorator +
   installer copy/patch + S1001-S1022.
10. Re-run S1101-S1114 end to end and the reproduction harness; fix regressions.

For every step: implement, add the unit tests named in FIX-DESIGN and the S-cases, run the
targeted subset, then `pytest tests\unit -q`. Only move on when green.

Commands (repo venv):
  cd C:\git\mem0-companion
  .\.venv\Scripts\python.exe -m pytest tests\unit -q --tb=short
  .\.venv\Scripts\python.exe -m pytest tests\smoke\test_fix_2026_12_11.py -m "smoke and p0" -q
  .\.venv\Scripts\python.exe -m pytest tests\smoke\test_fix_2026_12_11.py -q
  .\.venv\Scripts\python.exe docs\handoff-2026-12-11\repro_handoff.py
  .\.venv\Scripts\python.exe scripts\sync_core.py --check

Acceptance:
- P0 smoke green; BROKEN section of the repro reports NOT reproduced; CONTROL passes.
- Full smoke green; S1113 proves the live ~/.mem0 and ~/.copilot trees were not modified.
- tests\unit green; sync_core --check green.
- memory_sources returns source_agent, title, workspace; a replayed session creates no duplicates.
- On this PC, the healed install writes evidence/pending/worker/provenance/archive under one dir
  and a flush reaches semantic-succeeded (or nothing-to-flush), never prepared-forever.

Report back with: changed files, commit list, test commands + results, any deviation (D-numbered,
dated) and any skipped case with its reason. Update PROGRESS.md with a <=5-line session note.
Ask before any destructive step (deleting/moving live data, stopping Qdrant, committing to
mem0-oss, rewriting the stack's mem0_mcp.py without a backup).
```
