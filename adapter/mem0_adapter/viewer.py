"""Transcript -> Markdown renderer (DESIGN §14, ADR-003 guaranteed path).

The viewer is the *guaranteed* way to reopen a captured conversation: it renders from
the **archive** (the transcript source of truth), never the live transcript, so it works
even after the live session-state dir is gone (TC-VIW-04). Output is regenerated on
demand at ``<data>\\renders\\<sid>.md``.

Rendering reuses the proven structure from the day-1 export script: a header (session id,
workspace, dates, model), a turn-index table, then per-turn user/assistant/tool blocks.
Tool args are summarized and results bounded (reuse the normalizer's bounds); reasoning
text is hidden unless ``include_reasoning``.
"""
from __future__ import annotations

import gzip
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from mem0_adapter import normalizer
from mem0_adapter.parsers import get_parser

RESUME_HINT = "copilot --resume {full_id}"


# ----------------------------------------------------------------- archive reading


def _read_events(archive_dir: Path) -> list[dict]:
    """Read archived events.jsonl (plain or gzipped). Never raises on a missing file."""
    plain = archive_dir / "events.jsonl"
    gz = archive_dir / "events.jsonl.gz"
    path = plain if plain.is_file() else (gz if gz.is_file() else None)
    if path is None:
        return []
    try:
        if path.suffix == ".gz":
            with gzip.open(path, "rt", encoding="utf-8", errors="replace") as fh:
                text = fh.read()
        else:
            text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    events: list[dict] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if isinstance(obj, dict):
            events.append(obj)
    return events


# ----------------------------------------------------------------- rendering


def _short_args(name: str, args: Any) -> str:
    if not isinstance(args, dict):
        return str(args)[:160]
    for k in ("path", "filePath", "command", "query", "pattern", "url", "description"):
        if k in args:
            return f"{k}={str(args[k]).replace(chr(10), ' ')[:160]}"
    keys = ", ".join(list(args.keys())[:6])
    return f"({keys})"


def _fmt_ts(ts: str | None) -> str:
    return (ts or "")[:19].replace("T", " ")


def render(parsed, *, include_reasoning: bool = False, resume_id: str | None = None,
           session_id: str | None = None) -> str:
    """Render a ParsedSession to Markdown (DESIGN §14).

    ``session_id`` overrides the header id (the provenance/registry id, which may
    differ from the harness id embedded in the transcript).
    """
    out: list[str] = []
    sid = session_id or parsed.session_id or parsed.harness_session_id or "unknown"
    out.append(f"# Session {sid}\n")
    out.append(f"- **workspace**: `{parsed.workspace_path or 'unknown'}`")
    out.append(f"- **started**: {parsed.session_start or 'unknown'}")
    out.append(f"- **model**: {parsed.selected_model or 'unknown'}")
    out.append(f"- **parser**: {parsed.parser} v{parsed.parser_version}")
    if resume_id:
        out.append(f"- **resume**: `{RESUME_HINT.format(full_id=resume_id)}`")
    out.append("")

    # turn-index table (user turns)
    user_turns = [r for r in parsed.records if r.kind == "user"]
    if user_turns:
        out.append("## Turns\n")
        out.append("| # | timestamp | preview |")
        out.append("|---|-----------|---------|")
        for i, r in enumerate(user_turns, start=1):
            preview = (r.data.get("content") or "").replace("\n", " ").strip()[:60]
            out.append(f"| {i} | {_fmt_ts(r.timestamp)} | {preview} |")
        out.append("")

    out.append("---\n")

    turn_no = 0
    for rec in parsed.records:
        d = rec.data
        ts = _fmt_ts(rec.timestamp)
        if rec.kind == "user":
            turn_no += 1
            content = (d.get("content") or "").strip()
            if not content:
                continue
            out.append(f"\n## 👤 User · turn {turn_no} · {ts}\n")
            out.append(content + "\n")
        elif rec.kind == "assistant":
            text = (d.get("content") or "").strip()
            reason = (d.get("reasoning_text") or "").strip()
            if include_reasoning and reason:
                out.append(f"\n> **thinking:** " + reason.replace("\n", "\n> ") + "\n")
            if text:
                out.append(f"\n### 🤖 Assistant · {ts}\n")
                out.append(text + "\n")
            for req in d.get("tool_requests") or []:
                if isinstance(req, dict):
                    out.append(f"- 🔧 `[tool {req.get('name', 'unknown')}]` "
                               f"{_short_args(req.get('name', ''), req.get('arguments') or {})}")
        elif rec.kind == "tool":
            name = d.get("tool_name") or "unknown"
            args = normalizer._bounded(d.get("arguments") or {}, normalizer.MAX_COMMAND_CHARS)
            result = normalizer._bounded(d.get("result") or "", normalizer.MAX_RESULT_CHARS)
            ok = "success" if d.get("success", True) else f"error ({d.get('error') or 'unknown'})"
            out.append(f"- 🔧 `[tool {name}]` args: {args} -> {ok} result: {result}")
        elif rec.kind == "task_complete":
            summary = (d.get("summary") or "").strip()
            if summary:
                out.append(f"\n#### ✅ Turn summary · {ts}\n")
                out.append(summary + "\n")
    return "\n".join(out) + "\n"


def render_claude_code(path, *, include_reasoning: bool = False) -> str:
    """Render a Claude Code transcript (or its archive) to Markdown (DESIGN §8.3).

    The archive stores the source JSONL verbatim, so this works on both the
    live ``transcript_path`` and the archived ``events.jsonl``.
    """
    from mem0_adapter.parsers import claude_code

    parsed = claude_code.parse(Path(path))
    return render(parsed, include_reasoning=include_reasoning)


# ----------------------------------------------------------------- archive -> render


def render_archive(cfg, session_id: str, *, machine_id: str | None = None,
                   include_reasoning: bool = False, registry=None) -> dict[str, Any]:
    """Render an archived session to ``<data>\\renders\\<sid>.md`` (guaranteed path).

    Returns ``{status, markdown_path, session_id, workspace, session_start,
    resume_command}``. Missing archive -> ``{"status": "not-found", ...}`` with NO fake
    path (TC-MCP-05).
    """
    from mem0_adapter.provenance import open_registry

    machine = machine_id or cfg.machine_id
    own_registry = registry is None
    if registry is None:
        registry = open_registry(cfg)
    try:
        row = registry.get_session(machine, session_id)
        if row is None or not row.get("archive_path"):
            return {"status": "not-found", "session_id": session_id,
                    "error": f"No archived session {session_id!r}; the archive is the "
                             "source of truth and has no record of it."}
        archive_dir = Path(row["archive_path"])
        parser = get_parser(row["parser"])
        # copilot-events parses a session *directory* (reads events.jsonl inside it);
        # local-chatsessions parses the transcript *file* directly. The archive always
        # stores the bytes as events.jsonl, so pick the right argument per parser.
        parse_target = archive_dir
        if row["parser"] == "local-chatsessions":
            cand = archive_dir / "events.jsonl"
            if not cand.is_file():
                cand = archive_dir / "events.jsonl.gz"
            parse_target = cand
        parsed = parser.parse(parse_target, 0)

        # resume_command: only for copilot-harness sessions that live on THIS machine
        # (local-harness + imported company-PC sessions are exempt -> null).
        resume_id = None
        if row.get("parser") == "copilot-events" and row.get("machine_id", machine) == cfg.machine_id:
            resume_id = session_id

        md = render(parsed, include_reasoning=include_reasoning, resume_id=resume_id,
                    session_id=session_id)
        renders = Path(cfg.data_dir) / "renders"
        renders.mkdir(parents=True, exist_ok=True)
        out_path = renders / f"{session_id}.md"
        out_path.write_text(md, encoding="utf-8")
        return {
            "status": "ok",
            "markdown_path": str(out_path),
            "session_id": session_id,
            "workspace": parsed.workspace_path,
            "session_start": parsed.session_start,
            "resume_command": (RESUME_HINT.format(full_id=resume_id) if resume_id else None),
        }
    finally:
        if own_registry:
            registry.close()
