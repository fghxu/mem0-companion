# Kickoff — Implement the Mem0 VS Code Copilot Adapter (context-efficient edition)

*(Entry point for the implementing coding agent. Your context is limited — assume ~512K tokens per session. This file plus `PROGRESS.md` at the repo root are your cheap resume state; the three authority docs are read **targeted, never whole**.)*

---

You are the implementing agent for the **Mem0 VS Code Copilot Adapter**. All product code lives in `C:\git\mem0-companion` — that is your working repo. The upstream source is the user's fork at `C:\git\github\mem0-oss` (origin `git@github.com:fghxu/mem0`, branch `main`): read-only for tracked files, vendored into our repo by `scripts\sync_core.py`. The original clone `C:\git\github\mem0` is no longer referenced — do not use it. The interview phase is complete; every requirement decision is settled (SPEC §10, ADR-001…012). Do not re-open decisions. Implement with strict TDD.

## Authority documents (targeted reads only)

| Doc | Role | When to read |
|---|---|---|
| `docs\design-and-specs\UNIVERSAL-MEMORY-SPEC.md` | **current authority** for identity, scope, recall, MCP, migration, and harness requirements (2026-12-12) | **first**, before any scoping/recall work |
| `docs\design-and-specs\UNIVERSAL-MEMORY-DESIGN.md` | **current authority** for the implementation: `scoping.py`, filters, migration tool, harness adapters, install, change map | with the spec, then per phase |
| `docs\design-and-specs\SPEC.md` | requirements, hard constraints, verified env facts (§5), acceptance gates (§7), decision log (§10) | §5 when you need endpoints/schemas; §7 at the end; an ADR only if tempted to deviate — then don't |
| `docs\design-and-specs\DESIGN.md` | architecture + detailed designs, contracts, schemas | **only the sections named for your current step** (map below) |
| `docs\design-and-specs\TEST-PLAN.md` | 197 TC-* cases + TDD workflow rules; new TC-UNI/TC-MIG/TC-HAR/TC-MCP cases live in the universal spec | §0 once (first session); then only the current step's category |

> **2026-12-13 — provenance-integrity release (next work).** The universal-memory
> code is complete, but testing found that a save can still land without
> provenance and that VS Code reopen was reported as a terminal command. The
> authoritative requirements and design for the fix are
> [PROVENANCE-INTEGRITY-SPEC.md](./PROVENANCE-INTEGRITY-SPEC.md) and
> [PROVENANCE-INTEGRITY-DESIGN.md](./PROVENANCE-INTEGRITY-DESIGN.md), with the
> [analysis response](./20261213-145958-response.md). Build order is Phase A
> (single surface, session-correlated `memory_add`, zero-latency archive/index,
> honest reopen), then Phase B (companion CRUD). Do not run any identity
> migration.
>
> **2026-12-12 — direction change (revision 3 after review).** Phase 0 is the
> **Copilot scope fix**: default `scope=global`, configured `user_id`, no payload
> rewrite, no `config.json` `user_id` rewrite. `repo`/`dir` remain opt-in and
> narrow by `project_id` only. Project/workspace is ranking + provenance.
> Identity unification to `default` is an optional Phase 2, not a prerequisite.
> Reopen evidence is Phase 1; `-UpgradeScope` is a Phase 5 installer convenience.
> Codex and Claude Code are later phases with actual-host tests.
> See [UNIVERSAL-MEMORY-SPEC.md](./UNIVERSAL-MEMORY-SPEC.md),
> [UNIVERSAL-MEMORY-DESIGN.md](./UNIVERSAL-MEMORY-DESIGN.md), the
> [reviews](./DESIGN-REVIEWS-2026-12-12.md), and the
> [review response](./UNIVERSAL-MEMORY-REVIEW-RESPONSE.md). This is a new user
> decision, not a re-open of the old interview.

If you find a genuine contradiction between docs and reality: append a dated note to the affected doc section and report it. Never rewrite the docs; never improvise a redesign.

## Golden rules (binding)

1. **TDD red→green, strictly** (TEST-PLAN §0): failing test first, minimal implementation second, commit per green. A step is done only when its TC-* category is green.
2. **Never modify tracked files in the upstream fork** `C:\git\github\mem0-oss` — reads, `git log`, and `git checkout` of existing commits are fine; no commits, no edits, ever. Upstream code enters our repo only via `scripts\sync_core.py` (DESIGN §4), which defaults to the fork. Do not use the old clone `C:\git\github\mem0`.
3. **No cloud, ever.** No non-loopback host in code or tests; `MEM0_TELEMETRY` forced off; TC-NET-* is a gate (static URL audit + network-block round-trip).
4. **Never pollute real data.** Integration tests use scratch scopes only (`user_id=smoke-test-<run>` or throwaway collection `mem0_test_<run>`), cleaned in teardown. The real configured identity (today's OS username; `default` only after the optional Phase 2) and the `mem0-local` MCP registration are read-only.
5. **Runtime** = `C:\git\ad-hoc\mem0-install\.venv\Scripts\python.exe` (Python 3.11, mem0ai 2.2.1, fastembed). Stack endpoints already running: Qdrant `127.0.0.1:6333`, LLM `127.0.0.1:3030/v1` (4-concurrent cap).
6. **Verify before you claim** — SPEC §9 items V1–V10. Record each result **once** in `PROGRESS.md`; never re-verify; never claim unverified behavior.
7. **Windows discipline.** PowerShell mangles multi-line and heavily-quoted one-liners — put anything non-trivial in a `.ps1`/`.py` file and run the file.
8. **Conventional commits** (`feat:`, `test:`, `fix:`), one logical change per commit.

## Context-management protocol (binding — this is how you survive 512K)

- **Session-start ritual:** read `docs\design-and-specs\KICKOFF.md` (this file) + `PROGRESS.md` (repo root). Then read *only* the DESIGN sections and TEST-PLAN category listed for the **current step** in the map below. Nothing else up front.
- **Update `PROGRESS.md` at every commit**: current step, per-step status, resolved V-items, next action, last commit hash, plus a ≤5-line session note. It is your only durable memory — future sessions start empty and resume from it.
- **Targeted reads:** use grep and line-range reads. Never read a file >300 lines end-to-end unless truly necessary; never paste large file contents into your replies — reference paths and line ranges instead.
- **Keep files small** (< ~400 lines each, split along DESIGN §2 module boundaries) so every future read stays cheap.
- **Test-output discipline:** run one category at a time as `pytest tests\<category> -q --tb=short -x` (fail-fast, short tracebacks); read failures only, not full suites.
- **Fixtures live in files** under `tests\fixtures\` — never inline big literals in prompts or test bodies.
- **The fork is rarely opened:** the vendored upstream files already live in our repo under `adapter\core\`, so `C:\git\github\mem0-oss` is only needed to inspect upstream behavior we did not vendor — targeted reads there too, and never paste its contents into replies.
- **Checkpoint rule:** when your context feels ~70% used: finish the current red→green, commit, update `PROGRESS.md`, and tell the user to start a fresh session. Partial work is fine — `PROGRESS.md` carries it forward.
- **Pace:** aim to complete one build step per session (steps 3, 5, and 11 may each take two).

## Build order & reading map (DESIGN §20)

> **2026-12-12 — current work.** The next development is the universal-memory
> release, whose build order is
> [UNIVERSAL-MEMORY-DESIGN.md](./UNIVERSAL-MEMORY-DESIGN.md) §12 (Phase 0
> Copilot scope fix; Phase 1 provenance/reopen + worker context; Phase 2
> optional identity migration; Phase 3 Claude Code; Phase 4 Codex; Phase 5
> capability matrix/docs). The table below is the completed historical build
> order and remains useful for context.

| Step | Build | Read (targeted) | Gate tests |
|---|---|---|---|
| 1 | repo skeleton + `mem0_adapter\config.py` | DESIGN §2, §3, §16 | TC-CFG |
| 2 | `scripts\sync_core.py` vendoring + patch + static audit | DESIGN §4, §5.1 | TC-VEN, TC-NET-01/02 |
| 3 | transcript parser + normalizer | DESIGN §7, §8 | TC-TRA, TC-PAR, TC-NRM |
| 4 | archive + provenance registry | DESIGN §10, §11 | TC-ARC, TC-PRV |
| 5 | local_swap + capture pipeline | DESIGN §5, §9 | TC-SWP, TC-CAP |
| 6 | dispatcher + hooks template | DESIGN §6 | TC-DIS |
| 7 | recall cold path + ranking + formatting | DESIGN §12.1, §5.5 | TC-REC |
| 8 | trigger phrases + conversation MCP + viewer | DESIGN §12.3, §14 | TC-OND, TC-MCP, TC-VIW |
| 9 | warm bridge | DESIGN §12.2 | TC-BRG |
| 10 | dedupe post-pass | DESIGN §13, §8.1 | TC-DDP |
| 11 | backfill driver (both parsers) | DESIGN §15, §7.2 | TC-BKF |
| 12 | `install.ps1` + `docs\design-and-specs\Installation.md` + `uninstall.ps1` + `run_conformance.py` | DESIGN §17, §18 | TC-INS |
| 13 | fault + perf + eval harness + mini-eval | DESIGN §18, §19; SPEC §7 | TC-FLT, TC-PER, TC-EVL |
| 14 | full backfill (33+144 sessions) + 50-question eval gate | SPEC §7; DESIGN §18 | TC-BKF, TC-EVL |

**Definition of done** — the three gates of SPEC §7, executed by `scripts\run_conformance.py`:
- **Stage 1 — smoke**: full smoke matrix, no-cloud audits, fault drills, latency budgets, install verification — machine-readable report, exit code 0.
- **Stage 2 — mini-eval**: 10–20 questions over the 33-session corpus, Recall@5 recorded (≥ 70% tuning bar).
- **Stage 3 — full eval**: 177 backfilled sessions, 50 questions, Recall@5 ≥ 85%, session-ID accuracy ≥ 95%, model-comparison matrix, duplicate rate in every `dedupe` mode.

## Reporting

After each build step report briefly: tests written / passing, files created, commit hash, V-items resolved or newly discovered. Summaries, not file dumps.

## Start

`PROGRESS.md` at the repo root names the current step and next action. Begin there.
