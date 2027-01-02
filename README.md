# Mem0 Companion

Local-first memory, transcript archive, and coding-agent companion for **VS Code Copilot**, **Copilot CLI**, **Claude Code**, and **Codex**.

Mem0 Companion records coding-agent sessions, archives and indexes their transcripts, extracts durable memories into a local Mem0/Qdrant stack, and recalls relevant memories during later work. A separate stdio MCP server (`mem0-companion`) adds provenance-aware memory operations, archive search, conversation reopen, and Dream wiki tools.

The package version in this source tree is **1.0.0** (`mem0_adapter.__version__`). The repository also contains post-1.0.0 changes on `feature/dreaming-phase-1a`, including the Mem0 Dream pipeline. The installer is Windows-oriented (`install.ps1` / `uninstall.ps1`); much of the Python package and the Dream scheduler are cross-platform.

> **Privacy model:** Mem0 cloud endpoints and telemetry are disabled in adapter code. The stack, Qdrant, embeddings, bridge, and default extraction LLM are expected to remain local/loopback. A remote OpenAI, Anthropic, or AWS Bedrock provider requires deliberate configuration; non-loopback `base_url` values and Bedrock are gated by `llm.allow_cloud_egress=true`, but this is not a network firewall: direct OpenAI/Anthropic providers with an empty `base_url`, inherited stack/vector-store config, plain HTTP remote URLs, and raw `MEM0_API_URL` have verified caveats. See [SECURITY.md](docs/SECURITY.md) and [IMPLEMENTATION_STATUS.md](docs/IMPLEMENTATION_STATUS.md).

## Capabilities

| Area | Implemented behavior |
|---|---|
| Automatic capture | Hooks record session/prompt/tool/stop events; the detached flush worker resolves the transcript, archives it, extracts memories through the configured LLM provider, and records provenance. |
| Archive + search | Raw transcript bytes are copied to `<data>/archive/<machine>/<session>/events.jsonl`; SQLite FTS5 backs `conversation_search`; archived sessions render to Markdown. |
| Recall | First-prompt recall, on-demand trigger/hashtag recall, and optional mid-session bridge recall; ranking combines hybrid vector/BM25 score, recency, project affinity, tags, recurrence, and decay. |
| MCP companion | `conversation_search`, `conversation_open`, `conversation_list`, `memory_search`, `memory_add`, `memory_list`, `memory_update`, `memory_delete`, `memory_sources`, and optional `wiki_list` / `wiki_read`. |
| Provenance | SQLite `provenance.db` links memories to sessions, event ranges, capture spans, tags, dedupe marks, and tombstones. |
| Dream | Offline plan/apply maintenance for verification, deduplication, consolidation, synthesis, verified procedures, categories, orientation, decay, and optional wiki pages. Disabled by default. |
| Multi-harness | VS Code / Copilot CLI share one hooks file and data directory; Claude Code uses a managed block in `~/.claude/settings.json` and its own sibling data directory; Codex uses `notify`, managed `hooks.json`, `[mcp_servers]` in `config.toml`, and its own sibling data directory. Reads are federated across sibling `*-plugin` directories; writes go to the primary directory. |
| Operations | `status`, `doctor`, `backfill`, `eval`, `migrate`, `bridge`, `conversation-mcp`, and `dream` CLIs; conformance groups and a large pytest suite. |

## Quick start

For a new Windows PC, the regular-user workflow installs the Mem0/Qdrant stack and then the companion without cloning `mem0-oss`. Replace `<user_name>` with the Windows username and adjust the repository path if needed:

```powershell
# 1. Install Python 3.11 alongside any existing Python version
winget install Python.Python.3.11

# 2. Authenticate Hugging Face; enter your token when prompted
# Do not paste the token into this file or share it in chat.
hf auth login --force
hf auth whoami

# 3. Install Mem0 and Qdrant under %USERPROFILE%\.mem0\mem0-oss
cd C:\git\github.com\mem0-companion
.\scripts\install-mem0-stack.ps1 -Python "C:\Users\<user_name>\AppData\Local\Programs\Python\Python311\python.exe"

# 4. Install mem0-companion using that stack and the vendored adapter/core
.\scripts\install-mem0-companion.ps1 -Mem0Install 'C:\Users\<user_name>\.mem0\mem0-oss'
```

If Python 3.11 is already detected, you can omit `-Python`. The explicit path is useful when another Python version, such as 3.13, is also installed.

The stack installer requires **Python 3.11.x** (the current dependency lock does not support Python 3.13), installs the locked, hash-verified Mem0 dependencies, verifies the Qdrant archive SHA-256, and initializes the local dense and BM25 embedding models in the stack's `models\fastembed` cache. It preserves existing `.env`, `config.json`, `mem0_local.py`, and `qdrant-config.yaml` files. It expects an OpenAI-compatible extraction LLM at `http://127.0.0.1:3030/v1` by default; this installer does not install an LLM server or write an API key. Use `-NoStart` to leave Qdrant stopped, or `-WhatIf` to preview paths without changing anything.

For an online OpenAI-compatible LLM, set `MEM0_LLM_API_KEY` in the user environment and pass `-LlmBaseUrl`, `-LlmModel`, and `-AllowCloudEgress` to `install-mem0-companion.ps1`. The installer verifies the configured endpoint and never writes the key. For VS Code, pass `-InstallVsCode` to install it with winget when it is missing.

For an existing stack, use the underlying driver directly (add `-SkipVendorCheck` for a regular-user install without the upstream clone):

```powershell
# Preview planned install targets and writes
.\scripts\install.ps1 -Mem0Install C:\path\to\mem0-stack -WhatIf

# Install for VS Code Copilot
.\scripts\install.ps1 -Mem0Install C:\path\to\mem0-stack -HookCoverage medium

# Install for other harnesses (or all)
.\scripts\install.ps1 -Harness claude-code
.\scripts\install.ps1 -Harness codex
.\scripts\install.ps1 -Harness all
```

See [DEPLOYMENT_OPERATIONS.md](docs/DEPLOYMENT_OPERATIONS.md) for the complete checklist and parameter semantics.

### Optional scheduled tasks

These tasks are **not installed by default**. Choose only the feature you need.

**Warm recall bridge at sign-in** — registers `mem0-adapter-bridge`:

```powershell
.\scripts\install.ps1 -Mem0Install 'C:\Users\<user_name>\.mem0\mem0-oss' `
    -Mem0Factory 'mem0_local:get_memory' -SkipVendorCheck -WarmBridge -RegisterTask

Get-ScheduledTask -TaskName 'mem0-adapter-bridge' | Select-Object TaskName, State
```

**Dream maintenance schedule** — registers `\Mem0CompanionDream`. Dream is disabled by default; enable it in `dream.enabled` and review [DREAM_MECHANISM.md](docs/DREAM_MECHANISM.md) before enabling apply mode. The default schedule is daily at `02:30` in plan mode:

```powershell
$env:PYTHONPATH = Join-Path (Get-Location) 'adapter'
$env:MEM0_CODE_DATA_DIR = Join-Path $env:USERPROFILE '.mem0\vscode-copilot-plugin'
& 'C:\Users\<user_name>\.mem0\mem0-oss\.venv\Scripts\python.exe' -m mem0_adapter dream schedule --install --json
& 'C:\Users\<user_name>\.mem0\mem0-oss\.venv\Scripts\python.exe' -m mem0_adapter dream schedule --status --json
```

Reload the editor/host after installation so hooks and MCP registration are picked up. Remove integration state with `.\scripts\uninstall.ps1`; data is preserved unless `-PurgeData` is explicitly supplied. Dream scheduler entries are managed separately with `dream schedule uninstall`.

## Repository layout

```text
adapter/
  core/                    vendored mem0-oss agent-plugin-core (managed by scripts/sync_core.py)
  mem0_adapter/            adapter package (capture, recall, MCP, Dream, install, diagnostics)
  mem0_adapter/dream/      Dream pipeline and scheduler
scripts/                   install.ps1, uninstall.ps1, regular-user installers, sync_core.py, run_conformance.py, patch helpers
tests/                     unit, integration, smoke, fault, perf, eval, fixtures, acceptance checklists
docs/                      generated documentation package
docs/design-and-specs/     historical specifications, designs, patches, and implementation logs
```

## Documentation package

- [USER_GUIDE.md](docs/USER_GUIDE.md) — day-to-day use for end users.
- [TECHNICAL_GUIDE.md](docs/TECHNICAL_GUIDE.md) — technical support and system administration guide.
- [DEVELOPER_GUIDE.md](docs/DEVELOPER_GUIDE.md) — contributor manual: environment, code map, interfaces, schemas, LLM/database patterns, testing, and change recipes.
- [ARCHITECTURE.md](docs/ARCHITECTURE.md) — system architecture, components, boundaries, and design constraints.
- [DATA_FLOW.md](docs/DATA_FLOW.md) — end-to-end capture, recall, MCP, backfill, Dream, and migration flows.
- [DREAM_MECHANISM.md](docs/DREAM_MECHANISM.md) — Dream stages, budgets, validation, commit journal, rollback, and scheduling.
- [MEMORY_LIFECYCLE.md](docs/MEMORY_LIFECYCLE.md) — creation, reinforcement, dedupe, decay, archival, deletion, and restoration.
- [CONFIGURATION_REFERENCE.md](docs/CONFIGURATION_REFERENCE.md) — every configuration key, default, environment override, and validation rule.
- [DATABASE_SCHEMA.md](docs/DATABASE_SCHEMA.md) — SQLite schemas, Qdrant payloads, and on-disk layouts.
- [API_REFERENCE.md](docs/API_REFERENCE.md) — CLI commands, MCP tool contracts, hook contracts, and bridge HTTP endpoints.
- [DEPLOYMENT_OPERATIONS.md](docs/DEPLOYMENT_OPERATIONS.md) — install, upgrade, scheduling, backup, migration, and uninstall operations.
- [SECURITY.md](docs/SECURITY.md) — trust boundaries, local-only enforcement, redaction, secret handling, and destructive-operation safeguards.
- [IMPLEMENTATION_STATUS.md](docs/IMPLEMENTATION_STATUS.md) — source-verified feature matrix, implementation-status classification, discrepancy report, and live-verification gaps.
- [TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md) — symptom-driven diagnostics and recovery.
- [TESTING_GUIDE.md](docs/TESTING_GUIDE.md) — test organization, commands, doubles, gates, and known environment issues.
- [FAQ.md](docs/FAQ.md) — concise answers about behavior, scope, privacy, and limitations.
- [CHANGELOG.md](CHANGELOG.md) — version and feature history.
- [Design archive](docs/design-and-specs/) — original specs, designs, reviews, patches, and implementation logs.

## Development

Runtime under test is the existing local stack venv (`C:\git\ad-hoc\mem0-install\.venv\Scripts\python.exe`, Python 3.11, mem0ai 2.2.1). It has no pytest, so the repository carries its own test venv:

```powershell
uv venv .venv --python 3.11
uv pip install --python .venv\Scripts\python.exe pytest
.\.venv\Scripts\python.exe -m pytest tests\unit -q --tb=short -x
```

The full unit suite has two known environment-specific failures; see [TESTING_GUIDE.md](docs/TESTING_GUIDE.md#known-test-environment-issues). Test runs in the isolated suite are intended not to contact cloud endpoints (static and runtime audits; see [SECURITY.md](docs/SECURITY.md)), but a deliberately configured remote provider can still contact its endpoint.

## Important limitations

- `install.ps1` / `uninstall.ps1` target Windows PowerShell 5.1 / pwsh 7 and a Windows stack layout; POSIX installation is manual and not provided by those drivers.
- Codex `notify` payloads contain only the turn's user and assistant messages; Codex capture is archived as `provenance_quality="message-only"`, not as a full transcript.
- Dream is disabled by default (`dream.enabled=false`) and defaults to `plan` mode; applying changes requires explicit configuration/CLI selection and validated operations.
- Several declared configuration keys are validated and persisted but have no runtime consumer in this tree; see [CONFIGURATION_REFERENCE.md](docs/CONFIGURATION_REFERENCE.md#validated-but-currently-unused-keys) and [Architectural findings](docs/ARCHITECTURE.md#implementation-findings-and-constraints).
- Local-only guardrails are source/config checks and tests, not an OS firewall; see [IMPLEMENTATION_STATUS.md](docs/IMPLEMENTATION_STATUS.md) and [SECURITY.md](docs/SECURITY.md) for verified egress and stack-topology caveats.
- Real-host acceptance, migration, cloned-store Dream calibration, and some live integration tests require an operator-controlled Qdrant/LLM stack; see [TESTING_GUIDE.md](docs/TESTING_GUIDE.md) and [TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md).

