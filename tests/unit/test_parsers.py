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
