"""PATCH-DREAM-007 telemetry and cluster-cache regressions."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
for _p in (ROOT / "adapter", ROOT / "adapter" / "core"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from conftest import FakeQdrantRest, seed_session_row


def _fresh_env() -> dict[str, str]:
    env = os.environ.copy()
    env.pop("MEM0_TELEMETRY", None)
    paths = [str(ROOT / "adapter"), str(ROOT / "adapter" / "core")]
    if env.get("PYTHONPATH"):
        paths.append(env["PYTHONPATH"])
    env["PYTHONPATH"] = os.pathsep.join(paths)
    return env


def test_p7_1_dream_cli_disables_mem0_telemetry(make_cfg, monkeypatch):
    from mem0_adapter import status
    from mem0_adapter.dream import cli, scheduler

    cfg = make_cfg()
    monkeypatch.delenv("MEM0_TELEMETRY", raising=False)
    monkeypatch.setattr(cli, "_config", lambda _data_dir: cfg)
    monkeypatch.setattr(cli, "_print", lambda *args: None)
    monkeypatch.setattr(status, "status_report", lambda **kwargs: {})
    monkeypatch.setattr(scheduler, "status", lambda _cfg: {})
    assert cli.main(["status"]) == 0
    assert os.environ.get("MEM0_TELEMETRY") == "false"


def test_p7_1_telemetry_guard_overrides_explicit_true(monkeypatch):
    from mem0_adapter import platforms

    monkeypatch.setenv("MEM0_TELEMETRY", "true")
    platforms.disable_mem0_telemetry()
    assert os.environ.get("MEM0_TELEMETRY") == "false"


@pytest.mark.parametrize("module", [
    "mem0_adapter.dispatcher",
    "mem0_adapter.conversation_mcp",
    "mem0_adapter.handoff",
    "mem0_adapter.backfill",
    "mem0_adapter.bridge",
    "mem0_adapter.dream.runtime",
    "mem0_adapter.autoschedule",
    "mem0_adapter.eval",
    "mem0_adapter.install",
    "mem0_adapter.status",
    "mem0_adapter.llm_provider",
    "mem0_adapter.local_swap",
    "mem0_adapter.session_context",
    "mem0_adapter.mcp_audit",
])
def test_p7_1_entry_point_import_disables_telemetry(module):
    script = (
        "import os; "
        f"import {module}; "
        "print(os.environ.get('MEM0_TELEMETRY'))"
    )
    result = subprocess.run(
        [sys.executable, "-c", script], env=_fresh_env(),
        capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip().splitlines()[-1] == "false"


def _seed_cluster(cfg):
    from mem0_adapter.provenance import Registry

    qdrant = FakeQdrantRest()
    for memory_id, vector in (("m1", [1.0, 0.0]), ("m2", [0.9, 0.1])):
        qdrant.add_point(memory_id, {
            "user_id": cfg.user_id, "data": memory_id, "hash": memory_id,
            "updated_at": "2026-01-01", "rev": 1,
        }, vector)
    registry = Registry(Path(cfg.data_dir) / "provenance.db")
    seed_session_row(registry, cfg.machine_id, "session")
    for memory_id in ("m1", "m2"):
        registry.link_memory(
            memory_id, cfg.machine_id, "session", event_range=(0, 0), text_hash=memory_id,
        )
    registry.con.execute(
        "UPDATE sessions SET updated_at='2025-01-01T00:00:00Z' WHERE session_id='session'"
    )
    registry.con.commit()
    return qdrant, registry


def _run_cluster_apply(cfg, qdrant, registry, led, monkeypatch, *, no_llm):
    from mem0_adapter.dream import collector, committer, quiescence, resources, runctl

    monkeypatch.setattr(resources, "apply_process_limits", lambda _cfg: None)
    monkeypatch.setattr(resources, "check", lambda _cfg: None)
    monkeypatch.setattr(quiescence, "check", lambda *args: None)
    monkeypatch.setattr(committer, "reconcile_runs", lambda *args, **kwargs: {"status": "OK"})
    snapshots = []

    class Collector:
        @staticmethod
        def collect(_cfg, **kwargs):
            return collector.collect(
                cfg, qdrant=qdrant, led=kwargs["led"], registries=[registry],
                run_started_at=kwargs["run_started_at"],
                with_vector=kwargs.get("with_vector", True),
                plan_cache=kwargs.get("plan_cache", False),
                started_at=kwargs.get("started_at"),
            )

    class Pipeline:
        @staticmethod
        def execute(_cfg, snapshot, **kwargs):
            snapshots.append(snapshot)
            return {
                "proposals": [], "operations": [], "errors": [], "llm_calls": 0,
                "token_usage": {}, "validation": {"status": "VALIDATED"},
                "partial": False, "antiborges": {},
            }

    result = runctl.run(
        cfg, force=True, mode="apply", no_llm=no_llm, qdrant=qdrant, led=led,
        collector=Collector, pipeline=Pipeline,
    )
    return result, snapshots


def _cache_rows(led):
    return led.con.execute(
        "SELECT cluster_key,status,run_id FROM dream_cluster_cache WHERE user_id=?",
        (led.user_id,),
    ).fetchall()


def test_p7_2_rollback_deletes_cache_and_reevaluates_clusters(make_cfg, monkeypatch):
    from mem0_adapter import ledger
    from mem0_adapter.dream import collector, committer

    cfg = make_cfg(config_json={"dream": {"enabled": True, "mode": "apply"}})
    qdrant, registry = _seed_cluster(cfg)
    led = ledger.open_ledger(cfg)
    try:
        result, _ = _run_cluster_apply(cfg, qdrant, registry, led, monkeypatch, no_llm=False)
        assert result["status"] == "COMPLETED", result
        run_id = result["run_id"]
        assert len(_cache_rows(led)) == 1
        dry_run = committer.rollback_run(cfg, led, run_id, qdrant=qdrant, dry_run=True)
        assert dry_run["status"] == "DRY_RUN"
        assert len(_cache_rows(led)) == 1
        rolled = committer.rollback_run(cfg, led, run_id, qdrant=qdrant)
        assert rolled["status"] == "ROLLED_BACK"
        assert _cache_rows(led) == []
        snapshot = collector.collect(
            cfg, qdrant=qdrant, led=led, registries=[registry],
            run_started_at="2026-01-03T00:00:00Z",
        )
        assert snapshot.clusters == [["m1", "m2"]]
        assert snapshot.clean_clusters == []
    finally:
        led.close()
        registry.close()


def test_p7_2_cascade_rollback_deletes_each_runs_cache_rows(make_cfg):
    from mem0_adapter import ledger, payload_ops
    from mem0_adapter.dream import committer

    cfg = make_cfg(config_json={"dream": {"enabled": True, "mode": "apply"}})
    qdrant = FakeQdrantRest()
    qdrant.add_point("m1", {
        "user_id": cfg.user_id, "data": "old", "hash": "h", "updated_at": "old",
        "rev": 3, "epistemic_status": "corrected",
    })
    led = ledger.open_ledger(cfg)
    try:
        for run_id, started_at, before, after in (
            ("old", "2026-01-01T00:00:00Z", None, "verified"),
            ("new", "2026-01-02T00:00:00Z", "verified", "corrected"),
        ):
            led.con.execute(
                "INSERT INTO dream_runs(run_id,user_id,trigger,mode,pipeline_version,prompt_version,status,"
                "data_dir,started_at,heartbeat_at) VALUES(?,?,'cli','apply','3.0.0','1','COMPLETED',?,?,?)",
                (run_id, cfg.user_id, str(cfg.data_dir), started_at, started_at),
            )
            led.con.execute(
                "INSERT INTO dream_journal(user_id,run_id,seq,op_type,target_memory_id,fields_json,status) "
                "VALUES(?,?,1,'QDRANT_PATCH','m1',?,'APPLIED')",
                (cfg.user_id, run_id, json.dumps({"epistemic_status": [before, after]})),
            )
            led.con.execute(
                "INSERT INTO dream_cluster_cache(user_id,cluster_key,status,member_count,run_id,evaluated_at) "
                "VALUES(?,?, 'CLEAN',2,?,'2026-01-01')",
                (cfg.user_id, f"{run_id}-key", run_id),
            )
        led.con.commit()
        result = committer.rollback_run(cfg, led, "old", qdrant=qdrant, cascade=True)
        assert result["status"] == "ROLLED_BACK"
        assert _cache_rows(led) == []
        assert qdrant.points["m1"]["epistemic_status"] is None
    finally:
        led.close()


def test_p7_2_no_llm_apply_does_not_cache_clean_clusters(make_cfg, monkeypatch):
    from mem0_adapter import ledger

    cfg = make_cfg(config_json={"dream": {"enabled": True, "mode": "apply"}})
    qdrant, registry = _seed_cluster(cfg)
    led = ledger.open_ledger(cfg)
    try:
        first, _ = _run_cluster_apply(cfg, qdrant, registry, led, monkeypatch, no_llm=True)
        assert first["status"] == "COMPLETED", first
        assert _cache_rows(led) == []
        summary = json.loads(led.con.execute(
            "SELECT summary_json FROM dream_runs WHERE run_id=?", (first["run_id"],),
        ).fetchone()[0])
        assert summary["cluster_cache"] == {}
        second, snapshots = _run_cluster_apply(cfg, qdrant, registry, led, monkeypatch, no_llm=False)
        assert second["status"] == "COMPLETED", second
        assert snapshots[-1].clusters == [["m1", "m2"]]
        assert snapshots[-1].evaluated_clusters == [["m1", "m2"]]
    finally:
        led.close()
        registry.close()
