"""Install/uninstall logic (DESIGN §17) — the testable core behind install.ps1.

PowerShell drives the flow (params, task registration, elevation), but every decision
that must be correct — hooks rendering, idempotent MCP registration, surgical uninstall,
pre-flight checks — lives here as pure, unit-testable functions. install.ps1 calls
``python -m mem0_adapter.install <subcommand>`` so the same code is exercised by the
conformance harness (TC-INS-*).

The rendered hooks file carries a ``_mem0-adapter`` marker key; uninstall removes the
file ONLY when that marker matches (TC-INS-04/05), so a user's own hooks files are never
touched.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mem0_adapter import platforms

MARKER_KEY = "_mem0-adapter"
MARKER = {"managed_by": "mem0-vscode-copilot-adapter", "version": 1}

TEMPLATE_PATH = Path(__file__).resolve().parent.parent / "hooks" / "hooks.json.template"

# coverage -> (canonical_camel_key, dispatcher_action, timeout_seconds)  (DESIGN §6.1).
# Exactly ONE key per event: registering both the camelCase and the PascalCase spelling
# makes the harness fire every hook twice (R-HST-01).
COVERAGE_EVENTS: dict[str, list[tuple[str, str, int]]] = {
    "minimum": [
        ("sessionStart", "session-start", 6),
        ("agentStop", "stop", 6),
    ],
    # PI-3.9: medium gains sessionEnd, and the stop/end hooks get 6 s for the
    # synchronous archive+index pass (they were 3 s and could not finish it).
    "medium": [
        ("sessionStart", "session-start", 6),
        ("userPromptSubmitted", "user-prompt", 6),
        ("agentStop", "stop", 6),
        ("preCompact", "flush --reason pre-compact", 3),
        ("sessionEnd", "session-end", 6),
    ],
    "full": [
        ("sessionStart", "session-start", 6),
        ("userPromptSubmitted", "user-prompt", 6),
        ("postToolUse", "post-tool-use", 3),
        ("subagentStart", "subagent-start", 3),
        ("subagentStop", "subagent-stop", 3),
        ("agentStop", "stop", 6),
        ("preCompact", "flush --reason pre-compact", 3),
        ("sessionEnd", "session-end", 6),
    ],
}

# Documentation only — NEVER rendered (R-HST-04). The dispatcher still *accepts* these
# spellings in payloads; nothing may ever register them.
LEGACY_SPELLINGS: dict[str, str] = {
    "sessionStart": "SessionStart",
    "userPromptSubmitted": "UserPromptSubmit",
    "agentStop": "Stop",
    "preCompact": "PreCompact",
    "postToolUse": "PostToolUse",
    "subagentStart": "SubagentStart",
    "subagentStop": "SubagentStop",
    "sessionEnd": "SessionEnd",
}


def _log(msg: str) -> None:
    platforms.log_stderr(f"[mem0-adapter] install: {msg}")  # pythonw: no console (§6.4)


# ----------------------------------------------------------------- hooks rendering


def render_hooks(
    python_exe: str,
    dispatcher_path: str,
    coverage: str = "medium",
    *,
    hook_python_mode: str = "auto",
    platform: str | None = None,
    warnings: list[str] | None = None,
    data_dir: str = "",
) -> dict:
    """Render the hooks.json object for the chosen coverage (DESIGN §6.1).

    One camelCase key per event (R-HST-01). On Windows the command uses the sibling
    ``pythonw.exe`` when it exists (R-PYW-01/02); elsewhere the interpreter is unchanged.
    """
    if coverage not in COVERAGE_EVENTS:
        raise ValueError(
            f"unknown hook_coverage {coverage!r}; expected one of "
            f"{sorted(COVERAGE_EVENTS)}"
        )
    events = COVERAGE_EVENTS[coverage]
    hook_py = platforms.hook_python(
        python_exe, mode=hook_python_mode, platform=platform, warnings=warnings
    )
    hooks: dict[str, Any] = {}
    exe = hook_py if " " not in hook_py else f'"{hook_py}"'
    for key, action, timeout in events:
        # F2: the harness identity is explicit in every command so telemetry and
        # configure_harness() agree even when the env override is absent. It never
        # derives a path — the dispatcher always passes data_dir_name from config.
        data_flag = f' --plugin-data-dir "{data_dir}"' if data_dir else ""
        cmd = f'{exe} "{dispatcher_path}" {action} --harness vscode-copilot{data_flag}'
        hooks[key] = [{"hooks": [{"type": "command", "command": cmd, "timeout": timeout}]}]
    # Invariants asserted in code, not only in tests (DESIGN §6.1).
    assert len(hooks) == len(events)
    assert not (set(hooks) & set(LEGACY_SPELLINGS.values()))
    # F4: every action string we render must be one the dispatcher routes.
    from mem0_adapter import dispatcher as _dispatcher

    for _key, action, _timeout in events:
        assert action.split(" ", 1)[0] in _dispatcher.ACTIONS, (
            f"render_hooks: action {action!r} is not in dispatcher.ACTIONS"
        )
    return {
        MARKER_KEY: MARKER,
        "version": 1,
        "hooks": hooks,
    }


def write_hooks_file(target: Path, obj: dict, *, force: bool = False) -> dict:
    """Write the rendered hooks file. Refuse to overwrite a *different* managed file
    without ``force`` (DESIGN §17 step 5). A non-managed file is never overwritten."""
    target = Path(target)
    if target.is_file():
        try:
            existing = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            existing = None
        # A file we cannot read as JSON, or that lacks our marker, is not provably ours:
        # never clobber it, not even with force (TC-HST-07).
        if not isinstance(existing, dict) or MARKER_KEY not in existing:
            return {"status": "refused", "reason": "not-managed",
                    "path": str(target)}  # a user's own file -> never touch
        if existing != obj and not force:
            return {"status": "refused", "reason": "exists-differs",
                    "path": str(target)}
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(obj, indent=2) + "\n", encoding="utf-8")
    return {"status": "written", "path": str(target)}


# ----------------------------------------------------------------- harness targets (DESIGN §10.2)
#
# Actual-host evidence 2026-12-13 (V-01/V-02): Claude Code 2.1.58 reads hooks from
# ``~/.claude/settings.json`` (top-level ``hooks`` object, PascalCase events, matcher
# groups) and user-level MCP servers from ``~/.claude.json`` (``mcpServers``). Codex
# CLI 0.153.4 reads ``notify`` (array of strings) and ``[mcp_servers.<name>]`` tables
# from ``~/.codex/config.toml``.

HARNESS_TARGETS: dict[str, dict[str, str]] = {
    "vscode": {"hooks": ".copilot/hooks/mem0-adapter.json", "mcp": "Code/User/mcp.json"},
    "copilot-cli": {"hooks": ".copilot/hooks/mem0-adapter.json",
                    "mcp": ".copilot/mcp-config.json"},
    "claude-code": {"settings": ".claude/settings.json", "mcp": ".claude.json"},
    "codex": {"config": ".codex/config.toml", "hooks": ".codex/hooks.json"},
}

HARNESS_TARGET_ALIASES = {"vscode-copilot": "vscode"}


def harness_targets(harness: str, *, home: Path, appdata: Path) -> dict[str, Path]:
    """Resolve the per-harness file targets (DESIGN §10.2). Unknown harness -> ValueError."""
    key = str(harness or "").strip().lower()
    key = HARNESS_TARGET_ALIASES.get(key, key)
    if key not in HARNESS_TARGETS:
        raise ValueError(f"unknown harness {harness!r}; expected one of {sorted(HARNESS_TARGETS)}")
    home, appdata = Path(home), Path(appdata)
    out: dict[str, Path] = {}
    for name, rel in HARNESS_TARGETS[key].items():
        base = appdata if rel.startswith("Code/") else home
        out[name] = base.joinpath(*rel.split("/"))
    return out


# ----------------------------------------------------------------- Claude Code hooks (§10.3)

CLAUDE_MARKER_KEY = "_mem0_companion"

# event -> (dispatcher action, timeout). Events verified present in the installed
# Claude Code binary (UserPromptSubmit/Stop/SessionEnd/PostToolUse/PreCompact).
CLAUDE_EVENTS: dict[str, tuple[str, int]] = {
    # HP-5: SessionStart seeds the session context; dispatcher handles it.
    "SessionStart": ("session-start", 6),
    "UserPromptSubmit": ("user-prompt", 6),
    # PI-3.9: 6 s for the synchronous archive/index pass on stop/session-end.
    "Stop": ("stop", 6),
    "SessionEnd": ("session-end", 6),
    "PostToolUse": ("post-tool-use", 3),
    "PreCompact": ("flush --reason pre-compact", 3),
}

CLAUDE_COVERAGE: dict[str, list[str]] = {
    "minimum": ["Stop", "SessionEnd"],
    "medium": ["SessionStart", "UserPromptSubmit", "Stop", "SessionEnd"],
    "full": ["SessionStart", "UserPromptSubmit", "PostToolUse", "PreCompact",
             "Stop", "SessionEnd"],
}


def render_claude_hooks(
    python_exe: str,
    dispatcher_path: str,
    coverage: str = "medium",
    *,
    hook_python_mode: str = "auto",
    platform: str | None = None,
    warnings: list[str] | None = None,
    data_dir: str = "",
) -> dict:
    """Render the managed Claude Code hooks block (DESIGN §10.2/§10.3).

    The block is a *fragment* (``hooks`` + marker) to be merged into settings.json by
    :func:`merge_claude_block` — never a whole-file replacement. The marker records the
    events we manage so uninstall removes exactly them.
    """
    if coverage not in CLAUDE_COVERAGE:
        raise ValueError(
            f"unknown hook_coverage {coverage!r}; expected one of {sorted(CLAUDE_COVERAGE)}"
        )
    events = CLAUDE_COVERAGE[coverage]
    hook_py = platforms.hook_python(
        python_exe, mode=hook_python_mode, platform=platform, warnings=warnings
    )
    exe = hook_py if " " not in hook_py else f'"{hook_py}"'
    data_flag = f' --plugin-data-dir "{data_dir}"' if data_dir else ""
    hooks: dict[str, Any] = {}
    for event in events:
        action, timeout = CLAUDE_EVENTS[event]
        cmd = f'{exe} "{dispatcher_path}" {action} --harness claude-code{data_flag}'
        # Group-level marker (HP-5): surgical removal never depends on the exact
        # dispatcher path wording the operator installed with.
        hooks[event] = [{"_managed_by": "mem0-companion",
                         "hooks": [{"type": "command", "command": cmd,
                                    "timeout": timeout}]}]
    return {
        CLAUDE_MARKER_KEY: {"managed_by": "mem0-companion", "version": 1,
                            "events": sorted(hooks)},
        "hooks": hooks,
    }


def merge_claude_block(settings: dict, block: dict) -> dict:
    """Merge our managed block into a Claude settings object (idempotent).

    Foreign hooks (any event/group we did not create) are preserved untouched; a
    previous managed block is replaced cleanly, so re-install never duplicates.
    """
    data = json.loads(json.dumps(settings))  # deep copy; settings are JSON-shaped
    data = remove_claude_block(data)
    hooks = data.setdefault("hooks", {})
    for event, groups in block["hooks"].items():
        hooks.setdefault(event, []).extend(groups)
    data[CLAUDE_MARKER_KEY] = json.loads(json.dumps(block[CLAUDE_MARKER_KEY]))
    return data


def _is_managed_hook_group(group: Any, *, harness: str) -> bool:
    """True when a hooks-list group is one we manage (HP-5/HP-6).

    Two signals, either is enough: a group-level ``_managed_by`` /
    ``_mem0_companion`` marker, or inner commands that run our dispatcher with
    this harness. Foreign groups on the same event are never matched.
    """
    if not isinstance(group, dict):
        return False
    if str(group.get("_managed_by") or "") == "mem0-companion" or "_mem0_companion" in group:
        return True
    inner = group.get("hooks")
    if not isinstance(inner, list):
        return False
    for hook in inner:
        cmd = str(hook.get("command") or "") if isinstance(hook, dict) else ""
        if "dispatcher.py" in cmd and f"--harness {harness}" in cmd:
            return True
    return False


def _remove_managed_hook_groups(data: dict, *, harness: str) -> dict:
    """Surgical removal shared by Claude settings.json and Codex hooks.json.

    Only groups matching our dispatcher command (or carrying a group-level
    marker) are removed; an event key is deleted only when its list empties.
    """
    hooks = data.get("hooks")
    if isinstance(hooks, dict):
        for event in list(hooks.keys()):
            groups = hooks.get(event)
            if not isinstance(groups, list):
                continue
            kept = [g for g in groups if not _is_managed_hook_group(g, harness=harness)]
            if kept:
                hooks[event] = kept
            else:
                del hooks[event]
        if not hooks:
            data.pop("hooks", None)
    return data


def remove_claude_block(settings: dict) -> dict:
    """Remove exactly our managed groups; leave foreign hooks byte-equal (HP-5)."""
    data = json.loads(json.dumps(settings))
    marker = data.pop(CLAUDE_MARKER_KEY, None)
    if not isinstance(marker, dict):
        return data
    return _remove_managed_hook_groups(data, harness="claude-code")


def detect_claude_conflicts(settings: dict) -> list[str]:
    """Warnings for competing memory plugins in Claude settings (HP-5)."""
    warnings: list[str] = []
    plugins = (settings or {}).get("enabledPlugins") or {}
    if isinstance(plugins, dict) and plugins.get("claude-mem@thedotmack") is True:
        warnings.append(
            "claude-mem plugin (claude-mem@thedotmack) is enabled in Claude "
            "settings; it injects its own session memory and may duplicate or "
            "compete with mem0-companion. Disable it for a single memory surface."
        )
    return warnings


# ----------------------------------------------------------------- Codex config.toml (§10.3)

CODEX_NOTIFY_MARKER = "# mem0-companion:notify"


def _codex_mcp_marker(name: str) -> str:
    return f"# mem0-companion:mcp:{name}"


def render_codex_notify(python_exe: str, dispatcher_path: str,
                        *, hook_python_mode: str = "auto",
                        platform: str | None = None,
                        warnings: list[str] | None = None,
                        data_dir: str = "") -> list[str]:
    """The Codex ``notify`` argv: python dispatcher.py notify --harness codex."""
    hook_py = platforms.hook_python(
        python_exe, mode=hook_python_mode, platform=platform, warnings=warnings
    )
    argv = [hook_py, str(dispatcher_path), "notify", "--harness", "codex"]
    if data_dir:
        argv += ["--plugin-data-dir", str(data_dir)]
    return argv


def _toml_value(v: Any) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return json.dumps(v)
    if isinstance(v, str):
        return json.dumps(v)  # JSON string escaping is valid TOML basic-string syntax
    if isinstance(v, list):
        return "[" + ", ".join(_toml_value(x) for x in v) + "]"
    if isinstance(v, dict):
        return "{ " + ", ".join(f"{k} = {_toml_value(x)}" for k, x in v.items()) + " }"
    raise ValueError(f"cannot render TOML value for {type(v).__name__}")


def _split_toml_lines(text: str) -> list[str]:
    return text.splitlines()


def set_codex_notify(text: str, argv: list[str]) -> str:
    """Set our managed ``notify`` line, replacing only our own (marker-keyed).

    Codex honours exactly one top-level ``notify`` key, and TOML rejects a
    duplicate, so a foreign ``notify`` is never touched or duplicated: the edit is
    refused and the operator adds our argv to their own array (DESIGN §10.3
    refuse/patch policy). Our line is written before the first table header so it
    stays top-level.
    """
    lines = _split_toml_lines(text)
    new_line = "notify = [" + ", ".join(json.dumps(a) for a in argv) + "]"
    in_table = False
    for i, line in enumerate(lines):
        stripped = line.lstrip()
        if stripped.startswith("["):
            in_table = True
        if not in_table and stripped.startswith("notify") and line.strip() != CODEX_NOTIFY_MARKER:
            raise ValueError(
                "config.toml already has a notify hook we do not manage; add this to it "
                "manually: " + new_line
            )
        if line.strip() == CODEX_NOTIFY_MARKER and i + 1 < len(lines) \
                and lines[i + 1].lstrip().startswith("notify"):
            lines[i + 1] = new_line
            return "\n".join(lines) + ("\n" if text.endswith("\n") else "")
    # Insert at the top so the key stays top-level even when the file ends inside
    # a table (appending there would create e.g. projects.notify).
    out = [CODEX_NOTIFY_MARKER, new_line]
    if lines and lines[0].strip():
        out.append("")
    out.extend(lines)
    return "\n".join(out) + ("\n" if text.endswith("\n") or not text else "\n")


def remove_codex_notify(text: str) -> str:
    lines = _split_toml_lines(text)
    out: list[str] = []
    i = 0
    while i < len(lines):
        if lines[i].strip() == CODEX_NOTIFY_MARKER and i + 1 < len(lines) \
                and lines[i + 1].lstrip().startswith("notify"):
            i += 2
            continue
        out.append(lines[i])
        i += 1
    return "\n".join(out) + ("\n" if text.endswith("\n") and out else "")


def set_codex_mcp_server(text: str, name: str, entry: dict) -> str:
    """Idempotently write ``[mcp_servers.<name>]`` with a managed marker above it."""
    marker = _codex_mcp_marker(name)
    cleaned = remove_codex_mcp_server(text, name)
    lines = _split_toml_lines(cleaned)
    if lines and lines[-1].strip():
        lines.append("")
    lines.append(marker)
    lines.append(f"[mcp_servers.{name}]")
    for key, value in entry.items():
        lines.append(f"{key} = {_toml_value(value)}")
    return "\n".join(lines) + "\n"


def remove_codex_mcp_server(text: str, name: str) -> str:
    """Remove only our marked ``[mcp_servers.<name>]`` table; foreign tables untouched."""
    marker = _codex_mcp_marker(name)
    lines = _split_toml_lines(text)
    out: list[str] = []
    i = 0
    while i < len(lines):
        if lines[i].strip() == marker:
            i += 1  # skip marker
            if i < len(lines) and lines[i].lstrip().startswith("["):
                i += 1  # skip our table header
            while i < len(lines) and not lines[i].lstrip().startswith("[") \
                    and lines[i].strip() != marker:
                i += 1  # skip the table body
            continue
        out.append(lines[i])
        i += 1
    result = "\n".join(out)
    return result + "\n" if text.endswith("\n") and result and not result.endswith("\n") else result


# ----------------------------------------------------------------- Codex hooks.json (HP-6)

# event -> (dispatcher action, timeout). Codex CLI reads hooks.json next to
# config.toml (verified against the installed Codex build, recall-fidelity HP-6).
CODEX_EVENTS: dict[str, tuple[str, int]] = {
    "SessionStart": ("session-start", 10),
    "UserPromptSubmit": ("user-prompt", 15),
    "PreCompact": ("flush --reason pre-compact", 10),
    "Stop": ("stop", 15),
}


def render_codex_hooks(
    python_exe: str,
    dispatcher_path: str,
    *,
    hook_python_mode: str = "auto",
    platform: str | None = None,
    warnings: list[str] | None = None,
    data_dir: str = "",
) -> dict:
    """Render the managed Codex hooks.json block (HP-6).

    Same fragment shape as Claude Code (``hooks`` keyed by PascalCase events);
    merged non-destructively by :func:`merge_codex_hooks`.
    """
    hook_py = platforms.hook_python(
        python_exe, mode=hook_python_mode, platform=platform, warnings=warnings
    )
    exe = hook_py if " " not in hook_py else f'"{hook_py}"'
    data_flag = f' --plugin-data-dir "{data_dir}"' if data_dir else ""
    hooks: dict[str, Any] = {}
    for event, (action, timeout) in CODEX_EVENTS.items():
        cmd = f'{exe} "{dispatcher_path}" {action} --harness codex{data_flag}'
        hooks[event] = [{"hooks": [{"type": "command", "command": cmd, "timeout": timeout}]}]
    return {"hooks": hooks}


def merge_codex_hooks(settings: dict, block: dict) -> dict:
    """Merge our managed Codex hook groups; foreign groups preserved (HP-6)."""
    data = json.loads(json.dumps(settings))
    data = _remove_managed_hook_groups(data, harness="codex")
    hooks = data.setdefault("hooks", {})
    for event, groups in block["hooks"].items():
        hooks.setdefault(event, []).extend(json.loads(json.dumps(groups)))
    return data


def remove_codex_hooks(settings: dict) -> dict:
    """Remove only our managed Codex dispatcher groups (HP-6)."""
    data = json.loads(json.dumps(settings))
    return _remove_managed_hook_groups(data, harness="codex")


def set_codex_feature_flag(toml_text: str, key: str = "codex_hooks",
                           value: bool = True) -> str:
    """Ensure ``<key> = true`` under ``[features]`` in config.toml text (HP-6).

    Preserves every other key/table; idempotent; appends the table when absent.
    """
    lines = _split_toml_lines(toml_text)
    rendered = f"{key} = {'true' if value else 'false'}"

    feat_idx = -1
    for i, line in enumerate(lines):
        if line.strip() == "[features]":
            feat_idx = i
            break
    if feat_idx >= 0:
        # scan the [features] table body for the key and the table end
        end = len(lines)
        for i in range(feat_idx + 1, len(lines)):
            s = lines[i].strip()
            if s.startswith("["):
                end = i
                break
            if s.split("=")[0].strip() == key and not s.startswith("#"):
                lines[i] = rendered
                return "\n".join(lines) + ("\n" if toml_text.endswith("\n") or lines else "")
        lines.insert(end, rendered)
        return "\n".join(lines) + ("\n" if toml_text.endswith("\n") or lines else "")

    out = [line for line in lines]
    if out and out[-1].strip():
        out.append("")
    out.extend(["[features]", rendered])
    return "\n".join(out) + "\n"


# ------------------------------------------------- agent instruction blocks (HP-7)

INSTRUCTION_START = "<!-- mem0-companion:start -->"
INSTRUCTION_END = "<!-- mem0-companion:end -->"

# Canonical HP-7 block — keep byte-identical to the fenced block in
# docs/design-and-specs/templates/copilot-instructions-memory.md (checked by tests).
INSTRUCTION_BLOCK = """<!-- mem0-companion:start -->
## Memory tools (`mem0-companion` — the only memory surface)

- Save durable facts with `memory_add`. Pass `content`, and **always pass the
  current workspace path as `cwd` when a workspace is open** — that is how the
  server matches the active chat session. `category` is optional. Never pass a
  `user_id`.
- Pass `verbatim: true` to `memory_add` whenever saving exact commands,
  PowerShell/CLI snippets, multi-step runbooks, or when the user asks to
  remember knowledge verbatim. Attach topic `tags` (or inline `#hashtags`
  outside code blocks) so future searches can filter or boost by tag.
- Search with `memory_search` (supports `tags` and `tag_match: "any" | "all"`).
  Default scope is universal; do not narrow to a project or session unless the
  user asks. When an orientation topic appears in tool output, call
  `memory_search` with that topic's tags and your workspace `cwd`.
- Trace a recalled memory with `memory_sources` to get the source session,
  title, host, workspace, and the reopen contract.
- Search past conversations with `conversation_search`; render one with
  `conversation_open`.
- **Never** invent a `user_id`, session id, archive path, or resume command.
  Identity and provenance are server-side.
- When a tool returns `actionable: false` with an `agent_instruction`, stop and
  tell the user. Do not probe VS Code, `.copilot`, or `workspaceStorage`
  directories.
- Do not use any other memory server (`mem0-local` and its `add_memory` /
  `search_memory` tools). It writes memories without provenance, which makes
  them impossible to trace or reopen.
<!-- mem0-companion:end -->"""


def upsert_instruction_block(path: Path, block: str) -> dict:
    """Idempotently upsert a marker-fenced block at the end of an instructions file.

    Existing content outside the markers is preserved byte-for-byte (HP-7).
    Returns ``{"status": created|appended|unchanged|replaced, "path": ...}``.
    """
    path = Path(path)
    if INSTRUCTION_START not in block or INSTRUCTION_END not in block:
        raise ValueError("block must contain the mem0-companion start/end markers")
    if not path.is_file():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(block.rstrip() + "\n", encoding="utf-8")
        return {"status": "created", "path": str(path)}

    text = path.read_text(encoding="utf-8")
    if INSTRUCTION_START in text and INSTRUCTION_END in text:
        pre, rest = text.split(INSTRUCTION_START, 1)
        old_inner, post = rest.split(INSTRUCTION_END, 1)
        current = INSTRUCTION_START + old_inner + INSTRUCTION_END
        if current.strip() == block.strip():
            return {"status": "unchanged", "path": str(path)}
        tail = ("\n\n" + post.strip() + "\n") if post.strip() else "\n"
        path.write_text(pre.rstrip() + "\n\n" + block.rstrip() + tail,
                        encoding="utf-8")
        return {"status": "replaced", "path": str(path)}

    sep = "" if text.endswith("\n\n") else ("\n" if text.endswith("\n") else "\n\n")
    path.write_text(text + sep + block.rstrip() + "\n", encoding="utf-8")
    return {"status": "appended", "path": str(path)}


def remove_instruction_block(path: Path) -> dict:
    """Remove only the marker-fenced block; leave all other content (HP-7)."""
    path = Path(path)
    if not path.is_file():
        return {"status": "absent", "path": str(path)}
    text = path.read_text(encoding="utf-8")
    if INSTRUCTION_START not in text or INSTRUCTION_END not in text:
        return {"status": "absent", "path": str(path)}
    pre, rest = text.split(INSTRUCTION_START, 1)
    _, post = rest.split(INSTRUCTION_END, 1)
    merged = (pre.rstrip() + "\n\n" + post.strip() + "\n") if post.strip() \
        else (pre.rstrip() + "\n" if pre.strip() else "")
    path.write_text(merged, encoding="utf-8")
    return {"status": "removed", "path": str(path)}


# ----------------------------------------------------------------- scope upgrade policy (§3, Phase 5)


def upgrade_scope(config_path: Path, *, dry_run: bool = False) -> dict:
    """``-UpgradeScope``: legacy installer-default ``repo`` -> ``global`` (DESIGN §3).

    - ``repo`` with NO ``search_scope_source``: the pre-fix installer default — back
      up the file, set ``global``/``default``.
    - ``repo``/``dir``/``mine`` marked ``user`` (or explicit dir/mine): preserved.
    - ``global``/absent: no-op. ``user_id`` is never touched.
    """
    config_path = Path(config_path)
    if not config_path.is_file():
        return {"status": "absent", "path": str(config_path)}
    try:
        data = json.loads(config_path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        return {"status": "error", "reason": f"config.json unparseable: {exc}"}
    if not isinstance(data, dict):
        return {"status": "error", "reason": "config.json is not an object"}
    scope = str(data.get("search_scope") or "").strip().lower()
    source = str(data.get("search_scope_source") or "").strip().lower()
    if scope in ("", "global"):
        return {"status": "noop", "search_scope": scope or "global"}
    if scope == "repo" and source != "user":
        if dry_run:
            return {"status": "would-upgrade", "from": "repo", "to": "global"}
        from datetime import datetime, timezone

        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        backup = config_path.with_name(f"{config_path.name}.{stamp}.bak")
        shutil.copy2(config_path, backup)
        data["search_scope"] = "global"
        data["search_scope_source"] = "default"
        config_path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n",
                               encoding="utf-8")
        return {"status": "upgraded", "from": "repo", "to": "global",
                "backup": str(backup), "path": str(config_path)}
    return {"status": "preserved", "search_scope": scope, "source": source or "explicit"}


# ----------------------------------------------------------------- preflight helpers (§10.4)

HARNESS_BINARIES = {"claude-code": "claude", "codex": "codex"}


def detect_harness_binary(harness: str, *, timeout: int = 15) -> bool:
    """True when the harness CLI answers ``--version`` (DESIGN §10.4). vscode/CLI need no probe."""
    key = HARNESS_TARGET_ALIASES.get(str(harness or "").strip().lower(),
                                     str(harness or "").strip().lower())
    exe = HARNESS_BINARIES.get(key)
    if exe is None:
        return True
    try:
        proc = subprocess.run([exe, "--version"], capture_output=True, timeout=timeout)
        return proc.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


_MEM0_HINT = re.compile(r"mem0", re.IGNORECASE)


def detect_duplicate_engine(harness: str, *, settings: Path | None = None,
                            config: Path | None = None) -> bool:
    """True when a *foreign* mem0 capture engine is registered for this harness (§10.4).

    Our own dispatcher commands (path contains ``mem0_adapter``) never count.
    """
    key = HARNESS_TARGET_ALIASES.get(str(harness or "").strip().lower(),
                                     str(harness or "").strip().lower())
    commands: list[str] = []
    if key == "claude-code" and settings is not None and Path(settings).is_file():
        try:
            data = json.loads(Path(settings).read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            return False
        hooks = data.get("hooks") if isinstance(data, dict) else None
        if isinstance(hooks, dict):
            for groups in hooks.values():
                if isinstance(groups, list):
                    for group in groups:
                        for h in (group or {}).get("hooks") or []:
                            if isinstance(h, dict) and h.get("command"):
                                commands.append(str(h["command"]))
    elif key == "codex" and config is not None and Path(config).is_file():
        try:
            text = Path(config).read_text(encoding="utf-8-sig")
        except OSError:
            return False
        commands = [ln for ln in text.splitlines() if ln.lstrip().startswith("notify")]
    return any(_MEM0_HINT.search(c) and "mem0_adapter" not in c for c in commands)


# ----------------------------------------------------------------- MCP registration


def _servers_key(data: dict) -> str:
    """Pick the server-map key an mcp.json actually uses (Installation-Findings D13).

    VS Code's user-level ``%APPDATA%\\Code\\User\\mcp.json`` uses ``servers`` (that is
    where the existing ``mem0-local`` server lives on this machine); other MCP clients
    use ``mcpServers``. Writing the wrong key silently produces an entry the host never
    reads. An existing key wins; a new file defaults to VS Code's ``servers``.
    """
    for key in ("servers", "mcpServers"):
        if isinstance(data.get(key), dict):
            return key
    return "servers"


def register_mcp(mcp_json_path: Path, server_name: str, server_entry: dict,
                 *, backup: bool = True) -> dict:
    """Idempotently add/replace ``server_name`` in an mcp.json ``mcpServers`` map.

    Never duplicates the entry; leaves every other server (e.g. ``mem0-local``) byte-
    identical in meaning (TC-INS-01/05). Backs up to ``<path>.<server_name>.bak``.
    """
    mcp_json_path = Path(mcp_json_path)
    if mcp_json_path.is_file():
        try:
            data = json.loads(mcp_json_path.read_text(encoding="utf-8"))
        except ValueError as exc:
            return {"status": "error", "reason": f"mcp.json unparseable: {exc}"}
    else:
        data = {}
    key = _servers_key(data)
    servers = data.setdefault(key, {})
    if not isinstance(servers, dict):
        return {"status": "error", "reason": f"{key} is not an object"}

    changed = servers.get(server_name) != server_entry
    if backup and mcp_json_path.is_file():
        shutil.copy2(mcp_json_path, mcp_json_path.with_suffix(
            mcp_json_path.suffix + f".{server_name}.bak"))
    servers[server_name] = server_entry
    mcp_json_path.parent.mkdir(parents=True, exist_ok=True)
    mcp_json_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return {"status": "added" if changed else "unchanged", "path": str(mcp_json_path)}


# ----------------------------------------------------------------- MCP surface (PI-1)

# Every MCP config file the host might read, in priority order (G-5). The
# installer used to write only %APPDATA%\Code\User\mcp.json while the live tools
# came from ~/.copilot/mcp-config.json.
MCP_CANDIDATES: dict[str, tuple[str, ...]] = {
    "vscode": (".copilot/mcp-config.json", "Code/User/mcp.json"),
    "copilot-cli": (".copilot/mcp-config.json",),
}

# The only mem0-local tools that may stay enabled: reads and edits, never a
# create or a search (D-PI-01 — a second writer bypasses provenance).
LOCAL_CRUD_ALLOWLIST = ["list_memories", "update_memory", "delete_memory"]

LOCAL_SERVER_NAME = "mem0-local"


@dataclass
class MCPResolution:
    harness: str
    candidates: list[Path]
    effective: list[Path]
    reason: str


def _candidate_path(rel: str, *, home: Path, appdata: Path) -> Path:
    base = appdata if rel.startswith("Code/") else home
    return base.joinpath(*rel.split("/"))


def resolve_mcp_configs(
    harness: str,
    *,
    home: Path,
    appdata: Path,
    server_name: str = "mem0-companion",
    exists=None,
) -> MCPResolution:
    """Which MCP config file(s) to write (PI-1.6).

    (a) every existing candidate that already contains our server, else
    (b) every existing candidate, else (c) the harness default. ``effective``
    never contains a path that does not exist — except in the default case, where
    the file is the one we are about to create.
    """
    key = str(harness or "").strip().lower()
    key = HARNESS_TARGET_ALIASES.get(key, key)
    if key not in MCP_CANDIDATES:
        raise ValueError(f"unknown harness {harness!r}; "
                         f"expected one of {sorted(MCP_CANDIDATES)}")
    home, appdata = Path(home), Path(appdata)
    probe = exists or Path.exists
    candidates = [_candidate_path(rel, home=home, appdata=appdata)
                  for rel in MCP_CANDIDATES[key]]
    present = [p for p in candidates if probe(p)]
    with_server = [p for p in present if _file_has_server(p, server_name)]
    if with_server:
        return MCPResolution(key, candidates, with_server, "existing-server")
    if present:
        return MCPResolution(key, candidates, present, "existing-file")
    default = harness_targets(key, home=home, appdata=appdata)["mcp"]
    return MCPResolution(key, candidates, [default], "default")


def _file_has_server(path: Path, server_name: str) -> bool:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return False
    if not isinstance(data, dict):
        return False
    servers = data.get(_servers_key(data))
    return isinstance(servers, dict) and server_name in servers


def apply_memory_surface(
    path: Path,
    server_entry: dict,
    *,
    server_name: str = "mem0-companion",
    disable_local: str = "allowlist",
    keep_local: bool = False,
    backup: bool = True,
) -> dict:
    """Register the companion and neutralise ``mem0-local`` in one file (PI-1.2–1.5).

    Every other server and every other key is left untouched, and the operation is
    idempotent, so a re-install never duplicates or drifts.
    """
    path = Path(path)
    if disable_local not in ("allowlist", "remove", "keep"):
        raise ValueError(f"unknown disable_local {disable_local!r}; "
                         "expected 'allowlist', 'remove' or 'keep'")
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
        except ValueError as exc:
            return {"status": "error", "reason": f"mcp.json unparseable: {exc}"}
        if not isinstance(data, dict):
            return {"status": "error", "reason": "mcp.json is not an object"}
    else:
        data = {}
    key = _servers_key(data)
    servers = data.setdefault(key, {})
    if not isinstance(servers, dict):
        return {"status": "error", "reason": f"{key} is not an object"}

    backups: list[str] = []
    if keep_local or disable_local == "keep":
        disabled_local = "kept"
    elif LOCAL_SERVER_NAME not in servers:
        disabled_local = "absent"
    elif disable_local == "remove":
        if backup and path.is_file():
            bak = path.with_suffix(path.suffix + f".bak-{_utc_stamp()}")
            shutil.copy2(path, bak)
            backups.append(str(bak))
        servers.pop(LOCAL_SERVER_NAME, None)
        disabled_local = "removed"
    else:
        servers[LOCAL_SERVER_NAME] = {**servers[LOCAL_SERVER_NAME],
                                      "tools": list(LOCAL_CRUD_ALLOWLIST)}
        disabled_local = "allowlisted"

    before = servers.get(server_name)
    status = "unchanged" if before == server_entry else ("updated" if before else "added")
    if status == "unchanged" and disabled_local in ("absent", "kept"):
        return {"status": status, "path": str(path),
                "disabled_local": disabled_local, "backups": backups}
    servers[server_name] = server_entry
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return {"status": status, "path": str(path),
            "disabled_local": disabled_local, "backups": backups}


def restore_memory_surface(
    path: Path,
    *,
    server_name: str = "mem0-companion",
) -> dict:
    """Uninstall half of :func:`apply_memory_surface` (PI-1.5).

    Removes only our entry, and re-enables ``mem0-local``'s write tools only when
    they are exactly the allowlist we wrote — a user's own tool list is never
    guessed at. ``mem0-local`` itself is never deleted, and a removal is never
    undone (the backup path is named in the install report instead).
    """
    path = Path(path)
    if not path.is_file():
        return {"status": "absent", "path": str(path), "restored_local_tools": False}
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except ValueError as exc:
        return {"status": "error", "reason": f"mcp.json unparseable: {exc}"}
    if not isinstance(data, dict):
        return {"status": "error", "reason": "mcp.json is not an object"}
    servers = data.get(_servers_key(data))
    if not isinstance(servers, dict):
        return {"status": "absent", "path": str(path), "restored_local_tools": False}

    changed = servers.pop(server_name, None) is not None
    local = servers.get(LOCAL_SERVER_NAME)
    restored_local = (
        isinstance(local, dict)
        and list(local.get("tools") or []) == LOCAL_CRUD_ALLOWLIST
    )
    if restored_local:
        local["tools"] = ["*"]
        changed = True
    if changed:
        path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return {"status": "restored" if changed else "absent", "path": str(path),
            "restored_local_tools": restored_local}


def _utc_stamp() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def unregister_mcp(mcp_json_path: Path, server_name: str) -> dict:
    """Remove only ``server_name`` from mcp.json; leave other servers untouched."""
    mcp_json_path = Path(mcp_json_path)
    if not mcp_json_path.is_file():
        return {"status": "absent"}
    try:
        data = json.loads(mcp_json_path.read_text(encoding="utf-8"))
    except ValueError as exc:
        return {"status": "error", "reason": f"mcp.json unparseable: {exc}"}
    servers = data.get(_servers_key(data)) or {}
    removed = servers.pop(server_name, None) is not None
    if removed:
        mcp_json_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return {"status": "removed" if removed else "absent"}


# ----------------------------------------------------------------- config write

# EC-6: keys a brand-new sibling harness dir inherits from the primary data dir.
SHARED_HARNESS_KEYS = ("stack_topology", "llm", "user_id")


def _seed_from_base_data_dir(data_dir: Path,
                             base_data_dir: Path | str | None) -> dict[str, Any]:
    """Inherit shared topology/LLM/identity keys from the primary data dir (EC-6).

    Never copies host/source_agent/machine_id/data_dir/registry_path. Missing,
    unreadable, non-dict, or same-dir config files yield {} (silent fallback).
    """
    if not base_data_dir:
        return {}
    try:
        base = Path(base_data_dir)
        if base.resolve() == Path(data_dir).resolve():
            return {}
        cfg_file = base / "config.json"
        if not cfg_file.is_file():
            return {}
        raw = json.loads(cfg_file.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    seed = {k: raw[k] for k in SHARED_HARNESS_KEYS if k in raw}
    return json.loads(json.dumps(seed))  # deep copy; JSON-shaped values only


def write_config(data_dir: Path, params: dict, *,
                 base_data_dir: Path | str | None = None) -> dict:
    """Write ``<data_dir>\\config.json`` from install params (DESIGN §17 step 4).

    Existing keys are preserved and params win, so hand-added settings the installer
    knows nothing about (``stack_topology``, a tuned ``top_k``) survive a re-install
    instead of being silently reset.

    EC-6: when ``base_data_dir`` names a *different* configured data dir, a
    brand-new sibling harness inherits the shared ``SHARED_HARNESS_KEYS`` from
    it (merge order: base seed -> existing sibling config -> params).
    """
    data_dir = Path(data_dir)
    is_new_config = not (data_dir / "config.json").exists()
    data_dir.mkdir(parents=True, exist_ok=True)
    path = data_dir / "config.json"
    merged: dict = _seed_from_base_data_dir(data_dir, base_data_dir)
    if is_new_config and data_dir.name in (
        "vscode-copilot-plugin", "claude-code-plugin", "codex-plugin"
    ):
        merged.update({
            "warm_bridge": True,
            "bridge_spawn_wait_seconds": 0,
            "bridge_port": {
                "vscode-copilot-plugin": 8791,
                "claude-code-plugin": 8792,
                "codex-plugin": 8793,
            }[data_dir.name],
        })
    if path.exists():
        try:
            existing = json.loads(path.read_text(encoding="utf-8-sig"))
            if isinstance(existing, dict):
                from mem0_adapter import config as _config  # lazy import

                merged = _config._deep_merge(merged, existing)
        except (OSError, ValueError):
            pass  # corrupt file: fall back to base seed + params
    llm_params = params.get("llm")
    if isinstance(llm_params, dict):
        from mem0_adapter import config as _config  # lazy import

        llm_params = {key: value for key, value in llm_params.items() if value not in (None, "")}
        merged["llm"] = _config._deep_merge(merged.get("llm", {}), llm_params)
        if llm_params.get("api_key_env"):
            merged["llm"].pop("api_key", None)
        params = {key: value for key, value in params.items() if key != "llm"}
    merged.update(params)
    path.write_text(json.dumps(merged, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return {"status": "written", "path": str(path)}


# ----------------------------------------------------------------- hook self-test (DESIGN §6.8)


def _parses_as_json_object(text: str) -> bool:
    """True when ``text`` is exactly one JSON object (the recall output contract)."""
    try:
        return isinstance(json.loads(text), dict)
    except (ValueError, TypeError):
        return False


def self_test_hook(hook_python_exe: str, dispatcher: Path | str, timeout: int = 10) -> dict:
    """Prove a real hook round-trip through the interpreter we are about to register.

    ``capture_output=True`` gives the child real pipes, which is exactly what the harness
    does — this is what proves stdin/stdout survive ``pythonw``. Returns a verdict dict
    (never raises) so the installer can abort and print the captured stderr; otherwise a
    ``pythonw`` startup error would stay invisible forever (R-PYW-05).
    """
    payload = {
        "hook_event_name": "SessionStart",
        "session_id": "install-self-test",
        "cwd": os.getcwd(),
        "prompt": "",
    }
    verdict: dict[str, Any] = {"ok": False, "exit": None, "stdout": "", "stderr": "", "error": ""}
    # F8 (RC-9): the self-test must never touch the real evidence DB. Run the
    # child against a throwaway data dir with its own user id, and delete the
    # dir even when the child fails or cannot be launched (S802).
    temp_dir = tempfile.mkdtemp(prefix="mem0-selftest-")
    env = os.environ.copy()
    env["MEM0_CODE_DATA_DIR"] = temp_dir
    env["MEM0_USER_ID"] = "install-self-test"
    verdict["temp_dir"] = temp_dir
    try:
        try:
            proc = subprocess.run(
                [str(hook_python_exe), str(dispatcher), "session-start"],
                input=json.dumps(payload).encode("utf-8"),
                capture_output=True,
                timeout=timeout,
                env=env,
            )
        except FileNotFoundError as exc:
            verdict["error"] = f"interpreter not found: {exc}"
            return verdict
        except subprocess.TimeoutExpired:
            verdict["error"] = f"self-test timed out after {timeout}s"
            return verdict
        except OSError as exc:
            verdict["error"] = f"cannot launch {hook_python_exe}: {exc}"
            return verdict
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)
        verdict["temp_cleaned"] = not Path(temp_dir).exists()

    out = proc.stdout.decode("utf-8", "replace").strip()
    err = proc.stderr.decode("utf-8", "replace")
    verdict.update(
        exit=proc.returncode,
        stdout=out[:400],
        stderr=err[:400],
        ok=proc.returncode == 0 and (out == "" or _parses_as_json_object(out)),
    )
    return verdict


def install_gate_ok(checks: list[tuple[str, bool]]) -> bool:
    """False when any named gate failed — the installer aborts on False (R-PYW-05)."""
    return all(ok for _name, ok in checks)


# ----------------------------------------------------------------- pre-flight


def pre_flight(*, qdrant_ok: bool, llm_ok: bool, venv_import_ok: bool,
               hooks_dir_ok: bool, vendor_check_ok: bool | None = True,
               llm_required: bool = True) -> dict:
    """Aggregate pre-flight results. Any hard failure -> ok=False (install aborts before
    writing anything, TC-INS-02). ``llm_required=False`` lets an LLM-down env proceed
    (recall/capture degrade gracefully; only extraction is unavailable)."""
    checks = {
        "qdrant": qdrant_ok,
        "llm": llm_ok,
        "venv_import": venv_import_ok,
        "hooks_dir": hooks_dir_ok,
    }
    if vendor_check_ok is not None:
        checks["vendor_check"] = vendor_check_ok
    hard = [k for k, v in checks.items()
            if not v and not (k == "llm" and not llm_required)]
    return {"ok": not hard, "checks": checks, "failed": hard}


# ----------------------------------------------------------------- install-state


def write_install_state(data_dir: Path, *, version: str, params: dict) -> dict:
    path = Path(data_dir) / "install-state.json"
    from datetime import datetime, timezone

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "version": version,
        "installed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "params": params,
    }, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return {"status": "written", "path": str(path)}


# ----------------------------------------------------------------- uninstall


def uninstall(*, hooks_file: Path, mcp_json: Path, server_name: str = "mem0-companion",
              data_dir: Path | None = None, purge_data: bool = False,
              settings: Path | None = None, config_toml: Path | None = None,
              codex_hooks: Path | None = None) -> dict:
    """Remove exactly what install wrote (DESIGN §17/§10.5). Never touches the data
    dir unless ``purge_data`` (which still requires an explicit confirmation
    upstream). ``settings`` is the Claude Code settings.json managed-block target;
    ``config_toml`` is the Codex notify/MCP target — a harness install passes at
    most one of them alongside the vscode-form hooks/mcp pair."""
    result: dict[str, Any] = {"removed": [], "skipped": []}

    hooks_file = Path(hooks_file)
    if hooks_file.is_file():
        try:
            obj = json.loads(hooks_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            obj = None
        if obj is not None and obj.get(MARKER_KEY) == MARKER:
            hooks_file.unlink()
            result["removed"].append(str(hooks_file))
        else:
            result["skipped"].append({"path": str(hooks_file), "reason": "not-managed"})

    if settings is not None:
        settings = Path(settings)
        if settings.is_file():
            try:
                data = json.loads(settings.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError):
                data = None
            if isinstance(data, dict) and CLAUDE_MARKER_KEY in data:
                out = remove_claude_block(data)
                settings.write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")
                result["removed"].append(str(settings))
                result["status"] = "removed"
            else:
                result["skipped"].append({"path": str(settings), "reason": "not-managed"})
                result["status"] = "skipped"
        else:
            result["status"] = "absent"
    elif config_toml is not None:
        config_toml = Path(config_toml)
        if config_toml.is_file():
            text = config_toml.read_text(encoding="utf-8-sig")
            new = remove_codex_notify(text)
            new = remove_codex_mcp_server(new, server_name)
            config_toml.write_text(new, encoding="utf-8")
            result["removed"].append(str(config_toml))
            result["status"] = "removed"
        else:
            result["status"] = "absent"
    if codex_hooks is not None:
        # HP-6: strip our managed groups from <CODEX_DIR>/hooks.json.
        codex_hooks = Path(codex_hooks)
        if codex_hooks.is_file():
            try:
                data = json.loads(codex_hooks.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError):
                data = None
            if isinstance(data, dict):
                out = remove_codex_hooks(data)
                codex_hooks.write_text(json.dumps(out, indent=2) + "\n",
                                       encoding="utf-8")
                result["removed"].append(str(codex_hooks))
            else:
                result["skipped"].append({"path": str(codex_hooks),
                                          "reason": "unparseable"})
    else:
        result["status"] = ("removed" if result["removed"]
                            else ("skipped" if result["skipped"] else "noop"))

    r = unregister_mcp(mcp_json, server_name)
    result["mcp"] = r

    if data_dir is not None and purge_data:
        shutil.rmtree(Path(data_dir), ignore_errors=True)
        result["removed"].append(str(data_dir))
    elif data_dir is not None:
        result["skipped"].append({"path": str(data_dir), "reason": "data-preserved"})
    return result


# ----------------------------------------------------------------- CLI (drives install.ps1)


def _bool(v: str) -> bool:
    return str(v).strip().lower() in ("1", "true", "yes", "y", "on")


# Names a local stack conventionally uses for "give me a configured Memory".
_FACTORY_FN_NAMES = ("get_memory", "build_memory", "make_memory", "get_mem0")


def scan_stack_factories(mem0_install: Path | str) -> list[dict[str, Any]]:
    """Find ``module:function`` candidates that look like mem0 Memory factories.

    The bootstrap that builds a configured ``Memory`` is not part of mem0 itself —
    each local stack ships its own file under its own name. Scanning the stack root
    lets the installer discover it instead of assuming one machine's layout.
    """
    import ast

    root = Path(mem0_install)
    found: list[dict[str, Any]] = []
    if not root.is_dir():
        return found
    for py in sorted(root.glob("*.py")):
        try:
            tree = ast.parse(py.read_text(encoding="utf-8-sig"))
        except (OSError, SyntaxError, ValueError):
            continue
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in _FACTORY_FN_NAMES:
                found.append({"spec": f"{py.stem}:{node.name}", "file": str(py),
                              "line": node.lineno})
    return found


def probe_stack(*, mem0_install: Path | str, factory: str) -> dict[str, Any]:
    """Verify the configured factory imports, else report what the stack offers.

    Runs inside the stack venv with the stack root importable, so it answers the
    question the adapter actually asks at runtime: can I build a Memory here?
    """
    import importlib
    import os
    import sys

    root = str(mem0_install)
    if root and os.path.isdir(root) and root not in sys.path:
        sys.path.insert(0, root)

    module_name, _, func_name = str(factory or "").partition(":")
    func_name = func_name or "get_memory"
    error = ""
    if module_name:
        try:
            module = importlib.import_module(module_name)
            target = getattr(module, func_name, None)
            if callable(target):
                return {"ok": True, "factory": f"{module_name}:{func_name}",
                        "candidates": []}
            error = f"module {module_name!r} has no callable {func_name!r}"
        except Exception as exc:  # noqa: BLE001 - report, never crash the installer
            error = f"{type(exc).__name__}: {exc}"
    else:
        error = "no factory configured"

    return {"ok": False, "factory": factory, "error": error,
            "candidates": [c["spec"] for c in scan_stack_factories(root)]}


def _json_arg(inline: str | None, path: str | None) -> Any:
    """Resolve a JSON argument given inline or via a file.

    The *-file forms exist because Windows PowerShell 5.1 strips the double quotes
    out of a JSON argument on its way to a native command (and pwsh 7 needs the
    opposite escaping), so no inline spelling is portable across both shells
    (Installation-Findings D12).
    """
    if path:
        # utf-8-sig: tolerate a BOM if a hand-written file carries one.
        return json.loads(Path(path).read_text(encoding="utf-8-sig"))
    if inline is None:
        raise ValueError("need either the inline JSON argument or its --*-file form")
    return json.loads(inline)


def main(argv: list[str] | None = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(prog="mem0_adapter install")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("pre-flight")
    p.add_argument("--qdrant"); p.add_argument("--llm"); p.add_argument("--venv")
    p.add_argument("--hooks-dir"); p.add_argument("--vendor")
    p.add_argument("--skip-vendor-check", action="store_true")
    p.add_argument("--llm-required", default="true")

    p = sub.add_parser("probe-stack")
    p.add_argument("--mem0-install", required=True); p.add_argument("--factory", default="")

    p = sub.add_parser("scan-stack")
    p.add_argument("--mem0-install", required=True)

    p = sub.add_parser("render-write")
    p.add_argument("--python", required=True); p.add_argument("--dispatcher", required=True)
    p.add_argument("--coverage", default="medium"); p.add_argument("--target", required=True)
    p.add_argument("--force", default="false")
    p.add_argument("--harness", default="vscode")
    p.add_argument("--data-dir", default="", help="route hooks via --plugin-data-dir (per-harness data dirs)")
    p.add_argument("--hook-python", default="auto", choices=list(platforms.HOOK_PYTHON_MODES))

    p = sub.add_parser("harness-targets")
    p.add_argument("--harness", required=True); p.add_argument("--home", required=True)
    p.add_argument("--appdata", required=True)

    p = sub.add_parser("remove-hooks")
    p.add_argument("--target", required=True); p.add_argument("--harness", required=True)

    p = sub.add_parser("detect")
    p.add_argument("--harness", required=True)
    p.add_argument("--settings"); p.add_argument("--config")

    p = sub.add_parser("upgrade-scope")
    p.add_argument("--config", required=True); p.add_argument("--dry-run", default="false")

    p = sub.add_parser("register-mcp")
    p.add_argument("--mcp-json", required=True); p.add_argument("--name", required=True)
    p.add_argument("--harness", default="vscode")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--entry"); g.add_argument("--entry-file")

    p = sub.add_parser("unregister-mcp")
    p.add_argument("--mcp-json", required=True); p.add_argument("--name", required=True)
    p.add_argument("--harness", default="vscode")

    p = sub.add_parser("resolve-mcp")
    p.add_argument("--harness", required=True); p.add_argument("--home", required=True)
    p.add_argument("--appdata", required=True)
    p.add_argument("--name", default="mem0-companion")

    p = sub.add_parser("apply-surface")
    p.add_argument("--mcp-json", required=True)
    p.add_argument("--name", default="mem0-companion")
    p.add_argument("--disable-local", default="allowlist",
                   choices=["allowlist", "remove", "keep"])
    p.add_argument("--keep-local", default="false")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--entry"); g.add_argument("--entry-file")

    p = sub.add_parser("restore-surface")
    p.add_argument("--mcp-json", required=True); p.add_argument("--name", default="mem0-companion")

    p = sub.add_parser("set-notify")
    p.add_argument("--config", required=True)
    p.add_argument("--python", required=True); p.add_argument("--dispatcher", required=True)
    p.add_argument("--data-dir", default="")
    p.add_argument("--hook-python", default="auto", choices=list(platforms.HOOK_PYTHON_MODES))

    p = sub.add_parser("remove-notify")
    p.add_argument("--config", required=True)

    p = sub.add_parser("set-mcp-toml")
    p.add_argument("--config", required=True); p.add_argument("--name", required=True)
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--entry"); g.add_argument("--entry-file")

    p = sub.add_parser("remove-mcp-toml")
    p.add_argument("--config", required=True); p.add_argument("--name", required=True)

    p = sub.add_parser("write-config")
    p.add_argument("--data-dir", required=True)
    p.add_argument("--base-data-dir", default="")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--params"); g.add_argument("--params-file")

    p = sub.add_parser("write-state")
    p.add_argument("--data-dir", required=True); p.add_argument("--version", required=True)
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--params"); g.add_argument("--params-file")

    p = sub.add_parser("uninstall")
    p.add_argument("--hooks-file", required=True); p.add_argument("--mcp-json", required=True)
    p.add_argument("--name", default="mem0-companion")
    p.add_argument("--data-dir"); p.add_argument("--purge-data", default="false")
    p.add_argument("--settings", help="Claude Code settings.json (managed-block removal)")
    p.add_argument("--config-toml", help="Codex config.toml (notify/MCP removal)")
    p.add_argument("--codex-hooks", help="Codex hooks.json (managed-group removal)")

    p = sub.add_parser("set-codex-features")
    p.add_argument("--config", required=True)
    p.add_argument("--key", default="codex_hooks")

    p = sub.add_parser("upsert-instruction")
    p.add_argument("--path", required=True,
                   help="Instructions file (CLAUDE.md / AGENTS.md / copilot-instructions.md)")

    p = sub.add_parser("remove-instruction")
    p.add_argument("--path", required=True)

    args = ap.parse_args(argv)

    if args.cmd == "pre-flight":
        res = pre_flight(qdrant_ok=_bool(args.qdrant), llm_ok=_bool(args.llm),
                         venv_import_ok=_bool(args.venv), hooks_dir_ok=_bool(args.hooks_dir),
                         vendor_check_ok=None if args.skip_vendor_check else _bool(args.vendor),
                         llm_required=_bool(args.llm_required))
    elif args.cmd == "probe-stack":
        res = probe_stack(mem0_install=args.mem0_install, factory=args.factory)
    elif args.cmd == "scan-stack":
        res = {"candidates": [c["spec"] for c in scan_stack_factories(args.mem0_install)]}
    elif args.cmd == "render-write":
        warnings: list[str] = []
        harness = HARNESS_TARGET_ALIASES.get(args.harness.lower(), args.harness.lower())
        if harness == "claude-code":
            # Managed-block merge into settings.json (DESIGN §10.3): never a
            # whole-file replacement; a file we cannot parse is never touched.
            target = Path(args.target)
            try:
                settings = (json.loads(target.read_text(encoding="utf-8-sig"))
                            if target.is_file() else {})
            except (OSError, ValueError):
                res = {"status": "refused", "reason": "settings-unparseable",
                       "path": str(target)}
            else:
                if not isinstance(settings, dict):
                    res = {"status": "refused", "reason": "settings-not-an-object",
                           "path": str(target)}
                else:
                    block = render_claude_hooks(
                        args.python, args.dispatcher, coverage=args.coverage,
                        hook_python_mode=args.hook_python, warnings=warnings,
                        data_dir=args.data_dir)
                    merged = merge_claude_block(settings, block)
                    if target.is_file():
                        shutil.copy2(target, target.with_name(
                            target.name + ".mem0-companion.bak"))
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text(json.dumps(merged, indent=2) + "\n",
                                      encoding="utf-8")
                    res = {"status": "written", "path": str(target)}
                    res["hook_python_resolved"] = platforms.hook_python(
                        args.python, mode=args.hook_python)
                    if warnings:
                        res["warnings"] = warnings
        elif harness == "codex":
            # HP-6: merge our managed groups into <CODEX_DIR>/hooks.json.
            target = Path(args.target)
            try:
                settings = (json.loads(target.read_text(encoding="utf-8-sig"))
                            if target.is_file() else {})
            except (OSError, ValueError):
                res = {"status": "refused", "reason": "hooks-unparseable",
                       "path": str(target)}
            else:
                if not isinstance(settings, dict):
                    res = {"status": "refused", "reason": "hooks-not-an-object",
                           "path": str(target)}
                else:
                    block = render_codex_hooks(
                        args.python, args.dispatcher,
                        hook_python_mode=args.hook_python, warnings=warnings,
                        data_dir=args.data_dir)
                    merged = merge_codex_hooks(settings, block)
                    if target.is_file():
                        shutil.copy2(target, target.with_name(
                            target.name + ".mem0-companion.bak"))
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text(json.dumps(merged, indent=2) + "\n",
                                      encoding="utf-8")
                    res = {"status": "written", "path": str(target)}
                    res["hook_python_resolved"] = platforms.hook_python(
                        args.python, mode=args.hook_python)
                    if warnings:
                        res["warnings"] = warnings
        else:
            obj = render_hooks(
                args.python, args.dispatcher, coverage=args.coverage,
                hook_python_mode=args.hook_python, warnings=warnings,
                data_dir=args.data_dir,
            )
            res = write_hooks_file(Path(args.target), obj, force=_bool(args.force))
            # Print the resolved interpreter so a support engineer can see it without
            # guessing (DESIGN §6.3).
            res["hook_python_resolved"] = platforms.hook_python(
                args.python, mode=args.hook_python
            )
            if warnings:
                res["warnings"] = warnings
    elif args.cmd == "harness-targets":
        res = {k: str(v) for k, v in harness_targets(
            args.harness, home=Path(args.home), appdata=Path(args.appdata)).items()}
    elif args.cmd == "remove-hooks":
        target = Path(args.target)
        harness = HARNESS_TARGET_ALIASES.get(args.harness.lower(), args.harness.lower())
        if harness not in ("claude-code", "codex"):
            res = {"status": "error",
                   "reason": f"remove-hooks supports claude-code/codex only, got {args.harness!r}"}
        elif not target.is_file():
            res = {"status": "absent", "path": str(target)}
        else:
            try:
                settings = json.loads(target.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError) as exc:
                res = {"status": "error", "reason": f"settings unparseable: {exc}"}
            else:
                if not isinstance(settings, dict):
                    res = {"status": "skipped", "reason": "not-managed", "path": str(target)}
                elif harness == "codex":
                    out = remove_codex_hooks(settings)
                    target.write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")
                    res = {"status": "removed", "path": str(target)}
                elif CLAUDE_MARKER_KEY not in settings:
                    res = {"status": "skipped", "reason": "not-managed", "path": str(target)}
                else:
                    out = remove_claude_block(settings)
                    target.write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")
                    res = {"status": "removed", "path": str(target)}
    elif args.cmd == "set-codex-features":
        target = Path(args.config)
        try:
            text = target.read_text(encoding="utf-8-sig") if target.is_file() else ""
        except (OSError, ValueError) as exc:
            res = {"status": "error", "reason": f"config unreadable: {exc}"}
        else:
            new = set_codex_feature_flag(text, key=args.key)
            if new != text:
                if target.is_file():
                    shutil.copy2(target, target.with_name(
                        target.name + ".mem0-companion.bak"))
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(new, encoding="utf-8")
                res = {"status": "written", "path": str(target)}
            else:
                res = {"status": "unchanged", "path": str(target)}
    elif args.cmd == "upsert-instruction":
        res = upsert_instruction_block(Path(args.path), INSTRUCTION_BLOCK)
    elif args.cmd == "remove-instruction":
        res = remove_instruction_block(Path(args.path))
    elif args.cmd == "detect":
        res = {
            "harness": args.harness,
            "binary": detect_harness_binary(args.harness),
            "duplicate_engine": detect_duplicate_engine(
                args.harness,
                settings=Path(args.settings) if args.settings else None,
                config=Path(args.config) if args.config else None),
        }
        if args.settings and Path(args.settings).is_file():
            try:
                settings_data = json.loads(
                    Path(args.settings).read_text(encoding="utf-8-sig"))
            except (OSError, ValueError):
                settings_data = {}
            if isinstance(settings_data, dict):
                res["conflicts"] = detect_claude_conflicts(settings_data)
    elif args.cmd == "upgrade-scope":
        res = upgrade_scope(Path(args.config), dry_run=_bool(args.dry_run))
    elif args.cmd == "register-mcp":
        harness = HARNESS_TARGET_ALIASES.get(args.harness.lower(), args.harness.lower())
        if harness == "codex":
            res = {"status": "error",
                   "reason": "codex MCP registration uses set-mcp-toml (config.toml), not --mcp-json"}
        else:
            res = register_mcp(Path(args.mcp_json), args.name,
                               _json_arg(args.entry, args.entry_file))
    elif args.cmd == "unregister-mcp":
        res = unregister_mcp(Path(args.mcp_json), args.name)
    elif args.cmd == "resolve-mcp":
        resolution = resolve_mcp_configs(args.harness, home=Path(args.home),
                                         appdata=Path(args.appdata),
                                         server_name=args.name)
        res = {"harness": resolution.harness, "reason": resolution.reason,
               "candidates": [str(p) for p in resolution.candidates],
               "effective": [str(p) for p in resolution.effective]}
    elif args.cmd == "apply-surface":
        res = apply_memory_surface(
            Path(args.mcp_json), _json_arg(args.entry, args.entry_file),
            server_name=args.name, disable_local=args.disable_local,
            keep_local=_bool(args.keep_local))
    elif args.cmd == "restore-surface":
        res = restore_memory_surface(Path(args.mcp_json), server_name=args.name)
    elif args.cmd == "set-notify":
        cfg_path = Path(args.config)
        text = cfg_path.read_text(encoding="utf-8-sig") if cfg_path.is_file() else ""
        argv = render_codex_notify(args.python, args.dispatcher,
                                   hook_python_mode=args.hook_python,
                                   data_dir=args.data_dir)
        try:
            new_text = set_codex_notify(text, argv)
        except ValueError as exc:
            res = {"status": "refused", "reason": str(exc)}
        else:
            if cfg_path.is_file():
                shutil.copy2(cfg_path, cfg_path.with_name(cfg_path.name + ".mem0-companion.bak"))
            cfg_path.parent.mkdir(parents=True, exist_ok=True)
            cfg_path.write_text(new_text, encoding="utf-8")
            res = {"status": "written", "path": str(cfg_path), "notify": argv}
    elif args.cmd == "remove-notify":
        cfg_path = Path(args.config)
        if not cfg_path.is_file():
            res = {"status": "absent", "path": str(cfg_path)}
        else:
            text = cfg_path.read_text(encoding="utf-8-sig")
            cfg_path.write_text(remove_codex_notify(text), encoding="utf-8")
            res = {"status": "removed", "path": str(cfg_path)}
    elif args.cmd == "set-mcp-toml":
        cfg_path = Path(args.config)
        text = cfg_path.read_text(encoding="utf-8-sig") if cfg_path.is_file() else ""
        new_text = set_codex_mcp_server(text, args.name,
                                        _json_arg(args.entry, args.entry_file))
        if cfg_path.is_file():
            shutil.copy2(cfg_path, cfg_path.with_name(cfg_path.name + ".mem0-companion.bak"))
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        cfg_path.write_text(new_text, encoding="utf-8")
        res = {"status": "written", "path": str(cfg_path)}
    elif args.cmd == "remove-mcp-toml":
        cfg_path = Path(args.config)
        if not cfg_path.is_file():
            res = {"status": "absent", "path": str(cfg_path)}
        else:
            text = cfg_path.read_text(encoding="utf-8-sig")
            cfg_path.write_text(remove_codex_mcp_server(text, args.name), encoding="utf-8")
            res = {"status": "removed", "path": str(cfg_path)}
    elif args.cmd == "write-config":
        res = write_config(Path(args.data_dir),
                           _json_arg(args.params, args.params_file),
                           base_data_dir=args.base_data_dir or None)
    elif args.cmd == "write-state":
        res = write_install_state(Path(args.data_dir), version=args.version,
                                  params=_json_arg(args.params, args.params_file))
    elif args.cmd == "uninstall":
        res = uninstall(hooks_file=Path(args.hooks_file), mcp_json=Path(args.mcp_json),
                        server_name=args.name,
                        data_dir=Path(args.data_dir) if args.data_dir else None,
                        purge_data=_bool(args.purge_data),
                        settings=Path(args.settings) if args.settings else None,
                        config_toml=Path(args.config_toml) if args.config_toml else None,
                        codex_hooks=Path(args.codex_hooks) if args.codex_hooks else None)
    else:  # pragma: no cover
        ap.error("unknown command")

    print(json.dumps(res, indent=2, sort_keys=True))
    return 0 if res.get("status") != "error" and res.get("ok", True) else 1


if __name__ == "__main__":
    raise SystemExit(main())
