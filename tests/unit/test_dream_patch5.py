"""PATCH-DREAM-005 regressions: ledger size, rollback order and verification cost."""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
for _p in (ROOT / "adapter", ROOT / "adapter" / "core"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from conftest import FakeMemory, FakeQdrantRest

ARTIFACT_TEXT = "A synthesized technical procedure with enough detail to be stored"
_STAGES = (
    "_screen_deterministic", "_refresh_stale", "_verification", "_recall_verification",
    "_duplicates", "_triage", "_consolidation", "_reflection", "_synthesis",
    "_procedures", "_categories", "_orientation", "_decay", "_wiki",
)


def _snapshot(cfg, count=4, *, vectors=None):
    from mem0_adapter import payload_ops
    from mem0_adapter.dream import collector

    points, tokens, provenance = {}, {}, {}
    for index in range(count):
        memory_id = f"m{index}"
        payload = {
            "user_id": cfg.user_id,
            "data": f"Technical fact {index} recorded with enough operational detail",
            "hash": f"hash-{index}", "updated_at": "2026-01-01T00:00:00Z", "rev": 1,
            "created_at": "2026-01-01T00:00:00Z", "last_seen_at": "2026-01-01T00:00:00Z",
        }
        points[memory_id] = {"id": memory_id, "classification": "atomic", "payload": payload}
        tokens[memory_id] = payload_ops.token(payload)
        provenance[memory_id] = {
            "memory_id": memory_id, "machine_id": cfg.machine_id,
            "session_id": f"session-{memory_id}", "session_start": "2026-01-01T00:00:00Z",
            "created_at": "2026-01-01T00:00:00Z",
        }
    return collector.Snapshot(
        points=points, tokens=tokens, provenance=provenance, vectors=vectors or {},
    )


def _qdrant_for(snapshot):
    qdrant = FakeQdrantRest()
    for memory_id, point in snapshot.points.items():
        qdrant.add_point(memory_id, point["payload"], snapshot.vectors.get(memory_id))
    return qdrant


def _execute_with(monkeypatch, cfg, snapshot, qdrant, builder, run_id="run-p5"):
    from mem0_adapter.dream import runtime

    for name in _STAGES:
        monkeypatch.setattr(runtime, name, lambda *args, **kwargs: None)
    monkeypatch.setattr(runtime, "_screen_deterministic", builder)
    return runtime.execute(cfg, snapshot, run_id=run_id, no_llm=True, qdrant=qdrant)


def _run_row(led, cfg, run_id, *, status="RUNNING", started_at="2026-01-01T00:00:00Z"):
    led.con.execute(
        "INSERT INTO dream_runs(run_id,user_id,trigger,mode,pipeline_version,prompt_version,status,"
        "data_dir,started_at,heartbeat_at) VALUES(?,?,'cli','apply','3.0.0','1',?,?,?,?)",
        (run_id, cfg.user_id, status, str(cfg.data_dir), started_at, started_at),
    )
    led.con.commit()


def _synthesis(run, parents):
    from mem0_adapter.dream import runtime

    proposal = run.add(
        "SYNTHESIS", stage="5", parents=parents, text=ARTIFACT_TEXT,
        categories=["results"], tags=[], confidence=0.8,
    )
    proposal["operations"] = [runtime._insert(
        proposal, run.snapshot, run.cfg, run.run_id, kind="synthesis", text=ARTIFACT_TEXT,
        categories=["results"], tags=[], confidence=0.8,
    )]
    return proposal


# ------------------------------------------------------------------ P5-2


def _overlapping_runs(cfg, led, qdrant, *, old_started="2026-01-01T00:00:00Z", new_started="2026-01-02T00:00:00Z"):
    """Run A wrote decay_factor; the newer run B wrote epistemic_status on the same memory."""
    qdrant.add_point("m1", {
        "user_id": cfg.user_id, "data": "old", "hash": "old", "updated_at": "old", "rev": 3,
        "decay_factor": 0.5, "epistemic_status": "transcript_verified",
    })
    for run_id, started_at, fields in (
        ("old", old_started, {"decay_factor": [1.0, 0.5]}),
        ("new", new_started, {"epistemic_status": [None, "transcript_verified"]}),
    ):
        _run_row(led, cfg, run_id, status="COMPLETED", started_at=started_at)
        led.con.execute(
            "INSERT INTO dream_journal(user_id,run_id,seq,op_type,target_memory_id,fields_json,status) "
            "VALUES(?,?,1,'QDRANT_PATCH','m1',?,'APPLIED')",
            (cfg.user_id, run_id, json.dumps(fields)),
        )
    led.con.commit()


def _run_status(led, run_id):
    return led.con.execute("SELECT status FROM dream_runs WHERE run_id=?", (run_id,)).fetchone()[0]


def test_p5_2_newest_run_rolls_back_over_older_overlapping_run(make_cfg):
    from mem0_adapter import ledger
    from mem0_adapter.dream import committer

    cfg = make_cfg()
    qdrant = FakeQdrantRest()
    led = ledger.open_ledger(cfg)
    try:
        _overlapping_runs(cfg, led, qdrant)
        plan = committer.rollback_run(cfg, led, "new", qdrant=qdrant, dry_run=True)
        assert plan["later_runs"] == []
        result = committer.rollback_run(cfg, led, "new", qdrant=qdrant)
        assert result["status"] == "ROLLED_BACK"
        assert result["conflicts"] == []
        assert qdrant.points["m1"]["epistemic_status"] is None
        assert qdrant.points["m1"]["decay_factor"] == 0.5
        assert _run_status(led, "old") == "COMPLETED"
        assert _run_status(led, "new") == "ROLLED_BACK"
    finally:
        led.close()


def test_p5_2_cascade_rolls_back_newer_then_older_and_terminates(make_cfg):
    from mem0_adapter import ledger
    from mem0_adapter.dream import committer

    cfg = make_cfg()
    qdrant = FakeQdrantRest()
    led = ledger.open_ledger(cfg)
    try:
        _overlapping_runs(cfg, led, qdrant)
        result = committer.rollback_run(cfg, led, "old", qdrant=qdrant, cascade=True)
        assert result["status"] == "ROLLED_BACK"
        assert _run_status(led, "new") == "ROLLED_BACK"
        assert _run_status(led, "old") == "ROLLED_BACK"
        assert qdrant.points["m1"]["decay_factor"] == 1.0
        assert qdrant.points["m1"]["epistemic_status"] is None
        assert qdrant.points["m1"]["rev"] == 5
    finally:
        led.close()


def test_p5_2_cascade_uses_started_at_not_run_id_order(make_cfg, monkeypatch):
    from mem0_adapter import ledger
    from mem0_adapter.dream import committer

    cfg = make_cfg()
    qdrant = FakeQdrantRest()
    qdrant.add_point("m1", {"user_id": cfg.user_id, "data": "old", "hash": "old", "rev": 1})
    led = ledger.open_ledger(cfg)
    try:
        for run_id, started_at in (
            ("old", "2026-01-01T00:00:00Z"),
            ("z-new", "2026-01-02T00:00:00Z"),
            ("a-newest", "2026-01-03T00:00:00Z"),
        ):
            _run_row(led, cfg, run_id, status="COMPLETED", started_at=started_at)
            led.con.execute(
                "INSERT INTO dream_journal(user_id,run_id,seq,op_type,target_memory_id,fields_json,status) "
                "VALUES(?,?,1,'QDRANT_PATCH','m1','{}','APPLIED')",
                (cfg.user_id, run_id),
            )
        led.con.commit()
        original = committer.rollback_run
        order = []

        def recording(cfg, led, run_id, **kwargs):
            if run_id != "old":
                order.append(run_id)
            return original(cfg, led, run_id, **kwargs)

        monkeypatch.setattr(committer, "rollback_run", recording)
        result = recording(cfg, led, "old", qdrant=qdrant, cascade=True)
        assert result["status"] == "ROLLED_BACK"
        assert order == ["a-newest", "z-new"]
    finally:
        led.close()


def test_p5_2_equal_start_times_are_not_later_for_each_other(make_cfg):
    from mem0_adapter import ledger
    from mem0_adapter.dream import committer

    cfg = make_cfg()
    qdrant = FakeQdrantRest()
    led = ledger.open_ledger(cfg)
    try:
        _overlapping_runs(cfg, led, qdrant, old_started="2026-01-01T00:00:00Z", new_started="2026-01-01T00:00:00Z")
        result = committer.rollback_run(cfg, led, "old", qdrant=qdrant)
        assert result["status"] == "ROLLED_BACK"
        assert _run_status(led, "new") == "COMPLETED"
        assert qdrant.points["m1"]["decay_factor"] == 1.0
        assert qdrant.points["m1"]["epistemic_status"] == "transcript_verified"
    finally:
        led.close()


# ------------------------------------------------------------------ P5-3


def _long_transcript(cfg, tmp_path, *, count=40, chars=1500):
    import hashlib

    from conftest import CopilotTranscript

    transcript = CopilotTranscript(tmp_path / "s", "s")
    transcript.turn("earlier question", "earlier answer")
    start = transcript.offset
    for index in range(count):
        transcript.user(f"turn {index:02d} " + "x" * chars)
    end = transcript.offset
    archive = Path(cfg.data_dir) / "archive" / cfg.machine_id / "s" / "events.jsonl"
    archive.parent.mkdir(parents=True, exist_ok=True)
    archive.write_bytes(transcript.bytes)
    return {
        "memory_id": "m1", "machine_id": cfg.machine_id, "session_id": "s",
        "event_range_start": 0, "event_range_end": count - 1,
        "capture_cursor_start": start, "capture_cursor_end": end,
        "capture_span_sha256": hashlib.sha256(transcript.bytes[start:end]).hexdigest(),
        "parser": "copilot-events", "parser_version": "1",
        "archive_path": str(archive.parent),
    }


def test_p5_3_claim_window_is_capped_and_keeps_cited_turns_in_order(make_cfg, tmp_path):
    from mem0_adapter.dream import transcripts

    cfg = make_cfg()
    row = _long_transcript(cfg, tmp_path)
    result = transcripts.slice_for_memory(
        cfg, row, run_tmp=tmp_path / "tmp", tail_chars=3000, cited_turn_ids=[5, 38],
    )
    assert not isinstance(result, transcripts.Unverifiable), result
    claim = result.claim_window
    assert len(claim) <= 6000
    assert "[5] USER: turn 05" in claim
    assert "[38] USER: turn 38" in claim
    assert claim.index("[5] USER:") < claim.index("[38] USER:")
    assert "messages omitted" in claim
    assert claim.count("USER:") <= 4
    assert result.text.startswith(claim)

    uncited = transcripts.slice_for_memory(cfg, row, run_tmp=tmp_path / "tmp2", tail_chars=3000)
    assert len(uncited.claim_window) <= 6000
    assert "[39] USER: turn 39" in uncited.claim_window
    assert "[0] USER: turn 00" not in uncited.claim_window


def test_p5_3_large_claim_cap_reproduces_today_output(make_cfg, tmp_path):
    from mem0_adapter import normalizer
    from mem0_adapter.dream import transcripts
    from mem0_adapter.parsers import get_parser

    cfg = make_cfg(config_json={"dream": {"slice_claim_max_chars": 10**9}})
    row = _long_transcript(cfg, tmp_path)
    run_tmp = tmp_path / "tmp"
    result = transcripts.slice_for_memory(cfg, row, run_tmp=run_tmp, tail_chars=3000)
    assert not isinstance(result, transcripts.Unverifiable), result
    parsed = get_parser("copilot-events").parse(run_tmp / "m1.flush.jsonl", 0)
    messages = normalizer.to_messages(parsed.records or parsed.events, cfg)
    expected, truncated = transcripts._render(messages[:40], 0)
    assert result.claim_window == expected
    assert result.truncated_tool_lines == truncated
    assert "messages omitted" not in result.claim_window


def test_p5_3_runtime_slice_passes_cited_turn_ids_from_payload(make_cfg, monkeypatch):
    from mem0_adapter.dream import runtime, transcripts

    cfg = make_cfg()
    snapshot = _snapshot(cfg)
    snapshot.points["m0"]["payload"]["cited_turn_ids"] = [3, 9]
    seen = {}

    def fake_slice(cfg, row, **kwargs):
        seen.update(kwargs)
        return transcripts.Slice(
            memory_id="m0", session_id="s", text="t", claim_window="t", tail="",
            truncated_tool_lines=set(),
        )

    monkeypatch.setattr(runtime.transcripts, "slice_for_memory", fake_slice)
    runner = runtime._Runner(
        cfg, snapshot, "run-cited", no_llm=True, stages=None, started=time.monotonic(),
        llm_factory=None, memory_factory=None, log=None,
    )
    assert runtime._slice(runner, "m0")["text"] == "t"
    assert seen["cited_turn_ids"] == [3, 9]


def test_p5_3_stage_budget_caps_transcript_verification_and_leaves_room_for_smart(make_cfg, monkeypatch):
    import re

    from mem0_adapter.dream import models, runtime

    cfg = make_cfg(config_json={"dream": {
        "max_input_tokens_per_run": 100000, "max_smart_input_tokens_per_run": 100000,
    }})
    snapshot = _snapshot(cfg, count=100)
    snapshot.verification_queue = [f"m{index}" for index in range(100)]
    monkeypatch.setattr(runtime, "_slice", lambda run, memory_id: {
        "text": "transcript evidence line\n" * 200, "truncated_tool_lines": set(),
        "claim_window": "", "tail": "",
    })
    calls = []

    class Client:
        def call(self, model, **kwargs):
            calls.append(kwargs)
            if model is models.TranscriptVerdict:
                memory_id = re.search(r'"memory_id": "([^"]+)"', kwargs["user"]).group(1)
                parsed = models.TranscriptVerdict(
                    memory_id=memory_id, verdict="UNVERIFIABLE", confidence=0.9,
                    rationale="The transcript does not contain the claim.",
                )
            else:
                parsed = models.OrientationProposal()
            return parsed, parsed.model_dump()

    runner = runtime._Runner(
        cfg, snapshot, "run-budget", no_llm=False, stages=None, started=time.monotonic(),
        llm_factory=lambda tier: Client(), memory_factory=None, log=None,
    )
    runtime._verification(runner)
    assert 0 < len(calls) < 100
    assert runner.budget.stage_used["2B"] <= 50000
    assert {"stage": "2B", "unit": "m99", "error": "token-budget"} in runner.errors
    verified = runner.budget.used["input"]
    result = runner.call(
        "smart", models.OrientationProposal, [{"read_only_pins": {}}],
        "7B", "orientation", prompt_key="7B.orientation",
    )
    assert result is not None
    assert verified < 90000
    assert runner.budget.used["input"] < 90000


@pytest.mark.parametrize("chars,tokens", [
    (34585, 18019), (34749, 18056), (34871, 18153), (9707, 6342), (13401, 7590),
])
def test_p5_3_transcript_estimate_is_within_25_percent_of_measured_usage(chars, tokens):
    from mem0_adapter.dream import llm

    estimate = llm.estimate_input_tokens(chars, "2B.transcript")
    assert estimate >= 0.75 * tokens
    assert llm.estimate_input_tokens(chars, "3.consolidate") == chars // 4


def test_p5_3_transcript_prompt_is_gated_by_the_dense_estimate(make_cfg):
    from mem0_adapter.dream import llm

    budget = llm.TokenBudget(make_cfg(config_json={"dream": {"max_input_tokens_per_run": 10000}}))
    assert budget.allow(20000)
    assert not budget.allow(20000, prompt_key="2B.transcript")


def test_p5_3_config_validates_claim_cap_and_stage_shares(make_cfg):
    from mem0_adapter.config import ConfigError

    cfg = make_cfg()
    assert cfg.dream["slice_claim_max_chars"] == 6000
    assert cfg.dream["stage_budget_share"] == {
        "2B.transcript": 0.30, "2B.recall": 0.10, "7A": 0.10,
    }
    merged = make_cfg(config_json={"dream": {"stage_budget_share": {"3": 0.2}}})
    assert merged.dream["stage_budget_share"] == {"3": 0.2}
    for bad in (
        {"slice_claim_max_chars": 0},
        {"stage_budget_share": {"2B": 1.5}},
        {"stage_budget_share": {"2B": 0}},
        {"stage_budget_share": []},
    ):
        with pytest.raises(ConfigError):
            make_cfg(config_json={"dream": bad})


def test_p5_3_reservation_replaces_estimate_with_real_usage(make_cfg):
    from mem0_adapter.dream import llm

    budget = llm.TokenBudget(make_cfg())
    token = budget.reserve("fast", input_chars=1600, stage="2B", prompt_key="2B.transcript")
    assert budget.used["input"] == 1000
    assert budget.stage_used["2B"] == 1000
    budget.release(token, input_tokens=1800, output_tokens=300)
    assert budget.used == {"input": 1800, "output": 300, "smart_input": 0}
    assert budget.stage_used["2B"] == 1800
    assert budget.reserved == {}


def test_p5_3_failed_call_releases_reservation(make_cfg):
    from mem0_adapter.dream import llm, models, runtime

    cfg = make_cfg()
    snapshot = _snapshot(cfg)
    snapshot.verification_queue = ["m0"]
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(runtime, "_slice", lambda run, memory_id: {
        "text": "evidence", "truncated_tool_lines": set(), "claim_window": "", "tail": "",
    })

    class Client:
        def call(self, model, **kwargs):
            raise RuntimeError("provider failed")

    runner = runtime._Runner(
        cfg, snapshot, "run-failed", no_llm=False, stages=None, started=time.monotonic(),
        llm_factory=lambda tier: Client(), memory_factory=None, log=None,
    )
    try:
        runtime._verification(runner)
        assert runner.budget.used["input"] == 0
        assert runner.budget.stage_used.get("2B", 0) == 0
        assert runner.budget.reserved == {}
    finally:
        monkeypatch.undo()


def test_p5_3_fake_provider_success_settles_reservation(make_cfg):
    from mem0_adapter.dream import llm, models, runtime

    cfg = make_cfg()
    snapshot = _snapshot(cfg)
    snapshot.verification_queue = ["m0"]
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(runtime, "_slice", lambda run, memory_id: {
        "text": "evidence", "truncated_tool_lines": set(), "claim_window": "", "tail": "",
    })

    class Client:
        def call(self, model, **kwargs):
            parsed = models.TranscriptVerdict(
                memory_id="m0", verdict="UNVERIFIABLE", confidence=0.9,
                rationale="The transcript does not contain the claim.",
            )
            return parsed, parsed.model_dump()

    runner = runtime._Runner(
        cfg, snapshot, "run-fake-success", no_llm=False, stages=None, started=time.monotonic(),
        llm_factory=lambda tier: Client(), memory_factory=None, log=None,
    )
    try:
        runtime._verification(runner)
        assert runner.budget.used["input"] > 0
        assert runner.budget.stage_used["2B"] > 0
        assert runner.budget.reserved == {}
    finally:
        monkeypatch.undo()


def test_p5_3_structured_llm_retry_charges_each_attempt(make_cfg):
    from pydantic import BaseModel
    from mem0_adapter.dream import llm

    class Output(BaseModel):
        value: str

    calls = []

    def sender(endpoint, rung, request, schema):
        calls.append(request)
        if len(calls) == 1:
            return {"value": 1}
        structured._last_usage = {"prompt_tokens": 7, "completion_tokens": 3}
        return {"value": "ok"}

    cfg = make_cfg(config_json={"llm_smart": {
        "provider": "openai", "base_url": "http://127.0.0.1:3030/v1",
    }})
    structured = llm.StructuredLLM(cfg, "smart", llm.TokenBudget(cfg), sender=sender)
    result, _ = structured.call(Output, system="system", user="user", stage="3", prompt_key="3.consolidate")
    assert result.value == "ok"
    assert len(calls) == 2
    assert structured.budget.used["input"] == 7
    assert structured.budget.used["output"] == 3
    assert structured.budget.stage_used["3"] == 7
    assert structured.budget.reserved == {}


# ------------------------------------------------------------------ P5-4


def test_p5_4_finish_run_populates_counters_from_summary(make_cfg):
    from mem0_adapter import ledger
    from mem0_adapter.dream import runctl

    cfg = make_cfg()
    led = ledger.open_ledger(cfg)
    try:
        _run_row(led, cfg, "run-counters")
        runctl._finish_run(led, "run-counters", "COMPLETED", {
            "snapshot": {"scanned_count": 17, "evaluated_clusters": [["a", "b"], ["c", "d"]]},
            "proposals": [
                {"proposal_id": "p1", "validation": {"status": "APPLIED"}},
                {"proposal_id": "p2", "validation": {"status": "REJECTED"}},
                {"proposal_id": "p3", "validation": {"status": "VALIDATED"}},
            ],
            "applied": 1,
            "aborted": 1,
        })
        row = led.con.execute(
            "SELECT scanned_count,clusters_evaluated,proposals_created,proposals_applied,proposals_rejected "
            "FROM dream_runs WHERE run_id='run-counters'"
        ).fetchone()
        assert row == (17, 2, 3, 1, 1)
    finally:
        led.close()


def test_p5_4_apply_run_counters_match_proposal_and_journal_tables(make_cfg, monkeypatch):
    from mem0_adapter import ledger
    from mem0_adapter.dream import committer, quiescence, resources, runctl

    cfg = make_cfg(config_json={"dream": {"enabled": True, "mode": "apply"}})
    snapshot = _snapshot(cfg, count=2000)
    snapshot.scanned_count = 2000
    snapshot.evaluated_clusters = [["m0", "m1"]]
    qdrant = _qdrant_for(snapshot)
    monkeypatch.setattr(resources, "apply_process_limits", lambda _: None)
    monkeypatch.setattr(resources, "check", lambda _: None)
    monkeypatch.setattr(quiescence, "check", lambda *args: None)
    monkeypatch.setattr(committer, "reconcile_runs", lambda *args, **kwargs: {"status": "OK"})

    class Collector:
        @staticmethod
        def collect(*args, **kwargs):
            return snapshot

    class Pipeline:
        @staticmethod
        def execute(*args, **kwargs):
            proposal = {
                "proposal_id": "p1", "run_id": kwargs["run_id"], "stage": "8",
                "action_type": "LEDGER_ONLY", "target_memory_id": "m0",
                "fields": {"decay_factor": 0.5}, "validation": {"status": "VALIDATED"},
            }
            operation = {
                "run_id": kwargs["run_id"], "proposal_id": "p1", "stage": "8",
                "op_type": "QDRANT_PATCH", "target_memory_id": "m0",
                "fields": {"decay_factor": 0.5},
                "expected_token": snapshot.tokens["m0"],
                "expected_tokens": {"m0": snapshot.tokens["m0"]}, "parents": [],
            }
            return {
                "proposals": [proposal], "operations": [operation], "errors": [],
                "token_usage": {}, "validation": {"status": "VALIDATED"},
            }

    result = runctl.run(
        cfg, force=True, mode="apply", no_llm=True, qdrant=qdrant,
        collector=Collector, pipeline=Pipeline,
    )
    assert result["status"] == "COMPLETED", result
    led = ledger.open_ledger(cfg)
    try:
        row = led.con.execute(
            "SELECT scanned_count,clusters_evaluated,proposals_created,proposals_applied,proposals_rejected "
            "FROM dream_runs"
        ).fetchone()
        assert row == (2000, 1, 1, 1, 0)
        assert led.con.execute("SELECT COUNT(*) FROM dream_proposals WHERE status='APPLIED'").fetchone()[0] == 1
        assert led.con.execute("SELECT COUNT(*) FROM dream_journal WHERE status='APPLIED'").fetchone()[0] == 1
    finally:
        led.close()


def test_p5_4_direct_commit_updates_run_counters(make_cfg):
    from mem0_adapter import ledger
    from mem0_adapter.dream import committer

    cfg = make_cfg(config_json={"dream": {"enabled": True, "mode": "apply"}})
    qdrant = FakeQdrantRest()
    qdrant.add_point("m1", {
        "user_id": cfg.user_id, "data": "old", "hash": "old", "updated_at": "old", "rev": 1,
    })
    led = ledger.open_ledger(cfg)
    try:
        _run_row(led, cfg, "run-direct")
        from mem0_adapter import payload_ops
        result = committer.commit_operations(cfg, led, [{
            "run_id": "run-direct", "proposal_id": "p1", "op_type": "QDRANT_PATCH",
            "target_memory_id": "m1", "fields": {"epistemic_status": "transcript_verified"},
            "expected_token": payload_ops.token(qdrant.points["m1"]), "parents": [],
        }], qdrant=qdrant)
        assert result["status"] == "COMPLETED", result
        row = led.con.execute(
            "SELECT proposals_created,proposals_applied,proposals_rejected FROM dream_runs WHERE run_id='run-direct'"
        ).fetchone()
        assert row == (1, 1, 0)
    finally:
        led.close()


def test_p5_4_rejected_counter_includes_aborted_journal_rows(make_cfg):
    from mem0_adapter import ledger
    from mem0_adapter.dream import commit_core

    cfg = make_cfg()
    led = ledger.open_ledger(cfg)
    try:
        _run_row(led, cfg, "run-rejected")
        led.con.execute(
            "INSERT INTO dream_proposals(proposal_id,user_id,run_id,stage,action_type,status,"
            "source_memory_ids_json,target_memory_id,proposal_json,created_at) "
            "VALUES('p1',?,'run-rejected','8','LEDGER_ONLY','VALIDATED','[]','m1','{}','2026-01-01')",
            (cfg.user_id,),
        )
        led.con.execute(
            "INSERT INTO dream_journal(user_id,run_id,seq,proposal_id,op_type,target_memory_id,status) "
            "VALUES(?,'run-rejected',1,'p1','QDRANT_PATCH','m1','ABORTED_CAS')",
            (cfg.user_id,),
        )
        led.con.commit()
        commit_core._update_run_counters(led.con, "run-rejected", cfg.user_id)
        row = led.con.execute(
            "SELECT proposals_created,proposals_applied,proposals_rejected FROM dream_runs WHERE run_id='run-rejected'"
        ).fetchone()
        assert row == (1, 0, 1)
    finally:
        led.close()


# ------------------------------------------------------------------ P5-1


def test_p5_1_patch_stores_only_target_and_parent_tokens(make_cfg):
    from mem0_adapter.dream import runtime

    snapshot = _snapshot(make_cfg(), count=2000)
    operation = runtime._patch("m0", {"decay_factor": 0.5}, snapshot, {"parents": ["m1"]})
    assert set(operation["expected_tokens"]) == {"m0", "m1"}
    assert len(json.dumps(operation)) < 2000


def test_p5_1_insert_and_conflict_group_store_small_token_maps(make_cfg):
    from mem0_adapter.dream import models, runtime

    cfg = make_cfg()
    snapshot = _snapshot(
        cfg, count=2000, vectors={"m0": [1.0, 0.0], "m1": [0.9, 0.435889894354]},
    )
    snapshot.clusters = [["m0", "m1"]]
    insert = runtime._insert(
        {"proposal_id": "insert-1", "parents": ["m0", "m1"]}, snapshot, cfg, "run-p5",
        kind="synthesis", text=ARTIFACT_TEXT, categories=["results"], tags=[], confidence=0.8,
    )
    assert set(insert["expected_tokens"]) == {"m0", "m1"}

    class Client:
        def call(self, model, **kwargs):
            parsed = models.ClusterTriage(findings=[models.ClusterFinding(
                type="CONTRADICTION_ERROR", member_ids=["m0", "m1"],
                confidence=0.9, rationale="The records disagree about the port.",
            )])
            return parsed, parsed.model_dump()

    runner = runtime._Runner(
        cfg, snapshot, "run-p5", no_llm=False, stages=None, started=time.monotonic(),
        llm_factory=lambda tier: Client(), memory_factory=None, log=None,
    )
    runtime._triage(runner, set())
    assert [item["target_memory_id"] for item in runner.proposals] == ["m0", "m1"]
    for proposal in runner.proposals:
        operation = proposal["operations"][0]
        assert set(operation["expected_tokens"]) == {proposal["target_memory_id"]}
    assert len(json.dumps(runner.proposals, default=str)) < 3000


def test_p5_1_execute_expands_commit_tokens_but_never_stores_them(make_cfg, monkeypatch):
    cfg = make_cfg()
    snapshot = _snapshot(cfg, count=2000)
    index = {"user_profile": [{"text": "Uses port 6333", "citations": ["m0", "m1", "m2"]}],
             "standing_constraints": [], "active_projects": []}

    def build(run):
        run.add("LEDGER_ONLY", stage="8", target="m0", fields={"decay_factor": 0.5},
                operations=[runtime_patch(run, "m0", {"decay_factor": 0.5})])
        _synthesis(run, ["m0", "m1", "m2"])
        run.add("INDEX_WRITE", stage="7B", target="orientation", source_memory_ids=["m0", "m1", "m2"],
                operations=[{"op_type": "INDEX_WRITE", "target_memory_id": "orientation",
                             "path": str(Path(cfg.shared_dir) / "dream" / "index.json"),
                             "content": json.dumps(index)}])

    result = _execute_with(monkeypatch, cfg, snapshot, _qdrant_for(snapshot), build)
    stored = {op["op_type"]: op for proposal in result["proposals"] for op in proposal["operations"]}
    assert set(stored["QDRANT_PATCH"]["expected_tokens"]) == {"m0"}
    assert set(stored["QDRANT_INSERT"]["expected_tokens"]) == {"m0", "m1", "m2"}
    assert stored["INDEX_WRITE"].get("expected_tokens", {}) == {}
    commit = {op["op_type"]: op for op in result["operations"]}
    assert set(commit["QDRANT_PATCH"]["expected_tokens"]) == {"m0"}
    assert set(commit["QDRANT_INSERT"]["expected_tokens"]) == {"m0", "m1", "m2"}
    assert set(commit["INDEX_WRITE"]["expected_tokens"]) == {"m0", "m1", "m2"}
    assert len(json.dumps(result["proposals"], default=str)) < 20000


def runtime_patch(run, target, fields):
    from mem0_adapter.dream import runtime

    return runtime._patch(target, fields, run.snapshot, {})


def test_p5_1_commit_applies_patch_insert_and_conflict_group(make_cfg, monkeypatch):
    from mem0_adapter import ledger
    from mem0_adapter.dream import committer

    cfg = make_cfg(config_json={"dream": {"enabled": True, "mode": "apply"}})
    snapshot = _snapshot(cfg, count=2000)
    qdrant = _qdrant_for(snapshot)
    group = "conflict-group-1"

    def build(run):
        run.add("LEDGER_ONLY", stage="8", target="m0", fields={"decay_factor": 0.5},
                operations=[runtime_patch(run, "m0", {"decay_factor": 0.5})])
        fields = {"conflict_group_id": group}
        run.add("LEDGER_ONLY", stage="2B", target="m1", fields=fields, operations=[{
            "op_type": "LEDGER_ONLY", "target_memory_id": "m1", "fields": fields,
            "expected_token": run.snapshot.tokens.get("m1") or {},
            "expected_tokens": {key: value for key, value in run.snapshot.tokens.items() if key == "m1"},
            "parents": [], "ledger_after": {"memory_state": {"conflict_group_id": group}},
        }])
        _synthesis(run, ["m0", "m1", "m2"])

    result = _execute_with(monkeypatch, cfg, snapshot, qdrant, build)
    synthesis = next(item for item in result["proposals"] if item["action_type"] == "SYNTHESIS")
    artifact = synthesis["target_memory_id"]
    led = ledger.open_ledger(cfg)
    try:
        _run_row(led, cfg, "run-p5")
        commit = committer.commit_operations(
            cfg, led, result["operations"], qdrant=qdrant, memory_factory=lambda: FakeMemory(qdrant),
        )
        assert commit["status"] == "COMPLETED", commit
        assert commit["applied"] == 3
        assert qdrant.points["m0"]["decay_factor"] == 0.5
        assert qdrant.points["m0"]["rev"] == 2
        assert qdrant.points[artifact]["data"] == ARTIFACT_TEXT
        assert qdrant.points[artifact]["origin"] == "dream"
        assert led.get_state("m1")["conflict_group_id"] == group
        assert led.get_state("m0")["decay_factor"] == 0.5
    finally:
        led.close()


def test_p5_1_cited_index_keeps_citations_and_filters_changed_citation(make_cfg, monkeypatch):
    from mem0_adapter import ledger
    from mem0_adapter.dream import committer

    cfg = make_cfg(config_json={"dream": {"enabled": True, "mode": "apply"}})
    snapshot = _snapshot(cfg, count=2000)
    path = Path(cfg.shared_dir) / "dream" / "index.json"
    index = {"user_profile": [
        {"text": "Uses port 6333", "citations": ["m0", "m1", "m2"]},
        {"text": "Uses port 6334", "citations": ["m0", "m1", "m3"]},
    ], "standing_constraints": [], "active_projects": []}

    def build(run):
        run.add("INDEX_WRITE", stage="7B", target="orientation",
                source_memory_ids=["m0", "m1", "m2", "m3"], operations=[{
                    "op_type": "INDEX_WRITE", "target_memory_id": "orientation",
                    "path": str(path), "content": json.dumps(index)}])

    qdrant = _qdrant_for(snapshot)
    result = _execute_with(monkeypatch, cfg, snapshot, qdrant, build)
    operation = result["operations"][0]
    assert set(operation["expected_tokens"]) == {"m0", "m1", "m2", "m3"}
    led = ledger.open_ledger(cfg)
    try:
        _run_row(led, cfg, "run-p5")
        commit = committer.commit_operations(cfg, led, result["operations"], qdrant=qdrant)
        assert commit["status"] == "COMPLETED", commit
        published = json.loads(path.read_text(encoding="utf-8"))
        assert [item["citations"] for item in published["user_profile"]] == [["m0", "m1", "m2"], ["m0", "m1", "m3"]]
    finally:
        led.close()

    qdrant.points["m2"]["rev"] = 2
    changed = _execute_with(monkeypatch, cfg, snapshot, qdrant, build, run_id="run-p5b")
    assert set(changed["operations"][0]["expected_tokens"]) == {"m0", "m1", "m2", "m3"}
    led = ledger.open_ledger(cfg)
    try:
        _run_row(led, cfg, "run-p5b", started_at="2026-01-02T00:00:00Z")
        commit = committer.commit_operations(cfg, led, changed["operations"], qdrant=qdrant)
        assert commit["status"] == "COMPLETED", commit
        published = json.loads(path.read_text(encoding="utf-8"))
        assert [item["citations"] for item in published["user_profile"]] == [["m0", "m1", "m3"]]
    finally:
        led.close()


def test_p5_1_full_plan_keeps_stored_proposals_and_json_output_small(make_cfg, monkeypatch):
    from datetime import datetime, timezone
    from mem0_adapter import ledger
    from mem0_adapter.dream import committer, quiescence, resources, runctl, runtime

    cfg = make_cfg(config_json={"dream": {"enabled": True, "mode": "plan"}})
    snapshot = _snapshot(cfg, count=2000)
    qdrant = _qdrant_for(snapshot)
    monkeypatch.setattr(resources, "apply_process_limits", lambda _: None)
    monkeypatch.setattr(resources, "check", lambda _: None)
    monkeypatch.setattr(quiescence, "check", lambda *args: None)
    monkeypatch.setattr(committer, "reconcile_runs", lambda *args, **kwargs: {"status": "OK"})
    monkeypatch.setattr(runtime, "datetime", type("DateTime", (datetime,), {
        "now": classmethod(lambda cls, tz=None: datetime(2026, 12, 1, tzinfo=timezone.utc)),
    }))

    class Collector:
        @staticmethod
        def collect(*args, **kwargs):
            return snapshot

    result = runctl.run(cfg, force=True, mode="plan", no_llm=True, qdrant=qdrant, collector=Collector)
    assert result["status"] == "PLANNED", result
    assert len([item for item in result["proposals"] if item["stage"] == "8"]) == 500
    assert len(json.dumps(result, default=str)) < 5 * 1024 * 1024
    led = ledger.open_ledger(cfg)
    try:
        sizes = [len(row[0]) for row in led.con.execute("SELECT proposal_json FROM dream_proposals")]
        assert len(sizes) == len(result["proposals"])
        assert max(sizes) < 2000
    finally:
        led.close()


def test_p5_1_changed_parent_token_still_aborts_insert(make_cfg, monkeypatch):
    from mem0_adapter import ledger
    from mem0_adapter.dream import committer

    cfg = make_cfg(config_json={"dream": {"enabled": True, "mode": "apply"}})
    snapshot = _snapshot(cfg, count=2000)
    qdrant = _qdrant_for(snapshot)
    result = _execute_with(monkeypatch, cfg, snapshot, qdrant, lambda run: _synthesis(run, ["m0", "m1", "m2"]))
    artifact = result["proposals"][0]["target_memory_id"]
    qdrant.points["m1"]["rev"] = 2
    led = ledger.open_ledger(cfg)
    try:
        _run_row(led, cfg, "run-p5")
        commit = committer.commit_operations(
            cfg, led, result["operations"], qdrant=qdrant, memory_factory=lambda: FakeMemory(qdrant),
        )
        assert commit["status"] == "PARTIAL"
        assert commit["aborted"] == 1
        assert artifact not in qdrant.points
    finally:
        led.close()
