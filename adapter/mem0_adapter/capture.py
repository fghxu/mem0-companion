"""Capture worker pipeline (DESIGN §9).

``capture_session`` is the single extraction path shared by live flush (via
``local_swap.local_flush_session``) and backfill. It is the *only* place that calls
``memory().add()``. Provenance is recorded in the registry (ADR-002); the transcript
cursor (not the EvidenceStore hook-event stream) gates what is extracted, so retries
and replays never duplicate.

The mem0 client is reached through ``local_swap.memory()`` (lazy singleton) so this
module never imports the networked vendored core at import time.
"""
from __future__ import annotations

import hashlib
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from mem0_adapter import CAPTURE_VERSION
from mem0_adapter import archive as archive_mod
from mem0_adapter import platforms

platforms.disable_mem0_telemetry()

from mem0_adapter import llm_provider
from mem0_adapter import normalizer
from mem0_adapter import tags as tags_mod
from mem0_adapter import transcript as transcript_mod
from mem0_adapter.parsers import get_parser, resolve_parser
from mem0_adapter.transcript import TranscriptRef

DEFAULT_PARSER = "copilot-events"

# mem0 promotes these out of the payload into top-level entity fields (TC-SEC-03). A
# copy inside ``metadata`` is therefore a *second* identity for the same memory, which
# makes search filters ambiguous. Identity travels only as an add() kwarg.
IDENTITY_KEYS = ("user_id", "agent_id", "run_id", "actor_id")


def strip_identity_keys(metadata: dict) -> dict:
    """Return ``metadata`` without mem0's promoted identity keys."""
    return {k: v for k, v in metadata.items() if k not in IDENTITY_KEYS}

# DESIGN §5.8 — merged extraction instructions with the echo rule.
# RF-4 adds the verbatim-preservation and negative-claim rules.
INSTRUCTIONS = (
    "You maintain durable memories for a single developer's coding sessions. "
    "Extract stable facts: decisions, constraints, project conventions, environment "
    "setup, and outcomes. Record them concisely and self-contained.\n\n"
    "Echo rule: some messages may restate facts that were injected as recalled context "
    "(marked with a \"Mem0 recalled memories\" header or [mem0-recall] tags). Do NOT "
    "extract those restatements as new memories. Only extract new information "
    "established in this conversation.\n\n"
    "Preserve shell commands, PowerShell pipelines, Chef recipes, registry paths, file "
    "paths, config keys, and CLI flags verbatim inside backticks — never paraphrase a "
    "concrete command into prose.\n\n"
    "NEVER extract negative or meta-absence statements claiming that the assistant or "
    "user has no memory, found no stored procedure, lacks tool or file access, or could "
    "not verify information."
)

# RF-3 — extraction instructions for explicit `memory_add` notes (infer=True path).
MEMORY_ADD_INSTRUCTIONS = """Extract durable technical knowledge from the user's note.
1. Keep cohesive multi-step procedures, runbooks, and command+verification pairs together in a single memory rather than splitting them into disconnected fragments.
2. Preserve EVERY shell command, PowerShell pipeline, Chef recipe, registry path, file path, URL, CLI flag, config key, and version string VERBATIM inside backticks. Never paraphrase a command into prose.
3. Never invent facts not present in the note.
"""

# HP-4 — Claude-mem observer plugin sessions and spawned subagent transcripts carry
# no first-party user work; capturing them pollutes recall (TDD §0 item 7).
_OBSERVER_MARKERS = ("claude-mem-observer-sessions",)
_SUBAGENT_COMPONENTS = ("subagents",)


def _is_observer_path(value: object) -> bool:
    s = str(value or "").lower().replace("\\", "/")
    if not s:
        return False
    if any(marker in s for marker in _OBSERVER_MARKERS):
        return True
    parts = s.split("/")
    return any(part in _SUBAGENT_COMPONENTS for part in parts)


def _hook_input_is_observer(hook_input: dict | None) -> bool:
    payload = hook_input or {}
    for key in ("transcript_path", "transcriptPath", "cwd"):
        if _is_observer_path(payload.get(key)):
            return True
    return False


def _log(msg: str) -> None:
    # Never write to a possibly-None stream (pythonw, DESIGN §6.4). print(file=None)
    # would silently target stdout, which must carry only the recall JSON object.
    platforms.log_stderr(f"[mem0-adapter] capture: {msg}")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _dream_after_capture(cfg, n_active: int) -> None:
    """Best effort: count active adds, then evaluate the volume trigger."""
    dream = getattr(cfg, "dream", {}) or {}
    if not dream.get("enabled") or not dream.get("idle_trigger_enabled"):
        return
    try:
        from mem0_adapter import ledger
        from mem0_adapter.dream import runctl

        led = ledger.open_ledger(cfg)
        try:
            if n_active > 0:
                led.increment_adds(cfg.user_id, n_active)
            counter = led.con.execute(
                "SELECT adds_since_last_run FROM dream_counters WHERE user_id=?",
                (cfg.user_id,),
            ).fetchone()
            checkpoint = led.con.execute(
                "SELECT last_completed_at FROM dream_checkpoints WHERE user_id=?",
                (cfg.user_id,),
            ).fetchone()
            adds = int(counter[0]) if counter else 0
            runctl.maybe_spawn_idle_run(
                cfg, adds=adds,
                last_completed_at=checkpoint[0] if checkpoint else None,
            )
        finally:
            led.close()
    except Exception as exc:
        _log(f"idle Dream trigger failed: {exc}")


def _alias_barrier_path(cfg) -> Path:
    return Path(cfg.shared_dir) / "locks" / "alias-swap.barrier"


def _alias_marker(cfg, session_id: str) -> Path:
    pending = Path(cfg.data_dir) / "pending"
    pending.mkdir(parents=True, exist_ok=True)
    return pending / f"alias-{session_id}.running"


class _AliasInsertMarker:
    """Path-compatible marker that owns the capture/alias critical section."""

    def __init__(self, path: Path, lock):
        self.path = path
        self.lock = lock
        self._released = False

    def __getattr__(self, name):
        return getattr(self.path, name)

    def __fspath__(self):
        return str(self.path)

    def __str__(self):
        return str(self.path)

    def __eq__(self, other):
        return self.path == other or str(self) == str(other)

    def release(self) -> None:
        if self._released:
            return
        self._released = True
        try:
            self.path.unlink(missing_ok=True)
        finally:
            self.lock.__exit__(None, None, None)


def _wait_for_alias_barrier(cfg, session_id: str) -> dict | None:
    """Wait for an alias swap without marking a not-yet-started insert."""
    del session_id
    barrier = _alias_barrier_path(cfg)
    if not barrier.exists():
        return None
    deadline = time.monotonic() + 60
    while barrier.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    if barrier.exists():
        return {"status": "error", "reason": "alias-swap-timeout", "retryable": True}
    return None


def _begin_alias_insert(cfg, session_id: str):
    """Atomically check the barrier and mark an insert before ``mem.add``.

    The returned marker owns an alias-insert lock until ``_unmark_alias_insert``.
    This closes the interval between checking the barrier and starting the add.
    """
    from mem0_adapter import locks

    marker = _alias_marker(cfg, session_id)
    barrier = _alias_barrier_path(cfg)
    while True:
        try:
            lock = locks.alias_insert_lock(cfg)
            lock.__enter__()
        except locks.LockTimeout:
            return None, {"status": "error", "reason": "write-lock-timeout", "retryable": True}
        try:
            if barrier.exists():
                lock.__exit__(None, None, None)
                result = _wait_for_alias_barrier(cfg, session_id)
                if result:
                    return None, result
                continue
            marker.write_text(_now_iso(), encoding="utf-8")
        except Exception:
            lock.__exit__(*__import__("sys").exc_info())
            raise
        return _AliasInsertMarker(marker, lock), None


def _mark_alias_insert(cfg, session_id: str):
    """Compatibility wrapper for callers that only need the marker."""
    marker, error = _begin_alias_insert(cfg, session_id)
    if error:
        return None
    return marker


def _unmark_alias_insert(marker) -> None:
    if marker is None:
        return
    release = getattr(marker, "release", None)
    if release is not None:
        release()
        return
    marker.unlink(missing_ok=True)


TITLE_MAX_CHARS = 80


def derive_title(parsed, hook_input: dict | None = None,
                 fallback: str | None = None) -> str | None:
    """Session title: first non-empty user message, whitespace-collapsed, 80 chars.

    Falls back to the hook payload's ``initial_prompt``, then the caller's fallback
    (the session id). Never raises (F7, S701-S703/S715/S716).
    """
    for rec in getattr(parsed, "records", None) or []:
        if getattr(rec, "kind", None) != "user":
            continue
        text = str(((rec.data or {}).get("content")) or "").strip()
        if text:
            return re.sub(r"\s+", " ", text)[:TITLE_MAX_CHARS]
    for cand in ((hook_input or {}).get("initial_prompt"),
                 (hook_input or {}).get("initial_prompt_text"),
                 fallback):
        text = str(cand or "").strip()
        if text:
            return re.sub(r"\s+", " ", text)[:TITLE_MAX_CHARS]
    return None


def live_source_agent(cfg) -> str:
    """Configured harness identity for live capture (F7, S714)."""
    return str(getattr(cfg, "source_agent", "") or "").strip() or "vscode-copilot"


def resolve_host(cfg, parsed) -> str:
    """Host recorded for a captured session.

    A parser that can sniff the host (e.g. codex) wins, but ``"unknown"`` is a
    placeholder meaning "the parser could not tell", not a fact — so it must not
    shadow the real host from config. Falling back to ``cfg.host`` keeps reopen
    able to offer a verified resume command for freshly captured sessions.
    """
    parsed_host = str(getattr(parsed, "host", "") or "").strip()
    if parsed_host and parsed_host != "unknown":
        return parsed_host
    return str(getattr(cfg, "host", "") or "").strip() or "unknown"


# ----------------------------------------------------------------- transcript location


def resolve_transcript(cfg, session_id: str, hook_input: dict | None,
                       row: dict | None) -> TranscriptRef | None:
    """Locate the live transcript for a session (DESIGN §7.1, R-TRA-01).

    A path already recorded in the registry wins first — it is the location a previous
    pass verified and the parser was chosen for — and then the R-TRA-01 order runs.
    The returned ``kind`` is persisted alongside the path (R-TRA-02).
    """
    if row and row.get("transcript_path"):
        recorded = Path(row["transcript_path"])
        if recorded.is_file():
            kind = row.get("transcript_kind") or "session-state"
            return TranscriptRef(path=recorded, kind=kind, session_id=session_id)
    return transcript_mod.resolve(
        session_id,
        hook_input,
        transcript_search_roots=getattr(cfg, "transcript_search_roots", None),
    )


# ----------------------------------------------------------------- metadata (§11.2)


def build_metadata(cfg, repo, row: dict, parsed, event_range: tuple[int, int]) -> dict[str, Any]:
    start = (
        getattr(parsed, "session_start", None)
        or row.get("session_start")
        or datetime.now(timezone.utc).isoformat(timespec="seconds")
    )
    md: dict[str, Any] = {
        "source_agent": row.get("source_agent") or live_source_agent(cfg),
        "host": resolve_host(cfg, parsed),
        "session_id": row["session_id"],
        "workspace_path": parsed.workspace_path,
        "project_id": getattr(repo, "project_id", None) if repo else None,
        "repo_root": getattr(repo, "root", None) if repo else None,
        "git_remote": getattr(repo, "identity", None) if repo else None,
        "branch": getattr(repo, "branch", None) if repo else None,
        "git_sha": getattr(repo, "head_sha", None) if repo else None,
        "session_start": start,
        "first_seen_at": start,
        "last_seen_at": start,
        "encounter_count": 1,
        "origin": row["origin"],
        "machine": cfg.machine_id,
        "capture_version": CAPTURE_VERSION,
        "parser_version": row["parser_version"],
        "event_range": [int(event_range[0]), int(event_range[1])],
        "dirs": _directory_chain(getattr(repo, "directory", "") if repo else ""),
        "provenance_quality": getattr(parsed, "provenance_quality", None) or "full",
    }
    # The registry row legitimately carries identity columns; they must not ride along
    # into metadata (TC-SEC-03), so the strip lives here rather than at each call site.
    return strip_identity_keys(md)


def _injected_lines(store, repo, session_id: str) -> list[str]:
    """Text the recall pass already put into this conversation (DESIGN §8).

    Best-effort: no store, no repo or an evidence-store failure simply means nothing is
    stripped — capture must never fail because the guard could not be consulted.
    """
    if store is None or repo is None or not session_id:
        return []
    try:
        identity = getattr(repo, "identity", None) or str(repo)
        return [
            str(m.get("memory"))
            for m in store.injected_memories(session_id, identity)
            if m.get("memory")
        ]
    except Exception as exc:  # the guard is optional; capture is not
        _log(f"injected-span lookup failed for {session_id}: {exc}")
        return []


def _directory_chain(directory: str) -> list[str]:
    parts = [p for p in (directory or "").replace("\\", "/").split("/") if p]
    return ["/".join(parts[: i + 1]) for i in range(len(parts))]


def _provider_detail(cfg, reason: str, exc: BaseException) -> str:
    """Log line for a provider failure; a missing SDK carries its pip command (R-LLM-05)."""
    detail = str(exc)
    if reason == "llm-provider-missing":
        try:
            provider = llm_provider.select_provider(cfg)
        except Exception:  # noqa: BLE001 - the log line must not fail the capture
            provider = ""
        install = llm_provider.MISSING_DEPS.get(provider, "")
        if install and install not in detail:
            detail = f"{detail} install it with: {install}"
    return detail


# ----------------------------------------------------------------- main pipeline


def capture_session(
    session_id: str,
    *,
    reason: str,
    cfg,
    repo=None,
    store=None,
    hook_input: dict | None = None,
) -> dict[str, Any]:
    """Run one incremental capture pass. Returns a status dict (DESIGN §9)."""
    from mem0_adapter import local_swap  # lazy: avoid import cycle

    started = time.perf_counter()
    # HP-4 (TDD §0 item 7): reject observer/subagent transcripts before opening or
    # upserting any Registry row.
    if _hook_input_is_observer(hook_input):
        return {"status": "skipped-observer"}
    registry = None
    try:
        from mem0_adapter.provenance import open_registry

        registry = open_registry(cfg)
        row = registry.get_session(cfg.machine_id, session_id)
        ctx = (hook_input or {}).get("_capture_context") or {}
        parser_name = (
            ctx.get("parser") or (row or {}).get("parser") or DEFAULT_PARSER
        )
        origin = (row or {}).get("origin") or "live"
        parser = resolve_parser(parser_name, origin)
        cursor = int((row or {}).get("cursor") or 0)
        span_start = cursor

        ref = resolve_transcript(cfg, session_id, hook_input, row)
        if ref is None and parser_name == "codex-jsonl":
            # Codex message-only fallback (DESIGN §8.2): no transcript file,
            # archive messages.jsonl instead of claiming a full transcript.
            from mem0_adapter.parsers import codex as codex_parser

            parsed = codex_parser.parse_message_only(hook_input or {})
            if parsed.records:
                return _capture_message_only(
                    cfg, registry, row, session_id, reason, repo, store, parsed
                )
        if ref is None:
            # R-TRA-03: record the miss, never a silent success, never an exception.
            # set_status only updates an existing row, so create one when absent.
            if row is None:
                registry.upsert_session(
                    cfg.machine_id, session_id,
                    {"origin": origin, "source_agent": live_source_agent(cfg),
                     "parser": parser_name, "parser_version": "1",
                     "title": derive_title(None, hook_input, session_id),
                     "status": "missing-transcript"},
                )
            else:
                registry.set_status(cfg.machine_id, session_id, "missing-transcript")
            return {"status": "error", "reason": "missing-transcript"}
        if _is_observer_path(ref.path):
            return {"status": "skipped-observer"}
        transcript = ref.path
        # DESIGN §9: the copilot-events parser is handed the session *directory* for
        # kind="session-state" and the transcript file itself otherwise (a
        # workspaceStorage transcript is a single <sid>.jsonl with no directory of its
        # own). copilot_events.parse accepts both shapes.
        parse_target = transcript.parent if ref.kind == "session-state" else transcript

        # 3. parse new bytes only
        parsed = parser.parse(parse_target, cursor)
        new_checkpoint = any(
            ev.get("type") == "session.compaction_complete" for ev in parsed.events
        )
        if parsed.new_offset == cursor and not new_checkpoint:
            return {"status": "nothing-to-flush"}
        if parsed.new_offset < cursor:
            # The transcript was truncated/rotated under the cursor: the parser
            # restarted from byte 0, so the archive range must start there too.
            cursor = 0
            span_start = 0
        span_end = parsed.new_offset
        try:
            raw = Path(transcript).read_bytes()
            span_sha256 = hashlib.sha256(raw[span_start:span_end]).hexdigest()
        except (OSError, ValueError):
            span_sha256 = None
        capture_span = (span_start, span_end, span_sha256)

        # 2. merge derived metadata into the registry row (PI-3.5b).
        #    The stop-time sync usually created this row already, so the old
        #    `if row is None:` guard would have made the rich branch dead code and
        #    left title/session_start/host empty forever. Every pass merges, and
        #    keeps the existing value whenever this parse cannot supply one.
        existing = row or {}
        row = registry.upsert_session(
            cfg.machine_id,
            session_id,
            {
                "origin": origin,
                "source_agent": live_source_agent(cfg),
                "host": resolve_host(cfg, parsed),
                "parser": parsed.parser,
                "parser_version": parsed.parser_version,
                # R-TRA-02: keep the recorded location in step with reality — a
                # session whose session-state dir was cleaned up and is now served
                # from workspaceStorage must not keep pointing at the dead path.
                "workspace_path": parsed.workspace_path or existing.get("workspace_path"),
                "project_id": (getattr(repo, "project_id", None) if repo else None)
                              or existing.get("project_id"),
                "repo_root": (getattr(repo, "root", None) if repo else None)
                             or existing.get("repo_root"),
                "git_remote": (getattr(repo, "identity", None) if repo else None)
                              or existing.get("git_remote"),
                "branch": (getattr(repo, "branch", None) if repo else None)
                          or existing.get("branch"),
                "session_start": parsed.session_start or existing.get("session_start"),
                "transcript_path": str(transcript),
                "transcript_kind": ref.kind,
                # Turn 2+ must not overwrite Turn 1's title with this turn's prompt,
                # and no placeholder may be locked in before a user turn exists.
                "title": derive_title(parsed, hook_input,
                                      session_id if row is None else None)
                         or existing.get("title"),
                "status": "suspect" if parsed.suspect else "ok",
            },
        )

        # 4. archive the raw bytes + compaction checkpoints.
        #    Appending is delegated to archive_sync so the archive cursor — never the
        #    provenance cursor — drives it; otherwise a stop-time sync followed by a
        #    flush would write the same bytes twice (D-PI-05, TC-PI-15).
        archived_bytes = 0
        content_hash = None
        if (cfg.archive or {}).get("enabled", True):
            from mem0_adapter import archive_sync

            arc = archive_mod.ArchiveStore(cfg, cfg.machine_id)
            sync = archive_sync.sync_archive_and_index(
                cfg, session_id=session_id, hook_input=hook_input, store=store,
                registry=registry, repo=repo, force_index=True,
                respect_master_switch=False,
            )
            if sync.get("status") in ("ok", "rotated"):
                archived_bytes = sync.get("archived_bytes", 0)
                content_hash = sync.get("content_hash")
            else:
                _log(f"archive failed for {session_id}: "
                     f"{sync.get('reason') or sync.get('status')}")
            for i, ev in enumerate(parsed.events):
                if ev.get("type") != "session.compaction_complete":
                    continue
                data = ev.get("data") or {}
                cp = data.get("checkpointPath")
                if cp and Path(cp).is_file():
                    arc.copy_checkpoint(session_id, int(data.get("compactionNumber", i)), Path(cp))

        # 5. normalize -> messages. Injected-span stripping is a *guard*, not a dedupe
        # band feature (DESIGN §8, §13 "1–39: guards only"), so it runs at dedupe=0 too:
        # text the recall pass put into the conversation must not be re-extracted as a
        # new fact. The dispatcher records what it injected (evidence store).
        # NEW-1: claude/codex parsers produce typed records; handing raw dicts to
        # to_messages would route them through the copilot-events record builder and
        # yield zero messages.
        messages = normalizer.to_messages(
            parsed.records if parsed.records else parsed.events,
            cfg, injected_lines=_injected_lines(store, repo, session_id)
        )
        # §22.10: redaction runs immediately before the call, so nothing sensitive can
        # leave the machine even when the extraction LLM is remote.
        messages = llm_provider.redact_before_egress(messages, cfg)
        if not messages:
            registry.advance_cursor(
                cfg.machine_id, session_id, cursor=parsed.new_offset,
                bytes_read=parsed.new_offset, event_count=len(parsed.events),
                lines_skipped=parsed.stats.lines_skipped, content_hash=content_hash,
            )
            return {"status": "nothing-to-flush"}

        # 6. add() in batches (serial), link each ADD to provenance
        try:
            mem = llm_provider.memory(cfg)
        except Exception as exc:  # missing SDK / bad provider -> same requeue path
            reason = llm_provider.map_error(exc)
            detail = _provider_detail(cfg, reason, exc)
            registry.log(reason, detail[:500])
            _log(f"memory() failed for {session_id}: {detail}")
            return {"status": "error", "reason": f"add-failed: {reason}: {exc}"}
        memory_ids: list[str] = []
        new_memories: list[dict[str, Any]] = []
        msg_index = 0
        for batch in normalizer.chunk_messages(messages):
            event_range = (msg_index, msg_index + len(batch) - 1)
            msg_index += len(batch)
            md = build_metadata(cfg, repo, row, parsed, event_range)
            # RF-8: passive inline hashtags from user turns only.
            user_text = " ".join(
                m.get("content", "") for m in batch if m.get("role") == "user"
            )
            batch_tags = tags_mod.extract_hashtags(user_text)
            if batch_tags:
                md["tags"] = batch_tags
            insert_marker, barrier_result = _begin_alias_insert(cfg, session_id)
            if barrier_result:
                return barrier_result
            try:
                res = mem.add(
                    batch,
                    user_id=cfg.user_id,
                    run_id=session_id,
                    metadata=md,
                    prompt=INSTRUCTIONS,
                )
            except Exception as exc:  # stack/LLM down -> caller requeues
                # §22.9: classify the provider failure so `status` can name it, and
                # record the remediation for a missing SDK (R-LLM-05). The cursor is
                # deliberately left where it was: the handoff is retried.
                reason = llm_provider.map_error(exc)
                detail = _provider_detail(cfg, reason, exc)
                registry.log(reason, detail[:500])
                _log(f"add() failed for {session_id}: {detail}")
                return {"status": "error", "reason": f"add-failed: {reason}: {exc}"}
            finally:
                _unmark_alias_insert(insert_marker)
            for item in res.get("results", []):
                event = item.get("event")
                if event in ("ADD", "UPDATE") and item.get("id"):
                    # UPDATE links extend the provenance range of a memory born in an
                    # earlier session; link_memory never rewrites that session_id (S710).
                    registry.link_memory(
                        item["id"], cfg.machine_id, session_id,
                        event_range=list(event_range),
                        text_hash=item.get("hash"),
                        tags=batch_tags or None,
                        capture_span=capture_span if event == "ADD" else None,
                    )
                if event == "ADD" and item.get("id"):
                    memory_ids.append(item["id"])
                    new_memories.append({"id": item["id"], "text": item.get("memory") or ""})

        # 7. advance cursor (only now that extraction succeeded)
        registry.advance_cursor(
            cfg.machine_id, session_id, cursor=parsed.new_offset,
            bytes_read=parsed.new_offset, event_count=len(parsed.events),
            lines_skipped=parsed.stats.lines_skipped, content_hash=content_hash,
            status="suspect" if parsed.suspect else "ok",
        )

        # 8. reinforcement, recall-observed refresh, then legacy dedupe.
        reinforced_ids: set[str] = set()
        archived_ids: set[str] = set()
        if (getattr(cfg, "reinforce", {}) or {}).get("enabled", False):
            try:
                from mem0_adapter import reinforce

                if new_memories:
                    result = reinforce.run_pass(
                        cfg, new_memories=new_memories, session_id=session_id,
                        machine_id=cfg.machine_id, session_start=row.get("session_start"),
                        messages=messages, store=store, repo=repo,
                        searcher=local_swap.searcher(cfg),
                    )
                    archived_ids = set(result.get("archived_ids") or [])
                    reinforced_ids = set(result.get("reinforced_ids") or [])
                reinforce.observe_recalls(
                    cfg, session_id=session_id, machine_id=cfg.machine_id,
                    session_start=row.get("session_start"), messages=messages,
                    store=store, repo=repo, skip_ids=reinforced_ids,
                )
            except Exception as exc:
                _log(f"reinforce pass failed for {session_id}: {exc}")

        dedupe_stats = {"marked": 0, "merged": 0, "dup_rate": 0.0, "band": cfg.dedupe}
        active_new_memories = [
            item for item in new_memories if str(item["id"]) not in archived_ids
        ]
        if active_new_memories:
            try:
                from mem0_adapter import dedupe as dedupe_mod

                dedupe_stats = dedupe_mod.run_post_pass(
                    cfg, registry,
                    new_memories=active_new_memories,
                    searcher=local_swap.searcher(cfg),
                    mem=mem,
                    user_id=cfg.user_id,
                    project_id=getattr(repo, "project_id", None) if repo else None,
                )
            except Exception as exc:
                _log(f"dedupe post-pass failed for {session_id}: {exc}")

        duration_ms = (time.perf_counter() - started) * 1000
        n_active = max(
            0,
            len(active_new_memories) - int(dedupe_stats.get("merged") or 0),
        )
        _dream_after_capture(cfg, n_active)
        return {
            "status": "semantic-succeeded",
            "memory_count": len(memory_ids),
            "memory_ids": memory_ids,
            "archived_bytes": archived_bytes,
            "duration_ms": duration_ms,
            "dedupe": dedupe_stats,
            "dup_rate": dedupe_stats["dup_rate"],
        }
    finally:
        if registry is not None:
            registry.close()


def _capture_message_only(cfg, registry, row, session_id, reason, repo, store,
                          parsed) -> dict[str, Any]:
    """Codex message-only capture (DESIGN §8.2/§8.3): messages.jsonl archive.

    No transcript bytes exist, so there is no cursor: every flush re-submits
    the payload and the store's hash dedupe keeps it idempotent. The archive
    is explicitly labelled ``message-only`` and the registry row records that
    quality so reopen never over-claims.
    """
    started = time.perf_counter()
    if row is None:
        row = registry.upsert_session(
            cfg.machine_id,
            session_id,
            {
                "origin": "live",
                "source_agent": live_source_agent(cfg),
                "host": resolve_host(cfg, parsed),
                "parser": parsed.parser,
                "parser_version": parsed.parser_version,
                "workspace_path": parsed.workspace_path,
                "project_id": getattr(repo, "project_id", None) if repo else None,
                "repo_root": getattr(repo, "root", None) if repo else None,
                "git_remote": getattr(repo, "identity", None) if repo else None,
                "branch": getattr(repo, "branch", None) if repo else None,
                "session_start": parsed.session_start,
                "title": derive_title(parsed, None, session_id),
                "status": "ok",
                "provenance_quality": "message-only",
            },
        )
    content_hash = None
    if (cfg.archive or {}).get("enabled", True):
        arc = archive_mod.ArchiveStore(cfg, cfg.machine_id)
        ares = arc.write_messages(
            session_id,
            parsed.records,
            meta={
                "origin": row["origin"],
                "parser": parsed.parser,
                "parser_version": parsed.parser_version,
                "workspace_path": parsed.workspace_path,
                "project_id": getattr(repo, "project_id", None) if repo else None,
                "session_start": parsed.session_start,
            },
        )
        if ares.get("status") == "ok":
            content_hash = ares.get("content_hash")
            archive_dir = arc.archive_path(session_id)
            registry.set_archive_path(cfg.machine_id, session_id, archive_dir)
            from mem0_adapter import archive_index

            arc_row = registry.get_session(cfg.machine_id, session_id) or row
            archive_index.index_archive(cfg, session_id, cfg.machine_id,
                                        Path(archive_dir), arc_row)
        else:
            _log(f"archive failed for {session_id}: {ares.get('reason')}")

    messages = normalizer.to_messages(
        parsed.records, cfg, injected_lines=_injected_lines(store, repo, session_id)
    )
    messages = llm_provider.redact_before_egress(messages, cfg)
    if not messages:
        return {"status": "nothing-to-flush"}
    try:
        mem = llm_provider.memory(cfg)
    except Exception as exc:  # noqa: BLE001 — same requeue path as the main flow
        reason_code = llm_provider.map_error(exc)
        registry.log(reason_code, _provider_detail(cfg, reason_code, exc)[:500])
        return {"status": "error", "reason": f"add-failed: {reason_code}: {exc}"}
    memory_ids: list[str] = []
    new_memories: list[dict[str, Any]] = []
    msg_index = 0
    for batch in normalizer.chunk_messages(messages):
        event_range = (msg_index, msg_index + len(batch) - 1)
        msg_index += len(batch)
        md = build_metadata(cfg, repo, row, parsed, event_range)
        insert_marker, barrier_result = _begin_alias_insert(cfg, session_id)
        if barrier_result:
            return barrier_result
        try:
            res = mem.add(batch, user_id=cfg.user_id, run_id=session_id,
                          metadata=md, prompt=INSTRUCTIONS)
        except Exception as exc:  # noqa: BLE001 — stack down -> caller requeues
            reason_code = llm_provider.map_error(exc)
            registry.log(reason_code, _provider_detail(cfg, reason_code, exc)[:500])
            return {"status": "error", "reason": f"add-failed: {reason_code}: {exc}"}
        finally:
            _unmark_alias_insert(insert_marker)
        for item in res.get("results", []):
            if item.get("event") in ("ADD", "UPDATE") and item.get("id"):
                registry.link_memory(
                    item["id"], cfg.machine_id, session_id,
                    event_range=list(event_range), text_hash=item.get("hash"),
                )
                if item["event"] == "ADD":
                    memory_ids.append(item["id"])
                    new_memories.append({"id": item["id"], "text": item.get("memory") or ""})
    if (getattr(cfg, "reinforce", {}) or {}).get("enabled", False):
        try:
            from mem0_adapter import reinforce

            reinforce.observe_recalls(
                cfg, session_id=session_id, machine_id=cfg.machine_id,
                session_start=row.get("session_start"), messages=messages,
                store=store, repo=repo, skip_ids=(),
            )
        except Exception as exc:
            _log(f"reinforce recall-observed failed for {session_id}: {exc}")
    registry.advance_cursor(
        cfg.machine_id, session_id, cursor=0, bytes_read=0,
        event_count=len(parsed.records), lines_skipped=0,
        content_hash=content_hash, status="ok",
    )
    _dream_after_capture(cfg, len(new_memories))
    return {
        "status": "semantic-succeeded",
        "memory_count": len(memory_ids),
        "memory_ids": memory_ids,
        "archived_bytes": 0,
        "duration_ms": (time.perf_counter() - started) * 1000,
        "provenance_quality": "message-only",
    }
