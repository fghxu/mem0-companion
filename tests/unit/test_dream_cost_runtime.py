"""Runtime acceptance tests for the Dream token-cost fix."""
from __future__ import annotations

import json
import time
from pathlib import Path

import pytest
from pydantic import ValidationError

from conftest import FakeQdrantRest, seed_session_row


def _runner(make_cfg, snapshot, client, *, dream=None, events=None):
    from mem0_adapter.dream import runtime

    cfg = make_cfg(config_json={"dream": {"enabled": True, **(dream or {})}})
    return runtime._Runner(
        cfg, snapshot, "run-cost-runtime", no_llm=False, stages=None,
        started=time.monotonic(), llm_factory=lambda _tier: client,
        memory_factory=None,
        log=lambda event, **fields: events.append((event, fields)) if events is not None else None,
    )


def _points():
    from mem0_adapter.dream import collector

    points = {}
    provenance = {}
    for memory_id, session in (("a", "s1"), ("b", "s2"), ("c", "s1"), ("d", "s2")):
        points[memory_id] = {
            "id": memory_id,
            "classification": "atomic",
            "payload": {
                "user_id": "test-user", "data": f"A sufficiently long technical fact for {memory_id}",
                "hash": memory_id, "rev": 1, "categories": [],
            },
        }
        provenance[memory_id] = {
            "session_id": session,
            "created_at": "2026-01-01T00:00:00Z",
            "updated_at": "2026-01-01T00:00:00Z",
        }
    return collector.Snapshot(
        points=points,
        vectors={key: [1.0, 0.0] for key in points},
        exact_vectors={key: [1.0, 0.0] for key in points},
        provenance=provenance,
        clusters=[["a", "b"]],
        cluster_keys={("a", "b"): "cluster-key"},
    )


def test_reflection_reuses_cached_memos_without_stage_5_or_6_calls(make_cfg):
    from mem0_adapter.dream import models, runtime

    class Client:
        def __init__(self):
            self.calls = []

        def call(self, model, **kwargs):
            self.calls.append((model, kwargs))
            raise AssertionError("cached memos must not trigger LLM calls")

    snapshot = _points()
    snapshot.memo_cache["cluster-key"] = [{
        "proposal_id": "memo-cached", "parents": ["a", "b"], "text": "A cached pattern",
        "memo_kind": "pattern", "theme": "theme", "project_id": None, "confidence": 0.8,
        "cluster_key": "cluster-key", "fresh": False, "cached": True,
    }]
    client = Client()
    run = _runner(make_cfg, snapshot, client)
    runtime._reflection(run)
    runtime._synthesis(run)
    runtime._procedures(run)
    assert client.calls == []
    assert run.memo_cache_hits == 1
    assert len(run.memos) == 1
    assert run.proposals == []
    assert run.telemetry()["memo_cache_hits"] == 1


def test_stage_5_and_6_caps_count_attempts_without_partial(make_cfg):
    from mem0_adapter.dream import models, runtime

    class Client:
        def __init__(self):
            self.calls = []

        def call(self, model, **kwargs):
            self.calls.append((model, kwargs))
            if model is models.SynthesisProposal:
                return models.SynthesisProposal(
                    theme="theme", text="A sufficiently long synthesis result",
                    supporting_ids=["a", "b", "c"], domain_category="workflows", confidence=0.8,
                ), {}
            return models.ProcedureProposal(
                title="Procedure", trigger_symptom="trigger", steps=["run the tests"],
                how_verified={"kind": "user_asserted", "memory_id": "a"},
                supporting_ids=["a"], domain_category="workflows", confidence=0.8,
            ), {}

    snapshot = _points()
    run = _runner(make_cfg, snapshot, Client(), dream={
        "max_synthesis_calls_per_run": 1, "max_procedure_calls_per_run": 1,
    })
    for index in range(3):
        run.memos.append({
            "proposal_id": f"memo-{index}", "parents": ["a", "b", "c"],
            "text": f"memo {index}", "memo_kind": "pattern" if index % 2 == 0 else "trap",
            "fresh": True,
        })
    events = []
    run.log = lambda event, **fields: events.append((event, fields))
    runtime._synthesis(run)
    runtime._procedures(run)
    assert len([call for call in run.clients["smart"].calls if call[0] is models.SynthesisProposal]) == 1
    assert len([call for call in run.clients["smart"].calls if call[0] is models.ProcedureProposal]) == 1
    assert len([item for item in run.proposals if item["action_type"] == "SYNTHESIS"]) == 1
    assert len([item for item in run.proposals if item["action_type"] == "PROCEDURE"]) == 1
    assert run.partial is False
    assert sum(
        event == "stage_cap_reached" and fields.get("stage") == "5" for event, fields in events
    ) == 1
    assert sum(
        event == "stage_cap_reached" and fields.get("stage") == "6" for event, fields in events
    ) == 1


def test_procedure_model_enforces_rendered_length_bounds():
    from mem0_adapter.dream import models, reflector

    def proposal(step):
        return {
            "title": "T", "trigger_symptom": "trigger", "steps": [step],
            "how_verified": {"kind": "user_asserted", "memory_id": "a"},
            "supporting_ids": ["a"], "domain_category": "workflows", "confidence": 0.8,
        }

    parsed = models.ProcedureProposal(**proposal("run the tests"))
    assert 15 <= len(reflector.procedure_artifact(None, parsed.model_dump())) <= 1600

    original = reflector.procedure_artifact
    try:
        reflector.procedure_artifact = lambda _cfg, value: value["steps"][0]
        for size in (15, 1600):
            models.ProcedureProposal(**proposal("x" * size))
        for size in (14, 1601):
            with pytest.raises(ValidationError):
                models.ProcedureProposal(**proposal("x" * size))
    finally:
        reflector.procedure_artifact = original


def test_single_rejection_keeps_original_reason(make_cfg):
    from mem0_adapter.dream import models, runtime

    class Client:
        def __init__(self):
            self.last_input_tokens = 10
            self.last_output_tokens = 5

        def call(self, model, **kwargs):
            if model is models.ReflectionBatch:
                return models.ReflectionBatch(memos=[models.ReflectionMemo(
                    kind="trap", theme="testing",
                    statement="Always run the focused test before the suite",
                    supporting_ids=["a", "b"], confidence=0.8,
                )]), {}
            assert model is models.ProcedureProposal
            return models.ProcedureProposal(
                title="Run tests",
                trigger_symptom="A test fails after an edit",
                steps=["Run pytest for the changed module"],
                how_verified={"kind": "transcript", "memory_id": "a", "session_id": "s1",
                              "evidence_quote": "pytest passed"},
                supporting_ids=["a"], domain_category="workflows", confidence=0.8,
            ), {}

    snapshot = _points()
    result = runtime.execute(
        make_cfg(), snapshot, run_id="run-rejection", stages="4,6",
        qdrant=FakeQdrantRest(), llm_factory=lambda _tier: Client(),
    )
    procedures = [item for item in result["proposals"] if item["action_type"] == "PROCEDURE"]
    assert len(procedures) == 1
    validation = procedures[0]["validation"]
    assert validation["status"] == "REJECTED"
    assert validation["reject_reason"] == "unverified-procedure"
    assert "original_reject_reason" not in validation
    assert result["operations"] == []


def test_output_cap_violation_disables_tier_after_three_calls(make_cfg):
    from mem0_adapter.dream import models

    class Client:
        def __init__(self):
            self.calls = 0
            self.last_input_tokens = 10
            self.last_output_tokens = 2000

        def call(self, model, **kwargs):
            self.calls += 1
            return models.OrientationProposal(), {}

    events = []
    run = _runner(make_cfg, _points(), Client(), events=events)
    for index in range(3):
        assert run.call(
            "smart", models.OrientationProposal, [{"text": "record"}], "7B", str(index),
            prompt_key="7B.orientation",
        ) is not None
    assert run.budget.output_cap_violations == 3
    assert run.partial is True
    assert run.call(
        "smart", models.OrientationProposal, [{"text": "record"}], "7B", "after",
        prompt_key="7B.orientation",
    ) is None
    assert run.clients["smart"].calls == 3
    assert any(
        event == "llm_tier_disabled" and fields.get("reason") == "output-cap"
        for event, fields in events
    )


def test_memo_persistence_and_rollback(make_cfg):
    from mem0_adapter import ledger
    from mem0_adapter.dream import committer, runctl

    cfg = make_cfg(config_json={"dream": {"enabled": True, "mode": "apply"}})
    led = ledger.open_ledger(cfg)
    try:
        proposals = [
            {
                "proposal_id": "memo-1", "stage": "4", "action_type": "MEMO",
                "cluster_key": "key", "text": "A durable memo", "parents": ["a", "b"],
                "memo_kind": "pattern", "theme": "theme", "confidence": 0.8,
            },
            {"proposal_id": "bad", "stage": "4", "action_type": "MEMO", "text": "missing key"},
        ]
        runctl._persist_run_memos(led, "run-1", proposals)
        row = led.con.execute(
            "SELECT cluster_key,memo_index,memo_id,run_id,kind,statement,supporting_ids_json "
            "FROM dream_cluster_memos"
        ).fetchone()
        assert row[:6] == ("key", 0, row[2], "run-1", "pattern", "A durable memo")
        assert row[2].startswith("memo:")
        assert json.loads(row[6]) == ["a", "b"]
        assert led.con.execute("SELECT COUNT(*) FROM dream_cluster_memos").fetchone()[0] == 1

        for run_id, started_at in (("run-1", "2026-01-01"), ("run-2", "2026-01-02")):
            led.con.execute(
                "INSERT INTO dream_runs(run_id,user_id,trigger,mode,pipeline_version,prompt_version,status,"
                "data_dir,started_at,heartbeat_at) VALUES(?,?,'cli','apply','3.1.0','2','COMPLETED',?,?,?)",
                (run_id, cfg.user_id, str(cfg.data_dir), started_at, started_at),
            )
            if run_id == "run-2":
                led.con.execute(
                    "INSERT INTO dream_cluster_memos(user_id,cluster_key,memo_index,memo_id,run_id,kind,"
                    "statement,supporting_ids_json,confidence,created_at) VALUES(?,?,0,? ,?,'pattern','memo','[]',0.5,'now')",
                    (cfg.user_id, "key-run-2", "memo-run-2", run_id),
                )
        led.con.commit()
        result = committer.rollback_run(cfg, led, "run-1", qdrant=FakeQdrantRest())
        assert result["status"] == "ROLLED_BACK"
        assert led.con.execute(
            "SELECT run_id FROM dream_cluster_memos ORDER BY run_id"
        ).fetchall() == [("run-2",)]
        result = committer.rollback_run(cfg, led, "run-1", qdrant=FakeQdrantRest(), cascade=True)
        assert result["status"] == "ROLLED_BACK"
        assert led.con.execute(
            "SELECT run_id FROM dream_cluster_memos ORDER BY run_id"
        ).fetchall() == []
        result = committer.rollback_run(cfg, led, "run-2", qdrant=FakeQdrantRest(), cascade=True)
        assert result["status"] == "ROLLED_BACK"
        assert led.con.execute("SELECT COUNT(*) FROM dream_cluster_memos").fetchone()[0] == 0
    finally:
        led.close()


def test_no_llm_collection_bypasses_existing_cluster_cache(make_cfg):
    from mem0_adapter import ledger
    from mem0_adapter.dream import collector

    cfg = make_cfg()
    led = ledger.open_ledger(cfg)
    try:
        snapshot = collector.Snapshot(clusters=[["a", "b"]])
        snapshot.cluster_keys[("a", "b")] = "cached-key"
        led.con.execute(
            "INSERT INTO dream_cluster_cache(user_id,cluster_key,status,member_count,run_id,evaluated_at) "
            "VALUES(?,?, 'CLEAN',2,'old','now')", (cfg.user_id, "cached-key"),
        )
        led.con.commit()
        original = collector._cluster

        def fake_cluster(snapshot, cfg, **kwargs):
            assert kwargs["cached_keys"] == set()
            snapshot.clusters = [["a", "b"]]
            snapshot.cluster_keys[("a", "b")] = "cached-key"
            return snapshot.clusters

        collector._cluster = fake_cluster
        try:
            result = collector.collect(cfg, qdrant=FakeQdrantRest(), led=led, registries=[], no_llm=True)
        finally:
            collector._cluster = original
        assert result.clusters == [["a", "b"]]
        assert result.cached_cluster_count == 0
    finally:
        led.close()


def test_stage_filtered_run_does_not_persist_cluster_cache(make_cfg, monkeypatch):
    from mem0_adapter import ledger
    from mem0_adapter.dream import collector, committer, quiescence, resources, runctl

    cfg = make_cfg(config_json={"dream": {"enabled": True, "mode": "apply"}})
    monkeypatch.setattr(resources, "apply_process_limits", lambda _: None)
    monkeypatch.setattr(resources, "check", lambda _: None)
    monkeypatch.setattr(quiescence, "check", lambda *args: None)
    monkeypatch.setattr(committer, "reconcile_runs", lambda *args, **kwargs: {"status": "OK"})
    snapshot = collector.Snapshot(
        clusters=[["a", "b"]], cluster_keys={("a", "b"): "key"},
        evaluated_clusters=[["a", "b"]],
    )

    class Collector:
        @staticmethod
        def collect(*args, **kwargs):
            return snapshot

    class Pipeline:
        @staticmethod
        def execute(*args, **kwargs):
            return {
                "proposals": [], "operations": [], "errors": [], "llm_calls": 0,
                "token_usage": {}, "validation": {}, "telemetry": {}, "warnings": [],
            }

    result = runctl.run(
        cfg, force=True, stages="7B", qdrant=FakeQdrantRest(),
        collector=Collector, pipeline=Pipeline,
    )
    assert result["status"] == "COMPLETED"
    led = ledger.open_ledger(cfg)
    try:
        assert led.con.execute("SELECT COUNT(*) FROM dream_cluster_cache").fetchone()[0] == 0
    finally:
        led.close()


def test_early_deferral_includes_and_logs_config_warnings(make_cfg, monkeypatch):
    from mem0_adapter.dream import quiescence, resources, runctl

    cfg = make_cfg(config_json={"dream": {
        "enabled": True, "mode": "apply", "max_clusters_per_run": 101,
    }})
    monkeypatch.setattr(resources, "apply_process_limits", lambda _: None)
    monkeypatch.setattr(resources, "check", lambda _: "low-memory")
    monkeypatch.setattr(quiescence, "check", lambda *args: None)
    result = runctl.run(cfg, force=True, qdrant=FakeQdrantRest())
    assert result["status"] == "DEFERRED_RESOURCE"
    assert len(result["warnings"]) == 1
    log = (Path(cfg.shared_dir) / "dream" / "logs" / "dream.jsonl").read_text(encoding="utf-8")
    assert "dream_config_warning" in log


def test_run_summary_and_row_include_telemetry_models_and_warnings(make_cfg, monkeypatch):
    from mem0_adapter import ledger
    from mem0_adapter.dream import collector, committer, quiescence, resources, runctl

    cfg = make_cfg(config_json={
        "llm": {"model": "fast-model"}, "llm_smart": {"model": "smart-model"},
        "dream": {"enabled": True, "mode": "plan", "max_clusters_per_run": 101},
    })
    monkeypatch.setattr(resources, "apply_process_limits", lambda _: None)
    monkeypatch.setattr(resources, "check", lambda _: None)
    monkeypatch.setattr(quiescence, "check", lambda *args: None)
    monkeypatch.setattr(committer, "reconcile_runs", lambda *args, **kwargs: {"status": "OK"})

    class Collector:
        @staticmethod
        def collect(*args, **kwargs):
            return collector.Snapshot(cached_cluster_count=2)

    class Pipeline:
        @staticmethod
        def execute(*args, **kwargs):
            return {
                "proposals": [], "operations": [], "errors": [], "llm_calls": 0,
                "token_usage": {}, "validation": {},
                "telemetry": {
                    "tier_used": {
                        "fast": {"input": 11, "output": 12},
                        "smart": {"input": 13, "output": 14},
                    },
                    "stage_calls": {"4": 1}, "prompt_calls": {"4.reflect": 1},
                },
                "warnings": [],
            }

    result = runctl.run(cfg, force=True, qdrant=FakeQdrantRest(), collector=Collector, pipeline=Pipeline)
    assert result["status"] == "PLANNED"
    assert result["telemetry"]["stage_calls"] == {"4": 1}
    assert len(result["warnings"]) == 1
    led = ledger.open_ledger(cfg)
    try:
        row = led.con.execute(
            "SELECT fast_input_tokens,fast_output_tokens,smart_input_tokens,smart_output_tokens,"
            "fast_model,smart_model,clusters_cached,summary_json FROM dream_runs"
        ).fetchone()
        assert row[:7] == (11, 12, 13, 14, "fast-model", "smart-model", 2)
        summary = json.loads(row[7])
        assert summary["telemetry"]["prompt_calls"] == {"4.reflect": 1}
        assert summary["warnings"] == result["warnings"]
        log = (Path(cfg.shared_dir) / "dream" / "logs" / "dream.jsonl").read_text(encoding="utf-8")
        assert "dream_config_warning" in log
    finally:
        led.close()


def test_runner_passes_stage_output_cap_and_logs_bounded_usage(make_cfg):
    from mem0_adapter.dream import models

    class Client:
        def __init__(self):
            self.kwargs = None
            self.last_input_tokens = 40
            self.last_output_tokens = 25

        def call(self, model, **kwargs):
            self.kwargs = kwargs
            return models.OrientationProposal(), {}

    client = Client()
    events = []
    run = _runner(make_cfg, _points(), client, dream={
        "stage_output_tokens": {"7B.orientation": 777},
    }, events=events)
    result = run.call(
        "smart", models.OrientationProposal, [{"text": "record"}], "7B", "unit-1",
        prompt_key="7B.orientation",
    )
    assert result is not None
    assert client.kwargs["max_output_tokens"] == 777
    assert run.prompt_calls == {"7B.orientation": 1}
    assert run.stage_calls == {"7B": 1}
    usage = [fields for event, fields in events if event == "llm_usage"]
    assert len(usage) == 1
    event = usage[0]
    assert event["stage"] == "7B"
    assert event["prompt_key"] == "7B.orientation"
    assert event["tier"] == "smart"
    assert event["unit"] == "unit-1"
    assert event["input_tokens"] == 40
    assert event["output_tokens"] == 25
    assert event["requested_cap"] == 777
    assert event["estimated_input_tokens"] > 0
    assert "record" not in json.dumps(events, default=str)


def test_runner_output_cap_gate_blocks_before_client_call(make_cfg):
    from mem0_adapter.dream import models

    class Client:
        def call(self, model, **kwargs):
            raise AssertionError("the budget gate must reject before calling the client")

    run = _runner(make_cfg, _points(), Client(), dream={
        "stage_output_tokens": {"7B.orientation": 2000},
        "max_output_tokens_per_run": 1000,
    })
    assert run.call(
        "smart", models.OrientationProposal, [{"text": "record"}], "7B", "unit-1",
        prompt_key="7B.orientation",
    ) is None
    assert run.partial is True
    assert run.clients == {}
    assert run.llm_calls == 0
    assert run.errors == [{"stage": "7B", "unit": "unit-1", "error": "token-budget"}]


def test_plan_mode_does_not_persist_memos_but_apply_mode_does(make_cfg, monkeypatch):
    from mem0_adapter import ledger
    from mem0_adapter.dream import collector, committer, quiescence, resources, runctl

    proposal = {
        "proposal_id": "memo-run-1", "stage": "4", "action_type": "MEMO",
        "cluster_key": "key", "text": "A durable memo", "parents": ["a", "b"],
        "memo_kind": "pattern", "theme": "theme", "confidence": 0.8,
    }

    class Collector:
        @staticmethod
        def collect(*args, **kwargs):
            return collector.Snapshot(
                clusters=[["a", "b"]], cluster_keys={("a", "b"): "key"},
                evaluated_clusters=[["a", "b"]],
            )

    class Pipeline:
        @staticmethod
        def execute(*args, **kwargs):
            return {
                "proposals": [proposal], "operations": [], "errors": [], "llm_calls": 1,
                "token_usage": {}, "validation": {}, "telemetry": {}, "warnings": [],
            }

    monkeypatch.setattr(resources, "apply_process_limits", lambda _: None)
    monkeypatch.setattr(resources, "check", lambda _: None)
    monkeypatch.setattr(quiescence, "check", lambda *args: None)
    monkeypatch.setattr(committer, "reconcile_runs", lambda *args, **kwargs: {"status": "OK"})

    plan_cfg = make_cfg(config_json={"dream": {"enabled": True, "mode": "plan"}})
    plan_result = runctl.run(
        plan_cfg, force=True, qdrant=FakeQdrantRest(), collector=Collector, pipeline=Pipeline,
    )
    assert plan_result["status"] == "PLANNED"
    led = ledger.open_ledger(plan_cfg)
    try:
        assert led.con.execute("SELECT COUNT(*) FROM dream_cluster_memos").fetchone()[0] == 0
    finally:
        led.close()

    apply_cfg = make_cfg(
        config_json={"dream": {"enabled": True, "mode": "apply"}}, name="apply",
    )
    apply_result = runctl.run(
        apply_cfg, force=True, qdrant=FakeQdrantRest(), collector=Collector, pipeline=Pipeline,
    )
    assert apply_result["status"] == "COMPLETED"
    led = ledger.open_ledger(apply_cfg)
    try:
        rows = led.con.execute(
            "SELECT run_id,cluster_key,memo_index,statement FROM dream_cluster_memos"
        ).fetchall()
        assert rows == [(apply_result["run_id"], "key", 0, "A durable memo")]
    finally:
        led.close()


def test_two_run_acceptance_second_run_skips_all_llm_calls(make_cfg, monkeypatch):
    import math

    from mem0_adapter import ledger
    from mem0_adapter.dream import committer, models, quiescence, resources, runctl
    from mem0_adapter.provenance import Registry

    cfg = make_cfg(config_json={"dream": {
        "enabled": True, "mode": "apply", "orientation_enabled": False,
        "session_cooldown_seconds": 1, "max_clusters_per_run": 25,
        "max_verifications_per_run": 40,
    }})
    qdrant = FakeQdrantRest()
    texts = {
        "a": "The workspace keeps build output organized and clean",
        "b": "The repository keeps dependency versions tidy and current",
    }
    vectors = {"a": [1.0, 0.0], "b": [0.9, math.sqrt(1.0 - 0.81)]}
    registry = Registry(Path(cfg.data_dir) / "provenance.db")
    for memory_id in ("a", "b"):
        session_id = f"session-{memory_id}"
        seed_session_row(registry, cfg.machine_id, session_id)
        registry.link_memory(
            memory_id, cfg.machine_id, session_id, event_range=(0, 0), text_hash=f"h-{memory_id}",
        )
        registry.con.execute(
            "UPDATE sessions SET updated_at='2025-01-01T00:00:00Z' WHERE session_id=?", (session_id,)
        )
        registry.con.execute(
            "UPDATE memories SET created_at='2026-01-01T00:00:00Z',updated_at='2026-01-01T00:00:00Z' "
            "WHERE memory_id=?", (memory_id,)
        )
        qdrant.add_point(memory_id, {
            "user_id": cfg.user_id, "data": texts[memory_id], "hash": f"h-{memory_id}",
            "categories": ["workflows"], "created_at": "2026-01-01T00:00:00Z",
            "last_seen_at": "2026-12-28T00:00:00Z", "updated_at": "2026-01-01T00:00:00Z",
            "rev": 1,
        }, vectors[memory_id])
    registry.con.commit()
    led = ledger.open_ledger(cfg)
    try:
        for memory_id in ("a", "b"):
            led.upsert_state(
                memory_id, kind="atomic", epistemic_status="user_asserted",
                last_dreamed_hash=f"h-{memory_id}", last_dream_run_id="prior-run",
            )
        led.con.execute(
            "INSERT INTO dream_checkpoints(user_id,pipeline_version,last_run_id,watermark_at,"
            "last_completed_at,total_runs) VALUES(?,?,?,?,?,1)",
            (cfg.user_id, "3.1.0", "prior-run", "2026-02-01T00:00:00Z", "2026-02-01T00:00:00Z"),
        )
        led.con.commit()
    finally:
        led.close()
        registry.close()

    calls = []

    class Client:
        def call(self, model, **kwargs):
            calls.append(model.__name__)
            if model is models.ClusterTriage:
                return models.ClusterTriage(findings=[]), {}
            if model is models.ReflectionBatch:
                return models.ReflectionBatch(memos=[models.ReflectionMemo(
                    kind="pattern", theme="workspace hygiene",
                    statement="Keep build output and dependency versions tidy.",
                    supporting_ids=["a", "b"], confidence=0.8,
                )]), {}
            raise AssertionError(f"unexpected LLM model in two-run acceptance: {model}")

    monkeypatch.setattr(resources, "apply_process_limits", lambda _: None)
    monkeypatch.setattr(resources, "check", lambda _: None)
    monkeypatch.setattr(quiescence, "check", lambda *args: None)
    monkeypatch.setattr(committer, "reconcile_runs", lambda *args, **kwargs: {"status": "OK"})

    first = runctl.run(cfg, force=True, qdrant=qdrant, llm_factory=lambda _tier: Client())
    assert first["status"] == "COMPLETED", first
    assert sorted(calls) == ["ClusterTriage", "ReflectionBatch"]
    assert first["telemetry"]["prompt_calls"] == {"2B.triage": 1, "4.reflect": 1}

    calls.clear()
    second = runctl.run(cfg, force=True, qdrant=qdrant, llm_factory=lambda _tier: Client())
    assert second["status"] == "COMPLETED", second
    assert calls == []
    assert second["llm_calls"] == 0
    assert second["telemetry"]["prompt_calls"] == {}

    led = ledger.open_ledger(cfg)
    try:
        rows = led.con.execute(
            "SELECT run_id,clusters_cached,fast_input_tokens,smart_input_tokens "
            "FROM dream_runs ORDER BY started_at"
        ).fetchall()
        assert len(rows) == 2
        assert rows[0][0] == first["run_id"]
        assert rows[0][1] == 0
        assert rows[0][2] > 0 and rows[0][3] > 0
        assert rows[1] == (second["run_id"], 1, 0, 0)
        assert led.con.execute("SELECT COUNT(*) FROM dream_cluster_memos").fetchone()[0] == 1
        assert led.con.execute("SELECT COUNT(*) FROM dream_cluster_cache").fetchone()[0] == 1
    finally:
        led.close()
