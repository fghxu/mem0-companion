"""Hook dispatcher (DESIGN §6).

Thin entry point the harness invokes per hook event. It reuses the vendored
orchestration primitives (``hook_runner`` + ``memory_core``) but owns the parts the
Copilot adapter changes:

* harness-dialect sniffing (§6.3) and redacted payload logging (§6.3),
* the recall output contract (§6.2): top-level ``{"additionalContext": ...}`` with a
  short session id on every line and a ``copilot --resume <full-id>`` footer,
* on-demand trigger-phrase routing (§12.3) layered after the first-prompt check.

Every path is exception-contained: any failure is logged and the process exits 0 so a
hook can never break the agent (DESIGN §19).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any, Callable

# Bootstrap sys.path so this file works both as a script (harness invokes
# `python dispatcher.py <action>`) and under pytest. adapter/ -> mem0_adapter;
# adapter/core -> the vendored flat-import modules.
_HERE = Path(__file__).resolve().parent
for _p in (_HERE.parent, _HERE.parent / "core"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from mem0_adapter import platforms

platforms.disable_mem0_telemetry()

# Vendored core (flat imports: adapter/core on sys.path). Importing these pulls NO
# fastembed/mem0 — the heavy client is reached only through the injected search seam.
import hook_runner
import memory_core
from memory_core import bounded

from mem0_adapter import autoschedule
from mem0_adapter import handoff
from mem0_adapter import recall as _recall
from mem0_adapter import trigger
from mem0_adapter.config import load_config_safe
from mem0_adapter.payload import canonicalize

# The §6.2 output contract lives in recall.format_recall (single source of truth).
RECALL_HEADING = _recall.RECALL_HEADING
RESUME_FOOTER = _recall.RESUME_FOOTER

ACTIONS = ("session-start", "user-prompt", "post-tool-use", "subagent-start",
           "subagent-stop", "stop", "flush", "session-end", "notify")


# ----------------------------------------------------------------- dialect sniffing


def sniff_dialect(payload: dict) -> str:
    """Return "copilot" or "local" (DESIGN §6.3, fixed by FIX-DESIGN 2026-12-11 F1).

    Local-harness payloads carry PascalCase event names (``"Stop"``) or a raw
    ``tool_use_id`` with no Copilot ``sessionId``. ``stop_hook_active`` is NOT a
    local marker: VS Code Copilot sends ``stop_hook_active: false`` too (RC-10), and
    a camelCase ``sessionId`` wins over ``tool_use_id`` because Copilot's
    ``toolUseId`` canonicalizes to it. Call with the *canonicalized* payload.
    """
    event = str(payload.get("hook_event_name") or "")
    if event and event[0].isupper():
        return "local"
    if "tool_use_id" in payload and "sessionId" not in payload:
        return "local"
    return "copilot"


# ----------------------------------------------------------------- payload logging


DEFAULT_HOOK_LOG_MAX_CHARS = 2000


def _console_diagnostics() -> dict[str, int]:
    """``console_hwnd`` + ``ppid`` for every hook record (FIX handoff #2 §7).

    Computed at entry, before any work, with no subprocess: when a console window
    appears, these two numbers say whose it is instead of leaving it to guesswork.
    ``console_hwnd != 0`` means the console was INHERITED from the launcher (a
    harness shell, a task, a terminal) and no Python-side change can remove that
    window; ``console_hwnd == 0`` with an unflagged spawn means it is ours.
    """
    hwnd = 0
    if os.name == "nt":
        try:
            import ctypes

            hwnd = int(ctypes.windll.kernel32.GetConsoleWindow() or 0)
        except Exception:  # never let a diagnostic break a hook (DESIGN §19)
            hwnd = -1
    try:
        ppid = int(os.getppid())
    except Exception:  # pragma: no cover - getppid exists everywhere
        ppid = -1
    return {"console_hwnd": hwnd, "ppid": ppid}


def log_payload(cfg, action: str, payload: dict) -> None:
    """Append a redacted, bounded one-line record to ``<data>\\logs\\hooks.jsonl`` (§6.3).

    Redaction runs on the *serialised* payload so secrets nested in objects are caught,
    and it runs **before** truncation so a secret straddling the cut cannot survive as a
    remnant (TC-SEC-01/02). The original size stays in ``payload_chars`` so an operator
    can tell a short payload from a clipped one.
    """
    try:
        log_dir = Path(cfg.data_dir) / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        cap = int(getattr(cfg, "hook_log_max_chars", DEFAULT_HOOK_LOG_MAX_CHARS)
                  or DEFAULT_HOOK_LOG_MAX_CHARS)
        redacted = memory_core.redact(json.dumps(payload, ensure_ascii=False, default=str))
        record: dict[str, Any] = {"action": action, "payload_chars": len(redacted)}
        record.update(_console_diagnostics())
        if len(redacted) > cap:
            record["payload"] = redacted[:cap]
            record["truncated"] = True
        else:
            record["payload"] = redacted
        with (log_dir / "hooks.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    except (OSError, TypeError, ValueError):
        pass


def _log_failure(cfg, exc: Exception) -> None:
    try:
        (Path(cfg.data_dir) / "plugin-errors.log").parent.mkdir(parents=True, exist_ok=True)
        with (Path(cfg.data_dir) / "plugin-errors.log").open("a", encoding="utf-8") as fh:
            fh.write(f"{type(exc).__name__}: {exc}\n")
    except OSError:
        pass


# ----------------------------------------------------------------- recall formatting


def format_recall(memories: list[dict], cfg) -> str:
    """§6.2 contract text (delegates to recall.format_recall — single source of truth)."""
    return _recall.format_recall(memories, cfg)


def recall_output(memories: list[dict], cfg, *, dialect: str = "copilot") -> dict | None:
    """Emit the recall payload in the harness's expected injection form (§6.2, §6.3).

    Copilot harness: top-level ``{"additionalContext": ...}``. Local harness: the
    Claude-plugin ``hookSpecificOutput`` envelope (VERIFY V2/V9). No results -> None.
    """
    ctx = _recall.format_recall(memories, cfg)
    if not ctx:
        return None
    if dialect == "local":
        return {"hookSpecificOutput": {
            "hookEventName": "UserPromptSubmit", "additionalContext": ctx}}
    return {"additionalContext": ctx}


# ----------------------------------------------------------------- search seam


def _default_search(store, repo, session_id, query, *, cfg):
    from mem0_adapter import local_swap

    return local_swap.local_search_memories(
        store, repo, session_id, query, cfg=cfg, top_k=cfg.top_k, operation="recall",
    )


def _emit(text: str, dialect: str) -> dict | None:
    if not text:
        return None
    if dialect == "local":
        return {"hookSpecificOutput": {
            "hookEventName": "UserPromptSubmit", "additionalContext": text,
        }}
    return {"additionalContext": text}


def _auto_search(store, repo, session_id, query, *, cfg):
    from mem0_adapter import local_swap

    rms = cfg.recall_mid_session
    return local_swap.local_search_memories(
        store, repo, session_id, query, cfg=cfg, top_k=int(rms.get("top_k", 3)),
        operation="auto-recall", retrieval="bridge_only",
        bridge_timeout=int(rms.get("bridge_timeout_ms", 120)) / 1000.0,
        min_semantic=float(rms.get("min_dense_cosine", 0.78)),
    )


def _auto_recall_budget_ok(store, session_id, cfg) -> bool:
    key = f"mem0.auto_recall:{session_id}"
    try:
        return int(store.setting(key) or 0) < int(cfg.recall_mid_session.get("max_injections_per_session", 8))
    except (TypeError, ValueError):
        return True


def _auto_recall_budget_consume(store, session_id) -> None:
    key = f"mem0.auto_recall:{session_id}"
    try:
        count = int(store.setting(key) or 0) + 1
    except (TypeError, ValueError):
        count = 1
    store.set_setting(key, str(count))


def _handle_user_prompt(store, payload, cfg, search_fn, *, dialect: str = "copilot") -> dict | None:
    from mem0_adapter import orientation

    repo, session_id, prompt, is_first = memory_core.record_user_prompt(store, payload)
    blocks: list[str] = []
    index = None
    dream_cfg = getattr(cfg, "dream", None) or {}
    rms = getattr(cfg, "recall_mid_session", None) or {}
    compact = False
    want = bool(is_first and dream_cfg.get("orientation_enabled", True))
    if not is_first and rms.get("reinject_orientation_after_compact", True):
        if orientation.pop_post_compact_flag(store, session_id):
            want, compact = True, True
    if want:
        index = orientation.load_index(cfg)
        lines = orientation.build_block(cfg, index, compact=compact)
        if lines:
            orientation.register_lines(store, session_id, repo.identity, lines[1:])
            blocks.append("\n".join(lines))
    memories: list[dict] = []
    budget = None
    if trigger.should_search(prompt, is_first=is_first, cfg=cfg):
        result = search_fn(store, repo, session_id, bounded(prompt, 6000), cfg=cfg)
        memories = getattr(result, "memories", None) or []
    elif not is_first:
        if index is None and len(prompt.strip()) < int(rms.get("min_prompt_chars", 25)):
            index = orientation.load_index(cfg)
        if (
            trigger.should_auto_recall(
                prompt, cfg=cfg, topic_keywords=orientation.topic_keywords(index)
            )
            and _auto_recall_budget_ok(store, session_id, cfg)
        ):
            result = _auto_search(store, repo, session_id, bounded(prompt, 6000), cfg=cfg)
            memories = getattr(result, "memories", None) or []
            budget = int(rms.get("max_chars", 1800))
        if memories:
            _auto_recall_budget_consume(store, session_id)
    if memories:
        memories = [
            {**m, "memory": memory_core.redact(m.get("memory") or m.get("text") or "")}
            for m in memories
        ]
        blocks.append(_recall.format_recall(memories, cfg, budget=budget))
    if not any(blocks):
        return None
    return _emit("\n\n".join(block for block in blocks if block), dialect)


# ----------------------------------------------------------------- archive sync


def _sync_archive_guarded(cfg, store, payload: dict, repo, session_id: str) -> None:
    """Copy transcript bytes + re-index, swallowing every failure (PI-3.8).

    A hook must still exit 0 when the archive sync fails; the flush worker will
    retry the same append later because the archive cursor never moved.
    """
    if session_id == "unknown-session":
        return
    try:
        from mem0_adapter import archive_sync

        archive_sync.sync_archive_and_index(
            cfg, session_id=session_id, hook_input=payload,
            store=store, repo=repo,
        )
    except Exception as exc:  # noqa: BLE001 - containment, never break the agent
        _log_failure(cfg, exc)


# ----------------------------------------------------------------- routing


def run(action: str, payload: dict, *, cfg, store=None,
        search_fn: Callable | None = None, reason: str = "manual") -> dict | None:
    """Route one hook event. Returns the output dict to print, or None (silent)."""
    # Canonicalize ONCE at the boundary (FIX-DESIGN F1): camelCase Copilot keys gain
    # snake_case aliases before logging, evidence, scheduling or handoff. Original
    # keys stay in the payload, so logs/hooks.jsonl keeps the delivered shape and the
    # legacy snake_case dialect is untouched.
    payload = canonicalize(payload)
    if not payload:
        # Empty stdin / invalid JSON / non-dict payload (S113): record the failure,
        # touch no evidence, produce no stdout. A hook still exits 0 (§19).
        _log_failure(cfg, ValueError("empty or non-dict hook payload"))
        return None
    search_fn = search_fn or _default_search
    owns_store = store is None
    try:
        if store is None:
            # S211: an unusable data dir must be contained like every other failure.
            store = memory_core.EvidenceStore(Path(cfg.data_dir) / "evidence.sqlite3")
        log_payload(cfg, action, payload)
        session_id = str(payload.get("session_id") or "unknown-session")
        dialect = sniff_dialect(payload)

        if action == "session-start":
            handoff.reconcile(store)  # F3 stale reaper (S308)
            hook_runner.recover_pending_handoffs()
            memory_core.record_session_start(store, payload)
            if str(payload.get("source") or "") == "compact":
                from mem0_adapter import orientation

                orientation.set_post_compact_flag(store, session_id)
            return None

        if action == "user-prompt":
            return _handle_user_prompt(store, payload, cfg, search_fn, dialect=dialect)

        if action == "post-tool-use":
            # F4 (RC-4): full-coverage evidence. record_tool stores a bounded
            # tool_result (or tool_failure when the payload carries an error).
            memory_core.record_tool(store, payload, failed=bool(payload.get("error")))
            return None

        if action == "subagent-start":
            # No stdout: the Copilot subagent-context hook contract is unproven
            # (FIX-DESIGN F4), so the injected context is recorded, never emitted.
            memory_core.record_subagent_start(store, payload)
            return None

        if action == "subagent-stop":
            memory_core.record_subagent_stop(store, payload)
            return None

        if action == "stop":
            repo, sid = hook_runner.default_record_stop(store, payload)
            # NEW-4: build the capture context once; the archive pass and both
            # handoff paths (periodic/idle) must see the same harness context.
            ctx = build_capture_context(cfg, payload, repo)
            payload.setdefault("_capture_context", ctx)
            # PI-3.1: the archive/index pass runs before scheduling and before any
            # LLM work, so the source is searchable the moment the turn ends.
            _sync_archive_guarded(cfg, store, payload, repo, sid)
            # F5: adapter scheduling — provider validity, not the legacy cloud
            # api_key(); same ordering and kill switch as the vendored core.
            autoschedule.schedule_after_stop(cfg, store, payload, repo, sid,
                                             capture_context=ctx)
            return None

        if action in ("flush", "session-end"):
            # F3: enqueue-only. The dispatcher never prepares a packet — the
            # detached worker is the single writer of the flushes table (S304),
            # which removes the "prepared forever" wedge (RC-3).
            # F4: session-end is the same path with a fixed reason; the flush
            # branch below records the stop first (S403).
            if action == "session-end":
                reason = "session-end"
            if session_id == "unknown-session":
                # S322: a flush without a session id can never succeed; log a
                # terminal line instead of handing off a doomed worker.
                _log_failure(cfg, RuntimeError(f"flush without session id ({reason})"))
                return None
            if reason == "pre-compact":
                from mem0_adapter import orientation

                orientation.set_post_compact_flag(store, session_id)
            if reason == "session-end":
                hook_runner.default_record_stop(store, payload)
            repo = store.repo_for_session(session_id, payload.get("cwd"))
            if reason == "session-end":
                # PI-3.1: the last chance to archive a session whose idle timer
                # never fired. Runs before the unflushed-events short-circuit,
                # which is about evidence, not transcript bytes.
                _sync_archive_guarded(cfg, store, payload, repo, session_id)
            handoff.reconcile(store)
            if not store.has_unflushed_events(repo.identity, session_id):
                return None
            handoff.enqueue(payload, reason, repo, session_id,
                            capture_context=build_capture_context(cfg, payload, repo))
            return None

        if action == "notify":
            # Codex `notify` (DESIGN §8.2, V-02): the payload carries only the
            # turn's two messages, so capture is message-only. Record both as
            # evidence (the worker's prepare_flush needs unflushed events), then
            # hand off — the hook process never captures inline.
            user_prompt = str(payload.get("user_prompt") or "").strip()
            assistant = str(payload.get("last_assistant_message") or "").strip()
            if not user_prompt and not assistant:
                return None
            if session_id == "unknown-session":
                _log_failure(cfg, RuntimeError("notify without session id"))
                return None
            if user_prompt:
                memory_core.record_user_prompt(
                    store, {**payload, "prompt": payload.get("user_prompt", "")})
            hook_runner.default_record_stop(store, payload)
            repo = store.repo_for_session(session_id, payload.get("cwd"))
            handoff.reconcile(store)
            if not store.has_unflushed_events(repo.identity, session_id):
                return None
            ctx = build_capture_context(cfg, payload, repo)
            ctx["parser"] = "codex-jsonl"
            ctx["provenance_quality"] = "message-only"
            handoff.enqueue(payload, "notify", repo, session_id, capture_context=ctx)
            return None

        return None
    except Exception as exc:  # exception containment: never break the agent (§19)
        _log_failure(cfg, exc)
        return None
    finally:
        if owns_store and store is not None:
            store.close()


# ----------------------------------------------------------------- CLI entry


def read_payload() -> dict:
    """Read the hook payload from stdin, tolerating a ``None``/empty stream (§6.4).

    Under ``pythonw.exe`` a parent that supplies no handles leaves ``sys.stdin`` as
    ``None``; an empty payload is routed as ``unknown`` and still exits 0.
    """
    try:
        raw = sys.stdin.read() if sys.stdin is not None else ""
    except (OSError, ValueError):
        raw = ""
    if not raw:
        return {}
    try:
        payload = json.loads(raw)
    except (json.JSONDecodeError, ValueError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _parse_args(argv: list[str] | None):
    """Parse argv without ever exiting the process.

    A hook must never exit non-zero (DESIGN §19), so an unknown or missing action is
    reported as ``unknown`` instead of argparse's usual ``SystemExit(2)``.
    """
    parser = argparse.ArgumentParser(prog="dispatcher", exit_on_error=False)
    parser.add_argument("action", nargs="?", default="unknown")
    parser.add_argument("--reason", default="manual")
    parser.add_argument("--harness", default="")
    # DESIGN §10.2: per-harness installs keep separate data dirs; the rendered
    # hook command carries the path. Same env contract as the vendored core.
    parser.add_argument("--plugin-data-dir", default="")
    try:
        return parser.parse_args(argv)
    except (argparse.ArgumentError, SystemExit):
        return argparse.Namespace(action="unknown", reason="manual", harness="",
                                  plugin_data_dir="")


def _align_core_data_dir(cfg, harness: str = "") -> None:
    """F2 (RC-2): one data directory end to end, hook process and worker alike.

    Export ``MEM0_CODE_DATA_DIR`` from the *loaded* config before any vendored-core
    path is resolved, and pass ``data_dir_name`` explicitly so ``--harness copilot``
    can never derive a ``copilot-plugin`` directory (S213: the harness name is
    identity/telemetry only; the dir name always comes from the config).
    ``hook_runner._launch_handoff`` copies the env into the detached worker, so
    evidence, pending, flush-worker.log, provenance and archive all live under
    ``cfg.data_dir``. A mismatch between the config dir and the core dir is now a
    bug, not an expected state: log it once (S211-style divergence diagnostic).
    """
    os.environ["MEM0_CODE_DATA_DIR"] = str(cfg.data_dir)
    memory_core.configure_harness(
        harness or memory_core.harness_config()["name"] or "vscode-copilot",
        data_dir_name=Path(cfg.data_dir).name,
    )
    try:
        if Path(memory_core.data_dir()).resolve() != Path(cfg.data_dir).resolve():
            _log_failure(cfg, RuntimeError(
                f"data-dir divergence: config {cfg.data_dir} vs core "
                f"{memory_core.data_dir()} (FIX-DESIGN F2: this is a bug)"))
    except (OSError, ValueError):
        pass


def build_capture_context(cfg, payload: dict, repo=None) -> dict:
    """DESIGN §8: what the detached worker needs to capture with the right harness.

    The worker reloads config independently, so the profile, parser, transcript
    and repo snapshot are persisted in the handoff instead of being re-derived.
    """
    from mem0_adapter import harnesses

    profile = harnesses.get(getattr(cfg, "harness", ""))
    # Identity comes from cfg (main() aligned it to the profile; a config-set
    # source_agent wins — S714). The profile only supplies parser/format defaults.
    ctx: dict = {
        "harness": profile.name,
        "source_agent": getattr(cfg, "source_agent", "") or profile.source_agent,
        "host": getattr(cfg, "host", "") or profile.host,
        "parser": profile.parser,
        "transcript_format": profile.transcript_format,
        "provenance_quality": "full",
    }
    transcript = str(payload.get("transcript_path") or "")
    if transcript:
        ctx["transcript_path"] = transcript
    if repo is not None:
        ctx["repo_snapshot"] = {
            "identity": getattr(repo, "identity", "") or "",
            "root": getattr(repo, "root", "") or "",
            "project_id": getattr(repo, "project_id", "") or "",
            "app_id": getattr(repo, "app_id", "") or "",
            "directory": getattr(repo, "directory", "") or "",
        }
    return ctx


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(sys.argv[1:] if argv is None else argv)

    # Must precede the config load: the env override moves where config.json is
    # read from and where all runtime data lives (config.py precedence).
    if getattr(args, "plugin_data_dir", ""):
        os.environ["MEM0_CODE_DATA_DIR"] = args.plugin_data_dir

    cfg = load_config_safe()
    # DESIGN §8: the harness profile governs source_agent/host/parser only. It
    # must never change user_id. --harness stays free-form (S213/S214: unknown
    # names fall back to the vscode profile, never to a derived data dir).
    from mem0_adapter import harnesses

    profile = harnesses.detect({}, os.environ, args.harness)
    cfg.harness = profile.name
    # A config-set source_agent wins over the profile default (S714); the profile
    # only fills it in when the operator left it unset. host follows the same rule.
    from mem0_adapter.config import DEFAULTS as _CFG_DEFAULTS

    raw = getattr(cfg, "_raw", {}) or {}
    # "Configured" means the operator's value differs from the shipped default
    # (the merged raw always carries a value, so presence alone is not enough).
    configured_agent = str(raw.get("source_agent") or "") != str(_CFG_DEFAULTS["source_agent"])
    configured_host = bool(str(raw.get("host") or "").strip())
    if not configured_agent:
        cfg.source_agent = profile.source_agent
    if not (configured_agent or configured_host):
        cfg.host = profile.host
    _align_core_data_dir(cfg, profile.name)

    # pythonw gives us no console: diagnostics stay in files, and we record once that the
    # harness output was dropped on purpose (capture still runs).
    if sys.stdout is None:
        _log_failure(cfg, RuntimeError("no-stdout: hook output dropped (running under pythonw)"))

    if args.action not in ACTIONS:
        _log_failure(cfg, ValueError(f"unknown dispatcher action {args.action!r}"))
        return 0

    payload = read_payload()
    out = run(args.action, payload, cfg=cfg, reason=args.reason)
    if out and sys.stdout is not None:
        print(json.dumps(out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
