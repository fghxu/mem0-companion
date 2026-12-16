"""Canonical identity and search-scope construction (UNIVERSAL-MEMORY-SPEC)."""
from __future__ import annotations

import os
from typing import Any

USER_ID_DEFAULT = "default"
SCOPES = ("global", "repo", "dir", "mine")
DEFAULT_SCOPE = "global"
DEPRECATED_SCOPES = {"mine": "global"}
VERIFIED_RESUME_HOSTS = {"vscode", "copilot-cli", "claude-code", "codex"}
WILDCARD = {"*", "**"}


def _value(raw: Any) -> str:
    text = str(raw or "").strip()
    return "" if text in WILDCARD else text


def canonical_user_id(env: dict[str, str] | None = None) -> str:
    """Optional Phase 2 target identity; Phase 0 uses cfg.user_id (OS username).

    MEM0_USER_ID is reserved for future multi-user testing. Do not use this to
    change the Phase 0 write/read identity.
    """
    values = env or os.environ
    for key in ("MEM0_USER_ID", "MEM0_CODE_USER_ID", "MEM0_RESOLVED_USER_ID"):
        value = _value(values.get(key))
        if value:
            return value
    return USER_ID_DEFAULT


def resolve_scope(scope: str | None, cfg: Any = None) -> str:
    """Return a canonical scope name.

    Precedence: explicit argument -> cfg.search_scope -> global.
    Unknown values degrade to global (a hook must never fail on config).
    'mine' is a deprecated alias of 'global'.
    """
    value = _value(scope) or _value(getattr(cfg, "search_scope", "")) or DEFAULT_SCOPE
    value = value.lower()
    if value not in SCOPES:
        value = DEFAULT_SCOPE
    return DEPRECATED_SCOPES.get(value, value)


def build_search_filters(
    user: str,
    repo: Any = None,
    *,
    scope: str | None = None,
    run_id: str | None = None,
) -> dict[str, Any]:
    """Build the mem0 OSS filter for one search.

    - global/mine: {"user_id": <user>} (+ optional run_id)
    - repo: AND(user_id, project_id)
    - dir:  repo + dirs contains the relative directory

    The shape is top-level keys, never {"metadata": {...}} (mem0 OSS flattens
    caller metadata onto the payload and matches it as a top-level key).
    """
    user = _value(user)
    if not user:
        # Never invent an identity or fall back to the Phase 2 target.
        raise ValueError("invalid user identity; refusing to fall back to a default")
    filters: dict[str, Any] = {"user_id": user}
    if run_id:
        filters["run_id"] = _value(run_id)

    scope = resolve_scope(scope)
    if scope == "global":
        return filters

    project = _value(getattr(repo, "project_id", ""))
    if not project:
        # Unknown workspace: universal recall beats an empty result.
        return filters

    # project_id only. app_id can collide across Git hosts with the same
    # owner/name, so it is provenance, not a narrowing key.
    filters = {"AND": [filters, {"project_id": project}]}

    if scope == "dir":
        directory = _value(getattr(repo, "directory", ""))
        if directory:
            filters = {"AND": [filters, {"dirs": {"contains": directory}}]}
    return filters


def command_verified(host: str | None) -> bool:
    """True when the recorded host's resume command is verified on this machine.

    Phase 1 verifies only Copilot; Claude Code / Codex join after V-03 / V-04.
    """
    return _value(host).lower() in VERIFIED_RESUME_HOSTS


def resume_command(
    host: str | None, session_id: str | None, *, verified_only: bool = True
) -> str | None:
    """Harness-appropriate reopen command, or None when unverified/unknown.

    HP-8 (Phase 3): Copilot, Claude Code and Codex commands are all verified
    against real hosts, so all four hosts are in VERIFIED_RESUME_HOSTS.
    """
    if not session_id:
        return None
    host = _value(host).lower()
    if verified_only and host not in VERIFIED_RESUME_HOSTS:
        return None
    if host in ("vscode", "copilot-cli"):
        return f"copilot --resume {session_id}"
    if host == "claude-code":
        return f"claude --resume {session_id}"
    if host == "codex":
        return f"codex resume {session_id}"
    return None


def create_core_search_filters():
    """Adapter for the vendored core's private (user, repo, scope) signature."""

    def _search_filters(user, repo, scope):
        return build_search_filters(user, repo, scope=scope, run_id=None)

    return _search_filters
