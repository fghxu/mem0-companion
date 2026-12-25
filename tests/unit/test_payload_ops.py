"""TC-DRM-04 and DRM-0.9 .. DRM-0.10 tests (DESIGN-DREAM-003 §6.2-6.3, §15.1.6).

Every adapter payload patch goes through payload_ops.patch_payload: it bumps `rev`
inside the write lock, enforces the `(hash, updated_at, rev)` CAS token, and talks to
Qdrant through `set_payload(..., wait=true)`.
"""
from __future__ import annotations

import copy
import dataclasses
import inspect
import sys
from pathlib import Path

import pytest

from conftest import FakeMemory, md5

ROOT = Path(__file__).resolve().parents[2]
for _p in (ROOT / "adapter", ROOT / "adapter" / "core"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

TEXT = "Fix the qdrant crash"


def _point(fake, pid: str = "m1", **payload):
    base = {"data": TEXT, "hash": md5(TEXT),
            "updated_at": "2026-12-01T00:00:00Z", "user_id": "test-user"}
    base.update(payload)
    fake.add_point(pid, base)
    return base


# ---------------------------------------------------------------- TC-DRM-04


def test_tc_drm_04_patch_payload_increments_rev(make_cfg, fake_qdrant):
    """TC-DRM-04 (DRM-0.9, DRM-0.10): patch_payload bumps rev from 0 -> 1 -> 2."""
    from mem0_adapter import payload_ops

    cfg = make_cfg()
    _point(fake_qdrant)
    res = payload_ops.patch_payload(cfg, "m1", {"archived": True})
    assert res.status == "ok"
    assert res.before == {"archived": None}
    assert res.token_before == {"hash": md5(TEXT),
                                "updated_at": "2026-12-01T00:00:00Z", "rev": 0}
    assert res.token_after["rev"] == 1
    assert fake_qdrant.points["m1"]["archived"] is True
    assert fake_qdrant.points["m1"]["rev"] == 1

    res2 = payload_ops.patch_payload(cfg, "m1", {"encounter_count": 2})
    assert res2.status == "ok"
    assert fake_qdrant.points["m1"]["rev"] == 2
    assert fake_qdrant.points["m1"]["encounter_count"] == 2
    assert fake_qdrant.points["m1"]["archived"] is True  # merge, never replace
    assert fake_qdrant.points["m1"]["data"] == TEXT
    assert res2.token_before["rev"] == 1
    assert res2.token_after["rev"] == 2


def test_tc_drm_04_stale_expected_token_returns_cas_conflict_without_writing(
        make_cfg, fake_qdrant):
    """TC-DRM-04 (DRM-0.10): a stale expected_token returns cas-conflict, no write."""
    from mem0_adapter import payload_ops

    cfg = make_cfg()
    _point(fake_qdrant)
    stale = payload_ops.token(fake_qdrant.points["m1"])
    payload_ops.patch_payload(cfg, "m1", {"archived": True})
    snapshot = copy.deepcopy(fake_qdrant.points["m1"])
    calls_before = len(fake_qdrant.set_payload_calls)
    res = payload_ops.patch_payload(
        cfg, "m1", {"archived": False, "dream_state": "active"}, expected_token=stale)
    assert res.status == "cas-conflict"
    assert fake_qdrant.points["m1"] == snapshot
    assert len(fake_qdrant.set_payload_calls) == calls_before
    assert res.token_before == payload_ops.token(snapshot)
    assert res.token_after is None


def test_tc_drm_04_matching_expected_token_writes(make_cfg, fake_qdrant):
    """TC-DRM-04: a matching expected_token allows the patch."""
    from mem0_adapter import payload_ops

    cfg = make_cfg()
    _point(fake_qdrant)
    token = payload_ops.token(fake_qdrant.points["m1"])
    res = payload_ops.patch_payload(cfg, "m1", {"archived": True}, expected_token=token)
    assert res.status == "ok"
    assert fake_qdrant.points["m1"]["archived"] is True
    assert fake_qdrant.points["m1"]["rev"] == 1


def test_tc_drm_04_mem0_update_changes_the_token(make_cfg, fake_qdrant):
    """TC-DRM-04 (DRM-0.9): Mem0 update() changes hash/updated_at, so the CAS token changes."""
    from mem0_adapter import llm_provider, payload_ops

    cfg = make_cfg()
    _point(fake_qdrant)
    mem = FakeMemory(fake_qdrant)
    llm_provider.set_memory_factory_for_tests(lambda: mem)
    try:
        before = payload_ops.token(payload_ops.get_points(cfg, ["m1"])["m1"])
        mem.update("m1", text="Fix the qdrant crash with a new lock file")
        after = payload_ops.token(payload_ops.get_points(cfg, ["m1"])["m1"])
        assert after != before
        assert before["rev"] == after["rev"] == 0  # Mem0 update never bumps rev
        stale_res = payload_ops.patch_payload(
            cfg, "m1", {"archived": True}, expected_token=before)
        assert stale_res.status == "cas-conflict"
        fresh_res = payload_ops.patch_payload(
            cfg, "m1", {"archived": True}, expected_token=after)
        assert fresh_res.status == "ok"
        assert fresh_res.token_before == after
    finally:
        llm_provider.reset_memory_factory_for_tests()


def test_tc_drm_04_patch_missing_point_returns_missing(make_cfg, fake_qdrant):
    """TC-DRM-04: a missing point returns status 'missing' without any write."""
    from mem0_adapter import payload_ops

    cfg = make_cfg()
    res = payload_ops.patch_payload(cfg, "ghost", {"archived": True})
    assert res.status == "missing"
    assert res.before == {}
    assert res.token_before is None
    assert res.token_after is None
    assert fake_qdrant.set_payload_calls == []


def test_drm_0_9_token_is_hash_updated_at_rev_triple():
    """DRM-0.9: the CAS token is exactly (hash, updated_at, rev); absent rev means 0."""
    from mem0_adapter import payload_ops

    assert payload_ops.token({"hash": "h", "updated_at": "u"}) == {
        "hash": "h", "updated_at": "u", "rev": 0}
    assert payload_ops.token({"hash": "h", "updated_at": "u", "rev": 3,
                              "archived": True}) == {"hash": "h", "updated_at": "u", "rev": 3}
    assert payload_ops.token({"rev": None}) == {
        "hash": None, "updated_at": None, "rev": 0}


# ---------------------------------------------------------------- DRM-0.10 helper contract


def test_drm_0_10_patch_payload_uses_set_payload_wait_true_and_never_touches_core_keys(
        make_cfg, fake_qdrant):
    """DRM-0.10: set_payload(wait=true) with fields|{rev}; data/hash/updated_at untouched."""
    from mem0_adapter import payload_ops

    cfg = make_cfg()
    _point(fake_qdrant)
    res = payload_ops.patch_payload(cfg, "m1", {"archived": True})
    assert res.status == "ok"
    call = fake_qdrant.set_payload_calls[-1]
    assert call["ids"] == ["m1"]
    assert call["wait"] is True
    assert call["payload"] == {"archived": True, "rev": 1}
    assert fake_qdrant.for_cfg_calls and fake_qdrant.for_cfg_calls[-1] is cfg
    assert fake_qdrant.points["m1"]["hash"] == md5(TEXT)
    assert fake_qdrant.points["m1"]["updated_at"] == "2026-12-01T00:00:00Z"
    assert fake_qdrant.points["m1"]["data"] == TEXT


def test_drm_0_10_patch_payload_writes_none_as_null_and_never_deletes_keys(
        make_cfg, fake_qdrant):
    """§6.3 rule 5: None is written as JSON null; no payload key is ever deleted."""
    from mem0_adapter import payload_ops

    cfg = make_cfg()
    _point(fake_qdrant, superseded_by="old-id", scope_qualifier="keep")
    res = payload_ops.patch_payload(cfg, "m1", {"superseded_by": None})
    assert res.status == "ok"
    assert "superseded_by" in fake_qdrant.points["m1"]
    assert fake_qdrant.points["m1"]["superseded_by"] is None
    assert fake_qdrant.points["m1"]["scope_qualifier"] == "keep"
    assert fake_qdrant.delete_payload_calls == []

    res2 = payload_ops.patch_payload(cfg, "m1", {"valid_until": None})
    assert res2.status == "ok"
    assert "valid_until" in fake_qdrant.points["m1"]
    assert fake_qdrant.points["m1"]["valid_until"] is None


def test_drm_0_10_get_points_returns_existing_payloads_by_id(make_cfg, fake_qdrant):
    """§6.3: get_points(cfg, ids) -> {id: payload} for ids that exist."""
    from mem0_adapter import payload_ops

    cfg = make_cfg()
    _point(fake_qdrant, "a")
    _point(fake_qdrant, "b")
    pts = payload_ops.get_points(cfg, ["a", "b", "ghost"])
    assert set(pts) == {"a", "b"}
    assert pts["a"]["data"] == TEXT
    assert fake_qdrant.retrieve_calls[-1] == {
        "ids": ["a", "b", "ghost"], "with_vector": False}
    assert payload_ops.get_points(cfg, []) == {}


def test_drm_0_10_patch_payload_lock_timeout_when_write_lock_held(
        make_cfg, fake_qdrant, lock_holder):
    """DRM-0.10/§6.3: patch_payload acquires the write lock and returns lock-timeout."""
    from mem0_adapter import payload_ops

    cfg = make_cfg()
    _point(fake_qdrant)
    lock_path = Path(cfg.data_dir).parent / "shared" / "locks" / "qdrant-write.lock"
    holder = lock_holder(lock_path)
    try:
        res = payload_ops.patch_payload(cfg, "m1", {"archived": True}, lock_timeout=0.3)
        assert res.status == "lock-timeout"
        assert fake_qdrant.set_payload_calls == []
        assert "archived" not in fake_qdrant.points["m1"]
    finally:
        holder.stop()
    res2 = payload_ops.patch_payload(cfg, "m1", {"archived": True}, lock_timeout=0.5)
    assert res2.status == "ok"
    assert fake_qdrant.points["m1"]["archived"] is True


def test_drm_0_10_patch_payload_lock_held_skips_acquiring(make_cfg, fake_qdrant, lock_holder):
    """§6.3: lock_held=True is for callers already holding the write lock."""
    from mem0_adapter import payload_ops

    cfg = make_cfg()
    _point(fake_qdrant)
    lock_path = Path(cfg.data_dir).parent / "shared" / "locks" / "qdrant-write.lock"
    holder = lock_holder(lock_path)
    try:
        res = payload_ops.patch_payload(
            cfg, "m1", {"archived": True}, lock_held=True, lock_timeout=0.1)
        assert res.status == "ok"
        assert fake_qdrant.points["m1"]["archived"] is True
    finally:
        holder.stop()


def test_drm_0_11_patch_payload_returns_error_status_instead_of_raising(
        make_cfg, fake_qdrant):
    """DRM-0.11/§6.3: PatchResult.status 'error' instead of raising on transport failure."""
    from mem0_adapter import payload_ops

    cfg = make_cfg()
    _point(fake_qdrant)
    fake_qdrant.fail_set_payload = OSError("qdrant down")
    res = payload_ops.patch_payload(cfg, "m1", {"archived": True})
    assert res.status == "error"
    assert res.token_after is None


def test_design_6_3_patch_payload_signature_defaults():
    """§6.3: patch_payload(cfg, memory_id, fields, *, expected_token=None, lock_held=False,
    lock_timeout=5.0); PatchResult fields exist."""
    from mem0_adapter import payload_ops

    sig = inspect.signature(payload_ops.patch_payload)
    params = list(sig.parameters)
    assert params[:3] == ["cfg", "memory_id", "fields"]
    assert sig.parameters["expected_token"].kind is inspect.Parameter.KEYWORD_ONLY
    assert sig.parameters["expected_token"].default is None
    assert sig.parameters["lock_held"].default is False
    assert sig.parameters["lock_timeout"].default == 5.0
    names = {f.name for f in dataclasses.fields(payload_ops.PatchResult)}
    assert {"status", "before", "token_before", "token_after"} <= names


# ---------------------------------------------------------------- qdrant_rest (DESIGN §5.5, §6.3, §15.1.6)


def test_design_6_3_qdrant_rest_for_cfg_uses_topology(make_cfg):
    """§6.3 rule 1 + §15.1.6: QdrantRest.for_cfg reads base URL and collection from topology."""
    from mem0_adapter import qdrant_rest

    cfg = make_cfg(config_json={"stack_topology": {
        "host": "127.0.0.1", "port": 6333, "collection": "mem0-test"}})
    rest = qdrant_rest.QdrantRest.for_cfg(cfg)
    assert rest.base == "http://127.0.0.1:6333"
    assert rest.collection == "mem0-test"


def test_design_6_3_qdrant_rest_set_payload_uses_wait_true(monkeypatch):
    """§15.1.6: set_payload(payload, ids, wait=True) posts to /points/payload?wait=true."""
    from mem0_adapter import qdrant_rest

    calls = []

    def fake_request(method, url, body=None, timeout=30.0):
        calls.append({"method": method, "url": url, "body": body})
        return {"result": True}

    monkeypatch.setattr(qdrant_rest, "_request", fake_request)
    rest = qdrant_rest.QdrantRest("http://127.0.0.1:6333", "mem0-test")
    rest.set_payload({"archived": True}, ["m1"])
    assert calls[-1]["method"] == "POST"
    assert calls[-1]["url"] == (
        "http://127.0.0.1:6333/collections/mem0-test/points/payload?wait=true")
    assert calls[-1]["body"] == {"payload": {"archived": True}, "points": ["m1"]}


def test_design_6_3_qdrant_rest_retrieve_shape(monkeypatch):
    """§15.1.6: retrieve(ids, with_vector=False) posts ids to /points."""
    from mem0_adapter import qdrant_rest

    calls = []

    def fake_request(method, url, body=None, timeout=30.0):
        calls.append({"method": method, "url": url, "body": body})
        return {"result": [{"id": "m1", "payload": {"data": "x"}}]}

    monkeypatch.setattr(qdrant_rest, "_request", fake_request)
    rest = qdrant_rest.QdrantRest("http://127.0.0.1:6333", "mem0-test")
    out = rest.retrieve(["m1"])
    assert out == [{"id": "m1", "payload": {"data": "x"}}]
    assert calls[-1]["method"] == "POST"
    assert calls[-1]["url"] == "http://127.0.0.1:6333/collections/mem0-test/points"
    assert calls[-1]["body"] == {"ids": ["m1"], "with_payload": True, "with_vector": False}


def test_design_5_5_ensure_payload_indexes_creates_expected_indexes(make_cfg, fake_qdrant):
    """§5.5: archived(bool), origin, dream_state, categories, project_id, tags(keyword)."""
    from mem0_adapter import qdrant_rest

    cfg = make_cfg()
    fn = getattr(qdrant_rest, "ensure_payload_indexes", None)
    if fn is None:
        qdrant_rest.QdrantRest.for_cfg(cfg).ensure_payload_indexes(cfg)
    else:
        fn(cfg)
    assert set(fake_qdrant.index_calls) == {
        ("archived", "bool"), ("origin", "keyword"), ("dream_state", "keyword"),
        ("categories", "keyword"), ("project_id", "keyword"), ("tags", "keyword"),
    }


def test_design_15_1_migrate_reexports_qdrant_rest():
    """§15.1.6: QdrantRest and _request move to qdrant_rest; migrate re-imports both."""
    from mem0_adapter import migrate, qdrant_rest

    assert migrate.QdrantRest is qdrant_rest.QdrantRest
    assert migrate._request is qdrant_rest._request
