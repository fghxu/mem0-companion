"""Shared reopen status for one memory payload (DESIGN §5, SPEC §4.2–§4.4).

Recall and reopening are separate promises: a supported host alone is not
enough — the helper requires a specific registry session row before offering a
resume command, and the archive path must exist on disk. Never fabricate a
command or a path, and never present ``copilot --resume`` as a VS Code IDE
reopen (VS Code has no external chat URI).
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from mem0_adapter import scoping

# A LIST of short steps (SPEC §4.2). No {markdown} placeholder: status_for runs
# during recall, before conversation_open has rendered anything.
UI_STEPS_VSCODE = (
    "Open the Copilot Chat view.",
    "Open the Chat view menu and choose \"Show Chats\".",
    "Select \"{title}\" ({date}).",
)
UI_STEPS_VSCODE_UNTITLED = (
    "Open the Copilot Chat view.",
    "Open the Chat view menu and choose \"Show Chats\".",
    "Select the chat from {date}.",
)
STOP_INSTRUCTION = (
    "Stop: no session provenance exists for this memory. Tell the user it "
    "cannot be reopened. Do not probe VS Code, .copilot, or workspaceStorage "
    "paths; nothing there can be used to reopen it."
)

_ARCHIVE_NAMES = ("events.jsonl", "messages.jsonl")


def _archive_exists(archive_path: str) -> bool:
    """True when the stored archive is a real transcript file, or a capture
    directory (archive/<machine>/<session>/) that actually holds one. Live
    capture stores archive_path as a directory, so a bare directory check is
    not enough — require the transcript inside it."""
    path = Path(archive_path)
    if path.is_file():
        return path.name in _ARCHIVE_NAMES or any(
            path.name == f"{name}.gz" for name in _ARCHIVE_NAMES
        )
    if not path.is_dir():
        return False
    for name in _ARCHIVE_NAMES:
        if (path / name).is_file() or (path / f"{name}.gz").is_file():
            return True
    return False


def status_for(meta: dict, registry: Any = None) -> dict[str, Any]:
    """Return the full SPEC §4.2 reopen contract for one memory payload.

    Precedence is normative (SPEC §4.4): manual session first, then a verified
    CLI command, then an existing archive, then nothing.
    """
    meta = meta or {}
    if str(meta.get("origin") or "").strip().lower() == "dream":
        return {
            "source_harness": "dream", "provenance_quality": "dream",
            "reopen_kind": "none", "reopenable": False, "actionable": False,
            "reopen_command": None, "terminal_cli_resume": None,
            "terminal_cli_only": False, "ui_steps": [], "title": None,
            "archive_path": None, "reopen_reason": "dream-artifact",
            "agent_instruction": (
                "This is synthesized knowledge. Call memory_sources with this memory id "
                "to see the supporting chat sessions."
            ),
        }
    host = str(meta.get("host") or meta.get("source_harness") or "unknown").lower()
    sid = meta.get("session_id")
    quality = meta.get("provenance_quality") or ("metadata-only" if sid else "none")
    session = (
        registry.get_session(meta.get("machine"), sid)
        if (registry and sid) else None
    )
    manual = (session or {}).get("parser") == "manual"
    title = (session or {}).get("title")
    date = str((session or {}).get("session_start")
               or meta.get("session_start") or "")[:10]

    archive = (session or {}).get("archive_path")
    if archive and not _archive_exists(archive):
        archive = None
    terminal = scoping.resume_command(host, sid, verified_only=False) if sid else None
    verified = scoping.command_verified(host)

    reopen_command = terminal_resume = None
    steps: list[str] = []
    reason = None

    if manual:  # 1. a manual note wins over every host branch
        kind, reason = "none", "manual-session"
    else:
        if verified and terminal and host != "vscode" and session:
            kind, reopen_command = "terminal-cli", terminal  # 2. CLI host
        elif archive:
            kind = "archive"                                 # 3. archive
        else:
            kind = "none"                                    # 4. nothing
        if host == "vscode" and session:
            # A true terminal command, never presented as an IDE reopen claim.
            terminal_resume = terminal
            template = UI_STEPS_VSCODE if title else UI_STEPS_VSCODE_UNTITLED
            steps = [s.format(title=title or "", date=date or "unknown date")
                     for s in template]
        if kind == "none":
            if not sid:
                reason = "no-session-id"
            elif not session or host == "unknown":
                reason = "no-archive"
            else:
                reason = "unverified-command"
        elif archive and quality == "message-only":
            reason = "partial-archive"

    actionable = kind != "none"
    return {
        "source_harness": host,
        "provenance_quality": quality,
        "reopen_kind": kind,
        "reopenable": actionable,
        "actionable": actionable,
        "reopen_command": reopen_command,
        "terminal_cli_resume": terminal_resume,
        "terminal_cli_only": bool(reopen_command or terminal_resume),
        "ui_steps": steps,
        "title": title,
        "archive_path": archive,
        "reopen_reason": reason,
        "agent_instruction": None if actionable else STOP_INSTRUCTION,
    }
