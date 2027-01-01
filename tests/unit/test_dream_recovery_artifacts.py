"""PATCH-DREAM-004 recovery artifact regressions."""
from __future__ import annotations

import json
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

    payload = dict(qdrant.points.get("m1") or {
        "user_id": cfg.user_id, "data": "old", "hash": "old",
        "updated_at": "old", "rev": 1,
    })
    qdrant.add_point("m1", payload)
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


def test_p4_5_retention_uses_legacy_backup_path(make_cfg):
    from mem0_adapter.dream import commit_core

    cfg = make_cfg(config_json={"dream": {"snapshot_retention_count": 1}})
    qdrant = RetentionQdrant(["snap-0", "snap-1"])
    led = _run(cfg, "current")
    backup_dir = Path(cfg.shared_dir) / "dream" / "backups"
    backup_dir.mkdir(parents=True, exist_ok=True)
    try:
        _record_snapshot_run(led, cfg, "old", "snap-0", "2026-01-01T00:00:00Z")
        _record_snapshot_run(led, cfg, "new", "snap-1", "2026-01-02T00:00:00Z")
        led.con.execute("UPDATE dream_runs SET ledger_backup_path=NULL WHERE run_id='old'")
        led.con.commit()
        legacy_backup = backup_dir / "memory-ledger-old.db"
        legacy_backup.write_bytes(b"backup")
        assert commit_core.prune_recovery_artifacts(cfg, led, qdrant) == ["snap-0"]
        assert not legacy_backup.exists()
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
        row = led.con.execute(
            "SELECT qdrant_snapshot_name FROM dream_runs WHERE run_id='old'"
        ).fetchone()
        assert row[0] == "snap-0"
    finally:
        led.close()


def _snapshot_run_with_backup(led, cfg, run_id, snapshot_name, started_at):
    backup_dir = Path(cfg.shared_dir) / "dream" / "backups"
    backup_dir.mkdir(parents=True, exist_ok=True)
    _record_snapshot_run(led, cfg, run_id, snapshot_name, started_at)
    backup = backup_dir / f"memory-ledger-{run_id}.db"
    backup.write_bytes(b"backup")
    return backup


def _log_events(cfg):
    path = Path(cfg.shared_dir) / "dream" / "logs" / "dream.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def test_p4_5_retention_clears_pruned_snapshot_names_and_is_idempotent(make_cfg):
    from mem0_adapter.dream import commit_core

    cfg = make_cfg(config_json={"dream": {"snapshot_retention_count": 1}})
    qdrant = RetentionQdrant(["snap-0", "snap-1"])
    led = _run(cfg, "current")
    try:
        old_backup = _snapshot_run_with_backup(led, cfg, "old", "snap-0", "2026-01-01T00:00:00Z")
        _snapshot_run_with_backup(led, cfg, "new", "snap-1", "2026-01-02T00:00:00Z")
        led.con.commit()
        assert commit_core.prune_recovery_artifacts(cfg, led, qdrant) == ["snap-0"]
        names = dict(led.con.execute("SELECT run_id,qdrant_snapshot_name FROM dream_runs").fetchall())
        assert names["old"] is None
        assert names["new"] == "snap-1"
        assert not old_backup.exists()
        assert commit_core.prune_recovery_artifacts(cfg, led, qdrant) == []
        assert qdrant.deleted == ["snap-0"]
    finally:
        led.close()


def test_p4_5_retention_404_clears_snapshot_without_logging(make_cfg, monkeypatch):
    from mem0_adapter.dream import commit_core

    cfg = make_cfg(config_json={"dream": {"snapshot_retention_count": 1}})
    qdrant = RetentionQdrant(["snap-0", "snap-1"])
    led = _run(cfg, "current")
    try:
        old_backup = _snapshot_run_with_backup(led, cfg, "old", "snap-0", "2026-01-01T00:00:00Z")
        _record_snapshot_run(led, cfg, "new", "snap-1", "2026-01-02T00:00:00Z")
        led.con.commit()
        calls = []

        def not_found(name):
            calls.append(name)
            raise urllib.error.HTTPError(
                f"http://127.0.0.1:6333/collections/mem0/snapshots/{name}", 404, "Not Found", {}, None,
            )

        monkeypatch.setattr(qdrant, "delete_snapshot", not_found)
        assert commit_core.prune_recovery_artifacts(cfg, led, qdrant) == []
        row = led.con.execute(
            "SELECT qdrant_snapshot_name FROM dream_runs WHERE run_id='old'"
        ).fetchone()
        assert row[0] is None
        assert not old_backup.exists()
        assert [entry for entry in _log_events(cfg) if entry["event"] == "dream_snapshot_delete_failed"] == []
        assert commit_core.prune_recovery_artifacts(cfg, led, qdrant) == []
        assert calls == ["snap-0"]
    finally:
        led.close()


def test_p4_5_retention_non_404_error_logs_and_keeps_snapshot_name(make_cfg, monkeypatch):
    from mem0_adapter.dream import commit_core

    cfg = make_cfg(config_json={"dream": {"snapshot_retention_count": 1}})
    qdrant = RetentionQdrant(["snap-0", "snap-1"])
    led = _run(cfg, "current")
    try:
        old_backup = _snapshot_run_with_backup(led, cfg, "old", "snap-0", "2026-01-01T00:00:00Z")
        _record_snapshot_run(led, cfg, "new", "snap-1", "2026-01-02T00:00:00Z")
        led.con.commit()

        def server_error(name):
            raise urllib.error.HTTPError(
                f"http://127.0.0.1:6333/collections/mem0/snapshots/{name}", 500, "Server Error", {}, None,
            )

        monkeypatch.setattr(qdrant, "delete_snapshot", server_error)
        assert commit_core.prune_recovery_artifacts(cfg, led, qdrant) == []
        row = led.con.execute(
            "SELECT qdrant_snapshot_name FROM dream_runs WHERE run_id='old'"
        ).fetchone()
        assert row[0] == "snap-0"
        assert old_backup.exists()
        failures = [entry for entry in _log_events(cfg) if entry["event"] == "dream_snapshot_delete_failed"]
        assert len(failures) == 1
        assert failures[0]["run_id"] == "old"
        assert "Server Error" in failures[0]["error"]
    finally:
        led.close()


def test_p4_7_reconcile_fails_stale_running_rows(make_cfg):
    from datetime import datetime, timezone
    from mem0_adapter.dream import committer

    cfg = make_cfg(config_json={"dream": {"enabled": True, "mode": "plan"}})
    led = _run(cfg, "stale-running")
    other_user = _run(cfg, "other-user")
    try:
        led.con.execute(
            "UPDATE dream_runs SET status='RUNNING',heartbeat_at=? WHERE run_id=?",
            ("2026-01-01T00:00:00Z", "stale-running"),
        )
        led.con.execute(
            "UPDATE dream_runs SET user_id='someone-else' WHERE run_id=?", ("other-user",),
        )
        led.con.commit()
        result = committer.reconcile_runs(
            cfg, led, qdrant=FakeQdrantRest(),
            now=datetime(2026, 1, 2, tzinfo=timezone.utc),
        )
        assert result["status"] == "OK"
        row = led.con.execute(
            "SELECT status,error_detail,completed_at FROM dream_runs WHERE run_id='stale-running'"
        ).fetchone()
        assert row[0] == "FAILED"
        assert row[1] == "killed-or-crashed"
        assert row[2]
        assert led.con.execute(
            "SELECT status FROM dream_runs WHERE run_id='other-user'"
        ).fetchone()[0] == "COMMITTING"
    finally:
        led.close()
        other_user.close()


def test_p4_8_dry_run_reports_restore_and_conflicts(make_cfg):
    from mem0_adapter import payload_ops
    from mem0_adapter.dream import committer

    cfg = make_cfg(config_json={"dream": {"enabled": True, "mode": "apply"}})
    qdrant = FakeQdrantRest()
    qdrant.add_point("m1", {
        "user_id": cfg.user_id, "data": "old", "hash": "old",
        "updated_at": "old", "rev": 1, "epistemic_status": "unverifiable",
    })
    led = _run(cfg)
    try:
        operation = _patch_operation(cfg, qdrant)
        operation["fields"] = {"epistemic_status": "transcript_verified"}
        result = committer.commit_operations(cfg, led, [operation], qdrant=qdrant)
        assert result["status"] == "COMPLETED", result
        before = dict(qdrant.points["m1"])
        journal_before = led.con.execute(
            "SELECT status,fields_json FROM dream_journal"
        ).fetchone()
        plan = committer.rollback_run(cfg, led, "run-recovery", qdrant=qdrant, dry_run=True)
        assert plan["status"] == "DRY_RUN"
        assert len(plan["would_restore"]) == 1
        item = plan["would_restore"][0]
        assert item["op_type"] == "QDRANT_PATCH"
        assert item["target_memory_id"] == "m1"
        assert item["fields"]["epistemic_status"] == {
            "current": "transcript_verified", "restore_to": "unverifiable", "will_restore": True,
        }
        assert plan["would_conflict"] == []
        assert qdrant.points["m1"] == before
        assert led.con.execute("SELECT status,fields_json FROM dream_journal").fetchone() == journal_before

        qdrant.points["m1"]["epistemic_status"] = "user_asserted"
        conflicted = committer.rollback_run(cfg, led, "run-recovery", qdrant=qdrant, dry_run=True)
        assert conflicted["would_restore"] == []
        assert conflicted["would_conflict"] == [{
            "journal_id": item["journal_id"], "op_type": "QDRANT_PATCH",
            "target_memory_id": "m1", "field": "epistemic_status",
            "current": "user_asserted", "expected_after": "transcript_verified",
        }]
    finally:
        led.close()


def test_p4_8_dry_run_lists_new_insert_and_ledger_only_rows(make_cfg):
    from mem0_adapter.dream import committer

    cfg = make_cfg(config_json={"dream": {"enabled": True, "mode": "apply"}})
    qdrant = FakeQdrantRest()
    qdrant.add_point("new-artifact", {
        "user_id": cfg.user_id, "data": "artifact", "hash": "h", "rev": 1,
    })
    led = _run(cfg)
    try:
        led.con.execute(
            "INSERT INTO dream_journal(user_id,run_id,seq,op_type,target_memory_id,fields_json,insert_payload_json,expected_token_json,status) "
            "VALUES(?,?,1,'QDRANT_INSERT','new-artifact','{}',?,'{}','APPLIED')",
            (cfg.user_id, "run-recovery", json.dumps({"hash": "h"})),
        )
        led.con.execute(
            "INSERT INTO dream_journal(user_id,run_id,seq,op_type,target_memory_id,fields_json,status) "
            "VALUES(?,?,2,'LEDGER_ONLY','m1','{}','APPLIED')",
            (cfg.user_id, "run-recovery"),
        )
        led.con.commit()
        plan = committer.rollback_run(cfg, led, "run-recovery", qdrant=qdrant, dry_run=True)
        assert {item["journal_id"] for item in plan["would_restore"]} == {
            row[0] for row in led.con.execute("SELECT id FROM dream_journal")
        }
        assert plan["would_conflict"] == []
    finally:
        led.close()


def test_p4_8_dry_run_lists_noop_patch_and_index_rows(make_cfg, tmp_path):
    from mem0_adapter.dream import committer

    cfg = make_cfg(config_json={"dream": {"enabled": True, "mode": "apply"}})
    qdrant = FakeQdrantRest()
    qdrant.add_point("m1", {"user_id": cfg.user_id, "data": "old", "hash": "old", "rev": 1})
    path = tmp_path / "index.json"
    path.write_text("after", encoding="utf-8")
    led = _run(cfg)
    try:
        led.con.execute(
            "INSERT INTO dream_journal(user_id,run_id,seq,op_type,target_memory_id,fields_json,status) "
            "VALUES(?,?,1,'QDRANT_PATCH','m1',?,'APPLIED')",
            (cfg.user_id, "run-recovery", json.dumps({"data": ["old", "old"]})),
        )
        led.con.execute(
            "INSERT INTO dream_journal(user_id,run_id,seq,op_type,target_memory_id,fields_json,insert_payload_json,status) "
            "VALUES(?,?,2,'INDEX_WRITE','orientation',?,?,'APPLIED')",
            (
                cfg.user_id, "run-recovery", json.dumps({"content": ["after", "after"]}),
                json.dumps({"path": str(path)}),
            ),
        )
        led.con.commit()
        plan = committer.rollback_run(cfg, led, "run-recovery", qdrant=qdrant, dry_run=True)
        assert {item["journal_id"] for item in plan["would_restore"]} == {1, 2}
        assert plan["would_conflict"] == []
    finally:
        led.close()


def test_p4_8_dry_run_reports_changed_new_insert(make_cfg):
    from mem0_adapter.dream import committer

    cfg = make_cfg(config_json={"dream": {"enabled": True, "mode": "apply"}})
    qdrant = FakeQdrantRest()
    qdrant.add_point("new-artifact", {
        "user_id": cfg.user_id, "data": "changed", "hash": "changed", "rev": 1,
    })
    led = _run(cfg)
    try:
        led.con.execute(
            "INSERT INTO dream_journal(user_id,run_id,seq,op_type,target_memory_id,fields_json,insert_payload_json,expected_token_json,status) "
            "VALUES(?,?,1,'QDRANT_INSERT','new-artifact','{}',?,'{}','APPLIED')",
            (cfg.user_id, "run-recovery", json.dumps({"hash": "h"})),
        )
        led.con.commit()
        plan = committer.rollback_run(cfg, led, "run-recovery", qdrant=qdrant, dry_run=True)
        assert plan["would_restore"] == []
        assert plan["would_conflict"] == [{
            "journal_id": 1, "op_type": "QDRANT_INSERT", "target_memory_id": "new-artifact",
            "field": "hash", "current": "changed", "expected_after": "h",
        }]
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
