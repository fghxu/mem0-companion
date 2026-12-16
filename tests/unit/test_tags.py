"""T-TAG-01..07 — adapter/mem0_adapter/tags.py (RF-6/RF-7, TDD §0 item 10/22)."""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

TAGS_PATH = Path(__file__).resolve().parents[2] / "adapter" / "mem0_adapter" / "tags.py"


@pytest.fixture(scope="module")
def tags():
    from mem0_adapter import tags as tags_mod

    return tags_mod


# ---------------------------------------------------------------- T-TAG-01
def test_tags_module_is_stdlib_only_and_max_is_20(tags):
    assert tags.MAX_TAGS == 20
    tree = ast.parse(TAGS_PATH.read_text(encoding="utf-8"))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0 and node.module:
                imported.add(node.module.split(".")[0])
    assert imported <= {"__future__", "re", "typing"}


# ---------------------------------------------------------------- T-TAG-02
def test_has_fenced_code_detects_backtick_and_tilde_fences(tags):
    assert tags.has_fenced_code("plain prose with no fences at all") is False
    assert tags.has_fenced_code("run `chef-client -o x` now") is False
    assert tags.has_fenced_code("```powershell\nGet-Service\n```") is True
    assert tags.has_fenced_code("~~~\nGet-Service\n~~~") is True
    assert tags.has_fenced_code("") is False
    assert tags.has_fenced_code(None) is False


# ---------------------------------------------------------------- T-TAG-03
def test_normalize_tag_and_normalize_tags(tags):
    assert tags.normalize_tag("#Upgrade") == "upgrade"
    assert tags.normalize_tag("  install  ") == "install"
    assert tags.normalize_tag("bad tag") is None
    assert tags.normalize_tag("") is None
    assert tags.normalize_tag(None) is None
    assert tags.normalize_tag(123) is None
    assert tags.normalize_tag("a/b.c_d-e") == "a/b.c_d-e"

    got = tags.normalize_tags(["#Foo", "FOO", "bad tag", "", None, 7, "bar"])
    assert got == ["foo", "bar"]


# ---------------------------------------------------------------- T-TAG-04
def test_normalize_tags_caps_at_20(tags):
    many = [f"tag{i}" for i in range(25)]
    got = tags.normalize_tags(many)
    assert len(got) == 20
    assert got == [f"tag{i}" for i in range(20)]


# ---------------------------------------------------------------- T-TAG-05
def test_extract_hashtags_from_runbook_ignores_code_headings_numeric_and_urls(tags):
    text = (
        "Upgrade #upgrade #install #splunk #UniversalForwarder on the host.\n"
        "```powershell\n"
        "#check existing verion\n"
        "Get-Service SplunkForwarder\n"
        "# confirm new verion installed.\n"
        "```\n"
        "Inline `#code` mention stays out.\n"
        "# Title heading\n"
        "#123 numeric\n"
        "https://host/path#anchor\n"
    )
    assert tags.extract_hashtags(text) == [
        "upgrade",
        "install",
        "splunk",
        "universalforwarder",
    ]


# ---------------------------------------------------------------- T-TAG-06
def test_extract_hashtags_ignores_tilde_fences_and_inline_code(tags):
    text = (
        "outside #upgrade tag\n"
        "~~~powershell\n"
        "#inside fence\n"
        "~~~\n"
        "inline `#inlinecode` here\n"
    )
    assert tags.extract_hashtags(text) == ["upgrade"]

    # punctuation-delimited tags: trailing punctuation stripped, not kept
    assert tags.extract_hashtags("#upgrade, #install.") == ["upgrade", "install"]

    # single-letter tag
    assert tags.extract_hashtags("#a") == ["a"]

    # trailing punctuation variants
    assert tags.extract_hashtags("#upgrade-") == ["upgrade"]
    assert tags.extract_hashtags("see #upgrade_) done") == ["upgrade"]


# ---------------------------------------------------------------- T-TAG-07
def test_merge_tags_explicit_then_inline_dedupe_and_cap(tags):
    got = tags.merge_tags(["#Foo", "BAR", "bad tag"], "Some text #bar #baz")
    assert got == ["foo", "bar", "baz"]

    many_explicit = [f"tag{i}" for i in range(15)]
    text = " ".join(f"#inline{i}" for i in range(10))
    merged = tags.merge_tags(many_explicit, text)
    assert len(merged) == 20
    assert merged[:15] == many_explicit
    assert merged[15:] == [f"inline{i}" for i in range(5)]
