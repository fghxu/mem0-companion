#!/usr/bin/env python3
"""Reproduce the 2026-12-11 handoff defects on this PC (read-only for live data).

Three sections:

1. LIVE  - counts from the real ``%USERPROFILE%\\.mem0`` install (read-only).
2. BROKEN - a synthetic Copilot session driven through the *installed* dispatcher,
   using the real camelCase payloads and the real default data-dir resolution.
   Expects ``unknown-session`` evidence, a ``prepared`` flush that never completes,
   pending/worker files in the wrong data dir, provenance empty. Reports
   ``NOT reproduced`` once the fixes land (exit 1) so it doubles as an acceptance
   check.
3. CONTROL - the same session with the two intended fixes applied by hand at the
   call site (snake_case session id + one data dir for dispatcher and worker) and a
   fake memory seam. Expected: completed flush, one provenance session, one memory,
   one indexed archive row. Proves the target state is reachable.

Run:  .\\.venv\\Scripts\\python.exe docs\\handoff-2026-12-11\\repro_handoff.py [--keep]
"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = next(p for p in Path(__file__).resolve().parents if (p / "conftest.py").is_file())
ADAPTER = ROOT / "adapter"
CORE = ADAPTER / "core"
for p in (ADAPTER, CORE):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

PY = sys.executable
SESSION_ID = "11111111-2222-3333-4444-555555555555"
REPO_CWD = str(ROOT)
PROMPT = "Please explain how the companion capture handoff is supposed to work end to end."


# --------------------------------------------------------------------- helpers


def q(db: Path, sql: str):
    if not Path(db).is_file():
        return []
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in con.execute(sql)]
    finally:
        con.close()


def make_home() -> Path:
    home = Path(tempfile.mkdtemp(prefix="mem0-repro-"))
    sdir = home / ".copilot" / "session-state" / SESSION_ID
    sdir.mkdir(parents=True)
    events = [
        {"type": "session.start",
         "data": {"sessionId": SESSION_ID, "startTime": "2026-12-11T00:00:00Z",
                  "selectedModel": "test-model", "producer": "vscode-copilot-migration",
                  "context": {"cwd": REPO_CWD}}},
        {"type": "user.message", "timestamp": "2026-12-11T00:00:01Z",
         "data": {"content": PROMPT}},
        {"type": "assistant.message", "timestamp": "2026-12-11T00:00:02Z",
         "data": {"content": "The dispatcher records evidence, prepares a flush packet, "
                             "and a detached worker performs extraction."}},
    ]
    (sdir / "events.jsonl").write_text(
        "\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")
    return home


def hook_env(home: Path, **extra: str) -> dict[str, str]:
    env = os.environ.copy()
    env.update({
        "USERPROFILE": str(home),
        "HOME": str(home),
        "PYTHONPATH": str(ADAPTER),
        "MEM0_USER_ID": "smoke-test",
        "PYTHONIOENCODING": "utf-8",
    })
    env.pop("MEM0_CODE_DATA_DIR", None)  # prove what the default resolution does
    env.update(extra)
    return env


def run_hook(home: Path, action: list[str], payload: dict, **env_extra) -> None:
    proc = subprocess.run(
        [PY, str(ADAPTER / "mem0_adapter" / "dispatcher.py"), *action],
        input=json.dumps(payload).encode("utf-8"),
        capture_output=True, env=hook_env(home, **env_extra), timeout=60,
    )
    if proc.returncode != 0:
        print("  dispatcher exit", proc.returncode, proc.stderr.decode("utf-8", "replace"))


def copilot_payload(home: Path, **extra) -> dict:
    """The camelCase shape the installed hooks actually receive (logs/hooks.jsonl)."""
    base = {"sessionId": SESSION_ID, "timestamp": int(time.time() * 1000),
            "cwd": REPO_CWD,
            "transcriptPath": str(home / ".copilot" / "session-state" / SESSION_ID
                                  / "events.jsonl")}
    base.update(extra)
    return base


def wait_for_worker(log: Path, timeout: float = 12.0) -> str:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if log.is_file() and log.stat().st_size:
            text = log.read_text(encoding="utf-8", errors="replace")
            if text.strip():
                return text.strip().splitlines()[-1]
        time.sleep(0.25)
    return "<no worker output>"


# --------------------------------------------------------------------- LIVE


def live_snapshot() -> None:
    home = Path(os.path.expanduser("~"))
    data = home / ".mem0" / "vscode-copilot-plugin"
    wrong = home / ".mem0" / "mem0-plugin"
    print("== LIVE (read-only)")
    print("data dir       :", data)
    print("evidence rows  :", q(data / "evidence.sqlite3",
                               "select session_id, count(*) n from events "
                               "group by session_id order by n desc limit 3"))
    print("flush status   :", q(data / "evidence.sqlite3",
                               "select status, reason, count(*) n from flushes "
                               "group by status, reason"))
    print("provenance     :", q(data / "provenance.db",
                               "select count(*) sessions from sessions"),
          q(data / "provenance.db", "select count(*) memories from memories"))
    print("other data dir :", wrong,
          "pending=", len(list((wrong / "pending").glob("*.json"))) if wrong.is_dir() else 0,
          "worker_log=", (wrong / "flush-worker.log").stat().st_size
          if (wrong / "flush-worker.log").is_file() else 0)
    log = wrong / "flush-worker.log"
    if log.is_file():
        tail = [ln for ln in log.read_text(encoding="utf-8", errors="replace").splitlines()
                if ln.strip()][-3:]
        print("worker tail    :", tail)


# --------------------------------------------------------------------- BROKEN


def broken_run() -> tuple[Path, bool]:
    home = make_home()
    print("\n== BROKEN: camelCase payloads + default dirs (temp HOME:", home, ")")
    run_hook(home, ["session-start"],
             copilot_payload(home, source="new", initialPrompt=PROMPT))
    run_hook(home, ["user-prompt"], copilot_payload(home, prompt=PROMPT))
    run_hook(home, ["flush", "--reason", "pre-compact"],
             copilot_payload(home, trigger="auto", customInstructions=""))
    last = wait_for_worker(home / ".mem0" / "mem0-plugin" / "flush-worker.log")
    print("worker last    :", last)

    cfg_dir = home / ".mem0" / "vscode-copilot-plugin"
    wrong = home / ".mem0" / "mem0-plugin"
    sessions = q(cfg_dir / "evidence.sqlite3",
                 "select session_id, count(*) n from events group by session_id")
    flushes = q(cfg_dir / "evidence.sqlite3",
                "select status, session_id, attempts from flushes")
    print("evidence       :", sessions)
    print("flushes        :", flushes)
    print("pending(cfg)   :", len(list((cfg_dir / "pending").glob("*.json"))),
          " pending(wrong):", len(list((wrong / "pending").glob("*.json"))))
    print("worker log dir :", "mem0-plugin (wrong)" if (wrong / "flush-worker.log").is_file()
          else "missing")
    print("provenance     :", q(cfg_dir / "provenance.db",
                               "select count(*) n from sessions"),
          q(cfg_dir / "provenance.db", "select count(*) n from memories"))
    print("archive conv   :", q(cfg_dir / "archive-index.db", "select count(*) n from conv"))
    broken = (
        sessions == [{"session_id": "unknown-session", "n": 2}]
        and bool(flushes) and flushes[0]["status"] == "prepared"
        and "no-session-id" in last
    )
    print("=>", "reproduced: unknown-session, prepared-forever, split dirs, empty provenance"
          if broken else "NOT reproduced (fixes present, or the environment differs)")
    return home, broken


# --------------------------------------------------------------------- CONTROL


class FakeMemory:
    def __init__(self):
        self.n = 0
        self.add_calls = []

    def add(self, messages, *, user_id=None, run_id=None, metadata=None, prompt=None, **kw):
        self.add_calls.append({"messages": messages, "run_id": run_id, "metadata": metadata})
        out = []
        for m in messages:
            self.n += 1
            out.append({"id": f"mem-{self.n}", "event": "ADD", "memory": m["content"]})
        return {"results": out}


def control_run() -> Path:
    import hook_runner
    import memory_core
    from mem0_adapter import config as config_mod
    from mem0_adapter import dispatcher, llm_provider
    from mem0_adapter.provenance import open_registry

    home = make_home()
    data = home / ".mem0" / "vscode-copilot-plugin"
    os.environ["USERPROFILE"] = str(home)
    os.environ["HOME"] = str(home)
    os.environ["MEM0_CODE_DATA_DIR"] = str(data)
    os.environ["MEM0_USER_ID"] = "smoke-test"
    cfg = config_mod.load_config(env={"MEM0_USER_ID": "smoke-test"})
    assert Path(cfg.data_dir) == data, (cfg.data_dir, data)

    fake = FakeMemory()
    llm_provider.memory = lambda cfg=None: fake  # capture's documented seam
    launched: list[Path] = []
    hook_runner._launch_handoff = lambda p: launched.append(p) or True

    store = memory_core.EvidenceStore(data / "evidence.sqlite3")
    # snake_case here is exactly what normalization will produce for the camelCase payload
    payload = {"session_id": SESSION_ID, "cwd": REPO_CWD,
               "transcript_path": str(home / ".copilot" / "session-state" / SESSION_ID / "events.jsonl"),
               "prompt": PROMPT}
    try:
        dispatcher.run("session-start", payload, cfg=cfg, store=store)
        dispatcher.run("user-prompt", payload, cfg=cfg, store=store,
                       search_fn=lambda *a, **k: None)
        dispatcher.run("flush", {**payload, "trigger": "auto"}, cfg=cfg, store=store,
                       reason="pre-compact")
    finally:
        store.close()

    print("\n== CONTROL: one data dir + canonical session_id + fake memory")
    pend = sorted((data / "pending").glob("*.json"))
    print("pending        :", [p.name for p in pend])
    assert pend, "no handoff written into the config data dir"

    import flush_worker
    sys.argv = ["flush_worker.py", str(pend[0])]
    rc = flush_worker.main()
    print("worker exit    :", rc)

    print("flushes        :", q(data / "evidence.sqlite3",
                               "select status, session_id, attempts from flushes"))
    print("provenance     :", q(data / "provenance.db",
                               "select session_id, source_agent, status, cursor from sessions"))
    print("memories       :", q(data / "provenance.db",
                               "select memory_id, session_id from memories"))
    print("archive conv   :", q(data / "archive-index.db", "select count(*) n from conv"))
    reg = open_registry(cfg)
    try:
        rows = reg.list_sessions()
        mem = reg.session_for_memory("mem-1")
    finally:
        reg.close()
    print("memory_sources :", {k: mem.get(k) for k in
                                ("session_id", "source_agent", "workspace_path", "host")}
          if mem else None)
    assert len(rows) == 1 and rows[0]["session_id"] == SESSION_ID
    assert mem is not None
    print("=> control passes: completed flush + provenance + archive + memory join")
    return home


if __name__ == "__main__":
    keep = "--keep" in sys.argv[1:]
    live_snapshot()
    broken_home, broken = broken_run()
    control_home = control_run()
    if not keep:
        for home in (broken_home, control_home):
            shutil.rmtree(home, ignore_errors=True)
        print("\ntemp HOMEs removed (use --keep to inspect)")
    else:
        print("\nkept temp HOMEs:", broken_home, control_home)
    raise SystemExit(0 if broken else 1)
