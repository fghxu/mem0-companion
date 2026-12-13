"""The server must be launchable by direct path with no PYTHONPATH (TC-PI-60).

VS Code starts ``conversation_mcp.py`` from mcp.json as
``python <path>\\conversation_mcp.py`` with an inherited environment that has no
PYTHONPATH. In-process tests cannot catch a missing sys.path entry because the
test module itself puts ``adapter/core`` on the path, so this file drives the
server as a subprocess with a scrubbed environment.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SERVER = ROOT / "adapter" / "mem0_adapter" / "conversation_mcp.py"


def _rpc(tmp_path, calls, *, extra_env=None):
    """Run the server over stdio with a PYTHONPATH-free environment."""
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    env.update({
        "MEM0_CODE_DATA_DIR": str(tmp_path / "data"),
        "MEM0_USER_ID": "bootstrap",
        "MEM0_LLM_PROVIDER": "none",
        "PYTHONIOENCODING": "utf-8",
    })
    env.update(extra_env or {})
    stdin = "".join(json.dumps(m) + "\n" for m in calls)
    proc = subprocess.run(
        [sys.executable, str(SERVER)],
        input=stdin, capture_output=True, text=True,
        encoding="utf-8", errors="replace", env=env, timeout=120,
    )
    responses = {}
    for line in (proc.stdout or "").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(msg, dict) and "id" in msg:
            responses[msg["id"]] = msg
    return proc, responses


def _call(name, arguments, rpc_id):
    return {"jsonrpc": "2.0", "id": rpc_id, "method": "tools/call",
            "params": {"name": name, "arguments": arguments}}


@pytest.mark.p0
def test_pi_60_server_starts_without_pythonpath(tmp_path):
    """initialize + tools/list work with no PYTHONPATH in the environment."""
    calls = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize",
         "params": {"protocolVersion": "2024-11-05",
                    "clientInfo": {"name": "vscode", "version": "test"}}},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
    ]
    proc, responses = _rpc(tmp_path, calls)
    assert set(responses) >= {1, 2}, f"missing responses; stderr={proc.stderr[-800:]}"
    assert responses[1]["result"]["serverInfo"]["name"] == "mem0-companion"
    names = {t["name"] for t in responses[2]["result"]["tools"]}
    assert {"memory_add", "memory_search", "memory_list"} <= names


@pytest.mark.p0
def test_pi_61_memory_search_resolves_repo_without_pythonpath(tmp_path):
    """A cwd-scoped read reaches memory_core.resolve_repo (the live failure)."""
    calls = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize",
         "params": {"protocolVersion": "2024-11-05",
                    "clientInfo": {"name": "vscode", "version": "test"}}},
        _call("memory_search", {"query": "bootstrap probe", "cwd": str(ROOT)}, 2),
    ]
    proc, responses = _rpc(tmp_path, calls)
    assert 2 in responses, f"no response; stderr={proc.stderr[-800:]}"
    text = responses[2]["result"]["content"][0]["text"]
    # Other optional deps may be absent in this interpreter; the regression is
    # specifically that adapter/core was never on sys.path.
    assert "'memory_core'" not in text, text


@pytest.mark.p0
def test_pi_62_memory_add_resolves_repo_without_pythonpath(tmp_path):
    """memory_add with an explicit cwd must not fail on the repo lookup."""
    calls = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize",
         "params": {"protocolVersion": "2024-11-05",
                    "clientInfo": {"name": "vscode", "version": "test"}}},
        _call("memory_add",
              {"content": "TC-PI-62 bootstrap nonce", "cwd": str(ROOT)}, 2),
    ]
    proc, responses = _rpc(tmp_path, calls)
    assert 2 in responses, f"no response; stderr={proc.stderr[-800:]}"
    text = responses[2]["result"]["content"][0]["text"]
    assert "'memory_core'" not in text, text
    payload = json.loads(text)
    # The extraction LLM is off here, so a retryable provider error is fine —
    # what must never happen is the import failure escaping as the reason.
    assert "'memory_core'" not in str(payload.get("reason", ""))
