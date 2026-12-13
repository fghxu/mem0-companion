# Mem0 VS Code Copilot Adapter — User & Support Manual

> **2026-12-13 — Universal-memory release (revision 3 after reviews).**
> Scope default is `search_scope="global"` with the configured `user_id`; no memory
> rewrite and no `user_id` change. Project and workspace are ranking + provenance.
> Identity unification to `default` is an optional Phase 2 (`migrate.py`), never a
> prerequisite. Capture + recall now cover **four hosts** — VS Code, Copilot CLI,
> Claude Code, and Codex — via `install.ps1 -Harness` (§3.1). Authoritative
> documents: [UNIVERSAL-MEMORY-SPEC.md](./UNIVERSAL-MEMORY-SPEC.md),
> [UNIVERSAL-MEMORY-DESIGN.md](./UNIVERSAL-MEMORY-DESIGN.md), and the
> [review response](./UNIVERSAL-MEMORY-REVIEW-RESPONSE.md).

### Capability matrix (per host)

| Host | Automatic capture | MCP recall | Backfill | Reopen |
|---|---|---|---|---|
| **VS Code Copilot** | ✅ hooks (`agentStop`/`preCompact`) | ✅ `mcp.json` | ✅ `--source sessions` / `chatsessions` | ✅ verified `copilot --resume <id>` |
| **Copilot CLI** | ✅ same hooks file | ✅ `mcp-config.json` | ✅ same roots | ✅ verified `copilot --resume <id>` |
| **Claude Code** | ✅ `settings.json` hooks (full transcript) | ✅ `.claude.json` | ✅ `--source claude` | ⚠️ command offered, **unverified** (`claude --resume <id>`) |
| **Codex** | ⚠️ `notify` — **message-only** (the turn's two messages, not the transcript) | ✅ `config.toml` `[mcp_servers]` | ✅ `--source codex` | ⚠️ command offered, **unverified** (`codex resume <id>`) |

"Unverified" reopen means `conversation_open` still returns the archive Markdown (the
guaranteed path) and names the recorded host + command, but the adapter has not
confirmed the host actually resumes that id — see §4.3 and the TEST-PLAN TC-HAR-09/10
checklist.

*Written 2026-12-08. For end users first, then a support/admin reference. If you only
want the dependency answer, jump to [§9](#9-does-it-depend-on-the-mem0-code-do-i-need-the-repo-on-the-target-pc).*

---

## 1. What this is, in one paragraph

Your VS Code Copilot sessions are **automatically remembered**. When a session ends, the
adapter reads its transcript, archives it as searchable Markdown, and extracts durable
facts ("we chose SQLite", "the user prefers uv") into a **local** Mem0 store. On your next
session, relevant memories are injected back into the agent's context automatically, and
you can also ask for them on demand ("what did we do last time about X?"). Nothing ever
leaves your machine: Qdrant on `127.0.0.1:6333`, your LLM on `127.0.0.1:3030`, no cloud
calls (enforced by an automated audit).

```mermaid
graph LR
  A[Copilot session] -->|agentStop hook| B[dispatcher]
  B --> C[archive: Markdown + FTS5 index]
  B --> D[capture: extract facts via LLM]
  D --> E[(Qdrant mem0)]
  A -->|sessionStart / userPromptSubmitted| F[recall]
  E --> F
  F -->|additionalContext| A
  C --> G[conversation MCP server]
```

Two separate MCP servers coexist and must not be confused:

| Server | What it is for |
|---|---|
| `mem0-local` | the **pre-existing** stack server (add/search/list/update/delete memories) — the adapter never modifies it |
| `mem0-companion` | **this adapter's** server (search/open/list *archived conversations*, trace a memory back to its session) |

---

## 2. Prerequisites (what must already be true)

1. The **mem0 local stack** installed and running — on this PC: `C:\git\ad-hoc\mem0-install`
   with its own `.venv` (mem0ai 2.2.1, qdrant-client, fastembed, openai, mcp), plus
   `config.json` and a memory factory (`mem0_local.py` here; the name varies per install and
   is auto-detected — [§6.7a](#67a-a-stack-that-isnt-shaped-like-this-pcs-mem0_factory)).
2. **Qdrant** listening on `127.0.0.1:6333` (`/healthz` returns `healthz check passed`).
   Required — install aborts without it.
3. **An OpenAI-compatible LLM** on `127.0.0.1:3030/v1`. *Optional.* With it down, capture
   cannot extract facts, but recall, archive, and the MCP tools all still work.
4. Windows PowerShell 5.1 or pwsh 7.

---

## 3. Install / upgrade / remove

```powershell
cd C:\git\mem0-companion
.\scripts\install.ps1 -HookCoverage medium   # add -WhatIf to preview
```

Then **reload the VS Code window** so it picks up the hooks and the `mem0-companion` MCP
server. Full parameter reference: [Installation.md](./Installation.md).

Remove it (leaves your data intact):

```powershell
.\scripts\uninstall.ps1            # -PurgeData also deletes the data dir (destructive)
```

Re-running `install.ps1` is safe and idempotent: the hooks file is only overwritten with
`-Force`, the MCP entry is replaced in place (a `mcp.json.mem0-companion.bak` backup is
kept), and `config.json` is **merged** — keys you added by hand (`stack_topology`, a tuned
`top_k`) survive an upgrade.

### 3.1 Installing for Claude Code / Codex

Same installer, different harness (full parameter reference:
[Installation.md](./Installation.md)):

```powershell
.\scripts\install.ps1 -Harness claude-code    # hooks block in ~/.claude/settings.json
.\scripts\install.ps1 -Harness codex          # notify + mcp_servers in ~/.codex/config.toml
.\scripts\install.ps1 -Harness all            # every host at once
```

Each harness gets its own data dir (`%USERPROFILE%\.mem0\claude-code-plugin`,
`codex-plugin`) and its own `config.json`, so scopes/top-k can differ per host while the
`user_id` stays the same — memories are shared across hosts by identity, not per host.
Preflight probes `claude --version` / `codex --version`; a missing binary skips that
harness unless `-Force`. Foreign hooks/servers are never touched, and a second mem0
capture engine registered for the same host produces a duplicate-engine warning.
`uninstall.ps1 -Harness <name>` removes exactly what that install wrote.

Codex capture is **message-only** by design: Codex's `notify` hook delivers just the
turn's user prompt + final assistant message, so Codex sessions are archived with
`provenance_quality="message-only"` and never claim full-transcript fidelity.

**Installing on a different PC?** Read
[Installation.md → Installing on a second machine](./Installation.md#installing-on-a-second-machine)
first. Four things differ per machine — the stack path (`-Mem0Install`), the memory factory
name (`-Mem0Factory`, auto-detected), a stack with no `config.json` (`stack_topology`), and
VS Code vs Copilot CLI (`-McpJson`).

---

## 4. Using it as an end user

### 4.1 Automatic recall
Nothing to do. At session start (and on your first prompt) the adapter searches memory and
injects a short block of relevant recollections into the agent's context, each line tagged
with its source session and a `copilot --resume <id>` footer.

### 4.2 On-demand recall
Just ask naturally. These phrases trigger a memory search mid-session (configurable, §6.4):

> `recall` · `search memory` · `search memories` · `what did we` · `last time` ·
> `previous session` · `remember when` · `do you remember` · `memory on` · `check memory` ·
> `research memory`

### 4.3 Searching past *conversations* (not facts)
Ask the agent to use the `mem0-companion` tools, or use them from any MCP client:

| Tool | Purpose | Key arguments |
|---|---|---|
| `conversation_search` | full-text search over archived session text | `query` (required), `project`, `date_from`, `date_to`, `limit` (1–50) |
| `conversation_open` | reopen an archived session as Markdown; returns the file path and a resume command | `session_id` (required), `machine` |
| `conversation_list` | list archived sessions, newest first | `limit`, `project`, `origin` (`live`/`backfill`), `date_from`, `date_to` |
| `memory_sources` | trace a memory id back to its session, event range, archive path | `memory_id` (required) |

`conversation_open` is the **guaranteed** reopen path — it renders from the archive, so it
works even when VS Code's own session store has been pruned.

Reopen status is honest per host (§1 capability matrix): for `vscode`/`copilot-cli` the
`copilot --resume <id>` command is verified; for `claude-code`/`codex` the tool reports
the recorded host and the command shape (`claude --resume <id>`, `codex resume <id>`)
marked **unverified** — it never fabricates a command or a path for a session the
registry doesn't have.

### 4.4 Importing your history (backfill)
To teach the adapter about sessions that predate the install:

```powershell
$env:PYTHONPATH = "C:\git\mem0-companion\adapter"
$Py = "C:\git\ad-hoc\mem0-install\.venv\Scripts\python.exe"

# preview first (writes nothing)
& $Py -m mem0_adapter backfill --source sessions --dry-run
# then actually run (the CLI refuses to write without --yes)
& $Py -m mem0_adapter backfill --source sessions --yes
```
`--source` is one of:

| Source | Root scanned | Parser / identity |
|---|---|---|
| `sessions` | `%USERPROFILE%\.copilot\session-state` | `copilot-events` / `copilot-harness` |
| `chatsessions` | `%APPDATA%\Code\User\workspaceStorage\*\chatSessions` | `local-chatsessions` / `local-harness` |
| `claude` | `%USERPROFILE%\.claude\projects\<slug>\*.jsonl` | `claude-code-jsonl` / `claude-code` |
| `codex` | `%USERPROFILE%\.codex\sessions\YYYY\MM\DD\rollout-*.jsonl` | `codex-jsonl` / `codex` |
| `bundle` | `--path D` (manifest + verbatim transcripts) | per manifest, imported under the **source** machine id |

`--limit N` caps the run; it resumes from its checkpoint by default (`--no-resume` to
start over). Sessions are imported oldest-first so the store sees history in order, and
each row keeps its harness identity (`host`, `source_agent`) — backfill never changes
`user_id`.

### 4.5 A reusable prompt button (optional)
Drop this in `%APPDATA%\Code\User\prompts\recall.prompt.md`:

> Search the memory store (mem0-local `search_memory`) for: $ARGUMENTS; summarize results
> with their source sessions.

---

## 5. Where everything lives (quick map)

| What | Path |
|---|---|
| Product code | `C:\git\mem0-companion\adapter\` |
| Installers | `C:\git\mem0-companion\scripts\install.ps1`, `uninstall.ps1` |
| **Adapter config** | **`%USERPROFILE%\.mem0\vscode-copilot-plugin\config.json`** (Claude Code: `claude-code-plugin\`, Codex: `codex-plugin\`) |
| All state/data | `%USERPROFILE%\.mem0\vscode-copilot-plugin\` (one dir per harness, same layout) |
| Hooks wiring | `%USERPROFILE%\.copilot\hooks\mem0-adapter.json` (Claude Code: managed block in `~\.claude\settings.json`; Codex: `notify` in `~\.codex\config.toml`) |
| MCP registration | `%APPDATA%\Code\User\mcp.json` (Claude Code: `~\.claude.json`; Codex: `[mcp_servers.*]` in `~\.codex\config.toml`) |
| Stack config (not ours) | `C:\git\ad-hoc\mem0-install\config.json` |

---

## 6. Support reference — files you can tweak

### 6.1 The adapter config file
**`%USERPROFILE%\.mem0\vscode-copilot-plugin\config.json`** — plain JSON, read by every
entry point. After install it holds only what the installer set:

```json
{ "hook_coverage": "medium", "mem0_install": "C:\\git\\ad-hoc\\mem0-install", "warm_bridge": false }
```

**Any key below can be added to that file.** Precedence: built-in defaults ← `config.json`
← environment variables (last write wins). Unknown keys are warned about but preserved,
never dropped. A corrupt file falls back to defaults rather than crashing a hook.

| Key | Default | Meaning |
|---|---|---|
| `mem0_install` | `C:\git\ad-hoc\mem0-install` | where the mem0 stack lives (drives `python_exe` + topology) |
| `mem0_factory` | `mem0_local:get_memory` | **`module:function` that builds a live mem0 `Memory` object**, loaded from inside `<mem0_install>`. Not part of mem0 itself — every local stack names this bootstrap differently, so `install.ps1` auto-detects it (see [§6.7a](#67a-a-stack-that-isnt-shaped-like-this-pcs-mem0_factory)) |
| `stack_topology` | `{}` (auto) | override what the recall path reads from `<mem0_install>\config.json`: `host`, `port`, `collection`, `embed_model`, `dims`. Use this when the stack has no `config.json` (gateway configured in code / OS credential store) |
| `python_exe` | `<mem0_install>\.venv\Scripts\python.exe` | runtime used for hooks/MCP/bridge |
| `data_dir` | `%USERPROFILE%\.mem0\vscode-copilot-plugin` | all state |
| `user_id` | OS username, lower-cased | memory identity scope. **Never** chosen by the model |
| `hook_coverage` | `medium` | `minimum` (sessionStart+agentStop) / `medium` (+userPromptSubmitted, preCompact) / `full` (+PostToolUse, subagents, sessionEnd) |
| `copilot_memory` | `enabled` | master switch for the adapter's memory behaviour |
| `search_scope` | `global` | `global` (everything of yours — the default) / `repo` (this project + yours) / `dir` (this workspace folder) / `mine` (deprecated alias of `global`). `repo`/`dir` degrade to `global` when the project or directory can't be resolved |
| `search_scope_source` | `default` | `default` or `user`. A `"repo"` written by an old installer (no source key) is preserved and warned about; `install.ps1 -UpgradeScope` upgrades exactly those. Never set this by hand unless you mean it |
| `host` | `vscode` | written by the installer per harness (`vscode`/`copilot-cli`/`claude-code`/`codex`); shown by `conversation_open` reopen status |
| `top_k` | `5` | how many memories are injected |
| `max_context_chars` | `4000` | cap on injected recall text |
| `min_query_chars` | `20` | prompts shorter than this don't trigger a search |
| `dedupe` | `0` | 0–100 post-pass aggressiveness: 40–79 marks duplicates, 80–100 merges + tombstones |
| `warm_bridge` | `false` | use the warm daemon for faster first-prompt recall |
| `bridge_port` | `8791` | loopback port for the bridge |
| `bridge_idle_minutes` | `30` | bridge self-shutdown after idle |
| `bridge_fallback` | `true` | fall back to the cold path if the bridge can't start |
| `archive.enabled` / `.compress` / `.retention_days` | `true` / `false` / `null` | archive behaviour; `null` = keep forever |
| `exclude.reasoning_text` / `.tool_results` / `.injected_spans` | `false` / `false` / `true` | what is left out of captured messages |
| `backfill.batch_size` / `.llm_concurrency` | `1` / `1` | backfill pacing |
| `on_demand_recall.enabled` / `.phrases` | `true` / (list in §4.2) | trigger phrases |

### 6.2 Environment overrides (no file edit needed)
- `PLUGIN_OPTION_<NAME>` or `MEM0_CODE_<NAME>` — override key `NAME` (upper-cased), e.g.
  `MEM0_CODE_TOP_K=8`, `PLUGIN_OPTION_DEDUPE=60`.
- `MEM0_USER_ID` — override the memory identity.
- `MEM0_CODE_DATA_DIR` — relocate the whole data dir.

### 6.3 Hooks wiring — `%USERPROFILE%\.copilot\hooks\mem0-adapter.json`
Generated; edit only to change timeouts. Every command is
`<python_exe> "...\dispatcher.py" <action>` and carries a `_mem0-adapter` marker so
uninstall recognises its own file and never deletes yours. To change which events fire,
re-run `install.ps1 -HookCoverage full -Force`.

### 6.4 MCP registration — `%APPDATA%\Code\User\mcp.json`
The adapter adds one entry under the **`servers`** key (VS Code's spelling):

```json
"mem0-companion": {
  "command": "C:\\git\\ad-hoc\\mem0-install\\.venv\\Scripts\\python.exe",
  "args": ["C:\\git\\mem0-companion\\adapter\\mem0_adapter\\conversation_mcp.py"]
}
```

### 6.5 Data-dir contents (what each file is)
```
%USERPROFILE%\.mem0\vscode-copilot-plugin\
  config.json          your settings (§6.1)
  install-state.json   version + params recorded at install time
  provenance.db        SQLite (WAL): machines, sessions, memories, dup_marks, tombstones, sync_log
                       ← the authoritative record of what was captured and why
  archive-index.db     SQLite FTS5 full-text index over archived conversations
  archive\             archived sessions as Markdown (created on first capture)
  renders\             on-demand Markdown renderings from conversation_open
  reports\             conformance/eval JSON reports, one per run
  logs\hooks.jsonl     every hook invocation: action + redacted payload  ← start here when debugging
  logs\bridge.log      warm bridge lifecycle
  flush-worker.log     output of the detached capture worker (created on first capture)
  evidence.sqlite3     vendored core's evidence store (not ours)
  bridge.lock          single-instance lock for the bridge (stale locks are reclaimed)
```

**How capture is actually scheduled:** the `agentStop`/`preCompact` hook writes a handoff
file and spawns a **detached** `adapter\core\flush_worker.py` subprocess, so the hook returns
fast and extraction happens in the background. That worker is where the LLM is called — check
`flush-worker.log` if a session archived but produced no memories. Pending handoffs land in
`<data_dir>\pending\` and are recovered on the next `sessionStart`
(`hook_runner.recover_pending_handoffs()`), so a crashed session is not lost.

Two vendored-core knobs control this (env only, no config key):

| Knob | Default | Effect |
|---|---|---|
| `MEM0_CODE_AUTO_FLUSH` | `true` | master switch for automatic hand-off. `false` = capture only when you run backfill/flush manually |
| `MEM0_CODE_IDLE_FLUSH_SECONDS` | `300` | after `agentStop`, an idle handoff is scheduled this many seconds later; `0` disables idle flush (periodic checkpoints still fire) |

The vendored core refuses to auto-flush unless `api_key()` is non-empty. That is **not** a
problem locally: the adapter's local-swap patch replaces it with the sentinel `local-stack`
(`local_swap.LOCAL_API_KEY_SENTINEL`), and any real cloud key you set is ignored with a
warning (no-cloud constraint, SPEC §4). Verified on this PC: `api_key()='local-stack'`,
`auto_flush=True`, `idle_flush_seconds=300`.

### 6.6 Source transcripts the adapter reads (read-only)
- `%USERPROFILE%\.copilot\session-state\<session_id>\events.jsonl` — current Copilot sessions
- `%APPDATA%\Code\User\workspaceStorage\<hash>\chatSessions\*.jsonl` — older chat sessions (backfill)
- `%APPDATA%\Code\User\workspaceStorage\<hash>\GitHub.copilot-chat\transcripts\<id>.jsonl` — transcript path passed in the hook payload

### 6.7 The stack's own config (not ours — but it drives ours)
`C:\git\ad-hoc\mem0-install\config.json` supplies the Qdrant host/port/collection and the
embedder (`BAAI/bge-small-en-v1.5`, 384 dims). The adapter reads it at runtime
(`recall.load_topology`) — it does **not** copy it. See [§6.8](#68-changing-the-llm-url-model--key)
for the LLM knobs.

The file is **optional**: if the stack has no `config.json` (its gateway is configured in
code or in the OS credential store), the recall path falls back to built-in defaults and
then to your `stack_topology` overrides. Layer order:

1. built-in defaults (`127.0.0.1:6333`, collection `mem0`, `BAAI/bge-small-en-v1.5`, 384)
2. `<mem0_install>\config.json` → `vector_store.config.*`, `embedder.config.*` (if present)
3. `stack_topology` in the adapter's own `config.json` — wins over both; blank values ignored

```json
{ "stack_topology": { "host": "127.0.0.1", "port": 6333,
                      "collection": "copilot_memory", "dims": 1024 } }
```

### 6.7a A stack that isn't shaped like this PC's (`mem0_factory`)
The adapter needs one thing from the stack: a zero-argument callable returning a live mem0
`Memory`. **That function is not part of mem0** — upstream ships no `mem0_local.py`; it is a
hand-written bootstrap each local stack carries under its own name. So the name is
configurable:

```json
{ "mem0_install": "D:\\stacks\\CopilotMemory", "mem0_factory": "mem0_mcp:build_memory" }
```

`install.ps1` auto-detects it: it scans the stack root's top-level `*.py` for a top-level
function named `get_memory`, `build_memory`, `make_memory`, or `get_mem0`, then *imports it
in the stack venv* to prove it works. Ambiguity is not guessed:

```powershell
.\scripts\install.ps1 -Mem0Install D:\stacks\CopilotMemory          # auto-detect
.\scripts\install.ps1 -Mem0Install D:\stacks\CopilotMemory -Mem0Factory mem0_mcp:build_memory
```

To see what a stack offers without installing anything:

```powershell
$env:PYTHONPATH = "C:\git\mem0-companion\adapter"
& "<stack>\.venv\Scripts\python.exe" -m mem0_adapter.install scan-stack --mem0-install "D:\stacks\CopilotMemory"
```

A factory inside the stack venv's `site-packages` (not a top-level file) is not auto-detected
but works fine when named explicitly — the module is importable once the stack root is on
`sys.path`.

### 6.8 Changing the LLM URL, model, and key

**The adapter's own `config.json` deliberately has no LLM settings.** The LLM belongs to the
mem0 stack; the adapter never talks to it directly — it calls the factory in
[`mem0_factory`](#67a-a-stack-that-isnt-shaped-like-this-pcs-mem0_factory) and the stack
builds the client. So you change it in the **stack**, not in the adapter.

| What | Where | Value on this PC |
|---|---|---|
| **Model name** | `C:\git\ad-hoc\mem0-install\.env` → `MEM0_LLM_MODEL` | `deepseek-v4-flash` |
| **Base URL** | `C:\git\ad-hoc\mem0-install\.env` → `MEM0_LLM_BASE_URL` | `http://127.0.0.1:3030/v1` |
| **API key** | Windows Credential Manager: service `mem0`, user `llm-api-key` (falls back to `MEM0_LLM_API_KEY` in `.env`) | `sk-local` — a dummy; the local endpoint needs no auth |
| `temperature`, `max_tokens` | `C:\git\ad-hoc\mem0-install\config.json` → `llm.config` (not env) | `0.1`, `2000` |
| Embedder model + dims | `C:\git\ad-hoc\mem0-install\config.json` → `embedder.config` | `BAAI/bge-small-en-v1.5`, 384 |

The stack's `config.json` stores **placeholders**, expanded from the environment at load
time by `mem0_local.load_config()`:
```json
"llm": { "provider": "openai",
         "config": { "model": "${MEM0_LLM_MODEL}",
                     "openai_base_url": "${MEM0_LLM_BASE_URL}",
                     "api_key": "${MEM0_LLM_API_KEY}",
                     "temperature": 0.1, "max_tokens": 2000 } }
```
So `.env` is the intended knob — switch models without touching `config.json`. (You *can*
hardcode a literal in `config.json` by replacing the `${…}` placeholder, but then `.env`
stops applying to that field.)

Change it:
```powershell
# edit the two lines
notepad C:\git\ad-hoc\mem0-install\.env
# confirm what the stack actually resolves
& C:\git\ad-hoc\mem0-install\.venv\Scripts\python.exe C:\git\mem0-companion\scratch\llm_config_probe.py
# the model name must appear in the endpoint's list:
(Invoke-WebRequest -UseBasicParsing http://127.0.0.1:3030/v1/models).Content
```

**When does a change take effect?**
- **LLM model/URL/key** — used only on the **capture/extraction** path, which runs inside the
  per-event hook process (`dispatcher.py` → `capture.py` → the stack factory, e.g.
  `mem0_local.get_memory()`). Hooks
  are fresh processes, so the **next session-end capture** uses the new value. No restart
  needed. The warm bridge and the `mem0-companion` MCP server never call the LLM, so they are
  unaffected.
- **Embedder** — the bridge holds a warm `fastembed` encoder for its process lifetime, and the
  recall path caches its `Searcher`; restart the bridge (and reload VS Code) after any
  embedder change.
- **Qdrant host/port/collection** — read per process by `recall.load_topology`; the bridge
  caches it, so restart the bridge.
- this PC's `mem0_local._load_dotenv()` uses `os.environ.setdefault`, so a variable already
  set in the
  calling process **wins over `.env`**. Handy for a one-off:
  `$env:MEM0_LLM_MODEL="glm-5.4"` then run backfill — without editing any file.

**Two gotchas worth knowing**
1. The adapter hardcodes `127.0.0.1:3030` for its **health probes only**
   (`local_swap.LLM_HOST/LLM_PORT`, used by pre-flight and the doctor). If you move the LLM
   to a different port, extraction follows the stack's `MEM0_LLM_BASE_URL` fine, but the
   pre-flight/doctor probe will report the LLM **down** (install still proceeds — LLM is
   optional). Keep the port at 3030, or expect a cosmetic "llm: false".
2. Changing the **embedder** model or dims is *not* a config-only change: existing vectors in
   the `mem0` collection are 384-dim. A new embedder needs a re-embed/backfill, otherwise
   search silently degrades. The single shared venv (ADR-010) exists to prevent drift here.

---

## 7. Investigating a problem

### 7.1 First 5 minutes
```powershell
# 1. Is the stack up?
Invoke-WebRequest -UseBasicParsing http://127.0.0.1:6333/healthz    # Qdrant (required)
Invoke-WebRequest -UseBasicParsing http://127.0.0.1:3030/v1/models   # LLM (optional)

# 2. Are the hooks firing at all? (newest lines = live traffic)
Get-Content "$env:USERPROFILE\.mem0\vscode-copilot-plugin\logs\hooks.jsonl" -Tail 5

# 3. Did anything get captured?
#    provenance.db `sessions` / `memories` counts, and Qdrant point count:
Invoke-WebRequest -UseBasicParsing http://127.0.0.1:6333/collections/mem0

# 4. Is the MCP server alive? (expect a serverInfo line naming mem0-companion)
'{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"p","version":"0"}}}' |
  & C:\git\ad-hoc\mem0-install\.venv\Scripts\python.exe C:\git\mem0-companion\adapter\mem0_adapter\conversation_mcp.py
```

### 7.2 Symptom table

| Symptom | Likely cause | What to do |
|---|---|---|
| No recall appears in new sessions | VS Code not reloaded after install | Reload window; confirm `mem0-companion` is under `servers` in `mcp.json` |
| `hooks.jsonl` not growing | hooks file missing/stale, or wrong python_exe | Re-run `install.ps1 -Force`; check the command in `mem0-adapter.json` resolves |
| Sessions archived but **no facts extracted** | LLM down at capture time | Start `:3030`; re-run capture/backfill for the affected sessions |
| Recall finds nothing for old work | never backfilled | `python -m mem0_adapter backfill --source sessions` |
| Backfilled memories missing in a repo | backfilled records carry **no** `project_id` | set `search_scope: "mine"` |
| Bridge won't start / port busy | stale `bridge.lock` | it is reclaimed automatically (>60 s stale); delete `bridge.lock` if stuck |
| First prompt feels slow | cold path (no bridge) | `-WarmBridge $true` and/or `-RegisterTask` |
| Duplicate memories | dedupe off by default | raise `dedupe` (40–79 marks, 80–100 merges) |
| Suspect a wrong/leaked memory | — | `memory_sources <id>` → session + event range; `provenance.db` `tombstones` |
| Install aborts at pre-flight | Qdrant down, hooks dir missing, or vendor drift | read the `failed` list in the message; see §9 for the fork requirement |
| Install prints a Python `>>>` banner or `JSONDecodeError` | known PS 5.1 driver bugs | already fixed (D1–D13); see [Installation-Findings.md](./Installation-Findings.md) |
| **Memories that definitely existed are gone; search/list returns nothing** | Qdrant is serving a **different storage directory** (not a deletion) | check `points_count`; follow [§7.5](#75-memories-disappear-but-nothing-was-deleted-wrong-qdrant-store) — do **not** re-add or re-run backfill first |
| Qdrant up but `collections/mem0` shows `points: 0` right after a restart | a bare `qdrant.exe` start inherits the caller's working directory, and Qdrant's default storage is `./storage` relative to it | same section; restart through the `QdrantServer` task |

### 7.3 Run the test gates
```powershell
.\.venv\Scripts\python.exe -m pytest tests\unit -q --tb=short          # no stack needed
.\.venv\Scripts\python.exe scripts\run_conformance.py --group install  # install logic
.\.venv\Scripts\python.exe scripts\run_conformance.py --group smoke    # end-to-end
```
Groups: `install`, `smoke`, `net`, `dedupe`, `fault`, `perf`, `mini`, `eval`. Each writes a
JSON report to `<data_dir>\reports\`.

### 7.4 Safety rules support staff must respect
- **Never** write to the real `frank` scope when probing. Use a throwaway `user_id`
  (`smoke-probe-<ts>`) and delete by **point id** via Qdrant REST — `Memory.delete_user()`
  does **not** exist in mem0ai 2.2.1 and `get_all()` now requires a user/agent/run filter.
  `scratch\stack_probe.py` and `scratch\llm_roundtrip_probe.py` are the known-good patterns.
- Baseline of the real collection on this PC: **`alex` 6, `conc` 3, `frank` 2 = 11 points**
  (the `frank` pair is "nickname is Sparky" plus one leaked test fixture from session `sess-net07`).
  A lower `points_count` with no DELETE rows in `history.db` means Qdrant opened the wrong store —
  see [§7.5](#75-memories-disappear-but-nothing-was-deleted-wrong-qdrant-store).
- The upstream fork `C:\git\github\mem0-oss` is **read-only**; upstream code enters this repo
  only through `scripts\sync_core.py`.

### 7.5 Memories "disappear" but nothing was deleted (wrong Qdrant store)

**Symptom.** MCP `search_memory` / `list_memories` return empty, yet `provenance.db` still lists
the sessions and memories, and `history.db` has **no DELETE rows** for the missing facts.

**Cause.** Qdrant is serving a different storage directory than the one holding the data. Qdrant's
default `storage_path` is **`./storage` relative to the process working directory**, so any start
without an explicit path — a bare `qdrant.exe`, a fault drill, a task with no working directory —
silently opens another (usually empty) store. The data is not deleted; it is in the other folder.

**Diagnose (read-only).**
```powershell
# 0 points while you expect some = wrong store
$c = Invoke-RestMethod http://127.0.0.1:6333/collections/mem0; $c.result.points_count

# Which root is live? Its raft_state.json mtime equals the running process's start time
Get-CimInstance Win32_Process -Filter "Name='qdrant.exe'" | Select ProcessId, CommandLine
Get-ChildItem C:\git\ad-hoc\mem0-install -Directory | Where-Object Name -match 'storage|qdrant'
(Get-Item C:\git\ad-hoc\mem0-install\storage\raft_state.json).LastWriteTimeUtc

# Cross-check: was anything deleted? (ADD/UPDATE only, no DELETE = wrong store, not data loss)
# history.db lives at <stack>\data\history.db; query `history` where event='DELETE'.
```

**Recover without risking the original** — mount a *copy* on a spare port and count its points:
```powershell
$dst = 'C:\temp\qdrant-oldstore-copy'
robocopy C:\git\ad-hoc\mem0-install\data\qdrant-server $dst /E /R:0 /W:0
$env:QDRANT__STORAGE__STORAGE_PATH = $dst
$env:QDRANT__SERVICE__HTTP_PORT = '6335'; $env:QDRANT__SERVICE__GRPC_PORT = '6336'
$p = Start-Process C:\git\ad-hoc\mem0-install\bin\qdrant.exe -WindowStyle Hidden -PassThru
Start-Sleep 8
(Invoke-RestMethod http://127.0.0.1:6335/collections/mem0).result.points_count   # expected baseline
Stop-Process -Id $p.Id -Force
```

**Fix permanently (option A, used on this PC).**
1. Stop the wrong instance (`Get-Process qdrant | Stop-Process -Force`).
2. Pin the store with **absolute** paths in `<stack>\config\config.yaml`:
   ```yaml
   storage:
     storage_path: C:/git/ad-hoc/mem0-install/data/qdrant-server
     snapshots_path: C:/git/ad-hoc/mem0-install/data/qdrant-server/snapshots
   ```
3. Re-register the task **from an elevated shell** (`Register-ScheduledTask` fails with
   *access denied* otherwise): action `qdrant.exe --config-path "<abs>\config\config.yaml"`,
   working directory = the stack root, trigger AtLogOn, RunLevel Limited.
   The idempotent script used here is `C:\temp\qdrant-repoint.ps1`.
4. Verify: `points_count` back at baseline, task `Running`, and a memory query answers.

**Rule.** Never start Qdrant with a bare `qdrant.exe` or an unqualified `Start-Process` — always
through the `QdrantServer` task, or with `--config-path` given explicitly. Fault drills that
stop/start the service must do the same.

---

## 8. CLI verbs
```powershell
$env:PYTHONPATH = "C:\git\mem0-companion\adapter"
& C:\git\ad-hoc\mem0-install\.venv\Scripts\python.exe -m mem0_adapter <verb> [args]
```
`backfill` · `eval` · `install <subcmd>` · `bridge` · `conversation-mcp`

---

## 9. Does it depend on the mem0 code? Do I need the repo on the target PC?

**Short answer: you need the mem0 *stack* (installed + running). You do not need the mem0
*repo clone* at runtime — `install.ps1` asks for it once, for the vendor-drift gate, and
`-Mem0Upstream` points it at wherever your clone lives.**

Three distinct things get confused as "the mem0 code":

| Thing | Needed at **runtime**? | Needed at **install** time? |
|---|---|---|
| **mem0 local stack** — `C:\git\ad-hoc\mem0-install` (its `.venv` with mem0ai/qdrant-client/fastembed/openai/mcp, an optional `config.json`, and a memory factory such as `mem0_local.get_memory` — see [§6.7a](#67a-a-stack-that-isnt-shaped-like-this-pcs-mem0_factory)) + Qdrant on `:6333` | **Yes, required.** The adapter deliberately reuses this venv (ADR-010, "single shared venv") instead of duplicating dependencies | **Yes** |
| **mem0 upstream repo clone** — default `C:\git\github\mem0-oss`, override with `-Mem0Upstream` | **No.** The 6 upstream modules it needs are already **vendored and committed** in `adapter\core\` (`memory_core`, `hook_runner`, `flush_worker`, `mcp_server`, `memory_cli`, `telemetry`; plus the generated `_harness_id.py`) with `.sync-manifest.json` pinning commit `cae3d8cd` + per-file hashes | **Yes** — `install.ps1` step 1 runs `sync_core.py --check --upstream <Mem0Upstream>`, which rebuilds from the fork and exits 1 if it's absent (`upstream source dir not found`). Any location works; nothing at runtime reads it |
| **repo's own test venv** — `<repo>\.venv` (pytest) | No | **Yes** — the step 7 smoke gate (`run_conformance.py`) runs pytest from it, and the stack venv has no pytest. Install now checks for it **before** writing anything and prints the `py -3.11 -m venv .venv` command if missing |

So on a fresh PC you need: the mem0 stack installed and running, this repo checked out with
a `.venv` containing pytest, **and** (only because of the vendor-drift gate) a clone of the
fork — at any path you pass to `-Mem0Upstream`.

Why the gate exists: it proves the vendored `adapter\core\` still matches upstream and that
the URL-neutralising patches still apply — i.e. it is a *supply-chain* check, run at install
so drift fails loudly rather than silently.

On a machine that keeps the clone elsewhere, point at it — no path editing needed:
```powershell
git clone git@github.com:fghxu/mem0 D:\src\mem0-oss
.\scripts\install.ps1 -Mem0Upstream D:\src\mem0-oss -Mem0Install D:\stacks\CopilotMemory
```
`-Mem0Upstream` (added 2026-12-09) forwards to `sync_core.py --upstream` and is also passed
to the step-7 smoke gate via `run_conformance.py --upstream`, so both vendor checks look at
the same clone.

There is deliberately no `-SkipVendorCheck` switch: DESIGN §17 step 3 requires the check to
"fail loudly on drift", so bypassing it would be a design deviation. The parameter removes
the hardcoded *path* without weakening the guarantee.

Also worth knowing: the adapter's own package is **Python 3.11 stdlib only**
(`adapter\requirements.txt` says so) — every third-party import (`mem0`, `mem0_local`,
`fastembed`) is reached through the stack venv, either directly (hooks/MCP/bridge run on
that venv) or via `local_swap._inject_stack_path`, which prepends the stack root and its
site-packages to `sys.path`. That is why changing `-Mem0Install` is a one-parameter move
rather than a re-vendoring exercise.

---

## 10. Known limitations
- Capture happens at **session end** (`agentStop`) or pre-compact — a crashed session may
  not be captured until the next `flush`.
- Backfilled records have no `project_id`, so repo-scoped recall won't surface them.
- spaCy is not installed in the stack venv, so lemma-based BM25 scoring is semantic+BM25
  only (parity with the stack, not a defect).
- Stage-3 eval (50-question set over the full corpus) is not yet authored; the gate test
  skips until it exists.
- Windows PowerShell 5.1 has several native-argument quoting traps; the install drivers are
  now verified on both 5.1 and pwsh 7 (see [Installation-Findings.md](./Installation-Findings.md)).
