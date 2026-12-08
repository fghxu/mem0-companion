"""Install/uninstall logic tests (DESIGN §17). TC-INS-01..06.

The PowerShell wrapper is a thin driver; the correctness-critical logic (hooks render,
idempotent MCP edit, surgical uninstall, pre-flight abort) is pure Python and tested here.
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


# ---------------------------------------------------------------- TC-INS-03 hooks render


def test_ins_03_medium_has_8_entries_absolute_quoted():
    obj = install.render_hooks(r"C:\py\python.exe", r"C:\git\mem0-companion\adapter\mem0_adapter\dispatcher.py",
                               coverage="medium")
    hooks = obj["hooks"]
    assert len(hooks) == 8  # 4 event pairs x 2 dialects
    for name in ("sessionStart", "SessionStart", "userPromptSubmitted", "UserPromptSubmit",
                 "agentStop", "Stop", "preCompact", "PreCompact"):
        assert name in hooks
    # absolute quoted dispatcher path in every command
    for entries in hooks.values():
        cmd = entries[0]["hooks"][0]["command"]
        assert '"C:\\git\\mem0-companion\\adapter\\mem0_adapter\\dispatcher.py"' in cmd
    # timeouts 6/6/3/3
    assert hooks["sessionStart"][0]["hooks"][0]["timeout"] == 6
    assert hooks["userPromptSubmitted"][0]["hooks"][0]["timeout"] == 6
    assert hooks["agentStop"][0]["hooks"][0]["timeout"] == 3
    assert hooks["preCompact"][0]["hooks"][0]["timeout"] == 3


def test_render_minimum_and_full():
    assert len(install.render_hooks("py", "d", coverage="minimum")["hooks"]) == 4
    assert len(install.render_hooks("py", "d", coverage="full")["hooks"]) == 16
    with pytest.raises(ValueError):
        install.render_hooks("py", "d", coverage="bogus")


# ---------------------------------------------------------------- TC-INS-01 idempotent


def test_ins_01_hooks_regenerated_identically(tmp_path):
    obj = install.render_hooks("py", "d", coverage="medium")
    target = tmp_path / "hooks" / "mem0-adapter.json"
    r1 = install.write_hooks_file(target, obj)
    assert r1["status"] == "written"
    first = target.read_text(encoding="utf-8")
    r2 = install.write_hooks_file(target, obj)  # same content -> allowed
    assert r2["status"] == "written"
    assert target.read_text(encoding="utf-8") == first


def test_ins_01_mcp_entry_not_duplicated(tmp_path):
    mcp = tmp_path / "mcp.json"
    entry = {"command": "python", "args": ["server.py"]}
    install.register_mcp(mcp, "mem0-companion", entry)
    install.register_mcp(mcp, "mem0-companion", entry)
    install.register_mcp(mcp, "mem0-companion", entry)
    data = json.loads(mcp.read_text(encoding="utf-8"))
    names = [k for k in data["mcpServers"] if k == "mem0-companion"]
    assert names == ["mem0-companion"]  # single entry


# ---------------------------------------------------------------- TC-INS-02 pre-flight abort


def test_ins_02_preflight_qdrant_down_aborts():
    pf = install.pre_flight(qdrant_ok=False, llm_ok=True, venv_import_ok=True,
                            hooks_dir_ok=True, vendor_check_ok=True)
    assert pf["ok"] is False and "qdrant" in pf["failed"]


def test_preflight_llm_optional_when_not_required():
    pf = install.pre_flight(qdrant_ok=True, llm_ok=False, venv_import_ok=True,
                            hooks_dir_ok=True, vendor_check_ok=True, llm_required=False)
    assert pf["ok"] is True and pf["failed"] == []


# ---------------------------------------------------------------- TC-INS-04 surgical uninstall


def test_ins_04_uninstall_removes_only_managed(tmp_path):
    hooks = tmp_path / "hooks" / "mem0-adapter.json"
    obj = install.render_hooks("py", "d")
    install.write_hooks_file(hooks, obj)
    mcp = tmp_path / "mcp.json"
    install.register_mcp(mcp, "mem0-local", {"command": "keep"})
    install.register_mcp(mcp, "mem0-companion", {"command": "ours"})
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    (data_dir / "provenance.db").write_text("keep", encoding="utf-8")

    res = install.uninstall(hooks_file=hooks, mcp_json=mcp, data_dir=data_dir)
    assert not hooks.exists()  # managed hooks removed
    after = json.loads(mcp.read_text(encoding="utf-8"))
    assert "mem0-companion" not in after["mcpServers"]
    assert after["mcpServers"]["mem0-local"] == {"command": "keep"}  # untouched
    assert (data_dir / "provenance.db").is_file()  # data preserved


def test_uninstall_refuses_non_managed_hooks(tmp_path):
    hooks = tmp_path / "hooks" / "mem0-adapter.json"
    hooks.parent.mkdir(parents=True)
    hooks.write_text(json.dumps({"version": 1, "hooks": {}}), encoding="utf-8")  # no marker
    res = install.uninstall(hooks_file=hooks, mcp_json=tmp_path / "mcp.json")
    assert hooks.is_file()  # not ours -> left alone
    assert any(s["reason"] == "not-managed" for s in res["skipped"])


# ---------------------------------------------------------------- TC-INS-05 coexistence


def test_ins_05_other_hooks_file_untouched(tmp_path):
    (tmp_path / "hooks").mkdir(parents=True, exist_ok=True)
    other = tmp_path / "hooks" / "pre-tool-hook.json"
    original = json.dumps({"version": 1, "hooks": {"Stop": []}}, indent=2)
    other.write_text(original, encoding="utf-8")
    ours = tmp_path / "hooks" / "mem0-adapter.json"
    install.write_hooks_file(ours, install.render_hooks("py", "d"))
    install.uninstall(hooks_file=ours, mcp_json=tmp_path / "mcp.json")
    assert other.read_text(encoding="utf-8") == original  # byte-identical


def test_write_hooks_refuses_non_managed(tmp_path):
    target = tmp_path / "hooks" / "mem0-adapter.json"
    target.parent.mkdir(parents=True)
    target.write_text(json.dumps({"version": 1, "hooks": {}}), encoding="utf-8")  # user's own
    res = install.write_hooks_file(target, install.render_hooks("py", "d"))
    assert res["status"] == "refused" and res["reason"] == "not-managed"


# ---------------------------------------------------------------- config + install-state


# ---------------------------------------------------------------- TC-INS-06 doc lint


def test_ins_06_every_param_documented():
    import re

    ps1 = (ROOT / "scripts" / "install.ps1").read_text(encoding="utf-8")
    doc = (ROOT / "docs" / "Installation.md").read_text(encoding="utf-8")
    # params declared in the [CmdletBinding()] param(...) block
    block = re.search(r"param\((.*?)\n\)", ps1, re.DOTALL).group(1)
    params = re.findall(r"\[.*?\]\$(\w+)", block)
    assert params, "no params parsed from install.ps1"
    for name in params:
        # each param must appear as a "### -Name" heading in Installation.md
        assert re.search(rf"^###\s+-{name}\b", doc, re.MULTILINE), \
            f"install.ps1 param -{name} not documented in Installation.md"


def test_write_config_and_state(tmp_path):
    r = install.write_config(tmp_path / "data", {"mem0_install": "C:\\x", "hook_coverage": "medium"})
    cfg = json.loads(Path(r["path"]).read_text(encoding="utf-8"))
    assert cfg["hook_coverage"] == "medium"
    st = install.write_install_state(tmp_path / "data", version="0.1.0", params={"a": 1})
    doc = json.loads(Path(st["path"]).read_text(encoding="utf-8"))
    assert doc["version"] == "0.1.0" and "installed_at" in doc
