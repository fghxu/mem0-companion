"""TC-PAR-* — parser registry + copilot-events + local-chatsessions parsers.

Authority: DESIGN §7.1/§7.2/§7.3, TEST-PLAN §6.
(TC-PAR-05's archive-copy half lands with step 4; here we assert the parser surfaces
the checkpoint reference.)
"""
import json
import shutil
from pathlib import Path

import pytest

from mem0_adapter import parsers

FIX = Path(__file__).resolve().parents[1] / "fixtures"


def session_dir(tmp_path, fixture):
    d = tmp_path / "sess"
    d.mkdir()
    shutil.copy2(FIX / fixture, d / "events.jsonl")
    return d


# ---------------------------------------------------------------- TC-PAR-01


def test_par_01_registry_lookup():
    assert parsers.get_parser("copilot-events") is parsers.copilot_events
    assert parsers.get_parser("local-chatsessions") is parsers.local_chatsessions
    with pytest.raises(KeyError):
        parsers.get_parser("nope")


def test_par_01_parser_ids_and_versions():
    assert parsers.copilot_events.PARSER_ID == "copilot-events"
    assert parsers.copilot_events.PARSER_VERSION == "1"
    assert parsers.local_chatsessions.PARSER_ID == "local-chatsessions"
    assert parsers.local_chatsessions.PARSER_VERSION == "1"


# ---------------------------------------------------------------- TC-PAR-02


def test_par_02_event_mapping_table(tmp_path):
    p = parsers.copilot_events.parse(session_dir(tmp_path, "copilot_basic.jsonl"), 0)
    kinds = [r.kind for r in p.records]
    assert "user" in kinds and "assistant" in kinds and "tool" in kinds
    assert "task_complete" in kinds
    # exactly the two tool pairs, paired
    assert kinds.count("tool") == 2


def test_par_02_compaction_record(tmp_path):
    p = parsers.copilot_events.parse(session_dir(tmp_path, "copilot_compaction.jsonl"), 0)
    comp = [r for r in p.records if r.kind == "compaction"]
    assert len(comp) == 1
    assert comp[0].data["checkpoint_number"] == 2
    assert comp[0].data["checkpoint_path"].endswith("checkpoint-2.md")
    assert "retry policy" in comp[0].data["summary_content"]


# ---------------------------------------------------------------- TC-PAR-03


def test_par_03_tool_pairing_by_call_id(tmp_path):
    p = parsers.copilot_events.parse(session_dir(tmp_path, "copilot_basic.jsonl"), 0)
    tools = {r.data["tool_call_id"]: r.data for r in p.records if r.kind == "tool"}
    assert set(tools) == {"call_A", "call_B"}
    a = tools["call_A"]
    assert a["tool_name"] == "edit"
    assert a["arguments"]["path"] == "retry.py"
    assert a["success"] is True
    assert "edited retry.py" in a["result"]
    assert a["file_edits"][0]["path"] == "retry.py"
    assert a["orphan"] is False
    b = tools["call_B"]
    assert b["success"] is False and b["error"] == "exit 1"


# ---------------------------------------------------------------- TC-PAR-04


def test_par_04_orphan_tool_complete(tmp_path):
    d = tmp_path / "orphan"
    d.mkdir()
    lines = [
        {"type": "session.start", "data": {"sessionId": "s"}},
        {"type": "tool.execution_complete", "data": {"toolCallId": "call_X", "success": True,
            "result": {"content": "done"}}},
    ]
    (d / "events.jsonl").write_text("".join(json.dumps(o) + "\n" for o in lines), encoding="utf-8")
    p = parsers.copilot_events.parse(d, 0)
    tools = [r for r in p.records if r.kind == "tool"]
    assert len(tools) == 1
    assert tools[0].data["orphan"] is True
    assert tools[0].data["tool_call_id"] == "call_X"
    assert tools[0].data["result"] == "done"


# ---------------------------------------------------------------- TC-PAR-06 / 07


def test_par_06_chatsessions_id_and_workspace(tmp_path):
    hash_dir = tmp_path / "6c53ac23"
    cs = hash_dir / "chatSessions"
    cs.mkdir(parents=True)
    shutil.copy2(FIX / "chatsessions_basic.jsonl", cs / "33333333-3333-3333-3333-333333333333.jsonl")
    (hash_dir / "workspace.json").write_text(
        json.dumps({"folder": "file:///c%3A/git/demo-project"}), encoding="utf-8"
    )
    f = cs / "33333333-3333-3333-3333-333333333333.jsonl"
    p = parsers.local_chatsessions.parse(f, 0)
    # session_id provenance = None (exempt, ADR-003); id carried separately
    assert p.session_id is None
    assert p.harness_session_id == "33333333-3333-3333-3333-333333333333"
    assert p.workspace_path == r"c:\git\demo-project"
    kinds = [r.kind for r in p.records]
    assert "user" in kinds and "assistant" in kinds


def test_par_07_chatsessions_missing_workspace_json(tmp_path):
    hash_dir = tmp_path / "nohash"
    cs = hash_dir / "chatSessions"
    cs.mkdir(parents=True)
    shutil.copy2(FIX / "chatsessions_basic.jsonl", cs / "abc.jsonl")
    p = parsers.local_chatsessions.parse(cs / "abc.jsonl", 0)
    assert p.workspace_path is None
    assert p.harness_session_id == "abc"
    assert p.records  # still processed


# ---------------------------------------------------------------- TC-PAR-08


def test_par_08_flexible_record_shape(tmp_path):
    hash_dir = tmp_path / "h"
    cs = hash_dir / "chatSessions"
    cs.mkdir(parents=True)
    shutil.copy2(FIX / "chatsessions_alt.jsonl", cs / "alt.jsonl")
    p = parsers.local_chatsessions.parse(cs / "alt.jsonl", 0)
    kinds = [r.kind for r in p.records]
    assert "user" in kinds and "assistant" in kinds
    user = next(r for r in p.records if r.kind == "user")
    assert user.data["content"] == "alt shape prompt"


# ---------------------------------------------------------------- TC-PAR-09


def test_par_09_parser_version_stamped_on_parsed_session(tmp_path):
    p = parsers.copilot_events.parse(session_dir(tmp_path, "copilot_basic.jsonl"), 0)
    assert p.parser == "copilot-events"
    assert p.parser_version == "1"
    q = parsers.local_chatsessions.parse(
        _write_chats(tmp_path), 0
    )
    assert q.parser == "local-chatsessions" and q.parser_version == "1"


def _write_chats(tmp_path):
    cs = tmp_path / "cs"
    cs.mkdir()
    shutil.copy2(FIX / "chatsessions_basic.jsonl", cs / "z.jsonl")
    return cs / "z.jsonl"


# ---------------------------------------------------------------- TC-PAR-10


def test_par_10_backfill_parser_rejected_for_live():
    from mem0_adapter.parsers import resolve_parser

    assert resolve_parser("copilot-events", origin="live") is parsers.copilot_events
    with pytest.raises(ValueError):
        resolve_parser("local-chatsessions", origin="live")
    # backfill may use either
    assert resolve_parser("local-chatsessions", origin="backfill") is parsers.local_chatsessions


# ---------------------------------------------------------------- TC-PAR-11


def test_par_11_subagent_events_annotated(tmp_path):
    p = parsers.copilot_events.parse(session_dir(tmp_path, "copilot_basic.jsonl"), 0)
    subs = [r for r in p.records if r.kind == "subagent"]
    assert len(subs) == 2
    assert subs[0].data["agent_name"] == "explore"
    assert subs[1].data["duration_ms"] == 1200


# ---------------------------------------------------------------- TC-PAR-12


def test_par_12_forward_tolerance(tmp_path):
    p = parsers.copilot_events.parse(session_dir(tmp_path, "copilot_forward.jsonl"), 0)
    assert p.session_id == "22222222-2222-2222-2222-222222222222"
    assert p.selected_model == "future-model"
    asst = [r for r in p.records if r.kind == "assistant"]
    assert asst and asst[0].data["content"] == "future model output"
    # raw events preserved (unknown fields never dropped)
    assert any("brandNewFieldV2" in json.dumps(e) for e in p.events)


# ---------------------------------------------------------------- plan TC-PAR-07
# (TEST-PLAN 9: the per-line-objects chatsessions fixture yields messages with
#  session_id=None - the local-harness session id is exempt from provenance per
#  ADR-003. The existing test_par_08 covers the {"records": [...]} wrapper shape,
#  which the plan numbers TC-PAR-08; this pins the per-line shape.)


def test_plan_par_07_chatsessions_per_line_objects_session_id_none(tmp_path):
    hash_dir = tmp_path / "h"
    cs = hash_dir / "chatSessions"
    cs.mkdir(parents=True)
    shutil.copy2(FIX / "chatsessions_basic.jsonl", cs / "basic.jsonl")

    p = parsers.local_chatsessions.parse(cs / "basic.jsonl", 0)

    assert p.session_id is None
    kinds = [r.kind for r in p.records]
    assert "user" in kinds and "assistant" in kinds


# ============================ HP-4 / NEW-2: Claude Code 2.1.x + Codex rollout =========

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


def _claude_parser():
    return parsers.get_parser("claude-code-jsonl")


def _codex_parser():
    return parsers.get_parser("codex-jsonl")


def write_claude_21x(path: Path, *, include_disconnected: bool = False) -> Path:
    """Claude Code 2.1.x fixture per TDD §Phase 3 fixture table."""
    lines = [
        {"type": "queue-operation", "operation": "enqueue", "sessionId": "cc-21x",
         "timestamp": "2026-12-16T10:00:00Z"},
        {"type": "user", "uuid": "u1", "parentUuid": None, "sessionId": "cc-21x",
         "timestamp": "2026-12-16T10:00:01Z", "cwd": "/c/git/proj",
         "message": {"role": "user", "content": "first"}},
        {"type": "assistant", "uuid": "a1", "parentUuid": "u1", "sessionId": "cc-21x",
         "timestamp": "2026-12-16T10:00:02Z", "model": "claude-x",
         "message": {"role": "assistant", "content": [{"type": "text", "text": "reply1"}]}},
        {"type": "attachment", "uuid": "att", "parentUuid": "a1", "sessionId": "cc-21x",
         "timestamp": "2026-12-16T10:00:03Z", "attachment": {"type": "file"}},
        {"type": "user", "uuid": "u2", "parentUuid": "a1", "sessionId": "cc-21x",
         "timestamp": "2026-12-16T10:00:04Z",
         "message": {"role": "user", "content": "second"}},
        {"type": "assistant", "uuid": "a2", "parentUuid": "u2", "sessionId": "cc-21x",
         "timestamp": "2026-12-16T10:00:05Z", "model": "claude-x",
         "message": {"role": "assistant", "content": [{"type": "text", "text": "reply2"}]}},
        {"type": "file-history-snapshot", "sessionId": "cc-21x",
         "timestamp": "2026-12-16T10:00:05Z"},
        {"type": "last-prompt", "leafUuid": "a2", "sessionId": "cc-21x",
         "timestamp": "2026-12-16T10:00:05Z"},
        {"type": "atis-latch", "sessionId": "cc-21x", "timestamp": "2026-12-16T10:00:05Z"},
    ]
    if include_disconnected:
        # second disconnected branch inside the same slice: parent before offset
        lines.append({"type": "user", "uuid": "u3", "parentUuid": None,
                      "sessionId": "cc-21x", "timestamp": "2026-12-16T10:00:06Z",
                      "message": {"role": "user", "content": "third"}})
        lines.append({"type": "assistant", "uuid": "a3", "parentUuid": "u3",
                      "sessionId": "cc-21x", "timestamp": "2026-12-16T10:00:07Z",
                      "message": {"role": "assistant",
                                  "content": [{"type": "text", "text": "reply3"}]}})
    # trailing attachment with a uuid and the LATEST timestamp (old anchor bug)
    lines.append({"type": "attachment", "uuid": "tail", "parentUuid": "a2",
                  "sessionId": "cc-21x", "timestamp": "2026-12-16T10:00:09Z",
                  "attachment": {"type": "hook_success"}})
    path.write_text("\n".join(json.dumps(o) for o in lines) + "\n", encoding="utf-8")
    return path


def test_claude_parser_preserves_earliest_session_start(tmp_path):
    """T-PAR-CC-01"""
    p = write_claude_21x(tmp_path / "t.jsonl")
    parsed = _claude_parser().parse(p)
    assert parsed.session_start == "2026-12-16T10:00:00Z"


def test_claude_parser_active_branch_ignores_trailing_non_message_uuid_records(tmp_path):
    """T-PAR-CC-02"""
    p = write_claude_21x(tmp_path / "t.jsonl")
    parsed = _claude_parser().parse(p)
    contents = [r.data.get("content") for r in parsed.records
                if r.kind in ("user", "assistant")]
    assert contents == ["first", "reply1", "second", "reply2"]


def test_claude_parser_uses_last_prompt_leaf_uuid_when_needed(tmp_path):
    """T-PAR-CC-03: latest chain referenced by leafUuid; later non-message uuid
    has an unrelated parent."""
    lines = [
        {"type": "user", "uuid": "u1", "parentUuid": None, "sessionId": "cc-lp",
         "timestamp": "2026-12-16T10:00:01Z",
         "message": {"role": "user", "content": "first"}},
        {"type": "assistant", "uuid": "a1", "parentUuid": "u1", "sessionId": "cc-lp",
         "timestamp": "2026-12-16T10:00:02Z",
         "message": {"role": "assistant", "content": [{"type": "text", "text": "reply1"}]}},
        {"type": "user", "uuid": "u2", "parentUuid": "a1", "sessionId": "cc-lp",
         "timestamp": "2026-12-16T10:00:04Z",
         "message": {"role": "user", "content": "second"}},
        {"type": "assistant", "uuid": "a2", "parentUuid": "u2", "sessionId": "cc-lp",
         "timestamp": "2026-12-16T10:00:05Z",
         "message": {"role": "assistant", "content": [{"type": "text", "text": "reply2"}]}},
        {"type": "last-prompt", "leafUuid": "a2", "sessionId": "cc-lp",
         "timestamp": "2026-12-16T10:00:05Z"},
        # trailing non-message uuid record with an unrelated parent
        {"type": "attachment", "uuid": "tail", "parentUuid": "orphan-root",
         "sessionId": "cc-lp", "timestamp": "2026-12-16T10:00:09Z",
         "attachment": {"type": "hook_success"}},
    ]
    p = tmp_path / "t.jsonl"
    p.write_text("\n".join(json.dumps(o) for o in lines) + "\n", encoding="utf-8")

    parsed = _claude_parser().parse(p)
    contents = [r.data.get("content") for r in parsed.records
                if r.kind in ("user", "assistant")]
    assert contents == ["first", "reply1", "second", "reply2"]


def test_claude_parser_sidechain_nodes_stay_excluded(tmp_path):
    """T-PAR-CC-04"""
    lines = []
    src = write_claude_21x(tmp_path / "src.jsonl").read_text(encoding="utf-8")
    for ln in src.splitlines():
        obj = json.loads(ln)
        if obj.get("uuid") == "u2":
            lines.append(json.dumps({"type": "assistant", "uuid": "side",
                                     "parentUuid": "a1", "sessionId": "cc-21x",
                                     "isSidechain": True,
                                     "timestamp": "2026-12-16T10:00:04Z",
                                     "message": {"role": "assistant",
                                                 "content": [{"type": "text",
                                                              "text": "SIDECHAIN"}]}}))
        lines.append(ln)
    p = tmp_path / "t.jsonl"
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")

    parsed = _claude_parser().parse(p)
    texts = [r.data.get("content") for r in parsed.records]
    assert "SIDECHAIN" not in [t for t in texts if isinstance(t, str)]


def test_claude_parser_start_offset_disconnected_parent_subchains(tmp_path):
    """T-PAR-CC-05"""
    p = tmp_path / "t.jsonl"
    first = [
        {"type": "user", "uuid": "u1", "parentUuid": None, "sessionId": "cc-off",
         "timestamp": "2026-12-16T10:00:01Z",
         "message": {"role": "user", "content": "old-turn"}},
        {"type": "assistant", "uuid": "a1", "parentUuid": "u1", "sessionId": "cc-off",
         "timestamp": "2026-12-16T10:00:02Z",
         "message": {"role": "assistant", "content": [{"type": "text",
                                                       "text": "old-reply"}]}},
    ]
    p.write_text("\n".join(json.dumps(o) for o in first) + "\n", encoding="utf-8")
    offset = p.stat().st_size

    rest = [
        {"type": "user", "uuid": "u2", "parentUuid": "a1", "sessionId": "cc-off",
         "timestamp": "2026-12-16T10:00:04Z",
         "message": {"role": "user", "content": "new-turn"}},
        {"type": "assistant", "uuid": "a2", "parentUuid": "u2", "sessionId": "cc-off",
         "timestamp": "2026-12-16T10:00:05Z",
         "message": {"role": "assistant", "content": [{"type": "text",
                                                       "text": "new-reply"}]}},
        # disconnected branch: parentUuid points before the offset
        {"type": "user", "uuid": "u3", "parentUuid": "a1", "sessionId": "cc-off",
         "timestamp": "2026-12-16T10:00:06Z",
         "message": {"role": "user", "content": "branch-turn"}},
        {"type": "assistant", "uuid": "a3", "parentUuid": "u3", "sessionId": "cc-off",
         "timestamp": "2026-12-16T10:00:07Z",
         "message": {"role": "assistant", "content": [{"type": "text",
                                                       "text": "branch-reply"}]}},
    ]
    with open(p, "a", encoding="utf-8") as fh:
        fh.write("\n".join(json.dumps(o) for o in rest) + "\n")

    parsed = _claude_parser().parse(p, start_offset=offset)
    contents = [r.data.get("content") for r in parsed.records
                if r.kind in ("user", "assistant")]
    assert contents == ["new-turn", "new-reply", "branch-turn", "branch-reply"]


def test_claude_parser_does_not_regress_existing_fixture():
    """T-PAR-CC-06"""
    parsed = _claude_parser().parse(
        FIXTURES / "transcripts" / "claude_code_sample.jsonl")
    assert parsed.session_id == "claude-sess-1"
    assert parsed.session_start == "2026-12-01T10:00:00Z"
    contents = [r.data.get("content") for r in parsed.records
                if r.kind in ("user", "assistant")]
    assert contents == ["We decided to use exponential backoff.",
                        "I will cap it at five seconds.",
                        "Also add jitter."]


def test_codex_parser_keeps_earliest_session_start_and_extracts_meta(tmp_path):
    """T-PAR-CX-01 (NEW-2)"""
    lines = [
        {"type": "session_meta", "timestamp": "2026-12-16T09:00:00Z",
         "payload": {"id": "cx-sess-1", "cwd": "C:\\git\\proj",
                     "originator": "codex_cli_rs"}},
        {"type": "turn_context", "timestamp": "2026-12-16T09:00:05Z",
         "payload": {"cwd": "C:\\git\\proj", "model": "gpt-5-codex"}},
        {"type": "response_item", "timestamp": "2026-12-16T09:00:06Z",
         "payload": {"type": "message", "role": "user",
                     "content": [{"type": "input_text", "text": "hello"}]}},
        {"type": "event_msg", "timestamp": "2026-12-16T09:10:00Z",
         "payload": {"type": "token_count", "info": {"total": 123}}},
    ]
    p = tmp_path / "rollout.jsonl"
    p.write_text("\n".join(json.dumps(o) for o in lines) + "\n", encoding="utf-8")

    parsed = _codex_parser().parse(p)
    assert parsed.session_start == "2026-12-16T09:00:00Z"
    assert parsed.session_id == "cx-sess-1"
    assert parsed.workspace_path == "C:\\git\\proj"
    assert parsed.selected_model == "gpt-5-codex"


def test_codex_parser_flattens_content_blocks_and_inherits_outer_timestamp(tmp_path):
    """T-PAR-CX-02 (NEW-2)"""
    lines = [
        {"type": "response_item", "timestamp": "2026-12-16T09:00:06Z",
         "payload": {"type": "message", "role": "user",
                     "content": [{"type": "input_text", "text": "line one"},
                                 {"type": "input_text", "text": "line two"}]}},
        {"type": "response_item", "timestamp": "2026-12-16T09:00:09Z",
         "payload": {"type": "message", "role": "assistant",
                     "content": [{"type": "output_text", "text": "answer"}]}},
    ]
    p = tmp_path / "rollout.jsonl"
    p.write_text("\n".join(json.dumps(o) for o in lines) + "\n", encoding="utf-8")

    parsed = _codex_parser().parse(p)
    recs = [r for r in parsed.records if r.kind in ("user", "assistant")]
    assert len(recs) == 2
    assert recs[0].data["content"] == "line one\nline two"
    assert "[{" not in recs[0].data["content"]
    assert recs[0].timestamp == "2026-12-16T09:00:06Z"
    assert recs[1].data["content"] == "answer"
    assert recs[1].timestamp == "2026-12-16T09:00:09Z"


def test_codex_parser_existing_fixture_still_parses():
    """T-PAR-CX-02 regression guard."""
    parsed = _codex_parser().parse(
        FIXTURES / "transcripts" / "codex_jsonl_sample.jsonl")
    contents = [r.data.get("content") for r in parsed.records
                if r.kind in ("user", "assistant")]
    assert contents == ["We decided to use exponential backoff.",
                        "I will cap it at five seconds."]


def test_codex_parser_response_item_id_does_not_overwrite_session_meta_id(tmp_path):
    """T-EC-01 (EC-1): session_meta.payload.id is authoritative; response_item
    payload ids (msg_*/fc_*), envelope ids and later top-level ids never
    overwrite it. Direct type="message" lines flatten block-list content, and
    non-dict/null payloads must not raise."""
    lines = [
        {"type": "session_meta", "timestamp": "2026-12-16T09:00:00Z",
         "payload": {"id": "019a2730-real-session-uuid", "cwd": "C:\\git\\proj",
                     "originator": "codex_cli_rs"}},
        {"type": "response_item", "timestamp": "2026-12-16T09:00:05Z",
         "payload": {"type": "message", "id": "msg_12345", "role": "user",
                     "content": [{"type": "input_text", "text": "line one"},
                                 {"type": "input_text", "text": "line two"}]}},
        {"type": "response_item", "timestamp": "2026-12-16T09:00:06Z",
         "payload": {"type": "function_call", "id": "fc_67890", "name": "shell",
                     "arguments": "{\"cmd\":\"ls\"}"}},
        {"type": "response_item", "timestamp": "2026-12-16T09:00:07Z",
         "payload": {"type": "message", "id": "msg_99999", "role": "assistant",
                     "content": [{"type": "output_text", "text": "answer"}]}},
        {"type": "message", "timestamp": "2026-12-16T09:00:08Z",
         "id": "top-after", "role": "user",
         "content": [{"type": "input_text", "text": "direct one"},
                     {"type": "input_text", "text": "direct two"}]},
        {"type": "event_msg", "id": "evt_999",
         "timestamp": "2026-12-16T09:00:09Z",
         "payload": {"type": "token_count", "info": {}}},
        {"type": "response_item", "timestamp": "2026-12-16T09:00:10Z",
         "payload": "oops"},
        {"type": "response_item", "timestamp": "2026-12-16T09:00:11Z",
         "payload": None},
    ]
    p = tmp_path / "rollout.jsonl"
    p.write_text("\n".join(json.dumps(o) for o in lines) + "\n", encoding="utf-8")

    parsed = _codex_parser().parse(p)  # must not raise on non-dict payloads
    assert parsed.session_id == "019a2730-real-session-uuid"
    assert parsed.session_start == "2026-12-16T09:00:00Z"
    assert parsed.workspace_path == "C:\\git\\proj"

    contents = [r.data["content"] for r in parsed.records
                if r.kind in ("user", "assistant")]
    assert contents == ["line one\nline two", "answer", "direct one\ndirect two"]
    for c in contents:
        assert "[{" not in c and "'type'" not in c

    # non-dict payload lines remain as raw evidence
    assert {"type": "response_item", "timestamp": "2026-12-16T09:00:10Z",
            "payload": "oops"} in parsed.events
    assert {"type": "response_item", "timestamp": "2026-12-16T09:00:11Z",
            "payload": None} in parsed.events



def test_claude_parser_captures_leaf_uuid_from_uuidless_last_prompt(tmp_path):
    """T-PAR-CC-03 / HP-4 (A3): a last-prompt line WITHOUT "uuid" still captures
    leafUuid, and _active_branch falls back to it when no message anchor exists."""
    # Direct unit: _active_branch leaf_uuid fallback with anchor=None.
    nodes = {
        "u1": {"type": "user", "uuid": "u1", "parentUuid": None},
        "a1": {"type": "assistant", "uuid": "a1", "parentUuid": "u1"},
        "u2": {"type": "user", "uuid": "u2", "parentUuid": "a1"},
        "a2": {"type": "assistant", "uuid": "a2", "parentUuid": "u2"},
        "a3": {"type": "assistant", "uuid": "a3", "parentUuid": "u1"},
    }
    order = ["u1", "a1", "u2", "a2", "a3"]
    branch = _claude_parser()._active_branch(nodes, order, anchor=None, leaf_uuid="a2")
    assert [n["uuid"] for n in branch] == ["u1", "a1", "u2", "a2"]

    # Parse regression: a last-prompt line with no "uuid" key must still capture
    # leafUuid and hand it to _active_branch.
    lines = [
        {"type": "user", "uuid": "u1", "parentUuid": None, "sessionId": "cc-lp2",
         "timestamp": "2026-12-16T10:00:01Z",
         "message": {"role": "user", "content": "first"}},
        {"type": "assistant", "uuid": "a1", "parentUuid": "u1", "sessionId": "cc-lp2",
         "timestamp": "2026-12-16T10:00:02Z",
         "message": {"role": "assistant", "content": [{"type": "text", "text": "reply1"}]}},
        {"type": "user", "uuid": "u2", "parentUuid": "a1", "sessionId": "cc-lp2",
         "timestamp": "2026-12-16T10:00:04Z",
         "message": {"role": "user", "content": "second"}},
        {"type": "assistant", "uuid": "a2", "parentUuid": "u2", "sessionId": "cc-lp2",
         "timestamp": "2026-12-16T10:00:05Z",
         "message": {"role": "assistant", "content": [{"type": "text", "text": "reply2"}]}},
        {"type": "last-prompt", "leafUuid": "a2", "sessionId": "cc-lp2",
         "timestamp": "2026-12-16T10:00:05Z"},
        # sidechain message AFTER the last-prompt: excluded from the branch, but it
        # would become last_message_uuid if sidechains were (wrongly) counted
        {"type": "user", "uuid": "sc1", "parentUuid": "a2", "sessionId": "cc-lp2",
         "isSidechain": True, "timestamp": "2026-12-16T10:00:06Z",
         "message": {"role": "user", "content": "side"}},
    ]
    p = tmp_path / "t.jsonl"
    p.write_text("\n".join(json.dumps(o) for o in lines) + "\n", encoding="utf-8")

    from mem0_adapter.parsers import claude_code as cc_mod

    seen: dict = {}
    real = cc_mod._active_branch

    def spy(nodes, order, anchor=None, leaf_uuid=None, multi_chain=False):
        seen["anchor"] = anchor
        seen["leaf_uuid"] = leaf_uuid
        return real(nodes, order, anchor=anchor, leaf_uuid=leaf_uuid,
                    multi_chain=multi_chain)

    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(cc_mod, "_active_branch", spy)
    try:
        parsed = cc_mod.parse(p)
    finally:
        monkeypatch.undo()

    assert seen["leaf_uuid"] == "a2"
    contents = [r.data.get("content") for r in parsed.records
                if r.kind in ("user", "assistant")]
    assert contents == ["first", "reply1", "second", "reply2"]
