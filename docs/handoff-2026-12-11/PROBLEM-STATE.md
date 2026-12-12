# Problem state — companion capture / Bedrock (transcribed brief, 2026-12-11)

> **Source:** photo `C:\Users\Frank\Desktop\20261211_175851.jpg` (handoff brief displayed on the dev
> machine). Transcribed here so the content is durable and greppable. Wording is the brief's own;
> spans that were highlighted in a monospace style in the original are rendered as `code`, bold is
> preserved. Nothing in this document was re-measured while transcribing — the measurements below are
> exactly as the brief states them.

## Current state

- **mem0Local works separately.** Explicit `remember` succeeded on Bedrock after installing `boto3`,
  applying the temperature workaround below, and restarting its MCP process. That write did not go
  through companion capture and does not prove provenance works.
- **Companion capture is broken.** Last measured: `provenance.db` had **0 sessions / 0 memories**,
  `archive-index.db` had **0 conversations**, and `evidence.sqlite3` had **72 events / 3 flushes stuck
  at `prepared`**. Pending jobs were in `%USERPROFILE%\.mem0\mem0-plugin\pending`; its
  `flush-worker.log` showed `no-session-id`. The hook evidence and registry are under
  `%USERPROFILE%\.mem0\vscode-copilot-plugin`.
- **Companion Bedrock is not verified end to end.** Config loads with `allow_cloud_egress=true` and a
  direct Anthropic Messages request worked. But the installed `mem0_adapter.local_stack:get_memory`
  factory still enforces a loopback LLM (`local_stack.py::check_llm`), including via
  `llm_provider.py::_build_memory`. Also, `llm.api_key_env` is not set to a valid variable name; it is
  meant to reference a variable, not contain a token. Do not copy the setting value or raw audit log
  to the dev PC.

## Bedrock compatibility: omit `temperature`

Bedrock rejected `temperature` for `us.anthropic.claude-haiku-5-5` in `us-east-1` with "`temperature`
is deprecated for this model." **Omit the field from the outgoing request**; setting it to `0` still
sends it. On this PC, mem0Local's installed `mem0\llms\aws_bedrock.py` was patched to omit it from
Converse `inferenceConfig` and the Anthropic `InvokeModel` body. The successful `remember` verified the
active path after an MCP restart, not every request path.

On the dev PC, verify that the chosen SDK/provider does not reinsert a default: assert `temperature` is
absent from the actual outbound payload for this model, including any fallback in use. Prefer a durable
provider fix over the local `site-packages` patch, which an upgrade can overwrite. Do not remove the
setting globally for models that support it.

## Suggested fix order

1. **Fix payload handling, not registration.** Normalize Copilot's `sessionId` to the canonical
   `session_id` once at the adapter boundary, before evidence, scheduling, and handoff. Keep legacy
   `session_id` support; `transcript.py` already accepts `transcriptPath`. See `dispatcher.py::run`,
   `memory_core.py::_session_id`, and `hook_runner.py`. `docs/handoff-2026-12-09/SPEC.md` (Q13) keeps
   exactly **one camelCase hook key per event**. The old camelCase + PascalCase registration triggered
   two **hook invocations**, not a proven pair of MCP calls (`docs/update_install.md`, F5). Legacy VS
   Code Local is backfill-only in this design; no retirement date was verified.
2. **Use one data directory end to end.** Ensure dispatcher, evidence, pending/recovery, worker, and
   registry use the same resolved path (e.g. explicitly propagate `MEM0_CODE_DATA_DIR`). `--harness
   copilot` alone does not select `vscode-copilot-plugin`. Preserve the vendored-core sync contract
   (`scripts/sync_core.py`).
3. **Prove `preCompact` first at current `medium` coverage.** Idle/periodic scheduling checks the legacy
   `api_key()` plus auto-flush settings; confirm the hook process's effective settings, then use an
   adapter-appropriate readiness check rather than a legacy cloud key. Do not just switch to `full`:
   `install.py` renders `sessionEnd` as `session-end`, which the dispatcher currently rejects. If
   end-of-session flush is wanted, explicitly route and test it.
4. **Verify the actual extraction and source lookup.** Use a supported Bedrock-capable factory/config
   with env/keyring credentials if cloud use is approved; keep local-only defaults intact. Reuse the
   existing memory ID to session join (`capture.py`, `provenance.py`). Expose the stored `source_agent`
   and workspace/location through `memory_sources`, and source a reliable display title. If explicit
   `mem0Local.remember` writes also require provenance, handle that write path separately with real
   session context; do not infer links from memory text.

## Acceptance

**Acceptance:** In an isolated dev store, replay a synthetic Copilot session through the rendered hooks
and worker. Verify one dispatch per event, the same session ID throughout, a completed flush, an
indexed/openable archive, and a memory ID whose `memory_sources` result identifies the right harness,
title, and location. Replay once to check for duplicates. Only then consider backfill/recovery of old
jobs; keep existing evidence intact.

## Transcription notes

- Reproduced exactly as displayed, including literal wording such as `us.anthropic.claude-haiku-5-5`
  and the `, F5)` citation in fix-order item 1.
- Backtick spans were recovered from the original's monospace/highlight formatting, not guessed from
  meaning; bold spans match the original emphasis.
- The photo is the only source for these claims. Treat "last measured" figures as the brief's
  snapshot, not as current truth on this machine.
