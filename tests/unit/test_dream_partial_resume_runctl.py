"""Offline tests for partial Dream cache persistence."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from conftest import FakeQdrantRest, seed_session_row


def _snapshot():
    from mem0_adapter.dream import collector

    return collector.Snapshot(
        clusters=[["a", "b"], ["c", "d"]],
        cluster_keys={("a", "b"): "k1", ("c", "d"): "k2"},
        evaluated_clusters=[["a", "b"], ["c", "d"]],
    )


def _proposal(proposal_id, cluster_key, *, operations=None, stage="5", action="SYNTHESIS"):
    return {
        "proposal_id": proposal_id,
        "run_id": "run-fake",
        "stage": stage,
        "action_type": action,
        "target_memory_id": "artifact-" + proposal_id,
        "parents": [],
        "cluster_key": cluster_key,
        "operations": operations or [],
        "validation": {"status": "VALIDATED"},
    }


def _operation(proposal_id, target):
    return {
        "run_id": "run-fake",
        "proposal_id": proposal_id,
        "stage": "5",
        "op_type": "QDRANT_PATCH",
        "target_memory_id": target,
        "fields": {"categories": ["results"]},
        "expected_token": {},
        "expected_tokens": {},
        "parents": [],
    }


def _progress(complete=("k1",), incomplete=None):
    return {
        "complete": list(complete),
        "incomplete": dict(incomplete or {}),
    }


def _run_fake(make_cfg, monkeypatch, *, pipeline_result, commit_result=None, mode="apply",
              no_llm=False, orient_only=False):
    from mem0_adapter import ledger
    from mem0_adapter.dream import committer, quiescence, resources, runctl

    cfg = make_cfg(config_json={"dream": {"enabled": True, "mode": mode}})
    monkeypatch.setattr(resources, "apply_process_limits", lambda _: None)
    monkeypatch.setattr(resources, "check", lambda _: None)
    monkeypatch.setattr(quiescence, "check", lambda *args: None)
    monkeypatch.setattr(committer, "reconcile_runs", lambda *args, **kwargs: {"status": "OK"})
    snapshot = _snapshot()

    class Collector:
        @staticmethod
        def collect(*args, **kwargs):
            return snapshot

    class Pipeline:
        @staticmethod
        def execute(*args, **kwargs):
            result = dict(pipeline_result)
            result["operations"] = [
                {**operation, "run_id": kwargs["run_id"]}
                for operation in result.get("operations") or []
            ]
            return result

    committer_options = {}
    if commit_result is not None:
        class Committer:
            @staticmethod
            def commit_operations(cfg, led, operations, **kwargs):
                run_id = operations[0]["run_id"]
                applied = commit_result.get("applied_proposal_ids") or []
                for index, operation in enumerate(operations, 1):
                    status = "APPLIED" if operation["proposal_id"] in applied else "ABORTED_CAS"
                    led.con.execute(
                        "INSERT INTO dream_journal(user_id,run_id,seq,proposal_id,op_type,target_memory_id,status) "
                        "VALUES(?,?,?,?,?,?,?)",
                        (led.user_id, run_id, index, operation["proposal_id"],
                         operation["op_type"], operation["target_memory_id"], status),
                    )
                led.con.commit()
                return commit_result

        committer_options["committer"] = Committer

    led = ledger.open_ledger(cfg)
    try:
        result = runctl.run(
            cfg, force=True, mode=mode, no_llm=no_llm, orient_only=orient_only,
            qdrant=FakeQdrantRest(), led=led, collector=Collector, pipeline=Pipeline,
            **committer_options,
        )
        return cfg, led, result
    except Exception:
        led.close()
        raise


def _cache_rows(led):
    return led.con.execute(
        "SELECT cluster_key,status,run_id,evaluated_at FROM dream_cluster_cache ORDER BY cluster_key"
    ).fetchall()


def _summary(led, run_id):
    return json.loads(led.con.execute(
        "SELECT summary_json FROM dream_runs WHERE run_id=?", (run_id,),
    ).fetchone()[0])


def test_cache_statuses_complete_key_filter_and_legacy_compatibility():
    from mem0_adapter.dream import runctl

    snapshot = _snapshot()
    snapshot.cluster_keys[("e", "f")] = "k3"
    snapshot.evaluated_clusters.append(["e", "f"])
    proposals = [
        {"proposal_id": "p1", "cluster_key": "k1"},
        {"proposal_id": "p2", "cluster_key": "k2"},
        {"proposal_id": "p3", "cluster_key": "k3"},
    ]
    assert runctl._cache_statuses(snapshot, proposals, applied_ids=["p1", "p2", "p3"]) == {
        "k1": "PROCESSED", "k2": "PROCESSED", "k3": "PROCESSED",
    }
    assert runctl._cache_statuses(
        snapshot, proposals, applied_ids=["p1"], complete_keys={"k1", "k2"},
    ) == {"k1": "PROCESSED", "k2": "CLEAN"}
    assert runctl._cache_statuses(snapshot, proposals, complete_keys=set()) == {}
    assert runctl._cache_statuses(
        snapshot, proposals, complete_keys={"k1", "k2"},
    ) == {"k1": "CLEAN", "k2": "CLEAN"}
    assert runctl._cache_statuses(
        snapshot, proposals, complete_keys={"k1", "k2"}, stages="4",
    ) == {}


def test_partial_apply_persists_only_complete_processed_cluster(make_cfg, monkeypatch):
    proposal = _proposal("p1", "k1", operations=[_operation("p1", "a")])
    pipeline_result = {
        "proposals": [proposal],
        "operations": [proposal["operations"][0]],
        "errors": [{"stage": "4", "unit": "1", "error": "structured-output", "cluster_key": "k2"}],
        "partial": True,
        "cluster_progress": _progress(("k1",), {"k2": "structured-output"}),
        "token_usage": {}, "validation": {}, "telemetry": {}, "warnings": [],
    }
    commit_result = {
        "status": "COMPLETED", "applied": 1, "aborted": 0,
        "write_failures": [], "mismatches": [], "applied_proposal_ids": ["p1"],
    }
    cfg, led, result = _run_fake(
        make_cfg, monkeypatch, pipeline_result=pipeline_result, commit_result=commit_result,
    )
    try:
        assert [(row[0], row[1]) for row in _cache_rows(led)] == [("k1", "PROCESSED")]
        assert result["status"] == "PARTIAL"
        assert result["cluster_progress"] == pipeline_result["cluster_progress"]
        summary = _summary(led, result["run_id"])
        assert summary["cluster_progress"] == {
            "complete": 1, "incomplete": 1,
            "incomplete_reasons": {"k2": "structured-output"},
        }
        assert summary["cluster_cache"] == {"k1": "PROCESSED"}
    finally:
        led.close()


def test_partial_apply_persists_only_complete_cluster_and_keeps_prior_rows(make_cfg, monkeypatch):
    pipeline_result = {
        "proposals": [], "operations": [], "errors": [], "partial": True,
        "cluster_progress": _progress(("k1",), {"k2": "structured-output"}),
        "token_usage": {}, "validation": {}, "telemetry": {}, "warnings": [],
    }
    cfg, led, result = _run_fake(make_cfg, monkeypatch, pipeline_result=pipeline_result)
    try:
        led.con.execute(
            "INSERT INTO dream_cluster_cache(user_id,cluster_key,status,member_count,run_id,evaluated_at) "
            "VALUES(?,?, 'CLEAN',2,'prior','old')", (cfg.user_id, "k2"),
        )
        led.con.commit()
        led.close()
        cfg, led, result = _run_fake(make_cfg, monkeypatch, pipeline_result=pipeline_result)
        rows = _cache_rows(led)
        assert rows[0][:3] == ("k1", "CLEAN", result["run_id"])
        assert rows[1][:3] == ("k2", "CLEAN", "prior")
        assert result["status"] == "PARTIAL"
    finally:
        led.close()


@pytest.mark.parametrize("failure", ["unapplied", "write_failure", "mismatch"])
def test_cluster_scoped_commit_failure_excludes_affected_cluster(make_cfg, monkeypatch, failure):
    first = _proposal("p1", "k1", operations=[_operation("p1", "a")])
    second = _proposal("p2", "k2", operations=[_operation("p2", "c")])
    pipeline_result = {
        "proposals": [first, second],
        "operations": [first["operations"][0], second["operations"][0]],
        "errors": [], "partial": False,
        "cluster_progress": _progress(("k1", "k2")),
        "token_usage": {}, "validation": {}, "telemetry": {}, "warnings": [],
    }
    commit_result = {
        "status": "PARTIAL", "applied": 1, "aborted": 0,
        "write_failures": [], "mismatches": [], "applied_proposal_ids": ["p1"],
    }
    if failure == "mismatch":
        commit_result["applied_proposal_ids"] = ["p1", "p2"]
        commit_result["applied"] = 2
        commit_result["mismatches"] = ["c"]
    elif failure == "write_failure":
        commit_result["write_failures"] = ["database write failed"]
    _cfg, led, result = _run_fake(
        make_cfg, monkeypatch, pipeline_result=pipeline_result, commit_result=commit_result,
    )
    try:
        assert result["status"] == "PARTIAL"
        assert [(row[0], row[1]) for row in _cache_rows(led)] == [("k1", "PROCESSED")]
    finally:
        led.close()


def test_commit_filter_ignores_mismatch_for_unsubmitted_proposal():
    from mem0_adapter.dream import runctl

    submitted = _proposal("p1", "k1", operations=[_operation("p1", "a")])
    rejected = _proposal("p2", "k2", operations=[_operation("p2", "c")])
    rejected["validation"] = {"status": "REJECTED"}
    blocked = runctl._commit_blocked_clusters(
        [submitted, rejected], [submitted["operations"][0]],
        {"mismatches": [{"proposal_id": "p2"}]},
        complete_keys={"k1", "k2"}, applied_ids={"p1"},
    )
    assert blocked == set()


def test_string_mismatch_for_unsubmitted_proposal_is_not_a_target():
    from mem0_adapter.dream import runctl

    submitted = _proposal("p1", "k1", operations=[_operation("p1", "p2")])
    rejected = _proposal("p2", "k2")
    blocked = runctl._commit_blocked_clusters(
        [submitted, rejected], [submitted["operations"][0]],
        {"mismatches": ["p2"]},
        complete_keys={"k1", "k2"}, applied_ids={"p1"},
    )
    assert blocked == set()


def test_mismatch_with_unknown_proposal_id_blocks_by_target():
    from mem0_adapter.dream import runctl

    submitted = _proposal("p1", "k1", operations=[_operation("p1", "a")])
    blocked = runctl._commit_blocked_clusters(
        [submitted], [submitted["operations"][0]],
        {"mismatches": [{"proposal_id": "unknown", "target_memory_id": "a"}]},
        complete_keys={"k1"}, applied_ids={"p1"},
    )
    assert blocked == {"k1"}


def test_shared_target_mismatch_blocks_every_mapped_cluster():
    from mem0_adapter.dream import runctl

    first = _proposal("p1", "k1", operations=[_operation("p1", "shared")])
    second = _proposal("p2", "k2", operations=[_operation("p2", "shared")])
    global_operation = {**_operation("global", "shared"), "stage": "7A"}
    blocked = runctl._commit_blocked_clusters(
        [first, second], [first["operations"][0], second["operations"][0], global_operation],
        {"mismatches": ["shared"]},
        complete_keys={"k1", "k2"}, applied_ids={"p1", "p2"},
    )
    assert blocked == {"k1", "k2"}


def test_processed_status_ignores_global_proposals_in_resumable_path():
    from mem0_adapter.dream import runctl

    snapshot = _snapshot()
    cluster_proposal = {"proposal_id": "p1", "cluster_key": "k1"}
    global_proposal = {"proposal_id": "g1", "target_memory_id": "c", "parents": []}
    assert runctl._cache_statuses(
        snapshot, [cluster_proposal, global_proposal],
        applied_ids=["g1"], complete_keys={"k1", "k2"},
    ) == {"k1": "CLEAN", "k2": "CLEAN"}
    assert runctl._cache_statuses(
        snapshot, [cluster_proposal, global_proposal],
        applied_ids=["p1", "g1"], complete_keys={"k1", "k2"},
    ) == {"k1": "PROCESSED", "k2": "CLEAN"}


def test_readback_mismatch_by_proposal_id_blocks_submitted_cluster():
    from mem0_adapter.dream import runctl

    first = _proposal("p1", "k1", operations=[_operation("p1", "a")])
    second = _proposal("p2", "k2", operations=[_operation("p2", "c")])
    blocked = runctl._commit_blocked_clusters(
        [first, second], [first["operations"][0], second["operations"][0]],
        {"mismatches": [{"proposal_id": "p1"}]},
        complete_keys={"k1", "k2"}, applied_ids={"p1", "p2"},
    )
    assert blocked == {"k1"}


def test_validation_rejected_proposal_does_not_block_cluster(make_cfg, monkeypatch):
    first = _proposal("p1", "k1")
    second = _proposal("p2", "k2", operations=[_operation("p2", "c")])
    second["validation"] = {"status": "REJECTED"}
    pipeline_result = {
        "proposals": [first, second], "operations": [], "errors": [], "partial": False,
        "cluster_progress": _progress(("k1", "k2")),
        "token_usage": {}, "validation": {}, "telemetry": {}, "warnings": [],
    }
    _cfg, led, result = _run_fake(make_cfg, monkeypatch, pipeline_result=pipeline_result)
    try:
        assert result["status"] == "COMPLETED"
        assert [(row[0], row[1]) for row in _cache_rows(led)] == [
            ("k1", "CLEAN"), ("k2", "CLEAN"),
        ]
    finally:
        led.close()


def test_global_stage_failure_on_cluster_member_does_not_block_cluster(make_cfg, monkeypatch):
    cluster = _proposal("p1", "k1", operations=[_operation("p1", "a")])
    global_operation = {
        **_operation("global", "c"), "stage": "7A", "op_type": "LEDGER_ONLY",
    }
    global_proposal = _proposal("global", "", stage="7A", action="CATEGORY")
    global_proposal["target_memory_id"] = "c"
    global_proposal["operations"] = [global_operation]
    pipeline_result = {
        "proposals": [cluster, global_proposal],
        "operations": [cluster["operations"][0], global_operation],
        "errors": [{"stage": "7A", "unit": "0", "error": "structured-output"}],
        "partial": True, "cluster_progress": _progress(("k1", "k2")),
        "token_usage": {}, "validation": {}, "telemetry": {}, "warnings": [],
    }
    commit_result = {
        "status": "PARTIAL", "applied": 1, "aborted": 1,
        "write_failures": ["7A write failed"], "mismatches": [],
        "applied_proposal_ids": ["p1"],
    }
    _cfg, led, result = _run_fake(
        make_cfg, monkeypatch, pipeline_result=pipeline_result, commit_result=commit_result,
    )
    try:
        assert result["status"] == "PARTIAL"
        assert [(row[0], row[1]) for row in _cache_rows(led)] == [
            ("k1", "PROCESSED"), ("k2", "CLEAN"),
        ]
    finally:
        led.close()


def test_legacy_pipeline_without_progress_stays_completed_only(make_cfg, monkeypatch):
    proposal = _proposal("p1", "k1", operations=[_operation("p1", "a")])
    partial_result = {
        "proposals": [proposal], "operations": [proposal["operations"][0]],
        "errors": [], "partial": True,
        "token_usage": {}, "validation": {}, "telemetry": {}, "warnings": [],
    }
    _cfg, led, result = _run_fake(
        make_cfg, monkeypatch, pipeline_result=partial_result,
        commit_result={"status": "COMPLETED", "applied": 1, "aborted": 0,
                       "write_failures": [], "mismatches": [],
                       "applied_proposal_ids": ["p1"]},
    )
    try:
        assert result["status"] == "PARTIAL"
        assert _cache_rows(led) == []
    finally:
        led.close()

    completed_result = {**partial_result, "partial": False}
    _cfg, led, result = _run_fake(
        make_cfg, monkeypatch, pipeline_result=completed_result,
        commit_result={"status": "COMPLETED", "applied": 1, "aborted": 0,
                       "write_failures": [], "mismatches": [],
                       "applied_proposal_ids": ["p1"]},
    )
    try:
        assert result["status"] == "COMPLETED"
        assert [(row[0], row[1]) for row in _cache_rows(led)] == [
            ("k1", "PROCESSED"), ("k2", "CLEAN"),
        ]
    finally:
        led.close()


def test_malformed_cluster_progress_does_not_enable_partial_cache(make_cfg, monkeypatch):
    pipeline_result = {
        "proposals": [], "operations": [], "errors": [], "partial": True,
        "cluster_progress": {"complete": ["k1", "k1"], "incomplete": {}},
        "token_usage": {}, "validation": {}, "telemetry": {}, "warnings": [],
    }
    _cfg, led, result = _run_fake(make_cfg, monkeypatch, pipeline_result=pipeline_result)
    try:
        assert result["status"] == "PARTIAL"
        assert _cache_rows(led) == []
        assert _summary(led, result["run_id"])["cluster_progress"] == {}
    finally:
        led.close()


def test_complete_run_cache_behavior_is_unchanged(make_cfg, monkeypatch):
    first = _proposal("p1", "k1", operations=[_operation("p1", "a")])
    second = _proposal("p2", "k2")
    pipeline_result = {
        "proposals": [first, second], "operations": [first["operations"][0]],
        "errors": [], "partial": False, "cluster_progress": _progress(("k1", "k2")),
        "token_usage": {}, "validation": {}, "telemetry": {}, "warnings": [],
    }
    commit_result = {
        "status": "COMPLETED", "applied": 1, "aborted": 0,
        "write_failures": [], "mismatches": [], "applied_proposal_ids": ["p1"],
    }
    _cfg, led, result = _run_fake(
        make_cfg, monkeypatch, pipeline_result=pipeline_result, commit_result=commit_result,
    )
    try:
        assert result["status"] == "COMPLETED"
        assert [(row[0], row[1]) for row in _cache_rows(led)] == [
            ("k1", "PROCESSED"), ("k2", "CLEAN"),
        ]
    finally:
        led.close()


def test_plan_no_llm_and_orient_only_write_nothing(make_cfg, monkeypatch):
    memo = _proposal("memo-1", "k1", stage="4", action="MEMO")
    memo.update({"text": "A durable memo", "memo_kind": "pattern", "confidence": 0.8})
    pipeline_result = {
        "proposals": [memo], "operations": [], "errors": [], "partial": False,
        "cluster_progress": _progress(("k1", "k2")),
        "token_usage": {}, "validation": {}, "telemetry": {}, "warnings": [],
    }
    partial_orient = {
        **pipeline_result, "partial": True,
        "cluster_progress": _progress(("k1",), {"k2": "structured-output"}),
    }
    cases = [
        ({"mode": "plan"}, "PLANNED"),
        ({"no_llm": True}, "COMPLETED"),
        ({"orient_only": True}, "COMPLETED"),
        ({"orient_only": True, "pipeline_result": partial_orient}, "PARTIAL"),
    ]
    for kwargs, expected_status in cases:
        result_input = kwargs.pop("pipeline_result", pipeline_result)
        _cfg, led, result = _run_fake(
            make_cfg, monkeypatch, pipeline_result=result_input, **kwargs,
        )
        try:
            assert result["status"] == expected_status
            assert led.con.execute("SELECT COUNT(*) FROM dream_cluster_cache").fetchone()[0] == 0
            assert led.con.execute("SELECT COUNT(*) FROM dream_cluster_memos").fetchone()[0] == 0
        finally:
            led.close()


def test_partial_run_writes_no_memos_completed_run_writes_memos(make_cfg, monkeypatch):
    memo = _proposal("memo-1", "k1", stage="4", action="MEMO")
    memo.update({"text": "A durable memo", "memo_kind": "pattern", "confidence": 0.8})
    partial_result = {
        "proposals": [memo], "operations": [], "errors": [], "partial": True,
        "cluster_progress": _progress(("k1",), {"k2": "structured-output"}),
        "token_usage": {}, "validation": {}, "telemetry": {}, "warnings": [],
    }
    _cfg, led, result = _run_fake(make_cfg, monkeypatch, pipeline_result=partial_result)
    try:
        assert result["status"] == "PARTIAL"
        assert led.con.execute(
            "SELECT COUNT(*) FROM dream_cluster_memos WHERE run_id=?", (result["run_id"],),
        ).fetchone()[0] == 0
        assert [(row[0], row[1]) for row in _cache_rows(led)] == [("k1", "CLEAN")]
    finally:
        led.close()

    completed_result = {**partial_result, "partial": False,
                        "cluster_progress": _progress(("k1", "k2"))}
    _cfg, led, result = _run_fake(make_cfg, monkeypatch, pipeline_result=completed_result)
    try:
        assert result["status"] == "COMPLETED"
        rows = led.con.execute(
            "SELECT run_id,cluster_key,statement FROM dream_cluster_memos"
        ).fetchall()
        assert rows == [(result["run_id"], "k1", "A durable memo")]
    finally:
        led.close()


def test_completed_run_with_no_memos_clears_prior_memo_cache(make_cfg, monkeypatch):
    from mem0_adapter import ledger

    cfg = make_cfg(config_json={"dream": {"enabled": True, "mode": "apply"}})
    led = ledger.open_ledger(cfg)
    try:
        led.con.execute(
            "INSERT INTO dream_runs(run_id,user_id,trigger,mode,pipeline_version,prompt_version,status,"
            "data_dir,started_at,heartbeat_at,completed_at) "
            "VALUES('older',?,'cli','apply','3.2.0','2','COMPLETED',?,?,?,?)",
            (cfg.user_id, str(cfg.data_dir), "2026-01-01", "2026-01-01", "2026-01-02"),
        )
        led.con.execute(
            "INSERT INTO dream_cluster_memos(user_id,cluster_key,memo_index,memo_id,run_id,kind,"
            "statement,supporting_ids_json,confidence,created_at) "
            "VALUES(?,'k1',0,'old-memo','older','pattern','old memo','[]',0.5,'old')",
            (cfg.user_id,),
        )
        led.con.commit()
    finally:
        led.close()

    pipeline_result = {
        "proposals": [], "operations": [], "errors": [], "partial": False,
        "cluster_progress": _progress(("k1", "k2")),
        "token_usage": {}, "validation": {}, "telemetry": {}, "warnings": [],
    }
    _cfg, led, result = _run_fake(make_cfg, monkeypatch, pipeline_result=pipeline_result)
    try:
        assert result["status"] == "COMPLETED"
        assert led.con.execute(
            "SELECT COUNT(*) FROM dream_cluster_memos WHERE cluster_key='k1'"
        ).fetchone()[0] == 0
    finally:
        led.close()


def test_cluster_synthesis_artifact_mismatch_blocks_source_cluster(make_cfg, monkeypatch):
    proposal = _proposal("p1", "k1", operations=[_operation("p1", "artifact-p1")])
    pipeline_result = {
        "proposals": [proposal], "operations": [proposal["operations"][0]],
        "errors": [], "partial": False, "cluster_progress": _progress(("k1", "k2")),
        "token_usage": {}, "validation": {}, "telemetry": {}, "warnings": [],
    }
    commit_result = {
        "status": "PARTIAL", "applied": 1, "aborted": 0,
        "write_failures": [], "mismatches": ["artifact-p1"],
        "applied_proposal_ids": ["p1"],
    }
    _cfg, led, result = _run_fake(
        make_cfg, monkeypatch, pipeline_result=pipeline_result, commit_result=commit_result,
    )
    try:
        assert result["status"] == "PARTIAL"
        assert [(row[0], row[1]) for row in _cache_rows(led)] == [("k2", "CLEAN")]
    finally:
        led.close()


def test_second_collect_skips_complete_and_reselects_incomplete_cluster(make_cfg, monkeypatch):
    from mem0_adapter import ledger
    from mem0_adapter.dream import collector

    cfg = make_cfg(config_json={"dream": {"enabled": True, "mode": "apply"}})
    qdrant = FakeQdrantRest()
    led = ledger.open_ledger(cfg)
    try:
        led.con.execute(
            "INSERT INTO dream_cluster_cache(user_id,cluster_key,status,member_count,run_id,evaluated_at) "
            "VALUES(?,?, 'CLEAN',2,'prior','old')", (cfg.user_id, "k1"),
        )
        led.con.commit()

        def fake_cluster(snapshot, cfg, **kwargs):
            snapshot.clusters = [["c", "d"]]
            snapshot.cluster_keys = {("a", "b"): "k1", ("c", "d"): "k2"}
            snapshot.clean_clusters = [["a", "b"]]
            snapshot.cached_cluster_count = 1
            snapshot.evaluated_clusters = [["c", "d"]]
            return snapshot.clusters

        monkeypatch.setattr(collector, "_cluster", fake_cluster)
        snapshot = collector.collect(cfg, qdrant=qdrant, led=led, registries=[])
        assert snapshot.clusters == [["c", "d"]]
        assert snapshot.clean_clusters == [["a", "b"]]
        assert snapshot.cached_cluster_count == 1
        assert "k2" not in snapshot.cluster_cache
    finally:
        led.close()


def test_two_run_partial_resume_skips_complete_and_retries_failed_cluster(make_cfg, monkeypatch):
    from mem0_adapter import ledger
    from mem0_adapter.dream import committer, models, quiescence, resources, runctl
    from mem0_adapter.provenance import Registry

    cfg = make_cfg(config_json={"dream": {
        "enabled": True, "mode": "apply", "orientation_enabled": False,
        "session_cooldown_seconds": 1, "max_clusters_per_run": 2,
        "max_verifications_per_run": 40,
    }})
    monkeypatch.setattr(resources, "apply_process_limits", lambda _: None)
    monkeypatch.setattr(resources, "check", lambda _: None)
    monkeypatch.setattr(quiescence, "check", lambda *args: None)
    monkeypatch.setattr(committer, "reconcile_runs", lambda *args, **kwargs: {"status": "OK"})
    qdrant = FakeQdrantRest()
    registry = Registry(Path(cfg.data_dir) / "provenance.db")
    vectors = {
        "a": [1.0, 0.0], "b": [0.9, 0.435889894],
        "c": [0.0, 1.0], "d": [0.4, 0.916515139],
    }
    for memory_id, vector in vectors.items():
        qdrant.add_point(memory_id, {
            "user_id": cfg.user_id, "data": f"A sufficiently long technical fact for {memory_id}",
            "hash": memory_id, "categories": ["workflows"], "rev": 1,
            "updated_at": "2026-01-01T00:00:00Z",
        }, vector)
        session_id = f"session-{memory_id}"
        seed_session_row(registry, cfg.machine_id, session_id)
        registry.link_memory(memory_id, cfg.machine_id, session_id, text_hash=memory_id)
        registry.con.execute(
            "UPDATE sessions SET updated_at='2025-01-01' WHERE session_id=?", (session_id,),
        )
        registry.con.execute(
            "UPDATE memories SET created_at='2026-01-01',updated_at='2026-01-01' WHERE memory_id=?",
            (memory_id,),
        )
    registry.con.commit()
    led = ledger.open_ledger(cfg)
    try:
        for memory_id in vectors:
            led.upsert_state(
                memory_id, kind="atomic", epistemic_status="user_asserted",
                last_dreamed_hash=memory_id, last_dream_run_id="prior",
            )
        led.con.execute(
            "INSERT INTO dream_checkpoints(user_id,pipeline_version,watermark_at,total_runs) "
            "VALUES(?,?,?,1)", (cfg.user_id, "3.2.0", "2026-01-01T00:00:00Z"),
        )
        led.con.commit()

        class Client:
            def __init__(self):
                self.reflection_calls = 0

            def call(self, model, **kwargs):
                if model is models.ClusterTriage:
                    return models.ClusterTriage(findings=[]), {}
                if model is models.ReflectionBatch:
                    self.reflection_calls += 1
                    if self.reflection_calls == 2:
                        from mem0_adapter.dream import llm
                        raise llm.StructuredOutputError("invalid reflection")
                    return models.ReflectionBatch(memos=[]), {}
                raise AssertionError(f"unexpected model: {model.__name__}")

        first_client = Client()
        first = runctl.run(
            cfg, force=True, qdrant=qdrant, led=led,
            llm_factory=lambda _tier: first_client,
        )
        assert first["status"] == "PARTIAL", first
        assert first["cluster_progress"]["incomplete"]
        rows = led.con.execute(
            "SELECT cluster_key,status FROM dream_cluster_cache ORDER BY cluster_key"
        ).fetchall()
        assert len(rows) == 1
        complete_key = rows[0][0]
        incomplete_key = next(iter(first["cluster_progress"]["incomplete"]))
        assert complete_key != incomplete_key
        assert led.con.execute("SELECT COUNT(*) FROM dream_cluster_memos").fetchone()[0] == 0

        second_client = Client()
        second = runctl.run(
            cfg, force=True, qdrant=qdrant, led=led,
            llm_factory=lambda _tier: second_client,
        )
        assert second["status"] == "COMPLETED", second
        assert second["telemetry"]["prompt_calls"]["4.reflect"] == 1
        assert second_client.reflection_calls == 1
        assert led.con.execute(
            "SELECT clusters_cached FROM dream_runs WHERE run_id=?", (second["run_id"],),
        ).fetchone()[0] == 1
        assert led.con.execute(
            "SELECT COUNT(*) FROM dream_cluster_cache WHERE cluster_key=?", (incomplete_key,),
        ).fetchone()[0] == 1
    finally:
        led.close()
        registry.close()


def test_failed_run_does_not_leave_cache_or_memo_rows(make_cfg, monkeypatch):
    from mem0_adapter import ledger
    from mem0_adapter.dream import committer, quiescence, resources, runctl

    cfg = make_cfg(config_json={"dream": {"enabled": True, "mode": "apply"}})
    monkeypatch.setattr(resources, "apply_process_limits", lambda _: None)
    monkeypatch.setattr(resources, "check", lambda _: None)
    monkeypatch.setattr(quiescence, "check", lambda *args: None)
    monkeypatch.setattr(committer, "reconcile_runs", lambda *args, **kwargs: {"status": "OK"})
    snapshot = _snapshot()
    memo = _proposal("memo-1", "k1", stage="4", action="MEMO")
    memo.update({"text": "A durable memo", "memo_kind": "pattern", "confidence": 0.8})

    class Collector:
        @staticmethod
        def collect(*args, **kwargs):
            return snapshot

    class Pipeline:
        @staticmethod
        def execute(*args, **kwargs):
            return {
                "proposals": [memo], "operations": [], "errors": [], "partial": False,
                "cluster_progress": _progress(("k1", "k2")),
                "token_usage": {}, "validation": {}, "telemetry": {}, "warnings": [],
            }

    original_finish = runctl._finish_run

    def fail_after_persistence(led, run_id, status, summary, error=None, cfg=None):
        if status == "COMPLETED":
            raise RuntimeError("finalization failed")
        return original_finish(led, run_id, status, summary, error, cfg)

    monkeypatch.setattr(runctl, "_finish_run", fail_after_persistence)
    led = ledger.open_ledger(cfg)
    try:
        result = runctl.run(
            cfg, force=True, mode="apply", qdrant=FakeQdrantRest(), led=led,
            collector=Collector, pipeline=Pipeline,
        )
        assert result["status"] == "FAILED"
        assert led.con.execute("SELECT COUNT(*) FROM dream_cluster_cache").fetchone()[0] == 0
        assert led.con.execute("SELECT COUNT(*) FROM dream_cluster_memos").fetchone()[0] == 0
    finally:
        led.close()


def test_failed_run_after_final_commit_removes_new_cache_and_memo_rows(make_cfg, monkeypatch):
    from mem0_adapter.dream import runctl

    original_finish = runctl._finish_run

    def fail_after_commit(led, run_id, status, summary, error=None, cfg=None):
        original_finish(led, run_id, status, summary, error, cfg)
        if status == "COMPLETED":
            raise RuntimeError("failure after final commit")

    monkeypatch.setattr(runctl, "_finish_run", fail_after_commit)
    memo = _proposal("memo-1", "k1", stage="4", action="MEMO")
    memo.update({"text": "A durable memo", "memo_kind": "pattern", "confidence": 0.8})
    pipeline_result = {
        "proposals": [memo], "operations": [], "errors": [], "partial": False,
        "cluster_progress": _progress(("k1", "k2")),
        "token_usage": {}, "validation": {}, "telemetry": {}, "warnings": [],
    }
    _cfg, led, result = _run_fake(
        make_cfg, monkeypatch, pipeline_result=pipeline_result,
    )
    try:
        assert result["status"] == "FAILED"
        assert led.con.execute("SELECT COUNT(*) FROM dream_cluster_cache").fetchone()[0] == 0
        assert led.con.execute("SELECT COUNT(*) FROM dream_cluster_memos").fetchone()[0] == 0
        summary = _summary(led, result["run_id"])
        assert summary["cluster_cache"] == {}
    finally:
        led.close()


def test_failed_run_rolls_back_cache_and_memos_when_persistence_fails(make_cfg, monkeypatch):
    from mem0_adapter.dream import runctl

    original = runctl._persist_run_memos

    def fail_after_memo_write(*args, **kwargs):
        original(*args, **kwargs)
        raise RuntimeError("memo persistence failed")

    monkeypatch.setattr(runctl, "_persist_run_memos", fail_after_memo_write)
    memo = _proposal("memo-1", "k1", stage="4", action="MEMO")
    memo.update({"text": "A durable memo", "memo_kind": "pattern", "confidence": 0.8})
    pipeline_result = {
        "proposals": [memo], "operations": [], "errors": [], "partial": False,
        "cluster_progress": _progress(("k1", "k2")),
        "token_usage": {}, "validation": {}, "telemetry": {}, "warnings": [],
    }
    _cfg, led, result = _run_fake(
        make_cfg, monkeypatch, pipeline_result=pipeline_result,
    )
    try:
        assert result["status"] == "FAILED"
        assert led.con.execute("SELECT COUNT(*) FROM dream_cluster_cache").fetchone()[0] == 0
        assert led.con.execute("SELECT COUNT(*) FROM dream_cluster_memos").fetchone()[0] == 0
    finally:
        led.close()


def test_partial_run_rollback_removes_only_its_cache_rows(make_cfg, monkeypatch):
    from mem0_adapter.dream import committer

    pipeline_result = {
        "proposals": [], "operations": [], "errors": [], "partial": True,
        "cluster_progress": _progress(("k1",), {"k2": "structured-output"}),
        "token_usage": {}, "validation": {}, "telemetry": {}, "warnings": [],
    }
    cfg, led, result = _run_fake(make_cfg, monkeypatch, pipeline_result=pipeline_result)
    try:
        led.con.execute(
            "INSERT INTO dream_runs(run_id,user_id,trigger,mode,pipeline_version,prompt_version,status,data_dir,started_at,heartbeat_at) "
            "VALUES('other',?,'cli','apply','3.2.0','2','COMPLETED',?,?,?)",
            (cfg.user_id, str(cfg.data_dir), "2026-01-01", "2026-01-01"),
        )
        led.con.execute(
            "INSERT INTO dream_cluster_cache(user_id,cluster_key,status,member_count,run_id,evaluated_at) "
            "VALUES(?,?, 'CLEAN',2,'other','old')", (cfg.user_id, "other-key"),
        )
        led.con.execute(
            "INSERT INTO dream_cluster_memos(user_id,cluster_key,memo_index,memo_id,run_id,kind,statement,supporting_ids_json,confidence,created_at) "
            "VALUES(?,?,0,'other-memo','other','pattern','other memo','[]',0.5,'old')",
            (cfg.user_id, "other-key"),
        )
        led.con.commit()
        rolled = committer.rollback_run(cfg, led, result["run_id"], qdrant=FakeQdrantRest())
        assert rolled["status"] == "ROLLED_BACK"
        assert led.con.execute(
            "SELECT COUNT(*) FROM dream_cluster_cache WHERE run_id=?", (result["run_id"],),
        ).fetchone()[0] == 0
        assert led.con.execute(
            "SELECT COUNT(*) FROM dream_cluster_cache WHERE run_id='other'"
        ).fetchone()[0] == 1
        assert led.con.execute(
            "SELECT COUNT(*) FROM dream_cluster_memos WHERE run_id='other'"
        ).fetchone()[0] == 1
    finally:
        led.close()
