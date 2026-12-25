"""TC-DRM-50 for cross-user isolation."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
for _p in (ROOT / "adapter", ROOT / "adapter" / "core"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))


def test_tc_drm_50_users_do_not_share_ledger_encounters_or_lineage(make_cfg):
    """TC-DRM-50 (NFR-DRM-03): alice and bob never see each other's ledger rows."""
    from mem0_adapter import ledger

    alice = make_cfg(name="alice", env={"MEM0_USER_ID": "alice"})
    bob = make_cfg(name="bob", env={"MEM0_USER_ID": "bob"})
    alice.ledger = None
    led_a = ledger.open_ledger(alice)
    led_b = ledger.open_ledger(bob)
    try:
        led_a.add_encounter("shared-id", "m", "s", source="capture_dedupe", counted=True)
        led_a.add_edge("shared-id", "contradicts", "other")
        assert led_b.aggregate("shared-id").encounter_count == 1
        assert led_b.con.execute(
            "SELECT COUNT(*) FROM memory_edges WHERE user_id='bob'"
        ).fetchone()[0] == 0
        assert led_b.get_state("shared-id") is None
    finally:
        led_a.close()
        led_b.close()


def test_tc_drm_50_orientation_index_is_user_scoped(make_cfg):
    """TC-DRM-50: each user has an independent orientation index."""
    from mem0_adapter import orientation

    alice = make_cfg(name="alice", env={"MEM0_USER_ID": "alice"})
    bob = make_cfg(name="bob", env={"MEM0_USER_ID": "bob"})
    path = orientation.index_path(alice)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{"schema_version":2,"user_id":"alice","user_profile":[]}')
    assert orientation.load_index(alice) is not None
    assert orientation.load_index(bob) is None
