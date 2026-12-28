# PROGRESS.md — working state

*(The implementing agent's durable memory. **Update at every commit.** A fresh session starts by reading `docs\design-and-specs\KICKOFF.md` + this file, then only the current step's doc sections. Keep each session note ≤ 5 lines, append-only.)*

## 2026-12-13 — Live MCP test round: 2 host-only bugs fixed, `remove` is the default

**Live rows now PASS:** PI-ACT-02/03/04/05/07/08/09/11/12/14/16/17/18
(`2bfffb4`). Only PI-ACT-15 (manual UI clicks) stays operator-only.

**Bugs only the real host could surface** (`283a972` + this commit):
`conversation_mcp.py` omitted `adapter/core` from its bootstrap, so every
`import memory_core` failed in VS Code (TC-PI-60..62 subprocess tests); and
`memory_sources` hardcoded "tombstoned by dedupe", mislabelling a user delete
(TC-PI-53b).

**PI-6.4 landed:** `-SingleSurface` default is now **`remove`** (TC-PI-47) —
V-PI-01/09 answered live. `uninstall.ps1` prints the `.bak-<UTC>` path instead of
guessing the entry back. SPEC/DESIGN annotated as superseded.

**Suite:** 847 unit + 177 smoke green. Pre-existing flakes, not ours:
`test_two_writers_no_interleaving` (concurrent subprocess writers) passes in
isolation.

**Next action:** restart `mem0-companion` to pick up the tombstone message fix;
operator runs PI-ACT-15 and starts `:3030` for a full-extraction `memory_add`.

---

## 2026-12-13 — Provenance-integrity release: Phase A + B green, host checklist run

**Commits (on red-tests baseline `5cf2dbb`):** `0e5617c` A1 `session_context.py`;
`646298b` A2 `archive_sync.py` + cursor; `b08409e` A3+A4 `memory_add` + reopen
contract; `ac73bed` A5 installer surface/coverage + dispatcher sync-on-stop;
`501ea62` Phase B `memory_list/update/delete`. Suite: 842 unit + smoke green
(`python -m pytest tests\unit tests\smoke`).

**A6 checklist:** surface applied live (`apply-surface --disable-local allowlist`
→ `mem0-local` tools = list/update/delete, idempotent). PASS: PI-ACT-01/02(cfg)/
06/08/09/10/11/12/13/14/16/19/20 (+18 unit). PENDING (operator, live-chat only):
PI-ACT-03/04/05/07(timing)/15/17/18(live) — steps recorded in
`tests\acceptance\PROVENANCE-HOST-CHECKLIST.md`.

**Deviations:** `-SingleSurface` default stays `allowlist` (remove awaits
V-PI-01/09 host confirmation). Live `memory_add` extraction hit a transient LLM
JSON parse error (`status:error retryable:true`, archive kept) — contract held.
`test_s402` medium key set updated for PI-3.9. Fixed a pre-existing (baseline
`5cf2dbb`) cross-suite leak: unit `test_f5_*` left `autoschedule._logged` /
`_probe_cache` populated, failing smoke S503/S506 only in a combined run —
autouse `_clear_autoschedule_caches` fixture in `tests\smoke\conftest.py`.

**Next action:** operator runs the PENDING rows in a fresh VS Code chat (restart
first so the new MCP tool list loads); then flip `-SingleSurface` default to
`remove` once PI-ACT-02/03 pass live.

---

## 2026-12-13 — TC-ACT live run: two reopen bugs found and fixed (`e1e89f9`)

**Live install:** `install.ps1 -HookCoverage full -Force` at 03:03 (host `vscode`,
scope `global`/default, filter `{'user_id': 'frank'}`, LLM :3030 up). Hooks point at
the repo working tree, so code fixes are live without reinstall.

**Diagnosis:** user's "no save/recall" was a timing race — capture finished 03:15:18,
~2 min after the recall question at 03:13:18; 10 memories verifiably in Qdrant.

**Fixed (red→green):** `reopen.status_for` rejected live archives (capture stores
`archive_path` as a *directory* holding `events.jsonl`; the check required a file) and
`capture.resolve_host` recorded `host="unknown"` because the copilot-events parser's
placeholder shadowed `cfg.host` — reopen could never offer a verified resume command.
Tests: `test_reopen_10/11/12`, `test_unknown_parsed_host_falls_back_to_config_host`.

**Next action:** user re-asks the recall question in a NEW chat for TC-ACT-02/03/07
evidence (fact now saved); TC-ACT-04 reopen evidence comes from a *new* capture (old
registry row keeps `host=unknown`; do not mutate data). Then TC-ACT-01/05/06, TC-HAR-09/10.

---

## 2026-12-13 — Phase 5 (installer/backfill/docs) GREEN — release code-complete

**Done:** harness-aware `install.py` verbs + dispatcher `notify` action (`1598be5`);
`install.ps1`/`uninstall.ps1` `-Harness`/`-HooksFile`/`-UpgradeScope` + uninstall
settings/config-toml seams + `harness-targets` + `--plugin-data-dir` data-dir routing
(`3618ec2`); `backfill --source claude|codex` with parser-derived source_agent
(`e392342`); User-Manual capability matrix + TEST-PLAN TC-BKF-11…15 (`0cefd29`).
V-01/V-02/V-08 verified from installed hosts; V-03/V-04 stay OPEN (claude/codex resume
unverified — not in `scoping.VERIFIED_RESUME_HOSTS`). No migration, no `user_id` change.

**Tests:** full unit + integration + smoke + fault + perf + net-audit + eval gates green
(`sync_core --check` OK). Known flakes only: `test_two_writers_no_interleaving`
(timing; 4/4 pass in isolation), S503/S506 combined-run ordering.

**Next action:** operator manual steps — TC-ACT-01/02/03/05/06/07 + TC-ACT-04 in the live
VS Code host, TC-HAR-09/10 via `install.ps1 -Harness claude-code` / `-Harness codex`
(then `-UpgradeScope` if the legacy `repo` default should be upgraded).

---

## 2026-12-13 — Provenance-integrity release (next work)

**Authority for the next work:** `docs\design-and-specs\PROVENANCE-INTEGRITY-SPEC.md` +
`docs\design-and-specs\PROVENANCE-INTEGRITY-DESIGN.md` (revision 1). They supersede
UNIVERSAL-MEMORY-SPEC FR-SAVE-05 (`memory_add` optional), FR-PRV-03/05 (reopen),
the §4.5 MCP surface split, and the `vscode` MCP-target/coverage assumptions.
The analysis and the corrections applied to it are in
`docs\design-and-specs\20261213-145958-analysis.md` and `docs\design-and-specs\20261213-145958-response.md`.

**Why:** post-implementation testing found four gaps — two memory surfaces, no
session binding for MCP writes, archive/index delayed behind the 300 s idle
flush, and `copilot --resume` presented as a VS Code IDE reopen — plus a fifth
found during verification: the installer wrote `Code\User\mcp.json` while the
live tools came from `.copilot\mcp-config.json`.

**Review 2 (2026-12-13, `8710130`) — all 10 findings accepted and applied.**
Dispositions: [docs/design-and-specs/PROVENANCE-INTEGRITY-REVIEW-2-RESPONSE.md](docs/design-and-specs/PROVENANCE-INTEGRITY-REVIEW-2-RESPONSE.md).
Key corrections: mem0 2.x call shapes (`get_all(filters=, top_k=)`,
`update(text=)`); Phase A+B ship in one release; the stop-time sync must derive
`title`/`session_start`/`host`/`workspace` before indexing and capture must
backfill them; `ui_steps` is a list with no render placeholder; manual sessions
short-circuit reopen; `memory_id` alias; `cwd` required in instructions; writes
go through `llm_provider.memory`; `_servers_key` + `uninstall.ps1`; the manual
id uses the injected date as-is.

**TDD state:** the new tests are intentionally red:
`tests/unit/test_session_context.py`, `test_archive_sync.py`,
`test_memory_add.py`, `test_reopen_contract.py`, `test_mcp_surface.py`, and
`test_memory_crud.py` (Phase B). The manual gate is
`tests/acceptance/PROVENANCE-HOST-CHECKLIST.md`.

**Next action:** implement Phase A exactly as
`PROVENANCE-INTEGRITY-DESIGN.md` §12 says — `session_context.py`,
`archive_sync.py`, `memory_add`, the reopen contract, and the MCP surface
resolver. Do **not** run any identity migration and do **not** change
`config.json` `user_id`. Then run the host checklist.

---

## 2026-12-12 — Direction change: universal memory (foundation, complete)

**Authority for the next work:** `docs\design-and-specs\UNIVERSAL-MEMORY-SPEC.md` +
`docs\design-and-specs\UNIVERSAL-MEMORY-DESIGN.md`. They supersede SPEC ADR-009 scoping and
DESIGN §5.4/§6.2/§12.1/§14.

**What changed (revision 3 after the latest review):** Phase 0 is a **scope
fix only** — default `scope=global`, configured `user_id`, no payload rewrite,
no config `user_id` rewrite. `repo`/`dir` remain opt-in and narrow by
`project_id` only; `app_id`/`agent_id` are provenance. Project/workspace is
ranking + provenance. Identity unification to `default` is an optional Phase 2
(approval-gated, config-last). Reopen evidence is Phase 1; `-UpgradeScope` is a
Phase 5 installer convenience. Codex and Claude Code are later phases with
actual-host tests.

**TDD state:** the new test files are intentionally red. They live in
`tests/unit/test_scoping.py`, `test_reopen.py`, `test_capture_context.py`,
`test_mcp_universal.py`, `test_harnesses.py`, and `test_migrate.py`, with
fixtures under `tests/fixtures/` and the manual checklist under
`tests/acceptance/`.

**Next action:** implement Phase 0 exactly as `UNIVERSAL-MEMORY-DESIGN.md` §12
says — `scoping.py`, config `search_scope=global`, local-swap filter builder,
sync_core scope patch, TC-UNI-01…14. Do **not** run any identity migration; it
is not a prerequisite. Then run the Phase 0 actual-host checklist
(TC-ACT-01/02/03/05/06/07); reopen checks are Phase 1 (TC-ACT-04).

## 2026-12-13 — Phase 0 (Copilot scope fix) GREEN

**Done:** `adapter/mem0_adapter/scoping.py` (SCOPES/DEFAULT_SCOPE/DEPRECATED_SCOPES,
`resolve_scope`, `build_search_filters`, `resume_command`, `create_core_search_filters`);
config `search_scope=global` + `search_scope_source`/`host` keys + legacy-`repo` preserve+warn;
`local_swap` delegates to scoping; `sync_core` SWAP_PATCH rebinds `SEARCH_SCOPES`/
`DEFAULT_SEARCH_SCOPE`/`_search_filters`; `adapter/core` regenerated (`--check` OK). No
migration, no `user_id` change, no `app_id`/`agent_id` in repo/dir filters.

**Tests:** TC-UNI-01…14 + config + local_swap + vendoring + swap_live all green (integration
1 skip = LLM :3030 offline). Remaining unit reds are the Phase 1/2 specs (harnesses,
capture_context, reopen, mcp_universal, migrate, conversation_mcp `machine?`, recall rec_13).

**Next action:** Phase 1 per §12 — `harnesses.py`, `capture_context` through
handoff/flush_worker/local_flush_session, `reopen.status_for`, `memory_search`/`memory_add`/
`machine?` in `conversation_mcp.py`; then TC-ACT-04. Phase 0 actual-host checklist
(TC-ACT-01/02/03/05/06/07) still needs the live VS Code host run by the operator.

---

## 2026-12-13 — Phase 1 (provenance/reopen + worker context) GREEN

**Done:** `harnesses.py` (profiles for vscode/copilot-cli/claude-code/codex, `vscode-copilot`
alias, `get()` fallback, `detect()` env order, `parser` property); `reopen.py`
(`status_for`: recorded host + specific registry session row + on-disk archive, never
fabricates a command/path); `scoping.command_verified`; `handoff.enqueue` persists
`capture_context`; `sync_core` FLUSH_CAPTURE_CONTEXT_PATCH injects `hook_input["_capture_context"]`
in the vendored `flush_worker` (regenerated, `--check` OK); `dispatcher` builds the capture
context and applies the harness profile (config `source_agent` still wins — S714);
`local_flush_session` applies the handoff identity + optional repo snapshot;
`local_search_memories` attaches `reopen.status_for` per hit (registry errors degrade to
`reopenable=False`); `recall.format_recall` rewritten per §6.1 (recorded host, workspace tail,
three footer forms, never a fabricated resume command); `conversation_mcp` gains `memory_search`
(`_meta` workspace from params, client cwd for repo/dir with global degrade, redacted text,
reopen fields), `machine?` optional read filter (reads default to all machines), and reopen
fields on `memory_sources`; `claude_code_jsonl`/`codex_jsonl` parser stubs registered;
`capture.build_metadata` records `host`/`provenance_quality`. No migration, no `user_id` change.

**Tests:** TC-HAR-*, TC-CTX-01…04, TC-REC-08/13, TC-MCP-08…13, conversation_mcp `machine?`
all green. Legacy footer assertions in `test_trigger.py` (TC-OND-06) and
`test_dispatcher_recall.py` (TC-DIS-03) updated to the §6.1 no-fabrication contract. Full unit
suite green except the 11 Phase 2 `test_migrate` errors (module not yet written); integration
green except the 4 Phase 3/4 `test_harness_live` parsers/viewer cases. Smoke S503/S506 are a
pre-existing combined-run ordering flake (verified on the Phase 0 baseline worktree; pass in
isolation and in the smoke-only run).

**Next action:** Phase 2 `migrate.py` (build_inventory, classify_point from the scroll-record
point id, rollback_operations, assert_capture_idle, apply_actions backup→set→verify→config-last)
to green `test_migrate.py`; live migration stays optional and never touches the real identity
without approval. TC-ACT-04 (reopen in the actual VS Code host) is ready to run.

---

## 2026-12-13 — Phase 2 (optional identity migration) GREEN — nothing applied

**Done:** `migrate.py` with the pure seams (`build_inventory`, `classify_point` — point ID from
the scroll record, never `payload.id`; `rollback_operations` — restore a prior `migrated_from`,
delete originally-absent keys, changed points only; `assert_capture_idle`; `apply_actions` —
backup→set→verify→config-last) plus a stdlib-urllib `QdrantRest` adapter (loopback-only), an
approval-file loader, an apply journal for rollback, and the `migrate` CLI verb
(`--inventory-out/--approve/--apply/--verify/--rollback/--yes`, registered in `__main__`);
`--rehearse` implements FR-MIG-08 (copy → apply → verify → rollback → verify-original →
drop copy). **No migration was run; `config.json` `user_id` unchanged; the real collection
was only scanned read-only.** Apply/rollback and `--rehearse` were verified end-to-end
against throwaway `mem0_test_*` collections (created and deleted).

**Tests:** all 11 `test_migrate.py` cases green; full unit suite green; smoke green;
integration green except the 4 Phase 3/4 `test_harness_live` parsers/viewer cases.

**Next action:** Phase 3/4 — Claude Code + Codex parsers, archive/viewer support
(`viewer.render_claude_code`, `parsers.codex`), green `test_harness_live.py`, then
TC-HAR-09/10 in the installed hosts. TC-ACT-01…07 + TC-ACT-04 operator results still pending.

---

## 2026-12-13 — Phase 3/4 (Claude Code + Codex parsers) GREEN at fixture level

**Done:** `parsers/claude_code.py` (v1: JSONL transcript, active branch via
uuid/parentUuid, sidechain/meta lines excluded, tool_use/tool_result blocks,
archive-dir replay, suspect ratio) and `parsers/codex.py` (v1: transcript parse +
`parse_message_only` fallback with `provenance_quality="message-only"`, never
requiring `transcript_messages`) replace the Phase 1 stubs; registry updated.
`viewer.render_claude_code` renders a Claude transcript/archive to Markdown.
`archive.write_messages` writes the normalized-v1 `messages.jsonl` archive;
capture meta gains `format` + `provenance_quality` discriminators (DESIGN §8.3);
`capture_session` selects the parser from `capture_context["parser"]` and runs the
Codex message-only path when no transcript exists. `VERIFIED_RESUME_HOSTS`
unchanged — claude/codex resume commands stay unverified until TC-HAR-09/10.
Backfill `--source claude/codex` intentionally NOT added (V-01/V-08 discovery
paths unverified; DESIGN forbids hardcoding unverified directories).

**Tests:** all 4 `test_harness_live.py` cases green; full unit + integration +
smoke green (only the permanent LLM-down skips remain).

**Next action:** operator runs TC-HAR-09/10 (Claude Code / Codex ↔ VS Code
round-trips in the installed hosts; both CLIs detected on this machine). On
pass, add `claude-code`/`codex` to `VERIFIED_RESUME_HOSTS`. TC-ACT-01…07 +
TC-ACT-04 operator results still pending.

---
**Updated:** 2026-12-08 (session 6 — ALL 14 BUILD STEPS COMPLETE + install.ps1 FIXED and RUN)
**Current step:** 14 COMPLETE (mechanism) — stage-3 eval gate + package CLI (TC-BKF-10, TC-EVL-04) — full suite 288 passed, 1 skipped (the stage-3 gate — needs only `tests/eval/questions/full50.jsonl`; LLM is UP). ALL 8 conformance groups green (install/smoke/net/dedupe/fault/perf/mini/eval).
**Next step:** NONE for the build plan. **`install.ps1` is fixed and has been RUN on this PC
(exit 0, PS 5.1 + pwsh 7, LLM down)** — see session note (5) and `docs\design-and-specs\Installation-Findings.md`
§5. Reload the VS Code window to pick up the `mem0-companion` MCP server + hooks. Remaining
user-driven item: the stage-3 production run — LLM is UP (:3030, verified); author `tests/eval/questions/full50.jsonl`
(50 questions over the real 177-session corpus), then
`python -m mem0_adapter eval --questions tests/eval/questions/full50.jsonl --scope <scratch-uid>`
(or run `pytest tests/eval/test_full_eval_gate.py`). The gate test skips until those
prerequisites exist.
**Last commits:** `fix(scratch): safe cleanup for the saved stack probes` → e6d9c78 `fix(install): make install.ps1/uninstall.ps1 run end-to-end on Windows (D1-D13)` → f771148 `docs(install): record install.ps1 verification findings`
**Repo:** `C:\git\mem0-companion` is now a git repo (`main`, no remote). Commits: 8696143 skeleton, 8c63dd0 config.
**Test runner:** repo venv `C:\git\mem0-companion\.venv\Scripts\python.exe -m pytest tests\<category> -q --tb=short -x`
(the stack venv `C:\git\ad-hoc\mem0-install\.venv` has **no pytest and no pip** — use `uv` for repo tooling;
`conftest.py` at repo root puts `adapter\` on `sys.path`).

## Handoff-2026-12-09 conformance (session 7, started 2026-12-09)

**Authority switched to `docs\design-and-specs\handoff-2026-12-09\{SPEC,DESIGN,TEST-PLAN}.md`** (186 cases, 16
interview decisions, 16-step build order). The repo already implemented steps 1-14 against the
*older* `docs\design-and-specs\*.md` set, so this session is a **delta** pass, not a rebuild. Baseline before any
edit: `307 passed, 1 skipped`; `sync_core --check` OK; fork clean.

**Gap analysis (mechanical):** 186 plan IDs vs 170 IDs referenced in `tests\` → **64 unimplemented
IDs**: HST 9, PYW 10, XPL 5, SEC 4, NET 5, LLM 15, INS 4, FLT 4, SWP 3, CAP 1, DDP 2, PAR 1, TRA 1.
The three structural deltas behind most of them: (a) hooks must register **one camelCase key per
event** (the old code rendered both spellings — R-HST-01 forbids it), (b) `platforms.hook_python`
+ `pythonw` stdio safety, (c) `llm_provider.py` dual-dialect extraction provider.

| Batch | Cases | Status |
|---|---|---|
| A | TC-XPL-01..05, TC-PYW-01..06 + config surface (`hook_python`, `transcript_search_roots`, `llm.*`) | DONE 2026-12-09 (27 + 38 tests; suite 372 passed / 1 skipped) |
| B | TC-PYW-08/09/10 + TC-DIS-07 (pythonw stdio safety) | DONE 2026-12-09 (19 tests; suite 415 passed / 1 skipped) |
| C | TC-HST-01..08 (single camelCase spelling) | DONE 2026-12-09 (24 tests; suite 396 passed / 1 skipped) |
| D | TC-SEC-01..04 | DONE 2026-12-09 (16 tests; suite 431 passed / 1 skipped) |
| E | TC-NET-03..06 | DONE 2026-12-09 (40 tests; suite 471 passed / 1 skipped) |
| F | TC-SWP-02/03/04, TC-CAP-08, TC-PAR-07, TC-TRA-06, TC-DDP-01/05 | DONE 2026-12-09 (22 new tests; suite 493 passed / 1 skipped) |
| G | TC-FLT-02..07 | DONE 2026-12-09 (7 new tests; suite 500 passed / 1 skipped) |
| H | TC-INS-07..10 | DONE 2026-12-09 (10 new tests; suite 510 passed / 1 skipped) |
| I | TC-LLM-01..15, TC-NET-07 | DONE 2026-12-09 (70 new tests; suite 581 passed / 1 skipped) |

**Deviations from the design docs (dated, per the prompt's rule):**
- **D18 (2026-12-09)** — `llm.provider` value naming: DESIGN §22.2 lists the enum as
  `{auto, stack, openai, anthropic, aws_bedrock}`, but TEST-PLAN TC-LLM-01 writes
  `provider="local"`. Tests are authoritative, so `config.LLM_PROVIDERS` accepts **`local` as an
  alias of `stack`** (both mean "use the stack config untouched, zero egress"). No other behaviour
  changes.
- **D19 (2026-12-09)** — `llm.model` validation for `aws_bedrock` is a **strict** prefix test
  (`startswith`), exactly as TEST-PLAN TC-LLM-12 requires (`us.anthropic.…` must be rejected).
  Consequence: Bedrock *cross-region inference-profile* ids (`us.anthropic.claude-3-5-sonnet-…`)
  are rejected by config validation. Documented in the `ConfigError` message, which points the
  operator at `llm.provider="anthropic"` + the Bedrock `/anthropic` URL for those ids.
- **D20 (2026-12-09)** — `config.load_config_safe` had a latent bug: `if warnings_sink:` is falsy
  for an **empty list**, so the first warning was silently dropped when a caller passed
  `warnings_sink=some_list.extend`. Fixed to `is not None`. (Surfaced by TC-LLM-03's safe-load
  assertion.)
- **D21 (2026-12-09)** — `platforms.expand_path` returns `os.path.normpath` output, i.e. the
  **host's** separator. A config value written with `/` on Windows therefore comes back with `\`.
  Chosen because TC-XPL-03 asserts expansion works "on the host OS" and every consumer needs a
  usable host path.
- **D22 (2026-12-09)** — R-PYW-04 ("nothing may write to a None stdio stream") is enforced
  **structurally** rather than by a `sys.stderr is not None` check at each call site. DESIGN §6.4
  only lists the requirement; it does not name a helper. Every diagnostic write now goes through
  the single `platforms.log_stderr()`, and `tests/unit/test_pythonw_stdio.py::test_pyw_10c_…`
  fails the build if any module under `adapter/mem0_adapter/` (except `platforms.py` itself)
  mentions `file=sys.stderr` or `file=sys.stdout`. This matters because `print(msg, file=None)`
  does **not** raise — it silently targets **stdout**, which would corrupt the "stdout carries
  exactly one JSON object" recall contract while a naive "must not raise" test still passed.
- **D23 (2026-12-09)** — `dispatcher._parse_args()` never calls `sys.exit`. argparse's
  `choices=[…]`/missing-positional path raises `SystemExit(2)`, which conflicts with the
  "hooks always exit 0" rule. The parser uses `exit_on_error=False`, `nargs="?"` and a default
  action, and `main()` catches both `argparse.ArgumentError` and `SystemExit`, logs to stderr and
  returns 0. An unknown action therefore produces an empty stdout object + exit 0, not a crash.
- **D24 (2026-12-09)** — new config key **`hook_log_max_chars`** (default `2000`).
  TEST-PLAN TC-SEC-02 requires the hook log to be "truncated at **the configured** cap",
  but SPEC §6's config surface lists no such key. The name follows the existing
  `max_context_chars` / `min_query_chars` convention, is validated as an integer `>= 1`
  (0 would silently disable the R-OBS-01 audit log), and is env-overridable via
  `MEM0_CODE_HOOK_LOG_MAX_CHARS`. `dispatcher.log_payload` redacts **before** truncating,
  so a secret straddling the cut cannot survive as a remnant, and records the original
  size in `payload_chars` so a clipped record is distinguishable from a short one.
- **D25 (2026-12-09)** — `status.py` shape. DESIGN §2 lists the module but defines no
  signature; R-OBS-02/03 + TC-SEC-04 + TC-INS-10 define only behaviour. Implemented as
  `status_report(*, paths_only=False) -> dict` plus `main(argv) -> int`, JSON on stdout,
  reachable as both `python -m mem0_adapter.status` and `python -m mem0_adapter status`.
  It imports no mem0/fastembed/network client, so it works with the stack down. R-OBS-03's
  "last successful flush" is read from `sessions.updated_at WHERE status='ok'` because the
  registry's `sync_log` is `(ts, kind, detail)` with kinds `sync_state`/`tombstone`/
  `dup_rate` — it has no per-flush row to select. `duplicate_rate` reuses the `dup_rate`
  detail line, matching `provenance.last_dup_rate()`.
- **D26 (2026-12-09)** — new helper **`platforms.vscode_user_dir()`**. R-TRA-01 step 3
  requires `<VS Code User>\workspaceStorage\...` but DESIGN §6.3/platforms lists no
  helper for it. Derived from `home` alone (not `%APPDATA%`/`$XDG_CONFIG_HOME`) so the
  result is reproducible in tests (TEST-PLAN §0.7) and cannot point at a different
  profile than every other path helper here; a redirected APPDATA is what
  `transcript_search_roots` (step 4) exists for.
- **D27 (2026-12-09)** — `copilot_events.parse()` now accepts a transcript **file** as
  well as a session directory. The two authority docs conflict: §7.2 gives the signature
  `parse(session_dir)` while §9 hands the parser `ref.path` (a file) for every
  non-`session-state` kind. Resolved by widening the parser so §9's call site runs
  verbatim; the session-id fallback uses the file stem for a file and the directory name
  for a directory.
- **D28 (2026-12-09)** — capture also **updates** `transcript_path`/`transcript_kind` on
  an existing registry row when the resolved location changes. R-TRA-02 only requires
  recording them; without the update, a session whose `session-state` dir was cleaned up
  and is now served from workspaceStorage would keep pointing at a dead path.
- **D29 (2026-12-09)** — DESIGN §8 names the evidence-store key `last_injected_context`,
  which the vendored `EvidenceStore` does not have. The real API holding the same data is
  `mark_injected()` / `injected_memories(session_id, repo_id)` (already used by
  `local_swap`), so `capture._injected_lines()` reads that. The lookup is best-effort: a
  missing store/repo simply strips nothing, because capture must never fail because the
  echo guard could not be consulted.
- **D30 (2026-12-09)** — registry `_migrate()`/`_ensure_column()`. `CREATE TABLE IF NOT
  EXISTS` is a no-op on an existing DB, so a registry created before `transcript_kind`
  existed would fail every upsert. Adds the column in place; no data rewrite.
- **D31 (2026-12-09)** — **test-ID numbering collision, important for anyone auditing
  coverage.** The steps-1..14 tests use their *own* `TC-*` numbering, which collides with
  the handoff plan's. Example: `test_capture.py::test_swp_02_nothing_to_flush` is plan
  **TC-SWP-04**, and `test_local_swap.py::test_swp_05_real_key_ignored_sentinel_returned`
  is plan **TC-SWP-03**. A naive ID-string diff therefore over-reports gaps (it claimed
  64; the real figure was 29). Where a plan case was already covered under the old number
  the plan ID is now written into the test's docstring/comment so the mapping is greppable
  (TC-SWP-02/03/04, TC-PAR-07, TC-TRA-06). Renaming the tests was rejected: it would
  churn 400+ passing tests for no behavioural gain.
- **D32 (2026-12-09)** — batch G: the plan's TC-FLT-02/03/06/07 went into a **new file**
  `tests/fault/test_fault_handoff_drills.py` rather than `test_fault_drills.py`, because
  that file already owns `test_flt_06`/`test_flt_07` for *different* drills (WAL lock,
  corrupt config — the latter is plan **TC-FLT-05**, now annotated in place). Same root
  cause as D31; a second file keeps both numbering schemes greppable instead of renaming
  passing tests. No adapter change was needed for FLT-02/03/04/06/07: the behaviour was
  already correct, so these are conformance tests plus a mutation probe
  (a throwaway probe, since adapter\core is generated and must not be hand-edited) proving the stale-window and expiry assertions are
  load-bearing — with `STALE_RUNNING_SECONDS`/`PENDING_EXPIRY_SECONDS` inflated, the
  `.running` handoff is never released / never expires, exactly the red-first failures
  the plan names.
- **D33 (2026-12-09)** — TC-FLT-07 asserts the **vendored** budget
  (`memory_core.MAX_FLUSH_ATTEMPTS = 5`) and terminal state `gave-up`, not the literal
  "3 consecutive flushes then `failed`" the plan row sketches. SPEC §19/DESIGN §19 both
  say "≤ 5 attempts" and the vendored `prepare_flush` writes `gave-up`; inventing a
  second counter would contradict the authority docs. The plan's *intent* (bounded, then
  terminal, then visible in `status`) is asserted in full.
- **D34 (2026-12-09)** — batch H: the doc-lint was **extended past the plan's letter**.
  Plan TC-INS-07 names only `install.ps1` ↔ `Installation.md`; the new lint also covers
  `uninstall.ps1`, which required a new `## Uninstall parameters` section documenting
  `-InstallRoot/-DataDir/-Mem0Install/-McpJson/-PurgeData/-WhatIf` (previously only
  `-PurgeData` appeared, in prose). Constraint I7 ("any new PowerShell parameter must
  appear in Installation.md with identical spelling") is script-agnostic, so linting
  both drivers is the reading that satisfies I7 rather than a new rule. The existing
  one-directional `test_ins_06_every_param_documented` is kept as a regression pin.
- **D35 (2026-12-09)** — batch H: `-HookPython` **added to `install.ps1`**. DESIGN §17
  step 1 lists it, and `render-write --hook-python` + the `hook_python` config key
  already existed (batches A/C) — the driver parameter was the only missing link, so
  the hook interpreter mode was not selectable at install time. It is validated
  (`auto|python|pythonw`, same set as `platforms.HOOK_PYTHON_MODES`), written into
  `config.json`, passed to `render-write`, and `install-state.json` now records
  `hook_python_resolved` per DESIGN §17 step 10. Documented as `### -HookPython` (I7).
- **D36 (2026-12-09)** — batch H: plan TC-INS-09 is marked **M (manual sign-off)**, but
  it is automatable, so `test_ins_09_what_if_prints_plan_and_writes_nothing` runs the
  real `install.ps1 -WhatIf` under pwsh with `USERPROFILE`/`APPDATA` redirected into a
  tmp dir and byte-compares the hooks file, a foreign `pre-tool-hook.json` and
  `mcp.json` before/after. The manual sign-off still stands for the *readability* of
  the printed plan. Related: in TC-INS-10 the `registry` entry is legitimately
  `exists: true` even for an empty data dir because `load_config_safe()` creates
  `provenance.db`; the test asserts the full `exists/size/mtime` triple there instead of
  forcing a fiction that it is missing.
- **D37 (2026-12-09)** — batch I: `normalize_base_url(url, dialect=None)` takes an
  **optional second argument** (§22.3 shows one). `build_mem0_config` already knows the
  provider it resolved, and inferring the dialect from the URL again would make an
  explicit `llm.provider` disagree with the trimming rule for a URL that does not match
  it (e.g. `provider: anthropic` + a `/v1` base). The default keeps the documented
  single-argument call working verbatim.
- **D38 (2026-12-09)** — batch I: invented surface area around §22.3, all of it needed to
  make the §22.4 table *one switch* and the §22.9 mapping callable:
  `DIALECT_RULES`/`DEFAULT_DIALECT`/`ANTHROPIC_HOSTS` + `select_dialect()`,
  `LLMProviderError(reason=...)`, `map_error()` (a substring-signature table for §22.9),
  `ERROR_SIGNATURES`, `ERROR_CLASSES`/`REMEDIATION`/`format_doctor()` for the §22.11 text,
  `_keyring_key()` as the test seam for the fixed `('mem0-companion','llm')` pair,
  `KEY_SENTINEL = "not-needed"` (§22.5 "the stack accepts any sentinel" — the SDKs refuse
  to construct a client with no key at all), and `build_llm()` which builds just the mem0
  LLM so the wire tests can assert on a socket without a vector store. `local` remains an
  alias of `stack` (D18).
- **D39 (2026-12-09)** — batch I: **the installed Anthropic SDK (2.19.0) does not speak
  the §22.6 dialect**, and mem0 gives no way to pass headers. It sends
  `Authorization: Bearer <api_key>` (not `x-api-key`), defaults `anthropic-version` to
  `2026-10-21` (not `2023-06-01`), and dropped the top-level `temperature` parameter from
  `messages.create()` — mem0 still adds it for sampling-capable families, which raised
  `TypeError` before the request was even built. `_pin_llm()` therefore rebuilds the
  client with `default_headers={anthropic-version: 2023-06-01, x-api-key: <key>,
  Authorization: Omit()}` and turns mem0's `enable_sampling_parameters` off when the
  installed SDK has no such parameter. Consequence: with a modern SDK the body carries
  `model`/`max_tokens`/`system`/`messages` and **not** `temperature`; §22.6's other
  invariants (no `seed`, no `response_format`, top-level `system`, required `max_tokens`)
  are asserted on the wire by TC-LLM-08. `llm.timeout_ms`/`llm.max_retries` are applied to
  the SDK client rather than put in the mem0 config dict, because `AnthropicConfig`/
  `OpenAIConfig` reject unknown keys.
- **D40 (2026-12-09)** — batch I: `python -m mem0_adapter doctor --llm` (SPEC R-LLM-08)
  had no verb, so `doctor` was added to `__main__._VERBS` and `llm_provider.main()`
  implements it. Exit code is 0 only when the probe succeeded (1 on a failed probe, 2 on
  a usage error) so a script can gate on it; the printed block is exactly §22.11's three
  lines plus `error_class`/`detail`/`remediation` on failure, and never the key.
- **D41 (2026-12-09)** — batch I: **§22.8's installer parameters `-LlmBaseUrl` /
  `-LlmProvider` are NOT implemented.** The config keys, the §22.2 validation
  (loopback guard, Bedrock region/prefix rules), `doctor --llm` and the pip-command
  remediation are all in place, so an operator selects a provider by editing
  `config.json` and proves it with `doctor --llm`. The installer convenience flags and
  the "install the missing SDK into the stack venv" step would need new tests that the
  186-case plan does not contain, so they are recorded as open work rather than invented.
- **D42 (2026-12-11)** — fix-2026-12-11 smoke suite: S1113 cannot be a blanket
  "fail the suite on any change" guard on a machine whose live VS Code host runs the
  installed hooks *during* the suite — it writes `~/.mem0/*/logs/hooks.jsonl`,
  `evidence.sqlite3` and `flush-worker.log` at every turn boundary (observed mid-run).
  The guard instead demands an explanation per change: a changed path naming test-tmp
  space (`pytest-of-*`) always fails; any change with no growth in the live hook audit
  log always fails (unexplained); changes while that log grew are attributed to the
  host and tolerated (printed with `RUN_SMOKE_VERBOSE=1`). Tests run with
  `USERPROFILE`/`HOME` in temp dirs, so a test writing live is structurally impossible
  — the guard's real job is catching a test that leaked its temp path into a config.
  Snapshots are `(path, mtime_ns, size)` (not content hashes): `~/.copilot` is ~153 MB.

- **D43 (2026-12-11)** — F5 autoschedule: FIX-DESIGN says the idle-path stack TCP
  probe is "optional", so it ships **off** behind `MEM0_CODE_STACK_PROBE`
  (`1/true/yes/on`). A down stack then degrades exactly as before F5 — the worker
  reports the real connection error and requeues/attempts handle it — instead of
  silently dropping idle flushes. Enabling the probe is the opt-in that trades that
  visibility for "no flush" when the endpoint is cold. The probe never runs on the
  periodic path and is cached 60 s (3 s budget) per design.

- **D44 (2026-12-12)** — F9 (S901–S908) is **not** `external`-skipped: the fork had no
  runnable env (no `.venv`, no poetry), so one was built in place with
  `uv venv .venv --python 3.11` + `uv pip install -e . pytest boto3` (`.venv` is
  gitignored; nothing in the fork was committed or pushed). Result:
  `tests/llms/test_aws_bedrock.py` → **57 passed**, covering S901–S908 (temperature
  omission for Anthropic Converse/InvokeModel/tools, non-Anthropic retention, inference
  profiles, top_p rules, boto3 ImportError, streaming path). The fork's F9 + F3 core
  edits remain uncommitted in the working tree — committing them needs the user's OK.

## Build steps (DESIGN §20)

| # | Step | Status |
|---|---|---|
| 1 | repo skeleton + `mem0_adapter\config.py` (TC-CFG) | DONE 2026-12-08 (43 tests green; commits 8696143, 8c63dd0) |
| 2 | `scripts\sync_core.py` vendoring + patch + audit (TC-VEN, TC-NET-01/02) | DONE 2026-12-08 (24 tests green; commits 9c900dd, c6f7be5) |
| 3 | transcript parser + normalizer (TC-TRA, TC-PAR, TC-NRM) | DONE 2026-12-08 (40 tests green; commits 6e8d391, 524ee5e) |
| 4 | archive + provenance registry (TC-ARC, TC-PRV) | DONE 2026-12-08 (21 tests green; commits 5e6961d, d30a968) |
| 5 | local_swap + capture pipeline (TC-SWP, TC-CAP) | DONE 2026-12-08 (30 tests green; commits 2ff1645, 07199ba) |
| 6 | dispatcher + hooks template (TC-DIS) | DONE 2026-12-08 (13 tests green; commits 173d9c5, da90d8a) |
| 7 | recall cold path + ranking + formatting (TC-REC) | DONE 2026-12-08 (12 tests green; commits a5242a0, 9d919bf) |
| 8 | trigger phrases + conversation MCP + viewer (TC-OND, TC-MCP, TC-VIW) | DONE 2026-12-08 (23 tests green; commits 8c4f1df, 7e27515, 5946794, 4212726, 607b9bb, 397e1b0) |
| 9 | warm bridge (TC-BRG) | DONE 2026-12-08 (17 tests green; commits ea0ef10, e634d83) |
| 10 | dedupe post-pass (TC-DDP) | DONE 2026-12-08 (13 tests green; commits 814aaff, eab4684) |
| 11 | backfill driver, both parsers (TC-BKF) | DONE 2026-12-08 (10 tests green; commits 868e83b, d58e9a0) |
| 12 | install.ps1 + Installation.md + uninstall + run_conformance.py (TC-INS) | DONE 2026-12-08 (12 tests green; commits a1abcf9, 4d0936c) |
| 13 | fault + perf + eval harness + mini-eval (TC-FLT, TC-PER, TC-EVL) | DONE 2026-12-08 (22 tests green; commits e10adfe, 60ce09b) |
| 14 | full backfill 33+144 + 50-question eval gate (TC-BKF, TC-EVL) | DONE (mechanism) 2026-12-08 (commits e10adfe, 60ce09b, eb20f0b). Stage-3 gate wired + skips until LLM up + full50.jsonl authored — the actual run is user-driven. |

## Verification items (SPEC §9) — record each result ONCE, never re-verify

| Item | Question | Status |
|---|---|---|
| V1 | alias spellings honored per harness | OPEN |
| V2 | `additionalContext` injection lands (VS Code + CLI) | OPEN |
| V3 | `agentStop`/`preCompact` payload shapes | OPEN |
| V4 | injected context appears in events.jsonl? | OPEN |
| V5 | CLI honors user-level hooks outside prompt mode | OPEN |
| V6 | Local harness `transcript_path` on Stop/PreCompact | OPEN (phase-2) |
| V7 | `copilot sessions import` round-trip of archived transcript | RESOLVED 2026-12-08: import REJECTS raw events.jsonl (needs semantic-session format). Archive feeds the viewer (ADR-003 guaranteed path), not CLI import. Pinned by TC-ARC-09. |
| V8 | VS Code setting name to disable built-in Copilot Memory | OPEN |
| V9 | Local harness `UserPromptSubmit` injection support | OPEN (phase-2) |
| V10 | `sessions import` forks vs preserves session id | BLOCKED (V7): cannot import raw archive, so id comparison impossible without a raw→semantic converter (out of phase-1 scope) |

## Next action

**All 14 build steps are complete.** The adapter is fully implemented and every offline-testable gate is green (282 passed / 2 LLM-gated skips; all 8 conformance groups pass; sync_core --check/--audit clean; fork clean).

The only remaining work is the **user-driven stage-3 production run** (SPEC §7 stage 3), which cannot be done unattended because it (a) needs the local LLM at `127.0.0.1:3030` started — KICKOFF forbids starting Unsloth Studio unattended — and (b) reads the user's real 177-session corpus. To run it:
1. Start the LLM (`:3030`).
2. Author `tests/eval/questions/full50.jsonl` — 50 questions over the real corpus, schema `{id,question,expected_keywords[],expected_session_id,project,scenario}` (see `tests/eval/questions/mini.jsonl` for the format; the schema validator in `eval.load_questions` enforces it).
3. Run the gate: `python -m mem0_adapter eval --questions tests/eval/questions/full50.jsonl --scope <scratch-user-id> --min-recall5 0.85 --min-sid-acc 0.95` (exit 0 = pass), or `pytest tests/eval/test_full_eval_gate.py` (auto-skips until LLM up + the file exists; it backfills into a scratch scope + isolated data dir, never the real `frank` scope).
4. Model comparison (TC-EVL-05): `eval.compare_reports({name: run_eval(...) for ...})` over two model configs.

## Step-14 facts worth carrying

- `eval.py` gained `live_search_fn(cfg, *, scope, top_k=5)` (injects the stack path for fastembed, warms the searcher, returns a `search_fn(question, project)`) and a `main()` CLI: `--questions --scope --top-k --min-recall5 --min-sid-acc --model`. Prints aggregate + gate dict; exit 0 iff recall@5 ≥ min AND sid-acc ≥ min. Verified end-to-end on a scratch corpus (recall@5=1.0, rc=0).
- `__main__.py`: `python -m mem0_adapter {backfill|eval|install|bridge|conversation-mcp} [args]` dispatches to each module's `main(rest)`. Unknown verb → exit 2. The exact command forms in DESIGN docs now work verbatim.
- TC-BKF-10 dry-run: `run_backfill(..., dry_run=True)` returns candidates but adds nothing (0 LLM calls, no registry rows). Real-corpus dry-run found 34 session-state dirs.
- TC-EVL-04 stage-3 gate = `tests/eval/test_full_eval_gate.py`, `pytest.mark.skipif(not (LLM_UP and QDRANT_UP and full50.jsonl.is_file()))`. Backfills sessions+chatsessions into a scratch uid under an isolated data dir, runs the 50 questions, asserts recall@5≥0.85 + sid_acc≥0.95. Skips loudly until prerequisites exist (LLM down in this env).
- `run_conformance.py` GROUPS now all resolve to real dirs: install/smoke/net/dedupe/fault/perf/mini/eval — all 8 verified green.

## Step-13 facts worth carrying

- `eval.py` (module name shadows the builtin; import as `from mem0_adapter import eval as ev` or via importlib). Pure: `load_questions` (JSONL, validates REQUIRED_FIELDS = id/question/expected_keywords[list[str]]/expected_session_id/project/scenario, rejects dup ids), `recall_at_k`, `keyword_hit_rate`, `score_answer` (session_id read from `m["session_id"]` OR `m["metadata"]["session_id"]` — recall promotes only user_id/agent_id/run_id/actor_id/role, so session_id lives in metadata), `aggregate`, `run_eval(questions, search_fn, top_k=5)`, `compare_reports`.
- `tests/fault/test_fault_drills.py` (TC-FLT-01/06/07/08): refused-port drills (`_refused_port` bind-then-release), dispatcher subprocess exit-0 + no-Traceback, WAL busy_timeout recovery, corrupt-config exit 0, both-endpoints-down full session. Complements existing unit degrade tests (TC-REC-11, TC-DIS-10, TC-CFG-07, TC-TRA-07) — do not duplicate those.
- `tests/perf/test_perf.py` (TC-PER-01..05): budgets measure **handler work in-process**, not interpreter startup (a fresh subprocess pays ~200ms import that is NOT part of the contract). TC-PER-02 no-op ≤150ms + zero heavy imports MUST run in a subprocess probe (other tests import fastembed/mem0) — probe times 20 in-process `dispatcher.run` calls and reports heavy modules. TC-PER-01/05 need fastembed → `swp._inject_stack_path(cfg)` first. Measured: cold recall p95=152ms, no-op well under 150ms.
- `tests/eval/questions/mini.jsonl` = 10-question mini set (data-driven; `test_evl_01_shipped_questions_valid` validates it; `test_evl_03` loads it + seeds a scratch corpus with infer=False, recall@5=1.0).

## Step-12 facts worth carrying

- `install.py` = testable install core; `install.ps1`/`uninstall.ps1` are thin drivers calling `python -m mem0_adapter.install <subcmd>`. Subcommands: `pre-flight --qdrant --llm --venv --hooks-dir --vendor --llm-required`, `render-write --python --dispatcher --coverage --target --force`, `register-mcp --mcp-json --name --entry`, `unregister-mcp`, `write-config --data-dir --params`, `write-state --data-dir --version --params`, `uninstall --hooks-file --mcp-json --name --data-dir --purge-data`. Each prints a JSON result; exit 0 unless status=error/ok=false.
- Hooks render: `_COVERAGE_EVENTS` minimum=2 pairs(4 keys), medium=4 pairs(8 keys), full=8 pairs(16 keys). Rendered object carries `MARKER_KEY="_mem0-adapter"` → `MARKER={managed_by,version:1}`. `write_hooks_file` refuses a non-managed file (no marker) ALWAYS, and a differing managed file without `force`.
- MCP register: idempotent add/replace of `mcpServers[name]`, backup `<path>.<name>.bak`, other servers (mem0-local) untouched. `uninstall` removes hooks only if marker matches, unregisters only our server, preserves data dir unless purge_data.
- Pre-flight: hard-fail on qdrant/venv_import/hooks_dir/vendor_check; LLM is soft (skippable via `llm_required=False`) — this env has LLM DOWN so install must not hard-fail on it.
- `run_conformance.py --group {install,smoke,net,dedupe,fault,perf,mini,eval}` → runs pytest selectors (GROUPS map) + inline audits (`sync_core --audit` for net/install, `--check` vendor for most), writes `<data>\reports\<ts>-<group>.json`, exit code = gate. Verified green: net, install, dedupe. fault/perf/mini/eval point at `tests/fault|perf|eval` (not yet created → report "not implemented yet").
- TC-INS-06 doc-lint: parses `param(...)` block of install.ps1 (regex `\[.*?\]\$(\w+)`) and asserts each has a `### -Name` heading in Installation.md. Params: InstallRoot,DataDir,Mem0Install,HookCoverage,WarmBridge,RegisterTask,Force,WhatIf.

## Step-11 facts worth carrying

- `backfill.py`: `run_backfill(cfg, *, source, path, limit, dry_run, resume, machine, mem, searcher, registry, roots, infer) -> report`. `discover(cfg, source, *, path, roots, machine)` → items `{session_id, parser, parse_target, transcript_path, workspace_path, session_start, machine_id, source}`. `roots` dict overrides discovery roots for tests (`sessions_root`, `chatsessions_root`). Default roots: `~\.copilot\session-state` (sessions), `~\AppData\Roaming\Code\User\workspaceStorage` glob `*/chatSessions/*.jsonl` (chatsessions).
- `backfill_session(cfg, item, *, mem, searcher, registry, infer=True)`: parse → `upsert_session(origin=backfill, source_agent=copilot-harness|local-harness)` → `ArchiveStore.append(0..full, origin=backfill)` + `set_archive_path` + `archive_index.index_archive` → `normalizer.to_messages(parsed.records)` → batched `mem.add(..., infer=infer)` + `link_memory` → dedupe post-pass → `advance_cursor`. Returns `{status: ok|empty|no-messages, session_id, memory_count, memory_ids}`.
- **`infer` param** (default True = production LLM extraction). Live tests pass `infer=False` (Qdrant+fastembed only, LLM down). FakeMem in unit tests ignores it.
- Dedup: `resume=True` (default) skips items whose `(machine_id, session_id)` is in `backfill-state.json` processed list OR already in registry. Sort by `session_start` asc (None→"9999" last). Checkpoint `save_state` after EVERY session (TC-BKF-07). Failure isolation: per-session try/except → `report.failures` + `state.failures`, continue (TC-BKF-08).
- Bundle (TC-BKF-09): `manifest.json` `{machine_id,label,exported_at,source_pc,sessions:[{session_id,parser,relative_path,workspace_path?,session_start,checkpoint_files}]}`. Imported under the **source** machine_id (composite key distinct from local). `parse_target` = file for local-chatsessions, parent dir for copilot-events.
- Backfilled records carry NO `project_id` → recall must use `scope="mine"` (user-only) to find them; repo scope filters by project and misses them.
- CLI: `python -m mem0_adapter backfill --source ... [--path --limit --dry-run --resume/--no-resume --machine --yes]`. Refuses to write without `--yes` (returns 2).

## Step-10 facts worth carrying

- `dedupe.py`: `run_post_pass(cfg, registry, *, new_memories=[{id,text}], searcher, mem, user_id, project_id) -> {marked, merged, dup_rate, band}`. Bands: `<40` no-op (records dup_rate 0); `40-79` scan+mark (`dup_marks`, `dup_of`=older, NEVER delete); `>=80` scan+merge (`mem.update(survivor, union_text)` → `union_event_range` → `mem.delete(loser)` → `tombstone(loser, reason='dedupe-merge', replaced_by=survivor)`). `threshold_for(d)`: ≤40→0.97; 40-79→`0.97-(d-40)/39*0.07` (→0.90); 80-100→`0.90-(d-80)/20*0.05` (→0.85); rounded to 6dp for monotonicity. `scan_filters`: project-scoped below 90, user-wide at ≥90.
- **Age is decided by the REGISTRY `created_at`, not the Qdrant payload timestamp** — neighbours' age looked up via `registry.get_memory(nid)`. Only the strictly-newer side is marked (each pair once). Never chain onto an already-`is_dup_marked` record (pick the unmarked survivor).
- `recall.Searcher.search_similar(text, *, filters, limit, threshold=0.0)` = dense-cosine neighbours (score = raw cosine, NO BM25 blend) — this is what the dedupe threshold is defined against. Graceful degrade → [].
- `capture.py` step 8 (after cursor advance): collects `new_memories=[{id,text}]` from ADD results, calls `dedupe.run_post_pass(...)` (wrapped in try/except — never fails a capture). Status dict now carries `dedupe` stats + `dup_rate`.
- `local_search_memories` excludes dup-marked ids: `_dup_marked_ids(cfg)` opens the registry, returns `dup_marked_ids()` set (empty on error), filters `hits` before ranking. Band 40-79 keeps the Qdrant record but suppresses it from recall.
- `registry.union_event_range(mid, start, end)` = `MIN/MAX` widen of survivor's event range.
- TC-DDP-01 (echo loop end-to-end) is `eval`-type → belongs to the step-13 eval harness, not unit/integration.

## Step-9 facts worth carrying

- `bridge.py` = stdlib `http.server` (`ThreadingHTTPServer`) on `127.0.0.1:cfg.bridge_port` ONLY (TC-BRG-07). Endpoints `GET /health` → `{ok,uptime_s,model}`; `POST /search` body `{query,filters?,limit?,threshold?}` → `{"results":[...]}` (same shape as `recall.Searcher.search`). Holds one warm `recall.Searcher` (`warm()` pre-loads fastembed). Never imports mem0.
- Single-instance lock `<data>\bridge.lock` = `os.open(O_CREAT|O_EXCL)` writing the serving pid. `acquire_lock` reclaims a stale lock: dead pid (`_pid_alive` — Windows `OpenProcess`/`GetExitCodeProcess==STILL_ACTIVE`, POSIX `os.kill(pid,0)`) OR mtime older than `LOCK_STALE_SECONDS=60`. `serve()` returns 0 quietly if it can't acquire (TC-BRG-02). Idle shutdown: monitor thread `touch_lock` heartbeat + `BridgeServer.idle_expired()` after `bridge_idle_minutes*60`. NOTE: Windows `TerminateProcess` skips `finally` so the lock can persist after a kill — the dead-pid reclaim is the safety net (verified in scratch smoke).
- Client helpers: `bridge_health(cfg)` / `bridge_search(...)` return `None` on any transport/HTTP error (caller falls back). `spawn_bridge(cfg)` = detached `Popen([cfg.python_exe, bridge.py])` (Windows `DETACHED_PROCESS|CREATE_NEW_PROCESS_GROUP` + hidden STARTUPINFO; POSIX `start_new_session`). `ensure_bridge(cfg)` = health-check → spawn → poll up to ~4s.
- `local_swap._retrieve_hits(cfg, query, filters, limit)` is the new retrieval seam inside `local_search_memories`: `warm_bridge=false` → cold `searcher(cfg).search(...)` directly (bridge never touched); `warm_bridge=true` → `ensure_bridge` then `bridge_search`, and on spawn-fail or `bridge_search is None` fall back to cold when `bridge_fallback=true` (default) else `[]`. Ranking/dedupe/injection-marking unchanged (still done client-side after retrieval).
- Config knobs already exist: `warm_bridge` (bool, default False), `bridge_port` (int), `bridge_idle_minutes` (int, default 30), `bridge_fallback` (bool, default True). Env override `PLUGIN_OPTION_WARM_BRIDGE=true` / `MEM0_CODE_BRIDGE_PORT`.
- Tests: unit `test_bridge.py` (lock/payload/idle/fallback wiring, fake searcher), integration `test_bridge_live.py` (real in-process HTTP on ephemeral loopback port, fake searcher). Basename collision rule: integration file is `test_bridge_live.py` (NOT `test_bridge.py`).

## Step-8 facts worth carrying

- `trigger.py`: `matches(prompt,cfg)` uses `cfg.trigger_regex()`; `should_search(prompt, *, is_first, cfg)` — first prompt searches if `len>=min_query_chars`, later prompts only on a trigger match. Dispatcher `_handle_user_prompt` calls it (dead `_trigger_match` removed).
- `viewer.py`: `render(parsed, *, include_reasoning, resume_id, session_id)` + `render_archive(cfg, session_id, *, machine_id, include_reasoning, registry)` → `{status,markdown_path,session_id,workspace,session_start,resume_command}`; missing archive → `{status:"not-found", error}` with NO `markdown_path` key (TC-MCP-05). `resume_command` = `copilot --resume <id>` only when `parser=="copilot-events"` AND row machine == `cfg.machine_id` (local/imported exempt → null). **Parse target is parser-dependent:** copilot-events parses the archive *dir*; local-chatsessions parses the *file* (`archive_dir/events.jsonl[.gz]`) — `render_archive` resolves this.
- `archive_index.py` = `<data>\archive-index.db` FTS5 (verified available in repo venv). Table `conv(session_id,machine,origin,host,workspace,project,session_start,archive_path UNINDEXED; user_text, assistant_text indexed; tokenize='unicode61')`. `ArchiveIndex.upsert` (delete+insert = incremental re-index), `search(query,*,machine,project,date_from,date_to,limit)` → DESIGN §14 record with `matched_excerpt` (snippet from whichever of user_text/assistant_text matched; `bm25(conv)` order). `_fts_query` quotes each term + ORs them (operator-safe). `index_archive(cfg,sid,machine,archive_dir,row)` re-parses the archive and upserts one row — called from **capture step 4b** after archive append (never fails a capture). `rebuild(cfg,registry)` = full fallback.
- `conversation_mcp.py` = stdio JSON-RPC mirroring vendored `mcp_server.py` (pure `handle_request(message, ctx)`, `_tool_response`, `main()` reads stdin lines). Server name `mem0-companion`. 4 tools: `conversation_search`/`conversation_open`/`conversation_list`/`memory_sources`. `ConversationContext(cfg, *, registry=, archive_index=)` fixes identity server-side (`machine_id` from cfg; every read scoped to it) — **no `user_id`/`machine` arg on search/list/memory_sources** (TC-MCP-07; `conversation_open` may take `machine`). Errors → `isError:true` text, never a traceback. Not yet registered in mcp.json (step 12 install does that).
- Test basename collision: unit + integration test files must NOT share a basename (no `__init__.py`) — integration file is `test_conversation_mcp_capture.py`.

## Step-7 facts worth carrying

- `recall.py` = the **mem0-free cold path** (DESIGN §12.1). `Searcher(topology=…, timeout=5.0)` holds one fastembed dense (`cfg embed_model`) + one `Qdrant/bm25` sparse encoder (lazy `_load_models()`, `warm()` pre-loads). `search(query, *, filters, limit, threshold=0.1) -> list[dict]` mirrors `Memory._search_vector_store`: dense REST `points/search` (unnamed vector) over-fetch `max(limit*4,60)` + BM25 REST (`{"name":"bm25","vector":{indices,values}}`), then ported `score_and_rank`. Transport error → `[]` (graceful degrade).
- **Parity formula (verified exact to 4 decimals vs `memory().search`):** `combined = min((semantic + normalize_bm25(raw_bm25)) / max_possible, 1.0)`, `max_possible=2.0` (semantic+BM25; entity=0 because **spaCy is NOT installed** → `extract_entities` returns `[]`, `lemmatize_for_bm25` is passthrough). `get_bm25_params(num_terms)`: ≤3→(5.0,0.7), ≤6→(7.0,0.6), ≤9→(9.0,0.5), ≤15→(10.0,0.5), else (12.0,0.5). `normalize_bm25=1/(1+exp(-steep*(raw-mid)))`. `threshold` gates the **semantic** score before combining. If spaCy is ever added to the stack, parity drifts — TC-REC-01 is the guard.
- `load_topology(cfg)` reads `<mem0_install>\config.json` (no mem0 import) → `{host,port,collection,embed_model,dims}`. Collection `mem0`: dense 384 cosine (unnamed), sparse `bm25` (IDF modifier).
- `build_qdrant_filter(filters)` ports `Qdrant._create_filter`/`_build_field_condition` to REST JSON (must/should/must_not; match value/any/except/text, range). `_build_search_filters` (local_swap) output feeds it.
- `rank(memories, *, current_project, cfg)` = §5.5 (0.65 vector + 0.25 recency + 0.10 project); recency on `metadata.session_start` (ADR-011, never `created_at` when session_start present). `dedupe_same_session` keeps best per `metadata.session_id`. `format_recall` = §6.2 contract (moved here; dispatcher delegates).
- `local_search_memories` now uses `searcher(cfg)` (cached singleton keyed on topology; `reset_searcher()` test seam) instead of `memory().search`. `local_swap._rank`/`_age_days` remain (step-5 unit tests still exercise them) but are no longer on the search path.
- `dispatcher.recall_output(memories, cfg, *, dialect)` = §6.2/§6.3: copilot → top-level `{"additionalContext":…}`; local → `{"hookSpecificOutput":{"hookEventName":"UserPromptSubmit","additionalContext":…}}` (VERIFY V2/V9). `run()` sniffs dialect and threads it. Memory text redacted at the dispatcher boundary.
- TC-REC-02 import audit + TC-DIS-04 fastembed audit MUST run in subprocesses (other tests import mem0/fastembed). TC-REC-11 timeout test calls `searcher.warm()` first to isolate transport timeout from one-time model load.

## Step-6 facts worth carrying

- `dispatcher.py` (adapter/mem0_adapter) is the single hook entry point. `run(action, payload, *, cfg, store=None, search_fn=None, reason="manual") -> dict|None` (None = silent). `main(argv)` = CLI `dispatcher.py <action> [--reason R] [--harness H]`, reads JSON stdin, prints only `{"additionalContext": ...}`. ACTIONS = session-start/user-prompt/stop/flush.
- **sys.path bootstrap:** dispatcher.py inserts `adapter/` and `adapter/core/` at import (works as script AND under pytest). It imports `hook_runner` + `memory_core` (flat) — this chain pulls NO fastembed/mem0 (verified by subprocess test TC-DIS-04 + `test_dis_04b_module_import_stays_light`). Heavy client reached ONLY through the injected `search_fn` seam.
- `search_fn` seam signature: `(store, repo, session_id, query, *, cfg) -> MemorySearchResult`. Default `_default_search` → `local_swap.local_search_memories(..., cfg=cfg, top_k=cfg.top_k, operation="recall")`.
- Dialect sniffing (§6.3): `sniff_dialect(payload)` → "local" if `stop_hook_active`/`tool_use_id` present OR `hook_event_name` starts uppercase (PascalCase); else "copilot". Routing is action-name driven (harness passes the action arg), sniffing only drives payload logging/normalization.
- Recall contract (§6.2): `format_recall(memories, cfg)` → `RECALL_HEADING` + `• text\n  [session <sid[:8]>… · <date> · project <p>]` lines + `RESUME_FOOTER` `copilot --resume {full_id}` (full id = highest-ranked memory's session_id). Budget `min(max(cfg.max_context_chars,1000),10000)` incl. footer; empty → "". Every line carries short session id.
- Routing detail: user-prompt → `memory_core.record_user_prompt` gives `is_first`; search fires if (first AND len≥min_query_chars) OR (not first AND `cfg.trigger_regex()` matches). stop → `default_record_stop` + `schedule_periodic_checkpoint` else `schedule_idle_flush`. flush → `hand_off_flush` guarded by `has_inflight_flush`/`prepare_flush`. session-start → `recover_pending_handoffs` + `record_session_start`.
- Exception containment: any raise → `_log_failure` writes `<data>/plugin-errors.log`, returns None (exit 0). Payloads logged redacted to `<data>/logs/hooks.jsonl` via `memory_core.redact`.
- `hooks.json.template` at `adapter/hooks/` = §6.1 verbatim (8 events, camelCase+PascalCase pairs, `{{PYTHON}}`/`{{DISPATCHER}}` placeholders, medium coverage). Installer renders full/minimum sets at install time (step 12) — NOT separate files.
- TC-DIS-04 fastembed check MUST run in a subprocess (other tests legitimately import fastembed, polluting `sys.modules`).

## Step-5 facts worth carrying

- `capture.capture_session(session_id, *, reason, cfg, repo=None, store=None, hook_input=None) -> {status, memory_count, memory_ids, archived_bytes, duration_ms}`. Statuses: `semantic-succeeded` | `nothing-to-flush` | `error`. Cursor advances ONLY after a successful add batch (replay-safe). `resolve_transcript()` finds `events.jsonl` via registry row → hook payload → `~\.copilot\session-state\<sid>\events.jsonl`. `build_metadata()` writes §11.2 fields (incl. `dirs`, `event_range`, `capture_version`). `INSTRUCTIONS` = §5.8 echo rule.
- `local_swap.memory(cfg=None)` = lazy singleton over `mem0_local.get_memory()`; `_inject_stack_path` puts `cfg.mem0_install` + its `.venv\Lib\site-packages` on sys.path (repo venv imports the stack — both CPython 3.11.15). `reset_memory_singleton()` is the test seam.
- **OSS filter shape (DESIGN §5.4 pseudocode was WRONG):** mem0 OSS `search()` requires a top-level `user_id`/`agent_id`/`run_id` and matches metadata as **top-level keys** — `{"metadata":{...}}` nesting and bare `{"AND":[...]}` both raise. Use `_build_search_filters`: repo scope → `{"user_id":u,"project_id":p}`; dir → adds `{"dirs":{"contains":d}}`; run_id → top-level. `search(query, filters=…, top_k=…, threshold=…)` (kwarg is `top_k`, NOT `limit`).
- `add(messages, user_id=, run_id=, metadata=, prompt=, infer=True)` — `prompt=` is the extraction-instructions kwarg in mem0ai 2.2.1. Result items: `{id, event, memory, role, actor_id}`; filter `event=="ADD"`. `infer=False` stores verbatim (no LLM) — used by live tests. `delete_all(user_id=)` for scratch cleanup.
- `local_flush_session(store, hook_input, reason, *, cfg=None)` and `local_search_memories(..., cfg=None)` accept an injected cfg (tests pass scratch cfg; production uses `load_config_safe()`).
- LLM (:3030) DOWN → live tests use `infer=False` (Qdrant+fastembed only). LLM-extraction round-trip (TC-CAP-01 live) gated behind `_tcp(127.0.0.1,3030)` skip. Do NOT start Unsloth Studio unattended.
- Vendored `memory_core` already has `local_swap.apply()` wired at import (step-2 patch), so `import memory_core` in tests yields the patched namespace; `MemorySearchResult(succeeded, matched_count, already_shown_count, memories)`.

## Step-4 facts worth carrying

- `archive.ArchiveStore(cfg, machine_id)`: `append(sid, live_path, cursor, new_offset, meta) -> {status, archived_bytes, content_hash}` (never raises; `status:"error"` on disk failure), `copy_checkpoint(sid, n, source_path)`, `finalize(sid)`, `snapshot_meta(sid)`, `archive_path(sid)`, `gc()`.
- `provenance.open_registry(cfg)` -> `Registry`: `upsert_session` (does NOT touch cursor), `advance_cursor`, `get_session`, `list_sessions`, `set_archive_path`, `set_status`, `link_memory` (upsert), `get_memory`, `memories_for_session`, `session_for_memory`, `set_sync_state`, `pending_sync`, `mark_dup`/`is_dup_marked`/`dup_marked_ids`, `tombstone`/`get_tombstone`, `record_dup_rate`/`last_dup_rate`, `log`. FK ON: a memory's session row must exist first.
- Registry DDL is idempotent and shared with config.py's `machines` table.

## Step-3 facts worth carrying

- `transcript.read_events(path, start_offset) -> (events, new_offset, ReadStats)`; byte cursor, defers partial trailing line, restarts from 0 if cursor > size (truncation).
- `parsers.get_parser(name)` / `resolve_parser(name, origin)` — `local-chatsessions` is backfill-only (ValueError for `origin="live"`).
- `ParsedSession` fields: `session_id` (None for chatsessions; `harness_session_id` carries the stem), `workspace_path`, `selected_model`, `session_start`, `producer`, `host`, `events` (raw, never dropped), `records` (typed `Record(kind,data,event_index,timestamp)`), `new_offset`, `stats`, `suspect`, `parser`, `parser_version`.
- `normalizer.to_messages(records_or_raw_events, cfg, injected_lines=None)` + `chunk_messages(msgs)`; bounds 2000/2500/24000 est-tokens; compaction is NOT a message source (archive/checkpoint only); subagent records excluded from messages.
- Real-corpus sanity (scratch/parse_all_check.py, parse_chats_check.py): 34 transcripts / 27,370 events / 0 suspect; 144 chatSessions (48 genuinely empty — kind=0 meta only).
- Fixtures: `tests\fixtures\copilot_{basic,compaction,reasoning_injected,forward}.jsonl`, `chatsessions_{basic,alt}.jsonl` (regenerate via `scratch/make_fixtures.py`).

## Step-2 facts worth carrying

- `adapter\core\` is committed generated output. Regenerate only via `.\.venv\Scripts\python.exe scripts\sync_core.py`; `--check` = drift gate, `--audit` = no-cloud gate.
- Upstream @ `cae3d8cd` has 3 cloud URL literals; `URL_NEUTRALIZATIONS` in sync_core.py rewrites them (fails loudly if upstream drifts). See the dated note in DESIGN §4.
- `local_flush_session` / `local_search_memories` / `_local_forget_repo` were degrade stubs at step 2; **replaced with real bodies in step 5** (see Step-5 facts).
- `flush_session` is reached through `memory_core.checkpoint_session`'s globals, not a `hook_runner` import (dated note in TEST-PLAN §2).
- Vendored modules import each other flat (`import telemetry`, `from memory_core import …`) → tests must put `adapter\core` AND `adapter` on `sys.path`.

## Session notes (append-only)

- 2026-12-08 — Kickoff docs complete (SPEC/DESIGN/TEST-PLAN/KICKOFF). No code yet.
- 2026-12-08 (2) — Upstream source is now the user's fork `C:\git\github\mem0-oss` (origin git@github.com:fghxu/mem0, `main` @ cae3d8cd, clean tree). `sync_core.py` (step 2) vendors from it; fork tracked files are never modified. The original clone `C:\git\github\mem0` is no longer referenced — do not use it.
- 2026-12-08 (3) — EXTERNAL AUDIT (spec author): TEST-PLAN untampered (197 cases intact; only the one dated TC-VEN-04 note since baseline; SPEC/DESIGN insert-only notes; KICKOFF unchanged). Suite independently re-run: all pass, 2 LLM-gated skips, exit 0. sync_core --audit/--check clean. Fork clean. One dev leftover found in the REAL collection (user `probe-1796711794`, "Project X uses Postgres 16.", via an unsaved capture probe) — DELETED; store verified back to pre-project state (alex 6, conc 3, frank 1 — all pre-existing). Lesson: unsaved terminal probes must also use throwaway scopes AND clean up (the saved stack_probe.py does). TC-CAP-12 implemented weaker than planned (asserts no leakage INTO frank, not a before/after count) — consider strengthening. Live install + stage-3 eval still pending (user-driven).
- 2026-12-08 (4) — INSTALL FIXES applied by spec author (fix set from Installation-Findings, endorsed after independent verification of D1/D4): (a) sys.path bootstrap added to conversation_mcp.py + bridge.py (D5/D6); (b) install.ps1: PYTHONPATH=$Adapter (D1), Invoke-AdapterJson parses install.py JSON (D3), venv probe with Push-Location $Mem0Install (D2), pre-flight passes --llm-required $false (D4, matches Installation.md step 2), MCP entry = DIRECT PATH to conversation_mcp.py (D5), new step 7b probes dispatcher + MCP handshake on stack venv with PYTHONPATH CLEARED (D8 honesty); (c) uninstall.ps1 PYTHONPATH (D1); (d) NEW D10 found+fixed in both .ps1: $PSScriptRoot empty in param defaults under PS 5.1 + CmdletBinding (agent missed it — pwsh-only probes) → param defaults '' + body resolution. SUITE RE-RUN AFTER FIXES: exit 0 all pass. NEXT AGENT: (1) re-run `powershell -NoProfile -ExecutionPolicy Bypass -File C:\git\mem0-companion\scripts\install.ps1 -WhatIf` AND same under pwsh — expect "[WhatIf] would write config..." exit 0 with LLM DOWN (this re-verify was cancelled mid-run by user, quota); (2) commit fix set (bridge.py, conversation_mcp.py, install.ps1, uninstall.ps1); (3) append dated fix notes to Installation.md + Installation-Findings.md (resolution table D1-D10); (4) optionally pin D10 with a ps1-lint test; (5) the actual one-click install is the USER's run: `.\scripts\install.ps1` then reload the VS Code window.
- 2026-12-08 (3) — Step 1 done: git init, skeleton dirs, `config.py` (377 lines) + 43 TC-CFG tests green. Decisions recorded: stack venv has no pytest/pip → repo `.venv` via `uv`; `load_config_safe()` is the never-raises hook entry helper; unknown config keys warned+preserved; explicit `python_exe` kept with warning when missing. No V-items touched.
- 2026-12-08 (4) — Steps 2–5 done this session. Step 5: `capture.py` + real `local_swap.py` bodies, 30 tests green (full suite 158 passed / 1 skipped LLM-gated). Key correction: DESIGN §5.4 search-filter pseudocode (`{"metadata":{…}}` / `{"AND":[…]}`) is INVALID for mem0 OSS — fixed to top-level metadata keys (recorded in Step-5 facts). Live tests run with `infer=False` (Qdrant only); LLM round-trip gated. No V-items touched.
- 2026-12-08 (5) — Step 6 done: `dispatcher.py` + `hooks.json.template`, 13 TC-DIS tests green (full suite 171 passed / 1 skipped). Dispatcher reuses vendored `hook_runner`/`memory_core`, owns dialect sniffing + §6.2 recall formatting + trigger routing, all paths exception-contained (exit 0). Import chain verified fastembed-free via subprocess. No V-items touched.
- 2026-12-08 (6) — Step 7 done: `recall.py` mem0-free cold path (fastembed dense+BM25 over Qdrant REST, ported hybrid scoring), 12 TC-REC tests green (full suite 183 passed / 1 skipped). Parity vs `memory().search` verified exact to 4 decimals (spaCy absent → semantic+BM25 only, max_possible=2.0). `local_search_memories` rewired to a cached `recall.Searcher`; dispatcher gained dialect-aware `recall_output`. No V-items touched.
- 2026-12-08 (7) — Step 8 done: `trigger.py` (4 TC-OND), `viewer.py` (6 TC-VIW), `archive_index.py` FTS5 + `conversation_mcp.py` stdio server (13 TC-MCP) — 23 tests green, full suite 206 passed / 1 skipped. FTS5 confirmed available in repo venv. Capture step 4b now upserts the session's archive text into `archive-index.db` incrementally. Gates OK (sync_core --check/--audit, fork clean). No V-items touched.
- 2026-12-08 (8) — Step 9 done: `bridge.py` warm recall bridge (stdlib HTTP on 127.0.0.1, single-instance lock + stale reclaim, idle shutdown, lazy detached spawn) + `local_swap._retrieve_hits` warm-first/cold-fallback wiring — 17 TC-BRG tests green, full suite 223 passed / 1 skipped. End-to-end smoke under stack venv (fastembed+live Qdrant) confirmed /health+/search+lock. Gates OK. No V-items touched.
- 2026-12-08 (9) — Step 10 done: `dedupe.py` post-pass (band 40-79 mark / 80-100 merge+tombstone), `recall.search_similar` dense-cosine, capture step 8 wiring, recall dup-mark exclusion, `registry.union_event_range` — 13 TC-DDP tests green, full suite 236 passed / 1 skipped. Key fix: age decided by registry `created_at`, not Qdrant payload. Gates OK. No V-items touched.
- 2026-12-08 (10) — Step 11 done: `backfill.py` driver (discover sessions/chatsessions/bundle, composite-key dedup, chronological sort, per-session archive origin=backfill + index + add + registry, checkpoint after each, failure isolation, CLI) — 10 TC-BKF tests green, full suite 246 passed / 1 skipped. Added `infer` param (live tests use infer=False, LLM down). Gates OK. No V-items touched.
- 2026-12-08 (11) — Step 12 done: `install.py` (hooks render/coverage, idempotent MCP register, config/state write, pre-flight, surgical uninstall + CLI subcommands) + `install.ps1`/`uninstall.ps1` drivers + `run_conformance.py` (--group gate + JSON report) + `docs/design-and-specs/Installation.md` — 12 TC-INS tests green, full suite 258 passed / 1 skipped. Conformance net/install/dedupe groups verified green. LLM-down tolerated by pre-flight. Gates OK. No V-items touched.
- 2026-12-08 (12) — Steps 13+14 done: `tests/fault` (5 TC-FLT refused-port drills), `tests/perf` (5 TC-PER budgets, in-process handler timing), `eval.py` harness + `tests/eval` (12 TC-EVL incl. mini-eval recall@5=1.0 + shipped mini.jsonl), stage-3 gate (TC-EVL-04, skips until LLM+full50) + `__main__.py` package CLI + TC-BKF-10 dry-run — full suite 282 passed / 2 LLM-gated skips. ALL 8 conformance groups green. Gates OK. No V-items touched. **All 14 build steps complete.**
- 2026-12-08 (16) — Wrote `docs\User-Manual.md` (end-user + support reference): what it does, prerequisites, install/upgrade/remove, end-user usage (auto recall, trigger phrases, the 4 `mem0-companion` MCP tools with args, backfill incl. the `--yes` requirement), full config-key table for `%USERPROFILE%\.mem0\vscode-copilot-plugin\config.json` + env overrides (`PLUGIN_OPTION_*`/`MEM0_CODE_*`/`MEM0_USER_ID`), every file location (hooks, mcp.json `servers` key, data-dir inventory, source transcript roots, stack config/keyring), symptom→cause→action table, gates, and the safety rules for probing. Linked from README. Dependency answer documented in §9: runtime needs the mem0 **stack** (venv+Qdrant) but NOT the mem0 **repo clone** (6 modules vendored+committed in `adapter\core\` w/ manifest pinning cae3d8cd); however `install.ps1` step 1 runs `sync_core --check`, which DOES require the clone at the hardcoded default `C:\git\github\mem0-oss` (verified: absent → exit 1) and exposes no `-Mem0Upstream` param — noted as the clean future change, not implemented (DESIGN §17 requires the loud drift gate). Also verified cold recall works with LLM up (read-only vs `frank`, no writes).
- 2026-12-08 (15) — LLM UP on :3030 (user started it; 30 models, configured `deepseek-v4-flash` present, key from Windows Credential Manager). Live `infer=True` round-trip verified (1 fact, 1.5s). Suite now **288 passed / 1 skipped** — the only remaining skip is the stage-3 gate, which now needs only `tests/eval/questions/full50.jsonl`. Install confirmed LIVE: hooks firing on this session (`hooks.jsonl` shows session-start + user-prompt for session b576dc3e), `mem0-companion` answers `initialize`/`tools/list`, collection at audited baseline (alex 6, conc 3, frank 1 = 10). Found+fixed a real trap: `scratch\stack_probe.py` (the probe PROGRESS points future sessions to) cleaned up with `Memory.delete_user()`, which **does not exist in mem0ai 2.2.1** — its except swallowed the failure and left scratch data in the REAL collection (same mode as the session-3 audit leftover); `get_all()` also now requires a user/agent/run filter. Both probes now delete by point id via Qdrant REST. Capture of this session happens at agentStop, so provenance/archive are still 0 until a session ends.
- 2026-12-08 (14) — REVIEWED the spec author's install fixes, found 4 MORE fatal defects both reviews missed, fixed them, and RAN the installer for real: **`install.ps1` exit 0 on this PC under PS 5.1 and pwsh 7, LLM down.** D10 `$PSScriptRoot` empty in param defaults under 5.1 (his fix, verified correct); D11 `$args` is an automatic variable — `function Invoke-Adapter($args)` bound nothing, so `& $VenvPy @args` launched a bare Python REPL (masked his D1 fix; renamed `$cmdArgs`); D12 PS 5.1 strips quotes from inline JSON native args while pwsh 7 needs the opposite escape → JSON now via `--params-file`/`--entry-file` (BOM-free write, `utf-8-sig` read); D13 `register_mcp` wrote `mcpServers` but VS Code's user mcp.json uses `servers` → entry invisible to the host + uninstall wouldn't remove it (`_servers_key()`). Added 4 regression tests (incl. a static ps1 lint pinning D10/D11/D12). Suite 288 passed / 2 LLM-gated skips. Artifacts verified: hooks file, `config.json`, `install-state.json`, `mem0-companion` under `servers` in mcp.json (`mem0-local`/`mineru-local` untouched + `.bak`); installed MCP entry answers `initialize`+`tools/list`; step 7b probes pass on the stack venv with PYTHONPATH cleared. `uninstall.ps1 -WhatIf` green in both shells (real uninstall NOT run — install is live). NEXT: reload VS Code window; stage-3 eval still pending.
- 2026-12-08 (13) — USER-REQUESTED VERIFICATION (no script run, no code fix): `scripts\install.ps1` will **not** run correctly on this PC — 9 findings (D1 stack venv can't resolve `-m mem0_adapter.*`; D2 `import mem0_local` probe fails from repo cwd; D3 adapter stdout never `ConvertFrom-Json`'d; D4 `--llm-required` not passed so LLM-down aborts, contradicting Installation.md step 2; D5 registered MCP entry unrunnable; D6 `bridge.py`/`conversation_mcp.py` lack the `dispatcher.py` sys.path bootstrap; D7 `install.py` works by direct path; D8 smoke gate runs on the repo venv so it can't catch D1/D5/D6; D9 `-WhatIf` style note). Written to `docs\Installation-Findings.md`; dated note appended to Installation.md §"What install does". Fix set recommended but NOT applied — awaiting user go-ahead.
- 2026-12-09 (17) — PORTABILITY FIX (target-PC install failure, `ModuleNotFoundError: No module named 'mem0_local'`). Verified the target agent's diagnosis was WRONG: `git ls-files` at pinned `cae3d8cd` + the installed `mem0` package prove **neither `mem0_local.py` nor `mem0_mcp.py` exists in mem0** — both are per-machine hand-written bootstraps, so the missing file is expected; *our* `local_swap.py` was welded to this PC's filename. Rejected the offered A (shim in their stack) and B (import their `mem0_mcp` directly) for option C: `mem0_factory` config key (`module:function`, default `mem0_local:get_memory`) + `parse_factory_spec`/`resolve_factory` in `local_swap.py`; `stack_topology` overrides + rewritten layered `recall.load_topology` (stack `config.json` is now **optional** — it used to crash when absent, which is exactly the target PC's code-configured/no-`.env` shape); `install.py` gained `scan-stack`/`probe-stack` subcommands; `install.ps1` gained `-Mem0Factory` + auto-detect (1 candidate → use, >1 → exit 1 and ask, 0 → default + warn). Two new PS gotchas found while verifying: **PS 5.1 silently drops empty-string native args** (`--factory ''` → argparse exit 2; fixed with the argument-free `scan-stack`) and **`@($obj).prop` member-enumerates outside the array wrap** (single hit became a string, `$cands[0]` was `'m'`; fixed to `@((…|ConvertFrom-Json).candidates)`). New `tests/unit/test_stack_factory.py` (18 tests) green; full unit suite green; `install.ps1 -WhatIf` exit 0 under PS 5.1 + pwsh 7 printing `Detected mem0 factory: mem0_local:get_memory`; live check on the real stack: `local_swap.memory(cfg)` → `Memory`, `Searcher.search()` → 1 hit. Docs: User-Manual §6.1 rows + new §6.7a + §6.7 layering + §6.8/§9/§2 wording, Installation.md step 2 + `-Mem0Factory`, Installation-Findings.md **D14** section. Target PC: `install.ps1 -Mem0Install <CopilotMemory>` (auto-detects `mem0_mcp:build_memory`) + set `stack_topology` since that stack has no `config.json`. UNRESOLVED: whether their `build_memory` takes zero args, and whether that PC uses Copilot **CLI** (its MCP config was `~/.copilot/mcp-config.json`, but our installer writes VS Code's `%APPDATA%\Code\User\mcp.json`). Gates OK. No V-items touched.
- 2026-12-09 (18) — Rewrote `docs\Installation.md` as a **target-machine-runnable** guide (the user is handing it to another PC's agent): new "Installing on a second machine" section (stack path / factory name / no-config.json topology / VS Code vs Copilot CLI), recommended first-run block, verification commands, symptom→cause→fix table, and full param docs. Writing it exposed **three more dev-PC hardcodes that would have blocked any other machine even after D14** — logged as D15–D17 in Installation-Findings.md and FIXED: **D15** vendor gate demanded the fork at hard-coded `C:\git\github\mem0-oss` → new `-Mem0Upstream` forwarded to `sync_core.py --check` and to `run_conformance.py --upstream` (new flag); **D16** MCP registration hard-wired to VS Code `%APPDATA%\Code\User\mcp.json` while the target's servers live in `~/.copilot/mcp-config.json` → new `-McpJson` on install **and** uninstall; **D17** missing repo `.venv` (pytest) only discovered at step 8 after writes → check moved to step 1b with the exact venv-creation command, smoke gate now calls the repo interpreter directly. Also fixed a real upgrade trap: **`write_config` clobbered hand-added keys** (a `stack_topology` block or tuned `top_k` was silently erased by the next install) → now merges, params win, corrupt file falls back; +2 tests. Verified: full suite **308 tests collected: 307 passed, 1 skipped**; `-WhatIf` exit 0 with `-Mem0Upstream`/`-McpJson`, exit 1 pre-write on a bad upstream; conformance `--upstream` ok; `uninstall.ps1 -WhatIf -McpJson` ok; **real** `install.ps1` exit 0 with a hand-added `top_k: 7` surviving the run (test key removed after, dispatcher still exit 0). User-Manual §3/§9 updated to match. Gates OK. No V-items touched.
- 2026-12-09 (19) — HANDOFF-2026-12-09 CONFORMANCE started (session 7). Authority = docs\handoff-2026-12-09\* (186 cases). Gap scan: 64 plan IDs unimplemented (HST 9, PYW 10, XPL 5, SEC 4, NET 5, LLM 15, INS 4, FLT 4, SWP 3, CAP 1, DDP 2, PAR 1, TRA 1). **Batch A DONE**: new `platforms.py` (hook_python auto/python/pythonw with sibling existence check + loud warning, POSIX/Win path helpers, utc_now_iso), config gained `hook_python` enum, `transcript_search_roots`, full `llm` block with DESIGN 22.2 validation (loopback guard -> ConfigError naming the host, aws_bedrock region+prefix rules, max_tokens/concurrency domains). New tests: test_platforms.py (27), test_config_llm_provider.py (38). Suite 307+65 -> **372 passed / 1 skipped**. sync_core --check OK. Deviations D18 (local==stack alias), D19 (strict Bedrock prefix rejects us.anthropic.* profiles by design), D20 (load_config_safe falsy-sink bug fixed), D21 (expand_path normalizes to host separators). Gates OK. No V-items touched.
- 2026-12-09 (20) — BATCH C DONE (single camelCase hook spelling). `install.COVERAGE_EVENTS` now renders exactly ONE camelCase key per event (minimum 2 / medium 4 / full 8) and `LEGACY_SPELLINGS` documents the PascalCase names the dispatcher still *tolerates* but never registers (R-HST-04). `render_hooks()` gained `hook_python_mode`/`platform`/`warnings` kwargs plus code-level invariant asserts (len(hooks)==len(events); no legacy key present; every command starts with the resolved interpreter and quotes the absolute dispatcher path). `write_hooks_file()` treats an unparseable target as user-owned. `--hook-python` CLI flag + `hook_python_resolved` in install-state. `adapter\hooks\hooks.json.template` cut from 8 keys to the 4 medium keys. Updated the two test_install.py cases that encoded the superseded 8/16-key contract. **CONFIRMED LIVE BUG**: ~\.copilot\hooks\mem0-adapter.json on this PC has all 8 keys (ConvertFrom-Json even refuses it: "keys with different casing") — every event double-fires until the next install. New tests/unit/test_hooks_render.py (24) = TC-HST-01..08 + TC-PYW-07. Suite -> 396 passed / 1 skipped. Commit d4172c9.
- 2026-12-09 (21) — BATCH B DONE (pythonw stdio safety). Key insight: `print(msg, file=None)` does NOT raise, it silently targets **stdout** — so a naive "must not raise" test passes while corrupting the "stdout carries exactly one JSON object" recall contract. Fix is structural: `platforms.log_stderr()` is the single diagnostic write path and a static guard test fails the build if any module under adapter\mem0_adapter (except platforms.py) mentions `file=sys.stderr`/`file=sys.stdout` (deviation D22). Converted capture, local_swap, install, archive, archive_index, dedupe, backfill, eval, transcript, parsers\copilot_events, __main__. `dispatcher.read_payload()` tolerates a missing stdin; `_parse_args()` never calls sys.exit (exit_on_error=False + default action; main catches ArgumentError AND SystemExit -> exit 0, deviation D23); the `no-stdout` marker is emitted at most once. `install.self_test_hook()`/`install_gate_ok()` implement DESIGN 6.8 so the installer proves the rendered command runs before writing it. New tests/unit/test_pythonw_stdio.py (19) = TC-PYW-08/09/10 + TC-DIS-07. Suite -> 415 passed / 1 skipped. Commit a7264be.
- 2026-12-09 (22) — BATCH D DONE (secret hygiene, TC-SEC-01..04). TC-SEC-01 already passed via the vendored `memory_core.redact` (patterns cover sk-/m0-/AKIA/ASIA/ghp_/github_pat_/xox*/private keys/Bearer) — kept as a regression pin. TC-SEC-02 needed a new config key `hook_log_max_chars` (default 2000, deviation D24); `dispatcher.log_payload` now redacts BEFORE truncating (a secret straddling the cut cannot survive) and records `payload_chars` + `truncated: true`. TC-SEC-03: `capture.IDENTITY_KEYS`/`strip_identity_keys()` and the strip lives INSIDE `build_metadata()` so no call site can forget — mem0 promotes user_id/agent_id/run_id out of the payload, so a copy in metadata is a second identity. TC-SEC-04: new `status.py` (deviation D25) — `status_report(paths_only=)` + `main()`, JSON on stdout, `_redact_mapping` masks credential-shaped keys and inline secret patterns, LLM key reported only as config/env/unset; imports no mem0/fastembed/network so it works with the stack down. Caught a real defect while testing it: my first registry query guessed a `sync_log.status` column that does not exist (real schema is `(ts, kind, detail)`), and the broad `except sqlite3.Error` made it silently return zeros — worse than an error for a diagnostic. Rewrote against the real schema and added a test that SEEDS a registry (sessions/sync_log/dup_rate) so the numbers are asserted, not just the shape. Also wired `python -m mem0_adapter status` as a verb. Suite -> 431 passed / 1 skipped. sync_core --check OK.
- 2026-12-09 (23) - BATCH E DONE (runtime no-cloud gates, TC-NET-03..06). New tests/unit/test_no_cloud_runtime.py (40). The socket spy records every connect attempt and blocks all of them; blocking loopback too is deliberate (no test may touch the live store) so the invariant under test is "no NON-LOOPBACK host", not "no sockets" - the local recall path legitimately dials 127.0.0.1:6333. SocketBlocked subclasses ConnectionRefusedError (an OSError) so health probes and degrade paths behave exactly as with a genuinely refused port, while a guarded leak still fails with an unmistakable message. TC-NET-04 passes VACUOUSLY in the repo venv (requests/httpx/openai/mem0/anthropic/boto3/posthog are not installed), so test_net_04c is a positive control that fabricates a fake `requests` in sys.modules and proves the detector detects; AUDITED_MODULES is derived from rglob so a new module cannot escape the audit. TC-NET-06 was already pinned by test_swp_05 and is re-pinned here from the no-cloud angle across all four key env vars. REAL BUG FOUND AND FIXED (not a contract change): local_swap._local_forget_repo built `memory(cfg)` OUTSIDE its try block, so with Qdrant down forget_remote_repo raised instead of degrading like every other local_* helper (violates DESIGN 1.4 "anything that can fail is wrapped" / 5.7). Moved construction inside the guard. Suite -> 471 passed / 1 skipped. sync_core --check OK.
- 2026-12-09 (24) - BATCH F DONE (transcript resolution + echo guard, 22 new tests). KEY FINDING (deviation D31): the steps 1-14 tests use their OWN TC-* numbering which collides with the handoff plan's, so an ID-string diff over-reports gaps (claimed 64, real 29). Re-did the gap analysis semantically. Implemented the DESIGN 7.1 resolver `transcript.resolve(session_id, hook_input, *, transcript_search_roots, home, platform) -> TranscriptRef|None` in the R-TRA-01 order (session-state -> payload -> workspaceStorage newest-mtime -> custom globs) - it did not exist before; capture had a private `resolve_transcript` with only 3 candidates and no kind. New tests/unit/test_transcript_resolve.py (13). R-TRA-02: added the `transcript_kind` column to the registry DDL + SESSION_COLUMNS + a `_migrate()`/`_ensure_column()` that ALTERs an existing DB (CREATE TABLE IF NOT EXISTS is a no-op there, so an old registry would otherwise fail every upsert) - deviation D30. capture now records the kind on create AND updates path/kind when the resolved location changes (D28); missing transcript now sets registry status='missing-transcript' and returns {"status":"error","reason":"missing-transcript"} per R-TRA-03 (was an ad-hoc `transcript-not-found:<sid>` string nothing asserted). New helper platforms.vscode_user_dir() (D26). copilot_events.parse() widened to accept a transcript FILE as well as a directory, because DESIGN 7.2 (directory signature) and DESIGN 9 (passes ref.path, a file, for non-session-state kinds) conflict - resolved so 9's call site runs verbatim (D27). TC-DDP-01 found a REAL gap: capture called to_messages(parsed.events, cfg) with no injected_lines, so recalled text was re-extracted as a new fact even though the normalizer supported stripping; wired capture._injected_lines() to the evidence store's injected_memories() (DESIGN 8 calls the key last_injected_context, which the vendored EvidenceStore does not have - D29) and pinned it with a dedupe=0 test that failed for exactly the plan's stated reason ("echo reaches the LLM"). TC-DDP-05 pinned at band 90 / similarity 0.88 (threshold_for(90)=0.875 merges, threshold_for(80)=0.90 leaves the same pair alone) incl. union event ranges on the survivor and the user-wide scan with no project filter. TC-SWP-02/03/04, TC-PAR-07 and TC-TRA-06 were already covered under the old numbering - plan IDs written into those tests so the mapping greps. Suite -> 493 passed / 1 skipped. sync_core --check OK. Fork untouched.
- 2026-12-09 (25) - BATCH G DONE (fault drills, plan TC-FLT-02..07, 7 new tests; suite 500 passed / 1 skipped). New `tests/fault/test_fault_handoff_drills.py`: TC-FLT-02 runs the **real** `adapter\core\flush_worker.py` as a subprocess against a fake stack module whose `add()` raises `ConnectionRefusedError` on a refused loopback port, then asserts the four things the plan names: worker log carries `"status": "error"`, the reason (`add-failed: ... 127.0.0.1:<port>`) is in `flush-worker.log`, the `.running` handoff was **requeued** to `.json` (not consumed), and the evidence store recorded `status=error, attempts>=1`. Verified non-vacuous with a throwaway probe that printed the real worker log. TC-FLT-03/06 drive `hook_runner.recover_pending_handoffs()` with mtime ageing: a fresh `.running` is left alone, a stale one (>300 s) is released and relaunched, an expired one (>7 d) is deleted with **no** launch, plus a young-handoff negative control. TC-FLT-04 proves the *pipeline* (not just the reader) survives 4 malformed lines: `semantic-succeeded`, cursor advanced, `lines_skipped=4`, `status=ok` (4/8 is exactly `SUSPECT_RATIO`, not above it). TC-FLT-07 spends the vendored `MAX_FLUSH_ATTEMPTS` budget on a permanently missing transcript and asserts `gave-up` + `status` visibility (deviation D33). **No adapter code changed** - the behaviour was already correct; deviations D32/D33 recorded. Mutation-probed the stale/expiry assertions.
- 2026-12-09 (26) - BATCH H DONE (installer contract, plan TC-INS-07..10, 10 new tests; suite 510 passed / 1 skipped). New `tests/unit/test_install_driver_contract.py` + `tests/unit/test_status_paths.py`. TC-INS-07 now lints params <-> `### -Name` headings in BOTH directions for install.ps1 AND uninstall.ps1 (deviation D34) - red for exactly the drift the plan warns about: uninstall's `-PurgeData`/`-WhatIf` existed only in prose. Added `## Uninstall parameters` to Installation.md. Added `-HookPython` to install.ps1 (DESIGN 17 step 1; deviation D35) - validated against platforms.HOOK_PYTHON_MODES, written to config.json, forwarded to `render-write --hook-python`, and install-state.json now records `hook_python_resolved` (DESIGN 17 step 10). Verified live: `-HookPython pythonw` appears in the WhatIf plan and `-HookPython bogus` is rejected by ValidateSet with exit 1. TC-INS-08 pins the broken-venv abort three ways: `pre_flight()` names `venv_import` in `failed`, the CLI exits non-zero (the driver aborts on `$LASTEXITCODE`), and nothing is written. TC-INS-09 automates the plan's manual case (deviation D36): real `install.ps1 -WhatIf` under pwsh with USERPROFILE/APPDATA redirected to tmp, byte-comparing hooks file + foreign pre-tool-hook.json + mcp.json and asserting the data dir was not created; the WhatIf output now names the concrete config/hooks/MCP/state paths so the dry run doubles as a target check. TC-INS-10 asserts the full inventory (9 logs/dbs + hooks_file) each with exists/size_bytes/mtime, the resolved hook interpreter, missing-file degradation, and the `--paths` CLI surface. No adapter/core code changed; sync_core --check OK; fork untouched.
- 2026-12-09 (27) - BATCH I DONE (LLM provider, DESIGN 22 / plan TC-LLM-01..15 + TC-NET-07, 70 new tests; suite **581 passed / 1 skipped**). New `adapter/mem0_adapter/llm_provider.py`: `select_provider()` reads `llm.provider` (default `auto`) and picks the dialect from `llm.base_url` with the **same end-anchored rules** as `C:\git\cc\pretoolhook\src\LlmReview.ps1` (512-540) - `/v1/messages` or `/anthropic[/v1]` or a bare api.anthropic.com host -> anthropic, everything else -> openai-chat; `build_mem0_config()` replaces ONLY the `llm` section of `mem0_local.load_config()` and the local path is byte-identical (pinned by a dict-equality test); `redact_before_egress()` runs the vendored secret scrubber on every message before it leaves the process (R-LLM-09); `resolve_key()` order is config -> keyring `('mem0-companion','llm')` -> env, and the key is never returned or printed (doctor reports `config`/`env`/`keyring`/`unset`). New `tests/fixtures/fake_anthropic.py` is the 22.12 loopback fake: it validates BOTH dialects and answers 400 on any violation, so a wrong header or a `response_format` in the body fails the request, not just the assertion. TC-NET-07 proves the anthropic client only ever dials the loopback port. Wiring: `capture.py` now calls `redact_before_egress()` then `llm_provider.memory(cfg)` and maps any add failure through `map_error()` into the registry `sync_log` (reason string is now `add-failed: <class>: <detail>`, deviation in D38/D39 notes); `python -m mem0_adapter doctor --llm` is live-verified against the real :3030 (`dialect: openai-chat`, `model: deepseek-v4-flash`, `egress: loopback`, `result: ok`, exit 0). TWO REAL SDK DEFECTS the fake server exposed and `_pin_llm()`/`_pin_anthropic_sampling()` now work around - see D39. Deviations D37-D41 recorded; **D41 is an explicit open item** (22.8's `-LlmBaseUrl`/`-LlmProvider` installer flags are not implemented). `openai==3.66.0` added to the repo test venv for the openai-dialect wire test. sync_core --check OK; fork untouched; no non-loopback URL in adapter\*.py.
- 2026-12-09 (28) - BATCH J DONE - FINAL VERIFICATION (no code change). Commands run and results: (1) `.venv\Scripts\python.exe -m pytest tests -q --tb=short` -> **581 passed, 1 skipped, exit 0** (the 1 skip is the stage-3 eval gate, plan 28: needs the authored full50.jsonl). (2) `scripts\sync_core.py --check` -> OK, `adapter\core` matches upstream. (3) `git -C C:\git\github\mem0-oss status --porcelain` -> empty, fork untouched. (4) URL audit over `adapter\**\*.py`: every literal http(s) URL is 127.0.0.1 (bridge base, and the deliberately neutralized `DEFAULT_API_URL`/PostHog URLs in the vendored core); the only other host-shaped string is the `ANTHROPIC_HOSTS = ("api.anthropic.com",)` **dialect-matching constant**, which is never used to build a request. (5) `scripts\install.ps1 -WhatIf` -> exit 0, prints the four concrete target paths and writes nothing. (6) `install render-write --coverage medium --hook-python auto` -> exactly **4 camelCase keys** (sessionStart, userPromptSubmitted, agentStop, preCompact), no PascalCase duplicate, every command starts with the resolved sibling `C:\Python314\pythonw.exe` and quotes the absolute dispatcher path. (7) `scripts\uninstall.ps1 -WhatIf` -> exit 0, removes only the hooks file / MCP entry / bridge task. Gates from the previous batches still hold (they are pinned by tests, not re-checked by hand). Remaining manual sign-offs: TC-HST-09 and the readability half of TC-INS-09 (plan 28 marks them M). Open item: D41 (22.8 installer flags). Handoff conformance batches A-I are complete; the 29 genuinely-missing plan cases are all closed except the manual ones.
- 2026-12-09 (29) — INDEPENDENT REVIEW of batches A–J by a second reviewer (docs-only session; no code changed). Verified independently: full suite **582 collected / 581 passed / 1 skipped, exit 0**; **186/186 plan IDs** present in tests except TC-HST-09 (manual, by design) — the test suite actually references 233 distinct IDs because earlier steps use their own numbering (the agent's own D31 note); `render-write` against the real stack venv emits **4 camelCase keys** with `hook_python_resolved = ...\.venv\Scripts\pythonw.exe`; a real hook invocation through **pythonw.exe** with a piped payload exits 0, opens no window, and writes `hooks.jsonl` + `evidence.sqlite3` + `provenance.db` into a throwaway data dir; `status --paths` and `doctor --llm` both work. **Live install is still on the old contract** — `~\.copilot\hooks\mem0-adapter.json` holds all 8 keys (`ConvertFrom-Json` refuses it: "keys with different casing") and `config.json` has no `hook_python`/`llm` keys, so every event still double-fires until an install is re-run. New gaps found and recorded: **G1** `install.self_test_hook()` is never called by the driver (step 7b probes `python.exe`, not the rendered `pythonw.exe`); **G2** = D41, no `-LlmBaseUrl`/`-LlmProvider`/SDK-install wiring, `allow_cloud_egress` must be set by hand; **G3 (new, not in the agent's notes)** `python -m mem0_adapter doctor --llm` raises `ModuleNotFoundError: memory_core` with the documented single-`PYTHONPATH` form, because `llm_provider.py` imports `memory_core` at module import time (contradicts the design's lazy-import rule); **G4** stage-3 eval still skipped; **G5** the two manual sign-offs. Delivered `docs\Installation-Patch-2026-12-09.md` (upgrade path, Bedrock enablement, rollback, verification, the gap list) and refreshed `docs\Installation.md` (single-spelling hook contract, LLM provider section, rendered-command probe, 8 new troubleshooting rows). Doc-lint (TC-INS-07) still green.
- 2026-12-10 (30) — INCIDENT + RECOVERY: memories "vanished" after the restart (user reported the MCP returning nothing for their nickname). **Nothing was deleted.** The live Qdrant was serving the wrong storage root: an unqualified `qdrant.exe` (PID 11444, no arguments, **no config file, no scheduled task**) had been started at 06:25:30Z and defaulted to `./storage` **relative to its working directory**, i.e. `mem0-install\storage` (0 points), while the real store `mem0-install\data\qdrant-server` still held **11 points** (last written 05:58Z, before that restart). Evidence: `storage\raft_state.json` mtime == process start; the nickname memory in `history.db` has ADD + 2 UPDATE rows and **no DELETE**; old-store probe (a *copy* mounted on port 6335, live instance untouched) listed alex×6, conc×3, frank×2 incl. "User's nickname is Sparky". FIX (option A, user-approved): wrote `mem0-install\config\config.yaml` with absolute `storage_path`/`snapshots_path`; re-registered `QdrantServer` with `--config-path "<abs>"`, WorkingDirectory = install root, AtLogOn, RunLevel Limited (`Register-ScheduledTask` needs an **elevated** shell — my non-elevated attempt failed with access-denied and the service was down briefly); user ran `C:\temp\qdrant-repoint.ps1` elevated. Verified after: healthz `healthz check passed`, `mem0` **11 points**, status green, task Running, and `mem0-local` search returns Sparky again. Safety copy kept at `C:\temp\qdrant-oldstore-copy` (2.7 GB); stale `mem0-install\storage\` (~1.9 GB) is now unused. **Rule for all future drills/scripts: never start Qdrant with a bare `qdrant.exe`/`Start-Process` from an arbitrary folder — go through the `QdrantServer` task or pass `--config-path` explicitly.** Leaked test memory `b76ac34e…` (`sess-net07`) is back with the restore and still pending deletion.
- 2026-12-10 (30) - PATCH INSTALL APPLIED TO THIS PC + G3 FIXED. Followed docs\Installation-Patch-2026-12-09.md against the LIVE install, logging every command and its real output to docs\update_install.md (the user asked for a traceable transcript for rollback/troubleshooting). Before-state captured: hooks file 2769 bytes with **8 keys** (both spellings; ConvertFrom-Json refuses it) and interpreter python.exe; config.json had no hook_python/llm keys. Backups: mem0-adapter.json.bak-20261209, config.json.bak-20261209. install.ps1 -WhatIf exit 0 and provably wrote nothing (SHA256 of pre-tool-hook.json + mcp.json unchanged, hooks file still 2769, no new report). install.ps1 -Force exit 0 "Install complete." with no-cloud-audit + vendor-drift + pytest:install(18) all passed; mcp.json status **unchanged** (idempotent, no rewrite, no new .bak). After: hooks file 1461 bytes, **4 camelCase keys**, every command C:\git\ad-hoc\mem0-install\.venv\Scripts\pythonw.exe; config.json merged (gained hook_python, kept warm_bridge/mem0_factory); install-state.json gained hook_python_resolved. §3.4 probe of the rendered pythonw command: exit 0, no console window, evidence.sqlite3+provenance.db+logs\hooks.jsonl created, no plugin-errors.log. Foreign files byte-identical by SHA256. **G3 WAS REAL AND IS MINE**: doctor --llm with the documented single PYTHONPATH raised ModuleNotFoundError: memory_core because batch-I llm_provider.py imported the vendored memory_core at module import; every test file adds adapter\core to sys.path itself, which is why 581 tests passed while the documented command failed. Fixed red-first: new test_llm_16_module_imports_without_core_on_path runs a SUBPROCESS with a controlled PYTHONPATH (only adapter) - failed with the exact error, then _redact_secrets() was made a lazy importer that self-bootstraps adapter\core (the dispatcher.py pattern). Verified on both interpreters with the documented single-path command (provider stack / dialect openai-chat / egress loopback / result ok / exit 0). Suite **583 passed / 1 skipped**; sync_core --check OK; fork clean; uninstall -WhatIf still surgical. Docs: Installation.md gained a 7-step "Enabling AWS Bedrock extraction" subsection (three routes: /anthropic+x-api-key, /openai/v1+Bearer, native SigV4 aws_bedrock/aws_region; fail-closed allow_cloud_egress; key via env/keyring; privacy = conversation batch + up-to-10 existing memories; how to revert) and its G3 wording corrected; patch doc G3 marked FIXED. Bedrock NOT enabled here - this PC stays on :3030, Bedrock is for the target PC. NOT committed and NOT pushed (user commits manually; user declined push). Awaiting user: Developer: Reload Window, then one-prompt single-record check and the no-console-window check (TC-HST-09 / V12-V13). Evidence the double-fire was real is preserved in update_install.md §F5 - the same prompt appears twice in hooks.jsonl, once with hook_event_name/session_id (PascalCase key) and once with sessionId/numeric timestamp (camelCase key).
- 2026-12-10 (31) - CONSOLE WINDOW ON agentStop FIXED (docs\handoff-2026-12-10\FIX-git-console-window.md). Symptom: after the hooks moved to pythonw.exe a console window flashed at every agentStop. Root cause (measured by the handoff, re-confirmed here): the vendored memory_core._git() spawns git with no creationflags and _resolve_repo_cached() calls it FOUR times per resolution (rev-parse --show-toplevel, config --get remote.origin.url, branch --show-current, rev-parse HEAD); git.exe is console-subsystem and its parent pythonw.exe has no console, so Windows allocated a NEW console per child. capture_output=True does not help - redirected pipes do not suppress console allocation. Fix is three additive changes and NO edit to adapter\core\* (generated; drift check must stay green and a re-vendor would silently revert a hand edit): (1) platforms.no_window_kwargs() -> {"creationflags": CREATE_NO_WINDOW} on nt, {} elsewhere, with subprocess imported lazily so the module stays import-light for hook processes; (2) local_swap._local_git(cwd,*args) behaviourally identical to upstream (check=False, capture_output=True, text=True, timeout=0.5, "" on OSError/TimeoutExpired, stripped stdout on exit 0) plus the kwargs; (3) local_swap.apply() rebinds it through a new OPTIONAL_REBINDINGS loop that only applies when the symbol exists and logs "console windows may reappear" when it does not - _git deliberately NOT added to REQUIRED_UPSTREAM_SYMBOLS because it is a private upstream symbol (a rename must bring the window back, not brick the adapter). Works because _resolve_repo_cached resolves _git as a module global at call time and the sync_core patch block calls apply(globals()). Tests written RED FIRST in tests\unit\test_pythonw_stdio.py: TC-PYW-11 (both branches, monkeypatching the module reference NOT the real os module - patching os.name globally crashed pytest with NotImplementedError: cannot instantiate PosixPath), TC-PYW-12 (memory_core._git IS local_swap._local_git after a production-style import), TC-PYW-13 (output byte-identical to the pristine upstream body for all four provenance calls; "" for bogus cwd and bogus subcommand), TC-PYW-14 (empty/required-missing namespace still raises LocalSwapError; required-present-without-_git applies cleanly + warns; _git not in REQUIRED_UPSTREAM_SYMBOLS; OPTIONAL_REBINDINGS is exactly {"_git": _local_git}), TC-PYW-15 (Windows-only real probe). All six red for the stated reasons, then green. TEST-PLAN: the five IDs appended under TC-PYW with a dated append-only note (no existing case renumbered). DEVIATION from the handoff, forced by the environment: TC-PYW-15's NEGATIVE CONTROL (flagless child reports a non-zero console handle) is NOT observable in this agent session - this is a headless window station where GetConsoleWindow() returns 0 for EVERY child regardless of flags and kernel32.AllocConsole() fails (measured: parent 0, child without flags 0, child with CREATE_NO_WINDOW 0, AllocConsole returned 0). So the test asserts the positive guarantee (with-flags handle == 0) ALWAYS, and gates the negative control on measurement: if the flagless child also reports 0 it pins the flag value instead of asserting a handle it cannot observe; on a normal interactive desktop the non-zero control is asserted. Asserting non-zero here would have failed a correct fix; dropping the control silently would have been a fiction. VERIFICATION: full suite **589 passed / 1 skipped / 0 failed** (583 + 6 new; TC-PYW-11 is two cases). Qdrant had DIED mid-session (three tests failed on WinError 10061); proved the failures were environmental by stashing my changes and reproducing the identical three failures at baseline, then restarted bin\qdrant.exe (pid 11444) and the suite went green. sync_core --check OK and adapter\core shows no modification; fork clean. Fresh-interpreter check with both paths: _git is _local_git True, search_memories rebound True, and provenance still resolves (project_id fghxu-mem0-companion-768374ac67, branch master, identity https://github.com/fghxu/mem0-companion). Instrumented subprocess.run under pythonw.exe and recorded all FOUR git calls carrying creationflags 134217728 (CREATE_NO_WINDOW) - the throwaway probes were deleted afterwards. install.ps1 -WhatIf exit 0 with the four concrete targets and the hooks file hash unchanged; install.ps1 -Force exit 0 "Install complete." with no-cloud-audit + vendor-drift + pytest:install(18) passed. Post-install: hooks file **byte-identical** (SHA256 9D54319F...874F before and after, 1461 bytes) with exactly **4 camelCase keys** all on pythonw.exe, and install-state.json refreshed (installed_at 2026-12-10T06:27:54+00:00). Out of scope respected: G1, G2/D41, G3, G4 untouched; detached-worker spawn, bridge spawn, telemetry, hook coverage, dispatcher routing, recall output and the LLM provider unchanged. telemetry.py:566 still has a flagless Popen but telemetry is hard-disabled (is_enabled() -> False) so it never runs - left alone per §3.4. MANUAL (human): reload the VS Code window, run one agent turn to completion, confirm no console window appears and logs\hooks.jsonl gains exactly one record per event, and confirm the latest registry row still has project_id/branch.
- 2026-12-10 (32) - CONSOLE WINDOW FINALLY CLOSED (docs\handoff-2026-12-10\FIX-2-console-window-exhaustive.md). Handoff #1 (f930a41) was necessary but NOT sufficient - a window still flashed at agentStop because a second, independent spawn was never enumerated: config._machine_label() (config.py:444) called platform.system() and platform.release(), which on Windows run `cmd /c ver` through a shell with NO creationflags. cmd.exe is console-subsystem and the hook host pythonw.exe has no console, so Windows allocated a NEW console per call. It fires inside _machine_id() on every config.load_config(), i.e. in EVERY hook event (dispatcher x4 actions), the flush worker AND the conversation MCP - strictly more frequent than the git calls. Measured BEFORE (instrumented, under pythonw, with platform._uname_cache forced cold): config.load_config() = 2 records / 1 real process `ver` shell=True flags=0 UNFLAGGED; dispatcher stop = 9 records, 0 unflagged (4 git pairs CREATE_NO_WINDOW + 1 worker DETACHED_PROCESS|CREATE_NEW_PROCESS_GROUP=520). AFTER: load_config = **0 records**; dispatcher stop = 9 records, **0 unflagged** (4 git pairs 134217728 + the detached worker 0x208). Fix is three edits in config.py only: _machine_label() built from sys.getwindowsversion() + PROCESSOR_ARCHITECTURE on nt ("Windows 10.0.26300 (AMD64)") and os.uname() on POSIX with an AttributeError fallback; _new_machine_id() uses socket.gethostname() (same value, no probe, same <node>-<8hex> shape); `import platform` removed from the module entirely. adapter\core\* NOT touched (sync_core --check OK, git status clean for adapter/core, fork clean). DIAGNOSTIC added per §7: dispatcher._console_diagnostics() puts console_hwnd (ctypes kernel32.GetConsoleWindow, no subprocess) and ppid into every hooks.jsonl record, exception-safe (never breaks a hook). Observed on real invocations: **console_hwnd = 0** in all 6 records written since the change (session-start/stop/flush) - so the console is NOT inherited from the launcher and the window really was ours. A real hook run through the INSTALLED hooks command (pythonw.exe + agentStop payload) exited 0, appended exactly one record (419 -> 420) carrying console_hwnd=0 and ppid=33296. TESTS red first in tests\unit\test_pythonw_stdio.py: TC-PYW-16 (load_config spawns zero), TC-PYW-17 (dispatcher stop: every spawn flagged, no shell=True), TC-PYW-18 (static scan for platform.(system|release|uname|win32_ver|node|processor|architecture)( = 0 matches in adapter\mem0_adapter\*.py), TC-PYW-19 (Windows label non-empty + contains "Windows" + zero spawns, asserted in a FRESH process), TC-PYW-20 (flush_worker.main over a real prepared handoff), TC-PYW-21 (detached kwargs + bridge STARTUPINFO asserted as kwargs, no process started). 5 of 6 were red with the stated reason (`AssertionError: shell=True in the worker: ['ver']`, `spawned: 2`, 2 static hits); **TC-PYW-21 was green at baseline on purpose** - it pins flags that were already correct and exists so a future blanket "CREATE_NO_WINDOW everywhere" cannot flatten the legitimately-detached worker/bridge. DEVIATIONS / findings worth keeping: (a) TC-PYW-17 and TC-PYW-20 initially PASSED at baseline - platform.uname() memoises into platform._uname_cache, so an in-process audit is blind once anything probed first; the spy now clears that cache (the exact trap the handoff warns about, hit for real). (b) TC-PYW-20 was then green for a second vacuous reason: an empty hook_input short-circuits at prepare_flush -> nothing-to-flush and never reaches load_config; the handoff now carries evidence events AND the test asserts load_config was actually reached. (c) TC-PYW-18 first flagged my own prose - the scan now skips comment lines and the docstring avoids the call syntax. (d) The doc names hook_runner.py/flush_worker.py/detached_process_kwargs as adapter modules; they live in the VENDORED core (adapter\core\hook_runner.py, adapter\core\flush_worker.py, memory_core.detached_process_kwargs) - tests import them from there, no adapter-side file was invented. (e) The doc's §6 TC-PYW-21 says hook_runner.detached_process_kwargs(); asserted on memory_core.detached_process_kwargs("win32") which is what hook_runner._launch_handoff actually calls. Full suite **595 passed / 1 skipped / 0 failed** (589 + 6; 596 collected). sync_core --check OK. install.ps1 -WhatIf exit 0 with the four concrete targets and the hooks file hash unchanged; install.ps1 -Force exit 0 "Install complete." with no-cloud-audit + vendor-drift + pytest:install (18 passed) all green; hooks file **byte-identical** (SHA256 9D54319F...874F, 1461 B) with exactly **4 camelCase keys** all on pythonw.exe; install-state.json refreshed (2026-12-10T07:30:36Z). pre-tool-hook.json unchanged (159965677930FFBB...). mcp.json was REWRITTEN this run (mtime 02:30:34) but is **semantically identical** to its own .bak - same three servers, same commands/args, only the key order inside the mem0-companion entry differs (command/args swapped); disclosed because the earlier patch-install run reported it "unchanged". Qdrant was NOT restarted or touched in this task (the QdrantServer task is Running with its explicit --config-path, per the rule in item 30). Out of scope respected: G1, G2/D41, G3, G4 untouched; no shell=True added anywhere; no global CREATE_NO_WINDOW; telemetry.py:566 left alone (dead code). MANUAL (human): reload the VS Code window, run one agent turn to completion and confirm NO console window appears; then read the last line of logs\hooks.jsonl and check console_hwnd is still 0.

- 2026-12-10 (33) - TERMINAL-PANEL POP-UP: ROOT CAUSE FOUND AND FIXED (settings only; no code change). Authority: docs\handoff-2026-12-10\HANDOFF-terminal-popup-investigation.md (OPEN). The terminal that "appears when the agent finishes" is the chat agent's run-in-terminal tool terminal, and VS Code reveals it because of a non-default user setting. Verbatim workbench code (VS Code 1.149.0, out\vs\workbench\workbench.desktop.main.js): `_handleTerminalVisibility(e,t){let i=!!this._chatWidgetService.getWidgetBySessionResource(t);this._configurationService.getValue("chat.tools.terminal.outputLocation")==="terminal"&&i&&(this._terminalService.setActiveInstance(e.instance),this._terminalService.revealTerminal(e.instance,!0))}`. Setting descriptions (NLS 31364/31365/31363): "Where to show the output from the run in terminal tool." / "Reveal the terminal in the panel or editor in addition to chat." / "Reveal the terminal output within chat only." Default is **"chat"**; this PC had **"terminal"**, so every tool run revealed the panel; the last tool run of a turn is what the user sees as "a terminal at the end of the turn". Why the tab showed pythonw: the tool terminal's shell came from the default terminal profile (registered setting "chat.tools.terminal.terminalProfile.windows" = "The terminal profile to use on Windows for chat agent's run in terminal tool", default null), and at screenshot time the default profile resolved to C:\git\ad-hoc\mem0-install\.venv\Scripts\pythonw.exe. Why it survived closing the tab / Kill All Terminals / new chat / reload: the tool terminal is persisted with shellLaunchConfig {hideFromUser:true, forcePersist:true, icon:"chat-sparkle"} (seen in the 02:42 state.vscdb backup under terminal.integrated.bufferState) and terminal.integrated.enablePersistentSessions defaulted to true, so it was revived. TWO EARLIER "MITIGATIONS" WERE INERT: (a) `chat.agent.terminal.showOnRun` does NOT exist in 1.149 (0 occurrences in the workbench bundle) - setting it to false did nothing, which is why "problem persists anyway"; (b) `terminal.integrated.focusAfterRun:"terminal"` is an accessibility setting for "Terminal: Run Selected Text In Active Terminal" (NLS 30829) and is unrelated. FIX APPLIED (user settings.json, 3 keys, all reversible): (1) "chat.tools.terminal.outputLocation": "terminal" -> **"chat"** (VS Code default) - stops the reveal; (2) added "chat.tools.terminal.terminalProfile.windows": {"path":"C:\\Program Files\\PowerShell\\7\\pwsh.exe"} (replaces the default resolver for the tool; uses {path,args?,icon?} profile shape) - the tool terminal can no longer inherit a pythonw default profile; (3) "terminal.integrated.enablePersistentSessions": false was already written by the user at 19:16:18 - nothing to revive a revealed terminal after a reload. Verified live, no reload needed: settings.json parses (10,032 B, JSON OK), and writing it at 20:02:43 caused VS Code to re-push the agent-host config at 20:02:43.732 with "defaultShell":"C:\\Program Files\\PowerShell\\7\\pwsh.exe" - proving the config plumbing reacts immediately. Qdrant points_count still **11**. MEASURED BEFORE THE FIX (this session): a real turn end at 19:46:20 (adapter Stop hook record, stopReason end_turn, console_hwnd 0, ppid 11860) produced NO terminal.log line, NO new ConPTY and NO layout change (terminal.isHidden stayed true, terminal.integrated.layoutInfo unchanged: 1 tab, terminals: [], activePersistentProcessId 11) - because my SDK/chats sessions use hidden AHP capture terminals (hideFromUser), not the RunInTerminalTool reveal path; the user's native chat is the path that reveals. Also found: VS Code attaches a hidden terminal instance to every agent-host tool command (each one logs "Shell integration failed to add capabilities within 10 seconds" in terminal.log), and the agent host has TWO hook executors - the extension host uses child_process.spawn(powershell.exe -ExecutionPolicy Bypass -NoProfile -NoLogo -Command <cmd>) for VS Code chat sessions (GitHub Copilot Chat Hooks.log, 24 lines, session e489282e) while CLI/SDK sessions get copilot-runtime.exe -> pwsh.exe -nop -nol -c '<cmd>' (captured live 19:40:40). hooks.jsonl has one torn line (two concurrent appends interleaved) - adapter robustness note, out of scope. STILL TO CONFIRM (human): one turn in the native chat UI should now show NO terminal tab and no panel reveal; after the next reload nothing should be revived. If the tab still returns, the last resort remains deleting chat.terminalSessions + terminalChat.toolSessionMappings from workspaceStorage state.vscdb with VS Code closed (backup first).

- 2026-12-10 (34) - TERMINAL POP-UP: SECOND (AND REAL) ROOT CAUSE FOUND AND FIXED - the venv pythonw is a uv TRAMPOLINE. Item 33 explained the VS Code panel-tab variant; the window the user still saw is a **Windows Terminal window** created by the hook interpreter itself. Controlled proof (C:\temp\spawn_modes.py, spawned from a console-less pythonw parent exactly like copilot-runtime.exe; CASCADIA/ConsoleWindowClass windows watched): mode "venv pythonw.exe" (what the hooks used) -> **NEW Windows Terminal window titled `C:\git\ad-hoc\mem0-install\.venv\Scripts\pythonw.exe`** (the exact string from the user's screenshot, truncated to the process command line); mode "venv python.exe + SW_HIDE" -> no window; mode "base uv CPython pythonw.exe" -> no window; mode "base python.exe + SW_HIDE" -> no window. Mechanism: `.venv\Scripts\pythonw.exe` is a 45,568-byte uv launcher trampoline with no python*.dll beside it; it re-execs `C:\Users\Frank\AppData\Roaming\uv\python\cpython-3.11-windows-x86_64-none\python.exe` (CONSOLE subsystem) with default flags. The parent has no console, so Windows allocates a NEW console -> Windows Terminal (the default terminal application on this PC) shows a window; CPython sets the console title to sys.executable (the venv pythonw path). Fires on EVERY adapter hook: sessionStart, userPromptSubmitted, agentStop, preCompact - hence "a terminal appears when the agent finishes" plus occasional session-start/first-prompt windows. Why earlier instruments missed it: hooks.jsonl console_hwnd is the DISPATCHER's console = 0 (pythonw is GUI; the console belongs to the re-exec'd base python.exe, a different process) and no window watcher was ever running at a real hook event - the live capture finally caught it: `20:25:59.380,hwnd=1117920,pid=17228,WindowsTerminal,CASCADIA_HOSTING_WINDOW_CLASS,C:\git\ad-hoc\mem0-install\.venv\Scripts\pythonw.exe` + PseudoConsoleWindow owner pid 10064 (gone by inspection, window transient). FIX (code, survives reinstall): platforms.hook_python() now calls _unwrap_trampoline(): if the chosen exe is pythonw.exe whose directory has no python*.dll, it reads `home =` from the venv's pyvenv.cfg and returns `<home>\pythonw.exe` (a real GUI-subsystem interpreter), appending a warning naming the trampoline and the substitute. The adapter is stdlib-only, so the base interpreter is sufficient (MCP servers keep using the venv via mcp.json, unchanged). Tests red-first: TC-PYW-22 (fake venv: trampoline -> base\pythonw.exe, warning names "trampoline"; explicit pythonw input also unwrapped) and TC-PYW-23 (interpreter with python311.dll beside it is left alone; POSIX and `py` launcher untouched). LIVE APPLY: `install.py render-write --coverage medium --target ~\.copilot\hooks\mem0-adapter.json --force true` -> hook_python_resolved = C:\Users\Frank\AppData\Roaming\uv\python\cpython-3.11-windows-x86_64-none\pythonw.exe, hooks file 1,601 B with 4 camelCase keys, every command on the real interpreter. END-TO-END: the real rendered command (base pythonw + dispatcher.py stop, piped stdin, temp MEM0_CODE_DATA_DIR) -> rc 0, no stdout/stderr, evidence.sqlite3+provenance.db+logs created, **0 visible console windows**. Suite: tests/unit+tests/fault **514 passed, 0 failed**; sync_core --check OK; Qdrant points_count **11**. NOTE: the live hooks file had been rewritten at 20:27:49 (1,149 B, 3 keys, agentStop missing - not by this agent); the render restored the canonical 4-key medium set with the fixed interpreter; the 3-key file is preserved at `mem0-adapter.json.bak-trampoline-20261210`. Item 33's settings changes stay: `chat.tools.terminal.outputLocation: "chat"` (stops the VS Code panel reveal) and `chat.tools.terminal.terminalProfile.windows: pwsh` (pins the tool terminal shell). Post-fix check: one turn -> no Windows Terminal window and a new `stop` record in hooks.jsonl; the CLI runtime reloads the hooks file on change, otherwise reload the window. **USER-CONFIRMED FIXED 2026-12-10 ~20:33 ("it seems the fix worked")**; hooks kept firing afterwards (stop records at 20:30:47, 20:31:53, console_hwnd 0). Full step-by-step record of this fix (code, tests, exact commands, evidence, rollback, re-diagnosis): **docs\handoff-2026-12-10\FIX-3-terminal-popup-trampoline.md**. Design rationale and full options analysis: **docs\handoff-2026-12-10\DESIGN-pythonw-window-removal.md**.

- 2026-12-12 (35) — FIX-2026-12-11 COMPLETE (F1–F8 + F10, 9 local commits, never pushed): F1 16f195d payload canonicalization, F2 b62be12 one data dir, F3 8162090 single-writer handoff, F4 b3e8ca3 new hook actions, F5 1f3247a autoschedule readiness, F6 0dfb375 stack-config decoupling, F7 9b757e3 title/source_agent, F8 261eb04 self-test+status evidence, F10 a416d5f MCP audit log. Gates: `tests/unit` green, `tests/fault` 12 passed, full smoke green, `repro_handoff.py` exit 1 (BROKEN NOT reproduced, CONTROL semantic-succeeded), `sync_core --check` OK. F9 S901–S908 ran in the fork (57 passed) — see D44. Open for the user: apply `scripts/patch_stack_mcp.py` to the live stack (dry-run verified, writes .bak) and commit the fork's F9/F3 edits.
