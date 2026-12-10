"""Fault drills (DESIGN §18, TEST-PLAN §19). TC-FLT-01, 06, 07, 08.

Local port-blocking only (bind an ephemeral port then release it -> connect refused);
never external network. Complements the unit-level degrade tests (TC-REC-11 transport
timeout, TC-DIS-10 exception containment, TC-CFG-07 corrupt config) with end-to-end hook
drills: the hook must always exit 0 and never crash the chat.
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
for p in (ROOT / "adapter", ROOT / "adapter" / "core"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from mem0_adapter import recall
from mem0_adapter.config import load_config
from mem0_adapter.provenance import open_registry


def _refused_port() -> int:
    """A port that is bound-then-released -> connections refused (no listener)."""
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _env(data: Path, install: Path | None = None) -> dict:
    env = dict(os.environ)
    env["MEM0_CODE_DATA_DIR"] = str(data)
    env["MEM0_USER_ID"] = "smoke-test-fault"
    if install is not None:
        env["MEM0_CODE_MEM0_INSTALL"] = str(install)
    return env


def _dead_install(tmp_path: Path) -> Path:
    """A scratch mem0-install whose config.json points Qdrant+LLM at a refused port."""
    dead = _refused_port()
    install = tmp_path / "mem0-install"
    install.mkdir()
    (install / "config.json").write_text(json.dumps({
        "vector_store": {"config": {"host": "127.0.0.1", "port": dead,
                                    "collection_name": "mem0"}},
        "embedder": {"config": {"model": "BAAI/bge-small-en-v1.5"}},
        "llm": {"config": {"base_url": f"http://127.0.0.1:{dead}/v1"}},
    }), encoding="utf-8")
    return install


def _dispatcher(action: str, payload: dict, env: dict) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(ROOT / "adapter" / "mem0_adapter" / "dispatcher.py"), action],
        input=json.dumps(payload), capture_output=True, text=True, env=env,
        cwd=str(ROOT / "adapter"), timeout=60)


# ---------------------------------------------------------------- TC-FLT-01 Qdrant down, recall


def test_flt_01_cold_search_degrades(tmp_path):
    """Cold search against a refused Qdrant -> [] within timeout, no raise."""
    topo = {"host": "127.0.0.1", "port": _refused_port(), "collection": "mem0",
            "embed_model": "BAAI/bge-small-en-v1.5", "dims": 384}
    searcher = recall.Searcher(topology=topo, timeout=1.0)
    assert searcher.search("anything", filters={"user_id": "u"}, limit=5) == []


def test_flt_01_dispatcher_exit_zero(tmp_path):
    data = tmp_path / "data"
    install = _dead_install(tmp_path)
    p = _dispatcher("user-prompt", {
        "hook_event_name": "UserPromptSubmit",
        "prompt": "remember the retry policy decision from before",
        "session_id": "flt1", "cwd": str(tmp_path)}, _env(data, install))
    assert p.returncode == 0
    assert "Traceback" not in p.stderr


# ---------------------------------------------------------------- TC-FLT-06 registry locked


def test_flt_06_registry_wal_busy_recovers(tmp_path):
    cfg = load_config(data_dir=tmp_path / "data", env={"MEM0_USER_ID": "smoke-test"})
    holder = open_registry(cfg)
    holder.con.execute("BEGIN EXCLUSIVE")
    holder.con.execute("INSERT INTO sync_log(ts,kind,detail) VALUES('t','hold','x')")

    done = {"ok": False}

    def writer():
        r = open_registry(cfg)
        try:
            r.log("contender", "made it")  # blocked until holder commits, then succeeds
            done["ok"] = True
        finally:
            r.close()

    t = threading.Thread(target=writer)
    t.start()
    time.sleep(0.3)
    holder.con.commit()
    holder.close()
    t.join(timeout=35)
    assert done["ok"] is True  # busy_timeout absorbed the lock


# ---------------------------------------------------------------- TC-FLT-07 corrupt config


def test_flt_07_corrupt_config_hook_exits_zero(tmp_path):
    # plan TC-FLT-05 (corrupt config.json -> dispatcher runs on defaults, exit 0).
    # This file's own numbering predates the handoff plan; see deviation D31. The
    # plan's TC-FLT-02/03/06/07 (handoff + retry budget) are in
    # test_fault_handoff_drills.py.
    data = tmp_path / "data"
    data.mkdir(parents=True)
    (data / "config.json").write_text("{ this is not json", encoding="utf-8")
    p = _dispatcher("user-prompt", {"hook_event_name": "UserPromptSubmit", "prompt": "hi",
                                    "session_id": "flt7", "cwd": str(tmp_path)}, _env(data))
    assert p.returncode == 0
    assert "Traceback" not in p.stderr


# ---------------------------------------------------------------- TC-FLT-08 both endpoints down


def test_flt_08_both_down_full_session_unaffected(tmp_path):
    data = tmp_path / "data"
    install = _dead_install(tmp_path)
    env = _env(data, install)
    for action, event in (("user-prompt", "UserPromptSubmit"), ("stop", "Stop")):
        p = _dispatcher(action, {"hook_event_name": event, "prompt": "some work",
                                 "session_id": "flt8", "cwd": str(tmp_path)}, env)
        assert p.returncode == 0, f"{action} failed: {p.stderr}"
        assert "Traceback" not in p.stderr
