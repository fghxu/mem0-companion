"""TC-VEN-01/05/06 — sync_core against the real fork (read-only), worker process check.

Authority: DESIGN §4, TEST-PLAN §2.
The fork `C:\\git\\github\\mem0-oss` is NEVER written to (golden rule 2).
"""
import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
FORK = Path(r"C:\git\github\mem0-oss")
SRC = FORK / "integrations" / "agent-plugin-core" / "python"
SYNC = REPO / "scripts" / "sync_core.py"
CORE = REPO / "adapter" / "core"

UPSTREAM_FILES = [
    "memory_core.py", "hook_runner.py", "flush_worker.py",
    "mcp_server.py", "memory_cli.py", "telemetry.py",
]

pytestmark = pytest.mark.skipif(not SRC.exists(), reason=f"fork not at {FORK}")


def run_sync(*args, cwd=REPO):
    return subprocess.run([sys.executable, str(SYNC), *args], capture_output=True, text=True, cwd=str(cwd))


# ---------------------------------------------------------------- TC-VEN-01


def test_ven_01_sync_produces_core(tmp_path):
    out = tmp_path / "core"
    r = run_sync("--out", str(out))
    assert r.returncode == 0, r.stdout + r.stderr
    for name in UPSTREAM_FILES:
        assert (out / name).exists(), f"missing {name}"
    hid = (out / "_harness_id.py").read_text(encoding="utf-8")
    assert 'HARNESS_ID = "vscode-copilot"' in hid
    assert 'SOURCE_TAG = "VSCODE_COPILOT_PLUGIN"' in hid
    assert "PLATFORM_SOURCE" in hid and "PLATFORM_APPLICATION" in hid
    manifest = json.loads((out / ".sync-manifest.json").read_text(encoding="utf-8"))
    assert manifest["upstream"] == str(FORK)
    assert manifest["commit"]
    # vendored bodies match upstream (patches are appends only)
    src = (SRC / "memory_core.py").read_text(encoding="utf-8")
    dst = (out / "memory_core.py").read_text(encoding="utf-8")
    assert dst.startswith(src.rstrip()[:400])
    assert "# --- BEGIN LOCAL-SWAP PATCH" in dst


# ---------------------------------------------------------------- TC-VEN-06


def test_ven_06_drift_check_fails_on_mutated_vendored_file(tmp_path):
    out = tmp_path / "core"
    assert run_sync("--out", str(out)).returncode == 0
    (out / "hook_runner.py").write_text("# mutated\n", encoding="utf-8")
    r = run_sync("--check", "--out", str(out))
    assert r.returncode != 0
    assert "hook_runner.py" in (r.stdout + r.stderr)


def test_ven_06_check_passes_on_current_tree():
    r = run_sync("--check")
    assert r.returncode == 0, r.stdout + r.stderr


def test_ven_06_check_detects_upstream_change(tmp_path):
    """A changed upstream file must show as drift without touching the fork."""
    fake = tmp_path / "fork"
    src = fake / "integrations" / "agent-plugin-core" / "python"
    src.mkdir(parents=True)
    for name in UPSTREAM_FILES:
        src.joinpath(name).write_text((SRC / name).read_text(encoding="utf-8"), encoding="utf-8")
    out = tmp_path / "core"
    assert run_sync("--upstream", str(fake), "--out", str(out)).returncode == 0
    src.joinpath("telemetry.py").write_text("# changed upstream\n", encoding="utf-8")
    r = run_sync("--upstream", str(fake), "--check", "--out", str(out))
    assert r.returncode != 0 and "telemetry.py" in (r.stdout + r.stderr)


# ---------------------------------------------------------------- TC-VEN-05


def test_ven_05_worker_process_uses_local_path(tmp_path):
    """flush_worker.py standalone: local swap active, no cloud URL fetched."""
    handoff = tmp_path / "handoff.json"
    handoff.write_text(
        json.dumps({"hook_input": {"session_id": "no-such-session", "cwd": str(tmp_path)}, "reason": "unit"}),
        encoding="utf-8",
    )
    env_probe = tmp_path / "probe.py"
    env_probe.write_text(
        "import sys, json\n"
        f"sys.path.insert(0, {str(CORE)!r})\n"
        f"sys.path.insert(0, {str(REPO / 'adapter')!r})\n"
        "import memory_core\n"
        "assert memory_core.api_key() == 'local-stack', 'swap not active in worker'\n"
        "assert memory_core.flush_session.__module__.startswith('mem0_adapter')\n"
        "import urllib.request\n"
        "class Guard:\n"
        "    def __call__(self, *a, **k):\n"
        "        raise AssertionError('network fetch attempted: %r' % (a,))\n"
        "urllib.request.urlopen = Guard()\n"
        "import runpy\n"
        f"sys.argv = ['flush_worker.py', {str(handoff)!r}]\n"
        "try:\n"
        f"    runpy.run_path({str(CORE / 'flush_worker.py')!r}, run_name='__main__')\n"
        "except SystemExit as e:\n"
        "    print('EXIT', e.code)\n",
        encoding="utf-8",
    )
    r = subprocess.run([sys.executable, str(env_probe)], capture_output=True, text=True, cwd=str(tmp_path))
    assert r.returncode == 0, r.stdout + r.stderr
    assert "network fetch attempted" not in r.stdout + r.stderr
    assert "EXIT" in r.stdout
