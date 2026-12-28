"""PATCH-DREAM-008 TDD tests: duplicate target inserts must not freeze checkpoints.

These tests pin the contract in
docs/design-and-specs/2016-12-24/patch-dream-008-duplicate-target-insert.md.
Tests that describe the new fix fail until the patch is implemented.
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
for _p in (ROOT / "adapter", ROOT / "adapter" / "core"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from conftest import FakeMemory, FakeQdrantRest, md5


def _cfg(make_cfg, **dream):
    return make_cfg(config_json={"dream": {
        "enabled": True, "mode": "apply",
        "max_input_tokens_per_run": 2_000_000,
        "max_output_tokens_per_run": 2_000_000,
        "max_smart_input_tokens_per_run": 2_000_000,
        **dream,
    }})


def _run_row(cfg, led, run_id="dream-p8", *, started_at="2026-01-01T00:00:00Z"):
    led.con.execute(
        "INSERT INTO dream_runs(run_id,user_id,trigger,mode,pipeline_version,prompt_version,status,"
        "data_dir,started_at,heartbeat_at) VALUES(?,?,'cli','apply','3.0.0','1','COMMITTING',?,?,?)",
        (run_id, cfg.user_id, str(cfg.data_dir), started_at, started_at),
    )
    led.con.commit()


def _proposal_row(led, cfg, proposal_id, run_id="dream-p8", *, action="SYNTHESIS",
                  stage="5", target=""):
    led.con.execute(
        "INSERT INTO dream_proposals(proposal_id,user_id,run_id,stage,action_type,status,"
        "source_memory_ids_json,target_memory_id,proposal_json,created_at) "
        "VALUES(?,?,?,?,?,'VALIDATED','[]',?,'{}','2026-01-01')",
        (proposal_id, cfg.user_id, run_id, stage, action, target),
    )
    led.con.commit()


def _snapshot(cfg, *, artifacts=(("art-1", "Existing synthesis artifact text"),)):
    from mem0_adapter import payload_ops
    from mem0_adapter.dream import collector

    points, tokens, provenance, vectors = {}, {}, {}, {}

    def add(memory_id, payload, classification, *, session=None, vector=None):
        points[memory_id] = {
            "id": memory_id, "classification": classification, "payload": payload,
        }
        tokens[memory_id] = payload_ops.token(payload)
        if session:
            provenance[memory_id] = {
                "memory_id": memory_id, "machine_id": cfg.machine_id,
                "session_id": session, "session_start": "2026-01-01T00:00:00Z",
                "created_at": "2026-01-01T00:00:00Z",
            }
        if vector is not None:
            vectors[memory_id] = vector

    for index, session in enumerate(("s1", "s1", "s2")):
        text = f"Technical parent fact {index} with enough operational detail"
        payload = {
            "user_id": cfg.user_id, "data": text, "hash": md5(text),
            "created_at": "2026-01-01T00:00:00Z", "updated_at": "2026-01-01T00:00:00Z",
            "last_seen_at": "2026-01-01T00:00:00Z", "rev": 1,
        }
        add(f"m{index}", payload, "atomic", session=session)
    for artifact_id, artifact_text in artifacts:
        payload = {
            "user_id": cfg.user_id, "data": artifact_text, "hash": md5(artifact_text),
            "origin": "dream", "host": "dream", "source_agent": "mem0-dream",
            "dream_kind": "synthesis", "dream_state": "active", "archived": False,
            "epistemic_status": "inferred", "category": "synthesized_knowledge",
            "categories": ["synthesized_knowledge", "results"], "confidence": 0.8,
            "created_at": "2026-01-01T00:00:00Z", "updated_at": "2026-01-01T00:00:00Z",
            "first_seen_at": "2026-01-01T00:00:00Z", "last_seen_at": "2026-01-01T00:00:00Z",
            "rev": 1,
        }
        add(artifact_id, payload, "dream", vector=[1.0, 0.0, 0.0, 0.0])
    return collector.Snapshot(
        points=points, tokens=tokens, provenance=provenance, vectors=vectors,
    )


def _qdrant(snapshot):
    qdrant = FakeQdrantRest()
    for memory_id, point in snapshot.points.items():
        qdrant.add_point(memory_id, point["payload"], snapshot.vectors.get(memory_id))
    return qdrant


def _insert_op(cfg, snapshot, run_id, proposal_id, *, target="art-1", text=None,
               confidence=0.8, stage="5", update=True, parents=("m0", "m1", "m2")):
    from mem0_adapter.dream import runtime

    proposal = {"proposal_id": proposal_id, "parents": list(parents)}
    if update:
        proposal["update_artifact_id"] = target
        proposal["target_memory_id"] = target
    operation = runtime._insert(
        proposal, snapshot, cfg, run_id, kind="synthesis", text=text or proposal_id,
        categories=["results"], tags=[], confidence=confidence,
    )
    return {
        **operation,
        "proposal_id": proposal_id,
        "run_id": run_id,
        "stage": stage,
        "atomic_group": proposal_id,
        "confidence": confidence,
        "cited_memory_ids": [],
    }


def _bare_insert(proposal_id, *, target="art-1", stage="5", confidence=0.8, group=None):
    return {
        "proposal_id": proposal_id, "run_id": "dream-p8", "stage": stage,
        "op_type": "QDRANT_INSERT", "target_memory_id": target,
        "atomic_group": group or proposal_id, "confidence": confidence,
        "insert_payload": {"data": proposal_id},
    }


def _bare_patch(proposal_id, target, fields, *, stage="5", confidence=0.5, group=None):
    return {
        "proposal_id": proposal_id, "run_id": "dream-p8", "stage": stage,
        "op_type": "QDRANT_PATCH", "target_memory_id": target,
        "atomic_group": group or proposal_id, "confidence": confidence,
        "fields": fields,
    }


class _Embedding:
    def embed(self, text, action="add"):
        return [1.0, 0.0, 0.0, 0.0]


class _StubMemory:
    def __init__(self):
        self.embedding_model = _Embedding()


class _StubLLM:
    def __init__(self, responses):
        self.responses = list(responses)

    def call(self, model, **kwargs):
        parsed = self.responses.pop(0)
        return parsed, parsed.model_dump()


def _add_memo(runner, text, confidence):
    proposal = runner.add(
        "MEMO", stage="4", parents=["m0", "m1", "m2"], text=text,
        memo_kind="pattern", theme="repeated theme", confidence=confidence,
    )
    runner.memos.append(proposal)
    return proposal


def test_p8_1_duplicate_target_inserts_keep_highest_confidence_and_complete(make_cfg):
    """The incident: two stage-5 refreshes of one artifact end PARTIAL and freeze checkpoints."""
    from mem0_adapter import ledger
    from mem0_adapter.dream import committer

    cfg = _cfg(make_cfg)
    snapshot = _snapshot(cfg)
    q = _qdrant(snapshot)
    weak_text = "Weak duplicate synthesis text for the same artifact"
    strong_text = "Strong duplicate synthesis text for the same artifact"
    weak = _insert_op(cfg, snapshot, "dream-p8", "p-weak", text=weak_text, confidence=0.71)
    strong = _insert_op(cfg, snapshot, "dream-p8", "p-strong", text=strong_text, confidence=0.92)
    led = ledger.open_ledger(cfg)
    try:
        _run_row(cfg, led)
        _proposal_row(led, cfg, "p-weak", "dream-p8")
        _proposal_row(led, cfg, "p-strong", "dream-p8")
        result = committer.commit_operations(
            cfg, led, [weak, strong], qdrant=q,
            memory_factory=lambda: FakeMemory(q),
            run_started_at="2026-01-01T00:00:00Z",
        )
        assert result["status"] == "COMPLETED", result
        assert result["mismatches"] == []
        assert result["conflicts"] == []
        assert result.get("deduplicated") == ["p-weak"]
        assert result["applied"] == 1
        journal = led.con.execute(
            "SELECT proposal_id FROM dream_journal WHERE run_id=? ORDER BY seq", ("dream-p8",)
        ).fetchall()
        assert [row[0] for row in journal] == ["p-strong"]
        point = q.points["art-1"]
        assert point["data"] == strong_text
        assert point["hash"] == md5(strong_text)
        assert point["dream_proposal_id"] == "p-strong"
        assert point["rev"] == 2
        states = dict(led.con.execute(
            "SELECT proposal_id,status FROM dream_proposals WHERE run_id=?", ("dream-p8",)
        ).fetchall())
        assert states == {"p-strong": "APPLIED", "p-weak": "REJECTED"}
        weak_row = led.con.execute(
            "SELECT reject_rule,reject_reason FROM dream_proposals WHERE proposal_id='p-weak'"
        ).fetchone()
        assert weak_row == (10, "duplicate-target-insert")
        checkpoint = led.con.execute(
            "SELECT last_run_id,total_runs FROM dream_checkpoints WHERE user_id=?", (cfg.user_id,)
        ).fetchone()
        assert checkpoint == ("dream-p8", 1)
    finally:
        led.close()


def test_p8_2_duplicate_target_insert_prefers_earlier_stage():
    from mem0_adapter.dream import commit_core

    late = _bare_insert("p-late", stage="5", confidence=0.95)
    early = _bare_insert("p-early", stage="3", confidence=0.55)
    accepted, rejected = commit_core._coalesce_plan([late, early])
    assert [item["proposal_id"] for item in accepted] == ["p-early"]
    assert [item["proposal_id"] for item in rejected] == ["p-late"]
    assert rejected[0]["validation"]["reject_rule"] == 10
    assert rejected[0]["validation"]["reject_reason"] == "duplicate-target-insert"
    assert rejected[0]["non_blocking"] is True


def test_p8_3_duplicate_target_insert_tie_breaks_by_proposal_id():
    from mem0_adapter.dream import commit_core

    later = _bare_insert("p-b", stage="5", confidence=0.8)
    earlier = _bare_insert("p-a", stage="5", confidence=0.8)
    accepted, rejected = commit_core._coalesce_plan([later, earlier])
    assert [item["proposal_id"] for item in accepted] == ["p-a"]
    assert [item["proposal_id"] for item in rejected] == ["p-b"]
    assert rejected[0]["validation"]["reject_reason"] == "duplicate-target-insert"


def test_p8_4_duplicate_insert_rejects_whole_losing_atomic_group():
    from mem0_adapter.dream import commit_core

    operations = [
        _bare_insert("p-win-insert", confidence=0.9, group="g-win"),
        _bare_patch("p-win-patch", "src-win", {"archived": True}, group="g-win"),
        _bare_insert("p-lose-insert", confidence=0.7, group="g-lose"),
        _bare_patch("p-lose-patch", "src-lose", {"archived": True}, group="g-lose"),
    ]
    accepted, rejected = commit_core._coalesce_plan(operations)
    assert [(item["proposal_id"], item["op_type"]) for item in accepted] == [
        ("p-win-insert", "QDRANT_INSERT"),
        ("p-win-patch", "QDRANT_PATCH"),
    ]
    by_id = {item["proposal_id"]: item for item in rejected}
    assert set(by_id) == {"p-lose-insert", "p-lose-patch"}
    assert by_id["p-lose-insert"]["validation"]["reject_rule"] == 10
    assert by_id["p-lose-insert"]["validation"]["reject_reason"] == "duplicate-target-insert"
    assert by_id["p-lose-insert"]["non_blocking"] is True
    assert by_id["p-lose-patch"]["validation"]["reject_rule"] == 3
    assert by_id["p-lose-patch"]["validation"]["reject_reason"] == "atomic-group-rejected"
    assert by_id["p-lose-patch"]["non_blocking"] is True


def test_p8_5_same_target_insert_and_patch_rejects_insert(make_cfg):
    from mem0_adapter import ledger
    from mem0_adapter.dream import committer

    cfg = _cfg(make_cfg)
    snapshot = _snapshot(cfg)
    q = _qdrant(snapshot)
    insert = _insert_op(
        cfg, snapshot, "dream-p8", "p-synthesis",
        text="Synthesis refresh that must not overwrite a verified patch", confidence=0.9,
    )
    token = snapshot.tokens["art-1"]
    patch = {
        "run_id": "dream-p8", "proposal_id": "p-verify", "atomic_group": "p-verify",
        "stage": "2B", "op_type": "QDRANT_PATCH", "target_memory_id": "art-1",
        "fields": {"epistemic_status": "transcript_verified"},
        "expected_token": token, "expected_tokens": {"art-1": token},
        "parents": [], "cited_memory_ids": [],
    }
    led = ledger.open_ledger(cfg)
    try:
        _run_row(cfg, led)
        _proposal_row(led, cfg, "p-synthesis", "dream-p8", target="art-1")
        _proposal_row(led, cfg, "p-verify", "dream-p8", action="VERIFY", stage="2B", target="art-1")
        result = committer.commit_operations(
            cfg, led, [insert, patch], qdrant=q, memory_factory=lambda: FakeMemory(q),
        )
        assert result["status"] == "COMPLETED", result
        assert result.get("deduplicated") == ["p-synthesis"]
        assert result["applied"] == 1
        point = q.points["art-1"]
        assert point["data"] == "Existing synthesis artifact text"
        assert point["epistemic_status"] == "transcript_verified"
        assert point["rev"] == 2
        journal = led.con.execute(
            "SELECT proposal_id FROM dream_journal WHERE run_id=? ORDER BY seq", ("dream-p8",)
        ).fetchall()
        assert [row[0] for row in journal] == ["p-verify"]
        rejected = led.con.execute(
            "SELECT reject_rule,reject_reason FROM dream_proposals WHERE proposal_id='p-synthesis'"
        ).fetchone()
        assert rejected == (10, "conflicting-target-write")
    finally:
        led.close()


def test_p8_6_distinct_target_inserts_both_apply(make_cfg):
    from mem0_adapter import ledger
    from mem0_adapter.dream import committer

    cfg = _cfg(make_cfg)
    snapshot = _snapshot(cfg)
    q = _qdrant(snapshot)
    first_text = "Distinct synthesis artifact alpha text"
    second_text = "Distinct synthesis artifact beta text"
    first = _insert_op(
        cfg, snapshot, "dream-p8", "p-new-a", text=first_text, confidence=0.8, update=False,
    )
    second = _insert_op(
        cfg, snapshot, "dream-p8", "p-new-b", text=second_text, confidence=0.7, update=False,
    )
    assert first["target_memory_id"] != second["target_memory_id"]
    led = ledger.open_ledger(cfg)
    try:
        _run_row(cfg, led)
        result = committer.commit_operations(
            cfg, led, [first, second], qdrant=q, memory_factory=lambda: FakeMemory(q),
        )
        assert result["status"] == "COMPLETED", result
        assert result["applied"] == 2
        assert result.get("deduplicated", []) == []
        assert q.points[first["target_memory_id"]]["data"] == first_text
        assert q.points[second["target_memory_id"]]["data"] == second_text
    finally:
        led.close()


def test_p8_7_single_refresh_update_still_applies(make_cfg):
    from mem0_adapter import ledger
    from mem0_adapter.dream import committer

    cfg = _cfg(make_cfg)
    snapshot = _snapshot(cfg)
    q = _qdrant(snapshot)
    text = "Single refresh synthesis artifact updated text"
    operation = _insert_op(cfg, snapshot, "dream-p8", "p-single", text=text, confidence=0.8)
    led = ledger.open_ledger(cfg)
    try:
        _run_row(cfg, led)
        result = committer.commit_operations(
            cfg, led, [operation], qdrant=q, memory_factory=lambda: FakeMemory(q),
        )
        assert result["status"] == "COMPLETED", result
        assert result["applied"] == 1
        assert result["mismatches"] == []
        assert result.get("deduplicated", []) == []
        assert q.points["art-1"]["data"] == text
        assert q.points["art-1"]["rev"] == 2
        artifact = led.get_artifact(cfg.user_id, "art-1")
        assert artifact["dream_proposal_id"] == "p-single"
        assert artifact["text_hash"] == md5(text)
    finally:
        led.close()


def test_p8_8_readback_still_detects_real_write_corruption(make_cfg):
    from mem0_adapter import ledger
    from mem0_adapter.dream import committer

    cfg = _cfg(make_cfg)
    snapshot = _snapshot(cfg)
    q = _qdrant(snapshot)
    text = "Refresh text whose stored copy will be corrupted"
    operation = _insert_op(cfg, snapshot, "dream-p8", "p-corrupt", text=text, confidence=0.8)
    memory = FakeMemory(q)
    original_insert = memory.vector_store.insert

    def corrupt(vectors, payloads, ids):
        for payload in payloads:
            payload["data"] = str(payload.get("data") or "")[:8]
            payload["hash"] = md5(payload["data"])
        return original_insert(vectors, payloads, ids)

    memory.vector_store.insert = corrupt
    led = ledger.open_ledger(cfg)
    try:
        _run_row(cfg, led)
        result = committer.commit_operations(
            cfg, led, [operation], qdrant=q, memory_factory=lambda: memory,
        )
        assert result["status"] == "PARTIAL"
        assert result["mismatches"] == ["art-1"]
    finally:
        led.close()


def test_p8_9_synthesis_claims_at_most_one_refresh_per_artifact(make_cfg):
    from mem0_adapter.dream import models, runtime

    cfg = _cfg(make_cfg)
    snapshot = _snapshot(cfg)
    first_text = "First synthesis text matching the existing artifact"
    second_text = "Second synthesis text matching the existing artifact"
    client = _StubLLM([
        models.SynthesisProposal(
            theme="first", text=first_text, supporting_ids=["m0", "m1", "m2"],
            domain_category="results", tags=[], confidence=0.9,
        ),
        models.SynthesisProposal(
            theme="second", text=second_text, supporting_ids=["m0", "m1", "m2"],
            domain_category="results", tags=[], confidence=0.7,
        ),
    ])
    events = []
    runner = runtime._Runner(
        cfg, snapshot, "dream-p8", no_llm=False, stages={"5"},
        started=time.monotonic(), llm_factory=lambda tier: client,
        memory_factory=lambda: _StubMemory(),
        log=lambda *args, **kwargs: events.append((args, kwargs)),
    )
    _add_memo(runner, "First recurring pattern memo", 0.9)
    _add_memo(runner, "Second recurring pattern memo", 0.7)
    runtime._synthesis(runner)
    syntheses = [item for item in runner.proposals if item["action_type"] == "SYNTHESIS"]
    assert len(syntheses) == 1
    assert syntheses[0]["text"] == first_text
    assert syntheses[0]["target_memory_id"] == "art-1"
    assert syntheses[0]["update_artifact_id"] == "art-1"
    assert syntheses[0]["operations"][0]["target_memory_id"] == "art-1"
    assert runner.errors == []
    assert any(args and args[0] == "synthesis-target-claimed" for args, _kwargs in events)


def test_p8_10_synthesis_uses_second_matching_artifact_when_first_is_claimed(make_cfg):
    from mem0_adapter.dream import models, runtime

    cfg = _cfg(make_cfg)
    snapshot = _snapshot(cfg, artifacts=(
        ("art-1", "First existing synthesis artifact text"),
        ("art-2", "Second existing synthesis artifact text"),
    ))
    client = _StubLLM([
        models.SynthesisProposal(
            theme="first", text="First synthesis text matching both artifacts",
            supporting_ids=["m0", "m1", "m2"], domain_category="results", tags=[],
            confidence=0.9,
        ),
        models.SynthesisProposal(
            theme="second", text="Second synthesis text matching both artifacts",
            supporting_ids=["m0", "m1", "m2"], domain_category="results", tags=[],
            confidence=0.8,
        ),
    ])
    runner = runtime._Runner(
        cfg, snapshot, "dream-p8", no_llm=False, stages={"5"},
        started=time.monotonic(), llm_factory=lambda tier: client,
        memory_factory=lambda: _StubMemory(), log=None,
    )
    _add_memo(runner, "First recurring pattern memo", 0.9)
    _add_memo(runner, "Second recurring pattern memo", 0.8)
    runtime._synthesis(runner)
    syntheses = [item for item in runner.proposals if item["action_type"] == "SYNTHESIS"]
    assert len(syntheses) == 2
    assert {item["target_memory_id"] for item in syntheses} == {"art-1", "art-2"}
    assert len({item["update_artifact_id"] for item in syntheses}) == 2


def test_p8_11_field_conflict_still_marks_run_partial(make_cfg):
    from mem0_adapter import ledger, payload_ops
    from mem0_adapter.dream import commit_core, committer

    cfg = _cfg(make_cfg)
    q = FakeQdrantRest()
    payload = {
        "user_id": cfg.user_id, "data": "live", "hash": "live",
        "updated_at": "2026-01-01T00:00:00Z", "rev": 1,
    }
    q.add_point("m0", payload)
    token = payload_ops.token(payload)
    operations = [
        {
            "run_id": "dream-p8", "proposal_id": "p-first", "atomic_group": "p-first",
            "stage": "2B", "op_type": "QDRANT_PATCH", "target_memory_id": "m0",
            "fields": {"epistemic_status": "transcript_verified"},
            "expected_token": token, "expected_tokens": {"m0": token},
            "parents": [], "cited_memory_ids": [],
        },
        {
            "run_id": "dream-p8", "proposal_id": "p-second", "atomic_group": "p-second",
            "stage": "2C", "op_type": "QDRANT_PATCH", "target_memory_id": "m0",
            "fields": {"epistemic_status": "user_asserted"},
            "expected_token": token, "expected_tokens": {"m0": token},
            "parents": [], "cited_memory_ids": [],
        },
    ]
    _accepted, rejected = commit_core._coalesce_plan(operations)
    assert rejected and not rejected[0].get("non_blocking")
    led = ledger.open_ledger(cfg)
    try:
        _run_row(cfg, led)
        result = committer.commit_operations(cfg, led, operations, qdrant=q)
        assert result["status"] == "PARTIAL"
        assert result["conflicts"] == ["p-second"]
        assert q.points["m0"]["epistemic_status"] == "transcript_verified"
    finally:
        led.close()
