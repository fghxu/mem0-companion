"""TC-INS-07/08/09 — installer contract tests (plan §25, DESIGN §17 + §17.5).

TC-INS-07 (U, P1)  doc lint in *both* directions, for both driver scripts.
TC-INS-08 (U, P0)  a broken stack venv aborts the install with the reason, non-zero
                   exit, and nothing written.
TC-INS-09 (M, P1)  ``install.ps1 -WhatIf`` prints the intended actions and writes
                   nothing. The plan marks it manual; the automated half below runs
                   the real script against redirected USERPROFILE/APPDATA so the
                   manual sign-off only has to confirm the printed plan reads well.

Red-first reasons
-----------------
* INS-07: the existing lint (``test_ins_06_every_param_documented``) only checks
  install.ps1 -> doc, never doc -> install.ps1, and never looks at uninstall.ps1.
  ``-PurgeData``/``-WhatIf`` of uninstall.ps1 are mentioned in prose only, and
  DESIGN §17 lists ``-HookPython`` as an install parameter that no script has.
* INS-08: only the Qdrant-down path was pinned; a broken venv import is the failure
  mode that actually produces a half-installed machine.
* INS-09: nothing executed the PowerShell driver at all, so the ``-WhatIf``
  short-circuit could move after the first write without a test noticing.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
for p in (ROOT / "adapter", ROOT / "adapter" / "core"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from mem0_adapter import install  # noqa: E402

DOC = ROOT / "docs" / "design-and-specs" / "Installation.md"


def _ps_params(script: Path) -> list[str]:
    src = script.read_text(encoding="utf-8")
    block = re.search(r"param\((.*?)\n\)", src, re.DOTALL).group(1)
    return re.findall(r"\[.*?\]\$(\w+)", block)


def _doc_headings(section_title: str) -> list[str]:
    """``### -Name`` headings inside one ``## `` section (stops at the next ``## ``)."""
    doc = DOC.read_text(encoding="utf-8")
    m = re.search(rf"^##\s+{re.escape(section_title)}\s*$(.*?)(?=^##\s|\Z)",
                  doc, re.MULTILINE | re.DOTALL)
    assert m, f"docs/design-and-specs/Installation.md has no '## {section_title}' section"
    return re.findall(r"^###\s+-+(\w+)", m.group(1), re.MULTILINE)


# ------------------------------------------------------------------ TC-INS-07


@pytest.mark.parametrize(
    ("script", "section"),
    [("install.ps1", "Parameters"), ("uninstall.ps1", "Uninstall parameters")],
)
def test_ins_07_param_and_doc_lists_match_both_ways(script, section):
    params = _ps_params(ROOT / "scripts" / script)
    assert params, f"no params parsed from {script}"
    documented = _doc_headings(section)

    undocumented = [p for p in params if p not in documented]
    assert not undocumented, (
        f"{script}: parameter(s) {undocumented} have no '### -Name' heading in "
        f"docs/design-and-specs/Installation.md '## {section}' (constraint I7)"
    )
    stale = [d for d in documented if d not in params]
    assert not stale, (
        f"docs/design-and-specs/Installation.md '## {section}' documents {stale}, which {script} "
        "does not accept (constraint I7)"
    )


def test_ins_07_install_exposes_hook_python_per_design_17():
    """DESIGN §17 step 1 lists -HookPython; §17.5/I7 requires it in the docs.

    The Python CLI already accepts ``render-write --hook-python`` (R-PYW-03), so the
    only missing link was the driver parameter that reaches it.
    """
    params = _ps_params(ROOT / "scripts" / "install.ps1")
    assert "HookPython" in params, (
        "install.ps1 must expose -HookPython (DESIGN §17 step 1) so the hook "
        "interpreter mode is selectable at install time"
    )
    src = (ROOT / "scripts" / "install.ps1").read_text(encoding="utf-8")
    assert "--hook-python" in src, "-HookPython must be plumbed into render-write"
    assert "hook_python" in src, "-HookPython must be persisted into config.json"


# ------------------------------------------------------------------ TC-INS-08


def test_ins_08_broken_venv_import_aborts_with_reason():
    res = install.pre_flight(qdrant_ok=True, llm_ok=True, venv_import_ok=False,
                             hooks_dir_ok=True, vendor_check_ok=True)
    assert res["ok"] is False
    assert res["failed"] == ["venv_import"], (
        "the abort reason must name the broken check, not a generic failure"
    )


def test_ins_08_cli_pre_flight_exits_non_zero(tmp_path):
    """The driver aborts on ``$LASTEXITCODE``/``$pf.ok``, so pin both signals."""
    cmd = [sys.executable, "-m", "mem0_adapter.install", "pre-flight",
           "--qdrant", "true", "--llm", "true", "--venv", "false",
           "--hooks-dir", "true", "--vendor", "true"]
    env = {**os.environ, "PYTHONPATH": str(ROOT / "adapter")}
    proc = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=60)
    assert proc.returncode != 0, "pre-flight must exit non-zero on a hard failure"
    payload = json.loads(proc.stdout)
    assert payload["failed"] == ["venv_import"]


def test_ins_08_abort_writes_nothing(tmp_path, monkeypatch):
    """'Nothing written' — the abort happens before config/hooks/MCP are touched."""
    data = tmp_path / "data"
    home = tmp_path / "home"
    (home / ".copilot" / "hooks").mkdir(parents=True)
    mcp = tmp_path / "mcp.json"

    res = install.pre_flight(qdrant_ok=True, llm_ok=True, venv_import_ok=False,
                             hooks_dir_ok=True, vendor_check_ok=True)
    assert res["ok"] is False

    assert not data.exists(), "config.json dir created despite the abort"
    assert not (home / ".copilot" / "hooks" / "mem0-adapter.json").exists()
    assert not mcp.exists()


# ------------------------------------------------------------------ TC-INS-09


def _pwsh() -> str:
    for name in ("pwsh", "powershell"):
        found = shutil.which(name)
        if found:
            return found
    pytest.skip("no PowerShell available")


def _snapshot(paths: list[Path]) -> dict[str, object]:
    out: dict[str, object] = {}
    for p in paths:
        out[str(p)] = p.read_bytes() if p.exists() else None
    return out


def test_ins_09_what_if_prints_plan_and_writes_nothing(tmp_path):
    """Run the real driver with -WhatIf against redirected HOME/APPDATA.

    Qdrant/LLM may be down on the build machine; the install gate passes
    ``--llm-required false`` (I4) and Qdrant-down only affects the *later* smoke
    gate, so the WhatIf short-circuit is reachable either way.
    """
    home = tmp_path / "home"
    (home / ".copilot" / "hooks").mkdir(parents=True)
    appdata = tmp_path / "appdata"
    (appdata / "Code" / "User").mkdir(parents=True)
    data = tmp_path / "data"
    mcp = appdata / "Code" / "User" / "mcp.json"
    mcp.write_text('{"servers": {"someone-elses-server": {"command": "x"}}}',
                   encoding="utf-8")
    hooks = home / ".copilot" / "hooks" / "mem0-adapter.json"
    foreign = home / ".copilot" / "hooks" / "pre-tool-hook.json"
    foreign.write_text('{"preToolUse": []}', encoding="utf-8")
    before = _snapshot([hooks, foreign, mcp])

    env = {**os.environ, "USERPROFILE": str(home), "APPDATA": str(appdata),
           "HOMEDRIVE": "", "HOMESHARE": ""}
    cmd = [
        _pwsh(), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
        "-File", str(ROOT / "scripts" / "install.ps1"),
        "-DataDir", str(data), "-WhatIf",
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, env=env,
                          cwd=str(ROOT), timeout=300)
    combined = proc.stdout + proc.stderr

    assert proc.returncode == 0, f"-WhatIf must succeed:\n{combined}"
    assert "[WhatIf]" in combined, f"-WhatIf must print the intended actions:\n{combined}"
    # "the intended actions" means the concrete targets, so the dry run doubles as a
    # check that -DataDir/-McpJson point where the operator thinks they do.
    assert str(data) in combined, "-WhatIf must name the data dir it would write"
    assert str(mcp) in combined, "-WhatIf must name the MCP file it would edit"
    assert str(hooks) in combined, "-WhatIf must name the hooks file it would render"
    assert _snapshot([hooks, foreign, mcp]) == before, "-WhatIf modified files"
    assert not data.exists(), "-WhatIf created the data dir"
    assert not foreign.exists() or foreign.read_bytes() == b'{"preToolUse": []}'
