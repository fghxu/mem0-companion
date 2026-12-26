"""TC-ARC-01..08 — archive store (adapter\\mem0_adapter\\archive.py).

Authority: DESIGN §10 (layout, append/finalize/retention), TEST-PLAN §8.
TC-ARC-09 (V7 import round-trip) lives in tests\\smoke (needs the copilot CLI).
"""
import hashlib
import json
from pathlib import Path

import pytest

from mem0_adapter.archive import ArchiveStore
from mem0_adapter.config import load_config


def make_cfg(tmp_path, **archive_overrides):
    d = tmp_path / "cfg"
    d.mkdir(exist_ok=True)
    archive = {"enabled": True, "compress": False, "retention_days": None}
    archive.update(archive_overrides)
    (d / "config.json").write_text(json.dumps({"archive": archive}), encoding="utf-8")
    return load_config(data_dir=d, env={})


def live_file(tmp_path, lines):
    p = tmp_path / "events.jsonl"
    p.write_text("".join(l + "\n" for l in lines), encoding="utf-8")
    return p


L1 = [json.dumps({"type": "session.start", "data": {"sessionId": "s1"}}),
      json.dumps({"type": "user.message", "data": {"content": "one"}})]
L2 = [json.dumps({"type": "assistant.message", "data": {"content": "two"}})]


# ---------------------------------------------------------------- TC-ARC-01


def test_arc_01_layout(tmp_path):
    cfg = make_cfg(tmp_path)
    store = ArchiveStore(cfg, machine_id="m1")
    live = live_file(tmp_path, L1)
    store.append("s1", live, cursor=0, new_offset=live.stat().st_size,
                 meta={"origin": "live", "parser": "copilot-events", "parser_version": "1",
                       "workspace_path": "c:\\git\\x", "session_start": "2026-12-01T00:00:00Z"})
    base = cfg.data_dir / "archive" / "m1" / "s1"
    assert (base / "events.jsonl").is_file()
    assert (base / "meta.json").is_file()


# ---------------------------------------------------------------- TC-ARC-02


def test_arc_02_byte_identical_prefix(tmp_path):
    cfg = make_cfg(tmp_path)
    store = ArchiveStore(cfg, machine_id="m1")
    live = live_file(tmp_path, L1)
    store.append("s1", live, 0, live.stat().st_size, meta={})
    archived = (cfg.data_dir / "archive" / "m1" / "s1" / "events.jsonl").read_bytes()
    prefix = live.read_bytes()[: live.stat().st_size]
    assert hashlib.sha256(archived).hexdigest() == hashlib.sha256(prefix).hexdigest()


# ---------------------------------------------------------------- TC-ARC-03


def test_arc_03_incremental_no_rewrite(tmp_path):
    cfg = make_cfg(tmp_path)
    store = ArchiveStore(cfg, machine_id="m1")
    live = live_file(tmp_path, L1)
    off1 = live.stat().st_size
    store.append("s1", live, 0, off1, meta={})
    arc = cfg.data_dir / "archive" / "m1" / "s1" / "events.jsonl"
    first_prefix = arc.read_bytes()
    # append more to live, then second capture
    with live.open("a", encoding="utf-8") as fh:
        fh.write(L2[0] + "\n")
    off2 = live.stat().st_size
    store.append("s1", live, off1, off2, meta={})
    now = arc.read_bytes()
    # the previously archived prefix is byte-unchanged
    assert now[: len(first_prefix)] == first_prefix
    assert len(now) == off2
    meta = json.loads((arc.parent / "meta.json").read_text(encoding="utf-8"))
    assert meta["cursor"] == off2 and meta["bytes"] == off2


# ---------------------------------------------------------------- TC-ARC-04


def test_arc_04_meta_fields(tmp_path):
    cfg = make_cfg(tmp_path)
    store = ArchiveStore(cfg, machine_id="m1")
    live = live_file(tmp_path, L1)
    store.append("s1", live, 0, live.stat().st_size,
                 meta={"origin": "live", "parser": "copilot-events", "parser_version": "1",
                       "workspace_path": "c:\\git\\x", "project_id": "p1",
                       "session_start": "2026-12-01T00:00:00Z"})
    meta = store.snapshot_meta("s1")
    for key in ("session_id", "machine", "origin", "parser", "parser_version",
                "content_hash", "cursor", "bytes", "updated_at"):
        assert key in meta, f"missing {key}"
    assert meta["session_id"] == "s1" and meta["machine"] == "m1"
    assert meta["origin"] == "live" and meta["parser"] == "copilot-events"
    assert len(meta["content_hash"]) == 64


# ---------------------------------------------------------------- TC-ARC-05


def test_arc_05_checkpoint_copy(tmp_path):
    cfg = make_cfg(tmp_path)
    store = ArchiveStore(cfg, machine_id="m1")
    live = live_file(tmp_path, L1)
    store.append("s1", live, 0, live.stat().st_size, meta={})
    cp = tmp_path / "checkpoints" / "checkpoint-2.md"
    cp.parent.mkdir()
    cp.write_text("<overview>summary</overview>", encoding="utf-8")
    store.copy_checkpoint("s1", checkpoint_number=2, source_path=cp)
    dest = cfg.data_dir / "archive" / "m1" / "s1" / "checkpoints" / "cp-2.json"
    assert dest.is_file()
    assert "summary" in dest.read_text(encoding="utf-8")


# ---------------------------------------------------------------- TC-ARC-06


def test_arc_06_finalize_gzip(tmp_path):
    cfg = make_cfg(tmp_path, compress=True)
    store = ArchiveStore(cfg, machine_id="m1")
    live = live_file(tmp_path, L1)
    store.append("s1", live, 0, live.stat().st_size, meta={})
    base = cfg.data_dir / "archive" / "m1" / "s1"
    store.finalize("s1")
    assert (base / "events.jsonl.gz").is_file()
    assert not (base / "events.jsonl").exists()
    meta = store.snapshot_meta("s1")
    assert meta["finalized"] is True and meta["gz"] is True


def test_arc_06_finalize_no_compress(tmp_path):
    cfg = make_cfg(tmp_path, compress=False)
    store = ArchiveStore(cfg, machine_id="m1")
    live = live_file(tmp_path, L1)
    store.append("s1", live, 0, live.stat().st_size, meta={})
    base = cfg.data_dir / "archive" / "m1" / "s1"
    store.finalize("s1")
    assert (base / "events.jsonl").is_file()
    assert store.snapshot_meta("s1")["finalized"] is True


# ---------------------------------------------------------------- TC-ARC-07


def test_arc_07_retention_gc(tmp_path):
    cfg = make_cfg(tmp_path, retention_days=1)
    store = ArchiveStore(cfg, machine_id="m1")
    live = live_file(tmp_path, L1)
    store.append("old", live, 0, live.stat().st_size, meta={})
    store.finalize("old")
    # backdate updated_at to 10 days ago
    meta_path = cfg.data_dir / "archive" / "m1" / "old" / "meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["updated_at"] = "2020-01-01T00:00:00Z"
    meta_path.write_text(json.dumps(meta), encoding="utf-8")
    removed = store.gc()
    assert "old" in removed
    assert not (cfg.data_dir / "archive" / "m1" / "old").exists()


def test_arc_07_retention_null_keeps(tmp_path):
    cfg = make_cfg(tmp_path, retention_days=None)
    store = ArchiveStore(cfg, machine_id="m1")
    live = live_file(tmp_path, L1)
    store.append("old", live, 0, live.stat().st_size, meta={})
    store.finalize("old")
    meta_path = cfg.data_dir / "archive" / "m1" / "old" / "meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["updated_at"] = "2020-01-01T00:00:00Z"
    meta_path.write_text(json.dumps(meta), encoding="utf-8")
    assert store.gc() == []
    assert (cfg.data_dir / "archive" / "m1" / "old").exists()


def test_arc_07_gc_skips_unexamined_sessions(tmp_path):
    cfg = make_cfg(tmp_path, retention_days=1)
    store = ArchiveStore(cfg, machine_id="m1")
    for session_id in ("keep", "remove"):
        session_dir = store.session_dir(session_id)
        session_dir.mkdir(parents=True)
        (session_dir / "meta.json").write_text(json.dumps({
            "finalized": True, "updated_at": "2020-01-01T00:00:00Z",
        }), encoding="utf-8")

    assert store.gc(skip_sessions={"keep"}) == ["remove"]
    assert store.session_dir("keep").is_dir()
    assert not store.session_dir("remove").exists()


# ---------------------------------------------------------------- TC-ARC-08


def test_arc_08_disk_failure_tolerated(tmp_path):
    """Archive write failure must not raise out of append(); it reports an error."""
    cfg = make_cfg(tmp_path)
    store = ArchiveStore(cfg, machine_id="m1")
    live = live_file(tmp_path, L1)
    # make the archive dir unwritable by pointing at an existing file path
    blocker = cfg.data_dir / "archive" / "m1" / "s1"
    blocker.parent.mkdir(parents=True, exist_ok=True)
    blocker.write_text("not a dir", encoding="utf-8")
    result = store.append("s1", live, 0, live.stat().st_size, meta={})
    assert result["status"] == "error"
    assert result.get("reason")
