"""PATCH-DREAM-004 recovery artifact regressions."""
from __future__ import annotations

import sys
import urllib.error
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
for _p in (ROOT / "adapter", ROOT / "adapter" / "core"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from conftest import FakeQdrantRest


class NamedSnapshotQdrant(FakeQdrantRest):
    def snapshot(self):
        self.snapshot_calls += 1
        return "snap-1"


def _run(cfg, run_id="run-recovery"):
    from mem0_adapter import ledger

    led = ledger.open_ledger(cfg)
    led.con.execute(
        "INSERT INTO dream_runs(run_id,user_id,trigger,mode,pipeline_version,prompt_version,status,data_dir,started_at,heartbeat_at) "
        "VALUES(?,?,'cli','apply','3.0.0','1','COMMITTING',?,?,?)",
        (run_id, cfg.user_id, str(cfg.data_dir), "2026-01-01T00:00:00Z", "2026-01-01T00:00:00Z"),
    )
    led.con.commit()
    return led


def _patch_operation(cfg, qdrant, run_id="run-recovery"):
    from mem0_adapter import payload_ops

    qdrant.add_point("m1", {
        "user_id": cfg.user_id, "data": "old", "hash": "old",
        "updated_at": "old", "rev": 1,
    })
    return {
        "run_id": run_id, "proposal_id": "p1", "op_type": "QDRANT_PATCH",
        "target_memory_id": "m1", "fields": {"epistemic_status": "transcript_verified"},
        "expected_token": payload_ops.token(qdrant.points["m1"]), "parents": [],
    }


def test_p4_5_snapshot_list_and_delete_use_qdrant_api(monkeypatch):
    from mem0_adapter import qdrant_rest

    calls = []

    def request(method, url, body=None, timeout=30.0):
        calls.append((method, url, body, timeout))
        if method == "GET":
            return {"result": [{"name": "snap-1", "creation_time": "now", "size": 12}]}
        return {"result": True}

    monkeypatch.setattr(qdrant_rest, "_request", request)
    client = qdrant_rest.QdrantRest("http://127.0.0.1:6333", "mem0")
    assert client.list_snapshots() == [{"name": "snap-1", "creation_time": "now", "size": 12}]
    client.delete_snapshot("snap-1")
    assert calls == [
        ("GET", "http://127.0.0.1:6333/collections/mem0/snapshots", None, 30.0),
        ("DELETE", "http://127.0.0.1:6333/collections/mem0/snapshots/snap-1", None, 30.0),
    ]


def test_p4_6_snapshot_returns_name_and_none_on_failure(monkeypatch):
    from mem0_adapter import qdrant_rest

    client = qdrant_rest.QdrantRest("http://127.0.0.1:6333", "mem0")
    monkeypatch.setattr(
        qdrant_rest, "_request",
        lambda *args, **kwargs: {"result": {"name": "snap-1"}},
    )
    assert client.snapshot() == "snap-1"

    def offline(*args, **kwargs):
        raise urllib.error.URLError("offline")

    monkeypatch.setattr(qdrant_rest, "_request", offline)
    assert client.snapshot() is None


@pytest.mark.parametrize("legacy", [False, True])
def test_p4_6_commit_records_snapshot_and_backup(make_cfg, legacy):
    from mem0_adapter.dream import commit_core, committer

    cfg = make_cfg(config_json={"dream": {"enabled": True, "mode": "apply"}})
    qdrant = NamedSnapshotQdrant()
    operation = _patch_operation(cfg, qdrant)
    led = _run(cfg)
    try:
        if legacy:
            result = commit_core._commit_legacy(cfg, led, [operation], qdrant=qdrant)
        else:
            result = committer.commit_operations(cfg, led, [operation], qdrant=qdrant)
        assert result["status"] == "COMPLETED", result
        row = led.con.execute(
            "SELECT qdrant_snapshot_name,ledger_backup_path FROM dream_runs WHERE run_id=?",
            ("run-recovery",),
        ).fetchone()
        assert row[0] == "snap-1"
        assert row[1] and Path(row[1]).is_file()
    finally:
        led.close()


class RetentionQdrant(FakeQdrantRest):
    def __init__(self, names):
        super().__init__()
        self.names = list(names)
        self.deleted = []

    def list_snapshots(self):
        return [{"name": name, "creation_time": name, "size": 1} for name in self.names]

    def delete_snapshot(self, name):
        self.deleted.append(name)
        self.names.remove(name)


def _record_snapshot_run(led, cfg, run_id, snapshot_name, started_at):
    led.con.execute(
        "INSERT INTO dream_runs(run_id,user_id,trigger,mode,pipeline_version,prompt_version,status,data_dir,started_at,heartbeat_at,qdrant_snapshot_name,ledger_backup_path) "
        "VALUES(?,?,'cli','apply','3.0.0','1','COMPLETED',?,?,?,?,?)",
        (
            run_id, cfg.user_id, str(cfg.data_dir), started_at, started_at,
            snapshot_name, str(Path(cfg.shared_dir) / "dream" / "backups" / f"memory-ledger-{run_id}.db"),
        ),
    )


def test_p4_5_retention_prunes_only_recorded_dream_artifacts(make_cfg):
    from mem0_adapter.dream import commit_core

    cfg = make_cfg(config_json={"dream": {"snapshot_retention_count": 3}})
    qdrant = RetentionQdrant([f"snap-{index}" for index in range(6)] + ["foreign"])
    led = _run(cfg, "current")
    backup_dir = Path(cfg.shared_dir) / "dream" / "backups"
    backup_dir.mkdir(parents=True, exist_ok=True)
    try:
        for index in range(6):
            run_id = f"old-{index}"
            _record_snapshot_run(led, cfg, run_id, f"snap-{index}", f"2026-01-0{index + 1}T00:00:00Z")
            (backup_dir / f"memory-ledger-{run_id}.db").write_bytes(b"backup")
        led.con.commit()
        pruned = commit_core.prune_recovery_artifacts(cfg, led, qdrant)
        assert pruned == ["snap-0", "snap-1", "snap-2"]
        assert qdrant.deleted == ["snap-0", "snap-1", "snap-2"]
        assert set(qdrant.names) == {"snap-3", "snap-4", "snap-5", "foreign"}
        assert not (backup_dir / "memory-ledger-old-0.db").exists()
        assert not (backup_dir / "memory-ledger-old-1.db").exists()
        assert not (backup_dir / "memory-ledger-old-2.db").exists()
        assert (backup_dir / "memory-ledger-old-3.db").exists()
    finally:
        led.close()


def test_p4_5_retention_delete_failure_does_not_fail_commit(make_cfg, monkeypatch):
    from mem0_adapter.dream import commit_core

    cfg = make_cfg(config_json={"dream": {"snapshot_retention_count": 1}})
    qdrant = RetentionQdrant(["snap-0", "snap-1"])
    led = _run(cfg, "current")
    try:
        _record_snapshot_run(led, cfg, "old", "snap-0", "2026-01-01T00:00:00Z")
        _record_snapshot_run(led, cfg, "new", "snap-1", "2026-01-02T00:00:00Z")
        led.con.commit()

        def fail_delete(name):
            raise RuntimeError("delete failed")

        monkeypatch.setattr(qdrant, "delete_snapshot", fail_delete)
        assert commit_core.prune_recovery_artifacts(cfg, led, qdrant) == []
        assert qdrant.names == ["snap-0", "snap-1"]
    finally:
        led.close()


def test_p4_6_index_only_commit_records_null_snapshot(make_cfg, tmp_path):
    from mem0_adapter.dream import committer

    cfg = make_cfg(config_json={"dream": {"enabled": True, "mode": "apply"}})
    qdrant = NamedSnapshotQdrant()
    path = tmp_path / "index.json"
    path.write_text("before", encoding="utf-8")
    led = _run(cfg)
    try:
        result = committer.commit_operations(cfg, led, [{
            "run_id": "run-recovery", "proposal_id": "index", "op_type": "INDEX_WRITE",
            "target_memory_id": "orientation", "path": str(path), "content": "after",
        }], qdrant=qdrant)
        assert result["status"] == "COMPLETED", result
        row = led.con.execute(
            "SELECT qdrant_snapshot_name,ledger_backup_path FROM dream_runs WHERE run_id=?",
            ("run-recovery",),
        ).fetchone()
        assert row[0] is None
        assert row[1] and Path(row[1]).is_file()
        assert qdrant.snapshot_calls == 0
    finally:
        led.close()
