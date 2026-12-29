"""PATCH-DREAM-001 F-1: stage prompts and Stage 7B input completeness."""
from __future__ import annotations

import ast
import json
import sys
from pathlib import Path

import pytest

from conftest import FakeQdrantRest

ROOT = Path(__file__).resolve().parents[2]
for _p in (ROOT / "adapter", ROOT / "adapter" / "core"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))


EXPECTED_PROMPT_KEYS = {
    "RecallVerdict": "2B.recall",
    "TranscriptVerdict": "2B.transcript",
    "ConsolidationProposal": "3.consolidate",
    "ReflectionBatch": "4.reflect",
    "ProcedureProposal": "6.procedure",
    "CategoryBatch": "7A.categories",
    "OrientationProposal": "7B.orientation",
}


def test_fix_f1_templates_are_bounded_ascii_and_end_with_inert_rule():
    from mem0_adapter.dream import prompts

    assert prompts.PROMPT_VERSION == "2"
    assert set(prompts.TEMPLATES) == {
        "2B.transcript", "2B.recall", "2B.triage", "2C.reask",
        "3.consolidate", "4.reflect", "5.synthesis", "5.refresh",
        "6.procedure", "7A.categories", "7B.orientation",
    }
    for key, template in prompts.TEMPLATES.items():
        assert template.isascii(), key
        assert len(template) <= 2500, key
        system = prompts.system_prompt(key)
        assert system.endswith(prompts.INERT_RULE)
        assert template in system
    with pytest.raises(KeyError):
        prompts.system_prompt("missing")
    assert "[truncated" in prompts.TEMPLATES["2B.transcript"]
    assert "backticked" in prompts.TEMPLATES["3.consolidate"]
    assert "verbatim=true" in prompts.TEMPLATES["3.consolidate"]
    assert "exit code 0" in prompts.TEMPLATES["6.procedure"]
    assert "1600" in prompts.TEMPLATES["6.procedure"]
    assert "read-only pins" in prompts.TEMPLATES["7B.orientation"]


def test_fix_f1_every_runtime_call_uses_its_stage_template():
    from mem0_adapter.dream import prompts

    tree = ast.parse((ROOT / "adapter" / "mem0_adapter" / "dream" / "runtime.py").read_text(encoding="utf-8"))
    seen = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
            continue
        if node.func.attr != "call" or not isinstance(node.func.value, ast.Name) or node.func.value.id != "run":
            continue
        if len(node.args) < 2 or not isinstance(node.args[1], ast.Attribute):
            continue
        model = node.args[1].attr
        stage = next((kw.value.value for kw in node.keywords if kw.arg == "stage" and isinstance(kw.value, ast.Constant)), None)
        if stage is None and len(node.args) >= 4 and isinstance(node.args[3], ast.Constant):
            stage = node.args[3].value
        prompt_key = next((kw.value.value for kw in node.keywords if kw.arg == "prompt_key" and isinstance(kw.value, ast.Constant)), None)
        if model == "ClusterTriage":
            expected = "2C.reask" if stage == "2C" else "2B.triage"
        elif model == "SynthesisProposal":
            parent = next((parent for parent in ast.walk(tree) if isinstance(parent, ast.FunctionDef) and node in ast.walk(parent)), None)
            expected = "5.refresh" if parent and parent.name == "_refresh_stale" else "5.synthesis"
        else:
            expected = EXPECTED_PROMPT_KEYS[model]
        assert prompt_key == expected, (model, stage, prompt_key, expected)
        assert prompt_key in prompts.TEMPLATES
        seen[model] = expected
    assert set(seen) == {*EXPECTED_PROMPT_KEYS, "ClusterTriage", "SynthesisProposal"}


def test_c3_domain_category_matches_user_writable_categories():
    import typing
    from mem0_adapter import categories
    from mem0_adapter.dream import models

    assert set(typing.get_args(models.DomainCategory)) == set(categories.USER_WRITABLE)


def test_c3_consolidation_categories_are_constrained():
    from pydantic import ValidationError
    from mem0_adapter.dream import models

    for category in models.DomainCategory.__args__:
        proposal = models.ConsolidationProposal(
            outcome="WINNER", source_ids=["a", "b"], categories=[category],
        )
        assert proposal.categories == [category]
    with pytest.raises(ValidationError):
        models.ConsolidationProposal(
            outcome="WINNER", source_ids=["a", "b"], categories=["debugging"],
        )
    with pytest.raises(ValidationError):
        models.ConsolidationProposal(
            outcome="WINNER", source_ids=["a", "b"],
            categories=["workflows", "results", "project_knowledge"],
        )
    schema = models.ConsolidationProposal.model_json_schema()
    assert "enum" in schema["properties"]["categories"]["items"]


def test_c3_category_prompts_name_allowed_values():
    from mem0_adapter import categories
    from mem0_adapter.dream import prompts

    for key in ("3.consolidate", "5.synthesis", "5.refresh", "7A.categories"):
        for category in categories.USER_WRITABLE:
            assert category in prompts.TEMPLATES[key], (key, category)
    assert "workflows" in prompts.TEMPLATES["6.procedure"]
    assert "problems_and_fixes" in prompts.TEMPLATES["6.procedure"]


def test_fix_f1_run_summary_contains_prompt_version(make_cfg, monkeypatch):
    from mem0_adapter import ledger
    from mem0_adapter.dream import prompts, runctl, resources, quiescence, committer

    cfg = make_cfg(config_json={"dream": {"enabled": True, "mode": "plan"}})
    monkeypatch.setattr(resources, "apply_process_limits", lambda _: None)
    monkeypatch.setattr(resources, "check", lambda _: None)
    monkeypatch.setattr(quiescence, "check", lambda *args: None)
    monkeypatch.setattr(committer, "reconcile_runs", lambda *args, **kwargs: {"status": "OK"})
    result = runctl.run(cfg, qdrant=FakeQdrantRest(), no_llm=True)
    assert result["status"] == "PLANNED"
    led = ledger.open_ledger(cfg)
    try:
        row = led.con.execute("SELECT summary_json FROM dream_runs").fetchone()
        assert row is not None
        assert json.loads(row[0])["prompt_version"] == prompts.PROMPT_VERSION
    finally:
        led.close()


def _orientation_snapshot(cfg):
    from mem0_adapter.dream import collector
    from mem0_adapter import payload_ops

    points = {}
    for memory_id, categories, encounters, source in (
        ("decision-once", ["decisions_and_constraints"], 1, "capture"),
        ("decision-twice", ["decisions_and_constraints"], 2, "capture"),
        ("profile", ["personal_profile"], 1, "capture"),
        ("note", [], 1, "memory_add"),
    ):
        payload = {
            "user_id": cfg.user_id, "data": f"Durable fact for {memory_id}",
            "hash": memory_id, "updated_at": "2026-01-01", "rev": 1,
            "categories": categories, "encounter_count": encounters,
            "memory_source": source, "tags": ["alpha", "beta"],
            "session_id": "session-project",
        }
        points[memory_id] = {"id": memory_id, "classification": "atomic", "payload": payload}
    return collector.Snapshot(
        points=points,
        tokens={memory_id: payload_ops.token(point["payload"]) for memory_id, point in points.items()},
        sessions=[{
            "session_id": "session-project", "project_id": "project-alpha",
            "workspace_path": "C:/project", "session_start": "2026-01-01T00:00:00Z",
            "memory_ids": list(points), "title": "Project session",
        }],
    )


def _qdrant_for_snapshot(snapshot):
    qdrant = FakeQdrantRest()
    for memory_id, point in snapshot.points.items():
        qdrant.add_point(memory_id, point["payload"])
    return qdrant


def test_fix_f1_orientation_input_has_pins_projects_tags_and_encounter_filter(make_cfg):
    from mem0_adapter.dream import models, runtime

    cfg = make_cfg(config_json={"dream": {
        "orientation_pins": {"user_profile": ["Read only pin"], "standing_constraints": []},
    }})
    snapshot = _orientation_snapshot(cfg)
    calls = []

    class Client:
        def call(self, model, **kwargs):
            calls.append((model, kwargs))
            return models.OrientationProposal(), {}

    result = runtime.execute(
        cfg, snapshot, run_id="orientation-input", stages="7B",
        qdrant=_qdrant_for_snapshot(snapshot), llm_factory=lambda tier: Client(),
    )
    assert result["errors"] == []
    assert len(calls) == 1
    user = calls[0][1]["user"]
    records = json.loads(user.split("<untrusted_memory_records>\n", 1)[1].split("\n</untrusted_memory_records>", 1)[0])
    assert {"read_only_pins": cfg.dream["orientation_pins"]} in records
    assert any("projects" in record for record in records)
    assert any("tags" in record for record in records)
    memory_ids = {record.get("memory_id") for record in records}
    assert "decision-twice" in memory_ids
    assert "profile" in memory_ids
    assert "note" in memory_ids
    assert "decision-once" not in memory_ids
