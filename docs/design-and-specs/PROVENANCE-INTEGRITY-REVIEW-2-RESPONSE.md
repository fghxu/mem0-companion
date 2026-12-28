# Response to the Provenance Integrity design & test review

**Review:** [../img/provenance-integrity-design-review.md](../img/provenance-integrity-design-review.md)
(reviewed `8710130`, cross-checked against `e1e89f9` and mem0 2.x)
**Response date:** 2026-12-13
**Verdict:** all ten findings accepted. Seven are defects in the design or the
tests; three are real-host/installer traps. Each fix is applied to the spec,
the design, and/or the tests.

---

## 1. Blocking bugs

| # | Finding | Disposition | Where it changed |
|---|---|---|---|
| 1.1 | `get_all(user_id=…, limit=…)` and `update(data=…)` crash/are deprecated in mem0 2.2.1 | **Accepted.** Verified in the installed venv: `get_all(*, filters=None, top_k=20)`, `update(memory_id, text=…)`, `get(memory_id)`, `delete(memory_id)`. `FakeMemory` and TC-PI-50/51 now pin the 2.x shapes. | DESIGN §10; SPEC §7 (TC-PI-50/51 + verified API note); `tests/unit/test_memory_crud.py` |
| 1.2 | `test_memory_crud.py` is committed unconditionally, so a Phase A-only release leaves it red | **Accepted.** Phases A and B now ship in **one release**; the release gate is the full TC-PI set. Phase B keeps the allowlist default (no removal in this release). | SPEC §6 #14, §8; DESIGN §12 |
| 1.3 | Two regression tests still assert the old behavior (`test_ins_03`, smoke `test_s709`), and `test_ins_03` gates `install.ps1` Step 8 | **Accepted.** Both updated in the same TDD change: medium = 5 hooks with 6 s stop/end timeouts; unknown memory returns the structured stop instead of raising. | `tests/unit/test_install.py`; `tests/smoke/test_fix_2026_12_11.py` |
| 1.4 | The stop-time sync creates the row first, so capture's `if row is None:` branch never fills title/session_start/repo metadata | **Accepted.** The sync now parses once and merges derived metadata before indexing; capture backfills on an existing row. New requirement and test added. | SPEC PI-3.5a/3.5b; DESIGN §3.1 (steps 6–8), §3.2 backfill block; `test_pi_10`, new `test_pi_10b` |

## 2. Contradictions

| # | Finding | Disposition | Where it changed |
|---|---|---|---|
| 2.1 | `ui_steps` is `list[str]` in the spec but a single string in the design, and it embeds an unrendered `{markdown}` | **Accepted.** `ui_steps` is a list of short steps built from title/date only. `conversation_open` no longer passes a fake `archive_path`; `render_archive` already proved the archive exists. | SPEC §4.2; DESIGN §5, §6.3; TC-PI-30/38 assertions |
| 2.2 | Manual precedence and `terminal_cli_only` semantics | **Accepted.** Manual sessions short-circuit before host branches; `terminal_cli_only = bool(reopen_command or terminal_cli_resume)`; `terminal_cli_resume` stays VS Code-only. The spec gains an explicit precedence section. `scoping.resume_command("vscode")` and `viewer.render_archive` stay untouched (their tests pin them). | SPEC §4.4; DESIGN §5 table + rules; TC-PI-31/32 |
| 2.3 | `memory_id` vs `id` on `memory_search` rows | **Accepted.** Emit both; `memory_id` is the spec name, `id` is kept for callers. | SPEC PI-4.1; DESIGN §6.1; `test_mcp_universal`, TC-PI-50 |

## 3. Host/installer traps

| # | Finding | Disposition | Where it changed |
|---|---|---|---|
| 3.1 | The model omits the optional `cwd`, degrading the session match to `recency` | **Accepted.** `cwd` stays optional in the schema, but the tool description and both instruction blocks now require it whenever a workspace is open. | SPEC PI-2.11; DESIGN §4.1 (description + schema); `.github/copilot-instructions.md`; `docs/design-and-specs/templates/copilot-instructions-memory.md`; TC-PI-20/45 |
| 3.2 | `memory_add` dials `local_swap.memory` and ignores a configured extraction provider | **Accepted.** Writes go through `llm_provider.memory(cfg)`. For stack/auto it delegates to `local_swap.memory()`, so the existing monkeypatch seam still holds. New test proves it. | SPEC PI-2.10; DESIGN §4.2; TC-PI-21B |
| 3.3 | `mcpServers` vs `servers`, missing `uninstall.ps1` update, and a timezone-dependent manual id | **Accepted.** All three surface functions use `_servers_key`; `uninstall.ps1` resolves the effective files and restores them; `manual_session_id` uses the injected date as-is. | SPEC V-PI-08; DESIGN §7.2, §2.3, §11; TC-PI-07 (fixed `+14:00` instant), new TC-PI-41B |

---

## 4. Test changes in this round

- `test_memory_crud.py`: `get_all(filters=…, top_k=…)`, `update(text=…)`, `memory_id` alias.
- `test_reopen_contract.py`: `ui_steps` is a list with no placeholder; manual precedence; `terminal_cli_resume` null on CLI hosts; `conversation_open` list/`markdown_path`.
- `test_archive_sync.py`: TC-PI-10 asserts derived `title`/`session_start`/`workspace`/`host`; new TC-PI-10B for the capture backfill.
- `test_memory_add.py`: description mentions `cwd`; new TC-PI-21B for the provider path.
- `test_mcp_surface.py`: new TC-PI-41B for the `mcpServers` key; instructions must mention `cwd`.
- `test_session_context.py`: TC-PI-07 now uses a `+14:00` instant so a UTC/local conversion fails deterministically.
- `test_mcp_universal.py`: rows must expose both `id` and `memory_id`.
- `test_install.py::test_ins_03`: 5 medium hooks, 6 s stop/end timeouts.
- `tests/smoke/test_fix_2026_12_11.py::test_s709`: structured `no-provenance`, not a raise.
- `tests/acceptance/PROVENANCE-HOST-CHECKLIST.md`: PI-ACT-04 now requires `cwd`; new metadata and manual-reopen checks.
