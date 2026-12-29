"""Dream Stage 10 commit, recovery, restore and optional alias swap."""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path

from mem0_adapter import locks, payload_ops

from mem0_adapter.dream import DREAM_NAMESPACE


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _rows(cursor) -> list[dict]:
    columns = [item[0] for item in cursor.description]
    return [dict(zip(columns, row)) for row in cursor.fetchall()]


def artifact_id(proposal_id: str) -> str:
    return str(uuid.uuid5(DREAM_NAMESPACE, proposal_id))


def proposal_id(run_id: str, cluster_key: str, stage: str, index: int) -> str:
    return hashlib.sha256(f"{run_id}\0{cluster_key}\0{stage}\0{index}".encode()).hexdigest()


def coalesce_operations(operations: list[dict]) -> list[dict]:
    """Coalesce patches by target while preserving the first stage's field value."""
    from mem0_adapter.dream import commit_core

    merged: dict[str, dict] = {}
    for operation in sorted(operations, key=lambda item: commit_core.stage_priority(item.get("stage"))):
        key = str(operation.get("target_memory_id") or operation.get("proposal_id") or "")
        if key not in merged:
            merged[key] = {**operation, "fields": dict(operation.get("fields") or {})}
            continue
        target = merged[key]
        for field, value in (operation.get("fields") or {}).items():
            if field in target["fields"] and target["fields"][field] != value:
                target.setdefault("field_conflicts", []).append(field)
            else:
                target["fields"][field] = value
    return list(merged.values())


def guard_proposal(cfg, target: str, expected_token: dict, *, qdrant=None, parents=()) -> str:
    client = qdrant or payload_ops._client(cfg)
    ids = [target, *parents]
    points = {
        str(record.get("id")): record.get("payload") or {}
        for record in client.retrieve(ids, with_vector=False)
    }
    expected_tokens = expected_token if isinstance(expected_token, dict) else {}
    for memory_id in ids:
        payload = points.get(memory_id)
        if payload is None or payload.get("archived") is True:
            return "ABORTED_CAS"
        expected = expected_tokens.get(memory_id) if memory_id in parents else expected_token
        if not isinstance(expected, dict) or not expected:
            return "ABORTED_CAS"
        if payload_ops.token(payload) != expected:
            return "ABORTED_CAS"
    return "OK"


def restore_point(cfg, memory_id: str, *, qdrant=None, led=None) -> dict | None:
    from mem0_adapter import ledger as ledger_mod

    client = qdrant or payload_ops._client(cfg)
    own_ledger = led is None
    if own_ledger:
        led = ledger_mod.open_ledger(cfg)
    try:
        with locks.qdrant_write_lock(cfg, 5.0):
            records = client.retrieve([memory_id], with_vector=False)
            if not records:
                raise KeyError(memory_id)
            payload = records[0].get("payload") or {}
            client.set_payload(
                {"archived": False, "dream_state": "active", "superseded_by": None,
                 "rev": int(payload.get("rev") or 0) + 1},
                [memory_id], wait=True,
            )
            try:
                current = {
                    key: value
                    for key, value in (led.get_state(memory_id) or {}).items()
                    if key in ledger_mod.STATE_COLUMNS
                }
                led.upsert_state(memory_id, **{
                    **current, "kind": current.get("kind") or ("dream" if payload.get("origin") == "dream" else "atomic"),
                    "archived": 0, "dream_state": "active", "superseded_by": None,
                })
            except Exception as exc:
                from mem0_adapter import platforms

                platforms.log_stderr(
                    f"dream restore {memory_id}: ledger update failed; "
                    f"Qdrant change was kept: {exc}"
                )
                return {
                    "status": "error", "memory_id": memory_id,
                    "qdrant_change_kept": True, "error": str(exc),
                }
    finally:
        if own_ledger:
            led.close()


def _backup_ledger(led, cfg, run_id: str) -> Path:
    directory = Path(cfg.shared_dir) / "dream" / "backups"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"memory-ledger-{run_id}.db"
    destination = sqlite3.connect(str(path))
    try:
        led.con.backup(destination)
    finally:
        destination.close()
    return path


def _journal_row(led, operation: dict, seq: int) -> int:
    fields = operation.get("fields") or {}
    deltas = {
        key: [value, operation.get("after", {}).get(key)]
        for key, value in fields.items()
    }
    cursor = led.con.execute(
        "INSERT INTO dream_journal(user_id,run_id,seq,proposal_id,op_type,target_memory_id,"
        "expected_token_json,fields_json,insert_payload_json,ledger_before_json,ledger_after_json,status) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,'PREPARED')",
        (
            led.user_id, operation["run_id"], seq, operation.get("proposal_id"),
            operation["op_type"], operation["target_memory_id"],
            json.dumps(operation.get("expected_token") or {}),
            json.dumps(deltas), json.dumps(operation.get("insert_payload") or {}),
            json.dumps(operation.get("ledger_before") or {}),
            json.dumps(operation.get("ledger_after") or {}),
        ),
    )
    return int(cursor.lastrowid)


def _apply_ledger(led, operation: dict) -> None:
    changes = operation.get("ledger_after") or {}
    if not changes:
        return
    if changes.get("memory_state") is not None:
        state = changes["memory_state"]
        led.upsert_state(operation["target_memory_id"], **state)
    for encounter in changes.get("encounters") or []:
        led.con.execute(
            "INSERT OR IGNORE INTO memory_encounters(user_id,memory_id,machine_id,session_id,seen_at,"
            "encounter_source,counted,new_memory_id,event_range_start,event_range_end,run_id,created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                led.user_id, encounter.get("memory_id") or operation["target_memory_id"],
                encounter.get("machine_id") or "dream", encounter.get("session_id") or "dream",
                encounter.get("seen_at") or _now_iso(), encounter.get("source") or "dream_merge",
                int(encounter.get("counted", True)), encounter.get("new_memory_id"),
                encounter.get("event_range_start"), encounter.get("event_range_end"),
                operation["run_id"], _now_iso(),
            ),
        )
    for edge in changes.get("edges") or []:
        led.add_edge(
            edge.get("src_memory_id") or operation["target_memory_id"], edge["relation"],
            edge["dst_memory_id"], run_id=operation["run_id"],
        )


def commit_operations(cfg, led, operations: list[dict], *, qdrant=None,
                      run_started_at: str | None = None, deferred_min_at: str | None = None,
                      memory_factory=None) -> dict:
    """Execute validated operations with proposal-level CAS and journaling."""
    from mem0_adapter.dream import commit_core

    if (getattr(cfg, "dream", {}) or {}).get("commit_mode") == "shadow_alias":
        if qdrant is None:
            raise RuntimeError("shadow_alias commit mode requires an explicit Qdrant client")
        topology = __import__("mem0_adapter.recall", fromlist=["load_topology"]).load_topology(cfg)
        collection = str(topology.get("collection") or "mem0")
        if not collection.endswith("_active"):
            raise RuntimeError("shadow_alias commit mode requires the active alias topology")
    return commit_core.commit(
        cfg, led, operations, qdrant=qdrant, run_started_at=run_started_at,
        deferred_min_at=deferred_min_at, memory_factory=memory_factory,
    )


def _invert_record(client, record: dict) -> list[str]:
    from mem0_adapter.dream import rollback

    payload = record.get("payload") or {}
    return rollback.invert_fields(payload, {})


def _recover_record(cfg, led, record: dict, client, *, crash: bool, memory_factory=None) -> list[str]:
    from mem0_adapter.dream import commit_core, rollback

    target = str(record["target_memory_id"])
    op_type = record["op_type"]
    conflicts: list[str] = []
    current_records = (
        client.retrieve([target], with_vector=False)
        if op_type in ("QDRANT_INSERT", "QDRANT_PATCH") else []
    )
    current = (current_records[0].get("payload") or {}) if current_records else None
    inserted = json.loads(record.get("insert_payload_json") or "{}")
    fields = json.loads(record.get("fields_json") or "{}")
    expected_token = json.loads(record.get("expected_token_json") or "{}")
    is_new_insert = op_type == "QDRANT_INSERT" and not expected_token and not inserted.get("update_artifact_id")
    if op_type == "QDRANT_INSERT":
        if is_new_insert and not fields:
            if current is None:
                return []
            if inserted.get("hash") and current.get("hash") == inserted.get("hash"):
                client.set_payload(
                    {"archived": True, "dream_state": "rolled_back", "rev": int(current.get("rev") or 0) + 1},
                    [target], wait=True,
                )
            else:
                conflicts.append("inserted-hash-changed")
        elif current is not None:
            result = rollback.invert_fields(current, fields)
            restored = dict(result["fields"])
            if "data" in restored and restored["data"] != current.get("data"):
                mem = memory_factory() if callable(memory_factory) else memory_factory
                mem = mem or __import__("mem0_adapter.llm_provider", fromlist=["memory"]).memory(cfg)
                vector = mem.embedding_model.embed(str(restored["data"]), "add")
                restored_payload = {**current, **restored, "rev": int(current.get("rev") or 0) + 1}
                mem.vector_store.insert(vectors=[vector], payloads=[restored_payload], ids=[target])
            elif restored:
                client.set_payload({**restored, "rev": int(current.get("rev") or 0) + 1}, [target], wait=True)
            conflicts.extend(result["conflicts"])
        else:
            return [f"target-missing:{target}"]
    elif op_type == "QDRANT_PATCH":
        if current is None:
            return [f"target-missing:{target}"]
        result = rollback.invert_fields(current, fields)
        if result["fields"]:
            client.set_payload({**result["fields"], "rev": int(current.get("rev") or 0) + 1}, [target], wait=True)
        conflicts.extend(result["conflicts"])
    elif op_type == "INDEX_WRITE":
        content = fields.get("content") or []
        if not isinstance(content, list) or len(content) != 2:
            return ["invalid-content-image"]
        before, after = content
        path = Path(inserted.get("path") or "")
        if not path.is_file():
            if before:
                return ["index-missing"]
            return []
        current_text = path.read_text(encoding="utf-8")
        if current_text == before:
            if not before:
                path.unlink(missing_ok=True)
            return []
        if current_text != after:
            return [f"index-changed:{target}"]
        if before:
            temporary = path.with_name(path.name + ".tmp")
            temporary.write_text(before, encoding="utf-8")
            temporary.replace(path)
        else:
            path.unlink(missing_ok=True)
    elif op_type == "LEDGER_ONLY":
        # Ledger-only rows are committed in the same transaction as APPLIED;
        # PREPARED rows were never applied and need no Qdrant action.
        if record["status"] == "PREPARED":
            return ["skipped"]
    else:
        return ["skipped"]
    before = json.loads(record.get("ledger_before_json") or "{}")
    after = json.loads(record.get("ledger_after_json") or "{}")
    commit_core._restore_ledger_images(
        led.con, led.user_id, target, before, after, record["run_id"],
    )
    if is_new_insert and not fields:
        led.con.execute("DELETE FROM dream_artifacts WHERE user_id=? AND memory_id=?", (led.user_id, target))
        led.con.execute("DELETE FROM dream_lineage WHERE user_id=? AND child_memory_id=?", (led.user_id, target))
    touched = set()
    if after.get("encounters") or after.get("edges"):
        touched.add(target)
    for key in ("encounters", "edges"):
        for change in after.get(key) or []:
            for field in ("memory_id", "src_memory_id", "dst_memory_id"):
                memory_id = change.get(field)
                if memory_id:
                    touched.add(str(memory_id))
    for memory_id in sorted(touched):
        commit_core.recompute_encounters(led.con, led.user_id, memory_id, client)
    return conflicts


def reconcile_runs(cfg, led, *, qdrant=None, now: datetime | None = None, memory_factory=None) -> dict:
    """Roll back stale COMMITTING runs before Stage 1."""
    client = qdrant or payload_ops._client(cfg)
    now = now or datetime.now(timezone.utc)
    stale = []
    for run in _rows(led.con.execute("SELECT * FROM dream_runs WHERE status='COMMITTING' AND user_id=?", (led.user_id,))):
        heartbeat = datetime.fromisoformat(str(run["heartbeat_at"]).replace("Z", "+00:00"))
        if heartbeat.tzinfo is None:
            heartbeat = heartbeat.replace(tzinfo=timezone.utc)
        if (now - heartbeat).total_seconds() > 300:
            stale.append(run["run_id"])
    conflicts: list[str] = []
    for run_id in stale:
        with locks.qdrant_write_lock(cfg, 5.0):
            rows = _rows(led.con.execute(
                "SELECT * FROM dream_journal WHERE run_id=? AND user_id=? AND status IN ('PREPARED','APPLIED') ORDER BY seq DESC",
                (run_id, led.user_id),
            ))
            for record in rows:
                result = _recover_record(cfg, led, record, client, crash=True, memory_factory=memory_factory)
                if result == ["skipped"]:
                    status = "SKIPPED"
                elif result:
                    status = "ROLLBACK_CONFLICT"
                    conflicts.extend(result)
                else:
                    status = "ROLLED_BACK"
                led.con.execute(
                    "UPDATE dream_journal SET status=?,rolled_back_at=?,conflict_json=? WHERE id=?",
                    (status, _now_iso(), json.dumps(result), record["id"]),
                )
            led.con.execute(
                "UPDATE dream_runs SET status='ROLLED_BACK_AFTER_CRASH',completed_at=? WHERE run_id=? AND user_id=?",
                (_now_iso(), run_id, led.user_id),
            )
            led.con.commit()
    led.con.execute(
        "UPDATE dream_runs SET status='FAILED',error_detail='killed-or-crashed',completed_at=? "
        "WHERE user_id=? AND status='RUNNING'",
        (_now_iso(), led.user_id),
    )
    led.con.commit()
    return {"status": "ROLLED_BACK_AFTER_CRASH" if stale else "OK", "runs": stale, "conflicts": conflicts}


def _dry_run_rollback(client, rows: list[dict]) -> dict:
    would_restore = []
    would_conflict = []
    for record in rows:
        op_type = record["op_type"]
        target = str(record["target_memory_id"])
        fields = json.loads(record.get("fields_json") or "{}")
        if op_type in ("QDRANT_PATCH", "QDRANT_INSERT"):
            current_records = client.retrieve([target], with_vector=False)
            current = (current_records[0].get("payload") or {}) if current_records else {}
            inserted = json.loads(record.get("insert_payload_json") or "{}")
            expected_token = json.loads(record.get("expected_token_json") or "{}")
            is_new_insert = op_type == "QDRANT_INSERT" and not expected_token and not inserted.get("update_artifact_id")
            changes = {}
            record_conflicts = []
            if is_new_insert and not fields:
                if current and inserted.get("hash") and current.get("hash") == inserted.get("hash"):
                    changes["archived"] = {
                        "current": current.get("archived"), "restore_to": True, "will_restore": True,
                    }
                    changes["dream_state"] = {
                        "current": current.get("dream_state"), "restore_to": "rolled_back", "will_restore": True,
                    }
                elif current:
                    record_conflicts.append({
                        "journal_id": record["id"], "op_type": op_type,
                        "target_memory_id": target, "field": "hash",
                        "current": current.get("hash"), "expected_after": inserted.get("hash"),
                    })
            for field, pair in fields.items():
                if not isinstance(pair, (list, tuple)) or len(pair) != 2:
                    continue
                before, after = pair
                value = current.get(field)
                if value == after and before != after:
                    changes[field] = {
                        "current": value, "restore_to": before, "will_restore": True,
                    }
                elif value != before:
                    record_conflicts.append({
                        "journal_id": record["id"], "op_type": op_type,
                        "target_memory_id": target, "field": field,
                        "current": value, "expected_after": after,
                    })
            would_conflict.extend(record_conflicts)
            if changes or not record_conflicts:
                would_restore.append({
                    "journal_id": record["id"], "op_type": op_type,
                    "target_memory_id": target, "fields": changes,
                })
        elif op_type == "LEDGER_ONLY":
            would_restore.append({
                "journal_id": record["id"], "op_type": op_type,
                "target_memory_id": target, "fields": {},
            })
        elif op_type == "INDEX_WRITE":
            content = fields.get("content") or []
            if isinstance(content, list) and len(content) == 2:
                before, after = content
                path = Path(json.loads(record.get("insert_payload_json") or "{}").get("path") or "")
                current = path.read_text(encoding="utf-8") if path.is_file() else None
                if current == after and before != after:
                    would_restore.append({
                        "journal_id": record["id"], "op_type": op_type,
                        "target_memory_id": target,
                        "fields": {"content": {"current": current, "restore_to": before, "will_restore": True}},
                    })
                elif current != before:
                    would_conflict.append({
                        "journal_id": record["id"], "op_type": op_type,
                        "target_memory_id": target, "field": "content",
                        "current": current, "expected_after": after,
                    })
                else:
                    would_restore.append({
                        "journal_id": record["id"], "op_type": op_type,
                        "target_memory_id": target, "fields": {},
                    })
    return {"would_restore": would_restore, "would_conflict": would_conflict}


def rollback_run(cfg, led, run_id: str, *, qdrant=None, cascade: bool = False, dry_run: bool = False, memory_factory=None) -> dict:
    """Roll back one run, refusing later completed writers unless cascading."""
    client = qdrant or payload_ops._client(cfg)
    target_rows = _rows(led.con.execute("SELECT DISTINCT target_memory_id FROM dream_journal WHERE run_id=? AND user_id=?", (run_id, led.user_id)))
    targets = {row["target_memory_id"] for row in target_rows}
    later = _rows(led.con.execute(
        "SELECT DISTINCT j.run_id,r.started_at FROM dream_journal j JOIN dream_runs r ON r.run_id=j.run_id "
        "WHERE r.status='COMPLETED' AND r.user_id=? AND j.user_id=? AND j.run_id<>? "
        "AND r.started_at > (SELECT started_at FROM dream_runs WHERE run_id=? AND user_id=?) "
        "AND j.target_memory_id IN (%s)" % ",".join("?" * len(targets or {""})),
        (led.user_id, led.user_id, run_id, run_id, led.user_id, *targets),
    )) if targets else []
    if later and not cascade:
        return {"status": "REFUSED", "reason": "later-completed-run", "later_runs": [row["run_id"] for row in later]}
    memo_later = _rows(led.con.execute(
        "SELECT DISTINCT m.run_id,r.started_at FROM dream_cluster_memos m JOIN dream_runs r ON r.run_id=m.run_id "
        "WHERE r.status IN ('COMPLETED','PARTIAL') AND m.user_id=? AND m.run_id<>? "
        "AND r.started_at > (SELECT started_at FROM dream_runs WHERE run_id=? AND user_id=?) "
        "AND NOT EXISTS (SELECT 1 FROM dream_journal j WHERE j.run_id=m.run_id AND j.user_id=m.user_id)",
        (led.user_id, run_id, run_id, led.user_id),
    )) if cascade else []
    rows = _rows(led.con.execute("SELECT * FROM dream_journal WHERE run_id=? AND user_id=? AND status='APPLIED' ORDER BY seq DESC", (run_id, led.user_id)))
    if dry_run:
        plan = _dry_run_rollback(client, rows)
        return {
            "status": "DRY_RUN", "run_id": run_id,
            "later_runs": [row["run_id"] for row in later], **plan,
        }
    for later_run in sorted(
        {row["run_id"] for row in [*later, *memo_later]},
        key=lambda value: next(
            row["started_at"] for row in [*later, *memo_later] if row["run_id"] == value
        ),
        reverse=True,
    ):
        rollback_run(cfg, led, later_run, qdrant=client, cascade=True, memory_factory=memory_factory)
    conflicts = []
    with locks.qdrant_write_lock(cfg, 5.0):
        for record in rows:
            result = _recover_record(cfg, led, record, client, crash=False, memory_factory=memory_factory)
            conflicts.extend(result)
            status = "SKIPPED" if result == ["skipped"] else "ROLLBACK_CONFLICT" if result else "ROLLED_BACK"
            led.con.execute(
                "UPDATE dream_journal SET status=?,rolled_back_at=?,conflict_json=? WHERE id=?",
                (status, _now_iso(), json.dumps(result), record["id"]),
            )
        led.con.execute(
            "UPDATE dream_runs SET status='ROLLED_BACK',completed_at=? WHERE run_id=? AND user_id=?",
            (_now_iso(), run_id, led.user_id),
        )
        led.con.execute(
            "UPDATE dream_proposals SET status='ROLLED_BACK' WHERE run_id=? AND user_id=?",
            (run_id, led.user_id),
        )
        led.con.execute(
            "DELETE FROM dream_cluster_cache WHERE run_id=? AND user_id=?",
            (run_id, led.user_id),
        )
        led.con.execute(
            "DELETE FROM dream_cluster_memos WHERE run_id=? AND user_id=?",
            (run_id, led.user_id),
        )
        led.con.commit()
    return {"status": "ROLLED_BACK", "run_id": run_id, "conflicts": conflicts}


def _alias_topology(cfg, alias: str) -> None:
    """Point adapter and stack configuration at the active alias."""
    import json

    overrides = dict(getattr(cfg, "get", lambda *_: {})("stack_topology", {}) or {})
    overrides["collection"] = alias
    cfg._raw["stack_topology"] = overrides
    if hasattr(cfg, "save"):
        cfg.save()

    root = Path(getattr(cfg, "mem0_install", "") or "")
    path = root / "config.json"
    if not path.is_file():
        return
    raw = json.loads(path.read_text(encoding="utf-8"))
    vector_store = raw.setdefault("vector_store", {}).setdefault("config", {})
    vector_store["collection_name"] = alias
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(raw, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    temporary.replace(path)


def _alias_delta(before: list[dict], current: list[dict]) -> tuple[list[dict], list[str]]:
    copied = {str(point["id"]): point for point in before}
    live = {str(point["id"]): point for point in current}
    changed = [
        point for memory_id, point in live.items()
        if memory_id not in copied
        or point.get("payload") != copied[memory_id].get("payload")
        or point.get("vector") != copied[memory_id].get("vector")
    ]
    deleted = sorted(set(copied) - set(live))
    return changed, deleted


def shadow_alias_swap(cfg, *, copy_start: str, live_points: list[dict], qdrant=None,
                      run_id: str = "alias") -> dict:
    """Copy, barrier, replay, switch and catch up an opt-in shadow collection."""
    if (getattr(cfg, "dream", {}) or {}).get("commit_mode") != "shadow_alias":
        raise RuntimeError("shadow_alias commit mode is not enabled")
    from mem0_adapter import recall

    topology = recall.load_topology(cfg)
    collection = str(topology.get("collection") or "mem0")
    if collection.endswith("_active"):
        collection = collection[:-len("_active")]
    alias = f"{collection}_active"
    shadow = f"{collection}_dream_{run_id}"
    if qdrant is None:
        # Preserve the original helper contract for callers that only need the
        # replay plan.  The full copy/switch protocol requires an explicit client.
        barrier = Path(cfg.shared_dir) / "locks" / "alias-swap.barrier"
        barrier.parent.mkdir(parents=True, exist_ok=True)
        barrier.write_text(run_id, encoding="utf-8")
        replayed = [
            str(point["id"]) for point in live_points
            if str(point.get("payload", {}).get("created_at") or "") > copy_start
        ]
        barrier.unlink(missing_ok=True)
        return {"alias": alias, "replayed": replayed, "barrier_removed": True}

    client = qdrant
    barrier = Path(cfg.shared_dir) / "locks" / "alias-swap.barrier"
    barrier.parent.mkdir(parents=True, exist_ok=True)
    records = client.scroll_all_with_vectors()
    shadow_client = type(client)(client.base, shadow) if hasattr(client, "base") else client
    if hasattr(shadow_client, "create"):
        shadow_client.create(client.collection_params())
    shadow_client.upsert(records)
    barrier.write_text(run_id, encoding="utf-8")
    try:
        deadline = __import__("time").monotonic() + 60
        from mem0_adapter import federation

        data_dirs = [Path(cfg.data_dir), *federation.discover_sibling_data_dirs(Path(cfg.data_dir))]

        def in_flight_inserts() -> list[Path]:
            return [
                marker for data_dir in data_dirs
                for marker in (data_dir / "pending").glob("*.running")
            ]

        while in_flight_inserts() and __import__("time").monotonic() < deadline:
            __import__("time").sleep(0.05)
        if in_flight_inserts():
            raise TimeoutError("alias swap timed out waiting for in-flight inserts")
        with locks.alias_insert_lock(cfg):
            with locks.qdrant_write_lock(cfg, 5.0):
                current_records = client.scroll_all_with_vectors()
                changed, deleted = _alias_delta(records, current_records)
                if changed:
                    shadow_client.upsert(changed)
                if deleted and hasattr(shadow_client, "delete"):
                    shadow_client.delete(deleted)
                replayed = [str(point["id"]) for point in changed] + deleted
                if hasattr(client, "set_alias"):
                    client.set_alias(alias, shadow)
                else:
                    from mem0_adapter.qdrant_rest import _request
                    _request("POST", f"{client.base}/collections/aliases", {
                        "actions": [{"type": "create_alias", "collection_name": shadow, "alias_name": alias}],
                    })
        catch_up, catch_up_deleted = _alias_delta(current_records, client.scroll_all_with_vectors())
        if catch_up:
            shadow_client.upsert(catch_up)
        if catch_up_deleted and hasattr(shadow_client, "delete"):
            shadow_client.delete(catch_up_deleted)
        _alias_topology(cfg, alias)
        return {
            "alias": alias, "shadow": shadow, "replayed": replayed,
            "catch_up": [str(point["id"]) for point in catch_up] + catch_up_deleted,
            "barrier_removed": True,
        }
    finally:
        barrier.unlink(missing_ok=True)


__all__ = [
    "DREAM_NAMESPACE", "artifact_id", "proposal_id", "coalesce_operations", "guard_proposal",
    "restore_point", "commit_operations", "reconcile_runs", "rollback_run", "shadow_alias_swap",
]
