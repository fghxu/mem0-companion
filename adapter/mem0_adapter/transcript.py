"""Transcript resolution (DESIGN §7.1) + incremental JSONL reader.

`resolve(...)` answers "where is this session's transcript and what kind is it"; the
kind is what R-TRA-02 requires to be persisted in the registry.
`read_events(path, start_offset) -> (events, new_offset, stats)` — tolerant, never
raises on bad lines; only complete lines (a trailing partial line is deferred).
"""
from __future__ import annotations

import glob as _glob
import json
import os
from dataclasses import dataclass
from pathlib import Path

from mem0_adapter import platforms

TRANSCRIPT_KINDS = ("session-state", "copilot-chat-transcript", "payload", "custom",
                    "claude-code", "codex")

# Third-party observer sessions must never be resolved or indexed (HP-4 skip rule).
_EXCLUDED_TRANSCRIPT_PARTS = ("claude-mem-observer-sessions",)


@dataclass
class TranscriptRef:
    path: Path
    kind: str
    session_id: str


@dataclass
class ReadStats:
    lines_read: int = 0
    lines_skipped: int = 0
    bytes_read: int = 0


# --------------------------------------------------------------------- resolve


def _is_file(path) -> bool:
    """isfile() that never raises on a hostile value (R-TRA-03: resolution is not fatal)."""
    try:
        return bool(path) and Path(path).is_file()
    except (OSError, ValueError):
        return False


def _newest(paths: list[str]) -> str | None:
    found = [p for p in paths if _is_file(p)]
    if not found:
        return None
    try:
        return max(found, key=lambda p: os.stat(p).st_mtime)
    except OSError:
        return found[0]


def _excluded_transcript(path) -> bool:
    """True for observer/subagent paths that must never be treated as transcripts."""
    try:
        parts = [p.lower() for p in Path(path).parts]
    except (OSError, ValueError):
        return True
    return any(part in _EXCLUDED_TRANSCRIPT_PARTS or part == "subagents" for part in parts)


def _claude_code_hit(session_id: str, *, home_s: str | None = None,
                     platform: str | None = None) -> str | None:
    """``<CLAUDE_CONFIG_DIR|~/.claude>/projects/*/<sid>.jsonl`` (HP-3), newest wins.

    EC-5: with the env var unset, honor the caller's explicit home/platform
    instead of the real user home.
    """
    try:
        base = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(
            platforms._home(home_s, platform), ".claude")
        pattern = os.path.join(base, "projects", "*", f"{session_id}.jsonl")
        candidates = [p for p in _glob.glob(pattern) if not _excluded_transcript(p)]
    except (OSError, ValueError):
        return None
    return _newest(candidates)


def _codex_hit(session_id: str, *, home_s: str | None = None,
               platform: str | None = None) -> str | None:
    """``<CODEX_HOME|~/.codex>/sessions/*/*/*/*<sid>*.jsonl`` (HP-3), newest wins.

    Real rollout files are ``rollout-<timestamp>-<uuid>.jsonl``, so the session id
    sits in the middle of the name — the glob must allow a prefix.

    EC-5: with the env var unset, honor the caller's explicit home/platform
    instead of the real user home.
    """
    try:
        base = os.environ.get("CODEX_HOME") or os.path.join(
            platforms._home(home_s, platform), ".codex")
        pattern = os.path.join(base, "sessions", "*", "*", "*", f"*{session_id}*.jsonl")
        candidates = [p for p in _glob.glob(pattern) if not _excluded_transcript(p)]
    except (OSError, ValueError):
        return None
    return _newest(candidates)


def resolve(
    session_id: str,
    hook_input: dict | None = None,
    *,
    transcript_search_roots: list[str] | None = None,
    home: str | None = None,
    platform: str | None = None,
) -> TranscriptRef | None:
    """Locate a session's transcript in the R-TRA-01 order and report its kind.

    1. ``~/.copilot/session-state/<sid>/events.jsonl``  -> ``session-state``
    2. the hook payload's ``transcript_path``/``transcriptPath`` -> ``payload``
    3. ``<VS Code User>/workspaceStorage/*/GitHub.copilot-chat/transcripts/<sid>.jsonl``,
       newest mtime wins -> ``copilot-chat-transcript``
    4. each glob in ``transcript_search_roots`` (``<sid>`` substituted) -> ``custom``
    5. ``<CLAUDE_CONFIG_DIR|~/.claude>/projects/*/<sid>.jsonl`` -> ``claude-code``
       (observer/subagent paths excluded)
    6. ``<CODEX_HOME|~/.codex>/sessions/*/*/*/<sid>*.jsonl`` -> ``codex``

    Returns ``None`` when nothing is readable; the caller records
    ``status='missing-transcript'`` (R-TRA-03). Never raises.
    """
    if not session_id:
        return None
    home_s = str(home) if home else None

    # 1. copilot-harness session-state
    ss = Path(platforms._home(home_s, platform)) / ".copilot" / "session-state" / session_id / "events.jsonl"
    if _is_file(ss):
        return TranscriptRef(path=ss, kind="session-state", session_id=session_id)

    # 2. hook payload
    if hook_input:
        for key in ("transcript_path", "transcriptPath"):
            value = hook_input.get(key)
            if isinstance(value, (str, os.PathLike)) and _is_file(value):
                return TranscriptRef(
                    path=Path(value), kind="payload", session_id=session_id
                )

    # 3. VS Code workspaceStorage transcripts (newest wins)
    user = platforms.vscode_user_dir(home=home_s, platform=platform)
    pattern = os.path.join(
        user, "workspaceStorage", "*", "GitHub.copilot-chat", "transcripts",
        f"{session_id}.jsonl",
    )
    hit = _newest(_glob.glob(pattern))
    if hit:
        return TranscriptRef(path=Path(hit), kind="copilot-chat-transcript",
                             session_id=session_id)

    # 4. configured extra roots
    for root in transcript_search_roots or []:
        try:
            expanded = os.path.expandvars(os.path.expanduser(str(root)))
        except (OSError, ValueError):
            continue
        expanded = expanded.replace("<sid>", session_id)
        hit = _newest(_glob.glob(expanded))
        if hit:
            return TranscriptRef(path=Path(hit), kind="custom", session_id=session_id)

    # 5. Claude Code projects (HP-3): after the Copilot steps, before giving up.
    hit = _claude_code_hit(session_id, home_s=home_s, platform=platform)
    if hit:
        return TranscriptRef(path=Path(hit), kind="claude-code", session_id=session_id)

    # 6. Codex rollouts (HP-3).
    hit = _codex_hit(session_id, home_s=home_s, platform=platform)
    if hit:
        return TranscriptRef(path=Path(hit), kind="codex", session_id=session_id)

    return None


def read_events(path: Path, start_offset: int) -> tuple[list[dict], int, ReadStats]:
    """Read complete JSONL lines from `start_offset` (byte cursor).

    Returns (events, new_offset, stats). `new_offset` stops at the last `\\n`, so a
    partial trailing line is deferred to the next read. Never raises.
    """
    events: list[dict] = []
    stats = ReadStats()
    path = Path(path)
    try:
        size = path.stat().st_size
    except OSError as exc:
        platforms.log_stderr(f"[mem0-adapter] transcript: cannot stat {path}: {exc}")
        return events, max(0, start_offset), stats

    if start_offset > size:  # file truncated/rotated under us: restart from 0
        platforms.log_stderr(
            f"[mem0-adapter] transcript: cursor {start_offset} > size {size} for {path}; "
            "restarting from 0"
        )
        start_offset = 0

    new_offset = start_offset
    try:
        with path.open("rb") as fh:
            fh.seek(start_offset)
            for raw in fh:
                if not raw.endswith(b"\n"):
                    break  # partial trailing line: defer
                new_offset += len(raw)
                stats.bytes_read += len(raw)
                stats.lines_read += 1
                line = raw.decode("utf-8", errors="replace").strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except ValueError:
                    stats.lines_skipped += 1
                    continue
                if not isinstance(obj, dict):
                    stats.lines_skipped += 1
                    continue
                events.append(obj)
    except OSError as exc:
        platforms.log_stderr(f"[mem0-adapter] transcript: read error on {path}: {exc}")
    return events, new_offset, stats
