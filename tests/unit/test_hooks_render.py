"""TC-HST-01..08 + TC-PYW-07 — hooks file rendering and event-name spelling.

Authority: SPEC §3.10 (R-HST-01..04, R-PYW-01), DESIGN §6.1 (``COVERAGE_EVENTS`` /
``LEGACY_SPELLINGS``) and §6.3, TEST-PLAN §4 and §3.

R-HST-01 is the point of this file: registering **both** spellings of an event makes the
harness fire the hook twice per event, so a rendered file must contain exactly one
camelCase key per event and never a PascalCase one.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
for p in (ROOT / "adapter", ROOT / "adapter" / "core"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from mem0_adapter import install

DISPATCHER = r"C:\git\mem0-companion\adapter\mem0_adapter\dispatcher.py"
PY = r"C:\py\python.exe"

# PI-3.9: medium gained sessionEnd so the archive/index sync runs even when the
# idle flush timer never fires.
MEDIUM_KEYS = {"sessionStart", "userPromptSubmitted", "agentStop", "preCompact",
               "sessionEnd"}
FULL_KEYS = MEDIUM_KEYS | {
    "postToolUse",
    "subagentStart",
    "subagentStop",
}
MINIMUM_KEYS = {"sessionStart", "agentStop"}
PASCAL_KEYS = {
    "SessionStart",
    "UserPromptSubmit",
    "Stop",
    "PreCompact",
    "PostToolUse",
    "SubagentStart",
    "SubagentStop",
    "SessionEnd",
}


def commands(obj: dict) -> dict[str, str]:
    return {
        key: entries[0]["hooks"][0]["command"] for key, entries in obj["hooks"].items()
    }


# ------------------------------------------------------------------ TC-HST-01


def test_hst_01_medium_renders_exactly_five_camel_keys():
    obj = install.render_hooks(PY, DISPATCHER, coverage="medium")
    assert set(obj["hooks"]) == MEDIUM_KEYS
    assert len(obj["hooks"]) == 5


# ------------------------------------------------------------------ TC-HST-02


@pytest.mark.parametrize("coverage", ["minimum", "medium", "full"])
def test_hst_02_no_pascal_case_key_at_any_coverage(coverage):
    obj = install.render_hooks(PY, DISPATCHER, coverage=coverage)
    present = set(obj["hooks"]) & PASCAL_KEYS
    assert not present, f"PascalCase key(s) registered: {sorted(present)}"


def test_hst_02b_legacy_spellings_are_documented_but_never_rendered():
    assert install.LEGACY_SPELLINGS["userPromptSubmitted"] == "UserPromptSubmit"
    assert install.LEGACY_SPELLINGS["agentStop"] == "Stop"
    for coverage in ("minimum", "medium", "full"):
        rendered = set(install.render_hooks(PY, DISPATCHER, coverage=coverage)["hooks"])
        assert not rendered & set(install.LEGACY_SPELLINGS.values())


# ------------------------------------------------------------------ TC-HST-03


def test_hst_03_minimum_two_keys_full_eight():
    assert set(install.render_hooks(PY, DISPATCHER, coverage="minimum")["hooks"]) == MINIMUM_KEYS
    assert set(install.render_hooks(PY, DISPATCHER, coverage="full")["hooks"]) == FULL_KEYS


# ------------------------------------------------------------------ TC-HST-04


@pytest.mark.parametrize(
    "coverage,expected",
    [
        # PI-3.9: agentStop gets 6 s for the synchronous archive/index pass.
        ("minimum", {"sessionStart": 6, "agentStop": 6}),
        ("medium", {"sessionStart": 6, "userPromptSubmitted": 6, "agentStop": 6,
                    "preCompact": 3, "sessionEnd": 6}),
    ],
)
def test_hst_04_timeouts_and_actions(coverage, expected):
    obj = install.render_hooks(PY, DISPATCHER, coverage=coverage)
    for key, timeout in expected.items():
        entry = obj["hooks"][key][0]["hooks"][0]
        assert entry["timeout"] == timeout, key
        assert entry["type"] == "command"
        assert f'"{DISPATCHER}"' in entry["command"], entry["command"]
    # F2: every command carries the explicit harness identity.
    assert commands(obj)["sessionStart"].endswith(
        "session-start --harness vscode-copilot")
    assert commands(obj)["agentStop"].endswith("stop --harness vscode-copilot")
    if coverage == "medium":
        assert commands(obj)["userPromptSubmitted"].endswith(
            "user-prompt --harness vscode-copilot")
        assert commands(obj)["preCompact"].endswith(
            "flush --reason pre-compact --harness vscode-copilot")


def test_hst_04b_full_actions():
    obj = install.render_hooks(PY, DISPATCHER, coverage="full")
    cmds = commands(obj)
    assert cmds["postToolUse"].endswith("post-tool-use --harness vscode-copilot")
    assert cmds["subagentStart"].endswith("subagent-start --harness vscode-copilot")
    assert cmds["subagentStop"].endswith("subagent-stop --harness vscode-copilot")
    assert cmds["sessionEnd"].endswith("session-end --harness vscode-copilot")


def test_hst_04c_command_starts_with_the_resolved_interpreter():
    obj = install.render_hooks(PY, DISPATCHER, coverage="medium")
    for key, cmd in commands(obj).items():
        assert cmd.startswith(PY), f"{key}: {cmd}"


@pytest.mark.parametrize("coverage", ("minimum", "medium", "full"))
def test_hst_04d_every_command_names_the_harness(coverage):
    # F2: telemetry/config identity is explicit in every rendered command.
    obj = install.render_hooks(PY, DISPATCHER, coverage=coverage)
    for key, cmd in commands(obj).items():
        assert "--harness vscode-copilot" in cmd, f"{key}: {cmd}"


# ------------------------------------------------------------------ TC-HST-05


def test_hst_05_re_render_is_byte_identical(tmp_path):
    obj = install.render_hooks(PY, DISPATCHER, coverage="medium")
    target = tmp_path / "hooks" / "mem0-adapter.json"
    install.write_hooks_file(target, obj)
    first = target.read_bytes()
    install.write_hooks_file(target, install.render_hooks(PY, DISPATCHER, coverage="medium"), force=True)
    assert target.read_bytes() == first


def test_hst_05b_render_is_deterministic_in_memory():
    a = install.render_hooks(PY, DISPATCHER, coverage="full")
    b = install.render_hooks(PY, DISPATCHER, coverage="full")
    assert json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


# ------------------------------------------------------------------ TC-HST-06


def test_hst_06_different_managed_file_refused_without_force(tmp_path):
    target = tmp_path / "hooks" / "mem0-adapter.json"
    other = install.render_hooks(r"C:\other\python.exe", DISPATCHER, coverage="minimum")
    install.write_hooks_file(target, other)
    before = target.read_bytes()

    new = install.render_hooks(PY, DISPATCHER, coverage="medium")
    refused = install.write_hooks_file(target, new)
    assert refused["status"] == "refused"
    assert refused["reason"] == "exists-differs"
    assert target.read_bytes() == before, "refused write must leave the file untouched"

    forced = install.write_hooks_file(target, new, force=True)
    assert forced["status"] == "written"
    assert json.loads(target.read_text(encoding="utf-8")) == new


# ------------------------------------------------------------------ TC-HST-07


def test_hst_07_unmanaged_file_never_overwritten_even_with_force(tmp_path):
    target = tmp_path / "hooks" / "pre-tool-hook.json"
    target.parent.mkdir(parents=True)
    user_file = json.dumps({"version": 1, "hooks": {"Stop": []}}, indent=2)
    target.write_text(user_file, encoding="utf-8")

    res = install.write_hooks_file(target, install.render_hooks(PY, DISPATCHER), force=True)
    assert res["status"] == "refused"
    assert res["reason"] == "not-managed"
    assert target.read_text(encoding="utf-8") == user_file


def test_hst_07b_unparseable_file_is_treated_as_user_owned(tmp_path):
    target = tmp_path / "hooks" / "mem0-adapter.json"
    target.parent.mkdir(parents=True)
    target.write_text("{ not json", encoding="utf-8")
    res = install.write_hooks_file(target, install.render_hooks(PY, DISPATCHER), force=True)
    assert res["status"] == "refused" and res["reason"] == "not-managed"


# ------------------------------------------------------------------ TC-HST-08


def test_hst_08_unknown_coverage_lists_valid_values():
    with pytest.raises(ValueError) as exc:
        install.render_hooks(PY, DISPATCHER, coverage="bogus")
    msg = str(exc.value)
    assert "bogus" in msg
    for valid in ("minimum", "medium", "full"):
        assert valid in msg


# ------------------------------------------------------------------ TC-PYW-07


def test_pyw_07_win32_commands_use_pythonw(tmp_path):
    (tmp_path / "python.exe").write_text("", encoding="utf-8")
    (tmp_path / "pythonw.exe").write_text("", encoding="utf-8")
    obj = install.render_hooks(
        str(tmp_path / "python.exe"), DISPATCHER, coverage="medium", platform="win32"
    )
    for key, cmd in commands(obj).items():
        assert cmd.startswith(str(tmp_path / "pythonw.exe")), f"{key}: {cmd}"


def test_pyw_07b_posix_commands_use_the_interpreter_unchanged():
    obj = install.render_hooks(
        "/usr/bin/python3", DISPATCHER, coverage="medium", platform="linux"
    )
    for key, cmd in commands(obj).items():
        assert cmd.startswith("/usr/bin/python3 "), f"{key}: {cmd}"


def test_pyw_07c_hook_python_mode_python_keeps_console_interpreter(tmp_path):
    (tmp_path / "python.exe").write_text("", encoding="utf-8")
    (tmp_path / "pythonw.exe").write_text("", encoding="utf-8")
    obj = install.render_hooks(
        str(tmp_path / "python.exe"),
        DISPATCHER,
        coverage="medium",
        hook_python_mode="python",
        platform="win32",
    )
    for key, cmd in commands(obj).items():
        assert cmd.startswith(str(tmp_path / "python.exe")), f"{key}: {cmd}"


def test_pyw_07d_missing_pythonw_falls_back_and_warns(tmp_path):
    exe = tmp_path / "python.exe"
    exe.write_text("", encoding="utf-8")
    warnings: list[str] = []
    obj = install.render_hooks(
        str(exe), DISPATCHER, coverage="medium", platform="win32", warnings=warnings
    )
    for cmd in commands(obj).values():
        assert cmd.startswith(str(exe))
    assert any("pythonw" in w for w in warnings)


# ------------------------------------------------------------------ marker + invariants


def test_render_carries_the_managed_marker():
    obj = install.render_hooks(PY, DISPATCHER)
    assert obj[install.MARKER_KEY] == install.MARKER
    assert obj["version"] == 1


@pytest.mark.parametrize("coverage", ["minimum", "medium", "full"])
def test_len_hooks_equals_len_coverage_events(coverage):
    obj = install.render_hooks(PY, DISPATCHER, coverage=coverage)
    assert len(obj["hooks"]) == len(install.COVERAGE_EVENTS[coverage])
