"""TC-TRA-* — transcript reader (adapter\\mem0_adapter\\transcript.py).

Authority: DESIGN §7.1 (reader rules), TEST-PLAN §5.
"""
import json
import time
from pathlib import Path

from mem0_adapter.transcript import read_events

FIX = Path(__file__).resolve().parents[1] / "fixtures"


def write_lines(path, objs, trailing_newline=True):
    text = "".join(json.dumps(o) + "\n" for o in objs)
    if not trailing_newline and text.endswith("\n"):
        text = text[:-1]
    Path(path).write_text(text, encoding="utf-8")
    return Path(path)


# ---------------------------------------------------------------- TC-TRA-01


def test_tra_01_incremental_read(tmp_path):
    p = write_lines(tmp_path / "events.jsonl", [
        {"type": "session.start", "data": {}},
        {"type": "user.message", "data": {"content": "a"}},
        {"type": "assistant.message", "data": {"content": "b"}},
    ])
    events, new_offset, stats = read_events(p, 0)
    assert len(events) == 3
    assert new_offset == p.stat().st_size
    assert stats.lines_read == 3 and stats.lines_skipped == 0
    # offset at EOF -> nothing new
    events2, off2, stats2 = read_events(p, new_offset)
    assert events2 == [] and off2 == new_offset and stats2.lines_read == 0


# ---------------------------------------------------------------- TC-TRA-02


def test_tra_02_partial_trailing_line_deferred(tmp_path):
    p = write_lines(tmp_path / "events.jsonl", [
        {"type": "session.start", "data": {}},
        {"type": "user.message", "data": {"content": "complete"}},
    ])
    # append a partial third line with no trailing newline
    with p.open("a", encoding="utf-8") as fh:
        fh.write('{"type":"assistant.message","data":{"content":"trunc')
    events, new_offset, stats = read_events(p, 0)
    assert len(events) == 2
    assert new_offset == len(p.read_bytes().rsplit(b"\n", 1)[0]) + 1  # at last \n
    # the partial line is not returned
    assert all(e["data"].get("content") != "trunc" for e in events)


# ---------------------------------------------------------------- TC-TRA-03


def test_tra_03_malformed_line_skipped(tmp_path):
    p = tmp_path / "events.jsonl"
    lines = [
        json.dumps({"type": "session.start", "data": {}}),
        "{this is not json",
        json.dumps({"type": "user.message", "data": {"content": "x"}}),
        json.dumps({"type": "assistant.message", "data": {"content": "y"}}),
        json.dumps({"type": "session.task_complete", "data": {"summary": "s"}}),
    ]
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    events, new_offset, stats = read_events(p, 0)
    assert len(events) == 4
    assert stats.lines_skipped == 1
    assert stats.lines_read == 5


# ---------------------------------------------------------------- TC-TRA-04


def test_tra_04_utf8_errors_tolerated(tmp_path):
    p = tmp_path / "events.jsonl"
    raw = b'{"type":"user.message","data":{"content":"ok"}}\n'
    raw += b'{"type":"user.message","data":{"content":"\xff\xfe bad bytes"}}\n'
    p.write_bytes(raw)
    events, new_offset, stats = read_events(p, 0)
    assert stats.lines_read == 2
    # first line parses; second has replacement chars (may or may not parse, must not crash)
    assert any(e["data"].get("content") == "ok" for e in events)


# ---------------------------------------------------------------- TC-TRA-05 / 06 / 07 (parser-level)


def _session_dir(tmp_path, fixture):
    d = tmp_path / "sess"
    d.mkdir()
    (d / "events.jsonl").write_bytes(Path(fixture).read_bytes())
    return d


def test_tra_05_session_start_extraction(tmp_path):
    from mem0_adapter.parsers import copilot_events

    d = _session_dir(tmp_path, FIX / "copilot_basic.jsonl")
    parsed = copilot_events.parse(d, 0)
    assert parsed.session_id == "11111111-1111-1111-1111-111111111111"
    assert parsed.workspace_path == "c:\\git\\demo-project"
    assert parsed.selected_model == "gpt-6-luna"
    assert parsed.session_start == "2026-12-01T10:00:00.000Z"
    assert parsed.producer == "copilot-agent"


def test_tra_06_host_best_effort(tmp_path):
    from mem0_adapter.parsers import copilot_events

    d = _session_dir(tmp_path, FIX / "copilot_basic.jsonl")
    assert copilot_events.parse(d, 0).host == "unknown"  # producer copilot-agent

    mig = tmp_path / "mig"
    mig.mkdir()
    ev = json.loads((FIX / "copilot_basic.jsonl").read_text(encoding="utf-8").splitlines()[0])
    ev["data"]["producer"] = "vscode-copilot-migration"
    (mig / "events.jsonl").write_text(json.dumps(ev) + "\n", encoding="utf-8")
    assert copilot_events.parse(mig, 0).host == "vscode"


def test_tra_07_suspect_threshold(tmp_path):
    from mem0_adapter.parsers import copilot_events

    d = tmp_path / "bad"
    d.mkdir()
    lines = [json.dumps({"type": "session.start", "data": {"sessionId": "s"}})]
    lines += ["not json"] * 6
    lines += [json.dumps({"type": "user.message", "data": {"content": str(i)}}) for i in range(3)]
    (d / "events.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    parsed = copilot_events.parse(d, 0)
    assert parsed.suspect is True
    assert parsed.stats.lines_skipped == 6
    # parse still proceeds on the parsed subset
    assert any(e["type"] == "user.message" for e in parsed.events)


def test_tra_07_below_threshold_not_suspect(tmp_path):
    from mem0_adapter.parsers import copilot_events

    d = _session_dir(tmp_path, FIX / "copilot_basic.jsonl")
    assert copilot_events.parse(d, 0).suspect is False


# ---------------------------------------------------------------- TC-TRA-08 (integration)


def test_tra_08_large_file_cursor(tmp_path):
    p = tmp_path / "big.jsonl"
    filler = "x" * 500
    with p.open("w", encoding="utf-8") as fh:
        for i in range(12000):  # ~6 MB
            fh.write(json.dumps({"type": "user.message", "data": {"content": f"{i} {filler}"}}) + "\n")
    size = p.stat().st_size
    assert size > 5_000_000
    t0 = time.monotonic()
    events, new_offset, stats = read_events(p, 5_000_000)
    dt = time.monotonic() - t0
    assert new_offset == size
    assert 0 < len(events) < 12000  # only the tail
    assert dt < 1.0


# ---------------------------------------------------------------- TC-TRA-09


def test_tra_09_empty_file(tmp_path):
    p = tmp_path / "empty.jsonl"
    p.write_bytes(b"")
    events, new_offset, stats = read_events(p, 0)
    assert events == [] and new_offset == 0 and stats.lines_read == 0


# ---------------------------------------------------------------- TC-TRA-10


def test_tra_10_append_then_read(tmp_path):
    p = tmp_path / "events.jsonl"
    write_lines(p, [
        {"type": "session.start", "data": {"sessionId": "s"}},
        {"type": "user.message", "data": {"content": "one"}},
    ])
    events, off, _ = read_events(p, 0)
    assert len(events) == 2
    with p.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"type": "assistant.message", "data": {"content": "two"}}) + "\n")
        fh.write(json.dumps({"type": "user.message", "data": {"content": "three"}}) + "\n")
    events2, off2, _ = read_events(p, off)
    assert len(events2) == 2
    assert [e["data"]["content"] for e in events2] == ["two", "three"]
    assert off2 == p.stat().st_size


# ---------------------------------------------------------------- plan TC-TRA-06
# (TEST-PLAN 5: partial line -> complete lines only, new_offset at the last \n,
#  and the NEXT call with appended bytes returns only the tail. The existing
#  test_tra_02 asserts the first half and test_tra_10 the append half separately;
#  this pins the two together as one contract, which is what makes a "lost tail"
#  or "duplicated tail" regression visible in a single failure.)


def test_plan_tra_06_partial_line_resume_returns_only_the_tail(tmp_path):
    p = tmp_path / "events.jsonl"
    write_lines(p, [
        {"type": "session.start", "data": {"sessionId": "s"}},
        {"type": "user.message", "data": {"content": "one"}},
    ])
    partial = '{"type":"assistant.message","data":{"content":"tw'
    with p.open("a", encoding="utf-8") as fh:
        fh.write(partial)

    events, off, _stats = read_events(p, 0)
    assert [e["data"].get("content") for e in events if e["type"] != "session.start"] == ["one"]
    assert off == len(p.read_bytes().rsplit(b"\n", 1)[0]) + 1, \
        "cursor must sit at the last newline"

    # complete the line and add another; the next read must see exactly the tail
    with p.open("a", encoding="utf-8") as fh:
        fh.write('o"}}\n')
        fh.write(json.dumps({"type": "user.message", "data": {"content": "three"}}) + "\n")

    events2, off2, _ = read_events(p, off)
    assert [e["data"]["content"] for e in events2] == ["two", "three"]
    assert off2 == p.stat().st_size
