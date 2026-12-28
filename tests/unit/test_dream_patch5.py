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
