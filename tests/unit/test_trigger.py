"""On-demand recall trigger tests (DESIGN §12.3). TC-OND-01, 02, 05, 06.

TC-OND-03 (mem0-local MCP reachable) is a smoke test in tests/smoke; TC-OND-04 (prompt
file installed) is an install-time artifact asserted in step 12 (install.ps1). Here we
cover the matcher boundaries, the custom-phrase override, the no-double-search rule, and
that a triggered search uses the §6.2 output contract.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
for p in (ROOT / "adapter", ROOT / "adapter" / "core"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import memory_core
from mem0_adapter import dispatcher, trigger
from mem0_adapter.config import load_config


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    monkeypatch.setenv("MEM0_CODE_DATA_DIR", str(tmp_path / "data"))
    return load_config(data_dir=tmp_path / "data", env={"MEM0_USER_ID": "smoke-test"})


# ---------------------------------------------------------------- TC-OND-01


def test_ond_01_phrase_boundaries(cfg):
    assert trigger.matches("please recall that decision", cfg)
    assert trigger.matches("research memory on the retry policy", cfg)
    assert trigger.matches("what did we decide about caching", cfg)
    assert trigger.matches("will recall be useful here", cfg)      # word boundary ok
    assert not trigger.matches("this recalls an earlier choice", cfg)  # "recalled"/"recalls" no
    assert not trigger.matches("the recallable option", cfg)


# ---------------------------------------------------------------- TC-OND-02


def test_ond_02_custom_phrase_list_replaces_defaults(tmp_path):
    (tmp_path / "config.json").write_text(
        '{"on_demand_recall": {"enabled": true, "phrases": ["brain lookup"]}}',
        encoding="utf-8",
    )
    cfg = load_config(data_dir=tmp_path, env={})
    assert trigger.matches("do a brain lookup now", cfg)
    assert not trigger.matches("what did we decide", cfg)  # defaults gone


# ---------------------------------------------------------------- TC-OND-05


def test_ond_05_first_prompt_does_not_double_search(cfg, tmp_path, monkeypatch):
    monkeypatch.setenv("MEM0_CODE_DATA_DIR", str(cfg.data_dir))
    store = memory_core.EvidenceStore(Path(cfg.data_dir) / "evidence.sqlite3")
    calls = []

    def spy(store_, repo, sid, query, *, cfg):
        calls.append(query)
        return memory_core.MemorySearchResult(True, 0, 0, [])

    # First prompt that ALSO contains a trigger phrase: exactly one search (length rule).
    payload = {"hook_event_name": "userPromptSubmitted", "session_id": "s-ond-05",
               "cwd": str(Path.cwd()),
               "prompt": "recall what we decided about the retry policy earlier"}
    dispatcher.run("user-prompt", payload, cfg=cfg, store=store, search_fn=spy)
    assert len(calls) == 1, "first prompt must search at most once (no double-search)"
    store.close()


# ---------------------------------------------------------------- T-TRG-TAG-01 (NEW-3)


def test_turn2_explicit_memory_and_hashtag_prompts_trigger_search(cfg):
    prompts = [
        "what is the way to upgrade splunk that in our memory?",
        "what did we save about splunk?",
        "how do we upgrade #splunk",
    ]
    for prompt in prompts:
        assert trigger.should_search(prompt, is_first=False, cfg=cfg), prompt
    # matches() stays strictly config-regex driven: the hashtag prompt must NOT
    # match via trigger.matches (only should_search adds the hashtag rule).
    assert not trigger.matches("how do we upgrade #splunk", cfg)

    cfg.on_demand_recall["enabled"] = False
    cfg._trigger_built = False  # force the regex cache to rebuild
    for prompt in prompts:
        assert not trigger.should_search(prompt, is_first=False, cfg=cfg), prompt
    # First-prompt length rule is untouched by the enabled flag.
    assert trigger.should_search("a long enough first prompt here", is_first=True, cfg=cfg)


# ---------------------------------------------------------------- TC-OND-06


def test_ond_06_trigger_output_uses_contract(cfg, monkeypatch):
    monkeypatch.setenv("MEM0_CODE_DATA_DIR", str(cfg.data_dir))
    store = memory_core.EvidenceStore(Path(cfg.data_dir) / "evidence.sqlite3")
    try:
        sid = "2ad09bbf-1234-5678-9abc-def012345678"
        # pre-seed a prior prompt so this is NOT the first prompt
        memory_core.record_user_prompt(
            store, {"session_id": "s-ond-06", "cwd": str(Path.cwd()),
                    "prompt": "an earlier unrelated question here"}
        )
        mem = {"id": sid, "memory": "We chose Redis for the cache layer.", "score": 0.9,
               "metadata": {"session_id": sid, "project_id": "projX",
                            "session_start": "2026-12-03T00:00:00Z"}}

        def spy(store_, repo, s, query, *, cfg):
            return memory_core.MemorySearchResult(True, 1, 0, [mem])

        payload = {"hook_event_name": "userPromptSubmitted", "session_id": "s-ond-06",
                   "cwd": str(Path.cwd()),
                   "prompt": "what did we decide about the cache layer?"}
        out = dispatcher.run("user-prompt", payload, cfg=cfg, store=store, search_fn=spy)
        assert out and "additionalContext" in out
        ctx = out["additionalContext"]
        assert sid[:8] in ctx
        # DESIGN §6.1: never fabricate a resume command without verified reopen
        # evidence. This memory has no registry row, so the footer must say so.
        assert "copilot --resume" not in ctx
        assert "cannot be reopened" in ctx.lower()
    finally:
        store.close()
