"""TC-DRM-03 (lock parts) and DRM-0.6 .. DRM-0.8 tests (DESIGN-DREAM-003 §6.1).

Contention and process death run real spawned processes (Windows spawn needs
module-level targets — the conftest `lock_holder`/`wait_for_lock` helpers). Each
waits with an explicit timeout so a broken implementation fails, never hangs.
"""
from __future__ import annotations

import multiprocessing as mp
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from conftest import FakeMemory, wait_lock_target, wait_for_lock

ROOT = Path(__file__).resolve().parents[2]
for _p in (ROOT / "adapter", ROOT / "adapter" / "core"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))


# ---------------------------------------------------------------- DRM-0.6 FileLock primitive


def test_drm_0_6_filelock_context_manager_creates_file_and_releases(tmp_path):
    """DRM-0.6: exclusive file lock, released on normal exit."""
    from mem0_adapter import locks

    path = tmp_path / "locks" / "demo.lock"
    path.parent.mkdir(parents=True)
    with locks.FileLock(path, timeout=1.0):
        assert path.exists()
        assert path.stat().st_size >= 1
    status, elapsed = wait_for_lock(path, 2.0)
    assert status == "acquired"
    assert elapsed < 2.0


def test_drm_0_6_filelock_releases_on_exception(tmp_path):
    """DRM-0.6: an exception inside the context manager still releases the lock."""
    from mem0_adapter import locks

    path = tmp_path / "x.lock"
    with pytest.raises(RuntimeError):
        with locks.FileLock(path, timeout=1.0):
            raise RuntimeError("boom")
    status, _ = wait_for_lock(path, 2.0)
    assert status == "acquired"


def test_drm_0_6_filelock_timeout_zero_raises_when_held(tmp_path, lock_holder):
    """DRM-0.6: FileLock(path, timeout) raises LockTimeout within the limit."""
    from mem0_adapter import locks

    path = tmp_path / "held.lock"
    holder = lock_holder(path)
    try:
        started = time.monotonic()
        with pytest.raises(locks.LockTimeout):
            with locks.FileLock(path, timeout=0.0):
                pass
        assert time.monotonic() - started < 2.0
    finally:
        holder.stop()
    with locks.FileLock(path, timeout=2.0):
        pass


def test_drm_0_6_same_process_threads_are_serialized(tmp_path):
    """DRM-0.6: the module-level RLock per path serializes threads of one process."""
    from mem0_adapter import locks

    path = tmp_path / "threads.lock"
    events: list[tuple[str, str]] = []
    barrier = threading.Barrier(2)
    errors: list[BaseException] = []

    def worker(name: str, hold: float) -> None:
        try:
            barrier.wait(timeout=5)
            with locks.FileLock(path, timeout=3.0):
                events.append((name, "enter"))
                time.sleep(hold)
                events.append((name, "exit"))
        except BaseException as exc:  # noqa: BLE001 - surface in the main thread
            errors.append(exc)

    t1 = threading.Thread(target=worker, args=("t1", 0.3))
    t2 = threading.Thread(target=worker, args=("t2", 0.05))
    t1.start()
    t2.start()
    t1.join(10)
    t2.join(10)
    assert not errors, f"thread lock failure: {errors!r}"
    assert [e[1] for e in events] == ["enter", "exit", "enter", "exit"]


# ---------------------------------------------------------------- TC-DRM-03 cross-process


def test_tc_drm_03_second_process_waits_then_times_out_at_its_limit(tmp_path, lock_holder):
    """TC-DRM-03: a second process waits on the held lock and times out at its limit."""
    from mem0_adapter import locks

    path = tmp_path / "locks" / "qdrant-write.lock"
    lock_holder(path)
    started = time.monotonic()
    with pytest.raises(locks.LockTimeout):
        with locks.FileLock(path, timeout=0.6, poll=0.05):
            pass
    elapsed = time.monotonic() - started
    assert elapsed >= 0.5, "must wait for the timeout instead of failing immediately"
    assert elapsed < 5.0


def test_tc_drm_03_second_process_acquires_after_release(tmp_path):
    """TC-DRM-03: a waiting process acquires the lock once the holder releases it."""
    from conftest import wait_lock_target_signal
    from mem0_adapter import locks

    path = tmp_path / "locks" / "wait.lock"
    path.parent.mkdir(parents=True)
    ctx = mp.get_context("spawn")
    queue = ctx.Queue()
    proc = None
    with locks.FileLock(path, timeout=2.0):
        proc = ctx.Process(target=wait_lock_target_signal, args=(str(path), 5.0, queue))
        proc.start()
        assert queue.get(timeout=20) == ("waiting", 0.0)
        time.sleep(0.5)
    try:
        status, elapsed = queue.get(timeout=20)
        assert status == "acquired"
        assert elapsed >= 0.3
    finally:
        if proc is not None:
            proc.join(10)
            if proc.is_alive():
                proc.kill()
                proc.join(5)
            queue.close()


def test_tc_drm_03_killing_holder_releases_the_lock(tmp_path, lock_holder):
    """TC-DRM-03: the OS drops a lock whose holder process dies."""
    from mem0_adapter import locks

    path = tmp_path / "locks" / "kill.lock"
    holder = lock_holder(path)
    try:
        with pytest.raises(locks.LockTimeout):
            with locks.FileLock(path, timeout=0.2):
                pass
    finally:
        holder.stop()
    started = time.monotonic()
    with locks.FileLock(path, timeout=3.0):
        pass
    assert time.monotonic() - started < 3.0


# ---------------------------------------------------------------- DRM-0.6 named locks / DRM-0.8 limits


def test_drm_0_6_named_lock_paths_under_shared_dir_locks(make_cfg):
    """DRM-0.6: lock files live in <shared_dir>/locks/."""
    from mem0_adapter import locks

    cfg = make_cfg()
    locks_dir = Path(cfg.data_dir).parent / "shared" / "locks"
    with locks.qdrant_write_lock(cfg, timeout=1.0):
        assert (locks_dir / "qdrant-write.lock").is_file()
    with locks.dream_lock(cfg):
        assert (locks_dir / "dream.lock").is_file()


def test_drm_0_8_qdrant_write_lock_respects_timeout(make_cfg, lock_holder):
    """DRM-0.8: qdrant_write_lock(cfg, timeout) waits up to timeout then raises."""
    from mem0_adapter import locks

    cfg = make_cfg()
    lock_path = Path(cfg.data_dir).parent / "shared" / "locks" / "qdrant-write.lock"
    lock_holder(lock_path)
    started = time.monotonic()
    with pytest.raises(locks.LockTimeout):
        with locks.qdrant_write_lock(cfg, timeout=0.3):
            pass
    elapsed = time.monotonic() - started
    assert 0.2 <= elapsed < 4.0


def test_drm_0_8_dream_lock_uses_timeout_zero(make_cfg, lock_holder):
    """DRM-0.8/§6.1: dream_lock(cfg) is non-blocking (timeout 0)."""
    from mem0_adapter import locks

    cfg = make_cfg()
    lock_path = Path(cfg.data_dir).parent / "shared" / "locks" / "dream.lock"
    lock_holder(lock_path)
    started = time.monotonic()
    with pytest.raises(locks.LockTimeout):
        with locks.dream_lock(cfg):
            pass
    assert time.monotonic() - started < 2.0


def test_drm_0_6_lock_files_stay_under_shared_dir_locks(tmp_path, make_cfg):
    """DRM-0.6: two harness data dirs under one parent contend on the same lock file."""
    cfg_a = make_cfg(data_dir=tmp_path / ".mem0" / "vscode-copilot-plugin")
    cfg_b = make_cfg(data_dir=tmp_path / ".mem0" / "claude-code-plugin")
    from mem0_adapter import locks

    with locks.qdrant_write_lock(cfg_a, timeout=1.0):
        with pytest.raises(locks.LockTimeout):
            with locks.qdrant_write_lock(cfg_b, timeout=0.1):
                pass


# ---------------------------------------------------------------- DRM-0.7 _local_forget_repo


def test_drm_0_7_local_forget_repo_deletes_hold_write_lock(make_cfg, monkeypatch):
    """DRM-0.7: each mem.delete in _local_forget_repo runs inside the write lock."""
    from mem0_adapter import local_swap, locks

    cfg = make_cfg()
    monkeypatch.setenv("MEM0_CODE_DATA_DIR", str(cfg.data_dir))
    monkeypatch.delenv("MEM0_SESSION_ID", raising=False)
    fake = FakeMemory()
    fake.search_results = [{"id": "m1"}, {"id": "m2"}]
    monkeypatch.setattr(local_swap, "memory", lambda cfg=None: fake)

    events: list = []

    real_lock = locks.qdrant_write_lock

    class _SpyLock:
        def __init__(self, inner):
            self.inner = inner

        def __enter__(self):
            events.append("lock-enter")
            return self.inner.__enter__()

        def __exit__(self, *exc):
            events.append("lock-exit")
            return self.inner.__exit__(*exc)

    def spy_lock(cfg_, timeout):
        events.append("acquire")
        return _SpyLock(real_lock(cfg_, timeout))

    monkeypatch.setattr(locks, "qdrant_write_lock", spy_lock)

    orig_delete = fake.delete

    def _delete(mid):
        events.append(("delete", str(mid)))
        return orig_delete(mid)

    monkeypatch.setattr(fake, "delete", _delete)
    repo = SimpleNamespace(project_id="proj-alpha")
    res = local_swap._local_forget_repo(repo)
    assert res["status"] == "ok"
    assert res["deleted"] == 2
    in_lock = False
    deleted_inside = 0
    for ev in events:
        if ev == "lock-enter":
            in_lock = True
        elif ev == "lock-exit":
            in_lock = False
        elif isinstance(ev, tuple) and ev[0] == "delete":
            assert in_lock, "mem.delete ran outside the write lock"
            deleted_inside += 1
    assert "acquire" in events
    assert deleted_inside == 2
