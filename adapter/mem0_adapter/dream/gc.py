"""Retention-gated Dream garbage collection with a cold archive."""
from __future__ import annotations

import gzip
import json
from datetime import datetime, timezone
from pathlib import Path

from mem0_adapter import ledger as ledger_mod
from mem0_adapter import locks, payload_ops


class GcDisabled(RuntimeError):
    pass


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parse(value) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed


def _active_lineage(led, memory_id: str) -> bool:
    row = led.con.execute(
        "SELECT 1 FROM dream_lineage l JOIN dream_artifacts a "
        "ON a.user_id=l.user_id AND a.memory_id=l.child_memory_id "
        "WHERE l.user_id=? AND l.parent_memory_id=? AND a.dream_state='active' LIMIT 1",
        (led.user_id, memory_id),
    ).fetchone()
    return row is not None


def run_gc(cfg, *, qdrant=None, led=None, older_than_days: int | None = None,
           dry_run: bool = False) -> dict:
    dream = getattr(cfg, "dream", {}) or {}
    if not dream.get("allow_hard_delete", False):
        raise GcDisabled("dream gc requires dream.allow_hard_delete=true")
    days = int(
        dream.get("hard_delete_retention_days", 90)
        if older_than_days is None
        else older_than_days
    )
    if days < 1:
        raise ValueError("GC retention must be at least one day")
    client = qdrant or payload_ops._client(cfg)
    own_ledger = led is None
    led = led or ledger_mod.open_ledger(cfg)
    cutoff = _now().timestamp() - days * 86400
    candidates = []
    try:
        flt = {"must": [
            {"key": "user_id", "match": {"value": cfg.user_id}},
            {"key": "archived", "match": {"value": True}},
        ]}
        from mem0_adapter.qdrant_rest import scroll_filtered_records

        for record in scroll_filtered_records(client, flt, with_vector=True, limit=250):
            memory_id = str(record.get("id"))
            payload = record.get("payload") or {}
            archived_at = _parse(payload.get("archived_at"))
            if archived_at is not None and archived_at.timestamp() <= cutoff and not _active_lineage(led, memory_id):
                candidates.append(record)
        if dry_run:
            return {"status": "DRY_RUN", "candidates": [str(r["id"]) for r in candidates], "purged": 0}
        archive_dir = Path(cfg.shared_dir) / "dream" / "cold-archive"
        archive_path = archive_dir / f"{_now().strftime('%Y-%m')}.jsonl.gz"
        purge = []
        if candidates:
            with locks.qdrant_write_lock(cfg, 5.0):
                for record in candidates:
                    memory_id = str(record["id"])
                    current_records = client.retrieve([memory_id], with_vector=False)
                    if not current_records:
                        continue
                    current = current_records[0].get("payload") or {}
                    archived_at = _parse(current.get("archived_at"))
                    if (
                        current.get("archived") is not True
                        or archived_at is None
                        or archived_at.timestamp() > cutoff
                        or _active_lineage(led, memory_id)
                        or payload_ops.token(current) != payload_ops.token(record.get("payload") or {})
                    ):
                        continue
                    purge.append(record)
                if purge:
                    archive_dir.mkdir(parents=True, exist_ok=True)
                    archive_path = archive_dir / f"{_now().strftime('%Y-%m')}.jsonl.gz"
                    with gzip.open(archive_path, "at", encoding="utf-8") as handle:
                        for record in purge:
                            handle.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")
                    if led.con.in_transaction:
                        led.con.rollback()
                    led.con.execute("BEGIN")
                    try:
                        client.delete([str(record["id"]) for record in purge])
                        for record in purge:
                            memory_id = str(record["id"])
                            current = led.get_state(memory_id) or {}
                            led.con.execute(
                                "INSERT INTO memory_state(user_id,memory_id,kind,archived,dream_state,decay_factor,encounter_count,updated_at) "
                                "VALUES(?,?,?,?,?,1.0,1,?) ON CONFLICT(user_id,memory_id) DO UPDATE SET "
                                "kind=excluded.kind,archived=1,dream_state='purged',updated_at=excluded.updated_at",
                                (led.user_id, memory_id, current.get("kind") or "dream", 1, "purged", _now().isoformat()),
                            )
                        led.con.commit()
                    except Exception:
                        led.con.rollback()
                        for record in purge:
                            memory_id = str(record["id"])
                            current_records = client.retrieve([memory_id], with_vector=True)
                            if not current_records:
                                client.upsert([record])
                        raise
        return {
            "status": "COMPLETED", "archive": str(archive_path) if purge else None,
            "candidates": [str(record["id"]) for record in candidates],
            "purged": len(purge) if candidates else 0,
        }
    finally:
        if own_ledger:
            led.close()


__all__ = ["GcDisabled", "run_gc"]
