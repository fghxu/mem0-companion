"""TC-NRM-* — normalizer (adapter\\mem0_adapter\\normalizer.py).

Authority: DESIGN §8 (+ §8.1 injected-span stripping), TEST-PLAN §7.
Bounds come from the vendored constants (DESIGN §8): MAX_COMMAND_CHARS=2000,
MAX_RESULT_CHARS=2500, MAX_EPISODE_CHARS=12000, MAX_EXTRACTION_INPUT_TOKENS=24000.
"""
import json
from pathlib import Path

from mem0_adapter.config import load_config
from mem0_adapter.normalizer import (
    MAX_COMMAND_CHARS,
    MAX_EXTRACTION_INPUT_TOKENS,
    MAX_RESULT_CHARS,
    chunk_messages,
    to_messages,
)

FIX = Path(__file__).resolve().parents[1] / "fixtures"


def cfg(tmp_path, **overrides):
    """Config with optional overrides written to config.json."""
    d = tmp_path / "cfg"
    d.mkdir(exist_ok=True)
    if overrides:
        (d / "config.json").write_text(json.dumps(overrides), encoding="utf-8")
    return load_config(data_dir=d, env={})


def events_from(name):
    return [json.loads(l) for l in (FIX / name).read_text(encoding="utf-8").splitlines() if l.strip()]


def parse_records(tmp_path, name="copilot_basic.jsonl"):
    from mem0_adapter.parsers import copilot_events

    d = tmp_path / "sess"
    d.mkdir(exist_ok=True)
    (d / "events.jsonl").write_bytes((FIX / name).read_bytes())
    return copilot_events.parse(d, 0)


# ---------------------------------------------------------------- TC-NRM-01


def test_nrm_01_role_mapping(tmp_path):
    p = parse_records(tmp_path)
    msgs = to_messages(p.records, cfg(tmp_path))
    roles = [m["role"] for m in msgs]
    assert roles[0] == "user"
    assert "assistant" in roles
    summaries = [m for m in msgs if m["content"].startswith("Turn summary:")]
    assert len(summaries) == 1
    assert "exponential backoff" in summaries[0]["content"]


def test_nrm_01_raw_events_accepted_per_design_9(tmp_path):
    """DESIGN §9 calls to_messages(parsed.events, cfg) — raw events must work too."""
    p = parse_records(tmp_path)
    via_records = to_messages(p.records, cfg(tmp_path))
    via_events = to_messages(p.events, cfg(tmp_path))
    assert [m["content"] for m in via_events] == [m["content"] for m in via_records]


def test_nrm_01_compaction_not_a_message_source(tmp_path):
    """§8 mapping omits compaction; it is archive/checkpoint material only."""
    p = parse_records(tmp_path, "copilot_compaction.jsonl")
    msgs = to_messages(p.records, cfg(tmp_path))
    joined = "\n".join(m["content"] for m in msgs)
    assert "Earlier work established the retry policy" not in joined
    # but the parser still surfaces it (checkpoint copy in step 4)
    assert any(r.kind == "compaction" for r in p.records)


# ---------------------------------------------------------------- TC-NRM-02


def test_nrm_02_tool_args_bounded(tmp_path):
    from mem0_adapter.parsers import copilot_events

    d = tmp_path / "big"
    d.mkdir()
    lines = [
        {"type": "session.start", "data": {"sessionId": "s"}},
        {"type": "tool.execution_start", "data": {"toolCallId": "c1", "toolName": "powershell",
            "arguments": {"command": "y" * 10_000}}},
        {"type": "tool.execution_complete", "data": {"toolCallId": "c1", "success": True,
            "result": {"content": "ok"}}},
    ]
    (d / "events.jsonl").write_text("".join(json.dumps(o) + "\n" for o in lines), encoding="utf-8")
    p = copilot_events.parse(d, 0)
    msgs = to_messages(p.records, cfg(tmp_path))
    tool_msg = next(m for m in msgs if m["content"].startswith("[tool powershell]"))
    assert MAX_COMMAND_CHARS == 2000
    body = tool_msg["content"]
    args_seg = body.split("args: ", 1)[1].split(" ->", 1)[0]
    # args body capped at the vendored bound + a truncation marker
    assert "truncated" in args_seg
    assert len(args_seg) <= MAX_COMMAND_CHARS + 40
    assert "y" * 1900 in args_seg  # kept up to the cap
    assert "y" * (MAX_COMMAND_CHARS + 1) not in args_seg


# ---------------------------------------------------------------- TC-NRM-03


def test_nrm_03_tool_result_bounded(tmp_path):
    from mem0_adapter.parsers import copilot_events

    d = tmp_path / "bigres"
    d.mkdir()
    lines = [
        {"type": "session.start", "data": {"sessionId": "s"}},
        {"type": "tool.execution_start", "data": {"toolCallId": "c1", "toolName": "read",
            "arguments": {"path": "f"}}},
        {"type": "tool.execution_complete", "data": {"toolCallId": "c1", "success": True,
            "result": {"content": "z" * 10_000}}},
    ]
    (d / "events.jsonl").write_text("".join(json.dumps(o) + "\n" for o in lines), encoding="utf-8")
    p = copilot_events.parse(d, 0)
    msgs = to_messages(p.records, cfg(tmp_path))
    tool_msg = next(m for m in msgs if m["content"].startswith("[tool read]"))
    assert MAX_RESULT_CHARS == 2500
    assert "z" * MAX_RESULT_CHARS in tool_msg["content"]
    assert "z" * (MAX_RESULT_CHARS + 1) not in tool_msg["content"]
    assert "truncated" in tool_msg["content"]


# ---------------------------------------------------------------- TC-NRM-04


def test_nrm_04_tool_pair_attached_to_owning_message(tmp_path):
    p = parse_records(tmp_path)
    msgs = to_messages(p.records, cfg(tmp_path))
    owner = next(m for m in msgs if "3-attempt exponential backoff" in m["content"])
    assert "[tool edit]" in owner["content"]
    assert "[tool powershell]" in owner["content"]
    # not emitted as separate standalone messages
    standalone = [m for m in msgs if m["content"].startswith("[tool ")]
    assert standalone == []


# ---------------------------------------------------------------- TC-NRM-05


def test_nrm_05_standalone_tool_message(tmp_path):
    from mem0_adapter.parsers import copilot_events

    d = tmp_path / "orphan"
    d.mkdir()
    lines = [
        {"type": "session.start", "data": {"sessionId": "s"}},
        {"type": "tool.execution_start", "data": {"toolCallId": "c9", "toolName": "grep",
            "arguments": {"pattern": "x"}}},
        {"type": "tool.execution_complete", "data": {"toolCallId": "c9", "success": False,
            "result": {"content": "no match"}, "error": "none"}},
    ]
    (d / "events.jsonl").write_text("".join(json.dumps(o) + "\n" for o in lines), encoding="utf-8")
    p = copilot_events.parse(d, 0)
    msgs = to_messages(p.records, cfg(tmp_path))
    tool_msgs = [m for m in msgs if m["content"].startswith("[tool grep]")]
    assert len(tool_msgs) == 1
    assert tool_msgs[0]["role"] == "assistant"
    assert "-> error" in tool_msgs[0]["content"]
    assert "no match" in tool_msgs[0]["content"]


# ---------------------------------------------------------------- TC-NRM-06


def test_nrm_06_reasoning_excluded_by_default(tmp_path):
    p = parse_records(tmp_path, "copilot_reasoning_injected.jsonl")
    msgs = to_messages(p.records, cfg(tmp_path))
    joined = "\n".join(m["content"] for m in msgs)
    assert "chain of thought" not in joined
    assert "Final answer text here." in joined


def test_nrm_06_reasoning_included_when_flag_enabled(tmp_path):
    p = parse_records(tmp_path, "copilot_reasoning_injected.jsonl")
    msgs = to_messages(p.records, cfg(tmp_path, exclude={"reasoning_text": True}))
    joined = "\n".join(m["content"] for m in msgs)
    assert "chain of thought" in joined


# ---------------------------------------------------------------- TC-NRM-07


def test_nrm_07_tool_results_excluded_by_flag(tmp_path):
    p = parse_records(tmp_path)
    msgs = to_messages(p.records, cfg(tmp_path, exclude={"tool_results": True}))
    joined = "\n".join(m["content"] for m in msgs)
    assert "edited retry.py" not in joined
    assert "<success>" in joined
    assert "<error: exit 1>" in joined


# ---------------------------------------------------------------- TC-NRM-08 / 09


RECALLED = (
    "The Qdrant server listens on 127.0.0.1:6333 and the local LLM on port 3030 "
    "with a four-request concurrency cap, per the verified stack facts."
)


def test_nrm_08_injected_span_stripped(tmp_path):
    p = parse_records(tmp_path, "copilot_reasoning_injected.jsonl")
    msgs = to_messages(p.records, cfg(tmp_path), injected_lines=[RECALLED])
    joined = "\n".join(m["content"] for m in msgs)
    assert RECALLED not in joined
    assert "[mem0-recall elided]" in joined
    assert "Please continue." in joined  # surrounding text kept


def test_nrm_08_short_lines_not_stripped(tmp_path):
    p = parse_records(tmp_path, "copilot_reasoning_injected.jsonl")
    msgs = to_messages(p.records, cfg(tmp_path), injected_lines=["short"])
    joined = "\n".join(m["content"] for m in msgs)
    assert "[mem0-recall elided]" not in joined


def test_nrm_08_disabled_by_exclude_flag(tmp_path):
    p = parse_records(tmp_path, "copilot_reasoning_injected.jsonl")
    msgs = to_messages(p.records, cfg(tmp_path, exclude={"injected_spans": False}),
                       injected_lines=[RECALLED])
    joined = "\n".join(m["content"] for m in msgs)
    assert RECALLED in joined


def test_nrm_09_whitespace_tolerant_matching(tmp_path):
    from mem0_adapter.parsers import copilot_events

    d = tmp_path / "ws"
    d.mkdir()
    messy = ("Please continue.\n"
             "    The Qdrant server   listens on 127.0.0.1:6333 and\n"
             "    the local LLM on port 3030 with a four-request concurrency cap,\n"
             "    per the verified stack facts.\n")
    lines = [
        {"type": "session.start", "data": {"sessionId": "s"}},
        {"type": "user.message", "data": {"content": messy}},
    ]
    (d / "events.jsonl").write_text("".join(json.dumps(o) + "\n" for o in lines), encoding="utf-8")
    p = copilot_events.parse(d, 0)
    msgs = to_messages(p.records, cfg(tmp_path), injected_lines=[RECALLED])
    assert "[mem0-recall elided]" in msgs[0]["content"]
    assert "Please continue." in msgs[0]["content"]


# ---------------------------------------------------------------- TC-NRM-10


def test_nrm_10_chunking_at_turn_boundaries(tmp_path):
    from mem0_adapter.parsers import copilot_events

    d = tmp_path / "many"
    d.mkdir()
    lines = [{"type": "session.start", "data": {"sessionId": "s"}}]
    for i in range(100):
        lines.append({"type": "user.message", "data": {"content": f"q{i} " + "u" * 900}})
        lines.append({"type": "assistant.message", "data": {"content": f"a{i} " + "v" * 900}})
    (d / "events.jsonl").write_text("".join(json.dumps(o) + "\n" for o in lines), encoding="utf-8")
    p = copilot_events.parse(d, 0)
    msgs = to_messages(p.records, cfg(tmp_path))
    batches = chunk_messages(msgs)
    assert len(batches) > 1
    for b in batches:
        est = sum(len(m["content"]) for m in b) // 4
        assert est <= MAX_EXTRACTION_INPUT_TOKENS
    # nothing dropped, order preserved
    flat = [m for b in batches for m in b]
    assert len(flat) == len(msgs)
    assert [m["content"] for m in flat] == [m["content"] for m in msgs]
    # every batch starts at a user turn boundary (no mid-turn split)
    for b in batches:
        assert b[0]["role"] == "user"


def test_nrm_10_single_batch_when_small(tmp_path):
    p = parse_records(tmp_path)
    msgs = to_messages(p.records, cfg(tmp_path))
    assert chunk_messages(msgs) == [msgs]
