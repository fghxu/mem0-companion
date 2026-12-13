"""TC-MIG-02/03/05/07/11 — optional Phase 2 live migration tests.

Phase 2 is optional and does not gate Phase 0/1. The unit tests in
``tests/unit/test_migrate.py`` already pin the review-sensitive rules:
scroll-record point IDs, approval gating, prior ``migrated_from`` restore,
and changed-point-only rollback.

Enable this module when ``adapter/mem0_adapter/migrate.py`` and its Qdrant
REST adapter exist. Use only a throwaway collection named
``mem0_test_migrate_<run>`` and delete it in teardown.
"""
from __future__ import annotations

import pytest

pytestmark = pytest.mark.skip(
    reason=(
        "Phase 2 optional: implement migrate.py and run against a scratch "
        "Qdrant collection. Unit migration rules are covered now."
    )
)


def test_mig_02_apply_touches_only_approved_records():
    pass


def test_mig_03_second_apply_is_idempotent():
    pass


def test_mig_05_rollback_restores_absent_user_id_and_prior_migrated_from():
    pass


def test_mig_07_approved_agent_only_record_becomes_visible():
    pass


def test_mig_11_migration_does_not_create_an_archive_or_registry_entry():
    pass
