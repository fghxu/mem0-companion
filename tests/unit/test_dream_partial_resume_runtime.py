"""Offline TDD coverage for per-cluster Dream runtime progress."""
from __future__ import annotations

import json
import time
from types import SimpleNamespace

import pytest

from conftest import FakeQdrantRest


PRIVATE_MARKER = "private-memory-marker"


def _snapshot():
    from mem0_adapter.dream import collector

    points = {}
    provenance = {}
    vectors = {}
    for memory_id, session in (("a", "s1"), ("b", "s2"), ("c", "s3"), ("d", "s4")):
        points[memory_id] = {
            "id": memory_id,
            "classification": "atomic",
            "payload": {
                "user_id": "test-user",
                "data": f"A sufficiently long technical fact for {memory_id} {PRIVATE_MARKER}",
                "hash": memory_id,
                "rev": 1,
                "categories": [],
            },
        }
        provenance[memory_id] = {
            "session_id": session,
            "created_at": "2026-01-01T00:00:00Z",
            "updated_at": "2026-01-01T00:00:00Z",
        }
        vectors[memory_id] = [1.0, 0.0] if memory_id in ("a", "b") else [0.0, 1.0]
    return collector.Snapshot(
        points=points,
        provenance=provenance,
        vectors=vectors,
        exact_vectors={key: list(value) for key, value in vectors.items()},
        clusters=[["a", "b"], ["c", "d"]],
        cluster_keys={("a", "b"): "k1", ("c", "d"): "k2"},
        evaluated_clusters=[["a", "b"], ["c", "d"]],
    )


def _runner(make_cfg, snapshot, client, *, dream=None, events=None):
    from mem0_adapter.dream import runtime

    cfg = make_cfg(config_json={"dream": {"enabled": True, **(dream or {})}})
    return runtime._Runner(
        cfg, snapshot, "run-resume-runtime", no_llm=False, stages=None,
        started=time.monotonic(), llm_factory=lambda _tier: client,
        memory_factory=None,
        log=lambda event, **fields: events.append((event, fields)) if events is not None else None,
    )


def _qdrant(snapshot):
    qdrant = FakeQdrantRest()
    for memory_id, point in snapshot.points.items():
        qdrant.add_point(memory_id, point["payload"], snapshot.vectors[memory_id])
    return qdrant


def test_successful_cluster_stages_report_complete_clusters(make_cfg):
    from mem0_adapter.dream import models, runtime

    class Client:
        def call(self, model, **kwargs):
            assert model is models.ReflectionBatch
            return models.ReflectionBatch(memos=[]), {}

    snapshot = _snapshot()
    result = runtime.execute(
        make_cfg(), snapshot, run_id="resume-ok", stages="4",
        qdrant=_qdrant(snapshot), llm_factory=lambda _tier: Client(),
    )
    assert result["cluster_progress"] == {"complete": ["k1", "k2"], "incomplete": {}}
    assert result["partial"] is False


def test_one_reflection_failure_marks_only_its_cluster(make_cfg):
    from mem0_adapter.dream import llm, models, runtime

    class Client:
        def __init__(self):
            self.calls = 0

        def call(self, model, **kwargs):
            self.calls += 1
            if self.calls == 2:
                raise llm.StructuredOutputError("invalid structured response")
            return models.ReflectionBatch(memos=[]), {}

    snapshot = _snapshot()
    result = runtime.execute(
        make_cfg(config_json={"dream": {"instructions": PRIVATE_MARKER}}),
        snapshot, run_id="resume-one-failure", stages="4",
        qdrant=_qdrant(snapshot), llm_factory=lambda _tier: Client(),
    )
    assert result["partial"] is True
    assert result["cluster_progress"] == {
        "complete": ["k1"], "incomplete": {"k2": "structured-output"},
    }
    assert result["errors"][-1]["cluster_key"] == "k2"
    assert PRIVATE_MARKER not in json.dumps(result["cluster_progress"])


def test_cluster_scoped_call_sites_pass_originating_keys(make_cfg, monkeypatch):
    from mem0_adapter.dream import models, runtime

    snapshot = _snapshot()
    run = _runner(make_cfg, snapshot, object())
    run.begin_cluster_tracking()
    calls = []

    def fake_call(self, tier, model, records, stage, unit, *, prompt_key, cluster_key=None):
        calls.append((prompt_key, unit, cluster_key))
        if prompt_key == "2B.triage" and unit == "k1":
            return models.ClusterTriage(findings=[models.ClusterFinding(
                type="CONTRADICTION_ERROR", member_ids=["a", "b"], confidence=0.5,
                rationale="A low-confidence finding requires a smart reask.",
            )]), {}
        return None

    monkeypatch.setattr(runtime._Runner, "call", fake_call)
    monkeypatch.setattr(runtime, "_slice", lambda _run, _memory_id: {"text": "evidence"})
    monkeypatch.setattr(runtime.reflector, "synthesis_eligible", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(runtime.entities, "conflicts", lambda *_args: True)

    runtime._triage(run, set())
    monkeypatch.setattr(runtime.entities, "conflicts", lambda *_args: False)
    runtime._consolidation(run, set(), {("a", "b"), ("c", "d")})
    runtime._reflection(run)
    run.memos = [
        {"proposal_id": "memo-1", "parents": ["a", "b"], "text": "pattern one",
         "memo_kind": "pattern", "fresh": True, "cluster_key": "k1"},
        {"proposal_id": "memo-2", "parents": ["c", "d"], "text": "pattern two",
         "memo_kind": "pattern", "fresh": True, "cluster_key": "k2"},
        {"proposal_id": "memo-3", "parents": ["a", "b"], "text": "trap one",
         "memo_kind": "trap", "fresh": True, "cluster_key": "k1"},
        {"proposal_id": "memo-4", "parents": ["c", "d"], "text": "trap two",
         "memo_kind": "trap", "fresh": True, "cluster_key": "k2"},
    ]
    runtime._synthesis(run)
    runtime._procedures(run)
    runtime._categories(run)

    by_prompt = {}
    for prompt_key, _unit, cluster_key in calls:
        by_prompt.setdefault(prompt_key, set()).add(cluster_key)
    assert by_prompt["2B.triage"] == {"k1", "k2"}
    assert by_prompt["2C.reask"] == {"k1"}
    assert by_prompt["3.consolidate"] == {"k1", "k2"}
    assert by_prompt["4.reflect"] == {"k1", "k2"}
    assert by_prompt["5.synthesis"] == {"k1", "k2"}
    assert by_prompt["6.procedure"] == {"k1", "k2"}
    assert by_prompt["7A.categories"] == {None}


@pytest.mark.parametrize("kind,reason", [
    ("auth", "llm-auth"),
    ("unreachable", "llm-unreachable"),
    ("unavailable", "llm-unavailable"),
    ("timeout", "llm-timeout"),
    ("structured", "structured-output"),
    ("runtime", "llm-error"),
])
def test_provider_failures_map_to_cluster_reason_and_error_metadata(make_cfg, kind, reason):
    from mem0_adapter.dream import llm, models

    class Client:
        def call(self, model, **kwargs):
            if kind == "structured":
                raise llm.StructuredOutputError("invalid")
            if kind == "runtime":
                raise RuntimeError("private provider detail")
            raise llm.ProviderError("private provider detail", reason=reason)

    events = []
    run = _runner(make_cfg, _snapshot(), Client(), events=events)
    run.begin_cluster_tracking()
    assert run.call(
        "smart", models.ReflectionBatch, [{"text": "record"}], "4", "0",
        prompt_key="4.reflect", cluster_key="k1",
    ) is None
    assert run.cluster_progress()["incomplete"]["k1"] == reason
    assert run.errors[-1]["cluster_key"] == "k1"
    error_events = [fields for event, fields in events if event == "llm_error"]
    assert error_events[-1]["cluster_key"] == "k1"
    assert "private provider detail" not in json.dumps(run.errors + events)


def test_token_budget_and_wall_time_mark_active_cluster(make_cfg):
    from mem0_adapter.dream import models

    class Client:
        def call(self, model, **kwargs):
            raise AssertionError("the call must not reach the client")

    budget_run = _runner(make_cfg, _snapshot(), Client(), dream={"max_input_tokens_per_run": 1})
    budget_run.begin_cluster_tracking()
    assert budget_run.call(
        "smart", models.ReflectionBatch, [{"text": "record"}], "4", "0",
        prompt_key="4.reflect", cluster_key="k1",
    ) is None
    assert budget_run.errors == [{
        "stage": "4", "unit": "0", "error": "token-budget", "cluster_key": "k1",
    }]
    assert budget_run.cluster_progress()["incomplete"]["k1"] == "token-budget"

    wall_run = _runner(
        make_cfg, _snapshot(), Client(), dream={"max_wall_seconds": 1},
    )
    wall_run.started = time.monotonic() - 10_000
    wall_run.begin_cluster_tracking()
    assert wall_run.call(
        "smart", models.ReflectionBatch, [{"text": "record"}], "4", "0",
        prompt_key="4.reflect", cluster_key="k1",
    ) is None
    assert wall_run.cluster_progress()["incomplete"]["k1"] == "wall-time"


def test_token_budget_refusal_after_reservation_releases_and_marks_cluster(make_cfg, monkeypatch):
    from mem0_adapter.dream import models

    class Client:
        def call(self, model, **kwargs):
            raise AssertionError("the provider must not be called after a budget refusal")

    run = _runner(make_cfg, _snapshot(), Client())
    run.begin_cluster_tracking()
    checks = iter((True, True, False))
    monkeypatch.setattr(run.budget, "allow", lambda *args, **kwargs: next(checks))

    assert run.call(
        "smart", models.ReflectionBatch, [{"text": "record"}], "4", "0",
        prompt_key="4.reflect", cluster_key="k1",
    ) is None
    assert run.errors == [{
        "stage": "4", "unit": "0", "error": "token-budget", "cluster_key": "k1",
    }]
    assert run.cluster_progress()["incomplete"] == {"k1": "token-budget"}
    assert run.budget.reserved == {}


def test_disabled_tier_marks_only_subsequent_cluster(make_cfg):
    from mem0_adapter.dream import models

    class Client:
        last_input_tokens = 10
        last_output_tokens = 2000

        def call(self, model, **kwargs):
            return models.OrientationProposal(), {}

    events = []
    run = _runner(make_cfg, _snapshot(), Client(), dream={
        "stage_output_tokens": {"7B.orientation": 100},
    }, events=events)
    run.begin_cluster_tracking()
    for _ in range(3):
        assert run.call(
            "smart", models.OrientationProposal, [{"text": "record"}], "7B", "unit",
            prompt_key="7B.orientation", cluster_key="k1",
        ) is not None
    assert run.cluster_progress()["complete"] == ["k1", "k2"]
    assert run.call(
        "smart", models.OrientationProposal, [{"text": "record"}], "7B", "next",
        prompt_key="7B.orientation", cluster_key="k2",
    ) is None
    assert run.cluster_progress() == {
        "complete": ["k1"], "incomplete": {"k2": "tier-disabled"},
    }


def test_global_stage_failure_does_not_invalidate_completed_clusters(make_cfg):
    from mem0_adapter.dream import llm, models, runtime

    class Client:
        def call(self, model, **kwargs):
            raise llm.StructuredOutputError("invalid global response")

    run = _runner(make_cfg, _snapshot(), Client())
    run.begin_cluster_tracking()
    runtime._categories(run)
    assert run.partial is True
    assert run.cluster_progress() == {"complete": ["k1", "k2"], "incomplete": {}}
    assert "cluster_key" not in run.errors[-1]


def test_stage5_embedding_error_marks_source_cluster(make_cfg, monkeypatch):
    from mem0_adapter.dream import models, runtime

    class Client:
        def call(self, model, **kwargs):
            assert model is models.SynthesisProposal
            return models.SynthesisProposal(
                theme="theme", text="A sufficiently long synthesis result",
                supporting_ids=["a", "b"], domain_category="workflows", confidence=0.8,
            ), {}

    class Embedding:
        def embed(self, _text, _action):
            raise RuntimeError("embedding failed")

    snapshot = _snapshot()
    snapshot.points["artifact"] = {
        "id": "artifact", "classification": "dream",
        "payload": {
            "user_id": "test-user", "data": "existing dream artifact", "hash": "artifact",
            "origin": "dream", "dream_kind": "synthesis", "archived": False,
        },
    }
    snapshot.vectors["artifact"] = [1.0, 0.0]
    snapshot.exact_vectors["artifact"] = [1.0, 0.0]
    run = _runner(make_cfg, snapshot, Client(), dream={"max_synthesis_calls_per_run": 1})
    run.memory_factory = lambda: SimpleNamespace(embedding_model=Embedding())
    run.begin_cluster_tracking()
    run.memos = [
        {"proposal_id": "memo-1", "parents": ["a", "b"], "text": "pattern one",
         "memo_kind": "pattern", "fresh": True, "cluster_key": "k1"},
        {"proposal_id": "memo-2", "parents": ["c", "d"], "text": "pattern two",
         "memo_kind": "pattern", "fresh": True, "cluster_key": "k2"},
    ]
    monkeypatch.setattr(runtime.reflector, "synthesis_eligible", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(
        runtime, "_insert",
        lambda *_args, **_kwargs: {"op_type": "QDRANT_INSERT", "target_memory_id": "new-artifact"},
    )
    runtime._synthesis(run)
    assert run.partial is True
    assert run.cluster_progress() == {
        "complete": ["k2"], "incomplete": {"k1": "embedding-error"},
    }
    assert run.errors[-1]["cluster_key"] == "k1"
    assert run.proposals[0]["cluster_key"] == "k1"


def test_begin_tracking_computes_missing_keys_and_runtime_key_agrees(make_cfg):
    from mem0_adapter.dream import collector, runtime

    snapshot = _snapshot()
    snapshot.cluster_keys = {}
    run = _runner(make_cfg, snapshot, object())
    run.begin_cluster_tracking()
    assert set(snapshot.cluster_keys) == {("a", "b"), ("c", "d")}
    members = [runtime._point(snapshot, memory_id) for memory_id in ("a", "b")]
    assert runtime._cluster_key(run, members) == collector._cluster_key_for(
        snapshot, run.cfg, ["a", "b"],
    )
    assert run.cluster_progress() == {
        "complete": list(snapshot.cluster_keys.values()), "incomplete": {},
    }


def test_runtime_fallback_uses_collector_descriptor_precedence(make_cfg):
    from mem0_adapter.dream import collector, runtime

    point = {
        "id": "a",
        "payload": {
            "hash": "h", "dream_state": "active", "verbatim": True,
            "metadata": {"dream_state": "archived", "verbatim": False},
        },
        "provenance": {"session_id": "s"},
    }
    source = _snapshot()
    source.points["a"] = point
    source.provenance["a"] = {"session_id": "s"}
    cfg = make_cfg()
    expected = collector._cluster_key_for(source, cfg, ["a"])

    fallback_snapshot = _snapshot()
    fallback_snapshot.points.pop("a")
    run = _runner(make_cfg, fallback_snapshot, object())
    assert runtime._cluster_key(run, [point]) == expected


def test_runtime_key_uses_snapshot_point_and_provenance(make_cfg):
    from mem0_adapter.dream import collector, runtime

    snapshot = _snapshot()
    snapshot.points["a"] = {
        "id": "a",
        "payload": {"hash": "snapshot-hash", "dream_state": "active"},
    }
    snapshot.provenance["a"] = {"session_id": "snapshot-session"}
    passed_point = {
        "id": "a",
        "payload": {"hash": "passed-hash", "dream_state": "archived"},
        "provenance": {"session_id": "passed-session"},
    }
    run = _runner(make_cfg, snapshot, object())

    assert runtime._cluster_key(run, [passed_point]) == collector._cluster_key_for(
        snapshot, run.cfg, ["a"],
    )

    fallback_snapshot = _snapshot()
    fallback_snapshot.points.pop("a")
    fallback_snapshot.provenance["a"] = {"session_id": "snapshot-session"}
    fallback_run = _runner(make_cfg, fallback_snapshot, object())
    assert runtime._cluster_key(fallback_run, [passed_point]) == collector.cluster_key(
        fallback_run.cfg,
        pipeline_version="3.2.0",
        prompt_version="2",
        fast_model=str((fallback_run.cfg.llm or {}).get("model") or ""),
        smart_model=str((getattr(fallback_run.cfg, "llm_smart", {}) or {}).get("model")
                        or (fallback_run.cfg.llm or {}).get("model") or ""),
        members=[collector.cluster_member_descriptor(
            fallback_snapshot, "a", point=passed_point,
        )],
    )
