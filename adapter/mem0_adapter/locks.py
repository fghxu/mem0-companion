"""Standard-library exclusive file locks shared by all harness data dirs."""
from __future__ import annotations

import os
import threading
import time
from pathlib import Path


class LockTimeout(TimeoutError):
    pass


_THREAD_LOCKS: dict[str, threading.RLock] = {}
_THREAD_LOCKS_GUARD = threading.Lock()


def _thread_lock(path: Path) -> threading.RLock:
    key = str(path.resolve())
    with _THREAD_LOCKS_GUARD:
        return _THREAD_LOCKS.setdefault(key, threading.RLock())


class FileLock:
    def __init__(self, path: Path | str, timeout: float, poll: float = 0.05):
        self.path = Path(path)
        self.timeout = max(0.0, float(timeout))
        self.poll = max(0.001, float(poll))
        self._thread_lock = _thread_lock(self.path)
        self._file = None

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        acquired_thread_lock = self._thread_lock.acquire(blocking=False)
        if not acquired_thread_lock:
            deadline = time.monotonic() + self.timeout
            while not self._thread_lock.acquire(blocking=False):
                if time.monotonic() >= deadline:
                    raise LockTimeout(f"could not acquire lock {self.path}")
                time.sleep(self.poll)
        try:
            self._file = self.path.open("a+b")
            if self._file.tell() == 0 and self.path.stat().st_size == 0:
                self._file.write(b"\0")
                self._file.flush()
            self._file.seek(0)
            deadline = time.monotonic() + self.timeout
            while True:
                try:
                    self._lock_file()
                    return self
                except OSError:
                    if time.monotonic() >= deadline:
                        self._close_file()
                        raise LockTimeout(f"could not acquire lock {self.path}") from None
                    time.sleep(self.poll)
        except BaseException:
            self._close_file()
            self._thread_lock.release()
            raise

    def _lock_file(self) -> None:
        if os.name == "nt":
            import msvcrt

            self._file.seek(0)
            msvcrt.locking(self._file.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(self._file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _unlock_file(self) -> None:
        if self._file is None:
            return
        try:
            if os.name == "nt":
                import msvcrt

                self._file.seek(0)
                msvcrt.locking(self._file.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(self._file.fileno(), fcntl.LOCK_UN)
        finally:
            self._close_file()

    def _close_file(self) -> None:
        if self._file is not None:
            try:
                self._file.close()
            finally:
                self._file = None

    def __exit__(self, exc_type, exc, tb):
        try:
            self._unlock_file()
        finally:
            self._thread_lock.release()
        return False


def qdrant_write_lock(cfg, timeout: float = 5.0) -> FileLock:
    return FileLock(Path(cfg.shared_dir) / "locks" / "qdrant-write.lock", timeout)


def dream_lock(cfg) -> FileLock:
    return FileLock(Path(cfg.shared_dir) / "locks" / "dream.lock", 0)


def alias_insert_lock(cfg) -> FileLock:
    """Serialize capture inserts with alias barrier creation and draining."""
    return FileLock(Path(cfg.shared_dir) / "locks" / "alias-insert.lock", 10.0)


__all__ = ["FileLock", "LockTimeout", "qdrant_write_lock", "dream_lock", "alias_insert_lock"]
