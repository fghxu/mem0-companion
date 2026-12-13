"""Harness profiles: the single source of truth for host/source_agent/parser.

DESIGN §8. The dispatcher selects a profile from ``--harness`` (installed hooks
pass it explicitly) or environment detection as fallback. A profile may change
``source_agent``/``host`` — it must never change ``user_id``.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class HarnessProfile:
    name: str
    host: str
    source_agent: str
    dialect: str                 # "copilot" | "local" (recall output form)
    data_dir_name: str
    resume: str                  # install metadata; scoping.resume_command formats
    transcript_format: str

    @property
    def parser(self) -> str:
        """Registry parser id for this harness (codex stores normalized-v1)."""
        if self.transcript_format == "normalized-v1":
            return "codex-jsonl"
        return self.transcript_format


PROFILES: dict[str, HarnessProfile] = {
    "vscode": HarnessProfile("vscode", "vscode", "vscode-copilot", "copilot",
                              "vscode-copilot-plugin", "copilot --resume {session_id}",
                              "copilot-events"),
    "copilot-cli": HarnessProfile("copilot-cli", "copilot-cli", "copilot-cli", "copilot",
                                  "vscode-copilot-plugin", "copilot --resume {session_id}",
                                  "copilot-events"),
    "claude-code": HarnessProfile("claude-code", "claude-code", "claude-code", "local",
                                  "claude-code-plugin", "claude --resume {session_id}",
                                  "claude-code-jsonl"),
    "codex": HarnessProfile("codex", "codex", "codex", "local",
                            "codex-plugin", "codex resume {session_id}",
                            "normalized-v1"),
}

HARNESS_ALIASES = {"vscode-copilot": "vscode"}


def get(name: str | None) -> HarnessProfile:
    key = (name or "").strip().lower()
    return PROFILES.get(HARNESS_ALIASES.get(key, key), PROFILES["vscode"])


def detect(payload: dict, env: dict[str, str], explicit: str = "") -> HarnessProfile:
    """Resolve the profile: explicit ``--harness`` wins, then env markers, else vscode."""
    del payload  # reserved: future payload-shape detection
    if explicit:
        return get(explicit)
    if env.get("CLAUDE_PROJECT_DIR") or env.get("CLAUDE_PLUGIN_ROOT"):
        return get("claude-code")
    if env.get("CODEX_HOME") or env.get("CODEX_SANDBOX"):
        return get("codex")
    if env.get("COPILOT_CLI") or env.get("COPILOT_AGENT"):
        return get("copilot-cli")
    return get("vscode")


__all__ = ["HarnessProfile", "PROFILES", "HARNESS_ALIASES", "get", "detect"]
