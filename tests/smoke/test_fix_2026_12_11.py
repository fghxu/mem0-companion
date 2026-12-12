"""Fix 2026-12-11 smoke suite. F1: payload canonicalization (S101-S120).

Cases run the dispatcher in-process (logic, per SMOKE-TESTS §0.3.3) or as a real
subprocess (process boundaries). The LLM is always the FakeMemory seam; every case
lives in a temp HOME with a cleared plugin env; the live trees are guarded by the
session-scoped autouse fixture in conftest.py (S1113).
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest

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
    if "msg" in p and p["msg"] is None:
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
    """S104: camelCase flush --reason pre-compact prepares under sid; pending has both spellings."""
    from mem0_adapter import dispatcher

    dispatcher.run("user-prompt", camel_prompt(prompt="context about to compact"),
                   cfg=cfg, search_fn=SearchSpy())
    dispatcher.run("flush", camel_prompt(prompt="context about to compact"),
                   cfg=cfg, reason="pre-compact")
    rows = db(Path(cfg.data_dir) / "evidence.sqlite3",
              "SELECT session_id, reason, status FROM flushes")
    assert [(r["session_id"], r["reason"], r["status"]) for r in rows] == [
        (SID, "pre-compact", "prepared")]
    pending = list((Path(cfg.data_dir) / "pending").glob("*.json"))
    assert len(pending) == 1
    handoff = json.loads(pending[0].read_text("utf-8"))
    assert handoff["reason"] == "pre-compact"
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
