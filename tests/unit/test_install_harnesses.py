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
    settings = {
        "hooks": {
            "PreToolUse": [
                {"matcher": "*", "hooks": [{"type": "command", "command": "user-hook"}]}
            ],
            "Stop": [{"hooks": [{"type": "command", "command": "mine"}]}],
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
