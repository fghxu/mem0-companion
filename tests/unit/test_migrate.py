"""TC-MIG-* — optional Phase 2 migration logic (unit level).

The live apply/rollback test is in tests/integration/test_migrate_live.py.
These tests pin the review-sensitive rules: point IDs come from the Qdrant
scroll record, prior ``migrated_from`` values are restored, and rollback only
touches points that actually changed.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


@pytest.fixture(scope="module")
def migrate():
    try:
        from mem0_adapter import migrate as module
    except Exception as exc:  # noqa: BLE001
        pytest.fail(f"mem0_adapter.migrate is not implemented: {exc}")
    return module


@pytest.fixture(scope="module")
def points():
    return json.loads(
        (FIXTURES / "migration" / "legacy_points.json").read_text(encoding="utf-8")
    )


def _point(pid: str, payload: dict) -> dict:
    return {"id": pid, "payload": payload}


def test_mig_01_approval_inventory_is_explicit(migrate, points):
    approved = {"p-companion", "p-agent-only"}
    inventory = migrate.build_inventory(points, approved_ids=approved)
    by_id = {row["point_id"]: row for row in inventory}

    assert by_id["p-companion"]["proposed"] == "approve"
    assert by_id["p-agent-only"]["proposed"] == "approve"
    assert by_id["p-official-personal"]["proposed"] == "skip"
    assert by_id.get("p-migrated", {}).get("proposed", "skip") == "skip"
    assert by_id.get("p-junk", {}).get("proposed", "skip") == "skip"


def test_mig_04_test_scopes_are_skipped_by_default(migrate):
    point = _point("p-test", {"data": "x", "user_id": "smoke-test-abc"})
    assert migrate.classify_point(point, approved_ids={"p-test"}) is None
    action = migrate.classify_point(
        point, approved_ids={"p-test"}, include_test_scopes=True
    )
    assert action is not None
    assert action.point_id == "p-test"


def test_mig_12_point_id_comes_from_the_scroll_record(migrate):
    point = _point(
        "p-point-id",
        {"id": "payload-id", "data": "x", "user_id": "frank"},
    )
    action = migrate.classify_point(point, approved_ids={"p-point-id"})
    assert action is not None
    assert action.point_id == "p-point-id"
    # The payload id is never an approval key.
    assert migrate.classify_point(point, approved_ids={"payload-id"}) is None


def test_mig_13_prior_migrated_from_is_preserved_in_the_action(migrate):
    point = _point(
        "p-existing",
        {
            "data": "x",
            "user_id": "frank",
            "migrated_from": {"user_id": "older-user", "app_id": "older-app"},
        },
    )
    action = migrate.classify_point(point, approved_ids={"p-existing"})
    assert action.old["migrated_from_present"] is True
    assert action.old["migrated_from"] == {
        "user_id": "older-user",
        "app_id": "older-app",
    }


def test_mig_14_rollback_restores_prior_migrated_from(migrate):
    action = migrate.classify_point(
        _point(
            "p-existing",
            {
                "data": "x",
                "user_id": "frank",
                "migrated_from": {"user_id": "older-user"},
            },
        ),
        approved_ids={"p-existing"},
    )
    operations = migrate.rollback_operations([action])
    assert len(operations) == 1
    op = operations[0]
    assert op["point_id"] == "p-existing"
    assert op["set"]["migrated_from"] == {"user_id": "older-user"}
    assert "migrated_from" not in op.get("delete", [])


def test_mig_15_rollback_deletes_an_absent_migrated_from(migrate):
    action = migrate.classify_point(
        _point("p-new", {"data": "x", "user_id": "frank"}),
        approved_ids={"p-new"},
    )
    op = migrate.rollback_operations([action])[0]
    assert "migrated_from" in op["delete"]
    assert "migrated_from" not in op["set"]


def test_mig_16_rollback_restores_an_absent_user_id_by_deleting_it(migrate):
    action = migrate.classify_point(
        _point("p-agent-only", {"data": "x", "agent_id": "agent-1", "app_id": "app-1"}),
        approved_ids={"p-agent-only"},
    )
    op = migrate.rollback_operations([action])[0]
    assert "user_id" in op["delete"]
    assert "user_id" not in op["set"]


def test_mig_17_already_migrated_points_are_not_actions(migrate):
    point = _point("p-migrated", {"data": "x", "user_id": "default"})
    assert migrate.classify_point(point, approved_ids={"p-migrated"}) is None


def test_mig_08_capture_must_be_idle_unless_forced(migrate):
    with pytest.raises(RuntimeError):
        migrate.assert_capture_idle(capture_active=True, force=False)
    migrate.assert_capture_idle(capture_active=True, force=True)
    migrate.assert_capture_idle(capture_active=False, force=False)


def test_mig_06_09_backup_then_apply_then_verify_then_config(migrate):
    action = migrate.classify_point(
        _point("p-order", {"data": "x", "user_id": "frank"}),
        approved_ids={"p-order"},
    )
    calls: list[str] = []

    migrate.apply_actions(
        [action],
        backup=lambda: calls.append("backup"),
        set_payload=lambda _action: calls.append("set_payload"),
        verify=lambda: calls.append("verify"),
        write_config=lambda: calls.append("write_config"),
    )

    assert calls == ["backup", "set_payload", "verify", "write_config"]


def test_mig_10_phase0_filter_builder_does_not_require_migration(migrate):
    from mem0_adapter import scoping

    class Repo:
        project_id = "proj-1"
        app_id = "app-1"
        directory = ""

    filters = scoping.build_search_filters("frank", Repo(), scope="global")
    assert filters == {"user_id": "frank"}
