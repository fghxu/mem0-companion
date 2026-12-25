"""CAS-checked Qdrant payload patches with revision and write-lock handling."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from mem0_adapter import locks


@dataclass
class PatchResult:
    status: str
    before: dict[str, Any]
    token_before: dict[str, Any] | None
    token_after: dict[str, Any] | None


def token(payload: dict) -> dict[str, Any]:
    return {
        "hash": payload.get("hash"),
        "updated_at": payload.get("updated_at"),
        "rev": int(payload.get("rev") or 0),
    }


def _client(cfg):
    from mem0_adapter import qdrant_rest

    return qdrant_rest.QdrantRest.for_cfg(cfg)


def get_points(cfg, ids: list[str], *, with_vector: bool = False) -> dict[str, dict]:
    ids = [str(value) for value in ids]
    if not ids:
        return {}
    records = _client(cfg).retrieve(ids, with_vector=with_vector)
    return {
        str(record["id"]): record.get("payload") or {}
        for record in records
        if record.get("id") is not None
    }


def patch_payload(
    cfg, memory_id: str, fields: dict, *, expected_token: dict | None = None,
    lock_held: bool = False, lock_timeout: float = 5.0,
) -> PatchResult:
    memory_id = str(memory_id)
    if lock_held:
        return _patch(cfg, memory_id, fields, expected_token)
    try:
        with locks.qdrant_write_lock(cfg, lock_timeout):
            return _patch(cfg, memory_id, fields, expected_token)
    except locks.LockTimeout:
        return PatchResult("lock-timeout", {}, None, None)
    except Exception:
        return PatchResult("error", {}, None, None)


def _patch(cfg, memory_id: str, fields: dict, expected_token: dict | None) -> PatchResult:
    try:
        points = get_points(cfg, [memory_id])
        current = points.get(memory_id)
        if current is None:
            return PatchResult("missing", {}, None, None)
        before_token = token(current)
        if expected_token is not None and expected_token != before_token:
            return PatchResult("cas-conflict", {}, before_token, None)
        before = {key: current.get(key) for key in fields}
        revision = before_token["rev"] + 1
        _client(cfg).set_payload({**fields, "rev": revision}, [memory_id], wait=True)
        after = dict(current)
        after.update(fields)
        after["rev"] = revision
        return PatchResult("ok", before, before_token, token(after))
    except Exception:
        return PatchResult("error", {}, None, None)


__all__ = ["PatchResult", "get_points", "token", "patch_payload"]
