"""Phase 5 harness-aware installer (DESIGN §10): per-harness hooks/MCP, managed
blocks, Codex notify, scope upgrade, preflight. Red first.

Actual-host evidence (2026-12-13) pins the shapes these tests assert:
- Claude Code 2.1.58: hooks live in ``~/.claude/settings.json`` under a top-level
  ``hooks`` object keyed by PascalCase events (``PreToolUse``/``Stop``/...), each
  entry ``{"matcher": ..., "hooks": [{"type": "command", "command": ...}]}``;
  user-level MCP servers live in ``~/.claude.json`` under ``mcpServers``.
- Codex CLI 0.153.4: ``notify`` is a top-level TOML array-of-strings in
  ``~/.codex/config.toml``; MCP servers are ``[mcp_servers.<name>]`` tables.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "adapter"))

from mem0_adapter import install  # noqa: E402


# ----------------------------------------------------------------- per-harness targets


def test_targets_vscode_and_cli_share_hooks_file(tmp_path):
    home = tmp_path
    appdata = tmp_path / "AppData" / "Roaming"
    v = install.harness_targets("vscode", home=home, appdata=appdata)
    c = install.harness_targets("copilot-cli", home=home, appdata=appdata)
    assert v["hooks"] == c["hooks"]
    assert v["hooks"].name == "mem0-adapter.json"
    # VS Code user mcp.json vs Copilot CLI mcp-config.json
    assert v["mcp"].name == "mcp.json"
    assert c["mcp"].name == "mcp-config.json"


def test_targets_claude_code_paths(tmp_path):
    t = install.harness_targets("claude-code", home=tmp_path, appdata=tmp_path)
    assert t["settings"].name == "settings.json"
    assert t["settings"].parent.name == ".claude"
    assert t["mcp"].name == ".claude.json"


def test_targets_codex_paths(tmp_path):
    t = install.harness_targets("codex", home=tmp_path, appdata=tmp_path)
    assert t["config"].name == "config.toml"
    assert t["config"].parent.name == ".codex"


def test_targets_unknown_harness_raises():
    with pytest.raises(ValueError):
        install.harness_targets("bogus", home=Path("."), appdata=Path("."))


def test_cli_harness_targets_verb(tmp_path):
    """The PS driver resolves per-harness paths through this verb (single source)."""
    import json as _json
    import os
    import subprocess

    cmd = [sys.executable, "-m", "mem0_adapter.install", "harness-targets",
           "--harness", "claude-code", "--home", str(tmp_path),
           "--appdata", str(tmp_path)]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60,
                          env={**os.environ, "PYTHONPATH": str(ROOT / "adapter")})
    assert proc.returncode == 0, proc.stderr
    out = _json.loads(proc.stdout)
    assert Path(out["settings"]).name == "settings.json"
    assert Path(out["mcp"]).name == ".claude.json"


# ----------------------------------------------------------------- Claude Code hooks


def test_render_claude_hooks_shape():
    obj = install.render_claude_hooks(
        r"C:\py\python.exe", r"C:\adp\dispatcher.py", coverage="medium"
    )
    # Claude uses PascalCase lifecycle events; each is a list of matcher groups.
    assert set(obj["hooks"]) >= {"UserPromptSubmit", "Stop", "SessionEnd"}
    entry = obj["hooks"]["Stop"][0]
    assert entry["hooks"][0]["type"] == "command"
    assert "dispatcher.py" in entry["hooks"][0]["command"]
    assert "--harness claude-code" in entry["hooks"][0]["command"]
    # our managed marker records exactly the events we added (for surgical removal)
    assert obj["_mem0_companion"]["events"] == sorted(obj["hooks"])


def test_render_claude_hooks_rejects_unknown_coverage():
    with pytest.raises(ValueError):
        install.render_claude_hooks("py", "d.py", coverage="nope")


def test_render_claude_hooks_routes_data_dir(tmp_path):
    """Per-harness installs keep separate data dirs (DESIGN §10.2)."""
    obj = install.render_claude_hooks("py", "d.py", coverage="minimum",
                                      data_dir=str(tmp_path / "claude-code-plugin"))
    cmd = obj["hooks"]["Stop"][0]["hooks"][0]["command"]
    assert "--plugin-data-dir" in cmd
    assert "claude-code-plugin" in cmd


def test_render_codex_notify_routes_data_dir(tmp_path):
    argv = install.render_codex_notify("py", "d.py",
                                       data_dir=str(tmp_path / "codex-plugin"))
    assert "--plugin-data-dir" in argv
    assert any("codex-plugin" in a for a in argv)


def test_merge_claude_block_preserves_foreign_hooks(tmp_path):
    settings = {
        "model": "opus",
        "hooks": {
            "PreToolUse": [
                {"matcher": "*", "hooks": [{"type": "command", "command": "user-hook"}]}
            ]
        },
    }
    block = install.render_claude_hooks("py", "d.py", coverage="minimum")
    merged = install.merge_claude_block(settings, block)
    # foreign PreToolUse untouched, our events added alongside
    assert merged["model"] == "opus"
    assert merged["hooks"]["PreToolUse"][0]["hooks"][0]["command"] == "user-hook"
    assert "Stop" in merged["hooks"]
    assert merged["_mem0_companion"]["events"] == block["_mem0_companion"]["events"]


def test_remove_claude_block_leaves_foreign_hooks(tmp_path):
    # TDD §0 item 18: the Stop group must be a genuine managed group (surgical
    # group-level removal keeps unmarked foreign groups on shared events).
    managed = install.render_claude_hooks("py", "dispatcher.py",
                                          coverage="minimum")["hooks"]["Stop"]
    settings = {
        "hooks": {
            "PreToolUse": [
                {"matcher": "*", "hooks": [{"type": "command", "command": "user-hook"}]}
            ],
            "Stop": managed,
        },
        "_mem0_companion": {"events": ["Stop"]},
    }
    out = install.remove_claude_block(settings)
    assert "Stop" not in out["hooks"]
    assert out["hooks"]["PreToolUse"][0]["hooks"][0]["command"] == "user-hook"
    assert "_mem0_companion" not in out


def test_remove_claude_block_absent_is_noop():
    settings = {"hooks": {"PreToolUse": [{"hooks": [{"type": "command", "command": "x"}]}]}}
    out = install.remove_claude_block(settings)
    assert out == settings


# ----------------------------------------------------------------- Codex notify + MCP


def test_render_codex_notify_is_argv_array():
    arr = install.render_codex_notify(r"C:\py\python.exe", r"C:\adp\dispatcher.py")
    assert arr[0] == r"C:\py\python.exe"
    assert arr[1] == r"C:\adp\dispatcher.py"
    assert "notify" in arr
    assert "--harness" in arr and "codex" in arr


def test_set_codex_notify_refuses_foreign_notify():
    """Codex honours one notify key and TOML rejects a duplicate: refuse, never edit."""
    original = (
        'model = "gpt-5"\n'
        "notify = [\"C:/old/hook.exe\", \"arg\"]\n"
        "\n[projects.'c:\\\\x']\ntrust_level = 'trusted'\n"
    )
    with pytest.raises(ValueError, match="notify"):
        install.set_codex_notify(original, ["C:/py/python.exe", "C:/d.py", "notify"])


def test_set_codex_notify_replaces_only_our_line():
    original = (
        'model = "gpt-5"\n'
        "# mem0-companion:notify\n"
        'notify = ["C:/old/python.exe", "C:/old/d.py", "notify"]\n'
        "\n[projects.'c:\\\\x']\ntrust_level = 'trusted'\n"
    )
    new = install.set_codex_notify(original, ["C:/py/python.exe", "C:/d.py", "notify"])
    assert new.count("notify =") == 1
    assert "old" not in new
    assert new.count("mem0-companion:notify") == 1
    assert '"C:/py/python.exe"' in new
    assert "trust_level" in new


def test_set_codex_notify_stays_top_level():
    """Appending inside a trailing table would create projects.notify (invalid)."""
    original = "[projects.'c:\\\\x']\ntrust_level = 'trusted'\n"
    new = install.set_codex_notify(original, ["py", "d.py", "notify"])
    lines = new.splitlines()
    assert lines[0] == "# mem0-companion:notify"
    assert lines[1].startswith("notify =")
    assert lines.index("[projects.'c:\\\\x']") > 1


def test_set_codex_notify_is_idempotent():
    once = install.set_codex_notify('model = "gpt-5"\n', ["py", "d.py", "notify"])
    twice = install.set_codex_notify(once, ["py", "d.py", "notify"])
    assert twice.count("mem0-companion:notify") == 1
    assert twice.count("notify =") == 1


def test_set_codex_notify_appends_when_absent():
    original = 'model = "gpt-5"\n'
    new = install.set_codex_notify(original, ["py", "d.py", "notify"])
    assert "notify =" in new
    assert 'model = "gpt-5"' in new


def test_remove_codex_notify_only_ours():
    original = (
        'model = "gpt-5"\n'
        "# mem0-companion:notify\n"
        'notify = ["py", "d.py", "notify"]\n'
        'notify = ["C:/keep.exe"]\n'
    )
    new = install.remove_codex_notify(original)
    assert "mem0-companion:notify" not in new
    assert "keep.exe" in new
    assert 'notify = ["py"' not in new


def test_set_codex_mcp_server_idempotent():
    original = 'model = "gpt-5"\n'
    entry = {"command": "py", "args": ["d.py"]}
    once = install.set_codex_mcp_server(original, "mem0-companion", entry)
    twice = install.set_codex_mcp_server(once, "mem0-companion", entry)
    assert once.count("[mcp_servers.mem0-companion]") == 1
    assert twice.count("[mcp_servers.mem0-companion]") == 1
    assert "mem0-companion" in once
    # foreign content preserved
    assert 'model = "gpt-5"' in twice


def test_remove_codex_mcp_server_only_ours():
    original = (
        'model = "gpt-5"\n'
        "# mem0-companion:mcp:mem0-companion\n"
        "[mcp_servers.mem0-companion]\ncommand = \"py\"\n"
        "[mcp_servers.other]\ncommand = \"keep\"\n"
    )
    new = install.remove_codex_mcp_server(original, "mem0-companion")
    assert "[mcp_servers.mem0-companion]" not in new
    assert "[mcp_servers.other]" in new
    assert "keep" in new


# ----------------------------------------------------------------- uninstall verb


def test_uninstall_claude_removes_block_and_mcp(tmp_path):
    settings = tmp_path / "settings.json"
    block = install.render_claude_hooks("py", "d.py")
    merged = install.merge_claude_block(
        {"hooks": {"PreToolUse": [{"hooks": [{"type": "command", "command": "keep"}]}]},
         "model": "x"}, block)
    settings.write_text(json.dumps(merged), encoding="utf-8")
    mcp = tmp_path / ".claude.json"
    mcp.write_text(json.dumps({"mcpServers": {"mem0-companion": {"command": "py"},
                                              "other": {"command": "k"}}}),
                   encoding="utf-8")
    res = install.uninstall(hooks_file=tmp_path / "absent.json", mcp_json=mcp,
                            settings=settings)
    assert res["status"] == "removed"
    data = json.loads(settings.read_text(encoding="utf-8"))
    assert "_mem0_companion" not in data
    assert "Stop" not in data.get("hooks", {})
    assert data["hooks"]["PreToolUse"]  # foreign hook preserved
    assert data["model"] == "x"
    servers = json.loads(mcp.read_text(encoding="utf-8"))["mcpServers"]
    assert "mem0-companion" not in servers and "other" in servers


def test_uninstall_claude_foreign_settings_skipped(tmp_path):
    settings = tmp_path / "settings.json"
    settings.write_text(json.dumps({"hooks": {"Stop": []}}), encoding="utf-8")
    res = install.uninstall(hooks_file=tmp_path / "absent.json",
                            mcp_json=tmp_path / "mcp.json", settings=settings)
    assert res["status"] == "skipped"
    assert json.loads(settings.read_text(encoding="utf-8")) == {"hooks": {"Stop": []}}


def test_uninstall_codex_removes_notify_and_mcp(tmp_path):
    cfg = tmp_path / "config.toml"
    text = install.set_codex_mcp_server(
        install.set_codex_notify('model = "gpt-5"\n', ["py", "d.py", "notify"]),
        "mem0-companion", {"command": "py", "args": ["d.py"]})
    cfg.write_text(text, encoding="utf-8")
    res = install.uninstall(hooks_file=tmp_path / "absent.json",
                            mcp_json=tmp_path / "mcp.json", config_toml=cfg)
    assert res["status"] == "removed"
    new = cfg.read_text(encoding="utf-8")
    assert "mem0-companion" not in new
    assert 'model = "gpt-5"' in new


# ----------------------------------------------------------------- scope upgrade policy


def _write_cfg(path, obj):
    path.write_text(json.dumps(obj), encoding="utf-8")


def test_upgrade_scope_legacy_repo_backups_and_upgrades(tmp_path):
    cfg = tmp_path / "config.json"
    _write_cfg(cfg, {"search_scope": "repo", "user_id": "frank"})
    res = install.upgrade_scope(cfg)
    assert res["status"] == "upgraded"
    data = json.loads(cfg.read_text(encoding="utf-8"))
    assert data["search_scope"] == "global"
    assert data["search_scope_source"] == "default"
    assert data["user_id"] == "frank"  # identity untouched
    backups = list(tmp_path.glob("config.json.*"))
    assert backups, "expected a timestamped backup of config.json"


def test_upgrade_scope_user_marked_repo_preserved(tmp_path):
    cfg = tmp_path / "config.json"
    _write_cfg(cfg, {"search_scope": "repo", "search_scope_source": "user"})
    res = install.upgrade_scope(cfg)
    assert res["status"] == "preserved"
    data = json.loads(cfg.read_text(encoding="utf-8"))
    assert data["search_scope"] == "repo"
    assert not list(tmp_path.glob("config.json.*"))  # no backup, no write


def test_upgrade_scope_dir_mine_preserved(tmp_path):
    cfg = tmp_path / "config.json"
    _write_cfg(cfg, {"search_scope": "dir"})
    res = install.upgrade_scope(cfg)
    assert res["status"] == "preserved"
    assert json.loads(cfg.read_text(encoding="utf-8"))["search_scope"] == "dir"


def test_upgrade_scope_already_global_is_noop(tmp_path):
    cfg = tmp_path / "config.json"
    _write_cfg(cfg, {"search_scope": "global", "search_scope_source": "default"})
    res = install.upgrade_scope(cfg)
    assert res["status"] == "noop"


def test_upgrade_scope_dry_run_writes_nothing(tmp_path):
    cfg = tmp_path / "config.json"
    _write_cfg(cfg, {"search_scope": "repo"})
    before = cfg.read_text(encoding="utf-8")
    res = install.upgrade_scope(cfg, dry_run=True)
    assert res["status"] == "would-upgrade"
    assert cfg.read_text(encoding="utf-8") == before
    assert not list(tmp_path.glob("config.json.*"))


# ----------------------------------------------------------------- preflight harness detect


def test_detect_harness_binary_uses_version_probe(monkeypatch):
    calls = {}

    def fake_run(cmd, **kw):
        calls["cmd"] = cmd

        class P:
            returncode = 0

        return P()

    monkeypatch.setattr(install.subprocess, "run", fake_run)
    assert install.detect_harness_binary("claude-code") is True
    assert calls["cmd"][0] == "claude" and "--version" in calls["cmd"]
    assert install.detect_harness_binary("codex") is True
    assert calls["cmd"][0] == "codex"


def test_detect_harness_binary_missing_returns_false(monkeypatch):
    def boom(cmd, **kw):
        raise FileNotFoundError(cmd)

    monkeypatch.setattr(install.subprocess, "run", boom)
    assert install.detect_harness_binary("claude-code") is False


def test_detect_harness_binary_vscode_always_true():
    # vscode/copilot-cli need no external binary probe
    assert install.detect_harness_binary("vscode") is True
    assert install.detect_harness_binary("copilot-cli") is True


def test_duplicate_engine_detected_from_claude_settings(tmp_path):
    settings = tmp_path / "settings.json"
    settings.write_text(json.dumps({
        "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "mem0 plugin run"}]}]}
    }), encoding="utf-8")
    assert install.detect_duplicate_engine("claude-code", settings=settings) is True


def test_duplicate_engine_absent_when_only_ours(tmp_path):
    settings = tmp_path / "settings.json"
    settings.write_text(json.dumps({
        "hooks": {"Stop": [{"hooks": [{"type": "command",
                                       "command": "python C:/adp/mem0_adapter/dispatcher.py stop --harness claude-code"}]}]},
        "_mem0_companion": {"events": ["Stop"]},
    }), encoding="utf-8")
    assert install.detect_duplicate_engine("claude-code", settings=settings) is False


# ----------------------------------------------------------------- CLI wiring


def test_cli_render_write_harness_claude(tmp_path, capsys):
    target = tmp_path / "settings.json"
    target.write_text(json.dumps({"model": "opus"}), encoding="utf-8")
    rc = install.main([
        "render-write", "--harness", "claude-code",
        "--python", "py", "--dispatcher", "d.py",
        "--coverage", "minimum", "--target", str(target), "--force", "false",
    ])
    assert rc == 0
    data = json.loads(target.read_text(encoding="utf-8"))
    assert data["model"] == "opus"
    assert "_mem0_companion" in data
    assert "Stop" in data["hooks"]


def test_cli_register_mcp_harness_claude(tmp_path):
    mcp = tmp_path / ".claude.json"
    mcp.write_text(json.dumps({"mcpServers": {}}), encoding="utf-8")
    entry = tmp_path / "entry.json"
    entry.write_text(json.dumps({"command": "py", "args": ["d.py"]}), encoding="utf-8")
    rc = install.main([
        "register-mcp", "--harness", "claude-code",
        "--mcp-json", str(mcp), "--name", "mem0-companion", "--entry-file", str(entry),
    ])
    assert rc == 0
    data = json.loads(mcp.read_text(encoding="utf-8"))
    assert "mem0-companion" in data["mcpServers"]


def test_cli_upgrade_scope(tmp_path, capsys):
    cfg = tmp_path / "config.json"
    _write_cfg(cfg, {"search_scope": "repo"})
    rc = install.main(["upgrade-scope", "--config", str(cfg)])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["status"] == "upgraded"


# ------------------------------------------------ HP-5/6/7: Claude/Codex parity (T-INS-CC)


def test_remove_claude_block_preserves_foreign_hook_on_same_event():
    """T-INS-CC-01: surgical group-level removal."""
    block = install.render_claude_hooks("py", "dispatcher.py", coverage="medium")
    settings = {
        "hooks": {
            "Stop": [
                {"matcher": "*", "hooks": [{"type": "command", "command": "user-stop-hook"}]},
            ],
            "PreToolUse": [
                {"matcher": "*", "hooks": [{"type": "command", "command": "user-hook"}]}
            ],
        },
    }
    foreign_pre = json.loads(json.dumps(settings["hooks"]["PreToolUse"]))
    merged = install.merge_claude_block(settings, block)
    out = install.remove_claude_block(merged)
    # foreign Stop group survives; managed dispatcher group is gone
    stop_cmds = [h["command"] for g in out["hooks"]["Stop"] for h in g["hooks"]]
    assert stop_cmds == ["user-stop-hook"]
    # PreToolUse byte-identical
    assert out["hooks"]["PreToolUse"] == foreign_pre
    assert "_mem0_companion" not in out


def test_remove_claude_block_handles_managed_by_marker_group():
    """T-INS-CC-02: group-level _managed_by marker removal even with odd commands."""
    settings = {
        "hooks": {
            "Stop": [
                {"_managed_by": "mem0-companion",
                 "hooks": [{"type": "command", "command": "totally-different wording"}]},
                {"hooks": [{"type": "command", "command": "keep-me"}]},
            ],
            "UserPromptSubmit": [
                {"_mem0_companion": True,
                 "hooks": [{"type": "command", "command": "other wording"}]},
            ],
        },
        "_mem0_companion": {"events": ["Stop", "UserPromptSubmit"]},
    }
    out = install.remove_claude_block(settings)
    stop_cmds = [h["command"] for g in out["hooks"]["Stop"] for h in g["hooks"]]
    assert stop_cmds == ["keep-me"]
    assert "UserPromptSubmit" not in out["hooks"]
    assert "_mem0_companion" not in out


def test_claude_coverage_includes_session_start_in_medium_and_full():
    """T-INS-CC-03"""
    for cov in ("medium", "full"):
        obj = install.render_claude_hooks("py", "dispatcher.py", coverage=cov)
        assert "SessionStart" in obj["hooks"], cov
        entry = obj["hooks"]["SessionStart"][0]["hooks"][0]
        assert "session-start --harness claude-code" in entry["command"]
        assert entry["timeout"] == 6
    minimum = install.render_claude_hooks("py", "dispatcher.py", coverage="minimum")
    assert "SessionStart" not in minimum["hooks"]


def test_detect_claude_conflicts_flags_claude_mem_plugin():
    """T-INS-CC-04"""
    on = install.detect_claude_conflicts(
        {"enabledPlugins": {"claude-mem@thedotmack": True}})
    assert on and any("claude-mem" in w for w in on)
    assert install.detect_claude_conflicts(
        {"enabledPlugins": {"claude-mem@thedotmack": False}}) == []
    assert install.detect_claude_conflicts({}) == []


def test_codex_hooks_render_targets_and_shape(tmp_path):
    """T-INS-CC-05"""
    t = install.harness_targets("codex", home=tmp_path, appdata=tmp_path)
    assert t["hooks"].name == "hooks.json"
    assert t["hooks"].parent.name == ".codex"

    obj = install.render_codex_hooks(
        "py", "dispatcher.py", data_dir=str(tmp_path / "codex-plugin"))
    hooks = obj["hooks"]
    assert set(hooks) == {"SessionStart", "UserPromptSubmit", "PreCompact", "Stop"}
    assert hooks["SessionStart"][0]["hooks"][0]["timeout"] == 10
    assert hooks["UserPromptSubmit"][0]["hooks"][0]["timeout"] == 15
    assert hooks["PreCompact"][0]["hooks"][0]["timeout"] == 10
    assert hooks["Stop"][0]["hooks"][0]["timeout"] == 15
    assert "flush --reason pre-compact" in hooks["PreCompact"][0]["hooks"][0]["command"]
    for event, groups in hooks.items():
        cmd = groups[0]["hooks"][0]["command"]
        assert "--harness codex" in cmd, event
        assert f'--plugin-data-dir "{tmp_path / "codex-plugin"}"' in cmd, event


def test_codex_hooks_merge_remove_preserve_foreign_and_idempotent():
    """T-INS-CC-06"""
    block = install.render_codex_hooks("py", "dispatcher.py", data_dir="D:/dd")
    settings = {
        "hooks": {
            "Stop": [{"hooks": [{"type": "command", "command": "user-stop"}]}],
            "UserPromptSubmit": [{"hooks": [{"type": "command", "command": "user-prompt"}]}],
            "PreToolUse": [{"hooks": [{"type": "command", "command": "user-pre"}]}],
        },
    }
    merged = install.merge_codex_hooks(settings, block)
    merged2 = install.merge_codex_hooks(merged, block)
    for event in ("Stop", "UserPromptSubmit"):
        groups = merged2["hooks"][event]
        cmds = [h["command"] for g in groups for h in g["hooks"]]
        assert sum(1 for c in cmds if "dispatcher.py" in c) == 1, event
        assert "user-stop" in cmds or "user-prompt" in cmds
    assert merged2["hooks"]["PreToolUse"][0]["hooks"][0]["command"] == "user-pre"

    out = install.remove_codex_hooks(merged2)
    for event in ("Stop", "UserPromptSubmit"):
        cmds = [h["command"] for g in out["hooks"][event] for h in g["hooks"]]
        assert not any("dispatcher.py" in c for c in cmds), event
        assert any(c.startswith("user-") for c in cmds), event
    assert out["hooks"]["PreToolUse"][0]["hooks"][0]["command"] == "user-pre"


def test_set_codex_feature_flag_matrix():
    """T-INS-CC-07"""
    # empty text
    out = install.set_codex_feature_flag("")
    assert "[features]" in out and "codex_hooks = true" in out
    # existing [features] with other keys
    text = '[features]\nother = false\n\n[mcp_servers.x]\ncmd = "y"\n'
    out = install.set_codex_feature_flag(text)
    assert "codex_hooks = true" in out
    assert "other = false" in out and "[mcp_servers.x]" in out
    assert out.count("codex_hooks") == 1
    # existing false -> true
    out = install.set_codex_feature_flag('[features]\ncodex_hooks = false\n')
    assert "codex_hooks = true" in out and "false" not in out
    # existing true -> unchanged
    text = '[features]\ncodex_hooks = true\n'
    assert install.set_codex_feature_flag(text) == text
    # idempotent
    once = install.set_codex_feature_flag('[features]\nother = 1\n')
    assert install.set_codex_feature_flag(once) == once


def test_codex_mcp_server_args_include_data_dir(tmp_path):
    """T-INS-CC-08: entry built like the installer carries --data-dir."""
    dd = tmp_path / "codex-plugin"
    entry = {"command": "py", "args": ["server.py", "--data-dir", str(dd)]}
    text = '[mcp_servers.other]\ncmd = "keep"\n'
    out = install.set_codex_mcp_server(text, "mem0-companion", entry)
    # TOML basic strings escape backslashes, so compare against the rendered form
    assert "--data-dir" in out and json.dumps(str(dd)) in out
    assert '[mcp_servers.other]' in out and 'cmd = "keep"' in out

    # static contract: install.ps1 builds the MCP entry with --data-dir per harness
    src = (ROOT / "scripts" / "install.ps1").read_text(encoding="utf-8")
    loop = src.split("foreach ($h in $Harnesses)")[-1]
    assert "--data-dir" in loop
    assert "$McpEntry, '--data-dir', $dd" in loop or \
        '$McpEntry, "--data-dir", $dd' in loop


def test_upsert_and_remove_instruction_block_preserve_existing_content(tmp_path):
    """T-INS-CC-09"""
    path = tmp_path / "CLAUDE.md"
    path.write_text("# My rules\n\nkeep this exact text.\n", encoding="utf-8")
    block_a = "<!-- mem0-companion:start -->\n## Memory A\n<!-- mem0-companion:end -->"
    block_b = "<!-- mem0-companion:start -->\n## Memory B\n<!-- mem0-companion:end -->"

    r1 = install.upsert_instruction_block(path, block_a)
    assert r1["status"] in ("created", "appended")
    text = path.read_text(encoding="utf-8")
    assert text.startswith("# My rules\n\nkeep this exact text.")
    assert "## Memory A" in text

    r2 = install.upsert_instruction_block(path, block_a)
    assert r2["status"] == "unchanged"
    assert path.read_text(encoding="utf-8") == text

    r3 = install.upsert_instruction_block(path, block_b)
    assert r3["status"] in ("replaced", "updated")
    text3 = path.read_text(encoding="utf-8")
    assert "## Memory B" in text3 and "## Memory A" not in text3
    assert text3.startswith("# My rules\n\nkeep this exact text.")

    r4 = install.remove_instruction_block(path)
    assert r4["status"] == "removed"
    text4 = path.read_text(encoding="utf-8")
    assert "mem0-companion" not in text4
    assert "# My rules" in text4 and "keep this exact text." in text4

    # remove on absent path: no file created
    missing = tmp_path / "AGENTS.md"
    r5 = install.remove_instruction_block(missing)
    assert r5["status"] == "absent"
    assert not missing.exists()

    # upsert on absent path: creates file with markers
    r6 = install.upsert_instruction_block(missing, block_a)
    assert missing.is_file()
    assert "mem0-companion:start" in missing.read_text(encoding="utf-8")


def test_instruction_block_template_contains_verbatim_and_tags_guidance():
    """T-INS-CC-10"""
    for rel in ("docs/design-and-specs/templates/copilot-instructions-memory.md",
                ".github/copilot-instructions.md"):
        text = (ROOT / rel).read_text(encoding="utf-8")
        assert "mem0-companion:start" in text and "mem0-companion:end" in text, rel
        assert "verbatim" in text, rel
        assert "tag_match" in text, rel
        assert "tags" in text, rel
        # no stale instruction telling the agent to USE mem0-local
        assert "add_memory" not in text or "Do not use" in text, rel


def test_codex_render_write_merge_and_uninstall_roundtrip(tmp_path):
    """T-INS-CC-13: CLI render-write/remove-hooks for codex hooks.json."""
    import os
    import subprocess

    hooks = tmp_path / ".codex" / "hooks.json"
    hooks.parent.mkdir(parents=True)
    hooks.write_text(json.dumps({
        "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "user-stop"}]}]}
    }), encoding="utf-8")

    env = {**os.environ, "PYTHONPATH": str(ROOT / "adapter")}
    base = [sys.executable, "-m", "mem0_adapter.install"]
    proc = subprocess.run(
        base + ["render-write", "--harness", "codex", "--target", str(hooks),
                "--python", "py", "--dispatcher", "dispatcher.py",
                "--data-dir", str(tmp_path / "codex-plugin")],
        capture_output=True, text=True, timeout=60, env=env)
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout)["status"] == "written"
    merged = json.loads(hooks.read_text(encoding="utf-8"))
    assert "SessionStart" in merged["hooks"]
    stop_cmds = [h["command"] for g in merged["hooks"]["Stop"] for h in g["hooks"]]
    assert "user-stop" in stop_cmds
    assert any("dispatcher.py" in c for c in stop_cmds)
    # backup created because the file pre-existed
    assert (hooks.parent / "hooks.json.mem0-companion.bak").is_file()

    proc = subprocess.run(
        base + ["remove-hooks", "--harness", "codex", "--target", str(hooks)],
        capture_output=True, text=True, timeout=60, env=env)
    assert proc.returncode == 0, proc.stderr
    out = json.loads(hooks.read_text(encoding="utf-8"))
    assert "SessionStart" not in out.get("hooks", {})
    stop_cmds = [h["command"] for g in out["hooks"]["Stop"] for h in g["hooks"]]
    assert stop_cmds == ["user-stop"]

    # static contract: install.ps1 hooks branch passes --data-dir; config branch
    # invokes set-codex-features
    src = (ROOT / "scripts" / "install.ps1").read_text(encoding="utf-8")
    assert "set-codex-features" in src
    hooks_branch = src.split("if ($t.hooks) {")[-1].split("if (")[0]
    assert "--data-dir" in hooks_branch


# ------------------------------------------------------- HP-7 instruction block CLI (Phase 4 A1)


def test_instruction_block_constant_matches_template():
    """A1: install.INSTRUCTION_BLOCK is canonical and marker-fenced (HP-7)."""
    block = install.INSTRUCTION_BLOCK
    assert install.INSTRUCTION_START in block and install.INSTRUCTION_END in block
    for needle in ("memory_add", "verbatim", "tag_match", "memory_sources",
                   "conversation_open", "mem0-local"):
        assert needle in block


def test_upsert_and_remove_instruction_cli(tmp_path):
    """A1: upsert-instruction / remove-instruction CLI verbs over the helpers."""
    import os
    import subprocess

    target = tmp_path / "CLAUDE.md"
    target.write_text("# my rules\n\nkeep me\n", encoding="utf-8")
    env = {**os.environ, "PYTHONPATH": str(ROOT / "adapter")}
    base = [sys.executable, "-m", "mem0_adapter.install"]

    proc = subprocess.run(
        base + ["upsert-instruction", "--path", str(target)],
        capture_output=True, text=True, timeout=60, env=env)
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout)["status"] == "appended"
    text = target.read_text(encoding="utf-8")
    assert "# my rules" in text and install.INSTRUCTION_START in text

    proc = subprocess.run(
        base + ["upsert-instruction", "--path", str(target)],
        capture_output=True, text=True, timeout=60, env=env)
    assert json.loads(proc.stdout)["status"] == "unchanged"

    proc = subprocess.run(
        base + ["remove-instruction", "--path", str(target)],
        capture_output=True, text=True, timeout=60, env=env)
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout)["status"] == "removed"
    text = target.read_text(encoding="utf-8")
    assert install.INSTRUCTION_START not in text
    assert "# my rules" in text and "keep me" in text


def test_install_ps1_upserts_instruction_files_per_harness():
    """A1 static contract: install.ps1 upserts CLAUDE.md / AGENTS.md; uninstall removes."""
    src = (ROOT / "scripts" / "install.ps1").read_text(encoding="utf-8")
    assert "upsert-instruction" in src
    assert "CLAUDE.md" in src
    assert "AGENTS.md" in src
    # derived from the harness target dirs, not new params
    assert "$t.settings" in src and "$t.config" in src
    uns = (ROOT / "scripts" / "uninstall.ps1").read_text(encoding="utf-8")
    assert "remove-instruction" in uns


def _ps1_function_body(src: str, name: str) -> str:
    """Text of a top-level function, from its header to the next `function `."""
    start = src.index(f"function {name}")
    nxt = src.find("function ", start + len(f"function {name}"))
    return src[start:nxt if nxt != -1 else len(src)]


def test_install_ps1_passes_base_data_dir_and_preserves_vscode_host_under_all():
    """T-EC-07 (EC-6): install.ps1 keeps host='vscode'/source_agent=$SourceAgent
    for copilot-cli when vscode is also installed, and seeds sibling configs
    with --base-data-dir. No new param(...) switches (TC-INS-07)."""
    import shutil
    import subprocess

    src = (ROOT / "scripts" / "install.ps1").read_text(encoding="utf-8")

    assert "function Get-HarnessHost" in src
    host_body = _ps1_function_body(src, "Get-HarnessHost")
    assert "'copilot-cli'" in host_body
    assert "$Harnesses -contains 'vscode'" in host_body
    assert "'vscode'" in host_body
    assert "'copilot-cli'" in host_body  # alone-fallback branch

    agent_body = _ps1_function_body(src, "Get-HarnessSourceAgent")
    assert "$Harnesses -contains 'vscode'" in agent_body
    assert "$SourceAgent" in agent_body
    assert "'copilot-cli'" in agent_body  # alone-fallback branch

    assert "host = (Get-HarnessHost $h)" in src
    assert "source_agent = (Get-HarnessSourceAgent $h)" in src

    # write-config invocation conditionally appends --base-data-dir $DataDir
    wc_block = src.split("write-config", 1)[1].split("Invoke-AdapterJson", 1)[0]
    assert "$dd -ne $DataDir" in wc_block or "$dd -ne $DataDir" in src
    # the conditional and the flag must live in the same config-write region
    region = src.split("# 4. Write config.json", 1)[1].split("# 5.", 1)[0]
    assert "$dd -ne $DataDir" in region
    assert "--base-data-dir" in region

    # optional: still valid PowerShell when pwsh is available
    pwsh = shutil.which("pwsh") or shutil.which("powershell")
    if pwsh:
        proc = subprocess.run(
            [pwsh, "-NoProfile", "-Command",
            "$errs=$null; [System.Management.Automation.Language.Parser]"
            "::ParseFile('" + str(ROOT / "scripts" / "install.ps1") +
            "',[ref]$null,[ref]$errs); if($errs.Count){$errs|ForEach-Object{Write-Host $_};exit 1}"],
            capture_output=True, text=True, timeout=120)
        assert proc.returncode == 0, proc.stdout + proc.stderr
