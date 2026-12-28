"""PATCH-DREAM-006 regressions: token accounting, labels and budget pools."""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import pytest
from pydantic import BaseModel

ROOT = Path(__file__).resolve().parents[2]
for _p in (ROOT / "adapter", ROOT / "adapter" / "core"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from conftest import FakeQdrantRest


class Output(BaseModel):
    value: str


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


def _label_proposal(action="CATEGORY", fields=None, op_type="QDRANT_PATCH"):
    fields = fields or {"categories": ["results"]}
    return {
        "action_type": action, "fields": fields,
        "operations": [{"op_type": op_type, "fields": fields}],
    }


# ------------------------------------------------------------------ P6-1


def test_p6_1_temperature_retry_is_still_charged(make_cfg):
    from mem0_adapter.dream import llm as dream_llm

    message = "temperature is deprecated for this model"
    calls = []

    def sender(endpoint, rung, request, schema):
        calls.append(request)
        if "temperature" in request:
            raise dream_llm.ProviderError(
                message, reason="llm-config", params=dream_llm._rejected_params(message),
            )
        return {"value": "ok"}

    cfg = make_cfg(config_json={"llm_smart": {
        "provider": "openai", "base_url": "http://127.0.0.1:3030/v1",
    }})
    budget = dream_llm.TokenBudget(cfg)
    structured = dream_llm.StructuredLLM(cfg, "smart", budget, sender=sender)
    parsed, _ = structured.call(
        Output, system="system", user="u" * 4000, stage="2B", prompt_key="2B.transcript",
    )
    assert parsed.value == "ok"
    assert len(calls) == 2
    assert "temperature" not in calls[1]
    assert budget.used["input"] > 1000
    assert budget.used["smart_input"] == budget.used["input"]
    assert budget.stage_used["2B"] == budget.used["input"]
    assert budget.reserved == {}


# ------------------------------------------------------------------ P6-2


def test_p6_2_label_only_patches_use_separate_cap(make_cfg):
    from mem0_adapter.dream import validator

    cfg = make_cfg(config_json={"dream": {
        "max_mutations_per_run": 50, "max_label_mutations_per_run": 200,
    }})
    proposals = [
        _label_proposal("CATEGORY", {"categories": ["results"]})
        for _ in range(60)
    ] + [
        _label_proposal("LEDGER_ONLY", {"epistemic_status": "unverifiable"}, "LEDGER_ONLY")
        for _ in range(8)
    ]
    assert validator.check_blast_radius(
        cfg, proposals, active_managed_count=100, total_mutations=68,
    ) is None


def test_p6_2_label_cap_still_trips(make_cfg):
    from mem0_adapter.dream import validator

    cfg = make_cfg(config_json={"dream": {"max_label_mutations_per_run": 10}})
    proposals = [_label_proposal() for _ in range(11)]
    assert validator.check_blast_radius(
        cfg, proposals, active_managed_count=100, total_mutations=11,
    ) == "CIRCUIT_BREAKER_TRIPPED"


def test_p6_2_destructive_patches_still_trip(make_cfg):
    from mem0_adapter.dream import validator

    cfg = make_cfg(config_json={"dream": {"max_mutations_per_run": 50}})
    proposals = [
        _label_proposal("CORRECTION", {"archived": True, "dream_state": "superseded"})
        for _ in range(51)
    ]
    assert validator.check_blast_radius(
        cfg, proposals, active_managed_count=100, total_mutations=51,
    ) == "CIRCUIT_BREAKER_TRIPPED"


def test_p6_2_mixed_batch_within_caps_is_not_tripped(make_cfg):
    from mem0_adapter.dream import validator

    cfg = make_cfg(config_json={"dream": {
        "max_mutations_per_run": 2, "max_label_mutations_per_run": 2,
        "max_decay_mutations_per_run": 2, "max_archive_fraction": 1.0,
    }})
    proposals = [
        _label_proposal(),
        _label_proposal("LEDGER_ONLY", {"epistemic_status": "unverifiable"}, "LEDGER_ONLY"),
        _label_proposal("LEDGER_ONLY", {"decay_factor": 0.5}),
        _label_proposal("CORRECTION", {"archived": True}),
    ]
    assert validator.check_blast_radius(
        cfg, proposals, active_managed_count=100, total_mutations=4,
    ) is None


def test_p6_2_validate_batch_preserves_harmless_proposals(make_cfg):
    from mem0_adapter.dream import validator

    cfg = make_cfg(config_json={"dream": {
        "max_mutations_per_run": 1, "max_label_mutations_per_run": 200,
    }})
    proposals = [_label_proposal() for _ in range(3)]
    for index, proposal in enumerate(proposals):
        proposal.update({
            "proposal_id": f"p{index}", "target_memory_id": f"m{index}",
            "parents": [], "text": "", "confidence": 0.5,
        })
    snapshot = _snapshot(cfg, count=3)
    snapshot_dict = snapshot.as_dict()
    snapshot_dict["active_managed_count"] = 3
    snapshot_dict["current_points"] = snapshot.points
    snapshot_dict["tokens"] = snapshot.tokens
    result = validator.validate_batch(cfg, proposals, snapshot=snapshot_dict)
    assert result["status"] == "VALIDATED"
    assert all(item["status"] == "VALIDATED" for item in result["results"])


def test_p6_2_label_cap_default_and_validation(make_cfg):
    from mem0_adapter.config import ConfigError

    cfg = make_cfg()
    assert cfg.dream["max_label_mutations_per_run"] == 200
    for bad in (0, -1, True, 1.5, "10"):
        with pytest.raises(ConfigError):
            make_cfg(config_json={"dream": {"max_label_mutations_per_run": bad}})


def test_p6_2_explicit_label_mutation_count_is_honored(make_cfg):
    from mem0_adapter.dream import validator

    cfg = make_cfg(config_json={"dream": {
        "max_mutations_per_run": 1, "max_label_mutations_per_run": 2,
    }})
    proposals = [_label_proposal() for _ in range(3)]
    assert validator.check_blast_radius(
        cfg, proposals, active_managed_count=100, total_mutations=3,
        decay_mutations=0, label_mutations=2,
    ) is None
    assert validator.check_blast_radius(
        cfg, proposals, active_managed_count=100, total_mutations=3,
        decay_mutations=0, label_mutations=3,
    ) == "CIRCUIT_BREAKER_TRIPPED"


def test_p6_2_label_fields_with_destructive_operation_stay_destructive(make_cfg):
    from mem0_adapter.dream import validator

    cfg = make_cfg(config_json={"dream": {
        "max_mutations_per_run": 1, "max_label_mutations_per_run": 200,
    }})
    proposals = []
    for _ in range(2):
        proposal = _label_proposal()
        proposal["operations"][0]["fields"]["archived"] = True
        proposals.append(proposal)
    assert validator.check_blast_radius(
        cfg, proposals, active_managed_count=100, total_mutations=2,
    ) == "CIRCUIT_BREAKER_TRIPPED"


def test_p6_2_destructive_action_with_label_fields_stays_destructive(make_cfg):
    from mem0_adapter.dream import validator

    cfg = make_cfg(config_json={"dream": {
        "max_mutations_per_run": 1, "max_label_mutations_per_run": 200,
    }})
    proposals = [
        _label_proposal("ARCHIVE", {
            "archived": True, "epistemic_status": "quarantined",
        })
        for _ in range(2)
    ]
    assert validator.check_blast_radius(
        cfg, proposals, active_managed_count=100, total_mutations=2,
    ) == "CIRCUIT_BREAKER_TRIPPED"


@pytest.mark.parametrize("action", ["CORRECTION", "INSERT", "CONSOLIDATION"])
def test_p6_2_artifact_actions_with_label_fields_stay_destructive(make_cfg, action):
    from mem0_adapter.dream import validator

    cfg = make_cfg(config_json={"dream": {
        "max_mutations_per_run": 1, "max_label_mutations_per_run": 200,
    }})
    proposals = [
        _label_proposal(action, {"epistemic_status": "quarantined"})
        for _ in range(2)
    ]
    assert validator.check_blast_radius(
        cfg, proposals, active_managed_count=100, total_mutations=2,
    ) == "CIRCUIT_BREAKER_TRIPPED"


def test_p6_2_empty_operation_fields_do_not_bypass_destructive_cap(make_cfg):
    from mem0_adapter.dream import validator

    cfg = make_cfg(config_json={"dream": {
        "max_mutations_per_run": 1, "max_label_mutations_per_run": 200,
    }})
    proposals = [
        {
            "action_type": "LEDGER_ONLY", "fields": {"categories": ["results"]},
            "operations": [{"op_type": "QDRANT_PATCH", "fields": {}}],
        }
        for _ in range(2)
    ]
    assert validator.check_blast_radius(
        cfg, proposals, active_managed_count=100, total_mutations=2,
    ) == "CIRCUIT_BREAKER_TRIPPED"


# ------------------------------------------------------------------ P6-3


def _recall_snapshot(cfg, count=5):
    from mem0_adapter import payload_ops

    snapshot = _snapshot(cfg, count=count)
    snapshot.sessions = []
    snapshot.recall_queue = []
    for index in range(count):
        memory_id = f"m{index}"
        session_id = f"session-{memory_id}"
        payload = snapshot.points[memory_id]["payload"]
        payload["data"] = "Use port 6333"
        snapshot.tokens[memory_id] = payload_ops.token(payload)
        snapshot.sessions.append({
            "session_id": session_id, "machine_id": cfg.machine_id,
            "data_dir": str(cfg.data_dir), "session_start": "2026-01-01T00:00:00Z",
        })
        snapshot.recall_queue.append({
            "memory_id": memory_id, "session_id": session_id,
            "data_dir": str(cfg.data_dir),
            "injected_at": f"2026-01-02T00:00:{index:02d}Z",
        })
    return snapshot


def _triage_snapshot(cfg):
    from mem0_adapter import payload_ops

    snapshot = _snapshot(
        cfg, count=2,
        vectors={"m0": [1.0, 0.0], "m1": [0.9, 0.435889894354]},
    )
    for memory_id, point in snapshot.points.items():
        payload = point["payload"]
        payload["data"] = "Use port 6333 because the service requires it"
        payload["hash"] = memory_id
        snapshot.tokens[memory_id] = payload_ops.token(payload)
    snapshot.clusters = [["m0", "m1"]]
    snapshot.cluster_keys = {("m0", "m1"): "cluster-key"}
    return snapshot


def test_p6_3_prompt_pools_are_independent_and_prompt_key_wins(make_cfg):
    from mem0_adapter.dream import llm

    cfg = make_cfg(config_json={"dream": {
        "max_input_tokens_per_run": 100000,
        "stage_budget_share": {"2B": 0.5, "2B.transcript": 0.2},
    }})
    budget = llm.TokenBudget(cfg)
    assert budget.stage_limit("2B", "2B.transcript") == 20000
    assert budget.stage_limit("2B", "2B.recall") == 50000
    assert budget.stage_limit("2B", "2B.triage") == 50000
    budget.charge("fast", input_chars=48000, stage="2B", prompt_key="2B.transcript")
    assert not budget.allow(1600, stage="2B", prompt_key="2B.transcript")
    assert budget.allow(1600, stage="2B", prompt_key="2B.recall")


def test_p6_3_default_prompt_pools_leave_triage_budget(make_cfg):
    from mem0_adapter.dream import llm

    cfg = make_cfg(config_json={"dream": {"max_input_tokens_per_run": 100000}})
    budget = llm.TokenBudget(cfg)
    assert budget.stage_limit("2B", "2B.transcript") == 30000
    default_recall_limit = budget.stage_limit("2B", "2B.recall")
    assert default_recall_limit == 10000
    budget.charge("fast", input_chars=48000, stage="2B", prompt_key="2B.transcript")
    assert not budget.allow(1600, stage="2B", prompt_key="2B.transcript")
    assert budget.allow(1600, stage="2B", prompt_key="2B.recall")
    budget.charge("fast", input_chars=40000, stage="2B", prompt_key="2B.recall")
    assert not budget.allow(1600, stage="2B", prompt_key="2B.recall")
    assert budget.allow(4000, stage="2B", prompt_key="2B.triage")


def test_p6_3_legacy_stage_share_still_applies_to_prompt_calls(make_cfg):
    cfg = make_cfg(config_json={"dream": {
        "max_input_tokens_per_run": 100000,
        "stage_budget_share": {"2B": 0.5},
    }})
    from mem0_adapter.dream import llm

    budget = llm.TokenBudget(cfg)
    assert cfg.dream["stage_budget_share"] == {"2B": 0.5}
    assert budget.stage_limit("2B", "2B.transcript") == 50000
    assert budget.stage_limit("2B", "2B.recall") == 50000


def test_p6_3_config_defaults_and_share_sum_validation(make_cfg):
    from mem0_adapter.config import ConfigError

    cfg = make_cfg()
    assert cfg.dream["stage_budget_share"] == {
        "2B.transcript": 0.30, "2B.recall": 0.10, "7A": 0.10,
    }
    assert cfg.dream["max_recall_verifications_per_run"] == 20
    legacy = make_cfg(
        name="legacy", config_json={"dream": {"stage_budget_share": {"2B": 0.5}}},
    )
    assert legacy.dream["stage_budget_share"] == {"2B": 0.5}
    valid_boundary = make_cfg(
        name="valid-boundary",
        config_json={"dream": {"stage_budget_share": {"2B": 0.5, "3": 0.4}}},
    )
    assert valid_boundary.dream["stage_budget_share"] == {"2B": 0.5, "3": 0.4}
    for index, shares in enumerate((
        {"2B": 0.5, "3": 0.5},
        {"2B.transcript": 0.8, "2B.recall": 0.2},
        {"2B": 0.9, "7A": 0.1},
    )):
        with pytest.raises(ConfigError):
            make_cfg(
                name=f"bad-shares-{index}",
                config_json={"dream": {"stage_budget_share": shares}},
            )


def test_p6_3_recall_verification_is_recent_first_and_capped(make_cfg, monkeypatch):
    import re

    from mem0_adapter.dream import models, runtime

    cfg = make_cfg(config_json={"dream": {"max_recall_verifications_per_run": 2}})
    snapshot = _recall_snapshot(cfg)
    monkeypatch.setattr(
        runtime.transcripts, "after_injection",
        lambda *args, **kwargs: [{"role": "user", "content": "Use port 6333 after injection"}],
    )
    calls = []

    class Client:
        def call(self, model, **kwargs):
            memory_id = re.search(r'"memory_id": "([^"]+)"', kwargs["user"]).group(1)
            session_id = re.search(r'"session_id": "([^"]+)"', kwargs["user"]).group(1)
            calls.append((memory_id, session_id))
            return models.RecallVerdict(
                memory_id=memory_id, session_id=session_id, applied=False, confidence=0.5,
            ), {}

    runner = runtime._Runner(
        cfg, snapshot, "run-recall-cap", no_llm=False, stages=None,
        started=time.monotonic(), llm_factory=lambda tier: Client(),
        memory_factory=None, log=None,
    )
    runtime._recall_verification(runner)
    assert [memory_id for memory_id, _ in calls] == ["m4", "m3"]


def test_p6_3_recall_order_uses_parsed_timestamps(make_cfg, monkeypatch):
    import re

    from mem0_adapter.dream import models, runtime

    cfg = make_cfg(config_json={"dream": {"max_recall_verifications_per_run": 2}})
    snapshot = _recall_snapshot(cfg)
    snapshot.recall_queue = snapshot.recall_queue[:3]
    snapshot.recall_queue[0]["injected_at"] = "2026-01-02T00:00:00+02:00"
    snapshot.recall_queue[1]["injected_at"] = "2026-01-01T23:30:00Z"
    snapshot.recall_queue[2]["injected_at"] = "2026-01-02T00:00:00Z"
    monkeypatch.setattr(
        runtime.transcripts, "after_injection",
        lambda *args, **kwargs: [{"role": "user", "content": "Use port 6333 after injection"}],
    )
    calls = []

    class Client:
        def call(self, model, **kwargs):
            memory_id = re.search(r'"memory_id": "([^"]+)"', kwargs["user"]).group(1)
            calls.append(memory_id)
            return models.RecallVerdict(
                memory_id=memory_id, session_id=f"session-{memory_id}",
                applied=False, confidence=0.5,
            ), {}

    runner = runtime._Runner(
        cfg, snapshot, "run-recall-time-order", no_llm=False, stages=None,
        started=time.monotonic(), llm_factory=lambda tier: Client(),
        memory_factory=None, log=None,
    )
    runtime._recall_verification(runner)
    assert calls == ["m2", "m1"]


def test_p6_3_no_llm_recall_does_not_consume_verification_cap(make_cfg, monkeypatch):
    from mem0_adapter.dream import runtime

    cfg = make_cfg(config_json={"dream": {"max_recall_verifications_per_run": 1}})
    snapshot = _recall_snapshot(cfg, count=2)
    monkeypatch.setattr(
        runtime.transcripts, "after_injection",
        lambda *args, **kwargs: [{"role": "user", "content": "Use port 6333 after injection"}],
    )
    runner = runtime._Runner(
        cfg, snapshot, "run-recall-no-llm", no_llm=True, stages=None,
        started=time.monotonic(), llm_factory=None, memory_factory=None, log=None,
    )
    runtime._recall_verification(runner)
    assert runner.proposals == []


def test_p6_3_recall_pool_does_not_starve_triage_and_stage3(make_cfg):
    from mem0_adapter.dream import models, runtime

    cfg = make_cfg(config_json={"dream": {
        "max_input_tokens_per_run": 100000,
        "max_smart_input_tokens_per_run": 100000,
    }})
    snapshot = _triage_snapshot(cfg)
    calls = []

    class Client:
        def __init__(self, tier):
            self.tier = tier

        def call(self, model, **kwargs):
            calls.append((self.tier, model))
            if model is models.ClusterTriage:
                return models.ClusterTriage(findings=[models.ClusterFinding(
                    type="SEMANTIC_DUP", member_ids=["m0", "m1"],
                    confidence=0.9, rationale="duplicate",
                )]), {}
            return models.ConsolidationProposal(
                outcome="NONE", source_ids=["m0", "m1"],
            ), {}

    runner = runtime._Runner(
        cfg, snapshot, "run-triage-handoff", no_llm=False, stages=None,
        started=time.monotonic(), llm_factory=Client, memory_factory=None, log=None,
    )
    runner.budget.charge(
        "fast", input_chars=200000, stage="2B", prompt_key="2B.recall",
    )
    handled = runtime._duplicates(runner)
    clusters = runtime._triage(runner, handled)
    runtime._consolidation(runner, handled, clusters)
    assert [model for _, model in calls] == [
        models.ClusterTriage, models.ConsolidationProposal,
    ]


def test_p6_3_unkeyed_stages_share_remainder_pool(make_cfg):
    from mem0_adapter.dream import llm

    cfg = make_cfg(config_json={"dream": {
        "max_input_tokens_per_run": 100000,
        "max_smart_input_tokens_per_run": 100000,
    }})
    budget = llm.TokenBudget(cfg)
    assert budget.stage_limit("2B", "2B.triage") == 50000
    assert budget.stage_limit("3", "3.consolidate") == 50000
    assert budget.stage_limit("4", "4.reflect") == 50000
    budget.charge("fast", input_chars=120000, stage="2B", prompt_key="2B.triage")
    assert budget.allow(80000, stage="3", prompt_key="3.consolidate")
    budget.charge("smart", input_chars=80000, stage="3", prompt_key="3.consolidate")
    assert not budget.allow(4000, stage="4", prompt_key="4.reflect")


def test_p6_3_fake_provider_scale_preserves_pools_and_stage3(make_cfg, monkeypatch):
    import math
    import re

    from mem0_adapter import payload_ops
    from mem0_adapter.dream import models, runtime

    cfg = make_cfg(config_json={"dream": {
        "max_input_tokens_per_run": 100000,
        "max_smart_input_tokens_per_run": 100000,
        "max_recall_verifications_per_run": 300,
    }})
    snapshot = _snapshot(cfg, count=100)
    snapshot.verification_queue = [f"m{index}" for index in range(100)]
    snapshot.sessions = []
    snapshot.recall_queue = []
    for index in range(100):
        memory_id = f"m{index}"
        point = snapshot.points[memory_id]
        point["payload"]["data"] = "Use port 6333 because the service requires it"
        snapshot.tokens[memory_id] = payload_ops.token(point["payload"])
        snapshot.sessions.append({
            "session_id": f"session-{memory_id}", "machine_id": cfg.machine_id,
            "data_dir": str(cfg.data_dir), "session_start": "2026-01-01T00:00:00Z",
        })
    for index in range(300):
        memory_id = f"m{index % 100}"
        snapshot.recall_queue.append({
            "memory_id": memory_id, "session_id": f"session-{memory_id}",
            "data_dir": str(cfg.data_dir),
            "injected_at": f"2026-01-02T00:00:{index % 60:02d}Z",
        })
    snapshot.vectors = {f"m{index}": [0.0, 1.0] for index in range(100)}
    snapshot.clusters = []
    snapshot.cluster_keys = {}
    for index in range(25):
        left, right = f"m{index * 2}", f"m{index * 2 + 1}"
        snapshot.vectors[left] = [1.0, 0.0]
        snapshot.vectors[right] = [0.9, math.sqrt(1.0 - 0.9**2)]
        snapshot.clusters.append([left, right])
        snapshot.cluster_keys[(left, right)] = f"cluster-{index}"
    monkeypatch.setattr(runtime, "_slice", lambda run, memory_id: {
        "text": "Use port 6333 because the service requires it",
        "truncated_tool_lines": set(), "claim_window": "", "tail": "",
    })
    monkeypatch.setattr(
        runtime.transcripts, "after_injection",
        lambda *args, **kwargs: [{"role": "user", "content": "Use port 6333 after injection"}],
    )
    calls = []

    class Client:
        def __init__(self, tier):
            self.tier = tier

        def call(self, model, **kwargs):
            memory_ids = re.findall(r'"memory_id": "([^"]+)"', kwargs["user"])
            calls.append((self.tier, model, kwargs["stage"], kwargs["prompt_key"]))
            if model is models.TranscriptVerdict:
                return models.TranscriptVerdict(
                    memory_id=memory_ids[0], verdict="UNVERIFIABLE", confidence=0.9,
                    rationale="The transcript does not contain the claim.",
                ), {}
            if model is models.RecallVerdict:
                session_id = re.search(r'"session_id": "([^"]+)"', kwargs["user"]).group(1)
                return models.RecallVerdict(
                    memory_id=memory_ids[0], session_id=session_id,
                    applied=False, confidence=0.5,
                ), {}
            if model is models.ClusterTriage:
                return models.ClusterTriage(findings=[models.ClusterFinding(
                    type="SEMANTIC_DUP", member_ids=memory_ids[:2],
                    confidence=0.9, rationale="duplicate",
                )]), {}
            if model is models.ConsolidationProposal:
                return models.ConsolidationProposal(
                    outcome="NONE", source_ids=memory_ids[:2],
                ), {}
            raise AssertionError(model)

    runner = runtime._Runner(
        cfg, snapshot, "run-p6-scale", no_llm=False, stages=None,
        started=time.monotonic(), llm_factory=Client, memory_factory=None, log=None,
    )
    runtime._verification(runner)
    runtime._recall_verification(runner)
    handled = runtime._duplicates(runner)
    clusters = runtime._triage(runner, handled)
    runtime._consolidation(runner, handled, clusters)

    transcript_calls = [call for call in calls if call[1] is models.TranscriptVerdict]
    recall_calls = [call for call in calls if call[1] is models.RecallVerdict]
    triage_calls = [call for call in calls if call[1] is models.ClusterTriage]
    stage3_calls = [call for call in calls if call[1] is models.ConsolidationProposal]
    assert 0 < len(transcript_calls) <= 100
    assert 0 < len(recall_calls) <= 300
    assert triage_calls
    assert stage3_calls
    assert runner.budget.prompt_used["2B.transcript"] <= 30000
    assert runner.budget.prompt_used["2B.recall"] <= 10000
    assert runner.budget.prompt_used["__remainder__"] <= 50000
    assert runner.budget.used["smart_input"] > 0
    assert runner.budget.reserved == {}
    assert all(item["error"] == "token-budget" for item in runner.errors)


# ------------------------------------------------------------------ P6-4


@pytest.mark.parametrize("mode", ["json_object", "reasoning"])
def test_p6_4_runner_preflights_client_prompt_growth(make_cfg, mode):
    from mem0_adapter.dream import llm, models, prompts, runtime

    prompt_key = "7B.orientation"
    records = [{"text": "record"}]
    system = prompts.system_prompt(prompt_key)
    user = prompts.build_user_message(records, "")
    base_chars = len(system) + len(user)
    schema = llm._inline_refs(models.OrientationProposal.model_json_schema())
    if mode == "json_object":
        smart = {"provider": "openai", "base_url": "http://127.0.0.1:3030/v1",
                 "structured_mode": "json_object"}
        addition = "\nReply with one JSON object that matches this schema: " + json.dumps(schema)
    else:
        smart = {"provider": "openai", "base_url": "http://127.0.0.1:3030/v1",
                 "reasoning": True, "structured_mode": "tool_auto"}
        addition = f" Respond only by calling the tool {models.OrientationProposal.__name__}."
    final_chars = base_chars + len(addition)
    base_estimate = llm.estimate_input_tokens(base_chars, prompt_key)
    final_estimate = llm.estimate_input_tokens(final_chars, prompt_key)
    limit = max(1, int(final_estimate / 0.9) - 1)
    assert base_estimate <= limit * 0.9
    assert final_estimate > limit * 0.9
    cfg = make_cfg(config_json={
        "llm_smart": smart,
        "dream": {
            "stage_budget_share": {},
            "max_input_tokens_per_run": limit,
            "max_smart_input_tokens_per_run": limit,
        },
    })
    client_calls = []
    sender_calls = []

    def sender(endpoint, rung, request, schema):
        sender_calls.append(request)
        return models.OrientationProposal().model_dump()

    class RecordingStructuredLLM(llm.StructuredLLM):
        def call(self, model, **kwargs):
            client_calls.append((model, kwargs))
            return super().call(model, **kwargs)

    runner = None

    def factory(tier):
        return RecordingStructuredLLM(cfg, tier, runner.budget, sender=sender)

    runner = runtime._Runner(
        cfg, _snapshot(cfg), "run-prompt-growth", no_llm=False, stages=None,
        started=time.monotonic(), llm_factory=factory,
        memory_factory=None, log=None,
    )
    result = runner.call(
        "smart", models.OrientationProposal, records, "7B", "prompt-growth",
        prompt_key=prompt_key,
    )
    assert result is None
    assert client_calls == []
    assert sender_calls == []
    assert runner.errors == [{"stage": "7B", "unit": "prompt-growth", "error": "token-budget"}]
    assert runner.budget.used["input"] == 0
    assert runner.budget.reserved == {}


def test_p6_4_reservation_tracks_client_prompt_growth(make_cfg):
    from mem0_adapter.dream import llm

    cfg = make_cfg(config_json={"llm_smart": {
        "provider": "openai", "base_url": "http://127.0.0.1:3030/v1",
        "structured_mode": "json_object",
    }})
    budget = llm.TokenBudget(cfg)
    structured = llm.StructuredLLM(cfg, "smart", budget, sender=None)
    reservation = budget.reserve(
        "smart", input_chars=len("system") + len("user"),
        stage="7B", prompt_key="7B.orientation",
    )
    seen = {}

    def sender(endpoint, rung, request, schema):
        seen["chars"] = sum(
            len(str(message.get("content") or "")) for message in request["messages"]
        )
        seen["reserved"] = budget.reserved[reservation][3]
        seen["used"] = budget.used["input"]
        structured._last_usage = {"prompt_tokens": 123, "completion_tokens": 4}
        return {"value": "ok"}

    structured.sender = sender
    parsed, _ = structured.call(
        Output, system="system", user="user", stage="7B",
        prompt_key="7B.orientation", reservation=reservation,
    )
    assert parsed.value == "ok"
    assert seen["reserved"] == llm.estimate_input_tokens(seen["chars"], "7B.orientation")
    assert seen["used"] == seen["reserved"]
    assert budget.used["input"] == 123
    assert budget.used["smart_input"] == 123
    assert budget.used["output"] == 4
    assert budget.reserved == {}


def test_p6_4_runner_success_settles_exact_prompt_reservation(make_cfg):
    from mem0_adapter.dream import llm, models, runtime

    cfg = make_cfg(config_json={"llm_smart": {
        "provider": "openai", "base_url": "http://127.0.0.1:3030/v1",
        "structured_mode": "json_object",
    }})
    sender_calls = []

    def sender(endpoint, rung, request, schema):
        sender_calls.append(request)
        return models.OrientationProposal().model_dump()

    runner = None

    def factory(tier):
        return llm.StructuredLLM(cfg, tier, runner.budget, sender=sender)

    runner = runtime._Runner(
        cfg, _snapshot(cfg), "run-exact-success", no_llm=False, stages=None,
        started=time.monotonic(), llm_factory=factory,
        memory_factory=None, log=None,
    )
    result = runner.call(
        "smart", models.OrientationProposal, [{"text": "record"}], "7B", "exact-success",
        prompt_key="7B.orientation",
    )
    assert result is not None
    assert len(sender_calls) == 1
    assert runner.budget.used["input"] > 0
    assert runner.budget.used["smart_input"] == runner.budget.used["input"]
    assert runner.budget.reserved == {}
    assert runner.errors == []


def test_p6_4_failed_enlarged_prompt_releases_all_accounting(make_cfg):
    from mem0_adapter.dream import llm

    cfg = make_cfg(config_json={"llm_smart": {
        "provider": "openai", "base_url": "http://127.0.0.1:3030/v1",
        "structured_mode": "json_object",
    }})
    budget = llm.TokenBudget(cfg)

    def sender(endpoint, rung, request, schema):
        raise RuntimeError("provider failed")

    structured = llm.StructuredLLM(cfg, "smart", budget, sender=sender)
    with pytest.raises(llm.StructuredOutputError):
        structured.call(Output, system="system", user="user", stage="7B",
                        prompt_key="7B.orientation")
    assert budget.used == {"input": 0, "output": 0, "smart_input": 0}
    assert budget.stage_used.get("7B", 0) == 0
    assert budget.prompt_used.get("__remainder__", 0) == 0
    assert budget.reserved == {}


def test_p6_4_persisted_tool_auto_rung_keeps_prompt_instruction(make_cfg):
    from mem0_adapter.dream import llm

    cfg = make_cfg(config_json={"llm_smart": {
        "provider": "openai", "base_url": "http://127.0.0.1:3030/v1",
    }})
    calls = []

    def sender(endpoint, rung, request, schema):
        calls.append((rung, request))
        if len(calls) == 1:
            raise RuntimeError("tool_choice is not supported")
        return {"value": "ok"}

    structured = llm.StructuredLLM(cfg, "smart", llm.TokenBudget(cfg), sender=sender)
    structured.call(Output, system="system", user="user")
    structured.call(Output, system="system", user="user")
    assert [rung for rung, _ in calls] == ["tool_forced", "tool_auto", "tool_auto"]
    assert "Respond only by calling the tool Output." in calls[-1][1]["messages"][0]["content"]


def test_p6_4_exhausted_budget_does_not_construct_client(make_cfg):
    from mem0_adapter.dream import models, runtime

    cfg = make_cfg(config_json={"dream": {
        "stage_budget_share": {}, "max_input_tokens_per_run": 1,
        "max_smart_input_tokens_per_run": 1,
    }})
    constructed = []

    def factory(tier):
        constructed.append(tier)
        raise AssertionError("client must not be constructed")

    runner = runtime._Runner(
        cfg, _snapshot(cfg), "run-exhausted", no_llm=False, stages=None,
        started=time.monotonic(), llm_factory=factory,
        memory_factory=None, log=None,
    )
    runner.budget.used["input"] = 1
    result = runner.call(
        "smart", models.OrientationProposal, [{"text": "record"}], "7B", "exhausted",
        prompt_key="7B.orientation",
    )
    assert result is None
    assert constructed == []
    assert runner.errors == [{"stage": "7B", "unit": "exhausted", "error": "token-budget"}]


def test_p6_4_runner_uses_full_prompt_estimate_and_classifies_budget_refusal(make_cfg):
    from mem0_adapter.dream import llm, models, prompts, runtime

    records = [{"text": "record"}]
    prompt_key = "7B.orientation"
    system = prompts.system_prompt(prompt_key)
    user = prompts.build_user_message(records, "")
    full_chars = len(system) + len(user)
    record_chars = sum(len(json.dumps(record, ensure_ascii=False, default=str)) for record in records)
    full_estimate = llm.estimate_input_tokens(full_chars, prompt_key)
    record_estimate = llm.estimate_input_tokens(record_chars, prompt_key)
    limit = max(1, int(full_estimate / 0.9) - 1)
    assert record_estimate <= limit * 0.9
    assert full_estimate > limit * 0.9
    cfg = make_cfg(config_json={"llm_smart": {
        "provider": "openai", "base_url": "http://127.0.0.1:3030/v1",
    }})
    cfg.dream["max_input_tokens_per_run"] = limit
    cfg.dream["max_smart_input_tokens_per_run"] = limit
    events = []
    sender_calls = []

    def sender(endpoint, rung, request, schema):
        sender_calls.append(request)
        return models.OrientationProposal().model_dump()

    runner = None

    def factory(tier):
        return llm.StructuredLLM(cfg, tier, runner.budget, sender=sender)

    runner = runtime._Runner(
        cfg, _snapshot(cfg), "run-near-cap", no_llm=False, stages=None,
        started=time.monotonic(), llm_factory=factory,
        memory_factory=None, log=lambda event, **fields: events.append((event, fields)),
    )
    result = runner.call(
        "smart", models.OrientationProposal, records, "7B", "near-cap",
        prompt_key=prompt_key,
    )
    assert result is None
    assert sender_calls == []
    assert runner.errors == [{"stage": "7B", "unit": "near-cap", "error": "token-budget"}]
    assert [event for event, _ in events] == ["token-budget"]


def test_p6_4_client_budget_refusal_is_not_llm_error(make_cfg):
    from mem0_adapter.dream import llm, models, runtime

    events = []

    class Client:
        def call(self, model, **kwargs):
            raise llm.StructuredOutputError("Dream token budget exhausted")

    runner = runtime._Runner(
        make_cfg(), _snapshot(make_cfg()), "run-client-budget", no_llm=False, stages=None,
        started=time.monotonic(), llm_factory=lambda tier: Client(),
        memory_factory=None, log=lambda event, **fields: events.append((event, fields)),
    )
    result = runner.call(
        "smart", models.OrientationProposal, [{"text": "record"}], "7B", "client-budget",
        prompt_key="7B.orientation",
    )
    assert result is None
    assert runner.errors == [{"stage": "7B", "unit": "client-budget", "error": "token-budget"}]
    assert [event for event, _ in events] == ["token-budget"]
