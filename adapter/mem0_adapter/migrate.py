"""Optional Phase 2 identity migration (DESIGN §9, SPEC §4.6/§10.3).

Migrates **only user-approved** Qdrant points to the target identity
(``user_id="default"``), preserving ``agent_id``/``app_id`` as provenance and
recording a ``migrated_from`` object. Nothing here runs automatically: the
pure seams below are exercised by ``tests/unit/test_migrate.py`` and the CLI
requires explicit ``--approve`` / ``--apply`` / ``--yes`` flags.

Review-sensitive rules pinned by the tests:
- The point ID always comes from the Qdrant scroll record, never
  ``payload["id"]`` (TC-MIG-12).
- Rollback restores a pre-existing ``migrated_from`` instead of deleting it,
  deletes an originally-absent key instead of writing an empty value, and only
  touches points the apply step actually changed (TC-MIG-13/14).
- ``apply_actions`` order is backup → set_payload → verify → write_config;
  ``config.json`` is only ever changed last (TC-MIG-06/09).
"""
from __future__ import annotations

import argparse
import json
import shutil
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence

from mem0_adapter import platforms

TARGET_USER_ID = "default"
TEST_SCOPES = ("smoke-test-", "test-", "install-check", "alex", "conc")
DEFAULT_BATCH_SIZE = 200

# Journal written by --apply so --rollback can restore the exact pre-apply
# state (point IDs + old identity), independent of the approval file.
JOURNAL_NAME = "migrate-journal.json"


@dataclass
class Action:
    """One approved point and the exact before/after payload fragments."""

    point_id: str
    old: dict
    new: dict


# ---------------------------------------------------------------------------
# Pure seams (unit-tested)
# ---------------------------------------------------------------------------

def _scroll_id(point: dict) -> str:
    """Point ID from the scroll record wrapper — never from payload["id"]."""
    return str(point.get("id") or "")


def classify_point(
    point: dict,
    *,
    approved_ids: Iterable[str],
    include_test_scopes: bool = False,
    target_user_id: str = TARGET_USER_ID,
) -> Action | None:
    """Classify one Qdrant scroll record ``{"id": ..., "payload": {...}}``.

    Returns an :class:`Action` only for an approved, migratable point;
    ``None`` means "do not touch" (not approved, not a memory, already at the
    target identity, or a test scope without ``include_test_scopes``).
    """
    pid = _scroll_id(point)
    approved = set(approved_ids)
    if not pid or pid not in approved:
        return None
    payload = point.get("payload") or {}
    user = str(payload.get("user_id") or "")
    agent = str(payload.get("agent_id") or "")
    app = str(payload.get("app_id") or "")
    if not payload.get("data"):
        return None
    if user == target_user_id:
        return None
    if user.startswith(TEST_SCOPES) and not include_test_scopes:
        return None
    old = {
        "user_id": user,
        "user_id_present": "user_id" in payload,
        "agent_id": agent,
        "app_id": app,
        "migrated_from_present": "migrated_from" in payload,
        "migrated_from": payload.get("migrated_from"),
    }
    migrated_from = {"user_id": user, "agent_id": agent, "app_id": app}
    migrated_from["migrated_at"] = datetime.now(timezone.utc).isoformat(
        timespec="seconds"
    )
    return Action(
        point_id=pid,
        old=old,
        new={"user_id": target_user_id, "migrated_from": migrated_from},
    )


def _skip_reason(point: dict, approved: set[str], target_user_id: str) -> str:
    pid = _scroll_id(point)
    if not pid or pid not in approved:
        return "not approved"
    payload = point.get("payload") or {}
    user = str(payload.get("user_id") or "")
    if not payload.get("data"):
        return "no data/text (not a memory)"
    if user == target_user_id:
        return "already migrated"
    if user.startswith(TEST_SCOPES):
        return "test scope"
    return "skip"


def build_inventory(
    points: Sequence[dict],
    *,
    approved_ids: Iterable[str],
    include_test_scopes: bool = False,
    target_user_id: str = TARGET_USER_ID,
) -> list[dict]:
    """Inventory rows for every scanned point; the user edits/approves them.

    ``proposed`` is ``"approve"`` only when :func:`classify_point` yields an
    action for the given approval set; every other row is ``"skip"`` with a
    reason. Evidence (identity fields) is shown to inform approval, never a
    substitute for it (FR-MIG-03).
    """
    approved = set(approved_ids)
    rows: list[dict] = []
    for point in points:
        pid = _scroll_id(point)
        payload = point.get("payload") or {}
        action = classify_point(
            point,
            approved_ids=approved,
            include_test_scopes=include_test_scopes,
            target_user_id=target_user_id,
        )
        evidence = {
            "has_data": bool(payload.get("data")),
            "project_id": payload.get("project_id"),
            "session_id": payload.get("session_id"),
            "created_at": payload.get("created_at"),
            "updated_at": payload.get("updated_at"),
        }
        rows.append(
            {
                "point_id": pid,
                "old_identity": {
                    "user_id": str(payload.get("user_id") or ""),
                    "agent_id": str(payload.get("agent_id") or ""),
                    "app_id": str(payload.get("app_id") or ""),
                },
                "user_id_present": "user_id" in payload,
                "migrated_from_present": "migrated_from" in payload,
                "evidence": evidence,
                "proposed": "approve" if action is not None else "skip",
                "reason": "approved" if action is not None else _skip_reason(
                    point, approved, target_user_id
                ),
            }
        )
    return rows


def rollback_operations(actions: Sequence[Action]) -> list[dict]:
    """Per-point restore ops for exactly the points apply changed.

    ``{"point_id", "set": {...}, "delete": [...]}``: an originally present
    field is restored via ``set``; an originally absent field is restored by
    ``delete`` (never by writing an empty value).
    """
    ops: list[dict] = []
    for action in actions:
        old = action.old
        set_payload: dict[str, Any] = {}
        delete_keys: list[str] = []
        if old.get("user_id_present"):
            set_payload["user_id"] = old.get("user_id", "")
        else:
            delete_keys.append("user_id")
        if old.get("migrated_from_present"):
            set_payload["migrated_from"] = old.get("migrated_from")
        else:
            delete_keys.append("migrated_from")
        ops.append(
            {"point_id": action.point_id, "set": set_payload, "delete": delete_keys}
        )
    return ops


def assert_capture_idle(*, capture_active: bool, force: bool = False) -> None:
    """Refuse to migrate while capture/flush work is in flight (FR-MIG-04)."""
    if capture_active and not force:
        raise RuntimeError(
            "capture/flush activity is in flight; wait for the queue to drain "
            "or pass --force"
        )


def apply_actions(
    actions: Sequence[Action],
    *,
    backup: Callable[[], Any],
    set_payload: Callable[[Action], Any],
    verify: Callable[[], Any],
    write_config: Callable[[], Any],
) -> None:
    """backup → set_payload (every action) → verify → write_config (last).

    If ``backup`` or ``verify`` raises, ``write_config`` is never called, so
    ``config.json`` is only changed after the data is verified (TC-MIG-09).
    """
    backup()
    for action in actions:
        set_payload(action)
    verify()
    write_config()


# ---------------------------------------------------------------------------
# Qdrant REST adapter (stdlib urllib, loopback only — DESIGN §9.3)
# ---------------------------------------------------------------------------

def _request(method: str, url: str, body: dict | None = None, timeout: float = 30.0) -> dict:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 (loopback)
        return json.loads(resp.read().decode("utf-8", "replace"))


class QdrantRest:
    def __init__(self, base_url: str, collection: str) -> None:
        self.base = base_url.rstrip("/")
        self.collection = collection

    def points_count(self) -> int:
        out = _request("GET", f"{self.base}/collections/{self.collection}")
        return int((out.get("result") or {}).get("points_count") or 0)

    def scroll(self, limit: int = 256) -> Iterable[dict]:
        """Yield every record ``{"id", "payload"}`` (vectors excluded)."""
        offset = None
        while True:
            body: dict[str, Any] = {
                "limit": limit,
                "with_payload": True,
                "with_vector": False,
            }
            if offset is not None:
                body["offset"] = offset
            out = _request(
                "POST", f"{self.base}/collections/{self.collection}/points/scroll", body
            )
            result = out.get("result") or {}
            for rec in result.get("points") or []:
                yield {"id": str(rec.get("id")), "payload": rec.get("payload") or {}}
            offset = result.get("next_page_offset")
            if offset is None:
                return

    def scroll_ids(self, point_ids: Sequence[str]) -> list[dict]:
        if not point_ids:
            return []
        out = _request(
            "POST",
            f"{self.base}/collections/{self.collection}/points",
            {"ids": list(point_ids), "with_payload": True},
        )
        return [
            {"id": str(rec.get("id")), "payload": rec.get("payload") or {}}
            for rec in out.get("result") or []
        ]

    def set_payload(self, payload: dict, point_ids: Sequence[str]) -> None:
        if not point_ids:
            return
        _request(
            "POST",
            f"{self.base}/collections/{self.collection}/points/payload",
            {"payload": payload, "points": list(point_ids)},
        )

    def delete_payload(self, keys: Sequence[str], point_ids: Sequence[str]) -> None:
        if not point_ids:
            return
        _request(
            "POST",
            f"{self.base}/collections/{self.collection}/points/payload/delete",
            {"keys": list(keys), "points": list(point_ids)},
        )

    def collection_params(self) -> dict:
        out = _request("GET", f"{self.base}/collections/{self.collection}")
        return ((out.get("result") or {}).get("params") or {}).get("vectors") or {}

    def create(self, vectors: dict) -> None:
        _request("PUT", f"{self.base}/collections/{self.collection}",
                 {"vectors": vectors or {"size": 4, "distance": "Cosine"}})

    def drop(self) -> None:
        _request("DELETE", f"{self.base}/collections/{self.collection}")

    def scroll_all_with_vectors(self, limit: int = 64) -> list[dict]:
        """Full copy support: every point including its vector."""
        records: list[dict] = []
        offset = None
        while True:
            body: dict[str, Any] = {
                "limit": limit,
                "with_payload": True,
                "with_vector": True,
            }
            if offset is not None:
                body["offset"] = offset
            out = _request(
                "POST", f"{self.base}/collections/{self.collection}/points/scroll", body
            )
            result = out.get("result") or {}
            records.extend(result.get("points") or [])
            offset = result.get("next_page_offset")
            if offset is None:
                return records

    def upsert(self, points: Sequence[dict]) -> None:
        if not points:
            return
        _request(
            "PUT",
            f"{self.base}/collections/{self.collection}/points?wait=true",
            {"points": list(points)},
        )

    def snapshot(self) -> bool:
        """Best-effort server snapshot; caller falls back to file backups."""
        try:
            _request("POST", f"{self.base}/collections/{self.collection}/snapshots", {}, timeout=120.0)
            return True
        except (urllib.error.URLError, OSError):
            return False


# ---------------------------------------------------------------------------
# Approval file / journal
# ---------------------------------------------------------------------------

def load_approved(path: Path) -> set[str]:
    """Approved point IDs from an inventory file (``proposed == "approve"``)."""
    rows = json.loads(Path(path).read_text(encoding="utf-8"))
    return {
        str(row.get("point_id") or "")
        for row in rows
        if isinstance(row, dict) and row.get("proposed") == "approve"
    }


def _write_journal(path: Path, actions: Sequence[Action]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            [
                {"point_id": a.point_id, "old": a.old, "new": a.new}
                for a in actions
            ],
            indent=2,
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )


def load_journal(path: Path) -> list[Action]:
    rows = json.loads(Path(path).read_text(encoding="utf-8"))
    return [Action(point_id=str(r["point_id"]), old=r["old"], new=r["new"]) for r in rows]


# ---------------------------------------------------------------------------
# Capture-idle probe
# ---------------------------------------------------------------------------

def capture_is_active() -> bool:
    """True when handoff files are queued or running (DESIGN §9.2)."""
    try:
        from mem0_adapter import handoff

        pending = handoff.pending_dir()
        if not pending.is_dir():
            return False
        return any(pending.glob("*.json")) or any(pending.glob("*.running"))
    except Exception:  # noqa: BLE001 — probe failure must not crash the CLI
        return False


# ---------------------------------------------------------------------------
# CLI (DESIGN §9.1)
# ---------------------------------------------------------------------------

def _backup_files(cfg, backup_dir: Path) -> list[str]:
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    dest = backup_dir / stamp
    dest.mkdir(parents=True, exist_ok=True)
    saved: list[str] = []
    data_dir = Path(cfg.data_dir)
    for name in ("config.json", "provenance.db", "archive-index.db"):
        src = data_dir / name
        if src.is_file():
            shutil.copy2(src, dest / name)
            saved.append(name)
    if cfg.config_path.is_file() and str(cfg.config_path) not in saved:
        shutil.copy2(cfg.config_path, dest / "adapter-config.json")
    return [str(dest)]


def _rehearse(rest: QdrantRest, actions: Sequence[Action], target: str) -> int:
    """FR-MIG-08: prove apply + rollback on a copy before touching the real store."""
    copy_name = f"{rest.collection}_copy"
    copy = QdrantRest(rest.base, copy_name)
    try:
        copy.drop()  # clear any stale copy
    except (urllib.error.URLError, OSError):
        pass
    copy.create(rest.collection_params())
    points = rest.scroll_all_with_vectors()
    for start in range(0, len(points), DEFAULT_BATCH_SIZE):
        copy.upsert(points[start : start + DEFAULT_BATCH_SIZE])
    count_before = copy.points_count()
    try:
        for action in actions:
            copy.set_payload(action.new, [action.point_id])
        after = {r["id"]: r["payload"] for r in copy.scroll_ids([a.point_id for a in actions])}
        bad = [
            pid
            for pid in (a.point_id for a in actions)
            if str((after.get(pid) or {}).get("user_id") or "") != target
        ]
        if bad or copy.points_count() != count_before:
            platforms.log_stderr(f"rehearse FAILED on {copy_name}: {bad or 'count changed'}")
            return 1
        for op in rollback_operations(actions):
            if op.get("set"):
                copy.set_payload(op["set"], [op["point_id"]])
            if op.get("delete"):
                copy.delete_payload(op["delete"], [op["point_id"]])
        back = {r["id"]: r["payload"] for r in copy.scroll_ids([a.point_id for a in actions])}
        wrong: list[str] = []
        for action in actions:
            payload = back.get(action.point_id) or {}
            old = action.old
            if ("user_id" in payload) != bool(old.get("user_id_present")) or (
                old.get("user_id_present")
                and str(payload.get("user_id")) != str(old.get("user_id"))
            ):
                wrong.append(action.point_id)
            elif ("migrated_from" in payload) != bool(
                old.get("migrated_from_present")
            ) or (
                old.get("migrated_from_present")
                and payload.get("migrated_from") != old.get("migrated_from")
            ):
                wrong.append(action.point_id)
        ok = not wrong and copy.points_count() == count_before
        print(json.dumps({"status": "rehearsed" if ok else "rehearse_failed",
                          "copy": copy_name, "points": len(actions)}))
        return 0 if ok else 1
    finally:
        copy.drop()


def main(argv: list[str] | None = None) -> int:
    from mem0_adapter import config as config_mod
    from mem0_adapter import recall

    parser = argparse.ArgumentParser(prog="python -m mem0_adapter migrate")
    parser.add_argument("--inventory-out", metavar="FILE")
    parser.add_argument("--approve", metavar="FILE")
    parser.add_argument("--rehearse", action="store_true")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--verify", action="store_true")
    parser.add_argument("--rollback", action="store_true")
    parser.add_argument("--qdrant-url", default="")
    parser.add_argument("--collection", default="")
    parser.add_argument("--target-user-id", default=TARGET_USER_ID)
    parser.add_argument("--batch-size", type=int, default=DEFAULT_BATCH_SIZE)
    parser.add_argument("--backup-dir", default="")
    parser.add_argument("--include-test-scopes", action="store_true")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--yes", action="store_true")
    args = parser.parse_args(argv)

    cfg = config_mod.load_config_safe()
    topo = recall.load_topology(cfg)
    base = args.qdrant_url or f"http://{topo['host']}:{topo['port']}"
    if urllib.parse.urlparse(base).hostname not in ("127.0.0.1", "localhost", "::1"):
        platforms.log_stderr("migrate: refusing non-loopback Qdrant URL")
        return 2
    collection = args.collection or topo["collection"]
    rest = QdrantRest(base, collection)
    target = args.target_user_id
    backup_dir = Path(args.backup_dir) if args.backup_dir else Path(cfg.data_dir) / "migrate-backups"

    if args.inventory_out:
        points = list(rest.scroll())
        approved = load_approved(Path(args.approve)) if args.approve else set()
        rows = build_inventory(
            points,
            approved_ids=approved,
            include_test_scopes=args.include_test_scopes,
            target_user_id=target,
        )
        out = Path(args.inventory_out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(rows, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"inventory: {len(rows)} points -> {out} (no writes performed)")
        return 0

    if not args.approve:
        platforms.log_stderr("migrate: --approve FILE is required for this verb")
        return 2
    approved = load_approved(Path(args.approve))
    if not approved:
        platforms.log_stderr("migrate: no approved point IDs; nothing to do")
        return 2

    records = rest.scroll_ids(sorted(approved))
    actions = [
        a
        for a in (
            classify_point(
                rec,
                approved_ids=approved,
                include_test_scopes=args.include_test_scopes,
                target_user_id=target,
            )
            for rec in records
        )
        if a is not None
    ]

    if args.verify:
        count = rest.points_count()
        after = {r["id"]: r for r in rest.scroll_ids(sorted(approved))}
        bad = [
            pid
            for pid in approved
            if str((after.get(pid) or {}).get("payload", {}).get("user_id") or "") != target
        ]
        print(json.dumps({"points_count": count, "not_at_target": sorted(bad)}))
        return 0 if not bad else 1

    if args.rollback:
        journal = backup_dir / JOURNAL_NAME
        if not journal.is_file():
            platforms.log_stderr(f"migrate: no journal at {journal}; cannot roll back")
            return 2
        rollback_actions = load_journal(journal)
        for op in rollback_operations(rollback_actions):
            if op.get("set"):
                rest.set_payload(op["set"], [op["point_id"]])
            if op.get("delete"):
                rest.delete_payload(op["delete"], [op["point_id"]])
        print(f"rolled back {len(rollback_actions)} points from {journal}")
        return 0

    if not actions:
        print("migrate: nothing to change (all approved points already migrated or skipped)")
        return 0

    assert_capture_idle(capture_active=capture_is_active(), force=args.force)

    if args.rehearse:
        return _rehearse(rest, actions, target)

    if not args.apply:
        platforms.log_stderr(
            f"migrate: {len(actions)} approved actions pending; pass --apply to write"
        )
        return 2

    if not args.yes:
        platforms.log_stderr(
            f"migrate: about to migrate {len(actions)} points to user_id={target!r}; "
            "pass --yes to confirm"
        )
        return 2

    count_before = rest.points_count()

    def _backup() -> None:
        dest = _backup_files(cfg, backup_dir)
        rest.snapshot()
        print(f"backup written to {dest[0]}")

    def _set(action: Action) -> None:
        rest.set_payload(action.new, [action.point_id])

    def _verify() -> None:
        count_after = rest.points_count()
        if count_after != count_before:
            raise RuntimeError(
                f"points_count changed ({count_before} -> {count_after}); aborting"
            )
        after = {r["id"]: r for r in rest.scroll_ids([a.point_id for a in actions])}
        bad = [
            pid
            for pid in (a.point_id for a in actions)
            if str((after.get(pid) or {}).get("payload", {}).get("user_id") or "") != target
        ]
        if bad:
            raise RuntimeError(f"points not at target identity after apply: {bad}")

    def _write_config() -> None:
        _backup_files(cfg, backup_dir)
        cfg._raw["user_id"] = target
        cfg.user_id = target
        cfg.save()
        _write_journal(backup_dir / JOURNAL_NAME, actions)
        print(f"config.json updated to user_id={target!r} (journal: {backup_dir / JOURNAL_NAME})")

    apply_actions(
        actions,
        backup=_backup,
        set_payload=_set,
        verify=_verify,
        write_config=_write_config,
    )
    print(json.dumps({"status": "applied", "approved": len(approved), "migrated": len(actions)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
