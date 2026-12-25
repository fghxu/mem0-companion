"""Dream commit guards, deterministic ids, restore and crash reconciliation."""
from __future__ import annotations

import json
import uuid

from mem0_adapter import payload_ops

from mem0_adapter.dream import DREAM_NAMESPACE


def artifact_id(proposal_id: str) -> str:
    return str(uuid.uuid5(DREAM_NAMESPACE, proposal_id))


def coalesce_operations(operations: list[dict]) -> list[dict]:
    merged: dict[str, dict] = {}
    for operation in operations:
        key = str(operation.get("target_memory_id") or operation.get("proposal_id") or "")
        if key not in merged:
            merged[key] = {**operation, "fields": dict(operation.get("fields") or {})}
        else:
            merged[key]["fields"].update(operation.get("fields") or {})
    return list(merged.values())


def guard_proposal(cfg, target: str, expected_token: dict, *, qdrant=None, parents=()) -> str:
    client = qdrant or payload_ops._client(cfg)
    ids = [target, *parents]
    points = {
        str(record.get("id")): record.get("payload") or {}
        for record in client.retrieve(ids, with_vector=False)
    }
    for memory_id in ids:
        payload = points.get(memory_id)
        if payload is None or payload.get("archived") is True:
            return "ABORTED_CAS"
        if memory_id == target and payload_ops.token(payload) != expected_token:
            return "ABORTED_CAS"
    return "OK"


def restore_point(cfg, memory_id: str, *, qdrant=None) -> None:
    client = qdrant or payload_ops._client(cfg)
    payload = client.retrieve([memory_id], with_vector=False)[0].get("payload") or {}
    client.set_payload(
        {"archived": False, "dream_state": "active", "superseded_by": None,
         "rev": int(payload.get("rev") or 0) + 1},
        [memory_id], wait=True,
    )


def reconcile_runs(cfg, led, *, qdrant=None) -> dict:
    from mem0_adapter.dream import rollback

    client = qdrant or payload_ops._client(cfg)
    rows = led.con.execute(
        "SELECT * FROM dream_journal WHERE status IN ('PREPARED','APPLIED') ORDER BY seq DESC"
    ).fetchall()
    conflicts = []
    for row in rows:
        columns = [item[0] for item in led.con.execute("SELECT * FROM dream_journal LIMIT 0").description]
        record = dict(zip(columns, row))
        if record["op_type"] == "QDRANT_INSERT":
            payload = json.loads(record["insert_payload_json"] or "{}")
            current = client.retrieve([record["target_memory_id"]], with_vector=False)
            if current:
                client.set_payload(
                    {"archived": True, "dream_state": "rolled_back",
                     "rev": int((current[0].get("payload") or {}).get("rev") or 0) + 1},
                    [record["target_memory_id"]], wait=True,
                )
        elif record["op_type"] == "QDRANT_PATCH":
            fields = json.loads(record["fields_json"] or "{}")
            current = client.retrieve([record["target_memory_id"]], with_vector=False)
            if current:
                result = rollback.invert_fields(current[0].get("payload") or {}, fields)
                if result["fields"]:
                    client.set_payload(
                        {**result["fields"], "rev": int((current[0].get("payload") or {}).get("rev") or 0) + 1},
                        [record["target_memory_id"]], wait=True,
                    )
                conflicts.extend(result["conflicts"])
        led.con.execute(
            "UPDATE dream_journal SET status='ROLLED_BACK',rolled_back_at=?,conflict_json=? WHERE id=?",
            (rollback._now_iso(), json.dumps(conflicts), row[0]),
        )
    led.con.execute(
        "UPDATE dream_runs SET status='ROLLED_BACK_AFTER_CRASH',completed_at=? WHERE status='COMMITTING'",
        (rollback._now_iso(),),
    )
    led.con.commit()
    return {"status": "ROLLED_BACK_AFTER_CRASH", "conflicts": conflicts}


def shadow_alias_swap(cfg, *, copy_start: str, live_points: list[dict]) -> dict:
    """Opt-in alias swap helper; replay live points created after the copy start."""
    from pathlib import Path

    if (getattr(cfg, "dream", {}) or {}).get("commit_mode") != "shadow_alias":
        raise RuntimeError("shadow_alias commit mode is not enabled")
    barrier = Path(cfg.shared_dir) / "locks" / "alias-swap.barrier"
    barrier.parent.mkdir(parents=True, exist_ok=True)
    barrier.write_text("swap", encoding="utf-8")
    replayed = [
        str(point["id"]) for point in live_points
        if str(point.get("payload", {}).get("created_at") or "") > copy_start
    ]
    barrier.unlink(missing_ok=True)
    collection = str((getattr(cfg, "get", lambda *_: {})("stack_topology", {}) or {}).get("collection") or "mem0")
    return {
        "alias": f"{collection}_active", "replayed": replayed,
        "barrier_removed": not barrier.exists(),
    }


__all__ = [
    "DREAM_NAMESPACE", "artifact_id", "coalesce_operations", "guard_proposal",
    "restore_point", "reconcile_runs", "shadow_alias_swap",
]
