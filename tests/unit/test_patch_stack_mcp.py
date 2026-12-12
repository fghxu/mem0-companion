"""F10: scripts/patch_stack_mcp.py idempotent-patch tests (temp copies only)."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "patch_stack_mcp.py"

SPEC = importlib.util.spec_from_file_location("patch_stack_mcp", SCRIPT)
patch_mod = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(patch_mod)

STACK_SAMPLE = '''"""Mem0 MCP server."""
from __future__ import annotations

import os

import mem0_local
from mcp.server.fastmcp import FastMCP

mcp = FastMCP("mem0")


@mcp.tool()
def add_memory(content: str) -> dict:
    """Store."""
    return {"ok": True}


@mcp.tool()
def search_memory(query: str, user_id: str | None = None) -> dict:
    """Search."""
    return {}


if __name__ == "__main__":
    mcp.run(transport="stdio")
'''


def test_patch_inserts_import_and_decorators():
    new, names, note = patch_mod.patch_source(STACK_SAMPLE)
    assert note == ""
    assert names == ["add_memory", "search_memory"]
    assert 'from mcp_audit import audit_tool' in new
    assert '@audit_tool("mem0-local", "add_memory")' in new
    assert '@audit_tool("mem0-local", "search_memory")' in new
    # decorator sits between @mcp.tool() and def
    assert new.index('@mcp.tool()') < new.index('@audit_tool("mem0-local", "add_memory")')
    assert new.index('@audit_tool("mem0-local", "add_memory")') < \
        new.index('def add_memory(')


def test_patch_is_idempotent():
    once, _, _ = patch_mod.patch_source(STACK_SAMPLE)
    twice, names, note = patch_mod.patch_source(once)
    assert twice == once
    assert names == [] and note == "already-patched"


def test_shape_mismatch_leaves_text_untouched():
    weird = "def add_memory(content):\n    return 1\n"
    new, names, note = patch_mod.patch_source(weird)
    assert note == "shape-mismatch"
    assert new == weird and names == []


def test_main_copies_audit_and_backs_up(tmp_path):
    target = tmp_path / "mem0_mcp.py"
    target.write_text(STACK_SAMPLE, encoding="utf-8")
    rc = patch_mod.main(["--stack-dir", str(tmp_path)])
    assert rc == 0
    assert (tmp_path / "mem0_mcp.py.bak").read_text(encoding="utf-8") == STACK_SAMPLE
    assert (tmp_path / "mcp_audit.py").is_file()
    patched = target.read_text(encoding="utf-8")
    assert patch_mod.MARKER in patched
    # second run: no second backup, still fine
    (tmp_path / "mem0_mcp.py.bak").write_text("keep", encoding="utf-8")
    assert patch_mod.main(["--stack-dir", str(tmp_path)]) == 0
    assert (tmp_path / "mem0_mcp.py.bak").read_text(encoding="utf-8") == "keep"


def test_main_dry_run_writes_nothing(tmp_path):
    target = tmp_path / "mem0_mcp.py"
    target.write_text(STACK_SAMPLE, encoding="utf-8")
    assert patch_mod.main(["--stack-dir", str(tmp_path), "--dry-run"]) == 0
    assert target.read_text(encoding="utf-8") == STACK_SAMPLE
    assert not (tmp_path / "mcp_audit.py").exists()
    assert not (tmp_path / "mem0_mcp.py.bak").exists()


def test_main_missing_stack(tmp_path):
    assert patch_mod.main(["--stack-dir", str(tmp_path / "nope")]) == 2


@pytest.mark.parametrize("shape", ["async", "kwargs"])
def test_patched_sample_imports_and_decorates(shape):
    """The patched text stays valid Python (compile check)."""
    src = STACK_SAMPLE
    if shape == "async":
        src = src.replace("def search_memory(", "async def search_memory(")
    new, names, note = patch_mod.patch_source(src)
    assert note == "" and names == ["add_memory", "search_memory"]
    compile(new, "mem0_mcp_patched.py", "exec")
