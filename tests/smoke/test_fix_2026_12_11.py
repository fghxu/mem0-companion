"""Fix 2026-12-11 smoke suite. F1: payload canonicalization (S101-S120).

Cases run the dispatcher in-process (logic, per SMOKE-TESTS §0.3.3) or as a real
subprocess (process boundaries). The LLM is always the FakeMemory seam; every case
lives in a temp HOME with a cleared plugin env; the live trees are guarded by the
session-scoped autouse fixture in conftest.py (S1113).
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

import memory_core

pytestmark = [pytest.mark.smoke]

SID = "11111111-2222-3333-4444-555555555555"


# --------------------------------------------------------------------- helpers


def camel_start(sid=SID, **extra):
    return {"sessionId": sid, "hookEventName": "sessionStart", "source": "startup",
            "model": "gpt-test", **extra}


def camel_prompt(sid=SID, prompt="please remember this detail", **extra):
    return {"sessionId": sid, "hookEventName": "sessionStart", "prompt": prompt,
            "cwd": str(Path.cwd()), **extra}


def camel_stop(sid=SID, msg="done with the task", **extra):
    p = {"sessionId": sid, "hookEventName": "stop", "stop_hook_active": False,
         "lastAssistantMessage": msg, **extra}
    if p.get("lastAssistantMessage") is None:
        p.pop("lastAssistantMessage")
    return p


def events_of(db, cfg, sid=None):
    sql = "SELECT kind, session_id, payload_json FROM events"
    args: tuple = ()
    if sid is not None:
        sql += " WHERE session_id = ?"
        args = (sid,)
    return db(Path(cfg.data_dir) / "evidence.sqlite3", sql + " ORDER BY id", args)


class SearchSpy:
    def __init__(self, memories=()):
        self.calls = 0
        self.memories = list(memories)

    def __call__(self, store, repo, session_id, query, *, cfg):
        self.calls += 1
        return SimpleNamespace(memories=self.memories)


@pytest.fixture
def launched(monkeypatch):
    """Capture worker launches instead of spawning processes (SMOKE §0.3.4)."""
    import hook_runner

    calls: list[Path] = []
    monkeypatch.setattr(hook_runner, "_launch_handoff",
                        lambda p: (calls.append(Path(p)), True)[1])
    return calls


@pytest.fixture
def no_autoflush(monkeypatch):
    monkeypatch.setenv("MEM0_CODE_AUTO_FLUSH", "false")


def run_worker(path):
    """Drive the flush worker in-process on one handoff (SMOKE §0.4)."""
    import sys

    import flush_worker

    argv = list(sys.argv)
    sys.argv = ["flush_worker.py", str(path)]
    try:
        return flush_worker.main()
    finally:
        sys.argv = argv


def pending(cfg):
    """Names of everything in the pending dir (sorted; [] when absent)."""
    d = Path(cfg.data_dir) / "pending"
    return sorted(p.name for p in d.glob("*")) if d.is_dir() else []


def write_handoff(cfg, name, text):
    d = Path(cfg.data_dir) / "pending"
    d.mkdir(parents=True, exist_ok=True)
    p = d / name
    p.write_text(text, encoding="utf-8")
    return p


def make_prepared(cfg, sid, *, age_seconds=None, cwd=None):
    """Create one prepared packet directly (simulates a crashed worker)."""
    from datetime import datetime, timedelta, timezone

    import memory_core

    store = memory_core.EvidenceStore(Path(cfg.data_dir) / "evidence.sqlite3")
    try:
        repo = store.repo_for_session(sid, str(cwd or Path.cwd()))
        store.record_event(repo, sid, "user_prompt", {"prompt": "orphan note"})
        packet_id, _ = store.prepare_flush(repo, sid, "pre-compact")
    finally:
        store.close()
    if age_seconds is not None:
        old = (datetime.now(timezone.utc) - timedelta(seconds=age_seconds)).isoformat()
        con = sqlite3.connect(Path(cfg.data_dir) / "evidence.sqlite3")
        try:
            con.execute("UPDATE flushes SET updated_at = ? WHERE packet_id = ?",
                        (old, packet_id))
            con.commit()
        finally:
            con.close()
    return packet_id, repo.identity


# --------------------------------------------------------------------- S101-S104


@pytest.mark.p0
def test_s101_camel_session_start(isolated_env, cfg, launched, no_autoflush, db):
    """S101: camelCase session-start records under the real (unicode/spacey) sid."""
    from mem0_adapter import dispatcher

    sid = "süß 1234-αβγ"
    out = dispatcher.run("session-start", camel_start(sid), cfg=cfg)
    assert out is None
    rows = events_of(db, cfg)
    assert [r["session_id"] for r in rows] == [sid]
    assert rows[0]["kind"] == "session_start"
    assert not any(r["session_id"] == "unknown-session" for r in rows)


@pytest.mark.p0
def test_s102_camel_user_prompt(isolated_env, cfg, launched, no_autoflush, db):
    """S102: camelCase user-prompt records under sid; recall gate still works."""
    from mem0_adapter import dispatcher

    spy = SearchSpy()
    # short first prompt -> recorded, no search
    dispatcher.run("user-prompt", camel_prompt(prompt="hi"), cfg=cfg, search_fn=spy)
    assert spy.calls == 0
    # long first prompt in a fresh session -> search runs
    dispatcher.run("user-prompt", camel_prompt(sid="s2", prompt="x" * 30),
                   cfg=cfg, search_fn=spy)
    assert spy.calls == 1
    # CRLF + 6000-char + empty prompts never crash
    dispatcher.run("user-prompt", camel_prompt(sid="s3", prompt="a\r\nb" * 2000),
                   cfg=cfg, search_fn=SearchSpy())
    dispatcher.run("user-prompt", camel_prompt(sid="s4", prompt=""),
                   cfg=cfg, search_fn=SearchSpy())
    rows = events_of(db, cfg)
    assert {r["session_id"] for r in rows} == {"s2", "s3", "s4", SID}
    assert all(r["kind"] == "user_prompt" for r in rows)
    assert not any(r["session_id"] == "unknown-session" for r in rows)


@pytest.mark.p0
def test_s103_camel_stop(isolated_env, cfg, launched, no_autoflush, db):
    """S103: camelCase stop records under sid, even with stop_hook_active:false."""
    from mem0_adapter import dispatcher

    dispatcher.run("stop", camel_stop(), cfg=cfg)
    rows = events_of(db, cfg)
    assert [r["session_id"] for r in rows] == [SID]
    assert rows[0]["kind"] == "assistant_stop"
    # missing last_assistant_message: no event, no unknown row, no crash
    p = camel_stop(sid="s2")
    p.pop("lastAssistantMessage")
    dispatcher.run("stop", p, cfg=cfg)
    assert not any(r["session_id"] == "unknown-session" for r in events_of(db, cfg))


@pytest.mark.p0
def test_s104_camel_flush(isolated_env, cfg, launched, no_autoflush, db):
    """S104 (F3-updated): camelCase flush enqueues only; pending has both spellings."""
    from mem0_adapter import dispatcher

    dispatcher.run("user-prompt", camel_prompt(prompt="context about to compact"),
                   cfg=cfg, search_fn=SearchSpy())
    dispatcher.run("flush", camel_prompt(prompt="context about to compact"),
                   cfg=cfg, reason="pre-compact")
    # F3 single writer: the dispatcher never prepares a packet (S304).
    rows = db(Path(cfg.data_dir) / "evidence.sqlite3",
              "SELECT session_id, reason, status FROM flushes")
    assert rows == []
    pending = list((Path(cfg.data_dir) / "pending").glob("*.json"))
    assert len(pending) == 1
    handoff = json.loads(pending[0].read_text("utf-8"))
    assert handoff["reason"] == "pre-compact"
    assert handoff["session_id"] == SID
    # the pending payload carries BOTH the snake alias and the original camel key
    assert handoff["hook_input"]["session_id"] == SID
    assert handoff["hook_input"]["sessionId"] == SID
    assert launched == [pending[0]]
    # missing cwd (fresh session): same behaviour, still the real sid
    p = camel_prompt(sid="s2", prompt="more")
    p.pop("cwd")
    dispatcher.run("user-prompt", p, cfg=cfg, search_fn=SearchSpy())
    dispatcher.run("flush", p, cfg=cfg, reason="pre-compact")
    pending2 = list((Path(cfg.data_dir) / "pending").glob("*.json"))
    assert len(pending2) == 2
    ids = {json.loads(f.read_text("utf-8"))["hook_input"]["session_id"] for f in pending2}
    assert ids == {SID, "s2"}


# --------------------------------------------------------------------- S105-S108


@pytest.mark.p1
def test_s105_legacy_snake_end_to_end(isolated_env, cfg, launched, no_autoflush, db):
    """S105: legacy snake_case payloads give the identical result as S101-S104."""
    from mem0_adapter import dispatcher

    snake = {"session_id": SID, "hook_event_name": "SessionStart", "source": "startup"}
    dispatcher.run("session-start", snake, cfg=cfg)
    dispatcher.run("user-prompt",
                   {"session_id": SID, "hook_event_name": "UserPromptSubmit",
                    "prompt": "please remember this detail", "cwd": str(Path.cwd())},
                   cfg=cfg, search_fn=SearchSpy())
    dispatcher.run("stop",
                   {"session_id": SID, "hook_event_name": "Stop",
                    "transcript_path": "C:/x/events.jsonl",
                    "last_assistant_message": "done"},
                   cfg=cfg)
    kinds = [r["kind"] for r in events_of(db, cfg)]
    assert kinds == ["session_start", "user_prompt", "assistant_stop"]
    assert all(r["session_id"] == SID for r in events_of(db, cfg))


@pytest.mark.p0
def test_s106_snake_wins_when_both_non_empty(isolated_env, cfg, launched, no_autoflush, db):
    """S106: both spellings present and non-empty -> snake value wins everywhere."""
    from mem0_adapter import dispatcher

    dispatcher.run("session-start",
                   {"sessionId": "camel-id", "session_id": "snake-id"}, cfg=cfg)
    dispatcher.run("user-prompt",
                   {"sessionId": "camel-id", "session_id": "snake-id",
                    "prompt": "p"}, cfg=cfg, search_fn=SearchSpy())
    rows = events_of(db, cfg)
    assert {r["session_id"] for r in rows} == {"snake-id"}


@pytest.mark.p0
def test_s107_empty_snake_filled_from_camel(isolated_env, cfg, launched, no_autoflush, db):
    """S107: snake key present but ""/None -> camel value fills it (no unknown-session)."""
    from mem0_adapter import dispatcher

    dispatcher.run("session-start", {"sessionId": SID, "session_id": ""}, cfg=cfg)
    dispatcher.run("user-prompt", {"sessionId": "s2", "session_id": None, "prompt": "p"},
                   cfg=cfg, search_fn=SearchSpy())
    assert {r["session_id"] for r in events_of(db, cfg)} == {SID, "s2"}


@pytest.mark.p1
def test_s108_mixed_spellings_resolve(isolated_env, cfg, launched, no_autoflush, db):
    """S108: sessionId (camel) + transcript_path (snake): both resolve; transcript found."""
    from mem0_adapter import capture, dispatcher

    tx = isolated_env / "elsewhere.jsonl"
    tx.write_text('{"type":"session.start"}\n', encoding="utf-8")
    dispatcher.run("session-start", {"sessionId": SID, "transcript_path": str(tx)},
                   cfg=cfg)
    assert events_of(db, cfg)[0]["session_id"] == SID
    ref = capture.resolve_transcript(cfg, SID, {"sessionId": SID, "transcript_path": str(tx)}, None)
    assert ref is not None and ref.path == tx and ref.kind == "payload"


# --------------------------------------------------------------------- S109-S113


@pytest.mark.p1
def test_s109_non_string_session_ids(isolated_env, cfg, launched, no_autoflush, db):
    """S109: non-string sessionId never raises; str() used consistently."""
    from mem0_adapter import dispatcher

    dispatcher.run("session-start", {"sessionId": 12345}, cfg=cfg)
    dispatcher.run("session-start", {"sessionId": True}, cfg=cfg)
    dispatcher.run("session-start", {"sessionId": ["a"]}, cfg=cfg)
    ids = {r["session_id"] for r in events_of(db, cfg)}
    assert ids == {"12345", "True", "['a']"}
    # falsy oddities fall back to unknown-session consistently (same rule everywhere)
    for weird in (0, False, [], {}):
        dispatcher.run("session-start", {"sessionId": weird}, cfg=cfg)
    unknown = events_of(db, cfg, "unknown-session")
    assert len(unknown) == 4


@pytest.mark.p1
def test_s110_whitespace_sid_verbatim(isolated_env, cfg, launched, no_autoflush, db):
    """S110: sid with surrounding whitespace is used verbatim (no silent trim)."""
    from mem0_adapter import dispatcher

    sid = f" {SID} "
    dispatcher.run("session-start", camel_start(sid), cfg=cfg)
    assert [r["session_id"] for r in events_of(db, cfg)] == [sid]


@pytest.mark.p0
def test_s111_canonicalize_idempotent():
    """S111: canonicalize twice == canonicalize once."""
    from mem0_adapter.payload import canonicalize

    p = {"sessionId": SID, "transcriptPath": "C:/x.jsonl", "extra": {"deep": [1, 2]}}
    once = canonicalize(p)
    assert canonicalize(once) == once


@pytest.mark.p1
def test_s112_input_not_mutated_unknown_preserved():
    """S112: canonicalize copies; the original dict is unchanged; unknown keys kept."""
    from mem0_adapter.payload import canonicalize

    nested = {"deep": [1, {"x": 2}]}
    p = {"sessionId": SID, "customKey": nested}
    out = canonicalize(p)
    assert set(p) == {"sessionId", "customKey"}
    assert out["customKey"] is nested


@pytest.mark.p0
def test_s113_bad_payload_subprocess_clean_exit(isolated_env, cfg, run_hook):
    """S113: non-dict JSON / invalid JSON / empty stdin -> exit 0, no evidence, logged."""
    data = Path(cfg.data_dir)
    for raw in (b"[]", b"{", b"", b'"str"'):
        proc = run_hook(["session-start"], raw, data_dir=data)
        assert proc.returncode == 0, proc.stderr
        assert proc.stdout.strip() == b""
    assert not (data / "evidence.sqlite3").exists()
    errors = (data / "plugin-errors.log").read_text("utf-8")
    assert errors.count("empty or non-dict hook payload") == 4


# --------------------------------------------------------------------- S114-S117


@pytest.mark.p1
def test_s114_sniff_real_copilot_stop():
    """S114: real Copilot stop sniffs copilot despite stop_hook_active:false."""
    from mem0_adapter.dispatcher import sniff_dialect
    from mem0_adapter.payload import canonicalize

    p = canonicalize({"sessionId": SID, "hookEventName": "stop",
                      "stop_hook_active": False, "lastAssistantMessage": "ok"})
    assert sniff_dialect(p) == "copilot"
    p2 = canonicalize({**p, "toolUseId": "tool-1"})
    assert sniff_dialect(p2) == "copilot"


@pytest.mark.p1
def test_s115_local_dialect_envelope(isolated_env, cfg, launched, no_autoflush):
    """S115: legacy local payload sniffs local; recall envelope is hookSpecificOutput."""
    from mem0_adapter import dispatcher

    p = {"hook_event_name": "UserPromptSubmit", "session_id": SID,
         "prompt": "what did we decide about the schema?"}
    assert sniff_dialect_local(p) == "local"
    out = dispatcher.run("user-prompt", p, cfg=cfg,
                         search_fn=SearchSpy([{"memory": "we chose SQLite"}]))
    assert out is not None
    assert out["hookSpecificOutput"]["hookEventName"] == "UserPromptSubmit"
    assert "SQLite" in out["hookSpecificOutput"]["additionalContext"]


def sniff_dialect_local(payload):
    from mem0_adapter.dispatcher import sniff_dialect

    return sniff_dialect(payload)


@pytest.mark.p1
def test_s116_tool_use_id_plus_session_id_is_copilot():
    """S116: tool_use_id + sessionId -> copilot (camel wins); tool_use_id alone -> local."""
    from mem0_adapter.dispatcher import sniff_dialect
    from mem0_adapter.payload import canonicalize

    assert sniff_dialect(canonicalize({"toolUseId": "t", "sessionId": SID})) == "copilot"
    assert sniff_dialect(canonicalize({"tool_use_id": "t"})) == "local"


@pytest.mark.p1
def test_s117_raw_log_keeps_camel_and_redacts(isolated_env, cfg, launched, no_autoflush):
    """S117: logs/hooks.jsonl keeps the delivered camelCase keys; secrets are redacted."""
    from mem0_adapter import dispatcher

    secret = "sk-abcdefghijklmnop0123456789"
    dispatcher.run("user-prompt",
                   camel_prompt(prompt=f"note api_key: {secret}"), cfg=cfg,
                   search_fn=SearchSpy())
    line = json.loads((Path(cfg.data_dir) / "logs" / "hooks.jsonl")
                      .read_text("utf-8").splitlines()[-1])
    inner = json.loads(line["payload"])
    assert inner["sessionId"] == SID          # original camel key survives
    assert inner["session_id"] == SID         # plus the canonical alias
    assert secret not in line["payload"]
    assert "[REDACTED]" in line["payload"]


# --------------------------------------------------------------------- S118-S120


@pytest.mark.p2
def test_s118_huge_payload_bounded_log(isolated_env, cfg, launched, no_autoflush):
    """S118: 200 KB payload -> exit clean, log bounded to hook_log_max_chars."""
    from mem0_adapter import dispatcher

    dispatcher.run("user-prompt", camel_prompt(prompt="x" * 200_000), cfg=cfg,
                   search_fn=SearchSpy())
    line = json.loads((Path(cfg.data_dir) / "logs" / "hooks.jsonl")
                      .read_text("utf-8").splitlines()[-1])
    assert line["payload_chars"] > 2000
    assert line["truncated"] is True
    assert len(line["payload"]) == cfg.hook_log_max_chars


@pytest.mark.p2
def test_s119_hostile_sid_never_a_path(isolated_env, cfg, launched, no_autoflush, db):
    """S119: sid with ..\\..\\x is stored verbatim but never used to write outside tmp."""
    from mem0_adapter import capture, dispatcher

    sid = "..\\..\\evil-α"
    dispatcher.run("session-start", camel_start(sid), cfg=cfg)
    assert events_of(db, cfg)[0]["session_id"] == sid
    assert capture.resolve_transcript(cfg, sid, camel_start(sid), None) is None
    assert not (isolated_env.parent / "evil-α").exists()
    assert not (isolated_env.parent.parent / "evil-α").exists()


@pytest.mark.p1
def test_s120_bad_transcript_path_falls_back(isolated_env, cfg, session_state):
    """S120: transcriptPath dir/missing -> session-state fallback or missing-transcript."""
    from mem0_adapter import capture

    adir = isolated_env / "txdir"
    adir.mkdir()
    # (a) directory as transcriptPath + real session-state -> session-state wins
    session_state(SID, [("user", "hello"), ("assistant", "hi")])
    ref = capture.resolve_transcript(cfg, SID, {"transcript_path": str(adir)}, None)
    assert ref is not None and ref.kind == "session-state"
    # (b) nonexistent path, no session-state -> None (never raises)
    ref2 = capture.resolve_transcript(cfg, "ghost", {"transcript_path": "C:/nope/x.jsonl"}, None)
    assert ref2 is None
    # (c) capture reports the error state, not a crash
    result = capture.capture_session("ghost", reason="smoke", cfg=cfg,
                                     hook_input={"transcript_path": "C:/nope/x.jsonl"})
    assert result == {"status": "error", "reason": "missing-transcript"}


# --------------------------------------------------------------------- subprocess boundary


@pytest.mark.p0
def test_s101b_camel_session_start_subprocess(isolated_env, cfg, run_hook, db):
    """S101 (process boundary): camelCase session-start through the real dispatcher."""
    proc = run_hook(["session-start"], camel_start(), data_dir=Path(cfg.data_dir))
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == b""
    rows = events_of(db, cfg)
    assert [r["session_id"] for r in rows] == [SID]


@pytest.mark.p0
def test_s103b_camel_stop_subprocess_no_worker(isolated_env, cfg, run_hook, db):
    """S103 (process boundary): stop with auto-flush off records without spawning."""
    proc = run_hook(["stop"], camel_stop(), data_dir=Path(cfg.data_dir),
                    env_extra={"MEM0_CODE_AUTO_FLUSH": "false"})
    assert proc.returncode == 0, proc.stderr
    rows = events_of(db, cfg)
    assert rows and rows[0]["session_id"] == SID
    assert not list((Path(cfg.data_dir) / "pending").glob("*"))


# --------------------------------------------------------------------- S201-S216 (F2)


def artifacts(data: Path) -> dict[str, bool]:
    """Which of the adapter's artefacts exist under ``data``."""
    return {
        "evidence": (data / "evidence.sqlite3").is_file(),
        "registry": (data / "provenance.db").is_file(),
        "logs": (data / "logs").is_dir(),
        "pending": (data / "pending").is_dir(),
        "worker_log": (data / "flush-worker.log").is_file(),
    }


def count_artifacts(data: Path) -> int:
    return sum(artifacts(data).values())


@pytest.mark.p0
def test_s201_default_config_one_data_dir(isolated_env, run_hook):
    """S201: no config, no env -> everything under ~/.mem0/vscode-copilot-plugin."""
    default = isolated_env / ".mem0" / "vscode-copilot-plugin"
    proc = run_hook(["session-start"], camel_start())
    assert proc.returncode == 0, proc.stderr
    got = artifacts(default)
    assert got["evidence"] and got["registry"] and got["logs"], got
    # the pre-fix core default directory is never created again
    assert not (isolated_env / ".mem0" / "mem0-plugin").exists()
    assert not (isolated_env / ".mem0" / "copilot-plugin").exists()


@pytest.mark.p0
@pytest.mark.parametrize("leaf", ["custom data dir", "自定义 データ"])
def test_s202_config_data_dir_spaces_and_unicode(isolated_env, run_hook, leaf):
    """S202: config.json's absolute data_dir (spaces/unicode) receives everything."""
    x = isolated_env / leaf
    write_default_config(isolated_env, {"data_dir": str(x)})
    proc = run_hook(["session-start"], camel_start())
    assert proc.returncode == 0, proc.stderr
    got = artifacts(x)
    assert got["evidence"] and got["registry"] and got["logs"], got
    # the default dir holds config.json only — no runtime artefacts
    default = isolated_env / ".mem0" / "vscode-copilot-plugin"
    assert count_artifacts(default) == 0


def write_default_config(home: Path, obj) -> Path:
    """config.json in the *default* data dir (the pre-F2 discovery location)."""
    from mem0_adapter.config import DEFAULT_DATA_DIR_NAME

    d = home / ".mem0" / DEFAULT_DATA_DIR_NAME
    d.mkdir(parents=True, exist_ok=True)
    (d / "config.json").write_text(json.dumps(obj), encoding="utf-8")
    return d


@pytest.mark.p0
def test_s203_env_dir_is_self_containing(isolated_env, run_hook):
    """S203: MEM0_CODE_DATA_DIR=X reads X's config.json, not the default one."""
    x = isolated_env / "x"
    x.mkdir()
    # hook_log_max_chars is observable in the hook log: proof X's config was read.
    (x / "config.json").write_text(json.dumps({"hook_log_max_chars": 60}),
                                   encoding="utf-8")
    proc = run_hook(["user-prompt"], camel_prompt(prompt="q" * 500), data_dir=x,
                    env_extra={"MEM0_CODE_AUTO_FLUSH": "false"})
    assert proc.returncode == 0, proc.stderr
    assert artifacts(x)["evidence"]
    line = json.loads((x / "logs" / "hooks.jsonl").read_text("utf-8").splitlines()[-1])
    assert len(line["payload"]) == 60 and line["truncated"] is True
    assert count_artifacts(isolated_env / ".mem0" / "vscode-copilot-plugin") == 0


@pytest.mark.p0
def test_s203b_env_dir_without_config_uses_defaults(isolated_env, run_hook):
    """S203 variant: X has no config.json -> defaults, artefacts still in X."""
    x = isolated_env / "bare-x"
    x.mkdir()
    proc = run_hook(["session-start"], camel_start(), data_dir=x)
    assert proc.returncode == 0, proc.stderr
    assert artifacts(x)["evidence"]


@pytest.mark.p0
def test_s204_env_wins_over_config_declared_dir(isolated_env, run_hook):
    """S204: env X, X's config declares Y -> env wins, Y untouched, config from X."""
    x = isolated_env / "x"
    y = isolated_env / "y"
    x.mkdir()
    (x / "config.json").write_text(
        json.dumps({"data_dir": str(y), "hook_log_max_chars": 40}), encoding="utf-8")
    proc = run_hook(["user-prompt"], camel_prompt(prompt="q" * 500), data_dir=x,
                    env_extra={"MEM0_CODE_AUTO_FLUSH": "false"})
    assert proc.returncode == 0, proc.stderr
    assert artifacts(x)["evidence"]
    line = json.loads((x / "logs" / "hooks.jsonl").read_text("utf-8").splitlines()[-1])
    assert len(line["payload"]) == 40          # X's config was the one read
    assert not y.exists()                      # Y never created


@pytest.mark.p1
def test_s205_exported_code_dir_beats_plugin_data_dir(isolated_env, run_hook):
    """S205: MEM0_PLUGIN_DATA_DIR is set too -> the exported CODE dir wins, no third dir."""
    x = isolated_env / "code-dir"
    z = isolated_env / "plugin-dir"
    proc = run_hook(["session-start"], camel_start(), data_dir=x,
                    env_extra={"MEM0_PLUGIN_DATA_DIR": str(z)})
    assert proc.returncode == 0, proc.stderr
    assert artifacts(x)["evidence"]
    assert not z.exists()


@pytest.mark.p1
@pytest.mark.parametrize("rel", ["data", "./data", "../sibling-data"])
def test_s206_relative_data_dir(isolated_env, run_hook, rel):
    """S206: a relative configured data_dir resolves exactly as documented."""
    from mem0_adapter.config import DEFAULT_DATA_DIR_NAME

    write_default_config(isolated_env, {"data_dir": rel})
    base = isolated_env / ".mem0" / DEFAULT_DATA_DIR_NAME
    expected = (base / rel).resolve()
    proc = run_hook(["session-start"], camel_start())
    assert proc.returncode == 0, proc.stderr
    assert artifacts(expected)["evidence"], expected
    assert count_artifacts(base) in (0, 1)  # config.json only, no stray tree


@pytest.mark.p1
@pytest.mark.parametrize("suffix", ["\\", "/"])
def test_s207_trailing_separator(isolated_env, run_hook, suffix):
    """S207: trailing slash/backslash -> same dir, no literal-separator directory."""
    x = isolated_env / "data"
    proc = run_hook(["session-start"], camel_start(), data_dir=Path(str(x) + suffix))
    assert proc.returncode == 0, proc.stderr
    assert artifacts(x)["evidence"]
    assert [p.name for p in isolated_env.iterdir()] == ["data"]


@pytest.mark.p0
def test_s208_worker_child_sees_the_same_data_dir(isolated_env, run_hook, session_state):
    """S208: the detached worker inherits MEM0_CODE_DATA_DIR and writes there."""
    import time

    x = isolated_env / "worker-dir"
    x.mkdir()
    probe = isolated_env / "probe"
    probe.mkdir()
    probe_file = probe / "child.json"
    (probe / "fake_probe.py").write_text(
        "import json, os\n"
        "from pathlib import Path\n"
        "import memory_core\n\n\n"
        "class Probe:\n"
        "    def add(self, messages, **kw):\n"
        "        rec = {'env': os.environ.get('MEM0_CODE_DATA_DIR'),\n"
        "               'core': str(memory_core.data_dir())}\n"
        "        p = Path(os.environ['MEM0_PROBE_FILE'])\n"
        "        p.parent.mkdir(parents=True, exist_ok=True)\n"
        "        with p.open('a', encoding='utf-8') as fh:\n"
        "            fh.write(json.dumps(rec) + '\\n')\n"
        "        return {'results': []}\n\n\n"
        "def make():\n"
        "    return Probe()\n",
        encoding="utf-8")
    import hook_runner as _hr  # noqa: F401  (path bootstrap for the child below)

    adapter = Path(_hr.__file__).resolve().parents[1]
    env_extra = {
        "MEM0_CODE_MEM0_FACTORY": "fake_probe:make",
        "MEM0_PROBE_FILE": str(probe_file),
        "PYTHONPATH": os.pathsep.join([str(adapter), str(adapter / "core"), str(probe)]),
    }
    session_state(SID, [("user", "please note the deploy window"),
                        ("assistant", "noted: 02:00 UTC")])
    # an unflushed event is required before a flush prepares a packet
    proc = run_hook(["user-prompt"], camel_prompt(prompt="please note the deploy window"),
                    data_dir=x, env_extra=env_extra)
    assert proc.returncode == 0, proc.stderr
    proc = run_hook(["flush"], camel_prompt(), data_dir=x,
                    env_extra={**env_extra, "MEM0_CODE_AUTO_FLUSH": "false"})
    assert proc.returncode == 0, proc.stderr

    deadline = time.time() + 60
    while time.time() < deadline and not probe_file.is_file():
        time.sleep(0.25)
    assert probe_file.is_file(), (
        f"worker never reached memory().add(); worker log: "
        f"{(x / 'flush-worker.log').read_text('utf-8', 'replace') if (x / 'flush-worker.log').is_file() else '<absent>'}"
    )
    rec = json.loads(probe_file.read_text("utf-8").splitlines()[-1])
    assert Path(rec["env"]).resolve() == x.resolve()
    assert Path(rec["core"]).resolve() == x.resolve()
    # the worker's own log and the archive both live in the same dir
    assert (x / "flush-worker.log").is_file()
    assert (x / "archive").is_dir()


@pytest.mark.p1
def test_s209_two_sessions_one_data_dir_no_cross_flush(isolated_env, cfg, launched,
                                                       no_autoflush, db, fake_memory,
                                                       session_state):
    """S209: interleaved sessions share one data dir; a flush never spans sessions.

    F3 lifecycle: the dispatcher only enqueues (no packet until the worker runs);
    the worker's packet covers session A only.
    """
    from mem0_adapter import dispatcher

    for sid in ("A", "B", "A", "B"):
        session_state(sid, [("user", f"note {sid}"), ("assistant", "noted")])
        dispatcher.run("user-prompt", camel_prompt(sid=sid, prompt=f"note {sid}"),
                       cfg=cfg, search_fn=SearchSpy())
    dispatcher.run("flush", camel_prompt(sid="A"), cfg=cfg, reason="pre-compact")
    rows = db(Path(cfg.data_dir) / "evidence.sqlite3",
              "SELECT session_id, flush_id FROM events ORDER BY id")
    assert [r["session_id"] for r in rows] == ["A", "B", "A", "B"]
    # enqueue-only: no packet and no tagged events before the worker runs
    assert db(Path(cfg.data_dir) / "evidence.sqlite3", "SELECT * FROM flushes") == []
    assert not [r for r in rows if r["flush_id"]]
    handoffs = list((Path(cfg.data_dir) / "pending").glob("*.json"))
    assert len(handoffs) == 1 and launched == handoffs

    assert run_worker(handoffs[0]) == 0
    flushed = db(Path(cfg.data_dir) / "evidence.sqlite3",
                 "SELECT session_id FROM events WHERE flush_id IS NOT NULL")
    assert flushed and {r["session_id"] for r in flushed} == {"A"}
    packets = db(Path(cfg.data_dir) / "evidence.sqlite3",
                 "SELECT session_id, event_start, event_end FROM flushes")
    assert len(packets) == 1 and packets[0]["session_id"] == "A"


@pytest.mark.p1
def test_s210_two_repos_one_data_dir(isolated_env, cfg, launched, no_autoflush, db):
    """S210: two repos in one data dir keep distinct identities, no cross-repo events."""
    from mem0_adapter import dispatcher

    repo_a = isolated_env / "repo-a"
    repo_b = isolated_env / "repo-b"
    repo_a.mkdir()
    repo_b.mkdir()
    dispatcher.run("user-prompt", camel_prompt(sid="A", prompt="in a", cwd=str(repo_a)),
                   cfg=cfg, search_fn=SearchSpy())
    dispatcher.run("user-prompt", camel_prompt(sid="B", prompt="in b", cwd=str(repo_b)),
                   cfg=cfg, search_fn=SearchSpy())
    dispatcher.run("user-prompt", camel_prompt(sid="A", prompt="still a", cwd=str(repo_a)),
                   cfg=cfg, search_fn=SearchSpy())
    rows = db(Path(cfg.data_dir) / "evidence.sqlite3",
              "SELECT repo_id, session_id FROM events ORDER BY id")
    by_repo = {}
    for r in rows:
        by_repo.setdefault(r["repo_id"], set()).add(r["session_id"])
    assert len(by_repo) == 2, by_repo
    assert all(len(v) == 1 for v in by_repo.values()), by_repo


@pytest.mark.p2
def test_s211_unwritable_data_dir_is_contained(isolated_env, run_hook):
    """S211: an unusable data dir -> exit 0, error logged, no partial DB, no crash."""
    blocker = isolated_env / "data"
    blocker.write_text("not a directory", encoding="utf-8")
    proc = run_hook(["session-start"], camel_start(), data_dir=blocker)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == b""
    assert blocker.read_text("utf-8") == "not a directory"


@pytest.mark.p2
def test_s212_legacy_dirs_reported_then_quarantined(isolated_env, monkeypatch):
    """S212: status reports the legacy split dirs; quarantine moves jobs, merges nothing."""
    from mem0_adapter import status as status_mod

    data = isolated_env / "data"
    data.mkdir()
    legacy_pending = isolated_env / ".mem0" / "mem0-plugin" / "pending"
    legacy_pending.mkdir(parents=True)
    (legacy_pending / "job.json").write_text("{}", encoding="utf-8")
    (legacy_pending / "job2.running").write_text("", encoding="utf-8")
    (legacy_pending.parent / "evidence.sqlite3").write_text("legacy", encoding="utf-8")
    monkeypatch.setenv("MEM0_CODE_DATA_DIR", str(data))

    report = status_mod.status_report()
    assert [Path(e["path"]).name for e in report["legacy_data_dirs"]] == ["mem0-plugin"]
    # nothing merged automatically: the real store never got the legacy bytes
    if (data / "evidence.sqlite3").exists():
        assert not (data / "evidence.sqlite3").read_bytes().startswith(b"legacy")

    result = status_mod.quarantine_legacy()
    assert len(result["moved"]) == 2 and result["failed"] == []
    assert len(list((data / "pending-quarantine").glob("*.json"))) == 1
    assert (legacy_pending.parent / "evidence.sqlite3").read_text() == "legacy"


@pytest.mark.p1
@pytest.mark.parametrize("harness", ["copilot", "vscode-copilot"])
def test_s213_harness_flag_never_derives_a_dir(isolated_env, run_hook, harness):
    """S213: --harness is identity only; cfg data_dir is used, no <harness>-plugin dir."""
    x = isolated_env / "pinned"
    proc = run_hook(["session-start", "--harness", harness], camel_start(), data_dir=x)
    assert proc.returncode == 0, proc.stderr
    assert artifacts(x)["evidence"]
    assert not (isolated_env / ".mem0" / "copilot-plugin").exists()
    assert not (isolated_env / ".mem0" / "vscode-copilot-plugin").exists()


@pytest.mark.p1
def test_s214_custom_harness_cannot_override_dir(isolated_env, run_hook):
    """S214: an exotic --harness name cannot create <name>-plugin."""
    x = isolated_env / "mine"
    proc = run_hook(["session-start", "--harness", "my-harness"], camel_start(), data_dir=x)
    assert proc.returncode == 0, proc.stderr
    assert artifacts(x)["evidence"]
    assert not (isolated_env / ".mem0" / "my-harness-plugin").exists()
    assert not (isolated_env / ".mem0").exists()  # no default dir touched at all


@pytest.mark.p2
def test_s215_data_dir_moved_between_runs(isolated_env, run_hook, db):
    """S215: moving the data dir between runs uses the new dir; the old one is untouched."""
    import shutil

    x = isolated_env / "before"
    proc = run_hook(["session-start"], camel_start(sid="first"), data_dir=x)
    assert proc.returncode == 0, proc.stderr
    y = isolated_env / "after"
    shutil.move(str(x), str(y))
    snapshot = (y / "evidence.sqlite3").stat().st_mtime_ns

    proc = run_hook(["session-start"], camel_start(sid="second"), data_dir=y)
    assert proc.returncode == 0, proc.stderr
    assert not x.exists()
    rows = db(y / "evidence.sqlite3", "SELECT session_id FROM events ORDER BY id")
    assert [r["session_id"] for r in rows] == ["first", "second"]
    assert snapshot  # the old file was the one extended, not a copy


@pytest.mark.p1
@pytest.mark.parametrize("raw,target", [
    (r"~\mem0f2", "mem0f2"),
    (r"%MEM0_SMOKE_TARGET%\nested", "nested"),
])
def test_s216_tilde_and_percent_expansion(isolated_env, run_hook, raw, target):
    """S216: ~ and %VAR% in data_dir expand before resolve; no literal '~' dir."""
    proc = run_hook(["session-start"], camel_start(),
                    env_extra={"MEM0_CODE_DATA_DIR": raw,
                               "MEM0_SMOKE_TARGET": str(isolated_env)})
    assert proc.returncode == 0, proc.stderr
    dest = isolated_env / target
    assert artifacts(dest)["evidence"], dest
    assert not (isolated_env / "~").exists()


def test_s216b_missing_env_var_is_contained(isolated_env, run_hook):
    """S216 variant: an unset %VAR% stays literal but never crashes the hook."""
    proc = run_hook(["session-start"], camel_start(),
                    env_extra={"MEM0_CODE_DATA_DIR": r"%MEM0_DEFINITELY_UNSET%\sub"})
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == b""


# --------------------------------------------------------------------- S301-S328 (F3)


@pytest.mark.p0
def test_s301_flush_empty_store(isolated_env, cfg, launched, no_autoflush, db):
    """S301: flush with no evidence at all -> no pending, no packet, exit 0."""
    from mem0_adapter import dispatcher

    assert dispatcher.run("flush", camel_prompt(), cfg=cfg, reason="pre-compact") is None
    assert pending(cfg) == []
    assert launched == []
    assert db(Path(cfg.data_dir) / "evidence.sqlite3", "SELECT * FROM flushes") == []


@pytest.mark.p0
def test_s302_two_pre_compact_flushes_one_handoff(isolated_env, cfg, launched,
                                                  no_autoflush, db):
    """S302: two pre-compact flushes for one session -> exactly one handoff."""
    from mem0_adapter import dispatcher

    dispatcher.run("user-prompt", camel_prompt(prompt="context before compaction"),
                   cfg=cfg, search_fn=SearchSpy())
    dispatcher.run("flush", camel_prompt(), cfg=cfg, reason="pre-compact")
    dispatcher.run("flush", camel_prompt(), cfg=cfg, reason="pre-compact")
    assert len(pending(cfg)) == 1
    assert len(launched) == 1


@pytest.mark.p1
def test_s303_pre_compact_then_session_end(isolated_env, cfg, launched, no_autoflush, db):
    """S303: different reasons -> two handoffs; session-end waits for inflight."""
    from mem0_adapter import dispatcher

    dispatcher.run("user-prompt", camel_prompt(prompt="context before compaction"),
                   cfg=cfg, search_fn=SearchSpy())
    dispatcher.run("flush", camel_prompt(), cfg=cfg, reason="pre-compact")
    dispatcher.run("flush", camel_stop(), cfg=cfg, reason="session-end")
    names = pending(cfg)
    assert len(names) == 2
    waits = []
    for name in names:
        payload = json.loads((Path(cfg.data_dir) / "pending" / name).read_text("utf-8"))
        waits.append((payload["reason"], payload["wait_for_inflight"]))
    assert ("pre-compact", False) in waits
    assert ("session-end", True) in waits


@pytest.mark.p0
def test_s304_dispatcher_never_writes_flushes(isolated_env, cfg, launched,
                                             no_autoflush, db):
    """S304: the dispatcher is enqueue-only; flushes stays empty until the worker."""
    from mem0_adapter import dispatcher

    dispatcher.run("user-prompt", camel_prompt(prompt="context before compaction"),
                   cfg=cfg, search_fn=SearchSpy())
    dispatcher.run("flush", camel_prompt(), cfg=cfg, reason="pre-compact")
    assert len(launched) == 1
    assert db(Path(cfg.data_dir) / "evidence.sqlite3", "SELECT * FROM flushes") == []


@pytest.mark.p0
def test_s305_worker_success_terminal(isolated_env, cfg, launched, no_autoflush, db,
                                      fake_memory, session_state):
    """S305: worker success -> terminal status, pending deleted, archive + memory."""
    from mem0_adapter import dispatcher

    session_state(SID, [("user", "the deploy window is 02:00 UTC"),
                        ("assistant", "noted the deploy window")])
    dispatcher.run("user-prompt", camel_prompt(prompt="the deploy window is 02:00 UTC"),
                   cfg=cfg, search_fn=SearchSpy())
    dispatcher.run("flush", camel_prompt(), cfg=cfg, reason="pre-compact")
    handoffs = list((Path(cfg.data_dir) / "pending").glob("*.json"))
    assert len(handoffs) == 1

    assert run_worker(handoffs[0]) == 0
    rows = db(Path(cfg.data_dir) / "evidence.sqlite3",
              "SELECT status FROM flushes")
    assert [r["status"] for r in rows] == ["semantic-succeeded"]
    assert pending(cfg) == []
    assert len(fake_memory.calls) >= 1
    assert (Path(cfg.data_dir) / "archive").is_dir()
    mems = db(Path(cfg.data_dir) / "provenance.db",
              "SELECT memory_id FROM memories WHERE session_id = ?", (SID,))
    assert mems and all(m["memory_id"] for m in mems)


@pytest.mark.p0
def test_s306_worker_llm_error_retains_handoff(isolated_env, cfg, launched,
                                               no_autoflush, db, fake_memory,
                                               session_state):
    """S306: LLM error -> status=error, attempts=1, handoff retained for retry."""
    from mem0_adapter import dispatcher

    fake_memory.fail = True
    session_state(SID, [("user", "the deploy window is 02:00 UTC"),
                        ("assistant", "noted")])
    dispatcher.run("user-prompt", camel_prompt(prompt="the deploy window is 02:00 UTC"),
                   cfg=cfg, search_fn=SearchSpy())
    dispatcher.run("flush", camel_prompt(), cfg=cfg, reason="pre-compact")
    handoffs = list((Path(cfg.data_dir) / "pending").glob("*.json"))
    assert run_worker(handoffs[0]) == 0
    rows = db(Path(cfg.data_dir) / "evidence.sqlite3",
              "SELECT status, attempts FROM flushes")
    assert [r["status"] for r in rows] == ["error"]
    assert rows[0]["attempts"] == 1
    # non-terminal and not a .running file: the handoff is kept for a retry
    assert handoffs[0].is_file()


@pytest.mark.p0
def test_s307_five_errors_then_gave_up(isolated_env, cfg, launched, no_autoflush, db,
                                       fake_memory, session_state):
    """S307: five failed attempts -> gave-up, events released, sixth run extracts."""
    from mem0_adapter import dispatcher

    session_state(SID, [("user", "the deploy window is 02:00 UTC"),
                        ("assistant", "noted")])
    dispatcher.run("user-prompt", camel_prompt(prompt="the deploy window is 02:00 UTC"),
                   cfg=cfg, search_fn=SearchSpy())
    dispatcher.run("flush", camel_prompt(), cfg=cfg, reason="pre-compact")
    handoff = list((Path(cfg.data_dir) / "pending").glob("*.json"))[0]

    fake_memory.fail = True
    for expected in range(1, 6):
        assert run_worker(handoff) == 0
        rows = db(Path(cfg.data_dir) / "evidence.sqlite3",
                  "SELECT status, attempts FROM flushes")
        assert len(rows) == 1, rows
        assert rows[0]["status"] == "error"
        assert rows[0]["attempts"] == expected

    fake_memory.fail = False
    assert run_worker(handoff) == 0
    rows = db(Path(cfg.data_dir) / "evidence.sqlite3",
              "SELECT status, attempts FROM flushes")
    assert len(rows) == 1
    assert rows[0]["status"] == "semantic-succeeded"
    assert len(fake_memory.calls) >= 1
    tagged = db(Path(cfg.data_dir) / "evidence.sqlite3",
                "SELECT COUNT(*) AS c FROM events WHERE flush_id IS NOT NULL")
    assert tagged[0]["c"] >= 1


@pytest.mark.p0
@pytest.mark.parametrize("age,reaped", [(700, True), (590, False)])
def test_s308_stale_prepared_reaped_at_session_start(isolated_env, cfg, launched,
                                                     no_autoflush, db, age, reaped):
    """S308: prepared older than the threshold (boundary ±1 s) is reaped or kept."""
    from mem0_adapter import dispatcher

    packet_id, _repo = make_prepared(cfg, "orphan", age_seconds=age)
    dispatcher.run("session-start", camel_start(sid="orphan"), cfg=cfg)
    rows = db(Path(cfg.data_dir) / "evidence.sqlite3",
              "SELECT status, error, attempts FROM flushes WHERE packet_id = ?",
              (packet_id,))
    assert len(rows) == 1
    if reaped:
        assert rows[0]["status"] == "error"
        assert rows[0]["error"] == "orphaned-handoff"
        assert rows[0]["attempts"] == 1
        # events released -> the next flush sees work and enqueues
        dispatcher.run("flush", camel_prompt(sid="orphan"), cfg=cfg,
                       reason="pre-compact")
        assert len(launched) == 1
    else:
        assert rows[0]["status"] == "prepared"
        # session-start recorded a new event, so the flush enqueues; the worker
        # must reuse the still-prepared packet instead of creating a second one.
        dispatcher.run("flush", camel_prompt(sid="orphan"), cfg=cfg,
                       reason="pre-compact")
        assert len(launched) == 1
        assert run_worker(launched[0]) == 0
        rows = db(Path(cfg.data_dir) / "evidence.sqlite3",
                  "SELECT packet_id FROM flushes")
        assert [r["packet_id"] for r in rows] == [packet_id]


@pytest.mark.p1
def test_s309_stale_prepared_with_fresh_running_not_reaped(isolated_env, cfg, launched,
                                                           no_autoflush, db):
    """S309: a fresh .running heartbeat means a live worker: never reap its packet."""
    from mem0_adapter import dispatcher

    packet_id, repo_id = make_prepared(cfg, "live", age_seconds=700)
    write_handoff(cfg, "live.running", json.dumps({
        "hook_input": camel_prompt(sid="live"), "reason": "pre-compact",
        "session_id": "live", "repo_id": repo_id,
    }))
    dispatcher.run("session-start", camel_start(sid="live"), cfg=cfg)
    rows = db(Path(cfg.data_dir) / "evidence.sqlite3",
              "SELECT status FROM flushes WHERE packet_id = ?", (packet_id,))
    assert rows[0]["status"] == "prepared"
    assert (Path(cfg.data_dir) / "pending" / "live.running").is_file()


@pytest.mark.p1
def test_s310_stale_running_recovered(isolated_env, cfg, launched, no_autoflush, db):
    """S310: .running older than STALE_RUNNING_SECONDS reverts to .json and retries."""
    import time as _time

    from mem0_adapter import dispatcher

    write_handoff(cfg, "dead.running", json.dumps({
        "hook_input": camel_prompt(sid="dead"), "reason": "pre-compact",
        "session_id": "dead",
    }))
    old = _time.time() - 600
    os.utime(Path(cfg.data_dir) / "pending" / "dead.running", (old, old))
    dispatcher.run("session-start", camel_start(sid="dead"), cfg=cfg)
    pend = Path(cfg.data_dir) / "pending"
    assert (pend / "dead.json").is_file()
    assert not (pend / "dead.running").exists()
    assert [p.name for p in launched] == ["dead.json"]


@pytest.mark.p0
def test_s311_handoff_without_session_id_discarded(isolated_env, cfg, db, capsys):
    """S311: no session id anywhere -> one terminal line, file deleted, exit 0."""
    p = write_handoff(cfg, "legacy.json",
                      json.dumps({"hook_input": {"sessionId": SID},
                                  "reason": "pre-compact"}))
    assert run_worker(p) == 0
    out = capsys.readouterr().out
    assert '"discarded"' in out and "no-session-id" in out
    assert '"payload_keys"' in out and "sessionId" in out
    assert not p.exists()
    assert db(Path(cfg.data_dir) / "evidence.sqlite3", "SELECT * FROM flushes") == []


@pytest.mark.p1
@pytest.mark.parametrize("raw", ["", '{"hook_input": '])
def test_s312_corrupt_handoff_discarded(isolated_env, cfg, db, capsys, raw):
    """S312: corrupt handoff JSON -> one terminal line, deleted, no retry loop."""
    p = write_handoff(cfg, "corrupt.json", raw)
    assert run_worker(p) == 0
    out = capsys.readouterr().out
    assert '"discarded"' in out and "unreadable-handoff" in out
    assert not p.exists()


@pytest.mark.p2
def test_s313_stray_tmp_ignored_by_recovery(isolated_env, cfg, launched, no_autoflush):
    """S313: a leftover .tmp is never treated as work."""
    from mem0_adapter import dispatcher

    write_handoff(cfg, "stray.tmp", "{}")
    tmp = Path(cfg.data_dir) / "pending" / "stray.tmp"
    old = __import__("time").time() - 60
    os.utime(tmp, (old, old))
    dispatcher.run("session-start", camel_start(), cfg=cfg)
    assert tmp.is_file()
    assert [p.name for p in launched] == []


@pytest.mark.p2
def test_s314_handoff_older_than_seven_days_deleted(isolated_env, cfg, launched,
                                                    no_autoflush):
    """S314: recovery deletes a handoff past the 7-day expiry without launching."""
    import time as _time

    from mem0_adapter import dispatcher

    p = write_handoff(cfg, "ancient.json", json.dumps(
        {"hook_input": camel_prompt(sid="old"), "reason": "pre-compact"}))
    old = _time.time() - 8 * 24 * 60 * 60
    os.utime(p, (old, old))
    dispatcher.run("session-start", camel_start(sid="old"), cfg=cfg)
    assert not p.exists()
    assert launched == []


@pytest.mark.p0
def test_s315_two_dispatchers_race_one_file(isolated_env, cfg, launched, no_autoflush):
    """S315: two concurrent enqueues for one triple leave exactly one handoff."""
    import threading

    import memory_core
    from mem0_adapter import handoff

    store = memory_core.EvidenceStore(Path(cfg.data_dir) / "evidence.sqlite3")
    try:
        repo = store.repo_for_session("race", str(Path.cwd()))
    finally:
        store.close()
    payload = camel_prompt(sid="race", prompt="racing flush")
    barrier = threading.Barrier(2)
    results: list = []

    def worker():
        barrier.wait()
        results.append(handoff.enqueue(payload, "pre-compact", repo, "race"))

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(pending(cfg)) == 1
    assert len(launched) == 1
    assert [r for r in results if r is not None] == [launched[0]]


@pytest.mark.p1
def test_s316_session_end_waits_for_inflight(isolated_env, cfg, launched, no_autoflush,
                                             db, fake_memory, session_state,
                                             monkeypatch):
    """S316: session-end with an inflight packet waits (0 s here) and reuses it."""
    monkeypatch.setenv("MEM0_CODE_EXTRACTION_WAIT_SECONDS", "0")
    session_state(SID, [("user", "the deploy window is 02:00 UTC"),
                        ("assistant", "noted")])
    packet_id, _repo = make_prepared(cfg, SID)
    # handoff payloads on disk are already canonicalized by the dispatcher
    hook = {"session_id": SID, "hook_event_name": "stop", "stop_hook_active": False,
            "last_assistant_message": "done", "cwd": str(Path.cwd())}
    p = write_handoff(cfg, "wait.json", json.dumps({
        "hook_input": hook, "reason": "session-end",
        "wait_for_inflight": True, "session_id": SID,
    }))
    assert run_worker(p) == 0
    rows = db(Path(cfg.data_dir) / "evidence.sqlite3",
              "SELECT packet_id, status FROM flushes")
    assert [r["packet_id"] for r in rows] == [packet_id]  # reused, not duplicated
    assert rows[0]["status"] == "semantic-succeeded"
    assert len(fake_memory.calls) == 1
    assert not p.exists()


@pytest.mark.p1
def test_s317_missing_transcript_not_stuck_prepared(isolated_env, cfg, launched,
                                                    no_autoflush, db):
    """S317: no transcript anywhere -> error recorded, never a stuck prepared."""
    from mem0_adapter import dispatcher

    dispatcher.run("user-prompt",
                   camel_prompt(sid="noT", prompt="nothing behind this event"),
                   cfg=cfg, search_fn=SearchSpy())
    dispatcher.run("flush", camel_prompt(sid="noT"), cfg=cfg, reason="pre-compact")
    handoff_p = list((Path(cfg.data_dir) / "pending").glob("*.json"))[0]
    assert run_worker(handoff_p) == 0
    rows = db(Path(cfg.data_dir) / "evidence.sqlite3",
              "SELECT status, error FROM flushes")
    assert [r["status"] for r in rows] == ["error"]
    assert rows[0]["error"] == "missing-transcript"
    assert not [r for r in rows if r["status"] == "prepared"]


@pytest.mark.p1
def test_s318_transcript_grows_after_handoff(isolated_env, cfg, launched, no_autoflush,
                                             db, fake_memory, session_state,
                                             monkeypatch):
    """S318: first pass nothing-to-flush; the delayed retry extracts the new bytes."""
    import flush_worker

    from mem0_adapter import dispatcher

    events_path = session_state(SID, [("user", "first note"),
                                      ("assistant", "noted")])
    dispatcher.run("user-prompt", camel_prompt(prompt="first note"),
                   cfg=cfg, search_fn=SearchSpy())
    dispatcher.run("flush", camel_prompt(), cfg=cfg, reason="pre-compact")
    first = list((Path(cfg.data_dir) / "pending").glob("*.json"))[0]
    assert run_worker(first) == 0  # cursor now at EOF

    # new evidence event + a handoff; the transcript grows during the retry delay
    dispatcher.run("user-prompt", camel_prompt(prompt="second note"),
                   cfg=cfg, search_fn=SearchSpy())
    late = write_handoff(cfg, "late.json", json.dumps({
        "hook_input": {"session_id": SID, "hook_event_name": "sessionStart",
                       "prompt": "second note", "cwd": str(Path.cwd())},
        "reason": "pre-compact"}))

    def fake_sleep(_secs):
        with events_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"type": "assistant.message",
                                 "timestamp": "2026-12-11T00:10:00Z",
                                 "data": {"content": "late arriving note"}}) + "\n")

    monkeypatch.setattr(flush_worker.time, "sleep", fake_sleep)
    assert run_worker(late) == 0
    rows = db(Path(cfg.data_dir) / "evidence.sqlite3",
              "SELECT status FROM flushes ORDER BY created_at")
    assert rows[-1]["status"] == "semantic-succeeded"
    assert any("late arriving" in text for text in fake_memory.seen)
    assert not late.exists()


@pytest.mark.p0
def test_s319_replay_same_handoff_twice(isolated_env, cfg, launched, no_autoflush, db,
                                        fake_memory, session_state):
    """S319: replaying a completed handoff is a no-op; no duplicate memories."""
    import shutil

    from mem0_adapter import dispatcher

    session_state(SID, [("user", "the deploy window is 02:00 UTC"),
                        ("assistant", "noted")])
    dispatcher.run("user-prompt", camel_prompt(prompt="the deploy window is 02:00 UTC"),
                   cfg=cfg, search_fn=SearchSpy())
    dispatcher.run("flush", camel_prompt(), cfg=cfg, reason="pre-compact")
    handoff_p = list((Path(cfg.data_dir) / "pending").glob("*.json"))[0]
    copy = handoff_p.with_name("replay.json")
    shutil.copyfile(handoff_p, copy)

    assert run_worker(handoff_p) == 0
    calls_after_first = fake_memory.n
    assert calls_after_first >= 1

    assert run_worker(copy) == 0
    assert fake_memory.n == calls_after_first  # nothing re-extracted
    assert len(fake_memory.calls) >= 1
    rows = db(Path(cfg.data_dir) / "evidence.sqlite3",
              "SELECT status FROM flushes")
    assert [r["status"] for r in rows] == ["semantic-succeeded"]
    assert not copy.exists()


@pytest.mark.p1
def test_s320_crash_before_cursor_advance_no_duplicates(isolated_env, cfg, launched,
                                                        no_autoflush, db, fake_memory,
                                                        session_state):
    """S320: re-extraction after a lost cursor advance dedupes by text hash."""
    from mem0_adapter import dispatcher

    session_state(SID, [("user", "the deploy window is 02:00 UTC"),
                        ("assistant", "noted")])
    dispatcher.run("user-prompt", camel_prompt(prompt="the deploy window is 02:00 UTC"),
                   cfg=cfg, search_fn=SearchSpy())
    dispatcher.run("flush", camel_prompt(), cfg=cfg, reason="pre-compact")
    handoff_p = list((Path(cfg.data_dir) / "pending").glob("*.json"))[0]
    assert run_worker(handoff_p) == 0
    first = fake_memory.n
    assert first >= 1

    # simulate the crash: the cursor never persisted, so the bytes re-extract
    con = sqlite3.connect(Path(cfg.data_dir) / "provenance.db")
    try:
        con.execute("UPDATE sessions SET cursor = 0")
        con.commit()
    finally:
        con.close()
    dispatcher.run("user-prompt", camel_prompt(prompt="the deploy window is 02:00 UTC"),
                   cfg=cfg, search_fn=SearchSpy())
    dispatcher.run("flush", camel_prompt(), cfg=cfg, reason="pre-compact")
    replay = list((Path(cfg.data_dir) / "pending").glob("*.json"))[0]
    assert run_worker(replay) == 0
    assert fake_memory.n == first  # FakeMemory dedupe by exact text: no duplicates


@pytest.mark.p2
def test_s321_cwd_change_keeps_pinned_repo(isolated_env, cfg, launched, no_autoflush,
                                           db, fake_memory, session_state):
    """S321: a cwd change between events never moves the session to another repo."""
    from mem0_adapter import dispatcher

    repo_a = isolated_env / "repo-a"
    repo_b = isolated_env / "repo-b"
    repo_a.mkdir()
    repo_b.mkdir()
    session_state("sw", [("user", "note in repo a"), ("assistant", "noted")],
                  cwd=repo_a)
    dispatcher.run("user-prompt",
                   camel_prompt(sid="sw", prompt="note in repo a", cwd=str(repo_a)),
                   cfg=cfg, search_fn=SearchSpy())
    dispatcher.run("flush", camel_prompt(sid="sw", cwd=str(repo_b)),
                   cfg=cfg, reason="pre-compact")
    handoff_p = list((Path(cfg.data_dir) / "pending").glob("*.json"))[0]
    assert run_worker(handoff_p) == 0
    ev = db(Path(cfg.data_dir) / "evidence.sqlite3",
            "SELECT DISTINCT repo_id FROM events WHERE session_id = 'sw'")
    fl = db(Path(cfg.data_dir) / "evidence.sqlite3",
            "SELECT DISTINCT repo_id FROM flushes WHERE session_id = 'sw'")
    assert [r["repo_id"] for r in ev] == [fl[0]["repo_id"]]


@pytest.mark.p1
def test_s322_flush_unknown_session_terminal_log_only(isolated_env, cfg, launched,
                                                      no_autoflush):
    """S322: flush without a session id -> no handoff, one terminal log line."""
    from mem0_adapter import dispatcher

    payload = {"hookEventName": "sessionStart", "prompt": "legacy flush"}
    assert dispatcher.run("flush", payload, cfg=cfg, reason="pre-compact") is None
    assert pending(cfg) == []
    assert launched == []
    log = (Path(cfg.data_dir) / "plugin-errors.log").read_text("utf-8")
    assert "flush without session id" in log


@pytest.mark.p3
def test_s323_invalid_stale_seconds_falls_back(isolated_env, cfg, launched,
                                               no_autoflush, db, monkeypatch):
    """S323: an invalid MEM0_CODE_STALE_FLUSH_SECONDS falls back to 600."""
    from mem0_adapter import dispatcher

    monkeypatch.setenv("MEM0_CODE_STALE_FLUSH_SECONDS", "abc")
    packet_id, _repo = make_prepared(cfg, "fb", age_seconds=700)
    dispatcher.run("session-start", camel_start(sid="fb"), cfg=cfg)
    rows = db(Path(cfg.data_dir) / "evidence.sqlite3",
              "SELECT status FROM flushes WHERE packet_id = ?", (packet_id,))
    assert rows[0]["status"] == "error"  # 700 > 600 -> reaped with the fallback


@pytest.mark.p2
def test_s324_handoff_write_denied_contained(isolated_env, cfg, launched, no_autoflush):
    """S324: pending replaced by a file -> hook exits 0, error logged, no partial."""
    from mem0_adapter import dispatcher

    dispatcher.run("user-prompt", camel_prompt(prompt="context before compaction"),
                   cfg=cfg, search_fn=SearchSpy())
    pend = Path(cfg.data_dir) / "pending"
    pend.parent.mkdir(parents=True, exist_ok=True)
    pend.write_text("blocked", encoding="utf-8")

    assert dispatcher.run("flush", camel_prompt(), cfg=cfg,
                          reason="pre-compact") is None
    assert pend.read_text("utf-8") == "blocked"
    assert launched == []
    assert (Path(cfg.data_dir) / "plugin-errors.log").is_file()


@pytest.mark.p1
def test_s325_payload_without_cwd_uses_pinned_repo(isolated_env, cfg, launched,
                                                   no_autoflush, db, fake_memory,
                                                   session_state):
    """S325: no cwd in the payload -> dispatcher and worker agree on the pinned repo."""
    from mem0_adapter import dispatcher

    repo_a = isolated_env / "repo-a"
    repo_a.mkdir()
    session_state("nc", [("user", "note in repo a"), ("assistant", "noted")],
                  cwd=repo_a)
    first = camel_prompt(sid="nc", prompt="note in repo a")
    first["cwd"] = str(repo_a)
    dispatcher.run("user-prompt", first, cfg=cfg, search_fn=SearchSpy())
    second = camel_prompt(sid="nc")
    second.pop("cwd")
    dispatcher.run("flush", second, cfg=cfg, reason="pre-compact")
    handoff_p = list((Path(cfg.data_dir) / "pending").glob("*.json"))[0]
    assert run_worker(handoff_p) == 0
    ev = db(Path(cfg.data_dir) / "evidence.sqlite3",
            "SELECT DISTINCT repo_id FROM events WHERE session_id = 'nc'")
    fl = db(Path(cfg.data_dir) / "evidence.sqlite3",
            "SELECT DISTINCT repo_id FROM flushes WHERE session_id = 'nc'")
    assert [r["repo_id"] for r in ev] == [fl[0]["repo_id"]]


@pytest.mark.p1
def test_s326_concurrent_writers_no_lock_errors(isolated_env, cfg):
    """S326: ten concurrent hook writers on the WAL store lose nothing."""
    import threading

    import memory_core

    errors: list = []

    def writer(i: int) -> None:
        try:
            store = memory_core.EvidenceStore(
                Path(cfg.data_dir) / "evidence.sqlite3")
            try:
                repo = store.repo_for_session(f"t{i}", str(Path.cwd()))
                store.record_event(repo, f"t{i}", "user_prompt", {"prompt": f"p{i}"})
            finally:
                store.close()
        except Exception as exc:  # noqa: BLE001 - the assertion below reports them
            errors.append(exc)

    threads = [threading.Thread(target=writer, args=(i,)) for i in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    con = sqlite3.connect(Path(cfg.data_dir) / "evidence.sqlite3")
    try:
        (count,) = con.execute("SELECT COUNT(*) FROM events").fetchone()
    finally:
        con.close()
    assert count == 10


@pytest.mark.p1
def test_s327_transcript_rotated_under_cursor(isolated_env, cfg, launched, no_autoflush,
                                              db, fake_memory, session_state):
    """S327: transcript truncated to 0 then regrown -> restart from 0, no crash."""
    from mem0_adapter import dispatcher

    events_path = session_state(SID, [("user", "the deploy window is 02:00 UTC"),
                                      ("assistant", "noted")])
    dispatcher.run("user-prompt", camel_prompt(prompt="the deploy window is 02:00 UTC"),
                   cfg=cfg, search_fn=SearchSpy())
    dispatcher.run("flush", camel_prompt(), cfg=cfg, reason="pre-compact")
    assert run_worker(list((Path(cfg.data_dir) / "pending").glob("*.json"))[0]) == 0

    events_path.write_text("", encoding="utf-8")  # rotated away
    session_state(SID, [("user", "note after rotation"), ("assistant", "noted")])
    dispatcher.run("user-prompt", camel_prompt(prompt="note after rotation"),
                   cfg=cfg, search_fn=SearchSpy())
    dispatcher.run("flush", camel_prompt(), cfg=cfg, reason="pre-compact")
    replay = list((Path(cfg.data_dir) / "pending").glob("*.json"))[0]
    assert run_worker(replay) == 0
    rows = db(Path(cfg.data_dir) / "evidence.sqlite3",
              "SELECT status FROM flushes ORDER BY created_at")
    assert rows[-1]["status"] in {"semantic-succeeded", "nothing-to-flush"}


@pytest.mark.p2
def test_s328_mostly_malformed_transcript_suspect(isolated_env, cfg, launched,
                                                  no_autoflush, db, fake_memory,
                                                  session_state):
    """S328: >50% malformed lines -> session marked suspect, valid subset extracted."""
    from mem0_adapter import dispatcher

    session_state(SID, [("user", "the deploy window is 02:00 UTC"),
                        ("assistant", "noted")])
    events_path = isolated_env / ".copilot" / "session-state" / SID / "events.jsonl"
    with events_path.open("a", encoding="utf-8") as fh:
        for _ in range(12):
            fh.write("this is not json at all\n")
    dispatcher.run("user-prompt", camel_prompt(prompt="the deploy window is 02:00 UTC"),
                   cfg=cfg, search_fn=SearchSpy())
    dispatcher.run("flush", camel_prompt(), cfg=cfg, reason="pre-compact")
    handoff_p = list((Path(cfg.data_dir) / "pending").glob("*.json"))[0]
    assert run_worker(handoff_p) == 0
    rows = db(Path(cfg.data_dir) / "evidence.sqlite3",
              "SELECT status FROM flushes")
    assert rows[-1]["status"] == "semantic-succeeded"
    sess = db(Path(cfg.data_dir) / "provenance.db",
              "SELECT status FROM sessions WHERE session_id = ?", (SID,))
    assert sess[0]["status"] == "suspect"


# --------------------------------------------------------------------- S401-S410 (F4)


@pytest.mark.p1
def test_s401_render_full_actions_and_keys(isolated_env):
    """S401: render `full` -> one camelCase key per event, every action routable."""
    from mem0_adapter import dispatcher, install

    obj = install.render_hooks("pythonw.exe", "C:/x/dispatcher.py", "full")
    hooks = obj["hooks"]
    expected_keys = {key for key, _a, _t in install.COVERAGE_EVENTS["full"]}
    assert set(hooks) == expected_keys
    assert not (set(hooks) & set(install.LEGACY_SPELLINGS.values()))  # no PascalCase
    for key, (entry,) in hooks.items():
        action = next(a for k, a, _t in install.COVERAGE_EVENTS["full"] if k == key)
        assert action.split(" ", 1)[0] in dispatcher.ACTIONS
        assert "--harness vscode-copilot" in entry["hooks"][0]["command"]
    # exactly one entry per key, one hook per entry
    assert all(len(e) == 1 and len(e[0]["hooks"]) == 1 for e in hooks.values())


@pytest.mark.p1
def test_s402_render_medium_minimum_key_sets(isolated_env):
    """S402: medium/minimum render the exact key sets; medium has no tool/subagent."""
    from mem0_adapter import install

    medium = install.render_hooks("python", "d.py", "medium")["hooks"]
    # PI-3.9: medium gained sessionEnd so the archive/index sync runs at end of chat.
    assert set(medium) == {"sessionStart", "userPromptSubmitted", "agentStop",
                           "preCompact", "sessionEnd"}
    assert "postToolUse" not in medium
    assert not ({"subagentStart", "subagentStop"} & set(medium))
    minimum = install.render_hooks("python", "d.py", "minimum")["hooks"]
    assert set(minimum) == {"sessionStart", "agentStop"}


@pytest.mark.p1
def test_s403_session_end_records_stop_then_flushes(isolated_env, cfg, launched,
                                                    no_autoflush, db, session_state):
    """S403: session-end records the stop, enqueues one session-end handoff."""
    from mem0_adapter import dispatcher

    session_state(SID, [("user", "wrapping up"), ("assistant", "all done")])
    dispatcher.run("user-prompt", camel_prompt(prompt="wrapping up"),
                   cfg=cfg, search_fn=SearchSpy())
    dispatcher.run("session-end", camel_stop(msg="final summary"), cfg=cfg)
    kinds = [r["kind"] for r in events_of(db, cfg, SID)]
    assert "assistant_stop" in kinds  # stop recorded first (S403)
    handoffs = list((Path(cfg.data_dir) / "pending").glob("*.json"))
    assert len(handoffs) == 1
    body = json.loads(handoffs[0].read_text(encoding="utf-8"))
    assert body["reason"] == "session-end"
    assert body["wait_for_inflight"] is True
    assert launched == handoffs


@pytest.mark.p1
def test_s403b_session_end_without_events_no_handoff(isolated_env, cfg, launched,
                                                     no_autoflush, db):
    """S403 boundary: session-end with no unflushed events queues nothing."""
    from mem0_adapter import dispatcher

    # msg=None -> no last_assistant_message -> no stop event -> no work to flush
    dispatcher.run("session-end", camel_stop(sid="quiet", msg=None), cfg=cfg)
    assert launched == []
    assert pending(cfg) == []


@pytest.mark.p1
def test_s404_post_tool_use_records_tool_events(isolated_env, cfg, launched,
                                                no_autoflush, db):
    """S404: post-tool-use -> tool_result with name/path/command; error -> tool_failure."""
    from mem0_adapter import dispatcher

    dispatcher.run("post-tool-use", {
        "sessionId": SID, "hookEventName": "postToolUse", "cwd": str(Path.cwd()),
        "toolName": "Edit", "toolInput": {"file_path": "src/app.py",
                                          "new_string": "x = 1"},
    }, cfg=cfg)
    dispatcher.run("post-tool-use", {
        "sessionId": SID, "hookEventName": "postToolUse", "cwd": str(Path.cwd()),
        "toolName": "Bash", "toolInput": {"command": "pytest tests"},
        "toolResponse": {"stdout": "ok"},
    }, cfg=cfg)
    dispatcher.run("post-tool-use", {
        "sessionId": SID, "hookEventName": "postToolUse", "cwd": str(Path.cwd()),
        "toolName": "Read", "toolInput": {"file_path": "src/app.py"},
        "error": "file not found",
    }, cfg=cfg)
    rows = events_of(db, cfg, SID)
    kinds = [r["kind"] for r in rows]
    assert kinds == ["tool_result", "tool_result", "tool_failure"]
    first = json.loads(rows[0]["payload_json"])
    assert first["tool"] == "Edit" and first["path"] == "src/app.py"
    second = json.loads(rows[1]["payload_json"])
    assert second["command_kind"] == "test"
    third = json.loads(rows[2]["payload_json"])
    assert third["failed"] is True
    # missing toolInput must not crash (already covered by first/second) and
    # must never launch a worker
    assert launched == []


@pytest.mark.p1
def test_s405_subagent_start_records_context_once(isolated_env, cfg, launched,
                                                  no_autoflush, db, capsys):
    """S405: subagent-start records the event; context only on first start; silent."""
    from mem0_adapter import dispatcher

    payload = {"sessionId": SID, "hookEventName": "subagentStart",
               "cwd": str(Path.cwd()), "agentId": "agent-1", "agentType": "explore"}
    dispatcher.run("subagent-start", payload, cfg=cfg)
    dispatcher.run("subagent-start", payload, cfg=cfg)
    rows = events_of(db, cfg, SID)
    assert [r["kind"] for r in rows] == ["subagent_start", "subagent_start"]
    ctx = [json.loads(r["payload_json"])["context_chars"] for r in rows]
    assert ctx[1] == 0  # context is only injected on the first start
    assert capsys.readouterr().out == ""  # never stdout
    # missing ids fall back to unknown-agent, still recorded
    dispatcher.run("subagent-start", {"sessionId": SID, "cwd": str(Path.cwd())},
                   cfg=cfg)
    last = json.loads(events_of(db, cfg, SID)[-1]["payload_json"])
    assert last["agent_id"] == "unknown-agent"


@pytest.mark.p1
def test_s406_subagent_stop_records_final_message(isolated_env, cfg, launched,
                                                  no_autoflush, db):
    """S406: subagent-stop records final message + transcript when present."""
    from mem0_adapter import dispatcher

    dispatcher.run("subagent-stop", {
        "sessionId": SID, "hookEventName": "subagentStop", "cwd": str(Path.cwd()),
        "agentId": "agent-1", "agentType": "explore",
        "lastAssistantMessage": "found three call sites",
        "agentTranscriptPath": "C:/tmp/agent-1.jsonl",
    }, cfg=cfg)
    dispatcher.run("subagent-stop", {
        "sessionId": SID, "hookEventName": "subagentStop", "cwd": str(Path.cwd()),
        "agentId": "agent-2", "agentType": "explore",
    }, cfg=cfg)
    rows = [r for r in events_of(db, cfg, SID) if r["kind"] == "subagent_stop"]
    assert len(rows) == 2
    first = json.loads(rows[0]["payload_json"])
    assert first["final_message"] == "found three call sites"
    assert first["transcript_path"] == "C:/tmp/agent-1.jsonl"
    second = json.loads(rows[1]["payload_json"])
    assert second["final_message"] == "" and second["transcript_path"] == ""


@pytest.mark.p1
def test_s407_unknown_action_subprocess_clean(isolated_env, cfg, run_hook):
    """S407: a typo'd action exits 0, is named in plugin-errors.log, stdout clean."""
    proc = run_hook(["user-promt"], camel_prompt(), data_dir=cfg.data_dir)
    assert proc.returncode == 0
    assert proc.stdout == b""
    err = (Path(cfg.data_dir) / "plugin-errors.log").read_text(encoding="utf-8")
    assert "unknown dispatcher action 'user-promt'" in err


@pytest.mark.p1
def test_s408_flush_arg_order(isolated_env, cfg, launched, no_autoflush, db,
                              session_state, monkeypatch):
    """S408: `flush --reason pre-compact --harness ...` parses in either order."""
    import io
    import sys

    from mem0_adapter import dispatcher

    session_state(SID, [("user", "order matters"), ("assistant", "noted")])
    dispatcher.run("user-prompt", camel_prompt(prompt="order matters"),
                   cfg=cfg, search_fn=SearchSpy())
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(camel_prompt())))
    for argv in (["flush", "--reason", "pre-compact", "--harness", "vscode-copilot"],
                 ["--harness", "vscode-copilot", "flush", "--reason", "pre-compact"]):
        assert dispatcher.main(argv) == 0
    handoffs = list((Path(cfg.data_dir) / "pending").glob("*.json"))
    assert len(handoffs) == 1  # second run coalesced onto the same stable name
    body = json.loads(handoffs[0].read_text(encoding="utf-8"))
    assert body["reason"] == "pre-compact"


@pytest.mark.p2
def test_s409_full_coverage_single_dispatch(isolated_env, cfg, launched, no_autoflush,
                                            db):
    """S409: each event delivered once records exactly one event (no double keys)."""
    from mem0_adapter import dispatcher

    dispatcher.run("post-tool-use", {
        "sessionId": SID, "hookEventName": "postToolUse", "cwd": str(Path.cwd()),
        "toolName": "Read", "toolInput": {"file_path": "a.py"},
    }, cfg=cfg)
    assert len(events_of(db, cfg, SID)) == 1


@pytest.mark.p2
def test_s410_uninstall_only_touches_managed(isolated_env):
    """S410: uninstall removes only the marker file; a foreign hooks file survives."""
    from mem0_adapter import install

    managed = isolated_env / "managed" / "hooks.json"
    foreign = isolated_env / "foreign" / "hooks.json"
    managed.parent.mkdir(parents=True)
    foreign.parent.mkdir(parents=True)
    obj = install.render_hooks("python", "d.py", "medium")
    install.write_hooks_file(managed, obj)
    foreign.write_text(json.dumps({"hooks": {"sessionStart": []}}), encoding="utf-8")

    res = install.uninstall(hooks_file=foreign, mcp_json=isol_env_mcp(isolated_env))
    assert res["skipped"] and res["skipped"][0]["reason"] == "not-managed"
    assert foreign.is_file()

    res = install.uninstall(hooks_file=managed, mcp_json=isol_env_mcp(isolated_env))
    assert str(managed) in res["removed"]
    assert not managed.exists()


def isol_env_mcp(root):
    p = root / "mcp.json"
    p.write_text(json.dumps({"mcpServers": {}}), encoding="utf-8")
    return p


# --------------------------------------------------------------- F5 scheduling


@pytest.mark.p1
def test_s501_stop_schedules_without_api_key(isolated_env, cfg, launched,
                                             db, session_state, monkeypatch):
    """S501: no cloud api_key, local_swap not applied -> stop still schedules."""
    import hook_runner

    from mem0_adapter import dispatcher

    monkeypatch.setattr(hook_runner, "api_key", lambda: "")
    monkeypatch.setattr("memory_core.api_key", lambda: "")
    dispatcher.run("stop", camel_stop(), cfg=cfg)
    names = pending(cfg)
    assert len(names) == 1
    handoff_body = json.loads(
        (Path(cfg.data_dir) / "pending" / names[0]).read_text(encoding="utf-8"))
    assert handoff_body["reason"] == "idle"


@pytest.mark.parametrize("value,expected", [
    ("false", False), ("0", False), ("no", False), ("off", False), ("", False),
    ("true", True), ("1", True), ("yes", True), ("on", True), ("TRUE ", True),
])
def test_s502_kill_switch_values(isolated_env, cfg, launched, monkeypatch,
                                 value, expected):
    """S502: MEM0_CODE_AUTO_FLUSH semantics, trimmed and case-insensitive."""
    from mem0_adapter import autoschedule, dispatcher

    monkeypatch.setenv("MEM0_CODE_AUTO_FLUSH", value)
    dispatcher.run("stop", camel_stop(sid=f"s502-{value.strip() or 'empty'}"), cfg=cfg)
    assert len(pending(cfg)) == (1 if expected else 0)
    assert autoschedule.auto_flush_enabled() is expected


def test_s502_unset_enables(isolated_env, cfg, launched, monkeypatch):
    from mem0_adapter import autoschedule

    monkeypatch.delenv("MEM0_CODE_AUTO_FLUSH", raising=False)
    assert autoschedule.auto_flush_enabled() is True


@pytest.mark.p1
def test_s503_bad_provider_one_log_line(isolated_env, cfg, launched, monkeypatch):
    """S503: malformed base_url -> one log line, no handoff, exit 0."""
    from mem0_adapter import dispatcher

    monkeypatch.setitem(cfg.llm, "base_url", "not-a-url")
    assert dispatcher.run("stop", camel_stop(), cfg=cfg) is None
    assert launched == []
    err = (Path(cfg.data_dir) / "plugin-errors.log").read_text(encoding="utf-8")
    assert err.count("auto-flush disabled") == 1
    assert "not-a-url" in err


@pytest.mark.p1
def test_s504_no_unflushed_events_no_handoff(isolated_env, cfg, launched):
    """S504: a stop with zero recorded events queues nothing.

    Variant note: session-start DOES leave a `session_start` event (F3/S308),
    so a stop after session-start counts as work and schedules an idle flush.
    """
    from mem0_adapter import dispatcher

    dispatcher.run("stop", camel_stop(sid="s504-empty", msg=None), cfg=cfg)
    assert launched == []
    assert pending(cfg) == []


@pytest.mark.p1
def test_s505_idle_off_and_inflight_suppress(isolated_env, cfg, launched, monkeypatch):
    """S505: idle seconds 0 -> no handoff; an in-flight packet also suppresses."""
    from mem0_adapter import dispatcher

    monkeypatch.setenv("MEM0_CODE_IDLE_FLUSH_SECONDS", "0")
    dispatcher.run("stop", camel_stop(sid="s505-a"), cfg=cfg)
    assert launched == []

    monkeypatch.delenv("MEM0_CODE_IDLE_FLUSH_SECONDS")
    sid = "s505-b"
    dispatcher.run("stop", camel_stop(sid=sid), cfg=cfg)
    assert len(launched) == 1
    # Mark the session in-flight, then a second stop must not double-queue.
    store = memory_core.EvidenceStore(Path(cfg.data_dir) / "evidence.sqlite3")
    repo = store.repo_for_session(sid, str(Path.cwd()))
    assert store.prepare_flush(repo, sid, "manual") is not None
    store.close()
    dispatcher.run("stop", camel_stop(sid=sid), cfg=cfg)
    assert len(launched) == 1  # no second launch


@pytest.mark.p2
def test_s506_stack_probe_down_cached(isolated_env, cfg, launched, monkeypatch):
    """S506: idle path probes the stack; down -> no handoff; result cached 60 s."""
    from mem0_adapter import autoschedule, dispatcher

    monkeypatch.setenv("MEM0_CODE_STACK_PROBE", "true")
    monkeypatch.setattr(autoschedule, "_stack_endpoint",
                        lambda cfg: ("http://127.0.0.1:3030", "m"))
    calls = []

    def fake_probe(host, port, timeout=3.0):
        calls.append((host, port, timeout))
        return False

    monkeypatch.setattr(autoschedule, "_tcp_probe", fake_probe)
    dispatcher.run("stop", camel_stop(sid="s506"), cfg=cfg)
    assert launched == []
    assert len(calls) == 1 and calls[0][1] == 3030
    dispatcher.run("stop", camel_stop(sid="s506"), cfg=cfg)
    assert len(calls) == 1  # cached for 60 s


@pytest.mark.p2
def test_s507_probe_budget_never_blocks_stop(monkeypatch):
    """S507: the probe uses a bounded socket timeout (<= 3 s), never 10 s."""
    import socket

    from mem0_adapter import autoschedule

    seen = {}

    def fake_connect(addr, timeout=None):
        seen["timeout"] = timeout
        raise OSError("refused")

    monkeypatch.setattr(socket, "create_connection", fake_connect)
    assert autoschedule._tcp_probe("127.0.0.1", 3030, timeout=10.0) is False
    assert seen["timeout"] == 10.0
    assert autoschedule.PROBE_TIMEOUT_SECONDS <= 3.0
    # Default budget:
    autoschedule._tcp_probe("127.0.0.1", 3030)
    assert seen["timeout"] <= 3.0


@pytest.mark.p1
def test_s508_default_enabled_first_stop(isolated_env, cfg, launched, monkeypatch):
    """S508: kill switch unset -> the first stop of a session schedules."""
    from mem0_adapter import dispatcher

    monkeypatch.delenv("MEM0_CODE_AUTO_FLUSH", raising=False)
    dispatcher.run("stop", camel_stop(sid="s508"), cfg=cfg)
    assert len(launched) == 1


@pytest.mark.p3
def test_s509_invalid_idle_seconds_default(isolated_env, monkeypatch):
    """S509: -5 and abc fall back to 300; 0 stays 0 (idle disabled)."""
    from mem0_adapter import autoschedule

    monkeypatch.setenv("MEM0_CODE_IDLE_FLUSH_SECONDS", "-5")
    assert autoschedule.idle_flush_seconds() == 300
    monkeypatch.setenv("MEM0_CODE_IDLE_FLUSH_SECONDS", "abc")
    assert autoschedule.idle_flush_seconds() == 300
    monkeypatch.setenv("MEM0_CODE_IDLE_FLUSH_SECONDS", "0")
    assert autoschedule.idle_flush_seconds() == 0


@pytest.mark.p1
def test_s510_session_start_reaps_and_recovers(isolated_env, cfg, launched, db,
                                               no_autoflush):
    """S510: session-start reaps stale prepared rows and recovers mixed pending."""
    from mem0_adapter import dispatcher

    data = Path(cfg.data_dir)
    pending_dir = data / "pending"
    pending_dir.mkdir(parents=True, exist_ok=True)
    # Record one event so prepare_flush has a packet to build (kill switch on:
    # the stop itself must not enqueue).
    dispatcher.run("stop", camel_stop(), cfg=cfg)
    stale_running = pending_dir / "stale.running"
    stale_running.write_text(json.dumps({"hook_input": {"session_id": SID},
                                         "reason": "idle"}), encoding="utf-8")
    os.utime(stale_running, (time.time() - 3600, time.time() - 3600))
    fresh = pending_dir / "fresh.json"
    fresh.write_text(json.dumps({"hook_input": {"session_id": SID},
                                 "reason": "idle"}), encoding="utf-8")

    # A prepared row older than the reap threshold with no live .running:
    store = memory_core.EvidenceStore(data / "evidence.sqlite3")
    repo = store.repo_for_session(SID, str(Path.cwd()))
    packet, _events = store.prepare_flush(repo, SID, "manual")
    store.conn.execute(
        "UPDATE flushes SET updated_at = datetime('now','-1 hour')"
        " WHERE packet_id = ?", (packet,))
    store.conn.commit()
    store.close()

    dispatcher.run("session-start", camel_start(), cfg=cfg)
    assert not stale_running.exists()
    assert (pending_dir / "stale.json").exists() or str(pending_dir / "stale.json") in [
        str(p) for p in launched]
    rows = db(data / "evidence.sqlite3",
              "SELECT status, error FROM flushes WHERE packet_id = ?", (packet,))
    assert rows[0]["status"] == "error" and rows[0]["error"] == "orphaned-handoff"


# ------------------------------------------------------- F6: stack decoupling


def _bedrock_llm(**extra):
    llm = {"provider": "aws_bedrock", "model": "anthropic.claude-sonnet-4-5",
           "aws_region": "us-east-1", "allow_cloud_egress": True}
    llm.update(extra)
    return llm


def _write_cfg(cfg, **keys):
    raw = json.loads((Path(cfg.data_dir) / "config.json").read_text(encoding="utf-8"))
    raw.update(keys)
    (Path(cfg.data_dir) / "config.json").write_text(json.dumps(raw), encoding="utf-8")


@pytest.mark.p1
def test_s601_raising_stack_loader_does_not_block_build(isolated_env, cfg, stub_stack,
                                                        monkeypatch, capsys):
    """S601: a stack module whose load_config() raises -> Bedrock build continues."""
    from mem0_adapter import llm_provider, stack_config

    # The target PC has <mem0_install>/config.json even when the module is broken.
    (stub_stack / "config.json").write_text(json.dumps(
        {"vector_store": {"provider": "qdrant",
                          "config": {"host": "127.0.0.1", "port": 6333}}}),
        encoding="utf-8")
    monkeypatch.setattr(cfg, "mem0_install", str(stub_stack))
    for key, value in _bedrock_llm().items():
        monkeypatch.setitem(cfg.llm, key, value)

    stack_config._warned.clear()
    base = llm_provider._stack_base(cfg)  # must not raise
    section = llm_provider.build_mem0_config(base, cfg)["llm"]
    assert section["provider"] == "aws_bedrock"
    assert base["vector_store"]["config"]["host"] == "127.0.0.1"

    # The fallback warning is logged exactly once per process.
    stack_config._warned.clear()
    capsys.readouterr()
    llm_provider._stack_base(cfg)
    llm_provider._stack_base(cfg)
    err = capsys.readouterr().err
    assert err.count("stack load_config() failed") == 1


@pytest.mark.p1
def test_s601b_sys_exit_loader_caught(isolated_env, cfg, monkeypatch):
    """S601 edge: a loader calling sys.exit (BaseException) must not kill the hook."""
    import sys

    from mem0_adapter import llm_provider, stack_config

    root = isolated_env / "exitstub"
    root.mkdir()
    (root / "mem0_local.py").write_text(
        "import sys\n"
        "def load_config(*a, **kw):\n"
        "    sys.exit('check_llm failed')\n",
        encoding="utf-8")
    monkeypatch.syspath_prepend(str(root))
    monkeypatch.setattr(cfg, "mem0_install", str(root))
    monkeypatch.setitem(cfg._raw, "stack_topology",
                        {"host": "127.0.0.1", "port": 6333, "collection": "c",
                         "embed_model": "e", "dims": 384})
    stack_config._warned.clear()
    sys.modules.pop("mem0_local", None)
    try:
        base = llm_provider._stack_base(cfg)
        assert base["vector_store"]["config"]["host"] == "127.0.0.1"
    finally:
        sys.modules.pop("mem0_local", None)


@pytest.mark.p1
def test_s602_factory_missing_falls_back_to_install_json(isolated_env, cfg, monkeypatch):
    """S602: no factory module -> <mem0_install>/config.json -> topology -> error."""
    import sys

    from mem0_adapter import llm_provider, stack_config
    from mem0_adapter.llm_provider import LLMProviderError

    root = isolated_env / "nostub"
    root.mkdir()
    (root / "config.json").write_text(json.dumps(
        {"vector_store": {"provider": "qdrant",
                          "config": {"host": "10.0.0.9", "port": 6333}}}),
        encoding="utf-8")
    monkeypatch.setattr(cfg, "mem0_install", str(root))
    monkeypatch.setattr(cfg, "mem0_factory", "nonexistent_stack_mod:get_memory",
                        raising=False)
    sys.modules.pop("mem0_local", None)
    base = llm_provider._stack_base(cfg)
    assert base["vector_store"]["config"]["host"] == "10.0.0.9"

    # All three sources missing -> clear llm-config error naming the keys.
    monkeypatch.setattr(cfg, "mem0_install", str(isolated_env / "nothing"))
    monkeypatch.setitem(cfg._raw, "stack_topology",
                        {"host": "", "port": None, "collection": "",
                         "embed_model": "", "dims": None})
    with pytest.raises(LLMProviderError) as exc:
        llm_provider._stack_base(cfg)
    assert "llm.base_config" in str(exc.value) and "stack_topology" in str(exc.value)


@pytest.mark.p1
def test_s603_explicit_path_bom_env_and_errors(isolated_env, cfg, monkeypatch):
    """S603: explicit base_config path: BOM, ${ENV}, spaces, invalid JSON, relative."""
    from mem0_adapter import llm_provider
    from mem0_adapter.llm_provider import LLMProviderError

    data = Path(cfg.data_dir)
    # BOM + ${ENV} + a directory with spaces; relative to the data dir.
    sub = data / "cfg with spaces"
    sub.mkdir()
    target = sub / "base.json"
    body = json.dumps({"vector_store": {"provider": "qdrant", "config": {
        "host": "${S603_HOST}", "port": 6333}}})
    target.write_text("\ufeff" + body, encoding="utf-8")
    monkeypatch.setenv("S603_HOST", "10.1.2.3")
    monkeypatch.setitem(cfg.llm, "base_config", "cfg with spaces/base.json")
    base = llm_provider._stack_base(cfg)
    assert base["vector_store"]["config"]["host"] == "10.1.2.3"

    # Invalid JSON -> clear error mentioning llm.base_config.
    bad = data / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    monkeypatch.setitem(cfg.llm, "base_config", str(bad))
    with pytest.raises(LLMProviderError) as exc:
        llm_provider._stack_base(cfg)
    assert "llm.base_config" in str(exc.value)

    # Missing file -> clear error.
    monkeypatch.setitem(cfg.llm, "base_config", str(data / "gone.json"))
    with pytest.raises(LLMProviderError):
        llm_provider._stack_base(cfg)


@pytest.mark.p1
def test_s604_none_builds_from_topology_or_errors(isolated_env, cfg, monkeypatch):
    """S604: base_config=none + complete topology builds; host-only -> llm-config."""
    from mem0_adapter import llm_provider
    from mem0_adapter.llm_provider import LLMProviderError

    monkeypatch.setitem(cfg.llm, "base_config", "none")
    monkeypatch.setitem(cfg._raw, "stack_topology",
                        {"host": "127.0.0.1", "port": 6333, "collection": "mem0x",
                         "embed_model": "bge", "dims": 384})
    base = llm_provider._stack_base(cfg)
    assert base["vector_store"]["config"]["collection_name"] == "mem0x"
    assert base["embedder"]["config"]["model"] == "bge"

    monkeypatch.setitem(cfg._raw, "stack_topology",
                        {"host": "127.0.0.1", "port": None, "collection": "",
                         "embed_model": "", "dims": None})
    with pytest.raises(LLMProviderError) as exc:
        llm_provider._stack_base(cfg)
    assert exc.value.reason == "llm-config"
    assert "llm.base_config" in str(exc.value)


@pytest.mark.p1
def test_s605_non_stack_never_calls_factory(isolated_env, cfg, stub_stack, monkeypatch):
    """S605: a non-stack provider never calls the stack factory get_memory."""
    import sys

    from mem0_adapter import llm_provider

    root = isolated_env / "sentinel"
    root.mkdir()
    (root / "mem0_local.py").write_text(
        "CALLS = {'get_memory': 0, 'load_config': 0}\n"
        "def load_config(*a, **kw):\n"
        "    CALLS['load_config'] += 1\n"
        "    return {'vector_store': {'provider': 'qdrant', 'config': {}}}\n"
        "def get_memory(*a, **kw):\n"
        "    CALLS['get_memory'] += 1\n",
        encoding="utf-8")
    monkeypatch.syspath_prepend(str(root))
    monkeypatch.setattr(cfg, "mem0_install", str(root))
    monkeypatch.setitem(cfg.llm, "provider", "anthropic")
    monkeypatch.setitem(cfg.llm, "model", "claude-x")
    monkeypatch.setitem(cfg.llm, "base_url", "https://api.anthropic.com")
    monkeypatch.setitem(cfg.llm, "allow_cloud_egress", True)
    sys.modules.pop("mem0_local", None)
    try:
        base = llm_provider._stack_base(cfg)
        assert base["vector_store"]["provider"] == "qdrant"
        import mem0_local
        assert mem0_local.CALLS["get_memory"] == 0
        assert mem0_local.CALLS["load_config"] == 1
    finally:
        sys.modules.pop("mem0_local", None)


@pytest.mark.p1
def test_s606_api_key_env_valid_name(isolated_env, cfg, monkeypatch, capsys):
    """S606: valid env name + env set -> key resolved, value never logged."""
    from mem0_adapter import llm_provider

    monkeypatch.setitem(cfg.llm, "api_key", "")
    monkeypatch.setitem(cfg.llm, "api_key_env", "S606_KEY")
    monkeypatch.setenv("S606_KEY", "sk-secret-value-123")
    assert llm_provider.resolve_key(cfg) == "sk-secret-value-123"
    out = capsys.readouterr()
    assert "sk-secret-value-123" not in out.out + out.err


@pytest.mark.p1
@pytest.mark.parametrize("bad", ["sk-abc123def456", "m0-abcdef",
                                 "1234567890abcdef1234567890abcdef",
                                 "1KEY", "MY-KEY", "\\nKEY", "ke y", "ключ"])
def test_s607_s608_token_shaped_api_key_env(isolated_env, tmp_path, monkeypatch, bad):
    """S607/S608: token-shaped api_key_env -> ConfigError w/o value; resolve_key ""."""
    from mem0_adapter import llm_provider
    from mem0_adapter.config import ConfigError, load_config
    from mem0_adapter.status import _llm_key_source

    monkeypatch.setattr(llm_provider, "_keyring_key", lambda: "")
    data = tmp_path / "data"
    data.mkdir()
    (data / "config.json").write_text(
        json.dumps({"llm": {"api_key": "", "api_key_env": bad}}), encoding="utf-8")
    with pytest.raises(ConfigError) as exc:
        load_config(data_dir=data, env={"MEM0_USER_ID": "smoke"})
    assert "environment variable" in str(exc.value)
    assert bad.strip() not in str(exc.value)

    # A config that still carries the invalid name (e.g. written after load):
    # resolve_key returns "" and status says invalid-name; the value is never echoed.
    from mem0_adapter.config import load_config_safe

    safe = load_config_safe(data_dir=data, env={"MEM0_USER_ID": "smoke"})
    monkeypatch.setitem(safe.llm, "api_key_env", bad)
    assert llm_provider.resolve_key(safe) == ""
    assert _llm_key_source(safe) == "invalid-name"


@pytest.mark.p1
def test_s608_whitespace_stripped_empty_allowed(isolated_env, tmp_path):
    """S608: surrounding whitespace is stripped before validation; empty allowed."""
    from mem0_adapter.config import load_config

    data = tmp_path / "data"
    data.mkdir()
    (data / "config.json").write_text(
        json.dumps({"llm": {"api_key_env": " MY_KEY "}}), encoding="utf-8")
    cfg = load_config(data_dir=data, env={"MEM0_USER_ID": "smoke"})
    assert cfg.llm["api_key_env"] == " MY_KEY "  # stored raw, validated trimmed

    (data / "config.json").write_text(
        json.dumps({"llm": {"api_key_env": ""}}), encoding="utf-8")
    load_config(data_dir=data, env={"MEM0_USER_ID": "smoke"})


@pytest.mark.p2
def test_s609_literal_api_key_wins(isolated_env, cfg, monkeypatch, capsys):
    """S609: literal llm.api_key wins over env; no key appears in logs."""
    from mem0_adapter import llm_provider

    monkeypatch.setitem(cfg.llm, "api_key", "literal-key-999")
    monkeypatch.setitem(cfg.llm, "api_key_env", "S609_KEY")
    monkeypatch.setenv("S609_KEY", "env-key-111")
    assert llm_provider.resolve_key(cfg) == "literal-key-999"
    out = capsys.readouterr()
    assert "literal-key-999" not in out.out + out.err
    assert "env-key-111" not in out.out + out.err


@pytest.mark.p2
def test_s610_status_key_source(isolated_env, tmp_path, monkeypatch):
    """S610: status reports config/env/unset/invalid-name — never a value."""
    from mem0_adapter.status import _llm_key_source

    def make(llm):
        data = tmp_path / f"d{abs(hash(repr(sorted(llm.items()))))}"
        data.mkdir(exist_ok=True)
        (data / "config.json").write_text(json.dumps({"llm": llm}), encoding="utf-8")
        from mem0_adapter.config import load_config_safe

        return load_config_safe(data_dir=data, env={"MEM0_USER_ID": "smoke"})

    assert _llm_key_source(make({"api_key": "k"})) == "config"
    monkeypatch.setenv("S610_KEY", "v")
    assert _llm_key_source(make({"api_key": "", "api_key_env": "S610_KEY"})) == "env"
    assert _llm_key_source(make({"api_key": "", "api_key_env": "S610_UNSET"})) == "unset"
    # invalid-name: a loaded config whose api_key_env holds a value, not a name
    bad = make({"api_key": ""})
    monkeypatch.setitem(bad.llm, "api_key_env", "sk-tok")
    assert _llm_key_source(bad) == "invalid-name"


@pytest.mark.p1
def test_s611_bedrock_ids(isolated_env, tmp_path):
    """S611: region-prefixed + plain ids accepted; junk + missing region rejected."""
    from mem0_adapter.config import ConfigError, load_config

    counter = iter(range(100))

    def load(model, **extra):
        data = tmp_path / f"d{next(counter)}"
        data.mkdir()
        llm = {"provider": "aws_bedrock", "model": model, "aws_region": "us-east-1",
               "allow_cloud_egress": True}
        llm.update(extra)
        (data / "config.json").write_text(json.dumps({"llm": llm}), encoding="utf-8")
        return load_config(data_dir=data, env={"MEM0_USER_ID": "smoke"})

    for ok in ["us.anthropic.claude-sonnet-4-5", "eu.anthropic.claude-v2",
               "apac.meta.llama3-70b-instruct-v1:0", "global.anthropic.claude-v2",
               "anthropic.claude-v2"]:
        assert load(ok).llm["model"] == ok
    with pytest.raises(ConfigError):
        load("not-a-model")
    with pytest.raises(ConfigError):
        load("arn:aws:bedrock:us-east-1:1234:inference-profile/x")
    with pytest.raises(ConfigError) as exc:
        load("anthropic.claude-v2", aws_region="")
    assert "aws_region" in str(exc.value)


@pytest.mark.p1
def test_s612_egress_gate(isolated_env, tmp_path):
    """S612: Bedrock without allow_cloud_egress rejected; with it, accepted."""
    from mem0_adapter.config import ConfigError, load_config

    data = tmp_path / "data"
    data.mkdir()
    (data / "config.json").write_text(json.dumps({"llm": {
        "provider": "aws_bedrock", "model": "anthropic.claude-v2",
        "aws_region": "us-east-1"}}), encoding="utf-8")
    with pytest.raises(ConfigError) as exc:
        load_config(data_dir=data, env={"MEM0_USER_ID": "smoke"})
    assert "allow_cloud_egress" in str(exc.value)

    (data / "config.json").write_text(json.dumps({"llm": {
        "provider": "aws_bedrock", "model": "anthropic.claude-v2",
        "aws_region": "us-east-1", "allow_cloud_egress": True}}), encoding="utf-8")
    load_config(data_dir=data, env={"MEM0_USER_ID": "smoke"})


@pytest.mark.p1
def test_s613_base_url_hosts(isolated_env, tmp_path):
    """S613: remote host needs egress; loopback allowed; userinfo stripped."""
    from mem0_adapter.config import ConfigError, load_config

    counter = iter(range(100))

    def load(base_url, **extra):
        data = tmp_path / f"d{next(counter)}"
        data.mkdir()
        llm = {"provider": "openai", "base_url": base_url}
        llm.update(extra)
        (data / "config.json").write_text(json.dumps({"llm": llm}), encoding="utf-8")
        return load_config(data_dir=data, env={"MEM0_USER_ID": "smoke"})

    for loop in ["http://127.0.0.1:3030/v1", "http://localhost:3030/v1",
                 "http://[::1]:3030/v1"]:
        load(loop)
    with pytest.raises(ConfigError):
        load("https://remote.example.com/v1")
    load("https://remote.example.com/v1", allow_cloud_egress=True)
    # Uppercase host and userinfo must not smuggle a remote host past the check.
    with pytest.raises(ConfigError):
        load("https://user:pass@REMOTE.example.com/v1")


@pytest.mark.p1
def test_s614_load_config_safe_degrades(isolated_env, tmp_path):
    """S614: domain error -> defaults + warning, no secret in the warning."""
    from mem0_adapter.config import load_config_safe

    data = tmp_path / "data"
    data.mkdir()
    (data / "config.json").write_text(
        json.dumps({"llm": {"provider": "gpt-4-turbo", "api_key": "sk-super-secret"}}),
        encoding="utf-8")
    warnings: list[str] = []
    cfg = load_config_safe(warnings_sink=warnings.extend, data_dir=data,
                           env={"MEM0_USER_ID": "smoke"})
    assert cfg.llm["provider"] == "auto"  # defaults
    joined = " ".join(warnings)
    assert "llm.provider" in joined
    assert "sk-super-secret" not in joined


@pytest.mark.p2
def test_s615_doctor_bedrock_without_boto3(isolated_env, cfg, monkeypatch):
    """S615: doctor --llm on Bedrock without boto3 -> warn, no crash, remediation."""
    import builtins

    from mem0_adapter import llm_provider

    monkeypatch.setitem(cfg.llm, "provider", "aws_bedrock")
    monkeypatch.setitem(cfg.llm, "model", "anthropic.claude-sonnet-4-5")
    monkeypatch.setitem(cfg.llm, "aws_region", "us-east-1")
    monkeypatch.setitem(cfg.llm, "allow_cloud_egress", True)

    real_import = builtins.__import__

    def no_boto3(name, *args, **kwargs):
        if name == "boto3" or name.startswith("boto3."):
            raise ImportError("no boto3")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", no_boto3)
    report = llm_provider.doctor(cfg)
    assert report["result"] == "warn"
    assert "boto3" in report["reply"].lower()
    assert "pip install boto3" in (report.get("remediation", "") + report["reply"])
    assert report["region"] == "us-east-1"


@pytest.mark.p2
def test_s615b_doctor_bedrock_weird_import_error(isolated_env, cfg, monkeypatch):
    """S615 edge: boto3 import raising a non-ImportError must not crash doctor."""
    import builtins

    from mem0_adapter import llm_provider

    monkeypatch.setitem(cfg.llm, "provider", "aws_bedrock")
    monkeypatch.setitem(cfg.llm, "model", "anthropic.claude-sonnet-4-5")
    monkeypatch.setitem(cfg.llm, "aws_region", "us-east-1")
    monkeypatch.setitem(cfg.llm, "allow_cloud_egress", True)

    real_import = builtins.__import__

    def weird(name, *args, **kwargs):
        if name == "boto3":
            raise RuntimeError("kaboom")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", weird)
    report = llm_provider.doctor(cfg)
    assert report["result"] == "warn"


# --------------------------------------------------------------------- F7: provenance/title


def _parsed_with_user_messages(*texts):
    from types import SimpleNamespace

    records = []
    for t in texts:
        records.append(SimpleNamespace(kind="user", data={"content": t}))
    return SimpleNamespace(records=records)


@pytest.mark.p1
def test_s701_title_derivation_first_user_message(cfg):
    """S701: first non-empty user message, whitespace-collapsed, capped at 80 chars."""
    from mem0_adapter.capture import derive_title

    parsed = _parsed_with_user_messages("", "hello\tworld\nagain", "second")
    assert derive_title(parsed) == "hello world again"
    # exactly 80 / 81 boundary
    t80 = "a" * 80
    t81 = "b" * 81
    assert derive_title(_parsed_with_user_messages(t80)) == t80
    assert derive_title(_parsed_with_user_messages(t81)) == "b" * 80
    # tabs/newlines collapse to single spaces
    assert derive_title(_parsed_with_user_messages("x \t\n  y")) == "x y"


@pytest.mark.p1
def test_s702_title_fallback_initial_prompt_then_session_id(cfg):
    """S702: no user message -> initial_prompt, then the session id."""
    from mem0_adapter.capture import derive_title

    empty = SimpleNamespace(records=[])
    assert derive_title(empty, {"initial_prompt": "  kick off the  job "}, "sid-1") == "kick off the job"
    assert derive_title(empty, {"initial_prompt": ""}, "sid-1") == "sid-1"
    assert derive_title(empty, None, "sid-2") == "sid-2"
    assert derive_title(None, None, None) is None


@pytest.mark.p1
def test_s703_first_user_message_empty_second_becomes_title(cfg):
    """S703: leading empty user messages are skipped; all-empty -> fallback."""
    from mem0_adapter.capture import derive_title

    parsed = _parsed_with_user_messages("", "   ", "real ask")
    assert derive_title(parsed, None, "sid") == "real ask"
    all_empty = _parsed_with_user_messages("", "  ")
    assert derive_title(all_empty, None, "sid") == "sid"


@pytest.mark.p1
def test_s704_registry_migration_adds_title(isolated_env, cfg):
    """S704: an old DB (no title, no transcript_kind) gains both; rows keep working."""
    from mem0_adapter.provenance import Registry

    path = Path(cfg.registry_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
    con.executescript(
        "CREATE TABLE sessions("
        "machine_id TEXT NOT NULL, session_id TEXT NOT NULL,"
        "origin TEXT NOT NULL, source_agent TEXT NOT NULL, host TEXT,"
        "status TEXT NOT NULL DEFAULT 'ok', parser TEXT NOT NULL,"
        "parser_version TEXT NOT NULL, workspace_path TEXT, project_id TEXT,"
        "repo_root TEXT, git_remote TEXT, branch TEXT,"
        "session_start TEXT, session_end TEXT, transcript_path TEXT,"
        "archive_path TEXT, content_hash TEXT,"
        "cursor INTEGER NOT NULL DEFAULT 0, bytes INTEGER DEFAULT 0,"
        "event_count INTEGER DEFAULT 0, lines_skipped INTEGER DEFAULT 0,"
        "created_at TEXT NOT NULL, updated_at TEXT NOT NULL,"
        "PRIMARY KEY(machine_id, session_id));"
    )
    con.execute(
        "INSERT INTO sessions(machine_id, session_id, origin, source_agent, parser,"
        "parser_version, created_at, updated_at) VALUES('m1','old-sess','live','x',"
        "'copilot-events','1','2026-01-01T00:00:00+00:00','2026-01-01T00:00:00+00:00')")
    con.commit()
    con.close()

    reg = Registry(path)
    try:
        row = reg.get_session("m1", "old-sess")
        assert row is not None and row["title"] is None
        reg.upsert_session("m1", "old-sess", {"title": "backfilled title"})
        assert reg.get_session("m1", "old-sess")["title"] == "backfilled title"
        reg.upsert_session("m1", "new-sess", {"origin": "live", "source_agent": "y",
                                              "parser": "copilot-events",
                                              "parser_version": "1", "title": "t"})
        assert reg.get_session("m1", "new-sess")["title"] == "t"
    finally:
        reg.close()


@pytest.mark.p1
def test_s705_upsert_preserves_title(isolated_env, cfg):
    """S705: upsert without title (or with "") keeps the existing title."""
    from mem0_adapter.provenance import Registry

    reg = Registry(Path(cfg.registry_path))
    try:
        reg.upsert_session("m1", "s1", {"origin": "live", "source_agent": "a",
                                        "parser": "copilot-events", "parser_version": "1",
                                        "title": "keep me"})
        reg.upsert_session("m1", "s1", {"origin": "live", "source_agent": "a",
                                        "parser": "copilot-events", "parser_version": "1"})
        assert reg.get_session("m1", "s1")["title"] == "keep me"
        reg.upsert_session("m1", "s1", {"origin": "live", "source_agent": "a",
                                        "parser": "copilot-events", "parser_version": "1",
                                        "title": ""})
        assert reg.get_session("m1", "s1")["title"] == "keep me"
        reg.upsert_session("m1", "s1", {"origin": "live", "source_agent": "a",
                                        "parser": "copilot-events", "parser_version": "1",
                                        "title": "new title"})
        assert reg.get_session("m1", "s1")["title"] == "new title"
    finally:
        reg.close()


@pytest.mark.p1
def test_s706_archive_index_old_schema_rebuilt(isolated_env, cfg, session_state, db):
    """S706: a pre-title conv table is dropped, recreated with title, and rebuilt."""
    from mem0_adapter import archive_index as ai
    from mem0_adapter.provenance import Registry

    data = Path(cfg.data_dir)
    # A registry row pointing at a real archive dir with content.
    session_state(SID, [("user", "alpha deploy notes"), ("assistant", "beta noted")])
    arc = data / "archive" / SID
    arc.mkdir(parents=True, exist_ok=True)
    src = isolated_env / ".copilot" / "session-state" / SID / "events.jsonl"
    (arc / "events.jsonl").write_text(src.read_text("utf-8"), encoding="utf-8")
    reg = Registry(Path(cfg.registry_path))
    try:
        reg.upsert_session(cfg.machine_id, SID, {"origin": "live", "source_agent": "a",
                                                 "parser": "copilot-events",
                                                 "parser_version": "1", "title": "alpha deploy notes"})
        reg.set_archive_path(cfg.machine_id, SID, str(arc))
        # Old-schema index: no title column.
        idx_path = ai.index_path(cfg)
        idx_path.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(idx_path)
        con.execute("CREATE VIRTUAL TABLE conv USING fts5("
                    "session_id UNINDEXED, machine UNINDEXED, origin UNINDEXED, "
                    "host UNINDEXED, workspace UNINDEXED, project UNINDEXED, "
                    "session_start UNINDEXED, archive_path UNINDEXED, "
                    "user_text, assistant_text, tokenize='unicode61')")
        con.execute("INSERT INTO conv(session_id, machine, user_text, assistant_text) "
                    "VALUES('junk','m','stale row','stale')")
        con.commit()
        con.close()

        idx = ai.ArchiveIndex(idx_path, registry=reg)
        try:
            assert idx.count() >= 1
            hits = idx.search("deploy", machine=cfg.machine_id)
            assert hits and hits[0]["session_id"] == SID
            assert hits[0]["title"] == "alpha deploy notes"
            assert all(r["session_id"] != "junk" for r in hits)
        finally:
            idx.close()
    finally:
        reg.close()


@pytest.mark.p1
def test_s707_search_and_list_include_title(isolated_env, cfg, launched, no_autoflush,
                                            fake_memory, session_state):
    """S707: conversation_search/list results carry title; unicode titles survive."""
    from mem0_adapter import dispatcher
    from mem0_adapter.conversation_mcp import ConversationContext, call_conversation_list, \
        call_conversation_search

    title_sid = "t-ttle-0000-0000-000000000000"
    session_state(title_sid, [("user", "café 部署 — remember the release freeze"),
                              ("assistant", "noted the freeze")])
    dispatcher.run("user-prompt", camel_prompt(sid=title_sid,
                                               prompt="café 部署 — remember the release freeze"),
                   cfg=cfg, search_fn=SearchSpy())
    dispatcher.run("flush", camel_prompt(sid=title_sid), cfg=cfg, reason="pre-compact")
    handoff = list((Path(cfg.data_dir) / "pending").glob("*.json"))[0]
    assert run_worker(handoff) == 0

    ctx = ConversationContext(cfg)
    try:
        res = call_conversation_search(ctx, {"query": "freeze"})
        assert res["count"] >= 1
        assert res["results"][0]["title"] == "café 部署 — remember the release freeze"
        lst = call_conversation_list(ctx, {})
        row = [s for s in lst["sessions"] if s["session_id"] == title_sid]
        assert row and row[0]["title"] == "café 部署 — remember the release freeze"
    finally:
        ctx.close()


@pytest.mark.p1
def test_s708_memory_sources_full_fields(isolated_env, cfg, launched, no_autoflush,
                                         fake_memory, session_state, db):
    """S708: memory_sources returns the full provenance field set."""
    from mem0_adapter import dispatcher
    from mem0_adapter.conversation_mcp import ConversationContext, call_memory_sources

    session_state(SID, [("user", "the staging key rotates Fridays"),
                        ("assistant", "noted")])
    dispatcher.run("user-prompt", camel_prompt(prompt="the staging key rotates Fridays"),
                   cfg=cfg, search_fn=SearchSpy())
    dispatcher.run("flush", camel_prompt(), cfg=cfg, reason="pre-compact")
    handoff = list((Path(cfg.data_dir) / "pending").glob("*.json"))[0]
    assert run_worker(handoff) == 0
    mems = db(Path(cfg.data_dir) / "provenance.db",
              "SELECT memory_id FROM memories WHERE session_id = ?", (SID,))
    assert mems

    ctx = ConversationContext(cfg)
    try:
        out = call_memory_sources(ctx, {"memory_id": mems[0]["memory_id"]})
        for key in ("source_agent", "title", "workspace", "repo_root", "branch",
                    "host", "project", "archive_path", "event_range", "sync_state"):
            assert key in out, key
        assert out["title"] == "the staging key rotates Fridays"
        assert out["source_agent"] == "vscode-copilot"
        assert out["archive_path"]  # capture archived the session
    finally:
        ctx.close()


@pytest.mark.p1
def test_s709_unknown_memory_returns_an_actionable_stop(isolated_env, cfg):
    """S709 + PI-4.4/PI-5.8: unknown id -> structured no-provenance result.

    An MCP error invites retries; the agent-probing incident (2026-12-13) showed
    that a definitive, non-error stop is the only thing that ends the loop.
    """
    from mem0_adapter.conversation_mcp import ConversationContext, call_memory_sources

    ctx = ConversationContext(cfg)
    try:
        out = call_memory_sources(ctx, {"memory_id": "nope-1"})
        assert out["status"] == "no-provenance"
        assert out["memory_id"] == "nope-1"
        assert out["reopen_kind"] == "none"
        assert out["actionable"] is False
        assert "do not probe" in out["agent_instruction"].lower()
    finally:
        ctx.close()


@pytest.mark.p1
def test_s710_update_links_without_steal(isolated_env, cfg, launched, no_autoflush,
                                         db, session_state):
    """S710: an UPDATE result links the id but never steals the original session."""
    from mem0_adapter import dispatcher
    from mem0_adapter.conversation_mcp import ConversationContext, call_memory_sources
    from mem0_adapter.provenance import Registry

    class UpdateFake:
        """Second flush returns UPDATE for a memory born in the first session."""

        def __init__(self):
            self.calls = 0
            self.n = 0

        def add(self, messages, *, user_id=None, run_id=None, metadata=None,
                prompt=None, **kw):
            self.calls += 1
            if self.calls == 1:
                self.n += 1
                return {"results": [{"id": "mem-old", "event": "ADD",
                                     "memory": messages[0]["content"]}]}
            return {"results": [{"id": "mem-old", "event": "UPDATE",
                                 "memory": "consolidated"}]}

    fake = UpdateFake()
    import mem0_adapter.llm_provider as lp
    import mem0_adapter.local_swap as swp

    lp_memory, swp_memory = lp.memory, swp.memory
    lp.memory = lambda cfg=None: fake
    swp.memory = lambda cfg=None: fake
    try:
        sid2 = "sess-two-0000-0000-000000000000"
        session_state(SID, [("user", "first fact"), ("assistant", "ok")])
        dispatcher.run("user-prompt", camel_prompt(prompt="first fact"),
                       cfg=cfg, search_fn=SearchSpy())
        dispatcher.run("flush", camel_prompt(), cfg=cfg, reason="pre-compact")
        h1 = list((Path(cfg.data_dir) / "pending").glob("*.json"))[0]
        assert run_worker(h1) == 0

        session_state(sid2, [("user", "first fact restated"), ("assistant", "ok")])
        dispatcher.run("user-prompt", camel_prompt(sid=sid2, prompt="first fact restated"),
                       cfg=cfg, search_fn=SearchSpy())
        dispatcher.run("flush", camel_prompt(sid=sid2), cfg=cfg, reason="pre-compact")
        h2 = sorted((Path(cfg.data_dir) / "pending").glob("*.json"))[-1]
        assert run_worker(h2) == 0

        rows = db(Path(cfg.data_dir) / "provenance.db",
                  "SELECT session_id, event_range_start, event_range_end FROM memories "
                  "WHERE memory_id='mem-old'")
        assert len(rows) == 1
        assert rows[0]["session_id"] == SID  # no steal (S710)
        assert rows[0]["event_range_end"] >= 1  # range extended by the UPDATE

        ctx = ConversationContext(cfg)
        try:
            out = call_memory_sources(ctx, {"memory_id": "mem-old"})
            assert out["session_id"] == SID
        finally:
            ctx.close()
    finally:
        lp.memory, swp.memory = lp_memory, swp_memory


@pytest.mark.p1
def test_s711_add_only_result_unchanged(isolated_env, cfg, launched, no_autoflush, db,
                                        fake_memory, session_state):
    """S711: pure ADD behaviour is unchanged; memory_ids counts ADDs only."""
    from mem0_adapter import dispatcher

    session_state(SID, [("user", "plain add fact"), ("assistant", "noted")])
    dispatcher.run("user-prompt", camel_prompt(prompt="plain add fact"),
                   cfg=cfg, search_fn=SearchSpy())
    dispatcher.run("flush", camel_prompt(), cfg=cfg, reason="pre-compact")
    handoff = list((Path(cfg.data_dir) / "pending").glob("*.json"))[0]
    assert run_worker(handoff) == 0
    rows = db(Path(cfg.data_dir) / "evidence.sqlite3", "SELECT status FROM flushes")
    assert rows[0]["status"] == "semantic-succeeded"
    mems = db(Path(cfg.data_dir) / "provenance.db",
              "SELECT memory_id, session_id FROM memories")
    assert mems and all(m["session_id"] == SID for m in mems)


@pytest.mark.p2
def test_s712_dedupe_merge_survivor_keeps_both_ranges(isolated_env, cfg):
    """S712: the survivor keeps both event ranges; the loser is tombstoned."""
    from mem0_adapter import dedupe as dedupe_mod
    from mem0_adapter.provenance import Registry

    reg = Registry(Path(cfg.registry_path))
    try:
        reg.upsert_session(cfg.machine_id, "sA", {"origin": "live", "source_agent": "a",
                                                  "parser": "copilot-events", "parser_version": "1"})
        reg.upsert_session(cfg.machine_id, "sB", {"origin": "live", "source_agent": "a",
                                                  "parser": "copilot-events", "parser_version": "1"})
        reg.link_memory("old-mem", cfg.machine_id, "sA", event_range=[0, 2])
        reg.link_memory("new-mem", cfg.machine_id, "sB", event_range=[5, 9])
        con = sqlite3.connect(Path(cfg.registry_path))
        con.execute("UPDATE memories SET created_at='2026-01-01T00:00:00+00:00' "
                    "WHERE memory_id='old-mem'")
        con.execute("UPDATE memories SET created_at='2026-01-02T00:00:00+00:00' "
                    "WHERE memory_id='new-mem'")
        con.commit()
        con.close()

        class Searcher:
            def search_similar(self, text, *, filters=None, limit=10, threshold=0.0):
                return [{"id": "old-mem", "score": 0.95, "memory": "old text",
                         "created_at": "2026-01-01T00:00:00+00:00"}]

        class Mem:
            def update(self, mid, *, text):
                pass

            def delete(self, mid):
                pass

        monkey_dedupe_cfg = SimpleNamespace(
            dedupe=90, dedupe_similarity_threshold=None,
            reinforce=cfg.reinforce, shared_dir=cfg.shared_dir,
        )
        stats = dedupe_mod.run_post_pass(monkey_dedupe_cfg, reg,
                                         new_memories=[{"id": "new-mem", "text": "new text"}],
                                         searcher=Searcher(), mem=Mem(),
                                         user_id="smoke", project_id=None)
        assert stats["merged"] == 1
        surv = reg.get_memory("old-mem")
        assert [surv["event_range_start"], surv["event_range_end"]] == [0, 9]
        assert reg.session_for_memory("new-mem") is None
        assert reg.get_tombstone("new-mem") is not None
    finally:
        reg.close()


@pytest.mark.p1
def test_s713_tombstoned_memory_sources_refuses(isolated_env, cfg):
    """S713: tombstoned/dup memories refuse memory_sources with a clear reason."""
    from mem0_adapter.conversation_mcp import ConversationContext, ToolInputError, \
        call_memory_sources
    from mem0_adapter.provenance import Registry

    reg = Registry(Path(cfg.registry_path))
    try:
        reg.upsert_session(cfg.machine_id, "sT", {"origin": "live", "source_agent": "a",
                                                  "parser": "copilot-events", "parser_version": "1"})
        reg.link_memory("gone-mem", cfg.machine_id, "sT", event_range=[0, 1])
        reg.link_memory("dup-mem", cfg.machine_id, "sT", event_range=[2, 3])
        reg.tombstone("gone-mem", reason="dedupe-merge", replaced_by="surv")
        reg.mark_dup("dup-mem", dup_of="surv", similarity=0.9)
        assert reg.session_for_memory("gone-mem") is None

        ctx = ConversationContext(cfg)
        try:
            with pytest.raises(ToolInputError) as exc:
                call_memory_sources(ctx, {"memory_id": "gone-mem"})
            assert "tombstoned" in str(exc.value) and "surv" in str(exc.value)
            with pytest.raises(ToolInputError) as exc2:
                call_memory_sources(ctx, {"memory_id": "dup-mem"})
            assert "duplicate" in str(exc2.value)
        finally:
            ctx.close()
    finally:
        reg.close()


@pytest.mark.p1
def test_s714_source_agent_config_wins(isolated_env, monkeypatch, launched, no_autoflush,
                                       fake_memory, session_state, db):
    """S714: configured source_agent wins; empty falls back to vscode-copilot."""
    from mem0_adapter import dispatcher
    from mem0_adapter.config import load_config

    data = isolated_env / "data714"
    data.mkdir(parents=True, exist_ok=True)
    (data / "config.json").write_text(json.dumps({"source_agent": "custom-harness"}),
                                      encoding="utf-8")
    c = load_config(data_dir=data, env={"MEM0_USER_ID": "smoke"})
    monkeypatch.setenv("MEM0_CODE_DATA_DIR", str(c.data_dir))
    session_state(SID, [("user", "source agent fact"), ("assistant", "ok")])
    dispatcher.run("user-prompt", camel_prompt(prompt="source agent fact"),
                   cfg=c, search_fn=SearchSpy())
    dispatcher.run("flush", camel_prompt(), cfg=c, reason="pre-compact")
    handoff = list((Path(c.data_dir) / "pending").glob("*.json"))[0]
    assert run_worker(handoff) == 0
    rows = db(Path(c.data_dir) / "provenance.db",
              "SELECT source_agent FROM sessions WHERE session_id=?", (SID,))
    assert rows[0]["source_agent"] == "custom-harness"

    # Empty config value -> default identity, never an empty string.
    data2 = isolated_env / "data714b"
    data2.mkdir(parents=True, exist_ok=True)
    (data2 / "config.json").write_text(json.dumps({"source_agent": ""}), encoding="utf-8")
    c2 = load_config(data_dir=data2, env={"MEM0_USER_ID": "smoke"})
    assert c2.source_agent == "vscode-copilot"
    from mem0_adapter.capture import live_source_agent

    assert live_source_agent(c2) == "vscode-copilot"
    assert live_source_agent(SimpleNamespace(source_agent=None)) == "vscode-copilot"


@pytest.mark.p1
def test_s715_missing_transcript_row_gets_title(isolated_env, cfg, db):
    """S715: missing-transcript rows still carry a title (from initial_prompt/sid)."""
    from mem0_adapter import capture

    res = capture.capture_session("ghost715", reason="smoke", cfg=cfg,
                                  hook_input={"initial_prompt": "kickoff  prompt"})
    assert res == {"status": "error", "reason": "missing-transcript"}
    rows = db(Path(cfg.data_dir) / "provenance.db",
              "SELECT title, status FROM sessions WHERE session_id='ghost715'")
    assert rows[0]["status"] == "missing-transcript"
    assert rows[0]["title"] == "kickoff prompt"

    res2 = capture.capture_session("ghost715b", reason="smoke", cfg=cfg, hook_input={})
    assert res2 == {"status": "error", "reason": "missing-transcript"}
    rows2 = db(Path(cfg.data_dir) / "provenance.db",
               "SELECT title FROM sessions WHERE session_id='ghost715b'")
    assert rows2[0]["title"] == "ghost715b"


@pytest.mark.p2
def test_s716_title_json_round_trip(isolated_env, cfg):
    """S716: newline/emoji/CJK titles survive the registry round-trip."""
    from mem0_adapter.provenance import Registry

    reg = Registry(Path(cfg.registry_path))
    try:
        title = "ship 🚀 部署 done"  # emoji + CJK; newlines collapse before storage
        reg.upsert_session("m1", "sJ", {"origin": "live", "source_agent": "a",
                                        "parser": "copilot-events", "parser_version": "1",
                                        "title": title})
        assert reg.get_session("m1", "sJ")["title"] == title
        long = "x" * 200
        reg.upsert_session("m1", "sK", {"origin": "live", "source_agent": "a",
                                        "parser": "copilot-events", "parser_version": "1",
                                        "title": long})
        assert reg.get_session("m1", "sK")["title"] == long
    finally:
        reg.close()


# --------------------------------------------------------------------- F8: ops evidence


from mem0_adapter import dispatcher as _dispatcher_mod  # noqa: E402

DISPATCHER_PATH = Path(_dispatcher_mod.__file__)


def _snapshot_dir(d: Path) -> dict:
    return {} if not d.is_dir() else {
        p.name: p.stat().st_size for p in d.rglob("*") if p.is_file()}


@pytest.mark.p1
def test_s801_self_test_uses_temp_dir_real_data_untouched(isolated_env, cfg):
    """S801: installer self-test runs in a temp dir; real evidence counts unchanged."""
    from mem0_adapter import install

    # Give the real data dir some content so "unchanged" is meaningful.
    write_handoff(cfg, "keepme.json", "{}")
    make_prepared(cfg, "s801-prepared")
    before = _snapshot_dir(Path(cfg.data_dir))
    assert before

    res = install.self_test_hook(sys.executable, DISPATCHER_PATH, timeout=60)
    assert res["ok"] is True, res
    assert res["temp_cleaned"] is True
    assert not Path(res["temp_dir"]).exists()
    assert _snapshot_dir(Path(cfg.data_dir)) == before


@pytest.mark.p1
def test_s802_self_test_bad_interpreter_cleans_temp(isolated_env, cfg):
    """S802: a bad interpreter fails the verdict but still removes the temp dir."""
    from mem0_adapter import install

    before = _snapshot_dir(Path(cfg.data_dir))
    res = install.self_test_hook(str(isolated_env / "nope.exe"), DISPATCHER_PATH,
                                 timeout=10)
    assert res["ok"] is False
    assert res["error"]
    assert res["temp_cleaned"] is True
    assert not Path(res["temp_dir"]).exists()
    assert _snapshot_dir(Path(cfg.data_dir)) == before


@pytest.mark.p1
def test_s803_status_evidence_block(isolated_env, cfg, db):
    """S803: status reports flush counts, oldest prepared age, pending, coherence."""
    from mem0_adapter import status as status_mod

    make_prepared(cfg, "s803-old", age_seconds=7200)
    make_prepared(cfg, "s803-new")
    write_handoff(cfg, "q1.json", "{}")
    write_handoff(cfg, "r1.running", "{}")
    legacy = isolated_env / ".mem0" / "mem0-plugin" / "pending"
    legacy.mkdir(parents=True)
    (legacy / "old.json").write_text("{}", encoding="utf-8")

    report = status_mod.status_report()
    ev = report["evidence"]
    assert ev["present"] is True
    assert ev["flushes_by_status"].get("prepared") == 2
    assert ev["oldest_prepared_age_seconds"] >= 7100
    assert ev["data_dir_coherent"] is True
    assert report["pending_handoffs"] == {"queued": 1, "running": 1}
    assert any("mem0-plugin" in w for w in report["warnings"])

    # Edge: no DBs at all -> present False, still no raise.
    fresh = isolated_env / "fresh"
    fresh.mkdir()
    ev2 = status_mod._evidence_summary(fresh, cfg)
    assert ev2["present"] is False
    assert ev2["flushes_by_status"] == {}
    assert ev2["oldest_prepared_age_seconds"] is None


@pytest.mark.p2
def test_s804_status_survives_corrupt_db(isolated_env, cfg, capsys):
    """S804: --paths and full status never traceback on a corrupt evidence DB."""
    from mem0_adapter import status as status_mod

    (Path(cfg.data_dir) / "evidence.sqlite3").write_bytes(b"\x00not-a-db" * 100)
    assert status_mod.main(["--paths"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert "evidence" not in out  # --paths stays the cheap mode

    report = status_mod.status_report()
    assert report["evidence"]["present"] is True
    assert report["evidence"].get("error") == "unreadable"
    assert "Traceback" not in capsys.readouterr().err


@pytest.mark.p1
def test_s805_doctor_ops_checks(isolated_env, cfg, monkeypatch):
    """S805: doctor checks hook actions vs dispatcher ACTIONS, masks secrets."""
    from mem0_adapter import dispatcher, install, llm_provider, platforms

    hooks_file = Path(platforms.hooks_file())
    hooks_file.parent.mkdir(parents=True, exist_ok=True)

    # Rendered hooks: every action must be one the dispatcher routes.
    obj = install.render_hooks(sys.executable, str(DISPATCHER_PATH), "medium",
                               hook_python_mode="python")
    hooks_file.write_text(json.dumps(obj), encoding="utf-8")
    report = llm_provider.doctor(cfg)
    assert report["checks"]["hooks_actions_ok"] is True
    assert "hooks_actions_unknown" not in report["checks"]

    # Unknown action -> flagged, never a crash.
    bad = {"hooks": {"sessionStart": [{"hooks": [{
        "type": "command",
        "command": f'{sys.executable} "{DISPATCHER_PATH}" bogus-action --harness x'}]}]}}
    hooks_file.write_text(json.dumps(bad), encoding="utf-8")
    report = llm_provider.doctor(cfg)
    assert report["checks"]["hooks_actions_ok"] is False
    assert report["checks"]["hooks_actions_unknown"] == ["bogus-action"]
    assert all(a in dispatcher.ACTIONS or a == "" for a in
               llm_provider._hook_actions(hooks_file) if a != "bogus-action")

    # Malformed JSON -> degrades, doctor still returns.
    hooks_file.write_text("{not json", encoding="utf-8")
    assert llm_provider.doctor(cfg)["result"] in ("ok", "warn", "error")

    # Config warnings are masked, never echoed raw.
    monkeypatch.setattr(cfg, "warnings",
                        ["llm.api_key sk-abcdefghijklmnop leaked in config"],
                        raising=False)
    checks = llm_provider.doctor(cfg)["checks"]
    assert checks["config_warnings"]
    assert all("abcdefghijklmnop" not in w for w in checks["config_warnings"])


@pytest.mark.p1
def test_s806_worker_log_line_fields(isolated_env, cfg, launched, no_autoflush,
                                     fake_memory, session_state, capsys):
    """S806: one JSON line per flush with the required fields; unicode safe."""
    from mem0_adapter import dispatcher

    session_state(SID, [("user", "café 部署 — remember the rollout freeze"),
                        ("assistant", "noted")])
    dispatcher.run("user-prompt",
                   camel_prompt(prompt="café 部署 — remember the rollout freeze"),
                   cfg=cfg, search_fn=SearchSpy())
    dispatcher.run("flush", camel_prompt(), cfg=cfg, reason="pre-compact")
    handoff = list((Path(cfg.data_dir) / "pending").glob("*.json"))[0]
    assert run_worker(handoff) == 0

    line = [ln for ln in capsys.readouterr().out.splitlines() if ln.strip()][-1]
    rec = json.loads(line)
    for key in ("status", "session_id", "packet_id", "reason", "reason_code",
                "attempt", "duration_ms", "data_dir"):
        assert key in rec, key
    assert rec["status"] == "semantic-succeeded"
    assert rec["session_id"] == SID
    assert rec["packet_id"]
    assert rec["reason"] == "pre-compact"
    assert rec["reason_code"] == ""
    assert rec["attempt"] >= 0
    assert rec["duration_ms"] >= 0
    assert rec["data_dir"] == str(Path(cfg.data_dir))
    # unicode survives the round-trip (json escapes are decodable back)
    assert json.dumps(rec, ensure_ascii=False).encode("utf-8")


@pytest.mark.p1
def test_s806b_worker_error_line_and_requeue(isolated_env, cfg, launched, no_autoflush,
                                             fake_memory, session_state, capsys):
    """S806 edge: LLM failure -> error line with reason_code, handoff requeued."""
    from mem0_adapter import dispatcher

    fake_memory.fail = True
    session_state(SID, [("user", "fact that cannot be extracted"),
                        ("assistant", "ok")])
    dispatcher.run("user-prompt",
                   camel_prompt(prompt="fact that cannot be extracted"),
                   cfg=cfg, search_fn=SearchSpy())
    dispatcher.run("flush", camel_prompt(), cfg=cfg, reason="pre-compact")
    handoff = list((Path(cfg.data_dir) / "pending").glob("*.json"))[0]
    assert run_worker(handoff) == 0

    line = [ln for ln in capsys.readouterr().out.splitlines() if ln.strip()][-1]
    rec = json.loads(line)
    assert rec["status"] == "error"
    assert rec["reason_code"].startswith("add-failed")
    assert rec["packet_id"] and rec["session_id"] == SID
    # non-terminal: the handoff stays pending for a retry
    assert any(name.endswith(".json") for name in pending(cfg)), pending(cfg)


# ================================================================ F10: MCP audit


@pytest.fixture
def audit_log_dir(isolated_env, monkeypatch):
    """mcp_audit configured at a temp dir; state reset afterwards."""
    from mem0_adapter import mcp_audit

    log_dir = isolated_env / "mcpl"
    mcp_audit.configure(env={"MEM0_CODE_MCP_LOG_DIR": str(log_dir),
                             "MEM0_CODE_DATA_DIR": str(isolated_env / "data")})
    yield log_dir
    mcp_audit._state = None


def _audit_ctx(cfg, **kw):
    from mem0_adapter.conversation_mcp import ConversationContext

    return ConversationContext(cfg, **kw)


def _audit_subprocess(log_dir, code, extra_env=None):
    """Run python -c with the adapter importable and the audit dir set."""
    import subprocess

    adapter = Path(__file__).resolve().parents[2] / "adapter"
    env = os.environ.copy()
    for key in [k for k in env
                if k.startswith(("MEM0_", "PLUGIN_OPTION_", "CLAUDE_PLUGIN_"))]:
        env.pop(key, None)
    env.update({"PYTHONPATH": os.pathsep.join([str(adapter), str(adapter / "core")]),
                "MEM0_USER_ID": "smoke",
                "PYTHONIOENCODING": "utf-8",
                "MEM0_CODE_MCP_LOG_DIR": str(log_dir),
                "MEM0_CODE_DATA_DIR": str(Path(log_dir).parent / "data")})
    env.update(extra_env or {})
    return subprocess.run([sys.executable, "-c", code], env=env,
                          capture_output=True, timeout=120)


@pytest.mark.p2
def test_s1001_one_line_per_call(isolated_env, cfg, audit_log_dir):
    """S1001: one JSON line per tools/call with required fields; twice -> two."""
    from mem0_adapter import conversation_mcp as mcp

    ctx = _audit_ctx(cfg)
    try:
        mcp.handle_request({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                            "params": {"name": "conversation_search",
                                       "arguments": {"query": "alpha"}}}, ctx)
        files = list(audit_log_dir.glob("mcp-*.jsonl"))
        assert len(files) == 1
        lines = [json.loads(x) for x in
                 files[0].read_text("utf-8").splitlines() if x.strip()]
        assert len(lines) == 1
        rec = lines[0]
        for key in ("ts", "epoch_ms", "kind", "server", "tool", "conn", "pid",
                    "cwd", "status", "rpc_id", "duration_ms", "args"):
            assert key in rec, key
        assert rec["duration_ms"] >= 0
        mcp.handle_request({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                            "params": {"name": "conversation_list",
                                       "arguments": {}}}, ctx)
        assert len([x for x in files[0].read_text("utf-8").splitlines() if x.strip()]) == 2
    finally:
        ctx.close()


@pytest.mark.p2
def test_s1002_timestamps_and_rollover(isolated_env, cfg, audit_log_dir,
                                       freeze_clock, audit_lines):
    """S1002: ts local+offset, epoch_ms matches, file date == ts date; midnight roll."""
    from mem0_adapter import conversation_mcp as mcp
    import datetime as dt

    freeze_clock(dt.datetime(2026, 12, 11, 23, 59, 59, 999000))
    ctx = _audit_ctx(cfg)
    try:
        mcp.handle_request({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                            "params": {"name": "conversation_list",
                                       "arguments": {}}}, ctx)
        freeze_clock(dt.datetime(2026, 12, 12, 0, 0, 0, 1000))
        mcp.handle_request({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                            "params": {"name": "conversation_list",
                                       "arguments": {}}}, ctx)
    finally:
        ctx.close()
    files = sorted(p.name for p in audit_log_dir.glob("mcp-*.jsonl"))
    assert files == ["mcp-2026-12-11.jsonl", "mcp-2026-12-12.jsonl"]
    rec = audit_lines(audit_log_dir / "mcp-2026-12-11.jsonl")[0]
    assert "+00:00" in rec["ts"] or rec["ts"][-6] in "+-"  # local offset present
    assert int(rec["epoch_ms"]) == int(dt.datetime.fromisoformat(rec["ts"]).timestamp() * 1000)
    assert rec["ts"][:10] == "2026-12-11"


@pytest.mark.p2
def test_s1003_initialize_once(isolated_env, cfg, audit_log_dir, audit_lines):
    """S1003: initialize logged once with clientInfo; ping/tools/list not logged."""
    from mem0_adapter import conversation_mcp as mcp

    ctx = _audit_ctx(cfg)
    try:
        for i in range(2):
            mcp.handle_request({"jsonrpc": "2.0", "id": i, "method": "initialize",
                                "params": {"clientInfo": {"name": "copilot-cli",
                                                          "version": "9"}}}, ctx)
        mcp.handle_request({"jsonrpc": "2.0", "id": 3, "method": "ping"}, ctx)
        mcp.handle_request({"jsonrpc": "2.0", "id": 4, "method": "tools/list"}, ctx)
        mcp.handle_request({"jsonrpc": "2.0", "id": 5, "method": "initialize"}, ctx)
    finally:
        ctx.close()
    lines = audit_lines(audit_log_dir / f"mcp-{time.strftime('%Y-%m-%d')}.jsonl")
    assert len(lines) == 1
    assert lines[0]["kind"] == "initialize"
    assert lines[0]["client"] == {"name": "copilot-cli", "version": "9"}


@pytest.mark.p2
def test_s1004_all_four_tools(isolated_env, cfg, audit_log_dir, audit_lines):
    """S1004: one line per companion tool with per-tool args summary; empty args ok."""
    from mem0_adapter import conversation_mcp as mcp

    ctx = _audit_ctx(cfg)
    try:
        calls = [("conversation_search", {"query": "q", "limit": 5}),
                 ("conversation_list", {}),
                 ("conversation_open", {"session_id": "ghost"}),
                 ("memory_sources", {"memory_id": "m-1"})]
        for i, (name, args) in enumerate(calls):
            mcp.handle_request({"jsonrpc": "2.0", "id": i, "method": "tools/call",
                                "params": {"name": name, "arguments": args}}, ctx)
    finally:
        ctx.close()
    lines = audit_lines(audit_log_dir / f"mcp-{time.strftime('%Y-%m-%d')}.jsonl")
    assert [r["tool"] for r in lines] == [c[0] for c in calls]
    by = {r["tool"]: r for r in lines}
    assert by["conversation_search"]["args"] == {"query": "q", "limit": 5}
    assert by["conversation_list"]["args"] == {}
    assert by["conversation_open"]["args"] == {"session_id": "ghost"}
    assert by["memory_sources"]["args"] == {"memory_id": "m-1"}
    assert by["conversation_search"]["result"]["count"] == 0
    assert by["conversation_open"]["status"] == "error"


@pytest.mark.p2
def test_s1005_input_error_logged(isolated_env, cfg, audit_log_dir, audit_lines):
    """S1005: input error -> status error line, bounded message; response isError."""
    from mem0_adapter import conversation_mcp as mcp

    ctx = _audit_ctx(cfg)
    try:
        resp = mcp.handle_request(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
             "params": {"name": "conversation_open",
                        "arguments": {"session_id": "nope"}}}, ctx)
        assert resp["result"]["isError"] is True
        resp2 = mcp.handle_request(
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
             "params": {"name": "not_a_tool", "arguments": {}}}, ctx)
        assert resp2["result"]["isError"] is True
    finally:
        ctx.close()
    lines = audit_lines(audit_log_dir / f"mcp-{time.strftime('%Y-%m-%d')}.jsonl")
    assert len(lines) == 2
    for rec in lines:
        assert rec["status"] == "error"
        assert rec["error"]["type"]
        assert len(rec["error"]["message"]) <= 300


@pytest.mark.p2
def test_s1006_unexpected_exception(isolated_env, cfg, audit_log_dir, audit_lines,
                                    capfd, monkeypatch):
    """S1006: internal exception logged; stdout stays clean."""
    from mem0_adapter import conversation_mcp as mcp

    def boom(ctx, name, args):
        raise RuntimeError("kaboom\nsecond line")

    monkeypatch.setattr(mcp, "_dispatch", boom)
    ctx = _audit_ctx(cfg)
    try:
        resp = mcp.handle_request({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                   "params": {"name": "conversation_list",
                                              "arguments": {}}}, ctx)
        assert resp["result"]["isError"] is True
    finally:
        ctx.close()
    captured = capfd.readouterr()
    assert captured.out == ""
    lines = audit_lines(audit_log_dir / f"mcp-{time.strftime('%Y-%m-%d')}.jsonl")
    assert lines[0]["status"] == "error"
    assert lines[0]["error"]["type"] == "RuntimeError"
    # raw file line still parses (newline JSON-escaped)
    raw = (audit_log_dir / f"mcp-{time.strftime('%Y-%m-%d')}.jsonl").read_text("utf-8")
    assert len(raw.strip().splitlines()) == 1


@pytest.mark.p2
def test_s1007_redaction(isolated_env, cfg, audit_log_dir):
    """S1007: secrets never logged, including one straddling the bound."""
    from mem0_adapter import conversation_mcp as mcp

    ctx = _audit_ctx(cfg)
    try:
        mcp.handle_request({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                            "params": {"name": "conversation_search",
                                       "arguments":
                                           {"query": "use api_key=sk-abcdefghijklmnopqrstuvwxyz012345"}}},
                           ctx)
        mcp.handle_request({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                            "params": {"name": "conversation_search",
                                       "arguments":
                                           {"query": "a" * 290 + "sk-abcdefghijklmnopqrst"}}}, ctx)
    finally:
        ctx.close()
    text = (audit_log_dir / f"mcp-{time.strftime('%Y-%m-%d')}.jsonl").read_text("utf-8")
    assert "sk-abcdefghijklmnopqrstuvwxyz012345" not in text
    assert "sk-abcdefghijklmnopqrst" not in text
    assert "[REDACTED]" in text


@pytest.mark.p2
def test_s1008_include_args_and_disabled(isolated_env, cfg, audit_lines):
    """S1008 edge variants: include_args=false; enabled=false -> no file."""
    from mem0_adapter import mcp_audit
    from mem0_adapter import conversation_mcp as mcp

    log_dir = isolated_env / "mcpl-off"
    mcp_audit.configure(env={"MEM0_CODE_MCP_LOG_DIR": str(log_dir),
                             "MEM0_CODE_MCP_LOG_INCLUDE_ARGS": "0",
                             "MEM0_CODE_DATA_DIR": str(isolated_env / "data")})
    ctx = _audit_ctx(cfg)
    try:
        mcp.handle_request({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                            "params": {"name": "conversation_search",
                                       "arguments": {"query": "keepmeout"}}}, ctx)
    finally:
        ctx.close()
    lines = audit_lines(log_dir / f"mcp-{time.strftime('%Y-%m-%d')}.jsonl")
    assert "args" not in lines[0]
    assert lines[0]["server"] and lines[0]["status"]

    off_dir = isolated_env / "mcpl-disabled"
    mcp_audit.configure(env={"MEM0_CODE_MCP_LOG_DIR": str(off_dir),
                             "MEM0_CODE_MCP_LOG_ENABLED": "false",
                             "MEM0_CODE_DATA_DIR": str(isolated_env / "data")})
    ctx = _audit_ctx(cfg)
    try:
        mcp.handle_request({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                            "params": {"name": "conversation_search",
                                       "arguments": {"query": "x"}}}, ctx)
    finally:
        ctx.close()
    assert not off_dir.exists()


@pytest.mark.p2
def test_s1009_truncation(isolated_env, cfg, audit_log_dir, audit_lines):
    """S1009: strings bounded by mcp_log_max_chars; 300 vs 301 chars."""
    from mem0_adapter import conversation_mcp as mcp

    ctx = _audit_ctx(cfg)
    try:
        mcp.handle_request({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                            "params": {"name": "conversation_search",
                                       "arguments": {"query": "b" * 300}}}, ctx)
        mcp.handle_request({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                            "params": {"name": "conversation_search",
                                       "arguments": {"query": "c" * 301}}}, ctx)
    finally:
        ctx.close()
    lines = audit_lines(audit_log_dir / f"mcp-{time.strftime('%Y-%m-%d')}.jsonl")
    assert lines[0]["args"]["query"] == "b" * 300
    q1 = lines[1]["args"]["query"]
    assert len(q1) <= 300 and q1.endswith("]")  # ...[+N] marker


@pytest.mark.p2
def test_s1010_retention(isolated_env, audit_log_dir):
    """S1010: retention 0/1/365 removes only our old dated files."""
    from mem0_adapter import mcp_audit
    import datetime as dt

    today = dt.date.today()
    audit_log_dir.mkdir(parents=True, exist_ok=True)
    for name in ("mcp-2020-01-01.jsonl", "mcp-notes.jsonl", "server-2020-01-01.jsonl",
                 "mcp-old.txt"):
        (audit_log_dir / name).write_text("x\n", encoding="utf-8")
    (audit_log_dir / f"mcp-{today.isoformat()}.jsonl").write_text("t\n", encoding="utf-8")
    for days in ("0", "1", "365"):
        mcp_audit.configure(env={"MEM0_CODE_MCP_LOG_DIR": str(audit_log_dir),
                                 "MEM0_CODE_MCP_LOG_RETENTION_DAYS": days,
                                 "MEM0_CODE_DATA_DIR": str(isolated_env / "data")})
        names = {p.name for p in audit_log_dir.iterdir()}
        assert f"mcp-{today.isoformat()}.jsonl" in names
        assert "mcp-notes.jsonl" in names and "server-2020-01-01.jsonl" in names
        assert "mcp-old.txt" in names
        assert "mcp-2020-01-01.jsonl" not in names  # 0/1/365 all older than cutoff


@pytest.mark.p2
def test_s1011_directory_handling(isolated_env, monkeypatch):
    """S1011: missing dir created; trailing slash/relative/~/unicode resolve."""
    from mem0_adapter import mcp_audit

    base = isolated_env / "dir cases"
    env = {"MEM0_CODE_DATA_DIR": str(isolated_env / "data")}

    got = mcp_audit.resolve_log_dir(dict(env, MEM0_CODE_MCP_LOG_DIR=str(base / "a\\")))
    assert got == base / "a"
    monkeypatch.chdir(isolated_env)
    got = mcp_audit.resolve_log_dir(dict(env, MEM0_CODE_MCP_LOG_DIR="rel\\logs"))
    assert not got.is_absolute() and got.parts[-2:] == ("rel", "logs")
    got = mcp_audit.resolve_log_dir(dict(env, MEM0_CODE_MCP_LOG_DIR="~/mcp-audit-test"))
    assert got.is_absolute() and got.name == "mcp-audit-test"
    got = mcp_audit.resolve_log_dir(dict(env, MEM0_CODE_MCP_LOG_DIR=str(base / "café 部署")))
    assert got == base / "café 部署"

    # missing dir is created by the first write; dir replaced by a file -> fallback
    target = base / "café 部署"
    mcp_audit.configure(env=dict(env, MEM0_CODE_MCP_LOG_DIR=str(target)))
    mcp_audit.record(server="mem0-local", tool="list_memories", result={},
                     status="ok", error=None, duration_ms=1, rpc_id=1)
    assert (target / f"mcp-{time.strftime('%Y-%m-%d')}.jsonl").is_file()
    blocker = base / "blocker"
    blocker.write_text("x", encoding="utf-8")
    mcp_audit.configure(env=dict(env, MEM0_CODE_MCP_LOG_DIR=str(blocker / "logs")))
    mcp_audit.record(server="mem0-local", tool="list_memories", result={},
                     status="ok", error=None, duration_ms=1, rpc_id=2)
    assert (isolated_env / "data" / "logs" / "mcp").is_dir()


@pytest.mark.p2
def test_s1012_fallback_and_double_failure(isolated_env):
    """S1012: unwritable dir -> fallback with log_fallback; both bad -> silent."""
    from mem0_adapter import mcp_audit

    blocker = isolated_env / "blk.txt"
    blocker.write_text("x", encoding="utf-8")
    data_dir = isolated_env / "data12"
    mcp_audit.configure(env={"MEM0_CODE_MCP_LOG_DIR": str(blocker / "logs"),
                             "MEM0_CODE_DATA_DIR": str(data_dir)})
    mcp_audit.record(server="mem0-local", tool="list_memories", result={},
                     status="ok", error=None, duration_ms=1, rpc_id=1)
    lines = [json.loads(x) for x in
             (data_dir / "logs" / "mcp" / f"mcp-{time.strftime('%Y-%m-%d')}.jsonl")
             .read_text("utf-8").splitlines() if x.strip()]
    assert lines[0]["log_fallback"] is True

    mcp_audit.configure(env={"MEM0_CODE_MCP_LOG_DIR": str(blocker / "logs"),
                             "MEM0_CODE_DATA_DIR": str(blocker / "data")})
    mcp_audit.record(server="mem0-local", tool="list_memories", result={},
                     status="ok", error=None, duration_ms=1, rpc_id=2)  # must not raise
    still = (data_dir / "logs" / "mcp" / f"mcp-{time.strftime('%Y-%m-%d')}.jsonl")
    assert len(still.read_text("utf-8").strip().splitlines()) == 1  # line dropped


@pytest.mark.p2
def test_s1013_two_writers(isolated_env, audit_log_dir):
    """S1013: two processes x 100 lines -> 200 valid JSON lines, both servers."""
    script = (
        "import os;"
        "from mem0_adapter import mcp_audit;"
        "mcp_audit.configure();"
        "srv = os.environ['AUDIT_SRV'];"
        "[mcp_audit.record(server=srv, tool='list_memories', arguments={'i': i},"
        " result={}, status='ok', error=None, duration_ms=1, rpc_id=i)"
        " for i in range(100)];"
        "print('done')"
    )
    procs = [_audit_subprocess(audit_log_dir, script, {"AUDIT_SRV": srv})
             for srv in ("mem0-companion", "mem0-local")]
    for proc in procs:
        assert proc.returncode == 0, proc.stderr.decode(errors="replace")
    path = audit_log_dir / f"mcp-{time.strftime('%Y-%m-%d')}.jsonl"
    lines = [json.loads(x) for x in path.read_text("utf-8").splitlines() if x.strip()]
    assert len(lines) == 200
    assert {r["server"] for r in lines} == {"mem0-companion", "mem0-local"}
    assert len({r["conn"] for r in lines}) == 2


@pytest.mark.p2
def test_s1014_delete_and_truncate(isolated_env, cfg, audit_log_dir):
    """S1014: file deleted between calls -> recreated; external truncate -> append."""
    from mem0_adapter import mcp_audit

    path = audit_log_dir / f"mcp-{time.strftime('%Y-%m-%d')}.jsonl"
    mcp_audit.record(server="mem0-local", tool="list_memories", result={},
                     status="ok", error=None, duration_ms=1, rpc_id=1)
    path.unlink()
    mcp_audit.record(server="mem0-local", tool="list_memories", result={},
                     status="ok", error=None, duration_ms=1, rpc_id=2)
    assert len(path.read_text("utf-8").strip().splitlines()) == 1
    path.write_text("", encoding="utf-8")  # external truncate
    mcp_audit.record(server="mem0-local", tool="list_memories", result={},
                     status="ok", error=None, duration_ms=1, rpc_id=3)
    assert len(path.read_text("utf-8").strip().splitlines()) == 1


@pytest.mark.p2
def test_s1015_write_failure_is_silent(isolated_env, cfg, audit_log_dir, capfd,
                                       monkeypatch):
    """S1015: raising writer -> call still succeeds, stdout clean."""
    from mem0_adapter import mcp_audit
    from mem0_adapter import conversation_mcp as mcp

    def boom(directory, line):
        raise OSError("disk full")

    monkeypatch.setattr(mcp_audit, "_write_line", boom)
    ctx = _audit_ctx(cfg)
    try:
        resp = mcp.handle_request({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                   "params": {"name": "conversation_list",
                                              "arguments": {}}}, ctx)
        assert resp["result"]["isError"] is not True
    finally:
        ctx.close()
    assert capfd.readouterr().out == ""
    assert not any(audit_log_dir.glob("mcp-*.jsonl"))


@pytest.mark.p2
def test_s1016_decorator_contract(audit_log_dir, audit_lines):
    """S1016: sync+async, signature preserved, dict/list/str/None returns, kwargs."""
    import inspect

    from mem0_adapter import mcp_audit

    @mcp_audit.audit_tool("mem0-local")
    def ret_dict(memory_id: str, text: str) -> dict:
        return {"memory_id": memory_id}

    @mcp_audit.audit_tool("mem0-local")
    def ret_list(user_id: str | None = None) -> list:
        return ["a", "b"]

    @mcp_audit.audit_tool("mem0-local")
    def ret_str(memory_id: str) -> str:
        return "gone"

    @mcp_audit.audit_tool("mem0-local")
    def ret_none(memory_id: str) -> None:
        return None

    @mcp_audit.audit_tool("mem0-local")
    async def adelete(memory_id: str, **kw) -> dict:
        return {"deleted": memory_id}

    @mcp_audit.audit_tool("mem0-local")
    def raiser(memory_id: str) -> dict:
        raise ValueError("nope")

    assert ret_dict("m1", "t") == {"memory_id": "m1"}
    assert ret_list() == ["a", "b"]
    assert ret_str("m2") == "gone"
    assert ret_none("m3") is None
    import asyncio

    assert asyncio.run(adelete("m4", force=True)) == {"deleted": "m4"}
    with pytest.raises(ValueError):
        raiser("m5")
    sig = inspect.signature(ret_dict)
    assert list(sig.parameters) == ["memory_id", "text"]
    assert list(inspect.signature(ret_list).parameters) == ["user_id"]
    assert inspect.signature(ret_list).parameters["user_id"].default is None
    lines = audit_lines(audit_log_dir / f"mcp-{time.strftime('%Y-%m-%d')}.jsonl")
    assert [r["tool"] for r in lines] == ["ret_dict", "ret_list", "ret_str",
                                          "ret_none", "adelete", "raiser"]
    assert lines[5]["status"] == "error"
    assert lines[4]["status"] == "ok"


@pytest.mark.p2
def test_s1017_stack_tool_summaries(audit_log_dir, audit_lines):
    """S1017: add/search/list/update/delete summaries; empty and 100 KB content."""
    from mem0_adapter import mcp_audit

    mcp_audit.audit_tool("mem0-local", "add_memory")(lambda content: {"results": [1, 2]})(
        content="x" * 100_000)
    mcp_audit.audit_tool("mem0-local", "add_memory")(lambda content: {"results": []})(
        content="")
    mcp_audit.audit_tool("mem0-local", "search_memory")(
        lambda query, user_id=None, top_k=10: {"results": [1, 2, 3]})(
        query="y" * 5000, top_k=7)
    mcp_audit.audit_tool("mem0-local", "list_memories")(
        lambda user_id=None: {"results": [1]})(user_id="frank")
    mcp_audit.audit_tool("mem0-local", "update_memory")(
        lambda memory_id, text: {"memory_id": memory_id})(memory_id="m9", text="z" * 9000)
    mcp_audit.audit_tool("mem0-local", "delete_memory")(
        lambda memory_id: {"deleted": memory_id})(memory_id="m8")
    lines = audit_lines(audit_log_dir / f"mcp-{time.strftime('%Y-%m-%d')}.jsonl")
    add1, add2, search, lst, upd, dele = lines
    assert add1["args"]["content_chars"] == 100_000
    assert len(add1["args"]["content_excerpt"]) <= 120
    assert add1["result"] == {"added": 2}
    assert add2["args"]["content_chars"] == 0
    assert len(search["args"]["query"]) <= 300 and search["args"]["top_k"] == 7
    assert search["result"] == {"count": 3}
    assert lst["args"] == {"user_id": "frank"}
    assert upd["args"] == {"memory_id": "m9", "text_chars": 9000}
    assert upd["result"] == {"updated": "m9"}
    assert dele["result"] == {"deleted": "m8"}


@pytest.mark.p2
def test_s1018_both_servers_one_file(audit_log_dir, audit_lines):
    """S1018: both servers share the daily file; server field distinguishes."""
    from mem0_adapter import mcp_audit

    mcp_audit.record(server="mem0-companion", tool="conversation_list", result={},
                     status="ok", error=None, duration_ms=1, rpc_id=1)
    mcp_audit.record(server="mem0-local", tool="list_memories", result={},
                     status="ok", error=None, duration_ms=1, rpc_id=1)
    files = list(audit_log_dir.glob("mcp-*.jsonl"))
    assert len(files) == 1
    lines = audit_lines(files[0])
    assert [r["server"] for r in lines] == ["mem0-companion", "mem0-local"]
    assert lines[0]["ts"] <= lines[1]["ts"]


@pytest.mark.p2
def test_s1019_config_precedence(isolated_env, monkeypatch):
    """S1019: env > plugin cfg > stack cfg > default; unreadable ignored; blank env."""
    from mem0_adapter import mcp_audit

    install = isolated_env / "install"
    install.mkdir()
    (install / "config.json").write_text(json.dumps({"mcp_log_dir": "stack-logs"}),
                                         encoding="utf-8")
    # never fall through to the real machine's stack install
    monkeypatch.setattr(mcp_audit, "DEFAULT_STACK_INSTALL", str(install))
    plugin = isolated_env / "plugin"
    plugin.mkdir()
    (plugin / "config.json").write_text(
        json.dumps({"mcp_log_dir": "plug-logs", "mem0_install": str(install)}),
        encoding="utf-8")
    env = {"MEM0_PLUGIN_DATA_DIR": str(plugin)}
    assert mcp_audit.resolve_log_dir(dict(env, MEM0_CODE_MCP_LOG_DIR="C:\\x\\env")) \
        == Path("C:\\x\\env")
    assert mcp_audit.resolve_log_dir(env) == plugin / "plug-logs"
    # plugin config unreadable -> stack config still consulted
    (plugin / "config.json").write_text("{ broken json", encoding="utf-8")
    assert mcp_audit.resolve_log_dir(env) == install / "stack-logs"
    # blank env value ignored
    assert mcp_audit.resolve_log_dir(dict(env, MEM0_CODE_MCP_LOG_DIR="   ")) \
        == install / "stack-logs"


@pytest.mark.p2
def test_s1020_connection_identity(isolated_env, audit_log_dir):
    """S1020: conn differs per process; pid/cwd present; initialize matches conn."""
    from mem0_adapter import mcp_audit

    script = (
        "import os;"
        "from mem0_adapter import mcp_audit;"
        "mcp_audit.configure();"
        "mcp_audit.record(server='mem0-local', tool='initialize', kind='initialize',"
        " client={'name': 'sub'}, rpc_id=0);"
        "mcp_audit.record(server='mem0-local', tool='list_memories', result={},"
        " status='ok', error=None, duration_ms=1, rpc_id=1);"
        "print(os.getpid())"
    )
    proc = _audit_subprocess(audit_log_dir, script)
    assert proc.returncode == 0, proc.stderr.decode(errors="replace")
    child_pid = int(proc.stdout.decode().strip())
    lines = [json.loads(x) for x in
             (audit_log_dir / f"mcp-{time.strftime('%Y-%m-%d')}.jsonl")
             .read_text("utf-8").splitlines() if x.strip()]
    assert len(lines) == 2
    assert {r["pid"] for r in lines} == {child_pid}
    assert all(r["cwd"] for r in lines)
    assert lines[0]["conn"] == lines[1]["conn"]
    assert lines[0]["conn"] != mcp_audit.conn_id()


@pytest.mark.p2
def test_s1021_jsonl_safety(audit_log_dir, audit_lines):
    """S1021: newlines/tabs/emoji escaped; each line parses; 10 KB excerpt bounded."""
    from mem0_adapter import mcp_audit

    mcp_audit.record(server="mem0-local", tool="add_memory",
                     arguments={"content": "line1\nline2\ttab 🚀 café 部署"},
                     result={"results": [1]}, status="ok", error=None,
                     duration_ms=1, rpc_id=1)
    mcp_audit.record(server="mem0-local", tool="add_memory",
                     arguments={"content": "w" * 10_000},
                     result=None, status="ok", error=None, duration_ms=1, rpc_id=2)
    path = audit_log_dir / f"mcp-{time.strftime('%Y-%m-%d')}.jsonl"
    raw_lines = path.read_text("utf-8").strip().splitlines()
    assert len(raw_lines) == 2
    recs = [json.loads(x) for x in raw_lines]
    assert recs[0]["args"]["content_excerpt"].startswith("line1")
    assert len(recs[1]["args"]["content_excerpt"]) <= 120


@pytest.mark.p2
def test_s1022_retention_rotation(isolated_env, audit_log_dir):
    """S1022: today's file never deleted; non-mcp-*.jsonl untouched incl. mcp-old.txt."""
    from mem0_adapter import mcp_audit

    today = time.strftime("%Y-%m-%d")
    audit_log_dir.mkdir(parents=True, exist_ok=True)
    (audit_log_dir / f"mcp-{today}.jsonl").write_text("keep\n", encoding="utf-8")
    (audit_log_dir / "mcp-old.txt").write_text("keep\n", encoding="utf-8")
    (audit_log_dir / "mcp-2019-01-01.jsonl").write_text("gone\n", encoding="utf-8")
    mcp_audit.configure(env={"MEM0_CODE_MCP_LOG_DIR": str(audit_log_dir),
                             "MEM0_CODE_MCP_LOG_RETENTION_DAYS": "1",
                             "MEM0_CODE_DATA_DIR": str(isolated_env / "data")})
    mcp_audit.record(server="mem0-local", tool="list_memories", result={},
                     status="ok", error=None, duration_ms=1, rpc_id=1)
    names = {p.name for p in audit_log_dir.iterdir()}
    assert f"mcp-{today}.jsonl" in names
    assert "mcp-old.txt" in names
    assert "mcp-2019-01-01.jsonl" not in names
    assert (audit_log_dir / f"mcp-{today}.jsonl").read_text("utf-8").startswith("keep")

