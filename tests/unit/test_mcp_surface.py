"""TC-PI-40…46 — one memory surface, on the file(s) the host actually reads.

The installer used to write `%APPDATA%\\Code\\User\\mcp.json` on this machine,
but the live tools came from `%USERPROFILE%\\.copilot\\mcp-config.json`. The
resolver must find the effective file; the surface policy must stop
`mem0-local` from creating/searching memories without deleting the only CRUD
tools.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
for path in (ROOT / "adapter", ROOT / "adapter" / "core"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from mem0_adapter import install


SERVER_ENTRY = {
    "type": "stdio",
    "command": "C:/python.exe",
    "args": ["C:/adapter/conversation_mcp.py"],
    "tools": ["*"],
}


def write_json(path: Path, data: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return path


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def surface(servers: dict) -> dict:
    return {"servers": servers}


# ---------------------------------------------------------------- TC-PI-40


def test_pi_40_resolver_prefers_the_file_that_already_has_us(tmp_path):
    home, appdata = tmp_path / "home", tmp_path / "appdata"
    copilot = write_json(home / ".copilot" / "mcp-config.json",
                         {"mcpServers": {"mem0-companion": SERVER_ENTRY}})
    write_json(appdata / "Code" / "User" / "mcp.json", {"servers": {}})

    resolution = install.resolve_mcp_configs("vscode", home=home, appdata=appdata)

    assert resolution.effective == [copilot]
    assert set(resolution.candidates) == {
        copilot, appdata / "Code" / "User" / "mcp.json",
    }
    assert resolution.reason == "existing-server"


# ---------------------------------------------------------------- TC-PI-41


def test_pi_41_allowlist_keeps_crud_but_stops_writes(tmp_path):
    path = write_json(tmp_path / "mcp.json", surface({
        "mem0-local": {"command": "x", "tools": ["*"], "env": {"A": "1"}},
        "mem0-companion": SERVER_ENTRY,
        "mineru-local": {"command": "y"},
    }))

    result = install.apply_memory_surface(path, SERVER_ENTRY)
    assert result["status"] in {"added", "updated", "unchanged"}
    data = read_json(path)
    assert data["servers"]["mem0-local"]["tools"] == install.LOCAL_CRUD_ALLOWLIST
    assert data["servers"]["mem0-local"]["env"] == {"A": "1"}
    assert data["servers"]["mem0-companion"] == SERVER_ENTRY
    assert data["servers"]["mineru-local"] == {"command": "y"}


def test_pi_41b_allowlist_works_with_the_mcpservers_key(tmp_path):
    """Copilot's file uses `mcpServers`; VS Code's uses `servers`. Both must work."""
    path = write_json(tmp_path / "mcp-config.json", {"mcpServers": {
        "mem0-local": {"command": "x", "tools": ["*"]},
    }})
    install.apply_memory_surface(path, SERVER_ENTRY)
    data = read_json(path)
    assert data["mcpServers"]["mem0-local"]["tools"] == install.LOCAL_CRUD_ALLOWLIST
    assert data["mcpServers"]["mem0-companion"] == SERVER_ENTRY
    assert "servers" not in data


# ---------------------------------------------------------------- TC-PI-42


def test_pi_42_allowlist_is_idempotent(tmp_path):
    path = write_json(tmp_path / "mcp.json", surface({
        "mem0-local": {"command": "x", "tools": ["*"]},
    }))
    install.apply_memory_surface(path, SERVER_ENTRY)
    first = read_json(path)
    second = install.apply_memory_surface(path, SERVER_ENTRY)
    assert read_json(path) == first
    assert second["status"] == "unchanged"


# ---------------------------------------------------------------- TC-PI-43


def test_pi_43_remove_mode_backs_up_and_removes_only_mem0_local(tmp_path):
    path = write_json(tmp_path / "mcp.json", surface({
        "mem0-local": {"command": "x"},
        "mem0-companion": SERVER_ENTRY,
    }))
    result = install.apply_memory_surface(path, SERVER_ENTRY, disable_local="remove")

    assert result["disabled_local"] == "removed"
    assert any(Path(p).exists() for p in result.get("backups", []))
    data = read_json(path)
    assert "mem0-local" not in data["servers"]
    assert data["servers"]["mem0-companion"] == SERVER_ENTRY


# ---------------------------------------------------------------- TC-PI-44


def test_pi_44_uninstall_restores_local_tools_only_if_we_wrote_it(tmp_path):
    path = write_json(tmp_path / "mcp.json", surface({
        "mem0-local": {"command": "x", "tools": ["*"]},
    }))
    install.apply_memory_surface(path, SERVER_ENTRY)
    assert read_json(path)["servers"]["mem0-local"]["tools"] == install.LOCAL_CRUD_ALLOWLIST

    install.restore_memory_surface(path)
    data = read_json(path)
    assert data["servers"]["mem0-local"]["tools"] == ["*"]
    assert "mem0-companion" not in data["servers"]


def test_pi_44_absent_local_is_not_recreated(tmp_path):
    path = write_json(tmp_path / "mcp.json", surface({"mem0-companion": SERVER_ENTRY}))
    install.restore_memory_surface(path)
    data = read_json(path)
    assert "mem0-local" not in data["servers"]
    assert "mem0-companion" not in data["servers"]


# ---------------------------------------------------------------- TC-PI-45


def test_pi_45_repo_instructions_use_only_the_companion():
    text = (ROOT / ".github" / "copilot-instructions.md").read_text(encoding="utf-8")
    assert "mem0-companion" in text
    assert "memory_add" in text
    # No instruction may tell the agent to use the un-provenanced server.
    assert "call `add_memory`" not in text
    assert "call `search_memory`" not in text
    lowered = text.lower()
    if "mem0-local" in lowered:
        assert "do not use" in lowered
    # The cwd hint is what makes session correlation deterministic (G/3.1).
    assert "cwd" in lowered


# ---------------------------------------------------------------- TC-PI-46


def test_pi_46_resolver_reports_the_default_when_no_file_exists(tmp_path):
    home, appdata = tmp_path / "home", tmp_path / "appdata"
    home.mkdir()
    appdata.mkdir()
    resolution = install.resolve_mcp_configs("vscode", home=home, appdata=appdata)
    assert resolution.reason == "default"
    assert resolution.effective == [appdata / "Code" / "User" / "mcp.json"]


# ---------------------------------------------------------------- TC-PI-47


def test_pi_47_install_defaults_to_removing_the_second_surface():
    """PI-6.4: once the host rows pass, `remove` is the default, not `allowlist`.

    A second writer is the whole provenance problem, so a plain install must
    delete mem0-local (with a backup) rather than leave it half-enabled.
    """
    import re

    ps1 = (ROOT / "scripts" / "install.ps1").read_text(encoding="utf-8")
    match = re.search(r"\$SingleSurface\s*=\s*'(\w+)'", ps1)
    assert match, "no -SingleSurface default found in install.ps1"
    assert match.group(1) == "remove"

    doc = (ROOT / "docs" / "design-and-specs" / "Installation.md").read_text(encoding="utf-8")
    section = doc.split("### -SingleSurface", 1)[1].split("### ", 1)[0]
    assert "`remove` (default)" in section, "Installation.md still documents a " \
        "different -SingleSurface default"
