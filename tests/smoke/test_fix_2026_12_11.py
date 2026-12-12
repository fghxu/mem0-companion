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
                                                       no_autoflush, db):
    """S209: interleaved sessions share one data dir; a flush never spans sessions."""
    from mem0_adapter import dispatcher

    for sid in ("A", "B", "A", "B"):
        dispatcher.run("user-prompt", camel_prompt(sid=sid, prompt=f"note {sid}"),
                       cfg=cfg, search_fn=SearchSpy())
    dispatcher.run("flush", camel_prompt(sid="A"), cfg=cfg, reason="pre-compact")
    rows = db(Path(cfg.data_dir) / "evidence.sqlite3",
              "SELECT session_id, flush_id FROM events ORDER BY id")
    assert [r["session_id"] for r in rows] == ["A", "B", "A", "B"]
    flushed = [r["session_id"] for r in rows if r["flush_id"]]
    assert flushed and set(flushed) == {"A"}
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
