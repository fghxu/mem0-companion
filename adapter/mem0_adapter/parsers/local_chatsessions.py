"""Parser `local-chatsessions` v1 — VS Code local-harness chat store (DESIGN §7.2).

Input: `%APPDATA%\\Code\\User\\workspaceStorage\\<hash>\\chatSessions\\<id>.jsonl`
(backfill only — TC-PAR-10). Verified day-1 shape (scratch/shape_probe4..7.py):
one JSON object per line `{"kind": N, "v": ...}`:
  kind=0  v = session meta dict (sessionId, creationDate, ...)
  kind=2  v = list of request objects: message.text (user) + response parts
          (assistant markdown parts carry `value` with no `kind`; reasoning is
          kind="thinking"; tools are kind="toolInvocationSerialized")
A whole-file `{"records": [...]}` wrapper is also accepted (TC-PAR-08).

Session id provenance = None (exempt, ADR-003); the filename stem is carried as
`harness_session_id`. Workspace resolved from `<hash>\\workspace.json` `folder` URI.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import unquote, urlsplit

from ._types import ParseStats, ParsedSession, Record

PARSER_ID = "local-chatsessions"
PARSER_VERSION = "1"


def _load_records(path: Path) -> tuple[list[dict], ParseStats]:
    """Flexible reader: per-line objects or a single {"records": [...]} document."""
    stats = ParseStats()
    text = path.read_text(encoding="utf-8", errors="replace")
    stats.bytes_read = len(text.encode("utf-8", errors="replace"))
    records: list[dict] = []
    stripped = text.lstrip()
    if stripped.startswith("{") and "\n" not in stripped.strip():
        try:
            doc = json.loads(stripped)
        except ValueError:
            stats.lines_skipped = 1
            return records, stats
        if isinstance(doc, dict) and isinstance(doc.get("records"), list):
            records = [r for r in doc["records"] if isinstance(r, dict)]
            stats.lines_read = len(records)
        else:
            records = [doc]
            stats.lines_read = 1
        return records, stats
    for line in text.splitlines():
        if not line.strip():
            continue
        stats.lines_read += 1
        try:
            obj = json.loads(line)
        except ValueError:
            stats.lines_skipped += 1
            continue
        if isinstance(obj, dict):
            records.append(obj)
    return records, stats


def _workspace_for(path: Path) -> str | None:
    """<hash>\\workspace.json -> folder URI -> local path (None if missing)."""
    ws = path.parent.parent / "workspace.json"
    try:
        doc = json.loads(ws.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    folder = doc.get("folder") if isinstance(doc, dict) else None
    if not isinstance(folder, str):
        return None
    return _uri_to_path(folder)


def _uri_to_path(uri: str) -> str | None:
    parts = urlsplit(uri)
    if parts.scheme != "file":
        return None
    p = unquote(parts.path)
    if p.startswith("/") and len(p) > 2 and p[2] == ":":  # /c:/x -> c:/x
        p = p[1:]
    return p.replace("/", "\\")


def _epoch_ms_to_iso(value) -> str | None:
    try:
        return datetime.fromtimestamp(float(value) / 1000, tz=timezone.utc).isoformat(
            timespec="seconds"
        )
    except (TypeError, ValueError, OSError):
        return None


def parse(file_path: Path, start_offset: int = 0) -> ParsedSession:
    file_path = Path(file_path)
    objs, stats = _load_records(file_path)

    meta: dict = {}
    for o in objs:
        if o.get("kind") == 0 and isinstance(o.get("v"), dict):
            meta = o["v"]
            break

    out = ParsedSession(
        parser=PARSER_ID,
        parser_version=PARSER_VERSION,
        session_id=None,                       # exempt (ADR-003)
        workspace_path=_workspace_for(file_path),
        selected_model=meta.get("model") if isinstance(meta.get("model"), str) else None,
        session_start=_epoch_ms_to_iso(meta.get("creationDate")),
        producer="local-harness",
        host="vscode",
        events=objs,
        new_offset=start_offset,               # backfill reads whole files
        stats=stats,
        harness_session_id=file_path.stem,
    )

    idx = 0
    for o in objs:
        if o.get("kind") != 2:
            idx += 1
            continue
        requests = o.get("v")
        if not isinstance(requests, list):
            idx += 1
            continue
        for req in requests:
            if not isinstance(req, dict):
                continue
            msg = req.get("message")
            if isinstance(msg, dict) and isinstance(msg.get("text"), str) and msg["text"].strip():
                out.records.append(Record("user", {
                    "content": msg["text"],
                    "transformed_content": None,
                    "attachments": [],
                    "turn_id": req.get("requestId"),
                }, idx, _epoch_ms_to_iso(req.get("timestamp"))))
            resp = req.get("response")
            if isinstance(resp, list):
                assistant_parts: list[str] = []
                for part in resp:
                    if not isinstance(part, dict):
                        continue
                    kind = part.get("kind")
                    if kind == "thinking":
                        continue  # reasoning: excluded from messages by default
                    if kind == "toolInvocationSerialized":
                        im = part.get("invocationMessage")
                        text = im.get("value") if isinstance(im, dict) else im
                        out.records.append(Record("tool", {
                            "tool_call_id": part.get("toolCallId") or "",
                            "tool_name": part.get("toolId") or "unknown",
                            "arguments": {},
                            "success": bool(part.get("isComplete", True)),
                            "result": text or "",
                            "error": "",
                            "file_edits": [],
                            "shell_execution": {},
                            "orphan": True,
                            "turn_id": req.get("requestId"),
                        }, idx, None))
                        continue
                    if kind is not None:
                        continue
                    value = part.get("value")
                    if isinstance(value, str) and value.strip():
                        assistant_parts.append(value)
                if assistant_parts:
                    out.records.append(Record("assistant", {
                        "content": "\n".join(assistant_parts),
                        "reasoning_text": None,
                        "tool_requests": [],
                        "model": req.get("modelId"),
                        "turn_id": req.get("requestId"),
                    }, idx, _epoch_ms_to_iso(req.get("responseTimestamp"))))
        idx += 1

    if stats.lines_read and stats.lines_skipped / stats.lines_read > 0.5:
        out.suspect = True
    return out
