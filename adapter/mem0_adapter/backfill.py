"""Backfill driver (DESIGN §15, ADR-011).

Imports a machine's *existing* conversations into the adapter's archive +
registry + memory store, in chronological order, tagged ``origin=backfill``. Five
sources share one algorithm:

  --source sessions       ~/.copilot/session-state/<sid>/events.jsonl   (copilot-events)
  --source chatsessions   workspaceStorage/<hash>/chatSessions/<id>.jsonl (local-chatsessions)
  --source claude         ~/.claude/projects/<slug>/<id>.jsonl           (claude-code-jsonl)
  --source codex          ~/.codex/sessions/YYYY/MM/DD/rollout-*.jsonl   (codex-jsonl)
  --source bundle --path D  <path>/manifest.json + verbatim transcript copies

Algorithm: discover -> dedup by composite key (skip if already in registry; ``--resume``
is the default) -> sort by ``session_start`` ascending (so ``add()`` sees history in
order, ADR-011) -> per session: parse -> archive(origin=backfill) -> index -> normalize
-> ``add()`` with §11.2 provenance -> registry rows -> checkpoint. Failures are recorded
and skipped, never abort the run. ``--dry-run`` lists only; ``--limit`` batches.

The mem0 client + searcher are injectable so the driver is testable without Qdrant/LLM.
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from mem0_adapter import CAPTURE_VERSION
from mem0_adapter import archive as archive_mod
from mem0_adapter import normalizer
from mem0_adapter import platforms

platforms.disable_mem0_telemetry()

from mem0_adapter.capture import INSTRUCTIONS, build_metadata, derive_title
from mem0_adapter.parsers import get_parser

DEFAULT_PARSER = "copilot-events"


def _log(msg: str) -> None:
    platforms.log_stderr(f"[mem0-adapter] backfill: {msg}")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ----------------------------------------------------------------- discovery roots


SOURCES = ("sessions", "chatsessions", "bundle", "claude", "codex")

# Registry source_agent per parser (backfill rows keep the parser-derived identity).
_SOURCE_AGENT_BY_PARSER = {
    "copilot-events": "copilot-harness",
    "local-chatsessions": "local-harness",
    "claude-code-jsonl": "claude-code",
    "codex-jsonl": "codex",
}


def sessions_root() -> Path:
    return Path.home() / ".copilot" / "session-state"


def chatsessions_root() -> Path:
    return Path.home() / "AppData" / "Roaming" / "Code" / "User" / "workspaceStorage"


def claude_root() -> Path:
    """Verified V-08: Claude Code transcripts live in ~/.claude/projects/<slug>/*.jsonl."""
    return Path.home() / ".claude" / "projects"


def codex_root() -> Path:
    """Verified V-08: Codex rollouts live in ~/.codex/sessions/YYYY/MM/DD/rollout-*.jsonl."""
    return Path.home() / ".codex" / "sessions"


# ----------------------------------------------------------------- cheap start peek


def _peek_start_sessions(session_dir: Path) -> str | None:
    """Read a bounded prefix for the session.start timestamp (no full parse)."""
    path = session_dir / "events.jsonl"
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            for _ in range(200):
                line = fh.readline()
                if not line:
                    break
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                if obj.get("type") == "session.start":
                    return (obj.get("data") or {}).get("startTime")
    except OSError:
        return None
    return None


def _peek_start_chats(file_path: Path) -> str | None:
    """Read a bounded prefix for the kind=0 meta creationDate (epoch ms -> ISO)."""
    from mem0_adapter.parsers.local_chatsessions import _epoch_ms_to_iso

    try:
        with open(file_path, "r", encoding="utf-8", errors="replace") as fh:
            for _ in range(20):
                line = fh.readline()
                if not line:
                    break
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                if obj.get("kind") == 0 and isinstance(obj.get("v"), dict):
                    return _epoch_ms_to_iso(obj["v"].get("creationDate"))
    except OSError:
        return None
    return None


def _peek_start_jsonl(file_path: Path) -> str | None:
    """Read a bounded prefix for the first line carrying a ``timestamp``.

    Works for both Claude Code transcripts (first ``user``/``assistant`` line) and
    Codex rollouts (``session_meta`` line), which is all discovery needs for sorting.
    """
    try:
        with open(file_path, "r", encoding="utf-8", errors="replace") as fh:
            for _ in range(20):
                line = fh.readline()
                if not line:
                    break
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                if isinstance(obj, dict) and obj.get("timestamp"):
                    return str(obj["timestamp"])
    except OSError:
        return None
    return None


# ----------------------------------------------------------------- discovery


def discover(cfg, source: str, *, path: str | None = None,
             roots: dict[str, str] | None = None, machine: str | None = None) -> list[dict]:
    """Enumerate candidate sessions as BackfillItem dicts (not yet deduped/sorted).

    ``roots`` overrides the discovery roots (tests point at fixtures).
    """
    roots = roots or {}
    machine_id = machine or cfg.machine_id
    items: list[dict] = []

    if source == "sessions":
        root = Path(roots.get("sessions_root") or sessions_root())
        if not root.is_dir():
            return []
        for d in sorted(root.iterdir()):
            if not (d / "events.jsonl").is_file():
                continue
            items.append({
                "session_id": d.name,
                "parser": DEFAULT_PARSER,
                "parse_target": str(d),
                "transcript_path": str(d / "events.jsonl"),
                "workspace_path": None,
                "session_start": _peek_start_sessions(d),
                "machine_id": machine_id,
                "source": "sessions",
            })
    elif source == "chatsessions":
        root = Path(roots.get("chatsessions_root") or chatsessions_root())
        for f in sorted(root.glob("*/chatSessions/*.jsonl")):
            items.append({
                "session_id": f.stem,
                "parser": "local-chatsessions",
                "parse_target": str(f),
                "transcript_path": str(f),
                "workspace_path": None,
                "session_start": _peek_start_chats(f),
                "machine_id": machine_id,
                "source": "chatsessions",
            })
    elif source == "bundle":
        if not path:
            raise ValueError("backfill: --source bundle requires --path")
        items = _discover_bundle(Path(path), machine)
    elif source == "claude":
        root = Path(roots.get("claude_root") or claude_root())
        if not root.is_dir():
            return []
        for f in sorted(root.glob("*/*.jsonl")):
            items.append({
                "session_id": f.stem,
                "parser": "claude-code-jsonl",
                "parse_target": str(f),
                "transcript_path": str(f),
                "workspace_path": None,
                "session_start": _peek_start_jsonl(f),
                "machine_id": machine_id,
                "source": "claude",
            })
    elif source == "codex":
        root = Path(roots.get("codex_root") or codex_root())
        if not root.is_dir():
            return []
        for f in sorted(root.glob("*/*/*/rollout-*.jsonl")):
            items.append({
                "session_id": _peek_codex_session_id(f),
                "parser": "codex-jsonl",
                "parse_target": str(f),
                "transcript_path": str(f),
                "workspace_path": None,
                "session_start": _peek_start_jsonl(f),
                "machine_id": machine_id,
                "source": "codex",
            })
    else:
        raise ValueError(f"backfill: unknown source {source!r}")
    return items


def _peek_codex_session_id(file_path: Path) -> str:
    """Codex rollout ids live in the first ``session_meta``/``id`` line, not the
    filename (``rollout-<date>-<uuid>.jsonl``). Fall back to the stem."""
    try:
        with open(file_path, "r", encoding="utf-8", errors="replace") as fh:
            for _ in range(20):
                line = fh.readline()
                if not line:
                    break
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                if isinstance(obj, dict):
                    sid = obj.get("session_id") or obj.get("id")
                    if sid:
                        return str(sid)
    except OSError:
        pass
    return file_path.stem


def _discover_bundle(bundle_dir: Path, machine_override: str | None) -> list[dict]:
    """Consume the frozen import-bundle manifest (DESIGN §15, ADR-011)."""
    manifest = bundle_dir / "manifest.json"
    if not manifest.is_file():
        raise FileNotFoundError(f"backfill: bundle has no manifest.json at {bundle_dir}")
    data = json.loads(manifest.read_text(encoding="utf-8"))
    # Imported sessions belong to the SOURCE machine, not this one (composite key).
    machine_id = machine_override or data.get("machine_id") or "imported"
    items: list[dict] = []
    for s in data.get("sessions", []):
        rel = s.get("relative_path")
        if not rel:
            continue
        f = bundle_dir / rel
        parser = s.get("parser") or DEFAULT_PARSER
        # copilot-events parses a directory; every other parser takes the file.
        items.append({
            "session_id": s["session_id"],
            "parser": parser,
            "parse_target": str(f.parent if parser == DEFAULT_PARSER else f),
            "transcript_path": str(f),
            "workspace_path": s.get("workspace_path"),
            "session_start": s.get("session_start"),
            "machine_id": machine_id,
            "source": "bundle",
        })
    return items


# ----------------------------------------------------------------- state (checkpoint)


def state_path(cfg) -> Path:
    return Path(cfg.data_dir) / "backfill-state.json"


def load_state(cfg) -> dict:
    try:
        return json.loads(state_path(cfg).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"processed": [], "counts": {}, "failures": []}


def save_state(cfg, state: dict) -> None:
    p = state_path(cfg)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")


# ----------------------------------------------------------------- per-session


def backfill_session(cfg, item: dict, *, mem, searcher, registry, infer: bool = True) -> dict:
    """Import one session: archive(backfill) -> index -> normalize -> add -> registry."""
    from mem0_adapter import archive_index
    from mem0_adapter import dedupe as dedupe_mod

    machine = item["machine_id"]
    sid = item["session_id"]
    parser = get_parser(item["parser"])
    parse_target = Path(item["parse_target"])

    parsed = parser.parse(parse_target, 0)
    if not parsed.records:
        return {"status": "empty", "session_id": sid}

    row = registry.upsert_session(machine, sid, {
        "origin": "backfill",
        "source_agent": _SOURCE_AGENT_BY_PARSER.get(item["parser"], "local-harness"),
        "host": parsed.host,
        "parser": parsed.parser,
        "parser_version": parsed.parser_version,
        "workspace_path": item.get("workspace_path") or parsed.workspace_path,
        "project_id": None,
        "session_start": parsed.session_start,
        "session_end": None,
        "transcript_path": item["transcript_path"],
        "title": derive_title(parsed, None, sid),
        "status": "suspect" if parsed.suspect else "ok",
    })

    # archive the whole transcript (origin=backfill)
    archived_bytes = 0
    if (cfg.archive or {}).get("enabled", True):
        arc = archive_mod.ArchiveStore(cfg, machine)
        live = Path(item["transcript_path"])
        raw_len = live.stat().st_size if live.is_file() else 0
        ares = arc.append(sid, live, 0, raw_len, meta={
            "origin": "backfill", "parser": parsed.parser,
            "parser_version": parsed.parser_version,
            "workspace_path": row.get("workspace_path"),
            "project_id": None, "session_start": parsed.session_start,
        })
        if ares.get("status") == "ok":
            archived_bytes = ares.get("archived_bytes", 0)
            registry.set_archive_path(machine, sid, arc.archive_path(sid))
            archive_index.index_archive(cfg, sid, machine, Path(arc.archive_path(sid)), row)

    messages = normalizer.to_messages(parsed.records, cfg)
    if not messages:
        return {"status": "no-messages", "session_id": sid}

    memory_ids: list[str] = []
    new_memories: list[dict] = []
    msg_index = 0
    for batch in normalizer.chunk_messages(messages):
        event_range = (msg_index, msg_index + len(batch) - 1)
        msg_index += len(batch)
        # build_metadata already drops mem0's promoted identity keys (TC-SEC-03).
        md = build_metadata(cfg, None, row, parsed, event_range)
        md["origin"] = "backfill"
        md["machine"] = machine
        from mem0_adapter import capture

        insert_marker, barrier_result = capture._begin_alias_insert(cfg, sid)
        if barrier_result:
            return barrier_result
        try:
            res = mem.add(batch, user_id=cfg.user_id, run_id=sid, metadata=md,
                          prompt=INSTRUCTIONS, infer=infer)
        finally:
            capture._unmark_alias_insert(insert_marker)
        for it in res.get("results", []):
            event = it.get("event")
            if event in ("ADD", "UPDATE") and it.get("id"):
                # link_memory never rewrites an existing row's session_id (S710).
                registry.link_memory(it["id"], machine, sid,
                                     event_range=list(event_range), text_hash=it.get("hash"))
            if event == "ADD" and it.get("id"):
                memory_ids.append(it["id"])
                new_memories.append({"id": it["id"], "text": it.get("memory") or ""})

    if new_memories:
        try:
            dedupe_mod.run_post_pass(cfg, registry, new_memories=new_memories,
                                     searcher=searcher, mem=mem, user_id=cfg.user_id,
                                     project_id=None)
        except Exception as exc:
            _log(f"dedupe failed for {sid}: {exc}")

    registry.advance_cursor(machine, sid, cursor=parsed.new_offset or 0,
                            bytes_read=archived_bytes, event_count=len(parsed.events),
                            lines_skipped=parsed.stats.lines_skipped)
    return {"status": "ok", "session_id": sid, "memory_count": len(memory_ids),
            "memory_ids": memory_ids}


# ----------------------------------------------------------------- driver


def run_backfill(cfg, *, source: str, path: str | None = None, limit: int | None = None,
                 dry_run: bool = False, resume: bool = True, machine: str | None = None,
                 mem=None, searcher=None, registry=None, roots: dict[str, str] | None = None,
                 infer: bool = True) -> dict:
    """Run one backfill pass. Returns a report dict (DESIGN §15 step 5)."""
    from mem0_adapter import local_swap
    from mem0_adapter.provenance import open_registry

    started = time.perf_counter()
    items = discover(cfg, source, path=path, roots=roots, machine=machine)

    own_registry = registry is None
    if registry is None:
        registry = open_registry(cfg)
    own_mem = mem is None
    if mem is None:
        mem = local_swap.memory()
    if searcher is None:
        searcher = local_swap.searcher(cfg)

    state = load_state(cfg)
    processed_keys = {tuple(k) for k in state.get("processed", [])}

    # dedup discovery by composite key (skip already-processed when resuming)
    if resume:
        items = [it for it in items
                 if (it["machine_id"], it["session_id"]) not in processed_keys
                 and registry.get_session(it["machine_id"], it["session_id"]) is None]

    # chronological (session_start asc; None last)
    items.sort(key=lambda it: (it.get("session_start") or "9999"))
    if limit:
        items = items[:limit]

    report = {"source": source, "candidates": len(items), "processed": 0, "skipped": 0,
              "failed": 0, "memories_added": 0, "dry_run": dry_run,
              "wall_ms": 0.0, "failures": []}

    if dry_run:
        report["wall_ms"] = (time.perf_counter() - started) * 1000
        if own_registry:
            registry.close()
        return report

    for it in items:
        key = (it["machine_id"], it["session_id"])
        try:
            res = backfill_session(cfg, it, mem=mem, searcher=searcher, registry=registry,
                                   infer=infer)
        except Exception as exc:  # failure isolation (TC-BKF-08)
            report["failed"] += 1
            report["failures"].append({"session_id": it["session_id"], "error": str(exc)})
            state["failures"].append({"key": list(key), "error": str(exc), "ts": _now_iso()})
            save_state(cfg, state)
            continue
        if res["status"] in ("empty", "no-messages"):
            report["skipped"] += 1
        else:
            report["processed"] += 1
            report["memories_added"] += res.get("memory_count", 0)
        state["processed"].append(list(key))
        save_state(cfg, state)  # checkpoint after each session (TC-BKF-07)

    report["wall_ms"] = (time.perf_counter() - started) * 1000
    if own_registry:
        registry.close()
    return report


# ----------------------------------------------------------------- CLI


def main(argv: list[str] | None = None) -> int:
    import argparse

    from mem0_adapter.config import load_config

    ap = argparse.ArgumentParser(prog="mem0_adapter backfill")
    ap.add_argument("--source", required=True, choices=list(SOURCES))
    ap.add_argument("--path")
    ap.add_argument("--limit", type=int)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--resume", action="store_true", default=True)
    ap.add_argument("--no-resume", dest="resume", action="store_false")
    ap.add_argument("--machine")
    ap.add_argument("--yes", action="store_true")
    args = ap.parse_args(argv)

    cfg = load_config()
    if not args.dry_run and not args.yes:
        platforms.log_stderr(
            "backfill will write memories + archive. Re-run with --yes to proceed, "
            "or --dry-run to preview."
        )
        return 2
    report = run_backfill(
        cfg, source=args.source, path=args.path, limit=args.limit,
        dry_run=args.dry_run, resume=args.resume, machine=args.machine)
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
