"""TC-DRM-14 tests (DRM-2.11; DESIGN-DREAM-003 §7.3).

MCP memory-tool results must be elided from extracted transcripts so recalled text
never re-enters memory. `exclude.memory_tool_results` defaults to true; arguments
and the success/error arrow stay rendered; every other tool is untouched.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
for _p in (ROOT / "adapter", ROOT / "adapter" / "core"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

ELIDED = "[mem0 tool result elided]"
BODY = "SECRET RECALLED BODY that must never be extracted"


def _rec(name: str, *, result: str = BODY, success: bool = True, error: str = "",
         arguments=None) -> dict:
    return {
        "tool_call_id": "call-1",
        "tool_name": name,
        "arguments": arguments if arguments is not None else {"query": "qdrant"},
        "success": success,
        "result": result,
        "error": error,
    }


def test_tc_drm_14_elided_constant_value():
    """DRM-2.11: literal elision marker is exactly '[mem0 tool result elided]'."""
    from mem0_adapter import normalizer

    assert normalizer.ELIDED_TOOL_RESULT == ELIDED


@pytest.mark.parametrize("name", [
    "memory_search", "memory_list", "memory_sources",
    "conversation_search", "conversation_open", "conversation_list",
    # prefixed MCP tool names end with the bare name
    "mcp_mem0-companion_memory_search", "mem0-companion-memory_search",
    "mcp_mem0-companion_conversation_open",
    # matching is case-insensitive after lower-casing the tool name
    "MEMORY_SEARCH", "MCP_mem0-companion_MEMORY_LIST",
])
def test_tc_drm_14_memory_tool_result_elided_arguments_kept(make_cfg, name):
    """TC-DRM-14 (DRM-2.11): memory tool result body is replaced; arguments are rendered."""
    from mem0_adapter import normalizer

    cfg = make_cfg()
    line = normalizer._tool_line(_rec(name), cfg)
    assert ELIDED in line
    assert BODY not in line
    assert '"query": "qdrant"' in line
    assert line.startswith(f"[tool {name}] args: ")


@pytest.mark.parametrize("name", [
    "read_file", "run_in_terminal", "memory_add", "memory_update", "memory_delete",
    "memory_search_extra", "conversation_openx", "my_memory_search_more",
])
def test_tc_drm_14_other_tools_unchanged(make_cfg, name):
    """TC-DRM-14: non-matching tool names keep their full result body."""
    from mem0_adapter import normalizer

    cfg = make_cfg()
    assert cfg.exclude["memory_tool_results"] is True  # elision active, this tool still renders
    line = normalizer._tool_line(_rec(name), cfg)
    assert BODY in line
    assert ELIDED not in line


def test_tc_drm_14_success_and_error_arrows_preserved(make_cfg):
    """DRM-2.11: the success/error arrow stays; the result body is elided."""
    from mem0_adapter import normalizer

    cfg = make_cfg()
    ok_line = normalizer._tool_line(_rec("memory_search"), cfg)
    assert ok_line == '[tool memory_search] args: {"query": "qdrant"} -> success result: ' + ELIDED
    err_line = normalizer._tool_line(
        _rec("memory_search", success=False, error="permission denied",
             result="SECRET STACK TRACE"), cfg)
    assert err_line == ('[tool memory_search] args: {"query": "qdrant"} '
                        '-> error (permission denied) result: ' + ELIDED)


def test_tc_drm_14_config_flag_false_disables_elision(make_cfg):
    """DRM-2.11: exclude.memory_tool_results=false restores the full result body."""
    from mem0_adapter import normalizer

    cfg = make_cfg(config_json={"exclude": {"memory_tool_results": False}})
    assert cfg.exclude["memory_tool_results"] is False
    line = normalizer._tool_line(_rec("memory_search"), cfg)
    assert BODY in line
    assert ELIDED not in line
    # existing exclude.tool_results behaviour is untouched
    assert cfg.exclude["tool_results"] is False


def test_drm_2_11_default_config_elides(make_cfg):
    """DRM-2.11: exclude.memory_tool_results defaults to true."""
    cfg = make_cfg()
    assert cfg.exclude["memory_tool_results"] is True
    from mem0_adapter import normalizer

    assert ELIDED in normalizer._tool_line(_rec("memory_sources"), cfg)


def _memory_search_tool_events() -> list[dict]:
    return [
        {"type": "assistant.message", "timestamp": "2026-12-13T10:00:05Z",
         "data": {"content": "Let me search memory.",
                  "toolRequests": [{"toolCallId": "c1", "name": "memory_search"}]}},
        {"type": "tool.execution_start", "timestamp": "2026-12-13T10:00:06Z",
         "data": {"toolCallId": "c1", "toolName": "memory_search",
                  "arguments": {"query": "qdrant crash"}}},
        {"type": "tool.execution_complete", "timestamp": "2026-12-13T10:00:07Z",
         "data": {"toolCallId": "c1", "success": True,
                  "result": {"content": BODY}}},
    ]


def test_tc_drm_14_transcript_tool_result_elided_in_to_messages(make_cfg):
    """TC-DRM-14: a transcript containing a memory_search tool result normalizes elided."""
    from mem0_adapter import normalizer

    cfg = make_cfg()
    messages = normalizer.to_messages(_memory_search_tool_events(), cfg)
    assert len(messages) == 1
    content = messages[0]["content"]
    assert ELIDED in content
    assert BODY not in content
    assert '"query": "qdrant crash"' in content
    assert "[tool memory_search] args:" in content


def test_tc_drm_14_orphan_memory_tool_record_also_elided(make_cfg):
    """DRM-2.11: an orphan tool record (no owning toolRequest) is elided too."""
    from mem0_adapter import normalizer

    cfg = make_cfg()
    events = [ev for ev in _memory_search_tool_events()
              if ev["type"] != "assistant.message"]
    messages = normalizer.to_messages(events, cfg)
    assert len(messages) == 1
    content = messages[0]["content"]
    assert ELIDED in content
    assert BODY not in content
    assert '"query": "qdrant crash"' in content


def test_tc_drm_14_non_memory_tool_transcript_keeps_result(make_cfg):
    """DRM-2.11: a non-memory tool result is rendered in full."""
    from mem0_adapter import normalizer

    cfg = make_cfg()
    assert cfg.exclude["memory_tool_results"] is True
    events = [
        {"type": "assistant.message", "timestamp": "2026-12-13T10:00:05Z",
         "data": {"content": "", "toolRequests": [{"toolCallId": "c2", "name": "read_file"}]}},
        {"type": "tool.execution_start", "timestamp": "2026-12-13T10:00:06Z",
         "data": {"toolCallId": "c2", "toolName": "read_file",
                  "arguments": {"path": "README.md"}}},
        {"type": "tool.execution_complete", "timestamp": "2026-12-13T10:00:07Z",
         "data": {"toolCallId": "c2", "success": True,
                  "result": {"content": "README BODY SHOULD STAY"}}},
    ]
    messages = normalizer.to_messages(events, cfg)
    content = messages[0]["content"]
    assert "README BODY SHOULD STAY" in content
    assert ELIDED not in content
