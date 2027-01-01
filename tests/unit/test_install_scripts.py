"""Focused contracts for the regular-user PowerShell installers."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
STACK = ROOT / "scripts" / "install-mem0-stack.ps1"
COMPANION = ROOT / "scripts" / "install-mem0-companion.ps1"


def _pwsh() -> str:
    for name in ("pwsh", "powershell"):
        found = shutil.which(name)
        if found:
            return found
    pytest.skip("no PowerShell available")


def _parse(script: Path) -> None:
    command = (
        "$errors = $null; "
        f"[void][System.Management.Automation.Language.Parser]::ParseFile('{script}', "
        "[ref]$null, [ref]$errors); "
        "if ($errors.Count) { $errors | ForEach-Object { Write-Error $_.Message }; exit 1 }"
    )
    result = subprocess.run(
        [_pwsh(), "-NoProfile", "-NonInteractive", "-Command", command],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize("script", [STACK, COMPANION])
def test_regular_user_installers_parse(script):
    _parse(script)


def _here_string(source: str, name: str) -> str:
    match = re.search(rf"(?ms)^        \${name} = @'\r?\n(.*?)^'@\r?$", source)
    assert match, f"could not extract ${name} here-string"
    return match.group(1)


def test_generated_mem0_factory_is_valid_python():
    source = STACK.read_text(encoding="utf-8")
    compile(_here_string(source, "factory"), "mem0_local.py", "exec")


def test_stack_defaults_and_integrity_gate():
    source = STACK.read_text(encoding="utf-8")
    assert "'.mem0\\mem0-oss'" in source
    assert "'bin'" in source
    assert "'data\\qdrant-server'" in source
    assert "qdrant-x86_64-pc-windows-msvc.zip" in source
    assert "209ccb4f18e78d3b04f8b180658a6b9977261f4745a0f2bafc1425fe400c99b5" in source
    assert "Get-FileHash" in source
    assert "git clone" not in source
    assert "http://127.0.0.1:3030/v1" in source
    assert "--require-hashes" in source
    assert "mem0-stack-requirements.txt" in source
    assert "Test-EmbeddingModels" in source
    assert "FASTEMBED_CACHE_PATH" in source


def test_companion_wrapper_uses_vendored_core_and_selected_stack():
    source = COMPANION.read_text(encoding="utf-8")
    assert "'.mem0\\mem0-oss'" in source
    assert "'-SkipVendorCheck'" in source
    assert "'-Mem0Install', $Mem0Install" in source
    assert "'-Mem0Factory', $Mem0Factory" in source
    assert "git clone" not in source


def test_stack_what_if_writes_nothing(tmp_path):
    root = tmp_path / "stack"
    result = subprocess.run(
        [
            _pwsh(), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
            "-File", str(STACK), "-InstallRoot", str(root), "-WhatIf",
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert str(root / ".venv" / "Scripts" / "python.exe") in result.stdout
    assert str(root / "bin" / "qdrant.exe") in result.stdout
    assert str(root / "data" / "qdrant-server") in result.stdout
    assert not root.exists()


def test_companion_what_if_writes_nothing(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    result = subprocess.run(
        [
            _pwsh(), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
            "-File", str(COMPANION), "-InstallRoot", str(ROOT),
            "-Mem0Install", str(tmp_path / "missing-stack"), "-WhatIf",
        ],
        capture_output=True,
        text=True,
        timeout=30,
        env={**os.environ, "USERPROFILE": str(home)},
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "-SkipVendorCheck" in result.stdout
    assert not (home / ".copilot").exists()


def test_stack_rejects_python_313_before_writing(tmp_path):
    python313 = shutil.which("py")
    if not python313:
        pytest.skip("Python launcher unavailable")
    probe = subprocess.run(
        [python313, "-3.13", "-c", "import sys; print(sys.executable)"],
        capture_output=True,
        text=True,
        timeout=30,
    )
    if probe.returncode != 0:
        pytest.skip("Python 3.13 test interpreter unavailable")
    root = tmp_path / "stack"
    result = subprocess.run(
        [
            _pwsh(), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
            "-File", str(STACK), "-InstallRoot", str(root), "-Python", probe.stdout.strip(),
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode != 0
    assert "Python 3.11" in result.stdout + result.stderr
    assert not root.exists()


def test_companion_rejects_model_without_endpoint(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    result = subprocess.run(
        [
            _pwsh(), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
            "-File", str(COMPANION), "-InstallRoot", str(ROOT),
            "-Mem0Install", str(tmp_path / "missing-stack"), "-LlmModel", "example-model",
            "-WhatIf",
        ],
        capture_output=True,
        text=True,
        timeout=30,
        env={**os.environ, "USERPROFILE": str(home)},
    )
    assert result.returncode != 0
    assert "LlmBaseUrl is required" in result.stdout + result.stderr
    assert not (home / ".copilot").exists()


def test_skip_vendor_check_preserves_other_conformance_checks(monkeypatch):
    import scripts.run_conformance as conformance

    calls = []
    monkeypatch.setattr(conformance, "_audit_net", lambda: calls.append("net") or {"passed": True})
    monkeypatch.setattr(conformance, "_audit_vendor", lambda upstream=None: calls.append("vendor") or {"passed": True})
    monkeypatch.setattr(conformance, "_run", lambda command: (0, "ok"))

    report = conformance.run_group("install", skip_vendor_check=True)
    assert report["ok"] is True
    assert calls == ["net"]
    assert all(check.get("name") != "vendor-drift" for check in report["checks"])
