"""TC-HAR-* — harness profiles, detection, and metadata stamps.

The new ``harnesses.py`` module is the single source of truth for the host,
source_agent, parser, and transcript format. Existing installed hooks pass
``--harness vscode-copilot``; that alias must keep working.
"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


@pytest.fixture(scope="module")
def harnesses():
    try:
        from mem0_adapter import harnesses as module
    except Exception as exc:  # noqa: BLE001
        pytest.fail(f"mem0_adapter.harnesses is not implemented: {exc}")
    return module


def test_profiles_cover_the_supported_harnesses(harnesses):
    assert {"vscode", "copilot-cli", "claude-code", "codex"} <= set(
        harnesses.PROFILES
    )
    assert harnesses.PROFILES["vscode"].source_agent == "vscode-copilot"
    assert harnesses.PROFILES["claude-code"].host == "claude-code"
    assert harnesses.PROFILES["codex"].host == "codex"


def test_vscode_copilot_alias_remains_valid(harnesses):
    profile = harnesses.get("vscode-copilot")
    assert profile.name == "vscode"
    assert profile.host == "vscode"
    assert profile.source_agent == "vscode-copilot"


def test_unknown_harness_falls_back_to_vscode(harnesses):
    assert harnesses.get("not-a-harness").host == "vscode"


def test_detect_claude_code(harnesses):
    profile = harnesses.detect({}, {"CLAUDE_PROJECT_DIR": "C:/git/demo"})
    assert profile.host == "claude-code"
    assert profile.source_agent == "claude-code"
    assert profile.transcript_format == "claude-code-jsonl"


def test_detect_codex(harnesses):
    profile = harnesses.detect({}, {"CODEX_HOME": "C:/Users/Frank/.codex"})
    assert profile.host == "codex"
    assert profile.source_agent == "codex"
    assert profile.transcript_format == "normalized-v1"


def test_detect_copilot_cli(harnesses):
    profile = harnesses.detect({}, {"COPILOT_CLI": "1"})
    assert profile.host == "copilot-cli"
    assert profile.source_agent == "copilot-cli"


def test_explicit_harness_wins_over_environment(harnesses):
    profile = harnesses.detect(
        {}, {"CLAUDE_PROJECT_DIR": "C:/git/demo"}, explicit="vscode-copilot"
    )
    assert profile.host == "vscode"


def test_cli_harness_flag_accepts_vscode_copilot(harnesses):
    from mem0_adapter import dispatcher

    args = dispatcher._parse_args(["user-prompt", "--harness", "vscode-copilot"])
    assert args.harness == "vscode-copilot"
    profile = harnesses.detect({}, {}, explicit=args.harness)
    assert profile.host == "vscode"


def test_codex_profile_is_message_only_capable(harnesses):
    profile = harnesses.get("codex")
    assert profile.transcript_format == "normalized-v1"
    assert profile.resume == "codex resume {session_id}"


def test_sniff_dialect_recognizes_claude_and_codex_fixtures():
    from mem0_adapter.dispatcher import sniff_dialect

    claude = json.loads(
        (FIXTURES / "hooks" / "claude_code_user_prompt.json").read_text(
            encoding="utf-8"
        )
    )
    codex = json.loads(
        (FIXTURES / "hooks" / "codex_user_prompt.json").read_text(encoding="utf-8")
    )
    assert sniff_dialect(claude) == "local"
    assert sniff_dialect(codex) == "local"


def test_build_metadata_uses_parsed_host_and_provenance_quality():
    from mem0_adapter import capture

    cfg = SimpleNamespace(
        machine_id="machine-1",
        source_agent="codex",
        host="vscode",
    )
    repo = SimpleNamespace(
        project_id="proj-1",
        root="C:/git/demo",
        identity="https://github.com/example/demo",
        branch="main",
        head_sha="abc123",
        directory="",
    )
    row = {
        "session_id": "codex-sess-1",
        "origin": "live",
        "parser_version": "1",
        "source_agent": "codex",
    }
    parsed = SimpleNamespace(
        host="codex",
        workspace_path=None,
        session_start="2026-12-01T10:00:00Z",
        provenance_quality="message-only",
    )

    metadata = capture.build_metadata(cfg, repo, row, parsed, (0, 1))

    assert metadata["host"] == "codex"
    assert metadata["source_agent"] == "codex"
    assert metadata["provenance_quality"] == "message-only"


def test_unknown_parsed_host_falls_back_to_config_host():
    # The live VS Code parser reports host="unknown" (it cannot sniff the host
    # from the event stream). "unknown" is a placeholder, not a fact, so it
    # must not shadow the real host from config — otherwise reopen can never
    # offer a verified resume command for freshly captured VS Code sessions.
    from mem0_adapter import capture

    cfg = SimpleNamespace(
        machine_id="machine-1",
        source_agent="vscode-copilot",
        host="vscode",
    )
    repo = SimpleNamespace(
        project_id="proj-1",
        root="C:/git/demo",
        identity="https://github.com/example/demo",
        branch="main",
        head_sha="abc123",
        directory="",
    )
    row = {
        "session_id": "vscode-sess-1",
        "origin": "live",
        "parser_version": "1",
        "source_agent": "vscode-copilot",
    }
    parsed = SimpleNamespace(
        host="unknown",
        workspace_path=None,
        session_start="2026-12-13T03:12:00Z",
        provenance_quality="full",
    )

    metadata = capture.build_metadata(cfg, repo, row, parsed, (0, 1))

    assert metadata["host"] == "vscode"


def test_parser_registry_exposes_claude_and_codex_formats():
    from mem0_adapter import parsers

    assert "claude-code-jsonl" in parsers.PARSERS
    assert "codex-jsonl" in parsers.PARSERS
