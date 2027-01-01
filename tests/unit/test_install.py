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


def test_ins_03_medium_has_5_entries_absolute_quoted():
    """2026-12-09 handoff supersedes the old "both spellings" contract (R-HST-01):
    registering camelCase *and* PascalCase fires every event twice.
    Provenance integrity (PI-3.9) adds sessionEnd to medium and gives the
    stop/end hooks a 6 s budget for the synchronous archive/index pass."""
    obj = install.render_hooks(r"C:\py\python.exe", r"C:\git\mem0-companion\adapter\mem0_adapter\dispatcher.py",
                               coverage="medium")
    hooks = obj["hooks"]
    assert len(hooks) == 5
    for name in ("sessionStart", "userPromptSubmitted", "agentStop", "preCompact",
                 "sessionEnd"):
        assert name in hooks
    for pascal in ("SessionStart", "UserPromptSubmit", "Stop", "PreCompact",
                   "SessionEnd"):
        assert pascal not in hooks
    # absolute quoted dispatcher path in every command
    for entries in hooks.values():
        cmd = entries[0]["hooks"][0]["command"]
        assert '"C:\\git\\mem0-companion\\adapter\\mem0_adapter\\dispatcher.py"' in cmd
    # timeouts 6/6/6/3/6
    assert hooks["sessionStart"][0]["hooks"][0]["timeout"] == 6
    assert hooks["userPromptSubmitted"][0]["hooks"][0]["timeout"] == 6
    assert hooks["agentStop"][0]["hooks"][0]["timeout"] == 6
    assert hooks["preCompact"][0]["hooks"][0]["timeout"] == 3
    assert hooks["sessionEnd"][0]["hooks"][0]["timeout"] == 6


def test_render_minimum_and_full():
    assert len(install.render_hooks("py", "d", coverage="minimum")["hooks"]) == 2
    assert len(install.render_hooks("py", "d", coverage="full")["hooks"]) == 8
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
    key = install._servers_key(data)
    names = [k for k in data[key] if k == "mem0-companion"]
    assert names == ["mem0-companion"]  # single entry


def test_mcp_registers_into_vscode_servers_key(tmp_path):
    """Installation-Findings D13: VS Code's user mcp.json uses `servers`, not
    `mcpServers`. Registering into the wrong key yields an entry the host never
    reads, and uninstall then fails to remove it."""
    mcp = tmp_path / "mcp.json"
    mcp.write_text(json.dumps({"servers": {
        "mem0-local": {"type": "stdio", "command": "keep-me"},
    }}, indent=2), encoding="utf-8")

    entry = {"command": "py", "args": ["conversation_mcp.py"]}
    res = install.register_mcp(mcp, "mem0-companion", entry)
    assert res["status"] == "added"

    data = json.loads(mcp.read_text(encoding="utf-8"))
    assert "mcpServers" not in data, "must not create a second, unread server map"
    assert data["servers"]["mem0-companion"] == entry
    assert data["servers"]["mem0-local"] == {"type": "stdio", "command": "keep-me"}

    # uninstall must find it in the same map
    out = install.unregister_mcp(mcp, "mem0-companion")
    assert out["status"] == "removed"
    assert "mem0-companion" not in json.loads(mcp.read_text(encoding="utf-8"))["servers"]


def test_mcp_registers_into_mcpServers_when_that_is_present(tmp_path):
    """Other MCP clients use `mcpServers`; an existing map of that shape wins."""
    mcp = tmp_path / "mcp.json"
    mcp.write_text(json.dumps({"mcpServers": {"a": {"command": "x"}}}), encoding="utf-8")
    install.register_mcp(mcp, "mem0-companion", {"command": "y"})
    data = json.loads(mcp.read_text(encoding="utf-8"))
    assert "mem0-companion" in data["mcpServers"] and "servers" not in data


# ---------------------------------------------------------------- TC-INS-02 pre-flight abort


def test_ins_02_preflight_qdrant_down_aborts():
    pf = install.pre_flight(qdrant_ok=False, llm_ok=True, venv_import_ok=True,
                            hooks_dir_ok=True, vendor_check_ok=True)
    assert pf["ok"] is False and "qdrant" in pf["failed"]


def test_preflight_llm_optional_when_not_required():
    pf = install.pre_flight(qdrant_ok=True, llm_ok=False, venv_import_ok=True,
                            hooks_dir_ok=True, vendor_check_ok=True, llm_required=False)
    assert pf["ok"] is True and pf["failed"] == []


def test_preflight_can_skip_only_upstream_vendor_check():
    pf = install.pre_flight(qdrant_ok=True, llm_ok=True, venv_import_ok=True,
                            hooks_dir_ok=True, vendor_check_ok=None)
    assert pf["ok"] is True
    assert "vendor_check" not in pf["checks"]

    pf = install.pre_flight(qdrant_ok=False, llm_ok=True, venv_import_ok=True,
                            hooks_dir_ok=True, vendor_check_ok=None)
    assert pf["ok"] is False
    assert pf["failed"] == ["qdrant"]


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
    servers = after[install._servers_key(after)]
    assert "mem0-companion" not in servers
    assert servers["mem0-local"] == {"command": "keep"}  # untouched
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
    doc = (ROOT / "docs" / "design-and-specs" / "Installation.md").read_text(encoding="utf-8")
    # params declared in the [CmdletBinding()] param(...) block
    block = re.search(r"param\((.*?)\n\)", ps1, re.DOTALL).group(1)
    params = re.findall(r"\[.*?\]\$(\w+)", block)
    assert params, "no params parsed from install.ps1"
    for name in params:
        # each param must appear as a "### -Name" heading in Installation.md
        assert re.search(rf"^###\s+-{name}\b", doc, re.MULTILINE), \
            f"install.ps1 param -{name} not documented in Installation.md"


def test_ps1_drivers_avoid_51_and_autovar_gotchas():
    """Pins Installation-Findings D10 + D11 (both fatal under Windows PowerShell 5.1).

    D10: $PSScriptRoot is empty inside a param *default* when the script is
    [CmdletBinding()], so `= (Join-Path $PSScriptRoot '..')` throws at parse time.
    D11: $args is an automatic variable and cannot be a parameter name — a function
    declared `function F($args)` binds nothing, so `& $py @args` runs a bare REPL.
    """
    import re

    for name in ("install.ps1", "uninstall.ps1"):
        src = (ROOT / "scripts" / name).read_text(encoding="utf-8")

        block = re.search(r"param\((.*?)\n\)", src, re.DOTALL).group(1)
        bad = [ln.strip() for ln in block.splitlines()
               if "$PSScriptRoot" in ln and "=" in ln]
        assert not bad, f"{name}: $PSScriptRoot used in a param default (D10): {bad}"

        for fn in re.finditer(r"function\s+[\w-]+\s*\(([^)]*)\)", src):
            params = [p.strip() for p in fn.group(1).split(",")]
            assert "$args" not in params, \
                f"{name}: function uses $args as a parameter name (D11): {fn.group(0)}"

        # D12: PS 5.1 strips quotes from inline JSON args to native commands (pwsh 7
        # needs the opposite escaping), so JSON must travel through --*-file.
        inline = re.findall(r"'--(params|entry)',", src)
        assert not inline, f"{name}: inline JSON arg passed on the command line (D12): {inline}"


def test_cli_json_args_accept_files(tmp_path, capsys):
    """Installation-Findings D12: PS 5.1 mangles inline JSON args, so the CLI must
    accept --params-file / --entry-file. Also proves the inline form still works."""
    data = tmp_path / "data"
    params = tmp_path / "params.json"
    params.write_text(json.dumps({"mem0_install": str(tmp_path), "hook_coverage": "minimum"}),
                      encoding="utf-8")

    rc = install.main(["write-config", "--data-dir", str(data), "--params-file", str(params)])
    assert rc == 0
    cfg = json.loads((data / "config.json").read_text(encoding="utf-8"))
    assert cfg["hook_coverage"] == "minimum"

    mcp = tmp_path / "mcp.json"
    mcp.write_text(json.dumps({"servers": {"keep": {"command": "x"}}}), encoding="utf-8")
    entry = tmp_path / "entry.json"
    entry.write_text(json.dumps({"command": "py", "args": ["server.py"]}), encoding="utf-8")
    rc = install.main(["register-mcp", "--mcp-json", str(mcp), "--name", "mem0-companion",
                       "--entry-file", str(entry)])
    assert rc == 0
    servers = json.loads(mcp.read_text(encoding="utf-8"))["servers"]
    assert servers["keep"] and servers["mem0-companion"]["args"] == ["server.py"]

    # inline spelling must keep working (unchanged contract)
    rc = install.main(["write-state", "--data-dir", str(data), "--version", "0.1.0",
                       "--params", json.dumps({"a": 1})])
    assert rc == 0
    st = json.loads((data / "install-state.json").read_text(encoding="utf-8"))
    assert st["version"] == "0.1.0" and st["params"] == {"a": 1}

    # a BOM-prefixed file is tolerated
    bom = tmp_path / "bom.json"
    bom.write_text("\ufeff" + json.dumps({"mem0_install": str(tmp_path)}), encoding="utf-8")
    assert install.main(["write-config", "--data-dir", str(tmp_path / "d2"),
                         "--params-file", str(bom)]) == 0


def test_write_config_and_state(tmp_path):
    r = install.write_config(tmp_path / "data", {"mem0_install": "C:\\x", "hook_coverage": "medium"})
    cfg = json.loads(Path(r["path"]).read_text(encoding="utf-8"))
    assert cfg["hook_coverage"] == "medium"
    st = install.write_install_state(tmp_path / "data", version="0.1.0", params={"a": 1})
    doc = json.loads(Path(st["path"]).read_text(encoding="utf-8"))
    assert doc["version"] == "0.1.0" and "installed_at" in doc


def test_write_config_preserves_hand_added_keys(tmp_path):
    """A re-install must not wipe settings the installer does not manage (a second
    machine's stack_topology, a tuned top_k) -- params win on conflict, others survive."""
    data = tmp_path / "data"
    install.write_config(data, {"mem0_install": "C:\\a", "hook_coverage": "medium"})
    first = json.loads((data / "config.json").read_text(encoding="utf-8"))
    first["stack_topology"] = {"collection": "copilot_memory", "dims": 1024}
    first["top_k"] = 8
    (data / "config.json").write_text(json.dumps(first), encoding="utf-8")

    install.write_config(data, {"mem0_install": "C:\\b", "mem0_factory": "mem0_mcp:build_memory"})
    cfg = json.loads((data / "config.json").read_text(encoding="utf-8"))
    assert cfg["stack_topology"] == {"collection": "copilot_memory", "dims": 1024}
    assert cfg["top_k"] == 8
    assert cfg["mem0_install"] == "C:\\b" and cfg["mem0_factory"] == "mem0_mcp:build_memory"


def test_write_config_merges_llm_without_writing_api_key(tmp_path):
    data = tmp_path / "data"
    install.write_config(data, {
        "llm": {
            "provider": "openai",
            "base_url": "https://api.example.com/v1",
            "model": "example-model",
            "api_key_env": "MEM0_LLM_API_KEY",
            "allow_cloud_egress": True,
        }
    })
    cfg = json.loads((data / "config.json").read_text(encoding="utf-8"))
    assert cfg["llm"]["base_url"] == "https://api.example.com/v1"
    assert cfg["llm"]["model"] == "example-model"
    assert cfg["llm"]["allow_cloud_egress"] is True
    assert "api_key" not in cfg["llm"]


def test_write_config_env_key_replaces_stored_literal(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    (data / "config.json").write_text(json.dumps({
        "llm": {"api_key": "old-secret", "model": "old-model"}
    }), encoding="utf-8")

    install.write_config(data, {
        "llm": {
            "provider": "openai",
            "base_url": "https://api.example.com/v1",
            "model": "new-model",
            "api_key_env": "MEM0_LLM_API_KEY",
        }
    })

    cfg = json.loads((data / "config.json").read_text(encoding="utf-8"))
    assert cfg["llm"]["model"] == "new-model"
    assert cfg["llm"]["api_key_env"] == "MEM0_LLM_API_KEY"
    assert "api_key" not in cfg["llm"]


def test_write_config_survives_corrupt_existing_file(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    (data / "config.json").write_text("{ not json", encoding="utf-8")
    assert install.write_config(data, {"hook_coverage": "full"})["status"] == "written"
    assert json.loads((data / "config.json").read_text(encoding="utf-8")) == {
        "hook_coverage": "full"
    }


def test_sibling_harness_inherits_base_stack_and_llm_without_stealing_host(tmp_path, capsys):
    """T-EC-06 (EC-6): a brand-new sibling harness dir inherits the shared
    stack_topology/llm/user_id from the primary data dir's config.json, but
    never host/source_agent/machine_id/data_dir/registry_path or other keys.
    Existing sibling customizations (nested subkeys) win over the base seed."""
    base = tmp_path / "vscode-copilot-plugin"
    sibling = tmp_path / "claude-code-plugin"
    base.mkdir()
    base_cfg = {
        "host": "vscode",
        "source_agent": "vscode-copilot",
        "machine_id": "m1",
        "user_id": "alice",
        "data_dir": str(base),
        "registry_path": str(base / "provenance.db"),
        "stack_topology": {"collection": "c1", "port": 6333},
        "llm": {"provider": "openai", "model": "base-model", "aws_region": "us-east-1"},
        "top_k": 7,
    }
    (base / "config.json").write_text(json.dumps(base_cfg), encoding="utf-8")

    params = json.dumps({"host": "claude-code", "source_agent": "claude-code"})
    rc = install.main(["write-config", "--data-dir", str(sibling),
                       "--base-data-dir", str(base), "--params", params])
    capsys.readouterr()
    assert rc == 0
    cfg = json.loads((sibling / "config.json").read_text(encoding="utf-8"))
    assert cfg["stack_topology"] == base_cfg["stack_topology"]
    assert cfg["llm"] == base_cfg["llm"]
    assert cfg["user_id"] == "alice"
    assert cfg["host"] == "claude-code"
    assert cfg["source_agent"] == "claude-code"
    for forbidden in ("machine_id", "data_dir", "registry_path", "top_k"):
        assert forbidden not in cfg

    # sibling customization survives a re-run (nested subkey wins)
    cfg["llm"]["model"] = "sibling-model"
    (sibling / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
    rc = install.main(["write-config", "--data-dir", str(sibling),
                       "--base-data-dir", str(base), "--params", params])
    capsys.readouterr()
    assert rc == 0
    cfg2 = json.loads((sibling / "config.json").read_text(encoding="utf-8"))
    assert cfg2["llm"] == {"provider": "openai", "model": "sibling-model",
                           "aws_region": "us-east-1"}
    assert cfg2["stack_topology"] == base_cfg["stack_topology"]
    assert cfg2["user_id"] == "alice"
    assert cfg2["host"] == "claude-code"
    assert cfg2["source_agent"] == "claude-code"
    for forbidden in ("machine_id", "data_dir", "registry_path"):
        assert forbidden not in cfg2

    # direct API has the same merge semantics
    r = install.write_config(sibling, {"host": "claude-code"}, base_data_dir=base)
    assert r["status"] == "written"

    # same resolved dir seeds nothing from itself
    data = tmp_path / "solo"
    r = install.write_config(data, {"hook_coverage": "full"}, base_data_dir=data)
    assert r["status"] == "written"
    assert json.loads(Path(r["path"]).read_text(encoding="utf-8")) == {
        "hook_coverage": "full"
    }
