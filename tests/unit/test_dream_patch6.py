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


# ------------------------------------------------------------------ P6-3

# ------------------------------------------------------------------ P6-4
