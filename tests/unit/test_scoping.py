"""TC-UNI-* — universal scope model and filter builder.

This file is the Phase 0 TDD spec for the new ``mem0_adapter.scoping`` module.
The module is intentionally absent until the implementation step; the fixture
turns the missing import into a clear red failure instead of a collection error.
"""
from __future__ import annotations

import pytest


@pytest.fixture(scope="module")
def scoping():
    try:
        from mem0_adapter import scoping
    except Exception as exc:  # noqa: BLE001 - surface the missing module as a test failure
        pytest.fail(f"mem0_adapter.scoping is not implemented: {exc}")
    return scoping


class Repo:
    def __init__(
        self,
        project_id: str = "proj-1",
        app_id: str = "app-shared-name",
        agent_ids: list[str] | None = None,
        directory: str = "adapter/mem0_adapter",
    ) -> None:
        self.project_id = project_id
        self.app_id = app_id
        self.agent_ids = agent_ids or ["agent-legacy"]
        self.directory = directory


def _has(filters: dict, key: str, value=None) -> bool:
    """Find a key in a flat or nested mem0 filter, without pinning the shape."""
    if key in filters and (value is None or filters[key] == value):
        return True
    for operator in ("AND", "OR"):
        for part in filters.get(operator, []) or []:
            if isinstance(part, dict) and _has(part, key, value):
                return True
    return False


def test_uni_01_default_scope_is_global(scoping):
    class Cfg:
        search_scope = "global"

    assert scoping.DEFAULT_SCOPE == "global"
    assert scoping.resolve_scope(None, Cfg()) == "global"
    assert scoping.resolve_scope(None) == "global"


def test_uni_02_global_filter_uses_configured_user_only(scoping):
    filters = scoping.build_search_filters("frank", Repo(), scope="global")
    assert filters == {"user_id": "frank"}


def test_uni_03_mine_is_a_deprecated_alias_of_global(scoping):
    assert scoping.resolve_scope("mine") == "global"
    assert scoping.build_search_filters("frank", Repo(), scope="mine") == {
        "user_id": "frank"
    }


def test_uni_04_repo_filter_uses_project_id_only(scoping):
    filters = scoping.build_search_filters(
        "frank",
        Repo(project_id="proj-1", app_id="same-owner-name", agent_ids=["agent-9"]),
        scope="repo",
    )
    assert _has(filters, "user_id", "frank")
    assert _has(filters, "project_id", "proj-1")
    assert not _has(filters, "app_id")
    assert not _has(filters, "agent_id")


def test_uni_05_dir_filter_adds_dirs_contains(scoping):
    filters = scoping.build_search_filters("frank", Repo(), scope="dir")
    assert _has(filters, "project_id", "proj-1")
    assert _has(filters, "dirs", {"contains": "adapter/mem0_adapter"})


def test_uni_06_unknown_repo_falls_back_to_global(scoping):
    filters = scoping.build_search_filters(
        "frank", Repo(project_id="", app_id="", agent_ids=[]), scope="repo"
    )
    assert filters == {"user_id": "frank"}


def test_uni_07_global_filter_has_no_narrowing_keys(scoping):
    filters = scoping.build_search_filters(
        "frank", Repo(), scope="global", run_id=None
    )
    for key in ("project_id", "app_id", "agent_id", "dirs", "run_id"):
        assert not _has(filters, key)


def test_uni_08_run_id_is_added_only_when_explicit(scoping):
    without = scoping.build_search_filters("frank", Repo(), scope="global")
    with_run = scoping.build_search_filters(
        "frank", Repo(), scope="global", run_id="sess-9"
    )
    assert "run_id" not in without
    assert with_run["run_id"] == "sess-9"


def test_uni_09_empty_dir_falls_back_to_repo_filter(scoping):
    filters = scoping.build_search_filters(
        "frank", Repo(project_id="proj-1", directory=""), scope="dir"
    )
    assert _has(filters, "project_id", "proj-1")
    assert not _has(filters, "dirs")


def test_uni_10_scope_precedence_and_unknown_values(scoping):
    class Cfg:
        search_scope = "dir"

    assert scoping.resolve_scope("repo", Cfg()) == "repo"
    assert scoping.resolve_scope(None, Cfg()) == "dir"
    assert scoping.resolve_scope("global", Cfg()) == "global"
    assert scoping.resolve_scope("everything", Cfg()) == "global"
    assert scoping.resolve_scope("MINE", Cfg()) == "global"


def test_uni_11_explicit_repo_and_dir_are_valid(scoping):
    assert scoping.resolve_scope("repo") == "repo"
    assert scoping.resolve_scope("dir") == "dir"


def test_uni_13_empty_or_wildcard_identity_is_rejected(scoping):
    for bad in ("", "   ", "*", "**"):
        with pytest.raises(ValueError):
            scoping.build_search_filters(bad, Repo(), scope="global")


def test_uni_14_repo_filter_never_adds_legacy_identity_keys(scoping):
    filters = scoping.build_search_filters(
        "frank",
        Repo(project_id="proj-1", app_id="prod", agent_ids=["legacy-a", "legacy-b"]),
        scope="repo",
    )
    assert not _has(filters, "app_id")
    assert not _has(filters, "agent_id")


def test_har_04_resume_command_mapping(scoping):
    # T-INS-CC-12: claude-code/codex are verified hosts since Phase 3 (HP-8).
    assert scoping.resume_command("vscode", "sess-1") == "copilot --resume sess-1"
    assert scoping.resume_command("copilot-cli", "sess-1") == "copilot --resume sess-1"
    assert scoping.resume_command("claude-code", "sess-1") == "claude --resume sess-1"
    assert scoping.resume_command("codex", "sess-1") == "codex resume sess-1"
    assert (
        scoping.resume_command("claude-code", "sess-1", verified_only=False)
        == "claude --resume sess-1"
    )
    assert (
        scoping.resume_command("codex", "sess-1", verified_only=False)
        == "codex resume sess-1"
    )
    assert scoping.resume_command("unknown", "sess-1") is None
    assert scoping.resume_command("vscode", None) is None


def test_hp8_verified_resume_hosts_include_claude_code_and_codex(scoping):
    """T-INS-CC-11: HP-8 verified set."""
    assert {"vscode", "copilot-cli", "claude-code", "codex"} == set(
        scoping.VERIFIED_RESUME_HOSTS
    )
    assert scoping.command_verified("claude-code") is True
    assert scoping.command_verified("codex") is True


def test_create_core_search_filters_matches_builder(scoping):
    fn = scoping.create_core_search_filters()
    assert fn("frank", Repo(), "global") == {"user_id": "frank"}
    repo_filter = fn("frank", Repo(), "repo")
    assert _has(repo_filter, "project_id", "proj-1")
    assert not _has(repo_filter, "app_id")


def test_scope_constants_and_alias_table(scoping):
    assert {"global", "repo", "dir", "mine"} <= set(scoping.SCOPES)
    assert scoping.DEFAULT_SCOPE == "global"
    assert scoping.DEPRECATED_SCOPES.get("mine") == "global"
